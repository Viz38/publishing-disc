"""Post-Pass-1 2-Tier Idle Recovery Scheduler for FWD Engine.

After Pass 1 completes, instead of exiting early with recoverable NIM or scraping failures
still stranded, this scheduler drives two strictly ordered recovery tiers until nightly cutoffs:

- Tier 1 (NIM Recovery — runs up to 23:30 IST prediction cutoff):
    Retries every domain that already has usable scraped data (>= 400 chars) or valid SD/LD
    where a NIM stage (SD/LD, Industry, Feed) or post-NIM step failed, while strictly respecting
    terminal states and the Gemini Feed Check retry constraint (never re-calling Gemini once
    Feed Check has already produced a verdict).

- Tier 2 (Priority Waterfall Re-Scrape Recovery — runs ONLY AFTER Tier 1 reaches 0 pending
  domains AND before 23:00 IST scraping cutoff):
    Re-attempts recoverable scraping failures via WaterfallScraper in strict recoverability order:
      Priority 1: Transient timeouts / network resets / HTTP 5xx / TC-still-processing / generic FAILED
      Priority 2: Anti-bot / WAF / HTTP 403 / 429 / Cloudflare blocks
      Priority 3: Thin JS shells (< 400 chars on HTTP 200 / SUCCESS:<1..399>) that were NOT dead/parked/NO_DATA
      Priority 0 (Never Retry): Permanent DNS failures (FAILED_DNS/NXDOMAIN), PARKED, REDIRECTION, HTTP 404/410,
                                or explicit NIM NO_DATA / PARKED_LLM classifications.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from common.local_cache import is_nim_dead_domain
from common.schema_constants import (
    COL_CRAWLING_STATUS,
    COL_ERROR_CODE,
    COL_ERROR_REASON,
    COL_FEED_NAME,
    COL_FEED_NUM,
    COL_FEED_VERIFICATION,
    COL_IF_NAME,
    COL_IF_NUM,
    COL_LD,
    COL_MANUAL_WORK,
    COL_PUBLISHED_STATUS,
    COL_SCRAPING_STATUS,
    COL_SD,
    COL_TC_SIGNALS,
    OP_IDX_CF_IF_STATUS,
)

_TERMINAL_CRAWL_STATUSES = {"PARKED", "NOT WORKING", "REDIRECTION"}
_TERMINAL_PUB_STATUSES = {"PUBLISHED", "ALREADY_PUBLISHED", "REJECTED", "SNOOZED"}
_TERMINAL_CF_STATUSES = {"SNOOZED", "MARKED_IRRELEVANT", "ESCALATED", "SKIPPED_UNASSIGNABLE"}
_TERMINAL_IF_MARKERS = ("22", "23", "IRRELEVANT", "ESCALATED")
_MISSING_PRED_VALUES = {"", "FAILED", "ERROR", "NONE", "NAN", "NULL", "-"}
_SUCCESS_LEN_RE = re.compile(r"^SUCCESS:\s*(\d+)$", re.IGNORECASE)


def _cell(row: Sequence[Any], idx: int) -> str:
    if row and 0 <= idx < len(row) and row[idx] is not None:
        return str(row[idx]).strip()
    return ""


def _cache_str(cache_rec: Optional[Dict[str, Any]], key: str) -> str:
    if not isinstance(cache_rec, dict):
        return ""
    v = cache_rec.get(key)
    return str(v).strip() if v is not None else ""


def _has_valid_sd_ld(sd: str, ld: str) -> bool:
    sd_s = sd.strip()
    ld_s = ld.strip()
    if not sd_s or not ld_s:
        return False
    sd_up = sd_s.upper()
    ld_up = ld_s.upper()
    if sd_up in ("NO_DATA", "PARKED_LLM", "NO_CONTENT", "FAILED", "ERROR", "NONE", "NAN"):
        return False
    if ld_up in ("NO_DATA", "PARKED_LLM", "NO_CONTENT", "FAILED", "ERROR", "NONE", "NAN"):
        return False
    if ld_s.startswith("http"):
        return False
    return len(sd_s) >= 10 and len(ld_s) >= 20


def _is_terminal_if(if_num: str, if_name: str) -> bool:
    num_up = if_num.strip().upper()
    name_up = if_name.strip().upper()
    if num_up in ("22", "23"):
        return True
    return any(m in num_up or m in name_up for m in ("IRRELEVANT", "ESCALATED"))


def _is_manual_assigned(manual_work: str) -> bool:
    mw = manual_work.strip().lower()
    if not mw or mw in ("no", "-"):
        return False
    if mw.startswith("skipped"):
        return True
    return True


def is_nim_recovery_candidate(
    row: Sequence[Any],
    cache_rec: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """Determines whether a row with scraped content / SD-LD needs Tier 1 NIM recovery.

    Returns (True, stage_name) where stage_name is one of:
      'nim_sd_ld', 'nim_if', 'nim_feed', 'post_nim_feed_check', 'post_nim_cdp_publish'
    or (False, skip_reason).
    """
    domain = _cell(row, 0).lower()
    if not domain:
        return False, "empty_domain"

    pub_st = (_cell(row, COL_PUBLISHED_STATUS) or _cache_str(cache_rec, "cdp_published_status")).upper()
    if pub_st in _TERMINAL_PUB_STATUSES or "SKIPPED" in pub_st:
        return False, "terminal_published_status"

    crawl_st = (_cell(row, COL_CRAWLING_STATUS) or _cache_str(cache_rec, "engineClearedStatus")).upper()
    if crawl_st in _TERMINAL_CRAWL_STATUSES:
        return False, "terminal_crawl_status"

    cf_st = (_cell(row, OP_IDX_CF_IF_STATUS) or _cache_str(cache_rec, "cf_if_status")).upper()
    if cf_st in _TERMINAL_CF_STATUSES or "SKIPPED" in cf_st:
        return False, "terminal_cf_status"

    manual_work = _cell(row, COL_MANUAL_WORK) or _cache_str(cache_rec, "manual_team")
    if _is_manual_assigned(manual_work):
        return False, "manual_or_skipped"

    sum_st = _cache_str(cache_rec, "summary_status").upper()
    if sum_st in ("NO_CONTENT", "FAILED_NO_CONTENT"):
        return False, "terminal_no_content"

    sd = _cell(row, COL_SD) or _cache_str(cache_rec, "sr_sd")
    ld = _cell(row, COL_LD) or _cache_str(cache_rec, "sr_ld") or _cache_str(cache_rec, "output_data_summery")
    has_sd_ld = _has_valid_sd_ld(sd, ld)

    raw_data = _cache_str(cache_rec, "scrappingBeautySoup")
    has_usable_raw = (
        len(raw_data) >= 400
        and raw_data != "['Website is not working.']"
        and not is_nim_dead_domain(raw_data)
    )

    if not has_sd_ld:
        if has_usable_raw:
            return True, "nim_sd_ld"
        return False, "no_usable_scraped_data"

    if_num = _cell(row, COL_IF_NUM) or _cache_str(cache_rec, "if_num")
    if_name = _cell(row, COL_IF_NAME) or _cache_str(cache_rec, "if_name")
    if _is_terminal_if(if_num, if_name):
        if cf_st == "DONE":
            return False, "terminal_if_done"
        return False, "terminal_if"

    if if_num.strip().upper() in _MISSING_PRED_VALUES:
        return True, "nim_if"

    feed_num = _cell(row, COL_FEED_NUM) or _cache_str(cache_rec, "feed_num")
    feed_name = _cell(row, COL_FEED_NAME) or _cache_str(cache_rec, "feed_name")
    if feed_num.strip().upper() in _MISSING_PRED_VALUES and feed_name.strip().upper() in _MISSING_PRED_VALUES:
        return True, "nim_feed"

    # Gemini retry constraint: once Feed Verification has produced ANY verdict ('Yes' or 'No'),
    # NEVER re-run Feed Check. 'No' is terminal; 'Yes' only retries if unpublished and not skipped/manual.
    feed_verif = (_cell(row, COL_FEED_VERIFICATION) or _cache_str(cache_rec, "feed_verification")).strip().lower()
    if feed_verif.startswith("no"):
        return False, "feed_check_rejected"
    if not feed_verif:
        return True, "post_nim_feed_check"
    if feed_verif.startswith("yes"):
        return True, "post_nim_cdp_publish"

    return False, "already_resolved"


def select_nim_recovery_candidates(
    rows: Sequence[Sequence[Any]],
    start_row_num: int,
    get_cache: Callable[[str], Optional[Dict[str, Any]]],
    attempts_map: Optional[Dict[str, int]] = None,
    max_attempts: int = 5,
) -> List[Dict[str, Any]]:
    """Collects and prioritizes Tier 1 NIM recovery candidates across all sheet rows."""
    stage_order = {
        "nim_sd_ld": 1,
        "nim_if": 2,
        "nim_feed": 3,
        "post_nim_feed_check": 4,
        "post_nim_cdp_publish": 5,
    }
    seen: set = set()
    candidates: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows):
        domain = _cell(row, 0).lower()
        if not domain or domain in seen:
            continue
        seen.add(domain)
        if attempts_map and attempts_map.get(domain, 0) >= max_attempts:
            continue
        c_rec = get_cache(domain)
        ok, stage = is_nim_recovery_candidate(row, c_rec)
        if ok:
            candidates.append({
                "row_num": start_row_num + idx,
                "row": row,
                "domain": domain,
                "stage": stage,
                "order": stage_order.get(stage, 9),
            })
    candidates.sort(key=lambda item: (item["order"], item["row_num"]))
    return candidates


def classify_scrape_recovery_priority(
    row: Sequence[Any],
    cache_rec: Optional[Dict[str, Any]] = None,
) -> Tuple[int, str]:
    """Classifies scraping failures by recoverability priority for Tier 2 Waterfall re-scraping.

    Returns (priority, reason):
      1 -> Transient network / timeout / 5xx / TC-still-processing / generic FAILED (highest chance of recovery)
      2 -> WAF / anti-bot / HTTP 403 / 429 / Cloudflare / captcha blocks
      3 -> Thin JS shell (< 400 chars, not DNS-dead, not parked, not 404, not NIM NO_DATA)
      0 -> Never retry (already succeeded >= 400c, already published, DNS dead, parked, redirecting, 404/410, NIM NO_DATA)
    """
    domain = _cell(row, 0).lower()
    if not domain:
        return 0, "empty_domain"

    pub_st = (_cell(row, COL_PUBLISHED_STATUS) or _cache_str(cache_rec, "cdp_published_status")).upper()
    if pub_st in _TERMINAL_PUB_STATUSES or "SKIPPED" in pub_st:
        return 0, "terminal_published_status"

    manual_work = _cell(row, COL_MANUAL_WORK) or _cache_str(cache_rec, "manual_team")
    if _is_manual_assigned(manual_work):
        return 0, "manual_or_skipped"

    sd = _cell(row, COL_SD) or _cache_str(cache_rec, "sr_sd")
    ld = _cell(row, COL_LD) or _cache_str(cache_rec, "sr_ld") or _cache_str(cache_rec, "output_data_summery")
    if _has_valid_sd_ld(sd, ld):
        return 0, "already_has_sd_ld"
    if sd.strip().upper() in ("NO_DATA", "PARKED_LLM"):
        return 0, "nim_confirmed_no_data"

    raw_data = _cache_str(cache_rec, "scrappingBeautySoup")
    if len(raw_data) >= 400 and raw_data != "['Website is not working.']":
        return 0, "already_has_usable_raw"

    crawl_st = (_cell(row, COL_CRAWLING_STATUS) or _cache_str(cache_rec, "engineClearedStatus")).upper()
    if crawl_st in _TERMINAL_CRAWL_STATUSES:
        return 0, f"permanent_{crawl_st.lower().replace(' ', '_')}"

    tc_status = (_cell(row, COL_SCRAPING_STATUS) or _cache_str(cache_rec, "tc_status")).strip()
    tc_status_up = tc_status.upper()
    tc_signals = (_cell(row, COL_TC_SIGNALS) or _cache_str(cache_rec, "tc_signals")).upper()
    err_code = (_cell(row, COL_ERROR_CODE) or _cache_str(cache_rec, "tc_error_code")).strip()
    err_reason = (_cell(row, COL_ERROR_REASON) or _cache_str(cache_rec, "tc_error_reason")).upper()
    combined = f"{crawl_st} {tc_status_up} {tc_signals} {err_code} {err_reason}"

    # Permanently non-recoverable errors -> Priority 0 (never waste browser slots)
    permanent_markers = (
        "FAILED_DNS",
        "NXDOMAIN",
        "ERR_NAME_NOT_RESOLVED",
        "DNS_FAILED",
        "DNS RESOLUTION FAILED",
        "NAME OR SERVICE NOT KNOWN",
        "PARKED_DOMAIN",
        "PARKED",
        "REDIRECTING",
        "REDIRECTION",
    )
    if any(m in combined for m in permanent_markers):
        return 0, "permanent_dead_or_redirect"
    if err_code in ("404", "410") or "HTTP 404" in combined or "HTTP 410" in combined or "404 NOT FOUND" in combined:
        return 0, f"permanent_http_{err_code or '404'}"
    if raw_data and is_nim_dead_domain(raw_data):
        return 0, "permanent_dead_content"

    # Priority 2: WAF / anti-bot / 403 / 429 / Cloudflare (check before generic FAILED)
    waf_markers = (
        "CLOUD_FLARE",
        "CLOUDFLARE",
        "WAF",
        "CAPTCHA",
        "BOT_BLOCK",
        "ACCESS_DENIED",
        "CHALLENGE",
        "BLOCKED",
        "HTTP 403",
        "HTTP 429",
    )
    if err_code in ("403", "429") or any(m in combined for m in waf_markers):
        return 2, "waf_or_bot_block"

    # Priority 1: Transient timeouts, network glitches, 5xx, TC still processing, generic scrape failure
    transient_markers = (
        "TIMEOUT",
        "TC_STILL_PROCESSING",
        "CONNECTION",
        "RESET",
        "BROKEN_PIPE",
        "SSL",
        "ECONN",
        "HTTP 5",
        "500",
        "502",
        "503",
        "504",
        "520",
        "522",
        "524",
        "WATERFALL_FAILED",
        "FAILED_SCRAPE",
        "EMPTY",
    )
    if (
        err_code in ("500", "502", "503", "504", "520", "522", "524")
        or tc_status_up in ("FAILED", "FAILED_SCRAPE", "PROCESSING", "")
        or any(m in combined for m in transient_markers)
    ):
        return 1, "transient_timeout_or_5xx"

    # Priority 3: Thin JS shell (< 400 chars scraped) that may render more text on browser retry
    m_len = _SUCCESS_LEN_RE.match(tc_status)
    if m_len:
        scraped_len = int(m_len.group(1))
        if 0 < scraped_len < 400:
            return 3, "low_content_js_shell"
        return 0, "already_scraped_ge_400"

    if 0 < len(raw_data) < 400:
        return 3, "low_content_js_shell"

    return 0, "not_recoverable"


def select_priority_scrape_recovery_candidates(
    rows: Sequence[Sequence[Any]],
    start_row_num: int,
    get_cache: Callable[[str], Optional[Dict[str, Any]]],
    attempts_map: Optional[Dict[str, int]] = None,
    max_attempts: int = 2,
) -> List[Dict[str, Any]]:
    """Collects and sorts Tier 2 scraping failure candidates by recoverability priority (1 -> 2 -> 3)."""
    seen: set = set()
    candidates: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows):
        domain = _cell(row, 0).lower()
        if not domain or domain in seen:
            continue
        seen.add(domain)
        if attempts_map and attempts_map.get(domain, 0) >= max_attempts:
            continue
        c_rec = get_cache(domain)
        priority, reason = classify_scrape_recovery_priority(row, c_rec)
        if priority > 0:
            candidates.append({
                "row_num": start_row_num + idx,
                "row": row,
                "domain": domain,
                "priority": priority,
                "reason": reason,
            })
    candidates.sort(key=lambda item: (item["priority"], item["row_num"]))
    return candidates
