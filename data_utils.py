"""
data_utils.py
-------------
Normalizes the messy, real-world data pulled from monday.com boards into
clean pandas DataFrames, and produces a data-quality report so the agent
can tell the user about caveats instead of silently guessing.

Column names below are hardcoded to match the ACTUAL columns in the
supplied source files (Deal_funnel_Data.xlsx / Work_Order_Tracker_Data.xlsx),
confirmed by inspecting the real data. If your monday.com board ends up
with slightly different column titles (e.g. after import/renaming), a
keyword-based fallback (`_find_column`) is used so the code degrades
gracefully instead of breaking.

Confirmed real-world messiness this file specifically handles (found by
inspecting the actual files, not assumed):
  - Deals has two literal junk rows where every cell equals its own
    column header (e.g. a row where the "Deal Stage" cell contains the
    string "Deal Stage") — these are dropped.
  - `Closure Probability` is categorical (High/Medium/Low), not numeric —
    treated as a category, not parsed as a percentage.
  - `Masked Deal value` is missing in >50% of Deals rows — surfaced in
    the data-quality report rather than silently treated as 0.
  - Work Orders has several similarly-named status columns (Execution
    Status, WO Status (billed), Invoice Status, Collection status) that
    mean different things — each is kept as its own clean column instead
    of being collapsed into one ambiguous "status".
  - Never invent values: unparseable / missing fields become NaN and are
    counted in the quality report rather than dropped or zero-filled.
"""

import re
import pandas as pd
import numpy as np
from dateutil import parser as dateparser
from typing import Optional, List

# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def parse_date_safe(value) -> Optional[pd.Timestamp]:
    """Parse a wide variety of human-entered date formats. Returns NaT on failure."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return pd.NaT
    if isinstance(value, pd.Timestamp):
        return value
    s = str(value).strip()
    if s == "" or s.lower() in {"n/a", "na", "none", "-", "tbd", "unknown"}:
        return pd.NaT
    try:
        return pd.Timestamp(dateparser.parse(s, dayfirst=False, fuzzy=True))
    except Exception:
        try:
            return pd.Timestamp(dateparser.parse(s, dayfirst=True, fuzzy=True))
        except Exception:
            return pd.NaT


def parse_currency_safe(value) -> Optional[float]:
    """
    Extract a numeric amount from messy currency/number strings like:
    "₹12,50,000", "$45k", "45,000.50", "TBD", "", 264398.08 (already numeric)
    Handles 'k'/'K', 'm'/'M', 'cr' (crore), 'l'/'lakh' shorthand.
    """
    if value is None:
        return np.nan
    if isinstance(value, (int, float)):
        return float(value) if not (isinstance(value, float) and np.isnan(value)) else np.nan

    s = str(value).strip().lower()
    if s == "" or s in {"n/a", "na", "none", "-", "tbd", "unknown", "pending"}:
        return np.nan

    multiplier = 1
    if re.search(r"\d\s*k\b", s):
        multiplier = 1_000
    elif re.search(r"\d\s*m\b", s):
        multiplier = 1_000_000
    elif re.search(r"\d\s*cr\b", s):
        multiplier = 10_000_000
    elif re.search(r"\d\s*l(ac|akh)?\b", s):
        multiplier = 100_000

    cleaned = re.sub(r"[^\d.]", "", s)
    if cleaned in {"", "."}:
        return np.nan
    try:
        return float(cleaned) * multiplier
    except ValueError:
        return np.nan


def normalize_text(value) -> Optional[str]:
    """Trim, collapse whitespace for consistent grouping."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    s = re.sub(r"\s+", " ", str(value).strip())
    if s == "" or s.lower() in {"n/a", "na", "none", "-", "tbd", "unknown"}:
        return None
    return s


def _find_column(df: pd.DataFrame, exact: str, keywords: List[str]) -> Optional[str]:
    """Prefer an exact column name match; fall back to keyword search for
    resilience if the monday.com board renamed/reordered columns."""
    if exact in df.columns:
        return exact
    for c in df.columns:
        cl = c.lower()
        if all(k in cl for k in keywords):
            return c
    return None


def _drop_junk_header_rows(df: pd.DataFrame, check_cols: List[str]) -> pd.DataFrame:
    """
    Drops rows that are stray repeated header rows embedded in the data
    (observed in the real Deals file: rows where a cell's value is
    literally equal to its own column name, e.g. the 'Deal Stage' column
    containing the string 'Deal Stage').
    """
    if not check_cols:
        return df
    mask = pd.Series(False, index=df.index)
    for col in check_cols:
        if col in df.columns:
            mask = mask | (df[col].astype(str).str.strip() == col)
    return df[~mask].copy()


# ---------------------------------------------------------------------------
# Deal stage funnel ordering (Deals board) — useful for pipeline-health
# questions like "how far along is the pipeline". Derived from the real
# "Deal Stage" values, which are already alphabetically-prefixed in
# funnel order (A. Lead Generated ... H. Work Order Received), plus two
# terminal/exception buckets (M, N).
# ---------------------------------------------------------------------------

DEAL_STAGE_ORDER = [
    "A. Lead Generated",
    "B. Sales Qualified Leads",
    "C. Demo Done",
    "D. Feasibility",
    "E. Proposal/Commercials Sent",
    "F. Negotiations",
    "G. Project Won",
    "H. Work Order Received",
    "I. POC",
    "J. Invoice sent",
    "K. Amount Accrued",
    "Project Completed",  # not letter-prefixed in the real data; terminal/won bucket
    "L. Project Lost",
    "M. Projects On Hold",
    "N. Not relevant at the moment",
    "O. Not Relevant at all",
]

# Stages that represent an actual open, active sales opportunity — used
# when the agent needs "open pipeline" vs. "all deals ever created".
# Excludes won/lost/on-hold/not-relevant terminal buckets (G, H onward,
# L, M, N, O, and the unprefixed "Project Won"/"Project Completed").
OPEN_PIPELINE_STAGES = [
    "A. Lead Generated",
    "B. Sales Qualified Leads",
    "C. Demo Done",
    "D. Feasibility",
    "E. Proposal/Commercials Sent",
    "F. Negotiations",
]


# ---------------------------------------------------------------------------
# Board-specific cleaners
# ---------------------------------------------------------------------------

def clean_deals(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    col = {
        "deal_name": _find_column(df, "Deal Name", ["deal", "name"]),
        "owner": _find_column(df, "Owner code", ["owner"]),
        "client": _find_column(df, "Client Code", ["client"]),
        "status": _find_column(df, "Deal Status", ["deal", "status"]),
        "stage": _find_column(df, "Deal Stage", ["deal", "stage"]),
        "close_date_actual": _find_column(df, "Close Date (A)", ["close", "date"]),
        "close_date_tentative": _find_column(df, "Tentative Close Date", ["tentative", "close"]),
        "probability": _find_column(df, "Closure Probability", ["probability"]),
        "value": _find_column(df, "Masked Deal value", ["deal", "value"]),
        "product": _find_column(df, "Product deal", ["product"]),
        "sector": _find_column(df, "Sector/service", ["sector"]),
        "created_date": _find_column(df, "Created Date", ["created", "date"]),
    }

    # Drop stray embedded header rows before anything else.
    check_cols = [c for c in [col["stage"], col["sector"], col["status"], col["probability"]] if c]
    df = _drop_junk_header_rows(df, check_cols)

    if col["deal_name"]:
        df["deal_name_clean"] = df[col["deal_name"]].apply(normalize_text)
    if col["sector"]:
        df["sector_clean"] = df[col["sector"]].apply(normalize_text)
    if col["status"]:
        df["status_clean"] = df[col["status"]].apply(normalize_text)
    if col["stage"]:
        df["stage_clean"] = df[col["stage"]].apply(normalize_text)
    if col["value"]:
        df["value_clean"] = df[col["value"]].apply(parse_currency_safe)
    if col["close_date_actual"]:
        df["close_date_actual_clean"] = df[col["close_date_actual"]].apply(parse_date_safe)
    if col["close_date_tentative"]:
        df["close_date_tentative_clean"] = df[col["close_date_tentative"]].apply(parse_date_safe)
    if col["created_date"]:
        df["created_date_clean"] = df[col["created_date"]].apply(parse_date_safe)
    if col["client"]:
        df["client_clean"] = df[col["client"]].apply(normalize_text)
    if col["owner"]:
        df["owner_clean"] = df[col["owner"]].apply(normalize_text)
    if col["probability"]:
        # Categorical (High/Medium/Low), NOT numeric — keep as text.
        df["probability_clean"] = df[col["probability"]].apply(normalize_text)
    if col["product"]:
        df["product_clean"] = df[col["product"]].apply(normalize_text)

    df.attrs["deal_stage_order"] = DEAL_STAGE_ORDER
    df.attrs["open_pipeline_stages"] = OPEN_PIPELINE_STAGES
    return df


def clean_work_orders(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    col = {
        "deal_name": _find_column(df, "Deal name masked", ["deal", "name"]),
        "client": _find_column(df, "Customer Name Code", ["customer"]),
        "sector": _find_column(df, "Sector", ["sector"]),
        "nature_of_work": _find_column(df, "Nature of Work", ["nature", "work"]),
        "execution_status": _find_column(df, "Execution Status", ["execution", "status"]),
        "billing_status": _find_column(df, "WO Status (billed)", ["wo status"]),
        "invoice_status": _find_column(df, "Invoice Status", ["invoice", "status"]),
        "start_date": _find_column(df, "Probable Start Date", ["start", "date"]),
        "end_date": _find_column(df, "Probable End Date", ["end", "date"]),
        "value_excl_gst": _find_column(df, "Amount in Rupees (Excl of GST) (Masked)", ["amount", "excl"]),
        "value_incl_gst": _find_column(df, "Amount in Rupees (Incl of GST) (Masked)", ["amount", "incl"]),
        "billed_value": _find_column(df, "Billed Value in Rupees (Excl of GST.) (Masked)", ["billed value"]),
        "collected_amount": _find_column(df, "Collected Amount in Rupees (Incl of GST.) (Masked)", ["collected amount"]),
        "amount_receivable": _find_column(df, "Amount Receivable (Masked)", ["amount receivable"]),
    }

    if col["deal_name"]:
        df["deal_name_clean"] = df[col["deal_name"]].apply(normalize_text)
    if col["client"]:
        df["client_clean"] = df[col["client"]].apply(normalize_text)
    if col["sector"]:
        df["sector_clean"] = df[col["sector"]].apply(normalize_text)
    if col["nature_of_work"]:
        df["nature_of_work_clean"] = df[col["nature_of_work"]].apply(normalize_text)
    if col["execution_status"]:
        df["execution_status_clean"] = df[col["execution_status"]].apply(normalize_text)
    if col["billing_status"]:
        df["billing_status_clean"] = df[col["billing_status"]].apply(normalize_text)
    if col["invoice_status"]:
        df["invoice_status_clean"] = df[col["invoice_status"]].apply(normalize_text)
    if col["start_date"]:
        df["start_date_clean"] = df[col["start_date"]].apply(parse_date_safe)
    if col["end_date"]:
        df["end_date_clean"] = df[col["end_date"]].apply(parse_date_safe)
    if col["value_excl_gst"]:
        df["value_clean"] = df[col["value_excl_gst"]].apply(parse_currency_safe)  # primary "value" field
    if col["value_incl_gst"]:
        df["value_incl_gst_clean"] = df[col["value_incl_gst"]].apply(parse_currency_safe)
    if col["billed_value"]:
        df["billed_value_clean"] = df[col["billed_value"]].apply(parse_currency_safe)
    if col["collected_amount"]:
        df["collected_amount_clean"] = df[col["collected_amount"]].apply(parse_currency_safe)
    if col["amount_receivable"]:
        df["amount_receivable_clean"] = df[col["amount_receivable"]].apply(parse_currency_safe)

    return df


# ---------------------------------------------------------------------------
# Data quality report
# ---------------------------------------------------------------------------

def data_quality_report(df: pd.DataFrame, label: str) -> dict:
    """
    Returns a summary the agent can surface to the user, e.g.:
      "Heads up: 52% of Deals are missing a Deal Value, so pipeline
       totals below are a lower bound, not the true total."
    """
    total = len(df)
    report = {"board": label, "total_rows": total, "columns": {}}
    for col in df.columns:
        if col.endswith("_clean"):
            missing = df[col].isna().sum()
            report["columns"][col] = {
                "missing": int(missing),
                "missing_pct": round(100 * missing / total, 1) if total else 0.0,
            }
    return report
