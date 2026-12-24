import os
import time
import logging
import asyncio
import weakref
from typing import Any, Dict, List, Optional, Union, Tuple
import aiohttp

logger = logging.getLogger(__name__)
_MODULE_API_SEMS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[int, asyncio.Semaphore]]" = weakref.WeakKeyDictionary()
_MAX_S3_BODY_BYTES = 3 * 1024 * 1024  # 3 MB cap per S3 HTML/Markdown object

def is_valid_s3_url(s3_url: Optional[str]) -> bool:
    """
    Checks if a URL has a valid S3 format before requesting signed URLs from Tracxn API.
    Prevents HTTP 400 'Invalid S3 URL format' errors on malformed links, timestamps, or domain URLs.
    """
    if not s3_url or not isinstance(s3_url, str):
        return False
    s = s3_url.strip().lower()
    return "s3.amazonaws.com" in s or s.startswith("s3://") or ".s3." in s or "s3-" in s


def extract_tc_error_details(track_data: Dict[str, Any]) -> Tuple[str, str]:
    """
    Extracts (error_code, error_reason) from a Tracxn Tech Crawler track response.
    Returns ("", "") if the crawl succeeded with non-empty markdown.
    If status is FAILED or SUCCESS with no markdown / HTTP error, extracts
    pageHttpStatus / error code into error_code, and error reason / signals into error_reason.
    """
    if not isinstance(track_data, dict):
        return ("", "")

    status = str(track_data.get("status") or "").strip().upper()
    output = track_data.get("output") or {}
    markdown = str(output.get("markdown") or "").strip()
    page_http_status = str(output.get("pageHttpStatus") or "").strip()

    # If SUCCESS and valid markdown is present and HTTP is not an error, not an error
    if status == "SUCCESS" and markdown and (not page_http_status or page_http_status in ("200", "201", "204", "0")):
        return ("", "")

    # If still PROCESSING, not yet a terminal error
    if status == "PROCESSING":
        return ("", "")

    error_obj = output.get("error") or {}
    error_code = str(error_obj.get("code") or output.get("pageHttpStatus") or "").strip()

    # Extract error reason from error object or signals
    reason = error_obj.get("reason")
    if not reason:
        signals = output.get("signals")
        if isinstance(signals, list):
            reason = ", ".join(str(s) for s in signals if s)
        elif signals:
            reason = str(signals)
        else:
            reason = track_data.get("error_reason") or ""

    error_reason = str(reason or "").strip()

    # Fallback error code if status is FAILED but no specific code
    if not error_code and status == "FAILED":
        error_code = "FAILED"

    return (error_code, error_reason)


class TechCrawlerClient:
    """
    Asynchronous client for Tracxn Tech Crawler / URL rendering backend.
    Includes token rotation and 15-minute polling cadence for up to 3 hours.
    """

    GENERATE_URL = "https://platform.tracxn.com/utils/web-scraper/fetch/url/bu-daily"
    TRACK_URL = "https://platform.tracxn.com/utils/web-scraper/fetch/url/track"
    S3_SIGN_URL = "https://platform.tracxn.com/utils/s3/signed-url"

    POLL_INTERVAL_SEC: int = 900          # 15 minutes
    MAX_POLL_DURATION_SEC: int = 10800    # 3 hours
    MAX_POLL_CHECKS: int = 12             # 3 hours / 15 minutes = 12 checks

    def __init__(self, token: Optional[str] = None, token_rotator: Optional[Any] = None):
        self.static_token = token
        self.token_rotator = token_rotator

    def _get_api_semaphore(self) -> asyncio.Semaphore:
        """
        Shared module-level per-(event-loop, token_rotator) concurrency guard for Tracxn Tech Crawler calls.
        Acquired strictly around HTTP calls (never while waiting on token rate-limiter or backoff sleeps).
        """
        rot_id = id(self.token_rotator) if self.token_rotator is not None else 0
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            tok_cnt = len(getattr(self.token_rotator, "tokens", []) or []) if self.token_rotator is not None else 2
            default_lim = max(4, min(8, max(1, tok_cnt) * 2))
            return asyncio.Semaphore(max(1, int(os.getenv("TC_API_MAX_CONCURRENCY", str(default_lim)))))
        by_rot = _MODULE_API_SEMS.get(loop)
        if by_rot is None:
            by_rot = {}
            _MODULE_API_SEMS[loop] = by_rot
        sem = by_rot.get(rot_id)
        if sem is None:
            tok_cnt = len(getattr(self.token_rotator, "tokens", []) or []) if self.token_rotator is not None else 2
            default_lim = max(4, min(8, max(1, tok_cnt) * 2))
            limit = max(1, int(os.getenv("TC_API_MAX_CONCURRENCY", str(default_lim))))
            sem = asyncio.Semaphore(limit)
            by_rot[rot_id] = sem
        return sem

    def get_token(self) -> str:
        if self.token_rotator is not None:
            return self.token_rotator.get_next_token()
        return self.static_token or os.getenv("TRACXN_API_TOKEN", "")

    def _handle_token_error(self, token: str, status_code: int) -> None:
        if self.token_rotator is not None:
            if hasattr(self.token_rotator, "handle_http_error"):
                self.token_rotator.handle_http_error(token, status_code)
            else:
                penalty = 60.0 if status_code == 429 else 30.0
                if hasattr(self.token_rotator, "mark_rate_limited"):
                    self.token_rotator.mark_rate_limited(token, penalty_sec=penalty)

    async def _acquire_token(self) -> str:
        if self.token_rotator is not None and hasattr(self.token_rotator, "acquire"):
            return await self.token_rotator.acquire()
        return self.get_token()

    def _headers(self, token: Optional[str] = None) -> Dict[str, str]:
        tok = token or self.get_token()
        return {
            "Content-Type": "application/json",
            "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Web Scraper Utility | Discovery Engine 5",
            "accessToken": tok,
        }

    async def generate_job_id(
        self,
        session: aiohttp.ClientSession,
        url: str,
        mode: str = "render",
        html_output: bool = True,
        markdown_output: bool = True,
    ) -> Optional[str]:
        if not url:
            return None

        clean_url = url.strip()
        if not clean_url.startswith("http://") and not clean_url.startswith("https://"):
            clean_url = f"https://{clean_url}"

        payload = {
            "url": clean_url,
            "configuration": {
                "mode": mode,
                "output": {
                    "html": html_output,
                    "markdown": markdown_output,
                },
            },
        }

        max_attempts = max(3, len(getattr(self.token_rotator, "tokens", []))) if self.token_rotator else 3
        sem = self._get_api_semaphore()
        for attempt in range(max_attempts):
            tok = await self._acquire_token()
            if not tok:
                logger.warning(f"Tracxn token pool temporarily busy for generate_job_id on {clean_url}; skipping this attempt.")
                return None
            try:
                async with sem:
                    async with session.post(
                        self.GENERATE_URL,
                        json=payload,
                        headers=self._headers(tok),
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status in (200, 201, 202):
                            data = await resp.json()
                            job_id = data.get("jobId")
                            logger.info(f"Generated Tech Crawler Job ID for {clean_url}: {job_id}")
                            return job_id
                        elif resp.status in (401, 403, 429) and self.token_rotator is not None:
                            await resp.read()
                            self._handle_token_error(tok, resp.status)
                            logger.warning(
                                f"Tech Crawler generate token ...{tok[-6:]} returned status {resp.status}. "
                                f"Retrying with next active token (attempt {attempt+1}/{max_attempts})..."
                            )
                            continue
                        elif resp.status in (500, 502, 503, 504):
                            await resp.read()
                            if attempt < max_attempts - 1:
                                pass
                            else:
                                return None
                        else:
                            text = await resp.text()
                            logger.warning(f"Failed to generate Tech Crawler Job ID ({resp.status}): {text}")
                            return None
                if attempt < max_attempts - 1:
                    await asyncio.sleep(min(2.0, 0.5 * (attempt + 1)))
                    continue
            except Exception as e:
                logger.error(f"Error calling Tech Crawler generate API for {clean_url}: {e}")
                if attempt < max_attempts - 1:
                    await asyncio.sleep(min(2.0, 0.5 * (attempt + 1)))
                    continue
                return None
        return None

    async def track_job_id(
        self,
        session: aiohttp.ClientSession,
        job_id: str,
    ) -> Dict[str, Any]:
        result = {
            "status": "",
            "url": "",
            "final_url": "",
            "s3_html": "",
            "s3_markdown": "",
            "http_status": "",
            "signals": "",
            "error_code": "",
            "error_reason": "",
            "last_updated_at": "",
        }

        if not job_id:
            result["status"] = "FAILED"
            result["error_reason"] = "Empty job_id"
            return result

        payload = {"jobId": job_id}
        max_attempts = max(3, len(getattr(self.token_rotator, "tokens", []))) if self.token_rotator else 3
        sem = self._get_api_semaphore()

        for attempt in range(max_attempts):
            tok = await self._acquire_token()
            if not tok:
                # Transient local rate-limit saturation: NEVER mark the website permanently FAILED.
                logger.warning(
                    f"Tracxn token pool temporarily busy for track_job_id({job_id}); retaining PROCESSING."
                )
                result["status"] = "PROCESSING"
                result["error_reason"] = ""
                return result

            should_retry_5xx = False
            try:
                async with sem:
                    async with session.post(
                        self.TRACK_URL,
                        json=payload,
                        headers=self._headers(tok),
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            result["status"] = data.get("status", "")
                            result["last_updated_at"] = data.get("lastUpdatedAt", "")

                            output = data.get("output") or {}
                            inp = data.get("input") or {}
                            result["final_url"] = output.get("finalUrl", "")
                            result["url"] = str(
                                data.get("url")
                                or (inp.get("url") if isinstance(inp, dict) else "")
                                or output.get("url")
                                or result["final_url"]
                                or ""
                            ).strip()
                            result["s3_html"] = output.get("html", "")
                            result["s3_markdown"] = output.get("markdown", "")
                            result["http_status"] = str(output.get("pageHttpStatus", "") or "")
                            result["signals"] = str(output.get("signals", "") or "")

                            err_c, err_r = extract_tc_error_details(data)
                            result["error_code"] = err_c
                            result["error_reason"] = err_r
                            return result
                        elif resp.status in (401, 403, 429) and self.token_rotator is not None:
                            await resp.read()
                            self._handle_token_error(tok, resp.status)
                            logger.warning(
                                f"Track Job API token ...{tok[-6:]} returned status {resp.status}. "
                                f"Retrying with next active token (attempt {attempt+1}/{max_attempts})..."
                            )
                            continue
                        elif resp.status in (500, 502, 503, 504):
                            await resp.read()
                            logger.warning(
                                f"Transient Track Job API HTTP {resp.status} for {job_id} (attempt {attempt+1}/{max_attempts}); retaining PROCESSING."
                            )
                            if attempt < max_attempts - 1:
                                should_retry_5xx = True
                            else:
                                result["status"] = "PROCESSING"
                                result["error_reason"] = ""
                                return result
                        else:
                            text = await resp.text()
                            logger.warning(f"Track Job API returned status {resp.status} for {job_id}: {text}")
                            result["status"] = "FAILED"
                            result["error_code"] = str(resp.status)
                            result["error_reason"] = text
                            return result
                if should_retry_5xx:
                    await asyncio.sleep(1.0)
                    continue
            except Exception as e:
                logger.warning(f"Transient error querying Tech Crawler track API for {job_id} (attempt {attempt+1}/{max_attempts}): {e}")
                if attempt < max_attempts - 1:
                    await asyncio.sleep(1.0)
                    continue
                result["status"] = "PROCESSING"
                result["error_reason"] = ""
                return result
        logger.warning(f"Exhausted transient token retries for track_job_id({job_id}); retaining PROCESSING.")
        result["status"] = "PROCESSING"
        result["error_reason"] = ""
        return result

    async def check_job_status_with_cadence(
        self,
        session: aiohttp.ClientSession,
        job_id: str,
        created_timestamp: float,
        current_time: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Evaluates single or newline-separated multi-page job statuses respecting the
        15-minute / 3-hour timeout cadence.
        If still PROCESSING after 3 hours (10,800s), transitions to FAILED to trigger
        Waterfall Scraper fallback.
        """
        now = current_time if current_time is not None else time.time()
        elapsed_sec = now - created_timestamp

        job_ids = [j.strip() for j in str(job_id or "").splitlines() if j.strip()]
        if len(job_ids) > 1:
            results = await asyncio.gather(
                *(self.track_job_id(session, j) for j in job_ids),
                return_exceptions=True,
            )
            valid_res = [r for r in results if isinstance(r, dict)]
            statuses = [str(r.get("status") or "").strip().upper() for r in valid_res]
            any_processing = any(st == "PROCESSING" for st in statuses)
            any_success = any(st == "SUCCESS" for st in statuses)
            first_ok = next((r for r in valid_res if str(r.get("status") or "").strip().upper() == "SUCCESS"), None)
            base_res = dict(first_ok or (valid_res[0] if valid_res else {"job_id": job_id, "status": "FAILED"}))
            base_res["job_id"] = "\n".join(job_ids)
            if any_processing:
                if elapsed_sec >= self.MAX_POLL_DURATION_SEC:
                    logger.warning(
                        f"Multi-page Tech Crawler jobs ({len(job_ids)}) have been PROCESSING for >= 3 hours "
                        f"({elapsed_sec/3600:.1f}h). Switching to Waterfall Scraper fallback."
                    )
                    base_res["status"] = "SUCCESS" if any_success else "FAILED"
                    if not any_success:
                        base_res["error_code"] = "TIMEOUT_3HR"
                        base_res["error_reason"] = (
                            f"Job exceeded max duration of 3 hours ({elapsed_sec:.0f}s >= 10,800s). "
                            f"Switching to Waterfall Scraper."
                        )
                else:
                    base_res["status"] = "PROCESSING"
            else:
                base_res["status"] = "SUCCESS" if any_success else "FAILED"
            return base_res

        single_jid = job_ids[0] if job_ids else str(job_id or "").strip()
        track_res = await self.track_job_id(session, single_jid)
        status = track_res.get("status", "")

        if status == "PROCESSING" and elapsed_sec >= self.MAX_POLL_DURATION_SEC:
            logger.warning(
                f"Tech Crawler job {single_jid} has been PROCESSING for >= 3 hours "
                f"({elapsed_sec/3600:.1f}h). Switching to Waterfall Scraper fallback."
            )
            track_res["status"] = "FAILED"
            track_res["error_code"] = "TIMEOUT_3HR"
            track_res["error_reason"] = (
                f"Job exceeded max duration of 3 hours ({elapsed_sec:.0f}s >= 10,800s). "
                f"Switching to Waterfall Scraper."
            )

        return track_res

    async def get_signed_s3_url(
        self,
        session: aiohttp.ClientSession,
        s3_url: str,
        max_retries: int = 3,
    ) -> Optional[str]:
        if not s3_url or not is_valid_s3_url(s3_url):
            if s3_url:
                logger.info(f"Fast-skipping malformed S3 URL format: {str(s3_url)[:60]}")
            return None

        payload = {"url": s3_url}
        retries = max(max_retries, len(getattr(self.token_rotator, "tokens", []))) if self.token_rotator else max_retries
        sem = self._get_api_semaphore()
        for attempt in range(retries):
            tok = await self._acquire_token()
            if not tok:
                return None
            retry_sleep = 0.0
            try:
                async with sem:
                    async with session.post(
                        self.S3_SIGN_URL,
                        json=payload,
                        headers=self._headers(tok),
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            return data.get("url")
                        elif resp.status in (401, 403, 429):
                            text = await resp.text()
                            self._handle_token_error(tok, resp.status)
                            logger.warning(f"S3 signed URL generation attempt {attempt+1}/{retries} failed ({resp.status}): {text}")
                            if attempt < retries - 1:
                                retry_sleep = 0.1
                            else:
                                return None
                        elif resp.status in (500, 502, 503, 504):
                            await resp.read()
                            if attempt < retries - 1:
                                retry_sleep = 0.5 * (attempt + 1)
                            else:
                                return None
                        else:
                            text = await resp.text()
                            logger.warning(f"S3 signed URL generation failed ({resp.status}): {text}")
                            return None
                if retry_sleep > 0:
                    await asyncio.sleep(retry_sleep)
                    continue
            except Exception as e:
                logger.error(f"Error getting signed S3 URL for {s3_url} (attempt {attempt+1}): {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(0.5)
                    continue
                return None
        return None

    async def fetch_raw_markdown(
        self,
        session: aiohttp.ClientSession,
        signed_url: str,
        max_bytes: int = _MAX_S3_BODY_BYTES,
    ) -> Optional[str]:
        if not signed_url:
            return None

        for attempt in range(3):
            try:
                async with session.get(
                    signed_url,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    if resp.status == 200:
                        raw_b = await resp.content.read(max(1024, int(max_bytes)))
                        return raw_b.decode("utf-8", errors="replace") if raw_b else ""
                    elif resp.status in (403, 404):
                        await resp.read()
                        logger.warning(f"S3 returned status {resp.status} for signed URL")
                        return None
                    else:
                        await resp.read()
                        logger.warning(f"Failed to fetch markdown from signed S3 URL ({resp.status}), attempt {attempt+1}")
            except Exception as e:
                if attempt == 2:
                    logger.error(f"Error downloading raw markdown from {signed_url}: {e}")
                    return None
            await asyncio.sleep(0.5)
        return None

    async def crawl_subpages_and_merge(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        home_markdown: str,
        s3_html_url: Optional[str] = None,
        primary_job_id: Optional[str] = None,
        max_subpages: int = 10,
        poll_timeout_sec: float = 45.0,
    ) -> Tuple[str, str]:
        """
        Identifies prioritized internal URLs (Products, Services, About, Pricing,
        Solutions, Offerings, Features, Technology, Mission, Vision, Impact, Team,
        Contact, Privacy, T&C) from homepage HTML/markdown, submits them to Tech
        Crawler, and clubs all page markdowns together with the primary Job ID.
        """
        from common.website_classifier import discover_site_urls
        from common.waterfall_scraper import (
            extract_internal_urls_from_markdown,
        )

        home_html = ""
        if s3_html_url and is_valid_s3_url(s3_html_url):
            signed_html = await self.get_signed_s3_url(session, s3_html_url)
            if signed_html:
                home_html = await self.fetch_raw_markdown(session, signed_html) or ""

        discovered = await discover_site_urls(
            base_url, home_html=home_html, session=session, max_urls=max_subpages + 1
        )
        base_norm = base_url.rstrip("/").lower()
        candidate_urls = [u for u in discovered if u.rstrip("/").lower() != base_norm][:max_subpages]

        if not candidate_urls and home_markdown:
            candidate_urls = extract_internal_urls_from_markdown(
                home_markdown, base_url, max_pages=max_subpages
            )

        sections: List[str] = []
        if home_markdown and home_markdown.strip():
            sections.append(f"--- PAGE: {base_url} ---\n{home_markdown.strip()}")

        job_ids: List[str] = [primary_job_id.strip()] if primary_job_id and primary_job_id.strip() else []
        if not candidate_urls:
            return ("\n\n".join(sections) if sections else home_markdown), "\n".join(job_ids)

        sem = asyncio.Semaphore(4)

        async def _crawl_one(sub_url: str) -> Tuple[str, Optional[str], str]:
            async with sem:
                sub_jid = await self.generate_job_id(session, sub_url)
                if not sub_jid:
                    return sub_url, None, ""
                deadline = asyncio.get_event_loop().time() + poll_timeout_sec
                sub_s3_md = None
                while asyncio.get_event_loop().time() < deadline:
                    res = await self.track_job_id(session, sub_jid)
                    st = (res or {}).get("status", "").upper()
                    if st == "SUCCESS":
                        sub_s3_md = (res or {}).get("s3_markdown")
                        break
                    if st in ("FAILED", "ERROR"):
                        return sub_url, sub_jid, ""
                    await asyncio.sleep(2.5)
                if sub_s3_md and is_valid_s3_url(sub_s3_md):
                    signed_md = await self.get_signed_s3_url(session, sub_s3_md)
                    if signed_md:
                        md_txt = await self.fetch_raw_markdown(session, signed_md) or ""
                        return sub_url, sub_jid, md_txt.strip()
                return sub_url, sub_jid, ""

        results = await asyncio.gather(*[_crawl_one(u) for u in candidate_urls], return_exceptions=True)
        seen_prefixes = {home_markdown.strip()[:200]} if home_markdown and home_markdown.strip() else set()
        for r in results:
            if isinstance(r, tuple):
                sub_u, sub_jid, sub_md = r
                if sub_jid and sub_jid not in job_ids:
                    job_ids.append(sub_jid)
                if sub_md and len(sub_md) >= 40 and sub_md[:200] not in seen_prefixes:
                    seen_prefixes.add(sub_md[:200])
                    sections.append(f"--- PAGE: {sub_u} ---\n{sub_md}")

        return "\n\n".join(sections), "\n".join(job_ids)

    @staticmethod
    def split_job_ids(raw_job_ids: Optional[str]) -> List[str]:
        """Splits newline- or comma-separated Tech Crawler Job IDs into a clean ordered list."""
        if not raw_job_ids:
            return []
        out: List[str] = []
        seen = set()
        for part in str(raw_job_ids).replace(",", "\n").splitlines():
            jid = part.strip()
            if jid and jid not in seen:
                seen.add(jid)
                out.append(jid)
        return out

    async def track_multi_jobs_and_aggregate(
        self,
        session: aiohttp.ClientSession,
        raw_job_ids: str,
        created_timestamp: Optional[float] = None,
        fetch_markdown: bool = True,
        fetch_html: bool = True,
        raw_urls: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Tracks all newline-separated TC Job IDs for a domain (homepage + up to 10 internal pages).
        Fetches S3 Markdown (aggregated for SD/LD) and S3 HTML (aggregated for CDP) separately,
        returns newline-aligned per-job values for Cols U..AG, and records any terminal failed
        page URLs (`failed_urls`) so callers can retry only those pages with WaterfallScraper.
        """
        job_ids = self.split_job_ids(raw_job_ids)
        if not job_ids:
            return {
                "all_terminal": True,
                "any_processing": False,
                "any_success": False,
                "status": "",
                "job_id": "",
                "final_url": "",
                "s3_html": "",
                "s3_markdown": "",
                "http_status": "",
                "signals": "",
                "url": "",
                "error_code": "",
                "error_reason": "",
                "aggregated_markdown": "",
                "aggregated_html": "",
                "failed_urls": [],
                "failed_count": 0,
                "has_unknown_failed_url": False,
                "total_jobs": 0,
            }

        raw_url_lines = [u.strip() for u in str(raw_urls or "").splitlines()]
        aligned_urls: List[str] = []
        if len(raw_url_lines) == len(job_ids):
            aligned_urls = raw_url_lines
        else:
            non_empty_urls = [u for u in raw_url_lines if u]
            aligned_urls = [non_empty_urls[i] if i < len(non_empty_urls) else "" for i in range(len(job_ids))]

        sem = asyncio.Semaphore(6)

        async def _check_one(jid: str) -> Dict[str, Any]:
            async with sem:
                if created_timestamp is not None:
                    tr = await self.check_job_status_with_cadence(session, jid, created_timestamp)
                else:
                    tr = await self.track_job_id(session, jid)
                st = str(tr.get("status") or "").strip().upper()
                md_text = ""
                html_text = ""
                s3_fetch_failed = False
                if st == "SUCCESS":
                    s3_md = tr.get("s3_markdown") or ""
                    s3_html = tr.get("s3_html") or ""

                    async def _fetch_md_pair() -> Tuple[str, bool]:
                        if not (fetch_markdown and s3_md and is_valid_s3_url(s3_md)):
                            return "", False
                        signed_md = await self.get_signed_s3_url(session, s3_md)
                        if not signed_md:
                            return "", True
                        raw_md = await self.fetch_raw_markdown(session, signed_md)
                        if raw_md is None:
                            return "", True
                        return raw_md.strip(), False

                    async def _fetch_html_pair() -> str:
                        if not (fetch_html and s3_html and is_valid_s3_url(s3_html)):
                            return ""
                        signed_h = await self.get_signed_s3_url(session, s3_html)
                        if not signed_h:
                            return ""
                        return (await self.fetch_raw_markdown(session, signed_h) or "").strip()

                    (md_text, s3_fetch_failed), html_text = await asyncio.gather(
                        _fetch_md_pair(),
                        _fetch_html_pair(),
                    )
                tr["_job_id"] = jid
                tr["_md_text"] = md_text
                tr["_html_text"] = html_text
                tr["_s3_fetch_failed"] = s3_fetch_failed
                return tr

        results = await asyncio.gather(*[_check_one(j) for j in job_ids], return_exceptions=True)

        statuses: List[str] = []
        final_urls: List[str] = []
        s3_htmls: List[str] = []
        s3_mds: List[str] = []
        http_codes: List[str] = []
        signals_list: List[str] = []
        urls_list: List[str] = []
        err_codes: List[str] = []
        err_reasons: List[str] = []
        md_sections: List[str] = []
        html_sections: List[str] = []
        seen_md_prefix = set()

        any_processing = False
        any_success = False
        any_s3_fetch_failed = False
        failed_urls: List[str] = []
        seen_failed_urls = set()
        failed_count = 0
        has_unknown_failed_url = False

        def _record_failed_page(url_candidate: str) -> None:
            nonlocal failed_count, has_unknown_failed_url
            failed_count += 1
            cand = str(url_candidate or "").strip()
            if cand and (cand.startswith("http://") or cand.startswith("https://")):
                norm = cand.rstrip("/").lower()
                if norm not in seen_failed_urls:
                    seen_failed_urls.add(norm)
                    failed_urls.append(cand)
            else:
                has_unknown_failed_url = True

        for idx, res in enumerate(results):
            jid = job_ids[idx]
            hint_url = aligned_urls[idx] if idx < len(aligned_urls) else ""
            if isinstance(res, Exception) or not isinstance(res, dict):
                statuses.append("FAILED")
                final_urls.append("")
                s3_htmls.append("")
                s3_mds.append("")
                http_codes.append("")
                signals_list.append("")
                urls_list.append(hint_url)
                err_codes.append("ERROR")
                err_reasons.append(str(res)[:160])
                _record_failed_page(hint_url)
                continue

            st = str(res.get("status") or "").strip().upper()
            if st == "PROCESSING":
                any_processing = True
            if res.get("_s3_fetch_failed"):
                any_s3_fetch_failed = True
            f_url = str(res.get("final_url") or "").strip()
            res_url = str(res.get("url") or "").strip()
            http_val = str(res.get("http_status") or "").strip()
            md_txt = res.get("_md_text") or ""
            is_http_err = False
            try:
                if http_val and int(http_val) >= 400:
                    is_http_err = True
            except Exception:
                is_http_err = False
            is_empty_md = bool(fetch_markdown and len(md_txt.strip()) < 50)
            if st == "SUCCESS" and not is_http_err and not is_empty_md:
                any_success = True
            elif st != "PROCESSING":
                _record_failed_page(hint_url or res_url or f_url)

            statuses.append(st or "FAILED")
            final_urls.append(f_url)
            s3_htmls.append(str(res.get("s3_html") or "").strip())
            s3_mds.append(str(res.get("s3_markdown") or "").strip())
            http_codes.append(http_val)
            signals_list.append(str(res.get("signals") or "").strip())
            urls_list.append(hint_url or f_url or res_url)
            err_codes.append(str(res.get("error_code") or "").strip())
            err_reasons.append(str(res.get("error_reason") or "").strip())

            if md_txt and not is_empty_md and md_txt[:200] not in seen_md_prefix:
                seen_md_prefix.add(md_txt[:200])
                page_label = f_url or hint_url or res_url or jid
                md_sections.append(f"--- PAGE: {page_label} ---\n{md_txt}")
            h_txt = res.get("_html_text") or ""
            if h_txt:
                html_sections.append(h_txt)

        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        done_ts_str = _dt.now(_tz(_td(hours=5, minutes=30))).strftime("%d/%b/%Y %H:%M:%S")
        joined_status = "\n".join(statuses)
        joined_furl = "\n".join(final_urls)
        joined_s3h = "\n".join(s3_htmls)
        joined_s3m = "\n".join(s3_mds)
        joined_http = "\n".join(http_codes)
        joined_sig = "\n".join(signals_list)
        joined_url = "\n".join(urls_list)
        joined_ec = "\n".join(c for c in err_codes if c) if any(err_codes) else ""
        joined_er = "\n".join(r for r in err_reasons if r) if any(err_reasons) else ""
        return {
            "all_terminal": not any_processing,
            "any_processing": any_processing,
            "any_success": any_success,
            "job_id": "\n".join(job_ids),
            "status": joined_status,
            "tc_status": joined_status,
            "final_url": joined_furl,
            "tc_final_url": joined_furl,
            "s3_html": joined_s3h,
            "tc_s3_html": joined_s3h,
            "s3_markdown": joined_s3m,
            "tc_s3_markdown": joined_s3m,
            "http_status": joined_http,
            "tc_http_status": joined_http,
            "signals": joined_sig,
            "tc_signals": joined_sig,
            "url": joined_url,
            "tc_done_url": joined_url,
            "tc_done_ts": done_ts_str,
            "error_code": joined_ec,
            "tc_error_code": joined_ec,
            "error_reason": joined_er,
            "tc_error_reason": joined_er,
            "aggregated_markdown": "\n\n".join(md_sections),
            "aggregated_html": ("\n".join(html_sections))[:2_000_000],
            "failed_urls": failed_urls,
            "failed_count": failed_count,
            "has_unknown_failed_url": has_unknown_failed_url,
            "s3_fetch_failed": any_s3_fetch_failed,
            "total_jobs": len(job_ids),
        }
