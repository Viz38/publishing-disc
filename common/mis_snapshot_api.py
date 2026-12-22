"""
Standardized v1 Daily MIS Snapshot Storage & REST API for OR-Engine.

Matches FWD Engine (`Discovery-Engine/common/mis_snapshot_api.py`) identically so Central MIS
Apps Script can query `GET /discovery/mis-snapshot?date=YYYY-MM-DD` directly instead of
scraping Google Sheets.

  - Persists immutable JSON snapshots atomically (`*.tmp` -> `os.replace`) to:
      `Logs/mis_snapshot_YYYY-MM-DD.json`
      `Logs/mis_snapshot_latest.json`
  - Reads OR Console (`SHEET1_ID`) and IE Roster (`IE_ROSTER_SHEET_ID`) strictly from `.env`
    (zero hardcoded spreadsheet IDs or secrets).
  - Exposes standardized FastAPI endpoints under both `/discovery` and `/sheet1`:
      GET  {prefix}/mis-snapshot?date=YYYY-MM-DD   (accepts YYYY-MM-DD or DD-MM-YYYY; defaults to yesterday IST)
      GET  {prefix}/mis-snapshot/latest
      GET  {prefix}/mis-snapshot/dates
      POST {prefix}/mis-snapshot/build?date=YYYY-MM-DD
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from common.key_manager import ensure_env_loaded
from common.schema_constants import (
    IDX_ADDRESS,
    IDX_CF_IF_MOVEMENT,
    IDX_CLEAR_TIME,
    IDX_COMPANY_NAME,
    IDX_CURATION_TYPE,
    IDX_DOMAIN,
    IDX_EMAIL,
    IDX_ENGINE_CLEAR_TIME,
    IDX_ENGINE_PICK_TIME,
    IDX_ERROR_CODE,
    IDX_ERROR_REASON,
    IDX_FEED_NAME,
    IDX_FEED_NUM,
    IDX_FEED_VERIFICATION,
    IDX_FY,
    IDX_IF_PF_MOVEMENT,
    IDX_INDUSTRY_NAME,
    IDX_INDUSTRY_NUM,
    IDX_LINKEDIN,
    IDX_LOGO,
    IDX_MANUAL_WORK,
    IDX_PHONE,
    IDX_PICK_TIME,
    IDX_PUBLISHED_STATUS,
    IDX_SD,
    IDX_SOCIAL_MEDIA,
    IDX_SOURCE,
    IDX_STATUS,
    IDX_TICKET_ID,
    IDX_TYPE,
)

logger = logging.getLogger("MisSnapshotAPI")

MIS_SCHEMA_VERSION = "v1"
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_MON_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Exact 71 canonical keys matching PROCESSING_V3_KEYS in Central MIS mis_data_sync.js
MIS_METRIC_KEYS: Tuple[str, ...] = (
    "fetched", "rejected", "not_working", "unable_to_scrape", "parked",
    "irrelevant", "not_publishable", "redirecting", "accepted",
    "sd_ld_gen", "sd_ld_fail", "if_pred", "if_fail", "feed_pred",
    "feed_type_a", "feed_type_b", "feed_type_c", "feed_fail",
    "dp_4", "dp_4_nfhl",
    "dp_3", "dp_3_nfh", "dp_3_nfl", "dp_3_nhl", "dp_3_fhl",
    "dp_2", "dp_2_nf", "dp_2_nh", "dp_2_nl", "dp_2_fh", "dp_2_fl", "dp_2_hl",
    "dp_1", "dp_1_n", "dp_1_f", "dp_1_h", "dp_1_l",
    "dp_0",
    "opt_any_unique", "opt_linkedin", "opt_facebook", "opt_twitter", "opt_email", "opt_phone",
    "auto_published", "sent_to_manual", "pub_after_manual", "not_published", "total_published",
    "pub_type_a", "pub_type_b", "pub_type_c",
    "company_name_found", "fy_found", "logo_found", "address_found", "social_found", "contact_found",
    "ie_assigned", "ie_completed", "or_ss_done", "llm_cost_inr",
    "avg_ticket_tat_min", "ticket_tat_samples",
    "avg_proc_tat_min", "proc_tat_samples",
    "feed_accepted",
    "processed",
    "feed_rejected",
    "tc_pages_scraped",
    "waterfall_scraped",
    "gemini_api_calls",
)

_SKIP_CDP = {"", "-", "NOT FOUND", "MISMATCH", "NO_DATA", "PARKED_LLM", "N/A", "NONE", "NULL"}
_DONE_MOVES = {
    "DONE", "TRUE", "YES", "MOVED", "MOVED_OUT", "SNOOZED",
    "MARKED_IRRELEVANT", "MARKED_FOR_LATER", "ESCALATED", "SKIPPED_UNASSIGNABLE",
}


def _s(row: Sequence[Any], idx: int) -> str:
    if idx < 0 or idx >= len(row) or row[idx] is None:
        return ""
    return str(row[idx]).strip()


def _valid_cdp(val: str) -> bool:
    return val.strip().upper() not in _SKIP_CDP


def _parse_curation_bucket(raw: str) -> str:
    up = raw.strip().upper()
    if "A1" in up:
        return "A1"
    if "A2" in up:
        return "A2"
    if up in ("A", "TYPE A") or up.startswith("TYPE A"):
        return "A1"
    if up in ("B", "TYPE B") or "TYPE B" in up:
        return "B"
    if up in ("C", "TYPE C") or "TYPE C" in up:
        return "C"
    return "OTHER"


def normalize_snapshot_date(date_str: Optional[str]) -> Tuple[str, str]:
    """Accepts YYYY-MM-DD, DD-MM-YYYY, or None (yesterday IST). Returns (iso_date, dmy_date)."""
    s = str(date_str or "").strip()
    if not s:
        dt = (datetime.datetime.now(_IST) - datetime.timedelta(days=1)).date()
        return dt.strftime("%Y-%m-%d"), dt.strftime("%d-%m-%Y")
    m_iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m_iso:
        dt = datetime.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        return dt.strftime("%Y-%m-%d"), dt.strftime("%d-%m-%Y")
    m_dmy = re.match(r"^(\d{1,2})-(\d{1,2})-(\d{4})$", s)
    if m_dmy:
        dt = datetime.date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1)))
        return dt.strftime("%Y-%m-%d"), dt.strftime("%d-%m-%Y")
    raise ValueError(f"Unsupported date format: {date_str!r} (use YYYY-MM-DD or DD-MM-YYYY)")


def parse_or_datetime_ist(raw_val: Any) -> Optional[datetime.datetime]:
    """Parse OR Console / IE timestamp strings into IST-aware datetimes."""
    if isinstance(raw_val, datetime.datetime):
        return raw_val.astimezone(_IST) if raw_val.tzinfo else raw_val.replace(tzinfo=_IST)
    s = str(raw_val or "").strip()
    if not s:
        return None
    # e.g. "20/Dec/2026 10:30:00" or "20 Dec 2026 10:30:00"
    m = re.match(r"^(\d{1,2})[\s/\-]+([A-Za-z]{3})[\s/\-]+(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m and m.group(2).lower() in _MON_MAP:
        try:
            return datetime.datetime(
                int(m.group(3)), _MON_MAP[m.group(2).lower()], int(m.group(1)),
                int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
                tzinfo=_IST,
            )
        except ValueError:
            return None
    # e.g. "2026-12-20 10:30:00" or "2026-12-20T10:30:00"
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        try:
            return datetime.datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)),
                int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
                tzinfo=_IST,
            )
        except ValueError:
            return None
    # e.g. "20-12-2026 10:30:00" or "20-12-2026"
    m = re.match(r"^(\d{1,2})-(\d{1,2})-(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        try:
            return datetime.datetime(
                int(m.group(3)), int(m.group(2)), int(m.group(1)),
                int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
                tzinfo=_IST,
            )
        except ValueError:
            return None
    # e.g. "12/20/2026 10:30:00" (M/D/YYYY)
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        try:
            return datetime.datetime(
                int(m.group(3)), int(m.group(1)), int(m.group(2)),
                int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
                tzinfo=_IST,
            )
        except ValueError:
            return None
    return None


def extract_or_row_date_iso(row: Sequence[Any]) -> str:
    """Extract rowDate ISO (`YYYY-MM-DD`) strictly from OR Console Cols E..H timestamps."""
    for idx in (IDX_ENGINE_PICK_TIME, IDX_ENGINE_CLEAR_TIME, IDX_PICK_TIME, IDX_CLEAR_TIME):
        dt = parse_or_datetime_ist(_s(row, idx))
        if dt is not None:
            return dt.strftime("%Y-%m-%d")
    return ""


def _normalize_or_record(row: Sequence[Any]) -> Optional[Dict[str, Any]]:
    domain = _s(row, IDX_DOMAIN).lower()
    if not domain or domain in ("domain", "url"):
        return None

    ticket_id = _s(row, IDX_TICKET_ID)
    pick_dt = parse_or_datetime_ist(_s(row, IDX_ENGINE_PICK_TIME))
    clear_dt = parse_or_datetime_ist(_s(row, IDX_ENGINE_CLEAR_TIME))

    status_col = _s(row, IDX_STATUS).upper()
    type_col = _s(row, IDX_TYPE)
    err_code = _s(row, IDX_ERROR_CODE)
    err_reason = _s(row, IDX_ERROR_REASON)
    sd = _s(row, IDX_SD)
    if_num = _s(row, IDX_INDUSTRY_NUM).upper()
    if_name = _s(row, IDX_INDUSTRY_NAME)
    feed_num = _s(row, IDX_FEED_NUM)
    feed_name = _s(row, IDX_FEED_NAME)
    feed_verif = _s(row, IDX_FEED_VERIFICATION).lower()
    cf_st = _s(row, IDX_CF_IF_MOVEMENT).upper()
    pf_st = _s(row, IDX_IF_PF_MOVEMENT).upper()

    comp_name = _s(row, IDX_COMPANY_NAME) if _valid_cdp(_s(row, IDX_COMPANY_NAME)) else ""
    fy = _s(row, IDX_FY) if _valid_cdp(_s(row, IDX_FY)) else ""
    logo = _s(row, IDX_LOGO) if _valid_cdp(_s(row, IDX_LOGO)) else ""
    address = _s(row, IDX_ADDRESS) if _valid_cdp(_s(row, IDX_ADDRESS)) else ""
    li_raw = _s(row, IDX_LINKEDIN) if _valid_cdp(_s(row, IDX_LINKEDIN)) else ""
    sm_raw = _s(row, IDX_SOCIAL_MEDIA) if _valid_cdp(_s(row, IDX_SOCIAL_MEDIA)) else ""
    email_raw = _s(row, IDX_EMAIL) if _valid_cdp(_s(row, IDX_EMAIL)) else ""
    phone_raw = _s(row, IDX_PHONE) if _valid_cdp(_s(row, IDX_PHONE)) else ""

    pub_st = _s(row, IDX_PUBLISHED_STATUS).upper()
    cur_type = _parse_curation_bucket(_s(row, IDX_CURATION_TYPE))
    manual_work = _s(row, IDX_MANUAL_WORK)
    payload = _s(row, IDX_SOURCE) or "OR Console"

    is_published = pub_st in ("PUBLISHED", "ALREADY_PUBLISHED")
    combined_err = f"{status_col} {type_col} {err_code} {err_reason}".lower()
    if is_published:
        bucket = "accepted"
    elif "redirect" in combined_err:
        bucket = "redirecting"
    elif "parked" in combined_err:
        bucket = "parked"
    elif any(k in combined_err for k in ("not working", "nxdomain", "dns")):
        bucket = "not_working"
    elif (
        "unable to scrap" in combined_err
        or status_col in ("FAILED", "FAILED_SCRAPE")
    ):
        bucket = "unable_to_scrape"
    elif if_num == "22" or "IRRELEVANT" in if_num or "irrelevant" in if_name.lower():
        bucket = "irrelevant"
    elif pub_st == "REJECTED" or feed_verif.startswith("no") or if_num == "23" or "ESCALATED" in if_num:
        bucket = "not_publishable"
    elif status_col not in ("DONE", "SUCCESS") and not sd and not comp_name:
        bucket = "pending"
    else:
        bucket = "accepted"

    has_sd_ld = bool(sd and sd.upper() != "NO_DATA")
    has_if = bool(
        (if_num or if_name)
        and if_num not in ("22", "23")
        and "IRRELEVANT" not in if_num
        and "ESCALATED" not in if_num
        and "IRRELEVANT" not in if_name.upper()
        and "ESCALATED" not in if_name.upper()
    )
    has_feed = bool(feed_num or feed_name)
    is_sent_to_manual = bool(manual_work and manual_work.lower() not in ("done", "no", "-"))
    is_manual_done = bool(manual_work and manual_work.lower() == "done")
    is_tc_term = bucket in (
        "not_working", "unable_to_scrape", "parked", "redirecting", "irrelevant", "not_publishable"
    )
    is_completed = bool(
        is_published
        or pub_st == "REJECTED"
        or is_sent_to_manual
        or is_manual_done
        or is_tc_term
        or (cf_st in _DONE_MOVES and (pf_st in _DONE_MOVES or cf_st != "DONE"))
    )

    sm_low = f"{li_raw} {sm_raw}".lower()
    has_li = bool(li_raw or "linkedin.com" in sm_low)
    has_fb = "facebook.com" in sm_low or "fb.com" in sm_low
    has_tw = "twitter.com" in sm_low or "x.com" in sm_low
    has_other_sm = has_fb or has_tw or "instagram.com" in sm_low or "youtube.com" in sm_low
    has_email = "@" in email_raw
    has_phone = any(ch.isdigit() for ch in phone_raw)

    return {
        "ticket_id": ticket_id,
        "domain": domain,
        "payload": payload,
        "bucket": bucket,
        "has_sd_ld": has_sd_ld,
        "has_if": has_if,
        "has_feed": has_feed,
        "feed_verif": feed_verif,
        "cf_done": cf_st in ("DONE", "YES"),
        "pf_done": pf_st in ("DONE", "YES"),
        "has_name": bool(comp_name),
        "has_fy": bool(fy),
        "has_logo": bool(logo),
        "has_hq": bool(address),
        "has_li": has_li,
        "has_fb": has_fb,
        "has_tw": has_tw,
        "has_other_sm": has_other_sm,
        "has_email": has_email,
        "has_phone": has_phone,
        "is_published": is_published,
        "is_sent_to_manual": is_sent_to_manual,
        "is_manual_done": is_manual_done,
        "is_completed": is_completed,
        "curation_type": cur_type,
        "tc_pages_ok": 1 if status_col in ("DONE", "SUCCESS") else 0,
        "wf_hit": 0,
        "engine_pick_dt": pick_dt,
        "engine_clear_dt": clear_dt,
    }


def _progress_score(rec: Dict[str, Any]) -> int:
    sc = 0
    if rec["is_published"]:
        sc += 1000
    if rec["pf_done"]:
        sc += 200
    if rec["cf_done"]:
        sc += 100
    if rec["has_feed"]:
        sc += 50
    if rec["has_if"]:
        sc += 30
    if rec["has_sd_ld"]:
        sc += 20
    if rec["has_name"]:
        sc += 10
    if rec["bucket"] == "accepted":
        sc += 5
    elif rec["bucket"] != "pending":
        sc += 2
    return sc


def _compute_ie_tat_stats(
    by_domain: Dict[str, Dict[str, Any]],
    ie_rows: Optional[Sequence[Sequence[Any]]],
) -> Tuple[float, int]:
    """Compute (avg_ticket_tat_min, ticket_tat_samples) from IE sheet Assigned->Clear timestamps."""
    if not ie_rows:
        return 0.0, 0
    sum_min = 0.0
    cnt = 0
    matched_keys = set()
    for ir in ie_rows:
        if not ir or len(ir) < 6:
            continue
        dom = _s(ir, 1).lower()
        if not dom or dom in ("domain", "url"):
            continue
        if dom not in by_domain:
            continue
        assigned_dt = parse_or_datetime_ist(_s(ir, 4))
        clear_dt = parse_or_datetime_ist(_s(ir, 5))
        if assigned_dt is not None and clear_dt is not None and clear_dt >= assigned_dt:
            key = (dom, assigned_dt.isoformat(), clear_dt.isoformat())
            if key in matched_keys:
                continue
            matched_keys.add(key)
            sum_min += (clear_dt - assigned_dt).total_seconds() / 60.0
            cnt += 1
    avg = round(sum_min / cnt, 1) if cnt > 0 else 0.0
    return avg, cnt


def compute_or_mis_snapshot(
    rows: Sequence[Sequence[Any]],
    snapshot_date: Optional[str] = None,
    sheet_num: int = 1,
    sheet_id: str = "",
    engine_name: str = "OR",
    raw_row_count: Optional[int] = None,
    source: str = "midnight_pre_clear",
    ie_rows: Optional[Sequence[Sequence[Any]]] = None,
    ie_assigned_override: Optional[int] = None,
    ie_completed_override: Optional[int] = None,
    base_dir: Optional[str] = None,
    gemini_call_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute canonical v1 MIS snapshot strictly filtered to `rowDate == snapshot_date`."""
    iso_date, dmy_date = normalize_snapshot_date(snapshot_date)
    by_domain: Dict[str, Dict[str, Any]] = {}
    filtered_raw_cnt = 0

    for row in rows or []:
        if not row:
            continue
        dom_raw = _s(row, IDX_DOMAIN).lower()
        if not dom_raw or dom_raw in ("domain", "url"):
            continue
        row_date_iso = extract_or_row_date_iso(row)
        if row_date_iso != iso_date:
            continue
        filtered_raw_cnt += 1
        rec = _normalize_or_record(row)
        if not rec:
            continue
        prev = by_domain.get(rec["domain"])
        if prev is None or _progress_score(rec) > _progress_score(prev):
            by_domain[rec["domain"]] = rec

    m: Dict[str, Any] = {k: 0 for k in MIS_METRIC_KEYS}
    auto_dp = [0] * 9
    payload_stats: Dict[str, Dict[str, int]] = {}

    def _pstat(name: str) -> Dict[str, int]:
        if name not in payload_stats:
            payload_stats[name] = {
                "processed": 0, "rejected": 0,
                "not_working": 0, "unable_to_scrape": 0, "parked": 0,
                "irrelevant": 0, "not_publishable": 0, "redirecting": 0,
                "published": 0, "type_a": 0, "type_a1": 0, "type_a2": 0,
                "type_b": 0, "type_c": 0, "others": 0,
            }
        return payload_stats[name]

    proc_tat_sum = 0.0
    proc_tat_cnt = 0

    for r in by_domain.values():
        m["fetched"] += 1
        m["tc_pages_scraped"] += r["tc_pages_ok"]
        m["waterfall_scraped"] += r["wf_hit"]
        if r["is_completed"]:
            m["processed"] += 1

        if r["engine_pick_dt"] is not None and r["engine_clear_dt"] is not None and r["engine_clear_dt"] >= r["engine_pick_dt"]:
            proc_tat_sum += (r["engine_clear_dt"] - r["engine_pick_dt"]).total_seconds() / 60.0
            proc_tat_cnt += 1

        ps = _pstat(r["payload"])
        if r["is_completed"]:
            ps["processed"] += 1

        if r["feed_verif"].startswith("yes") and r["has_if"] and r["has_feed"]:
            m["feed_accepted"] += 1
        elif r["feed_verif"].startswith("no") and r["has_if"] and r["has_feed"]:
            m["feed_rejected"] += 1

        b = r["bucket"]
        if b in ("not_working", "unable_to_scrape", "parked", "irrelevant", "not_publishable", "redirecting"):
            m["rejected"] += 1
            m[b] += 1
            ps["rejected"] += 1
            ps[b] += 1
            continue

        if b != "accepted":
            continue

        m["accepted"] += 1
        if r["has_sd_ld"]:
            m["sd_ld_gen"] += 1
        else:
            m["sd_ld_fail"] += 1

        if r["has_if"]:
            m["if_pred"] += 1
        else:
            m["if_fail"] += 1

        if r["has_feed"]:
            m["feed_pred"] += 1
            if r["curation_type"] in ("A1", "A2"):
                m["feed_type_a"] += 1
            elif r["curation_type"] == "B":
                m["feed_type_b"] += 1
            elif r["curation_type"] == "C":
                m["feed_type_c"] += 1
        else:
            m["feed_fail"] += 1

        hn, hf, hh, hl = r["has_name"], r["has_fy"], r["has_hq"], r["has_logo"]
        dp_cnt = int(hn) + int(hf) + int(hh) + int(hl)
        if dp_cnt == 4:
            m["dp_4"] += 1
            m["dp_4_nfhl"] += 1
        elif dp_cnt == 3:
            m["dp_3"] += 1
            if hn and hf and hh:
                m["dp_3_nfh"] += 1
            elif hn and hf and hl:
                m["dp_3_nfl"] += 1
            elif hn and hh and hl:
                m["dp_3_nhl"] += 1
            else:
                m["dp_3_fhl"] += 1
        elif dp_cnt == 2:
            m["dp_2"] += 1
            if hn and hf:
                m["dp_2_nf"] += 1
            elif hn and hh:
                m["dp_2_nh"] += 1
            elif hn and hl:
                m["dp_2_nl"] += 1
            elif hf and hh:
                m["dp_2_fh"] += 1
            elif hf and hl:
                m["dp_2_fl"] += 1
            else:
                m["dp_2_hl"] += 1
        elif dp_cnt == 1:
            m["dp_1"] += 1
            if hn:
                m["dp_1_n"] += 1
            elif hf:
                m["dp_1_f"] += 1
            elif hh:
                m["dp_1_h"] += 1
            else:
                m["dp_1_l"] += 1
        else:
            m["dp_0"] += 1

        if r["has_li"] or r["has_other_sm"] or r["has_email"] or r["has_phone"]:
            m["opt_any_unique"] += 1
        if r["has_li"]:
            m["opt_linkedin"] += 1
        if r["has_fb"]:
            m["opt_facebook"] += 1
        if r["has_tw"]:
            m["opt_twitter"] += 1
        if r["has_email"]:
            m["opt_email"] += 1
        if r["has_phone"]:
            m["opt_phone"] += 1

        if hn:
            m["company_name_found"] += 1
        if hf:
            m["fy_found"] += 1
        if hl:
            m["logo_found"] += 1
        if hh:
            m["address_found"] += 1
        if r["has_li"] or r["has_other_sm"]:
            m["social_found"] += 1
        if r["has_email"] or r["has_phone"]:
            m["contact_found"] += 1

        if r["is_published"]:
            if r["is_manual_done"]:
                m["pub_after_manual"] += 1
            else:
                m["auto_published"] += 1
            m["total_published"] += 1
            ps["published"] += 1
            ct = r["curation_type"]
            if ct in ("A1", "A2"):
                m["pub_type_a"] += 1
                ps["type_a"] += 1
                if ct == "A1":
                    ps["type_a1"] += 1
                else:
                    ps["type_a2"] += 1
            elif ct == "B":
                m["pub_type_b"] += 1
                ps["type_b"] += 1
            elif ct == "C":
                m["pub_type_c"] += 1
                ps["type_c"] += 1
            else:
                ps["others"] += 1

            # [total_published, company_name, logo, fy, hq, linkedin, other_social_media, email, phone]
            auto_dp[0] += 1
            if hn:
                auto_dp[1] += 1
            if hl:
                auto_dp[2] += 1
            if hf:
                auto_dp[3] += 1
            if hh:
                auto_dp[4] += 1
            if r["has_li"]:
                auto_dp[5] += 1
            if r["has_other_sm"]:
                auto_dp[6] += 1
            if r["has_email"]:
                auto_dp[7] += 1
            if r["has_phone"]:
                auto_dp[8] += 1
        elif r["is_sent_to_manual"]:
            m["sent_to_manual"] += 1
        else:
            m["not_published"] += 1

    # Strict invariant enforcement from the same deduplicated snapshot
    m["processed"] = min(max(m["processed"], m["total_published"]), m["fetched"])
    assert 0 <= m["total_published"] <= m["processed"] <= m["fetched"]

    m["avg_proc_tat_min"] = round(proc_tat_sum / proc_tat_cnt, 1) if proc_tat_cnt > 0 else 0
    m["proc_tat_samples"] = proc_tat_cnt

    ticket_avg, ticket_cnt = _compute_ie_tat_stats(by_domain, ie_rows)
    m["avg_ticket_tat_min"] = ticket_avg
    m["ticket_tat_samples"] = ticket_cnt

    if ie_assigned_override is not None:
        m["ie_assigned"] = int(ie_assigned_override)
    if ie_completed_override is not None:
        m["ie_completed"] = int(ie_completed_override)

    if gemini_call_stats is None and base_dir:
        try:
            from common.gemini_call_tracker import get_gemini_call_stats
            gemini_call_stats = get_gemini_call_stats(date_iso=iso_date, base_dir=base_dir)
        except Exception:
            gemini_call_stats = None
    g_stats = gemini_call_stats if isinstance(gemini_call_stats, dict) else {}
    m["gemini_api_calls"] = int(g_stats.get("total_calls") or 0)
    g_by_type = {str(k): int(v or 0) for k, v in (g_stats.get("by_type") or {}).items()}

    now_ist = datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
    return {
        "meta": {
            "schema_version": MIS_SCHEMA_VERSION,
            "stream": engine_name.upper(),
            "engine": f"{engine_name.upper()}-{sheet_num}",
            "sheet_num": int(sheet_num),
            "sheet_id": str(sheet_id or ""),
            "snapshot_date_iso": iso_date,
            "snapshot_date_dmy": dmy_date,
            "snapshot_status": "FINAL_DOMAIN",
            "finalized_at_ist": now_ist,
            "raw_row_count": raw_row_count if raw_row_count is not None else filtered_raw_cnt,
            "unique_domain_count": len(by_domain),
            "source": source,
        },
        "metrics": m,
        "gemini_usage": {
            "total_calls": int(m["gemini_api_calls"]),
            "by_type": g_by_type,
        },
        "data_points": {"auto_dp": auto_dp},
        "payload_stats": payload_stats,
    }


def _logs_dir(base_dir: str) -> str:
    d = os.path.join(base_dir, "Logs")
    os.makedirs(d, exist_ok=True)
    return d


def save_mis_snapshot(base_dir: str, snapshot: Dict[str, Any]) -> str:
    iso_date = snapshot["meta"]["snapshot_date_iso"]
    ldir = _logs_dir(base_dir)
    target = os.path.join(ldir, f"mis_snapshot_{iso_date}.json")
    latest = os.path.join(ldir, "mis_snapshot_latest.json")
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2)
    for path in (target, latest):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, path)
    return target


def load_mis_snapshot(base_dir: str, date_str: Optional[str] = None) -> Optional[Dict[str, Any]]:
    ldir = os.path.join(base_dir, "Logs")
    if date_str:
        iso_date, _ = normalize_snapshot_date(date_str)
        path = os.path.join(ldir, f"mis_snapshot_{iso_date}.json")
    else:
        path = os.path.join(ldir, "mis_snapshot_latest.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def list_mis_snapshot_dates(base_dir: str) -> List[str]:
    ldir = os.path.join(base_dir, "Logs")
    if not os.path.isdir(ldir):
        return []
    dates = []
    for fn in os.listdir(ldir):
        m = re.match(r"^mis_snapshot_(\d{4}-\d{2}-\d{2})\.json$", fn)
        if m:
            dates.append(m.group(1))
    return sorted(dates, reverse=True)


def _open_sync_gspread_clients() -> List[Any]:
    import gspread

    ensure_env_loaded()
    clients: List[Any] = []
    # Reuse OR-Engine's shared credential loaders first (handles quoted JSON, \\n, and CREDENTIALS_FILE)
    try:
        from common.pipeline_engine import (
            get_gspread_client_General,
            get_gspread_client_General_Backup,
        )
        for getter in (get_gspread_client_General, get_gspread_client_General_Backup):
            try:
                gc = getter()
                if gc is not None:
                    clients.append(gc)
            except Exception as exc:
                logger.warning(f"MIS Snapshot: {getter.__name__} failed: {exc}")
    except Exception as imp_exc:
        logger.warning(f"MIS Snapshot: Could not import pipeline_engine gspread helpers: {imp_exc}")

    if clients:
        return clients

    for key in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON"):
        raw = os.getenv(key, "").strip()
        if not raw:
            continue
        if (raw.startswith("'") and raw.endswith("'")) or (raw.startswith('"') and raw.endswith('"')):
            raw = raw[1:-1].strip()
        try:
            if raw.startswith("{"):
                key_dict = json.loads(raw)
                if isinstance(key_dict.get("private_key"), str):
                    key_dict["private_key"] = key_dict["private_key"].replace("\\n", "\n")
                clients.append(gspread.service_account_from_dict(key_dict))
            elif os.path.exists(raw):
                clients.append(gspread.service_account(filename=raw))
        except Exception as exc:
            logger.warning(f"MIS Snapshot: Could not initialize {key}: {exc}")
    return clients


def _open_book_sync(clients: Sequence[Any], sheet_id: str) -> Any:
    last_err: Optional[Exception] = None
    for gc in clients:
        try:
            return gc.open_by_key(sheet_id)
        except Exception as exc:
            last_err = exc
    if last_err is not None:
        raise last_err
    raise RuntimeError("No Google Sheets service account credentials configured in .env")


def _load_or_ie_metrics_sync(
    clients: Sequence[Any],
    iso_date: str,
    dmy_date: str,
) -> Tuple[List[List[str]], Optional[int], Optional[int]]:
    """Read OR IE counts & IE Console rows from IE_ROSTER_SHEET_ID strictly via .env."""
    roster_id = os.getenv("IE_ROSTER_SHEET_ID", "").strip()
    if not roster_id or not clients:
        return [], None, None

    ie_rows: List[List[str]] = []
    ie_assigned: Optional[int] = None
    ie_completed: Optional[int] = None
    try:
        r_book = _open_book_sync(clients, roster_id)
        # 1. Check archived history for exact date first ('IE - Assignment History - OR')
        try:
            h_ws = r_book.get_worksheet_by_id(94668863)
            h_vals = h_ws.get_all_values()
            a_sum = 0
            c_sum = 0
            matched = False
            for hr in h_vals[1:]:
                if not hr or not str(hr[0]).strip():
                    continue
                h_dt = parse_or_datetime_ist(hr[0])
                if h_dt is not None and h_dt.strftime("%Y-%m-%d") == iso_date:
                    matched = True
                    try:
                        a_sum += int(float(str(hr[14]).strip() or 0)) if len(hr) > 14 else 0
                    except ValueError:
                        pass
                    try:
                        c_sum += int(float(str(hr[15]).strip() or 0)) if len(hr) > 15 else 0
                    except ValueError:
                        pass
            if matched:
                ie_assigned = a_sum
                ie_completed = c_sum
        except Exception as h_err:
            logger.warning(f"MIS Snapshot: Could not read OR history tab: {h_err}")

        # 2. Read 'IE - Assignment Schedule' for live L:M fallback and Col O OR sheet URLs
        s_ws = r_book.worksheet("IE - Assignment Schedule")
        s_vals = s_ws.get_all_values()
        if ie_assigned is None:
            a_live = 0
            c_live = 0
            for sr in s_vals[1:]:
                try:
                    a_live += int(float(str(sr[11]).strip() or 0)) if len(sr) > 11 and str(sr[11]).strip() else 0
                except ValueError:
                    pass
                try:
                    c_live += int(float(str(sr[12]).strip() or 0)) if len(sr) > 12 and str(sr[12]).strip() else 0
                except ValueError:
                    pass
            ie_assigned = a_live
            ie_completed = c_live

        meta = r_book.fetch_sheet_metadata({
            "ranges": [f"'IE - Assignment Schedule'!O2:O{max(len(s_vals), 2)}"],
            "fields": "sheets.data.rowData.values(formattedValue,hyperlink)",
        })
        row_data = (meta.get("sheets") or [{}])[0].get("data", [{}])[0].get("rowData", [])
        seen_sids = set()
        for rd in row_data:
            vals = rd.get("values") or []
            if not vals:
                continue
            url = vals[0].get("hyperlink") or vals[0].get("formattedValue") or ""
            m_id = re.search(r"/d/([a-zA-Z0-9_-]+)", str(url))
            if not m_id:
                continue
            ie_sid = m_id.group(1)
            if ie_sid in seen_sids:
                continue
            seen_sids.add(ie_sid)
            try:
                ie_book = _open_book_sync(clients, ie_sid)
                ie_ws = ie_book.worksheet("Console")
                ie_vals = ie_ws.get("A3:F")
                for ir in ie_vals:
                    if ir and len(ir) > 1 and str(ir[1]).strip():
                        ie_rows.append(ir)
            except Exception as ie_err:
                logger.debug(f"MIS Snapshot: Skipping OR IE sheet {ie_sid}: {ie_err}")
    except Exception as exc:
        logger.warning(f"MIS Snapshot: Failed reading IE Roster ({roster_id}): {exc}")

    return ie_rows, ie_assigned, ie_completed


def build_and_save_or_mis_snapshot_live(
    base_dir: str,
    date_str: Optional[str] = None,
    sheet_num: int = 1,
    sheet_id: str = "",
    engine_name: str = "OR",
    source: str = "on_demand_build",
) -> Dict[str, Any]:
    """Build snapshot from live OR Console + IE Roster/OR IE sheets via .env and persist atomically."""
    ensure_env_loaded()
    iso_date, dmy_date = normalize_snapshot_date(date_str)
    target_sheet_id = str(sheet_id or os.getenv("SHEET1_ID", "")).strip()
    if not target_sheet_id:
        raise RuntimeError("SHEET1_ID is not configured in .env")
    tab_name = os.getenv("CF_EXTRACTING_SHEET_NAME", "Console").strip() or "Console"

    clients = _open_sync_gspread_clients()
    main_book = _open_book_sync(clients, target_sheet_id)
    main_ws = main_book.worksheet(tab_name)
    all_rows = main_ws.get_all_values()
    data_rows = all_rows[2:] if len(all_rows) > 2 else []

    ie_rows, ie_assigned, ie_completed = _load_or_ie_metrics_sync(clients, iso_date, dmy_date)
    snap = compute_or_mis_snapshot(
        rows=data_rows,
        snapshot_date=iso_date,
        sheet_num=sheet_num,
        sheet_id=target_sheet_id,
        engine_name=engine_name,
        source=source,
        ie_rows=ie_rows,
        ie_assigned_override=ie_assigned,
        ie_completed_override=ie_completed,
        base_dir=base_dir,
    )
    save_mis_snapshot(base_dir, snap)
    return snap


def register_mis_snapshot_routes(
    app: Any,
    prefixes: Sequence[str],
    base_dir: str,
    sheet_num: int,
    sheet_id: str,
    verify_token_dep: Callable[..., Any],
    engine_name: str = "OR",
) -> None:
    """Register standardized /mis-snapshot endpoints across all provided route prefixes."""

    async def _get_snapshot(date: Optional[str] = None):
        try:
            iso_date, _ = normalize_snapshot_date(date)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        snap = await asyncio.to_thread(load_mis_snapshot, base_dir, iso_date)
        if snap is None:
            raise HTTPException(
                status_code=404,
                detail=f"MIS snapshot not found for {iso_date} on {engine_name}-{sheet_num}",
            )
        return JSONResponse(content=snap)

    async def _get_latest():
        snap = await asyncio.to_thread(load_mis_snapshot, base_dir, None)
        if snap is None:
            raise HTTPException(
                status_code=404,
                detail=f"No MIS snapshots available on {engine_name}-{sheet_num}",
            )
        return JSONResponse(content=snap)

    async def _get_dates():
        dates = await asyncio.to_thread(list_mis_snapshot_dates, base_dir)
        return {"engine": f"{engine_name}-{sheet_num}", "sheet_id": sheet_id, "dates": dates}

    async def _build_snapshot(date: Optional[str] = None):
        try:
            iso_date, _ = normalize_snapshot_date(date)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        snap = await asyncio.to_thread(
            build_and_save_or_mis_snapshot_live,
            base_dir,
            iso_date,
            sheet_num,
            sheet_id,
            engine_name,
            "on_demand_build",
        )
        return JSONResponse(content=snap)

    async def _get_gemini_calls(date: Optional[str] = None):
        from common.gemini_call_tracker import get_gemini_call_stats
        try:
            iso_date, dmy_date = normalize_snapshot_date(date)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        stats = await asyncio.to_thread(get_gemini_call_stats, iso_date, base_dir)
        return {
            "engine": f"{engine_name}-{sheet_num}",
            "sheet_id": sheet_id,
            "date_iso": iso_date,
            "date_dmy": dmy_date,
            "total_calls": int(stats.get("total_calls") or 0),
            "by_type": dict(stats.get("by_type") or {}),
            "updated_at_ist": stats.get("updated_at_ist", ""),
        }

    for prefix in prefixes:
        app.add_api_route(
            f"{prefix}/gemini-calls",
            _get_gemini_calls,
            methods=["GET"],
            dependencies=[Depends(verify_token_dep)],
        )
        app.add_api_route(
            f"{prefix}/mis-snapshot",
            _get_snapshot,
            methods=["GET"],
            dependencies=[Depends(verify_token_dep)],
        )
        app.add_api_route(
            f"{prefix}/mis-snapshot/latest",
            _get_latest,
            methods=["GET"],
            dependencies=[Depends(verify_token_dep)],
        )
        app.add_api_route(
            f"{prefix}/mis-snapshot/dates",
            _get_dates,
            methods=["GET"],
            dependencies=[Depends(verify_token_dep)],
        )
        app.add_api_route(
            f"{prefix}/mis-snapshot/build",
            _build_snapshot,
            methods=["POST"],
            dependencies=[Depends(verify_token_dep)],
        )
