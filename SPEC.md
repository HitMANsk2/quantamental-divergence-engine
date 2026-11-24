# Technical & Quantitative Specification: Automated Earnings & Management Tone Divergence Engine

**Repository:** `HitMANsk2/quantamental-divergence-engine`  
**Status:** v2.0 Institutional Research Specification (Implemented & Verified)  
**Universe:** 26 Non-Financial Dow 30 US Equities (`AAPL`, `AMGN`, `AMZN`, `BA`, `CAT`, `CRM`, `CSCO`, `CVX`, `DIS`, `HD`, `HON`, `IBM`, `INTC`, `JNJ`, `KO`, `MCD`, `MMM`, `MRK`, `MSFT`, `NKE`, `NVDA`, `PG`, `SHW`, `UNH`, `VZ`, `WMT`), backfilled from `2022-01-01`  
**Explicitly Excluded Financials (5 Dow 30 Members):** `AXP`, `GS`, `JPM`, `TRV`, `V` — excluded due to structurally non-comparable balance-sheet leverage, net-interest-income, and operating-cash-flow accounting (see Section 3.2)  
**Data Cost:** \$0 (100% Free SEC EDGAR via `edgartools` + Open Academic SRAF Lexicon + `yfinance` Adjusted Closes vs. `SPY`)

---

## 1. Executive Summary & Core Thesis

The **Automated Earnings & Management Tone Divergence Engine** is a deterministic, auditable, point-in-time quantamental research pipeline for US equities. It ingests SEC EDGAR `10-K` and `10-Q` filings via `edgartools`, extracts standardized XBRL financial fundamentals alongside narrative disclosures (MD&A and Risk Factors), quantifies management tone and disclosure rewrites using transparent lexical and vector-space statistics, enforces expanding point-in-time winsorization before robust z-scoring, validates signals against strictly look-ahead-free post-filing excess returns vs. `SPY`, stores all intermediate artifacts in SQLite, and produces an institutional-grade 8-tab Excel workbook and publication-ready charts.

### Quantamental Divergence Thesis
Reported GAAP numbers and management narrative frequently diverge at fundamental inflection points:

- **Bearish Divergence ("Headline Strength, Narrative Caution"):** Strong reported earnings, revenue growth, or margin expansion accompanied by rising cautionary/negative/uncertain language in MD&A or Risk Factors and/or heavy textual rewrites relative to the prior comparable filing (grounded in Loughran & McDonald, 2011; Cohen, Malloy & Nguyen, 2020 *"Lazy Prices"*).
- **Bullish Divergence ("Headline Weakness, Narrative Stabilization"):** Depressed or decelerating backward-looking financial metrics accompanied by stabilizing or improving management tone and low adverse disclosure drift.

### Hard Architectural Invariants
1. **100% Free Data Stack:** Exclusively uses free SEC EDGAR public filings via `edgartools`, the freely distributed University of Notre Dame SRAF Loughran-McDonald Master Dictionary CSV, and free daily adjusted closes (`yfinance`) for post-filing empirical return evaluation vs. `SPY`. No paid market data feeds, API keys, or commercial NLP services.
2. **Strict Point-in-Time (PiT) Integrity:** Every filing, XBRL fact, tone score, similarity pair, and divergence signal tracks `period_end_date`, `filing_date`, and exact SEC SGML `acceptance_datetime`. No future information (restated comparative XBRL figures, future corpus IDF document frequencies, future winsorization percentiles, or pre-acceptance intraday prices) may ever leak backward across a filing boundary.
3. **Zero Black-Box ML / LLM Scoring:** Strictly prohibited from using LLMs, neural embeddings, fine-tuned transformers (e.g., FinBERT), or opaque trained classifiers. Every number in the output report must be deterministically reproducible from raw text, XBRL tags, and closed-form mathematical formulas.
4. **Local-First Persistence & Zero Silent Drops:** All metadata, extracted sections, XBRL facts, dictionary counts, similarity pairs, composite scores, post-filing return evaluations, and a full **Data QA Gate Coverage Audit** persist in SQLite (`data/edgar_divergence.db`) with full lineage back to SEC `accession_number`.
5. **Analyst-Ready Deliverables:** Outputs a formatted 8-tab Excel research workbook (`outputs/divergence_report.xlsx`) including an `Empirical_Validation` tab plus publication-grade matplotlib charts (`outputs/charts/*.png`).

---

## 2. System Architecture

```mermaid
flowchart LR
    A["SEC EDGAR (10-K / 10-Q)"] -->|edgartools + Rate Limiter| B["1. Ingestion Layer"]
    B -->|accession_number, filing_date, period_end_date| C[("SQLite Database")]
    B --> D["2a. XBRL Fundamentals Extractor"]
    B --> E["2b. Narrative Section Parser (MD&A, Risk Factors)"]
    D -->|PiT Financial Facts & Q4 Derivation| C
    E -->|Cleaned Prose + SHA-256| C
    F["Pinned SRAF LM Master Dictionary CSV"] --> G["3a. Loughran-McDonald Tone Engine"]
    C --> G
    C --> H["3b. PiT TF-IDF Cosine Similarity Engine"]
    G -->|Raw Counts, Proportions, Tone Deltas| C
    H -->|Cosine Sim, Drift, Top Added/Removed Terms| C
    C --> I["4. Quantamental Divergence Scorer"]
    I -->|F-Score, T-Score, D-Score, Regime| C
    C --> J["5. Multi-Tab Excel Report Builder"]
    J --> K["divergence_report_YYYY-MM-DD.xlsx"]
```

### Pipeline Stages
1. **Ingestion (`ingest`):** Resolves tickers to SEC CIKs, fetches `10-K` and `10-Q` filing metadata via `edgartools`, enforces SEC Fair Access headers and rate limits, and records filings idempotently by `accession_number`.
2. **Extraction (`extract`):**
   - **Structured XBRL:** Extracts core Income Statement, Cash Flow Statement, and Balance Sheet line items tagged with `period_end_date`, `period_start_date`, `filing_date`, and source XBRL concept name.
   - **Narrative Text:** Extracts MD&A and Risk Factors text from `TenK` / `TenQ` filing objects, strips embedded numeric tables and boilerplate HTML artifacts, computes deterministic token counts, and stores cleaned prose + checksums.
3. **Textual Analytics (`analyze-text`):**
   - **Loughran-McDonald Tone Engine:** Tokenizes cleaned narrative sections and computes exact raw word counts and proportions across all LM categories.
   - **TF-IDF Cosine Similarity Engine:** Pairs each filing with its strictly prior comparable filing (`10-K` vs. prior `10-K`; `10-Q` vs. prior-year same-quarter `10-Q`) and computes point-in-time TF-IDF cosine similarity, disclosure drift, Jaccard overlap, and top weighted term additions/removals.
4. **Divergence Scoring (`score`):** Computes quantitative fundamentals momentum ($F$), management tone & disclosure score ($T$), and composite divergence ($D = F - T$) strictly as-of each filing's `filing_date`.
5. **Reporting (`report`):** Generates the multi-tab Excel workbook with summary tables, full rankings, audit trails, longitudinal history, and methodology metadata.

---

## 3. Data Sourcing & `edgartools` Contract

### 3.1 SEC Fair Access Compliance
SEC EDGAR requires an identifying `User-Agent` header in the format `FirstName LastName email@domain.com`.
- Supplied via environment variable `EDGAR_IDENTITY` (validated at startup; pipeline fails fast if missing or placeholder).
- Configured in `edgartools` via `edgar.set_identity(os.environ["EDGAR_IDENTITY"])`.
- **Rate Limiting:** SEC permits at most 10 requests/second. The engine enforces a conservative configurable ceiling (default `<= 8 req/sec`) plus exponential backoff with jitter on HTTP `429` or `5xx` responses.
- **Caching & Idempotency:** Already-ingested `accession_number` records with `parse_status = 'OK'` are skipped on incremental runs unless `--force-refresh` is passed.

### 3.2 Universe, Financial-Sector Exclusions & Amendment Handling
- **v2 Research Universe (26 Non-Financial Dow 30 Constituents, `2022-01-01` onward):**
  - Includes all 25 current non-financial Dow 30 members (`AAPL`, `AMGN`, `AMZN`, `BA`, `CAT`, `CRM`, `CSCO`, `CVX`, `DIS`, `HD`, `HON`, `IBM`, `JNJ`, `KO`, `MCD`, `MMM`, `MRK`, `MSFT`, `NKE`, `NVDA`, `PG`, `SHW`, `UNH`, `VZ`, `WMT`) plus `INTC` (Dow 30 member through Nov 2024 when replaced by `NVDA`, retained across the 2022–2026 backfill window).
  - **Explicitly Excluded Dow 30 Financials / Banks / Insurers (`AXP`, `GS`, `JPM`, `TRV`, `V`):** Excluded by design and enforced via an ingestion guardrail (`EXCLUDED_FINANCIAL_DOW_TICKERS`). Banks, investment banks, P&C insurers, and payment/credit issuers exhibit structurally non-comparable GAAP statements (net interest income instead of gross profit, regulatory balance-sheet assets, and working-capital/loan-book operating cash flows that invalidate Sloan accrual ratios).
  - **Survivorship Note:** `DOW` and `WBA` exited the Dow 30 during 2024 and are not backfilled here; empirical return results explicitly disclose this survivorship caveat.
- **Included Base Forms:** `10-K` (annual) and `10-Q` (quarterly) for US domestic issuers.
- **Amendments (`10-K/A`, `10-Q/A`):**
  - By default (`include_amendments = false`), amendments are excluded from the primary comparable time series because `10-K/A` filings frequently contain only Part III governance disclosures or narrow restatement exhibits rather than full MD&A/Risk Factors.
  - If ingested for completeness in future extensions, amendments MUST be stored as distinct rows (`accession_number`, `is_amendment = 1`, own `filing_date`) and NEVER overwrite the original filing row.
- **Foreign Private Issuers (`20-F`, `6-K`, `40-F`):** Out of scope to maintain strict US-GAAP XBRL and Item 7 / Item 1A comparability.

### 3.3 Section Mapping Across 10-K and 10-Q
`edgartools` parses `10-K` and `10-Q` filings into structured `TenK` and `TenQ` objects whose item numbering differs by form type:

| Canonical `section_type` | Form `10-K` Section | Form `10-Q` Section | Notes |
|---|---|---|---|
| `MDA` | Item 7 (*Management's Discussion and Analysis of Financial Condition and Results of Operations*) | Part I, Item 2 (*Management's Discussion and Analysis...*) | Primary narrative tone & YoY drift section. |
| `RISK_FACTORS` | Item 1A (*Risk Factors*) | Part II, Item 1A (*Risk Factors*) | In `10-Q`, issuers often write *"There have been no material changes from the risk factors previously disclosed in our Form 10-K."* Must trigger `NO_MATERIAL_CHANGE` detection (Section 6.2). |

If `edgartools`'s structured section accessor returns `None` or an empty string, the extractor records `section_status = 'MISSING'` (never silently substitutes the full filing body) and flags the filing in `data_quality_flags`.

---

## 4. Point-in-Time (PiT) & Anti-Lookahead Rules

Strict bitemporal discipline is enforced across all layers of the database and signal engine:

1. **Dual-Date Mandatory Keys:** Every filing stores:
   - `period_end_date` (`YYYY-MM-DD`, ISO-8601): End of the fiscal reporting period (`period_of_report` in EDGAR).
   - `filing_date` (`YYYY-MM-DD`, ISO-8601): Date the SEC received and published the filing.
   - `acceptance_datetime` (ISO-8601 UTC, nullable): Exact EDGAR acceptance timestamp when available.
   - `filing_lag_days`: Integer `julianday(filing_date) - julianday(period_end_date)`.
2. **Knowledge Boundary (`as_of_date`):** Any signal generated for a filing is actionable **strictly on or after `filing_date`** (`as_of_date >= filing_date`). Backtests or historical reports run with `--as-of YYYY-MM-DD` MUST filter every query with `WHERE filing_date <= :as_of_date`.
3. **As-Originally-Reported XBRL Snapshots (No Restatement Backfill):**
   - SEC XBRL filings include comparative columns for prior periods (e.g., a Q1 2026 `10-Q` reports Q1 2026 alongside restated Q1 2025).
   - Each XBRL fact is stored keyed by `(accession_number, metric_name, period_end_date, period_type)` along with that filing's `filing_date`.
   - When evaluating a filing at `filing_date = t`, prior-period fundamentals may be computed either:
     - **As-Reported Basis (Default for Fundamentals Level/History):** Pull prior period values from the prior filing whose `filing_date < t`, preserving exact point-in-time historical figures.
     - **Same-Filing Comparative YoY Basis (Allowed Only at Time $t$):** Computing a YoY growth rate for period $t$ using the comparative prior-year column *reported inside filing $t$ itself* does **not** violate lookahead at time $t$ (both numbers were publicly disclosed together on `filing_date = t`) and avoids spurious jumps from accounting reclassifications (e.g., discontinued operations). However, those comparative values MUST NEVER overwrite historical rows stored at earlier `filing_date < t`. Both `yoy_basis` options are documented; v1 uses same-filing comparative prior period when explicitly present in filing $t$'s XBRL (logged as `COMPARATIVE_IN_FILING`), falling back to the prior point-in-time filing (`PRIOR_PIT_FILING`) when absent.
4. **Point-in-Time Corpus IDF & Cross-Sectional Scaling:**
   - When computing TF-IDF cosine similarity for a filing with `filing_date = t`, document frequencies $\text{df}(w)$ are calculated **exclusively** over documents with `filing_date <= t`.
   - When computing cross-sectional or rolling z-scores / percentiles for filing $t$, distribution statistics (median, MAD, or rank distribution) use **exclusively** filings with `filing_date <= t`.
5. **Strict Prior-Filing Ordering:** A prior comparable filing $p$ matched to current filing $c$ MUST satisfy BOTH:
   - `p.period_end_date < c.period_end_date`
   - `p.filing_date < c.filing_date`

---

## 5. Quantitative Fundamentals Engine (XBRL)

### 5.1 Standardized Metric Extraction & US-GAAP Tag Hierarchy
Because filers use varying US-GAAP taxonomy tags, the extractor resolves each canonical metric deterministically through an ordered priority list of XBRL concepts (recording the exact `xbrl_tag` matched for auditability):

| Canonical `metric_name` | Statement | Period Type | Priority US-GAAP XBRL Tag Fallbacks (Illustrative Ordered List) |
|---|---|---|---|
| `revenue` | Income Statement | Duration | `RevenueFromContractWithCustomerExcludingAssessedTax`, `Revenues`, `SalesRevenueNet`, `RevenueFromContractWithCustomerIncludingAssessedTax` |
| `gross_profit` | Income Statement | Duration | `GrossProfit` (or derived `revenue - cost_of_revenue` if absent and `CostOfGoodsAndServicesSold` / `CostOfRevenue` exists) |
| `operating_income` | Income Statement | Duration | `OperatingIncomeLoss` |
| `net_income` | Income Statement | Duration | `NetIncomeLoss`, `ProfitLoss` |
| `eps_diluted` | Income Statement | Duration | `EarningsPerShareDiluted` |
| `operating_cash_flow` | Cash Flow | Duration | `NetCashProvidedByUsedInOperatingActivities`, `NetCashProvidedByUsedInOperatingActivitiesContinuingOperations` |
| `capex` | Cash Flow | Duration | `PaymentsToAcquirePropertyPlantAndEquipment`, `PaymentsToAcquireProductiveAssets` |
| `total_assets` | Balance Sheet | Instant | `Assets` |
| `total_debt` | Balance Sheet | Instant | `LongTermDebtAndCapitalLeaseObligations` + `ShortTermBorrowings` / `DebtCurrent` (deterministic sum when components exist) |
| `cash_and_equivalents` | Balance Sheet | Instant | `CashAndCashEquivalentsAtCarryingValue` |

*Note on Financial Institutions (SIC 6000–6999):* Banks and insurers often lack standard `GrossProfit` or `OperatingIncomeLoss`. The scorer explicitly handles missing sub-metrics via deterministic weight renormalization and logs `SECTOR_BANK_OR_INSURER` in `data_quality_flags`.

### 5.2 Fiscal Period Normalization & Q4 Derivation
- **`10-Q` Filings:** Extract discrete single-quarter (`~90 days`, i.e., 75–105 calendar days) duration facts for Income Statement metrics (`revenue`, `gross_profit`, `operating_income`, `net_income`, `eps_diluted`). Note that Cash Flow statements in `10-Q` are typically reported **Year-to-Date (YTD)** (3M in Q1, 6M in Q2, 9M in Q3):
  - For Q1: $\text{CFO}_{Q1} = \text{CFO}_{\text{YTD}, Q1}$
  - For Q2: $\text{CFO}_{Q2} = \text{CFO}_{\text{YTD}, Q2} - \text{CFO}_{\text{YTD}, Q1}$ (using prior PiT Q1 filing of the same fiscal year)
  - For Q3: $\text{CFO}_{Q3} = \text{CFO}_{\text{YTD}, Q3} - \text{CFO}_{\text{YTD}, Q2}$ (using prior PiT Q2 filing of the same fiscal year)
- **`10-K` Filings:** Extract full-year (`~365 days`, 340–385 days) duration facts (`DURATION_FY`) for `10-K vs. prior 10-K` annual comparison.
  - Additionally, discrete Q4 flow metrics may be derived deterministically as $X_{Q4} = X_{FY} - X_{\text{YTD}, Q3}$ (strictly using the same fiscal year's prior PiT Q3 `10-Q` filing) and stored with `is_derived = 1`.
  - Primary `10-K` fundamentals growth metrics in v1 are computed on **Full-Year (`FY`) vs. Prior Full-Year (`FY`)** to match the full-year narrative scope of `10-K` Item 7 MD&A.

### 5.3 Core Fundamental Ratios & Deltas
For every filing $i$ paired with its prior comparable period $i-1$ (same quarter prior year for `10-Q`; prior fiscal year for `10-K`):

1. **Revenue Growth YoY ($\Delta \text{Rev}_i$):**
   $$\Delta \text{Rev}_i = \frac{\text{Revenue}_i - \text{Revenue}_{i-1}}{|\text{Revenue}_{i-1}|}$$
   *(Undefined / `NULL` if $\text{Revenue}_{i-1} \le 0$.)*
2. **Operating Margin Change YoY ($\Delta \text{OpM}_i$, in percentage points / bps):**
   $$\text{OpM}_i = \frac{\text{OperatingIncome}_i}{\text{Revenue}_i}, \qquad \Delta \text{OpM}_i = \text{OpM}_i - \text{OpM}_{i-1}$$
3. **Net Income / EPS Improvement ($\Delta \text{NI\_Assets}_i$ or $\Delta \text{EPS}_i$):**
   To avoid division-by-near-zero explosions when prior EPS/Net Income is negative or tiny, earnings momentum is scaled by prior-period Total Assets (change in Return on Assets, $\Delta \text{ROA}$):
   $$\Delta \text{ROA}_i = \frac{\text{NetIncome}_i}{\text{TotalAssets}_i} - \frac{\text{NetIncome}_{i-1}}{\text{TotalAssets}_{i-1}}$$
   *(Raw YoY Diluted EPS growth is also stored and displayed in Excel for analyst reference, with `NULL` when prior EPS $\le 0$.)*
4. **Average-Total-Assets-Scaled Accrual Ratio & Cash Flow Quality (Sloan, 1996):**
   Let $\text{AvgTotalAssets}_i = \frac{1}{2}(A_{i, \text{beg}} + A_{i, \text{end}})$, where $A_{i, \text{beg}}$ is strictly resolved point-in-time from the prior comparative FY-end balance sheet (`10-K`) or immediately preceding PiT quarter's balance sheet (`10-Q`, fallback to same-filing comparative balance sheet):
   $$\text{AccrualRatio}_i = \frac{\text{NetIncome}_i - \text{CFO}_i}{\text{AvgTotalAssets}_i}, \qquad \text{CashQuality}_i = -\text{AccrualRatio}_i = \frac{\text{CFO}_i - \text{NetIncome}_i}{\text{AvgTotalAssets}_i}$$
   Higher `AccrualRatio` signals paper/accrual-heavy earnings with weaker cash backing (enters Fundamentals Pillar with sign `-1.0`). Free Cash Flow Margin $\text{FCF}_i / \text{Revenue}_i$, where $\text{FCF}_i = \text{CFO}_i - |\text{CapEx}_i|$, is also stored for auditability.

---

## 6. Deterministic Narrative Preprocessing & Tone Engine

### 6.1 Text Normalization & Tokenization Rules
To guarantee byte-for-byte determinism across platforms and Python environments:

1. **Table & Boilerplate Removal:**
   - Remove HTML/XBRL tags, CSS/JS blocks, page headers/footers (e.g., standalone page numbers and `"Table of Contents"` anchor lines).
   - Exclude embedded numeric financial tables inside MD&A (HTML `<table>` blocks where numeric character ratio exceeds a fixed threshold, e.g., `> 15%` digits among non-whitespace characters, or tables containing currency/tabular alignment patterns) so financial schedules do not inflate word counts or distort TF-IDF vectors.
2. **Unicode & Case Normalization:**
   - Apply Unicode `NFKC` normalization; replace curly apostrophes/quotes/dashes with ASCII equivalents.
   - Strip standalone numbers and currency symbols.
3. **Deterministic Tokenizer:**
   - Regex pattern: `re.findall(r"[A-Za-z]{2,}", text)`
   - Uppercase tokens (`token.upper()`) for Loughran-McDonald dictionary lookup; lowercase tokens (`token.lower()`) for TF-IDF vectorization.
   - **Zero Stemming / Lemmatization for LM Lookup:** The Loughran-McDonald Master Dictionary explicitly enumerates inflected word forms (e.g., `LOSS`, `LOSSES`, `LOSING`, `LOST`). Stemming MUST NOT be applied prior to LM matching, as doing so corrupts dictionary precision.

### 6.2 Section Completeness & Boilerplate Detection
For each extracted section (`MDA`, `RISK_FACTORS`):
- **`MISSING`:** Section not found or `clean_word_count == 0`.
- **`NO_MATERIAL_CHANGE`:** Applied specifically to `10-Q` `RISK_FACTORS` when `clean_word_count < 150` OR text matches deterministic "no material changes" boilerplate regex (e.g., `no material changes? (?:from|to) the risk factors`). These sections are excluded from `RISK_FACTORS` tone deltas and TF-IDF similarity so they never produce artificial similarity drops.
- **`TOO_SHORT`:** Any `MDA` section with `clean_word_count < 250` or `10-K` `RISK_FACTORS` with `clean_word_count < 250` is flagged `TOO_SHORT` and excluded from composite scoring.
- **`OK`:** Valid section meeting length and extraction checks.

### 6.3 Loughran-McDonald Master Dictionary Contract
- **Source:** Official University of Notre Dame SRAF `Loughran-McDonald_MasterDictionary_*.csv`, pinned locally at `data/lexicon/lm_master_dictionary.csv`.
- **Integrity Verification:** At runtime, compute and verify the file's SHA-256 checksum and record `(lexicon_version, lexicon_sha256)` in `pipeline_runs` and `lm_tone_metrics`.
- **Category Inclusion Rule (Critical SRAF Semantics):**
  In the official SRAF CSV, each sentiment column (`Negative`, `Positive`, `Uncertainty`, `Litigious`, `Strong_Modal`, `Weak_Modal`, `Constraining`, and `Complexity` if present) stores an integer:
  - **`value > 0`:** Word IS an active member of the category (integer equals the year added, e.g., `2009`, `2014`).
  - **`value == 0`:** Word is NOT a member of the category.
  - **`value < 0`:** Word was REMOVED from the category (negative integer equals the removal year, e.g., `-2020`). **MUST be excluded (`value > 0` check only!).**
- **Counted Categories:**
  1. `Negative` ($C_{\text{Neg}}$)
  2. `Positive` ($C_{\text{Pos}}$)
  3. `Uncertainty` ($C_{\text{Unc}}$)
  4. `Litigious` ($C_{\text{Lit}}$)
  5. `Strong_Modal` ($C_{\text{Strong}}$)
  6. `Weak_Modal` ($C_{\text{Weak}}$)
  7. `Constraining` ($C_{\text{Const}}$)
  8. `Complexity` ($C_{\text{Comp}}$, optional diagnostic if column exists in pinned CSV)

### 6.4 Tone Formulas (Per Filing & Section)
Let $N$ be `clean_word_count` for a given `(accession_number, section_type)` with status `OK`, and $C_k$ the exact token count matching LM category $k$:

- **Category Proportion:**
  $$p_k = \frac{C_k}{N}$$
- **Net Tone (LM Polarity Ratio):**
  $$\text{NetTone} = \begin{cases} \dfrac{C_{\text{Pos}} - C_{\text{Neg}}}{C_{\text{Pos}} + C_{\text{Neg}}} & \text{if } C_{\text{Pos}} + C_{\text{Neg}} > 0 \\ 0.0 & \text{otherwise} \end{cases}$$
  Range: $[-1.0, +1.0]$.
- **Normalized Net Sentiment Spread (per total words):**
  $$\text{NetSpread} = \frac{C_{\text{Pos}} - C_{\text{Neg}}}{N}$$
- **Hedging / Caution Density:**
  $$p_{\text{Caution}} = \frac{C_{\text{Unc}} + C_{\text{Weak}}}{N}$$
- **Legal & Financial Constraint Density:**
  $$p_{\text{RiskLex}} = \frac{C_{\text{Lit}} + C_{\text{Const}}}{N}$$
- **Period-over-Period Tone Shifts (vs. Prior Comparable Filing $i-1$):**
  $$\Delta \text{NetTone}_i = \text{NetTone}_i - \text{NetTone}_{i-1}$$
  $$\Delta p_{\text{Neg}, i} = p_{\text{Neg}, i} - p_{\text{Neg}, i-1}$$
  $$\Delta p_{\text{Caution}, i} = p_{\text{Caution}, i} - p_{\text{Caution}, i-1}$$
  $$\Delta p_{\text{RiskLex}, i} = p_{\text{RiskLex}, i} - p_{\text{RiskLex}, i-1}$$

*Design Note on Negation:* v1 deliberately uses canonical unadjusted Loughran-McDonald word counts without heuristic negation-window flips, preserving 100% comparability with the SRAF academic literature and eliminating brittle phrase-parsing heuristics.

---

## 7. TF-IDF Cosine Similarity & Disclosure Drift Engine

Grounded in Cohen, Malloy & Nguyen (2020), *Lazy Prices*, large non-routine edits to MD&A or Risk Factors relative to the prior comparable filing signal material operational, legal, or competitive shifts that markets often underreact to.

### 7.1 Prior Comparable Filing Pairing Rules
Comparing a `10-K` to a `10-Q` is strictly forbidden due to structural differences in boilerplate, length, and required disclosures.

1. **Primary Comparison Basis (`YOY_SAME_FORM`):**
   - For a `10-K` filing $c$: match the immediately preceding `10-K` filing $p$ for the same `cik` satisfying `p.period_end_date < c.period_end_date`, `p.filing_date < c.filing_date`, and `270 <= (c.period_end_date - p.period_end_date) <= 450` calendar days.
   - For a `10-Q` filing $c$: match the prior-year same-fiscal-period `10-Q` filing $p$ for the same `cik` (`p.fiscal_period == c.fiscal_period`, `p.period_end_date < c.period_end_date`, `p.filing_date < c.filing_date`, and `270 <= (c.period_end_date - p.period_end_date) <= 450` calendar days).
   - If a company changed fiscal year-end so exact `fiscal_period` alignment breaks, match the closest prior `10-Q` within `365 +/- 45` calendar days and attach `FISCAL_CALENDAR_SHIFT` to `data_quality_flags`.
2. **Secondary Diagnostic Basis (`QOQ_SEQUENTIAL`, MD&A Only):**
   - Optional sequential comparison for `10-Q` MD&A (`Q2 vs. Q1`, `Q3 vs. Q2`) stored in `similarity_metrics` under `comparison_basis = 'QOQ_SEQUENTIAL'` for analyst inspection in Excel, kept strictly separate from the primary `YOY_SAME_FORM` signal.

### 7.2 Deterministic Point-in-Time TF-IDF Formulation
For each valid comparable section pair $(d_t, d_{t-1})$ with current `filing_date = t` and section type $s \in \{\text{MDA}, \text{RISK\_FACTORS}\}$:

1. **Vocabulary & Stopwords:**
   - Lowercase alphabetic unigrams (`[a-z]{2,}`).
   - Remove a fixed, versioned standard English function-word stopword list (articles, pronouns, prepositions, auxiliary verbs) **explicitly preserving** all Loughran-McDonald sentiment/modal/uncertainty words and domain-relevant negation words (`not`, `no`, `nor`, `without`, `never`, `cannot`).
2. **Sublinear Term Frequency (TF):**
   $$\text{tf}(w, d) = \begin{cases} 1 + \ln(\text{count}(w, d)) & \text{if } \text{count}(w, d) > 0 \\ 0 & \text{otherwise} \end{cases}$$
3. **Point-in-Time Smoothed Inverse Document Frequency (IDF):**
   Let $\mathcal{C}_{t, f, s}$ be the corpus of all ingested sections with status `OK`, matching `form_type` $f$ and `section_type` $s$, and strictly `filing_date <= t`. Let $D_t = |\mathcal{C}_{t, f, s}|$ and $\text{df}_t(w)$ be the number of documents in $\mathcal{C}_{t, f, s}$ containing term $w$:
   $$\text{idf}_t(w) = \ln\left(\frac{1 + D_t}{1 + \text{df}_t(w)}\right) + 1$$
   - Because $\mathcal{C}_{t, f, s}$ uses ONLY documents with `filing_date <= t`, IDF weights contain **zero lookahead bias**.
   - If $D_t < 10$ (e.g., very early history or tiny single-ticker runs), the engine records `LOW_CORPUS_IDF` in `data_quality_flags` and smoothly degrades to smoothed pairwise IDF ($D_t \ge 2$), which remains mathematically well-defined and deterministic.
4. **TF-IDF Vector & Cosine Similarity:**
   $$v_t(w) = \text{tf}(w, d_t) \cdot \text{idf}_t(w), \qquad v_{t-1}(w) = \text{tf}(w, d_{t-1}) \cdot \text{idf}_t(w)$$
   $$\text{CosineSim}(d_t, d_{t-1}) = \frac{\sum_w v_t(w)\, v_{t-1}(w)}{\|v_t\|_2 \, \|v_{t-1}\|_2} \in [0, 1]$$
   *(Note: Both $v_t$ and $v_{t-1}$ are weighted using the exact same point-in-time $\text{idf}_t$ vector so cosine changes reflect pure textual change between $d_{t-1}$ and $d_t$, not IDF drift between dates.)*
5. **Disclosure Drift Score:**
   $$\text{DisclosureDrift}(d_t, d_{t-1}) = 1 - \text{CosineSim}(d_t, d_{t-1}) \in [0, 1]$$
   Higher `DisclosureDrift` indicates larger narrative edits / newly introduced language.

### 7.3 Companion Diagnostics & Term Attribution
For every comparable pair, also compute and store:
- **Jaccard Similarity:** $|V(d_t) \cap V(d_{t-1})| / |V(d_t) \cup V(d_{t-1})|$ over unique filtered unigrams.
- **Section Length Delta (%):** $(N_t - N_{t-1}) / N_{t-1}$.
- **Top-$K$ Term Attribution ($K = 10$):** Let $\hat{v}_t = v_t / \|v_t\|_2$ and $\hat{v}_{t-1} = v_{t-1} / \|v_{t-1}\|_2$. Compute element-wise normalized weight shift $\delta(w) = \hat{v}_t(w) - \hat{v}_{t-1}(w)$:
  - `top_added_terms_json`: Top 10 terms with largest positive $\delta(w)$ (and their LM category tag, if any).
  - `top_removed_terms_json`: Top 10 terms with most negative $\delta(w)$ (and their LM category tag, if any).

This gives portfolio managers and analysts immediate lexical transparency into *exactly what changed* in management's filing narrative.

---

## 8. Composite Quantamental Divergence Scoring

All sub-factors are combined deterministically with zero fitted ML parameters.

### 8.1 Expanding Point-in-Time Winsorization & Robust Normalization (v2)
To combine metrics of different scales (e.g., Revenue YoY %, Margin bps, Accrual Ratio, Tone deltas, Disclosure Drift) without sensitivity to extreme outliers or future data:

For each raw feature $x_i$ evaluated for a filing at `filing_date = t`, let $\mathcal{R}_t$ be the expanding reference pool of all comparable observations in the database with **`filing_date <= t`** (strictly zero future leakage):

1. **Expanding Point-in-Time 5th/95th Winsorization:**
   Compute the empirical 5th and 95th percentiles $q_{0.05}(\mathcal{R}_t)$ and $q_{0.95}(\mathcal{R}_t)$ strictly on $\mathcal{R}_t$. Clip both the reference distribution $\tilde{\mathcal{R}}_t = \text{clip}(\mathcal{R}_t, q_{0.05}, q_{0.95})$ and the target observation $\tilde{x}_i = \text{clip}(x_i, q_{0.05}, q_{0.95})$.
2. **Clipped MAD Robust Z-Score:**
   $$z(x_i) = \text{clip}\left(\frac{\tilde{x}_i - \text{median}(\tilde{\mathcal{R}}_t)}{1.4826 \cdot \text{MAD}(\tilde{\mathcal{R}}_t)},\; -3.0,\; +3.0\right)$$

where $\text{MAD}(\tilde{\mathcal{R}}_t) = \text{median}(|\tilde{x} - \text{median}(\tilde{\mathcal{R}}_t)|)$.
- **Degenerate Scale Fallback:** If $\text{MAD}(\tilde{\mathcal{R}}_t) == 0$, fall back to sample standard deviation $\sigma(\tilde{\mathcal{R}}_t)$; if still $0$ or $|\mathcal{R}_t| < 5$, set $z(x_i) = 0$ and record `INSUFFICIENT_NORM_SAMPLE` in `data_quality_flags`.
- **Missing Sub-Metric Handling:** If a sub-metric is `NULL` (e.g., `10-Q` Risk Factors marked `NO_MATERIAL_CHANGE`), exclude it and deterministically renormalize remaining weights within that pillar so total active weight sums to `1.0` (requiring at least 50% of base pillar weight to be present; otherwise set pillar score to `NULL` and regime to `INSUFFICIENT_DATA`).

### 8.2 Pillar 1: Fundamentals Score ($F_i$)
Measures quantitative earnings and cash-flow health (higher = stronger fundamentals):

| Sub-Metric | Direction | Default Weight ($w_F$) | Rationale |
|---|---|---:|---|
| $\Delta \text{Rev}_i$ (Revenue YoY) | Higher is stronger (`+`) | `0.30` | Top-line demand momentum |
| $\Delta \text{OpM}_i$ (Operating Margin $\Delta$ YoY) | Higher is stronger (`+`) | `0.25` | Operating leverage & pricing power |
| $\Delta \text{ROA}_i$ (Net Income / Assets $\Delta$ YoY) | Higher is stronger (`+`) | `0.25` | Bottom-line profitability change without near-zero EPS blowups |
| $-\text{AccrualRatio}_i$ ($-(\text{NI} - \text{CFO}) / \text{AvgTotalAssets}$) | Lower accruals / higher cash backing is stronger (`-`) | `0.20` | Sloan (1996) Average-Total-Assets-scaled accrual quality check |

$$F_i = \sum_{m \in \mathcal{M}_F} \tilde{w}_{F, m} \cdot z(\text{sign}_m \cdot x_{i, m}) \in [-3.0, +3.0]$$

### 8.3 Pillar 2: Management Tone & Disclosure Stability Score ($T_i$)
Measures narrative optimism, clarity, and disclosure stability (higher = more positive / confident / stable management tone; lower = deteriorating tone and/or heavy adverse rewrites):

| Sub-Metric | Section | Direction | Default Weight ($w_T$) | Rationale |
|---|---|---|---:|---|
| $\Delta \text{NetTone}_i$ | `MDA` | Higher is better (`+`) | `0.30` | Primary shift in management polarity |
| $-\Delta p_{\text{Neg}, i}$ | `MDA` | Lower negativity is better (`-`) | `0.20` | Direct rise in adverse/problem language |
| $-\Delta p_{\text{Caution}, i}$ | `MDA` | Lower uncertainty/weak-modal is better (`-`) | `0.15` | Hedging, visibility loss, cautious guidance |
| $-\text{DisclosureDrift}_i$ | `MDA` | Higher cosine sim / lower drift is better (`-`) | `0.20` | Structural narrative rewrite ("Lazy Prices") |
| $-\Delta p_{\text{Neg}, i}$ & $-\text{DisclosureDrift}_i$ (equal blend) | `RISK_FACTORS` | Lower risk-factor negativity & drift is better (`-`) | `0.15` | New risk additions & legal/operating warnings *(auto-renormalized on `10-Q` when `NO_MATERIAL_CHANGE`)* |

$$T_i = \sum_{m \in \mathcal{M}_T} \tilde{w}_{T, m} \cdot z(\text{sign}_m \cdot x_{i, m}) \in [-3.0, +3.0]$$

### 8.4 Quantamental Divergence Score ($D_i$) & Signal Regimes
$$D_i = F_i - T_i \in [-6.0, +6.0]$$

| Regime (`divergence_regime`) | Deterministic Rule | Analyst Interpretation |
|---|---|---|
| `BEARISH_DIVERGENCE` | $D_i \ge +1.00$ **and** $T_i < 0$ | Reported fundamentals outpace deteriorating or heavily rewritten narrative (**Primary Red-Flag Signal**). |
| `BULLISH_DIVERGENCE` | $D_i \le -1.00$ **and** $T_i > 0$ | Backward-looking financials remain weak while management narrative improves and stabilizes (**Turnaround / Inflection Watch**). |
| `ALIGNED_STRONG` | $|D_i| < 1.00$ **and** $F_i \ge +0.50$ **and** $T_i \ge +0.50$ | Strong quantitative results confirmed by positive, stable commentary. |
| `ALIGNED_WEAK` | $|D_i| < 1.00$ **and** $F_i \le -0.50$ **and** $T_i \le -0.50$ | Weak quantitative results mirrored by cautionary management language. |
| `NEUTRAL` | Valid $F_i, T_i$ not matching above thresholds | Balanced fundamentals and tone without material divergence. |
| `INSUFFICIENT_DATA` | Either $F_i$ or $T_i$ is `NULL` (e.g., first filing without prior comparable pair) | Retained in database & audit tabs; excluded from top divergence rankings. |

All weights and thresholds are centralized in a versioned configuration file (`config/default.toml`) and written into `pipeline_runs` and the Excel `Methodology_&_Audit` tab on every run.

---

## 9. SQLite Storage Schema

- **Engine:** SQLite 3 (`PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;`).
- **Default Path:** `data/quantamental.sqlite`.

```sql
-- 1. Tracked US Equity Issuers
CREATE TABLE IF NOT EXISTS companies (
    cik                 TEXT PRIMARY KEY,          -- Zero-padded 10-digit SEC CIK (e.g., '0000320193')
    ticker              TEXT NOT NULL,
    company_name        TEXT NOT NULL,
    sic                 TEXT,
    sic_description     TEXT,
    fiscal_year_end     TEXT,                      -- MMDD format (e.g., '0930')
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_companies_ticker ON companies(ticker);

-- 2. SEC Filings (Point-in-Time Registry)
CREATE TABLE IF NOT EXISTS filings (
    accession_number    TEXT PRIMARY KEY,          -- Canonical SEC accession ID (e.g., '0000320193-25-000079')
    cik                 TEXT NOT NULL REFERENCES companies(cik),
    form_type           TEXT NOT NULL CHECK (form_type IN ('10-K', '10-Q', '10-K/A', '10-Q/A')),
    is_amendment        INTEGER NOT NULL DEFAULT 0 CHECK (is_amendment IN (0, 1)),
    period_end_date     TEXT NOT NULL,             -- ISO-8601 YYYY-MM-DD (fiscal period end)
    filing_date         TEXT NOT NULL,             -- ISO-8601 YYYY-MM-DD (public availability date)
    acceptance_datetime TEXT,                      -- ISO-8601 UTC timestamp if available
    fiscal_year         INTEGER NOT NULL,
    fiscal_period       TEXT NOT NULL CHECK (fiscal_period IN ('Q1', 'Q2', 'Q3', 'Q4', 'FY')),
    filing_lag_days     INTEGER NOT NULL,
    edgar_url           TEXT,
    parse_status        TEXT NOT NULL CHECK (parse_status IN ('PENDING', 'OK', 'PARTIAL', 'ERROR')),
    error_message       TEXT,
    ingested_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_filings_cik_form_pit
    ON filings(cik, form_type, filing_date, period_end_date);
CREATE INDEX IF NOT EXISTS idx_filings_filing_date
    ON filings(filing_date);

-- 3. Extracted Narrative Sections
CREATE TABLE IF NOT EXISTS filing_sections (
    section_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    accession_number    TEXT NOT NULL REFERENCES filings(accession_number) ON DELETE CASCADE,
    section_type        TEXT NOT NULL CHECK (section_type IN ('MDA', 'RISK_FACTORS')),
    item_code           TEXT,                      -- e.g., 'Item 7', 'Part I Item 2', 'Item 1A'
    section_status      TEXT NOT NULL CHECK (section_status IN ('OK', 'NO_MATERIAL_CHANGE', 'TOO_SHORT', 'MISSING')),
    raw_char_count      INTEGER NOT NULL DEFAULT 0,
    clean_word_count    INTEGER NOT NULL DEFAULT 0,
    text_sha256         TEXT,
    clean_text          TEXT,                      -- Normalized prose with numeric tables stripped
    extracted_at        TEXT NOT NULL,
    UNIQUE(accession_number, section_type)
);

CREATE INDEX IF NOT EXISTS idx_sections_type_status
    ON filing_sections(section_type, section_status);

-- 4. Point-in-Time XBRL Financial Facts
CREATE TABLE IF NOT EXISTS xbrl_facts (
    fact_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    accession_number    TEXT NOT NULL REFERENCES filings(accession_number) ON DELETE CASCADE,
    cik                 TEXT NOT NULL REFERENCES companies(cik),
    filing_date         TEXT NOT NULL,             -- Copied from filings for fast PiT queries
    period_start_date   TEXT,                      -- NULL for INSTANT balance-sheet items
    period_end_date     TEXT NOT NULL,
    period_type         TEXT NOT NULL CHECK (period_type IN ('DURATION_Q', 'DURATION_YTD', 'DURATION_FY', 'INSTANT')),
    metric_name         TEXT NOT NULL,
    xbrl_tag            TEXT NOT NULL,
    value               REAL NOT NULL,
    unit                TEXT NOT NULL,             -- e.g., 'USD', 'USD/shares'
    is_comparative      INTEGER NOT NULL DEFAULT 0 CHECK (is_comparative IN (0, 1)),
    is_derived          INTEGER NOT NULL DEFAULT 0 CHECK (is_derived IN (0, 1)),
    UNIQUE(accession_number, metric_name, period_end_date, period_type)
);

CREATE INDEX IF NOT EXISTS idx_xbrl_cik_metric_pit
    ON xbrl_facts(cik, metric_name, filing_date, period_end_date);

-- 5. Deterministic Loughran-McDonald Tone Counts
CREATE TABLE IF NOT EXISTS lm_tone_metrics (
    accession_number    TEXT NOT NULL REFERENCES filings(accession_number) ON DELETE CASCADE,
    section_type        TEXT NOT NULL CHECK (section_type IN ('MDA', 'RISK_FACTORS')),
    lexicon_version     TEXT NOT NULL,
    lexicon_sha256      TEXT NOT NULL,
    total_words         INTEGER NOT NULL,
    lm_matched_words    INTEGER NOT NULL,
    neg_count           INTEGER NOT NULL,
    pos_count           INTEGER NOT NULL,
    unc_count           INTEGER NOT NULL,
    lit_count           INTEGER NOT NULL,
    strong_modal_count  INTEGER NOT NULL,
    weak_modal_count    INTEGER NOT NULL,
    constraining_count  INTEGER NOT NULL,
    complexity_count    INTEGER,
    net_tone            REAL NOT NULL,
    net_spread          REAL NOT NULL,
    neg_pct             REAL NOT NULL,
    pos_pct             REAL NOT NULL,
    unc_pct             REAL NOT NULL,
    lit_pct             REAL NOT NULL,
    strong_modal_pct    REAL NOT NULL,
    weak_modal_pct      REAL NOT NULL,
    constraining_pct    REAL NOT NULL,
    caution_pct         REAL NOT NULL,             -- (unc + weak_modal) / total_words
    risk_lex_pct        REAL NOT NULL,             -- (lit + constraining) / total_words
    computed_at         TEXT NOT NULL,
    PRIMARY KEY (accession_number, section_type)
);

-- 6. Point-in-Time TF-IDF Cosine Similarity & Disclosure Drift
CREATE TABLE IF NOT EXISTS similarity_metrics (
    accession_number        TEXT NOT NULL REFERENCES filings(accession_number) ON DELETE CASCADE,
    prior_accession_number  TEXT NOT NULL REFERENCES filings(accession_number),
    section_type            TEXT NOT NULL CHECK (section_type IN ('MDA', 'RISK_FACTORS')),
    comparison_basis        TEXT NOT NULL CHECK (comparison_basis IN ('YOY_SAME_FORM', 'QOQ_SEQUENTIAL')),
    corpus_cutoff_date      TEXT NOT NULL,         -- Always == current filing_date
    corpus_doc_count        INTEGER NOT NULL,
    tfidf_cosine_sim        REAL NOT NULL,
    disclosure_drift        REAL NOT NULL,         -- 1.0 - tfidf_cosine_sim
    jaccard_sim             REAL NOT NULL,
    word_count_delta_pct    REAL,
    top_added_terms_json    TEXT NOT NULL,         -- JSON list of {term, delta_weight, lm_categories}
    top_removed_terms_json  TEXT NOT NULL,         -- JSON list of {term, delta_weight, lm_categories}
    computed_at             TEXT NOT NULL,
    PRIMARY KEY (accession_number, section_type, comparison_basis)
);

CREATE INDEX IF NOT EXISTS idx_similarity_prior
    ON similarity_metrics(prior_accession_number);

-- 7. Pipeline Execution & Reproducibility Audit Log
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id                  TEXT PRIMARY KEY,
    started_at              TEXT NOT NULL,
    completed_at            TEXT,
    status                  TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    as_of_date              TEXT NOT NULL,
    universe_json           TEXT NOT NULL,
    lexicon_version         TEXT NOT NULL,
    lexicon_sha256          TEXT NOT NULL,
    config_json             TEXT NOT NULL,
    filings_ingested        INTEGER NOT NULL DEFAULT 0,
    signals_computed        INTEGER NOT NULL DEFAULT 0,
    notes                   TEXT
);

-- 8. Composite Quantamental Divergence Signals
CREATE TABLE IF NOT EXISTS divergence_signals (
    signal_id               INTEGER PRIMARY KEY AUTOINCREMENT,
    accession_number        TEXT NOT NULL REFERENCES filings(accession_number) ON DELETE CASCADE,
    prior_accession_number  TEXT REFERENCES filings(accession_number),
    cik                     TEXT NOT NULL REFERENCES companies(cik),
    ticker                  TEXT NOT NULL,
    form_type               TEXT NOT NULL,
    period_end_date         TEXT NOT NULL,
    filing_date             TEXT NOT NULL,
    as_of_cutoff_date       TEXT NOT NULL,
    yoy_basis               TEXT,                  -- 'COMPARATIVE_IN_FILING' or 'PRIOR_PIT_FILING'
    rev_yoy                 REAL,
    op_margin_delta         REAL,
    roa_delta               REAL,
    eps_yoy                 REAL,
    cash_quality            REAL,
    fcf_margin              REAL,
    mda_net_tone_delta      REAL,
    mda_neg_pct_delta       REAL,
    mda_caution_pct_delta   REAL,
    mda_tfidf_cosine_sim    REAL,
    mda_disclosure_drift    REAL,
    rf_neg_pct_delta        REAL,
    rf_tfidf_cosine_sim     REAL,
    rf_disclosure_drift     REAL,
    fundamentals_score      REAL,
    tone_score              REAL,
    divergence_score        REAL,
    divergence_regime       TEXT NOT NULL,
    data_quality_flags_json TEXT NOT NULL DEFAULT '[]',
    run_id                  TEXT NOT NULL REFERENCES pipeline_runs(run_id),
    computed_at             TEXT NOT NULL,
    UNIQUE(accession_number, as_of_cutoff_date)
);

CREATE INDEX IF NOT EXISTS idx_signals_pit_regime
    ON divergence_signals(filing_date, divergence_regime, divergence_score);
```

---

## 10. Multi-Tab Excel Report Specification

Generated deterministically via `openpyxl` (no manual formatting required) at `reports/divergence_report_<as_of_date>.xlsx`.

### 10.1 Workbook Formatting Standards
- **Typography & Palette:** Clean sans-serif (`Calibri` or `Arial`, 10pt body, 11pt bold dark-navy header fill `#1B365D` with white text, subtle zebra striping `#F7F9FC`).
- **Usability:** Freeze panes on header rows (and Ticker/Company columns on wide sheets), Excel AutoFilters enabled on every data table, auto-fitted column widths with sensible max-wrap caps.
- **Number Formatting:**
  - Dates: `yyyy-mm-dd`
  - Percentages / YoY growth: `0.0%` (tone rates in `0.00%` or bps `+0;-0;0`)
  - Scores / Z-Scores / Cosine Sim: `0.00` (Divergence signed `+0.00;-0.00;0.00`)
  - Dollar figures: `$#,##0.0` (explicitly labeled in `$M`)
  - Word counts: `#,##0`
- **Conditional Formatting:**
  - `divergence_regime`: Red fill/dark-red text for `BEARISH_DIVERGENCE`; green fill/dark-green text for `BULLISH_DIVERGENCE`; muted blue/gray for aligned/neutral regimes.
  - 3-color diverging scale on `divergence_score`, `fundamentals_score`, `tone_score`, and red intensity scale on `disclosure_drift`.
- **Dynamic Excel Formulas:** Summary counts and cross-tab KPI aggregations on `Executive_Summary` use live Excel formulas (`COUNTIF`, `AVERAGEIF`, `MAX`, `MIN`) referencing `Divergence_Rankings` so the workbook stays verifiable in Excel.

### 10.2 Worksheet Layout (7 Tabs)

| # | Tab Name | Granularity | Purpose & Key Columns |
|---:|---|---|---|
| 1 | `Executive_Summary` | Run-level + Top-10 tables | Run metadata (`as_of_date`, universe count, filings parsed, LM dictionary version & SHA-256, zero-ML attestation), KPI breakdown by `divergence_regime` (formula-driven), **Top Bearish Divergences** table, **Top Bullish Divergences** table, and **Largest Disclosure Rewrites (Lowest TF-IDF Cosine Sim)**. |
| 2 | `Divergence_Rankings` | 1 row per ticker (latest comparable filing $\le$ `as_of_date`) | Primary screening sheet sorted by `divergence_score` descending: `ticker`, `company_name`, `cik`, `form_type`, `period_end_date`, `filing_date`, `filing_lag_days`, `fundamentals_score`, `tone_score`, `divergence_score`, `divergence_regime`, `rev_yoy`, `op_margin_delta`, `roa_delta`, `cash_quality`, `mda_net_tone_delta`, `mda_neg_pct_delta`, `mda_tfidf_cosine_sim`, `rf_tfidf_cosine_sim`, `data_quality_flags`, `edgar_url` (clickable hyperlink). |
| 3 | `Fundamentals_Detail` | 1 row per filing | Full point-in-time XBRL audit sheet: `ticker`, `accession_number`, `form_type`, `period_end_date`, `filing_date`, `yoy_basis`, Revenue (`$M`), Gross Profit (`$M`), Operating Income (`$M`), Net Income (`$M`), Diluted EPS, Operating Cash Flow (`$M`), CapEx (`$M`), Free Cash Flow (`$M`), Total Assets (`$M`), all YoY deltas, Cash Quality, and source XBRL tag trace. |
| 4 | `Tone_&_LM_Counts` | 1 row per `(filing, section_type)` | Full Loughran-McDonald transparency sheet: `ticker`, `accession_number`, `form_type`, `period_end_date`, `filing_date`, `section_type`, `section_status`, `total_words`, `lm_matched_words`, raw counts (`neg`, `pos`, `unc`, `lit`, `strong_modal`, `weak_modal`, `constraining`), proportions (`%`), `net_tone`, prior comparable `net_tone`, and exact period-over-period deltas. |
| 5 | `Similarity_&_Drift` | 1 row per comparable filing pair & section | Disclosure change drill-down: `ticker`, `section_type`, `comparison_basis`, current vs. prior `accession_number`, `period_end_date`, `filing_date`, `corpus_doc_count`, `tfidf_cosine_sim`, `disclosure_drift`, `jaccard_sim`, `word_count_delta_pct`, human-readable **Top 10 Added Terms** (with LM flags), and **Top 10 Removed Terms**. |
| 6 | `Time_Series_History` | All historical scored filings across universe | Longitudinal panel sorted by `(ticker, filing_date)` for pivot tables and historical charting of `fundamentals_score`, `tone_score`, `divergence_score`, `mda_net_tone`, and `mda_tfidf_cosine_sim` across multiple quarters/years. |
| 7 | `Methodology_&_Audit` | Reference & Audit Logs | Embedded documentation of all formulas, active pillar weights, regime thresholds, LM Master Dictionary version & SHA-256, `pipeline_runs` log, and an explicit **Data Quality & Exceptions Table** listing any filings with `MISSING`, `TOO_SHORT`, `NO_MATERIAL_CHANGE`, `LOW_CORPUS_IDF`, or `ERROR` statuses. |

---

## 11. Planned Repository Structure & CLI Interface

```text
quantamental-divergence-engine/
├── README.md
├── SPEC.md
├── pyproject.toml
├── config/
│   └── default.toml                  # Universe, weights, thresholds, SEC rate limits
├── data/
│   ├── lexicon/
│   │   └── lm_master_dictionary.csv  # Pinned SRAF Loughran-McDonald CSV (+ checksum)
│   └── quantamental.sqlite           # Local SQLite store (gitignored)
├── reports/                          # Generated Excel workbooks (gitignored)
├── src/
│   └── qde/
│       ├── __init__.py
│       ├── cli.py                    # Typer / Click CLI entrypoint
│       ├── config.py                 # Typed config loader & validation
│       ├── db/
│       │   ├── schema.py             # SQLite DDL & connection management
│       │   └── repository.py         # Point-in-time read/write queries
│       ├── ingest/
│       │   ├── edgar_client.py       # edgartools wrapper, identity & rate limiter
│       │   ├── xbrl_extractor.py     # US-GAAP tag hierarchy & Q4/YTD derivation
│       │   └── section_parser.py     # 10-K/10-Q MD&A & Risk Factor cleaner
│       ├── nlp/
│       │   ├── tokenizer.py          # Deterministic regex & table stripper
│       │   ├── loughran_mcdonald.py  # SRAF CSV loader & word counter
│       │   └── tfidf_similarity.py   # PiT TF-IDF cosine similarity & term attribution
│       ├── signals/
│       │   ├── fundamentals.py       # Fundamental ratios & PiT normalization
│       │   └── divergence.py         # F-Score, T-Score, D-Score & regime classifier
│       └── reporting/
│           └── excel_builder.py      # 7-tab openpyxl report generator
└── tests/
    ├── test_pit_integrity.py         # Zero-lookahead & restatement isolation tests
    ├── test_lm_dictionary.py         # SRAF positive/zero/negative-year parsing tests
    ├── test_tfidf_similarity.py      # PiT IDF cutoff, identical-doc=1.0, drift tests
    ├── test_xbrl_derivation.py       # YTD->discrete Q2/Q3 & FY->Q4 derivation tests
    ├── test_divergence_scoring.py    # Robust z-score, missing-weight renorm, regimes
    └── test_excel_report.py          # Sheet names, headers, formulas, formatting tests
```

### Planned CLI Commands
```bash
# 1. Ingest filings & extract XBRL + narrative sections for configured tickers
qde ingest --tickers AAPL,MSFT,NVDA,JPM --years 4

# 2. Run Loughran-McDonald word counts & PiT TF-IDF cosine similarity
qde analyze-text --as-of 2026-11-21

# 3. Compute point-in-time Fundamentals, Tone, and Divergence scores
qde score --as-of 2026-11-21

# 4. Generate the multi-tab Excel workbook
qde report --as-of 2026-11-21 --output reports/divergence_report_2026-11-21.xlsx

# End-to-end single command
qde run --config config/default.toml --as-of 2026-11-21
```

---

## 12. Edge Cases, Failure Modes & Safeguards

| Edge Case | Risk | Deterministic Safeguard |
|---|---|---|
| **10-Q Risk Factors Boilerplate** | `"No material changes"` yields tiny token count and fake 0.05 cosine similarity vs. prior filing. | Detect `< 150` words or boilerplate regex -> set `NO_MATERIAL_CHANGE`, skip RF similarity, renormalize Tone Score weights across MD&A sub-metrics. |
| **Restated Comparative XBRL Numbers** | Later filing silently mutates historical financials, introducing lookahead bias. | Facts keyed by `(accession_number, metric_name, period_end_date, period_type)` with `filing_date`. Prior rows are immutable; `as_of_date` filters strictly on `filing_date <= as_of_date`. |
| **Non-Calendar Fiscal Years / 52-53 Week Calendars** | Strict `365`-day matching fails (e.g., Apple, Walmart, Nvidia). | Match `10-Q` pairs by `(cik, form_type, fiscal_period)` within `270..450` day window; log `FISCAL_CALENDAR_SHIFT` on calendar realignments. |
| **Negative / Near-Zero Prior EPS or Net Income** | Percentage YoY earnings growth explodes to `+/-10,000%`. | Primary earnings sub-metric uses $\Delta \text{ROA}$ (Net Income / Total Assets); raw EPS YoY set `NULL` when prior EPS $\le 0$; all z-scores clipped to $[-3.0, +3.0]$. |
| **Embedded Financial Tables Inside MD&A** | Dollar amounts and table labels distort word counts and TF-IDF vectors. | Strip numeric HTML tables prior to tokenization and verify minimum prose token threshold (`>= 250` words). |
| **Ticker Changes / Mergers** | Ticker-only primary key breaks historical continuity. | SEC zero-padded 10-digit `cik` is the canonical entity primary key across all tables; `ticker` is an attribute. |
| **SRAF Dictionary Removed Words** | Treating any non-zero CSV value as positive erroneously includes removed words (negative years like `-2020`). | Strict `int(val) > 0` membership filter covered by unit tests. |
| **SEC EDGAR Throttling / Outages** | HTTP 429 or transient 503 aborts multi-ticker batch ingestion. | Rate limiter (`<= 8 req/sec`), exponential backoff retries, per-filing `parse_status` checkpointing so reruns resume cleanly. |

---

## 13. Verification & Acceptance Criteria (For Implementation Phase)

Before any implementation milestone is accepted, automated tests (`pytest`) MUST verify:
1. **Zero-Lookahead Invariance Test:** Computing scores as-of `T1` on a database containing filings up to `T1` MUST yield **bit-identical** `lm_tone_metrics`, `similarity_metrics` (including IDF weights), and `divergence_signals` as computing scores as-of `T1` on a database that also contains future filings at `T2 > T1`.
2. **Determinism Test:** Running the full pipeline twice on the same SQLite snapshot and pinned LM CSV produces identical numeric outputs across all tables and identical cell values in the generated `.xlsx`.
3. **Lexicon Integrity Test:** Confirms words with `value > 0` are included, `value == 0` excluded, and `value < 0` (removed words) excluded; confirms SHA-256 mismatch raises an explicit error.
4. **TF-IDF Mathematical Invariants:** Identical documents return `cosine_sim == 1.0` (`disclosure_drift == 0.0`); disjoint vocabularies return `0.0` (`disclosure_drift == 1.0`); `10-K` is never paired with `10-Q`.
5. **XBRL Cash Flow & Q4 Derivation Test:** Verifies YTD-to-discrete quarterly CFO differencing for Q2/Q3 and verifies comparative XBRL facts never overwrite earlier `filing_date` snapshots.
6. **Excel Workbook Contract Test:** Loads generated `.xlsx` with `openpyxl` and asserts all 7 required worksheets exist, required headers match schema, freeze panes and AutoFilters are active, summary sheet contains valid Excel formulas, and zero `#REF!`, `#DIV/0!`, or `#NAME?` error strings are written.

---

## 14. Explicit Non-Goals (Scope Boundaries)

- **No LLMs, FinBERT, Neural Embeddings, or Trained ML Models:** Explicitly prohibited to preserve 100% determinism, zero inference cost, and full auditability.
- **No Paid Market Data / Consensus Feeds:** Commercial terminals, IBES analyst consensus estimates, and earnings-call transcripts are excluded (100% free SEC EDGAR + `yfinance` daily adjusted closes only).
- **No Automated Trade Execution or Portfolio Optimization:** This is a quantamental research and empirical validation engine, not an order management or execution system.
- **No Financial Institutions (Banks / Insurers / Credit Networks):** `AXP`, `GS`, `JPM`, `TRV`, and `V` are explicitly excluded from the Dow 30 universe due to non-comparable GAAP statement structures.
- **No `8-K` Press Release / `20-F` Foreign Filer Ingestion:** Deferred to future extensions.

---

## 15. v2 Institutional Extensions: Data QA Gate & Post-Filing Return Evaluation

### 15.1 Data QA Gate (Zero Silent Drops)
After Phase 2 scoring, the pipeline computes, prints, and persists (`qa_coverage_audit` table + Excel `Methodology_&_Audit` tab) a full per-ticker and universe-wide coverage audit reporting:
- Filings discovered vs. ingested (`OK`, `PARTIAL`, `ERROR`).
- XBRL completeness % across `revenue`, `operating_income`, `net_income`, discrete `operating_cash_flow`, `total_assets`, and `accrual_ratio`.
- MD&A parse % (`OK` / total) and Risk Factors status breakdown (`OK`, `MISSING`, `NO_MATERIAL_CHANGE`, `TOO_SHORT`, and `RF Fallback` signal count).
- Signal scoring breakdown (`Scored`, `Baseline Unscored` for initial year-1 filings, and explicit enumeration of any non-baseline skipped rows — zero silent drops).

### 15.2 Post-Filing Market Reaction Test & v2.2 Econometric Validation (`src/04_evaluate_returns.py`)
Evaluates signal efficacy using free `yfinance` split- and dividend-adjusted daily closes benchmarked against **both `SPY` and official SPDR GICS Sector ETFs** across forward trading-day horizons $k \in \{+5, +21, +63\}$:
- **Zero-Leakage Entry Anchor (US/Eastern NYSE Calendar):**
  - Every filing stores its exact SEC SGML `acceptance_datetime` (`edgartools` `filing.accepted_at`), converted to `America/New_York`.
  - If accepted on a trading day **strictly before `15:30 ET`** (30-minute pre-close execution buffer), entry is anchored at **that trading day's `16:00 ET` close** — strictly after `acceptance_datetime`, so no pre-filing or same-day intraday return is captured.
  - If accepted at or after `15:30 ET` (near-close / after-hours), on a weekend/holiday, or if `acceptance_datetime` is missing, entry is anchored at the **next trading day's `16:00 ET` close** (`entry_date > acceptance_et.date()`).
- **GICS Sector-ETF Benchmarking (v2.1+, Fail-Loud Mapping):**
  - Every ticker in the 26-name non-financial Dow universe is strictly mapped to its SPDR GICS Sector ETF (raising `ValueError` if any ticker is unmapped): `XLK` (`AAPL`, `CRM`, `CSCO`, `IBM`, `INTC`, `MSFT`, `NVDA`), `XLV` (`AMGN`, `JNJ`, `MRK`, `UNH`), `XLI` (`BA`, `CAT`, `HON`, `MMM`), `XLY` (`AMZN`, `HD`, `MCD`, `NKE`), `XLP` (`KO`, `PG`, `WMT`), `XLC` (`DIS`, `VZ`), `XLE` (`CVX`), and `XLB` (`SHW`).
  - Both benchmarks use the exact same zero-leakage entry/exit closes ($t_0, t_0 + k$):
    $$\text{ExcessReturn}^{\text{SPY}}_{i, k} = \left(\frac{P^{\text{adj}}_{i, t_0 + k}}{P^{\text{adj}}_{i, t_0}} - 1\right) - \left(\frac{P^{\text{adj}}_{\text{SPY}, t_0 + k}}{P^{\text{adj}}_{\text{SPY}, t_0}} - 1\right), \qquad \text{ExcessReturn}^{\text{SecETF}}_{i, k} = \left(\frac{P^{\text{adj}}_{i, t_0 + k}}{P^{\text{adj}}_{i, t_0}} - 1\right) - \left(\frac{P^{\text{adj}}_{\text{ETF}(i), t_0 + k}}{P^{\text{adj}}_{\text{ETF}(i), t_0}} - 1\right)$$
- **Pooled & Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat) (v2.2):**
  - **Pooled Rank IC:** Spearman $\rho_s$, $t = \rho_s \sqrt{(N-2)/(1-\rho_s^2)}$, and two-sided $p$-value for `divergence_score`, `fundamentals_score`, `tone_score`, `accrual_ratio`, and `mda_disclosure_drift` against both `SPY` and `Sector-ETF` excess returns.
  - **Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat):** Scored filings are grouped by calendar filing quarter (`YYYY-Q#`), cross-sectional Spearman Rank IC $\rho_q$ is computed in each quarter with $n_q \ge 10$ non-null observations, and inference is performed over the $Q$ quarterly time-series observations:
    $$\overline{\rho} = \frac{1}{Q}\sum_{q=1}^{Q}\rho_q, \qquad t_{\text{TS}} = \frac{\overline{\rho}}{s_{\rho} / \sqrt{Q}} \sim t_{Q-1}$$
    reporting $\overline{\rho}$, $t_{\text{TS}}$, two-sided $p$-value, qualifying quarters $Q$, and expected-sign quarterly hit rate (`%` of quarters matching theoretical factor sign). This uses Fama-MacBeth-style time-series inference on quarterly cross-sectional Spearman Rank ICs to address earnings-season clustering—not a multivariate Fama-MacBeth (1973) cross-sectional OLS regression.
- **Ex-Post Descriptive vs. Strictly Point-in-Time Quintiles (v2.2):**
  - **`ex_post_quintile` (Descriptive Cross-Sectional Sort Only — Non-Tradable):** Full-sample `pd.qcut` quintile sort on ascending $D = F - T$ (`Q1_BULLISH` [lowest $D$; $T > F$] $\to$ `Q5_BEARISH` [highest $D$; $F > T$]), reported strictly as a descriptive summary alongside deterministic signal regimes and `Q1_BULLISH - Q5_BEARISH` Welch two-sample $t$-test spreads across both `SPY` and `Sector-ETF` benchmarks.
  - **`pit_quintile` (Strictly Point-in-Time Expanding Sort):** Computed for each filing using empirical 20th/40th/60th/80th percentile cutoffs over scored filings with **strictly earlier `acceptance_datetime`** (`ts_prior < ts_curr`, canonicalized to UTC). After an initial burn-in of **25 filings** (earlier filings marked `NULL`), `pit_quintile` buckets and `Q1_BULLISH - Q5_BEARISH` Welch spreads are reported alongside `ex_post_quintile` in `Empirical_Validation` and `README.md`. A deliberate future-data injection test in `tests/test_audit_sample.py` verifies that appending or shock-perturbing later filings leaves all earlier PIT winsorized z-scores and `pit_quintile` assignments bit-identical.
- **Publication-Grade Visuals (`outputs/charts/`):**
  1. `bucket_excess_returns.png` — Ex-post descriptive quintile (`ex_post_quintile`) excess return bar chart with embedded Pooled & Quarterly Cross-Sectional Rank IC callout.
  2. `signal_ic_and_regimes.png` — 2×2 econometric grid comparing Pooled vs. Quarterly Cross-Sectional Rank IC (Time-Series Mean & t-stat) across `+5d`, `+21d`, and `+63d` for both `SPY` and `GICS Sector-ETF`, plus deterministic regime `+63d` excess return comparison (`SPY` vs. `Sector-ETF`).
  3. `case_study_timeline.png` — Flagged ticker Fundamentals vs. Management Tone timeline aligned with rebased stock vs. `SPY` performance and post-filing excess return callouts.


