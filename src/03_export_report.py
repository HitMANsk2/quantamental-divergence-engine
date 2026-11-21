#!/usr/bin/env python3
"""Phase 3: Multi-Tab Institutional Excel Report Builder (outputs/divergence_report.xlsx).

Reads strictly from the SQLite database populated by Phases 1 and 2 and builds a
deterministically formatted 7-tab Excel workbook with live summary formulas, conditional
formatting, exact period_end_date & filing_date lineage, raw Loughran-McDonald counts,
XBRL source tags, TF-IDF cosine similarity term attributions, and methodology/audit logs.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common import (  # noqa: E402
    DEFAULT_DB_PATH,
    DEFAULT_REPORT_PATH,
    get_db_connection,
)

# Visual theme constants
NAVY = "1B365D"
SLATE = "2C4D75"
ZEBRA = "F7F9FC"
WHITE = "FFFFFF"
BORDER_COLOR = "D9E1EC"
TITLE_BG = "EEF3F8"

FONT_FAMILY = "Calibri"
HEADER_FONT = Font(name=FONT_FAMILY, size=10, bold=True, color=WHITE)
SUBHEADER_FONT = Font(name=FONT_FAMILY, size=11, bold=True, color=NAVY)
TITLE_FONT = Font(name=FONT_FAMILY, size=14, bold=True, color=NAVY)
BODY_FONT = Font(name=FONT_FAMILY, size=10, color="1F2937")
BOLD_BODY_FONT = Font(name=FONT_FAMILY, size=10, bold=True, color="1F2937")
LINK_FONT = Font(name=FONT_FAMILY, size=10, color="1D4ED8", underline="single")

HEADER_FILL = PatternFill(start_color=NAVY, end_color=NAVY, fill_type="solid")
SECTION_FILL = PatternFill(start_color=TITLE_BG, end_color=TITLE_BG, fill_type="solid")
ZEBRA_FILL = PatternFill(start_color=ZEBRA, end_color=ZEBRA, fill_type="solid")

THIN_SIDE = Side(border_style="thin", color=BORDER_COLOR)
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)

# Regime fills & fonts
REGIME_STYLES = {
    "BEARISH_DIVERGENCE": (
        PatternFill(start_color="FADBD8", end_color="FADBD8", fill_type="solid"),
        Font(name=FONT_FAMILY, size=10, bold=True, color="922B21"),
    ),
    "BULLISH_DIVERGENCE": (
        PatternFill(start_color="D5F5E3", end_color="D5F5E3", fill_type="solid"),
        Font(name=FONT_FAMILY, size=10, bold=True, color="1E8449"),
    ),
    "ALIGNED_STRONG": (
        PatternFill(start_color="D6EAF8", end_color="D6EAF8", fill_type="solid"),
        Font(name=FONT_FAMILY, size=10, bold=True, color="1B4F72"),
    ),
    "ALIGNED_WEAK": (
        PatternFill(start_color="FCF3CF", end_color="FCF3CF", fill_type="solid"),
        Font(name=FONT_FAMILY, size=10, bold=True, color="7D6608"),
    ),
    "NEUTRAL": (
        PatternFill(start_color="EAEDED", end_color="EAEDED", fill_type="solid"),
        Font(name=FONT_FAMILY, size=10, color="424949"),
    ),
    "INSUFFICIENT_DATA": (
        PatternFill(start_color="F4F6F7", end_color="F4F6F7", fill_type="solid"),
        Font(name=FONT_FAMILY, size=10, italic=True, color="7F8C8D"),
    ),
}

# Number format strings
FMT_DATE = "yyyy-mm-dd"
FMT_INT = "#,##0"
FMT_PCT = "0.0%"
FMT_PCT2 = "0.00%"
FMT_SIGNED_PCT = "+0.0%;-0.0%;0.0%"
FMT_SIGNED_PCT2 = "+0.00%;-0.00%;0.00%"
FMT_SCORE = "+0.00;-0.00;0.00"
FMT_SIM = "0.000"
FMT_MILLIONS = "$#,##0.0"
FMT_EPS = "$#,##0.00"


def _fmt_terms(terms_json: str | None, max_items: int = 8) -> str:
    if not terms_json:
        return ""
    try:
        items = json.loads(terms_json)
    except Exception:
        return str(terms_json)
    parts: list[str] = []
    for item in items[:max_items]:
        term = item.get("term", "")
        dw = item.get("delta_weight", 0.0)
        cats = item.get("lm_categories") or []
        cat_str = f" [{'/'.join(cats)}]" if cats else ""
        parts.append(f"{term} ({dw:+.3f}){cat_str}")
    return "; ".join(parts)


def _fmt_flags(flags_json: str | None) -> str:
    if not flags_json:
        return ""
    try:
        flags = json.loads(flags_json)
        return ", ".join(str(f) for f in flags)
    except Exception:
        return str(flags_json)


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    ws.row_dimensions[row_idx].height = 28
    for c in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = CELL_BORDER


def _style_data_cell(cell, row_idx: int, num_fmt: str | None = None, align: str = "left", wrap: bool = False) -> None:
    cell.font = BODY_FONT
    cell.border = CELL_BORDER
    cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=wrap)
    if row_idx % 2 == 1:
        cell.fill = ZEBRA_FILL
    if num_fmt:
        cell.number_format = num_fmt


def _apply_regime_conditional_formatting(ws, col_letter: str, start_row: int, end_row: int) -> None:
    if end_row < start_row:
        return
    rng = f"{col_letter}{start_row}:{col_letter}{end_row}"
    for regime, (fill, font) in REGIME_STYLES.items():
        ws.conditional_formatting.add(
            rng,
            CellIsRule(operator="equal", formula=[f'"{regime}"'], fill=fill, font=font),
        )


def _apply_diverging_color_scale(ws, col_letter: str, start_row: int, end_row: int, invert: bool = False) -> None:
    if end_row < start_row:
        return
    rng = f"{col_letter}{start_row}:{col_letter}{end_row}"
    # For divergence_score: high positive = Bearish Red, 0 = White, high negative = Bullish Green
    if not invert:
        rule = ColorScaleRule(
            start_type="num", start_value=-2.5, start_color="A9DFBF",
            mid_type="num", mid_value=0.0, mid_color="FFFFFF",
            end_type="num", end_value=2.5, end_color="F5B7B1",
        )
    else:
        rule = ColorScaleRule(
            start_type="num", start_value=-2.0, start_color="F5B7B1",
            mid_type="num", mid_value=0.0, mid_color="FFFFFF",
            end_type="num", end_value=2.0, end_color="A9DFBF",
        )
    ws.conditional_formatting.add(rng, rule)


def _auto_fit_columns(ws, max_width: int = 42, min_width: int = 10, fixed_widths: dict[int, int] | None = None) -> None:
    fixed = fixed_widths or {}
    for col in ws.columns:
        col_idx = col[0].column
        col_letter = get_column_letter(col_idx)
        if col_idx in fixed:
            ws.column_dimensions[col_letter].width = fixed[col_idx]
            continue
        best = min_width
        for cell in col:
            val = cell.value
            if val is None:
                continue
            s = str(val)
            if s.startswith("="):
                best = max(best, 14)
                continue
            lines = s.splitlines()
            longest = max((len(ln) for ln in lines), default=0)
            best = max(best, min(longest + 3, max_width))
        ws.column_dimensions[col_letter].width = best


def _load_latest_run(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT *
        FROM pipeline_runs
        WHERE status = 'SUCCESS'
        ORDER BY completed_at DESC, started_at DESC
        LIMIT 1
        """
    ).fetchone()
    if not row:
        raise RuntimeError("No successful pipeline_runs record found. Run src/02_compute_signals.py first.")
    return dict(row)


def build_excel_report(
    db_path: Path | str = DEFAULT_DB_PATH,
    output_path: Path | str = DEFAULT_REPORT_PATH,
) -> dict[str, Any]:
    """Generate the 7-tab Excel research report from SQLite."""
    conn = get_db_connection(db_path)
    run = _load_latest_run(conn)
    run_id = run["run_id"]
    as_of_date = run["as_of_date"]

    # Fetch all scored signals for this run
    all_signals = [
        dict(r)
        for r in conn.execute(
            """
            SELECT ds.*,
                   c.company_name,
                   f.fiscal_year,
                   f.fiscal_period,
                   f.filing_lag_days,
                   f.edgar_url,
                   pf.period_end_date AS prior_period_end_date,
                   pf.filing_date AS prior_filing_date
            FROM divergence_signals ds
            JOIN companies c ON c.cik = ds.cik
            JOIN filings f ON f.accession_number = ds.accession_number
            LEFT JOIN filings pf ON pf.accession_number = ds.prior_accession_number
            WHERE ds.run_id = ?
            ORDER BY ds.ticker ASC, ds.filing_date DESC, ds.period_end_date DESC
            """,
            (run_id,),
        ).fetchall()
    ]

    # Latest comparable filing per ticker (where divergence_score is not None, fallback to latest filing)
    latest_by_ticker: dict[str, dict[str, Any]] = {}
    for s in all_signals:
        t = s["ticker"]
        if t not in latest_by_ticker:
            latest_by_ticker[t] = s
        elif latest_by_ticker[t]["divergence_score"] is None and s["divergence_score"] is not None:
            latest_by_ticker[t] = s

    latest_rankings = sorted(
        latest_by_ticker.values(),
        key=lambda r: (r["divergence_score"] is None, -(r["divergence_score"] or 0.0), r["ticker"]),
    )

    # Fetch Fundamentals Detail (one row per filing <= as_of_date)
    filings_all = [
        dict(r)
        for r in conn.execute(
            """
            SELECT f.*, c.ticker, c.company_name,
                   ds.yoy_basis, ds.rev_yoy, ds.gross_margin_delta, ds.op_margin_delta,
                   ds.roa_delta, ds.eps_yoy, ds.cash_quality, ds.fcf_margin, ds.cfo_basis
            FROM filings f
            JOIN companies c ON c.cik = f.cik
            LEFT JOIN divergence_signals ds
                ON ds.accession_number = f.accession_number AND ds.run_id = ?
            WHERE f.is_amendment = 0 AND f.filing_date <= ?
            ORDER BY c.ticker ASC, f.filing_date DESC, f.period_end_date DESC
            """,
            (run_id, as_of_date),
        ).fetchall()
    ]

    # Index current-period (is_comparative=0) XBRL facts by (accession_number, metric_name, period_type)
    facts_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in conn.execute(
        """
        SELECT accession_number, metric_name, period_type, xbrl_tag, value, unit, is_derived
        FROM xbrl_facts
        WHERE is_comparative = 0 AND filing_date <= ?
        """,
        (as_of_date,),
    ).fetchall():
        d = dict(r)
        facts_map[(d["accession_number"], d["metric_name"], d["period_type"])] = d

    # Fetch Tone & LM Counts audit rows
    tone_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT c.ticker, f.accession_number, f.form_type, f.fiscal_year, f.fiscal_period,
                   f.period_end_date, f.filing_date,
                   fs.section_type, fs.item_code, fs.section_status, fs.clean_word_count,
                   lm.total_words, lm.lm_matched_words, lm.neg_count, lm.pos_count,
                   lm.unc_count, lm.lit_count, lm.strong_modal_count, lm.weak_modal_count,
                   lm.constraining_count, lm.net_tone, lm.net_spread, lm.neg_pct, lm.pos_pct,
                   lm.unc_pct, lm.lit_pct, lm.weak_modal_pct, lm.constraining_pct,
                   lm.caution_pct, lm.risk_lex_pct, lm.lexicon_version
            FROM filing_sections fs
            JOIN filings f ON f.accession_number = fs.accession_number
            JOIN companies c ON c.cik = f.cik
            LEFT JOIN lm_tone_metrics lm
                ON lm.accession_number = fs.accession_number AND lm.section_type = fs.section_type
            WHERE f.is_amendment = 0 AND f.filing_date <= ?
            ORDER BY c.ticker ASC, f.filing_date DESC, fs.section_type ASC
            """,
            (as_of_date,),
        ).fetchall()
    ]

    # Fetch Similarity & Drift audit rows
    sim_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT c.ticker, cf.form_type, sm.section_type, sm.comparison_basis,
                   sm.accession_number, cf.period_end_date AS curr_period_end, cf.filing_date AS curr_filing_date,
                   sm.prior_accession_number, pf.period_end_date AS prior_period_end, pf.filing_date AS prior_filing_date,
                   sm.corpus_doc_count, sm.tfidf_cosine_sim, sm.disclosure_drift,
                   sm.jaccard_sim, sm.word_count_delta_pct,
                   sm.top_added_terms_json, sm.top_removed_terms_json
            FROM similarity_metrics sm
            JOIN filings cf ON cf.accession_number = sm.accession_number
            JOIN filings pf ON pf.accession_number = sm.prior_accession_number
            JOIN companies c ON c.cik = cf.cik
            WHERE cf.filing_date <= ?
            ORDER BY c.ticker ASC, cf.filing_date DESC, sm.comparison_basis DESC, sm.section_type ASC
            """,
            (as_of_date,),
        ).fetchall()
    ]

    # Fetch Data Quality / Exceptions rows
    exceptions_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT c.ticker, f.accession_number, f.form_type, f.period_end_date, f.filing_date,
                   f.parse_status, fs.section_type, fs.section_status, fs.clean_word_count,
                   ds.divergence_regime, ds.data_quality_flags_json
            FROM filings f
            JOIN companies c ON c.cik = f.cik
            LEFT JOIN filing_sections fs ON fs.accession_number = f.accession_number
            LEFT JOIN divergence_signals ds
                ON ds.accession_number = f.accession_number AND ds.run_id = ?
            WHERE f.is_amendment = 0
              AND f.filing_date <= ?
              AND (
                  f.parse_status != 'OK'
                  OR fs.section_status != 'OK'
                  OR ds.divergence_regime = 'INSUFFICIENT_DATA'
                  OR (ds.data_quality_flags_json IS NOT NULL AND ds.data_quality_flags_json != '[]')
              )
            ORDER BY c.ticker ASC, f.filing_date DESC, fs.section_type ASC
            """,
            (run_id, as_of_date),
        ).fetchall()
    ]

    conn.close()

    wb = Workbook()
    # Remove default sheet; create 7 ordered tabs matching SPEC.md
    wb.remove(wb.active)

    ws_exec = wb.create_sheet("Executive_Summary")
    ws_rank = wb.create_sheet("Divergence_Rankings")
    ws_fund = wb.create_sheet("Fundamentals_Detail")
    ws_tone = wb.create_sheet("Tone_&_LM_Counts")
    ws_sim = wb.create_sheet("Similarity_&_Drift")
    ws_hist = wb.create_sheet("Time_Series_History")
    ws_meth = wb.create_sheet("Methodology_&_Audit")

    # =========================================================================
    # TAB 2: Divergence_Rankings (Latest Comparable Filing per Ticker)
    # =========================================================================
    rank_headers = [
        "Ticker", "Company", "CIK", "Form", "FY", "FP",
        "Period End Date", "Filing Date", "Filing Lag (d)",
        "Prior Period End", "Prior Filing Date",
        "Fundamentals Score (F)", "Tone Score (T)", "Divergence Score (D=F-T)", "Divergence Regime",
        "Rev YoY", "Gross Margin Δ", "Op Margin Δ", "ROA Δ", "EPS YoY",
        "Cash Quality (Accruals)", "FCF Margin", "CFO Basis",
        "MD&A Net Tone", "MD&A Net Tone Δ", "MD&A Neg % Δ",
        "MD&A TF-IDF Cosine Sim", "MD&A Drift (1-Sim)",
        "RF TF-IDF Cosine Sim", "RF Fallback?",
        "Data Quality Flags", "EDGAR Filing URL",
    ]
    ws_rank.append(rank_headers)
    _style_header_row(ws_rank, 1, len(rank_headers))

    rank_formats = [
        None, None, None, None, FMT_INT, None,
        FMT_DATE, FMT_DATE, FMT_INT,
        FMT_DATE, FMT_DATE,
        FMT_SCORE, FMT_SCORE, FMT_SCORE, None,
        FMT_SIGNED_PCT, FMT_SIGNED_PCT2, FMT_SIGNED_PCT2, FMT_SIGNED_PCT2, FMT_SIGNED_PCT,
        FMT_SIGNED_PCT2, FMT_PCT, None,
        FMT_SCORE, FMT_SCORE, FMT_SIGNED_PCT2,
        FMT_SIM, FMT_SIM,
        FMT_SIM, None,
        None, None,
    ]
    rank_aligns = [
        "center", "left", "center", "center", "center", "center",
        "center", "center", "right",
        "center", "center",
        "right", "right", "right", "center",
        "right", "right", "right", "right", "right",
        "right", "right", "center",
        "right", "right", "right",
        "right", "right",
        "right", "center",
        "left", "left",
    ]

    for idx, s in enumerate(latest_rankings, start=2):
        row_vals = [
            s["ticker"], s["company_name"], s["cik"], s["form_type"], s["fiscal_year"], s["fiscal_period"],
            s["period_end_date"], s["filing_date"], s["filing_lag_days"],
            s["prior_period_end_date"], s["prior_filing_date"],
            s["fundamentals_score"], s["tone_score"], s["divergence_score"], s["divergence_regime"],
            s["rev_yoy"], s["gross_margin_delta"], s["op_margin_delta"], s["roa_delta"], s["eps_yoy"],
            s["cash_quality"], s["fcf_margin"], s["cfo_basis"],
            s["mda_net_tone"], s["mda_net_tone_delta"], s["mda_neg_pct_delta"],
            s["mda_tfidf_cosine_sim"], s["mda_disclosure_drift"],
            s["rf_tfidf_cosine_sim"], "YES" if s["rf_fallback_used"] else "NO",
            _fmt_flags(s["data_quality_flags_json"]), s["edgar_url"],
        ]
        ws_rank.append(row_vals)
        for c_idx in range(1, len(rank_headers) + 1):
            cell = ws_rank.cell(row=idx, column=c_idx)
            _style_data_cell(cell, idx, rank_formats[c_idx - 1], rank_aligns[c_idx - 1])
            if c_idx == 1:
                cell.font = BOLD_BODY_FONT
            elif c_idx == len(rank_headers) and s.get("edgar_url"):
                cell.hyperlink = s["edgar_url"]
                cell.font = LINK_FONT

    rank_end = 1 + len(latest_rankings)
    ws_rank.freeze_panes = "C2"
    ws_rank.auto_filter.ref = f"A1:{get_column_letter(len(rank_headers))}{max(rank_end, 2)}"
    _apply_diverging_color_scale(ws_rank, "L", 2, rank_end, invert=True)
    _apply_diverging_color_scale(ws_rank, "M", 2, rank_end, invert=True)
    _apply_diverging_color_scale(ws_rank, "N", 2, rank_end, invert=False)
    _apply_regime_conditional_formatting(ws_rank, "O", 2, rank_end)
    _auto_fit_columns(ws_rank, max_width=34, fixed_widths={31: 30, 32: 44})

    # =========================================================================
    # TAB 6: Time_Series_History (Full Signal Matrix across All Filings)
    # =========================================================================
    hist_headers = [
        "Ticker", "Company", "Form", "FY", "FP",
        "Period End Date", "Filing Date", "Filing Lag (d)",
        "Prior Period End", "Prior Filing Date",
        "Fundamentals Score (F)", "Tone Score (T)", "Divergence Score (D=F-T)", "Divergence Regime",
        "Rev YoY", "Gross Margin Δ", "Op Margin Δ", "ROA Δ", "EPS YoY",
        "Cash Quality", "FCF Margin", "CFO Basis",
        "MD&A Net Tone", "MD&A Net Tone Δ", "MD&A Neg %", "MD&A Neg % Δ",
        "MD&A TF-IDF Cosine Sim", "MD&A Drift (1-Sim)",
        "RF Neg % Δ", "RF TF-IDF Cosine Sim", "RF Fallback?",
        "Data Quality Flags", "Accession Number",
    ]
    ws_hist.append(hist_headers)
    _style_header_row(ws_hist, 1, len(hist_headers))

    hist_formats = [
        None, None, None, FMT_INT, None,
        FMT_DATE, FMT_DATE, FMT_INT,
        FMT_DATE, FMT_DATE,
        FMT_SCORE, FMT_SCORE, FMT_SCORE, None,
        FMT_SIGNED_PCT, FMT_SIGNED_PCT2, FMT_SIGNED_PCT2, FMT_SIGNED_PCT2, FMT_SIGNED_PCT,
        FMT_SIGNED_PCT2, FMT_PCT, None,
        FMT_SCORE, FMT_SCORE, FMT_PCT2, FMT_SIGNED_PCT2,
        FMT_SIM, FMT_SIM,
        FMT_SIGNED_PCT2, FMT_SIM, None,
        None, None,
    ]
    hist_aligns = [
        "center", "left", "center", "center", "center",
        "center", "center", "right",
        "center", "center",
        "right", "right", "right", "center",
        "right", "right", "right", "right", "right",
        "right", "right", "center",
        "right", "right", "right", "right",
        "right", "right",
        "right", "right", "center",
        "left", "center",
    ]

    for idx, s in enumerate(all_signals, start=2):
        ws_hist.append(
            [
                s["ticker"], s["company_name"], s["form_type"], s["fiscal_year"], s["fiscal_period"],
                s["period_end_date"], s["filing_date"], s["filing_lag_days"],
                s["prior_period_end_date"], s["prior_filing_date"],
                s["fundamentals_score"], s["tone_score"], s["divergence_score"], s["divergence_regime"],
                s["rev_yoy"], s["gross_margin_delta"], s["op_margin_delta"], s["roa_delta"], s["eps_yoy"],
                s["cash_quality"], s["fcf_margin"], s["cfo_basis"],
                s["mda_net_tone"], s["mda_net_tone_delta"], s["mda_neg_pct"], s["mda_neg_pct_delta"],
                s["mda_tfidf_cosine_sim"], s["mda_disclosure_drift"],
                s["rf_neg_pct_delta"], s["rf_tfidf_cosine_sim"], "YES" if s["rf_fallback_used"] else "NO",
                _fmt_flags(s["data_quality_flags_json"]), s["accession_number"],
            ]
        )
        for c_idx in range(1, len(hist_headers) + 1):
            cell = ws_hist.cell(row=idx, column=c_idx)
            _style_data_cell(cell, idx, hist_formats[c_idx - 1], hist_aligns[c_idx - 1])
            if c_idx == 1:
                cell.font = BOLD_BODY_FONT

    hist_end = 1 + len(all_signals)
    ws_hist.freeze_panes = "C2"
    ws_hist.auto_filter.ref = f"A1:{get_column_letter(len(hist_headers))}{max(hist_end, 2)}"
    _apply_diverging_color_scale(ws_hist, "M", 2, hist_end, invert=False)
    _apply_regime_conditional_formatting(ws_hist, "N", 2, hist_end)
    _auto_fit_columns(ws_hist, max_width=32, fixed_widths={32: 34})

    # =========================================================================
    # TAB 3: Fundamentals_Detail (XBRL Audit Trail + YTD-Standardized CFO)
    # =========================================================================
    fund_headers = [
        "Ticker", "Accession Number", "Form", "FY", "FP",
        "Period End Date", "Filing Date", "YoY Basis",
        "Revenue ($M)", "Gross Profit ($M)", "Operating Income ($M)", "Net Income ($M)",
        "Diluted EPS", "Discrete CFO ($M)", "CFO Basis", "Discrete CapEx ($M)", "FCF ($M)",
        "Total Assets ($M)",
        "Rev YoY", "Op Margin Δ", "ROA Δ", "Cash Quality",
        "Revenue XBRL Tag", "OpInc XBRL Tag", "NetIncome XBRL Tag", "CFO XBRL Tag", "Assets XBRL Tag",
    ]
    ws_fund.append(fund_headers)
    _style_header_row(ws_fund, 1, len(fund_headers))

    fund_formats = [
        None, None, None, FMT_INT, None,
        FMT_DATE, FMT_DATE, None,
        FMT_MILLIONS, FMT_MILLIONS, FMT_MILLIONS, FMT_MILLIONS,
        FMT_EPS, FMT_MILLIONS, None, FMT_MILLIONS, FMT_MILLIONS,
        FMT_MILLIONS,
        FMT_SIGNED_PCT, FMT_SIGNED_PCT2, FMT_SIGNED_PCT2, FMT_SIGNED_PCT2,
        None, None, None, None, None,
    ]
    fund_aligns = [
        "center", "center", "center", "center", "center",
        "center", "center", "center",
        "right", "right", "right", "right",
        "right", "right", "center", "right", "right",
        "right",
        "right", "right", "right", "right",
        "left", "left", "left", "left", "left",
    ]

    for idx, f in enumerate(filings_all, start=2):
        accn = f["accession_number"]
        pt = "DURATION_FY" if f["form_type"] == "10-K" else "DURATION_Q"

        def _val_m(metric: str, ptype: str = pt) -> tuple[float | None, str]:
            row = facts_map.get((accn, metric, ptype))
            if not row:
                return None, ""
            return row["value"] / 1e6, row["xbrl_tag"]

        rev_m, rev_tag = _val_m("revenue")
        gp_m, _ = _val_m("gross_profit")
        op_m, op_tag = _val_m("operating_income")
        ni_m, ni_tag = _val_m("net_income")
        eps_row = facts_map.get((accn, "eps_diluted", pt))
        eps_val = eps_row["value"] if eps_row else None
        cfo_m, cfo_tag = _val_m("operating_cash_flow")
        capex_m, _ = _val_m("capex")
        fcf_m = (cfo_m - abs(capex_m)) if (cfo_m is not None and capex_m is not None) else None
        assets_m, assets_tag = _val_m("total_assets", "INSTANT")

        ws_fund.append(
            [
                f["ticker"], accn, f["form_type"], f["fiscal_year"], f["fiscal_period"],
                f["period_end_date"], f["filing_date"], f["yoy_basis"],
                rev_m, gp_m, op_m, ni_m,
                eps_val, cfo_m, f["cfo_basis"], capex_m, fcf_m,
                assets_m,
                f["rev_yoy"], f["op_margin_delta"], f["roa_delta"], f["cash_quality"],
                rev_tag, op_tag, ni_tag, cfo_tag, assets_tag,
            ]
        )
        for c_idx in range(1, len(fund_headers) + 1):
            cell = ws_fund.cell(row=idx, column=c_idx)
            _style_data_cell(cell, idx, fund_formats[c_idx - 1], fund_aligns[c_idx - 1])
            if c_idx == 1:
                cell.font = BOLD_BODY_FONT

    ws_fund.freeze_panes = "C2"
    ws_fund.auto_filter.ref = f"A1:{get_column_letter(len(fund_headers))}{max(1 + len(filings_all), 2)}"
    _auto_fit_columns(ws_fund, max_width=38)

    # =========================================================================
    # TAB 4: Tone_&_LM_Counts (Raw Loughran-McDonald Counts & Ratios Audit)
    # =========================================================================
    tone_headers = [
        "Ticker", "Accession Number", "Form", "FY", "FP",
        "Period End Date", "Filing Date", "Section", "Item Code", "Status",
        "Total Words", "LM Matched", "Negative", "Positive", "Uncertainty",
        "Litigious", "Strong Modal", "Weak Modal", "Constraining",
        "Net Tone", "Net Spread", "Neg %", "Pos %", "Unc %", "Lit %",
        "Weak Modal %", "Constraining %", "Caution %", "Risk Lex %", "Lexicon Version",
    ]
    ws_tone.append(tone_headers)
    _style_header_row(ws_tone, 1, len(tone_headers))

    tone_formats = [
        None, None, None, FMT_INT, None,
        FMT_DATE, FMT_DATE, None, None, None,
        FMT_INT, FMT_INT, FMT_INT, FMT_INT, FMT_INT,
        FMT_INT, FMT_INT, FMT_INT, FMT_INT,
        FMT_SCORE, FMT_SIGNED_PCT2, FMT_PCT2, FMT_PCT2, FMT_PCT2, FMT_PCT2,
        FMT_PCT2, FMT_PCT2, FMT_PCT2, FMT_PCT2, None,
    ]
    tone_aligns = [
        "center", "center", "center", "center", "center",
        "center", "center", "center", "center", "center",
        "right", "right", "right", "right", "right",
        "right", "right", "right", "right",
        "right", "right", "right", "right", "right", "right",
        "right", "right", "right", "right", "left",
    ]

    for idx, t in enumerate(tone_rows, start=2):
        ws_tone.append(
            [
                t["ticker"], t["accession_number"], t["form_type"], t["fiscal_year"], t["fiscal_period"],
                t["period_end_date"], t["filing_date"], t["section_type"], t["item_code"], t["section_status"],
                t["total_words"] if t["total_words"] is not None else t["clean_word_count"],
                t["lm_matched_words"], t["neg_count"], t["pos_count"], t["unc_count"],
                t["lit_count"], t["strong_modal_count"], t["weak_modal_count"], t["constraining_count"],
                t["net_tone"], t["net_spread"], t["neg_pct"], t["pos_pct"], t["unc_pct"], t["lit_pct"],
                t["weak_modal_pct"], t["constraining_pct"], t["caution_pct"], t["risk_lex_pct"], t["lexicon_version"],
            ]
        )
        for c_idx in range(1, len(tone_headers) + 1):
            cell = ws_tone.cell(row=idx, column=c_idx)
            _style_data_cell(cell, idx, tone_formats[c_idx - 1], tone_aligns[c_idx - 1])
            if c_idx == 1:
                cell.font = BOLD_BODY_FONT

    ws_tone.freeze_panes = "C2"
    ws_tone.auto_filter.ref = f"A1:{get_column_letter(len(tone_headers))}{max(1 + len(tone_rows), 2)}"
    _auto_fit_columns(ws_tone, max_width=28)

    # =========================================================================
    # TAB 5: Similarity_&_Drift (TF-IDF Cosine Similarity & Term Attribution)
    # =========================================================================
    sim_headers = [
        "Ticker", "Form", "Section", "Comparison Basis",
        "Current Accession", "Current Period End", "Current Filing Date",
        "Prior Accession", "Prior Period End", "Prior Filing Date",
        "PiT Corpus Docs", "TF-IDF Cosine Sim", "Disclosure Drift (1-Sim)",
        "Jaccard Sim", "Word Count Δ %",
        "Top Added Terms (Δ Weight & LM Tags)", "Top Removed Terms (Δ Weight & LM Tags)",
    ]
    ws_sim.append(sim_headers)
    _style_header_row(ws_sim, 1, len(sim_headers))

    sim_formats = [
        None, None, None, None,
        None, FMT_DATE, FMT_DATE,
        None, FMT_DATE, FMT_DATE,
        FMT_INT, FMT_SIM, FMT_SIM,
        FMT_SIM, FMT_SIGNED_PCT,
        None, None,
    ]
    sim_aligns = [
        "center", "center", "center", "center",
        "center", "center", "center",
        "center", "center", "center",
        "right", "right", "right",
        "right", "right",
        "left", "left",
    ]

    for idx, sm in enumerate(sim_rows, start=2):
        ws_sim.append(
            [
                sm["ticker"], sm["form_type"], sm["section_type"], sm["comparison_basis"],
                sm["accession_number"], sm["curr_period_end"], sm["curr_filing_date"],
                sm["prior_accession_number"], sm["prior_period_end"], sm["prior_filing_date"],
                sm["corpus_doc_count"], sm["tfidf_cosine_sim"], sm["disclosure_drift"],
                sm["jaccard_sim"], sm["word_count_delta_pct"],
                _fmt_terms(sm["top_added_terms_json"]), _fmt_terms(sm["top_removed_terms_json"]),
            ]
        )
        ws_sim.row_dimensions[idx].height = 30
        for c_idx in range(1, len(sim_headers) + 1):
            cell = ws_sim.cell(row=idx, column=c_idx)
            _style_data_cell(
                cell, idx, sim_formats[c_idx - 1], sim_aligns[c_idx - 1], wrap=(c_idx in {16, 17})
            )
            if c_idx == 1:
                cell.font = BOLD_BODY_FONT

    sim_end = 1 + len(sim_rows)
    ws_sim.freeze_panes = "C2"
    ws_sim.auto_filter.ref = f"A1:{get_column_letter(len(sim_headers))}{max(sim_end, 2)}"
    if sim_end >= 2:
        ws_sim.conditional_formatting.add(
            f"M2:M{sim_end}",
            ColorScaleRule(
                start_type="num", start_value=0.05, start_color="D5F5E3",
                mid_type="num", mid_value=0.25, mid_color="FCF3CF",
                end_type="num", end_value=0.55, end_color="F5B7B1",
            ),
        )
    _auto_fit_columns(ws_sim, max_width=28, fixed_widths={16: 54, 17: 54})

    # =========================================================================
    # TAB 1: Executive_Summary (Formula-Driven KPIs + Top Divergences)
    # =========================================================================
    ws_exec["A1"] = "Automated Earnings & Management Tone Divergence Engine — Executive Summary"
    ws_exec["A1"].font = TITLE_FONT
    ws_exec.merge_cells("A1:K1")
    ws_exec.row_dimensions[1].height = 28

    ws_exec["A2"] = (
        "100% Free SEC EDGAR (10-K/10-Q via edgartools) | Strict Point-in-Time (period_end_date & filing_date) "
        "| Deterministic Loughran-McDonald + PiT TF-IDF Cosine Similarity | Zero Black-Box ML/LLM"
    )
    ws_exec["A2"].font = Font(name=FONT_FAMILY, size=10, italic=True, color=SLATE)
    ws_exec.merge_cells("A2:K2")

    # Run Metadata (Rows 4-11, Cols A-B) & Live Formula KPI Summary (Cols D-G)
    ws_exec["A4"] = "Pipeline Run Metadata"
    ws_exec["A4"].font = SUBHEADER_FONT
    ws_exec["A4"].fill = SECTION_FILL
    ws_exec.merge_cells("A4:B4")

    meta_pairs = [
        ("As-Of Cutoff Date", as_of_date),
        ("Pipeline Run ID", run_id),
        ("Universe", ", ".join(json.loads(run["universe_json"]))),
        ("Total Filings Analyzed", len(all_signals)),
        ("Comparable Scored Signals", sum(1 for s in all_signals if s["divergence_score"] is not None)),
        ("LM Lexicon Version", run["lexicon_version"]),
        ("LM Lexicon SHA-256", run["lexicon_sha256"]),
        ("Black-Box ML / LLM Used", "NONE (100% Deterministic)"),
    ]
    for offset, (label, val) in enumerate(meta_pairs, start=5):
        c1 = ws_exec.cell(row=offset, column=1, value=label)
        c2 = ws_exec.cell(row=offset, column=2, value=val)
        c1.font = BOLD_BODY_FONT
        c1.border = CELL_BORDER
        c1.fill = ZEBRA_FILL
        c2.font = BODY_FONT
        c2.border = CELL_BORDER

    # Live Excel Formula Regime Breakdown Table (Cols D-G, Rows 4-11)
    ws_exec["D4"] = "Regime Breakdown (Live Formulas)"
    ws_exec["D4"].font = SUBHEADER_FONT
    ws_exec["D4"].fill = SECTION_FILL
    ws_exec.merge_cells("D4:H4")

    kpi_headers = ["Divergence Regime", "Latest Tickers", "All Historical Filings", "Avg D-Score (All)", "Avg MD&A Cosine Sim"]
    for idx_k, kh in enumerate(kpi_headers, start=4):
        c = ws_exec.cell(row=5, column=idx_k, value=kh)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = CELL_BORDER
    ws_exec.row_dimensions[5].height = 24

    regimes_order = [
        "BEARISH_DIVERGENCE",
        "BULLISH_DIVERGENCE",
        "ALIGNED_STRONG",
        "ALIGNED_WEAK",
        "NEUTRAL",
        "INSUFFICIENT_DATA",
    ]
    for offset, reg in enumerate(regimes_order, start=6):
        c_reg = ws_exec.cell(row=offset, column=4, value=reg)
        c_lat = ws_exec.cell(
            row=offset, column=5,
            value=f'=COUNTIF(Divergence_Rankings!$O$2:$O${rank_end}, D{offset})',
        )
        c_all = ws_exec.cell(
            row=offset, column=6,
            value=f'=COUNTIF(Time_Series_History!$N$2:$N${hist_end}, D{offset})',
        )
        c_avg_d = ws_exec.cell(
            row=offset, column=7,
            value=f'=IF(F{offset}>0, IFERROR(AVERAGEIF(Time_Series_History!$N$2:$N${hist_end}, D{offset}, Time_Series_History!$M$2:$M${hist_end}), ""), "")',
        )
        c_avg_sim = ws_exec.cell(
            row=offset, column=8,
            value=f'=IF(F{offset}>0, IFERROR(AVERAGEIF(Time_Series_History!$N$2:$N${hist_end}, D{offset}, Time_Series_History!$AA$2:$AA${hist_end}), ""), "")',
        )
        _style_data_cell(c_reg, offset, align="center")
        _style_data_cell(c_lat, offset, FMT_INT, "right")
        _style_data_cell(c_all, offset, FMT_INT, "right")
        _style_data_cell(c_avg_d, offset, FMT_SCORE, "right")
        _style_data_cell(c_avg_sim, offset, FMT_SIM, "right")
        fill_r, font_r = REGIME_STYLES[reg]
        c_reg.fill = fill_r
        c_reg.font = font_r

    # Total row
    tot_r = 12
    ws_exec.cell(row=tot_r, column=4, value="TOTAL").font = BOLD_BODY_FONT
    ws_exec.cell(row=tot_r, column=4).border = CELL_BORDER
    ws_exec.cell(row=tot_r, column=5, value="=SUM(E6:E11)").number_format = FMT_INT
    ws_exec.cell(row=tot_r, column=6, value="=SUM(F6:F11)").number_format = FMT_INT
    ws_exec.cell(row=tot_r, column=7, value=f"=IFERROR(AVERAGE(Time_Series_History!$M$2:$M${hist_end}), 0)").number_format = FMT_SCORE
    ws_exec.cell(row=tot_r, column=8, value=f"=IFERROR(AVERAGE(Time_Series_History!$AA$2:$AA${hist_end}), 0)").number_format = FMT_SIM
    for col_i in range(4, 9):
        c = ws_exec.cell(row=tot_r, column=col_i)
        c.font = BOLD_BODY_FONT
        c.border = CELL_BORDER
        c.fill = SECTION_FILL

    # Helper to render compact highlight tables on Executive_Summary
    def _write_exec_table(start_row: int, title: str, rows_data: list[dict[str, Any]]) -> int:
        ws_exec.cell(row=start_row, column=1, value=title).font = SUBHEADER_FONT
        ws_exec.cell(row=start_row, column=1).fill = SECTION_FILL
        ws_exec.merge_cells(start_row=start_row, start_column=1, end_row=start_row, end_column=11)
        hdr_row = start_row + 1
        hdrs = [
            "Ticker", "Form", "FY / FP", "Period End", "Filing Date",
            "F-Score", "T-Score", "D-Score (F-T)", "Regime",
            "Rev YoY", "MD&A Cosine Sim",
        ]
        for ci, h in enumerate(hdrs, start=1):
            ws_exec.cell(row=hdr_row, column=ci, value=h)
        _style_header_row(ws_exec, hdr_row, len(hdrs))

        fmts = [None, None, None, FMT_DATE, FMT_DATE, FMT_SCORE, FMT_SCORE, FMT_SCORE, None, FMT_SIGNED_PCT, FMT_SIM]
        aligns = ["center", "center", "center", "center", "center", "right", "right", "right", "center", "right", "right"]

        cur_r = hdr_row + 1
        for item in rows_data:
            vals = [
                item["ticker"],
                item["form_type"],
                f"FY{item['fiscal_year']} {item['fiscal_period']}",
                item["period_end_date"],
                item["filing_date"],
                item["fundamentals_score"],
                item["tone_score"],
                item["divergence_score"],
                item["divergence_regime"],
                item["rev_yoy"],
                item["mda_tfidf_cosine_sim"],
            ]
            for ci, v in enumerate(vals, start=1):
                c = ws_exec.cell(row=cur_r, column=ci, value=v)
                _style_data_cell(c, cur_r, fmts[ci - 1], aligns[ci - 1])
                if ci == 1:
                    c.font = BOLD_BODY_FONT
                elif ci == 9 and v in REGIME_STYLES:
                    c.fill, c.font = REGIME_STYLES[v]
            cur_r += 1
        return cur_r + 1

    scored_all = [s for s in all_signals if s["divergence_score"] is not None]
    top_bearish = sorted(
        [s for s in scored_all if s["divergence_regime"] == "BEARISH_DIVERGENCE"]
        or sorted(scored_all, key=lambda x: -x["divergence_score"])[:5],
        key=lambda x: -x["divergence_score"],
    )[:10]
    top_bullish = sorted(
        [s for s in scored_all if s["divergence_regime"] == "BULLISH_DIVERGENCE"]
        or sorted(scored_all, key=lambda x: x["divergence_score"])[:5],
        key=lambda x: x["divergence_score"],
    )[:10]
    top_drift = sorted(
        [s for s in scored_all if s["mda_tfidf_cosine_sim"] is not None],
        key=lambda x: x["mda_tfidf_cosine_sim"],
    )[:8]

    next_r = _write_exec_table(14, "Latest Comparable Signal per Pilot Ticker (As-Of Cutoff)", latest_rankings)
    next_r = _write_exec_table(next_r, "Top Bearish Divergences Across Pilot History (Headline Strength vs. Cautionary Tone/Drift)", top_bearish)
    next_r = _write_exec_table(next_r, "Top Bullish Divergences Across Pilot History (Weak Headline Numbers vs. Stabilizing Tone)", top_bullish)
    _write_exec_table(next_r, "Largest MD&A Disclosure Rewrites (Lowest Point-in-Time TF-IDF Cosine Similarity)", top_drift)

    ws_exec.freeze_panes = "A4"
    _auto_fit_columns(ws_exec, max_width=34, fixed_widths={1: 24, 2: 40, 4: 24, 5: 16, 6: 20, 7: 18, 8: 20})

    # =========================================================================
    # TAB 7: Methodology_&_Audit (Formulas, Run Log & Data Quality Exceptions)
    # =========================================================================
    ws_meth["A1"] = "Methodology, Scoring Contract & Data Quality Audit Log"
    ws_meth["A1"].font = TITLE_FONT
    ws_meth.merge_cells("A1:K1")
    ws_meth.row_dimensions[1].height = 26

    meth_rows = [
        ("Architecture Invariant", "100% Free SEC EDGAR (10-K/10-Q via edgartools); Zero Black-Box ML/LLM Scoring; Strict Point-in-Time (period_end_date + filing_date)."),
        ("YTD Cash Flow Standardization", "10-Q Q1 = 3M YTD direct; Q2 discrete = YTD_Q2 - prior PiT same-FY YTD_Q1; Q3 discrete = YTD_Q3 - prior PiT same-FY YTD_Q2; 10-K = Full-Year direct (Q4 derived FY - YTD_Q3 for audit)."),
        ("Loughran-McDonald Tone", "Canonical SRAF Master Dictionary CSV (strict value > 0 active membership; negative removal years excluded; zero stemming). NetTone = (Pos - Neg) / (Pos + Neg)."),
        ("PiT TF-IDF Cosine Similarity", "Same-form YoY comparable pairing (10-K vs prior 10-K; 10-Q vs prior-year same-quarter 10-Q). Sublinear TF (1 + ln(tf)) * smoothed PiT IDF strictly computed on documents with filing_date <= current.filing_date. DisclosureDrift = 1 - CosineSim."),
        ("Risk Factors 10-Q Fallback", "When 10-Q Part II Item 1A is absent (e.g., JNJ) or 'no material changes' boilerplate (<150w, e.g., CAT), RF metrics are marked fallback and MD&A sub-weights are deterministically renormalized to sum to 1.0."),
        ("Fundamentals Score (F)", "Weighted PiT MAD robust z-score (clipped [-3, +3], strictly filing_date <= t): 30% Rev YoY + 25% Op Margin Δ + 25% ROA Δ + 20% Sloan Cash Quality ((CFO - NI) / Assets)."),
        ("Tone & Stability Score (T)", "Weighted PiT MAD robust z-score (clipped [-3, +3]): 30% MD&A ΔNetTone + 20% (-MD&A ΔNeg%) + 15% (-MD&A ΔCaution%) + 20% (-MD&A Drift) + 15% RF Blend (auto-renormalized when 10-Q RF missing/no-change)."),
        ("Divergence Score & Regimes", "D = F - T. BEARISH_DIVERGENCE: D >= +1.00 and T < 0; BULLISH_DIVERGENCE: D <= -1.00 and T > 0; ALIGNED_STRONG: |D| < 1.00, F >= 0.50, T >= 0.50; ALIGNED_WEAK: |D| < 1.00, F <= -0.50, T <= -0.50."),
        ("Lexicon Checksum (SHA-256)", f"{run['lexicon_version']} | {run['lexicon_sha256']}"),
        ("Run Config Snapshot (JSON)", run["config_json"]),
    ]

    ws_meth["A3"] = "Section 1: Methodology & Reproducibility Parameters"
    ws_meth["A3"].font = SUBHEADER_FONT
    ws_meth["A3"].fill = SECTION_FILL
    ws_meth.merge_cells("A3:K3")

    cur_r = 4
    for param, desc in meth_rows:
        c1 = ws_meth.cell(row=cur_r, column=1, value=param)
        c2 = ws_meth.cell(row=cur_r, column=2, value=desc)
        ws_meth.merge_cells(start_row=cur_r, start_column=2, end_row=cur_r, end_column=11)
        c1.font = BOLD_BODY_FONT
        c1.fill = ZEBRA_FILL
        c1.border = CELL_BORDER
        c1.alignment = Alignment(vertical="center")
        c2.font = BODY_FONT
        c2.border = CELL_BORDER
        c2.alignment = Alignment(vertical="center", wrap_text=True)
        ws_meth.row_dimensions[cur_r].height = 28 if len(desc) > 130 else 20
        cur_r += 1

    # Section 2: Data Quality & Exceptions Table
    cur_r += 1
    ws_meth.cell(row=cur_r, column=1, value="Section 2: Data Quality Flags, Fallbacks & Section Exceptions").font = SUBHEADER_FONT
    ws_meth.cell(row=cur_r, column=1).fill = SECTION_FILL
    ws_meth.merge_cells(start_row=cur_r, start_column=1, end_row=cur_r, end_column=11)

    ex_hdr_row = cur_r + 1
    ex_headers = [
        "Ticker", "Accession Number", "Form", "Period End Date", "Filing Date",
        "Parse Status", "Section Type", "Section Status", "Word Count",
        "Regime", "Data Quality Flags",
    ]
    for ci, h in enumerate(ex_headers, start=1):
        ws_meth.cell(row=ex_hdr_row, column=ci, value=h)
    _style_header_row(ws_meth, ex_hdr_row, len(ex_headers))

    for offset, ex in enumerate(exceptions_rows, start=ex_hdr_row + 1):
        vals = [
            ex["ticker"], ex["accession_number"], ex["form_type"], ex["period_end_date"], ex["filing_date"],
            ex["parse_status"], ex["section_type"], ex["section_status"], ex["clean_word_count"],
            ex["divergence_regime"], _fmt_flags(ex["data_quality_flags_json"]),
        ]
        aligns_e = ["center", "center", "center", "center", "center", "center", "center", "center", "right", "center", "left"]
        fmts_e = [None, None, None, FMT_DATE, FMT_DATE, None, None, None, FMT_INT, None, None]
        for ci, v in enumerate(vals, start=1):
            c = ws_meth.cell(row=offset, column=ci, value=v)
            _style_data_cell(c, offset, fmts_e[ci - 1], aligns_e[ci - 1])

    ws_meth.freeze_panes = "A4"
    _auto_fit_columns(ws_meth, max_width=34, fixed_widths={1: 28, 11: 42})

    # Save workbook
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out_path))

    report_stats = {
        "output_path": str(out_path),
        "sheets": wb.sheetnames,
        "latest_tickers": len(latest_rankings),
        "total_signals": len(all_signals),
        "scored_signals": len(scored_all),
        "tone_rows": len(tone_rows),
        "similarity_rows": len(sim_rows),
        "exceptions_rows": len(exceptions_rows),
    }
    print(f"[Phase 3 Complete] Exported multi-tab Excel report to {out_path}")
    print(f"  Sheets ({len(wb.sheetnames)}): {', '.join(wb.sheetnames)}")
    print(
        f"  Rows: rankings={len(latest_rankings)}, history={len(all_signals)} "
        f"(scored={len(scored_all)}), fundamentals={len(filings_all)}, "
        f"tone={len(tone_rows)}, similarity={len(sim_rows)}, exceptions={len(exceptions_rows)}"
    )
    return report_stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 3: Export multi-tab Excel divergence report.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to SQLite DB")
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT_PATH, help="Output .xlsx path")
    args = parser.parse_args()
    build_excel_report(db_path=args.db, output_path=args.output)


if __name__ == "__main__":
    main()
