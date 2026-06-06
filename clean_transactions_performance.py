"""
clean_transactions_performance.py
==================================
Cleans two CSV files and saves results to data/processed/.

  Input  → data/raw/08_investor_transactions.csv
  Output → data/processed/investor_transactions.csv

  Input  → data/raw/07_scheme_performance.csv
  Output → data/processed/scheme_performance.csv

Cleaning steps
--------------
investor_transactions
  1.  Parse transaction_date to datetime
  2.  Standardize transaction_type  (SIP / Lumpsum / Redemption)
  3.  Validate amount_inr > 0
  4.  Validate kyc_status enum  (Verified / Pending)
  5.  Standardize gender, payment_mode, city_tier
  6.  Validate annual_income_lakh >= 0
  7.  Flag amount anomalies per transaction type (IQR method)
  8.  Drop full duplicates

scheme_performance
  1.  Validate return columns are numeric and finite
  2.  Check expense_ratio_pct in [0.1, 2.5]
  3.  Validate morningstar_rating in [1, 5]
  4.  Validate max_drawdown_pct <= 0
  5.  Validate std_dev_ann_pct > 0
  6.  Validate beta > 0
  7.  Flag performance anomalies (Sharpe, alpha z-score)
  8.  Standardize plan / risk_grade text
  9.  Drop full duplicates

Usage
-----
    python clean_transactions_performance.py           # default paths
    python clean_transactions_performance.py --txn-input  path/to/transactions.csv
    python clean_transactions_performance.py --perf-input path/to/performance.csv
    python clean_transactions_performance.py --output-dir path/to/output/
"""

import os
import sys
import logging
import argparse
import numpy  as np
import pandas as pd
from datetime import datetime

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

# ── Default paths ─────────────────────────────────────────────────────────────

DEFAULT_TXN_INPUT  = os.path.join("data", "raw", "08_investor_transactions.csv")
DEFAULT_PERF_INPUT = os.path.join("data", "raw", "07_scheme_performance.csv")
DEFAULT_OUTPUT_DIR = os.path.join("data", "processed")

# ── Enum definitions (single source of truth) ─────────────────────────────────

VALID_TRANSACTION_TYPES = {"SIP", "Lumpsum", "Redemption"}
VALID_KYC_STATUSES      = {"Verified", "Pending"}
VALID_GENDERS           = {"Male", "Female", "Other"}
VALID_CITY_TIERS        = {"T30", "B30"}
VALID_PAYMENT_MODES     = {"UPI", "Cheque", "Mandate", "Net Banking", "NEFT"}
VALID_RISK_GRADES       = {"Low", "Moderate", "Moderately High", "High", "Very High"}
VALID_PLANS             = {"Regular", "Direct"}

# Canonical mappings for common dirty variants
TRANSACTION_TYPE_MAP = {
    "sip":        "SIP",
    "lumpsum":    "Lumpsum",
    "lump sum":   "Lumpsum",
    "lump_sum":   "Lumpsum",
    "redemption": "Redemption",
    "redeem":     "Redemption",
    "switch in":  "Lumpsum",
    "switch out": "Redemption",
}

# ── Shared utilities ──────────────────────────────────────────────────────────

def load_csv(filepath: str, name: str) -> pd.DataFrame:
    """Read CSV or exit with a clear error message."""
    log.info("[%s] Loading: %s", name, filepath)
    if not os.path.isfile(filepath):
        log.error("[%s] File not found: %s", name, filepath)
        sys.exit(1)
    try:
        df = pd.read_csv(filepath, low_memory=False)
        log.info("[%s] Loaded %d rows × %d cols", name, *df.shape)
        return df
    except Exception as e:
        log.error("[%s] Read failed: %s", name, e)
        sys.exit(1)


def save_csv(df: pd.DataFrame, out_dir: str, filename: str, name: str) -> None:
    """Save DataFrame to out_dir/filename, creating directories as needed."""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename)
    try:
        df.to_csv(path, index=False)
        size_kb = os.path.getsize(path) / 1024
        log.info("[%s] Saved → %s  (%d rows, %.1f KB)", name, path, len(df), size_kb)
    except Exception as e:
        log.error("[%s] Save failed: %s", name, e)


def flag_column(df: pd.DataFrame, condition: pd.Series, flag_col: str, reason: str) -> pd.DataFrame:
    """
    Set df[flag_col] = reason for rows matching `condition`.
    If the flag column already has a value, appends with ' | '.
    """
    if flag_col not in df.columns:
        df[flag_col] = ""
    existing = df.loc[condition, flag_col]
    df.loc[condition, flag_col] = existing.apply(
        lambda v: reason if v == "" else f"{v} | {reason}"
    )
    return df


def iqr_bounds(series: pd.Series, k: float = 1.5):
    """Return (lower, upper) IQR-based outlier bounds."""
    q1, q3 = series.quantile(0.25), series.quantile(0.75)
    iqr    = q3 - q1
    return q1 - k * iqr, q3 + k * iqr


def zscore_outliers(series: pd.Series, threshold: float = 3.0) -> pd.Series:
    """Return boolean mask: True where |z-score| > threshold."""
    mean, std = series.mean(), series.std()
    if std == 0:
        return pd.Series(False, index=series.index)
    return ((series - mean).abs() / std) > threshold


# ══════════════════════════════════════════════════════════════════════════════
# INVESTOR TRANSACTIONS
# ══════════════════════════════════════════════════════════════════════════════

def clean_investor_transactions(df: pd.DataFrame) -> pd.DataFrame:
    """Apply all cleaning and flagging steps to investor_transactions."""
    name = "transactions"
    df   = df.copy()
    df["anomaly_flag"] = ""        # accumulates all flag reasons in one column

    # ── Step 1 : Parse transaction_date ──────────────────────────────────────
    log.info("[%s] Step 1/8 — Parsing dates", name)

    df["transaction_date"] = pd.to_datetime(df["transaction_date"], errors="coerce")

    unparseable = df["transaction_date"].isna().sum()
    if unparseable:
        log.warning("[%s]   %d unparseable date(s) — rows will be flagged", name, unparseable)
        df = flag_column(df, df["transaction_date"].isna(), "anomaly_flag", "unparseable_date")

    log.info("[%s]   Date range: %s → %s",
             name,
             df["transaction_date"].min().date() if not df["transaction_date"].isna().all() else "n/a",
             df["transaction_date"].max().date() if not df["transaction_date"].isna().all() else "n/a")

    # ── Step 2 : Standardize transaction_type ────────────────────────────────
    log.info("[%s] Step 2/8 — Standardizing transaction_type", name)

    # Normalise via lookup map (case-insensitive, strip whitespace)
    raw_types = df["transaction_type"].str.strip()
    df["transaction_type"] = raw_types.apply(
        lambda v: TRANSACTION_TYPE_MAP.get(v.lower(), v.strip().title())
        if isinstance(v, str) else v
    )

    invalid_types = ~df["transaction_type"].isin(VALID_TRANSACTION_TYPES)
    if invalid_types.any():
        bad = df.loc[invalid_types, "transaction_type"].unique()
        log.warning("[%s]   %d row(s) with unrecognised transaction_type: %s",
                    name, invalid_types.sum(), bad)
        df = flag_column(df, invalid_types, "anomaly_flag", "invalid_transaction_type")

    counts = df["transaction_type"].value_counts().to_dict()
    log.info("[%s]   Counts after standardization: %s", name, counts)

    # ── Step 3 : Validate amount_inr > 0 ─────────────────────────────────────
    log.info("[%s] Step 3/8 — Validating amount_inr", name)

    null_amount    = df["amount_inr"].isna()
    invalid_amount = (~null_amount) & (df["amount_inr"] <= 0)

    if null_amount.any():
        log.warning("[%s]   %d null amount(s) — flagged", name, null_amount.sum())
        df = flag_column(df, null_amount, "anomaly_flag", "null_amount")

    if invalid_amount.any():
        log.warning("[%s]   %d row(s) with amount_inr <= 0 — flagged", name, invalid_amount.sum())
        df = flag_column(df, invalid_amount, "anomaly_flag", "amount_not_positive")

    # ── Step 4 : Validate kyc_status enum ────────────────────────────────────
    log.info("[%s] Step 4/8 — Validating KYC status", name)

    # Attempt light normalisation first (title-case)
    df["kyc_status"] = df["kyc_status"].str.strip().str.title()

    invalid_kyc = ~df["kyc_status"].isin(VALID_KYC_STATUSES)
    if invalid_kyc.any():
        bad = df.loc[invalid_kyc, "kyc_status"].unique()
        log.warning("[%s]   %d row(s) with invalid kyc_status: %s", name, invalid_kyc.sum(), bad)
        df = flag_column(df, invalid_kyc, "anomaly_flag", "invalid_kyc_status")
    else:
        log.info("[%s]   All KYC values valid: %s",
                 name, df["kyc_status"].value_counts().to_dict())

    # ── Step 5 : Standardize other categorical columns ───────────────────────
    log.info("[%s] Step 5/8 — Standardizing categoricals", name)

    # Gender
    df["gender"]   = df["gender"].str.strip().str.title()
    bad_gender     = ~df["gender"].isin(VALID_GENDERS)
    if bad_gender.any():
        log.warning("[%s]   %d invalid gender value(s): %s",
                    name, bad_gender.sum(), df.loc[bad_gender, "gender"].unique())
        df = flag_column(df, bad_gender, "anomaly_flag", "invalid_gender")

    # Payment mode
    df["payment_mode"] = df["payment_mode"].str.strip().str.title()
    # Fix "Net Banking" capitalisation edge case
    df["payment_mode"] = df["payment_mode"].replace({"Net Banking": "Net Banking"})
    bad_pay = ~df["payment_mode"].isin(VALID_PAYMENT_MODES)
    if bad_pay.any():
        log.warning("[%s]   %d invalid payment_mode value(s): %s",
                    name, bad_pay.sum(), df.loc[bad_pay, "payment_mode"].unique())
        df = flag_column(df, bad_pay, "anomaly_flag", "invalid_payment_mode")

    # City tier — must be T30 or B30 (upper-case)
    df["city_tier"] = df["city_tier"].str.strip().str.upper()
    bad_tier = ~df["city_tier"].isin(VALID_CITY_TIERS)
    if bad_tier.any():
        log.warning("[%s]   %d invalid city_tier value(s): %s",
                    name, bad_tier.sum(), df.loc[bad_tier, "city_tier"].unique())
        df = flag_column(df, bad_tier, "anomaly_flag", "invalid_city_tier")

    # State / city — just strip whitespace
    for col in ["state", "city"]:
        if col in df.columns:
            df[col] = df[col].str.strip().str.title()

    # ── Step 6 : Validate annual_income_lakh >= 0 ────────────────────────────
    log.info("[%s] Step 6/8 — Validating annual_income_lakh", name)

    neg_income = df["annual_income_lakh"] < 0
    if neg_income.any():
        log.warning("[%s]   %d row(s) with negative annual_income — flagged", name, neg_income.sum())
        df = flag_column(df, neg_income, "anomaly_flag", "negative_income")
    else:
        log.info("[%s]   Income range: %.1f – %.1f lakh",
                 name, df["annual_income_lakh"].min(), df["annual_income_lakh"].max())

    # ── Step 7 : Flag amount anomalies per transaction type (IQR) ────────────
    log.info("[%s] Step 7/8 — Flagging amount anomalies per transaction type", name)

    for txn_type in VALID_TRANSACTION_TYPES:
        mask = df["transaction_type"] == txn_type
        sub  = df.loc[mask, "amount_inr"]
        if len(sub) < 10:
            continue

        lo, hi = iqr_bounds(sub, k=1.5)
        outlier = mask & ((df["amount_inr"] < lo) | (df["amount_inr"] > hi))

        if outlier.any():
            log.info("[%s]   %s: %d amount outlier(s)  (bounds ₹%.0f – ₹%.0f)",
                     name, txn_type, outlier.sum(), lo, hi)
            df = flag_column(df, outlier, "anomaly_flag", f"amount_outlier_{txn_type.lower()}")

    total_flagged = (df["anomaly_flag"] != "").sum()
    log.info("[%s]   Total flagged rows after step 7: %d", name, total_flagged)

    # ── Step 8 : Drop full duplicates ────────────────────────────────────────
    log.info("[%s] Step 8/8 — Dropping duplicates", name)

    before = len(df)
    # Drop duplicates ignoring the anomaly_flag column we added
    cols_for_dedup = [c for c in df.columns if c != "anomaly_flag"]
    df = df.drop_duplicates(subset=cols_for_dedup)
    dropped = before - len(df)
    if dropped:
        log.warning("[%s]   Dropped %d fully duplicate row(s).", name, dropped)
    else:
        log.info("[%s]   No duplicates found.", name)

    log.info("[%s] Cleaning complete → %d rows", name, len(df))
    return df


# ══════════════════════════════════════════════════════════════════════════════
# SCHEME PERFORMANCE
# ══════════════════════════════════════════════════════════════════════════════

def clean_scheme_performance(df: pd.DataFrame) -> pd.DataFrame:
    """Apply all cleaning and flagging steps to scheme_performance."""
    name = "performance"
    df   = df.copy()
    df["anomaly_flag"] = ""

    # Columns that must be numeric and finite
    RETURN_COLS = [
        "return_1yr_pct", "return_3yr_pct", "return_5yr_pct",
        "benchmark_3yr_pct", "alpha", "beta",
        "sharpe_ratio", "sortino_ratio",
        "std_dev_ann_pct", "max_drawdown_pct",
    ]

    # ── Step 1 : Validate return / metric columns are numeric ─────────────────
    log.info("[%s] Step 1/8 — Validating numeric return columns", name)

    for col in RETURN_COLS:
        if col not in df.columns:
            log.warning("[%s]   Column '%s' not found — skipping.", name, col)
            continue

        # Coerce to numeric; non-numeric values become NaN
        before_nulls = df[col].isna().sum()
        df[col]      = pd.to_numeric(df[col], errors="coerce")
        new_nulls    = df[col].isna().sum() - before_nulls

        if new_nulls > 0:
            log.warning("[%s]   '%s' — %d non-numeric value(s) coerced to NaN", name, col, new_nulls)
            df = flag_column(df, df[col].isna(), "anomaly_flag", f"non_numeric_{col}")

        # Infinite values
        inf_mask = np.isinf(df[col])
        if inf_mask.any():
            log.warning("[%s]   '%s' — %d infinite value(s) — replaced with NaN", name, col, inf_mask.sum())
            df.loc[inf_mask, col] = np.nan
            df = flag_column(df, inf_mask, "anomaly_flag", f"infinite_{col}")

    log.info("[%s]   All return columns checked.", name)

    # ── Step 2 : Validate expense_ratio_pct in [0.1, 2.5] ────────────────────
    log.info("[%s] Step 2/8 — Checking expense_ratio_pct", name)

    col = "expense_ratio_pct"
    if col in df.columns:
        too_low  = df[col] < 0.1
        too_high = df[col] > 2.5
        null_er  = df[col].isna()

        if too_low.any():
            log.warning("[%s]   %d scheme(s) with expense_ratio < 0.1%%: %s",
                        name, too_low.sum(),
                        df.loc[too_low, ["amfi_code", col]].values.tolist())
            df = flag_column(df, too_low, "anomaly_flag", "expense_ratio_too_low")

        if too_high.any():
            log.warning("[%s]   %d scheme(s) with expense_ratio > 2.5%%: %s",
                        name, too_high.sum(),
                        df.loc[too_high, ["amfi_code", col]].values.tolist())
            df = flag_column(df, too_high, "anomaly_flag", "expense_ratio_too_high")

        if null_er.any():
            log.warning("[%s]   %d null expense_ratio value(s) — flagged", name, null_er.sum())
            df = flag_column(df, null_er, "anomaly_flag", "null_expense_ratio")

        if not (too_low.any() or too_high.any() or null_er.any()):
            log.info("[%s]   expense_ratio_pct: all %d values in [0.1, 2.5]  "
                     "(range %.2f – %.2f)",
                     name, len(df), df[col].min(), df[col].max())

        # Expect Direct plans < Regular plans (business rule check)
        if "plan" in df.columns:
            direct_mean  = df.loc[df["plan"].str.title() == "Direct",  col].mean()
            regular_mean = df.loc[df["plan"].str.title() == "Regular", col].mean()
            if pd.notna(direct_mean) and pd.notna(regular_mean):
                if direct_mean >= regular_mean:
                    log.warning("[%s]   Business rule: Direct expense (%.2f) >= Regular (%.2f) — unexpected",
                                name, direct_mean, regular_mean)
                else:
                    log.info("[%s]   Business rule OK: Direct expense (%.2f) < Regular (%.2f)",
                             name, direct_mean, regular_mean)

    # ── Step 3 : Validate morningstar_rating in [1, 5] ───────────────────────
    log.info("[%s] Step 3/8 — Validating morningstar_rating", name)

    col = "morningstar_rating"
    if col in df.columns:
        df[col]    = pd.to_numeric(df[col], errors="coerce")
        bad_rating = df[col].notna() & (~df[col].isin([1, 2, 3, 4, 5]))
        if bad_rating.any():
            log.warning("[%s]   %d invalid morningstar_rating value(s): %s",
                        name, bad_rating.sum(), df.loc[bad_rating, col].unique())
            df = flag_column(df, bad_rating, "anomaly_flag", "invalid_morningstar_rating")
        else:
            log.info("[%s]   morningstar_rating distribution: %s",
                     name, df[col].value_counts().sort_index().to_dict())

    # ── Step 4 : Validate max_drawdown_pct <= 0 ──────────────────────────────
    log.info("[%s] Step 4/8 — Validating max_drawdown_pct (<= 0)", name)

    col = "max_drawdown_pct"
    if col in df.columns:
        positive_dd = df[col].notna() & (df[col] > 0)
        if positive_dd.any():
            log.warning("[%s]   %d scheme(s) with positive max_drawdown (should be negative): %s",
                        name, positive_dd.sum(),
                        df.loc[positive_dd, ["amfi_code", col]].values.tolist())
            df = flag_column(df, positive_dd, "anomaly_flag", "drawdown_positive")
        else:
            log.info("[%s]   max_drawdown_pct: all values <= 0  (range %.2f to %.2f)",
                     name, df[col].min(), df[col].max())

    # ── Step 5 : Validate std_dev_ann_pct > 0 ────────────────────────────────
    log.info("[%s] Step 5/8 — Validating std_dev_ann_pct (> 0)", name)

    col = "std_dev_ann_pct"
    if col in df.columns:
        bad_std = df[col].notna() & (df[col] <= 0)
        if bad_std.any():
            log.warning("[%s]   %d scheme(s) with std_dev <= 0", name, bad_std.sum())
            df = flag_column(df, bad_std, "anomaly_flag", "std_dev_not_positive")
        else:
            log.info("[%s]   std_dev_ann_pct range: %.2f – %.2f",
                     name, df[col].min(), df[col].max())

    # ── Step 6 : Validate beta > 0 ───────────────────────────────────────────
    log.info("[%s] Step 6/8 — Validating beta (> 0)", name)

    col = "beta"
    if col in df.columns:
        bad_beta = df[col].notna() & (df[col] <= 0)
        if bad_beta.any():
            log.warning("[%s]   %d scheme(s) with beta <= 0 — unusual for a long-only fund",
                        name, bad_beta.sum())
            df = flag_column(df, bad_beta, "anomaly_flag", "beta_not_positive")
        else:
            log.info("[%s]   beta range: %.2f – %.2f", name, df[col].min(), df[col].max())

    # ── Step 7 : Flag performance anomalies ──────────────────────────────────
    log.info("[%s] Step 7/8 — Flagging performance anomalies", name)

    # 7a. Sharpe ratio: z-score outlier (threshold 3σ)
    if "sharpe_ratio" in df.columns:
        z_sharpe = zscore_outliers(df["sharpe_ratio"].dropna(), threshold=3.0)
        # re-align to full index
        sharpe_outlier = pd.Series(False, index=df.index)
        sharpe_outlier.loc[df["sharpe_ratio"].dropna().index] = z_sharpe
        if sharpe_outlier.any():
            log.info("[%s]   Sharpe ratio: %d statistical outlier(s) (|z| > 3)",
                     name, sharpe_outlier.sum())
            log.info("[%s]     %s", name,
                     df.loc[sharpe_outlier, ["amfi_code", "scheme_name", "sharpe_ratio"]].to_string(index=False))
            df = flag_column(df, sharpe_outlier, "anomaly_flag", "sharpe_ratio_outlier")

    # 7b. Alpha: z-score outlier
    if "alpha" in df.columns:
        z_alpha = zscore_outliers(df["alpha"].dropna(), threshold=3.0)
        alpha_outlier = pd.Series(False, index=df.index)
        alpha_outlier.loc[df["alpha"].dropna().index] = z_alpha
        if alpha_outlier.any():
            log.info("[%s]   Alpha: %d outlier(s) — review these schemes",
                     name, alpha_outlier.sum())
            df = flag_column(df, alpha_outlier, "anomaly_flag", "alpha_outlier")

    # 7c. return_1yr_pct vs return_3yr_pct consistency
    #     A 1-year return much larger than 3-year CAGR may signal a data error
    if {"return_1yr_pct", "return_3yr_pct"}.issubset(df.columns):
        large_gap = (
            df["return_1yr_pct"].notna() &
            df["return_3yr_pct"].notna() &
            ((df["return_1yr_pct"] - df["return_3yr_pct"]).abs() > 20)
        )
        if large_gap.any():
            log.info("[%s]   Return consistency: %d scheme(s) where 1yr and 3yr returns differ > 20pp",
                     name, large_gap.sum())
            df = flag_column(df, large_gap, "anomaly_flag", "return_period_gap_large")

    total_flagged = (df["anomaly_flag"] != "").sum()
    log.info("[%s]   Total flagged rows: %d of %d", name, total_flagged, len(df))

    # ── Step 8 : Standardize text + drop duplicates ───────────────────────────
    log.info("[%s] Step 8/8 — Standardizing text and dropping duplicates", name)

    # Plan
    if "plan" in df.columns:
        df["plan"] = df["plan"].str.strip().str.title()
        bad_plan   = ~df["plan"].isin(VALID_PLANS)
        if bad_plan.any():
            log.warning("[%s]   %d unexpected plan value(s): %s",
                        name, bad_plan.sum(), df.loc[bad_plan, "plan"].unique())
            df = flag_column(df, bad_plan, "anomaly_flag", "invalid_plan")

    # Risk grade
    if "risk_grade" in df.columns:
        df["risk_grade"] = df["risk_grade"].str.strip().str.title()
        bad_grade = ~df["risk_grade"].isin(VALID_RISK_GRADES)
        if bad_grade.any():
            log.warning("[%s]   %d unexpected risk_grade value(s): %s",
                        name, bad_grade.sum(), df.loc[bad_grade, "risk_grade"].unique())
            df = flag_column(df, bad_grade, "anomaly_flag", "invalid_risk_grade")

    # Text fields
    for col in ["scheme_name", "fund_house", "category"]:
        if col in df.columns:
            df[col] = df[col].str.strip()

    # Duplicates
    before = len(df)
    cols_for_dedup = [c for c in df.columns if c != "anomaly_flag"]
    df = df.drop_duplicates(subset=cols_for_dedup)
    dropped = before - len(df)
    if dropped:
        log.warning("[%s]   Dropped %d duplicate row(s).", name, dropped)
    else:
        log.info("[%s]   No duplicates found.", name)

    log.info("[%s] Cleaning complete → %d rows", name, len(df))
    return df


# ══════════════════════════════════════════════════════════════════════════════
# VALIDATION
# ══════════════════════════════════════════════════════════════════════════════

def validate_transactions(df: pd.DataFrame) -> bool:
    log.info("[transactions] Running validation checks...")
    ok = True

    checks = [
        ("No null transaction_date",    df["transaction_date"].isna().sum()           == 0),
        ("amount_inr always > 0",       (df["amount_inr"] > 0).all()),
        ("transaction_type only valid", df["transaction_type"].isin(VALID_TRANSACTION_TYPES).all()),
        ("kyc_status only valid",       df["kyc_status"].isin(VALID_KYC_STATUSES).all()),
        ("date is datetime dtype",      pd.api.types.is_datetime64_any_dtype(df["transaction_date"])),
    ]
    for label, passed in checks:
        status = "PASS" if passed else "FAIL"
        logger = log.info if passed else log.warning
        logger("  [%s] %s", status, label)
        if not passed:
            ok = False

    return ok


def validate_performance(df: pd.DataFrame) -> bool:
    log.info("[performance] Running validation checks...")
    ok = True

    return_cols = ["return_1yr_pct", "return_3yr_pct", "return_5yr_pct",
                   "benchmark_3yr_pct", "alpha", "beta", "sharpe_ratio",
                   "sortino_ratio", "std_dev_ann_pct", "max_drawdown_pct"]

    checks = [
        ("No non-numeric return columns",
         all(pd.api.types.is_float_dtype(df[c]) for c in return_cols if c in df.columns)),
        ("expense_ratio_pct in [0.1, 2.5]",
         df["expense_ratio_pct"].between(0.1, 2.5).all() if "expense_ratio_pct" in df.columns else True),
        ("morningstar_rating in [1,5]",
         df["morningstar_rating"].isin([1,2,3,4,5]).all() if "morningstar_rating" in df.columns else True),
        ("max_drawdown_pct <= 0",
         (df["max_drawdown_pct"] <= 0).all() if "max_drawdown_pct" in df.columns else True),
        ("std_dev_ann_pct > 0",
         (df["std_dev_ann_pct"] > 0).all() if "std_dev_ann_pct" in df.columns else True),
        ("No duplicate amfi_code",
         not df["amfi_code"].duplicated().any() if "amfi_code" in df.columns else True),
    ]
    for label, passed in checks:
        status = "PASS" if passed else "FAIL"
        logger = log.info if passed else log.warning
        logger("  [%s] %s", status, label)
        if not passed:
            ok = False

    return ok


# ══════════════════════════════════════════════════════════════════════════════
# SUMMARY REPORT
# ══════════════════════════════════════════════════════════════════════════════

def print_summary(label: str, raw: pd.DataFrame, clean: pd.DataFrame) -> None:
    flagged = (clean["anomaly_flag"] != "").sum() if "anomaly_flag" in clean.columns else 0

    lines = [
        "",
        "=" * 55,
        f"  SUMMARY — {label.upper()}",
        "=" * 55,
        f"  {'Metric':<32} {'Before':>9}  {'After':>9}",
        "-" * 55,
        f"  {'Rows':<32} {len(raw):>9,}  {len(clean):>9,}",
        f"  {'Null values (total)':<32} {raw.isnull().sum().sum():>9,}  "
        f"{clean.drop(columns=['anomaly_flag'], errors='ignore').isnull().sum().sum():>9,}",
        f"  {'Duplicate rows':<32} {raw.duplicated().sum():>9,}  "
        f"{clean.drop(columns=['anomaly_flag'], errors='ignore').duplicated().sum():>9,}",
        f"  {'Flagged anomalies':<32} {'—':>9}  {flagged:>9,}",
        "=" * 55,
    ]
    if "anomaly_flag" in clean.columns and flagged:
        lines.append("  Flag breakdown:")
        # Explode multi-flags
        all_flags = (
            clean["anomaly_flag"]
            .loc[clean["anomaly_flag"] != ""]
            .str.split(" | ")
            .explode()
            .value_counts()
        )
        for flag, count in all_flags.items():
            lines.append(f"    {flag:<40} {count:>5}")
        lines.append("=" * 55)

    for line in lines:
        log.info(line)


# ══════════════════════════════════════════════════════════════════════════════
# ARGUMENT PARSER
# ══════════════════════════════════════════════════════════════════════════════

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Clean investor_transactions.csv and scheme_performance.csv",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--txn-input",   default=DEFAULT_TXN_INPUT,  help="Path to raw transactions CSV")
    p.add_argument("--perf-input",  default=DEFAULT_PERF_INPUT, help="Path to raw performance CSV")
    p.add_argument("--output-dir",  default=DEFAULT_OUTPUT_DIR, help="Directory for cleaned outputs")
    return p.parse_args()


# ══════════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════════

def main():
    args  = parse_args()
    start = datetime.now()

    log.info("=" * 55)
    log.info("  TRANSACTIONS + PERFORMANCE CLEANER")
    log.info("  Started: %s", start.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("=" * 55)

    overall_ok = True

    # ── Investor transactions ─────────────────────────────────────────────────
    log.info("")
    log.info("━━━ INVESTOR TRANSACTIONS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    raw_txn   = load_csv(args.txn_input, "transactions")
    clean_txn = clean_investor_transactions(raw_txn)
    txn_ok    = validate_transactions(clean_txn)
    save_csv(clean_txn, args.output_dir, "investor_transactions.csv", "transactions")
    print_summary("Investor Transactions", raw_txn, clean_txn)
    overall_ok = overall_ok and txn_ok

    # ── Scheme performance ────────────────────────────────────────────────────
    log.info("")
    log.info("━━━ SCHEME PERFORMANCE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    raw_perf   = load_csv(args.perf_input, "performance")
    clean_perf = clean_scheme_performance(raw_perf)
    perf_ok    = validate_performance(clean_perf)
    save_csv(clean_perf, args.output_dir, "scheme_performance.csv", "performance")
    print_summary("Scheme Performance", raw_perf, clean_perf)
    overall_ok = overall_ok and perf_ok

    # ── Final ─────────────────────────────────────────────────────────────────
    elapsed = (datetime.now() - start).total_seconds()
    log.info("")
    log.info("  Total time : %.2f seconds", elapsed)
    log.info("  Status     : %s", "SUCCESS" if overall_ok else "COMPLETED WITH WARNINGS")
    log.info("=" * 55)

    sys.exit(0 if overall_ok else 1)


if __name__ == "__main__":
    main()
