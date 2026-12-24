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
    IDX_CDP_SHEET,
    IDX_CF_IF_MOVEMENT,
    IDX_CLEAR_TIME,
    IDX_COMPANY_NAME,
    IDX_CURATION_SHEET,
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

# Exact 75 canonical keys matching redesigned Central MIS contract (origin/Operations d486ee0)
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
    "feed_yes_insufficient_cdp",
    "low_content",
    "cdp_sent_forward",
    "serper_api_calls",
    "enrichment_api_calls",
)
METRIC_KEYS = MIS_METRIC_KEYS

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
    if "B1" in up or up in ("B", "TYPE B") or "TYPE B" in up:
        return "B1"
    if "E1" in up or up in ("E", "TYPE E") or up.startswith("TYPE E") or "RE-HASHED" in up:
        return "E"
    if up in ("C", "C1", "TYPE C") or "TYPE C" in up or "C1 -" in up:
        return "C"
    return "OTHER"


def _load_feed_metadata_from_run_cache() -> Tuple[Dict[str, str], set]:
    """Load (feed_curation_by_name_lower, specific_feed_check_prompts_lower) from .run_cache.json."""
    feed_curation: Dict[str, str] = {}
    specific_prompts: set = set()
    rc_data: Dict[str, Any] = {}
    try:
        rc_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".run_cache.json")
        if os.path.exists(rc_path):
            with open(rc_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                rc_data = loaded
    except Exception:
        rc_data = {}

    fn_map = ((rc_data.get("feed_mappings") or {}).get("FeedNameFunnelMap") or {})
    if isinstance(fn_map, dict):
        for fname, val in fn_map.items():
            if not isinstance(val, (list, tuple)):
                continue
            sub_ct = str(val[8]).strip() if len(val) > 8 and val[8] is not None else ""
            top_ct = str(val[4]).strip() if len(val) > 4 and val[4] is not None else ""
            raw_ct = sub_ct if (sub_ct and sub_ct.upper() != "#N/A") else top_ct
            if raw_ct and raw_ct.upper() != "#N/A":
                feed_curation[str(fname).strip().lower()] = raw_ct

    cp_block = rc_data.get("centralised_prompts") or {}
    if not (isinstance(cp_block, dict) and cp_block.get("feed_check_prompts_by_feed")):
        try:
            from common import pipeline_engine as _pe
            mem_cp = getattr(_pe, "_RUN_CACHE", {}).get("centralised_prompts")
            if isinstance(mem_cp, dict):
                cp_block = mem_cp
        except Exception:
            pass
    fmap = (cp_block.get("feed_check_prompts_by_feed") or {}) if isinstance(cp_block, dict) else {}
    specific_prompts = {str(k).strip().lower() for k, v in fmap.items() if v}
    return feed_curation, specific_prompts


def resolve_mis_snapshot_date(snapshot_date: str, now_ist: Optional[datetime.datetime] = None) -> str:
    """
    During the 00:00-05:59 IST rollover window, the run being snapshotted belongs to the
    just-finished PREVIOUS calendar day. Shift date back 1 day to match FWD & Central MIS.
    """
    dt_now = now_ist or datetime.datetime.now(_IST)
    if dt_now.tzinfo is None:
        dt_now = dt_now.replace(tzinfo=_IST)
    else:
        dt_now = dt_now.astimezone(_IST)
    d = datetime.date.fromisoformat(snapshot_date)
    if 0 <= dt_now.hour < 6:
        d = d - datetime.timedelta(days=1)
    return d.isoformat()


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


def _normalize_or_record(
    row: Sequence[Any],
    feed_curation_map: Optional[Dict[str, str]] = None,
    cache_rec: Optional[Dict[str, Any]] = None,
    ss_bm_sf_done_domains: Optional[set] = None,
) -> Optional[Dict[str, Any]]:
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
    if cur_type == "OTHER" and feed_name and feed_curation_map:
        mapped_ct = feed_curation_map.get(feed_name.strip().lower(), "")
        if mapped_ct:
            cur_type = _parse_curation_bucket(mapped_ct)
    manual_work = _s(row, IDX_MANUAL_WORK)
    curation_sheet = _s(row, IDX_CURATION_SHEET)
    cdp_sheet = _s(row, IDX_CDP_SHEET)
    if isinstance(cache_rec, dict):
        if not curation_sheet:
            curation_sheet = str(cache_rec.get("curation_sheet") or "").strip()
        if not cdp_sheet:
            cdp_sheet = str(cache_rec.get("cdp_sheet") or "").strip()
    payload = _s(row, IDX_SOURCE) or "OR Console"

    has_sd_ld = bool(sd and sd.upper() not in ("NO_DATA", "NO_CONTENT"))
    has_if = bool(
        (if_num or if_name)
        and if_num not in ("22", "23")
        and "IRRELEVANT" not in if_num
        and "ESCALATED" not in if_num
        and "IRRELEVANT" not in if_name.upper()
        and "ESCALATED" not in if_name.upper()
    )
    has_feed = bool(feed_num or feed_name)

    # Detect scraped content length (< 400 chars -> low_content) from Type, error text, or optional cache_rec
    raw_len = 0
    for txt in (type_col, err_reason):
        m_chars = re.search(r"(\d[\d,]*)\s*chars?\b", txt, re.IGNORECASE)
        if m_chars:
            raw_len = max(raw_len, int(m_chars.group(1).replace(",", "")))
        m_succ = re.search(r"SUCCESS:\s*(\d+)", txt, re.IGNORECASE)
        if m_succ:
            raw_len = max(raw_len, int(m_succ.group(1)))
    cache_sum_st = ""
    if isinstance(cache_rec, dict):
        cache_sum_st = str(cache_rec.get("summary_status") or "").strip().upper()
        c_raw = str(cache_rec.get("scrappingBeautySoup") or "").strip()
        if c_raw and c_raw != "['Website is not working.']":
            raw_len = max(raw_len, len(c_raw))

    is_vdtrxn = domain.endswith(".vdtrxn")
    vd_bm_sf_done = bool(is_vdtrxn and ss_bm_sf_done_domains and domain in ss_bm_sf_done_domains)
    if is_vdtrxn:
        # Exception: .vdtrxn domains start in PUBLISHED state on Tracxn, so treat as NOT published
        # (and never excluded as ALREADY_PUBLISHED) until BM/SF is added on the SS Handoff sheet.
        is_already_published = False
        is_published = bool(pub_st == "PUBLISHED" and vd_bm_sf_done)
    else:
        is_already_published = pub_st == "ALREADY_PUBLISHED"
        is_published = pub_st == "PUBLISHED"
    is_rejected_pub_st = pub_st in ("REJECTED", "ALREADY PUBLISHED (SINGLE DOT)")
    combined_err = f"{status_col} {type_col} {err_code} {err_reason}".lower()
    is_irrelevant = bool(if_num == "22" or "IRRELEVANT" in if_num or "irrelevant" in if_name.lower())
    is_not_publishable = bool(
        (not is_published)
        and (not is_already_published)
        and (not is_irrelevant)
        and (
            is_rejected_pub_st
            or feed_verif.startswith("no")
            or if_num == "23"
            or "ESCALATED" in if_num
            or "ESCALATED" in feed_num.upper()
        )
    )
    is_low_content = bool(
        (not has_sd_ld)
        and (not has_if)
        and (not has_feed)
        and (
            (0 < raw_len < 400)
            or (cache_sum_st in ("NO_CONTENT", "FAILED_NO_CONTENT") and status_col in ("DONE", "SUCCESS"))
            or (sd.upper() == "NO_CONTENT")
            or ("low content" in combined_err)
            or ("< 400" in combined_err)
        )
    )

    # Section 1 (Overall Processing) bucket: strictly Ingestion/Scraping stage
    if is_published:
        bucket = "accepted"
    elif is_already_published:
        bucket = "already_published"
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
    elif is_low_content:
        bucket = "low_content"
    elif status_col not in ("DONE", "SUCCESS") and not has_sd_ld and not comp_name and not is_irrelevant and not is_not_publishable:
        bucket = "pending"
    else:
        bucket = "accepted"

    mw_low = manual_work.lower()
    has_curation_assign = bool(curation_sheet or ("discovery" in mw_low))
    has_cdp_assign = bool(cdp_sheet or ("cpt" in mw_low) or has_curation_assign)
    is_manual_rejected = bool(
        mw_low in ("rejected", "reject")
        or (pub_st == "REJECTED" and (has_curation_assign or has_cdp_assign or mw_low == "done"))
    )
    is_manual_done = bool(mw_low == "done" and not is_manual_rejected)
    is_sent_to_manual = bool(
        manual_work
        and mw_low not in ("done", "no", "-", "rejected", "reject")
        and not is_manual_done
        and not is_manual_rejected
    )
    is_scraping_rejected = bucket in ("not_working", "unable_to_scrape", "low_content", "parked", "redirecting")
    is_curation_rejected = bool((not is_scraping_rejected) and (is_irrelevant or is_not_publishable))
    has_scraped = bool(status_col in ("DONE", "SUCCESS") or raw_len >= 50)
    has_post_scrape_attempt = bool(
        has_sd_ld
        or if_num
        or if_name
        or has_feed
        or feed_verif
        or (cache_sum_st and cache_sum_st not in ("", "PENDING"))
        or comp_name
        or is_published
        or is_sent_to_manual
        or is_manual_done
        or cf_st in _DONE_MOVES
    )
    # Option A: Total Domains Processed = Scraping Rejections + Scraped with NIM/post-scraping attempt
    # Guarantees 0 <= Rejected <= Processed <= Picked and 0 <= Published <= Processed <= Picked
    is_completed = bool(
        is_scraping_rejected
        or is_published
        or (has_scraped and has_post_scrape_attempt)
    )

    from common.cdp_rules import has_min_publish_cdp
    has_min_cdp = has_min_publish_cdp({
        "company_name": comp_name,
        "logo": logo,
        "fy": fy,
        "address": address,
        "linkedin": li_raw,
    })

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
        "has_min_cdp": has_min_cdp,
        "feed_name": feed_name,
        "is_published": is_published,
        "is_already_published": is_already_published,
        "is_irrelevant": is_irrelevant,
        "is_not_publishable": is_not_publishable,
        "is_curation_rejected": is_curation_rejected,
        "is_sent_to_manual": is_sent_to_manual,
        "is_manual_done": is_manual_done,
        "is_manual_rejected": is_manual_rejected,
        "has_curation_assign": has_curation_assign,
        "has_cdp_assign": has_cdp_assign,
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
    if rec.get("is_already_published"):
        sc += 950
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
    cdp_source_stats_override: Optional[Dict[str, Dict[str, int]]] = None,
    feed_curation_map: Optional[Dict[str, str]] = None,
    specific_prompts_set: Optional[set] = None,
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
    ss_bm_sf_done_domains: Optional[set] = None,
) -> Dict[str, Any]:
    """Compute canonical v1 MIS snapshot strictly filtered to `rowDate == snapshot_date`."""
    iso_date, dmy_date = normalize_snapshot_date(snapshot_date)
    by_domain: Dict[str, Dict[str, Any]] = {}
    filtered_raw_cnt = 0

    if feed_curation_map is None or specific_prompts_set is None:
        loaded_ct, loaded_sr = _load_feed_metadata_from_run_cache()
        if feed_curation_map is None:
            feed_curation_map = loaded_ct
        if specific_prompts_set is None:
            specific_prompts_set = loaded_sr
    else:
        specific_prompts_set = {str(x).strip().lower() for x in specific_prompts_set if x}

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
        c_rec = cache_map.get(dom_raw) if isinstance(cache_map, dict) else None
        rec = _normalize_or_record(
            row,
            feed_curation_map=feed_curation_map,
            cache_rec=c_rec,
            ss_bm_sf_done_domains=ss_bm_sf_done_domains,
        )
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
                "not_working": 0, "unable_to_scrape": 0, "low_content": 0, "parked": 0,
                "irrelevant": 0, "not_publishable": 0, "redirecting": 0,
                "stuck": 0, "sd_ld_not_pred": 0, "ind_not_pred": 0,
                "feed_not_pred": 0, "feed_failed_validation": 0,
                "cn_plus_1_dp_missing": 0,
                "published": 0, "type_a": 0, "type_a1": 0, "type_a2": 0,
                "type_b": 0, "type_c": 0, "type_e": 0, "others": 0,
            }
        return payload_stats[name]

    def _mk_stuck() -> Dict[str, int]:
        return {"total": 0, "no_data": 0, "single_or_optional": 0, "no_company_name": 0}

    stuck_stats: Dict[str, Any] = {
        "total": 0,
        "cdp_fail": _mk_stuck(),
        "feed_fail": _mk_stuck(),
        "industry_fail": _mk_stuck(),
        "sd_ld_fail": _mk_stuck(),
    }
    published_breakdown: Dict[str, int] = {
        "total": 0, "type_a1": 0, "type_a2": 0, "type_b1": 0, "type_c": 0, "type_e": 0, "others": 0,
    }
    manual_field_stats: Dict[str, Dict[str, int]] = {
        "sd_ld": {"pending": 0, "no_data_found": 0},
        "industry": {"pending": 0, "no_data_found": 0},
        "feed": {"pending": 0, "no_data_found": 0},
        "feed_validation": {"completed": 0, "pending": 0, "no_data_found": 0},
        "company_name": {"pending": 0, "no_data_found": 0},
        "fy": {"pending": 0, "no_data_found": 0},
        "logo": {"pending": 0, "no_data_found": 0},
        "address": {"pending": 0, "no_data_found": 0},
        "linkedin": {"pending": 0, "no_data_found": 0},
        "social_media": {"pending": 0, "no_data_found": 0},
        "email": {"pending": 0, "no_data_found": 0},
        "phone": {"pending": 0, "no_data_found": 0},
    }
    feed_stats_map: Dict[str, Dict[str, Any]] = {}
    # Section 1 (Overall Processing) scraping-stage rejection buckets ONLY
    reject_buckets = (
        "not_working", "unable_to_scrape", "low_content", "parked", "redirecting",
    )

    _pstat("Total")
    _pstat("P0 - ORs")

    proc_tat_sum = 0.0
    proc_tat_cnt = 0

    for r in by_domain.values():
        b = r["bucket"]
        # ALREADY_PUBLISHED domains are rejected before scraping -> excluded from Picked, Processed, Accepted & Published
        if b == "already_published":
            continue

        m["fetched"] += 1
        m["tc_pages_scraped"] += r["tc_pages_ok"]
        m["waterfall_scraped"] += r["wf_hit"]
        if r["is_completed"]:
            m["processed"] += 1

        if r["engine_pick_dt"] is not None and r["engine_clear_dt"] is not None and r["engine_clear_dt"] >= r["engine_pick_dt"]:
            proc_tat_sum += (r["engine_clear_dt"] - r["engine_pick_dt"]).total_seconds() / 60.0
            proc_tat_cnt += 1

        pkeys = ["Total", "P0 - ORs"]
        if r["payload"] and r["payload"] not in ("P0 - ORs", "OR Console"):
            pkeys.append(r["payload"])
        ps_list = [_pstat(k) for k in dict.fromkeys(pkeys)]

        if r["has_feed"] and r.get("feed_name"):
            fname = r["feed_name"]
            fent = feed_stats_map.get(fname)
            if fent is None:
                fent = {
                    "feed_name": fname,
                    "curation_type": r["curation_type"] if r["curation_type"] != "OTHER" else "Others",
                    "predicted": 0,
                    "accepted": 0,
                    "rejected": 0,
                    "prompt_source": "SR" if fname.strip().lower() in specific_prompts_set else "SS",
                }
                feed_stats_map[fname] = fent
            fent["predicted"] += 1
            if b == "accepted" and r["feed_verif"].startswith("yes"):
                fent["accepted"] += 1
            elif r["feed_verif"].startswith("no"):
                fent["rejected"] += 1

        is_rejected = b in reject_buckets
        is_curation_rej = bool(r.get("is_curation_rejected"))
        for ps in ps_list:
            ps["processed"] += 1
            if is_rejected or is_curation_rej:
                ps["rejected"] += 1
                if is_rejected and b in ps:
                    ps[b] += 1
                elif r.get("is_irrelevant"):
                    ps["irrelevant"] += 1
                elif r.get("is_not_publishable"):
                    ps["not_publishable"] += 1
                if r["feed_verif"].startswith("no"):
                    ps["feed_failed_validation"] += 1
            elif r["is_published"]:
                ps["published"] += 1
                ct_p = r["curation_type"]
                if ct_p == "A1":
                    ps["type_a"] += 1
                    ps["type_a1"] += 1
                elif ct_p == "A2":
                    ps["type_a"] += 1
                    ps["type_a2"] += 1
                elif ct_p in ("B", "B1"):
                    ps["type_b"] += 1
                elif ct_p == "C":
                    ps["type_c"] += 1
                elif ct_p == "E":
                    ps["type_e"] += 1
                else:
                    ps["others"] += 1
            else:
                ps["stuck"] += 1
                if not r["has_sd_ld"]:
                    ps["sd_ld_not_pred"] += 1
                elif not r["has_if"]:
                    ps["ind_not_pred"] += 1
                elif not r["has_feed"]:
                    ps["feed_not_pred"] += 1
                elif not r["has_name"] or not r.get("has_min_cdp", False):
                    ps["cn_plus_1_dp_missing"] += 1

        if is_rejected:
            m["rejected"] += 1
            m[b] += 1
            continue

        if b != "accepted":
            continue

        # Informational curation-stage rejection counters (NOT included in Section 1 Rejected)
        if r.get("is_irrelevant"):
            m["irrelevant"] += 1
        elif r.get("is_not_publishable"):
            m["not_publishable"] += 1

        m["accepted"] += 1
        if r.get("has_min_cdp"):
            m["cdp_sent_forward"] += 1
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
            if r["feed_verif"].startswith("yes") and r["has_if"]:
                m["feed_accepted"] += 1
                if (not r["is_published"]) and (not r.get("has_min_cdp", False)):
                    m["feed_yes_insufficient_cdp"] += 1
            elif r["feed_verif"].startswith("no") and r["has_if"]:
                m["feed_rejected"] += 1
            if r["curation_type"] in ("A1", "A2"):
                m["feed_type_a"] += 1
            elif r["curation_type"] in ("B", "B1"):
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

        # Per-field Manual Assigned - Pending / No Data Found / Completed attribution (mirrors origin/Operations 751360f)
        if r["is_sent_to_manual"]:
            if r.get("has_curation_assign"):
                if not r["has_sd_ld"]:
                    manual_field_stats["sd_ld"]["pending"] += 1
                if not r["has_if"]:
                    manual_field_stats["industry"]["pending"] += 1
                if not r["has_feed"]:
                    manual_field_stats["feed"]["pending"] += 1
                if r["has_feed"] and r["feed_verif"].startswith("no"):
                    manual_field_stats["feed_validation"]["pending"] += 1
            if r.get("has_cdp_assign"):
                if not hn:
                    manual_field_stats["company_name"]["pending"] += 1
                if not hf:
                    manual_field_stats["fy"]["pending"] += 1
                if not hl:
                    manual_field_stats["logo"]["pending"] += 1
                if not hh:
                    manual_field_stats["address"]["pending"] += 1
                if not r["has_li"]:
                    manual_field_stats["linkedin"]["pending"] += 1
                if not r["has_other_sm"]:
                    manual_field_stats["social_media"]["pending"] += 1
                if not r["has_email"]:
                    manual_field_stats["email"]["pending"] += 1
                if not r["has_phone"]:
                    manual_field_stats["phone"]["pending"] += 1
        elif r["is_manual_done"] or r.get("is_manual_rejected"):
            is_rej = bool(r.get("is_manual_rejected"))
            if r.get("has_curation_assign"):
                if not r["has_sd_ld"]:
                    manual_field_stats["sd_ld"]["no_data_found"] += 1
                if not r["has_if"]:
                    manual_field_stats["industry"]["no_data_found"] += 1
                if not r["has_feed"]:
                    manual_field_stats["feed"]["no_data_found"] += 1
                if r["is_manual_done"] and r["has_feed"] and r["feed_verif"].startswith("yes"):
                    manual_field_stats["feed_validation"]["completed"] += 1
                elif is_rej or (r["has_feed"] and r["feed_verif"].startswith("no")):
                    manual_field_stats["feed_validation"]["no_data_found"] += 1
            if r.get("has_cdp_assign") or r["is_manual_done"] or is_rej:
                if not hn:
                    manual_field_stats["company_name"]["no_data_found"] += 1
                if not hf:
                    manual_field_stats["fy"]["no_data_found"] += 1
                if not hl:
                    manual_field_stats["logo"]["no_data_found"] += 1
                if not hh:
                    manual_field_stats["address"]["no_data_found"] += 1
                if not r["has_li"]:
                    manual_field_stats["linkedin"]["no_data_found"] += 1
                if not r["has_other_sm"]:
                    manual_field_stats["social_media"]["no_data_found"] += 1
                if not r["has_email"]:
                    manual_field_stats["email"]["no_data_found"] += 1
                if not r["has_phone"]:
                    manual_field_stats["phone"]["no_data_found"] += 1

        if r["is_published"]:
            if r["is_manual_done"]:
                m["pub_after_manual"] += 1
            else:
                m["auto_published"] += 1
            m["total_published"] += 1
            published_breakdown["total"] += 1
            ct = r["curation_type"]
            if ct == "A1":
                m["pub_type_a"] += 1
                published_breakdown["type_a1"] += 1
            elif ct == "A2":
                m["pub_type_a"] += 1
                published_breakdown["type_a2"] += 1
            elif ct in ("B", "B1"):
                m["pub_type_b"] += 1
                published_breakdown["type_b1"] += 1
            elif ct == "C":
                m["pub_type_c"] += 1
                published_breakdown["type_c"] += 1
            elif ct == "E":
                published_breakdown["type_e"] += 1
            else:
                published_breakdown["others"] += 1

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
        else:
            if not is_curation_rej:
                if r["is_sent_to_manual"]:
                    m["sent_to_manual"] += 1
                else:
                    m["not_published"] += 1
                # Mutually exclusive 4x3 Stuck Domains matrix (excludes curation-stage irrelevant/not_publishable)
                if not r["has_sd_ld"]:
                    st_key = "sd_ld_fail"
                elif not r["has_if"]:
                    st_key = "industry_fail"
                elif not r["has_feed"]:
                    st_key = "feed_fail"
                else:
                    st_key = "cdp_fail"
                any_dp = hn or hf or hh or hl or r["has_li"] or r["has_other_sm"] or r["has_email"] or r["has_phone"]
                if not any_dp:
                    cdp_def = "no_data"
                elif not hn:
                    cdp_def = "no_company_name"
                else:
                    cdp_def = "single_or_optional"
                stuck_stats["total"] += 1
                stuck_stats[st_key]["total"] += 1
                stuck_stats[st_key][cdp_def] += 1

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

    ext_stats: Dict[str, Any] = {}
    if base_dir:
        try:
            from common.external_api_tracker import get_external_api_stats
            ext_stats = get_external_api_stats(date_iso=iso_date, base_dir=base_dir) or {}
        except Exception:
            ext_stats = {}
    m["serper_api_calls"] = int(ext_stats.get("serper_calls") or 0)
    m["enrichment_api_calls"] = int(ext_stats.get("enrichment_calls") or 0)
    ext_by_provider = dict(ext_stats.get("by_provider") or {})

    if cdp_source_stats_override is not None:
        cdp_source_stats = cdp_source_stats_override
    else:
        try:
            from common.cdp_source_tracker import aggregate_cdp_sources
            cdp_source_stats = aggregate_cdp_sources(date_iso=iso_date, base_dir=base_dir)
        except Exception:
            cdp_source_stats = {}

    feed_stats_list = sorted(feed_stats_map.values(), key=lambda x: (-x["rejected"], -x["predicted"], x["feed_name"]))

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
        "external_api_usage": {
            "serper_calls": int(m["serper_api_calls"]),
            "enrichment_calls": int(m["enrichment_api_calls"]),
            "total_calls": int(m["serper_api_calls"]) + int(m["enrichment_api_calls"]),
            "by_provider": ext_by_provider,
        },
        "cdp_source_stats": cdp_source_stats,
        "feed_stats": feed_stats_list,
        "stuck_stats": stuck_stats,
        "published_breakdown": published_breakdown,
        "manual_field_stats": manual_field_stats,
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


def _load_ss_bm_sf_done_domains_sync(clients: Sequence[Any]) -> set:
    """Return normalized domains whose SS Handoff row has Col S == 'Done' or 'Manual' + valid 24-hex BM ID."""
    ss_sheet_id = os.getenv("SS_HANDOFF_SHEET_ID", "").strip()
    if not ss_sheet_id or not clients:
        return set()
    try:
        from common.ie_router import _is_ss_row_bm_sf_complete
        from common.ss_handoff import _norm_domain

        ss_gid = int(os.getenv("SS_HANDOFF_GID", "549848274") or 549848274)
        ss_tab = os.getenv("SS_HANDOFF_TAB_NAME", "OR").strip() or "OR"
        ss_book = _open_book_sync(clients, ss_sheet_id)
        try:
            ss_ws = ss_book.get_worksheet_by_id(ss_gid)
        except Exception:
            ss_ws = ss_book.worksheet(ss_tab)
        ss_rows = ss_ws.get_all_values()
        return {
            _norm_domain(r[4])
            for r in ss_rows[1:]
            if len(r) > 4 and str(r[4]).strip() and _is_ss_row_bm_sf_complete(r)
        }
    except Exception as exc:
        logger.warning(f"MIS Snapshot: Could not load SS BM/SF completed domains: {exc}")
        return set()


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

    try:
        from common.gemini_call_tracker import flush_gemini_call_tracker
        flush_gemini_call_tracker(base_dir)
    except Exception as fl_err:
        logger.warning(f"MIS Snapshot: Could not flush Gemini call tracker: {fl_err}")
    try:
        from common.cdp_source_tracker import flush_cdp_source_tracker
        flush_cdp_source_tracker(base_dir)
    except Exception as fl_err:
        logger.warning(f"MIS Snapshot: Could not flush CDP source tracker: {fl_err}")
    try:
        from common.external_api_tracker import flush_external_api_tracker
        flush_external_api_tracker(base_dir)
    except Exception as fl_err:
        logger.warning(f"MIS Snapshot: Could not flush external API tracker: {fl_err}")

    ie_rows, ie_assigned, ie_completed = _load_or_ie_metrics_sync(clients, iso_date, dmy_date)
    ss_bm_sf_done_domains = _load_ss_bm_sf_done_domains_sync(clients)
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
        ss_bm_sf_done_domains=ss_bm_sf_done_domains,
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

    async def _get_external_api_calls(date: Optional[str] = None):
        from common.external_api_tracker import get_external_api_stats
        try:
            iso_date, dmy_date = normalize_snapshot_date(date)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        stats = await asyncio.to_thread(get_external_api_stats, iso_date, base_dir)
        return {
            "engine": f"{engine_name}-{sheet_num}",
            "sheet_id": sheet_id,
            "date_iso": iso_date,
            "date_dmy": dmy_date,
            "serper_calls": int(stats.get("serper_calls") or 0),
            "enrichment_calls": int(stats.get("enrichment_calls") or 0),
            "total_calls": int(stats.get("total_calls") or 0),
            "by_provider": dict(stats.get("by_provider") or {}),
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
            f"{prefix}/external-api-calls",
            _get_external_api_calls,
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
