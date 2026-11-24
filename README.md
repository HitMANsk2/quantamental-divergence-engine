# quantamental-divergence-engine

**Automated Earnings & Management Tone Divergence Engine for US Equities (v2.2 Institutional Research Edition)**

A 100% free, fully deterministic, zero-ML/LLM, strictly point-in-time SEC EDGAR quantamental research pipeline comparing XBRL financial fundamentals (including Average-Total-Assets-scaled Sloan accruals and YTD-standardized 10-Q cash flows) against Loughran-McDonald tone and TF-IDF disclosure drift across `10-K` and `10-Q` filings, validated against strictly look-ahead-free post-filing excess returns vs. both **`SPY`** and **SPDR GICS Sector ETFs** using **Pooled** and **Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)** tests alongside both strictly point-in-time (`pit_quintile`) and descriptive (`ex_post_quintile`) quintile sorts.

> **Project Status (v2.2 Complete & Verified):** Backfilled across **26 non-financial Dow 30 US equities** (`2022-01-01` through `2026-11-20`, `517` filings, `0` ingestion errors), with expanding point-in-time 5th/95th winsorization, an audited Data QA Gate (zero silent drops), post-filing market reaction tests (`389` filing events vs. `SPY` and 8 SPDR GICS Sector ETFs; `Q = 15–16` calendar quarters; `364` strictly PIT quintile assignments after 25-filing burn-in), **`17/17` automated unit & audit tests passing** (`14/14` offline CI tests via GitHub Actions on Python 3.11 + `3/3` `@pytest.mark.local_data` SQLite audit tests), an 8-tab Excel workbook ([`outputs/divergence_report.xlsx`](outputs/divergence_report.xlsx)), and 3 empirical charts in [`outputs/charts/`](outputs/charts/). Full specification in [`SPEC.md`](SPEC.md).

---

## Core Architectural Invariants

1. **100% Free Open Data Stack:** Public SEC EDGAR `10-K`/`10-Q` filings via [`edgartools`](https://github.com/dgunning/edgartools) (`SEC_EDGAR_IDENTITY` fallback `"AaryanResearch research@example.com"`), the 86,486-word Notre Dame SRAF Loughran-McDonald Master Dictionary CSV (SHA-256 checksummed), and free daily split/dividend-adjusted closes via `yfinance` for all 26 stocks, `SPY`, and 8 SPDR GICS Sector ETFs (`XLK`, `XLV`, `XLI`, `XLP`, `XLY`, `XLE`, `XLC`, `XLB`).
2. **Zero Black-Box ML / LLM Scoring:** Strictly closed-form, auditable math — no LLMs, no FinBERT/transformers, no neural embeddings, and no fitted return-prediction models.
3. **Universe & Accounting Hygiene (26 Non-Financial Dow 30 Tickers + GICS Sector Mapping):**
   - **Included (26, 100% Mapped to SPDR GICS Sector ETFs — fail-loud if unmapped):**
     - `XLK` (Information Technology, 7): `AAPL`, `CRM`, `CSCO`, `IBM`, `INTC` *(Dow 30 member through Nov 2024)*, `MSFT`, `NVDA`
     - `XLV` (Health Care, 4): `AMGN`, `JNJ`, `MRK`, `UNH`
     - `XLI` (Industrials, 4): `BA`, `CAT`, `HON`, `MMM`
     - `XLY` (Consumer Discretionary, 4): `AMZN`, `HD`, `MCD`, `NKE`
     - `XLP` (Consumer Staples, 3): `KO`, `PG`, `WMT`
     - `XLC` (Communication Services, 2): `DIS`, `VZ`
     - `XLE` (Energy, 1): `CVX` | `XLB` (Materials, 1): `SHW`
   - **Explicitly Excluded Financials (5 Dow 30 Members):** `AXP`, `GS`, `JPM`, `TRV`, `V` — enforced via an ingestion guardrail (`EXCLUDED_FINANCIAL_DOW_TICKERS`) because bank, insurer, and credit-network GAAP statements (net interest income, regulatory balance sheets, loan-book operating cash flows) are structurally non-comparable with industrial/tech Sloan accrual ratios and operating margins.
4. **Strict Point-in-Time Discipline & Zero Lookahead:**
   - Every filing records `period_end_date`, `filing_date`, and exact SEC SGML `acceptance_datetime`.
   - **YTD-Standardized 10-Q Cash Flows:** Derives discrete quarterly OCF and CapEx strictly point-in-time (`Q2 = YTD_Q2 - prior PiT YTD_Q1`, `Q3 = YTD_Q3 - prior PiT YTD_Q2`, plus `Q4 = FY - prior PiT YTD_Q3`).
   - **Average-Total-Assets Accrual Ratio (Sloan, 1996):** Computes $\text{AccrualRatio} = (\text{Net Income} - \text{OCF}) / \text{Avg Total Assets}$ using strictly point-in-time beginning and ending Total Assets.
   - **Expanding PiT 5th/95th Winsorization & Strictly PIT Quintiles:** Before MAD robust z-scoring at `filing_date = t`, every sub-factor and its expanding reference pool are clipped strictly to `[P05, P95]` computed exclusively over filings with `filing_date <= t`; `pit_quintile` assignments use empirical 20/40/60/80th percentile cutoffs exclusively over filings with strictly earlier `acceptance_datetime` after an initial 25-filing burn-in. A deliberate future-data injection test in `tests/test_audit_sample.py` proves that appending or shock-perturbing later filings leaves all earlier PIT winsorized z-scores and `pit_quintile` assignments bit-identical.
   - **Zero-Leakage Return Anchoring (SPY & GICS Sector ETFs):** Post-filing returns (`+5d`, `+21d`, `+63d` trading days) convert SEC `acceptance_datetime` to `America/New_York`: filings accepted `< 15:30 ET` on a trading day enter at that day's `16:00 ET` close (strictly after filing, excluding same-day intraday moves); filings accepted `>= 15:30 ET`, on weekends/holidays, or lacking timestamps enter at the **next trading day's close**. Stock, `SPY`, and GICS Sector-ETF returns use identical entry/exit closes.

---

## Data QA Gate — Full Coverage Audit (Zero Silent Drops)

Executed on all `517` discovered non-amended `10-K` and `10-Q` filings (`2022-01-01` to `2026-11-20`):

| Audit Metric | Universe Result | Notes |
|---|---:|---|
| **Tickers Covered / Excluded Financials** | `26` / `5` (`AXP, GS, JPM, TRV, V`) | Enforced by guardrail (`0` financials ingested); `26/26` mapped to 8 GICS ETFs |
| **Filings Ingested (`OK` / `PARTIAL` / `ERROR`)** | `517` (`495` / `22` / `0`) | Zero ingestion errors; `22` `PARTIAL` due to Issuer MD&A structure |
| **XBRL Revenue / OpInc / NetInc / Assets %** | **`100.0%`** (`517/517`) | Includes transparent GAAP derivations (`GrossProfit-SGA-RD`, `Revenues-CostsAndExpenses`) |
| **XBRL Discrete CFO & Avg-Assets Accrual Ratio %** | **`99.4%`** (`514/517`) | Only 3 earliest early-2022 10-Qs lacked a pre-2022 same-FY Q1/Q2 |
| **MD&A Parse Completeness (`OK`)** | **`95.7%`** (`495/517`) | Explicit misses: `IBM` 10-Ks (5, Exhibit 13 inc.-by-ref), `INTC` 10-Ks (5, cross-ref index), `DIS` older 10-Qs (5, `<250w`), `PG` 10-Qs (4), `MCD` 10-Ks (2), `CVX` FY21 10-K (1) |
| **Risk Factors (`OK` / `MISSING` / `NO_MATERIAL_CHANGE` / `TOO_SHORT`)** | `274` / `44` / `194` / `5` | `213` comparable signals used deterministic **MD&A-only RF fallback** |
| **Signal Coverage (`Scored` / `Year-1 Baseline` / `Skipped Non-Baseline`)** | `390` / `104` / `23` | All `23` non-baseline skipped rows explicitly logged in `Methodology_&_Audit` |
| **Post-Filing Return Alignment (`Post-15:30 ET Next-Day` / `Pre-15:30 ET Close`)** | `238` (`61.2%`) / `151` (`38.8%`) | `389` evaluated filings (`364` PIT quintile assignments + `25` initial burn-in nulls; 1 filing on `2026-11-20` awaiting next close) |

---

## Empirical Validation (v2.2) — SPY vs. GICS Sector-ETF | Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat) & PIT vs. Ex-Post Quintiles

> **Sign Convention (`D = F - T`):** `Divergence Score` is defined strictly as $D = F - T$ (`Fundamentals Score - Management Tone & Stability Score`).
> - **Positive $D$ ($F > T$, `Q5_BEARISH`, `BEARISH_DIVERGENCE` when $D \ge +1.00$ and $T < 0$):** Strong backward-looking GAAP financials outpacing deteriorating or heavily rewritten narrative (**bearish red flag**).
> - **Negative $D$ ($T > F$, `Q1_BULLISH`, `BULLISH_DIVERGENCE` when $D \le -1.00$ and $T > 0$):** Weak backward-looking financials paired with improving/stabilizing narrative (**bullish turnaround**).
> - Consequently, under the bearish-divergence hypothesis, the expected Spearman Rank IC of $D = F - T$ vs. forward excess returns is **negative**, and the directional long-short portfolio is `Q1_BULLISH - Q5_BEARISH` (**Long Bullish Divergence, Short Bearish Divergence**).

All post-filing excess returns are strictly out-of-sample and look-ahead-free across `+5d`, `+21d`, and `+63d` trading days (`2022–2026`, Pooled $N = 362\text{–}387$; **Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)** over $Q = 15\text{–}16$ calendar filing quarters requiring $n \ge 10$ filings/quarter). This uses Fama-MacBeth-style time-series inference on quarterly cross-sectional Spearman Rank ICs to address earnings-season clustering—not a multivariate Fama-MacBeth (1973) cross-sectional OLS regression.

### 1. Side-by-Side Factor Rank IC — Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)

| Signal / Component (Expected Sign) | Hor | Pooled vs. SPY (`IC`, $t$, $p$) | Pooled vs. Sector-ETF (`IC`, $t$, $p$) | Qtr Cross-Sec vs. SPY (`Mean IC`, $t$, $p$, `Hit %`, $Q$) | Qtr Cross-Sec vs. Sector-ETF (`Mean IC`, $t$, $p$, `Hit %`, $Q$) |
|---|---:|---|---|---|---|
| **Accrual Ratio `((NI-OCF)/AvgA)`** `(-)` | `+5d` | **`-0.1340`** ($t = -2.65$, $p = 0.008$) | **`-0.1170`** ($t = -2.31$, $p = 0.021$) | **`-0.1187`** ($t = -2.50$, $p = 0.025$, `69%`, $Q=16$) | **`-0.1142`** ($t = -2.54$, $p = 0.023$, `69%`, $Q=16$) |
| **Accrual Ratio `((NI-OCF)/AvgA)`** `(-)` | `+21d` | **`-0.1747`** ($t = -3.41$, $p = 0.001$) | **`-0.1073`** ($t = -2.07$, $p = 0.039$) | **`-0.1845`** ($t = -4.33$, $p = 0.001$, `80%`, $Q=15$) | **`-0.0993`** ($t = -2.36$, $p = 0.033$, `67%`, $Q=15$) |
| **Accrual Ratio `((NI-OCF)/AvgA)`** `(-)` | `+63d` | `-0.0603` ($t = -1.15$, $p = 0.252$) | `-0.0094` ($t = -0.18$, $p = 0.859$) | `-0.0729` ($t = -1.28$, $p = 0.222$, `67%`, $Q=15$) | `-0.0169` ($t = -0.47$, $p = 0.649$, `53%`, $Q=15$) |
| **Divergence Score (`D = F - T`)** `(-)` | `+5d` | `+0.0125` ($t = +0.24$, $p = 0.807$) | `-0.0260` ($t = -0.51$, $p = 0.610$) | `-0.0085` ($t = -0.21$, $p = 0.837$, `56%`, $Q=16$) | `-0.0494` ($t = -0.87$, $p = 0.400$, `69%`, $Q=16$) |
| **Divergence Score (`D = F - T`)** `(-)` | `+21d` | `+0.0572` ($t = +1.10$, $p = 0.272$) | `+0.0466` ($t = +0.90$, $p = 0.370$) | `+0.0114` ($t = +0.22$, $p = 0.827$, `47%`, $Q=15$) | `+0.0289` ($t = +0.38$, $p = 0.713$, `40%`, $Q=15$) |
| **Divergence Score (`D = F - T`)** `(-)` | `+63d` | `+0.0591` ($t = +1.12$, $p = 0.262$) | `+0.0549` ($t = +1.04$, $p = 0.297$) | `+0.0601` ($t = +1.06$, $p = 0.307$, `47%`, $Q=15$) | `+0.0529` ($t = +0.95$, $p = 0.358$, `47%`, $Q=15$) |
| **Fundamentals Score (`F`)** `(+)` | `+5d` | `-0.0389` ($t = -0.76$, $p = 0.446$) | `-0.0447` ($t = -0.88$, $p = 0.380$) | `-0.0166` ($t = -0.40$, $p = 0.693$, `50%`, $Q=16$) | `-0.0361` ($t = -0.56$, $p = 0.584$, `44%`, $Q=16$) |
| **Fundamentals Score (`F`)** `(+)` | `+21d` | `+0.0365` ($t = +0.70$, $p = 0.483$) | `-0.0130` ($t = -0.25$, $p = 0.803$) | `+0.0311` ($t = +0.53$, $p = 0.607$, `53%`, $Q=15$) | `+0.0095` ($t = +0.12$, $p = 0.906$, `47%`, $Q=15$) |
| **Fundamentals Score (`F`)** `(+)` | `+63d` | `+0.0260` ($t = +0.49$, $p = 0.622$) | `-0.0180` ($t = -0.34$, $p = 0.734$) | `+0.0056` ($t = +0.10$, $p = 0.923$, `33%`, $Q=15$) | `-0.0197` ($t = -0.33$, $p = 0.746$, `40%`, $Q=15$) |
| **Management Tone & Stability (`T`)** `(+)` | `+5d` | `-0.0515` ($t = -1.01$, $p = 0.312$) | `-0.0120` ($t = -0.24$, $p = 0.814$) | `-0.0158` ($t = -0.34$, $p = 0.736$, `44%`, $Q=16$) | `+0.0295` ($t = +0.50$, $p = 0.626$, `62%`, $Q=16$) |
| **Management Tone & Stability (`T`)** `(+)` | `+21d` | `-0.0181` ($t = -0.35$, $p = 0.728$) | `-0.0602` ($t = -1.16$, $p = 0.247$) | `+0.0061` ($t = +0.14$, $p = 0.892$, `33%`, $Q=15$) | `-0.0428` ($t = -0.61$, $p = 0.551$, `40%`, $Q=15$) |
| **Management Tone & Stability (`T`)** `(+)` | `+63d` | `-0.0778` ($t = -1.48$, $p = 0.140$) | `-0.1231` ($t = -2.35$, $p = 0.019$) | `-0.1113` ($t = -2.17$, $p = 0.048$, `40%`, $Q=15$) | `-0.1464` ($t = -2.79$, $p = 0.014$, `20%`, $Q=15$) |
| **MD&A Disclosure Drift (`1-Sim`)** `(-)` | `+5d` | `-0.0320` ($t = -0.63$, $p = 0.530$) | `-0.0062` ($t = -0.12$, $p = 0.903$) | `-0.0126` ($t = -0.22$, $p = 0.826$, `44%`, $Q=16$) | `+0.0075` ($t = +0.17$, $p = 0.864$, `50%`, $Q=16$) |
| **MD&A Disclosure Drift (`1-Sim`)** `(-)` | `+21d` | `-0.0072` ($t = -0.14$, $p = 0.890$) | `+0.0153` ($t = +0.29$, $p = 0.769$) | `-0.0109` ($t = -0.23$, $p = 0.819$, `60%`, $Q=15$) | `+0.0053` ($t = +0.15$, $p = 0.886$, `47%`, $Q=15$) |
| **MD&A Disclosure Drift (`1-Sim`)** `(-)` | `+63d` | `+0.0428` ($t = +0.81$, $p = 0.417$) | `+0.0428` ($t = +0.81$, $p = 0.417$) | `+0.0254` ($t = +0.50$, $p = 0.626$, `47%`, $Q=15$) | `+0.0315` ($t = +0.79$, $p = 0.445$, `47%`, $Q=15$) |

### 2. Divergence Quintile Forward Excess Returns — Ex-Post Descriptive (`ex_post_quintile`) vs. Strictly Point-in-Time (`pit_quintile`)

> **Important Distinction (Non-Tradable Ex-Post vs. Strictly Point-in-Time):**
> - **`ex_post_quintile`** uses full-sample `pd.qcut` ranks and is reported strictly as a **descriptive cross-sectional sort only** (not a tradable historical strategy).
> - **`pit_quintile`** uses empirical 20th/40th/60th/80th percentile cutoffs computed **exclusively from filings with strictly earlier `acceptance_datetime`** after an initial **25-filing burn-in** (first 25 filings marked `NULL`; `364` scored filings assigned).

#### 2a. Ex-Post Descriptive Quintiles (`ex_post_quintile` — Full-Sample Descriptive Sort Only, Non-Tradable)

| `ex_post_quintile` (`D = F - T` Ascending) | `+5d` Mean: SPY / Sector-ETF ($N$) | `+21d` Mean: SPY / Sector-ETF ($N$) | `+63d` Mean: SPY / Sector-ETF ($N$) |
|---|---:|---:|---:|
| **`Q1_BULLISH`** (Lowest $D = F - T$; $T > F$) | `-0.18%` / `-0.16%` (`78`) | `-1.17%` / `-1.06%` (`76`) | `-0.62%` / `+0.30%` (`74`) |
| **`Q2`** | `-0.60%` / `-0.54%` (`78`) | `-0.48%` / `-0.68%` (`74`) | `-2.97%` / `-2.27%` (`72`) |
| **`Q3_MID`** (Neutral) | `+0.29%` / `+0.19%` (`77`) | `-0.82%` / `-1.25%` (`75`) | `-1.81%` / `-0.86%` (`74`) |
| **`Q4`** | `+0.22%` / `+0.16%` (`77`) | `+0.86%` / `+0.94%` (`74`) | `-0.99%` / `-0.13%` (`72`) |
| **`Q5_BEARISH`** (Highest $D = F - T$; $F > T$) | `-0.20%` / `-0.16%` (`77`) | `-0.47%` / `-0.52%` (`72`) | `+1.09%` / `+1.62%` (`70`) |
| **Ex-Post `Q1_BULLISH - Q5_BEARISH` Spread** | SPY `+0.02%` ($t=+0.03, p=0.975$) / SecETF `-0.00%` ($t=-0.00, p=0.996$) | SPY `-0.70%` ($t=-0.61, p=0.540$) / SecETF `-0.55%` ($t=-0.54, p=0.593$) | SPY `-1.71%` ($t=-0.74, p=0.458$) / SecETF `-1.32%` ($t=-0.62, p=0.536$) |

#### 2b. Strictly Point-in-Time Quintiles (`pit_quintile` — Strictly Earlier `acceptance_datetime` Only, 25-Filing Burn-In Excluded)

| `pit_quintile` (`D = F - T` Ascending) | `+5d` Mean: SPY / Sector-ETF ($N$) | `+21d` Mean: SPY / Sector-ETF ($N$) | `+63d` Mean: SPY / Sector-ETF ($N$) |
|---|---:|---:|---:|
| **`Q1_BULLISH`** (Lowest $D = F - T$; $T > F$) | `-0.13%` / `-0.14%` (`75`) | `-1.43%` / `-1.29%` (`73`) | `-1.28%` / `-0.29%` (`71`) |
| **`Q2`** | `-0.41%` / `-0.31%` (`79`) | `-0.17%` / `-0.20%` (`75`) | `-3.75%` / `-2.27%` (`73`) |
| **`Q3_MID`** (Neutral) | `+0.05%` / `+0.07%` (`70`) | `-0.94%` / `-1.17%` (`68`) | `-1.34%` / `-0.28%` (`67`) |
| **`Q4`** | `+0.39%` / `+0.28%` (`67`) | `+1.07%` / `+1.09%` (`64`) | `-0.46%` / `+0.03%` (`62`) |
| **`Q5_BEARISH`** (Highest $D = F - T$; $F > T$) | `-0.27%` / `-0.16%` (`71`) | `-0.45%` / `-0.42%` (`66`) | `+1.28%` / `+1.88%` (`64`) |
| **Strictly PIT `Q1_BULLISH - Q5_BEARISH` Spread** | SPY `+0.14%` ($t=+0.20, p=0.842$) / SecETF `+0.03%` ($t=+0.04, p=0.969$) | SPY `-0.99%` ($t=-0.84, p=0.402$) / SecETF `-0.87%` ($t=-0.81, p=0.419$) | SPY `-2.57%` ($t=-1.13, p=0.259$) / SecETF `-2.17%` ($t=-1.01, p=0.314$) |

### Empirical Takeaways & Economic Interpretation (Reported Without Curve-Fitting)
- **Accrual Ratio Survives Both GICS Sector-Neutralization & Quarterly Cross-Sectional Controls:** The Average-Total-Assets-scaled Sloan Accrual Ratio (`(NI - OCF) / Avg Total Assets`) remains statistically significant ($p < 0.05$) at **both `+5d` and `+21d` across every econometric specification**:
  - `+5d`: Pooled SPY **`-0.1340`** ($p = 0.008$), Pooled Sector-ETF **`-0.1170`** ($p = 0.021$), Quarterly Cross-Sectional SPY **`-0.1187`** ($t = -2.50$, $p = 0.025$, `69%` hit rate), Quarterly Cross-Sectional Sector-ETF **`-0.1142`** ($t = -2.54$, $p = 0.023$, `69%` hit rate).
  - `+21d`: Pooled SPY **`-0.1747`** ($p = 0.001$), Pooled Sector-ETF **`-0.1073`** ($p = 0.039$), Quarterly Cross-Sectional SPY **`-0.1845`** ($t = -4.33$, $p = 0.001$, **`80%` hit rate** across 15 quarters), Quarterly Cross-Sectional Sector-ETF **`-0.0993`** ($t = -2.36$, $p = 0.033$, `67%` hit rate).
  - Roughly half of the `+21d` SPY-adjusted accrual IC reflects cross-sector rotation, yet the remaining intra-sector stock-selection IC (`-0.0993`, $t = -2.36$) confirms genuine firm-level cash-flow quality rather than pure sector beta.
- **PIT vs. Ex-Post Quintile Consistency (Null Mega-Cap Composite `D` Spread):** Both the descriptive `ex_post_quintile` sort and the strictly look-ahead-free `pit_quintile` sort (`364` post-burn-in filings) yield statistically indistinguishable, null `Q1_BULLISH - Q5_BEARISH` spreads across all three horizons (`+63d` PIT SPY `-2.57%`, $p = 0.259$; PIT Sector-ETF `-2.17%`, $p = 0.314$ vs. Ex-Post SPY `-1.71%`, $p = 0.458$; Ex-Post Sector-ETF `-1.32%`, $p = 0.536$).
- **Why Accruals Deliver Post-Filing Alpha While Composite `D = F - T` Shows Null Mega-Cap Spread — The `8-K` Press-Release Timing Lag:** Dow 30 issuers report headline revenue, operating margins, EPS, and management commentary via **Form `8-K` earnings releases and live conference calls** days to weeks *before* filing their formal `10-Q`/`10-K` on EDGAR. By the time `acceptance_datetime` arrives, headline fundamental momentum ($F$) and broad narrative sentiment ($T$) are largely priced into liquid mega-cap shares — whereas **complete Statements of Cash Flows, balance-sheet working-capital schedules, and full accrual breakdowns frequently wait for the formal `10-Q`/`10-K` filing**, creating a measurable 1-to-4 week (`+5d` / `+21d`) post-filing accrual discovery window even among Dow 30 stocks.
- **Contrarian `+63d` Tone Behavior & Right-Tail Growth Skew:** Under both SPY and Sector-ETF Quarterly Cross-Sectional Rank IC tests, the composite `Divergence Score (D = F - T)` shows null aggregate mega-cap spread (`+63d` Qtr Cross-Sec Sector-ETF IC `+0.0529`, $t = +0.95$, $p = 0.358$), while standalone `Management Tone & Stability (T)` exhibits a contrarian negative `+63d` Sector-ETF IC (`-0.1464`, $t = -2.79$, $p = 0.014$) driven by mega-cap leaders expanding risk/product disclosures during rapid growth (e.g., `NVDA`) and mean-reverting oversold turnarounds.
- **Practical Institutional Role:** On Dow 30 mega-caps, the engine pairs a **statistically validated, sector-neutral short-horizon (`+5d`/`+21d`) accrual quality factor** with transparent lexical attribution as a **quantamental research triage & red-flag audit tool**, rather than a standalone mega-cap text-momentum strategy.

---

## Visual Validation

### Ex-Post Descriptive Divergence Quintile Excess Returns & Spearman Rank IC
![Post-Filing Excess Returns by Ex-Post Divergence Quintile](outputs/charts/bucket_excess_returns.png)

### v2.2 Econometric Comparison: SPY vs. GICS Sector-ETF & Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)
![Factor IC and Signal Regime Performance](outputs/charts/signal_ic_and_regimes.png)

### Flagged Ticker Case Study: `JNJ` Timeline
`JNJ` illustrates both the research value and probabilistic limits of divergence flags: consecutive `BEARISH_DIVERGENCE` flags in `2024-05-01` (`D = +1.79`, `+21d Ex: -7.6%`, `+63d Ex: -1.7%`) and `2024-07-25` (`D = +1.18`, `+63d Ex: -4.1%`) preceded sustained underperformance vs. `SPY`, followed by a `BULLISH_DIVERGENCE` turnaround flag on `2026-04-22` (`D = -2.06`) ahead of a `+10.3%` `+63d` excess rally — alongside an explicit counter-example on `2026-10-21` (`BEAR D = +1.13`, `+21d Ex: +10.8%`).

![JNJ Fundamentals vs Management Tone Case Study](outputs/charts/case_study_timeline.png)

---

## Latest Cross-Sectional Snapshot (As-Of `2026-11-20` — Top Extremes)

| Ticker | Form | Period | `period_end_date` | `filing_date` | Rev YoY | Op Margin $\Delta$ | Accrual Ratio | MD&A Cosine Sim | F-Score | T-Score | D-Score (F-T) | Regime |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **CVX** | `10-Q` | `FY2026 Q3` | `2026-09-30` | `2026-11-05` | `+35.4%` | `+9.65pp` | `-1.83%` | `0.853` | `+2.18` | `-1.52` | **`+3.70`** | `BEARISH_DIVERGENCE` |
| **INTC** | `10-Q` | `FY2026 Q3` | `2026-09-26` | `2026-10-30` | `+20.9%` | `+10.27pp` | `-0.82%` | `0.843` | `+1.31` | `-0.98` | **`+2.29`** | `BEARISH_DIVERGENCE` |
| **BA** | `10-Q` | `FY2026 Q3` | `2026-09-30` | `2026-10-27` | `+3.9%` | `+22.01pp` | `-0.96%` | `0.809` | `+1.45` | `-0.61` | **`+2.06`** | `BEARISH_DIVERGENCE` |
| **AAPL** | `10-K` | `FY2026 FY` | `2026-09-26` | `2026-11-03` | `+15.1%` | `+1.04pp` | `-3.38%` | `0.872` | `+1.12` | `-0.82` | **`+1.94`** | `BEARISH_DIVERGENCE` |
| **NVDA** | `10-Q` | `FY2027 Q2` | `2026-07-26` | `2026-08-26` | `+105.9%` | `+5.39pp` | `+12.29%` | `0.645` | `+0.88` | `-0.64` | **`+1.52`** | `BEARISH_DIVERGENCE` |
| **NKE** | `10-Q` | `FY2027 Q1` | `2026-08-31` | `2026-10-02` | `-4.3%` | `+0.35pp` | `+1.51%` | `0.856` | `-0.68` | `+0.93` | **`-1.61`** | `BULLISH_DIVERGENCE` |

*(Full 26-ticker rankings and all 517 historical filings are in [`outputs/divergence_report.xlsx`](outputs/divergence_report.xlsx).)*

---

## Multi-Tab Excel Workbook (`outputs/divergence_report.xlsx`)

| # | Tab | Contents |
|---:|---|---|
| 1 | `Executive_Summary` | Run metadata (v2.2), LM SHA-256 checksum, live formula-driven (`COUNTIF`/`AVERAGEIF`) regime summary, and Top-10 Bearish, Bullish, and MD&A Rewrite highlights. |
| 2 | `Divergence_Rankings` | Latest comparable filing per ticker across all 26 non-financial Dow equities with exact `period_end_date`, `filing_date`, Accrual Ratio, conditional formatting, and clickable SEC EDGAR URLs. |
| 3 | `Empirical_Validation` | Side-by-side **SPY vs. GICS Sector-ETF** and **Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat)** tables (`+5d`/`+21d`/`+63d`), explicit **Ex-Post Descriptive (`ex_post_quintile`)** and **Strictly Point-in-Time (`pit_quintile`, 25-filing burn-in excluded)** quintile tables & `Q1 - Q5` Welch spreads, Regime excess returns, and full filing-level audit trail (`sector_etf`, `filing_quarter`, `acceptance_et`, `entry_rule`, `entry_date`, `ex_post_quintile`, `pit_quintile`, SPY & Sector-ETF excess returns). |
| 4 | `Fundamentals_Detail` | Full point-in-time XBRL audit table (`$M`), YTD-standardized discrete CFO, `Avg Total Assets`, Sloan `Accrual Ratio`, and exact matched/derived US-GAAP XBRL tags. |
| 5 | `Tone_&_LM_Counts` | Raw Loughran-McDonald category counts, proportions, and `NetTone` per filing and section. |
| 6 | `Similarity_&_Drift` | Comparable filing pairs (`YOY_SAME_FORM` & `QOQ_SEQUENTIAL`), PiT corpus size, TF-IDF cosine similarity, Disclosure Drift, Jaccard overlap, and top added/removed terms with LM tags. |
| 7 | `Time_Series_History` | Full longitudinal signal matrix across all 517 filings ordered by `(ticker, filing_date DESC)`. |
| 8 | `Methodology_&_Audit` | Embedded v2.2 formulas (including PIT vs. Ex-Post quintiles, GICS Sector-ETF, and Quarterly Cross-Sectional Rank IC specs) & JSON config snapshot, full **Data QA Gate Coverage Audit** table (26 tickers + `UNIVERSE_TOTAL`), and complete Section Exceptions log. |

---

## Repository Layout & Quick Start

```text
quantamental-divergence-engine/
├── .github/workflows/
│   └── ci.yml                           # Offline-safe GitHub Actions CI (Python 3.11, pytest -v -m "not local_data")
├── pytest.ini                           # Registers @pytest.mark.local_data marker
├── README.md
├── SPEC.md                              # v2.2 technical & econometric specification
├── requirements.txt                     # 100% free open-source Python stack
├── sql/
│   └── schema.sql                       # SQLite v2.2 WAL schema (11 tables, ex_post_quintile & pit_quintile)
├── src/
│   ├── common.py                        # 26-ticker universe, GICS ETF map, financial guardrail, cleaner
│   ├── 01_ingest_edgar.py               # Phase 1: edgartools ingestion, SGML accepted_at, YTD CFO
│   ├── 02_compute_signals.py            # Phase 2: LM tone, PiT TF-IDF, PiT 5/95 winsorization, QA Gate
│   ├── 03_export_report.py              # Phase 3: 8-tab openpyxl Excel workbook builder
│   └── 04_evaluate_returns.py           # Phase 4: SPY & GICS Sector-ETF returns, Qtr Cross-Sec IC, PIT vs Ex-Post quintiles & charts
├── tests/
│   └── test_audit_sample.py             # 17 unit & audit tests (14 offline CI + 3 @pytest.mark.local_data)
├── outputs/
│   ├── divergence_report.xlsx           # Verified 8-tab Excel workbook (tracked)
│   └── charts/                          # 3 publication-grade matplotlib PNGs (tracked)
├── data/                                # Local SQLite DB & price cache (gitignored)
└── .edgar_cache/                        # Local edgartools / yfinance caches (gitignored)
```

### Run End-to-End Locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export SEC_EDGAR_IDENTITY="Your Name your.email@example.com"

python src/01_ingest_edgar.py            # Phase 1: 26 non-financial Dow 30 backfill -> data/edgar_divergence.db
python src/02_compute_signals.py         # Phase 2: LM + PiT TF-IDF + PiT 5/95 winsorized z-scores + QA Gate
python src/04_evaluate_returns.py        # Phase 4: SPY & GICS Sector-ETF returns + Qtr Cross-Sec IC + PIT/Ex-Post quintiles + charts
python src/03_export_report.py           # Phase 3: 8-tab Excel workbook -> outputs/divergence_report.xlsx
pytest -v                                # Verify all 17 unit & local-data audit tests
pytest -v -m "not local_data"            # Offline CI-mode suite (14 tests, zero network calls / zero data/ required)
```

---

## Honest Methodological Caveats & Limitations

1. **Survivorship & Index-Selection Bias:** The 26-ticker universe consists of the 25 current non-financial Dow 30 constituents (including 2024 additions `AMZN`, `NVDA`, and `SHW`) plus `INTC` (removed Nov 2024). Two other non-financial Dow 30 exits during 2024 (`DOW` and `WBA`) are not backfilled, and membership in the Dow Jones Industrial Average itself introduces strong large-cap winner/survivorship bias. Out-of-sample production backtesting requires a true point-in-time historical constituent universe (e.g., CRSP / Russell 1000 historical membership).
2. **Sample Size, Overlapping Windows & Statistical Power:** Four years of quarterly/annual filings across 26 names yield $N = 362\text{–}387$ pooled filing events (`364` strictly PIT quintile assignments after the 25-filing burn-in) and $Q = 15\text{–}16$ qualifying calendar quarters (`n >= 10`) for Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat) inference. While time-series inference over quarterly cross-sectional ICs explicitly mitigates same-quarter cross-sectional correlation and earnings-season clustering, `Q = 15–16` quarters remains a modest time-series sample (particularly for `+63d` horizons that span roughly one quarter), so marginal $p$-values must be interpreted conservatively.
3. **Mega-Cap Market Efficiency & `8-K` Pre-Release Timing:** Dow 30 stocks are among the most heavily covered equities globally, and companies announce headline EPS/revenue and qualitative commentary via Form `8-K` press releases and earnings calls prior to filing `10-K`/`10-Q` reports — leaving post-filing information discovery concentrated in detailed cash-flow statements and working-capital accruals rather than headline tone. Extending to Russell 2000 / mid-cap issuers is expected to yield stronger textual-drift dispersion.
4. **Issuer-Specific Filing & XBRL Structure Edge Cases:** `IBM` incorporates annual MD&A via Exhibit 13 (causing `5` 10-K `PARTIAL` parses), `INTC` uses cross-reference 10-K formatting (`5` `PARTIAL`), and `213` comparable quarterly filings required deterministic MD&A-only Risk Factor fallback (`MISSING` / `NO_MATERIAL_CHANGE`). All `23` non-baseline skipped comparable rows are explicitly surfaced by the Data QA Gate with zero silent drops.
5. **Lexical Bag-of-Words Trade-Off:** Canonical Loughran-McDonald word counts and unigram TF-IDF deliberately avoid negation heuristics and LLM/transformer inference to preserve 100% determinism and full auditability; subtle contextual nuance or sarcasm is not captured.
6. **No Transaction Costs / Slippage Modeling:** Excess returns measure frictionless close-to-close adjusted returns vs. `SPY` and SPDR GICS Sector ETFs anchored after `acceptance_datetime` (15:30 ET cutoff), without bid-ask spreads, borrow costs (for shorting `Q5_BEARISH`), or portfolio turnover constraints.

---

## References

- **Full Specification:** [`SPEC.md`](SPEC.md)
- **Fama & MacBeth (1973):** *"Risk, Return, and Equilibrium: Empirical Tests"*, Journal of Political Economy, 81(3), 607–636.
- **Sloan (1996):** *"Do Stock Prices Fully Reflect Information in Accruals and Cash Flows about Future Earnings?"*, The Accounting Review, 71(3), 289–315.
- **Loughran & McDonald (2011):** *"When Is a Liability Not a Liability? Textual Analysis, Dictionaries, and 10-Ks"*, Journal of Finance, 66(1), 35–65.
- **Cohen, Malloy & Nguyen (2020):** *"Lazy Prices"*, Journal of Finance, 75(3), 1371–1415.

