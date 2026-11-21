"""Unit and Live v2 Audit Tests for the SEC EDGAR Quantamental Divergence Engine.

Verifies:
1. Canonical Loughran-McDonald dictionary loading & strict SRAF value > 0 semantics.
2. Deterministic TF-IDF cosine similarity & term attribution mathematical invariants.
3. Section boilerplate classification (10-Q Risk Factors MISSING / NO_MATERIAL_CHANGE).
4. YTD-standardized 10-Q operating cash flow differencing (Q2, Q3, Q4).
5. Expanding PiT 5th/95th percentile winsorization & strict zero-lookahead invariance.
6. Average-Total-Assets-scaled Sloan accrual ratio ((NI - OCF) / Avg Total Assets).
7. Zero-leakage post-filing return alignment strictly after SEC acceptance_datetime.
8. 26-ticker non-financial Dow 30 universe guardrail (excluding AXP, GS, JPM, TRV, V).
9. Live v2 audit on data/edgar_divergence.db, outputs/divergence_report.xlsx, and outputs/charts/.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import openpyxl
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common import (  # noqa: E402
    DEFAULT_CHARTS_DIR,
    DEFAULT_DB_PATH,
    DEFAULT_REPORT_PATH,
    DOW_26_NON_FINANCIAL_TICKERS,
    EXCLUDED_FINANCIAL_DOW_TICKERS,
    classify_section_status,
    clean_narrative_text,
    get_db_connection,
    init_db,
    sha256_text,
    tokenize_words,
)


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ingest_mod = _load_module("ingest_edgar", "src/01_ingest_edgar.py")
signals_mod = _load_module("compute_signals", "src/02_compute_signals.py")
returns_mod = _load_module("evaluate_returns", "src/04_evaluate_returns.py")

ET_TZ = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# 1. Universe Guardrail (26 Non-Financial Dow 30; Excludes AXP, GS, JPM, TRV, V)
# ---------------------------------------------------------------------------


def test_non_financial_dow_26_universe_guardrail(tmp_path: Path):
    assert len(DOW_26_NON_FINANCIAL_TICKERS) == 26
    assert len(set(DOW_26_NON_FINANCIAL_TICKERS)) == 26
    assert set(EXCLUDED_FINANCIAL_DOW_TICKERS) == {"AXP", "GS", "JPM", "TRV", "V"}
    assert set(DOW_26_NON_FINANCIAL_TICKERS).isdisjoint(set(EXCLUDED_FINANCIAL_DOW_TICKERS))

    with pytest.raises(ValueError, match="Excluded Dow financial"):
        ingest_mod.ingest_universe(tickers=["AAPL", "JPM"], db_path=tmp_path / "blocked.db")


# ---------------------------------------------------------------------------
# 2. Loughran-McDonald Lexicon & Tone Unit Tests
# ---------------------------------------------------------------------------


def test_lm_lexicon_canonical_loading_and_removed_year_exclusion(tmp_path: Path):
    lex = signals_mod.load_lm_lexicon()
    assert len(lex.negative) >= 2000
    assert len(lex.positive) >= 300
    assert len(lex.uncertainty) >= 250
    assert len(lex.litigious) >= 800
    assert len(lex.constraining) >= 150
    assert len(lex.strong_modal) >= 15
    assert len(lex.weak_modal) >= 20
    assert len(lex.sha256) == 64

    custom_csv = tmp_path / "custom_lm.csv"
    custom_csv.write_text(
        "Word,Negative,Positive,Uncertainty,Litigious,Strong_Modal,Weak_Modal,Constraining\n"
        "ADVERSE,2009,0,0,0,0,0,0\n"
        "REMOVEDNEG,-2020,0,0,0,0,0,0\n"
        "STRONGPOS,0,2014,0,0,0,0,0\n"
        "UNCERTAIN,0,0,2009,0,0,2009,0\n"
        "LAWSUIT,0,0,0,2009,0,0,2015\n",
        encoding="utf-8",
    )
    custom_lex = signals_mod.load_lm_lexicon(custom_csv)
    assert "ADVERSE" in custom_lex.negative
    assert "REMOVEDNEG" not in custom_lex.negative
    assert "STRONGPOS" in custom_lex.positive
    assert "UNCERTAIN" in custom_lex.uncertainty and "UNCERTAIN" in custom_lex.weak_modal
    assert "LAWSUIT" in custom_lex.litigious and "LAWSUIT" in custom_lex.constraining

    sample_text = "Strongpos growth offset adverse conditions and removedneg lawsuit uncertain demand."
    metrics = signals_mod.compute_lm_metrics(sample_text, custom_lex)
    assert metrics["neg_count"] == 1
    assert metrics["pos_count"] == 1
    assert metrics["unc_count"] == 1
    assert metrics["lit_count"] == 1
    assert metrics["weak_modal_count"] == 1
    assert metrics["constraining_count"] == 1
    assert metrics["net_tone"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 3. TF-IDF Cosine Similarity Mathematical Invariants
# ---------------------------------------------------------------------------


def test_pit_tfidf_similarity_invariants():
    lex = signals_mod.load_lm_lexicon()
    c1 = Counter({"revenue": 5, "growth": 4, "margin": 3, "risk": 2})
    c2 = Counter({"revenue": 5, "growth": 4, "margin": 3, "risk": 2})
    c_disjoint = Counter({"litigation": 4, "impairment": 3, "recession": 2})
    df_map = Counter({"revenue": 10, "growth": 8, "margin": 6, "risk": 5, "litigation": 2, "impairment": 1, "recession": 1})

    same = signals_mod.compute_pit_tfidf_similarity(c1, c2, df_map, 12, lex)
    assert same["tfidf_cosine_sim"] == pytest.approx(1.0, abs=1e-9)
    assert same["disclosure_drift"] == pytest.approx(0.0, abs=1e-9)
    assert same["jaccard_sim"] == pytest.approx(1.0, abs=1e-9)

    disj = signals_mod.compute_pit_tfidf_similarity(c_disjoint, c1, df_map, 12, lex)
    assert disj["tfidf_cosine_sim"] == pytest.approx(0.0, abs=1e-9)
    assert disj["disclosure_drift"] == pytest.approx(1.0, abs=1e-9)
    added_terms = {item["term"] for item in disj["top_added_terms"]}
    assert "litigation" in added_terms
    lit_entry = next(i for i in disj["top_added_terms"] if i["term"] == "litigation")
    assert "Litigious" in lit_entry["lm_categories"]


# ---------------------------------------------------------------------------
# 4. Section Boilerplate Classification & Cleaning
# ---------------------------------------------------------------------------


def test_section_boilerplate_and_cleaning():
    assert classify_section_status("RISK_FACTORS", "10-Q", "", 0) == "MISSING"

    cat_boilerplate = (
        "Item 1A. Risk Factors. There have been no material changes to the risk factors "
        "we previously disclosed in our Annual Report on Form 10-K for the year ended December 31, 2025."
    )
    cleaned = clean_narrative_text(cat_boilerplate)
    wc = len(tokenize_words(cleaned))
    assert classify_section_status("RISK_FACTORS", "10-Q", cleaned, wc) == "NO_MATERIAL_CHANGE"

    html_mda = (
        "<div><p>Revenue increased due to strong cloud demand across enterprise accounts.</p>"
        "<table><tr><td>2026</td><td>$12,345</td><td>$10,200</td><td>21.0%</td></tr></table>"
        "<p>Management anticipates disciplined operating leverage despite macro uncertainty.</p></div>"
    )
    cleaned_mda = clean_narrative_text(html_mda)
    assert "strong cloud demand" in cleaned_mda
    assert "12,345" not in cleaned_mda


# ---------------------------------------------------------------------------
# 5. Expanding PiT 5th/95th Winsorization Unit Test
# ---------------------------------------------------------------------------


def test_pit_expanding_5_95_winsorization():
    # 20 values: 18 moderate in [0.01..0.18], 1 extreme negative (-10.0), 1 extreme positive (+10.0)
    pool_t1 = [-10.0] + [i * 0.01 for i in range(1, 19)] + [10.0]
    val_w, arr_w, p05, p95 = signals_mod.winsorize_pit_value_and_pool(10.0, pool_t1, 0.05, 0.95)
    expected_p05 = float(np.percentile(pool_t1, 5))
    expected_p95 = float(np.percentile(pool_t1, 95))

    assert p05 == pytest.approx(expected_p05)
    assert p95 == pytest.approx(expected_p95)
    assert val_w == pytest.approx(expected_p95)
    assert float(arr_w.max()) == pytest.approx(expected_p95)
    assert float(arr_w.min()) == pytest.approx(expected_p05)
    assert val_w < 1.0  # Extreme +10.0 outlier clamped cleanly to 95th percentile!

    # Extreme value above p95 must produce identical winsorized z-score as exact p95
    z_extreme, low_1 = signals_mod.robust_pit_zscore(999.0, pool_t1)
    z_p95, low_2 = signals_mod.robust_pit_zscore(expected_p95, pool_t1)
    assert not low_1 and not low_2
    assert z_extreme == pytest.approx(z_p95, abs=1e-12)


# ---------------------------------------------------------------------------
# 6. Average-Total-Assets-Scaled Accrual Ratio Unit Test
# ---------------------------------------------------------------------------


def test_average_total_assets_scaled_accrual_ratio():
    # Beginning assets = 1000 (from prior filing), Ending assets = 1400 -> Avg Total Assets = 1200
    # Net Income = 180, Discrete OCF = 60 -> Accrual Ratio = (180 - 60) / 1200 = +0.10
    curr = {
        "accession_number": "acc-2025-fy",
        "form_type": "10-K",
        "fiscal_period": "FY",
        "period_end_date": "2025-12-31",
        "filing_date": "2026-02-15",
    }
    prior = {
        "accession_number": "acc-2024-fy",
        "form_type": "10-K",
        "fiscal_period": "FY",
        "period_end_date": "2024-12-31",
        "filing_date": "2025-02-15",
    }
    facts_by_accn = {
        "acc-2025-fy": [
            {"metric_name": "revenue", "period_type": "DURATION_FY", "period_end_date": "2025-12-31", "is_comparative": 0, "is_derived": 0, "value": 1000.0},
            {"metric_name": "operating_income", "period_type": "DURATION_FY", "period_end_date": "2025-12-31", "is_comparative": 0, "is_derived": 0, "value": 250.0},
            {"metric_name": "net_income", "period_type": "DURATION_FY", "period_end_date": "2025-12-31", "is_comparative": 0, "is_derived": 0, "value": 180.0},
            {"metric_name": "operating_cash_flow", "period_type": "DURATION_FY", "period_end_date": "2025-12-31", "is_comparative": 0, "is_derived": 0, "value": 60.0},
            {"metric_name": "total_assets", "period_type": "INSTANT", "period_end_date": "2025-12-31", "is_comparative": 0, "is_derived": 0, "value": 1400.0},
            {"metric_name": "total_assets", "period_type": "INSTANT", "period_end_date": "2024-12-31", "is_comparative": 1, "is_derived": 0, "value": 1000.0},
        ],
        "acc-2024-fy": [
            {"metric_name": "revenue", "period_type": "DURATION_FY", "period_end_date": "2024-12-31", "is_comparative": 0, "is_derived": 0, "value": 900.0},
            {"metric_name": "operating_income", "period_type": "DURATION_FY", "period_end_date": "2024-12-31", "is_comparative": 0, "is_derived": 0, "value": 200.0},
            {"metric_name": "net_income", "period_type": "DURATION_FY", "period_end_date": "2024-12-31", "is_comparative": 0, "is_derived": 0, "value": 140.0},
            {"metric_name": "total_assets", "period_type": "INSTANT", "period_end_date": "2024-12-31", "is_comparative": 0, "is_derived": 0, "value": 1000.0},
        ],
    }

    res = signals_mod._compute_fundamental_metrics(curr, prior, None, facts_by_accn)
    assert res["avg_total_assets"] == pytest.approx(1200.0)
    assert res["accrual_ratio"] == pytest.approx(0.10, abs=1e-12)
    assert res["cash_quality"] == pytest.approx(-0.10, abs=1e-12)


# ---------------------------------------------------------------------------
# 7. Zero-Leakage Post-Filing Return Alignment Unit Test
# ---------------------------------------------------------------------------


def test_zero_leakage_post_filing_return_alignment():
    # Mon..Fri trading week (2026-08-24 .. 2026-08-28) + next Monday (2026-08-31)
    trading_days = [
        date(2026, 8, 24),
        date(2026, 8, 25),
        date(2026, 8, 26),
        date(2026, 8, 27),
        date(2026, 8, 28),
        date(2026, 8, 31),
    ]

    # Case 1: Pre-open 08:05 ET on Wed Aug 26 -> Wed Aug 26 close (16:00 ET, 8h AFTER filing)
    d1, _, r1 = returns_mod.resolve_post_filing_entry_date("2026-08-26", "2026-08-26T08:05:15-04:00", trading_days)
    assert d1 == date(2026, 8, 26)
    assert r1 == "SAME_DAY_CLOSE_PRE_1530_ET"

    # Case 2: Intraday 13:00 ET on Wed Aug 26 -> Wed Aug 26 close (3h AFTER filing; excludes intraday move)
    d2, _, r2 = returns_mod.resolve_post_filing_entry_date("2026-08-26", "2026-08-26T13:00:00-04:00", trading_days)
    assert d2 == date(2026, 8, 26)
    assert r2 == "SAME_DAY_CLOSE_PRE_1530_ET"

    # Case 3: Near-close 15:35 ET (inside 30-min buffer) -> MUST advance to Thu Aug 27 close
    d3, _, r3 = returns_mod.resolve_post_filing_entry_date("2026-08-26", "2026-08-26T15:35:00-04:00", trading_days)
    assert d3 == date(2026, 8, 27)
    assert r3 == "NEXT_TRADING_DAY_CLOSE_POST_1530_ET"

    # Case 4: After-hours 16:15 ET expressed in UTC (20:15+00:00) -> MUST advance to Thu Aug 27 close
    d4, _, r4 = returns_mod.resolve_post_filing_entry_date("2026-08-26", "2026-08-26T20:15:00+00:00", trading_days)
    assert d4 == date(2026, 8, 27)
    assert r4 == "NEXT_TRADING_DAY_CLOSE_POST_1530_ET"

    # Case 5: Weekend Saturday Aug 29 10:00 ET -> Mon Aug 31 close
    d5, _, r5 = returns_mod.resolve_post_filing_entry_date("2026-08-29", "2026-08-29T10:00:00-04:00", trading_days)
    assert d5 == date(2026, 8, 31)
    assert r5 == "NEXT_TRADING_DAY_CLOSE_POST_1530_ET"

    # Case 6: Missing acceptance_datetime -> ultra-conservative next trading day strictly > filing_date
    d6, _, r6 = returns_mod.resolve_post_filing_entry_date("2026-08-26", None, trading_days)
    assert d6 == date(2026, 8, 27)
    assert r6 == "NEXT_TRADING_DAY_CLOSE_NO_TIMESTAMP"


# ---------------------------------------------------------------------------
# 8. YTD-Standardized 10-Q Cash Flow Differencing
# ---------------------------------------------------------------------------


def test_ytd_standardized_cash_flow_derivation(tmp_path: Path):
    db_path = tmp_path / "test_cfo.db"
    conn = get_db_connection(db_path)
    init_db(conn)

    cik = "0000999999"
    conn.execute(
        "INSERT INTO companies VALUES (?, 'TEST', 'Test Corp', '3571', 'Tech', '1231', '2026-01-01T00:00:00Z')",
        (cik,),
    )
    filings = [
        ("acc-q1", "10-Q", "2025-03-31", "2025-05-01", 2025, "Q1"),
        ("acc-q2", "10-Q", "2025-06-30", "2025-08-01", 2025, "Q2"),
        ("acc-q3", "10-Q", "2025-09-30", "2025-11-01", 2025, "Q3"),
        ("acc-fy", "10-K", "2025-12-31", "2026-02-15", 2025, "FY"),
    ]
    for accn, ftype, pe, fd, fy, fp in filings:
        conn.execute(
            "INSERT INTO filings VALUES (?, ?, ?, 0, ?, ?, NULL, ?, ?, 30, '', 'OK', NULL, '2026-01-01T00:00:00Z')",
            (accn, cik, ftype, pe, fd, fy, fp),
        )

    facts = [
        ("acc-q1", "2025-05-01", "2025-01-01", "2025-03-31", "DURATION_Q", "operating_cash_flow", 100.0),
        ("acc-q1", "2025-05-01", "2025-01-01", "2025-03-31", "DURATION_YTD", "operating_cash_flow", 100.0),
        ("acc-q2", "2025-08-01", "2025-01-01", "2025-06-30", "DURATION_YTD", "operating_cash_flow", 260.0),
        ("acc-q3", "2025-11-01", "2025-01-01", "2025-09-30", "DURATION_YTD", "operating_cash_flow", 410.0),
        ("acc-fy", "2026-02-15", "2025-01-01", "2025-12-31", "DURATION_FY", "operating_cash_flow", 600.0),
    ]
    for accn, fd, ps, pe, pt, m, val in facts:
        conn.execute(
            """
            INSERT INTO xbrl_facts (
                accession_number, cik, filing_date, period_start_date, period_end_date,
                period_type, metric_name, xbrl_tag, value, unit, is_comparative, is_derived
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'us-gaap:NetCashProvidedByUsedInOperatingActivities', ?, 'USD', 0, 0)
            """,
            (accn, cik, fd, ps, pe, pt, m, val),
        )
    conn.commit()

    derived = ingest_mod.standardize_ytd_cash_flows(conn, cik=cik)
    assert derived == 3

    def _get_q_cfo(accn: str):
        return conn.execute(
            "SELECT value, xbrl_tag FROM xbrl_facts "
            "WHERE accession_number = ? AND metric_name = 'operating_cash_flow' AND period_type = 'DURATION_Q'",
            (accn,),
        ).fetchone()

    assert _get_q_cfo("acc-q2")["value"] == pytest.approx(160.0)
    assert _get_q_cfo("acc-q3")["value"] == pytest.approx(150.0)
    assert _get_q_cfo("acc-fy")["value"] == pytest.approx(190.0)
    conn.close()


# ---------------------------------------------------------------------------
# 9. End-to-End Zero-Lookahead PiT Invariance (Incl. 5/95 Winsorization & RF Fallback)
# ---------------------------------------------------------------------------


def _seed_synthetic_filing(
    conn: sqlite3.Connection,
    cik: str,
    accn: str,
    form_type: str,
    pe: str,
    fd: str,
    fy: int,
    fp: str,
    rev: float,
    op_inc: float,
    ni: float,
    cfo: float,
    assets: float,
    mda_text: str,
    rf_text: str = "",
):
    conn.execute(
        "INSERT INTO filings VALUES (?, ?, ?, 0, ?, ?, NULL, ?, ?, 30, '', 'OK', NULL, '2026-01-01T00:00:00Z')",
        (accn, cik, form_type, pe, fd, fy, fp),
    )
    pt = "DURATION_FY" if form_type == "10-K" else "DURATION_Q"
    for sec_type, txt in [("MDA", mda_text), ("RISK_FACTORS", rf_text)]:
        wc = len(tokenize_words(txt))
        status = classify_section_status(sec_type, form_type, txt, wc)
        conn.execute(
            """
            INSERT INTO filing_sections (
                accession_number, section_type, item_code, section_status,
                raw_char_count, clean_word_count, text_sha256, clean_text, extracted_at
            ) VALUES (?, ?, 'Item', ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')
            """,
            (accn, sec_type, status, len(txt), wc, sha256_text(txt) if txt else None, txt or None),
        )
    for m, ptype, val in [
        ("revenue", pt, rev),
        ("operating_income", pt, op_inc),
        ("net_income", pt, ni),
        ("operating_cash_flow", pt, cfo),
        ("total_assets", "INSTANT", assets),
    ]:
        conn.execute(
            """
            INSERT INTO xbrl_facts (
                accession_number, cik, filing_date, period_start_date, period_end_date,
                period_type, metric_name, xbrl_tag, value, unit, is_comparative, is_derived
            ) VALUES (?, ?, ?, '2024-01-01', ?, ?, ?, 'us-gaap:Synthetic', ?, 'USD', 0, 0)
            """,
            (accn, cik, fd, pe, ptype, m, val),
        )


def test_zero_lookahead_pit_invariance_with_winsorization_and_rf_fallback(tmp_path: Path):
    db_path = tmp_path / "pit_test.db"
    conn = get_db_connection(db_path)
    init_db(conn)

    base_mda_good = ("strong growth profitable expansion efficient innovation gain leadership " * 45).strip()
    base_mda_caution = ("adverse loss decline uncertainty risk litigation impairment weakness volatile " * 45).strip()

    for i in range(6):
        cik = f"{100000 + i:010d}"
        ticker = f"TK{i}"
        conn.execute(
            "INSERT INTO companies VALUES (?, ?, ?, '3571', 'Tech', '1231', '2026-01-01T00:00:00Z')",
            (cik, ticker, f"Company {i}"),
        )
        _seed_synthetic_filing(
            conn, cik, f"{ticker}-2024-Q1", "10-Q", "2024-03-31", "2024-05-01", 2024, "Q1",
            rev=1000.0 + i * 50, op_inc=200.0, ni=150.0, cfo=180.0, assets=2000.0,
            mda_text=base_mda_good, rf_text="",
        )
        mda_curr = base_mda_caution if i == 0 else base_mda_good
        _seed_synthetic_filing(
            conn, cik, f"{ticker}-2025-Q1", "10-Q", "2025-03-31", "2025-05-01", 2025, "Q1",
            rev=1300.0 + i * 20, op_inc=290.0 - i * 10, ni=220.0 - i * 10, cfo=250.0, assets=2200.0,
            mda_text=mda_curr, rf_text="",
        )
    conn.commit()
    conn.close()

    signals_mod.run_signal_pipeline(db_path=db_path, as_of_date="2025-05-01", print_qa=False)
    conn = get_db_connection(db_path)
    before_rows = {
        r["accession_number"]: dict(r)
        for r in conn.execute(
            "SELECT accession_number, avg_total_assets, accrual_ratio, fundamentals_score, "
            "tone_score, divergence_score, divergence_regime, mda_tfidf_cosine_sim, rf_fallback_used "
            "FROM divergence_signals WHERE as_of_cutoff_date = '2025-05-01'"
        ).fetchall()
    }

    tk0 = before_rows["TK0-2025-Q1"]
    assert tk0["rf_fallback_used"] == 1
    assert tk0["avg_total_assets"] == pytest.approx(2100.0)
    assert tk0["accrual_ratio"] == pytest.approx((220.0 - 250.0) / 2100.0)

    # Inject extreme future 2026 filings (would shift P05/P95 & IDF if ANY leakage existed!)
    wild_mda = ("catastrophic bankruptcy antitrust subpoena insolvency collapse restructuring " * 50).strip()
    for i in range(6):
        cik = f"{100000 + i:010d}"
        ticker = f"TK{i}"
        _seed_synthetic_filing(
            conn, cik, f"{ticker}-2026-Q1", "10-Q", "2026-03-31", "2026-05-01", 2026, "Q1",
            rev=99000.0, op_inc=45000.0, ni=40000.0, cfo=-15000.0, assets=2200.0,
            mda_text=wild_mda, rf_text=wild_mda,
        )
    conn.commit()
    conn.close()

    signals_mod.run_signal_pipeline(db_path=db_path, as_of_date="2025-05-01", print_qa=False)
    conn = get_db_connection(db_path)
    after_rows = {
        r["accession_number"]: dict(r)
        for r in conn.execute(
            "SELECT accession_number, avg_total_assets, accrual_ratio, fundamentals_score, "
            "tone_score, divergence_score, divergence_regime, mda_tfidf_cosine_sim, rf_fallback_used "
            "FROM divergence_signals WHERE as_of_cutoff_date = '2025-05-01'"
        ).fetchall()
    }
    conn.close()

    assert set(before_rows.keys()) == set(after_rows.keys())
    for accn in before_rows:
        assert before_rows[accn]["divergence_regime"] == after_rows[accn]["divergence_regime"]
        for col in ("avg_total_assets", "accrual_ratio", "fundamentals_score", "tone_score", "divergence_score", "mda_tfidf_cosine_sim"):
            b_val, a_val = before_rows[accn][col], after_rows[accn][col]
            if b_val is None:
                assert a_val is None
            else:
                assert a_val == pytest.approx(b_val, abs=1e-12)


# ---------------------------------------------------------------------------
# 10. Live v2 Database, Return Evaluation, Charts & 8-Tab Excel Audit Tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not DEFAULT_DB_PATH.is_file(), reason="v2 SQLite DB not yet generated")
def test_v2_database_qa_and_return_alignment_audit():
    conn = get_db_connection(DEFAULT_DB_PATH)

    # 1) Exact 26 non-financial Dow universe present; ZERO excluded financials
    tickers = {r["ticker"] for r in conn.execute("SELECT ticker FROM companies").fetchall()}
    assert set(DOW_26_NON_FINANCIAL_TICKERS).issubset(tickers)
    assert tickers.isdisjoint(set(EXCLUDED_FINANCIAL_DOW_TICKERS))

    # 2) Strict dual dates on every filing
    bad_dates = conn.execute(
        "SELECT accession_number FROM filings "
        "WHERE period_end_date IS NULL OR filing_date IS NULL "
        "OR filing_date < period_end_date OR filing_date < '2022-01-01'"
    ).fetchall()
    assert len(bad_dates) == 0

    # 3) Average-assets accrual ratio populated across scored signals
    accrual_cnt = conn.execute(
        "SELECT COUNT(*) AS c FROM divergence_signals WHERE divergence_score IS NOT NULL AND accrual_ratio IS NOT NULL"
    ).fetchone()["c"]
    assert accrual_cnt >= 300, f"Expected >=300 scored signals with accrual_ratio, got {accrual_cnt}"

    # 4) No similarity pair violates same-form or PiT cutoff
    bad_pairs = conn.execute(
        """
        SELECT sm.accession_number
        FROM similarity_metrics sm
        JOIN filings cf ON cf.accession_number = sm.accession_number
        JOIN filings pf ON pf.accession_number = sm.prior_accession_number
        WHERE cf.form_type != pf.form_type
           OR pf.filing_date >= cf.filing_date
           OR pf.period_end_date >= cf.period_end_date
           OR sm.corpus_cutoff_date != cf.filing_date
        """
    ).fetchall()
    assert len(bad_pairs) == 0

    # 5) Data QA Gate audit table exists with UNIVERSE_TOTAL
    qa_tot = conn.execute("SELECT * FROM qa_coverage_audit WHERE ticker = 'UNIVERSE_TOTAL'").fetchone()
    assert qa_tot is not None
    assert qa_tot["filings_ingested"] >= 450
    assert qa_tot["xbrl_rev_pct"] >= 0.95
    assert qa_tot["mda_ok_pct"] >= 0.90

    # 6) Post-filing return evaluations strictly respect acceptance_datetime (zero intraday/same-day leakage)
    ret_rows = conn.execute("SELECT * FROM return_evaluations").fetchall()
    assert len(ret_rows) >= 300
    for r in ret_rows:
        assert r["entry_date"] >= r["filing_date"]
        if r["acceptance_et"]:
            et_dt = datetime.fromisoformat(r["acceptance_et"]).astimezone(ET_TZ)
            entry_dt = date.fromisoformat(r["entry_date"])
            if (et_dt.hour, et_dt.minute) >= (15, 30):
                assert entry_dt > et_dt.date(), (
                    f"Lookahead leak on {r['ticker']} {r['accession_number']}: "
                    f"accepted {r['acceptance_et']} but entered {r['entry_date']}"
                )
        if r["exit_date_5d"]:
            assert r["exit_date_5d"] > r["entry_date"]
        if r["exit_date_21d"]:
            assert r["exit_date_21d"] > r["exit_date_5d"]
        if r["exit_date_63d"]:
            assert r["exit_date_63d"] > r["exit_date_21d"]

    # 7) Validation summary populated with RANK_IC and QUINTILE_BUCKET
    val_groups = {r["metric_group"] for r in conn.execute("SELECT DISTINCT metric_group FROM validation_summary").fetchall()}
    assert {"RANK_IC", "QUINTILE_BUCKET", "LONG_SHORT_SPREAD", "REGIME_BUCKET"}.issubset(val_groups)
    conn.close()


@pytest.mark.skipif(not DEFAULT_REPORT_PATH.is_file(), reason="Excel report not yet generated")
def test_v2_excel_workbook_and_charts_contract():
    wb = openpyxl.load_workbook(DEFAULT_REPORT_PATH, data_only=False)
    expected_tabs = [
        "Executive_Summary",
        "Divergence_Rankings",
        "Empirical_Validation",
        "Fundamentals_Detail",
        "Tone_&_LM_Counts",
        "Similarity_&_Drift",
        "Time_Series_History",
        "Methodology_&_Audit",
    ]
    assert wb.sheetnames == expected_tabs

    # Verify Executive_Summary formulas
    ws_exec = wb["Executive_Summary"]
    formulas = [
        cell.value for row in ws_exec.iter_rows() for cell in row
        if isinstance(cell.value, str) and cell.value.startswith("=")
    ]
    assert len(formulas) >= 20

    # Verify all 26 non-financial Dow tickers ranked
    ws_rank = wb["Divergence_Rankings"]
    headers = [cell.value for cell in ws_rank[1]]
    assert "Accrual Ratio ((NI-OCF)/AvgA)" in headers
    ranked_tickers = {ws_rank.cell(row=r, column=1).value for r in range(2, ws_rank.max_row + 1)}
    assert set(DOW_26_NON_FINANCIAL_TICKERS).issubset(ranked_tickers)
    assert ranked_tickers.isdisjoint(set(EXCLUDED_FINANCIAL_DOW_TICKERS))

    # Zero Excel formula error tokens anywhere
    error_tokens = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!"}
    for name in wb.sheetnames:
        ws = wb[name]
        assert ws.max_row >= 10, f"Worksheet {name} has unexpectedly few rows ({ws.max_row})"
        for row in ws.iter_rows(values_only=True):
            for val in row:
                if isinstance(val, str):
                    assert val not in error_tokens, f"Excel error token {val} in {name}"

    # Verify charts exist and are valid non-empty PNGs
    for fname in ("bucket_excess_returns.png", "signal_ic_and_regimes.png", "case_study_timeline.png"):
        p = DEFAULT_CHARTS_DIR / fname
        assert p.is_file() and p.stat().st_size > 20_000, f"Chart missing or too small: {p}"
        assert p.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_divergence_sign_and_quintile_consistency():
    """Verify 100% consistency of D = F - T across regimes, quintiles, live DB, and Excel headers."""
    import pandas as pd

    # 1) Deterministic unit invariants on D = F - T
    f_bear, t_bear = 1.25, -0.75
    d_bear = f_bear - t_bear
    assert d_bear == pytest.approx(2.0)
    assert signals_mod.classify_divergence_regime(f_bear, t_bear, d_bear) == "BEARISH_DIVERGENCE"

    f_bull, t_bull = -0.80, 0.90
    d_bull = f_bull - t_bull
    assert d_bull == pytest.approx(-1.70)
    assert signals_mod.classify_divergence_regime(f_bull, t_bull, d_bull) == "BULLISH_DIVERGENCE"

    # Ascending D = F - T maps lowest D (T > F) -> Q1_BULLISH and highest D (F > T) -> Q5_BEARISH
    synth_d = pd.Series([-2.2, -1.4, -0.5, -0.2, 0.0, 0.1, 0.6, 0.9, 1.5, 2.4])
    synth_q = returns_mod.assign_divergence_quintiles(synth_d)
    assert list(synth_q.iloc[:2]) == ["Q1_BULLISH", "Q1_BULLISH"]
    assert list(synth_q.iloc[-2:]) == ["Q5_BEARISH", "Q5_BEARISH"]

    # 2) Live SQLite DB invariants (filtered to latest successful run_id)
    if DEFAULT_DB_PATH.is_file():
        conn = get_db_connection(DEFAULT_DB_PATH)
        run_row = conn.execute(
            "SELECT run_id FROM pipeline_runs WHERE status = 'SUCCESS' ORDER BY completed_at DESC LIMIT 1"
        ).fetchone()
        assert run_row is not None
        run_id = run_row["run_id"]

        sig_rows = conn.execute(
            """
            SELECT fundamentals_score, tone_score, divergence_score, divergence_regime
            FROM divergence_signals
            WHERE run_id = ? AND divergence_score IS NOT NULL
            """,
            (run_id,),
        ).fetchall()
        assert len(sig_rows) >= 300
        for r in sig_rows:
            assert r["divergence_score"] == pytest.approx(r["fundamentals_score"] - r["tone_score"], abs=1e-12)
            if r["divergence_regime"] == "BEARISH_DIVERGENCE":
                assert r["divergence_score"] >= 1.0 - 1e-12 and r["tone_score"] < 0.0
            elif r["divergence_regime"] == "BULLISH_DIVERGENCE":
                assert r["divergence_score"] <= -1.0 + 1e-12 and r["tone_score"] > 0.0

        # Monotonic ascending D = F - T across return_evaluations quintiles
        q_stats = {
            r["divergence_bucket"]: dict(r)
            for r in conn.execute(
                """
                SELECT divergence_bucket,
                       COUNT(*) AS n,
                       MIN(divergence_score) AS min_d,
                       MAX(divergence_score) AS max_d,
                       AVG(divergence_score) AS avg_d,
                       AVG(fundamentals_score) AS avg_f,
                       AVG(tone_score) AS avg_t
                FROM return_evaluations
                WHERE run_id = ?
                GROUP BY divergence_bucket
                """,
                (run_id,),
            ).fetchall()
        }
        conn.close()

        ordered_qs = ["Q1_BULLISH", "Q2", "Q3_MID", "Q4", "Q5_BEARISH"]
        assert set(ordered_qs).issubset(q_stats.keys())
        avgs = [q_stats[q]["avg_d"] for q in ordered_qs]
        assert avgs == sorted(avgs) and len(set(avgs)) == 5
        assert q_stats["Q1_BULLISH"]["max_d"] < 0.0
        assert q_stats["Q1_BULLISH"]["avg_t"] > q_stats["Q1_BULLISH"]["avg_f"]
        assert q_stats["Q5_BEARISH"]["min_d"] > 0.0
        assert q_stats["Q5_BEARISH"]["avg_f"] > q_stats["Q5_BEARISH"]["avg_t"]

    # 3) Live Excel workbook header & methodology sign consistency
    if DEFAULT_REPORT_PATH.is_file():
        wb = openpyxl.load_workbook(DEFAULT_REPORT_PATH, data_only=False)
        assert "Divergence Score (D=F-T)" in [c.value for c in wb["Divergence_Rankings"][1]]
        assert "Divergence Score (D=F-T)" in [c.value for c in wb["Time_Series_History"][1]]

        exec_vals = [str(v) for row in wb["Executive_Summary"].iter_rows(values_only=True) for v in row if v is not None]
        assert any("D-Score (F-T)" in v for v in exec_vals)
        assert any("Avg D-Score (F-T, All)" in v for v in exec_vals)

        emp_vals = [str(v) for row in wb["Empirical_Validation"].iter_rows(values_only=True) for v in row if v is not None]
        assert any("D-Score (F-T)" in v for v in emp_vals)
        assert any("Q1_BULLISH = Lowest D [T > F] -> Q5_BEARISH = Highest D [F > T]" in v for v in emp_vals)

        meth_vals = [str(v) for row in wb["Methodology_&_Audit"].iter_rows(values_only=True) for v in row if v is not None]
        assert any("Divergence Sign Convention (D = F - T)" in v for v in meth_vals)
        assert any("Quintile & Spread Sign Mapping" in v for v in meth_vals)

