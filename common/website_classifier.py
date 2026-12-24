"""
Pre-scrape website classifier for Discovery Engine.

Classifies candidate domains into four categories before Tech Crawler / Waterfall scraping:
- "DONE"        : Working website (including www. or inner-page redirects on the same domain)
- "PARKED"      : Parked domain (detected via DNS NS/CNAME/A records or parked-page signals)
- "REDIRECTION" : Redirects to a different registrable domain
- "NOT WORKING" : Unreachable / NXDOMAIN / connection failure / HTTP error
"""

import asyncio
from collections import OrderedDict
import logging
import re
import socket
import time
from typing import Any, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

try:
    import lxml  # noqa: F401
    _BS4_PARSER = "lxml"
except Exception:
    _BS4_PARSER = "html.parser"

_DOH_CACHE: "OrderedDict[Tuple[str, str], Tuple[float, List[str]]]" = OrderedDict()
_DOH_CACHE_MAX = 10_000
_DOH_CACHE_TTL_SEC = 1800.0
_DOH_CIRCUIT_OPEN_UNTIL = 0.0
_MAX_SITEMAP_BYTES = 262_144  # 256 KB cap on /sitemap.xml reads

logger = logging.getLogger("WebsiteClassifier")

CLASSIFICATION_WORKING = "DONE"
CLASSIFICATION_PARKED = "PARKED"
CLASSIFICATION_REDIRECTION = "REDIRECTION"
CLASSIFICATION_NOT_WORKING = "NOT WORKING"
TERMINAL_SKIP_STATUSES = {
    CLASSIFICATION_PARKED,
    CLASSIFICATION_REDIRECTION,
    CLASSIFICATION_NOT_WORKING,
}

# Known domain parking nameserver / CNAME / host substrings
PARKED_DNS_INDICATORS = (
    "sedoparking",
    "sedo.com",
    "parkingcrew",
    "bodis.com",
    "bodisdns",
    "domaincontrol.com",  # only when paired with parked CNAME/IP, checked carefully below
    "parklogic",
    "above.com",
    "voodoo.com",
    "hugedomains",
    "dan.com",
    "afternic",
    "uniregistry",
    "cashparking",
    "domainapps",
    "dsredirection",
    "parked.com",
    "namebrightdns",
    "buydomains",
    "sav.com",
    "epik.com",
    "undeveloped.com",
)

# Strict NS/CNAME substrings that unambiguously indicate parking
STRICT_PARKED_DNS_SUBSTRINGS = tuple(
    s for s in PARKED_DNS_INDICATORS if s != "domaincontrol.com"
)

# Common second-level public suffixes so example.co.uk -> example.co.uk
_MULTI_PART_TLDS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk",
    "co.in", "net.in", "org.in", "ac.in",
    "com.au", "net.au", "org.au",
    "com.br", "com.mx", "com.sg", "com.hk",
    "co.jp", "co.kr", "co.za", "co.nz",
}


def extract_registrable_domain(host_or_url: str) -> str:
    """Extracts the normalized registrable root domain (ignoring www. and ports)."""
    raw = str(host_or_url or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = urlparse(raw).hostname or ""
    else:
        host = raw.split("/")[0].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    last_two = ".".join(parts[-2:])
    if last_two in _MULTI_PART_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last_two


async def _query_doh_records(
    domain: str,
    record_type: str,
    session: aiohttp.ClientSession,
    timeout_sec: float = 4.0,
) -> list[str]:
    """Queries Google DoH JSON API for DNS records with LRU caching & HTTP 429 circuit breaker."""
    global _DOH_CIRCUIT_OPEN_UNTIL
    cache_key = (domain, record_type)
    now = time.monotonic()
    cached = _DOH_CACHE.get(cache_key)
    if cached is not None:
        exp_ts, vals = cached
        if now < exp_ts:
            _DOH_CACHE.move_to_end(cache_key)
            return list(vals)
        _DOH_CACHE.pop(cache_key, None)

    if now < _DOH_CIRCUIT_OPEN_UNTIL:
        return []

    url = f"https://dns.google/resolve?name={domain}&type={record_type}"
    try:
        async with session.get(
            url,
            timeout=aiohttp.ClientTimeout(total=timeout_sec),
            headers={"Accept": "application/dns-json"},
        ) as resp:
            if resp.status == 429:
                await resp.read()
                _DOH_CIRCUIT_OPEN_UNTIL = time.monotonic() + 120.0
                logger.warning("⚠️ DoH dns.google returned 429; tripping circuit breaker for 120s.")
                return []
            if resp.status != 200:
                await resp.read()
                return []
            data = await resp.json(content_type=None)
            answers = data.get("Answer") or []
            out = [str(a.get("data", "")).strip().lower().rstrip(".") for a in answers if a.get("data")]
            _DOH_CACHE[cache_key] = (time.monotonic() + _DOH_CACHE_TTL_SEC, out)
            if len(_DOH_CACHE) > _DOH_CACHE_MAX:
                _DOH_CACHE.popitem(last=False)
            return out
    except Exception:
        return []


async def check_dns_status(
    domain: str,
    session: Optional[aiohttp.ClientSession] = None,
) -> Tuple[str, str]:
    """
    Checks DNS resolution (with 4s hard timeout) and NS/CNAME records.
    Returns (status, reason) where status is "OK", "PARKED", or "NOT WORKING".
    """
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom:
        return CLASSIFICATION_NOT_WORKING, "Empty or invalid domain"

    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(
            loop.getaddrinfo(clean_dom, None, proto=socket.IPPROTO_TCP),
            timeout=4.0,
        )
    except Exception as dns_err:
        # Retry with www. prefix before declaring NOT WORKING
        try:
            await asyncio.wait_for(
                loop.getaddrinfo(f"www.{clean_dom}", None, proto=socket.IPPROTO_TCP),
                timeout=4.0,
            )
        except Exception:
            return CLASSIFICATION_NOT_WORKING, f"DNS resolution failed: {dns_err}"

    if session is not None:
        ns_records, cname_records = await asyncio.gather(
            _query_doh_records(clean_dom, "NS", session),
            _query_doh_records(f"www.{clean_dom}", "CNAME", session),
        )
        all_dns = ns_records + cname_records
        for rec in all_dns:
            for indicator in STRICT_PARKED_DNS_SUBSTRINGS:
                if indicator in rec:
                    return CLASSIFICATION_PARKED, f"Parked DNS record matched '{indicator}' ({rec})"

    return "OK", ""


async def classify_website(
    domain: str,
    session: Optional[aiohttp.ClientSession] = None,
    timeout_sec: float = 10.0,
) -> Tuple[str, str, str]:
    """
    Classifies a domain before scraping.

    Returns:
        (status, reason, final_url)
        status is one of:
          - "DONE"        (Working website)
          - "PARKED"      (Parked website)
          - "REDIRECTION" (Redirects to a different registrable domain)
          - "NOT WORKING" (Unreachable / DNS failure / HTTP error)
    """
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom:
        return CLASSIFICATION_NOT_WORKING, "Invalid domain", ""

    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession()
        close_sess = True

    try:
        dns_status, dns_reason = await check_dns_status(clean_dom, session=active_sess)
        if dns_status in (CLASSIFICATION_PARKED, CLASSIFICATION_NOT_WORKING):
            return dns_status, dns_reason, ""

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        }
        timeout = aiohttp.ClientTimeout(total=timeout_sec)

        last_err = ""
        for scheme in ("https", "http"):
            target_url = f"{scheme}://{clean_dom}"
            try:
                # Try fast HEAD first (keeps TCP keep-alive pool intact without downloading body);
                # fall back to bounded 4 KB GET if HEAD is disallowed (405/501).
                async with active_sess.head(
                    target_url,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=True,
                    ssl=False,
                ) as resp:
                    await resp.read()
                    final_url = str(resp.url)
                    final_root = extract_registrable_domain(final_url)
                    if final_root and final_root != clean_dom:
                        return (
                            CLASSIFICATION_REDIRECTION,
                            f"Redirected to external domain {final_root} ({final_url})",
                            final_url,
                        )
                    if resp.status < 400 or resp.status in (401, 403, 429):
                        return CLASSIFICATION_WORKING, f"HTTP {resp.status}", final_url
                    # Servers often reject HEAD with 400/404/405/500/501 while serving 200 on GET: fall through to GET
                    last_err = f"HEAD HTTP {resp.status}"
            except Exception as head_err:
                last_err = str(head_err)

            try:
                async with active_sess.get(
                    target_url,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=True,
                    ssl=False,
                ) as resp:
                    try:
                        await resp.content.read(4096)
                    except Exception:
                        pass
                    final_url = str(resp.url)
                    final_root = extract_registrable_domain(final_url)

                    if final_root and final_root != clean_dom:
                        return (
                            CLASSIFICATION_REDIRECTION,
                            f"Redirected to external domain {final_root} ({final_url})",
                            final_url,
                        )

                    if resp.status >= 400 and resp.status not in (401, 403, 429):
                        last_err = f"HTTP {resp.status}"
                        continue

                    return CLASSIFICATION_WORKING, f"HTTP {resp.status}", final_url
            except Exception as req_err:
                last_err = str(req_err)
                continue

        return CLASSIFICATION_NOT_WORKING, f"Unreachable: {last_err or 'connection failed'}", ""
    finally:
        if close_sess:
            await active_sess.close()


_NOISE_PATH_RE = re.compile(
    r"(?:/(?:page/\d+|tag|category|author|wp-json|wp-content|login|signin|signup|register|cart|checkout|feed|rss|20\d{2}/\d{2})|\.(?:pdf|jpg|jpeg|png|gif|svg|webp|zip|xml|css|js)$)",
    re.I,
)


def _is_valid_company_url(url: str, root_domain: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    if extract_registrable_domain(parsed.hostname or "") != root_domain:
        return False
    if parsed.query and any(q in parsed.query.lower() for q in ("page=", "sort=", "filter=", "replytocom=")):
        return False
    path = (parsed.path or "/").rstrip("/")
    if _NOISE_PATH_RE.search(path):
        return False
    depth = len([p for p in path.split("/") if p])
    return depth <= 2


async def discover_site_urls(
    domain: str,
    home_html: str = "",
    session: Optional[aiohttp.ClientSession] = None,
    max_urls: int = 15,
) -> List[str]:
    """
    Language-agnostic structural URL discovery:
    1. Homepage URL
    2. All <header>, <nav>, and <footer> internal links from homepage HTML
    3. Shallow /sitemap.xml URLs (excluding blog/pagination/asset noise)
    Capped at max_urls.
    """
    clean_dom = extract_registrable_domain(domain)
    if not clean_dom:
        return []
    base_url = f"https://{clean_dom}"
    ordered: List[str] = [base_url]
    seen: Set[str] = {base_url.rstrip("/")}

    def _add(u: str) -> None:
        norm = u.split("#")[0].rstrip("/")
        if norm and norm not in seen and _is_valid_company_url(norm, clean_dom):
            seen.add(norm)
            ordered.append(norm)

    if home_html:
        def _parse_home_links(raw_h: str) -> List[str]:
            soup = BeautifulSoup(raw_h, _BS4_PARSER)
            found_urls: List[str] = []
            for container in soup.find_all(["header", "nav", "footer"]):
                for a in container.find_all("a", href=True):
                    found_urls.append(urljoin(base_url, str(a["href"]).strip()))
            for a in soup.find_all("a", href=True):
                found_urls.append(urljoin(base_url, str(a["href"]).strip()))
            return found_urls

        for candidate_u in await asyncio.to_thread(_parse_home_links, home_html):
            _add(candidate_u)
            if len(ordered) >= max_urls:
                return ordered[:max_urls]

    if session is not None and len(ordered) < max_urls:
        try:
            async with session.get(
                f"{base_url}/sitemap.xml",
                timeout=aiohttp.ClientTimeout(total=4),
                ssl=False,
            ) as resp:
                if resp.status == 200:
                    raw_xml = await resp.content.read(_MAX_SITEMAP_BYTES)
                    xml_text = raw_xml.decode("utf-8", errors="replace") if raw_xml else ""
                    for loc in re.findall(r"<loc>\s*(https?://[^<\s]+)\s*</loc>", xml_text, re.I):
                        _add(loc.strip())
                        if len(ordered) >= max_urls:
                            break
                else:
                    await resp.read()
        except Exception:
            pass

    return ordered[:max_urls]
