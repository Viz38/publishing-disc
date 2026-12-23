"""
CSV-backed centralized prompt store with 15-minute live Google Sheet sync.

Reads 'Discovery - Prompts', 'SR - Prompts', and 'Companies Data - Prompts'
from `CONFIG_SHEET_ID`, persists them to prompts_cache.csv, and refreshes
both in-memory caches and CSV whenever the sheet changes.
"""

import asyncio
import csv
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("PromptStore")
_PROMPT_CSV_LOCK = threading.Lock()

from common.sheet_registry import get_sheet_id

CONFIG_SHEET_ID = get_sheet_id("CONFIG_SHEET_ID")
PROMPTS_CSV_PATH = os.getenv(
    "PROMPTS_CACHE_CSV",
    str(Path(__file__).resolve().parent / "prompts_cache.csv"),
)
CSV_HEADERS = ["tab", "department", "process_step", "industry", "prompt"]


def load_prompts_from_csv(csv_path: str = PROMPTS_CSV_PATH) -> List[Dict[str, str]]:
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        return []
    try:
        with open(csv_path, mode="r", encoding="utf-8", newline="") as f:
            return [dict(r) for r in csv.DictReader(f)]
    except Exception as e:
        logger.warning(f"Failed to read prompts CSV {csv_path}: {e}")
        return []


def save_prompts_to_csv(rows: List[Dict[str, str]], csv_path: str = PROMPTS_CSV_PATH) -> None:
    parent = os.path.dirname(os.path.abspath(csv_path))
    os.makedirs(parent, exist_ok=True)
    with _PROMPT_CSV_LOCK:
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".prompts_cache.", suffix=".tmp")
        try:
            with os.fdopen(fd, mode="w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
                writer.writeheader()
                for r in rows:
                    writer.writerow({k: r.get(k, "") for k in CSV_HEADERS})
            os.replace(tmp, csv_path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def sync_prompts_from_sheet(
    gc: Any,
    sheet_id: Optional[str] = None,
    csv_path: str = PROMPTS_CSV_PATH,
) -> Tuple[List[Dict[str, str]], bool]:
    """
    Fetches prompts from Google Sheets (in a single batched values_batch_get call when available)
    and updates prompts_cache.csv if changed.
    Returns (rows, changed_bool). Falls back to CSV if sheet fetch fails.
    """
    sid = (sheet_id or get_sheet_id("CONFIG_SHEET_ID") or CONFIG_SHEET_ID).strip()
    if gc is None or not sid:
        return load_prompts_from_csv(csv_path), False

    tab_specs = (
        ("Discovery - Prompts", "'Discovery - Prompts'!A:D"),
        ("SR - Prompts", "'SR - Prompts'!A:C"),
        ("Companies Data - Prompts", "'Companies Data - Prompts'!A:C"),
    )

    try:
        sh = gc.open_by_key(sid)
        tab_values: Dict[str, List[List[str]]] = {}
        batched_ok = False
        if hasattr(sh, "values_batch_get"):
            try:
                resp = sh.values_batch_get([rng for _, rng in tab_specs])
                vranges = (resp or {}).get("valueRanges") if isinstance(resp, dict) else None
                if isinstance(vranges, list) and len(vranges) == len(tab_specs):
                    for (tab_name, _), vr in zip(tab_specs, vranges):
                        tab_values[tab_name] = (vr or {}).get("values") or []
                    batched_ok = True
            except Exception:
                batched_ok = False

        if not batched_ok:
            for tab_name, _ in tab_specs:
                try:
                    tab_values[tab_name] = sh.worksheet(tab_name).get_all_values()
                except Exception:
                    continue

        fetched: List[Dict[str, str]] = []
        for tab_name, _ in tab_specs:
            vals = tab_values.get(tab_name) or []
            for r in vals[1:]:
                if tab_name == "Discovery - Prompts" and len(r) >= 4:
                    fetched.append({
                        "tab": tab_name,
                        "department": str(r[0]).strip(),
                        "process_step": str(r[1]).strip(),
                        "industry": str(r[2]).strip(),
                        "prompt": str(r[3]),
                    })
                elif len(r) >= 3:
                    fetched.append({
                        "tab": tab_name,
                        "department": str(r[0]).strip(),
                        "process_step": str(r[1]).strip(),
                        "industry": "",
                        "prompt": str(r[2]),
                    })

        existing = load_prompts_from_csv(csv_path)
        if fetched and fetched != existing:
            save_prompts_to_csv(fetched, csv_path)
            logger.info(f"Updated {csv_path} with {len(fetched)} prompts from sheet.")
            return fetched, True
        return fetched or existing, False
    except Exception as e:
        logger.warning(f"Sheet prompt sync failed ({e}); using CSV fallback {csv_path}.")
        return load_prompts_from_csv(csv_path), False


async def start_prompt_sync_watcher(
    gc: Any,
    interval_sec: float = 900.0,
    on_update: Optional[Any] = None,
) -> None:
    """Background 15-minute watcher that syncs prompts from Google Sheets to CSV."""
    while True:
        await asyncio.sleep(interval_sec)
        try:
            rows, changed = await asyncio.to_thread(sync_prompts_from_sheet, gc)
            if changed and on_update is not None:
                on_update(rows)
        except Exception as e:
            logger.debug(f"Prompt sync watcher error: {e}")
