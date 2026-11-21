#!/usr/bin/env python3
"""Phase 2 (v2): Deterministic Loughran-McDonald Tone, PiT TF-IDF Similarity,
Average-Assets Accruals, Expanding PiT 5/95 Winsorization, Divergence Scoring, and Data QA Gate.

Zero black-box ML/LLM scoring. Every metric is closed-form, deterministic, and strictly
point-in-time (zero lookahead across filing_date boundaries).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import sys
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common import (  # noqa: E402
    DEFAULT_DB_PATH,
    EXCLUDED_FINANCIAL_DOW_TICKERS,
    build_tfidf_stopwords,
    get_db_connection,
    init_db,
    sha256_file,
    tokenize_words,
)

# Pillar 1: Fundamentals Score components: (metric_key, sign_multiplier, base_weight)
# Note: accrual_ratio = (Net Income - OCF) / Avg Total Assets; lower accruals = higher earnings quality (-1.0)
FUNDAMENTAL_COMPONENTS: list[tuple[str, float, float]] = [
    ("rev_yoy", +1.0, 0.30),
    ("op_margin_delta", +1.0, 0.25),
    ("roa_delta", +1.0, 0.25),
    ("accrual_ratio", -1.0, 0.20),
]

# Legacy dict view preserved for config transparency
FUNDAMENTAL_WEIGHTS: dict[str, float] = {k: w for k, _, w in FUNDAMENTAL_COMPONENTS}

# Pillar 2: Management Tone & Disclosure Stability components
TONE_COMPONENTS: list[tuple[str, float, float]] = [
    ("mda_net_tone_delta", +1.0, 0.30),
    ("mda_neg_pct_delta", -1.0, 0.20),
    ("mda_caution_pct_delta", -1.0, 0.15),
    ("mda_disclosure_drift", -1.0, 0.20),
    ("rf_neg_pct_delta", -1.0, 0.075),
    ("rf_disclosure_drift", -1.0, 0.075),
]

WINSOR_LOWER_Q = 0.05
WINSOR_UPPER_Q = 0.95
Z_CLIP_BOUND = 3.0
MIN_NORM_SAMPLE = 5
LOW_CORPUS_IDF_THRESHOLD = 10
DIVERGENCE_THRESHOLD = 1.00
ALIGNED_THRESHOLD = 0.50


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class LMLexicon:
    """Canonical Loughran-McDonald Master Dictionary word sets (uppercase)."""

    version: str
    sha256: str
    negative: frozenset[str]
    positive: frozenset[str]
    uncertainty: frozenset[str]
    litigious: frozenset[str]
    strong_modal: frozenset[str]
    weak_modal: frozenset[str]
    constraining: frozenset[str]

    @property
    def all_sentiment_words(self) -> frozenset[str]:
        return (
            self.negative
            | self.positive
            | self.uncertainty
            | self.litigious
            | self.strong_modal
            | self.weak_modal
            | self.constraining
        )

    def word_categories(self, word_upper: str) -> list[str]:
        cats: list[str] = []
        if word_upper in self.negative:
            cats.append("Negative")
        if word_upper in self.positive:
            cats.append("Positive")
        if word_upper in self.uncertainty:
            cats.append("Uncertainty")
        if word_upper in self.litigious:
            cats.append("Litigious")
        if word_upper in self.strong_modal:
            cats.append("Strong_Modal")
        if word_upper in self.weak_modal:
            cats.append("Weak_Modal")
        if word_upper in self.constraining:
            cats.append("Constraining")
        return cats


def resolve_default_lm_csv() -> Path:
    """Resolve official Loughran-McDonald Master Dictionary CSV from local path or pysentiment2."""
    local_candidate = PROJECT_ROOT / "data" / "lexicon" / "lm_master_dictionary.csv"
    if local_candidate.is_file():
        return local_candidate

    import pysentiment2  # noqa: WPS433

    bundled = Path(pysentiment2.__file__).resolve().parent / "static" / "LM.csv"
    if bundled.is_file():
        return bundled

    raise FileNotFoundError(
        "Loughran-McDonald Master Dictionary CSV not found at data/lexicon/lm_master_dictionary.csv "
        "or inside pysentiment2."
    )


def _parse_int_flag(raw: str | None) -> int:
    if raw is None:
        return 0
    s = str(raw).strip()
    if not s:
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def load_lm_lexicon(csv_path: Path | str | None = None) -> LMLexicon:
    """Load Loughran-McDonald Master Dictionary enforcing strict SRAF value > 0 inclusion."""
    path = Path(csv_path) if csv_path else resolve_default_lm_csv()
    if not path.is_file():
        raise FileNotFoundError(f"LM Master Dictionary CSV not found: {path}")

    file_hash = sha256_file(path)
    version = f"SRAF_LM_{path.stem}"

    neg, pos, unc, lit, strong_m, weak_m, const = (
        set(), set(), set(), set(), set(), set(), set()
    )

    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        fieldnames = set(reader.fieldnames or [])
        has_split_modal = "Strong_Modal" in fieldnames or "Weak_Modal" in fieldnames

        for row in reader:
            word = (row.get("Word") or "").strip().upper()
            if not word:
                continue

            if _parse_int_flag(row.get("Negative")) > 0:
                neg.add(word)
            if _parse_int_flag(row.get("Positive")) > 0:
                pos.add(word)
            if _parse_int_flag(row.get("Uncertainty")) > 0:
                unc.add(word)
            if _parse_int_flag(row.get("Litigious")) > 0:
                lit.add(word)
            if _parse_int_flag(row.get("Constraining")) > 0:
                const.add(word)

            if has_split_modal:
                if _parse_int_flag(row.get("Strong_Modal")) > 0:
                    strong_m.add(word)
                if _parse_int_flag(row.get("Weak_Modal")) > 0:
                    weak_m.add(word)
            elif "Modal" in fieldnames:
                modal_val = _parse_int_flag(row.get("Modal"))
                if modal_val == 1:
                    strong_m.add(word)
                elif modal_val == 3:
                    weak_m.add(word)

    return LMLexicon(
        version=version,
        sha256=file_hash,
        negative=frozenset(neg),
        positive=frozenset(pos),
        uncertainty=frozenset(unc),
        litigious=frozenset(lit),
        strong_modal=frozenset(strong_m),
        weak_modal=frozenset(weak_m),
        constraining=frozenset(const),
    )


def compute_lm_metrics(clean_text: str, lexicon: LMLexicon) -> dict[str, Any]:
    """Compute exact deterministic Loughran-McDonald word counts and proportions."""
    tokens = tokenize_words(clean_text)
    total_words = len(tokens)
    if total_words == 0:
        return {
            "total_words": 0, "lm_matched_words": 0,
            "neg_count": 0, "pos_count": 0, "unc_count": 0, "lit_count": 0,
            "strong_modal_count": 0, "weak_modal_count": 0, "constraining_count": 0,
            "net_tone": 0.0, "net_spread": 0.0,
            "neg_pct": 0.0, "pos_pct": 0.0, "unc_pct": 0.0, "lit_pct": 0.0,
            "strong_modal_pct": 0.0, "weak_modal_pct": 0.0, "constraining_pct": 0.0,
            "caution_pct": 0.0, "risk_lex_pct": 0.0,
        }

    neg = pos = unc = lit = strong_m = weak_m = const = matched = 0
    for tok in tokens:
        w = tok.upper()
        hit = False
        if w in lexicon.negative:
            neg += 1
            hit = True
        if w in lexicon.positive:
            pos += 1
            hit = True
        if w in lexicon.uncertainty:
            unc += 1
            hit = True
        if w in lexicon.litigious:
            lit += 1
            hit = True
        if w in lexicon.strong_modal:
            strong_m += 1
            hit = True
        if w in lexicon.weak_modal:
            weak_m += 1
            hit = True
        if w in lexicon.constraining:
            const += 1
            hit = True
        if hit:
            matched += 1

    polarity_denom = pos + neg
    net_tone = (pos - neg) / polarity_denom if polarity_denom > 0 else 0.0
    return {
        "total_words": total_words,
        "lm_matched_words": matched,
        "neg_count": neg,
        "pos_count": pos,
        "unc_count": unc,
        "lit_count": lit,
        "strong_modal_count": strong_m,
        "weak_modal_count": weak_m,
        "constraining_count": const,
        "net_tone": net_tone,
        "net_spread": (pos - neg) / total_words,
        "neg_pct": neg / total_words,
        "pos_pct": pos / total_words,
        "unc_pct": unc / total_words,
        "lit_pct": lit / total_words,
        "strong_modal_pct": strong_m / total_words,
        "weak_modal_pct": weak_m / total_words,
        "constraining_pct": const / total_words,
        "caution_pct": (unc + weak_m) / total_words,
        "risk_lex_pct": (lit + const) / total_words,
    }


def _tokenize_for_tfidf(clean_text: str, stopwords: frozenset[str]) -> Counter[str]:
    return Counter(w.lower() for w in tokenize_words(clean_text) if w.lower() not in stopwords)


def compute_pit_tfidf_similarity(
    curr_counts: Counter[str],
    prior_counts: Counter[str],
    pit_df: Counter[str],
    pit_doc_count: int,
    lexicon: LMLexicon,
    top_k: int = 10,
) -> dict[str, Any]:
    """Compute exact point-in-time sublinear TF-IDF cosine similarity and term attributions."""
    vocab = set(curr_counts.keys()) | set(prior_counts.keys())
    if not vocab or not curr_counts or not prior_counts:
        return {
            "tfidf_cosine_sim": 0.0,
            "disclosure_drift": 1.0,
            "jaccard_sim": 0.0,
            "top_added_terms": [],
            "top_removed_terms": [],
        }

    d_total = max(pit_doc_count, 2)
    vec_curr: dict[str, float] = {}
    vec_prior: dict[str, float] = {}

    for term in vocab:
        df = pit_df.get(term, 0)
        if df == 0:
            df = int(term in curr_counts) + int(term in prior_counts)
        idf = math.log((1.0 + d_total) / (1.0 + df)) + 1.0
        if term in curr_counts:
            vec_curr[term] = (1.0 + math.log(curr_counts[term])) * idf
        if term in prior_counts:
            vec_prior[term] = (1.0 + math.log(prior_counts[term])) * idf

    norm_curr = math.sqrt(sum(v * v for v in vec_curr.values()))
    norm_prior = math.sqrt(sum(v * v for v in vec_prior.values()))
    if norm_curr == 0.0 or norm_prior == 0.0:
        cosine_sim = 0.0
    else:
        dot = sum(vec_curr.get(t, 0.0) * vec_prior.get(t, 0.0) for t in vocab)
        cosine_sim = max(0.0, min(1.0, dot / (norm_curr * norm_prior)))

    set_curr = set(curr_counts.keys())
    set_prior = set(prior_counts.keys())
    jaccard = len(set_curr & set_prior) / len(set_curr | set_prior) if (set_curr | set_prior) else 0.0

    deltas: list[tuple[str, float]] = []
    for term in vocab:
        w_c = vec_curr.get(term, 0.0) / norm_curr if norm_curr > 0 else 0.0
        w_p = vec_prior.get(term, 0.0) / norm_prior if norm_prior > 0 else 0.0
        deltas.append((term, w_c - w_p))

    added_sorted = sorted((d for d in deltas if d[1] > 0), key=lambda x: (-x[1], x[0]))[:top_k]
    removed_sorted = sorted((d for d in deltas if d[1] < 0), key=lambda x: (x[1], x[0]))[:top_k]

    top_added = [
        {"term": t, "delta_weight": round(dw, 5), "lm_categories": lexicon.word_categories(t.upper())}
        for t, dw in added_sorted
    ]
    top_removed = [
        {"term": t, "delta_weight": round(dw, 5), "lm_categories": lexicon.word_categories(t.upper())}
        for t, dw in removed_sorted
    ]

    return {
        "tfidf_cosine_sim": cosine_sim,
        "disclosure_drift": 1.0 - cosine_sim,
        "jaccard_sim": jaccard,
        "top_added_terms": top_added,
        "top_removed_terms": top_removed,
    }


def winsorize_pit_value_and_pool(
    value: float,
    reference_values: list[float],
    lower_q: float = WINSOR_LOWER_Q,
    upper_q: float = WINSOR_UPPER_Q,
) -> tuple[float, np.ndarray, float, float]:
    """Apply expanding point-in-time 5th/95th percentile winsorization strictly on <= filing_date pool."""
    arr = np.asarray(reference_values, dtype=np.float64)
    p_low = float(np.percentile(arr, lower_q * 100.0))
    p_high = float(np.percentile(arr, upper_q * 100.0))
    arr_w = np.clip(arr, p_low, p_high)
    val_w = float(np.clip(float(value), p_low, p_high))
    return val_w, arr_w, p_low, p_high


def robust_pit_zscore(
    value: float | None,
    reference_values: list[float],
    clip_bound: float = Z_CLIP_BOUND,
    lower_q: float = WINSOR_LOWER_Q,
    upper_q: float = WINSOR_UPPER_Q,
) -> tuple[float | None, bool]:
    """Apply expanding PiT 5th/95th winsorization followed by clipped MAD robust z-score.

    Strictly uses only reference_values observed with filing_date <= current.filing_date.
    Returns (z_score, insufficient_sample_flag).
    """
    if value is None or math.isnan(value):
        return None, False
    clean = [float(v) for v in reference_values if v is not None and not math.isnan(v)]
    if len(clean) < MIN_NORM_SAMPLE:
        return 0.0, True

    val_w, arr_w, _, _ = winsorize_pit_value_and_pool(float(value), clean, lower_q=lower_q, upper_q=upper_q)
    med = float(np.median(arr_w))
    mad = float(np.median(np.abs(arr_w - med)))
    scale = 1.4826 * mad
    if scale <= 1e-12:
        std = float(np.std(arr_w, ddof=1)) if len(arr_w) > 1 else 0.0
        if std <= 1e-12:
            return 0.0, True
        scale = std

    z = (val_w - med) / scale
    return float(max(-clip_bound, min(clip_bound, z))), False


def classify_divergence_regime(
    fundamentals_score: float | None,
    tone_score: float | None,
    divergence_score: float | None,
) -> str:
    """Classify deterministic quantamental regime per SPEC.md Section 8.4."""
    if fundamentals_score is None or tone_score is None or divergence_score is None:
        return "INSUFFICIENT_DATA"
    if divergence_score >= DIVERGENCE_THRESHOLD and tone_score < 0.0:
        return "BEARISH_DIVERGENCE"
    if divergence_score <= -DIVERGENCE_THRESHOLD and tone_score > 0.0:
        return "BULLISH_DIVERGENCE"
    if (
        abs(divergence_score) < DIVERGENCE_THRESHOLD
        and fundamentals_score >= ALIGNED_THRESHOLD
        and tone_score >= ALIGNED_THRESHOLD
    ):
        return "ALIGNED_STRONG"
    if (
        abs(divergence_score) < DIVERGENCE_THRESHOLD
        and fundamentals_score <= -ALIGNED_THRESHOLD
        and tone_score <= -ALIGNED_THRESHOLD
    ):
        return "ALIGNED_WEAK"
    return "NEUTRAL"


def find_prior_comparable_filing(
    current: dict[str, Any],
    company_filings: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, bool]:
    """Find strictly prior YoY same-form comparable filing."""
    c_form = current["form_type"]
    c_pe = date.fromisoformat(current["period_end_date"])
    c_fd = current["filing_date"]
    c_fp = current["fiscal_period"]

    candidates: list[dict[str, Any]] = []
    for f in company_filings:
        if f["accession_number"] == current["accession_number"]:
            continue
        if f["form_type"] != c_form:
            continue
        if f["filing_date"] >= c_fd:
            continue
        p_pe = date.fromisoformat(f["period_end_date"])
        if p_pe >= c_pe:
            continue
        day_diff = (c_pe - p_pe).days
        if 270 <= day_diff <= 450:
            candidates.append(f)

    if not candidates:
        return None, False

    if c_form == "10-Q":
        exact = [f for f in candidates if f["fiscal_period"] == c_fp]
        if exact:
            exact.sort(key=lambda f: abs((c_pe - date.fromisoformat(f["period_end_date"])).days - 365))
            return exact[0], False
        near = [f for f in candidates if 320 <= (c_pe - date.fromisoformat(f["period_end_date"])).days <= 410]
        if near:
            near.sort(key=lambda f: abs((c_pe - date.fromisoformat(f["period_end_date"])).days - 365))
            return near[0], True
        return None, False

    candidates.sort(key=lambda f: abs((c_pe - date.fromisoformat(f["period_end_date"])).days - 365))
    return candidates[0], False


def find_prior_sequential_filing(
    current: dict[str, Any],
    company_filings: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Find immediately preceding PiT filing (~90d prior period_end_date, strictly filing_date < curr)."""
    c_pe = date.fromisoformat(current["period_end_date"])
    c_fd = current["filing_date"]
    matches = []
    for f in company_filings:
        if f["accession_number"] == current["accession_number"]:
            continue
        if f["filing_date"] >= c_fd:
            continue
        p_pe = date.fromisoformat(f["period_end_date"])
        diff = (c_pe - p_pe).days
        if 60 <= diff <= 125:
            matches.append((abs(diff - 91), f))
    if not matches:
        return None
    matches.sort(key=lambda x: x[0])
    return matches[0][1]


def find_prior_sequential_10q(
    current: dict[str, Any],
    company_filings: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Find strictly prior sequential 10-Q (Q2->Q1, Q3->Q2) for secondary MD&A QoQ drift."""
    if current["form_type"] != "10-Q" or current["fiscal_period"] not in {"Q2", "Q3"}:
        return None
    target_fp = "Q1" if current["fiscal_period"] == "Q2" else "Q2"
    c_pe = date.fromisoformat(current["period_end_date"])
    c_fd = current["filing_date"]
    matches = [
        f
        for f in company_filings
        if f["form_type"] == "10-Q"
        and f["fiscal_year"] == current["fiscal_year"]
        and f["fiscal_period"] == target_fp
        and f["filing_date"] < c_fd
        and date.fromisoformat(f["period_end_date"]) < c_pe
    ]
    if not matches:
        return None
    matches.sort(key=lambda f: f["filing_date"], reverse=True)
    return matches[0]


def _get_filing_fact(
    facts_by_accn: dict[str, list[dict[str, Any]]],
    accession_number: str,
    metric_name: str,
    period_type: str,
    is_comparative: int,
    target_period_end: str | None = None,
) -> dict[str, Any] | None:
    rows = [
        r
        for r in facts_by_accn.get(accession_number, [])
        if r["metric_name"] == metric_name
        and r["period_type"] == period_type
        and r["is_comparative"] == is_comparative
    ]
    if not rows:
        return None
    if target_period_end:
        t_dt = date.fromisoformat(target_period_end)
        near = [r for r in rows if abs((date.fromisoformat(r["period_end_date"]) - t_dt).days) <= 20]
        if not near:
            return None
        near.sort(key=lambda r: abs((date.fromisoformat(r["period_end_date"]) - t_dt).days))
        return near[0]
    rows.sort(key=lambda r: r["period_end_date"], reverse=True)
    return rows[0]


def _resolve_beginning_assets(
    current: dict[str, Any],
    prior_yoy: dict[str, Any] | None,
    prior_seq: dict[str, Any] | None,
    facts_by_accn: dict[str, list[dict[str, Any]]],
) -> float | None:
    """Resolve point-in-time beginning-of-period Total Assets for Average Total Assets denominator."""
    accn = current["accession_number"]
    form_type = current["form_type"]

    if form_type == "10-K":
        # 1) Same-filing comparative prior FY-end Balance Sheet (disclosed on current filing_date)
        comp = _get_filing_fact(facts_by_accn, accn, "total_assets", "INSTANT", 1)
        if comp is not None and comp["value"] > 0:
            return float(comp["value"])
        # 2) Prior PiT 10-K ending Total Assets
        if prior_yoy is not None:
            p_row = _get_filing_fact(facts_by_accn, prior_yoy["accession_number"], "total_assets", "INSTANT", 0)
            if p_row is not None and p_row["value"] > 0:
                return float(p_row["value"])
        return None

    # 10-Q: prefer immediately preceding quarter's PiT ending Total Assets (~90d prior)
    if prior_seq is not None:
        s_row = _get_filing_fact(facts_by_accn, prior_seq["accession_number"], "total_assets", "INSTANT", 0)
        if s_row is not None and s_row["value"] > 0:
            return float(s_row["value"])
    # Fallback: same-filing comparative Balance Sheet (prior FY-end) or prior YoY 10-Q
    comp = _get_filing_fact(facts_by_accn, accn, "total_assets", "INSTANT", 1)
    if comp is not None and comp["value"] > 0:
        return float(comp["value"])
    if prior_yoy is not None:
        p_row = _get_filing_fact(facts_by_accn, prior_yoy["accession_number"], "total_assets", "INSTANT", 0)
        if p_row is not None and p_row["value"] > 0:
            return float(p_row["value"])
    return None


def _compute_fundamental_metrics(
    current: dict[str, Any],
    prior: dict[str, Any] | None,
    prior_seq: dict[str, Any] | None,
    facts_by_accn: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Compute point-in-time fundamental shifts & Average-Total-Assets-scaled Sloan accruals."""
    accn = current["accession_number"]
    form_type = current["form_type"]
    fp = current["fiscal_period"]
    flow_ptype = "DURATION_FY" if form_type == "10-K" else "DURATION_Q"

    rev_c = _get_filing_fact(facts_by_accn, accn, "revenue", flow_ptype, 0)
    gp_c = _get_filing_fact(facts_by_accn, accn, "gross_profit", flow_ptype, 0)
    op_c = _get_filing_fact(facts_by_accn, accn, "operating_income", flow_ptype, 0)
    ni_c = _get_filing_fact(facts_by_accn, accn, "net_income", flow_ptype, 0)
    eps_c = _get_filing_fact(facts_by_accn, accn, "eps_diluted", flow_ptype, 0)
    assets_c = _get_filing_fact(facts_by_accn, accn, "total_assets", "INSTANT", 0)
    cfo_c = _get_filing_fact(facts_by_accn, accn, "operating_cash_flow", flow_ptype, 0)
    capex_c = _get_filing_fact(facts_by_accn, accn, "capex", flow_ptype, 0)

    cfo_basis: str | None = None
    if cfo_c is not None:
        if form_type == "10-K":
            cfo_basis = "FY_DIRECT"
        elif fp == "Q1":
            cfo_basis = "Q1_YTD"
        elif cfo_c["is_derived"] == 1:
            cfo_basis = f"{fp}_YTD_DIFF"
        else:
            cfo_basis = f"{fp}_DIRECT"

    # Average Total Assets & Sloan (1996) Accrual Ratio = (Net Income - OCF) / Avg Total Assets
    avg_total_assets: float | None = None
    accrual_ratio: float | None = None
    cash_quality: float | None = None

    if assets_c is not None and assets_c["value"] > 0:
        beg_assets = _resolve_beginning_assets(current, prior, prior_seq, facts_by_accn)
        if beg_assets is not None and beg_assets > 0:
            avg_total_assets = 0.5 * (float(assets_c["value"]) + beg_assets)
        else:
            avg_total_assets = float(assets_c["value"])

        if cfo_c is not None and ni_c is not None and avg_total_assets > 0:
            accrual_ratio = (float(ni_c["value"]) - float(cfo_c["value"])) / avg_total_assets
            cash_quality = -accrual_ratio

    fcf_margin: float | None = None
    if cfo_c is not None and capex_c is not None and rev_c is not None and rev_c["value"] > 0:
        fcf_margin = (cfo_c["value"] - abs(capex_c["value"])) / rev_c["value"]

    out: dict[str, Any] = {
        "yoy_basis": None,
        "rev_yoy": None,
        "gross_margin_delta": None,
        "op_margin_delta": None,
        "roa_delta": None,
        "eps_yoy": None,
        "avg_total_assets": avg_total_assets,
        "accrual_ratio": accrual_ratio,
        "cash_quality": cash_quality,
        "fcf_margin": fcf_margin,
        "cfo_discrete": cfo_c["value"] if cfo_c is not None else None,
        "cfo_basis": cfo_basis,
    }

    if prior is None:
        return out

    p_accn = prior["accession_number"]
    p_pe = prior["period_end_date"]

    def _prior_fact(metric: str, ptype: str) -> tuple[dict[str, Any] | None, str | None]:
        comp = _get_filing_fact(facts_by_accn, accn, metric, ptype, 1, target_period_end=p_pe)
        if comp is not None:
            return comp, "COMPARATIVE_IN_FILING"
        pit = _get_filing_fact(facts_by_accn, p_accn, metric, ptype, 0)
        if pit is not None:
            return pit, "PRIOR_PIT_FILING"
        return None, None

    rev_p, basis_rev = _prior_fact("revenue", flow_ptype)
    gp_p, _ = _prior_fact("gross_profit", flow_ptype)
    op_p, _ = _prior_fact("operating_income", flow_ptype)
    ni_p, _ = _prior_fact("net_income", flow_ptype)
    eps_p, _ = _prior_fact("eps_diluted", flow_ptype)
    assets_p = _get_filing_fact(facts_by_accn, p_accn, "total_assets", "INSTANT", 0)

    out["yoy_basis"] = basis_rev or "PRIOR_PIT_FILING"

    if rev_c is not None and rev_p is not None and rev_p["value"] > 0:
        out["rev_yoy"] = (rev_c["value"] - rev_p["value"]) / abs(rev_p["value"])

    if (
        gp_c is not None and gp_p is not None
        and rev_c is not None and rev_p is not None
        and rev_c["value"] > 0 and rev_p["value"] > 0
    ):
        out["gross_margin_delta"] = (gp_c["value"] / rev_c["value"]) - (gp_p["value"] / rev_p["value"])

    if (
        op_c is not None and op_p is not None
        and rev_c is not None and rev_p is not None
        and rev_c["value"] > 0 and rev_p["value"] > 0
    ):
        out["op_margin_delta"] = (op_c["value"] / rev_c["value"]) - (op_p["value"] / rev_p["value"])

    if (
        ni_c is not None and ni_p is not None
        and assets_c is not None and assets_p is not None
        and assets_c["value"] > 0 and assets_p["value"] > 0
    ):
        out["roa_delta"] = (ni_c["value"] / assets_c["value"]) - (ni_p["value"] / assets_p["value"])

    if eps_c is not None and eps_p is not None and eps_p["value"] > 0:
        out["eps_yoy"] = (eps_c["value"] - eps_p["value"]) / abs(eps_p["value"])

    return out


def compute_and_persist_qa_audit(
    conn: sqlite3.Connection,
    run_id: str,
    as_of_date: str,
) -> dict[str, Any]:
    """Compute, persist, and print the full Data QA Gate coverage audit (zero silent drops)."""
    now_iso = _utc_now_iso()
    conn.execute("DELETE FROM qa_coverage_audit")

    companies = conn.execute("SELECT cik, ticker FROM companies ORDER BY ticker ASC").fetchall()
    per_ticker_rows: list[dict[str, Any]] = []
    skipped_non_baseline: list[dict[str, Any]] = []

    tot = Counter()
    tot_metrics = Counter()

    for co in companies:
        cik = co["cik"]
        ticker = co["ticker"]
        fls = conn.execute(
            """
            SELECT accession_number, form_type, period_end_date, filing_date, parse_status
            FROM filings
            WHERE cik = ? AND is_amendment = 0 AND filing_date <= ?
            """,
            (cik, as_of_date),
        ).fetchall()
        n_ing = len(fls)
        if n_ing == 0:
            continue

        p_ok = sum(1 for r in fls if r["parse_status"] == "OK")
        p_part = sum(1 for r in fls if r["parse_status"] == "PARTIAL")
        p_err = sum(1 for r in fls if r["parse_status"] == "ERROR")

        # XBRL completeness on current-period facts
        has_rev = has_op = has_ni = has_cfo = has_assets = 0
        for fl in fls:
            pt = "DURATION_FY" if fl["form_type"] == "10-K" else "DURATION_Q"
            present = {
                (r["metric_name"], r["period_type"])
                for r in conn.execute(
                    "SELECT metric_name, period_type FROM xbrl_facts WHERE accession_number = ? AND is_comparative = 0",
                    (fl["accession_number"],),
                ).fetchall()
            }
            if ("revenue", pt) in present:
                has_rev += 1
            if ("operating_income", pt) in present:
                has_op += 1
            if ("net_income", pt) in present:
                has_ni += 1
            if ("operating_cash_flow", pt) in present:
                has_cfo += 1
            if ("total_assets", "INSTANT") in present:
                has_assets += 1

        # Sections coverage
        sec_rows = conn.execute(
            """
            SELECT fs.section_type, fs.section_status
            FROM filing_sections fs
            JOIN filings f ON f.accession_number = fs.accession_number
            WHERE f.cik = ? AND f.is_amendment = 0 AND f.filing_date <= ?
            """,
            (cik, as_of_date),
        ).fetchall()
        mda_ok = sum(1 for r in sec_rows if r["section_type"] == "MDA" and r["section_status"] == "OK")
        rf_ok = sum(1 for r in sec_rows if r["section_type"] == "RISK_FACTORS" and r["section_status"] == "OK")
        rf_miss = sum(1 for r in sec_rows if r["section_type"] == "RISK_FACTORS" and r["section_status"] == "MISSING")
        rf_nmc = sum(1 for r in sec_rows if r["section_type"] == "RISK_FACTORS" and r["section_status"] == "NO_MATERIAL_CHANGE")
        rf_short = sum(1 for r in sec_rows if r["section_type"] == "RISK_FACTORS" and r["section_status"] == "TOO_SHORT")

        # Signal coverage & explicit skipped rows audit
        sig_rows = conn.execute(
            """
            SELECT accession_number, form_type, period_end_date, filing_date,
                   prior_accession_number, accrual_ratio, rf_fallback_used,
                   divergence_score, divergence_regime, data_quality_flags_json
            FROM divergence_signals
            WHERE cik = ? AND run_id = ?
            """,
            (cik, run_id),
        ).fetchall()
        has_accrual = sum(1 for r in sig_rows if r["accrual_ratio"] is not None)
        rf_fb = sum(1 for r in sig_rows if r["rf_fallback_used"] == 1)
        sig_scored = sum(1 for r in sig_rows if r["divergence_score"] is not None)
        sig_baseline = sum(
            1 for r in sig_rows if r["divergence_score"] is None and r["prior_accession_number"] is None
        )
        sig_skip_other = sum(
            1 for r in sig_rows if r["divergence_score"] is None and r["prior_accession_number"] is not None
        )

        for r in sig_rows:
            if r["divergence_score"] is None and r["prior_accession_number"] is not None:
                skipped_non_baseline.append(
                    {
                        "ticker": ticker,
                        "accession_number": r["accession_number"],
                        "form_type": r["form_type"],
                        "period_end_date": r["period_end_date"],
                        "filing_date": r["filing_date"],
                        "flags": r["data_quality_flags_json"],
                    }
                )

        row_dict = {
            "ticker": ticker,
            "filings_discovered": n_ing,
            "filings_ingested": n_ing,
            "parse_ok_count": p_ok,
            "parse_partial_count": p_part,
            "parse_error_count": p_err,
            "xbrl_rev_pct": has_rev / n_ing,
            "xbrl_opinc_pct": has_op / n_ing,
            "xbrl_ni_pct": has_ni / n_ing,
            "xbrl_cfo_discrete_pct": has_cfo / n_ing,
            "xbrl_assets_pct": has_assets / n_ing,
            "xbrl_accrual_pct": has_accrual / n_ing,
            "mda_ok_pct": mda_ok / n_ing,
            "rf_ok_count": rf_ok,
            "rf_missing_count": rf_miss,
            "rf_no_change_count": rf_nmc,
            "rf_too_short_count": rf_short,
            "rf_fallback_signals": rf_fb,
            "signals_scored": sig_scored,
            "signals_baseline_unscored": sig_baseline,
            "signals_skipped_other": sig_skip_other,
            "updated_at": now_iso,
        }
        per_ticker_rows.append(row_dict)

        tot["n_ing"] += n_ing
        tot["p_ok"] += p_ok
        tot["p_part"] += p_part
        tot["p_err"] += p_err
        tot["rf_ok"] += rf_ok
        tot["rf_miss"] += rf_miss
        tot["rf_nmc"] += rf_nmc
        tot["rf_short"] += rf_short
        tot["rf_fb"] += rf_fb
        tot["sig_scored"] += sig_scored
        tot["sig_baseline"] += sig_baseline
        tot["sig_skip_other"] += sig_skip_other
        tot_metrics["rev"] += has_rev
        tot_metrics["op"] += has_op
        tot_metrics["ni"] += has_ni
        tot_metrics["cfo"] += has_cfo
        tot_metrics["assets"] += has_assets
        tot_metrics["accrual"] += has_accrual
        tot_metrics["mda_ok"] += mda_ok

    n_all = max(tot["n_ing"], 1)
    universe_row = {
        "ticker": "UNIVERSE_TOTAL",
        "filings_discovered": tot["n_ing"],
        "filings_ingested": tot["n_ing"],
        "parse_ok_count": tot["p_ok"],
        "parse_partial_count": tot["p_part"],
        "parse_error_count": tot["p_err"],
        "xbrl_rev_pct": tot_metrics["rev"] / n_all,
        "xbrl_opinc_pct": tot_metrics["op"] / n_all,
        "xbrl_ni_pct": tot_metrics["ni"] / n_all,
        "xbrl_cfo_discrete_pct": tot_metrics["cfo"] / n_all,
        "xbrl_assets_pct": tot_metrics["assets"] / n_all,
        "xbrl_accrual_pct": tot_metrics["accrual"] / n_all,
        "mda_ok_pct": tot_metrics["mda_ok"] / n_all,
        "rf_ok_count": tot["rf_ok"],
        "rf_missing_count": tot["rf_miss"],
        "rf_no_change_count": tot["rf_nmc"],
        "rf_too_short_count": tot["rf_short"],
        "rf_fallback_signals": tot["rf_fb"],
        "signals_scored": tot["sig_scored"],
        "signals_baseline_unscored": tot["sig_baseline"],
        "signals_skipped_other": tot["sig_skip_other"],
        "updated_at": now_iso,
    }

    for r in per_ticker_rows + [universe_row]:
        conn.execute(
            """
            INSERT INTO qa_coverage_audit (
                ticker, filings_discovered, filings_ingested, parse_ok_count, parse_partial_count,
                parse_error_count, xbrl_rev_pct, xbrl_opinc_pct, xbrl_ni_pct,
                xbrl_cfo_discrete_pct, xbrl_assets_pct, xbrl_accrual_pct, mda_ok_pct,
                rf_ok_count, rf_missing_count, rf_no_change_count, rf_too_short_count,
                rf_fallback_signals, signals_scored, signals_baseline_unscored,
                signals_skipped_other, updated_at
            ) VALUES (
                :ticker, :filings_discovered, :filings_ingested, :parse_ok_count, :parse_partial_count,
                :parse_error_count, :xbrl_rev_pct, :xbrl_opinc_pct, :xbrl_ni_pct,
                :xbrl_cfo_discrete_pct, :xbrl_assets_pct, :xbrl_accrual_pct, :mda_ok_pct,
                :rf_ok_count, :rf_missing_count, :rf_no_change_count, :rf_too_short_count,
                :rf_fallback_signals, :signals_scored, :signals_baseline_unscored,
                :signals_skipped_other, :updated_at
            )
            """,
            r,
        )
    conn.commit()

    # Print formatted Data QA Gate Audit to stdout
    print("\n" + "=" * 116)
    print("DATA QA GATE — FULL COVERAGE AUDIT (ZERO SILENT DROPS)")
    print("=" * 116)
    print(
        f"{'Ticker':<14} {'Fil':>4} {'OK':>3} {'Prt':>3} {'Err':>3} | "
        f"{'Rev%':>6} {'OpI%':>6} {'NI%':>6} {'CFO%':>6} {'Ast%':>6} {'Acc%':>6} | "
        f"{'MDA%':>6} | {'RFok':>4} {'RFms':>4} {'RFnc':>4} {'RFfb':>4} | "
        f"{'Scrd':>4} {'Base':>4} {'Skip':>4}"
    )
    print("-" * 116)
    for r in per_ticker_rows + [universe_row]:
        if r["ticker"] == "UNIVERSE_TOTAL":
            print("-" * 116)
        print(
            f"{r['ticker']:<14} {r['filings_ingested']:>4} {r['parse_ok_count']:>3} "
            f"{r['parse_partial_count']:>3} {r['parse_error_count']:>3} | "
            f"{r['xbrl_rev_pct']*100:>5.1f}% {r['xbrl_opinc_pct']*100:>5.1f}% "
            f"{r['xbrl_ni_pct']*100:>5.1f}% {r['xbrl_cfo_discrete_pct']*100:>5.1f}% "
            f"{r['xbrl_assets_pct']*100:>5.1f}% {r['xbrl_accrual_pct']*100:>5.1f}% | "
            f"{r['mda_ok_pct']*100:>5.1f}% | "
            f"{r['rf_ok_count']:>4} {r['rf_missing_count']:>4} "
            f"{r['rf_no_change_count']:>4} {r['rf_fallback_signals']:>4} | "
            f"{r['signals_scored']:>4} {r['signals_baseline_unscored']:>4} {r['signals_skipped_other']:>4}"
        )
    print("=" * 116)
    if skipped_non_baseline:
        print(f"Non-baseline skipped/unscored comparable rows ({len(skipped_non_baseline)}):")
        for sk in skipped_non_baseline:
            print(f"  - {sk['ticker']} {sk['form_type']} pe={sk['period_end_date']} fd={sk['filing_date']} flags={sk['flags']}")
    else:
        print("Non-baseline skipped comparable rows: 0 (100% of comparable filings scored; zero silent drops).")

    return {"universe": universe_row, "per_ticker": per_ticker_rows, "skipped_non_baseline": skipped_non_baseline}


def run_signal_pipeline(
    db_path: Path | str = DEFAULT_DB_PATH,
    as_of_date: str | None = None,
    lexicon_csv: Path | str | None = None,
    print_qa: bool = True,
) -> dict[str, Any]:
    """Execute full Phase 2 (v2) deterministic NLP, TF-IDF similarity, PiT winsorized z-scores, and QA Gate."""
    conn = get_db_connection(db_path)
    init_db(conn)

    lexicon = load_lm_lexicon(lexicon_csv)
    stopwords = build_tfidf_stopwords(lexicon.all_sentiment_words)

    if not as_of_date:
        max_row = conn.execute("SELECT MAX(filing_date) AS mx FROM filings").fetchone()
        as_of_date = max_row["mx"] if (max_row and max_row["mx"]) else date.today().isoformat()

    run_id = f"run_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    started_at = _utc_now_iso()

    filing_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT f.*, c.ticker, c.company_name, c.sic
            FROM filings f
            JOIN companies c ON c.cik = f.cik
            WHERE f.is_amendment = 0
              AND f.filing_date <= ?
            ORDER BY f.filing_date ASC, f.period_end_date ASC, f.accession_number ASC
            """,
            (as_of_date,),
        ).fetchall()
    ]

    universe_tickers = sorted({f["ticker"] for f in filing_rows})
    config_snapshot = {
        "version": "v2.0",
        "as_of_date": as_of_date,
        "excluded_financial_tickers": list(EXCLUDED_FINANCIAL_DOW_TICKERS),
        "fundamental_components": [
            {"metric": k, "sign": s, "weight": w} for k, s, w in FUNDAMENTAL_COMPONENTS
        ],
        "tone_components": [
            {"metric": k, "sign": s, "weight": w} for k, s, w in TONE_COMPONENTS
        ],
        "pit_winsor_quantiles": [WINSOR_LOWER_Q, WINSOR_UPPER_Q],
        "z_clip_bound": Z_CLIP_BOUND,
        "min_norm_sample": MIN_NORM_SAMPLE,
        "divergence_threshold": DIVERGENCE_THRESHOLD,
        "aligned_threshold": ALIGNED_THRESHOLD,
        "zero_black_box_ml": True,
    }

    conn.execute(
        """
        INSERT INTO pipeline_runs (
            run_id, started_at, status, as_of_date, universe_json,
            lexicon_version, lexicon_sha256, config_json, filings_ingested, signals_computed
        ) VALUES (?, ?, 'RUNNING', ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            run_id, started_at, as_of_date, json.dumps(universe_tickers),
            lexicon.version, lexicon.sha256, json.dumps(config_snapshot), len(filing_rows),
        ),
    )
    conn.commit()

    accn_set = {f["accession_number"] for f in filing_rows}
    sections_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in conn.execute(
        """
        SELECT fs.*, f.form_type, f.filing_date, f.period_end_date
        FROM filing_sections fs
        JOIN filings f ON f.accession_number = fs.accession_number
        WHERE f.is_amendment = 0 AND f.filing_date <= ?
        """,
        (as_of_date,),
    ).fetchall():
        d = dict(row)
        sections_by_key[(d["accession_number"], d["section_type"])] = d

    facts_by_accn: dict[str, list[dict[str, Any]]] = {}
    for row in conn.execute("SELECT * FROM xbrl_facts WHERE filing_date <= ?", (as_of_date,)).fetchall():
        d = dict(row)
        if d["accession_number"] in accn_set:
            facts_by_accn.setdefault(d["accession_number"], []).append(d)

    # 1. Deterministic Loughran-McDonald Tone Counts
    lm_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    tfidf_tokens_by_key: dict[tuple[str, str], Counter[str]] = {}
    now_iso = _utc_now_iso()

    for key, sec in sections_by_key.items():
        if sec["section_status"] != "OK" or not sec.get("clean_text"):
            continue
        metrics = compute_lm_metrics(sec["clean_text"], lexicon)
        lm_by_key[key] = metrics
        tfidf_tokens_by_key[key] = _tokenize_for_tfidf(sec["clean_text"], stopwords)

        conn.execute(
            """
            INSERT INTO lm_tone_metrics (
                accession_number, section_type, lexicon_version, lexicon_sha256,
                total_words, lm_matched_words, neg_count, pos_count, unc_count, lit_count,
                strong_modal_count, weak_modal_count, constraining_count,
                net_tone, net_spread, neg_pct, pos_pct, unc_pct, lit_pct,
                strong_modal_pct, weak_modal_pct, constraining_pct, caution_pct, risk_lex_pct,
                computed_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            ON CONFLICT(accession_number, section_type) DO UPDATE SET
                lexicon_version = excluded.lexicon_version,
                lexicon_sha256 = excluded.lexicon_sha256,
                total_words = excluded.total_words,
                lm_matched_words = excluded.lm_matched_words,
                neg_count = excluded.neg_count,
                pos_count = excluded.pos_count,
                unc_count = excluded.unc_count,
                lit_count = excluded.lit_count,
                strong_modal_count = excluded.strong_modal_count,
                weak_modal_count = excluded.weak_modal_count,
                constraining_count = excluded.constraining_count,
                net_tone = excluded.net_tone,
                net_spread = excluded.net_spread,
                neg_pct = excluded.neg_pct,
                pos_pct = excluded.pos_pct,
                unc_pct = excluded.unc_pct,
                lit_pct = excluded.lit_pct,
                strong_modal_pct = excluded.strong_modal_pct,
                weak_modal_pct = excluded.weak_modal_pct,
                constraining_pct = excluded.constraining_pct,
                caution_pct = excluded.caution_pct,
                risk_lex_pct = excluded.risk_lex_pct,
                computed_at = excluded.computed_at
            """,
            (
                key[0], key[1], lexicon.version, lexicon.sha256,
                metrics["total_words"], metrics["lm_matched_words"],
                metrics["neg_count"], metrics["pos_count"], metrics["unc_count"], metrics["lit_count"],
                metrics["strong_modal_count"], metrics["weak_modal_count"], metrics["constraining_count"],
                metrics["net_tone"], metrics["net_spread"], metrics["neg_pct"], metrics["pos_pct"],
                metrics["unc_pct"], metrics["lit_pct"], metrics["strong_modal_pct"],
                metrics["weak_modal_pct"], metrics["constraining_pct"],
                metrics["caution_pct"], metrics["risk_lex_pct"], now_iso,
            ),
        )
    conn.commit()

    # 2. Group filings & build incremental PiT corpus DF index
    filings_by_cik: dict[str, list[dict[str, Any]]] = {}
    filings_by_date: dict[str, list[dict[str, Any]]] = {}
    for f in filing_rows:
        filings_by_cik.setdefault(f["cik"], []).append(f)
        filings_by_date.setdefault(f["filing_date"], []).append(f)

    corpus_df: dict[tuple[str, str], Counter[str]] = {}
    corpus_docs: dict[tuple[str, str], int] = {}
    raw_records: list[dict[str, Any]] = []
    similarity_written = 0

    for fd in sorted(filings_by_date.keys()):
        day_filings = filings_by_date[fd]
        for f in day_filings:
            accn = f["accession_number"]
            ftype = f["form_type"]
            for sec_type in ("MDA", "RISK_FACTORS"):
                toks = tfidf_tokens_by_key.get((accn, sec_type))
                if toks:
                    ckey = (ftype, sec_type)
                    corpus_docs[ckey] = corpus_docs.get(ckey, 0) + 1
                    corpus_df.setdefault(ckey, Counter()).update(toks.keys())

        for f in day_filings:
            accn = f["accession_number"]
            ftype = f["form_type"]
            flags: list[str] = []

            prior_yoy, cal_shift = find_prior_comparable_filing(f, filings_by_cik[f["cik"]])
            prior_seq = find_prior_sequential_filing(f, filings_by_cik[f["cik"]])
            if cal_shift:
                flags.append("FISCAL_CALENDAR_SHIFT")

            # Secondary QOQ_SEQUENTIAL MD&A similarity for 10-Q
            prior_qoq = find_prior_sequential_10q(f, filings_by_cik[f["cik"]])
            if prior_qoq is not None:
                c_toks = tfidf_tokens_by_key.get((accn, "MDA"))
                p_toks = tfidf_tokens_by_key.get((prior_qoq["accession_number"], "MDA"))
                if c_toks and p_toks:
                    ckey = (ftype, "MDA")
                    sim_qoq = compute_pit_tfidf_similarity(
                        c_toks, p_toks, corpus_df.get(ckey, Counter()), corpus_docs.get(ckey, 2), lexicon
                    )
                    c_wc = sections_by_key[(accn, "MDA")]["clean_word_count"]
                    p_wc = sections_by_key[(prior_qoq["accession_number"], "MDA")]["clean_word_count"]
                    wc_delta = (c_wc - p_wc) / p_wc if p_wc > 0 else None
                    conn.execute(
                        """
                        INSERT INTO similarity_metrics (
                            accession_number, prior_accession_number, section_type, comparison_basis,
                            corpus_cutoff_date, corpus_doc_count, tfidf_cosine_sim, disclosure_drift,
                            jaccard_sim, word_count_delta_pct, top_added_terms_json, top_removed_terms_json,
                            computed_at
                        ) VALUES (?, ?, 'MDA', 'QOQ_SEQUENTIAL', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(accession_number, section_type, comparison_basis) DO UPDATE SET
                            prior_accession_number = excluded.prior_accession_number,
                            corpus_cutoff_date = excluded.corpus_cutoff_date,
                            corpus_doc_count = excluded.corpus_doc_count,
                            tfidf_cosine_sim = excluded.tfidf_cosine_sim,
                            disclosure_drift = excluded.disclosure_drift,
                            jaccard_sim = excluded.jaccard_sim,
                            word_count_delta_pct = excluded.word_count_delta_pct,
                            top_added_terms_json = excluded.top_added_terms_json,
                            top_removed_terms_json = excluded.top_removed_terms_json,
                            computed_at = excluded.computed_at
                        """,
                        (
                            accn, prior_qoq["accession_number"], fd, corpus_docs.get(ckey, 2),
                            sim_qoq["tfidf_cosine_sim"], sim_qoq["disclosure_drift"],
                            sim_qoq["jaccard_sim"], wc_delta,
                            json.dumps(sim_qoq["top_added_terms"]), json.dumps(sim_qoq["top_removed_terms"]),
                            now_iso,
                        ),
                    )
                    similarity_written += 1

            # Primary YOY_SAME_FORM comparison
            sim_yoy_by_sec: dict[str, dict[str, Any]] = {}
            if prior_yoy is not None:
                p_accn = prior_yoy["accession_number"]
                for sec_type in ("MDA", "RISK_FACTORS"):
                    c_toks = tfidf_tokens_by_key.get((accn, sec_type))
                    p_toks = tfidf_tokens_by_key.get((p_accn, sec_type))
                    if c_toks and p_toks:
                        ckey = (ftype, sec_type)
                        doc_cnt = corpus_docs.get(ckey, 2)
                        if doc_cnt < LOW_CORPUS_IDF_THRESHOLD and f"LOW_CORPUS_IDF_{sec_type}" not in flags:
                            flags.append(f"LOW_CORPUS_IDF_{sec_type}")
                        sim_res = compute_pit_tfidf_similarity(
                            c_toks, p_toks, corpus_df.get(ckey, Counter()), doc_cnt, lexicon
                        )
                        sim_yoy_by_sec[sec_type] = sim_res
                        c_wc = sections_by_key[(accn, sec_type)]["clean_word_count"]
                        p_wc = sections_by_key[(p_accn, sec_type)]["clean_word_count"]
                        wc_delta = (c_wc - p_wc) / p_wc if p_wc > 0 else None

                        conn.execute(
                            """
                            INSERT INTO similarity_metrics (
                                accession_number, prior_accession_number, section_type, comparison_basis,
                                corpus_cutoff_date, corpus_doc_count, tfidf_cosine_sim, disclosure_drift,
                                jaccard_sim, word_count_delta_pct, top_added_terms_json, top_removed_terms_json,
                                computed_at
                            ) VALUES (?, ?, ?, 'YOY_SAME_FORM', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(accession_number, section_type, comparison_basis) DO UPDATE SET
                                prior_accession_number = excluded.prior_accession_number,
                                corpus_cutoff_date = excluded.corpus_cutoff_date,
                                corpus_doc_count = excluded.corpus_doc_count,
                                tfidf_cosine_sim = excluded.tfidf_cosine_sim,
                                disclosure_drift = excluded.disclosure_drift,
                                jaccard_sim = excluded.jaccard_sim,
                                word_count_delta_pct = excluded.word_count_delta_pct,
                                top_added_terms_json = excluded.top_added_terms_json,
                                top_removed_terms_json = excluded.top_removed_terms_json,
                                computed_at = excluded.computed_at
                            """,
                            (
                                accn, p_accn, sec_type, fd, doc_cnt,
                                sim_res["tfidf_cosine_sim"], sim_res["disclosure_drift"],
                                sim_res["jaccard_sim"], wc_delta,
                                json.dumps(sim_res["top_added_terms"]), json.dumps(sim_res["top_removed_terms"]),
                                now_iso,
                            ),
                        )
                        similarity_written += 1

            mda_lm_c = lm_by_key.get((accn, "MDA"))
            mda_lm_p = lm_by_key.get((prior_yoy["accession_number"], "MDA")) if prior_yoy else None
            rf_lm_c = lm_by_key.get((accn, "RISK_FACTORS"))
            rf_lm_p = lm_by_key.get((prior_yoy["accession_number"], "RISK_FACTORS")) if prior_yoy else None

            mda_net_tone = mda_lm_c["net_tone"] if mda_lm_c else None
            mda_neg_pct = mda_lm_c["neg_pct"] if mda_lm_c else None
            mda_net_tone_delta = (mda_lm_c["net_tone"] - mda_lm_p["net_tone"]) if (mda_lm_c and mda_lm_p) else None
            mda_neg_pct_delta = (mda_lm_c["neg_pct"] - mda_lm_p["neg_pct"]) if (mda_lm_c and mda_lm_p) else None
            mda_caution_pct_delta = (
                (mda_lm_c["caution_pct"] - mda_lm_p["caution_pct"]) if (mda_lm_c and mda_lm_p) else None
            )

            rf_sec_c = sections_by_key.get((accn, "RISK_FACTORS"))
            rf_sec_status = rf_sec_c["section_status"] if rf_sec_c else "MISSING"
            rf_neg_pct_delta = (rf_lm_c["neg_pct"] - rf_lm_p["neg_pct"]) if (rf_lm_c and rf_lm_p) else None
            rf_sim = sim_yoy_by_sec.get("RISK_FACTORS")
            rf_fallback_used = 0
            if prior_yoy is not None and (rf_neg_pct_delta is None or rf_sim is None):
                rf_fallback_used = 1
                flags.append(f"RF_FALLBACK_MDA_ONLY({rf_sec_status})")

            if prior_yoy is None:
                flags.append("NO_PRIOR_COMPARABLE_FILING")

            fund = _compute_fundamental_metrics(f, prior_yoy, prior_seq, facts_by_accn)
            if fund["cfo_discrete"] is None:
                flags.append("MISSING_DISCRETE_CFO")

            mda_sim = sim_yoy_by_sec.get("MDA")
            raw_records.append(
                {
                    "filing": f,
                    "prior_accession_number": prior_yoy["accession_number"] if prior_yoy else None,
                    "flags": flags,
                    **fund,
                    "mda_net_tone": mda_net_tone,
                    "mda_net_tone_delta": mda_net_tone_delta,
                    "mda_neg_pct": mda_neg_pct,
                    "mda_neg_pct_delta": mda_neg_pct_delta,
                    "mda_caution_pct_delta": mda_caution_pct_delta,
                    "mda_tfidf_cosine_sim": mda_sim["tfidf_cosine_sim"] if mda_sim else None,
                    "mda_disclosure_drift": mda_sim["disclosure_drift"] if mda_sim else None,
                    "rf_neg_pct_delta": rf_neg_pct_delta,
                    "rf_tfidf_cosine_sim": rf_sim["tfidf_cosine_sim"] if rf_sim else None,
                    "rf_disclosure_drift": rf_sim["disclosure_drift"] if rf_sim else None,
                    "rf_fallback_used": rf_fallback_used,
                }
            )
    conn.commit()

    # 3. Expanding PiT 5th/95th Winsorization + Robust Z-Scores (strictly filing_date <= t)
    pit_history: dict[str, list[float]] = {
        k: [] for k in ([c[0] for c in FUNDAMENTAL_COMPONENTS] + [c[0] for c in TONE_COMPONENTS])
    }

    records_by_date: dict[str, list[dict[str, Any]]] = {}
    for rec in raw_records:
        records_by_date.setdefault(rec["filing"]["filing_date"], []).append(rec)

    signals_written = 0
    regime_counts: Counter[str] = Counter()

    for fd in sorted(records_by_date.keys()):
        day_recs = records_by_date[fd]
        for rec in day_recs:
            for k in pit_history:
                v = rec.get(k)
                if v is not None and not math.isnan(v):
                    pit_history[k].append(float(v))

        for rec in day_recs:
            f = rec["filing"]
            flags = list(rec["flags"])
            norm_low_flag = False

            # Pillar 1: Fundamentals Score (F) with Average-Total-Assets Accrual Ratio
            f_num = 0.0
            f_wsum = 0.0
            for m_key, sign, weight in FUNDAMENTAL_COMPONENTS:
                val = rec.get(m_key)
                if val is None:
                    continue
                z, low_n = robust_pit_zscore(val, pit_history[m_key])
                if low_n:
                    norm_low_flag = True
                if z is not None:
                    f_num += weight * (sign * z)
                    f_wsum += weight

            fundamentals_score = (f_num / f_wsum) if (rec["prior_accession_number"] and f_wsum >= 0.50) else None

            # Pillar 2: Management Tone & Disclosure Stability Score (T)
            t_num = 0.0
            t_wsum = 0.0
            for m_key, sign, weight in TONE_COMPONENTS:
                val = rec.get(m_key)
                if val is None:
                    continue
                z, low_n = robust_pit_zscore(val, pit_history[m_key])
                if low_n:
                    norm_low_flag = True
                if z is not None:
                    t_num += weight * (sign * z)
                    t_wsum += weight

            tone_score = (t_num / t_wsum) if (rec["prior_accession_number"] and t_wsum >= 0.50) else None

            if norm_low_flag and "INSUFFICIENT_NORM_SAMPLE" not in flags:
                flags.append("INSUFFICIENT_NORM_SAMPLE")

            divergence_score = (
                fundamentals_score - tone_score
                if (fundamentals_score is not None and tone_score is not None)
                else None
            )
            regime = classify_divergence_regime(fundamentals_score, tone_score, divergence_score)
            regime_counts[regime] += 1

            conn.execute(
                """
                INSERT INTO divergence_signals (
                    accession_number, prior_accession_number, cik, ticker, form_type,
                    period_end_date, filing_date, as_of_cutoff_date, yoy_basis,
                    rev_yoy, gross_margin_delta, op_margin_delta, roa_delta, eps_yoy,
                    avg_total_assets, accrual_ratio, cash_quality, fcf_margin, cfo_discrete, cfo_basis,
                    mda_net_tone, mda_net_tone_delta, mda_neg_pct, mda_neg_pct_delta,
                    mda_caution_pct_delta, mda_tfidf_cosine_sim, mda_disclosure_drift,
                    rf_neg_pct_delta, rf_tfidf_cosine_sim, rf_disclosure_drift, rf_fallback_used,
                    winsor_p05_p95_applied,
                    fundamentals_score, tone_score, divergence_score, divergence_regime,
                    data_quality_flags_json, run_id, computed_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    1,
                    ?, ?, ?, ?,
                    ?, ?, ?
                )
                ON CONFLICT(accession_number, as_of_cutoff_date) DO UPDATE SET
                    prior_accession_number = excluded.prior_accession_number,
                    yoy_basis = excluded.yoy_basis,
                    rev_yoy = excluded.rev_yoy,
                    gross_margin_delta = excluded.gross_margin_delta,
                    op_margin_delta = excluded.op_margin_delta,
                    roa_delta = excluded.roa_delta,
                    eps_yoy = excluded.eps_yoy,
                    avg_total_assets = excluded.avg_total_assets,
                    accrual_ratio = excluded.accrual_ratio,
                    cash_quality = excluded.cash_quality,
                    fcf_margin = excluded.fcf_margin,
                    cfo_discrete = excluded.cfo_discrete,
                    cfo_basis = excluded.cfo_basis,
                    mda_net_tone = excluded.mda_net_tone,
                    mda_net_tone_delta = excluded.mda_net_tone_delta,
                    mda_neg_pct = excluded.mda_neg_pct,
                    mda_neg_pct_delta = excluded.mda_neg_pct_delta,
                    mda_caution_pct_delta = excluded.mda_caution_pct_delta,
                    mda_tfidf_cosine_sim = excluded.mda_tfidf_cosine_sim,
                    mda_disclosure_drift = excluded.mda_disclosure_drift,
                    rf_neg_pct_delta = excluded.rf_neg_pct_delta,
                    rf_tfidf_cosine_sim = excluded.rf_tfidf_cosine_sim,
                    rf_disclosure_drift = excluded.rf_disclosure_drift,
                    rf_fallback_used = excluded.rf_fallback_used,
                    winsor_p05_p95_applied = 1,
                    fundamentals_score = excluded.fundamentals_score,
                    tone_score = excluded.tone_score,
                    divergence_score = excluded.divergence_score,
                    divergence_regime = excluded.divergence_regime,
                    data_quality_flags_json = excluded.data_quality_flags_json,
                    run_id = excluded.run_id,
                    computed_at = excluded.computed_at
                """,
                (
                    f["accession_number"], rec["prior_accession_number"], f["cik"], f["ticker"],
                    f["form_type"], f["period_end_date"], f["filing_date"], as_of_date, rec["yoy_basis"],
                    rec["rev_yoy"], rec["gross_margin_delta"], rec["op_margin_delta"],
                    rec["roa_delta"], rec["eps_yoy"],
                    rec["avg_total_assets"], rec["accrual_ratio"], rec["cash_quality"],
                    rec["fcf_margin"], rec["cfo_discrete"], rec["cfo_basis"],
                    rec["mda_net_tone"], rec["mda_net_tone_delta"], rec["mda_neg_pct"],
                    rec["mda_neg_pct_delta"], rec["mda_caution_pct_delta"],
                    rec["mda_tfidf_cosine_sim"], rec["mda_disclosure_drift"],
                    rec["rf_neg_pct_delta"], rec["rf_tfidf_cosine_sim"], rec["rf_disclosure_drift"],
                    rec["rf_fallback_used"],
                    fundamentals_score, tone_score, divergence_score, regime,
                    json.dumps(flags), run_id, now_iso,
                ),
            )
            signals_written += 1

    conn.execute(
        """
        UPDATE pipeline_runs
        SET completed_at = ?, status = 'SUCCESS', signals_computed = ?, notes = ?
        WHERE run_id = ?
        """,
        (
            _utc_now_iso(), signals_written,
            f"v2 | tickers={len(universe_tickers)}, LM_sections={len(lm_by_key)}, similarity_pairs={similarity_written}",
            run_id,
        ),
    )
    conn.commit()

    qa_report = compute_and_persist_qa_audit(conn, run_id=run_id, as_of_date=as_of_date) if print_qa else None
    conn.close()

    summary = {
        "run_id": run_id,
        "as_of_date": as_of_date,
        "lexicon_version": lexicon.version,
        "lexicon_sha256": lexicon.sha256,
        "tickers_count": len(universe_tickers),
        "filings_processed": len(filing_rows),
        "lm_sections_scored": len(lm_by_key),
        "similarity_pairs": similarity_written,
        "signals_written": signals_written,
        "regime_counts": dict(regime_counts),
        "qa_report": qa_report,
    }
    print(f"\n[Phase 2 v2 Complete] run_id={run_id} | as_of={as_of_date} | tickers={len(universe_tickers)}")
    print(f"  Lexicon: {lexicon.version} (sha256={lexicon.sha256[:16]}...)")
    print(
        f"  Processed: filings={len(filing_rows)}, lm_sections={len(lm_by_key)}, "
        f"similarity_pairs={similarity_written}, signals={signals_written}"
    )
    print(f"  Regime distribution: {dict(regime_counts)}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 2 (v2): Deterministic LM tone, PiT TF-IDF, winsorized PiT z-scores, and QA Gate.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to SQLite DB")
    parser.add_argument("--as-of", type=str, default=None, help="Point-in-time cutoff date YYYY-MM-DD")
    parser.add_argument("--lexicon-csv", type=Path, default=None, help="Optional path to SRAF LM Master Dictionary CSV")
    args = parser.parse_args()
    run_signal_pipeline(db_path=args.db, as_of_date=args.as_of, lexicon_csv=args.lexicon_csv)


if __name__ == "__main__":
    main()
