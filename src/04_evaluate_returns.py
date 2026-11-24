#!/usr/bin/env python3
"""Phase 4 (v2.2): Look-Ahead-Free Post-Filing Excess Return Evaluation (SPY & GICS Sector-ETF)
with Pooled and Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat) and PIT vs. Ex-Post Quintiles.

Using yfinance adjusted closes vs. SPY and SPDR GICS Sector ETFs (XLK, XLV, XLI, XLP, XLY,
XLE, XLC, XLB), measures forward excess returns (+5d, +21d, +63d trading days) anchored
strictly AFTER each filing's SEC acceptance_datetime (15:30 ET execution cutoff: filings
at/after 15:30 ET or on non-trading days anchor at the NEXT trading day's close -> zero
intraday/same-day lookahead leakage).

Computes:
  1. Pooled Spearman Rank IC, t-statistics, and p-values (vs. SPY and vs. GICS Sector ETF).
  2. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat), grouped by calendar filing
     quarter (requiring n >= 10 filings/quarter), reporting time-series mean quarterly IC,
     Student-t statistic (df = Q - 1), two-sided p-value, and expected-sign quarterly hit rate.
     This uses Fama-MacBeth-style time-series inference on quarterly cross-sectional Spearman
     Rank ICs to address earnings-season clustering—not a multivariate Fama-MacBeth (1973)
     cross-sectional OLS regression.
  3. Both descriptive full-sample `ex_post_quintile` sorts (non-tradable) and strictly
     point-in-time `pit_quintile` sorts computed exclusively from filings with strictly earlier
     `acceptance_datetime` after an initial 25-filing burn-in (earlier filings marked null).

Persists results to SQLite (return_evaluations & validation_summary) and generates
publication-grade matplotlib charts in outputs/charts/.
"""

from __future__ import annotations

import argparse
import bisect
import math
import sys
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402
from scipy import stats  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    DEFAULT_CHARTS_DIR,
    DEFAULT_DB_PATH,
    SECTOR_ETF_NAMES,
    TICKER_TO_SECTOR_ETF,
    get_db_connection,
    init_db,
    resolve_sector_etf,
)

ET_TZ = ZoneInfo("America/New_York")
PRE_CLOSE_CUTOFF_ET = dt_time(15, 30)  # 30-min execution buffer before 16:00 ET close
HORIZONS = (5, 21, 63)
MIN_QUARTER_OBS = 10
PIT_QUINTILE_BURN_IN = 25
PRICES_CACHE_PATH = PROJECT_ROOT / "data" / "prices_adj_close.csv"

QUINTILE_LABELS = ["Q1_BULLISH", "Q2", "Q3_MID", "Q4", "Q5_BEARISH"]
REGIME_ORDER = [
    "BULLISH_DIVERGENCE",
    "ALIGNED_STRONG",
    "NEUTRAL",
    "ALIGNED_WEAK",
    "BEARISH_DIVERGENCE",
]

# (column_key, display_label, expected_ic_sign: -1 = negative expected, +1 = positive expected)
FACTOR_SPECS: list[tuple[str, str, int]] = [
    ("divergence_score", "Divergence Score (D = F - T)", -1),
    ("fundamentals_score", "Fundamentals Score (F)", +1),
    ("tone_score", "Management Tone & Stability Score (T)", +1),
    ("accrual_ratio", "Accrual Ratio ((NI - OCF) / Avg Assets)", -1),
    ("mda_disclosure_drift", "MD&A Disclosure Drift (1 - CosineSim)", -1),
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def filing_date_to_calendar_quarter(filing_date_str: str) -> str:
    """Convert ISO YYYY-MM-DD filing_date to calendar filing quarter string (e.g., '2026-Q3')."""
    dt = date.fromisoformat(filing_date_str)
    q = (dt.month - 1) // 3 + 1
    return f"{dt.year}-Q{q}"


def validate_sector_etf_mapping(tickers: Iterable[str]) -> dict[str, tuple[str, str]]:
    """Resolve and validate SPDR GICS Sector ETF for every ticker; fail loudly if any unmapped."""
    mapping: dict[str, tuple[str, str]] = {}
    unmapped: list[str] = []
    for t in sorted({sym.strip().upper() for sym in tickers}):
        try:
            mapping[t] = resolve_sector_etf(t)
        except ValueError:
            unmapped.append(t)
    if unmapped:
        raise ValueError(
            f"Unmapped GICS Sector ETF for ticker(s): {unmapped}. "
            f"All tickers must be explicitly mapped in TICKER_TO_SECTOR_ETF."
        )
    return mapping


def resolve_post_filing_entry_date(
    filing_date_str: str,
    acceptance_datetime_str: str | None,
    trading_dates: list[date],
    cutoff_et: dt_time = PRE_CLOSE_CUTOFF_ET,
) -> tuple[date | None, str | None, str]:
    """Resolve strictly look-ahead-free entry close date AFTER SEC acceptance_datetime.

    Rules (US/Eastern NYSE calendar):
      1. If acceptance_datetime is present and converts to ET:
         - If ET date is a trading day AND ET time < 15:30 ET:
             entry = that trading day's 16:00 ET close (strictly >= 30 min after filing;
             forward returns begin at 16:00 ET close, excluding same-day intraday move).
         - Otherwise (filed >= 15:30 ET after/near close, or weekend/holiday):
             entry = first trading day STRICTLY AFTER ET date.
      2. If acceptance_datetime is missing/unparseable:
         - Ultra-conservative fallback: first trading day STRICTLY AFTER filing_date.

    Returns (entry_date, acceptance_et_iso, entry_rule).
    """
    if not trading_dates:
        return None, None, "NO_TRADING_CALENDAR"

    trading_set = set(trading_dates)
    fd_date = date.fromisoformat(filing_date_str)

    if acceptance_datetime_str:
        try:
            raw_s = acceptance_datetime_str.strip().replace("Z", "+00:00")
            parsed = datetime.fromisoformat(raw_s)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ET_TZ)
            et_dt = parsed.astimezone(ET_TZ)
            et_iso = et_dt.isoformat()
            et_date = et_dt.date()

            # Enforce floor at filing_date in case of anomalous timezone drift
            anchor_date = max(et_date, fd_date)
            if anchor_date == et_date and et_date in trading_set and et_dt.time() < cutoff_et:
                return et_date, et_iso, "SAME_DAY_CLOSE_PRE_1530_ET"

            # Next trading day strictly AFTER anchor_date
            pos = bisect.bisect_right(trading_dates, anchor_date)
            if pos < len(trading_dates):
                return trading_dates[pos], et_iso, "NEXT_TRADING_DAY_CLOSE_POST_1530_ET"
            return None, et_iso, "AFTER_MARKET_DATA_END"
        except Exception:
            pass

    # Fallback when timestamp missing: strictly next trading day after filing_date
    pos = bisect.bisect_right(trading_dates, fd_date)
    if pos < len(trading_dates):
        return trading_dates[pos], None, "NEXT_TRADING_DAY_CLOSE_NO_TIMESTAMP"
    return None, None, "AFTER_MARKET_DATA_END"


def _download_single_adj_close(
    sym: str,
    start_date: str,
    end_date: str | None = None,
) -> pd.Series:
    """Download single-symbol split/dividend-adjusted daily close series via yfinance."""
    kwargs: dict[str, Any] = {
        "start": start_date,
        "auto_adjust": False,
        "progress": False,
        "threads": False,
    }
    if end_date is not None:
        kwargs["end"] = end_date
    df = yf.download(sym, **kwargs)
    if df.empty:
        raise RuntimeError(f"yfinance returned no adjusted close data for required symbol {sym!r}")
    if isinstance(df.columns, pd.MultiIndex):
        adj = df["Adj Close"][sym] if ("Adj Close", sym) in df.columns else df["Adj Close"].iloc[:, 0]
    else:
        adj = df["Adj Close"] if "Adj Close" in df.columns else df["Close"]
    adj = adj.dropna()
    adj.index = pd.to_datetime(adj.index).tz_localize(None)
    return adj


def fetch_adjusted_close_prices(
    tickers: list[str],
    start_date: str = "2022-01-01",
    cache_path: Path = PRICES_CACHE_PATH,
    refresh: bool = False,
    extra_benchmarks: Iterable[str] | None = None,
) -> pd.DataFrame:
    """Download/load split- and dividend-adjusted daily closes for tickers + SPY + Sector ETFs.

    When an existing price cache is present and `refresh=False`, any newly required symbols
    (such as GICS Sector ETFs) are downloaded incrementally over the exact cached date window
    so existing stock & SPY series remain 100% bit-identical.
    """
    needed_set = set(tickers) | {"SPY"}
    if extra_benchmarks:
        needed_set |= {b.strip().upper() for b in extra_benchmarks}
    needed = sorted(needed_set)

    tz_dir = DEFAULT_CACHE_DIR / "yf_tz_cache"
    tz_dir.mkdir(parents=True, exist_ok=True)
    yf.set_tz_cache_location(str(tz_dir))

    if cache_path.is_file() and not refresh:
        cached = pd.read_csv(cache_path, index_col=0, parse_dates=True).sort_index()
        if len(cached) > 200:
            missing = [s for s in needed if s not in cached.columns]
            if not missing:
                print(
                    f"[Phase 4] Loaded cached adjusted closes from {cache_path} "
                    f"({cached.shape[0]} days, {len(needed)} symbols incl. SPY & Sector ETFs)"
                )
                return cached[needed].sort_index()

            # Incrementally fetch only missing benchmark/ticker symbols over the exact same window
            win_start = cached.index.min().strftime("%Y-%m-%d")
            win_end = (cached.index.max() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            print(
                f"[Phase 4] Incrementally downloading {len(missing)} missing symbol(s) "
                f"({', '.join(missing)}) over cached window {win_start}..{cached.index.max().strftime('%Y-%m-%d')}..."
            )
            for sym in missing:
                adj = _download_single_adj_close(sym, start_date=win_start, end_date=win_end)
                cached[sym] = adj.reindex(cached.index)
                missing_days = int(cached[sym].isna().sum())
                if missing_days > 0:
                    raise RuntimeError(
                        f"Downloaded symbol {sym!r} has {missing_days} missing trading day(s) "
                        f"inside cached window {win_start}..{cached.index.max().strftime('%Y-%m-%d')}."
                    )
            cached = cached[sorted(cached.columns)].sort_index()
            cached.to_csv(cache_path)
            print(
                f"[Phase 4] Updated cached adjusted close matrix at {cache_path}: "
                f"{cached.shape[0]} trading days x {cached.shape[1]} symbols"
            )
            return cached[needed].sort_index()

    print(f"[Phase 4] Downloading yfinance Adjusted Closes for {len(needed)} symbols sequentially...")
    series_map: dict[str, pd.Series] = {}
    for sym in needed:
        series_map[sym] = _download_single_adj_close(sym, start_date=start_date)

    prices = pd.DataFrame(series_map).sort_index()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    prices.to_csv(cache_path)
    print(f"[Phase 4] Saved adjusted close matrix to {cache_path}: {prices.shape[0]} trading days x {prices.shape[1]} symbols")
    return prices[needed]


def compute_spearman_stats(x_vals: list[float], y_vals: list[float]) -> dict[str, Any]:
    """Compute pooled Spearman Rank IC, t-statistic, and two-sided p-value."""
    pairs = [
        (float(x), float(y))
        for x, y in zip(x_vals, y_vals)
        if x is not None and y is not None and not math.isnan(x) and not math.isnan(y)
    ]
    n = len(pairs)
    if n < 4:
        return {"n": n, "ic": None, "t_stat": None, "p_value": None}

    xs = np.array([p[0] for p in pairs], dtype=np.float64)
    ys = np.array([p[1] for p in pairs], dtype=np.float64)
    if np.std(xs) == 0.0 or np.std(ys) == 0.0:
        return {"n": n, "ic": 0.0, "t_stat": 0.0, "p_value": 1.0}

    res = stats.spearmanr(xs, ys)
    ic = float(res.statistic)
    pval = float(res.pvalue)
    denom = max(1.0 - ic * ic, 1e-12)
    t_stat = ic * math.sqrt((n - 2.0) / denom)
    return {"n": n, "ic": ic, "t_stat": t_stat, "p_value": pval}


def compute_quarterly_cross_sectional_ic(
    df: pd.DataFrame,
    signal_col: str,
    ret_col: str,
    expected_sign: int,
    quarter_col: str = "filing_quarter",
    min_quarter_obs: int = MIN_QUARTER_OBS,
) -> dict[str, Any]:
    """Compute Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat).

    Uses Fama-MacBeth-style time-series inference on quarterly cross-sectional Spearman Rank ICs
    to address earnings-season clustering—not a multivariate Fama-MacBeth (1973) cross-sectional
    OLS regression.

    Procedure:
      1. Group scored filings by calendar filing quarter (e.g., '2024-Q2').
      2. Within each quarter with n >= min_quarter_obs non-null (signal, excess_return) pairs,
         compute cross-sectional Spearman Rank IC rho_q.
      3. Across the Q qualifying quarters:
           - mean_ic  = mean(rho_q)
           - se_ic    = std(rho_q, ddof=1) / sqrt(Q)
           - t_stat   = mean_ic / se_ic          (Student-t with df = Q - 1)
           - p_value  = 2 * (1 - F_{t, Q-1}(|t_stat|))
           - hit_rate = fraction of quarters where rho_q has the expected sign
                        (< 0 if expected_sign < 0, > 0 if expected_sign > 0).
    """
    if df.empty or quarter_col not in df.columns or signal_col not in df.columns or ret_col not in df.columns:
        return {
            "n_quarters": 0,
            "n_obs": 0,
            "mean_ic": None,
            "std_ic": None,
            "se_ic": None,
            "t_stat": None,
            "p_value": None,
            "expected_sign": expected_sign,
            "hit_rate": None,
            "quarterly_details": [],
            "excluded_quarters": [],
        }

    quarterly_details: list[dict[str, Any]] = []
    excluded_quarters: list[dict[str, Any]] = []

    for q_label in sorted(df[quarter_col].dropna().unique()):
        sub = df[df[quarter_col] == q_label][[signal_col, ret_col]].dropna()
        n_q = len(sub)
        if n_q < min_quarter_obs:
            excluded_quarters.append({"quarter": str(q_label), "n": int(n_q)})
            continue

        xs = sub[signal_col].to_numpy(dtype=np.float64)
        ys = sub[ret_col].to_numpy(dtype=np.float64)
        if np.std(xs) == 0.0 or np.std(ys) == 0.0:
            q_ic = 0.0
        else:
            q_ic = float(stats.spearmanr(xs, ys).statistic)
        quarterly_details.append({"quarter": str(q_label), "n": int(n_q), "ic": q_ic})

    q_count = len(quarterly_details)
    n_total = int(sum(d["n"] for d in quarterly_details))
    if q_count == 0:
        return {
            "n_quarters": 0,
            "n_obs": 0,
            "mean_ic": None,
            "std_ic": None,
            "se_ic": None,
            "t_stat": None,
            "p_value": None,
            "expected_sign": expected_sign,
            "hit_rate": None,
            "quarterly_details": quarterly_details,
            "excluded_quarters": excluded_quarters,
        }

    arr = np.array([d["ic"] for d in quarterly_details], dtype=np.float64)
    mean_ic = float(np.mean(arr))
    hit_rate = float(np.mean(arr < 0.0)) if expected_sign < 0 else float(np.mean(arr > 0.0))

    if q_count < 2:
        return {
            "n_quarters": q_count,
            "n_obs": n_total,
            "mean_ic": mean_ic,
            "std_ic": None,
            "se_ic": None,
            "t_stat": None,
            "p_value": None,
            "expected_sign": expected_sign,
            "hit_rate": hit_rate,
            "quarterly_details": quarterly_details,
            "excluded_quarters": excluded_quarters,
        }

    std_ic = float(np.std(arr, ddof=1))
    se_ic = std_ic / math.sqrt(q_count)
    if se_ic == 0.0:
        t_stat = 0.0 if mean_ic == 0.0 else math.copysign(999.0, mean_ic)
        p_value = 1.0 if mean_ic == 0.0 else 0.0
    else:
        t_stat = mean_ic / se_ic
        p_value = float(2.0 * stats.t.sf(abs(t_stat), df=q_count - 1))

    return {
        "n_quarters": q_count,
        "n_obs": n_total,
        "mean_ic": mean_ic,
        "std_ic": std_ic,
        "se_ic": se_ic,
        "t_stat": t_stat,
        "p_value": p_value,
        "expected_sign": expected_sign,
        "hit_rate": hit_rate,
        "quarterly_details": quarterly_details,
        "excluded_quarters": excluded_quarters,
    }


# Backward-compatible alias
compute_fama_macbeth_quarterly_ic = compute_quarterly_cross_sectional_ic


def assign_ex_post_divergence_quintiles(scores: pd.Series) -> pd.Series:
    """Deterministically assign full-sample ex-post quintiles (`ex_post_quintile`) on D = F - T.

    Descriptive full-sample cross-sectional sort ONLY (uses full-sample `pd.qcut` ranks and
    therefore is NOT a tradable historical strategy; use `assign_pit_divergence_quintiles`
    for strictly point-in-time historical evaluation).

    Mapping:
      - Q1_BULLISH: lowest / most negative D = F - T (Tone > Fundamentals; Bullish Divergence)
      - Q3_MID:     middle / neutral D
      - Q5_BEARISH: highest / most positive D = F - T (Fundamentals > Tone; Bearish Divergence)
    """
    valid = scores.dropna()
    out = pd.Series([None] * len(scores), index=scores.index, dtype="object")
    if len(valid) < 5:
        return out
    ranks = valid.rank(method="first")
    bins = pd.qcut(ranks, q=5, labels=QUINTILE_LABELS)
    out.loc[valid.index] = bins.astype(str)
    return out


# Backward-compatible alias
assign_divergence_quintiles = assign_ex_post_divergence_quintiles


def _parse_pit_timestamp_utc(acceptance_dt: Any, filing_date_val: Any = None) -> pd.Timestamp | None:
    """Parse SEC acceptance_datetime (or filing_date fallback) into a canonical UTC Timestamp."""
    if acceptance_dt is not None and not (isinstance(acceptance_dt, float) and math.isnan(acceptance_dt)):
        s = str(acceptance_dt).strip()
        if s:
            raw = s.replace("Z", "+00:00")
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ET_TZ)
            return pd.Timestamp(parsed.astimezone(timezone.utc))
    if filing_date_val is not None and not (isinstance(filing_date_val, float) and math.isnan(filing_date_val)):
        s = str(filing_date_val).strip()
        if s:
            d = date.fromisoformat(s[:10])
            parsed = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=ET_TZ)
            return pd.Timestamp(parsed.astimezone(timezone.utc))
    return None


def assign_pit_divergence_quintiles(
    df: pd.DataFrame,
    score_col: str = "divergence_score",
    timestamp_col: str = "acceptance_datetime",
    filing_date_col: str = "filing_date",
    burn_in: int = PIT_QUINTILE_BURN_IN,
) -> pd.Series:
    """Assign strictly point-in-time `pit_quintile` using ONLY filings with strictly earlier acceptance_datetime.

    Procedure (zero future leakage):
      1. Canonicalize each filing's `acceptance_datetime` to UTC (falling back to end-of-day
         `filing_date` ET only if timestamp is missing).
      2. Process unique timestamps in strictly ascending chronological order.
      3. For a filing at timestamp `t`, compute empirical 20th/40th/60th/80th percentile cutoffs
         exclusively over scored filings with timestamp STRICTLY `< t`.
      4. If fewer than `burn_in` (default 25) strictly earlier scored filings exist, mark `None`.
      5. Otherwise map `score <= q20 -> Q1_BULLISH`, `<= q40 -> Q2`, `<= q60 -> Q3_MID`,
         `<= q80 -> Q4`, `> q80 -> Q5_BEARISH`, then append timestamp `t`'s scores to the
         historical pool ONLY AFTER all filings at timestamp `t` have been scored.
    """
    out = pd.Series([None] * len(df), index=df.index, dtype="object")
    if df.empty or score_col not in df.columns:
        return out

    has_ts_col = timestamp_col in df.columns
    has_fd_col = filing_date_col in df.columns

    buckets_by_ts: dict[pd.Timestamp, list[tuple[Any, float]]] = {}
    for idx, row in df.iterrows():
        raw_score = row[score_col]
        if raw_score is None or pd.isna(raw_score):
            continue
        score = float(raw_score)
        if math.isnan(score):
            continue
        ts = _parse_pit_timestamp_utc(
            row[timestamp_col] if has_ts_col else None,
            row[filing_date_col] if has_fd_col else None,
        )
        if ts is None:
            continue
        buckets_by_ts.setdefault(ts, []).append((idx, score))

    prior_scores: list[float] = []
    for ts in sorted(buckets_by_ts.keys()):
        group = buckets_by_ts[ts]
        if len(prior_scores) >= burn_in:
            q20, q40, q60, q80 = np.quantile(
                np.asarray(prior_scores, dtype=np.float64),
                [0.2, 0.4, 0.6, 0.8],
            )
            for idx, score in group:
                if score <= q20:
                    out.at[idx] = QUINTILE_LABELS[0]
                elif score <= q40:
                    out.at[idx] = QUINTILE_LABELS[1]
                elif score <= q60:
                    out.at[idx] = QUINTILE_LABELS[2]
                elif score <= q80:
                    out.at[idx] = QUINTILE_LABELS[3]
                else:
                    out.at[idx] = QUINTILE_LABELS[4]
        for _, score in group:
            prior_scores.append(score)

    return out


def _sig_stars(p_val: float | None) -> str:
    if p_val is None or math.isnan(p_val):
        return ""
    if p_val < 0.01:
        return "**"
    if p_val < 0.05:
        return "*"
    return ""


def _generate_charts(
    eval_df: pd.DataFrame,
    ic_summary: dict[tuple[str, str, int], dict[str, Any]],
    fm_summary: dict[tuple[str, str, int], dict[str, Any]],
    prices: pd.DataFrame,
    charts_dir: Path,
    case_study_ticker: str | None = None,
) -> dict[str, Any]:
    """Generate 3 publication-grade matplotlib charts in outputs/charts/."""
    charts_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "axes.edgecolor": "#CBD5E1",
            "axes.linewidth": 0.8,
            "grid.color": "#E2E8F0",
            "grid.linestyle": "--",
            "grid.alpha": 0.7,
        }
    )

    navy = "#1B365D"
    teal = "#0D9488"
    amber = "#D97706"
    violet = "#7C3AED"
    crimson = "#B91C1C"
    forest = "#15803D"
    slate = "#475569"

    # -------------------------------------------------------------------------
    # CHART 1: Ex-Post Descriptive Divergence Quintile Excess Returns + Rank IC
    # -------------------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(11.5, 6.2), dpi=300)
    x = np.arange(len(QUINTILE_LABELS))
    width = 0.25
    colors = [teal, navy, amber]
    horizon_labels = ["+5d Excess Ret", "+21d Excess Ret", "+63d Excess Ret"]

    for idx_h, h in enumerate(HORIZONS):
        col = f"excess_ret_{h}d"
        means = []
        for q in QUINTILE_LABELS:
            sub = eval_df[eval_df["ex_post_quintile"] == q][col].dropna()
            means.append(float(sub.mean()) * 100.0 if len(sub) else 0.0)
        bars = ax.bar(
            x + (idx_h - 1) * width,
            means,
            width=width,
            label=horizon_labels[idx_h],
            color=colors[idx_h],
            edgecolor="white",
            linewidth=0.6,
            zorder=3,
        )
        for bar, val in zip(bars, means):
            va = "bottom" if val >= 0 else "top"
            offset = 0.12 if val >= 0 else -0.15
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                val + offset,
                f"{val:+.2f}%",
                ha="center",
                va=va,
                fontsize=7.5,
                color="#1E293B",
                fontweight="bold" if h == 63 else "normal",
            )

    ax.axhline(0.0, color="#334155", linewidth=1.0, zorder=4)
    ax.set_xticks(x)
    pretty_q = [
        "Q1_BULLISH\n(Lowest D = F - T;\nT > F)",
        "Q2",
        "Q3_MID\n(Neutral)",
        "Q4",
        "Q5_BEARISH\n(Highest D = F - T;\nF > T)",
    ]
    ax.set_xticklabels(pretty_q, fontsize=9.0, fontweight="bold", color="#1E293B")
    ax.set_ylabel("Mean Post-Filing Excess Return vs. SPY (%)", fontsize=10.5, fontweight="bold", color=navy)
    ax.set_title(
        "Post-Filing Forward Excess Returns vs. SPY by Ex-Post Divergence Quintile (ex_post_quintile, D = F - T)\n"
        "26 Non-Financial Dow 30 (2022–2026) | Descriptive Full-Sample Sort Only (Non-Tradable) | Anchored After acceptance_datetime",
        fontsize=10.8,
        fontweight="bold",
        color=navy,
        pad=14,
    )
    ax.grid(axis="y", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(loc="upper left", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9)

    # Embedded IC callout box with explicit sign convention (Pooled + Quarterly Cross-Sectional Rank IC)
    ic_lines = [
        "Spearman Rank IC (D = F - T vs. SPY Excess Ret)",
        "Negative IC = Higher Bearish Div. underperforms:",
    ]
    for h in HORIZONS:
        st = ic_summary[("SPY", "divergence_score", h)]
        fm = fm_summary[("SPY", "divergence_score", h)]
        if st["ic"] is not None:
            fm_part = f" | Qtr CS: {fm['mean_ic']:+.4f} (t={fm['t_stat']:+.2f}, Q={fm['n_quarters']})" if fm["mean_ic"] is not None else ""
            ic_lines.append(
                f"  +{h:2d}d: Pooled {st['ic']:+.4f} (t={st['t_stat']:+.2f}){fm_part}"
            )
    ax.text(
        0.985,
        0.97,
        "\n".join(ic_lines),
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=7.8,
        family="monospace",
        bbox=dict(boxstyle="round,pad=0.5", facecolor="#F8FAFC", edgecolor=navy, linewidth=0.9),
        zorder=5,
    )

    ymin, ymax = ax.get_ylim()
    ax.set_ylim(ymin - 0.8, ymax + 1.85)
    fig.tight_layout()
    chart1_path = charts_dir / "bucket_excess_returns.png"
    fig.savefig(chart1_path, dpi=300, bbox_inches="tight")
    plt.close(fig)

    # -------------------------------------------------------------------------
    # CHART 2 (v2.2): 2x2 Side-by-Side SPY vs. Sector-ETF & Pooled vs. Quarterly Cross-Sectional Rank IC
    # -------------------------------------------------------------------------
    fig, axes = plt.subplots(2, 2, figsize=(15.2, 10.4), dpi=300)
    comp_specs = [
        ("divergence_score", "Divergence\n(D = F - T)"),
        ("fundamentals_score", "Fundamentals\n(F-Score)"),
        ("tone_score", "Mgmt Tone\n(T-Score)"),
        ("accrual_ratio", "Accrual Ratio\n((NI-OCF)/AvgA)"),
        ("mda_disclosure_drift", "MD&A Drift\n(1 - CosineSim)"),
    ]
    cx = np.arange(len(comp_specs))
    cw = 0.19
    series_cfg = [
        ("Pooled (vs. SPY)", navy, lambda k, h: (ic_summary[("SPY", k, h)]["ic"], ic_summary[("SPY", k, h)]["p_value"])),
        ("Pooled (vs. Sector-ETF)", teal, lambda k, h: (ic_summary[("SECTOR_ETF", k, h)]["ic"], ic_summary[("SECTOR_ETF", k, h)]["p_value"])),
        ("Qtr Cross-Sec (vs. SPY)", amber, lambda k, h: (fm_summary[("SPY", k, h)]["mean_ic"], fm_summary[("SPY", k, h)]["p_value"])),
        ("Qtr Cross-Sec (vs. Sector-ETF)", violet, lambda k, h: (fm_summary[("SECTOR_ETF", k, h)]["mean_ic"], fm_summary[("SECTOR_ETF", k, h)]["p_value"])),
    ]

    horizon_axes = [(5, axes[0, 0]), (21, axes[0, 1]), (63, axes[1, 0])]
    for h, ax_h in horizon_axes:
        q_cnt = fm_summary[("SPY", "divergence_score", h)]["n_quarters"]
        n_pool = ic_summary[("SPY", "divergence_score", h)]["n"]
        all_vals: list[float] = []
        for s_idx, (s_lbl, s_col, getter) in enumerate(series_cfg):
            vals = []
            pvals = []
            for k, _ in comp_specs:
                v, pv = getter(k, h)
                vals.append(v if v is not None else 0.0)
                pvals.append(pv)
            all_vals.extend(vals)
            bars = ax_h.bar(
                cx + (s_idx - 1.5) * cw,
                vals,
                width=cw,
                label=s_lbl,
                color=s_col,
                edgecolor="white",
                linewidth=0.5,
                zorder=3,
            )
            for bar, val, pv in zip(bars, vals, pvals):
                stars = _sig_stars(pv)
                if stars:
                    va = "bottom" if val >= 0 else "top"
                    off = 0.004 if val >= 0 else -0.005
                    ax_h.text(
                        bar.get_x() + bar.get_width() / 2.0,
                        val + off,
                        stars,
                        ha="center",
                        va=va,
                        fontsize=8.5,
                        fontweight="bold",
                        color="#111827",
                    )

        ax_h.axhline(0.0, color="#334155", linewidth=1.0, zorder=4)
        ax_h.set_xticks(cx)
        ax_h.set_xticklabels([lbl for _, lbl in comp_specs], fontsize=8.4, color="#1E293B")
        ax_h.set_ylabel("Spearman Rank IC", fontsize=9.5, fontweight="bold", color=navy)
        ax_h.set_title(
            f"+{h}d Horizon: Pooled (N={n_pool}) vs. Quarterly Cross-Sectional Rank IC (Q={q_cnt}, n>=10)\n"
            f"SPY-Adjusted vs. GICS Sector-ETF-Adjusted (* p<0.05, ** p<0.01)",
            fontsize=9.5,
            fontweight="bold",
            color=navy,
        )
        ax_h.grid(axis="y", zorder=0)
        ax_h.spines["top"].set_visible(False)
        ax_h.spines["right"].set_visible(False)
        lo = min(all_vals + [-0.05])
        hi = max(all_vals + [0.05])
        ax_h.set_ylim(lo - 0.045, hi + 0.045)
        if h == 5:
            ax_h.legend(loc="lower left", ncol=2, frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=7.8)

    # Bottom-Right Panel: Deterministic Signal Regime Mean +63d Excess Return (SPY vs. Sector-ETF)
    ax_reg = axes[1, 1]
    reg_present = [
        r for r in REGIME_ORDER if len(eval_df[eval_df["divergence_regime"] == r]["excess_ret_63d"].dropna()) > 0
    ]
    rx = np.arange(len(reg_present))
    spy_means_63: list[float] = []
    sec_means_63: list[float] = []
    counts_63: list[int] = []
    for r in reg_present:
        sub_spy = eval_df[eval_df["divergence_regime"] == r]["excess_ret_63d"].dropna()
        sub_sec = eval_df[eval_df["divergence_regime"] == r]["sector_excess_ret_63d"].dropna()
        spy_means_63.append(float(sub_spy.mean()) * 100.0 if len(sub_spy) else 0.0)
        sec_means_63.append(float(sub_sec.mean()) * 100.0 if len(sub_sec) else 0.0)
        counts_63.append(len(sub_spy))

    rw = 0.34
    b_spy = ax_reg.bar(rx - rw / 2, spy_means_63, width=rw, label="Mean +63d Excess vs. SPY", color=navy, zorder=3)
    b_sec = ax_reg.bar(rx + rw / 2, sec_means_63, width=rw, label="Mean +63d Excess vs. GICS Sector-ETF", color=teal, zorder=3)
    for bar, val in zip(list(b_spy) + list(b_sec), spy_means_63 + sec_means_63):
        va = "bottom" if val >= 0 else "top"
        off = 0.14 if val >= 0 else -0.18
        ax_reg.text(bar.get_x() + bar.get_width() / 2.0, val + off, f"{val:+.1f}%", ha="center", va=va, fontsize=7.6)

    ax_reg.axhline(0.0, color="#334155", linewidth=1.0, zorder=4)
    short_reg = [f"{r.replace('_', chr(10))}\n(n={n})" for r, n in zip(reg_present, counts_63)]
    ax_reg.set_xticks(rx)
    ax_reg.set_xticklabels(short_reg, fontsize=8.0, color="#1E293B")
    ax_reg.set_ylabel("Mean +63d Post-Filing Excess Return (%)", fontsize=9.5, fontweight="bold", color=navy)
    ax_reg.set_title(
        "Deterministic Signal Regime Mean +63d Excess Return\n"
        "SPY-Adjusted vs. GICS Sector-ETF-Adjusted (BULLISH: D<=-1, T>0 | BEARISH: D>=+1, T<0)",
        fontsize=9.5,
        fontweight="bold",
        color=navy,
    )
    ax_reg.grid(axis="y", zorder=0)
    ax_reg.spines["top"].set_visible(False)
    ax_reg.spines["right"].set_visible(False)
    ax_reg.legend(loc="upper left", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.3)
    y2_min, y2_max = ax_reg.get_ylim()
    ax_reg.set_ylim(y2_min - 1.0, y2_max + 1.4)

    fig.suptitle(
        "v2.2 Econometric Validation: SPY vs. GICS Sector-ETF | Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)\n"
        "26 Non-Financial Dow 30 Equities | Expected IC < 0 for D = F - T, Accrual Ratio, MD&A Drift; > 0 for T-Score",
        fontsize=11.0,
        fontweight="bold",
        color=navy,
        y=0.992,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.948])
    chart2_path = charts_dir / "signal_ic_and_regimes.png"
    fig.savefig(chart2_path, dpi=300, bbox_inches="tight")
    plt.close(fig)

    # -------------------------------------------------------------------------
    # CHART 3: Flagged Ticker Case-Study Timeline (F vs. T + Relative Price)
    # -------------------------------------------------------------------------
    chosen_ticker = case_study_ticker
    if not chosen_ticker:
        candidates = []
        for tkr, grp in eval_df.groupby("ticker"):
            flagged = grp[grp["divergence_regime"].isin(["BEARISH_DIVERGENCE", "BULLISH_DIVERGENCE"])]
            if flagged.empty or tkr not in prices.columns:
                continue
            bear = flagged[flagged["divergence_regime"] == "BEARISH_DIVERGENCE"]["excess_ret_63d"].dropna()
            bull = flagged[flagged["divergence_regime"] == "BULLISH_DIVERGENCE"]["excess_ret_63d"].dropna()
            score = len(flagged) * 0.5
            if len(bear) > 0:
                score += max(0.0, -float(bear.mean()) * 25.0)
            if len(bull) > 0:
                score += max(0.0, float(bull.mean()) * 25.0)
            candidates.append((score, len(flagged), tkr))
        candidates.sort(reverse=True)
        chosen_ticker = candidates[0][2] if candidates else sorted(eval_df["ticker"].unique())[0]

    t_df = eval_df[eval_df["ticker"] == chosen_ticker].sort_values("filing_date").copy()
    t_dates = pd.to_datetime(t_df["filing_date"])

    fig, (ax_top, ax_bot) = plt.subplots(
        2, 1, figsize=(12.0, 7.6), dpi=300, sharex=True, gridspec_kw={"height_ratios": [1.05, 1.15]}
    )

    ax_top.plot(t_dates, t_df["fundamentals_score"], marker="o", linewidth=2.0, color=navy, label="Fundamentals Score (F)")
    ax_top.plot(t_dates, t_df["tone_score"], marker="s", linewidth=2.0, color=teal, label="Mgmt Tone & Stability Score (T)")
    ax_top.fill_between(
        t_dates,
        t_df["tone_score"],
        t_df["fundamentals_score"],
        where=(t_df["fundamentals_score"] >= t_df["tone_score"]),
        color="#FCA5A5",
        alpha=0.35,
        interpolate=True,
        label="Bearish Gap (D = F - T > 0)",
    )
    ax_top.fill_between(
        t_dates,
        t_df["tone_score"],
        t_df["fundamentals_score"],
        where=(t_df["fundamentals_score"] < t_df["tone_score"]),
        color="#86EFAC",
        alpha=0.35,
        interpolate=True,
        label="Bullish Gap (D = F - T < 0)",
    )
    ax_top.axhline(0.0, color="#64748B", linewidth=0.9, linestyle="--")

    flagged_rows = t_df[t_df["divergence_regime"].isin(["BEARISH_DIVERGENCE", "BULLISH_DIVERGENCE"])]
    for _, fr in flagged_rows.iterrows():
        fdt = pd.to_datetime(fr["filing_date"])
        is_bear = fr["divergence_regime"] == "BEARISH_DIVERGENCE"
        col_f = crimson if is_bear else forest
        ax_top.axvline(fdt, color=col_f, linestyle=":", linewidth=1.2, alpha=0.8)
        ax_top.scatter([fdt], [fr["fundamentals_score"]], color=col_f, s=65, zorder=6)

    ax_top.set_ylabel("Point-in-Time Z-Score", fontsize=10, fontweight="bold", color=navy)
    ax_top.set_title(
        f"Case Study: {chosen_ticker} — Fundamentals (F) vs. Management Tone (T) Divergence (D = F - T) & Market Reaction",
        fontsize=11.8,
        fontweight="bold",
        color=navy,
        pad=10,
    )
    ax_top.grid(True, zorder=0)
    ax_top.spines["top"].set_visible(False)
    ax_top.spines["right"].set_visible(False)
    ax_top.legend(loc="upper left", ncol=2, frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.5)

    start_dt = t_dates.min() - pd.Timedelta(days=15)
    p_sub = prices.loc[prices.index >= start_dt, [chosen_ticker, "SPY"]].dropna()
    rebased_stk = (p_sub[chosen_ticker] / p_sub[chosen_ticker].iloc[0]) * 100.0
    rebased_spy = (p_sub["SPY"] / p_sub["SPY"].iloc[0]) * 100.0

    ax_bot.plot(p_sub.index, rebased_stk, linewidth=2.1, color=navy, label=f"{chosen_ticker} Adj Close (Rebased = 100)")
    ax_bot.plot(p_sub.index, rebased_spy, linewidth=1.6, color=slate, linestyle="--", label="SPY Adj Close (Rebased = 100)")

    ann_rows = flagged_rows.reindex(flagged_rows["divergence_score"].abs().sort_values(ascending=False).index).head(4)
    ann_rows = ann_rows.sort_values("filing_date")
    for idx_a, (_, fr) in enumerate(ann_rows.iterrows()):
        ed = pd.to_datetime(fr["entry_date"])
        if ed not in rebased_stk.index:
            continue
        yv = float(rebased_stk.loc[ed])
        is_bear = fr["divergence_regime"] == "BEARISH_DIVERGENCE"
        col_f = crimson if is_bear else forest
        ax_bot.axvline(ed, color=col_f, linestyle=":", linewidth=1.2, alpha=0.8)
        ax_bot.scatter([ed], [yv], color=col_f, s=60, zorder=6)
        ex63 = fr["excess_ret_63d"]
        ex21 = fr["excess_ret_21d"]
        ret_str = f"+63d Ex: {ex63*100:+.1f}%" if pd.notna(ex63) else (f"+21d Ex: {ex21*100:+.1f}%" if pd.notna(ex21) else "Pending")
        tag = "BEAR" if is_bear else "BULL"
        y_off = 22 if idx_a % 2 == 0 else -32
        ax_bot.annotate(
            f"{tag} (D={fr['divergence_score']:+.2f})\n{fr['filing_date']}\n{ret_str}",
            xy=(ed, yv),
            xytext=(8, y_off),
            textcoords="offset points",
            fontsize=7.6,
            fontweight="bold",
            color=col_f,
            bbox=dict(boxstyle="round,pad=0.3", facecolor="white", edgecolor=col_f, alpha=0.92),
            arrowprops=dict(arrowstyle="->", color=col_f, lw=0.9),
            zorder=7,
        )

    ax_bot.set_ylabel("Rebased Total Return Index (100)", fontsize=10, fontweight="bold", color=navy)
    ax_bot.set_xlabel("Filing / Market Date", fontsize=10, fontweight="bold", color=navy)
    ax_bot.xaxis.set_major_locator(mdates.MonthLocator(interval=4))
    ax_bot.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    ax_bot.grid(True, zorder=0)
    ax_bot.spines["top"].set_visible(False)
    ax_bot.spines["right"].set_visible(False)
    ax_bot.legend(loc="upper left", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.5)

    fig.tight_layout()
    chart3_path = charts_dir / "case_study_timeline.png"
    fig.savefig(chart3_path, dpi=300)
    plt.close(fig)

    return {
        "bucket_chart": str(chart1_path),
        "ic_regime_chart": str(chart2_path),
        "case_study_chart": str(chart3_path),
        "case_study_ticker": chosen_ticker,
    }


def evaluate_post_filing_returns(
    db_path: Path | str = DEFAULT_DB_PATH,
    charts_dir: Path = DEFAULT_CHARTS_DIR,
    refresh_prices: bool = False,
    case_study_ticker: str | None = None,
    min_quarter_obs: int = MIN_QUARTER_OBS,
) -> dict[str, Any]:
    """Evaluate strictly look-ahead-free post-filing excess returns vs. SPY & GICS Sector ETFs."""
    conn = get_db_connection(db_path)
    init_db(conn)

    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE status = 'SUCCESS' ORDER BY completed_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if not run_row:
        raise RuntimeError("No successful pipeline_runs record found. Run Phase 2 first.")
    run_id = run_row["run_id"]

    # Fetch all scored signals joined with exact acceptance_datetime
    signals = [
        dict(r)
        for r in conn.execute(
            """
            SELECT ds.*, f.acceptance_datetime
            FROM divergence_signals ds
            JOIN filings f ON f.accession_number = ds.accession_number
            WHERE ds.run_id = ?
              AND ds.divergence_score IS NOT NULL
            ORDER BY ds.filing_date ASC, ds.ticker ASC
            """,
            (run_id,),
        ).fetchall()
    ]
    if not signals:
        raise RuntimeError("No scored divergence_signals found for latest run.")

    tickers = sorted({s["ticker"] for s in signals})
    sector_map = validate_sector_etf_mapping(tickers)
    sector_etfs = sorted({etf for etf, _ in sector_map.values()})

    prices = fetch_adjusted_close_prices(
        tickers=tickers,
        extra_benchmarks=sector_etfs,
        start_date="2022-01-01",
        refresh=refresh_prices,
    )
    spy_series = prices["SPY"].dropna()
    trading_dates = [d.date() for d in spy_series.index]
    date_to_idx = {d: i for i, d in enumerate(trading_dates)}

    now_iso = _utc_now_iso()
    eval_rows: list[dict[str, Any]] = []

    for s in signals:
        tkr = s["ticker"]
        if tkr not in prices.columns:
            continue
        sec_etf, sec_name = sector_map[tkr]
        if sec_etf not in prices.columns:
            raise RuntimeError(f"Missing adjusted close prices for required GICS Sector ETF {sec_etf!r}")

        t_series = prices[tkr]
        sec_series = prices[sec_etf]

        entry_dt, acc_et, entry_rule = resolve_post_filing_entry_date(
            filing_date_str=s["filing_date"],
            acceptance_datetime_str=s.get("acceptance_datetime"),
            trading_dates=trading_dates,
        )
        if entry_dt is None or entry_dt not in date_to_idx:
            continue

        idx0 = date_to_idx[entry_dt]
        ts0 = pd.Timestamp(entry_dt)
        p_stk_0 = t_series.get(ts0, np.nan)
        p_spy_0 = spy_series.get(ts0, np.nan)
        p_sec_0 = sec_series.get(ts0, np.nan)
        if pd.isna(p_stk_0) or pd.isna(p_spy_0) or pd.isna(p_sec_0) or p_stk_0 <= 0 or p_spy_0 <= 0 or p_sec_0 <= 0:
            continue

        rec: dict[str, Any] = {
            "accession_number": s["accession_number"],
            "run_id": run_id,
            "ticker": tkr,
            "form_type": s["form_type"],
            "period_end_date": s["period_end_date"],
            "filing_date": s["filing_date"],
            "filing_quarter": filing_date_to_calendar_quarter(s["filing_date"]),
            "sector_etf": sec_etf,
            "sector_name": sec_name,
            "acceptance_datetime": s.get("acceptance_datetime"),
            "acceptance_et": acc_et,
            "entry_rule": entry_rule,
            "entry_date": entry_dt.isoformat(),
            "fundamentals_score": s["fundamentals_score"],
            "tone_score": s["tone_score"],
            "divergence_score": s["divergence_score"],
            "divergence_regime": s["divergence_regime"],
            "accrual_ratio": s.get("accrual_ratio"),
            "mda_disclosure_drift": s.get("mda_disclosure_drift"),
            "computed_at": now_iso,
        }

        for h in HORIZONS:
            idx_k = idx0 + h
            if idx_k < len(trading_dates):
                exit_dt = trading_dates[idx_k]
                ts_k = pd.Timestamp(exit_dt)
                p_stk_k = t_series.get(ts_k, np.nan)
                p_spy_k = spy_series.get(ts_k, np.nan)
                p_sec_k = sec_series.get(ts_k, np.nan)
                if (
                    pd.notna(p_stk_k)
                    and pd.notna(p_spy_k)
                    and pd.notna(p_sec_k)
                    and p_stk_k > 0
                    and p_spy_k > 0
                    and p_sec_k > 0
                ):
                    r_stk = float(p_stk_k / p_stk_0 - 1.0)
                    r_spy = float(p_spy_k / p_spy_0 - 1.0)
                    r_sec = float(p_sec_k / p_sec_0 - 1.0)
                    rec[f"stock_ret_{h}d"] = r_stk
                    rec[f"spy_ret_{h}d"] = r_spy
                    rec[f"excess_ret_{h}d"] = r_stk - r_spy
                    rec[f"sector_ret_{h}d"] = r_sec
                    rec[f"sector_excess_ret_{h}d"] = r_stk - r_sec
                    rec[f"exit_date_{h}d"] = exit_dt.isoformat()
                    continue
            rec[f"stock_ret_{h}d"] = None
            rec[f"spy_ret_{h}d"] = None
            rec[f"excess_ret_{h}d"] = None
            rec[f"sector_ret_{h}d"] = None
            rec[f"sector_excess_ret_{h}d"] = None
            rec[f"exit_date_{h}d"] = None

        eval_rows.append(rec)

    eval_df = pd.DataFrame(eval_rows)
    eval_df["ex_post_quintile"] = assign_ex_post_divergence_quintiles(eval_df["divergence_score"])
    eval_df["divergence_bucket"] = eval_df["ex_post_quintile"]
    eval_df["pit_quintile"] = assign_pit_divergence_quintiles(
        eval_df,
        score_col="divergence_score",
        timestamp_col="acceptance_datetime",
        filing_date_col="filing_date",
        burn_in=PIT_QUINTILE_BURN_IN,
    )

    # Persist return_evaluations (SPY & GICS Sector-ETF excess returns + ex_post_quintile & pit_quintile)
    conn.execute("DELETE FROM return_evaluations")
    for rec in eval_df.to_dict(orient="records"):
        conn.execute(
            """
            INSERT INTO return_evaluations (
                accession_number, run_id, ticker, form_type, period_end_date, filing_date,
                filing_quarter, sector_etf, sector_name,
                acceptance_datetime, acceptance_et, entry_rule, entry_date,
                fundamentals_score, tone_score, divergence_score, divergence_regime,
                divergence_bucket, ex_post_quintile, pit_quintile,
                stock_ret_5d, spy_ret_5d, excess_ret_5d, sector_ret_5d, sector_excess_ret_5d, exit_date_5d,
                stock_ret_21d, spy_ret_21d, excess_ret_21d, sector_ret_21d, sector_excess_ret_21d, exit_date_21d,
                stock_ret_63d, spy_ret_63d, excess_ret_63d, sector_ret_63d, sector_excess_ret_63d, exit_date_63d,
                computed_at
            ) VALUES (
                :accession_number, :run_id, :ticker, :form_type, :period_end_date, :filing_date,
                :filing_quarter, :sector_etf, :sector_name,
                :acceptance_datetime, :acceptance_et, :entry_rule, :entry_date,
                :fundamentals_score, :tone_score, :divergence_score, :divergence_regime,
                :divergence_bucket, :ex_post_quintile, :pit_quintile,
                :stock_ret_5d, :spy_ret_5d, :excess_ret_5d, :sector_ret_5d, :sector_excess_ret_5d, :exit_date_5d,
                :stock_ret_21d, :spy_ret_21d, :excess_ret_21d, :sector_ret_21d, :sector_excess_ret_21d, :exit_date_21d,
                :stock_ret_63d, :spy_ret_63d, :excess_ret_63d, :sector_ret_63d, :sector_excess_ret_63d, :exit_date_63d,
                :computed_at
            )
            """,
            {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in rec.items()},
        )

    # Compute & persist validation_summary across BOTH SPY and GICS Sector-ETF benchmarks,
    # Pooled & Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat),
    # and BOTH Ex-Post Descriptive and Strictly Point-in-Time (PIT) Quintiles.
    conn.execute("DELETE FROM validation_summary")
    summary_rows: list[dict[str, Any]] = []
    ic_summary: dict[tuple[str, str, int], dict[str, Any]] = {}
    qtr_ic_summary: dict[tuple[str, str, int], dict[str, Any]] = {}
    ls_summary: dict[tuple[str, int], dict[str, Any]] = {}
    pit_ls_summary: dict[tuple[str, int], dict[str, Any]] = {}

    benchmark_configs = [
        (
            "SPY",
            "excess_ret",
            "RANK_IC",
            "QTR_CROSS_SEC_IC_SPY",
            "QUINTILE_BUCKET",
            "LONG_SHORT_SPREAD",
            "PIT_QUINTILE_BUCKET",
            "PIT_LONG_SHORT_SPREAD",
            "REGIME_BUCKET",
        ),
        (
            "SECTOR_ETF",
            "sector_excess_ret",
            "RANK_IC_SECTOR",
            "QTR_CROSS_SEC_IC_SECTOR",
            "QUINTILE_BUCKET_SECTOR",
            "LONG_SHORT_SPREAD_SECTOR",
            "PIT_QUINTILE_BUCKET_SECTOR",
            "PIT_LONG_SHORT_SPREAD_SECTOR",
            "REGIME_BUCKET_SECTOR",
        ),
    ]

    for bm_key, ret_prefix, grp_ic, grp_qic, grp_q, grp_ls, grp_pit_q, grp_pit_ls, grp_reg in benchmark_configs:
        # 1) Pooled Spearman Rank IC + Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)
        for col_key, label, exp_sign in FACTOR_SPECS:
            for h in HORIZONS:
                ret_col = f"{ret_prefix}_{h}d"
                st = compute_spearman_stats(eval_df[col_key].tolist(), eval_df[ret_col].tolist())
                ic_summary[(bm_key, col_key, h)] = st
                summary_rows.append(
                    {
                        "run_id": run_id,
                        "metric_group": grp_ic,
                        "benchmark": bm_key,
                        "method": "POOLED",
                        "label": label,
                        "horizon_days": h,
                        "n_obs": st["n"],
                        "n_quarters": None,
                        "spearman_ic": st["ic"],
                        "t_stat": st["t_stat"],
                        "p_value": st["p_value"],
                        "mean_excess_ret": None,
                        "median_excess_ret": None,
                        "hit_rate_pos": None,
                        "expected_sign_hit_rate": None,
                        "notes": col_key,
                        "computed_at": now_iso,
                    }
                )

                qic = compute_quarterly_cross_sectional_ic(
                    eval_df,
                    signal_col=col_key,
                    ret_col=ret_col,
                    expected_sign=exp_sign,
                    min_quarter_obs=min_quarter_obs,
                )
                qtr_ic_summary[(bm_key, col_key, h)] = qic
                summary_rows.append(
                    {
                        "run_id": run_id,
                        "metric_group": grp_qic,
                        "benchmark": bm_key,
                        "method": "QUARTERLY_CROSS_SECTIONAL_TS",
                        "label": label,
                        "horizon_days": h,
                        "n_obs": qic["n_obs"],
                        "n_quarters": qic["n_quarters"],
                        "spearman_ic": qic["mean_ic"],
                        "t_stat": qic["t_stat"],
                        "p_value": qic["p_value"],
                        "mean_excess_ret": None,
                        "median_excess_ret": None,
                        "hit_rate_pos": None,
                        "expected_sign_hit_rate": qic["hit_rate"],
                        "notes": col_key,
                        "computed_at": now_iso,
                    }
                )

        # 2a) Ex-Post Descriptive Quintile Buckets (ex_post_quintile: full-sample pd.qcut, non-tradable)
        for q_label in QUINTILE_LABELS:
            sub_q = eval_df[eval_df["ex_post_quintile"] == q_label]
            for h in HORIZONS:
                vals = sub_q[f"{ret_prefix}_{h}d"].dropna()
                n_q = len(vals)
                summary_rows.append(
                    {
                        "run_id": run_id,
                        "metric_group": grp_q,
                        "benchmark": bm_key,
                        "method": "EX_POST_DESCRIPTIVE",
                        "label": q_label,
                        "horizon_days": h,
                        "n_obs": n_q,
                        "n_quarters": None,
                        "spearman_ic": None,
                        "t_stat": None,
                        "p_value": None,
                        "mean_excess_ret": float(vals.mean()) if n_q else None,
                        "median_excess_ret": float(vals.median()) if n_q else None,
                        "hit_rate_pos": float((vals > 0).mean()) if n_q else None,
                        "expected_sign_hit_rate": None,
                        "notes": "Ex-post full-sample descriptive sort only (non-tradable)",
                        "computed_at": now_iso,
                    }
                )

        # 2b) Ex-Post Descriptive Q1_BULLISH minus Q5_BEARISH Spread (Welch two-sample t-test)
        q1_df = eval_df[eval_df["ex_post_quintile"] == "Q1_BULLISH"]
        q5_df = eval_df[eval_df["ex_post_quintile"] == "Q5_BEARISH"]
        for h in HORIZONS:
            v1 = q1_df[f"{ret_prefix}_{h}d"].dropna()
            v5 = q5_df[f"{ret_prefix}_{h}d"].dropna()
            if len(v1) >= 2 and len(v5) >= 2:
                t_res = stats.ttest_ind(v1, v5, equal_var=False)
                spread_mean = float(v1.mean() - v5.mean())
                spread_med = float(v1.median() - v5.median())
                t_val, p_val = float(t_res.statistic), float(t_res.pvalue)
            else:
                spread_mean = spread_med = t_val = p_val = None
            ls_summary[(bm_key, h)] = {
                "mean": spread_mean,
                "median": spread_med,
                "t_stat": t_val,
                "p_value": p_val,
                "n": len(v1) + len(v5),
                "n_q1": len(v1),
                "n_q5": len(v5),
            }
            summary_rows.append(
                {
                    "run_id": run_id,
                    "metric_group": grp_ls,
                    "benchmark": bm_key,
                    "method": "EX_POST_DESCRIPTIVE",
                    "label": "Q1_BULLISH minus Q5_BEARISH",
                    "horizon_days": h,
                    "n_obs": len(v1) + len(v5),
                    "n_quarters": None,
                    "spearman_ic": None,
                    "t_stat": t_val,
                    "p_value": p_val,
                    "mean_excess_ret": spread_mean,
                    "median_excess_ret": spread_med,
                    "hit_rate_pos": None,
                    "expected_sign_hit_rate": None,
                    "notes": "Welch two-sample t-test (ex-post full-sample descriptive sort only)",
                    "computed_at": now_iso,
                }
            )

        # 3a) Strictly Point-in-Time Quintile Buckets (pit_quintile: strictly earlier acceptance_datetime, 25-filing burn-in)
        for q_label in QUINTILE_LABELS:
            sub_q = eval_df[eval_df["pit_quintile"] == q_label]
            for h in HORIZONS:
                vals = sub_q[f"{ret_prefix}_{h}d"].dropna()
                n_q = len(vals)
                summary_rows.append(
                    {
                        "run_id": run_id,
                        "metric_group": grp_pit_q,
                        "benchmark": bm_key,
                        "method": "PIT_EXPANDING",
                        "label": q_label,
                        "horizon_days": h,
                        "n_obs": n_q,
                        "n_quarters": None,
                        "spearman_ic": None,
                        "t_stat": None,
                        "p_value": None,
                        "mean_excess_ret": float(vals.mean()) if n_q else None,
                        "median_excess_ret": float(vals.median()) if n_q else None,
                        "hit_rate_pos": float((vals > 0).mean()) if n_q else None,
                        "expected_sign_hit_rate": None,
                        "notes": f"Strictly PIT expanding quantiles (< acceptance_datetime; {PIT_QUINTILE_BURN_IN}-filing burn-in excluded)",
                        "computed_at": now_iso,
                    }
                )

        # 3b) Strictly Point-in-Time Q1_BULLISH minus Q5_BEARISH Spread (Welch two-sample t-test)
        pq1_df = eval_df[eval_df["pit_quintile"] == "Q1_BULLISH"]
        pq5_df = eval_df[eval_df["pit_quintile"] == "Q5_BEARISH"]
        for h in HORIZONS:
            v1 = pq1_df[f"{ret_prefix}_{h}d"].dropna()
            v5 = pq5_df[f"{ret_prefix}_{h}d"].dropna()
            if len(v1) >= 2 and len(v5) >= 2:
                t_res = stats.ttest_ind(v1, v5, equal_var=False)
                spread_mean = float(v1.mean() - v5.mean())
                spread_med = float(v1.median() - v5.median())
                t_val, p_val = float(t_res.statistic), float(t_res.pvalue)
            else:
                spread_mean = spread_med = t_val = p_val = None
            pit_ls_summary[(bm_key, h)] = {
                "mean": spread_mean,
                "median": spread_med,
                "t_stat": t_val,
                "p_value": p_val,
                "n": len(v1) + len(v5),
                "n_q1": len(v1),
                "n_q5": len(v5),
            }
            summary_rows.append(
                {
                    "run_id": run_id,
                    "metric_group": grp_pit_ls,
                    "benchmark": bm_key,
                    "method": "PIT_EXPANDING",
                    "label": "Q1_BULLISH minus Q5_BEARISH",
                    "horizon_days": h,
                    "n_obs": len(v1) + len(v5),
                    "n_quarters": None,
                    "spearman_ic": None,
                    "t_stat": t_val,
                    "p_value": p_val,
                    "mean_excess_ret": spread_mean,
                    "median_excess_ret": spread_med,
                    "hit_rate_pos": None,
                    "expected_sign_hit_rate": None,
                    "notes": f"Welch two-sample t-test (strictly PIT; {PIT_QUINTILE_BURN_IN}-filing burn-in excluded)",
                    "computed_at": now_iso,
                }
            )

        # 4) Deterministic Regime Buckets
        for reg in REGIME_ORDER:
            sub_r = eval_df[eval_df["divergence_regime"] == reg]
            for h in HORIZONS:
                vals = sub_r[f"{ret_prefix}_{h}d"].dropna()
                n_r = len(vals)
                summary_rows.append(
                    {
                        "run_id": run_id,
                        "metric_group": grp_reg,
                        "benchmark": bm_key,
                        "method": "POOLED",
                        "label": reg,
                        "horizon_days": h,
                        "n_obs": n_r,
                        "n_quarters": None,
                        "spearman_ic": None,
                        "t_stat": None,
                        "p_value": None,
                        "mean_excess_ret": float(vals.mean()) if n_r else None,
                        "median_excess_ret": float(vals.median()) if n_r else None,
                        "hit_rate_pos": float((vals > 0).mean()) if n_r else None,
                        "expected_sign_hit_rate": None,
                        "notes": None,
                        "computed_at": now_iso,
                    }
                )

    for sr in summary_rows:
        conn.execute(
            """
            INSERT INTO validation_summary (
                run_id, metric_group, benchmark, method, label, horizon_days, n_obs, n_quarters,
                spearman_ic, t_stat, p_value, mean_excess_ret, median_excess_ret,
                hit_rate_pos, expected_sign_hit_rate, notes, computed_at
            ) VALUES (
                :run_id, :metric_group, :benchmark, :method, :label, :horizon_days, :n_obs, :n_quarters,
                :spearman_ic, :t_stat, :p_value, :mean_excess_ret, :median_excess_ret,
                :hit_rate_pos, :expected_sign_hit_rate, :notes, :computed_at
            )
            """,
            sr,
        )
    conn.commit()
    conn.close()

    chart_info = _generate_charts(
        eval_df=eval_df,
        ic_summary=ic_summary,
        fm_summary=qtr_ic_summary,
        prices=prices,
        charts_dir=charts_dir,
        case_study_ticker=case_study_ticker,
    )

    pit_non_null = int(eval_df["pit_quintile"].notna().sum())
    pit_burn_in_null = int(eval_df["pit_quintile"].isna().sum())

    # Print crisp side-by-side empirical summary to stdout
    print("\n" + "=" * 136)
    print(
        "v2.2 POST-FILING MARKET REACTION EVALUATION — SPY vs. GICS SECTOR-ETF | "
        "POOLED vs. QUARTERLY CROSS-SECTIONAL RANK IC (TIME-SERIES MEAN & t-STAT)"
    )
    print("=" * 136)
    entry_counts = eval_df["entry_rule"].value_counts().to_dict()
    etf_counts = eval_df.groupby("sector_etf")["ticker"].nunique().to_dict()
    print(
        f"Evaluated scored filings: {len(eval_df)} | PIT quintiles populated: {pit_non_null} "
        f"(burn-in null: {pit_burn_in_null}) | Entry alignment: {entry_counts}"
    )
    print(f"GICS Sector ETFs mapped ({len(sector_etfs)} ETFs / {len(tickers)} tickers): {etf_counts}")
    print(
        "Note: Quarterly Cross-Sectional Rank IC uses Fama-MacBeth-style time-series inference on quarterly "
        "cross-sectional Spearman Rank ICs to address earnings-season clustering—not a multivariate "
        "Fama-MacBeth (1973) cross-sectional OLS regression."
    )

    print(
        "\nSide-by-Side Factor Rank IC — Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat; n >= 10 filings/qtr):"
    )
    hdr = (
        f"  {'Factor':<32s} | {'Hor':>4s} | {'Exp':>3s} | "
        f"{'Pool SPY (t, p)':<23s} | {'Pool SecETF (t, p)':<23s} | "
        f"{'Qtr CS SPY (t, p, Hit, Q)':<31s} | {'Qtr CS SecETF (t, p, Hit, Q)'}"
    )
    print(hdr)
    print("  " + "-" * 134)
    for col_key, label, exp_sign in FACTOR_SPECS:
        short_lbl = label[:32]
        sign_s = "(-)" if exp_sign < 0 else "(+)"
        for h in HORIZONS:
            ps = ic_summary[("SPY", col_key, h)]
            pe = ic_summary[("SECTOR_ETF", col_key, h)]
            fs = qtr_ic_summary[("SPY", col_key, h)]
            fe = qtr_ic_summary[("SECTOR_ETF", col_key, h)]
            ps_s = f"{ps['ic']:+.4f} ({ps['t_stat']:+.2f}, {ps['p_value']:.3f})" if ps["ic"] is not None else "N/A"
            pe_s = f"{pe['ic']:+.4f} ({pe['t_stat']:+.2f}, {pe['p_value']:.3f})" if pe["ic"] is not None else "N/A"
            fs_s = (
                f"{fs['mean_ic']:+.4f} ({fs['t_stat']:+.2f}, {fs['p_value']:.3f}, {fs['hit_rate']*100:4.0f}%, Q={fs['n_quarters']})"
                if fs["mean_ic"] is not None and fs["t_stat"] is not None
                else "N/A"
            )
            fe_s = (
                f"{fe['mean_ic']:+.4f} ({fe['t_stat']:+.2f}, {fe['p_value']:.3f}, {fe['hit_rate']*100:4.0f}%, Q={fe['n_quarters']})"
                if fe["mean_ic"] is not None and fe["t_stat"] is not None
                else "N/A"
            )
            print(f"  {short_lbl:<32s} | +{h:2d}d | {sign_s:>3s} | {ps_s:<23s} | {pe_s:<23s} | {fs_s:<31s} | {fe_s}")

    print("\nEx-Post Descriptive Quintiles (ex_post_quintile — full-sample pd.qcut, non-tradable descriptive sort only):")
    for q_label in QUINTILE_LABELS:
        sub = eval_df[eval_df["ex_post_quintile"] == q_label]
        parts = []
        for h in HORIZONS:
            vs = sub[f"excess_ret_{h}d"].dropna()
            ve = sub[f"sector_excess_ret_{h}d"].dropna()
            if len(vs) and len(ve):
                parts.append(f"+{h:2d}d: SPY={vs.mean()*100:+.2f}% / Sec={ve.mean()*100:+.2f}% (n={len(vs)})")
        print(f"  {q_label:<12s} | " + " | ".join(parts))

    print("\nEx-Post Descriptive Long-Short Spread (Q1_BULLISH - Q5_BEARISH):")
    for h in HORIZONS:
        ls_spy = ls_summary[("SPY", h)]
        ls_sec = ls_summary[("SECTOR_ETF", h)]
        if ls_spy["mean"] is not None and ls_sec["mean"] is not None:
            print(
                f"  +{h:2d}d | SPY: mean={ls_spy['mean']*100:+.2f}% (t={ls_spy['t_stat']:+.2f}, p={ls_spy['p_value']:.3f}, n={ls_spy['n']}) "
                f"| Sector-ETF: mean={ls_sec['mean']*100:+.2f}% (t={ls_sec['t_stat']:+.2f}, p={ls_sec['p_value']:.3f}, n={ls_sec['n']})"
            )

    print(
        f"\nStrictly Point-in-Time Quintiles (pit_quintile — strictly earlier acceptance_datetime only, "
        f"{PIT_QUINTILE_BURN_IN}-filing burn-in excluded):"
    )
    for q_label in QUINTILE_LABELS:
        sub = eval_df[eval_df["pit_quintile"] == q_label]
        parts = []
        for h in HORIZONS:
            vs = sub[f"excess_ret_{h}d"].dropna()
            ve = sub[f"sector_excess_ret_{h}d"].dropna()
            if len(vs) and len(ve):
                parts.append(f"+{h:2d}d: SPY={vs.mean()*100:+.2f}% / Sec={ve.mean()*100:+.2f}% (n={len(vs)})")
        print(f"  {q_label:<12s} | " + " | ".join(parts))

    print("\nStrictly PIT Long-Short Spread (Q1_BULLISH - Q5_BEARISH; 25-filing burn-in excluded):")
    for h in HORIZONS:
        pls_spy = pit_ls_summary[("SPY", h)]
        pls_sec = pit_ls_summary[("SECTOR_ETF", h)]
        if pls_spy["mean"] is not None and pls_sec["mean"] is not None:
            print(
                f"  +{h:2d}d | SPY: mean={pls_spy['mean']*100:+.2f}% (t={pls_spy['t_stat']:+.2f}, p={pls_spy['p_value']:.3f}, n={pls_spy['n']}) "
                f"| Sector-ETF: mean={pls_sec['mean']*100:+.2f}% (t={pls_sec['t_stat']:+.2f}, p={pls_sec['p_value']:.3f}, n={pls_sec['n']})"
            )

    print(f"\nCharts saved to {charts_dir} (case study ticker: {chart_info['case_study_ticker']})")
    print("=" * 136)

    return {
        "n_evaluated": len(eval_df),
        "pit_non_null": pit_non_null,
        "pit_burn_in_null": pit_burn_in_null,
        "entry_rules": entry_counts,
        "sector_etfs": sector_etfs,
        "ic_summary": ic_summary,
        "qtr_ic_summary": qtr_ic_summary,
        "fm_summary": qtr_ic_summary,
        "long_short_spread": ls_summary,
        "pit_long_short_spread": pit_ls_summary,
        "charts": chart_info,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Phase 4 (v2.2): Evaluate post-filing excess returns vs SPY & GICS Sector ETFs with "
            "Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat) and PIT vs. ex-post quintiles."
        )
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to SQLite DB")
    parser.add_argument("--charts-dir", type=Path, default=DEFAULT_CHARTS_DIR, help="Output charts directory")
    parser.add_argument("--refresh-prices", action="store_true", help="Force re-download of yfinance prices")
    parser.add_argument("--case-study-ticker", type=str, default=None, help="Optional ticker override for timeline chart")
    parser.add_argument(
        "--min-quarter-obs",
        type=int,
        default=MIN_QUARTER_OBS,
        help="Min filings per calendar quarter for Quarterly Cross-Sectional Rank IC",
    )
    args = parser.parse_args()
    evaluate_post_filing_returns(
        db_path=args.db,
        charts_dir=args.charts_dir,
        refresh_prices=args.refresh_prices,
        case_study_ticker=args.case_study_ticker,
        min_quarter_obs=args.min_quarter_obs,
    )


if __name__ == "__main__":
    main()
