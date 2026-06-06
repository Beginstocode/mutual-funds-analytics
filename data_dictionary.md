# Data Dictionary
## Bluestock Mutual Fund Analytics — `bluestock_mf.db`

**Schema type:** Star schema (2 dimensions, 4 facts, 5 views)  
**Database:** SQLite 3.35+  
**Total rows:** ~90,636 (excluding dim_date calendar rows)  
**Coverage:** 40 mutual fund schemes · 10 AMCs · Jan 2022 – May 2026

---

## Table of Contents

1. [Schema Overview](#1-schema-overview)
2. [Dimensions](#2-dimensions)
   - [dim_fund](#21-dim_fund)
   - [dim_date](#22-dim_date)
3. [Facts](#3-facts)
   - [fact_nav](#31-fact_nav)
   - [fact_transactions](#32-fact_transactions)
   - [fact_performance](#33-fact_performance)
   - [fact_aum](#34-fact_aum)
4. [Views](#4-views)
5. [Source Files](#5-source-files)
6. [Business Glossary](#6-business-glossary)

---

## 1. Schema Overview

```
                      ┌──────────────────┐
                      │    dim_fund      │
                      │  PK: fund_sk     │
                      │  NK: amfi_code   │
                      └────────┬─────────┘
              ┌────────────────┼──────────────────┐
              │                │                  │
              ▼                ▼                  ▼
    ┌──────────────┐  ┌─────────────────┐  ┌───────────────────┐
    │  fact_nav    │  │fact_transactions│  │ fact_performance  │
    │  46,000 rows │  │  32,778 rows    │  │    40 rows        │
    └──────┬───────┘  └───────┬─────────┘  └───────────────────┘
           │                  │
           └──────────────────┤
                              ▼
                    ┌─────────────────┐
                    │    dim_date     │
                    │  PK: date_sk    │
                    │  NK: full_date  │
                    │  11,688 rows    │
                    └────────┬────────┘
                             │
                             ▼
                    ┌─────────────────┐
                    │   fact_aum      │
                    │    90 rows      │
                    └─────────────────┘
```

### Foreign Key Map

| Fact Table | FK Column | References |
|---|---|---|
| `fact_nav` | `fund_sk` | `dim_fund.fund_sk` |
| `fact_nav` | `date_sk` | `dim_date.date_sk` |
| `fact_transactions` | `fund_sk` | `dim_fund.fund_sk` |
| `fact_transactions` | `date_sk` | `dim_date.date_sk` |
| `fact_performance` | `fund_sk` | `dim_fund.fund_sk` |
| `fact_aum` | `date_sk` | `dim_date.date_sk` |

---

## 2. Dimensions

### 2.1 `dim_fund`

**Description:** Master registry of all 40 mutual fund schemes. One row per scheme. This is the central dimension — every scheme-level fact table joins to it via `fund_sk`.

**Row count:** 40  
**Natural key:** `amfi_code` (AMFI-assigned integer, externally issued, never changes)  
**Surrogate PK:** `fund_sk` (auto-increment integer, used in all FK relationships)

| Column | Type | Nullable | Description | Example |
|---|---|---|---|---|
| `fund_sk` | INTEGER | NO | Surrogate primary key (auto-increment) | 1 |
| `amfi_code` | INTEGER | NO | AMFI-assigned scheme code — unique across all Indian MF schemes | 119551 |
| `scheme_name` | TEXT | NO | Full official scheme name as registered with AMFI | `SBI Bluechip Fund - Regular Plan - Growth` |
| `fund_house` | TEXT | NO | Asset Management Company (AMC) name | `SBI Mutual Fund` |
| `category` | TEXT | YES | Broad asset class per SEBI classification | `Equity`, `Debt` |
| `sub_category` | TEXT | YES | Granular SEBI sub-category | `Large Cap`, `Small Cap`, `Gilt`, `Liquid` |
| `plan` | TEXT | YES | Distribution plan | `Regular`, `Direct` |
| `sebi_category_code` | TEXT | YES | SEBI internal category code | `EC01`, `DC02` |
| `benchmark` | TEXT | YES | Reference index used to measure scheme performance | `NIFTY 100 TRI` |
| `risk_category` | TEXT | YES | SEBI-mandated risk label (displayed on fund factsheet) | `Low`, `Moderate`, `Moderately High`, `High`, `Very High` |
| `expense_ratio_pct` | REAL | YES | Annual total expense ratio as % of AUM | 1.54 |
| `exit_load_pct` | REAL | YES | Redemption fee as % of NAV if redeemed before holding period | 1.0 |
| `min_sip_amount` | INTEGER | YES | Minimum SIP instalment in INR | 500 |
| `min_lumpsum_amount` | INTEGER | YES | Minimum one-time investment in INR | 1000 |
| `fund_manager` | TEXT | YES | Name of the portfolio manager | `Sohini Andani` |
| `launch_date` | TEXT | YES | Scheme inception date (YYYY-MM-DD) | `2006-02-14` |
| `created_at` | TEXT | YES | Row insertion timestamp (ISO 8601) | `2026-06-05T07:30:00` |

**Domain values:**

| Column | Valid Values |
|---|---|
| `category` | `Equity` (34 schemes), `Debt` (6 schemes) |
| `plan` | `Regular` (32), `Direct` (8) |
| `risk_category` | `Low`, `Moderate`, `Moderately High`, `High`, `Very High` |
| `expense_ratio_pct` | 0.55 – 1.64% (SEBI cap: 2.5%) |

---

### 2.2 `dim_date`

**Description:** Pre-populated calendar dimension covering every calendar day from 1996-01-01 to 2027-12-31. Pre-computed columns eliminate date parsing in SQL and enable fast GROUP BY on any time granularity.

**Row count:** 11,688 days  
**Natural key:** `full_date` (ISO string YYYY-MM-DD, UNIQUE)  
**Surrogate PK:** `date_sk`

| Column | Type | Nullable | Description | Example |
|---|---|---|---|---|
| `date_sk` | INTEGER | NO | Surrogate primary key (auto-increment) | 9498 |
| `full_date` | TEXT | NO | Calendar date in ISO format | `2024-03-15` |
| `day_of_month` | INTEGER | NO | Day within the month | 15 |
| `day_of_week` | INTEGER | NO | Python weekday (0=Monday … 6=Sunday) | 4 |
| `day_name` | TEXT | NO | Full weekday name | `Friday` |
| `week_of_year` | INTEGER | NO | ISO week number (1–53) | 11 |
| `month_num` | INTEGER | NO | Month number (1–12) | 3 |
| `month_name` | TEXT | NO | Full month name | `March` |
| `quarter_num` | INTEGER | NO | Quarter number (1–4) | 1 |
| `quarter_label` | TEXT | NO | Quarter label | `Q1` |
| `year` | INTEGER | NO | Calendar year | 2024 |
| `year_month` | TEXT | NO | Year-month string for GROUP BY | `2024-03` |
| `year_quarter` | TEXT | NO | Year-quarter string for GROUP BY | `2024-Q1` |
| `is_weekend` | INTEGER | NO | 1 if Saturday or Sunday, 0 otherwise | 0 |
| `is_month_end` | INTEGER | NO | 1 if last day of the calendar month | 0 |
| `is_quarter_end` | INTEGER | NO | 1 if last day of the quarter (Mar/Jun/Sep/Dec) | 0 |

**Indexes:** `(year, month_num)` · `(year, quarter_num)` · `year_month`

---

## 3. Facts

### 3.1 `fact_nav`

**Description:** Daily Net Asset Value per unit for each mutual fund scheme. One row per (scheme, trading day). NAV is the price at which investors buy or redeem mutual fund units.

**Row count:** 46,000  
**Grain:** One NAV per scheme per calendar day  
**Date range:** 2022-01-03 → 2026-05-29  
**Source:** `02_nav_history.csv`

| Column | Type | Nullable | Constraint | Description | Example |
|---|---|---|---|---|---|
| `nav_sk` | INTEGER | NO | PK | Auto-increment surrogate key | 1 |
| `fund_sk` | INTEGER | NO | FK → dim_fund | Links to fund dimension | 1 |
| `date_sk` | INTEGER | NO | FK → dim_date | Links to date dimension | 9498 |
| `amfi_code` | INTEGER | NO | — | Degenerate dimension — natural scheme code | 119551 |
| `nav` | REAL | NO | nav > 0 | Net Asset Value per unit in INR | 54.3856 |

**Unique constraint:** `(fund_sk, date_sk)` — one NAV per scheme per day  
**Indexes:** `fund_sk` · `date_sk` · `(amfi_code, date_sk)`

**Notes:**
- NAV is published on every business day (SEBI requirement)
- Weekends and public holidays carry forward the last business day's NAV (handled during cleaning via forward-fill)
- NAV values are always positive; any zero or negative values are rejected during ETL

---

### 3.2 `fact_transactions`

**Description:** Individual investor purchase and redemption transactions. Each row is a single transaction event made by one investor in one scheme on one date.

**Row count:** 32,778  
**Grain:** One transaction per investor per scheme per date per transaction type  
**Date range:** 2024-01-01 → 2025-05-30  
**Source:** `08_investor_transactions.csv` (cleaned)

| Column | Type | Nullable | Constraint | Description | Example |
|---|---|---|---|---|---|
| `transaction_sk` | INTEGER | NO | PK | Auto-increment surrogate key | 1 |
| `fund_sk` | INTEGER | NO | FK → dim_fund | Links to fund dimension | 1 |
| `date_sk` | INTEGER | NO | FK → dim_date | Links to date dimension | 10228 |
| `investor_id` | TEXT | NO | — | Anonymised investor identifier | `INV003054` |
| `amfi_code` | INTEGER | NO | — | Degenerate natural scheme code | 119551 |
| `transaction_type` | TEXT | NO | IN ('SIP','Lumpsum','Redemption') | Type of transaction | `SIP` |
| `state` | TEXT | YES | — | Investor's state of residence | `Maharashtra` |
| `city` | TEXT | YES | — | Investor's city | `Mumbai` |
| `city_tier` | TEXT | YES | IN ('T30','B30') | AMFI city classification by AUM concentration | `T30` |
| `age_group` | TEXT | YES | — | Investor age bracket | `26-35` |
| `gender` | TEXT | YES | IN ('Male','Female') | Investor gender | `Male` |
| `payment_mode` | TEXT | YES | — | Payment instrument used | `UPI`, `NEFT`, `Mandate` |
| `kyc_status` | TEXT | YES | IN ('Verified','Pending') | KYC completion status at transaction time | `Verified` |
| `amount_inr` | INTEGER | NO | amount_inr > 0 | Transaction amount in INR | 5000 |
| `annual_income_lakh` | REAL | YES | — | Self-declared annual income in ₹ lakh | 12.5 |
| `anomaly_flag` | TEXT | YES | — | NULL = clean; otherwise lists triggered cleaning rules | `high_amount_outlier` |

**Indexes:** `fund_sk` · `date_sk` · `investor_id` · `transaction_type` · `city_tier`

**Domain values:**

| Column | Distribution |
|---|---|
| `transaction_type` | SIP: 19,716 (60.2%) · Lumpsum: 8,095 (24.7%) · Redemption: 4,967 (15.2%) |
| `city_tier` | T30: 21,719 (66.3%) · B30: 11,059 (33.7%) |
| `kyc_status` | Verified: 30,146 (92.0%) · Pending: 2,632 (8.0%) |
| `amount_inr` | Min: ₹400 · Max: ₹5,97,498 · Mean: ₹1,07,437 |

**Business rules:**
- `T30` = Top 30 cities by AUM; `B30` = Beyond Top 30 (incentivised by SEBI for financial inclusion)
- Redemption amounts represent money flowing **out** of the scheme
- `anomaly_flag` is NULL for clean rows; multiple flags are semicolon-delimited

---

### 3.3 `fact_performance`

**Description:** Point-in-time snapshot of key performance and risk metrics for each scheme. One row per scheme — equivalent to a mutual fund factsheet extract.

**Row count:** 40  
**Grain:** One performance record per scheme (snapshot; not time-series)  
**Source:** `07_scheme_performance.csv` (cleaned)

| Column | Type | Nullable | Constraint | Description | Example |
|---|---|---|---|---|---|
| `performance_sk` | INTEGER | NO | PK | Auto-increment surrogate key | 1 |
| `fund_sk` | INTEGER | NO | FK → dim_fund, UNIQUE | One record per scheme | 1 |
| `amfi_code` | INTEGER | NO | UNIQUE | Degenerate natural key | 119551 |
| `return_1yr_pct` | REAL | YES | — | Trailing 12-month return (%) | 12.42 |
| `return_3yr_pct` | REAL | YES | — | 3-year CAGR (%) | 12.36 |
| `return_5yr_pct` | REAL | YES | — | 5-year CAGR (%) | 14.45 |
| `benchmark_3yr_pct` | REAL | YES | — | Benchmark index 3-year CAGR (%) over same period | 11.49 |
| `alpha` | REAL | YES | — | Excess return above benchmark (Jensen's alpha) | 0.87 |
| `beta` | REAL | YES | — | Market sensitivity vs benchmark (1.0 = same as market) | 0.89 |
| `sharpe_ratio` | REAL | YES | — | Return per unit of total risk (annualised) | 0.88 |
| `sortino_ratio` | REAL | YES | — | Return per unit of downside risk | 1.29 |
| `std_dev_ann_pct` | REAL | YES | — | Annualised standard deviation of daily returns (%) | 14.0 |
| `max_drawdown_pct` | REAL | YES | ≤ 0 | Maximum peak-to-trough decline (%) during measurement period | −21.70 |
| `aum_crore` | INTEGER | YES | — | Assets Under Management at snapshot date (₹ crore) | 14,288 |
| `expense_ratio_pct` | REAL | YES | BETWEEN 0.1 AND 2.5 | Total Expense Ratio (%) | 1.54 |
| `morningstar_rating` | INTEGER | YES | BETWEEN 1 AND 5 | Morningstar star rating | 4 |
| `risk_grade` | TEXT | YES | — | Qualitative risk grade (Moderate / High / Very High) | `Moderate` |
| `anomaly_flag` | TEXT | YES | — | NULL = clean; lists triggered anomaly rules | `sharpe_ratio_outlier` |

**Value ranges (dataset):**

| Metric | Min | Max | Mean |
|---|---|---|---|
| `return_1yr_pct` | 4.26% | 24.93% | 14.38% |
| `return_3yr_pct` | 5.14% | 23.39% | 14.09% |
| `sharpe_ratio` | 0.80 | 7.68 | — |
| `beta` | 0.22 | 1.04 | — |
| `max_drawdown_pct` | −33.50% | −2.23% | −19.20% |
| `expense_ratio_pct` | 0.55% | 1.64% | 1.24% |

**Notes:**
- Liquid fund Sharpe ratios (5–8) are much higher than equity funds (0.8–1.1) due to near-zero volatility denominators — expected behaviour
- `max_drawdown_pct` is always ≤ 0 by definition; positive values are data errors and are flagged

---

### 3.4 `fact_aum`

**Description:** Semi-annual AUM snapshots at the AMC (fund house) level — not the individual scheme level. Each row captures the total AUM managed by one AMC on a specific date.

**Row count:** 90 (10 AMCs × 9 snapshot dates)  
**Grain:** One AUM figure per fund house per snapshot date  
**Snapshot dates:** Mar/Sep year-ends from 2022 to 2025, plus Dec 2024 and Dec 2025  
**Source:** `03_aum_by_fund_house.csv`

| Column | Type | Nullable | Constraint | Description | Example |
|---|---|---|---|---|---|
| `aum_sk` | INTEGER | NO | PK | Auto-increment surrogate key | 1 |
| `date_sk` | INTEGER | NO | FK → dim_date | Links to date dimension | 9587 |
| `fund_house` | TEXT | NO | — | AMC name (matches `dim_fund.fund_house`) | `SBI Mutual Fund` |
| `aum_crore` | INTEGER | YES | — | Total AUM in ₹ crore | 6,05,000 |
| `aum_lakh_crore` | REAL | YES | — | Same AUM expressed in ₹ lakh crore (÷100,000) | 6.05 |
| `num_schemes` | INTEGER | YES | — | Total number of schemes managed by the AMC | 186 |

**Unique constraint:** `(fund_house, date_sk)` — one snapshot per AMC per date  
**Indexes:** `date_sk` · `fund_house`

**Notes:**
- `aum_crore` and `aum_lakh_crore` are redundant (same value, different scale); prefer `aum_crore` for arithmetic
- The `fund_house` column is a soft FK to `dim_fund.fund_house` — no enforced constraint because AUM data covers all schemes managed by the AMC, not only the 40 in this dataset
- Snapshot dates: `2022-03-31`, `2022-09-30`, `2023-03-31`, `2023-09-30`, `2024-03-31`, `2024-09-30`, `2024-12-31`, `2025-03-31`, `2025-12-31`

---

## 4. Views

Pre-built JOIN shortcuts for the most common query patterns. All views are read-only and recomputed on every access.

| View | Base Tables | Rows | Description |
|---|---|---|---|
| `v_nav_with_dates` | `fact_nav` + `dim_fund` + `dim_date` | 46,000 | NAV history with full fund metadata and all date columns |
| `v_transactions_full` | `fact_transactions` + `dim_fund` + `dim_date` | 32,778 | Transactions enriched with scheme name, category, and date breakdowns |
| `v_performance_full` | `fact_performance` + `dim_fund` | 40 | All performance metrics with complete fund attributes |
| `v_aum_with_dates` | `fact_aum` + `dim_date` | 90 | AUM snapshots with year/quarter labels |
| `v_monthly_sip_volume` | `fact_transactions` + `dim_date` | 17 | Pre-aggregated monthly SIP counts, totals, and unique investor counts |

**Usage examples:**

```sql
-- Monthly NAV for one scheme
SELECT year_month, AVG(nav) AS avg_nav
FROM   v_nav_with_dates
WHERE  amfi_code = 119551
GROUP  BY year_month;

-- SIP inflow by city tier
SELECT city_tier, year_month, SUM(amount_inr) AS total
FROM   v_transactions_full
WHERE  transaction_type = 'SIP'
GROUP  BY city_tier, year_month;

-- Top schemes by risk-adjusted return
SELECT scheme_name, sharpe_ratio, return_3yr_pct
FROM   v_performance_full
ORDER  BY sharpe_ratio DESC;
```

---

## 5. Source Files

| File | Table(s) | Rows | Description |
|---|---|---|---|
| `data/raw/01_fund_master.csv` | `dim_fund` | 40 | Scheme master registry |
| `data/raw/02_nav_history.csv` | `fact_nav` | 46,000 | Daily NAV per scheme |
| `data/raw/03_aum_by_fund_house.csv` | `fact_aum` | 90 | AMC-level AUM snapshots |
| `data/processed/investor_transactions.csv` | `fact_transactions` | 32,778 | Cleaned investor transactions |
| `data/processed/scheme_performance.csv` | `fact_performance` | 40 | Cleaned performance metrics |
| *(generated)* | `dim_date` | 11,688 | Calendar grid built in `load_to_db.py` |

---

## 6. Business Glossary

| Term | Definition |
|---|---|
| **AMFI** | Association of Mutual Funds in India — the regulatory and self-regulatory body for the Indian mutual fund industry |
| **AMFI Code** | Unique integer assigned by AMFI to each registered mutual fund scheme. Stable and never reused. |
| **Alpha (α)** | The portion of a scheme's return that is attributable to the fund manager's skill, beyond what the benchmark index delivered. Positive alpha = outperformance. |
| **AUM** | Assets Under Management — total market value of all investments managed by a fund or AMC |
| **B30** | Beyond Top 30 — cities outside India's 30 largest by AUM. SEBI provides additional incentives for mobilising investments from B30 locations. |
| **Beta (β)** | Measures a scheme's price sensitivity relative to its benchmark. Beta > 1 = more volatile than the market; Beta < 1 = less volatile. |
| **CAGR** | Compound Annual Growth Rate — the annualised rate of return that would produce the same cumulative return as observed over a multi-year period |
| **Direct Plan** | A mutual fund plan purchased directly from the AMC (no distributor). Has a lower expense ratio than the Regular plan of the same scheme. |
| **Expense Ratio** | Annual fee charged by the AMC as a % of AUM. Covers fund management, distribution, and administrative costs. SEBI caps this at 2.5% for equity and 2.25% for debt schemes. |
| **Exit Load** | A fee charged when an investor redeems units before a minimum holding period (typically 1 year for equity funds). Designed to discourage short-term trading. |
| **Folio** | A unique account number assigned to an investor for each scheme they invest in. One investor can have multiple folios (one per scheme per AMC). |
| **KYC** | Know Your Customer — mandatory identity verification required by SEBI before investing in mutual funds. Status is either Verified or Pending. |
| **Lumpsum** | A one-time investment transaction (as opposed to periodic SIP instalments) |
| **Max Drawdown** | The maximum observed loss from a peak NAV to the subsequent trough, before a new peak is reached. Always expressed as a negative percentage. |
| **NAV** | Net Asset Value — the per-unit market value of a mutual fund scheme, calculated daily as (Total Assets − Liabilities) ÷ Total Units Outstanding |
| **Regular Plan** | A mutual fund plan purchased through a distributor or advisor. Has a higher expense ratio than the Direct plan; the difference is the distributor commission. |
| **SEBI** | Securities and Exchange Board of India — the regulatory authority overseeing mutual funds, capital markets, and investor protection |
| **Sharpe Ratio** | Risk-adjusted return metric: (Scheme Return − Risk-free Rate) ÷ Standard Deviation. Higher is better. Compares schemes across different risk levels. |
| **SIP** | Systematic Investment Plan — a facility to invest a fixed amount at regular intervals (monthly). Enables rupee-cost averaging and financial discipline. |
| **Sortino Ratio** | A variant of the Sharpe ratio that uses only downside deviation (negative volatility) in the denominator. More relevant for loss-averse investors. |
| **Standard Deviation** | A measure of NAV return volatility. Higher std dev = higher risk. Annualised for comparability across schemes. |
| **T30** | Top 30 cities by mutual fund AUM concentration in India (includes Mumbai, Delhi, Bengaluru, etc.) |
| **TRI** | Total Return Index — a benchmark variant that includes dividend reinvestment, making it a fairer comparison for growth-oriented fund returns |
