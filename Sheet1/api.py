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
    get_now_ist,
    ExecutionTracker,
)
from common.local_cache import is_pid_alive
from common.dashboard_metrics import build_sheet_status_payload

EXEC_STATE_FILE = os.path.join(BASE_DIR, ".execution_state.json")
EXEC_TRACKER = ExecutionTracker(EXEC_STATE_FILE)


def reload_all_common_modules() -> None:
    """Reload mutable common submodules in-process before scheduled fetch cycles."""
    import importlib
    for name, mod in list(sys.modules.items()):
        if name.startswith("common.") and mod is not None:
            try:
                importlib.reload(mod)
            except Exception:
                pass

try:
    LOCAL_CACHE = LocalSheetCache(CACHE_FILE)
except Exception as _ce:
    LOCAL_CACHE = None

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
        logging.FileHandler(api_log_path, mode="a"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("api_cf-1")

app = FastAPI(title="Discovery Engine - Discovery AI - CF-1 (Domains DB)")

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

async def _process_supervisor_loop():
    """
    24x7 Continuous Process Supervisor (every 15 seconds):
      1. Detects unexpected child pipeline termination and schedules Smart Resume.
      2. Auto-starts idle uncompleted batches when domains remain unfinished.
    """
    last_auto_start_attempt_ts = 0.0
    logger.info("🕒 24x7 Continuous Mode enabled (Crash Supervisor active; daily cutoffs disabled).")
    while True:
        try:
            is_one_shot = os.getenv("ONE_SHOT_MODE", "false").strip().lower() in ("true", "1", "yes")
            if state.get("active_pid") is None and state.get("current_task") is None:
                if is_one_shot and state.get("status") == "succeeded":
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
                                f"🌟 [Self-Healing Supervisor] Unstarted domains detected in sheet "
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
                    cnt = EXEC_TRACKER.increment_retry_count()
                    logger.warning(
                        f"Autonomous Smart Resume triggered by supervisor in 15s (attempt {cnt}/{EXEC_TRACKER.MAX_AUTO_RETRIES})..."
                    )
                    req = RunRequest(
                        start_row=3,
                        mode=saved_state.get("mode", "full"),
                        sheet_id=saved_state.get("sheet_id", settings.CF_SHEET_ID)
                    )
                    asyncio.create_task(_delayed_smart_resume(req, 15))

            await asyncio.sleep(15)
        except Exception as e:
            logger.error(f"Exception in _process_supervisor_loop: {e}")
            await asyncio.sleep(15)


async def _delayed_smart_resume(req: RunRequest, delay_sec: int):
    """Waits for a buffer, then autonomously smart-resumes the pipeline where it left off."""
    logger.info(f"⏳ Waiting {delay_sec}s buffer before autonomous smart resume...")
    await asyncio.sleep(delay_sec)
    if state["status"] in ("running", "stopping"):
        logger.info("Pipeline already running or stopping. Skipping auto-resume.")
        return
    logger.info(f"🚀 Autonomously resuming pipeline: start_row={req.start_row}, mode={req.mode}, sheet_id={req.sheet_id}")
    await run_pipeline_task(req)

async def _ie_clear_time_monitor_loop():
    """Background 5-minute IST Clear Time sync loop across all IE Console sheets."""
    await asyncio.sleep(15)
    while True:
        try:
            from common.pipeline_engine import get_gspread_client
            from common.ie_router import run_ie_clear_time_monitor
            agcm = await get_gspread_client()
            await run_ie_clear_time_monitor(agcm, interval_seconds=300)
        except Exception as e:
            logger.error(f"❌ [IE Clear Time Monitor] Error: {e}", exc_info=True)
            await asyncio.sleep(30)


async def _tag_removal_daily_loop():
    """Daily 00:30 IST scheduled removal of due 'bu_OR_tagremoval' tags and expired Tracker rows."""
    await asyncio.sleep(20)
    while True:
        try:
            from common.pipeline_engine import get_gspread_client
            from common.tag_removal_runner import run_daily_tag_removal_scheduler
            await run_daily_tag_removal_scheduler(get_gspread_client, target_hour=0, target_minute=30)
        except Exception as e:
            logger.error(f"❌ [Daily 00:30 Tag Removal] Error: {e}", exc_info=True)
            await asyncio.sleep(60)


async def _mis_snapshot_daily_loop():
    """Daily 23:55 IST pre-midnight MIS snapshot writer (OR Console persists multi-day rows)."""
    from common.tag_removal_runner import compute_seconds_until_next_ist_time
    from common.mis_snapshot_api import build_and_save_or_mis_snapshot_live, resolve_mis_snapshot_date, _IST
    from common.gemini_call_tracker import flush_gemini_call_tracker
    from common.cdp_source_tracker import flush_cdp_source_tracker
    last_snap_date = None
    while True:
        try:
            wait_sec = compute_seconds_until_next_ist_time(23, 55)
            logger.info(f"[MIS Snapshot Scheduler] Next 23:55 IST snapshot scheduled in {wait_sec:.0f}s.")
            await asyncio.sleep(wait_sec)
            now_ist = datetime.now(_IST)
            snap_date = resolve_mis_snapshot_date(now_ist.strftime("%Y-%m-%d"), now_ist=now_ist)
            if last_snap_date == snap_date:
                await asyncio.sleep(65)
                continue
            last_snap_date = snap_date
            flush_gemini_call_tracker(BASE_DIR)
            flush_cdp_source_tracker(BASE_DIR)
            snap = await asyncio.to_thread(
                build_and_save_or_mis_snapshot_live,
                BASE_DIR,
                snap_date,
                1,
                settings.CF_SHEET_ID,
                "OR",
                "midnight_pre_clear",
            )
            logger.info(
                f"✅ [MIS Snapshot Scheduler] Saved {snap_date}: "
                f"fetched={snap['metrics']['fetched']}, processed={snap['metrics']['processed']}, "
                f"published={snap['metrics']['total_published']}, gemini_calls={snap['metrics'].get('gemini_api_calls', 0)}"
            )
        except Exception as e:
            logger.error(f"❌ [MIS Snapshot Scheduler] Error: {e}", exc_info=True)
            await asyncio.sleep(60)


async def _continuous_24x7_loop():
    """24x7 continuous loop: at launch (after 5s) and every 15 minutes, append non-duplicate new domains and run pipeline if idle."""
    await asyncio.sleep(5)
    while True:
        try:
            async with state_lock:
                busy = (
                    state.get("current_task") is not None
                    or state.get("status") in ("running", "stopping")
                )
            if busy:
                logger.info("⏳ [24x7 Loop] Pipeline/fetch already in progress; skipping this 15-min cycle.")
            else:
                logger.info("🔄 [24x7 Loop] Starting incremental non-duplicate domain fetch + pipeline run...")
                await run_clear_and_fetch_task(settings.CF_SHEET_ID, clear_first=False)
        except Exception as e:
            logger.error(f"❌ [24x7 Loop] Error in 15-min cycle: {e}", exc_info=True)
        await asyncio.sleep(900)

@app.on_event("startup")
async def startup_event():
    asyncio.create_task(_process_supervisor_loop())
    asyncio.create_task(_continuous_24x7_loop())
    asyncio.create_task(_ie_clear_time_monitor_loop())
    asyncio.create_task(_tag_removal_daily_loop())
    asyncio.create_task(_mis_snapshot_daily_loop())

    # Check if previous execution died due to desktop shutdown / power cut / reboot
    should_resume, saved_state = EXEC_TRACKER.should_auto_resume()
    if should_resume and saved_state:
        cnt = EXEC_TRACKER.increment_retry_count()
        logger.warning(
            f"🚨 System Startup: Detected external termination (desktop shutdown/infra failure) "
            f"from previous execution (PID {saved_state.get('active_pid')}, started {saved_state.get('start_time_ist')}). "
            f"Autonomous Smart Resume initiating in 10 seconds (attempt {cnt}/{EXEC_TRACKER.MAX_AUTO_RETRIES})..."
        )
        req = RunRequest(
            start_row=3,
            mode=saved_state.get("mode", "full"),
            sheet_id=saved_state.get("sheet_id", settings.CF_SHEET_ID)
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
                    try:
                        os.kill(pid, 0)
                        is_folder_active = True
                    except OSError:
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

        logger.info(f"Starting CF-1 pipeline (always from row {effective_start_row}): {' '.join(cmd)}")

        stdout_path = os.path.join(LOGS_DIR, "stdout.log")
        stderr_path = os.path.join(LOGS_DIR, "stderr.log")
        with open(stdout_path, "a") as out_f, open(stderr_path, "a") as err_f:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=out_f,
                stderr=err_f,
                cwd=BASE_DIR
            )
            state["active_pid"] = process.pid
            logger.info(f"CF-1 pipeline running with PID {process.pid}")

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
            logger.info("CF-1 pipeline stopped gracefully by user")
            EXEC_TRACKER.record_user_stop()
            state["status"] = "stopped"
        elif process.returncode == 0:
            logger.info("CF-1 pipeline completed successfully")
            EXEC_TRACKER.record_completion()
            state["status"] = "succeeded"
        else:
            logger.error(f"CF-1 pipeline exited with code {process.returncode}")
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
    
    raw_tc_tokens = [t.strip() for t in os.getenv("TRACXN_API_TOKENS", "").split(",") if t.strip()]
    if not raw_tc_tokens and getattr(settings, "Tracxn_API_Token", None):
        raw_tc_tokens = [settings.Tracxn_API_Token]
    total_tc_keys = len(raw_tc_tokens) if raw_tc_tokens else 3
    active_tc = prog.get("active_tc_keys", 0)
    if not active_tc and state["status"] in ("running", "stopping"):
        active_tc = total_tc_keys

    all_gemini_keys = list(dict.fromkeys([
        k.strip()
        for env_name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GEMINI_TOKEN")
        for k in os.getenv(env_name, "").split(",")
        if k.strip()
    ]))
    total_gemini_keys = len(all_gemini_keys) or 1
    active_gemini = prog.get("active_gemini_keys", 0)
    if not active_gemini and state["status"] in ("running", "stopping"):
        active_gemini = total_gemini_keys

    all_env_nim = list(dict.fromkeys([
        k.strip()
        for env_name in ("NIM_SD_LD_API_KEYS", "NIM_IF_API_KEYS", "NIM_FEED_API_KEYS", "NIM_API_KEYS")
        for k in os.getenv(env_name, "").split(",")
        if k.strip()
    ] + [os.getenv(f"NVIDIA_KEY_{i}", "").strip() for i in range(1, 31) if os.getenv(f"NVIDIA_KEY_{i}", "").strip()]))
    active_nim = prog.get("active_nim_keys", 0)
    if not active_nim and state["status"] in ("running", "stopping"):
        active_nim = len(all_env_nim) or 20
    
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
        "total_nim_keys": len(all_env_nim) or 20,
        "active_gemini_keys": active_gemini,
        "total_gemini_keys": total_gemini_keys,
        "workers_per_phase": workers_phase,
        "active_workers": active_workers_count,
        "cpu_percent": cpu_pct,
        "memory_percent": mem_pct,
        "device_health": dev_health,
        "workerName": f"{worker_identity}-CF-1-Pipeline",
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
                os.kill(state["active_pid"], signal.SIGKILL)
                logger.info(f"Force killed PID {state['active_pid']}")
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
            os.kill(state["active_pid"], signal.SIGTERM)
            logger.info(f"Sent SIGTERM to PID {state['active_pid']}")
        except Exception: pass

        return {"status": "stopping", "message": "Graceful stop requested."}

    state["status"] = "idle"
    state["is_stopping"] = False
    return {"status": "ok"}

def tail_file(filepath: str, max_lines: int = 200) -> str:
    if not os.path.exists(filepath):
        return ""
    try:
        from collections import deque
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            return "".join(deque(f, maxlen=max_lines))
    except Exception as e:
        return f"[Error reading log: {e}]"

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

for prefix in ["/discovery", "/sheet1"]:
    app.add_api_route(f"{prefix}/health", lambda: {"status": "ok", "service": "CF-1", "timestamp": utc_now()}, methods=["GET"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/status", _get_status_response, methods=["GET"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/logs", _get_logs_response, methods=["GET"], dependencies=[Depends(verify_token)])
    app.add_api_route(f"{prefix}/cancel", _cancel, methods=["POST"], dependencies=[Depends(verify_token)])

from common.mis_snapshot_api import register_mis_snapshot_routes as _register_mis_snapshot_routes
_register_mis_snapshot_routes(
    app=app,
    prefixes=["/discovery", "/sheet1"],
    base_dir=BASE_DIR,
    sheet_num=1,
    sheet_id=settings.CF_SHEET_ID,
    verify_token_dep=verify_token,
    engine_name="OR",
)

@app.post("/discovery/start", dependencies=[Depends(verify_token)])
@app.post("/sheet1/start", dependencies=[Depends(verify_token)])
async def start_pipeline(req: RunRequest, background_tasks: BackgroundTasks):
    if state.get("current_task") == "clear_and_fetch" or state["status"] in ("running", "stopping"):
        return {"status": "error", "message": "Pipeline or domain fetch already running/stopping for this sheet"}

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

async def run_clear_and_fetch_task(sheet_id: str, clear_first: bool = False):
    async with state_lock:
        if state.get("current_task") == "clear_and_fetch":
            logger.info(f"ℹ️ Fetch already in progress for sheet {sheet_id}. Skipping redundant call.")
            return
        state["current_task"] = "clear_and_fetch"

    try:
        if "unittest" not in sys.modules:
            reload_all_common_modules()

        from common.tracxn_domain_ingestor import TracxnDomainIngestor
        ingestor = TracxnDomainIngestor()
        sheet_cfg = {
            "name": f"Sheet-{sheet_id[:8]}",
            "sheet_id": sheet_id
        }
        count = await asyncio.to_thread(ingestor.ingest_domains_for_sheet, sheet_cfg, clear_first=clear_first)
        logger.info(f"✅ Live Ingestion completed for sheet {sheet_id} (clear_first={clear_first}): {count} domains ingested.")

        if (count and count > 0) or (not clear_first):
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
                    "phase": "Starting fresh batch",
                    "stage_details": f"Ingested {count} new unique domains",
                    "pending_tc": 0,
                    "mode": "full"
                }
                try:
                    with open(PROGRESS_FILE, "w") as pf:
                        json.dump(init_prog, pf)
                except Exception:
                    pass
                state["progress"] = init_prog

            logger.info(f"🚀 Auto-starting discovery engine pipeline for sheet {sheet_id} (start_row=3, mode=full)...")
            EXEC_TRACKER.reset_retry_count()
            pipeline_req = RunRequest(start_row=3, mode="full", sheet_id=sheet_id)
            await run_pipeline_task(pipeline_req)
        else:
            logger.warning(f"⚠️ Clear & Fetch returned {count} domains for sheet {sheet_id}. Downstream pipeline auto-start skipped to prevent running on an empty sheet.")
    except Exception as e:
        logger.error(f"❌ Fetch task failed for sheet {sheet_id}: {e}", exc_info=True)
    finally:
        async with state_lock:
            if state.get("current_task") == "clear_and_fetch":
                state["current_task"] = None

@app.post("/discovery/clear-and-fetch", dependencies=[Depends(verify_token)])
@app.post("/sheet1/clear-and-fetch", dependencies=[Depends(verify_token)])
async def clear_and_fetch_domains_route(background_tasks: BackgroundTasks, req: Optional[RunRequest] = None):
    target_sheet_id = (req.sheet_id if req else None) or settings.CF_SHEET_ID
    background_tasks.add_task(run_clear_and_fetch_task, target_sheet_id, True)
    return {
        "status": "accepted",
        "message": "Clear and fetch domains initiated in background",
        "sheet_id": target_sheet_id
    }

@app.post("/discovery/fetch-domains", dependencies=[Depends(verify_token)])
@app.post("/sheet1/fetch-domains", dependencies=[Depends(verify_token)])
async def fetch_domains_route(background_tasks: BackgroundTasks, req: Optional[RunRequest] = None):
    target_sheet_id = (req.sheet_id if req else None) or settings.CF_SHEET_ID
    background_tasks.add_task(run_clear_and_fetch_task, target_sheet_id, False)
    return {
        "status": "accepted",
        "message": "Incremental non-duplicate domain fetch initiated in background",
        "sheet_id": target_sheet_id
    }

@app.post("/discovery/advance-precrawl", dependencies=[Depends(verify_token)])
@app.post("/sheet1/advance-precrawl", dependencies=[Depends(verify_token)])
async def advance_precrawl_route(req: Optional[RunRequest] = None):
    return {
        "status": "disabled",
        "message": "Advance pre-crawl is disabled in 24x7 continuous OR Engine mode.",
    }

@app.post("/discovery/deduplicate", dependencies=[Depends(verify_token)])
@app.post("/sheet1/deduplicate", dependencies=[Depends(verify_token)])
async def deduplicate_fleet_route():
    from common.fleet_deduplicator import clean_and_deduplicate_all_sheets
    report = await asyncio.to_thread(clean_and_deduplicate_all_sheets, dry_run=False)
    return {
        "status": "success",
        "message": "Fleet deduplication completed successfully",
        "report": report
    }

@app.get("/fleet/cache/{domain}", dependencies=[Depends(verify_token)])
async def get_fleet_cache(domain: str):
    clean_d = str(domain).strip().lower()
    if LOCAL_CACHE:
        rec = LOCAL_CACHE.get(clean_d)
        if rec:
            return {"status": "ok", "found": True, "domain": clean_d, "record": rec}
    return {"status": "ok", "found": False, "domain": clean_d, "record": None}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=settings.DISCOVERY_PORT)
