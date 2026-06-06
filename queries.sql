-- =================================================================
--  queries.sql
--  10 Analytical SQL Queries — Bluestock MF Analytics
--  Database  : bluestock_mf.db  (SQLite 3.35+)
--  Schema    : Star schema (dim_fund, dim_date, fact_*)
--
--  Run individual queries in any SQLite client.
--  Run all at once:
--    sqlite3 bluestock_mf.db < queries.sql
-- =================================================================


-- -----------------------------------------------------------------
--  QUERY 1
--  Top 10 Best-Performing Schemes by Total NAV Return
--
--  Business question:
--    Which schemes delivered the highest total return and estimated
--    CAGR over the full dataset period (Jan 2022 – May 2026)?
--
--  Method: compare the first and last recorded NAV per scheme.
--  CAGR = (last_nav / first_nav) ^ (1 / years) – 1
-- -----------------------------------------------------------------

WITH nav_endpoints AS (
    SELECT
        fn.amfi_code,
        MIN(dd.full_date)  AS start_date,
        MAX(dd.full_date)  AS end_date,
        MIN(fn.nav) FILTER (
            WHERE dd.full_date = (
                SELECT MIN(d2.full_date)
                FROM   fact_nav fn2 JOIN dim_date d2 ON fn2.date_sk = d2.date_sk
                WHERE  fn2.amfi_code = fn.amfi_code
            )
        )                  AS first_nav,
        MAX(fn.nav) FILTER (
            WHERE dd.full_date = (
                SELECT MAX(d2.full_date)
                FROM   fact_nav fn2 JOIN dim_date d2 ON fn2.date_sk = d2.date_sk
                WHERE  fn2.amfi_code = fn.amfi_code
            )
        )                  AS last_nav
    FROM  fact_nav fn
    JOIN  dim_date dd ON fn.date_sk = dd.date_sk
    GROUP BY fn.amfi_code
)
SELECT
    df.scheme_name,
    df.fund_house,
    df.category,
    df.plan,
    ne.start_date,
    ne.end_date,
    ROUND(ne.first_nav, 4)                                AS start_nav,
    ROUND(ne.last_nav,  4)                                AS end_nav,
    ROUND((ne.last_nav / ne.first_nav - 1) * 100, 2)     AS total_return_pct,
    ROUND((POWER(ne.last_nav / ne.first_nav, 1.0/4.4) - 1) * 100, 2)
                                                          AS cagr_pct_approx
FROM  nav_endpoints ne
JOIN  dim_fund      df ON ne.amfi_code = df.amfi_code
ORDER BY total_return_pct DESC
LIMIT 10;


-- -----------------------------------------------------------------
--  QUERY 2
--  Monthly SIP Inflow Trend with Month-over-Month Growth
--
--  Business question:
--    How has the total SIP inflow and investor count evolved
--    month by month? Which months saw peak and trough contributions?
-- -----------------------------------------------------------------

WITH monthly_sip AS (
    SELECT
        dd.year_month,
        dd.month_name,
        dd.year,
        dd.month_num,
        COUNT(*)                          AS sip_count,
        COUNT(DISTINCT ft.investor_id)    AS unique_investors,
        SUM(ft.amount_inr)                AS total_inflow_inr,
        ROUND(AVG(ft.amount_inr), 0)     AS avg_sip_inr
    FROM  fact_transactions ft
    JOIN  dim_date          dd ON ft.date_sk = dd.date_sk
    WHERE ft.transaction_type = 'SIP'
    GROUP BY dd.year_month, dd.month_name, dd.year, dd.month_num
)
SELECT
    year_month,
    month_name,
    year,
    sip_count,
    unique_investors,
    ROUND(total_inflow_inr / 1.0e7, 2)   AS total_inflow_crore,
    avg_sip_inr,
    ROUND(
        (total_inflow_inr
            - LAG(total_inflow_inr) OVER (ORDER BY year_month)) * 100.0
        / NULLIF(LAG(total_inflow_inr) OVER (ORDER BY year_month), 0),
        2
    )                                     AS mom_growth_pct
FROM  monthly_sip
ORDER BY year_month;


-- -----------------------------------------------------------------
--  QUERY 3
--  Risk-Adjusted Return Ranking by Category
--
--  Business question:
--    Within each category, which schemes offer the best return
--    per unit of risk (Sharpe ratio)?
--    How do Sortino ratios compare for downside protection?
-- -----------------------------------------------------------------

SELECT
    df.category,
    df.scheme_name,
    df.plan,
    fp.return_1yr_pct,
    fp.return_3yr_pct,
    fp.std_dev_ann_pct                    AS volatility_pct,
    fp.sharpe_ratio,
    fp.sortino_ratio,
    fp.alpha,
    fp.beta,
    fp.morningstar_rating,
    RANK() OVER (
        PARTITION BY df.category
        ORDER BY fp.sharpe_ratio DESC
    )                                     AS rank_in_category
FROM  fact_performance fp
JOIN  dim_fund         df ON fp.fund_sk = df.fund_sk
ORDER BY df.category, rank_in_category;


-- -----------------------------------------------------------------
--  QUERY 4
--  Fund House AUM Growth Across All Snapshot Dates
--
--  Business question:
--    Which AMCs have grown their total AUM the most from the
--    earliest to the latest snapshot? Who is gaining market share?
-- -----------------------------------------------------------------

WITH aum_pivoted AS (
    SELECT
        fa.fund_house,
        MIN(dd.full_date)  AS first_snapshot,
        MAX(dd.full_date)  AS last_snapshot,
        MIN(fa.aum_crore) FILTER (
            WHERE dd.full_date = (
                SELECT MIN(d2.full_date)
                FROM   fact_aum fa2 JOIN dim_date d2 ON fa2.date_sk = d2.date_sk
                WHERE  fa2.fund_house = fa.fund_house
            )
        )                  AS aum_start,
        MAX(fa.aum_crore) FILTER (
            WHERE dd.full_date = (
                SELECT MAX(d2.full_date)
                FROM   fact_aum fa2 JOIN dim_date d2 ON fa2.date_sk = d2.date_sk
                WHERE  fa2.fund_house = fa.fund_house
            )
        )                  AS aum_end
    FROM  fact_aum fa
    JOIN  dim_date dd ON fa.date_sk = dd.date_sk
    GROUP BY fa.fund_house
)
SELECT
    fund_house,
    first_snapshot,
    last_snapshot,
    ROUND(aum_start / 1.0e5, 2)          AS aum_start_lakh_cr,
    ROUND(aum_end   / 1.0e5, 2)          AS aum_end_lakh_cr,
    ROUND((aum_end - aum_start) / 1.0e4, 2)
                                          AS growth_in_crore_thousands,
    ROUND((CAST(aum_end AS REAL) / aum_start - 1) * 100, 1)
                                          AS growth_pct
FROM  aum_pivoted
ORDER BY growth_pct DESC;


-- -----------------------------------------------------------------
--  QUERY 5
--  Direct vs Regular Plan: Expense and Return Comparison
--
--  Business question:
--    Do Direct plans consistently outperform Regular plans after
--    accounting for the lower expense ratio?
--    Broken down by category for an apples-to-apples comparison.
-- -----------------------------------------------------------------

SELECT
    df.category,
    df.plan,
    COUNT(*)                              AS scheme_count,
    ROUND(AVG(fp.expense_ratio_pct), 3)  AS avg_expense_ratio_pct,
    ROUND(AVG(fp.return_1yr_pct),    2)  AS avg_return_1yr_pct,
    ROUND(AVG(fp.return_3yr_pct),    2)  AS avg_return_3yr_pct,
    ROUND(AVG(fp.return_5yr_pct),    2)  AS avg_return_5yr_pct,
    -- Estimated net return after cost
    ROUND(AVG(fp.return_1yr_pct) - AVG(fp.expense_ratio_pct), 2)
                                          AS net_return_1yr_est,
    ROUND(AVG(fp.sharpe_ratio),    3)    AS avg_sharpe,
    ROUND(AVG(fp.alpha),           3)    AS avg_alpha
FROM  fact_performance fp
JOIN  dim_fund         df ON fp.fund_sk = df.fund_sk
GROUP BY df.category, df.plan
ORDER BY df.category, df.plan;


-- -----------------------------------------------------------------
--  QUERY 6
--  Investor Behaviour by Age Group, Gender, and City Tier
--
--  Business question:
--    How do SIP and lumpsum investment amounts vary across
--    demographic segments? Which segment is most active?
-- -----------------------------------------------------------------

SELECT
    ft.age_group,
    ft.gender,
    ft.city_tier,
    ft.transaction_type,
    COUNT(*)                              AS txn_count,
    ROUND(AVG(ft.amount_inr),    0)      AS avg_amount_inr,
    ROUND(MIN(ft.amount_inr),    0)      AS min_amount_inr,
    ROUND(MAX(ft.amount_inr),    0)      AS max_amount_inr,
    ROUND(SUM(ft.amount_inr) / 1.0e7, 2)
                                          AS total_amount_crore,
    ROUND(AVG(ft.annual_income_lakh), 1) AS avg_income_lakh,
    -- Investment as % of estimated monthly income
    ROUND(
        AVG(ft.amount_inr)
        / NULLIF(AVG(ft.annual_income_lakh) * 100000.0 / 12, 0)
        * 100,
        1
    )                                     AS invest_pct_monthly_income
FROM  fact_transactions ft
WHERE ft.transaction_type IN ('SIP', 'Lumpsum')
GROUP BY ft.age_group, ft.gender, ft.city_tier, ft.transaction_type
ORDER BY ft.age_group, ft.city_tier, ft.gender, ft.transaction_type;


-- -----------------------------------------------------------------
--  QUERY 7
--  Scheme Alpha vs Benchmark (Outperformer / Underperformer)
--
--  Business question:
--    Which schemes beat their benchmark index on a 3-year basis?
--    Is the outperformance worth the higher expense ratio?
-- -----------------------------------------------------------------

SELECT
    df.scheme_name,
    df.fund_house,
    df.category,
    df.benchmark,
    df.plan,
    fp.return_3yr_pct                     AS scheme_3yr_pct,
    fp.benchmark_3yr_pct,
    ROUND(fp.return_3yr_pct - fp.benchmark_3yr_pct, 2)
                                          AS active_return_pct,
    fp.alpha,
    fp.beta,
    fp.expense_ratio_pct,
    -- Net alpha after cost
    ROUND(fp.alpha - fp.expense_ratio_pct, 2)
                                          AS net_alpha_after_cost,
    CASE
        WHEN fp.return_3yr_pct > fp.benchmark_3yr_pct THEN 'Outperformer'
        WHEN fp.return_3yr_pct < fp.benchmark_3yr_pct THEN 'Underperformer'
        ELSE                                               'Benchmark-tracker'
    END                                   AS vs_benchmark
FROM  fact_performance fp
JOIN  dim_fund         df ON fp.fund_sk = df.fund_sk
ORDER BY active_return_pct DESC;


-- -----------------------------------------------------------------
--  QUERY 8
--  Quarterly NAV Drawdown — Worst Quarters for Equity Schemes
--
--  Business question:
--    Which calendar quarters experienced the steepest average
--    NAV drops across equity schemes? Identify market stress periods.
-- -----------------------------------------------------------------

WITH qtr_nav AS (
    SELECT
        fn.amfi_code,
        df.scheme_name,
        dd.year_quarter,
        MIN(fn.nav)  AS qtr_low,
        MAX(fn.nav)  AS qtr_high
    FROM  fact_nav fn
    JOIN  dim_date dd ON fn.date_sk = dd.date_sk
    JOIN  dim_fund df ON fn.fund_sk  = df.fund_sk
    WHERE df.category = 'Equity'
    GROUP BY fn.amfi_code, df.scheme_name, dd.year_quarter
)
SELECT
    year_quarter,
    COUNT(DISTINCT amfi_code)             AS equity_schemes_tracked,
    ROUND(AVG((qtr_low  - qtr_high) / qtr_high * 100), 2)
                                          AS avg_intra_qtr_drawdown_pct,
    ROUND(MIN((qtr_low  - qtr_high) / qtr_high * 100), 2)
                                          AS worst_single_scheme_drawdown_pct,
    ROUND(MAX((qtr_low  - qtr_high) / qtr_high * 100), 2)
                                          AS best_intra_qtr_resilience_pct,
    -- Number of schemes with drawdown worse than -10%
    SUM(CASE WHEN (qtr_low - qtr_high) / qtr_high * 100 < -10 THEN 1 ELSE 0 END)
                                          AS schemes_down_gt_10pct
FROM  qtr_nav
WHERE qtr_high > 0
GROUP BY year_quarter
ORDER BY avg_intra_qtr_drawdown_pct ASC
LIMIT 10;


-- -----------------------------------------------------------------
--  QUERY 9
--  State-wise Investment Volume and KYC Compliance
--
--  Business question:
--    Which states drive the most investment? What is the KYC
--    compliance rate by geography, and which states have the
--    highest share of pending KYC?
-- -----------------------------------------------------------------

SELECT
    ft.state,
    ft.city_tier,
    COUNT(*)                              AS total_transactions,
    COUNT(DISTINCT ft.investor_id)        AS unique_investors,
    ROUND(SUM(ft.amount_inr) / 1.0e7, 2) AS total_invested_crore,
    ROUND(AVG(ft.amount_inr), 0)         AS avg_transaction_inr,
    -- KYC breakdown
    SUM(CASE WHEN ft.kyc_status = 'Verified' THEN 1 ELSE 0 END)
                                          AS kyc_verified_count,
    SUM(CASE WHEN ft.kyc_status = 'Pending'  THEN 1 ELSE 0 END)
                                          AS kyc_pending_count,
    ROUND(
        SUM(CASE WHEN ft.kyc_status = 'Verified' THEN 1 ELSE 0 END) * 100.0
        / COUNT(*),
        1
    )                                     AS kyc_verified_pct,
    -- SIP vs Lumpsum split
    ROUND(
        SUM(CASE WHEN ft.transaction_type = 'SIP' THEN 1 ELSE 0 END) * 100.0
        / COUNT(*),
        1
    )                                     AS sip_share_pct
FROM  fact_transactions ft
GROUP BY ft.state, ft.city_tier
ORDER BY total_invested_crore DESC
LIMIT 15;


-- -----------------------------------------------------------------
--  QUERY 10
--  3-Month Rolling Average NAV for Top 5 Equity Schemes
--
--  Business question:
--    Smooth short-term volatility to identify the underlying trend.
--    Is the daily NAV trading above or below its 3-month moving
--    average (a common technical momentum signal)?
-- -----------------------------------------------------------------

WITH top5 AS (
    -- Top 5 equity Regular-plan schemes by AUM
    SELECT fp.amfi_code
    FROM   fact_performance fp
    JOIN   dim_fund         df ON fp.fund_sk = df.fund_sk
    WHERE  df.category = 'Equity'
      AND  df.plan     = 'Regular'
    ORDER  BY fp.aum_crore DESC
    LIMIT  5
),
rolling AS (
    SELECT
        fn.amfi_code,
        df.scheme_name,
        dd.full_date,
        dd.year_month,
        fn.nav                            AS daily_nav,
        -- 1-month rolling avg (~21 trading days)
        ROUND(AVG(fn.nav) OVER (
            PARTITION BY fn.amfi_code
            ORDER BY dd.full_date
            ROWS BETWEEN 20 PRECEDING AND CURRENT ROW
        ), 4)                             AS nav_ma_1m,
        -- 3-month rolling avg (~63 trading days)
        ROUND(AVG(fn.nav) OVER (
            PARTITION BY fn.amfi_code
            ORDER BY dd.full_date
            ROWS BETWEEN 62 PRECEDING AND CURRENT ROW
        ), 4)                             AS nav_ma_3m,
        -- % deviation of daily NAV from its 3-month average
        ROUND(
            (fn.nav - AVG(fn.nav) OVER (
                PARTITION BY fn.amfi_code
                ORDER BY dd.full_date
                ROWS BETWEEN 62 PRECEDING AND CURRENT ROW
            )) * 100.0
            / NULLIF(AVG(fn.nav) OVER (
                PARTITION BY fn.amfi_code
                ORDER BY dd.full_date
                ROWS BETWEEN 62 PRECEDING AND CURRENT ROW
            ), 0),
            2
        )                                 AS pct_vs_ma_3m
    FROM  fact_nav fn
    JOIN  dim_date dd ON fn.date_sk = dd.date_sk
    JOIN  dim_fund df ON fn.fund_sk  = df.fund_sk
    JOIN  top5     t  ON fn.amfi_code = t.amfi_code
    WHERE dd.is_weekend = 0
)
SELECT
    scheme_name,
    full_date,
    daily_nav,
    nav_ma_1m,
    nav_ma_3m,
    pct_vs_ma_3m,
    CASE
        WHEN pct_vs_ma_3m >  2 THEN 'Above Trend'
        WHEN pct_vs_ma_3m < -2 THEN 'Below Trend'
        ELSE                        'Near Trend'
    END                               AS trend_signal
FROM  rolling
WHERE full_date >= DATE(
    (SELECT MAX(full_date) FROM dim_date
     WHERE  date_sk IN (SELECT date_sk FROM fact_nav)),
    '-90 days'
)
ORDER BY scheme_name, full_date;
