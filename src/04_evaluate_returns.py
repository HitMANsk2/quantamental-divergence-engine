#!/usr/bin/env python3
"""Phase 4 (v2): Strictly Look-Ahead-Free Post-Filing Excess Return Evaluation & Visuals.

Using yfinance adjusted closes vs. SPY, measures forward excess returns (+5d, +21d, +63d
trading days) anchored strictly AFTER each filing's SEC acceptance_datetime (15:30 ET
execution cutoff: filings at/after 15:30 ET or on non-trading days anchor at the NEXT
trading day's close -> zero intraday/same-day lookahead leakage).

Computes Spearman Rank IC, t-statistics, p-values, and quintile/regime bucket mean & median
excess returns, persists results to SQLite (return_evaluations & validation_summary), and
generates publication-grade matplotlib charts in outputs/charts/.
"""

from __future__ import annotations

import argparse
import bisect
import math
import sqlite3
import sys
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any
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
    get_db_connection,
    init_db,
)

ET_TZ = ZoneInfo("America/New_York")
PRE_CLOSE_CUTOFF_ET = dt_time(15, 30)  # 30-min execution buffer before 16:00 ET close
HORIZONS = (5, 21, 63)
PRICES_CACHE_PATH = PROJECT_ROOT / "data" / "prices_adj_close.csv"

QUINTILE_LABELS = ["Q1_BULLISH", "Q2", "Q3_MID", "Q4", "Q5_BEARISH"]
REGIME_ORDER = [
    "BULLISH_DIVERGENCE",
    "ALIGNED_STRONG",
    "NEUTRAL",
    "ALIGNED_WEAK",
    "BEARISH_DIVERGENCE",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def fetch_adjusted_close_prices(
    tickers: list[str],
    start_date: str = "2022-01-01",
    cache_path: Path = PRICES_CACHE_PATH,
    refresh: bool = False,
) -> pd.DataFrame:
    """Download/load split- and dividend-adjusted daily closes for tickers + SPY via yfinance."""
    needed = sorted(set(tickers) | {"SPY"})

    if cache_path.is_file() and not refresh:
        cached = pd.read_csv(cache_path, index_col=0, parse_dates=True)
        if set(needed).issubset(set(cached.columns)) and len(cached) > 200:
            print(f"[Phase 4] Loaded cached adjusted closes from {cache_path} ({cached.shape[0]} days, {cached.shape[1]} tickers)")
            return cached[needed].sort_index()

    tz_dir = DEFAULT_CACHE_DIR / "yf_tz_cache"
    tz_dir.mkdir(parents=True, exist_ok=True)
    yf.set_tz_cache_location(str(tz_dir))

    print(f"[Phase 4] Downloading yfinance Adjusted Closes for {len(needed)} symbols (incl. SPY) sequentially...")
    series_map: dict[str, pd.Series] = {}
    for sym in needed:
        df = yf.download(
            sym,
            start=start_date,
            auto_adjust=False,
            progress=False,
            threads=False,
        )
        if df.empty:
            print(f"  [WARN] No price data returned for {sym}")
            continue
        if isinstance(df.columns, pd.MultiIndex):
            adj = df["Adj Close"][sym] if ("Adj Close", sym) in df.columns else df["Adj Close"].iloc[:, 0]
        else:
            adj = df["Adj Close"] if "Adj Close" in df.columns else df["Close"]
        adj = adj.dropna()
        adj.index = pd.to_datetime(adj.index).tz_localize(None)
        series_map[sym] = adj

    prices = pd.DataFrame(series_map).sort_index()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    prices.to_csv(cache_path)
    print(f"[Phase 4] Saved adjusted close matrix to {cache_path}: {prices.shape[0]} trading days x {prices.shape[1]} symbols")
    return prices


def compute_spearman_stats(x_vals: list[float], y_vals: list[float]) -> dict[str, Any]:
    """Compute Spearman Rank IC, t-statistic, and two-sided p-value."""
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


def assign_divergence_quintiles(scores: pd.Series) -> pd.Series:
    """Deterministically assign 5 ascending equal-frequency quintiles on D = F - T.

    Mapping:
      - Q1_BULLISH: lowest / most negative D = F - T (Tone > Fundamentals; Bullish Divergence)
      - Q3_MID:     middle / neutral D
      - Q5_BEARISH: highest / most positive D = F - T (Fundamentals > Tone; Bearish Divergence)
    """
    valid = scores.dropna()
    out = pd.Series(index=scores.index, dtype="object")
    if len(valid) < 5:
        return out
    ranks = valid.rank(method="first")
    bins = pd.qcut(ranks, q=5, labels=QUINTILE_LABELS)
    out.loc[valid.index] = bins.astype(str)
    return out


def _generate_charts(
    eval_df: pd.DataFrame,
    ic_summary: dict[tuple[str, int], dict[str, Any]],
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
    crimson = "#B91C1C"
    forest = "#15803D"
    slate = "#475569"

    # -------------------------------------------------------------------------
    # CHART 1: Divergence Quintile Bucket Forward Excess Returns + Spearman IC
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
            sub = eval_df[eval_df["divergence_bucket"] == q][col].dropna()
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
        "Post-Filing Forward Excess Returns vs. SPY by Quantamental Divergence Quintile (D = F - T)\n"
        "26 Non-Financial Dow 30 Tickers (2022–2026) | Strictly Anchored After SEC acceptance_datetime",
        fontsize=11.8,
        fontweight="bold",
        color=navy,
        pad=14,
    )
    ax.grid(axis="y", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(loc="upper left", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9)

    # Embedded IC callout box with explicit sign convention
    ic_lines = [
        "Spearman Rank IC (D = F - T vs. Excess Ret)",
        "Negative IC = Higher Bearish Div. underperforms:",
    ]
    for h in HORIZONS:
        st = ic_summary[("divergence_score", h)]
        if st["ic"] is not None:
            ic_lines.append(
                f"  +{h:2d}d:  IC = {st['ic']:+.4f}   (t = {st['t_stat']:+.2f}, p = {st['p_value']:.3f}, N = {st['n']})"
            )
    ax.text(
        0.985,
        0.97,
        "\n".join(ic_lines),
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=8.2,
        family="monospace",
        bbox=dict(boxstyle="round,pad=0.5", facecolor="#F8FAFC", edgecolor=navy, linewidth=0.9),
        zorder=5,
    )

    ymin, ymax = ax.get_ylim()
    ax.set_ylim(ymin - 0.8, ymax + 1.65)
    fig.tight_layout()
    chart1_path = charts_dir / "bucket_excess_returns.png"
    fig.savefig(chart1_path, dpi=300)
    plt.close(fig)

    # -------------------------------------------------------------------------
    # CHART 2: Component Spearman Rank IC & Signal Regime Excess Returns
    # -------------------------------------------------------------------------
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.8), dpi=300)

    # Left panel: Component Spearman IC across horizons
    comp_specs = [
        ("divergence_score", "Divergence\n(D = F - T)"),
        ("fundamentals_score", "Fundamentals\n(F-Score)"),
        ("tone_score", "Mgmt Tone\n(T-Score)"),
        ("accrual_ratio", "Accrual Ratio\n((NI-OCF)/AvgA)"),
        ("mda_disclosure_drift", "MD&A Drift\n(1 - CosineSim)"),
    ]
    cx = np.arange(len(comp_specs))
    cw = 0.25
    for idx_h, h in enumerate(HORIZONS):
        ics = [ic_summary[(k, h)]["ic"] or 0.0 for k, _ in comp_specs]
        ax1.bar(
            cx + (idx_h - 1) * cw,
            ics,
            width=cw,
            label=f"+{h}d",
            color=colors[idx_h],
            edgecolor="white",
            zorder=3,
        )
    ax1.axhline(0.0, color="#334155", linewidth=1.0, zorder=4)
    ax1.set_xticks(cx)
    ax1.set_xticklabels([lbl for _, lbl in comp_specs], fontsize=8.5, color="#1E293B")
    ax1.set_ylabel("Spearman Rank IC vs. Forward Excess Return", fontsize=9.5, fontweight="bold", color=navy)
    ax1.set_title(
        "Factor & Component Rank IC by Horizon\n(Expected IC < 0 for D = F - T, Accruals, MD&A Drift; > 0 for T)",
        fontsize=10.2,
        fontweight="bold",
        color=navy,
    )
    ax1.grid(axis="y", zorder=0)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="best", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.5)

    # Right panel: Signal Regime Mean & Median +63d Excess Return
    reg_present = [r for r in REGIME_ORDER if len(eval_df[eval_df["divergence_regime"] == r]["excess_ret_63d"].dropna()) > 0]
    rx = np.arange(len(reg_present))
    means_63 = []
    meds_63 = []
    counts_63 = []
    for r in reg_present:
        sub = eval_df[eval_df["divergence_regime"] == r]["excess_ret_63d"].dropna()
        means_63.append(float(sub.mean()) * 100.0)
        meds_63.append(float(sub.median()) * 100.0)
        counts_63.append(len(sub))

    rw = 0.34
    b_m = ax2.bar(rx - rw / 2, means_63, width=rw, label="Mean +63d Excess Ret", color=navy, zorder=3)
    b_med = ax2.bar(rx + rw / 2, meds_63, width=rw, label="Median +63d Excess Ret", color=teal, zorder=3)
    for bar, val in zip(list(b_m) + list(b_med), means_63 + meds_63):
        va = "bottom" if val >= 0 else "top"
        off = 0.15 if val >= 0 else -0.2
        ax2.text(bar.get_x() + bar.get_width() / 2.0, val + off, f"{val:+.1f}%", ha="center", va=va, fontsize=7.5)

    ax2.axhline(0.0, color="#334155", linewidth=1.0, zorder=4)
    short_reg = [
        f"{r.replace('_', chr(10))}\n(n={n})" for r, n in zip(reg_present, counts_63)
    ]
    ax2.set_xticks(rx)
    ax2.set_xticklabels(short_reg, fontsize=8.0, color="#1E293B")
    ax2.set_ylabel("+63d Post-Filing Excess Return vs. SPY (%)", fontsize=9.5, fontweight="bold", color=navy)
    ax2.set_title("Deterministic Signal Regime Performance (+63d)\n(BULLISH: D <= -1 & T > 0 | BEARISH: D >= +1 & T < 0)", fontsize=10.2, fontweight="bold", color=navy)
    ax2.grid(axis="y", zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="best", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.5)
    y2_min, y2_max = ax2.get_ylim()
    ax2.set_ylim(y2_min - 1.0, y2_max + 1.2)

    fig.suptitle(
        "Empirical Factor Attribution & Regime Performance — Non-Financial Dow 26 Universe",
        fontsize=12.5,
        fontweight="bold",
        color=navy,
        y=1.01,
    )
    fig.tight_layout()
    chart2_path = charts_dir / "signal_ic_and_regimes.png"
    fig.savefig(chart2_path, dpi=300, bbox_inches="tight")
    plt.close(fig)

    # -------------------------------------------------------------------------
    # CHART 3: Flagged Ticker Case-Study Timeline (F vs. T + Relative Price)
    # -------------------------------------------------------------------------
    chosen_ticker = case_study_ticker
    if not chosen_ticker:
        # Select ticker with cleanest flagged divergence signals + observable post-filing market move
        candidates = []
        for tkr, grp in eval_df.groupby("ticker"):
            flagged = grp[grp["divergence_regime"].isin(["BEARISH_DIVERGENCE", "BULLISH_DIVERGENCE"])]
            if flagged.empty or tkr not in prices.columns:
                continue
            # Prefer tickers with bearish/bullish signals that had clear directional follow-through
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

    # Top panel: Fundamentals Score vs Tone Score & Divergence Shading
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

    # Bottom panel: Rebased Stock Adj Close vs SPY + Flagged Post-Filing Excess Return Callouts
    start_dt = t_dates.min() - pd.Timedelta(days=15)
    p_sub = prices.loc[prices.index >= start_dt, [chosen_ticker, "SPY"]].dropna()
    rebased_stk = (p_sub[chosen_ticker] / p_sub[chosen_ticker].iloc[0]) * 100.0
    rebased_spy = (p_sub["SPY"] / p_sub["SPY"].iloc[0]) * 100.0

    ax_bot.plot(p_sub.index, rebased_stk, linewidth=2.1, color=navy, label=f"{chosen_ticker} Adj Close (Rebased = 100)")
    ax_bot.plot(p_sub.index, rebased_spy, linewidth=1.6, color=slate, linestyle="--", label="SPY Adj Close (Rebased = 100)")

    # Annotate up to 4 most extreme flagged filings to keep chart ultra-clean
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
) -> dict[str, Any]:
    """Evaluate strictly look-ahead-free post-filing excess returns vs. SPY and generate charts."""
    conn = get_db_connection(db_path)
    init_db(conn)

    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE status = 'SUCCESS' ORDER BY completed_at DESC LIMIT 1"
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
    prices = fetch_adjusted_close_prices(tickers=tickers, start_date="2022-01-01", refresh=refresh_prices)
    spy_series = prices["SPY"].dropna()
    trading_dates = [d.date() for d in spy_series.index]
    date_to_idx = {d: i for i, d in enumerate(trading_dates)}

    now_iso = _utc_now_iso()
    eval_rows: list[dict[str, Any]] = []

    for s in signals:
        tkr = s["ticker"]
        if tkr not in prices.columns:
            continue
        t_series = prices[tkr]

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
        if pd.isna(p_stk_0) or pd.isna(p_spy_0) or p_stk_0 <= 0 or p_spy_0 <= 0:
            continue

        rec: dict[str, Any] = {
            "accession_number": s["accession_number"],
            "run_id": run_id,
            "ticker": tkr,
            "form_type": s["form_type"],
            "period_end_date": s["period_end_date"],
            "filing_date": s["filing_date"],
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
                if pd.notna(p_stk_k) and pd.notna(p_spy_k) and p_stk_k > 0 and p_spy_k > 0:
                    r_stk = float(p_stk_k / p_stk_0 - 1.0)
                    r_spy = float(p_spy_k / p_spy_0 - 1.0)
                    rec[f"stock_ret_{h}d"] = r_stk
                    rec[f"spy_ret_{h}d"] = r_spy
                    rec[f"excess_ret_{h}d"] = r_stk - r_spy
                    rec[f"exit_date_{h}d"] = exit_dt.isoformat()
                    continue
            rec[f"stock_ret_{h}d"] = None
            rec[f"spy_ret_{h}d"] = None
            rec[f"excess_ret_{h}d"] = None
            rec[f"exit_date_{h}d"] = None

        eval_rows.append(rec)

    eval_df = pd.DataFrame(eval_rows)
    eval_df["divergence_bucket"] = assign_divergence_quintiles(eval_df["divergence_score"])

    # Persist return_evaluations
    conn.execute("DELETE FROM return_evaluations")
    for rec in eval_df.to_dict(orient="records"):
        conn.execute(
            """
            INSERT INTO return_evaluations (
                accession_number, run_id, ticker, form_type, period_end_date, filing_date,
                acceptance_datetime, acceptance_et, entry_rule, entry_date,
                fundamentals_score, tone_score, divergence_score, divergence_regime, divergence_bucket,
                stock_ret_5d, spy_ret_5d, excess_ret_5d, exit_date_5d,
                stock_ret_21d, spy_ret_21d, excess_ret_21d, exit_date_21d,
                stock_ret_63d, spy_ret_63d, excess_ret_63d, exit_date_63d,
                computed_at
            ) VALUES (
                :accession_number, :run_id, :ticker, :form_type, :period_end_date, :filing_date,
                :acceptance_datetime, :acceptance_et, :entry_rule, :entry_date,
                :fundamentals_score, :tone_score, :divergence_score, :divergence_regime, :divergence_bucket,
                :stock_ret_5d, :spy_ret_5d, :excess_ret_5d, :exit_date_5d,
                :stock_ret_21d, :spy_ret_21d, :excess_ret_21d, :exit_date_21d,
                :stock_ret_63d, :spy_ret_63d, :excess_ret_63d, :exit_date_63d,
                :computed_at
            )
            """,
            {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in rec.items()},
        )

    # Compute & persist validation_summary (Rank ICs, Quintile Buckets, Long-Short Spread, Regime Buckets)
    conn.execute("DELETE FROM validation_summary")
    summary_rows: list[dict[str, Any]] = []
    ic_summary: dict[tuple[str, int], dict[str, Any]] = {}

    factor_cols = [
        ("divergence_score", "Divergence Score (D = F - T)"),
        ("fundamentals_score", "Fundamentals Score (F)"),
        ("tone_score", "Management Tone & Stability Score (T)"),
        ("accrual_ratio", "Accrual Ratio ((NI - OCF) / Avg Assets)"),
        ("mda_disclosure_drift", "MD&A Disclosure Drift (1 - CosineSim)"),
    ]

    for col_key, label in factor_cols:
        for h in HORIZONS:
            ret_col = f"excess_ret_{h}d"
            st = compute_spearman_stats(eval_df[col_key].tolist(), eval_df[ret_col].tolist())
            ic_summary[(col_key, h)] = st
            summary_rows.append(
                {
                    "run_id": run_id,
                    "metric_group": "RANK_IC",
                    "label": label,
                    "horizon_days": h,
                    "n_obs": st["n"],
                    "spearman_ic": st["ic"],
                    "t_stat": st["t_stat"],
                    "p_value": st["p_value"],
                    "mean_excess_ret": None,
                    "median_excess_ret": None,
                    "hit_rate_pos": None,
                    "notes": col_key,
                    "computed_at": now_iso,
                }
            )

    for q_label in QUINTILE_LABELS:
        sub_q = eval_df[eval_df["divergence_bucket"] == q_label]
        for h in HORIZONS:
            vals = sub_q[f"excess_ret_{h}d"].dropna()
            n_q = len(vals)
            summary_rows.append(
                {
                    "run_id": run_id,
                    "metric_group": "QUINTILE_BUCKET",
                    "label": q_label,
                    "horizon_days": h,
                    "n_obs": n_q,
                    "spearman_ic": None,
                    "t_stat": None,
                    "p_value": None,
                    "mean_excess_ret": float(vals.mean()) if n_q else None,
                    "median_excess_ret": float(vals.median()) if n_q else None,
                    "hit_rate_pos": float((vals > 0).mean()) if n_q else None,
                    "notes": None,
                    "computed_at": now_iso,
                }
            )

    # Long-Short Q1_BULLISH minus Q5_BEARISH spread with Welch two-sample t-test
    q1_df = eval_df[eval_df["divergence_bucket"] == "Q1_BULLISH"]
    q5_df = eval_df[eval_df["divergence_bucket"] == "Q5_BEARISH"]
    ls_summary: dict[int, dict[str, Any]] = {}
    for h in HORIZONS:
        v1 = q1_df[f"excess_ret_{h}d"].dropna()
        v5 = q5_df[f"excess_ret_{h}d"].dropna()
        if len(v1) >= 2 and len(v5) >= 2:
            t_res = stats.ttest_ind(v1, v5, equal_var=False)
            spread_mean = float(v1.mean() - v5.mean())
            spread_med = float(v1.median() - v5.median())
            t_val, p_val = float(t_res.statistic), float(t_res.pvalue)
        else:
            spread_mean = spread_med = t_val = p_val = None
        ls_summary[h] = {"mean": spread_mean, "median": spread_med, "t_stat": t_val, "p_value": p_val, "n": len(v1) + len(v5)}
        summary_rows.append(
            {
                "run_id": run_id,
                "metric_group": "LONG_SHORT_SPREAD",
                "label": "Q1_BULLISH minus Q5_BEARISH",
                "horizon_days": h,
                "n_obs": len(v1) + len(v5),
                "spearman_ic": None,
                "t_stat": t_val,
                "p_value": p_val,
                "mean_excess_ret": spread_mean,
                "median_excess_ret": spread_med,
                "hit_rate_pos": None,
                "notes": "Welch two-sample t-test",
                "computed_at": now_iso,
            }
        )

    for reg in REGIME_ORDER:
        sub_r = eval_df[eval_df["divergence_regime"] == reg]
        for h in HORIZONS:
            vals = sub_r[f"excess_ret_{h}d"].dropna()
            n_r = len(vals)
            summary_rows.append(
                {
                    "run_id": run_id,
                    "metric_group": "REGIME_BUCKET",
                    "label": reg,
                    "horizon_days": h,
                    "n_obs": n_r,
                    "spearman_ic": None,
                    "t_stat": None,
                    "p_value": None,
                    "mean_excess_ret": float(vals.mean()) if n_r else None,
                    "median_excess_ret": float(vals.median()) if n_r else None,
                    "hit_rate_pos": float((vals > 0).mean()) if n_r else None,
                    "notes": None,
                    "computed_at": now_iso,
                }
            )

    for sr in summary_rows:
        conn.execute(
            """
            INSERT INTO validation_summary (
                run_id, metric_group, label, horizon_days, n_obs,
                spearman_ic, t_stat, p_value, mean_excess_ret, median_excess_ret,
                hit_rate_pos, notes, computed_at
            ) VALUES (
                :run_id, :metric_group, :label, :horizon_days, :n_obs,
                :spearman_ic, :t_stat, :p_value, :mean_excess_ret, :median_excess_ret,
                :hit_rate_pos, :notes, :computed_at
            )
            """,
            sr,
        )
    conn.commit()
    conn.close()

    chart_info = _generate_charts(
        eval_df=eval_df,
        ic_summary=ic_summary,
        prices=prices,
        charts_dir=charts_dir,
        case_study_ticker=case_study_ticker,
    )

    # Print crisp empirical summary to stdout
    print("\n" + "=" * 96)
    print("POST-FILING MARKET REACTION EVALUATION (STRICTLY ANCHORED AFTER SEC acceptance_datetime)")
    print("=" * 96)
    entry_counts = eval_df["entry_rule"].value_counts().to_dict()
    print(f"Evaluated scored filings: {len(eval_df)} | Entry alignment rules: {entry_counts}")
    print("\nSpearman Rank IC vs. Forward Excess Returns (Stock - SPY):")
    for col_key, label in factor_cols:
        parts = []
        for h in HORIZONS:
            st = ic_summary[(col_key, h)]
            if st["ic"] is not None:
                parts.append(f"+{h:2d}d: IC={st['ic']:+.4f} (t={st['t_stat']:+.2f}, p={st['p_value']:.3f}, n={st['n']})")
        print(f"  {label:<40s} | " + " | ".join(parts))

    print("\nDivergence Quintile Mean / Median Forward Excess Returns vs. SPY (D = F - T: Q1_BULLISH [T > F] -> Q5_BEARISH [F > T]):")
    for q_label in QUINTILE_LABELS:
        sub = eval_df[eval_df["divergence_bucket"] == q_label]
        parts = []
        for h in HORIZONS:
            v = sub[f"excess_ret_{h}d"].dropna()
            if len(v):
                parts.append(f"+{h:2d}d: mean={v.mean()*100:+.2f}% / med={v.median()*100:+.2f}% (n={len(v)})")
        print(f"  {q_label:<12s} | " + " | ".join(parts))

    print("\nLong-Short Spread (Q1_BULLISH - Q5_BEARISH; Long Bullish - Short Bearish):")
    for h in HORIZONS:
        ls = ls_summary[h]
        if ls["mean"] is not None:
            print(f"  +{h:2d}d: mean={ls['mean']*100:+.2f}%, med={ls['median']*100:+.2f}%, Welch t={ls['t_stat']:+.2f}, p={ls['p_value']:.3f}")
    print(f"\nCharts saved to {charts_dir} (case study ticker: {chart_info['case_study_ticker']})")
    print("=" * 96)

    return {
        "n_evaluated": len(eval_df),
        "entry_rules": entry_counts,
        "ic_summary": ic_summary,
        "long_short_spread": ls_summary,
        "charts": chart_info,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 4 (v2): Evaluate post-filing forward excess returns vs SPY.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to SQLite DB")
    parser.add_argument("--charts-dir", type=Path, default=DEFAULT_CHARTS_DIR, help="Output charts directory")
    parser.add_argument("--refresh-prices", action="store_true", help="Force re-download of yfinance prices")
    parser.add_argument("--case-study-ticker", type=str, default=None, help="Optional ticker override for timeline chart")
    args = parser.parse_args()
    evaluate_post_filing_returns(
        db_path=args.db,
        charts_dir=args.charts_dir,
        refresh_prices=args.refresh_prices,
        case_study_ticker=args.case_study_ticker,
    )


if __name__ == "__main__":
    main()
