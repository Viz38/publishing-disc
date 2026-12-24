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
import inspect
import logging
import os
import re
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

from common.key_manager import ensure_env_loaded, resolve_sheet_env
from common.schema_constants import (
    IE_IDX_FEED_NAME,
    IE_IDX_FUNNEL_COMMENTS,
    IE_IDX_INDUSTRY_NAME,
    IE_IDX_LD,
    IE_IDX_SD,
    append_rows_anchored,
    build_ie_added_fill_requests,
)

ensure_env_loaded()

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def get_ist_now_str() -> str:
    return datetime.datetime.now(IST).strftime("%d/%b/%Y %H:%M:%S")


_INITIAL_IE_ROSTER_SHEET_ID = os.getenv("IE_ROSTER_SHEET_ID", "").strip()
IE_ROSTER_SHEET_ID = _INITIAL_IE_ROSTER_SHEET_ID
IE_ROSTER_TAB_NAME = "IE - Assignment Schedule"
IE_HISTORY_TAB_NAME = "IE - Assignment History - OR"
IE_HISTORY_GID = 94668863
IE_CONSOLE_TAB_NAME = "Console"
MAIN_CONSOLE_TAB_NAME = "Console"
_INITIAL_EXTRA_DOMAINS_SHEET_ID = os.getenv("EXTRA_DOMAINS_SHEET_ID", "").strip()
EXTRA_DOMAINS_SHEET_ID = _INITIAL_EXTRA_DOMAINS_SHEET_ID
_INITIAL_SECONDARY_TICKET_SHEET_ID = os.getenv("SECONDARY_TICKET_SHEET_ID", "").strip()
SECONDARY_TICKET_SHEET_ID = _INITIAL_SECONDARY_TICKET_SHEET_ID
SECONDARY_TICKET_GID = int(os.getenv("SECONDARY_TICKET_GID", "1281303344") or 1281303344)
_INITIAL_TAG_REMOVAL_HISTORY_SHEET_ID = os.getenv("TAG_REMOVAL_HISTORY_SHEET_ID", "").strip()
TAG_REMOVAL_HISTORY_SHEET_ID = _INITIAL_TAG_REMOVAL_HISTORY_SHEET_ID
_INITIAL_TAG_REMOVAL_HISTORY_SHEET_NAME = os.getenv("TAG_REMOVAL_HISTORY_SHEET_NAME", "Tracker").strip() or "Tracker"
TAG_REMOVAL_HISTORY_TAB_NAME = _INITIAL_TAG_REMOVAL_HISTORY_SHEET_NAME
MAX_BATCH_SIZE = 20


def _resolve_roster_sheet_id(roster_sheet_id: str = "") -> str:
    return (
        roster_sheet_id
        or resolve_sheet_env("IE_ROSTER_SHEET_ID", IE_ROSTER_SHEET_ID, _INITIAL_IE_ROSTER_SHEET_ID)
    ).strip()


def _resolve_tag_history_sheet_id(sheet_id: str = "") -> str:
    return (
        sheet_id
        or resolve_sheet_env(
            "TAG_REMOVAL_HISTORY_SHEET_ID",
            TAG_REMOVAL_HISTORY_SHEET_ID,
            _INITIAL_TAG_REMOVAL_HISTORY_SHEET_ID,
        )
    ).strip()


def _resolve_tag_history_tab_name(tab_name: str = "") -> str:
    return (
        tab_name
        or os.getenv("TAG_REMOVAL_HISTORY_SHEET_NAME", "").strip()
        or TAG_REMOVAL_HISTORY_TAB_NAME
        or "Tracker"
    )

MANUAL_PENDING = "Manual - Pending"
DO_NOT_UPDATE = "Do not Update"
NOT_REQUIRED = "NOT REQUIRED"
STATUS_PENDING = "Pending"
STATUS_WIP = "WIP"
STATUS_DONE = "Done"
STATUS_ESCALATED = "Escalated"
STATUS_REJECT = "Reject"


_MANAGER_ROLE_TAG_RE = re.compile(r"\((?:[^)]*\b(?:pm|avp|manager|lead)\b[^)]*)\)", re.IGNORECASE)


def extract_manager_emails_from_roster_rows(roster_rows: List[List[Any]]) -> set:
    """Dynamically collect unique manager emails from Roster Col Q (Manager Mail) and Col A role tags."""
    managers = set()
    for row in roster_rows[1:]:
        col_a = _clean(row[0] if len(row) > 0 else "")
        col_b = _clean(row[1] if len(row) > 1 else "").lower()
        if col_b and "@" in col_b and _MANAGER_ROLE_TAG_RE.search(col_a):
            managers.add(col_b)
        raw_q = _clean(row[16] if len(row) > 16 else "")
        if not raw_q or raw_q == "-" or "@" not in raw_q:
            continue
        for token in re.split(r"[,;\s]+", raw_q):
            em = token.strip().lower()
            if em and "@" in em:
                managers.add(em)
    return managers


def _parse_first_manager_email(raw_q: Any) -> str:
    s = _clean(raw_q)
    if not s or s == "-" or "@" not in s:
        return ""
    for token in re.split(r"[,;\s]+", s):
        em = token.strip().lower()
        if em and "@" in em:
            return em
    return ""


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


async def _book_batch_update(sh: Any, body: Dict[str, Any]) -> Any:
    """Execute spreadsheet-level batch_update across AsyncioGspreadSpreadsheet or mocks."""
    if hasattr(sh, "batch_update"):
        return await sh.batch_update(body)
    return await asyncio.to_thread(sh.ss.batch_update, body)


async def _open_by_key_with_failover(agc: Any, sheet_id: str) -> Any:
    """Open spreadsheet with primary async client, failing over to backup/primary SA on PermissionError/429."""
    try:
        return await agc.open_by_key(sheet_id)
    except Exception as primary_err:
        try:
            from common.pipeline_engine import get_gspread_client, get_gspread_client_backup
            for getter in (get_gspread_client_backup, get_gspread_client):
                mgr = await getter()
                if mgr:
                    alt_agc = await mgr.authorize()
                    if alt_agc is not agc:
                        return await alt_agc.open_by_key(sheet_id)
        except Exception:
            pass
        raise primary_err


def _clean_ticket_dom(raw_dom: Any) -> str:
    d = _clean(raw_dom).lower()
    d = d.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0].strip()
    if d.startswith("www."):
        d = d[4:]
    return d


_TICKET_MAP_CACHE: Dict[str, Any] = {"ts": 0.0, "map": {}}
_TICKET_MAP_CACHE_TTL_SECONDS = 300.0


async def fetch_ticket_ids_map(
    agc: Any,
    extra_domains_sheet_id: str = "",
    secondary_ticket_sheet_id: str = "",
) -> Dict[str, str]:
    """Fetch {domain_lower: ticket_id} across TS1 and TS2 DB (preferring blank Col Q) with 5-min TTL cache."""
    now_mono = time.monotonic()
    if _TICKET_MAP_CACHE["map"] and (now_mono - _TICKET_MAP_CACHE["ts"]) < _TICKET_MAP_CACHE_TTL_SECONDS:
        return dict(_TICKET_MAP_CACHE["map"])
    extra_sid = (
        extra_domains_sheet_id
        or resolve_sheet_env("EXTRA_DOMAINS_SHEET_ID", EXTRA_DOMAINS_SHEET_ID, _INITIAL_EXTRA_DOMAINS_SHEET_ID)
    ).strip()
    sec_sid = (
        secondary_ticket_sheet_id
        or resolve_sheet_env("SECONDARY_TICKET_SHEET_ID", SECONDARY_TICKET_SHEET_ID, _INITIAL_SECONDARY_TICKET_SHEET_ID)
    ).strip()
    sec_gid = int(os.getenv("SECONDARY_TICKET_GID", str(SECONDARY_TICKET_GID)) or SECONDARY_TICKET_GID)
    sheet_ids = []
    for sid in (extra_sid, sec_sid):
        if sid and sid not in sheet_ids:
            sheet_ids.append(sid)
    if not sheet_ids:
        return {}

    agc = await _ensure_agc(agc)
    ticket_map: Dict[str, str] = {}
    ticket_is_open: Dict[str, bool] = {}

    for sid in sheet_ids:
        try:
            sh = await _open_by_key_with_failover(agc, sid)
            ws = None
            if sec_sid and sid == sec_sid and hasattr(sh, "get_worksheet_by_id"):
                try:
                    ws = await sh.get_worksheet_by_id(sec_gid)
                except Exception:
                    try:
                        ws = await sh.worksheet("DB")
                    except Exception:
                        ws = None
            if ws is None:
                ws = await sh.get_worksheet(0)
            rows = await _ws_get_all_values(ws)
            for row in rows[1:]:
                if len(row) < 3:
                    continue
                ticket_id = _clean(row[0])
                domain = _clean_ticket_dom(row[2])
                col_q = _clean(row[16]) if len(row) > 16 else ""
                is_open = not col_q
                if domain and ticket_id:
                    prev_open = ticket_is_open.get(domain)
                    if domain not in ticket_map or (is_open and not prev_open) or (is_open == prev_open):
                        ticket_map[domain] = ticket_id
                        ticket_is_open[domain] = is_open
        except Exception as err:
            logging.debug(f"IE Router: ticket map fetch skipped for {sid}: {err}")
    if ticket_map:
        _TICKET_MAP_CACHE["ts"] = time.monotonic()
        _TICKET_MAP_CACHE["map"] = dict(ticket_map)
    return ticket_map


def _to_int_safe(val: Any) -> int:
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return 0


async def _load_roster_entries(
    agc: Any,
    roster_sheet_id: str = "",
    *,
    include_out: bool = False,
    require_capability: bool = True,
) -> Tuple[Any, Any, List[Dict[str, Any]]]:
    """Load IE Roster rows with parsed hyperlinks, capabilities, manager mapping, and L:M counts."""
    target_roster_id = _resolve_roster_sheet_id(roster_sheet_id)
    if not target_roster_id:
        return None, None, []
    agc = await _ensure_agc(agc)
    sh = await _open_by_key_with_failover(agc, target_roster_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    rows = await _ws_get_all_values(ws)
    manager_emails = extract_manager_emails_from_roster_rows(rows)
    meta = await _fetch_sheet_metadata(
        sh,
        {
            "ranges": f"{IE_ROSTER_TAB_NAME}!O2:O{max(len(rows), 2)}",
            "includeGridData": True,
            "fields": "sheets.data.rowData.values(formattedValue,hyperlink)",
        },
    )
    o_cells = meta["sheets"][0]["data"][0].get("rowData", [])
    entries: List[Dict[str, Any]] = []
    for i, row in enumerate(rows[1:]):
        idx = i + 2
        if len(row) < 5:
            continue
        name = _clean(row[0])
        email = _clean(row[1])
        availability = _clean(row[2]).lower()
        escalation_availability = _clean(row[17] if len(row) > 17 else "").lower()
        can_curation = _clean(row[3]).lower() == "yes"
        can_company = _clean(row[4]).lower() == "yes"
        mgr_email = _parse_first_manager_email(row[16] if len(row) > 16 else "")
        o_cell = o_cells[i].get("values", [{}])[0] if i < len(o_cells) else {}
        sheet_link = _clean(o_cell.get("hyperlink")) or (_clean(row[14]) if len(row) > 14 else "")
        sheet_id = _extract_sheet_id(sheet_link)
        if not name or not sheet_id:
            continue
        if not include_out and availability != "in":
            continue
        if require_capability and not (can_curation or can_company):
            continue
        entries.append({
            "row_number": idx,
            "name": name,
            "email": email,
            "availability": availability,
            "escalation_availability": escalation_availability,
            "can_curation": can_curation,
            "can_company": can_company,
            "manager_email": mgr_email,
            "is_manager": email.lower() in manager_emails,
            "assigned_count": _to_int_safe(row[11] if len(row) > 11 else 0),
            "completed_count": _to_int_safe(row[12] if len(row) > 12 else 0),
            "sheet_id": sheet_id,
        })
    return sh, ws, entries


async def load_available_ies(agc: Any, roster_sheet_id: str = "") -> List[Dict[str, Any]]:
    """Load IEs marked 'In' in Col C for normal batches; managers with Col R == 'In' receive escalations only."""
    _, _, ies = await _load_roster_entries(agc, roster_sheet_id=roster_sheet_id, include_out=False)
    return [
        e for e in ies
        if not (e.get("is_manager") and e.get("escalation_availability") == "in")
    ]


async def increment_ie_roster_counts(
    agc: Any,
    assigned_delta_by_row: Dict[int, int],
    completed_delta_by_row: Optional[Dict[int, int]] = None,
    roster_sheet_id: str = "",
    absolute_counts_by_row: Optional[Dict[int, Tuple[int, int]]] = None,
) -> None:
    """
    Update Col L (#Domains - Assigned) and Col M (#Domains - Completed) on Roster.
    When `absolute_counts_by_row` provides exact live (assigned, completed) counts computed
    from an IE Console sheet, prefer those ground-truth values over relative deltas.
    """
    completed_delta_by_row = completed_delta_by_row or {}
    absolute_counts_by_row = absolute_counts_by_row or {}
    target_rows = (
        set(assigned_delta_by_row.keys())
        | set(completed_delta_by_row.keys())
        | set(absolute_counts_by_row.keys())
    )
    target_roster_id = _resolve_roster_sheet_id(roster_sheet_id)
    if not target_rows or not target_roster_id:
        return

    agc = await _ensure_agc(agc)
    sh = await agc.open_by_key(target_roster_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    all_rows = await _ws_get_all_values(ws)

    def _to_int(val: Any) -> int:
        try:
            return int(str(val).strip())
        except (ValueError, TypeError):
            return 0

    updates = []
    for r_num in sorted(target_rows):
        if r_num in absolute_counts_by_row:
            new_assigned, new_completed = absolute_counts_by_row[r_num]
        else:
            row = all_rows[r_num - 1] if r_num - 1 < len(all_rows) else []
            cur_assigned = _to_int(row[11] if len(row) > 11 else 0)
            cur_completed = _to_int(row[12] if len(row) > 12 else 0)
            new_assigned = cur_assigned + assigned_delta_by_row.get(r_num, 0)
            new_completed = cur_completed + completed_delta_by_row.get(r_num, 0)
        updates.append({"range": f"L{r_num}:M{r_num}", "values": [[int(new_assigned), int(new_completed)]]})

    if updates:
        await ws.batch_update(updates, value_input_option="USER_ENTERED")


def _count_sheet_totals_from_rows(rows: List[List[Any]]) -> Tuple[int, int]:
    """Count total domain rows and completed rows directly from Console sheet rows[2:]."""
    assigned = 0
    completed = 0
    for row in rows[2:]:
        domain = _clean(row[1]) if len(row) > 1 else ""
        if not domain:
            continue
        assigned += 1
        clear_time = _clean(row[5]) if len(row) > 5 else ""
        col_w = _clean(row[22]).lower() if len(row) > 22 else ""
        if clear_time or col_w in ("done", "escalated", "reject"):
            completed += 1
    return assigned, completed


def _normalize_history_date_token(raw_val: Any) -> str:
    s = _clean(raw_val)
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y", "%d/%b/%Y", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(s[:16].strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", s) else s


async def should_pause_ie_monitor_for_midnight_reset(
    agc: Any,
    now_dt: Optional[datetime.datetime] = None,
    roster_sheet_id: str = "",
) -> bool:
    """
    Pause IE clear-time/dispatch automation right before midnight (23:58-23:59 IST)
    and during 00:00-00:59 IST until Master_Manager.gs logs yesterday's row in
    'IE - Assignment History' (confirming daily sheet clear + Roster L:M reset finished).
    """
    now_ist = now_dt.astimezone(IST) if now_dt is not None else datetime.datetime.now(IST)
    if now_ist.hour == 23 and now_ist.minute >= 58:
        return True
    if now_ist.hour != 0:
        return False

    target_roster_id = _resolve_roster_sheet_id(roster_sheet_id)
    if not target_roster_id:
        return False
    yesterday_iso = (now_ist - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        agc = await _ensure_agc(agc)
        sh = await _open_by_key_with_failover(agc, target_roster_id)
        try:
            hist_ws = await sh.worksheet(IE_HISTORY_TAB_NAME)
        except Exception:
            if hasattr(sh, "get_worksheet_by_id"):
                hist_ws = await sh.get_worksheet_by_id(IE_HISTORY_GID)
            else:
                raise
        hist_rows = await _ws_get_all_values(hist_ws)
        seen_dates = {_normalize_history_date_token(r[0]) for r in hist_rows[1:] if r and _clean(r[0])}
        return yesterday_iso not in seen_dates
    except Exception as err:
        logging.warning(f"IE Monitor Midnight Guard: Could not check {IE_HISTORY_TAB_NAME}: {err}")
        return now_ist.minute < 45


async def _are_roster_rows_still_in(
    agc: Any,
    row_numbers: Iterable[int],
    roster_sheet_id: str = "",
) -> bool:
    """Re-verify target IE Roster Col C == 'In' right before appending to prevent shift-end race."""
    nums = sorted({int(n) for n in row_numbers if int(n) >= 2})
    target_roster_id = _resolve_roster_sheet_id(roster_sheet_id)
    if not nums or not target_roster_id:
        return True
    try:
        agc = await _ensure_agc(agc)
        sh = await agc.open_by_key(target_roster_id)
        ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
        rows = await _ws_get_all_values(ws)
    except Exception:
        return True
    if not rows or len(rows[0]) < 3:
        return True
    hdr_b = _clean(rows[0][1]).lower()
    hdr_c = _clean(rows[0][2]).lower()
    if not ("avail" in hdr_c or "mail" in hdr_b):
        return True
    for r_num in nums:
        if r_num - 1 >= len(rows):
            return False
        avail = _clean(rows[r_num - 1][2] if len(rows[r_num - 1]) > 2 else "").lower()
        if avail != "in":
            return False
    return True


def _count_pending_from_rows(rows: List[List[Any]], status_col_idx: int) -> int:
    """Count rows in an already-fetched Console table where work is still pending (Col W != Done)."""
    pending = 0
    for row in rows[2:]:  # Rows 1-2 are headers
        domain = _clean(row[1]) if len(row) > 1 else ""
        if not domain:
            continue
        col_w = _clean(row[22]).lower() if len(row) > 22 else ""
        if col_w in ("done", "escalated", "reject"):
            continue
        status = _clean(row[status_col_idx]).lower() if len(row) > status_col_idx else ""
        if status and status not in ("done", "not required"):
            pending += 1
    return pending


async def get_pending_count(ws: Any, status_col_idx: int) -> int:
    """Count rows in Console tab where the given status column (0-based) is not 'Done'."""
    return _count_pending_from_rows(await _ws_get_all_values(ws), status_col_idx)


def _sanitize_ie_email(val: Any) -> str:
    s = _clean(val)
    sl = s.lower()
    if not s or "@" not in sl or "[email" in sl or sl.startswith("[") or "protected]" in sl:
        return ""
    if "." not in sl.split("@", 1)[1]:
        return ""
    return s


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

    # When Main Console Col U (Feed Verification) == "No", keep generated SD/LD as-is
    # while flagging Industry & Feed as needing manual curation (not showing rejected AI values).
    feed_rejected = _clean(domain_record.get("feed_verification")).lower().startswith("no")
    ind_name = "" if feed_rejected else domain_record.get("industry_name")
    ind_id = "" if feed_rejected else domain_record.get("industry_funnel_id")
    feed_name = "" if feed_rejected else domain_record.get("feed_name")
    feed_id = "" if feed_rejected else domain_record.get("feed_id")

    curation_fields = [
        _cell(domain_record.get("sd"), True),
        _cell(domain_record.get("ld"), True),
        _cell(ind_name, True),
        _cell(ind_id, True),
        _cell(feed_name, True),
        _cell(feed_id, True),
    ]
    company_fields = [
        _cell(domain_record.get("company_name"), False),
        _cell(domain_record.get("fy"), False),
        _cell(domain_record.get("logo"), False),
        _cell(domain_record.get("address"), False),
        _cell(domain_record.get("linkedin"), False),
        _cell(domain_record.get("social_media"), False),
        _cell(_sanitize_ie_email(domain_record.get("email")), False),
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
        STATUS_PENDING,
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
    if "both" in curation_type or "curation" in curation_type:
        return True
    cf_ok = _clean(rec.get("cf_if")).lower() in ("yes", "done")
    pf_ok = _clean(rec.get("if_pf")).lower() in ("yes", "done")
    if _clean(rec.get("feed_verification")).lower().startswith("no") and not (cf_ok and pf_ok):
        return True
    if "company" in curation_type:
        return False
    return any(not _clean(rec.get(k)) for k in ("sd", "ld", "industry_name", "industry_funnel_id", "feed_name", "feed_id"))


def _record_needs_company(rec: Dict[str, Any]) -> bool:
    curation_type = _clean(rec.get("curation_type")).lower()
    if "both" in curation_type or "company" in curation_type:
        return True
    if "curation" in curation_type:
        return False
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
    on_sheet_assigned: Optional[Callable[[Dict[str, Dict[str, str]]], Awaitable[None]]] = None,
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
        return {"assigned_curation": 0, "assigned_company": 0, "assigned_domains": [], "assigned_details": {}}

    eligible_curation: List[Dict[str, Any]] = []
    eligible_company: List[Dict[str, Any]] = []
    ws_cache: Dict[str, Any] = {}
    ws_rows_by_sid: Dict[str, List[List[Any]]] = {}
    existing_domains_by_sid: Dict[str, set] = {}

    alt_agc = None
    is_real_agc = type(agc).__name__ == "AsyncioGspreadClient"
    if is_real_agc:
        try:
            from common.pipeline_engine import get_gspread_client_backup
            b_mgr = await get_gspread_client_backup()
            if b_mgr is not None:
                alt_agc = await b_mgr.authorize()
        except Exception:
            alt_agc = None

    for idx_ie, ie in enumerate(ies):
        sid = ie["sheet_id"]
        client_for_ie = alt_agc if (alt_agc is not None and idx_ie % 2 == 1) else agc
        try:
            if sid not in ws_cache:
                try:
                    sh = await _open_by_key_with_failover(client_for_ie, sid)
                except Exception:
                    if client_for_ie is not agc:
                        sh = await _open_by_key_with_failover(agc, sid)
                    else:
                        raise
                ws = await sh.worksheet(IE_CONSOLE_TAB_NAME)
                ws_cache[sid] = ws
                ws_rows = await _ws_get_all_values(ws)
                ws_rows_by_sid[sid] = ws_rows
                existing_domains_by_sid[sid] = {
                    _clean(r[1]).lower() for r in ws_rows[2:] if len(r) > 1 and _clean(r[1])
                }
                orphan_rows = sum(
                    1
                    for r in ws_rows[2:]
                    if not (len(r) > 1 and _clean(r[1])) and any(_clean(c) for c in r)
                )
                if orphan_rows:
                    logging.warning(
                        f"IE Router: Console for {ie['name']} ({sid}) has {orphan_rows} non-empty row(s) missing Col B Domain."
                    )
            else:
                ws_rows = ws_rows_by_sid.get(sid) or await _ws_get_all_values(ws_cache[sid])
                ws_rows_by_sid[sid] = ws_rows
            if ie["can_curation"] and _count_pending_from_rows(ws_rows, 20) == 0:
                eligible_curation.append(ie)
            if ie["can_company"] and _count_pending_from_rows(ws_rows, 21) == 0:
                eligible_company.append(ie)
        except Exception as err:
            logging.warning(f"IE Router: Could not inspect Console for {ie['name']} ({sid}): {err}")

    # Hydrate missing Ticket IDs before dispatching to IEs
    if any(not _clean(d.get("ticket_id")) for d in pending_domains):
        try:
            tmap = await fetch_ticket_ids_map(agc)
            for d in pending_domains:
                if not _clean(d.get("ticket_id")):
                    dk = _clean_ticket_dom(d.get("domain"))
                    if dk in tmap:
                        d["ticket_id"] = tmap[dk]
        except Exception:
            pass

    curation_domains = [
        d for d in pending_domains
        if _record_needs_curation(d) and not _clean(d.get("existing_curation_sheet"))
    ]
    company_domains = [
        d for d in pending_domains
        if _record_needs_company(d)
        and not _clean(d.get("existing_company_sheet"))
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
            entry = appended_by_sid.setdefault(sid, {}).setdefault(
                dk, {"ie_row": ie["row_number"], "ie_name": ie["name"], "record": d, "cur": False, "comp": False}
            )
            entry["cur"] = True
            entry["cur_ie"] = ie

    for ie in eligible_company:
        sid = ie["sheet_id"]
        seen_in_ie = existing_domains_by_sid.get(sid, set())
        for d in company_plan.get(ie["name"], []):
            dk = _clean(d.get("domain")).lower()
            if not dk or dk in seen_in_ie:
                continue
            entry = appended_by_sid.setdefault(sid, {}).setdefault(
                dk, {"ie_row": ie["row_number"], "ie_name": ie["name"], "record": d, "cur": False, "comp": False}
            )
            entry["comp"] = True
            entry["comp_ie"] = ie

    assigned_details: Dict[str, Dict[str, str]] = {}
    for sid, dom_map in appended_by_sid.items():
        if not dom_map:
            continue
        target_ie_rows = {info["ie_row"] for info in dom_map.values()}
        if not await _are_roster_rows_still_in(agc, target_ie_rows):
            logging.warning(
                f"IE Router: Skipping append to {sid} (row(s) {sorted(target_ie_rows)} transitioned Out before write)."
            )
            continue
        ws = ws_cache[sid]
        rows_to_append = []
        batch_details: Dict[str, Dict[str, str]] = {}
        batch_delta_by_row: Dict[int, int] = {}
        for dk, info in dom_map.items():
            rows_to_append.append(
                build_ie_console_row(
                    info["record"],
                    assigned_curation=info["cur"],
                    assigned_company=info["comp"],
                    assigned_time=assigned_time,
                )
            )
            det = assigned_details.setdefault(dk, {"curation": "", "company": ""})
            b_det = batch_details.setdefault(dk, {"curation": "", "company": ""})
            if info["cur"]:
                total_curation += 1
                c_ie = info.get("cur_ie") or {}
                c_sid = c_ie.get("sheet_id", sid)
                c_name = str(c_ie.get("name") or info.get("ie_name") or c_sid).replace('"', "'")
                c_link = f'=HYPERLINK("https://docs.google.com/spreadsheets/d/{c_sid}/edit", "{c_name}")'
                det["curation"] = c_link
                b_det["curation"] = c_link
            if info["comp"]:
                total_company += 1
                p_ie = info.get("comp_ie") or {}
                p_sid = p_ie.get("sheet_id", sid)
                p_name = str(p_ie.get("name") or info.get("ie_name") or p_sid).replace('"', "'")
                p_link = f'=HYPERLINK("https://docs.google.com/spreadsheets/d/{p_sid}/edit", "{p_name}")'
                det["company"] = p_link
                b_det["company"] = p_link
            assigned_domains_set.add(dk)
            ie_row_num = info["ie_row"]
            batch_delta_by_row[ie_row_num] = batch_delta_by_row.get(ie_row_num, 0) + 1
        if rows_to_append:
            await append_rows_anchored(
                ws, rows_to_append, table_range="A1:W2", value_input_option="USER_ENTERED"
            )
            if on_sheet_assigned is not None and batch_details:
                await on_sheet_assigned(batch_details)
            if batch_delta_by_row:
                base_asg, base_cmp = _count_sheet_totals_from_rows(ws_rows_by_sid.get(sid, []))
                abs_counts = {
                    r_num: (base_asg + len(rows_to_append), base_cmp)
                    for r_num in batch_delta_by_row
                }
                try:
                    await increment_ie_roster_counts(
                        agc,
                        batch_delta_by_row,
                        absolute_counts_by_row=abs_counts,
                    )
                except Exception as roster_err:
                    logging.warning(
                        f"IE Router: Failed to increment Roster counts for row(s) {sorted(batch_delta_by_row)}: {roster_err}"
                    )

    return {
        "assigned_curation": total_curation,
        "assigned_company": total_company,
        "assigned_domains": sorted(assigned_domains_set),
        "assigned_details": assigned_details,
    }


def _build_sheet_hyperlink(sheet_id: str, display_name: str) -> str:
    safe_name = str(display_name or sheet_id).replace('"', "'")
    return f'=HYPERLINK("https://docs.google.com/spreadsheets/d/{sheet_id}/edit", "{safe_name}")'


async def _apply_escalations_to_managers(
    agc: Any,
    ws_by_sid: Dict[str, Any],
    pending_escalations: List[Tuple[int, str, Any, int, List[Any], Dict[str, Any]]],
    now_ist: str,
    main_sheet_id: str = "",
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[int, int], Dict[int, int], int]:
    """Forward 'Escalated' IE rows to their 'In' manager sheets (uncapped) and update Main AM/AN links."""
    updates_by_sid: Dict[str, List[Dict[str, Any]]] = {}
    assigned_delta_by_row: Dict[int, int] = {}
    completed_delta_by_row: Dict[int, int] = {}
    cleared_count = 0
    if not pending_escalations:
        return updates_by_sid, assigned_delta_by_row, completed_delta_by_row, cleared_count

    mgr_rows_cache: Dict[str, List[List[Any]]] = {}
    main_link_updates: Dict[str, Dict[str, str]] = {}

    for ie_idx, ie_sid, _ws_ie, ie_rnum, ie_row, mgr_entry in pending_escalations:
        mgr_sid = mgr_entry["sheet_id"]
        mgr_row_num = mgr_entry["row_number"]
        mgr_name = mgr_entry["name"]
        try:
            if mgr_sid not in ws_by_sid:
                sh_mgr = await _open_by_key_with_failover(agc, mgr_sid)
                ws_by_sid[mgr_sid] = await sh_mgr.worksheet(IE_CONSOLE_TAB_NAME)
            ws_mgr = ws_by_sid[mgr_sid]
            if mgr_sid not in mgr_rows_cache:
                mgr_rows_cache[mgr_sid] = await _ws_get_all_values(ws_mgr)
        except Exception as err:
            logging.warning(f"IE Escalation: Could not open manager sheet {mgr_name} ({mgr_sid}): {err}")
            continue

        padded_ie = (["" if v is None else str(v) for v in ie_row] + [""] * 23)[:23]
        dom = _clean(padded_ie[1])
        dkey = dom.lower()
        if not dkey:
            continue

        active_doms = {
            _clean(r[1]).lower()
            for r in mgr_rows_cache[mgr_sid][2:]
            if len(r) > 1 and _clean(r[1]) and not _clean(r[5] if len(r) > 5 else "")
        }
        mgr_new_row = list(padded_ie)
        mgr_new_row[4] = now_ist
        mgr_new_row[5] = ""
        mgr_new_row[22] = STATUS_PENDING

        if dkey not in active_doms:
            await append_rows_anchored(
                ws_mgr, [mgr_new_row], table_range="A1:W2", value_input_option="USER_ENTERED"
            )
            mgr_rows_cache[mgr_sid].append(mgr_new_row)
            assigned_delta_by_row[mgr_row_num] = assigned_delta_by_row.get(mgr_row_num, 0) + 1

        updates_by_sid.setdefault(ie_sid, []).append({"range": f"F{ie_rnum}", "values": [[now_ist]]})
        completed_delta_by_row[ie_idx] = completed_delta_by_row.get(ie_idx, 0) + 1
        cleared_count += 1

        mgr_link = _build_sheet_hyperlink(mgr_sid, mgr_name)
        u_own = _clean(padded_ie[20]).lower() != "not required"
        v_own = _clean(padded_ie[21]).lower() != "not required"
        link_det = main_link_updates.setdefault(dkey, {"am": "", "an": ""})
        if u_own:
            link_det["am"] = mgr_link
        if v_own or not u_own:
            link_det["an"] = mgr_link if v_own else link_det["an"]

    if main_link_updates:
        target_main = main_sheet_id or os.getenv("SHEET1_ID", "").strip()
        if target_main:
            sh_main = await _open_by_key_with_failover(agc, target_main)
            ws_main = await sh_main.worksheet(MAIN_CONSOLE_TAB_NAME)
            main_rows = await _ws_get_all_values(ws_main)
            m_batch: List[Dict[str, Any]] = []
            for r_i, mr in enumerate(main_rows[2:], start=3):
                dk = _clean(mr[1] if len(mr) > 1 else "").lower()
                det = main_link_updates.get(dk)
                if not det:
                    continue
                if det["am"]:
                    m_batch.append({"range": f"AM{r_i}", "values": [[det["am"]]]})
                if det["an"]:
                    m_batch.append({"range": f"AN{r_i}", "values": [[det["an"]]]})
            if m_batch:
                await ws_main.batch_update(m_batch, value_input_option="USER_ENTERED")

    return updates_by_sid, assigned_delta_by_row, completed_delta_by_row, cleared_count


REJECT_TAG_REMOVAL_HASHTAG = "bu_OR_tagremoval"
REJECT_SNOOZE_DAYS = "30"
TAG_REMOVAL_HISTORY_STATUS = "Rejecting"


def format_tag_history_dates(
    added_dt: Optional[datetime.datetime] = None,
    snooze_days: int = 30,
) -> Tuple[str, str]:
    """Return `(Tag Added on, Tag to be removed on)` formatted as `17 Dec 2026` in IST."""
    if added_dt is None:
        dt_ist = datetime.datetime.now(IST)
    elif added_dt.tzinfo is not None:
        dt_ist = added_dt.astimezone(IST)
    else:
        dt_ist = added_dt.replace(tzinfo=IST)
    remove_dt = dt_ist + datetime.timedelta(days=snooze_days)
    return dt_ist.strftime("%d %b %Y"), remove_dt.strftime("%d %b %Y")


def _merge_hashtag_cell(existing_val: Any, new_tag: str) -> str:
    """Append `new_tag` to a comma-separated Col Z hashtag string without duplicates."""
    raw = _clean(existing_val)
    if not raw or raw.lower() in ("no", "none", "-"):
        return new_tag
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if any(p.lower() == new_tag.lower() for p in parts):
        return ", ".join(parts)
    parts.append(new_tag)
    return ", ".join(parts)


async def _record_tag_removal_history_rows(
    agc: Any,
    rows_to_record: List[List[str]],
    *,
    sheet_id: str = "",
    tab_name: str = "",
) -> int:
    """Append newly tagged OR Engine rejections to Tracker (non-fatal on sheet errors)."""
    target_id = _resolve_tag_history_sheet_id(sheet_id)
    if not target_id or not rows_to_record:
        return 0
    target_tab = _resolve_tag_history_tab_name(tab_name)
    try:
        agc = await _ensure_agc(agc)
        sh = await _open_by_key_with_failover(agc, target_id)
        ws = await sh.worksheet(target_tab)
        existing_rows = await _ws_get_all_values(ws)
        existing_domains = {
            _clean(r[0]).lower()
            for r in existing_rows[1:]
            if r and _clean(r[0])
        }
        to_append: List[List[str]] = []
        for row in rows_to_record:
            dk = _clean(row[0] if row else "").lower()
            if not dk or dk in existing_domains:
                continue
            existing_domains.add(dk)
            to_append.append([_clean(c) for c in row[:5]])
        if not to_append:
            return 0
        await append_rows_anchored(
            ws,
            to_append,
            table_range="A1:E1",
            value_input_option="USER_ENTERED",
        )
        logging.info(f"Tag Removal History: Appended {len(to_append)} row(s) to '{target_tab}'.")
        return len(to_append)
    except Exception as hist_err:
        err_str = str(hist_err)
        if "429" in err_str or "RATE_LIMIT_EXCEEDED" in err_str:
            try:
                await asyncio.sleep(15.0)
                sh = await _open_by_key_with_failover(agc, target_id)
                ws = await sh.worksheet(target_tab)
                await append_rows_anchored(
                    ws,
                    to_append,
                    table_range="A1:E1",
                    value_input_option="USER_ENTERED",
                )
                logging.info(f"Tag Removal History (retry): Appended {len(to_append)} row(s) to '{target_tab}'.")
                return len(to_append)
            except Exception as retry_err:
                logging.warning(f"Tag Removal History retry write failed ({target_id}/{target_tab}): {retry_err}")
                return 0
        logging.warning(f"Tag Removal History write failed ({target_id}/{target_tab}): {hist_err}")
        return 0


async def _sync_rejected_ie_rows_to_main_sheet(
    agc: Any,
    rejected_items: Iterable[Any],
    now_ist: str,
    main_sheet_id: str = "",
) -> int:
    """
    Mark manager-rejected domains as Col AJ='Rejected' (preserving Col AK:AN audit
    history), stamp Col F, add hashtag 'bu_OR_tagremoval' on Tracxn (and Col Z),
    snooze them in Tracxn for 30 days with any manager Col X comment, and log them
    to the Tag Removal History tracker sheet.
    Accepts domain strings or full IE Console row sequences.
    """
    rejected_meta: Dict[str, Dict[str, str]] = {}
    for item in rejected_items or []:
        if isinstance(item, (list, tuple)):
            dom = _clean(item[1] if len(item) > 1 else "").lower()
            dp_id = _clean(item[2] if len(item) > 2 else "")
            comment = _clean(item[IE_IDX_FUNNEL_COMMENTS] if len(item) > IE_IDX_FUNNEL_COMMENTS else "")
        else:
            dom = _clean(item).lower()
            dp_id = ""
            comment = ""
        if dom:
            rejected_meta[dom] = {"dp_id": dp_id, "comment": comment}

    target_main = main_sheet_id or os.getenv("SHEET1_ID", "").strip()
    if not rejected_meta or not target_main:
        return 0
    sh_main = await _open_by_key_with_failover(agc, target_main)
    ws_main = await sh_main.worksheet(MAIN_CONSOLE_TAB_NAME)
    main_rows = await _ws_get_all_values(ws_main)
    updates: List[Dict[str, Any]] = []
    reject_targets: List[Tuple[int, str, str, str, str]] = []
    cnt = 0
    for r_i, mr in enumerate(main_rows[2:], start=3):
        dk = _clean(mr[1] if len(mr) > 1 else "").lower()
        if not dk or dk not in rejected_meta:
            continue
        meta = rejected_meta[dk]
        prof_id = _clean(mr[2] if len(mr) > 2 else "") or meta["dp_id"]
        comment_text = meta["comment"] or f"Rejected by Manager ({REJECT_SNOOZE_DAYS}-day snooze)"
        existing_z = _clean(mr[25] if len(mr) > 25 else "")
        reject_targets.append((r_i, dk, prof_id, comment_text, existing_z))
        updates.append({"range": f"AJ{r_i}", "values": [["Rejected"]]})
        if not _clean(mr[5] if len(mr) > 5 else ""):
            updates.append({"range": f"F{r_i}", "values": [[now_ist]]})
        cnt += 1

    history_rows_to_record: List[List[str]] = []
    write_apis_enabled = os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true"
    if write_apis_enabled and reject_targets:
        import aiohttp
        from common.pipeline_engine import (
            TRACXN_CLIENT,
            TRACXN_KEY_MANAGER,
            WriteAPI_Domain_Funnel_async,
            ensure_domain_hashtags_with_retry,
        )

        cf_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if TRACXN_CLIENT else "5dc559138787070a80be21ba"
        tok = ""
        if TRACXN_CLIENT is not None and hasattr(TRACXN_CLIENT, "_acquire_token"):
            tok = await TRACXN_CLIENT._acquire_token()
        elif TRACXN_KEY_MANAGER is not None and hasattr(TRACXN_KEY_MANAGER, "acquire"):
            tok = await TRACXN_KEY_MANAGER.acquire()

        added_str, remove_str = format_tag_history_dates(snooze_days=int(REJECT_SNOOZE_DAYS))

        async with aiohttp.ClientSession() as http_sess:
            for r_i, dk, prof_id, comment_text, existing_z in reject_targets:
                if prof_id:
                    try:
                        s_res = await WriteAPI_Domain_Funnel_async(
                            prof_id, cf_fid, None, None, cf_fid, "SNOOZED", comment_text, tok, session=http_sess, snooze_days=REJECT_SNOOZE_DAYS
                        )
                        logging.info(f"IE Reject Snooze ({REJECT_SNOOZE_DAYS}d) for {dk} ({prof_id}): {s_res} | comment={comment_text!r}")
                    except Exception as snz_err:
                        logging.warning(f"IE Reject Snooze error for {dk} ({prof_id}): {snz_err}")
                try:
                    tag_res = await ensure_domain_hashtags_with_retry(
                        dk,
                        REJECT_TAG_REMOVAL_HASHTAG,
                        token=tok,
                        session=http_sess,
                        domain_profile_id=prof_id,
                    )
                    logging.info(f"IE Reject Hashtag '{REJECT_TAG_REMOVAL_HASHTAG}' for {dk} ({prof_id}): {tag_res}")
                    if str(tag_res).strip().upper() in ("YES", "TRUE"):
                        merged_z = _merge_hashtag_cell(existing_z, REJECT_TAG_REMOVAL_HASHTAG)
                        updates.append({"range": f"Z{r_i}", "values": [[merged_z]]})
                        history_rows_to_record.append([
                            dk,
                            prof_id,
                            added_str,
                            remove_str,
                            TAG_REMOVAL_HISTORY_STATUS,
                        ])
                except Exception as tag_err:
                    logging.warning(f"IE Reject Hashtag error for {dk} ({prof_id}): {tag_err}")

    if updates:
        await ws_main.batch_update(updates, value_input_option="USER_ENTERED")
    if history_rows_to_record:
        await _record_tag_removal_history_rows(agc, history_rows_to_record)
    return cnt


async def sync_ie_clear_times(
    agc: Any,
    roster_sheet_id: str = "",
) -> int:
    """
    Sync completed ('Done'), escalated ('Escalated'), and rejected ('Reject') IE rows:
    - 'Done': validate & sync to Main Console, then stamp Col F (IST) and increment Col M.
    - 'Escalated': forward to direct manager (Col Q -> Col B) only when manager Col C is 'In'
      (bypassing 20 cap), update Main AM/AN, stamp IE Col F, increment IE Col M & manager Col L.
    - 'Reject' (manager sheets only): mark Main AJ='Rejected', clear AK:AN, stamp Col F & Col M.
    """
    agc = await _ensure_agc(agc)
    _, _, all_roster = await _load_roster_entries(
        agc, roster_sheet_id=roster_sheet_id, include_out=True, require_capability=False
    )
    roster_by_email: Dict[str, Dict[str, Any]] = {
        e["email"].lower(): e for e in all_roster if e.get("email")
    }
    now_ist = get_ist_now_str()
    cleared_total = 0
    assigned_delta_by_row: Dict[int, int] = {}
    completed_delta_by_row: Dict[int, int] = {}
    pending_done_items: List[Tuple[int, str, Any, int, List[Any], bool, bool]] = []
    pending_escalations: List[Tuple[int, str, Any, int, List[Any], Dict[str, Any]]] = []
    pending_rejections: List[Tuple[int, str, Any, int, str]] = []
    ws_by_sid: Dict[str, Any] = {}
    sh_by_sid: Dict[str, Any] = {}
    updates_by_sid: Dict[str, List[Dict[str, Any]]] = {}
    fill_reqs_by_sid: Dict[str, List[Dict[str, Any]]] = {}

    for entry in all_roster:
        idx = entry["row_number"]
        avail = entry["availability"]
        esc_avail = entry.get("escalation_availability", "")
        if avail and avail != "in" and esc_avail != "in" and entry["assigned_count"] <= entry["completed_count"]:
            continue
        sid = entry["sheet_id"]
        if not sid:
            continue
        try:
            target = await _open_by_key_with_failover(agc, sid)
            ws = await target.worksheet(IE_CONSOLE_TAB_NAME)
            sh_by_sid[sid] = target
            ws_by_sid[sid] = ws
            rows = await _ws_get_all_values(ws)
            for r_num, row in enumerate(rows[2:], 3):
                domain = _clean(row[1]) if len(row) > 1 else ""
                clear_time = _clean(row[5]) if len(row) > 5 else ""
                col_u = _clean(row[20]).lower() if len(row) > 20 else ""
                col_v = _clean(row[21]).lower() if len(row) > 21 else ""
                col_w = _clean(row[22]).lower() if len(row) > 22 else ""
                if not domain or clear_time:
                    continue

                if col_w == "escalated":
                    needs_cur = col_u != "not required"
                    needs_comp = col_v != "not required"
                    eligible_mgrs = [
                        m for m in all_roster
                        if m.get("is_manager")
                        and m.get("sheet_id")
                        and (m.get("escalation_availability") == "in" or m.get("availability") == "in")
                        and (
                            (needs_cur and needs_comp and (m.get("can_curation") or m.get("can_company")))
                            or (needs_cur and not needs_comp and m.get("can_curation"))
                            or (needs_comp and not needs_cur and m.get("can_company"))
                            or (not needs_cur and not needs_comp and (m.get("can_curation") or m.get("can_company")))
                        )
                    ]
                    if needs_cur and needs_comp:
                        both_mgrs = [m for m in eligible_mgrs if m.get("can_curation") and m.get("can_company")]
                        if both_mgrs:
                            eligible_mgrs = both_mgrs
                    if eligible_mgrs:
                        esc_rr_idx = len(pending_escalations) % len(eligible_mgrs)
                        mgr_entry = eligible_mgrs[esc_rr_idx]
                        pending_escalations.append((idx, sid, ws, r_num, row, mgr_entry))
                    continue

                if col_w == "reject":
                    if entry.get("is_manager"):
                        pending_rejections.append((idx, sid, ws, r_num, row))
                    else:
                        logging.warning(f"IE Sync: Ignoring unauthorized 'Reject' on non-manager sheet {entry['name']} ({sid}) row {r_num}.")
                    continue

                is_done = (col_w == "done") or (
                    not col_w
                    and col_u in ("done", "not required")
                    and col_v in ("done", "not required")
                    and ("done" in (col_u, col_v))
                )
                if is_done:
                    w_done = (col_w == "done")
                    cur_done = (col_u == "done") or (w_done and col_u != "not required")
                    comp_done = (col_v == "done") or (w_done and col_v != "not required")
                    pending_done_items.append((idx, sid, ws, r_num, row, cur_done, comp_done))
        except Exception as err:
            log_fn = logging.debug if (avail and avail != "in") else logging.warning
            log_fn(f"IE Clear Time Sync: Error on row {idx} ({sid}): {type(err).__name__}: {err!r}")

    if pending_done_items:
        validation_out: Dict[str, Tuple[bool, bool]] = {}
        ie_added_cols_out: Dict[str, List[int]] = {}
        sync_kwargs: Dict[str, Any] = {"validation_out": validation_out}
        _sync_params = inspect.signature(sync_completed_ie_rows_to_main_sheet).parameters.values()
        if "ie_added_cols_out" in inspect.signature(sync_completed_ie_rows_to_main_sheet).parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in _sync_params
        ):
            sync_kwargs["ie_added_cols_out"] = ie_added_cols_out
        await sync_completed_ie_rows_to_main_sheet(
            agc,
            [item[4] for item in pending_done_items],
            **sync_kwargs,
        )
        for idx, sid, ws_ie, r_num, row, cur_done, comp_done in pending_done_items:
            dkey = _clean(row[1]).lower()
            cur_ok, comp_ok = validation_out.get(dkey, (True, True))
            row_passed = (not cur_done or cur_ok) and (not comp_done or comp_ok)
            if row_passed:
                updates_by_sid.setdefault(sid, []).append({"range": f"F{r_num}", "values": [[now_ist]]})
                cleared_total += 1
                completed_delta_by_row[idx] = completed_delta_by_row.get(idx, 0) + 1
                added_cols = ie_added_cols_out.get(dkey, [])
                ws_sheet_id = getattr(ws_ie, "id", None)
                if added_cols and ws_sheet_id is not None:
                    fill_reqs_by_sid.setdefault(sid, []).extend(
                        build_ie_added_fill_requests(int(ws_sheet_id), r_num, added_cols)
                    )
            else:
                updates_by_sid.setdefault(sid, []).append({"range": f"W{r_num}", "values": [[STATUS_PENDING]]})
                logging.info(
                    f"IE Sync: Resetting Col W to '{STATUS_PENDING}' for {dkey} (row {r_num}, sheet {sid}) due to missing required data."
                )

    if pending_escalations:
        esc_upd, esc_assigned, esc_completed, esc_cleared = await _apply_escalations_to_managers(
            agc, ws_by_sid, pending_escalations, now_ist
        )
        for esid, upds in esc_upd.items():
            updates_by_sid.setdefault(esid, []).extend(upds)
        for rn, dv in esc_assigned.items():
            assigned_delta_by_row[rn] = assigned_delta_by_row.get(rn, 0) + dv
        for rn, dv in esc_completed.items():
            completed_delta_by_row[rn] = completed_delta_by_row.get(rn, 0) + dv
        cleared_total += esc_cleared

    if pending_rejections:
        await _sync_rejected_ie_rows_to_main_sheet(
            agc, [item[4] for item in pending_rejections], now_ist
        )
        for idx, sid, _ws, r_num, _dom in pending_rejections:
            updates_by_sid.setdefault(sid, []).append({"range": f"F{r_num}", "values": [[now_ist]]})
            completed_delta_by_row[idx] = completed_delta_by_row.get(idx, 0) + 1
            cleared_total += 1

    for sid, upd_list in updates_by_sid.items():
        if upd_list and sid in ws_by_sid:
            await ws_by_sid[sid].batch_update(upd_list, value_input_option="USER_ENTERED")

    for sid, fill_reqs in fill_reqs_by_sid.items():
        sh = sh_by_sid.get(sid)
        if fill_reqs and sh is not None and (hasattr(sh, "batch_update") or hasattr(sh, "ss")):
            try:
                await _book_batch_update(sh, {"requests": fill_reqs})
            except Exception as fill_err:
                logging.warning(f"IE Sync: #fefefe fill mark warning for {sid}: {fill_err}")

    if assigned_delta_by_row or completed_delta_by_row:
        await increment_ie_roster_counts(
            agc,
            assigned_delta_by_row,
            completed_delta_by_row=completed_delta_by_row,
            roster_sheet_id=roster_sheet_id,
        )

    return cleared_total


def _detect_ie_added_cols(
    orig_m_row: List[str],
    *,
    cur_done: bool,
    comp_done: bool,
    sd_v: str,
    ld_v: str,
    if_name: str,
    if_id: str,
    feed_name: str,
    feed_id: str,
    cdp_vals: List[str],
) -> List[int]:
    """Identify 0-based IE Console data-point column indices added/updated by the IE."""
    added: List[int] = []
    if cur_done:
        orig_feed_rejected = _clean(orig_m_row[20]).lower().startswith("no")
        if sd_v and sd_v != _clean(orig_m_row[12]):
            added.append(IE_IDX_SD)
        if ld_v and ld_v != _clean(orig_m_row[13]):
            added.append(IE_IDX_LD)
        if (if_name or if_id) and (
            orig_feed_rejected
            or (if_name and if_name != _clean(orig_m_row[15]))
            or (if_id and if_id != _clean(orig_m_row[16]))
        ):
            added.append(IE_IDX_INDUSTRY_NAME)
        if (feed_name or feed_id) and (
            orig_feed_rejected
            or (feed_name and feed_name != _clean(orig_m_row[18]))
            or (feed_id and feed_id != _clean(orig_m_row[19]))
        ):
            added.append(IE_IDX_FEED_NAME)

    if comp_done:
        for idx_off, val_c in enumerate(cdp_vals[:8]):
            if not val_c:
                continue
            orig_val = (
                _clean(_sanitize_ie_email(orig_m_row[33]))
                if idx_off == 6
                else _clean(orig_m_row[27 + idx_off])
            )
            if val_c != orig_val:
                added.append(12 + idx_off)
    return sorted(set(added))


async def sync_completed_ie_rows_to_main_sheet(
    agc: Any,
    completed_rows: List[List[str]],
    main_sheet_id: str = "",
    validation_out: Optional[Dict[str, Tuple[bool, bool]]] = None,
    ie_added_cols_out: Optional[Dict[str, List[int]]] = None,
) -> int:
    """
    Sync completed IE Console rows back to the main Console sheet and execute
    downstream Tracxn actions:
    - Curation done (Col U == 'done'): sync M, N, P, Q, S, T; run downstream
      CF->IF / IF->PF / Hashtags Write APIs when enabled; mark X, Y, Z, AA.
    - Company Data Points done (Col V == 'done'): sync AB..AI (Company Name..Phone);
      run CPT Write API (status='PUBLISHED' only if X, Y, Z, AA are all done).
    - Also runs CPT Publish Write API when Curation finishes after automated CDP
      already succeeded and X, Y, Z, AA become complete.
    """
    target_sheet_id = main_sheet_id or os.getenv("SHEET1_ID", "").strip()
    if not completed_rows or not target_sheet_id:
        return 0

    agc = await _ensure_agc(agc)
    sh = await _open_by_key_with_failover(agc, target_sheet_id)
    ws = await sh.worksheet(MAIN_CONSOLE_TAB_NAME)
    main_rows = await _ws_get_all_values(ws)

    domain_to_row: Dict[str, Tuple[int, List[str]]] = {}
    for r_idx, m_row in enumerate(main_rows[2:], 3):
        dom = (m_row[1] if len(m_row) > 1 else "").strip().lower()
        if dom:
            domain_to_row[dom] = (r_idx, m_row)

    updates: List[Dict[str, Any]] = []
    newly_published_records: List[Dict[str, str]] = []
    synced_count = 0
    write_apis_enabled = os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true"

    from common.cpt_extractor import (
        _DEFAULT_VALIDATE_RW,
        _default_open_railway_worksheet,
        _open_railway_worksheet,
        _validate_and_enrich_linkedin_via_railway,
        compute_cdp_needs_manual,
        execute_cpt_write_api,
        format_ie_address_and_phone,
        validate_and_enrich_cdp_row,
    )
    import common.cpt_extractor as _cpt_mod
    import aiohttp

    rw_live_ok = (
        type(agc).__name__ == "AsyncioGspreadClient"
        or _cpt_mod._open_railway_worksheet is not _default_open_railway_worksheet
        or _cpt_mod._validate_and_enrich_linkedin_via_railway is not _DEFAULT_VALIDATE_RW
    )
    http_sess: Optional[aiohttp.ClientSession] = (
        aiohttp.ClientSession() if (write_apis_enabled or rw_live_ok) else None
    )
    rw_sess: Optional[aiohttp.ClientSession] = http_sess if rw_live_ok else None
    try:
        for ie_row in completed_rows:
            dom = (ie_row[1] if len(ie_row) > 1 else "").strip().lower()
            if not dom or dom not in domain_to_row:
                continue
            m_rnum, raw_m_row = domain_to_row[dom]
            m_row = (list(raw_m_row) + [""] * 41)[:41]
            if _clean(m_row[35]).lower() == "rejected":
                continue
            orig_m_row = list(m_row)
            u_val = _clean(ie_row[20] if len(ie_row) > 20 else "").lower()
            v_val = _clean(ie_row[21] if len(ie_row) > 21 else "").lower()
            w_done = (_clean(ie_row[22] if len(ie_row) > 22 else "").lower() == "done")
            cur_done = (u_val == "done") or (w_done and u_val != "not required")
            comp_done = (v_val == "done") or (w_done and v_val != "not required")

            def _ie_val(col_i: int) -> str:
                raw_v = _clean(ie_row[col_i] if len(ie_row) > col_i else "")
                return "" if raw_v.lower() in ("manual - pending", "do not update") else raw_v

            sd_v = _ie_val(6) if cur_done else ""
            ld_v = _ie_val(7) if cur_done else ""
            if_name = _ie_val(8) if cur_done else ""
            if_id = _ie_val(9) if cur_done else ""
            feed_name = _ie_val(10) if cur_done else ""
            feed_id = _ie_val(11) if cur_done else ""
            cdp_vals = [_ie_val(c) for c in range(12, 20)] if comp_done else []

            if ie_added_cols_out is not None:
                ie_added_cols_out[dom] = _detect_ie_added_cols(
                    orig_m_row,
                    cur_done=cur_done,
                    comp_done=comp_done,
                    sd_v=sd_v,
                    ld_v=ld_v,
                    if_name=if_name,
                    if_id=if_id,
                    feed_name=feed_name,
                    feed_id=feed_id,
                    cdp_vals=cdp_vals,
                )

            if cur_done:
                if sd_v or ld_v:
                    m_row[12] = sd_v or m_row[12]
                    m_row[13] = ld_v or m_row[13]
                    updates.append({"range": f"M{m_rnum}:N{m_rnum}", "values": [[m_row[12], m_row[13]]]})
                if if_name or if_id:
                    m_row[15] = if_name or m_row[15]
                    m_row[16] = if_id or m_row[16]
                    updates.append({"range": f"P{m_rnum}:Q{m_rnum}", "values": [[m_row[15], m_row[16]]]})
                if feed_name or feed_id:
                    m_row[18] = feed_name or m_row[18]
                    m_row[19] = feed_id or m_row[19]
                    updates.append({"range": f"S{m_rnum}:T{m_rnum}", "values": [[m_row[18], m_row[19]]]})
                if (
                    _clean(m_row[12])
                    and _clean(m_row[13])
                    and (_clean(m_row[15]) or _clean(m_row[16]))
                    and (_clean(m_row[18]) or _clean(m_row[19]))
                ) and (_clean(m_row[20]).lower().startswith("no") or not _clean(m_row[20])):
                    m_row[20] = "Yes (Manual)"
                    updates.append({"range": f"U{m_rnum}", "values": [["Yes (Manual)"]]})

                if if_name and not if_id:
                    try:
                        from common.industry_funnel_map import resolve_industry_funnel
                        res_n, res_id = resolve_industry_funnel(if_name)
                        if res_id:
                            if_id = res_id
                            m_row[15] = if_name or res_n
                            m_row[16] = if_id
                            updates.append({"range": f"P{m_rnum}:Q{m_rnum}", "values": [[m_row[15], m_row[16]]]})
                    except Exception:
                        pass

                # Trigger CF->IF, IF->PF, and Hashtags Write APIs on newly curated row when enabled
                if write_apis_enabled and http_sess is not None and _clean(m_row[2]) and _clean(m_row[16]):
                    try:
                        from common.pipeline_engine import (
                            Return_Funnel_FeedWise,
                            TRACXN_CLIENT,
                            TRACXN_KEY_MANAGER,
                            WriteAPI_Domain_Funnel_async,
                            _is_virtual_domain_profile,
                            _lookup_feed_mapping_row,
                            sync_post_movement_hashtags_async,
                        )
                        from common.industry_funnel_map import resolve_industry_funnel

                        tok = await TRACXN_CLIENT._acquire_token() if TRACXN_CLIENT else (await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else "")
                        cf_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if TRACXN_CLIENT else "5dc559138787070a80be21ba"
                        prof_id = _clean(m_row[2])
                        ind_fid = _clean(m_row[16])
                        pf_id = _clean(m_row[22])
                        if _clean(m_row[17]) or _clean(m_row[18]):
                            try:
                                fm = Return_Funnel_FeedWise(None)
                                matched_fm = _lookup_feed_mapping_row(
                                    _clean(m_row[15]),
                                    _clean(m_row[18]) or _clean(m_row[17]),
                                    fm.get("FeedNumFunnelMap", {}),
                                    fm.get("FeedNameFunnelMap", {}),
                                )
                                if matched_fm:
                                    # Always canonicalize Col T (Feed ID) to the Theme ID (matched_fm[3])
                                    # so a Publishing Funnel ID (5dc586...) pasted by an IE never blocks tdpId generation
                                    if len(matched_fm) > 3 and matched_fm[3]:
                                        canon_fid = str(matched_fm[3]).strip()
                                        if canon_fid and _clean(m_row[19]) != canon_fid:
                                            m_row[19] = canon_fid
                                            updates.append({"range": f"T{m_rnum}", "values": [[m_row[19]]]})
                                    if not pf_id and len(matched_fm) > 6 and matched_fm[6]:
                                        m_row[21] = m_row[21] or str(matched_fm[5] or "").strip()
                                        m_row[22] = str(matched_fm[6]).strip()
                                        pf_id = m_row[22]
                                        updates.append({"range": f"V{m_rnum}:W{m_rnum}", "values": [[m_row[21], m_row[22]]]})
                            except Exception:
                                pass
                        if not pf_id and _clean(m_row[21]):
                            pf_name_r, pf_id_r = resolve_industry_funnel(_clean(m_row[21]))
                            if pf_id_r:
                                m_row[21] = m_row[21] or pf_name_r
                                m_row[22] = pf_id_r
                                pf_id = pf_id_r
                                updates.append({"range": f"V{m_rnum}:W{m_rnum}", "values": [[m_row[21], m_row[22]]]})

                        sync_comment = _ie_val(IE_IDX_FUNNEL_COMMENTS) or "IE Curation Sync"
                        is_vd_ie = await _is_virtual_domain_profile(dom, prof_id, session=http_sess, token=tok)
                        if _clean(m_row[23]).lower() != "yes" and ind_fid:
                            if is_vd_ie:
                                m_row[23] = "Yes"
                            else:
                                cf_res = await WriteAPI_Domain_Funnel_async(prof_id, cf_fid, "", "", ind_fid, "MOVED_OUT", sync_comment, tok, session=http_sess)
                                m_row[23] = "Yes" if cf_res in ("TRUE", "DONE") else "No"
                        if _clean(m_row[23]).lower() == "yes" and prof_id and _clean(m_row[19]) and TRACXN_CLIENT is not None and hasattr(TRACXN_CLIENT, "associate_feed_to_company"):
                            try:
                                await TRACXN_CLIENT.associate_feed_to_company(http_sess, prof_id, _clean(m_row[19]), token=tok)
                            except Exception as _fa_err:
                                logging.warning(f"IE Sync: feed association error for {dom}: {_fa_err}")
                        if _clean(m_row[24]).lower() != "yes" and ind_fid and pf_id:
                            if is_vd_ie:
                                m_row[24] = "Yes"
                            else:
                                pf_res = await WriteAPI_Domain_Funnel_async(prof_id, ind_fid, None, None, pf_id, "MOVED_OUT", sync_comment, tok, session=http_sess, is_pf_move=True)
                                m_row[24] = "Yes" if pf_res in ("TRUE", "DONE") else "No"

                        t_if, t_pf, t_disc, _ = await sync_post_movement_hashtags_async(
                            dom,
                            "DONE" if _clean(m_row[23]).lower() == "yes" else _clean(m_row[23]),
                            "DONE" if _clean(m_row[24]).lower() == "yes" else _clean(m_row[24]),
                            "",
                            "",
                            _clean(m_row[25]),
                            industry_funnel_id=ind_fid,
                            output_data_if=_clean(m_row[15]),
                            token=tok,
                            session=http_sess,
                            is_moved=(_clean(m_row[23]).lower() == "yes" or _clean(m_row[24]).lower() == "yes"),
                            domain_profile_id=prof_id,
                        )
                        tags_str = ", ".join(t for t in (t_if, t_pf, t_disc) if t and t.upper() != "FAILED") or _clean(m_row[25])
                        m_row[25] = tags_str
                        eligible_now = (
                            _clean(m_row[23]).lower() == "yes"
                            and _clean(m_row[24]).lower() == "yes"
                            and bool(_clean(m_row[25]))
                            and bool(pf_id)
                        )
                        m_row[26] = "Yes" if eligible_now else "No"
                        updates.append({"range": f"X{m_rnum}:AA{m_rnum}", "values": [[m_row[23], m_row[24], m_row[25], m_row[26]]]})
                    except Exception as api_err:
                        logging.warning(f"IE Sync: post-curation movement error for {dom}: {api_err}")

            if comp_done:
                if any(cdp_vals):
                    for idx_off, val_c in enumerate(cdp_vals):
                        if val_c:
                            m_row[27 + idx_off] = val_c
                    if _clean(m_row[30]) or _clean(m_row[34]):
                        fmt_addr, fmt_phone = await format_ie_address_and_phone(
                            http_sess,
                            domain=dom,
                            address=_clean(m_row[30]),
                            phone=_clean(m_row[34]),
                        )
                        if fmt_addr:
                            m_row[30] = fmt_addr
                        if _clean(m_row[34]):
                            m_row[34] = fmt_phone
                    updates.append({"range": f"AB{m_rnum}:AI{m_rnum}", "values": [m_row[27:35]]})

            x_done = _clean(m_row[23]).lower() in ("yes", "done")
            y_done = _clean(m_row[24]).lower() in ("yes", "done")
            z_done = bool(_clean(m_row[25]))
            aa_done = _clean(m_row[26]).lower() == "yes"
            movements_complete = x_done and y_done and z_done and aa_done

            merged_cdp = {
                "company_name": m_row[27],
                "fy": m_row[28],
                "logo": m_row[29],
                "address": m_row[30],
                "linkedin": m_row[31],
                "social_media": m_row[32],
                "email": m_row[33],
                "phone": m_row[34],
                "sd": _clean(m_row[12]),
                "ld": _clean(m_row[13]),
            }
            if not comp_done and _clean(m_row[31]) and "linkedin.com/company/" in _clean(m_row[31]).lower():
                rw_st, rw_updated = await validate_and_enrich_cdp_row(
                    rw_sess, dom, merged_cdp, clear_on_mismatch=True
                )
                if rw_st in ("MATCH", "MISMATCH"):
                    cdp_keys_8 = ("company_name", "fy", "logo", "address", "linkedin", "social_media", "email", "phone")
                    for k_i, k_n in enumerate(cdp_keys_8):
                        merged_cdp[k_n] = rw_updated.get(k_n, "")
                        m_row[27 + k_i] = merged_cdp[k_n]
                    updates.append({"range": f"AB{m_rnum}:AI{m_rnum}", "values": [m_row[27:35]]})
            is_manual_cdp_case = bool(comp_done or _clean(m_row[39]))
            cdp_complete = not compute_cdp_needs_manual(
                merged_cdp, min_secondary=1 if is_manual_cdp_case else 2
            )
            # Curation-assigned IE only adds SD/LD/Industry/Feed data; Tracxn movements execute on Main Console
            curation_data_complete = bool(
                _clean(m_row[12])
                and _clean(m_row[13])
                and (_clean(m_row[15]) or _clean(m_row[16]))
                and (_clean(m_row[18]) or _clean(m_row[19]))
            )

            cpt_write_verified = False
            cpt_status_note = ""
            from common.ss_handoff import is_feed_type_c
            is_type_c_direct = is_feed_type_c(_clean(m_row[19]), _clean(m_row[18]))
            direct_pub_flag = bool(movements_complete and cdp_complete and is_type_c_direct)
            if write_apis_enabled and http_sess is not None and _clean(m_row[2]) and (comp_done or (movements_complete and cdp_complete)):
                try:
                    tags_list = [t.strip() for t in m_row[25].split(",") if t.strip()]
                    cpt_out = await execute_cpt_write_api(
                        session=http_sess,
                        domain=dom,
                        domain_profile_id=_clean(m_row[2]),
                        cdp_data=merged_cdp,
                        publish_eligible=direct_pub_flag,
                        hashtags=tags_list or None,
                    )
                    cpt_status_note = str(cpt_out.get("status") or "")
                    cpt_write_verified = bool(cpt_out.get("ok")) and cpt_status_note in ("UPDATED", "PUBLISHED", "ALREADY_PUBLISHED")
                    if cpt_write_verified and movements_complete and cdp_complete:
                        if cpt_status_note == "ALREADY_PUBLISHED":
                            m_row[35] = "ALREADY_PUBLISHED"
                        elif is_type_c_direct or _clean(m_row[35]).lower() == "published":
                            m_row[35] = "Published"
                        else:
                            m_row[35] = "Ready to Pub"
                    elif not cpt_write_verified:
                        logging.warning(f"IE Sync: CPT write non-OK for {dom}: {cpt_out}")
                except Exception as cpt_err:
                    cpt_status_note = f"ERROR: {cpt_err}"
                    logging.warning(f"IE Sync: CPT write error for {dom}: {cpt_err}")

            if validation_out is not None:
                cdp_gate_ok = cdp_complete and (cpt_write_verified if movements_complete else True)
                validation_out[dom] = (curation_data_complete, cdp_gate_ok)

            # Direct Publish for Type C; Ready-to-Pub gate for Type A/B (preserve AK:AN & never overwrite Rejected)
            if movements_complete and cdp_complete and cpt_write_verified:
                if _clean(m_row[35]).lower() != "rejected":
                    if cpt_status_note == "ALREADY_PUBLISHED":
                        updates.append({"range": f"AJ{m_rnum}", "values": [["ALREADY_PUBLISHED"]]})
                        if not _clean(m_row[5]):
                            updates.append({"range": f"F{m_rnum}", "values": [[get_ist_now_str()]]})
                    elif is_type_c_direct or _clean(m_row[35]).lower() == "published":
                        updates.append({"range": f"AJ{m_rnum}", "values": [["Published"]]})
                        if not _clean(m_row[5]):
                            updates.append({"range": f"F{m_rnum}", "values": [[get_ist_now_str()]]})
                    else:
                        updates.append({"range": f"AJ{m_rnum}", "values": [["Ready to Pub"]]})
                newly_published_records.append({
                    "ticket_id": _clean(m_row[0]),
                    "domain": _clean(m_row[1]) or dom,
                    "domain_profile_id": _clean(m_row[2]),
                    "sd": _clean(m_row[12]),
                    "ld": _clean(m_row[13]),
                    "feed": _clean(m_row[18]),
                    "feed_id": _clean(m_row[19]),
                })
            elif movements_complete and cdp_complete and not cpt_write_verified:
                if cpt_status_note:
                    updates.append({"range": f"AJ{m_rnum}", "values": [[cpt_status_note[:80]]]})
            elif cur_done and not cdp_complete:
                updates.append({"range": f"AK{m_rnum}", "values": [["Company Data Points"]]})
                if not _clean(m_row[39]):
                    updates.append({"range": f"AL{m_rnum}", "values": [["Yes"]]})
                if movements_complete:
                    newly_published_records.append({
                        "ticket_id": _clean(m_row[0]),
                        "domain": _clean(m_row[1]) or dom,
                        "domain_profile_id": _clean(m_row[2]),
                        "sd": _clean(m_row[12]),
                        "ld": _clean(m_row[13]),
                        "feed": _clean(m_row[18]),
                        "feed_id": _clean(m_row[19]),
                    })
            elif comp_done and not movements_complete:
                updates.append({"range": f"AK{m_rnum}", "values": [["Curation"]]})
                if not _clean(m_row[38]):
                    updates.append({"range": f"AL{m_rnum}", "values": [["Yes"]]})

            synced_count += 1
    finally:
        if http_sess is not None:
            await http_sess.close()

    if updates:
        await ws.batch_update(updates, value_input_option="USER_ENTERED")

    if newly_published_records:
        try:
            from common.ss_handoff import push_published_domains_to_ss
            await push_published_domains_to_ss(newly_published_records, agc=agc)
        except Exception as ss_err:
            logging.warning(f"IE Sync: SS handoff push error: {ss_err}")

    return synced_count


_IE_DISPATCH_LOCK = asyncio.Lock()


async def dispatch_pending_ie_from_main_sheet(
    agc: Any,
    main_sheet_id: str = "",
    start_row: int = 3,
) -> Dict[str, Any]:
    """
    Scan Main Console (`Col AL == 'Yes'`) and dispatch eligible domains to available
    ('In') IEs, writing `['Assigned', curation_link, company_link]` to `AL..AN`.
    """
    target_sheet_id = (
        main_sheet_id
        or os.getenv("SHEET1_ID", "").strip()
    )
    if not target_sheet_id:
        return {"assigned_curation": 0, "assigned_company": 0, "assigned_domains": [], "assigned_details": {}}

    async with _IE_DISPATCH_LOCK:
        agc = await _ensure_agc(agc)
        sh = await _open_by_key_with_failover(agc, target_sheet_id)
        ws = await sh.worksheet(MAIN_CONSOLE_TAB_NAME)
        all_rows = await _ws_get_all_values(ws)

        # Self-healing 5-min sweep: push any Published Console rows not yet in Other ODs (deduplicated)
        try:
            from common.ss_handoff import extract_published_records_from_main_rows, push_published_domains_to_ss
            pub_recs = extract_published_records_from_main_rows(all_rows[max(start_row - 1, 0):])
            if pub_recs:
                await push_published_domains_to_ss(pub_recs, agc=agc)
        except Exception as ss_err:
            logging.warning(f"IE Dispatch Monitor: SS handoff sweep error: {ss_err}")

        curation_candidates: List[Dict[str, str]] = []
        rec_by_domain: Dict[str, Dict[str, str]] = {}
        row_meta_by_domain: Dict[str, Dict[str, Any]] = {}
        pre_updates: List[Dict[str, Any]] = []
        pre_published_records: List[Dict[str, str]] = []
        write_apis_enabled = os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true"

        import aiohttp
        import common.cpt_extractor as _cpt_mod

        rw_live_ok = (
            type(agc).__name__ == "AsyncioGspreadClient"
            or _cpt_mod._open_railway_worksheet is not _cpt_mod._default_open_railway_worksheet
            or _cpt_mod._validate_and_enrich_linkedin_via_railway is not _cpt_mod._DEFAULT_VALIDATE_RW
        )
        rw_http_sess: Optional[aiohttp.ClientSession] = (
            aiohttp.ClientSession() if (rw_live_ok or write_apis_enabled) else None
        )
        rw_sess: Optional[aiohttp.ClientSession] = rw_http_sess if rw_live_ok else None
        try:
            for idx, row in enumerate(all_rows[max(start_row - 1, 0):], start=start_row):
                if not row or len(row) <= 1 or not _clean(row[1]):
                    continue
                manual_flag = _clean(row[37] if len(row) > 37 else "").upper()
                pub_st = _clean(row[35] if len(row) > 35 else "").lower()
                if manual_flag != "YES" or pub_st in ("published", "already_published", "ready to pub", "rejected", "same_as"):
                    continue
                dom = _clean(row[1])
                dkey = dom.lower()
                existing_am = _clean(row[38] if len(row) > 38 else "")
                existing_an = _clean(row[39] if len(row) > 39 else "")
                rec = {
                    "ticket_id": _clean(row[0]),
                    "domain": dom,
                    "domain_profile_id": _clean(row[2] if len(row) > 2 else ""),
                    "platform_link": _clean(row[3] if len(row) > 3 else ""),
                    "sd": _clean(row[12] if len(row) > 12 else ""),
                    "ld": _clean(row[13] if len(row) > 13 else ""),
                    "industry_name": _clean(row[15] if len(row) > 15 else ""),
                    "industry_funnel_id": _clean(row[16] if len(row) > 16 else ""),
                    "feed_name": _clean(row[18] if len(row) > 18 else ""),
                    "feed_id": _clean(row[19] if len(row) > 19 else ""),
                    "feed_verification": _clean(row[20] if len(row) > 20 else ""),
                    "cf_if": _clean(row[23] if len(row) > 23 else ""),
                    "if_pf": _clean(row[24] if len(row) > 24 else ""),
                    "eligible_for_cpt": _clean(row[26] if len(row) > 26 else ""),
                    "company_name": _clean(row[27] if len(row) > 27 else ""),
                    "fy": _clean(row[28] if len(row) > 28 else ""),
                    "logo": _clean(row[29] if len(row) > 29 else ""),
                    "address": _clean(row[30] if len(row) > 30 else ""),
                    "linkedin": _clean(row[31] if len(row) > 31 else ""),
                    "social_media": _clean(row[32] if len(row) > 32 else ""),
                    "email": _clean(row[33] if len(row) > 33 else ""),
                    "phone": _clean(row[34] if len(row) > 34 else ""),
                    "curation_type": _clean(row[36] if len(row) > 36 else ""),
                    "existing_curation_sheet": existing_am,
                    "existing_company_sheet": existing_an,
                }

                # Guard pre-d730110/unvalidated automated LinkedIn rows before IE dispatch
                if not existing_an and rec["linkedin"] and "linkedin.com/company/" in rec["linkedin"].lower():
                    rw_st, rw_updated = await _cpt_mod.validate_and_enrich_cdp_row(
                        rw_sess, dom, rec, clear_on_mismatch=True
                    )
                    if rw_st in ("MATCH", "MISMATCH"):
                        cdp_keys_8 = ("company_name", "fy", "logo", "address", "linkedin", "social_media", "email", "phone")
                        changed = any(rec[k] != rw_updated.get(k, "") for k in cdp_keys_8)
                        for k in cdp_keys_8:
                            rec[k] = rw_updated.get(k, "")
                        cdp_complete_now = not _cpt_mod.compute_cdp_needs_manual(rec)
                        old_ak_low = _clean(rec.get("curation_type")).lower()
                        x_done = _clean(row[23] if len(row) > 23 else "").lower() in ("yes", "done")
                        y_done = _clean(row[24] if len(row) > 24 else "").lower() in ("yes", "done")
                        z_str = _clean(row[25] if len(row) > 25 else "")
                        z_done = bool(z_str) and z_str.lower() not in ("no", "none", "failed")
                        aa_done = _clean(row[26] if len(row) > 26 else "").lower() == "yes"
                        movements_ok = x_done and y_done and z_done and aa_done
                        cur_needs_now = (
                            "both" in old_ak_low
                            or "curation" in old_ak_low
                            or _clean(rec.get("feed_verification")).lower().startswith("no")
                            or any(not _clean(rec.get(k)) for k in ("sd", "ld", "industry_name", "industry_funnel_id", "feed_name", "feed_id"))
                        )

                        if rw_st == "MATCH" and cdp_complete_now and movements_ok and write_apis_enabled and rw_http_sess is not None and rec["domain_profile_id"]:
                            from common.ss_handoff import is_feed_type_c
                            is_tc_rw = is_feed_type_c(rec.get("feed_id", ""), rec.get("feed_name", ""))
                            tags_list = [t.strip() for t in z_str.split(",") if t.strip()]
                            cpt_out = await _cpt_mod.execute_cpt_write_api(
                                session=rw_http_sess,
                                domain=dom,
                                domain_profile_id=rec["domain_profile_id"],
                                cdp_data=rec,
                                publish_eligible=is_tc_rw,
                                hashtags=tags_list or None,
                            )
                            cpt_status_note = str(cpt_out.get("status") or "")
                            if cpt_out.get("ok") and cpt_status_note in ("UPDATED", "PUBLISHED", "ALREADY_PUBLISHED"):
                                pre_updates.append({"range": f"AB{idx}:AI{idx}", "values": [[rec[k] for k in cdp_keys_8]]})
                                aj_new = "ALREADY_PUBLISHED" if cpt_status_note == "ALREADY_PUBLISHED" else ("Published" if is_tc_rw else "Ready to Pub")
                                pre_updates.append({"range": f"AJ{idx}", "values": [[aj_new]]})
                                if (is_tc_rw or cpt_status_note == "ALREADY_PUBLISHED") and not _clean(row[5] if len(row) > 5 else ""):
                                    pre_updates.append({"range": f"F{idx}", "values": [[get_ist_now_str()]]})
                                pre_published_records.append({
                                    "ticket_id": rec["ticket_id"],
                                    "domain": dom,
                                    "domain_profile_id": rec["domain_profile_id"],
                                    "sd": rec["sd"],
                                    "ld": rec["ld"],
                                    "feed": rec["feed_name"],
                                    "feed_id": rec["feed_id"],
                                })
                                continue

                        new_ak = (
                            "Both" if (cur_needs_now and not cdp_complete_now)
                            else (
                                "Curation" if cur_needs_now
                                else ("Company Data Points" if (not cdp_complete_now or movements_ok) else (rec["curation_type"] or "Curation"))
                            )
                        )
                        if changed or new_ak != rec["curation_type"]:
                            rec["curation_type"] = new_ak
                            pre_updates.append({"range": f"AB{idx}:AI{idx}", "values": [[rec[k] for k in cdp_keys_8]]})
                            if new_ak != _clean(row[36] if len(row) > 36 else ""):
                                pre_updates.append({"range": f"AK{idx}", "values": [[new_ak]]})

                rec_by_domain[dkey] = rec
                row_meta_by_domain[dkey] = {"row_number": idx, "am": existing_am, "an": existing_an}
                curation_candidates.append(rec)

            if pre_updates:
                await ws.batch_update(pre_updates, value_input_option="USER_ENTERED")
            if pre_published_records:
                try:
                    from common.ss_handoff import push_published_domains_to_ss
                    await push_published_domains_to_ss(pre_published_records, agc=agc)
                except Exception as ss_err:
                    logging.warning(f"IE Dispatch Guard: SS handoff push error: {ss_err}")
        finally:
            if rw_http_sess is not None:
                await rw_http_sess.close()

        if not curation_candidates:
            return {"assigned_curation": 0, "assigned_company": 0, "assigned_domains": [], "assigned_details": {}}

        flushed_domains: set = set()

        async def _flush_batch_to_main(batch_details: Dict[str, Dict[str, str]]) -> None:
            updates: List[Dict[str, Any]] = []
            for adom, det in (batch_details or {}).items():
                dkey = str(adom).strip().lower()
                meta = row_meta_by_domain.get(dkey)
                rec = rec_by_domain.get(dkey)
                if not meta or not rec:
                    continue
                new_am = _clean(det.get("curation")) or meta["am"]
                new_an = _clean(det.get("company")) or meta["an"]
                meta["am"] = new_am
                meta["an"] = new_an
                needs_cur = _record_needs_curation(rec)
                needs_comp = _record_needs_company(rec)
                all_assigned = (not needs_cur or bool(new_am)) and (not needs_comp or bool(new_an))
                new_al = "Assigned" if all_assigned else "Yes"
                rnum = meta["row_number"]
                updates.append({
                    "range": f"AL{rnum}:AN{rnum}",
                    "values": [[new_al, new_am, new_an]],
                })
                flushed_domains.add(dkey)
            if updates:
                await ws.batch_update(updates, value_input_option="USER_ENTERED")

        dispatch_res = await dispatch_manual_curation_batches(
            agc, curation_candidates, on_sheet_assigned=_flush_batch_to_main
        )
        assigned_details = dispatch_res.get("assigned_details", {}) if isinstance(dispatch_res, dict) else {}
        remaining_details = {
            dk: det for dk, det in (assigned_details or {}).items()
            if str(dk).strip().lower() not in flushed_domains
        }
        if remaining_details:
            await _flush_batch_to_main(remaining_details)
        return dispatch_res


async def cleanup_unexhausted_feed_rejections_from_ie_sheets(
    agc: Any,
    target_domains: Iterable[str],
    *,
    extra_curation_sheet_ids: Optional[Iterable[str]] = None,
    extra_curation_names: Optional[Iterable[str]] = None,
    roster_sheet_id: str = "",
) -> Dict[str, Any]:
    """
    Remove unstarted pending Curation rows for unexhausted Feed Verification ('No*') domains
    from assigned IE Curation sheets and recount Roster Col L:M. Preserves any Done rows.
    """
    target_doms = {_clean(d).lower() for d in (target_domains or []) if _clean(d)}
    if not target_doms:
        return {"removed_domains": set(), "already_curated_done": set(), "roster_updates": 0}

    extra_sids = {_extract_sheet_id(s) or _clean(s) for s in (extra_curation_sheet_ids or []) if _clean(s)}
    extra_names = {_clean(n).lower() for n in (extra_curation_names or []) if _clean(n)}
    agc = await _ensure_agc(agc)
    _, ws_roster, entries = await _load_roster_entries(agc, roster_sheet_id=roster_sheet_id, include_out=True)

    curation_entries = [
        e for e in entries
        if e["can_curation"]
        and (
            e["assigned_count"] > 0
            or e["availability"] == "in"
            or e["sheet_id"] in extra_sids
            or e["name"].lower() in extra_names
        )
    ]

    removed_domains: set = set()
    already_curated_done: set = set()
    roster_updates: List[Dict[str, Any]] = []
    seen_sids: set = set()

    for entry in curation_entries:
        sid = entry["sheet_id"]
        if not sid or sid in seen_sids:
            continue
        seen_sids.add(sid)
        try:
            sh_ie = await _open_by_key_with_failover(agc, sid)
            ws_ie = await sh_ie.worksheet(IE_CONSOLE_TAB_NAME)
            ie_rows = await _ws_get_all_values(ws_ie)
        except Exception as err:
            logging.warning(f"IE Feed Retry Cleanup: Could not read {entry['name']} ({sid}): {err}")
            continue

        del_indices: List[int] = []
        del_index_set: set = set()
        for r_idx, ir in enumerate(ie_rows[2:], start=2):
            dom = _clean(ir[1] if len(ir) > 1 else "").lower()
            if not dom or dom not in target_doms:
                continue
            f_clr = _clean(ir[5] if len(ir) > 5 else "")
            u_val = _clean(ir[20] if len(ir) > 20 else "").lower()
            w_val = _clean(ir[22] if len(ir) > 22 else "").lower()
            if f_clr or u_val == "done" or w_val == "done":
                already_curated_done.add(dom)
                continue
            del_indices.append(r_idx)
            del_index_set.add(r_idx)
            removed_domains.add(dom)

        if not del_indices:
            continue

        ws_id = getattr(ws_ie, "id", 0) or 0
        delete_reqs = [
            {
                "deleteDimension": {
                    "range": {
                        "sheetId": ws_id,
                        "dimension": "ROWS",
                        "startIndex": idx,
                        "endIndex": idx + 1,
                    }
                }
            }
            for idx in sorted(del_indices, reverse=True)
        ]
        await _book_batch_update(sh_ie, {"requests": delete_reqs})

        tot_rows = 0
        done_rows = 0
        for r_idx, ir in enumerate(ie_rows[2:], start=2):
            if r_idx in del_index_set:
                continue
            dom = _clean(ir[1] if len(ir) > 1 else "")
            if not dom:
                continue
            tot_rows += 1
            f_clr = _clean(ir[5] if len(ir) > 5 else "")
            w_val = _clean(ir[22] if len(ir) > 22 else "").lower()
            if f_clr or w_val == "done":
                done_rows += 1

        if tot_rows != entry["assigned_count"] or done_rows != entry["completed_count"]:
            rnum = entry["row_number"]
            roster_updates.append({"range": f"L{rnum}:M{rnum}", "values": [[tot_rows, done_rows]]})

    if roster_updates:
        await ws_roster.batch_update(roster_updates, value_input_option="USER_ENTERED")

    return {
        "removed_domains": removed_domains,
        "already_curated_done": already_curated_done,
        "roster_updates": len(roster_updates),
    }


async def sync_cdp_ie_rows_after_curation(
    agc: Any,
    updated_records_by_domain: Dict[str, Dict[str, str]],
    *,
    extra_company_sheet_ids: Optional[Iterable[str]] = None,
    extra_company_names: Optional[Iterable[str]] = None,
    roster_sheet_id: str = "",
) -> int:
    """
    When automated Curation finishes (on retry 2..5) for a domain whose Company Data Points
    remain assigned on an IE CDP sheet, update G:L (SD, LD, Industry Name/ID, Feed Name/ID).
    """
    dom_map = {_clean(k).lower(): v for k, v in (updated_records_by_domain or {}).items() if _clean(k) and isinstance(v, dict)}
    if not dom_map:
        return 0

    extra_sids = {_extract_sheet_id(s) or _clean(s) for s in (extra_company_sheet_ids or []) if _clean(s)}
    extra_names = {_clean(n).lower() for n in (extra_company_names or []) if _clean(n)}
    agc = await _ensure_agc(agc)
    _, _, entries = await _load_roster_entries(agc, roster_sheet_id=roster_sheet_id, include_out=True)

    cdp_entries = [
        e for e in entries
        if e["can_company"]
        and (
            e["assigned_count"] > 0
            or e["availability"] == "in"
            or e["sheet_id"] in extra_sids
            or e["name"].lower() in extra_names
        )
    ]

    total_updated = 0
    seen_sids: set = set()
    for entry in cdp_entries:
        sid = entry["sheet_id"]
        if not sid or sid in seen_sids:
            continue
        seen_sids.add(sid)
        try:
            sh_ie = await _open_by_key_with_failover(agc, sid)
            ws_ie = await sh_ie.worksheet(IE_CONSOLE_TAB_NAME)
            ie_rows = await _ws_get_all_values(ws_ie)
        except Exception as err:
            logging.warning(f"IE CDP Sync: Could not inspect {entry['name']} ({sid}): {err}")
            continue

        updates: List[Dict[str, Any]] = []
        for r_num, ir in enumerate(ie_rows[2:], start=3):
            dom = _clean(ir[1] if len(ir) > 1 else "").lower()
            if not dom or dom not in dom_map:
                continue
            f_clr = _clean(ir[5] if len(ir) > 5 else "")
            w_val = _clean(ir[22] if len(ir) > 22 else "").lower()
            if f_clr or w_val == "done":
                continue
            rec = dom_map[dom]
            def _keep_or_set(new_v: str, idx: int) -> str:
                if _clean(new_v):
                    return _clean(new_v)
                cur = _clean(ir[idx] if len(ir) > idx else "")
                return "" if cur.lower() in ("manual - pending", "do not update") else cur
            row_gl = [
                _keep_or_set(rec.get("sd", ""), 6),
                _keep_or_set(rec.get("ld", ""), 7),
                _keep_or_set(rec.get("industry_name", ""), 8),
                _keep_or_set(rec.get("industry_funnel_id", ""), 9),
                _keep_or_set(rec.get("feed_name", ""), 10),
                _keep_or_set(rec.get("feed_id", ""), 11),
            ]
            updates.append({"range": f"G{r_num}:L{r_num}", "values": [row_gl]})
            total_updated += 1

        if updates:
            await ws_ie.batch_update(updates, value_input_option="USER_ENTERED")

    return total_updated


_SS_BM_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")


def _is_ss_row_bm_sf_complete(row: List[Any]) -> bool:
    """Return True if SS Col S is 'Done' OR ('Manual' with a valid 24-hex BM ID in Col T)."""
    if len(row) <= 18:
        return False
    ss_status = _clean(row[18]).lower()
    if ss_status == "done":
        return True
    if ss_status == "manual":
        bm_id = _clean(row[19] if len(row) > 19 else "")
        return bool(_SS_BM_ID_RE.fullmatch(bm_id))
    return False


async def sync_ss_completed_and_publish(
    agc: Any,
    main_sheet_id: str = "",
    start_row: int = 3,
) -> int:
    """
    Poll the SS Handoff sheet (OR, gid=549848274) every 5 minutes.
    For Main Console rows marked Col AJ == 'Ready to Pub' whose domain has
    Col S ('SS Status') == 'Done' OR ('Manual' with a valid 24-hex BM ID in Col T)
    on the SS sheet, execute Tracxn Publish API (publish_eligible=True),
    update Col AJ -> 'Published', and stamp Main Col F.
    """
    target_main = (
        main_sheet_id
        or os.getenv("SHEET1_ID", "").strip()
    )
    if not target_main:
        return 0
    if os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() != "true":
        return 0

    from common.ss_handoff import (
        SS_HANDOFF_GID,
        SS_HANDOFF_TAB_NAME,
        _get_ws_by_gid_or_name,
        _norm_domain,
        get_ss_handoff_sheet_id,
    )
    ss_sheet_id = get_ss_handoff_sheet_id()
    if not ss_sheet_id:
        return 0

    agc = await _ensure_agc(agc)
    sh_ss = await _open_by_key_with_failover(agc, ss_sheet_id)
    ws_ss = await _get_ws_by_gid_or_name(sh_ss, SS_HANDOFF_GID, SS_HANDOFF_TAB_NAME)
    ss_rows = await _ws_get_all_values(ws_ss)

    ss_done_domains = {
        _norm_domain(r[4])
        for r in ss_rows[1:]
        if len(r) > 4 and _clean(r[4]) and _is_ss_row_bm_sf_complete(r)
    }
    if not ss_done_domains:
        return 0

    sh_main = await _open_by_key_with_failover(agc, target_main)
    ws_main = await sh_main.worksheet(MAIN_CONSOLE_TAB_NAME)
    main_rows = await _ws_get_all_values(ws_main)

    candidates: List[Tuple[int, List[Any]]] = []
    for r_idx, row in enumerate(main_rows[max(start_row - 1, 0):], start=start_row):
        dom = _clean(row[1] if len(row) > 1 else "")
        pub_st = _clean(row[35] if len(row) > 35 else "").lower()
        prof_id = _clean(row[2] if len(row) > 2 else "")
        if not dom or not prof_id or pub_st != "ready to pub":
            continue
        if _norm_domain(dom) in ss_done_domains:
            candidates.append((r_idx, row))

    if not candidates:
        return 0

    import aiohttp
    import common.cpt_extractor as _cpt_mod

    now_ist = get_ist_now_str()
    updates: List[Dict[str, Any]] = []
    published_count = 0

    async with aiohttp.ClientSession() as http_sess:
        for r_idx, row in candidates:
            padded = (list(row) + [""] * 41)[:41]
            dom = _clean(padded[1])
            prof_id = _clean(padded[2])
            cdp_data = {
                "company_name": _clean(padded[27]),
                "fy": _clean(padded[28]),
                "logo": _clean(padded[29]),
                "address": _clean(padded[30]),
                "linkedin": _clean(padded[31]),
                "social_media": _clean(padded[32]),
                "email": _clean(padded[33]),
                "phone": _clean(padded[34]),
                "sd": _clean(padded[12]),
                "ld": _clean(padded[13]),
            }
            tags_list = [t.strip() for t in _clean(padded[25]).split(",") if t.strip()]
            try:
                cpt_out = await _cpt_mod.execute_cpt_write_api(
                    session=http_sess,
                    domain=dom,
                    domain_profile_id=prof_id,
                    cdp_data=cdp_data,
                    publish_eligible=True,
                    hashtags=tags_list or None,
                )
                cpt_st = str(cpt_out.get("status") or "")
                if cpt_out.get("ok") and cpt_st in ("PUBLISHED", "ALREADY_PUBLISHED"):
                    if _clean(padded[35]).lower() != "rejected":
                        updates.append({"range": f"AJ{r_idx}", "values": [["ALREADY_PUBLISHED" if cpt_st == "ALREADY_PUBLISHED" else "Published"]]})
                    if not _clean(padded[5]):
                        updates.append({"range": f"F{r_idx}", "values": [[now_ist]]})
                    published_count += 1
                else:
                    if cpt_st in ("SAME_AS", "Company_FY after oldest funding") and _clean(padded[35]).lower() != "rejected":
                        updates.append({"range": f"AJ{r_idx}", "values": [[cpt_st]]})
                    logging.warning(f"SS Publish Gate: CPT publish non-OK for {dom} (row {r_idx}): {cpt_out}")
            except Exception as pub_err:
                logging.warning(f"SS Publish Gate: error publishing {dom} (row {r_idx}): {pub_err}")

    if updates:
        await ws_main.batch_update(updates, value_input_option="USER_ENTERED")
    return published_count


async def run_ie_clear_time_monitor(agc: Any, interval_seconds: int = 300) -> None:
    """Every 5 minutes (300s), sync completed IE rows, dispatch pending rows, and publish SS-Done domains."""
    while True:
        try:
            paused = await should_pause_ie_monitor_for_midnight_reset(agc)
        except Exception:
            paused = False
        if paused:
            logging.info("IE Monitor: Paused during midnight reset window awaiting IE - Assignment History completion.")
        else:
            try:
                cleared = await sync_ie_clear_times(agc)
                if cleared:
                    logging.info(f"IE Clear Time Monitor: Stamped Col F (IST) for {cleared} completed/escalated/rejected rows.")
            except Exception as err:
                logging.error(f"IE Clear Time Monitor error: {err}")
        try:
            ss_pub = await sync_ss_completed_and_publish(agc)
            if ss_pub:
                logging.info(f"SS Publish Gate Monitor: Published {ss_pub} domain(s) after SS Col S == 'Done' or 'Manual' with BM ID.")
        except Exception as serr:
            logging.error(f"SS Publish Gate Monitor error: {serr}")
        if not paused:
            try:
                dispatch_res = await dispatch_pending_ie_from_main_sheet(agc)
                assigned = len(dispatch_res.get("assigned_domains", []) if isinstance(dispatch_res, dict) else [])
                if assigned:
                    logging.info(f"IE 5-Min Dispatch Monitor: Assigned {assigned} pending domain(s) to 'In' IEs.")
            except Exception as derr:
                logging.error(f"IE 5-Min Dispatch Monitor error: {derr}")
        await asyncio.sleep(interval_seconds)
