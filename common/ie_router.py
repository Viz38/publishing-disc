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


async def _ensure_agc(client_or_mgr: Any) -> Any:
    """Accept either an AsyncioGspreadClient or AsyncioGspreadClientManager."""
    if hasattr(client_or_mgr, "open_by_key"):
        return client_or_mgr
    if hasattr(client_or_mgr, "authorize"):
        return await client_or_mgr.authorize()
    raise TypeError(f"Expected AsyncioGspreadClient or ClientManager, got {type(client_or_mgr)}")


async def _ws_get_all_values(ws: Any) -> List[List[Any]]:
    """Works with gspread_asyncio (get_values) and sync/mock worksheets (get_all_values)."""
    if hasattr(ws, "get_values"):
        return await ws.get_values()
    return await ws.get_all_values()


async def _fetch_sheet_metadata(sh: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch spreadsheet metadata seamlessly across AsyncioGspreadSpreadsheet or mocks."""
    if hasattr(sh, "fetch_sheet_metadata"):
        return await sh.fetch_sheet_metadata(params)
    return await asyncio.to_thread(sh.ss.fetch_sheet_metadata, params)


async def fetch_ticket_ids_map(
    agc: Any,
    extra_domains_sheet_id: str = EXTRA_DOMAINS_SHEET_ID,
) -> Dict[str, str]:
    """Fetch {domain_lower: ticket_id} from EXTRA_DOMAINS_SHEET_ID (Col A = Ticket ID, Col C = Domain)."""
    agc = await _ensure_agc(agc)
    sh = await agc.open_by_key(extra_domains_sheet_id)
    ws = await sh.get_worksheet(0)
    rows = await _ws_get_all_values(ws)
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
    agc = await _ensure_agc(agc)
    sh = await agc.open_by_key(roster_sheet_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    rows = await _ws_get_all_values(ws)
    meta = await _fetch_sheet_metadata(
        sh,
        {
            "ranges": f"{IE_ROSTER_TAB_NAME}!O2:O{max(len(rows), 2)}",
            "includeGridData": True,
            "fields": "sheets.data.rowData.values(formattedValue,hyperlink)",
        },
    )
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
        if not name or availability != "in" or not sheet_id:
            continue
        if not (can_curation or can_company):
            continue
        ies.append({
            "row_number": idx,
            "name": name,
            "email": email,
            "can_curation": can_curation,
            "can_company": can_company,
            "sheet_id": sheet_id,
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

    agc = await _ensure_agc(agc)
    sh = await agc.open_by_key(roster_sheet_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    all_rows = await _ws_get_all_values(ws)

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
    rows = await _ws_get_all_values(ws)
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


def _record_needs_curation(rec: Dict[str, Any]) -> bool:
    curation_type = _clean(rec.get("curation_type")).lower()
    if "curation" in curation_type:
        return True
    return any(not _clean(rec.get(k)) for k in ("sd", "ld", "industry_name", "industry_funnel_id", "feed_name", "feed_id"))


def _record_needs_company(rec: Dict[str, Any]) -> bool:
    curation_type = _clean(rec.get("curation_type")).lower()
    if "company" in curation_type:
        return True
    if not _clean(rec.get("company_name")):
        return True
    missing_sec = sum(1 for k in ("fy", "address", "linkedin") if not _clean(rec.get(k)))
    return missing_sec >= 2


async def dispatch_manual_curation_batches(
    agc: Any,
    pending_domains: List[Dict[str, Any]],
    *,
    assigned_time: str = "",
    max_batch: int = MAX_BATCH_SIZE,
) -> Dict[str, Any]:
    """
    Load 'In' IEs from the Roster, check each IE's active pending count in their Console tab,
    and assign up to 20 domains ONLY to IEs whose current batch is 100% Done (pending == 0).
    Filters domains by category need (Curation vs Company Data Points) and prevents duplicates.
    """
    if not assigned_time:
        assigned_time = get_ist_now_str()
    agc = await _ensure_agc(agc)
    ies = await load_available_ies(agc)
    if not ies or not pending_domains:
        return {"assigned_curation": 0, "assigned_company": 0, "assigned_domains": []}

    eligible_curation: List[Dict[str, Any]] = []
    eligible_company: List[Dict[str, Any]] = []
    ws_cache: Dict[str, Any] = {}
    existing_domains_by_sid: Dict[str, set] = {}

    for ie in ies:
        sid = ie["sheet_id"]
        try:
            if sid not in ws_cache:
                sh = await agc.open_by_key(sid)
                ws = await sh.worksheet(IE_CONSOLE_TAB_NAME)
                ws_cache[sid] = ws
                ws_rows = await _ws_get_all_values(ws)
                existing_domains_by_sid[sid] = {
                    _clean(r[1]).lower() for r in ws_rows[2:] if len(r) > 1 and _clean(r[1])
                }
            ws = ws_cache[sid]
            if ie["can_curation"] and await get_pending_count(ws, 20) == 0:
                eligible_curation.append(ie)
            if ie["can_company"] and await get_pending_count(ws, 21) == 0:
                eligible_company.append(ie)
        except Exception as err:
            logging.warning(f"IE Router: Could not inspect Console for {ie['name']} ({sid}): {err}")

    curation_domains = [d for d in pending_domains if _record_needs_curation(d)]
    # Route to Company Data Points only if company data is explicitly requested/needed AND not already covered solely as Curation
    company_domains = [
        d for d in pending_domains
        if ("company" in _clean(d.get("curation_type")).lower()) or (not _record_needs_curation(d) and _record_needs_company(d))
    ]

    curation_plan = distribute_domains_to_ies(curation_domains, eligible_curation, category="curation", max_batch=max_batch)
    company_plan = distribute_domains_to_ies(company_domains, eligible_company, category="company", max_batch=max_batch)

    total_curation = 0
    total_company = 0
    assigned_delta_by_row: Dict[int, int] = {}
    assigned_domains_set: set = set()
    appended_by_sid: Dict[str, Dict[str, Dict[str, Any]]] = {}

    for ie in eligible_curation:
        sid = ie["sheet_id"]
        seen_in_ie = existing_domains_by_sid.get(sid, set())
        for d in curation_plan.get(ie["name"], []):
            dk = _clean(d.get("domain")).lower()
            if not dk or dk in seen_in_ie:
                continue
            entry = appended_by_sid.setdefault(sid, {}).setdefault(dk, {"ie_row": ie["row_number"], "record": d, "cur": False, "comp": False})
            entry["cur"] = True

    for ie in eligible_company:
        sid = ie["sheet_id"]
        seen_in_ie = existing_domains_by_sid.get(sid, set())
        for d in company_plan.get(ie["name"], []):
            dk = _clean(d.get("domain")).lower()
            if not dk or dk in seen_in_ie:
                continue
            entry = appended_by_sid.setdefault(sid, {}).setdefault(dk, {"ie_row": ie["row_number"], "record": d, "cur": False, "comp": False})
            entry["comp"] = True

    for sid, dom_map in appended_by_sid.items():
        if not dom_map:
            continue
        ws = ws_cache[sid]
        rows_to_append = []
        for dk, info in dom_map.items():
            rows_to_append.append(
                build_ie_console_row(
                    info["record"],
                    assigned_curation=info["cur"],
                    assigned_company=info["comp"],
                    assigned_time=assigned_time,
                )
            )
            if info["cur"]:
                total_curation += 1
            if info["comp"]:
                total_company += 1
            assigned_domains_set.add(dk)
            ie_row_num = info["ie_row"]
            assigned_delta_by_row[ie_row_num] = assigned_delta_by_row.get(ie_row_num, 0) + 1
        if rows_to_append:
            await ws.append_rows(rows_to_append, value_input_option="USER_ENTERED")

    if assigned_delta_by_row:
        await increment_ie_roster_counts(agc, assigned_delta_by_row)

    return {
        "assigned_curation": total_curation,
        "assigned_company": total_company,
        "assigned_domains": sorted(assigned_domains_set),
    }


async def sync_ie_clear_times(
    agc: Any,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> int:
    """
    Check all IE Console sheets: if Col U & Col V are both 'done' or 'not required'
    (with at least one 'done') and Col F (Clear Time) is empty, write current IST time to Col F
    and increment Col M (#Domains - Completed) in the IE Roster.
    """
    agc = await _ensure_agc(agc)
    sh = await agc.open_by_key(roster_sheet_id)
    ws_roster = await sh.worksheet(IE_ROSTER_TAB_NAME)
    roster_rows = await _ws_get_all_values(ws_roster)
    last_roster_row = max(len(roster_rows), 2)
    data = await _fetch_sheet_metadata(
        sh,
        {
            "ranges": f"{IE_ROSTER_TAB_NAME}!O2:O{last_roster_row}",
            "includeGridData": True,
            "fields": "sheets.data.rowData.values(formattedValue,hyperlink)",
        },
    )
    row_data = data["sheets"][0]["data"][0]["rowData"]
    now_ist = get_ist_now_str()
    cleared_total = 0
    completed_delta_by_row: Dict[int, int] = {}
    completed_ie_rows: List[List[str]] = []

    for idx, rd in enumerate(row_data, 2):
        cell = rd.get("values", [{}])[0]
        link = cell.get("hyperlink", "") or cell.get("formattedValue", "")
        sid = _extract_sheet_id(link)
        if not sid:
            continue
        try:
            target = await agc.open_by_key(sid)
            ws = await target.worksheet(IE_CONSOLE_TAB_NAME)
            rows = await _ws_get_all_values(ws)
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
                    completed_ie_rows.append(row)
            if updates:
                await ws.batch_update(updates, value_input_option="USER_ENTERED")
                cleared_total += len(updates)
                completed_delta_by_row[idx] = completed_delta_by_row.get(idx, 0) + len(updates)
        except Exception as err:
            logging.warning(f"IE Clear Time Sync: Error on row {idx} ({sid}): {type(err).__name__}: {err!r}")

    if completed_delta_by_row:
        await increment_ie_roster_counts(agc, {}, completed_delta_by_row=completed_delta_by_row, roster_sheet_id=roster_sheet_id)

    if completed_ie_rows:
        await sync_completed_ie_rows_to_main_sheet(agc, completed_ie_rows)

    return cleared_total


async def sync_completed_ie_rows_to_main_sheet(
    agc: Any,
    completed_rows: List[List[str]],
    main_sheet_id: str = "",
) -> int:
    """
    Sync completed IE Console rows back to the main Console sheet:
    - Curation done (Col U == 'done'): sync SD (M), LD (N), IF Name/ID (P/Q), Feed Name/ID (S/T).
    - Company Data Points done (Col V == 'done'): sync AB..AI (Company Name..Phone).
    - If X, Y, Z, AA are all done on the main row, mark AJ (Published) = 'Published'.
    """
    target_sheet_id = main_sheet_id or os.getenv("SHEET_ID_1", "").strip() or "1cRk9AEzmRE36yIx0NU6mxFaHvcFg62HcRLrCjBevSYA"
    if not completed_rows or not target_sheet_id:
        return 0

    agc = await _ensure_agc(agc)
    sh = await agc.open_by_key(target_sheet_id)
    ws = await sh.worksheet(IE_CONSOLE_TAB_NAME)
    main_rows = await _ws_get_all_values(ws)

    domain_to_row: Dict[str, Tuple[int, List[str]]] = {}
    for r_idx, m_row in enumerate(main_rows[2:], 3):
        dom = (m_row[1] if len(m_row) > 1 else "").strip().lower()
        if dom:
            domain_to_row[dom] = (r_idx, m_row)

    updates: List[Dict[str, Any]] = []
    synced_count = 0
    for ie_row in completed_rows:
        dom = (ie_row[1] if len(ie_row) > 1 else "").strip().lower()
        if not dom or dom not in domain_to_row:
            continue
        m_rnum, m_row = domain_to_row[dom]
        u_val = (ie_row[20] if len(ie_row) > 20 else "").strip().lower()
        v_val = (ie_row[21] if len(ie_row) > 21 else "").strip().lower()

        if u_val == "done":
            curation_vals = [
                ie_row[6] if len(ie_row) > 6 else "",   # M: SD
                ie_row[7] if len(ie_row) > 7 else "",   # N: LD
            ]
            if any(c.strip() for c in curation_vals):
                updates.append({"range": f"M{m_rnum}:N{m_rnum}", "values": [curation_vals]})
            if_name = ie_row[8] if len(ie_row) > 8 else ""
            if_id = ie_row[9] if len(ie_row) > 9 else ""
            if if_name.strip() or if_id.strip():
                updates.append({"range": f"P{m_rnum}:Q{m_rnum}", "values": [[if_name, if_id]]})
            feed_name = ie_row[10] if len(ie_row) > 10 else ""
            feed_id = ie_row[11] if len(ie_row) > 11 else ""
            if feed_name.strip() or feed_id.strip():
                updates.append({"range": f"S{m_rnum}:T{m_rnum}", "values": [[feed_name, feed_id]]})

        if v_val == "done":
            cdp_vals = [ie_row[c] if len(ie_row) > c else "" for c in range(12, 20)]  # AB..AI
            if any(c.strip() for c in cdp_vals):
                updates.append({"range": f"AB{m_rnum}:AI{m_rnum}", "values": [cdp_vals]})

        # Publish gate: only mark Published (AJ) if X, Y, Z, AA are all done
        x_done = (m_row[23] if len(m_row) > 23 else "").strip().lower() == "yes"
        y_done = (m_row[24] if len(m_row) > 24 else "").strip().lower() == "yes"
        z_done = bool((m_row[25] if len(m_row) > 25 else "").strip())
        aa_done = (m_row[26] if len(m_row) > 26 else "").strip().lower() == "yes"
        if x_done and y_done and z_done and aa_done:
            updates.append({"range": f"AJ{m_rnum}", "values": [["Published"]]})

        synced_count += 1

    if updates:
        await ws.batch_update(updates, value_input_option="USER_ENTERED")
    return synced_count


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
