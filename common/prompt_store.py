"""
CSV-backed centralized prompt store with 15-minute live Google Sheet sync.

Reads 'Discovery - Prompts', 'SR - Prompts', and 'Companies Data - Prompts'
from 1gCpcTqwDwSDz7HXBU4u7U5XUhO7LnAJPjKgr4_tZ-_k, persists them to
prompts_cache.csv, and refreshes both in-memory caches and CSV whenever
the sheet changes.
"""

import asyncio
import csv
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("PromptStore")

CONSOLIDATED_PROMPTS_SHEET_ID = os.getenv(
    "CONSOLIDATED_PROMPTS_SHEET_ID",
    "1gCpcTqwDwSDz7HXBU4u7U5XUhO7LnAJPjKgr4_tZ-_k",
)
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
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    tmp = f"{csv_path}.tmp.{os.getpid()}"
    with open(tmp, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in CSV_HEADERS})
    os.replace(tmp, csv_path)


def sync_prompts_from_sheet(
    gc: Any,
    sheet_id: Optional[str] = None,
    csv_path: str = PROMPTS_CSV_PATH,
) -> Tuple[List[Dict[str, str]], bool]:
    """
    Fetches prompts from Google Sheets and updates prompts_cache.csv if changed.
    Returns (rows, changed_bool). Falls back to CSV if sheet fetch fails.
    """
    sid = (sheet_id or CONSOLIDATED_PROMPTS_SHEET_ID).strip()
    if gc is None or not sid:
        return load_prompts_from_csv(csv_path), False

    try:
        sh = gc.open_by_key(sid)
        fetched: List[Dict[str, str]] = []
        for tab_name in ("Discovery - Prompts", "SR - Prompts", "Companies Data - Prompts"):
            try:
                vals = sh.worksheet(tab_name).get_all_values()
            except Exception:
                continue
            for r in vals[1:]:
                if tab_name == "Discovery - Prompts" and len(r) >= 4:
                    fetched.append({
                        "tab": tab_name,
                        "department": r[0].strip(),
                        "process_step": r[1].strip(),
                        "industry": r[2].strip(),
                        "prompt": r[3],
                    })
                elif len(r) >= 3:
                    fetched.append({
                        "tab": tab_name,
                        "department": r[0].strip(),
                        "process_step": r[1].strip(),
                        "industry": "",
                        "prompt": r[2],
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
