"""
SS Department Handoff Writer (`Console`, gid=0 on `SS_HANDOFF_SHEET_ID`).

When a domain reaches `Published` status on Tracxn (either automatically in
`pipeline_engine.py` or after manual IE completion), appends a deduplicated
14-column (`A..N`) handoff row to the SS sheet (`Console`, gid=0):
  A: Shared to SS Timestamp
  B: Completed by SS Timestamp
  C: Domain
  D: Domain Profile ID
  E: Type
  F: Feed
  G: Feed ID
  H: SD
  I: LD
  J: TDP ID
  K: BM
  L: SF
  M: SS Status
  N: BM ID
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
from common.sr_integration import (
    OP_IDX_CURATION_TYPE,
    OP_IDX_DOMAIN,
    OP_IDX_FEED_ID,
    OP_IDX_FEED_NAME,
    OP_IDX_LD,
    OP_IDX_PROFILE_ID,
    OP_IDX_PUBLISHED_STATUS,
    OP_IDX_SD,
    OP_IDX_SS_HANDOFF,
    OP_IDX_TDP_ID,
)

logger = logging.getLogger(__name__)

from common.sheet_registry import get_sheet_id, get_sheet_int, get_sheet_str

SS_HANDOFF_SHEET_ID = get_sheet_id("SS_HANDOFF_SHEET_ID")
SS_HANDOFF_GID = get_sheet_int("SS_HANDOFF_GID")
SS_HANDOFF_TAB_NAME = get_sheet_str("SS_HANDOFF_TAB_NAME")

TS1_SHEET_ID = get_sheet_id("TS1_SHEET_ID")
TS2_SHEET_ID = get_sheet_id("TS2_SHEET_ID")
TS2_GID = get_sheet_int("TS2_GID")
TS2_TAB_NAME = get_sheet_str("TS2_TAB_NAME")

TRACXN_DOMAINS_API_URL = "https://platform.tracxn.com/api/2.2/domains"

_IST_OFFSET = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

_HANDOFF_LOCKS: Dict[int, asyncio.Lock] = {}


def _get_handoff_lock() -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    lock = _HANDOFF_LOCKS.get(loop_id)
    if lock is None:
        if len(_HANDOFF_LOCKS) > 16:
            _HANDOFF_LOCKS.clear()
        lock = asyncio.Lock()
        _HANDOFF_LOCKS[loop_id] = lock
    return lock
_IN_FLIGHT_DOMAINS: set = set()
_AGC_MGR_CACHE: Dict[str, gspread_asyncio.AsyncioGspreadClientManager] = {}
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
    cached = _AGC_MGR_CACHE.get(env_var)
    if cached is not None:
        return cached
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return None
    try:
        info = json.loads(raw)
        creds = Credentials.from_service_account_info(info, scopes=_SCOPES)
        mgr = gspread_asyncio.AsyncioGspreadClientManager(lambda c=creds: c)
        _AGC_MGR_CACHE[env_var] = mgr
        return mgr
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

    # 1. Read TS2 (`TS2_SHEET_ID`, gid=TS2_GID):
    # Col A=Ticket ID, Col B=Assigned at, Col C=Domain, Col E=Request Type, Col G=Client Comments, Col H=OD Comments
    if TS2_SHEET_ID:
        try:
            sh2 = await _open_sheet_with_failover(agc, TS2_SHEET_ID)
            ws2 = await _get_ws_by_gid_or_name(sh2, TS2_GID, TS2_TAB_NAME)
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
            logger.warning(f"SS Handoff: failed reading TS2 ({TS2_SHEET_ID}): {exc}")

    # 2. Read TS1 (`TS1_SHEET_ID`, Tracking Sheet):
    # Col A=Ticket ID, Col B=Assigned Time Stamp, Col C=Domain
    if TS1_SHEET_ID:
        try:
            sh1 = await _open_sheet_with_failover(agc, TS1_SHEET_ID)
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
            logger.warning(f"SS Handoff: failed reading TS1 ({TS1_SHEET_ID}): {exc}")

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


def extract_bm_sf_from_api_record(api_record: Dict[str, Any]) -> Tuple[str, str, str]:
    """
    Extracts `(bm_names_csv, sf_yes_csv, tdp_id)` from a Tracxn `/api/2.2/domains` company record.
    - `bm_names_csv`: deduplicated `businessModelList[].name` entries joined by `, `
    - `sf_yes_csv`: deduplicated `specialFlagList` / `specialFlagListInternal` names where value == 'YES'
    - `tdp_id`: first non-empty `bm['tdpId']` from `businessModelList`
    """
    if not isinstance(api_record, dict):
        return "", "", ""

    bm_names: List[str] = []
    seen_bm = set()
    tdp_id = ""
    for bm in (api_record.get("businessModelList") or []):
        if not isinstance(bm, dict):
            continue
        bname = _clean(bm.get("name"))
        if bname and bname.lower() not in seen_bm:
            seen_bm.add(bname.lower())
            bm_names.append(bname)
        if not tdp_id and _clean(bm.get("tdpId")):
            tdp_id = _clean(bm.get("tdpId"))

    sf_names: List[str] = []
    seen_sf = set()
    for sf_key in ("specialFlagList", "specialFlagListInternal"):
        for sf in (api_record.get(sf_key) or []):
            if not isinstance(sf, dict):
                continue
            fname = _clean(sf.get("name"))
            val = _clean(sf.get("value")).upper()
            if fname and val == "YES" and fname.lower() not in seen_sf:
                seen_sf.add(fname.lower())
                sf_names.append(fname)

    return ", ".join(bm_names), ", ".join(sf_names), tdp_id


async def fetch_tracxn_curation_types(
    session: Optional[aiohttp.ClientSession],
    domains_with_feeds: List[Tuple[str, str, str]],
    token: str = "",
    tdp_out: Optional[Dict[str, str]] = None,
    bm_sf_out: Optional[Dict[str, Tuple[str, str]]] = None,
) -> Dict[str, str]:
    """
    Batch-query Tracxn `/api/2.2/domains` for `curationType` (`Type A/B/C`),
    optionally populating `tdp_out` and `bm_sf_out`,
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
            "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | SS Handoff | Operations Engine",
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
                            bm_str, sf_str, rec_tdp = extract_bm_sf_from_api_record(rec)
                            if tdp_out is not None and dom and dom not in tdp_out and rec_tdp:
                                tdp_out[dom] = rec_tdp
                            if bm_sf_out is not None and dom and dom not in bm_sf_out:
                                bm_sf_out[dom] = (bm_str, sf_str)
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
    ticket_meta: Optional[Dict[str, str]],
    curation_type: str,
    shared_ts: str,
) -> List[str]:
    """
    Build the exact 14-column (`A..N`) row for SS `Console` (`gid=0`):
      A: Shared to SS Timestamp
      B: Completed by SS Timestamp
      C: Domain
      D: Domain Profile ID
      E: Type
      F: Feed
      G: Feed ID
      H: SD
      I: LD
      J: TDP ID
      K: BM
      L: SF
      M: SS Status
      N: BM ID
    """
    norm_ctype = _normalize_curation_type(curation_type or rec.get("curation_type") or rec.get("type"))
    feed_val = _clean(rec.get("feed") or rec.get("feed_name"))
    return [
        shared_ts,                                                      # A (0): Shared to SS Timestamp
        _clean(rec.get("completed_by_ss_ts") or rec.get("ss_closure_at")),  # B (1): Completed by SS Timestamp
        _clean(rec.get("domain")),                                      # C (2): Domain
        _clean(rec.get("domain_profile_id")),                           # D (3): Domain Profile ID
        norm_ctype,                                                     # E (4): Type
        feed_val,                                                       # F (5): Feed
        _clean(rec.get("feed_id")),                                     # G (6): Feed ID
        _clean(rec.get("sd")),                                          # H (7): SD
        _clean(rec.get("ld")),                                          # I (8): LD
        _clean(rec.get("tdp_id")),                                      # J (9): TDP ID
        _clean(rec.get("bm")),                                          # K (10): BM
        _clean(rec.get("sf")),                                          # L (11): SF
        _clean(rec.get("ss_status")),                                   # M (12): SS Status
        _clean(rec.get("bm_id")),                                       # N (13): BM ID
    ]


def extract_published_records_from_main_rows(main_rows: Iterable[List[Any]]) -> List[Dict[str, str]]:
    """
    Extract normalized handoff records from Operations 62-col Main Sheet rows:
    only includes rows where Published Status (Col BF, idx 57) is 'Published'.
    Deduplication against already-handed-off domains is enforced on SS Console Col C.
    """
    records: List[Dict[str, str]] = []
    for row in main_rows:
        if len(row) <= OP_IDX_PUBLISHED_STATUS:
            continue
        pub_status = _clean(row[OP_IDX_PUBLISHED_STATUS]).lower()
        dom = _clean(row[OP_IDX_DOMAIN])
        if not dom or pub_status != "published":
            continue
        records.append({
            "domain": dom,
            "domain_profile_id": _clean(row[OP_IDX_PROFILE_ID]) if len(row) > OP_IDX_PROFILE_ID else "",
            "sd": _clean(row[OP_IDX_SD]) if len(row) > OP_IDX_SD else "",
            "ld": _clean(row[OP_IDX_LD]) if len(row) > OP_IDX_LD else "",
            "feed": _clean(row[OP_IDX_FEED_NAME]) if len(row) > OP_IDX_FEED_NAME else "",
            "feed_id": _clean(row[OP_IDX_FEED_ID]) if len(row) > OP_IDX_FEED_ID else "",
            "tdp_id": "",
            "curation_type": _clean(row[OP_IDX_CURATION_TYPE]) if len(row) > OP_IDX_CURATION_TYPE else "",
        })
    return records


async def _reassociate_missing_tdp(
    session: aiohttp.ClientSession,
    still_missing: List[Dict[str, str]],
    tdp_ids_by_domain: Dict[str, str],
    token: str = "",
) -> None:
    """
    For live records still missing `tdpId` after retries, sync SD/LD, re-add the
    Feed via `associate_feed_to_company`, and sync IF->PF movements + hashtags.
    """
    if not still_missing:
        return
    import sys as _sys

    _pe_mod = _sys.modules.get("common.pipeline_engine")
    _fmap = (
        ((_pe_mod._RUN_CACHE.get("feed_mappings") or {}).get("FeedNameFunnelMap") or {})
        if _pe_mod and isinstance(getattr(_pe_mod, "_RUN_CACHE", None), dict)
        else {}
    )
    from common.tracxn_client import TracxnClient

    _tr_client = TracxnClient(token=token)
    for r in still_missing:
        dom_norm = _norm_domain(r.get("domain", ""))
        dp_id = _clean(r.get("domain_profile_id") or r.get("dp_id"))
        feed_id = _clean(r.get("feed_id"))
        fname = _clean(r.get("feed") or r.get("feed_name"))
        if not feed_id and _fmap:
            frow = _fmap.get(fname) or _fmap.get(fname.lower())
            if isinstance(frow, (list, tuple)) and len(frow) >= 4:
                feed_id = _clean(frow[3])
        if not (dp_id and feed_id):
            continue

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

        try:
            from common.schema_constants import is_valid_domain_profile_id
            frow_mv = _fmap.get(fname) or _fmap.get(fname.lower())
            if_fid = _clean(r.get("industry_funnel_id") or r.get("if_fid"))
            pf_fid = ""
            if isinstance(frow_mv, (list, tuple)) and len(frow_mv) > 6:
                pf_fid = _clean(frow_mv[6])
                if not if_fid:
                    # Resolve real 24-char Industry Funnel ID from FunnelName -> FunnelId map (NOT Feed Serial Number frow_mv[1]!)
                    if_name_mv = _clean(frow_mv[0])
                    if if_name_mv and _pe_mod:
                        _fn_map = getattr(_pe_mod, "funnel_name_map", {}) or {}
                        if_fid = _clean(_fn_map.get(if_name_mv) or _fn_map.get(if_name_mv.lower()))
            if is_valid_domain_profile_id(if_fid) and is_valid_domain_profile_id(pf_fid):
                await _tr_client.unsnooze_and_move_domain(
                    session,
                    dp_id,
                    if_fid,
                    None,
                    None,
                    pf_fid,
                    "SS Handoff retry IF->PF",
                    token=token,
                )
            await _tr_client.sync_domain_hashtags(
                session,
                dom_norm,
                add_tags=["bu_llm_feed_prediction"],
                domain_profile_id=dp_id,
                token=token,
            )
        except Exception as mv_exc:
            logger.warning(f"SS Handoff: Movement/hashtag sync warning for '{dom_norm}': {mv_exc}")


_SS_WS_CACHE: Dict[int, Dict[str, Any]] = {}
_SS_WS_TTL_SEC = 900.0
_SS_DOMAINS_TTL_SEC = 15.0


async def _ws_get_col_c_domains(ws: Any) -> set:
    """Fetches only Column C (Domain) from SS Console for fast, low-quota cross-sheet deduplication."""
    if hasattr(ws, "col_values"):
        col_c = await ws.col_values(3)
        raw_doms = col_c[1:] if col_c else []
    else:
        rows = await _ws_get_all_values(ws)
        raw_doms = [r[2] for r in rows[1:] if len(r) > 2]
    out = set()
    for val in raw_doms:
        c = _clean(val)
        if not c:
            continue
        out.add(c.lower())
        norm = _norm_domain(c)
        if norm:
            out.add(norm)
    return out


async def push_published_domains_to_ss(
    published_records: List[Dict[str, str]],
    session: Optional[aiohttp.ClientSession] = None,
    agc: Any = None,
    token: str = "",
) -> int:
    """
    Append newly published domains to the SS Handoff sheet (`Console`),
    strictly deduplicated by normalized Domain (Col C, idx 2) using a cached
    worksheet handle (15m TTL) + lightweight Col C refresh (15s TTL) so
    concurrent multi-desktop engines never paste duplicate domains or hit 429s.
    """
    if not published_records or not SS_HANDOFF_SHEET_ID:
        return 0

    clean_recs: List[Dict[str, str]] = []
    seen_batch: set = set()
    for rec in published_records:
        dom = _clean(rec.get("domain"))
        dom_norm = _norm_domain(dom)
        if not dom_norm or dom_norm in seen_batch:
            continue
        seen_batch.add(dom_norm)
        clean_recs.append(rec)

    if not clean_recs:
        return 0

    import time as _time

    loop_id = id(asyncio.get_running_loop())
    reserved_norms: List[str] = []

    # Phase 1 (short lock): resolve cached worksheet & filter/reserve pending domains
    async with _get_handoff_lock():
        cache_entry = _SS_WS_CACHE.get(loop_id)
        now_m = _time.monotonic()
        if (
            agc is None
            and cache_entry is not None
            and (now_m - cache_entry.get("ws_ts", 0.0)) < _SS_WS_TTL_SEC
            and cache_entry.get("ws") is not None
        ):
            ws = cache_entry["ws"]
            existing_domains = cache_entry["existing_domains"]
            if (now_m - cache_entry.get("dom_ts", 0.0)) >= _SS_DOMAINS_TTL_SEC:
                try:
                    fresh_doms = await _ws_get_col_c_domains(ws)
                    existing_domains.update(fresh_doms)
                    cache_entry["dom_ts"] = _time.monotonic()
                except Exception:
                    _SS_WS_CACHE.pop(loop_id, None)
                    raise
        else:
            agc_resolved = await _ensure_agc(agc)
            sh = await _open_sheet_with_failover(agc_resolved, SS_HANDOFF_SHEET_ID)
            ws = await _get_ws_by_gid_or_name(sh, SS_HANDOFF_GID, SS_HANDOFF_TAB_NAME)
            existing_domains = await _ws_get_col_c_domains(ws)
            if agc is None:
                now_saved = _time.monotonic()
                _SS_WS_CACHE[loop_id] = {
                    "ws_ts": now_saved,
                    "dom_ts": now_saved,
                    "ws": ws,
                    "existing_domains": existing_domains,
                }

        pending = []
        for rec in clean_recs:
            dn = _norm_domain(rec.get("domain", ""))
            dl = _clean(rec.get("domain", "")).lower()
            if dn in existing_domains or dl in existing_domains or dn in _IN_FLIGHT_DOMAINS:
                continue
            _IN_FLIGHT_DOMAINS.add(dn)
            reserved_norms.append(dn)
            pending.append(rec)

    if not pending:
        return 0

    # Phase 2 (UNLOCKED): perform Tracxn curation/tdpId lookups & retry sleeps concurrently
    try:
        close_session = False
        if session is None:
            session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False))
            close_session = True
        tdp_ids_by_domain: Dict[str, str] = {}
        bm_sf_by_domain: Dict[str, Tuple[str, str]] = {}
        curation_types: Dict[str, str] = {}
        try:
            dom_feeds = [(_clean(r.get("domain")), _clean(r.get("feed_id")), _clean(r.get("feed") or r.get("feed_name"))) for r in pending]
            curation_types = await fetch_tracxn_curation_types(
                session, dom_feeds, token=token, tdp_out=tdp_ids_by_domain, bm_sf_out=bm_sf_by_domain
            )

            # tdpId is required for live handoffs; retry up to 3 times then re-associate Feed
            for attempt in range(1, 4):
                missing_dom_feeds = [
                    (_clean(r.get("domain")), _clean(r.get("feed_id")), _clean(r.get("feed") or r.get("feed_name")))
                    for r in pending
                    if _clean(r.get("ss_status")).lower() != "done"
                    and not _clean(r.get("tdp_id"))
                    and not tdp_ids_by_domain.get(_norm_domain(r.get("domain", "")))
                ]
                if not missing_dom_feeds:
                    break
                await asyncio.sleep(2 * attempt)
                retry_ctypes = await fetch_tracxn_curation_types(
                    session, missing_dom_feeds, token=token, tdp_out=tdp_ids_by_domain, bm_sf_out=bm_sf_by_domain
                )
                for k, v in retry_ctypes.items():
                    if v and not curation_types.get(k):
                        curation_types[k] = v

            still_missing = [
                r for r in pending
                if _clean(r.get("ss_status")).lower() != "done"
                and not _clean(r.get("tdp_id"))
                and not tdp_ids_by_domain.get(_norm_domain(r.get("domain", "")))
            ]
            await _reassociate_missing_tdp(session, still_missing, tdp_ids_by_domain, token=token)
        finally:
            if close_session:
                await session.close()

        shared_ts = _ist_timestamp_now()
        rows_to_append: List[List[str]] = []
        for rec in pending:
            dom_norm = _norm_domain(_clean(rec.get("domain")))
            ctype = _clean(rec.get("curation_type")) or curation_types.get(dom_norm, "")
            rec_with_meta = dict(rec)
            if not _clean(rec_with_meta.get("tdp_id")) and tdp_ids_by_domain.get(dom_norm):
                rec_with_meta["tdp_id"] = tdp_ids_by_domain[dom_norm]
            if _clean(rec_with_meta.get("ss_status")).lower() != "done" and not _clean(rec_with_meta.get("tdp_id")):
                logger.warning(f"SS Handoff: Skipping '{_clean(rec.get('domain'))}' because tdpId is still empty after retries.")
                continue
            if rec_with_meta.get("auto_bm_sf") and dom_norm in bm_sf_by_domain:
                api_bm, api_sf = bm_sf_by_domain[dom_norm]
                if not _clean(rec_with_meta.get("bm")) and api_bm:
                    rec_with_meta["bm"] = api_bm
                if not _clean(rec_with_meta.get("sf")) and api_sf:
                    rec_with_meta["sf"] = api_sf
            rows_to_append.append(build_ss_handoff_row(rec_with_meta, {}, ctype, shared_ts))

        if not rows_to_append:
            return 0

        # Phase 3 (short lock): deduplicate and append rows cleanly to the worksheet
        async with _get_handoff_lock():
            cache_entry = _SS_WS_CACHE.get(loop_id)
            if agc is None and cache_entry is not None and cache_entry.get("ws") is not None:
                ws = cache_entry["ws"]
                existing_domains = cache_entry["existing_domains"]

            final_rows: List[List[str]] = []
            seen_final: set = set()
            for r_app in rows_to_append:
                d_raw = _clean(r_app[2]) if len(r_app) > 2 else ""
                d_norm = _norm_domain(d_raw)
                if not d_norm or d_norm in existing_domains or d_raw.lower() in existing_domains or d_norm in seen_final:
                    continue
                seen_final.add(d_norm)
                final_rows.append(r_app)
            if not final_rows:
                return 0
            try:
                await ws.append_rows(final_rows, value_input_option="USER_ENTERED", table_range="A1:N1")
            except Exception:
                _SS_WS_CACHE.pop(loop_id, None)
                raise
            for r_app in final_rows:
                d_raw = _clean(r_app[2]) if len(r_app) > 2 else ""
                if d_raw:
                    existing_domains.add(d_raw.lower())
                    existing_domains.add(_norm_domain(d_raw))
            logger.info(f"📤 SS Handoff: Appended {len(final_rows)} unique published domain(s) to '{getattr(ws, 'title', SS_HANDOFF_TAB_NAME)}'.")
            return len(final_rows)
    finally:
        for dn in reserved_norms:
            _IN_FLIGHT_DOMAINS.discard(dn)
