"""Shared daily midnight cutoff, eligible export, CSV-only status, and 5k backlog carryover lifecycle."""

import asyncio
import datetime
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from common.backlog_manager import BacklogManager
from common.bulk_pusher import handle_5am_sheet_cleanup
from common.daily_eligible_exporter import (
    DAILY_PROCESSING_GID,
    DAILY_PROCESSING_SHEET_ID,
    collect_fleet_eligible_records,
    collect_fleet_gemini_ran_count,
    count_gemini_ran_from_rows_and_cache,
    export_eligible_domains_to_gsheet,
    export_fleet_eligible_sequential,
    load_sheet_daily_metrics_snapshot,
    load_sheet_eligible_snapshot,
    save_sheet_eligible_snapshot,
    update_daily_processed_counts_sheet,
)
from common.dashboard_metrics import (
    extract_eligible_domain_records,
    load_cache_map,
    load_local_sheet_rows,
)
from common.gsheet_circuit_breaker import is_csv_only_mode
from common.local_cache import (
    IST_TZ,
    get_cycle_date_ist,
    get_now_ist,
    is_5am_ist_cutoff,
    is_pre_cutoff_window,
)
from common.schema_constants import TOTAL_SCHEMA_COLUMNS, convert_legacy_row_to_62col

logger = logging.getLogger(__name__)


def classify_filter_category(
    filter_group_name: str = "",
    filter_name: str = "",
    payload_str: str = "",
) -> str:
    """
    Classifies a filter definition into one of three strategic categories:
      - 'bright_data_set3': Bright Data Set 3 filters (70% target)
      - 'usage_based': P1 - Unpublished Domains - Product - CF - New (20% target)
      - 'others': All other filters (10% target)
    """
    fg_lower = (filter_group_name or "").lower()
    text = f"{filter_group_name} {filter_name} {payload_str}".lower()
    if "bu_llm_brightdata_set3" in text or "set 3" in text or "set3" in text or "fy25 & fy24" in text:
        return "bright_data_set3"
    elif (
        "unpublished domains - product" in fg_lower
        or "unpublished domains" in text
        or "domaindbwli" in text
        or "usage" in text
        or "product - cf" in text
    ):
        return "usage_based"
    return "others"


def get_effective_budget(
    base_budget: Union[int, float],
    target_date: Optional[Union[datetime.date, datetime.datetime]] = None,
    filter_group_name: str = "",
    filter_name: str = "",
    payload_str: str = "",
) -> Union[int, float]:
    """
    Calculates the effective daily budget applying the fleet weekend 10k policy:
    - Weekdays (Monday through Friday in IST): returns 100% of base_budget (60,000 fleet / 15,000 per sheet).
    - Weekends (Saturday and Sunday in IST):
        * Total fleet target is 10,000 domains daily (2,500 per sheet across the 4 engines).
        * Scales proportionally from the 60,000 weekday base (1/6 factor) preserving the 70/20/10 split:
            - 70% Bright Data Set 3: 10,500 -> 1,750 per sheet (7,000 fleet)
            - 20% Product (P1 Unpublished): 3,000 -> 500 per sheet (2,000 fleet)
            - 10% Others: 1,500 -> 250 per sheet (1,000 fleet)
    - Zero or infinite budgets are preserved as-is.
    """
    if base_budget == float("inf") or base_budget <= 0:
        return base_budget
    if target_date is None:
        target_date = get_now_ist().date()
    elif isinstance(target_date, datetime.datetime):
        target_date = target_date.date()

    # weekday(): Monday=0, Tuesday=1, Wednesday=2, Thursday=3, Friday=4, Saturday=5, Sunday=6
    if target_date.weekday() in (5, 6):
        # Exclude testing / NIM fleet and explicit one-shot runs from weekend 10k fleet reductions
        if os.getenv("FLEET_ROLE", "main").strip().lower() == "nim" or os.getenv("ONE_SHOT_MODE", "false").strip().lower() in ("true", "1", "yes"):
            return base_budget

        return max(1, round(base_budget * (10000.0 / 60000.0)))
    return base_budget


def should_trigger_daily_guardian(
    saved_state: Optional[Dict[str, Any]],
    current_state: Dict[str, Any],
    current_dt: Optional[datetime.datetime] = None,
) -> Tuple[bool, str]:
    """
    State-driven decision engine determining whether the autonomous daily guardian
    should trigger a fresh daily domain ingestion and pipeline start.

    Returns (True, reason) if:
      1. Not inside the daily maintenance cutoff window (23:30 - 00:05 IST).
      2. No pipeline or task is actively running or stopping.
      3. A new day's cycle has arrived (or no previous run exists).
      4. Today's run has not already completed or been user-cancelled today.
    """
    if current_dt is None:
        current_dt = get_now_ist()
    elif current_dt.tzinfo is None:
        current_dt = current_dt.replace(tzinfo=IST_TZ)
    else:
        current_dt = current_dt.astimezone(IST_TZ)

    # 1. Maintenance cutoff window check (23:30 - 00:05 IST)
    if is_pre_cutoff_window(current_dt) or is_5am_ist_cutoff(current_dt):
        return (False, "maintenance_cutoff_window")

    # 2. Active pipeline check
    active_pid = current_state.get("active_pid")
    if active_pid is not None:
        return (False, f"pipeline_running_pid_{active_pid}")
    if current_state.get("status") in ("running", "stopping"):
        return (False, f"pipeline_status_{current_state.get('status')}")
    if current_state.get("current_task") is not None:
        return (False, "task_already_active")

    # 3. State evaluation
    if not saved_state:
        return (True, "no_previous_state")

    current_date_str = current_dt.strftime("%Y-%m-%d")
    last_run_date = saved_state.get("date_ist")
    last_status = saved_state.get("status")
    last_term = saved_state.get("termination_reason")

    is_one_shot = os.getenv("ONE_SHOT_MODE", "false").strip().lower() in ("true", "1", "yes")
    if is_one_shot and saved_state:
        if last_run_date == current_date_str and (last_status in ("completed", "succeeded") or last_term == "completed"):
            return (False, "one_shot_mode_already_completed")

    if last_run_date != current_date_str:
        return (True, f"new_day_cycle_last_run_{last_run_date}")

    # Same date checks
    if last_status == "completed" or last_term == "completed":
        return (False, "today_run_already_completed")
    if last_status == "user_cancelled" or last_term == "user_cancelled":
        return (False, "today_run_user_cancelled")
    if last_status in ("failed", "interrupted"):
        return (True, f"today_run_retry_{last_status}")
    if last_status in ("idle", "stopped"):
        return (True, f"today_run_unstarted_{last_status}")
    if last_status == "running":
        # Stale run recorded as running but no active PID in current_state
        return (True, "today_crashed_run_recovery")

    return (False, f"unhandled_state_{last_status}")


def reload_all_common_modules() -> List[str]:
    """
    Dynamically reloads all cached common modules in sys.modules to prevent
    stale in-memory bytecode or ImportErrors after git updates on persistent daemon runtimes.
    """
    import importlib
    import sys

    reloaded = []
    MODULES_TO_RELOAD = [
        "common.daily_lifecycle",
        "common.local_cache",
        "common.fleet_deduplicator",
        "common.tracxn_domain_ingestor",
        "common.advance_precrawl",
        "common.fleet_orchestrator",
        "common.key_manager",
        "common.tech_crawler",
        "common.gsheet_circuit_breaker",
        "common.bulk_pusher",
        "common.daily_eligible_exporter",
        "common.dashboard_metrics",
    ]
    for mod_name in MODULES_TO_RELOAD:
        if mod_name in sys.modules:
            try:
                importlib.reload(sys.modules[mod_name])
                reloaded.append(mod_name)
            except Exception as e:
                logger.warning(f"Failed to reload {mod_name}: {e}")
    return reloaded



def get_sheet_num_from_dir(base_dir: str) -> int:
    m = re.search(r"Sheet(\d+)", os.path.basename(os.path.abspath(base_dir)), re.IGNORECASE)
    return int(m.group(1)) if m else 1


def _read_rows_for_snapshot(
    base_dir: str,
    sync_gc: Any,
    sheet_id: Optional[str],
    sheet_name: str,
) -> List[List[str]]:
    local_rows = load_local_sheet_rows(base_dir)
    rows: List[List[str]] = []
    if not is_csv_only_mode(base_dir) and sync_gc is not None and sheet_id:
        try:
            ss = sync_gc.open_by_key(sheet_id)
            ws = ss.worksheet(sheet_name)
            vals = ws.get_all_values()
            if len(vals) > 2:
                rows = vals[2:]
        except Exception as e:
            logger.warning(f"GSheet read failed during midnight snapshot ({sheet_id}); falling back to local_sheet.csv: {e}")

    # Prioritize local_sheet.csv if Google Sheet writebacks were throttled or truncated
    if len(local_rows) > len(rows):
        if rows:
            logger.info(
                f"ℹ️ Google Sheet returned {len(rows)} rows, but local_sheet.csv has {len(local_rows)} rows. "
                "Using complete local_sheet.csv for snapshot."
            )
        rows = local_rows
    elif not rows:
        rows = local_rows

    return rows


def snapshot_sheet_before_clear(
    base_dir: str,
    sync_gc: Any,
    sheet_id: str,
    sheet_name: str,
    local_cache: Any,
    backlog_manager: BacklogManager,
    snapshot_date: str,
) -> List[List[str]]:
    """
    Captures BOTH eligible next-department rows AND up to 1,250 uncompleted/scraped carryover rows
    BEFORE midnight sheet clearing and cache rotation wipe daily state.
    """
    cache_map = load_cache_map(cache=local_cache, base_dir=base_dir)
    rows = _read_rows_for_snapshot(base_dir, sync_gc=sync_gc, sheet_id=sheet_id, sheet_name=sheet_name)
    if not rows and cache_map:
        rows = [[dom] + [""] * (TOTAL_SCHEMA_COLUMNS - 1) for dom in cache_map.keys()]

    # If rows has fewer items than cache_map, synthesize any missing domains from cache_map into rows
    if cache_map and len(rows) < len(cache_map):
        existing_doms = {str(r[0]).strip().lower() for r in rows if r and str(r[0] or "").strip()}
        for dom in cache_map.keys():
            if dom.strip().lower() not in existing_doms:
                rows.append([dom] + [""] * (TOTAL_SCHEMA_COLUMNS - 1))

    eligible_recs = extract_eligible_domain_records(rows, cache_map=cache_map)
    gemini_ran_count = count_gemini_ran_from_rows_and_cache(rows, cache_map=cache_map)
    save_sheet_eligible_snapshot(
        base_dir,
        eligible_recs,
        snapshot_date=snapshot_date,
        gemini_ran_count=gemini_ran_count,
    )

    try:
        backlog_items = backlog_manager.extract_uncompleted_items_from_rows(
            rows,
            cache_map=cache_map,
            max_cap=BacklogManager.MAX_PER_SHEET_BACKLOG,
        )
        if backlog_items:
            backlog_manager.save_scraped_backlog(backlog_items)
            logger.info(
                f"📌 [12:00 AM Carryover] Saved {len(backlog_items)} uncompleted domains "
                f"for tomorrow's backfill ({os.path.basename(base_dir)})."
            )
    except Exception as be:
        logger.error(f"Error saving uncompleted carryover backlog: {be}")

    return eligible_recs


async def coordinate_daily_eligible_export(
    base_dir: str,
    sync_gc: Any,
    sheet_num: int,
    snapshot_date: str,
    local_records: List[List[str]],
    now_ist: Any,
    local_gemini_ran: Optional[int] = None,
) -> bool:
    """
    Coordinates consolidated 4-sheet export to Discovery Daily Processing (1DCKv...)
    AND updates the daily summary counts (Col F Accepted + Col G Processing/Gemini) on
    Processed Counts (1GMojL6BkqqTZv3rkcQ19b20y4JYT9gkucPRE7h6vYmo) for the completed run date.
    Sheet 1 is primary coordinator; Sheet 3 is HA fallback after 00:01:30 if B1 wasn't updated yet.
    """
    if os.getenv("DISABLE_DAILY_ELIGIBLE_EXPORT", "").strip().lower() in ("1", "true", "yes"):
        logger.info("Skipping 12:00 AM daily eligible export (DISABLE_DAILY_ELIGIBLE_EXPORT=true).")
        return False

    if sync_gc is None or sheet_num not in (1, 3):
        return False

    logs_dir = os.path.join(base_dir, "Logs")
    os.makedirs(logs_dir, exist_ok=True)
    done_marker = os.path.join(logs_dir, f".daily_eligible_exported_{snapshot_date}.done")
    if os.path.exists(done_marker):
        return True

    expected_b1 = now_ist.strftime("%d %b %Y")
    from common.key_manager import get_fleet_sheet_count
    if sheet_num == 1:
        # Give peer sheets ~20s right at 00:00:00 so all active sheets save their midnight snapshots first
        if get_fleet_sheet_count() > 1 and now_ist.hour == 0 and now_ist.minute == 0 and now_ist.second < 22:
            await asyncio.sleep(22 - now_ist.second)
    elif sheet_num == 3:
        if now_ist.hour == 0 and (now_ist.minute < 1 or (now_ist.minute == 1 and now_ist.second < 30)):
            return False
        try:
            def _is_already_exported():
                ss = sync_gc.open_by_key(DAILY_PROCESSING_SHEET_ID)
                try:
                    ws = ss.get_worksheet_by_id(DAILY_PROCESSING_GID)
                except Exception:
                    ws = ss.worksheet("Sheet1")
                val = (ws.acell("B1").value or "").strip()
                return val == expected_b1

            if await asyncio.to_thread(_is_already_exported):
                with open(done_marker, "w") as mf:
                    mf.write(expected_b1)
                return True
        except Exception as ce:
            logger.warning(f"Sheet3 HA fallback check failed: {ce}")

    try:
        exported_cnt = await asyncio.to_thread(
            export_fleet_eligible_sequential,
            gc=sync_gc,
            snapshot_date=snapshot_date,
            local_sheet_num=sheet_num,
            local_records=local_records,
            now_ist=now_ist,
        )
        with open(done_marker, "w") as mf:
            mf.write(f"exported={exported_cnt},date={expected_b1}")
        logger.info(
            f"✅ [12:00 AM Export] Sheet{sheet_num} executed sequential export of {exported_cnt} eligible fleet domains "
            f"to {DAILY_PROCESSING_SHEET_ID} (B1={expected_b1})."
        )

        # Update Daily Processed Counts (Col F Accepted & Col G Processing/Gemini Ran)
        try:
            report_dt = (now_ist - datetime.timedelta(days=1)) if now_ist.hour < 6 else now_ist
            report_date_str = report_dt.strftime("%Y-%m-%d")
            counts_done_marker = os.path.join(logs_dir, f".daily_processed_counts_{report_date_str}.done")
            if not os.path.exists(counts_done_marker):
                eff_local_gemini = local_gemini_ran
                if eff_local_gemini is None:
                    snap_meta = load_sheet_daily_metrics_snapshot(base_dir, snapshot_date)
                    if snap_meta is not None:
                        eff_local_gemini = snap_meta.get("gemini_ran_count", 0)
                total_gemini_ran = await asyncio.to_thread(
                    collect_fleet_gemini_ran_count,
                    snapshot_date=snapshot_date,
                    local_sheet_num=sheet_num,
                    local_gemini_ran=eff_local_gemini,
                )
                await asyncio.to_thread(
                    update_daily_processed_counts_sheet,
                    gc=sync_gc,
                    report_date_str=report_date_str,
                    accepted_count=exported_cnt,
                    gemini_processing_count=total_gemini_ran,
                )
                with open(counts_done_marker, "w") as cf:
                    cf.write(f"date={report_date_str},accepted={exported_cnt},gemini={total_gemini_ran}")
        except Exception as pe:
            logger.error(f"Error updating Daily Processed Counts sheet: {pe}")

        return True
    except Exception as ee:
        logger.error(f"Error during 12:00 AM daily eligible export: {ee}")
        return False


def get_eligible_domains_payload(
    base_dir: str,
    sync_gc: Any = None,
    sheet_id: Optional[str] = None,
    sheet_name: str = "CF_IF_Engine_Database",
    local_cache: Any = None,
    date_param: Optional[str] = None,
) -> Dict[str, Any]:
    target_date = date_param or get_now_ist().strftime("%Y-%m-%d")
    snap_meta = load_sheet_daily_metrics_snapshot(base_dir, target_date)
    # If requested date has no snapshot or 0 records, check adjacent date (e.g. midnight rollover)
    if snap_meta is None or snap_meta.get("count", 0) == 0:
        try:
            cur_dt = datetime.datetime.strptime(target_date, "%Y-%m-%d")
            for delta_days in (-1, 1):
                alt_date = (cur_dt + datetime.timedelta(days=delta_days)).strftime("%Y-%m-%d")
                alt_snap = load_sheet_daily_metrics_snapshot(base_dir, alt_date)
                if alt_snap and alt_snap.get("count", 0) > 0:
                    snap_meta = alt_snap
                    target_date = alt_date
                    break
        except Exception:
            pass

    if date_param and snap_meta is not None and snap_meta.get("count", 0) > 0:
        return {
            "sheet": os.path.basename(os.path.abspath(base_dir)),
            "date": target_date,
            "count": len(snap_meta["records"]),
            "gemini_ran_count": int(snap_meta.get("gemini_ran_count") or 0),
            "records": snap_meta["records"],
        }

    if snap_meta is None:
        today_str = get_now_ist().strftime("%Y-%m-%d")
        snap_meta = load_sheet_daily_metrics_snapshot(base_dir, today_str)

    snap_recs = snap_meta["records"] if snap_meta is not None else []
    snap_gemini = int(snap_meta.get("gemini_ran_count") or 0) if snap_meta is not None else 0

    cache_map = load_cache_map(cache=local_cache, base_dir=base_dir)
    live_rows = _read_rows_for_snapshot(base_dir, sync_gc=sync_gc, sheet_id=sheet_id, sheet_name=sheet_name)
    live_recs = extract_eligible_domain_records(live_rows, cache_map=cache_map) if live_rows else []
    live_gemini = count_gemini_ran_from_rows_and_cache(live_rows, cache_map=cache_map) if (live_rows or cache_map) else 0

    records = live_recs if len(live_recs) >= len(snap_recs) else snap_recs
    gemini_ran_count = max(live_gemini, snap_gemini)
    return {
        "sheet": os.path.basename(os.path.abspath(base_dir)),
        "date": target_date,
        "count": len(records),
        "gemini_ran_count": gemini_ran_count,
        "records": records,
    }


def append_carryover_backlog_sync(
    backlog_manager: BacklogManager,
    sync_gc: Any,
    sheet_id: str,
    sheet_name: str,
    base_dir: str,
    local_cache: Any = None,
) -> int:
    return backlog_manager.append_backlog_to_sheet_or_csv(
        gspread_client=sync_gc,
        sheet_id=sheet_id,
        sheet_name=sheet_name,
        sheet_dir=base_dir,
        cache=local_cache,
        max_cap=BacklogManager.MAX_PER_SHEET_BACKLOG,
    )


LEGACY_SHEET_IDS_BY_NUM: Dict[int, str] = {
    1: "1IWXqnR52IzpFewE0QS0tlJFT65nJE_fmIoJs8ps9nZo",
    2: "1QGraMZOJjc-EIZlt_CieOVpr1jxw6tLa_QnWgWHou5I",
    3: "1MHdkFCsoAY0V7ix_pJ5SpWFq3EFpJEug2ntJk1FkEl8",
    4: "1z3wH--c2qHGlNqW0e-6Mc8IVqh_kN5_fbWjILM4FxQM",
}

WATERFALL_ONLY_DATE_FILE = ".waterfall_only_date"
LEGACY_TODAY_MIGRATED_FILE = ".legacy_today_migrated"


def set_waterfall_only_today(
    base_dir: str,
    current_dt: Optional[datetime.datetime] = None,
) -> str:
    """Marks `base_dir` to run in Waterfall-Only mode for today's IST cycle date ONLY."""
    cycle_date = get_cycle_date_ist(current_dt or get_now_ist())
    if base_dir:
        os.makedirs(base_dir, exist_ok=True)
        path = os.path.join(base_dir, WATERFALL_ONLY_DATE_FILE)
        with open(path, "w", encoding="utf-8") as f:
            f.write(cycle_date + "\n")
    return cycle_date


# Date-scoped Waterfall-Only override dates (IST YYYY-MM-DD); auto-expires at midnight rollover
_WATERFALL_ONLY_OVERRIDE_DATES = frozenset({"2026-12-18"})


def is_waterfall_only_today(
    base_dir: Optional[str],
    current_dt: Optional[datetime.datetime] = None,
) -> bool:
    """
    Returns True ONLY if today's IST cycle date is in `_WATERFALL_ONLY_OVERRIDE_DATES`
    (or `<base_dir>/.waterfall_only_date` matches today's IST cycle date).
    Automatically expires to False at the next day's rollover so tomorrow runs regular TC.
    """
    today_ist = get_cycle_date_ist(current_dt or get_now_ist())
    if today_ist in _WATERFALL_ONLY_OVERRIDE_DATES:
        return True
    if not base_dir:
        return False
    path = os.path.join(base_dir, WATERFALL_ONLY_DATE_FILE)
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            stored = f.read().strip()
        if not stored:
            return False
        return stored == today_ist
    except Exception:
        return False


def carryover_legacy_today_rows_if_empty(
    sheet_num: int,
    base_dir: str,
    target_sheet_id: str,
    tab_name: str = "CF_IF_Engine_Database",
    sync_gc: Any = None,
    chunk_size: int = 500,
) -> int:
    """
    One-time transition helper:
      - If `<base_dir>/.legacy_today_migrated` already exists -> no-op (returns 0).
      - If the new FWD Engine sheet (`target_sheet_id`) already has domain rows (Row 3+) ->
        writes `.legacy_today_migrated` and returns 0 without overwriting.
      - Otherwise reads Row 3+ from the corresponding legacy sheet (`LEGACY_SHEET_IDS_BY_NUM`),
        converts all rows to canonical 62-col (`A..BJ`), writes them into `target_sheet_id`,
        activates date-scoped Waterfall-Only mode for today ONLY (`.waterfall_only_date`),
        writes `.legacy_today_migrated`, and returns the carried-over domain count.
    """
    if not base_dir or not target_sheet_id:
        return 0

    marker_path = os.path.join(base_dir, LEGACY_TODAY_MIGRATED_FILE)
    if os.path.exists(marker_path):
        return 0

    legacy_sid = LEGACY_SHEET_IDS_BY_NUM.get(int(sheet_num), "")
    if not legacy_sid or legacy_sid == target_sheet_id:
        return 0

    import time as _time

    def _call_with_429_backoff(fn, label: str = "gsheet"):
        for attempt in range(1, 6):
            try:
                return fn()
            except Exception as err:
                if "429" in str(err) or "Quota exceeded" in str(err):
                    wait_s = min(65.0, 12.0 * attempt)
                    logger.warning(f"⏳ [Legacy Carryover] 429 quota hit during {label} (attempt {attempt}/5); sleeping {wait_s:.0f}s...")
                    _time.sleep(wait_s)
                    continue
                raise
        return fn()

    if sync_gc is None:
        from common.pipeline_engine import get_gspread_client_General, get_gspread_client_General_Backup
        sync_gc = get_gspread_client_General_Backup() or get_gspread_client_General()

    def _open_with_failover(sid: str):
        try:
            return _call_with_429_backoff(lambda: sync_gc.open_by_key(sid), f"open({sid[:8]})")
        except Exception as err:
            from common.pipeline_engine import get_gspread_client_General
            fallback_gc = get_gspread_client_General()
            if fallback_gc and fallback_gc is not sync_gc:
                logger.warning(f"[Legacy Carryover] Switching SA client for {sid[:8]} after: {err}")
                return _call_with_429_backoff(lambda: fallback_gc.open_by_key(sid), f"open_fb({sid[:8]})")
            raise

    target_ss = _open_with_failover(target_sheet_id)
    try:
        target_ws = _call_with_429_backoff(lambda: target_ss.worksheet(tab_name), "target.worksheet")
    except Exception:
        target_ws = _call_with_429_backoff(lambda: target_ss.get_worksheet(0), "target.ws0")

    existing_vals = _call_with_429_backoff(lambda: target_ws.get_all_values(), "target.get_all_values")
    has_existing_domains = any(
        r and str(r[0] or "").strip() for r in (existing_vals[2:] if len(existing_vals) > 2 else [])
    )
    if has_existing_domains:
        with open(marker_path, "w", encoding="utf-8") as mf:
            mf.write(f"skipped_non_empty:{get_cycle_date_ist(get_now_ist())}\n")
        return 0

    legacy_ss = _open_with_failover(legacy_sid)
    try:
        legacy_ws = _call_with_429_backoff(lambda: legacy_ss.worksheet(tab_name), "legacy.worksheet")
    except Exception:
        legacy_ws = _call_with_429_backoff(lambda: legacy_ss.get_worksheet(0), "legacy.ws0")

    legacy_vals = _call_with_429_backoff(lambda: legacy_ws.get_all_values(), "legacy.get_all_values")
    raw_legacy_rows = [
        r for r in (legacy_vals[2:] if len(legacy_vals) > 2 else [])
        if r and str(r[0] or "").strip()
    ]
    if not raw_legacy_rows:
        logger.info(f"ℹ️ [Legacy Carryover] Legacy sheet {legacy_sid} has 0 domain rows; nothing to carry over.")
        return 0

    cache_map = load_cache_map(base_dir=base_dir)
    converted_rows: List[List[str]] = []
    for r in raw_legacy_rows:
        dom_k = str(r[0] or "").strip().lower()
        converted_rows.append(convert_legacy_row_to_62col(r, cache_rec=cache_map.get(dom_k)))

    needed_rows = 2 + len(converted_rows)
    if getattr(target_ws, "row_count", 0) < needed_rows:
        try:
            _call_with_429_backoff(lambda: target_ws.add_rows(needed_rows - target_ws.row_count + 100), "target.add_rows")
        except Exception as add_err:
            logger.warning(f"Could not pre-expand {target_sheet_id} rows: {add_err}")

    for i in range(0, len(converted_rows), chunk_size):
        chunk = converted_rows[i : i + chunk_size]
        r_start = 3 + i
        r_end = 2 + i + len(chunk)
        _call_with_429_backoff(
            lambda rs=r_start, re_=r_end, ch=chunk: target_ws.update(
                range_name=f"A{rs}:BJ{re_}", values=ch, value_input_option="USER_ENTERED"
            ),
            f"target.update(A{r_start}:BJ{r_end})",
        )
        if i + chunk_size < len(converted_rows):
            _time.sleep(1.2)

    try:
        from common.schema_constants import apply_section_left_borders_sync
        _call_with_429_backoff(
            lambda: apply_section_left_borders_sync(target_ws, end_row=max(needed_rows, getattr(target_ws, "row_count", 0) or 0)),
            "target.apply_section_left_borders",
        )
    except Exception as b_err:
        logger.warning(f"Could not apply section left borders after carryover on {target_sheet_id}: {b_err}")

    cycle_date = set_waterfall_only_today(base_dir)
    with open(marker_path, "w", encoding="utf-8") as mf:
        mf.write(f"migrated:{len(converted_rows)}:{cycle_date}\n")

    logger.info(
        f"✅ [Legacy Carryover] Copied {len(converted_rows)} legacy rows ({legacy_sid} -> {target_sheet_id}) "
        f"in 62-col format and enabled Waterfall-Only mode for today ({cycle_date}) only."
    )
    return len(converted_rows)


