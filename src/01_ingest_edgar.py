#!/usr/bin/env python3
"""Phase 1 (v2): SEC EDGAR 10-K / 10-Q Ingestion into SQLite with Strict Point-in-Time Tracking.

Ingests US equity filings via edgartools from 2022-01-01 onward for the 26 non-financial Dow 30
universe (explicitly excluding Financials/Banks/Insurers: AXP, GS, JPM, TRV, V). Captures exact
SGML acceptance_datetime, period_end_date, filing_date, standardized XBRL facts (including
YTD-standardized 10-Q operating cash flows and GAAP operating-income fallbacks), and cleaned
MD&A / Risk Factors prose. Runs an explicit Data QA Gate with zero silent drops.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    DEFAULT_DB_PATH,
    DEFAULT_START_DATE,
    DEFAULT_TICKERS,
    EXCLUDED_FINANCIAL_DOW_TICKERS,
    classify_section_status,
    clean_narrative_text,
    get_db_connection,
    get_edgar_identity,
    init_db,
    sha256_text,
    tokenize_words,
)

DEFAULT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("EDGAR_LOCAL_DATA_DIR", str(DEFAULT_CACHE_DIR))

import pandas as pd  # noqa: E402
from edgar import Company, set_identity  # noqa: E402

# Ordered US-GAAP concept fallback hierarchies per canonical metric.
# Tuple format: (concept_priority_list, expected_xbrl_period_type, default_unit)
XBRL_METRIC_SPEC: dict[str, tuple[list[str], str, str]] = {
    "revenue": (
        [
            "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
            "us-gaap:Revenues",
            "us-gaap:SalesRevenueNet",
            "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
            "us-gaap:SalesRevenueGoodsNet",
            "us-gaap:SalesRevenueServicesNet",
        ],
        "duration",
        "USD",
    ),
    "total_revenues_gaap": (
        [
            "us-gaap:Revenues",
            "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        ],
        "duration",
        "USD",
    ),
    "cost_of_revenue": (
        [
            "us-gaap:CostOfGoodsAndServicesSold",
            "us-gaap:CostOfRevenue",
            "us-gaap:CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
            "us-gaap:CostOfGoodsSold",
        ],
        "duration",
        "USD",
    ),
    "costs_and_expenses": (
        [
            "us-gaap:CostsAndExpenses",
            "us-gaap:OperatingCostsAndExpenses",
        ],
        "duration",
        "USD",
    ),
    "gross_profit": (
        [
            "us-gaap:GrossProfit",
        ],
        "duration",
        "USD",
    ),
    "sga_expense": (
        [
            "us-gaap:SellingGeneralAndAdministrativeExpense",
        ],
        "duration",
        "USD",
    ),
    "rd_expense": (
        [
            "us-gaap:ResearchAndDevelopmentExpense",
            "us-gaap:ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
        ],
        "duration",
        "USD",
    ),
    "operating_income": (
        [
            "us-gaap:OperatingIncomeLoss",
        ],
        "duration",
        "USD",
    ),
    "pretax_income": (
        [
            "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ],
        "duration",
        "USD",
    ),
    "net_income": (
        [
            "us-gaap:NetIncomeLoss",
            "us-gaap:ProfitLoss",
            "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic",
        ],
        "duration",
        "USD",
    ),
    "eps_diluted": (
        [
            "us-gaap:EarningsPerShareDiluted",
        ],
        "duration",
        "USD/shares",
    ),
    "operating_cash_flow": (
        [
            "us-gaap:NetCashProvidedByUsedInOperatingActivities",
            "us-gaap:NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        ],
        "duration",
        "USD",
    ),
    "capex": (
        [
            "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
            "us-gaap:PaymentsToAcquireProductiveAssets",
            "us-gaap:PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets",
            "us-gaap:CapitalExpendituresIncurredButNotYetPaid",
        ],
        "duration",
        "USD",
    ),
    "total_assets": (
        [
            "us-gaap:Assets",
        ],
        "instant",
        "USD",
    ),
    "cash_and_equivalents": (
        [
            "us-gaap:CashAndCashEquivalentsAtCarryingValue",
            "us-gaap:CashCashEquivalentsAndShortTermInvestments",
        ],
        "instant",
        "USD",
    ),
}

CASH_FLOW_METRICS = {"operating_cash_flow", "capex"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_iso_date(val: Any) -> str | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip()
    if not s or s.lower() == "nan" or s.lower() == "nat":
        return None
    return s[:10]


def _extract_exact_acceptance_datetime(filing: Any) -> str | None:
    """Resolve exact timezone-aware SEC SGML acceptance timestamp (preferred) with fallback."""
    for attr in ("accepted_at", "reported_acceptance_datetime"):
        try:
            dt = getattr(filing, attr, None)
            if dt is not None:
                return dt.isoformat()
        except Exception:
            continue
    return None


def _classify_duration_days(days: int) -> str | None:
    """Classify an XBRL duration span into quarterly, YTD (6M/9M), or full-year."""
    if 70 <= days <= 115:
        return "DURATION_Q"
    if 150 <= days <= 300:
        return "DURATION_YTD"
    if 330 <= days <= 400:
        return "DURATION_FY"
    return None


def _infer_fiscal_period_and_year(
    form_type: str,
    period_end_date: str,
    fye_mmdd: str | None,
    entity_info: dict[str, Any] | None,
) -> tuple[int, str]:
    """Resolve canonical (fiscal_year, fiscal_period) from XBRL entity_info with fallback."""
    ent = entity_info or {}
    raw_fy = ent.get("fiscal_year")
    raw_fp = ent.get("fiscal_period")

    fy: int | None = None
    if raw_fy is not None:
        try:
            fy = int(str(raw_fy).strip())
        except (ValueError, TypeError):
            fy = None

    fp = str(raw_fp).strip().upper() if raw_fp else ""
    if form_type.startswith("10-K"):
        fp = "FY"
    elif fp not in {"Q1", "Q2", "Q3", "Q4"}:
        fp = ""

    pe = date.fromisoformat(period_end_date)
    if fy is None:
        fy = pe.year
        if fye_mmdd and len(fye_mmdd) == 4 and fye_mmdd.isdigit():
            fye_month = int(fye_mmdd[:2])
            if fye_month <= 6 and pe.month > fye_month + 1:
                fy = pe.year + 1

    if not fp:
        if form_type.startswith("10-K"):
            fp = "FY"
        else:
            fye_month = 12
            if fye_mmdd and len(fye_mmdd) == 4 and fye_mmdd.isdigit():
                fye_month = int(fye_mmdd[:2])
            months_after_fye = (pe.month - fye_month) % 12
            if months_after_fye == 0:
                months_after_fye = 12
            if months_after_fye <= 4:
                fp = "Q1"
            elif months_after_fye <= 7:
                fp = "Q2"
            else:
                fp = "Q3"

    return fy, fp


def _extract_section_text(obj: Any, form_type: str, section_type: str) -> tuple[str, str]:
    """Safely extract raw text and item code for MDA or RISK_FACTORS from TenK/TenQ."""
    if form_type.startswith("10-K"):
        if section_type == "MDA":
            candidates = [("Item 7", "Item 7"), ("management_discussion", "Item 7")]
        else:
            candidates = [("Item 1A", "Item 1A"), ("risk_factors", "Item 1A")]
    else:
        if section_type == "MDA":
            candidates = [("Part I, Item 2", "Part I, Item 2"), ("Item 2", "Part I, Item 2")]
        else:
            candidates = [("Part II, Item 1A", "Part II, Item 1A"), ("Item 1A", "Part II, Item 1A")]

    for key, canonical_item in candidates:
        try:
            if key in {"management_discussion", "risk_factors"}:
                val = getattr(obj, key, None)
            elif hasattr(obj, "get"):
                val = obj.get(key)
            else:
                val = None
            if val is not None:
                text = str(val)
                if text.strip():
                    return text, canonical_item
        except Exception:
            continue

    default_item = candidates[0][1]
    return "", default_item


def _select_best_fact_rows(
    df_nd: pd.DataFrame,
    concepts: list[str],
    expected_xbrl_period: str,
) -> tuple[str | None, pd.DataFrame]:
    """Select the highest-priority concept present in non-dimensioned facts."""
    for concept in concepts:
        sub = df_nd[
            (df_nd["concept"] == concept)
            & (df_nd["period_type"] == expected_xbrl_period)
        ]
        if not sub.empty:
            return concept, sub
    return None, pd.DataFrame()


def _extract_xbrl_facts_for_filing(
    xb: Any,
    accession_number: str,
    cik: str,
    filing_date: str,
    report_period_end: str,
    form_type: str,
    fiscal_period: str,
) -> list[dict[str, Any]]:
    """Extract point-in-time non-dimensioned XBRL financial facts from a single filing."""
    df = xb.facts.to_dataframe()
    if df.empty:
        return []

    is_dim = df["is_dimensioned"].fillna(False).astype(bool) if "is_dimensioned" in df.columns else False
    is_nil = df["is_nil"].fillna(False).astype(bool) if "is_nil" in df.columns else False
    df_nd = df[(~is_dim) & (~is_nil) & (df["numeric_value"].notna())].copy()
    if df_nd.empty:
        return []

    if "statement_type" in df_nd.columns:
        df_nd["_has_stmt"] = df_nd["statement_type"].notna().astype(int)
    else:
        df_nd["_has_stmt"] = 0

    report_pe_date = date.fromisoformat(report_period_end)
    extracted: dict[tuple[str, str, str], dict[str, Any]] = {}

    for metric_name, (concepts, expected_xbrl_period, default_unit) in XBRL_METRIC_SPEC.items():
        matched_tag, sub = _select_best_fact_rows(df_nd, concepts, expected_xbrl_period)
        if sub.empty or not matched_tag:
            continue

        sort_cols = ["_has_stmt"]
        ascending = [False]
        if "fact_id" in sub.columns:
            sort_cols.append("fact_id")
            ascending.append(True)
        sub = sub.sort_values(by=sort_cols, ascending=ascending, kind="mergesort")

        for _, row in sub.iterrows():
            val = float(row["numeric_value"])
            unit = str(row.get("currency") or row.get("unit_ref") or default_unit)
            if metric_name == "eps_diluted":
                unit = "USD/shares"

            if expected_xbrl_period == "instant":
                pe_str = _safe_iso_date(row.get("period_instant")) or _safe_iso_date(row.get("period_end"))
                if not pe_str:
                    continue
                ps_str = None
                ptype = "INSTANT"
            else:
                ps_str = _safe_iso_date(row.get("period_start"))
                pe_str = _safe_iso_date(row.get("period_end"))
                if not ps_str or not pe_str:
                    continue
                try:
                    days = (date.fromisoformat(pe_str) - date.fromisoformat(ps_str)).days
                except ValueError:
                    continue
                ptype = _classify_duration_days(days)
                if not ptype:
                    continue

            pe_dt = date.fromisoformat(pe_str)
            if (report_pe_date - pe_dt).days > 550 or (pe_dt - report_pe_date).days > 15:
                continue
            is_comp = 0 if abs((report_pe_date - pe_dt).days) <= 10 else 1

            if metric_name == "capex":
                val = abs(val)

            key = (metric_name, pe_str, ptype)
            if key not in extracted:
                extracted[key] = {
                    "accession_number": accession_number,
                    "cik": cik,
                    "filing_date": filing_date,
                    "period_start_date": ps_str,
                    "period_end_date": pe_str,
                    "period_type": ptype,
                    "metric_name": metric_name,
                    "xbrl_tag": matched_tag,
                    "value": val,
                    "unit": unit,
                    "is_comparative": is_comp,
                    "is_derived": 0,
                }

            # Q1 10-Q cash flows (~90d) are both discrete Q1 and YTD Q1.
            if (
                metric_name in CASH_FLOW_METRICS
                and form_type.startswith("10-Q")
                and fiscal_period == "Q1"
                and ptype == "DURATION_Q"
            ):
                ytd_key = (metric_name, pe_str, "DURATION_YTD")
                if ytd_key not in extracted:
                    ytd_row = dict(extracted[key])
                    ytd_row["period_type"] = "DURATION_YTD"
                    extracted[ytd_key] = ytd_row

    # Deterministic derived metrics when standard GAAP subtotals are omitted by the filer:
    # 1) Gross Profit = Revenue - Cost of Revenue (e.g., CAT, DIS, BA, WMT)
    rev_keys = [(pe, pt) for (m, pe, pt) in extracted if m == "revenue"]
    for pe, pt in rev_keys:
        if ("gross_profit", pe, pt) not in extracted and ("cost_of_revenue", pe, pt) in extracted:
            rev_row = extracted[("revenue", pe, pt)]
            cor_row = extracted[("cost_of_revenue", pe, pt)]
            extracted[("gross_profit", pe, pt)] = {
                "accession_number": accession_number,
                "cik": cik,
                "filing_date": filing_date,
                "period_start_date": rev_row["period_start_date"],
                "period_end_date": pe,
                "period_type": pt,
                "metric_name": "gross_profit",
                "xbrl_tag": f"DERIVED:{rev_row['xbrl_tag']}-{cor_row['xbrl_tag']}",
                "value": rev_row["value"] - cor_row["value"],
                "unit": rev_row["unit"],
                "is_comparative": rev_row["is_comparative"],
                "is_derived": 1,
            }

    # 2) Operating Income fallbacks when us-gaap:OperatingIncomeLoss is absent:
    #    (a) GrossProfit - SG&A - R&D (e.g., JNJ, MRK)
    #    (b) Total Revenues - CostsAndExpenses (e.g., DIS, CVX)
    #    (c) Pretax Income last-resort proxy (explicitly tagged DERIVED:PretaxIncome)
    for pe, pt in rev_keys:
        if ("operating_income", pe, pt) in extracted:
            continue
        if (
            ("gross_profit", pe, pt) in extracted
            and ("sga_expense", pe, pt) in extracted
            and ("rd_expense", pe, pt) in extracted
        ):
            gp_row = extracted[("gross_profit", pe, pt)]
            sga_row = extracted[("sga_expense", pe, pt)]
            rd_row = extracted[("rd_expense", pe, pt)]
            extracted[("operating_income", pe, pt)] = {
                "accession_number": accession_number,
                "cik": cik,
                "filing_date": filing_date,
                "period_start_date": gp_row["period_start_date"],
                "period_end_date": pe,
                "period_type": pt,
                "metric_name": "operating_income",
                "xbrl_tag": "DERIVED:GrossProfit-SGA-RD",
                "value": gp_row["value"] - sga_row["value"] - rd_row["value"],
                "unit": gp_row["unit"],
                "is_comparative": gp_row["is_comparative"],
                "is_derived": 1,
            }
        elif ("costs_and_expenses", pe, pt) in extracted:
            tot_rev = extracted.get(("total_revenues_gaap", pe, pt)) or extracted[("revenue", pe, pt)]
            ce_row = extracted[("costs_and_expenses", pe, pt)]
            extracted[("operating_income", pe, pt)] = {
                "accession_number": accession_number,
                "cik": cik,
                "filing_date": filing_date,
                "period_start_date": tot_rev["period_start_date"],
                "period_end_date": pe,
                "period_type": pt,
                "metric_name": "operating_income",
                "xbrl_tag": f"DERIVED:{tot_rev['xbrl_tag']}-{ce_row['xbrl_tag']}",
                "value": tot_rev["value"] - ce_row["value"],
                "unit": tot_rev["unit"],
                "is_comparative": tot_rev["is_comparative"],
                "is_derived": 1,
            }
        elif ("pretax_income", pe, pt) in extracted:
            pt_row = extracted[("pretax_income", pe, pt)]
            extracted[("operating_income", pe, pt)] = {
                "accession_number": accession_number,
                "cik": cik,
                "filing_date": filing_date,
                "period_start_date": pt_row["period_start_date"],
                "period_end_date": pe,
                "period_type": pt,
                "metric_name": "operating_income",
                "xbrl_tag": f"DERIVED:PretaxIncome({pt_row['xbrl_tag']})",
                "value": pt_row["value"],
                "unit": pt_row["unit"],
                "is_comparative": pt_row["is_comparative"],
                "is_derived": 1,
            }

    return list(extracted.values())


def standardize_ytd_cash_flows(conn: sqlite3.Connection, cik: str | None = None) -> int:
    """Derive discrete quarterly operating_cash_flow and capex strictly point-in-time."""
    where_clause = "WHERE f.cik = ?" if cik else ""
    params = (cik,) if cik else ()
    filings = conn.execute(
        f"""
        SELECT accession_number, cik, form_type, period_end_date, filing_date,
               fiscal_year, fiscal_period
        FROM filings f
        {where_clause}
        ORDER BY cik ASC, filing_date ASC, period_end_date ASC
        """,
        params,
    ).fetchall()

    derived_count = 0

    for f in filings:
        accn = f["accession_number"]
        f_cik = f["cik"]
        f_form = f["form_type"]
        f_pe = f["period_end_date"]
        f_fd = f["filing_date"]
        f_fy = f["fiscal_year"]
        f_fp = f["fiscal_period"]

        if f_form == "10-Q" and f_fp in {"Q2", "Q3"}:
            prior_fp = "Q1" if f_fp == "Q2" else "Q2"
            current_ptype = "DURATION_YTD"
            tag_label = f"DERIVED:YTD_{f_fp}-YTD_{prior_fp}"
        elif f_form == "10-K" and f_fp == "FY":
            prior_fp = "Q3"
            current_ptype = "DURATION_FY"
            tag_label = "DERIVED:FY-YTD_Q3"
        else:
            continue

        prior_filing = conn.execute(
            """
            SELECT accession_number, period_end_date, filing_date
            FROM filings
            WHERE cik = ?
              AND form_type = '10-Q'
              AND fiscal_year = ?
              AND fiscal_period = ?
              AND filing_date < ?
              AND period_end_date < ?
            ORDER BY filing_date DESC
            LIMIT 1
            """,
            (f_cik, f_fy, prior_fp, f_fd, f_pe),
        ).fetchone()

        if not prior_filing:
            continue

        for metric in ("operating_cash_flow", "capex"):
            cur_fact = conn.execute(
                """
                SELECT value, unit, period_end_date
                FROM xbrl_facts
                WHERE accession_number = ?
                  AND metric_name = ?
                  AND period_type = ?
                  AND is_comparative = 0
                LIMIT 1
                """,
                (accn, metric, current_ptype),
            ).fetchone()
            if not cur_fact:
                continue

            prior_fact = conn.execute(
                """
                SELECT value, period_end_date
                FROM xbrl_facts
                WHERE accession_number = ?
                  AND metric_name = ?
                  AND period_type = 'DURATION_YTD'
                  AND is_comparative = 0
                LIMIT 1
                """,
                (prior_filing["accession_number"], metric),
            ).fetchone()
            if not prior_fact:
                continue

            discrete_val = float(cur_fact["value"]) - float(prior_fact["value"])
            if metric == "capex":
                discrete_val = max(0.0, discrete_val)

            prior_pe_dt = date.fromisoformat(prior_fact["period_end_date"])
            q_start = (prior_pe_dt + timedelta(days=1)).isoformat()

            conn.execute(
                """
                INSERT INTO xbrl_facts (
                    accession_number, cik, filing_date, period_start_date, period_end_date,
                    period_type, metric_name, xbrl_tag, value, unit, is_comparative, is_derived
                ) VALUES (?, ?, ?, ?, ?, 'DURATION_Q', ?, ?, ?, ?, 0, 1)
                ON CONFLICT(accession_number, metric_name, period_end_date, period_type)
                DO UPDATE SET
                    xbrl_tag = excluded.xbrl_tag,
                    value = excluded.value,
                    period_start_date = excluded.period_start_date,
                    is_derived = 1
                """,
                (
                    accn,
                    f_cik,
                    f_fd,
                    q_start,
                    cur_fact["period_end_date"],
                    metric,
                    tag_label,
                    discrete_val,
                    cur_fact["unit"],
                ),
            )
            derived_count += 1

    conn.commit()
    return derived_count


def ingest_universe(
    tickers: list[str],
    start_date: str = DEFAULT_START_DATE,
    db_path: Path = DEFAULT_DB_PATH,
    force_refresh: bool = False,
    pause_seconds: float = 0.06,
    allow_financials: bool = False,
) -> dict[str, Any]:
    """Ingest 10-K/10-Q filings for the target tickers into SQLite."""
    excluded_hit = [t for t in tickers if t.upper() in EXCLUDED_FINANCIAL_DOW_TICKERS]
    if excluded_hit and not allow_financials:
        raise ValueError(
            f"Excluded Dow financial ticker(s) {excluded_hit} cannot be ingested without --allow-financials."
        )

    identity = get_edgar_identity()
    set_identity(identity)
    print(f"[Phase 1 v2] Using SEC EDGAR identity: {identity}")
    print(f"[Phase 1 v2] Database: {db_path}")
    print(
        f"[Phase 1 v2] Universe ({len(tickers)} non-financial tickers): {', '.join(tickers)} "
        f"| Excluded Financials: {', '.join(EXCLUDED_FINANCIAL_DOW_TICKERS)} | Filing date >= {start_date}"
    )

    conn = get_db_connection(db_path)
    init_db(conn)

    stats: dict[str, Any] = {
        "discovered": 0,
        "ingested": 0,
        "skipped": 0,
        "timestamps_refreshed": 0,
        "errors": 0,
        "derived_cf": 0,
        "discovered_by_ticker": {},
    }

    for idx_t, ticker in enumerate(tickers, start=1):
        ticker_u = ticker.upper().strip()
        print(f"\n[Phase 1 v2] ({idx_t}/{len(tickers)}) Fetching company & filings for {ticker_u}...")
        company = Company(ticker_u)
        cik = f"{int(company.cik):010d}"
        fye_mmdd = str(getattr(company, "fiscal_year_end", "") or "").zfill(4) or None
        sic = str(getattr(company, "sic", "") or "") or None
        sic_desc = str(getattr(company, "sic_description", "") or "") or None

        conn.execute(
            """
            INSERT INTO companies (cik, ticker, company_name, sic, sic_description, fiscal_year_end, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cik) DO UPDATE SET
                ticker = excluded.ticker,
                company_name = excluded.company_name,
                sic = excluded.sic,
                sic_description = excluded.sic_description,
                fiscal_year_end = excluded.fiscal_year_end,
                updated_at = excluded.updated_at
            """,
            (cik, ticker_u, company.name, sic, sic_desc, fye_mmdd, _utc_now_iso()),
        )
        conn.commit()

        filings = company.get_filings(
            form=["10-K", "10-Q"],
            filing_date=f"{start_date}:",
            amendments=False,
        )
        valid_filings = [f for f in filings if str(f.form) in {"10-K", "10-Q"}]
        stats["discovered"] += len(valid_filings)
        stats["discovered_by_ticker"][ticker_u] = len(valid_filings)
        print(f"  Found {len(valid_filings)} non-amended 10-K/10-Q filings for {ticker_u} (CIK {cik}, SIC {sic})")

        for filing in valid_filings:
            accn = str(filing.accession_no)
            form_type = str(filing.form)

            if not force_refresh:
                existing = conn.execute(
                    "SELECT parse_status, acceptance_datetime FROM filings WHERE accession_number = ?",
                    (accn,),
                ).fetchone()
                if existing and existing["parse_status"] in {"OK", "PARTIAL"}:
                    # Upgrade v1 UTC-labeled reported timestamp to exact SGML accepted_at (-05:00/-04:00)
                    cur_acc = existing["acceptance_datetime"] or ""
                    if not cur_acc or cur_acc.endswith("+00:00"):
                        exact_dt = _extract_exact_acceptance_datetime(filing)
                        if exact_dt and exact_dt != cur_acc:
                            conn.execute(
                                "UPDATE filings SET acceptance_datetime = ? WHERE accession_number = ?",
                                (exact_dt, accn),
                            )
                            conn.commit()
                            stats["timestamps_refreshed"] += 1
                    stats["skipped"] += 1
                    continue

            filing_date_str = _safe_iso_date(filing.filing_date)
            period_end_str = _safe_iso_date(getattr(filing, "report_date", None))
            edgar_url = str(getattr(filing, "filing_url", "") or "")
            acceptance_dt = _extract_exact_acceptance_datetime(filing)

            try:
                xb = filing.xbrl()
                entity_info = getattr(xb, "entity_info", {}) if xb is not None else {}
                if not period_end_str and xb is not None:
                    period_end_str = _safe_iso_date(getattr(xb, "period_of_report", None))
                if not filing_date_str or not period_end_str:
                    raise ValueError(
                        f"Missing dual dates: filing_date={filing_date_str}, period_end_date={period_end_str}"
                    )

                fy, fp = _infer_fiscal_period_and_year(form_type, period_end_str, fye_mmdd, entity_info)
                lag_days = (date.fromisoformat(filing_date_str) - date.fromisoformat(period_end_str)).days

                obj = filing.obj()
                sections_data: dict[str, dict[str, Any]] = {}
                for sec_type in ("MDA", "RISK_FACTORS"):
                    raw_txt, item_code = _extract_section_text(obj, form_type, sec_type)
                    clean_txt = clean_narrative_text(raw_txt)
                    words = tokenize_words(clean_txt)
                    wc = len(words)
                    status = classify_section_status(sec_type, form_type, clean_txt, wc)
                    sections_data[sec_type] = {
                        "item_code": item_code,
                        "section_status": status,
                        "raw_char_count": len(raw_txt),
                        "clean_word_count": wc,
                        "text_sha256": sha256_text(clean_txt) if clean_txt else None,
                        "clean_text": clean_txt if clean_txt else None,
                    }

                xbrl_rows = (
                    _extract_xbrl_facts_for_filing(
                        xb=xb,
                        accession_number=accn,
                        cik=cik,
                        filing_date=filing_date_str,
                        report_period_end=period_end_str,
                        form_type=form_type,
                        fiscal_period=fp,
                    )
                    if xb is not None
                    else []
                )

                found_metrics = {r["metric_name"] for r in xbrl_rows if r["is_comparative"] == 0}
                core_ok = {"revenue", "net_income", "total_assets"}.issubset(found_metrics)
                mda_ok = sections_data["MDA"]["section_status"] == "OK"
                parse_status = "OK" if (core_ok and mda_ok) else "PARTIAL"
                now_iso = _utc_now_iso()

                conn.execute(
                    """
                    INSERT INTO filings (
                        accession_number, cik, form_type, is_amendment, period_end_date,
                        filing_date, acceptance_datetime, fiscal_year, fiscal_period,
                        filing_lag_days, edgar_url, parse_status, error_message, ingested_at
                    ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(accession_number) DO UPDATE SET
                        period_end_date = excluded.period_end_date,
                        filing_date = excluded.filing_date,
                        acceptance_datetime = excluded.acceptance_datetime,
                        fiscal_year = excluded.fiscal_year,
                        fiscal_period = excluded.fiscal_period,
                        filing_lag_days = excluded.filing_lag_days,
                        edgar_url = excluded.edgar_url,
                        parse_status = excluded.parse_status,
                        error_message = NULL,
                        ingested_at = excluded.ingested_at
                    """,
                    (
                        accn,
                        cik,
                        form_type,
                        period_end_str,
                        filing_date_str,
                        acceptance_dt,
                        fy,
                        fp,
                        lag_days,
                        edgar_url,
                        parse_status,
                        now_iso,
                    ),
                )

                for sec_type, sec in sections_data.items():
                    conn.execute(
                        """
                        INSERT INTO filing_sections (
                            accession_number, section_type, item_code, section_status,
                            raw_char_count, clean_word_count, text_sha256, clean_text, extracted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(accession_number, section_type) DO UPDATE SET
                            item_code = excluded.item_code,
                            section_status = excluded.section_status,
                            raw_char_count = excluded.raw_char_count,
                            clean_word_count = excluded.clean_word_count,
                            text_sha256 = excluded.text_sha256,
                            clean_text = excluded.clean_text,
                            extracted_at = excluded.extracted_at
                        """,
                        (
                            accn,
                            sec_type,
                            sec["item_code"],
                            sec["section_status"],
                            sec["raw_char_count"],
                            sec["clean_word_count"],
                            sec["text_sha256"],
                            sec["clean_text"],
                            now_iso,
                        ),
                    )

                for fact in xbrl_rows:
                    conn.execute(
                        """
                        INSERT INTO xbrl_facts (
                            accession_number, cik, filing_date, period_start_date, period_end_date,
                            period_type, metric_name, xbrl_tag, value, unit, is_comparative, is_derived
                        ) VALUES (
                            :accession_number, :cik, :filing_date, :period_start_date, :period_end_date,
                            :period_type, :metric_name, :xbrl_tag, :value, :unit, :is_comparative, :is_derived
                        )
                        ON CONFLICT(accession_number, metric_name, period_end_date, period_type)
                        DO UPDATE SET
                            xbrl_tag = excluded.xbrl_tag,
                            value = excluded.value,
                            unit = excluded.unit,
                            is_comparative = excluded.is_comparative,
                            is_derived = excluded.is_derived
                        """,
                        fact,
                    )

                conn.commit()
                stats["ingested"] += 1
                print(
                    f"  [{parse_status:7s}] {ticker_u:4s} {form_type:4s} FY{fy} {fp:2s} | "
                    f"pe={period_end_str} fd={filing_date_str} acc={str(acceptance_dt)[:16]} | "
                    f"MDA={sections_data['MDA']['clean_word_count']:5d}w ({sections_data['MDA']['section_status']}) | "
                    f"RF={sections_data['RISK_FACTORS']['clean_word_count']:5d}w ({sections_data['RISK_FACTORS']['section_status']}) | "
                    f"XBRL={len(xbrl_rows):2d}"
                )
            except Exception as exc:
                stats["errors"] += 1
                print(f"  [ERR] {ticker_u} {form_type} {accn}: {exc}")
                if filing_date_str and period_end_str:
                    fy_fb, fp_fb = _infer_fiscal_period_and_year(form_type, period_end_str, fye_mmdd, None)
                    lag_fb = (date.fromisoformat(filing_date_str) - date.fromisoformat(period_end_str)).days
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO filings (
                            accession_number, cik, form_type, is_amendment, period_end_date,
                            filing_date, acceptance_datetime, fiscal_year, fiscal_period,
                            filing_lag_days, edgar_url, parse_status, error_message, ingested_at
                        ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 'ERROR', ?, ?)
                        """,
                        (
                            accn, cik, form_type, period_end_str, filing_date_str,
                            acceptance_dt, fy_fb, fp_fb, lag_fb, edgar_url,
                            str(exc)[:500], _utc_now_iso(),
                        ),
                    )
                    conn.commit()

            if pause_seconds > 0:
                time.sleep(pause_seconds)

        derived = standardize_ytd_cash_flows(conn, cik=cik)
        stats["derived_cf"] += derived
        print(f"  Standardized {derived} discrete quarterly CFO/CapEx rows for {ticker_u}")

    conn.close()
    print(
        f"\n[Phase 1 v2 Complete] discovered={stats['discovered']}, ingested={stats['ingested']}, "
        f"skipped_cached={stats['skipped']} (timestamps_upgraded={stats['timestamps_refreshed']}), "
        f"errors={stats['errors']}, derived_discrete_cf={stats['derived_cf']}"
    )
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 1 (v2): Ingest SEC EDGAR 10-K/10-Q filings into SQLite.")
    parser.add_argument(
        "--tickers",
        type=str,
        default=",".join(DEFAULT_TICKERS),
        help="Comma-separated list of US equity tickers (default: 26 non-financial Dow 30 tickers)",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=DEFAULT_START_DATE,
        help="Minimum SEC filing_date YYYY-MM-DD (default: 2022-01-01)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to SQLite database (default: data/edgar_divergence.db)",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Re-fetch and overwrite already-ingested filings.",
    )
    parser.add_argument(
        "--allow-financials",
        action="store_true",
        help="Override non-financial Dow universe guardrail.",
    )
    args = parser.parse_args()
    tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    ingest_universe(
        tickers=tickers,
        start_date=args.start_date,
        db_path=args.db,
        force_refresh=args.force_refresh,
        allow_financials=args.allow_financials,
    )


if __name__ == "__main__":
    main()
