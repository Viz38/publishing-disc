import asyncio
import json
import logging
import os
import re
import signal
import sys
import time
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
from pydantic import BaseModel

from fastapi import FastAPI, HTTPException, BackgroundTasks, Depends, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(BASE_DIR)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    from .models import RunRequest
    from .config import settings
except (ImportError, ValueError):
    from models import RunRequest
    from config import settings

LOGS_DIR = os.path.join(BASE_DIR, 'Logs')
PROGRESS_FILE = os.path.join(BASE_DIR, ".progress.json")
STOP_FILE = os.path.join(BASE_DIR, ".stop_requested")
ACTIVE_FILE = os.path.join(BASE_DIR, ".active_state.json")
CACHE_FILE = os.path.join(BASE_DIR, "discovery_cache.csv")
ARCHIVE_CACHE_DIR = os.path.join(LOGS_DIR, "Cache")
os.makedirs(LOGS_DIR, exist_ok=True)
os.makedirs(ARCHIVE_CACHE_DIR, exist_ok=True)
api_log_path = os.path.join(LOGS_DIR, 'api.logs')

from common import (
    LocalSheetCache,
    is_5am_ist_cutoff,
    is_tc_gen_cutoff_window,
    is_pre_cutoff_window,
    is_nim_drain_cutoff_window,
    is_tracxn_write_cutoff_window,
    get_now_ist,
    ExecutionTracker,
    BacklogManager,
    FleetSummarizeRequest,
    should_trigger_daily_guardian,
    reload_all_common_modules,
)
from common.local_cache import is_pid_alive
from common.dashboard_metrics import build_sheet_status_payload
from common.daily_lifecycle import (
    append_carryover_backlog_sync,
    coordinate_daily_eligible_export,
    get_eligible_domains_payload,
    get_sheet_num_from_dir,
    snapshot_sheet_before_clear,
)
from common.sheet_registry import get_sheet_str
from common.system_hygiene import (
    build_rotating_file_handler,
    run_periodic_hygiene,
    terminate_process_group,
)

EXEC_STATE_FILE = os.path.join(BASE_DIR, ".execution_state.json")
EXEC_TRACKER = ExecutionTracker(EXEC_STATE_FILE)
BACKLOG_MANAGER = BacklogManager(os.path.join(BASE_DIR, ".scraped_backlog.json"))

# Lazy-loaded LocalSheetCache: avoids pinning ~400 MB RSS in uvicorn supervisor at startup.
LOCAL_CACHE: Optional[LocalSheetCache] = None


def _get_local_cache() -> Optional[LocalSheetCache]:
    global LOCAL_CACHE
    if LOCAL_CACHE is None:
        try:
            LOCAL_CACHE = LocalSheetCache(CACHE_FILE)
        except Exception as _ce:
            logger.warning(f"Lazy LocalSheetCache init failed: {_ce}")
            LOCAL_CACHE = None
    return LOCAL_CACHE


def _release_local_cache() -> None:
    global LOCAL_CACHE
    if LOCAL_CACHE is not None:
        try:
            LOCAL_CACHE.close()
        except Exception:
            pass
    LOCAL_CACHE = None

SHEET_NUM = get_sheet_num_from_dir(BASE_DIR)
SERVICE_LABEL = getattr(settings, "SERVICE_NAME", f"CF-{SHEET_NUM}")
SHEET_ROUTE_PREFIX = f"/sheet{SHEET_NUM}"

if not os.path.exists(api_log_path):
    with open(api_log_path, 'w') as f:
        pass
try:
    os.chmod(api_log_path, 0o666)
except Exception:
    pass

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        build_rotating_file_handler(api_log_path),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(f"api_{SERVICE_LABEL.lower()}")

app = FastAPI(title=f"Discovery Engine - Discovery AI - {SERVICE_LABEL} (Domains DB)")

@app.middleware("http")
async def log_requests(request: Request, call_next):
    client_ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "unknown")
    logger.info(f"REQ FROM {client_ip}: {request.method} {request.url.path}")
    return await call_next(request)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

async def _daily_5am_ist_watchdog():
    """
    Background watchdog checking every 15 seconds:
    At 12:00 AM IST daily (00:00:00 - 00:04:59 IST), daily sheet clearing and domain refresh occurs.
    1. Terminates any active pipeline running for this sheet to prevent writing stale results.
    2. Snapshots eligible next-department domains & uncompleted carryover backlog before clear/rotation,
       and exports consolidated fleet eligible domains to Discovery Daily Processing sheet.
    3. Clears the Google Sheet (keeping rows 1 & 2) when online and rotates discovery_cache.csv.
    4. Auto-triggers clear-and-fetch rollover once cutoff passes (00:05 - 00:59 IST).
    """
    last_rotated_date = None
    last_cleared_date = None
    last_snapshot_date = None
    last_precrawl_date = None
    last_auto_start_attempt_ts = 0.0
    last_hygiene_ts = time.monotonic()
    local_eligible_recs = []
    FLUSH_FILE = os.path.join(BASE_DIR, ".flush_requested")
    sheet_num = SHEET_NUM
    logger.info(
        f"🕒 [{SERVICE_LABEL}] Daily 12:00 AM IST Watchdog initialized "
        "(21:00 Pre-Crawl Coordinator, 23:00 Scrape Stop, 23:30 Prediction Stop, 23:45 Tracxn Stop)."
    )
    while True:
        try:
            now_ist = get_now_ist()
            current_date_str = now_ist.strftime("%Y-%m-%d")

            # 21:00 IST Single-Coordinator Advance Pre-Crawl (Option A):
            # Sheet 1 triggers once/day at 21:00-22:30 IST while today's 4 sheets are still intact;
            # Sheet 3 acts as HA fallback at 21:10-22:30 IST if Sheet 3's next_day_pre_crawl.csv was not staged today.
            is_one_shot = os.getenv("ONE_SHOT_MODE", "false").strip().lower() in ("true", "1", "yes")
            if not is_one_shot and last_precrawl_date != current_date_str and not is_tc_gen_cutoff_window(now_ist):
                precrawl_hour_ok = (now_ist.hour == 21 and now_ist.minute >= (0 if sheet_num == 1 else 10)) or (now_ist.hour == 22 and now_ist.minute < 30)
                if sheet_num in (1, 3) and precrawl_hour_ok:
                    precrawl_csv_path = os.path.join(BASE_DIR, "next_day_pre_crawl.csv")
                    already_staged_today = False
                    if os.path.exists(precrawl_csv_path):
                        try:
                            mtime_ist = datetime.fromtimestamp(os.path.getmtime(precrawl_csv_path), tz=now_ist.tzinfo)
                            already_staged_today = mtime_ist.strftime("%Y-%m-%d") == current_date_str
                        except Exception:
                            already_staged_today = False
                    if already_staged_today:
                        last_precrawl_date = current_date_str
                    else:
                        last_precrawl_date = current_date_str
                        role_label = "Primary Coordinator (Sheet 1)" if sheet_num == 1 else "HA Fallback Coordinator (Sheet 3)"
                        logger.info(f"🌟 [21:00 IST Advance Pre-Crawl] {role_label} launching single-coordinator fleet staging for tomorrow...")
                        async def _run_2100_precrawl():
                            try:
                                from common.fleet_orchestrator import orchestrate_fleet_precrawl_relay
                                report = await orchestrate_fleet_precrawl_relay()
                                logger.info(f"✅ [21:00 IST Advance Pre-Crawl] Fleet staging complete: {report}")
                            except Exception as pce:
                                logger.error(f"❌ [21:00 IST Advance Pre-Crawl] Failed: {pce}", exc_info=True)
                        asyncio.create_task(_run_2100_precrawl())

            if is_nim_drain_cutoff_window(now_ist):
                # 23:30 IST Prediction Stop Flush: Signal active pipeline to stop new NIM/Gemini predictions
                if not os.path.exists(FLUSH_FILE):
                    try:
                        with open(FLUSH_FILE, "w") as f:
                            f.write(f"flush_requested_at={now_ist.isoformat()}")
                        logger.warning("🚨 [23:30 IST Watchdog] Created .flush_requested to halt predictions and flush buffers!")
                    except Exception as fe:
                        logger.error(f"Error creating .flush_requested: {fe}")

            # Outside wind-down / cutoff (00:05 AM - 23:29 PM IST): Clear .flush_requested
            if not is_nim_drain_cutoff_window(now_ist) and not is_5am_ist_cutoff(now_ist):
                if os.path.exists(FLUSH_FILE):
                    try:
                        os.remove(FLUSH_FILE)
                        logger.info("Cleared .flush_requested after 12:00 AM cutoff window.")
                    except Exception:
                        pass

            if is_5am_ist_cutoff(now_ist):
                active_pid = state.get("active_pid")
                if is_one_shot and active_pid:
                    logger.info("ℹ️ [12:00 AM Cutoff] ONE_SHOT_MODE active with running PID. Skipping midnight clear & cache rotation.")
                else:
                    if not is_one_shot and (active_pid or state.get("status") in ("running", "stopping")):
                        logger.warning(
                            f"⏰ 12:00 AM IST Daily Cutoff reached! Terminating active pipeline PID {active_pid} "
                            "so daily domain refresh can run cleanly."
                        )
                        if active_pid:
                            try:
                                await asyncio.to_thread(terminate_process_group, active_pid, 3.0)
                            except Exception as e:
                                logger.error(f"Error terminating PID {active_pid}: {e}")

                        async with state_lock:
                            state["status"] = "idle"
                            state["is_stopping"] = False
                            state["active_pid"] = None
                            state["current_task"] = None

                        EXEC_TRACKER.record_5am_cutoff()

                        if os.path.exists(STOP_FILE):
                            try: os.remove(STOP_FILE)
                            except Exception: pass
                        if os.path.exists(ACTIVE_FILE):
                            try: os.remove(ACTIVE_FILE)
                            except Exception: pass

                    target_sheet_id = settings.CF_SHEET_ID
                    target_sheet_name = (getattr(settings, "CF_EXTRACTING_SHEET_NAME", "") or get_sheet_str("CF_EXTRACTING_SHEET_NAME"))
                    sync_gc = None
                    try:
                        from common.advance_precrawl import get_gspread_client as get_sync_gspread_client
                        sync_gc = await asyncio.to_thread(get_sync_gspread_client)
                    except Exception as sge:
                        logger.warning(f"Could not init sync GSpread client during 12:00 AM cutoff: {sge}")

                    # 2a. BEFORE clear & cache rotation: snapshot eligible domains & full daily archive CSV
                    if last_snapshot_date != current_date_str:
                        try:
                            local_eligible_recs = await asyncio.to_thread(
                                snapshot_sheet_before_clear,
                                base_dir=BASE_DIR,
                                sync_gc=sync_gc,
                                sheet_id=target_sheet_id,
                                sheet_name=target_sheet_name,
                                local_cache=_get_local_cache(),
                                backlog_manager=BACKLOG_MANAGER,
                                snapshot_date=current_date_str,
                            )
                            last_snapshot_date = current_date_str
                        except Exception as se:
                            logger.error(f"Error capturing 12:00 AM pre-clear snapshot: {se}")

                    # 2b. Consolidated fleet export to Discovery Daily Processing sheet
                    try:
                        await coordinate_daily_eligible_export(
                            base_dir=BASE_DIR,
                            sync_gc=sync_gc,
                            sheet_num=sheet_num,
                            snapshot_date=current_date_str,
                            local_records=local_eligible_recs,
                            now_ist=now_ist,
                        )
                    except Exception as ee:
                        logger.error(f"Error coordinating 12:00 AM daily eligible export: {ee}")

                    # 2c. When not in CSV-only mode, clear sheet keeping only row 1 and 2
                    if last_cleared_date != current_date_str:
                        try:
                            from main import get_gspread_client
                            from common.bulk_pusher import handle_5am_sheet_cleanup
                            primary_mgr = await get_gspread_client()
                            if primary_mgr and target_sheet_id:
                                gc = await primary_mgr.authorize()
                                cleared, reason = await handle_5am_sheet_cleanup(
                                    sheet_dir=BASE_DIR,
                                    client=gc,
                                    sheet_id=target_sheet_id,
                                    sheet_name=target_sheet_name,
                                    keep_rows=2
                                )
                                if cleared:
                                    logger.info(f"🧹 [12:00 AM Cutoff] Sheet {target_sheet_id} cleared (kept rows 1 & 2).")
                                    async with state_lock:
                                        state["status"] = "idle"
                                        state["is_stopping"] = False
                                        state["active_pid"] = None
                                        state["current_task"] = None
                                else:
                                    logger.info(f"ℹ️ [12:00 AM Cutoff] Sheet cleanup skipped: {reason}")
                            # Clear local_sheet.csv at midnight rollover so stale rows are never reloaded
                            local_sheet_path = os.path.join(BASE_DIR, "local_sheet.csv")
                            if os.path.exists(local_sheet_path):
                                try:
                                    os.remove(local_sheet_path)
                                except OSError:
                                    pass
                            last_cleared_date = current_date_str
                        except Exception as ce:
                            logger.error(f"Error during 12:00 AM sheet cleanup: {ce}")

                    # 3. Rotate daily cache once per day during the 12:00 AM window & run full storage hygiene
                    if last_rotated_date != current_date_str:
                        try:
                            cache_obj = _get_local_cache()
                            if cache_obj:
                                archived = await asyncio.to_thread(
                                    cache_obj.rotate_daily_cache, ARCHIVE_CACHE_DIR, current_dt=now_ist
                                )
                                logger.info(f"📦 12:00 AM IST Daily Cache Rotation complete. Archived to {archived}, fresh cache active.")
                            _release_local_cache()
                            await asyncio.to_thread(
                                run_periodic_hygiene,
                                ROOT_DIR,
                                60.0,
                                30.0,
                                True,
                                7,
                            )
                            last_rotated_date = current_date_str
                        except Exception as re_err:
                            logger.error(f"Error during daily cache rotation/hygiene: {re_err}")

            # Periodic hourly temp-artifact & orphan-browser hygiene
            if (time.monotonic() - last_hygiene_ts) >= 3600.0:
                last_hygiene_ts = time.monotonic()
                try:
                    await asyncio.to_thread(run_periodic_hygiene, ROOT_DIR, 60.0, 30.0, False, 7)
                except Exception as he:
                    logger.debug(f"Hourly hygiene check skipped: {he}")

            # 4. Autonomous Daily Guardian (Self-healing daily restart & rollover)
            saved_exec_state = EXEC_TRACKER.get_state()
            should_start_today, start_reason = should_trigger_daily_guardian(saved_exec_state, state, current_dt=now_ist)
            if should_start_today:
                now_ts = time.time()
                if now_ts - last_auto_start_attempt_ts >= 60:
                    last_auto_start_attempt_ts = now_ts
                    if start_reason == "today_run_retry_interrupted":
                        logger.info(
                            f"🌟 [Autonomous Daily Guardian] Resuming interrupted run from Row 3: reason={start_reason} "
                            f"for date {current_date_str} at {now_ist.strftime('%H:%M:%S')} IST..."
                        )
                        asyncio.create_task(
                            run_pipeline_task(RunRequest(start_row=3, mode="full", sheet_id=settings.CF_SHEET_ID))
                        )
                    else:
                        logger.info(
                            f"🌟 [Autonomous Daily Guardian] Triggering daily batch start: reason={start_reason} "
                            f"for date {current_date_str} at {now_ist.strftime('%H:%M:%S')} IST..."
                        )
                        asyncio.create_task(run_clear_and_fetch_task(settings.CF_SHEET_ID))

            # 5. Autonomous Self-Healing Pipeline Launcher (Runs outside maintenance cutoff)
            if not is_pre_cutoff_window(now_ist) and not is_5am_ist_cutoff(now_ist):
                if state.get("active_pid") is None and state.get("current_task") is None:
                    exec_term = (saved_exec_state or {}).get("termination_reason")
                    exec_st = (saved_exec_state or {}).get("status")
                    # NEVER restart a completed or explicitly user-cancelled run!
                    if (
                        state.get("status") in ("succeeded", "stopped")
                        or exec_st == "completed"
                        or exec_term in ("completed", "user_cancelled")
                    ):
                        pass
                    else:
                        prog = state.get("progress", {})
                        total_domains = prog.get("total", 0)
                        current_done = prog.get("fully_completed", 0) or prog.get("current", 0)
                        if total_domains > 0 and current_done < total_domains:
                            now_ts = time.time()
                            if now_ts - last_auto_start_attempt_ts >= 60:
                                last_auto_start_attempt_ts = now_ts
                                logger.info(
                                    f"🌟 [Self-Healing Watchdog] Unstarted domains detected in sheet "
                                    f"({current_done}/{total_domains} completed). Auto-starting pipeline from Row 3..."
                                )
                                pipeline_req = RunRequest(start_row=3, mode="full", sheet_id=settings.CF_SHEET_ID)
                                asyncio.create_task(run_pipeline_task(pipeline_req))

            # Supervisor: check if active_pid died unexpectedly while state was running
            active_pid = state.get("active_pid")
            if active_pid and not is_pid_alive(active_pid) and state.get("status") == "running" and not state.get("is_stopping"):
                logger.warning(f"🚨 Supervisor watchdog detected active PID {active_pid} died unexpectedly.")
                EXEC_TRACKER.record_external_failure(-1)
                async with state_lock:
                    state["status"] = "failed"
                    state["active_pid"] = None
                    state["current_task"] = None
                should_resume, saved_state = EXEC_TRACKER.should_auto_resume()
                if should_resume and saved_state:
                    saved_sid = (saved_state.get("sheet_id") or "").strip()
                    current_sid = (settings.CF_SHEET_ID or "").strip()
                    if saved_sid and current_sid and saved_sid != current_sid:
                        logger.warning(
                            f"🔄 [Option A Cutover] Configured CF_SHEET_ID changed ({saved_sid} -> {current_sid}). "
                            "Skipping supervisor auto-resume on legacy sheet."
                        )
                        EXEC_TRACKER.record_user_stop()
                    else:
                        cnt = EXEC_TRACKER.increment_retry_count()
                        logger.warning(
                            f"Autonomous Smart Resume triggered by supervisor in 15s (attempt {cnt}/{EXEC_TRACKER.MAX_AUTO_RETRIES})..."
                        )
                        req = RunRequest(
                            start_row=3,
                            mode=saved_state.get("mode", "full"),
                            sheet_id=settings.CF_SHEET_ID
                        )
                        asyncio.create_task(_delayed_smart_resume(req, 15))

            await asyncio.sleep(15)
        except Exception as e:
            logger.error(f"Exception in _daily_5am_ist_watchdog: {e}")
            await asyncio.sleep(15)

async def _delayed_smart_resume(req: RunRequest, delay_sec: int):
    """Waits for a buffer, then autonomously smart-resumes the pipeline where it left off."""
    logger.info(f"⏳ Waiting {delay_sec}s buffer before autonomous smart resume...")
    await asyncio.sleep(delay_sec)
    if is_pre_cutoff_window() or is_5am_ist_cutoff():
        logger.warning("23:00-00:05 IST wind-down/cutoff active during resume delay. Postponing resume.")
        return
    if state["status"] in ("running", "stopping"):
        logger.info("Pipeline already running or stopping. Skipping auto-resume.")
        return
    logger.info(f"🚀 Autonomously resuming pipeline: start_row={req.start_row}, mode={req.mode}, sheet_id={req.sheet_id}")
    await run_pipeline_task(req)

async def _manual_ie_monitor_loop():
    """Detached 5-minute loop syncing completed P0 IE clear times (Roster Col N / 37-col IE sheets)."""
    await asyncio.sleep(45)
    try:
        from common.ie_router import run_ie_clear_time_monitor
        from common.pipeline_engine import get_gspread_client, get_gspread_client_backup
        agc = await get_gspread_client() or await get_gspread_client_backup()
        await run_ie_clear_time_monitor(agc, interval_seconds=300)
    except Exception as err:
        logger.error(f"❌ [Manual IE Monitor] Stopped unexpectedly: {err}", exc_info=True)


async def _auto_migrate_ops_49col_on_startup(target_sheet_id: str = "") -> None:
    """Runs idempotent 62-col A..BJ Operations sheet schema check off the event loop."""
    def _sync_migrate() -> None:
        from common.pipeline_engine import get_gspread_client_General
        from common.schema_constants import ensure_operations_62col_schema
        sid = target_sheet_id or getattr(settings, "CF_SHEET_ID", "")
        tab = (getattr(settings, "CF_EXTRACTING_SHEET_NAME", "") or get_sheet_str("CF_EXTRACTING_SHEET_NAME"))
        if not sid:
            return
        gc = get_gspread_client_General()
        sh = gc.open_by_key(sid)
        ws = sh.worksheet(tab)
        asyncio.run(ensure_operations_62col_schema(ws))
    try:
        await asyncio.to_thread(_sync_migrate)
    except Exception as mig_err:
        logger.warning(f"Startup 62-col migration preflight skipped/deferred: {mig_err}")


async def _startup_precrawl_check() -> None:
    """Auto-upgrades legacy next_day_pre_crawl.csv to 62-col and resumes incomplete Job ID generation."""
    await asyncio.sleep(8)
    try:
        from common.advance_precrawl import resume_incomplete_precrawl_if_needed
        folder_name = os.path.basename(BASE_DIR)
        sheet_num = int(folder_name.replace("Sheet", "")) if folder_name.startswith("Sheet") and folder_name[5:].isdigit() else 1
        await resume_incomplete_precrawl_if_needed(sheet_num, folder_name)
    except Exception as pc_err:
        logger.warning(f"Startup pre-crawl upgrade/resume check skipped: {pc_err}")


@app.on_event("startup")
async def startup_event():
    asyncio.create_task(asyncio.to_thread(run_periodic_hygiene, ROOT_DIR, 60.0, 30.0, False, 7))
    asyncio.create_task(_auto_migrate_ops_49col_on_startup())
    asyncio.create_task(_daily_5am_ist_watchdog())
    if SHEET_NUM == 1:
        asyncio.create_task(_manual_ie_monitor_loop())
    asyncio.create_task(_startup_precrawl_check())

    # Check if previous execution died due to desktop shutdown / power cut / reboot
    should_resume, saved_state = EXEC_TRACKER.should_auto_resume()
    if should_resume and saved_state:
        saved_sid = (saved_state.get("sheet_id") or "").strip()
        current_sid = (settings.CF_SHEET_ID or "").strip()
        if saved_sid and current_sid and saved_sid != current_sid:
            logger.warning(
                f"🔄 [Option A Cutover] System Startup detected .env CF_SHEET_ID change "
                f"({saved_sid} -> {current_sid}). Skipping auto-resume on legacy sheet and resetting execution state."
            )
            EXEC_TRACKER.record_user_stop()
        else:
            cnt = EXEC_TRACKER.increment_retry_count()
            logger.warning(
                f"🚨 System Startup: Detected external termination (desktop shutdown/infra failure) "
                f"from previous execution (PID {saved_state.get('active_pid')}, started {saved_state.get('start_time_ist')}). "
                f"Autonomous Smart Resume initiating in 10 seconds (attempt {cnt}/{EXEC_TRACKER.MAX_AUTO_RETRIES})..."
            )
            req = RunRequest(
                start_row=3,
                mode=saved_state.get("mode", "full"),
                sheet_id=settings.CF_SHEET_ID
            )
            asyncio.create_task(_delayed_smart_resume(req, 10))

security = HTTPBearer()

def verify_token(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if credentials.credentials != settings.SERVICE_AUTH_TOKEN:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

state_lock = asyncio.Lock()
state = {
    "status": "idle",
    "is_stopping": False,
    "current_task": None,
    "start_time": None,
    "active_pid": None,
    "progress": {"current": 0, "total": 0, "success": 0, "fail": 0}
}

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

def get_device_active_sheets() -> int:
    """Calculates active running sheets on this local device across Sheet1..Sheet4."""
    active_count = 0
    root_dir = os.path.dirname(BASE_DIR)
    current_folder = os.path.basename(BASE_DIR)

    for folder in ["Sheet1", "Sheet2", "Sheet3", "Sheet4"]:
        if folder == current_folder:
            if state.get("status") in ("running", "stopping"):
                active_count += 1
            continue

        f_dir = os.path.join(root_dir, folder)
        act_file = os.path.join(f_dir, ".active_state.json")
        prog_file = os.path.join(f_dir, ".progress.json")
        is_folder_active = False

        if os.path.exists(act_file):
            try:
                with open(act_file, "r") as f:
                    adata = json.load(f)
                pid = adata.get("pid")
                if pid:
                    if is_pid_alive(int(pid)):
                        is_folder_active = True
                    else:
                        try: os.remove(act_file)
                        except Exception: pass
            except Exception:
                pass

        if not is_folder_active and os.path.exists(prog_file):
            try:
                mtime = os.path.getmtime(prog_file)
                if (time.time() - mtime) < 45:
                    with open(prog_file, "r") as f:
                        pdata = json.load(f)
                    if pdata.get("current", 0) < pdata.get("total", 0):
                        is_folder_active = True
            except Exception:
                pass

        if is_folder_active:
            active_count += 1

    return active_count

async def run_pipeline_task(request: RunRequest):
    existing_prog = {"current": 0, "total": 0, "success": 0, "fail": 0}
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, "r") as pf:
                data = json.load(pf)
                if isinstance(data, dict):
                    existing_prog = data
        except Exception:
            pass

    async with state_lock:
        state["status"] = "running"
        state["is_stopping"] = False
        state["start_time"] = utc_now()
        state["progress"] = existing_prog

    if os.path.exists(STOP_FILE):
        try: os.remove(STOP_FILE)
        except Exception: pass

    try:

        effective_start_row = 3
        cmd = [sys.executable, "main.py", str(effective_start_row), request.mode]
        target_sheet = request.sheet_id or settings.CF_SHEET_ID
        if target_sheet:
            cmd.extend(["--sheet_id", target_sheet])

        logger.info(f"Starting {SERVICE_LABEL} pipeline (always from row {effective_start_row}): {' '.join(cmd)}")

        stdout_path = os.path.join(LOGS_DIR, "stdout.log")
        stderr_path = os.path.join(LOGS_DIR, "stderr.log")
        with open(stdout_path, "a") as out_f, open(stderr_path, "a") as err_f:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=out_f,
                stderr=err_f,
                cwd=BASE_DIR,
                start_new_session=True,
            )
            state["active_pid"] = process.pid
            logger.info(f"{SERVICE_LABEL} pipeline running with PID {process.pid}")

            EXEC_TRACKER.record_start(
                sheet=settings.SERVICE_NAME,
                sheet_id=target_sheet,
                start_row=effective_start_row,
                mode=request.mode,
                pid=process.pid
            )

            try:
                with open(ACTIVE_FILE, "w") as f:
                    json.dump({
                        "sheet": settings.SERVICE_NAME,
                        "active": True,
                        "pid": process.pid,
                        "start_time": state["start_time"]
                    }, f)
            except Exception:
                pass

            await process.wait()

        if state.get("is_stopping"):
            logger.info(f"{SERVICE_LABEL} pipeline stopped gracefully by user")
            EXEC_TRACKER.record_user_stop()
            state["status"] = "stopped"
        elif is_5am_ist_cutoff():
            logger.warning(f"{SERVICE_LABEL} pipeline stopped due to 12:00 AM IST daily cutoff")
            EXEC_TRACKER.record_5am_cutoff()
            state["status"] = "idle"
        elif process.returncode == 0:
            logger.info(f"{SERVICE_LABEL} pipeline completed successfully")
            EXEC_TRACKER.record_completion()
            state["status"] = "succeeded"
        else:
            logger.error(f"{SERVICE_LABEL} pipeline exited with code {process.returncode}")
            EXEC_TRACKER.record_external_failure(process.returncode)
            state["status"] = "failed"
            should_resume, saved_state = EXEC_TRACKER.should_auto_resume()
            if should_resume and saved_state:
                cnt = EXEC_TRACKER.increment_retry_count()
                logger.warning(
                    f"🚨 Pipeline terminated abnormally (code {process.returncode}). "
                    f"Autonomous Smart Resume scheduled in 15 seconds (attempt {cnt}/{EXEC_TRACKER.MAX_AUTO_RETRIES})..."
                )
                asyncio.create_task(_delayed_smart_resume(request, 15))

    except Exception as e:
        logger.error(f"Pipeline execution error: {e}")
        EXEC_TRACKER.record_external_failure(-1)
        state["status"] = "failed"
    finally:
        state["current_task"] = None
        state["active_pid"] = None
        state["is_stopping"] = False
        if os.path.exists(STOP_FILE):
            try: os.remove(STOP_FILE)
            except Exception: pass
        if os.path.exists(ACTIVE_FILE):
            try: os.remove(ACTIVE_FILE)
            except Exception: pass

def _get_status_response():
    try:
        if os.path.exists(PROGRESS_FILE):
            with open(PROGRESS_FILE, "r") as f:
                state["progress"] = json.load(f)
    except Exception: pass

    is_stopping = state.get("is_stopping", False)
    current_status = "stopping" if (is_stopping and state["status"] in ("running", "stopping")) else state["status"]
    worker_identity = os.environ.get("WORKER_IDENTITY", os.uname().nodename)
    is_vishnu = "vishnu" in worker_identity.lower() or "vishnu" in os.getenv("USER", "").lower()

    active_sheets = get_device_active_sheets()
    max_sheets = 999 if is_vishnu else 2

    prog = state.get("progress", {})
    curr_phase = prog.get("phase", "Running" if state["status"] in ("running", "stopping") else "Idle")
    
    from common.key_manager import get_sheet_tracxn_tokens, get_sheet_all_nim_keys
    raw_tc_tokens = get_sheet_tracxn_tokens(SHEET_NUM, include_idle_sibling=True)
    if not raw_tc_tokens and getattr(settings, "Tracxn_API_Token", None):
        raw_tc_tokens = [settings.Tracxn_API_Token]
    total_tc_keys = len(get_sheet_tracxn_tokens(SHEET_NUM, include_idle_sibling=False)) or len(raw_tc_tokens) or 4
    active_tc = prog.get("active_tc_keys", 0)
    if not active_tc:
        active_tc = len(raw_tc_tokens) or total_tc_keys

    all_gemini_keys = list(dict.fromkeys([
        k.strip()
        for env_name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GEMINI_TOKEN")
        for k in os.getenv(env_name, "").split(",")
        if k.strip()
    ]))
    total_gemini_keys = len(all_gemini_keys) or 1
    active_gemini = prog.get("active_gemini_keys", 0)
    if not active_gemini:
        active_gemini = total_gemini_keys

    sheet_nim_keys = get_sheet_all_nim_keys(SHEET_NUM, include_idle_sibling=True)
    active_nim = prog.get("active_nim_keys", 0)
    if not active_nim:
        active_nim = len(sheet_nim_keys) if sheet_nim_keys else 17
    
    active_workers_count = prog.get("active_workers", 48 if state["status"] in ("running", "stopping") else 0)
    nim_w = prog.get("nim_workers", 16)
    down_w = prog.get("downstream_workers", 32)
    if state["status"] in ("running", "stopping"):
        workers_phase = f"{active_workers_count} workers ({nim_w} NIM + {down_w} Gemini/Tracxn)"
    elif "Review" in curr_phase or "Phase 3" in curr_phase:
        workers_phase = "14 review workers"
    elif "Phase 4" in curr_phase or "Ingestion" in curr_phase:
        workers_phase = "Batch writer (size 100)"
    else:
        workers_phase = "0 (Idle)"

    try:
        import psutil
        cpu_pct = round(psutil.cpu_percent(interval=None), 1)
        mem_pct = round(psutil.virtual_memory().percent, 1)
        dev_health = "HEALTHY" if cpu_pct < 85 and mem_pct < 85 else "THROTTLED"
    except Exception:
        cpu_pct = 0.0
        mem_pct = 0.0
        dev_health = "UNKNOWN"

    stage_details = prog.get("stage_details", "")
    current_val = prog.get("current", 0)
    total_val = prog.get("total", 0)
    success_val = prog.get("success", 0)
    fail_val = prog.get("fail", 0)

    # 1. First priority: Exact phase metrics recorded in progress
    scraped_count = prog.get("scraped_count")
    nim_count = prog.get("nim_count")
    gemini_count = prog.get("gemini_count")
    tracxn_count = prog.get("tracxn_count")

    # 2. Telemetry heuristics fallback if not in progress
    if tracxn_count is None:
        m_already = re.search(r"(\d+)\s+already completed", stage_details)
        m_comp = re.search(r"(\d+)/\d+\s+fully completed", stage_details)
        if m_comp:
            tracxn_count = int(m_comp.group(1))
        elif m_already:
            tracxn_count = int(m_already.group(1))
        else:
            tracxn_count = current_val

    if nim_count is None:
        m_nim = re.search(r"(\d+)/\d+\s+summarized", stage_details)
        m_already_sum = re.search(r"(\d+)\s+already summarized", stage_details)
        if m_nim:
            nim_count = int(m_nim.group(1))
        elif m_already_sum:
            nim_count = int(m_already_sum.group(1))
        else:
            nim_count = 0

    if gemini_count is None:
        gemini_count = 0

    tc_success = prog.get("tc_success")
    if tc_success is None:
        m_tc_succ = re.search(r"(\d+)\s+success", stage_details, re.IGNORECASE)
        if m_tc_succ:
            tc_success = int(m_tc_succ.group(1))
        else:
            tc_success = success_val if (success_val is not None and success_val != scraped_count) else scraped_count

    if scraped_count is None:
        m_tc = re.search(r"(\d+)\s+resolved", stage_details, re.IGNORECASE)
        if m_tc:
            scraped_count = int(m_tc.group(1))
        else:
            scraped_count = tc_success if tc_success is not None else (success_val if success_val is not None else 0)

    completed_count = prog.get("fully_completed", tracxn_count if tracxn_count is not None else current_val)

    # Any fully completed tracxn domain must have completed Gemini predictions
    if tracxn_count is not None and (gemini_count is None or tracxn_count > gemini_count):
        gemini_count = tracxn_count

    # Enforce cascading waterfall ceiling: Tracxn <= Gemini <= NIM
    if nim_count is not None and nim_count > 0:
        gemini_count = min(gemini_count if gemini_count is not None else 0, nim_count)
        tracxn_count = min(tracxn_count if tracxn_count is not None else 0, gemini_count)
        completed_count = min(completed_count, tracxn_count)

    # Bounding: each stage count must not exceed total_val
    if total_val >= 1000:
        scraped_count = min(scraped_count if scraped_count is not None else 0, total_val)
        tc_success = min(tc_success if tc_success is not None else 0, total_val)
        nim_count = min(nim_count if nim_count is not None else 0, total_val)
        gemini_count = min(gemini_count if gemini_count is not None else 0, total_val)
        tracxn_count = min(tracxn_count if tracxn_count is not None else 0, total_val)
        completed_count = min(completed_count, total_val)

    base_payload = {
        "status": current_status,
        "active": state["status"] in ("running", "stopping"),
        "is_stopping": is_stopping,
        "progress_current": completed_count,
        "progress_total": total_val,
        "progress_success": tc_success,
        "progress_fail": fail_val,
        "scraped_count": scraped_count,
        "tc_success": tc_success,
        "nim_count": nim_count,
        "gemini_count": gemini_count,
        "tracxn_count": completed_count,
        "fully_completed": completed_count,
        "pf_completed": prog.get("pf_completed", completed_count),
        "phase": curr_phase,
        "stage_details": stage_details,
        "pending_tc": prog.get("pending_tc", 0),
        "pipeline_mode": prog.get("mode", ""),
        "active_tc_keys": active_tc,
        "total_tc_keys": total_tc_keys,
        "active_nim_keys": active_nim,
        "total_nim_keys": len(sheet_nim_keys) or 17,
        "active_gemini_keys": active_gemini,
        "total_gemini_keys": total_gemini_keys,
        "workers_per_phase": workers_phase,
        "active_workers": active_workers_count,
        "cpu_percent": cpu_pct,
        "memory_percent": mem_pct,
        "device_health": dev_health,
        "workerName": f"{worker_identity}-{SERVICE_LABEL}-Pipeline",
        "sheet_id": settings.CF_SHEET_ID,
        "device_active_sheets": active_sheets,
        "device_max_sheets": max_sheets
    }
    if "eligible_completed" in prog:
        base_payload["eligible_completed"] = prog["eligible_completed"]
    return build_sheet_status_payload(BASE_DIR, raw_progress=base_payload, cache=LOCAL_CACHE)

async def _cancel():
    if state["active_pid"]:
        if state.get("is_stopping"):
            try:
                await asyncio.to_thread(terminate_process_group, state["active_pid"], 0.0)
                logger.info(f"Force killed process group for PID {state['active_pid']}")
            except Exception as e:
                logger.error(f"Failed to kill: {e}")
            state["status"] = "idle"
            state["is_stopping"] = False
            state["active_pid"] = None
            EXEC_TRACKER.record_user_stop()
            if os.path.exists(STOP_FILE):
                try: os.remove(STOP_FILE)
                except Exception: pass
            if os.path.exists(ACTIVE_FILE):
                try: os.remove(ACTIVE_FILE)
                except Exception: pass
            return {"status": "ok", "message": "Force terminated"}

        state["is_stopping"] = True
        state["status"] = "stopping"
        EXEC_TRACKER.record_user_stop()
        try:
            with open(STOP_FILE, "w") as f:
                f.write("stop")
        except Exception: pass

        try:
            pid_to_stop = state["active_pid"]
            try:
                pgid = os.getpgid(pid_to_stop)
                if pgid != os.getpgid(0) and hasattr(os, "killpg"):
                    os.killpg(pgid, signal.SIGTERM)
                else:
                    os.kill(pid_to_stop, signal.SIGTERM)
            except Exception:
                os.kill(pid_to_stop, signal.SIGTERM)
            logger.info(f"Sent SIGTERM to process group for PID {pid_to_stop}")
        except Exception: pass

        return {"status": "stopping", "message": "Graceful stop requested."}

    state["status"] = "idle"
    state["is_stopping"] = False
    return {"status": "ok"}

def tail_file(filepath: str, max_lines: int = 200) -> str:
    from common.system_health import tail_log_file
    return tail_log_file(filepath, max_lines=max_lines)

def _get_logs_response(lines: int = 200, log_type: str = "all"):
    worker_identity = os.environ.get("WORKER_IDENTITY", os.uname().nodename)
    result = {
        "status": "ok",
        "service": settings.SERVICE_NAME,
        "worker": f"{worker_identity}-{settings.SERVICE_NAME}-Pipeline",
        "timestamp": utc_now(),
        "lines_requested": lines,
        "logs": {},
        "available_files": []
    }

    api_log_file = os.path.join(LOGS_DIR, "api.logs") if os.path.exists(os.path.join(LOGS_DIR, "api.logs")) else os.path.join(LOGS_DIR, "api.log")
    log_mapping = {
        "discovery": os.path.join(LOGS_DIR, "discovery.log"),
        "stdout": os.path.join(LOGS_DIR, "stdout.log"),
        "stderr": os.path.join(LOGS_DIR, "stderr.log"),
        "api": api_log_file,
    }

    if os.path.exists(LOGS_DIR):
        result["available_files"] = [f for f in os.listdir(LOGS_DIR) if os.path.isfile(os.path.join(LOGS_DIR, f))]

    if log_type == "all":
        for k, path in log_mapping.items():
            result["logs"][k] = tail_file(path, lines)
    elif log_type in log_mapping:
        result["logs"][log_type] = tail_file(log_mapping[log_type], lines)
    else:
        custom_path = os.path.join(LOGS_DIR, log_type)
        if os.path.exists(custom_path) and os.path.commonpath([LOGS_DIR, custom_path]) == LOGS_DIR:
            result["logs"][log_type] = tail_file(custom_path, lines)
        else:
            result["logs"][log_type] = f"Log type '{log_type}' not found."

    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, "r") as f:
                result["progress"] = json.load(f)
        except Exception:
            pass

    return result

for prefix in ["/discovery", SHEET_ROUTE_PREFIX]:
    app.add_api_route(f"{prefix}/health", lambda: {"status": "ok", "service": SERVICE_LABEL, "sheet_num": SHEET_NUM, "timestamp": utc_now()}, methods=["GET"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/status", _get_status_response, methods=["GET"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/logs", _get_logs_response, methods=["GET"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/cancel", _cancel, methods=["POST"], dependencies=[Depends(verify_token)])

from common.mis_snapshot_api import register_mis_snapshot_routes as _register_mis_snapshot_routes
_register_mis_snapshot_routes(
    app=app,
    prefixes=["/discovery", SHEET_ROUTE_PREFIX],
    base_dir=BASE_DIR,
    sheet_num=SHEET_NUM,
    sheet_id=settings.CF_SHEET_ID,
    verify_token_dep=verify_token,
    engine_name="FWD",
)

async def start_pipeline(req: RunRequest, background_tasks: BackgroundTasks):
    if is_pre_cutoff_window() or is_5am_ist_cutoff():
        return {
            "status": "error",
            "message": "Cannot start pipeline between 11:00 PM - 12:05 AM IST. Nightly wind-down / domain refresh in progress."
        }

    if state["status"] in ("running", "stopping"):
        return {"status": "error", "message": "Pipeline already running or stopping for this sheet"}

    worker_identity = os.environ.get("WORKER_IDENTITY", os.uname().nodename)
    is_vishnu = "vishnu" in worker_identity.lower() or "vishnu" in os.getenv("USER", "").lower()
    active_sheets = get_device_active_sheets()

    if not is_vishnu and active_sheets >= 2:
        return {
            "status": "busy",
            "message": f"Device capacity reached ({active_sheets}/2 active sheets). Maximum 2 concurrent sheets allowed on this host."
        }

    EXEC_TRACKER.reset_retry_count()
    background_tasks.add_task(run_pipeline_task, req)
    return {"status": "accepted", "sheet_id": req.sheet_id or settings.CF_SHEET_ID}

for prefix in ["/discovery", SHEET_ROUTE_PREFIX]:
    app.add_api_route(f"{prefix}/start", start_pipeline, methods=["POST"], dependencies=[Depends(verify_token)])

async def run_clear_and_fetch_task(sheet_id: str):
    async with state_lock:
        if state.get("current_task") == "clear_and_fetch":
            logger.info(f"ℹ️ Clear & Fetch already in progress for sheet {sheet_id}. Skipping redundant call.")
            return
        state["current_task"] = "clear_and_fetch"

    try:
        if "unittest" not in sys.modules:
            reload_all_common_modules()
        if os.getenv("ENABLE_PYTHON_LEGACY_MIS_WRITER", "false").strip().lower() == "true":
            try:
                from common.mis_reporter import run_all_daily_mis_updates
                mis_res = await asyncio.to_thread(run_all_daily_mis_updates)
                logger.info(f"📊 Daily MIS updates completed: {mis_res}")
            except Exception as mis_err:
                logger.warning(f"⚠️ Daily MIS update error (continuing clear-and-fetch): {mis_err}")
        else:
            logger.info("ℹ️ Skipping legacy Python MIS writer (Central MIS managed by Apps Script mis_data_sync.js).")

        precrawl_csv = os.path.join(BASE_DIR, "next_day_pre_crawl.csv")
        folder_name = os.path.basename(BASE_DIR)
        count = 0

        if os.path.exists(precrawl_csv):
            logger.info(f"📂 Found advance pre-crawl CSV ({precrawl_csv}). Loading pre-crawled domains with Job IDs into sheet {sheet_id}...")
            from common.advance_precrawl import load_precrawl_to_sheet
            count = await asyncio.to_thread(load_precrawl_to_sheet, sheet_id, folder_name)
            logger.info(f"✅ Loaded {count} pre-crawled domains with Job IDs to sheet {sheet_id}.")
        else:
            logger.info(f"ℹ️ No advance pre-crawl CSV found at {precrawl_csv}. Falling back to live Tracxn ingestion...")
            from common.tracxn_domain_ingestor import TracxnDomainIngestor
            ingestor = TracxnDomainIngestor()
            sheet_cfg = {
                "name": f"Sheet {SHEET_NUM} ({SERVICE_LABEL})",
                "sheet_id": sheet_id,
                "sheet_num": SHEET_NUM,
                "folder": f"Sheet{SHEET_NUM}",
            }
            count = await asyncio.to_thread(ingestor.ingest_domains_for_sheet, sheet_cfg, clear_first=True)
            logger.info(f"✅ Live Ingestion completed for sheet {sheet_id}: {count} domains ingested.")

        is_one_shot = os.getenv("ONE_SHOT_MODE", "false").strip().lower() in ("true", "1", "yes")
        carryover_enabled = os.getenv("ENABLE_DAILY_CARRYOVER", "false").strip().lower() in ("true", "1", "yes")
        # Skip loading sync GSpread client & 400 MB LOCAL_CACHE when daily carryover is disabled
        if not is_one_shot and carryover_enabled:
            try:
                from common.advance_precrawl import get_gspread_client as get_sync_gspread_client
                sync_gc = await asyncio.to_thread(get_sync_gspread_client)
            except Exception:
                sync_gc = None
            try:
                target_sheet_name = (getattr(settings, "CF_EXTRACTING_SHEET_NAME", "") or get_sheet_str("CF_EXTRACTING_SHEET_NAME"))
                carried_over = await asyncio.to_thread(
                    append_carryover_backlog_sync,
                    BACKLOG_MANAGER,
                    sync_gc,
                    sheet_id,
                    target_sheet_name,
                    BASE_DIR,
                    _get_local_cache(),
                )
                if carried_over > 0:
                    count = (count or 0) + carried_over
                    logger.info(f"🔁 Appended {carried_over} carry-over backlog domains (total sheet batch: {count}).")
            except Exception as be:
                logger.error(f"Error appending carry-over backlog for sheet {sheet_id}: {be}")
            finally:
                _release_local_cache()

        if sheet_id:
            try:
                from common.advance_precrawl import get_gspread_client as get_sync_gspread_client
                from common.schema_constants import apply_section_left_borders_sync
                target_sheet_name = (getattr(settings, "CF_EXTRACTING_SHEET_NAME", "") or get_sheet_str("CF_EXTRACTING_SHEET_NAME"))
                def _apply_borders():
                    gc_b = get_sync_gspread_client()
                    ws_b = gc_b.open_by_key(sheet_id).worksheet(target_sheet_name)
                    apply_section_left_borders_sync(ws_b)
                await asyncio.to_thread(_apply_borders)
            except Exception as b_err:
                logger.warning(f"Post-ingestion section border update skipped for {sheet_id}: {b_err}")

        if count and count > 0:
            init_prog = {
                "current": 0,
                "total": count,
                "success": 0,
                "fail": 0,
                "scraped_count": 0,
                "tc_success": 0,
                "nim_count": 0,
                "gemini_count": 0,
                "tracxn_count": 0,
                "eligible_completed": 0,
                "phase": "Starting fresh daily batch",
                "stage_details": f"Ingested {count} fresh domains",
                "pending_tc": 0,
                "mode": "full"
            }
            try:
                with open(PROGRESS_FILE, "w") as pf:
                    json.dump(init_prog, pf)
            except Exception:
                pass
            state["progress"] = init_prog

            if is_5am_ist_cutoff():
                dt = get_now_ist()
                wait_secs = max(5, (5 - dt.minute) * 60 - dt.second + 2)
                logger.info(f"⏳ Clear & Fetch completed ({count} domains). Waiting {wait_secs}s for 12:05 AM IST cutoff window to pass before starting pipeline...")
                await asyncio.sleep(wait_secs)

            logger.info(f"🚀 Auto-starting discovery engine pipeline for sheet {sheet_id} (start_row=3, mode=full)...")
            EXEC_TRACKER.reset_retry_count()
            pipeline_req = RunRequest(start_row=3, mode="full", sheet_id=sheet_id)
            await run_pipeline_task(pipeline_req)
        else:
            logger.warning(f"⚠️ Clear & Fetch returned {count} domains for sheet {sheet_id}. Downstream pipeline auto-start skipped to prevent running on an empty sheet.")
    except Exception as e:
        logger.error(f"❌ Clear & Fetch failed for sheet {sheet_id}: {e}", exc_info=True)
    finally:
        async with state_lock:
            if state.get("current_task") == "clear_and_fetch":
                state["current_task"] = None

async def clear_and_fetch_domains_route(background_tasks: BackgroundTasks, req: Optional[RunRequest] = None):
    target_sheet_id = (req.sheet_id if req else None) or settings.CF_SHEET_ID
    background_tasks.add_task(run_clear_and_fetch_task, target_sheet_id)
    return {
        "status": "accepted",
        "message": "Clear and fetch domains initiated in background",
        "sheet_id": target_sheet_id
    }

async def advance_precrawl_route(req: Optional[RunRequest] = None):
    target_sheet_id = (req.sheet_id if req else None) or settings.CF_SHEET_ID
    from common.advance_precrawl import spawn_advance_precrawl_subprocess
    folder_name = os.path.basename(BASE_DIR)
    pid = spawn_advance_precrawl_subprocess(folder_name, sheet_num=SHEET_NUM, budget=15000)
    return {
        "status": "accepted",
        "message": f"Advance pre-crawl for tomorrow launched as isolated background process (PID {pid}) for {folder_name} (15,000 budget)",
        "sheet_id": target_sheet_id,
        "pid": pid
    }

async def deduplicate_fleet_route():
    from common.fleet_deduplicator import clean_and_deduplicate_all_sheets
    report = await asyncio.to_thread(clean_and_deduplicate_all_sheets, dry_run=False)
    return {
        "status": "success",
        "message": "Fleet deduplication completed successfully",
        "report": report
    }

for prefix in ["/discovery", SHEET_ROUTE_PREFIX]:
    app.add_api_route(f"{prefix}/clear-and-fetch", clear_and_fetch_domains_route, methods=["POST"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/fetch-domains", clear_and_fetch_domains_route, methods=["POST"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/advance-precrawl", advance_precrawl_route, methods=["POST"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/deduplicate", deduplicate_fleet_route, methods=["POST"], dependencies=[Depends(verify_token)])

@app.get("/fleet/cache/{domain}", dependencies=[Depends(verify_token)])
async def get_fleet_cache(domain: str):
    clean_d = str(domain).strip().lower()
    cache_obj = _get_local_cache()
    if cache_obj:
        rec = cache_obj.get(clean_d)
        if rec:
            return {"status": "ok", "found": True, "domain": clean_d, "record": rec}
    return {"status": "ok", "found": False, "domain": clean_d, "record": None}

@app.post("/fleet/co-process/nim-summarize", dependencies=[Depends(verify_token)])
async def co_process_nim_summarize(req: FleetSummarizeRequest):
    results = []
    try:
        from main import Nvidia_API_ASYNC
    except ImportError:
        Nvidia_API_ASYNC = None

    for item in req.items:
        domain = item.get("domain", "")
        prompt = item.get("prompt", "")
        summary = ""
        success = False
        if Nvidia_API_ASYNC and prompt:
            try:
                summary = await Nvidia_API_ASYNC(prompt)
                success = bool(summary and len(summary) > 20)
            except Exception as e:
                logger.error(f"Peer co-processing failed for {domain}: {e}")
        results.append({
            "domain": domain,
            "success": success,
            "summary": summary
        })
    return {"status": "ok", "results": results}

@app.get("/fleet/staged-domains", dependencies=[Depends(verify_token)])
async def get_sheet_staged_domains():
    folder_name = os.path.basename(BASE_DIR)
    domains = set()
    staged_json = os.path.join(BASE_DIR, "staged_domains.json")
    if os.path.exists(staged_json):
        try:
            with open(staged_json, "r", encoding="utf-8") as f:
                d_list = json.load(f)
                if isinstance(d_list, list):
                    domains.update(d.strip().lower() for d in d_list if d)
        except Exception:
            pass

    precrawl_csv = os.path.join(BASE_DIR, "next_day_pre_crawl.csv")
    if os.path.exists(precrawl_csv):
        try:
            import csv
            with open(precrawl_csv, "r", encoding="utf-8") as cf:
                for row in csv.reader(cf):
                    if row and row[0].strip():
                        domains.add(row[0].strip().lower())
        except Exception:
            pass

    return {
        "status": "ok",
        "sheet": folder_name,
        "count": len(domains),
        "domains": list(domains)
    }

@app.get("/fleet/historical-domains", dependencies=[Depends(verify_token)])
async def get_sheet_historical_domains(days: int = 7):
    from common.fleet_deduplicator import DailyProcessedRegistry
    registry = DailyProcessedRegistry()
    domains = registry.get_historical_processed(days=days, include_peer_endpoints=False)
    return {
        "status": "ok",
        "sheet": os.path.basename(BASE_DIR),
        "days": days,
        "count": len(domains),
        "domains": list(domains)
    }

class FleetFetchAndStageRequest(BaseModel):
    exclusions: Optional[List[str]] = None
    async_mode: bool = False

@app.post("/fleet/fetch-and-stage", dependencies=[Depends(verify_token)])
async def fetch_and_stage_route(req: Optional[FleetFetchAndStageRequest] = None):
    folder_name = os.path.basename(BASE_DIR)
    sheet_num = SHEET_NUM
    from common.fleet_orchestrator import (
        FLEET_NODES,
        fetch_and_stage_sheet,
        get_peer_staged_domains,
        initialize_fleet_exclusion_pool,
        start_async_fetch_and_stage,
    )
    exclusions = await asyncio.to_thread(initialize_fleet_exclusion_pool)
    if req and req.exclusions:
        exclusions.update(d.strip().lower() for d in req.exclusions if d)
    preceding_sheets = [s for s in sorted(FLEET_NODES.keys()) if s < sheet_num]
    if preceding_sheets:
        peer_doms = await get_peer_staged_domains(preceding_sheets)
        exclusions.update(peer_doms)

    if req and req.async_mode:
        job_info = start_async_fetch_and_stage(sheet_num, exclusions)
        return JSONResponse(status_code=202, content={"status": "accepted", "sheet": folder_name, **job_info})

    rows = await fetch_and_stage_sheet(sheet_num, exclusions)
    return {
        "status": "ok",
        "sheet": folder_name,
        "domains_staged": len(rows)
    }

@app.get("/fleet/stage-status", dependencies=[Depends(verify_token)])
async def fleet_stage_status_route():
    from common.fleet_orchestrator import get_stage_job_status
    return get_stage_job_status(SHEET_NUM)

@app.post("/fleet/generate-job-ids", dependencies=[Depends(verify_token)])
async def generate_job_ids_route():
    folder_name = os.path.basename(BASE_DIR)
    sheet_num = int(folder_name.replace("Sheet", "") if "Sheet" in folder_name else 1)
    from common.fleet_orchestrator import dispatch_job_generation_task
    await dispatch_job_generation_task(sheet_num)
    return {
        "status": "ok",
        "sheet": folder_name,
        "message": "Background Tech Crawler Job ID generation dispatched"
    }

@app.get("/fleet/eligible-domains", dependencies=[Depends(verify_token)])
async def fleet_eligible_domains_route(date: Optional[str] = None):
    try:
        from common.advance_precrawl import get_gspread_client as get_sync_gspread_client
        sync_gc = await asyncio.to_thread(get_sync_gspread_client)
    except Exception:
        sync_gc = None
    target_sheet_name = (getattr(settings, "CF_EXTRACTING_SHEET_NAME", "") or get_sheet_str("CF_EXTRACTING_SHEET_NAME"))
    return await asyncio.to_thread(
        get_eligible_domains_payload,
        base_dir=BASE_DIR,
        sync_gc=sync_gc,
        sheet_id=settings.CF_SHEET_ID,
        sheet_name=target_sheet_name,
        local_cache=_get_local_cache(),
        date_param=date,
    )

@app.post("/fleet/orchestrate-precrawl", dependencies=[Depends(verify_token)])
async def orchestrate_precrawl_route():
    from common.fleet_orchestrator import orchestrate_fleet_precrawl_relay
    report = await orchestrate_fleet_precrawl_relay()
    return report

class ExportEligibleRequest(BaseModel):
    sheet_num: Optional[int] = None
    snapshot_date: Optional[str] = None
    trigger_next: bool = True

@app.post("/fleet/export-eligible", dependencies=[Depends(verify_token)])
async def fleet_export_eligible_route(
    background_tasks: BackgroundTasks,
    req: Optional[ExportEligibleRequest] = None
):
    folder_name = os.path.basename(BASE_DIR)
    default_num = int(folder_name.replace("Sheet", "") if "Sheet" in folder_name else 1)
    from common.key_manager import get_fleet_role
    if get_fleet_role() == "nim" and (req is None or not req.sheet_num):
        target_num = 5
    else:
        target_num = req.sheet_num if (req and req.sheet_num) else default_num

    snap_date = req.snapshot_date if req else None
    trig_next = req.trigger_next if req else True

    from common.daily_eligible_exporter import export_sheet_eligible_relay_node
    background_tasks.add_task(
        export_sheet_eligible_relay_node,
        sheet_num=target_num,
        snapshot_date=snap_date,
        trigger_next=trig_next,
    )
    return {
        "status": "accepted",
        "sheet_num": target_num,
        "folder": folder_name,
        "message": f"Relay export started in background for node {target_num}"
    }


@app.get("/mis/published-domains", dependencies=[Depends(verify_token)])
async def mis_published_domains_route(start_date: str, end_date: str):
    """Live Tracxn API lookup for Unified_Engine_Processed published domains in [start_date, end_date] (DD-MM-YYYY)."""
    from common.mis_reporter import fetch_published_domains_for_range
    data = await asyncio.to_thread(fetch_published_domains_for_range, start_date, end_date)
    return JSONResponse(
        content=data,
        headers={"Access-Control-Allow-Origin": "*"},
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=settings.DISCOVERY_PORT)
