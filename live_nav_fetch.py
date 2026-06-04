"""
live_nav_fetch.py
=================
Fetches the latest NAV for all schemes in fund_master from the AMFI
public API (https://api.mfapi.in), compares against the last stored NAV,
and saves the results.

Output:
  - data/live_nav_latest.csv    (all fetched NAVs)
  - data/nav_changes.csv        (only schemes where NAV changed)
  - Appends new rows to the nav_history table in SQLite (optional)

Usage:
    python live_nav_fetch.py                   # fetch all 40 schemes
    python live_nav_fetch.py --save-to-db      # also update SQLite
    python live_nav_fetch.py --codes 119551 119552  # specific schemes only

API used:
    https://api.mfapi.in/mf/{amfi_code}/latest
    Free, no authentication needed, returns JSON.

    Example response:
    {
      "meta": { "scheme_name": "SBI Bluechip Fund ...", ... },
      "data": [ {"date": "03-06-2026", "nav": "72.4521"} ]
    }
"""

import os
import time
import logging
import sqlite3
import argparse
import requests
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
        logging.StreamHandler(),
        logging.FileHandler("logs/live_nav_fetch.log"),
    ],
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

DB_PATH         = os.path.join("data", "mf_analytics.db")
MASTER_CSV      = os.path.join("data", "raw", "01_fund_master.csv")
OUTPUT_CSV      = os.path.join("data", "live_nav_latest.csv")
CHANGES_CSV     = os.path.join("data", "nav_changes.csv")

API_BASE_URL    = "https://api.mfapi.in/mf"
REQUEST_TIMEOUT = 10      # seconds to wait per API call
SLEEP_BETWEEN   = 0.3     # seconds between requests (be polite to the API)
MAX_RETRIES     = 3       # retry a failed request this many times

# ---------------------------------------------------------------------------
# STEP 1 — GET THE LIST OF AMFI CODES TO FETCH
# ---------------------------------------------------------------------------

def get_amfi_codes(specific_codes=None):
    """
    Returns a list of (amfi_code, scheme_name) tuples.

    Priority:
      1. If --codes were passed on the command line, use those.
      2. If the SQLite DB exists, read fund_master from it.
      3. Fall back to reading the raw CSV.
    """
    # Use specific codes if provided
    if specific_codes:
        return [(code, f"Scheme {code}") for code in specific_codes]

    # Try SQLite first
    if os.path.isfile(DB_PATH):
        try:
            conn = sqlite3.connect(DB_PATH)
            rows = conn.execute(
                "SELECT amfi_code, scheme_name FROM fund_master ORDER BY amfi_code"
            ).fetchall()
            conn.close()
            log.info("Loaded %d AMFI codes from database.", len(rows))
            return rows
        except sqlite3.Error as e:
            log.warning("Could not read from DB (%s) — falling back to CSV.", e)

    # Fall back to CSV
    if os.path.isfile(MASTER_CSV):
        try:
            df = pd.read_csv(MASTER_CSV, usecols=["amfi_code", "scheme_name"])
            rows = list(df.itertuples(index=False, name=None))
            log.info("Loaded %d AMFI codes from CSV.", len(rows))
            return rows
        except Exception as e:
            log.error("Could not read fund master CSV: %s", e)

    log.error("No source for AMFI codes found. Run data_ingestion.py first.")
    return []

# ---------------------------------------------------------------------------
# STEP 2 — FETCH NAV FROM AMFI API
# ---------------------------------------------------------------------------

def fetch_nav(amfi_code):
    """
    Call the AMFI API for one scheme and return (date_str, nav_float).
    Returns (None, None) on failure after all retries.

    API: https://api.mfapi.in/mf/{amfi_code}/latest
    Response:
        {
          "meta": { "scheme_name": "...", "fund_house": "...", ... },
          "data": [ {"date": "03-06-2026", "nav": "72.4521"} ]
        }
    """
    url = f"{API_BASE_URL}/{amfi_code}/latest"

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()   # raises for 4xx / 5xx status codes

            payload = response.json()

            # Validate response structure
            if "data" not in payload or not payload["data"]:
                log.warning("  [%s] Empty data in API response.", amfi_code)
                return None, None

            latest = payload["data"][0]   # most recent NAV entry
            nav_date = latest.get("date")  # format: "DD-MM-YYYY"
            nav_val  = latest.get("nav")

            if nav_date is None or nav_val is None:
                log.warning("  [%s] Missing date or nav in response: %s", amfi_code, latest)
                return None, None

            # Convert "03-06-2026" -> "2026-06-03" (ISO format)
            nav_date_iso = datetime.strptime(nav_date, "%d-%m-%Y").strftime("%Y-%m-%d")
            return nav_date_iso, float(nav_val)

        except requests.exceptions.ConnectionError:
            log.warning("  [%s] Connection error (attempt %d/%d).", amfi_code, attempt, MAX_RETRIES)
        except requests.exceptions.Timeout:
            log.warning("  [%s] Request timed out (attempt %d/%d).", amfi_code, attempt, MAX_RETRIES)
        except requests.exceptions.HTTPError as e:
            log.warning("  [%s] HTTP error: %s (attempt %d/%d).", amfi_code, e, attempt, MAX_RETRIES)
        except (ValueError, KeyError) as e:
            log.warning("  [%s] Failed to parse response: %s", amfi_code, e)
            return None, None   # parsing errors won't be fixed by retrying

        if attempt < MAX_RETRIES:
            log.info("  [%s] Retrying in 2 seconds...", amfi_code)
            time.sleep(2)

    log.error("  [%s] All %d attempts failed.", amfi_code, MAX_RETRIES)
    return None, None

# ---------------------------------------------------------------------------
# STEP 3 — LOAD LAST STORED NAV FROM DB (for comparison)
# ---------------------------------------------------------------------------

def get_last_stored_navs():
    """
    Returns a dict of {amfi_code: (date, nav)} from the nav_history table.
    This is the most recent NAV we already have stored.
    Returns an empty dict if the database does not exist.
    """
    if not os.path.isfile(DB_PATH):
        log.info("No database found — no prior NAVs to compare against.")
        return {}

    try:
        conn = sqlite3.connect(DB_PATH)
        # Get the latest date's NAV for each scheme
        rows = conn.execute("""
            SELECT amfi_code, date, nav
            FROM nav_history
            WHERE (amfi_code, date) IN (
                SELECT amfi_code, MAX(date)
                FROM nav_history
                GROUP BY amfi_code
            )
        """).fetchall()
        conn.close()
        log.info("Loaded last stored NAV for %d schemes from database.", len(rows))
        return {row[0]: (row[1], row[2]) for row in rows}
    except sqlite3.Error as e:
        log.warning("Could not load stored NAVs: %s", e)
        return {}

# ---------------------------------------------------------------------------
# STEP 4 — SAVE NEW NAVs TO SQLite (optional)
# ---------------------------------------------------------------------------

def save_new_navs_to_db(new_rows):
    """
    Insert new NAV rows into nav_history.
    Skips any row that already exists (amfi_code + date are UNIQUE).

    new_rows: list of (amfi_code, date, nav) tuples
    """
    if not new_rows:
        log.info("No new NAVs to write to database.")
        return

    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("PRAGMA foreign_keys = ON")

        # INSERT OR IGNORE skips duplicates silently
        conn.executemany(
            "INSERT OR IGNORE INTO nav_history (amfi_code, date, nav) VALUES (?, ?, ?)",
            new_rows,
        )
        conn.commit()
        log.info("Saved %d new NAV rows to nav_history table.", len(new_rows))
        conn.close()
    except sqlite3.Error as e:
        log.error("Failed to save to database: %s", e)

# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Fetch live NAVs from AMFI API")
    parser.add_argument(
        "--codes", nargs="+", type=int, default=None,
        help="Optional: specific AMFI codes to fetch, e.g. --codes 119551 119552"
    )
    parser.add_argument(
        "--save-to-db", action="store_true",
        help="Append newly fetched NAVs to the SQLite nav_history table"
    )
    args = parser.parse_args()

    start = datetime.now()
    log.info("=" * 60)
    log.info("LIVE NAV FETCH")
    log.info("Started: %s", start.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("=" * 60)

    # 1. Get list of schemes to fetch
    schemes = get_amfi_codes(args.codes)
    if not schemes:
        log.error("No schemes to fetch. Exiting.")
        return

    log.info("Will fetch NAV for %d schemes.", len(schemes))

    # 2. Load last stored NAVs (for change detection)
    stored = get_last_stored_navs()

    # 3. Fetch from API
    log.info("\n--- Fetching NAVs ---")
    results  = []   # all fetched rows
    new_rows = []   # rows where NAV changed or is new (for DB insert)
    changes  = []   # rows with a change (for the changes CSV)

    success_count = 0
    fail_count    = 0

    for amfi_code, scheme_name in schemes:
        nav_date, nav_val = fetch_nav(amfi_code)

        if nav_date is None:
            fail_count += 1
            log.warning("  SKIP %-10s %s", amfi_code, scheme_name)
            continue

        success_count += 1

        # Build result row
        row = {
            "amfi_code":   amfi_code,
            "scheme_name": scheme_name,
            "nav_date":    nav_date,
            "nav":         nav_val,
            "fetched_at":  datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        # Compare with stored NAV
        prev = stored.get(amfi_code)
        if prev:
            prev_date, prev_nav = prev
            row["prev_date"] = prev_date
            row["prev_nav"]  = prev_nav
            row["change"]    = round(nav_val - prev_nav, 4)
            row["change_pct"]= round((nav_val - prev_nav) / prev_nav * 100, 4) if prev_nav else None

            if nav_date > prev_date:
                new_rows.append((amfi_code, nav_date, nav_val))
                if row["change"] != 0:
                    changes.append(row)
                    log.info("  OK  %-10s  NAV=%-10.4f  change=%+.4f (%+.2f%%)",
                             amfi_code, nav_val, row["change"], row["change_pct"] or 0)
                else:
                    log.info("  OK  %-10s  NAV=%-10.4f  (no change)", amfi_code, nav_val)
            else:
                log.info("  OK  %-10s  NAV=%-10.4f  (already up to date)", amfi_code, nav_val)
        else:
            row["prev_date"] = None
            row["prev_nav"]  = None
            row["change"]    = None
            row["change_pct"]= None
            new_rows.append((amfi_code, nav_date, nav_val))
            log.info("  NEW %-10s  NAV=%-10.4f  %s", amfi_code, nav_val, scheme_name)

        results.append(row)

        # Pause between requests so we don't hammer the API
        time.sleep(SLEEP_BETWEEN)

    # 4. Save output CSVs
    log.info("\n--- Saving Output ---")
    os.makedirs("data", exist_ok=True)

    if results:
        df_all = pd.DataFrame(results)
        df_all.to_csv(OUTPUT_CSV, index=False)
        log.info("All fetched NAVs saved to: %s (%d rows)", OUTPUT_CSV, len(df_all))

    if changes:
        df_changes = pd.DataFrame(changes)
        df_changes.to_csv(CHANGES_CSV, index=False)
        log.info("NAV changes saved to: %s (%d schemes changed)", CHANGES_CSV, len(df_changes))
    else:
        log.info("No NAV changes detected.")

    # 5. Optionally save new rows to SQLite
    if args.save_to_db:
        log.info("\n--- Saving to Database ---")
        save_new_navs_to_db(new_rows)

    # 6. Summary
    elapsed = (datetime.now() - start).total_seconds()
    log.info("\n--- Summary ---")
    log.info("  Schemes attempted : %d", len(schemes))
    log.info("  Successful fetches: %d", success_count)
    log.info("  Failed fetches    : %d", fail_count)
    log.info("  New / changed NAVs: %d", len(new_rows))
    log.info("  Time taken        : %.1f seconds", elapsed)
    log.info("=" * 60)


if __name__ == "__main__":
    main()
