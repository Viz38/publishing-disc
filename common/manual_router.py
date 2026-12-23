"""Python-based manual failure routing, validation/rework sync, and per-IE MIS rollup.

Replaces Apps Script heavy lifting to avoid Google Apps Script daily quotas:
1. route_manual_failures_to_ies(): Routes failed rows from CF_IF_Engine_Database
   and Bulk Manual Cases - AutoAsign to eligible IEs' individual spreadsheets
   (Col E != "Out") enforcing a 20-domain active batch cap per IE tab, deduplicating
   already-assigned domains across all IE sheets, setting Col BM = "To be picked" and
   Col BN = IE Email, invoking immediate per-IE writeback, and updating Cols F & G.
2. sync_completed_ie_rows_to_main_sheet_async(): Syncs completed ("Done" in Col BM)
   Discovery & CPT IE rows back to CF_IF_Engine_Database, validates completeness before
   crediting Engine Clear Time / Completed count (resetting incomplete rows back to
   "To be picked" for rework), executes main-sheet Tracxn movements/hashtags on newly
   curated Discovery rows, and executes CPT Publish Write API when ready.
3. sync_manual_mis_and_history(): Records yesterday's per-IE counts into
   IE - Assignment History (gid=94668863) and rolls up Daily, Weekly, and Monthly MIS.
4. run_manual_ie_monitor_async(): Detached 5-minute background monitor syncing Done
   rows and filling open <20 batch slots across "In" IEs.
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import aiohttp

import common.cdp_integration as _cdp_mod
from common.cdp_integration import (
    VAL_MISMATCH,
    VAL_NOT_FOUND,
    classify_manual_team_with_reason,
    clean_company_name,
    is_cdp_ready_for_publish,
    normalize_address,
    normalize_logo_url,
    publish_cdp_to_tracxn_async,
)
from common.pipeline_engine import _format_sheet_cell, get_gspread_client_General, is_row_tracxn_movement_completed
from common.schema_constants import (
    COL_ADDRESS,
    COL_CDP_SHEET,
    COL_COMPANY_NAME,
    COL_CURATION_SHEET,
    COL_CURATION_TYPE,
    COL_DOMAIN,
    COL_DOMAIN_PROFILE_ID,
    COL_ELIGIBLE_CPT,
    COL_EMAIL,
    COL_ENGINE_CLEARED_TIME,
    COL_ERROR_REASON,
    COL_FEED_ID,
    COL_FEED_NAME,
    COL_FEED_NUM,
    COL_FEED_VERIFICATION,
    COL_FY,
    COL_HASHTAGS_ADDED,
    COL_IF_ID,
    COL_IF_NAME,
    COL_IF_NUM,
    COL_LD,
    COL_LINKEDIN,
    COL_LOGO,
    COL_MANUAL_WORK,
    COL_PHONE,
    COL_PUBLISHED_STATUS,
    COL_PUBLISH_FUNNEL_ID,
    COL_PUBLISH_FUNNEL_NAME,
    COL_SD,
    COL_SOCIAL_MEDIA,
    COL_WRITE_API_PF_STATUS,
    COL_WRITE_API_STATUS,
    TOTAL_SCHEMA_COLUMNS,
    col_letter,
    is_p0_payload,
)
from common.sr_integration import (
    is_operations_row_eligible_for_cpt,
    is_valid_sd_ld,
    merge_sr_and_discovery_hashtags,
)

logger = logging.getLogger("ManualRouter")

from common.sheet_registry import get_sheet_id, get_sheet_int, get_sheet_str

SOURCE_SHEET_ID = get_sheet_id("SHEET1_ID")
SOURCE_TAB_NAME = get_sheet_str("CF_EXTRACTING_SHEET_NAME")
CONFIG_SHEET_ID = get_sheet_id("MANUAL_ROSTER_SHEET_ID")
CONFIG_TAB_NAME = get_sheet_str("IE_ROSTER_TAB_NAME")
BULK_TAB_GID = get_sheet_int("MANUAL_BULK_GID")
HISTORY_TAB_GID = get_sheet_int("MANUAL_HISTORY_GID")
MIS_SHEET_ID = get_sheet_id("MIS_SHEET_ID")
MANUAL_MIS_GID = get_sheet_int("MANUAL_MIS_GID")

DEFAULT_IE_BATCH_CAP = 20
STATUS_TO_BE_PICKED = "To be picked"


def _ie_tab_status_col(vals: List[List[Any]]) -> int:
    """Return 0-based status column index on an IE sheet (49/AX for 49-col, 64/BM for legacy 64-col)."""
    if vals and len(vals[0]) >= 65:
        return 64
    return 49


def _extract_sheet_id(link: str) -> str:
    m = re.search(r"/d/([a-zA-Z0-9_-]+)", link)
    if m:
        return m.group(1)
    return link if link and "/" not in link else ""


def _col(row: list, idx: int) -> str:
    return str(row[idx]).strip() if idx < len(row) and row[idx] is not None else ""


def _ist_now_str() -> str:
    now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    return now_ist.strftime("%d/%b/%Y %H:%M:%S")


def _clean_manual_cell(val: Any) -> str:
    s = str(val or "").strip()
    if s.lower() in ("manual - pending", "do not update"):
        return ""
    return s


def _is_cdp_rule7_complete(row: List[str]) -> bool:
    """Operations publishing gate: valid Company Name AND one of (Logo, FY, Address, LinkedIn)."""
    from common.cdp_rules import has_min_publish_cdp
    from common.schema_constants import COL_ADDRESS, COL_FY, COL_LINKEDIN, COL_LOGO
    return has_min_publish_cdp({
        "company_name": _col(row, COL_COMPANY_NAME),
        "logo": _col(row, COL_LOGO),
        "fy": _col(row, COL_FY),
        "address": _col(row, COL_ADDRESS),
        "linkedin": _col(row, COL_LINKEDIN),
    })


def route_manual_failures_to_ies(
    gc: Any = None,
    batch_cap: int = DEFAULT_IE_BATCH_CAP,
    on_ie_assigned: Optional[Callable[[Dict[str, Any], int, str], Any]] = None,
) -> dict:
    """
    Route failed domains to eligible IEs' individual sheets ('Discovery' and 'CPT'),
    enforcing an active non-'Done' batch cap of `batch_cap` (default 20) per IE tab,
    preventing cross-IE duplicates, firing `on_ie_assigned` right after each IE write,
    and updating Cols F & G (Assigned / Completed) in IE - Assignment Schedule.
    """
    gc = gc or get_gspread_client_General()
    config_ss = gc.open_by_key(CONFIG_SHEET_ID)
    ie_ws = config_ss.worksheet(CONFIG_TAB_NAME)
    ie_rows = ie_ws.get_all_values()[1:]
    if not ie_rows:
        return {"status": "skipped", "reason": "no IEs", "routed": 0}

    ie_list: List[Dict[str, Any]] = []
    for idx, r in enumerate(ie_rows, 2):
        email = _col(r, 1)
        is_in = _col(r, 2).lower() != "out"
        can_disc = _col(r, 3).lower() == "yes"
        can_cpt = _col(r, 4).lower() == "yes"
        sid = _extract_sheet_id(_col(r, 13)) or _extract_sheet_id(_col(r, 7))
        ie_list.append({
            "row_num": idx,
            "email": email,
            "can_disc": can_disc,
            "can_cpt": can_cpt,
            "is_in": is_in,
            "sheet_id": sid,
        })

    # Pre-scan all IE tabs once to count active (<20 cap) slots and collect already-assigned domains
    assigned_disc_domains = set()
    assigned_cpt_domains = set()
    ie_sheet_state: Dict[str, Dict[str, Any]] = {}
    for ie in ie_list:
        sid = ie["sheet_id"]
        if not ie["email"] or not sid:
            continue
        try:
            ie_ss = gc.open_by_key(sid)
            tab_state: Dict[str, Any] = {}
            for tab_name in ("Discovery", "CPT"):
                ws_tab = ie_ss.worksheet(tab_name)
                vals = ws_tab.get_all_values()
                st_idx = _ie_tab_status_col(vals)
                active_cnt = 0
                done_cnt = 0
                for r in vals[1:]:
                    d_low = _col(r, 0).lower()
                    if not d_low:
                        continue
                    if tab_name == "Discovery":
                        assigned_disc_domains.add(d_low)
                    else:
                        assigned_cpt_domains.add(d_low)
                    if _col(r, st_idx).lower() == "done":
                        done_cnt += 1
                    else:
                        active_cnt += 1
                tab_state[tab_name] = {
                    "ws": ws_tab,
                    "vals": vals,
                    "st_idx": st_idx,
                    "active": active_cnt,
                    "done": done_cnt,
                    "slots": max(0, batch_cap - active_cnt),
                }
            ie_sheet_state[sid] = tab_state
        except Exception as err:
            logger.debug(f"Pre-scan skipped for IE {ie['email']} ({sid}): {err}")

    def _eligible_pool(tab_name: str, cap_flag: str) -> List[Dict[str, Any]]:
        out = []
        for ie in ie_list:
            if not (ie["email"] and ie["is_in"] and ie[cap_flag] and ie["sheet_id"] in ie_sheet_state):
                continue
            slots = ie_sheet_state[ie["sheet_id"]][tab_name]["slots"]
            if slots > 0:
                out.append(ie)
        return out

    # Collect de-duplicated candidate rows preserving Operations 64-col schema + Team routing
    disc_candidates: List[List[str]] = []
    cpt_candidates: List[List[str]] = []
    seen_disc_cand = set(assigned_disc_domains)
    seen_cpt_cand = set(assigned_cpt_domains)

    # 1. Source: CF_IF_Engine_Database (49-col A..AW)
    src_ws = gc.open_by_key(SOURCE_SHEET_ID).worksheet(SOURCE_TAB_NAME)
    src_rows = src_ws.get_all_values()[2:]
    for row in src_rows:
        domain = _col(row, 0)
        d_low = domain.lower()
        if not domain:
            continue
        padded = [
            _format_sheet_cell(c) if i in (COL_EMAIL, COL_PHONE) else c
            for i, c in enumerate((list(row) + [""] * TOTAL_SCHEMA_COLUMNS)[:TOTAL_SCHEMA_COLUMNS])
        ]
        if _col(padded, COL_PUBLISHED_STATUS).upper() in ("PUBLISHED", "ALREADY_PUBLISHED"):
            continue
        _row_is_p0 = is_p0_payload(padded)
        team = _col(padded, COL_MANUAL_WORK)
        _fv_yes = _col(padded, COL_FEED_VERIFICATION).lower().startswith("yes")
        _non_p0_cpt = (not _row_is_p0) and _fv_yes and team == "CPT - Manual" and (not _is_cdp_rule7_complete(padded))
        from common.cdp_integration import is_escalated_case
        _non_p0_esc = (
            (not _row_is_p0)
            and team == "Discovery - Manual"
            and is_escalated_case(_col(padded, COL_IF_NUM), _col(padded, COL_FEED_NUM), _col(padded, COL_WRITE_API_STATUS))
        )
        if not _row_is_p0 and not _non_p0_cpt and not _non_p0_esc:
            continue
        if ((_row_is_p0 and team in ("Discovery - Manual", "SR - Manual")) or _non_p0_esc) and d_low not in seen_disc_cand:
            seen_disc_cand.add(d_low)
            disc_candidates.append(padded)
        if (team == "CPT - Manual" or (_row_is_p0 and team in ("Discovery - Manual", "SR - Manual") and not _is_cdp_rule7_complete(padded))) and d_low not in seen_cpt_cand:
            seen_cpt_cand.add(d_low)
            cpt_candidates.append(padded)

    # Prioritize P0 rows ahead of Non-P0 rows in both Discovery and CPT manual queues
    disc_candidates.sort(key=lambda r: (0 if is_p0_payload(r) else 1))
    cpt_candidates.sort(key=lambda r: (0 if is_p0_payload(r) else 1))

    # 2. Source: Bulk Manual Cases - AutoAsign
    bulk_ws = config_ss.get_worksheet_by_id(BULK_TAB_GID) if BULK_TAB_GID is not None else None
    if bulk_ws:
        bulk_rows = bulk_ws.get_all_values()[2:]
        for row in bulk_rows:
            domain = _col(row, 0)
            d_low = domain.lower()
            if not domain:
                continue
            padded = [
                _format_sheet_cell(c) if i in (COL_EMAIL, COL_PHONE) else c
                for i, c in enumerate((list(row) + [""] * TOTAL_SCHEMA_COLUMNS)[:TOTAL_SCHEMA_COLUMNS])
            ]
            team = _col(padded, COL_MANUAL_WORK)
            cpt_eligible = _col(padded, COL_ELIGIBLE_CPT).upper() == "YES"
            is_cpt = team == "CPT - Manual" or (not team and cpt_eligible)
            if is_cpt and d_low not in seen_cpt_cand:
                seen_cpt_cand.add(d_low)
                cpt_candidates.append(padded)
            elif not is_cpt and d_low not in seen_disc_cand:
                seen_disc_cand.add(d_low)
                disc_candidates.append(padded)

    per_ie_buckets: Dict[str, Dict[str, List[List[str]]]] = {}

    def _distribute(candidates: List[List[str]], tab_name: str, cap_flag: str) -> None:
        pool = _eligible_pool(tab_name, cap_flag)
        if not pool or not candidates:
            return
        idx_rr = 0
        for padded in candidates:
            pool = [ie for ie in pool if ie_sheet_state[ie["sheet_id"]][tab_name]["slots"] > 0]
            if not pool:
                break
            ie = pool[idx_rr % len(pool)]
            idx_rr += 1
            sid = ie["sheet_id"]
            ie_sheet_state[sid][tab_name]["slots"] -= 1
            st_idx = ie_sheet_state[sid][tab_name].get("st_idx", TOTAL_SCHEMA_COLUMNS)
            row_for_ie = (padded + [""] * max(0, st_idx - len(padded)))[:st_idx] + [STATUS_TO_BE_PICKED, ie["email"]]
            per_ie_buckets.setdefault(sid, {"Discovery": [], "CPT": []})[tab_name].append(row_for_ie)

    _distribute(disc_candidates, "Discovery", "can_disc")
    _distribute(cpt_candidates, "CPT", "can_cpt")

    # 3. Push to each IE's sheet with immediate per-IE writeback & count Assigned / Completed
    stats_values: List[List[Any]] = []
    routed_total = 0
    for ie in ie_list:
        sid = ie["sheet_id"]
        if not ie["email"] or not sid or sid not in ie_sheet_state:
            stats_values.append(["", ""])
            continue
        try:
            assigned = 0
            completed = 0
            for tab_name in ("Discovery", "CPT"):
                t_info = ie_sheet_state[sid][tab_name]
                ws = t_info["ws"]
                vals = t_info["vals"]
                fresh = per_ie_buckets.get(sid, {}).get(tab_name, [])
                if fresh:
                    start_row = max(len(vals), 1) + 1
                    ws.update(range_name=f"A{start_row}", values=fresh, value_input_option="USER_ENTERED")
                    routed_total += len(fresh)
                    vals.extend(fresh)
                    if on_ie_assigned is not None:
                        try:
                            on_ie_assigned(ie, len(fresh), tab_name)
                        except Exception as cb_err:
                            logger.debug(f"on_ie_assigned callback error for {ie['email']}: {cb_err}")
                for r in vals[1:]:
                    if _col(r, 0):
                        assigned += 1
                        if _col(r, t_info.get("st_idx", TOTAL_SCHEMA_COLUMNS)).lower() == "done":
                            completed += 1
            stats_values.append([assigned, completed])
        except Exception:
            stats_values.append(["", ""])

    if stats_values:
        ie_ws.update(range_name=f"F2:G{len(stats_values) + 1}", values=stats_values, value_input_option="USER_ENTERED")
    return {"status": "ok", "routed": routed_total}


async def sync_completed_ie_rows_to_main_sheet_async(
    gc: Any = None,
    tracxn_token: str = "",
    session: Optional[aiohttp.ClientSession] = None,
) -> Dict[str, Any]:
    """
    Scans all IE sheets ('Discovery' and 'CPT') for rows where Col BM (idx 64) == 'Done',
    validates completeness BEFORE crediting Published / Engine Clear Time (Col T),
    resets incomplete rows back to 'To be picked' for rework, triggers main-sheet Tracxn
    movements/hashtags on completed Discovery rows, and executes CPT Publish Write API.
    """
    def _load_initial_sheets_sync():
        _gc = gc or get_gspread_client_General()
        _config_ss = _gc.open_by_key(CONFIG_SHEET_ID)
        _ie_ws = _config_ss.worksheet(CONFIG_TAB_NAME)
        _ie_rows = _ie_ws.get_all_values()[1:]
        _src_ws = _gc.open_by_key(SOURCE_SHEET_ID).worksheet(SOURCE_TAB_NAME)
        _src_vals = _src_ws.get_all_values()
        return _gc, _ie_rows, _src_ws, _src_vals

    gc, ie_rows, src_ws, src_vals = await asyncio.to_thread(_load_initial_sheets_sync)
    domain_to_main: Dict[str, Tuple[int, List[str]]] = {}
    for r_num, m_row in enumerate(src_vals[2:], 3):
        dom = _col(m_row, 0).lower()
        if dom:
            domain_to_main[dom] = (r_num, (list(m_row) + [""] * TOTAL_SCHEMA_COLUMNS)[:TOTAL_SCHEMA_COLUMNS])

    cached_funnel_map = None

    write_apis_enabled = os.getenv("ENABLE_TRACXN_WRITE_APIS", "true").strip().lower() != "false"
    close_sess = False
    http_sess = session

    now_ist = _ist_now_str()
    main_updates: List[Dict[str, Any]] = []
    published_cnt = 0
    rework_cnt = 0
    synced_cnt = 0
    rerouted_cpt_cnt = 0

    try:
        if http_sess is None and write_apis_enabled:
            http_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
            close_sess = True

        from common.pipeline_engine import (
            Return_Funnel_FeedWise,
            TRACXN_CLIENT,
            TRACXN_KEY_MANAGER,
            WriteAPI_Domain_Funnel_async,
            _lookup_feed_mapping_row,
            sync_post_movement_hashtags_async,
        )
        from common.industry_funnel_map import resolve_industry_funnel

        for ir in ie_rows:
            email = _col(ir, 1)
            sid = _extract_sheet_id(_col(ir, 7))
            if not email or not sid:
                continue
            try:
                ie_ss = await asyncio.to_thread(gc.open_by_key, sid)
            except Exception:
                continue

            for tab_name in ("Discovery", "CPT"):
                try:
                    def _read_ie_tab(_ss=ie_ss, _tn=tab_name):
                        _ws = _ss.worksheet(_tn)
                        return _ws, _ws.get_all_values()
                    ws_tab, tab_rows = await asyncio.to_thread(_read_ie_tab)
                except Exception:
                    continue

                st_idx = _ie_tab_status_col(tab_rows)
                st_col = col_letter(st_idx)
                is_legacy_ie = st_idx == 64
                ie_resets: List[Dict[str, Any]] = []
                for ie_rnum, ie_row in enumerate(tab_rows[1:], 2):
                    dom = _col(ie_row, 0).lower()
                    bm_status = _col(ie_row, st_idx).lower()
                    if not dom or bm_status != "done" or dom not in domain_to_main:
                        continue

                    m_rnum, m_row = domain_to_main[dom]
                    dpid = _col(m_row, COL_DOMAIN_PROFILE_ID) or _col(ie_row, COL_DOMAIN_PROFILE_ID)
                    if dpid and not m_row[COL_DOMAIN_PROFILE_ID]:
                        m_row[COL_DOMAIN_PROFILE_ID] = dpid

                    if tab_name == "Discovery":
                        # Map Discovery columns from IE row (49-col or legacy 64-col) to 49-col Main Console
                        disc_map = (
                            ((37, COL_SD), (38, COL_LD), (39, COL_IF_NUM), (40, COL_IF_NAME), (41, COL_IF_ID),
                             (44, COL_FEED_NUM), (45, COL_FEED_NAME), (46, COL_FEED_ID),
                             (48, COL_PUBLISH_FUNNEL_NAME), (49, COL_PUBLISH_FUNNEL_ID))
                            if is_legacy_ie else
                            tuple((c, c) for c in (COL_SD, COL_LD, COL_IF_NUM, COL_IF_NAME, COL_IF_ID,
                                                   COL_FEED_NUM, COL_FEED_NAME, COL_FEED_ID,
                                                   COL_PUBLISH_FUNNEL_NAME, COL_PUBLISH_FUNNEL_ID))
                        )
                        for src_i, dst_i in disc_map:
                            val_c = _clean_manual_cell(_col(ie_row, src_i))
                            if val_c:
                                m_row[dst_i] = val_c

                        cur_complete = (
                            is_valid_sd_ld(m_row[COL_SD], m_row[COL_LD])
                            and bool(_col(m_row, COL_IF_NUM) or _col(m_row, COL_IF_NAME) or _col(m_row, COL_IF_ID))
                            and bool(_col(m_row, COL_FEED_NUM) or _col(m_row, COL_FEED_NAME) or _col(m_row, COL_FEED_ID))
                        )
                        if not cur_complete:
                            ie_resets.append({"range": f"{st_col}{ie_rnum}", "values": [[STATUS_TO_BE_PICKED]]})
                            rework_cnt += 1
                            continue

                        if not _col(m_row, COL_PUBLISH_FUNNEL_ID) and (_col(m_row, COL_FEED_NUM) or _col(m_row, COL_FEED_NAME)):
                            try:
                                if cached_funnel_map is None:
                                    cached_funnel_map = await asyncio.to_thread(Return_Funnel_FeedWise, gc)
                                fm = cached_funnel_map or {}
                                matched_fm = _lookup_feed_mapping_row(
                                    _col(m_row, COL_IF_NAME),
                                    _col(m_row, COL_FEED_NAME) or _col(m_row, COL_FEED_NUM),
                                    fm.get("FeedNumFunnelMap", {}),
                                    fm.get("FeedNameFunnelMap", {}),
                                )
                                if matched_fm and len(matched_fm) > 6 and matched_fm[6]:
                                    m_row[COL_PUBLISH_FUNNEL_NAME] = _col(m_row, COL_PUBLISH_FUNNEL_NAME) or str(matched_fm[5] or "")
                                    m_row[COL_PUBLISH_FUNNEL_ID] = str(matched_fm[6])
                            except Exception:
                                pass
                        if not _col(m_row, COL_PUBLISH_FUNNEL_ID) and _col(m_row, COL_PUBLISH_FUNNEL_NAME):
                            pf_name_r, pf_id_r = resolve_industry_funnel(_col(m_row, COL_PUBLISH_FUNNEL_NAME))
                            if pf_id_r:
                                m_row[COL_PUBLISH_FUNNEL_NAME] = _col(m_row, COL_PUBLISH_FUNNEL_NAME) or pf_name_r
                                m_row[COL_PUBLISH_FUNNEL_ID] = pf_id_r

                        # Trigger Tracxn CF->IF, Feed Assoc, IF->PF, and Hashtags Write APIs ON MAIN CONSOLE
                        if write_apis_enabled and http_sess is not None and dpid and _col(m_row, COL_IF_ID):
                            try:
                                tok = tracxn_token or (
                                    await TRACXN_CLIENT._acquire_token()
                                    if TRACXN_CLIENT is not None
                                    else (await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else "")
                                )
                                cf_fid = getattr(TRACXN_CLIENT, "CENTRAL_FUNNEL_ID", "5dc559138787070a80be21ba") if TRACXN_CLIENT else "5dc559138787070a80be21ba"
                                src_cf = _col(m_row, 2) or cf_fid
                                ind_fid = _col(m_row, COL_IF_ID)
                                feed_fid = _col(m_row, COL_FEED_ID)
                                pf_fid = _col(m_row, COL_PUBLISH_FUNNEL_ID)

                                if _col(m_row, COL_WRITE_API_STATUS).upper() not in ("DONE", "YES", "TRUE", "MOVED", "MOVED_OUT") and ind_fid:
                                    cf_res = await WriteAPI_Domain_Funnel_async(
                                        dpid, src_cf, "", "", ind_fid, "MOVED_OUT", "IE Curation Sync", tok, session=http_sess
                                    )
                                    m_row[COL_WRITE_API_STATUS] = "DONE" if cf_res in ("TRUE", "DONE") else str(cf_res or "FAILED")

                                if TRACXN_CLIENT is not None and feed_fid and m_row[COL_WRITE_API_STATUS] == "DONE":
                                    await TRACXN_CLIENT.associate_feed_to_company(http_sess, dpid, feed_fid)

                                if _col(m_row, COL_WRITE_API_PF_STATUS).upper() not in ("DONE", "YES", "TRUE", "MOVED", "MOVED_OUT") and ind_fid and pf_fid:
                                    pf_res = await WriteAPI_Domain_Funnel_async(
                                        dpid, ind_fid, None, None, pf_fid, "MOVED_OUT", "IE Curation Sync", tok, session=http_sess, is_pf_move=True
                                    )
                                    m_row[COL_WRITE_API_PF_STATUS] = "DONE" if pf_res in ("TRUE", "DONE") else str(pf_res or "FAILED")

                                t_if, t_pf, t_disc, _ = await sync_post_movement_hashtags_async(
                                    dom,
                                    m_row[COL_WRITE_API_STATUS],
                                    m_row[COL_WRITE_API_PF_STATUS],
                                    "",
                                    "",
                                    _col(m_row, COL_HASHTAGS_ADDED),
                                    industry_funnel_id=ind_fid,
                                    output_data_if=_col(m_row, COL_IF_NUM),
                                    token=tok,
                                    session=http_sess,
                                )
                                existing_tags = [t.strip() for t in _col(m_row, COL_HASHTAGS_ADDED).split(",") if t.strip()]
                                merged_tags = merge_sr_and_discovery_hashtags(
                                    existing_tags,
                                    m_row[COL_SD],
                                    m_row[COL_LD],
                                    m_row[COL_WRITE_API_STATUS],
                                    m_row[COL_WRITE_API_PF_STATUS],
                                    tag_status_if=t_if,
                                    tag_status_pf=t_pf,
                                    tag_status_discovery=t_disc,
                                )
                                if merged_tags:
                                    m_row[COL_HASHTAGS_ADDED] = ", ".join(merged_tags)
                            except Exception as move_err:
                                logger.warning(f"Manual Sync movement error for {dom}: {move_err}")

                        m_row[COL_ELIGIBLE_CPT] = "Yes" if is_operations_row_eligible_for_cpt(m_row) else "No"
                        main_updates.append({"range": f"U{m_rnum}:AI{m_rnum}", "values": [m_row[COL_SD : COL_ELIGIBLE_CPT + 1]]})

                    else:  # tab_name == "CPT"
                        cdp_map = (
                            ((55, COL_COMPANY_NAME), (56, COL_FY), (57, COL_LOGO), (58, COL_ADDRESS),
                             (59, COL_SOCIAL_MEDIA), (60, COL_EMAIL))
                            if is_legacy_ie else
                            tuple((c, c) for c in (COL_COMPANY_NAME, COL_FY, COL_LOGO, COL_ADDRESS,
                                                   COL_LINKEDIN, COL_SOCIAL_MEDIA, COL_EMAIL, COL_PHONE))
                        )
                        for src_i, dst_i in cdp_map:
                            val_c = _clean_manual_cell(_col(ie_row, src_i))
                            if val_c:
                                if dst_i == COL_COMPANY_NAME:
                                    val_c = clean_company_name(val_c, domain=dom)
                                elif dst_i == COL_LOGO:
                                    val_c = normalize_logo_url(val_c, domain=dom) or val_c
                                elif dst_i == COL_ADDRESS:
                                    val_c = normalize_address(val_c)
                                m_row[dst_i] = val_c

                        if not _is_cdp_rule7_complete(m_row):
                            ie_resets.append({"range": f"{st_col}{ie_rnum}", "values": [[STATUS_TO_BE_PICKED]]})
                            rework_cnt += 1
                            continue

                        main_updates.append({
                            "range": f"AJ{m_rnum}:AQ{m_rnum}",
                            "values": [[_format_sheet_cell(v) for v in m_row[COL_COMPANY_NAME : COL_PHONE + 1]]],
                        })

                    # Check full readiness on Main Sheet: valid Movements/Curation + Rule 7 CDP -> Publish
                    curation_ready = (
                        is_operations_row_eligible_for_cpt(m_row)
                        or (is_row_tracxn_movement_completed(m_row) and is_valid_sd_ld(m_row[COL_SD], m_row[COL_LD]))
                    )
                    cdp_ready = _is_cdp_rule7_complete(m_row)

                    if curation_ready and cdp_ready:
                        if _col(m_row, COL_PUBLISHED_STATUS).upper() not in ("PUBLISHED", "ALREADY_PUBLISHED") and write_apis_enabled and dpid:
                            cdp_dict = {
                                "company_name": _col(m_row, COL_COMPANY_NAME),
                                "fy": _col(m_row, COL_FY),
                                "logo": _col(m_row, COL_LOGO),
                                "address": _col(m_row, COL_ADDRESS),
                                "linkedin": _col(m_row, COL_LINKEDIN),
                                "social_media": _col(m_row, COL_SOCIAL_MEDIA),
                                "email": _col(m_row, COL_EMAIL),
                                "phone": _col(m_row, COL_PHONE),
                                "sd": _col(m_row, COL_SD),
                                "ld": _col(m_row, COL_LD),
                            }
                            tok_pub = tracxn_token or (
                                await TRACXN_CLIENT._acquire_token()
                                if TRACXN_CLIENT is not None
                                else (await TRACXN_KEY_MANAGER.acquire() if hasattr(TRACXN_KEY_MANAGER, "acquire") else "")
                            )
                            tags_pub = [t.strip() for t in _col(m_row, COL_HASHTAGS_ADDED).split(",") if t.strip()]
                            pub_status = await _cdp_mod.publish_cdp_to_tracxn_async(
                                dom, dpid, cdp_dict, tok_pub, session=http_sess, hashtags=tags_pub or None
                            )
                            m_row[COL_PUBLISHED_STATUS] = pub_status
                            if pub_status in ("PUBLISHED", "ALREADY_PUBLISHED"):
                                m_row[COL_ENGINE_CLEARED_TIME] = now_ist
                                m_row[COL_MANUAL_WORK] = ""
                                m_row[COL_ERROR_REASON] = ""
                                published_cnt += 1
                            main_updates.append({"range": f"N{m_rnum}", "values": [[m_row[COL_ENGINE_CLEARED_TIME]]]})
                            main_updates.append({"range": f"AR{m_rnum}", "values": [[m_row[COL_PUBLISHED_STATUS]]]})
                            main_updates.append({"range": f"AT{m_rnum}", "values": [[m_row[COL_MANUAL_WORK]]]})
                            main_updates.append({"range": f"T{m_rnum}", "values": [[m_row[COL_ERROR_REASON]]]})
                    elif curation_ready and not cdp_ready:
                        team_n, reason_n = classify_manual_team_with_reason(
                            "DONE", "SUCCESS", _col(m_row, COL_IF_NUM), _col(m_row, COL_FEED_NUM), _col(m_row, COL_SD), _col(m_row, COL_LD),
                            {
                                "company_name": _col(m_row, COL_COMPANY_NAME) or VAL_NOT_FOUND,
                                "fy": _col(m_row, COL_FY) or VAL_NOT_FOUND,
                                "logo": _col(m_row, COL_LOGO) or VAL_NOT_FOUND,
                                "address": _col(m_row, COL_ADDRESS) or VAL_NOT_FOUND,
                                "social_media": _col(m_row, COL_SOCIAL_MEDIA) or VAL_NOT_FOUND,
                                "contact_details": _col(m_row, COL_EMAIL) or _col(m_row, COL_PHONE) or VAL_NOT_FOUND,
                            },
                        )
                        if team_n:
                            m_row[COL_MANUAL_WORK] = team_n
                            m_row[COL_ERROR_REASON] = reason_n
                            rerouted_cpt_cnt += 1
                            main_updates.append({"range": f"AT{m_rnum}", "values": [[m_row[COL_MANUAL_WORK]]]})
                            main_updates.append({"range": f"T{m_rnum}", "values": [[m_row[COL_ERROR_REASON]]]})

                    synced_cnt += 1

                if ie_resets:
                    def _flush_ie_resets(_ws=ws_tab, _resets=list(ie_resets)):
                        for _i in range(0, len(_resets), 250):
                            _ws.batch_update(_resets[_i : _i + 250], value_input_option="RAW")
                    await asyncio.to_thread(_flush_ie_resets)

        if main_updates:
            def _flush_main_updates(_ws=src_ws, _upd=list(main_updates)):
                for _i in range(0, len(_upd), 250):
                    _ws.batch_update(_upd[_i : _i + 250], value_input_option="USER_ENTERED")
            await asyncio.to_thread(_flush_main_updates)
    finally:
        if close_sess and http_sess is not None:
            await http_sess.close()

    return {
        "status": "ok",
        "synced": synced_cnt,
        "published": published_cnt,
        "reset_for_rework": rework_cnt,
        "rerouted_to_cpt": rerouted_cpt_cnt,
    }


async def run_manual_ie_monitor_async(interval_seconds: int = 300) -> None:
    """Detached 5-minute background monitor: sync completed IE rows (freeing slots) then dispatch batches."""
    while True:
        try:
            sync_res = await sync_completed_ie_rows_to_main_sheet_async()
            if sync_res.get("synced") or sync_res.get("reset_for_rework") or sync_res.get("published"):
                logger.info(f"Manual IE Sync Monitor: {sync_res}")
        except Exception as s_err:
            logger.error(f"Manual IE Sync Monitor error: {s_err}")
        try:
            route_res = await asyncio.to_thread(route_manual_failures_to_ies, None, DEFAULT_IE_BATCH_CAP, None)
            if route_res.get("routed"):
                logger.info(f"Manual IE Dispatch Monitor (cap={DEFAULT_IE_BATCH_CAP}): {route_res}")
        except Exception as r_err:
            logger.error(f"Manual IE Dispatch Monitor error: {r_err}")
        await asyncio.sleep(interval_seconds)


def sync_manual_mis_and_history(date_str: str | None = None) -> dict:
    """Log yesterday's per-IE counts to IE - Assignment History and roll up Manual Assignments - MIS."""
    gc = get_gspread_client_General()
    config_ss = gc.open_by_key(CONFIG_SHEET_ID)
    ie_ws = config_ss.worksheet(CONFIG_TAB_NAME)
    history_ws = config_ss.get_worksheet_by_id(HISTORY_TAB_GID) if HISTORY_TAB_GID is not None else None
    if not history_ws:
        raise RuntimeError("MANUAL_HISTORY_GID must be set in .env")

    target_dt = (datetime.now() - timedelta(days=1)).date() if not date_str else datetime.strptime(date_str, "%d-%m-%Y").date()
    target_dmy = target_dt.strftime("%d-%m-%Y")

    ie_rows = ie_ws.get_all_values()[1:]
    history_rows = []
    for r in ie_rows:
        email = _col(r, 1)
        sid = _extract_sheet_id(_col(r, 7))
        if not email or not sid:
            continue
        counts = [0] * 12  # industry, feed, sd, ld, name, fy, logo, addr, social, contact, assigned, completed
        try:
            ie_ss = gc.open_by_key(sid)
            for tab_name in ("Discovery", "CPT"):
                ws = ie_ss.worksheet(tab_name)
                vals = ws.get_all_values()
                st_idx = _ie_tab_status_col(vals)
                is_legacy_ie = st_idx == 64
                stat_cols = (
                    (40, 44, 37, 38, 55, 56, 57, 58, 59, 60)
                    if is_legacy_ie else
                    (COL_IF_NAME, COL_FEED_NUM, COL_SD, COL_LD, COL_COMPANY_NAME, COL_FY, COL_LOGO, COL_ADDRESS, COL_SOCIAL_MEDIA, COL_EMAIL)
                )
                for row in vals[1:]:
                    if not _col(row, 0):
                        continue
                    counts[10] += 1
                    if _col(row, st_idx).lower() == "done":
                        counts[11] += 1
                    for idx_map, col_idx in enumerate(stat_cols):
                        if _col(row, col_idx):
                            counts[idx_map] += 1
        except Exception:
            pass
        history_rows.append([target_dmy, email] + counts)

    if history_rows:
        history_ws.append_rows(history_rows, value_input_option="RAW")

    # Roll up Daily, Weekly (Mon-Sun clamped to month), Monthly into Manual Assignments - MIS
    month_start = target_dt.replace(day=1)
    month_end = (target_dt.replace(month=target_dt.month + 1, day=1) - timedelta(days=1)) if target_dt.month < 12 else target_dt.replace(day=31)
    raw_ws = target_dt - timedelta(days=target_dt.weekday())
    week_start = max(month_start, raw_ws)
    week_end = min(month_end, raw_ws + timedelta(days=6))

    all_hist = history_ws.get_all_values()[1:]
    daily_map, weekly_map, monthly_map = {}, {}, {}
    for hr in all_hist:
        d_s, em = _col(hr, 0), _col(hr, 1).lower()
        if not d_s or not em:
            continue
        try:
            dv = datetime.strptime(d_s, "%d-%m-%Y").date()
        except ValueError:
            continue
        nums = [int(float(_col(hr, i) or 0)) for i in range(2, 14)]
        # Map to MIS columns: Assigned(10), Completed(11), Industry(0), Feed(1), SD/LD(2+3), Name(4), FY(5), Logo(6), Addr(7), Social(8), Contact(9)
        mis_nums = [nums[10], nums[11], nums[0], nums[1], nums[2] + nums[3], nums[4], nums[5], nums[6], nums[7], nums[8], nums[9]]
        if dv == target_dt:
            daily_map[em] = mis_nums
        if week_start <= dv <= week_end:
            weekly_map[em] = [a + b for a, b in zip(weekly_map.get(em, [0] * 11), mis_nums)]
        if month_start <= dv <= month_end:
            monthly_map[em] = [a + b for a, b in zip(monthly_map.get(em, [0] * 11), mis_nums)]

    if MANUAL_MIS_GID is None:
        raise RuntimeError("MANUAL_MIS_GID must be set in .env")
    mis_ws = gc.open_by_key(MIS_SHEET_ID).get_worksheet_by_id(MANUAL_MIS_GID)
    mis_vals = mis_ws.get_all_values()
    updates = []
    for section_map, start_row in ((daily_map, 4), (weekly_map, 23), (monthly_map, 42)):
        block = []
        for offset in range(15):
            r_idx = start_row - 1 + offset
            if r_idx >= len(mis_vals):
                break
            em = _col(mis_vals[r_idx], 1).lower()
            block.append(section_map.get(em, [0] * 11))
        if block:
            updates.append({"range": f"C{start_row}:M{start_row + len(block) - 1}", "values": block})

    if updates:
        mis_ws.batch_update(updates, value_input_option="RAW")

    return {"status": "ok", "date": target_dmy, "ies_logged": len(history_rows)}
