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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

from common.website_classifier import extract_registrable_domain

logger = logging.getLogger("CDPIntegration")

VAL_NOT_FOUND = "NOT FOUND"
VAL_MISMATCH = "MISMATCH"

DEFAULT_SMCP_DB_PATH = os.getenv(
    "SMCP_LOOKUP_DB",
    str(Path(__file__).resolve().parent.parent / "Temp_Test" / "cpt_pipeline_new" / "smcp_lookup.sqlite3"),
)
RAILWAY_SPREADSHEET_ID = os.getenv(
    "RAILWAY_SPREADSHEET_ID",
    "1JjUuskO6JUDAPace0-58azoGLrMltP1424fEVrAE-zY",
)
CONSOLIDATED_PROMPTS_SHEET_ID = os.getenv(
    "CONSOLIDATED_PROMPTS_SHEET_ID",
    "1gCpcTqwDwSDz7HXBU4u7U5XUhO7LnAJPjKgr4_tZ-_k",
)
_CACHED_CDP_PROMPTS: Optional[Dict[str, str]] = None


def load_cdp_prompts(gc: Any = None, sheet_id: Optional[str] = None) -> Dict[str, str]:
    """Loads CDP prompts from 'Companies Data - Prompts' (with CSV fallback)."""
    global _CACHED_CDP_PROMPTS
    if _CACHED_CDP_PROMPTS is not None:
        return _CACHED_CDP_PROMPTS
    from common.prompt_store import sync_prompts_from_sheet
    rows, _ = sync_prompts_from_sheet(gc, sheet_id=sheet_id)
    parsed: Dict[str, str] = {}
    for r in rows:
        if r.get("tab") == "Companies Data - Prompts" and r.get("process_step"):
            parsed[r["process_step"]] = r.get("prompt", "")
    if parsed:
        _CACHED_CDP_PROMPTS = parsed
    return parsed

_SOCIAL_PATTERNS = {
    "LinkedIn": re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|in|school)/[A-Za-z0-9\-_%]+", re.I),
    "Twitter": re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[A-Za-z0-9_]{2,30}", re.I),
    "Facebook": re.compile(r"https?://(?:www\.)?facebook\.com/[A-Za-z0-9.\-_]{2,60}", re.I),
    "Instagram": re.compile(r"https?://(?:www\.)?instagram\.com/[A-Za-z0-9._]{2,40}", re.I),
    "Blog": re.compile(r"https?://(?:blog\.[A-Za-z0-9.\-]+|(?:www\.)?[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}/blog(?:/[A-Za-z0-9\-_]*)?)", re.I),
}
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}\b")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-.]?)?(?:\(?\d{2,4}\)?[\s\-.]?)\d{3,4}[\s\-.]?\d{3,4}")
_YEAR_RE = re.compile(r"\b(19\d{2}|20[0-2]\d)\b")


def is_cdp_ready_for_publish(
    if_num: str,
    feed_num: str,
    sd: str,
    ld: str,
    pub_funnel_name: str,
    cf_if_status: str,
    if_pf_status: str,
    hashtags_added: str,
    eligible_cpt: str,
    cdp_res: Dict[str, str],
) -> bool:
    """
    Returns True only when all 7 conditions for Published Status == 'READY' hold:
      1. Industry (AN) and Feed (AS) present
      2. Valid SD (AL), LD (AM), and Publishing Funnel (AW)
      3. CF->IF Movement (AZ) == DONE
      4. IF->PF Movement (BA) == DONE
      5. Hashtags Added (BB) non-empty
      6. Eligible for CPT? (BC) == Yes
      7. Company Name (BD) valid AND >= 2 of (FY, Logo, Address) valid
    """
    from common.sr_integration import is_valid_sd_ld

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
    if str(eligible_cpt or "").strip().lower() != "yes":
        return False

    invalid = {"", "-", VAL_NOT_FOUND, VAL_MISMATCH}
    cn = str(cdp_res.get("company_name") or "").strip()
    if cn.upper() in invalid:
        return False
    fy_val = str(cdp_res.get("fy") or "").strip()
    logo_val = str(cdp_res.get("logo") or "").strip()
    addr_val = str(cdp_res.get("address") or "").strip()
    other_valid = sum([
        1 if (fy_val.upper() not in invalid and bool(_YEAR_RE.fullmatch(fy_val))) else 0,
        1 if (logo_val.upper() not in invalid and logo_val.startswith(("http://", "https://"))) else 0,
        1 if (addr_val.upper() not in invalid and len(addr_val) >= 3) else 0,
    ])
    return other_valid >= 2


def classify_manual_team_with_reason(
    col_u: str,
    col_x: str,
    if_num: str,
    feed_num: str,
    sd: str,
    ld: str,
    cdp_res: Dict[str, str],
) -> Tuple[str, str]:
    """
    Returns (team, reason) for Col BK and Col BL on failure:
      - ('Discovery - Manual', <reason>)
      - ('SR - Manual', <reason>)
      - ('CPT - Manual', <reason>)
      - ('', '') (no failure)
    """
    from common.sr_integration import is_valid_sd_ld

    u_up = str(col_u or "").strip().upper()
    x_up = str(col_x or "").strip().upper()
    if_up = str(if_num or "").strip().upper()
    feed_up = str(feed_num or "").strip().upper()

    if u_up == "NOT WORKING":
        return "Discovery - Manual", "Website not working (DNS/HTTP unreachable)"
    if u_up == "PARKED":
        return "Discovery - Manual", "Website parked"
    if u_up == "REDIRECTION":
        return "Discovery - Manual", "Website redirects to external domain"
    if not x_up.startswith("SUCCESS"):
        return "Discovery - Manual", f"Unable to scrape website (Col X: {col_x or 'empty'})"
    if not if_up or if_up in ("ESCALATED", "MARKED_IRRELEVANT", "SNOOZED", "FAILED"):
        return "Discovery - Manual", f"Industry Prediction failure/escalated ({if_num or 'empty'})"
    if not feed_up or feed_up in ("ESCALATED", "FAILED"):
        return "Discovery - Manual", f"Feed Prediction failure/escalated ({feed_num or 'empty'})"

    if not is_valid_sd_ld(sd, ld):
        return "SR - Manual", "SD/LD not generated"

    invalid = {"", "-", VAL_NOT_FOUND, VAL_MISMATCH}
    cn = str(cdp_res.get("company_name") or "").strip().upper()
    missing_fields = [
        label
        for k, label in (
            ("fy", "FY"),
            ("logo", "Logo"),
            ("address", "Address"),
            ("social_media", "Social Media"),
            ("contact_details", "Contact Details"),
        )
        if str(cdp_res.get(k) or "").strip().upper() in invalid
    ]
    found_count = 5 - len(missing_fields)
    if cn in invalid:
        return "CPT - Manual", f"Missing Company Name; missing CDP: {', '.join(missing_fields)}"
    if found_count < 2:
        return "CPT - Manual", f"Only {found_count}/5 secondary CDP fields found; missing: {', '.join(missing_fields)}"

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


async def publish_cdp_to_tracxn_async(
    domain: str,
    domain_profile_id: str,
    cdp_res: Dict[str, str],
    token: str,
    session: Optional[aiohttp.ClientSession] = None,
) -> str:
    """
    Executes the Tracxn Publishing Write API (PUT /data/entities/2.0/domain-profile)
    to publish a company profile with its CDP data points.
    Returns 'PUBLISHED' on success, or an error/status string.
    """
    if not domain_profile_id or not token:
        return "SKIPPED_NO_TOKEN"

    invalid = {"", VAL_NOT_FOUND, VAL_MISMATCH}
    hm: Dict[str, Any] = {
        "id": domain_profile_id,
        "domain": {"value": domain},
        "status": {"value": "PUBLISHED"},
    }
    cn = str(cdp_res.get("company_name") or "").strip()
    if cn.upper() not in invalid:
        hm["companyName"] = {"value": cn}
    fy = str(cdp_res.get("fy") or "").strip()
    if fy.upper() not in invalid:
        hm["foundedYear"] = {"value": fy}
    logo = str(cdp_res.get("logo") or "").strip()
    if logo.upper() not in invalid:
        hm["companyLogo"] = {"value": logo}

    sm = str(cdp_res.get("social_media") or "")
    for label, field in (
        ("LinkedIn", "linkedInHandle"),
        ("Twitter", "twitterHandle"),
        ("Facebook", "facebookHandle"),
        ("Blog", "blogUrl"),
    ):
        m = re.search(rf"{label}:\s*(\S+)", sm, re.I)
        if m:
            val = m.group(1).strip()
            if field == "linkedInHandle" and "/company/" not in val.lower():
                continue
            hm[field] = {"value": val}

    cd = str(cdp_res.get("contact_details") or "")
    em_m = re.search(r"Email:\s*([^|]+)", cd, re.I)
    if em_m:
        emails = [e.strip() for e in em_m.group(1).split(",") if e.strip()]
        if emails:
            hm["domainEmailList"] = {"value": {"others": emails}}
    ph_m = re.search(r"Phone:\s*([^|]+)", cd, re.I)
    if ph_m:
        phones_out = []
        for p in ph_m.group(1).split(","):
            t = p.strip()
            if not t:
                continue
            if "-" in t and len(t.split("-")) >= 2:
                hy = t.split("-")
                num_digits = re.sub(r"\D", "", "-".join(hy[1:]))
                if num_digits:
                    phones_out.append({"countryCode": "+" + hy[0].strip().lstrip("+"), "number": num_digits})
            elif " " in t and len(t.split()) >= 2:
                sp = t.split()
                cc = sp[0].strip()
                if not cc.startswith("+"):
                    cc = "+" + cc
                num_digits = re.sub(r"\D", "", " ".join(sp[1:]))
                if num_digits:
                    phones_out.append({"countryCode": cc, "number": num_digits})
        if phones_out:
            hm["domainPhoneList"] = {"value": phones_out}

    headers = {
        "Content-Type": "application/json",
        "accessToken": token,
        "cache-control": "no-cache",
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | CDP Publish Write API | Discovery-Engine",
    }
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        close_sess = True
    try:
        async with active_sess.put(
            "https://platform.tracxn.com/data/entities/2.0/domain-profile",
            json=hm,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            text = await resp.text()
            try:
                rj = json.loads(text)
            except Exception:
                rj = {}
            if resp.status == 200 or rj.get("message") in (
                "Successfully updated the object",
                "Successfully created the object",
            ):
                return "PUBLISHED"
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


_LEGAL_SUFFIX_RE = re.compile(
    r",?\s*\b(?:Pvt\.?\s*Ltd\.?|Private\s+Limited|Limited|Ltd\.?|Inc\.?|Incorporated|LLC|L\.L\.C\.|LLP|Corp\.?|Corporation|GmbH|S\.A\.|B\.V\.|Pty\.?\s*Ltd\.?)\b\.?$",
    re.I,
)


def clean_company_name(name: str) -> str:
    """Normalizes company name by stripping taglines and trailing legal suffixes."""
    s = str(name or "").strip()
    if not s or s in (VAL_NOT_FOUND, VAL_MISMATCH):
        return s
    for sep in (" | ", " - ", " — ", " – ", ": "):
        if sep in s:
            left = s.split(sep, 1)[0].strip()
            if len(left) >= 2:
                s = left
                break
    s = _LEGAL_SUFFIX_RE.sub("", s).strip(" ,.-")
    return s or VAL_NOT_FOUND


def normalize_address(addr: str) -> str:
    """Normalizes headquarters/address string."""
    s = " ".join(str(addr or "").split()).strip(" ,;|")
    return s if s else VAL_NOT_FOUND


def extract_social_and_contact_from_raw(raw_data: str, domain: str = "") -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """Extracts Social Media URLs and Contact Details (emails, phones) from already-scraped raw_data."""
    text = str(raw_data or "")
    socials: Dict[str, str] = {}
    for label, rx in _SOCIAL_PATTERNS.items():
        matches = _clean_list_dedup(rx.findall(text), limit=2)
        if matches:
            socials[label] = matches[0]

    raw_emails = _EMAIL_RE.findall(text)
    filtered_emails = [
        e for e in raw_emails
        if not any(bad in e.lower() for bad in ("example.com", "sentry.io", "wixpress.com", ".png", ".jpg", ".svg"))
    ]
    emails = _clean_list_dedup(filtered_emails, limit=3)

    raw_phones = _PHONE_RE.findall(text)
    filtered_phones = [
        p.strip() for p in raw_phones
        if 7 <= sum(ch.isdigit() for ch in p) <= 15
    ]
    phones = _clean_list_dedup(filtered_phones, limit=3)

    return socials, {"emails": emails, "phones": phones}


def extract_html_signals(raw_html: str, domain: str = "") -> Dict[str, Any]:
    """Extracts og:site_name, logo (og:image / icon), social hrefs, and mailto:/tel: from raw HTML."""
    if not raw_html:
        return {}
    base_url = f"https://{extract_registrable_domain(domain) or domain}"
    soup = BeautifulSoup(raw_html, "html.parser")

    company_name = ""
    og_site = soup.find("meta", attrs={"property": re.compile(r"^og:site_name$", re.I)})
    if og_site and og_site.get("content"):
        company_name = str(og_site["content"]).strip()

    logo = ""
    for attrs in (
        {"property": re.compile(r"^og:image$", re.I)},
        {"name": re.compile(r"^twitter:image$", re.I)},
    ):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            logo = urljoin(base_url, str(tag["content"]).strip())
            break
    if not logo:
        icon = soup.find("link", rel=lambda r: r and any("icon" in str(x).lower() for x in (r if isinstance(r, list) else [r])))
        if icon and icon.get("href"):
            logo = urljoin(base_url, str(icon["href"]).strip())

    socials: Dict[str, str] = {}
    emails: List[str] = []
    phones: List[str] = []
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        low = href.lower()
        if low.startswith("mailto:"):
            e = href[7:].split("?")[0].strip()
            if "@" in e:
                emails.append(e)
        elif low.startswith("tel:"):
            p = href[4:].strip()
            if sum(ch.isdigit() for ch in p) >= 7:
                phones.append(p)
        else:
            for label, rx in _SOCIAL_PATTERNS.items():
                if label not in socials and rx.search(href):
                    socials[label] = href

    return {
        "company_name": company_name,
        "logo": logo,
        "socials": socials,
        "emails": _clean_list_dedup(emails, limit=3),
        "phones": _clean_list_dedup(phones, limit=3),
    }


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
    try:
        async with session.get(
            f"https://api.companyenrich.com/companies/enrich?domain={clean_dom}",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return {}
            data = await resp.json()
        loc = data.get("location") or {}
        addr_parts = [loc.get("city") or "", loc.get("state") or "", loc.get("country") or ""]
        addr = ", ".join(p for p in addr_parts if p)
        fy = str(data.get("founded_year") or "").strip()
        socials = data.get("socials") or {}
        return {
            "company_name": str(data.get("name") or "").strip(),
            "fy": fy if _YEAR_RE.fullmatch(fy) else "",
            "address": addr,
            "logo": str(data.get("logo_url") or "").strip(),
            "linkedin": str(socials.get("linkedin_url") or "").strip(),
        }
    except Exception as e:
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
            async with session.post(
                "https://google.serper.dev/search",
                json={"q": query, "num": 5},
                headers={"X-API-KEY": s_key, "Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=12),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for item in data.get("organic", []):
                        link = str(item.get("link") or "")
                        if "linkedin.com/company/" in link.lower():
                            return link.split("?")[0]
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
    ext = "png" if "png" in mime_type else ("svg" if "svg" in mime_type else "jpg")
    file_name = f"{extract_registrable_domain(domain) or 'logo'}.{ext}"
    headers = {
        "Content-Type": "application/json",
        "accessToken": tracxn_token,
        "cache-control": "no-cache",
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | CDP Logo S3 | Discovery-Engine",
    }
    try:
        init_payload = {
            "metadata": {"fileName": file_name, "contentLength": len(img_bytes), "contentType": mime_type or "image/png"},
            "maxChunkSize": 5 * 1024 * 1024,
            "data": {},
        }
        async with session.post(
            "https://platform.tracxn.com/fm/upload/multi-part",
            json=init_payload, headers=headers, timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            init_data = await resp.json()
        upload_id = init_data.get("uploadId")
        signed_urls = init_data.get("uploadPartSignedUrls") or []
        if not upload_id or not signed_urls:
            return ""
        part_url = signed_urls[0].get("signedUrl") if isinstance(signed_urls[0], dict) else signed_urls[0]
        async with session.put(part_url, data=img_bytes, timeout=aiohttp.ClientTimeout(total=20)) as put_resp:
            if put_resp.status not in (200, 204):
                return ""
            etag = put_resp.headers.get("ETag", "").strip('"')
        comp_payload = {
            "uploadedParts": [{"partNumber": 1, "eTag": etag}],
            "uploadId": upload_id,
            "key": init_data.get("key", ""),
            "bucket": init_data.get("bucket", ""),
        }
        async with session.post(
            "https://platform.tracxn.com/fm/upload/multi-part/complete",
            json=comp_payload, headers=headers, timeout=aiohttp.ClientTimeout(total=15),
        ) as comp_resp:
            comp_data = await comp_resp.json()
        return str(comp_data.get("s3Url") or "").strip()
    except Exception as e:
        logger.debug(f"Tracxn S3 logo upload failed for {domain}: {e}")
        return ""


async def validate_logo_url_async(
    logo_url: str,
    session: Optional[aiohttp.ClientSession],
    domain: str = "",
    tracxn_token: str = "",
) -> str:
    """Validates that a candidate logo URL is reachable and uploads to Tracxn S3 if token provided."""
    if not logo_url or logo_url in (VAL_NOT_FOUND, VAL_MISMATCH) or not session:
        return logo_url
    try:
        async with session.get(
            logo_url,
            timeout=aiohttp.ClientTimeout(total=10),
            allow_redirects=True,
        ) as resp:
            ctype = str(resp.headers.get("Content-Type", "")).lower()
            if resp.status == 200 and ("image/" in ctype or logo_url.lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".webp"))):
                final_u = str(resp.url)
                if tracxn_token:
                    img_bytes = await resp.read()
                    s3_url = await upload_logo_to_s3_async(img_bytes, domain, ctype or "image/png", session, tracxn_token)
                    if s3_url:
                        return s3_url
                return final_u
    except Exception:
        pass
    return VAL_NOT_FOUND


async def fetch_railway_linkedin_data_async(
    domain: str,
    linkedin_url: str,
    gc: Any = None,
    railway_sheet_id: Optional[str] = None,
    poll_interval_sec: float = 10.0,
) -> Dict[str, str]:
    """
    Reads or submits a LinkedIn company URL to the Railway Google Sheet
    (1JjUuskO6JUDAPace0-58azoGLrMltP1424fEVrAE-zY) and polls until Col C
    status becomes 'closed' (not 'open'), then returns companyName, HQ, FY, Logo.
    """
    sheet_id = (railway_sheet_id or os.getenv("RAILWAY_SPREADSHEET_ID") or RAILWAY_SPREADSHEET_ID).strip()
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom or not linkedin_url or gc is None or not sheet_id:
        return {}
    if "/company/" not in linkedin_url.lower():
        return {}

    def _sync_lookup_or_submit() -> Tuple[Optional[Dict[str, str]], bool]:
        sh = gc.open_by_key(sheet_id)
        ws = sh.get_worksheet(0)
        rows = ws.get_all_values()
        for r in rows[1:]:
            r_dom = extract_registrable_domain(r[0] if len(r) > 0 else "")
            r_li = str(r[1] if len(r) > 1 else "").strip().lower()
            if r_dom == clean_dom or (r_li and r_li == linkedin_url.strip().lower()):
                col_c_status = str(r[2] if len(r) > 2 else "").strip().lower()
                if col_c_status != "closed":
                    return None, False
                w_site = str(r[14] if len(r) > 14 else "").strip()
                if w_site:
                    w_root = extract_registrable_domain(w_site)
                    if w_root and w_root != clean_dom:
                        return {"mismatch": VAL_MISMATCH}, False
                fy_raw = str(r[13] if len(r) > 13 else "").strip()
                hq_raw = str(r[11] if len(r) > 11 else "").strip()
                cc_raw = str(r[12] if len(r) > 12 else "").strip().upper()
                if hq_raw and cc_raw and cc_raw not in hq_raw.upper():
                    hq_raw = f"{hq_raw}, {cc_raw}"
                return {
                    "company_name": str(r[4] if len(r) > 4 else "").strip(),
                    "address": hq_raw,
                    "fy": fy_raw if _YEAR_RE.fullmatch(fy_raw) else "",
                    "logo": str(r[19] if len(r) > 19 else "").strip(),
                }, False
        ws.append_row([clean_dom, linkedin_url, "open"], value_input_option="RAW")
        return None, True

    try:
        res, _ = await asyncio.to_thread(_sync_lookup_or_submit)
        polls = 0
        while res is None and polls < 120:
            await asyncio.sleep(poll_interval_sec)
            res, _ = await asyncio.to_thread(_sync_lookup_or_submit)
            polls += 1
        return res or {}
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
    """Free local lookup in smcp_lookup.sqlite3. Returns dict of matched fields or {}."""
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom or not os.path.exists(db_path):
        return {}
    con = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cur = con.cursor()
        cur.execute(
            "SELECT linkedInUrl, companyName, headquarters, foundedYear, logo, website "
            "FROM smcp WHERE domain = ? LIMIT 1",
            (clean_dom,),
        )
        row = cur.fetchone()
        if not row:
            return {}
        li_url, cname, hq, fy, logo, website = [str(x or "").strip() for x in row]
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
    finally:
        if con is not None:
            con.close()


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

    company_name = _existing(52)
    fy = _existing(53)
    logo = _existing(54)
    address = _existing(55)
    linkedin = _existing(56)
    social_media = _existing(57)
    email = _existing(58)
    phone = _existing(59)
    published_status = _existing(60)
    contact_details = " | ".join(
        p for p in (f"Email: {email}" if email else "", f"Phone: {phone}" if phone else "") if p
    )

    # Tier 1 (Lowest Cost): SMCP SQLite/API + Website HTML LinkedIn -> Railway LinkedIn-profile scrape
    smcp = lookup_smcp_sqlite(domain)
    if not smcp and tracxn_token and session is not None:
        smcp = await query_smcp_api_async(domain, session, tracxn_token=tracxn_token)
    if smcp.get("mismatch") == VAL_MISMATCH:
        company_name = company_name or VAL_MISMATCH
    else:
        company_name = company_name or smcp.get("company_name", "")
        fy = fy or smcp.get("fy", "")
        logo = logo or smcp.get("logo", "")
        address = address or smcp.get("address", "")

    html_sig = extract_html_signals(raw_html, domain=domain) if raw_html else {}
    socials, contacts = extract_social_and_contact_from_raw(raw_data, domain=domain)
    for k, v in (html_sig.get("socials") or {}).items():
        if k not in socials:
            socials[k] = v
    if smcp.get("linkedin") and "LinkedIn" not in socials:
        socials["LinkedIn"] = smcp["linkedin"]

    if socials.get("LinkedIn") and gc is not None and (not company_name or not fy or not address or not logo):
        rw = await fetch_railway_linkedin_data_async(domain, socials["LinkedIn"], gc=gc)
        if rw.get("mismatch") == VAL_MISMATCH:
            company_name = company_name or VAL_MISMATCH
        else:
            company_name = company_name or rw.get("company_name", "")
            fy = fy or rw.get("fy", "")
            address = address or rw.get("address", "")
            logo = logo or rw.get("logo", "")

    # Tier 2: Website HTML + Text + Gemini extraction for remaining blanks
    company_name = company_name or html_sig.get("company_name", "")
    logo = logo or html_sig.get("logo", "")
    if html_sig.get("emails"):
        contacts["emails"] = _clean_list_dedup(contacts["emails"] + html_sig["emails"], limit=3)
    if html_sig.get("phones"):
        contacts["phones"] = _clean_list_dedup(contacts["phones"] + html_sig["phones"], limit=3)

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

    # Tier 3 (Higher Cost): CompanyEnrich -> DDGS -> Serper (+ Railway if new LinkedIn found)
    if (not company_name or not fy or not address or not logo or "LinkedIn" not in socials) and session is not None:
        ce = await query_companyenrich_async(domain, session)
        company_name = company_name or ce.get("company_name", "")
        fy = fy or ce.get("fy", "")
        address = address or ce.get("address", "")
        logo = logo or ce.get("logo", "")
        if ce.get("linkedin") and "LinkedIn" not in socials:
            socials["LinkedIn"] = ce["linkedin"]

    if "LinkedIn" not in socials and session is not None:
        li_found = await search_linkedin_url_async(domain, session)
        if li_found:
            socials["LinkedIn"] = li_found
            if gc is not None and (not company_name or not fy or not address or not logo):
                rw = await fetch_railway_linkedin_data_async(domain, li_found, gc=gc)
                if rw.get("mismatch") != VAL_MISMATCH:
                    company_name = company_name or rw.get("company_name", "")
                    fy = fy or rw.get("fy", "")
                    address = address or rw.get("address", "")
                    logo = logo or rw.get("logo", "")

    if linkedin and linkedin not in (VAL_NOT_FOUND, VAL_MISMATCH) and "LinkedIn" not in socials:
        socials["LinkedIn"] = linkedin
    if not social_media or social_media == VAL_NOT_FOUND:
        social_media = format_social_media(socials)
    if not email or email == VAL_NOT_FOUND:
        email = ", ".join(contacts.get("emails") or [])
    if not phone or phone == VAL_NOT_FOUND:
        phone = ", ".join(contacts.get("phones") or [])
    if not contact_details:
        contact_details = format_contact_details(contacts)

    # 6. Validate candidate logo URL & upload to Tracxn S3 if token provided
    if logo and logo not in (VAL_NOT_FOUND, VAL_MISMATCH) and session is not None:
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
                    "- address: standardized 'City, State, Country' (expand country codes like IN->India, NG->Nigeria, US->United States, GB->United Kingdom).\n\n"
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
        company_name = clean_company_name(company_name)
    if address and address not in (VAL_NOT_FOUND, VAL_MISMATCH):
        address = normalize_address(address)

    return {
        "company_name": company_name or VAL_NOT_FOUND,
        "fy": fy or VAL_NOT_FOUND,
        "logo": logo or VAL_NOT_FOUND,
        "address": address or VAL_NOT_FOUND,
        "linkedin": (linkedin or socials.get("LinkedIn", "")) or VAL_NOT_FOUND,
        "social_media": social_media or VAL_NOT_FOUND,
        "email": email or VAL_NOT_FOUND,
        "phone": phone or VAL_NOT_FOUND,
        "contact_details": contact_details or VAL_NOT_FOUND,
        "published_status": published_status,
    }
