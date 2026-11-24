-- SQLite Point-in-Time Schema (v2) for Automated Earnings & Management Tone Divergence Engine
-- Engine: SQLite 3 (WAL mode + Foreign Keys enabled by caller)

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 1. Tracked US Equity Issuers (v2: 26 non-financial Dow 30 universe; excludes AXP, GS, JPM, TRV, V)
CREATE TABLE IF NOT EXISTS companies (
    cik                 TEXT PRIMARY KEY,          -- Zero-padded 10-digit SEC CIK (e.g., '0000320193')
    ticker              TEXT NOT NULL,
    company_name        TEXT NOT NULL,
    sic                 TEXT,
    sic_description     TEXT,
    fiscal_year_end     TEXT,                      -- MMDD format (e.g., '0925')
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_companies_ticker ON companies(ticker);

-- 2. SEC Filings (Point-in-Time Registry)
CREATE TABLE IF NOT EXISTS filings (
    accession_number    TEXT PRIMARY KEY,          -- Canonical SEC accession ID
    cik                 TEXT NOT NULL REFERENCES companies(cik),
    form_type           TEXT NOT NULL CHECK (form_type IN ('10-K', '10-Q', '10-K/A', '10-Q/A')),
    is_amendment        INTEGER NOT NULL DEFAULT 0 CHECK (is_amendment IN (0, 1)),
    period_end_date     TEXT NOT NULL,             -- ISO-8601 YYYY-MM-DD (fiscal period end)
    filing_date         TEXT NOT NULL,             -- ISO-8601 YYYY-MM-DD (SEC filing / public availability date)
    acceptance_datetime TEXT,                      -- Exact timezone-aware SEC SGML acceptance timestamp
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
    item_code           TEXT,                      -- e.g., 'Item 7', 'Part I, Item 2', 'Item 1A', 'Part II, Item 1A'
    section_status      TEXT NOT NULL CHECK (section_status IN ('OK', 'NO_MATERIAL_CHANGE', 'TOO_SHORT', 'MISSING')),
    raw_char_count      INTEGER NOT NULL DEFAULT 0,
    clean_word_count    INTEGER NOT NULL DEFAULT 0,
    text_sha256         TEXT,
    clean_text          TEXT,                      -- Normalized prose with numeric tables/boilerplate stripped
    extracted_at        TEXT NOT NULL,
    UNIQUE(accession_number, section_type)
);

CREATE INDEX IF NOT EXISTS idx_sections_type_status
    ON filing_sections(section_type, section_status);

-- 4. Point-in-Time XBRL Financial Facts (including YTD-standardized & derived discrete CFO)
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

-- 8. Composite Quantamental Divergence Signals (v2: Average-Assets Accrual Ratio + PiT 5/95 Winsorization)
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
    gross_margin_delta      REAL,
    op_margin_delta         REAL,
    roa_delta               REAL,
    eps_yoy                 REAL,
    avg_total_assets        REAL,                  -- Average of beginning & ending Total Assets (strict PiT)
    accrual_ratio           REAL,                  -- (Net Income - OCF) / Avg Total Assets (Sloan, 1996)
    cash_quality            REAL,                  -- (OCF - Net Income) / Avg Total Assets (or Ending Assets fallback)
    fcf_margin              REAL,
    cfo_discrete            REAL,
    cfo_basis               TEXT,                  -- 'FY_DIRECT', 'Q1_YTD', 'Q2_YTD_DIFF', 'Q3_YTD_DIFF'
    mda_net_tone            REAL,
    mda_net_tone_delta      REAL,
    mda_neg_pct             REAL,
    mda_neg_pct_delta       REAL,
    mda_caution_pct_delta   REAL,
    mda_tfidf_cosine_sim    REAL,
    mda_disclosure_drift    REAL,
    rf_neg_pct_delta        REAL,
    rf_tfidf_cosine_sim     REAL,
    rf_disclosure_drift     REAL,
    rf_fallback_used        INTEGER NOT NULL DEFAULT 0 CHECK (rf_fallback_used IN (0, 1)),
    winsor_p05_p95_applied  INTEGER NOT NULL DEFAULT 1 CHECK (winsor_p05_p95_applied IN (0, 1)),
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

-- 9. Post-Filing Forward Excess Return Evaluations (v2.2: SPY + GICS Sector-ETF, ex-post vs. strictly PIT quintiles)
CREATE TABLE IF NOT EXISTS return_evaluations (
    accession_number        TEXT PRIMARY KEY REFERENCES filings(accession_number) ON DELETE CASCADE,
    run_id                  TEXT NOT NULL REFERENCES pipeline_runs(run_id),
    ticker                  TEXT NOT NULL,
    form_type               TEXT NOT NULL,
    period_end_date         TEXT NOT NULL,
    filing_date             TEXT NOT NULL,
    filing_quarter          TEXT,                  -- Calendar filing quarter (e.g., '2026-Q3')
    sector_etf              TEXT,                  -- SPDR GICS Sector ETF (XLK, XLV, XLI, XLP, XLY, XLE, XLC, XLB)
    sector_name             TEXT,                  -- Official GICS Sector Name
    acceptance_datetime     TEXT,
    acceptance_et           TEXT,
    entry_rule              TEXT NOT NULL,
    entry_date              TEXT NOT NULL,
    fundamentals_score      REAL,
    tone_score              REAL,
    divergence_score        REAL,
    divergence_regime       TEXT,
    divergence_bucket       TEXT,                  -- Legacy alias for ex_post_quintile (descriptive full-sample sort only)
    ex_post_quintile        TEXT,                  -- Descriptive full-sample pd.qcut quintile (Q1_BULLISH .. Q5_BEARISH; non-tradable)
    pit_quintile            TEXT,                  -- Strictly PIT quintile using only strictly earlier acceptance_datetime (NULL for 25-filing burn-in)
    stock_ret_5d            REAL,
    spy_ret_5d              REAL,
    excess_ret_5d           REAL,
    sector_ret_5d           REAL,
    sector_excess_ret_5d    REAL,
    exit_date_5d            TEXT,
    stock_ret_21d           REAL,
    spy_ret_21d             REAL,
    excess_ret_21d          REAL,
    sector_ret_21d          REAL,
    sector_excess_ret_21d   REAL,
    exit_date_21d           TEXT,
    stock_ret_63d           REAL,
    spy_ret_63d             REAL,
    excess_ret_63d          REAL,
    sector_ret_63d          REAL,
    sector_excess_ret_63d   REAL,
    exit_date_63d           TEXT,
    computed_at             TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_returns_ticker_entry
    ON return_evaluations(ticker, entry_date);

-- 10. Empirical Validation Summary Metrics (v2.2: Pooled + Quarterly Cross-Sectional Rank IC, Ex-Post & PIT Quintiles, SPY + Sector-ETF)
CREATE TABLE IF NOT EXISTS validation_summary (
    summary_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id                  TEXT NOT NULL REFERENCES pipeline_runs(run_id),
    metric_group            TEXT NOT NULL,         -- 'RANK_IC', 'RANK_IC_SECTOR', 'QTR_CROSS_SEC_IC_SPY', 'QTR_CROSS_SEC_IC_SECTOR', 'QUINTILE_BUCKET', 'PIT_QUINTILE_BUCKET', ...
    benchmark               TEXT NOT NULL DEFAULT 'SPY',       -- 'SPY' or 'SECTOR_ETF'
    method                  TEXT NOT NULL DEFAULT 'POOLED',    -- 'POOLED', 'QUARTERLY_CROSS_SECTIONAL_TS', 'EX_POST_DESCRIPTIVE', 'PIT_EXPANDING'
    label                   TEXT NOT NULL,
    horizon_days            INTEGER NOT NULL,      -- 5, 21, 63
    n_obs                   INTEGER NOT NULL,
    n_quarters              INTEGER,               -- Qualifying calendar quarters (n >= 10) for quarterly cross-sectional time-series inference
    spearman_ic             REAL,
    t_stat                  REAL,
    p_value                 REAL,
    mean_excess_ret         REAL,
    median_excess_ret       REAL,
    hit_rate_pos            REAL,
    expected_sign_hit_rate  REAL,                  -- % of quarters with expected IC sign (quarterly cross-sectional Rank IC)
    notes                   TEXT,
    computed_at             TEXT NOT NULL
);

-- 11. Data QA Gate Coverage Audit (Zero Silent Drops)
CREATE TABLE IF NOT EXISTS qa_coverage_audit (
    ticker                  TEXT PRIMARY KEY,      -- Ticker symbol or 'UNIVERSE_TOTAL'
    filings_discovered      INTEGER NOT NULL,
    filings_ingested        INTEGER NOT NULL,
    parse_ok_count          INTEGER NOT NULL,
    parse_partial_count     INTEGER NOT NULL,
    parse_error_count       INTEGER NOT NULL,
    xbrl_rev_pct            REAL NOT NULL,
    xbrl_opinc_pct          REAL NOT NULL,
    xbrl_ni_pct             REAL NOT NULL,
    xbrl_cfo_discrete_pct   REAL NOT NULL,
    xbrl_assets_pct         REAL NOT NULL,
    xbrl_accrual_pct        REAL NOT NULL,
    mda_ok_pct              REAL NOT NULL,
    rf_ok_count             INTEGER NOT NULL,
    rf_missing_count        INTEGER NOT NULL,
    rf_no_change_count      INTEGER NOT NULL,
    rf_too_short_count      INTEGER NOT NULL,
    rf_fallback_signals     INTEGER NOT NULL,
    signals_scored          INTEGER NOT NULL,
    signals_baseline_unscored INTEGER NOT NULL,
    signals_skipped_other   INTEGER NOT NULL,
    updated_at              TEXT NOT NULL
);
