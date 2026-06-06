"""
load_to_db.py
=============
ETL loader that reads cleaned CSV files, resolves surrogate keys,
and populates the bluestock_mf.db star schema.

Load order (FK-safe)
  1. dim_date          — built from scratch (full calendar grid)
  2. dim_fund          — from 01_fund_master.csv
  3. fact_nav          — from 02_nav_history.csv
  4. fact_transactions — from 08_investor_transactions.csv  (cleaned)
  5. fact_performance  — from 07_scheme_performance.csv     (cleaned)
  6. fact_aum          — from 03_aum_by_fund_house.csv

Usage
  python load_to_db.py                   # default paths
  python load_to_db.py --rebuild         # drop & recreate DB first
  python load_to_db.py --data-dir /path  # override data root
"""

import os
import sys
import logging
import argparse
import sqlite3
from datetime import datetime, date, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text, event

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

# ── Default paths ─────────────────────────────────────────────────────────────

BASE_DIR     = Path(__file__).resolve().parent
DATA_DIR     = BASE_DIR / "data"
DB_PATH      = BASE_DIR / "bluestock_mf.db"
SCHEMA_PATH  = BASE_DIR / "schema.sql"

RAW_DIR      = DATA_DIR / "raw"
PROC_DIR     = DATA_DIR / "processed"

# Source file map
SOURCES = {
    "fund_master":    RAW_DIR  / "01_fund_master.csv",
    "nav_history":    RAW_DIR  / "02_nav_history.csv",
    "aum":            RAW_DIR  / "03_aum_by_fund_house.csv",
    "transactions":   PROC_DIR / "investor_transactions.csv",
    "performance":    PROC_DIR / "scheme_performance.csv",
}

# dim_date covers earliest fund launch (1996) to near future
DATE_RANGE_START = date(1996, 1, 1)
DATE_RANGE_END   = date(2027, 12, 31)

# ── SQLAlchemy engine factory ─────────────────────────────────────────────────

def get_engine(db_path: Path):
    """Create a SQLite engine with FK enforcement and WAL mode."""
    engine = create_engine(f"sqlite:///{db_path}", echo=False, future=True)

    @event.listens_for(engine, "connect")
    def _set_pragmas(conn, _):
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous  = NORMAL")
        conn.execute("PRAGMA cache_size   = -32000")   # 32 MB cache

    return engine


# ── Schema creation ───────────────────────────────────────────────────────────

def create_schema(engine, schema_path: Path) -> None:
    """
    Execute schema.sql using a raw sqlite3 connection.

    sqlite3.executescript() runs the entire SQL file atomically and handles
    multi-statement DDL (CREATE TABLE + CREATE INDEX) correctly — something
    that SQLAlchemy's per-statement execute() cannot do across a transaction
    boundary with SQLite's implicit DDL commits.
    """
    if not schema_path.exists():
        log.error("schema.sql not found at: %s", schema_path)
        sys.exit(1)

    sql = schema_path.read_text(encoding="utf-8")

    # Extract the raw file path from the SQLAlchemy URL
    db_file = str(engine.url).replace("sqlite:///", "")

    try:
        raw = sqlite3.connect(db_file)
        raw.executescript(sql)   # runs all statements; commits at end
        raw.close()
    except sqlite3.Error as e:
        log.error("Schema DDL failed: %s", e)
        raise

    # Count non-comment, non-empty statements for the log message
    stmts = [s.strip() for s in sql.split(";")
             if s.strip() and not s.strip().startswith("--")]
    log.info("Schema applied: %d DDL statements executed.", len(stmts))


def drop_all_tables(engine) -> None:
    """Drop all managed tables in FK-safe (child-first) order."""
    tables = [
        "fact_aum", "fact_performance", "fact_transactions",
        "fact_nav", "dim_fund", "dim_date",
    ]
    views = [
        "v_monthly_sip_volume", "v_aum_with_dates",
        "v_performance_full", "v_transactions_full", "v_nav_with_dates",
    ]
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys = OFF"))
        for v in views:
            conn.execute(text(f"DROP VIEW  IF EXISTS {v}"))
        for t in tables:
            conn.execute(text(f"DROP TABLE IF EXISTS {t}"))
        conn.execute(text("PRAGMA foreign_keys = ON"))
    log.info("All tables and views dropped.")


# ── Lookup helpers ────────────────────────────────────────────────────────────

def _build_fund_sk_map(engine) -> dict[int, int]:
    """Return {amfi_code: fund_sk} from the loaded dim_fund."""
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT amfi_code, fund_sk FROM dim_fund")).fetchall()
    return {row[0]: row[1] for row in rows}


def _build_date_sk_map(engine) -> dict[str, int]:
    """Return {full_date: date_sk} from dim_date."""
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT full_date, date_sk FROM dim_date")).fetchall()
    return {row[0]: row[1] for row in rows}


# ── STEP 1: dim_date ──────────────────────────────────────────────────────────

def load_dim_date(engine) -> int:
    """
    Build and insert dim_date rows for every calendar day from
    DATE_RANGE_START to DATE_RANGE_END.

    Calendar attributes are computed in Python (no SQL date functions needed).
    """
    log.info("Building dim_date: %s → %s …", DATE_RANGE_START, DATE_RANGE_END)

    MONTH_NAMES   = ["January","February","March","April","May","June",
                     "July","August","September","October","November","December"]
    DAY_NAMES     = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"]
    QUARTER_ENDS  = {(3,31),(6,30),(9,30),(12,31)}

    rows = []
    current = DATE_RANGE_START

    while current <= DATE_RANGE_END:
        m   = current.month
        d   = current.day
        y   = current.year
        dow = current.weekday()           # 0=Mon … 6=Sun
        q   = (m - 1) // 3 + 1

        # Last day of the month
        if m == 12:
            next_month_first = date(y + 1, 1, 1)
        else:
            next_month_first = date(y, m + 1, 1)
        is_month_end   = 1 if current == next_month_first - timedelta(days=1) else 0
        is_quarter_end = 1 if (m, d) in QUARTER_ENDS else 0

        rows.append({
            "full_date":      current.strftime("%Y-%m-%d"),
            "day_of_month":   d,
            "day_of_week":    dow,
            "day_name":       DAY_NAMES[dow],
            "week_of_year":   current.isocalendar()[1],
            "month_num":      m,
            "month_name":     MONTH_NAMES[m - 1],
            "quarter_num":    q,
            "quarter_label":  f"Q{q}",
            "year":           y,
            "year_month":     current.strftime("%Y-%m"),
            "year_quarter":   f"{y}-Q{q}",
            "is_weekend":     1 if dow >= 5 else 0,
            "is_month_end":   is_month_end,
            "is_quarter_end": is_quarter_end,
        })
        current += timedelta(days=1)

    df = pd.DataFrame(rows)
    df.to_sql("dim_date", con=engine, if_exists="append", index=False, chunksize=5000)

    log.info("  dim_date: inserted %d rows", len(df))
    return len(df)


# ── STEP 2: dim_fund ──────────────────────────────────────────────────────────

def load_dim_fund(engine, filepath: Path) -> int:
    """
    Load 01_fund_master.csv into dim_fund.
    Strips whitespace, title-cases plan and risk_category.
    """
    log.info("Loading dim_fund from: %s", filepath.name)
    df = pd.read_csv(filepath)

    # Normalise text fields
    for col in df.select_dtypes(include="object").columns:
        df[col] = df[col].str.strip()
    df["plan"]          = df["plan"].str.title()
    df["risk_category"] = df["risk_category"].str.title()

    # Rename to match dim_fund column names (source uses same names here)
    # Drop any columns not in the table (schema is the source of truth)
    dim_cols = [
        "amfi_code","scheme_name","fund_house","category","sub_category",
        "plan","sebi_category_code","benchmark","risk_category",
        "expense_ratio_pct","exit_load_pct","min_sip_amount",
        "min_lumpsum_amount","fund_manager","launch_date",
    ]
    df = df[[c for c in dim_cols if c in df.columns]]

    df.to_sql("dim_fund", con=engine, if_exists="append", index=False)
    log.info("  dim_fund: inserted %d rows", len(df))
    return len(df)


# ── STEP 3: fact_nav ─────────────────────────────────────────────────────────

def load_fact_nav(engine, filepath: Path,
                  fund_map: dict, date_map: dict) -> int:
    """
    Load 02_nav_history.csv into fact_nav.
    Resolves amfi_code → fund_sk and date string → date_sk.
    Rows that cannot be resolved (missing dim keys) are logged and skipped.
    """
    log.info("Loading fact_nav from: %s", filepath.name)
    df = pd.read_csv(filepath, dtype={"amfi_code": int, "nav": float})
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")

    before = len(df)
    df = df.dropna(subset=["date", "nav"])
    df = df[df["nav"] > 0]

    # Resolve surrogate keys
    df["fund_sk"] = df["amfi_code"].map(fund_map)
    df["date_sk"] = df["date"].map(date_map)

    unresolved = df["fund_sk"].isna() | df["date_sk"].isna()
    if unresolved.any():
        log.warning("  fact_nav: %d row(s) with unresolvable FK — skipped.", unresolved.sum())
        df = df[~unresolved]

    df = df.rename(columns={"date": "_date_raw"})   # keep for reference; not inserted
    fact_cols = ["fund_sk", "date_sk", "amfi_code", "nav"]
    df[fact_cols].to_sql(
        "fact_nav", con=engine, if_exists="append",
        index=False, chunksize=5000, method="multi",
    )
    log.info("  fact_nav: inserted %d / %d rows", len(df), before)
    return len(df)


# ── STEP 4: fact_transactions ────────────────────────────────────────────────

def load_fact_transactions(engine, filepath: Path,
                           fund_map: dict, date_map: dict) -> int:
    """
    Load cleaned investor_transactions.csv into fact_transactions.
    Resolves amfi_code → fund_sk and transaction_date → date_sk.
    """
    log.info("Loading fact_transactions from: %s", filepath.name)
    df = pd.read_csv(filepath, low_memory=False)

    # Standardise date to ISO string
    df["transaction_date"] = (
        pd.to_datetime(df["transaction_date"], errors="coerce")
        .dt.strftime("%Y-%m-%d")
    )

    before = len(df)
    df = df.dropna(subset=["transaction_date", "amfi_code", "amount_inr"])
    df = df[df["amount_inr"] > 0]

    # Resolve surrogate keys
    df["fund_sk"] = df["amfi_code"].map(fund_map)
    df["date_sk"] = df["transaction_date"].map(date_map)

    unresolved = df["fund_sk"].isna() | df["date_sk"].isna()
    if unresolved.any():
        log.warning("  fact_transactions: %d row(s) with unresolvable FK — skipped.",
                    unresolved.sum())
        df = df[~unresolved]

    fact_cols = [
        "fund_sk", "date_sk", "investor_id", "amfi_code",
        "transaction_type", "state", "city", "city_tier",
        "age_group", "gender", "payment_mode", "kyc_status",
        "amount_inr", "annual_income_lakh", "anomaly_flag",
    ]
    df[[c for c in fact_cols if c in df.columns]].to_sql(
        "fact_transactions", con=engine, if_exists="append",
        index=False, chunksize=5000, method="multi",
    )
    log.info("  fact_transactions: inserted %d / %d rows", len(df), before)
    return len(df)


# ── STEP 5: fact_performance ─────────────────────────────────────────────────

def load_fact_performance(engine, filepath: Path, fund_map: dict) -> int:
    """
    Load cleaned scheme_performance.csv into fact_performance.
    Resolves amfi_code → fund_sk.
    """
    log.info("Loading fact_performance from: %s", filepath.name)
    df = pd.read_csv(filepath)

    df["fund_sk"] = df["amfi_code"].map(fund_map)

    unresolved = df["fund_sk"].isna()
    if unresolved.any():
        log.warning("  fact_performance: %d row(s) with unresolvable FK — skipped.",
                    unresolved.sum())
        df = df[~unresolved]

    fact_cols = [
        "fund_sk", "amfi_code",
        "return_1yr_pct", "return_3yr_pct", "return_5yr_pct", "benchmark_3yr_pct",
        "alpha", "beta", "sharpe_ratio", "sortino_ratio",
        "std_dev_ann_pct", "max_drawdown_pct",
        "aum_crore", "expense_ratio_pct", "morningstar_rating", "risk_grade",
        "anomaly_flag",
    ]
    df[[c for c in fact_cols if c in df.columns]].to_sql(
        "fact_performance", con=engine, if_exists="append", index=False,
    )
    log.info("  fact_performance: inserted %d rows", len(df))
    return len(df)


# ── STEP 6: fact_aum ─────────────────────────────────────────────────────────

def load_fact_aum(engine, filepath: Path, date_map: dict) -> int:
    """
    Load 03_aum_by_fund_house.csv into fact_aum.
    Resolves snapshot date → date_sk.
    """
    log.info("Loading fact_aum from: %s", filepath.name)
    df = pd.read_csv(filepath)

    df["date"] = (
        pd.to_datetime(df["date"], errors="coerce")
        .dt.strftime("%Y-%m-%d")
    )

    before = len(df)
    df = df.dropna(subset=["date", "fund_house"])

    df["date_sk"] = df["date"].map(date_map)

    unresolved = df["date_sk"].isna()
    if unresolved.any():
        log.warning("  fact_aum: %d row(s) with unresolvable date FK — skipped.",
                    unresolved.sum())
        df = df[~unresolved]

    fact_cols = ["date_sk", "fund_house", "aum_crore", "aum_lakh_crore", "num_schemes"]
    df[[c for c in fact_cols if c in df.columns]].to_sql(
        "fact_aum", con=engine, if_exists="append", index=False,
    )
    log.info("  fact_aum: inserted %d / %d rows", len(df), before)
    return len(df)


# ── Post-load verification ────────────────────────────────────────────────────

def verify(engine, expected: dict[str, int]) -> bool:
    """Compare expected row counts (from DataFrames) with actual DB counts."""
    log.info("\n── Verification ──────────────────────────────────────")
    all_ok = True

    with engine.connect() as conn:
        for table, exp in expected.items():
            try:
                actual = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
                ok     = actual == exp
                mark   = "PASS" if ok else "FAIL"
                if not ok:
                    all_ok = False
                log.info("  [%s] %-22s  expected=%7d  actual=%7d",
                         mark, table, exp, actual)
            except Exception as e:
                log.error("  [ERR]  %-22s  query failed: %s", table, e)
                all_ok = False

    return all_ok


def verify_views(engine) -> None:
    """Spot-check each view returns rows (structural test)."""
    views = [
        "v_nav_with_dates", "v_transactions_full",
        "v_performance_full", "v_aum_with_dates", "v_monthly_sip_volume",
    ]
    log.info("\n── View checks ───────────────────────────────────────")
    with engine.connect() as conn:
        for v in views:
            try:
                n = conn.execute(text(f"SELECT COUNT(*) FROM {v}")).scalar()
                log.info("  [%s] %-28s  %d rows",
                         "PASS" if n > 0 else "WARN", v, n)
            except Exception as e:
                log.error("  [ERR]  %-28s  %s", v, e)


def print_summary(engine) -> None:
    """Print a quick summary of every table in the database."""
    tables = [
        "dim_date", "dim_fund",
        "fact_nav", "fact_transactions", "fact_performance", "fact_aum",
    ]
    log.info("\n── Database summary ──────────────────────────────────")
    log.info("  %-26s  %s", "Table", "Row count")
    log.info("  " + "─" * 38)
    with engine.connect() as conn:
        for t in tables:
            try:
                n = conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar()
                log.info("  %-26s  %9d", t, n)
            except Exception:
                log.info("  %-26s  (not found)", t)


# ── CLI & main ────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Load star schema into bluestock_mf.db",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--db-path",    type=Path, default=DB_PATH,
                   help="Path to the SQLite database file")
    p.add_argument("--schema",     type=Path, default=SCHEMA_PATH,
                   help="Path to schema.sql")
    p.add_argument("--data-dir",   type=Path, default=DATA_DIR,
                   help="Root data directory (expects raw/ and processed/ subdirs)")
    p.add_argument("--rebuild",    action="store_true",
                   help="Drop all tables and reload from scratch")
    return p.parse_args()


def main():
    args  = parse_args()
    start = datetime.now()

    # Override source paths if --data-dir provided
    raw_dir  = args.data_dir / "raw"
    proc_dir = args.data_dir / "processed"

    sources = {
        "fund_master":  raw_dir  / "01_fund_master.csv",
        "nav_history":  raw_dir  / "02_nav_history.csv",
        "aum":          raw_dir  / "03_aum_by_fund_house.csv",
        "transactions": proc_dir / "investor_transactions.csv",
        "performance":  proc_dir / "scheme_performance.csv",
    }

    # Validate sources exist
    missing = [str(p) for p in sources.values() if not p.exists()]
    if missing:
        log.error("Missing source files:\n  %s", "\n  ".join(missing))
        sys.exit(1)

    log.info("═" * 56)
    log.info("  BLUESTOCK MF — STAR SCHEMA LOADER")
    log.info("  DB      : %s", args.db_path.resolve())
    log.info("  Schema  : %s", args.schema.resolve())
    log.info("  Rebuild : %s", args.rebuild)
    log.info("  Started : %s", start.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("═" * 56)

    engine = get_engine(args.db_path)

    # Optional full rebuild
    if args.rebuild and args.db_path.exists():
        log.info("Rebuild mode: dropping all existing tables …")
        drop_all_tables(engine)

    # ── Apply schema ───────────────────────────────────────────
    log.info("\n── Step 0: Apply schema ──────────────────────────────")
    create_schema(engine, args.schema)

    # ── Load dimensions ────────────────────────────────────────
    log.info("\n── Step 1 & 2: Load dimensions ───────────────────────")
    n_dates = load_dim_date(engine)
    n_funds = load_dim_fund(engine, sources["fund_master"])

    # Build in-memory lookup maps (amfi_code → fund_sk, date → date_sk)
    log.info("Building surrogate-key lookup maps …")
    fund_map = _build_fund_sk_map(engine)
    date_map = _build_date_sk_map(engine)
    log.info("  fund_map: %d entries  |  date_map: %d entries",
             len(fund_map), len(date_map))

    # ── Load facts ─────────────────────────────────────────────
    log.info("\n── Steps 3–6: Load facts ─────────────────────────────")
    n_nav   = load_fact_nav(engine,          sources["nav_history"],  fund_map, date_map)
    n_txn   = load_fact_transactions(engine, sources["transactions"], fund_map, date_map)
    n_perf  = load_fact_performance(engine,  sources["performance"],  fund_map)
    n_aum   = load_fact_aum(engine,          sources["aum"],          date_map)

    # ── Verify ─────────────────────────────────────────────────
    log.info("\n── Step 7: Verification ──────────────────────────────")
    expected = {
        "dim_fund":          n_funds,
        "fact_nav":          n_nav,
        "fact_transactions": n_txn,
        "fact_performance":  n_perf,
        "fact_aum":          n_aum,
    }
    all_ok = verify(engine, expected)
    verify_views(engine)
    print_summary(engine)

    # ── Done ───────────────────────────────────────────────────
    elapsed = (datetime.now() - start).total_seconds()
    total   = n_funds + n_nav + n_txn + n_perf + n_aum

    log.info("\n═" * 56)
    log.info("  dim_date rows      : %9d  (full calendar grid)", n_dates)
    log.info("  dim_fund rows      : %9d", n_funds)
    log.info("  fact_nav rows      : %9d", n_nav)
    log.info("  fact_transactions  : %9d", n_txn)
    log.info("  fact_performance   : %9d", n_perf)
    log.info("  fact_aum rows      : %9d", n_aum)
    log.info("  ─────────────────────────────")
    log.info("  Total rows loaded  : %9d", total + n_dates)
    log.info("  Elapsed            : %.2f seconds", elapsed)
    log.info("  Status             : %s", "SUCCESS" if all_ok else "COMPLETED WITH WARNINGS")
    log.info("  Database           : %s", args.db_path.resolve())
    log.info("═" * 56)

    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
