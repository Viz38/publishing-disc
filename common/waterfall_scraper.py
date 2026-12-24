import asyncio
from contextlib import asynccontextmanager
import logging
import os
import re
import socket
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urldefrag
import aiohttp
from bs4 import BeautifulSoup

try:
    import lxml  # noqa: F401
    _BS4_PARSER = "lxml"
except Exception:
    _BS4_PARSER = "html.parser"
from common.raw_data_cleaner import (
    clean_waterfall_html_dom,
    clean_waterfall_text,
    extract_head_metadata_text,
)

logger = logging.getLogger(__name__)

try:
    from curl_cffi.requests import AsyncSession as CurlCffiAsyncSession
    CURL_CFFI_AVAILABLE = True
except ImportError:
    CurlCffiAsyncSession = None  # type: ignore[assignment]
    CURL_CFFI_AVAILABLE = False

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

# Loop-scoped semaphores to limit concurrent browser instances per process/event loop
_CAMOUFOX_SEMS: Dict[Any, asyncio.Semaphore] = {}
_PLAYWRIGHT_SEMS: Dict[Any, asyncio.Semaphore] = {}


def _get_camoufox_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    _prune_dead_loop_keys(_CAMOUFOX_SEMS)
    sem = _CAMOUFOX_SEMS.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(max(1, int(os.getenv("MAX_CAMOUFOX_CONCURRENCY", "4"))))
        _CAMOUFOX_SEMS[loop] = sem
    return sem


def _get_playwright_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    _prune_dead_loop_keys(_PLAYWRIGHT_SEMS)
    sem = _PLAYWRIGHT_SEMS.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(max(1, int(os.getenv("MAX_PLAYWRIGHT_CONCURRENCY", "4"))))
        _PLAYWRIGHT_SEMS[loop] = sem
    return sem


_camoufox_semaphore = asyncio.Semaphore(max(1, int(os.getenv("MAX_CAMOUFOX_CONCURRENCY", "4"))))
_playwright_semaphore = asyncio.Semaphore(max(1, int(os.getenv("MAX_PLAYWRIGHT_CONCURRENCY", "4"))))


_BG_TEARDOWN_TASKS: set = set()


def _track_bg_task(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _BG_TEARDOWN_TASKS.add(task)
    task.add_done_callback(_BG_TEARDOWN_TASKS.discard)
    return task


class PersistentPlaywrightPool:
    """
    Reuses a single headless Chromium browser instance per process/event loop instead of
    cold-booting a full Chromium process tree on every URL.
    Each URL runs in an isolated BrowserContext + Page (blocking images/media/fonts/CSS),
    always closes page & context in try/finally, and recycles the browser cleanly via an
    asyncio.Condition drain gate after `max_pages_per_browser` pages.
    """

    def __init__(
        self,
        max_pages_per_browser: int = 100,
        launcher_fn: Optional[Callable[[], Any]] = None,
        drain_timeout: float = 60.0,
        context_timeout: float = 15.0,
    ):
        self.max_pages_per_browser = max(1, int(max_pages_per_browser))
        self._launcher_fn = launcher_fn
        self._drain_timeout = max(0.05, float(drain_timeout))
        self._context_timeout = max(0.05, float(context_timeout))
        self._pw_cm = None
        self._pw = None
        self._browser = None
        self._generation = 0
        self._pages_served = 0
        self._active_contexts = 0
        self._recycle_pending = False
        self._cond: Optional[asyncio.Condition] = None

    def _get_cond(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def _close_browser_unlocked(self) -> None:
        browser = self._browser
        self._browser = None
        self._generation += 1
        self._pages_served = 0
        self._recycle_pending = False
        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), timeout=5.0)
            except Exception:
                pass

    async def _ensure_browser(self):
        cond = self._get_cond()
        loop = asyncio.get_running_loop()
        async with cond:
            # Gate new admissions while a recycle is pending so active slots drain cleanly to 0,
            # with a bounded max drain timeout so a wedged page can never deadlock the pool.
            if self._browser is not None and self._recycle_pending and self._active_contexts > 0:
                deadline = loop.time() + self._drain_timeout
                while self._browser is not None and self._recycle_pending and self._active_contexts > 0:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        logger.warning(
                            f"⚠️ [PlaywrightPool] Recycle drain timed out after {self._drain_timeout:.1f}s "
                            f"with {self._active_contexts} active slot(s); force-recycling browser."
                        )
                        await self._close_browser_unlocked()
                        self._active_contexts = 0
                        cond.notify_all()
                        break
                    try:
                        await asyncio.wait_for(cond.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        logger.warning(
                            f"⚠️ [PlaywrightPool] Recycle drain timed out after {self._drain_timeout:.1f}s "
                            f"with {self._active_contexts} active slot(s); force-recycling browser."
                        )
                        await self._close_browser_unlocked()
                        self._active_contexts = 0
                        cond.notify_all()
                        break

            if self._browser is not None:
                is_conn = True
                if hasattr(self._browser, "is_connected"):
                    try:
                        is_conn = bool(self._browser.is_connected())
                    except Exception:
                        is_conn = False
                if not is_conn and self._active_contexts == 0:
                    await self._close_browser_unlocked()
                elif not is_conn:
                    self._recycle_pending = True
                    deadline = loop.time() + self._drain_timeout
                    while self._browser is not None and self._active_contexts > 0:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            break
                        try:
                            await asyncio.wait_for(cond.wait(), timeout=remaining)
                        except asyncio.TimeoutError:
                            break
                    await self._close_browser_unlocked()
                    self._active_contexts = 0
                    cond.notify_all()
                elif self._recycle_pending and self._active_contexts == 0:
                    await self._close_browser_unlocked()

            if self._browser is None:
                try:
                    if self._launcher_fn is not None:
                        self._browser = await asyncio.wait_for(self._launcher_fn(), timeout=30.0)
                    else:
                        if self._pw is None:
                            self._pw_cm = async_playwright()
                            self._pw = await asyncio.wait_for(self._pw_cm.__aenter__(), timeout=30.0)
                        self._browser = await asyncio.wait_for(
                            self._pw.chromium.launch(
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
                            ),
                            timeout=30.0,
                        )
                except BaseException:
                    # Clean up partial Playwright driver/browser handle if cancelled or launch fails
                    await self._close_browser_unlocked()
                    if self._pw_cm is not None:
                        try:
                            await asyncio.wait_for(self._pw_cm.__aexit__(None, None, None), timeout=5.0)
                        except Exception:
                            pass
                        self._pw_cm = None
                        self._pw = None
                    cond.notify_all()
                    raise
                self._generation += 1
                self._pages_served = 0
                self._recycle_pending = False

            self._active_contexts += 1
            self._pages_served += 1
            if self._pages_served >= self.max_pages_per_browser:
                self._recycle_pending = True
            return self._browser, self._generation

    async def _release_context_slot(self, crashed: bool = False, generation: Optional[int] = None) -> None:
        cond = self._get_cond()
        async with cond:
            # Ignore delayed teardowns from an older force-recycled browser generation
            if generation is not None and generation != self._generation:
                return
            self._active_contexts = max(0, self._active_contexts - 1)
            if crashed:
                self._recycle_pending = True
            if self._recycle_pending and self._active_contexts == 0:
                await self._close_browser_unlocked()
                cond.notify_all()
            elif self._active_contexts == 0:
                cond.notify_all()

    @asynccontextmanager
    async def acquire_page(self, user_agent: str, block_resources: bool = True):
        browser, gen = await self._ensure_browser()
        context = None
        page = None
        crashed = False
        try:
            try:
                context = await asyncio.wait_for(
                    browser.new_context(
                        user_agent=user_agent,
                        ignore_https_errors=True,
                    ),
                    timeout=self._context_timeout,
                )
                page = await asyncio.wait_for(context.new_page(), timeout=self._context_timeout)
            except asyncio.TimeoutError:
                crashed = True
                raise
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
                    await asyncio.wait_for(page.route("**/*", _abort_heavy), timeout=5.0)
                except Exception:
                    pass
            yield page
        except Exception:
            if not crashed and hasattr(browser, "is_connected"):
                try:
                    crashed = not browser.is_connected()
                except Exception:
                    crashed = True
            raise
        finally:
            async def _safe_teardown(_p=page, _c=context, _cr=crashed, _g=gen):
                if _p is not None:
                    if hasattr(_p, "unroute_all"):
                        try:
                            await asyncio.wait_for(_p.unroute_all(behavior="ignoreErrors"), timeout=2.0)
                        except Exception:
                            pass
                    try:
                        await asyncio.wait_for(_p.close(), timeout=5.0)
                    except Exception:
                        pass
                if _c is not None:
                    try:
                        await asyncio.wait_for(_c.close(), timeout=5.0)
                    except Exception:
                        pass
                try:
                    await self._release_context_slot(crashed=_cr, generation=_g)
                except Exception:
                    if _g == self._generation:
                        self._active_contexts = max(0, self._active_contexts - 1)

            try:
                cur_task = asyncio.current_task()
                if cur_task is not None and hasattr(cur_task, "cancelling") and cur_task.cancelling():
                    _track_bg_task(_safe_teardown())
                else:
                    await _safe_teardown()
            except Exception:
                if gen == self._generation:
                    self._active_contexts = max(0, self._active_contexts - 1)

    async def close(self) -> None:
        cond = self._get_cond()
        async with cond:
            await self._close_browser_unlocked()
            if self._pw_cm is not None:
                try:
                    await asyncio.wait_for(self._pw_cm.__aexit__(None, None, None), timeout=5.0)
                except Exception:
                    pass
                self._pw_cm = None
                self._pw = None
            cond.notify_all()


_PLAYWRIGHT_POOLS: Dict[Any, PersistentPlaywrightPool] = {}


def _prune_dead_loop_keys(registry: Dict[Any, Any]) -> None:
    dead = []
    for k in list(registry.keys()):
        lp = k[0] if isinstance(k, tuple) else k
        if hasattr(lp, "is_closed"):
            try:
                if lp.is_closed():
                    dead.append(k)
            except Exception:
                pass
    for k in dead:
        registry.pop(k, None)


def _get_playwright_pool() -> PersistentPlaywrightPool:
    loop = asyncio.get_running_loop()
    _prune_dead_loop_keys(_PLAYWRIGHT_POOLS)
    pool = _PLAYWRIGHT_POOLS.get(loop)
    if pool is None:
        max_pages = max(10, int(os.getenv("PLAYWRIGHT_MAX_PAGES_PER_BROWSER", "100")))
        pool = PersistentPlaywrightPool(max_pages_per_browser=max_pages)
        _PLAYWRIGHT_POOLS[loop] = pool
    return pool


class PersistentCamoufoxPool:
    """
    Out-of-band persistent Camoufox browser pool per event loop.
    Isolates each URL in its own BrowserContext, gates admissions during recycle/high RAM
    so active slots drain cleanly to 0, checks browser.is_connected() instead of crash-killing
    Firefox on routine navigation timeouts, and enforces bounded close timeouts.
    """

    def __init__(
        self,
        max_pages_per_browser: int = 80,
        stealth: bool = False,
        block_images: Optional[bool] = None,
        launcher_fn: Optional[Callable[[], Any]] = None,
        drain_timeout: float = 60.0,
        context_timeout: float = 15.0,
    ):
        self.max_pages_per_browser = max(1, int(max_pages_per_browser))
        self.stealth = bool(stealth)
        self.block_images = (not self.stealth) if block_images is None else bool(block_images)
        self._launcher_fn = launcher_fn
        self._drain_timeout = max(0.05, float(drain_timeout))
        self._context_timeout = max(0.05, float(context_timeout))
        self._cm = None
        self._browser = None
        self._generation = 0
        self._pages_served = 0
        self._active_pages = 0
        self._recycle_pending = False
        self._cond: Optional[asyncio.Condition] = None

    def _get_cond(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def _close_browser_unlocked(self) -> None:
        cm = self._cm
        browser = self._browser
        self._cm = None
        self._browser = None
        self._generation += 1
        self._pages_served = 0
        self._recycle_pending = False
        if cm is not None:
            try:
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=5.0)
                return
            except Exception:
                pass
        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), timeout=5.0)
            except Exception:
                pass

    @staticmethod
    def _ram_exceeded() -> bool:
        try:
            import psutil
            return float(psutil.virtual_memory().percent) > 88.0
        except Exception:
            return False

    async def _ensure_browser(self):
        cond = self._get_cond()
        loop = asyncio.get_running_loop()
        async with cond:
            if self._browser is not None and self._ram_exceeded():
                self._recycle_pending = True
            if self._browser is not None and self._recycle_pending and self._active_pages > 0:
                deadline = loop.time() + self._drain_timeout
                while self._browser is not None and self._recycle_pending and self._active_pages > 0:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        logger.warning(
                            f"⚠️ [CamoufoxPool] Recycle drain timed out after {self._drain_timeout:.1f}s "
                            f"with {self._active_pages} active page(s); force-recycling browser."
                        )
                        await self._close_browser_unlocked()
                        self._active_pages = 0
                        cond.notify_all()
                        break
                    try:
                        await asyncio.wait_for(cond.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        logger.warning(
                            f"⚠️ [CamoufoxPool] Recycle drain timed out after {self._drain_timeout:.1f}s "
                            f"with {self._active_pages} active page(s); force-recycling browser."
                        )
                        await self._close_browser_unlocked()
                        self._active_pages = 0
                        cond.notify_all()
                        break
            if self._browser is not None:
                is_conn = True
                if hasattr(self._browser, "is_connected"):
                    try:
                        is_conn = bool(self._browser.is_connected())
                    except Exception:
                        is_conn = False
                if not is_conn and self._active_pages == 0:
                    await self._close_browser_unlocked()
                elif not is_conn:
                    self._recycle_pending = True
                    deadline = loop.time() + self._drain_timeout
                    while self._browser is not None and self._active_pages > 0:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            break
                        try:
                            await asyncio.wait_for(cond.wait(), timeout=remaining)
                        except asyncio.TimeoutError:
                            break
                    await self._close_browser_unlocked()
                    self._active_pages = 0
                    cond.notify_all()
                elif (self._recycle_pending or self._ram_exceeded()) and self._active_pages == 0:
                    await self._close_browser_unlocked()
            if self._browser is None:
                try:
                    if self._launcher_fn is not None:
                        self._browser = await asyncio.wait_for(self._launcher_fn(), timeout=30.0)
                    else:
                        from camoufox.async_api import AsyncCamoufox
                        self._cm = AsyncCamoufox(
                            headless=True,
                            humanize=self.stealth,
                            block_images=self.block_images,
                            i_know_what_im_doing=True,
                        )
                        self._browser = await asyncio.wait_for(self._cm.__aenter__(), timeout=30.0)
                except BaseException:
                    await self._close_browser_unlocked()
                    cond.notify_all()
                    raise
                self._generation += 1
                self._pages_served = 0
                self._recycle_pending = False
            self._active_pages += 1
            self._pages_served += 1
            if self._pages_served >= self.max_pages_per_browser:
                self._recycle_pending = True
            return self._browser, self._generation

    async def _release_page_slot(self, crashed: bool = False, generation: Optional[int] = None) -> None:
        cond = self._get_cond()
        async with cond:
            if generation is not None and generation != self._generation:
                return
            self._active_pages = max(0, self._active_pages - 1)
            if crashed or self._ram_exceeded():
                self._recycle_pending = True
            if self._recycle_pending and self._active_pages == 0:
                await self._close_browser_unlocked()
                cond.notify_all()
            elif self._active_pages == 0:
                cond.notify_all()

    @asynccontextmanager
    async def acquire_page(self):
        browser, gen = await self._ensure_browser()
        context = None
        page = None
        crashed = False
        try:
            try:
                if hasattr(browser, "new_context"):
                    context = await asyncio.wait_for(
                        browser.new_context(ignore_https_errors=True),
                        timeout=self._context_timeout,
                    )
                    page = await asyncio.wait_for(context.new_page(), timeout=self._context_timeout)
                else:
                    page = await asyncio.wait_for(browser.new_page(), timeout=self._context_timeout)
            except asyncio.TimeoutError:
                crashed = True
                raise
            yield page
        except Exception:
            if not crashed and hasattr(browser, "is_connected"):
                try:
                    crashed = not browser.is_connected()
                except Exception:
                    crashed = True
            raise
        finally:
            async def _safe_camoufox_teardown(_p=page, _c=context, _cr=crashed, _g=gen):
                if _p is not None:
                    try:
                        await asyncio.wait_for(_p.close(), timeout=5.0)
                    except Exception:
                        pass
                if _c is not None:
                    try:
                        await asyncio.wait_for(_c.close(), timeout=5.0)
                    except Exception:
                        pass
                try:
                    await self._release_page_slot(crashed=_cr, generation=_g)
                except Exception:
                    if _g == self._generation:
                        self._active_pages = max(0, self._active_pages - 1)

            try:
                cur_task = asyncio.current_task()
                if cur_task is not None and hasattr(cur_task, "cancelling") and cur_task.cancelling():
                    _track_bg_task(_safe_camoufox_teardown())
                else:
                    await _safe_camoufox_teardown()
            except Exception:
                if gen == self._generation:
                    self._active_pages = max(0, self._active_pages - 1)

    async def close(self) -> None:
        cond = self._get_cond()
        async with cond:
            await self._close_browser_unlocked()
            cond.notify_all()


from concurrent.futures import ThreadPoolExecutor

_CAMOUFOX_POOLS: Dict[Any, PersistentCamoufoxPool] = {}
_CURL_CFFI_SESSIONS: Dict[Any, Any] = {}
_DNS_EXECUTOR: Optional[ThreadPoolExecutor] = None
_SCRAPLING_EXECUTOR: Optional[ThreadPoolExecutor] = None
_MAX_LAST_HTML_CHARS = 524_288  # 512 KB RAM cap on retained raw HTML


def _get_dns_executor() -> ThreadPoolExecutor:
    global _DNS_EXECUTOR
    if _DNS_EXECUTOR is None:
        _DNS_EXECUTOR = ThreadPoolExecutor(max_workers=32, thread_name_prefix="wf-dns")
    return _DNS_EXECUTOR


def _get_scrapling_executor() -> ThreadPoolExecutor:
    global _SCRAPLING_EXECUTOR
    if _SCRAPLING_EXECUTOR is None:
        _SCRAPLING_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="wf-scrapling")
    return _SCRAPLING_EXECUTOR


def _get_curl_cffi_session() -> Any:
    if not CURL_CFFI_AVAILABLE or CurlCffiAsyncSession is None:
        return None
    loop = asyncio.get_running_loop()
    _prune_dead_loop_keys(_CURL_CFFI_SESSIONS)
    sess = _CURL_CFFI_SESSIONS.get(loop)
    if sess is None:
        try:
            sess = CurlCffiAsyncSession(impersonate="chrome", verify=False, max_clients=64)
        except TypeError:
            sess = CurlCffiAsyncSession(impersonate="chrome", verify=False)
        _CURL_CFFI_SESSIONS[loop] = sess
    return sess


def _get_camoufox_pool(stealth: bool = False) -> PersistentCamoufoxPool:
    loop = asyncio.get_running_loop()
    _prune_dead_loop_keys(_CAMOUFOX_POOLS)
    key = (loop, bool(stealth))
    pool = _CAMOUFOX_POOLS.get(key)
    if pool is None:
        max_pages = max(10, int(os.getenv("CAMOUFOX_MAX_PAGES_PER_BROWSER", "80")))
        pool = PersistentCamoufoxPool(
            max_pages_per_browser=max_pages,
            stealth=bool(stealth),
            block_images=(not bool(stealth)),
        )
        _CAMOUFOX_POOLS[key] = pool
    return pool


async def close_all_browser_pools() -> None:
    """Closes all Playwright, Camoufox, and pooled curl_cffi sessions for the current event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    pw_keys = [k for k in list(_PLAYWRIGHT_POOLS.keys()) if loop is None or k is loop]
    for k in pw_keys:
        pool = _PLAYWRIGHT_POOLS.pop(k, None)
        if pool is not None:
            try:
                await pool.close()
            except Exception:
                pass

    cf_keys = [k for k in list(_CAMOUFOX_POOLS.keys()) if loop is None or (isinstance(k, tuple) and k[0] is loop)]
    for k in cf_keys:
        pool = _CAMOUFOX_POOLS.pop(k, None)
        if pool is not None:
            try:
                await pool.close()
            except Exception:
                pass

    curl_keys = [k for k in list(_CURL_CFFI_SESSIONS.keys()) if loop is None or k is loop]
    for k in curl_keys:
        cs = _CURL_CFFI_SESSIONS.pop(k, None)
        if cs is not None:
            try:
                await cs.close()
            except Exception:
                pass

    if _BG_TEARDOWN_TASKS:
        pending = [t for t in list(_BG_TEARDOWN_TASKS) if not t.done()]
        if pending:
            try:
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=5.0)
            except Exception:
                pass


_HARD_DNS_ERRNOS = frozenset(
    e for e in (
        getattr(socket, "EAI_NONAME", None),
        getattr(socket, "EAI_NODATA", None),
        getattr(socket, "EAI_FAIL", None),
    )
    if e is not None
)


async def async_dns_resolve_check(domain: str, timeout_sec: float = 4.0) -> bool:
    """
    Fast async DNS liveness pre-check.
    Returns False ONLY on confirmed hard NXDOMAIN / NODATA on BOTH apex and `www.` host.
    Returns True on success OR transient DNS timeout (fail-open so healthy slow domains
    are never falsely rejected).
    """
    raw = str(domain or "").strip().lower()
    if not raw:
        return False
    host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or ""
    host = host.strip().rstrip(".")
    if not host or "." not in host:
        return False

    alt_host = host[4:] if host.startswith("www.") else f"www.{host}"
    loop = asyncio.get_running_loop()
    use_loop_getaddrinfo = "getaddrinfo" in getattr(loop, "__dict__", {})

    async def _resolve_one(h: str) -> Optional[bool]:
        try:
            if use_loop_getaddrinfo:
                res = await asyncio.wait_for(
                    loop.getaddrinfo(h, 80, type=socket.SOCK_STREAM),
                    timeout=timeout_sec,
                )
            else:
                res = await asyncio.wait_for(
                    loop.run_in_executor(_get_dns_executor(), socket.getaddrinfo, h, 80, 0, socket.SOCK_STREAM),
                    timeout=timeout_sec,
                )
            return bool(res)
        except socket.gaierror as ge:
            if not _HARD_DNS_ERRNOS or ge.errno in _HARD_DNS_ERRNOS:
                return False
            # Transient lookup error (e.g. EAI_AGAIN) -> fail-open
            return True
        except asyncio.TimeoutError:
            return None
        except Exception:
            return True

    r1 = await _resolve_one(host)
    if r1 is True or r1 is None:
        return True
    # Retry alternate host (`www.` <-> apex) before declaring confirmed dead DNS
    r2 = await _resolve_one(alt_host)
    if r2 is True or r2 is None:
        return True
    return False


async def batch_dns_prefilter(
    domains: List[str],
    concurrency: int = 200,
    timeout_sec: float = 4.0,
) -> Dict[str, bool]:
    """
    Resolves a batch of domains concurrently via async DNS.
    Returns `{domain_lower: True (alive/uncertain) | False (confirmed NXDOMAIN)}`.
    """
    unique = list(dict.fromkeys(str(d or "").strip().lower() for d in (domains or []) if str(d or "").strip()))
    if not unique:
        return {}
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    results: Dict[str, bool] = {}

    async def _check(dom: str) -> None:
        async with sem:
            results[dom] = await async_dns_resolve_check(dom, timeout_sec=timeout_sec)

    await asyncio.gather(*(_check(d) for d in unique), return_exceptions=True)
    return results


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
    md_links = re.findall(r"\[[^\[\]\n]{0,300}\]\(([^)\s\n]{1,1000})\)", markdown)
    bare_links = re.findall(r"https?://[^\s\)\]>\"']{1,1000}", markdown)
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
        soup = BeautifulSoup(html, _BS4_PARSER)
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
_CAMOUFOX_INSTALLED_CACHE: Optional[bool] = None

_PLAYWRIGHT_DISABLED_RUNTIME = False
_PLAYWRIGHT_DISABLE_LOGGED = False


def _is_camoufox_binary_installed() -> bool:
    """
    Returns True only if the Camoufox/Camoucat browser binary is already extracted locally.
    Result is cached after first check to avoid repeated filesystem stats on the event loop.
    """
    global _CAMOUFOX_INSTALLED_CACHE
    if os.getenv("DISABLE_CAMOUFOX", "false").strip().lower() in ("true", "1", "yes"):
        return False
    if _CAMOUFOX_INSTALLED_CACHE is not None:
        return _CAMOUFOX_INSTALLED_CACHE
    try:
        from camoufox import pkgman
        if hasattr(pkgman, "camoufox_path"):
            p = pkgman.camoufox_path(download_if_missing=False)
            _CAMOUFOX_INSTALLED_CACHE = bool(p and os.path.exists(str(p)))
            return _CAMOUFOX_INSTALLED_CACHE
        if hasattr(pkgman, "installed_verstr"):
            _CAMOUFOX_INSTALLED_CACHE = bool(pkgman.installed_verstr())
            return _CAMOUFOX_INSTALLED_CACHE
    except Exception:
        _CAMOUFOX_INSTALLED_CACHE = False
        return False
    _CAMOUFOX_INSTALLED_CACHE = False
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


def _disable_playwright_for_runtime(reason: str) -> None:
    global _PLAYWRIGHT_DISABLED_RUNTIME, _PLAYWRIGHT_DISABLE_LOGGED
    _PLAYWRIGHT_DISABLED_RUNTIME = True
    if not _PLAYWRIGHT_DISABLE_LOGGED:
        _PLAYWRIGHT_DISABLE_LOGGED = True
        logger.warning(f"Disabling Playwright Chromium for this process ({reason}); relying on Camoufox/HTTP.")


def _should_trip_playwright_circuit(exc: Exception) -> bool:
    s = str(exc or "").lower()
    return any(
        sig in s
        for sig in (
            "executable doesn't exist",
            "executable does not exist",
            "playwright install",
            "error while loading shared libraries",
            "cannot open shared object file",
            "errno 122",
            "disk quota exceeded",
            "failed to launch",
            "browsertype.launch",
            "no such file or directory",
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
        self._parsed_cache: Dict[Tuple[str, int, str], Tuple[str, List[str]]] = {}

    def _cache_parsed(self, url: str, html: str, text: str, links: List[str]) -> None:
        key = (url, len(html), html[:128])
        if len(self._parsed_cache) >= 32:
            self._parsed_cache.clear()
        self._parsed_cache[key] = (text, links)

    async def _get_or_parse_html(self, html: str, url: str) -> Tuple[str, List[str]]:
        key = (url, len(html), html[:128])
        cached = self._parsed_cache.pop(key, None)
        if cached is not None:
            return cached
        return await asyncio.to_thread(clean_html_to_text, html, url)

    @staticmethod
    def _root_host(url_or_host: str) -> str:
        return _normalize_host(urlparse(url_or_host if "://" in url_or_host else f"https://{url_or_host}").netloc)

    @staticmethod
    def _is_external_redirect(orig_url: str, final_url: str) -> bool:
        try:
            from common.website_classifier import extract_registrable_domain
            orig_reg = extract_registrable_domain(orig_url)
            final_reg = extract_registrable_domain(final_url)
            if orig_reg and final_reg:
                return orig_reg != final_reg
        except Exception:
            pass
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
    def _is_bot_challenge_or_js_shell(html: Optional[str], clean_text: str) -> bool:
        """
        Detects anti-bot interstitials ('One moment, please...', Cloudflare challenge)
        and bare JS-only SPA shells (< 400 chars visible text) that return false 200 OK
        at Tier 0/1 so fetch() escalates them to headless browser rendering.
        """
        txt_l = (clean_text or "").strip().lower()
        hl = (html or "").lower()
        if len(txt_l) < 700:
            challenge_markers = (
                "just a moment",
                "one moment, please",
                "checking your browser",
                "attention required! | cloudflare",
                "verify you are human",
                "enable javascript and cookies",
                "please enable cookies",
                "ddos protection by",
                "cf-browser-verification",
                "ray id:",
                "access denied",
                "bot protection",
                "sucuri website firewall",
            )
            if any(m in txt_l or m in hl for m in challenge_markers):
                return True
        if len(txt_l) < 400 and "<script" in hl:
            spa_markers = (
                'id="root"',
                "id='root'",
                'id="app"',
                "id='app'",
                'id="__next"',
                'id="__nuxt"',
                "enable javascript to run this app",
                "you need to enable javascript",
                "<noscript>",
            )
            if any(m in hl for m in spa_markers):
                return True
        return False

    @staticmethod
    def _parse_usable_html(html: Optional[str], url: str, reject_challenges: bool = True) -> Tuple[int, str, List[str]]:
        if WaterfallScraper._is_browser_or_proxy_error(html):
            return 0, "", []
        txt, links = clean_html_to_text(html or "", url)
        if reject_challenges and WaterfallScraper._is_bot_challenge_or_js_shell(html, txt):
            return 0, "", []
        return len(txt.strip()), txt, links

    @staticmethod
    def _usable_text_len(html: Optional[str], url: str, reject_challenges: bool = True) -> int:
        c_len, _, _ = WaterfallScraper._parse_usable_html(html, url, reject_challenges)
        return c_len

    async def _try_curl_cffi(
        self, url: str, timeout_sec: float = 12.0
    ) -> Tuple[Optional[str], str, Optional[Exception]]:
        """Tier 0A: Pooled Chrome TLS/HTTP2 impersonation via curl_cffi with bounded streaming reads."""
        csession = _get_curl_cffi_session()
        if csession is None:
            return None, "", None
        resp = None
        try:
            try:
                resp = await csession.get(
                    url,
                    headers=self.headers,
                    timeout=timeout_sec,
                    allow_redirects=True,
                    stream=True,
                )
            except TypeError:
                resp = await csession.get(
                    url,
                    headers=self.headers,
                    timeout=timeout_sec,
                    allow_redirects=True,
                )
            final_url = str(getattr(resp, "url", "") or url)
            self.last_final_url = final_url
            if self._is_external_redirect(url, final_url):
                return None, "REDIRECTING", None
            if getattr(resp, "status_code", 0) == 200:
                ctype = str((getattr(resp, "headers", None) or {}).get("content-type", "") or "").lower()
                if any(ctype.startswith(p) for p in _BINARY_CONTENT_PREFIXES):
                    return None, "", None
                if hasattr(resp, "aiter_content"):
                    chunks: List[bytes] = []
                    read_total = 0
                    async for chunk in resp.aiter_content(chunk_size=32768):
                        if not chunk:
                            continue
                        remaining = MAX_HTTP_BODY_BYTES - read_total
                        if remaining <= 0:
                            break
                        chunks.append(chunk[:remaining])
                        read_total += min(len(chunk), remaining)
                        if read_total >= MAX_HTTP_BODY_BYTES:
                            break
                    raw_bytes = b"".join(chunks)
                else:
                    raw_bytes = (getattr(resp, "content", b"") or b"")[:MAX_HTTP_BODY_BYTES]
                text = decode_html_bytes(raw_bytes, ctype) if raw_bytes else ""
                if text and text.strip():
                    return text, "HTTP_TLS", None
        except Exception as e:
            return None, "", e
        finally:
            if resp is not None:
                aclose = getattr(resp, "aclose", None)
                close_fn = getattr(resp, "close", None)
                try:
                    if callable(aclose):
                        await aclose()
                    elif callable(close_fn):
                        close_fn()
                except Exception:
                    pass
        return None, "", None

    async def _try_http(
        self, session: Optional[aiohttp.ClientSession], url: str, timeout_sec: float = 12.0
    ) -> Tuple[Optional[str], str, Optional[Exception]]:
        """Tier 0: Fast async HTTP GET (curl_cffi Chrome TLS first, graceful aiohttp fallback)."""
        if CURL_CFFI_AVAILABLE:
            c_html, c_method, c_err = await self._try_curl_cffi(url, timeout_sec=timeout_sec)
            if c_method == "REDIRECTING":
                return None, "REDIRECTING", None
            if c_html and c_html.strip():
                return c_html, c_method, None
            if is_permanent_network_error(c_err):
                return None, "", c_err
            # If curl_cffi already timed out on a dead/blackholed host, don't burn another 12s in aiohttp
            if c_err is not None and ("timed out" in str(c_err).lower() or "timeout" in str(c_err).lower()):
                return None, "", c_err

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
                    return None, "REDIRECTING", None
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
        """Tier 1: Scrapling fetcher fallback (verify=False, bounded timeout & retries=1)."""
        if not SCRAPLING_AVAILABLE:
            return None, ""
        loop = asyncio.get_running_loop()
        try:
            def _sync_fetch():
                try:
                    resp = Fetcher.get(url, verify=False, timeout=timeout_sec, retries=1)
                except TypeError:
                    resp = Fetcher().get(url)
                final_u = str(getattr(resp, "url", "") or "")
                if final_u and self._is_external_redirect(url, final_u):
                    self.last_final_url = final_u
                    return None, "REDIRECTING"
                status_c = getattr(resp, "status", 200)
                if status_c and int(status_c) >= 400:
                    return None, ""
                raw_txt = getattr(resp, "text", None)
                if isinstance(raw_txt, str) and len(raw_txt) > MAX_HTTP_BODY_BYTES:
                    raw_txt = raw_txt[:MAX_HTTP_BODY_BYTES]
                return raw_txt, "Scrapling"

            html, meth = await asyncio.wait_for(
                loop.run_in_executor(_get_scrapling_executor(), _sync_fetch), timeout=timeout_sec + 2.0
            )
            if meth == "REDIRECTING":
                return None, "REDIRECTING"
            if html and html.strip():
                return html, "Scrapling"
        except Exception:
            pass
        return None, ""

    async def _try_camoufox(self, url: str, timeout_sec: float = 18.0) -> Tuple[Optional[str], str]:
        """Tier 3: Camoufox basic headless browser via out-of-band persistent pool."""
        if not CAMOUFOX_AVAILABLE or _CAMOUFOX_DISABLED_RUNTIME:
            return None, ""
        if not _is_camoufox_binary_installed():
            _disable_camoufox_for_runtime("browser binary not pre-installed")
            return None, ""
        try:
            async with _get_camoufox_semaphore():
                async def _run_cf():
                    pool = _get_camoufox_pool(stealth=False)
                    async with pool.acquire_page() as page:
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        if self._is_external_redirect(url, page.url):
                            self.last_final_url = page.url
                            return None, "REDIRECTING"
                        content = await asyncio.wait_for(page.content(), timeout=10.0)
                        if content and content.strip():
                            return content, "Camoufox Basic"
                    return None, ""
                return await asyncio.wait_for(_run_cf(), timeout=max(45.0, timeout_sec + 25.0))
        except Exception as exc:
            if _should_trip_camoufox_circuit(exc):
                _disable_camoufox_for_runtime(str(exc)[:120])
        return None, ""

    async def _try_camoufox_stealth(self, url: str, timeout_sec: float = 22.0) -> Tuple[Optional[str], str]:
        """Tier 4: Camoufox full stealth browser via persistent pool (block_images=False for WAF evasion)."""
        if not CAMOUFOX_AVAILABLE or _CAMOUFOX_DISABLED_RUNTIME:
            return None, ""
        if not _is_camoufox_binary_installed():
            _disable_camoufox_for_runtime("browser binary not pre-installed")
            return None, ""
        try:
            async with _get_camoufox_semaphore():
                async def _run_cf_stealth():
                    # Stealth pool uses humanize=True and block_images=False so WAF image-load checks pass
                    pool = _get_camoufox_pool(stealth=True)
                    async with pool.acquire_page() as page:
                        await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
                        await page.wait_for_timeout(1200)
                        if self._is_external_redirect(url, page.url):
                            self.last_final_url = page.url
                            return None, "REDIRECTING"
                        content = await asyncio.wait_for(page.content(), timeout=10.0)
                        if content and len(content.strip()) > 50:
                            return content, "Camoufox Full Stealth"
                    return None, ""
                return await asyncio.wait_for(_run_cf_stealth(), timeout=max(45.0, timeout_sec + 25.0))
        except Exception as exc:
            if _should_trip_camoufox_circuit(exc):
                _disable_camoufox_for_runtime(str(exc)[:120])
        return None, ""

    async def _try_playwright(self, url: str, timeout_sec: float = 18.0) -> Tuple[Optional[str], str]:
        """Tier 4: Headless Playwright Chromium fallback using persistent browser pool & lightweight text polling."""
        if not PLAYWRIGHT_AVAILABLE or _PLAYWRIGHT_DISABLED_RUNTIME:
            return None, ""
        try:
            async with _get_playwright_semaphore():
                async def _run_pw():
                    pool = _get_playwright_pool()
                    async with pool.acquire_page(user_agent=self.headers["User-Agent"], block_resources=True) as page:
                        resp = await page.goto(
                            url,
                            wait_until="domcontentloaded",
                            timeout=int(timeout_sec * 1000),
                        )
                        for step in range(7):
                            if step > 0:
                                await page.wait_for_timeout(600)
                            if self._is_external_redirect(url, page.url):
                                self.last_final_url = page.url
                                return None, "REDIRECTING"
                            try:
                                vis_txt = await page.evaluate(
                                    "() => (document.body && document.body.innerText ? document.body.innerText.trim().slice(0, 1500) : '')"
                                )
                            except Exception:
                                vis_txt = ""
                            vis_len = len(vis_txt) if isinstance(vis_txt, str) else 0
                            if vis_len >= 120:
                                candidate = await asyncio.wait_for(page.content(), timeout=10.0)
                                if not self._is_browser_or_proxy_error(candidate) and not self._is_bot_challenge_or_js_shell(candidate, vis_txt):
                                    return candidate, "Playwright"
                        if self._is_external_redirect(url, page.url):
                            self.last_final_url = page.url
                            return None, "REDIRECTING"
                        content = await asyncio.wait_for(page.content(), timeout=10.0)
                        if self._is_browser_or_proxy_error(content):
                            return None, ""
                        if resp is not None and resp.status >= 500:
                            usable = await asyncio.to_thread(self._usable_text_len, content, url)
                            if usable < 250:
                                return None, ""
                        if content and content.strip():
                            return content, "Playwright"
                    return None, ""
                return await asyncio.wait_for(_run_pw(), timeout=max(45.0, timeout_sec + 25.0))
        except Exception as exc:
            if _should_trip_playwright_circuit(exc):
                _disable_playwright_for_runtime(str(exc)[:140])
        return None, ""

    async def fetch(
        self,
        session: Optional[aiohttp.ClientSession],
        url: str,
        min_clean_chars: int = 100,
        http_only: bool = False,
    ) -> Tuple[Optional[str], str]:
        """Progressively try all tiers (HTTP/curl_cffi -> Scrapling -> Playwright Pool -> Camoufox Pool) until valid HTML."""
        best_html: Optional[str] = None
        best_method: str = ""
        best_len: int = 0

        async def _consider(candidate_html: Optional[str], candidate_method: str, reject_challenges: bool = True) -> bool:
            nonlocal best_html, best_method, best_len
            if not candidate_html or self._is_browser_or_proxy_error(candidate_html):
                return False
            c_len, parsed_txt, parsed_links = await asyncio.to_thread(
                self._parse_usable_html, candidate_html, url, reject_challenges
            )
            if c_len <= 0:
                return False
            if best_html is None or c_len > best_len:
                best_html = candidate_html
                best_method = candidate_method
                best_len = c_len
                self._cache_parsed(url, candidate_html, parsed_txt, parsed_links)
            return c_len >= min_clean_chars

        # Tier 0: Fast Async HTTP (curl_cffi Chrome TLS -> aiohttp)
        html, method, err = await self._try_http(session, url)
        if str(method or "").upper() == "REDIRECTING":
            return None, "REDIRECTING"
        if await _consider(html, method, reject_challenges=True):
            return best_html, best_method

        if is_permanent_network_error(err) and best_html is None:
            return None, "FAILED_DNS"

        # Tier 1: Scrapling HTTP impersonation (skip duplicate curl_cffi timeout when curl_cffi already timed out at Tier 0)
        tier0_timed_out = bool(CURL_CFFI_AVAILABLE and err is not None and ("timed out" in str(err).lower() or "timeout" in str(err).lower()))
        if not tier0_timed_out:
            html, method = await self._try_scrapling(url)
            if str(method or "").upper() == "REDIRECTING":
                return None, "REDIRECTING"
            if await _consider(html, method, reject_challenges=True):
                return best_html, best_method

        if http_only:
            return (best_html, best_method) if best_html else (None, "FAILED")

        # Tier 2: Persistent Playwright Chromium Pool (fast JS/SPA render)
        html, method = await self._try_playwright(url)
        if str(method or "").upper() == "REDIRECTING":
            return None, "REDIRECTING"
        if await _consider(html, method, reject_challenges=True):
            return best_html, best_method

        # Tier 3: Persistent Camoufox Basic Pool
        html, method = await self._try_camoufox(url)
        if str(method or "").upper() == "REDIRECTING":
            return None, "REDIRECTING"
        if await _consider(html, method, reject_challenges=True):
            return best_html, best_method

        # Tier 4: Persistent Camoufox Full Stealth Pool (images enabled for WAF bypass)
        html, method = await self._try_camoufox_stealth(url)
        if str(method or "").upper() == "REDIRECTING":
            return None, "REDIRECTING"
        if await _consider(html, method, reject_challenges=False):
            return best_html, best_method

        if best_html:
            return best_html, best_method
        return None, "FAILED"

    def _cache_parsed(self, url: str, html: str, text: str, links: List[str]) -> None:
        if not hasattr(self, "_parsed_cache"):
            self._parsed_cache: Dict[Tuple[str, int, str], Tuple[str, List[str]]] = {}
        key = (url, len(html), html[:128])
        if len(self._parsed_cache) >= 32:
            self._parsed_cache.clear()
        self._parsed_cache[key] = (text, links)

    async def _get_or_parse_html(self, html: str, url: str) -> Tuple[str, List[str]]:
        if not hasattr(self, "_parsed_cache"):
            self._parsed_cache = {}
        key = (url, len(html), html[:128])
        cached = self._parsed_cache.pop(key, None)
        if cached is not None:
            return cached
        return await asyncio.to_thread(clean_html_to_text, html, url)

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
        self.last_pages_scraped = 0
        domain_clean = domain.strip().lower()
        if not domain_clean.startswith("http://") and not domain_clean.startswith("https://"):
            start_url = f"https://{domain_clean}"
        else:
            start_url = domain_clean

        # Attempt primary HTTPS URL (escalate past <400-char JS shells on homepage)
        html, method = await self.fetch(session, start_url, min_clean_chars=400)

        if str(method or "").upper() in ("FAILED_DNS", "REDIRECTING"):
            logger.info(f"Fast-failing domain {domain_clean} ({method}).")
            return "", str(method).upper()

        # Fallback to HTTP if HTTPS failed completely (and not a permanent DNS error).
        # Use http_only=True so dead/blackholed hosts do NOT burn a second 70s full browser waterfall (140s -> 12-75s).
        if not html and start_url.startswith("https://"):
            http_fallback = "http://" + start_url[8:]
            html, method = await self.fetch(session, http_fallback, min_clean_chars=400, http_only=True)
            if str(method or "").upper() in ("FAILED_DNS", "REDIRECTING"):
                return "", str(method).upper()
            if html:
                start_url = http_fallback

        if not html:
            return "", "FAILED"

        main_text, inner_links = await self._get_or_parse_html(html, start_url)
        html_sections: List[str] = [html[:_MAX_LAST_HTML_CHARS]]
        html_total_len = len(html_sections[0])

        # Check for parked domain
        if is_parked_domain(html, main_text):
            logger.info(f"Domain {domain_clean} identified as parked domain.")
            return "", "PARKED_DOMAIN"

        sections: List[str] = []
        if main_text:
            sections.append(f"--- PAGE: {start_url} ---\n{main_text}")

        if scrape_subpages and inner_links and max_subpages > 0 and len(main_text) < self.max_chars:
            sub_urls = select_priority_internal_urls(inner_links, start_url, max_pages=max_subpages)
            if sub_urls:
                sem = asyncio.Semaphore(3)
                # Fast HTTP/Scrapling-only subpage mode when homepage succeeded via HTTP (avoids 18x browser boots)
                sub_http_only = str(method or "").upper() in ("HTTP", "HTTP_TLS", "SCRAPLING")
                collected_chars = len(main_text)
                seen_texts = {main_text[:200]} if main_text else set()
                stop_subpages = asyncio.Event()

                async def _fetch_sub(u: str) -> Tuple[str, str, str]:
                    nonlocal collected_chars
                    if stop_subpages.is_set() or collected_chars >= self.max_chars:
                        return u, "", ""
                    async with sem:
                        if stop_subpages.is_set() or collected_chars >= self.max_chars:
                            return u, "", ""
                        try:
                            sub_html, _ = await asyncio.wait_for(
                                self.fetch(session, u, min_clean_chars=100, http_only=sub_http_only),
                                timeout=15.0,
                            )
                        except asyncio.TimeoutError:
                            return u, "", ""
                        if not sub_html:
                            return u, "", ""
                        sub_text, _ = await self._get_or_parse_html(sub_html, u)
                        if sub_text and len(sub_text) >= 40:
                            collected_chars += len(sub_text)
                            if collected_chars >= self.max_chars:
                                stop_subpages.set()
                        return u, sub_text, sub_html

                sub_results = await asyncio.gather(*[_fetch_sub(u) for u in sub_urls], return_exceptions=True)
                cur_len = len(main_text)
                for res in sub_results:
                    if cur_len >= self.max_chars:
                        break
                    if isinstance(res, tuple):
                        sub_u, sub_t, sub_h = res
                        if sub_t and len(sub_t) >= 40 and sub_t[:200] not in seen_texts:
                            seen_texts.add(sub_t[:200])
                            sections.append(f"--- PAGE: {sub_u} ---\n{sub_t}")
                            cur_len += len(sub_t)
                            if sub_h and html_total_len < _MAX_LAST_HTML_CHARS:
                                rem = _MAX_LAST_HTML_CHARS - html_total_len
                                html_sections.append(sub_h[:rem])
                                html_total_len += min(len(sub_h), rem)

        self.last_html = ("\n".join(html_sections))[:_MAX_LAST_HTML_CHARS]
        self.last_pages_scraped = len(sections) if sections else (1 if main_text else 0)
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
          - Classifies REDIRECTING, PARKED, FAILED_DNS (`status="NOT_WORKING", dns_failed=True`),
            or live-DNS probe miss (`status="PROBE_FAILED", dns_failed=False`) before TC submission.
          - For WORKING domains, discovers up to `max_internal_pages` (default 18) prioritized
            internal URLs alongside the homepage so each page is submitted individually to TC.
        """
        domain_clean = str(domain or "").strip().lower()
        if not domain_clean:
            return {"status": "NOT_WORKING", "dns_failed": True, "final_url": "", "primary_domain": "", "urls": [], "error_reason": "Empty domain"}

        start_url = domain_clean if domain_clean.startswith(("http://", "https://")) else f"https://{domain_clean}"
        self.last_final_url = ""
        # Keep pre-TC probe fast (HTTP/Scrapling only) so TC submission doesn't waste 4 browser tiers before TC runs
        html, method = await self.fetch(session, start_url, min_clean_chars=100, http_only=True)

        if str(method or "").upper() == "REDIRECTING":
            final_url = getattr(self, "last_final_url", "") or ""
            dest_host = self._root_host(final_url)
            return {
                "status": "REDIRECTING",
                "dns_failed": False,
                "final_url": final_url or dest_host,
                "primary_domain": dest_host,
                "urls": [],
                "error_reason": f"External redirect to {dest_host or final_url}",
            }

        if method == "FAILED_DNS":
            return {
                "status": "NOT_WORKING",
                "dns_failed": True,
                "final_url": "",
                "primary_domain": "",
                "urls": [],
                "error_reason": "Website not working (DNS resolution failed)",
            }

        if not html and start_url.startswith("https://"):
            http_fallback = "http://" + start_url[8:]
            self.last_final_url = ""
            html, method = await self.fetch(session, http_fallback, min_clean_chars=100, http_only=True)
            if str(method or "").upper() == "REDIRECTING":
                final_url = getattr(self, "last_final_url", "") or ""
                dest_host = self._root_host(final_url)
                return {
                    "status": "REDIRECTING",
                    "dns_failed": False,
                    "final_url": final_url or dest_host,
                    "primary_domain": dest_host,
                    "urls": [],
                    "error_reason": f"External redirect to {dest_host or final_url}",
                }
            if method == "FAILED_DNS":
                return {
                    "status": "NOT_WORKING",
                    "dns_failed": True,
                    "final_url": "",
                    "primary_domain": "",
                    "urls": [],
                    "error_reason": "Website not working (DNS resolution failed)",
                }
            if html:
                start_url = http_fallback

        if not html:
            # DNS is alive, local HTTP probe was blocked/timed-out (e.g. WAF/403) -> escalate to Tech Crawler!
            return {
                "status": "PROBE_FAILED",
                "dns_failed": False,
                "final_url": getattr(self, "last_final_url", "") or start_url,
                "primary_domain": self._root_host(start_url),
                "urls": [start_url],
                "error_reason": "Local HTTP probe blocked/empty; escalating to Tech Crawler",
            }

        main_text, inner_links = await self._get_or_parse_html(html, start_url)
        if is_parked_domain(html, main_text):
            return {
                "status": "PARKED",
                "dns_failed": False,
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
            "dns_failed": False,
            "final_url": getattr(self, "last_final_url", "") or start_url,
            "primary_domain": self._root_host(start_url),
            "urls": urls,
            "home_html": html,
            "home_text": main_text,
            "error_reason": "",
        }

    async def scrape_urls(
        self,
        session: Optional[aiohttp.ClientSession],
        urls: List[str],
        max_concurrency: int = 3,
        http_only: bool = True,
        per_url_timeout: float = 15.0,
    ) -> Tuple[str, str, str]:
        """
        Scrapes a specific list of URLs (e.g. internal sub-pages after a homepage-only TC job
        or Tech Crawler failed subpages) using the progressive waterfall model.
        Defaults to fast `http_only=True` (`curl_cffi` -> `aiohttp` -> `Scrapling`) with a
        per-URL timeout and early `max_chars` break so up to 18 sub-pages complete in ~2-4s
        without spawning browsers per sub-page.
        Returns (merged_sections_text, merged_html, method_summary).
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
        timeout_val = max(1.0, float(per_url_timeout or 15.0))
        collected_chars = 0
        stop_ev = asyncio.Event()

        async def _fetch_one(target_url: str) -> Tuple[str, str, str, str]:
            nonlocal collected_chars
            if stop_ev.is_set() or collected_chars >= self.max_chars:
                return target_url, "", "", "SKIPPED_CAP"
            async with sem:
                if stop_ev.is_set() or collected_chars >= self.max_chars:
                    return target_url, "", "", "SKIPPED_CAP"
                try:
                    html, method = await asyncio.wait_for(
                        self.fetch(session, target_url, http_only=http_only),
                        timeout=timeout_val,
                    )
                except asyncio.TimeoutError:
                    logger.debug(f"Waterfall scrape_urls timeout ({timeout_val:.1f}s) for {target_url}")
                    return target_url, "", "", "TIMEOUT"
                except Exception as exc:
                    logger.debug(f"Waterfall scrape_urls error for {target_url}: {exc}")
                    return target_url, "", "", "FAILED"
                if not html or str(method or "").upper() in ("FAILED_DNS", "REDIRECTING", "FAILED"):
                    return target_url, "", "", method or "FAILED"
                text, _ = await self._get_or_parse_html(html, target_url)
                if not text or len(text.strip()) < 40 or is_parked_domain(html, text):
                    return target_url, "", "", method or "EMPTY"
                collected_chars += len(text.strip())
                if collected_chars >= self.max_chars:
                    stop_ev.set()
                return target_url, text.strip(), html, method or "HTTP"

        results = await asyncio.gather(*[_fetch_one(u) for u in clean_urls], return_exceptions=True)

        sections: List[str] = []
        html_sections: List[str] = []
        html_len = 0
        seen_prefixes = set()
        methods: List[str] = []
        recovered = 0
        cur_len = 0

        for res in results:
            if not isinstance(res, tuple):
                continue
            if cur_len >= self.max_chars:
                break
            u, txt, raw_h, meth = res
            if txt and len(txt) >= 40 and txt[:200] not in seen_prefixes:
                seen_prefixes.add(txt[:200])
                sec = f"--- PAGE: {u} ---\n{txt}"
                sections.append(sec)
                cur_len += len(sec) + 2
                if raw_h and html_len < _MAX_LAST_HTML_CHARS:
                    rem = _MAX_LAST_HTML_CHARS - html_len
                    html_sections.append(raw_h[:rem])
                    html_len += min(len(raw_h), rem)
                if meth:
                    methods.append(meth)
                recovered += 1

        self.last_html = ("\n".join(html_sections))[:_MAX_LAST_HTML_CHARS]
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
