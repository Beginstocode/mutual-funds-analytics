"""
clean_nav_history.py
====================
Cleans nav_history.csv and saves the result to data/processed/nav_history.csv.

Cleaning steps (in order):
  1. Load raw CSV with basic dtype enforcement
  2. Parse date column to datetime
  3. Drop fully duplicate rows
  4. Remove rows with invalid NAV (<= 0 or null)
  5. Reindex to a full business-day calendar per scheme (surfaces hidden gaps)
  6. Forward-fill missing NAV values (carries last known NAV across gaps)
  7. Back-fill any leading NaNs (schemes that start mid-period)
  8. Sort by amfi_code, then date
  9. Final validation — assert no nulls, no non-positive NAV
 10. Save cleaned file + print a summary report

Usage:
    python clean_nav_history.py                          # default paths
    python clean_nav_history.py --input  path/to/file.csv
    python clean_nav_history.py --output path/to/out.csv
    python clean_nav_history.py --no-reindex             # skip gap-filling
"""

import os
import sys
import logging
import argparse
import pandas as pd
from datetime import datetime

# ---------------------------------------------------------------------------
# LOGGING
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DEFAULT PATHS
# ---------------------------------------------------------------------------

DEFAULT_INPUT  = os.path.join("data", "raw", "02_nav_history.csv")
DEFAULT_OUTPUT = os.path.join("data", "processed", "nav_history.csv")

# ---------------------------------------------------------------------------
# STEP 1 — LOAD
# ---------------------------------------------------------------------------

def load_raw(filepath: str) -> pd.DataFrame:
    """
    Read the CSV.  Enforces expected column names and basic dtypes.
    Raises SystemExit if the file is missing or structurally wrong.
    """
    log.info("Loading: %s", filepath)

    if not os.path.isfile(filepath):
        log.error("File not found: %s", filepath)
        sys.exit(1)

    try:
        df = pd.read_csv(
            filepath,
            dtype={"amfi_code": "Int64", "nav": "float64"},
            low_memory=False,
        )
    except Exception as e:
        log.error("Could not read file: %s", e)
        sys.exit(1)

    # Verify required columns exist
    required = {"amfi_code", "date", "nav"}
    missing  = required - set(df.columns)
    if missing:
        log.error("Missing required columns: %s", missing)
        sys.exit(1)

    log.info("Loaded %d rows x %d cols", *df.shape)
    return df

# ---------------------------------------------------------------------------
# STEP 2 — PARSE DATES
# ---------------------------------------------------------------------------

def parse_dates(df: pd.DataFrame) -> pd.DataFrame:
    """
    Convert the 'date' column from string to datetime64.
    Rows where the date cannot be parsed become NaT and are dropped.
    """
    before = len(df)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")

    bad_dates = df["date"].isna().sum()
    if bad_dates:
        log.warning("Dropping %d row(s) with unparseable dates.", bad_dates)
        df = df.dropna(subset=["date"])

    log.info("Dates parsed. Range: %s  ->  %s",
             df["date"].min().date(), df["date"].max().date())
    return df

# ---------------------------------------------------------------------------
# STEP 3 — DROP DUPLICATES
# ---------------------------------------------------------------------------

def drop_duplicates(df: pd.DataFrame) -> pd.DataFrame:
    """
    Remove fully identical rows first, then composite-key duplicates
    (same amfi_code + date).  For composite duplicates, keep the row
    with the highest NAV (conservative: prefer a real value over a zero).
    """
    # 3a. Full row duplicates
    before = len(df)
    df = df.drop_duplicates()
    full_dupes = before - len(df)
    if full_dupes:
        log.warning("Dropped %d fully duplicate row(s).", full_dupes)

    # 3b. Same (amfi_code, date) with different NAV — keep highest
    before = len(df)
    df = (
        df.sort_values("nav", ascending=False)
          .drop_duplicates(subset=["amfi_code", "date"], keep="first")
    )
    key_dupes = before - len(df)
    if key_dupes:
        log.warning(
            "Dropped %d row(s) with duplicate (amfi_code, date) — kept highest NAV.",
            key_dupes,
        )

    log.info("After deduplication: %d rows", len(df))
    return df

# ---------------------------------------------------------------------------
# STEP 4 — REMOVE INVALID NAV ROWS
# ---------------------------------------------------------------------------

def remove_invalid_nav(df: pd.DataFrame) -> pd.DataFrame:
    """
    Drop rows where NAV is null, zero, or negative.
    These are data errors — forward-fill should not be seeded by bad values.
    """
    null_nav = df["nav"].isna().sum()
    bad_nav  = (df["nav"] <= 0).sum()

    if null_nav:
        log.warning("Dropping %d row(s) with null NAV.", null_nav)
        df = df.dropna(subset=["nav"])

    if bad_nav:
        log.warning("Dropping %d row(s) with NAV <= 0.", bad_nav)
        df = df[df["nav"] > 0]

    log.info("After NAV validation: %d rows", len(df))
    return df

# ---------------------------------------------------------------------------
# STEP 5 — REINDEX TO FULL BUSINESS-DAY CALENDAR PER SCHEME
# ---------------------------------------------------------------------------

def reindex_to_business_days(df: pd.DataFrame) -> pd.DataFrame:
    """
    Build a complete business-day date range (Mon–Fri) spanning the full
    period, then reindex each scheme to that range.

    This surfaces hidden gaps — days where a NAV simply wasn't recorded —
    which then get forward-filled in step 6.

    Indian market holidays are not excluded here; the forward-fill in step 6
    will carry the previous NAV across them (standard practice for daily NAV
    reporting where non-trading days often repeat the previous NAV).
    """
    global_min = df["date"].min()
    global_max = df["date"].max()
    full_range = pd.bdate_range(start=global_min, end=global_max, freq="B")

    log.info("Business-day grid: %s to %s (%d days)",
             global_min.date(), global_max.date(), len(full_range))

    # Process scheme by scheme, then concatenate
    pieces = []
    schemes = df["amfi_code"].unique()

    for code in schemes:
        scheme_df = df[df["amfi_code"] == code].set_index("date")

        # Reindex: rows for missing business days are inserted with NaN NAV
        scheme_df = scheme_df.reindex(full_range)

        # Restore amfi_code on newly inserted rows
        scheme_df["amfi_code"] = code
        scheme_df.index.name = "date"
        scheme_df = scheme_df.reset_index()

        pieces.append(scheme_df)

    result = pd.concat(pieces, ignore_index=True)

    newly_inserted = result["nav"].isna().sum()
    if newly_inserted:
        log.info("Reindex inserted %d row(s) for missing business days (will be forward-filled).",
                 newly_inserted)
    else:
        log.info("No missing business days found across all schemes.")

    return result

# ---------------------------------------------------------------------------
# STEP 6 & 7 — FORWARD-FILL THEN BACK-FILL
# ---------------------------------------------------------------------------

def fill_missing_navs(df: pd.DataFrame) -> pd.DataFrame:
    """
    For each scheme independently:
      - Forward-fill: carry the last known NAV forward across gaps.
      - Back-fill: handle schemes that have no NAV on their very first days
        (edge case where a scheme launches mid-period).

    Filling is done per amfi_code so a scheme's NAV never bleeds into another.
    """
    null_before = df["nav"].isna().sum()
    if null_before == 0:
        log.info("No missing NAV values to fill.")
        return df

    df = df.sort_values(["amfi_code", "date"])

    df["nav"] = (
        df.groupby("amfi_code")["nav"]
          .transform(lambda s: s.ffill().bfill())
    )

    null_after = df["nav"].isna().sum()
    filled     = null_before - null_after

    log.info("Forward/back-filled %d NAV value(s). Remaining nulls: %d", filled, null_after)

    if null_after > 0:
        # Schemes with ALL NAVs missing — cannot fill; they will be dropped in validation
        bad_schemes = df[df["nav"].isna()]["amfi_code"].unique()
        log.warning("Could not fill NAV for %d scheme(s) — all values were missing: %s",
                    len(bad_schemes), bad_schemes)

    return df

# ---------------------------------------------------------------------------
# STEP 8 — SORT
# ---------------------------------------------------------------------------

def sort_data(df: pd.DataFrame) -> pd.DataFrame:
    """Sort by amfi_code ascending, then date ascending."""
    df = df.sort_values(["amfi_code", "date"]).reset_index(drop=True)
    log.info("Sorted by amfi_code, date.")
    return df

# ---------------------------------------------------------------------------
# STEP 9 — FINAL VALIDATION
# ---------------------------------------------------------------------------

def validate(df: pd.DataFrame) -> bool:
    """
    Run assertions after all cleaning.
    Logs a WARNING for each issue found.
    Returns True if all checks pass, False otherwise.
    """
    log.info("Running final validation checks...")
    passed = True

    # Check 1: No null values anywhere
    nulls = df.isnull().sum()
    total_nulls = nulls.sum()
    if total_nulls > 0:
        log.warning("FAIL — %d null value(s) remain:\n%s", total_nulls, nulls[nulls > 0])
        passed = False
    else:
        log.info("  [PASS] No null values.")

    # Check 2: NAV always positive
    bad_nav = (df["nav"] <= 0).sum()
    if bad_nav > 0:
        log.warning("FAIL — %d row(s) with NAV <= 0.", bad_nav)
        passed = False
    else:
        log.info("  [PASS] All NAV values > 0.")

    # Check 3: No duplicate (amfi_code, date) pairs
    dupes = df.duplicated(subset=["amfi_code", "date"]).sum()
    if dupes > 0:
        log.warning("FAIL — %d duplicate (amfi_code, date) pair(s).", dupes)
        passed = False
    else:
        log.info("  [PASS] No duplicate (amfi_code, date) pairs.")

    # Check 4: Date column is datetime
    if not pd.api.types.is_datetime64_any_dtype(df["date"]):
        log.warning("FAIL — 'date' column is not datetime dtype (got %s).", df["date"].dtype)
        passed = False
    else:
        log.info("  [PASS] 'date' column is datetime64.")

    # Check 5: Sorted correctly
    expected_order = df.sort_values(["amfi_code", "date"])
    if not df["date"].equals(expected_order["date"]):
        log.warning("FAIL — Data is not sorted by amfi_code, date.")
        passed = False
    else:
        log.info("  [PASS] Data is sorted by amfi_code, date.")

    return passed

# ---------------------------------------------------------------------------
# STEP 10 — SAVE
# ---------------------------------------------------------------------------

def save(df: pd.DataFrame, filepath: str) -> None:
    """Write cleaned DataFrame to CSV. Creates output directory if needed."""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    # Write dates as YYYY-MM-DD strings (human-readable and unambiguous)
    df_out = df.copy()
    df_out["date"] = df_out["date"].dt.strftime("%Y-%m-%d")

    try:
        df_out.to_csv(filepath, index=False)
        size_kb = os.path.getsize(filepath) / 1024
        log.info("Saved: %s  (%d rows, %.1f KB)", filepath, len(df_out), size_kb)
    except Exception as e:
        log.error("Failed to save output: %s", e)
        sys.exit(1)

# ---------------------------------------------------------------------------
# SUMMARY REPORT
# ---------------------------------------------------------------------------

def print_report(raw_df: pd.DataFrame, clean_df: pd.DataFrame) -> None:
    """Print a before/after comparison table."""
    raw_nulls   = raw_df.isnull().sum().sum()
    clean_nulls = clean_df.isnull().sum().sum()
    bad_nav_raw = (raw_df["nav"] <= 0).sum() if "nav" in raw_df.columns else "n/a"

    rows_raw   = len(raw_df)
    rows_clean = len(clean_df)

    date_min = clean_df["date"].min().date()
    date_max = clean_df["date"].max().date()

    schemes     = clean_df["amfi_code"].nunique()
    avg_per_sch = rows_clean / schemes if schemes else 0

    lines = [
        "",
        "=" * 52,
        "  CLEANING SUMMARY",
        "=" * 52,
        f"  {'Metric':<30} {'Before':>9}  {'After':>9}",
        "-" * 52,
        f"  {'Total rows':<30} {rows_raw:>9,}  {rows_clean:>9,}",
        f"  {'Null values':<30} {raw_nulls:>9,}  {clean_nulls:>9,}",
        f"  {'Invalid NAV (<= 0)':<30} {bad_nav_raw:>9}  {'0':>9}",
        "-" * 52,
        f"  Schemes          : {schemes}",
        f"  Rows per scheme  : {avg_per_sch:,.0f}",
        f"  Date range       : {date_min}  to  {date_max}",
        "=" * 52,
    ]
    for line in lines:
        log.info(line)

# ---------------------------------------------------------------------------
# ARGUMENT PARSER
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Clean nav_history.csv",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--input",      default=DEFAULT_INPUT,  help="Path to raw nav_history CSV")
    p.add_argument("--output",     default=DEFAULT_OUTPUT, help="Path for cleaned output CSV")
    p.add_argument("--no-reindex", action="store_true",
                   help="Skip business-day reindexing (faster, but gaps won't be filled)")
    return p.parse_args()

# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    args   = parse_args()
    start  = datetime.now()

    log.info("=" * 52)
    log.info("  NAV HISTORY CLEANER")
    log.info("  Started: %s", start.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("=" * 52)

    # --- Run pipeline --------------------------------------------------------
    df = load_raw(args.input)
    raw_snapshot = df.copy()          # keep a copy for the summary report

    df = parse_dates(df)
    df = drop_duplicates(df)
    df = remove_invalid_nav(df)

    if not args.no_reindex:
        df = reindex_to_business_days(df)

    df = fill_missing_navs(df)
    df = sort_data(df)

    ok = validate(df)
    if not ok:
        log.warning("Validation found issues. Saving anyway — review the warnings above.")

    save(df, args.output)

    # --- Report --------------------------------------------------------------
    print_report(raw_snapshot, df)

    elapsed = (datetime.now() - start).total_seconds()
    log.info("  Done in %.2f seconds.  Status: %s",
             elapsed, "SUCCESS" if ok else "COMPLETED WITH WARNINGS")
    log.info("=" * 52)

    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
