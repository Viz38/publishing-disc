"""
common/domain_creator.py

Resolves and creates missing Tracxn Domain Profile IDs for domains ingested via
sheets before downstream domain validation, curation, and publishing checks:
- Single-dot domains (`domain.count(".") == 1`): `PUT /data/entities/2.0/domain-profile`
  with `{"domainName": domain, "dataset": "internal"}` (cloning Tracxn's
  `Domain_On_Platform` Apps Script helper).
- Double-dot / multi-dot domains (`domain.count(".") > 1`): cloned from
  `DoubleDot/code.gs` — checks exact/root domain existence in `/api/2.2/domains`
  and associated virtual domains in `/api/4.0/companies`, skips subdomains whose
  parent root domain already exists (`Parent Domain Exists`), creates a Virtual
  Domain (`virtualDomainType="Company without a domain"`, `status="PUBLISHED"`),
  and attaches the website URL via `PUT /data/entities/2.0/company`.
"""

import asyncio
import atexit
from concurrent.futures import ThreadPoolExecutor
import logging
import os
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger("DomainCreator")

_SHARED_KEY_MANAGER_LOCK = threading.Lock()
_SHARED_KEY_MANAGER: Any = None
_SHARED_HTTP_SESSION: Optional[requests.Session] = None


def _get_shared_http_session() -> requests.Session:
    global _SHARED_HTTP_SESSION
    if _SHARED_HTTP_SESSION is None:
        with _SHARED_KEY_MANAGER_LOCK:
            if _SHARED_HTTP_SESSION is None:
                s = requests.Session()
                adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                _SHARED_HTTP_SESSION = s
    return _SHARED_HTTP_SESSION


def _close_shared_http_session() -> None:
    global _SHARED_HTTP_SESSION
    if _SHARED_HTTP_SESSION is not None:
        try:
            _SHARED_HTTP_SESSION.close()
        except Exception:
            pass
        _SHARED_HTTP_SESSION = None


atexit.register(_close_shared_http_session)

DOMAINS_API_URL = "https://platform.tracxn.com/api/2.2/domains"
COMPANIES_V4_API_URL = "https://platform.tracxn.com/api/4.0/companies"
DOMAIN_PROFILE_WRITE_URL = "https://platform.tracxn.com/data/entities/2.0/domain-profile"
COMPANY_WRITE_URL = "https://platform.tracxn.com/data/entities/2.0/company"

DEFAULT_VIRTUAL_DOMAIN_TYPE = "Company without a domain"
X_REQUEST_SOURCE = "vishnu.bhagirathan@tracxn.com | Python | Domain Creation | Discovery-Engine"

DOMAIN_CHECK_BATCH_SIZE = 50
VD_URL_CHECK_BATCH_SIZE = 15

MULTI_PART_SLDS: Set[str] = {
    "co", "com", "org", "net", "edu", "gov", "gouv", "gob", "ac", "mil", "res", "nic",
    "or", "ne", "ad", "ed", "go", "gr", "lg", "in", "me", "ltd", "plc", "asn", "id",
    "ind", "firm", "gen", "web", "sch", "biz", "info", "nom", "pro", "rec", "adv",
    "agr", "arq", "art", "eng", "eti", "far", "flog", "fm", "fot", "fst", "g12",
    "imb", "inf", "jor", "jus", "lel", "mat", "med", "mus", "not", "ntr", "odo",
    "ppg", "psc", "psi", "qsl", "srv", "tec", "tmp", "trd", "tur", "tv", "vet",
    "zlg", "govt", "av", "bel", "pp", "kiev", "kyiv", "msk", "spb",
}

EXACT_TWO_LEVEL_PUBLIC_SUFFIXES: Set[str] = {
    "uk.com", "us.com", "eu.com", "de.com", "co.com", "jpn.com", "cn.com", "ru.com",
    "br.com", "sa.com", "za.com", "uk.net", "gb.net", "se.net", "hu.net", "jp.net",
    "in.net", "za.net", "us.org", "eu.org", "js.org", "blogspot.com", "wordpress.com",
    "myshopify.com", "github.io", "gitlab.io", "netlify.app", "vercel.app", "pages.dev",
    "web.app", "firebaseapp.com", "herokuapp.com", "onrender.com", "azurewebsites.net",
    "webflow.io", "framer.website", "framer.app", "notion.site", "carrd.co",
    "lovable.app", "replit.app", "fly.dev", "pythonanywhere.com", "wixsite.com",
    "squarespace.com", "pantheonsite.io",
}

THREE_LEVEL_PUBLIC_SUFFIX_REGEX = re.compile(
    r"^(?:[a-z0-9-]+\.sch\.uk|k12\.[a-z]{2}\.us|lib\.[a-z]{2}\.us|"
    r"(?:vic|nsw|qld|wa|sa|tas|act|nt)\.(?:edu|gov)\.au|"
    r"(?:sp|rj|mg|rs|pr|sc|ba|pe|ce|go|df|pa|mt|ms|es|am|pi|rn|pb|se|al|ma)\.gov\.br)$"
)

_VALID_DOMAIN_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$"
)


def normalize_domain(raw: Any) -> str:
    """Strip scheme, www., paths, query, fragment, port, and trailing dots."""
    if not raw:
        return ""
    d = str(raw).strip().lower()
    d = re.sub(r"^[a-z]+://", "", d, flags=re.IGNORECASE)
    d = d.split("/")[0].split("?")[0].split("#")[0].split(":")[0].strip()
    if d.startswith("www."):
        d = d[4:]
    return d.rstrip(".")


def is_valid_domain(domain: str) -> bool:
    """Return True if normalized string is a valid multi-label hostname."""
    return bool(domain and _VALID_DOMAIN_RE.match(domain))


def get_root_domain(domain: str) -> str:
    """Extract registrable root domain, preserving two- and three-level public suffixes."""
    if not domain:
        return ""
    parts = domain.split(".")
    if len(parts) <= 2:
        return domain

    last2 = f"{parts[-2]}.{parts[-1]}"
    last3 = f"{parts[-3]}.{last2}"
    if THREE_LEVEL_PUBLIC_SUFFIX_REGEX.test(last3) if hasattr(THREE_LEVEL_PUBLIC_SUFFIX_REGEX, "test") else THREE_LEVEL_PUBLIC_SUFFIX_REGEX.match(last3):
        return ".".join(parts[-4:]) if len(parts) >= 4 else domain

    tld = parts[-1]
    sld = parts[-2]
    if last2 in EXACT_TWO_LEVEL_PUBLIC_SUFFIXES or (len(tld) == 2 and sld in MULTI_PART_SLDS):
        return ".".join(parts[-3:])

    return last2


def is_double_dot_domain(domain: str) -> bool:
    """Return True when normalized hostname contains more than one dot (double-dot / multi-dot)."""
    return normalize_domain(domain).count(".") > 1


def build_prefixes_to_try(domain: str) -> List[str]:
    """Build ordered, deduplicated virtualDomainPrefix candidates for a normalized domain."""
    parts = [p for p in domain.split(".") if p]
    if not parts:
        return []
    candidates = [parts[0]]
    if len(parts) >= 2:
        candidates.append(f"{parts[0]}-{parts[1]}")
        candidates.append(f"{parts[0]}.{parts[1]}")
    if len(parts) >= 3:
        candidates.append("-".join(parts))
    return list(dict.fromkeys(candidates))


def _resolve_token_source(token: Optional[str] = None, key_manager: Any = None):
    global _SHARED_KEY_MANAGER
    if token and str(token).strip():
        return None, str(token).strip()
    if key_manager is not None:
        return key_manager, None
    try:
        if _SHARED_KEY_MANAGER is None:
            with _SHARED_KEY_MANAGER_LOCK:
                if _SHARED_KEY_MANAGER is None:
                    from common.key_manager import TracxnKeyManager
                    _SHARED_KEY_MANAGER = TracxnKeyManager()
        if getattr(_SHARED_KEY_MANAGER, "tokens", None):
            return _SHARED_KEY_MANAGER, None
    except Exception:
        pass
    env_tok = os.getenv("TRACXN_API_TOKEN", "").strip()
    if not env_tok:
        multi = os.getenv("TRACXN_API_TOKENS", "").strip()
        if multi:
            env_tok = multi.split(",")[0].strip()
    return None, env_tok


def _build_headers(tok: str) -> Dict[str, str]:
    return {
        "Content-Type": "application/json",
        "accessToken": tok,
        "X-Request-Source": X_REQUEST_SOURCE,
    }


def _call_json_with_rotation(
    method: str,
    url: str,
    payload: Dict[str, Any],
    *,
    token: Optional[str] = None,
    key_manager: Any = None,
    timeout: int = 25,
) -> Tuple[int, Dict[str, Any], str]:
    from common.local_cache import is_tracxn_write_cutoff_window, is_5am_ist_cutoff
    if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
        logger.info(f"⏰ [23:45 IST Tracxn Cutoff] Skipping outbound {method.upper()} {url}")
        return 0, {}, "cutoff_active"
    km, static_tok = _resolve_token_source(token, key_manager)
    max_attempts = max(3, len(getattr(km, "tokens", []) or [])) if km else 2
    last_status = 0
    last_text = ""

    sess = _get_shared_http_session()
    for attempt in range(max_attempts):
        tok = km.get_next_token() if km else static_tok
        if not tok:
            return 0, {}, "No Tracxn API token available"
        try:
            fn = sess.put if method.lower() == "put" else sess.post
            resp = fn(url, json=payload, headers=_build_headers(tok), timeout=timeout)
            last_status = resp.status_code
            last_text = getattr(resp, "text", "") or ""
            data: Dict[str, Any] = {}
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    data = parsed
            except Exception:
                data = {}

            if resp.status_code in (401, 403, 429):
                if km and hasattr(km, "handle_http_error"):
                    km.handle_http_error(tok, resp.status_code)
                if attempt < max_attempts - 1:
                    time.sleep(1.0 if resp.status_code == 429 else 0.25)
                    continue
            return resp.status_code, data, last_text
        except Exception as exc:
            last_text = str(exc)
            if attempt < max_attempts - 1:
                time.sleep(0.5)
                continue
            return last_status, {}, last_text

    return last_status, {}, last_text


def fetch_existing_domains_map(
    domains: Iterable[str],
    *,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Dict[str, Dict[str, Any]]:
    """Query `POST /api/2.2/domains` (internal) and map normalized domain variants -> metadata."""
    clean_list = list(dict.fromkeys(normalize_domain(d) for d in domains if normalize_domain(d)))
    domains_map: Dict[str, Dict[str, Any]] = {}

    for i in range(0, len(clean_list), DOMAIN_CHECK_BATCH_SIZE):
        batch = clean_list[i : i + DOMAIN_CHECK_BATCH_SIZE]
        status_code, data, text = _call_json_with_rotation(
            "post",
            DOMAINS_API_URL,
            {"dataset": "internal", "filter": {"domain": batch}, "from": 0, "size": 100},
            token=token,
            key_manager=key_manager,
        )
        if status_code != 200 or not isinstance(data.get("result"), list):
            if status_code != 200:
                logger.warning(f"Existing domain lookup warning ({status_code}): {text[:200]}")
            continue

        for item in data["result"]:
            if not isinstance(item, dict):
                continue
            profile_id = str(item.get("domainProfileId") or item.get("companyId") or item.get("id") or "").strip()
            if not profile_id:
                continue
            status_val = str(item.get("status") or "").strip().upper()
            pub_val = str(item.get("companyPublishStatus") or "").strip().upper()
            tracxn_dom = normalize_domain(item.get("domain") or "")
            is_vd = bool(item.get("isVirtualDomain")) or tracxn_dom.endswith(".vdtrxn")
            info = {
                "id": profile_id,
                "is_published": status_val == "PUBLISHED" or pub_val == "PUBLISHED",
                "is_virtual_domain": is_vd,
                "tracxn_domain": tracxn_dom,
            }

            keys: List[Any] = []
            if item.get("domain"):
                keys.append(item["domain"])
            if isinstance(item.get("domainList"), list):
                keys.extend(item["domainList"])
            redir = item.get("redirectsToDomainName")
            if isinstance(redir, dict) and redir.get("value"):
                keys.append(redir["value"])

            for raw_k in keys:
                norm_k = normalize_domain(raw_k)
                if norm_k and norm_k not in domains_map:
                    domains_map[norm_k] = info

    return domains_map


def fetch_associated_virtual_domains_map(
    domains: Iterable[str],
    *,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Dict[str, str]:
    """Query `POST /api/4.0/companies` for virtual domains associated with any target website URL."""
    clean_list = list(dict.fromkeys(normalize_domain(d) for d in domains if normalize_domain(d)))
    vd_map: Dict[str, str] = {}

    for i in range(0, len(clean_list), VD_URL_CHECK_BATCH_SIZE):
        batch = clean_list[i : i + VD_URL_CHECK_BATCH_SIZE]
        website_urls: List[str] = []
        for d in batch:
            website_urls.extend([
                f"https://{d}",
                f"http://{d}",
                f"https://{d}/",
                f"http://{d}/",
                f"https://www.{d}",
                f"http://www.{d}",
            ])

        status_code, data, text = _call_json_with_rotation(
            "post",
            COMPANIES_V4_API_URL,
            {
                "dataset": "internal",
                "filter": {"websiteUrl": website_urls, "isVirtualDomain": True},
                "from": 0,
                "size": 100,
            },
            token=token,
            key_manager=key_manager,
        )
        if status_code != 200 or not isinstance(data.get("result"), list):
            if status_code != 200:
                logger.warning(f"Associated VD lookup warning ({status_code}): {text[:200]}")
            continue

        for company in data["result"]:
            if not isinstance(company, dict) or not isinstance(company.get("website"), list):
                continue
            comp_id = str(company.get("domainProfileId") or company.get("id") or company.get("domainId") or "").strip()
            if not comp_id:
                continue
            for site in company["website"]:
                if isinstance(site, dict) and site.get("url"):
                    norm_u = normalize_domain(site["url"])
                    if norm_u and norm_u not in vd_map:
                        vd_map[norm_u] = comp_id

    return vd_map


def create_single_dot_domain(
    domain: str,
    *,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Dict[str, Any]:
    """Create a standard single-dot domain on Tracxn via `PUT /data/entities/2.0/domain-profile`."""
    dom = normalize_domain(domain)
    status_code, data, text = _call_json_with_rotation(
        "put",
        DOMAIN_PROFILE_WRITE_URL,
        {"domainName": dom, "dataset": "internal"},
        token=token,
        key_manager=key_manager,
    )
    msg = str(data.get("message") or "").strip()
    dp_id = str(data.get("id") or "").strip()
    if msg == "Successfully created the object" and dp_id:
        return {
            "status": "created_single_dot",
            "domain": dom,
            "domain_profile_id": dp_id,
            "is_virtual_domain": False,
            "tracxn_domain": dom,
            "error_code": "",
            "error_message": "",
        }
    return {
        "status": "error",
        "domain": dom,
        "domain_profile_id": "",
        "is_virtual_domain": False,
        "tracxn_domain": "",
        "error_code": data.get("errorCode") or status_code or "API_ERROR",
        "error_message": msg or text or "Single-dot domain creation failed",
    }


def _update_company_primary_website(
    domain_id: str,
    domain: str,
    *,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Tuple[bool, Any, str]:
    full_url = domain if domain.startswith("http") else f"https://{domain}"
    payload = {
        "id": domain_id,
        "website": {"0": {"url": full_url, "isPrimary": "Yes"}},
    }
    status_code, data, text = _call_json_with_rotation(
        "put",
        COMPANY_WRITE_URL,
        payload,
        token=token,
        key_manager=key_manager,
    )
    msg = str(data.get("message") or "").strip()
    if status_code == 200 and msg == "Successfully updated the object":
        return True, "", ""
    return False, data.get("errorCode") or status_code or "API_ERROR", msg or text or "Company website update failed"


def create_virtual_domain(
    domain: str,
    *,
    virtual_domain_type: str = DEFAULT_VIRTUAL_DOMAIN_TYPE,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Dict[str, Any]:
    """Create a Virtual Domain for a double-dot URL and attach its primary website via `/company`."""
    dom = normalize_domain(domain)
    prefixes = build_prefixes_to_try(dom)
    last_err_code: Any = "PREFIX_COLLISION"
    last_err_msg = ""

    for prefix in prefixes:
        payload = {
            "virtualDomainPrefix": prefix,
            "virtualDomainType": {"value": virtual_domain_type},
            "status": {"value": "PUBLISHED"},
        }
        status_code, data, text = _call_json_with_rotation(
            "put",
            DOMAIN_PROFILE_WRITE_URL,
            payload,
            token=token,
            key_manager=key_manager,
        )
        msg = str(data.get("message") or "").strip()
        dp_id = str(data.get("id") or "").strip()
        if msg == "Successfully created the object" and dp_id:
            url_ok, url_err_code, url_err_msg = _update_company_primary_website(
                dp_id, dom, token=token, key_manager=key_manager
            )
            if not url_ok:
                logger.warning(f"VD created ({dp_id}) for {dom} but company URL update failed: {url_err_code} {url_err_msg}")
            return {
                "status": "created_virtual_domain",
                "domain": dom,
                "domain_profile_id": dp_id,
                "is_virtual_domain": True,
                "tracxn_domain": f"{prefix}.vdtrxn",
                "website_updated": url_ok,
                "error_code": url_err_code if not url_ok else "",
                "error_message": url_err_msg if not url_ok else "",
            }

        if "Virtual Domain already exists with prefix" in msg:
            logger.info(f"Virtual domain prefix '{prefix}' already exists for {dom}; trying next candidate...")
            last_err_code = data.get("errorCode") or status_code or "PREFIX_COLLISION"
            last_err_msg = msg
            continue

        return {
            "status": "error",
            "domain": dom,
            "domain_profile_id": "",
            "is_virtual_domain": True,
            "tracxn_domain": "",
            "error_code": data.get("errorCode") or status_code or "API_ERROR",
            "error_message": msg or text or "Virtual domain creation failed",
        }

    return {
        "status": "error",
        "domain": dom,
        "domain_profile_id": "",
        "is_virtual_domain": True,
        "tracxn_domain": "",
        "error_code": last_err_code,
        "error_message": f"All candidate virtual domain prefixes already exist in Tracxn ({last_err_msg})".strip(),
    }


def ensure_domains_on_tracxn(
    raw_domains: Iterable[str],
    *,
    virtual_domain_type: str = DEFAULT_VIRTUAL_DOMAIN_TYPE,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Resolve or create Tracxn Domain Profile IDs for normalized domains.
    Single-dot domains use `{"domainName": domain}`; multi-dot domains clone DoubleDot
    checks (`Parent Domain Exists` exclusion + VD creation + `/company` primary website).
    """
    ordered_domains: List[str] = []
    seen_inputs: Set[str] = set()
    invalid_results: Dict[str, Dict[str, Any]] = {}

    for raw in raw_domains:
        dom = normalize_domain(raw)
        key = dom or str(raw or "").strip().lower()
        if not key or key in seen_inputs:
            continue
        seen_inputs.add(key)
        if not is_valid_domain(dom):
            invalid_results[key] = {
                "status": "invalid",
                "domain": key,
                "domain_profile_id": "",
                "is_virtual_domain": False,
                "tracxn_domain": "",
                "error_code": "INVALID_INPUT",
                "error_message": f'Invalid domain input: "{raw}"',
            }
            continue
        ordered_domains.append(dom)

    if not ordered_domains:
        return invalid_results

    roots_by_domain = {d: get_root_domain(d) for d in ordered_domains}
    lookup_set: Set[str] = set(ordered_domains)
    for d, root_d in roots_by_domain.items():
        if root_d and root_d != d:
            lookup_set.add(root_d)

    existing_map = fetch_existing_domains_map(lookup_set, token=token, key_manager=key_manager)

    vd_lookup: Set[str] = set()
    for d in ordered_domains:
        if d in existing_map or not is_double_dot_domain(d):
            root_d = roots_by_domain[d]
            if root_d != d and root_d not in existing_map:
                vd_lookup.add(root_d)
            continue
        vd_lookup.add(d)
        root_d = roots_by_domain[d]
        if root_d and root_d != d and root_d not in existing_map:
            vd_lookup.add(root_d)

    associated_vd_map = (
        fetch_associated_virtual_domains_map(vd_lookup, token=token, key_manager=key_manager)
        if vd_lookup
        else {}
    )

    results: Dict[str, Dict[str, Any]] = dict(invalid_results)
    to_create: List[str] = []

    for dom in ordered_domains:
        if dom in existing_map:
            match = existing_map[dom]
            results[dom] = {
                "status": "existing",
                "domain": dom,
                "domain_profile_id": match["id"],
                "is_virtual_domain": bool(match.get("is_virtual_domain")),
                "tracxn_domain": match.get("tracxn_domain") or dom,
                "error_code": "",
                "error_message": "",
            }
            continue

        if dom in associated_vd_map:
            results[dom] = {
                "status": "existing",
                "domain": dom,
                "domain_profile_id": associated_vd_map[dom],
                "is_virtual_domain": True,
                "tracxn_domain": dom,
                "error_code": "",
                "error_message": "",
            }
            continue

        root_d = roots_by_domain[dom]
        if root_d and root_d != dom:
            if root_d in existing_map:
                results[dom] = {
                    "status": "parent_domain_exists",
                    "domain": dom,
                    "parent_domain": root_d,
                    "domain_profile_id": existing_map[root_d]["id"],
                    "is_virtual_domain": False,
                    "tracxn_domain": existing_map[root_d].get("tracxn_domain") or root_d,
                    "error_code": "",
                    "error_message": f"Parent domain {root_d} already exists in Tracxn",
                }
                continue
            if root_d in associated_vd_map:
                results[dom] = {
                    "status": "parent_domain_exists",
                    "domain": dom,
                    "parent_domain": root_d,
                    "domain_profile_id": associated_vd_map[root_d],
                    "is_virtual_domain": True,
                    "tracxn_domain": root_d,
                    "error_code": "",
                    "error_message": f"Parent virtual domain {root_d} already exists in Tracxn",
                }
                continue

        to_create.append(dom)

    def _create_one(d: str) -> Tuple[str, Dict[str, Any]]:
        if is_double_dot_domain(d):
            return d, create_virtual_domain(
                d,
                virtual_domain_type=virtual_domain_type,
                token=token,
                key_manager=key_manager,
            )
        return d, create_single_dot_domain(d, token=token, key_manager=key_manager)

    if len(to_create) <= 1:
        for dom in to_create:
            _, created = _create_one(dom)
            results[dom] = created
    else:
        with ThreadPoolExecutor(max_workers=min(6, len(to_create))) as pool:
            for dom, created in pool.map(_create_one, to_create):
                results[dom] = created

    return results


async def ensure_domains_on_tracxn_async(
    raw_domains: Iterable[str],
    *,
    virtual_domain_type: str = DEFAULT_VIRTUAL_DOMAIN_TYPE,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> Dict[str, Dict[str, Any]]:
    """Async wrapper running `ensure_domains_on_tracxn` in a worker thread."""
    return await asyncio.to_thread(
        ensure_domains_on_tracxn,
        list(raw_domains),
        virtual_domain_type=virtual_domain_type,
        token=token,
        key_manager=key_manager,
    )


def _extract_clean_target_domain(urls: Iterable[Any]) -> str:
    """Return the first normalized, non-`.vdtrxn` domain stripped of path/query/port."""
    for raw in urls:
        cleaned = normalize_domain(raw)
        if cleaned and not cleaned.endswith(".vdtrxn") and is_valid_domain(cleaned):
            return cleaned
    return ""


async def resolve_virtual_domain_target_domain_async(
    domain: str,
    *,
    domain_profile_id: str = "",
    session: Any = None,
    token: Optional[str] = None,
    key_manager: Any = None,
) -> str:
    """
    Resolve and clean (host-only, no path/query) the real website domain stored
    on Tracxn for a `.vdtrxn` virtual domain. Checks `POST /api/4.0/companies`
    (`website[].url`, prioritizing `isPrimary == 'Yes'`) and falls back to
    `POST /api/2.2/domains` (`virtualDomainSources.web[].url`).
    """
    dom_norm = normalize_domain(domain)
    dp_clean = str(domain_profile_id or "").strip()
    if not dom_norm and not dp_clean:
        return ""

    km, static_tok = _resolve_token_source(token, key_manager)
    tok = (km.get_next_token() if km else static_tok) or ""
    if not tok or session is None:
        return ""

    hdrs = _build_headers(tok)

    async def _post_json(url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            async with session.post(url, json=payload, headers=hdrs, timeout=12, ssl=False) as resp:
                if resp.status != 200:
                    return {}
                data = await resp.json()
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # 1. Check /api/4.0/companies `website` list (prefer isPrimary == 'Yes')
    c40_filter: Dict[str, Any] = {"id": [dp_clean]} if dp_clean else {"domain": [dom_norm]}
    c40_data = await _post_json(
        COMPANIES_V4_API_URL,
        {"dataset": "internal", "filter": c40_filter, "from": 0, "size": 2},
    )
    c40_recs = c40_data.get("result") or []
    if (not c40_recs) and dp_clean and dom_norm:
        c40_data = await _post_json(
            COMPANIES_V4_API_URL,
            {"dataset": "internal", "filter": {"domain": [dom_norm]}, "from": 0, "size": 2},
        )
        c40_recs = c40_data.get("result") or []

    if c40_recs and isinstance(c40_recs[0], dict):
        sites = c40_recs[0].get("website") or []
        if isinstance(sites, list):
            primary_urls = [
                w.get("url")
                for w in sites
                if isinstance(w, dict) and w.get("url") and str(w.get("isPrimary") or "").strip().lower() == "yes"
            ]
            other_urls = [
                w.get("url")
                for w in sites
                if isinstance(w, dict) and w.get("url")
            ]
            cleaned = _extract_clean_target_domain(primary_urls + other_urls)
            if cleaned:
                return cleaned

    # 2. Fall back to /api/2.2/domains `virtualDomainSources.web`
    d22_filter: Dict[str, Any] = {"domain": [dom_norm]} if dom_norm else {"id": [dp_clean]}
    d22_data = await _post_json(
        DOMAINS_API_URL,
        {"dataset": "internal", "filter": d22_filter, "from": 0, "size": 2},
    )
    d22_recs = d22_data.get("result") or []
    if (not d22_recs) and dp_clean and dom_norm:
        d22_data = await _post_json(
            DOMAINS_API_URL,
            {"dataset": "internal", "filter": {"id": [dp_clean]}, "from": 0, "size": 2},
        )
        d22_recs = d22_data.get("result") or []

    if d22_recs and isinstance(d22_recs[0], dict):
        vd_src = d22_recs[0].get("virtualDomainSources") or {}
        web_list = vd_src.get("web") if isinstance(vd_src, dict) else []
        if isinstance(web_list, list):
            cleaned = _extract_clean_target_domain(
                w.get("url") for w in web_list if isinstance(w, dict) and w.get("url")
            )
            if cleaned:
                return cleaned

    return ""
