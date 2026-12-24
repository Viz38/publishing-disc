#!/usr/bin/env python3
"""
Discovery Engine - Fleet Pre-Crawl Orchestrator & Peer Coordinator
Coordinates cross-sheet domain fetching in a rapid sequential relay (Sheets 1 -> 2 -> 3 -> 4),
decoupling fast domain reservation (~2 mins total) from parallel background Tech Crawler Job ID generation.
"""

import os
import sys
import json
import time
import socket
import logging
import asyncio
from typing import Dict, List, Set, Optional, Any
import httpx
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

load_dotenv(os.path.join(BASE_DIR, ".env"))

from common.advance_precrawl import (
    TARGET_SHEETS,
    initialize_fleet_exclusion_pool,
    fetch_domains_for_sheet,
    generate_job_ids_for_rows,
    save_precrawl_to_csv
)

logger = logging.getLogger("FleetOrchestrator")
_BG_TC_TASKS: Set[asyncio.Task] = set()
_SHEET_JOB_LOCKS: Dict[int, asyncio.Lock] = {}


def _get_sheet_job_lock(sheet_num: int) -> asyncio.Lock:
    lock = _SHEET_JOB_LOCKS.get(sheet_num)
    if lock is None:
        lock = asyncio.Lock()
        _SHEET_JOB_LOCKS[sheet_num] = lock
    return lock

def build_fleet_nodes() -> Dict[int, Dict[str, Any]]:
    from common.key_manager import get_fleet_sheet_count
    from common.sheet_registry import get_main_sheet_id, get_sheet_id
    fleet_count = get_fleet_sheet_count()
    fleet_domain = os.getenv("FLEET_DOMAIN", "rajath.world").strip() or "rajath.world"
    defaults = {
        1: {"name": "Sheet 1 (FWD Engine 1)", "port": 8769, "host": f"5080-sheet1.{fleet_domain}", "folder": "Sheet1", "id": get_main_sheet_id(1)},
        2: {"name": "Sheet 2 (FWD Engine 2)", "port": 8770, "host": f"5080-sheet2.{fleet_domain}", "folder": "Sheet2", "id": get_main_sheet_id(2)},
        3: {"name": "Sheet 3 (FWD Engine 3)", "port": 8771, "host": f"5321-sheet3.{fleet_domain}", "folder": "Sheet3", "id": get_main_sheet_id(3)},
        4: {"name": "Sheet 4 (FWD Engine 4)", "port": 8772, "host": f"5321-sheet4.{fleet_domain}", "folder": "Sheet4", "id": get_main_sheet_id(4)},
        5: {"name": "Testing Fleet Sheet 1", "port": 8769, "host": f"vishnu-sheet1.{fleet_domain}", "folder": "Sheet1", "id": ""},
    }
    nodes: Dict[int, Dict[str, Any]] = {}
    for num in range(1, max(fleet_count, 4) + 1):
        if num in defaults:
            d = defaults[num]
            env_port = os.getenv(f"SHEET{num}_PORT", "").strip()
            env_host = os.getenv(f"SHEET{num}_HOST", "").strip()
            nodes[num] = {
                "name": d["name"],
                "port": int(env_port) if env_port.isdigit() else d["port"],
                "host": env_host or d["host"],
                "folder": d["folder"],
                "id": d["id"],
            }
    # Include Node 5 (Testing Fleet) in directory for relay signaling and peer lookup
    d5 = defaults[5]
    env_port5 = os.getenv("SHEET5_PORT", "").strip()
    env_host5 = os.getenv("SHEET5_HOST", "").strip()
    nodes[5] = {
        "name": d5["name"],
        "port": int(env_port5) if env_port5.isdigit() else d5["port"],
        "host": env_host5 or d5["host"],
        "folder": d5["folder"],
        "id": d5["id"],
    }
    return nodes


FLEET_NODES = build_fleet_nodes()

def get_auth_headers() -> Dict[str, str]:
    token = os.getenv("SERVICE_AUTH_TOKEN", "")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    cf_id = os.getenv("CF_ACCESS_CLIENT_ID", "").strip()
    cf_secret = os.getenv("CF_ACCESS_CLIENT_SECRET", "").strip()
    if cf_id and cf_secret:
        headers["CF-Access-Client-Id"] = cf_id
        headers["CF-Access-Client-Secret"] = cf_secret
    return headers

def is_node_local(sheet_num: int) -> bool:
    from common.key_manager import get_local_fleet_sheets, resolve_host_identity
    hostname = socket.gethostname().lower()
    fleet_host_id = os.getenv("FLEET_HOST_ID", "").strip().lower()
    fleet_role = os.getenv("FLEET_ROLE", "").strip().lower()
    if sheet_num == 5:
        return fleet_role == "nim" or "9048" in hostname or "048" in hostname
    if len(FLEET_NODES) == 1 and sheet_num in FLEET_NODES:
        if fleet_host_id and (fleet_host_id in hostname or fleet_host_id.lstrip("9") in hostname):
            return True
        if "048" in hostname or "9048" in hostname:
            return True
    ident = resolve_host_identity()
    if ident in ("Desktop-5080", "Desktop-5321"):
        return sheet_num in get_local_fleet_sheets()
    return ("508" in hostname and sheet_num in (1, 2)) or ("532" in hostname and sheet_num in (3, 4))

def get_node_url(sheet_num: int) -> str:
    node = FLEET_NODES.get(sheet_num)
    if not node:
        raise ValueError(f"Unknown sheet num: {sheet_num}")
    if is_node_local(sheet_num):
        return f"http://127.0.0.1:{node['port']}"
    return f"https://{node['host']}"

async def get_peer_staged_domains(peer_sheet_nums: Optional[List[int]] = None, check_local_disk: bool = True) -> Set[str]:
    """
    Queries peer sheet supervisor endpoints to get all domains currently claimed or staged.
    Also checks local filesystem files if check_local_disk is True.
    """
    targets = peer_sheet_nums or [1, 2, 3, 4]
    combined_domains = set()

    # 1. Local filesystem check (only for sheets local to this machine, offloaded to thread)
    def _read_local_disk_domains() -> Set[str]:
        found: Set[str] = set()
        for num in targets:
            if is_node_local(num):
                folder = FLEET_NODES.get(num, {}).get("folder")
                if folder:
                    staged_json = os.path.join(BASE_DIR, folder, "staged_domains.json")
                    if os.path.exists(staged_json):
                        try:
                            with open(staged_json, "r", encoding="utf-8") as f:
                                data = json.load(f)
                                if isinstance(data, list):
                                    for d in data:
                                        if d and isinstance(d, str):
                                            found.add(d.strip().lower())
                        except Exception as e:
                            logger.debug(f"Could not read local {staged_json}: {e}")

                    precrawl_csv = os.path.join(BASE_DIR, folder, "next_day_pre_crawl.csv")
                    if os.path.exists(precrawl_csv):
                        try:
                            import csv
                            with open(precrawl_csv, "r", encoding="utf-8") as cf:
                                for row in csv.reader(cf):
                                    if row and row[0].strip():
                                        found.add(row[0].strip().lower())
                        except Exception as e:
                            logger.debug(f"Could not read local {precrawl_csv}: {e}")
        return found

    if check_local_disk:
        combined_domains.update(await asyncio.to_thread(_read_local_disk_domains))

    # 2. REST API queries
    async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
        for num in targets:
            url = f"{get_node_url(num)}/fleet/staged-domains"
            try:
                resp = await client.get(url, headers=get_auth_headers())
                if resp.status_code == 200:
                    payload = resp.json()
                    doms = payload.get("domains", [])
                    for d in doms:
                        if d and isinstance(d, str):
                            combined_domains.add(d.strip().lower())
                    logger.info(f"Loaded {len(doms)} staged domains from peer Sheet {num} ({url})")
            except Exception as e:
                logger.debug(f"Peer Sheet {num} staged-domains query returned: {e}")

    return combined_domains

def save_staged_domains_json(folder: str, domains: List[str]):
    folder_path = os.path.join(BASE_DIR, folder)
    os.makedirs(folder_path, exist_ok=True)
    out_path = os.path.join(folder_path, "staged_domains.json")
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(domains, f, indent=2)
    except Exception as e:
        logger.warning(f"Could not save {out_path}: {e}")

_STAGE_JOBS: Dict[int, Dict[str, Any]] = {}
_BG_STAGE_TASKS: Set[asyncio.Task] = set()


def get_stage_job_status(sheet_num: int) -> Dict[str, Any]:
    """Returns live status of the async fetch-and-stage background task for `sheet_num`."""
    return dict(_STAGE_JOBS.get(int(sheet_num), {"sheet_num": int(sheet_num), "status": "idle", "domains_staged": 0}))


async def start_async_fetch_and_stage(sheet_num: int, exclusions: Set[str]) -> Dict[str, Any]:
    """
    Starts `fetch_and_stage_sheet` in a tracked background task so cross-desktop HTTP POST
    returns immediately (`status: running`) and avoids Cloudflare's 100-second HTTP 524 timeout.
    Callers poll `GET /fleet/stage-status` until `status in ('done', 'failed')`.
    """
    s_num = int(sheet_num)
    cur = _STAGE_JOBS.get(s_num)
    if cur and cur.get("status") == "running":
        return dict(cur)

    state = {
        "sheet_num": s_num,
        "status": "running",
        "domains_staged": 0,
        "started_at": time.time(),
        "error": "",
    }
    _STAGE_JOBS[s_num] = state
    excl_copy = set(exclusions or set())

    async def _runner():
        try:
            rows = await fetch_and_stage_sheet(s_num, excl_copy)
            state["domains_staged"] = len(rows)
            state["status"] = "done"
            state["finished_at"] = time.time()
        except Exception as exc:
            state["status"] = "failed"
            state["error"] = str(exc)
            state["finished_at"] = time.time()
            logger.error(f"❌ Async fetch-and-stage failed for Sheet {s_num}: {exc}")

    task = asyncio.create_task(_runner())
    _BG_STAGE_TASKS.add(task)
    task.add_done_callback(_BG_STAGE_TASKS.discard)
    return dict(state)


async def fetch_and_stage_sheet(sheet_num: int, exclusions: Set[str]) -> List[List[str]]:
    """
    Fetches domains from Tracxn API for sheet_num, respecting exclusions.
    Saves domains locally and returns the raw 57-col rows.
    """
    node = FLEET_NODES[sheet_num]
    folder = node["folder"]
    sheet_id = node["id"]
    name = node["name"]

    logger.info(f"▶ [Fetch Relay] Starting domain fetch for {name} (Exclusions: {len(exclusions)})...")
    t0 = time.time()
    rows = await asyncio.to_thread(fetch_domains_for_sheet, sheet_id, None, None, exclusions)
    elapsed = time.time() - t0

    domains = [r[0].strip().lower() for r in rows if r and r[0]]
    await asyncio.to_thread(save_staged_domains_json, folder, domains)
    # Also save raw pre-crawl CSV so domains are immediately persistent on disk
    await asyncio.to_thread(save_precrawl_to_csv, folder, rows)

    logger.info(f"✅ [Fetch Relay] {name} claimed {len(rows)} domains in {elapsed:.1f}s.")
    return rows

async def dispatch_job_generation_task(sheet_num: int, rows: Optional[List[List[str]]] = None) -> bool:
    """
    Dispatches background Tech Crawler Job ID generation for the given sheet.
    Guarded by a per-sheet lock and tracked in a strong-ref set so tasks cannot be GC'd or duplicated.
    """
    node = FLEET_NODES[sheet_num]
    folder = node["folder"]
    name = node["name"]
    lock = _get_sheet_job_lock(sheet_num)
    if lock.locked():
        logger.info(f"ℹ️ [Job ID Generation] Already running for {name}; skipping duplicate dispatch.")
        return False

    logger.info(f"🚀 [Job ID Generation] Launching background Tech Crawler Job generation for {name}...")

    async def _run_tc_job():
        async with lock:
            try:
                target_rows = rows
                if not target_rows:
                    def _load_rows_sync() -> Optional[List[List[str]]]:
                        import csv
                        csv_path = os.path.join(BASE_DIR, folder, "next_day_pre_crawl.csv")
                        if os.path.exists(csv_path):
                            with open(csv_path, "r", encoding="utf-8") as cf:
                                return list(csv.reader(cf))
                        return None
                    target_rows = await asyncio.to_thread(_load_rows_sync)
                if not target_rows:
                    logger.warning(f"No rows found to generate Job IDs for {name}!")
                    return

                logger.info(f"Starting Tech Crawler Job ID generation for {len(target_rows)} rows on {name}...")
                rows_with_jobs = await generate_job_ids_for_rows(target_rows, concurrency=25, save_folder=folder)
                await asyncio.to_thread(save_precrawl_to_csv, folder, rows_with_jobs)
                logger.info(f"🏆 [Job ID Generation] Complete for {name}: {len(rows_with_jobs)} domains saved with Job IDs.")
            except Exception as e:
                logger.error(f"Error in background TC job generation for {name}: {e}")

    # Track strong reference so GC cannot silently cancel mid-flight background job
    task = asyncio.create_task(_run_tc_job())
    _BG_TC_TASKS.add(task)
    task.add_done_callback(_BG_TC_TASKS.discard)
    return True

async def orchestrate_fleet_precrawl_relay() -> Dict[str, Any]:
    """
    Master fleet orchestrator:
    1. Initializes fleet exclusion pool (daily processed registry + live Google Sheets).
    2. Sequentially executes domain fetch relay (Sheet 1 -> 2 -> 3 -> 4) across nodes via REST API,
       immediately passing claimed domains to subsequent sheets.
    3. As soon as any sheet completes domain fetch, immediately dispatches its TC Job ID generation
       in the background on that specific host without blocking the relay!
    4. Audits zero cross-sheet duplicate overlap across all 4 production sheets.
    """
    logger.info("==================================================================")
    logger.info("🌟 Starting Pipelined Fleet Advance Pre-Crawl Relay")
    logger.info("==================================================================")
    t_start = time.time()

    exclusions = await asyncio.to_thread(initialize_fleet_exclusion_pool)
    initial_exclusions_count = len(exclusions)

    sheet_domains: Dict[int, List[str]] = {}
    report = {
        "status": "success",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "initial_exclusions": initial_exclusions_count,
        "sheets": {},
        "duplicates_across_sheets": 0
    }

    async with httpx.AsyncClient(timeout=60.0, verify=False) as client:
        for sheet_num in [1, 2, 3, 4]:
            node = FLEET_NODES[sheet_num]
            s_name = node["name"]
            node_url = get_node_url(sheet_num)

            # 1. Trigger domain fetch on that node using async non-blocking mode (avoids Cloudflare 100s HTTP 524!)
            logger.info(f"▶ [Relay Step] Triggering domain fetch on {s_name} ({node_url})...")
            fetch_url = f"{node_url}/fleet/fetch-and-stage"
            status_url = f"{node_url}/fleet/stage-status"
            t0 = time.time()
            staged_count = 0
            api_success = False
            payload = {"exclusions": list(exclusions), "async_mode": True}
            try:
                fetch_resp = await client.post(fetch_url, json=payload, headers=get_auth_headers())
                if fetch_resp.status_code in (200, 202):
                    fetch_data = fetch_resp.json()
                    if fetch_data.get("status") == "running":
                        # Poll GET /fleet/stage-status every 15s (max 30 min) until done
                        poll_deadline = time.time() + 1800.0
                        while time.time() < poll_deadline:
                            await asyncio.sleep(15.0)
                            st_resp = await client.get(status_url, headers=get_auth_headers())
                            if st_resp.status_code == 200:
                                st_data = st_resp.json()
                                if st_data.get("status") == "done":
                                    staged_count = int(st_data.get("domains_staged", 0))
                                    api_success = True
                                    logger.info(f"✅ {s_name} finished async staging {staged_count} domains in {time.time() - t0:.1f}s.")
                                    break
                                if st_data.get("status") == "failed":
                                    logger.error(f"❌ {s_name} async staging failed: {st_data.get('error')}")
                                    break
                    else:
                        staged_count = fetch_data.get("domains_staged", 0)
                        api_success = True
                        logger.info(f"✅ {s_name} successfully staged {staged_count} domains via API in {time.time() - t0:.1f}s.")
                else:
                    logger.warning(f"⚠️ {s_name} API returned status {fetch_resp.status_code}.")
            except Exception as e:
                logger.warning(f"⚠️ Could not reach {s_name} via {fetch_url} ({e}).")

            rows = []
            # Only fall back to local in-process fetch when targeting a sheet hosted on THIS machine!
            cur_host = os.getenv("FLEET_HOST_ID", "").strip()
            is_local_node = (not cur_host) or (node.get("host") == cur_host)
            if not api_success and is_local_node:
                rows = await fetch_and_stage_sheet(sheet_num, exclusions)
                staged_count = len(rows)
            elif not api_success:
                logger.error(f"🚨 Skipping local fallback for remote {s_name} (host={node.get('host')} != {cur_host}) so staged CSV is not stranded on wrong desktop.")

            # 2. Immediately dispatch background TC job generation on that node
            gen_url = f"{node_url}/fleet/generate-job-ids"
            gen_dispatched = False
            try:
                gen_resp = await client.post(gen_url, headers=get_auth_headers())
                if gen_resp.status_code == 200:
                    gen_dispatched = True
                    logger.info(f"🚀 Dispatched background TC Job ID generation via API on {s_name}.")
            except Exception as e:
                logger.warning(f"Could not dispatch Job ID generation via API on {s_name} ({e})")

            if not gen_dispatched:
                await dispatch_job_generation_task(sheet_num, rows if not api_success else None)

            # 3. Retrieve staged domains to update cumulative exclusions and audit deduplication
            domains_url = f"{node_url}/fleet/staged-domains"
            doms = []
            if api_success:
                try:
                    dom_resp = await client.get(domains_url, headers=get_auth_headers())
                    if dom_resp.status_code == 200:
                        doms = dom_resp.json().get("domains", [])
                except Exception as e:
                    logger.debug(f"Could not get staged domains from {s_name} via API: {e}")

            if not doms and not api_success and rows:
                doms = [r[0].strip().lower() for r in rows if r and r[0]]
            elif not doms:
                # Fallback to local disk check
                doms_set = await get_peer_staged_domains([sheet_num], check_local_disk=True)
                doms = list(doms_set)

            clean_doms = [d.strip().lower() for d in doms if d]
            sheet_domains[sheet_num] = clean_doms
            exclusions.update(clean_doms)

            report["sheets"][sheet_num] = {
                "name": s_name,
                "domains_claimed": len(clean_doms),
                "unique_domains": len(set(clean_doms))
            }

    # Verify cross-sheet duplicates
    total_dups = 0
    sheet_nums = list(sheet_domains.keys())
    for i in range(len(sheet_nums)):
        for j in range(i + 1, len(sheet_nums)):
            s1 = sheet_nums[i]
            s2 = sheet_nums[j]
            overlap = set(sheet_domains[s1]).intersection(set(sheet_domains[s2]))
            if overlap:
                logger.error(f"❌ Overlap between Sheet {s1} and Sheet {s2}: {len(overlap)} duplicate domains!")
                total_dups += len(overlap)

    report["duplicates_across_sheets"] = total_dups
    report["total_time_seconds"] = round(time.time() - t_start, 2)
    logger.info(f"🏆 Pipelined Domain Fetch Relay Finished in {report['total_time_seconds']}s. Duplicate Overlap: {total_dups}.")

    return report

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    asyncio.run(orchestrate_fleet_precrawl_relay())
