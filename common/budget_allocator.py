"""
Production & Test Fleet Budget Allocation & Multi-Fleet Partitioning Engine
==========================================================================
Manages central fleet budget allocation for Discovery Engine Sheets:
  - Main Fleet (Sheets 1-4): reads from 'Production Budget Allocation' tab.
  - Testing / NIM Fleet (Sheet 1): reads from 'Test Fleet Budget Allocation' tab.
Both live in the Operations Dashboard ('1eVKXWnGNsHp8WmoqXo8Pz-mB6f7V7xGleMfd7CcahSA').
Provides mathematical 4-way budget splitting, payload transformations, and resilient fallbacks.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MASTER_BUDGET_SPREADSHEET_ID = "1eVKXWnGNsHp8WmoqXo8Pz-mB6f7V7xGleMfd7CcahSA"
PROD_BUDGET_WORKSHEET_NAME = "Production Budget Allocation"
TEST_BUDGET_WORKSHEET_NAME = "Test Fleet Budget Allocation"
DEFAULT_OR_PAYLOAD_SHEET_ID = "1lbxBXDeqhMzJDmJ7sDFDdKKiEz5YnH_22t21Seu3xhE"
DEFAULT_OR_PAYLOAD_GID = 322599307
DEFAULT_OR_PAYLOAD_TAB = "OR"
OR_CONSOLE_SHEET_ID = "1cRk9AEzmRE36yIx0NU6mxFaHvcFg62HcRLrCjBevSYA"

# Backward compatibility alias
MASTER_BUDGET_WORKSHEET_NAME = PROD_BUDGET_WORKSHEET_NAME

# Main Fleet Sheets mapped to their sheet numbers (1-4)
MAIN_FLEET_SHEET_MAP: Dict[str, int] = {
    "1IWXqnR52IzpFewE0QS0tlJFT65nJE_fmIoJs8ps9nZo": 1,
    "1QGraMZOJjc-EIZlt_CieOVpr1jxw6tLa_QnWgWHou5I": 2,
    "1MHdkFCsoAY0V7ix_pJ5SpWFq3EFpJEug2ntJk1FkEl8": 3,
    "1z3wH--c2qHGlNqW0e-6Mc8IVqh_kN5_fbWjILM4FxQM": 4,
}

# Test / NIM Fleet Sheets mapped to their sheet numbers (1-4)
TEST_FLEET_SHEET_MAP: Dict[str, int] = {
    "1XT_GlvBf2BGO4cEiskpUsK2Fzc5PzB-tcRHFMubDXbk": 1,
}

def calculate_4way_budget(overall_budget: int) -> Tuple[int, int, int, int]:
    """
    Splits an overall fleet budget evenly across 4 production sheets with fair remainder distribution.
    For any integer B >= 0:
      s1 + s2 + s3 + s4 == B
      s1 >= s2 >= s3 >= s4
      max(s) - min(s) <= 1
    """
    if overall_budget <= 0:
        return (0, 0, 0, 0)
    base = overall_budget // 4
    rem = overall_budget % 4
    s1 = base + (1 if rem >= 1 else 0)
    s2 = base + (1 if rem >= 2 else 0)
    s3 = base + (1 if rem >= 3 else 0)
    s4 = base
    return (s1, s2, s3, s4)

def get_sheet_budget_slice(overall_budget: int, sheet_num: int) -> int:
    """
    Returns the specific budget slice for a given sheet number (1, 2, 3, or 4).
    If sheet_num is not in {1, 2, 3, 4} or budget <= 0, returns 0.
    """
    if sheet_num not in (1, 2, 3, 4) or overall_budget <= 0:
        return 0
    base = overall_budget // 4
    rem = overall_budget % 4
    return base + (1 if rem >= sheet_num else 0)

def resolve_sheet_number(sheet_id: str, default: Optional[int] = None) -> Optional[int]:
    """
    Resolves sheet number (1..4) from sheet ID.
    Checks Main Fleet first, then Test Fleet.
    """
    if sheet_id in MAIN_FLEET_SHEET_MAP:
        return MAIN_FLEET_SHEET_MAP[sheet_id]
    if sheet_id in TEST_FLEET_SHEET_MAP:
        return TEST_FLEET_SHEET_MAP[sheet_id]
    return default

def resolve_fleet_and_sheet(
    sheet_id: str,
    sheet_num: Optional[int] = None,
    sheet_name: str = ""
) -> Tuple[str, str, int]:
    """
    Determines fleet category ('main' or 'test'), target master worksheet name,
    and the 1-based sheet slice number (1..4).
    
    Returns:
        (fleet_category, worksheet_name, resolved_sheet_num)
    """
    s_name_lower = (sheet_name or "").lower()
    
    # 1. Explicit Test / NIM Fleet matching
    if (
        sheet_id in TEST_FLEET_SHEET_MAP
        or sheet_num == 5
        or "nim" in s_name_lower
        or "test" in s_name_lower
    ):
        target_ws = TEST_BUDGET_WORKSHEET_NAME
        resolved_num = TEST_FLEET_SHEET_MAP.get(sheet_id)
        if resolved_num is None:
            if sheet_num and sheet_num > 4:
                resolved_num = sheet_num - 4
            else:
                resolved_num = sheet_num or 1
        return "test", target_ws, min(max(resolved_num, 1), 4)

    # 2. Main Fleet matching
    target_ws = PROD_BUDGET_WORKSHEET_NAME
    resolved_num = MAIN_FLEET_SHEET_MAP.get(sheet_id, sheet_num or 1)
    return "main", target_ws, min(max(resolved_num, 1), 4)

def _transform_compact_payload_rows(raw_rows: List[List[str]]) -> List[List[str]]:
    """
    Normalize 4/5-col OR payload sheets (1-row or 2-row headers) into the 13-col
    structure expected by `TracxnDomainIngestor.ingest_domains_for_sheet()`.
    """
    if not raw_rows:
        return []

    first_low = [str(c or "").strip().lower() for c in raw_rows[0]]
    is_single_header = any(
        h in first_low for h in ("filter group name", "payload", "overall fleet budget", "platform link")
    )
    if is_single_header:
        header_row = raw_rows[0]
        data_rows = raw_rows[1:]
        transformed_rows: List[List[str]] = [["OR Engine Payload Distribution", "", "", ""], header_row]
    elif len(raw_rows) >= 3:
        header_row = raw_rows[1]
        data_rows = raw_rows[2:]
        transformed_rows = [raw_rows[0], header_row]
    else:
        return []

    col_map = {str(h or "").strip().lower(): idx for idx, h in enumerate(header_row)}
    grp_idx = col_map.get("filter group name", 0)
    fname_idx = col_map.get("filter name", col_map.get("sub filter name"))
    payload_idx = col_map.get("payload", 1)
    budget_idx = col_map.get("overall fleet budget", 2)
    link_idx = col_map.get("platform link", 3)

    for r in data_rows:
        if not r or not any(str(c).strip() for c in r[:2]):
            continue
        b_str = str(r[budget_idx]).replace(",", "").strip() if len(r) > budget_idx else "0"
        try:
            overall_b = int(b_str)
        except ValueError:
            overall_b = 0
        transformed_rows.append([
            r[grp_idx] if len(r) > grp_idx else "",                                 # Col 0: Filter Group Name
            (r[fname_idx] if (fname_idx is not None and len(r) > fname_idx) else ""),# Col 1: Filter / Sub Filter Name
            "",                                                                       # Col 2: Filter ID
            "",                                                                       # Col 3: Sub Filter Payload
            "",                                                                       # Col 4: FunnelGroupID
            str(overall_b),                                                           # Col 5: num_domains
            "",                                                                       # Col 6: funnelId
            "All",                                                                    # Col 7: FilterGroup Wise Funnel Selection
            "",                                                                       # Col 8
            "",                                                                       # Col 9
            r[payload_idx] if len(r) > payload_idx else "",                           # Col 10: Payload
            "",                                                                       # Col 11: Platform Payload
            r[link_idx] if len(r) > link_idx else "",                                 # Col 12: Platform Link
        ])
    return transformed_rows


def _open_sheet_with_primary_fallback(gc, target_sid: str):
    """Open `target_sid`, retrying with the primary SA if the rotated client hits 403/PermissionError."""
    try:
        return gc.open_by_key(target_sid)
    except Exception as exc:
        err_s = str(exc)
        if isinstance(exc, PermissionError) or "403" in err_s or "PERMISSION_DENIED" in err_s:
            from common.tracxn_domain_ingestor import get_gspread_client
            return get_gspread_client(use_backup=False).open_by_key(target_sid)
        raise


def load_payload_rows_for_sheet(
    gc,
    sheet_id: str,
    sheet_name: str = "Production Engine",
    sheet_num: Optional[int] = None
) -> Tuple[List[List[str]], str]:
    """
    Loads payload rows for the specified sheet.
    - For OR Engine (`SHEET1_ID` / `OR_CONSOLE_SHEET_ID`): prefers `PAYLOAD_SHEET_ID`
      (`1lbxBXDeqhMzJDmJ7sDFDdKKiEz5YnH_22t21Seu3xhE`, tab `'OR'` / `gid=322599307`) and
      falls back to the sheet's local `'Source Mapping'` tab if unavailable.
    - If Main Fleet (Sheets 1-4): reads from 'Production Budget Allocation' in Operations Dashboard.
    - If Testing / NIM Fleet (Sheet 1): reads from 'Test Fleet Budget Allocation' in Operations Dashboard.
    - Fallback: reads the sheet's local 'CF_IF Engine - Input Payload' tab if master is unavailable.
    
    Returns:
        (rows, source_description)
    """
    env_payload_sid = os.getenv("PAYLOAD_SHEET_ID", "").strip()
    env_payload_gid_raw = os.getenv("PAYLOAD_SHEET_GID", "").strip()
    env_payload_tab = os.getenv("PAYLOAD_TAB_NAME", "").strip()
    is_or_sheet = (
        sheet_id == OR_CONSOLE_SHEET_ID
        or bool(env_payload_sid)
        or sheet_id == os.getenv("SHEET1_ID", "").strip()
    )

    # 0a. Centralized Processing - Payload Distribution sheet ('OR' tab, gid=322599307)
    if is_or_sheet:
        payload_sid = env_payload_sid or DEFAULT_OR_PAYLOAD_SHEET_ID
        payload_gid = int(env_payload_gid_raw) if env_payload_gid_raw.isdigit() else DEFAULT_OR_PAYLOAD_GID
        payload_tab = env_payload_tab or DEFAULT_OR_PAYLOAD_TAB
        try:
            logger.info(
                f"[{sheet_name}] Loading payloads from {payload_sid} (tab='{payload_tab}', gid={payload_gid})..."
            )
            p_sh = _open_sheet_with_primary_fallback(gc, payload_sid)
            p_ws = None
            try:
                p_ws = next((w for w in p_sh.worksheets() if str(getattr(w, "id", "")) == str(payload_gid)), None)
            except Exception:
                p_ws = None
            if p_ws is None:
                p_ws = p_sh.worksheet(payload_tab)
            raw_rows = p_ws.get_all_values()
            transformed_rows = _transform_compact_payload_rows(raw_rows)
            if len(transformed_rows) >= 3:
                tab_title = getattr(p_ws, "title", payload_tab)
                logger.info(f"[{sheet_name}] Loaded {len(transformed_rows)-2} payloads from '{tab_title}' ({payload_sid}).")
                return transformed_rows, f"Payload Sheet ({payload_sid}) -> '{tab_title}' (gid={payload_gid})"
        except Exception as e:
            logger.warning(f"[{sheet_name}] Failed to load payloads from {payload_sid} ({e}). Falling back to local 'Source Mapping'.")

    # 0b. Dedicated single-sheet fallback: local 'Source Mapping' tab on OR Console
    if sheet_id == OR_CONSOLE_SHEET_ID:
        try:
            logger.info(f"[{sheet_name}] Loading payloads from local 'Source Mapping' tab in {sheet_id}...")
            sh = _open_sheet_with_primary_fallback(gc, sheet_id)
            ws = sh.worksheet("Source Mapping")
            transformed_rows = _transform_compact_payload_rows(ws.get_all_values())
            if len(transformed_rows) >= 3:
                logger.info(f"[{sheet_name}] Loaded {len(transformed_rows)-2} payloads from 'Source Mapping'.")
                return transformed_rows, f"Local Sheet ({sheet_id}) -> 'Source Mapping'"
        except Exception as e:
            logger.warning(f"[{sheet_name}] Failed to load 'Source Mapping' from {sheet_id} ({e}).")

    fleet_cat, target_ws, resolved_num = resolve_fleet_and_sheet(sheet_id, sheet_num, sheet_name)
    fleet_label = "Testing / NIM Fleet" if fleet_cat == "test" else "Main Fleet"

    # 1. Attempt to read from the appropriate master worksheet in Operations Dashboard
    try:
        logger.info(f"[{sheet_name}] Loading {fleet_label} payloads from Operations Dashboard ('{target_ws}') for Sheet {resolved_num}...")
        master_sh = gc.open_by_key(MASTER_BUDGET_SPREADSHEET_ID)
        master_ws = master_sh.worksheet(target_ws)
        raw_rows = master_ws.get_all_values()
        
        if len(raw_rows) >= 3:
            # Transform rows into standard payload format for this sheet
            # Header row 1 is title, header row 2 is columns
            # Data starts at row 3 (index 2)
            transformed_rows = [raw_rows[0], raw_rows[1]]
            
            # Detect schema: 12-column single sheet (Test Fleet) vs 15-column 4-sheet (Production Fleet)
            header_col_count = len(raw_rows[1])
            is_single_sheet_schema = (target_ws == TEST_BUDGET_WORKSHEET_NAME) or (header_col_count <= 12)
            
            if is_single_sheet_schema:
                # Test Fleet: strictly 1 sheet (Sheet 1 Budget in Col I / idx 8)
                sheet_col_idx = 8
                payload_col_idx = 9            # Col J (New Updated Payload)
                platform_payload_col_idx = 10  # Col K (Platform Payload)
                platform_link_col_idx = 11     # Col L (Platform Link)
            else:
                # Production Fleet: 4 sheets (Sheet 1-4 Budget in Cols I-L / idx 8-11)
                sheet_col_idx = 7 + resolved_num
                payload_col_idx = 12           # Col M (New Updated Payload)
                platform_payload_col_idx = 13  # Col N (Platform Payload)
                platform_link_col_idx = 14     # Col O (Platform Link)

            for idx in range(2, len(raw_rows)):
                r = raw_rows[idx]
                if not r or not any(c.strip() for c in r[:4]):
                    continue
                
                # Extract overall budget
                b_str = r[5].replace(",", "").strip() if len(r) > 5 else "0"
                try:
                    overall_b = int(b_str)
                except ValueError:
                    overall_b = 0

                # Extract sheet specific budget
                sheet_b_val = None
                if len(r) > sheet_col_idx:
                    s_str = r[sheet_col_idx].replace(",", "").strip()
                    if s_str.isdigit():
                        sheet_b_val = int(s_str)
                
                # If sheet specific budget cell was not pre-evaluated as int:
                if sheet_b_val is None:
                    if is_single_sheet_schema:
                        sheet_b_val = overall_b
                    else:
                        sheet_b_val = get_sheet_budget_slice(overall_b, resolved_num)

                # Build standard row compatible with existing ingestor/precrawl:
                # Col 0: Filter Group Name
                # Col 1: Sub Filter Name
                # Col 2: Filter ID
                # Col 3: Sub Filter Payload
                # Col 4: FunnelGroupID
                # Col 5: num_domains (budget for this sheet!)
                # Col 6: funnelId
                # Col 7: FilterGroup Wise Funnel Selection >>
                # Col 8..9: empty
                # Col 10: New Updated Payload
                # Col 11: Platform Payload
                # Col 12: Platform Link
                new_r = [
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
                ]
                transformed_rows.append(new_r)

            logger.info(f"[{sheet_name}] Successfully loaded {len(transformed_rows)-2} master payloads from Operations Dashboard for {fleet_label} Sheet {resolved_num}.")
            return transformed_rows, f"Operations Dashboard -> '{target_ws}' ({fleet_label} Sheet {resolved_num} slice)"
        else:
            logger.warning(f"[{sheet_name}] Master sheet '{target_ws}' has fewer than 3 rows. Falling back to local tab.")
    except Exception as e:
        logger.warning(f"[{sheet_name}] Could not load master budget allocation sheet from '{target_ws}' ({e}). Falling back to local tab.")

    # 2. Fallback: Load from local spreadsheet's "CF_IF Engine - Input Payload" tab if present
    try:
        logger.info(f"[{sheet_name}] Loading local payload tab 'CF_IF Engine - Input Payload' from sheet {sheet_id}...")
        sh = gc.open_by_key(sheet_id)
        ws = sh.worksheet("CF_IF Engine - Input Payload")
        rows = ws.get_all_values()
        return rows, f"Local Sheet ({sheet_id}) -> 'CF_IF Engine - Input Payload'"
    except Exception as e:
        logger.error(f"[{sheet_name}] Failed to load local payload tab ({e}). Returning empty payload list.")
        return [], f"Failed to load payloads ({e})"
