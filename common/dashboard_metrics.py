"""Shared dashboard metrics & eligibility helpers across Sheet1-4 engines and APIs."""

import csv
import logging
import os
from typing import Any, Dict, Iterable, List, Optional, Sequence

from common.gsheet_circuit_breaker import is_csv_only_mode

logger = logging.getLogger(__name__)

# 57-column 0-based indices
from common.schema_constants import (
    IDX_CF_IF_MOVEMENT,
    IDX_DOMAIN,
    IDX_ELIGIBLE_CPT,
    IDX_ENGINE_CLEAR_TIME,
    IDX_ENGINE_PICK_TIME,
    IDX_FEED_ID,
    IDX_FEED_NAME,
    IDX_FEED_NUM,
    IDX_FEED_VERIFICATION,
    IDX_HASHTAGS_ADDED,
    IDX_IF_PF_MOVEMENT,
    IDX_INDUSTRY_ID,
    IDX_INDUSTRY_NAME,
    IDX_INDUSTRY_NUM,
    IDX_LD,
    IDX_PLATFORM_LINK,
    IDX_PROFILE_ID,
    IDX_PUB_FUNNEL_ID,
    IDX_PUB_FUNNEL_NAME,
    IDX_SD,
    IDX_STATUS,
    IDX_TICKET_ID,
    TOTAL_SCHEMA_COLUMNS,
    pad_row,
    split_sd_ld,
)

# Compatibility aliases for any callers referencing old IDX_* names
IDX_CF_IF_STATUS = IDX_CF_IF_MOVEMENT
IDX_IF_PF_STATUS = IDX_IF_PF_MOVEMENT

_DONE_STATUSES = {
    "DONE", "TRUE", "YES", "MOVED", "MOVED_OUT",
    "SNOOZED", "MARKED_IRRELEVANT", "MARKED_FOR_LATER",
    "ESCALATED", "SKIPPED_UNASSIGNABLE", "SKIPPED", "SUCCESS",
}


def normalize_domain(domain: Any) -> str:
    if not domain:
        return ""
    d = str(domain).strip().lower()
    if d.startswith("http://"):
        d = d[7:]
    elif d.startswith("https://"):
        d = d[8:]
    d = d.strip("/")
    if d.startswith("www."):
        d = d[4:]
    return d


def _pad_38(row: Sequence[Any]) -> List[str]:
    return pad_row(row, TOTAL_SCHEMA_COLUMNS)


_pad_57 = _pad_38


def _extract_row_domain(raw_row: Sequence[Any]) -> str:
    if not raw_row or len(raw_row) <= IDX_DOMAIN:
        return ""
    dom = str(raw_row[IDX_DOMAIN] or "").strip()
    if not dom or dom.lower() == "domain":
        return ""
    return dom


def hydrate_row_from_cache(
    row: Sequence[Any],
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[str]:
    """Pads row to 38 cols and fills empty/stale phase fields from discovery cache."""
    padded = _pad_38(row)
    if not cache_map:
        return padded

    norm_d = normalize_domain(padded[IDX_DOMAIN])
    rec = cache_map.get(norm_d)
    if not rec:
        return padded

    summary_raw = str(rec.get("output_data_summery") or "").strip()
    sd_val, ld_val = split_sd_ld(summary_raw)

    field_map = (
        ("ticket_id", IDX_TICKET_ID),
        ("domain_profile_id", IDX_PROFILE_ID),
        ("platform_link", IDX_PLATFORM_LINK),
        ("engine_pick_time", IDX_ENGINE_PICK_TIME),
        ("engine_clear_time", IDX_ENGINE_CLEAR_TIME),
        ("status", IDX_STATUS),
        ("tc_status", IDX_STATUS),
        ("ind_num", IDX_INDUSTRY_NUM),
        ("output_data_if", IDX_INDUSTRY_NAME),
        ("ind_id", IDX_INDUSTRY_ID),
        ("feed_num", IDX_FEED_NUM),
        ("output_data_feed", IDX_FEED_NAME),
        ("feed_id", IDX_FEED_ID),
        ("feed_verification", IDX_FEED_VERIFICATION),
        ("final_pub_funnel_name", IDX_PUB_FUNNEL_NAME),
        ("final_pub_funnel_id", IDX_PUB_FUNNEL_ID),
        ("cf_if_status", IDX_CF_IF_MOVEMENT),
        ("if_pf_status", IDX_IF_PF_MOVEMENT),
        ("hashtags_added", IDX_HASHTAGS_ADDED),
        ("eligible_cpt", IDX_ELIGIBLE_CPT),
    )
    for key, idx in field_map:
        cval = str(rec.get(key, "") or "").strip()
        if cval and not padded[idx].strip():
            padded[idx] = cval
        elif key in ("final_pub_funnel_name", "final_pub_funnel_id", "cf_if_status", "if_pf_status") and cval:
            # Prefer terminal/DONE cache status when cache has progressed past an in-progress row value
            c_up = cval.upper()
            p_up = padded[idx].strip().upper()
            if not p_up or (c_up == "DONE" and p_up != "DONE") or (
                key == "final_pub_funnel_name" and cval.lower().startswith("publishing funnel")
            ) or (
                key == "final_pub_funnel_id" and cval
            ):
                padded[idx] = cval

    if sd_val and not padded[IDX_SD].strip():
        padded[IDX_SD] = sd_val
    if ld_val and not padded[IDX_LD].strip():
        padded[IDX_LD] = ld_val
    return padded


def is_row_eligible_for_next_dept(row: Sequence[Any]) -> bool:
    """Returns True iff CF->IF == 'Done', IF->PF == 'Done', and Publish Funnel Name is present."""
    if not row or len(row) <= IDX_IF_PF_MOVEMENT:
        return False
    cf_s = str(row[IDX_CF_IF_MOVEMENT] or "").strip().upper()
    pf_s = str(row[IDX_IF_PF_MOVEMENT] or "").strip().upper()
    pub_n = str(row[IDX_PUB_FUNNEL_NAME] or "").strip().lower()
    return cf_s in ("DONE", "YES") and pf_s in ("DONE", "YES") and bool(pub_n)


def extract_eligible_domain_records(
    rows: Iterable[Sequence[Any]],
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
    name_to_id_map: Optional[Dict[str, str]] = None,
) -> List[List[str]]:
    """
    Returns deduplicated [[domain, domain_profile_id, publish_funnel_name, publish_funnel_id], ...]
    for all rows eligible to move to the next department.
    """
    seen = set()
    records: List[List[str]] = []
    for raw_row in rows:
        if not _extract_row_domain(raw_row):
            continue
        row = hydrate_row_from_cache(raw_row, cache_map=cache_map)
        if not is_row_eligible_for_next_dept(row):
            continue
        dom = row[IDX_DOMAIN].strip()
        norm_d = normalize_domain(dom)
        if not norm_d or norm_d in seen:
            continue
        seen.add(norm_d)
        pf_name = row[IDX_PUB_FUNNEL_NAME].strip()
        pf_id = row[IDX_PUB_FUNNEL_ID].strip() if len(row) > IDX_PUB_FUNNEL_ID else ""
        if not pf_id and pf_name and name_to_id_map and pf_name in name_to_id_map:
            pf_id = name_to_id_map[pf_name]
        records.append([
            dom,
            row[IDX_PROFILE_ID].strip(),
            pf_name,
            pf_id,
        ])

    # Autonomous Cache-Union Fallback: Ensure any completed eligible records in cache_map
    # are captured even if rows passed from Google Sheets was truncated or cleared.
    if cache_map:
        for dom_key, c_rec in cache_map.items():
            if not isinstance(c_rec, dict):
                continue
            norm_d = normalize_domain(dom_key)
            if not norm_d or norm_d in seen:
                continue
            cf_if = str(c_rec.get("cf_if_status") or "").strip().upper()
            if_pf = str(c_rec.get("if_pf_status") or "").strip().upper()
            pf_name = str(c_rec.get("final_pub_funnel_name") or "").strip()
            if cf_if == "DONE" and if_pf == "DONE" and pf_name.lower().startswith("publishing funnel"):
                seen.add(norm_d)
                dom = str(c_rec.get("domain") or dom_key).strip()
                prof_id = str(c_rec.get("domain_profile_id") or c_rec.get("profile_id") or "").strip()
                pf_id = str(c_rec.get("final_pub_funnel_id") or "").strip()
                if not pf_id and pf_name and name_to_id_map and pf_name in name_to_id_map:
                    pf_id = name_to_id_map[pf_name]
                records.append([
                    dom,
                    prof_id,
                    pf_name,
                    pf_id,
                ])
    return records


def load_local_sheet_rows(base_dir: str) -> List[List[str]]:
    path = os.path.join(base_dir, "local_sheet.csv")
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return []
    rows: List[List[str]] = []
    try:
        with open(path, mode="r", encoding="utf-8", newline="", errors="ignore") as f:
            reader = csv.reader(f)
            for r in reader:
                if _extract_row_domain(r):
                    rows.append(_pad_38(r))
    except Exception as e:
        logger.warning(f"Failed reading {path}: {e}")
    return rows


def load_cache_map(
    cache: Any = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    if cache is not None and hasattr(cache, "_cache"):
        lock = getattr(cache, "_lock", None)
        if lock is not None:
            with lock:
                return {k: dict(v) for k, v in cache._cache.items()}
        return {k: dict(v) for k, v in cache._cache.items()}

    if not base_dir:
        return {}
    csv_path = os.path.join(base_dir, "discovery_cache.csv")
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    try:
        with open(csv_path, mode="r", encoding="utf-8", newline="", errors="ignore") as f:
            reader = csv.DictReader(f)
            for row in reader:
                nd = normalize_domain(row.get("domain", ""))
                if nd:
                    out[nd] = dict(row)
    except Exception as e:
        logger.warning(f"Failed reading discovery cache {csv_path}: {e}")
    return out


def compute_sheet_metrics_from_rows(
    rows: Iterable[Sequence[Any]],
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, int]:
    total = 0
    scraped = 0
    nim = 0
    gemini = 0
    tracxn = 0
    pf_completed = 0
    eligible_completed = 0
    fully_completed = 0
    eligible_domains = set()

    for raw_row in rows:
        if not _extract_row_domain(raw_row):
            continue
        total += 1
        row = hydrate_row_from_cache(raw_row, cache_map=cache_map)
        tc_s = row[IDX_STATUS].strip().upper()
        nim_sd = row[IDX_SD].strip()
        nim_ld = row[IDX_LD].strip()
        nim_txt = f"SD: {nim_sd} LD: {nim_ld}".strip() if (nim_sd or nim_ld) else ""
        if_val = row[IDX_INDUSTRY_NAME].strip().upper()
        feed_val = row[IDX_FEED_NAME].strip()
        ax = row[IDX_CF_IF_MOVEMENT].strip().upper()
        az = row[IDX_IF_PF_MOVEMENT].strip().upper()

        if tc_s in ("SUCCESS", "LIVE", "DONE", "WORKING"):
            scraped += 1
        if nim_sd and nim_ld:
            nim += 1
        if feed_val:
            gemini += 1
        if ax in _DONE_STATUSES or az in _DONE_STATUSES:
            tracxn += 1
        if az in ("DONE", "TRUE", "YES", "MOVED", "MOVED_OUT"):
            pf_completed += 1
        if is_row_eligible_for_next_dept(row):
            eligible_completed += 1
            eligible_domains.add(normalize_domain(row[IDX_DOMAIN]))

        has_nim_ok = (bool(nim_sd and nim_ld) and bool(nim_txt)) or (tc_s == "NO_CONTENT")
        if (tc_s == "NO_CONTENT") or (has_nim_ok and bool(if_val) and (ax in _DONE_STATUSES or az in _DONE_STATUSES)):
            fully_completed += 1

    return {
        "total": total,
        "scraped_count": scraped,
        "tc_success": scraped,
        "nim_count": nim,
        "gemini_count": gemini,
        "tracxn_count": tracxn,
        "pf_completed": pf_completed,
        "eligible_completed": eligible_completed,
        "eligible_unique_domains": len(eligible_domains),
        "fully_completed": fully_completed,
    }


def build_sheet_status_payload(
    base_dir: str,
    raw_progress: Optional[Dict[str, Any]] = None,
    cache: Any = None,
    csv_only_override: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Merges `.progress.json` with live CSV + cache metrics so `eligible_completed`,
    `csv_only_mode`, and `tracxn_count` are accurate in both GSheet and CSV-only mode.
    """
    csv_only = is_csv_only_mode(base_dir) if csv_only_override is None else bool(csv_only_override)
    progress = dict(raw_progress) if isinstance(raw_progress, dict) else {}
    progress["csv_only_mode"] = csv_only

    # Ensure completed/idle engines always report true cumulative numbers from discovery_cache.csv
    # even when active process has exited (progress_total == 0) and regardless of csv_only mode
    is_idle_or_completed = not progress.get("active") and (
        int(progress.get("progress_total", 0) or 0) == 0 or int(progress.get("progress_current", 0) or 0) == 0
    )
    if is_idle_or_completed or csv_only:
        rows = load_local_sheet_rows(base_dir) if csv_only else []
        cache_map = load_cache_map(cache=cache, base_dir=base_dir)
        if rows:
            metrics = compute_sheet_metrics_from_rows(rows, cache_map=cache_map)
            progress["total"] = max(int(progress.get("total", 0) or 0), metrics["total"])
            progress["scraped_count"] = max(int(progress.get("scraped_count", 0) or 0), metrics["scraped_count"])
            progress["tc_success"] = max(int(progress.get("tc_success", 0) or 0), metrics["tc_success"])
            progress["nim_count"] = max(int(progress.get("nim_count", 0) or 0), metrics["nim_count"])
            progress["gemini_count"] = max(int(progress.get("gemini_count", 0) or 0), metrics["gemini_count"])
            progress["tracxn_count"] = max(int(progress.get("tracxn_count", 0) or 0), metrics["tracxn_count"])
            progress["pf_completed"] = max(int(progress.get("pf_completed", 0) or 0), metrics["pf_completed"])
            progress["fully_completed"] = max(int(progress.get("fully_completed", 0) or 0), metrics["fully_completed"])
            progress["current"] = max(int(progress.get("current", 0) or 0), metrics["fully_completed"])
            if "progress_total" in progress:
                progress["progress_total"] = max(int(progress.get("progress_total", 0) or 0), progress["total"])
            if "progress_current" in progress:
                progress["progress_current"] = max(int(progress.get("progress_current", 0) or 0), progress["current"])
            if "progress_success" in progress:
                progress["progress_success"] = max(int(progress.get("progress_success", 0) or 0), progress["tc_success"])
            progress["eligible_completed"] = metrics["eligible_completed"]
        elif cache_map:
            synth_rows = [["", dom] + [""] * (TOTAL_SCHEMA_COLUMNS - 2) for dom in cache_map.keys()]
            metrics = compute_sheet_metrics_from_rows(synth_rows, cache_map=cache_map)
            progress["total"] = max(int(progress.get("total", 0) or 0), metrics["total"])
            progress["scraped_count"] = max(int(progress.get("scraped_count", 0) or 0), metrics["scraped_count"])
            progress["tc_success"] = max(int(progress.get("tc_success", 0) or 0), metrics["tc_success"])
            progress["nim_count"] = max(int(progress.get("nim_count", 0) or 0), metrics["nim_count"])
            progress["gemini_count"] = max(int(progress.get("gemini_count", 0) or 0), metrics["gemini_count"])
            progress["tracxn_count"] = max(int(progress.get("tracxn_count", 0) or 0), metrics["tracxn_count"])
            progress["pf_completed"] = max(int(progress.get("pf_completed", 0) or 0), metrics["pf_completed"])
            progress["fully_completed"] = max(int(progress.get("fully_completed", 0) or 0), metrics["fully_completed"])
            progress["current"] = max(int(progress.get("current", 0) or 0), metrics["fully_completed"])
            if "progress_total" in progress:
                progress["progress_total"] = max(int(progress.get("progress_total", 0) or 0), progress["total"])
            if "progress_current" in progress:
                progress["progress_current"] = max(int(progress.get("progress_current", 0) or 0), progress["current"])
            if "progress_success" in progress:
                progress["progress_success"] = max(int(progress.get("progress_success", 0) or 0), progress["tc_success"])
            progress["eligible_completed"] = metrics["eligible_completed"]
        else:
            progress["eligible_completed"] = int(progress.get("eligible_completed", 0) or 0)
    elif "eligible_completed" in progress and progress["eligible_completed"] is not None:
        progress["eligible_completed"] = int(progress["eligible_completed"])
    else:
        progress["eligible_completed"] = None

    return progress
