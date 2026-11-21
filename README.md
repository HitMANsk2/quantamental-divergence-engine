# quantamental-divergence-engine

**Automated Earnings & Management Tone Divergence Engine for US Equities**

A 100% free, fully deterministic, point-in-time SEC EDGAR quantamental research pipeline comparing XBRL financial fundamentals against MD&A and Risk Factor management tone and disclosure shifts across `10-K` and `10-Q` filings.

> **Project Status:** **Phases 1–3 Complete & Verified** — End-to-end SEC EDGAR ingestion (`data/edgar_divergence.db`), deterministic Loughran-McDonald + point-in-time TF-IDF signal scoring, automated unit/audit tests (`7/7` passing), and a 7-tab Excel workbook ([`outputs/divergence_report.xlsx`](outputs/divergence_report.xlsx)) are implemented and verified on a 5-ticker pilot universe (`AAPL`, `MSFT`, `NVDA`, `JNJ`, `CAT`, filings from `2022-01-01` through `2026-11-04`). Full technical design is documented in [`SPEC.md`](SPEC.md).

---

## Why This Engine Exists

Headline GAAP earnings and management commentary frequently diverge ahead of fundamental inflection points:

- **Bearish Divergence ("Headline Strength, Narrative Caution"):** Strong reported revenue, margins, or earnings paired with rising Loughran-McDonald negative/uncertainty/weak-modal language and heavy structural rewrites in MD&A or Risk Factors.
- **Bullish Divergence ("Headline Weakness, Narrative Stabilization"):** Pressured backward-looking financials paired with improving management tone and stabilizing disclosures.

Every number in this pipeline is computed with **zero black-box ML/LLM models** and **strict point-in-time discipline** so analysts can audit any score back to exact XBRL tags, raw word counts, and top changed TF-IDF terms.

---

## Core Design Principles

1. **100% Free Data Stack (`edgartools` + SEC EDGAR):**
   - Ingests public SEC EDGAR `10-K` and `10-Q` filings via [`edgartools`](https://github.com/dgunning/edgartools) with SEC Fair Access User-Agent compliance (`SEC_EDGAR_IDENTITY`, fallback `"AaryanResearch research@example.com"`) and conservative request pacing.
   - Uses the full 86,486-word Notre Dame SRAF Loughran-McDonald Master Dictionary CSV (checksum-verified via SHA-256; loaded automatically from `pysentiment2` or an explicit `--lexicon-csv`).
2. **Strict Point-in-Time (PiT) Tracking:**
   - Every filing, XBRL fact, tone record, similarity pair, and divergence signal tracks both `period_end_date` and `filing_date` (plus `filing_lag_days`).
   - Restated comparative columns never mutate earlier `filing_date` snapshots; all TF-IDF document frequencies (IDF) and MAD robust cross-sectional z-scores normalize strictly over filings with `filing_date <= current.filing_date`.
3. **YTD-Standardized 10-Q Cash Flows:**
   - SEC `10-Q` cash flow statements report cumulative YTD flows (3M/6M/9M). Phase 1 derives discrete quarterly `operating_cash_flow` and `capex` strictly point-in-time (`Q2 = YTD_Q2 - prior PiT YTD_Q1`; `Q3 = YTD_Q3 - prior PiT YTD_Q2`; plus `Q4 = FY - prior PiT YTD_Q3` audit rows).
4. **Deterministic Loughran-McDonald & PiT TF-IDF Cosine Similarity:**
   - Canonical SRAF word counts across `Negative`, `Positive`, `Uncertainty`, `Litigious`, `Strong_Modal`, `Weak_Modal`, and `Constraining` (strictly honoring `value > 0` active membership so negative-year removed words are excluded; zero stemming).
   - Pair-wise sublinear TF-IDF cosine similarity and Disclosure Drift ($1 - \text{CosineSim}$) strictly against the **prior comparable same-form filing** (`10-K` vs. prior `10-K`; `10-Q` vs. prior-year same-quarter `10-Q`), with MD&A primary and Risk Factors secondary (automatic MD&A-only weight renormalization when `10-Q` Risk Factors are missing or `"no material changes"` boilerplate).
5. **Local SQLite Storage & Multi-Tab Excel Deliverable:**
   - Persists all tables in `data/edgar_divergence.db` (`sql/schema.sql`, WAL mode, foreign keys enforced) and exports a formatted 7-tab workbook to [`outputs/divergence_report.xlsx`](outputs/divergence_report.xlsx).

---

## Verified Pilot Results (2022-01-01 to 2026-11-04)

Executed end-to-end across **5 US mega-cap equities** (`AAPL`, `MSFT`, `NVDA`, `JNJ`, `CAT`):

### Coverage & Pipeline Audit
- **Filings Ingested:** `99` non-amended `10-K` / `10-Q` filings (`99/99` `parse_status = OK`, `0` errors; `20` each for `AAPL`, `MSFT`, `JNJ`, `CAT`, and `19` for `NVDA`).
- **YTD-Standardized Discrete Cash Flows:** `135` discrete quarterly `operating_cash_flow` / `capex` facts derived strictly point-in-time; `0` scored filings missing discrete CFO or operating margin change.
- **Narrative Sections:** `99/99` MD&A sections `OK`; `60` Risk Factors `OK`, `15` `MISSING` (`JNJ` 10-Qs omit Part II Item 1A), `24` `NO_MATERIAL_CHANGE` (`CAT` 10-Qs and earlier `AAPL` 10-Qs).
- **Textual & Signal Totals:** `159` LM-scored sections (`SRAF_LM_LM`, SHA-256 `8fc9dbfc2e66e0c1...`), `173` point-in-time TF-IDF similarity pairs (`YOY_SAME_FORM` + secondary `QOQ_SEQUENTIAL` MD&A), `79` scored comparable signals (`+ 20` initial 2022 baseline-year filings classified `INSUFFICIENT_DATA`).
- **Regime Distribution (All 99 Filings):** `8` `BEARISH_DIVERGENCE`, `5` `BULLISH_DIVERGENCE`, `3` `ALIGNED_STRONG`, `2` `ALIGNED_WEAK`, `61` `NEUTRAL`, `20` `INSUFFICIENT_DATA`.
- **Automated Verification:** `pytest -v tests/test_audit_sample.py` — **`7/7` tests passed** (including strict bit-identical zero-lookahead invariance, SRAF negative-year exclusion, YTD CFO differencing, 10-Q RF fallback, pilot DB audit, and Excel contract validation).

### Latest Comparable Signal per Pilot Ticker (As-Of `2026-11-04`)

| Ticker | Form | Period (`FY FP`) | `period_end_date` | `filing_date` | Rev YoY | Op Margin $\Delta$ | Cash Quality | CFO Basis | MD&A Cosine Sim | RF Fallback | F-Score | T-Score | D-Score ($F-T$) | Regime |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---|---:|---:|---:|---|
| **NVDA** | `10-Q` | `FY2027 Q2` | `2026-07-26` | `2026-08-26` | `+105.9%` | `+5.39pp` | `-11.12%` | `Q2_YTD_DIFF` | `0.632` | No | `+0.66` | `-0.68` | **`+1.34`** | `BEARISH_DIVERGENCE` |
| **AAPL** | `10-K` | `FY2026 FY` | `2026-09-26` | `2026-11-03` | `+15.1%` | `+1.04pp` | `+3.19%` | `FY_DIRECT` | `0.868` | No | `+0.62` | `-0.62` | **`+1.23`** | `BEARISH_DIVERGENCE` |
| **JNJ** | `10-Q` | `FY2026 Q3` | `2026-09-27` | `2026-10-21` | `+5.9%` | `-4.52pp` | `+3.80%` | `Q3_YTD_DIFF` | `0.731` | Yes | `-0.80` | `-1.37` | `+0.57` | `ALIGNED_WEAK` |
| **MSFT** | `10-Q` | `FY2027 Q1` | `2026-09-30` | `2026-10-28` | `+18.8%` | `+0.88pp` | `+2.74%` | `Q1_YTD` | `0.896` | No | `+0.45` | `0.00` | `+0.45` | `NEUTRAL` |
| **CAT** | `10-Q` | `FY2026 Q3` | `2026-09-30` | `2026-11-04` | `+17.3%` | `+3.07pp` | `+1.00%` | `Q3_YTD_DIFF` | `0.900` | Yes | `+0.50` | `+0.81` | `-0.32` | `NEUTRAL` |

### Notable Audited Pilot Signals
- **NVDA `10-Q` FY2027 Q2 (`filing_date = 2026-08-26`, `D = +1.34`, `BEARISH_DIVERGENCE`):** Headline revenue surged `+105.9%` YoY (`$96.2B` quarterly) with `+5.39pp` operating margin expansion, but YTD-differenced discrete Q2 CFO (`$24.1B = $74.4B 6M YTD - $50.3B Q1 YTD`) trailed Q2 Net Income (`$59.7B`), yielding `-11.12%` Sloan cash quality alongside heavy MD&A (`cos = 0.632`) and Risk Factors (`cos = 0.761`) rewrites driven by newly weighted terms (`indebtedness`, `leases`, `refinance`, `guarantees`, `clouds`).
- **AAPL `10-K` FY2026 (`filing_date = 2026-11-03`, `D = +1.23`, `BEARISH_DIVERGENCE`):** Solid top-line (`+15.1%` YoY) and margin expansion (`+1.04pp`) contrasted with a `-0.079` drop in MD&A Net Tone and new Risk Factor disclosures (`ninth`, `supreme`, `bypass`, `deepfake`, `nondeterministic`, `phishing`).
- **Top Historical Bullish Divergence — JNJ `10-Q` FY2026 Q1 (`filing_date = 2026-04-22`, `D = -2.27`, `BULLISH_DIVERGENCE`):** Weak trailing fundamental score (`F = -0.98`) paired with a strong MD&A Net Tone rebound (`+0.239`, `T = +1.29`).

---

## Multi-Tab Excel Workbook (`outputs/divergence_report.xlsx`)

| # | Tab | Contents |
|---:|---|---|
| 1 | `Executive_Summary` | Run metadata, LM SHA-256 checksum, live formula-driven (`COUNTIF`/`AVERAGEIF`) regime summary, latest pilot snapshot, top Bearish/Bullish divergences, and largest MD&A rewrites. |
| 2 | `Divergence_Rankings` | Latest comparable filing per ticker sorted by `divergence_score`, with exact `period_end_date`, `filing_date`, `filing_lag_days`, all pillar/sub-factor metrics, conditional formatting, and clickable SEC EDGAR URLs. |
| 3 | `Fundamentals_Detail` | Full point-in-time XBRL audit table (`$M`), YTD-standardized discrete CFO & `CFO Basis`, YoY shifts, Sloan cash quality, and exact matched/derived US-GAAP XBRL tags. |
| 4 | `Tone_&_LM_Counts` | Raw Loughran-McDonald counts (`Negative`, `Positive`, `Uncertainty`, `Litigious`, `Strong_Modal`, `Weak_Modal`, `Constraining`), proportions, and `NetTone` per filing and section. |
| 5 | `Similarity_&_Drift` | Comparable filing pairs (`YOY_SAME_FORM` & `QOQ_SEQUENTIAL`), PiT corpus doc count, TF-IDF cosine similarity, Disclosure Drift, Jaccard similarity, length delta %, and top added/removed terms with LM category tags. |
| 6 | `Time_Series_History` | Full longitudinal signal matrix across all 99 filings ordered by `(ticker, filing_date DESC)` for pivot tables and historical tracking. |
| 7 | `Methodology_&_Audit` | Embedded scoring formulas, weights, regime rules, JSON run config snapshot, and a full Data Quality & Section Exceptions log. |

---

## Repository Layout & Quick Start

```text
quantamental-divergence-engine/
├── README.md
├── SPEC.md                           # Full technical & quantitative specification
├── requirements.txt                  # Python dependencies (100% free open-source stack)
├── sql/
│   └── schema.sql                    # SQLite point-in-time WAL schema (8 tables)
├── src/
│   ├── common.py                     # DB helpers, SEC identity, deterministic text cleaner
│   ├── 01_ingest_edgar.py            # Phase 1: edgartools 10-K/10-Q ingestion & YTD CFO diffing
│   ├── 02_compute_signals.py         # Phase 2: LM counts, PiT TF-IDF similarity, PiT z-scores
│   └── 03_export_report.py           # Phase 3: 7-tab openpyxl report builder
├── tests/
│   └── test_audit_sample.py          # Unit & live pilot audit tests (7 tests)
├── outputs/
│   └── divergence_report.xlsx        # Verified multi-tab pilot Excel workbook (tracked)
├── data/                             # Local SQLite database (gitignored)
└── .edgar_cache/                     # edgartools local HTTP cache (gitignored)
```

### Run End-to-End Locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Optional: override SEC Fair Access User-Agent (fallback: "AaryanResearch research@example.com")
export SEC_EDGAR_IDENTITY="Your Name your.email@example.com"

# Phase 1: Ingest SEC EDGAR 10-K/10-Q filings into data/edgar_divergence.db
python src/01_ingest_edgar.py --tickers AAPL,MSFT,NVDA,JNJ,CAT --start-date 2022-01-01

# Phase 2: Compute deterministic LM tone, PiT TF-IDF cosine similarity, and divergence signals
python src/02_compute_signals.py

# Phase 3: Export 7-tab Excel workbook to outputs/divergence_report.xlsx
python src/03_export_report.py

# Verify unit & pilot audit tests
pytest -v tests/test_audit_sample.py
```

---

## Known Limitations & Caveats

1. **Pilot Cross-Section Size (5 Tickers):** Point-in-time robust z-scores (`MAD`) are computed strictly within filings observed up to `filing_date <= t` across the 5 pilot mega-caps. Early 2023 observations have smaller normalization pools (`INSUFFICIENT_NORM_SAMPLE` when $n < 5$ or `LOW_CORPUS_IDF` when $D_t < 10$, explicitly flagged in `data_quality_flags_json` and `Methodology_&_Audit`). Expanding to an S&P 100 / S&P 500 universe will stabilize cross-sectional distributions without code changes.
2. **10-Q Risk Factors Sparsity:** Issuers frequently omit `Part II, Item 1A` on `10-Q` filings (`JNJ`) or include short `"no material changes"` boilerplate (`CAT`, earlier `AAPL` `10-Q`s). The engine detects these deterministically (`MISSING` / `NO_MATERIAL_CHANGE`), skips spurious Risk Factor cosine similarity, and renormalizes `tone_score` across MD&A sub-metrics (`RF Fallback? = YES`).
3. **Issuer-Specific US-GAAP Tag Variations:** Where a filer omits standard XBRL totals, Phase 1 applies transparent, audited derivations (`CAT`: `gross_profit = Revenues - CostOfRevenue`; `JNJ`: `operating_income = GrossProfit - SG&A - R&D`, tagged `DERIVED:` in `xbrl_facts` and `Fundamentals_Detail`). Financial institutions (banks/insurers, SIC `6000–6999`) use different statement structures and would require sector-specific tag rules if added later.
4. **Bag-of-Words Lexical Scope (Intentional Trade-Off):** Canonical unadjusted Loughran-McDonald counts and unigram TF-IDF deliberately exclude negation heuristics, LLMs, and neural embeddings to preserve 100% determinism and auditability; nuanced phrasing or sarcasm is not captured.
5. **No Market Prices, Consensus Estimates, or `8-K` Earnings Releases in v1:** The engine is strictly a free SEC EDGAR `10-K`/`10-Q` research layer and does not incorporate forward return backtesting, IBES analyst consensus, or earnings-call transcripts.
6. **Default Lexicon Snapshot:** Out-of-the-box runs load the 86,486-word SRAF Master Dictionary bundled with `pysentiment2` (`LM.csv`, SHA-256 recorded in every run); newer SRAF Master Dictionary CSV releases can be dropped into `data/lexicon/lm_master_dictionary.csv` or passed via `--lexicon-csv`.

---

## References

- **Full Technical Specification:** [`SPEC.md`](SPEC.md)
- **Loughran & McDonald (2011):** *"When Is a Liability Not a Liability? Textual Analysis, Dictionaries, and 10-Ks"*, Journal of Finance, 66(1), 35–65.
- **Cohen, Malloy & Nguyen (2020):** *"Lazy Prices"*, Journal of Finance, 75(3), 1371–1415.
- **Sloan (1996):** *"Do Stock Prices Fully Reflect Information in Accruals and Cash Flows about Future Earnings?"*, The Accounting Review, 71(3), 289–315.
