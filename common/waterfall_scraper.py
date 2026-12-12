import asyncio
import logging
import re
from typing import List, Optional, Tuple
from urllib.parse import urljoin, urlparse, urldefrag
import aiohttp
from bs4 import BeautifulSoup
from common.raw_data_cleaner import (
    clean_waterfall_html_dom,
    clean_waterfall_text,
    extract_head_metadata_text,
)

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

try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False

# Global semaphores to limit concurrent browser instances per process
_camoufox_semaphore = asyncio.Semaphore(2)
_playwright_semaphore = asyncio.Semaphore(2)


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

    # Extract head metadata (<title>, meta description, JSON-LD) BEFORE DOM noise stripping
    head_meta = extract_head_metadata_text(soup)

    # Extract internal links BEFORE DOM pruning in case nav/footer holds links
    links: List[str] = []
    base_netloc = urlparse(base_url).netloc
    for a_tag in soup.find_all("a", href=True):
        href = a_tag.get("href", "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        try:
            full_url = urljoin(base_url, href)
            defragged, _ = urldefrag(full_url)
            parsed = urlparse(defragged)
            if parsed.netloc == base_netloc and defragged not in links and defragged != base_url:
                links.append(defragged)
        except Exception:
            continue

    # Advanced DOM-level noise pruning for SD/LD generation
    clean_waterfall_html_dom(soup)

    # Purge any NUL characters and clean whitespace
    text = soup.get_text(separator=" ", strip=True).replace("\x00", "")
    text = re.sub(r"\s+", " ", text).strip()
    text = clean_waterfall_text(text)

    if len(text) < 200 and head_meta:
        text = f"{head_meta} {text}".strip() if head_meta.lower() not in text.lower() else text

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
        "parked domain",
        "domain name on hostinger",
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

    @staticmethod
    def _root_host(url_or_host: str) -> str:
        parsed = urlparse(url_or_host if "://" in url_or_host else f"https://{url_or_host}")
        host = (parsed.netloc or "").split(":")[0].strip().lower()
        if host.startswith("www."):
            host = host[4:]
        return host

    @staticmethod
    def _is_external_redirect(orig_url: str, final_url: str) -> bool:
        orig_host = WaterfallScraper._root_host(orig_url)
        final_host = WaterfallScraper._root_host(final_url)
        if not orig_host or not final_host:
            return False
        if orig_host == final_host:
            return False
        if final_host.endswith("." + orig_host) or orig_host.endswith("." + final_host):
            return False
        return True

    @staticmethod
    def _is_browser_or_proxy_error(html: Optional[str]) -> bool:
        """Detect browser neterror pages or HTTP proxy plain-text errors wrapped by Firefox/Chromium."""
        if not html or not html.strip():
            return True
        hl = html.lower()
        error_markers = (
            "backend error: dial tcp:",
            "chrome-error://chromewebdata",
            "about:neterror",
            "err_name_not_resolved",
            "err_connection_refused",
            "err_connection_timed_out",
            "err_ssl_protocol_error",
            "this site can't be reached",
            "this site can\u2019t be reached",
            "hmm. we're having trouble finding that site",
            "hmm. we\u2019re having trouble finding that site",
        )
        if any(m in hl for m in error_markers):
            return True
        if "backend error:" in hl and "no such host" in hl:
            return True
        if "resource://content-accessible/plaintext.css" in hl and len(hl) < 1000 and (
            "error" in hl or "no such host" in hl or "lookup " in hl or "bad gateway" in hl
        ):
            return True
        return False

    @staticmethod
    def _usable_text_len(html: Optional[str], url: str) -> int:
        if WaterfallScraper._is_browser_or_proxy_error(html):
            return 0
        txt, _ = clean_html_to_text(html or "", url)
        return len(txt.strip())

    async def _try_http(
        self, session: Optional[aiohttp.ClientSession], url: str, timeout_sec: float = 10.0
    ) -> Tuple[Optional[str], str, Optional[Exception]]:
        """Tier 0: Fast async HTTP GET (follows relative/www redirects, detects true cross-domain redirects)."""
        if not session:
            return None, "", None
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=min(5.0, timeout_sec))
            async with session.get(
                url, headers=self.headers, timeout=timeout, allow_redirects=True, ssl=False
            ) as resp:
                final_url = str(getattr(resp, "url", "") or url)
                if self._is_external_redirect(url, final_url):
                    return None, "REDIRECTING", None
                if 200 <= resp.status < 300:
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
                        resp = await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        await page.wait_for_timeout(3000)
                        if self._is_external_redirect(url, page.url):
                            return None, "REDIRECTING"
                        content = await page.content()
                        if self._is_browser_or_proxy_error(content) or (
                            resp is not None and resp.status >= 500 and self._usable_text_len(content, url) < 250
                        ):
                            return None, ""
                        if content and content.strip():
                            return content, "Camoufox Basic"
                except Exception:
                    # Fallback to sync Camoufox in executor if async API encounters an event loop conflict
                    from camoufox.sync_api import Camoufox
                    loop = asyncio.get_running_loop()

                    def _sync_camoufox():
                        with Camoufox(headless=True, block_images=True, i_know_what_im_doing=True) as browser:
                            page = browser.new_page()
                            resp = page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                            content = page.content()
                            if self._is_browser_or_proxy_error(content) or (
                                resp is not None and resp.status >= 500 and self._usable_text_len(content, url) < 250
                            ):
                                return None
                            return content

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
                        resp = await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        await page.wait_for_timeout(3000)
                        if self._is_external_redirect(url, page.url):
                            return None, "REDIRECTING"
                        content = await page.content()
                        if self._is_browser_or_proxy_error(content) or (
                            resp is not None and resp.status >= 500 and self._usable_text_len(content, url) < 250
                        ):
                            return None, ""
                        if content and len(content.strip()) > 50:
                            return content, "Camoufox Full Stealth"
                except Exception:
                    pass
        except Exception:
            pass
        return None, ""

    async def _try_playwright(self, url: str, timeout_sec: float = 18.0) -> Tuple[Optional[str], str]:
        """Tier 4: Headless Playwright Chromium fallback for JS SPAs and anti-bot challenges."""
        if not PLAYWRIGHT_AVAILABLE:
            return None, ""
        try:
            async with _playwright_semaphore:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(
                        headless=True,
                        args=["--disable-blink-features=AutomationControlled"],
                    )
                    try:
                        context = await browser.new_context(
                            user_agent=self.headers["User-Agent"],
                            ignore_https_errors=True,
                        )
                        page = await context.new_page()
                        resp = await page.goto(
                            url,
                            wait_until="domcontentloaded",
                            timeout=int(timeout_sec * 1000),
                        )
                        # Allow SPAs and JS cookie/challenge scripts (e.g., aes.js) time to settle
                        for _ in range(7):
                            await page.wait_for_timeout(600)
                            if self._is_external_redirect(url, page.url):
                                return None, "REDIRECTING"
                            candidate = await page.content()
                            if self._is_browser_or_proxy_error(candidate):
                                continue
                            if self._usable_text_len(candidate, url) >= 120:
                                return candidate, "Playwright"
                        if self._is_external_redirect(url, page.url):
                            return None, "REDIRECTING"
                        content = await page.content()
                        if self._is_browser_or_proxy_error(content) or (
                            resp is not None and resp.status >= 500 and self._usable_text_len(content, url) < 250
                        ):
                            return None, ""
                        if content and content.strip():
                            return content, "Playwright"
                    finally:
                        await browser.close()
        except Exception:
            pass
        return None, ""

    async def fetch(
        self, session: Optional[aiohttp.ClientSession], url: str, min_clean_chars: int = 100
    ) -> Tuple[Optional[str], str]:
        """Progressively try all tiers until one returns >= min_clean_chars cleaned text (e.g. cascading SPAs)."""
        best_html: Optional[str] = None
        best_method: str = ""
        best_len: int = 0

        def _consider(candidate_html: Optional[str], candidate_method: str) -> bool:
            nonlocal best_html, best_method, best_len
            if self._is_browser_or_proxy_error(candidate_html):
                return False
            c_len = self._usable_text_len(candidate_html, url)
            if best_html is None or c_len > best_len:
                best_html = candidate_html
                best_method = candidate_method
                best_len = c_len
            return c_len >= min_clean_chars

        # Tier 0: HTTP Requests
        html, method, err = await self._try_http(session, url)
        if method == "REDIRECTING":
            return None, "Redirecting"
        if _consider(html, method):
            return best_html, best_method

        if is_permanent_network_error(err) and best_html is None:
            return None, "FAILED_DNS"

        # Tier 1: Scrapling
        html, method = await self._try_scrapling(url)
        if _consider(html, method):
            return best_html, best_method

        # Tier 2: Camoufox Basic
        html, method = await self._try_camoufox(url)
        if method == "REDIRECTING":
            return None, "Redirecting"
        if _consider(html, method):
            return best_html, best_method

        # Tier 3: Camoufox Full Stealth
        html, method = await self._try_camoufox_stealth(url)
        if method == "REDIRECTING":
            return None, "Redirecting"
        if _consider(html, method):
            return best_html, best_method

        # Tier 4: Headless Playwright Chromium (handles JS SPAs / challenges when Camoufox binary is absent)
        html, method = await self._try_playwright(url)
        if method == "REDIRECTING":
            return None, "Redirecting"
        if _consider(html, method):
            return best_html, best_method

        if best_html:
            return best_html, best_method
        return None, "FAILED"

    async def scrape_domain_with_html(
        self, session: Optional[aiohttp.ClientSession], domain: str
    ) -> Tuple[str, str, str]:
        """
        Scrapes a domain using the progressive waterfall model (bare + www, HTTPS -> HTTP,
        cascading to Scrapling/Camoufox whenever cleaned text is thin < 100 chars).
        Returns: (clean_text_for_sd_ld, raw_html_untouched_for_cdp, winning_method)
        """
        domain_clean = domain.strip().lower()
        if domain_clean.startswith(("http://", "https://")):
            parsed = urlparse(domain_clean)
            host_only = (parsed.netloc or "").strip()
            candidate_urls = [domain_clean]
            if host_only and not host_only.startswith("www."):
                candidate_urls.append(f"https://www.{host_only}")
        else:
            bare_host = domain_clean.lstrip("/")
            candidate_urls = [f"https://{bare_host}"]
            if not bare_host.startswith("www."):
                candidate_urls.append(f"https://www.{bare_host}")
            candidate_urls.append(f"http://{bare_host}")
            if not bare_host.startswith("www."):
                candidate_urls.append(f"http://www.{bare_host}")

        best_clean = ""
        best_raw = ""
        best_method = "FAILED"
        dns_only = True

        for target_url in candidate_urls:
            html, method = await self.fetch(session, target_url)
            if method == "Redirecting":
                return "", "", "Redirecting"
            if method != "FAILED_DNS":
                dns_only = False
            if html:
                main_text, _ = clean_html_to_text(html, target_url)
                if is_parked_domain(html, main_text):
                    logger.info(f"Domain {domain_clean} identified as parked domain.")
                    return "", "", "Parked"
                if len(main_text.strip()) > len(best_clean.strip()) or not best_raw:
                    best_clean = main_text
                    best_raw = html
                    best_method = method
                if len(best_clean.strip()) >= 100:
                    return best_clean[:self.max_chars], best_raw, best_method

        if not best_raw and dns_only:
            logger.info(f"Fast-failing domain {domain_clean} due to DNS failure.")
            return "", "", "FAILED_DNS"

        return best_clean[:self.max_chars], best_raw, (best_method if best_raw else "FAILED")

    async def scrape_domain(
        self, session: Optional[aiohttp.ClientSession], domain: str
    ) -> Tuple[str, str]:
        """Backward-compatible wrapper returning (clean_text, winning_method)."""
        main_text, _raw_html, method = await self.scrape_domain_with_html(session, domain)
        return main_text, method
