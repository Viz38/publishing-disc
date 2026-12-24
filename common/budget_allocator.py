"""
Production Fleet Budget Allocation & Multi-Fleet Partitioning Engine.

Reads master payloads and per-sheet budgets exclusively from the spreadsheet
configured in `.env` (`PAYLOAD_BUDGET_SHEET_ID`, `PAYLOAD_BUDGET_GID`,
`PAYLOAD_BUDGET_TAB_NAME` -> default `FWD`, gid=2007978385).
Supports both the 1-header-row `FWD` layout (Row 1 headers, data Row 2+)
and legacy 2-header-row `Production Budget Allocation` / `Test Fleet` layouts.
"""

import logging
import os
import threading
import time
from typing import Dict, List, Optional, Tuple

from common.sheet_registry import get_main_sheet_ids, get_sheet_id, get_sheet_int, get_sheet_str

logger = logging.getLogger(__name__)

_PAYLOAD_ROWS_LOCK = threading.Lock()
_PAYLOAD_ROWS_CACHE: Dict[Tuple[str, str, int], Tuple[float, List[List[str]], str]] = {}
_PAYLOAD_ROWS_TTL_SEC = 60.0


def get_master_budget_sheet_id() -> str:
    return get_sheet_id("PAYLOAD_BUDGET_SHEET_ID")


def get_master_budget_gid() -> Optional[int]:
    return get_sheet_int("PAYLOAD_BUDGET_GID")


def get_prod_budget_tab_name() -> str:
    return get_sheet_str("PAYLOAD_BUDGET_TAB_NAME")


MASTER_BUDGET_SPREADSHEET_ID = get_master_budget_sheet_id()
PROD_BUDGET_WORKSHEET_NAME = get_prod_budget_tab_name()
TEST_BUDGET_WORKSHEET_NAME = get_sheet_str("TEST_BUDGET_TAB_NAME")
MASTER_BUDGET_WORKSHEET_NAME = PROD_BUDGET_WORKSHEET_NAME


def get_main_fleet_sheet_map() -> Dict[str, int]:
    return {sid: num for num, sid in get_main_sheet_ids().items() if sid}


MAIN_FLEET_SHEET_MAP: Dict[str, int] = get_main_fleet_sheet_map()
TEST_FLEET_SHEET_MAP: Dict[str, int] = {}


def calculate_4way_budget(overall_budget: int) -> Tuple[int, int, int, int]:
    if overall_budget <= 0:
        return (0, 0, 0, 0)
    base = overall_budget // 4
    rem = overall_budget % 4
    return (
        base + (1 if rem >= 1 else 0),
        base + (1 if rem >= 2 else 0),
        base + (1 if rem >= 3 else 0),
        base,
    )


def get_sheet_budget_slice(overall_budget: int, sheet_num: int) -> int:
    if sheet_num not in (1, 2, 3, 4) or overall_budget <= 0:
        return 0
    base = overall_budget // 4
    rem = overall_budget % 4
    return base + (1 if rem >= sheet_num else 0)


def resolve_sheet_number(sheet_id: str, default: Optional[int] = None) -> Optional[int]:
    s_map = get_main_fleet_sheet_map()
    if sheet_id in s_map:
        return s_map[sheet_id]
    if sheet_id in TEST_FLEET_SHEET_MAP:
        return TEST_FLEET_SHEET_MAP[sheet_id]
    return default


def resolve_fleet_and_sheet(
    sheet_id: str,
    sheet_num: Optional[int] = None,
    sheet_name: str = "",
) -> Tuple[str, str, int]:
    s_name_lower = (sheet_name or "").lower()
    if (
        sheet_id in TEST_FLEET_SHEET_MAP
        or sheet_num == 5
        or "nim" in s_name_lower
        or "test" in s_name_lower
    ):
        resolved_num = TEST_FLEET_SHEET_MAP.get(sheet_id)
        if resolved_num is None:
            resolved_num = (sheet_num - 4) if (sheet_num and sheet_num > 4) else (sheet_num or 1)
        return "test", TEST_BUDGET_WORKSHEET_NAME, min(max(resolved_num, 1), 4)

    resolved_num = resolve_sheet_number(sheet_id, default=sheet_num or 1) or 1
    return "main", get_prod_budget_tab_name(), min(max(resolved_num, 1), 4)


def load_payload_rows_for_sheet(
    gc,
    sheet_id: str,
    sheet_name: str = "Production Engine",
    sheet_num: Optional[int] = None,
) -> Tuple[List[List[str]], str]:
    """
    Loads payload rows strictly from the master budget spreadsheet configured in
    `.env` (`PAYLOAD_BUDGET_SHEET_ID` / `PAYLOAD_BUDGET_GID` / `PAYLOAD_BUDGET_TAB_NAME`).
    """
    fleet_cat, target_ws_name, resolved_num = resolve_fleet_and_sheet(sheet_id, sheet_num, sheet_name)
    fleet_label = "Testing / NIM Fleet" if fleet_cat == "test" else "Main Fleet"
    master_sid = get_master_budget_sheet_id()
    master_gid = get_master_budget_gid() if fleet_cat == "main" else None

    if not master_sid:
        logger.error(f"[{sheet_name}] PAYLOAD_BUDGET_SHEET_ID is not configured in .env.")
        return [], "Missing PAYLOAD_BUDGET_SHEET_ID in .env"

    cache_key = (master_sid, target_ws_name, resolved_num)
    now_m = time.monotonic()
    with _PAYLOAD_ROWS_LOCK:
        cached = _PAYLOAD_ROWS_CACHE.get(cache_key)
        if cached is not None and (now_m - cached[0]) < _PAYLOAD_ROWS_TTL_SEC:
            return [list(r) for r in cached[1]], cached[2]

    try:
        logger.info(
            f"[{sheet_name}] Loading {fleet_label} payloads from env PAYLOAD_BUDGET_SHEET_ID "
            f"({master_sid} -> '{target_ws_name}', gid={master_gid}) for Sheet {resolved_num}..."
        )
        master_sh = gc.open_by_key(master_sid)
        master_ws = None
        if master_gid is not None:
            try:
                master_ws = next((w for w in master_sh.worksheets() if getattr(w, "id", None) == master_gid), None)
            except Exception:
                master_ws = None
        if master_ws is None:
            master_ws = master_sh.worksheet(target_ws_name)

        raw_rows = master_ws.get_all_values()
        if len(raw_rows) < 2:
            return [], f"Master sheet '{target_ws_name}' has no payload rows"

        row0_norm = {c.strip().lower() for c in raw_rows[0] if c and c.strip()}
        is_row0_header = ("filter group name" in row0_norm) and (
            "payload" in row0_norm or "overall fleet budget" in row0_norm or "sub filter payload" in row0_norm
        )
        if is_row0_header:
            header_row = raw_rows[0]
            data_start_idx = 1
            transformed_rows = [
                ["MASTER PAYLOADS — " + target_ws_name],
                [
                    "Filter Group Name",
                    "Sub Filter Name",
                    "Filter ID",
                    "Sub Filter Payload",
                    "FunnelGroupID",
                    f"Sheet {resolved_num} Budget",
                    "funnelId",
                    "FilterGroup Wise Funnel Selection >>",
                    "",
                    "",
                    "Payload",
                    "Platform Payload",
                    "Platform Link",
                ],
            ]
        else:
            if len(raw_rows) < 3:
                return [], f"Master sheet '{target_ws_name}' has no payload rows"
            header_row = raw_rows[1]
            data_start_idx = 2
            transformed_rows = [raw_rows[0], raw_rows[1]]

        hdr_map: Dict[str, int] = {
            c.strip().lower(): i for i, c in enumerate(header_row) if c and str(c).strip()
        }
        has_named_headers = "filter group name" in hdr_map

        def _col(name: str, default_idx: Optional[int] = None) -> Optional[int]:
            return hdr_map.get(name.strip().lower(), default_idx)

        def _get(r_vals: List[str], col_idx: Optional[int], default: str = "") -> str:
            if col_idx is None or col_idx < 0 or col_idx >= len(r_vals):
                return default
            return str(r_vals[col_idx] or "")

        header_col_count = len(header_row)
        is_single_sheet_schema = (target_ws_name == TEST_BUDGET_WORKSHEET_NAME) or (
            not has_named_headers and header_col_count <= 12
        )

        if has_named_headers:
            fg_name_idx = _col("filter group name", 0)
            sf_name_idx = _col("sub filter name")
            fid_idx = _col("filter id")
            fgid_idx = _col("funnelgroupid")
            overall_idx = _col("overall fleet budget")
            fnid_idx = _col("funnelid")
            sel_idx = next((i for k, i in hdr_map.items() if "funnel selection" in k), None)
            sheet_col_idx = _col(f"sheet {resolved_num} budget")
            payload_col_idx = _col("new updated payload")
            sub_payload_idx = _col("payload", _col("sub filter payload"))
            platform_payload_col_idx = _col("platform payload")
            platform_link_col_idx = _col("platform link")
        else:
            fg_name_idx = 0
            sf_name_idx = 1
            fid_idx = 2
            sub_payload_idx = 3
            fgid_idx = 4
            overall_idx = 5
            fnid_idx = 6
            sel_idx = 7
            sheet_col_idx = 8 if is_single_sheet_schema else (7 + resolved_num)
            payload_col_idx = 9 if is_single_sheet_schema else 12
            platform_payload_col_idx = 10 if is_single_sheet_schema else 13
            platform_link_col_idx = 11 if is_single_sheet_schema else 14

        for idx in range(data_start_idx, len(raw_rows)):
            r = raw_rows[idx]
            if not r or not any(c.strip() for c in r[:4]):
                continue
            raw_overall_str = _get(r, overall_idx, "").replace(",", "").strip()
            raw_sheet_str = _get(r, sheet_col_idx, "").replace(",", "").strip() if sheet_col_idx is not None else ""

            # Preserve blank P0 "Clear-All" budgets as "" instead of turning them into "0"
            if raw_overall_str == "" and raw_sheet_str == "":
                sheet_b_str = ""
            else:
                try:
                    overall_b = int(raw_overall_str) if raw_overall_str else 0
                except ValueError:
                    overall_b = 0

                sheet_b_val = None
                if raw_sheet_str.isdigit():
                    sheet_b_val = int(raw_sheet_str)
                if sheet_b_val is None:
                    sheet_b_val = overall_b if is_single_sheet_schema else get_sheet_budget_slice(overall_b, resolved_num)
                sheet_b_str = str(sheet_b_val)

            primary_payload = _get(r, payload_col_idx).strip() or _get(r, sub_payload_idx).strip()
            platform_link = _get(r, platform_link_col_idx).strip()
            filter_id_val = _get(r, fid_idx).strip()
            if not filter_id_val and platform_link:
                filter_id_val = platform_link.rstrip("/").split("/")[-1]
            funnel_id_val = _get(r, fnid_idx).strip() or "5dc559138787070a80be21ba"

            transformed_rows.append([
                _get(r, fg_name_idx).strip(),
                _get(r, sf_name_idx).strip(),
                filter_id_val,
                primary_payload,
                _get(r, fgid_idx).strip(),
                sheet_b_str,
                funnel_id_val,
                _get(r, sel_idx, "All").strip() or "All",
                "",
                "",
                primary_payload,
                _get(r, platform_payload_col_idx).strip() or primary_payload,
                platform_link,
            ])

        source_label = f"Env Master ({master_sid}) -> '{target_ws_name}' (Sheet {resolved_num})"
        with _PAYLOAD_ROWS_LOCK:
            _PAYLOAD_ROWS_CACHE[cache_key] = (time.monotonic(), [list(r) for r in transformed_rows], source_label)
        logger.info(
            f"[{sheet_name}] Loaded {len(transformed_rows) - 2} master payloads for {fleet_label} Sheet {resolved_num}."
        )
        return transformed_rows, source_label
    except Exception as e:
        logger.error(f"[{sheet_name}] Failed loading master payloads from {master_sid}: {e}")
        return [], f"Failed to load master payloads ({e})"


def clear_payload_rows_cache() -> None:
    """Clears the in-memory payload rows TTL cache (useful in tests and rollover reloads)."""
    with _PAYLOAD_ROWS_LOCK:
        _PAYLOAD_ROWS_CACHE.clear()
