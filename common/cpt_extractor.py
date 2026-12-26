"""
Parallel Company Data Points (Cols AB..AI) Extractor & Tracxn CPT Write API Client.

Resolution hierarchy (non-destructive merge into {company_name, fy, logo, address,
linkedin, social_media, email, phone}):
  1. Local static databases & caches (`smcp_lookup.sqlite3`, `logo_picks.json`,
     `ce_cache.json`, `ddgs_candidates.json`, `serper_candidates.json`, `rw_cache.json`,
     `tc_content.db`, `tc_content_cache.json`).
  2. Deterministic raw HTML extraction (`extract_html_contacts_and_meta`) operating
     directly on untouched `raw_html` (preserving `<header>`, `<footer>`, JSON-LD,
     `<meta>`, `mailto:`, `tel:`, social links, img/og logo), falling back to
     `tc_content.db` HTML/MD or `cleaned_text` when `raw_html` is unavailable.
  3. Live API fallbacks for remaining gaps: Tracxn `/api/4.0/socialmediainternal`,
     Serper (`SERPER_API_KEY`) for LinkedIn, `CompanyEnrich` (`COMPANYENRICH_API_KEY`),
     and multi-key rotated NVIDIA NIM (`NVIDIA_KEY_1..27`) fallback.

Also provides:
  - `compute_cdp_needs_manual(cdp_data)` gate (`Col AB` missing OR >=2 of FY/Addr/LI missing).
  - `execute_cpt_write_api(...)` porting `console_write_api.py`'s `domain-profile` PUT
    + `/api/3.0/locations` resolution + `isPublic` guard, writing `AB..AI` regardless
    while gating `status="PUBLISHED"` strictly on `publish_eligible=True` (`X, Y, Z, AA`).
"""

import asyncio
import atexit
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime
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

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent

SMCP_DB_PATH = BASE_DIR / "smcp_lookup.sqlite3"
LOGO_PICKS_PATH = BASE_DIR / "logo_picks.json"
RW_CACHE_PATH = BASE_DIR / "rw_cache.json"
RW_CACHE_DB_PATH = BASE_DIR / "rw_cache.sqlite3"
CE_CACHE_PATH = BASE_DIR / "ce_cache.json"
DDGS_CANDIDATES_PATH = BASE_DIR / "ddgs_candidates.json"
SERPER_CANDIDATES_PATH = BASE_DIR / "serper_candidates.json"
TC_DB_PATH = BASE_DIR / "tc_content.db"
TC_CACHE_JSON_PATH = BASE_DIR / "tc_content_cache.json"

_SQLITE_TLS = threading.local()
_SQLITE_OPEN_CONNS_LOCK = threading.Lock()
_SQLITE_OPEN_CONNS: List[sqlite3.Connection] = []
_SMCP_INDEX_CAPABILITY: Dict[Tuple[str, float], Tuple[bool, bool]] = {}
_RW_DB_INITIALIZED_PATH: Optional[str] = None
_RW_DB_LOCK = threading.Lock()


def _close_all_sqlite_ro_conns() -> None:
    with _SQLITE_OPEN_CONNS_LOCK:
        for c in list(_SQLITE_OPEN_CONNS):
            try:
                c.close()
            except Exception:
                pass
        _SQLITE_OPEN_CONNS.clear()


atexit.register(_close_all_sqlite_ro_conns)


def _get_ro_sqlite_conn(db_file: Path, row_factory: bool = True) -> Optional[sqlite3.Connection]:
    """Thread-local read-only SQLite connection pool (avoids per-call open/close overhead)."""
    if not db_file.exists():
        return None
    key = (str(db_file.resolve()), bool(row_factory))
    cache = getattr(_SQLITE_TLS, "conns", None)
    if cache is None:
        cache = {}
        _SQLITE_TLS.conns = cache
    conn = cache.get(key)
    if conn is not None:
        return conn
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5.0)
        if row_factory:
            conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA cache_size=-32000")
        conn.execute("PRAGMA mmap_size=268435456")
        cache[key] = conn
        with _SQLITE_OPEN_CONNS_LOCK:
            _SQLITE_OPEN_CONNS.append(conn)
        return conn
    except Exception:
        return None


def _get_smcp_index_flags(db_file: Path, conn: sqlite3.Connection) -> Tuple[bool, bool]:
    """Checks (cached by db_path + mtime) whether idx_lookup_root_domain and idx_lookup_li_slug exist."""
    try:
        mtime = db_file.stat().st_mtime
    except OSError:
        mtime = 0.0
    cap_key = (str(db_file.resolve()), mtime)
    cached = _SMCP_INDEX_CAPABILITY.get(cap_key)
    if cached is not None:
        return cached
    try:
        cur = conn.cursor()
        indexes = {row[1] for row in cur.execute("PRAGMA index_list(lookup)").fetchall()}
        cols = {row[1] for row in cur.execute("PRAGMA table_info(lookup)").fetchall()}
        has_rd = ("idx_lookup_root_domain" in indexes) and ("root_domain" in cols)
        has_li = ("idx_lookup_li_slug" in indexes) and ("linkedin_slug" in cols)
        flags = (has_rd, has_li)
    except Exception:
        flags = (False, False)
    _SMCP_INDEX_CAPABILITY[cap_key] = flags
    return flags


def _ensure_rw_cache_db() -> Path:
    """Initializes rw_cache.sqlite3 in WAL mode and seeds once from legacy rw_cache.json if present."""
    global _RW_DB_INITIALIZED_PATH
    db_path = Path(RW_CACHE_DB_PATH)
    resolved = str(db_path)
    if _RW_DB_INITIALIZED_PATH == resolved and db_path.exists():
        return db_path
    with _RW_DB_LOCK:
        if _RW_DB_INITIALIZED_PATH == resolved and db_path.exists():
            return db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rw_cache ("
                "li_key TEXT PRIMARY KEY, "
                "raw_url TEXT, "
                "payload_json TEXT NOT NULL, "
                "updated_at REAL NOT NULL)"
            )
            cur = conn.cursor()
            cnt = cur.execute("SELECT COUNT(*) FROM rw_cache").fetchone()[0]
            legacy_file = Path(RW_CACHE_PATH)
            if cnt == 0 and legacy_file.exists():
                raw = _load_json_cache(legacy_file)
                if isinstance(raw, dict) and raw:
                    now_ts = time.time()
                    rows = []
                    for li_url, payload in raw.items():
                        if not isinstance(payload, dict):
                            continue
                        li_k = _norm_linkedin_key(li_url)
                        if li_k:
                            rows.append((li_k, str(li_url), json.dumps(payload, ensure_ascii=False), now_ts))
                    if rows:
                        conn.executemany(
                            "INSERT OR REPLACE INTO rw_cache(li_key, raw_url, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                            rows,
                        )
            conn.commit()
        finally:
            conn.close()
        _RW_DB_INITIALIZED_PATH = resolved
    return db_path

SMCP_API_URL = "https://platform.tracxn.com/api/4.0/socialmediainternal"
from common.sheet_registry import get_sheet_id, get_sheet_str

RAILWAY_SPREADSHEET_ID = get_sheet_id("RAILWAY_SPREADSHEET_ID")
RAILWAY_SHEET_NAME = get_sheet_str("RAILWAY_SHEET_NAME")
_RAILWAY_POLL_INTERVAL_SEC = float(os.getenv("RAILWAY_POLL_INTERVAL_SEC", "120.0"))
_CDP_NIM_COOLDOWNS: Dict[str, float] = {}
_CDP_NIM_SEMAPHORES: Dict[int, Tuple[int, asyncio.Semaphore]] = {}
MAX_CDP_HTML_CHARS = 250_000
MAX_CDP_SUBPAGE_BYTES = 524_288
WRITE_EP = "https://platform.tracxn.com/data/entities/2.0/domain-profile"
COMPANY_EP = "https://platform.tracxn.com/data/entities/2.0/company"
DOMAINS_EP = "https://platform.tracxn.com/api/2.2/domains"
LOCATIONS_EP = "https://platform.tracxn.com/api/3.0/locations"
_XREQ_SRC = "https://platform.tracxn.com"
_ROLEX_PATTERNS = (
    re.compile(r"rolex", re.I),
    re.compile(r"\brolex\s*(sa|ag|watch|watches|group|holding|official)?\b", re.I),
    re.compile(r"tudor\s*(watch|watches|official)?", re.I),
)
# Longest-match calling codes sorted longest first for splitting +E.164 -> {countryCode, number}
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

_JSON_CACHE: Dict[str, Any] = {}
_LOGO_PICKS_BY_DOMAIN: Optional[Dict[str, str]] = None
_RW_CACHE_BY_LINKEDIN: Optional[Dict[str, Dict[str, Any]]] = None
_CANDIDATE_LI_BY_DOMAIN: Optional[Dict[str, str]] = None
_TC_JSON_CACHE: Optional[Dict[str, Any]] = None
_RAILWAY_SUBMITTED: Dict[str, int] = {}
_RAILWAY_SNAPSHOT: Dict[str, Any] = {"ts": 0.0, "rows": []}
_RAILWAY_LOCKS_BY_LOOP: Dict[int, Tuple[asyncio.Lock, asyncio.Lock, asyncio.Lock]] = {}

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.\-]?)?(?:\(?\d{2,4}\)?[\s.\-])?\d{3,4}[\s.\-]\d{3,5}(?!\d)"
)
_FY_RE = re.compile(
    r"(?:founded|established|est\.?|incorporated|since)\s*(?:in\s*)?((?:18|19|20)\d{2})\b",
    re.IGNORECASE,
)
_COPY_RANGE_RE = re.compile(r"(?:©|&copy;|copyright)\s*((?:19|20)\d{2})\s*[\-–]\s*(?:20)\d{2}", re.IGNORECASE)
_LINKEDIN_RE = re.compile(r"https?://(?:[a-z0-9-]+\.)?linkedin\.com/company/[A-Za-z0-9._\-/%]+", re.IGNORECASE)
_TWITTER_RE = re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/([A-Za-z0-9_]{1,30})(?:[/?#\"'\s]|$)", re.IGNORECASE)
_FACEBOOK_RE = re.compile(r"https?://(?:www\.)?facebook\.com/([A-Za-z0-9.\-_]{2,60})(?:[/?#\"'\s]|$)", re.IGNORECASE)
_INSTAGRAM_RE = re.compile(r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{2,40})(?:[/?#\"'\s]|$)", re.IGNORECASE)

_IGNORED_EMAIL_DOMAINS = (
    "example.com", "sentry.io", "wixpress.com", "domain.com",
    "email.com", "yourcompany.com", "test.com", "placeholder.com",
)
_IGNORED_EMAIL_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
_IGNORED_SOCIAL_HANDLES = {
    "share", "sharer", "sharer.php", "intent", "home", "explore", "login",
    "signup", "p", "reel", "reels", "stories", "watch", "plugins", "tr",
}


def _norm_domain(domain: str) -> str:
    d = str(domain or "").strip().lower()
    if d.startswith("https://"):
        d = d[8:]
    elif d.startswith("http://"):
        d = d[7:]
    d = d.split("/")[0].split(":")[0].strip()
    if d.startswith("www."):
        d = d[4:]
    return d


def _norm_linkedin_key(url: str) -> str:
    s = str(url or "").strip().lower().split("?")[0].rstrip("/")
    if not s:
        return ""
    m = re.search(r"linkedin\.com/company/([^/]+)", s)
    if m:
        return f"linkedin.com/company/{m.group(1)}"
    s = s.replace("https://", "").replace("http://", "")
    if s.startswith("www."):
        s = s[4:]
    return s


_MULTI_PART_TLDS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "net.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "co.in", "net.in", "org.in", "firm.in", "gen.in", "ind.in", "ac.in", "edu.in", "gov.in", "res.in",
    "co.nz", "org.nz", "co.za", "co.jp", "ne.jp", "or.jp", "ac.jp",
    "com.br", "org.br", "net.br", "com.mx", "com.ar", "com.co",
    "com.sg", "com.my", "com.hk", "co.kr", "com.tw", "com.cn",
    "co.id", "co.th", "com.ph", "com.vn", "com.tr", "co.il",
    "com.pk", "com.bd", "com.eg", "com.sa", "co.ae", "co.ke", "com.ng",
}


def _extract_root_domain(url_or_dom: str) -> str:
    """Extract normalized registrable root domain from any URL or hostname."""
    s = str(url_or_dom or "").strip()
    if not s or s.lower() in ("null", "none", "n/a", "na", "-"):
        return ""
    if "://" not in s and "/" in s:
        s = s.split("/", 1)[0]
    if "://" in s:
        try:
            host = urlparse(s).netloc
        except Exception:
            host = s
    else:
        host = s
    host = host.split("@")[-1].split(":")[0].strip().lower().rstrip(".")
    for prefix in ("www.", "m."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    if not host or "." not in host:
        return ""
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    tail2 = ".".join(parts[-2:])
    if tail2 in _MULTI_PART_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _domains_root_match(target_domain: str, candidate_website: str) -> bool:
    """Strict registrable root-domain equality check (rejects blank or mismatched websites)."""
    t = _extract_root_domain(target_domain)
    c = _extract_root_domain(candidate_website)
    return bool(t and c and t == c)


def _get_railway_locks() -> Tuple[asyncio.Lock, asyncio.Lock, asyncio.Lock]:
    loop_id = id(asyncio.get_running_loop())
    locks = _RAILWAY_LOCKS_BY_LOOP.get(loop_id)
    if locks is None:
        if len(_RAILWAY_LOCKS_BY_LOOP) > 32:
            _RAILWAY_LOCKS_BY_LOOP.clear()
        locks = (asyncio.Lock(), asyncio.Lock(), asyncio.Lock())
        _RAILWAY_LOCKS_BY_LOOP[loop_id] = locks
    return locks


def _load_json_cache(path: Path) -> Any:
    key = str(path)
    if key in _JSON_CACHE:
        return _JSON_CACHE[key]
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                _JSON_CACHE[key] = data
                return data
        except Exception as e:
            logger.debug(f"Failed loading JSON cache {path.name}: {e}")
    _JSON_CACHE[key] = {}
    return {}


def _get_ce_cache() -> Dict[str, Any]:
    raw = _load_json_cache(Path(CE_CACHE_PATH))
    return raw if isinstance(raw, dict) else {}


def _get_logo_picks() -> Dict[str, str]:
    """
    Load `logo_picks.json` supporting both:
      - Row-ID dict: `{"3231": {"domain": "example.com", "url": "https://..."}}`
      - Direct domain dict: `{"example.com": "https://..."}`
    Returns mapping `{normalized_domain: logo_url}`.
    """
    global _LOGO_PICKS_BY_DOMAIN
    if _LOGO_PICKS_BY_DOMAIN is not None:
        return _LOGO_PICKS_BY_DOMAIN

    raw = _load_json_cache(Path(LOGO_PICKS_PATH))
    idx: Dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                dom = _norm_domain(v.get("domain") or k)
                url = str(v.get("url") or v.get("logo") or "").strip()
                if dom and url and dom not in idx:
                    idx[dom] = url
            elif isinstance(v, str) and v.strip().startswith(("http://", "https://")):
                dom = _norm_domain(k)
                if dom and dom not in idx:
                    idx[dom] = v.strip()
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                dom = _norm_domain(item.get("domain") or "")
                url = str(item.get("url") or item.get("logo") or "").strip()
                if dom and url and dom not in idx:
                    idx[dom] = url

    _LOGO_PICKS_BY_DOMAIN = idx
    _JSON_CACHE.pop(str(Path(LOGO_PICKS_PATH)), None)
    return idx


def _get_rw_cache_by_linkedin() -> Dict[str, Dict[str, Any]]:
    global _RW_CACHE_BY_LINKEDIN
    if _RW_CACHE_BY_LINKEDIN is not None:
        return _RW_CACHE_BY_LINKEDIN

    idx: Dict[str, Dict[str, Any]] = {}
    try:
        db_path = _ensure_rw_cache_db()
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            for li_k, payload_json in conn.execute("SELECT li_key, payload_json FROM rw_cache"):
                try:
                    payload = json.loads(payload_json)
                    if isinstance(payload, dict) and li_k:
                        idx[str(li_k)] = payload
                except Exception:
                    continue
        finally:
            conn.close()
    except Exception as e:
        logger.debug(f"Falling back to rw_cache.json read: {e}")
        raw = _load_json_cache(Path(RW_CACHE_PATH))
        if isinstance(raw, dict):
            for li_url, payload in raw.items():
                if not isinstance(payload, dict):
                    continue
                li_k = _norm_linkedin_key(li_url)
                if li_k:
                    idx[li_k] = payload
    _RW_CACHE_BY_LINKEDIN = idx
    _JSON_CACHE.pop(str(Path(RW_CACHE_PATH)), None)
    return idx


async def _save_rw_cache_entry(linkedin_url: str, entry: Dict[str, Any]) -> None:
    """Persist a closed Railway scrape result into SQLite WAL (`rw_cache.sqlite3`) and in-memory index (O(1))."""
    li_k = _norm_linkedin_key(linkedin_url)
    if not li_k or not isinstance(entry, dict):
        return
    idx = _get_rw_cache_by_linkedin()
    idx[li_k] = entry

    store_key = str(linkedin_url or "").strip() or f"https://www.{li_k}"
    payload_txt = json.dumps(entry, ensure_ascii=False)

    def _upsert_rw_sqlite() -> None:
        db_path = _ensure_rw_cache_db()
        with _RW_DB_LOCK:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute(
                    "INSERT OR REPLACE INTO rw_cache(li_key, raw_url, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                    (li_k, store_key, payload_txt, time.time()),
                )
                conn.commit()
            finally:
                conn.close()

    try:
        await asyncio.to_thread(_upsert_rw_sqlite)
    except Exception as e:
        logger.debug(f"Failed saving rw_cache.sqlite3 entry for {linkedin_url}: {e}")


def _extract_rw_fields(domain: str, rec: Dict[str, Any]) -> Tuple[Optional[bool], Dict[str, str]]:
    """
    Validate a closed `rw_cache` / Railway record against `domain` root domain.
    Returns `(True, fields)` on match, `(False, {})` on mismatch/blank website, `(None, {})` if not ready.
    """
    if not isinstance(rec, dict):
        return None, {}
    ticket = str(rec.get("ticket") or "").strip().lower()
    if ticket != "closed" or bool(rec.get("is_429")):
        return None, {}
    website = str(rec.get("website") or "").strip()
    if not _domains_root_match(domain, website):
        return False, {}
    hq = str(rec.get("location") or rec.get("headquarters") or rec.get("address") or "").strip()
    cc = str(rec.get("countryCode") or rec.get("country_code") or "").strip()
    return True, {
        "company_name": str(rec.get("name") or rec.get("company_name") or "").strip(),
        "fy": _clean_fy(rec.get("fy") or rec.get("founded_year") or ""),
        "logo": str(rec.get("logo") or rec.get("logo_url") or "").strip(),
        "address": _format_hq_country(hq, cc),
    }


def _get_candidate_linkedin_map() -> Dict[str, str]:
    global _CANDIDATE_LI_BY_DOMAIN
    if _CANDIDATE_LI_BY_DOMAIN is not None:
        return _CANDIDATE_LI_BY_DOMAIN

    idx: Dict[str, str] = {}
    for path_cand in (Path(SERPER_CANDIDATES_PATH), Path(DDGS_CANDIDATES_PATH)):
        raw = _load_json_cache(path_cand)
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, (list, tuple)) and len(entry) >= 3:
                    dom = _norm_domain(entry[1])
                    li = str(entry[2] or "").strip()
                    if dom and li and "linkedin.com" in li.lower() and dom not in idx:
                        idx[dom] = li
        elif isinstance(raw, dict):
            for k, v in raw.items():
                dom = _norm_domain(k)
                li = str(v.get("linkedin") or v.get("url") or v if isinstance(v, (dict, str)) else "").strip()
                if dom and li and "linkedin.com" in li.lower() and dom not in idx:
                    idx[dom] = li
    _CANDIDATE_LI_BY_DOMAIN = idx
    for path_cand in (Path(SERPER_CANDIDATES_PATH), Path(DDGS_CANDIDATES_PATH)):
        _JSON_CACHE.pop(str(path_cand), None)
    return idx


def _format_hq_country(hq: str, country_code: str) -> str:
    hq_s = str(hq or "").strip()
    cc_s = str(country_code or "").strip()
    if hq_s and cc_s:
        if cc_s.lower() in hq_s.lower():
            return hq_s
        return f"{hq_s}, {cc_s}"
    return hq_s or cc_s


def _clean_fy(raw_val: Any) -> str:
    s = str(raw_val or "").strip()
    m = re.search(r"\b((?:18|19|20)\d{2})\b", s)
    if m:
        yr = int(m.group(1))
        if 1850 <= yr <= 2027:
            return str(yr)
    return ""


def _parse_smcp_row(row: sqlite3.Row) -> Tuple[str, str, Dict[str, str]]:
    """Return `(row_domain, row_website, normalized_fields)` for a `smcp_lookup` SQLite row."""
    keys = set(row.keys())
    row_dom = str(row["domain"] if "domain" in keys else "" or "").strip()
    row_site = str(row["website"] if "website" in keys else "" or "").strip()
    hq = str(row["headquarters"] if "headquarters" in keys else (row["address"] if "address" in keys else "") or "").strip()
    cc = str(row["country_code"] if "country_code" in keys else "" or "").strip()
    fields = {
        "company_name": str(row["company_name"] if "company_name" in keys else (row["name"] if "name" in keys else "") or "").strip(),
        "fy": _clean_fy(row["founded_year"] if "founded_year" in keys else (row["fy"] if "fy" in keys else "")),
        "logo": str(row["logo_url"] if "logo_url" in keys else (row["logo"] if "logo" in keys else "") or "").strip(),
        "address": _format_hq_country(hq, cc),
        "linkedin": str(row["linkedin_url"] if "linkedin_url" in keys else (row["linkedin"] if "linkedin" in keys else "") or "").strip(),
        "social_media": str(row["social_media"] if "social_media" in keys else "" or "").strip(),
        "email": str(row["email"] if "email" in keys else "" or "").strip(),
        "phone": str(row["phone"] if "phone" in keys else "" or "").strip(),
    }
    return row_dom, row_site, fields


def _lookup_smcp_sqlite(domain: str, db_path: Optional[Path] = None) -> Dict[str, str]:
    """Query `smcp_lookup.sqlite3` via fast PK / indexed `root_domain` seek (never runs unindexed LIKE full scans)."""
    db_file = Path(db_path) if db_path else Path(SMCP_DB_PATH)
    dom = _norm_domain(domain)
    if not dom or not db_file.exists():
        return {}
    conn = _get_ro_sqlite_conn(db_file, row_factory=True)
    if conn is None:
        return {}
    try:
        cur = conn.cursor()
        matched_fields: Dict[str, str] = {}
        for cand in (dom, f"www.{dom}"):
            cur.execute("SELECT * FROM lookup WHERE domain = ? LIMIT 1", (cand,))
            row = cur.fetchone()
            if row:
                r_dom, r_site, fields = _parse_smcp_row(row)
                if _domains_root_match(dom, r_site or r_dom):
                    matched_fields = fields
                    break
        if not matched_fields:
            has_rd_idx, _ = _get_smcp_index_flags(db_file, conn)
            if has_rd_idx:
                cur.execute("SELECT * FROM lookup WHERE root_domain = ? LIMIT 10", (dom,))
                for row in cur.fetchall():
                    r_dom, r_site, fields = _parse_smcp_row(row)
                    if _domains_root_match(dom, r_site or r_dom):
                        matched_fields = fields
                        break
        return matched_fields
    except Exception as e:
        logger.debug(f"SQLite smcp_lookup query failed for {domain}: {e}")
        return {}


def _lookup_smcp_by_linkedin(
    linkedin_url: str,
    domain: str,
    db_path: Optional[Path] = None,
) -> Tuple[Optional[bool], Dict[str, str]]:
    """
    Look up a LinkedIn company URL in `smcp_lookup.sqlite3` via indexed `linkedin_slug` seek.
    Never executes an unindexed LIKE '%...%' full-table scan across 4.53M rows.
    """
    li_k = _norm_linkedin_key(linkedin_url)
    db_file = Path(db_path) if db_path else Path(SMCP_DB_PATH)
    if not li_k or not domain or not db_file.exists():
        return None, {}
    slug = li_k.split("/")[-1]
    if not slug:
        return None, {}
    conn = _get_ro_sqlite_conn(db_file, row_factory=True)
    if conn is None:
        return None, {}
    try:
        _, has_li_idx = _get_smcp_index_flags(db_file, conn)
        if not has_li_idx:
            return None, {}
        cur = conn.cursor()
        cur.execute("SELECT * FROM lookup WHERE linkedin_slug = ? LIMIT 20", (slug.lower(),))
        rows = cur.fetchall()
        for row in rows:
            r_dom, r_site, fields = _parse_smcp_row(row)
            if _norm_linkedin_key(fields.get("linkedin", "")) != li_k:
                continue
            if _domains_root_match(domain, r_site or r_dom):
                return True, fields
            return False, {}
        return None, {}
    except Exception as e:
        logger.debug(f"SQLite smcp_by_linkedin failed for {linkedin_url}: {e}")
        return None, {}


def _lookup_tc_content_db(domain: str, db_path: Optional[Path] = None) -> Tuple[str, str]:
    """Return `(raw_html, markdown)` from `tc_content.db` (pooled RO conn) or `tc_content_cache.json`."""
    global _TC_JSON_CACHE
    dom = _norm_domain(domain)
    if not dom:
        return "", ""

    db_file = Path(db_path) if db_path else Path(TC_DB_PATH)
    conn = _get_ro_sqlite_conn(db_file, row_factory=False)
    if conn is not None:
        try:
            cur = conn.cursor()
            for cand in (dom, f"www.{dom}"):
                cur.execute(
                    "SELECT html, md FROM tc_content_by_domain WHERE domain = ? LIMIT 1",
                    (cand,),
                )
                row = cur.fetchone()
                if row:
                    return str(row[0] or ""), str(row[1] or "")
        except Exception as e:
            logger.debug(f"tc_content.db lookup failed for {domain}: {e}")

    if _TC_JSON_CACHE is None:
        tc_path = Path(TC_CACHE_JSON_PATH)
        raw = _load_json_cache(tc_path)
        _TC_JSON_CACHE = raw if isinstance(raw, dict) else {}
        _JSON_CACHE.pop(str(tc_path), None)
    rec = _TC_JSON_CACHE.get(dom) or _TC_JSON_CACHE.get(f"www.{dom}")
    if isinstance(rec, dict):
        return str(rec.get("html") or ""), str(rec.get("md") or "")
    return "", ""


def _valid_email(email: str) -> bool:
    e = email.strip().lower()
    if not e or "@" not in e or len(e) > 100:
        return False
    if "[email" in e or e.startswith("[") or "protected]" in e:
        return False
    if e.endswith(_IGNORED_EMAIL_EXTS):
        return False
    dom_part = e.split("@", 1)[1]
    if "." not in dom_part:
        return False
    if any(bad in dom_part for bad in _IGNORED_EMAIL_DOMAINS):
        return False
    return True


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


def _clean_social_url(url: str) -> str:
    u = str(url or "").strip().split("?")[0].split("#")[0].rstrip("/")
    m_li = re.search(r"linkedin\.com/company/([^/?#]+)", u, re.IGNORECASE)
    if m_li:
        return f"https://www.linkedin.com/company/{m_li.group(1)}"
    return u


_COUNTRY_CALLING_CODES = (
    ("india", "91"),
    ("united states", "1"), ("usa", "1"), ("u.s.a", "1"), ("canada", "1"),
    ("california", "1"), ("new york", "1"), ("texas", "1"), ("florida", "1"),
    ("united kingdom", "44"), ("england", "44"), ("scotland", "44"), ("uk", "44"),
    ("australia", "61"), ("new south wales", "61"), ("victoria", "61"),
    ("singapore", "65"),
    ("united arab emirates", "971"), ("dubai", "971"), ("abu dhabi", "971"),
    ("germany", "49"),
    ("france", "33"),
    ("netherlands", "31"),
    ("switzerland", "41"),
    ("sweden", "46"),
    ("spain", "34"),
    ("italy", "39"),
    ("japan", "81"),
    ("china", "86"),
    ("south korea", "82"),
    ("brazil", "55"),
    ("mexico", "52"),
    ("israel", "972"),
    ("indonesia", "62"),
    ("malaysia", "60"),
    ("philippines", "63"),
    ("thailand", "66"),
    ("vietnam", "84"),
    ("nigeria", "234"),
    ("south africa", "27"),
    ("kenya", "254"),
    ("new zealand", "64"),
    ("ireland", "353"),
    ("poland", "48"),
)

_TLD_CALLING_CODES = {
    ".in": "91",
    ".co.uk": "44", ".uk": "44",
    ".au": "61", ".com.au": "61",
    ".sg": "65", ".com.sg": "65",
    ".ae": "971",
    ".de": "49",
    ".fr": "33",
    ".nl": "31",
    ".ch": "41",
    ".se": "46",
    ".es": "34",
    ".it": "39",
    ".jp": "81",
    ".cn": "86",
    ".kr": "82",
    ".br": "55",
    ".mx": "52",
    ".ca": "1",
    ".us": "1",
    ".il": "972",
    ".id": "62",
    ".my": "60",
    ".ph": "63",
    ".th": "66",
    ".vn": "84",
    ".nz": "64",
    ".ie": "353",
    ".pl": "48",
    ".za": "27",
}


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
    Normalize phone number(s) into compact E.164 format starting with `+` + country code +
    subscriber digits with NO spaces/dashes/parentheses (e.g. `+919811618476`).
    """
    raw = str(raw_phone or "").strip().lstrip("'")
    if not raw or raw.lower() in ("null", "none", "n/a", "na", "-"):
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
            # Handle duplicate national trunk 0 after country code (e.g. +9109811618476 -> +919811618476)
            if digits.startswith("910") and len(digits) == 13:
                digits = "91" + digits[3:]
            formatted = f"+{digits}"
        else:
            # No explicit '+': check 10-digit national or country-prefixed forms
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


def _normalize_logo_url(raw_url: str, domain: str = "") -> str:
    """
    Resolve relative logo URLs and unwrap Next.js `/_next/image?url=...` proxies
    to a direct absolute HTTP/HTTPS image URL; reject invalid placeholders.
    """
    u = str(raw_url or "").strip().strip("'\"")
    if not u:
        return ""
    low = u.lower()
    if low.startswith(("data:", "blob:", "javascript:")) or "static.licdn.com" in low:
        return ""

    # Unwrap Next.js image proxy (`/_next/image?url=%2Flogo.png&w=640&q=75`)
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
    """Verify via live HTTP request that `url` returns status 200 and image content."""
    if not url or not url.lower().startswith(("http://", "https://")):
        return False
    if session is None or not hasattr(session, "get"):
        return True
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*;q=0.8"}
    try:
        if hasattr(session, "head"):
            async with session.head(url, headers=headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=8), ssl=False) as resp:
                if resp.status in (200, 206):
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if ctype.startswith("image/"):
                        return True
                    if "text/html" in ctype or "application/json" in ctype:
                        return False
        async with session.get(url, headers=headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10), ssl=False) as resp:
            if resp.status not in (200, 206):
                return False
            ctype = str(getattr(resp, "headers", {}).get("Content-Type") or "").lower()
            if ctype.startswith("image/"):
                return True
            if "text/html" in ctype or "application/json" in ctype:
                return False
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


def _extract_social_from_text(blob: str) -> Tuple[str, str]:
    """Return `(linkedin_url, comma_joined_social_media_urls)` from HTML or text."""
    linkedin = ""
    socials: List[str] = []
    seen_socials = set()

    li_matches = _LINKEDIN_RE.findall(blob)
    if li_matches:
        linkedin = _clean_social_url(li_matches[0].rstrip("\"',);>"))

    for rx, base in (
        (_TWITTER_RE, "https://twitter.com/"),
        (_FACEBOOK_RE, "https://facebook.com/"),
        (_INSTAGRAM_RE, "https://instagram.com/"),
    ):
        for handle in rx.findall(blob):
            hl = handle.strip().lower().rstrip("/")
            if not hl or hl in _IGNORED_SOCIAL_HANDLES:
                continue
            cand = f"{base}{handle.strip()}"
            if cand.lower() not in seen_socials:
                seen_socials.add(cand.lower())
                socials.append(cand)
                break

    return linkedin, ", ".join(socials)


def extract_year(val: str) -> str:
    """Extract a valid 4-digit founding year (1700..current year), ignoring future/copyright years."""
    m = re.search(r"\b(17|18|19|20)\d{2}\b", str(val or ""))
    if not m:
        return ""
    y = int(m.group(0))
    return m.group(0) if 1700 <= y <= datetime.now().year else ""


def _to_ascii(text: str) -> str:
    """Transliterate accented Latin characters to ASCII."""
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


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
_PLATFORM_HOSTS = {
    "wordpress.com", "wordpress.org", "framer.app", "framer.com",
    "wix.com", "squarespace.com", "webflow.io", "webflow.com",
    "shopify.com", "myshopify.com", "github.io", "github.com",
    "blogspot.com", "weebly.com", "strikingly.com", "cargo.site",
    "notion.site", "sites.google.com",
}
_CMS_TITLES = {
    "wordpress", "wix", "squarespace", "webflow", "shopify",
    "ghost", "joomla", "drupal", "weebly", "strikingly",
    "blogger", "tumblr", "medium", "notion", "framer",
    "plesk", "cpanel", "webmail", "apache", "nginx", "iis",
    "cloudflare", "vercel", "netlify", "heroku", "render",
    "godaddy", "namecheap", "hugedomains", "sedo", "dan.com",
    "default", "test", "example", "index", "home", "welcome",
}


def _is_platform_domain(domain: str) -> bool:
    d = (domain or "").strip().lower()
    return any(d == h or d.endswith("." + h) for h in _PLATFORM_HOSTS)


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
    """Rule-based company name cleaner ported from cpt_pipeline_new/name_cleaner.py."""
    s = (name or "").strip()
    if not s or s.lower() in ("null", "none", "n/a", "na", "-"):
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
    return _to_ascii(s)


_LOCATION_FORMAT_RULES = (
    'Output format: "City - State - Country" using Title Case and full official names. '
    'Use English spellings/transliteration. Expand abbreviations (NSW -> New South Wales, '
    'CA -> California, UAE -> United Arab Emirates, UK -> United Kingdom, USA -> United States). '
    'If City + Country and no state is known: "City - Country". If only Country: "Country".'
)


def extract_html_contacts_and_meta(raw_html: str = "", cleaned_text: str = "", domain: str = "") -> Dict[str, str]:
    """
    Deterministically extract Company Data Points from untouched `raw_html`
    (preserving `<header>`, `<footer>`, `<a href='mailto:/tel:'>`, JSON-LD, meta tags,
    logos, social handles), falling back to `cleaned_text`.
    """
    out = {
        "company_name": "",
        "fy": "",
        "logo": "",
        "address": "",
        "linkedin": "",
        "social_media": "",
        "email": "",
        "phone": "",
    }
    emails: List[str] = []
    seen_emails = set()
    phones: List[str] = []
    seen_phones = set()

    def _add_email(cand: str):
        c = cand.strip().rstrip(".,;:)>\"'")
        cl = c.lower()
        if _valid_email(c) and cl not in seen_emails:
            seen_emails.add(cl)
            emails.append(c)

    def _add_phone(cand: str):
        c = re.sub(r"\s+", " ", cand.strip())
        digits = re.sub(r"\D", "", c)
        if 7 <= len(digits) <= 15 and digits not in seen_phones:
            seen_phones.add(digits)
            phones.append(c)

    visible_text_parts: List[str] = []
    if raw_html and raw_html.strip():
        try:
            soup = BeautifulSoup(raw_html, _BS4_PARSER)

            # 1. JSON-LD Organization / LocalBusiness schema
            for ld in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
                raw_ld = ld.string or ld.get_text() or ""
                if not raw_ld.strip():
                    continue
                try:
                    parsed = json.loads(raw_ld)
                    objs = parsed if isinstance(parsed, list) else (parsed.get("@graph", [parsed]) if isinstance(parsed, dict) else [])
                    for obj in objs:
                        if not isinstance(obj, dict):
                            continue
                        if not out["company_name"] and obj.get("name"):
                            out["company_name"] = str(obj["name"]).strip()
                        if not out["fy"] and obj.get("foundingDate"):
                            out["fy"] = _clean_fy(obj["foundingDate"])
                        if not out["logo"] and obj.get("logo"):
                            lv = obj["logo"]
                            out["logo"] = str(lv.get("url") if isinstance(lv, dict) else lv).strip()
                        if not out["address"] and obj.get("address"):
                            out["address"] = _format_jsonld_address(obj["address"])
                        if obj.get("email"):
                            _add_email(str(obj["email"]).replace("mailto:", ""))
                        if obj.get("telephone"):
                            _add_phone(str(obj["telephone"]))
                        same_as = obj.get("sameAs")
                        if isinstance(same_as, list):
                            li, sm = _extract_social_from_text(" ".join(str(x) for x in same_as))
                            if li and not out["linkedin"]:
                                out["linkedin"] = li
                            if sm and not out["social_media"]:
                                out["social_media"] = sm
                except Exception:
                    pass

            # 2. Meta tags & <title>
            og_site = soup.find("meta", attrs={"property": "og:site_name"})
            if not out["company_name"] and og_site and og_site.get("content"):
                out["company_name"] = str(og_site["content"]).strip()
            if not out["company_name"] and soup.title and soup.title.string:
                t_raw = soup.title.string.strip()
                t_clean = re.split(r"\s*[\|\-–—:]\s*", t_raw)[0].strip()
                if 2 <= len(t_clean) <= 80:
                    out["company_name"] = t_clean

            # 3. Logo discovery (JSON-LD > img with logo in attr > og:image)
            if not out["logo"]:
                for img in soup.find_all("img", src=True):
                    src = str(img.get("src") or "").strip()
                    if not src or src.startswith("data:"):
                        continue
                    meta_sig = " ".join([
                        src,
                        str(img.get("alt") or ""),
                        " ".join(img.get("class") or []) if isinstance(img.get("class"), list) else str(img.get("class") or ""),
                        str(img.get("id") or ""),
                    ]).lower()
                    if "logo" in meta_sig:
                        out["logo"] = src
                        break
            if not out["logo"]:
                og_img = soup.find("meta", attrs={"property": "og:image"})
                if og_img and og_img.get("content"):
                    cand_logo = str(og_img["content"]).strip()
                    if cand_logo and not cand_logo.startswith("data:"):
                        out["logo"] = cand_logo

            # 4. Anchor links (mailto:, tel:, social profiles)
            href_blob_parts: List[str] = []
            for a_tag in soup.find_all("a", href=True):
                href = str(a_tag.get("href") or "").strip()
                low = href.lower()
                if low.startswith("mailto:"):
                    _add_email(href[7:].split("?")[0])
                elif low.startswith("tel:"):
                    _add_phone(href[4:].split("?")[0])
                elif any(s in low for s in ("linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com")):
                    href_blob_parts.append(href)

            # 5. <address> tag
            if not out["address"]:
                addr_tag = soup.find("address")
                if addr_tag:
                    addr_txt = re.sub(r"\s+", " ", addr_tag.get_text(" ", strip=True)).strip()
                    if 5 <= len(addr_txt) <= 220:
                        out["address"] = addr_txt

            # 6. Socials from anchor URLs + raw HTML
            li_a, sm_a = _extract_social_from_text(" ".join(href_blob_parts) + "\n" + raw_html)
            if li_a and not out["linkedin"]:
                out["linkedin"] = li_a
            if sm_a and not out["social_media"]:
                out["social_media"] = sm_a

            # 7. Strip script/style ONLY after extracting links/JSON-LD so visible contact text is clean
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            vis = soup.get_text(" ", strip=True)
            if vis:
                visible_text_parts.append(vis)
        except Exception as e:
            logger.debug(f"HTML contact parse failed for {domain}: {e}")

    if cleaned_text and cleaned_text.strip():
        visible_text_parts.append(cleaned_text.strip())

    combined_text = "\n".join(visible_text_parts)
    if combined_text:
        for e in _EMAIL_RE.findall(combined_text)[:10]:
            _add_email(e)
        if not phones:
            for p in _PHONE_RE.findall(combined_text)[:5]:
                _add_phone(p)
        if not out["fy"]:
            m_fy = _FY_RE.search(combined_text) or _COPY_RANGE_RE.search(combined_text)
            if m_fy:
                out["fy"] = _clean_fy(m_fy.group(1))
        if not out["linkedin"] or not out["social_media"]:
            li_t, sm_t = _extract_social_from_text(combined_text)
            if li_t and not out["linkedin"]:
                out["linkedin"] = li_t
            if sm_t and not out["social_media"]:
                out["social_media"] = sm_t

    if emails:
        out["email"] = ", ".join(emails[:3])
    if out["logo"]:
        out["logo"] = _normalize_logo_url(out["logo"], domain)
    if phones:
        normed = [normalize_phone_e164(p, domain=domain, address=out["address"]) for p in phones]
        normed_clean = []
        for n in normed:
            if n and n not in normed_clean:
                normed_clean.append(n)
        out["phone"] = ", ".join(normed_clean[:2])
    return out


async def _lookup_tracxn_smcp_api(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    tr_client: Any = None,
) -> Dict[str, str]:
    """Live Tracxn `/api/4.0/socialmediainternal` fallback for missing CDP/LinkedIn fields."""
    if session is None or os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").lower() != "true":
        return {}
    dom = _norm_domain(domain)
    if not dom:
        return {}

    token = ""
    if tr_client is not None:
        try:
            if hasattr(tr_client, "_acquire_token"):
                token = await tr_client._acquire_token()
            elif hasattr(tr_client, "get_token"):
                token = tr_client.get_token()
        except Exception:
            token = ""
    if not token:
        from common.key_manager import get_sheet_tracxn_tokens
        raw_toks = get_sheet_tracxn_tokens()
        token = raw_toks[0] if raw_toks else os.getenv("TRACXN_API_TOKEN", "").strip()
    if not token:
        return {}

    variants = []
    for proto in ("https://", "http://"):
        for www in ("", "www."):
            for slash in ("", "/"):
                variants.append(f"{proto}{www}{dom}{slash}")

    payload = {
        "dataset": "search",
        "filter": {"website": variants},
        "sortField": [{"sortField": "createdDate", "order": "DESC"}],
        "from": 0,
        "size": 10,
    }
    headers = {
        "accessToken": token,
        "x-request-source": _XREQ_SRC,
        "Content-Type": "application/json",
    }
    try:
        async with session.post(SMCP_API_URL, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                return {}
            data = await resp.json()
            for item in data.get("result") or []:
                w_dom = _norm_domain(item.get("website") or "")
                if w_dom == dom:
                    return {
                        "company_name": str(item.get("companyName") or "").strip(),
                        "fy": _clean_fy(item.get("foundedYear") or ""),
                        "logo": str(item.get("logo") or "").strip(),
                        "address": _format_hq_country(item.get("headquarters") or "", item.get("countryCode") or ""),
                        "linkedin": str(item.get("linkedInUrl") or "").strip(),
                    }
    except Exception as e:
        logger.debug(f"Live SMCP lookup failed for {domain}: {e}")
    return {}


async def _lookup_serper_linkedin(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    company_name: str = "",
) -> str:
    """Optional live Serper Google Search fallback for LinkedIn company URL."""
    api_key = os.getenv("SERPER_API_KEY", "").strip()
    if not api_key or session is None:
        return ""
    from common.external_api_tracker import (
        is_credit_exhausted_response,
        is_provider_circuit_open,
        record_external_api_call,
        reset_provider_circuit,
        trip_provider_circuit,
    )
    if is_provider_circuit_open("serper"):
        return ""
    q = f'site:linkedin.com/company "{_norm_domain(domain)}"'
    if company_name:
        q = f'site:linkedin.com/company ("{company_name}" OR "{_norm_domain(domain)}")'
    try:
        async with session.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": q, "num": 5},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                err_body = ""
                try:
                    err_body = (await resp.text())[:300]
                except Exception:
                    pass
                record_external_api_call("serper", outcome="error")
                if is_credit_exhausted_response("serper", resp.status, err_body):
                    trip_provider_circuit("serper", reason=f"HTTP {resp.status}: {err_body[:120]}")
                return ""
            reset_provider_circuit("serper")
            data = await resp.json()
            for item in data.get("organic") or []:
                link = str(item.get("link") or "").strip()
                if "linkedin.com/company/" in link.lower():
                    record_external_api_call("serper", outcome="hit")
                    return _clean_social_url(link)
            record_external_api_call("serper", outcome="miss")
    except Exception:
        record_external_api_call("serper", outcome="error")
    return ""


async def _lookup_companyenrich(session: Optional[aiohttp.ClientSession], domain: str) -> Dict[str, str]:
    api_key = os.getenv("COMPANYENRICH_API_KEY", "").strip()
    if not api_key or session is None:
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
    dom = _norm_domain(domain)
    url = f"https://api.companyenrich.com/companies/enrich?domain={dom}"
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status == 200:
                reset_provider_circuit("enrichment")
                d = await resp.json()
                loc = d.get("location") or {}
                city = loc.get("city", "")
                state = loc.get("state", "")
                country = loc.get("country", "")
                addr = ", ".join(filter(None, [city, state, country]))
                socials = d.get("socials") or {}
                social_urls = []
                for sk in ("twitter_url", "facebook_url", "instagram_url", "youtube_url"):
                    sv = str(socials.get(sk) or "").strip()
                    if sv:
                        social_urls.append(sv)
                res = {
                    "company_name": str(d.get("name") or "").strip(),
                    "fy": _clean_fy(d.get("founded_year") or ""),
                    "logo": str(d.get("logo_url") or "").strip(),
                    "address": addr,
                    "linkedin": str(socials.get("linkedin_url") or "").strip(),
                    "social_media": ", ".join(social_urls),
                }
                record_external_api_call("enrichment", outcome="hit" if any(res.values()) else "miss")
                return res
            err_body = ""
            if resp.status != 404:
                try:
                    err_body = (await resp.text())[:300]
                except Exception:
                    pass
            record_external_api_call("enrichment", outcome="miss" if resp.status == 404 else "error")
            if is_credit_exhausted_response("enrichment", resp.status, err_body):
                trip_provider_circuit("enrichment", reason=f"HTTP {resp.status}: {err_body[:120]}")
    except Exception as e:
        record_external_api_call("enrichment", outcome="error")
        logger.debug(f"CompanyEnrich lookup failed for {domain}: {e}")
    return {}


def _get_dedicated_nvidia_keys() -> List[str]:
    """Collect strictly per-sheet dedicated CDP NVIDIA NIM keys (+ idle same-desktop sibling if idle)."""
    from common.key_manager import get_sheet_nim_keys
    sheet_cdp = get_sheet_nim_keys("CDP", include_idle_sibling=True)
    if sheet_cdp:
        return sheet_cdp
    keys: List[str] = []
    for k, v in os.environ.items():
        if k.startswith("NVIDIA_KEY_") and v.strip():
            keys.append(v.strip())

    def _key_sort(env_name: str) -> int:
        try:
            return int(env_name.split("_")[-1])
        except Exception:
            return 999

    env_names = sorted([k for k in os.environ if k.startswith("NVIDIA_KEY_") and os.environ[k].strip()], key=_key_sort)
    ordered = [os.environ[k].strip() for k in env_names]
    return list(dict.fromkeys(ordered or keys))


def _get_overflow_nvidia_keys() -> List[str]:
    """Return this sheet's dedicated SD_LD NIM keys as secondary CDP overflow (zero cross-sheet collision)."""
    from common.key_manager import get_sheet_nim_keys
    cdp_set = set(_get_dedicated_nvidia_keys())
    sd_keys = get_sheet_nim_keys("SD_LD", include_idle_sibling=True)
    return [k for k in sd_keys if k and k not in cdp_set]


def _get_cdp_nim_semaphore(key_count: int) -> asyncio.Semaphore:
    loop_id = id(asyncio.get_running_loop())
    limit = max(4, key_count * 3)
    entry = _CDP_NIM_SEMAPHORES.get(loop_id)
    if entry is None or entry[0] != limit:
        sem = asyncio.Semaphore(limit)
        _CDP_NIM_SEMAPHORES[loop_id] = (limit, sem)
        return sem
    return entry[1]


async def _call_dedicated_nvidia_nim(
    session: Optional[aiohttp.ClientSession],
    prompt: str,
    max_tokens: int = 512,
) -> str:
    """Call NVIDIA NIM using dedicated sheet CDP keys (+ sheet SD_LD overflow on 429) with cooldowns."""
    from common.local_cache import is_nim_drain_cutoff_window, is_5am_ist_cutoff
    if is_nim_drain_cutoff_window() or is_5am_ist_cutoff():
        return ""
    primary_keys = _get_dedicated_nvidia_keys()
    overflow_keys = _get_overflow_nvidia_keys()
    keys = list(dict.fromkeys(list(primary_keys) + list(overflow_keys)))
    if not keys or session is None:
        return ""
    model = os.getenv("NVIDIA_SD_LD_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b").strip()
    endpoint = os.getenv("NVIDIA_ENDPOINT", "https://integrate.api.nvidia.com/v1/chat/completions").strip()

    sem = _get_cdp_nim_semaphore(len(keys))
    max_attempts = min(max(len(keys), 2), 6)
    start_idx = abs(hash(prompt[:64])) % max(1, len(primary_keys) or len(keys))

    async with sem:
        for offset in range(max_attempts):
            now = time.monotonic()
            api_key = None
            for probe in range(len(keys)):
                cand = keys[(start_idx + offset + probe) % len(keys)]
                if _CDP_NIM_COOLDOWNS.get(cand, 0.0) <= now:
                    api_key = cand
                    break
            if api_key is None:
                await asyncio.sleep(1.5)
                api_key = keys[(start_idx + offset) % len(keys)]

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": "Return strict JSON only. Leave unknown fields as empty string \"\"."},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": max_tokens,
                "temperature": 0.0,
                "stream": False,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            try:
                async with session.post(endpoint, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        choices = data.get("choices", [])
                        if choices:
                            msg = choices[0].get("message", {})
                            txt = str(msg.get("content") or "").strip()
                            if txt:
                                return txt
                    elif resp.status == 429:
                        _CDP_NIM_COOLDOWNS[api_key] = time.monotonic() + 5.0
                        continue
                    elif resp.status in (401, 403):
                        _CDP_NIM_COOLDOWNS[api_key] = time.monotonic() + 120.0
                        continue
                    elif resp.status >= 500:
                        _CDP_NIM_COOLDOWNS[api_key] = time.monotonic() + 3.0
                        continue
            except Exception:
                _CDP_NIM_COOLDOWNS[api_key] = time.monotonic() + 2.0
                continue
    return ""


def _extract_about_contact_urls(raw_html: str, domain: str, limit: int = 3) -> List[str]:
    """Select up to `limit` internal About/Contact/Company URLs from homepage HTML."""
    if not raw_html or not domain:
        return []
    dom = _norm_domain(domain)
    if not dom:
        return []
    base_url = f"https://{dom}"
    sub_keywords = ("about", "contact", "company", "who-we-are", "our-story", "team", "location")
    skip_exts = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".pdf", ".css", ".js", ".zip")
    scored: List[Tuple[int, str]] = []
    seen = set()
    try:
        soup = BeautifulSoup(raw_html, _BS4_PARSER)
        for a_tag in soup.find_all("a", href=True):
            href = str(a_tag.get("href") or "").strip()
            if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            full_u = urljoin(base_url, href).split("#")[0].strip()
            parsed = urlparse(full_u)
            host = (parsed.netloc or "").lower().lstrip("www.")
            if host != dom and not host.endswith("." + dom):
                continue
            path_low = (parsed.path or "").lower().rstrip("/")
            if not path_low or path_low.endswith(skip_exts) or "/blog/" in path_low:
                continue
            anchor_txt = re.sub(r"\s+", " ", (a_tag.get_text(" ", strip=True) or "")).lower()
            sig = f"{path_low} {anchor_txt}"
            if any(k in sig for k in sub_keywords) and full_u not in seen:
                seen.add(full_u)
                pri = 0 if any(k in path_low for k in ("about", "contact", "company")) else 1
                scored.append((pri, full_u))
    except Exception:
        return []
    scored.sort(key=lambda x: x[0])
    return [u for _, u in scored[:limit]]


async def _fetch_about_contact_subpages(
    session: aiohttp.ClientSession,
    domain: str,
    home_html: str,
) -> Tuple[List[Dict[str, str]], str]:
    """Fetch up to 2 internal About/Contact subpages concurrently for missing CDP fields (capped at 512KB)."""
    from common.local_cache import is_pre_cutoff_window, is_5am_ist_cutoff
    if is_pre_cutoff_window() or is_5am_ist_cutoff():
        return [], ""
    urls = await asyncio.to_thread(_extract_about_contact_urls, home_html, domain, 2)
    if not urls:
        return [], ""

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }

    def _parse_subpage(sub_html: str) -> Tuple[Dict[str, str], str]:
        sp = BeautifulSoup(sub_html, _BS4_PARSER)
        meta = extract_html_contacts_and_meta(raw_html=sub_html, domain=domain)
        for tag in sp(["script", "style", "noscript"]):
            tag.decompose()
        txt = re.sub(r"\s+", " ", sp.get_text(" ", strip=True)).strip()
        return meta, txt[:1500]

    async def _get_one(u: str) -> Tuple[Optional[Dict[str, str]], str]:
        try:
            async with session.get(u, headers=headers, timeout=aiohttp.ClientTimeout(total=5.0), ssl=False) as resp:
                if not (200 <= resp.status < 300):
                    return None, ""
                raw_b = await resp.content.read(MAX_CDP_SUBPAGE_BYTES)
                sub_html = raw_b.decode("utf-8", errors="replace") if raw_b else ""
                if not sub_html or len(sub_html) < 100:
                    return None, ""
                return await asyncio.to_thread(_parse_subpage, sub_html)
        except Exception:
            return None, ""

    results = await asyncio.gather(*(_get_one(u) for u in urls), return_exceptions=True)
    metas: List[Dict[str, str]] = []
    texts: List[str] = []
    for res in results:
        if isinstance(res, tuple):
            m, t = res
            if isinstance(m, dict):
                metas.append(m)
            if t:
                texts.append(t)
    return metas, "\n\n".join(texts)[:3000]


def _merge_cdp(target: Dict[str, str], source: Dict[str, Any]) -> None:
    for k in target:
        if not target[k] and source.get(k):
            val = str(source[k]).strip()
            if val and val.lower() not in ("null", "none", "n/a", "na", "-"):
                target[k] = val


def _apply_verified_li_fields(
    target: Dict[str, str],
    verified_li_fields: Dict[str, str],
    source: Dict[str, Any],
    fields: Tuple[str, ...] = ("company_name", "fy", "logo", "address"),
) -> None:
    """Overwrite website-scraped CDP fields with verified LinkedIn/DB fields when present."""
    for k in fields:
        raw_v = source.get(k)
        if not raw_v:
            continue
        val = str(raw_v).strip()
        if not val or val.lower() in ("null", "none", "n/a", "na", "-"):
            continue
        if k == "fy":
            val = _clean_fy(val)
            if not val:
                continue
        target[k] = val
        verified_li_fields[k] = val


def _col_num_to_a1(col_1based: int) -> str:
    n = int(col_1based)
    out = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))


def _parse_railway_sheet_row(row: List[Any]) -> Dict[str, Any]:
    def _g(idx_1based: int) -> str:
        i = idx_1based - 1
        return str(row[i] if len(row) > i else "").strip()

    status = _g(4)
    error_col = None
    for i in range(len(row) - 1, 3, -1):
        val = str(row[i] or "").strip()
        if val.lower().startswith("http_"):
            error_col = i + 1
            break
    is_429 = "http_429" in status.lower() or (
        error_col is not None and "http_429" in str(row[error_col - 1] or "").strip().lower()
    )
    return {
        "domain": _g(1),
        "linkedin": _g(2),
        "ticket": _g(3).lower(),
        "status": status,
        "name": _g(5),
        "company_name": _g(5),
        "location": _g(12),
        "headquarters": _g(12),
        "countryCode": _g(13),
        "fy": _g(14),
        "website": _g(15),
        "about": _g(16),
        "logo": _g(20),
        "is_429": is_429,
        "error_col": error_col,
    }


_RAILWAY_WS_CACHE: Dict[int, Tuple[float, Any]] = {}
_RAILWAY_WS_TTL_SEC = 900.0


async def _default_open_railway_worksheet():
    """Open and cache the active Railway LinkedIn `DataBase` worksheet per event loop."""
    import gspread_asyncio
    from google.oauth2.service_account import Credentials

    sheet_id = (get_sheet_id("RAILWAY_SPREADSHEET_ID") or RAILWAY_SPREADSHEET_ID).strip()
    tab_name = (get_sheet_str("RAILWAY_SHEET_NAME") or RAILWAY_SHEET_NAME).strip()
    if not sheet_id:
        return None

    loop_id = id(asyncio.get_running_loop())
    cached = _RAILWAY_WS_CACHE.get(loop_id)
    now = time.monotonic()
    if cached is not None and (now - cached[0]) < _RAILWAY_WS_TTL_SEC:
        return cached[1]

    _, _, _ = _get_railway_locks()
    write_lock, read_lock, _ = _get_railway_locks()
    async with read_lock:
        cached = _RAILWAY_WS_CACHE.get(loop_id)
        if cached is not None and (time.monotonic() - cached[0]) < _RAILWAY_WS_TTL_SEC:
            return cached[1]
        scopes = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
        # Prefer backup SA for Railway polling so primary SA quota stays dedicated to main FWD sheets
        for env_var in ("GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON", "GOOGLE_SERVICE_ACCOUNT_JSON"):
            raw = os.getenv(env_var, "").strip()
            if not raw:
                continue
            try:
                creds = Credentials.from_service_account_info(json.loads(raw), scopes=scopes)
                agcm = gspread_asyncio.AsyncioGspreadClientManager(lambda c=creds: c)
                agc = await agcm.authorize()
                sh = await agc.open_by_key(sheet_id)
                ws = await sh.worksheet(tab_name)
                _RAILWAY_WS_CACHE[loop_id] = (time.monotonic(), ws)
                return ws
            except Exception as exc:
                logger.debug(f"Railway worksheet open via {env_var} failed: {exc}")
    return None


_open_railway_worksheet = _default_open_railway_worksheet


async def _rw_get_values(ws: Any, cell_range: Optional[str] = None) -> List[List[Any]]:
    import inspect
    if hasattr(ws, "get_values"):
        res = ws.get_values(cell_range) if cell_range else ws.get_values()
    elif hasattr(ws, "get_all_values"):
        res = ws.get_all_values()
    else:
        return []
    return await res if inspect.isawaitable(res) else res


def _is_stop_requested() -> bool:
    stop_env = os.getenv("STOP_FILE", "").strip()
    if stop_env and os.path.exists(stop_env):
        return True
    return any(
        os.path.exists(p)
        for p in (
            BASE_DIR / ".stop_requested",
            BASE_DIR / "Sheet1" / ".stop_requested",
        )
    )


class CptRailwayBatchCoordinator:
    """
    Process-wide shared Railway LinkedIn validator for CPT/CDP extraction.
    Replaces per-worker unbatched append_row() + 20s full-sheet polling + 300s blocking waits
    with:
      - Single batched ws.append_rows() every `flush_interval_sec` (default 10s)
      - Single shared ws.get_values("A:T") read once every 2 minutes (`refresh_interval_sec=120s`)
      - O(1) dictionary lookup and asyncio.Event wakeup with bounded `wait_timeout_sec` (default 140s)
    """

    def __init__(
        self,
        ws_getter: Optional[Callable[[], Any]] = None,
        flush_interval_sec: Optional[float] = None,
        refresh_interval_sec: Optional[float] = None,
        wait_timeout_sec: Optional[float] = None,
    ):
        self._ws_getter = ws_getter or (lambda: _open_railway_worksheet())
        self.flush_interval_sec = float(
            flush_interval_sec
            if flush_interval_sec is not None
            else os.getenv("RAILWAY_FLUSH_INTERVAL_SEC", "10.0")
        )
        self.refresh_interval_sec = float(
            refresh_interval_sec
            if refresh_interval_sec is not None
            else os.getenv("RAILWAY_REFRESH_INTERVAL_SEC", "120.0")
        )
        self.wait_timeout_sec = float(
            wait_timeout_sec
            if wait_timeout_sec is not None
            else os.getenv("RAILWAY_WAIT_TIMEOUT_SEC", "140.0")
        )
        self._ws = None
        from collections import OrderedDict
        self._rows_by_li: "OrderedDict[str, Tuple[int, Dict[str, Any], str]]" = OrderedDict()
        self._rows_by_li_max = 50000
        self._known_li_keys: set = set()
        self._pending_append: Dict[str, Tuple[str, str]] = {}
        self._waiters: Dict[str, List[asyncio.Event]] = {}
        self._reopen_counts: Dict[str, int] = {}
        self._loaded_initial = False
        self._load_lock: Optional[asyncio.Lock] = None
        self._bg_task: Optional[asyncio.Task] = None
        self._stopped = False
        self._last_flush = 0.0
        self._last_refresh = 0.0

    async def _ensure_ws(self):
        if self._ws is None:
            self._ws = await self._ws_getter()
        return self._ws

    async def _refresh_once(self) -> None:
        try:
            ws = await self._ensure_ws()
            if ws is None:
                return
            rows = await _rw_get_values(ws, "A:T")
            reopen_reqs: List[Dict[str, Any]] = []
            max_429_retries = 3
            for r_idx, r_val in enumerate(rows[1:], start=2):
                if len(r_val) <= 1:
                    continue
                li_raw = str(r_val[1] or "").strip()
                li_k = _norm_linkedin_key(li_raw)
                if not li_k:
                    continue
                self._known_li_keys.add(li_k)
                parsed = _parse_railway_sheet_row(r_val)
                if parsed["ticket"] != "closed":
                    continue
                if parsed["is_429"]:
                    cnt = self._reopen_counts.get(li_k, 0)
                    if cnt < max_429_retries:
                        self._reopen_counts[li_k] = cnt + 1
                        reopen_reqs.append({"range": f"C{r_idx}:D{r_idx}", "values": [["open", ""]]})
                        err_c = parsed.get("error_col")
                        if err_c and err_c > 4:
                            col_l = _col_num_to_a1(err_c)
                            reopen_reqs.append({"range": f"{col_l}{r_idx}:{col_l}{r_idx}", "values": [[""]]})
                        continue
                self._rows_by_li[li_k] = (r_idx, parsed, li_raw)
                self._rows_by_li.move_to_end(li_k)
                while len(self._rows_by_li) > self._rows_by_li_max:
                    self._rows_by_li.popitem(last=False)
                self._pending_append.pop(li_k, None)
                for ev in self._waiters.get(li_k, []):
                    ev.set()

            if reopen_reqs and hasattr(ws, "batch_update"):
                try:
                    await ws.batch_update(reopen_reqs, value_input_option="RAW")
                except Exception as re_err:
                    logger.debug(f"CptRailwayBatchCoordinator batch reopen notice: {re_err}")

            self._loaded_initial = True
            self._last_refresh = time.monotonic()
        except Exception as e:
            self._ws = None
            try:
                _RAILWAY_WS_CACHE.pop(id(asyncio.get_running_loop()), None)
            except RuntimeError:
                pass
            logger.debug(f"CptRailwayBatchCoordinator refresh error: {e}")

    async def _flush_pending_once(self) -> None:
        if not self._pending_append:
            return
        to_write: List[Tuple[str, str, str]] = []
        for li_k, (dom, li_raw) in list(self._pending_append.items()):
            self._pending_append.pop(li_k, None)
            if li_k in self._known_li_keys:
                continue
            to_write.append((li_k, dom, li_raw))

        if not to_write:
            return

        ws = await self._ensure_ws()
        if ws is None:
            for li_k, dom, li_raw in to_write:
                self._pending_append.setdefault(li_k, (dom, li_raw))
            return

        batch_rows = [[dom, li_raw, "open"] for _, dom, li_raw in to_write]
        try:
            if hasattr(ws, "append_rows"):
                await ws.append_rows(batch_rows, value_input_option="RAW")
            else:
                for row in batch_rows:
                    await ws.append_row(row, value_input_option="RAW")
            for li_k, _, _ in to_write:
                self._known_li_keys.add(li_k)
            self._last_flush = time.monotonic()
        except Exception as e:
            self._ws = None
            try:
                _RAILWAY_WS_CACHE.pop(id(asyncio.get_running_loop()), None)
            except RuntimeError:
                pass
            for li_k, dom, li_raw in to_write:
                self._pending_append.setdefault(li_k, (dom, li_raw))
            logger.debug(f"CptRailwayBatchCoordinator batch append_rows error: {e}")

    def _ensure_started(self) -> None:
        if self._bg_task is None or self._bg_task.done():
            self._stopped = False
            self._bg_task = asyncio.create_task(self._background_loop())

    async def _background_loop(self) -> None:
        tick = max(0.01, min(self.flush_interval_sec, self.refresh_interval_sec, 1.0))
        while not self._stopped and not _is_stop_requested():
            try:
                await asyncio.sleep(tick)
                if self._stopped or _is_stop_requested():
                    break
                now = time.monotonic()
                if self._pending_append and (now - self._last_flush) >= self.flush_interval_sec:
                    await self._flush_pending_once()
                if self._waiters and (now - self._last_refresh) >= self.refresh_interval_sec:
                    await self._refresh_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"CptRailwayBatchCoordinator loop notice: {e}")

    async def _resolve_closed_entry(self, dom: str, li_raw: str, parsed: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
        if parsed["is_429"]:
            return "MISMATCH", {}
        cache_entry = {
            "ticket": "closed",
            "name": parsed["company_name"],
            "website": parsed["website"],
            "fy": parsed["fy"],
            "location": parsed["location"],
            "countryCode": parsed["countryCode"],
            "logo": parsed["logo"],
        }
        await _save_rw_cache_entry(li_raw, cache_entry)
        matched, rw_fields = _extract_rw_fields(dom, cache_entry)
        if matched:
            return "MATCH", rw_fields
        return "MISMATCH", {}

    async def validate_and_enrich(self, domain: str, linkedin_url: str) -> Tuple[str, Dict[str, str]]:
        dom = _norm_domain(domain)
        li_raw = str(linkedin_url or "").strip()
        li_k = _norm_linkedin_key(li_raw)
        if not dom or not li_k or "linkedin.com/company/" not in li_k:
            return "SKIPPED", {}

        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        if not self._loaded_initial:
            async with self._load_lock:
                if not self._loaded_initial:
                    await self._refresh_once()

        hit = self._rows_by_li.get(li_k)
        if hit is not None:
            _, parsed, stored_li = hit
            return await self._resolve_closed_entry(dom, stored_li or li_raw, parsed)

        if li_k not in self._known_li_keys and li_k not in self._pending_append:
            self._pending_append[li_k] = (dom, li_raw)

        ev = asyncio.Event()
        self._waiters.setdefault(li_k, []).append(ev)
        self._ensure_started()

        try:
            await asyncio.wait_for(ev.wait(), timeout=self.wait_timeout_sec)
        except asyncio.TimeoutError:
            pass
        finally:
            if li_k in self._waiters:
                try:
                    self._waiters[li_k].remove(ev)
                except ValueError:
                    pass
                if not self._waiters[li_k]:
                    self._waiters.pop(li_k, None)

        hit = self._rows_by_li.get(li_k)
        if hit is not None:
            _, parsed, stored_li = hit
            return await self._resolve_closed_entry(dom, stored_li or li_raw, parsed)
        return "SKIPPED", {}

    async def stop(self) -> None:
        self._stopped = True
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        self._bg_task = None


_CPT_RAILWAY_COORDS: Dict[Tuple[int, int], CptRailwayBatchCoordinator] = {}


def _get_cpt_railway_coordinator() -> CptRailwayBatchCoordinator:
    loop_id = id(asyncio.get_running_loop())
    fn_id = id(_open_railway_worksheet)
    key = (loop_id, fn_id)
    coord = _CPT_RAILWAY_COORDS.get(key)
    if coord is None:
        coord = CptRailwayBatchCoordinator(ws_getter=lambda: _open_railway_worksheet())
        _CPT_RAILWAY_COORDS[key] = coord
    return coord


class CptRailwayApiBatcher:
    """
    Sheetless HTTP batch client for the FastAPI Railway LinkedIn service (`POST /scrape/batch`).
    Coalesces concurrent worker lookups into single HTTP batch requests (default 1.0s window or
    25 items) instead of waiting 2+ minutes on Google Sheets polling.
    """

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_token: Optional[str] = None,
        batch_window_sec: float = 1.0,
        max_batch_size: int = 25,
    ):
        self.api_url = (api_url or os.getenv("RAILWAY_API_URL", "")).strip().rstrip("/")
        self.api_token = (
            api_token
            if api_token is not None
            else (os.getenv("RAILWAY_API_TOKEN", "").strip() or os.getenv("SERVICE_AUTH_TOKEN", "").strip())
        )
        self.batch_window_sec = max(0.01, float(batch_window_sec))
        self.max_batch_size = max(1, int(max_batch_size))
        from collections import OrderedDict
        self._mem_cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._mem_cache_max = 50000
        self._pending: Dict[str, Tuple[str, str, asyncio.Future]] = {}
        self._lock: Optional[asyncio.Lock] = None
        self._flush_task: Optional[asyncio.Task] = None
        self._session: Any = None
        self._stopped = False

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _flush_batch(self, delay: float = 0.0) -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        async with self._get_lock():
            if not self._pending:
                self._flush_task = None
                return
            batch_keys = list(self._pending.keys())[: self.max_batch_size]
            batch = [(k, *self._pending.pop(k)) for k in batch_keys]
            if self._pending:
                self._flush_task = asyncio.create_task(self._flush_batch(self.batch_window_sec))
            else:
                self._flush_task = None

        items = [{"domain": dom, "linkedin_url": li_raw} for _, dom, li_raw, _ in batch]
        headers = {"Content-Type": "application/json"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"

        results_map: Dict[str, Any] = {}
        try:
            sess = self._session
            own_sess = False
            if sess is None or getattr(sess, "closed", False):
                self._session = None
                sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
                own_sess = True
            try:
                async with sess.post(
                    f"{self.api_url}/scrape/batch",
                    json={"items": items},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        results_map = data.get("results") or {}
            finally:
                if own_sess:
                    await sess.close()
        except Exception as e:
            logger.debug(f"CptRailwayApiBatcher batch POST error: {e}")
        finally:
            for li_k, dom, li_raw, fut in batch:
                entry = results_map.get(li_k)
                if isinstance(entry, dict) and entry.get("status") == "done":
                    fields = entry.get("fields") or {}
                    cache_entry = {
                        "ticket": "closed",
                        "name": fields.get("name", ""),
                        "website": fields.get("website", ""),
                        "fy": fields.get("founded_year", ""),
                        "location": fields.get("headquarters", ""),
                        "countryCode": fields.get("country_code", ""),
                        "logo": fields.get("logo", ""),
                    }
                    self._mem_cache[li_k] = cache_entry
                    self._mem_cache.move_to_end(li_k)
                    while len(self._mem_cache) > self._mem_cache_max:
                        self._mem_cache.popitem(last=False)
                    if not fut.done():
                        fut.set_result(cache_entry)
                else:
                    if not fut.done():
                        fut.set_result(None)

    async def validate_and_enrich(
        self, session: Optional[aiohttp.ClientSession], domain: str, linkedin_url: str
    ) -> Tuple[str, Dict[str, str]]:
        dom = _norm_domain(domain)
        li_raw = str(linkedin_url or "").strip()
        li_k = _norm_linkedin_key(li_raw)
        if not dom or not li_k or "linkedin.com/company/" not in li_k or not self.api_url:
            return "SKIPPED", {}

        cached = self._mem_cache.get(li_k)
        if isinstance(cached, dict):
            self._mem_cache.move_to_end(li_k)
            matched, rw_fields = _extract_rw_fields(dom, cached)
            return ("MATCH", rw_fields) if matched else ("MISMATCH", {})

        async with self._get_lock():
            if session is not None and not getattr(session, "closed", False):
                self._session = session
            existing = self._pending.get(li_k)
            if existing is not None:
                fut = existing[2]
            else:
                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                self._pending[li_k] = (dom, li_raw, fut)
                if len(self._pending) >= self.max_batch_size:
                    if self._flush_task and not self._flush_task.done():
                        self._flush_task.cancel()
                    self._flush_task = asyncio.create_task(self._flush_batch(0.0))
                elif self._flush_task is None or self._flush_task.done():
                    self._flush_task = asyncio.create_task(self._flush_batch(self.batch_window_sec))

        try:
            entry = await asyncio.wait_for(asyncio.shield(fut), timeout=35.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return "SKIPPED", {}
        if isinstance(entry, dict):
            matched, rw_fields = _extract_rw_fields(dom, entry)
            return ("MATCH", rw_fields) if matched else ("MISMATCH", {})
        return "SKIPPED", {}

    async def stop(self) -> None:
        self._stopped = True
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
            self._flush_task = None
        for _, _, fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result(None)
        self._pending.clear()


_CPT_RAILWAY_API_BATCHERS: Dict[Tuple[int, str], CptRailwayApiBatcher] = {}


def _get_cpt_railway_api_batcher() -> Optional[CptRailwayApiBatcher]:
    api_url = os.getenv("RAILWAY_API_URL", "").strip().rstrip("/")
    if not api_url:
        return None
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, api_url)
    batcher = _CPT_RAILWAY_API_BATCHERS.get(key)
    if batcher is None:
        batcher = CptRailwayApiBatcher(api_url=api_url)
        _CPT_RAILWAY_API_BATCHERS[key] = batcher
    return batcher


async def _validate_and_enrich_linkedin_via_railway(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    linkedin_url: str,
) -> Tuple[str, Dict[str, str]]:
    """
    Validate a LinkedIn company URL against local SQLite/rw_cache first, then via the
    direct Railway FastAPI batch service (`RAILWAY_API_URL`) if configured, else the shared
    batched Railway Sheet coordinator (1 batched append_rows/10s + 1 shared sheet read every 2min).
    """
    dom = _norm_domain(domain)
    li_raw = str(linkedin_url or "").strip()
    li_k = _norm_linkedin_key(li_raw)
    if not dom or not li_k or "linkedin.com/company/" not in li_k:
        return "SKIPPED", {}

    # 1. Local `rw_cache.json`
    rw_cached = _get_rw_cache_by_linkedin().get(li_k)
    if isinstance(rw_cached, dict):
        matched, rw_fields = _extract_rw_fields(dom, rw_cached)
        if matched is True:
            return "MATCH", rw_fields
        if matched is False:
            return "MISMATCH", {}

    # 2. Local SQLite (`smcp_lookup.sqlite3`) keyed by LinkedIn URL (offloaded to thread)
    sql_matched, sql_fields = await asyncio.to_thread(_lookup_smcp_by_linkedin, li_raw, dom)
    if sql_matched is True:
        return "MATCH", sql_fields

    # 3a. Direct Sheetless Railway HTTP Batch API (if configured in .env)
    api_batcher = _get_cpt_railway_api_batcher()
    if api_batcher is not None and _open_railway_worksheet is _default_open_railway_worksheet:
        try:
            st, rw_f = await api_batcher.validate_and_enrich(session, dom, li_raw)
            if st in ("MATCH", "MISMATCH"):
                return st, rw_f
        except asyncio.CancelledError:
            raise
        except Exception as api_err:
            logger.debug(f"Railway HTTP API batch error for {dom}: {api_err}")

    # 3b. Live Railway Google Sheet fallback via batched coordinator
    can_use_live = (
        _open_railway_worksheet is not _default_open_railway_worksheet
        or isinstance(session, aiohttp.ClientSession)
    )
    if not can_use_live:
        if sql_matched is False:
            return "MISMATCH", {}
        return "SKIPPED", {}

    try:
        coord = _get_cpt_railway_coordinator()
        return await coord.validate_and_enrich(dom, li_raw)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(f"Railway validation error for {dom}: {exc}")
    return "SKIPPED", {}


_DEFAULT_VALIDATE_RW = _validate_and_enrich_linkedin_via_railway


async def validate_and_enrich_cdp_row(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    cdp_data: Dict[str, Any],
    *,
    clear_on_mismatch: bool = False,
) -> Tuple[str, Dict[str, str]]:
    """
    Validate an existing row's LinkedIn URL against Railway/local caches and return
    `(status, updated_cdp)` where `status` is 'MATCH', 'MISMATCH', or 'SKIPPED'.
    On MATCH, enriches/overwrites `company_name`, `fy`, `logo`, `address` and applies
    formatting/reachability checks. On MISMATCH, clears `linkedin` (plus `AB..AE` if
    `clear_on_mismatch=True`, or any `licdn.com` logo).
    """
    out: Dict[str, str] = {k: str(v or "").strip() for k, v in (cdp_data or {}).items()}
    dom = _norm_domain(domain)
    cur_li = str(out.get("linkedin") or "").strip()
    if not dom or not cur_li or "linkedin.com/company/" not in cur_li.lower():
        return "SKIPPED", out

    st, rw_fields = await _validate_and_enrich_linkedin_via_railway(session, dom, cur_li)
    if st == "MATCH":
        _apply_verified_li_fields(out, {}, rw_fields)
        if out.get("linkedin"):
            out["linkedin"] = _clean_social_url(out["linkedin"])
        if out.get("company_name"):
            cleaned_cn = rule_clean_company_name(out["company_name"], dom)
            if cleaned_cn and not _is_garbage_title(cleaned_cn):
                out["company_name"] = cleaned_cn
        if out.get("fy"):
            out["fy"] = extract_year(out["fy"]) or out["fy"]
        if out.get("address") and session is not None and _needs_address_prompt_formatting(out["address"]):
            fmt_addr, _ = await format_ie_address_and_phone(session, domain=dom, address=out["address"])
            if fmt_addr:
                out["address"] = fmt_addr
        if out.get("logo"):
            out["logo"] = _normalize_logo_url(out["logo"], dom) or out["logo"]
            if session is not None and out["logo"] and not await _verify_logo_reachable(session, out["logo"]):
                out["logo"] = ""
        if out.get("phone"):
            out["phone"] = normalize_phone_e164(out["phone"], domain=dom, address=out.get("address", ""))
    elif st == "MISMATCH":
        out["linkedin"] = ""
        if clear_on_mismatch:
            for k in ("company_name", "fy", "logo", "address"):
                out[k] = ""
        elif "licdn.com" in str(out.get("logo") or "").lower():
            out["logo"] = ""
    return st, out


def compute_cdp_needs_manual(cdp_data: Dict[str, Any]) -> bool:
    """
    Company Data Points manual curation gate:
      Requires manual work unless valid Company Name AND one of (Logo, FY, Address, LinkedIn).
    """
    from common.cdp_rules import has_min_publish_cdp
    return not has_min_publish_cdp(cdp_data or {})


async def extract_company_data_points(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    cleaned_text: str = "",
    raw_html: str = "",
    tr_client: Any = None,
) -> Dict[str, str]:
    """
    Extract all 8 Company Data Points (Cols AB..AI) via local DB/cache lookups,
    untouched raw HTML contact/meta extraction, optional live APIs, and NIM fallback.
    """
    result = {
        "company_name": "",
        "fy": "",
        "logo": "",
        "address": "",
        "linkedin": "",
        "social_media": "",
        "email": "",
        "phone": "",
    }
    dom = _norm_domain(domain)
    if not dom:
        return result

    verified_li_fields: Dict[str, str] = {}
    validated_li_keys: set = set()
    mismatched_li_keys: set = set()
    ext_contrib_by_li: Dict[str, List[str]] = {}
    trusted_html_fields: Dict[str, str] = {}
    field_sources: Dict[str, str] = {}

    def _is_known_mismatched_li(li_url: str) -> bool:
        lk = _norm_linkedin_key(li_url)
        if not lk:
            return False
        if lk in mismatched_li_keys:
            return True
        rw_entry = _get_rw_cache_by_linkedin().get(lk)
        if isinstance(rw_entry, dict):
            m, _ = _extract_rw_fields(dom, rw_entry)
            if m is False:
                return True
        return False

    def _merge_external(source: Dict[str, Any], source_label: str = "downloaded_data") -> None:
        if not isinstance(source, dict) or not source:
            return
        src_li = str(source.get("linkedin") or "").strip()
        lk = _norm_linkedin_key(src_li)
        if lk and _is_known_mismatched_li(src_li):
            return
        added_keys: List[str] = []
        for k in result:
            if not result[k] and source.get(k):
                val = str(source[k]).strip()
                if val and val.lower() not in ("null", "none", "n/a", "na", "-"):
                    result[k] = val
                    field_sources[k] = source_label
                    added_keys.append(k)
        if lk and added_keys:
            ext_contrib_by_li.setdefault(lk, []).extend(added_keys)

    async def _run_linkedin_validation_pass() -> None:
        cur_li = str(result.get("linkedin") or "").strip()
        cur_key = _norm_linkedin_key(cur_li)
        if not cur_key or cur_key in validated_li_keys:
            return
        validated_li_keys.add(cur_key)
        st, rw_fields = await _validate_and_enrich_linkedin_via_railway(session, dom, cur_li)
        if st == "MISMATCH":
            result["linkedin"] = ""
            field_sources.pop("linkedin", None)
            mismatched_li_keys.add(cur_key)
            for k in ext_contrib_by_li.pop(cur_key, ()):
                result[k] = ""
                field_sources.pop(k, None)
            _merge_cdp(result, trusted_html_fields)
            for k, v in trusted_html_fields.items():
                if v and not field_sources.get(k) and result.get(k):
                    field_sources[k] = "website"
        elif st == "MATCH":
            verified_li_fields["linkedin"] = cur_li
            before_vals = {k: result.get(k, "") for k in result}
            _apply_verified_li_fields(result, verified_li_fields, rw_fields)
            for k in result:
                if result.get(k) and result.get(k) != before_vals.get(k):
                    field_sources[k] = "linkedin"

    # 1. Local SQLite (`smcp_lookup.sqlite3`, offloaded to thread)
    smcp_local = await asyncio.to_thread(_lookup_smcp_sqlite, dom)
    _merge_external(smcp_local, source_label="downloaded_data")

    # 2. `logo_picks.json` (domain-indexed)
    if not result["logo"]:
        lp = _get_logo_picks().get(dom, "")
        if lp:
            result["logo"] = lp
            field_sources["logo"] = "downloaded_data"

    # 3. `ce_cache.json`
    ce_cache = _get_ce_cache()
    ce_hit = ce_cache.get(dom) or ce_cache.get(f"www.{dom}")
    if isinstance(ce_hit, dict):
        _merge_external({
            "company_name": ce_hit.get("name") or ce_hit.get("company_name") or "",
            "fy": _clean_fy(ce_hit.get("founded_year") or ce_hit.get("fy") or ""),
            "logo": ce_hit.get("logo_url") or ce_hit.get("logo") or "",
            "address": ce_hit.get("address") or ce_hit.get("headquarters") or "",
            "linkedin": ce_hit.get("linkedin_url") or ce_hit.get("linkedin") or "",
            "social_media": ce_hit.get("social_media") or "",
            "email": ce_hit.get("email") or "",
            "phone": ce_hit.get("phone") or "",
        }, source_label="third_party_enrichment")

    # 4. Candidate LinkedIn maps (`serper_candidates.json`, `ddgs_candidates.json`)
    if not result["linkedin"]:
        cand_li = _get_candidate_linkedin_map().get(dom, "")
        if cand_li and not _is_known_mismatched_li(cand_li):
            result["linkedin"] = cand_li
            field_sources["linkedin"] = "serper" if Path(SERPER_CANDIDATES_PATH).exists() else "ddgs"

    # 5. Hydrate from untouched `raw_html` (capped at MAX_CDP_HTML_CHARS to bound RAM) + run HTML parser off the event loop
    effective_html = str(raw_html or "")[:MAX_CDP_HTML_CHARS]
    effective_text = str(cleaned_text or "")
    if not effective_html:
        db_html, db_md = await asyncio.to_thread(_lookup_tc_content_db, dom)
        effective_html = str(db_html or "")[:MAX_CDP_HTML_CHARS]
        if not effective_text and db_md:
            effective_text = db_md

    html_meta = await asyncio.to_thread(
        extract_html_contacts_and_meta,
        raw_html=effective_html,
        cleaned_text=effective_text,
        domain=dom,
    )
    for k, v in (html_meta or {}).items():
        if v and k in result and k != "linkedin" and not trusted_html_fields.get(k):
            trusted_html_fields[k] = str(v).strip()
    _before_html = {k: result.get(k, "") for k in result}
    _merge_cdp(result, html_meta)
    for k in result:
        if not _before_html.get(k) and result.get(k):
            field_sources[k] = "website"

    # 5b. Internal About/Contact/Company subpages when core fields remain empty
    if session is not None and effective_html and any(not result[k] for k in ("fy", "address", "linkedin")):
        sub_metas, sub_text = await _fetch_about_contact_subpages(session, dom, effective_html)
        for sm in sub_metas:
            for k, v in (sm or {}).items():
                if v and k in result and k != "linkedin" and not trusted_html_fields.get(k):
                    trusted_html_fields[k] = str(v).strip()
            _b_sub = {k: result.get(k, "") for k in result}
            _merge_cdp(result, sm)
            for k in result:
                if not _b_sub.get(k) and result.get(k):
                    field_sources[k] = "website"
        if sub_text:
            effective_text = f"{effective_text}\n\n{sub_text}".strip() if effective_text else sub_text

    # 6. Live `/api/4.0/socialmediainternal` & CompanyEnrich in parallel when core fields remain incomplete
    if session is not None and any(not result[k] for k in ("company_name", "fy", "address", "linkedin", "logo")):
        smcp_live, ce_live = await asyncio.gather(
            _lookup_tracxn_smcp_api(session, dom, tr_client=tr_client),
            _lookup_companyenrich(session, dom),
            return_exceptions=True,
        )
        if isinstance(smcp_live, dict):
            _merge_external(smcp_live, source_label="third_party_enrichment")
        if isinstance(ce_live, dict):
            _merge_external(ce_live, source_label="third_party_enrichment")

    # Prepare compact LLM context first & release 250KB HTML before Railway/Serper async waits
    html_excerpt_for_llm = effective_html[:3500]
    llm_input = effective_text[:6000] if effective_text else ""
    if not llm_input and effective_html:
        def _strip_html_txt(h: str) -> str:
            try:
                return BeautifulSoup(h[:120_000], _BS4_PARSER).get_text(" ", strip=True)[:6000]
            except Exception:
                return ""
        llm_input = await asyncio.to_thread(_strip_html_txt, effective_html)
    effective_html = ""

    # 7. Validate LinkedIn via `rw_cache.json` / `smcp_lookup.sqlite3` / batched Railway Sheet
    await _run_linkedin_validation_pass()

    # 8. Optional Serper search for missing/rejected LinkedIn (skip if already meeting minimum publish bar)
    already_publishable = bool(
        result.get("company_name") and (result.get("fy") or result.get("address"))
    )
    if not result["linkedin"] and not already_publishable and session is not None:
        serper_li = await _lookup_serper_linkedin(session, dom, result["company_name"])
        if serper_li and not _is_known_mismatched_li(serper_li):
            result["linkedin"] = serper_li
            field_sources["linkedin"] = "serper"
            await _run_linkedin_validation_pass()

    # Final normalization & quality gates BEFORE single combined Extract+QA LLM call
    if result["company_name"]:
        cleaned_cn = rule_clean_company_name(result["company_name"], dom)
        result["company_name"] = cleaned_cn if (cleaned_cn and not _is_garbage_title(cleaned_cn)) else ""
    if result["linkedin"]:
        result["linkedin"] = _clean_social_url(result["linkedin"])
    if result["fy"]:
        result["fy"] = extract_year(result["fy"])
    if result["logo"]:
        result["logo"] = _normalize_logo_url(result["logo"], dom)
    if result["phone"]:
        result["phone"] = normalize_phone_e164(result["phone"], domain=dom, address=result["address"])

    # 9. Single Combined Extract + Strict QA Verification Gate (50% fewer CDP NIM calls)
    # Skip redundant NIM QA when all 4 core fields are already SMCP/LinkedIn-verified & formatted cleanly
    _trusted_sources = {"smcp", "linkedin", "railway", "rw_cache"}
    _all_core_verified = bool(
        result.get("company_name")
        and result.get("fy")
        and result.get("logo")
        and result.get("address")
        and not _needs_address_prompt_formatting(result["address"])
        and all(field_sources.get(f, "") in _trusted_sources for f in ("company_name", "fy", "logo", "address"))
    )
    has_scraped_context = bool((llm_input and len(llm_input.strip()) >= 50) or (html_excerpt_for_llm and len(html_excerpt_for_llm.strip()) >= 50))
    nim_qa_ran = False
    if session is not None and has_scraped_context and not _all_core_verified:
        nim_qa_ran = True
        _before_qa = {k: result.get(k, "") for k in result}
        result = await _verify_and_correct_cdp_with_nim(
            session,
            dom,
            result,
            llm_input,
            raw_html=html_excerpt_for_llm,
        )
        for k in result:
            if not _before_qa.get(k) and result.get(k):
                field_sources[k] = "website"

    # Preserve LinkedIn/DB-verified fields against NIM QA clearing (while keeping NIM's clean address if non-empty)
    if verified_li_fields:
        if verified_li_fields.get("linkedin"):
            result["linkedin"] = _clean_social_url(verified_li_fields["linkedin"])
        if verified_li_fields.get("company_name"):
            cn_ver = rule_clean_company_name(verified_li_fields["company_name"], dom)
            result["company_name"] = cn_ver if (cn_ver and not _is_garbage_title(cn_ver)) else verified_li_fields["company_name"]
        if verified_li_fields.get("fy"):
            result["fy"] = extract_year(verified_li_fields["fy"]) or verified_li_fields["fy"]
        if verified_li_fields.get("logo"):
            result["logo"] = _normalize_logo_url(verified_li_fields["logo"], dom) or verified_li_fields["logo"]
        if verified_li_fields.get("address") and not result.get("address"):
            result["address"] = verified_li_fields["address"]

    if (not nim_qa_ran or not result.get("address")) and result.get("address") and session is not None and _needs_address_prompt_formatting(result["address"]):
        fmt_addr, _ = await format_ie_address_and_phone(session, domain=dom, address=result["address"])
        if fmt_addr:
            result["address"] = fmt_addr

    # 12. Deterministic post-QA enforcement: absolute reachable Logo URL & E.164 Phone
    if result["logo"]:
        result["logo"] = _normalize_logo_url(result["logo"], dom)
        if result["logo"] and not await _verify_logo_reachable(session, result["logo"]):
            result["logo"] = ""
    if result["phone"]:
        result["phone"] = normalize_phone_e164(result["phone"], domain=dom, address=result["address"])

    result["_field_sources"] = {
        k: field_sources.get(k, "website")
        for k in ("company_name", "fy", "logo", "address", "linkedin", "social_media", "email", "phone")
        if result.get(k)
    }
    return result


async def _verify_and_correct_cdp_with_nim(
    session: aiohttp.ClientSession,
    domain: str,
    cdp: Dict[str, str],
    website_text: str,
    raw_html: str = "",
) -> Dict[str, str]:
    """
    Strict LLM verification gate using free NVIDIA NIM (`NVIDIA_KEY_1..27`).
    Verifies extracted Company Data Points against the domain and scraped HTML/text,
    enforces strict formatting rules, and corrects or clears invalid values.
    """
    html_excerpt = (raw_html or "")[:3500]
    text_excerpt = (website_text or "")[:3500]
    prompt = (
        f"You are a strict Company Data Points Extractor & QA Auditor for domain `{domain}`.\n"
        "For EVERY key: verify any non-empty value in EXTRACTED DATA against the SCRAPED WEBSITE HTML/CONTENT and rules below; "
        "and for any empty (\"\") key, extract the value ONLY if explicitly present in the website content.\n"
        "If a field is verified/extracted and properly formatted, return it. If it belongs to another company/CMS or cannot be verified, return \"\".\n\n"
        "STRICT RULES:\n"
        "1. company_name: Primary brand name ONLY. English, Title Case, 1-4 words. NO legal suffixes (Inc, Ltd, LLC, Pvt Ltd, GmbH, Corp), NO taglines, NO CMS names (WordPress, Wix, Shopify).\n"
        "2. fy: 4-digit founding year (1700..current year). NEVER a copyright year or future year.\n"
        f"3. address: {_LOCATION_FORMAT_RULES}\n"
        "4. linkedin: Must be a valid `https://www.linkedin.com/company/...` URL for this company, else \"\".\n"
        "5. social_media: Comma-separated valid social profile URLs for this company (Facebook, X/Twitter, Instagram, YouTube, TikTok). NO share/intent links.\n"
        "6. email: Valid company contact email (NO example.com, sentry.io, wixpress.com, or image filenames).\n"
        "7. phone: MUST start with the appropriate country calling code ('+') followed immediately by digits with NO spaces, dashes, or parentheses (e.g., +919811618476, +14158889999). Infer country code from address/domain if missing; return \"\" if invalid.\n"
        "8. logo: Verify that the image URL is complete, directly reachable as an image over HTTP/HTTPS (e.g. https://domain.com/logo-512.png). NEVER keep relative paths (/logo.png), Next.js proxy URLs (/_next/image?...), or generic LinkedIn icons (static.licdn.com); resolve to the direct image URL on the domain or return \"\".\n\n"
        f"EXTRACTED DATA:\n{json.dumps(cdp, ensure_ascii=False)}\n\n"
        f"SCRAPED RAW HTML EXCERPT:\n{html_excerpt}\n\n"
        f"SCRAPED CLEANED CONTENT:\n{text_excerpt}\n\n"
        "Return ONLY a strict JSON object with all 8 keys: "
        '{"company_name","fy","logo","address","linkedin","social_media","email","phone"}.'
    )
    raw = await _call_dedicated_nvidia_nim(session, prompt, max_tokens=600)
    if not raw:
        return cdp
    try:
        m_json = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m_json:
            return cdp
        verified = json.loads(m_json.group(0))
        if not isinstance(verified, dict):
            return cdp
        out = dict(cdp)
        for k in out:
            if k in verified and verified[k] is not None:
                val = str(verified[k]).strip()
                if val.lower() in ("null", "none", "n/a", "na", "-"):
                    val = ""
                out[k] = val
        if out["company_name"]:
            cleaned_cn = rule_clean_company_name(out["company_name"], domain)
            out["company_name"] = cleaned_cn if (cleaned_cn and not _is_garbage_title(cleaned_cn)) else ""
        if out["fy"]:
            out["fy"] = extract_year(out["fy"])
        if out["logo"]:
            out["logo"] = _normalize_logo_url(out["logo"], domain)
        if out["phone"]:
            out["phone"] = normalize_phone_e164(out["phone"], domain=domain, address=out["address"])
        return out
    except Exception:
        return cdp


_UNFORMATTED_ADDR_RE = re.compile(
    r"(?:\d{3,}|\b(?:road|rd|street|st|ave|avenue|blvd|suite|ste|floor|fl|sector|block|plot|lane|ln|highway|hwy|bldg|building|tower|park|nagar|marg)\b)",
    re.IGNORECASE,
)


def _needs_address_prompt_formatting(address: str) -> bool:
    """Return True if `address` is likely unformatted (street info, ZIP/PIN, abbreviations, or >3 parts)."""
    s = str(address or "").strip()
    if not s:
        return False
    if _UNFORMATTED_ADDR_RE.search(s):
        return True
    parts = [p.strip() for p in re.split(r"\s*[-,]\s*", s) if p.strip()]
    if len(parts) > 3:
        return True
    if " - " not in s and (len(parts) >= 2 or len(s.split()) > 2):
        return True
    return False


async def format_ie_address_and_phone(
    session: Optional[aiohttp.ClientSession],
    domain: str = "",
    address: str = "",
    phone: str = "",
) -> Tuple[str, str]:
    """
    Format manually entered IE (or raw) Company Address and Phone using the NIM
    formatting prompt (`_LOCATION_FORMAT_RULES` + E.164 Phone rule) plus deterministic
    `normalize_phone_e164` normalization before sheet writeback and Tracxn API calls.
    """
    def _clean_inp(v: Any) -> str:
        s = str(v or "").strip()
        low = s.lower()
        if not s or low in ("null", "none", "n/a", "na", "-", "manual - pending", "do not update"):
            return ""
        return s

    addr_raw = _clean_inp(address)
    phone_raw = _clean_inp(phone)
    if not addr_raw and not phone_raw:
        return addr_raw, phone_raw

    out_addr = addr_raw
    out_phone = phone_raw

    if session is not None:
        prompt_parts = [
            f"You are formatting Company Data Points for domain `{domain or 'unknown'}` before saving to Tracxn.",
            "Return ONLY a strict JSON object with keys {\"address\", \"phone\"}.",
        ]
        if addr_raw:
            prompt_parts.append(
                f"ADDRESS INPUT: {json.dumps(addr_raw, ensure_ascii=False)}\n"
                f"ADDRESS RULES: {_LOCATION_FORMAT_RULES} "
                "Remove street lines, suite/floor/building numbers, neighborhoods, and ZIP/PIN/postal codes."
            )
        else:
            prompt_parts.append('ADDRESS INPUT: "" (return "")')

        if phone_raw:
            prompt_parts.append(
                f"PHONE INPUT: {json.dumps(phone_raw, ensure_ascii=False)}\n"
                "PHONE RULES: MUST start with '+' followed immediately by the country calling code and "
                "subscriber digits with NO spaces, dashes, or parentheses (e.g., +919811618476, +14158889999). "
                "Remove extension suffixes (e.g. 'ext 12'). Infer the country calling code from the address/location or domain TLD if missing."
            )
        else:
            prompt_parts.append('PHONE INPUT: "" (return "")')

        raw_llm = await _call_dedicated_nvidia_nim(session, "\n\n".join(prompt_parts), max_tokens=256)
        if raw_llm:
            try:
                m_json = re.search(r"\{.*\}", raw_llm, re.DOTALL)
                if m_json:
                    parsed = json.loads(m_json.group(0))
                    if isinstance(parsed, dict):
                        cand_addr = _clean_inp(parsed.get("address"))
                        if addr_raw and cand_addr and len(cand_addr) >= 2:
                            out_addr = cand_addr
                        cand_phone = _clean_inp(parsed.get("phone"))
                        if phone_raw and cand_phone:
                            out_phone = cand_phone
            except Exception:
                pass

    if phone_raw:
        norm_cand = normalize_phone_e164(out_phone, domain=domain, address=out_addr or addr_raw)
        if not norm_cand and out_phone != phone_raw:
            norm_cand = normalize_phone_e164(phone_raw, domain=domain, address=out_addr or addr_raw)
        out_phone = norm_cand or ""

    return out_addr, out_phone


async def _try_match_location(
    session: aiohttp.ClientSession,
    parts: List[str],
    token: str,
) -> Optional[str]:
    """Hierarchical match against Tracxn `/api/3.0/locations` (`console_write_api.py` rules)."""
    if not parts:
        return None
    tokens = _get_tracxn_write_tokens(token)
    if not tokens:
        return None
    name = parts[0]
    entries = None
    for tok in tokens:
        try:
            async with session.post(
                LOCATIONS_EP,
                json={"filter": {"name": name}},
                headers={
                    "accessToken": tok,
                    "Content-Type": "application/json",
                    "cache-control": "no-cache",
                    "X-Request-Source": _XREQ_SRC,
                },
                timeout=aiohttp.ClientTimeout(total=15),
                ssl=False,
            ) as resp:
                if resp.status in (401, 403):
                    continue
                if resp.status != 200:
                    return None
                data = await resp.json()
                entries = data.get("result") or []
                break
        except Exception:
            continue
    if not entries:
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
    token: str = "",
) -> Optional[str]:
    """Query Tracxn `/api/3.0/locations` for companyLocation ID matching city/state/country hierarchy."""
    if not address:
        return None
    parts = [p.strip() for p in re.split(r"\s*[-,]\s*", address) if p.strip()]
    if not parts:
        return None
    loc_id = await _try_match_location(session, parts, token)
    if loc_id:
        return loc_id
    if len(parts) >= 3:
        state_loc = await _try_match_location(session, [parts[1], parts[2]], token)
        if state_loc:
            return state_loc
    if len(parts) >= 2:
        return await _try_match_location(session, [parts[-1]], token)
    return None


async def _ensure_not_public(
    session: aiohttp.ClientSession,
    domain: str,
    domain_profile_id: str,
    *,
    stage: str = "",
    stage_fetched: bool = False,
) -> bool:
    """
    Safety guard from console_write_api.py: if Tracxn stage is 'Public' and
    PUBLIC_REMOVAL_TOKEN is configured, flip isPublic=False before updating profile.
    Reuses `stage` when already fetched by `_fetch_existing_record_detail` (avoids duplicate /domains POST).
    """
    pub_tok = os.getenv("PUBLIC_REMOVAL_TOKEN", "").strip()
    if stage_fetched:
        if stage != "Public":
            return True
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

    read_tokens = _get_tracxn_write_tokens(pub_tok)
    if not read_tokens:
        return True
    try:
        body = None
        for read_tok in read_tokens:
            async with session.post(
                DOMAINS_EP,
                json={"dataset": "internal", "filter": {"domain": [_norm_domain(domain)]}, "size": 5},
                headers={
                    "accessToken": read_tok,
                    "Content-Type": "application/json",
                    "cache-control": "no-cache",
                    "X-Request-Source": _XREQ_SRC,
                },
                timeout=aiohttp.ClientTimeout(total=15),
                ssl=False,
            ) as resp:
                if resp.status in (401, 403):
                    continue
                if resp.status != 200:
                    return True
                body = await resp.json()
                break
        if body is not None:
            for item in body.get("result") or []:
                if _norm_domain(item.get("domain") or "") == _norm_domain(domain):
                    if (item.get("stage") or "") == "Public":
                        if not pub_tok:
                            logger.warning(f"Domain {domain} is stage Public and PUBLIC_REMOVAL_TOKEN is unset; skipping PUT.")
                            return False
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
        logger.debug(f"Public stage check skipped for {domain}: {e}")
    return True


def _format_tracxn_phone_list(raw_phone: str) -> List[Dict[str, str]]:
    """
    Convert comma-separated phone string(s) (e.g. '+918052975297' or '+91 9811618476')
    into Tracxn domainPhoneList objects: [{'countryCode': '+91', 'number': '8052975297'}].
    """
    if not raw_phone:
        return []
    out: List[Dict[str, str]] = []
    for part in str(raw_phone).split(","):
        t = part.strip().lstrip("'")
        if not t or t == "-":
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


async def _write_curation_date(
    session: aiohttp.ClientSession,
    domain_profile_id: str,
    token: str,
) -> None:
    """Stamp manualCurationDate on `COMPANY_EP`, falling back from IST to UTC if Tracxn rejects future-dated IST."""
    from datetime import timedelta, timezone as _tz
    now_ist = datetime.now(_tz(timedelta(hours=5, minutes=30)))
    now_utc = datetime.now(_tz.utc)
    candidate_dates = [now_ist]
    if (now_utc.year, now_utc.month, now_utc.day) != (now_ist.year, now_ist.month, now_ist.day):
        candidate_dates.append(now_utc)

    for tok in _get_tracxn_write_tokens(token):
        for dt_candidate in candidate_dates:
            payload = {
                "id": str(domain_profile_id).strip(),
                "manualCurationDate": {
                    "year": dt_candidate.year,
                    "month": dt_candidate.month,
                    "day": dt_candidate.day,
                },
            }
            try:
                async with session.put(
                    COMPANY_EP,
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "X-Request-Source": _XREQ_SRC,
                        "accessToken": tok,
                        "cache-control": "no-cache",
                    },
                    timeout=aiohttp.ClientTimeout(total=20),
                    ssl=False,
                ) as r:
                    txt = await r.text()
                    if r.status in (401, 403):
                        break
                    if r.status == 400 and "future date" in txt.lower() and dt_candidate is candidate_dates[0] and len(candidate_dates) > 1:
                        continue
                    return
            except Exception as e:
                logger.debug(f"manualCurationDate call skipped for {domain_profile_id}: {e}")
                return


def split_social_media_links(social_media: str) -> Dict[str, str]:
    """
    Classify comma/pipe-separated social URLs into:
      - facebook: facebook.com / fb.com
      - twitter:  twitter.com / x.com
      - instagram: instagram.com (kept in sheet; not sent to Tracxn)
      - blog:     any other valid non-LinkedIn URL (sent as Tracxn blogUrl)
    """
    out = {"facebook": "", "twitter": "", "instagram": "", "blog": ""}
    raw = str(social_media or "").strip()
    if not raw or raw.upper() in ("-", "NOT FOUND", "MISMATCH", "N/A"):
        return out
    tokens: List[str] = []
    for part in re.split(r"[\n,|]+", raw):
        s = part.strip()
        if not s:
            continue
        # Strip optional prefix labels like "Twitter: https://..." or "Blog: https://..."
        m_pref = re.match(r"^(?:facebook|fb|twitter|x|instagram|insta|blog|linkedin)\s*:\s*(.+)$", s, re.IGNORECASE)
        if m_pref:
            s = m_pref.group(1).strip()
        if s and s.upper() not in ("-", "NOT FOUND", "MISMATCH", "N/A"):
            tokens.append(s)

    for u in tokens:
        low = u.lower()
        if not low.startswith(("http://", "https://")):
            if "." in low and " " not in low:
                u = f"https://{u}"
                low = u.lower()
            else:
                continue
        host = (urlparse(low).netloc or "").lstrip("www.")
        if not host or "." not in host:
            continue
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            continue
        if host in ("facebook.com", "m.facebook.com", "fb.com") or host.endswith(".facebook.com"):
            if not out["facebook"]:
                out["facebook"] = u
        elif host in ("twitter.com", "mobile.twitter.com", "x.com") or host.endswith(".twitter.com"):
            if not out["twitter"]:
                out["twitter"] = u
        elif host in ("instagram.com", "instagr.am") or host.endswith(".instagram.com"):
            if not out["instagram"]:
                out["instagram"] = u
        else:
            if not out["blog"]:
                out["blog"] = u
    return out


def _split_social_handles(social_media: str) -> Tuple[str, str]:
    """Split comma-separated social URLs into (twitterHandle, facebookHandle)."""
    parsed = split_social_media_links(social_media)
    return parsed["twitter"], parsed["facebook"]


_S3_UPLOAD_URL = "https://platform.tracxn.com/fm/upload/multi-part"
_S3_COMPLETE_URL = "https://platform.tracxn.com/fm/upload/multi-part/complete"


def _get_tracxn_write_tokens(preferred: str = "") -> List[str]:
    """Collect sheet-assigned Tracxn tokens for S3/CPT write retries without cross-sheet collision."""
    from common.key_manager import get_active_sheet_num, get_sheet_tracxn_tokens
    raw_pool = []
    if preferred:
        raw_pool.append(preferred)
    active_s = get_active_sheet_num()
    if active_s is not None:
        raw_pool.extend(get_sheet_tracxn_tokens(active_s, include_idle_sibling=True))
        for env_name in ("CPT_WRITE_TOKEN", "TRACXN_WRITE_TOKEN"):
            v = os.getenv(env_name, "").strip()
            if v:
                raw_pool.append(v)
        return list(dict.fromkeys(raw_pool))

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


async def _upload_logo_to_tracxn_s3(
    session: Optional[aiohttp.ClientSession],
    logo_url: str,
    domain: str,
    token: str = "",
) -> str:
    """
    Download an image URL and upload it to Tracxn S3 (`/fm/upload/multi-part` + `/complete`)
    so `companyLogo.value` passes Tracxn's crawled-URL validation. Returns s3Url or "".
    """
    if session is None or not logo_url:
        return ""
    low = logo_url.lower()
    if "amazonaws.com" in low or "tracxn.com" in low or "cloudfront.net" in low:
        return logo_url

    tokens = _get_tracxn_write_tokens(token)
    if not tokens:
        return ""

    try:
        async with session.get(logo_url, timeout=aiohttp.ClientTimeout(total=12), ssl=False) as img_resp:
            if img_resp.status != 200:
                await img_resp.read()
                return ""
            img_bytes = await img_resp.content.read(5 * 1024 * 1024)
            ctype = (img_resp.headers.get("Content-Type") or "image/png").split(";")[0].strip().lower()
    except Exception:
        return ""

    if not img_bytes or not _looks_like_image_bytes(img_bytes):
        return ""

    if "svg" in ctype or logo_url.lower().endswith(".svg"):
        mime, ext = "image/svg+xml", "svg"
    elif "webp" in ctype or logo_url.lower().endswith(".webp"):
        mime, ext = "image/webp", "webp"
    elif "jpeg" in ctype or "jpg" in ctype or logo_url.lower().endswith((".jpg", ".jpeg")):
        mime, ext = "image/jpeg", "jpg"
    else:
        mime, ext = "image/png", "png"

    fname = f"{re.sub(r'[^a-z0-9_]+', '_', _norm_domain(domain))}_logo.{ext}"
    init_payload = {
        "feature": "COMPANY_LOGO_UPLOAD_FEATURE",
        "metadata": {"fileName": fname, "contentLength": len(img_bytes), "contentType": mime},
        "maxChunkSize": 49 * 1024 * 1024,
        "data": {},
    }

    for tok in tokens:
        hdrs = {
            "Content-Type": "application/json",
            "X-Request-Source": _XREQ_SRC,
            "accessToken": tok,
            "cache-control": "no-cache",
        }
        try:
            async with session.post(_S3_UPLOAD_URL, json=init_payload, headers=hdrs, timeout=aiohttp.ClientTimeout(total=15), ssl=False) as up_resp:
                if up_resp.status in (401, 403):
                    continue
                if up_resp.status != 200:
                    return ""
                s3_details = await up_resp.json()
            upload_id = s3_details.get("uploadId")
            signed_urls = s3_details.get("uploadPartSignedUrls") or []
            if not upload_id or not signed_urls:
                return ""

            uploaded_parts = []
            for part in signed_urls:
                pn = part["partNumber"]
                pu = part["url"]
                br = part["byteRange"]
                chunk = img_bytes[br["start"] : br["end"] + 1]
                async with session.put(pu, data=chunk, headers={"Content-Type": ""}, timeout=aiohttp.ClientTimeout(total=25), ssl=False) as p_resp:
                    if p_resp.status not in (200, 201, 204):
                        raise RuntimeError(f"S3 part {pn} HTTP {p_resp.status}")
                    etag = p_resp.headers.get("ETag", "")
                    if not etag:
                        raise RuntimeError(f"S3 part {pn} missing ETag")
                    uploaded_parts.append({"PartNumber": pn, "ETag": etag})

            comp_payload = {
                "uploadedParts": uploaded_parts,
                "uploadId": upload_id,
                "key": s3_details["key"],
                "bucket": s3_details["bucket"],
            }
            async with session.post(_S3_COMPLETE_URL, json=comp_payload, headers=hdrs, timeout=aiohttp.ClientTimeout(total=15), ssl=False) as cmp_resp:
                if cmp_resp.status == 200:
                    cmp_data = await cmp_resp.json()
                    s3_url = str((cmp_data or {}).get("s3Url") or "").strip()
                    if s3_url:
                        return s3_url
        except Exception as e:
            logger.debug(f"Tracxn S3 logo upload failed for {domain}: {e}")
    return ""


def _extract_tracxn_text_field(val: Any) -> str:
    """Normalize string or dict (`value`/`long`/`short`) description values from Tracxn `/api/2.2/domains`."""
    if isinstance(val, dict):
        for k in ("value", "long", "short"):
            sub = str(val.get(k) or "").strip()
            if sub:
                return sub
        return ""
    return str(val or "").strip()


async def _fetch_existing_record_detail(
    session: aiohttp.ClientSession,
    domain: str,
    token: str = "",
    domain_profile_id: str = "",
) -> Dict[str, Any]:
    """
    Rotate configured Tracxn tokens to read hashtags, status, virtual-domain flag,
    and whether `shortDescription` / `description` are already set on Tracxn, plus
    the working token used. Falls back to `filter: {"id": [domain_profile_id]}`
    when domain lookup returns empty (e.g. `.vdtrxn` virtual domains).
    """
    tokens = _get_tracxn_write_tokens(token)
    if not tokens:
        return {"tags": None, "status": "", "has_sd": False, "has_ld": False, "is_virtual_domain": False, "working_token": ""}
    dom_norm = _norm_domain(domain)
    dp_clean = str(domain_profile_id or "").strip()

    async def _query_rec(payload_obj: Dict[str, Any], tok: str) -> Optional[Dict[str, Any]]:
        async with session.post(
            DOMAINS_EP,
            json=payload_obj,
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
                return None
            data = await resp.json()
            recs = data.get("result") or []
            return (recs[0] or {}) if recs else {}

    for tok in tokens:
        try:
            rec = await _query_rec({"filter": {"domain": [dom_norm]}, "dataset": "internal"}, tok)
            if rec is None:
                continue
            if not rec and dp_clean:
                rec = await _query_rec({"filter": {"id": [dp_clean]}, "dataset": "internal"}, tok)
                if rec is None:
                    continue
            if not rec:
                return {"tags": None, "status": "", "has_sd": False, "has_ld": False, "is_virtual_domain": False, "working_token": tok}
            tags = (rec.get("keywords") or {}).get("hashTags") or []
            clean = [str(t).strip() for t in tags if str(t).strip()] if isinstance(tags, list) else []
            has_sd = bool(_extract_tracxn_text_field(rec.get("shortDescription")))
            has_ld = bool(
                _extract_tracxn_text_field(rec.get("detailedDescription"))
                or _extract_tracxn_text_field(rec.get("description"))
            )
            rec_dom = str(rec.get("domain") or "").strip().lower()
            is_vd = bool(rec.get("isVirtualDomain")) or rec_dom.endswith(".vdtrxn")
            return {
                "tags": clean,
                "status": str(rec.get("status") or "").strip().upper(),
                "stage": str(rec.get("stage") or "").strip(),
                "stage_fetched": True,
                "has_sd": has_sd,
                "has_ld": has_ld,
                "is_virtual_domain": is_vd,
                "tracxn_domain": rec_dom,
                "working_token": tok,
            }
        except Exception:
            continue
    return {"tags": None, "status": "", "has_sd": False, "has_ld": False, "is_virtual_domain": False, "working_token": ""}


_LAST_RECORD_DETAIL: Dict[Tuple[int, str], Dict[str, Any]] = {}


async def _fetch_existing_record_meta(
    session: aiohttp.ClientSession,
    domain: str,
    token: str = "",
    domain_profile_id: str = "",
) -> Tuple[Optional[List[str]], str]:
    """
    Rotate configured Tracxn tokens to read `(existing_hashtags, current_status)` for `domain`.
    Returns `(None, '')` if all tokens fail so callers never clobber existing hashtags.
    """
    detail = await _fetch_existing_record_detail(session, domain, token=token, domain_profile_id=domain_profile_id)
    if session is not None:
        if len(_LAST_RECORD_DETAIL) > 512:
            _LAST_RECORD_DETAIL.clear()
        _LAST_RECORD_DETAIL[(id(session), _norm_domain(domain))] = detail
    return detail.get("tags"), str(detail.get("status") or "")


async def _fetch_existing_hashtags(
    session: aiohttp.ClientSession,
    domain: str,
    token: str,
) -> Optional[List[str]]:
    tags, _ = await _fetch_existing_record_meta(session, domain, token=token)
    return tags


async def execute_cpt_write_api(
    session: Optional[aiohttp.ClientSession],
    domain: str,
    domain_profile_id: str,
    cdp_data: Dict[str, Any],
    publish_eligible: bool = False,
    hashtags: Optional[List[str]] = None,
    dry_run: bool = False,
    tracxn_token: str = "",
) -> Dict[str, Any]:
    """
    Write Company Data Points (AB..AI) to Tracxn `PUT /data/entities/2.0/domain-profile`
    regardless of Curation completion. Writes `shortDescription`/`description` only when
    absent on Tracxn, rotates Tracxn tokens on `401`/`403`, and sets `status="PUBLISHED"`
    ONLY when `publish_eligible=True`.
    """
    if not domain or not domain_profile_id:
        return {"ok": False, "status": "MISSING_ID"}
    from common.local_cache import is_tracxn_write_cutoff_window, is_5am_ist_cutoff
    if not dry_run and (is_tracxn_write_cutoff_window() or is_5am_ist_cutoff()):
        return {"ok": False, "status": "CUTOFF"}
    if not dry_run and os.getenv("ENABLE_TRACXN_WRITE_APIS", "false").strip().lower() in ("false", "0", "no"):
        return {"ok": False, "status": "DISABLED"}

    tokens = _get_tracxn_write_tokens(tracxn_token)
    if not tokens and not dry_run:
        return {"ok": False, "status": "MISSING_TOKEN"}
    token = tokens[0] if tokens else ""

    dom_norm = _norm_domain(domain)
    addr_val = str(cdp_data.get("address") or "").strip()
    raw_phone = str(cdp_data.get("phone") or "").strip()

    # Ensure unformatted IE/manual address and phone are run through NIM prompt + E.164 normalizer before Tracxn lookup/write
    need_addr_fmt = bool(addr_val and _needs_address_prompt_formatting(addr_val))
    need_phone_fmt = bool(raw_phone and (re.search(r"[a-zA-Z]", raw_phone) or not normalize_phone_e164(raw_phone, domain=dom_norm, address=addr_val)))
    already_formatted_addr = False
    if not dry_run and session is not None and (need_addr_fmt or need_phone_fmt):
        fmt_addr, fmt_phone = await format_ie_address_and_phone(
            session,
            domain=dom_norm,
            address=addr_val if need_addr_fmt else "",
            phone=raw_phone if need_phone_fmt else "",
        )
        if need_addr_fmt:
            already_formatted_addr = True
            if fmt_addr:
                addr_val = fmt_addr
        if need_phone_fmt and fmt_phone:
            raw_phone = fmt_phone

    if addr_val.strip() == "-":
        addr_val = ""
    if raw_phone.strip() == "-":
        raw_phone = ""
    if raw_phone:
        raw_phone = normalize_phone_e164(raw_phone, domain=dom_norm, address=addr_val) or raw_phone

    social_parts = split_social_media_links(str(cdp_data.get("social_media") or ""))
    tw = social_parts["twitter"]
    fb = social_parts["facebook"]
    blog_url = social_parts["blog"] or str(cdp_data.get("blog_url") or cdp_data.get("blog") or "").strip()
    emails = [e.strip() for e in str(cdp_data.get("email") or "").split(",") if e.strip() and e.strip() != "-"]
    phone_objs = _format_tracxn_phone_list(raw_phone)
    fy_val = _clean_fy(cdp_data.get("fy") or "")
    cname_val = str(cdp_data.get("company_name") or "").strip()

    if any(rx.search(dom_norm) or rx.search(cname_val) for rx in _ROLEX_PATTERNS):
        return {"ok": False, "status": "ROLEX"}

    clean_req_tags = [
        str(t).strip()
        for t in (hashtags or [])
        if str(t).strip() and str(t).strip().lower() not in ("no", "none", "yes", "failed")
    ]
    current_status = ""
    existing_tags: Optional[List[str]] = None
    has_sd = False
    has_ld = False
    is_virtual_domain = False
    detail_stage = ""
    stage_fetched = False
    if not dry_run and session is not None and token:
        existing_tags, current_status = await _fetch_existing_record_meta(
            session, domain, token=token, domain_profile_id=domain_profile_id
        )
        detail = _LAST_RECORD_DETAIL.pop((id(session), dom_norm), {})
        has_sd = bool(detail.get("has_sd"))
        has_ld = bool(detail.get("has_ld"))
        is_virtual_domain = bool(detail.get("is_virtual_domain"))
        detail_stage = str(detail.get("stage") or "").strip()
        stage_fetched = bool(detail.get("stage_fetched"))
        working_tok = str(detail.get("working_token") or "").strip()
        if working_tok:
            token = working_tok
            tokens = [working_tok] + [t for t in tokens if t != working_tok]
        if existing_tags is not None and any(str(t).strip().lower() == "notpublishable" for t in existing_tags):
            return {"ok": False, "status": "NOT_PUBLISHABLE"}

    # Safe partial PUT: ONLY include populated fields so empty fields NEVER overwrite existing Tracxn values with None!
    hm: Dict[str, Any] = {
        "id": str(domain_profile_id).strip(),
    }
    if cname_val:
        hm["companyName"] = {"value": cname_val}
    if fy_val:
        hm["foundedYear"] = {"value": fy_val}
    if tw:
        hm["twitterHandle"] = {"value": tw}
    li_clean = _clean_social_url(str(cdp_data.get("linkedin") or ""))
    if li_clean:
        hm["linkedInHandle"] = {"value": li_clean}
    if fb:
        hm["facebookHandle"] = {"value": fb}
    if blog_url:
        hm["blogUrl"] = {"value": blog_url}
    if emails:
        hm["domainEmailList"] = {"value": {"others": emails}}
    if phone_objs:
        hm["domainPhoneList"] = {"value": phone_objs}
    if not is_virtual_domain:
        hm["domain"] = {"value": dom_norm}
    sd_val = str(cdp_data.get("sd") or "").strip()
    ld_val = str(cdp_data.get("ld") or "").strip()
    if sd_val and not has_sd:
        hm["shortDescription"] = {"value": sd_val}
    if ld_val and not has_ld:
        hm["description"] = {"value": ld_val}

    if existing_tags is not None:
        if clean_req_tags:
            merged_tags = existing_tags + [t for t in clean_req_tags if t not in existing_tags]
            hm["keywords"] = {"value": {"HASHTAGS": merged_tags}}
    elif clean_req_tags and (dry_run or session is None):
        hm["keywords"] = {"value": {"HASHTAGS": clean_req_tags}}

    if current_status == "PUBLISHED" and publish_eligible and not is_virtual_domain:
        return {"ok": True, "status": "ALREADY_PUBLISHED", "payload": hm}

    logo_val = str(cdp_data.get("logo") or "").strip()
    if logo_val:
        if not dry_run and session is not None and token:
            s3_logo = await _upload_logo_to_tracxn_s3(session, logo_val, domain, token=token)
            if s3_logo:
                hm["companyLogo"] = {"value": s3_logo}
        else:
            hm["companyLogo"] = {"value": logo_val}

    if session is not None and not dry_run and addr_val and token:
        loc_id = await _resolve_location_id(session, addr_val, token)
        if not loc_id and not already_formatted_addr:
            fmt_addr, _ = await format_ie_address_and_phone(session, domain=dom_norm, address=addr_val)
            if fmt_addr and fmt_addr != addr_val:
                addr_val = fmt_addr
                loc_id = await _resolve_location_id(session, addr_val, token)
        if loc_id:
            hm["companyLocation"] = {"value": [{"id": loc_id}]}

    if publish_eligible and current_status != "PUBLISHED":
        hm["status"] = {"value": "PUBLISHED"}

    if dry_run:
        return {"ok": True, "status": "DRY_RUN", "payload": hm}

    if session is None:
        return {"ok": False, "status": "NO_SESSION"}

    can_write = await _ensure_not_public(
        session, domain, domain_profile_id, stage=detail_stage, stage_fetched=stage_fetched
    )
    if not can_write:
        return {"ok": False, "status": "BLOCKED_PUBLIC"}

    async def _put_profile(payload_obj: Dict[str, Any], tok: str) -> Tuple[int, str]:
        hdrs = {"X-Request-Source": _XREQ_SRC, "accessToken": tok, "cache-control": "no-cache"}
        async with session.put(WRITE_EP, json=payload_obj, headers=hdrs, timeout=aiohttp.ClientTimeout(total=30), ssl=False) as r:
            return r.status, await r.text()

    last_status = 0
    last_txt = ""
    try:
        for tok in _get_tracxn_write_tokens(token):
            status_code, txt = await _put_profile(hm, tok)
            last_status, last_txt = status_code, txt
            if status_code in (401, 403):
                logger.warning(f"Tracxn CPT PUT HTTP {status_code} for {domain}; rotating to fallback token...")
                continue
            if status_code == 200 or "Successfully updated" in txt or "Successfully created" in txt:
                if publish_eligible:
                    await _write_curation_date(session, domain_profile_id, tok)
                return {"ok": True, "status": "PUBLISHED" if publish_eligible else "UPDATED", "payload": hm}
            # Fallback: if Tracxn rejects companyLogo ("Crawled url does not exists"), retry without companyLogo
            if status_code == 400 and "companyLogo" in hm and "Crawled url" in txt:
                hm_retry = {k: v for k, v in hm.items() if k != "companyLogo"}
                status2, txt2 = await _put_profile(hm_retry, tok)
                if status2 == 200 or "Successfully updated" in txt2 or "Successfully created" in txt2:
                    if publish_eligible:
                        await _write_curation_date(session, domain_profile_id, tok)
                    return {"ok": True, "status": "PUBLISHED" if publish_eligible else "UPDATED", "payload": hm_retry}
                return {"ok": False, "status": f"HTTP_{status2}", "error": txt2[:200], "payload": hm_retry}
            return {"ok": False, "status": f"HTTP_{status_code}", "error": txt[:200], "payload": hm}
        return {
            "ok": False,
            "status": f"HTTP_{last_status}" if last_status else "MISSING_TOKEN",
            "error": last_txt[:200],
            "payload": hm,
        }
    except Exception as e:
        return {"ok": False, "status": "ERROR", "error": str(e)[:200], "payload": hm}
