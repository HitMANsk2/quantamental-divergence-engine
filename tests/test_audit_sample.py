"""Unit and Pilot Audit Tests for the SEC EDGAR Quantamental Divergence Engine.

Verifies:
1. Canonical Loughran-McDonald dictionary loading & strict SRAF value > 0 semantics.
2. Deterministic TF-IDF cosine similarity & term attribution mathematical invariants.
3. Strict point-in-time (zero-lookahead) invariance across filing_date cutoffs.
4. YTD-standardized 10-Q operating cash flow differencing (Q2, Q3, Q4).
5. Missing / boilerplate 10-Q Risk Factors fallback & MD&A weight renormalization.
6. Live pilot audit on data/edgar_divergence.db and outputs/divergence_report.xlsx.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import openpyxl
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common import (  # noqa: E402
    DEFAULT_DB_PATH,
    DEFAULT_REPORT_PATH,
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


# ---------------------------------------------------------------------------
# 1. Loughran-McDonald Lexicon & Tone Unit Tests
# ---------------------------------------------------------------------------


def test_lm_lexicon_canonical_loading_and_removed_year_exclusion(tmp_path: Path):
    # Verify default bundled SRAF dictionary loads with expected institutional scale
    lex = signals_mod.load_lm_lexicon()
    assert len(lex.negative) >= 2000
    assert len(lex.positive) >= 300
    assert len(lex.uncertainty) >= 250
    assert len(lex.litigious) >= 800
    assert len(lex.constraining) >= 150
    assert len(lex.strong_modal) >= 15
    assert len(lex.weak_modal) >= 20
    assert len(lex.sha256) == 64

    # Verify strict SRAF value > 0 rule excludes negative removal years (e.g., -2020)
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
# 2. TF-IDF Cosine Similarity Mathematical Invariants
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
# 3. Section Boilerplate Classification & 10-Q Risk Factors Fallback
# ---------------------------------------------------------------------------


def test_section_boilerplate_and_cleaning():
    jnj_empty = ""
    assert classify_section_status("RISK_FACTORS", "10-Q", jnj_empty, 0) == "MISSING"

    cat_boilerplate = (
        "Item 1A. Risk Factors. There have been no material changes to the risk factors "
        "we previously disclosed in our Annual Report on Form 10-K for the year ended December 31, 2025."
    )
    cleaned = clean_narrative_text(cat_boilerplate)
    wc = len(tokenize_words(cleaned))
    assert classify_section_status("RISK_FACTORS", "10-Q", cleaned, wc) == "NO_MATERIAL_CHANGE"

    # Numeric HTML tables should be stripped from MD&A while preserving prose
    html_mda = (
        "<div><p>Revenue increased due to strong cloud demand across enterprise accounts.</p>"
        "<table><tr><td>2026</td><td>$12,345</td><td>$10,200</td><td>21.0%</td></tr></table>"
        "<p>Management anticipates disciplined operating leverage despite macro uncertainty.</p></div>"
    )
    cleaned_mda = clean_narrative_text(html_mda)
    assert "strong cloud demand" in cleaned_mda
    assert "12,345" not in cleaned_mda


# ---------------------------------------------------------------------------
# 4. YTD-Standardized 10-Q Operating Cash Flow Differencing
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
            """
            INSERT INTO filings VALUES (?, ?, ?, 0, ?, ?, NULL, ?, ?, 30, '', 'OK', NULL, '2026-01-01T00:00:00Z')
            """,
            (accn, cik, ftype, pe, fd, fy, fp),
        )

    # Insert YTD CFO (Q1=100, Q2_YTD=260 -> Q2=160, Q3_YTD=410 -> Q3=150, FY=600 -> Q4=190)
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
            "SELECT value, xbrl_tag, is_derived FROM xbrl_facts "
            "WHERE accession_number = ? AND metric_name = 'operating_cash_flow' AND period_type = 'DURATION_Q'",
            (accn,),
        ).fetchone()

    q2 = _get_q_cfo("acc-q2")
    q3 = _get_q_cfo("acc-q3")
    q4 = _get_q_cfo("acc-fy")
    assert q2["value"] == pytest.approx(160.0) and q2["xbrl_tag"] == "DERIVED:YTD_Q2-YTD_Q1"
    assert q3["value"] == pytest.approx(150.0) and q3["xbrl_tag"] == "DERIVED:YTD_Q3-YTD_Q2"
    assert q4["value"] == pytest.approx(190.0) and q4["xbrl_tag"] == "DERIVED:FY-YTD_Q3"
    conn.close()


# ---------------------------------------------------------------------------
# 5. Strict Point-in-Time (Zero-Lookahead) Invariance Test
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


def test_zero_lookahead_pit_invariance_and_rf_fallback(tmp_path: Path):
    db_path = tmp_path / "pit_test.db"
    conn = get_db_connection(db_path)
    init_db(conn)

    # Seed 5 companies across 2 years (T0 in 2024, T1 in 2025) so PiT norm pool >= 5 at T1
    base_mda_good = ("strong growth profitable expansion efficient innovation gain leadership " * 45).strip()
    base_mda_caution = ("adverse loss decline uncertainty risk litigation impairment weakness volatile " * 45).strip()

    for i in range(5):
        cik = f"{100000 + i:010d}"
        ticker = f"TK{i}"
        conn.execute(
            "INSERT INTO companies VALUES (?, ?, ?, '3571', 'Tech', '1231', '2026-01-01T00:00:00Z')",
            (cik, ticker, f"Company {i}"),
        )
        # Prior Q1 2024
        _seed_synthetic_filing(
            conn, cik, f"{ticker}-2024-Q1", "10-Q", "2024-03-31", "2024-05-01", 2024, "Q1",
            rev=1000.0 + i * 50, op_inc=200.0, ni=150.0, cfo=180.0, assets=2000.0,
            mda_text=base_mda_good, rf_text="",  # Missing 10-Q RF -> tests fallback!
        )
        # Current Q1 2025 (filing_date = 2025-05-01 == T1)
        mda_curr = base_mda_caution if i == 0 else base_mda_good
        _seed_synthetic_filing(
            conn, cik, f"{ticker}-2025-Q1", "10-Q", "2025-03-31", "2025-05-01", 2025, "Q1",
            rev=1300.0 + i * 20, op_inc=290.0 - i * 10, ni=220.0 - i * 10, cfo=250.0, assets=2100.0,
            mda_text=mda_curr, rf_text="",
        )
    conn.commit()
    conn.close()

    # Run as-of T1 = 2025-05-01 BEFORE future filings exist
    signals_mod.run_signal_pipeline(db_path=db_path, as_of_date="2025-05-01")
    conn = get_db_connection(db_path)
    before_rows = {
        r["accession_number"]: dict(r)
        for r in conn.execute(
            "SELECT accession_number, fundamentals_score, tone_score, divergence_score, "
            "divergence_regime, mda_tfidf_cosine_sim, rf_fallback_used "
            "FROM divergence_signals WHERE as_of_cutoff_date = '2025-05-01'"
        ).fetchall()
    }

    # Verify RF fallback worked cleanly on 10-Q missing Risk Factors
    tk0 = before_rows["TK0-2025-Q1"]
    assert tk0["rf_fallback_used"] == 1
    assert tk0["fundamentals_score"] is not None
    assert tk0["tone_score"] is not None
    assert tk0["divergence_score"] == pytest.approx(tk0["fundamentals_score"] - tk0["tone_score"])

    # Now inject WILD future 2026 filings (T2 > T1) with extreme numbers and new vocabulary
    wild_mda = ("catastrophic bankruptcy antitrust subpoena insolvency collapse restructuring " * 50).strip()
    for i in range(5):
        cik = f"{100000 + i:010d}"
        ticker = f"TK{i}"
        _seed_synthetic_filing(
            conn, cik, f"{ticker}-2026-Q1", "10-Q", "2026-03-31", "2026-05-01", 2026, "Q1",
            rev=9000.0, op_inc=4500.0, ni=4000.0, cfo=-1000.0, assets=2200.0,
            mda_text=wild_mda, rf_text=wild_mda,
        )
    conn.commit()
    conn.close()

    # Re-run strictly as-of T1 = 2025-05-01 and assert BIT-IDENTICAL results!
    signals_mod.run_signal_pipeline(db_path=db_path, as_of_date="2025-05-01")
    conn = get_db_connection(db_path)
    after_rows = {
        r["accession_number"]: dict(r)
        for r in conn.execute(
            "SELECT accession_number, fundamentals_score, tone_score, divergence_score, "
            "divergence_regime, mda_tfidf_cosine_sim, rf_fallback_used "
            "FROM divergence_signals WHERE as_of_cutoff_date = '2025-05-01'"
        ).fetchall()
    }
    conn.close()

    assert set(before_rows.keys()) == set(after_rows.keys())
    for accn in before_rows:
        assert before_rows[accn]["divergence_regime"] == after_rows[accn]["divergence_regime"]
        assert before_rows[accn]["rf_fallback_used"] == after_rows[accn]["rf_fallback_used"]
        for col in ("fundamentals_score", "tone_score", "divergence_score", "mda_tfidf_cosine_sim"):
            b_val, a_val = before_rows[accn][col], after_rows[accn][col]
            if b_val is None:
                assert a_val is None
            else:
                assert a_val == pytest.approx(b_val, abs=1e-12)


# ---------------------------------------------------------------------------
# 6. Live Pilot Database & Excel Workbook Audit Checks
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not DEFAULT_DB_PATH.is_file(), reason="Pilot SQLite DB not yet generated")
def test_pilot_database_integrity_and_pit_audit():
    conn = get_db_connection(DEFAULT_DB_PATH)

    # 1) All 5 pilot companies ingested
    tickers = {r["ticker"] for r in conn.execute("SELECT ticker FROM companies").fetchall()}
    assert {"AAPL", "MSFT", "NVDA", "JNJ", "CAT"}.issubset(tickers)

    # 2) Dual-date validity on EVERY filing: filing_date >= period_end_date and filing_date >= 2022-01-01
    bad_dates = conn.execute(
        """
        SELECT accession_number, period_end_date, filing_date
        FROM filings
        WHERE period_end_date IS NULL
           OR filing_date IS NULL
           OR filing_date < period_end_date
           OR filing_date < '2022-01-01'
        """
    ).fetchall()
    assert len(bad_dates) == 0, f"Invalid dual dates found: {[dict(r) for r in bad_dates]}"

    # 3) YTD-standardized discrete quarterly CFO exists for Q2 and Q3 10-Q filings
    derived_cfo_cnt = conn.execute(
        """
        SELECT COUNT(*) AS c
        FROM xbrl_facts
        WHERE metric_name = 'operating_cash_flow'
          AND period_type = 'DURATION_Q'
          AND is_derived = 1
          AND xbrl_tag LIKE 'DERIVED:YTD_%'
        """
    ).fetchone()["c"]
    assert derived_cfo_cnt >= 20, f"Expected >=20 derived discrete Q2/Q3 CFO facts, got {derived_cfo_cnt}"

    # 4) No similarity pair violates same-form or strict PiT ordering
    bad_pairs = conn.execute(
        """
        SELECT sm.accession_number, cf.form_type AS c_form, pf.form_type AS p_form,
               cf.filing_date AS c_fd, pf.filing_date AS p_fd, sm.corpus_cutoff_date
        FROM similarity_metrics sm
        JOIN filings cf ON cf.accession_number = sm.accession_number
        JOIN filings pf ON pf.accession_number = sm.prior_accession_number
        WHERE cf.form_type != pf.form_type
           OR pf.filing_date >= cf.filing_date
           OR pf.period_end_date >= cf.period_end_date
           OR sm.corpus_cutoff_date != cf.filing_date
           OR sm.tfidf_cosine_sim < 0.0
           OR sm.tfidf_cosine_sim > 1.0
        """
    ).fetchall()
    assert len(bad_pairs) == 0, f"Invalid similarity pairs: {[dict(r) for r in bad_pairs]}"

    # 5) Every pilot ticker has scored comparable signals and JNJ/CAT 10-Q RF fallback operated cleanly
    scored_per_ticker = {
        r["ticker"]: r["cnt"]
        for r in conn.execute(
            """
            SELECT ticker, COUNT(*) AS cnt
            FROM divergence_signals
            WHERE divergence_score IS NOT NULL
            GROUP BY ticker
            """
        ).fetchall()
    }
    for t in ("AAPL", "MSFT", "NVDA", "JNJ", "CAT"):
        assert scored_per_ticker.get(t, 0) >= 8, f"Expected >=8 scored signals for {t}, got {scored_per_ticker}"

    rf_fallbacks = conn.execute(
        "SELECT COUNT(*) AS c FROM divergence_signals WHERE rf_fallback_used = 1 AND divergence_score IS NOT NULL"
    ).fetchone()["c"]
    assert rf_fallbacks >= 5, "Expected 10-Q Risk Factors fallback to score JNJ/CAT filings cleanly"

    # 6) Verify exact F - T == D across all scored signals
    mismatch = conn.execute(
        """
        SELECT COUNT(*) AS c
        FROM divergence_signals
        WHERE divergence_score IS NOT NULL
          AND ABS((fundamentals_score - tone_score) - divergence_score) > 1e-9
        """
    ).fetchone()["c"]
    assert mismatch == 0
    conn.close()


@pytest.mark.skipif(not DEFAULT_REPORT_PATH.is_file(), reason="Excel report not yet generated")
def test_pilot_excel_report_contract():
    wb = openpyxl.load_workbook(DEFAULT_REPORT_PATH, data_only=False)
    expected_tabs = [
        "Executive_Summary",
        "Divergence_Rankings",
        "Fundamentals_Detail",
        "Tone_&_LM_Counts",
        "Similarity_&_Drift",
        "Time_Series_History",
        "Methodology_&_Audit",
    ]
    assert wb.sheetnames == expected_tabs

    # Verify Executive_Summary has live Excel formulas
    ws_exec = wb["Executive_Summary"]
    formulas = [
        cell.value
        for row in ws_exec.iter_rows()
        for cell in row
        if isinstance(cell.value, str) and cell.value.startswith("=")
    ]
    assert len(formulas) >= 20, f"Expected live formulas on Executive_Summary, found {len(formulas)}"

    # Verify Divergence_Rankings has all 5 pilot tickers & required dual date columns
    ws_rank = wb["Divergence_Rankings"]
    headers = [cell.value for cell in ws_rank[1]]
    assert "Period End Date" in headers and "Filing Date" in headers
    assert "Divergence Score (D=F-T)" in headers
    ranked_tickers = {ws_rank.cell(row=r, column=1).value for r in range(2, ws_rank.max_row + 1)}
    assert {"AAPL", "MSFT", "NVDA", "JNJ", "CAT"}.issubset(ranked_tickers)

    # Verify zero Excel error strings across the entire workbook
    error_tokens = {"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!"}
    for name in wb.sheetnames:
        ws = wb[name]
        assert ws.max_row >= 5, f"Worksheet {name} appears unexpectedly empty"
        for row in ws.iter_rows(values_only=True):
            for val in row:
                if isinstance(val, str):
                    assert val not in error_tokens, f"Excel error token {val} found in {name}"
