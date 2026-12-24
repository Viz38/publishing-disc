import os
import sys
import csv
import random
import inspect
import contextvars
try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
except ImportError:
    pass
csv.field_size_limit(sys.maxsize)
from typing import List, Dict, Tuple, Optional, Any, Iterable

_FORCE_EXPLICIT_TRACXN_TOKEN: contextvars.ContextVar[bool] = contextvars.ContextVar("_FORCE_EXPLICIT_TRACXN_TOKEN", default=False)
_EXPLICIT_API_MAX_RETRIES: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("_EXPLICIT_API_MAX_RETRIES", default=None)

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_BASE_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
if _BASE_DIR not in sys.path:
    sys.path.insert(0, _BASE_DIR)

try:
    from config import settings
except ImportError:
    try:
        from Sheet1.config import settings
    except ImportError:
        settings = None
from common import (
    TracxnKeyManager,
    NIMKeyManager,
    get_fleet_sheet_count,
    get_sharded_nim_keys,
    get_all_nim_keys,
    split_nim_keys_for_stages,
    split_nim_keys_for_3_stages,
    TechCrawlerClient,
    WaterfallScraper,
    LocalSheetCache,
    ExecutionTracker,
    is_5am_ist_cutoff,
    is_pre_cutoff_window,
    is_before_4am_ist,
    get_now_ist,
    get_ist_timestamp,
    safe_str,
    TracxnClient,
    trim_memory,
    SystemHealthMonitor,
    GSheetCircuitBreaker,
    is_doc_too_large_error,
    is_csv_only_mode,
    set_csv_only_mode,
    is_nim_dead_domain,
    is_valid_s3_url,
    extract_tc_error_details,
    clean_tc_markdown,
    TOTAL_SCHEMA_COLUMNS,
)
from common.schema_constants import (
    build_console_left_border_requests,
    is_sdld_insufficient,
    split_sd_ld,
)
from common.cdp_source_tracker import init_cdp_source_tracker, record_cdp_sources
from common.external_api_tracker import init_external_api_tracker
from common.gemini_call_tracker import init_gemini_call_tracker, record_gemini_call

import asyncio
import aiohttp
import gspread_asyncio
from oauth2client.service_account import ServiceAccountCredentials
from bs4 import BeautifulSoup
import logging
import hashlib
import threading
import re
import ssl
import time
from typing import List, Dict, Tuple, Optional
from openpyxl.utils import get_column_letter
import json
import pandas as pd
import numpy as np
from datetime import date, timedelta
import gspread
import concurrent.futures
import requests
from multiprocessing import Pool, TimeoutError
import os
import datetime
try:
    import zoneinfo
    IST = zoneinfo.ZoneInfo("Asia/Kolkata")
except Exception:
    import pytz
    IST = pytz.timezone("Asia/Kolkata")
import itertools

# from datetime import datetime  # Correct way
from datetime import date
from datetime import date, timedelta
from pprint import pprint


max_threads = os.cpu_count()

CURRENT_SHEET_NUM = 1
_SHEET_DIR = os.path.join(_ROOT_DIR, "Sheet1")
BASE_DIR = _SHEET_DIR
init_gemini_call_tracker(_SHEET_DIR)
init_cdp_source_tracker(_SHEET_DIR)
init_external_api_tracker(_SHEET_DIR)
LOGS_DIR = os.path.join(BASE_DIR, 'Logs')
PROGRESS_FILE = os.path.join(BASE_DIR, '.progress.json')
STOP_FILE = os.path.join(BASE_DIR, '.stop_requested')
ACTIVE_FILE = os.path.join(BASE_DIR, '.active_state.json')
EXEC_STATE_FILE = os.path.join(BASE_DIR, ".execution_state.json")
EXEC_TRACKER = ExecutionTracker(EXEC_STATE_FILE)
LOCAL_CACHE = LocalSheetCache(os.path.join(BASE_DIR, "discovery_cache.csv"))
GSHEET_CIRCUIT_BREAKER = GSheetCircuitBreaker(name="Sheet1")
PENDING_SYNC_FILE = os.path.join(BASE_DIR, "pending_gsheet_sync.csv")
SYSTEM_HEALTH = SystemHealthMonitor(
    cpu_threshold=float(os.getenv("SYSTEM_HEALTH_CPU_THRESHOLD_5321", os.getenv("SYSTEM_HEALTH_CPU_THRESHOLD", "95.0"))),
    mem_threshold=float(os.getenv("SYSTEM_HEALTH_MEM_THRESHOLD_5321", os.getenv("SYSTEM_HEALTH_MEM_THRESHOLD", "88.0"))),
    cache_ttl=1.0
)

def configure_engine(sheet_num: int = 1, sheet_dir: str = None, sheet_id: str = None) -> Dict[str, Any]:
    """
    Dynamically configures the pipeline engine for a specific sheet (Sheet 1..4).
    Switches local cache, circuit breaker, sharded NIM keys, logs, and progress files.
    """
    global CURRENT_SHEET_NUM, _SHEET_DIR, BASE_DIR, LOGS_DIR, PROGRESS_FILE, STOP_FILE, ACTIVE_FILE
    global EXEC_STATE_FILE, EXEC_TRACKER, LOCAL_CACHE, GSHEET_CIRCUIT_BREAKER, PENDING_SYNC_FILE
    global CF_SHEET_ID, MAX_WORKERS, NIM_HARDCODED_KEYS, NIM_KEY_MANAGER, TOKEN_ROTATOR

    CURRENT_SHEET_NUM = sheet_num
    _SHEET_DIR = sheet_dir or os.path.join(_ROOT_DIR, f"Sheet{sheet_num}")
    BASE_DIR = _SHEET_DIR
    LOGS_DIR = os.path.join(BASE_DIR, 'Logs')
    PROGRESS_FILE = os.path.join(BASE_DIR, '.progress.json')
    STOP_FILE = os.path.join(BASE_DIR, '.stop_requested')
    ACTIVE_FILE = os.path.join(BASE_DIR, '.active_state.json')
    EXEC_STATE_FILE = os.path.join(BASE_DIR, ".execution_state.json")
    EXEC_TRACKER = ExecutionTracker(EXEC_STATE_FILE)
    LOCAL_CACHE = LocalSheetCache(os.path.join(BASE_DIR, "discovery_cache.csv"))
    GSHEET_CIRCUIT_BREAKER = GSheetCircuitBreaker(name=f"Sheet{sheet_num}", sheet_dir=_SHEET_DIR)
    PENDING_SYNC_FILE = os.path.join(BASE_DIR, "pending_gsheet_sync.csv")
    os.makedirs(LOGS_DIR, exist_ok=True)

    if sheet_id:
        CF_SHEET_ID = sheet_id
    elif hasattr(settings, f"CF_SHEET_ID_SHEET{sheet_num}"):
        CF_SHEET_ID = getattr(settings, f"CF_SHEET_ID_SHEET{sheet_num}")

    host_id = os.getenv("FLEET_HOST_ID", "").strip()
    host_env = f"MAX_WORKERS_{host_id}" if host_id else ("MAX_WORKERS_5080" if sheet_num <= 2 else "MAX_WORKERS_5321")
    MAX_WORKERS = int(os.getenv(f"MAX_WORKERS_SHEET{sheet_num}", os.getenv(host_env, getattr(settings, "MAX_WORKERS", 10))))

    nim_source = settings.NIM_API_KEYS if (settings and getattr(settings, "NIM_API_KEYS", None)) else None
    NIM_HARDCODED_KEYS = get_sharded_nim_keys(sheet_num, total_sheets=get_fleet_sheet_count(), keys=nim_source)
    NIM_KEY_MANAGER = NIMKeyManager(list(NIM_HARDCODED_KEYS))
    TOKEN_ROTATOR = NIM_KEY_MANAGER
    init_gemini_call_tracker(_SHEET_DIR)
    init_cdp_source_tracker(_SHEET_DIR)

    return {
        "sheet_num": sheet_num,
        "sheet_dir": _SHEET_DIR,
        "logs_dir": LOGS_DIR,
        "circuit_breaker_name": GSHEET_CIRCUIT_BREAKER.name,
        "nim_keys": list(NIM_HARDCODED_KEYS),
        "sheet_id": CF_SHEET_ID,
        "max_workers": MAX_WORKERS,
    }

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Linux-specific: proactively raise file descriptor limit for high-concurrency async I/O
def _optimize_file_descriptor_limit(target_limit: int = 65536) -> int:
    """Programmatically optimize the OS file descriptor limit (RLIMIT_NOFILE).
    Critical on Linux to prevent EMFILE errors under high concurrency."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        hard_limit = hard if hard > 0 else target_limit
        for limit in [min(target_limit, hard_limit), 32768, 10240, 4096, 2048]:
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
                logging.info(f"File descriptor limit set to {limit} (was {soft})")
                return limit
            except Exception:
                continue
        return soft
    except Exception:
        return 256

_optimize_file_descriptor_limit()
try:
    if hasattr(os, "nice"):
        os.nice(10)
except Exception:
    pass

discovery_log_path = os.path.join(LOGS_DIR, 'discovery.log')
root_logger = logging.getLogger()
try:
    file_handler = logging.FileHandler(discovery_log_path, mode='a')
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
    root_logger.addHandler(file_handler)
except Exception:
    pass

from common.dashboard_metrics import is_row_eligible_for_next_dept

def update_progress_file(current: int, total: int, success: int, fail: int, phase: str = "", stage_details: str = "", pending_tc: int = 0, mode: str = "", scraped_count: int = None, nim_count: int = None, gemini_count: int = None, tracxn_count: int = None, tc_success: int = None, active_workers: int = None, nim_workers: int = None, downstream_workers: int = None, fully_completed: int = None, pf_completed: int = None, eligible_completed: int = None):
    prev_prog = {}
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, 'r') as f:
                prev_prog = json.load(f)
        except Exception:
            pass

    if prev_prog.get('total') != total:
        prev_prog = {}

    live_tc_success = tc_success if tc_success is not None else max(prev_prog.get('tc_success', 0), success if success is not None else 0)
    live_scraped_count = scraped_count if scraped_count is not None else max(prev_prog.get('scraped_count', 0), live_tc_success)
    live_nim_count = nim_count if nim_count is not None else prev_prog.get('nim_count', 0)
    live_gemini_count = gemini_count if gemini_count is not None else prev_prog.get('gemini_count', 0)

    # If phase is a scanning/polling check, 'current' is the cursor of scanned rows, NOT completed movements!
    is_scan_phase = any(k in (phase or "") for k in ("Review", "Ingestion", "Checking", "Waiting", "Polling"))
    if is_scan_phase:
        live_tracxn_count = tracxn_count if tracxn_count is not None else prev_prog.get('tracxn_count', 0)
    else:
        live_tracxn_count = tracxn_count if tracxn_count is not None else max(prev_prog.get('tracxn_count', 0), current if current is not None else 0)

    # Cascading waterfall enforcement: Tracxn <= Gemini <= NIM
    if live_nim_count > 0:
        live_gemini_count = min(live_gemini_count, live_nim_count)
        live_tracxn_count = min(live_tracxn_count, live_gemini_count)

    live_fully_completed = fully_completed if fully_completed is not None else (tracxn_count if tracxn_count is not None else prev_prog.get('fully_completed', live_tracxn_count))
    live_pf_completed = pf_completed if pf_completed is not None else prev_prog.get('pf_completed', 0)
    live_eligible_completed = eligible_completed if eligible_completed is not None else prev_prog.get('eligible_completed', 0)

    live_active_workers = active_workers if active_workers is not None else prev_prog.get('active_workers', 48)
    live_nim_workers = nim_workers if nim_workers is not None else prev_prog.get('nim_workers', 16)
    live_downstream_workers = downstream_workers if downstream_workers is not None else prev_prog.get('downstream_workers', 32)

    prog_data = {
        'current': live_fully_completed,
        'total': total,
        'success': live_tc_success,
        'fail': fail,
        'phase': phase,
        'stage_details': stage_details,
        'pending_tc': pending_tc,
        'mode': mode,
        'scraped_count': live_scraped_count,
        'tc_success': live_tc_success,
        'nim_count': live_nim_count,
        'gemini_count': live_gemini_count,
        'tracxn_count': live_tracxn_count,
        'fully_completed': live_fully_completed,
        'pf_completed': live_pf_completed,
        'eligible_completed': live_eligible_completed,
        'active_tc_keys': TRACXN_KEY_MANAGER.get_active_tokens_count() if 'TRACXN_KEY_MANAGER' in globals() else prev_prog.get('active_tc_keys', 11),
        'total_tc_keys': len(getattr(TRACXN_KEY_MANAGER, 'tokens', [])) if 'TRACXN_KEY_MANAGER' in globals() else prev_prog.get('total_tc_keys', 13),
        'active_nim_keys': NIM_KEY_MANAGER.get_active_keys_count() if ('NIM_KEY_MANAGER' in globals() and hasattr(NIM_KEY_MANAGER, 'get_active_keys_count')) else (len(getattr(NIM_KEY_MANAGER, 'keys', [])) if 'NIM_KEY_MANAGER' in globals() else prev_prog.get('active_nim_keys', 8)),
        'total_nim_keys': len(getattr(NIM_KEY_MANAGER, 'keys', [])) if 'NIM_KEY_MANAGER' in globals() else prev_prog.get('total_nim_keys', 8),
        'active_workers': live_active_workers,
        'nim_workers': live_nim_workers,
        'downstream_workers': live_downstream_workers
    }
    tmp_path = f"{PROGRESS_FILE}.tmp.{os.getpid()}"
    try:
        with open(tmp_path, 'w') as pf:
            json.dump(prog_data, pf)
        os.replace(tmp_path, PROGRESS_FILE)
    except Exception:
        try:
            with open(PROGRESS_FILE, 'w') as pf:
                json.dump(prog_data, pf)
        except Exception:
            pass

    try:
        EXEC_TRACKER.update_heartbeat()
    except Exception:
        pass

import signal

def _handle_user_signal(signum, frame):
    logging.info(f"Signal {signum} received by main process. Recording user stop...")
    try:
        EXEC_TRACKER.record_user_stop()
    except Exception:
        pass
    sys.exit(130 if signum == signal.SIGINT else 143)

try:
    signal.signal(signal.SIGINT, _handle_user_signal)
    signal.signal(signal.SIGTERM, _handle_user_signal)
except Exception:
    pass

def is_row_tracxn_movement_completed(row: list) -> bool:
    """
    Returns True ONLY if all required Tracxn movements for the domain are executed (38-col Console schema):
    - Domain is Col B (idx 1), IF is Col O (idx 14), Feed is Col R (idx 17),
      CF->IF is Col X (idx 23), IF->PF is Col Y (idx 24), Published Status is Col AJ (idx 35).
    """
    if not row or len(row) <= 1 or not str(row[1]).strip():
        return False

    valid_statuses = {
        "DONE", "YES", "TRUE", "MOVED", "MOVED_OUT",
        "SNOOZED", "MARKED_IRRELEVANT", "MARKED_FOR_LATER", "ESCALATED", "SKIPPED_UNASSIGNABLE"
    }

    pub_status = str(row[35]).strip().upper() if len(row) > 35 else ""
    if pub_status in ("PUBLISHED", "READY TO PUB", "REJECTED", "PARENT DOMAIN EXISTS", "ALREADY PUBLISHED (SINGLE DOT)", "INVALID DOMAIN"):
        return True

    cf_done = len(row) > 23 and str(row[23]).strip().upper() in valid_statuses
    pf_done = len(row) > 24 and str(row[24]).strip().upper() in valid_statuses

    feed_val = str(row[17]).strip() if len(row) > 17 else ""
    if_val = str(row[14]).strip().upper() if len(row) > 14 else ""

    if feed_val:
        return cf_done and pf_done

    if any(term in if_val for term in ("22", "23", "IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED")):
        return cf_done

    if cf_done and pf_done:
        return True

    return False


def is_row_fully_completed(row: list) -> bool:
    """
    Returns True if full end-to-end processing is completed on the 38-col Console schema (Cols A-AL):
    - Col AJ is Published, OR
    - Terminal Manual Work flag in Col AL (idx 37) is already marked ("Yes" / "Assigned"), OR
    - Tracxn movements succeeded AND no pending Curation Type remains in Col AK (idx 36).
    """
    if not row or len(row) <= 1 or not str(row[1]).strip():
        return False

    pub_status = str(row[35]).strip().upper() if len(row) > 35 else ""
    if pub_status in ("PUBLISHED", "READY TO PUB", "REJECTED", "PARENT DOMAIN EXISTS", "ALREADY PUBLISHED (SINGLE DOT)", "INVALID DOMAIN"):
        return True

    manual_work = str(row[37]).strip().upper() if len(row) > 37 else ""
    if manual_work in ("YES", "ASSIGNED", "DONE"):
        return True

    curation_type = str(row[36]).strip() if len(row) > 36 else ""
    if curation_type:
        return False

    return is_row_tracxn_movement_completed(row)


def is_row_hashtags_missing(row: list) -> bool:
    """
    Returns True if required Tracxn hashtags for completed movements are missing (38-col Console schema).
    Col Z (idx 25) holds the combined hashtag summary.
    """
    if not row or len(row) <= 1 or not str(row[1]).strip():
        return False

    cf_st = str(row[23]).strip().upper() if len(row) > 23 else ""
    pf_st = str(row[24]).strip().upper() if len(row) > 24 else ""
    tags_combined = str(row[25]).strip() if len(row) > 25 else ""
    if cf_st == "DONE" and pf_st == "DONE" and not tags_combined:
        return True
    return False


def resolve_preserved_manual_work(
    orig_al: Any,
    *,
    manual_needed: bool,
    cdp_manual_needed: bool,
    orig_am: Any = "",
    orig_an: Any = "",
) -> str:
    """Return 'Assigned' if all still-needed lanes are already assigned (or Col AL was Assigned), else 'Yes'."""
    al_str = str(orig_al or "").strip()
    am_str = str(orig_am or "").strip()
    an_str = str(orig_an or "").strip()
    if al_str.lower() == "assigned":
        return "Assigned"
    cur_ok = (not manual_needed) or bool(am_str)
    cdp_ok = (not cdp_manual_needed) or bool(an_str)
    if cur_ok and cdp_ok:
        return "Assigned"
    return "Yes"


def preserve_assigned_manual_work_in_batch(
    chunk_rows: List[List[Any]],
    live_al_vals: Iterable[Any],
    *,
    start_col: int,
) -> List[List[Any]]:
    """Prevent an in-flight E..AL write batch from overwriting live Col AL == 'Assigned' back to 'Yes'."""
    out = [list(r) for r in chunk_rows]
    if int(start_col) != 5:
        return out
    live_list = list(live_al_vals or [])
    for idx, row in enumerate(out):
        if len(row) >= 34 and str(row[33] or "").strip().lower() == "yes":
            live_val = str(live_list[idx] if idx < len(live_list) else "").strip()
            if live_val.lower() == "assigned":
                row[33] = "Assigned"
    return out


def is_eligible_for_tc_30min_recheck(row: list, active_waterfall_in_flight: Optional[set] = None) -> bool:
    """Tech Crawler permanently disabled; Waterfall Scraper handles all scraping."""
    return False


_MAX_CURATION_ATTEMPTS = 5
_CURATION_ATTEMPT_TEMPS = (0.0, 0.25, 0.40, 0.55, 0.70)
_CENTRALISED_PROMPTS_CACHE: Dict[str, Any] = {}
_CENTRALISED_PROMPTS_TTL_SEC = 300.0


def _resolve_feed_mapping_tuple(output_data_if_name: str, output_data_feed: str) -> Tuple[str, str, str, str, str]:
    """Resolve raw Feed model output to (norm_feed_num, feed_name, feed_id, pub_funnel_name, pub_funnel_id)."""
    global config_feed_num_funnel_map, config_feed_name_funnel_map
    if not output_data_feed:
        return "", "", "", "", ""
    feed_clean = safe_str(output_data_feed).strip()

    if not config_feed_num_funnel_map or not config_feed_name_funnel_map:
        _rc_fm = _RUN_CACHE.get("feed_mappings", {}) if isinstance(_RUN_CACHE, dict) else {}
        if not _rc_fm:
            try:
                for _cf in (
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "run_cache.json"),
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_cache.json"),
                ):
                    if os.path.exists(_cf):
                        with open(_cf, "r") as _f:
                            _rc = json.load(_f)
                            _rc_fm = _rc.get("feed_mappings", {})
                            if _rc_fm:
                                break
            except Exception as _e_rc:
                logging.debug(f"Fallback run_cache load in _resolve_feed_mapping_tuple: {_e_rc}")
        if _rc_fm:
            if not config_feed_num_funnel_map and _rc_fm.get("FeedNumFunnelMap"):
                config_feed_num_funnel_map = _rc_fm["FeedNumFunnelMap"]
            if not config_feed_name_funnel_map and _rc_fm.get("FeedNameFunnelMap"):
                config_feed_name_funnel_map = _rc_fm["FeedNameFunnelMap"]

    matched_feed_row = (
        config_feed_num_funnel_map.get(f"{str(output_data_if_name or '').strip().lower()}::{feed_clean}")
        or _lookup_feed_mapping_row(
            output_data_if_name,
            feed_clean,
            config_feed_num_funnel_map,
            config_feed_name_funnel_map,
        )
    )
    if not matched_feed_row:
        return feed_clean, "", "", "", ""
    if len(matched_feed_row) > 1 and str(matched_feed_row[1] or "").strip():
        feed_clean = str(matched_feed_row[1]).strip()
    return (
        feed_clean,
        matched_feed_row[2] if len(matched_feed_row) > 2 else "",
        matched_feed_row[3] if len(matched_feed_row) > 3 else "",
        matched_feed_row[5] if len(matched_feed_row) > 5 else "",
        matched_feed_row[6] if len(matched_feed_row) > 6 and matched_feed_row[6] is not None else "",
    )


async def _run_feed_verification_check(
    client: Any,
    session: Any,
    domain: str,
    final_feed_name: str,
    summary_text: str,
) -> str:
    """Verify candidate Feed Name against SR/SS Feed Check Prompts."""
    if not final_feed_name or not summary_text or session is None:
        return ""
    if not getattr(settings, "GEMINI_TOKEN", ""):
        return ""
    try:
        cp_fc = _get_centralised_prompts_cached(client)
        fc_spec = cp_fc.get("feed_check_prompts_by_feed", {})
        fc_gen = cp_fc.get("feed_check_general_prompt", "")
        f_key = final_feed_name.strip().lower()
        if f_key in fc_spec:
            fc_prompt = fc_spec[f_key]
            fc_model = os.getenv("FEED_CHECK_SPECIFIC_MODEL", "gemini-3-flash-preview")
        else:
            fc_prompt = fc_gen
            fc_model = os.getenv("FEED_CHECK_GENERAL_MODEL", "gemini-3.1-flash-lite")
        if not fc_prompt:
            return ""
        feed_def = ""
        try:
            fmap = (_RUN_CACHE.get("feed_mappings") or {}).get("FeedNameFunnelMap") or {}
            frow = fmap.get(final_feed_name.strip()) or fmap.get(f_key)
            if isinstance(frow, (list, tuple)) and len(frow) > 7 and frow[7] is not None:
                feed_def = str(frow[7]).strip()
        except Exception:
            feed_def = ""
        fc_prompt = (
            fc_prompt
            .replace("XXX", domain or "")
            .replace("ZZZ", feed_def)
            .replace("YYY", summary_text or "")
        )
        fc_url = f"https://generativelanguage.googleapis.com/v1beta/models/{fc_model}:generateContent?key={settings.GEMINI_TOKEN}"
        fc_payload = {
            "system_instruction": {"parts": [{"text": fc_prompt}]},
            "contents": [{"parts": [{"text": f"Feed Name: {final_feed_name}\n\nCompany Summary:\n{summary_text}"}]}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 512},
        }
        record_gemini_call("feed_check")
        async with session.post(fc_url, json=fc_payload, timeout=30, ssl=False) as fc_resp:
            if fc_resp.status == 200:
                fc_json = await fc_resp.json()
                return (
                    fc_json.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                    .strip()
                )
    except Exception as fc_err:
        logging.warning(f"Feed Verification (Col U) failed for {domain}: {fc_err}")
    return ""


async def _predict_feed_for_curation_attempt(
    *,
    domain: str,
    summary_text: str,
    output_data_if: str,
    output_data_if_name: str,
    output_data_if_id: str,
    output_data_if_validation: str,
    config_funnel_name_prompt: dict,
    config_funnel_id_prompt: dict,
    config_funnel_name_Feed_Cached_prompt: dict,
    config_funnel_name_Feed_Cached_API_Token: dict,
    config_funnel_name_Feed_Cached_Gen_Date: dict,
    config_funnel_name_Feed_Cached_Final_Status: dict,
    token_rotator: Any,
    token_rotator_if: Any,
    token_rotator_feed: Any,
    session: Any,
    temperature: float,
) -> Tuple[str, str, str, str, Dict[str, Any]]:
    """Run Feed prediction for a given IF and summary, returning (base_prompt, input_summary, input_prompt, raw_output, token_meta)."""
    tok_meta: Dict[str, Any] = {
        "input_Token": "", "thinking_Token": "", "cached_Token": "",
        "output_Token": "", "total_Token": "", "model": "",
    }
    if not (
        output_data_if_validation
        and "Yes" in output_data_if_validation
        and output_data_if_id
        and not classify_terminal_if_action(output_data_if)
    ):
        return "", "", "", "", tok_meta

    _if_row = None
    for _cand_name in _if_name_variants(output_data_if_name):
        _if_row = config_funnel_name_prompt.get(_cand_name)
        if _if_row:
            break
    if not _if_row and output_data_if_id:
        _if_row = config_funnel_id_prompt.get(output_data_if_id)

    base_prompt_for_feed = ""
    base_prompt_for_feed_cache_id = ""
    status_for_feed_cache_id = ""
    token_for_feed_cache_id = ""
    date_prompt_for_feed_cache_id = ""
    if _if_row and len(_if_row) > 5:
        base_prompt_for_feed = _if_row[5]
        base_prompt_for_feed_cache_id = config_funnel_name_Feed_Cached_prompt.get(output_data_if_name, "")
        status_for_feed_cache_id = config_funnel_name_Feed_Cached_Final_Status.get(output_data_if_name, "")
        token_for_feed_cache_id = config_funnel_name_Feed_Cached_API_Token.get(output_data_if_name, "")
        date_prompt_for_feed_cache_id = config_funnel_name_Feed_Cached_Gen_Date.get(output_data_if_name, "")

    if not base_prompt_for_feed:
        logging.warning(f"⚠️ No Feed prompt found for IF '{output_data_if_name}' ({output_data_if_id}); skipping Feed prediction for {domain}.")
        return "", "", "", "", tok_meta

    input_sumry_for_feed = summary_text
    summary_candidate_tokens = [replacable_char, "YYYY", "[Domain_Extraction]", "[Extract_Summary]"]
    domain_candidate_tokens = [replacable_char_Domain, "XXXX", "[Extract_Domain]", "[Domain]"]
    input_data_for_feed = Utility_Replace_Response(input_sumry_for_feed, base_prompt_for_feed, summary_candidate_tokens)
    input_data_for_feed = Utility_Replace_Response(domain, input_data_for_feed, domain_candidate_tokens)
    if not str(input_sumry_for_feed or "").strip().startswith("Domain URL :"):
        input_sumry_for_feed = "Domain URL : " + domain + "\n\n" + "Company Description: \n" + str(input_sumry_for_feed or "")

    output_data_feed = ""
    try:
        if Nvidia_Feed_Model:
            rotator_feed = token_rotator_feed or token_rotator_if or token_rotator
            nim_feed_raw = await Nvidia_API_ASYNC(
                input_data_for_feed,
                token_rotator=rotator_feed,
                max_attempts=5,
                session=session,
                is_classification=True,
                max_tokens=int(os.getenv("NVIDIA_FEED_GENERATION_MAX_TOKENS", "8192") or 8192),
                model=Nvidia_Feed_Model,
                enable_thinking=(os.getenv("NVIDIA_FEED_GENERATION_THINKING", "true").strip().lower() == "true"),
                temperature=temperature,
                system_instruction=(
                    "You are an expert market research analyst. "
                    "Classify the company into the predefined feed serial number from the prompt. "
                    "Do not repeat or echo the prompt text. "
                    "Provide concise, direct reasoning comparing candidate feeds against the company description, then conclude and output strictly the Serial Number of the feed (e.g. \"1\")."
                ),
            )
            if isinstance(nim_feed_raw, dict):
                output_data_feed = nim_feed_raw.get("output", "")
            else:
                output_data_feed = str(nim_feed_raw or "").strip()
            if output_data_feed:
                logging.info(f"NIM {Nvidia_Feed_Model} Feed prediction raw output for {domain}: '{output_data_feed}'")
                tok_meta["model"] = Nvidia_Feed_Model

        if not output_data_feed:
            if Nvidia_Feed_Model:
                logging.warning(f"⚠️ NIM Feed Prediction ({Nvidia_Feed_Model}) returned empty for {domain}. Seamlessly falling back to Gemini API...")
            current_valid_dates = get_valid_dates()
            use_feed_cache = (
                GEMINI_TOKEN == token_for_feed_cache_id
                and clean_date(date_prompt_for_feed_cache_id) in current_valid_dates
                and status_for_feed_cache_id in ("Sucess", "Success")
                and base_prompt_for_feed_cache_id
            )
            if use_feed_cache:
                try:
                    gem_res = await Gemini_API_WITH_CACHE(input_sumry_for_feed, GEMINI_TOKEN, base_prompt_for_feed_cache_id, session=session, call_type="feed_pred")
                except Exception as e_fcache:
                    logging.warning(f"⚠️ Feed Prediction Cache failed ({e_fcache}). Seamlessly falling back to direct Gemini_API_ASYNC for {domain}...")
                    gem_res = await Gemini_API_ASYNC(input_data_for_feed, GEMINI_TOKEN, session=session, call_type="feed_pred")
            else:
                gem_res = await Gemini_API_ASYNC(input_data_for_feed, GEMINI_TOKEN, session=session, call_type="feed_pred")

            if isinstance(gem_res, dict) and not gem_res.get("output"):
                logging.warning(f"⚠️ Feed Prediction output empty. Retrying direct Gemini_API_ASYNC for {domain}...")
                gem_res = await Gemini_API_ASYNC(input_data_for_feed, GEMINI_TOKEN, session=session, call_type="feed_pred")

            if isinstance(gem_res, dict):
                tok_meta["input_Token"] = gem_res.get("input_Token", "")
                tok_meta["thinking_Token"] = gem_res.get("thinking_Token", "")
                tok_meta["cached_Token"] = gem_res.get("cached_Token", "")
                tok_meta["output_Token"] = gem_res.get("output_Token", "")
                tok_meta["total_Token"] = gem_res.get("total_Token", "")
                tok_meta["model"] = gem_res.get("model", "")
                output_data_feed = gem_res.get("output", "")
            else:
                output_data_feed = str(gem_res or "").strip()
    except Exception as e:
        logging.error(f"Prediction API (Feed) failed: {e}")
        output_data_feed = ""

    return base_prompt_for_feed, input_sumry_for_feed, input_data_for_feed, output_data_feed, tok_meta


def _extract_feed_attempt_count(feed_verification_val: Any) -> int:
    """Parse attempted count from Col U (Feed Verification). Legacy 'No*' counts as 1."""
    s = safe_str(feed_verification_val).strip()
    if not s:
        return 0
    m = re.search(r"\[Attempts?:\s*(\d+)\s*/\s*\d+\]", s, re.IGNORECASE)
    if m:
        return int(m.group(1))
    if s.lower().startswith("no"):
        return 1
    return 0


def _is_unexhausted_feed_rejection(row: list, cache_rec: Optional[Dict[str, Any]] = None) -> bool:
    """Return True if an un-Published row has Col U starting with 'No' and < 5 total attempts."""
    if not row or len(row) <= 1 or not safe_str(row[1]).strip():
        return False
    pub_status = safe_str(row[35] if len(row) > 35 else "").strip().upper()
    if pub_status in ("PUBLISHED", "READY TO PUB", "REJECTED"):
        return False
    col_u = safe_str(row[20] if len(row) > 20 else "").strip()
    if not col_u.lower().startswith("no"):
        return False
    if _extract_feed_attempt_count(col_u) >= _MAX_CURATION_ATTEMPTS:
        return False
    if isinstance(cache_rec, dict):
        try:
            if int(safe_str(cache_rec.get("feed_verification_attempts") or "0") or 0) >= _MAX_CURATION_ATTEMPTS:
                return False
        except ValueError:
            pass
    return True


def _format_exhausted_feed_verification(
    raw_result: Any,
    attempts: int = _MAX_CURATION_ATTEMPTS,
    max_attempts: int = _MAX_CURATION_ATTEMPTS,
) -> str:
    """Append canonical [Attempts: N/M] tag to a rejected Col U value without breaking startswith('no')."""
    base = safe_str(raw_result).strip() or "No"
    base = re.sub(r"\s*\[Attempts?:\s*\d+\s*/\s*\d+\]\s*$", "", base, flags=re.IGNORECASE).strip()
    if not base.lower().startswith("no"):
        base = f"No\n{base}"
    return f"{base}\n[Attempts: {attempts}/{max_attempts}]"


def _build_curation_retry_feedback(rejected_history: List[Dict[str, str]]) -> str:
    """Build retry feedback listing previously rejected Industry/Feed pairs and reasons."""
    if not rejected_history:
        return ""
    lines = [
        "CRITICAL RETRY GUIDANCE (Previous Curation Attempt(s) Failed Feed Verification):",
        "The following Industry Funnel / Feed prediction(s) were REJECTED by Feed Verification (SR/SS Prompts).",
        "Do NOT repeat any of the rejected Industry + Feed combinations below. Re-read the company summary and rejection reason(s), identify the actual primary buyer and product category, and select the best alternative:",
    ]
    for h in rejected_history:
        if_desc = safe_str(h.get("if_name") or h.get("if_num") or "Unknown").strip()
        feed_desc = safe_str(h.get("feed_name") or h.get("feed_num") or "Unknown").strip()
        reason = safe_str(h.get("reason") or "Rejected").strip().replace("\n", " | ")[:240]
        lines.append(
            f"- Attempt {h.get('attempt', '?')}: Industry='{if_desc}', Feed='{feed_desc}' -> Rejected: {reason}"
        )
    return "\n".join(lines)


def _get_centralised_prompts_cached(gc, ttl_seconds: float = _CENTRALISED_PROMPTS_TTL_SEC) -> dict:
    """Return cached centralised prompts within TTL to avoid Sheets read-quota spikes during retries."""
    now_mono = time.monotonic()
    cache_key = (id(load_centralised_prompts), id(gc))
    cached = _CENTRALISED_PROMPTS_CACHE.get("data")
    ts = float(_CENTRALISED_PROMPTS_CACHE.get("ts") or 0.0)
    if (
        isinstance(cached, dict)
        and _CENTRALISED_PROMPTS_CACHE.get("key") == cache_key
        and (now_mono - ts) < ttl_seconds
    ):
        return cached
    data = load_centralised_prompts(gc)
    _CENTRALISED_PROMPTS_CACHE["key"] = cache_key
    _CENTRALISED_PROMPTS_CACHE["data"] = data if isinstance(data, dict) else {}
    _CENTRALISED_PROMPTS_CACHE["ts"] = now_mono
    return _CENTRALISED_PROMPTS_CACHE["data"]


# **************************************************************************************************************************
# *************************************** Configuration *************************************************
# **************************************************************************************************************************

# Global variables
geminiCalls = 0
MAIN_PROMPTS = []  # Fixed the issue by initializing as an empty list

MAX_PROMPT_SIZE = 40000
SLICE_SIZE = 40000

# Request headers
mainheaders = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
}


# Google Sheets Configuration
CF_SHEET_ID = settings.CF_SHEET_ID
if "--sheet_id" in sys.argv:
    try:
        _idx = sys.argv.index("--sheet_id")
        if _idx + 1 < len(sys.argv):
            CF_SHEET_ID = sys.argv[_idx + 1]
    except Exception:
        pass
CF_EXTRACTING_SHEET_NAME = getattr(settings, "CF_EXTRACTING_SHEET_NAME", "Console") or "Console"
IF_SHEET_ID = settings.IF_SHEET_ID
IF_EXTRACTING_SHEET_NAME = "IF_Engine_Database"

CREDENTIALS_FILE = settings.CREDENTIALS_FILE
_init_host_id = os.getenv("FLEET_HOST_ID", "").strip()
_init_host_env = f"MAX_WORKERS_{_init_host_id}" if _init_host_id else "MAX_WORKERS_5080"
MAX_WORKERS = int(os.getenv("MAX_WORKERS_SHEET1", os.getenv(_init_host_env, getattr(settings, "MAX_WORKERS", 10))))
BATCH_SIZE = settings.BATCH_SIZE  # Default 100 rows per batch
_WORKSHEET_CACHE = {}
Config_Sheet_ID = settings.Config_Sheet_ID

To_Review_TAG_NAME = "bu_llm_domainformanualreview" #"domainformanualreview"
Wrong_Validated_IF_Tag_Name = "bu_llm_domainwrong_if_validation" #"domainwrong_if_validation"
Wrong_Validated_Feed_Tag_Name = "bu_llm_domainwrong_feed_validation" #"domainwrong_feed_validation"
Discovery_Processing_TAG_NAME = "bu_llm_discovery_processing"
COMMENT = "This is a Write API Movement by Gemini"
Wrong_Validation_COMMENT = "This is a Write API Movement by Gemini(Marked for Manager review)"

GEMINI_TOKEN = settings.GEMINI_TOKEN
Tracxn_API_Token = settings.Tracxn_API_Token

TRACXN_KEY_MANAGER = TracxnKeyManager()
TRACXN_CLIENT = TracxnClient(token_rotator=TRACXN_KEY_MANAGER)

Nvidia_Base_Model = (
    os.getenv("NVIDIA_SD_LD_MODEL")
    or os.getenv("NVIDIA_BASE_MODEL")
    or getattr(settings, "Nvidia_Base_Model", "")
    or "nvidia/nemotron-3.5-super-vl-120b-a12b"
).strip()
Nvidia_IF_Model = (
    os.getenv("NVIDIA_IF_MODEL")
    or getattr(settings, "Nvidia_IF_Model", "")
    or "nvidia/nemotron-3.5-super-vl-120b-a12b"
).strip()
Nvidia_Feed_Model = (
    os.getenv("NVIDIA_FEED_GENERATION_MODEL")
    or os.getenv("NVIDIA_FEED_MODEL")
    or os.getenv("NVIDIA_Feed_MODEL")
    or getattr(settings, "Nvidia_Feed_Model", "")
    or ""
).strip()
Nvidia_Endpoint = "https://integrate.api.nvidia.com/v1/chat/completions"

# Dedicated sharded NIM API keys for Sheet 1 (uses FLEET_SHEETS; 100% of keys when FLEET_SHEETS=1)
NIM_HARDCODED_KEYS = get_sharded_nim_keys(1, total_sheets=get_fleet_sheet_count(), keys=settings.NIM_API_KEYS)
NIM_KEY_MANAGER = NIMKeyManager(list(NIM_HARDCODED_KEYS))
TOKEN_ROTATOR = NIM_KEY_MANAGER

# Error strings to check
CHECK_STRINGS = ["403 Forbidden", "Not Acceptable", "Coming Soon", "Javascript Enable", "Enable JavaScript", "Error 403", "Page Not Found"]
CHECK_EXACT = "Website is not working."

# Concurrency semaphore for local Waterfall Scraper instances (capped to max 10 to protect host CPU/RAM)
_WATERFALL_SEMAPHORE: Optional[asyncio.Semaphore] = None
_WATERFALL_SEMAPHORE_LOCK = threading.Lock()

def get_waterfall_semaphore() -> asyncio.Semaphore:
    global _WATERFALL_SEMAPHORE
    if _WATERFALL_SEMAPHORE is None:
        with _WATERFALL_SEMAPHORE_LOCK:
            if _WATERFALL_SEMAPHORE is None:
                limit = int(os.getenv("MAX_WATERFALL_SCRAPERS", "10"))
                _WATERFALL_SEMAPHORE = asyncio.Semaphore(limit)
    return _WATERFALL_SEMAPHORE


class GeminiCacheError(RuntimeError):
    """Raised when a cached Gemini request fails (expired cache, 403, 404, or unresolvable error)."""
    pass

def calculate_dynamic_downstream_workers(num_nim_workers: int, queue_size: int = 0, max_allowed: int = 50) -> int:
    """
    Dynamically sizes Gemini downstream consumer workers to match or exceed NIM production.
    - Each NIM summary takes ~2s while Gemini downstream takes ~4s (IF + Feed calls).
    - Concurrency must be at least 2x NIM workers to match throughput.
    - If a backlog is detected (queue_size > 20), burst to max_allowed to drain rapidly.
    """
    if queue_size > 20:
        return max_allowed
    target = max(num_nim_workers * 2, 30)
    return min(max_allowed, target)

def get_valid_dates():
    """Dynamically returns valid dates [today, yesterday, tomorrow] to handle midnight transitions."""
    now = datetime.datetime.now()
    return [
        now.strftime("%Y-%m-%d"), 
        (now - datetime.timedelta(days=1)).strftime("%Y-%m-%d"),
        (now + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    ]

# valid_dates list kept for backward compatibility; dynamically refreshed via get_valid_dates()
valid_dates = get_valid_dates()

def safe_str(val):
    """Utility helper to safely handle None values when doing string operations."""
    return str(val) if val is not None else ""

# ********************************** Google Sheet Configuration *******************************************************************

def get_service_account_credentials(scope):
    """Retrieve Google Service Account credentials from .env JSON or fallback file."""
    raw_json = getattr(settings, "GOOGLE_SERVICE_ACCOUNT_JSON", "") or os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if raw_json:
        raw_json = raw_json.strip()
        if (raw_json.startswith("'") and raw_json.endswith("'")) or (raw_json.startswith('"') and raw_json.endswith('"')):
            raw_json = raw_json[1:-1].strip()
        try:
            key_dict = json.loads(raw_json)
            if isinstance(key_dict.get("private_key"), str):
                key_dict["private_key"] = key_dict["private_key"].replace("\\n", "\n")
            return ServiceAccountCredentials.from_json_keyfile_dict(key_dict, scope)
        except Exception as e:
            logging.error(f"Failed to load credentials from GOOGLE_SERVICE_ACCOUNT_JSON: {e}")

    # Fallback to local or root creds.json
    base_folder = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        getattr(settings, "CREDENTIALS_FILE", ""),
        os.getenv("CREDENTIALS_FILE", ""),
        os.path.join(base_folder, "creds.json"),
        os.path.join(os.path.dirname(base_folder), "creds.json")
    ]
    for c_file in candidates:
        if c_file and os.path.exists(c_file):
            try:
                with open(c_file, "r") as f:
                    content = f.read().strip()
                if (content.startswith("'") and content.endswith("'")) or (content.startswith('"') and content.endswith('"')):
                    content = content[1:-1].strip()
                key_dict = json.loads(content)
                return ServiceAccountCredentials.from_json_keyfile_dict(key_dict, scope)
            except Exception as ex:
                logging.warning(f"Could not load keyfile dict from {c_file}: {ex}")
                try:
                    return ServiceAccountCredentials.from_json_keyfile_name(c_file, scope)
                except Exception:
                    pass

    raise ValueError("No valid Google service account credentials found in .env or CREDENTIALS_FILE")

def get_gspread_client_General():
    scope = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds = get_service_account_credentials(scope)
    client = gspread.authorize(creds)
    return client


# Async Google Sheets Client
async def get_gspread_client():
    scope = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
    creds = get_service_account_credentials(scope)
    return gspread_asyncio.AsyncioGspreadClientManager(lambda: creds)

def get_backup_service_account_credentials(scope):
    """Retrieve backup Google Service Account credentials from .env JSON or fallback."""
    raw_json = getattr(settings, "GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON", "") or os.getenv("GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON", "")
    if raw_json:
        raw_json = raw_json.strip()
        if (raw_json.startswith("'") and raw_json.endswith("'")) or (raw_json.startswith('"') and raw_json.endswith('"')):
            raw_json = raw_json[1:-1].strip()
        try:
            key_dict = json.loads(raw_json)
            if isinstance(key_dict.get("private_key"), str):
                key_dict["private_key"] = key_dict["private_key"].replace("\\n", "\n")
            return ServiceAccountCredentials.from_json_keyfile_dict(key_dict, scope)
        except Exception as e:
            logging.error(f"Failed to load credentials from GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON: {e}")
    return None

def get_gspread_client_General_Backup():
    scope = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds = get_backup_service_account_credentials(scope)
    if creds:
        try:
            return gspread.authorize(creds)
        except Exception as e:
            logging.error(f"Failed to authorize backup gspread client: {e}")
    return None

async def get_gspread_client_backup():
    scope = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
    creds = get_backup_service_account_credentials(scope)
    if creds:
        return gspread_asyncio.AsyncioGspreadClientManager(lambda: creds)
    return None

def is_pipeline_sheet(sheet_id: str) -> bool:
    """Check if sheet_id is one of the 4 pipeline database sheets."""
    if not sheet_id:
        return False
    pipeline_ids = {
        getattr(settings, "CF_SHEET_ID", ""),
        getattr(settings, "IF_SHEET_ID", ""),
        os.getenv("SHEET1_ID", ""),
        os.getenv("SHEET2_ID", ""),
        os.getenv("SHEET3_ID", ""),
        os.getenv("SHEET4_ID", ""),
    }
    return sheet_id.strip() in {s.strip() for s in pipeline_ids if s}

def open_sheet_with_fallback(client, sheet_id: str):
    """
    Open a Google Spreadsheet by key adhering to priority rules:
    - 4 Pipeline Sheets: try GOOGLE_SERVICE_ACCOUNT_JSON first; fallback to GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON.
    - All Other Sheets (e.g. Config): try GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON first; fallback to GOOGLE_SERVICE_ACCOUNT_JSON.
    """
    if not sheet_id:
        raise ValueError("sheet_id is empty or not provided")

    is_pipe = is_pipeline_sheet(sheet_id)
    primary_client = get_gspread_client_General()
    backup_client = get_gspread_client_General_Backup()

    if is_pipe:
        first_client = primary_client
        second_client = backup_client
        first_name, second_name = "Primary (GOOGLE_SERVICE_ACCOUNT_JSON)", "Backup (GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON)"
    else:
        first_client = backup_client or primary_client
        second_client = primary_client if backup_client else None
        first_name, second_name = "Backup (GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON)", "Primary (GOOGLE_SERVICE_ACCOUNT_JSON)"

    # Try first client
    if first_client:
        try:
            return first_client.open_by_key(sheet_id)
        except Exception as e:
            logging.warning(f"{first_name} failed to open sheet {sheet_id} ({e}). Retrying with {second_name}...")

    # Try second client
    if second_client:
        try:
            return second_client.open_by_key(sheet_id)
        except Exception as e:
            logging.error(f"{second_name} also failed to open sheet {sheet_id} ({e}).")
            raise

    if first_client:
        return first_client.open_by_key(sheet_id)
    if client and hasattr(client, "open_by_key"):
        return client.open_by_key(sheet_id)
    raise ValueError(f"Unable to open sheet {sheet_id}: No valid credentials available.")


async def read_sheet_data(client, SHEET_ID, sheet_name, start_row=3, start_col=1):
    logging.info(f"Opening sheet {SHEET_ID} [{sheet_name}] to load rows starting from row {start_row}...")

    # Fast-path: If CSV-only mode is active, load directly from local_sheet.csv (or promote from next_day_pre_crawl.csv)
    if _SHEET_DIR and is_csv_only_mode(_SHEET_DIR):
        local_sheet_csv = os.path.join(_SHEET_DIR, "local_sheet.csv")
        precrawl_csv = os.path.join(_SHEET_DIR, "next_day_pre_crawl.csv")

        target_csv = None
        if os.path.exists(local_sheet_csv) and os.path.getsize(local_sheet_csv) > 0:
            target_csv = local_sheet_csv
        elif os.path.exists(precrawl_csv) and os.path.getsize(precrawl_csv) > 0:
            try:
                import shutil
                shutil.copy2(precrawl_csv, local_sheet_csv)
                target_csv = local_sheet_csv
                logging.info(f"📂 [CSV-Only Mode] Promoted {precrawl_csv} to {local_sheet_csv}")
            except Exception as pe:
                logging.warning(f"Could not promote {precrawl_csv} to local_sheet.csv: {pe}")
                target_csv = precrawl_csv

        if target_csv and os.path.exists(target_csv):
            import csv
            logging.info(f"📂 [CSV-Only Mode] Active for {_SHEET_DIR}. Loading input rows directly from {target_csv}...")
            with open(target_csv, "r", encoding="utf-8", errors="replace") as f:
                rows = list(csv.reader(f))
            padded_rows = []
            for r in rows:
                if r and any(c.strip() for c in r):
                    if len(r) < 57:
                        r = r + [""] * (57 - len(r))
                    padded_rows.append(r[:57])
            offset = max(0, start_row - 3)
            sliced = padded_rows[offset:]
            logging.info(f"📂 [CSV-Only Mode] Loaded {len(padded_rows)} total rows from {target_csv}. Sliced {len(sliced)} rows starting from row {start_row}.")
            return sliced
    is_pipe = is_pipeline_sheet(SHEET_ID)
    primary_mgr = await get_gspread_client()
    backup_mgr = await get_gspread_client_backup()

    if is_pipe:
        first_mgr, second_mgr = primary_mgr, backup_mgr
    else:
        first_mgr, second_mgr = (backup_mgr or primary_mgr), (primary_mgr if backup_mgr else None)

    sheet = None
    if first_mgr:
        try:
            gc = await first_mgr.authorize()
            sheet = await gc.open_by_key(SHEET_ID)
        except Exception as e:
            if second_mgr:
                logging.warning(f"First async client failed for sheet {SHEET_ID} ({e}). Retrying with fallback...")
                gc = await second_mgr.authorize()
                sheet = await gc.open_by_key(SHEET_ID)
            else:
                raise
    elif second_mgr:
        gc = await second_mgr.authorize()
        sheet = await gc.open_by_key(SHEET_ID)

    worksheet = await sheet.worksheet(sheet_name)
    logging.info(f"Downloading rows from worksheet [{sheet_name}]...")
    if hasattr(worksheet, "get_values"):
        data = await worksheet.get_values()
    else:
        data = await worksheet.get_all_values()

    raw_total = len(data) if data else 0
    sliced_data = data[max(0, start_row - 1):] if data else []
    logging.info(f"Retrieved {raw_total} total rows from [{sheet_name}]. Sliced {len(sliced_data)} rows starting from row {start_row}.")
    if not sliced_data and raw_total > 0:
        logging.warning(f"⚠️ start_row={start_row} is beyond the total rows ({raw_total}) in worksheet [{sheet_name}]! No domains to process.")
    return sliced_data


def persist_local_sheet_csv(sheet_dir: str, rows: List[List[Any]]) -> bool:
    """Atomically writes 57-column in-memory sheet rows to local_sheet.csv."""
    if not sheet_dir or not rows:
        return False
    target_file = os.path.join(sheet_dir, "local_sheet.csv")
    tmp_file = f"{target_file}.tmp.{os.getpid()}"
    try:
        with open(tmp_file, "w", encoding="utf-8", newline="") as f:
            import csv
            writer = csv.writer(f)
            writer.writerows(rows)
        os.replace(tmp_file, target_file)
        return True
    except Exception as e:
        logging.warning(f"Could not persist {target_file}: {e}")
        if os.path.exists(tmp_file):
            try:
                os.remove(tmp_file)
            except Exception:
                pass
        return False


_STREAM_WRITE_BUFFER: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
_STREAM_LAST_FLUSH: Dict[Tuple[str, str], float] = {}
_BORDERS_ENFORCED_ROWS: Dict[Tuple[str, str], int] = {}


async def _ensure_console_borders_async(worksheet: Any, cache_key: Tuple[str, str]) -> None:
    """Ensure Cols E, I, M, X, AB, AJ, AK keep left border width 2 whenever Main Console rows expand."""
    if cache_key[1].strip().lower() != "console":
        return
    ws_id = getattr(worksheet, "id", None)
    row_cnt = getattr(worksheet, "row_count", None)
    ss_obj = getattr(worksheet, "ss", None) or getattr(worksheet, "spreadsheet", None)
    if not isinstance(ws_id, int) or not isinstance(row_cnt, int) or ss_obj is None:
        return
    if _BORDERS_ENFORCED_ROWS.get(cache_key, 0) >= row_cnt:
        return
    try:
        reqs = build_console_left_border_requests(ws_id, row_cnt)
        await ss_obj.batch_update({"requests": reqs})
        _BORDERS_ENFORCED_ROWS[cache_key] = row_cnt
    except Exception as b_err:
        logging.debug(f"Main Console left-border enforcement skipped: {b_err}")


async def _open_worksheet_with_failover(SHEET_ID: str, sheet_name: str, force_refresh: bool = False):
    """Open (or return cached) async gspread worksheet with primary <-> backup SA failover."""
    cache_key = (str(SHEET_ID).strip(), str(sheet_name).strip())
    if force_refresh:
        _WORKSHEET_CACHE.pop(cache_key, None)
    worksheet = _WORKSHEET_CACHE.get(cache_key)
    if worksheet is not None:
        return worksheet, cache_key

    is_pipe = is_pipeline_sheet(SHEET_ID)
    primary_mgr = await get_gspread_client()
    backup_mgr = await get_gspread_client_backup()
    first_mgr, second_mgr = (
        (primary_mgr, backup_mgr)
        if is_pipe
        else ((backup_mgr or primary_mgr), (primary_mgr if backup_mgr else None))
    )

    sheet = None
    if first_mgr:
        try:
            gc = await first_mgr.authorize()
            sheet = await gc.open_by_key(SHEET_ID)
        except Exception as e:
            if second_mgr:
                logging.warning(f"First async client failed for sheet {SHEET_ID} ({e}). Retrying with fallback...")
                gc = await second_mgr.authorize()
                sheet = await gc.open_by_key(SHEET_ID)
            else:
                raise
    elif second_mgr:
        gc = await second_mgr.authorize()
        sheet = await gc.open_by_key(SHEET_ID)
    else:
        raise RuntimeError(f"No gspread client credentials available to open sheet {SHEET_ID}")

    worksheet = await sheet.worksheet(sheet_name)
    _WORKSHEET_CACHE[cache_key] = worksheet
    return worksheet, cache_key


async def _execute_batch_update_chunked(
    SHEET_ID: str, sheet_name: str, ranges: List[Dict[str, Any]]
) -> None:
    """Execute batch_update in chunks of up to 50 ranges with SA failover."""
    if not ranges or GSHEET_CIRCUIT_BREAKER.should_skip_gsheet():
        return
    worksheet, cache_key = await _open_worksheet_with_failover(SHEET_ID, sheet_name)
    for idx in range(0, len(ranges), 50):
        chunk = ranges[idx:idx + 50]
        try:
            await worksheet.batch_update(chunk, value_input_option="USER_ENTERED")
            GSHEET_CIRCUIT_BREAKER.record_write_success()
        except Exception as err:
            if GSHEET_CIRCUIT_BREAKER.handle_error(err):
                return
            logging.warning(f"Buffered batch_update failed ({err}). Invalidating cache and retrying...")
            worksheet, _ = await _open_worksheet_with_failover(SHEET_ID, sheet_name, force_refresh=True)
            await worksheet.batch_update(chunk, value_input_option="USER_ENTERED")
            GSHEET_CIRCUIT_BREAKER.record_write_success()
    await _ensure_console_borders_async(worksheet, cache_key)


async def flush_stream_write_buffer(SHEET_ID: str = "", sheet_name: str = "") -> None:
    """Flush all buffered single-row streaming updates via worksheet.batch_update."""
    keys = (
        [(str(SHEET_ID).strip(), str(sheet_name).strip())]
        if (SHEET_ID and sheet_name)
        else list(_STREAM_WRITE_BUFFER.keys())
    )
    for cache_key in keys:
        batch = _STREAM_WRITE_BUFFER.get(cache_key)
        if not batch:
            continue
        to_send = list(batch)
        _STREAM_WRITE_BUFFER[cache_key] = []
        _STREAM_LAST_FLUSH[cache_key] = time.monotonic()
        try:
            await _execute_batch_update_chunked(cache_key[0], cache_key[1], to_send)
        except Exception as err:
            logging.warning(f"Buffered batch_update failed for {cache_key} ({err}); {len(to_send)} ranges dropped.")


def _format_sheet_cell(val: Any) -> Any:
    """Truncate oversized strings and preserve leading '+' on E.164 phones under USER_ENTERED."""
    if val is None:
        return ""
    if isinstance(val, str):
        if len(val) > 49000:
            val = val[:49000]
        if val.startswith("+") and re.match(r"^\+\d+(?:\s*,\s*\+\d+)*$", val):
            return f"'{val}"
    return val


def _sanitize_sheet_cell_value(v: Any) -> Any:
    """Truncate overly long strings so a single cell never violates Google Sheets' 50k char limit."""
    if isinstance(v, str) and len(v) > 49000:
        return v[:49000]
    return v


def group_sheet_write_batches(
    buf: Iterable[Tuple[int, int, Any]],
    *,
    sanitize_fn: Any = None,
    max_group_rows: int = 1000,
) -> List[Tuple[int, int, List[List[Any]]]]:
    """
    Deduplicate queued sheet updates and group contiguous rows by `(start_col, row_width)`.
    Separating different slice widths (e.g. 10-col E:N vs 34-col E:AL under start_col=5)
    prevents Google Sheets 400 range mismatches when Stage 1 and Stage 2 flush together.
    """
    sfn = sanitize_fn or _sanitize_sheet_cell_value
    deduped: Dict[Tuple[int, int], Any] = {}
    for r_num, c_num, val in buf or ():
        deduped[(int(r_num), int(c_num))] = val

    by_bucket: Dict[Tuple[int, int], List[Tuple[int, List[Any]]]] = {}
    for (r_num, c_num), val in deduped.items():
        if isinstance(val, list):
            row_vals = [sfn(x) for x in val]
        else:
            row_vals = [sfn(val)]
        by_bucket.setdefault((c_num, len(row_vals)), []).append((r_num, row_vals))

    batches: List[Tuple[int, int, List[List[Any]]]] = []
    for (c_num, _width), items in by_bucket.items():
        items.sort(key=lambda x: x[0])
        curr_start = items[0][0]
        curr_rows: List[List[Any]] = [items[0][1]]
        prev_r = items[0][0]
        for r_num, row_vals in items[1:]:
            if r_num == prev_r + 1 and len(curr_rows) < max_group_rows:
                curr_rows.append(row_vals)
            else:
                batches.append((curr_start, c_num, curr_rows))
                curr_start = r_num
                curr_rows = [row_vals]
            prev_r = r_num
        batches.append((curr_start, c_num, curr_rows))
    return batches


async def write_sheet_data(
    client,
    SHEET_ID,
    sheet_name,
    data,
    start_row,
    start_col=4,
    buffer_writes: bool = True,
):
    """
    Write tabular rows to Google Sheets (38-column Console or IE Console).
    Preserves all column values (including Col AD / Logo and E.164 '+' Phones)
    and batches single-row writes up to 50 rows or 60s before flushing via worksheet.batch_update.
    """
    if not data or not data[0]:
        return
    if GSHEET_CIRCUIT_BREAKER.should_skip_gsheet():
        return

    cleaned_data = [[_format_sheet_cell(val) for val in row] for row in data]
    max_width = max(len(r) for r in cleaned_data)
    if any(len(r) != max_width for r in cleaned_data):
        cleaned_data = [r + [""] * (max_width - len(r)) for r in cleaned_data]
    data = cleaned_data

    worksheet, cache_key = await _open_worksheet_with_failover(str(SHEET_ID), str(sheet_name))
    al_end = start_row + len(data) - 1
    if int(start_col) == 5 and any(
        len(r) >= 34 and str(r[33] or "").strip().lower() == "yes" for r in data
    ):
        try:
            al_rows = await worksheet.get_values(f"AL{start_row}:AL{al_end}")
            live_al = [r[0] if r else "" for r in (al_rows or [])]
            data = preserve_assigned_manual_work_in_batch(data, live_al, start_col=int(start_col))
        except Exception as al_err:
            logging.debug(f"Live Col AL preservation check skipped ({start_row}:{al_end}): {al_err}")
    cell_range = (
        f"{get_column_letter(start_col)}{start_row}:"
        f"{get_column_letter(start_col + max_width - 1)}{al_end}"
    )

    if len(data) == 1 and buffer_writes:
        buf = _STREAM_WRITE_BUFFER.setdefault(cache_key, [])
        buf.append({"range": cell_range, "values": data})
        last_flush = _STREAM_LAST_FLUSH.setdefault(cache_key, time.monotonic())
        if len(buf) < 50 and (time.monotonic() - last_flush) < 60.0:
            return
        to_send = list(buf)
        _STREAM_WRITE_BUFFER[cache_key] = []
        _STREAM_LAST_FLUSH[cache_key] = time.monotonic()
        await _execute_batch_update_chunked(cache_key[0], cache_key[1], to_send)
        return

    try:
        try:
            await worksheet.update(values=data, range_name=cell_range, value_input_option="USER_ENTERED")
        except TypeError:
            await worksheet.update(cell_range, data, value_input_option="USER_ENTERED")
        GSHEET_CIRCUIT_BREAKER.record_write_success()
    except Exception as update_err:
        if GSHEET_CIRCUIT_BREAKER.handle_error(update_err):
            return
        logging.warning(f"Worksheet update failed ({update_err}). Invalidating cache and retrying...")
        worksheet, _ = await _open_worksheet_with_failover(str(SHEET_ID), str(sheet_name), force_refresh=True)
        try:
            try:
                await worksheet.update(values=data, range_name=cell_range, value_input_option="USER_ENTERED")
            except TypeError:
                await worksheet.update(cell_range, data, value_input_option="USER_ENTERED")
            GSHEET_CIRCUIT_BREAKER.record_write_success()
        except Exception as retry_err:
            if GSHEET_CIRCUIT_BREAKER.handle_error(retry_err):
                return
            raise


# ****************************** Data Cleaning ************************************************************************

async def fetch_page(session, url, retries=3, delay=2):
    for attempt in range(retries):
        try:
            # logging.info(f"Fetching URL: {url} (Attempt {attempt + 1}/{retries})")
            async with session.get(url, timeout=10, allow_redirects=True, headers=mainheaders) as response:
                logging.info(f"Response status: {response.status} for URL: {url}")
                raw_bytes = await response.read()
                encoding = response.get_encoding() or "utf-8"
                html = raw_bytes.decode(encoding, errors="ignore")
                return html, response.status
        except Exception as e:
            if attempt < retries - 1:
                await asyncio.sleep(delay)
            else:
                return "", 500
    return "", 500

async def scrape_with_bs(session, url):
    html, status_code = await fetch_page(session, url)
    if html:
        cleaned = clean_html(html)
        return cleaned, status_code
    return "", status_code

def clean_html(html):
    if not html:
        return ""
    try:
        soup = BeautifulSoup(html, "html.parser")
        for s in soup(["script", "style", "noscript", "svg", "header", "footer"]):
            s.decompose()
        text = soup.get_text(separator=" ", strip=True)
        text = re.sub(r"\s+", " ", text)
        return text.strip()
    except Exception:
        return ""

def clean_date(d):
    """Normalize various date formats into YYYY-MM-DD."""
    if not d:
        return ""
    if isinstance(d, (datetime.date, datetime.datetime)):
        return d.strftime("%Y-%m-%d")
    s = str(d).strip()
    for fmt in ("%Y-%m-%d", "%d/%b/%Y", "%d/%b/%Y %H:%M:%S", "%Y/%m/%d", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"\d{4}-\d{2}-\d{2}", s)
    if m:
        return m.group(0)
    return s

def Mark_Error_Domains(Raw_Data):
    """Check if scraped content represents an error or failed domain."""
    if not Raw_Data:
        return True
    raw_str = safe_str(Raw_Data).strip()
    if not raw_str or raw_str == CHECK_EXACT:
        return True
    for cs in CHECK_STRINGS:
        if cs.lower() in raw_str.lower():
            return True
    return False

def get_nim_ssl_context() -> ssl.SSLContext:
    try:
        ctx = ssl.create_default_context()
        return ctx
    except Exception:
        return ssl._create_unverified_context()

# NIMKeyManager is imported from common (common.key_manager.NIMKeyManager)
# with automatic preflight validation, dynamic permanent sleep, and token rotation.
TokenRotator = NIMKeyManager

#********************************** Getting NVDIA Tokens ************************************

def Return_NIM_Config_Details(client=None):
    """Retrieve NIM model name and API tokens directly from environment settings, skipping sheet fetch."""
    global _RUN_CACHE
    if _RUN_CACHE.get("nim_config"):
        return _RUN_CACHE["nim_config"]

    tokens = [["", "", "", "", k] for k in NIM_HARDCODED_KEYS]
    result_map = {
        "NIM_Model_To_Pick": settings.Nvidia_Base_Model,
        "tokenArray": tokens
    }
    _RUN_CACHE["nim_config"] = result_map
    return result_map

#*************************************** Output Sanitization (from Runner.py) *************************************

def sanitize_summary_output(raw_output: str) -> str:
    """Clean model outputs, stripping reasoning tags, markdown fences, echoed prompts, and planning babble."""
    if not raw_output:
        return ""
    text = str(raw_output).strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^```(?:json|markdown)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()
    return text.strip()

_nim_use_unverified_ssl = True

# Exact Content SHA-256 Deduplication Cache for identical/parked pages
_NIM_CONTENT_HASH_CACHE: Dict[str, str] = {}
_NIM_CACHE_LOCK = threading.Lock()

def get_cached_nim_summary(content_hash: str) -> Optional[str]:
    with _NIM_CACHE_LOCK:
        return _NIM_CONTENT_HASH_CACHE.get(content_hash)

def store_cached_nim_summary(content_hash: str, summary: str, max_entries: int = 5000) -> None:
    if not content_hash or not summary:
        return
    with _NIM_CACHE_LOCK:
        if len(_NIM_CONTENT_HASH_CACHE) >= max_entries:
            keys_to_remove = list(_NIM_CONTENT_HASH_CACHE.keys())[:500]
            for k in keys_to_remove:
                _NIM_CONTENT_HASH_CACHE.pop(k, None)
        _NIM_CONTENT_HASH_CACHE[content_hash] = summary

async def Nvidia_API_ASYNC(
    promptMsg,
    token_rotator: NIMKeyManager = None,
    max_attempts: int = None,
    session: aiohttp.ClientSession = None,
    system_instruction: Optional[str] = None,
    max_tokens: Optional[int] = None,
    is_classification: bool = False,
    model: Optional[str] = None,
    enable_thinking: Optional[bool] = None,
    temperature: Optional[float] = None,
):
    global _nim_use_unverified_ssl
    if token_rotator is None and 'NIM_KEY_MANAGER' in globals() and NIM_KEY_MANAGER is not None:
        token_rotator = NIM_KEY_MANAGER

    if system_instruction is None:
        if is_classification:
            system_instruction = (
                "You are an expert market research analyst. "
                "Classify the company into the predefined industry serial number from the prompt. "
                "Do not repeat or echo the prompt text. "
                "Provide concise, direct reasoning comparing candidate industries against the company description, then conclude and output strictly the Serial Number of the industry (e.g. \"1\"), or \"MARKED_IRRELEVANT\" or \"ESCALATED\"."
            )
        else:
            system_instruction = (
                "You are a professional website information extractor and summarizer. "
                "Output ONLY the final single continuous summary paragraph directly. "
                "Do NOT output any thinking process, reasoning steps, analysis, planning notes, or bullet points."
            )

    if max_tokens is None:
        max_tokens = 8192 if is_classification else int(os.getenv("NVIDIA_SD_LD_MAX_TOKENS", "8192") or 8192)

    if max_attempts is None:
        tt = getattr(token_rotator, "total_tokens", None)
        max_attempts = min(5, int(tt)) if isinstance(tt, (int, float)) and int(tt) > 0 else 5

    resolved_temp = 0.0 if temperature is None else float(temperature)
    payload = {
        "model": model or Nvidia_Base_Model,
        "messages": [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": str(promptMsg)}
        ],
        "max_tokens": max_tokens,
        "temperature": resolved_temp,
        "stream": False
    }
    if enable_thinking is not None:
        payload["chat_template_kwargs"] = {"enable_thinking": bool(enable_thinking)}

    # Store the original user content for context-truncation retries
    original_user_content = str(promptMsg)

    ssl_ctx = False if _nim_use_unverified_ssl else get_nim_ssl_context()
    if is_classification:
        timeout = aiohttp.ClientTimeout(total=270.0, sock_connect=30.0, sock_read=240.0)
    else:
        timeout = aiohttp.ClientTimeout(total=75.0, sock_connect=10.0, sock_read=65.0)

    attempt = 0
    while attempt < max_attempts and (token_rotator is None or token_rotator.keys):
        attempt += 1
        api_key = None

        try:
            # Get key with in-flight concurrency isolation and cooldown awareness
            if token_rotator:
                api_key, wait_time = await token_rotator.get_next_key_async()
                if wait_time > 0:
                    logging.info(f"NIM keys cooling down / in-flight. Throttling {wait_time:.1f}s (attempt {attempt})...")
                    await asyncio.sleep(min(wait_time, 15.0))
            else:
                api_key = NIM_HARDCODED_KEYS[0] if NIM_HARDCODED_KEYS else ""

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            }

            close_sess = False
            active_sess = session
            if active_sess is None:
                active_sess = aiohttp.ClientSession()
                close_sess = True
            try:
                async with active_sess.post(Nvidia_Endpoint, headers=headers, json=payload, timeout=timeout, ssl=ssl_ctx) as resp:

                    # 200 OK
                    if resp.status == 200:
                        data = await resp.json()
                        choices = data.get("choices", [])
                        if choices:
                            choice = choices[0]
                            finish_reason = choice.get("finish_reason", "stop")
                            msg = choice.get("message", {})
                            raw_content = str(msg.get("content") or "").strip()
                            reasoning = str(msg.get("reasoning_content") or "").strip()

                            if is_classification:
                                # Dual-Extraction: extract clean serial/terminal from content, fallback to reasoning_content
                                final_val = ""
                                if raw_content:
                                    final_val = extract_classification_number_or_terminal(raw_content) or raw_content
                                elif reasoning:
                                    final_val = extract_classification_number_or_terminal(reasoning)
                                    if not final_val:
                                        matches = re.findall(
                                            r'(?:output|classify|industry|feed|number|is|select|belongs to|category)\s*(?:as|is|to|:)?\s*["\']?(\d{1,3}|MARKED_IRRELEVANT|ESCALATED)["\']?',
                                            reasoning,
                                            re.IGNORECASE
                                        )
                                        if matches:
                                            final_val = matches[-1]
                                        else:
                                            trail_m = re.findall(r'\b(\d{1,3}|MARKED_IRRELEVANT|ESCALATED)\b', reasoning[-200:])
                                            if trail_m:
                                                final_val = trail_m[-1]
                                if final_val:
                                    return final_val
                                cleaned = ""
                            else:
                                content = raw_content or ""
                                cleaned = sanitize_summary_output(content)
                            if cleaned and "below is the website extraction" not in cleaned.lower():
                                if not is_classification:
                                    # Zero-Data-Loss Safety Gate: verify summary is complete and not truncated
                                    is_truncated = (finish_reason == "length") or (
                                        len(cleaned) > 20 and cleaned[-1] not in ('.', '!', '?', '"', "'", ')')
                                    )
                                    if is_truncated and payload.get("max_tokens", 600) < 1000:
                                        logging.warning(
                                            f"NIM summary potentially truncated (finish_reason={finish_reason}, ending='{cleaned[-15:]}'). "
                                            f"Triggering safety fallback with max_tokens: 1000..."
                                        )
                                        payload["max_tokens"] = 1000
                                        attempt -= 1  # Safety upgrade does not burn a retry attempt
                                        await asyncio.sleep(0.2)
                                        continue
                                return cleaned
                        # Empty/refused response -> retry with same temperature (always 0.0)
                        logging.warning(f"Empty/incomplete NIM response (attempt {attempt}/{max_attempts}), key ...{api_key[-6:]}")
                        await asyncio.sleep(0.5)

                    # 202 Accepted (NVCF queued/in-progress)
                    elif resp.status == 202:
                        logging.info(f"NIM 202 Accepted on key ...{api_key[-6:]} (queued on NVCF). Waiting 2.0s...")
                        await asyncio.sleep(2.0)

                    # 401/403 Unauthorized / Forbidden
                    elif resp.status in (401, 403):
                        if token_rotator:
                            token_rotator.mark_invalid(api_key)
                        await asyncio.sleep(0.1)

                    # 429 Rate Limited
                    elif resp.status == 429:
                        retry_after = resp.headers.get("Retry-After")
                        cooldown = 2.5
                        if retry_after:
                            try:
                                cooldown = float(retry_after)
                            except ValueError:
                                cooldown = 2.5
                        if token_rotator:
                            token_rotator.mark_rate_limited(api_key, cooldown_seconds=cooldown)
                        logging.info(f"NIM 429 rate limit on key ...{api_key[-6:]} (cooldown: {cooldown}s). Rotating (attempt {attempt})...")
                        await asyncio.sleep(0.3)

                    # 400 Bad Request (context length overflow)
                    elif resp.status == 400:
                        resp_text = await resp.text()
                        logging.warning(f"NIM 400 Bad Request: {resp_text[:120]}. Shortening context and retrying...")
                        shorter = original_user_content[:45000] if len(original_user_content) > 45000 else original_user_content[:15000]
                        payload["messages"][1]["content"] = shorter
                        await asyncio.sleep(0.5)

                    # 404 Not Found (transient NVCF function routing / endpoint blip — cool down instead of permanent deactivation)
                    elif resp.status == 404:
                        resp_text = await resp.text()
                        logging.warning(f"NIM 404 on key ...{api_key[-6:]}: {resp_text[:120]}. Cooling down key for 15s...")
                        if token_rotator:
                            token_rotator.mark_rate_limited(api_key, cooldown_seconds=15.0)
                        await asyncio.sleep(0.1)

                    # 5xx Server Errors
                    elif resp.status in (500, 502, 503, 504):
                        backoff = min(15.0, 1.5 ** min(attempt, 4))
                        logging.warning(f"NIM server error {resp.status} on key ...{api_key[-6:]}. Backing off {backoff:.1f}s...")
                        await asyncio.sleep(backoff)

                    # Other status codes
                    else:
                        resp_text = await resp.text()
                        logging.warning(f"NIM API {resp.status} on key ...{api_key[-6:]}: {resp_text[:120]}. Retrying...")
                        await asyncio.sleep(1.0)

            except aiohttp.ClientConnectorCertificateError:
                if not _nim_use_unverified_ssl:
                    _nim_use_unverified_ssl = True
                    ssl_ctx = False
                    logging.warning("NIM SSL certificate verification failed. Auto-switching to unverified SSL mode.")
                    await asyncio.sleep(0.5)
                    continue
                backoff = min(10.0, 1.0 + attempt * 0.5)
                logging.warning(f"NIM SSL error (attempt {attempt}). Backing off {backoff:.1f}s...")
                await asyncio.sleep(backoff)

            except asyncio.TimeoutError:
                logging.warning(f"NIM API timeout on key ...{api_key[-6:]} (>65s, attempt {attempt}/{max_attempts}). Applying brief 2s pause...")
                if token_rotator and api_key:
                    token_rotator.mark_rate_limited(api_key, penalty_sec=2.0)
                await asyncio.sleep(min(1.0, 0.2 + attempt * 0.2))

            except Exception as e:
                err_str = str(e).lower()
                if "too many open files" in err_str or "errno 24" in err_str:
                    logging.warning("OS file descriptor limit reached in NIM worker. Pausing 1.5s for socket cleanup...")
                    await asyncio.sleep(1.5)

                backoff = min(10.0, 1.0 + attempt * 0.5)
                err_name = type(e).__name__
                err_msg = str(e).strip()
                err_desc = f"{err_name}: {err_msg}" if err_msg else err_name
                logging.warning(f"NIM network exception (attempt {attempt}): {err_desc}. Backing off {backoff:.1f}s...")
                await asyncio.sleep(backoff)
            finally:
                if close_sess and active_sess:
                    await active_sess.close()

        finally:
            if token_rotator and api_key:
                token_rotator.release_key(api_key)

    logging.error(f"All {max_attempts} attempts failed for Nvidia NIM API call.")
    return ""


#*************************************** Gemini API Caller *************************************

def Gemini_API(promptMsg, Gemini_Token=GEMINI_TOKEN):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent?key={Gemini_Token}"

    formData = {
        "contents": [
            {
                "parts": [
                    {
                        "text": promptMsg
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0
        }
    }

    headers = {
        "Content-Type": "application/json"
    }

    try:
        record_gemini_call("direct")
        response = requests.post(url, headers=headers, data=json.dumps(formData))
        response.raise_for_status()
        json_response = response.json()

        answer = json_response.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
        return answer

    except requests.exceptions.RequestException as e:
        print(f"Error calling Gemini API: {e}")
        return ""


async def Gemini_API_ASYNC_Live_And_Working(promptMsg, Gemini_Token=GEMINI_TOKEN):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent?key={Gemini_Token}"

    formData = {
        "contents": [
            {
                "parts": [
                    {
                        "text": promptMsg
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0
        }
    }

    headers = {
        "Content-Type": "application/json"
    }

    try:
        async with aiohttp.ClientSession() as session:
            record_gemini_call("direct")
            async with session.post(url, headers=headers, json=formData) as response:
                response.raise_for_status()
                json_response = await response.json()

                answer = json_response.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                return answer

    except aiohttp.ClientError as e:
        print(f"Error calling Gemini API: {e}")
        return ""

# async def Gemini_API_WAIT_AND_HOLD(promptMsg, Gemini_Token="YOUR_TOKEN", timeout_limit=60):
async def Gemini_API_ASYNC(promptMsg, Gemini_Token=GEMINI_TOKEN, timeout_limit=60, session: aiohttp.ClientSession = None, max_retries: int = 4, call_type: str = "other"):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent?key={Gemini_Token}"

    formData = {
        "contents": [{"parts": [{"text": promptMsg}]}],
        "generationConfig": {"temperature": 0}
    }
    headers = {"Content-Type": "application/json"}

    # Define how long to wait for the API to complete
    timeout = aiohttp.ClientTimeout(total=timeout_limit)
    
    resultMap = {
        "output" : "",
        "input_Token" : "",
        "thinking_Token" : "",
        "cached_Token" : "",
        "output_Token" : "",
        "total_Token" : "",
        "model" : ""
    }

    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession(timeout=timeout)
        close_sess = True
    try:
        for attempt in range(1, max_retries + 1):
            try:
                ssl_gemini = False if _nim_use_unverified_ssl else get_nim_ssl_context()
                record_gemini_call(call_type)
                async with active_sess.post(url, headers=headers, json=formData, timeout=timeout, ssl=ssl_gemini) as response:
                    if response.status == 200:
                        json_res = await response.json()

                        resultMap["output"]    = json_res.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                        resultMap["input_Token"]    = json_res.get("usageMetadata", {}).get("promptTokenCount", "")
                        resultMap["thinking_Token"]    = json_res.get("usageMetadata", {}).get("thoughtsTokenCount", "")
                        resultMap["cached_Token"]    = json_res.get("usageMetadata", {}).get("cachedContentTokenCount", "")
                        resultMap["output_Token"]    = json_res.get("usageMetadata", {}).get("candidatesTokenCount", "")
                        resultMap["total_Token"]    = json_res.get("usageMetadata", {}).get("totalTokenCount", "")
                        resultMap["model"]    = json_res.get("modelVersion", "")

                        return resultMap
                    elif response.status in (429, 500, 502, 503, 504):
                        err_text = await response.text()
                        if attempt < max_retries:
                            backoff = min(15.0, (2 ** attempt) + random.uniform(0.5, 1.5))
                            logging.warning(f"⚠️ Gemini API HTTP {response.status} (attempt {attempt}/{max_retries}). Retrying in {backoff:.1f}s... Details: {err_text[:120]}")
                            await asyncio.sleep(backoff)
                            continue
                        logging.error(f"❌ Gemini API transient error exhausted {max_retries} retries: HTTP {response.status} - {err_text[:200]}")
                        return resultMap
                    else:
                        err_text = await response.text()
                        logging.error(f"❌ Gemini API Non-Retryable Error HTTP {response.status}: {err_text[:200]}")
                        return resultMap

            except (aiohttp.ClientError, asyncio.TimeoutError) as net_err:
                if attempt < max_retries:
                    backoff = min(10.0, (1.5 ** attempt) + random.uniform(0.5, 1.5))
                    logging.warning(f"⚠️ Gemini API network error ({net_err}). Retrying in {backoff:.1f}s (attempt {attempt}/{max_retries})...")
                    await asyncio.sleep(backoff)
                    continue
                logging.error(f"❌ Gemini API network error exhausted {max_retries} retries: {net_err}")
                return resultMap
            except Exception as e:
                logging.error(f"❌ Unexpected error in Gemini API call: {e}")
                return resultMap

        return resultMap
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass
    

async def Gemini_API_WITH_CACHE(user_input_msg, Gemini_Token, cache_name, timeout_limit=60, session: aiohttp.ClientSession = None, max_retries: int = 3, call_type: str = "other"):
    # Model must match the one used to create the cache
    model_id = "gemini-3.1-flash-lite"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={Gemini_Token}"

    formData = {
        "contents": [
            {
                "parts": [{"text": user_input_msg}],
                "role": "user"
            }
        ],
        "cachedContent": cache_name,
        "generationConfig": {"temperature": 0}
    }

    resultMap = {
        "output" : "",
        "input_Token" : "",
        "thinking_Token" : "",
        "cached_Token" : "",
        "output_Token" : "",
        "total_Token" : "",
        "model" : ""
    }

    headers = {"Content-Type": "application/json"}
    timeout = aiohttp.ClientTimeout(total=timeout_limit)
    
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession(timeout=timeout)
        close_sess = True
    try:
        for attempt in range(1, max_retries + 1):
            try:
                ssl_gemini = False if _nim_use_unverified_ssl else get_nim_ssl_context()
                record_gemini_call(call_type)
                async with active_sess.post(url, headers=headers, json=formData, timeout=timeout, ssl=ssl_gemini) as response:
                    if response.status == 200:
                        json_res = await response.json()
                        candidates = json_res.get("candidates", [{}])
                        output_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "") if candidates else ""
                        if not output_text:
                            raise GeminiCacheError(f"Empty candidate text returned from Gemini Cache: {cache_name}")

                        resultMap["output"] = output_text
                        resultMap["input_Token"] = json_res.get("usageMetadata", {}).get("promptTokenCount", "")
                        resultMap["thinking_Token"] = json_res.get("usageMetadata", {}).get("thoughtsTokenCount", "")
                        resultMap["cached_Token"] = json_res.get("usageMetadata", {}).get("cachedContentTokenCount", "")
                        resultMap["output_Token"] = json_res.get("usageMetadata", {}).get("candidatesTokenCount", "")
                        resultMap["total_Token"] = json_res.get("usageMetadata", {}).get("totalTokenCount", "")
                        resultMap["model"] = json_res.get("modelVersion", "")
                        return resultMap
                    
                    elif response.status in (429, 500, 502, 503, 504):
                        err_text = await response.text()
                        if attempt < max_retries:
                            backoff = min(8.0, 1.5 * (2 ** (attempt - 1)))
                            logging.warning(f"⚠️ Gemini Cached Call HTTP {response.status} (attempt {attempt}/{max_retries}). Retrying in {backoff:.1f}s...")
                            await asyncio.sleep(backoff)
                            continue
                        raise GeminiCacheError(f"Gemini Cache transient error exhausted {max_retries} retries: HTTP {response.status} - {err_text[:200]}")
                    
                    else:
                        # 400, 403 (expired/permission), 404 (not found) -> terminal for this cache ID
                        err_text = await response.text()
                        raise GeminiCacheError(f"Gemini Cache Call Failed: HTTP {response.status} - {err_text[:200]}")
            except GeminiCacheError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError) as net_err:
                if attempt < max_retries:
                    backoff = min(6.0, 1.0 * (2 ** (attempt - 1)))
                    logging.warning(f"⚠️ Gemini Cached Call network error ({net_err}). Retrying in {backoff:.1f}s (attempt {attempt}/{max_retries})...")
                    await asyncio.sleep(backoff)
                    continue
                raise GeminiCacheError(f"Gemini Cache network error after {max_retries} attempts: {net_err}")
            except Exception as ex:
                raise GeminiCacheError(f"Gemini Cache unexpected error: {ex}")
    finally:
        if close_sess and active_sess:
            await active_sess.close()


#*************************************** Gemini API - Caching (Sync Version) *************************************

def Create_Daily_Cache_Non_ASYNC(Gemini_Token, system_instruction):
    # Model: gemini-3.1-flash-lite
    url = f"https://generativelanguage.googleapis.com/v1beta/cachedContents?key={Gemini_Token}"
    
    formData = {
        "model": "models/gemini-3.1-flash-lite",
        "contents": [
            {
                "parts": [{"text": system_instruction}],
                "role": "user"
            }
        ],
        "ttl": "86400s" # 24 hours
    }

    try:
        # Using requests.post instead of aiohttp
        response = requests.post(url, json=formData)
        res = response.json()

        if response.status_code == 200:
            print(f"? Daily Cache Created: {res['name']}")
            return res['name']
        else:
            print(f"? Cache Creation Failed: {res}")
            return None
            
    except Exception as e:
        print(f"? Request Error: {e}")
        return None

#*************************************** Gemini API - Caching *************************************

async def Create_Daily_Cache(Gemini_Token, system_instruction):
    # Model: gemini-1.5-flash-lite-preview-0514
    url = f"https://generativelanguage.googleapis.com/v1beta/cachedContents?key={Gemini_Token}"
    
    formData = {
        "model": "models/gemini-3.1-flash-lite",
        "contents": [
            {
                "parts": [{"text": system_instruction}],
                "role": "user"
            }
        ],
        "ttl": "86400s" #"14400s"  # 4 hours - Adjust this based on how long your script runs
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=formData) as response:
            res = await response.json()
            if response.status == 200:
                print(f"? Daily Cache Created: {res['name']}")
                return res['name']
            else:
                print(f"? Cache Creation Failed: {res}")
                return None

async def Delete_Cache(cache_name, Gemini_Token):
    url = f"https://generativelanguage.googleapis.com/v1beta/{cache_name}?key={Gemini_Token}"
    async with aiohttp.ClientSession() as session:
        async with session.delete(url) as response:
            if response.status == 200:
                print("?? Cache cleared successfully.")

async def Delete_All_Caches(cache_data, token):
    for sector, cache_id in cache_data.items():
        # Only attempt to delete if the cache_id is not None
        if cache_id:
            print(f"? Deleting cache for: {sector}...")
            await Delete_Cache(cache_id, token)
        else:
            print(f"? Skipping {sector} (No cache ID found)")


def get_gemini_cache_validity_hours(cache_name: str, Gemini_Token: str):
    """
    Directly queries Gemini API: GET https://generativelanguage.googleapis.com/v1beta/{cache_name}?key={token}
    Returns: (is_valid: bool, remaining_hours: float, metadata: dict or None)
    """
    if not cache_name or not Gemini_Token:
        return False, 0.0, None

    clean_name = cache_name.strip()
    if not clean_name.startswith("cachedContents/"):
        clean_name = f"cachedContents/{clean_name}"

    url = f"https://generativelanguage.googleapis.com/v1beta/{clean_name}?key={Gemini_Token}"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            exp_str = data.get("expireTime", "")
            if exp_str:
                clean_exp = exp_str.split(".")[0].replace("Z", "")
                exp_dt = datetime.datetime.fromisoformat(clean_exp).replace(tzinfo=datetime.timezone.utc)
                now_utc = datetime.datetime.now(datetime.timezone.utc)
                remaining_secs = (exp_dt - now_utc).total_seconds()
                remaining_hours = remaining_secs / 3600.0
                if remaining_hours > 0:
                    return True, remaining_hours, data
                else:
                    return False, 0.0, data
            return True, 0.0, data
        else:
            return False, 0.0, None
    except Exception as e:
        logging.warning(f"Error checking Gemini Cache validity for {clean_name}: {e}")
        return False, 0.0, None


def _gemini_cache_file_path() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Sheet1", "Logs", "gemini_if_cache.json")


def _load_local_gemini_cache_meta() -> dict:
    try:
        path = _gemini_cache_file_path()
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _save_local_gemini_cache_meta(cache_id: str, date_str: str) -> None:
    try:
        path = _gemini_cache_file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"cache_id": cache_id, "date": date_str, "status": "Success"}, f, indent=2)
    except Exception as e:
        logging.debug(f"Could not save local gemini cache metadata: {e}")


def ensure_valid_gemini_cache(
    gc: Any,
    current_cache_id: Optional[str],
    prompt_text: str,
    gemini_token: str,
    min_hours_required: float = 20.0,
):
    """
    Validates current_cache_id against Gemini API.
    If missing, invalid, or remaining_hours < min_hours_required:
      - Immediately creates a brand new 24hr cache (ttl="86400s", model="gemini-3.1-flash-lite").
      - Persists new Cache ID, model, creation date, and expiration time to Config Sheet Row 3.
      - Returns (new_cache_id, True).
    If healthy and remaining_hours >= min_hours_required:
      - Returns (current_cache_id, False).
    """
    tok = (
        gemini_token
        or getattr(settings, "GEMINI_TOKEN", "")
        or getattr(settings, "GEMINI_API_KEY", "")
        or os.getenv("GEMINI_API_KEY", "")
    )

    if current_cache_id and tok:
        is_valid, remaining_h, meta = get_gemini_cache_validity_hours(current_cache_id, tok)
        if is_valid and remaining_h >= min_hours_required:
            logging.info(
                f"✅ Gemini Cache ID {current_cache_id} is healthy with {remaining_h:.1f} hours remaining "
                f"(>= {min_hours_required:.1f}h requirement). Utilizing existing cache."
            )
            return current_cache_id, False
        else:
            if not is_valid:
                logging.warning(f"⚠️ Gemini Cache ID {current_cache_id} is INVALID or EXPIRED in Gemini API.")
            else:
                logging.warning(
                    f"⚠️ Gemini Cache ID {current_cache_id} has only {remaining_h:.1f} hours remaining "
                    f"(below required {min_hours_required:.1f}h). Proactively creating fresh 24h cache..."
                )

    if not tok or not prompt_text:
        logging.error("Cannot regenerate Gemini Cache: missing Gemini token or prompt text.")
        return current_cache_id or "", False

    logging.info("🚀 Creating fresh 24-hour Gemini Cache (ttl=86400s, model=gemini-3.1-flash-lite)...")
    new_cache_name = Create_Daily_Cache_Non_ASYNC(tok, prompt_text)
    if not new_cache_name:
        logging.error("❌ Failed creating new 24-hour Gemini Cache.")
        return current_cache_id or "", False

    now_ist = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    date_str = now_ist.strftime("%d/%b/%Y %H:%M:%S")
    _save_local_gemini_cache_meta(new_cache_name, now_ist.strftime("%Y-%m-%d"))

    # Persist to legacy Config Sheet Row 3 only if that legacy tab actually exists
    cfg_id = (
        Config_Sheet_ID
        or (getattr(settings, "Config_Sheet_ID", "") if settings else "")
        or os.getenv("CONFIG_SHEET_ID", "").strip()
    )
    if gc and cfg_id:
        try:
            try:
                cfg_sheet = gc.open_by_key(cfg_id)
            except Exception:
                cfg_sheet = open_sheet_with_fallback(gc, cfg_id)
            if any(w.title == "Base_Prompt_FunnelWise (CF>>IF>>Feed)" for w in cfg_sheet.worksheets()):
                ws_bp = cfg_sheet.worksheet("Base_Prompt_FunnelWise (CF>>IF>>Feed)")
                ws_bp.update(range_name="F3", values=[[new_cache_name]], value_input_option="RAW")
                ws_bp.update(range_name="K3:M3", values=[["models/gemini-3.1-flash-lite", date_str, "Success"]], value_input_option="USER_ENTERED")
                ws_bp.update(range_name="Q3", values=[["Success"]], value_input_option="USER_ENTERED")
                logging.info(f"✅ Persisted fresh 24h Gemini Cache ID {new_cache_name} to Config Sheet row 3.")
        except Exception as persist_err:
            logging.debug(f"Skipped Config Sheet cache ID persistence: {persist_err}")

    return new_cache_name, True

def _load_centralised_prompts_from_sheet(sh, ws_titles: Optional[List[str]] = None) -> dict:
    """Parse centralised prompts from an already-opened Config spreadsheet."""
    result = {
        "summarization_prompt": "",
        "industry_prompt": "",
        "feed_prompts_by_industry": {},
        "industry_funnel_ids": {},
        "industry_display_names": {},
        "sd_ld_prompt": "",
        "feed_check_general_prompt": "",
        "feed_check_prompts_by_feed": {},
    }
    titles = set(ws_titles) if ws_titles is not None else {w.title for w in sh.worksheets()}

    # 1. Discovery - Prompts
    if "Discovery - Prompts" in titles:
        ws_disc = sh.worksheet("Discovery - Prompts")
        for r in ws_disc.get_all_values()[1:]:
            if len(r) < 4:
                continue
            step = r[1].strip().lower()
            industry_raw = r[2].strip()
            industry = industry_raw.lower()
            prompt = r[3].strip()
            ind_funnel_id = r[4].strip() if len(r) > 4 else ""
            if not prompt:
                continue
            if step == "summarization":
                result["summarization_prompt"] = prompt
            elif step == "industry prediction":
                result["industry_prompt"] = prompt
            elif step in ("sd/ld", "gemini prompt sd ld"):
                result["sd_ld_prompt"] = prompt
            elif step == "feed prediction" and industry:
                result["feed_prompts_by_industry"][industry] = prompt
                if ind_funnel_id:
                    result["industry_funnel_ids"][industry] = ind_funnel_id
                result["industry_display_names"][industry] = industry_raw

    # 2. Feed Check - Prompts (Row 2 = general fallback; Rows 3+ = dynamic feed-specific prompts)
    if "Feed Check - Prompts" in titles:
        ws_fc = sh.worksheet("Feed Check - Prompts")
        fc_rows = ws_fc.get_all_values()
        if len(fc_rows) > 1 and len(fc_rows[1]) >= 4:
            result["feed_check_general_prompt"] = fc_rows[1][3].strip()
        for r in fc_rows[2:]:
            if len(r) < 4:
                continue
            feed_name = r[2].strip().lower()
            prompt = r[3].strip()
            if feed_name and prompt:
                result["feed_check_prompts_by_feed"][feed_name] = prompt

    return result


def _build_funnel_prompt_maps_from_centralised(prompts: dict) -> Tuple[Dict[str, list], Dict[str, list]]:
    """Build (FunnelIdPromptMap, FunnelNamePromptMap) from centralised prompts payload."""
    ind_prompt = prompts.get("industry_prompt", "") if isinstance(prompts, dict) else ""
    ind_ids = prompts.get("industry_funnel_ids", {}) if isinstance(prompts, dict) else {}
    ind_display = prompts.get("industry_display_names", {}) if isinstance(prompts, dict) else {}
    name_map: Dict[str, list] = {}
    id_map: Dict[str, list] = {}
    for ind_key, feed_prompt in (prompts.get("feed_prompts_by_industry", {}) if isinstance(prompts, dict) else {}).items():
        f_id = ind_ids.get(ind_key, "")
        display_name = ind_display.get(ind_key, "") or ind_key
        try:
            from common.industry_funnel_map import resolve_industry_funnel as _resolve_if_fn
            _res_name, _res_id = _resolve_if_fn(display_name)
            if not f_id and _res_id:
                f_id = _res_id
            if _res_name:
                display_name = _res_name
        except Exception:
            pass
        row_stub = [display_name, f_id, "Live", "", ind_prompt, feed_prompt, "", "", "", "", "", "", "", "", "", ""]
        for variant in _if_name_variants(display_name) + _if_name_variants(ind_key):
            if variant not in name_map:
                name_map[variant] = row_stub
        if f_id and f_id not in id_map:
            id_map[f_id] = row_stub
    return id_map, name_map


def _parse_sr_prompts_rows(sr_rows: List[List[Any]]) -> Tuple[Dict[str, list], Dict[str, list]]:
    """Build (FeedNumFunnelMap, FeedNameFunnelMap) from 'SR - Prompts' worksheet rows."""
    num_map: Dict[str, list] = {}
    name_map: Dict[str, list] = {}
    for r in (sr_rows or [])[1:]:
        if len(r) < 3:
            continue
        ind_name = str(r[0]).strip().lower()
        sl_no = str(r[1]).strip()
        f_name = str(r[2]).strip()
        if sl_no:
            if sl_no not in num_map:
                num_map[sl_no] = r
            if ind_name:
                num_map[f"{ind_name}::{sl_no}"] = r
                num_map[f"{ind_name}$${sl_no}"] = r
        if f_name:
            name_map[f_name] = r
            name_map[f_name.lower()] = r
            if ind_name:
                name_map[f"{ind_name}$${f_name}"] = r
                name_map[f"{ind_name}$${f_name.lower()}"] = r
                name_map[f"{ind_name}::{f_name}"] = r
                name_map[f"{ind_name}::{f_name.lower()}"] = r
    return num_map, name_map


def load_centralised_prompts(gc, cfg_id: str = "", force_refresh: bool = False) -> dict:
    """
    Loads prompts from the centralised prompts spreadsheet and caches them in _RUN_CACHE:
      - 'Discovery - Prompts': Summarization, Industry Prediction, Feed Prediction (by Industry)
      - 'SR - Prompts': Gemini Prompt SD LD
      - 'Feed Check - Prompts': Row 2 (AllFeeds general prompt), Rows 3+ (specific Feed Name -> Prompt)
    """
    global _RUN_CACHE
    if not force_refresh and isinstance(_RUN_CACHE, dict):
        cached_cp = _RUN_CACHE.get("centralised_prompts")
        if isinstance(cached_cp, dict) and (
            cached_cp.get("summarization_prompt")
            or cached_cp.get("industry_prompt")
            or cached_cp.get("feed_prompts_by_industry")
            or cached_cp.get("feed_check_general_prompt")
            or cached_cp.get("feed_check_prompts_by_feed")
        ):
            return cached_cp
    effective_cfg_id = (
        cfg_id
        or Config_Sheet_ID
        or (getattr(settings, "Config_Sheet_ID", "") if settings else "")
        or os.getenv("CONFIG_SHEET_ID", "")
    ).strip()
    if not effective_cfg_id:
        return {
            "summarization_prompt": "",
            "industry_prompt": "",
            "feed_prompts_by_industry": {},
            "industry_funnel_ids": {},
            "industry_display_names": {},
            "sd_ld_prompt": "",
            "feed_check_general_prompt": "",
            "feed_check_prompts_by_feed": {},
        }
    sh = gc.open_by_key(effective_cfg_id)
    result = _load_centralised_prompts_from_sheet(sh)
    if (
        isinstance(_RUN_CACHE, dict)
        and (
            result["summarization_prompt"]
            or result["industry_prompt"]
            or result["feed_prompts_by_industry"]
            or result.get("feed_check_general_prompt")
            or result.get("feed_check_prompts_by_feed")
        )
    ):
        _RUN_CACHE["centralised_prompts"] = result
    return result


def _if_name_variants(name: str) -> List[str]:
    """Return normalized Industry Funnel name aliases (singular/plural/hyphen variants)."""
    s = str(name or "").strip()
    if not s:
        return []
    low = re.sub(r"\s+", " ", s.lower())
    variants = {s, low, s.title()}
    alias_pairs = (
        ("business service", "business services"),
        ("consumer service", "consumer services"),
        ("financial service", "financial services"),
        ("non profit", "nonprofits"),
        ("non-profit", "nonprofits"),
        ("nonprofit", "nonprofits"),
    )
    for a, b in alias_pairs:
        if low == a or low == b:
            variants.update({a, b, a.title(), b.title()})
    if low.endswith(" service"):
        variants.add(low + "s")
    elif low.endswith(" services"):
        variants.add(low[:-1])
    return [v for v in variants if v]


#*************************** Replace Response with Replacable charecter Data **************************** */


def Utility_Replace_Response(addableData, basePrompt, replacableChar):
    """
    Substitutes addableData into basePrompt by replacing replacableChar.
    Supports:
      - Single string token (e.g., "[Domain_Extraction]")
      - Multi-token candidate iterables (e.g., ["[Domain_Extraction]", "YYYY", "[Extract_Summary]"])
      - Automatic context-aware fallback families:
          * Domain family: [replacableChar, "XXXX", "[Extract_Domain]", "[Domain]", "xxxx"]
          * Summary family: [replacableChar, "YYYY", "[Domain_Extraction]", "[Extract_Summary]", "yyyy"]
      - Graceful fallback: appends addableData if no replacement tokens were found in basePrompt.
    """
    if not basePrompt:
        return str(addableData or "")
    if addableData is None:
        addableData = ""
    addable_str = str(addableData)

    candidates = []
    if isinstance(replacableChar, (list, tuple, set)):
        candidates.extend([str(c) for c in replacableChar if c])
    elif replacableChar:
        candidates.append(str(replacableChar))

    # Automatic context-aware fallback token families
    domain_family = ("XXXX", "[Extract_Domain]", "[Domain]", "xxxx")
    summary_family = ("YYYY", "[Domain_Extraction]", "[Extract_Summary]", "yyyy")

    has_domain_hint = any(c in domain_family for c in candidates)
    has_summary_hint = any(c in summary_family for c in candidates)

    if has_domain_hint:
        for fb in domain_family:
            if fb not in candidates:
                candidates.append(fb)
    elif has_summary_hint:
        for fb in summary_family:
            if fb not in candidates:
                candidates.append(fb)

    replaced = False
    outputQuery = basePrompt
    for cand in candidates:
        if cand and cand in outputQuery:
            outputQuery = outputQuery.replace(cand, addable_str)
            replaced = True

    if not replaced:
        outputQuery = f"{basePrompt}\n\n{addable_str}"

    return outputQuery




# ********************************** Local Run Config Cache ******************************************************
_RUN_CACHE = {
    "basic_config": None,
    "funnel_prompts": None,
    "feed_mappings": None,
    "nim_config": None,
    "cache_id_IF_Prediction": None,
    "token_IF_Prediction": None,
    "date_IF_Prediction": None,
    "status_IF_Prediction": None,
    "exp_date_IF_Prediction": None,
    "timestamp": 0
}

def load_or_refresh_run_config(gc, force_refresh=False):
    """
    Download and cache all Config Sheet data locally at the start of a run.
    Reuses cached prompts and feed mappings throughout the run, eliminating
    150+ redundant Google Sheet read calls and preventing 429 quota exhaustion.
    Includes automated 3x retry with backoff and instant fallback to local run_cache.json.
    """
    global _RUN_CACHE
    if not force_refresh and _RUN_CACHE.get("basic_config") is not None:
        return _RUN_CACHE

    dir_path = os.path.dirname(os.path.abspath(__file__))
    candidate_cache_files = [
        os.path.join(dir_path, "run_cache.json"),
        os.path.join(dir_path, ".run_cache.json"),
        os.path.join(os.path.dirname(dir_path), "run_cache.json"),
        os.path.join(os.path.dirname(dir_path), ".run_cache.json"),
    ]

    if not Config_Sheet_ID:
        logging.warning("Config_Sheet_ID is empty. Checking local disk cache fallback...")
        for cf in candidate_cache_files:
            if os.path.exists(cf):
                try:
                    with open(cf, "r") as f:
                        _RUN_CACHE = json.load(f)
                    return _RUN_CACHE
                except Exception:
                    pass
        return _RUN_CACHE

    logging.info(f"Fetching fresh Config Sheet data from {Config_Sheet_ID} (local run cache)...")
    
    success = False
    for attempt in range(3):
        try:
            cfg_sheet = open_sheet_with_fallback(gc, Config_Sheet_ID)
            ws_titles = [w.title for w in cfg_sheet.worksheets()]

            if "Discovery - Prompts" in ws_titles:
                cp = _load_centralised_prompts_from_sheet(cfg_sheet, ws_titles=ws_titles)
                if cp["summarization_prompt"] or cp["industry_prompt"] or cp["feed_prompts_by_industry"]:
                    _RUN_CACHE["centralised_prompts"] = cp
                replacable_charecter = "YYYY"
                replacable_charecter_Dom = "XXXX"
                Basic_Prompt_Summery = cp.get("sd_ld_prompt", "") or cp.get("summarization_prompt", "")
                Basic_Prompt_IF_Pred = cp.get("industry_prompt", "")
                local_meta = _load_local_gemini_cache_meta()
                cache_id_IF = local_meta.get("cache_id", "")
                token_IF = getattr(settings, "GEMINI_TOKEN", "")
                date_IF = local_meta.get("date", "")
                status_IF = local_meta.get("status", "")
                exp_date_IF = ""
                bp_rows = []
            else:
                cp = {}
                # 1. Base_Prompt_FunnelWise (CF>>IF>>Feed)
                ws_bp = cfg_sheet.worksheet("Base_Prompt_FunnelWise (CF>>IF>>Feed)")
                bp_rows = ws_bp.get_all_values()
                
                replacable_charecter = bp_rows[0][3] if len(bp_rows) > 0 and len(bp_rows[0]) > 3 else "[Domain_Extraction]"
                Basic_Prompt_Summery = bp_rows[1][3] if len(bp_rows) > 1 and len(bp_rows[1]) > 3 else ""
                Basic_Prompt_IF_Pred = bp_rows[2][3] if len(bp_rows) > 2 and len(bp_rows[2]) > 3 else ""
                replacable_charecter_Dom = bp_rows[3][3] if len(bp_rows) > 3 and len(bp_rows[3]) > 3 else "[Extract_Domain]"

                cache_id_IF = bp_rows[2][5] if len(bp_rows) > 2 and len(bp_rows[2]) > 5 else ""
                token_IF = bp_rows[2][8] if len(bp_rows) > 2 and len(bp_rows[2]) > 8 else ""
                date_IF = bp_rows[2][11] if len(bp_rows) > 2 and len(bp_rows[2]) > 11 else ""
                status_IF = bp_rows[2][16] if len(bp_rows) > 2 and len(bp_rows[2]) > 16 else ""
                exp_date_IF = bp_rows[2][17] if len(bp_rows) > 2 and len(bp_rows[2]) > 17 else ""

            basic_config = {
                "Replacable_Charecter": replacable_charecter,
                "Replacable_Charecter_Domain": replacable_charecter_Dom,
                "Basic_Prompt_Summery": Basic_Prompt_Summery,
                "Basic_Prompt_IF_Predctn": Basic_Prompt_IF_Pred
            }

            if "Discovery - Prompts" in ws_titles and cp:
                funnel_id_map, funnel_name_map = _build_funnel_prompt_maps_from_centralised(cp)
                funnel_num_map = {}
                feed_cache_id_map = {}
                feed_api_token_map = {}
                feed_model_map = {}
                feed_gen_date_map = {}
                feed_status_map = {}
            else:
                funnel_id_map = {}
                funnel_name_map = {}
                funnel_num_map = {}
                feed_cache_id_map = {}
                feed_api_token_map = {}
                feed_model_map = {}
                feed_gen_date_map = {}
                feed_status_map = {}

                for row in bp_rows[7:]:
                    if len(row) < 3:
                        continue
                    f_name = str(row[0]).strip()
                    f_id = str(row[1]).strip()
                    status = str(row[2]).strip()
                    f_num = str(row[7]).strip() if len(row) > 7 else ""
                    if status.lower() == "live" and f_name:
                        funnel_name_map[f_name] = row
                        if f_id:
                            funnel_id_map[f_id] = row
                        if f_num:
                            funnel_num_map[f_num] = row
                        if len(row) > 10:
                            feed_cache_id_map[f_name] = row[10]
                        if len(row) > 13:
                            feed_api_token_map[f_name] = row[13]
                        if len(row) > 15:
                            feed_model_map[f_name] = row[15]
                        if len(row) > 16:
                            feed_gen_date_map[f_name] = row[16]
                        if len(row) > 21:
                            feed_status_map[f_name] = row[21]

            funnel_prompts = {
                "FunnelIdPromptMap": funnel_id_map,
                "FunnelNamePromptMap": funnel_name_map,
                "FunnelNumPromptMap": funnel_num_map,
                "Feed_cache_Id": feed_cache_id_map,
                "Feed_cache_Info_API_Token": feed_api_token_map,
                "Feed_cache_Info_Model": feed_model_map,
                "Feed_cache_Info_Gen_Date": feed_gen_date_map,
                "Feed_cache_Info_Final_Status": feed_status_map,
                "Validation_cache_Id": {},
                "inputResult": []
            }

            # 2. SR - Prompts or legacy Feed_Mapping_PF
            if "SR - Prompts" in ws_titles:
                sr_rows = cfg_sheet.worksheet("SR - Prompts").get_all_values()
                feed_num_map, feed_name_map_dict = _parse_sr_prompts_rows(sr_rows)
            else:
                feed_num_map = {}
                feed_name_map_dict = {}
                feed_rows = cfg_sheet.worksheet("Feed_Mapping_PF").get_all_values() if "Feed_Mapping_PF" in ws_titles else []
                for row in feed_rows[3:]:
                    if len(row) < 3:
                        continue
                    if_col = str(row[0]).strip()
                    sl_col = str(row[1]).strip()
                    feed_col = str(row[2]).strip()
                    number_key = f"{if_col}$${sl_col}"
                    name_key = f"{if_col}$${feed_col}"
                    feed_num_map[number_key] = row
                    feed_name_map_dict[name_key] = row

            feed_mappings = {
                "FeedNumFunnelMap": feed_num_map,
                "FeedNameFunnelMap": feed_name_map_dict,
                "inputResult": []
            }

            # 3. NIM - Models & Keys (Direct from .env, sheet fetch skipped)
            tokens = [["", "", "", "", k] for k in NIM_HARDCODED_KEYS]
            nim_config = {
                "NIM_Model_To_Pick": settings.Nvidia_Base_Model,
                "tokenArray": tokens
            }

            _RUN_CACHE = {
                "basic_config": basic_config,
                "funnel_prompts": funnel_prompts,
                "feed_mappings": feed_mappings,
                "nim_config": nim_config,
                "cache_id_IF_Prediction": cache_id_IF,
                "token_IF_Prediction": token_IF,
                "date_IF_Prediction": date_IF,
                "status_IF_Prediction": status_IF,
                "exp_date_IF_Prediction": exp_date_IF,
                "centralised_prompts": cp if cp else _RUN_CACHE.get("centralised_prompts"),
                "timestamp": time.time()
            }

            # Sanitize secrets before writing fallback cache to disk
            sanitized_disk_cache = {
                "basic_config": basic_config,
                "funnel_prompts": {
                    "FunnelIdPromptMap": funnel_id_map,
                    "FunnelNamePromptMap": funnel_name_map,
                    "FunnelNumPromptMap": funnel_num_map,
                    "Feed_cache_Id": feed_cache_id_map,
                    "Feed_cache_Info_API_Token": {k: "" for k in feed_api_token_map},
                    "Feed_cache_Info_Model": feed_model_map,
                    "Feed_cache_Info_Gen_Date": feed_gen_date_map,
                    "Feed_cache_Info_Final_Status": feed_status_map,
                    "inputResult": []
                },
                "feed_mappings": feed_mappings,
                "nim_config": {
                    "NIM_Model_To_Pick": settings.Nvidia_Base_Model,
                    "tokenArray": []
                },
                "cache_id_IF_Prediction": cache_id_IF,
                "token_IF_Prediction": "",
                "date_IF_Prediction": date_IF,
                "status_IF_Prediction": status_IF,
                "exp_date_IF_Prediction": exp_date_IF,
                "timestamp": time.time()
            }

            for cf in [candidate_cache_files[0], candidate_cache_files[1]]:
                try:
                    with open(cf, "w") as f:
                        json.dump(sanitized_disk_cache, f)
                except Exception:
                    pass

            logging.info("✅ Local run config cache initialized successfully.")
            success = True
            return _RUN_CACHE
        except Exception as e:
            logging.warning(f"Attempt {attempt+1}/3 to load Config Sheet from {Config_Sheet_ID} failed: {e}")
            if attempt < 2:
                time.sleep(3 * (attempt + 1))

    if not success:
        logging.warning("Failed to refresh Config Sheet from Google Sheets API. Checking fallback disk cache...")
        for cf in candidate_cache_files:
            if os.path.exists(cf):
                try:
                    with open(cf, "r") as f:
                        _RUN_CACHE = json.load(f)
                    logging.info(f"✅ Loaded run config from fallback local disk cache: {cf}")
                    return _RUN_CACHE
                except Exception as ce:
                    logging.error(f"Error reading local run cache from {cf}: {ce}")

    return _RUN_CACHE

def Return_Basic_Config_Info(gc):
    global _RUN_CACHE
    if _RUN_CACHE.get("basic_config"):
        return _RUN_CACHE["basic_config"]

    if gc is None:
        gc = get_gspread_client()

    replacable_charecter = "[Domain_Extraction]"
    replacable_charecter_Dom = "[Extract_Domain]"
    Basic_Prompt_Summery = ""
    Basic_Prompt_IF_Pred = ""

    try:
        if Config_Sheet_ID:
            sheet = open_sheet_with_fallback(gc, Config_Sheet_ID)
            ws_titles = [w.title for w in sheet.worksheets()]
            if "Discovery - Prompts" in ws_titles:
                cp = load_centralised_prompts(gc, Config_Sheet_ID)
                replacable_charecter = "YYYY"
                replacable_charecter_Dom = "XXXX"
                Basic_Prompt_Summery = cp.get("sd_ld_prompt", "") or cp.get("summarization_prompt", "")
                Basic_Prompt_IF_Pred = cp.get("industry_prompt", "")
            elif "Base_Prompt_FunnelWise (CF>>IF>>Feed)" in ws_titles:
                worksheet = sheet.worksheet("Base_Prompt_FunnelWise (CF>>IF>>Feed)")
                replacable_charecter = worksheet.acell("D1").value or replacable_charecter
                replacable_charecter_Dom = worksheet.acell("D4").value or replacable_charecter_Dom
                Basic_Prompt_Summery = worksheet.acell("D2").value or Basic_Prompt_Summery
                Basic_Prompt_IF_Pred = worksheet.acell("D3").value or Basic_Prompt_IF_Pred
    except Exception as e:
        logging.warning(f"Failed to fetch config from Config_Sheet_ID ({Config_Sheet_ID}): {e}")

    resultMap = {
        "Replacable_Charecter": replacable_charecter,
        "Replacable_Charecter_Domain": replacable_charecter_Dom,
        "Basic_Prompt_Summery": Basic_Prompt_Summery,
        "Basic_Prompt_IF_Predctn": Basic_Prompt_IF_Pred
    }
    _RUN_CACHE["basic_config"] = resultMap
    return resultMap

#********************************** Getting Config Sheet Data ************************************

def Return_Base_Prompt_FunnelWise(client, funnel_id="", funnel_name=""):
    global _RUN_CACHE
    cached = _RUN_CACHE.get("funnel_prompts")
    if isinstance(cached, dict) and (cached.get("FunnelIdPromptMap") or cached.get("FunnelNamePromptMap")):
        res = dict(cached)
        res["inputResult"] = []
        if funnel_id and funnel_id in res["FunnelIdPromptMap"]:
            res["inputResult"] = res["FunnelIdPromptMap"][funnel_id]
        if funnel_name and funnel_name in res["FunnelNamePromptMap"]:
            res["inputResult"] = res["FunnelNamePromptMap"][funnel_name]
        return res

    prompts = load_centralised_prompts(client, Config_Sheet_ID or os.getenv("CONFIG_SHEET_ID", "").strip())
    id_map, name_map = _build_funnel_prompt_maps_from_centralised(prompts)
    res = {
        "FunnelIdPromptMap": id_map,
        "FunnelNamePromptMap": name_map,
        "Feed_cache_Id": {},
        "Feed_cache_Info_API_Token": {},
        "Feed_cache_Info_Model": {},
        "Feed_cache_Info_Gen_Date": {},
        "Feed_cache_Info_Status": {},
        "Feed_cache_Info_Final_Status": {},
        "Validation_cache_Id": {},
        "inputResult": [],
    }
    if id_map or name_map:
        _RUN_CACHE["funnel_prompts"] = res
    if funnel_id and funnel_id in id_map:
        res["inputResult"] = id_map[funnel_id]
    elif funnel_name and funnel_name in name_map:
        res["inputResult"] = name_map[funnel_name]
    return res


#********************************** Config - Return Funnel Feed Wise ************************************



def Return_Funnel_FeedWise(Client, feed_num="", feed_name=""):
    global _RUN_CACHE
    cached = _RUN_CACHE.get("feed_mappings")
    if isinstance(cached, dict) and (cached.get("FeedNumFunnelMap") or cached.get("FeedNameFunnelMap")):
        res = dict(cached)
        res["inputResult"] = []
        if feed_num and feed_num in res["FeedNumFunnelMap"]:
            res["inputResult"] = res["FeedNumFunnelMap"][feed_num]
        if feed_name and feed_name in res["FeedNameFunnelMap"]:
            res["inputResult"] = res["FeedNameFunnelMap"][feed_name]
        return res

    gc = Client
    result_map = {
        "FeedNumFunnelMap": {},
        "FeedNameFunnelMap": {},
        "inputResult": [],
    }
    try:
        cfg_id = (
            getattr(settings, "Config_Sheet_ID", "")
            or os.getenv("CONFIG_SHEET_ID", "")
        ).strip()
        if not cfg_id:
            return result_map
        sh = gc.open_by_key(cfg_id)
        ws_titles = [w.title for w in sh.worksheets()]
        if "SR - Prompts" in ws_titles:
            sr_rows = sh.worksheet("SR - Prompts").get_all_values()
            num_map, name_map = _parse_sr_prompts_rows(sr_rows)
            result_map["FeedNumFunnelMap"] = num_map
            result_map["FeedNameFunnelMap"] = name_map
            _RUN_CACHE["feed_mappings"] = result_map
            if feed_num and feed_num in result_map["FeedNumFunnelMap"]:
                result_map["inputResult"] = result_map["FeedNumFunnelMap"][feed_num]
            elif feed_name and feed_name in result_map["FeedNameFunnelMap"]:
                result_map["inputResult"] = result_map["FeedNameFunnelMap"][feed_name]
            return result_map
    except Exception as e:
        logging.warning(f"Failed to load Feed mappings from 'Feed Check - Prompts': {e}")

    try:
        if not Config_Sheet_ID:
            return result_map
        sheet = open_sheet_with_fallback(gc, Config_Sheet_ID)
        worksheet = sheet.worksheet("Feed_Mapping_PF")

        last_row = len(worksheet.get_all_values())
        if last_row <= 3:
            return result_map

        feed_wise_database = worksheet.get(
            f"A4:{gspread.utils.rowcol_to_a1(last_row, worksheet.col_count)}"
        )

        feed_num_funnel_map = {}
        feed_name_funnel_map = {}

        for row in feed_wise_database:
            if len(row) < 3:
                continue

            if_col = str(row[0]).strip()
            sl_col = str(row[1]).strip()
            feed_col = str(row[2]).strip()
            number_key = f"{if_col}$${sl_col}"
            name_key = f"{if_col}$${feed_col}"

            if name_key not in feed_name_funnel_map:
                feed_name_funnel_map[name_key] = row
            if number_key not in feed_num_funnel_map:
                feed_num_funnel_map[number_key] = row

        result_map["FeedNumFunnelMap"] = feed_num_funnel_map
        result_map["FeedNameFunnelMap"] = feed_name_funnel_map

        if feed_num and feed_num in feed_num_funnel_map:
            result_map["inputResult"] = feed_num_funnel_map[feed_num]

        if feed_name and feed_name in feed_name_funnel_map:
            result_map["inputResult"] = feed_name_funnel_map[feed_name]
    except Exception as e:
        logging.warning(f"Failed to fetch feed mappings from Config_Sheet_ID ({Config_Sheet_ID}): {e}")

    return result_map


#********************************** Getting Config Sheet Data ************************************

def Utility_AI_Summery_Extraction(
    gc,
    Raw_Data,
    BasePromptForSummery,
    Gemini_Token=GEMINI_TOKEN
):

    # Getting configuration info
    config = Return_Basic_Config_Info(gc)
    Replacable_Char = config["Replacable_Charecter"]

    Summery_Extraction_Result = {
        "Summery_Result": "",
        "Base_Prompt": "",
        "Revised_Input": ""
    }

    try:
        # Replace Replacable Character
        inputData_Summery = Utility_Replace_Response(
            Raw_Data,
            BasePromptForSummery,
            Replacable_Char
        )

        Summery_Extraction_Result["Revised_Input"] = inputData_Summery
        Summery_Extraction_Result["Base_Prompt"] = BasePromptForSummery

        try:
            outputData_Summery = Gemini_API(inputData_Summery, Gemini_Token)
        except Exception as e:
            outputData_Summery = ""
            print("Inner Gemini API call failed:", e)

        if outputData_Summery:
            Summery_Extraction_Result["Summery_Result"] = outputData_Summery

        # Logging for debugging
        print("Config Summery - Revised Input -", inputData_Summery)
        print("Config Summery - Base Prompt -", BasePromptForSummery)
        print("Config Summery - Output -", outputData_Summery)

    except Exception as error:
        print("Issue is coming with this Summery result :-", error)

    return Summery_Extraction_Result


#**********************************  Config - Gemin IF prediction ************************************


def Utility_AI_IF_Prediction(gc, Domain_Summery, Replacable_Charecter=None, Base_Prompt_IF=None, Gemini_Token=GEMINI_TOKEN):

    # Get configuration if not passed explicitly
    if Replacable_Charecter is None or Base_Prompt_IF is None or Replacable_Charecter == "" or Base_Prompt_IF == "" :
        config = Return_Basic_Config_Info(gc)
        if Replacable_Charecter is None or Replacable_Charecter == "" :
            Replacable_Charecter = config['Replacable_Charecter']
        if Base_Prompt_IF is None or Base_Prompt_IF == "":
            Base_Prompt_IF = config['Basic_Prompt_IF_Predctn']

    sh = open_sheet_with_fallback(gc, CF_SHEET_ID)
    funnelDetails = sh.worksheet("Funnel_Details")
    funnelData = funnelDetails.get_all_values()[1:]  # Skip header row

    funnelNameMap = {"name": [], "id": []}
    funnelIdMap = {"name": [], "id": []}
    funnelNumMap = {"name": [], "id": []}

    for row in funnelData:
        name, fid, *_rest, num = row[0], row[1], *row[2:], row[8] if len(row) > 8 else ""

        if name not in funnelNameMap:
            funnelNameMap[name] = row
            funnelNameMap["name"].append(name)
            funnelNameMap["id"].append(fid)
        if fid not in funnelIdMap:
            funnelIdMap[fid] = row
            funnelIdMap["name"].append(name)
            funnelIdMap["id"].append(fid)
        if num not in funnelNumMap:
            funnelNumMap[num] = row
            funnelNumMap["name"].append(name)
            funnelNumMap["id"].append(fid)

    inputData_For_IF = Utility_Replace_Response(Domain_Summery, Base_Prompt_IF, Replacable_Charecter)

    try:
        outputData_IF = Gemini_API(inputData_For_IF, Gemini_Token)
        if not outputData_IF:
            return
    except Exception as e:
        logging.error(f"Issue is coming with this IF Prediction result: {e}")
        return

    outputData_IF = outputData_IF.strip()

    outputData_IF_Name = ""
    outputData_IF_ID = ""

    if outputData_IF in funnelNumMap:
        outputData_IF_Name = funnelNumMap[outputData_IF][0]
        outputData_IF_ID = funnelNumMap[outputData_IF][1]
    elif outputData_IF in funnelNameMap:
        outputData_IF_Name = funnelNameMap[outputData_IF][0]
        outputData_IF_ID = funnelNameMap[outputData_IF][1]
    elif outputData_IF in funnelIdMap:
        outputData_IF_Name = funnelIdMap[outputData_IF][0]
        outputData_IF_ID = funnelIdMap[outputData_IF][1]

    IF_Prediction_Result = {
        "IF_Result": outputData_IF,
        "Revised_Input": inputData_For_IF,
        "Base_Prompt": Base_Prompt_IF,
        "FinalIFName": outputData_IF_Name,
        "FinalIFID": outputData_IF_ID
    }

    # logging.info("Config IF Prediction - Input Data For IF - %s", inputData_For_IF)
    # logging.info("Config IF Prediction - Base Prompt For IF - %s", Base_Prompt_IF)
    # logging.info("Config IF Prediction - Output Result - %s", outputData_IF)
    # logging.info("Config IF Prediction - Funnel Name - %s", outputData_IF_Name)
    # logging.info("Config IF Prediction - Funnel ID - %s", outputData_IF_ID)

    return IF_Prediction_Result

#**********************************  Config - Gemin IF Validation ************************************


def Utility_AI_IF_Validtn_Prediction(
    gc,
    Domain_Summery,
    Replacable_Char=None,
    IF_Name_Output_Result="",
    IF_ID_Output_Result="",
    Gemini_Token=GEMINI_TOKEN
):
    # Default result object
    IF_Validtn_Prediction_Result = {
        "Validation_Result": "",
        "Base_Prompt_Validation": "",
        "Revised_Input_Validation": ""
    }

    # Configs
    basic_config = Return_Basic_Config_Info(gc)
    if Replacable_Char is None or Replacable_Char == "" :
        Replacable_Char = basic_config["Replacable_Charecter"]

    # Funnel Prompt Mappings
    ConfigFunnelPrompt = Return_Base_Prompt_FunnelWise(gc,IF_ID_Output_Result,IF_Name_Output_Result)
    ConfigFunnelIDPrompt = ConfigFunnelPrompt["FunnelIdPromptMap"]
    ConfigFunnelNamePrompt = ConfigFunnelPrompt["FunnelNamePromptMap"]

    basePromptFor_IF_Validation = ""
    inputData_For_IF_Validation = ""

    # print("IF_Name_Output_Result : ",IF_Name_Output_Result)

    # Decide prompt
    if IF_Name_Output_Result and IF_Name_Output_Result in ConfigFunnelNamePrompt:
        basePromptFor_IF_Validation = ConfigFunnelNamePrompt[IF_Name_Output_Result][4]
    elif IF_ID_Output_Result and IF_ID_Output_Result in ConfigFunnelIDPrompt:
        basePromptFor_IF_Validation = ConfigFunnelIDPrompt[IF_ID_Output_Result][4]

    # print("Base Prompt Validation : ",basePromptFor_IF_Validation)

    if basePromptFor_IF_Validation:
        IF_Validtn_Prediction_Result["Base_Prompt_Validation"] = basePromptFor_IF_Validation

        inputSumry_For_IF_Validation = Domain_Summery
        inputData_For_IF_Validation = Utility_Replace_Response(
            inputSumry_For_IF_Validation,
            basePromptFor_IF_Validation,
            Replacable_Char
        )
        IF_Validtn_Prediction_Result["Revised_Input_Validation"] = inputData_For_IF_Validation

        try:
            outputData_IF_Validation = Gemini_API(inputData_For_IF_Validation, Gemini_Token)
        except Exception as e:
            print("Issue is coming with this IF Prediction result :-", e)
            outputData_IF_Validation = ""

        IF_Validtn_Prediction_Result["Validation_Result"] = outputData_IF_Validation

    # Logging
    print("Config IF Validation - Base Prompt -", basePromptFor_IF_Validation)
    print("Config IF Validation - Input Data -", inputData_For_IF_Validation)
    print("Config IF Validation - Output -", IF_Validtn_Prediction_Result["Validation_Result"])

    return IF_Validtn_Prediction_Result


#**********************************  Config - Gemin Feed Prediction ************************************

def Utility_AI_Feed_Prediction(
    gc,
    Domain_Summery,
    Replacable_Char=None,
    IF_Name_Output_Result="",
    IF_ID_Output_Result="",
    Gemini_Token=GEMINI_TOKEN
):
    # Result template
    Feed_Prediction_Result = {
        "Feed_Result": "",
        "Revised_Input": "",
        "Base_Prompt": "",
        "FinalFeedName": "",
        "FinalFeedID": "",
        "FinalPubFunnelName": "",
        "FinalPubFunnelId": ""
    }

    # Configs
    basic_config = Return_Basic_Config_Info(gc)
    if Replacable_Char is None:
        Replacable_Char = basic_config["Replacable_Charecter"]

    ConfigFunnelPrompt = Return_Base_Prompt_FunnelWise(gc,IF_ID_Output_Result,IF_Name_Output_Result)
    ConfigFunnelIDPrompt = ConfigFunnelPrompt["FunnelIdPromptMap"]
    ConfigFunnelNamePrompt = ConfigFunnelPrompt["FunnelNamePromptMap"]

    ConfigFeedWiseFunnel = Return_Funnel_FeedWise(gc)
    ConfigFeedNumFunnelMap = ConfigFeedWiseFunnel["FeedNumFunnelMap"]
    ConfigFeedNameFunnelMap = ConfigFeedWiseFunnel["FeedNameFunnelMap"]

    # Determine base prompt
    basePromptFor_Feed = ""
    if IF_Name_Output_Result and IF_Name_Output_Result in ConfigFunnelNamePrompt:
        basePromptFor_Feed = ConfigFunnelNamePrompt[IF_Name_Output_Result][5]
    elif IF_ID_Output_Result and IF_ID_Output_Result in ConfigFunnelIDPrompt:
        basePromptFor_Feed = ConfigFunnelIDPrompt[IF_ID_Output_Result][5]

    # Prepare input and call Gemini
    inputSumry_For_Feed = Domain_Summery
    inputData_For_Feed = Utility_Replace_Response(inputSumry_For_Feed, basePromptFor_Feed, Replacable_Char)
    
    Feed_Prediction_Result["Revised_Input"] = inputData_For_Feed
    Feed_Prediction_Result["Base_Prompt"] = basePromptFor_Feed

    outputData_Feed = ""

    if basePromptFor_Feed:
        try:
            outputData_Feed = Gemini_API(inputData_For_Feed, Gemini_Token)

            if outputData_Feed :
                outputData_Feed = outputData_Feed.strip()
                Feed_Prediction_Result["Feed_Result"] = outputData_Feed 
        except Exception as e:
            print("Issue is coming with this IF Prediction result:", e)

    # Publish Funnel Info Mapping
    FinalFeedName = ""
    FinalFeedId = ""
    FinalPubFunnelName = ""
    FinalPubFunnelId = ""

    if outputData_Feed:
        outputData_Feed = outputData_Feed.strip()
        keyFeed = f"{IF_Name_Output_Result}$${outputData_Feed}"

        print("Key For Feed:", keyFeed)

        feed_data = ConfigFeedNameFunnelMap.get(keyFeed) or ConfigFeedNumFunnelMap.get(keyFeed)
        if feed_data:
            FinalFeedName = feed_data[2]
            FinalFeedId = feed_data[3]
            FinalPubFunnelName = feed_data[5]
            FinalPubFunnelId = feed_data[6]

        Feed_Prediction_Result.update({
            "FinalFeedName": FinalFeedName,
            "FinalFeedID": FinalFeedId,
            "FinalPubFunnelName": FinalPubFunnelName,
            "FinalPubFunnelId": FinalPubFunnelId
        })

    # Logging
    print("Config Feed Prediction - Revised Input:", inputData_For_Feed)
    print("Config Feed Prediction - Base Prompt:", basePromptFor_Feed)
    print("Config Feed Prediction - Output of Feed:", outputData_Feed)
    print("Config Feed Prediction - Feed Name:", FinalFeedName)
    print("Config Feed Prediction - Feed ID:", FinalFeedId)
    print("Config Feed Prediction - Publish Funnel Name:", FinalPubFunnelName)
    print("Config Feed Prediction - Publish Funnel ID:", FinalPubFunnelId)

    return Feed_Prediction_Result

#********************************** Domain Hashtag Addition **********************************************


def get_api_result(payload=None, api_url="https://platform.tracxn.com/api/2.2/domains", method='POST', token=None, max_retries=3):
    if method == '':
        method = 'POST'
    if payload is None:
        payload = {}
    if 'dataset' not in payload:
        payload['dataset'] = 'internal'

    for attempt in range(max_retries):
        if token and str(token).strip() and token != Tracxn_API_Token:
            tok = str(token).strip()
        elif 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
            tok = TRACXN_KEY_MANAGER.acquire_sync() if hasattr(TRACXN_KEY_MANAGER, "acquire_sync") else TRACXN_KEY_MANAGER.get_token()
        else:
            tok = token or Tracxn_API_Token

        if not tok:
            print("Please pass the Token as it is mandatory for this project")
            return {'error': 'Missing Tracxn token'}

        headers = {
            "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Domain Search/Ingestion | Discovery Engine 5",
            "accessToken": tok,
            "cache-control": "no-cache",
            "Content-Type": "application/json"
        }
        options = {
            'headers': headers,
            'allow_redirects': True
        }
        if 'blank' not in payload:
            options['json'] = payload

        try:
            if method.upper() == 'POST':
                response = requests.post(api_url, **options)
            elif method.upper() == 'PUT':
                response = requests.put(api_url, headers=headers, json=payload)
            else:
                raise ValueError("Invalid HTTP method. Use 'POST' or 'PUT'.")

            if response.status_code in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status_code)
                if attempt < max_retries - 1:
                    continue
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            status_code = getattr(getattr(e, 'response', None), 'status_code', None)
            if status_code in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, status_code)
                if attempt < max_retries - 1:
                    continue
            print(f"Error in getting API result (attempt {attempt+1}): {e}")
            if attempt == max_retries - 1:
                return {'error': str(e)}
    return {'error': 'Max retries exceeded'}


async def get_api_result_async(payload=None, api_url="https://platform.tracxn.com/api/2.2/domains", method='POST', token=None, session: aiohttp.ClientSession = None, max_retries: int = 3):
    if method == '':
        method = 'POST'
    if payload is None:
        payload = {}
    if 'dataset' not in payload:
        payload['dataset'] = 'internal'

    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True

    override_retries = _EXPLICIT_API_MAX_RETRIES.get()
    effective_retries = override_retries if override_retries is not None else max_retries
    force_explicit = _FORCE_EXPLICIT_TRACXN_TOKEN.get()

    try:
        for attempt in range(effective_retries):
            if force_explicit and token and str(token).strip():
                tok = str(token).strip()
            elif attempt > 0 and 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
                tok = await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else TRACXN_KEY_MANAGER.get_token()
            elif token and str(token).strip() and token != Tracxn_API_Token:
                tok = str(token).strip()
            elif 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
                tok = await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else TRACXN_KEY_MANAGER.get_token()
            else:
                tok = token or Tracxn_API_Token

            if not tok:
                print("Please pass the Token as it is mandatory for this project")
                return {'error': 'Missing Tracxn token'}

            headers = {
                "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Domain Search/Ingestion | Discovery Engine 5",
                "accessToken": tok,
                "cache-control": "no-cache",
                "Content-Type": "application/json"
            }

            try:
                if method.upper() == 'POST':
                    async with active_sess.post(api_url, json=payload, headers=headers) as response:
                        if response.status in (401, 403, 429, 502, 503, 504) and 'TRACXN_KEY_MANAGER' in globals():
                            TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
                            if attempt < max_retries - 1:
                                await asyncio.sleep(1.0 * (2 ** attempt))
                                continue
                        response.raise_for_status()
                        return await response.json()
                elif method.upper() == 'PUT':
                    async with active_sess.put(api_url, json=payload, headers=headers) as response:
                        if response.status in (401, 403, 429, 502, 503, 504) and 'TRACXN_KEY_MANAGER' in globals():
                            TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
                            if attempt < max_retries - 1:
                                await asyncio.sleep(1.0 * (2 ** attempt))
                                continue
                        response.raise_for_status()
                        return await response.json()
                else:
                    raise ValueError("Invalid HTTP method. Use 'POST' or 'PUT'.")
            except aiohttp.ClientResponseError as e:
                if e.status in (401, 403, 429, 502, 503, 504) and 'TRACXN_KEY_MANAGER' in globals():
                    TRACXN_KEY_MANAGER.handle_http_error(tok, e.status)
                    if attempt < max_retries - 1:
                        await asyncio.sleep(1.0 * (2 ** attempt))
                        continue
                print(f"Error in getting API result (attempt {attempt+1}): {e}")
                if attempt == max_retries - 1:
                    return {'error': str(e)}
            except aiohttp.ClientError as e:
                print(f"Network error in getting API result (attempt {attempt+1}): {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(1.0 * (2 ** attempt))
                    continue
                return {'error': str(e)}
        return {'error': 'Max retries exceeded'}
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass
    

#**************************** Tag Addition ***********************************

# @timeout(20)
def Domain_HashTag(domain, newtag='NO', token=None):
    payload = {"filter": {"domain": [domain]}, "dataset": "internal"}
    api_url = "https://platform.tracxn.com/api/2.2/domains"


    response = get_api_result(payload,api_url,'POST',token)


    if response and response.get("result") and response["result"][0] is not None:
        result = response["result"][0]

    else :
        print("Error Response in Company API : ",response)
        return 'NO'

    hastags = []
    msg = "-"
    dp = ''
    domainprofileid = ''

    try:
        domainprofileid = result["domainProfileId"]
    except KeyError:
        dp = 'NO'

    # print('New Tag : ', newtag)

    if dp == 'NO' or newtag == 'NO':
        return 'NO'

    # if result.get("keywords") and result["keywords"].get("hashTags"):
    if result.get('keywords') and result['keywords'].get('hashTags') is not None: 
        hastags = result['keywords']['hashTags']
    
    # print("HashTag Present : ",hastags)

    if newtag in hastags:
        return 'YES'
    elif newtag != 'NO' and newtag not in hastags:  
        hastags.append(newtag)   #hastags.append(newtag)   #[newtag]
        # print("Modified HashTag to Add : ",hastags)        
        Payload = {"id": domainprofileid, "name": domain, "domain": domain, "keywords": {"value": {"HASHTAGS": hastags}}, "dataset": "internal"}
        API_URL = f"https://platform.tracxn.com/data/entities/2.0/domain-profile?domain={domain}&tab=COMPANY_PROFILE"
#         print(API_URL)

        writestatus = get_api_result(Payload,API_URL,'PUT',token)

#         print('Tag writestatus', writestatus)

        if "errorCode" in writestatus and writestatus["errorCode"] is not None and writestatus["errorCode"] != 400000000 and writestatus["message"] is not None:
            return 'NO'
        else:
            return 'YES'

async def _is_virtual_domain_profile(
    domain: str,
    domain_profile_id: str,
    *,
    session: Optional[aiohttp.ClientSession] = None,
    token: Optional[str] = None,
) -> bool:
    """Return True if the Tracxn record for `domain_profile_id` is a Virtual Domain (`.vdtrxn`)."""
    dp_clean = safe_str(domain_profile_id).strip()
    dom_norm = safe_str(domain).strip().lower()
    if dom_norm.endswith(".vdtrxn"):
        return True
    if not dp_clean:
        return False
    tok = await _resolve_tracxn_async_token(token)
    if not tok:
        return False
    try:
        resp = await get_api_result_async(
            {"filter": {"id": [dp_clean]}, "dataset": "internal", "from": 0, "size": 1},
            "https://platform.tracxn.com/api/2.2/domains",
            "POST",
            tok,
            session=session,
        )
        recs = (resp or {}).get("result") or []
        if not recs or not isinstance(recs[0], dict):
            return False
        rec = recs[0]
        rec_dom = safe_str(rec.get("domain")).strip().lower()
        return bool(rec.get("isVirtualDomain")) or rec_dom.endswith(".vdtrxn")
    except Exception:
        return False


async def _resolve_scrape_domain_for_row(
    domain: str,
    domain_profile_id: str = "",
    *,
    session: Optional[aiohttp.ClientSession] = None,
    token: Optional[str] = None,
) -> str:
    """
    For `.vdtrxn` virtual domains, look up and clean the associated real URL (host-only)
    from Tracxn so scraping and curation run against that domain instead of `.vdtrxn`.
    Returns non-`.vdtrxn` domains unchanged.
    """
    dom_clean = safe_str(domain).strip()
    if not dom_clean.lower().endswith(".vdtrxn"):
        return dom_clean
    if session is None:
        return dom_clean
    try:
        from common.domain_creator import resolve_virtual_domain_target_domain_async
        tok = await _resolve_tracxn_async_token(token)
        km = globals().get("TRACXN_KEY_MANAGER")
        target = await resolve_virtual_domain_target_domain_async(
            dom_clean,
            domain_profile_id=safe_str(domain_profile_id).strip(),
            session=session,
            token=tok,
            key_manager=km,
        )
        return target or dom_clean
    except Exception:
        return dom_clean


async def resolve_missing_domain_profile_ids_before_run(
    client_or_agc: Any,
    sheet_id: str,
    sheet_name: str,
    pf_data: List[List[Any]],
    *,
    start_row_num: int = 3,
) -> Dict[str, Any]:
    """
    Create/resolve missing Tracxn Domain Profile IDs (Col C) directly on Main Console
    rows before scraping, curation, or domain-type/funnel processing runs.
    """
    from common.domain_creator import (
        ALREADY_PUBLISHED_SINGLE_DOT,
        ensure_domains_on_tracxn_async,
        is_valid_domain_profile_id,
        normalize_domain,
    )

    terminal_skips = {
        "PUBLISHED",
        "READY TO PUB",
        "REJECTED",
        "PARENT DOMAIN EXISTS",
        ALREADY_PUBLISHED_SINGLE_DOT.upper(),
        "INVALID DOMAIN",
    }
    pending_indices: Dict[str, List[int]] = {}
    for idx, row in enumerate(pf_data):
        if not row or len(row) <= 1:
            continue
        dom_raw = safe_str(row[1]).strip().lower()
        dp_id = safe_str(row[2] if len(row) > 2 else "").strip()
        pub_st = safe_str(row[35] if len(row) > 35 else "").strip().upper()
        if not dom_raw or is_valid_domain_profile_id(dp_id) or pub_st in terminal_skips:
            continue
        pending_indices.setdefault(dom_raw, []).append(idx)

    if not pending_indices:
        return {"resolved_count": 0, "parent_excluded": set(), "invalid_or_failed": set()}

    km = globals().get("TRACXN_KEY_MANAGER")
    res_map = await ensure_domains_on_tracxn_async(list(pending_indices.keys()), key_manager=km)

    updates: List[Dict[str, Any]] = []
    resolved_count = 0
    parent_excluded: set = set()
    invalid_or_failed: set = set()

    for dom_raw, idxs in pending_indices.items():
        norm_k = normalize_domain(dom_raw) or dom_raw
        info = res_map.get(norm_k) or res_map.get(dom_raw) or {}
        st = str(info.get("status") or "")
        new_dp = str(info.get("domain_profile_id") or "").strip()

        for idx in idxs:
            row_ref = pf_data[idx]
            if len(row_ref) < 38:
                row_ref.extend([""] * (38 - len(row_ref)))
            r_num = start_row_num + idx

            if norm_k and norm_k != dom_raw and st != "invalid":
                row_ref[1] = norm_k
                updates.append({"range": f"B{r_num}", "values": [[norm_k]]})

            if st == "parent_domain_exists":
                row_ref[35] = ALREADY_PUBLISHED_SINGLE_DOT
                parent_excluded.add(dom_raw)
                updates.append({"range": f"AJ{r_num}", "values": [[ALREADY_PUBLISHED_SINGLE_DOT]]})
            elif not new_dp:
                if st == "invalid":
                    row_ref[35] = "Invalid Domain"
                    updates.append({"range": f"AJ{r_num}", "values": [["Invalid Domain"]]})
                invalid_or_failed.add(dom_raw)
            else:
                link = f"https://platform.tracxn.com/e/company/companyprofile/{new_dp}/"
                row_ref[2] = new_dp
                row_ref[3] = link
                resolved_count += 1
                updates.append({"range": f"C{r_num}:D{r_num}", "values": [[new_dp, link]]})

    if updates and client_or_agc is not None and sheet_id:
        try:
            agc = await _resolve_async_agc(client_or_agc)
            sh_main = await agc.open_by_key(sheet_id)
            ws_main = await sh_main.worksheet(sheet_name)
            await ws_main.batch_update(updates, value_input_option="USER_ENTERED")
        except Exception as w_err:
            logging.warning(f"Console missing-DP backfill warning: {w_err}")

    logging.info(
        f"🆕 [Missing DP Pre-Check] Resolved/created {resolved_count} row(s), "
        f"excluded {len(parent_excluded)} parent-domain subdomain(s), failed/invalid {len(invalid_or_failed)}."
    )
    return {
        "resolved_count": resolved_count,
        "parent_excluded": parent_excluded,
        "invalid_or_failed": invalid_or_failed,
    }


async def Domain_HashTag_async(
    domain,
    newtag='NO',
    token=None,
    session: aiohttp.ClientSession = None,
    domain_profile_id: str = "",
):
    payload = {"filter": {"domain": [domain]}, "dataset": "internal"}
    api_url = "https://platform.tracxn.com/api/2.2/domains"

    response = await get_api_result_async(payload, api_url, 'POST', token, session=session)
    recs = (response or {}).get("result") or []
    if (not recs or recs[0] is None) and safe_str(domain_profile_id).strip():
        response = await get_api_result_async(
            {"filter": {"id": [safe_str(domain_profile_id).strip()]}, "dataset": "internal"},
            api_url,
            'POST',
            token,
            session=session,
        )
        recs = (response or {}).get("result") or []

    if recs and recs[0] is not None:
        result = recs[0]
    else:
        print("Error Response in Company API: ", response)
        return 'NO'

    hashtags = []
    msg = "-"
    dp = ''
    domainprofileid = ''

    try:
        domainprofileid = result["domainProfileId"]
    except KeyError:
        dp = 'NO'

    if dp == 'NO' or newtag == 'NO':
        return 'NO'

    if result.get('keywords') and result['keywords'].get('hashTags') is not None:
        hashtags = result['keywords']['hashTags']

    if isinstance(newtag, (list, tuple, set)):
        tags_to_add = [str(t).strip() for t in newtag if str(t).strip() and str(t).strip() != 'NO']
    else:
        tags_to_add = [str(newtag).strip()] if newtag and str(newtag).strip() != 'NO' else []

    if not tags_to_add:
        return 'NO'

    needed = [t for t in tags_to_add if t not in hashtags]
    if not needed:
        return 'YES'

    hashtags.extend(needed)
    rec_dom = safe_str(result.get("domain") or domain).strip() or domain
    is_vd = bool(result.get("isVirtualDomain")) or rec_dom.lower().endswith(".vdtrxn")
    if is_vd:
        Payload = {"id": domainprofileid, "keywords": {"value": {"HASHTAGS": hashtags}}, "dataset": "internal"}
    else:
        Payload = {"id": domainprofileid, "name": domain, "domain": domain, "keywords": {"value": {"HASHTAGS": hashtags}}, "dataset": "internal"}
    API_URL = f"https://platform.tracxn.com/data/entities/2.0/domain-profile?domain={rec_dom}&tab=COMPANY_PROFILE"

    writestatus = await get_api_result_async(Payload, API_URL, 'PUT', token, session=session)

    if "errorCode" in writestatus and writestatus["errorCode"] is not None and writestatus["errorCode"] != 400000000 and writestatus["message"] is not None:
        return 'NO'
    else:
        return 'YES'


def _get_all_available_tracxn_tokens(preferred_token: Optional[str] = None) -> List[str]:
    """Collects all unique valid Tracxn tokens across configured key managers/env."""
    seen = set()
    ordered: List[str] = []

    def _add(tok: Any):
        s = str(tok).strip() if tok else ""
        if s and s != "NO" and s not in seen:
            seen.add(s)
            ordered.append(s)

    if preferred_token:
        _add(preferred_token)

    km = globals().get("TRACXN_KEY_MANAGER")
    if km is not None and hasattr(km, "tokens"):
        try:
            tok_list = list(km.tokens or [])
        except Exception:
            tok_list = []
        for t in tok_list:
            _add(t)

    tc = globals().get("TRACXN_CLIENT")
    if tc is not None:
        rot = getattr(tc, "token_rotator", None)
        if rot is not None and hasattr(rot, "tokens"):
            try:
                for t in list(rot.tokens or []):
                    _add(t)
            except Exception:
                pass
        if getattr(tc, "token", None):
            _add(tc.token)

    # Fall back to env/default tokens ONLY if no active tokens came from KeyManager/Client
    # (prevents resurrecting expired 401/403 tokens that TracxnKeyManager already deactivated).
    if not ordered or (len(ordered) == 1 and preferred_token and ordered[0] == str(preferred_token).strip()):
        env_multi = os.getenv("TRACXN_API_TOKENS", "")
        if env_multi:
            for t in env_multi.split(","):
                _add(t)
        _add(os.getenv("TRACXN_API_TOKEN", ""))
        _add(globals().get("Tracxn_API_Token"))
    return ordered


async def ensure_domain_hashtags_with_retry(
    domain: str,
    newtag,
    token: Optional[str] = None,
    session: aiohttp.ClientSession = None,
    delay_sec: float = 0.25,
    domain_profile_id: str = "",
) -> str:
    """
    Retries adding hashtag(s) until 'YES', cycling through every available Tracxn token
    at least once (and at least 3 total attempts if fewer than 3 tokens are configured).
    """
    if not domain or not newtag or newtag == "NO":
        return "NO"

    tokens = _get_all_available_tracxn_tokens(preferred_token=token)
    if not tokens:
        tokens = [token] if token else [None]

    attempts = list(tokens)
    while len(attempts) < max(len(tokens), 3):
        attempts.extend(tokens)
    attempts = attempts[:max(len(tokens), 3)]

    tok_flag = _FORCE_EXPLICIT_TRACXN_TOKEN.set(True)
    retry_flag = _EXPLICIT_API_MAX_RETRIES.set(1)
    try:
        for idx, tok in enumerate(attempts):
            if os.path.exists(STOP_FILE):
                break
            try:
                res = await Domain_HashTag_async(
                    domain, newtag, token=tok, session=session, domain_profile_id=domain_profile_id
                )
                if str(res).strip().upper() in ("YES", "TRUE"):
                    return "YES"
            except Exception as err:
                logging.warning(f"Hashtag retry {idx + 1}/{len(attempts)} failed for {domain} ({newtag}): {err}")
            if idx < len(attempts) - 1 and delay_sec > 0:
                await asyncio.sleep(delay_sec)
        return "NO"
    finally:
        _FORCE_EXPLICIT_TRACXN_TOKEN.reset(tok_flag)
        _EXPLICIT_API_MAX_RETRIES.reset(retry_flag)


async def sync_post_movement_hashtags_async(
    domain: str,
    cf_if_status: str,
    if_pf_status: str,
    tag_status_if: str,
    tag_status_pf: str,
    tag_status_discovery: str,
    *,
    industry_funnel_id: str = "",
    output_data_if: str = "",
    token: Optional[str] = None,
    session: aiohttp.ClientSession = None,
    is_moved: Optional[bool] = None,
    domain_profile_id: str = "",
) -> Tuple[str, str, str, str]:
    """
    Post-movement hashtag synchronization & retry helper:
      1. CF->IF == 'DONE' (moved to Industry Funnel) -> add bu_llm_industry_prediction (Col BB).
      2. IF->PF == 'DONE' -> add bu_llm_feed_prediction (Col BC).
      3. BOTH CF->IF == 'DONE' and IF->PF == 'DONE' -> add bu_llm_discovery_processing and Col BE='yes', else 'no'/''.
    Returns (tag_status_if, tag_status_pf, tag_status_discovery, discovery_bq).
    """
    valid_movement_terminals = {
        "DONE", "YES", "TRUE", "MOVED", "MOVED_OUT",
        "SNOOZED", "MARKED_IRRELEVANT", "MARKED_FOR_LATER", "ESCALATED", "SKIPPED_UNASSIGNABLE"
    }
    cf_up = safe_str(cf_if_status).strip().upper()
    pf_up = safe_str(if_pf_status).strip().upper()
    ind_id = safe_str(industry_funnel_id).strip()
    if_val = safe_str(output_data_if).strip().upper()

    is_non_if_terminal = (
        cf_up in ("MARKED_IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED_FOR_LATER", "SKIPPED_UNASSIGNABLE")
        or (
            not ind_id
            and (
                any(term in if_val for term in ("22", "23", "IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED"))
                or not if_val
            )
        )
    )
    cf_moved_to_if = (cf_up in ("DONE", "YES")) and not is_non_if_terminal
    pf_moved_done = (pf_up in ("DONE", "YES"))
    both_done = cf_moved_to_if and pf_moved_done

    tag_name_if = "bu_llm_industry_prediction"
    tag_name_pf = "bu_llm_feed_prediction"

    cur_tag_if = safe_str(tag_status_if).strip()
    cur_tag_pf = safe_str(tag_status_pf).strip()
    cur_tag_disc = safe_str(tag_status_discovery).strip()

    if cf_moved_to_if and cur_tag_if.upper() not in ("YES", "TRUE"):
        cur_tag_if = await ensure_domain_hashtags_with_retry(
            domain, tag_name_if, token=token, session=session, domain_profile_id=domain_profile_id
        )

    need_pf = pf_moved_done and (cur_tag_pf.upper() not in ("YES", "TRUE"))
    need_disc = both_done and (cur_tag_disc.upper() not in ("YES", "TRUE"))

    if need_pf and need_disc:
        batch_res = await ensure_domain_hashtags_with_retry(
            domain, [tag_name_pf, Discovery_Processing_TAG_NAME], token=token, session=session, domain_profile_id=domain_profile_id
        )
        cur_tag_pf = batch_res
        cur_tag_disc = batch_res
    else:
        if need_pf:
            cur_tag_pf = await ensure_domain_hashtags_with_retry(
                domain, tag_name_pf, token=token, session=session, domain_profile_id=domain_profile_id
            )
        if need_disc:
            cur_tag_disc = await ensure_domain_hashtags_with_retry(
                domain, Discovery_Processing_TAG_NAME, token=token, session=session, domain_profile_id=domain_profile_id
            )

    if both_done:
        discovery_bq = "yes" if safe_str(cur_tag_disc).strip().upper() in ("YES", "TRUE") else "no"
    else:
        cur_tag_disc = ""
        moved_any = is_moved if is_moved is not None else (
            cf_up in valid_movement_terminals or pf_up in valid_movement_terminals
        )
        discovery_bq = "no" if moved_any else ""

    return cur_tag_if, cur_tag_pf, cur_tag_disc, discovery_bq


def _format_added_hashtags_col(
    tag_status_if: Any = "",
    tag_status_pf: Any = "",
    tag_status_discovery: Any = "",
    discovery_bq: Any = "",
) -> str:
    """Format Col Z ('Hashtags Added') with added Tracxn hashtag names or 'No'."""
    tags: List[str] = []

    def _collect_explicit(raw: Any) -> None:
        for tok in str(raw or "").split(","):
            t = tok.strip()
            if t.lower().startswith("bu_"):
                tags.append(t)

    _collect_explicit(tag_status_if)
    _collect_explicit(tag_status_pf)
    _collect_explicit(tag_status_discovery)

    if_up = safe_str(tag_status_if).strip().upper()
    pf_up = safe_str(tag_status_pf).strip().upper()
    disc_up = safe_str(tag_status_discovery).strip().upper()
    bq_up = safe_str(discovery_bq).strip().upper()
    if if_up in ("YES", "TRUE"):
        tags.append("bu_llm_industry_prediction")
    if pf_up in ("YES", "TRUE"):
        tags.append("bu_llm_feed_prediction")
    if disc_up in ("YES", "TRUE") or bq_up in ("YES", "TRUE"):
        tags.append(Discovery_Processing_TAG_NAME)
    deduped = list(dict.fromkeys(tags))
    return ", ".join(deduped) if deduped else "No"


#**************************** Tag Remove ***********************************

async def Domain_HashTag_Remove_async(domain, remove_tag='NO', token=None, session: aiohttp.ClientSession = None):
    payload = {"filter": {"domain": [domain]}, "dataset": "internal"}
    api_url = "https://platform.tracxn.com/api/2.2/domains"

    response = await get_api_result_async(payload, api_url, 'POST', token, session=session)

    if response and response.get("result") and response["result"][0] is not None:
        result = response["result"][0]
    else:
        print("? Error in company API response: ", response)
        return 'NO'

    hashtags = []
    dp = ''
    domain_profile_id = ''

    try:
        domain_profile_id = result["domainProfileId"]
    except KeyError:
        dp = 'NO'

    if dp == 'NO' or remove_tag == 'NO':
        return 'NO'

    if result.get('keywords') and result['keywords'].get('hashTags'):
        hashtags = result['keywords']['hashTags']

    print("? Current hashtags:", hashtags)

    if remove_tag in hashtags:
        new_hashtags = [h for h in hashtags if h != remove_tag]
        print("? New hashtags after removal:", new_hashtags)

        update_payload = {
            "id": domain_profile_id,
            "keywords": {"value": {"HASHTAGS": new_hashtags}},
            "dataset": "internal"
        }

        update_url = f"https://platform.tracxn.com/data/entities/2.0/domain-profile?domain={domain}&tab=COMPANY_PROFILE"
        write_status = await get_api_result_async(update_payload, update_url, 'PUT', token, session=session)

        if (
            "errorCode" in write_status and write_status["errorCode"] is not None
            and write_status["errorCode"] != 400000000
            and write_status.get("message") is not None
        ):
            return 'NO'
        else:
            return 'YES'
    else:
        print("?? Remove tag not found in hashtags.")
        return 'YES'



#*****************************************************************************
#************************** Movement - Domain Moving ***************************
#*****************************************************************************


# ******************************* Funnel Movement - Caller  **********************************

def _resolve_tracxn_sync_token(token=None) -> str:
    if token and str(token).strip() and token != Tracxn_API_Token:
        return str(token).strip()
    if 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
        return TRACXN_KEY_MANAGER.acquire_sync() if hasattr(TRACXN_KEY_MANAGER, "acquire_sync") else TRACXN_KEY_MANAGER.get_token()
    return token or Tracxn_API_Token

async def _resolve_tracxn_async_token(token=None) -> str:
    if token and str(token).strip() and token != Tracxn_API_Token:
        return str(token).strip()
    if 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
        return await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else TRACXN_KEY_MANAGER.get_token()
    return token or Tracxn_API_Token

def WriteAPI_Domain_Funnel(domainProfileId, source_funnelID, filterGroupId, filterId, dest_Funnel, status, comments, token=None, is_pf_move: bool = False):
    effective_source_funnel = str(source_funnelID or "").strip()
    if not effective_source_funnel or effective_source_funnel == "-":
        effective_source_funnel = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None else "5dc559138787070a80be21ba"
    if not domainProfileId or not effective_source_funnel or not dest_Funnel or not status:
        return 'FALSE'
    tok = _resolve_tracxn_sync_token(token)
    ret = 'NO'
    if status in ('SNOOZED', 'MARKED_IRRELEVANT', 'MARKED_FOR_LATER', 'ESCALATED'):
        Domain_Funnel_Assign(domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, tok)
        time.sleep(0.5)
        ret = Change_Domain_Funnel_Status(domainProfileId, effective_source_funnel, filterGroupId, filterId, status, comments, tok)
    elif status == 'MOVED_OUT':
        Domain_Funnel_Assign(domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, tok)
        time.sleep(0.5)
        ret = Change_Domain_Funnel_Moved_Out(domainProfileId, effective_source_funnel, filterGroupId, filterId, dest_Funnel, comments, tok)
    return 'TRUE' if ret == 'YES' else 'FALSE'

async def WriteAPI_Domain_Funnel_async(domainProfileId, source_funnelID, filterGroupId, filterId, dest_Funnel, status, comments, token=None, session: aiohttp.ClientSession = None, is_pf_move: bool = False, snooze_days: str = "30"):
    cf_central_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None else "5dc559138787070a80be21ba"
    effective_source_funnel = str(source_funnelID or "").strip()
    if not effective_source_funnel or effective_source_funnel == "-":
        effective_source_funnel = cf_central_fid

    if not domainProfileId or not effective_source_funnel or not dest_Funnel or not status:
        return 'FALSE'

    # Auto-detect IF -> PF movement: source is not Central Funnel and filter details are None
    if not is_pf_move and (filterGroupId is None and filterId is None and effective_source_funnel != cf_central_fid and dest_Funnel != cf_central_fid):
        is_pf_move = True

    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True

    try:
        tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
        if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
            # Bind single user token across all actions for this domain to preserve assignment identity
            tok = await TRACXN_CLIENT._acquire_token(tok)
            if status == 'MOVED_OUT':
                # Pre-move to Central Funnel is ONLY required for external/Backlog batches moving to an Industry Funnel.
                # It MUST NEVER run for IF -> PF movements (which move directly from IF to PF without touching CF).
                if not is_pf_move and effective_source_funnel != cf_central_fid and dest_Funnel != cf_central_fid:
                    pre_move_res = await TRACXN_CLIENT.ensure_domain_in_central_funnel_async(
                        active_sess, domainProfileId, current_funnel_id=effective_source_funnel,
                        filter_group_id=filterGroupId, filter_id=filterId, comments="Pre-move to Central Funnel", token=tok
                    )
                    if pre_move_res in ("YES", "ALREADY_MOVED"):
                        effective_source_funnel = cf_central_fid

                # Safely unsnoozes (if snoozed), force-assigns, and moves under the SAME user token
                move_res = await TRACXN_CLIENT.unsnooze_and_move_domain(
                    active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, dest_Funnel, comments, token=tok, is_snoozed=True
                )
                if move_res in ("YES", "ALREADY_MOVED"):
                    return 'TRUE'

                # If movement failed due to domain outside CF on a CF->IF move, attempt CF pre-placement recovery
                if not is_pf_move and move_res in ("UNASSIGNABLE", "NO") and effective_source_funnel == cf_central_fid and dest_Funnel != cf_central_fid:
                    logging.info(f"Move from CF to {dest_Funnel} failed for {domainProfileId} ({move_res}). Attempting CF pre-placement recovery...")
                    pre_cf_res = await TRACXN_CLIENT.ensure_domain_in_central_funnel_async(
                        active_sess, domainProfileId, current_funnel_id=None,
                        filter_group_id=filterGroupId, filter_id=filterId, comments="Recovery pre-move to Central Funnel", token=tok
                    )
                    if pre_cf_res in ("YES", "ALREADY_MOVED"):
                        retry_res = await TRACXN_CLIENT.unsnooze_and_move_domain(
                            active_sess, domainProfileId, cf_central_fid, filterGroupId, filterId, dest_Funnel, comments, token=tok, is_snoozed=True
                        )
                        if retry_res in ("YES", "ALREADY_MOVED"):
                            return 'TRUE'

                if move_res == "UNASSIGNABLE":
                    return 'SKIPPED_UNASSIGNABLE'
                return 'FALSE'
            else:
                assign_res = await TRACXN_CLIENT.force_assign_domain(
                    active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, token=tok
                )
                if status == 'SNOOZED' and effective_source_funnel == cf_central_fid and assign_res in ("UNASSIGNABLE", "NO"):
                    pre_cf_res = await TRACXN_CLIENT.ensure_domain_in_central_funnel_async(
                        active_sess, domainProfileId, current_funnel_id=None,
                        filter_group_id=filterGroupId, filter_id=filterId, comments=comments or "Pre-move to Central Funnel", token=tok
                    )
                    if pre_cf_res in ("YES", "ALREADY_MOVED"):
                        assign_res = await TRACXN_CLIENT.force_assign_domain(
                            active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, token=tok
                        )
                if assign_res == "UNASSIGNABLE":
                    return 'SKIPPED_UNASSIGNABLE'
                ret = "NO"
                if status == 'SNOOZED':
                    ret = await TRACXN_CLIENT.snooze_domain(
                        active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, snooze_days=str(snooze_days or "30"), token=tok
                    )
                elif status == 'ESCALATED':
                    ret = await TRACXN_CLIENT.escalate_domain(
                        active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, token=tok
                    )
                elif status == 'MARKED_FOR_LATER':
                    ret = await TRACXN_CLIENT.mark_domain_for_later(
                        active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, token=tok
                    )
                elif status == 'MARKED_IRRELEVANT':
                    ret = await TRACXN_CLIENT.mark_domain_irrelevant(
                        active_sess, domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, token=tok
                    )
                if ret == 'YES':
                    return 'TRUE'
                if ret == 'UNASSIGNABLE':
                    return 'SKIPPED_UNASSIGNABLE'
                return 'FALSE'
        else:
            await Domain_Funnel_Assign_async(domainProfileId, effective_source_funnel, filterGroupId, filterId, comments, tok, session=active_sess)
            await asyncio.sleep(0.5)
            if status in ('SNOOZED', 'MARKED_IRRELEVANT', 'MARKED_FOR_LATER', 'ESCALATED'):
                ret = await Change_Domain_Funnel_Status_async(domainProfileId, effective_source_funnel, filterGroupId, filterId, status, comments, tok, session=active_sess)
            elif status == 'MOVED_OUT':
                ret = await Change_Domain_Funnel_Moved_Out_async(domainProfileId, effective_source_funnel, filterGroupId, filterId, dest_Funnel, comments, tok, session=active_sess)
            else:
                ret = "NO"
            return 'TRUE' if ret == 'YES' else 'FALSE'
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass


# ********************* Funnel Movement - Status Change call ****************************

def Change_Domain_Funnel_Status(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None):
    ret = "NO"
    tok = _resolve_tracxn_sync_token(token)
    if status == 'SNOOZED':
        ret = Domain_Snoozed(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, tok)
    elif status == 'MARKED_IRRELEVANT':
        ret = Domain_MARKED_IRRELEVANT(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, tok)
    elif status == "ESCALATED":
        ret = asyncio.run(Domain_ESCALATED_With_Tab_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, tok))
    elif status == "MARKED_FOR_LATER":
        ret = asyncio.run(Domain_MARKED_FOR_LATER_With_Tab_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, tok))
    return ret

async def Change_Domain_Funnel_Status_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None, session: aiohttp.ClientSession = None):
    ret = "NO"
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            if status == 'SNOOZED':
                ret = await TRACXN_CLIENT.snooze_domain(active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok)
            elif status == 'MARKED_IRRELEVANT':
                ret = await TRACXN_CLIENT.mark_domain_irrelevant(active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok)
            elif status == "ESCALATED":
                ret = await TRACXN_CLIENT.escalate_domain(active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok)
            elif status == "MARKED_FOR_LATER":
                ret = await TRACXN_CLIENT.mark_domain_for_later(active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok)
            return ret
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    if status == 'SNOOZED':
        ret = await Domain_Snoozed_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token, session=session)
    elif status == 'MARKED_IRRELEVANT':
        ret = await Domain_MARKED_IRRELEVANT_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token, session=session)
    elif status == "ESCALATED":
        ret = await Domain_ESCALATED_With_Tab_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token, session=session)
    elif status == "MARKED_FOR_LATER":
        ret = await Domain_MARKED_FOR_LATER_With_Tab_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token, session=session)
    return ret

# ************************* Funnel Movement - MOVED_OUT *************************

def Change_Domain_Funnel_Moved_Out(domainProfileId, currentfunnelID, filterGroupId, filterId, dest_Funnel, comments, token=None):
    tok = _resolve_tracxn_sync_token(token)
    url = "https://platform.tracxn.com/data/funnel-action/move"
    headers = {"accessToken": tok, "Content-Type": 'application/json', "X-Request-Source": 'vishnu.bhagirathan@tracxn.com | Python | Funnel Movement | Discovery Engine 5'}
    data = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "movedTo": [dest_Funnel],
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        }
    }
    time.sleep(1)
    response = requests.put(url, headers=headers, json=data)
    if response.status_code in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
        TRACXN_KEY_MANAGER.handle_http_error(tok, response.status_code)
    return "YES" if response.status_code == 200 else "NO"

async def Change_Domain_Funnel_Moved_Out_async(domainProfileId, currentfunnelID, filterGroupId, filterId, dest_Funnel, comments, token=None, session: aiohttp.ClientSession = None):
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            return await TRACXN_CLIENT.move_domain_funnel(
                active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, dest_Funnel, comments, token=tok
            )
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    tok = await _resolve_tracxn_async_token(token)
    url = "https://platform.tracxn.com/data/funnel-action/move"
    headers = {
        "accessToken": tok,
        "Content-Type": "application/json",
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Funnel Movement | Discovery Engine 5"
    }
    data = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "movedTo": [dest_Funnel],
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        }
    }
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True
    try:
        async with active_sess.put(url, headers=headers, json=data) as response:
            if response.status in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
            return "YES" if response.status == 200 else "NO"
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass


# ******************************* Funnel Movement - SNOOZED **********************************

def Domain_Snoozed(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None):
    tok = _resolve_tracxn_sync_token(token)
    headers = {"accessToken": tok, "Content-Type": "application/json"}
    url = "https://platform.tracxn.com/data/funnel-action/snooze"
    data = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        },
        "snoozeMethod": {
            "type": "period",
            "value": "30"
        }
    }
    response = requests.put(url, headers=headers, json=data)
    if response.status_code in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
        TRACXN_KEY_MANAGER.handle_http_error(tok, response.status_code)
    return "YES" if response.status_code == 200 else "NO"

async def Domain_Snoozed_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None, session: aiohttp.ClientSession = None):
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            return await TRACXN_CLIENT.snooze_domain(
                active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok
            )
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    tok = await _resolve_tracxn_async_token(token)
    headers = {"accessToken": tok, "Content-Type": "application/json"}
    url = "https://platform.tracxn.com/data/funnel-action/snooze"
    data = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        },
        "snoozeMethod": {
            "type": "period",
            "value": "30"
        }
    }
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True
    try:
        async with active_sess.put(url, headers=headers, json=data) as response:
            if response.status in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
            return "YES" if response.status == 200 else "NO"
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass


# *********************** Funnel Movement - ESCALATED *************************

async def Domain_ESCALATED_With_Tab_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None, session: aiohttp.ClientSession = None):
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            return await TRACXN_CLIENT.escalate_domain(
                active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok
            )
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    tok = await _resolve_tracxn_async_token(token)
    url = "https://platform.tracxn.com/data/funnel-action/escalate"
    payload = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {"source": "Write API", "sourceData": {}}
    }
    if filterGroupId:
        payload["sourceDetails"]["sourceData"] = {
            "view": "Card",
            "tab": "Funnel Filter Group",
            "tabData": {"id": filterGroupId}
        }
        if filterId:
            payload["sourceDetails"]["sourceData"]["tabData"]["funnelFilterId"] = filterId

    headers = {"accessToken": tok, "Content-Type": "application/json"}
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True
    try:
        async with active_sess.put(url, headers=headers, json=payload) as response:
            if response.status in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
            return "YES" if response.status == 200 else "NO"
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass


# ****************** Funnel Movement - MARKED_FOR_LATER *******************

async def Domain_MARKED_FOR_LATER_With_Tab_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None, session: aiohttp.ClientSession = None):
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            return await TRACXN_CLIENT.mark_domain_for_later(
                active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok
            )
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    tok = await _resolve_tracxn_async_token(token)
    url = "https://platform.tracxn.com/data/funnel-action/mark-for-later"
    payload = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {"source": "Write API", "sourceData": {}}
    }
    if filterGroupId:
        payload["sourceDetails"]["sourceData"] = {
            "view": "Card",
            "tab": "Funnel Filter Group",
            "tabData": {"id": filterGroupId}
        }
        if filterId:
            payload["sourceDetails"]["sourceData"]["tabData"]["funnelFilterId"] = filterId

    headers = {"accessToken": tok, "Content-Type": "application/json"}
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True
    try:
        async with active_sess.put(url, headers=headers, json=payload) as response:
            if response.status in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
            return "YES" if response.status == 200 else "NO"
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass


# *********************** Funnel Movement - MARKED_IRRELEVANT *****************

def Domain_MARKED_IRRELEVANT(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None):
    tok = _resolve_tracxn_sync_token(token)
    headers = {"accessToken": tok, "Content-Type": "application/json"}
    url = "https://platform.tracxn.com/data/funnel-action/mark-irrelevant"
    data = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        }
    }
    response = requests.put(url, headers=headers, json=data)
    if response.status_code in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
        TRACXN_KEY_MANAGER.handle_http_error(tok, response.status_code)
    return "YES" if response.status_code == 200 else "NO"

async def Domain_MARKED_IRRELEVANT_async(domainProfileId, currentfunnelID, filterGroupId, filterId, status, comments, token=None, session: aiohttp.ClientSession = None):
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            return await TRACXN_CLIENT.mark_domain_irrelevant(
                active_sess, domainProfileId, currentfunnelID, filterGroupId, filterId, comments, token=tok
            )
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    tok = await _resolve_tracxn_async_token(token)
    headers = {"accessToken": tok, "Content-Type": "application/json"}
    url = "https://platform.tracxn.com/data/funnel-action/mark-irrelevant"
    data = {
        "funnelId": currentfunnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        }
    }
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True
    try:
        async with active_sess.put(url, headers=headers, json=data) as response:
            if response.status in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
            return "YES" if response.status == 200 else "NO"
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass


# *******************************  Funnel Movement - Assign  **********************************

def Domain_Funnel_Assign(domainProfileId, funnelID, filterGroupId, filterId, comments, token=None):
    tok = _resolve_tracxn_sync_token(token)
    url = "https://platform.tracxn.com/data/funnel-action/force-assign"
    headers = {"accessToken": tok, "Content-Type": "application/json"}
    data = {
        "funnelId": funnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        }
    }
    time.sleep(1)
    response = requests.put(url, headers=headers, json=data)
    if response.status_code in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
        TRACXN_KEY_MANAGER.handle_http_error(tok, response.status_code)
    return "YES" if response.status_code == 200 else "NO"

async def Domain_Funnel_Assign_async(domainProfileId, funnelID, filterGroupId, filterId, comments, token=None, session: aiohttp.ClientSession = None):
    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True
        try:
            tok = str(token).strip() if (token and str(token).strip() and token != Tracxn_API_Token) else None
            return await TRACXN_CLIENT.force_assign_domain(
                active_sess, domainProfileId, funnelID, filterGroupId, filterId, comments, token=tok
            )
        finally:
            if close_sess:
                try:
                    await active_sess.close()
                except Exception:
                    pass

    tok = await _resolve_tracxn_async_token(token)
    url = "https://platform.tracxn.com/data/funnel-action/force-assign"
    headers = {"accessToken": tok, "Content-Type": "application/json"}
    data = {
        "funnelId": funnelID,
        "domainProfileId": domainProfileId,
        "comment": comments,
        "sourceDetails": {
            "source": "Write API",
            "sourceData": {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": filterGroupId,
                    "funnelFilterId": filterId
                }
            }
        }
    }
    await asyncio.sleep(1)
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True
    try:
        async with active_sess.put(url, headers=headers, json=data) as response:
            if response.status in (401, 403, 429) and 'TRACXN_KEY_MANAGER' in globals():
                TRACXN_KEY_MANAGER.handle_http_error(tok, response.status)
            return "YES" if response.status == 200 else "NO"
    finally:
        if close_sess:
            try:
                await active_sess.close()
            except Exception:
                pass





# ********************************** Data Pull - Config Sheet *******************************************************************

token = Tracxn_API_Token
comment = ""
sheet_data = []
funnel_data = []
basic_config = {"Replacable_Charecter": "[Domain_Extraction]", "Replacable_Charecter_Domain": "[Extract_Domain]", "Basic_Prompt_Summery": "", "Basic_Prompt_IF_Predctn": ""}
replacable_char = "[Domain_Extraction]"
replacable_char_Domain = "[Extract_Domain]"
summery_base_prompt = ""
if_pred_base_prompt = ""
if_pred_base_prompt_cache = ""
from common.industry_funnel_map import (
    build_default_funnel_maps,
    extract_classification_number_or_terminal,
    resolve_industry_funnel,
    resolve_industry_funnel_from_config,
)


def classify_terminal_if_action(output_data_if: Any) -> str:
    """Normalizes Gemini IF terminal outputs (22 / MARKED_IRRELEVANT, 23 / ESCALATED)."""
    s = safe_str(output_data_if).strip()
    if not s:
        return ""
    up = s.upper()
    if "MARKED_IRRELEVANT" in up or re.match(r"^22(?:[.:)\s-]|$)", up):
        return "MARKED_IRRELEVANT"
    if "ESCALATED" in up or re.match(r"^23(?:[.:)\s-]|$)", up):
        return "ESCALATED"
    return ""


def needs_manual_curation(
    *,
    tc_status: Any = "",
    raw_data: Any = "",
    summary_status: Any = "",
    sd_text: Any = "",
    ld_text: Any = "",
    output_data_if: Any = "",
    industry_funnel_id: Any = "",
    final_feed_id: Any = "",
    is_feed_rejected: bool = False,
    output_data_feed: Any = "",
    cf_if_status: Any = "",
    company_name: Any = "",
    fy: Any = "",
    address: Any = "",
    linkedin_url: Any = "",
    check_company_details: bool = False,
) -> bool:
    """Return True if automation failed any required prediction/extraction and needs manual curation."""
    if safe_str(tc_status).strip().upper() == "FAILED" or not safe_str(raw_data).strip():
        return True
    if safe_str(summary_status).strip().upper() != "SUCCESS" or not safe_str(sd_text).strip() or not safe_str(ld_text).strip():
        return True
    if classify_terminal_if_action(output_data_if) or not safe_str(industry_funnel_id).strip():
        return True
    if "ESCALATED" in safe_str(cf_if_status).strip().upper() or "ESCALATED" in safe_str(output_data_feed).strip().upper():
        return True
    if is_feed_rejected or not safe_str(final_feed_id).strip():
        return True
    if check_company_details:
        if not safe_str(company_name).strip():
            return True
        missing_secondary = sum(
            1 for v in (fy, address, linkedin_url) if not safe_str(v).strip()
        )
        if missing_secondary >= 2:
            return True
    return False


def _resolve_if_output_dynamically(
    raw_output: str,
    config_funnel_prompt=None,
    config_funnel_name_prompt=None,
    config_funnel_id_prompt=None,
    if_prompt_text: str = "",
):
    """
    Resolves Gemini IF output using live Config Sheet maps as the single source of truth.
    Only falls back to static defaults when no Config Sheet funnel maps are loaded at all.
    """
    merged_cfg = dict(config_funnel_prompt) if isinstance(config_funnel_prompt, dict) else {}
    if config_funnel_name_prompt and not merged_cfg.get("FunnelNamePromptMap"):
        merged_cfg["FunnelNamePromptMap"] = config_funnel_name_prompt
    if config_funnel_id_prompt and not merged_cfg.get("FunnelIdPromptMap"):
        merged_cfg["FunnelIdPromptMap"] = config_funnel_id_prompt

    has_live_cfg = bool(
        merged_cfg.get("FunnelNamePromptMap")
        or merged_cfg.get("FunnelIdPromptMap")
        or merged_cfg.get("FunnelNumPromptMap")
    )
    if has_live_cfg:
        return resolve_industry_funnel_from_config(
            raw_output,
            config_funnel_prompt=merged_cfg,
            if_pred_prompt=if_prompt_text or globals().get("if_pred_base_prompt", ""),
        )

    res_name, res_id = resolve_industry_funnel(raw_output)
    if res_name and res_id:
        return res_name, res_id
    if raw_output in funnel_num_map:
        return funnel_num_map[raw_output][0], funnel_num_map[raw_output][1]
    if raw_output in funnel_name_map:
        return funnel_name_map[raw_output][0], funnel_name_map[raw_output][1]
    if raw_output in funnel_id_map:
        return funnel_id_map[raw_output][0], funnel_id_map[raw_output][1]
    return "", ""


def _lookup_feed_mapping_row(
    if_name: str,
    feed_output: str,
    feed_num_map: dict,
    feed_name_map: dict,
):
    """Looks up the SR - Prompts / Feed_Mapping_PF row by $$ or :: key, case-insensitive name, or digit regex."""
    if not feed_output:
        return None
    if_clean = str(if_name or "").strip()
    feed_clean = str(feed_output).strip()
    if_low = if_clean.lower()
    feed_low = feed_clean.lower()

    if if_clean:
        for sep in ("$$", "::"):
            key_exact = f"{if_clean}{sep}{feed_clean}"
            if key_exact in feed_name_map:
                return feed_name_map[key_exact]
            if key_exact in feed_num_map:
                return feed_num_map[key_exact]
            key_low = f"{if_low}{sep}{feed_low}"
            if key_low in feed_name_map:
                return feed_name_map[key_low]
            if key_low in feed_num_map:
                return feed_num_map[key_low]
            for mapping in (feed_name_map, feed_num_map):
                for k, row in mapping.items():
                    if str(k).strip().lower() == key_low:
                        return row

        # Digit extraction fallback: prefer clean last-line / conclusion number over first digit in prose
        extracted_num = extract_classification_number_or_terminal(feed_clean)
        digit_candidates = []
        if extracted_num and extracted_num.isdigit():
            digit_candidates.append(extracted_num)
        all_digits = re.findall(r"\b(\d{1,3})\b", feed_clean)
        if all_digits:
            for d in (all_digits[-1], all_digits[0]):
                if d not in digit_candidates:
                    digit_candidates.append(d)
        for digit in digit_candidates:
            for sep in ("$$", "::"):
                for num_key in (f"{if_clean}{sep}{digit}", f"{if_low}{sep}{digit}"):
                    if num_key in feed_num_map:
                        return feed_num_map[num_key]
                    num_low = num_key.lower()
                    for k, row in feed_num_map.items():
                        if str(k).strip().lower() == num_low:
                            return row

    if feed_clean in feed_name_map:
        return feed_name_map[feed_clean]
    if feed_low in feed_name_map:
        return feed_name_map[feed_low]
    return None
funnel_name_map, funnel_id_map, funnel_num_map = build_default_funnel_maps()
config_funnel_prompt = {"FunnelIdPromptMap": {}, "FunnelNamePromptMap": {}, "Feed_cache_Id": {}, "Feed_cache_Info_API_Token": {}, "Feed_cache_Info_Model": {}, "Feed_cache_Info_Gen_Date": {}, "Feed_cache_Info_Final_Status": {}}
config_funnel_id_prompt = {}
config_funnel_name_prompt = {}
config_funnel_name_Feed_Cached_prompt = {}
config_funnel_name_Feed_Cached_API_Token = {}
config_funnel_name_Feed_Cached_Model = {}
config_funnel_name_Feed_Cached_Gen_Date = {}
config_funnel_name_Feed_Cached_Final_Status = {}
config_funnel_name_Validation_Cached_prompt = {}
config_feed_wise_funnel = {"FeedNumFunnelMap": {}, "FeedNameFunnelMap": {}}
config_feed_num_funnel_map = {}
config_feed_name_funnel_map = {}

try:
    client = get_gspread_client_General()
    load_or_refresh_run_config(client)
    token = Tracxn_API_Token
    comment = "OR Discovery Engine"

    basic_config = Return_Basic_Config_Info(client)
    replacable_char = basic_config["Replacable_Charecter"]
    replacable_char_Domain = basic_config["Replacable_Charecter_Domain"]
    summery_base_prompt = basic_config["Basic_Prompt_Summery"]
    if_pred_base_prompt = basic_config.get("Basic_Prompt_IF_Predctn", "")
    if_pred_base_prompt_cache = _RUN_CACHE.get("cache_id_IF_Prediction") or _load_local_gemini_cache_meta().get("cache_id", "")

    config_funnel_prompt = Return_Base_Prompt_FunnelWise(client)
    config_funnel_id_prompt = config_funnel_prompt["FunnelIdPromptMap"]
    config_funnel_name_prompt = config_funnel_prompt["FunnelNamePromptMap"]
    config_funnel_name_Feed_Cached_prompt = config_funnel_prompt["Feed_cache_Id"]
    config_funnel_name_Feed_Cached_API_Token = config_funnel_prompt["Feed_cache_Info_API_Token"]
    config_funnel_name_Feed_Cached_Model = config_funnel_prompt["Feed_cache_Info_Model"]
    config_funnel_name_Feed_Cached_Gen_Date = config_funnel_prompt["Feed_cache_Info_Gen_Date"]
    config_funnel_name_Feed_Cached_Final_Status = config_funnel_prompt["Feed_cache_Info_Final_Status"]
    config_funnel_name_Validation_Cached_prompt = config_funnel_prompt.get("Validation_cache_Id", {})

    config_feed_wise_funnel = Return_Funnel_FeedWise(client)
    config_feed_num_funnel_map = config_feed_wise_funnel["FeedNumFunnelMap"]
    config_feed_name_funnel_map = config_feed_wise_funnel["FeedNameFunnelMap"]
except Exception as _e:
    logging.info(f"Module-level sheet pre-fetch skipped (will load per-run): {_e}")



# ********************************** Model Engine Process -> Prediction + Movement ******************************************



async def Extract_AI_Engine_Output(
    row, raw_data_beat_soup, SHEET_ID, EXTRACTING_SHEET_NAME,
    cache_id_IF_Prediction, token_IF_Prediction, date_IF_Prediction, status_IF_Prediction, exp_date_IF_Prediction,
    config_funnel_prompt, config_funnel_id_prompt, config_funnel_name_prompt,
    config_funnel_name_Feed_Cached_prompt, config_funnel_name_Feed_Cached_API_Token,
    config_funnel_name_Feed_Cached_Model, config_funnel_name_Feed_Cached_Gen_Date,
    config_funnel_name_Feed_Cached_Final_Status, token_rotator,
    mode="full", session=None, precomputed_summary=None,
    token_rotator_if=None, skip_movement=False,
    token_rotator_feed=None
):

    start_time = datetime.datetime.now()
    today_date = datetime.datetime.now()

    final_map = {}
    all_output_data = [] #Accumulate all output data
    batch_output_data = [] #Accumulate all output data

    summary_input_Token = ""
    summary_thought_Token = ""
    summary_cache_Token = ""
    summary_output_Token = ""
    summary_total_Token = ""
    summary_llm_model = ""

    output_data_if_input_Token = ""
    output_data_if_thought_Token = ""
    output_data_if_cache_Token = ""
    output_data_if_output_Token = ""
    output_data_if_total_Token = ""
    output_data_if_llm_model = ""

    validation_if_input_Token = ""
    validation_if_thought_Token = ""
    validation_if_cache_Token = ""
    validation_if_output_Token = ""
    validation_if_total_Token = ""
    validation_if_llm_model = ""

    output_data_feed_input_Token = ""
    output_data_feed_thought_Token = ""
    output_data_feed_cache_Token = ""
    output_data_feed_output_Token = ""
    output_data_feed_total_Token = ""
    output_data_feed_llm_model = ""

    domain = safe_str(row[1] if len(row) > 1 else "").strip()
    domain_profile_id = safe_str(row[2] if len(row) > 2 else "").strip()
    filter_group_id = ""
    filter_id = ""
    crawl_status = safe_str(row[8] if len(row) > 8 else "").strip()

    base_prompt_for_summery = summery_base_prompt
    final_raw_data = safe_str(raw_data_beat_soup).strip()
    if (not final_raw_data or len(final_raw_data.strip()) < 50) and domain:
        _cache_rec = LOCAL_CACHE.get_record(domain) if "LOCAL_CACHE" in globals() else None
        _cached_html = safe_str(_cache_rec.get("scrappingBeautySoup", "") if isinstance(_cache_rec, dict) else "").strip()
        if len(_cached_html) >= 50:
            final_raw_data = _cached_html

    if len(final_raw_data) > 45000:
        final_raw_data = final_raw_data[:45000]

    # Apply dual-heuristic cleaning to strip markdown URL bloat, review carousels, cookie banners, and footers
    clean_prompt_data = clean_tc_markdown(final_raw_data) if final_raw_data else ""

    if not base_prompt_for_summery:
        base_prompt_for_summery = summery_base_prompt
    else:
        base_prompt_for_summery = summery_base_prompt

    input_data_summery = clean_prompt_data[:45000] if clean_prompt_data else final_raw_data
    output_data_summery = ""


    #Skip the Logic if domain is empty or finalRawData is empty or DONE
    # if not domain and len(row) >= 61 and row[61] == "DONE": # or not final_raw_data or row[61] == "DONE" or row[21] == "To be checked" or (row[44] and row[49]): #Check if domain exists or not,if not then skip to the next loop
    #     continue

    # logging.info(f"Started For :- {domain}")

    
    # ******************************* Gemini output for - Summery ***********************

    # Summary status: SUCCESS, NO_RAW_DATA, or FAILED (written to Col AN / 40)
    summary_status = ""

    def _has_sd_ld(txt: str) -> bool:
        return bool(txt and all(split_sd_ld(txt)))

    existing_summary = ""
    if len(row) > 13 and safe_str(row[12]).strip() and safe_str(row[13]).strip():
        existing_summary = f"SD: {safe_str(row[12]).strip()}\nLD: {safe_str(row[13]).strip()}"

    if precomputed_summary and _has_sd_ld(precomputed_summary):
        output_data_summery = precomputed_summary
        summary_status = "SUCCESS"
        logging.info(f"Using precomputed cycle SD/LD for {domain} (length {len(output_data_summery)}).")
    elif existing_summary and _has_sd_ld(existing_summary):
        output_data_summery = existing_summary
        summary_status = "SUCCESS"
        logging.info(f"Smart auto-resume: reusing existing SD/LD for {domain} (length {len(output_data_summery)})")
    elif not final_raw_data or len(final_raw_data.strip()) < 50 or final_raw_data.strip() == "['Website is not working.']":
        output_data_summery = ""
        summary_status = ""
        logging.info(f"No usable raw data for {domain}. Halting at Phase 1 (SD/LD not attempted).")
    elif is_nim_dead_domain(final_raw_data):
        output_data_summery = ""
        summary_status = "NO_CONTENT"
        logging.info(f"Dead domain content confirmed for {domain}. Marking summary status NO_CONTENT.")
    elif input_data_summery:
        raw_norm = (clean_prompt_data or final_raw_data).strip()
        raw_hash = hashlib.sha256(raw_norm.encode("utf-8")).hexdigest()
        cached_summary = get_cached_nim_summary(raw_hash)
        if cached_summary and _has_sd_ld(cached_summary):
            output_data_summery = cached_summary
            summary_status = "SUCCESS"
            logging.info(f"⚡ [SD/LD SHA-256 Hit] Reused cached SD/LD for {domain} (hash ...{raw_hash[-8:]}) in <1ms.")
        else:
            sd_ld_model = os.getenv("NVIDIA_SD_LD_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
            output_data_summery = ""
            try:
                output_data_summery = await Nvidia_API_ASYNC(
                    f"Domain: {domain}\n\nWebsite Content:\n{final_raw_data[:30000]}",
                    token_rotator=token_rotator,
                    max_attempts=4,
                    session=session,
                    system_instruction=base_prompt_for_summery,
                    max_tokens=int(os.getenv("NVIDIA_SD_LD_MAX_TOKENS", "8192") or 8192),
                    model=sd_ld_model,
                    enable_thinking=(os.getenv("NVIDIA_SD_LD_THINKING", "false").strip().lower() == "true"),
                    temperature=float(os.getenv("NVIDIA_SD_LD_TEMP") or os.getenv("NVIDIA_SD_LD_TEMPERATURE") or "0.0"),
                )
                if is_sdld_insufficient(output_data_summery):
                    logging.info(f"SD/LD abstained for {domain}: {str(output_data_summery).strip()[:120]}")
                    output_data_summery = ""
                    summary_status = "FAILED"
                elif not output_data_summery:
                    input_data_summery = Utility_Replace_Response(input_data_summery, base_prompt_for_summery, replacable_char)
                    input_data_summery = Utility_Replace_Response(domain, input_data_summery, replacable_char_Domain)
                    if not output_data_summery:
                        try:
                            gemini_res = await Gemini_API_ASYNC(input_data_summery, session=session)
                            if isinstance(gemini_res, dict):
                                summary_input_Token = gemini_res.get("input_Token", "")
                                summary_thought_Token = gemini_res.get("thinking_Token", "")
                                summary_cache_Token = gemini_res.get("cached_Token", "")
                                summary_output_Token = gemini_res.get("output_Token", "")
                                summary_total_Token = gemini_res.get("total_Token", "")
                                summary_llm_model = gemini_res.get("model", "")
                                output_data_summery = gemini_res.get("output", "")
                            else:
                                output_data_summery = ""
                        except Exception as e:
                            logging.error(f"Gemini API (Summary Fallback) failed: {e}")
                            output_data_summery = ""
                            summary_input_Token = ""
                            summary_thought_Token = ""
                            summary_cache_Token = ""
                            summary_output_Token = ""
                            summary_total_Token = ""
                            summary_llm_model = ""

            except Exception as error:
                logging.error(f"Issue during Summary extraction pipeline for domain {domain}: {error}")
                output_data_summery = ""

            if output_data_summery and output_data_summery.strip():
                summary_status = "SUCCESS"
                store_cached_nim_summary(raw_hash, output_data_summery)
            else:
                summary_status = "FAILED"

    if mode == "phase2":
        output_data = [
            final_raw_data, base_prompt_for_summery, summary_status, output_data_summery,
            "", "", "", "", "",
            "", "", "", "", "", "", "",
            "", "", "", "", "", "", "", "", "", "", "",
            summary_input_Token, summary_thought_Token, summary_cache_Token, summary_output_Token, summary_total_Token, summary_llm_model,
            *[""] * 18
        ]
        return output_data

    # logging.info("First Gemini Result Feed - ")# + output_data_summery)

# **************************************************************************************************************
# ************************************* Engine For CF >> IF >> PF **********************************************
# **************************************************************************************************************

    input_data_for_if = ""
    base_prompt_for_if = ""
    output_data_if = ""
    output_data_if_name = ""
    output_data_if_id = ""

    input_data_for_if_validation = ""
    input_sumry_for_if_validation = ""
    base_prompt_for_if_validation = ""
    output_data_if_validation = ""

    input_sumry_for_feed = ""
    base_prompt_for_feed = ""
    input_data_for_feed = ""
    output_data_feed = ""

    final_feed_name = ""
    final_feed_id = ""
    final_pub_funnel_name = ""
    final_pub_funnel_id = ""
    feed_check_result = ""
    is_feed_rejected = False
    last_attempt_used = 1

    col_u_init = safe_str(row[20] if len(row) > 20 else "").strip()
    col_u_is_no = col_u_init.lower().startswith("no")
    cache_rec_init = LOCAL_CACHE.get_record(domain) if "LOCAL_CACHE" in globals() and domain else None
    cached_attempts_init = 0
    if isinstance(cache_rec_init, dict):
        try:
            cached_attempts_init = int(safe_str(cache_rec_init.get("feed_verification_attempts") or "0") or 0)
        except ValueError:
            cached_attempts_init = 0
    prior_attempts = max(
        _extract_feed_attempt_count(col_u_init),
        cached_attempts_init if col_u_is_no else 0,
    )

    if EXTRACTING_SHEET_NAME != IF_EXTRACTING_SHEET_NAME:
        base_prompt_for_if = if_pred_base_prompt

        if col_u_is_no and prior_attempts >= _MAX_CURATION_ATTEMPTS:
            # Already exhausted all 5 curation attempts; preserve existing fields for manual curation
            output_data_if = safe_str(row[14] if len(row) > 14 else "").strip()
            output_data_if_name = safe_str(row[15] if len(row) > 15 else "").strip()
            output_data_if_id = safe_str(row[16] if len(row) > 16 else "").strip()
            if output_data_if and (not output_data_if_name or not output_data_if_id):
                res_name, res_id = _resolve_if_output_dynamically(
                    output_data_if,
                    config_funnel_prompt=config_funnel_prompt,
                    config_funnel_name_prompt=config_funnel_name_prompt,
                    config_funnel_id_prompt=config_funnel_id_prompt,
                    if_prompt_text=if_pred_base_prompt,
                )
                output_data_if_name = output_data_if_name or res_name
                output_data_if_id = output_data_if_id or res_id
            output_data_if_validation = "Yes"
            output_data_feed = safe_str(row[17] if len(row) > 17 else "").strip()
            final_feed_name = safe_str(row[18] if len(row) > 18 else "").strip()
            final_feed_id = safe_str(row[19] if len(row) > 19 else "").strip()
            final_pub_funnel_name = safe_str(row[21] if len(row) > 21 else "").strip()
            final_pub_funnel_id = safe_str(row[22] if len(row) > 22 else "").strip()
            if output_data_feed or final_feed_name:
                output_data_feed, r_fn, r_fid, r_pn, r_pid = _resolve_feed_mapping_tuple(
                    output_data_if_name, final_feed_name or output_data_feed
                )
                final_feed_name = final_feed_name or r_fn
                final_feed_id = r_fid or final_feed_id
                final_pub_funnel_name = final_pub_funnel_name or r_pn
                final_pub_funnel_id = final_pub_funnel_id or r_pid
            feed_check_result = (
                col_u_init
                if re.search(r"\[Attempts?:\s*\d+\s*/\s*\d+\]", col_u_init, re.IGNORECASE)
                else _format_exhausted_feed_verification(col_u_init, _MAX_CURATION_ATTEMPTS, _MAX_CURATION_ATTEMPTS)
            )
            is_feed_rejected = True
            last_attempt_used = prior_attempts
            logging.info(f"⏭️ Skipping curation retry for {domain}: already exhausted ({prior_attempts}/{_MAX_CURATION_ATTEMPTS}).")
        else:
            start_attempt = (prior_attempts + 1) if (col_u_is_no and prior_attempts >= 1) else 1
            rejected_history: List[Dict[str, str]] = []
            if start_attempt > 1:
                init_if_num = safe_str(row[14] if len(row) > 14 else "").strip()
                init_if_name = safe_str(row[15] if len(row) > 15 else "").strip()
                init_feed_num = safe_str(row[17] if len(row) > 17 else "").strip()
                init_feed_name = safe_str(row[18] if len(row) > 18 else "").strip()
                if init_feed_num and not init_feed_name and init_if_name:
                    _, init_feed_name, _, _, _ = _resolve_feed_mapping_tuple(init_if_name, init_feed_num)
                rejected_history.append({
                    "attempt": prior_attempts,
                    "if_num": init_if_num,
                    "if_name": init_if_name,
                    "feed_num": init_feed_num,
                    "feed_name": init_feed_name,
                    "reason": col_u_init,
                })

            max_curation_loop = (
                1
                if (mode in ("phase1", "phase2", "phase3") or not output_data_summery)
                else _MAX_CURATION_ATTEMPTS
            )
            env_if_temp = float(os.getenv("NVIDIA_IF_TEMP") or os.getenv("NVIDIA_IF_TEMPERATURE") or "0.0")
            env_feed_temp = float(os.getenv("NVIDIA_FEED_GENERATION_TEMP") or os.getenv("NVIDIA_FEED_GENERATION_TEMPERATURE") or "0.0")

            for attempt in range(start_attempt, max_curation_loop + 1):
                last_attempt_used = attempt
                attempt_temp = _CURATION_ATTEMPT_TEMPS[min(attempt - 1, len(_CURATION_ATTEMPT_TEMPS) - 1)]
                retry_feedback = _build_curation_retry_feedback(rejected_history) if attempt >= 2 else ""
                summary_for_attempt = (
                    f"{output_data_summery}\n\n{retry_feedback}"
                    if (retry_feedback and output_data_summery)
                    else output_data_summery
                )

                # Reset per-attempt outputs cleanly
                output_data_if = ""
                output_data_if_name = ""
                output_data_if_id = ""
                output_data_if_validation = "Yes"
                input_sumry_for_feed = ""
                base_prompt_for_feed = ""
                input_data_for_feed = ""
                output_data_feed = ""
                final_feed_name = ""
                final_feed_id = ""
                final_pub_funnel_name = ""
                final_pub_funnel_id = ""
                feed_check_result = ""
                is_feed_rejected = False

                # Step 1: Industry Funnel (IF) prediction (reuse row[14] only on fresh attempt 1)
                if attempt == 1 and not col_u_is_no and len(row) > 14 and safe_str(row[14]).strip():
                    output_data_if = safe_str(row[14]).strip()
                    if len(row) > 15 and safe_str(row[15]).strip():
                        output_data_if_name = safe_str(row[15]).strip()
                    if len(row) > 16 and safe_str(row[16]).strip():
                        output_data_if_id = safe_str(row[16]).strip()
                    if not output_data_if_name or output_data_if_name.islower() or not output_data_if_id:
                        res_name, res_id = _resolve_if_output_dynamically(
                            output_data_if,
                            config_funnel_prompt=config_funnel_prompt,
                            config_funnel_name_prompt=config_funnel_name_prompt,
                            config_funnel_id_prompt=config_funnel_id_prompt,
                            if_prompt_text=if_pred_base_prompt,
                        )
                        if res_name and res_id:
                            output_data_if_name = res_name
                            output_data_if_id = output_data_if_id or res_id
                    logging.info(f"Smart resume: reusing existing IF prediction for {domain}: {output_data_if}")
                elif summary_for_attempt:
                    input_data_for_if = Utility_Replace_Response(summary_for_attempt, base_prompt_for_if, replacable_char)
                    input_data_for_if = Utility_Replace_Response(domain, input_data_for_if, replacable_char_Domain)
                    try:
                        rotator_if = token_rotator_if or token_rotator
                        nim_if_raw = await Nvidia_API_ASYNC(
                            input_data_for_if,
                            token_rotator=rotator_if,
                            max_attempts=5,
                            session=session,
                            is_classification=True,
                            max_tokens=int(os.getenv("NVIDIA_IF_MAX_TOKENS", "8192") or 8192),
                            model=Nvidia_IF_Model,
                            enable_thinking=(os.getenv("NVIDIA_IF_THINKING", "true").strip().lower() == "true"),
                            temperature=max(env_if_temp, attempt_temp),
                        )
                        if isinstance(nim_if_raw, dict):
                            output_data_if = nim_if_raw.get("output", "")
                        else:
                            output_data_if = str(nim_if_raw or "").strip()
                        logging.info(f"NIM Super-VL-120B IF prediction raw output (attempt {attempt}/{_MAX_CURATION_ATTEMPTS}) for {domain}: '{output_data_if}'")
                        output_data_if_llm_model = Nvidia_IF_Model
                    except Exception as error:
                        logging.error(f"Issue during NIM IF Prediction for domain {domain} (attempt {attempt}): {error}")
                        output_data_if = ""

                    if output_data_if:
                        output_data_if = output_data_if.strip()
                        res_name, res_id = _resolve_if_output_dynamically(
                            output_data_if,
                            config_funnel_prompt=config_funnel_prompt,
                            config_funnel_name_prompt=config_funnel_name_prompt,
                            config_funnel_id_prompt=config_funnel_id_prompt,
                            if_prompt_text=if_pred_base_prompt,
                        )
                        if res_name and res_id:
                            output_data_if_name = res_name
                            output_data_if_id = res_id
                            clean_if_num = extract_classification_number_or_terminal(output_data_if)
                            if clean_if_num:
                                output_data_if = clean_if_num

                # Step 2: IF Validation (currently pass-through Yes)
                if output_data_if_name and output_data_if_name in config_funnel_name_prompt:
                    base_prompt_for_if_validation = config_funnel_name_prompt[output_data_if_name][4]
                elif output_data_if_id and output_data_if_id in config_funnel_id_prompt:
                    base_prompt_for_if_validation = config_funnel_id_prompt[output_data_if_id][4]

                # Step 3: Feed prediction (reuse row[17] only on fresh attempt 1)
                if attempt == 1 and not col_u_is_no and len(row) > 17 and safe_str(row[17]).strip():
                    output_data_feed = safe_str(row[17]).strip()
                    logging.info(f"Smart resume: reusing existing Feed prediction for {domain}: {output_data_feed}")
                else:
                    (
                        base_prompt_for_feed,
                        input_sumry_for_feed,
                        input_data_for_feed,
                        output_data_feed,
                        feed_tok,
                    ) = await _predict_feed_for_curation_attempt(
                        domain=domain,
                        summary_text=summary_for_attempt,
                        output_data_if=output_data_if,
                        output_data_if_name=output_data_if_name,
                        output_data_if_id=output_data_if_id,
                        output_data_if_validation=output_data_if_validation,
                        config_funnel_name_prompt=config_funnel_name_prompt,
                        config_funnel_id_prompt=config_funnel_id_prompt,
                        config_funnel_name_Feed_Cached_prompt=config_funnel_name_Feed_Cached_prompt,
                        config_funnel_name_Feed_Cached_API_Token=config_funnel_name_Feed_Cached_API_Token,
                        config_funnel_name_Feed_Cached_Gen_Date=config_funnel_name_Feed_Cached_Gen_Date,
                        config_funnel_name_Feed_Cached_Final_Status=config_funnel_name_Feed_Cached_Final_Status,
                        token_rotator=token_rotator,
                        token_rotator_if=token_rotator_if,
                        token_rotator_feed=token_rotator_feed,
                        session=session,
                        temperature=max(env_feed_temp, attempt_temp),
                    )
                    output_data_feed_input_Token = feed_tok.get("input_Token", "")
                    output_data_feed_thought_Token = feed_tok.get("thinking_Token", "")
                    output_data_feed_cache_Token = feed_tok.get("cached_Token", "")
                    output_data_feed_output_Token = feed_tok.get("output_Token", "")
                    output_data_feed_total_Token = feed_tok.get("total_Token", "")
                    output_data_feed_llm_model = feed_tok.get("model", "") or output_data_feed_llm_model

                output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id = (
                    _resolve_feed_mapping_tuple(output_data_if_name, output_data_feed)
                )

                # Step 4: Feed Verification (SR/SS Prompts) on clean company summary
                if final_feed_name and output_data_summery and mode not in ("phase1", "phase2", "phase3"):
                    feed_check_result = await _run_feed_verification_check(
                        client, session, domain, final_feed_name, output_data_summery
                    )
                is_feed_rejected = feed_check_result.strip().lower().startswith("no")

                if mode in ("phase1", "phase2", "phase3") or not output_data_summery:
                    break

                passed_curation = bool(
                    output_data_if_id
                    and not classify_terminal_if_action(output_data_if)
                    and final_feed_id
                    and not is_feed_rejected
                )
                if passed_curation:
                    if attempt > 1:
                        logging.info(
                            f"✅ Curation retry succeeded on Attempt {attempt}/{_MAX_CURATION_ATTEMPTS} "
                            f"for {domain} (IF={output_data_if_name}, Feed={final_feed_name})"
                        )
                    break

                rej_reason = (
                    feed_check_result
                    if is_feed_rejected
                    else (
                        f"Terminal/unresolved IF ({output_data_if})"
                        if (not output_data_if_id or classify_terminal_if_action(output_data_if))
                        else f"Unresolved Feed ({output_data_feed})"
                    )
                )
                logging.info(
                    f"🔄 [Curation Attempt {attempt}/{_MAX_CURATION_ATTEMPTS}] Rejected for {domain} "
                    f"(IF={output_data_if_name or output_data_if}, Feed={final_feed_name or output_data_feed}): {rej_reason[:120]}"
                )
                rejected_history.append({
                    "attempt": attempt,
                    "if_num": output_data_if,
                    "if_name": output_data_if_name,
                    "feed_num": output_data_feed,
                    "feed_name": final_feed_name,
                    "reason": rej_reason,
                })
                if attempt >= _MAX_CURATION_ATTEMPTS:
                    if not feed_check_result and rejected_history:
                        last_rej = next(
                            (
                                h for h in reversed(rejected_history)
                                if safe_str(h.get("reason")).strip().lower().startswith("no")
                            ),
                            None,
                        )
                        if last_rej:
                            if not output_data_if and last_rej.get("if_num"):
                                output_data_if = last_rej["if_num"]
                                output_data_if_name = last_rej.get("if_name") or output_data_if_name
                            if not output_data_feed and last_rej.get("feed_num"):
                                output_data_feed = last_rej["feed_num"]
                                output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id = (
                                    _resolve_feed_mapping_tuple(output_data_if_name, output_data_feed)
                                )
                            feed_check_result = safe_str(last_rej.get("reason"))
                            is_feed_rejected = True
                    if is_feed_rejected:
                        feed_check_result = _format_exhausted_feed_verification(
                            feed_check_result, _MAX_CURATION_ATTEMPTS, _MAX_CURATION_ATTEMPTS
                        )

    else:
        output_data_if_validation = "Yes"
        input_data_for_if = output_data_summery
        base_prompt_for_if = if_pred_base_prompt
        output_data_if = safe_str(row[14] if len(row) > 14 else "").strip()
        output_data_if_name = safe_str(row[15] if len(row) > 15 else "").strip()
        output_data_if_id = safe_str(row[16] if len(row) > 16 else "").strip()

        if len(row) > 17 and safe_str(row[17]).strip():
            output_data_feed = safe_str(row[17]).strip()
        else:
            (
                base_prompt_for_feed,
                input_sumry_for_feed,
                input_data_for_feed,
                output_data_feed,
                feed_tok,
            ) = await _predict_feed_for_curation_attempt(
                domain=domain,
                summary_text=output_data_summery,
                output_data_if=output_data_if,
                output_data_if_name=output_data_if_name,
                output_data_if_id=output_data_if_id,
                output_data_if_validation=output_data_if_validation,
                config_funnel_name_prompt=config_funnel_name_prompt,
                config_funnel_id_prompt=config_funnel_id_prompt,
                config_funnel_name_Feed_Cached_prompt=config_funnel_name_Feed_Cached_prompt,
                config_funnel_name_Feed_Cached_API_Token=config_funnel_name_Feed_Cached_API_Token,
                config_funnel_name_Feed_Cached_Gen_Date=config_funnel_name_Feed_Cached_Gen_Date,
                config_funnel_name_Feed_Cached_Final_Status=config_funnel_name_Feed_Cached_Final_Status,
                token_rotator=token_rotator,
                token_rotator_if=token_rotator_if,
                token_rotator_feed=token_rotator_feed,
                session=session,
                temperature=float(os.getenv("NVIDIA_FEED_GENERATION_TEMP") or os.getenv("NVIDIA_FEED_GENERATION_TEMPERATURE") or "0.0"),
            )
            output_data_feed_input_Token = feed_tok.get("input_Token", "")
            output_data_feed_thought_Token = feed_tok.get("thinking_Token", "")
            output_data_feed_cache_Token = feed_tok.get("cached_Token", "")
            output_data_feed_output_Token = feed_tok.get("output_Token", "")
            output_data_feed_total_Token = feed_tok.get("total_Token", "")
            output_data_feed_llm_model = feed_tok.get("model", "") or output_data_feed_llm_model

        output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id = (
            _resolve_feed_mapping_tuple(output_data_if_name, output_data_feed)
        )
        if final_feed_name and output_data_summery and mode not in ("phase1", "phase2", "phase3"):
            feed_check_result = await _run_feed_verification_check(
                client, session, domain, final_feed_name, output_data_summery
            )
        is_feed_rejected = feed_check_result.strip().lower().startswith("no")

# ***************************** Write API (Tracxn Movements + Hashtags) ******************************
    domain = safe_str(row[1] if len(row) > 1 else "").strip()
    cf_central_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None else "5dc559138787070a80be21ba"
    source_funnel_id = cf_central_fid
    industry_funnel_id = output_data_if_id
    cf_if_action = "MOVED_OUT"
    publish_funnel_id = final_pub_funnel_id
    if_pf_action = "MOVED_OUT"
    cf_if_status = safe_str(row[23]).strip() if len(row) > 23 else ""
    cf_if_time = ""
    if_pf_status = safe_str(row[24]).strip() if len(row) > 24 else ""
    if_pf_time = ""
    tag_status_if = ""
    tag_status_pf = ""
    tag_status_review = ""
    tag_status_discovery = safe_str(row[25]).strip() if len(row) > 25 else ""
    tag_name_if = "bu_llm_industry_prediction"
    tag_name_pf = "bu_llm_feed_prediction"
    comment_text = globals().get("comment") or "OR Discovery Engine"

    if is_feed_rejected:
        cf_if_status = "Skipped (Feed Check: No)"
        if_pf_status = "Skipped (Feed Check: No)"

    #********************************************* Write API - Industry Funnel ************************************************

    if skip_movement or is_feed_rejected:
        logging.info(f"🛡️ Bypassing Tracxn Movement write API for {domain} (skip_movement={skip_movement}, feed_rejected={is_feed_rejected}).")
    elif mode not in ("phase2", "phase3"):
        if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
            token = await TRACXN_CLIENT._acquire_token()
        elif 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
            token = await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else TRACXN_KEY_MANAGER.get_token()

        terminal_action = classify_terminal_if_action(output_data_if)
        cf_terminal_set = {"DONE", "YES"}
        cf_st_upper = safe_str(cf_if_status).strip().upper()
        is_vd_profile = False
        if domain_profile_id and session is not None and (
            cf_st_upper not in cf_terminal_set or safe_str(if_pf_status).strip().upper() not in ("DONE", "YES")
        ):
            is_vd_profile = await _is_virtual_domain_profile(domain, domain_profile_id, session=session, token=token)

        if cf_st_upper in cf_terminal_set:
            cf_if_status = "DONE"
            logging.info(f"Smart resume: CF->IF write API already completed ({cf_if_status}) for {domain}")
        elif is_vd_profile and industry_funnel_id and not terminal_action and final_feed_id:
            cf_if_status = "DONE"
            cf_if_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
            logging.info(f"Virtual domain {domain} ({domain_profile_id}): skipping CF->IF move (pre-published VD).")
        elif source_funnel_id and industry_funnel_id and not terminal_action and final_feed_id:
            cf_if_status = await WriteAPI_Domain_Funnel_async(domain_profile_id, source_funnel_id, None, None, industry_funnel_id, "MOVED_OUT", comment_text, token, session=session)
            cf_if_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
            if cf_if_status == "TRUE":
                cf_if_status = "DONE"
        if safe_str(cf_if_status).strip().upper() == "DONE" and domain_profile_id and final_feed_id and TRACXN_CLIENT is not None and session is not None:
            try:
                await TRACXN_CLIENT.associate_feed_to_company(session, domain_profile_id, final_feed_id, token=token)
            except Exception as _feed_assoc_err:
                logging.warning(f"Feed association error for {domain}: {_feed_assoc_err}")
        else:
            if not safe_str(cf_if_status).strip().upper() == "DONE":
                pass
        if safe_str(cf_if_status).strip().upper() not in cf_terminal_set:
            # Never snooze or mark irrelevant/escalate automatically: route unresolved/22/23/missing-feed to Manual Curation.
            cf_if_status = "No"
            cf_if_time = ""
            logging.info(f"Domain {domain} queued for Manual Curation (IF={output_data_if}, IF_ID={industry_funnel_id}, Feed_ID={final_feed_id}).")

        #********************************************* Write API - Publish Funnel ************************************************

        if safe_str(if_pf_status).strip().upper() in ("DONE", "YES"):
            if_pf_status = "DONE"
            logging.info(f"Smart resume: IF->PF write API already completed for {domain}")
        elif is_vd_profile and industry_funnel_id and publish_funnel_id and safe_str(cf_if_status).strip().upper() == "DONE":
            if_pf_status = "DONE"
            if_pf_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
            logging.info(f"Virtual domain {domain} ({domain_profile_id}): skipping IF->PF move (pre-published VD).")
        elif industry_funnel_id and publish_funnel_id and safe_str(cf_if_status).strip().upper() == "DONE":
            if_pf_status = await WriteAPI_Domain_Funnel_async(domain_profile_id, industry_funnel_id, None, None, publish_funnel_id, if_pf_action, comment_text, token, session=session, is_pf_move=True)
            if_pf_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
            if if_pf_status == "TRUE":
                if_pf_status = "DONE"

        #********************************************* Post-Movement Hashtags Sync (With Full Token Retries) *******************
        if safe_str(cf_if_status).strip().upper() == "DONE" or safe_str(if_pf_status).strip().upper() == "DONE":
            tag_status_if, tag_status_pf, tag_status_discovery, _ = await sync_post_movement_hashtags_async(
                domain,
                cf_if_status,
                if_pf_status,
                tag_status_if,
                tag_status_pf,
                tag_status_discovery,
                industry_funnel_id=industry_funnel_id,
                output_data_if=output_data_if,
                token=token,
                session=session,
                domain_profile_id=domain_profile_id,
            )

    # inbetween_sheet.update_acell("B7", dstart + i) #Save point for next execution.

    #******************************************** Prepare Output ******************************************************************


    output_data = [final_raw_data, base_prompt_for_summery, summary_status, output_data_summery, base_prompt_for_if,
                    input_data_for_if, output_data_if, output_data_if_name, output_data_if_id,
                    input_sumry_for_if_validation, base_prompt_for_if_validation, input_data_for_if_validation,
                    output_data_if_validation, input_sumry_for_feed, base_prompt_for_feed, input_data_for_feed,
                    output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id,cf_if_status, cf_if_time, if_pf_status, if_pf_time, tag_status_if, tag_status_pf, tag_status_discovery, summary_input_Token, summary_thought_Token, summary_cache_Token, summary_output_Token, summary_total_Token, summary_llm_model, output_data_if_input_Token, output_data_if_thought_Token, output_data_if_cache_Token, output_data_if_output_Token, output_data_if_total_Token, output_data_if_llm_model, validation_if_input_Token, validation_if_thought_Token, validation_if_cache_Token, validation_if_output_Token, validation_if_total_Token, validation_if_llm_model, output_data_feed_input_Token, output_data_feed_thought_Token, output_data_feed_cache_Token, output_data_feed_output_Token, output_data_feed_total_Token, output_data_feed_llm_model, feed_check_result, str(last_attempt_used)]


    final_map[domain] = [final_raw_data, base_prompt_for_summery, input_data_summery, output_data_summery, base_prompt_for_if,
                    input_data_for_if, output_data_if, output_data_if_name, output_data_if_id,
                    input_sumry_for_if_validation, base_prompt_for_if_validation, input_data_for_if_validation,
                    output_data_if_validation, input_sumry_for_feed, base_prompt_for_feed, input_data_for_feed,
                    output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id, "", "",
                    "", cf_if_status, cf_if_time, if_pf_status, if_pf_time, tag_status_if, tag_status_pf,summary_input_Token, summary_thought_Token, summary_cache_Token, summary_output_Token, summary_total_Token, summary_llm_model, output_data_if_input_Token, output_data_if_thought_Token, output_data_if_cache_Token, output_data_if_output_Token, output_data_if_total_Token, output_data_if_llm_model, validation_if_input_Token, validation_if_thought_Token, validation_if_cache_Token, validation_if_output_Token, validation_if_total_Token, validation_if_llm_model, output_data_feed_input_Token, output_data_feed_thought_Token, output_data_feed_cache_Token, output_data_feed_output_Token, output_data_feed_total_Token, output_data_feed_llm_model]
    # if EXTRACTING_SHEET_NAME == CF_EXTRACTING_SHEET_NAME :

    #     output_data = [final_raw_data, base_prompt_for_summery, input_data_summery, output_data_summery, base_prompt_for_if,
    #                     input_data_for_if, output_data_if, output_data_if_name, output_data_if_id,
    #                     input_sumry_for_if_validation, base_prompt_for_if_validation, input_data_for_if_validation,
    #                     output_data_if_validation, input_sumry_for_feed, base_prompt_for_feed, input_data_for_feed,
    #                     output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id,cf_if_status, cf_if_time, if_pf_status, if_pf_time, tag_status_if, tag_status_pf]


    #     final_map[domain] = [final_raw_data, base_prompt_for_summery, input_data_summery, output_data_summery, base_prompt_for_if,
    #                     input_data_for_if, output_data_if, output_data_if_name, output_data_if_id,
    #                     input_sumry_for_if_validation, base_prompt_for_if_validation, input_data_for_if_validation,
    #                     output_data_if_validation, input_sumry_for_feed, base_prompt_for_feed, input_data_for_feed,
    #                     output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id, "", "",
    #                     "", cf_if_status, cf_if_time, if_pf_status, if_pf_time, tag_status_if, tag_status_pf]
        
    # elif EXTRACTING_SHEET_NAME == IF_EXTRACTING_SHEET_NAME :

    #     output_data = [final_raw_data, base_prompt_for_summery, input_data_summery, output_data_summery, 
    #                    base_prompt_for_if,input_data_for_if, output_data_if, output_data_if_name, output_data_if_id,
    #                     input_sumry_for_if_validation, base_prompt_for_if_validation, input_data_for_if_validation,                       output_data_if_validation, 
    #                     input_sumry_for_feed, base_prompt_for_feed, input_data_for_feed,
    #                     output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id,
    #                     cf_if_status, cf_if_time, if_pf_status, if_pf_time, tag_status_if, tag_status_pf]


    #     final_map[domain] = [final_raw_data, base_prompt_for_summery, input_data_summery, output_data_summery, base_prompt_for_if,
    #                     input_data_for_if, output_data_if, output_data_if_name, output_data_if_id,
    #                     input_sumry_for_if_validation, base_prompt_for_if_validation, input_data_for_if_validation,
    #                     output_data_if_validation, input_sumry_for_feed, base_prompt_for_feed, input_data_for_feed,
    #                     output_data_feed, final_feed_name, final_feed_id, final_pub_funnel_name, final_pub_funnel_id, "", "",
    #                     "", cf_if_status, cf_if_time, if_pf_status, if_pf_time, tag_status_if, tag_status_pf]

    
    return output_data




#**************************************************************************************************
async def Integrated_Process_domain(
    session, domain, row, client, semaphore, rowData, SHEET_ID, 
    EXTRACTING_SHEET_NAME, cache_id_IF_Prediction, token_IF_Prediction, 
    date_IF_Prediction, status_IF_Prediction, exp_date_IF_Prediction, 
    config_funnel_prompt, config_funnel_id_prompt, config_funnel_name_prompt, 
    config_funnel_name_Feed_Cached_prompt, config_funnel_name_Feed_Cached_API_Token, 
    config_funnel_name_Feed_Cached_Model, config_funnel_name_Feed_Cached_Gen_Date, 
    config_funnel_name_Feed_Cached_Final_Status, token_rotator,
    created_timestamp=None,
    mode="full",
    write_to_sheet=True,
    precomputed_summary=None,
    token_rotator_if=None,
    skip_movement=False,
    token_rotator_feed=None,
    precomputed_raw_html="",
    precomputed_clean_text="",
):
    async with semaphore:
        try:
            orig_ak = safe_str(rowData[36] if len(rowData) > 36 else "").strip()
            orig_al = safe_str(rowData[37] if len(rowData) > 37 else "").strip()
            orig_am = safe_str(rowData[38] if len(rowData) > 38 else "").strip()
            orig_an = safe_str(rowData[39] if len(rowData) > 39 else "").strip()
            orig_ao = safe_str(rowData[40] if len(rowData) > 40 else "").strip()
            had_valid_summary = bool(
                precomputed_summary
                or (len(rowData) > 13 and safe_str(rowData[12]).strip() and safe_str(rowData[13]).strip())
            )
            orig_tc_status = safe_str(rowData[8] if len(rowData) > 8 else "").strip()

            # Safe index check to prevent IndexError on 38-col Console rows (A..AL / idx 0..37)
            rowData = (list(rowData) + [""] * max(0, 38 - len(rowData)))[:38]
            rowData, _ = LOCAL_CACHE.hydrate_row_from_cache(domain, rowData)

            engineClearedStatus = ""
            tc_job_id = ""
            tc_job_gen_time = ""
            tc_status = safe_str(rowData[8]).strip()
            tc_final_url = ""
            tc_s3_html = ""
            tc_s3_markdown = ""
            tc_http_status = ""
            tc_signals = ""
            scrappingBeautySoup = ""
            raw_html_for_cdp = safe_str(precomputed_raw_html or "")
            tc_error_code = safe_str(rowData[10]).strip()
            tc_error_reason = safe_str(rowData[11]).strip()
            scrape_pick_time = safe_str(rowData[6]).strip()
            scrape_clear_time = safe_str(rowData[7]).strip()
            scrape_type = safe_str(rowData[9]).strip()

            enginePickedTime = safe_str(rowData[4]).strip()
            if enginePickedTime:
                try:
                    picking_time_Format = datetime.datetime.strptime(enginePickedTime, "%d/%b/%Y %H:%M:%S")
                except Exception:
                    picking_time_Format = datetime.datetime.now()
            else:
                picking_time_Format = datetime.datetime.now()
                enginePickedTime = picking_time_Format.strftime("%d/%b/%Y %H:%M:%S")

            if created_timestamp is None:
                created_timestamp = time.time()
            home_body = ""

            rec_cache = LOCAL_CACHE.get_record(domain) if "LOCAL_CACHE" in globals() else None
            cached_soup = rec_cache.get("scrappingBeautySoup", "") if isinstance(rec_cache, dict) else ""
            row_dp_id = safe_str(rowData[2] if len(rowData) > 2 else "").strip()
            scrape_target_domain = domain
            if domain.lower().endswith(".vdtrxn"):
                scrape_target_domain = await _resolve_scrape_domain_for_row(
                    domain, row_dp_id, session=session
                )
                if scrape_target_domain != domain:
                    logging.info(f"🔗 Virtual domain {domain} mapped to clean target domain '{scrape_target_domain}' for scraping/curation.")

            if precomputed_clean_text and len(str(precomputed_clean_text).strip()) >= 50:
                home_body = str(precomputed_clean_text)
                scrappingBeautySoup = str(precomputed_clean_text)
            elif cached_soup and len(str(cached_soup).strip()) >= 50 and str(cached_soup).strip() != "['Website is not working.']":
                home_body = str(cached_soup)
                scrappingBeautySoup = str(cached_soup)
                status_code = ""
            elif precomputed_raw_html and len(str(precomputed_raw_html).strip()) >= 50:
                from common.waterfall_scraper import clean_html_to_text as _clean_pre_html
                _pre_txt, _ = _clean_pre_html(precomputed_raw_html, f"https://{scrape_target_domain}")
                if _pre_txt and len(_pre_txt.strip()) >= 50:
                    home_body = _pre_txt
                    scrappingBeautySoup = _pre_txt
            elif tc_error_code or tc_error_reason:
                tc_client = None
            else:
                # Tech Crawler is completely disabled; Waterfall Scraper handles all website scraping.
                tc_client = None

            # Waterfall Scraper:
            if not home_body or len(home_body.strip()) < 50:
                logging.info(f"🌐 Scraping {scrape_target_domain} via Waterfall Scraper...")
                scrape_pick_time = datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                scrape_type = ""
                waterfall_scraper = WaterfallScraper()
                wf_sem = get_waterfall_semaphore()
                async with wf_sem:
                    wf_body, wf_raw_html, scrape_method = await waterfall_scraper.scrape_domain_with_html(session, scrape_target_domain)
                scrape_clear_time = datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                raw_html_for_cdp = wf_raw_html or raw_html_for_cdp
                if scrape_method in ("Redirecting", "Parked", "Not working") or str(scrape_method).startswith("DNS"):
                    home_body = ""
                    scrappingBeautySoup = ""
                    tc_status = "Failed"
                    tc_error_reason = f"Skipped/Failed ({scrape_method}) - send for manual processing"
                    scrape_type = scrape_method if scrape_method in ("Redirecting", "Parked", "Not working") else "Working + unable to scrap"
                    logging.info(f"⏭️ Waterfall classification for {domain}: {scrape_method}")
                elif wf_body and len(wf_body.strip()) >= 50:
                    home_body = wf_body
                    scrappingBeautySoup = wf_body
                    tc_status = "Done"
                    scrape_type = f"Working + Able to scrap ({len(home_body):,} chars)"
                    tc_signals = f"WATERFALL_{scrape_method}"
                    tc_error_code = ""
                    tc_error_reason = ""
                    logging.info(f"✅ Waterfall Scraper recovered {domain} via {scrape_method} (length: {len(home_body)}, raw_html: {len(wf_raw_html)})")
                elif had_valid_summary and orig_tc_status.upper() in ("DONE", "SUCCESS"):
                    home_body = ""
                    scrappingBeautySoup = ""
                    tc_status = orig_tc_status
                else:
                    home_body = ""
                    scrappingBeautySoup = ""
                    tc_status = "Failed"
                    scrape_type = "Working + unable to scrap"
                    tc_signals = f"WATERFALL_FAILED_{scrape_method}"
                    if not tc_error_reason:
                        tc_error_reason = scrape_method or "Waterfall scraping failed"
                    logging.warning(f"❌ Waterfall Scraper failed for {domain} ({scrape_method}). Marking Phase 1 Failed.")

            body_results = home_body if home_body else ""

            if mode == "phase1":
                p1_pick = enginePickedTime
                p1_clear = safe_str(rowData[5]).strip()
                phase1_data = [
                    p1_pick,
                    p1_clear,
                    scrape_pick_time,
                    scrape_clear_time,
                    tc_status or "Done",
                    scrape_type,
                    tc_error_code,
                    tc_error_reason,
                ]
                write_start_p1 = 5
                new_row_data = (list(rowData) + [""] * 38)[:38]
                new_row_data[4:12] = phase1_data
                LOCAL_CACHE.save_record(domain, {
                    "tc_job_id": tc_job_id,
                    "tc_job_gen_time": tc_job_gen_time,
                    "tc_status": tc_status,
                    "tc_final_url": tc_final_url,
                    "tc_s3_html": tc_s3_html,
                    "tc_s3_markdown": tc_s3_markdown,
                    "tc_http_status": tc_http_status,
                    "tc_signals": tc_signals,
                    "tc_error_code": tc_error_code,
                    "tc_error_reason": tc_error_reason,
                    "scrappingBeautySoup": scrappingBeautySoup,
                    "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                })
                if write_to_sheet:
                    await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, [phase1_data], row, write_start_p1)
                return {
                    "tc_status": tc_status,
                    "domain": domain,
                    "row": row,
                    "tc_job_id": tc_job_id,
                    "rowData": new_row_data,
                    "body": body_results,
                    "write_data": phase1_data,
                    "start_col": write_start_p1
                }

            AI_Engine_Result_Array = []
            Domain = safe_str(rowData[1]).strip()
            skip_done = False

            domain_profile_id = safe_str(rowData[2]).strip()
            filter_group_id = ""
            filter_id = ""
            crawl_status = tc_status
            engineClearedTime = safe_str(rowData[5]).strip()
            engineClearedStatus = tc_status
            engineTimeTaken = ""
            Final_Scrapped_Raw_data = scrappingBeautySoup or home_body
            scrappingBeautySoup = safe_str(Final_Scrapped_Raw_data)

            currentFunnelName = ""
            currentFunnelID = ""
            currentFunnelStatus = ""
            movementBy = ""
            movementTime = ""
            movementStatus = ""
            scrappingPlaywright = ""
            scrappingSelenium = ""
            scrappingGoogleAPI = ""
            scrappingTracxnPF = ""
            geminiRawDataInput = ""
            geminiBasePromptSum = ""
            geminiRevQuerySum = ""

            # Initialize times safely
            if not enginePickedTime:
                picking_time_Format = datetime.datetime.now()
                enginePickedTime = picking_time_Format.strftime("%d/%b/%Y %H:%M:%S")
            else:
                try:
                    picking_time_Format = datetime.datetime.strptime(enginePickedTime, "%d/%b/%Y %H:%M:%S")
                except ValueError:
                    picking_time_Format = datetime.datetime.now()

            # Main row processing logic
            if rowData[20] == "" and rowData[23] != "DONE" and rowData[24] != "DONE":
                if not Domain:
                    skip_done = True
                else:
                    scraped_text_bs = body_results
                    if scraped_text_bs and len(safe_str(scraped_text_bs).strip()) >= 50:
                        Final_Scrapped_Raw_data = scraped_text_bs
                        scrappingBeautySoup = safe_str(scraped_text_bs)
                    else:
                        Final_Scrapped_Raw_data = ""
                        scrappingBeautySoup = ""

                    # if not Final_Scrapped_Raw_data:
                    #     status_code_pw, scraped_text_pw = scrape_page_playwright(domain)
                    #     if scraped_text_pw:
                    #         Final_Scrapped_Raw_data = scraped_text_pw
                    #         scrappingPlaywright = scraped_text_bs

                    # if not Final_Scrapped_Raw_data:
                    #     scraped_text_se = scrape_with_selenium(domain)
                    #     if scraped_text_se:
                    #         Final_Scrapped_Raw_data = scraped_text_se
                    #         scrappingSelenium = scraped_text_bs

                    if Final_Scrapped_Raw_data and not skip_done:
                        text = safe_str(Final_Scrapped_Raw_data).strip()
                        if text == CHECK_EXACT or len(text) < 100 or (any(cs in text for cs in CHECK_STRINGS) and len(text) < 300):
                            skip_done = True

                    if not skip_done:
                        Flag_Scrap_Failure = Mark_Error_Domains(Final_Scrapped_Raw_data)

                        if Flag_Scrap_Failure == "To be checked":
                            engineClearedStatus = "To be checked"
                        else:
                            engineClearedStatus = "DONE"

            # Truncate strings safely to prevent API overhead or Google Sheets character limits
            scrappingBeautySoup = scrappingBeautySoup[:49000]
            scrappingPlaywright = scrappingPlaywright[:49000]
            scrappingSelenium = scrappingSelenium[:49000]
            scrappingGoogleAPI = scrappingGoogleAPI[:49000]
            scrappingTracxnPF = scrappingTracxnPF[:49000]
            geminiRawDataInput = geminiRawDataInput[:49000]
            geminiRevQuerySum = geminiRevQuerySum[:49000]

            AI_Engine_Output_Result = await Extract_AI_Engine_Output(
                rowData, scrappingBeautySoup, SHEET_ID, EXTRACTING_SHEET_NAME,
                cache_id_IF_Prediction, token_IF_Prediction, date_IF_Prediction,
                status_IF_Prediction, exp_date_IF_Prediction, config_funnel_prompt,
                config_funnel_id_prompt, config_funnel_name_prompt,
                config_funnel_name_Feed_Cached_prompt, config_funnel_name_Feed_Cached_API_Token,
                config_funnel_name_Feed_Cached_Model, config_funnel_name_Feed_Cached_Gen_Date,
                config_funnel_name_Feed_Cached_Final_Status, token_rotator,
                mode=mode,
                session=session,
                precomputed_summary=precomputed_summary,
                token_rotator_if=token_rotator_if,
                skip_movement=skip_movement,
                token_rotator_feed=token_rotator_feed,
            )

            # Unpack AI Engine Outputs & preserve structured "SD: ...\nLD: ..." format for downstream stages
            final_raw_data = AI_Engine_Output_Result[0]
            base_prompt_for_summery = ""
            summary_status = AI_Engine_Output_Result[2]
            raw_sum_out = AI_Engine_Output_Result[3]
            sd_text = safe_str(rowData[12]).strip()
            ld_text = safe_str(rowData[13]).strip()
            output_data_summery = raw_sum_out
            if raw_sum_out:
                if is_sdld_insufficient(raw_sum_out):
                    summary_status = "FAILED"
                    sd_text = ""
                    ld_text = ""
                    output_data_summery = ""
                    if not tc_error_reason:
                        tc_error_reason = "Content insufficient for generating SD or LD"
                else:
                    parsed_sd, parsed_ld = split_sd_ld(str(raw_sum_out))
                    if parsed_sd and parsed_ld:
                        sd_text = parsed_sd
                        ld_text = parsed_ld
                        output_data_summery = f"SD: {sd_text}\nLD: {ld_text}"
                    elif sd_text and ld_text and str(raw_sum_out).strip() == ld_text:
                        output_data_summery = f"SD: {sd_text}\nLD: {ld_text}"
                    else:
                        summary_status = "FAILED"
                        sd_text = ""
                        ld_text = ""

            if mode == "phase2":
                engineClearedTime = safe_str(rowData[5]).strip()
                phase2_data = [
                    enginePickedTime,
                    engineClearedTime,
                    scrape_pick_time,
                    scrape_clear_time,
                    tc_status or "Done",
                    scrape_type or (f"Working + Able to scrap ({len(home_body):,} chars)" if home_body else ""),
                    tc_error_code,
                    tc_error_reason,
                    sd_text,
                    ld_text,
                ]
                write_start_p2 = 5
                new_row_data = (list(rowData) + [""] * 38)[:38]
                new_row_data[4:14] = phase2_data
                new_row_data_full = (list(new_row_data) + [orig_am, orig_an, orig_ao])[:41]
                LOCAL_CACHE.save_record(domain, {
                    "enginePickedTime": enginePickedTime,
                    "engineClearedTime": engineClearedTime,
                    "tc_status": tc_status,
                    "tc_error_code": tc_error_code,
                    "tc_error_reason": tc_error_reason,
                    "summary_status": summary_status,
                    "scrappingBeautySoup": scrappingBeautySoup,
                    "raw_html": raw_html_for_cdp,
                    "output_data_summery": output_data_summery,
                    "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                })
                if write_to_sheet:
                    await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, [phase2_data], row, write_start_p2)
                return {
                    "tc_status": tc_status,
                    "domain": domain,
                    "row": row,
                    "tc_job_id": tc_job_id,
                    "summary_status": summary_status,
                    "raw_html": raw_html_for_cdp,
                    "clean_text": scrappingBeautySoup,
                    "summary": output_data_summery,
                    "rowData": new_row_data_full,
                    "write_data": phase2_data,
                    "start_col": write_start_p2
                }

            base_prompt_for_if = ""  # Col AP write back skipped per requirement
            input_data_for_if = AI_Engine_Output_Result[5]
            output_data_if = AI_Engine_Output_Result[6]
            output_data_if_name = AI_Engine_Output_Result[7]
            output_data_if_id = AI_Engine_Output_Result[8]

            input_sumry_for_if_validation = AI_Engine_Output_Result[9]
            base_prompt_for_if_validation = ""  # Col AV write back skipped per requirement
            input_data_for_if_validation = AI_Engine_Output_Result[11]
            output_data_if_validation = AI_Engine_Output_Result[12]

            input_sumry_for_feed = AI_Engine_Output_Result[13]
            base_prompt_for_feed = AI_Engine_Output_Result[14]
            input_data_for_feed = AI_Engine_Output_Result[15]
            output_data_feed = AI_Engine_Output_Result[16]

            final_feed_name = AI_Engine_Output_Result[17]
            final_feed_id = AI_Engine_Output_Result[18]
            final_pub_funnel_name = AI_Engine_Output_Result[19]
            final_pub_funnel_id = AI_Engine_Output_Result[20]

            cf_if_status = AI_Engine_Output_Result[21]
            cf_if_time = AI_Engine_Output_Result[22]
            if_pf_status = AI_Engine_Output_Result[23]
            if_pf_time = AI_Engine_Output_Result[24]
            tag_status_if = AI_Engine_Output_Result[25]
            tag_status_pf = AI_Engine_Output_Result[26]
            tag_status_discovery = AI_Engine_Output_Result[27] if len(AI_Engine_Output_Result) > 27 else ""
            industry_funnel_id = AI_Engine_Output_Result[8] if len(AI_Engine_Output_Result) > 8 else ""
            publish_funnel_id = AI_Engine_Output_Result[20] if len(AI_Engine_Output_Result) > 20 else ""
            out_if_check = str(AI_Engine_Output_Result[6] if len(AI_Engine_Output_Result) > 6 else "").strip().upper()

            valid_movement_terminals = {"DONE", "YES", "TRUE", "MOVED", "MOVED_OUT", "SNOOZED", "MARKED_IRRELEVANT", "MARKED_FOR_LATER", "ESCALATED", "SKIPPED_UNASSIGNABLE"}
            def _is_valid_ts_movement(s: str) -> bool:
                s = str(s).strip()
                return len(s) >= 8 and (":" in s or "/" in s or "-" in s) and s.upper() not in valid_movement_terminals and not s.startswith("http")

            is_moved = (
                str(cf_if_status).strip().upper() in valid_movement_terminals or
                str(if_pf_status).strip().upper() in valid_movement_terminals or
                _is_valid_ts_movement(cf_if_time) or
                _is_valid_ts_movement(if_pf_time)
            )

            both_movements_done = (
                str(cf_if_status).strip().upper() == "DONE"
                and str(if_pf_status).strip().upper() == "DONE"
            )
            if both_movements_done:
                discovery_bq = "yes" if str(tag_status_discovery).strip().upper() in ("YES", "TRUE") else "no"
            elif is_moved:
                # Single movement, SNOOZED, MARKED_IRRELEVANT, ESCALATED, etc. -> mark 'no'
                discovery_bq = "no"
            else:
                discovery_bq = ""

            raw_soup_49k = str(scrappingBeautySoup)[:49000]
            tag_status_review = ""
            feed_check_result = AI_Engine_Output_Result[52] if len(AI_Engine_Output_Result) > 52 else ""
            is_feed_rejected = feed_check_result.strip().lower().startswith("no")
            if is_feed_rejected:
                cf_if_status = "No"
                if_pf_status = "No"

            manual_needed = needs_manual_curation(
                tc_status=tc_status,
                raw_data=(
                    home_body
                    or scrappingBeautySoup
                    or (f"{sd_text}\n{ld_text}" if safe_str(tc_status).strip().upper() in ("DONE", "SUCCESS") and sd_text and ld_text else "")
                ),
                summary_status=summary_status,
                sd_text=sd_text,
                ld_text=ld_text,
                output_data_if=output_data_if,
                industry_funnel_id=output_data_if_id,
                final_feed_id=final_feed_id,
                is_feed_rejected=is_feed_rejected,
                output_data_feed=output_data_feed,
                cf_if_status=cf_if_status,
            )
            hashtags_combined = _format_added_hashtags_col(
                tag_status_if, tag_status_pf, tag_status_discovery, discovery_bq
            )
            cf_if_col_val = "Yes" if str(cf_if_status).strip().upper() in ("DONE", "YES") else "No"
            if_pf_col_val = "Yes" if str(if_pf_status).strip().upper() in ("DONE", "YES") else "No"
            hashtags_added_ok = hashtags_combined not in ("", "No", "NO")
            eligible_cpt_val = (
                "Yes"
                if (
                    sd_text
                    and ld_text
                    and "content insufficient" not in sd_text.lower()
                    and output_data_if
                    and output_data_feed
                    and cf_if_col_val == "Yes"
                    and if_pf_col_val == "Yes"
                    and hashtags_added_ok
                )
                else "No"
            )

            from common.cpt_extractor import (
                compute_cdp_needs_manual,
                execute_cpt_write_api,
                extract_company_data_points,
            )
            existing_cdp_map = {
                "company_name": safe_str(rowData[27]),
                "fy": safe_str(rowData[28]),
                "logo": safe_str(rowData[29]),
                "address": safe_str(rowData[30]),
                "linkedin": safe_str(rowData[31]),
                "social_media": safe_str(rowData[32]),
                "email": safe_str(rowData[33]),
                "phone": safe_str(rowData[34]),
                "sd": sd_text,
                "ld": ld_text,
            }
            existing_cdp_complete = bool(orig_an) and (not compute_cdp_needs_manual(existing_cdp_map))
            cdp_clean_text = safe_str(
                locals().get("final_raw_data")
                or locals().get("scrappingBeautySoup")
                or locals().get("body_results")
                or ""
            )
            cdp_data = await extract_company_data_points(
                session,
                scrape_target_domain or domain,
                cdp_clean_text,
                raw_html=raw_html_for_cdp,
            )
            if isinstance(cdp_data, dict) and cdp_data.get("_field_sources"):
                record_cdp_sources(domain, cdp_data.get("_field_sources"))
            if existing_cdp_complete:
                # Preserve verified manual CDP values completed by an IE instead of overwriting with weaker scrapes
                merged_cdp = {
                    k: safe_str(existing_cdp_map.get(k) or cdp_data.get(k))
                    for k in ("company_name", "fy", "logo", "address", "linkedin", "social_media", "email", "phone")
                }
                merged_cdp["sd"] = sd_text
                merged_cdp["ld"] = ld_text
            else:
                merged_cdp = {
                    "company_name": safe_str(cdp_data.get("company_name") or rowData[27]),
                    "fy": safe_str(cdp_data.get("fy") or rowData[28]),
                    "logo": safe_str(cdp_data.get("logo") or rowData[29]),
                    "address": safe_str(cdp_data.get("address") or rowData[30]),
                    "linkedin": safe_str(cdp_data.get("linkedin") or rowData[31]),
                    "social_media": safe_str(cdp_data.get("social_media") or rowData[32]),
                    "email": safe_str(cdp_data.get("email") or rowData[33]),
                    "phone": safe_str(cdp_data.get("phone") or rowData[34]),
                    "sd": sd_text,
                    "ld": ld_text,
                }
            cdp_manual_needed = compute_cdp_needs_manual(merged_cdp)

            # Write Company Data Points to Tracxn regardless of Curation state;
            # Type C publishes directly; Type A/B defer 'Published' until SS Col S == 'Done'.
            from common.ss_handoff import is_feed_type_c
            is_type_c_direct = is_feed_type_c(final_feed_id, final_feed_name)
            is_vdtrxn_row = domain.lower().endswith(".vdtrxn")
            direct_pub_flag = bool(eligible_cpt_val == "Yes" and is_type_c_direct and not is_vdtrxn_row)
            cpt_write_ok = False
            cpt_status_note = ""
            if not cdp_manual_needed and domain_profile_id:
                cpt_tags = [
                    t.strip()
                    for t in hashtags_combined.split(",")
                    if t.strip() and t.strip().lower() not in ("no", "none", "yes", "failed")
                ]
                cpt_res = await execute_cpt_write_api(
                    session=session,
                    domain=domain,
                    domain_profile_id=domain_profile_id,
                    cdp_data=merged_cdp,
                    publish_eligible=direct_pub_flag,
                    hashtags=cpt_tags or None,
                )
                cpt_status_note = str(cpt_res.get("status") or "")
                cpt_write_ok = bool(cpt_res.get("ok")) and cpt_status_note in ("UPDATED", "PUBLISHED", "ALREADY_PUBLISHED")
                if not cpt_res.get("ok") and cpt_status_note not in ("DISABLED", "MISSING_TOKEN"):
                    logging.warning(f"CPT Write API non-OK for {domain}: {cpt_res}")

            existing_pub_status = safe_str(rowData[35]).strip()
            existing_curation_type = safe_str(rowData[36]).strip()
            if manual_needed and cdp_manual_needed:
                curation_type_val = "Both"
            elif manual_needed:
                curation_type_val = existing_curation_type if existing_curation_type in ("Both", "Curation") else "Curation"
            elif cdp_manual_needed:
                curation_type_val = "Company Data Points"
            else:
                curation_type_val = ""

            if existing_pub_status.lower() == "rejected":
                published_status = existing_pub_status
                curation_type_val = orig_ak
                manual_work_val = orig_al
            elif manual_needed or cdp_manual_needed:
                published_status = existing_pub_status if existing_pub_status.lower() not in ("published", "ready to pub") else ""
                manual_work_val = resolve_preserved_manual_work(
                    orig_al,
                    manual_needed=manual_needed,
                    cdp_manual_needed=cdp_manual_needed,
                    orig_am=orig_am,
                    orig_an=orig_an,
                )
            elif eligible_cpt_val == "Yes" and not cpt_write_ok:
                if cpt_status_note in ("SAME_AS", "Company_FY after oldest funding"):
                    published_status = cpt_status_note
                else:
                    published_status = existing_pub_status if existing_pub_status.lower() not in ("published", "ready to pub", "already_published") else ""
                curation_type_val = "Company Data Points"
                manual_work_val = resolve_preserved_manual_work(
                    orig_al,
                    manual_needed=False,
                    cdp_manual_needed=True,
                    orig_am=orig_am,
                    orig_an=orig_an,
                )
            else:
                if eligible_cpt_val == "Yes" and cpt_write_ok:
                    if cpt_status_note == "ALREADY_PUBLISHED":
                        published_status = "ALREADY_PUBLISHED"
                    else:
                        published_status = (
                            "Published"
                            if (existing_pub_status.lower() == "published" or (is_type_c_direct and not is_vdtrxn_row))
                            else "Ready to Pub"
                        )
                else:
                    published_status = (
                        existing_pub_status
                        if existing_pub_status
                        else ("Completed" if both_movements_done else "")
                    )
                if published_status in ("Published", "ALREADY_PUBLISHED", "Ready to Pub", "Rejected", "SAME_AS"):
                    curation_type_val = orig_ak
                    manual_work_val = orig_al
                else:
                    manual_work_val = ""

            if published_status in ("Published", "ALREADY_PUBLISHED", "Ready to Pub", "Rejected", "SAME_AS"):
                am_an_update = [orig_am, orig_an]
                sync_cdp_ie = False
            elif (not manual_needed) and cdp_manual_needed and orig_an:
                am_an_update = [orig_am, orig_an]
                sync_cdp_ie = True
            elif manual_needed:
                am_an_update = [orig_am, orig_an]
                sync_cdp_ie = False
            else:
                am_an_update = [orig_am, orig_an]
                sync_cdp_ie = False

            # Stamp Col F (Engine Clear Time) ONLY after the domain is published
            if mode == "full" and published_status == "Published":
                finishing_time_Format = datetime.datetime.now()
                engineClearedTime = safe_str(rowData[5]).strip() or finishing_time_Format.strftime("%d/%b/%Y %H:%M:%S")
                engineTimeTaken = (finishing_time_Format - picking_time_Format).total_seconds()
                if not engineClearedStatus:
                    engineClearedStatus = "Published"
            else:
                engineClearedTime = safe_str(rowData[5]).strip()
                engineTimeTaken = ""

            # Exact 34-column Console update slice: Cols E..AL (indices 4..37)
            full_write_row = [
                enginePickedTime,                           # Col 4  (E): Engine Pick Time
                engineClearedTime,                          # Col 5  (F): Engine Clear Time
                scrape_pick_time,                           # Col 6  (G): Scraping Pick Time
                scrape_clear_time,                          # Col 7  (H): Scraping Clear Time
                tc_status or "Done",                        # Col 8  (I): Scraping Status
                scrape_type or (f"Working + Able to scrap ({len(home_body):,} chars)" if home_body else ""),  # Col 9  (J): Type
                tc_error_code,                              # Col 10 (K): Error - Code
                tc_error_reason,                            # Col 11 (L): Error - Reason
                sd_text,                                    # Col 12 (M): SD
                ld_text,                                    # Col 13 (N): LD
                output_data_if,                             # Col 14 (O): Industry Prediction (Number)
                output_data_if_name,                        # Col 15 (P): Industry Prediction (Name)
                output_data_if_id,                          # Col 16 (Q): Industry Funnel ID
                output_data_feed,                           # Col 17 (R): Feed Prediction (Number)
                final_feed_name,                            # Col 18 (S): Feed Name
                final_feed_id,                              # Col 19 (T): Feed ID
                feed_check_result,                          # Col 20 (U): Feed Verification (SR/SS Prompts)
                final_pub_funnel_name,                      # Col 21 (V): Publish Funnel Name
                final_pub_funnel_id,                        # Col 22 (W): Publish Funnel ID
                cf_if_col_val,                              # Col 23 (X): CF->IF Movement
                if_pf_col_val,                              # Col 24 (Y): IF->PF Movement
                hashtags_combined,                          # Col 25 (Z): Hashtags Added
                eligible_cpt_val,                           # Col 26 (AA): Eligible for CPT?
                merged_cdp["company_name"],                 # Col 27 (AB): Company Name
                merged_cdp["fy"],                           # Col 28 (AC): FY
                merged_cdp["logo"],                         # Col 29 (AD): Logo
                merged_cdp["address"],                      # Col 30 (AE): Address
                merged_cdp["linkedin"],                     # Col 31 (AF): Linkedin
                merged_cdp["social_media"],                 # Col 32 (AG): Social Media
                merged_cdp["email"],                        # Col 33 (AH): Email
                merged_cdp["phone"],                        # Col 34 (AI): Phone
                published_status,                           # Col 35 (AJ): Status (Published)
                curation_type_val,                          # Col 36 (AK): Curation Type
                manual_work_val,                            # Col 37 (AL): Manual Work to be done
            ]
            AI_Engine_Result_Array.append(full_write_row)
            write_start_col = 5

            # Save completed row to local CSV cache for redundancy & future runs
            LOCAL_CACHE.save_record(domain, {
                "enginePickedTime": enginePickedTime,
                "engineClearedTime": engineClearedTime,
                "engineClearedStatus": engineClearedStatus,
                "engineTimeTaken": engineTimeTaken,
                "tc_job_id": tc_job_id,
                "tc_job_gen_time": tc_job_gen_time,
                "tc_status": tc_status,
                "tc_final_url": tc_final_url,
                "tc_s3_html": tc_s3_html,
                "tc_s3_markdown": tc_s3_markdown,
                "tc_http_status": tc_http_status,
                "tc_signals": tc_signals,
                "tc_error_code": tc_error_code,
                "tc_error_reason": tc_error_reason,
                "scrappingBeautySoup": raw_soup_49k,
                "summary_status": summary_status,
                "output_data_summery": output_data_summery,
                "output_data_if": output_data_if,
                "output_data_if_name": output_data_if_name,
                "output_data_if_id": output_data_if_id,
                "output_data_if_validation": output_data_if_validation,
                "output_data_feed": output_data_feed,
                "final_feed_name": final_feed_name,
                "final_feed_id": final_feed_id,
                "feed_verification": feed_check_result,
                "feed_verification_attempts": safe_str(
                    AI_Engine_Output_Result[53] if len(AI_Engine_Output_Result) > 53 else ""
                ),
                "final_pub_funnel_name": final_pub_funnel_name,
                "final_pub_funnel_id": final_pub_funnel_id,
                "cf_if_status": cf_if_status,
                "cf_if_time": cf_if_time,
                "if_pf_status": if_pf_status,
                "if_pf_time": if_pf_time,
                "tag_status_if": tag_status_if,
                "tag_status_pf": tag_status_pf,
                "discovery_bq": discovery_bq,
                "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
            })

            if write_to_sheet and full_write_row:
                await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, [full_write_row], row, write_start_col)
                if am_an_update[0] != orig_am:
                    await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, [[am_an_update[0]]], row, 39)

            updated_row_38 = (list(rowData[:4]) + list(full_write_row))[:38]
            return {
                "tc_status": tc_status,
                "domain": domain,
                "row": row,
                "tc_job_id": tc_job_id,
                "rowData": updated_row_38,
                "body": body_results,
                "write_data": full_write_row,
                "start_col": write_start_col,
                "orig_am": orig_am,
                "orig_an": orig_an,
                "am_an_update": am_an_update,
                "sync_cdp_ie": sync_cdp_ie,
                "cdp_ie_payload": {
                    "sd": sd_text,
                    "ld": ld_text,
                    "industry_name": output_data_if_name,
                    "industry_funnel_id": output_data_if_id,
                    "feed_name": final_feed_name,
                    "feed_id": final_feed_id,
                } if sync_cdp_ie else None,
            }

        except Exception as e:
            logging.error(f"Error processing {domain}: {e}")
            return None
        
async def reconcile_existing_tech_crawler_jobs(
    session,
    rows,
    client,
    SHEET_ID,
    sheet_name,
    start_row_num=3,
    sheet_write_queue=None,
    domain_queue=None,
    batch_size=50
):
    return []
    candidates = []
    for idx, r in enumerate(rows):
        if not r or len(r) <= 1 or not safe_str(r[1]).strip():
            continue
        if is_row_fully_completed(r):
            continue
        if len(r) < TOTAL_SCHEMA_COLUMNS:
            r = list(r) + [""] * (TOTAL_SCHEMA_COLUMNS - len(r))
        dom_norm = normalize_domain(safe_str(r[1]).strip())
        cached_rec = LOCAL_CACHE.get(dom_norm) or {}
        tc_job_id = safe_str(cached_rec.get("tc_job_id", "")).strip()
        tc_status = safe_str(r[8]).strip().upper()
        scraped = safe_str(cached_rec.get("scrappingBeautySoup", "")).strip()
        summary = safe_str(r[12]).strip()
        if tc_job_id and not scraped and tc_status not in ("SUCCESS", "DONE") and not summary:
            candidates.append((start_row_num + idx, r))

    if not candidates:
        return []

    pre_tc_scraped = sum(1 for r in rows if len(r) > 8 and safe_str(r[8]).strip().upper() in ("SUCCESS", "DONE"))
    pre_tc_failed = sum(1 for r in rows if len(r) > 8 and safe_str(r[8]).strip().upper() in ("FAILED", "DEAD", "NO_CONTENT", "HTTP_404", "TIMEOUT"))
    pre_tc_completed = min(len(rows), pre_tc_scraped + pre_tc_failed)

    total_candidates = len(candidates)
    logging.info(f"🔄 Startup Sweep: Reconciling {total_candidates} pending Tech Crawler jobs in batches of {batch_size}...")

    tc_client = TechCrawlerClient(token_rotator=TRACXN_KEY_MANAGER) if 'TRACXN_KEY_MANAGER' in globals() else TechCrawlerClient(token=Tracxn_API_Token)
    reconcile_sem = asyncio.Semaphore(10)
    pending_retained = []
    resolved_success = 0
    resolved_failed = 0

    num_batches = (total_candidates + batch_size - 1) // batch_size

    for b_idx in range(num_batches):
        if os.path.exists(STOP_FILE):
            logging.warning("Cutoff or stop requested during Tech Crawler bulk sweep. Halting sweep.")
            break

        batch = candidates[b_idx * batch_size : (b_idx + 1) * batch_size]
        batch_num = b_idx + 1

        async def _check_one_candidate(r_num, row_data):
            async with reconcile_sem:
                await asyncio.sleep(0.05)
                domain = row_data[0]
                rec = LOCAL_CACHE.get_record(domain)
                # If already scraped or completed by a concurrent foreground worker, skip
                already_raw = safe_str(row_data[29]).strip()
                if already_raw or (isinstance(rec, dict) and (rec.get("scrappingBeautySoup") or rec.get("tc_status") in ("SUCCESS", "FAILED"))):
                    return ("SKIP", r_num, None, None)

                job_id = row_data[21]
                c_ts = None
                tc_job_gen_time = safe_str(row_data[22]).strip()

                # If Tech Crawler job is not yet created, generate it now
                if not job_id and domain:
                    if False:
                        logging.info(f"⏰ [Pre-Cutoff Wind-Down] Skipping new Tech Crawler job generation for {domain}")
                        return ("SKIP", r_num, None, None)
                    job_id = await tc_client.generate_job_id(session, domain)
                    if not job_id:
                        logging.warning(f"Failed to generate Tech Crawler job for {domain}")
                        return ("SKIP", r_num, None, None)
                    tc_job_gen_time = datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                    c_ts = time.time()
                    row_data[20] = "DONE"
                    row_data[21] = job_id
                    row_data[22] = tc_job_gen_time
                    row_data[23] = "PROCESSING"
                    initial_slice = [
                        "DONE", job_id, tc_job_gen_time, "PROCESSING", "", "", "", "", "", "", tc_job_gen_time, "", "", ""
                    ]
                    LOCAL_CACHE.save_record(domain, {
                        "tc_job_id": job_id,
                        "tc_job_gen_time": tc_job_gen_time,
                        "tc_status": "PROCESSING",
                        "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                    })
                    # Track once in case it resolved instantaneously
                    try:
                        track_res = await tc_client.track_job_id(session, job_id)
                        if track_res.get("status") == "SUCCESS" and track_res.get("s3_markdown"):
                            signed_url = await tc_client.get_signed_s3_url(session, track_res["s3_markdown"])
                            if signed_url:
                                md = await tc_client.fetch_raw_markdown(session, signed_url)
                                if md:
                                    row_data[20] = "DONE"
                                    row_data[23] = "SUCCESS"
                                    if track_res.get("final_url"): row_data[24] = track_res["final_url"]
                                    if track_res.get("s3_html"): row_data[25] = track_res["s3_html"]
                                    row_data[26] = track_res["s3_markdown"]
                                    if track_res.get("http_status"): row_data[27] = str(track_res["http_status"])
                                    if track_res.get("signals"): row_data[28] = str(track_res["signals"])
                                    row_data[29] = md
                                    sheet_slice = [
                                        "DONE", job_id, tc_job_gen_time, "SUCCESS", row_data[24],
                                        row_data[25], row_data[26], row_data[27], row_data[28],
                                        md[:49000], tc_job_gen_time, row_data[24], "", ""
                                    ]
                                    LOCAL_CACHE.save_record(domain, {
                                        "tc_job_id": job_id,
                                        "tc_status": "SUCCESS",
                                        "tc_final_url": row_data[24],
                                        "tc_s3_html": row_data[25],
                                        "tc_s3_markdown": row_data[26],
                                        "tc_http_status": row_data[27],
                                        "tc_signals": row_data[28],
                                        "scrappingBeautySoup": md,
                                        "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                                    })
                                    return ("SUCCESS", r_num, sheet_slice, row_data)
                    except Exception:
                        pass
                    return ("NEW_JOB", r_num, initial_slice, {
                        "domain": domain,
                        "row": r_num,
                        "tc_job_id": job_id,
                        "tc_job_gen_time": tc_job_gen_time,
                        "created_timestamp": c_ts,
                        "rowData": row_data
                    })

                if tc_job_gen_time:
                    try:
                        c_ts = datetime.datetime.strptime(tc_job_gen_time, "%d/%b/%Y %H:%M:%S").timestamp()
                    except Exception:
                        c_ts = None
                if c_ts is None:
                    c_ts = time.time()

                age_sec = time.time() - c_ts
                is_over_3hr = age_sec >= (3 * 3600)

                try:
                    track_res = await tc_client.track_job_id(session, job_id)
                    status = track_res.get("status")

                    if status == "SUCCESS" and track_res.get("s3_markdown"):
                        signed_url = await tc_client.get_signed_s3_url(session, track_res["s3_markdown"])
                        if signed_url:
                            md = await tc_client.fetch_raw_markdown(session, signed_url)
                            if md:
                                row_data[20] = "DONE"
                                row_data[23] = "SUCCESS"
                                if track_res.get("final_url"): row_data[24] = track_res["final_url"]
                                if track_res.get("s3_html"): row_data[25] = track_res["s3_html"]
                                row_data[26] = track_res["s3_markdown"]
                                if track_res.get("http_status"): row_data[27] = str(track_res["http_status"])
                                if track_res.get("signals"): row_data[28] = str(track_res["signals"])
                                row_data[29] = md
                                LOCAL_CACHE.save_record(domain, {
                                    "tc_job_id": job_id,
                                    "tc_status": "SUCCESS",
                                    "tc_final_url": row_data[24],
                                    "tc_s3_html": row_data[25],
                                    "tc_s3_markdown": row_data[26],
                                    "tc_http_status": row_data[27],
                                    "tc_signals": row_data[28],
                                    "scrappingBeautySoup": md,
                                    "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                                })
                                sheet_slice = [
                                    "DONE", job_id, tc_job_gen_time, "SUCCESS", row_data[24],
                                    row_data[25], row_data[26], row_data[27], row_data[28],
                                    md[:49000], tc_job_gen_time, row_data[24], "", ""
                                ]
                                return ("SUCCESS", r_num, sheet_slice, row_data)

                    # If still in PROCESSING and not yet timed out (< 3 hours old):
                    # Retain in pending_tech_crawler_jobs for periodic monitoring loop
                    if status in ("", "PROCESSING") and not is_over_3hr:
                        return ("RETAIN", r_num, None, {
                            "domain": domain,
                            "row": r_num,
                            "tc_job_id": job_id,
                            "tc_job_gen_time": tc_job_gen_time,
                            "created_timestamp": c_ts,
                            "rowData": row_data
                        })

                    # Otherwise, job is terminal FAILED or has timed out (>= 3 hours):
                    err_c, err_r = extract_tc_error_details(track_res)
                    err_code = err_c or "FAILED"
                    err_reason = err_r or ("TIMEOUT_3HR" if is_over_3hr else "NO_USABLE_CONTENT")
                    row_data[20] = "DONE"
                    row_data[23] = "FAILED"
                    row_data[32] = err_code
                    row_data[33] = err_reason
                    LOCAL_CACHE.save_record(domain, {
                        "tc_job_id": job_id,
                        "tc_status": "FAILED",
                        "tc_error_code": err_code,
                        "tc_error_reason": err_reason,
                        "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                    })
                    sheet_slice = [
                        "DONE", job_id, tc_job_gen_time, "FAILED", "", "", "", "", "", "", tc_job_gen_time, "", err_code, err_reason
                    ]
                    return ("FAILED", r_num, sheet_slice, None)

                except Exception as e:
                    logging.debug(f"Error checking candidate {job_id} for {domain}: {e}")
                    err_code = "FAILED"
                    err_reason = str(e)
                    row_data[20] = "DONE"
                    row_data[23] = "FAILED"
                    row_data[32] = err_code
                    row_data[33] = err_reason
                    LOCAL_CACHE.save_record(domain, {
                        "tc_job_id": job_id,
                        "tc_status": "FAILED",
                        "tc_error_code": err_code,
                        "tc_error_reason": err_reason,
                        "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                    })
                    sheet_slice = [
                        "DONE", job_id, tc_job_gen_time, "FAILED", "", "", "", "", "", "", tc_job_gen_time, "", err_code, err_reason
                    ]
                    return ("FAILED", r_num, sheet_slice, None)

        tasks = [_check_one_candidate(r_num, r) for r_num, r in batch]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for res in results:
            if res and not isinstance(res, Exception):
                outcome, r_num, sheet_slice, item = res
                if outcome == "SKIP":
                    continue
                target_col_cand = 21
                if outcome == "SUCCESS":
                    resolved_success += 1
                    if sheet_write_queue:
                        await sheet_write_queue.put((r_num, target_col_cand, sheet_slice))
                    elif client:
                        try: await write_sheet_data(client, SHEET_ID, sheet_name, [sheet_slice], r_num, target_col_cand)
                        except Exception: pass
                    if domain_queue is not None and item:
                        idx = r_num - start_row_num
                        await domain_queue.put((idx, item))
                        logging.info(f"⚡ [Auto Re-Queue] Newly scraped domain '{item[0]}' from row {r_num} fed into NIM pipeline")
                elif outcome == "FAILED":
                    resolved_failed += 1
                    if sheet_write_queue:
                        await sheet_write_queue.put((r_num, target_col_cand, sheet_slice))
                    elif client:
                        try: await write_sheet_data(client, SHEET_ID, sheet_name, [sheet_slice], r_num, target_col_cand)
                        except Exception: pass
                elif outcome in ("RETAIN", "NEW_JOB") and item:
                    if outcome == "NEW_JOB" and sheet_slice:
                        if sheet_write_queue:
                            await sheet_write_queue.put((r_num, target_col_cand, sheet_slice))
                        elif client:
                            try: await write_sheet_data(client, SHEET_ID, sheet_name, [sheet_slice], r_num, target_col_cand)
                            except Exception: pass
                    pending_retained.append(item)

        processed_so_far = min((b_idx + 1) * batch_size, total_candidates)
        try:
            if os.path.exists(PROGRESS_FILE):
                with open(PROGRESS_FILE, 'r') as pf:
                    pdata = json.load(pf)
                pdata['pending_tc'] = len(pending_retained)
                pdata['stage_details'] = f"Streaming active | Reconciling TC jobs: batch {batch_num}/{num_batches} ({processed_so_far}/{total_candidates} checked | {resolved_success} SUCCESS, {resolved_failed} FAILED)"
                pdata['tc_success'] = pre_tc_scraped + resolved_success
                pdata['scraped_count'] = pre_tc_completed + resolved_success + resolved_failed
                pdata['success'] = pdata['tc_success']
                tmp_path = f"{PROGRESS_FILE}.tmp.{os.getpid()}"
                with open(tmp_path, 'w') as pf:
                    json.dump(pdata, pf)
                os.replace(tmp_path, PROGRESS_FILE)
        except Exception:
            pass
        logging.info(
            f"🔄 Batch {batch_num}/{num_batches} ({len(batch)} jobs) sweep complete: "
            f"+{resolved_success} SUCCESS, +{resolved_failed} FAILED, {len(pending_retained)} pending (<3h)"
        )
        # Yield briefly between batches to prevent CPU spikes and prioritize streaming workers
        await asyncio.sleep(0.5)

    logging.info(
        f"✅ Startup Tech Crawler sweep complete! Total checked: {total_candidates} | "
        f"Resolved to SUCCESS: {resolved_success} | Marked FAILED (>3h): {resolved_failed} | "
        f"Retained for 15m polling loop (<3h): {len(pending_retained)}"
    )
    return pending_retained


async def recheck_unprocessed_tc_failed_candidates(
    session,
    rows,
    client,
    SHEET_ID,
    sheet_name,
    start_row_num=3,
    sheet_write_queue=None,
    domain_queue=None,
    active_waterfall_in_flight=None,
    batch_size=50
) -> int:
    """
    Every 30 minutes:
    Rechecks all failed cases for Tech Crawler with the same job ID that have been received as
    inputs by the waterfall worker but have not yet been processed by it.
    Writes error code to Col AG (idx 32) and error reason to Col AH (idx 33).
    Once AG/AH are populated, these cases need not be retried via TC but only via waterfall scraper.
    If TC succeeded with valid S3 markdown in the meantime, downloads markdown, updates row/cache/sheet to SUCCESS,
    and fast-tracks directly to NIM.
    """
    return 0
    candidates = []
    in_flight = active_waterfall_in_flight or set()
    for idx, r in enumerate(rows):
        if not r or len(r) <= 1 or not safe_str(r[1]).strip():
            continue
        if len(r) < TOTAL_SCHEMA_COLUMNS:
            r = list(r) + [""] * (TOTAL_SCHEMA_COLUMNS - len(r))
        if is_eligible_for_tc_30min_recheck(r, in_flight):
            candidates.append((start_row_num + idx, r))

    if not candidates:
        logging.info("⏰ [30-Min Periodic TC Recheck] No eligible candidate rows found.")
        return 0

    total_candidates = len(candidates)
    logging.info(f"⏰ [30-Min Periodic TC Recheck] Rechecking {total_candidates} eligible rows in batches of {batch_size}...")

    tc_client = TechCrawlerClient(token_rotator=TRACXN_KEY_MANAGER) if 'TRACXN_KEY_MANAGER' in globals() else TechCrawlerClient(token=Tracxn_API_Token)
    recheck_sem = asyncio.Semaphore(15)

    num_batches = (total_candidates + batch_size - 1) // batch_size
    recovered_success = 0
    tagged_terminal_failed = 0

    for b_idx in range(num_batches):
        if os.path.exists(STOP_FILE):
            break

        batch = candidates[b_idx * batch_size : (b_idx + 1) * batch_size]

        async def _check_one(r_num, row_data):
            nonlocal recovered_success, tagged_terminal_failed
            async with recheck_sem:
                domain = row_data[0].strip()
                if not is_eligible_for_tc_30min_recheck(row_data, in_flight):
                    return

                job_id = row_data[21].strip()
                tc_job_gen_time = safe_str(row_data[22]).strip()
                try:
                    track_res = await tc_client.track_job_id(session, job_id)
                    status = track_res.get("status")

                    # Case A: TC succeeded with valid Markdown!
                    if status == "SUCCESS" and track_res.get("s3_markdown"):
                        signed_url = await tc_client.get_signed_s3_url(session, track_res["s3_markdown"])
                        if signed_url:
                            md = await tc_client.fetch_raw_markdown(session, signed_url)
                            if md and len(md.strip()) >= 50:
                                row_data[20] = "DONE"
                                row_data[23] = "SUCCESS"
                                if track_res.get("final_url"): row_data[24] = track_res["final_url"]
                                if track_res.get("s3_html"): row_data[25] = track_res["s3_html"]
                                row_data[26] = track_res["s3_markdown"]
                                if track_res.get("http_status"): row_data[27] = str(track_res["http_status"])
                                if track_res.get("signals"): row_data[28] = str(track_res["signals"])
                                row_data[29] = md
                                row_data[32] = ""
                                row_data[33] = ""
                                LOCAL_CACHE.save_record(domain, {
                                    "tc_job_id": job_id,
                                    "tc_status": "SUCCESS",
                                    "tc_final_url": row_data[24],
                                    "tc_s3_html": row_data[25],
                                    "tc_s3_markdown": row_data[26],
                                    "tc_http_status": row_data[27],
                                    "tc_signals": row_data[28],
                                    "tc_error_code": "",
                                    "tc_error_reason": "",
                                    "scrappingBeautySoup": md,
                                    "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                                })
                                sheet_slice = [
                                    "DONE", job_id, tc_job_gen_time, "SUCCESS", row_data[24],
                                    row_data[25], row_data[26], row_data[27], row_data[28],
                                    md[:49000], tc_job_gen_time, row_data[24], "", ""
                                ]
                                if sheet_write_queue:
                                    await sheet_write_queue.put((r_num, 21, sheet_slice))
                                elif client:
                                    try: await write_sheet_data(client, SHEET_ID, sheet_name, [sheet_slice], r_num, 21)
                                    except Exception: pass
                                recovered_success += 1
                                if domain_queue is not None:
                                    idx = r_num - start_row_num
                                    await domain_queue.put((idx, row_data))
                                    logging.info(f"🎉 [30-Min TC Recheck] Recovered {domain} (row {r_num}) via TC! Enqueued directly to NIM.")
                                return

                    # Case B: TC returned terminal error, HTTP error, or SUCCESS with 0 bytes
                    err_c, err_r = extract_tc_error_details(track_res)
                    if err_c or err_r or status == "FAILED":
                        err_code = err_c or "FAILED"
                        err_reason = err_r or "NO_USABLE_CONTENT"
                        row_data[20] = "DONE"
                        row_data[23] = "FAILED"
                        row_data[32] = err_code
                        row_data[33] = err_reason
                        LOCAL_CACHE.save_record(domain, {
                            "tc_job_id": job_id,
                            "tc_status": "FAILED",
                            "tc_error_code": err_code,
                            "tc_error_reason": err_reason,
                            "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                        })
                        ag_ah_slice = [err_code, err_reason]
                        if sheet_write_queue:
                            await sheet_write_queue.put((r_num, 33, ag_ah_slice))
                        elif client:
                            try: await write_sheet_data(client, SHEET_ID, sheet_name, [ag_ah_slice], r_num, 33)
                            except Exception: pass
                        tagged_terminal_failed += 1
                        logging.debug(f"Tagged row {r_num} ({domain}) with TC error code={err_code}, reason={err_reason}")

                except Exception as ex:
                    logging.debug(f"Error checking candidate {job_id} for {domain}: {ex}")

        tasks = [_check_one(r_num, r) for r_num, r in batch]
        await asyncio.gather(*tasks, return_exceptions=True)

    logging.info(
        f"⏰ [30-Min Periodic TC Recheck Complete] {recovered_success} recovered to SUCCESS, "
        f"{tagged_terminal_failed} tagged with Col AG/AH error details."
    )
    return recovered_success + tagged_terminal_failed



async def _resolve_async_agc(client_or_agc: Any) -> Any:
    """Convert sync gspread.Client or return existing async client/mock cleanly."""
    if client_or_agc is not None and inspect.iscoroutinefunction(getattr(client_or_agc, "open_by_key", None)):
        return client_or_agc
    mgr = await get_gspread_client()
    return await mgr.authorize()


async def reconcile_unexhausted_feed_rejections_before_run(
    client_or_agc: Any,
    sheet_id: str,
    sheet_name: str,
    pf_data: List[List[Any]],
    start_row_num: int = 3,
) -> Dict[str, Any]:
    """
    One-time/self-healing startup reconcile on desktop:
    Finds un-Published rows where Col U starts with 'No' and < 5 attempts have been run,
    cleans any unstarted pending Curation rows from IE Curation sheets (updating Roster Col L:M),
    and resets Main Console AM/AL in memory & sheet so Integrated_Extract_domains retries
    Attempts 2..5 (leaving Done IE work, CDP assignments in AN, and Published rows untouched).
    """
    candidate_indices: Dict[str, int] = {}
    extra_curation_sids: set = set()
    extra_curation_names: set = set()
    for idx, r in enumerate(pf_data):
        dom = safe_str(r[1] if r and len(r) > 1 else "").strip().lower()
        if not dom:
            continue
        cache_rec = LOCAL_CACHE.get_record(dom) if "LOCAL_CACHE" in globals() else None
        if not _is_unexhausted_feed_rejection(r, cache_rec):
            continue
        candidate_indices[dom] = idx
        am_val = safe_str(r[38] if len(r) > 38 else "").strip()
        if am_val:
            m_sid = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", am_val)
            if m_sid:
                extra_curation_sids.add(m_sid.group(1))
            else:
                extra_curation_names.add(am_val)

    if not candidate_indices:
        return {"cleaned_domains": set(), "preserved_done_domains": set(), "ie_removed": set()}

    agc = await _resolve_async_agc(client_or_agc)
    from common.ie_router import cleanup_unexhausted_feed_rejections_from_ie_sheets

    preserved_done: set = set()
    ie_removed: set = set()
    try:
        ie_res = await cleanup_unexhausted_feed_rejections_from_ie_sheets(
            agc,
            set(candidate_indices.keys()),
            extra_curation_sheet_ids=extra_curation_sids,
            extra_curation_names=extra_curation_names,
        )
        preserved_done = set(ie_res.get("already_curated_done") or set())
        ie_removed = set(ie_res.get("removed_domains") or set())
    except Exception as ie_err:
        logging.warning(f"Startup IE Curation cleanup warning: {ie_err}")

    main_updates: List[Dict[str, Any]] = []
    cleaned_domains: set = set()
    for dom, idx in candidate_indices.items():
        if dom in preserved_done:
            continue
        row_ref = pf_data[idx]
        if len(row_ref) < 41:
            row_ref.extend([""] * (41 - len(row_ref)))
        had_al = safe_str(row_ref[37]).strip()
        had_am = safe_str(row_ref[38]).strip()
        row_ref[37] = ""
        row_ref[38] = ""
        cleaned_domains.add(dom)
        if had_al or had_am:
            r_num = start_row_num + idx
            main_updates.append({"range": f"AL{r_num}:AM{r_num}", "values": [["", ""]]})

    if main_updates:
        try:
            sh_main = await agc.open_by_key(sheet_id)
            ws_main = await sh_main.worksheet(sheet_name)
            await ws_main.batch_update(main_updates, value_input_option="USER_ENTERED")
        except Exception as m_err:
            logging.warning(f"Startup Main Console AL:AM cleanup warning: {m_err}")

    logging.info(
        f"🔄 [Feed Retry Startup Reconcile] Queued {len(cleaned_domains)} unexhausted 'No*' domain(s) "
        f"for Attempts 2..5 (IE rows removed: {len(ie_removed)}, Done IE preserved: {len(preserved_done)})."
    )
    return {
        "cleaned_domains": cleaned_domains,
        "preserved_done_domains": preserved_done,
        "ie_removed": ie_removed,
    }


async def Integrated_Extract_domains(
    client,
    SHEET_ID,
    EXTRACTING_SHEET_NAME,
    cache_id_IF_Prediction,
    token_IF_Prediction,
    date_IF_Prediction,
    status_IF_Prediction,
    exp_date_IF_Prediction,
    config_funnel_prompt,
    config_funnel_id_prompt,
    config_funnel_name_prompt,
    config_funnel_name_Feed_Cached_prompt,
    config_funnel_name_Feed_Cached_API_Token,
    config_funnel_name_Feed_Cached_Model,
    config_funnel_name_Feed_Cached_Gen_Date,
    config_funnel_name_Feed_Cached_Final_Status,
    token_rotator,
    start_row_num=3,
    mode="full",
):

    pf_data = await read_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, start_row=start_row_num)

    if mode == "full" and EXTRACTING_SHEET_NAME != IF_EXTRACTING_SHEET_NAME:
        try:
            await resolve_missing_domain_profile_ids_before_run(
                client, SHEET_ID, EXTRACTING_SHEET_NAME, pf_data, start_row_num=start_row_num
            )
        except Exception as dp_err:
            logging.warning(f"Missing Domain Profile ID pre-resolution skipped: {dp_err}")
        try:
            await reconcile_unexhausted_feed_rejections_before_run(
                client, SHEET_ID, EXTRACTING_SHEET_NAME, pf_data, start_row_num=start_row_num
            )
        except Exception as rec_err:
            logging.warning(f"Unexhausted Feed Verification reconciliation skipped: {rec_err}")

    cdp_ie_sync_map: Dict[str, Dict[str, str]] = {}
    extra_cdp_ie_sids: set = set()
    extra_cdp_ie_names: set = set()

    # 🚀 HIGH-SPEED BULK STARTUP CACHE-TO-SHEET SYNC
    # Scan pf_data starting layout for 38-col Console schema

    total_domains = sum(1 for r in pf_data if r and len(r) > 1 and safe_str(r[1]).strip())
    tc_col_idx = 8
    nim_col_idx = 12
    gemini_col_idx = 14
    tracxn_col_idx = 23

    pre_tc_scraped = sum(1 for r in pf_data if len(r) > 8 and safe_str(r[8]).strip().upper() in ("DONE", "SUCCESS"))
    pre_tc_failed = sum(1 for r in pf_data if len(r) > 8 and safe_str(r[8]).strip().upper() == "FAILED")
    pre_tc_completed = min(total_domains, pre_tc_scraped + pre_tc_failed)

    pre_nim_success = sum(1 for r in pf_data if len(r) > 13 and len(safe_str(r[12]).strip()) > 3 and len(safe_str(r[13]).strip()) > 3)
    pre_nim_no_content = sum(1 for r in pf_data if pre_tc_failed and len(r) > 37 and safe_str(r[37]).strip().upper() == "YES" and len(safe_str(r[12] if len(r) > 12 else "").strip()) <= 3)
    pre_nim_completed = min(pre_tc_scraped, pre_nim_success + pre_nim_no_content)

    pre_gemini_if = sum(1 for r in pf_data if len(r) > 14 and safe_str(r[14]).strip())
    pre_gemini_feed = sum(1 for r in pf_data if len(r) > 17 and safe_str(r[17]).strip())
    pre_gemini_completed = max(pre_gemini_if, pre_gemini_feed)

    pre_completed = sum(1 for r in pf_data if is_row_tracxn_movement_completed(r))
    pre_pf_completed = sum(1 for r in pf_data if len(r) > 24 and safe_str(r[24]).strip().upper() in ("DONE", "YES", "TRUE", "MOVED", "MOVED_OUT"))
    pre_eligible_completed = sum(1 for r in pf_data if is_row_eligible_for_next_dept(r))

    processed = 0
    success_count = pre_tc_scraped
    fail_count = 0
    tc_completed_count = pre_tc_completed
    nim_completed_count = pre_nim_completed
    gemini_completed_count = pre_gemini_completed
    tracxn_completed_count = pre_completed
    pf_completed_count = pre_pf_completed
    eligible_completed_count = pre_eligible_completed
    phase_title = f"Phase 1: Initial Crawl & Predictions ({mode})" if mode == "full" else f"Mode: {mode.upper()}"
    update_progress_file(
        tracxn_completed_count, total_domains, success_count, fail_count,
        phase=phase_title,
        stage_details=f"Starting batch processing of {total_domains} rows ({pre_completed} already completed)...",
        pending_tc=0, mode=mode,
        scraped_count=tc_completed_count,
        tc_success=pre_tc_scraped,
        nim_count=nim_completed_count,
        gemini_count=gemini_completed_count,
        tracxn_count=tracxn_completed_count,
        fully_completed=tracxn_completed_count,
        pf_completed=pf_completed_count,
        eligible_completed=eligible_completed_count
    )

    semaphore = asyncio.Semaphore(MAX_WORKERS)
    pending_tech_crawler_jobs = []

    if mode == "phase1":
        target_start_col = 5
        expected_cols = 8
    elif mode == "phase2":
        target_start_col = 5
        expected_cols = 10
    else:
        target_start_col = 5
        expected_cols = 34

    sheet_write_queue = asyncio.Queue(maxsize=2000)

    connector = aiohttp.TCPConnector(
        limit=100,
        limit_per_host=30,
        ttl_dns_cache=300,
        ssl=False
    )
    FLUSH_FILE = os.path.join(os.path.dirname(__file__), ".flush_requested")
    async with aiohttp.ClientSession(headers=mainheaders, connector=connector) as session:
        # Background non-blocking Google Sheets writer
        def _apply_buf_to_pf_data(buf_items):
            for r_num, c_num, val in buf_items:
                idx = r_num - start_row_num
                if 0 <= idx < len(pf_data):
                    row_ref = pf_data[idx]
                    c_idx = c_num - 1
                    vals_list = val if isinstance(val, list) else [val]
                    needed_len = max(38, c_idx + len(vals_list))
                    if len(row_ref) < needed_len:
                        row_ref.extend([""] * (needed_len - len(row_ref)))
                    for offset, cell_val in enumerate(vals_list):
                        row_ref[c_idx + offset] = _sanitize_sheet_cell_value(cell_val)

        async def _flush_sheet_buffer(buf):
            if not buf:
                return

            # Keep in-memory pf_data synchronized so local_sheet.csv reflects every queued update
            _apply_buf_to_pf_data(buf)

            # If Google Sheets is in document-too-large circuit breaker state, skip GSheet writes and record to pending sync
            if GSHEET_CIRCUIT_BREAKER.should_skip_gsheet():
                for r_num, c_num, val in buf:
                    GSHEET_CIRCUIT_BREAKER.record_pending_sync(PENDING_SYNC_FILE, "unknown", r_num, c_num, val)
                if _SHEET_DIR and pf_data:
                    persist_local_sheet_csv(_SHEET_DIR, pf_data)
                return

            batches = group_sheet_write_batches(buf, sanitize_fn=_sanitize_sheet_cell_value, max_group_rows=1000)

            def _record_failed_rows(rows_list, s_r: int, col_n: int) -> None:
                for off, row_vals in enumerate(rows_list):
                    GSHEET_CIRCUIT_BREAKER.record_pending_sync(PENDING_SYNC_FILE, "unknown", s_r + off, col_n, row_vals)
                if _SHEET_DIR and pf_data:
                    persist_local_sheet_csv(_SHEET_DIR, pf_data)

            for start_r, c_num, chunk_rows in batches:
                try:
                    await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, chunk_rows, start_r, c_num)
                    await asyncio.sleep(0.05)
                except Exception as ex:
                    if GSHEET_CIRCUIT_BREAKER.handle_error(ex):
                        _record_failed_rows(chunk_rows, start_r, c_num)
                        return

                    logging.warning(f"Batch write failed for rows {start_r}-{start_r + len(chunk_rows)-1} col {c_num}: {ex}. Trying chunked fallback (5 rows)...")
                    chunk_size = 5
                    for ci in range(0, len(chunk_rows), chunk_size):
                        sub_rows = chunk_rows[ci : ci + chunk_size]
                        sub_start = start_r + ci
                        try:
                            await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, sub_rows, sub_start, c_num)
                            await asyncio.sleep(0.05)
                        except Exception as sub_ex:
                            if GSHEET_CIRCUIT_BREAKER.handle_error(sub_ex):
                                _record_failed_rows(chunk_rows[ci:], sub_start, c_num)
                                return
                            # Isolate individual rows inside failed 5-row chunk so neighbors still persist
                            for r_off, single_row in enumerate(sub_rows):
                                row_idx_1b = sub_start + r_off
                                try:
                                    await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, [single_row], row_idx_1b, c_num, buffer_writes=False)
                                    await asyncio.sleep(0.05)
                                except Exception as row_ex:
                                    if GSHEET_CIRCUIT_BREAKER.handle_error(row_ex):
                                        _record_failed_rows(sub_rows[r_off:], row_idx_1b, c_num)
                                        return
                                    logging.error(f"Single-row write failed for row {row_idx_1b} col {c_num}: {row_ex}")

        async def sheet_writer_worker():
            buffer = []
            last_flush = time.time()
            while True:
                try:
                    try:
                        item = await asyncio.wait_for(sheet_write_queue.get(), timeout=1.0)
                        if item is None:
                            break
                        buffer.append(item)
                        sheet_write_queue.task_done()
                    except asyncio.TimeoutError:
                        pass

                    now = time.time()
                    in_pre_cutoff = False
                    flush_threshold = 50
                    flush_interval = 60.0

                    if buffer and (len(buffer) >= flush_threshold or (now - last_flush) >= flush_interval):
                        await _flush_sheet_buffer(buffer)
                        buffer.clear()
                        last_flush = time.time()
                except Exception as e:
                    logging.error(f"Error in sheet_writer_worker: {e}")

            if buffer:
                await _flush_sheet_buffer(buffer)
                buffer.clear()

        writer_task = asyncio.create_task(sheet_writer_worker())

        # Decoupled SEDA Architecture with NIM Key Allocation:
        # If Nvidia_Feed_Model is active, 3-way equal split (Summary / IF / Feed).
        # Otherwise 60/40 split between Summary and IF.
        raw_keys = token_rotator.keys if token_rotator else list(NIM_HARDCODED_KEYS)
        invalid_pool = set(getattr(token_rotator, "invalid_keys", set())) if token_rotator else set()
        env_sd_keys = [k.strip() for k in os.getenv("NIM_SD_LD_API_KEYS", "").split(",") if k.strip() and k.strip() not in invalid_pool]
        env_if_keys = [k.strip() for k in os.getenv("NIM_IF_API_KEYS", "").split(",") if k.strip() and k.strip() not in invalid_pool]
        env_feed_keys = [k.strip() for k in os.getenv("NIM_FEED_API_KEYS", "").split(",") if k.strip() and k.strip() not in invalid_pool]
        if env_sd_keys or env_if_keys or env_feed_keys:
            summary_keys = env_sd_keys or raw_keys
            if_keys = env_if_keys or raw_keys
            feed_keys = env_feed_keys or if_keys
            feed_rotator = NIMKeyManager(feed_keys) if (Nvidia_Feed_Model and feed_keys) else None
        elif Nvidia_Feed_Model:
            summary_keys, if_keys, feed_keys = split_nim_keys_for_3_stages(raw_keys)
            feed_rotator = NIMKeyManager(feed_keys)
        else:
            summary_keys, if_keys = split_nim_keys_for_stages(raw_keys, summary_ratio=0.6)
            feed_rotator = None
        summary_rotator = NIMKeyManager(summary_keys)
        if_rotator = NIMKeyManager(if_keys)
        logging.info(
            f"⚡ [NIM Key Allocation] Stage 1 Summary Keys: {len(summary_keys)} | "
            f"Stage 2 IF Prediction Keys: {len(if_keys)} | "
            f"Stage 3 Feed Prediction Keys: {len(feed_rotator.keys) if feed_rotator else 0}"
        )

        default_nim_workers = max(2, len(summary_keys) * 2)
        num_nim_workers = min(int(os.getenv("MAX_NIM_WORKERS", str(default_nim_workers))), max(1, len(pf_data)))
        
        # Dynamic Gemini Downstream Concurrency:
        max_gemini_allowed = int(os.getenv("MAX_GEMINI_WORKERS", "50"))
        num_downstream_workers = calculate_dynamic_downstream_workers(
            num_nim_workers=num_nim_workers,
            queue_size=0,
            max_allowed=min(max_gemini_allowed, max(1, len(pf_data)))
        )
        total_sheet_workers = num_nim_workers + num_downstream_workers + 1
        nim_semaphore = asyncio.Semaphore(num_nim_workers)
        downstream_semaphore = asyncio.Semaphore(num_downstream_workers)
        active_waterfall_in_flight = set()

        # Update progress immediately with live dynamic worker counts
        update_progress_file(
            tracxn_completed_count, total_domains, success_count, fail_count,
            phase=phase_title,
            stage_details=f"Pipelined: {nim_completed_count}/{total_domains} summarized | {tracxn_completed_count}/{total_domains} fully completed ({tc_completed_count} resolved)",
            pending_tc=len(pending_tech_crawler_jobs),
            mode=mode,
            scraped_count=tc_completed_count,
            tc_success=success_count,
            nim_count=nim_completed_count,
            gemini_count=gemini_completed_count,
            tracxn_count=tracxn_completed_count,
            active_workers=total_sheet_workers,
            nim_workers=num_nim_workers,
            downstream_workers=num_downstream_workers,
            fully_completed=tracxn_completed_count,
            pf_completed=pf_completed_count
        )

        domain_queue = asyncio.Queue()
        # Fast-Track Prioritization:
        # Tier 0: Uncompleted domains with existing NIM summary ready for immediate Gemini & Tracxn movement
        # Tier 1: Uncompleted domains with existing scraped markdown ready for immediate NIM summarization
        # Tier 2: Uncompleted domains needing initial Tech Crawler job generation or crawling
        # Tier 3: Completed or empty domains (handled quickly by skip)
        presummarized_items = []
        priority_items = []
        regular_items = []
        completed_items = []

        for idx, r in enumerate(pf_data):
            if not r or len(r) <= 1 or not safe_str(r[1]).strip() or is_row_fully_completed(r):
                completed_items.append((idx, r))
                continue

            dom_k = safe_str(r[1]).strip().lower()
            rec_c = LOCAL_CACHE.get_record(dom_k) if "LOCAL_CACHE" in globals() else None
            raw_cached = safe_str(rec_c.get("scrappingBeautySoup", "") if isinstance(rec_c, dict) else "").strip()
            existing_sd = safe_str(r[12]).strip() if len(r) > 12 else ""
            existing_ld = safe_str(r[13]).strip() if len(r) > 13 else ""

            # Tier 0: Valid existing SD & LD ready for IF / Feed / Tracxn
            if len(existing_sd) > 5 and len(existing_ld) > 5:
                presummarized_items.append((idx, r))
            # Tier 1: Cached scraped content ready for NIM summarization
            elif len(raw_cached) >= 50 and raw_cached != "['Website is not working.']":
                priority_items.append((idx, r))
            # Tier 2: Needs Phase 1 scraping (Waterfall Scraper)
            else:
                regular_items.append((idx, r))

        logging.info(
            f"🚀 [Queue Partitioning] {len(presummarized_items)} pre-summarized domains ready for instant Gemini/Tracxn | "
            f"{len(priority_items)} pre-scraped domains fast-tracked for NIM | "
            f"{len(regular_items)} domains queued for Tech Crawler | {len(completed_items)} completed/empty"
        )
        for item in presummarized_items:
            await domain_queue.put(item)
        for item in priority_items:
            await domain_queue.put(item)
        for item in regular_items:
            await domain_queue.put(item)
        for item in completed_items:
            await domain_queue.put(item)

        # Clear partition arrays immediately to free memory of raw data strings
        presummarized_items.clear()
        priority_items.clear()
        regular_items.clear()
        completed_items.clear()

        # Large decoupled queue (maxsize 10000) allows producers to continuously process all domains without blocking on consumer
        summarized_queue = asyncio.Queue(maxsize=10000)
        sweep_task = None
        batch_processed_domains = set()

        # Stage 1: Dedicated NIM Summarizer Producer
        async def nim_producer_worker():
            nonlocal nim_completed_count, tc_completed_count
            while True:
                if os.path.exists(STOP_FILE) or os.path.exists(FLUSH_FILE):
                    break
                try:
                    item = await asyncio.wait_for(domain_queue.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    if sweep_task is not None and sweep_task.done() and domain_queue.empty():
                        break
                    continue
                except asyncio.QueueEmpty:
                    if sweep_task is not None and sweep_task.done():
                        break
                    await asyncio.sleep(0.5)
                    continue

                if item is None:
                    domain_queue.task_done()
                    break

                idx, row = item
                row_number = start_row_num + idx
                domain_str = safe_str(row[1]).strip().lower() if row and len(row) > 1 and row[1] else ""
                if not domain_str:
                    await summarized_queue.put((idx, row, None, True))
                    domain_queue.task_done()
                    continue

                # Pre-scrape Gate: Intra-batch deduplication guard
                if domain_str in batch_processed_domains:
                    logging.info(f"Skipping duplicate domain '{domain_str}' at Row {row_number} (already encountered in batch)")
                    await summarized_queue.put((idx, row, None, True))
                    domain_queue.task_done()
                    continue
                batch_processed_domains.add(domain_str)

                # Pre-scrape Safety Gate: Guard against already published, ready-to-pub, or rejected rows (Col AJ / idx 35)
                pub_status = str(row[35] if len(row) > 35 else "").strip().upper()
                if pub_status in ("PUBLISHED", "READY TO PUB", "REJECTED"):
                    logging.warning(f"🚨 [Pre-Scrape Safety Gate] Skipping terminal '{pub_status}' domain '{domain_str}' at Row {row_number}")
                    await summarized_queue.put((idx, row, None, True))
                    domain_queue.task_done()
                    continue

                if is_row_fully_completed(row) and not is_row_hashtags_missing(row):
                    await summarized_queue.put((idx, row, None, True))
                    domain_queue.task_done()
                    continue

                # Guard RAM to prevent OOM without blocking pure outbound async network I/O on CPU spikes
                if hasattr(SYSTEM_HEALTH, "_psutil"):
                    try:
                        if SYSTEM_HEALTH._psutil.virtual_memory().percent > 85.0:
                            trim_memory()
                            await asyncio.sleep(1.0)
                    except Exception:
                        pass
                domain = safe_str(row[1]).strip()

                try:
                    existing_sd = safe_str(row[12]).strip() if len(row) > 12 else ""
                    existing_ld = safe_str(row[13]).strip() if len(row) > 13 else ""
                    existing_tc_st = safe_str(row[8]).strip().upper() if len(row) > 8 else ""

                    if len(existing_sd) > 5 and len(existing_ld) > 5:
                        stage1_res = {
                            "tc_status": existing_tc_st or "Done",
                            "domain": domain,
                            "row": row_number,
                            "tc_job_id": "",
                            "summary_status": "SUCCESS",
                            "summary": f"SD: {existing_sd}\nLD: {existing_ld}",
                            "rowData": row,
                            "write_data": None,
                            "start_col": None,
                        }
                    else:
                        norm_d = domain.lower()
                        rec_c = LOCAL_CACHE.get_record(norm_d) if "LOCAL_CACHE" in globals() else None
                        raw_cached = safe_str(rec_c.get("scrappingBeautySoup", "") if isinstance(rec_c, dict) else "").strip()
                        is_wf_run = len(raw_cached) < 50
                        if is_wf_run and norm_d:
                            active_waterfall_in_flight.add(norm_d)
                        try:
                            stage1_mode = "phase1" if mode == "phase1" else "phase2"
                            stage1_res = await Integrated_Process_domain(
                                session,
                                domain,
                                row_number,
                                client,
                                nim_semaphore,
                                row,
                                SHEET_ID,
                                EXTRACTING_SHEET_NAME,
                                cache_id_IF_Prediction,
                                token_IF_Prediction,
                                date_IF_Prediction,
                                status_IF_Prediction,
                                exp_date_IF_Prediction,
                                config_funnel_prompt,
                                config_funnel_id_prompt,
                                config_funnel_name_prompt,
                                config_funnel_name_Feed_Cached_prompt,
                                config_funnel_name_Feed_Cached_API_Token,
                                config_funnel_name_Feed_Cached_Model,
                                config_funnel_name_Feed_Cached_Gen_Date,
                                config_funnel_name_Feed_Cached_Final_Status,
                                summary_rotator,
                                mode=stage1_mode,
                                write_to_sheet=False,
                                precomputed_summary=None,
                                token_rotator_if=if_rotator,
                                token_rotator_feed=feed_rotator,
                            )
                        finally:
                            if is_wf_run and norm_d:
                                active_waterfall_in_flight.discard(norm_d)
                    had_nim_at_start = (len(row) > 13 and len(safe_str(row[12]).strip()) > 5 and len(safe_str(row[13]).strip()) > 5)
                    summary_st = safe_str(stage1_res.get("summary_status", "") if isinstance(stage1_res, dict) else "").strip().upper()
                    has_nim_summary = bool(isinstance(stage1_res, dict) and stage1_res.get("summary") and len(safe_str(stage1_res.get("summary")).strip()) > 10)
                    if not had_nim_at_start and (summary_st in ("SUCCESS", "NO_CONTENT", "FAILED_NO_CONTENT") or has_nim_summary):
                        nim_completed_count = min(total_domains, nim_completed_count + 1)
                    if isinstance(stage1_res, dict) and str(stage1_res.get("tc_status", "")).upper() in ("DONE", "SUCCESS", "FAILED"):
                        had_tc_at_start = (len(row) > 8 and safe_str(row[8]).strip().upper() in ("DONE", "SUCCESS", "FAILED"))
                        if not had_tc_at_start:
                            tc_completed_count = min(total_domains, tc_completed_count + 1)
                    if not had_nim_at_start and isinstance(stage1_res, dict) and stage1_res.get("write_data") and stage1_res.get("start_col"):
                        await sheet_write_queue.put((row_number, stage1_res["start_col"], stage1_res["write_data"]))
                    if nim_completed_count % 10 == 0:
                        logging.info(f"⚡ [NIM Producer] {nim_completed_count}/{total_domains} summarized (Buffer: {summarized_queue.qsize()})")
                        update_progress_file(
                            tracxn_completed_count, total_domains, success_count, fail_count,
                            phase=phase_title,
                            stage_details=f"Pipelined: {nim_completed_count}/{total_domains} summarized | {tracxn_completed_count}/{total_domains} fully completed ({tc_completed_count} resolved)",
                            pending_tc=len(pending_tech_crawler_jobs),
                            mode=mode,
                            scraped_count=tc_completed_count,
                            tc_success=success_count,
                            nim_count=nim_completed_count,
                            gemini_count=gemini_completed_count,
                            tracxn_count=tracxn_completed_count,
                            active_workers=total_sheet_workers,
                            nim_workers=num_nim_workers,
                            downstream_workers=num_downstream_workers
                        )
                    await summarized_queue.put((idx, row, stage1_res, False))
                except Exception as ex:
                    logging.error(f"Error in NIM producer for {domain} at row {row_number}: {ex}")
                    await summarized_queue.put((idx, row, ex, False))
                finally:
                    domain_queue.task_done()

        # Stage 2: Paced Gemini Predictions & Tracxn Movements Consumer
        async def downstream_consumer_worker():
            nonlocal processed, success_count, fail_count, gemini_completed_count, tracxn_completed_count, pf_completed_count, eligible_completed_count
            while True:
                if os.path.exists(STOP_FILE):
                    break

                item = await summarized_queue.get()
                if item is None:
                    summarized_queue.task_done()
                    break

                idx, row, stage1_res, is_skip = item
                row_number = start_row_num + idx

                try:
                    if is_skip:
                        continue

                    if os.path.exists(STOP_FILE):
                        continue

                    await SYSTEM_HEALTH.wait_for_resources()
                    domain = safe_str(row[1] if len(row) > 1 else "").strip()

                    async def _populate_cdp_and_write_failed_slice(base_row_arr, raw_html_s1: str, clean_txt_s1: str, st_val: str, err_reason: str):
                        slice_start = target_start_col - 1
                        out_slice = (list(base_row_arr) + [""] * 38)[slice_start : slice_start + expected_cols]
                        if expected_cols == 34:
                            now_ts = datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                            out_slice[0] = out_slice[0] or now_ts
                            # Col F (out_slice[1]: Engine Clear Time) must stay blank until Published
                            out_slice[4] = out_slice[4] or st_val or "Failed"
                            out_slice[19] = "Yes" if str(out_slice[19]).strip().upper() in ("YES", "DONE") else "No"
                            out_slice[20] = "Yes" if str(out_slice[20]).strip().upper() in ("YES", "DONE") else "No"
                            _cur_z = str(out_slice[21]).strip()
                            out_slice[21] = _cur_z if (_cur_z and _cur_z.lower() not in ("no", "none", "failed")) else "No"
                            out_slice[22] = "Yes" if str(out_slice[22]).strip().upper() == "YES" else "No"
                            if err_reason and not out_slice[7]:
                                out_slice[7] = err_reason
                            try:
                                from common.cpt_extractor import (
                                    compute_cdp_needs_manual,
                                    execute_cpt_write_api,
                                    extract_company_data_points,
                                )
                                prof_id = safe_str(base_row_arr[2] if len(base_row_arr) > 2 else "")
                                cdp_lookup_dom = await _resolve_scrape_domain_for_row(
                                    domain, prof_id, session=session
                                )
                                cdp_res = await extract_company_data_points(
                                    session,
                                    cdp_lookup_dom or domain,
                                    clean_txt_s1,
                                    raw_html=raw_html_s1,
                                )
                                if isinstance(cdp_res, dict) and cdp_res.get("_field_sources"):
                                    record_cdp_sources(domain, cdp_res.get("_field_sources"))
                                cdp_fields = ("company_name", "fy", "logo", "address", "linkedin", "social_media", "email", "phone")
                                merged_f = {}
                                for f_off, f_key in enumerate(cdp_fields):
                                    # Cols AB..AI are indices 27..34 in full row -> 23..30 in E..AL slice
                                    val_f = safe_str(cdp_res.get(f_key) or out_slice[23 + f_off])
                                    out_slice[23 + f_off] = val_f
                                    merged_f[f_key] = val_f
                                cdp_needs = compute_cdp_needs_manual(merged_f)
                                if not cdp_needs:
                                    if prof_id:
                                        await execute_cpt_write_api(
                                            session=session,
                                            domain=domain,
                                            domain_profile_id=prof_id,
                                            cdp_data=merged_f,
                                            publish_eligible=False,
                                        )
                                out_slice[32] = "Both" if cdp_needs else "Curation"
                            except Exception as cdp_err:
                                logging.warning(f"CDP extraction error on failed Stage 1 for {domain}: {cdp_err}")
                                out_slice[32] = out_slice[32] or "Curation"
                            orig_al_s1 = safe_str(base_row_arr[37] if len(base_row_arr) > 37 else "")
                            orig_am_s1 = safe_str(base_row_arr[38] if len(base_row_arr) > 38 else "")
                            orig_an_s1 = safe_str(base_row_arr[39] if len(base_row_arr) > 39 else "")
                            out_slice[33] = resolve_preserved_manual_work(
                                orig_al_s1,
                                manual_needed=True,
                                cdp_manual_needed=(out_slice[32] == "Both"),
                                orig_am=orig_am_s1,
                                orig_an=orig_an_s1,
                            )
                        await sheet_write_queue.put((row_number, target_start_col, out_slice))

                    if isinstance(stage1_res, Exception) or stage1_res is None:
                        fail_count += 1
                        await _populate_cdp_and_write_failed_slice(row, "", "", "Failed", "Stage1 scraping/summary exception")
                    elif isinstance(stage1_res, dict) and stage1_res.get("tc_status") == "PROCESSING":
                        pending_tech_crawler_jobs.append(stage1_res)
                        slice_start = target_start_col - 1
                        row_slice = (list(row) + [""] * 38)[slice_start : slice_start + expected_cols]
                        await sheet_write_queue.put((row_number, target_start_col, row_slice))
                    elif mode in ("phase1", "phase2"):
                        success_count += 1
                        write_data = stage1_res.get("write_data") if isinstance(stage1_res, dict) else None
                        if write_data:
                            if len(write_data) < expected_cols:
                                write_data = write_data + [""] * (expected_cols - len(write_data))
                            await sheet_write_queue.put((row_number, target_start_col, write_data[:expected_cols]))
                    else:
                        downstream_row = stage1_res.get("rowData") or row
                        precomputed_sum = stage1_res.get("summary")
                        summary_status = str(stage1_res.get("summary_status", "") if isinstance(stage1_res, dict) else "").strip().upper()

                        # If scraping failed or NIM SD/LD summarization failed, still write 34-col terminal state with Manual Work = Yes
                        if not precomputed_sum or summary_status != "SUCCESS":
                            logging.info(
                                f"Terminal curation routing for {domain} at row {row_number}: "
                                f"No valid NIM summary (tc_status: '{stage1_res.get('tc_status', '')}', summary_status: '{summary_status}')."
                            )
                            s1_raw_html = safe_str(stage1_res.get("raw_html", "") if isinstance(stage1_res, dict) else "")
                            s1_clean_txt = safe_str(precomputed_sum or "")
                            await _populate_cdp_and_write_failed_slice(
                                downstream_row,
                                s1_raw_html,
                                s1_clean_txt,
                                safe_str(stage1_res.get("tc_status") or "Failed"),
                                "",
                            )
                            continue

                        if False:
                            logging.info(f"⏰ [Pre-Cutoff Wind-Down] Skipping prediction for un-summarized domain {domain} to fast-track buffer drain.")
                            continue

                        full_res = await Integrated_Process_domain(
                            session,
                            domain,
                            row_number,
                            client,
                            downstream_semaphore,
                            downstream_row,
                            SHEET_ID,
                            EXTRACTING_SHEET_NAME,
                            cache_id_IF_Prediction,
                            token_IF_Prediction,
                            date_IF_Prediction,
                            status_IF_Prediction,
                            exp_date_IF_Prediction,
                            config_funnel_prompt,
                            config_funnel_id_prompt,
                            config_funnel_name_prompt,
                            config_funnel_name_Feed_Cached_prompt,
                            config_funnel_name_Feed_Cached_API_Token,
                            config_funnel_name_Feed_Cached_Model,
                            config_funnel_name_Feed_Cached_Gen_Date,
                            config_funnel_name_Feed_Cached_Final_Status,
                            summary_rotator,
                            mode="full",
                            write_to_sheet=False,
                            precomputed_summary=precomputed_sum,
                            precomputed_raw_html=stage1_res.get("raw_html", ""),
                            precomputed_clean_text=stage1_res.get("clean_text", ""),
                            token_rotator_if=if_rotator,
                            token_rotator_feed=feed_rotator,
                        )

                        if isinstance(full_res, Exception) or full_res is None:
                            fail_count += 1
                            slice_start = target_start_col - 1
                            existing_slice = row[slice_start : slice_start + expected_cols]
                            if len(existing_slice) < expected_cols:
                                existing_slice = existing_slice + [""] * (expected_cols - len(existing_slice))
                            await sheet_write_queue.put((row_number, target_start_col, existing_slice))
                        else:
                            success_count += 1
                            final_write_data = full_res.get("write_data") if isinstance(full_res, dict) else None
                            actual_start_col = full_res.get("start_col", target_start_col) if isinstance(full_res, dict) else target_start_col

                            if final_write_data:
                                updated_row = (list(downstream_row[:4]) + list(final_write_data))[:38]
                                if os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true":
                                    try:
                                        cf_st = str(updated_row[23]).strip().upper() if len(updated_row) > 23 else ""
                                        if_pf_st = str(updated_row[24]).strip().upper() if len(updated_row) > 24 else ""
                                        already_resolved = (
                                            (cf_st == "DONE" and if_pf_st == "DONE") or
                                            (len(updated_row) > 37 and str(updated_row[37]).strip().upper() == "YES")
                                        )
                                        if not already_resolved:
                                            rev_res = await Process_Review_domain(
                                                session, updated_row, row_number, client, downstream_semaphore,
                                                SHEET_ID, EXTRACTING_SHEET_NAME, write_to_sheet=False
                                            )
                                            if rev_res and not isinstance(rev_res, Exception) and len(rev_res) == expected_cols:
                                                final_write_data = rev_res
                                    except Exception as rev_err:
                                        logging.warning(f"Domain real-time review warning for {domain}: {rev_err}")

                            if final_write_data and len(final_write_data) == expected_cols:
                                await sheet_write_queue.put((row_number, actual_start_col, final_write_data))
                            elif final_write_data:
                                if len(final_write_data) < expected_cols:
                                    final_write_data = final_write_data + [""] * (expected_cols - len(final_write_data))
                                else:
                                    final_write_data = final_write_data[:expected_cols]
                                await sheet_write_queue.put((row_number, actual_start_col, final_write_data))
                            else:
                                slice_start = target_start_col - 1
                                existing_slice = (list(row) + [""] * 38)[slice_start : slice_start + expected_cols]
                                await sheet_write_queue.put((row_number, target_start_col, existing_slice))

                            if isinstance(full_res, dict) and expected_cols == 34:
                                am_an_upd = full_res.get("am_an_update")
                                orig_am_an = [full_res.get("orig_am", ""), full_res.get("orig_an", "")]
                                if isinstance(am_an_upd, list) and len(am_an_upd) == 2:
                                    if am_an_upd[0] != orig_am_an[0]:
                                        await sheet_write_queue.put((row_number, 39, [am_an_upd[0]]))
                                if full_res.get("sync_cdp_ie") and full_res.get("cdp_ie_payload"):
                                    cdp_ie_sync_map[domain.strip().lower()] = full_res["cdp_ie_payload"]
                                    if orig_am_an[1]:
                                        m_an = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", orig_am_an[1])
                                        if m_an:
                                            extra_cdp_ie_sids.add(m_an.group(1))
                                        else:
                                            extra_cdp_ie_names.add(orig_am_an[1])

                            # Live telemetry counter update for resolved domains (38-col schema)
                            if final_write_data:
                                updated_row = (list(row[:4]) + list(final_write_data))[:38]
                                feed_val = (updated_row[18] if len(updated_row) > 18 else "") or (updated_row[17] if len(updated_row) > 17 else "")
                                if_val = (updated_row[15] if len(updated_row) > 15 else "") or (updated_row[14] if len(updated_row) > 14 else "")
                                if str(feed_val).strip() or str(if_val).strip():
                                    had_gem_at_start = bool((len(row) > 15 and safe_str(row[15]).strip()) or (len(row) > 18 and safe_str(row[18]).strip()) or (len(row) > 14 and safe_str(row[14]).strip()) or (len(row) > 17 and safe_str(row[17]).strip()))
                                    if not had_gem_at_start:
                                        gemini_completed_count = min(nim_completed_count, gemini_completed_count + 1)

                                if is_row_eligible_for_next_dept(updated_row) and not is_row_eligible_for_next_dept(row):
                                    eligible_completed_count = min(total_domains, eligible_completed_count + 1)
                                if is_row_tracxn_movement_completed(updated_row):
                                    if not is_row_tracxn_movement_completed(row):
                                        tracxn_completed_count = min(total_domains, tracxn_completed_count + 1)
                                        if len(updated_row) > 24 and safe_str(updated_row[24]).strip().upper() in ("DONE", "YES", "TRUE", "MOVED", "MOVED_OUT"):
                                            pf_completed_count = min(total_domains, pf_completed_count + 1)

                except Exception as d_err:
                    logging.error(f"Error in downstream consumer for {row[1] if row and len(row) > 1 else 'unknown'} at row {row_number}: {d_err}")
                    fail_count += 1
                finally:
                    processed += 1
                    if processed % 15 == 0 or processed == total_domains:
                        update_progress_file(
                            tracxn_completed_count, total_domains, success_count, fail_count,
                            phase=phase_title,
                            stage_details=f"Pipelined: {nim_completed_count}/{total_domains} summarized | {tracxn_completed_count}/{total_domains} fully completed ({tc_completed_count} resolved, {success_count} success)",
                            pending_tc=len(pending_tech_crawler_jobs),
                            mode=mode,
                            scraped_count=tc_completed_count,
                            tc_success=success_count,
                            nim_count=nim_completed_count,
                            gemini_count=gemini_completed_count,
                            tracxn_count=tracxn_completed_count,
                            active_workers=total_sheet_workers,
                            nim_workers=num_nim_workers,
                            downstream_workers=num_downstream_workers,
                            fully_completed=tracxn_completed_count,
                            pf_completed=pf_completed_count,
                            eligible_completed=eligible_completed_count
                        )
                        trim_memory()
                    summarized_queue.task_done()

        # Concurrent Background Sweep: Reconcile all pending Tech Crawler jobs in batches of 50
        async def _run_background_sweep():
            try:
                initial_pending = await reconcile_existing_tech_crawler_jobs(
                    session=session,
                    rows=pf_data,
                    client=client,
                    SHEET_ID=SHEET_ID,
                    sheet_name=EXTRACTING_SHEET_NAME,
                    start_row_num=start_row_num,
                    sheet_write_queue=sheet_write_queue,
                    domain_queue=domain_queue,
                    batch_size=50
                )
                if initial_pending:
                    pending_tech_crawler_jobs.extend(initial_pending)
            except Exception as e:
                logging.error(f"Error in background Tech Crawler sweep: {e}")

        sweep_task = asyncio.create_task(_run_background_sweep())

        # Concurrent Background 30-Minute Recheck for Failed TC Candidates
        async def _run_periodic_tc_30min_recheck():
            CHECK_INTERVAL_SEC = 1800  # 30 minutes
            try:
                while True:
                    if os.path.exists(STOP_FILE):
                        break
                    slept = 0
                    while slept < CHECK_INTERVAL_SEC:
                        if os.path.exists(STOP_FILE):
                            return
                        await asyncio.sleep(5)
                        slept += 5

                    logging.info("⏰ [30-Min Periodic TC Recheck] Scanning for candidate rows...")
                    try:
                        await recheck_unprocessed_tc_failed_candidates(
                            session=session,
                            rows=pf_data,
                            client=client,
                            SHEET_ID=SHEET_ID,
                            sheet_name=EXTRACTING_SHEET_NAME,
                            start_row_num=start_row_num,
                            sheet_write_queue=sheet_write_queue,
                            domain_queue=domain_queue,
                            active_waterfall_in_flight=active_waterfall_in_flight,
                            batch_size=50
                        )
                    except Exception as e:
                        logging.error(f"Error during 30-min TC recheck cycle: {e}")
            except asyncio.CancelledError:
                logging.debug("30-min periodic TC recheck task cancelled.")

        tc_30min_recheck_task = asyncio.create_task(_run_periodic_tc_30min_recheck())

        # Concurrent Background 12:00 AM - 1:00 AM IST 5-Minute Cache ID Refresh Watcher
        async def _run_periodic_cache_id_refresh_watcher():
            nonlocal cache_id_IF_Prediction, token_IF_Prediction, date_IF_Prediction, status_IF_Prediction, exp_date_IF_Prediction
            nonlocal config_funnel_name_Feed_Cached_prompt, config_funnel_name_Feed_Cached_API_Token
            nonlocal config_funnel_name_Feed_Cached_Model, config_funnel_name_Feed_Cached_Gen_Date
            nonlocal config_funnel_name_Feed_Cached_Final_Status

            CHECK_INTERVAL_SEC = 300  # 5 minutes
            logging.info("🕒 [Cache Poller] Gemini Cache ID Refresh Watcher initialized (12:00-1:00 AM IST schedule).")
            last_known_cache_id = cache_id_IF_Prediction
            g_client = get_gspread_client_General() or client

            try:
                while True:
                    if os.path.exists(STOP_FILE):
                        break

                    slept = 0
                    while slept < CHECK_INTERVAL_SEC:
                        if os.path.exists(STOP_FILE):
                            return
                        await asyncio.sleep(5)
                        slept += 5

                    now_ist = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
                    is_window = (now_ist.hour == 0)
                    today_str = now_ist.strftime("%Y-%m-%d")

                    is_stale = (clean_date(date_IF_Prediction) != today_str)

                    if is_window or is_stale:
                        logging.info(f"🔍 [Cache Poller] Checking Config Sheet for updated Gemini Cache IDs (IST: {now_ist.strftime('%H:%M:%S')})...")
                        try:
                            new_cfg = await asyncio.to_thread(load_or_refresh_run_config, g_client, True)
                            if new_cfg:
                                # Keep IF prompt, live funnel maps, and feed mappings dynamically synced with Config Sheet
                                global if_pred_base_prompt, config_feed_num_funnel_map, config_feed_name_funnel_map
                                new_bc = new_cfg.get("basic_config") or {}
                                if new_bc.get("Basic_Prompt_IF_Predctn"):
                                    if_pred_base_prompt = new_bc["Basic_Prompt_IF_Predctn"]
                                fp_refresh = new_cfg.get("funnel_prompts") or {}
                                if fp_refresh.get("FunnelNamePromptMap"):
                                    if isinstance(config_funnel_prompt, dict):
                                        config_funnel_prompt.update(fp_refresh)
                                    if isinstance(config_funnel_id_prompt, dict) and fp_refresh.get("FunnelIdPromptMap"):
                                        config_funnel_id_prompt.clear()
                                        config_funnel_id_prompt.update(fp_refresh["FunnelIdPromptMap"])
                                    if isinstance(config_funnel_name_prompt, dict):
                                        config_funnel_name_prompt.clear()
                                        config_funnel_name_prompt.update(fp_refresh["FunnelNamePromptMap"])
                                fm_refresh = new_cfg.get("feed_mappings") or {}
                                if fm_refresh.get("FeedNumFunnelMap"):
                                    config_feed_num_funnel_map = fm_refresh["FeedNumFunnelMap"]
                                if fm_refresh.get("FeedNameFunnelMap"):
                                    config_feed_name_funnel_map = fm_refresh["FeedNameFunnelMap"]

                                new_cache_id = new_cfg.get("cache_id_IF_Prediction")
                                new_token = new_cfg.get("token_IF_Prediction")

                                # Proactively validate with Gemini API: if at midnight window and < 20h remaining, or invalid, generate fresh 24h cache!
                                min_req = 20.0 if is_window else 12.0
                                fresh_cache_id, was_regen = await asyncio.to_thread(
                                    ensure_valid_gemini_cache,
                                    gc=g_client,
                                    current_cache_id=new_cache_id,
                                    prompt_text=if_pred_base_prompt,
                                    gemini_token=new_token,
                                    min_hours_required=min_req,
                                )

                                if fresh_cache_id and (fresh_cache_id != last_known_cache_id or was_regen):
                                    logging.info(
                                        f"🎉 [Cache Poller] Fresh Gemini Cache ID active and hot-reloaded! "
                                        f"Old: {last_known_cache_id} -> New: {fresh_cache_id}"
                                    )
                                    cache_id_IF_Prediction = fresh_cache_id
                                    token_IF_Prediction = new_token
                                    status_IF_Prediction = "Success"
                                    last_known_cache_id = fresh_cache_id

                                    fp = new_cfg.get("funnel_prompts", {})
                                    if fp.get("Feed_cache_Id"):
                                        config_funnel_name_Feed_Cached_prompt = fp.get("Feed_cache_Id", {})
                                        config_funnel_name_Feed_Cached_API_Token = fp.get("Feed_cache_Info_API_Token", {})
                                        config_funnel_name_Feed_Cached_Model = fp.get("Feed_cache_Info_Model", {})
                                        config_funnel_name_Feed_Cached_Gen_Date = fp.get("Feed_cache_Info_Gen_Date", {})
                                        config_funnel_name_Feed_Cached_Final_Status = fp.get("Feed_cache_Info_Final_Status", {})
                                else:
                                    logging.info(f"⏳ [Cache Poller] Config checked: No newer cache keys yet (current: {last_known_cache_id}). Next check in 5 min.")
                        except Exception as ex_p:
                            logging.warning(f"⚠️ [Cache Poller] Transient error polling Config Sheet: {ex_p}. Will retry in 5 min.")
            except asyncio.CancelledError:
                logging.debug("Cache ID refresh watcher task cancelled.")
            except Exception as e_w:
                logging.error(f"Unexpected error in Cache ID refresh watcher: {e_w}")

        cache_id_watcher_task = asyncio.create_task(_run_periodic_cache_id_refresh_watcher())

        # Launch decoupled Stage 1 (NIM Producer) and Stage 2 (Downstream Consumer) worker pools
        producer_tasks = [asyncio.create_task(nim_producer_worker()) for _ in range(num_nim_workers)]
        consumer_tasks = [asyncio.create_task(downstream_consumer_worker()) for _ in range(num_downstream_workers)]

        # Dynamic Fleet NIM Rebalancing & Concurrency Auto-Scaling
        async def on_fleet_rebalance(new_key_count: int, new_keys: List[str]):
            nonlocal num_nim_workers, num_downstream_workers, total_sheet_workers
            target_nim_workers = min(
                int(os.getenv("MAX_NIM_WORKERS", str(new_key_count * 2))),
                max(1, len(pf_data))
            )
            if target_nim_workers > num_nim_workers:
                diff_nim = target_nim_workers - num_nim_workers
                logging.info(
                    f"🚀 [Fleet NIM Rebalancing Auto-Scale] Scaling UP NIM workers from {num_nim_workers} -> {target_nim_workers} "
                    f"(+{diff_nim} workers, {new_key_count} keys assigned)."
                )
                for _ in range(diff_nim):
                    nim_semaphore.release()
                    producer_tasks.append(asyncio.create_task(nim_producer_worker()))
                num_nim_workers = target_nim_workers

            target_downstream = calculate_dynamic_downstream_workers(
                num_nim_workers=num_nim_workers,
                queue_size=summarized_queue.qsize(),
                max_allowed=min(max_gemini_allowed, max(1, len(pf_data)))
            )
            if target_downstream > num_downstream_workers:
                diff_down = target_downstream - num_downstream_workers
                logging.info(
                    f"🚀 [Fleet Downstream Auto-Scale] Scaling UP downstream workers from {num_downstream_workers} -> {target_downstream} "
                    f"(+{diff_down} workers)."
                )
                for _ in range(diff_down):
                    downstream_semaphore.release()
                    consumer_tasks.append(asyncio.create_task(downstream_consumer_worker()))
                num_downstream_workers = target_downstream

            total_sheet_workers = num_nim_workers + num_downstream_workers + 1
            update_progress_file(
                tracxn_completed_count, total_domains, success_count, fail_count,
                phase=phase_title,
                stage_details=f"Pipelined: {nim_completed_count}/{total_domains} summarized | {tracxn_completed_count}/{total_domains} fully completed ({tc_completed_count} resolved) [Scaled: {new_key_count} keys]",
                pending_tc=len(pending_tech_crawler_jobs),
                mode=mode,
                scraped_count=tc_completed_count,
                tc_success=success_count,
                nim_count=nim_completed_count,
                gemini_count=gemini_completed_count,
                tracxn_count=tracxn_completed_count,
                active_workers=total_sheet_workers,
                nim_workers=num_nim_workers,
                downstream_workers=num_downstream_workers,
                fully_completed=tracxn_completed_count,
                pf_completed=pf_completed_count
            )

        def is_current_nim_done() -> bool:
            return (
                (success_count > 0 and nim_completed_count >= success_count)
                or (total_domains > 0 and nim_completed_count >= total_domains)
            )

        async def _close_queue_when_producers_done():
            while True:
                pending_producers = [t for t in producer_tasks if not t.done()]
                if not pending_producers:
                    break
                await asyncio.gather(*pending_producers, return_exceptions=True)
            for _ in range(len(consumer_tasks) + 10):
                await summarized_queue.put(None)

        async def _await_all_consumers():
            while True:
                pending_consumers = [t for t in consumer_tasks if not t.done()]
                if not pending_consumers:
                    break
                await asyncio.gather(*pending_consumers, return_exceptions=True)

        close_task = asyncio.create_task(_close_queue_when_producers_done())
        await asyncio.gather(close_task, _await_all_consumers())

        if not tc_30min_recheck_task.done():
            tc_30min_recheck_task.cancel()
        if not cache_id_watcher_task.done():
            cache_id_watcher_task.cancel()

        # Ensure background sweep finishes before closing sheet write queue
        if not sweep_task.done():
            logging.info("Domain workers completed; waiting for background Tech Crawler sweep to finish...")
            try:
                await sweep_task
            except Exception as se:
                logging.error(f"Error awaiting background sweep task: {se}")

        # Signal sheet writer worker to flush remaining writes and exit
        await sheet_write_queue.put(None)
        await writer_task

        if cdp_ie_sync_map and mode == "full":
            try:
                from common.ie_router import sync_cdp_ie_rows_after_curation
                agc_cdp = await _resolve_async_agc(client)
                synced_ie_cnt = await sync_cdp_ie_rows_after_curation(
                    agc_cdp,
                    cdp_ie_sync_map,
                    extra_company_sheet_ids=extra_cdp_ie_sids,
                    extra_company_names=extra_cdp_ie_names,
                )
                if synced_ie_cnt:
                    logging.info(f"✅ Synced {synced_ie_cnt} pending CDP IE sheet row(s) after automated Curation passed.")
            except Exception as cdp_sync_err:
                logging.warning(f"CDP IE sync warning after Curation pass: {cdp_sync_err}")

        if _SHEET_DIR and GSHEET_CIRCUIT_BREAKER.should_skip_gsheet() and pf_data:
            persist_local_sheet_csv(_SHEET_DIR, pf_data)

        update_progress_file(
            processed, total_domains, success_count, fail_count,
            phase=phase_title,
            stage_details=f"Streaming completed: {processed}/{total_domains} rows processed",
            pending_tc=len(pending_tech_crawler_jobs),
            mode=mode
        )
        logging.info(
            f"Streaming completed for {processed}/{total_domains} domains (Success: {success_count}, Fail: {fail_count}, Pending TC: {len(pending_tech_crawler_jobs)})"
        )
        trim_memory()

        if pending_tech_crawler_jobs:
            logging.info(
                f"{len(pending_tech_crawler_jobs)} domains still PROCESSING in Tech Crawler. "
                f"Starting 15-minute cadence polling loop (up to 3 hours)..."
            )
            tc_client = TechCrawlerClient(token_rotator=TRACXN_KEY_MANAGER)
            retry_wait_sec = 900  # Constant 15 minutes (900s) per user directive
            MAX_WAIT_SEC = 900

            while pending_tech_crawler_jobs:
                if False:  # 24x7 continuous mode
                    logging.warning("⏰ 11:30 PM IST cutoff reached during Tech Crawler polling. Halting.")
                    break
                if os.path.exists(STOP_FILE):
                    logging.info("Stop requested (.stop_requested found). Exiting Tech Crawler polling loop.")
                    break

                logging.info(
                    f"Waiting {retry_wait_sec // 60} minutes ({retry_wait_sec}s) before re-checking "
                    f"{len(pending_tech_crawler_jobs)} pending Tech Crawler jobs..."
                )
                
                elapsed = 0
                while elapsed < retry_wait_sec:
                    if os.path.exists(STOP_FILE):
                        break
                    remaining_sec = retry_wait_sec - elapsed
                    update_progress_file(
                        processed, total_domains, success_count, fail_count,
                        phase="Tech Crawler Background Polling",
                        stage_details=f"Waiting for {len(pending_tech_crawler_jobs)} crawls to complete (re-check in {remaining_sec}s)",
                        pending_tc=len(pending_tech_crawler_jobs),
                        mode=mode
                    )
                    chunk = min(5, remaining_sec)
                    await asyncio.sleep(chunk)
                    elapsed += chunk

                if os.path.exists(STOP_FILE):
                    logging.info("Stop requested (.stop_requested found). Exiting Tech Crawler polling loop.")
                    break

                update_progress_file(
                    processed, total_domains, success_count, fail_count,
                    phase="Tech Crawler Background Polling",
                    stage_details=f"Checking {len(pending_tech_crawler_jobs)} pending Tech Crawler jobs...",
                    pending_tc=len(pending_tech_crawler_jobs),
                    mode=mode
                )

                still_pending = []
                for item in pending_tech_crawler_jobs:
                    if os.path.exists(STOP_FILE):
                        break
                    if not isinstance(item, dict):
                        continue
                    d = item.get("domain", "")
                    r_num = item.get("row", 0)
                    j_id = item.get("tc_job_id", "")
                    if not d or not j_id:
                        continue
                    orig_row = item.get("rowData") or []

                    try:
                        c_ts = item.get("created_timestamp", time.time())
                        track_res = await tc_client.check_job_status_with_cadence(session, j_id, c_ts)
                        curr_status = track_res.get("status")

                        if curr_status in ("SUCCESS", "FAILED"):
                            logging.info(f"Tech Crawler job {j_id} for {d} resolved with status: {curr_status}")
                            if len(orig_row) < TOTAL_SCHEMA_COLUMNS:
                                orig_row.extend([""] * (TOTAL_SCHEMA_COLUMNS - len(orig_row)))
                            orig_row[8] = "Done" if curr_status == "SUCCESS" else "Failed"
                            orig_row[9] = orig_row[9] or "Tech Crawler"
                            if curr_status == "FAILED":
                                orig_row[10] = safe_str(track_res.get("error_code", ""))
                                orig_row[11] = safe_str(track_res.get("error_reason", ""))
                            await Integrated_Process_domain(
                                session, d, r_num, client, semaphore, orig_row,
                                SHEET_ID, EXTRACTING_SHEET_NAME,
                                cache_id_IF_Prediction, token_IF_Prediction,
                                date_IF_Prediction, status_IF_Prediction,
                                exp_date_IF_Prediction, config_funnel_prompt,
                                config_funnel_id_prompt, config_funnel_name_prompt,
                                config_funnel_name_Feed_Cached_prompt,
                                config_funnel_name_Feed_Cached_API_Token,
                                config_funnel_name_Feed_Cached_Model,
                                config_funnel_name_Feed_Cached_Gen_Date,
                                config_funnel_name_Feed_Cached_Final_Status,
                                token_rotator,
                                created_timestamp=c_ts,
                                mode=mode,
                                token_rotator_if=if_rotator,
                                token_rotator_feed=feed_rotator,
                            )
                            processed += 1
                            success_count += 1
                            remaining_pending = len(still_pending) + (len(pending_tech_crawler_jobs) - 1)
                            update_progress_file(
                                processed, total_domains, success_count, fail_count,
                                phase="Tech Crawler Polling & Processing",
                                stage_details=f"Resolved job for {d} ({remaining_pending} pending)",
                                pending_tc=remaining_pending,
                                mode=mode
                            )
                        else:
                            still_pending.append(item)
                    except Exception as err:
                        logging.error(f"Error polling job {j_id} for {d}: {err}")
                        still_pending.append(item)

                pending_tech_crawler_jobs = still_pending
                if pending_tech_crawler_jobs:
                    retry_wait_sec = 900  # Constant 15 minutes per user directive

#**************************** Domain Rejection + Tagging *********************************

SNOOZE_DURATION = 10
To_Review_TAG_NAME = "domainformanualreview"
COMMENT = "This is a Write API Movement by Gemini"

# Helper: IST time
def get_ist_timestamp():
    try:
        return datetime.datetime.now(IST).strftime("%d/%b/%Y  %H:%M:%S")
    except Exception:
        return datetime.datetime.utcnow().strftime("%d/%b/%Y  %H:%M:%S")

# Async version of your domain logic
async def Process_Review_domain(session, row, row_number, client, semaphore, SHEET_ID, EXTRACTING_SHEET_NAME, write_to_sheet=False):
    try:
        async with semaphore:
            if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
                token = await TRACXN_CLIENT._acquire_token()
            elif 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
                token = await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else TRACXN_KEY_MANAGER.get_token()
            else:
                token = Tracxn_API_Token
            TOKEN = token
            domain = safe_str(row[1] if len(row) > 1 else "").strip()
            domain_profile_id = safe_str(row[2] if len(row) > 2 else "").strip()
            filter_group_id = ""
            filter_id = ""
            cf_central_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None else "5dc559138787070a80be21ba"
            source_funnel_id = cf_central_fid

            output_data_if = safe_str(row[14] if len(row) > 14 else "").strip()
            industry_funnel_id = safe_str(row[16] if len(row) > 16 else "").strip()
            publish_funnel_id = safe_str(row[22] if len(row) > 22 else "").strip()
            tagStatusForIF = ""
            tagStatusForPF = ""
            tagStatusForReview = ""
            cf_if_status = safe_str(row[23] if len(row) > 23 else "").strip()
            cf_if_time = ""
            if_pf_status = safe_str(row[24] if len(row) > 24 else "").strip()
            if_pf_time = ""

            tc_status_val = safe_str(row[8] if len(row) > 8 else "").strip().upper()
            is_truly_unscrapable = (tc_status_val == "FAILED")

            terminal_action = classify_terminal_if_action(output_data_if)
            tag_status_review = tagStatusForReview
            cf_terminal_set = {"DONE", "YES"}
            cf_up_init = str(cf_if_status).strip().upper()
            pf_up_init = str(if_pf_status).strip().upper()
            if is_row_fully_completed(row):
                pass
            elif cf_up_init in cf_terminal_set and pf_up_init in cf_terminal_set:
                pass
            elif is_truly_unscrapable or needs_manual_curation(
                tc_status=tc_status_val,
                raw_data="cached" if tc_status_val in ("DONE", "SUCCESS") else "",
                summary_status="SUCCESS" if (len(row) > 13 and safe_str(row[12]).strip() and safe_str(row[13]).strip()) else "FAILED",
                sd_text=row[12] if len(row) > 12 else "",
                ld_text=row[13] if len(row) > 13 else "",
                output_data_if=output_data_if,
                industry_funnel_id=industry_funnel_id,
                final_feed_id=row[19] if len(row) > 19 else "",
            ):
                # Never snooze or mark irrelevant automatically: preserve for manual curation
                logging.info(f"Process_Review_domain: Preserving {domain} for Manual Curation (no snooze).")
            else:
                logging.info(f"Process_Review_domain: Preserving {domain} for retry (not unscrapable). Bypassing snooze.")

            valid_movement_terminals = {"DONE", "YES", "TRUE", "MOVED", "MOVED_OUT"}
            pf_val = str(if_pf_status).strip().upper()
            cf_val = str(cf_if_status).strip().upper()
            is_moved_row = (cf_val in valid_movement_terminals or pf_val in valid_movement_terminals)

            existing_disc = row[25] if len(row) > 25 else ""
            existing_disc_norm = str(existing_disc or "").strip()
            tags_complete = (
                "bu_llm_industry_prediction" in existing_disc_norm
                and "bu_llm_feed_prediction" in existing_disc_norm
                and Discovery_Processing_TAG_NAME in existing_disc_norm
            )
            if is_moved_row and (not existing_disc_norm or existing_disc_norm.upper() == "NO" or not tags_complete):
                tagStatusForIF, tagStatusForPF, tag_status_discovery, discovery_bq = await sync_post_movement_hashtags_async(
                    domain,
                    cf_if_status,
                    if_pf_status,
                    tagStatusForIF,
                    tagStatusForPF,
                    existing_disc_norm,
                    industry_funnel_id=industry_funnel_id,
                    output_data_if=output_data_if,
                    token=TOKEN,
                    session=session,
                    is_moved=is_moved_row,
                )
            else:
                tag_status_discovery = existing_disc_norm
                discovery_bq = "yes" if existing_disc_norm and existing_disc_norm.upper() != "NO" else ""

            padded = (list(row) + [""] * max(0, 38 - len(row)))[:38]
            if cf_val in valid_movement_terminals:
                padded[23] = "Yes"
            elif cf_val:
                padded[23] = "No"
            if pf_val in valid_movement_terminals:
                padded[24] = "Yes"
            elif pf_val:
                padded[24] = "No"
            hashtags_comb = _format_added_hashtags_col(
                tagStatusForIF, tagStatusForPF, tag_status_discovery, discovery_bq
            )
            if not existing_disc or (hashtags_comb != "No"):
                padded[25] = hashtags_comb
            output_row = padded[4:38]
            write_start = 5

            if write_to_sheet:
                await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, [output_row], row_number, write_start)
            return output_row
    except Exception as e:
        logging.error(f"Error processing row {row_number}: {e}")
        return None


# Entry point
async def Process_Review_Caller(client, mainheaders, SHEET_ID, EXTRACTING_SHEET_NAME, start_row_num=3, mode="full"):
    if os.path.exists(STOP_FILE):
        logging.info("Stop requested before Process_Review_Caller. Skipping.")
        return

    pf_data = await read_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, start_row=start_row_num)

    if mode == "full" and EXTRACTING_SHEET_NAME != IF_EXTRACTING_SHEET_NAME:
        try:
            await resolve_missing_domain_profile_ids_before_run(
                client, SHEET_ID, EXTRACTING_SHEET_NAME, pf_data, start_row_num=start_row_num
            )
        except Exception as dp_err:
            logging.warning(f"Review missing Domain Profile ID pre-resolution skipped: {dp_err}")
        try:
            await reconcile_unexhausted_feed_rejections_before_run(
                client, SHEET_ID, EXTRACTING_SHEET_NAME, pf_data, start_row_num=start_row_num
            )
        except Exception as rec_err:
            logging.warning(f"Unexhausted Feed Verification reconciliation skipped: {rec_err}")

    cdp_ie_sync_map: Dict[str, Dict[str, str]] = {}
    extra_cdp_ie_sids: set = set()
    extra_cdp_ie_names: set = set()
    semaphore = asyncio.Semaphore(MAX_WORKERS)
    batch_size = BATCH_SIZE
    domains_batches = [pf_data[i:i + batch_size] for i in range(0, len(pf_data), batch_size)]

    total_review_domains = len(pf_data)
    review_processed = 0
    review_success = 0
    review_fail = 0

    prev_prog = {}
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, 'r') as f:
                prev_prog = json.load(f)
        except Exception:
            pass
    base_tracxn = prev_prog.get('tracxn_count', 0)
    base_gemini = prev_prog.get('gemini_count', 0)
    base_nim = prev_prog.get('nim_count', 0)
    base_scraped = prev_prog.get('scraped_count', 0)
    base_tc_success = prev_prog.get('tc_success', 0)

    update_progress_file(
        review_processed, total_review_domains, review_success, review_fail,
        phase="Phase 4: Review Write APIs",
        stage_details=f"Starting review processing of {total_review_domains} domains...",
        pending_tc=0,
        mode=mode,
        scraped_count=base_scraped,
        tc_success=base_tc_success,
        nim_count=base_nim,
        gemini_count=base_gemini,
        tracxn_count=base_tracxn + review_success
    )

    connector = aiohttp.TCPConnector(
        limit=100,
        limit_per_host=25,
        ttl_dns_cache=300,
        ssl=False
    )
    async with aiohttp.ClientSession(headers=mainheaders, connector=connector) as session:
        for batch_index, batch in enumerate(domains_batches):
            if False:  # 24x7 continuous mode
                logging.warning("⏰ 11:30 PM IST cutoff reached during Process_Review_Caller. Halting.")
                break
            if os.path.exists(STOP_FILE):
                logging.info("Stop requested during Process_Review_Caller. Halting.")
                break

            await SYSTEM_HEALTH.wait_for_resources()

            tasks_with_index = []
            start_row = start_row_num + batch_index * batch_size  # Adjust for writing

            for row_index, row in enumerate(batch):
                if row and len(row) > 1 and row[1]:
                    tc_chk = safe_str(row[8]).strip().upper() if len(row) > 8 else ""
                    has_sd_ld = len(row) > 13 and bool(safe_str(row[12]).strip()) and bool(safe_str(row[13]).strip())
                    if tc_chk != "FAILED" and not has_sd_ld:
                        tasks_with_index.append((row_index, None))
                        continue
                    task = asyncio.create_task(
                        Process_Review_domain(
                            session, row, start_row + row_index, client, semaphore, SHEET_ID, EXTRACTING_SHEET_NAME, write_to_sheet=False
                        )
                    )
                    tasks_with_index.append((row_index, task))
                else:
                    tasks_with_index.append((row_index, None))

            active_tasks = [t for _, t in tasks_with_index if t is not None]
            if active_tasks:
                await asyncio.gather(*active_tasks, return_exceptions=True)

            batch_output_rows = []
            expected_rev_cols = 3

            for row_index, task in tasks_with_index:
                orig_row = batch[row_index] if row_index < len(batch) else []
                orig_slice = (list(orig_row) + [""] * 38)[23:26]

                if task is None:
                    batch_output_rows.append(orig_slice)
                else:
                    try:
                        res = task.result() if task.done() and not task.cancelled() else None
                    except Exception as err:
                        res = err

                    if isinstance(res, Exception) or res is None:
                        review_fail += 1
                        batch_output_rows.append(orig_slice)
                    else:
                        review_success += 1
                        # Process_Review_domain returns 34 cols (Cols E..AL / idx 4..37); cols X..Z (idx 23..25) are [19:22]
                        slice_to_write = list(res[19:22]) if len(res) >= 22 else orig_slice
                        if len(slice_to_write) < expected_rev_cols:
                            slice_to_write = slice_to_write + [""] * (expected_rev_cols - len(slice_to_write))
                        elif len(slice_to_write) > expected_rev_cols:
                            slice_to_write = slice_to_write[:expected_rev_cols]
                        batch_output_rows.append(slice_to_write)
                review_processed += 1

            if batch_output_rows:
                write_col_rev = 24
                await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, batch_output_rows, start_row, write_col_rev)

            update_progress_file(
                review_processed, total_review_domains, review_success, review_fail,
                phase="Phase 4: Review Write APIs",
                stage_details=f"Batch {batch_index + 1}/{len(domains_batches)}: {review_processed}/{total_review_domains} domains checked",
                pending_tc=0,
                mode=mode,
                scraped_count=base_scraped,
                tc_success=base_tc_success,
                nim_count=base_nim,
                gemini_count=base_gemini,
                tracxn_count=base_tracxn + review_success
            )
            logging.info(f"Completed review batch {batch_index + 1}/{len(domains_batches)} with {len(batch)} domains.")
            trim_memory()

#********************************************************************************************

async def Execute_Phase4_Ingestion_Write_APIs(client, mainheaders, SHEET_ID, EXTRACTING_SHEET_NAME, start_row_num=3):
    """Executes CF->IF and IF->PF Write APIs + Hashtags for rows that have predictions but uncommitted write APIs."""
    if os.path.exists(STOP_FILE):
        return

    pf_data = await read_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, start_row=start_row_num)

    if mode == "full" and EXTRACTING_SHEET_NAME != IF_EXTRACTING_SHEET_NAME:
        try:
            await reconcile_unexhausted_feed_rejections_before_run(
                client, SHEET_ID, EXTRACTING_SHEET_NAME, pf_data, start_row_num=start_row_num
            )
        except Exception as rec_err:
            logging.warning(f"Unexhausted Feed Verification reconciliation skipped: {rec_err}")

    cdp_ie_sync_map: Dict[str, Dict[str, str]] = {}
    extra_cdp_ie_sids: set = set()
    extra_cdp_ie_names: set = set()
    total = len(pf_data)
    semaphore = asyncio.Semaphore(MAX_WORKERS)
    batch_size = BATCH_SIZE
    batches = [pf_data[i:i + batch_size] for i in range(0, total, batch_size)]

    processed = 0
    success = 0
    fail = 0

    prev_prog = {}
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, 'r') as f:
                prev_prog = json.load(f)
        except Exception:
            pass
    base_tracxn = prev_prog.get('tracxn_count', 0)
    base_gemini = prev_prog.get('gemini_count', 0)
    base_nim = prev_prog.get('nim_count', 0)
    base_scraped = prev_prog.get('scraped_count', 0)
    base_tc_success = prev_prog.get('tc_success', 0)

    update_progress_file(
        0, total, 0, 0,
        phase="Phase 4: Ingestion Write APIs",
        stage_details=f"Executing Tracxn Ingestion Write APIs for {total} rows...",
        pending_tc=0,
        mode="phase4",
        scraped_count=base_scraped,
        tc_success=base_tc_success,
        nim_count=base_nim,
        gemini_count=base_gemini,
        tracxn_count=base_tracxn
    )

    connector = aiohttp.TCPConnector(limit=100, limit_per_host=25, ttl_dns_cache=300, ssl=False)
    async with aiohttp.ClientSession(headers=mainheaders, connector=connector) as session:
        for b_idx, batch in enumerate(batches):
            if False:  # 24x7 continuous mode
                logging.warning("⏰ 11:30 PM IST cutoff reached during Phase 4 Ingestion. Halting.")
                break
            if os.path.exists(STOP_FILE):
                break
            tasks = []
            start_row = start_row_num + b_idx * batch_size

            async def _process_row_ingestion(row, r_num):
                async with semaphore:
                    if not row or len(row) <= 1 or not safe_str(row[1]).strip():
                        return None
                    domain = safe_str(row[1]).strip()
                    row, _ = LOCAL_CACHE.hydrate_row_from_cache(domain, row)
                    domain_profile_id = safe_str(row[2] if len(row) > 2 else "").strip()
                    filter_group_id = ""
                    filter_id = ""
                    cf_central_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None else "5dc559138787070a80be21ba"
                    source_funnel_id = cf_central_fid

                    output_data_if = safe_str(row[15] if len(row) > 15 else (row[14] if len(row) > 14 else "")).strip()
                    industry_funnel_id = safe_str(row[16] if len(row) > 16 else "").strip()
                    output_data_if_validation = safe_str(row[20] if len(row) > 20 else "").strip()
                    publish_funnel_id = safe_str(row[22] if len(row) > 22 else "").strip()
                    cf_if_status = safe_str(row[23] if len(row) > 23 else "").strip()
                    cf_if_time = ""
                    if_pf_status = safe_str(row[24] if len(row) > 24 else "").strip()
                    if_pf_time = ""
                    tag_status_if = safe_str(row[25] if len(row) > 25 else "").strip()
                    tag_status_pf = ""
                    tag_status_review = ""
                    tag_status_discovery = ""
                    eligible_cpt = safe_str(row[26] if len(row) > 26 else "").strip()

                    token = None
                    if 'TRACXN_CLIENT' in globals() and TRACXN_CLIENT is not None:
                        token = await TRACXN_CLIENT._acquire_token()
                    elif 'TRACXN_KEY_MANAGER' in globals() and TRACXN_KEY_MANAGER is not None:
                        token = await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else TRACXN_KEY_MANAGER.get_token()
                    comment = "This is a Write API Movement by Gemini"

                    cf_terminal_set = {"DONE", "YES", "MOVED", "MOVED_OUT", "TRUE", "MARKED_IRRELEVANT", "ESCALATED", "SNOOZED", "MARKED_FOR_LATER", "SKIPPED_UNASSIGNABLE"}
                    cf_st_up = str(cf_if_status).strip().upper()
                    pf_st_up = str(if_pf_status).strip().upper()

                    if (cf_st_up in cf_terminal_set) and (pf_st_up in ("DONE", "YES", "MOVED_OUT", "TRUE") or not publish_funnel_id) and tag_status_if and eligible_cpt:
                        return [
                            "Yes" if cf_st_up in ("DONE", "YES", "MOVED", "MOVED_OUT", "TRUE") else cf_if_status,
                            "Yes" if pf_st_up in ("DONE", "YES", "MOVED_OUT", "TRUE") else if_pf_status,
                            tag_status_if,
                            eligible_cpt,
                        ]

                    terminal_action = classify_terminal_if_action(output_data_if)

                    # CF -> IF Write API
                    is_vd_profile = False
                    if domain_profile_id and (
                        cf_st_up not in cf_terminal_set or pf_st_up not in ("DONE", "YES", "MOVED_OUT", "TRUE")
                    ):
                        is_vd_profile = await _is_virtual_domain_profile(domain, domain_profile_id, session=session, token=token)

                    if cf_st_up in cf_terminal_set:
                        if cf_st_up in ("DONE", "YES", "MOVED", "MOVED_OUT", "TRUE"):
                            cf_if_status = "DONE"
                    elif is_vd_profile and industry_funnel_id and not terminal_action:
                        cf_if_status = "DONE"
                        cf_if_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
                    elif output_data_if_validation and output_data_if_validation.strip().lower() in ("no", "fail", "failed", "false"):
                        if source_funnel_id and domain_profile_id:
                            cf_if_status = await WriteAPI_Domain_Funnel_async(domain_profile_id, source_funnel_id, filter_group_id, filter_id, source_funnel_id, "MARKED_FOR_LATER", Wrong_Validation_COMMENT, token, session=session)
                            cf_if_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
                            if cf_if_status == "TRUE":
                                cf_if_status = "MARKED_FOR_LATER"
                                tag_status_if = await ensure_domain_hashtags_with_retry(
                                    domain, Wrong_Validated_IF_Tag_Name, token=token, session=session, domain_profile_id=domain_profile_id
                                )
                    else:
                        if source_funnel_id and industry_funnel_id and domain_profile_id:
                            cf_if_status = await WriteAPI_Domain_Funnel_async(domain_profile_id, source_funnel_id, filter_group_id, filter_id, industry_funnel_id, "MOVED_OUT", comment, token, session=session)
                            cf_if_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
                            if cf_if_status == "TRUE":
                                cf_if_status = "DONE"
                        elif source_funnel_id and not industry_funnel_id and terminal_action and domain_profile_id:
                            cf_if_status = await WriteAPI_Domain_Funnel_async(domain_profile_id, source_funnel_id, filter_group_id, filter_id, source_funnel_id, terminal_action, comment, token, session=session)
                            cf_if_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
                            if cf_if_status == "TRUE":
                                cf_if_status = terminal_action

                    # IF -> PF Write API
                    if_pf_action = "MOVED_OUT"
                    if pf_st_up in ("DONE", "YES", "MOVED_OUT", "TRUE"):
                        if_pf_status = "DONE"
                    elif is_vd_profile and industry_funnel_id and publish_funnel_id and domain_profile_id:
                        if_pf_status = "DONE"
                        if_pf_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
                    elif industry_funnel_id and publish_funnel_id and domain_profile_id:
                        if_pf_status = await WriteAPI_Domain_Funnel_async(domain_profile_id, industry_funnel_id, None, None, publish_funnel_id, if_pf_action, comment, token, session=session, is_pf_move=True)
                        if_pf_time = datetime.datetime.now().strftime("%d/%b/%Y  %H:%M:%S")
                        if if_pf_status == "TRUE":
                            if_pf_status = "DONE"

                    cf_val = str(cf_if_status).strip().upper()
                    pf_val = str(if_pf_status).strip().upper()
                    is_moved_ingest = cf_val in cf_terminal_set or pf_val in ("DONE", "YES", "MOVED_OUT", "TRUE")

                    tag_status_if, tag_status_pf, tag_status_discovery, discovery_bq = await sync_post_movement_hashtags_async(
                        domain,
                        cf_if_status,
                        if_pf_status,
                        tag_status_if,
                        tag_status_pf,
                        tag_status_discovery,
                        industry_funnel_id=industry_funnel_id,
                        output_data_if=output_data_if,
                        token=token,
                        session=session,
                        is_moved=is_moved_ingest,
                        domain_profile_id=domain_profile_id,
                    )
                    cf_done = cf_val in ("DONE", "YES", "MOVED", "MOVED_OUT", "TRUE")
                    pf_done = pf_val in ("DONE", "YES", "MOVED_OUT", "TRUE")
                    tags_comb = _format_added_hashtags_col(
                        tag_status_if, tag_status_pf, tag_status_discovery, discovery_bq
                    )
                    elig_cell = "Yes" if (cf_done and pf_done and bool(publish_funnel_id) and tags_comb not in ("", "No", "NO")) else "No"
                    cf_cell = "Yes" if cf_done else ("No" if str(cf_if_status or "").strip() else "")
                    pf_cell = "Yes" if pf_done else ("No" if str(if_pf_status or "").strip() else "")
                    LOCAL_CACHE.save_record(domain, {
                        "cf_if_status": cf_cell,
                        "cf_if_time": cf_if_time,
                        "if_pf_status": pf_cell,
                        "if_pf_time": if_pf_time,
                        "tag_status_if": tag_status_if,
                        "tag_status_pf": tag_status_pf,
                        "hashtags_added": tags_comb,
                        "eligible_cpt": elig_cell,
                        "discovery_bq": discovery_bq,
                        "updated_at": datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")
                    })
                    return [cf_cell, pf_cell, tags_comb, elig_cell]

            for r_idx, row in enumerate(batch):
                tasks.append(asyncio.create_task(_process_row_ingestion(row, start_row + r_idx)))

            b_results = await asyncio.gather(*tasks, return_exceptions=True)
            batch_write = []
            for r in b_results:
                processed += 1
                if isinstance(r, Exception) or r is None:
                    fail += 1
                    batch_write.append([""] * 4)
                else:
                    success += 1
                    batch_write.append(r)

            if batch_write:
                write_col_ing = 24  # Col X (CF->IF Movement) .. Col AA (Eligible for CPT?)
                await write_sheet_data(client, SHEET_ID, EXTRACTING_SHEET_NAME, batch_write, start_row, write_col_ing)

            update_progress_file(
                processed, total, success, fail,
                phase="Phase 4: Ingestion Write APIs",
                stage_details=f"Batch {b_idx + 1}/{len(batches)}: {processed}/{total} rows processed",
                pending_tc=0,
                mode="phase4",
                scraped_count=base_scraped,
                tc_success=base_tc_success,
                nim_count=base_nim,
                gemini_count=base_gemini,
                tracxn_count=base_tracxn + success
            )

# Async task wrapper
def task():
    try:
        asyncio.run(main())
    except Exception as e:
        logging.error(f"Scheduled task error: {e}")


async def _flush_and_handoff_published(
    client: Any,
    sheet_id: str,
    worksheet_name: str,
    start_row: int,
    run_ss_handoff: bool = True,
) -> List[List[Any]]:
    """Flush pending buffered writes, reload Console rows, and push Published rows to SS Handoff."""
    await flush_stream_write_buffer(sheet_id, worksheet_name)
    pf_rows = await read_sheet_data(client, sheet_id, worksheet_name, start_row=start_row)
    if run_ss_handoff and pf_rows:
        try:
            from common.ss_handoff import (
                extract_published_records_from_main_rows,
                push_published_domains_to_ss,
            )
            pub_recs = extract_published_records_from_main_rows(pf_rows)
            if pub_recs:
                await push_published_domains_to_ss(pub_recs, agc=client)
        except Exception as ss_err:
            logging.warning(f"SS Handoff push error: {ss_err}")
    return pf_rows


async def _run_pipeline_core(start_row: int = None, mode: str = None, sheet_id: str = None):
    try:
        start_row_arg = start_row if start_row is not None else (int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 3)
        mode_arg = mode if mode is not None else ("full" if len(sys.argv) <= 2 or sys.argv[2].startswith("--") else sys.argv[2])
        custom_sheet_id = sheet_id
        if custom_sheet_id is None and "--sheet_id" in sys.argv:
            idx = sys.argv.index("--sheet_id")
            if idx + 1 < len(sys.argv):
                custom_sheet_id = sys.argv[idx + 1]

        active_sheet_id = custom_sheet_id or CF_SHEET_ID
        logging.info(f"Discovery Engine Pipeline starting: start_row={start_row_arg}, mode={mode_arg}, sheet_id={active_sheet_id}")

        try:
            curr_state = EXEC_TRACKER.get_state()
            if curr_state.get("active_pid") != os.getpid():
                EXEC_TRACKER.record_start(
                    sheet=os.path.basename(BASE_DIR),
                    sheet_id=active_sheet_id,
                    start_row=start_row_arg,
                    mode=mode_arg,
                    pid=os.getpid()
                )
        except Exception:
            pass

        if False:  # 24x7 continuous mode
            logging.warning("⏰ 11:30 PM IST daily cutoff active. Pipeline execution halted during daily domain refresh window.")
            try:
                EXEC_TRACKER.record_5am_cutoff()
            except Exception:
                pass
            sys.exit(0)

        client = await get_gspread_client()
        gc = get_gspread_client_General()

        if gc is None:
            gc = get_gspread_client()

        # Initialize Once-Per-Run Local Config Cache (downloads config once from Google Sheets)
        run_cfg = load_or_refresh_run_config(gc, force_refresh=True)

        # Bind runtime multi-token replacement configs and base prompts from live Config Sheet
        global replacable_char, replacable_char_Domain, if_pred_base_prompt, summery_base_prompt
        if run_cfg.get("basic_config"):
            cfg_rc = run_cfg["basic_config"].get("Replacable_Charecter")
            cfg_rc_dom = run_cfg["basic_config"].get("Replacable_Charecter_Domain")
            cfg_if_prompt = run_cfg["basic_config"].get("Basic_Prompt_IF_Predctn")
            cfg_sum_prompt = run_cfg["basic_config"].get("Basic_Prompt_Summery")
            if cfg_rc:
                replacable_char = cfg_rc
            if cfg_rc_dom:
                replacable_char_Domain = cfg_rc_dom
            if cfg_if_prompt:
                if_pred_base_prompt = cfg_if_prompt
            if cfg_sum_prompt:
                summery_base_prompt = cfg_sum_prompt
            logging.info(f"Loaded multi-token configs: replacable_char='{replacable_char}', replacable_char_Domain='{replacable_char_Domain}'")

        cache_id_IF_Prediction = run_cfg.get("cache_id_IF_Prediction")
        token_IF_Prediction = run_cfg.get("token_IF_Prediction")
        date_IF_Prediction = run_cfg.get("date_IF_Prediction")
        status_IF_Prediction = run_cfg.get("status_IF_Prediction")
        exp_date_IF_Prediction = run_cfg.get("exp_date_IF_Prediction")

        logging.info("***************** IF Prediction - Cache ID Retrieved *******************")
        logging.info(f"Cache ID: {cache_id_IF_Prediction} (Status: {status_IF_Prediction}, Date: {date_IF_Prediction})")
        
        # Proactively validate Cache ID with Gemini API: check validity and remaining hours.
        # If missing, invalid, or expiring in < 18 hours, immediately create a fresh 24h cache!
        cache_id_IF_Prediction, was_regen = ensure_valid_gemini_cache(
            gc=gc,
            current_cache_id=cache_id_IF_Prediction,
            prompt_text=if_pred_base_prompt,
            gemini_token=token_IF_Prediction,
            min_hours_required=18.0,
        )
        if cache_id_IF_Prediction:
            status_IF_Prediction = "Success"
            logging.info(f"✅ Utilizing active Gemini Cache ID: {cache_id_IF_Prediction} for Industry Funnel predictions.")
        else:
            logging.warning("⚠️ No valid Gemini Cache ID available. Falling back to direct Gemini_API_ASYNC predictions.")

        # Config - Funnel Wise Prompts
        config_funnel_prompt = Return_Base_Prompt_FunnelWise(gc)
        config_funnel_id_prompt = config_funnel_prompt["FunnelIdPromptMap"]
        config_funnel_name_prompt = config_funnel_prompt["FunnelNamePromptMap"]
        config_funnel_name_Feed_Cached_prompt = config_funnel_prompt["Feed_cache_Id"]
        config_funnel_name_Feed_Cached_API_Token = config_funnel_prompt["Feed_cache_Info_API_Token"]
        config_funnel_name_Feed_Cached_Model = config_funnel_prompt["Feed_cache_Info_Model"]
        config_funnel_name_Feed_Cached_Gen_Date = config_funnel_prompt["Feed_cache_Info_Gen_Date"]
        config_funnel_name_Feed_Cached_Final_Status = config_funnel_prompt["Feed_cache_Info_Final_Status"]

        # Config - Feed Wise Funnel Info
        global config_feed_num_funnel_map, config_feed_name_funnel_map
        config_feed_wise_funnel = Return_Funnel_FeedWise(gc)
        config_feed_num_funnel_map = config_feed_wise_funnel["FeedNumFunnelMap"]
        config_feed_name_funnel_map = config_feed_wise_funnel["FeedNameFunnelMap"]

        # Caller - NIM Model Detail & Tokens (Direct from sharded pool + stage-specific env keys)
        extra_nim_keys = [
            k.strip()
            for env_var in ("NIM_SD_LD_API_KEYS", "NIM_IF_API_KEYS", "NIM_FEED_API_KEYS", "NIM_API_KEYS")
            for k in os.getenv(env_var, "").split(",")
            if k.strip()
        ]
        unique_tokens = list(dict.fromkeys(list(NIM_HARDCODED_KEYS) + extra_nim_keys))
        model_to_pick = settings.Nvidia_Base_Model

        token_rotator = NIMKeyManager(unique_tokens) if unique_tokens else (NIM_KEY_MANAGER or NIMKeyManager([]))
        logging.info(f"NIMKeyManager initialized with {token_rotator.total_tokens} keys from environment.")

        # Pre-flight validate and prune invalid/expired tokens for Tracxn and NIM APIs
        logging.info("Starting pre-flight validation of Tracxn API tokens...")
        await TRACXN_KEY_MANAGER.validate_and_prune_all_tokens()
        logging.info("Starting pre-flight validation of NVIDIA NIM API keys...")
        await token_rotator.validate_and_prune_all_keys()
        if 'NIM_KEY_MANAGER' in globals() and NIM_KEY_MANAGER is not None:
            NIM_KEY_MANAGER.keys = list(token_rotator.keys)
            NIM_KEY_MANAGER.invalid_keys = set(token_rotator.invalid_keys)

        if model_to_pick:
            global Nvidia_Base_Model
            Nvidia_Base_Model = model_to_pick

        # Extraction & Prediction Phase
        if mode_arg != "phase4":
            try:
                await Integrated_Extract_domains(
                    client,
                    active_sheet_id,
                    CF_EXTRACTING_SHEET_NAME,
                    cache_id_IF_Prediction,
                    token_IF_Prediction,
                    date_IF_Prediction,
                    status_IF_Prediction,
                    exp_date_IF_Prediction,
                    config_funnel_prompt,
                    config_funnel_id_prompt,
                    config_funnel_name_prompt,
                    config_funnel_name_Feed_Cached_prompt,
                    config_funnel_name_Feed_Cached_API_Token,
                    config_funnel_name_Feed_Cached_Model,
                    config_funnel_name_Feed_Cached_Gen_Date,
                    config_funnel_name_Feed_Cached_Final_Status,
                    token_rotator=token_rotator,
                    start_row_num=start_row_arg,
                    mode=mode_arg
                )
                logging.info(f"Integrated_Extract_domains phase ({mode_arg}) completed.")
            except Exception as e:
                logging.error(f"Error in Integrated_Extract_domains: {e}")
                raise
        else:
            logging.info("Phase 4 mode: skipping Integrated_Extract_domains phase.")

        # Phase 4 Ingestion Write APIs
        if mode_arg == "phase4" and not os.path.exists(STOP_FILE):
            logging.info("***************** Phase 4: Ingestion Write APIs Started *******************")
            try:
                await Execute_Phase4_Ingestion_Write_APIs(client, mainheaders, active_sheet_id, CF_EXTRACTING_SHEET_NAME, start_row_num=start_row_arg)
                logging.info("Execute_Phase4_Ingestion_Write_APIs completed.")
            except Exception as e:
                logging.error(f"Error in Execute_Phase4_Ingestion_Write_APIs: {e}")
                raise

        # Review & Rejection Write API Phase (gated by ENABLE_TRACXN_WRITE_APIS)
        if mode_arg in ("full", "phase4") and os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true" and not os.path.exists(STOP_FILE):
            logging.info("***************** Review & Write API Phase Started *******************")
            try:
                await Process_Review_Caller(client, mainheaders, active_sheet_id, CF_EXTRACTING_SHEET_NAME, start_row_num=start_row_arg, mode=mode_arg)
                logging.info("Process_Review_Caller phase completed.")
            except Exception as e:
                logging.error(f"Error in Process_Review_Caller: {e}")
                raise

        # Pre-4:00 AM IST Retry Loop (gated by ENABLE_PRE4AM_RETRY)
        retry_round = 0
        while os.getenv("ENABLE_PRE4AM_RETRY", "false").lower() == "true" and not os.path.exists(STOP_FILE) and mode_arg in ("full", "phase2", "phase3", "phase4"):
            retry_round += 1
            logging.info(f"Checking for previously failed phase domains to retry before 4:00 AM IST (Round {retry_round})...")
            try:
                await flush_stream_write_buffer(active_sheet_id, CF_EXTRACTING_SHEET_NAME)
                pf_retry = await read_sheet_data(client, active_sheet_id, CF_EXTRACTING_SHEET_NAME, start_row=start_row_arg)
            except Exception as e_rf:
                logging.warning(f"Could not read sheet data for retry loop: {e_rf}")
                break

            if not pf_retry:
                break

            failed_candidates = 0
            for r in pf_retry:
                if not r or len(r) <= 1 or not safe_str(r[1]).strip():
                    continue
                sc_st = safe_str(r[8] if len(r) > 8 else "").strip().upper()
                if sc_st not in ("DONE", "SUCCESS"):
                    continue
                sd_val = safe_str(r[12] if len(r) > 12 else "").strip()
                feed_val = safe_str(r[18] if len(r) > 18 else "").strip()
                if len(sd_val) <= 10 or not feed_val or feed_val in ("FAILED", "ERROR"):
                    failed_candidates += 1

            if failed_candidates == 0:
                logging.info(f"No previously failed phase rows remaining to retry before 4:00 AM IST.")
                break

            logging.info(f"🔄 [Pre-4AM Retry Round {retry_round}] Found {failed_candidates} eligible previously failed rows. Executing retry pass...")
            try:
                if mode_arg != "phase4":
                    await Integrated_Extract_domains(
                        client, active_sheet_id, CF_EXTRACTING_SHEET_NAME,
                        cache_id_IF_Prediction, token_IF_Prediction, date_IF_Prediction,
                        status_IF_Prediction, exp_date_IF_Prediction, config_funnel_prompt,
                        config_funnel_id_prompt, config_funnel_name_prompt,
                        config_funnel_name_Feed_Cached_prompt, config_funnel_name_Feed_Cached_API_Token,
                        config_funnel_name_Feed_Cached_Model, config_funnel_name_Feed_Cached_Gen_Date,
                        config_funnel_name_Feed_Cached_Final_Status, token_rotator=token_rotator,
                        start_row_num=start_row_arg, mode=mode_arg
                    )
                if os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true" and not os.path.exists(STOP_FILE):
                    await Process_Review_Caller(client, mainheaders, active_sheet_id, CF_EXTRACTING_SHEET_NAME, start_row_num=start_row_arg, mode=mode_arg)
            except Exception as e_ret:
                logging.error(f"Error during pre-4AM retry pass: {e_ret}")
                break

            await asyncio.sleep(5)

        # Flush final buffered sheet writes, push Published rows to SS Handoff,
        # and compute Dynamic Completion Metrics (38-col Console schema)
        # (IE Manual Curation dispatch runs independently every 5m in run_ie_clear_time_monitor)
        try:
            pf_final = await _flush_and_handoff_published(
                client,
                active_sheet_id,
                CF_EXTRACTING_SHEET_NAME,
                start_row_arg,
                run_ss_handoff=(mode_arg in ("full", "phase4") and not os.path.exists(STOP_FILE)),
            )
            fin_tc_scraped = sum(1 for r in pf_final if len(r) > 8 and safe_str(r[8]).strip().upper() in ("DONE", "SUCCESS"))
            fin_tc_failed = sum(1 for r in pf_final if len(r) > 8 and safe_str(r[8]).strip().upper() == "FAILED")
            fin_tc = min(len(pf_final), fin_tc_scraped + fin_tc_failed)

            fin_nim_succ = sum(1 for r in pf_final if len(r) > 13 and len(safe_str(r[12]).strip()) > 3 and len(safe_str(r[13]).strip()) > 3)
            fin_nim = min(fin_tc_scraped, fin_nim_succ)

            fin_gem_if = sum(1 for r in pf_final if len(r) > 14 and safe_str(r[14]).strip())
            fin_gem_feed = sum(1 for r in pf_final if len(r) > 17 and safe_str(r[17]).strip())
            fin_gem = min(fin_nim_succ, max(fin_gem_if, fin_gem_feed))

            fin_tracxn = sum(1 for r in pf_final if is_row_fully_completed(r))
            fin_eligible = sum(1 for r in pf_final if is_row_eligible_for_next_dept(r))
            fin_total = len(pf_final)
        except Exception:
            fin_tc = tc_completed_count if 'tc_completed_count' in locals() else 0
            fin_nim = nim_completed_count if 'nim_completed_count' in locals() else 0
            fin_gem = gemini_completed_count if 'gemini_completed_count' in locals() else 0
            fin_tracxn = tracxn_completed_count if 'tracxn_completed_count' in locals() else 0
            fin_eligible = eligible_completed_count if 'eligible_completed_count' in locals() else 0
            fin_total = total_domains if 'total_domains' in locals() else 0

        update_progress_file(
            fin_tracxn, fin_total, fin_tc_scraped if 'fin_tc_scraped' in locals() else fin_tc, 0,
            phase="Completed",
            stage_details=f"All pipeline phases completed ({fin_tracxn}/{fin_total} domains moved).",
            pending_tc=0,
            mode=mode_arg,
            scraped_count=fin_tc,
            tc_success=fin_tc_scraped if 'fin_tc_scraped' in locals() else fin_tc,
            nim_count=fin_nim,
            gemini_count=fin_gem,
            tracxn_count=fin_tracxn,
            eligible_completed=fin_eligible
        )
        try:
            EXEC_TRACKER.record_completion()
        except Exception:
            pass
        logging.info("Discovery Engine Pipeline completed successfully.")
    except Exception as e:
        logging.error(f"Fatal error in main(): {e}")
        sys.exit(1)

async def run_engine_for_sheet(
    sheet_num: int = 1,
    sheet_dir: str = None,
    start_row: int = None,
    mode: str = None,
    sheet_id: str = None
):
    """
    Primary orchestrator for running the discovery pipeline for any designated sheet (Sheet 1..4).
    Dynamically configures sheet context, cache, circuit breaker, sharded NIM keys, and workers.
    """
    configure_engine(sheet_num=sheet_num, sheet_dir=sheet_dir, sheet_id=sheet_id)
    return await _run_pipeline_core(start_row=start_row, mode=mode, sheet_id=sheet_id)

async def main():
    await run_engine_for_sheet(sheet_num=CURRENT_SHEET_NUM)

if __name__ == "__main__":
    asyncio.run(main())
