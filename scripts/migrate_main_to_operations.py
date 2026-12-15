#!/usr/bin/env python3
"""
Moderator script to safely transition Discovery Engine's 4 main fleet sheets
and local host caches/CSVs from the legacy 57-column `main` schema (`A..BE`)
to the 67-column `Operations` schema (`A..BO`) in place.

Behavior:
- Completed `main` rows (`CF->IF` & `IF->PF` DONE, or terminal exits like
  `TC == FAILED`, `NIM == NO_CONTENT`, `ESCALATED`, `MARKED_IRRELEVANT`, `SNOOZED`):
  remapped into their exact 67-column `Operations` positions so resume skips them.
  Additionally, already published/moved rows (`CF->IF` & `IF->PF` DONE) have
  existing Tracxn `BM`, `SF`, and `TDP ID` fetched via `/api/2.2/domains`,
  pushed to the SS `FWD` sheet with `SS Status = "Done"`, and marked in the main
  sheet as `Published` + `SS Handoff = "Sent (Migrated - <ts>)"` +
  `Manual Curation Status = "Done"` + `Manual Work to be done = "No"`.
- Unfinished `main` rows ("Drop and pick as new"): preserve `Cols A..AH` (`0..33`,
  input metadata + TC status/S3/Raw Data), clear `Engine Pick Time` (`18`),
  `Engine Clear Time` (`19`), and `Cols AI..BO` (`34..66`) so `Operations`
  runs fresh SD/LD + downstream phases cleanly from Row 3.
- Local host files (`discovery_cache.csv`, `.local_cache.csv`, `local_sheet.csv`,
  `next_day_pre_crawl.csv`): upgraded safely with timestamped backups while
  preserving `next_day_pre_crawl.csv`, `staged_domains.json`, `fleet_dedup.db`,
  and `.scraped_backlog.json`.
"""

import argparse
import asyncio
import concurrent.futures
import csv
import datetime
import fcntl
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import aiohttp
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv(REPO_ROOT / ".env", override=False)

from common.local_cache import LocalSheetCache
from common.schema_constants import sanitize_precrawl_row_to_op
from common.sr_integration import (
    OP_IDX_CF_IF_STATUS,
    OP_IDX_CURATION_TYPE,
    OP_IDX_ELIGIBLE_CPT,
    OP_IDX_FEED_ID,
    OP_IDX_FEED_NAME,
    OP_IDX_FEED_NUM,
    OP_IDX_FEED_VERIFICATION,
    OP_IDX_FUNNEL_RECHECK,
    OP_IDX_HASHTAGS_ADDED,
    OP_IDX_IF_ID,
    OP_IDX_IF_NAME,
    OP_IDX_IF_NAME_2,
    OP_IDX_IF_NUM,
    OP_IDX_IF_PF_STATUS,
    OP_IDX_IF_VALIDATION,
    OP_IDX_LD,
    OP_IDX_MANUAL_STATUS,
    OP_IDX_MANUAL_WORK,
    OP_IDX_PUB_FUNNEL_ID,
    OP_IDX_PUB_FUNNEL_NAME,
    OP_IDX_PUBLISHED_STATUS,
    OP_IDX_SD,
    OP_IDX_SS_HANDOFF,
    OP_IDX_TDP_ID,
    OP_SCHEMA_COL_COUNT,
    is_operations_row_eligible_for_cpt,
)
from common.ss_handoff import (
    _FEED_TYPE_BY_ID,
    _FEED_TYPE_BY_NAME,
    _clean,
    _norm_domain,
    fetch_tracxn_curation_types,
    push_published_domains_to_ss,
)
from common.tracxn_domain_ingestor import get_gspread_client, retry_call, rotate_gspread_service_account

logger = logging.getLogger("migrate_main_to_operations")

OPS_TEMPLATE_SHEET_ID = os.getenv("SHEET1_ID", "1rAOTaMFwXEYFdJHK5bfmA6qAqihCMESJ0vPVxz-C2gg").strip()
DEFAULT_TAB_NAME = os.getenv("CF_EXTRACTING_SHEET_NAME", "CF_IF_Engine_Database").strip() or "CF_IF_Engine_Database"

MAIN_FLEET_SHEETS: Dict[int, Dict[str, Any]] = {
    1: {
        "name": "Sheet1",
        "label": "FWD Engine 1",
        "sheet_id": os.getenv("SHEET1_ID", "1rAOTaMFwXEYFdJHK5bfmA6qAqihCMESJ0vPVxz-C2gg").strip(),
        "host": "Desktop-5080",
        "port": 8769,
    },
    2: {
        "name": "Sheet2",
        "label": "FWD Engine 2",
        "sheet_id": os.getenv("SHEET2_ID", "1PxCnjnDPBhgwSz53hs3mXMXdSkHB3LqDM_oZe00Cy00").strip(),
        "host": "Desktop-5080",
        "port": 8770,
    },
    3: {
        "name": "Sheet3",
        "label": "FWD Engine 3",
        "sheet_id": os.getenv("SHEET3_ID", "1rjLjNxnwwAkU5u2pH42bCOXRN-aSoIpac7c-Ffdd2dg").strip(),
        "host": "Desktop-5321",
        "port": 8771,
    },
    4: {
        "name": "Sheet4",
        "label": "FWD Engine 4",
        "sheet_id": os.getenv("SHEET4_ID", "1rAtY-yHOv2by40hHlqybf3RiMOxuizukoIpAeXyYsls").strip(),
        "host": "Desktop-5321",
        "port": 8772,
    },
}

_DONE_STATUSES = {"DONE", "TRUE", "YES", "MOVED", "MOVED_OUT", "PUBLISHED", "ALREADY_PUBLISHED"}
_TERMINAL_MOVEMENT_STATUSES = {
    "SNOOZED",
    "MARKED_IRRELEVANT",
    "MARKED_FOR_LATER",
    "ESCALATED",
    "SKIPPED_UNASSIGNABLE",
}
_ALL_MOVED_STATUSES = _DONE_STATUSES | _TERMINAL_MOVEMENT_STATUSES
_TERMINAL_IF_TOKENS = ("22", "23", "IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED")

_DEFAULT_FREEZE_ROWS = 2

# Canonical 67-column Row 1 section banners (matching OPS_TEMPLATE merges)
_row1_tmp = [""] * OP_SCHEMA_COL_COUNT
_row1_tmp[0] = "INPUT"
_row1_tmp[17] = "ENGINE STATS"
_row1_tmp[20] = "TECH CRALWER STATUS"
_row1_tmp[34] = "LLM PREDICTIONS"
_row1_tmp[48] = "TRACNX APIs"
_row1_tmp[52] = "Company Data Points"
_row1_tmp[63] = "Manual Curation"
OPS_ROW1_HEADERS: Tuple[str, ...] = tuple(_row1_tmp)

# Canonical 67-column Row 2 column headers (`A..BO`)
OPS_ROW2_HEADERS: Tuple[str, ...] = (
    # 0..33 (A..AH)
    "Domain",
    "Funnel Name",
    "Funnel ID",
    "Filter Group Name",
    "Filter Group ID",
    "Filter Name",
    "Filter ID",
    "Payload",
    "Platform Link",
    "Domain Status",
    "Domain Profile ID",
    "Global Published Status",
    "Published Date",
    "HashTag",
    "PS2 Variable",
    "PS2 Score",
    "Tracxn Platform\n(Descriptions + Titles + Headings)",
    "Database  Added Time",
    "Engine Pick Time",
    "Engine Clear Time",
    "Crawling Status",
    "Job ID",
    "TimeStamp",
    "Status",
    "Final URL",
    "S3 - HTML",
    "S3 - Markdown",
    "HTTP Status",
    "Signals",
    "Raw Data",
    "TimeStamp",
    "URL",
    "Error - Code",
    "Error - Reason",
    # 34..66 (AI..BO)
    "SD",
    "LD",
    "Industry Prediction\n(Industry Funnel Number)",
    "Industry Prediction\n(Industry Funnel Name)",
    "Industry Funnel ID",
    "Industry Funnel Name",
    "Flag - IF Verfication",
    "Feed Prediction",
    "Feed Name",
    "Feed ID",
    "Feed Verification\n(SR Prompts)",
    "Publish Funnel Name",
    "Publish Funnel ID",
    "Funnel Recheck",
    "CF->IF Movement",
    "IF->PF Movement",
    "Hashtags Added",
    "Eligible for CPT?",
    "Company Name",
    "FY",
    "Logo",
    "Address",
    "Linkedin",
    "Social Media",
    "Email",
    "Phone",
    "Published Status",
    "TDP ID",
    "SS Handoff",
    "IE Assigned",
    "Manual Curation Status",
    "Curation Type",
    "Manual Work to be done",
)


def _cell(row: Sequence[Any], idx: int) -> str:
    if idx < 0 or idx >= len(row):
        return ""
    return _clean(row[idx])


def _ist_timestamp_now() -> str:
    ist_tz = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    return datetime.datetime.now(ist_tz).strftime("%d/%b/%Y %H:%M:%S")


def _run_async_coro(coro: Any) -> Any:
    """Runs an async coroutine safely even if called from inside a running event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _col_letter(zero_based_idx: int) -> str:
    n = zero_based_idx + 1
    chars: List[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def _resolve_curation_type(feed_id: str, feed_name: str) -> str:
    fid = _clean(feed_id)
    fname = _clean(feed_name).lower()
    if fid and fid in _FEED_TYPE_BY_ID:
        return _FEED_TYPE_BY_ID[fid]
    if fname and fname in _FEED_TYPE_BY_NAME:
        return _FEED_TYPE_BY_NAME[fname]
    return ""


def detect_sheet_schema(row2: Sequence[Any]) -> str:
    """
    Distinguishes whether Row 2 headers already follow the 67-column Operations
    schema (`"ops_67"`) or the legacy 57-column main schema (`"main_57"`).
    Prevents double-shifting rows on re-runs.
    """
    normalized = [_clean(c).lower() for c in row2]
    col34 = normalized[34] if len(normalized) > 34 else ""
    col35 = normalized[35] if len(normalized) > 35 else ""
    if col34 == "sd" and col35 == "ld":
        return "ops_67"

    if len(normalized) >= 65 and any("published status" in c or "ss handoff" in c for c in normalized[58:]):
        return "ops_67"

    return "main_57"


def is_main_57_row_completed(row: Sequence[Any]) -> bool:
    """
    Returns True if a legacy 57-column `main` row has reached a completed or
    non-retryable terminal exit and should be preserved rather than dropped/re-run.
    """
    if not _cell(row, 0):
        return False

    tc_status = _cell(row, 23).upper()
    nim_status = _cell(row, 34).upper()
    if_status = _cell(row, 37).upper()
    cf_if = _cell(row, 49).upper()
    if_pf = _cell(row, 51).upper()

    if cf_if in _ALL_MOVED_STATUSES and if_pf in _ALL_MOVED_STATUSES:
        return True

    if tc_status == "FAILED":
        return True

    if nim_status in ("NO_CONTENT", "FAILED_NO_CONTENT"):
        return True

    is_terminal_if = any(tok in if_status for tok in _TERMINAL_IF_TOKENS)
    if is_terminal_if and cf_if in _ALL_MOVED_STATUSES:
        return True

    if cf_if in _TERMINAL_MOVEMENT_STATUSES:
        return True

    return False


def _build_main_hashtags_str(row: Sequence[Any]) -> str:
    tags: List[str] = []
    raw_added = _cell(row, 55)  # Main Col BD: Tags Added to Profile
    if raw_added:
        for tok in raw_added.split(","):
            t = tok.strip()
            if t and t not in tags:
                tags.append(t)

    if _cell(row, 53).upper() == "YES" and "bu_llm_industry_prediction" not in tags:
        tags.append("bu_llm_industry_prediction")
    if _cell(row, 54).upper() == "YES" and "bu_llm_feed_prediction" not in tags:
        tags.append("bu_llm_feed_prediction")
    if _cell(row, 56).lower() == "yes" and "bu_llm_discovery_processing" not in tags:
        tags.append("bu_llm_discovery_processing")

    return ", ".join(tags)


def migrate_row_57_to_67(
    row: Sequence[Any],
    ts_str: Optional[str] = None,
    tracxn_meta: Optional[Dict[str, Dict[str, str]]] = None,
) -> Tuple[List[str], Optional[Dict[str, str]]]:
    """
    Converts one legacy 57-column `main` row into a 67-column `Operations` row.

    Returns `(migrated_67_row, ss_handoff_record_or_None)`.
    - Unfinished rows keep `0..33` (`A..AH`), clear `Engine Pick/Clear Time`
      (`18..19`), and drop `34..66` (`AI..BO`) so Operations picks them up as new.
    - Completed PF-moved rows (`CF->IF` & `IF->PF` DONE) shift predictions,
      preserve hashtags, populate Tracxn BM/SF/TDP metadata, mark the main row
      `Published` + `Sent (Migrated - <ts>)` + `Done` + `Manual Work = No`, and
      emit an SS `FWD` completion record with `SS Status = "Done"`.
    """
    op = [""] * OP_SCHEMA_COL_COUNT
    domain = _cell(row, 0)
    if not domain:
        return op, None

    for idx in range(min(34, len(row))):
        op[idx] = _clean(row[idx])

    if not is_main_57_row_completed(row):
        op[18] = ""
        op[19] = ""
        return op, None

    ts_val = ts_str or _ist_timestamp_now()
    tc_status = _cell(row, 23).upper()
    nim_status = _cell(row, 34).upper()
    cf_if = _cell(row, 49).upper()
    if_pf = _cell(row, 51).upper()

    # Keep `is_row_fully_completed` satisfied for terminal main TC failures
    if tc_status == "FAILED" and "WATERFALL" not in op[28].upper():
        op[28] = f"{op[28]} | WATERFALL_FAILED".strip(" |")

    op[OP_IDX_SD] = _cell(row, 34) if nim_status in ("NO_CONTENT", "FAILED_NO_CONTENT") else ""
    op[OP_IDX_LD] = _cell(row, 35)
    op[OP_IDX_IF_NUM] = _cell(row, 37)
    op[OP_IDX_IF_NAME] = _cell(row, 38)
    op[OP_IDX_IF_ID] = _cell(row, 39)
    op[OP_IDX_IF_NAME_2] = _cell(row, 38)
    op[OP_IDX_IF_VALIDATION] = _cell(row, 41)
    op[OP_IDX_FEED_NUM] = _cell(row, 43)
    op[OP_IDX_FEED_NAME] = _cell(row, 44)
    op[OP_IDX_FEED_ID] = _cell(row, 45)
    op[OP_IDX_FEED_VERIFICATION] = ""
    op[OP_IDX_PUB_FUNNEL_NAME] = _cell(row, 46)
    op[OP_IDX_PUB_FUNNEL_ID] = _cell(row, 47)
    op[OP_IDX_FUNNEL_RECHECK] = ""
    op[OP_IDX_CF_IF_STATUS] = _cell(row, 49)
    op[OP_IDX_IF_PF_STATUS] = _cell(row, 51)
    op[OP_IDX_HASHTAGS_ADDED] = _build_main_hashtags_str(row)

    pf_moved = cf_if in _DONE_STATUSES and if_pf in _DONE_STATUSES
    if not pf_moved:
        op[OP_IDX_ELIGIBLE_CPT] = "No"
        op[OP_IDX_PUBLISHED_STATUS] = "" if tc_status == "FAILED" else "Rejected"
        op[OP_IDX_MANUAL_STATUS] = "" if tc_status == "FAILED" else "Done"
        op[OP_IDX_MANUAL_WORK] = "No"
        return op, None

    dom_norm = _norm_domain(domain)
    meta = (tracxn_meta or {}).get(dom_norm) or (tracxn_meta or {}).get(domain.lower()) or {}
    bm = _clean(meta.get("bm"))
    sf = _clean(meta.get("sf"))
    tdp_id = _clean(meta.get("tdp_id"))
    if not op[OP_IDX_FEED_ID] and meta.get("feed_id"):
        op[OP_IDX_FEED_ID] = _clean(meta.get("feed_id"))

    curation_type = (
        _clean(meta.get("curation_type"))
        or _resolve_curation_type(op[OP_IDX_FEED_ID], op[OP_IDX_FEED_NAME])
        or "Automated"
    )

    op[OP_IDX_ELIGIBLE_CPT] = "Yes" if is_operations_row_eligible_for_cpt(op) else "No"
    op[OP_IDX_PUBLISHED_STATUS] = "Published"
    op[OP_IDX_TDP_ID] = tdp_id
    op[OP_IDX_SS_HANDOFF] = f"Sent (Migrated - {ts_val})"
    op[OP_IDX_MANUAL_STATUS] = "Done"
    op[OP_IDX_CURATION_TYPE] = curation_type
    op[OP_IDX_MANUAL_WORK] = "No"

    ss_rec = {
        "domain": domain,
        "domain_profile_id": op[10],
        "sd": op[OP_IDX_SD],
        "ld": op[OP_IDX_LD],
        "feed": op[OP_IDX_FEED_NAME] or op[OP_IDX_FEED_NUM],
        "feed_id": op[OP_IDX_FEED_ID],
        "tdp_id": tdp_id,
        "curation_type": curation_type,
        "bm": bm,
        "sf": sf,
        "ss_closure_at": ts_val,
        "ss_status": "Done",
        "auto_bm_sf": True,
    }
    return op, ss_rec


def _sync_completed_cache_record(
    rec: Dict[str, str],
    op_row: Optional[Sequence[Any]],
) -> None:
    if op_row and len(op_row) >= OP_SCHEMA_COL_COUNT:
        rec["sr_sd"] = _cell(op_row, OP_IDX_SD) or rec.get("sr_sd", "")
        rec["sr_ld"] = _cell(op_row, OP_IDX_LD) or rec.get("sr_ld", "") or rec.get("output_data_summery", "")
        rec["output_data_if"] = _cell(op_row, OP_IDX_IF_NUM) or rec.get("output_data_if", "")
        rec["output_data_if_name"] = _cell(op_row, OP_IDX_IF_NAME) or rec.get("output_data_if_name", "")
        rec["output_data_if_id"] = _cell(op_row, OP_IDX_IF_ID) or rec.get("output_data_if_id", "")
        rec["output_data_if_validation"] = _cell(op_row, OP_IDX_IF_VALIDATION) or rec.get("output_data_if_validation", "")
        rec["output_data_feed"] = _cell(op_row, OP_IDX_FEED_NUM) or rec.get("output_data_feed", "")
        rec["final_feed_name"] = _cell(op_row, OP_IDX_FEED_NAME) or rec.get("final_feed_name", "")
        rec["final_feed_id"] = _cell(op_row, OP_IDX_FEED_ID) or rec.get("final_feed_id", "")
        rec["final_pub_funnel_name"] = _cell(op_row, OP_IDX_PUB_FUNNEL_NAME) or rec.get("final_pub_funnel_name", "")
        rec["final_pub_funnel_id"] = _cell(op_row, OP_IDX_PUB_FUNNEL_ID) or rec.get("final_pub_funnel_id", "")
        rec["cf_if_status"] = _cell(op_row, OP_IDX_CF_IF_STATUS) or rec.get("cf_if_status", "")
        rec["if_pf_status"] = _cell(op_row, OP_IDX_IF_PF_STATUS) or rec.get("if_pf_status", "")
        rec["combined_hashtags"] = _cell(op_row, OP_IDX_HASHTAGS_ADDED) or rec.get("combined_hashtags", "")
        rec["eligible_cpt"] = _cell(op_row, OP_IDX_ELIGIBLE_CPT) or rec.get("eligible_cpt", "")
        rec["cdp_published_status"] = _cell(op_row, OP_IDX_PUBLISHED_STATUS) or rec.get("cdp_published_status", "")
        rec["tdp_id"] = _cell(op_row, OP_IDX_TDP_ID) or rec.get("tdp_id", "")
        rec["ss_handoff"] = _cell(op_row, OP_IDX_SS_HANDOFF) or rec.get("ss_handoff", "")
        rec["manual_status"] = _cell(op_row, OP_IDX_MANUAL_STATUS) or "Done"
        rec["curation_type"] = _cell(op_row, OP_IDX_CURATION_TYPE) or rec.get("curation_type", "")
        rec["manual_work"] = _cell(op_row, OP_IDX_MANUAL_WORK) or "No"
        if _cell(op_row, 28):
            rec["tc_signals"] = _cell(op_row, 28)
        return

    if not rec.get("sr_ld") and rec.get("output_data_summery"):
        rec["sr_ld"] = rec["output_data_summery"]
    if not rec.get("cdp_published_status") and str(rec.get("if_pf_status", "")).upper() in _DONE_STATUSES:
        rec["cdp_published_status"] = "Published"
    rec.setdefault("manual_status", "Done")
    if not rec.get("manual_status"):
        rec["manual_status"] = "Done"
    rec["manual_work"] = "No"


def _reset_unfinished_cache_record(rec: Dict[str, str]) -> None:
    clear_fields = (
        "enginePickedTime",
        "engineClearedTime",
        "engineClearedStatus",
        "engineTimeTaken",
        "summary_status",
        "output_data_summery",
        "col_ak_input",
        "sr_sd",
        "sr_ld",
        "output_data_if",
        "output_data_if_name",
        "output_data_if_id",
        "output_data_if_validation",
        "output_data_feed",
        "final_feed_name",
        "final_feed_id",
        "feed_verification",
        "final_pub_funnel_name",
        "final_pub_funnel_id",
        "funnel_recheck",
        "cf_if_status",
        "cf_if_time",
        "if_pf_status",
        "if_pf_time",
        "tag_status_if",
        "tag_status_pf",
        "combined_hashtags",
        "eligible_cpt",
        "cdp_company_name",
        "cdp_fy",
        "cdp_logo",
        "cdp_address",
        "cdp_linkedin",
        "cdp_social_media",
        "cdp_email",
        "cdp_phone",
        "cdp_contact_details",
        "cdp_published_status",
        "tdp_id",
        "ss_handoff",
        "ie_assigned",
        "manual_status",
        "curation_type",
        "manual_work",
        "manual_team",
        "manual_reason",
    )
    for field in clear_fields:
        rec[field] = ""
    rec["gsheet_synced"] = "0"


def migrate_local_cache_csv(
    csv_path: str,
    completed_domains: Set[str],
    unfinished_domains: Set[str],
    migrated_rows_by_domain: Optional[Dict[str, List[str]]] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    """
    Upgrades `discovery_cache.csv` / `.local_cache.csv` to the 67-col `CSV_FIELDS`
    layout. Preserves `tc_*` and raw `scrappingBeautySoup` for all rows; syncs
    completed rows so `is_fully_completed()` holds, and clears stale `main`
    summaries/predictions on unfinished rows so Operations re-processes them.
    """
    stats = {"total_records": 0, "completed_upgraded": 0, "unfinished_reset": 0, "untouched": 0}
    if not csv_path or not os.path.exists(csv_path):
        return stats

    if os.path.getsize(csv_path) == 0:
        return stats

    norm_completed = {_norm_domain(d) for d in completed_domains if _norm_domain(d)}
    norm_unfinished = {_norm_domain(d) for d in unfinished_domains if _norm_domain(d)}
    migrated_map = {_norm_domain(k): v for k, v in (migrated_rows_by_domain or {}).items() if _norm_domain(k)}

    # Read purely with csv.DictReader so dry_run=True never mutates disk via LocalSheetCache.load().
    records_by_domain: Dict[str, Dict[str, str]] = {}
    with open(csv_path, "r", encoding="utf-8", newline="", errors="ignore") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row.pop(None, None)
            dom_norm = _norm_domain(row.get("domain", ""))
            if dom_norm:
                clean_rec = {k: str(row.get(k, "") or "") for k in LocalSheetCache.CSV_FIELDS}
                if not clean_rec.get("domain"):
                    clean_rec["domain"] = dom_norm
                records_by_domain[dom_norm] = clean_rec

    stats["total_records"] = len(records_by_domain)
    for dom_norm, rec in records_by_domain.items():
        op_row = migrated_map.get(dom_norm)
        if dom_norm in norm_completed:
            _sync_completed_cache_record(rec, op_row)
            stats["completed_upgraded"] += 1
        elif dom_norm in norm_unfinished:
            _reset_unfinished_cache_record(rec)
            stats["unfinished_reset"] += 1
        else:
            stats["untouched"] += 1

    if not dry_run:
        tmp_path = f"{csv_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=LocalSheetCache.CSV_FIELDS)
            writer.writeheader()
            for rec in records_by_domain.values():
                writer.writerow({k: rec.get(k, "") for k in LocalSheetCache.CSV_FIELDS})
        os.replace(tmp_path, csv_path)
    return stats


def migrate_local_sheet_csv(
    csv_path: str,
    migrated_rows_by_domain: Optional[Dict[str, List[str]]] = None,
    ts_str: Optional[str] = None,
    tracxn_meta: Optional[Dict[str, Dict[str, str]]] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    """
    Upgrades `Sheet*/local_sheet.csv` to 67-column Operations headers while
    preserving full raw markdown in Col AD (idx 29) if present locally.
    """
    stats = {"rows": 0, "migrated": 0, "already_ops": 0}
    if not csv_path or not os.path.exists(csv_path):
        return stats

    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        all_rows = list(csv.reader(f))
    if not all_rows:
        return stats

    row0_cell0 = _clean(all_rows[0][0]).lower() if all_rows[0] else ""
    row1_cell0 = _clean(all_rows[1][0]).lower() if len(all_rows) > 1 and all_rows[1] else ""
    has_two_headers = row1_cell0 == "domain"
    has_one_header = (not has_two_headers) and row0_cell0 == "domain"
    header_idx = 1 if has_two_headers else (0 if has_one_header else -1)
    schema = detect_sheet_schema(all_rows[header_idx]) if header_idx >= 0 else ("ops_67" if len(all_rows[0]) >= 65 else "main_57")
    if schema == "ops_67":
        stats["already_ops"] = max(0, len(all_rows) - (header_idx + 1))
        return stats

    out_rows: List[List[str]] = []
    if has_two_headers:
        out_rows.append(list(OPS_ROW1_HEADERS))
        out_rows.append(list(OPS_ROW2_HEADERS))
        data_rows = all_rows[2:]
    elif has_one_header:
        out_rows.append(list(OPS_ROW2_HEADERS))
        data_rows = all_rows[1:]
    else:
        data_rows = all_rows

    migrated_map = {_norm_domain(k): v for k, v in (migrated_rows_by_domain or {}).items() if _norm_domain(k)}
    stats["rows"] = len(data_rows)

    for row in data_rows:
        dom_norm = _norm_domain(_cell(row, 0))
        if not dom_norm:
            continue
        sheet_op = migrated_map.get(dom_norm)
        raw_local_ad = _cell(row, 29)
        if sheet_op is not None:
            new_row = list(sheet_op)
        else:
            new_row, _ = migrate_row_57_to_67(row, ts_str=ts_str, tracxn_meta=tracxn_meta)
        # Keep local CSV raw markdown text if fuller than sheet placeholder
        if raw_local_ad and raw_local_ad != "Raw Data Appended - csv only":
            new_row[29] = raw_local_ad
        out_rows.append(new_row)
        stats["migrated"] += 1

    if not dry_run:
        tmp_path = f"{csv_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(out_rows)
        os.replace(tmp_path, csv_path)
    return stats


def sanitize_local_precrawl_csv(csv_path: str, dry_run: bool = False) -> Dict[str, int]:
    """
    Sanitizes `next_day_pre_crawl.csv` in place to canonical 67-column rows via
    `sanitize_precrawl_row_to_op`, preserving TC Job IDs/Raw Data and clearing any
    legacy `main` `"SUCCESS"` marker in Col AI (idx 34).
    """
    stats = {"rows": 0, "sanitized": 0}
    if not csv_path or not os.path.exists(csv_path):
        return stats

    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        rows = list(csv.reader(f))
    stats["rows"] = len(rows)
    if not rows:
        return stats

    sanitized_rows = [sanitize_precrawl_row_to_op(r) for r in rows if r and _clean(r[0])]
    stats["sanitized"] = len(sanitized_rows)
    if not dry_run:
        tmp_path = f"{csv_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(sanitized_rows)
        os.replace(tmp_path, csv_path)
    return stats


async def _fetch_tracxn_meta_batch(
    domains_with_feeds: List[Tuple[str, str, str]],
) -> Dict[str, Dict[str, str]]:
    """
    Batch-fetches existing `curation_type`, `tdp_id`, `bm`, and `sf` from Tracxn
    `/api/2.2/domains` (read-only query) across completed migrated rows.
    """
    if not domains_with_feeds:
        return {}

    raw_pool = os.getenv("TRACXN_ACCESS_TOKENS", "") or os.getenv("TRACXN_API_TOKENS", "") or os.getenv("TRACXN_API_TOKEN", "")
    tokens = [t.strip() for t in raw_pool.replace("\n", ",").split(",") if t.strip()]
    tok = tokens[0] if tokens else ""

    tdp_out: Dict[str, str] = {}
    bm_sf_out: Dict[str, Tuple[str, str]] = {}
    ctypes: Dict[str, str] = {}
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as session:
        ctypes = await fetch_tracxn_curation_types(
            session=session,
            domains_with_feeds=domains_with_feeds,
            token=tok,
            tdp_out=tdp_out,
            bm_sf_out=bm_sf_out,
        )

    meta: Dict[str, Dict[str, str]] = {}
    for dom, _fid, _fname in domains_with_feeds:
        dn = _norm_domain(dom)
        if not dn:
            continue
        bm, sf = bm_sf_out.get(dn, ("", ""))
        meta[dn] = {
            "bm": bm,
            "sf": sf,
            "tdp_id": tdp_out.get(dn, ""),
            "curation_type": ctypes.get(dn, ""),
        }
    return meta


def apply_ops_template_formatting(
    gc: Any,
    target_sheet_id: str,
    tab_name: str = DEFAULT_TAB_NAME,
    template_sheet_id: str = OPS_TEMPLATE_SHEET_ID,
) -> bool:
    """
    Resizes target sheet to >= 67 columns, applies OPS template Row 1-2 headers,
    header cell styles, column pixel widths, Row 1 section merges, and frozen
    2-row view without altering data rows (Row 3+).
    """
    sh_target = retry_call(lambda: gc.open_by_key(target_sheet_id), on_rate_limit=rotate_gspread_service_account)
    ws_target = retry_call(lambda: sh_target.worksheet(tab_name), on_rate_limit=rotate_gspread_service_account)
    target_gid = ws_target.id

    if ws_target.col_count < OP_SCHEMA_COL_COUNT:
        retry_call(lambda: ws_target.resize(cols=OP_SCHEMA_COL_COUNT), on_rate_limit=rotate_gspread_service_account)

    sh_tpl = retry_call(lambda: gc.open_by_key(template_sheet_id), on_rate_limit=rotate_gspread_service_account)
    tpl_meta = retry_call(
        lambda: sh_tpl.fetch_sheet_metadata(params={"ranges": f"{tab_name}!A1:BJ2", "includeGridData": True}),
        on_rate_limit=rotate_gspread_service_account,
    )
    tpl_ws_meta = next((s for s in tpl_meta.get("sheets", []) if s.get("properties", {}).get("title") == tab_name), None)

    requests: List[Dict[str, Any]] = [
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": target_gid,
                    "gridProperties": {"frozenRowCount": _DEFAULT_FREEZE_ROWS, "hideGridlines": True},
                },
                "fields": "gridProperties.frozenRowCount,gridProperties.hideGridlines",
            }
        },
        {
            "unmergeCells": {
                "range": {
                    "sheetId": target_gid,
                    "startRowIndex": 0,
                    "endRowIndex": 2,
                    "startColumnIndex": 0,
                    "endColumnIndex": OP_SCHEMA_COL_COUNT,
                }
            }
        },
    ]

    if tpl_ws_meta:
        grid_block = (tpl_ws_meta.get("data") or [{}])[0]
        for col_idx, col_info in enumerate(grid_block.get("columnMetadata", [])[:OP_SCHEMA_COL_COUNT]):
            px = col_info.get("pixelSize")
            if px:
                requests.append({
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": target_gid,
                            "dimension": "COLUMNS",
                            "startIndex": col_idx,
                            "endIndex": col_idx + 1,
                        },
                        "properties": {"pixelSize": int(px)},
                        "fields": "pixelSize",
                    }
                })

        tpl_row_data = grid_block.get("rowData", [])
        if len(tpl_row_data) >= 2:
            cleaned_rows = []
            for r_obj in tpl_row_data[:2]:
                vals = []
                for cell_obj in r_obj.get("values", [])[:OP_SCHEMA_COL_COUNT]:
                    fmt = cell_obj.get("userEnteredFormat")
                    vals.append({"userEnteredFormat": fmt} if fmt else {})
                cleaned_rows.append({"values": vals})
            requests.append({
                "updateCells": {
                    "range": {
                        "sheetId": target_gid,
                        "startRowIndex": 0,
                        "endRowIndex": 2,
                        "startColumnIndex": 0,
                        "endColumnIndex": OP_SCHEMA_COL_COUNT,
                    },
                    "rows": cleaned_rows,
                    "fields": "userEnteredFormat",
                }
            })

        for merge in tpl_ws_meta.get("merges", []):
            if merge.get("endRowIndex", 0) <= 2 and merge.get("endColumnIndex", 0) <= OP_SCHEMA_COL_COUNT:
                requests.append({
                    "mergeCells": {
                        "range": {
                            "sheetId": target_gid,
                            "startRowIndex": merge["startRowIndex"],
                            "endRowIndex": merge["endRowIndex"],
                            "startColumnIndex": merge["startColumnIndex"],
                            "endColumnIndex": merge["endColumnIndex"],
                        },
                        "mergeType": "MERGE_ALL",
                    }
                })

    retry_call(lambda: sh_target.batch_update({"requests": requests}), on_rate_limit=rotate_gspread_service_account)
    retry_call(
        lambda: ws_target.update(
            range_name="A1:BJ2",
            values=[list(OPS_ROW1_HEADERS), list(OPS_ROW2_HEADERS)],
            value_input_option="RAW",
        ),
        on_rate_limit=rotate_gspread_service_account,
    )
    return True


def _write_json_backup(
    backup_dir: str,
    sheet_label: str,
    sheet_id: str,
    tab_name: str,
    schema_before: str,
    all_values: List[List[str]],
    ts_slug: str,
) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    out_path = os.path.join(backup_dir, f"main_to_ops_{sheet_label}_{ts_slug}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "sheet_label": sheet_label,
                "sheet_id": sheet_id,
                "tab_name": tab_name,
                "schema_before": schema_before,
                "captured_at": ts_slug,
                "row_count": len(all_rows := all_values),
                "values": all_rows,
            },
            f,
            ensure_ascii=False,
        )
    return out_path


def _backup_local_file(path: str, ts_slug: str) -> Optional[str]:
    if not path or not os.path.exists(path):
        return None
    bak = f"{path}.bak_{ts_slug}"
    shutil.copy2(path, bak)
    return bak


def _batch_write_sheet_rows(ws: Any, rows: List[List[str]], start_row: int = 3, chunk_size: int = 1000) -> None:
    if not rows:
        return
    last_col = _col_letter(OP_SCHEMA_COL_COUNT - 1)  # "BO"
    for offset in range(0, len(rows), chunk_size):
        chunk = rows[offset : offset + chunk_size]
        r_start = start_row + offset
        r_end = r_start + len(chunk) - 1
        rng = f"A{r_start}:{last_col}{r_end}"
        retry_call(
            lambda r=rng, c=chunk: ws.update(range_name=r, values=c, value_input_option="USER_ENTERED"),
            on_rate_limit=rotate_gspread_service_account,
        )


def migrate_single_sheet(
    gc: Any,
    sheet_num: int,
    sheet_id: str,
    tab_name: str = DEFAULT_TAB_NAME,
    host_dir: Optional[str] = None,
    backup_dir: str = str(REPO_ROOT / "backups"),
    dry_run: bool = True,
    push_ss: bool = True,
    fetch_tracxn_meta: bool = True,
    ts_str: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Inspects (dry-run) or migrates one main-fleet sheet and its optional local
    `Sheet<N>` directory files from legacy 57-col `main` to 67-col `Operations`.
    """
    ts_val = ts_str or _ist_timestamp_now()
    ts_slug = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    label = f"Sheet{sheet_num}"

    sh = retry_call(lambda: gc.open_by_key(sheet_id), on_rate_limit=rotate_gspread_service_account)
    ws = retry_call(lambda: sh.worksheet(tab_name), on_rate_limit=rotate_gspread_service_account)

    # Fast 1-row check so already-migrated OPS sheets do not download thousands of rows on startup.
    row2 = retry_call(lambda: ws.row_values(2), on_rate_limit=rotate_gspread_service_account)
    schema = detect_sheet_schema(row2)

    summary: Dict[str, Any] = {
        "sheet_num": sheet_num,
        "sheet_label": label,
        "sheet_id": sheet_id,
        "schema_before": schema,
        "dry_run": dry_run,
        "total_data_rows": 0,
        "completed_pf_done": 0,
        "completed_terminal_non_pf": 0,
        "unfinished_dropped": 0,
        "ss_records_prepared": 0,
        "ss_records_pushed": 0,
        "backup_path": "",
        "local_files": {},
    }

    if schema == "ops_67":
        logger.info(f"[{label}] Already on 67-col Operations schema (`ops_67`). Skipping sheet row-shift.")
        return summary

    all_values = retry_call(lambda: ws.get_all_values(), on_rate_limit=rotate_gspread_service_account)
    data_rows = all_values[2:] if len(all_values) > 2 else []

    completed_domains: Set[str] = set()
    unfinished_domains: Set[str] = set()
    pf_done_feed_inputs: List[Tuple[str, str, str]] = []

    for r in data_rows:
        dom = _cell(r, 0)
        if not dom:
            continue
        summary["total_data_rows"] += 1
        dn = _norm_domain(dom)
        if is_main_57_row_completed(r):
            completed_domains.add(dn)
            if _cell(r, 49).upper() in _DONE_STATUSES and _cell(r, 51).upper() in _DONE_STATUSES:
                summary["completed_pf_done"] += 1
                pf_done_feed_inputs.append((dom, _cell(r, 45), _cell(r, 44) or _cell(r, 43)))
            else:
                summary["completed_terminal_non_pf"] += 1
        else:
            unfinished_domains.add(dn)
            summary["unfinished_dropped"] += 1

    tracxn_meta: Dict[str, Dict[str, str]] = {}
    if fetch_tracxn_meta and pf_done_feed_inputs and not dry_run:
        tracxn_meta = _run_async_coro(_fetch_tracxn_meta_batch(pf_done_feed_inputs))

    migrated_rows: List[List[str]] = []
    migrated_by_domain: Dict[str, List[str]] = {}
    ss_records: List[Dict[str, str]] = []

    for r in data_rows:
        dom = _cell(r, 0)
        if not dom:
            migrated_rows.append([""] * OP_SCHEMA_COL_COUNT)
            continue
        op_row, ss_rec = migrate_row_57_to_67(r, ts_str=ts_val, tracxn_meta=tracxn_meta)
        migrated_rows.append(op_row)
        migrated_by_domain[_norm_domain(dom)] = op_row
        if ss_rec is not None:
            ss_records.append(ss_rec)

    summary["ss_records_prepared"] = len(ss_records)

    if not dry_run:
        summary["backup_path"] = _write_json_backup(
            backup_dir, label, sheet_id, tab_name, schema, all_values, ts_slug
        )
        if push_ss and ss_records:
            try:
                summary["ss_records_pushed"] = _run_async_coro(push_published_domains_to_ss(ss_records))
            except Exception as ss_err:
                logger.error(
                    f"[{label}] SS Handoff push failed during auto-migration ({ss_err}). "
                    "Clearing SS Handoff stamps so rows can sync once SS sheet permissions are ready."
                )
                summary["ss_error"] = str(ss_err)
                for row_out in migrated_rows:
                    if len(row_out) > OP_IDX_SS_HANDOFF and str(row_out[OP_IDX_SS_HANDOFF]).startswith("Sent (Migrated"):
                        row_out[OP_IDX_SS_HANDOFF] = ""

        apply_ops_template_formatting(gc, sheet_id, tab_name=tab_name, template_sheet_id=OPS_TEMPLATE_SHEET_ID)
        _batch_write_sheet_rows(ws, migrated_rows, start_row=3)

    if host_dir:
        sheet_dir = os.path.join(host_dir, label)
        if os.path.isdir(sheet_dir):
            for cache_name in ("discovery_cache.csv", ".local_cache.csv"):
                cpath = os.path.join(sheet_dir, cache_name)
                if os.path.exists(cpath):
                    if not dry_run:
                        _backup_local_file(cpath, ts_slug)
                    summary["local_files"][cache_name] = migrate_local_cache_csv(
                        cpath,
                        completed_domains=completed_domains,
                        unfinished_domains=unfinished_domains,
                        migrated_rows_by_domain=migrated_by_domain,
                        dry_run=dry_run,
                    )

            lpath = os.path.join(sheet_dir, "local_sheet.csv")
            if os.path.exists(lpath):
                if not dry_run:
                    _backup_local_file(lpath, ts_slug)
                summary["local_files"]["local_sheet.csv"] = migrate_local_sheet_csv(
                    lpath,
                    migrated_rows_by_domain=migrated_by_domain,
                    ts_str=ts_val,
                    tracxn_meta=tracxn_meta,
                    dry_run=dry_run,
                )

            ppath = os.path.join(sheet_dir, "next_day_pre_crawl.csv")
            if os.path.exists(ppath):
                if not dry_run:
                    _backup_local_file(ppath, ts_slug)
                summary["local_files"]["next_day_pre_crawl.csv"] = sanitize_local_precrawl_csv(
                    ppath, dry_run=dry_run
                )

    return summary


def ensure_operations_sheet_migrated(
    sheet_num: int,
    sheet_id: str,
    sheet_dir: str,
    tab_name: str = DEFAULT_TAB_NAME,
    gc: Any = None,
) -> Dict[str, Any]:
    """
    Idempotent, file-locked auto-migration guard called at service startup and
    before pipeline runs on the `Operations` branch.

    Checks Row 2 of `sheet_id`; if still `main_57`, upgrades formatting, headers,
    rows, SS handoffs, and local CSVs to `ops_67` automatically before processing.
    """
    sid = _clean(sheet_id)
    if not sid:
        return {"status": "skipped", "reason": "empty_sheet_id", "sheet_num": sheet_num}
    if os.getenv("DISABLE_OPS_AUTO_MIGRATION", "").strip().lower() in ("1", "true", "yes"):
        return {"status": "skipped", "reason": "disabled_by_env", "sheet_num": sheet_num}

    os.makedirs(sheet_dir, exist_ok=True)
    lock_path = os.path.join(sheet_dir, ".ops_migration.lock")
    host_dir = os.path.dirname(os.path.abspath(sheet_dir))
    backup_dir = os.path.join(host_dir, "backups")

    lock_f = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        client = gc or get_gspread_client()
        summary = migrate_single_sheet(
            gc=client,
            sheet_num=sheet_num,
            sheet_id=sid,
            tab_name=tab_name,
            host_dir=host_dir,
            backup_dir=backup_dir,
            dry_run=False,
            push_ss=True,
            fetch_tracxn_meta=True,
        )
        if summary.get("schema_before") == "main_57":
            logger.info(
                f"[Sheet{sheet_num}] Auto-migrated `main_57` -> `ops_67` cleanly "
                f"(total={summary.get('total_data_rows')}, pf_done={summary.get('completed_pf_done')}, "
                f"dropped={summary.get('unfinished_dropped')})."
            )
        return summary
    finally:
        try:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_f.close()


async def async_ensure_operations_sheet_migrated(
    sheet_num: int,
    sheet_id: str,
    sheet_dir: str,
    tab_name: str = DEFAULT_TAB_NAME,
    gc: Any = None,
) -> Dict[str, Any]:
    """Async wrapper running `ensure_operations_sheet_migrated` off the event loop."""
    return await asyncio.to_thread(
        ensure_operations_sheet_migrated,
        sheet_num,
        sheet_id,
        sheet_dir,
        tab_name,
        gc,
    )


def audit_env_for_operations(env_path: str) -> Dict[str, Any]:
    """
    Audits a host `.env` file for required Operations-branch fleet alignment:
    verifies `FLEET_ROLE=operations`, expected per-host `FLEET_SHEETS`,
    main fleet `SHEET1_ID..SHEET4_ID`, and separate NIM stage key pools.
    """
    issues: List[str] = []
    if not os.path.exists(env_path):
        return {"ok": False, "issues": [f"Missing .env at {env_path}"], "parsed": {}}

    parsed: Dict[str, str] = {}
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            parsed[k.strip()] = v.strip().strip('"').strip("'")

    if parsed.get("FLEET_ROLE", "").lower() != "operations":
        issues.append(f"FLEET_ROLE should be 'operations' (found: {parsed.get('FLEET_ROLE', '')!r})")

    for snum, cfg in MAIN_FLEET_SHEETS.items():
        env_key = f"SHEET{snum}_ID"
        cur_val = parsed.get(env_key, "")
        if cur_val != cfg["sheet_id"]:
            issues.append(f"{env_key}={cur_val!r} differs from main fleet sheet {cfg['sheet_id']!r} ({cfg['label']})")

    for model_var in (
        "NVIDIA_SD_LD_MODEL",
        "NVIDIA_IF_MODEL",
        "NVIDIA_FEED_GENERATION_MODEL",
        "GEMINI_FEED_CHECK_MODEL",
    ):
        if not parsed.get(model_var):
            issues.append(f"Missing {model_var}")

    return {"ok": len(issues) == 0, "issues": issues, "parsed_keys": sorted(parsed.keys())}


def _parse_sheet_selection(raw_sheets: str) -> List[int]:
    val = _clean(raw_sheets).lower()
    if not val or val == "all":
        return [1, 2, 3, 4]
    out: List[int] = []
    for tok in val.split(","):
        tok = tok.strip()
        if not tok:
            continue
        num = int(tok)
        if num not in MAIN_FLEET_SHEETS:
            raise ValueError(f"Unsupported sheet number: {num} (expected 1..4)")
        if num not in out:
            out.append(num)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely migrate main-branch 57-col sheets and local caches to Operations 67-col schema."
    )
    parser.add_argument(
        "--sheets",
        default="all",
        help="Comma-separated sheet numbers (e.g. '1,2', '3,4', or 'all'). Default: all",
    )
    parser.add_argument(
        "--sheet-id",
        default="",
        help="Optional explicit Google Sheet ID override (when migrating a single sheet number).",
    )
    parser.add_argument(
        "--tab",
        default=DEFAULT_TAB_NAME,
        help=f"Target worksheet tab name (default: {DEFAULT_TAB_NAME})",
    )
    parser.add_argument(
        "--host-dir",
        default="",
        help="Optional repo root containing Sheet1..Sheet4 folders for local CSV/cache migration.",
    )
    parser.add_argument(
        "--backup-dir",
        default=str(REPO_ROOT / "backups"),
        help="Directory for pre-migration JSON backups.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute live writes to Sheets, SS Handoff, and local CSVs (default is read-only --dry-run).",
    )
    parser.add_argument(
        "--skip-ss",
        action="store_true",
        help="Skip pushing completed PF-moved rows to the SS FWD sheet.",
    )
    parser.add_argument(
        "--skip-tracxn-meta",
        action="store_true",
        help="Skip Tracxn /api/2.2/domains BM/SF/TDP lookup during migration.",
    )
    parser.add_argument(
        "--use-backup-sa",
        action="store_true",
        help="Prefer GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON for Google Sheets requests.",
    )
    parser.add_argument(
        "--check-env",
        default="",
        help="Optional path to a .env file to audit for Operations fleet readiness.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

    if args.check_env:
        env_audit = audit_env_for_operations(args.check_env)
        print(json.dumps({"env_audit": {k: v for k, v in env_audit.items() if k != "parsed_keys"}}, indent=2))

    sheet_nums = _parse_sheet_selection(args.sheets)
    if args.sheet_id and len(sheet_nums) != 1:
        raise SystemExit("--sheet-id override requires a single sheet number in --sheets (e.g. --sheets 1)")

    dry_run = not args.apply
    gc = get_gspread_client(use_backup=True if args.use_backup_sa else None)

    results: List[Dict[str, Any]] = []
    for snum in sheet_nums:
        sid = args.sheet_id.strip() or MAIN_FLEET_SHEETS[snum]["sheet_id"]
        res = migrate_single_sheet(
            gc=gc,
            sheet_num=snum,
            sheet_id=sid,
            tab_name=args.tab,
            host_dir=args.host_dir or None,
            backup_dir=args.backup_dir,
            dry_run=dry_run,
            push_ss=not args.skip_ss,
            fetch_tracxn_meta=not args.skip_tracxn_meta,
        )
        results.append(res)

    print(json.dumps({"dry_run": dry_run, "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
