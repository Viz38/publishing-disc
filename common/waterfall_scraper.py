import asyncio
from contextlib import asynccontextmanager
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urldefrag
import aiohttp
from bs4 import BeautifulSoup
from common.raw_data_cleaner import (
    clean_waterfall_html_dom,
    clean_waterfall_text,
    extract_head_metadata_text,
)

logger = logging.getLogger(__name__)

# Cap HTTP response reads to 2 MB so giant pages/blobs never spike RAM or BeautifulSoup CPU
MAX_HTTP_BODY_BYTES = 2 * 1024 * 1024
_BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font", "stylesheet"})
_BINARY_CONTENT_PREFIXES = (
    "image/", "video/", "audio/", "font/",
    "application/pdf", "application/zip", "application/gzip",
    "application/octet-stream", "application/msword",
    "application/vnd.", "application/x-tar",
)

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
_camoufox_semaphore = asyncio.Semaphore(max(1, int(os.getenv("MAX_CAMOUFOX_CONCURRENCY", "4"))))
_playwright_semaphore = asyncio.Semaphore(max(1, int(os.getenv("MAX_PLAYWRIGHT_CONCURRENCY", "4"))))


class PersistentPlaywrightPool:
    """
    Reuses a single headless Chromium browser instance per process/event loop instead of
    cold-booting a full Chromium process tree on every URL.
    Each URL runs in an isolated BrowserContext + Page (blocking images/media/fonts/CSS),
    always closes page & context in try/finally, and recycles the browser after
    `max_pages_per_browser` pages to eliminate long-running Chromium memory creep.
    """

    def __init__(
        self,
        max_pages_per_browser: int = 100,
        launcher_fn: Optional[Callable[[], Any]] = None,
    ):
        self.max_pages_per_browser = max(1, int(max_pages_per_browser))
        self._launcher_fn = launcher_fn
        self._pw_cm = None
        self._pw = None
        self._browser = None
        self._pages_served = 0
        self._active_contexts = 0
        self._recycle_pending = False
        self._lock: Optional[asyncio.Lock] = None

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _close_browser_unlocked(self) -> None:
        browser = self._browser
        self._browser = None
        self._pages_served = 0
        self._recycle_pending = False
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass

    async def _ensure_browser(self):
        async with self._get_lock():
            if self._browser is not None:
                is_conn = True
                if hasattr(self._browser, "is_connected"):
                    try:
                        is_conn = bool(self._browser.is_connected())
                    except Exception:
                        is_conn = False
                if not is_conn:
                    await self._close_browser_unlocked()
                elif self._recycle_pending and self._active_contexts == 0:
                    await self._close_browser_unlocked()

            if self._browser is None:
                if self._launcher_fn is not None:
                    self._browser = await self._launcher_fn()
                else:
                    if self._pw is None:
                        self._pw_cm = async_playwright()
                        self._pw = await self._pw_cm.__aenter__()
                    self._browser = await self._pw.chromium.launch(
                        headless=True,
                        args=[
                            "--disable-blink-features=AutomationControlled",
                            "--disable-dev-shm-usage",
                            "--disable-gpu",
                            "--no-sandbox",
                            "--disable-extensions",
                            "--disable-background-networking",
                            "--disable-renderer-backgrounding",
                        ],
                    )
                self._pages_served = 0
                self._recycle_pending = False

            self._active_contexts += 1
            self._pages_served += 1
            if self._pages_served >= self.max_pages_per_browser:
                self._recycle_pending = True
            return self._browser

    async def _release_context_slot(self, crashed: bool = False) -> None:
        async with self._get_lock():
            self._active_contexts = max(0, self._active_contexts - 1)
            if (crashed or self._recycle_pending) and self._active_contexts == 0:
                await self._close_browser_unlocked()

    @asynccontextmanager
    async def acquire_page(self, user_agent: str, block_resources: bool = True):
        browser = await self._ensure_browser()
        context = None
        page = None
        crashed = False
        try:
            context = await browser.new_context(
                user_agent=user_agent,
                ignore_https_errors=True,
            )
            page = await context.new_page()
            if block_resources and hasattr(page, "route"):
                async def _abort_heavy(route):
                    try:
                        if route.request.resource_type in _BLOCKED_RESOURCE_TYPES:
                            await route.abort()
                        else:
                            await route.continue_()
                    except Exception:
                        try:
                            await route.continue_()
                        except Exception:
                            pass
                try:
                    await page.route("**/*", _abort_heavy)
                except Exception:
                    pass
            yield page
        except Exception:
            if hasattr(browser, "is_connected"):
                try:
                    crashed = not browser.is_connected()
                except Exception:
                    crashed = True
            raise
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass
            await self._release_context_slot(crashed=crashed)

    async def close(self) -> None:
        async with self._get_lock():
            await self._close_browser_unlocked()
            if self._pw_cm is not None:
                try:
                    await self._pw_cm.__aexit__(None, None, None)
                except Exception:
                    pass
                self._pw_cm = None
                self._pw = None


_PLAYWRIGHT_POOLS: Dict[int, PersistentPlaywrightPool] = {}


def _get_playwright_pool() -> PersistentPlaywrightPool:
    loop = asyncio.get_running_loop()
    key = id(loop)
    pool = _PLAYWRIGHT_POOLS.get(key)
    if pool is None:
        max_pages = max(10, int(os.getenv("PLAYWRIGHT_MAX_PAGES_PER_BROWSER", "100")))
        pool = PersistentPlaywrightPool(max_pages_per_browser=max_pages)
        _PLAYWRIGHT_POOLS[key] = pool
    return pool


# Prioritized internal page keywords matching Operations full-webpage requirements
# across global languages (EN, ES, PT, FR, DE, IT, NL, NO/SV/DA, PL, TR, ID, VI,
# JA, ZH, KO, RU, AR). Clean non-matching internal HTML pages are kept as a
# lower-priority fallback tier so unlisted languages are never dropped.
PRIORITY_PAGE_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("about", "about-us", "aboutus", "nosotros", "sobre-nosotros", "empresa", "quienes-somos", "sobre", "quem-somos",
     "a-propos", "apropos", "qui-sommes-nous", "ueber-uns", "uber-uns", "unternehmen", "chi-siamo", "azienda",
     "over-ons", "bedrijf", "om-oss", "om-os", "o-nas", "hakkimizda", "tentang", "tentang-kami", "ve-chung-toi",
     "会社概要", "企業情報", "私たちについて", "关于", "关于我们", "회사소개", "소개", "о-нас", "компания", "من-نحن"),
    ("product", "products", "productos", "produtos", "produits", "produkte", "prodotti", "producten",
     "urunler", "produk", "san-pham", "製品", "产品", "제품", "продукты", "منتجات"),
    ("service", "services", "servicios", "servicos", "leistungen", "servizi", "diensten",
     "hizmetler", "layanan", "dich-vu", "サービス", "服务", "서비스", "услуги", "خدمات"),
    ("offering", "offerings", "angebote", "offres", "ofertas"),
    ("solution", "solutions", "soluciones", "solucoes", "loesungen", "losungen", "soluzioni", "oplossingen",
     "solusi", "ソリューション", "解决方案", "솔루션", "решения", "حلول"),
    ("feature", "features", "funktionen", "fonctionnalites", "funcionalidades", "caracteristicas"),
    ("technology", "tech", "platform", "tecnologia", "technologie", "技術", "技术", "기술", "технологии", "تقنية"),
    ("pricing", "plans", "precios", "precos", "tarifs", "prix", "preise", "prezzi", "prijzen",
     "料金", "价格", "요금", "가격", "цены", "أسعار"),
    ("mission", "mision", "missao", "ミッション", "使命", "미션", "миссия", "مهمة"),
    ("vision", "vission"),
    ("impact", "social-impact", "social_impact"),
    ("team", "people", "equipo", "equipe", "squadra", "チーム", "团队", "팀", "команда", "فريق"),
    ("leadership", "liderazgo", "diretoria", "direction", "fuehrung", "fuhrung", "leitung", "руководство"),
    ("governance", "gobernanza", "governanca", "gouvernance", "bestuur", "治理"),
    ("board-of-directors", "board_of_directors", "board", "directors", "directorio", "junta", "conselho",
     "conseil", "vorstand", "aufsichtsrat", "consiglio", "役員", "董事会"),
    ("management", "executive", "executives", "gestion", "gestao", "dirigenza", "管理团队", "управление"),
    ("contact", "contact-us", "contactus", "contacto", "contato", "kontakt", "contatti", "contatto",
     "iletisim", "hubungi", "lien-he", "お問い合わせ", "联系", "联系我们", "문의", "контакты", "اتصل", "تواصل"),
    ("author", "authors", "autor", "autores", "auteur", "auteurs", "autoren", "autore", "autori"),
    ("blog", "blogs", "articles", "insights", "articulos", "artigos", "artikel", "ブログ", "博客", "블로그", "مدونة"),
    ("event", "events", "webinar", "webinars", "conference", "conferences", "eventos", "evenements",
     "veranstaltungen", "eventi", "evenementen", "イベント", "活动", "이벤트", "события", "فعاليات"),
    ("privacy-policy", "privacy", "privacidad", "privacidade", "confidentialite", "datenschutz",
     "プライバシー", "隐私", "개인정보", "политика", "конфиденциальность", "خصوصية"),
    ("terms", "t-and-c", "t&c", "terms-and-conditions", "tos", "legal", "impressum"),
)

_SKIP_PATH_FRAGMENTS = (
    "/login", "/signin", "/sign-in", "/signup", "/sign-up", "/register", "/logout",
    "/cart", "/checkout", "/my-account", "/account/", "/wp-admin", "/wp-json",
    "/cgi-sys", "/cdn-cgi", "/_next/", "/static/", "/assets/", "/feed/", "/search",
    "/auth/", "/oauth/", "/admin/", "/password", "/forgot",
)

_SKIP_EXTENSIONS = (
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".js", ".json", ".xml", ".zip", ".tar", ".gz", ".mp4", ".mp3",
    ".woff", ".woff2", ".ttf", ".eot",
)


def _normalize_host(netloc: str) -> str:
    host = (netloc or "").split(":")[0].strip().lower()
    return host[4:] if host.startswith("www.") else host


_TRACKING_QUERY_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "msclkid", "yclid", "_ga", "ref",
})

_META_CHARSET_RE = re.compile(rb'<meta[^>]+charset=["\']?\s*([A-Za-z0-9_\-]+)', re.IGNORECASE)
_HEADER_CHARSET_RE = re.compile(r'charset=["\']?\s*([A-Za-z0-9_\-]+)', re.IGNORECASE)


def decode_html_bytes(raw_bytes: bytes, content_type: str = "") -> str:
    """
    Decodes HTTP response bytes honoring Content-Type charset and <meta charset>
    for global legacy encodings (Shift_JIS, EUC-JP, GBK, Big5, Windows-1252, ISO-8859-1)
    before falling back to UTF-8.
    """
    if not raw_bytes:
        return ""
    candidates: List[str] = []
    m_hdr = _HEADER_CHARSET_RE.search(content_type or "")
    if m_hdr:
        candidates.append(m_hdr.group(1).strip().lower())
    head = raw_bytes[:4096]
    m_meta = _META_CHARSET_RE.search(head)
    if m_meta:
        try:
            candidates.append(m_meta.group(1).decode("ascii", errors="ignore").strip().lower())
        except Exception:
            pass
    candidates.extend(["utf-8", "utf-8-sig"])
    seen = set()
    for enc in candidates:
        if not enc or enc in seen:
            continue
        seen.add(enc)
        try:
            return raw_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _canonical_path_query_key(parsed) -> Tuple[str, str, str]:
    """Returns (decoded_path, canonical_query_without_tracking, combined_key)."""
    path_decoded = unquote(parsed.path.rstrip("/") or "/")
    path_lower = path_decoded.lower()
    if not parsed.query:
        return path_lower, "", path_lower
    kept = [
        (k.lower(), unquote(v).lower())
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    kept.sort()
    q_norm = urlencode(kept) if kept else ""
    key = f"{path_lower}?{q_norm}" if q_norm else path_lower
    return path_lower, q_norm, key


def select_priority_internal_urls(
    links: List[str], base_url: str, max_pages: int = 18
) -> List[str]:
    """
    Filters internal same-domain URLs across all languages and returns up to `max_pages`
    URLs: priority-matched company pages first (EN + global language slugs, percent-decoded
    for non-Latin scripts, keeping distinct query-string pages while stripping tracking
    params), followed by clean same-domain HTML fallback pages so unlisted languages or
    bespoke slugs are still scraped.
    """
    if not links or not base_url:
        return []

    base_parsed = urlparse(base_url)
    base_host = _normalize_host(base_parsed.netloc)
    _, _, base_key = _canonical_path_query_key(base_parsed)
    fallback_rank = len(PRIORITY_PAGE_GROUPS)

    scored: List[Tuple[int, int, int, str]] = []
    seen_keys = {base_key}

    for idx, raw_link in enumerate(links):
        try:
            full = urljoin(base_url, str(raw_link).strip())
            defragged, _ = urldefrag(full)
            parsed = urlparse(defragged)
            if parsed.scheme not in ("http", "https"):
                continue
            if _normalize_host(parsed.netloc) != base_host:
                continue
            path_lower, q_norm, page_key = _canonical_path_query_key(parsed)
            if page_key in seen_keys:
                continue
            if any(path_lower.endswith(ext) for ext in _SKIP_EXTENSIONS):
                continue
            if any(frag in (path_lower + "/") for frag in _SKIP_PATH_FRAGMENTS):
                continue

            # Strip tracking params cleanly from returned URL if present
            out_url = defragged
            if parsed.query:
                kept_raw = [
                    (k, v)
                    for k, v in parse_qsl(parsed.query, keep_blank_values=False)
                    if k.lower() not in _TRACKING_QUERY_PARAMS
                ]
                if len(kept_raw) != len(parse_qsl(parsed.query, keep_blank_values=False)):
                    q_str = urlencode(kept_raw)
                    out_url = parsed._replace(query=q_str).geturl()

            # Match against multilingual priority groups across both path and query
            match_surface = f"{path_lower} {unquote(q_norm).lower()}".strip()
            matched_rank = None
            tokens = [t for t in re.split(r"[/\-_?=&+\s]+", match_surface) if t]
            for rank, kw_group in enumerate(PRIORITY_PAGE_GROUPS):
                if any(kw in tokens or kw in match_surface for kw in kw_group):
                    matched_rank = rank
                    break

            seen_keys.add(page_key)
            if matched_rank is not None:
                scored.append((matched_rank, 0, idx, out_url))
            else:
                depth = len([seg for seg in path_lower.split("/") if seg])
                scored.append((fallback_rank, depth, idx, out_url))
        except Exception:
            continue

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored[:max_pages]]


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

    # Extract head metadata (<title>, meta description, JSON-LD) BEFORE DOM pruning
    head_meta = extract_head_metadata_text(soup)

    # Extract internal links BEFORE DOM pruning so nav/footer links (About, Products, Privacy, T&C) are preserved
    links: List[str] = []
    seen_links = {base_url}
    base_host = _normalize_host(urlparse(base_url).netloc)
    for a_tag in soup.find_all("a", href=True):
        href = a_tag.get("href", "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        try:
            full_url = urljoin(base_url, href)
            defragged, _ = urldefrag(full_url)
            parsed = urlparse(defragged)
            if _normalize_host(parsed.netloc) == base_host and defragged not in seen_links:
                seen_links.add(defragged)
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
        "domain parking",
        "inquire about this domain",
        "the domain is available for sale",
        "registered at namecheap",
        "domain is registered and protected",
        "parked domain",
        "domain name on hostinger",
    )

    if len(text_lower) < 2000:
        for phrase in parking_phrases:
            if phrase in text_lower:
                return True

    return False


_CAMOUFOX_DISABLED_RUNTIME = False
_CAMOUFOX_DISABLE_LOGGED = False


def _is_camoufox_binary_installed() -> bool:
    """
    Returns True only if the Camoufox/Camoucat browser binary is already extracted locally.
    Never triggers a runtime 1.3 GB download inside production scraping workers.
    """
    if os.getenv("DISABLE_CAMOUFOX", "false").strip().lower() in ("true", "1", "yes"):
        return False
    try:
        from camoufox import pkgman
        if hasattr(pkgman, "camoufox_path"):
            p = pkgman.camoufox_path(download_if_missing=False)
            return bool(p and os.path.exists(str(p)))
        if hasattr(pkgman, "installed_verstr"):
            return bool(pkgman.installed_verstr())
    except Exception:
        return False
    return False


def _disable_camoufox_for_runtime(reason: str) -> None:
    global _CAMOUFOX_DISABLED_RUNTIME, _CAMOUFOX_DISABLE_LOGGED
    _CAMOUFOX_DISABLED_RUNTIME = True
    if not _CAMOUFOX_DISABLE_LOGGED:
        _CAMOUFOX_DISABLE_LOGGED = True
        logger.warning(f"Disabling Camoufox for this process ({reason}); falling back to Playwright Chromium.")


def _should_trip_camoufox_circuit(exc: Exception) -> bool:
    s = str(exc or "").lower()
    return any(
        sig in s
        for sig in (
            "errno 122",
            "disk quota exceeded",
            "release-assets.githubusercontent.com",
            "camoucat",
            "not installed",
            "download",
        )
    )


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

        self.last_html = ""

    @staticmethod
    def _root_host(url_or_host: str) -> str:
        return _normalize_host(urlparse(url_or_host if "://" in url_or_host else f"https://{url_or_host}").netloc)

    @staticmethod
    def _is_external_redirect(orig_url: str, final_url: str) -> bool:
        orig_host = WaterfallScraper._root_host(orig_url)
        final_host = WaterfallScraper._root_host(final_url)
        if not orig_host or not final_host or orig_host == final_host:
            return False
        if final_host.endswith("." + orig_host) or orig_host.endswith("." + final_host):
            return False
        return True

    @staticmethod
    def _is_browser_or_proxy_error(html: Optional[str]) -> bool:
        if not html or not html.strip():
            return True
        hl = html.lower()
        error_markers = (
            "backend error: dial tcp:", "chrome-error://chromewebdata", "about:neterror",
            "err_name_not_resolved", "err_connection_refused", "err_connection_timed_out",
            "err_ssl_protocol_error", "this site can't be reached", "this site can\u2019t be reached",
            "hmm. we're having trouble finding that site", "hmm. we\u2019re having trouble finding that site",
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
        """Tier 0: Fast async HTTP GET."""
        if not session:
            return None, "", None
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=min(5.0, timeout_sec))
            async with session.get(
                url, headers=self.headers, timeout=timeout, allow_redirects=True, ssl=False
            ) as resp:
                final_url = str(resp.url)
                self.last_final_url = final_url
                if self._is_external_redirect(url, final_url):
                    return None, "Redirecting", None
                if resp.status == 200:
                    ctype = str(resp.headers.get("Content-Type", "") or "").lower()
                    if any(ctype.startswith(p) for p in _BINARY_CONTENT_PREFIXES):
                        return None, "", None
                    raw_bytes = await resp.content.read(MAX_HTTP_BODY_BYTES)
                    text = decode_html_bytes(raw_bytes, ctype) if raw_bytes else ""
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
        """Tier 2: Camoufox basic headless browser (never downloads binary at runtime; strict page cleanup)."""
        if not CAMOUFOX_AVAILABLE or _CAMOUFOX_DISABLED_RUNTIME:
            return None, ""
        if not _is_camoufox_binary_installed():
            _disable_camoufox_for_runtime("browser binary not pre-installed")
            return None, ""
        try:
            async with _camoufox_semaphore:
                from camoufox.async_api import AsyncCamoufox
                async with AsyncCamoufox(
                    headless=True, block_images=True, i_know_what_im_doing=True
                ) as browser:
                    page = await browser.new_page()
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        content = await page.content()
                        if content and content.strip():
                            return content, "Camoufox Basic"
                    finally:
                        try:
                            await page.close()
                        except Exception:
                            pass
        except Exception as exc:
            if _should_trip_camoufox_circuit(exc):
                _disable_camoufox_for_runtime(str(exc)[:120])
        return None, ""

    async def _try_camoufox_stealth(self, url: str, timeout_sec: float = 25.0) -> Tuple[Optional[str], str]:
        """Tier 3: Camoufox stealth browser with humanize=True (never downloads binary at runtime; strict page cleanup)."""
        if not CAMOUFOX_AVAILABLE or _CAMOUFOX_DISABLED_RUNTIME:
            return None, ""
        if not _is_camoufox_binary_installed():
            _disable_camoufox_for_runtime("browser binary not pre-installed")
            return None, ""
        try:
            async with _camoufox_semaphore:
                from camoufox.async_api import AsyncCamoufox
                async with AsyncCamoufox(
                    headless=True, humanize=True, block_images=True, i_know_what_im_doing=True
                ) as browser:
                    page = await browser.new_page()
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        content = await page.content()
                        if content and len(content.strip()) > 50:
                            return content, "Camoufox Full Stealth"
                    finally:
                        try:
                            await page.close()
                        except Exception:
                            pass
        except Exception as exc:
            if _should_trip_camoufox_circuit(exc):
                _disable_camoufox_for_runtime(str(exc)[:120])
        return None, ""

    async def _try_playwright(self, url: str, timeout_sec: float = 18.0) -> Tuple[Optional[str], str]:
        """Tier 4: Headless Playwright Chromium fallback using persistent browser pool & lightweight text polling."""
        if not PLAYWRIGHT_AVAILABLE:
            return None, ""
        try:
            async with _playwright_semaphore:
                pool = _get_playwright_pool()
                async with pool.acquire_page(user_agent=self.headers["User-Agent"], block_resources=True) as page:
                    resp = await page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=int(timeout_sec * 1000),
                    )
                    for _ in range(7):
                        await page.wait_for_timeout(600)
                        if self._is_external_redirect(url, page.url):
                            return None, "REDIRECTING"
                        try:
                            vis_len = await page.evaluate(
                                "() => (document.body && document.body.innerText ? document.body.innerText.trim().length : 0)"
                            )
                        except Exception:
                            vis_len = 0
                        if isinstance(vis_len, (int, float)) and vis_len >= 120:
                            candidate = await page.content()
                            if not self._is_browser_or_proxy_error(candidate):
                                return candidate, "Playwright"
                    if self._is_external_redirect(url, page.url):
                        return None, "REDIRECTING"
                    content = await page.content()
                    if self._is_browser_or_proxy_error(content):
                        return None, ""
                    if resp is not None and resp.status >= 500:
                        usable = await asyncio.to_thread(self._usable_text_len, content, url)
                        if usable < 250:
                            return None, ""
                    if content and content.strip():
                        return content, "Playwright"
        except Exception:
            pass
        return None, ""

    async def fetch(
        self, session: Optional[aiohttp.ClientSession], url: str, min_clean_chars: int = 100
    ) -> Tuple[Optional[str], str]:
        """Progressively try all tiers (HTTP -> Scrapling -> Camoufox -> Playwright) until valid HTML."""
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

        # Tier 4: Headless Playwright Chromium
        html, method = await self._try_playwright(url)
        if method == "REDIRECTING":
            return None, "Redirecting"
        if _consider(html, method):
            return best_html, best_method

        if best_html:
            return best_html, best_method
        return None, "FAILED"

    async def scrape_domain_with_html(
        self,
        session: Optional[aiohttp.ClientSession],
        domain: str,
        scrape_subpages: bool = True,
        max_subpages: int = 18,
    ) -> Tuple[str, str, str]:
        """Scrapes full domain (homepage + subpages) and also returns raw HTML."""
        self.last_html = ""
        text, method = await self.scrape_domain(
            session, domain, scrape_subpages=scrape_subpages, max_subpages=max_subpages
        )
        return text, method, getattr(self, "last_html", "") or ""

    async def scrape_domain(
        self,
        session: Optional[aiohttp.ClientSession],
        domain: str,
        scrape_subpages: bool = True,
        max_subpages: int = 18,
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

        if method in ("FAILED_DNS", "Redirecting"):
            logger.info(f"Fast-failing domain {domain_clean} ({method}).")
            return "", method

        # Fallback to HTTP if HTTPS failed completely (and not a permanent DNS error)
        if not html and start_url.startswith("https://"):
            http_fallback = "http://" + start_url[8:]
            html, method = await self.fetch(session, http_fallback)
            if method in ("FAILED_DNS", "Redirecting"):
                return "", method
            if html:
                start_url = http_fallback

        if not html:
            return "", "FAILED"

        main_text, inner_links = await asyncio.to_thread(clean_html_to_text, html, start_url)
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
                        sub_text, _ = await asyncio.to_thread(clean_html_to_text, sub_html, u)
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

    async def probe_homepage_for_tc(
        self,
        session: Optional[aiohttp.ClientSession],
        domain: str,
        max_internal_pages: int = 18,
    ) -> Dict[str, Any]:
        """
        Pre-TC homepage probe:
          - Classifies REDIRECTING, PARKED, or NOT_WORKING before submitting to Tech Crawler.
          - For WORKING domains, discovers up to `max_internal_pages` (default 10) prioritized
            internal URLs alongside the homepage so each page is submitted individually to TC.
        """
        domain_clean = str(domain or "").strip().lower()
        if not domain_clean:
            return {"status": "NOT_WORKING", "final_url": "", "primary_domain": "", "urls": [], "error_reason": "Empty domain"}

        start_url = domain_clean if domain_clean.startswith(("http://", "https://")) else f"https://{domain_clean}"
        self.last_final_url = ""
        html, method = await self.fetch(session, start_url)

        if method == "Redirecting":
            final_url = getattr(self, "last_final_url", "") or ""
            dest_host = self._root_host(final_url)
            return {
                "status": "REDIRECTING",
                "final_url": final_url or dest_host,
                "primary_domain": dest_host,
                "urls": [],
                "error_reason": f"External redirect to {dest_host or final_url}",
            }

        if method == "FAILED_DNS":
            return {
                "status": "NOT_WORKING",
                "final_url": "",
                "primary_domain": "",
                "urls": [],
                "error_reason": "Website not working (DNS resolution failed)",
            }

        if not html and start_url.startswith("https://"):
            http_fallback = "http://" + start_url[8:]
            self.last_final_url = ""
            html, method = await self.fetch(session, http_fallback)
            if method == "Redirecting":
                final_url = getattr(self, "last_final_url", "") or ""
                dest_host = self._root_host(final_url)
                return {
                    "status": "REDIRECTING",
                    "final_url": final_url or dest_host,
                    "primary_domain": dest_host,
                    "urls": [],
                    "error_reason": f"External redirect to {dest_host or final_url}",
                }
            if method == "FAILED_DNS":
                return {
                    "status": "NOT_WORKING",
                    "final_url": "",
                    "primary_domain": "",
                    "urls": [],
                    "error_reason": "Website not working (DNS resolution failed)",
                }
            if html:
                start_url = http_fallback

        if not html:
            return {
                "status": "NOT_WORKING",
                "final_url": getattr(self, "last_final_url", "") or start_url,
                "primary_domain": "",
                "urls": [],
                "error_reason": "Website not working (unreachable/empty response)",
            }

        main_text, inner_links = await asyncio.to_thread(clean_html_to_text, html, start_url)
        if is_parked_domain(html, main_text):
            return {
                "status": "PARKED",
                "final_url": getattr(self, "last_final_url", "") or start_url,
                "primary_domain": "",
                "urls": [],
                "error_reason": "Website parked",
            }

        sub_urls = select_priority_internal_urls(inner_links, start_url, max_pages=max_internal_pages) if inner_links else []
        urls = [start_url]
        seen = {start_url.rstrip("/").lower()}
        for u in sub_urls:
            uk = u.rstrip("/").lower()
            if uk not in seen:
                seen.add(uk)
                urls.append(u)
            if len(urls) >= max_internal_pages + 1:
                break

        return {
            "status": "WORKING",
            "final_url": getattr(self, "last_final_url", "") or start_url,
            "primary_domain": self._root_host(start_url),
            "urls": urls,
            "home_html": html,
            "error_reason": "",
        }

    async def scrape_urls(
        self,
        session: Optional[aiohttp.ClientSession],
        urls: List[str],
        max_concurrency: int = 4,
    ) -> Tuple[str, str, str]:
        """
        Scrapes a specific list of URLs (e.g. Tech Crawler failed subpages) using the
        progressive waterfall model. Returns (merged_sections_text, merged_html, method_summary).
        """
        clean_urls: List[str] = []
        seen_urls = set()
        for u in urls or []:
            cu = str(u or "").strip()
            if not cu:
                continue
            if not cu.startswith("http://") and not cu.startswith("https://"):
                cu = f"https://{cu}"
            key = cu.rstrip("/").lower()
            if key not in seen_urls:
                seen_urls.add(key)
                clean_urls.append(cu)

        if not clean_urls:
            return "", "", "FAILED (0/0)"

        sem = asyncio.Semaphore(max(1, int(max_concurrency)))

        async def _fetch_one(target_url: str) -> Tuple[str, str, str, str]:
            async with sem:
                try:
                    html, method = await self.fetch(session, target_url)
                except Exception as exc:
                    logger.debug(f"Waterfall scrape_urls error for {target_url}: {exc}")
                    return target_url, "", "", "FAILED"
                if not html or method in ("FAILED_DNS", "Redirecting", "FAILED"):
                    return target_url, "", "", method or "FAILED"
                text, _ = await asyncio.to_thread(clean_html_to_text, html, target_url)
                if not text or len(text.strip()) < 40 or is_parked_domain(html, text):
                    return target_url, "", "", method or "EMPTY"
                return target_url, text.strip(), html, method or "HTTP"

        results = await asyncio.gather(*[_fetch_one(u) for u in clean_urls], return_exceptions=True)

        sections: List[str] = []
        html_sections: List[str] = []
        seen_prefixes = set()
        methods: List[str] = []
        recovered = 0

        for res in results:
            if not isinstance(res, tuple):
                continue
            u, txt, raw_h, meth = res
            if txt and len(txt) >= 40 and txt[:200] not in seen_prefixes:
                seen_prefixes.add(txt[:200])
                sections.append(f"--- PAGE: {u} ---\n{txt}")
                if raw_h:
                    html_sections.append(raw_h)
                if meth:
                    methods.append(meth)
                recovered += 1

        self.last_html = "\n".join(html_sections)
        top_method = methods[0] if methods else "FAILED"
        summary = f"{top_method} ({recovered}/{len(clean_urls)})"
        return "\n\n".join(sections)[: self.max_chars], self.last_html, summary


_PAGE_SECTION_RE = re.compile(r"(?=^--- PAGE:\s*[^\n]+---\s*$)", re.MULTILINE)


def _split_page_sections(text: str) -> List[Tuple[str, str]]:
    """Splits combined page text into (normalized_url_key, raw_block) tuples."""
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in _PAGE_SECTION_RE.split(raw) if p.strip()]
    out: List[Tuple[str, str]] = []
    for part in parts:
        m = re.match(r"^--- PAGE:\s*([^\n]+?)\s*---\s*(.*)$", part, re.DOTALL)
        if m:
            url_key = m.group(1).strip().rstrip("/").lower()
            body = m.group(2).strip()
            if body:
                out.append((url_key, f"--- PAGE: {m.group(1).strip()} ---\n{body}"))
        else:
            out.append(("", part))
    return out


def merge_page_sections(base_text: str, extra_text: str) -> str:
    """
    Merges TC multi-page markdown and Waterfall-recovered page sections while
    deduplicating by normalized page URL and 200-char body prefix.
    """
    merged: List[str] = []
    seen_urls = set()
    seen_prefixes = set()

    for url_key, block in _split_page_sections(base_text) + _split_page_sections(extra_text):
        body = re.sub(r"^--- PAGE:\s*[^\n]+---\s*", "", block).strip()
        if not body:
            continue
        prefix = body[:200]
        if url_key and url_key in seen_urls:
            continue
        if prefix in seen_prefixes:
            continue
        if url_key:
            seen_urls.add(url_key)
        seen_prefixes.add(prefix)
        merged.append(block)

    return "\n\n".join(merged)


def merge_html_sections(base_html: str, extra_html: str) -> str:
    """Appends Waterfall-recovered HTML fragments to TC HTML when not already present."""
    b = str(base_html or "").strip()
    e = str(extra_html or "").strip()
    if not b:
        return e
    if not e:
        return b
    if e[:200] in b:
        return b
    return f"{b}\n{e}"
