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

import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import aiohttp

from common.website_classifier import extract_registrable_domain

logger = logging.getLogger("CDPIntegration")

VAL_NOT_FOUND = "NOT FOUND"
VAL_MISMATCH = "MISMATCH"

DEFAULT_SMCP_DB_PATH = os.getenv(
    "SMCP_LOOKUP_DB",
    str(Path(__file__).resolve().parent.parent / "Temp_Test" / "cpt_pipeline_new" / "smcp_lookup.sqlite3"),
)

_SOCIAL_PATTERNS = {
    "LinkedIn": re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|in|school)/[A-Za-z0-9\-_%]+", re.I),
    "Twitter": re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[A-Za-z0-9_]{2,30}", re.I),
    "Facebook": re.compile(r"https?://(?:www\.)?facebook\.com/[A-Za-z0-9.\-_]{2,60}", re.I),
    "Instagram": re.compile(r"https?://(?:www\.)?instagram\.com/[A-Za-z0-9._]{2,40}", re.I),
}
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}\b")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-.]?)?(?:\(?\d{2,4}\)?[\s\-.]?)\d{3,4}[\s\-.]?\d{3,4}")
_YEAR_RE = re.compile(r"\b(19\d{2}|20[0-2]\d)\b")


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
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cur = con.cursor()
        cur.execute(
            "SELECT linkedInUrl, companyName, headquarters, foundedYear, logo, website "
            "FROM smcp WHERE domain = ? LIMIT 1",
            (clean_dom,),
        )
        row = cur.fetchone()
        con.close()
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
) -> Dict[str, str]:
    """
    Runs the full CDP (Company Data Points) extraction for a single domain
    using already-scraped raw_data (zero re-scraping) + SMCP local lookup.
    """
    row = existing_row or []
    def _existing(idx: int) -> str:
        return str(row[idx]).strip() if len(row) > idx and str(row[idx]).strip() else ""

    company_name = _existing(55)
    fy = _existing(56)
    logo = _existing(57)
    address = _existing(58)
    social_media = _existing(59)
    contact_details = _existing(60)
    published_status = _existing(61)

    # 1. Free local SMCP SQLite lookup
    smcp = lookup_smcp_sqlite(domain)
    if smcp.get("mismatch") == VAL_MISMATCH:
        company_name = company_name or VAL_MISMATCH
    else:
        company_name = company_name or smcp.get("company_name", "")
        fy = fy or smcp.get("fy", "")
        logo = logo or smcp.get("logo", "")
        address = address or smcp.get("address", "")

    # 2. In-memory regex extraction for Social Media & Contact Details
    socials, contacts = extract_social_and_contact_from_raw(raw_data, domain=domain)
    if smcp.get("linkedin") and "LinkedIn" not in socials:
        socials["LinkedIn"] = smcp["linkedin"]
    if not social_media:
        social_media = format_social_media(socials)
    if not contact_details:
        contact_details = format_contact_details(contacts)

    # 3. Gemini extraction on already-scraped raw_data for any remaining blanks
    if raw_data and (not company_name or not fy or not address or not logo):
        gem = await extract_cdp_with_gemini_async(
            domain, raw_data, gemini_fn, gemini_token=gemini_token, session=session
        )
        if not company_name and gem.get("company_name"):
            company_name = gem["company_name"]
        if not fy and gem.get("fy"):
            fy = gem["fy"] if _YEAR_RE.fullmatch(gem["fy"]) else VAL_NOT_FOUND
        if not address and gem.get("address"):
            address = gem["address"]
        if not logo and gem.get("logo"):
            logo = gem["logo"]

    return {
        "company_name": company_name or VAL_NOT_FOUND,
        "fy": fy or VAL_NOT_FOUND,
        "logo": logo or VAL_NOT_FOUND,
        "address": address or VAL_NOT_FOUND,
        "social_media": social_media or VAL_NOT_FOUND,
        "contact_details": contact_details or VAL_NOT_FOUND,
        "published_status": published_status,
    }
