"""
CDP (Company Data Points) & CPT Publish Integration Module for Operations Branch.

Reuses the already-scraped multi-page raw_data from Phase 1 (no tc_content.db,
no re-scraping) and runs in parallel with Discovery + SR predictions:
  - BD (55): Company Name
  - BE (56): FY (Founded Year)
  - BF (57): Logo
  - BG (58): Address (HQ Location)
  - BH (59): Social Media (LinkedIn, Twitter/X, Facebook, Blog)
  - BI (60): Contact Details (Emails, Phones)
  - BJ (61): Published Status (Tracxn CPT Publish Write API)

Rules:
  - No MIS Control Sheet and no LI Rejected tab.
  - Rejected/mismatched values -> "MISMATCH".
  - Missing values -> "NOT FOUND".
"""

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

try:
    import lxml  # noqa: F401
    _BS4_PARSER = "lxml"
except Exception:
    _BS4_PARSER = "html.parser"

from common.website_classifier import extract_registrable_domain

logger = logging.getLogger("CDPIntegration")

VAL_NOT_FOUND = "NOT FOUND"
VAL_MISMATCH = "MISMATCH"

WRITE_EP = "https://platform.tracxn.com/data/entities/2.0/domain-profile"
COMPANY_EP = "https://platform.tracxn.com/data/entities/2.0/company"
DOMAINS_EP = "https://platform.tracxn.com/api/2.2/domains"
LOCATIONS_EP = "https://platform.tracxn.com/api/3.0/locations"
_S3_UPLOAD_URL = "https://platform.tracxn.com/fm/upload/multi-part"
_S3_COMPLETE_URL = "https://platform.tracxn.com/fm/upload/multi-part/complete"
_XREQ_SRC = "vishnu.bhagirathan@tracxn.com | Python | CDP Publish Write API | Discovery-Engine"

_ROLEX_PATTERNS = (
    re.compile(r"rolex", re.I),
    re.compile(r"\brolex\s*(sa|ag|watch|watches|group|holding|official)?\b", re.I),
    re.compile(r"tudor\s*(watch|watches|official)?", re.I),
)

_CALLING_CODES_BY_LEN = sorted({
    "1", "7", "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41",
    "43", "44", "45", "46", "47", "48", "49", "51", "52", "53", "54", "55", "56",
    "57", "58", "60", "61", "62", "63", "64", "65", "66", "81", "82", "84", "86",
    "90", "91", "92", "93", "94", "95", "98",
    "211", "212", "213", "216", "218", "220", "221", "222", "223", "224", "225",
    "226", "227", "228", "229", "230", "231", "232", "233", "234", "235", "236",
    "237", "238", "239", "240", "241", "242", "243", "244", "245", "246", "248",
    "249", "250", "251", "252", "253", "254", "255", "256", "257", "258", "260",
    "261", "262", "263", "264", "265", "266", "267", "268", "269", "290", "291",
    "297", "298", "299", "350", "351", "352", "353", "354", "355", "356", "357",
    "358", "359", "370", "371", "372", "373", "374", "375", "376", "377", "378",
    "380", "381", "382", "383", "385", "386", "387", "389", "420", "421", "423",
    "500", "501", "502", "503", "504", "505", "506", "507", "508", "509", "590",
    "591", "592", "593", "594", "595", "596", "597", "598", "599", "670", "672",
    "673", "674", "675", "676", "677", "678", "679", "680", "681", "682", "683",
    "685", "686", "687", "688", "689", "690", "691", "692", "850", "852", "853",
    "855", "856", "880", "886", "960", "961", "962", "963", "964", "965", "966",
    "967", "968", "970", "971", "972", "973", "974", "975", "976", "977", "992",
    "993", "994", "995", "996", "998",
}, key=len, reverse=True)

_COUNTRY_CALLING_CODES = (
    ("india", "91"),
    ("united states", "1"), ("usa", "1"), ("u.s.a", "1"), ("canada", "1"),
    ("california", "1"), ("new york", "1"), ("texas", "1"), ("florida", "1"),
    ("united kingdom", "44"), ("england", "44"), ("scotland", "44"), ("uk", "44"),
    ("australia", "61"), ("new south wales", "61"), ("victoria", "61"),
    ("singapore", "65"),
    ("united arab emirates", "971"), ("dubai", "971"), ("abu dhabi", "971"),
    ("germany", "49"), ("france", "33"), ("netherlands", "31"), ("switzerland", "41"),
    ("sweden", "46"), ("spain", "34"), ("italy", "39"), ("japan", "81"),
    ("china", "86"), ("south korea", "82"), ("brazil", "55"), ("mexico", "52"),
    ("israel", "972"), ("indonesia", "62"), ("malaysia", "60"), ("philippines", "63"),
    ("thailand", "66"), ("vietnam", "84"), ("nigeria", "234"), ("south africa", "27"),
    ("kenya", "254"), ("new zealand", "64"), ("ireland", "353"), ("poland", "48"),
)

_TLD_CALLING_CODES = {
    ".in": "91", ".co.uk": "44", ".uk": "44", ".au": "61", ".com.au": "61",
    ".sg": "65", ".com.sg": "65", ".ae": "971", ".de": "49", ".fr": "33",
    ".nl": "31", ".ch": "41", ".se": "46", ".es": "34", ".it": "39", ".jp": "81",
    ".cn": "86", ".kr": "82", ".br": "55", ".mx": "52", ".ca": "1", ".us": "1",
    ".il": "972", ".id": "62", ".my": "60", ".ph": "63", ".th": "66", ".vn": "84",
    ".nz": "64", ".ie": "353", ".pl": "48", ".ng": "234", ".ke": "254", ".za": "27",
}

_IGNORED_EMAIL_DOMAINS = (
    "example.com", "sentry.io", "wixpress.com", "domain.com",
    "email.com", "yourcompany.com", "test.com", "placeholder.com",
)
_IGNORED_EMAIL_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
_IGNORED_SOCIAL_HANDLES = {
    "share", "sharer", "sharer.php", "intent", "home", "explore", "login",
    "signup", "p", "reel", "reels", "stories", "watch", "plugins", "tr",
}
_LOCATION_FORMAT_RULES = (
    'Output format: "City - State - Country" using Title Case and full official names. '
    'Use English spellings/transliteration. Expand abbreviations (NSW -> New South Wales, '
    'CA -> California, UAE -> United Arab Emirates, UK -> United Kingdom, USA -> United States). '
    'If City + Country and no state is known: "City - Country". If only Country: "Country".'
)

DEFAULT_SMCP_DB_PATH = os.getenv(
    "SMCP_LOOKUP_DB",
    str(Path(__file__).resolve().parent.parent / "Temp_Test" / "cpt_pipeline_new" / "smcp_lookup.sqlite3"),
)
from common.sheet_registry import get_sheet_id

RAILWAY_SPREADSHEET_ID = get_sheet_id("RAILWAY_SPREADSHEET_ID")
CONFIG_SHEET_ID = get_sheet_id("CONFIG_SHEET_ID")
_CACHED_CDP_PROMPTS: Optional[Dict[str, str]] = None
_CDP_PROMPTS_LOCK = threading.Lock()
_CDP_PROMPTS_FAIL_TS: float = 0.0
_CDP_PROMPTS_FAIL_TTL: float = 60.0


def load_cdp_prompts(gc: Any = None, sheet_id: Optional[str] = None) -> Dict[str, str]:
    """Loads CDP prompts from 'Companies Data - Prompts' (with CSV fallback, cold-start lock & 60s negative TTL)."""
    global _CACHED_CDP_PROMPTS, _CDP_PROMPTS_FAIL_TS
    if _CACHED_CDP_PROMPTS is not None:
        return _CACHED_CDP_PROMPTS
    with _CDP_PROMPTS_LOCK:
        if _CACHED_CDP_PROMPTS is not None:
            return _CACHED_CDP_PROMPTS
        if _CDP_PROMPTS_FAIL_TS > 0 and (time.monotonic() - _CDP_PROMPTS_FAIL_TS) < _CDP_PROMPTS_FAIL_TTL:
            return {}
        from common.prompt_store import sync_prompts_from_sheet
        rows, _ = sync_prompts_from_sheet(gc, sheet_id=sheet_id)
        parsed: Dict[str, str] = {}
        for r in rows:
            if r.get("tab") == "Companies Data - Prompts" and r.get("process_step"):
                parsed[r["process_step"]] = r.get("prompt", "")
        if parsed:
            _CACHED_CDP_PROMPTS = parsed
            _CDP_PROMPTS_FAIL_TS = 0.0
        else:
            _CDP_PROMPTS_FAIL_TS = time.monotonic()
        return parsed

_SOCIAL_PATTERNS = {
    "LinkedIn": re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|in|school)/[A-Za-z0-9\-_%]+", re.I),
    "Twitter": re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[A-Za-z0-9_]{2,30}", re.I),
    "Facebook": re.compile(r"https?://(?:www\.)?facebook\.com/[A-Za-z0-9.\-_]{2,60}", re.I),
    "Instagram": re.compile(r"https?://(?:www\.)?instagram\.com/[A-Za-z0-9._]{2,40}", re.I),
    "Blog": re.compile(r"https?://(?:blog\.[A-Za-z0-9.\-]+|(?:www\.)?[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}/blog(?:/[A-Za-z0-9\-_]*)?)", re.I),
}
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.\-]?)?(?:\(?\d{2,5}\)?[\s.\-])?\d{3,5}[\s.\-]\d{3,5}(?!\d)"
)
_YEAR_RE = re.compile(r"\b(19\d{2}|20[0-2]\d)\b")
_FY_RE = re.compile(
    r"(?:founded|established|est\.?|incorporated|since)\s*(?:in\s*)?((?:18|19|20)\d{2})\b",
    re.IGNORECASE,
)
_COPY_RANGE_RE = re.compile(r"(?:©|&copy;|copyright)\s*((?:19|20)\d{2})\s*[\-–]\s*(?:20)\d{2}", re.IGNORECASE)


def is_cdp_ready_for_publish(
    if_num: str,
    feed_num: str,
    sd: str,
    ld: str,
    pub_funnel_name: str,
    cf_if_status: str,
    if_pf_status: str,
    hashtags_added: str,
    eligible_cpt: str = "Yes",
    cdp_res: Optional[Dict[str, str]] = None,
) -> bool:
    """
    Returns True only when all Discovery Actions AND Company Data Points publishing rules hold:
      1. Industry and Feed present
      2. Valid SD, LD, and Publishing Funnel
      3. CF->IF Movement == DONE
      4. IF->PF Movement == DONE
      5. Hashtags Added non-empty
      6. Valid Company Name AND at least one of (Logo, FY, Address, LinkedIn)
    """
    from common.sr_integration import is_valid_sd_ld

    if cdp_res is None:
        cdp_res = {}

    if not str(if_num or "").strip() or not str(feed_num or "").strip():
        return False
    if not is_valid_sd_ld(sd, ld):
        return False
    if not str(pub_funnel_name or "").strip().lower().startswith("publishing funnel"):
        return False
    if str(cf_if_status or "").strip().upper() != "DONE":
        return False
    if str(if_pf_status or "").strip().upper() != "DONE":
        return False
    if not str(hashtags_added or "").strip():
        return False
    if eligible_cpt and str(eligible_cpt).strip().lower() == "no":
        return False

    from common.cdp_rules import has_min_publish_cdp
    return has_min_publish_cdp(cdp_res)


def is_escalated_case(if_num: str, feed_num: str = "", cf_if_status: str = "") -> bool:
    """Returns True if Industry/Feed prediction or CF->IF movement is marked ESCALATED (incl. IF 23)."""
    if_up = str(if_num or "").strip().upper()
    fd_up = str(feed_num or "").strip().upper()
    cf_up = str(cf_if_status or "").strip().upper()
    return bool(
        if_up == "23"
        or "ESCALATED" in if_up
        or "ESCALATED" in fd_up
        or cf_up == "ESCALATED"
    )


def classify_manual_team_with_reason(
    col_u: str,
    col_x: str,
    if_num: str,
    feed_num: str,
    sd: str,
    ld: str,
    cdp_res: Dict[str, str],
    feed_verification: str = "",
) -> Tuple[str, str]:
    """
    Returns (team, reason) for Col BH (Manual Work to be done) on P0 domains:
      - ('Discovery - Manual', <reason>)
      - ('SR - Manual', <reason>)
      - ('CPT - Manual', <reason>)
      - ('', '') (no failure or redirecting)
    """
    from common.sr_integration import is_valid_sd_ld

    u_up = str(col_u or "").strip().upper()
    x_up = str(col_x or "").strip().upper()
    if_up = str(if_num or "").strip().upper()
    feed_up = str(feed_num or "").strip().upper()

    if u_up == "REDIRECTION":
        return "", ""
    if u_up == "NOT WORKING":
        return "Discovery - Manual", "Website not working (DNS/HTTP unreachable)"
    if u_up == "PARKED":
        return "Discovery - Manual", "Website parked"
    if not x_up.startswith("SUCCESS"):
        return "Discovery - Manual", f"Unable to scrape website (Status: {col_x or 'empty'})"
    if not if_up or if_up in ("23", "ESCALATED", "MARKED_IRRELEVANT", "SNOOZED", "FAILED") or "ESCALATED" in if_up:
        return "Discovery - Manual", f"Industry Prediction failure/escalated ({if_num or 'empty'})"
    if not feed_up or feed_up in ("ESCALATED", "FAILED") or "ESCALATED" in feed_up:
        return "Discovery - Manual", f"Feed Prediction failure/escalated ({feed_num or 'empty'})"
    if str(feed_verification or "").strip().lower().startswith("no"):
        return "Discovery - Manual", "Feed verification failed (Feed Check: No)"

    if not is_valid_sd_ld(sd, ld):
        return "SR - Manual", "SD/LD not generated"

    invalid = {"", "-", VAL_NOT_FOUND, VAL_MISMATCH, "NO_DATA", "PARKED_LLM", "N/A", "NONE", "NULL"}
    cn = str(cdp_res.get("company_name") or "").strip().upper()
    fy_val = str(cdp_res.get("fy") or "").strip()
    addr_val = str(cdp_res.get("address") or "").strip()
    li_val = str(cdp_res.get("linkedin") or "").strip()
    missing_core = []
    if fy_val.upper() in invalid or not _YEAR_RE.fullmatch(fy_val):
        missing_core.append("FY")
    if addr_val.upper() in invalid or len(addr_val) < 3:
        missing_core.append("Address")
    if li_val.upper() in invalid or "linkedin.com/" not in li_val.lower():
        missing_core.append("Linkedin")
    found_core = 3 - len(missing_core)
    if cn in invalid:
        return "CPT - Manual", "Missing Company Name"
    from common.cdp_rules import has_min_publish_cdp
    if not has_min_publish_cdp(cdp_res):
        return "CPT - Manual", "Missing all of Logo/FY/Address/LinkedIn"

    return "", ""


def classify_manual_team(
    col_u: str,
    col_x: str,
    if_num: str,
    feed_num: str,
    sd: str,
    ld: str,
    cdp_res: Dict[str, str],
) -> str:
    team, _ = classify_manual_team_with_reason(col_u, col_x, if_num, feed_num, sd, ld, cdp_res)
    return team


def _norm_domain(domain: str) -> str:
    return extract_registrable_domain(domain) or str(domain or "").strip().lower()


def _clean_fy(raw_val: Any) -> str:
    s = str(raw_val or "").strip()
    m = _YEAR_RE.search(s)
    if not m:
        return ""
    y = int(m.group(0))
    return m.group(0) if 1700 <= y <= datetime.now().year else ""


def extract_year(val: str) -> str:
    return _clean_fy(val)


def _get_tracxn_write_tokens(preferred: str = "") -> List[str]:
    """Collect configured Tracxn tokens for S3/CPT write retries without hardcoding secrets."""
    raw_pool: List[str] = []
    if preferred and str(preferred).strip():
        raw_pool.append(str(preferred).strip())
    for env_name in ("CPT_WRITE_TOKEN", "TRACXN_WRITE_TOKEN", "TRACXN_API_TOKEN"):
        v = os.getenv(env_name, "").strip()
        if v:
            raw_pool.append(v)
    for env_list in ("TRACXN_API_TOKENS", "TRACXN_TOKENS"):
        for v in os.getenv(env_list, "").split(","):
            sv = v.strip()
            if sv:
                raw_pool.append(sv)
    return list(dict.fromkeys(raw_pool))


def _format_tracxn_phone_list(raw_phone: str) -> List[Dict[str, str]]:
    """
    Convert comma-separated phone string(s) (e.g. '+919811618476' or '+91 9811618476')
    into Tracxn domainPhoneList objects: [{'countryCode': '+91', 'number': '9811618476'}].
    """
    if not raw_phone:
        return []
    out: List[Dict[str, str]] = []
    for part in str(raw_phone).split(","):
        t = part.strip().lstrip("'")
        if not t or t in ("-", VAL_NOT_FOUND, VAL_MISMATCH):
            continue
        if "-" in t or " " in t:
            pieces = re.split(r"[\-\s]+", t, maxsplit=1)
            if len(pieces) == 2 and pieces[0].strip():
                cc = "+" + pieces[0].strip().lstrip("+")
                num = re.sub(r"\D", "", pieces[1])
                if num:
                    out.append({"countryCode": cc, "number": num})
                    continue
        digits = re.sub(r"\D", "", t)
        if len(digits) < 7:
            continue
        matched_cc = ""
        for code in _CALLING_CODES_BY_LEN:
            if digits.startswith(code) and len(digits) - len(code) >= 6:
                matched_cc = code
                break
        if matched_cc:
            out.append({"countryCode": f"+{matched_cc}", "number": digits[len(matched_cc):]})
        else:
            out.append({"countryCode": "+", "number": digits})
    return out


async def _try_match_location(
    session: aiohttp.ClientSession,
    parts: List[str],
    token: str,
) -> Optional[str]:
    """Hierarchical match against Tracxn `/api/3.0/locations`."""
    if not parts:
        return None
    name = parts[0]
    try:
        async with session.post(
            LOCATIONS_EP,
            json={"filter": {"name": name}},
            headers={
                "accessToken": token,
                "Content-Type": "application/json",
                "cache-control": "no-cache",
                "X-Request-Source": _XREQ_SRC,
            },
            timeout=aiohttp.ClientTimeout(total=15),
            ssl=False,
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            entries = (data or {}).get("result") or []
    except Exception:
        return None

    lp = [p.lower() for p in parts]
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        exp = entry.get("expanded") or {}
        state = ((exp.get("state") or {}).get("name") or "").strip().lower()
        country = ((exp.get("country") or {}).get("name") or "").strip().lower()
        continent = ((exp.get("continent") or {}).get("name") or "").strip().lower()
        if len(parts) == 4:
            if state == lp[1] and country == lp[2] and continent == lp[3]:
                return str(entry["id"])
        elif len(parts) == 3:
            if (state == lp[1] and country == lp[2]) or (country == lp[1] and continent == lp[2]):
                return str(entry["id"])
        elif len(parts) == 2:
            if country == lp[1] or continent == lp[1]:
                return str(entry["id"])
        elif len(parts) == 1 and entry.get("type") in ("COUNTRY", "CONTINENT"):
            return str(entry["id"])
    return None


async def _resolve_location_id(
    session: aiohttp.ClientSession,
    address: str,
    token: str,
) -> Optional[str]:
    """Query Tracxn `/api/3.0/locations` for companyLocation ID matching state/country hierarchy."""
    if not address or not token:
        return None
    parts = [p.strip() for p in re.split(r"\s*[-,]\s*", address) if p.strip()]
    if not parts:
        return None
    loc_id = await _try_match_location(session, parts, token)
    if loc_id:
        return loc_id
    if len(parts) >= 2:
        return await _try_match_location(session, [parts[-1]], token)
    return None


async def _fetch_existing_record_meta(
    session: aiohttp.ClientSession,
    domain: str,
    token: str = "",
) -> Tuple[Optional[List[str]], str, str]:
    """
    Rotate configured Tracxn tokens to read `(existing_hashtags, current_status, stage)` for `domain`.
    Returns `(None, '', '')` if all tokens fail so callers never clobber existing hashtags.
    """
    tokens = _get_tracxn_write_tokens(token)
    if not tokens:
        return None, "", ""
    dom_norm = _norm_domain(domain)
    for tok in tokens:
        try:
            async with session.post(
                DOMAINS_EP,
                json={"filter": {"domain": [dom_norm]}, "dataset": "internal", "size": 5},
                headers={
                    "Content-Type": "application/json",
                    "X-Request-Source": _XREQ_SRC,
                    "accessToken": tok,
                    "cache-control": "no-cache",
                },
                timeout=aiohttp.ClientTimeout(total=12),
                ssl=False,
            ) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json()
                recs = (data or {}).get("result") or []
                if not recs:
                    continue
                rec = None
                for item in recs:
                    if item and _norm_domain(item.get("domain") or "") == dom_norm:
                        rec = item
                        break
                if rec is None:
                    rec = recs[0] or {}
                tags = (rec.get("keywords") or {}).get("hashTags") or []
                clean = [str(t).strip() for t in tags if str(t).strip()] if isinstance(tags, list) else []
                status = str(rec.get("status") or "").strip().upper()
                stage = str(rec.get("stage") or "").strip()
                return clean, status, stage
        except Exception:
            continue
    return None, "", ""


async def _ensure_not_public(
    session: aiohttp.ClientSession,
    domain: str,
    domain_profile_id: str,
    stage: str = "",
    token: str = "",
    stage_fetched: bool = False,
) -> bool:
    """
    If Tracxn stage is 'Public', flip isPublic=False using PUBLIC_REMOVAL_TOKEN before PUT.
    Skips duplicate /api/2.2/domains fetch when `stage_fetched=True` and stage != 'Public'.
    """
    if stage != "Public":
        if stage or stage_fetched:
            return True
        _, _, fetched_stage = await _fetch_existing_record_meta(session, domain, token=token)
        if fetched_stage != "Public":
            return True
    pub_tok = os.getenv("PUBLIC_REMOVAL_TOKEN", "").strip()
    if not pub_tok:
        logger.warning(f"Domain {domain} is stage Public and PUBLIC_REMOVAL_TOKEN is unset; skipping PUT.")
        return False
    try:
        async with session.put(
            WRITE_EP,
            json={"id": domain_profile_id, "isPublic": {"value": False}},
            headers={
                "accessToken": pub_tok,
                "Content-Type": "application/json",
                "cache-control": "no-cache",
                "X-Request-Source": _XREQ_SRC,
            },
            timeout=aiohttp.ClientTimeout(total=20),
            ssl=False,
        ) as put_r:
            return put_r.status == 200 or "Successfully updated" in (await put_r.text())
    except Exception as e:
        logger.debug(f"Public stage removal failed for {domain}: {e}")
        return False


async def _write_curation_date(
    session: aiohttp.ClientSession,
    domain_profile_id: str,
    token: str,
) -> None:
    """Stamp IST manualCurationDate on `COMPANY_EP` after successful publish."""
    now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    payload = {
        "id": str(domain_profile_id).strip(),
        "manualCurationDate": {"year": now_ist.year, "month": now_ist.month, "day": now_ist.day},
    }
    try:
        async with session.put(
            COMPANY_EP,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "X-Request-Source": _XREQ_SRC,
                "accessToken": token,
                "cache-control": "no-cache",
            },
            timeout=aiohttp.ClientTimeout(total=20),
            ssl=False,
        ) as r:
            await r.text()
    except Exception as e:
        logger.debug(f"manualCurationDate call skipped for {domain_profile_id}: {e}")


async def publish_cdp_to_tracxn_async(
    domain: str,
    domain_profile_id: str,
    cdp_res: Dict[str, str],
    token: str = "",
    session: Optional[aiohttp.ClientSession] = None,
    *,
    hashtags: Optional[List[str]] = None,
    publish_eligible: bool = True,
    dry_run: bool = False,
) -> str:
    """
    Executes the Tracxn Publishing Write API (PUT /data/entities/2.0/domain-profile)
    with Rolex/notpublishable/Public/ALREADY_PUBLISHED/location/hashtag/S3-logo/Crawled-url guards.
    Returns 'PUBLISHED' / 'UPDATED' / 'ALREADY_PUBLISHED' or a rejection/error status string.
    """
    dom_norm = _norm_domain(domain)
    cn = str(cdp_res.get("company_name") or "").strip()
    if any(rx.search(dom_norm) or rx.search(cn) for rx in _ROLEX_PATTERNS):
        return "ROLEX"

    if not domain or not domain_profile_id:
        return "SKIPPED_NO_TOKEN"
    from common.local_cache import is_tracxn_write_cutoff_window, is_5am_ist_cutoff
    if not dry_run and (is_tracxn_write_cutoff_window() or is_5am_ist_cutoff()):
        return "CUTOFF"
    if not dry_run and os.getenv("ENABLE_TRACXN_WRITE_APIS", "true").strip().lower() == "false":
        return "DISABLED"

    write_tok = os.getenv("CPT_WRITE_TOKEN", "").strip() or str(token or "").strip()
    if not write_tok and not dry_run:
        tokens_pool = _get_tracxn_write_tokens()
        write_tok = tokens_pool[0] if tokens_pool else ""
    if not write_tok and not dry_run:
        return "SKIPPED_NO_TOKEN"

    invalid = {"", "-", VAL_NOT_FOUND, VAL_MISMATCH}
    hm: Dict[str, Any] = {
        "id": str(domain_profile_id).strip(),
        "domain": {"value": dom_norm or domain},
    }
    if cn.upper() not in invalid:
        hm["companyName"] = {"value": cn}
    fy = str(cdp_res.get("fy") or "").strip()
    if fy.upper() not in invalid:
        clean_fy_val = _clean_fy(fy)
        if clean_fy_val:
            hm["foundedYear"] = {"value": clean_fy_val}
    logo = str(cdp_res.get("logo") or "").strip()
    if logo.upper() not in invalid and not logo.lower().endswith(".svg") and "drive.google.com" not in logo.lower():
        hm["companyLogo"] = {"value": logo}

    # Support both separate 49-col fields (linkedin, social_media, email, phone) and legacy pipe-separated strings
    direct_li = str(cdp_res.get("linkedin") or "").strip()
    if direct_li.upper() not in invalid and "/company/" in direct_li.lower():
        direct_li = re.sub(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/", "https://www.linkedin.com/", direct_li, flags=re.I)
        hm["linkedInHandle"] = {"value": direct_li}

    sm = str(cdp_res.get("social_media") or "")
    for label, field in (
        ("LinkedIn", "linkedInHandle"),
        ("Twitter", "twitterHandle"),
        ("Facebook", "facebookHandle"),
        ("Blog", "blogUrl"),
    ):
        if field in hm:
            continue
        m = re.search(rf"{label}:\s*(\S+)", sm, re.I)
        if m:
            val = m.group(1).strip().rstrip("|").strip()
            if val.upper() in invalid:
                continue
            if field == "linkedInHandle":
                if "/company/" not in val.lower():
                    continue
                val = re.sub(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/", "https://www.linkedin.com/", val, flags=re.I)
            hm[field] = {"value": val}

    # Handle comma-separated social URLs (FB/Twitter/Insta/Blog) in 62-col Col BC
    from common.cpt_extractor import split_social_media_links
    _sp_cdp = split_social_media_links(sm)
    if "twitterHandle" not in hm and _sp_cdp.get("twitter"):
        hm["twitterHandle"] = {"value": _sp_cdp["twitter"]}
    if "facebookHandle" not in hm and _sp_cdp.get("facebook"):
        hm["facebookHandle"] = {"value": _sp_cdp["facebook"]}
    if "blogUrl" not in hm and _sp_cdp.get("blog"):
        hm["blogUrl"] = {"value": _sp_cdp["blog"]}

    raw_email_str = str(cdp_res.get("email") or "").strip()
    if raw_email_str.upper() not in invalid:
        emails = [e.strip() for e in raw_email_str.split(",") if e.strip() and e.strip() != "-" and _valid_email(e.strip())]
        if emails:
            hm["domainEmailList"] = {"value": {"others": emails}}
    else:
        cd = str(cdp_res.get("contact_details") or "")
        em_m = re.search(r"Email:\s*([^|]+)", cd, re.I)
        if em_m:
            emails = [e.strip() for e in em_m.group(1).split(",") if e.strip() and e.strip() != "-" and _valid_email(e.strip())]
            if emails:
                hm["domainEmailList"] = {"value": {"others": emails}}

    raw_phone_str = str(cdp_res.get("phone") or "").strip()
    if raw_phone_str.upper() not in invalid:
        phones_out = _format_tracxn_phone_list(raw_phone_str)
        if phones_out:
            hm["domainPhoneList"] = {"value": phones_out}
    else:
        cd = str(cdp_res.get("contact_details") or "")
        ph_m = re.search(r"Phone:\s*([^|]+)", cd, re.I)
        if ph_m:
            phones_out = _format_tracxn_phone_list(ph_m.group(1))
            if phones_out:
                hm["domainPhoneList"] = {"value": phones_out}

    from common.sr_integration import is_valid_sd_ld, sanitize_sd_ld_pair
    sd_val, ld_val = sanitize_sd_ld_pair(cdp_res.get("sd"), cdp_res.get("ld"))
    if is_valid_sd_ld(sd_val, ld_val):
        hm["shortDescription"] = {"value": sd_val}
        hm["description"] = {"value": ld_val}

    clean_req_tags = [
        str(t).strip()
        for t in (hashtags or [])
        if str(t).strip() and str(t).strip().lower() not in ("no", "none", "yes", "failed")
    ]

    if dry_run:
        if clean_req_tags:
            hm["keywords"] = {"value": {"HASHTAGS": clean_req_tags}}
        if publish_eligible:
            hm["status"] = {"value": "PUBLISHED"}
        return "DRY_RUN"

    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        close_sess = True
    try:
        # Resolve Tracxn location ID for companyLocation
        addr_val = str(cdp_res.get("address") or "").strip()
        if addr_val and addr_val.upper() not in invalid:
            loc_id = await _resolve_location_id(active_sess, addr_val, write_tok)
            if loc_id:
                hm["companyLocation"] = {"value": [{"id": loc_id}]}

        # Check existing hashtags, publishability, status, and Public stage without clobbering
        existing_tags, current_status, stage = await _fetch_existing_record_meta(
            active_sess, domain, token=write_tok
        )
        if existing_tags is not None:
            if any(t.lower() == "notpublishable" for t in existing_tags):
                return "NOT_PUBLISHABLE"
            if clean_req_tags:
                merged_tags = existing_tags + [t for t in clean_req_tags if t not in existing_tags]
                hm["keywords"] = {"value": {"HASHTAGS": merged_tags}}

        if current_status == "PUBLISHED" and publish_eligible:
            return "ALREADY_PUBLISHED"
        if publish_eligible and current_status != "PUBLISHED":
            hm["status"] = {"value": "PUBLISHED"}

        # Ensure external logo is on Tracxn S3 before PUT when possible
        if "companyLogo" in hm:
            lurl = str(hm["companyLogo"].get("value") or "")
            lurl_low = lurl.lower()
            if lurl and not any(h in lurl_low for h in ("amazonaws.com", "tracxn.com", "cloudfront.net")):
                try:
                    async with active_sess.get(
                        lurl, timeout=aiohttp.ClientTimeout(total=12), allow_redirects=True, ssl=False
                    ) as lr:
                        if lr.status == 200:
                            ctype = str(lr.headers.get("Content-Type") or "image/png").split(";")[0].strip().lower()
                            img_b = await lr.content.read(5 * 1024 * 1024)
                            if img_b and _looks_like_image_bytes(img_b):
                                s3_u = await upload_logo_to_s3_async(img_b, domain, ctype, active_sess, write_tok)
                                if s3_u:
                                    hm["companyLogo"] = {"value": s3_u}
                except Exception:
                    pass

        can_write = await _ensure_not_public(
            active_sess,
            domain,
            str(domain_profile_id).strip(),
            stage=stage,
            token=write_tok,
            stage_fetched=(existing_tags is not None or bool(current_status) or bool(stage)),
        )
        if not can_write:
            return "BLOCKED_PUBLIC"

        headers = {
            "Content-Type": "application/json",
            "accessToken": write_tok,
            "cache-control": "no-cache",
            "X-Request-Source": _XREQ_SRC,
        }
        async with active_sess.put(
            WRITE_EP,
            json=hm,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=30),
            ssl=False,
        ) as resp:
            text = await resp.text()
            try:
                rj = json.loads(text)
            except Exception:
                rj = {}
            if resp.status == 200 or rj.get("message") in (
                "Successfully updated the object",
                "Successfully created the object",
            ) or "Successfully updated" in text or "Successfully created" in text:
                if publish_eligible:
                    await _write_curation_date(active_sess, str(domain_profile_id).strip(), write_tok)
                return "PUBLISHED" if publish_eligible else "UPDATED"

            # Retry without companyLogo if Tracxn rejects un-crawled URL
            if resp.status == 400 and "companyLogo" in hm and "Crawled url" in text:
                hm_retry = {k: v for k, v in hm.items() if k != "companyLogo"}
                async with active_sess.put(
                    WRITE_EP,
                    json=hm_retry,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=30),
                    ssl=False,
                ) as resp2:
                    text2 = await resp2.text()
                    try:
                        rj2 = json.loads(text2)
                    except Exception:
                        rj2 = {}
                    if resp2.status == 200 or rj2.get("message") in (
                        "Successfully updated the object",
                        "Successfully created the object",
                    ) or "Successfully updated" in text2 or "Successfully created" in text2:
                        if publish_eligible:
                            await _write_curation_date(active_sess, str(domain_profile_id).strip(), write_tok)
                        return "PUBLISHED" if publish_eligible else "UPDATED"
                    return f"FAILED: HTTP {resp2.status} {text2[:120]}"

            return f"FAILED: HTTP {resp.status} {text[:120]}"
    except Exception as e:
        return f"FAILED: {str(e)[:120]}"
    finally:
        if close_sess:
            await active_sess.close()


def _clean_list_dedup(items: List[str], limit: int = 5) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        s = str(item or "").strip().rstrip(".,;:")
        if not s or s.lower() in seen:
            continue
        seen.add(s.lower())
        out.append(s)
        if len(out) >= limit:
            break
    return out


_NAME_SEP_RE = re.compile(
    r"\s*(?:–|—|―|\||\bvia\b|•|·|»|«|\bpresenting\b|\bformerly\b|[ ]{2,})\s*.+$",
    re.IGNORECASE,
)
_NAME_TLD_RE = re.compile(
    r"\.(?:com|net|org|io|ai|co|app|dev|tech|"
    r"ru|de|uk|fr|nl|pl|se|no|dk|fi|es|it|pt|be|ch|at|cz|sk|hu|ro|bg|hr|"
    r"gr|tr|ua|by|kz|uz|ge|am|az|md|lt|lv|ee|si|rs|ba|mk|me|al|"
    r"in|cn|jp|kr|sg|hk|tw|my|id|ph|th|vn|pk|bd|lk|np|"
    r"au|nz|za|ng|ke|gh|eg|ma|tn|"
    r"br|mx|ar|cl|pe|ve|ec|bo|py|uy|ca|us|"
    r"info|biz|mobi|name|pro|online|site|website|store|shop|media|news|blog|"
    r"eu|int|gov|edu|mil|ly|me|is|to|fm|am|tv|cc|ws|bz|vc|ms)$",
    re.IGNORECASE,
)
_NAME_PAREN_RE = re.compile(
    r"\s*\((?:p|pvt\.?|pty\.?|private|priv\.?|ltd\.?|limited|llc|inc\.?|corp\.?|co\.?|"
    r"gmbh|ag|bv|nv|sa|sas|sarl|sl|srl|spa|ab|as|oy|ooo|zao|pjsc|ojsc|jsc|"
    r"formerly\s+[^)]+|a\s+[^)]+company|subsidiary\s+of\s+[^)]+)\)",
    re.IGNORECASE,
)
_LEGAL_SUFFIXES = [
    "Private Limited", "Pvt Ltd", "Pvt. Ltd", "Pvt. Ltd.", "(P) Ltd", "(P).Ltd",
    "Pty Limited", "Pty Ltd", "Pty. Ltd",
    "Limited Liability Company", "Limited Liability Partnership",
    "Public Limited Company", "Public Limited",
    "GmbH & Co. KG", "GmbH & Co KG", "GmbH & CoKG",
    "S.A. de C.V.", "S. de R.L. de C.V.", "S.A.P.I. de C.V.",
    "Sp. z o.o.", "Sp z o.o", "& Co.", "& Co", "d.o.o.", "d.o.o", "s.r.o.", "s.r.o",
    "Pvt", "Pty", "Ltd.", "Ltd", "Limited", "LLC", "L.L.C.", "Inc.", "Inc", "Incorporated",
    "Corp.", "Corp", "Corporation", "GmbH", "AG", "B.V.", "BV", "N.V.", "NV",
    "S.A.", "SA", "S.A.S.", "SAS", "SARL", "S.L.", "SL", "S.R.L.", "SRL", "S.p.A.", "SpA",
    "AB", "A/S", "AS", "Oy", "Oyj", "ApS", "K.K.", "KK", "Co., Ltd.", "Co., Ltd", "Co. Ltd.", "Co. Ltd",
    "PLC", "plc", "LP", "LLP", "P.C.", "PC", "OOO", "ZAO", "PJSC", "OJSC", "JSC",
]
_LEGAL_SUFFIX_RE = re.compile(
    r"(?:,?\s+(?:" + "|".join(re.escape(s) for s in sorted(_LEGAL_SUFFIXES, key=len, reverse=True)) + r")\.?)$",
    re.IGNORECASE,
)
_CMS_TITLES = {
    "wordpress", "wix", "squarespace", "webflow", "shopify",
    "ghost", "joomla", "drupal", "weebly", "strikingly",
    "blogger", "tumblr", "medium", "notion", "framer",
    "plesk", "cpanel", "webmail", "apache", "nginx", "iis",
    "cloudflare", "vercel", "netlify", "heroku", "render",
    "godaddy", "namecheap", "hugedomains", "sedo", "dan.com",
    "default", "test", "example", "index", "home", "welcome",
}


def _to_ascii(text: str) -> str:
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _is_garbage_title(t: str) -> bool:
    if not t or len(t.strip()) < 2:
        return True
    tl = t.strip().lower()
    if tl in _CMS_TITLES:
        return True
    special = sum(1 for c in t if c in r"\[]{}#^|<>")
    if special / max(len(t), 1) > 0.15:
        return True
    tagline_words = {
        "solution", "solutions", "all-in-one", "welcome",
        "home page", "homepage", "official site", "we are",
        "the best", "your ", "our ",
        "plesk", "cpanel", "coming soon", "under construction",
        "just a moment", "access denied", "403 forbidden", "404 not found",
        "page not found", "domain for sale", "parked domain",
    }
    if any(w in tl for w in tagline_words):
        return True
    if len(t.split()) > 14:
        return True
    return False


def rule_clean_company_name(name: str, domain: str = "") -> str:
    """Rule-based company name cleaner with CMS/hosting/tagline rejection."""
    s = (name or "").strip()
    if not s or s.lower() in ("null", "none", "n/a", "na", "-", VAL_NOT_FOUND.lower(), VAL_MISMATCH.lower()):
        return ""
    if " | " in s or " - " in s or " — " in s or " – " in s or ": " in s:
        for sep in (" | ", " - ", " — ", " – ", ": "):
            if sep in s:
                left = s.split(sep, 1)[0].strip()
                if len(left) >= 2:
                    s = left
                    break
    if _is_garbage_title(s):
        return ""
    s = _NAME_SEP_RE.sub("", s).strip()
    s = _NAME_PAREN_RE.sub("", s).strip()
    for _ in range(4):
        nxt = _LEGAL_SUFFIX_RE.sub("", s).strip(" ,.-")
        if nxt == s:
            break
        s = nxt
    s = _NAME_TLD_RE.sub("", s).strip(" ,.-")
    s = re.sub(r"\s{2,}", " ", s).strip(" ,.-|:")
    cleaned = _to_ascii(s)
    return cleaned if (cleaned and not _is_garbage_title(cleaned)) else ""


def clean_company_name(name: str, domain: str = "") -> str:
    """Normalizes company name by rejecting hosting/CMS garbage and stripping suffixes."""
    s = str(name or "").strip()
    if not s or s in (VAL_NOT_FOUND, VAL_MISMATCH):
        return s
    cleaned = rule_clean_company_name(s, domain=domain)
    return cleaned or VAL_NOT_FOUND


def _valid_email(email: str) -> bool:
    e = str(email or "").strip().lower()
    if not e or "@" not in e or len(e) > 100:
        return False
    if "[email" in e or e.startswith("[") or "protected]" in e or "emailprotected" in e:
        return False
    if e.endswith(_IGNORED_EMAIL_EXTS):
        return False
    dom_part = e.split("@", 1)[1]
    if "." not in dom_part:
        return False
    if any(bad in dom_part for bad in _IGNORED_EMAIL_DOMAINS):
        return False
    return True


def _infer_calling_code(domain: str = "", address: str = "") -> str:
    addr_low = str(address or "").lower()
    for kw, cc in _COUNTRY_CALLING_CODES:
        if re.search(rf"\b{re.escape(kw)}\b", addr_low):
            return cc
    dom_low = str(domain or "").strip().lower()
    for tld in sorted(_TLD_CALLING_CODES, key=len, reverse=True):
        if dom_low.endswith(tld):
            return _TLD_CALLING_CODES[tld]
    return ""


def normalize_phone_e164(raw_phone: str, domain: str = "", address: str = "") -> str:
    """
    Normalize phone number(s) into compact E.164 format starting with '+' + country code +
    subscriber digits with NO spaces/dashes/parentheses (e.g. '+919811618476').
    """
    raw = str(raw_phone or "").strip().lstrip("'")
    if not raw or raw.lower() in ("null", "none", "n/a", "na", "-", VAL_NOT_FOUND.lower(), VAL_MISMATCH.lower()):
        return ""

    inferred_cc = _infer_calling_code(domain, address)
    cleaned_list: List[str] = []
    seen = set()

    for part in re.split(r"[,;/|\n]+", raw):
        token = part.strip()
        if not token:
            continue
        had_plus = token.startswith("+") or token.startswith("00")
        if token.startswith("00"):
            token = "+" + token[2:]
        digits = re.sub(r"\D", "", token)
        if not (7 <= len(digits) <= 15):
            continue

        if had_plus:
            if digits.startswith("910") and len(digits) == 13:
                digits = "91" + digits[3:]
            formatted = f"+{digits}"
        else:
            if len(digits) == 11 and digits.startswith("0"):
                sub = digits[1:]
                cc = inferred_cc or ("91" if sub[0] in "6789" else "1")
                formatted = f"+{cc}{sub}"
            elif len(digits) == 10:
                if inferred_cc:
                    formatted = f"+{inferred_cc}{digits}"
                elif digits[0] in "6789":
                    formatted = f"+91{digits}"
                else:
                    formatted = f"+1{digits}"
            elif len(digits) == 12 and digits.startswith("91"):
                formatted = f"+{digits}"
            elif len(digits) == 11 and digits.startswith("1"):
                formatted = f"+{digits}"
            elif inferred_cc and digits.startswith(inferred_cc) and 9 <= len(digits) <= 15:
                formatted = f"+{digits}"
            elif inferred_cc and 8 <= len(digits) <= 10:
                formatted = f"+{inferred_cc}{digits}"
            else:
                formatted = f"+{digits}"

        if 9 <= len(formatted) <= 16 and formatted not in seen:
            seen.add(formatted)
            cleaned_list.append(formatted)

    return ", ".join(cleaned_list[:2])


def normalize_logo_url(raw_url: str, domain: str = "") -> str:
    """Resolve relative logo URLs and unwrap Next.js '/_next/image?url=...' proxies."""
    u = str(raw_url or "").strip().strip("'\"")
    if not u:
        return ""
    low = u.lower()
    if low.startswith(("data:", "blob:", "javascript:")) or "static.licdn.com" in low:
        return ""

    if "/_next/image" in low:
        try:
            parsed_proxy = urlparse(u)
            qs = parse_qs(parsed_proxy.query)
            inner = unquote((qs.get("url") or [""])[0]).strip()
            if inner:
                u = inner
                low = u.lower()
            else:
                return ""
        except Exception:
            return ""

    if low.startswith(("data:", "blob:", "javascript:")) or "static.licdn.com" in low:
        return ""

    if u.startswith("//"):
        u = f"https:{u}"
    elif not u.lower().startswith(("http://", "https://")):
        dom = re.sub(r"^https?://", "", str(domain or "").strip()).split("/")[0].strip()
        if not dom:
            return ""
        u = urljoin(f"https://{dom}/", u)

    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return ""
    if "/_next/image" in parsed.path.lower() or "static.licdn.com" in parsed.netloc.lower():
        return ""
    return u


def _looks_like_image_bytes(buf: bytes) -> bool:
    if not buf:
        return False
    b = buf.lstrip()[:64]
    low = b.lower()
    return (
        buf.startswith(b"\x89PNG\r\n\x1a\n")
        or buf.startswith(b"\xff\xd8\xff")
        or buf.startswith((b"GIF87a", b"GIF89a"))
        or (buf.startswith(b"RIFF") and b"WEBP" in buf[:16])
        or buf.startswith(b"\x00\x00\x01\x00")
        or low.startswith(b"<svg")
        or b"<svg" in low
    )


async def _verify_logo_reachable(session: Optional[aiohttp.ClientSession], url: str) -> bool:
    """Verify via HTTP that `url` returns status 200 and actual image content."""
    if not url or not url.lower().startswith(("http://", "https://")):
        return False
    if session is None or not hasattr(session, "get"):
        return True
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*;q=0.8"}
    try:
        async with session.get(
            url, headers=headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10), ssl=False
        ) as resp:
            if resp.status not in (200, 206):
                return False
            ctype = str(getattr(resp, "headers", {}).get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                return False
            if ctype.startswith("image/"):
                return True
            content_obj = getattr(resp, "content", None)
            if content_obj is not None and hasattr(content_obj, "read"):
                chunk = await content_obj.read(256)
                return _looks_like_image_bytes(chunk)
            if hasattr(resp, "read"):
                chunk = await resp.read()
                return _looks_like_image_bytes(chunk[:256]) if chunk else False
            return True
    except Exception:
        return False


def _format_jsonld_address(addr_obj: Any) -> str:
    if isinstance(addr_obj, str):
        return addr_obj.strip()
    if isinstance(addr_obj, list) and addr_obj:
        return _format_jsonld_address(addr_obj[0])
    if isinstance(addr_obj, dict):
        parts = [
            str(addr_obj.get(k) or "").strip()
            for k in ("streetAddress", "addressLocality", "addressRegion", "addressCountry")
        ]
        cleaned = [p for p in parts if p]
        return ", ".join(cleaned)
    return ""


def normalize_address(addr: str) -> str:
    """Normalizes headquarters/address string."""
    s = " ".join(str(addr or "").split()).strip(" ,;|")
    return s if s else VAL_NOT_FOUND


def _has_ignored_social_segment(url: str) -> bool:
    """Checks exact URL path segments against _IGNORED_SOCIAL_HANDLES so /paypal, /tracxn, /postman are NOT dropped."""
    try:
        segs = [s.strip().lower() for s in (urlparse(url).path or "").split("/") if s.strip()]
    except Exception:
        segs = []
    return any(seg in _IGNORED_SOCIAL_HANDLES for seg in segs)


def extract_social_and_contact_from_raw(
    raw_data: str, domain: str = "", address: str = ""
) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """Extracts Social Media URLs and Contact Details (valid emails, E.164 phones) from raw_data."""
    text = str(raw_data or "")
    socials: Dict[str, str] = {}
    for label, rx in _SOCIAL_PATTERNS.items():
        matches = _clean_list_dedup(rx.findall(text), limit=2)
        if matches:
            cand = matches[0].split("?")[0].rstrip("/")
            if not _has_ignored_social_segment(cand):
                socials[label] = cand

    raw_emails = _EMAIL_RE.findall(text)
    filtered_emails = [e for e in raw_emails if _valid_email(e)]
    emails = _clean_list_dedup(filtered_emails, limit=3)

    raw_phones = _PHONE_RE.findall(text)
    normalized_phones: List[str] = []
    for p in raw_phones:
        np = normalize_phone_e164(p.strip(), domain=domain, address=address)
        if np:
            normalized_phones.extend([x.strip() for x in np.split(",") if x.strip()])
    phones = _clean_list_dedup(normalized_phones, limit=3)

    return socials, {"emails": emails, "phones": phones}


def extract_html_signals(raw_html: str, domain: str = "", address: str = "") -> Dict[str, Any]:
    """Extracts clean company name, FY, address, logo, social hrefs, and mailto:/tel: from raw HTML."""
    if not raw_html:
        return {}
    dom_root = extract_registrable_domain(domain) or domain
    base_url = f"https://{dom_root}" if dom_root else ""
    soup = BeautifulSoup(raw_html, _BS4_PARSER)

    company_name = ""
    fy = ""
    found_addr = address
    logo = ""

    og_site = soup.find("meta", attrs={"property": re.compile(r"^og:site_name$", re.I)})
    if og_site and og_site.get("content"):
        company_name = rule_clean_company_name(str(og_site["content"]).strip(), domain=dom_root)

    if not company_name and soup.title and soup.title.string:
        company_name = rule_clean_company_name(str(soup.title.string).strip(), domain=dom_root)

    # JSON-LD Organization / LocalBusiness metadata
    for sc in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        raw_js = (sc.string or sc.get_text() or "").strip()
        if not raw_js:
            continue
        try:
            obj = json.loads(raw_js)
        except Exception:
            continue
        nodes = obj if isinstance(obj, list) else (obj.get("@graph") if isinstance(obj, dict) and isinstance(obj.get("@graph"), list) else [obj])
        for node in nodes:
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("@type") or "").lower()
            if any(t in ntype for t in ("organization", "localbusiness", "corporation")):
                if not company_name and node.get("name"):
                    company_name = rule_clean_company_name(str(node["name"]), domain=dom_root)
                if not fy and node.get("foundingDate"):
                    fy = _clean_fy(node["foundingDate"])
                if not found_addr and node.get("address"):
                    found_addr = _format_jsonld_address(node["address"])
                if not logo and node.get("logo"):
                    lg = node["logo"].get("url") if isinstance(node["logo"], dict) else node["logo"]
                    if lg:
                        logo = normalize_logo_url(str(lg), domain=dom_root)

    for attrs in (
        {"property": re.compile(r"^og:image$", re.I)},
        {"name": re.compile(r"^twitter:image$", re.I)},
    ):
        if logo:
            break
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            logo = normalize_logo_url(urljoin(base_url, str(tag["content"]).strip()), domain=dom_root)

    if not logo:
        icon = soup.find("link", rel=lambda r: r and any("icon" in str(x).lower() for x in (r if isinstance(r, list) else [r])))
        if icon and icon.get("href"):
            logo = normalize_logo_url(urljoin(base_url, str(icon["href"]).strip()), domain=dom_root)

    socials: Dict[str, str] = {}
    emails: List[str] = []
    phones: List[str] = []
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        low = href.lower()
        if low.startswith("mailto:"):
            e = href[7:].split("?")[0].strip()
            if _valid_email(e):
                emails.append(e)
        elif low.startswith("tel:"):
            p = href[4:].strip()
            np = normalize_phone_e164(p, domain=dom_root, address=found_addr)
            if np:
                phones.extend([x.strip() for x in np.split(",") if x.strip()])
        else:
            for label, rx in _SOCIAL_PATTERNS.items():
                if label not in socials and rx.search(href):
                    cand = href.split("?")[0].rstrip("/")
                    if not _has_ignored_social_segment(cand):
                        socials[label] = cand

    body_text = soup.get_text(" ", strip=True)
    if not fy:
        m_fy = _FY_RE.search(body_text) or _COPY_RANGE_RE.search(raw_html)
        if m_fy:
            fy = _clean_fy(m_fy.group(1))
    _, raw_contacts = extract_social_and_contact_from_raw(body_text, domain=dom_root, address=found_addr)
    emails = _clean_list_dedup(emails + raw_contacts.get("emails", []), limit=3)
    phones = _clean_list_dedup(phones + raw_contacts.get("phones", []), limit=3)

    return {
        "company_name": company_name,
        "fy": fy,
        "address": found_addr if found_addr != address else "",
        "logo": logo,
        "socials": socials,
        "emails": emails,
        "phones": phones,
    }


def extract_html_contacts_and_meta(raw_html: str = "", cleaned_text: str = "", domain: str = "") -> Dict[str, str]:
    """Consolidated single-dict HTML + text signal extractor matching OR-Engine cpt_extractor."""
    sig = extract_html_signals(raw_html, domain=domain) if raw_html else {}
    raw_socials, raw_contacts = extract_social_and_contact_from_raw(
        cleaned_text or "", domain=domain, address=sig.get("address", "")
    )
    socials = dict(sig.get("socials") or {})
    for k, v in raw_socials.items():
        socials.setdefault(k, v)
    emails = _clean_list_dedup((sig.get("emails") or []) + (raw_contacts.get("emails") or []), limit=3)
    phones = _clean_list_dedup((sig.get("phones") or []) + (raw_contacts.get("phones") or []), limit=3)
    fy = sig.get("fy", "")
    if not fy and cleaned_text:
        m_fy = _FY_RE.search(cleaned_text) or _COPY_RANGE_RE.search(cleaned_text)
        if m_fy:
            fy = _clean_fy(m_fy.group(1))
    social_parts = [v for k, v in socials.items() if k != "LinkedIn" and v]
    return {
        "company_name": sig.get("company_name", ""),
        "fy": fy,
        "logo": sig.get("logo", ""),
        "address": sig.get("address", ""),
        "linkedin": socials.get("LinkedIn", ""),
        "social_media": ", ".join(social_parts),
        "email": ", ".join(emails),
        "phone": ", ".join(phones),
    }


def extract_about_contact_urls(raw_html: str, domain: str, limit: int = 3) -> List[str]:
    """Extract same-domain /about and /contact subpage links from raw HTML."""
    dom_norm = _norm_domain(domain)
    if not raw_html or not dom_norm:
        return []
    base = f"https://{dom_norm}"
    found: List[str] = []
    seen = set()
    keywords = ("contact", "about", "company", "team", "imprint", "legal")
    for m in re.finditer(r'href\s*=\s*["\']([^"\'#]+)["\']', raw_html, re.IGNORECASE):
        href = m.group(1).strip()
        if not href or href.lower().startswith(("mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(base + "/", href)
        parsed = urlparse(full)
        host = (parsed.netloc or "").lower()
        if dom_norm not in host:
            continue
        path_low = (parsed.path or "").lower()
        if any(kw in path_low for kw in keywords) and full not in seen:
            seen.add(full)
            found.append(full)
            if len(found) >= limit:
                break
    return found


async def fetch_about_contact_subpages_async(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    raw_html: str,
    limit: int = 3,
) -> Tuple[Dict[str, str], str]:
    """Fetch internal /about & /contact subpages to enrich missing FY, email, phone, address, and socials."""
    from common.local_cache import is_pre_cutoff_window, is_5am_ist_cutoff
    if is_pre_cutoff_window() or is_5am_ist_cutoff():
        return {}, ""
    if session is None or not raw_html:
        return {}, ""
    urls = extract_about_contact_urls(raw_html, domain, limit=limit)
    if not urls:
        return {}, ""

    async def _get_one(u: str) -> Tuple[Optional[Dict[str, str]], str]:
        try:
            async with session.get(
                u,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=aiohttp.ClientTimeout(total=10),
                allow_redirects=True,
                ssl=False,
            ) as resp:
                if resp.status != 200:
                    return None, ""
                raw_b = await resp.content.read(524_288)
                sub_html = raw_b.decode("utf-8", errors="replace") if raw_b else ""
                if not sub_html:
                    return None, ""
                def _parse_cdp_sub(h: str) -> Tuple[Dict[str, str], str]:
                    sub_txt = BeautifulSoup(h, _BS4_PARSER).get_text(" ", strip=True)
                    return extract_html_contacts_and_meta(h, sub_txt, domain=domain), sub_txt[:3000]
                return await asyncio.to_thread(_parse_cdp_sub, sub_html)
        except Exception:
            return None, ""

    results = await asyncio.gather(*[_get_one(u) for u in urls], return_exceptions=True)
    merged: Dict[str, str] = {}
    snippets: List[str] = []
    for res in results:
        if isinstance(res, tuple):
            meta, txt = res
            if isinstance(meta, dict):
                for k, v in meta.items():
                    if v and not merged.get(k):
                        merged[k] = v
            if txt:
                snippets.append(txt)
    return merged, "\n\n".join(snippets)


def _get_dedicated_nvidia_keys() -> List[str]:
    """Collect NVIDIA_KEY_1..27 (plus fallback NIM_API_KEYS) for dedicated CDP QA verification."""
    env_items = [(k, v.strip()) for k, v in os.environ.items() if k.startswith("NVIDIA_KEY_") and v.strip()]

    def _key_sort(env_name: str) -> int:
        tail = env_name.rsplit("_", 1)[-1]
        return int(tail) if tail.isdigit() else 9999

    keys = [v for _, v in sorted(env_items, key=lambda kv: _key_sort(kv[0]))]
    if not keys:
        keys = [k.strip() for k in os.getenv("NIM_API_KEYS", "").split(",") if k.strip()]
    return keys


_CDP_NIM_SEMS: Dict[int, asyncio.Semaphore] = {}
_CDP_NIM_KEY_COOLDOWN: Dict[str, float] = {}


def _get_cdp_nim_sem() -> asyncio.Semaphore:
    loop_id = id(asyncio.get_running_loop())
    sem = _CDP_NIM_SEMS.get(loop_id)
    if sem is None:
        if len(_CDP_NIM_SEMS) > 32:
            _CDP_NIM_SEMS.clear()
        sem = asyncio.Semaphore(int(os.getenv("CDP_NIM_MAX_CONCURRENCY", "12")))
        _CDP_NIM_SEMS[loop_id] = sem
    return sem


async def _call_dedicated_nvidia_nim(
    session: Optional[aiohttp.ClientSession],
    prompt: str,
    model: Optional[str] = None,
    max_tokens: int = 800,
) -> str:
    """Call NVIDIA NIM using dedicated NVIDIA_KEY_1..27 keys with semaphore + per-key 429 cooldown."""
    from common.local_cache import is_nim_drain_cutoff_window, is_5am_ist_cutoff
    if is_nim_drain_cutoff_window() or is_5am_ist_cutoff():
        return ""
    keys = _get_dedicated_nvidia_keys()
    if not keys or session is None:
        return ""
    model_name = model or os.getenv("NVIDIA_IF_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
    endpoint = os.getenv("NVIDIA_ENDPOINT", "https://integrate.api.nvidia.com/v1/chat/completions")
    start_idx = abs(hash(prompt[:80])) % len(keys)
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }
    sem = _get_cdp_nim_sem()
    for attempt in range(min(4, len(keys))):
        now = time.monotonic()
        chosen_key = None
        for offset in range(len(keys)):
            cand = keys[(start_idx + attempt + offset) % len(keys)]
            if _CDP_NIM_KEY_COOLDOWN.get(cand, 0.0) <= now:
                chosen_key = cand
                break
        key = chosen_key or keys[(start_idx + attempt) % len(keys)]
        try:
            async with sem:
                async with session.post(
                    endpoint,
                    json=payload,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    timeout=aiohttp.ClientTimeout(total=45),
                    ssl=False,
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        choices = (data or {}).get("choices") or []
                        if choices:
                            msg = (choices[0].get("message") or {})
                            content = str(msg.get("content") or "").strip()
                            if content:
                                return content
                    if resp.status == 429:
                        _CDP_NIM_KEY_COOLDOWN[key] = time.monotonic() + 15.0
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    if resp.status in (500, 502, 503, 504):
                        _CDP_NIM_KEY_COOLDOWN[key] = time.monotonic() + 5.0
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
        except Exception:
            await asyncio.sleep(0.4)
    return ""


async def verify_and_correct_cdp_with_nim_async(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    cdp_res: Dict[str, str],
    website_text: str,
    raw_html: str = "",
) -> Dict[str, str]:
    """
    Strict LLM verification gate using free NVIDIA NIM (`NVIDIA_KEY_1..27`).
    Audits extracted Operations CDP fields against scraped HTML/text, enforces formatting
    rules (Brand Name, E.164 phone, direct Logo URL, Title Case location, valid email),
    and returns normalized dict preserving Operations `VAL_NOT_FOUND` / `social_media` /
    `contact_details` schema.
    """
    if not _get_dedicated_nvidia_keys():
        return cdp_res

    def _present(val: str) -> str:
        s = str(val or "").strip()
        return "" if s.upper() in ("", VAL_NOT_FOUND, VAL_MISMATCH) else s

    sm_str = _present(cdp_res.get("social_media", ""))
    li_match = re.search(r"LinkedIn:\s*(\S+)", sm_str, re.I)
    li_cur = li_match.group(1).strip() if li_match else ""
    other_socials = []
    for lbl in ("Twitter", "Facebook", "Instagram", "Blog"):
        m = re.search(rf"{lbl}:\s*(\S+)", sm_str, re.I)
        if m:
            other_socials.append(m.group(1).strip())

    cd_str = _present(cdp_res.get("contact_details", ""))
    em_m = re.search(r"Email:\s*([^|]+)", cd_str, re.I)
    ph_m = re.search(r"Phone:\s*([^|]+)", cd_str, re.I)

    compact_in = {
        "company_name": _present(cdp_res.get("company_name", "")),
        "fy": _present(cdp_res.get("fy", "")),
        "logo": _present(cdp_res.get("logo", "")),
        "address": _present(cdp_res.get("address", "")),
        "linkedin": li_cur,
        "social_media": ", ".join(other_socials),
        "email": em_m.group(1).strip() if em_m else "",
        "phone": ph_m.group(1).strip() if ph_m else "",
    }
    prompt = (
        f"You are a strict Company Data Points QA Auditor for domain `{domain}`.\n"
        "Verify the EXTRACTED DATA below against the SCRAPED WEBSITE HTML/CONTENT and strict formatting rules.\n"
        "If a field is correct and properly formatted, keep it. If it is wrong, belongs to a different company/CMS, "
        "or is poorly formatted, return the corrected value. If it cannot be verified, return \"\".\n\n"
        "STRICT RULES:\n"
        "1. company_name: Primary brand name ONLY. English, Title Case, 1-4 words. NO legal suffixes (Inc, Ltd, LLC, Pvt Ltd, GmbH, Corp), NO taglines, NO CMS names (WordPress, Wix, Shopify).\n"
        "2. fy: 4-digit founding year (1700..current year). NEVER a copyright year or future year.\n"
        f"3. address: {_LOCATION_FORMAT_RULES}\n"
        "4. linkedin: Must be a valid `https://www.linkedin.com/company/...` URL for this company, else \"\".\n"
        "5. social_media: Comma-separated valid social profile URLs for this company (Facebook, X/Twitter, Instagram, YouTube, TikTok). NO share/intent links.\n"
        "6. email: Valid company contact email (NO example.com, sentry.io, wixpress.com, [email protected], or image filenames).\n"
        "7. phone: MUST start with the appropriate country calling code ('+') followed immediately by digits with NO spaces, dashes, or parentheses (e.g., +919811618476, +14158889999). Infer country code from address/domain if missing; return \"\" if invalid.\n"
        "8. logo: Verify that the image URL is complete, directly reachable as an image over HTTP/HTTPS (e.g. https://domain.com/logo-512.png). NEVER keep relative paths (/logo.png), Next.js proxy URLs (/_next/image?...), or generic LinkedIn icons (static.licdn.com); resolve to the direct image URL on the domain or return \"\".\n\n"
        f"EXTRACTED DATA:\n{json.dumps(compact_in, ensure_ascii=False)}\n\n"
        f"SCRAPED RAW HTML EXCERPT:\n{(raw_html or '')[:3500]}\n\n"
        f"SCRAPED CLEANED CONTENT:\n{(website_text or '')[:3500]}\n\n"
        "Return ONLY a strict JSON object with all 8 keys: "
        '{"company_name","fy","logo","address","linkedin","social_media","email","phone"}.'
    )
    raw = await _call_dedicated_nvidia_nim(session, prompt, max_tokens=600)
    if not raw:
        return cdp_res
    try:
        m_json = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m_json:
            return cdp_res
        verified = json.loads(m_json.group(0))
        if not isinstance(verified, dict):
            return cdp_res
        for k in compact_in:
            if k in verified and verified[k] is not None:
                v = str(verified[k]).strip()
                if v.lower() in ("null", "none", "n/a", "na", "-"):
                    v = ""
                compact_in[k] = v

        cn_v = rule_clean_company_name(compact_in["company_name"], domain=domain) if compact_in["company_name"] else ""
        fy_v = _clean_fy(compact_in["fy"]) if compact_in["fy"] else ""
        logo_v = normalize_logo_url(compact_in["logo"], domain=domain) if compact_in["logo"] else ""
        addr_v = normalize_address(compact_in["address"]) if compact_in["address"] else ""
        if addr_v == VAL_NOT_FOUND:
            addr_v = ""
        phone_v = normalize_phone_e164(compact_in["phone"], domain=domain, address=addr_v) if compact_in["phone"] else ""
        emails_v = _clean_list_dedup([e.strip() for e in compact_in["email"].split(",") if _valid_email(e)], limit=3)

        socials_dict: Dict[str, str] = {}
        li_v = compact_in["linkedin"].split("?")[0].rstrip("/")
        if li_v and "/company/" in li_v.lower():
            socials_dict["LinkedIn"] = li_v
        sm_raw = compact_in["social_media"]
        for item in re.split(r"[\s,|]+", sm_raw):
            u = item.strip()
            if not u.lower().startswith("http"):
                continue
            for label, rx in _SOCIAL_PATTERNS.items():
                if label != "LinkedIn" and label not in socials_dict and rx.search(u):
                    cand = u.split("?")[0].rstrip("/")
                    if not any(f"/{bad}" in cand.lower() for bad in _IGNORED_SOCIAL_HANDLES):
                        socials_dict[label] = cand

        out = dict(cdp_res)
        if cdp_res.get("company_name") != VAL_MISMATCH:
            out["company_name"] = cn_v or VAL_NOT_FOUND
        out["fy"] = fy_v or VAL_NOT_FOUND
        out["logo"] = logo_v or VAL_NOT_FOUND
        out["address"] = addr_v or VAL_NOT_FOUND
        out["social_media"] = format_social_media(socials_dict)
        out["contact_details"] = format_contact_details({
            "emails": emails_v,
            "phones": [p.strip() for p in phone_v.split(",") if p.strip()],
        })
        return out
    except Exception:
        return cdp_res


async def query_smcp_api_async(
    domain: str,
    session: Optional[aiohttp.ClientSession],
    tracxn_token: str = "",
) -> Dict[str, str]:
    """Queries Tracxn socialmediainternal Read API as fallback when local SMCP SQLite misses."""
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom or not session or not tracxn_token:
        return {}
    variants = [
        f"{p}{w}{clean_dom}{s}"
        for p in ("https://", "http://")
        for w in ("", "www.")
        for s in ("", "/")
    ]
    payload = {
        "dataset": "search",
        "filter": {"website": variants},
        "sortField": [{"sortField": "createdDate", "order": "DESC"}],
        "from": 0,
        "size": 10,
    }
    headers = {
        "accessToken": tracxn_token,
        "Content-Type": "application/json",
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | CDP SMCP Fallback | Discovery-Engine",
    }
    try:
        async with session.post(
            "https://platform.tracxn.com/api/4.0/socialmediainternal",
            json=payload,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return {}
            body = await resp.json()
        for item in body.get("result", []):
            w_root = extract_registrable_domain(item.get("website") or "")
            if w_root and w_root == clean_dom:
                fy = str(item.get("foundedYear") or "").strip()
                return {
                    "linkedin": str(item.get("linkedInUrl") or "").strip(),
                    "company_name": str(item.get("companyName") or "").strip(),
                    "address": str(item.get("headquarters") or "").strip(),
                    "fy": fy if _YEAR_RE.fullmatch(fy) else "",
                    "logo": str(item.get("logo") or "").strip(),
                }
    except Exception as e:
        logger.debug(f"SMCP Read API fallback failed for {domain}: {e}")
    return {}


async def query_companyenrich_async(
    domain: str,
    session: Optional[aiohttp.ClientSession],
    api_key: Optional[str] = None,
) -> Dict[str, str]:
    """Queries CompanyEnrich API for Company Name, FY, Address, Logo, and LinkedIn."""
    key = (api_key or os.getenv("COMPANYENRICH_API_KEY", "")).strip()
    clean_dom = extract_registrable_domain(domain)
    if not key or not clean_dom or not session:
        return {}
    from common.external_api_tracker import (
        is_credit_exhausted_response,
        is_provider_circuit_open,
        record_external_api_call,
        reset_provider_circuit,
        trip_provider_circuit,
    )
    if is_provider_circuit_open("enrichment"):
        return {}
    try:
        async with session.get(
            f"https://api.companyenrich.com/companies/enrich?domain={clean_dom}",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                err_body = ""
                if resp.status != 404:
                    try:
                        err_body = (await resp.text())[:300]
                    except Exception:
                        pass
                record_external_api_call("enrichment", outcome="miss" if resp.status == 404 else "error")
                if is_credit_exhausted_response("enrichment", resp.status, err_body):
                    trip_provider_circuit("enrichment", reason=f"HTTP {resp.status}: {err_body[:120]}")
                return {}
            reset_provider_circuit("enrichment")
            data = await resp.json()
        loc = data.get("location") or {}
        addr_parts = [loc.get("city") or "", loc.get("state") or "", loc.get("country") or ""]
        addr = ", ".join(p for p in addr_parts if p)
        fy = str(data.get("founded_year") or "").strip()
        socials = data.get("socials") or {}
        res = {
            "company_name": str(data.get("name") or "").strip(),
            "fy": fy if _YEAR_RE.fullmatch(fy) else "",
            "address": addr,
            "logo": str(data.get("logo_url") or "").strip(),
            "linkedin": str(socials.get("linkedin_url") or "").strip(),
        }
        record_external_api_call("enrichment", outcome="hit" if any(res.values()) else "miss")
        return res
    except Exception as e:
        record_external_api_call("enrichment", outcome="error")
        logger.debug(f"CompanyEnrich lookup failed for {domain}: {e}")
        return {}


async def search_linkedin_url_async(
    domain: str,
    session: Optional[aiohttp.ClientSession],
    serper_key: Optional[str] = None,
) -> str:
    """Searches Serper (if key set) or DuckDuckGo HTML for site:linkedin.com/company "<domain>"."""
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom or not session:
        return ""
    s_key = (serper_key or os.getenv("SERPER_API_KEY", "")).strip()
    query = f'site:linkedin.com/company "{clean_dom}"'
    try:
        if s_key:
            from common.external_api_tracker import (
                is_credit_exhausted_response,
                is_provider_circuit_open,
                record_external_api_call,
                reset_provider_circuit,
                trip_provider_circuit,
            )
            if not is_provider_circuit_open("serper"):
                try:
                    async with session.post(
                        "https://google.serper.dev/search",
                        json={"q": query, "num": 5},
                        headers={"X-API-KEY": s_key, "Content-Type": "application/json"},
                        timeout=aiohttp.ClientTimeout(total=12),
                    ) as resp:
                        if resp.status == 200:
                            reset_provider_circuit("serper")
                            data = await resp.json()
                            for item in data.get("organic", []):
                                link = str(item.get("link") or "")
                                if "linkedin.com/company/" in link.lower():
                                    record_external_api_call("serper", outcome="hit")
                                    return link.split("?")[0]
                            # Clean Serper HTTP 200 miss: do NOT stall 12s falling through to DDG HTML
                            record_external_api_call("serper", outcome="miss")
                            return ""
                        err_body = ""
                        try:
                            err_body = (await resp.text())[:300]
                        except Exception:
                            pass
                        record_external_api_call("serper", outcome="error")
                        if is_credit_exhausted_response("serper", resp.status, err_body):
                            trip_provider_circuit("serper", reason=f"HTTP {resp.status}: {err_body[:120]}")
                            return ""
                except Exception as se:
                    record_external_api_call("serper", outcome="error")
                    raise se
            else:
                return ""
        async with session.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=aiohttp.ClientTimeout(total=12),
        ) as resp:
            if resp.status == 200:
                html = await resp.text()
                m = _SOCIAL_PATTERNS["LinkedIn"].search(html)
                if m:
                    return m.group(0)
    except Exception as e:
        logger.debug(f"LinkedIn search failed for {domain}: {e}")
    return ""


async def upload_logo_to_s3_async(
    img_bytes: bytes,
    domain: str,
    mime_type: str,
    session: aiohttp.ClientSession,
    tracxn_token: str,
) -> str:
    """Uploads validated logo bytes to Tracxn S3 via multipart upload and returns s3Url."""
    if not img_bytes or not tracxn_token or not session:
        return ""
    if not _looks_like_image_bytes(img_bytes):
        return ""
    mt_low = str(mime_type or "").lower()
    if "svg" in mt_low:
        mime, ext = "image/svg+xml", "svg"
    elif "webp" in mt_low:
        mime, ext = "image/webp", "webp"
    elif "jpeg" in mt_low or "jpg" in mt_low:
        mime, ext = "image/jpeg", "jpg"
    else:
        mime, ext = "image/png", "png"
    file_name = f"{re.sub(r'[^a-z0-9_]+', '_', _norm_domain(domain) or 'logo')}_logo.{ext}"
    headers = {
        "Content-Type": "application/json",
        "accessToken": tracxn_token,
        "cache-control": "no-cache",
        "X-Request-Source": _XREQ_SRC,
    }
    try:
        init_payload = {
            "feature": "COMPANY_LOGO_UPLOAD_FEATURE",
            "metadata": {"fileName": file_name, "contentLength": len(img_bytes), "contentType": mime},
            "maxChunkSize": 49 * 1024 * 1024,
            "data": {},
        }
        async with session.post(
            _S3_UPLOAD_URL,
            json=init_payload, headers=headers, timeout=aiohttp.ClientTimeout(total=15), ssl=False,
        ) as resp:
            if resp.status != 200:
                return ""
            init_data = await resp.json()
        upload_id = (init_data or {}).get("uploadId")
        signed_urls = (init_data or {}).get("uploadPartSignedUrls") or []
        if not upload_id or not signed_urls:
            return ""
        uploaded_parts: List[Dict[str, Any]] = []
        for idx_p, part in enumerate(signed_urls, 1):
            if isinstance(part, dict):
                pn = part.get("partNumber", idx_p)
                part_url = part.get("url") or part.get("signedUrl") or ""
                br = part.get("byteRange")
                chunk = img_bytes[br["start"] : br["end"] + 1] if isinstance(br, dict) else img_bytes
            else:
                pn = idx_p
                part_url = str(part)
                chunk = img_bytes
            if not part_url:
                return ""
            async with session.put(part_url, data=chunk, timeout=aiohttp.ClientTimeout(total=25), ssl=False) as put_resp:
                if put_resp.status not in (200, 201, 204):
                    return ""
                etag = put_resp.headers.get("ETag", "").strip('"')
                uploaded_parts.append({"PartNumber": pn, "partNumber": pn, "ETag": etag, "eTag": etag})
        comp_payload = {
            "uploadedParts": uploaded_parts,
            "uploadId": upload_id,
            "key": init_data.get("key", ""),
            "bucket": init_data.get("bucket", ""),
        }
        async with session.post(
            _S3_COMPLETE_URL,
            json=comp_payload, headers=headers, timeout=aiohttp.ClientTimeout(total=15), ssl=False,
        ) as comp_resp:
            if comp_resp.status != 200:
                return ""
            comp_data = await comp_resp.json()
        return str((comp_data or {}).get("s3Url") or "").strip()
    except Exception as e:
        logger.debug(f"Tracxn S3 logo upload failed for {domain}: {e}")
        return ""


async def validate_logo_url_async(
    logo_url: str,
    session: Optional[aiohttp.ClientSession],
    domain: str = "",
    tracxn_token: str = "",
) -> str:
    """Normalizes candidate logo URL, verifies direct HTTP image reachability, and uploads to Tracxn S3 if token provided."""
    if not logo_url or logo_url in (VAL_NOT_FOUND, VAL_MISMATCH):
        return logo_url
    clean_url = normalize_logo_url(logo_url, domain=domain)
    if not clean_url:
        return VAL_NOT_FOUND
    if session is None:
        return clean_url
    try:
        async with session.get(
            clean_url,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*;q=0.8"},
            timeout=aiohttp.ClientTimeout(total=10),
            allow_redirects=True,
            ssl=False,
        ) as resp:
            if resp.status not in (200, 206):
                return VAL_NOT_FOUND
            ctype = str(resp.headers.get("Content-Type", "")).lower()
            if "text/html" in ctype or "application/json" in ctype:
                return VAL_NOT_FOUND
            img_bytes = await resp.content.read(5 * 1024 * 1024)
            if "image/" in ctype or _looks_like_image_bytes(img_bytes[:256] if img_bytes else b""):
                final_u = str(resp.url) or clean_url
                if tracxn_token and img_bytes:
                    s3_url = await upload_logo_to_s3_async(img_bytes, domain, ctype or "image/png", session, tracxn_token)
                    if s3_url:
                        return s3_url
                return final_u
    except Exception:
        pass
    return VAL_NOT_FOUND


class RailwayBatchCoordinator:
    """
    Process-wide shared coordinator for the Railway LinkedIn enrichment Google Sheet.
    Coalesces concurrent worker writes into periodic ws.append_rows() batches and shares
    a single periodic ws.get_all_values() snapshot across all workers instead of per-worker
    120x10s (20-minute) polling loops that trigger Google Sheets 429 quota storms.
    """

    def __init__(
        self,
        sheet_id: str,
        gc: Any,
        flush_interval_sec: Optional[float] = None,
        refresh_interval_sec: Optional[float] = None,
        wait_timeout_sec: Optional[float] = None,
    ):
        self.sheet_id = str(sheet_id).strip()
        self.gc = gc
        self.flush_interval_sec = float(
            flush_interval_sec
            if flush_interval_sec is not None
            else os.getenv("RAILWAY_FLUSH_INTERVAL_SEC", "10")
        )
        self.refresh_interval_sec = float(
            refresh_interval_sec
            if refresh_interval_sec is not None
            else os.getenv("RAILWAY_REFRESH_INTERVAL_SEC", "120")
        )
        self.wait_timeout_sec = float(
            wait_timeout_sec
            if wait_timeout_sec is not None
            else os.getenv("RAILWAY_WAIT_TIMEOUT_SEC", "260")
        )
        self._ws = None
        from collections import OrderedDict
        self._closed_cache: "OrderedDict[str, Dict[str, str]]" = OrderedDict()
        self._closed_cache_max = 50000
        self._known_in_sheet: set = set()
        self._pending_append: Dict[str, Tuple[str, str]] = {}
        self._waiters: Dict[str, List[asyncio.Event]] = {}
        self._loaded_initial = False
        self._load_lock: Optional[asyncio.Lock] = None
        self._bg_task: Optional[asyncio.Task] = None
        self._stopped = False
        self._last_flush = 0.0
        self._last_refresh = 0.0

    def _get_ws(self):
        if self._ws is None:
            sh = self.gc.open_by_key(self.sheet_id)
            self._ws = sh.get_worksheet(0)
        return self._ws

    def _parse_rows(self, rows: List[List[Any]]) -> None:
        for r in rows[1:]:
            r_dom = extract_registrable_domain(r[0] if len(r) > 0 else "")
            r_li = str(r[1] if len(r) > 1 else "").strip().lower()
            if r_dom:
                self._known_in_sheet.add(r_dom)
            if r_li:
                self._known_in_sheet.add(r_li)
            col_c_status = str(r[2] if len(r) > 2 else "").strip().lower()
            if col_c_status != "closed":
                continue

            w_site = str(r[14] if len(r) > 14 else "").strip()
            parsed: Dict[str, str]
            if w_site:
                w_root = extract_registrable_domain(w_site)
                if r_dom and w_root and w_root != r_dom:
                    parsed = {"mismatch": VAL_MISMATCH}
                else:
                    fy_raw = str(r[13] if len(r) > 13 else "").strip()
                    hq_raw = str(r[11] if len(r) > 11 else "").strip()
                    cc_raw = str(r[12] if len(r) > 12 else "").strip().upper()
                    if hq_raw and cc_raw and cc_raw not in hq_raw.upper():
                        hq_raw = f"{hq_raw}, {cc_raw}"
                    parsed = {
                        "company_name": str(r[4] if len(r) > 4 else "").strip(),
                        "address": hq_raw,
                        "fy": fy_raw if _YEAR_RE.fullmatch(fy_raw) else "",
                        "logo": str(r[19] if len(r) > 19 else "").strip(),
                    }
            else:
                fy_raw = str(r[13] if len(r) > 13 else "").strip()
                hq_raw = str(r[11] if len(r) > 11 else "").strip()
                cc_raw = str(r[12] if len(r) > 12 else "").strip().upper()
                if hq_raw and cc_raw and cc_raw not in hq_raw.upper():
                    hq_raw = f"{hq_raw}, {cc_raw}"
                parsed = {
                    "company_name": str(r[4] if len(r) > 4 else "").strip(),
                    "address": hq_raw,
                    "fy": fy_raw if _YEAR_RE.fullmatch(fy_raw) else "",
                    "logo": str(r[19] if len(r) > 19 else "").strip(),
                }

            for key in (r_dom, r_li):
                if key:
                    self._closed_cache[key] = parsed
                    self._closed_cache.move_to_end(key)
                    while len(self._closed_cache) > self._closed_cache_max:
                        self._closed_cache.popitem(last=False)
                    self._pending_append.pop(key, None)
                    for ev in self._waiters.get(key, []):
                        ev.set()

    def _sync_read_all(self) -> List[List[Any]]:
        ws = self._get_ws()
        return ws.get_all_values()

    def _sync_append_batch(self, batch_rows: List[List[str]]) -> None:
        ws = self._get_ws()
        if hasattr(ws, "append_rows"):
            ws.append_rows(batch_rows, value_input_option="RAW")
        else:
            for row in batch_rows:
                ws.append_row(row, value_input_option="RAW")

    async def _refresh_once(self) -> None:
        try:
            rows = await asyncio.to_thread(self._sync_read_all)
            self._parse_rows(rows)
            self._loaded_initial = True
            self._last_refresh = time.monotonic()
        except Exception as e:
            self._ws = None
            logger.debug(f"RailwayBatchCoordinator refresh error ({self.sheet_id}): {e}")

    async def _flush_pending_once(self) -> None:
        if not self._pending_append:
            return
        to_write: List[Tuple[str, str]] = []
        keys_popped: List[str] = []
        for dom_key, (d_val, li_val) in list(self._pending_append.items()):
            li_norm = li_val.strip().lower()
            if dom_key in self._known_in_sheet or (li_norm and li_norm in self._known_in_sheet):
                self._pending_append.pop(dom_key, None)
                continue
            to_write.append((d_val, li_val))
            keys_popped.append(dom_key)
            self._pending_append.pop(dom_key, None)

        if not to_write:
            return

        batch_rows = [[d_val, li_val, "open"] for d_val, li_val in to_write]
        try:
            await asyncio.to_thread(self._sync_append_batch, batch_rows)
            for d_val, li_val in to_write:
                self._known_in_sheet.add(d_val)
                li_norm = li_val.strip().lower()
                if li_norm:
                    self._known_in_sheet.add(li_norm)
            self._last_flush = time.monotonic()
        except Exception as e:
            self._ws = None
            for k, pair in zip(keys_popped, to_write):
                self._pending_append.setdefault(k, pair)
            logger.debug(f"RailwayBatchCoordinator batch append error ({self.sheet_id}): {e}")

    def _ensure_started(self) -> None:
        if self._bg_task is None or self._bg_task.done():
            self._stopped = False
            self._bg_task = asyncio.create_task(self._background_loop())

    async def _background_loop(self) -> None:
        tick = max(0.01, min(self.flush_interval_sec, self.refresh_interval_sec, 1.0))
        while not self._stopped:
            try:
                await asyncio.sleep(tick)
                if self._stopped:
                    break
                now = time.monotonic()
                if self._pending_append and (now - self._last_flush) >= self.flush_interval_sec:
                    await self._flush_pending_once()
                if self._waiters and (now - self._last_refresh) >= self.refresh_interval_sec:
                    await self._refresh_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"RailwayBatchCoordinator loop warning: {e}")

    async def lookup_or_enqueue(self, domain: str, linkedin_url: str) -> Dict[str, str]:
        clean_dom = extract_registrable_domain(domain)
        li_clean = (linkedin_url or "").strip()
        li_norm = li_clean.lower()
        if not clean_dom or not li_clean or "/company/" not in li_norm or self.gc is None or not self.sheet_id:
            return {}

        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        if not self._loaded_initial:
            async with self._load_lock:
                if not self._loaded_initial:
                    await self._refresh_once()

        cached = self._closed_cache.get(clean_dom) or self._closed_cache.get(li_norm)
        if cached is not None:
            return dict(cached)

        if (
            clean_dom not in self._known_in_sheet
            and li_norm not in self._known_in_sheet
            and clean_dom not in self._pending_append
        ):
            self._pending_append[clean_dom] = (clean_dom, li_clean)

        ev = asyncio.Event()
        self._waiters.setdefault(clean_dom, []).append(ev)
        if li_norm and li_norm != clean_dom:
            self._waiters.setdefault(li_norm, []).append(ev)

        self._ensure_started()

        try:
            await asyncio.wait_for(ev.wait(), timeout=self.wait_timeout_sec)
        except asyncio.TimeoutError:
            pass
        finally:
            for k in (clean_dom, li_norm):
                if k and k in self._waiters:
                    try:
                        self._waiters[k].remove(ev)
                    except ValueError:
                        pass
                    if not self._waiters[k]:
                        self._waiters.pop(k, None)

        res = self._closed_cache.get(clean_dom) or self._closed_cache.get(li_norm)
        return dict(res) if res is not None else {}

    async def stop(self) -> None:
        self._stopped = True
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        self._bg_task = None


_RAILWAY_COORDINATORS: Dict[Tuple[str, int], RailwayBatchCoordinator] = {}


def _get_railway_coordinator(sheet_id: str, gc: Any) -> RailwayBatchCoordinator:
    loop = asyncio.get_running_loop()
    key = (str(sheet_id).strip(), id(loop))
    coord = _RAILWAY_COORDINATORS.get(key)
    if coord is None or coord.gc is not gc:
        if coord is not None:
            # Stop old coordinator's background task cleanly before replacing on gc rotation
            coord._stopped = True
            if coord._bg_task and not coord._bg_task.done():
                coord._bg_task.cancel()
        coord = RailwayBatchCoordinator(sheet_id=sheet_id, gc=gc)
        _RAILWAY_COORDINATORS[key] = coord
    return coord


async def fetch_railway_linkedin_data_async(
    domain: str,
    linkedin_url: str,
    gc: Any = None,
    railway_sheet_id: Optional[str] = None,
    poll_interval_sec: float = 10.0,
) -> Dict[str, str]:
    """
    Reads or submits a LinkedIn company URL to the Railway Google Sheet
    through the shared process-wide RailwayBatchCoordinator, coalescing
    reads and batched append_rows writes to prevent Google Sheets 429 storms.
    """
    sheet_id = (railway_sheet_id or get_sheet_id("RAILWAY_SPREADSHEET_ID") or RAILWAY_SPREADSHEET_ID).strip()
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom or not linkedin_url or gc is None or not sheet_id:
        return {}
    if "/company/" not in linkedin_url.lower():
        return {}

    try:
        coord = _get_railway_coordinator(sheet_id, gc)
        return await coord.lookup_or_enqueue(clean_dom, linkedin_url)
    except Exception as e:
        logger.debug(f"Railway LinkedIn lookup failed for {domain}: {e}")
    return {}


def format_social_media(socials: Dict[str, str]) -> str:
    parts = [f"{k}: {v}" for k, v in socials.items() if v and v not in (VAL_NOT_FOUND, VAL_MISMATCH)]
    return " | ".join(parts) if parts else VAL_NOT_FOUND


def format_contact_details(contacts: Dict[str, List[str]]) -> str:
    parts: List[str] = []
    if contacts.get("emails"):
        parts.append("Email: " + ", ".join(contacts["emails"]))
    if contacts.get("phones"):
        parts.append("Phone: " + ", ".join(contacts["phones"]))
    return " | ".join(parts) if parts else VAL_NOT_FOUND


def lookup_smcp_sqlite(domain: str, db_path: str = DEFAULT_SMCP_DB_PATH) -> Dict[str, str]:
    """Free local lookup in smcp_lookup.sqlite3 (`lookup` table, pooled RO conn + indexed seek). Returns dict or {}."""
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom or not db_path or not os.path.exists(db_path):
        return {}
    try:
        from pathlib import Path as _Path
        from common.cpt_extractor import _get_ro_sqlite_conn, _get_smcp_index_flags

        db_file = _Path(db_path)
        conn = _get_ro_sqlite_conn(db_file, row_factory=True)
        if conn is None:
            return {}
        cur = conn.cursor()
        row = None
        for cand in (clean_dom, f"www.{clean_dom}"):
            cur.execute("SELECT * FROM lookup WHERE domain = ? LIMIT 1", (cand,))
            row = cur.fetchone()
            if row:
                break
        if row is None:
            has_rd_idx, _ = _get_smcp_index_flags(db_file, conn)
            if has_rd_idx:
                cur.execute("SELECT * FROM lookup WHERE root_domain = ? LIMIT 1", (clean_dom,))
                row = cur.fetchone()
        if not row:
            return {}
        keys = set(row.keys())
        li_url = str(row["linkedin_url"] if "linkedin_url" in keys else (row["linkedInUrl"] if "linkedInUrl" in keys else "") or "").strip()
        cname = str(row["company_name"] if "company_name" in keys else (row["companyName"] if "companyName" in keys else "") or "").strip()
        hq = str(row["headquarters"] if "headquarters" in keys else "" or "").strip()
        cc = str(row["country_code"] if "country_code" in keys else "" or "").strip()
        if hq and cc and cc.lower() not in hq.lower():
            hq = f"{hq}, {cc}"
        fy = str(row["founded_year"] if "founded_year" in keys else (row["foundedYear"] if "foundedYear" in keys else "") or "").strip()
        logo = str(row["logo_url"] if "logo_url" in keys else (row["logo"] if "logo" in keys else "") or "").strip()
        website = str(row["website"] if "website" in keys else "" or "").strip()
        if website:
            w_root = extract_registrable_domain(website)
            if w_root and w_root != clean_dom:
                return {"mismatch": VAL_MISMATCH}
        return {
            "linkedin": li_url,
            "company_name": cname,
            "address": hq,
            "fy": fy if _YEAR_RE.fullmatch(fy) else "",
            "logo": logo,
        }
    except Exception as e:
        logger.debug(f"SMCP SQLite lookup skipped for {domain}: {e}")
        return {}


async def extract_cdp_with_gemini_async(
    domain: str,
    raw_data: str,
    gemini_fn: Optional[Callable[..., Any]],
    gemini_token: str = "",
    session: Any = None,
) -> Dict[str, str]:
    """Extracts Company Name, FY, Address, Logo URL from already-scraped raw_data using Gemini."""
    if not raw_data or not gemini_fn:
        return {}
    snippet = str(raw_data)[:14000]
    tpl = (_CACHED_CDP_PROMPTS or {}).get("CDP - Website Extraction", "")
    if tpl:
        prompt = tpl.replace("{domain}", str(domain)).replace("{raw_data}", snippet)
    else:
        prompt = (
            f"Extract company profile data points for domain '{domain}' strictly from the website text below.\n"
            "Return ONLY valid JSON with keys:\n"
            '  "company_name": official company name (or "NOT FOUND"),\n'
            '  "fy": 4-digit founded year like "2018" (or "NOT FOUND"),\n'
            '  "address": headquarters city/state/country (or "NOT FOUND"),\n'
            '  "logo": direct logo image URL if present (or "NOT FOUND")\n\n'
            f"Website Text:\n{snippet}"
        )
    try:
        res = await gemini_fn(prompt, gemini_token, session=session)
        raw_out = res.get("output", "") if isinstance(res, dict) else str(res or "")
        m = re.search(r"\{.*\}", raw_out, re.DOTALL)
        if not m:
            return {}
        data = json.loads(m.group(0))
        return {
            "company_name": str(data.get("company_name") or "").strip(),
            "fy": str(data.get("fy") or "").strip(),
            "address": str(data.get("address") or "").strip(),
            "logo": str(data.get("logo") or "").strip(),
        }
    except Exception as e:
        logger.warning(f"CDP Gemini extraction failed for {domain}: {e}")
        return {}


async def run_cdp_for_domain_async(
    domain: str,
    raw_data: str,
    gemini_fn: Optional[Callable[..., Any]] = None,
    gemini_token: str = "",
    session: Any = None,
    existing_row: Optional[List[Any]] = None,
    raw_html: str = "",
    tracxn_token: str = "",
    gc: Any = None,
) -> Dict[str, str]:
    """
    Runs the full CDP (Company Data Points) extraction for a single domain
    using already-scraped raw_data (zero re-scraping) + SMCP local lookup.
    """
    if gc is not None and _CACHED_CDP_PROMPTS is None:
        await asyncio.to_thread(load_cdp_prompts, gc)
    row = existing_row or []
    def _existing(idx: int) -> str:
        return str(row[idx]).strip() if len(row) > idx and str(row[idx]).strip() else ""

    from common.schema_constants import (
        COL_ADDRESS, COL_COMPANY_NAME, COL_EMAIL, COL_FY,
        COL_LINKEDIN, COL_LOGO, COL_PHONE, COL_PUBLISHED_STATUS, COL_SOCIAL_MEDIA,
    )
    company_name = _existing(COL_COMPANY_NAME)
    fy = _existing(COL_FY)
    logo = _existing(COL_LOGO)
    address = _existing(COL_ADDRESS)
    existing_linkedin = _existing(COL_LINKEDIN)
    social_media = _existing(COL_SOCIAL_MEDIA)
    existing_email = _existing(COL_EMAIL)
    existing_phone = _existing(COL_PHONE)
    published_status = _existing(COL_PUBLISHED_STATUS)
    contact_details = ""

    # Tier 1 (Lowest Cost): Parallelize independent SMCP SQLite lookup + HTML signal extraction
    smcp_task = asyncio.to_thread(lookup_smcp_sqlite, domain)
    html_task = asyncio.to_thread(extract_html_signals, raw_html, domain) if raw_html else None
    if html_task is not None:
        smcp, html_sig = await asyncio.gather(smcp_task, html_task)
    else:
        smcp = await smcp_task
        html_sig = {}

    if not smcp and tracxn_token and session is not None:
        smcp = await query_smcp_api_async(domain, session, tracxn_token=tracxn_token)
    if smcp.get("mismatch") == VAL_MISMATCH:
        company_name = company_name or VAL_MISMATCH
    else:
        company_name = company_name or smcp.get("company_name", "")
        fy = fy or smcp.get("fy", "")
        logo = logo or smcp.get("logo", "")
        address = address or smcp.get("address", "")

    socials, contacts = extract_social_and_contact_from_raw(raw_data, domain=domain)
    for k, v in (html_sig.get("socials") or {}).items():
        if k not in socials:
            socials[k] = v
    if smcp.get("linkedin") and "LinkedIn" not in socials:
        socials["LinkedIn"] = smcp["linkedin"]

    # Keep a compact HTML excerpt for NIM QA and release multi-hundred-KB raw_html before long waits
    html_excerpt = raw_html[:12000] if raw_html else ""
    if raw_html and session is not None and (not fy or not address or not contacts["emails"] or not contacts["phones"]):
        sub_meta, sub_txt = await fetch_about_contact_subpages_async(session, domain, raw_html)
    else:
        sub_meta, sub_txt = {}, ""
    raw_html = ""

    if socials.get("LinkedIn") and gc is not None and (not company_name or not fy or not address or not logo):
        rw = await fetch_railway_linkedin_data_async(domain, socials["LinkedIn"], gc=gc)
        if rw.get("mismatch") == VAL_MISMATCH:
            company_name = company_name or VAL_MISMATCH
        else:
            company_name = company_name or rw.get("company_name", "")
            fy = fy or rw.get("fy", "")
            address = address or rw.get("address", "")
            logo = logo or rw.get("logo", "")

    # Tier 2: Website HTML + Subpages (/about, /contact) + Text + Gemini extraction
    company_name = company_name or html_sig.get("company_name", "")
    fy = fy or html_sig.get("fy", "")
    address = address or html_sig.get("address", "")
    logo = logo or html_sig.get("logo", "")
    if html_sig.get("emails"):
        contacts["emails"] = _clean_list_dedup(contacts["emails"] + html_sig["emails"], limit=3)
    if html_sig.get("phones"):
        contacts["phones"] = _clean_list_dedup(contacts["phones"] + html_sig["phones"], limit=3)

    if sub_meta:
        company_name = company_name or sub_meta.get("company_name", "")
        fy = fy or sub_meta.get("fy", "")
        address = address or sub_meta.get("address", "")
        logo = logo or sub_meta.get("logo", "")
        if sub_meta.get("linkedin") and "LinkedIn" not in socials:
            socials["LinkedIn"] = sub_meta["linkedin"]
        if sub_meta.get("email"):
            contacts["emails"] = _clean_list_dedup(
                contacts["emails"] + [e.strip() for e in sub_meta["email"].split(",") if e.strip()],
                limit=3,
            )
        if sub_meta.get("phone"):
            contacts["phones"] = _clean_list_dedup(
                contacts["phones"] + [p.strip() for p in sub_meta["phone"].split(",") if p.strip()],
                limit=3,
            )
    if sub_txt:
        raw_data = f"{raw_data}\n\n{sub_txt}" if raw_data else sub_txt

    if raw_data and (not company_name or not fy or not address or not logo):
        gem = await extract_cdp_with_gemini_async(
            domain, raw_data, gemini_fn, gemini_token=gemini_token, session=session
        )
        if not company_name and gem.get("company_name") and gem["company_name"].upper() != VAL_NOT_FOUND:
            company_name = gem["company_name"]
        if not fy and gem.get("fy") and _YEAR_RE.fullmatch(gem["fy"]):
            fy = gem["fy"]
        if not address and gem.get("address") and gem["address"].upper() != VAL_NOT_FOUND:
            address = gem["address"]
        if not logo and gem.get("logo") and gem["logo"].upper() != VAL_NOT_FOUND:
            logo = gem["logo"]

    # Tier 3 (Higher Cost): Parallel CompanyEnrich + LinkedIn Search when both needed
    need_ce = (not company_name or not fy or not address or not logo or "LinkedIn" not in socials) and session is not None
    need_li_search = ("LinkedIn" not in socials) and session is not None
    if need_ce and need_li_search:
        ce, li_found_early = await asyncio.gather(
            query_companyenrich_async(domain, session),
            search_linkedin_url_async(domain, session),
        )
    elif need_ce:
        ce = await query_companyenrich_async(domain, session)
        li_found_early = ""
    elif need_li_search:
        ce = {}
        li_found_early = await search_linkedin_url_async(domain, session)
    else:
        ce = {}
        li_found_early = ""

    if ce:
        company_name = company_name or ce.get("company_name", "")
        fy = fy or ce.get("fy", "")
        address = address or ce.get("address", "")
        logo = logo or ce.get("logo", "")
        if ce.get("linkedin") and "LinkedIn" not in socials:
            socials["LinkedIn"] = ce["linkedin"]

    if "LinkedIn" not in socials and li_found_early:
        socials["LinkedIn"] = li_found_early
        if gc is not None and (not company_name or not fy or not address or not logo):
            rw = await fetch_railway_linkedin_data_async(domain, li_found_early, gc=gc)
            if rw.get("mismatch") != VAL_MISMATCH:
                company_name = company_name or rw.get("company_name", "")
                fy = fy or rw.get("fy", "")
                address = address or rw.get("address", "")
                logo = logo or rw.get("logo", "")

    # Normalize phones with resolved domain + address context into compact E.164
    if contacts.get("phones"):
        e164_phones: List[str] = []
        for p in contacts["phones"]:
            np = normalize_phone_e164(p, domain=domain, address=address)
            if np:
                e164_phones.extend([x.strip() for x in np.split(",") if x.strip()])
        contacts["phones"] = _clean_list_dedup(e164_phones, limit=3)

    resolved_li = socials.get("LinkedIn") or existing_linkedin or ""
    if resolved_li and "/company/" in resolved_li.lower():
        resolved_li = re.sub(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/", "https://www.linkedin.com/", resolved_li, flags=re.I)

    social_list = [v for k, v in socials.items() if k != "LinkedIn" and v and str(v).strip() not in ("", VAL_NOT_FOUND, VAL_MISMATCH)]
    resolved_social = ", ".join(social_list) or social_media
    resolved_email = ", ".join(contacts.get("emails") or []) or existing_email
    resolved_phone = ", ".join(contacts.get("phones") or []) or existing_phone

    if not social_media or social_media == VAL_NOT_FOUND:
        social_media = format_social_media(socials)
    if not contact_details:
        contact_details = format_contact_details(contacts)

    # 6. Validate candidate logo URL & upload to Tracxn S3 if token provided
    if logo and logo not in (VAL_NOT_FOUND, VAL_MISMATCH):
        logo = normalize_logo_url(logo, domain=domain) or VAL_NOT_FOUND
        if logo not in (VAL_NOT_FOUND, VAL_MISMATCH) and session is not None:
            logo = await validate_logo_url_async(logo, session, domain=domain, tracxn_token=tracxn_token)

    # 7. Post-processing: LLM formatting for Company Name & Address (City, State, Country)
    if gemini_fn is not None and (
        (company_name and company_name not in (VAL_NOT_FOUND, VAL_MISMATCH))
        or (address and address not in (VAL_NOT_FOUND, VAL_MISMATCH))
    ):
        try:
            fmt_tpl = (_CACHED_CDP_PROMPTS or {}).get("CDP - Post-Formatting", "")
            if fmt_tpl:
                fmt_prompt = fmt_tpl.replace("{company_name!r}", repr(company_name)).replace("{address!r}", repr(address))
            else:
                fmt_prompt = (
                    "Format the following company profile fields cleanly and return ONLY valid JSON with keys "
                    '"company_name" and "address":\n'
                    "- company_name: official brand name without legal suffixes (Inc, Ltd, Pvt Ltd, LLC) or taglines.\n"
                    "- address: standardized 'City - State - Country' (expand country codes like IN->India, NG->Nigeria, US->United States, GB->United Kingdom).\n\n"
                    f"Input: company_name={company_name!r}, address={address!r}"
                )
            fmt_res = await gemini_fn(fmt_prompt, gemini_token, session=session)
            fmt_raw = fmt_res.get("output", "") if isinstance(fmt_res, dict) else str(fmt_res or "")
            m = re.search(r"\{.*\}", fmt_raw, re.DOTALL)
            if m:
                fmt_data = json.loads(m.group(0))
                if company_name and company_name not in (VAL_NOT_FOUND, VAL_MISMATCH) and fmt_data.get("company_name"):
                    company_name = str(fmt_data["company_name"]).strip()
                if address and address not in (VAL_NOT_FOUND, VAL_MISMATCH) and fmt_data.get("address"):
                    address = str(fmt_data["address"]).strip()
        except Exception as e:
            logger.debug(f"CDP LLM post-formatting skipped for {domain}: {e}")

    if company_name and company_name not in (VAL_NOT_FOUND, VAL_MISMATCH):
        company_name = clean_company_name(company_name, domain=domain)
    if address and address not in (VAL_NOT_FOUND, VAL_MISMATCH):
        address = normalize_address(address)

    result_cdp = {
        "company_name": company_name or VAL_NOT_FOUND,
        "fy": fy or VAL_NOT_FOUND,
        "logo": logo or VAL_NOT_FOUND,
        "address": address or VAL_NOT_FOUND,
        "linkedin": resolved_li or "",
        "social_media": resolved_social if resolved_social and resolved_social != VAL_NOT_FOUND else "",
        "email": resolved_email or "",
        "phone": resolved_phone or "",
        "contact_details": contact_details or VAL_NOT_FOUND,
        "published_status": published_status,
    }

    # 8. Strict NIM QA Audit & Reformatting (NVIDIA_KEY_1..27) if keys configured
    if session is not None and _get_dedicated_nvidia_keys() and (html_excerpt or raw_data):
        pre_logo = result_cdp["logo"]
        result_cdp = await verify_and_correct_cdp_with_nim_async(
            session, domain, result_cdp, raw_data[:12000], raw_html=html_excerpt
        )
        new_logo = result_cdp["logo"]
        if new_logo not in (VAL_NOT_FOUND, VAL_MISMATCH) and new_logo != pre_logo:
            result_cdp["logo"] = await validate_logo_url_async(
                new_logo, session, domain=domain, tracxn_token=tracxn_token
            )

    return result_cdp
