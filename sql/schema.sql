-- SQLite Point-in-Time Schema for Automated Earnings & Management Tone Divergence Engine
-- Engine: SQLite 3 (WAL mode + Foreign Keys enabled by caller)

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 1. Tracked US Equity Issuers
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
    gross_margin_delta      REAL,
    op_margin_delta         REAL,
    roa_delta               REAL,
    eps_yoy                 REAL,
    cash_quality            REAL,
    fcf_margin              REAL,
    cfo_discrete            REAL,
    cfo_basis               TEXT,                  -- 'FY_DIRECT', 'Q1_YTD', 'Q2_YTD_DIFF', 'Q3_YTD_DIFF', 'PRIOR_PIT_DIFF'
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
