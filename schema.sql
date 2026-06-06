-- =============================================================
--  schema.sql
--  Star Schema DDL — Bluestock Mutual Fund Analytics
--  Database  : bluestock_mf.db  (SQLite)
--  Generated : 2026-06
--
--  Dimensions
--    dim_fund   — one row per mutual fund scheme  (amfi_code)
--    dim_date   — one row per calendar day        (full_date)
--
--  Facts
--    fact_nav           — daily NAV per scheme
--    fact_transactions  — individual investor transactions
--    fact_performance   — scheme-level performance snapshot
--    fact_aum           — AUM per fund house per snapshot date
--
--  Views (analytical shortcuts)
--    v_nav_with_dates
--    v_transactions_full
--    v_performance_full
--    v_aum_with_dates
--    v_monthly_sip_volume
-- =============================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous  = NORMAL;


-- =============================================================
--  DIM_FUND
--  Grain   : one row per mutual fund scheme
--  Nat. key: amfi_code  (AMFI-assigned integer, stable & unique)
--  Sur. PK : fund_sk    (auto-increment integer, used in all FKs)
-- =============================================================

CREATE TABLE IF NOT EXISTS dim_fund (
    fund_sk             INTEGER  PRIMARY KEY AUTOINCREMENT,

    amfi_code           INTEGER  NOT NULL UNIQUE,  -- natural business key

    -- Identity
    scheme_name         TEXT     NOT NULL,
    fund_house          TEXT     NOT NULL,

    -- SEBI classification
    category            TEXT,        -- Equity | Debt | Hybrid
    sub_category        TEXT,        -- Large Cap | Small Cap | Gilt …
    plan                TEXT,        -- Regular | Direct
    sebi_category_code  TEXT,        -- EC01, DC02 …

    -- Benchmark & risk
    benchmark           TEXT,
    risk_category       TEXT,        -- Low | Moderate | High | Very High

    -- Fees
    expense_ratio_pct   REAL,
    exit_load_pct       REAL,

    -- Investment minimums (INR)
    min_sip_amount      INTEGER,
    min_lumpsum_amount  INTEGER,

    -- Management
    fund_manager        TEXT,
    launch_date         TEXT,        -- YYYY-MM-DD

    -- Row audit
    created_at          TEXT  DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);


-- =============================================================
--  DIM_DATE
--  Grain   : one row per calendar day
--  Nat. key: full_date  (ISO string YYYY-MM-DD, UNIQUE)
--  Sur. PK : date_sk    (auto-increment integer, used in all FKs)
--
--  Covers 1996-01-01 → 2027-12-31 (generated in load_to_db.py).
--  Pre-computed calendar columns eliminate runtime date parsing
--  and make GROUP BY on year / quarter / month trivial.
-- =============================================================

CREATE TABLE IF NOT EXISTS dim_date (
    date_sk         INTEGER  PRIMARY KEY AUTOINCREMENT,

    full_date       TEXT     NOT NULL UNIQUE,   -- YYYY-MM-DD

    -- Granular breakdowns
    day_of_month    INTEGER  NOT NULL,           -- 1–31
    day_of_week     INTEGER  NOT NULL,           -- 0=Mon … 6=Sun
    day_name        TEXT     NOT NULL,           -- Monday … Sunday
    week_of_year    INTEGER  NOT NULL,           -- ISO week 1–53
    month_num       INTEGER  NOT NULL,           -- 1–12
    month_name      TEXT     NOT NULL,           -- January … December
    quarter_num     INTEGER  NOT NULL,           -- 1–4
    quarter_label   TEXT     NOT NULL,           -- Q1 … Q4
    year            INTEGER  NOT NULL,
    year_month      TEXT     NOT NULL,           -- YYYY-MM  (for GROUP BY)
    year_quarter    TEXT     NOT NULL,           -- YYYY-Qn

    -- Boolean flags stored as 0/1
    is_weekend      INTEGER  NOT NULL  CHECK (is_weekend     IN (0,1)),
    is_month_end    INTEGER  NOT NULL  CHECK (is_month_end   IN (0,1)),
    is_quarter_end  INTEGER  NOT NULL  CHECK (is_quarter_end IN (0,1))
);

CREATE INDEX IF NOT EXISTS idx_dim_date_year_month
    ON dim_date (year, month_num);

CREATE INDEX IF NOT EXISTS idx_dim_date_year_quarter
    ON dim_date (year, quarter_num);

CREATE INDEX IF NOT EXISTS idx_dim_date_year_month_str
    ON dim_date (year_month);


-- =============================================================
--  FACT_NAV
--  Grain    : one row per (scheme, trading day)
--  Source   : 02_nav_history.csv  — ~46,000 rows
--  Measures : nav (INR per unit)
-- =============================================================

CREATE TABLE IF NOT EXISTS fact_nav (
    nav_sk          INTEGER  PRIMARY KEY AUTOINCREMENT,

    -- Dimension keys
    fund_sk         INTEGER  NOT NULL
        REFERENCES dim_fund (fund_sk)  ON DELETE RESTRICT,
    date_sk         INTEGER  NOT NULL
        REFERENCES dim_date (date_sk)  ON DELETE RESTRICT,

    -- Degenerate dimension (raw join without dim lookup)
    amfi_code       INTEGER  NOT NULL,

    -- Measure
    nav             REAL     NOT NULL  CHECK (nav > 0),

    UNIQUE (fund_sk, date_sk)
);

CREATE INDEX IF NOT EXISTS idx_fact_nav_fund_sk
    ON fact_nav (fund_sk);

CREATE INDEX IF NOT EXISTS idx_fact_nav_date_sk
    ON fact_nav (date_sk);

CREATE INDEX IF NOT EXISTS idx_fact_nav_amfi_date
    ON fact_nav (amfi_code, date_sk);


-- =============================================================
--  FACT_TRANSACTIONS
--  Grain    : one row per investor transaction
--  Source   : 08_investor_transactions.csv  — ~32,778 rows
--  Measures : amount_inr, annual_income_lakh
-- =============================================================

CREATE TABLE IF NOT EXISTS fact_transactions (
    transaction_sk      INTEGER  PRIMARY KEY AUTOINCREMENT,

    -- Dimension keys
    fund_sk             INTEGER  NOT NULL
        REFERENCES dim_fund (fund_sk)  ON DELETE RESTRICT,
    date_sk             INTEGER  NOT NULL
        REFERENCES dim_date (date_sk)  ON DELETE RESTRICT,

    -- Degenerate dimensions
    investor_id         TEXT     NOT NULL,
    amfi_code           INTEGER  NOT NULL,

    -- Transaction attributes
    transaction_type    TEXT     NOT NULL
        CHECK (transaction_type IN ('SIP','Lumpsum','Redemption')),

    -- Investor demographics
    state               TEXT,
    city                TEXT,
    city_tier           TEXT     CHECK (city_tier IN ('T30','B30')),
    age_group           TEXT,
    gender              TEXT     CHECK (gender IN ('Male','Female')),
    payment_mode        TEXT,
    kyc_status          TEXT     CHECK (kyc_status IN ('Verified','Pending')),

    -- Measures
    amount_inr          INTEGER  NOT NULL  CHECK (amount_inr > 0),
    annual_income_lakh  REAL,

    -- Data quality tag (NULL = clean)
    anomaly_flag        TEXT
);

CREATE INDEX IF NOT EXISTS idx_fact_txn_fund_sk
    ON fact_transactions (fund_sk);

CREATE INDEX IF NOT EXISTS idx_fact_txn_date_sk
    ON fact_transactions (date_sk);

CREATE INDEX IF NOT EXISTS idx_fact_txn_investor
    ON fact_transactions (investor_id);

CREATE INDEX IF NOT EXISTS idx_fact_txn_type
    ON fact_transactions (transaction_type);

CREATE INDEX IF NOT EXISTS idx_fact_txn_city_tier
    ON fact_transactions (city_tier);


-- =============================================================
--  FACT_PERFORMANCE
--  Grain    : one row per scheme (point-in-time snapshot)
--  Source   : 07_scheme_performance.csv  — 40 rows
--  Measures : return / risk / rating metrics
-- =============================================================

CREATE TABLE IF NOT EXISTS fact_performance (
    performance_sk      INTEGER  PRIMARY KEY AUTOINCREMENT,

    -- Dimension key (1-to-1 with dim_fund)
    fund_sk             INTEGER  NOT NULL UNIQUE
        REFERENCES dim_fund (fund_sk)  ON DELETE RESTRICT,

    -- Degenerate dimension
    amfi_code           INTEGER  NOT NULL UNIQUE,

    -- Return measures (%)
    return_1yr_pct      REAL,
    return_3yr_pct      REAL,
    return_5yr_pct      REAL,
    benchmark_3yr_pct   REAL,    -- benchmark CAGR over same period

    -- Risk-adjusted measures
    alpha               REAL,    -- active return above benchmark
    beta                REAL,    -- market sensitivity (1.0 = index-like)
    sharpe_ratio        REAL,    -- return per unit of total volatility
    sortino_ratio       REAL,    -- return per unit of downside volatility
    std_dev_ann_pct     REAL,    -- annualised standard deviation

    -- Drawdown
    max_drawdown_pct    REAL     CHECK (max_drawdown_pct <= 0),

    -- Snapshot AUM & cost
    aum_crore           INTEGER,
    expense_ratio_pct   REAL     CHECK (expense_ratio_pct BETWEEN 0.1 AND 2.5),

    -- Ratings
    morningstar_rating  INTEGER  CHECK (morningstar_rating BETWEEN 1 AND 5),
    risk_grade          TEXT,

    -- Data quality tag
    anomaly_flag        TEXT
);

CREATE INDEX IF NOT EXISTS idx_fact_perf_fund_sk
    ON fact_performance (fund_sk);


-- =============================================================
--  FACT_AUM
--  Grain    : one row per (fund_house, snapshot_date)
--  Source   : 03_aum_by_fund_house.csv  — 90 rows
--  Measures : aum_crore, num_schemes
--
--  Note: grain is AMC-level, not scheme-level.
--  fund_house is a denormalised string; it matches fund_house
--  in dim_fund for reference but there is no strict FK here
--  since AUM data predates the scheme-level dimension.
-- =============================================================

CREATE TABLE IF NOT EXISTS fact_aum (
    aum_sk          INTEGER  PRIMARY KEY AUTOINCREMENT,

    -- Dimension key (date only)
    date_sk         INTEGER  NOT NULL
        REFERENCES dim_date (date_sk)  ON DELETE RESTRICT,

    -- AMC identifier
    fund_house      TEXT     NOT NULL,

    -- Measures
    aum_crore       INTEGER,
    aum_lakh_crore  REAL,
    num_schemes     INTEGER,

    UNIQUE (fund_house, date_sk)
);

CREATE INDEX IF NOT EXISTS idx_fact_aum_date_sk
    ON fact_aum (date_sk);

CREATE INDEX IF NOT EXISTS idx_fact_aum_fund_house
    ON fact_aum (fund_house);


-- =============================================================
--  VIEWS  — pre-built joins for common query patterns
-- =============================================================

-- NAV history enriched with dim_fund and dim_date columns
CREATE VIEW IF NOT EXISTS v_nav_with_dates AS
SELECT
    fn.nav_sk,
    df.amfi_code,
    df.scheme_name,
    df.fund_house,
    df.category,
    df.sub_category,
    df.plan,
    dd.full_date        AS nav_date,
    dd.year,
    dd.month_num,
    dd.month_name,
    dd.quarter_label,
    dd.year_month,
    dd.is_weekend,
    fn.nav
FROM  fact_nav   fn
JOIN  dim_fund   df  ON fn.fund_sk = df.fund_sk
JOIN  dim_date   dd  ON fn.date_sk = dd.date_sk;


-- Transactions enriched with fund metadata and date breakdowns
CREATE VIEW IF NOT EXISTS v_transactions_full AS
SELECT
    ft.transaction_sk,
    ft.investor_id,
    dd.full_date        AS transaction_date,
    dd.year,
    dd.month_name,
    dd.quarter_label,
    dd.year_month,
    df.amfi_code,
    df.scheme_name,
    df.fund_house,
    df.category,
    df.plan,
    ft.transaction_type,
    ft.amount_inr,
    ft.state,
    ft.city,
    ft.city_tier,
    ft.age_group,
    ft.gender,
    ft.payment_mode,
    ft.kyc_status,
    ft.annual_income_lakh,
    ft.anomaly_flag
FROM  fact_transactions  ft
JOIN  dim_fund           df  ON ft.fund_sk = df.fund_sk
JOIN  dim_date           dd  ON ft.date_sk = dd.date_sk;


-- Performance metrics joined with full fund attributes
CREATE VIEW IF NOT EXISTS v_performance_full AS
SELECT
    df.amfi_code,
    df.scheme_name,
    df.fund_house,
    df.category,
    df.sub_category,
    df.plan,
    df.benchmark,
    df.risk_category,
    fp.return_1yr_pct,
    fp.return_3yr_pct,
    fp.return_5yr_pct,
    fp.benchmark_3yr_pct,
    fp.alpha,
    fp.beta,
    fp.sharpe_ratio,
    fp.sortino_ratio,
    fp.std_dev_ann_pct,
    fp.max_drawdown_pct,
    fp.aum_crore,
    fp.expense_ratio_pct,
    fp.morningstar_rating,
    fp.risk_grade,
    fp.anomaly_flag
FROM  fact_performance  fp
JOIN  dim_fund          df  ON fp.fund_sk = df.fund_sk;


-- AUM snapshots with human-readable date columns
CREATE VIEW IF NOT EXISTS v_aum_with_dates AS
SELECT
    fa.aum_sk,
    fa.fund_house,
    dd.full_date        AS snapshot_date,
    dd.year,
    dd.quarter_num,
    dd.quarter_label,
    dd.year_quarter,
    fa.aum_crore,
    fa.aum_lakh_crore,
    fa.num_schemes
FROM  fact_aum  fa
JOIN  dim_date  dd  ON fa.date_sk = dd.date_sk;


-- Monthly SIP volume summary (aggregated from fact_transactions)
CREATE VIEW IF NOT EXISTS v_monthly_sip_volume AS
SELECT
    dd.year_month,
    dd.year,
    dd.month_num,
    dd.month_name,
    COUNT(*)                        AS sip_count,
    SUM(ft.amount_inr)              AS total_inflow_inr,
    ROUND(AVG(ft.amount_inr), 2)    AS avg_sip_amount_inr,
    COUNT(DISTINCT ft.investor_id)  AS unique_investors
FROM  fact_transactions  ft
JOIN  dim_date           dd  ON ft.date_sk = dd.date_sk
WHERE ft.transaction_type = 'SIP'
GROUP BY dd.year_month, dd.year, dd.month_num, dd.month_name;
