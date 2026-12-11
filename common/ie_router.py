"""
IE Roster & Manual Curation Batch Router.

Reads available IEs from the IE Roster sheet (`IE - Assignment Schedule`),
enforces a 20-domain active batch cap per IE (next batch only after all 20
are marked "Done"), distributes domains equally (round-robin), and formats
rows for the IE Manual Work Console (`Console` tab):
  - Exact automated values where automation succeeded
  - "Manual - Pending" for missing/failed fields owned by the assigned category
  - "Do not Update" for missing/failed fields owned by the other category
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def get_ist_now_str() -> str:
    return datetime.datetime.now(IST).strftime("%d/%b/%Y %H:%M:%S")

IE_ROSTER_SHEET_ID = "1zdO4IhMNUNCVVA2P5fWKAHqKLsJfQvRXV2p-L7T7BRU"
IE_ROSTER_TAB_NAME = "IE - Assignment Schedule"
DEFAULT_IE_CONSOLE_SHEET_ID = "1WGGb9e-Ln9jgpNHSFXfNJ1s1ST0odQvdC49KMOX_C8w"
IE_CONSOLE_TAB_NAME = "Console"
EXTRA_DOMAINS_SHEET_ID = "1XYUucPCGEMYD1e_3u_GAGHpUUL0XUk9EznF6aHoLaMo"
MAX_BATCH_SIZE = 20

MANUAL_PENDING = "Manual - Pending"
DO_NOT_UPDATE = "Do not Update"
NOT_REQUIRED = "NOT REQUIRED"


def _extract_sheet_id(url: str) -> str:
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", str(url or ""))
    return m.group(1) if m else ""


def _clean(val: Any) -> str:
    return str(val).strip() if val is not None else ""


async def fetch_ticket_ids_map(
    agc: Any,
    extra_domains_sheet_id: str = EXTRA_DOMAINS_SHEET_ID,
) -> Dict[str, str]:
    """Fetch {domain_lower: ticket_id} from EXTRA_DOMAINS_SHEET_ID (Col A = Ticket ID, Col C = Domain)."""
    sh = await agc.open_by_key(extra_domains_sheet_id)
    ws = await sh.get_worksheet(0)
    rows = await ws.get_all_values()
    ticket_map: Dict[str, str] = {}
    for idx, row in enumerate(rows[1:], 2):
        if len(row) < 3:
            continue
        ticket_id = _clean(row[0])
        domain = _clean(row[2]).lower()
        if domain and ticket_id:
            ticket_map[domain] = ticket_id
    return ticket_map


async def load_available_ies(agc: Any, roster_sheet_id: str = IE_ROSTER_SHEET_ID) -> List[Dict[str, Any]]:
    """Load IEs marked 'In' in Col C with their Curation (Col D) & Company Data (Col E) capabilities."""
    sh = await agc.open_by_key(roster_sheet_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    rows = await ws.get_all_values()
    meta = sh.ss.fetch_sheet_metadata({
        "ranges": f"{IE_ROSTER_TAB_NAME}!O2:O{max(len(rows), 2)}",
        "includeGridData": True,
        "fields": "sheets.data.rowData.values(formattedValue,hyperlink)"
    })
    o_cells = meta["sheets"][0]["data"][0].get("rowData", [])
    ies: List[Dict[str, Any]] = []
    for i, row in enumerate(rows[1:]):
        idx = i + 2
        if len(row) < 5:
            continue
        name = _clean(row[0])
        email = _clean(row[1])
        availability = _clean(row[2]).lower()
        can_curation = _clean(row[3]).lower() == "yes"
        can_company = _clean(row[4]).lower() == "yes"
        o_cell = o_cells[i].get("values", [{}])[0] if i < len(o_cells) else {}
        sheet_link = _clean(o_cell.get("hyperlink")) or (_clean(row[14]) if len(row) > 14 else "")
        sheet_id = _extract_sheet_id(sheet_link)
        if not name or availability != "in":
            continue
        if not (can_curation or can_company):
            continue
        ies.append({
            "row_number": idx,
            "name": name,
            "email": email,
            "can_curation": can_curation,
            "can_company": can_company,
            "sheet_id": sheet_id or DEFAULT_IE_CONSOLE_SHEET_ID,
        })
    return ies


async def increment_ie_roster_counts(
    agc: Any,
    assigned_delta_by_row: Dict[int, int],
    completed_delta_by_row: Optional[Dict[int, int]] = None,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> None:
    """
    Read existing integer counts in Col L (#Domains - Assigned) and Col M (#Domains - Completed)
    and overwrite each with (existing + delta) rather than appending.
    """
    completed_delta_by_row = completed_delta_by_row or {}
    target_rows = set(assigned_delta_by_row.keys()) | set(completed_delta_by_row.keys())
    if not target_rows:
        return

    sh = await agc.open_by_key(roster_sheet_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    all_rows = await ws.get_all_values()

    def _to_int(val: Any) -> int:
        try:
            return int(str(val).strip())
        except (ValueError, TypeError):
            return 0

    updates = []
    for r_num in sorted(target_rows):
        row = all_rows[r_num - 1] if r_num - 1 < len(all_rows) else []
        cur_assigned = _to_int(row[11] if len(row) > 11 else 0)
        cur_completed = _to_int(row[12] if len(row) > 12 else 0)
        new_assigned = cur_assigned + assigned_delta_by_row.get(r_num, 0)
        new_completed = cur_completed + completed_delta_by_row.get(r_num, 0)
        updates.append({"range": f"L{r_num}:M{r_num}", "values": [[new_assigned, new_completed]]})

    if updates:
        await ws.batch_update(updates, value_input_option="USER_ENTERED")


async def get_pending_count(ws: Any, status_col_idx: int) -> int:
    """Count rows in Console tab where the given status column (0-based) is not 'Done'."""
    rows = await ws.get_all_values()
    pending = 0
    for row in rows[2:]:  # Rows 1-2 are headers
        domain = _clean(row[1]) if len(row) > 1 else ""
        if not domain:
            continue
        status = _clean(row[status_col_idx]).lower() if len(row) > status_col_idx else ""
        if status and status not in ("done", "not required"):
            pending += 1
    return pending


def build_ie_console_row(
    domain_record: Dict[str, Any],
    *,
    assigned_curation: bool,
    assigned_company: bool,
    assigned_time: str = "",
) -> List[str]:
    """
    Build a 22-column row for the IE Console tab:
      1: Ticket ID, 2: Domain, 3: Domain Profile ID, 4: Platform link,
      5: Assigned Time, 6: Clear Time,
      7-12: SD, LD, Industry Name, Industry Funnel ID, Feed Name, Feed ID,
      13-20: Company Name, FY, Logo, Address, Linkedin, Social Media, Email, Phone,
      21: Curation, 22: Company Data Points
    """
    def _cell(val: Any, is_curation_field: bool) -> str:
        s = _clean(val)
        if s:
            return s
        owned = assigned_curation if is_curation_field else assigned_company
        return MANUAL_PENDING if owned else DO_NOT_UPDATE

    curation_fields = [
        _cell(domain_record.get("sd"), True),
        _cell(domain_record.get("ld"), True),
        _cell(domain_record.get("industry_name"), True),
        _cell(domain_record.get("industry_funnel_id"), True),
        _cell(domain_record.get("feed_name"), True),
        _cell(domain_record.get("feed_id"), True),
    ]
    company_fields = [
        _cell(domain_record.get("company_name"), False),
        _cell(domain_record.get("fy"), False),
        _cell(domain_record.get("logo"), False),
        _cell(domain_record.get("address"), False),
        _cell(domain_record.get("linkedin"), False),
        _cell(domain_record.get("social_media"), False),
        _cell(domain_record.get("email"), False),
        _cell(domain_record.get("phone"), False),
    ]

    curation_needs_work = any(v == MANUAL_PENDING for v in curation_fields)
    company_needs_work = any(v == MANUAL_PENDING for v in company_fields)

    curation_status = (
        NOT_REQUIRED if not assigned_curation
        else (MANUAL_PENDING if curation_needs_work else "Done")
    )
    company_status = (
        NOT_REQUIRED if not assigned_company
        else (MANUAL_PENDING if company_needs_work else "Done")
    )

    return [
        _clean(domain_record.get("ticket_id")),
        _clean(domain_record.get("domain")),
        _clean(domain_record.get("domain_profile_id")),
        _clean(domain_record.get("platform_link")),
        assigned_time,
        "",
        *curation_fields,
        *company_fields,
        curation_status,
        company_status,
    ]


def distribute_domains_to_ies(
    domains: List[Dict[str, Any]],
    eligible_ies: List[Dict[str, Any]],
    *,
    category: str,
    max_batch: int = MAX_BATCH_SIZE,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Distribute domains equally (round-robin) among eligible IEs, capped at `max_batch` per IE.
    `category` is 'curation' or 'company'.
    """
    assignments: Dict[str, List[Dict[str, Any]]] = {ie["name"]: [] for ie in eligible_ies}
    if not eligible_ies or not domains:
        return assignments

    idx = 0
    for dom in domains:
        placed = False
        for _ in range(len(eligible_ies)):
            ie = eligible_ies[idx % len(eligible_ies)]
            idx += 1
            if len(assignments[ie["name"]]) < max_batch:
                assignments[ie["name"]].append(dom)
                placed = True
                break
        if not placed:
            break  # All eligible IEs have reached max_batch (20)
    return assignments


async def dispatch_manual_curation_batches(
    agc: Any,
    pending_domains: List[Dict[str, Any]],
    *,
    assigned_time: str = "",
) -> Dict[str, int]:
    """
    Load 'In' IEs from the Roster, check each IE's active pending count in their Console tab,
    and assign up to 20 domains ONLY to IEs whose current batch is 100% Done (pending == 0).
    """
    if not assigned_time:
        assigned_time = get_ist_now_str()
    ies = await load_available_ies(agc)
    if not ies or not pending_domains:
        return {"assigned_curation": 0, "assigned_company": 0}

    eligible_curation: List[Dict[str, Any]] = []
    eligible_company: List[Dict[str, Any]] = []
    ws_cache: Dict[str, Any] = {}

    for ie in ies:
        sid = ie["sheet_id"]
        try:
            if sid not in ws_cache:
                sh = await agc.open_by_key(sid)
                ws_cache[sid] = await sh.worksheet(IE_CONSOLE_TAB_NAME)
            ws = ws_cache[sid]
            if ie["can_curation"] and await get_pending_count(ws, 20) == 0:
                eligible_curation.append(ie)
            if ie["can_company"] and await get_pending_count(ws, 21) == 0:
                eligible_company.append(ie)
        except Exception as err:
            logging.warning(f"IE Router: Could not inspect Console for {ie['name']} ({sid}): {err}")

    curation_plan = distribute_domains_to_ies(pending_domains, eligible_curation, category="curation")
    company_plan = distribute_domains_to_ies(pending_domains, eligible_company, category="company")

    total_curation = 0
    total_company = 0
    assigned_delta_by_row: Dict[int, int] = {}

    for ie in eligible_curation:
        batch = curation_plan.get(ie["name"], [])
        if not batch:
            continue
        ws = ws_cache[ie["sheet_id"]]
        rows_to_append = [
            build_ie_console_row(d, assigned_curation=True, assigned_company=False, assigned_time=assigned_time)
            for d in batch
        ]
        await ws.append_rows(rows_to_append, value_input_option="USER_ENTERED")
        total_curation += len(rows_to_append)
        assigned_delta_by_row[ie["row_number"]] = assigned_delta_by_row.get(ie["row_number"], 0) + len(rows_to_append)

    for ie in eligible_company:
        batch = company_plan.get(ie["name"], [])
        if not batch:
            continue
        ws = ws_cache[ie["sheet_id"]]
        rows_to_append = [
            build_ie_console_row(d, assigned_curation=False, assigned_company=True, assigned_time=assigned_time)
            for d in batch
        ]
        await ws.append_rows(rows_to_append, value_input_option="USER_ENTERED")
        total_company += len(rows_to_append)
        assigned_delta_by_row[ie["row_number"]] = assigned_delta_by_row.get(ie["row_number"], 0) + len(rows_to_append)

    if assigned_delta_by_row:
        await increment_ie_roster_counts(agc, assigned_delta_by_row)

    return {"assigned_curation": total_curation, "assigned_company": total_company}


async def sync_ie_clear_times(
    agc: Any,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> int:
    """
    Check all IE Console sheets: if Col U & Col V are both 'done' or 'not required'
    (with at least one 'done') and Col F (Clear Time) is empty, write current IST time to Col F
    and increment Col M (#Domains - Completed) in the IE Roster.
    """
    sh = await agc.open_by_key(roster_sheet_id)
    data = sh.ss.fetch_sheet_metadata({
        "ranges": f"{IE_ROSTER_TAB_NAME}!O2:O20",
        "includeGridData": True,
        "fields": "sheets.data.rowData.values(formattedValue,hyperlink)"
    })
    row_data = data["sheets"][0]["data"][0]["rowData"]
    now_ist = get_ist_now_str()
    cleared_total = 0
    completed_delta_by_row: Dict[int, int] = {}

    for idx, rd in enumerate(row_data, 2):
        cell = rd.get("values", [{}])[0]
        link = cell.get("hyperlink", "") or cell.get("formattedValue", "")
        sid = _extract_sheet_id(link)
        if not sid:
            continue
        try:
            target = await agc.open_by_key(sid)
            ws = await target.worksheet(IE_CONSOLE_TAB_NAME)
            rows = await ws.get_all_values()
            updates = []
            for r_num, row in enumerate(rows[2:], 3):
                domain = _clean(row[1]) if len(row) > 1 else ""
                clear_time = _clean(row[5]) if len(row) > 5 else ""
                col_u = _clean(row[20]).lower() if len(row) > 20 else ""
                col_v = _clean(row[21]).lower() if len(row) > 21 else ""
                if not domain or clear_time:
                    continue
                if col_u in ("done", "not required") and col_v in ("done", "not required") and ("done" in (col_u, col_v)):
                    updates.append({"range": f"F{r_num}", "values": [[now_ist]]})
            if updates:
                await ws.batch_update(updates, value_input_option="USER_ENTERED")
                cleared_total += len(updates)
                completed_delta_by_row[idx] = completed_delta_by_row.get(idx, 0) + len(updates)
        except Exception as err:
            logging.warning(f"IE Clear Time Sync: Error on row {idx} ({sid}): {err}")

    if completed_delta_by_row:
        await increment_ie_roster_counts(agc, {}, completed_delta_by_row=completed_delta_by_row, roster_sheet_id=roster_sheet_id)

    return cleared_total


async def run_ie_clear_time_monitor(agc: Any, interval_seconds: int = 300) -> None:
    """Continuously check all 15 IE sheets every 5 minutes (300s) and stamp Col F in IST."""
    while True:
        try:
            cleared = await sync_ie_clear_times(agc)
            if cleared:
                logging.info(f"IE Clear Time Monitor: Stamped Col F (IST) for {cleared} completed rows.")
        except Exception as err:
            logging.error(f"IE Clear Time Monitor error: {err}")
        await asyncio.sleep(interval_seconds)
