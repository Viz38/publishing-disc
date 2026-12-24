"""
IE Roster & Manual Curation Batch Router (37-Col IE Console + 67-Col Operations Multi-Sheet).

Reads available IEs from the IE Roster sheet (`IE - Assignment Schedule`),
enforces a 20-domain active batch cap per IE (next batch only after all 20
are marked "Done"), filters strictly to P0 payloads (`is_p0_payload`),
distributes domains equally (round-robin), and formats 37-col (`A..AK`) rows
for the IE Manual Work Console (`Console` tab):
  - Cols A..Q (0..16): Input Metadata copied verbatim from Main Sheet
  - Cols R..S (17..18): Assigned Time, Clear Time
  - Cols T..Y (19..24): SD, LD, Industry Name, Industry Funnel ID, Feed Name, Feed ID
  - Cols Z..AG (25..32): Company Name, FY, Logo, Address, Linkedin, Social Media, Email, Phone
  - Cols AH..AI (33..34): Curation, Company Data Points (role split)
  - Col AJ (35): Status (`Pending` / `WIP` / `Done` / `Escalated` / `Reject`)
  - Col AK (36): Comments
"""

from __future__ import annotations

import asyncio
import datetime
import inspect
import logging
import os
import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from common.schema_constants import (
    COL_ENGINE_CLEARED_TIME,
    IE_CONSOLE_HEADERS,
    IE_IDX_ADDRESS,
    IE_IDX_ASSIGNED_TIME,
    IE_IDX_CDP_REQ,
    IE_IDX_CLEAR_TIME,
    IE_IDX_COMPANY_NAME,
    IE_IDX_CURATION_REQ,
    IE_IDX_EMAIL,
    IE_IDX_FEED_ID,
    IE_IDX_FEED_NAME,
    IE_IDX_FUNNEL_COMMENTS,
    IE_IDX_FY,
    IE_IDX_INDUSTRY_ID,
    IE_IDX_INDUSTRY_NAME,
    IE_IDX_LD,
    IE_IDX_LINKEDIN,
    IE_IDX_LOGO,
    IE_IDX_MANUAL_STATUS,
    IE_IDX_PHONE,
    IE_IDX_SD,
    IE_IDX_SOCIAL_MEDIA,
    IE_TOTAL_SCHEMA_COLUMNS,
    OP_IDX_CDP_SHEET,
    OP_IDX_CF_IF_TIME,
    OP_IDX_CURATION_SHEET,
    OP_IDX_IF_PF_TIME,
    OP_IDX_PUB_FUNNEL_ID,
    OP_IDX_PUB_FUNNEL_NAME,
    append_rows_anchored,
    build_ie_added_fill_requests,
    is_p0_payload,
)
from common.sr_integration import (
    OP_IDX_ADDRESS,
    OP_IDX_CF_IF_STATUS,
    OP_IDX_COMPANY_NAME,
    OP_IDX_CURATION_TYPE,
    OP_IDX_DOMAIN,
    OP_IDX_ELIGIBLE_CPT,
    OP_IDX_EMAIL,
    OP_IDX_FEED_ID,
    OP_IDX_FEED_NAME,
    OP_IDX_FEED_VERIFICATION,
    OP_IDX_FY,
    OP_IDX_HASHTAGS_ADDED,
    OP_IDX_IE_ASSIGNED,
    OP_IDX_IF_ID,
    OP_IDX_IF_NAME,
    OP_IDX_IF_PF_STATUS,
    OP_IDX_LD,
    OP_IDX_LINKEDIN,
    OP_IDX_LOGO,
    OP_IDX_MANUAL_STATUS,
    OP_IDX_MANUAL_WORK,
    OP_IDX_PHONE,
    OP_IDX_PLATFORM_LINK,
    OP_IDX_PROFILE_ID,
    OP_IDX_PUBLISHED_STATUS,
    OP_IDX_SD,
    OP_IDX_SOCIAL_MEDIA,
    OP_IDX_SS_HANDOFF,
    OP_IDX_TDP_ID,
    OP_SCHEMA_COL_COUNT,
)

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def get_ist_now_str() -> str:
    return datetime.datetime.now(IST).strftime("%d/%b/%Y %H:%M:%S")


def _col_letter(idx: int) -> str:
    """Converts 0-based column index (0->A, 60->BI, 66->BO) to A1 column letters."""
    res = ""
    n = int(idx)
    while True:
        res = chr(65 + n % 26) + res
        n = n // 26 - 1
        if n < 0:
            break
    return res


from common.sheet_registry import get_sheet_id, get_sheet_int, get_sheet_str

IE_ROSTER_SHEET_ID = get_sheet_id("MANUAL_ROSTER_SHEET_ID")
IE_ROSTER_TAB_NAME = get_sheet_str("IE_ROSTER_TAB_NAME")
MANUAL_HISTORY_GID = get_sheet_int("MANUAL_HISTORY_GID")
DEFAULT_IE_CONSOLE_SHEET_ID = get_sheet_id("IE_CONSOLE_SHEET_ID")
IE_CONSOLE_TAB_NAME = get_sheet_str("IE_CONSOLE_TAB_NAME")
MAIN_CONSOLE_TAB_NAME = get_sheet_str("CF_EXTRACTING_SHEET_NAME")
DEFAULT_MAIN_SHEET_ID = get_sheet_id("SHEET1_ID")
MAX_BATCH_SIZE = 20

MANUAL_PENDING = "Manual - Pending"
DO_NOT_UPDATE = "Do not Update"
NOT_REQUIRED = "NOT REQUIRED"
STATUS_PENDING = "Pending"
STATUS_WIP = "WIP"
STATUS_DONE = "Done"
STATUS_ESCALATED = "Escalated"
STATUS_REJECT = "Reject"

IE_IDX_DOMAIN = 0
IE_IDX_PROFILE_ID = 10
IE_IDX_PLATFORM_LINK = 8

_MANAGER_ROLE_TAG_RE = re.compile(r"\((?:[^)]*\b(?:pm|avp|manager|lead)\b[^)]*)\)", re.IGNORECASE)


def _get_target_main_sheet_ids(main_sheet_id: str = "") -> List[str]:
    """Returns configured Production/Operations sheet IDs (single explicit or SHEET1_ID..SHEET4_ID)."""
    if main_sheet_id and str(main_sheet_id).strip():
        return [str(main_sheet_id).strip()]
    out: List[str] = []
    for key in ("SHEET1_ID", "SHEET2_ID", "SHEET3_ID", "SHEET4_ID", "CF_SHEET_ID", "SHEET_ID_1"):
        val = os.getenv(key, "").strip()
        if val and val not in out:
            out.append(val)
    if not out:
        out.append(DEFAULT_MAIN_SHEET_ID)
    return out


def extract_manager_emails_from_roster_rows(roster_rows: List[List[Any]]) -> set:
    managers = set()
    for row in roster_rows[1:]:
        if not row or len(row) < 2:
            continue
        col_a = _clean(row[0])
        col_b = _clean(row[1]).lower()
        col_q = _parse_first_manager_email(row[16] if len(row) > 16 else "")
        if col_q:
            managers.add(col_q)
        if col_b and "@" in col_b and col_a and _MANAGER_ROLE_TAG_RE.search(col_a):
            managers.add(col_b)
    return managers


def _parse_first_manager_email(raw_q: Any) -> str:
    s = _clean(raw_q)
    if not s:
        return ""
    for part in re.split(r"[,;\s]+", s):
        part = part.strip().lower()
        if "@" in part and "." in part.split("@", 1)[1]:
            return part
    return ""


def _extract_sheet_id(url: str) -> str:
    m = re.search(r"/d/([a-zA-Z0-9_-]+)", str(url or ""))
    return m.group(1) if m else ""


def _clean(val: Any) -> str:
    return str(val or "").strip()


async def _ensure_agc(client_or_mgr: Any) -> Any:
    if hasattr(client_or_mgr, "open_by_key"):
        return client_or_mgr
    if hasattr(client_or_mgr, "authorize") and callable(client_or_mgr.authorize):
        return await client_or_mgr.authorize()
    return client_or_mgr


async def _ws_get_all_values(ws: Any) -> List[List[Any]]:
    async_attrs: List[Tuple[int, Any]] = []
    for prio, attr in enumerate(("get_values", "get_all_values")):
        fn = getattr(ws, attr, None)
        if fn is None or not callable(fn):
            continue
        is_async = inspect.iscoroutinefunction(fn) or type(fn).__name__ == "AsyncMock"
        async_attrs.append((0 if is_async else 10 + prio, fn))
    async_attrs.sort(key=lambda item: item[0])
    for _, fn in async_attrs:
        try:
            res = fn(value_render_option="FORMULA")
        except TypeError:
            res = fn()
        if inspect.isawaitable(res):
            return await res
        if isinstance(res, list):
            return res
    return []


async def _fetch_sheet_metadata(sh: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    if hasattr(sh, "fetch_sheet_metadata"):
        try:
            return await sh.fetch_sheet_metadata(params=params)
        except TypeError:
            return await sh.fetch_sheet_metadata(params)
    if hasattr(sh, "ss") and hasattr(sh.ss, "fetch_sheet_metadata"):
        return await asyncio.to_thread(sh.ss.fetch_sheet_metadata, params)
    return {}


async def _book_batch_update(sh: Any, body: Dict[str, Any]) -> Any:
    if hasattr(sh, "batch_update"):
        return await sh.batch_update(body)
    if hasattr(sh, "ss") and hasattr(sh.ss, "batch_update"):
        return await asyncio.to_thread(sh.ss.batch_update, body)
    return None


async def _open_by_key_with_failover(agc: Any, sheet_id: str) -> Any:
    try:
        return await agc.open_by_key(sheet_id)
    except Exception as primary_err:
        err_s = str(primary_err)
        is_quota = "429" in err_s or "Quota exceeded" in err_s
        if type(agc).__name__ == "AsyncioGspreadClient":
            if is_quota:
                try:
                    from common.tracxn_domain_ingestor import rotate_gspread_service_account
                    rotate_gspread_service_account()
                except Exception:
                    pass
            try:
                from common.pipeline_engine import get_gspread_client, get_gspread_client_backup
                for getter in (get_gspread_client, get_gspread_client_backup):
                    mgr = await getter()
                    if mgr is None:
                        continue
                    alt_agc = await mgr.authorize()
                    if alt_agc is agc:
                        continue
                    try:
                        return await alt_agc.open_by_key(sheet_id)
                    except Exception:
                        continue
            except Exception:
                pass
        raise primary_err


def _to_int_safe(val: Any) -> int:
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return 0


class IECycleContext:
    """
    Cycle-scoped in-memory snapshot cache shared across sync_ie_clear_times() and
    dispatch_pending_ie_from_main_sheet() within a single 5-minute monitor cycle.
    Eliminates duplicate roster, IE Console, and Main Sheet Google Sheets API reads.
    """

    def __init__(self) -> None:
        self.roster_cache: Dict[str, Tuple[Any, Any, List[Dict[str, Any]]]] = {}
        self.sh_by_sid: Dict[str, Any] = {}
        self.ws_by_key: Dict[Tuple[str, str], Any] = {}
        self.rows_by_key: Dict[Tuple[str, str], List[List[Any]]] = {}

    async def open_spreadsheet(self, agc: Any, sid: str) -> Any:
        if sid not in self.sh_by_sid:
            self.sh_by_sid[sid] = await _open_by_key_with_failover(agc, sid)
        return self.sh_by_sid[sid]

    async def get_worksheet_and_rows(
        self, agc: Any, sid: str, tab_name: str
    ) -> Tuple[Any, Any, List[List[Any]]]:
        key = (sid, tab_name)
        sh = await self.open_spreadsheet(agc, sid)
        if key not in self.ws_by_key:
            self.ws_by_key[key] = await sh.worksheet(tab_name)
        ws = self.ws_by_key[key]
        if key not in self.rows_by_key:
            self.rows_by_key[key] = [list(r) for r in await _ws_get_all_values(ws)]
        return sh, ws, self.rows_by_key[key]

    def set_rows(self, sid: str, tab_name: str, rows: List[List[Any]]) -> None:
        self.rows_by_key[(sid, tab_name)] = rows


async def _load_roster_entries(
    agc: Any,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
    *,
    include_out: bool = False,
    require_capability: bool = True,
    cycle_ctx: Optional[IECycleContext] = None,
) -> Tuple[Any, Any, List[Dict[str, Any]]]:
    agc = await _ensure_agc(agc)
    target_roster_id = _clean(roster_sheet_id) or IE_ROSTER_SHEET_ID
    if not target_roster_id:
        return None, None, []

    if cycle_ctx is not None and target_roster_id in cycle_ctx.roster_cache:
        sh, ws, all_entries = cycle_ctx.roster_cache[target_roster_id]
        filtered = [
            dict(e) for e in all_entries
            if (include_out or e.get("availability") == "in")
            and (not require_capability or e.get("can_curation") or e.get("can_company"))
        ]
        return sh, ws, filtered

    sh = await (cycle_ctx.open_spreadsheet(agc, target_roster_id) if cycle_ctx is not None else _open_by_key_with_failover(agc, target_roster_id))
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    rows = await _ws_get_all_values(ws)

    n_cells: List[Dict[str, Any]] = []
    if len(rows) > 1:
        try:
            meta = await _fetch_sheet_metadata(
                sh,
                {
                    "ranges": f"'{IE_ROSTER_TAB_NAME}'!N2:N{len(rows)}",
                    "includeGridData": True,
                    "fields": "sheets.data.rowData.values(formattedValue,hyperlink)",
                },
            )
            n_cells = (meta or {}).get("sheets", [{}])[0].get("data", [{}])[0].get("rowData", [])
        except Exception:
            n_cells = []

    manager_emails = extract_manager_emails_from_roster_rows(rows)
    all_parsed: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows[1:], start=2):
        if not row or len(row) < 5:
            continue
        name = _clean(row[0])
        email = _clean(row[1]).lower()
        avail = _clean(row[2]).lower()
        esc_avail = _clean(row[17] if len(row) > 17 else "").lower()
        if not name:
            continue

        can_curation = _clean(row[3]).lower() == "yes"
        can_company = _clean(row[4]).lower() == "yes"

        meta_i = idx - 2
        n_cell = n_cells[meta_i].get("values", [{}])[0] if meta_i < len(n_cells) and n_cells[meta_i].get("values") else {}
        sheet_url = _clean(n_cell.get("hyperlink")) or _clean(row[13] if len(row) > 13 else "")
        sheet_id = _extract_sheet_id(sheet_url)
        if not sheet_id:
            continue

        manager_email = _parse_first_manager_email(row[16] if len(row) > 16 else "")
        is_mgr = (email in manager_emails) or bool(_MANAGER_ROLE_TAG_RE.search(name))

        all_parsed.append({
            "row_number": idx,
            "name": name,
            "email": email,
            "availability": avail,
            "escalation_availability": esc_avail,
            "can_curation": can_curation,
            "can_company": can_company,
            "sheet_url": sheet_url,
            "sheet_id": sheet_id,
            "manager_email": manager_email,
            "is_manager": is_mgr,
            "assigned_count": _to_int_safe(row[18] if len(row) > 18 else 0),
            "completed_count": _to_int_safe(row[19] if len(row) > 19 else 0),
        })

    if cycle_ctx is not None:
        cycle_ctx.roster_cache[target_roster_id] = (sh, ws, all_parsed)

    entries = [
        dict(e) for e in all_parsed
        if (include_out or e.get("availability") == "in")
        and (not require_capability or e.get("can_curation") or e.get("can_company"))
    ]
    return sh, ws, entries


async def load_available_ies(
    agc: Any,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
    *,
    cycle_ctx: Optional[IECycleContext] = None,
) -> List[Dict[str, Any]]:
    _, _, entries = await _load_roster_entries(
        agc, roster_sheet_id=roster_sheet_id, include_out=False, require_capability=True, cycle_ctx=cycle_ctx
    )
    # Managers with Col R (Manager Esclation) == "In" receive ONLY escalations;
    # Managers with Col C == "In" and Col R != "In" receive BOTH normal work and escalations.
    return [
        e for e in entries
        if (e["can_curation"] or e["can_company"])
        and not (e.get("is_manager") and e.get("escalation_availability") == "in")
    ]


def _count_sheet_totals_from_rows(rows: List[List[Any]], *, is_manager: bool = False) -> Tuple[int, int]:
    """Count total domain rows and completed/resolved rows directly from Console sheet rows[2:]."""
    assigned = 0
    completed = 0
    resolved_statuses = ("done", "escalated", "reject") if is_manager else ("done", "escalated")
    for row in rows[2:]:
        domain = _ie_col(row, IE_IDX_DOMAIN, 1)
        if not domain:
            continue
        assigned += 1
        clear_time = _ie_col(row, IE_IDX_CLEAR_TIME, 5)
        status_low = _ie_col(row, IE_IDX_MANUAL_STATUS, 22).lower()
        if clear_time or status_low in resolved_statuses:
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
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> bool:
    """
    Pause IE clear-time/dispatch automation during 23:45-23:59 IST and 00:00-00:59 IST
    (matching the 23:45 IST Tracxn API cutoff) until IE - Assignment History logs
    yesterday's rollover row.
    """
    now_ist = now_dt.astimezone(IST) if now_dt is not None else datetime.datetime.now(IST)
    if now_ist.hour == 23 and now_ist.minute >= 45:
        return True
    if now_ist.hour != 0:
        return False

    target_roster_id = _clean(roster_sheet_id) or IE_ROSTER_SHEET_ID
    if not target_roster_id or MANUAL_HISTORY_GID is None:
        return False
    yesterday_iso = (now_ist - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        agc = await _ensure_agc(agc)
        sh = await _open_by_key_with_failover(agc, target_roster_id)
        hist_ws = await sh.get_worksheet_by_id(MANUAL_HISTORY_GID)
        hist_rows = await _ws_get_all_values(hist_ws)
        seen_dates = {_normalize_history_date_token(r[0]) for r in hist_rows[1:] if r and _clean(r[0])}
        return yesterday_iso not in seen_dates
    except Exception as err:
        logging.warning(f"IE Monitor Midnight Guard: Could not check IE - Assignment History: {err}")
        return now_ist.minute < 45


async def _are_roster_rows_still_in(
    agc: Any,
    row_numbers: Iterable[int],
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> bool:
    """Re-verify target IE Roster Col C == 'In' right before appending to prevent shift-end race."""
    nums = sorted({int(n) for n in row_numbers if int(n) >= 2})
    target_roster_id = _clean(roster_sheet_id) or IE_ROSTER_SHEET_ID
    if not nums or not target_roster_id:
        return True
    try:
        agc = await _ensure_agc(agc)
        sh = await _open_by_key_with_failover(agc, target_roster_id)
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


async def increment_ie_roster_counts(
    agc: Any,
    assigned_delta_by_row: Dict[int, int],
    completed_delta_by_row: Optional[Dict[int, int]] = None,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
    absolute_counts_by_row: Optional[Dict[int, Tuple[int, int]]] = None,
) -> None:
    """Update Col S (FWD - Assigned) and Col T (FWD - Completed) on Roster (never touches OR Col L/M)."""
    completed_delta_by_row = completed_delta_by_row or {}
    absolute_counts_by_row = absolute_counts_by_row or {}
    target_rows = (
        set(assigned_delta_by_row.keys())
        | set(completed_delta_by_row.keys())
        | set(absolute_counts_by_row.keys())
    )
    target_roster_id = _clean(roster_sheet_id) or IE_ROSTER_SHEET_ID
    if not target_rows or not target_roster_id:
        return

    agc = await _ensure_agc(agc)
    sh = await _open_by_key_with_failover(agc, target_roster_id)
    ws = await sh.worksheet(IE_ROSTER_TAB_NAME)
    all_rows = await _ws_get_all_values(ws)

    updates = []
    for r_num in sorted(target_rows):
        if r_num in absolute_counts_by_row:
            new_assigned, new_completed = absolute_counts_by_row[r_num]
        else:
            row = all_rows[r_num - 1] if r_num - 1 < len(all_rows) else []
            cur_assigned = _to_int_safe(row[18] if len(row) > 18 else 0)
            cur_completed = _to_int_safe(row[19] if len(row) > 19 else 0)
            new_assigned = cur_assigned + assigned_delta_by_row.get(r_num, 0)
            new_completed = cur_completed + completed_delta_by_row.get(r_num, 0)
        updates.append({"range": f"S{r_num}:T{r_num}", "values": [[int(new_assigned), int(new_completed)]]})

    if updates:
        await ws.batch_update(updates, value_input_option="USER_ENTERED")


def _ie_col(row: Sequence[Any], idx_37: int, legacy_idx_24: Optional[int] = None) -> str:
    """Reads an IE Console column safely, supporting 37-col (`A..AK`) rows seamlessly."""
    if len(row) > 24 or legacy_idx_24 is None:
        return _clean(row[idx_37] if len(row) > idx_37 else "")
    return _clean(row[legacy_idx_24] if len(row) > legacy_idx_24 else "")


def _count_pending_from_rows(rows: List[List[Any]], status_col_idx: int) -> int:
    """Count rows in an IE Console table where work is still pending (Col AJ != Done)."""
    pending = 0
    for row in rows[2:]:
        dom = _ie_col(row, IE_IDX_DOMAIN, 1)
        if not dom:
            continue
        overall_st = _ie_col(row, IE_IDX_MANUAL_STATUS, 22).lower()
        if overall_st in ("done", "escalated", "reject"):
            continue
        status = _clean(row[status_col_idx]).lower() if len(row) > status_col_idx else ""
        if status and status not in ("done", "not required"):
            pending += 1
    return pending


async def get_pending_count(ws: Any, status_col_idx: int) -> int:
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
    Build the exact 37-column (`A..AK`) row for the 15 IE Console tabs:
      0..16 (A..Q): Input metadata from Main Sheet (padded to 17)
      17..18 (R..S): Assigned Time, Clear Time
      19..24 (T..Y): SD, LD, Industry Name, Industry Funnel ID, Feed Name, Feed ID
      25..32 (Z..AG): Company Name, FY, Logo, Address, Linkedin, Social Media, Email, Phone
      33..34 (AH..AI): Curation, Company Data Points
      35 (AJ): Status (`Pending`)
      36 (AK): Comments
    """
    def _cell(val: Any, is_curation_field: bool) -> str:
        s = _clean(val)
        if s:
            return s
        owned = assigned_curation if is_curation_field else assigned_company
        return MANUAL_PENDING if owned else DO_NOT_UPDATE

    raw_inputs = list(domain_record.get("input_cols") or [])
    input_17 = ([_clean(v) for v in raw_inputs] + [""] * 17)[:17]
    if not input_17[0]:
        input_17[0] = _clean(domain_record.get("domain"))
    if not input_17[8]:
        input_17[8] = _clean(domain_record.get("platform_link"))
    if not input_17[10]:
        input_17[10] = _clean(domain_record.get("domain_profile_id"))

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

    row_37 = [
        *input_17,            # 0..16 (A..Q)
        assigned_time,        # 17 (R): Assigned Time
        "",                   # 18 (S): Clear Time
        *curation_fields,     # 19..24 (T..Y)
        *company_fields,      # 25..32 (Z..AG)
        curation_status,      # 33 (AH): Curation
        company_status,       # 34 (AI): Company Data Points
        STATUS_PENDING,       # 35 (AJ): Status
        "",                   # 36 (AK): Comments
    ]
    return (row_37 + [""] * IE_TOTAL_SCHEMA_COLUMNS)[:IE_TOTAL_SCHEMA_COLUMNS]


def distribute_domains_to_ies(
    domains: List[Dict[str, Any]],
    eligible_ies: List[Dict[str, Any]],
    *,
    category: str,
    max_batch: int = MAX_BATCH_SIZE,
) -> Dict[str, List[Dict[str, Any]]]:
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
            break
    return assignments


def _normalize_manual_role_override(raw_ct: Any) -> str:
    """Distinguish explicit manual role overrides from Feed Curation Type tiers (e.g. A1 - Deep Curation)."""
    ct = _clean(raw_ct).lower()
    if not ct:
        return ""
    if re.match(r"^[abc]\d\b", ct) or "deep curation" in ct or "light curation" in ct or "domain list" in ct:
        return ""
    if "both" in ct:
        return "both"
    if any(tok in ct for tok in ("company", "cdp", "cpt")):
        return "company"
    if ct == "curation" or "discovery" in ct or "curation" in ct:
        return "curation"
    return ""


def _record_needs_curation(rec: Dict[str, Any]) -> bool:
    role = _normalize_manual_role_override(rec.get("curation_type"))
    if role in ("both", "curation"):
        return True
    cf_ok = _clean(rec.get("cf_if")).lower() in ("yes", "done", "true")
    pf_ok = _clean(rec.get("if_pf")).lower() in ("yes", "done", "true")
    if _clean(rec.get("feed_verification")).lower().startswith("no") and not (cf_ok and pf_ok):
        return True
    if role == "company":
        return False
    return any(not _clean(rec.get(k)) for k in ("sd", "ld", "industry_name", "industry_funnel_id", "feed_name", "feed_id"))


def _record_needs_company(rec: Dict[str, Any]) -> bool:
    role = _normalize_manual_role_override(rec.get("curation_type"))
    if role in ("both", "company"):
        return True
    if role == "curation":
        return False
    from common.cdp_rules import has_min_publish_cdp
    return not has_min_publish_cdp({k: _clean(rec.get(k)) for k in ("company_name", "logo", "fy", "address", "linkedin")})


async def dispatch_manual_curation_batches(
    agc: Any,
    pending_domains: List[Dict[str, Any]],
    *,
    assigned_time: str = "",
    max_batch: int = MAX_BATCH_SIZE,
    on_sheet_assigned: Optional[Callable[[Dict[str, Dict[str, str]]], Awaitable[None]]] = None,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
    cycle_ctx: Optional[IECycleContext] = None,
) -> Dict[str, Any]:
    if not assigned_time:
        assigned_time = get_ist_now_str()
    agc = await _ensure_agc(agc)
    ies = await load_available_ies(agc, roster_sheet_id=roster_sheet_id, cycle_ctx=cycle_ctx)
    if not ies or not pending_domains:
        return {"assigned_curation": 0, "assigned_company": 0, "assigned_domains": [], "assigned_details": {}}

    eligible_curation: List[Dict[str, Any]] = []
    eligible_company: List[Dict[str, Any]] = []
    ws_cache: Dict[str, Any] = {}
    sh_cache: Dict[str, Any] = {}
    ws_rows_by_sid: Dict[str, List[List[Any]]] = {}
    existing_domains_by_sid: Dict[str, set] = {}

    for ie in ies:
        sid = ie["sheet_id"]
        try:
            if sid not in ws_cache:
                if cycle_ctx is not None:
                    sh, ws, ws_rows = await cycle_ctx.get_worksheet_and_rows(agc, sid, IE_CONSOLE_TAB_NAME)
                else:
                    sh = await _open_by_key_with_failover(agc, sid)
                    ws = await sh.worksheet(IE_CONSOLE_TAB_NAME)
                    ws_rows = await _ws_get_all_values(ws)
                sh_cache[sid] = sh
                ws_cache[sid] = ws
                ws_rows_by_sid[sid] = ws_rows
                existing_domains_by_sid[sid] = {
                    _ie_col(r, IE_IDX_DOMAIN, 1).lower()
                    for r in ws_rows[2:]
                    if _ie_col(r, IE_IDX_DOMAIN, 1)
                }
            else:
                ws_rows = ws_rows_by_sid.get(sid) or await _ws_get_all_values(ws_cache[sid])
                ws_rows_by_sid[sid] = ws_rows
            if ie["can_curation"] and _count_pending_from_rows(ws_rows, IE_IDX_CURATION_REQ) == 0:
                eligible_curation.append(ie)
            if ie["can_company"] and _count_pending_from_rows(ws_rows, IE_IDX_CDP_REQ) == 0:
                eligible_company.append(ie)
        except Exception as err:
            logging.warning(f"IE Router: Could not inspect Console for {ie['name']} ({sid}): {err}")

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
                c_link = _build_sheet_hyperlink(c_sid, c_ie.get("name") or info.get("ie_name") or c_sid)
                det["curation"] = c_link
                b_det["curation"] = c_link
            if info["comp"]:
                total_company += 1
                p_ie = info.get("comp_ie") or {}
                p_sid = p_ie.get("sheet_id", sid)
                p_link = _build_sheet_hyperlink(p_sid, p_ie.get("name") or info.get("ie_name") or p_sid)
                det["company"] = p_link
                b_det["company"] = p_link
            assigned_domains_set.add(dk)
            ie_row_num = info["ie_row"]
            batch_delta_by_row[ie_row_num] = batch_delta_by_row.get(ie_row_num, 0) + 1
        if rows_to_append:
            existing_rows = ws_rows_by_sid.get(sid) or []
            existing_before = len(existing_rows)
            await append_rows_anchored(
                ws, rows_to_append, table_range="A1:AK2", value_input_option="USER_ENTERED"
            )
            # Immediately keep cycle_ctx & local row cache updated so Sheets 2-4 respect the 20-domain cap!
            updated_rows = list(existing_rows) + list(rows_to_append)
            ws_rows_by_sid[sid] = updated_rows
            existing_domains_by_sid.setdefault(sid, set()).update(dom_map.keys())
            if cycle_ctx is not None:
                cycle_ctx.rows_by_key[(sid, IE_CONSOLE_TAB_NAME)] = updated_rows
            try:
                reqs = build_ie_added_fill_requests(getattr(ws, "id", 0) or 0, existing_before, existing_before + len(rows_to_append))
                if reqs and sid in sh_cache:
                    await _book_batch_update(sh_cache[sid], {"requests": reqs})
            except Exception:
                pass
            if batch_delta_by_row:
                base_asg, base_cmp = _count_sheet_totals_from_rows(existing_rows)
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
                        f"IE Router: Failed to sync Roster L:M for row(s) {sorted(batch_delta_by_row)}: {roster_err}"
                    )
            if on_sheet_assigned is not None and batch_details:
                await on_sheet_assigned(batch_details)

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
    rows_by_sid: Optional[Dict[str, List[List[Any]]]] = None,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[int, int], Dict[int, int], int]:
    updates_by_sid: Dict[str, List[Dict[str, Any]]] = {}
    assigned_delta_by_row: Dict[int, int] = {}
    completed_delta_by_row: Dict[int, int] = {}
    cleared_count = 0
    if not pending_escalations:
        return updates_by_sid, assigned_delta_by_row, completed_delta_by_row, cleared_count

    mgr_rows_cache: Dict[str, List[List[Any]]] = rows_by_sid if rows_by_sid is not None else {}
    main_link_updates: Dict[str, Dict[str, str]] = {}
    clr_col = _col_letter(IE_IDX_CLEAR_TIME)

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

        padded_ie = (["" if v is None else str(v) for v in ie_row] + [""] * IE_TOTAL_SCHEMA_COLUMNS)[:IE_TOTAL_SCHEMA_COLUMNS]
        dom = _clean(padded_ie[IE_IDX_DOMAIN])
        dkey = dom.lower()
        if not dkey:
            continue

        active_doms = {
            _clean(r[IE_IDX_DOMAIN]).lower()
            for r in mgr_rows_cache[mgr_sid][2:]
            if len(r) > IE_IDX_DOMAIN and _clean(r[IE_IDX_DOMAIN]) and not _clean(r[IE_IDX_CLEAR_TIME] if len(r) > IE_IDX_CLEAR_TIME else "")
        }
        mgr_new_row = list(padded_ie)
        mgr_new_row[IE_IDX_ASSIGNED_TIME] = now_ist
        mgr_new_row[IE_IDX_CLEAR_TIME] = ""
        mgr_new_row[IE_IDX_MANUAL_STATUS] = STATUS_PENDING

        if dkey not in active_doms:
            await append_rows_anchored(
                ws_mgr, [mgr_new_row], table_range="A1:AK2", value_input_option="USER_ENTERED"
            )
            mgr_rows_cache[mgr_sid].append(mgr_new_row)
            assigned_delta_by_row[mgr_row_num] = assigned_delta_by_row.get(mgr_row_num, 0) + 1

        updates_by_sid.setdefault(ie_sid, []).append({"range": f"{clr_col}{ie_rnum}", "values": [[now_ist]]})
        completed_delta_by_row[ie_idx] = completed_delta_by_row.get(ie_idx, 0) + 1
        cleared_count += 1

        mgr_link = _build_sheet_hyperlink(mgr_sid, mgr_name)
        u_own = _clean(padded_ie[IE_IDX_CURATION_REQ]).lower() != "not required"
        v_own = _clean(padded_ie[IE_IDX_CDP_REQ]).lower() != "not required"
        link_det = main_link_updates.setdefault(dkey, {"bi": "", "bj": ""})
        if u_own or not v_own:
            link_det["bi"] = mgr_link
        if v_own:
            link_det["bj"] = mgr_link

    if main_link_updates:
        cur_col = _col_letter(OP_IDX_CURATION_SHEET)
        cdp_col = _col_letter(OP_IDX_CDP_SHEET)
        st_col = _col_letter(OP_IDX_MANUAL_STATUS)
        for t_sid in _get_target_main_sheet_ids(main_sheet_id):
            try:
                sh_main = await _open_by_key_with_failover(agc, t_sid)
                ws_main = await sh_main.worksheet(MAIN_CONSOLE_TAB_NAME)
                main_rows = await _ws_get_all_values(ws_main)
                m_batch: List[Dict[str, Any]] = []
                for r_i, mr in enumerate(main_rows[2:], start=3):
                    dk = _clean(mr[OP_IDX_DOMAIN] if len(mr) > OP_IDX_DOMAIN else "").lower()
                    det = main_link_updates.get(dk)
                    if not det:
                        continue
                    if det["bi"]:
                        m_batch.append({"range": f"{cur_col}{r_i}", "values": [[det["bi"]]]})
                    if det["bj"]:
                        m_batch.append({"range": f"{cdp_col}{r_i}", "values": [[det["bj"]]]})
                    m_batch.append({"range": f"{st_col}{r_i}", "values": [[STATUS_ESCALATED]]})
                if m_batch:
                    await ws_main.batch_update(m_batch, value_input_option="USER_ENTERED")
            except Exception as err:
                logging.warning(f"IE Escalation: Main sheet update failed ({t_sid}): {err}")

    return updates_by_sid, assigned_delta_by_row, completed_delta_by_row, cleared_count


async def _sync_rejected_ie_rows_to_main_sheet(
    agc: Any,
    rejected_items: Iterable[Any],
    now_ist: str,
    main_sheet_id: str = "",
) -> int:
    rejected_meta: Dict[str, Dict[str, str]] = {}
    for item in rejected_items or []:
        if isinstance(item, (list, tuple)):
            dom = _ie_col(item, IE_IDX_DOMAIN, 1).lower()
            dp_id = _ie_col(item, IE_IDX_PROFILE_ID, 2)
            comment = _ie_col(item, IE_IDX_FUNNEL_COMMENTS, 23)
            src_fid_ie = _clean(item[2] if len(item) > 2 else "")
            fg_id_ie = _clean(item[4] if len(item) > 4 else "")
            f_id_ie = _clean(item[6] if len(item) > 6 else "")
        else:
            dom = _clean(item).lower()
            dp_id = ""
            comment = ""
            src_fid_ie = fg_id_ie = f_id_ie = ""
        if dom:
            rejected_meta[dom] = {
                "dp_id": dp_id,
                "comment": comment,
                "src_fid": src_fid_ie,
                "fg_id": fg_id_ie,
                "f_id": f_id_ie,
            }

    if not rejected_meta:
        return 0

    write_apis_enabled = os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true"
    st_col = _col_letter(OP_IDX_MANUAL_STATUS)
    pub_col = _col_letter(OP_IDX_PUBLISHED_STATUS)
    err_col = _col_letter(COL_ERROR_REASON)
    cnt = 0
    snooze_targets: List[Tuple[str, str, str, str, str, str]] = []
    matched_in_main: set = set()

    for t_sid in _get_target_main_sheet_ids(main_sheet_id):
        try:
            sh_main = await _open_by_key_with_failover(agc, t_sid)
            ws_main = await sh_main.worksheet(MAIN_CONSOLE_TAB_NAME)
            main_rows = await _ws_get_all_values(ws_main)
            updates: List[Dict[str, Any]] = []
            for r_i, mr in enumerate(main_rows[2:], start=3):
                dk = _clean(mr[OP_IDX_DOMAIN] if len(mr) > OP_IDX_DOMAIN else "").lower()
                if not dk or dk not in rejected_meta:
                    continue
                matched_in_main.add(dk)
                meta = rejected_meta[dk]
                prof_id = _clean(mr[OP_IDX_PROFILE_ID] if len(mr) > OP_IDX_PROFILE_ID else "") or meta["dp_id"]
                comment_text = meta["comment"] or "Rejected by Manager (90-day snooze)"
                src_fid = _clean(mr[2] if len(mr) > 2 else "") or meta["src_fid"]
                fg_id = _clean(mr[4] if len(mr) > 4 else "") or meta["fg_id"]
                f_id = _clean(mr[6] if len(mr) > 6 else "") or meta["f_id"]
                if prof_id:
                    snooze_targets.append((dk, prof_id, comment_text, src_fid, fg_id, f_id))
                updates.append({"range": f"{st_col}{r_i}", "values": [["Rejected"]]})
                updates.append({"range": f"{pub_col}{r_i}", "values": [["Rejected"]]})
                updates.append({"range": f"{err_col}{r_i}", "values": [[comment_text]]})
                updates.append({"range": f"{_col_letter(COL_ENGINE_CLEARED_TIME)}{r_i}", "values": [[now_ist]]})
                cnt += 1
            if updates:
                await ws_main.batch_update(updates, value_input_option="USER_ENTERED")
        except Exception as err:
            logging.warning(f"IE Reject Sync error ({t_sid}): {err}")

    # Also snooze domains cleared from Main Sheet at midnight when dp_id is present on the Manager row
    for dk, meta in rejected_meta.items():
        if dk not in matched_in_main and meta.get("dp_id"):
            snooze_targets.append((
                dk,
                meta["dp_id"],
                meta.get("comment") or "Rejected by Manager (90-day snooze)",
                meta.get("src_fid", ""),
                meta.get("fg_id", ""),
                meta.get("f_id", ""),
            ))

    if write_apis_enabled and snooze_targets:
        import aiohttp
        from common.pipeline_engine import TRACXN_CLIENT, TRACXN_KEY_MANAGER, WriteAPI_Domain_Funnel_async

        cf_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if TRACXN_CLIENT else "5dc559138787070a80be21ba"
        tok = ""
        if TRACXN_CLIENT is not None and hasattr(TRACXN_CLIENT, "_acquire_token"):
            tok = await TRACXN_CLIENT._acquire_token()
        elif TRACXN_KEY_MANAGER is not None and hasattr(TRACXN_KEY_MANAGER, "acquire"):
            tok = await TRACXN_KEY_MANAGER.acquire()

        async with aiohttp.ClientSession() as http_sess:
            for dk, prof_id, comment_text, src_fid, fg_id, f_id in snooze_targets:
                eff_fid = src_fid if (src_fid and src_fid != "-") else cf_fid
                try:
                    await WriteAPI_Domain_Funnel_async(
                        prof_id, eff_fid, fg_id or None, f_id or None, eff_fid, "SNOOZED", comment_text, tok, session=http_sess, snooze_days="90"
                    )
                except Exception as snz_err:
                    logging.warning(f"IE Reject Snooze error for {dk} ({prof_id}): {snz_err}")

    return cnt


async def sync_ie_clear_times(
    agc: Any,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
    now_ist: str = "",
    main_sheet_id: str = "",
    cycle_ctx: Optional[IECycleContext] = None,
) -> int:
    if not now_ist:
        now_ist = get_ist_now_str()
    agc = await _ensure_agc(agc)
    _, _, entries = await _load_roster_entries(
        agc, roster_sheet_id=roster_sheet_id, include_out=True, require_capability=False, cycle_ctx=cycle_ctx
    )
    if not entries:
        return 0

    ws_by_sid: Dict[str, Any] = {}
    rows_by_sid: Dict[str, List[List[Any]]] = {}
    updates_by_sid: Dict[str, List[Dict[str, Any]]] = {}
    assigned_delta_by_row: Dict[int, int] = {}
    completed_delta_by_row: Dict[int, int] = {}
    pending_done_items: List[Tuple[int, str, Any, int, List[Any], bool, bool]] = []
    pending_escalations: List[Tuple[int, str, Any, int, List[Any], Dict[str, Any]]] = []
    pending_rejections: List[Tuple[int, str, Any, int, List[Any]]] = []

    for entry in entries:
        idx = entry["row_number"]
        avail = entry.get("availability", "")
        esc_avail = entry.get("escalation_availability", "")
        if avail and avail != "in" and esc_avail != "in" and entry["assigned_count"] <= entry["completed_count"]:
            continue
        sid = entry["sheet_id"]
        if not sid:
            continue
        try:
            if cycle_ctx is not None:
                _sh, ws, rows = await cycle_ctx.get_worksheet_and_rows(agc, sid, IE_CONSOLE_TAB_NAME)
            else:
                target = await _open_by_key_with_failover(agc, sid)
                ws = await target.worksheet(IE_CONSOLE_TAB_NAME)
                rows = [list(r) for r in await _ws_get_all_values(ws)]
            ws_by_sid[sid] = ws
            rows_by_sid[sid] = rows
            for r_num, row in enumerate(rows[2:], 3):
                domain = _ie_col(row, IE_IDX_DOMAIN, 1)
                clear_time = _ie_col(row, IE_IDX_CLEAR_TIME, 5)
                col_cur = _ie_col(row, IE_IDX_CURATION_REQ, 20).lower()
                col_cdp = _ie_col(row, IE_IDX_CDP_REQ, 21).lower()
                col_st = _ie_col(row, IE_IDX_MANUAL_STATUS, 22).lower()
                if not domain or clear_time:
                    continue

                if col_st == "escalated":
                    needs_cur = col_cur != "not required"
                    needs_comp = col_cdp != "not required"
                    eligible_mgrs = [
                        m for m in entries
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

                if col_st == "reject":
                    if entry.get("is_manager"):
                        pending_rejections.append((idx, sid, ws, r_num, row))
                    else:
                        logging.warning(
                            f"IE Sync: Ignoring unauthorized 'Reject' on non-manager sheet {entry['name']} ({sid}) row {r_num}."
                        )
                    continue

                is_done = (col_st == "done") or (
                    not col_st
                    and col_cur in ("done", "not required")
                    and col_cdp in ("done", "not required")
                    and ("done" in (col_cur, col_cdp))
                )
                if is_done:
                    w_done = (col_st == "done")
                    cur_done = (col_cur == "done") or (w_done and col_cur != "not required")
                    cdp_done = (col_cdp == "done") or (w_done and col_cdp != "not required")
                    pending_done_items.append((idx, sid, ws, r_num, row, cur_done, cdp_done))
        except Exception as err:
            log_fn = logging.debug if (avail and avail != "in" and esc_avail != "in") else logging.warning
            log_fn(f"IE Clear Time Sync: Error on row {idx} ({sid}): {type(err).__name__}: {err!r}")

    def _mark_virtual_row(v_sid: str, v_rnum: int, col_idx: int, val: str) -> None:
        v_rows = rows_by_sid.get(v_sid)
        if not v_rows or v_rnum - 1 >= len(v_rows):
            return
        v_row = list(v_rows[v_rnum - 1])
        if len(v_row) <= col_idx:
            v_row.extend([""] * (col_idx + 1 - len(v_row)))
        v_row[col_idx] = val
        v_rows[v_rnum - 1] = v_row

    clr_col = _col_letter(IE_IDX_CLEAR_TIME)
    st_col = _col_letter(IE_IDX_MANUAL_STATUS)
    cleared = 0
    if pending_done_items:
        validation_out: Dict[str, Tuple[bool, bool]] = {}
        await sync_completed_ie_rows_to_main_sheet(
            agc,
            [item[4] for item in pending_done_items],
            main_sheet_id=main_sheet_id,
            validation_out=validation_out,
        )
        for idx, sid, _ws, r_num, row, cur_done, cdp_done in pending_done_items:
            dkey = _ie_col(row, IE_IDX_DOMAIN, 1).lower()
            # Default to (False, False) when domain wasn't synced or publish failed so Clear Time is never stamped prematurely!
            cur_ok, comp_ok = validation_out.get(dkey, (False, False))
            if (cur_done and not cur_ok) or (cdp_done and not comp_ok):
                if dkey in validation_out:
                    updates_by_sid.setdefault(sid, []).append({"range": f"{st_col}{r_num}", "values": [[STATUS_PENDING]]})
                    _mark_virtual_row(sid, r_num, IE_IDX_MANUAL_STATUS, STATUS_PENDING)
                continue
            updates_by_sid.setdefault(sid, []).append({"range": f"{clr_col}{r_num}", "values": [[now_ist]]})
            _mark_virtual_row(sid, r_num, IE_IDX_CLEAR_TIME, now_ist)
            completed_delta_by_row[idx] = completed_delta_by_row.get(idx, 0) + 1
            cleared += 1

    if pending_rejections:
        await _sync_rejected_ie_rows_to_main_sheet(agc, [item[4] for item in pending_rejections], now_ist, main_sheet_id=main_sheet_id)
        for idx, sid, _ws, r_num, _row in pending_rejections:
            updates_by_sid.setdefault(sid, []).append({"range": f"{clr_col}{r_num}", "values": [[now_ist]]})
            _mark_virtual_row(sid, r_num, IE_IDX_CLEAR_TIME, now_ist)
            completed_delta_by_row[idx] = completed_delta_by_row.get(idx, 0) + 1
            cleared += 1

    if pending_escalations:
        esc_updates, esc_assign, esc_comp, esc_cleared = await _apply_escalations_to_managers(
            agc, ws_by_sid, pending_escalations, now_ist, main_sheet_id=main_sheet_id, rows_by_sid=rows_by_sid
        )
        for esid, elist in esc_updates.items():
            updates_by_sid.setdefault(esid, []).extend(elist)
        for _ie_i, _ie_s, _ws_ie, ie_rnum, _row, _mgr in pending_escalations:
            _mark_virtual_row(_ie_s, ie_rnum, IE_IDX_CLEAR_TIME, now_ist)
        for erow, edelta in esc_assign.items():
            assigned_delta_by_row[erow] = assigned_delta_by_row.get(erow, 0) + edelta
        for erow, edelta in esc_comp.items():
            completed_delta_by_row[erow] = completed_delta_by_row.get(erow, 0) + edelta
        cleared += esc_cleared

    for sid, batch in updates_by_sid.items():
        if batch and sid in ws_by_sid:
            await ws_by_sid[sid].batch_update(batch, value_input_option="USER_ENTERED")

    absolute_counts_by_row: Dict[int, Tuple[int, int]] = {}
    for entry in entries:
        sid = entry.get("sheet_id")
        rnum = entry["row_number"]
        if sid and sid in rows_by_sid:
            tot_c, done_c = _count_sheet_totals_from_rows(
                rows_by_sid[sid], is_manager=bool(entry.get("is_manager"))
            )
            if (
                rnum in assigned_delta_by_row
                or rnum in completed_delta_by_row
                or tot_c != entry.get("assigned_count", 0)
                or done_c != entry.get("completed_count", 0)
            ):
                absolute_counts_by_row[rnum] = (tot_c, done_c)

    if assigned_delta_by_row or completed_delta_by_row or absolute_counts_by_row:
        await increment_ie_roster_counts(
            agc,
            assigned_delta_by_row,
            completed_delta_by_row=completed_delta_by_row,
            roster_sheet_id=roster_sheet_id,
            absolute_counts_by_row=absolute_counts_by_row,
        )

    return cleared


async def sync_completed_ie_rows_to_main_sheet(
    agc: Any,
    completed_rows: List[List[Any]],
    *,
    main_sheet_id: str = "",
    validation_out: Optional[Dict[str, Tuple[bool, bool]]] = None,
) -> int:
    """
    Sync completed 37-col IE Console rows back to their originating 67-col Main Sheet(s).
    Executes Tracxn movements + CPT Publish API FIRST, marks Published Status + TDP ID,
    then pushes Published domains to SS `FWD` (`gid=2004192350`) and stamps SS Handoff.
    """
    if not completed_rows:
        return 0

    agc = await _ensure_agc(agc)
    # Aggregate multiple IE rows per domain so concurrent Curation + CDP IE finishes NEVER overwrite each other!
    ie_rows_by_dom: Dict[str, List[List[Any]]] = {}
    for ir in completed_rows:
        dom = _ie_col(ir, IE_IDX_DOMAIN, 1).lower()
        if dom:
            ie_rows_by_dom.setdefault(dom, []).append(list(ir))
    if not ie_rows_by_dom:
        return 0

    from common.cpt_extractor import compute_cdp_needs_manual, execute_cpt_write_api, format_ie_address_and_phone
    from common.ss_handoff import push_published_domains_to_ss
    import aiohttp

    write_apis_enabled = os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() == "true"
    total_synced = 0

    async with aiohttp.ClientSession() as http_sess:
        for t_sid in _get_target_main_sheet_ids(main_sheet_id):
            try:
                sh = await _open_by_key_with_failover(agc, t_sid)
                ws = await sh.worksheet(MAIN_CONSOLE_TAB_NAME)
                main_rows = await _ws_get_all_values(ws)
            except Exception as err:
                logging.warning(f"IE Sync: Could not open Main Sheet {t_sid}: {err}")
                continue

            updates: List[Dict[str, Any]] = []
            newly_published_records: List[Dict[str, str]] = []
            pub_row_nums_by_dom: Dict[str, int] = {}

            for r_idx, raw_m_row in enumerate(main_rows[2:], start=3):
                m_row = (list(raw_m_row) + [""] * OP_SCHEMA_COL_COUNT)[:OP_SCHEMA_COL_COUNT]
                dom = _clean(m_row[OP_IDX_DOMAIN]).lower()
                if not dom or dom not in ie_rows_by_dom:
                    continue
                if _clean(m_row[OP_IDX_PUBLISHED_STATUS]).lower() == "rejected":
                    continue

                ie_rows_for_dom = ie_rows_by_dom[dom]
                cur_done = False
                comp_done = False
                for ie_row in ie_rows_for_dom:
                    col_cur = _ie_col(ie_row, IE_IDX_CURATION_REQ, 20).lower()
                    col_cdp = _ie_col(ie_row, IE_IDX_CDP_REQ, 21).lower()
                    w_done = (_ie_col(ie_row, IE_IDX_MANUAL_STATUS, 22).lower() == "done")
                    row_cur_done = (col_cur == "done") or (w_done and col_cur != "not required")
                    row_comp_done = (col_cdp == "done") or (w_done and col_cdp != "not required")
                    cur_done = cur_done or row_cur_done
                    comp_done = comp_done or row_comp_done

                    def _ie_v(i37: int, i24: int, _r=ie_row) -> str:
                        rv = _ie_col(_r, i37, i24)
                        return "" if rv.lower() in ("manual - pending", "do not update") else rv

                    if row_cur_done:
                        sd_v = _ie_v(IE_IDX_SD, 6)
                        ld_v = _ie_v(IE_IDX_LD, 7)
                        if_name = _ie_v(IE_IDX_INDUSTRY_NAME, 8)
                        if_id = _ie_v(IE_IDX_INDUSTRY_ID, 9)
                        feed_name = _ie_v(IE_IDX_FEED_NAME, 10)
                        feed_id = _ie_v(IE_IDX_FEED_ID, 11)
                        if sd_v or ld_v:
                            m_row[OP_IDX_SD] = sd_v or m_row[OP_IDX_SD]
                            m_row[OP_IDX_LD] = ld_v or m_row[OP_IDX_LD]
                            updates.append({"range": f"{_col_letter(OP_IDX_SD)}{r_idx}:{_col_letter(OP_IDX_LD)}{r_idx}", "values": [[m_row[OP_IDX_SD], m_row[OP_IDX_LD]]]})
                        if if_name or if_id:
                            m_row[OP_IDX_IF_NAME] = if_name or m_row[OP_IDX_IF_NAME]
                            m_row[OP_IDX_IF_ID] = if_id or m_row[OP_IDX_IF_ID]
                            updates.append({"range": f"{_col_letter(OP_IDX_IF_NAME)}{r_idx}:{_col_letter(OP_IDX_IF_ID)}{r_idx}", "values": [[m_row[OP_IDX_IF_NAME], m_row[OP_IDX_IF_ID]]]})
                        if feed_name or feed_id:
                            m_row[OP_IDX_FEED_NAME] = feed_name or m_row[OP_IDX_FEED_NAME]
                            m_row[OP_IDX_FEED_ID] = feed_id or m_row[OP_IDX_FEED_ID]
                            updates.append({"range": f"{_col_letter(OP_IDX_FEED_NAME)}{r_idx}:{_col_letter(OP_IDX_FEED_ID)}{r_idx}", "values": [[m_row[OP_IDX_FEED_NAME], m_row[OP_IDX_FEED_ID]]]})
                            # Resolve Publish Funnel Name & ID from FeedNameFunnelMap after manual Curation
                            if not _clean(m_row[OP_IDX_PUB_FUNNEL_ID]):
                                try:
                                    from common import pipeline_engine as _pe_ie
                                    _fmap_ie = getattr(_pe_ie, "config_feed_name_funnel_map", None) or ((getattr(_pe_ie, "_RUN_CACHE", {}) or {}).get("feed_mappings") or {}).get("FeedNameFunnelMap") or {}
                                    _fn_k = _clean(m_row[OP_IDX_FEED_NAME])
                                    _frow_ie = _fmap_ie.get(_fn_k) or _fmap_ie.get(_fn_k.lower())
                                    if isinstance(_frow_ie, (list, tuple)) and len(_frow_ie) > 6:
                                        _pf_nm = _clean(_frow_ie[5])
                                        _pf_id = _clean(_frow_ie[6])
                                        if _pf_nm or _pf_id:
                                            m_row[OP_IDX_PUB_FUNNEL_NAME] = _pf_nm or m_row[OP_IDX_PUB_FUNNEL_NAME]
                                            m_row[OP_IDX_PUB_FUNNEL_ID] = _pf_id or m_row[OP_IDX_PUB_FUNNEL_ID]
                                            updates.append({"range": f"{_col_letter(OP_IDX_PUB_FUNNEL_NAME)}{r_idx}:{_col_letter(OP_IDX_PUB_FUNNEL_ID)}{r_idx}", "values": [[m_row[OP_IDX_PUB_FUNNEL_NAME], m_row[OP_IDX_PUB_FUNNEL_ID]]]})
                                except Exception:
                                    pass
                        if _clean(m_row[OP_IDX_SD]) and _clean(m_row[OP_IDX_LD]) and _clean(m_row[OP_IDX_IF_ID]) and _clean(m_row[OP_IDX_FEED_ID]):
                            if not _clean(m_row[OP_IDX_FEED_VERIFICATION]) or _clean(m_row[OP_IDX_FEED_VERIFICATION]).lower().startswith("no"):
                                m_row[OP_IDX_FEED_VERIFICATION] = "Yes (Manual)"
                                updates.append({"range": f"{_col_letter(OP_IDX_FEED_VERIFICATION)}{r_idx}", "values": [["Yes (Manual)"]]})

                    if row_comp_done:
                        cdp_pairs = [
                            (OP_IDX_COMPANY_NAME, IE_IDX_COMPANY_NAME, 12),
                            (OP_IDX_FY, IE_IDX_FY, 13),
                            (OP_IDX_LOGO, IE_IDX_LOGO, 14),
                            (OP_IDX_ADDRESS, IE_IDX_ADDRESS, 15),
                            (OP_IDX_LINKEDIN, IE_IDX_LINKEDIN, 16),
                            (OP_IDX_SOCIAL_MEDIA, IE_IDX_SOCIAL_MEDIA, 17),
                            (OP_IDX_EMAIL, IE_IDX_EMAIL, 18),
                            (OP_IDX_PHONE, IE_IDX_PHONE, 19),
                        ]
                        for m_i, i37, i24 in cdp_pairs:
                            v = _ie_v(i37, i24)
                            if v:
                                m_row[m_i] = v
                        if _clean(m_row[OP_IDX_ADDRESS]) or _clean(m_row[OP_IDX_PHONE]):
                            fmt_addr, fmt_phone = await format_ie_address_and_phone(
                                http_sess, domain=dom, address=_clean(m_row[OP_IDX_ADDRESS]), phone=_clean(m_row[OP_IDX_PHONE])
                            )
                            if fmt_addr:
                                m_row[OP_IDX_ADDRESS] = fmt_addr
                            if _clean(m_row[OP_IDX_PHONE]):
                                m_row[OP_IDX_PHONE] = fmt_phone
                        updates.append({
                            "range": f"{_col_letter(OP_IDX_COMPANY_NAME)}{r_idx}:{_col_letter(OP_IDX_PHONE)}{r_idx}",
                            "values": [m_row[OP_IDX_COMPANY_NAME:OP_IDX_PHONE + 1]],
                        })

                merged_cdp = {
                    "company_name": m_row[OP_IDX_COMPANY_NAME],
                    "fy": m_row[OP_IDX_FY],
                    "logo": m_row[OP_IDX_LOGO],
                    "address": m_row[OP_IDX_ADDRESS],
                    "linkedin": m_row[OP_IDX_LINKEDIN],
                    "social_media": m_row[OP_IDX_SOCIAL_MEDIA],
                    "email": m_row[OP_IDX_EMAIL],
                    "phone": m_row[OP_IDX_PHONE],
                    "sd": _clean(m_row[OP_IDX_SD]),
                    "ld": _clean(m_row[OP_IDX_LD]),
                }
                cdp_complete = not compute_cdp_needs_manual(merged_cdp)
                cur_complete = bool(_clean(m_row[OP_IDX_SD]) and _clean(m_row[OP_IDX_LD]) and _clean(m_row[OP_IDX_IF_ID]) and _clean(m_row[OP_IDX_FEED_ID]))

                cpt_write_verified = False
                if write_apis_enabled and _clean(m_row[OP_IDX_PROFILE_ID]) and cur_complete:
                    try:
                        # Execute remaining Discovery Actions (CF->IF, Feed Assoc, IF->PF, Hashtags) as soon as Curation finishes
                        from common.pipeline_engine import (
                            TRACXN_CLIENT,
                            TRACXN_KEY_MANAGER,
                            WriteAPI_Domain_Funnel_async,
                            sync_post_movement_hashtags_async,
                        )
                        dp_id = _clean(m_row[OP_IDX_PROFILE_ID])
                        cf_st_now = _clean(m_row[OP_IDX_CF_IF_STATUS]).upper()
                        pf_st_now = _clean(m_row[OP_IDX_IF_PF_STATUS]).upper()
                        tok_ie = ""
                        if TRACXN_CLIENT is not None and hasattr(TRACXN_CLIENT, "_acquire_token"):
                            tok_ie = await TRACXN_CLIENT._acquire_token()
                        elif TRACXN_KEY_MANAGER is not None and hasattr(TRACXN_KEY_MANAGER, "get_token"):
                            tok_ie = TRACXN_KEY_MANAGER.get_token()

                        if tok_ie and (cf_st_now != "DONE" or pf_st_now != "DONE"):
                            src_fid = _clean(m_row[2]) or getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba")
                            fg_id = _clean(m_row[4])
                            f_id = _clean(m_row[6])
                            ind_fid = _clean(m_row[OP_IDX_IF_ID])
                            pub_fid = _clean(m_row[OP_IDX_PUB_FUNNEL_ID])
                            feed_id_v = _clean(m_row[OP_IDX_FEED_ID])
                            ts_mv = get_ist_now_str()
                            if cf_st_now != "DONE" and ind_fid:
                                mv_cf = await WriteAPI_Domain_Funnel_async(
                                    dp_id, src_fid, fg_id, f_id, ind_fid, "MOVED_OUT", "Manual IE curated CF->IF", tok_ie, session=http_sess
                                )
                                if str(mv_cf).strip().upper() in ("TRUE", "DONE"):
                                    m_row[OP_IDX_CF_IF_STATUS] = "DONE"
                                    m_row[OP_IDX_CF_IF_TIME] = ts_mv
                                    updates.append({"range": f"{_col_letter(OP_IDX_CF_IF_STATUS)}{r_idx}:{_col_letter(OP_IDX_CF_IF_TIME)}{r_idx}", "values": [["DONE", ts_mv]]})
                            if feed_id_v and TRACXN_CLIENT is not None:
                                await TRACXN_CLIENT.associate_feed_to_company(http_sess, dp_id, feed_id_v)
                            if pf_st_now != "DONE" and ind_fid and pub_fid:
                                mv_pf = await WriteAPI_Domain_Funnel_async(
                                    dp_id, ind_fid, None, None, pub_fid, "MOVED_OUT", "Manual IE curated IF->PF", tok_ie, session=http_sess, is_pf_move=True
                                )
                                if str(mv_pf).strip().upper() in ("TRUE", "DONE"):
                                    m_row[OP_IDX_IF_PF_STATUS] = "DONE"
                                    m_row[OP_IDX_IF_PF_TIME] = ts_mv
                                    updates.append({"range": f"{_col_letter(OP_IDX_IF_PF_STATUS)}{r_idx}:{_col_letter(OP_IDX_IF_PF_TIME)}{r_idx}", "values": [["DONE", ts_mv]]})
                            t_if, t_pf, t_disc, _ = await sync_post_movement_hashtags_async(
                                dom, m_row[OP_IDX_CF_IF_STATUS], m_row[OP_IDX_IF_PF_STATUS],
                                "", "", "", industry_funnel_id=ind_fid, token=tok_ie, session=http_sess
                            )
                            from common.sr_integration import merge_sr_and_discovery_hashtags
                            existing_t = [t.strip() for t in _clean(m_row[OP_IDX_HASHTAGS_ADDED]).split(",") if t.strip()]
                            merged_t = merge_sr_and_discovery_hashtags(
                                existing_t, m_row[OP_IDX_SD], m_row[OP_IDX_LD],
                                m_row[OP_IDX_CF_IF_STATUS], m_row[OP_IDX_IF_PF_STATUS],
                                tag_status_if=t_if, tag_status_pf=t_pf, tag_status_discovery=t_disc,
                            )
                            m_row[OP_IDX_HASHTAGS_ADDED] = ", ".join(merged_t)
                            updates.append({"range": f"{_col_letter(OP_IDX_HASHTAGS_ADDED)}{r_idx}", "values": [[m_row[OP_IDX_HASHTAGS_ADDED]]]})

                        if cdp_complete:
                            tags_list = [t.strip() for t in _clean(m_row[OP_IDX_HASHTAGS_ADDED]).split(",") if t.strip()]
                            cpt_out = await execute_cpt_write_api(
                                session=http_sess,
                                domain=dom,
                                domain_profile_id=dp_id,
                                cdp_data=merged_cdp,
                                publish_eligible=True,
                                hashtags=tags_list or None,
                            )
                            cpt_st = str(cpt_out.get("status") or "")
                            cpt_write_verified = bool(cpt_out.get("ok")) and cpt_st in ("UPDATED", "PUBLISHED", "ALREADY_PUBLISHED")
                    except Exception as cpt_err:
                        logging.warning(f"IE Sync: CPT write error for {dom}: {cpt_err}")
                elif write_apis_enabled and _clean(m_row[OP_IDX_PROFILE_ID]) and comp_done and cdp_complete:
                    try:
                        tags_list = [t.strip() for t in _clean(m_row[OP_IDX_HASHTAGS_ADDED]).split(",") if t.strip()]
                        await execute_cpt_write_api(
                            session=http_sess,
                            domain=dom,
                            domain_profile_id=_clean(m_row[OP_IDX_PROFILE_ID]),
                            cdp_data=merged_cdp,
                            publish_eligible=False,
                            hashtags=tags_list or None,
                        )
                    except Exception as cpt_err:
                        logging.warning(f"IE Sync: partial CDP write error for {dom}: {cpt_err}")

                if validation_out is not None:
                    pub_ok = (cpt_write_verified or not write_apis_enabled) if (cur_complete and cdp_complete) else True
                    validation_out[dom] = (cur_complete and pub_ok, cdp_complete and pub_ok)

                if cur_complete and cdp_complete and (cpt_write_verified or not write_apis_enabled):
                    updates.append({"range": f"{_col_letter(OP_IDX_PUBLISHED_STATUS)}{r_idx}", "values": [["Published"]]})
                    updates.append({"range": f"{_col_letter(OP_IDX_MANUAL_WORK)}{r_idx}", "values": [["Done"]]})
                    updates.append({"range": f"{_col_letter(COL_ENGINE_CLEARED_TIME)}{r_idx}", "values": [[get_ist_now_str()]]})
                    pub_row_nums_by_dom[dom] = r_idx
                    newly_published_records.append({
                        "domain": _clean(m_row[OP_IDX_DOMAIN]),
                        "domain_profile_id": _clean(m_row[OP_IDX_PROFILE_ID]),
                        "sd": _clean(m_row[OP_IDX_SD]),
                        "ld": _clean(m_row[OP_IDX_LD]),
                        "feed": _clean(m_row[OP_IDX_FEED_NAME]),
                        "feed_id": _clean(m_row[OP_IDX_FEED_ID]),
                        "tdp_id": "",
                        "curation_type": _clean(m_row[OP_IDX_CURATION_TYPE]),
                    })
                total_synced += 1

            if updates:
                await ws.batch_update(updates, value_input_option="USER_ENTERED")
            if newly_published_records:
                try:
                    await push_published_domains_to_ss(newly_published_records, session=http_sess, agc=agc)
                except Exception as ss_err:
                    logging.warning(f"IE Sync: SS Console handoff error ({t_sid}): {ss_err}")

    return total_synced


def _is_non_p0_feed_yes_cpt_eligible(row: List[str]) -> bool:
    """Allows Non-P0 rows into CPT - Manual when Feed Check == Yes and min publish CDP is missing."""
    from common.cdp_rules import has_min_publish_cdp
    fv = _clean(row[OP_IDX_FEED_VERIFICATION] if len(row) > OP_IDX_FEED_VERIFICATION else "").lower()
    mw = _clean(row[OP_IDX_MANUAL_WORK] if len(row) > OP_IDX_MANUAL_WORK else "").upper()
    if not fv.startswith("yes") or mw != "CPT - MANUAL":
        return False
    return not has_min_publish_cdp({
        "company_name": _clean(row[OP_IDX_COMPANY_NAME] if len(row) > OP_IDX_COMPANY_NAME else ""),
        "logo": _clean(row[OP_IDX_LOGO] if len(row) > OP_IDX_LOGO else ""),
        "fy": _clean(row[OP_IDX_FY] if len(row) > OP_IDX_FY else ""),
        "address": _clean(row[OP_IDX_ADDRESS] if len(row) > OP_IDX_ADDRESS else ""),
        "linkedin": _clean(row[OP_IDX_LINKEDIN] if len(row) > OP_IDX_LINKEDIN else ""),
    })


def _is_non_p0_escalated_eligible(row: List[str]) -> bool:
    """Allows ALL ESCALATED rows (IF 23 / ESCALATED / Feed ESCALATED / CF->IF ESCALATED) into Discovery - Manual."""
    from common.cdp_integration import is_escalated_case
    from common.schema_constants import OP_IDX_FEED_NUM, OP_IDX_IF_NUM
    mw = _clean(row[OP_IDX_MANUAL_WORK] if len(row) > OP_IDX_MANUAL_WORK else "").upper()
    if mw != "DISCOVERY - MANUAL":
        return False
    if_num = _clean(row[OP_IDX_IF_NUM] if len(row) > OP_IDX_IF_NUM else "")
    feed_num = _clean(row[OP_IDX_FEED_NUM] if len(row) > OP_IDX_FEED_NUM else "")
    cf_st = _clean(row[OP_IDX_CF_IF_STATUS] if len(row) > OP_IDX_CF_IF_STATUS else "")
    return is_escalated_case(if_num, feed_num, cf_st)


async def dispatch_pending_ie_from_main_sheet(
    agc: Any,
    main_sheet_id: str = "",
    start_row: int = 3,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
    cycle_ctx: Optional[IECycleContext] = None,
) -> Dict[str, Any]:
    """
    Scan Main Sheet(s) (`CF_IF_Engine_Database`) for Manual Work == 'Yes', filter strictly
    to P0 payloads (`is_p0_payload`), skip non-P0 rows, and dispatch P0 batches to 37-col IE sheets.
    """
    agc = await _ensure_agc(agc)
    combined = {"assigned_curation": 0, "assigned_company": 0, "assigned_domains": [], "assigned_details": {}}

    for t_sid in _get_target_main_sheet_ids(main_sheet_id):
        try:
            if cycle_ctx is not None:
                sh, ws, all_rows = await cycle_ctx.get_worksheet_and_rows(agc, t_sid, MAIN_CONSOLE_TAB_NAME)
            else:
                sh = await _open_by_key_with_failover(agc, t_sid)
                ws = await sh.worksheet(MAIN_CONSOLE_TAB_NAME)
                all_rows = await _ws_get_all_values(ws)
        except Exception as err:
            logging.warning(f"IE Dispatch: Could not read Main Sheet {t_sid}: {err}")
            continue

        try:
            from common.ss_handoff import extract_published_records_from_main_rows, push_published_domains_to_ss
            pub_recs = extract_published_records_from_main_rows(all_rows[max(start_row - 1, 0):])
            if pub_recs:
                await push_published_domains_to_ss(pub_recs, agc=agc)
        except Exception as ss_err:
            logging.warning(f"IE Dispatch Monitor: SS handoff sweep error ({t_sid}): {ss_err}")

        candidates: List[Dict[str, Any]] = []
        row_meta_by_dom: Dict[str, Dict[str, Any]] = {}
        rec_by_dom: Dict[str, Dict[str, Any]] = {}
        skip_updates: List[Dict[str, Any]] = []
        mw_col = _col_letter(OP_IDX_MANUAL_WORK)

        for idx, row in enumerate(all_rows[max(start_row - 1, 0):], start=start_row):
            if not row or not _clean(row[OP_IDX_DOMAIN]):
                continue
            mw = _clean(row[OP_IDX_MANUAL_WORK] if len(row) > OP_IDX_MANUAL_WORK else "").upper()
            pub_st = _clean(row[OP_IDX_PUBLISHED_STATUS] if len(row) > OP_IDX_PUBLISHED_STATUS else "").lower()
            needs_dispatch = mw == "YES" or mw.startswith(("DISCOVERY", "SR", "CPT"))
            if not needs_dispatch or pub_st in ("published", "already_published", "rejected", "snoozed"):
                continue

            # Allow P0 payloads, Non-P0 Feed Check == "Yes" (CPT - Manual), OR any ESCALATED case (Discovery - Manual)
            _row_is_p0 = is_p0_payload(row)
            if not _row_is_p0 and not _is_non_p0_feed_yes_cpt_eligible(row) and not _is_non_p0_escalated_eligible(row):
                skip_updates.append({"range": f"{mw_col}{idx}", "values": [["Skipped (Non-P0)"]]})
                continue

            dom = _clean(row[OP_IDX_DOMAIN])
            dkey = dom.lower()
            existing_bi = _clean(row[OP_IDX_CURATION_SHEET] if len(row) > OP_IDX_CURATION_SHEET else "")
            existing_bj = _clean(row[OP_IDX_CDP_SHEET] if len(row) > OP_IDX_CDP_SHEET else "")
            rec = {
                "domain": dom,
                "domain_profile_id": _clean(row[OP_IDX_PROFILE_ID] if len(row) > OP_IDX_PROFILE_ID else ""),
                "platform_link": _clean(row[OP_IDX_PLATFORM_LINK] if len(row) > OP_IDX_PLATFORM_LINK else ""),
                "input_cols": list(row[:17]),
                "manual_work": _clean(row[OP_IDX_MANUAL_WORK] if len(row) > OP_IDX_MANUAL_WORK else ""),
                "sd": _clean(row[OP_IDX_SD] if len(row) > OP_IDX_SD else ""),
                "ld": _clean(row[OP_IDX_LD] if len(row) > OP_IDX_LD else ""),
                "industry_name": _clean(row[OP_IDX_IF_NAME] if len(row) > OP_IDX_IF_NAME else ""),
                "industry_funnel_id": _clean(row[OP_IDX_IF_ID] if len(row) > OP_IDX_IF_ID else ""),
                "feed_name": _clean(row[OP_IDX_FEED_NAME] if len(row) > OP_IDX_FEED_NAME else ""),
                "feed_id": _clean(row[OP_IDX_FEED_ID] if len(row) > OP_IDX_FEED_ID else ""),
                "feed_verification": _clean(row[OP_IDX_FEED_VERIFICATION] if len(row) > OP_IDX_FEED_VERIFICATION else ""),
                "cf_if": _clean(row[OP_IDX_CF_IF_STATUS] if len(row) > OP_IDX_CF_IF_STATUS else ""),
                "if_pf": _clean(row[OP_IDX_IF_PF_STATUS] if len(row) > OP_IDX_IF_PF_STATUS else ""),
                "company_name": _clean(row[OP_IDX_COMPANY_NAME] if len(row) > OP_IDX_COMPANY_NAME else ""),
                "fy": _clean(row[OP_IDX_FY] if len(row) > OP_IDX_FY else ""),
                "logo": _clean(row[OP_IDX_LOGO] if len(row) > OP_IDX_LOGO else ""),
                "address": _clean(row[OP_IDX_ADDRESS] if len(row) > OP_IDX_ADDRESS else ""),
                "linkedin": _clean(row[OP_IDX_LINKEDIN] if len(row) > OP_IDX_LINKEDIN else ""),
                "social_media": _clean(row[OP_IDX_SOCIAL_MEDIA] if len(row) > OP_IDX_SOCIAL_MEDIA else ""),
                "email": _clean(row[OP_IDX_EMAIL] if len(row) > OP_IDX_EMAIL else ""),
                "phone": _clean(row[OP_IDX_PHONE] if len(row) > OP_IDX_PHONE else ""),
                "curation_type": _clean(row[OP_IDX_CURATION_TYPE] if len(row) > OP_IDX_CURATION_TYPE else ""),
                "existing_curation_sheet": existing_bi,
                "existing_company_sheet": existing_bj,
                "_is_p0": _row_is_p0,
            }
            candidates.append(rec)
            rec_by_dom[dkey] = rec
            row_meta_by_dom[dkey] = {
                "row_number": idx,
                "bi": existing_bi,
                "bj": existing_bj,
                "mw": rec["manual_work"],
            }

        if skip_updates:
            await ws.batch_update(skip_updates, value_input_option="USER_ENTERED")
        if not candidates:
            continue
        # Prioritize P0 rows strictly ahead of Non-P0 Feed Yes + Insufficient CDP rows
        candidates.sort(key=lambda r: (0 if r.get("_is_p0") else 1))

        async def _on_assigned(
            details: Dict[str, Dict[str, str]],
            _ws=ws,
            _rmap=row_meta_by_dom,
            _recs=rec_by_dom,
        ) -> None:
            ups: List[Dict[str, Any]] = []
            cur_col = _col_letter(OP_IDX_CURATION_SHEET)
            cdp_col = _col_letter(OP_IDX_CDP_SHEET)
            for dk, det in (details or {}).items():
                d_low = str(dk).strip().lower()
                meta = _rmap.get(d_low)
                rec = _recs.get(d_low)
                if not meta:
                    continue
                rnum = meta["row_number"]
                new_bi = _clean(det.get("curation")) or meta["bi"]
                new_bj = _clean(det.get("company")) or meta["bj"]
                meta["bi"] = new_bi
                meta["bj"] = new_bj
                if _clean(det.get("curation")):
                    ups.append({"range": f"{cur_col}{rnum}", "values": [[new_bi]]})
                if _clean(det.get("company")):
                    ups.append({"range": f"{cdp_col}{rnum}", "values": [[new_bj]]})
                needs_cur = _record_needs_curation(rec) if rec else bool(new_bi)
                needs_comp = _record_needs_company(rec) if rec else bool(new_bj)
                all_assigned = (not needs_cur or bool(new_bi)) and (not needs_comp or bool(new_bj))
                if all_assigned:
                    ups.append({"range": f"{mw_col}{rnum}", "values": [["Assigned"]]})
            if ups:
                await _ws.batch_update(ups, value_input_option="USER_ENTERED")

        res = await dispatch_manual_curation_batches(
            agc,
            candidates,
            on_sheet_assigned=_on_assigned,
            roster_sheet_id=roster_sheet_id,
            cycle_ctx=cycle_ctx,
        )
        combined["assigned_curation"] += res.get("assigned_curation", 0)
        combined["assigned_company"] += res.get("assigned_company", 0)
        combined["assigned_domains"].extend(res.get("assigned_domains", []))
        combined["assigned_details"].update(res.get("assigned_details", {}))

    return combined


async def cleanup_unexhausted_feed_rejections_from_ie_sheets(
    agc: Any,
    target_domains: Iterable[str],
    *,
    extra_curation_sheet_ids: Optional[Iterable[str]] = None,
    extra_curation_names: Optional[Iterable[str]] = None,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> Dict[str, Any]:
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
        and (e["assigned_count"] > 0 or e["availability"] == "in" or e["sheet_id"] in extra_sids or e["name"].lower() in extra_names)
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
            dom = _ie_col(ir, IE_IDX_DOMAIN, 1).lower()
            if not dom or dom not in target_doms:
                continue
            f_clr = _ie_col(ir, IE_IDX_CLEAR_TIME, 5)
            u_val = _ie_col(ir, IE_IDX_CURATION_REQ, 20).lower()
            w_val = _ie_col(ir, IE_IDX_MANUAL_STATUS, 22).lower()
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
            {"deleteDimension": {"range": {"sheetId": ws_id, "dimension": "ROWS", "startIndex": idx, "endIndex": idx + 1}}}
            for idx in sorted(del_indices, reverse=True)
        ]
        await _book_batch_update(sh_ie, {"requests": delete_reqs})

        tot_rows = 0
        done_rows = 0
        for r_idx, ir in enumerate(ie_rows[2:], start=2):
            if r_idx in del_index_set:
                continue
            dom = _ie_col(ir, IE_IDX_DOMAIN, 1)
            if not dom:
                continue
            tot_rows += 1
            f_clr = _ie_col(ir, IE_IDX_CLEAR_TIME, 5)
            w_val = _ie_col(ir, IE_IDX_MANUAL_STATUS, 22).lower()
            if f_clr or w_val == "done":
                done_rows += 1

        if tot_rows != entry["assigned_count"] or done_rows != entry["completed_count"]:
            rnum = entry["row_number"]
            roster_updates.append({"range": f"S{rnum}:T{rnum}", "values": [[tot_rows, done_rows]]})

    if roster_updates:
        await ws_roster.batch_update(roster_updates, value_input_option="USER_ENTERED")

    return {"removed_domains": removed_domains, "already_curated_done": already_curated_done, "roster_updates": len(roster_updates)}


async def sync_cdp_ie_rows_after_curation(
    agc: Any,
    updated_records_by_domain: Dict[str, Dict[str, str]],
    *,
    extra_company_sheet_ids: Optional[Iterable[str]] = None,
    extra_company_names: Optional[Iterable[str]] = None,
    roster_sheet_id: str = IE_ROSTER_SHEET_ID,
) -> int:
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
        and (e["assigned_count"] > 0 or e["availability"] == "in" or e["sheet_id"] in extra_sids or e["name"].lower() in extra_names)
    ]
    total_updated = 0
    seen_sids: set = set()
    rng_start = _col_letter(IE_IDX_SD)
    rng_end = _col_letter(IE_IDX_FEED_ID)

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
            dom = _ie_col(ir, IE_IDX_DOMAIN, 1).lower()
            if not dom or dom not in dom_map:
                continue
            f_clr = _ie_col(ir, IE_IDX_CLEAR_TIME, 5)
            w_val = _ie_col(ir, IE_IDX_MANUAL_STATUS, 22).lower()
            if f_clr or w_val == "done":
                continue
            rec = dom_map[dom]
            def _keep_or_set(new_v: str, idx_c: int) -> str:
                if _clean(new_v):
                    return _clean(new_v)
                cur = _clean(ir[idx_c] if len(ir) > idx_c else "")
                return "" if cur.lower() in ("manual - pending", "do not update") else cur
            row_vals = [
                _keep_or_set(rec.get("sd", ""), IE_IDX_SD),
                _keep_or_set(rec.get("ld", ""), IE_IDX_LD),
                _keep_or_set(rec.get("industry_name", ""), IE_IDX_INDUSTRY_NAME),
                _keep_or_set(rec.get("industry_funnel_id", ""), IE_IDX_INDUSTRY_ID),
                _keep_or_set(rec.get("feed_name", ""), IE_IDX_FEED_NAME),
                _keep_or_set(rec.get("feed_id", ""), IE_IDX_FEED_ID),
            ]
            updates.append({"range": f"{rng_start}{r_num}:{rng_end}{r_num}", "values": [row_vals]})
            total_updated += 1

        if updates:
            await ws_ie.batch_update(updates, value_input_option="USER_ENTERED")

    return total_updated


async def sync_ss_completed_and_publish(agc: Any, main_sheet_id: str = "", start_row: int = 3) -> int:
    """In Main Fleet, domains are published BEFORE SS FWD handoff; kept as a safe no-op."""
    return 0


async def run_ie_clear_time_monitor(agc: Any, interval_seconds: int = 300) -> None:
    """Every 5 minutes (300s), sync completed 37-col IE rows and dispatch pending P0 rows."""
    while True:
        try:
            paused = await should_pause_ie_monitor_for_midnight_reset(agc)
        except Exception:
            paused = False
        if paused:
            logging.info("IE Monitor: Paused during midnight reset window awaiting IE - Assignment History completion.")
        else:
            cycle_ctx = IECycleContext()
            try:
                cleared = await sync_ie_clear_times(agc, cycle_ctx=cycle_ctx)
                if cleared:
                    logging.info(f"IE Clear Time Monitor: Stamped Clear Time for {cleared} rows.")
            except Exception as err:
                logging.error(f"IE Clear Time Monitor error: {err}")
            try:
                dispatch_res = await dispatch_pending_ie_from_main_sheet(agc, cycle_ctx=cycle_ctx)
                assigned = len(dispatch_res.get("assigned_domains", []) if isinstance(dispatch_res, dict) else [])
                if assigned:
                    logging.info(f"IE 5-Min Dispatch Monitor: Assigned {assigned} P0 domain(s) to 'In' IEs.")
            except Exception as derr:
                logging.error(f"IE 5-Min Dispatch Monitor error: {derr}")
        await asyncio.sleep(interval_seconds)
