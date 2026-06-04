"""
data_ingestion.py
=================
Loads all 10 mutual fund CSVs, cleans them, and saves them into:
  - data/cleaned/       (cleaned CSVs)
  - data/mf_analytics.db  (SQLite database)

Usage:
    python data_ingestion.py

Expected folder layout:
    data/
      raw/
        01_fund_master.csv
        02_nav_history.csv
        ... (all 10 CSVs)
"""

import os
import logging
import sqlite3
import pandas as pd
from datetime import datetime

# ---------------------------------------------------------------------------
# LOGGING SETUP
# ---------------------------------------------------------------------------

os.makedirs("logs", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(),                        # print to console
        logging.FileHandler("logs/ingestion.log"),      # write to file
    ],
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CONFIG — edit paths here if your layout differs
# ---------------------------------------------------------------------------

RAW_DIR     = os.path.join("data", "raw")
CLEANED_DIR = os.path.join("data", "cleaned")
DB_PATH     = os.path.join("data", "mf_analytics.db")

# Maps each CSV filename to the SQLite table it will be stored in
CSV_TABLE_MAP = {
    "01_fund_master.csv":           "fund_master",
    "02_nav_history.csv":           "nav_history",
    "03_aum_by_fund_house.csv":     "aum_by_fund_house",
    "04_monthly_sip_inflows.csv":   "monthly_sip_inflows",
    "05_category_inflows.csv":      "category_inflows",
    "06_industry_folio_count.csv":  "industry_folio_count",
    "07_scheme_performance.csv":    "scheme_performance",
    "08_investor_transactions.csv": "investor_transactions",
    "09_portfolio_holdings.csv":    "portfolio_holdings",
    "10_benchmark_indices.csv":     "benchmark_indices",
}

# fund_master must be first (other tables reference its amfi_code)
LOAD_ORDER = [
    "fund_master", "nav_history", "aum_by_fund_house",
    "monthly_sip_inflows", "category_inflows", "industry_folio_count",
    "scheme_performance", "investor_transactions",
    "portfolio_holdings", "benchmark_indices",
]

# ---------------------------------------------------------------------------
# STEP 1 — LOAD CSV
# ---------------------------------------------------------------------------

def load_csv(filepath):
    """Read one CSV and return a DataFrame. Returns None on any failure."""
    try:
        df = pd.read_csv(filepath, low_memory=False)
        log.info("  Loaded %-45s -> %6d rows x %d cols",
                 os.path.basename(filepath), *df.shape)
        return df
    except FileNotFoundError:
        log.error("  File not found: %s", filepath)
    except Exception as e:
        log.error("  Failed to read %s — %s", os.path.basename(filepath), e)
    return None

# ---------------------------------------------------------------------------
# STEP 2 — CLEAN
# ---------------------------------------------------------------------------

def clean_dataframe(df, table_name):
    """
    Generic cleaning applied to every table:
      1. Strip leading/trailing whitespace from text columns
      2. Drop fully duplicate rows
      3. Parse any column whose name contains 'date' or equals 'month'
      4. Remove rows with invalid values in key numeric columns
         (negative NAV, zero transaction amounts, negative index prices)
    """
    original_len = len(df)

    # 1. Strip whitespace from text columns
    text_cols = df.select_dtypes(include="object").columns
    df[text_cols] = df[text_cols].apply(lambda col: col.str.strip())

    # 2. Drop fully duplicate rows
    df = df.drop_duplicates()
    dropped = original_len - len(df)
    if dropped > 0:
        log.warning("  [%s] Dropped %d duplicate rows", table_name, dropped)

    # 3. Parse date / month columns
    for col in df.columns:
        if "date" in col.lower() or col.lower() == "month":
            try:
                df[col] = pd.to_datetime(df[col], errors="coerce")
            except Exception:
                pass  # leave unchanged if parsing fails

    # 4. Remove rows with invalid numeric values
    numeric_guards = {
        "nav_history":           ("nav",        lambda x: x > 0),
        "investor_transactions": ("amount_inr",  lambda x: x > 0),
        "benchmark_indices":     ("close_value", lambda x: x > 0),
    }
    if table_name in numeric_guards:
        col, is_valid = numeric_guards[table_name]
        if col in df.columns:
            bad = ~is_valid(df[col])
            if bad.any():
                log.warning("  [%s] Removing %d rows where '%s' is invalid",
                            table_name, bad.sum(), col)
                df = df[~bad]

    # 5. Note expected NULLs so they don't look like data errors
    if table_name == "monthly_sip_inflows" and "yoy_growth_pct" in df.columns:
        n = df["yoy_growth_pct"].isna().sum()
        if n:
            log.info("  [%s] %d NULLs in yoy_growth_pct — expected (no prior-year base for 2022)",
                     table_name, n)

    log.info("  [%s] Clean done -> %d rows", table_name, len(df))
    return df

# ---------------------------------------------------------------------------
# STEP 3 — SAVE CLEANED CSV
# ---------------------------------------------------------------------------

def save_cleaned_csv(df, table_name, cleaned_dir):
    """Write cleaned DataFrame to data/cleaned/<table_name>.csv"""
    os.makedirs(cleaned_dir, exist_ok=True)
    path = os.path.join(cleaned_dir, f"{table_name}.csv")
    try:
        df.to_csv(path, index=False)
        log.info("  [%s] Saved -> %s", table_name, path)
    except Exception as e:
        log.error("  [%s] Could not save cleaned CSV — %s", table_name, e)

# ---------------------------------------------------------------------------
# STEP 4 — CREATE SQLite TABLES (explicit DDL)
# ---------------------------------------------------------------------------

DDL = {
    "fund_master": """
        CREATE TABLE IF NOT EXISTS fund_master (
            amfi_code           INTEGER PRIMARY KEY,
            fund_house          TEXT,
            scheme_name         TEXT,
            category            TEXT,
            sub_category        TEXT,
            plan                TEXT,
            launch_date         TEXT,
            benchmark           TEXT,
            expense_ratio_pct   REAL,
            exit_load_pct       REAL,
            min_sip_amount      INTEGER,
            min_lumpsum_amount  INTEGER,
            fund_manager        TEXT,
            risk_category       TEXT,
            sebi_category_code  TEXT
        )""",
    "nav_history": """
        CREATE TABLE IF NOT EXISTS nav_history (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            amfi_code INTEGER,
            date      TEXT,
            nav       REAL,
            UNIQUE(amfi_code, date),
            FOREIGN KEY (amfi_code) REFERENCES fund_master(amfi_code)
        )""",
    "aum_by_fund_house": """
        CREATE TABLE IF NOT EXISTS aum_by_fund_house (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT,
            fund_house      TEXT,
            aum_lakh_crore  REAL,
            aum_crore       INTEGER,
            num_schemes     INTEGER,
            UNIQUE(date, fund_house)
        )""",
    "monthly_sip_inflows": """
        CREATE TABLE IF NOT EXISTS monthly_sip_inflows (
            month                       TEXT PRIMARY KEY,
            sip_inflow_crore            INTEGER,
            active_sip_accounts_crore   REAL,
            new_sip_accounts_lakh       REAL,
            sip_aum_lakh_crore          REAL,
            yoy_growth_pct              REAL
        )""",
    "category_inflows": """
        CREATE TABLE IF NOT EXISTS category_inflows (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            month            TEXT,
            category         TEXT,
            net_inflow_crore REAL,
            UNIQUE(month, category)
        )""",
    "industry_folio_count": """
        CREATE TABLE IF NOT EXISTS industry_folio_count (
            month                TEXT PRIMARY KEY,
            total_folios_crore   REAL,
            equity_folios_crore  REAL,
            debt_folios_crore    REAL,
            hybrid_folios_crore  REAL,
            others_folios_crore  REAL
        )""",
    "scheme_performance": """
        CREATE TABLE IF NOT EXISTS scheme_performance (
            amfi_code           INTEGER PRIMARY KEY,
            scheme_name         TEXT,
            fund_house          TEXT,
            category            TEXT,
            plan                TEXT,
            return_1yr_pct      REAL,
            return_3yr_pct      REAL,
            return_5yr_pct      REAL,
            benchmark_3yr_pct   REAL,
            alpha               REAL,
            beta                REAL,
            sharpe_ratio        REAL,
            sortino_ratio       REAL,
            std_dev_ann_pct     REAL,
            max_drawdown_pct    REAL,
            aum_crore           INTEGER,
            expense_ratio_pct   REAL,
            morningstar_rating  INTEGER,
            risk_grade          TEXT,
            FOREIGN KEY (amfi_code) REFERENCES fund_master(amfi_code)
        )""",
    "investor_transactions": """
        CREATE TABLE IF NOT EXISTS investor_transactions (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            investor_id         TEXT,
            transaction_date    TEXT,
            amfi_code           INTEGER,
            transaction_type    TEXT,
            amount_inr          INTEGER,
            state               TEXT,
            city                TEXT,
            city_tier           TEXT,
            age_group           TEXT,
            gender              TEXT,
            annual_income_lakh  REAL,
            payment_mode        TEXT,
            kyc_status          TEXT,
            FOREIGN KEY (amfi_code) REFERENCES fund_master(amfi_code)
        )""",
    "portfolio_holdings": """
        CREATE TABLE IF NOT EXISTS portfolio_holdings (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            amfi_code         INTEGER,
            stock_symbol      TEXT,
            stock_name        TEXT,
            sector            TEXT,
            weight_pct        REAL,
            market_value_cr   REAL,
            current_price_inr REAL,
            portfolio_date    TEXT,
            UNIQUE(amfi_code, stock_symbol),
            FOREIGN KEY (amfi_code) REFERENCES fund_master(amfi_code)
        )""",
    "benchmark_indices": """
        CREATE TABLE IF NOT EXISTS benchmark_indices (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            date        TEXT,
            index_name  TEXT,
            close_value REAL,
            UNIQUE(date, index_name)
        )""",
}


def create_tables(conn):
    """Run all CREATE TABLE statements in FK-safe order."""
    conn.execute("PRAGMA foreign_keys = ON")
    for table in LOAD_ORDER:
        conn.execute(DDL[table])
    conn.commit()
    log.info("All tables created (or already exist).")

# ---------------------------------------------------------------------------
# STEP 5 — WRITE DataFrame TO SQLite
# ---------------------------------------------------------------------------

def load_to_sqlite(df, table_name, conn):
    """Insert a cleaned DataFrame into the named SQLite table."""
    if df is None or df.empty:
        log.warning("  [%s] Nothing to insert — skipping.", table_name)
        return 0

    # Convert datetime columns back to ISO strings (SQLite stores dates as TEXT)
    for col in df.select_dtypes(include=["datetime64[ns]"]).columns:
        df[col] = df[col].dt.strftime("%Y-%m-%d")

    try:
        df.to_sql(
            name=table_name,
            con=conn,
            if_exists="append",   # change to "replace" to overwrite on each run
            index=False,
            chunksize=5000,
            method="multi",
        )
        log.info("  [%s] Inserted %d rows", table_name, len(df))
        return len(df)
    except Exception as e:
        log.error("  [%s] Insert failed — %s", table_name, e)
        return 0

# ---------------------------------------------------------------------------
# STEP 6 — VERIFY (row-count check after loading)
# ---------------------------------------------------------------------------

def verify_load(conn, expected_counts):
    """Check that each table in the DB contains the expected number of rows."""
    log.info("\n--- Verification ---")
    all_ok = True
    for table, expected in expected_counts.items():
        try:
            actual = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            ok = actual == expected
            if not ok:
                all_ok = False
            mark = "OK" if ok else "MISMATCH"
            log.info("  %-30s  expected=%6d  actual=%6d  [%s]",
                     table, expected, actual, mark)
        except Exception as e:
            log.error("  %-30s  query failed — %s", table, e)
            all_ok = False
    return all_ok

# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    start = datetime.now()
    log.info("=" * 60)
    log.info("MF ANALYTICS — DATA INGESTION PIPELINE")
    log.info("Started: %s", start.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("=" * 60)

    # Guard: make sure raw folder exists
    if not os.path.isdir(RAW_DIR):
        log.error("Raw data folder not found: '%s'", RAW_DIR)
        log.error("Create the folder and place your CSVs there, then re-run.")
        return

    # ---- Phase 1: Load and clean ----------------------------------------
    log.info("\n--- Phase 1: Load and Clean ---")
    cleaned = {}   # table_name -> cleaned DataFrame

    for csv_file, table_name in CSV_TABLE_MAP.items():
        path = os.path.join(RAW_DIR, csv_file)
        df = load_csv(path)
        if df is None:
            continue
        df = clean_dataframe(df, table_name)
        save_cleaned_csv(df, table_name, CLEANED_DIR)
        cleaned[table_name] = df

    log.info("\n%d / %d files loaded successfully.", len(cleaned), len(CSV_TABLE_MAP))

    # ---- Phase 2: Database -----------------------------------------------
    log.info("\n--- Phase 2: Load into SQLite ---")
    log.info("Database: %s", os.path.abspath(DB_PATH))

    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("PRAGMA foreign_keys = ON")
        create_tables(conn)

        rows_loaded = {}
        for table_name in LOAD_ORDER:
            df = cleaned.get(table_name)
            if df is not None:
                rows_loaded[table_name] = load_to_sqlite(df, table_name, conn)

        conn.commit()

    except sqlite3.Error as e:
        log.error("Database error: %s", e)
        return
    finally:
        conn.close()

    # ---- Phase 3: Verify -------------------------------------------------
    verify_conn = sqlite3.connect(DB_PATH)
    all_ok = verify_load(verify_conn, {t: len(df) for t, df in cleaned.items()})
    verify_conn.close()

    # ---- Summary ---------------------------------------------------------
    elapsed = (datetime.now() - start).total_seconds()
    log.info("\n--- Summary ---")
    log.info("  Tables  : %d loaded", len(rows_loaded))
    log.info("  Rows    : %d total", sum(rows_loaded.values()))
    log.info("  Time    : %.1f seconds", elapsed)
    log.info("  Status  : %s", "SUCCESS" if all_ok else "COMPLETED WITH WARNINGS")
    log.info("=" * 60)


if __name__ == "__main__":
    main()
