"""
Standardized Daily MIS Snapshot Storage & REST API Module.

Shared contract for BOTH FWD Engine (Sheets 1-4) and OR Engine (Console):
  - Persists an immutable JSON snapshot (`Logs/mis_snapshot_YYYY-MM-DD.json`) right before
    midnight clearing (`00:00 IST`) so Central MIS never has to scrape 90k+ rows from Google Sheets.
  - Exposes standardized FastAPI endpoints:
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
import tempfile
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from common.schema_constants import (
    COL_ADDRESS,
    COL_CDP_SHEET,
    COL_COMPANY_NAME,
    COL_CRAWLING_STATUS,
    COL_CURATION_SHEET,
    COL_CURATION_TYPE,
    COL_DOMAIN,
    COL_EMAIL,
    COL_ERROR_CODE,
    COL_ERROR_REASON,
    COL_FEED_NAME,
    COL_FEED_NUM,
    COL_FEED_VERIFICATION,
    COL_FILTER_GROUP_NAME,
    COL_FILTER_NAME,
    COL_FUNNEL_NAME,
    COL_FY,
    COL_IF_NAME,
    COL_IF_NUM,
    COL_LINKEDIN,
    COL_LOGO,
    COL_MANUAL_WORK,
    COL_PHONE,
    COL_PUBLISHED_STATUS,
    COL_RAW_DATA,
    COL_SD,
    COL_SOCIAL_MEDIA,
    COL_TC_SIGNALS,
    COL_TC_STATUS,
    COL_WRITE_API_PF_STATUS,
    COL_WRITE_API_STATUS,
    TOTAL_SCHEMA_COLUMNS,
)

logger = logging.getLogger("MisSnapshotAPI")

MIS_SCHEMA_VERSION = "v1"
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# Exact 75 canonical keys matching PROCESSING_V3_KEYS in Central MIS mis_data_sync.js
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


def _classify_top_group(filter_group_name: str, is_or: bool = False) -> str:
    """Matches classifyTopGroup_() in Central MIS mis_data_sync.js."""
    if is_or:
        return "P0 - ORs"
    fgl = filter_group_name.strip().lower()
    if "open request" in fgl:
        return "P0 - ORs"
    if "p0" in fgl or "p1  (others)" in fgl or "p1 (others)" in fgl:
        return "P0 - Others"
    if "mandate" in fgl:
        return "Mandates"
    if fgl.startswith("p1"):
        return "P1"
    return "Projects"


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


def _normalize_record(
    row: Sequence[Any],
    cache_rec: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    domain = _s(row, COL_DOMAIN).lower()
    if not domain or domain in ("domain", "url"):
        return None

    crawl_st = _s(row, COL_CRAWLING_STATUS).upper()
    tc_raw = _s(row, COL_TC_STATUS)
    tc_sig = _s(row, COL_TC_SIGNALS).upper()
    err_code = _s(row, COL_ERROR_CODE)
    err_reason = _s(row, COL_ERROR_REASON)
    sd = _s(row, COL_SD)
    if_num = _s(row, COL_IF_NUM).upper()
    if_name = _s(row, COL_IF_NAME)
    feed_num = _s(row, COL_FEED_NUM)
    feed_name = _s(row, COL_FEED_NAME)
    feed_verif = _s(row, COL_FEED_VERIFICATION).lower()
    cf_st = _s(row, COL_WRITE_API_STATUS).upper()
    pf_st = _s(row, COL_WRITE_API_PF_STATUS).upper()

    comp_name = _s(row, COL_COMPANY_NAME) if _valid_cdp(_s(row, COL_COMPANY_NAME)) else ""
    fy = _s(row, COL_FY) if _valid_cdp(_s(row, COL_FY)) else ""
    logo = _s(row, COL_LOGO) if _valid_cdp(_s(row, COL_LOGO)) else ""
    address = _s(row, COL_ADDRESS) if _valid_cdp(_s(row, COL_ADDRESS)) else ""
    li_raw = _s(row, COL_LINKEDIN) if _valid_cdp(_s(row, COL_LINKEDIN)) else ""
    sm_raw = _s(row, COL_SOCIAL_MEDIA) if _valid_cdp(_s(row, COL_SOCIAL_MEDIA)) else ""
    email_raw = _s(row, COL_EMAIL) if _valid_cdp(_s(row, COL_EMAIL)) else ""
    phone_raw = _s(row, COL_PHONE) if _valid_cdp(_s(row, COL_PHONE)) else ""

    pub_st = _s(row, COL_PUBLISHED_STATUS).upper()
    cur_type = _parse_curation_bucket(_s(row, COL_CURATION_TYPE))
    manual_work = _s(row, COL_MANUAL_WORK)
    curation_sheet = _s(row, COL_CURATION_SHEET)
    cdp_sheet = _s(row, COL_CDP_SHEET)

    # Hydrate missing/stale sheet cells from local cache_rec so MIS & archive accurately reflect un-flushed state
    if isinstance(cache_rec, dict):
        def _cg(k: str) -> str:
            return str(cache_rec.get(k) or "").strip()
        if not crawl_st:
            crawl_st = _cg("engineClearedStatus").upper()
        if not tc_raw:
            tc_raw = _cg("tc_status")
        if not tc_sig:
            tc_sig = _cg("tc_signals").upper()
        if not err_code:
            err_code = _cg("tc_error_code")
        if not err_reason:
            err_reason = _cg("tc_error_reason")
        c_sd = _cg("sr_sd") or _cg("output_data_summery")
        if (not sd or sd.upper() in ("NO_DATA", "NO_CONTENT")) and c_sd and c_sd.upper() not in ("NO_DATA", "NO_CONTENT"):
            sd = c_sd
        if not if_num:
            if_num = _cg("output_data_if").upper()
        if not if_name:
            if_name = _cg("output_data_if_name")
        if not feed_num:
            feed_num = _cg("output_data_feed")
        if not feed_name:
            feed_name = _cg("final_feed_name")
        if not feed_verif:
            feed_verif = _cg("feed_verification").lower()
        if not cf_st:
            cf_st = _cg("cf_if_status").upper()
        if not pf_st:
            pf_st = _cg("if_pf_status").upper()
        if not comp_name and _valid_cdp(_cg("cdp_company_name")):
            comp_name = _cg("cdp_company_name")
        if not fy and _valid_cdp(_cg("cdp_fy")):
            fy = _cg("cdp_fy")
        if not logo and _valid_cdp(_cg("cdp_logo")):
            logo = _cg("cdp_logo")
        if not address and _valid_cdp(_cg("cdp_address")):
            address = _cg("cdp_address")
        if not li_raw and _valid_cdp(_cg("cdp_linkedin")):
            li_raw = _cg("cdp_linkedin")
        if not sm_raw and _valid_cdp(_cg("cdp_social_media")):
            sm_raw = _cg("cdp_social_media")
        if not email_raw and _valid_cdp(_cg("cdp_email")):
            email_raw = _cg("cdp_email")
        if not phone_raw and _valid_cdp(_cg("cdp_phone")):
            phone_raw = _cg("cdp_phone")
        if not pub_st:
            pub_st = _cg("cdp_published_status").upper()
        if cur_type == "OTHER" and _cg("curation_type"):
            cur_type = _parse_curation_bucket(_cg("curation_type"))
        if not manual_work:
            manual_work = _cg("manual_team")
        if not curation_sheet:
            curation_sheet = _cg("curation_sheet")
        if not cdp_sheet:
            cdp_sheet = _cg("cdp_sheet")

    tc_lines = [ln.strip().upper() for ln in tc_raw.splitlines() if ln.strip()]
    scrap_st = tc_lines[0] if tc_lines else ""
    tc_pages_ok = sum(1 for ln in tc_lines if "SUCCESS" in ln)
    filter_group = _s(row, COL_FILTER_GROUP_NAME) or _s(row, COL_FUNNEL_NAME) or "Other"
    sub_filter = _s(row, COL_FILTER_NAME)

    has_sd_ld = bool(sd and sd.upper() != "NO_DATA" and sd.upper() != "NO_CONTENT")
    has_if = bool(
        (if_num or if_name)
        and if_num not in ("22", "23")
        and "IRRELEVANT" not in if_num
        and "ESCALATED" not in if_num
        and "IRRELEVANT" not in if_name.upper()
        and "ESCALATED" not in if_name.upper()
    )
    has_feed = bool(feed_num or feed_name)

    # Detect scraped content length (< 400 chars -> low_content) from tc_status / cache_rec / COL_RAW_DATA
    raw_len = 0
    m_len = re.search(r"SUCCESS:\s*(\d+)", tc_raw, re.IGNORECASE)
    if m_len:
        raw_len = int(m_len.group(1))
    cache_sum_st = ""
    if isinstance(cache_rec, dict):
        cache_sum_st = str(cache_rec.get("summary_status") or "").strip().upper()
        c_raw = str(cache_rec.get("scrappingBeautySoup") or "").strip()
        if c_raw and c_raw != "['Website is not working.']":
            raw_len = max(raw_len, len(c_raw))
    row_raw = _s(row, COL_RAW_DATA)
    if row_raw and row_raw.lower() != "raw data appended - csv only" and row_raw != "['Website is not working.']":
        raw_len = max(raw_len, len(row_raw))

    is_already_published = pub_st == "ALREADY_PUBLISHED"
    is_published = pub_st == "PUBLISHED"
    combined_err = f"{crawl_st} {scrap_st} {err_code} {err_reason}".lower()
    is_irrelevant = bool(if_num == "22" or "IRRELEVANT" in if_num or "irrelevant" in if_name.lower())
    is_not_publishable = bool(
        (not is_published)
        and (not is_already_published)
        and (not is_irrelevant)
        and (pub_st == "REJECTED" or feed_verif.startswith("no") or if_num == "23" or "ESCALATED" in if_num)
    )
    is_low_content = bool(
        (not has_sd_ld)
        and (not has_if)
        and (not has_feed)
        and (
            (0 < raw_len < 400)
            or (cache_sum_st in ("NO_CONTENT", "FAILED_NO_CONTENT") and "SUCCESS" in tc_raw.upper())
            or (sd.upper() == "NO_CONTENT")
            or ("low content" in combined_err)
            or ("< 400" in combined_err)
        )
    )

    # Section 1 (Overall Processing) bucket: strictly Ingestion/Scraping stage
    is_waf_block = (
        ("cloud_flare_block" in combined_err)
        or ("cloudflare" in combined_err)
        or (err_code.strip() == "403")
    )
    is_www_only_redirect = (
        ("redirect_to_www" in combined_err)
        and ("redirect_domain_changed" not in combined_err)
        and (crawl_st != "REDIRECTION")
    )
    is_real_redirect = (
        crawl_st == "REDIRECTION"
        or (("redirect" in combined_err) and (not is_waf_block) and (not is_www_only_redirect))
    )
    is_dns_or_dead = (
        crawl_st == "NOT WORKING"
        or any(
            k in combined_err
            for k in (
                "not working",
                "nxdomain",
                "dns_failed",
                "dns failed",
                "dns resolution failed",
                "failed_dns",
                "name or service not known",
            )
        )
    )
    if is_published:
        bucket = "accepted"
    elif is_already_published:
        bucket = "already_published"
    elif is_real_redirect:
        bucket = "redirecting"
    elif crawl_st == "PARKED" or "parked" in combined_err:
        bucket = "parked"
    elif is_dns_or_dead:
        bucket = "not_working"
    elif scrap_st in ("FAILED", "FAILED_SCRAPE"):
        bucket = "unable_to_scrape"
    elif is_low_content:
        bucket = "low_content"
    elif "SUCCESS" not in scrap_st and not has_sd_ld and not comp_name and not is_irrelevant and not is_not_publishable:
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
        and not mw_low.startswith("skipped")
        and not is_manual_done
        and not is_manual_rejected
    )
    is_scraping_rejected = bucket in ("not_working", "unable_to_scrape", "low_content", "parked", "redirecting")
    is_curation_rejected = bool((not is_scraping_rejected) and (is_irrelevant or is_not_publishable))
    has_scraped = bool("SUCCESS" in tc_raw.upper() or tc_pages_ok > 0 or raw_len >= 50)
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

    sm_low = f"{li_raw} {sm_raw}".lower()
    has_li = bool(li_raw or "linkedin.com" in sm_low)
    has_fb = "facebook.com" in sm_low or "fb.com" in sm_low
    has_tw = "twitter.com" in sm_low or "x.com" in sm_low
    has_other_sm = has_fb or has_tw or "instagram.com" in sm_low or "youtube.com" in sm_low
    has_email = "@" in email_raw
    has_phone = any(ch.isdigit() for ch in phone_raw)

    is_wf_partial = "WATERFALL_PARTIAL" in tc_sig
    is_wf_len_status = bool(re.match(r"^SUCCESS:\s*\d+$", tc_raw.strip(), re.IGNORECASE))
    is_wf_full = (
        ("WATERFALL_" in tc_sig and not is_wf_partial and "WATERFALL_FAILED" not in tc_sig)
        or (is_wf_len_status and not is_wf_partial and "SUBPAGES_MERGED_" not in tc_sig)
    )
    wf_pages = 0
    if is_wf_full:
        m_wfp = re.search(r"WATERFALL_[^,\n]*\((\d+)P\)", tc_sig, re.IGNORECASE)
        wf_pages += int(m_wfp.group(1)) if m_wfp else 1
    if is_wf_partial and "WATERFALL_PARTIAL_FAILED" not in tc_sig and "WATERFALL_PARTIAL_0/" not in tc_sig:
        m_part = re.search(r"WATERFALL_PARTIAL_(\d+)/\d+", tc_sig, re.IGNORECASE)
        wf_pages += int(m_part.group(1)) if m_part else 1
    m_sub = re.search(r"SUBPAGES_MERGED_(\d+)/\d+", tc_sig, re.IGNORECASE)
    if m_sub:
        wf_pages += int(m_sub.group(1))
    effective_tc_pages_ok = 0 if is_wf_full else tc_pages_ok

    from common.cdp_rules import has_min_publish_cdp
    has_min_cdp = has_min_publish_cdp({
        "company_name": comp_name,
        "logo": logo,
        "fy": fy,
        "address": address,
        "linkedin": li_raw,
    })

    return {
        "domain": domain,
        "filter_group": filter_group,
        "sub_filter": sub_filter,
        "bucket": bucket,
        "has_sd_ld": has_sd_ld,
        "has_if": has_if,
        "has_feed": has_feed,
        "feed_verif": feed_verif,
        "cf_done": cf_st == "DONE",
        "pf_done": pf_st == "DONE",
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
        "tc_pages_ok": effective_tc_pages_ok,
        "wf_hit": wf_pages,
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


def compute_fwd_mis_snapshot(
    rows: Sequence[Sequence[Any]],
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
    snapshot_date: Optional[str] = None,
    sheet_num: int = 1,
    sheet_id: str = "",
    engine_name: str = "FWD",
    raw_row_count: Optional[int] = None,
    source: str = "engine_memory",
    base_dir: str = "",
    gemini_call_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Computes the canonical v1 MIS JSON snapshot from 62-col FWD rows (deduped by domain)."""
    iso_date, dmy_date = normalize_snapshot_date(snapshot_date)
    by_domain: Dict[str, Dict[str, Any]] = {}
    raw_cnt = 0

    for row in rows or []:
        if not row:
            continue
        raw_cnt += 1
        dom_k = _s(row, COL_DOMAIN).lower()
        c_rec = cache_map.get(dom_k) if isinstance(cache_map, dict) else None
        rec = _normalize_record(row, cache_rec=c_rec)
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
                "pending_reserved": 0, "pending_no_sd_ld": 0,
                "pending_no_feed": 0, "pending_no_name": 0,
                "pending_other": 0, "pending_total": 0,
                "stuck": 0, "sd_ld_not_pred": 0, "ind_not_pred": 0,
                "feed_not_pred": 0, "feed_failed_validation": 0,
                "cn_plus_1_dp_missing": 0, "type_e": 0,
            }
        return payload_stats[name]

    def _mk_stuck():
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
    specific_prompts_set = set()
    try:
        rc_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".run_cache.json")
        if os.path.exists(rc_path):
            with open(rc_path, "r", encoding="utf-8") as _rcf:
                _rc = json.load(_rcf)
            _fmap = ((_rc.get("centralised_prompts") or {}).get("feed_check_prompts_by_feed") or {})
            specific_prompts_set = {str(k).strip().lower() for k, v in _fmap.items() if v}
    except Exception:
        specific_prompts_set = set()

    is_or_stream = engine_name.upper() == "OR"
    # Section 1 (Overall Processing) scraping-stage rejection buckets ONLY
    reject_buckets = (
        "not_working", "unable_to_scrape", "low_content", "parked", "redirecting",
    )

    for r in by_domain.values():
        b = r["bucket"]
        # ALREADY_PUBLISHED domains are rejected before scraping -> excluded from Picked & Processed
        if b == "already_published":
            continue

        m["fetched"] += 1
        m["tc_pages_scraped"] += r["tc_pages_ok"]
        m["waterfall_scraped"] += r["wf_hit"]
        if r["is_completed"]:
            m["processed"] += 1

        fg = r["filter_group"]
        sf = r["sub_filter"]
        tg = _classify_top_group(fg, is_or=is_or_stream)
        pkeys = ["Total", tg, fg]
        if sf:
            pkeys.append(f"{fg}||{sf}")
        ps_list = [_pstat(k) for k in dict.fromkeys(pkeys)]

        if r["has_feed"] and r.get("feed_name") and b == "accepted":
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
            if r["feed_verif"].startswith("yes"):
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
                    ps["pending_no_sd_ld"] += 1
                    ps["sd_ld_not_pred"] += 1
                elif not r["has_if"]:
                    ps["ind_not_pred"] += 1
                    ps["pending_other"] += 1
                elif not r["has_feed"]:
                    ps["pending_no_feed"] += 1
                    ps["feed_not_pred"] += 1
                elif not r["has_name"]:
                    ps["pending_no_name"] += 1
                    ps["cn_plus_1_dp_missing"] += 1
                else:
                    if not r.get("has_min_cdp", False):
                        ps["cn_plus_1_dp_missing"] += 1
                    ps["pending_other"] += 1
                ps["pending_total"] += 1

        if is_rejected:
            m["rejected"] += 1
            m[b] += 1
            continue

        if b != "accepted":
            continue

        # Informational curation-stage rejection counters (not in Sec 1 Rejected)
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
            if r["curation_type"] in ("A1", "A2"):
                m["feed_type_a"] += 1
            elif r["curation_type"] in ("B", "B1"):
                m["feed_type_b"] += 1
            elif r["curation_type"] == "C":
                m["feed_type_c"] += 1
            if r["feed_verif"].startswith("yes") and r["has_if"]:
                m["feed_accepted"] += 1
                if (not r["is_published"]) and (not r.get("has_min_cdp", False)):
                    m["feed_yes_insufficient_cdp"] += 1
            elif r["feed_verif"].startswith("no") and r["has_if"]:
                m["feed_rejected"] += 1
        else:
            m["feed_fail"] += 1

        hn, hf, hh, hl = r["has_name"], r["has_fy"], r["has_hq"], r["has_logo"]
        dp_cnt = int(hn) + int(hf) + int(hh) + int(hl)
        if dp_cnt == 4:
            m["dp_4"] += 1; m["dp_4_nfhl"] += 1
        elif dp_cnt == 3:
            m["dp_3"] += 1
            if hn and hf and hh: m["dp_3_nfh"] += 1
            elif hn and hf and hl: m["dp_3_nfl"] += 1
            elif hn and hh and hl: m["dp_3_nhl"] += 1
            else: m["dp_3_fhl"] += 1
        elif dp_cnt == 2:
            m["dp_2"] += 1
            if hn and hf: m["dp_2_nf"] += 1
            elif hn and hh: m["dp_2_nh"] += 1
            elif hn and hl: m["dp_2_nl"] += 1
            elif hf and hh: m["dp_2_fh"] += 1
            elif hf and hl: m["dp_2_fl"] += 1
            else: m["dp_2_hl"] += 1
        elif dp_cnt == 1:
            m["dp_1"] += 1
            if hn: m["dp_1_n"] += 1
            elif hf: m["dp_1_f"] += 1
            elif hh: m["dp_1_h"] += 1
            else: m["dp_1_l"] += 1
        else:
            m["dp_0"] += 1

        if r["has_li"] or r["has_other_sm"] or r["has_email"] or r["has_phone"]:
            m["opt_any_unique"] += 1
        if r["has_li"]: m["opt_linkedin"] += 1
        if r["has_fb"]: m["opt_facebook"] += 1
        if r["has_tw"]: m["opt_twitter"] += 1
        if r["has_email"]: m["opt_email"] += 1
        if r["has_phone"]: m["opt_phone"] += 1

        if hn: m["company_name_found"] += 1
        if hf: m["fy_found"] += 1
        if hl: m["logo_found"] += 1
        if hh: m["address_found"] += 1
        if r["has_li"] or r["has_other_sm"]: m["social_found"] += 1
        if r["has_email"] or r["has_phone"]: m["contact_found"] += 1

        # Per-field Manual Assigned - Pending & Manual Assigned - No Data Found attribution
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

            auto_dp[0] += 1
            if hn: auto_dp[1] += 1
            if hl: auto_dp[2] += 1
            if hf: auto_dp[3] += 1
            if hh: auto_dp[4] += 1
            if r["has_li"]: auto_dp[5] += 1
            if r["has_other_sm"]: auto_dp[6] += 1
            if r["has_email"]: auto_dp[7] += 1
            if r["has_phone"]: auto_dp[8] += 1
        elif not is_curation_rej:
            if r["is_sent_to_manual"]:
                m["sent_to_manual"] += 1
            else:
                m["not_published"] += 1
            # Mutually exclusive 4x3 Stuck Domains matrix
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

    if gemini_call_stats is None and base_dir:
        try:
            from common.gemini_call_tracker import get_gemini_call_stats
            gemini_call_stats = get_gemini_call_stats(date_iso=iso_date, base_dir=base_dir)
        except Exception:
            gemini_call_stats = None
    g_stats = gemini_call_stats if isinstance(gemini_call_stats, dict) else {}
    m["gemini_api_calls"] = int(g_stats.get("total_calls") or 0)
    g_by_type = dict(g_stats.get("by_type") or {})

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

    cdp_source_stats: Dict[str, Dict[str, int]] = {}
    if base_dir:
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
            "raw_row_count": raw_row_count if raw_row_count is not None else raw_cnt,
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


_SNAPSHOT_WRITE_LOCK = threading.Lock()


def save_mis_snapshot(base_dir: str, snapshot: Dict[str, Any]) -> str:
    iso_date = snapshot["meta"]["snapshot_date_iso"]
    ldir = _logs_dir(base_dir)
    target = os.path.join(ldir, f"mis_snapshot_{iso_date}.json")
    latest = os.path.join(ldir, "mis_snapshot_latest.json")
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2)
    with _SNAPSHOT_WRITE_LOCK:
        for path in (target, latest):
            fd, tmp = tempfile.mkstemp(dir=ldir, prefix=f".{os.path.basename(path)}.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(payload)
                os.replace(tmp, path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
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


def build_and_save_mis_snapshot_from_disk(
    base_dir: str,
    date_str: Optional[str] = None,
    sheet_num: int = 1,
    sheet_id: str = "",
    engine_name: str = "FWD",
    sync_gc: Any = None,
    sheet_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Builds a snapshot on demand from live Google Sheet + local_sheet.csv
    (picking whichever has more rows, matching midnight _read_rows_for_snapshot()).
    """
    iso_date, _ = normalize_snapshot_date(date_str)
    from common.daily_lifecycle import _read_rows_for_snapshot, is_csv_only_mode, load_cache_map

    csv_only = is_csv_only_mode(base_dir)
    created_local_gc = False
    if sync_gc is None and sheet_id and not csv_only:
        try:
            from common.advance_precrawl import get_gspread_client
            sync_gc = get_gspread_client()
            created_local_gc = True
            if hasattr(sync_gc, "set_timeout"):
                try:
                    sync_gc.set_timeout(30)
                except Exception:
                    pass
        except Exception as ge:
            logger.warning(f"Could not init gspread client for on-demand MIS snapshot: {ge}")

    target_tab = (sheet_name or "").strip()
    if not target_tab:
        try:
            from config import settings as _cfg
            target_tab = getattr(_cfg, "CF_EXTRACTING_SHEET_NAME", "") or ""
        except Exception:
            target_tab = ""
    if not target_tab:
        target_tab = os.getenv("CF_EXTRACTING_SHEET_NAME", "") or "CF_IF_Engine_Database"

    try:
        rows = _read_rows_for_snapshot(base_dir, sync_gc=sync_gc, sheet_id=sheet_id, sheet_name=target_tab)
    finally:
        if created_local_gc and sync_gc is not None:
            try:
                hc = getattr(sync_gc, "http_client", None)
                sess = getattr(hc, "session", None)
                if sess is not None and hasattr(sess, "close"):
                    sess.close()
            except Exception:
                pass
    cache_map = load_cache_map(base_dir=base_dir)
    source = "google_sheet_or_local" if (sync_gc is not None and sheet_id and not csv_only) else "local_sheet_csv"
    snap = compute_fwd_mis_snapshot(
        rows=rows,
        cache_map=cache_map,
        snapshot_date=iso_date,
        sheet_num=sheet_num,
        sheet_id=sheet_id,
        engine_name=engine_name,
        source=source,
        base_dir=base_dir,
    )
    save_mis_snapshot(base_dir, snap)
    try:
        save_daily_sheet_archive(
            base_dir=base_dir,
            rows=rows,
            cache_map=cache_map,
            iso_date=iso_date,
        )
    except Exception as _arch_err:
        logger.warning(f"Failed to write daily pre-clear archive CSV for {iso_date}: {_arch_err}")
    return snap


def save_daily_sheet_archive(
    base_dir: str,
    rows: Sequence[Sequence[Any]],
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
    iso_date: Optional[str] = None,
    retention_days: int = 14,
) -> str:
    """
    Saves a lightweight dated CSV archive (`Logs/daily_archive_YYYY-MM-DD.csv`) containing
    every domain row (including all TC failures, Not Working, Low Content, Parked,
    Redirecting, Feed Check, and Published rows) with metadata columns (Domain Profile ID,
    Filter Group, Sub Filter Name, TC Error Code/Reason) while excluding raw HTML/markdown.
    Atomically written and auto-pruned after `retention_days`.
    """
    import csv
    import tempfile
    import time

    date_iso, _ = normalize_snapshot_date(iso_date)
    logs_dir = _logs_dir(base_dir)
    out_path = os.path.join(logs_dir, f"daily_archive_{date_iso}.csv")
    cache = cache_map or {}

    headers = [
        "Domain",
        "Domain Profile ID",
        "Filter Group",
        "Sub Filter Name",
        "MIS Bucket",
        "Crawling Status",
        "TC Status",
        "TC Error Code",
        "TC Error Reason",
        "NIM Status",
        "IF",
        "Feed",
        "Feed Check",
        "Publish Status",
    ]

    fd, tmp_path = tempfile.mkstemp(prefix=f".daily_archive_{date_iso}_", suffix=".csv.tmp", dir=logs_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            seen_archive_doms: set = set()
            for row in rows:
                if not row:
                    continue
                dom = _s(row, COL_DOMAIN).lower()
                if not dom or dom in ("domain", "url", "input") or dom in seen_archive_doms:
                    continue
                seen_archive_doms.add(dom)
                c_rec = cache.get(dom)
                info = _normalize_record(row, c_rec)
                if not info:
                    continue
                tc_raw = _s(row, COL_TC_STATUS) or (str(c_rec.get("tc_status") or "").strip() if isinstance(c_rec, dict) else "")
                tc_first = next((ln.strip() for ln in tc_raw.splitlines() if ln.strip()), "")
                nim_st = ""
                if isinstance(c_rec, dict):
                    nim_st = str(c_rec.get("summary_status") or "").strip()
                sd_cell_up = _s(row, COL_SD).upper()
                if not nim_st and sd_cell_up:
                    nim_st = "NO_CONTENT" if sd_cell_up in ("NO_CONTENT", "NO_DATA") else "SUCCESS"
                writer.writerow([
                    _s(row, COL_DOMAIN),
                    _s(row, 10) or (str(c_rec.get("domain_profile_id") or "").strip() if isinstance(c_rec, dict) else ""),
                    _s(row, 3),
                    _s(row, 5),
                    info.get("bucket", ""),
                    _s(row, COL_CRAWLING_STATUS) or (str(c_rec.get("engineClearedStatus") or "").strip() if isinstance(c_rec, dict) else ""),
                    tc_first,
                    _s(row, COL_ERROR_CODE) or (str(c_rec.get("tc_error_code") or "").strip() if isinstance(c_rec, dict) else ""),
                    _s(row, COL_ERROR_REASON) or (str(c_rec.get("tc_error_reason") or "").strip() if isinstance(c_rec, dict) else ""),
                    nim_st,
                    _s(row, COL_IF_NAME) or (str(c_rec.get("output_data_if_name") or "").strip() if isinstance(c_rec, dict) else ""),
                    _s(row, COL_FEED_NAME) or (str(c_rec.get("final_feed_name") or "").strip() if isinstance(c_rec, dict) else ""),
                    _s(row, COL_FEED_VERIFICATION) or (str(c_rec.get("feed_verification") or "").strip() if isinstance(c_rec, dict) else ""),
                    _s(row, COL_PUBLISHED_STATUS) or (str(c_rec.get("cdp_published_status") or "").strip() if isinstance(c_rec, dict) else ""),
                ])
        os.replace(tmp_path, out_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise

    # Auto-prune archives older than retention_days
    cutoff_ts = time.time() - (max(1, int(retention_days)) * 86400)
    try:
        for fname in os.listdir(logs_dir):
            if fname.startswith("daily_archive_") and fname.endswith(".csv"):
                fpath = os.path.join(logs_dir, fname)
                if fpath == out_path:
                    continue
                try:
                    if os.path.getmtime(fpath) < cutoff_ts:
                        os.unlink(fpath)
                except OSError:
                    pass
    except OSError:
        pass

    return out_path


def register_mis_snapshot_routes(
    app: Any,
    prefixes: Sequence[str],
    base_dir: str,
    sheet_num: int,
    sheet_id: str,
    verify_token_dep: Callable[..., Any],
    engine_name: str = "FWD",
) -> None:
    """Registers standardized /mis-snapshot endpoints across all provided route prefixes."""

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

    _build_lock = asyncio.Lock()

    async def _build_snapshot(date: Optional[str] = None):
        # When date is omitted on live on-demand /build, default to TODAY IST (never silently overwrite yesterday's finalized snapshot!)
        eff_date = date if (date and str(date).strip()) else datetime.datetime.now(_IST).strftime("%Y-%m-%d")
        try:
            iso_date, _ = normalize_snapshot_date(eff_date)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        async with _build_lock:
            snap = await asyncio.to_thread(
                build_and_save_mis_snapshot_from_disk,
                base_dir,
                iso_date,
                sheet_num,
                sheet_id,
                engine_name,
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
