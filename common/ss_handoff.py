"""
SS Department Handoff Writer.

When a domain reaches `Published` status (either automatically in `pipeline_engine.py`
or after manual IE completion in `ie_router.py`), appends a deduplicated 16-column
(`A..P`) handoff row to the SS sheet configured via `SS_HANDOFF_SHEET_ID`.
"""

import asyncio
import datetime
import json
import logging
import os
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import aiohttp
import gspread_asyncio
from google.oauth2.service_account import Credentials

from common.industry_funnel_map import ALL_FUNNEL_ROWS
from common.key_manager import ensure_env_loaded, resolve_sheet_env
from common.schema_constants import append_rows_anchored

ensure_env_loaded()

logger = logging.getLogger(__name__)

_INITIAL_SS_HANDOFF_SHEET_ID = os.getenv("SS_HANDOFF_SHEET_ID", "").strip()
SS_HANDOFF_SHEET_ID = _INITIAL_SS_HANDOFF_SHEET_ID
SS_HANDOFF_GID = int(os.getenv("SS_HANDOFF_GID", "549848274") or 549848274)
SS_HANDOFF_TAB_NAME = os.getenv("SS_HANDOFF_TAB_NAME", "OR").strip()

_INITIAL_EXTRA_DOMAINS_SHEET_ID = os.getenv("EXTRA_DOMAINS_SHEET_ID", "").strip()
EXTRA_DOMAINS_SHEET_ID = _INITIAL_EXTRA_DOMAINS_SHEET_ID
_INITIAL_SECONDARY_TICKET_SHEET_ID = os.getenv("SECONDARY_TICKET_SHEET_ID", "").strip()
SECONDARY_TICKET_SHEET_ID = _INITIAL_SECONDARY_TICKET_SHEET_ID
SECONDARY_TICKET_GID = int(os.getenv("SECONDARY_TICKET_GID", "1281303344") or 1281303344)


def get_ss_handoff_sheet_id() -> str:
    return resolve_sheet_env(
        "SS_HANDOFF_SHEET_ID", SS_HANDOFF_SHEET_ID, _INITIAL_SS_HANDOFF_SHEET_ID
    )

TRACXN_DOMAINS_API_URL = "https://platform.tracxn.com/api/2.2/domains"

_IST_OFFSET = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

_HANDOFF_LOCK = asyncio.Lock()
_TICKET_META_CACHE: Dict[str, Any] = {
    "ts": 0.0,
    "by_ticket": {},
    "by_domain": {},
}
_TICKET_CACHE_TTL_SECONDS = 300.0

_FEED_TYPE_BY_ID: Dict[str, str] = {}
_FEED_TYPE_BY_NAME: Dict[str, str] = {}
for _f_row in ALL_FUNNEL_ROWS:
    if len(_f_row) > 3:
        _fname = str(_f_row[0] or "").strip().lower()
        _fid = str(_f_row[1] or "").strip()
        _ftype = str(_f_row[3] or "").strip()
        if _ftype in ("Type A", "Type B", "Type C"):
            if _fid and _fid not in _FEED_TYPE_BY_ID:
                _FEED_TYPE_BY_ID[_fid] = _ftype
            if _fname and _fname not in _FEED_TYPE_BY_NAME:
                _FEED_TYPE_BY_NAME[_fname] = _ftype


def _clean(val: Any) -> str:
    return str(val or "").strip()


def _norm_domain(domain: str) -> str:
    return re.sub(r"^www\.", "", _clean(domain).lower()).rstrip("/")


def _is_vdtrxn_domain(domain: Any) -> bool:
    """Return True if normalized domain is a `.vdtrxn` virtual domain."""
    return _norm_domain(domain).endswith(".vdtrxn")


def _has_vdtrxn_ss_prereqs(rec: Dict[str, Any], *, movements_synced: bool = False) -> bool:
    """
    Verify `.vdtrxn` exemption prerequisites before SS handoff:
    SD, LD, Feed/Feed ID, and discovery movements must be complete.
    """
    has_cur_fields = bool(
        _clean(rec.get("sd"))
        and _clean(rec.get("ld"))
        and (_clean(rec.get("feed")) or _clean(rec.get("feed_id")))
    )
    if not has_cur_fields:
        return False
    if "curation_handoff_ready" in rec and not (bool(rec.get("curation_handoff_ready")) or movements_synced):
        return False
    if "movements_complete" in rec and not (bool(rec.get("movements_complete")) or movements_synced):
        return False
    if "cf_if_done" in rec and not (bool(rec.get("cf_if_done")) or movements_synced):
        return False
    if "if_pf_done" in rec and not (bool(rec.get("if_pf_done")) or movements_synced):
        return False
    return True


def is_feed_type_c(feed_id: str = "", feed_name: str = "") -> bool:
    """Return True if the feed maps deterministically to 'Type C' (no SS BM/SF required)."""
    ftype = _FEED_TYPE_BY_ID.get(_clean(feed_id), "") or _FEED_TYPE_BY_NAME.get(_clean(feed_name).lower(), "")
    return ftype == "Type C"


def _ist_timestamp_now() -> str:
    return datetime.datetime.now(_IST_OFFSET).strftime("%d/%b/%Y %H:%M:%S")


def _normalize_curation_type(raw_val: Any) -> str:
    """Normalize Tracxn `curationType` or hashtag (`A1 - ...`, `Type A`, `A`) -> `Type A/B/C`."""
    s = _clean(raw_val)
    if not s:
        return ""
    m_type = re.search(r"type[\s_]*([ABC])\b", s, re.IGNORECASE)
    if m_type:
        return f"Type {m_type.group(1).upper()}"
    m_lead = re.match(r"^([ABC])(?:\d|\b|\s|-)", s, re.IGNORECASE)
    if m_lead:
        return f"Type {m_lead.group(1).upper()}"
    return ""


def _build_agc_for_env(env_var: str) -> Optional[gspread_asyncio.AsyncioGspreadClientManager]:
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return None
    try:
        info = json.loads(raw)
        creds = Credentials.from_service_account_info(info, scopes=_SCOPES)
        return gspread_asyncio.AsyncioGspreadClientManager(lambda c=creds: c)
    except Exception as exc:
        logger.debug(f"SS Handoff: failed loading {env_var}: {exc}")
        return None


async def _ensure_agc(agc: Any = None) -> Any:
    if agc is not None and hasattr(agc, "open_by_key"):
        return agc
    if agc is not None and hasattr(agc, "authorize"):
        return await agc.authorize()
    for env_var in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON"):
        mgr = _build_agc_for_env(env_var)
        if mgr is not None:
            return await mgr.authorize()
    raise RuntimeError("No valid Google Service Account credentials found for SS handoff")


async def _open_sheet_with_failover(agc: Any, sheet_id: str) -> Any:
    try:
        return await agc.open_by_key(sheet_id)
    except Exception:
        for env_var in ("GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON", "GOOGLE_SERVICE_ACCOUNT_JSON"):
            mgr = _build_agc_for_env(env_var)
            if mgr is None:
                continue
            try:
                client = await mgr.authorize()
                return await client.open_by_key(sheet_id)
            except Exception:
                continue
        raise


async def _get_ws_by_gid_or_name(sh: Any, gid: Optional[int], name: str) -> Any:
    worksheets = await sh.worksheets()
    if gid is not None:
        for ws in worksheets:
            if getattr(ws, "id", None) == gid:
                return ws
    for ws in worksheets:
        if getattr(ws, "title", "").strip().lower() == name.strip().lower():
            return ws
    return await sh.worksheet(name)


async def _ws_get_all_values(ws: Any) -> List[List[Any]]:
    """Works with gspread_asyncio (`get_values`) and mock/sync worksheets (`get_all_values`)."""
    import inspect
    if hasattr(ws, "get_values"):
        res = ws.get_values()
        val = await res if inspect.isawaitable(res) else res
        if isinstance(val, list):
            return val
    if hasattr(ws, "get_all_values"):
        res = ws.get_all_values()
        val = await res if inspect.isawaitable(res) else res
        return val
    return []


async def load_ticket_metadata_maps(agc: Any = None, force_refresh: bool = False) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Dict[str, str]]]:
    """
    Load Ticket metadata keyed by `ticket_id` and normalized `domain` from TS2 (`DB`)
    and TS1 (`Tracking Sheet`) with a 5-minute in-memory TTL cache.
    """
    now = time.monotonic()
    if (
        not force_refresh
        and _TICKET_META_CACHE["by_ticket"]
        and (now - _TICKET_META_CACHE["ts"]) < _TICKET_CACHE_TTL_SECONDS
    ):
        return _TICKET_META_CACHE["by_ticket"], _TICKET_META_CACHE["by_domain"]

    agc = await _ensure_agc(agc)
    by_ticket: Dict[str, Dict[str, str]] = {}
    by_domain: Dict[str, Dict[str, str]] = {}

    def _merge_entry(bucket: Dict[str, Dict[str, str]], key: str, entry: Dict[str, str]) -> None:
        if not key:
            return
        cur = bucket.setdefault(key, {
            "ticket_id": "",
            "ticket_received_ts": "",
            "request_type": "",
            "client_comments": "",
            "od_comments": "",
        })
        for fld, val in entry.items():
            if val and not cur[fld]:
                cur[fld] = val

    # 1. Read Secondary Ticket Sheet (`SECONDARY_TICKET_SHEET_ID`):
    # Col A=Ticket ID, Col B=Assigned at, Col C=Domain, Col E=Request Type, Col G=Client Comments, Col H=OD Comments
    sec_sid = resolve_sheet_env(
        "SECONDARY_TICKET_SHEET_ID",
        SECONDARY_TICKET_SHEET_ID,
        _INITIAL_SECONDARY_TICKET_SHEET_ID,
    )
    sec_gid = int(os.getenv("SECONDARY_TICKET_GID", str(SECONDARY_TICKET_GID)) or SECONDARY_TICKET_GID)
    if sec_sid:
        try:
            sh2 = await _open_sheet_with_failover(agc, sec_sid)
            ws2 = await _get_ws_by_gid_or_name(sh2, sec_gid, "DB")
            rows2 = await _ws_get_all_values(ws2)
            for r in rows2[2:]:
                tid = _clean(r[0]) if len(r) > 0 else ""
                dom = _norm_domain(r[2] if len(r) > 2 else "")
                rec = {
                    "ticket_id": tid,
                    "ticket_received_ts": _clean(r[1]) if len(r) > 1 else "",
                    "request_type": _clean(r[4]) if len(r) > 4 else "",
                    "client_comments": _clean(r[6]) if len(r) > 6 else "",
                    "od_comments": _clean(r[7]) if len(r) > 7 else "",
                }
                _merge_entry(by_ticket, tid, rec)
                _merge_entry(by_domain, dom, rec)
        except Exception as exc:
            logger.warning(f"SS Handoff: failed reading SECONDARY_TICKET_SHEET_ID ({sec_sid}): {exc}")

    # 2. Read Extra Domains Sheet (`EXTRA_DOMAINS_SHEET_ID`, Tracking Sheet):
    # Col A=Ticket ID, Col B=Assigned Time Stamp, Col C=Domain
    extra_sid = resolve_sheet_env(
        "EXTRA_DOMAINS_SHEET_ID",
        EXTRA_DOMAINS_SHEET_ID,
        _INITIAL_EXTRA_DOMAINS_SHEET_ID,
    )
    if extra_sid:
        try:
            sh1 = await _open_sheet_with_failover(agc, extra_sid)
            ws1 = await _get_ws_by_gid_or_name(sh1, 0, "Tracking Sheet")
            rows1 = await _ws_get_all_values(ws1)
            for r in rows1[1:]:
                tid = _clean(r[0]) if len(r) > 0 else ""
                dom = _norm_domain(r[2] if len(r) > 2 else "")
                rec = {
                    "ticket_id": tid,
                    "ticket_received_ts": _clean(r[1]) if len(r) > 1 else "",
                    "request_type": "",
                    "client_comments": "",
                    "od_comments": "",
                }
                _merge_entry(by_ticket, tid, rec)
                _merge_entry(by_domain, dom, rec)
        except Exception as exc:
            logger.warning(f"SS Handoff: failed reading EXTRA_DOMAINS_SHEET_ID ({extra_sid}): {exc}")

    if by_ticket or by_domain:
        _TICKET_META_CACHE["ts"] = now
        _TICKET_META_CACHE["by_ticket"] = by_ticket
        _TICKET_META_CACHE["by_domain"] = by_domain

    return by_ticket, by_domain


def extract_curation_type_from_api_record(
    api_record: Dict[str, Any],
    feed_id: str = "",
    feed_name: str = "",
) -> str:
    """
    Resolve `Type A` / `Type B` / `Type C` from a Tracxn `/api/2.2/domains` company record:
      1. `primaryTaxonomy` feed entry matching `feed_id` / `feed_name`
      2. Any `primaryTaxonomy` or `otherTaxonomy` feed entry with `curationType`
      3. `keywords.hashTags` containing `bu_Internal_SRprocess_Type{A|B|C}`
    """
    if not isinstance(api_record, dict):
        return ""

    target_fid = _clean(feed_id)
    target_fname = _clean(feed_name).lower()

    for tax_key in ("primaryTaxonomy", "otherTaxonomy"):
        trees = api_record.get(tax_key) or []
        fallback_ct = ""
        for branch in trees:
            if not isinstance(branch, list):
                continue
            for node in branch:
                if not isinstance(node, dict):
                    continue
                ct = _normalize_curation_type(node.get("curationType"))
                if not ct:
                    continue
                node_id = _clean(node.get("id"))
                node_name = _clean(node.get("name")).lower()
                if (target_fid and node_id == target_fid) or (target_fname and node_name == target_fname):
                    return ct
                if not fallback_ct:
                    fallback_ct = ct
        if fallback_ct:
            return fallback_ct

    hashtags = (api_record.get("keywords") or {}).get("hashTags") or []
    for tag in hashtags:
        ct = _normalize_curation_type(tag)
        if ct:
            return ct

    return ""


async def fetch_tracxn_curation_types(
    session: Optional[aiohttp.ClientSession],
    domains_with_feeds: List[Tuple[str, str, str]],
    token: str = "",
    tdp_out: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """
    Batch-query Tracxn `/api/2.2/domains` for `curationType` (`Type A/B/C`),
    falling back to `industry_funnel_map.ALL_FUNNEL_ROWS` for any unmatched feed.
    """
    out: Dict[str, str] = {}
    if not domains_with_feeds:
        return out

    tok = token.strip() or os.getenv("TRACXN_API_TOKEN", "").strip()
    if not tok:
        raw_pool = os.getenv("TRACXN_ACCESS_TOKENS", "") or os.getenv("TRACXN_API_TOKENS", "")
        if raw_pool:
            tok = raw_pool.split(",")[0].strip()

    unique_domains = sorted({_norm_domain(d) for d, _, _ in domains_with_feeds if _norm_domain(d)})
    feed_hint = {_norm_domain(d): (_clean(fid), _clean(fname)) for d, fid, fname in domains_with_feeds if _norm_domain(d)}

    if session is not None and tok and unique_domains:
        headers = {
            "accessToken": tok,
            "Content-Type": "application/json",
            "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | SS Handoff | OR Engine",
        }
        for i in range(0, len(unique_domains), 50):
            batch = unique_domains[i:i + 50]
            try:
                async with session.post(
                    TRACXN_DOMAINS_API_URL,
                    json={"filter": {"domain": batch}, "dataset": "internal"},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20),
                    ssl=False,
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for rec in data.get("result", []) or []:
                            dom = _norm_domain(rec.get("domain", ""))
                            fid, fname = feed_hint.get(dom, ("", ""))
                            ct = extract_curation_type_from_api_record(rec, feed_id=fid, feed_name=fname)
                            if dom and ct:
                                out[dom] = ct
                            if tdp_out is not None and dom and dom not in tdp_out:
                                bm_list = rec.get("businessModelList") or []
                                if isinstance(bm_list, list):
                                    for bm in bm_list:
                                        if isinstance(bm, dict) and _clean(bm.get("tdpId")):
                                            tdp_out[dom] = _clean(bm.get("tdpId"))
                                            break
            except Exception as exc:
                logger.warning(f"SS Handoff: Tracxn API curationType lookup failed: {exc}")

    # Deterministic fallback via cached 'SR - Prompts' feed mappings (covers all 845 live feeds)
    try:
        import sys as _sys
        _pe_mod = _sys.modules.get("common.pipeline_engine")
        _fm = (_pe_mod._RUN_CACHE.get("feed_mappings") or {}) if _pe_mod and isinstance(getattr(_pe_mod, "_RUN_CACHE", None), dict) else {}
        _fmap = _fm.get("FeedNameFunnelMap") or {}
        if _fmap:
            _sr_by_id = {}
            _sr_by_name = {}
            for _row in _fmap.values():
                if not isinstance(_row, (list, tuple)) or len(_row) < 5:
                    continue
                _raw_ct = _clean(_row[4]) or (_clean(_row[8]) if len(_row) > 8 else "")
                _ct = _normalize_curation_type(_raw_ct)
                if not _ct:
                    continue
                _rfid = _clean(_row[3])
                _rfname = _clean(_row[2]).lower()
                if _rfid and _rfid not in _sr_by_id:
                    _sr_by_id[_rfid] = _ct
                if _rfname and _rfname not in _sr_by_name:
                    _sr_by_name[_rfname] = _ct
            for d, fid, fname in domains_with_feeds:
                dom = _norm_domain(d)
                if not dom or dom in out:
                    continue
                _ct = _sr_by_id.get(_clean(fid), "") or _sr_by_name.get(_clean(fname).lower(), "")
                if _ct:
                    out[dom] = _ct
    except Exception:
        pass

    # Deterministic fallback via industry_funnel_map.ALL_FUNNEL_ROWS
    for d, fid, fname in domains_with_feeds:
        dom = _norm_domain(d)
        if not dom or dom in out:
            continue
        ct = _FEED_TYPE_BY_ID.get(_clean(fid), "") or _FEED_TYPE_BY_NAME.get(_clean(fname).lower(), "")
        if ct:
            out[dom] = ct

    return out


def build_ss_handoff_row(
    rec: Dict[str, str],
    ticket_meta: Dict[str, str],
    curation_type: str,
    shared_ts: str,
) -> List[str]:
    """
    Build the exact 16-column (`A..P`) row for `'Other ODs'` (`gid=1080813081`):
      A: Shared to SS Timestamp
      B: Ticket ID
      C: Sub Ticket ID (skip)
      D: Ticket Recevied Timestamp
      E: Domain
      F: Request Type
      G: Client Comments
      H: OD Comments
      I: Request Category (skip)
      J: Closure at (skip)
      K: SD
      L: LD
      M: Feed
      N: Feed ID
      O: Curation Type (`Type A`/`Type B`/`Type C`)
      P: SS Status (skip)
    """
    norm_ctype = _normalize_curation_type(curation_type)
    is_type_c = norm_ctype.lower() == "type c" and not bool(rec.get("force_ss_pending"))
    return [
        shared_ts,                                    # A: Shared to SS Timestamp
        _clean(rec.get("ticket_id")),                 # B: Ticket ID
        "",                                           # C: Sub Ticket ID (skip)
        _clean(ticket_meta.get("ticket_received_ts")),# D: Ticket Recevied Timestamp
        _clean(rec.get("domain")),                    # E: Domain
        _clean(ticket_meta.get("request_type")),      # F: Request Type
        _clean(ticket_meta.get("client_comments")),   # G: Client Comments
        _clean(ticket_meta.get("od_comments")),       # H: OD Comments
        "",                                           # I: Request Category (skip)
        shared_ts if is_type_c else "",               # J: Closure at (immediate for Type C)
        _clean(rec.get("sd")),                        # K: SD
        _clean(rec.get("ld")),                        # L: LD
        _clean(rec.get("feed")),                      # M: Feed
        _clean(rec.get("domain_profile_id")),         # N: Domain Profile ID
        norm_ctype,                                   # O: Curation Type
        _clean(rec.get("tdp_id")),                    # P: TDP ID
        "",                                           # Q: BM (SS)
        "",                                           # R: SF (SS)
        "Done" if is_type_c else "",                  # S: SS Status (Done for Type C)
    ]


def _is_curation_handoff_ready(row: List[Any]) -> bool:
    """Return True if Curation (SD, LD, Feed, Feed ID) and Tracxn movements (X, Y, Z, AA) are complete."""
    if len(row) <= 26:
        return False
    sd = _clean(row[12])
    ld = _clean(row[13])
    feed = _clean(row[18])
    feed_id = _clean(row[19])
    x_mv = _clean(row[23]).lower()
    y_mv = _clean(row[24]).lower()
    z_tags = _clean(row[25]).lower()
    aa_elig = _clean(row[26]).lower()
    return (
        bool(sd and ld and feed and feed_id)
        and x_mv in ("yes", "done")
        and y_mv in ("yes", "done")
        and bool(z_tags and z_tags not in ("no", "none", "failed"))
        and aa_elig == "yes"
    )


def extract_published_records_from_main_rows(main_rows: Iterable[List[Any]]) -> List[Dict[str, str]]:
    """
    Extract normalized handoff records from Main Console rows:
    includes 'Ready to Pub', 'Published', OR any non-Rejected row whose Curation + Movements
    (SD, LD, Feed, Feed ID, X, Y, Z, AA) are complete even if CDP is still pending.
    """
    records: List[Dict[str, str]] = []
    for row in main_rows:
        if len(row) <= 1:
            continue
        status = _clean(row[35] if len(row) > 35 else "").lower()
        dom = _clean(row[1])
        if not dom or status == "rejected":
            continue
        curation_ready = _is_curation_handoff_ready(row)
        if _is_vdtrxn_domain(dom):
            if not curation_ready:
                continue
        elif status not in ("ready to pub", "published") and not curation_ready:
            continue
        cf_done = len(row) > 23 and _clean(row[23]).lower() in ("yes", "done")
        pf_done = len(row) > 24 and _clean(row[24]).lower() in ("yes", "done")
        records.append({
            "ticket_id": _clean(row[0]),
            "domain": dom,
            "domain_profile_id": _clean(row[2]) if len(row) > 2 else "",
            "sd": _clean(row[12]) if len(row) > 12 else "",
            "ld": _clean(row[13]) if len(row) > 13 else "",
            "feed": _clean(row[18]) if len(row) > 18 else "",
            "feed_id": _clean(row[19]) if len(row) > 19 else "",
            "curation_handoff_ready": curation_ready,
            "movements_complete": bool(cf_done and pf_done),
        })
    return records


async def push_published_domains_to_ss(
    published_records: List[Dict[str, str]],
    session: Optional[aiohttp.ClientSession] = None,
    agc: Any = None,
    token: str = "",
) -> int:
    """
    Append newly published domains to the SS Handoff sheet (`Other ODs`, gid=1080813081),
    deduplicated against existing Domain (Col E) / Ticket ID (Col B) entries.
    """
    ss_sheet_id = get_ss_handoff_sheet_id()
    if not published_records or not ss_sheet_id:
        return 0

    clean_recs: List[Dict[str, str]] = []
    seen_batch: set = set()
    for rec in published_records:
        dom = _clean(rec.get("domain"))
        dom_norm = _norm_domain(dom)
        tid = _clean(rec.get("ticket_id"))
        if not dom_norm or (dom_norm, tid) in seen_batch:
            continue
        seen_batch.add((dom_norm, tid))
        clean_recs.append(rec)

    if not clean_recs:
        return 0

    async with _HANDOFF_LOCK:
        agc = await _ensure_agc(agc)
        sh = await _open_sheet_with_failover(agc, ss_sheet_id)
        ws = await _get_ws_by_gid_or_name(sh, SS_HANDOFF_GID, SS_HANDOFF_TAB_NAME)
        existing_rows = await _ws_get_all_values(ws)

        existing_domains = {_norm_domain(r[4]) for r in existing_rows[1:] if len(r) > 4 and _clean(r[4])}
        existing_pairs = {
            (_norm_domain(r[4]), _clean(r[1]))
            for r in existing_rows[1:]
            if len(r) > 4 and _clean(r[4])
        }

        pending = [
            rec for rec in clean_recs
            if _norm_domain(rec.get("domain", "")) not in existing_domains
            and (_norm_domain(rec.get("domain", "")), _clean(rec.get("ticket_id"))) not in existing_pairs
        ]
        if not pending:
            return 0

        by_ticket, by_domain = await load_ticket_metadata_maps(agc=agc)
        close_session = False
        if session is None:
            session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False))
            close_session = True
        tdp_ids_by_domain: Dict[str, str] = {}
        curation_types: Dict[str, str] = {}
        vdtrxn_movements_synced: set = set()
        try:
            dom_feeds = [(_clean(r.get("domain")), _clean(r.get("feed_id")), _clean(r.get("feed"))) for r in pending]
            curation_types = await fetch_tracxn_curation_types(session, dom_feeds, token=token, tdp_out=tdp_ids_by_domain)

            # tdpId is required in Col P; retry 3 times for any pending domains still missing tdpId
            for attempt in range(1, 4):
                missing_dom_feeds = [
                    (_clean(r.get("domain")), _clean(r.get("feed_id")), _clean(r.get("feed")))
                    for r in pending
                    if not _clean(r.get("tdp_id"))
                    and not tdp_ids_by_domain.get(_norm_domain(r.get("domain", "")))
                    and not (_is_vdtrxn_domain(r.get("domain", "")) and not _has_vdtrxn_ss_prereqs(r))
                ]
                if not missing_dom_feeds:
                    break
                await asyncio.sleep(2 * attempt)
                retry_ctypes = await fetch_tracxn_curation_types(
                    session, missing_dom_feeds, token=token, tdp_out=tdp_ids_by_domain
                )
                for k, v in retry_ctypes.items():
                    if v and not curation_types.get(k):
                        curation_types[k] = v

            # If tdpId is still missing after 3 retries, re-add SD/LD + Feed (using canonical Theme ID) + movements + hashtags
            still_missing = [
                r for r in pending
                if not _clean(r.get("tdp_id"))
                and not tdp_ids_by_domain.get(_norm_domain(r.get("domain", "")))
                and not (_is_vdtrxn_domain(r.get("domain", "")) and not (_clean(r.get("sd")) and _clean(r.get("ld")) and (_clean(r.get("feed")) or _clean(r.get("feed_id")))))
            ]
            if still_missing:
                from common.pipeline_engine import Return_Funnel_FeedWise, TRACXN_KEY_MANAGER, ensure_domain_hashtags_with_retry
                from common.industry_funnel_map import resolve_industry_funnel
                from common.tracxn_client import TracxnClient

                _fmap = (Return_Funnel_FeedWise(None) or {}).get("FeedNameFunnelMap") or {}
                _tr_client = TracxnClient(token=token, token_rotator=TRACXN_KEY_MANAGER)
                cf_fid = getattr(_tr_client, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba")
                for r in still_missing:
                    dom_norm = _norm_domain(r.get("domain", ""))
                    dp_id = _clean(r.get("dp_id") or r.get("domain_profile_id"))
                    fname = _clean(r.get("feed"))
                    frow = (_fmap.get(fname) or _fmap.get(fname.lower())) if (_fmap and fname) else None
                    # Always prefer canonical Theme ID (frow[3]) over a potentially pasted Publishing Funnel ID (5dc586...)
                    feed_id = _clean(frow[3]) if (isinstance(frow, (list, tuple)) and len(frow) >= 4 and _clean(frow[3])) else _clean(r.get("feed_id"))
                    if feed_id and feed_id != _clean(r.get("feed_id")):
                        r["feed_id"] = feed_id
                    if dp_id and feed_id:
                        sd_val = _clean(r.get("sd"))
                        ld_val = _clean(r.get("ld"))
                        if sd_val or ld_val:
                            try:
                                from common.cpt_extractor import execute_cpt_write_api
                                await execute_cpt_write_api(
                                    session,
                                    dom_norm,
                                    dp_id,
                                    {"sd": sd_val, "ld": ld_val},
                                    publish_eligible=False,
                                )
                            except Exception as sd_ld_exc:
                                logger.warning(f"SS Handoff: SD/LD sync warning for '{dom_norm}': {sd_ld_exc}")
                        ok_assoc, tdp_assoc = await _tr_client.associate_feed_to_company(session, dp_id, feed_id)
                        if ok_assoc and tdp_assoc:
                            tdp_ids_by_domain[dom_norm] = tdp_assoc
                        # Ensure CF->IF, IF->PF movements and hashtags are also synced
                        try:
                            if isinstance(frow, (list, tuple)) and len(frow) > 6:
                                _, if_fid = resolve_industry_funnel(_clean(frow[0]))
                                pf_fid = _clean(frow[6])
                                mv_cf_ok = False
                                mv_pf_ok = False
                                if if_fid:
                                    mv_cf_res = await _tr_client.move_domain_funnel(
                                        session, dp_id, cf_fid, None, None, if_fid, "SS Handoff retry CF->IF", token=token or None
                                    )
                                    mv_cf_ok = str(mv_cf_res or "").strip().upper() in ("TRUE", "DONE", "YES", "MOVED", "MOVED_OUT")
                                if if_fid and pf_fid:
                                    mv_pf_res = await _tr_client.move_domain_funnel(
                                        session, dp_id, if_fid, None, None, pf_fid, "SS Handoff retry IF->PF", token=token or None
                                    )
                                    mv_pf_ok = str(mv_pf_res or "").strip().upper() in ("TRUE", "DONE", "YES", "MOVED", "MOVED_OUT")
                            else:
                                mv_cf_ok = False
                                mv_pf_ok = False
                            tag_res = await ensure_domain_hashtags_with_retry(
                                dom_norm,
                                ["bu_llm_industry_prediction", "bu_llm_feed_prediction", "bu_llm_discovery_processing"],
                                token=token,
                                session=session,
                                domain_profile_id=dp_id,
                            )
                            tag_ok = str(tag_res or "").strip().upper() in ("YES", "TRUE", "DONE")
                            if mv_cf_ok and mv_pf_ok and tag_ok:
                                vdtrxn_movements_synced.add(dom_norm)
                        except Exception as mv_exc:
                            logger.warning(f"SS Handoff: Movement/hashtag sync warning for '{dom_norm}': {mv_exc}")
                # One final /api/2.2/domains fetch for any re-associated domains that didn't return tdpId inline
                recheck_missing = [
                    (_clean(r.get("domain")), _clean(r.get("feed_id")), _clean(r.get("feed")))
                    for r in still_missing
                    if not _clean(r.get("tdp_id")) and not tdp_ids_by_domain.get(_norm_domain(r.get("domain", "")))
                ]
                if recheck_missing:
                    await asyncio.sleep(2)
                    await fetch_tracxn_curation_types(session, recheck_missing, token=token, tdp_out=tdp_ids_by_domain)
        finally:
            if close_session:
                await session.close()

        shared_ts = _ist_timestamp_now()
        rows_to_append: List[List[str]] = []
        for rec in pending:
            dom = _clean(rec.get("domain"))
            dom_norm = _norm_domain(dom)
            tid = _clean(rec.get("ticket_id"))
            t_meta = by_ticket.get(tid) or by_domain.get(dom_norm) or {}
            # Merge TS1 timestamp if TS2 had metadata without timestamp, or vice versa
            if tid in by_ticket and dom_norm in by_domain:
                merged_meta = dict(by_domain[dom_norm])
                for k, v in by_ticket[tid].items():
                    if v:
                        merged_meta[k] = v
                t_meta = merged_meta
            ctype = curation_types.get(dom_norm, "")
            rec_with_tdp = dict(rec)
            if not _clean(rec_with_tdp.get("tdp_id")) and tdp_ids_by_domain.get(dom_norm):
                rec_with_tdp["tdp_id"] = tdp_ids_by_domain[dom_norm]
            is_vd = _is_vdtrxn_domain(dom)
            if is_vd and not _has_vdtrxn_ss_prereqs(rec_with_tdp, movements_synced=(dom_norm in vdtrxn_movements_synced)):
                logger.warning(f"SS Handoff: Skipping '{dom}' (.vdtrxn) because SD/LD/Feed or discovery movements are incomplete.")
                continue
            if not _clean(rec_with_tdp.get("tdp_id")):
                if not is_vd:
                    logger.warning(f"SS Handoff: Skipping '{dom}' because tdpId is still empty after retries.")
                    continue
                rec_with_tdp["force_ss_pending"] = True
            rows_to_append.append(build_ss_handoff_row(rec_with_tdp, t_meta, ctype, shared_ts))

        if rows_to_append:
            await append_rows_anchored(
                ws, rows_to_append, table_range="A1:P2", value_input_option="USER_ENTERED"
            )
            logger.info(f"📤 SS Handoff: Appended {len(rows_to_append)} published domain(s) to '{getattr(ws, 'title', SS_HANDOFF_TAB_NAME)}'.")
        return len(rows_to_append)
