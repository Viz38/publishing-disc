import asyncio
import logging
import re
from typing import List, Optional, Tuple
from urllib.parse import urljoin, urlparse, urldefrag
import aiohttp
from bs4 import BeautifulSoup
from common.raw_data_cleaner import clean_waterfall_html_dom, clean_waterfall_text

logger = logging.getLogger(__name__)

try:
    from scrapling import Fetcher
    SCRAPLING_AVAILABLE = True
except ImportError:
    SCRAPLING_AVAILABLE = False

try:
    from camoufox.async_api import AsyncCamoufox
    CAMOUFOX_AVAILABLE = True
except ImportError:
    try:
        from camoufox.sync_api import Camoufox
        CAMOUFOX_AVAILABLE = True
    except ImportError:
        CAMOUFOX_AVAILABLE = False

# Global semaphore to limit concurrent browser instances per process
_camoufox_semaphore = asyncio.Semaphore(2)


# Prioritized internal page keywords matching Operations full-webpage requirements
PRIORITY_PAGE_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("product", "products"),
    ("service", "services"),
    ("about", "about-us", "aboutus"),
    ("pricing", "plans"),
    ("solution", "solutions"),
    ("offering", "offerings"),
    ("feature", "features"),
    ("technology", "tech", "platform"),
    ("mission",),
    ("vision", "vission"),
    ("impact", "social-impact", "social_impact"),
    ("team", "leadership", "people"),
    ("contact", "contact-us", "contactus"),
    ("privacy", "privacy-policy"),
    ("terms", "t-and-c", "t&c", "terms-and-conditions", "tos", "legal"),
)

_SKIP_EXTENSIONS = (
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".js", ".json", ".xml", ".zip", ".tar", ".gz", ".mp4", ".mp3",
    ".woff", ".woff2", ".ttf", ".eot",
)


def _normalize_host(netloc: str) -> str:
    host = (netloc or "").split(":")[0].strip().lower()
    return host[4:] if host.startswith("www.") else host


def select_priority_internal_urls(
    links: List[str], base_url: str, max_pages: int = 12
) -> List[str]:
    """
    Filters internal same-domain URLs and returns up to `max_pages` prioritized
    URLs matching required company pages (Products, Services, About, Pricing,
    Solutions, Offerings, Features, Technology, Mission, Vision, Impact, Team,
    Contact, Privacy, T&C).
    """
    if not links or not base_url:
        return []

    base_parsed = urlparse(base_url)
    base_host = _normalize_host(base_parsed.netloc)
    base_path = base_parsed.path.rstrip("/") or "/"

    scored: List[Tuple[int, int, str]] = []
    seen_paths = {base_path}

    for idx, raw_link in enumerate(links):
        try:
            full = urljoin(base_url, str(raw_link).strip())
            defragged, _ = urldefrag(full)
            parsed = urlparse(defragged)
            if parsed.scheme not in ("http", "https"):
                continue
            if _normalize_host(parsed.netloc) != base_host:
                continue
            path_lower = (parsed.path.rstrip("/") or "/").lower()
            if path_lower in seen_paths:
                continue
            if any(path_lower.endswith(ext) for ext in _SKIP_EXTENSIONS):
                continue

            # Match against priority groups (0 = highest priority)
            matched_rank = None
            tokens = [t for t in re.split(r"[/\-_]+", path_lower) if t]
            for rank, kw_group in enumerate(PRIORITY_PAGE_GROUPS):
                if any(kw in tokens or kw in path_lower for kw in kw_group):
                    matched_rank = rank
                    break

            if matched_rank is not None:
                seen_paths.add(path_lower)
                scored.append((matched_rank, idx, defragged))
        except Exception:
            continue

    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored[:max_pages]]


def extract_internal_urls_from_markdown(
    markdown: str, base_url: str, max_pages: int = 12
) -> List[str]:
    """Extracts prioritized internal URLs from markdown links and bare URLs."""
    if not markdown or not base_url:
        return []
    md_links = re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", markdown)
    bare_links = re.findall(r"https?://[^\s\)\]>\"']+", markdown)
    combined = md_links + bare_links
    return select_priority_internal_urls(combined, base_url, max_pages=max_pages)


def clean_html_to_text(html: str, base_url: str) -> Tuple[str, List[str]]:
    """
    Parse HTML, strip layout/noise tags, purge NUL bytes, and extract clean text and internal links.
    Standardized according to Scraper - Waterfall implementation.
    """
    if not html:
        return "", []

    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return "", []

    # Extract internal links BEFORE DOM pruning so nav/footer links (About, Products, Privacy, T&C) are preserved
    links: List[str] = []
    base_host = _normalize_host(urlparse(base_url).netloc)
    for a_tag in soup.find_all("a", href=True):
        href = a_tag.get("href", "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        try:
            full_url = urljoin(base_url, href)
            defragged, _ = urldefrag(full_url)
            parsed = urlparse(defragged)
            if _normalize_host(parsed.netloc) == base_host and defragged not in links and defragged != base_url:
                links.append(defragged)
        except Exception:
            continue

    # Advanced DOM-level noise pruning (semantic tags + noise classes/IDs/modals/banners)
    clean_waterfall_html_dom(soup)

    # Purge any NUL characters and clean whitespace
    text = soup.get_text(separator=" ", strip=True).replace("\x00", "")
    text = re.sub(r"\s+", " ", text).strip()
    # Apply text post-filtering for UI artifacts and footer legal text
    text = clean_waterfall_text(text)

    return text, links


def is_permanent_network_error(err: Optional[Exception]) -> bool:
    """
    Identifies non-recoverable network errors (e.g. non-existent domain, DNS failure, connection refused)
    where retrying through Scrapling or Camoufox will inevitably fail and waste 30-40 seconds.
    Standardized according to publishing-sr patterns.
    """
    if err is None:
        return False

    err_str = str(err).lower()

    permanent_indicators = (
        "nodename nor servname provided",
        "name or service not known",
        "getaddrinfo failed",
        "could not resolve host",
        "connection refused",
        "no address associated with hostname",
        "failed to resolve",
        "err_name_not_resolved",
        "cannot connect to host",
    )

    if any(ind in err_str for ind in permanent_indicators):
        return True

    if hasattr(err, "os_error") and err.os_error:
        sub_str = str(err.os_error).lower()
        if any(ind in sub_str for ind in permanent_indicators):
            return True

    return False


def is_parked_domain(html: str, text: str) -> bool:
    """
    Detects domain parking, sale landing pages, or broker redirects.
    Standardized according to publishing-sr patterns to avoid wasting NIM summary & Gemini tokens.
    """
    html_lower = (html or "").lower()
    text_lower = (text or "").lower()

    parking_brokers = (
        "dan.com",
        "sedo.com",
        "afternic.com",
        "godaddy.com/domainsearch",
        "hugedomains.com",
        "domainmarket.com",
        "squadhelp.com",
        "brandpa.com",
        "undeveloped.com",
        "parkingcrew.net",
        "bodis.com",
    )

    for broker in parking_brokers:
        if broker in html_lower:
            return True

    parking_phrases = (
        "buy this domain",
        "this domain is for sale",
        "domain may be for sale",
        "is parked free",
        "parked by",
        "domain parking",
        "inquire about this domain",
        "the domain is available for sale",
        "registered at namecheap",
        "domain is registered and protected",
    )

    if len(text_lower) < 2000:
        for phrase in parking_phrases:
            if phrase in text_lower:
                return True

    return False


class WaterfallScraper:
    """
    Progressive Multi-Tier Scraper modeled after Tracxn Scraper - Waterfall:
    Tier 0: Fast async HTTP via aiohttp + BeautifulSoup
    Tier 1: Scrapling anti-bot fetcher fallback
    Tier 2: Camoufox basic headless browser
    Tier 3: Camoufox full stealth browser
    """

    def __init__(self, max_chars: int = 48000):
        self.max_chars = max_chars
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

    async def _try_http(
        self, session: Optional[aiohttp.ClientSession], url: str, timeout_sec: float = 10.0
    ) -> Tuple[Optional[str], str, Optional[Exception]]:
        """Tier 0: Fast async HTTP GET."""
        if not session:
            return None, "", None
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=min(5.0, timeout_sec))
            async with session.get(
                url, headers=self.headers, timeout=timeout, allow_redirects=True, ssl=False
            ) as resp:
                if resp.status == 200:
                    text = await resp.text(errors="replace")
                    if text and text.strip():
                        return text, "HTTP", None
        except Exception as e:
            return None, "", e
        return None, "", None

    async def _try_scrapling(self, url: str, timeout_sec: float = 12.0) -> Tuple[Optional[str], str]:
        """Tier 1: Scrapling fetcher fallback."""
        if not SCRAPLING_AVAILABLE:
            return None, ""
        loop = asyncio.get_running_loop()
        try:
            def _sync_fetch():
                fetcher = Fetcher()
                resp = fetcher.get(url)
                return resp.text

            html = await asyncio.wait_for(
                loop.run_in_executor(None, _sync_fetch), timeout=timeout_sec
            )
            if html and html.strip():
                return html, "Scrapling"
        except Exception:
            pass
        return None, ""

    async def _try_camoufox(self, url: str, timeout_sec: float = 18.0) -> Tuple[Optional[str], str]:
        """Tier 2: Camoufox basic headless browser."""
        if not CAMOUFOX_AVAILABLE:
            return None, ""
        try:
            async with _camoufox_semaphore:
                try:
                    from camoufox.async_api import AsyncCamoufox
                    async with AsyncCamoufox(
                        headless=True, block_images=True, i_know_what_im_doing=True
                    ) as browser:
                        page = await browser.new_page()
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        content = await page.content()
                        if content and content.strip():
                            return content, "Camoufox Basic"
                except Exception:
                    # Fallback to sync Camoufox in executor if async API encounters an event loop conflict
                    from camoufox.sync_api import Camoufox
                    loop = asyncio.get_running_loop()

                    def _sync_camoufox():
                        with Camoufox(headless=True, block_images=True, i_know_what_im_doing=True) as browser:
                            page = browser.new_page()
                            page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                            return page.content()

                    content = await asyncio.wait_for(
                        loop.run_in_executor(None, _sync_camoufox), timeout=timeout_sec + 2.0
                    )
                    if content and content.strip():
                        return content, "Camoufox Basic"
        except Exception:
            pass
        return None, ""

    async def _try_camoufox_stealth(self, url: str, timeout_sec: float = 25.0) -> Tuple[Optional[str], str]:
        """Tier 3: Camoufox stealth browser with humanize=True."""
        if not CAMOUFOX_AVAILABLE:
            return None, ""
        try:
            async with _camoufox_semaphore:
                try:
                    from camoufox.async_api import AsyncCamoufox
                    async with AsyncCamoufox(
                        headless=True, humanize=True, block_images=True, i_know_what_im_doing=True
                    ) as browser:
                        page = await browser.new_page()
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        content = await page.content()
                        if content and len(content.strip()) > 50:
                            return content, "Camoufox Full Stealth"
                except Exception:
                    pass
        except Exception:
            pass
        return None, ""

    async def fetch(
        self, session: Optional[aiohttp.ClientSession], url: str
    ) -> Tuple[Optional[str], str]:
        """Progressively try all tiers until one returns valid HTML."""
        # Tier 0: HTTP Requests
        html, method, err = await self._try_http(session, url)
        if html:
            return html, method

        if is_permanent_network_error(err):
            # Fast fail immediately, avoid wasting 30+ seconds on Scrapling and Camoufox
            return None, "FAILED_DNS"

        # Tier 1: Scrapling
        html, method = await self._try_scrapling(url)
        if html:
            return html, method

        # Tier 2: Camoufox Basic
        html, method = await self._try_camoufox(url)
        if html:
            return html, method

        # Tier 3: Camoufox Full Stealth
        html, method = await self._try_camoufox_stealth(url)
        if html:
            return html, method

        return None, "FAILED"

    async def scrape_domain(
        self,
        session: Optional[aiohttp.ClientSession],
        domain: str,
        scrape_subpages: bool = True,
        max_subpages: int = 8,
    ) -> Tuple[str, str]:
        """
        Scrapes a domain's homepage and prioritized internal subpages using the
        progressive waterfall model, clubbing all page text together.
        Returns: (clean_text, winning_method)
        """
        domain_clean = domain.strip().lower()
        if not domain_clean.startswith("http://") and not domain_clean.startswith("https://"):
            start_url = f"https://{domain_clean}"
        else:
            start_url = domain_clean

        # Attempt primary HTTPS URL
        html, method = await self.fetch(session, start_url)

        if method == "FAILED_DNS":
            logger.info(f"Fast-failing domain {domain_clean} due to DNS failure.")
            return "", "FAILED_DNS"

        # Fallback to HTTP if HTTPS failed completely (and not a permanent DNS error)
        if not html and start_url.startswith("https://"):
            http_fallback = "http://" + start_url[8:]
            html, method = await self.fetch(session, http_fallback)
            if method == "FAILED_DNS":
                return "", "FAILED_DNS"
            if html:
                start_url = http_fallback

        if not html:
            return "", "FAILED"

        main_text, inner_links = clean_html_to_text(html, start_url)
        html_sections: List[str] = [html]

        # Check for parked domain
        if is_parked_domain(html, main_text):
            logger.info(f"Domain {domain_clean} identified as parked domain.")
            return "", "PARKED_DOMAIN"

        sections: List[str] = []
        if main_text:
            sections.append(f"--- PAGE: {start_url} ---\n{main_text}")

        if scrape_subpages and inner_links and max_subpages > 0:
            sub_urls = select_priority_internal_urls(inner_links, start_url, max_pages=max_subpages)
            if sub_urls:
                sem = asyncio.Semaphore(4)

                async def _fetch_sub(u: str) -> Tuple[str, str, str]:
                    async with sem:
                        sub_html, _ = await self.fetch(session, u)
                        if not sub_html:
                            return u, "", ""
                        sub_text, _ = clean_html_to_text(sub_html, u)
                        return u, sub_text, sub_html

                sub_results = await asyncio.gather(*[_fetch_sub(u) for u in sub_urls], return_exceptions=True)
                seen_texts = {main_text[:200]} if main_text else set()
                for res in sub_results:
                    if isinstance(res, tuple):
                        sub_u, sub_t, sub_h = res
                        if sub_t and len(sub_t) >= 40 and sub_t[:200] not in seen_texts:
                            seen_texts.add(sub_t[:200])
                            sections.append(f"--- PAGE: {sub_u} ---\n{sub_t}")
                            if sub_h:
                                html_sections.append(sub_h)

        self.last_html = "\n".join(html_sections)
        clubbed = "\n\n".join(sections) if sections else main_text
        return clubbed[: self.max_chars], method
