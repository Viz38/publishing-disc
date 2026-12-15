"""
Production Fleet Budget Allocation & Multi-Fleet Partitioning Engine.

Reads master payloads and per-sheet budgets exclusively from the spreadsheet
configured in `.env` (`PAYLOAD_BUDGET_SHEET_ID`, `PAYLOAD_BUDGET_GID`,
`PAYLOAD_BUDGET_TAB_NAME` -> default `Production Budget Allocation`, gid=141654944).
"""

import logging
import os
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def get_master_budget_sheet_id() -> str:
    return os.getenv(
        "PAYLOAD_BUDGET_SHEET_ID", "1eVKXWnGNsHp8WmoqXo8Pz-mB6f7V7xGleMfd7CcahSA"
    ).strip()


def get_master_budget_gid() -> Optional[int]:
    raw = os.getenv("PAYLOAD_BUDGET_GID", "141654944").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def get_prod_budget_tab_name() -> str:
    return os.getenv("PAYLOAD_BUDGET_TAB_NAME", "Production Budget Allocation").strip() or "Production Budget Allocation"


MASTER_BUDGET_SPREADSHEET_ID = get_master_budget_sheet_id()
PROD_BUDGET_WORKSHEET_NAME = get_prod_budget_tab_name()
TEST_BUDGET_WORKSHEET_NAME = "Test Fleet Budget Allocation"
MASTER_BUDGET_WORKSHEET_NAME = PROD_BUDGET_WORKSHEET_NAME

# Default canonical FWD Engine 1..4 sheet IDs (overridden dynamically by SHEET1_ID..SHEET4_ID in .env)
DEFAULT_MAIN_FLEET_SHEETS: Dict[int, str] = {
    1: "1rAOTaMFwXEYFdJHK5bfmA6qAqihCMESJ0vPVxz-C2gg",
    2: "1PxCnjnDPBhgwSz53hs3mXMXdSkHB3LqDM_oZe00Cy00",
    3: "1rjLjNxnwwAkU5u2pH42bCOXRN-aSoIpac7c-Ffdd2dg",
    4: "1rAtY-yHOv2by40hHlqybf3RiMOxuizukoIpAeXyYsls",
}


def get_main_fleet_sheet_map() -> Dict[str, int]:
    sheet_map: Dict[str, int] = {}
    for num, default_id in DEFAULT_MAIN_FLEET_SHEETS.items():
        env_id = os.getenv(f"SHEET{num}_ID", "").strip()
        if env_id:
            sheet_map[env_id] = num
        sheet_map.setdefault(default_id, num)
    return sheet_map


MAIN_FLEET_SHEET_MAP: Dict[str, int] = get_main_fleet_sheet_map()
TEST_FLEET_SHEET_MAP: Dict[str, int] = {
    "1XT_GlvBf2BGO4cEiskpUsK2Fzc5PzB-tcRHFMubDXbk": 1,
}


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
        if len(raw_rows) < 3:
            return [], f"Master sheet '{target_ws_name}' has no payload rows"

        transformed_rows = [raw_rows[0], raw_rows[1]]
        header_col_count = len(raw_rows[1])
        is_single_sheet_schema = (target_ws_name == TEST_BUDGET_WORKSHEET_NAME) or (header_col_count <= 12)

        if is_single_sheet_schema:
            sheet_col_idx = 8
            payload_col_idx = 9
            platform_payload_col_idx = 10
            platform_link_col_idx = 11
        else:
            sheet_col_idx = 7 + resolved_num
            payload_col_idx = 12
            platform_payload_col_idx = 13
            platform_link_col_idx = 14

        for idx in range(2, len(raw_rows)):
            r = raw_rows[idx]
            if not r or not any(c.strip() for c in r[:4]):
                continue
            b_str = r[5].replace(",", "").strip() if len(r) > 5 else "0"
            try:
                overall_b = int(b_str)
            except ValueError:
                overall_b = 0

            sheet_b_val = None
            if len(r) > sheet_col_idx:
                s_str = r[sheet_col_idx].replace(",", "").strip()
                if s_str.isdigit():
                    sheet_b_val = int(s_str)
            if sheet_b_val is None:
                sheet_b_val = overall_b if is_single_sheet_schema else get_sheet_budget_slice(overall_b, resolved_num)

            transformed_rows.append([
                r[0] if len(r) > 0 else "",
                r[1] if len(r) > 1 else "",
                r[2] if len(r) > 2 else "",
                r[3] if len(r) > 3 else "",
                r[4] if len(r) > 4 else "",
                str(sheet_b_val),
                r[6] if len(r) > 6 else "",
                r[7] if len(r) > 7 else "All",
                "",
                "",
                r[payload_col_idx] if len(r) > payload_col_idx else "",
                r[platform_payload_col_idx] if len(r) > platform_payload_col_idx else "",
                r[platform_link_col_idx] if len(r) > platform_link_col_idx else "",
            ])

        logger.info(
            f"[{sheet_name}] Loaded {len(transformed_rows) - 2} master payloads for {fleet_label} Sheet {resolved_num}."
        )
        return transformed_rows, f"Env Master ({master_sid}) -> '{target_ws_name}' (Sheet {resolved_num})"
    except Exception as e:
        logger.error(f"[{sheet_name}] Failed loading master payloads from {master_sid}: {e}")
        return [], f"Failed to load master payloads ({e})"
