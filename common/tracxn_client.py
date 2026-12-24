import asyncio
import os
import logging
import random
from typing import Any, Dict, Optional, Union, List, Set, Tuple
import aiohttp
from .local_cache import is_tracxn_write_cutoff_window, is_5am_ist_cutoff

logger = logging.getLogger(__name__)

class TracxnClient:
    """
    High-throughput asynchronous client for all Tracxn Write APIs.
    Consolidates funnel movements, snoozing, tagging, and assignment.
    Utilizes rotated tokens and connection-pooled aiohttp sessions with zero artificial sleep delays.
    """

    BASE_URL = "https://platform.tracxn.com"
    MOVE_URL = f"{BASE_URL}/data/funnel-action/move"
    SNOOZE_URL = f"{BASE_URL}/data/funnel-action/snooze"
    ESCALATE_URL = f"{BASE_URL}/data/funnel-action/escalate"
    MARK_LATER_URL = f"{BASE_URL}/data/funnel-action/mark-for-later"
    MARK_IRRELEVANT_URL = f"{BASE_URL}/data/funnel-action/mark-irrelevant"
    FORCE_ASSIGN_URL = f"{BASE_URL}/data/funnel-action/force-assign"
    UNSNOOZE_URL = f"{BASE_URL}/data/funnel-action/unsnooze"
    CHANGE_STATUS_URL = f"{BASE_URL}/data/funnel-action/change-status"
    DOMAINS_API_URL = f"{BASE_URL}/api/2.2/domains"
    FUNNEL_TRANSACTIONS_URL = f"{BASE_URL}/api/3.1/funneltransactions"
    THEME_ASSOCIATION_URL = f"{BASE_URL}/data/entities/3.0/w/theme-company-association"

    # Well-known funnel IDs
    CENTRAL_FUNNEL_ID = "5dc559138787070a80be21ba"
    BACKLOG_FUNNEL_ID = "64197f01a6dcff6572453ead"

    def __init__(self, token: Optional[str] = None, token_rotator: Optional[Any] = None):
        self.static_token = token
        self.token_rotator = token_rotator
        self._last_winning_tokens: Dict[str, str] = {}

    def get_token(self, override_token: Optional[str] = None) -> str:
        if override_token and str(override_token).strip():
            return str(override_token).strip()
        if self.token_rotator is not None:
            return self.token_rotator.get_next_token()
        return self.static_token or os.getenv("TRACXN_API_TOKEN", "")

    def _headers(self, token: str) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Tracxn API Integration | Discovery Engine 5",
            "accessToken": token,
        }

    def _build_source_details(self, filter_group_id: Any, filter_id: Any) -> Dict[str, Any]:
        source_details = {
            "source": "Write API",
            "sourceData": {}
        }
        if filter_group_id and str(filter_group_id).strip():
            source_details["sourceData"] = {
                "view": "Card",
                "tab": "Funnel Filter Group",
                "tabData": {
                    "id": str(filter_group_id).strip()
                }
            }
            if filter_id and str(filter_id).strip():
                source_details["sourceData"]["tabData"]["funnelFilterId"] = str(filter_id).strip()
        return source_details

    def _handle_token_error(self, token: str, status_code: int) -> None:
        if self.token_rotator is not None:
            if hasattr(self.token_rotator, "handle_http_error"):
                self.token_rotator.handle_http_error(token, status_code)
            else:
                penalty = 60.0 if status_code == 429 else 30.0
                if hasattr(self.token_rotator, "mark_rate_limited"):
                    self.token_rotator.mark_rate_limited(token, penalty_sec=penalty)

    async def _acquire_token(self, override_token: Optional[str] = None) -> str:
        clean_override = str(override_token).strip() if override_token and str(override_token).strip() else ""
        if self.token_rotator is not None and hasattr(self.token_rotator, "acquire"):
            if clean_override:
                try:
                    return await self.token_rotator.acquire(token=clean_override)
                except TypeError:
                    # Fallback if a custom/mock rotator doesn't accept `token=` kwarg: still pace via acquire()
                    await self.token_rotator.acquire()
                    return clean_override
            return await self.token_rotator.acquire()
        if clean_override:
            return clean_override
        return self.get_token(override_token)

    async def _send_put(
        self,
        session: aiohttp.ClientSession,
        url: str,
        payload: Dict[str, Any],
        token: Optional[str] = None,
        strict_token: bool = False,
    ) -> str:
        if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
            logger.info(f"⏰ [23:45 IST Tracxn Cutoff] Skipping outbound PUT {url}")
            return "NO"
        max_attempts = max(3, len(getattr(self.token_rotator, "tokens", []))) if self.token_rotator else 1
        for attempt in range(max_attempts):
            tok_hint = token if (attempt == 0 or strict_token) else None
            tok = await self._acquire_token(tok_hint)
            if not tok:
                logger.error(f"No valid Tracxn token available for PUT {url}")
                return "NO"
            try:
                async with session.put(
                    url,
                    json=payload,
                    headers=self._headers(tok),
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    if resp.status == 200:
                        await resp.read()
                        dp_key = str(payload.get("domainProfileId") or "").strip()
                        if dp_key:
                            if len(self._last_winning_tokens) > 2000:
                                self._last_winning_tokens.clear()
                            self._last_winning_tokens[dp_key] = tok
                        return "YES"
                    elif resp.status in (401, 403, 429) and self.token_rotator is not None:
                        await resp.read()
                        self._handle_token_error(tok, resp.status)
                        if strict_token and resp.status in (401, 403):
                            return "NO"
                        logger.warning(
                            f"Tracxn token ...{tok[-6:]} got status {resp.status} on PUT {url}. "
                            f"Retrying with {'same bound' if strict_token else 'next active'} token (attempt {attempt+1}/{max_attempts})..."
                        )
                        if strict_token and resp.status == 429:
                            await asyncio.sleep(min(2.0, 0.5 * (attempt + 1)))
                        continue
                    elif resp.status in (400, 422):
                        text = await resp.text()
                        t_low = text.lower()
                        if "unsnooze" in url:
                            logger.debug(f"Unsnooze {resp.status} for domainProfileId (state not SNOOZED): {text[:80]}")
                            return "NOT_SNOOZED"
                        if "move" in url and "current state is 'moved_out'" in t_low:
                            logger.debug(f"Domain already moved out in funnel: {text[:80]}")
                            return "ALREADY_MOVED"
                        if "snoozed" in t_low and ("assign" in url or "move" in url):
                            logger.debug(f"Tracxn PUT {url} indicates domain is SNOOZED: {text[:80]}")
                            return "SNOOZED_STATE"
                        if resp.status == 422:
                            logger.debug(f"Tracxn PUT {url} failed with 422 (unassignable/assigned to other user): {text[:80]}. Fast-skipping.")
                            return "UNASSIGNABLE"
                        logger.warning(f"Tracxn PUT {url} failed ({resp.status}): {text}")
                        return "NO"
                    else:
                        text = await resp.text()
                        if resp.status in (500, 502, 503, 504) and attempt < max_attempts - 1:
                            await asyncio.sleep(min(2.0, 0.25 * (2 ** attempt)) + random.uniform(0.0, 0.2))
                            continue
                        logger.warning(f"Tracxn PUT {url} failed ({resp.status}): {text}")
                        return "NO"
            except Exception as e:
                logger.error(f"Error executing Tracxn PUT {url} on attempt {attempt+1}: {e}")
                if attempt == max_attempts - 1:
                    return "NO"
                await asyncio.sleep(min(2.0, 0.25 * (2 ** attempt)) + random.uniform(0.0, 0.2))
        return "NO"

    async def move_domain_funnel(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        dest_funnel: str,
        comments: str,
        token: Optional[str] = None,
        strict_token: bool = False,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "movedTo": [dest_funnel],
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.MOVE_URL, payload, token, strict_token=strict_token)

    async def associate_feed_to_company(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        feed_id: str,
        token: Optional[str] = None,
    ) -> tuple:
        """Associate a Feed (`themeId`) with a company (`companyId`) via `theme-company-association`. Returns `(ok, tdp_id)`."""
        if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
            logger.info(f"⏰ [23:45 IST Tracxn Cutoff] Skipping associate_feed_to_company({domain_profile_id}, {feed_id})")
            return False, ""
        dp_id = str(domain_profile_id or "").strip()
        f_id = str(feed_id or "").strip()
        if not dp_id or not f_id or session is None:
            return False, ""
        payload = {
            "object": {
                "themeId": f_id,
                "status": "PUBLISHED",
                "companyId": dp_id,
            },
            "opType": "Update",
        }
        max_attempts = max(3, len(getattr(self.token_rotator, "tokens", []))) if self.token_rotator else 1
        for attempt in range(max_attempts):
            tok = await self._acquire_token(token if attempt == 0 else None)
            if not tok:
                return False, ""
            try:
                async with session.put(
                    self.THEME_ASSOCIATION_URL,
                    json=payload,
                    headers=self._headers(tok),
                    timeout=aiohttp.ClientTimeout(total=20),
                    ssl=False,
                ) as resp:
                    txt = (await resp.text()) if hasattr(resp, "text") else ""
                    if resp.status in (200, 201):
                        tdp_id = ""
                        try:
                            import json as _json
                            parsed = _json.loads(txt) if txt.strip() else {}
                            if isinstance(parsed, dict):
                                obj = parsed.get("object") if isinstance(parsed.get("object"), dict) else parsed
                                tdp_id = str(obj.get("tdpId") or obj.get("id") or parsed.get("tdpId") or parsed.get("id") or "").strip()
                        except Exception:
                            pass
                        return True, tdp_id
                    if resp.status == 422 and "Duplicate theme-company-association" in txt:
                        import re as _re
                        m_id = _re.search(r"Ids:\s*\[([a-zA-Z0-9_-]+)", txt)
                        return True, (m_id.group(1) if m_id else "")
                    if resp.status in (401, 403, 429) and self.token_rotator is not None:
                        self._handle_token_error(tok, resp.status)
                        continue
                    logger.warning(f"Tracxn theme-company-association failed ({resp.status}) for {dp_id}/{f_id}: {txt[:150]}")
                    return False, ""
            except Exception as exc:
                logger.warning(f"Tracxn theme-company-association error for {dp_id}/{f_id}: {exc}")
                if attempt == max_attempts - 1:
                    return False, ""
        return False, ""

    async def snooze_domain(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        snooze_days: str = "30",
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
            "snoozeMethod": {
                "type": "period",
                "value": str(snooze_days),
            },
        }
        return await self._send_put(session, self.SNOOZE_URL, payload, token)

    async def snooze_domain_safe(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: Optional[str],
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        snooze_days: str = "30",
        token: Optional[str] = None,
    ) -> str:
        """
        Safely snoozes a domain under a single user token:
          1. Attempts force-assign in `current_funnel_id` (or Central Funnel if empty).
          2. If assignment fails (e.g., domain not yet in CF / needs assignment), moves the
             domain into Central Funnel (`ensure_domain_in_central_funnel_async`, falling back
             to `change-status` `MOVED_INTO` on CF) and force-assigns in CF.
          3. Calls `snooze_domain` ONLY when assigned (`assign_res == "YES"`), preventing
             HTTP 400 `Required current funnel state: '[ASSIGNED]'` storms.
        """
        if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
            logger.info(f"⏰ [23:45 IST Tracxn Cutoff] Skipping snooze_domain_safe({domain_profile_id})")
            return "NO"
        tok = await self._acquire_token(token)
        if not tok:
            return "NO"

        cf_fid = self.CENTRAL_FUNNEL_ID
        src_fid = str(current_funnel_id or "").strip()
        if not src_fid or src_fid == "-":
            src_fid = cf_fid
        target_fid = src_fid

        assign_res = await self.force_assign_domain(
            session, domain_profile_id, target_fid, filter_group_id, filter_id, comments, token=tok
        )
        if assign_res == "UNASSIGNABLE":
            return "UNASSIGNABLE"
        if assign_res == "SNOOZED_STATE":
            return "YES"
        if assign_res != "YES":
            # Move into Central Funnel (via Backlog->CF or direct MOVED_INTO CF), then force-assign in CF
            pre_cf_res = await self.ensure_domain_in_central_funnel_async(
                session,
                domain_profile_id,
                current_funnel_id=(src_fid if src_fid != cf_fid else None),
                filter_group_id=filter_group_id,
                filter_id=filter_id,
                comments=comments or "MOVE_INTO CF before snooze",
                token=tok,
            )
            if pre_cf_res not in ("YES", "ALREADY_MOVED"):
                await self.change_domain_status(
                    session,
                    domain_profile_id,
                    cf_fid,
                    filter_group_id,
                    filter_id,
                    "MOVED_INTO",
                    comments or "MOVE_INTO CF before snooze",
                    token=tok,
                )
            target_fid = cf_fid
            assign_res = await self.force_assign_domain(
                session, domain_profile_id, target_fid, filter_group_id, filter_id, comments, token=tok
            )

        if assign_res == "SNOOZED_STATE":
            return "YES"
        if assign_res != "YES":
            return "UNASSIGNABLE" if assign_res == "UNASSIGNABLE" else "NO"

        # Use the exact winning token that succeeded on force_assign_domain (prevents self-inflicted 422!)
        assigned_tok = self._last_winning_tokens.get(str(domain_profile_id).strip()) or tok
        return await self._send_put(
            session,
            self.SNOOZE_URL,
            {
                "funnelId": target_fid,
                "domainProfileId": domain_profile_id,
                "comment": comments,
                "sourceDetails": self._build_source_details(filter_group_id, filter_id),
                "snoozeMethod": {"type": "period", "value": str(snooze_days or "30")},
            },
            token=assigned_tok,
            strict_token=True,
        )

    async def escalate_domain(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.ESCALATE_URL, payload, token)

    async def mark_domain_for_later(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.MARK_LATER_URL, payload, token)

    async def mark_domain_irrelevant(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.MARK_IRRELEVANT_URL, payload, token)

    async def force_assign_domain(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": funnel_id,
            "domainProfileId": domain_profile_id,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.FORCE_ASSIGN_URL, payload, token)

    async def change_domain_status(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        status: str,
        comments: str,
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "status": status,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.CHANGE_STATUS_URL, payload, token)

    async def unsnooze_domain(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        comments: str,
        token: Optional[str] = None,
    ) -> str:
        payload = {
            "funnelId": current_funnel_id,
            "domainProfileId": domain_profile_id,
            "comment": comments,
            "sourceDetails": self._build_source_details(filter_group_id, filter_id),
        }
        return await self._send_put(session, self.UNSNOOZE_URL, payload, token)

    async def unsnooze_and_move_domain(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: str,
        filter_group_id: Any,
        filter_id: Any,
        dest_funnel: str,
        comments: str,
        token: Optional[str] = None,
        is_snoozed: bool = True,
    ) -> str:
        """
        Safely unsnoozes (if snoozed), force-assigns, and moves a domain into its target Industry Funnel.
        Handles state transitions: SNOOZED -> UNSNOOZED -> ASSIGNED -> MOVED_OUT.
        CRITICAL: All steps for a domain MUST use the exact same user token, because Tracxn
        strictly requires the moving user to match the assigned user.
        """
        if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
            logger.info(f"⏰ [23:45 IST Tracxn Cutoff] Skipping unsnooze_and_move_domain({domain_profile_id})")
            return "NO"
        tok = await self._acquire_token(token)
        # Try force-assign FIRST without wasting an UNSNOOZED PUT on the ~98% of non-snoozed domains.
        # Only call unsnooze_domain() if Tracxn actually reports the domain is in SNOOZED state.
        assign_res = await self.force_assign_domain(
            session, domain_profile_id, current_funnel_id, filter_group_id, filter_id, comments, token=tok
        )
        if assign_res == "SNOOZED_STATE" and is_snoozed:
            unsnooze_res = await self.unsnooze_domain(
                session, domain_profile_id, current_funnel_id, filter_group_id, filter_id, comments, token=tok
            )
            logger.debug(f"Unsnooze result for {domain_profile_id}: {unsnooze_res}")
            assign_res = await self.force_assign_domain(
                session, domain_profile_id, current_funnel_id, filter_group_id, filter_id, comments, token=tok
            )
        if assign_res == "UNASSIGNABLE":
            return "UNASSIGNABLE"
        if assign_res != "YES":
            return assign_res or "NO"

        # Use the exact winning token that succeeded on force_assign_domain (prevents self-inflicted 422!)
        assigned_tok = self._last_winning_tokens.get(str(domain_profile_id).strip()) or tok
        move_res = await self.move_domain_funnel(
            session,
            domain_profile_id,
            current_funnel_id,
            filter_group_id,
            filter_id,
            dest_funnel,
            comments,
            token=assigned_tok,
            strict_token=True,
        )
        if move_res == "SNOOZED_STATE" and is_snoozed:
            await self.unsnooze_domain(
                session, domain_profile_id, current_funnel_id, filter_group_id, filter_id, comments, token=assigned_tok
            )
            re_assign = await self.force_assign_domain(
                session, domain_profile_id, current_funnel_id, filter_group_id, filter_id, comments, token=assigned_tok
            )
            if re_assign != "YES":
                return re_assign or "NO"
            assigned_tok = self._last_winning_tokens.get(str(domain_profile_id).strip()) or assigned_tok
            move_res = await self.move_domain_funnel(
                session,
                domain_profile_id,
                current_funnel_id,
                filter_group_id,
                filter_id,
                dest_funnel,
                comments,
                token=assigned_tok,
                strict_token=True,
            )
        if move_res in ("YES", "ALREADY_MOVED"):
            return "YES"
        return move_res

    async def get_domain_funnel_transaction_async(
        self,
        session: aiohttp.ClientSession,
        domain: str,
        token: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Queries Tracxn funneltransactions endpoint to inspect domain funnel placement."""
        tok = await self._acquire_token(token)
        payload = {
            "filter": {
                "domainName": [domain],
                "not": {"domainStatus": ["ASSIGNED"]},
            },
            "dataset": "internal",
            "sort": [
                {"order": "DESC", "sortField": "domainName"},
                {"order": "DESC", "sortField": "lastUpdateDate"},
            ],
            "size": 100,
        }
        headers = self._headers(tok)
        try:
            async with session.post(
                self.FUNNEL_TRANSACTIONS_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("result", [])
                else:
                    text = await resp.text()
                    logger.warning(f"funneltransactions query failed ({resp.status}): {text[:100]}")
                    return []
        except Exception as e:
            logger.error(f"Error querying funneltransactions for {domain}: {e}")
            return []

    async def ensure_domain_in_central_funnel_async(
        self,
        session: aiohttp.ClientSession,
        domain_profile_id: str,
        current_funnel_id: Optional[str] = None,
        filter_group_id: Any = None,
        filter_id: Any = None,
        comments: str = "Pre-move to Central Funnel",
        token: Optional[str] = None,
    ) -> str:
        """
        Ensures the domain is present in Central Funnel (5dc559138787070a80be21ba).
        If already in Central Funnel, returns 'YES' immediately (fast path).
        If in Backlog or an external funnel, unsnoozes and moves it into Central Funnel.
        """
        cur_fid = str(current_funnel_id or "").strip()
        if cur_fid == self.CENTRAL_FUNNEL_ID:
            return "YES"

        tok = await self._acquire_token(token)
        src_funnel = cur_fid if cur_fid else self.BACKLOG_FUNNEL_ID
        logger.info(f"Pre-moving domain {domain_profile_id} from {src_funnel} to Central Funnel ({self.CENTRAL_FUNNEL_ID})")
        res = await self.unsnooze_and_move_domain(
            session,
            domain_profile_id,
            src_funnel,
            filter_group_id,
            filter_id,
            self.CENTRAL_FUNNEL_ID,
            comments,
            token=tok,
            is_snoozed=True,
        )
        return res

    async def _fetch_current_hashtags(
        self,
        session: aiohttp.ClientSession,
        domain: str,
        domain_profile_id: Optional[str] = None,
        token: Optional[str] = None,
    ) -> Tuple[bool, List[str], str, str]:
        """Safely reads current hashtags with retries. Returns `(fetch_ok, tags, dp_id, working_token)`."""
        max_attempts = max(2, min(4, len(getattr(self.token_rotator, "tokens", [])))) if self.token_rotator else 2
        dp_id = str(domain_profile_id or "").strip()
        fetch_payload = {"filter": {"domain": [domain]}, "dataset": "internal"}
        for attempt in range(max_attempts):
            tok = await self._acquire_token(token if attempt == 0 else None)
            if not tok:
                return False, [], dp_id, ""
            try:
                async with session.post(
                    self.DOMAINS_API_URL,
                    json=fetch_payload,
                    headers=self._headers(tok),
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        res = data.get("result", [])
                        if res and res[0]:
                            cur_tags = res[0].get("keywords", {}).get("hashTags", []) or []
                            if not dp_id:
                                dp_id = str(res[0].get("domainProfileId", "") or "").strip()
                            return True, list(cur_tags), dp_id, tok
                        # Empty result (domain not found in search/internal): do not wipe tags unless verified
                        return False, [], dp_id, tok
                    elif resp.status in (401, 403, 429) and self.token_rotator is not None:
                        await resp.read()
                        self._handle_token_error(tok, resp.status)
                        continue
                    else:
                        await resp.read()
                        if resp.status in (500, 502, 503, 504) and attempt < max_attempts - 1:
                            await asyncio.sleep(0.3 * (attempt + 1))
                            continue
                        return False, [], dp_id, tok
            except Exception as e:
                logger.warning(f"Error fetching existing hashtags for {domain} (attempt {attempt+1}): {e}")
                if attempt < max_attempts - 1:
                    await asyncio.sleep(0.3 * (attempt + 1))
                    continue
        return False, [], dp_id, ""

    async def sync_domain_hashtags(
        self,
        session: aiohttp.ClientSession,
        domain: str,
        add_tags: Optional[Union[List[str], Set[str], str]] = None,
        remove_tags: Optional[Union[List[str], Set[str], str]] = None,
        domain_profile_id: Optional[str] = None,
        token: Optional[str] = None,
    ) -> str:
        """
        Synchronizes hashtags for a domain in a single optimized pass.
        Aborts PUT if existing hashtag lookup fails (prevents silent hashtag wipes).
        """
        if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
            logger.info(f"⏰ [23:45 IST Tracxn Cutoff] Skipping sync_domain_hashtags({domain})")
            return "NO"
        if isinstance(add_tags, str):
            add_tags = [add_tags] if add_tags and add_tags != "NO" else []
        if isinstance(remove_tags, str):
            remove_tags = [remove_tags] if remove_tags and remove_tags != "NO" else []
        add_set = set(add_tags or [])
        remove_set = set(remove_tags or [])

        if not add_set and not remove_set:
            return "YES"

        fetch_ok, cur_tags, dp_id, working_tok = await self._fetch_current_hashtags(
            session, domain, domain_profile_id=domain_profile_id, token=token
        )
        if not fetch_ok or not dp_id:
            return "NO"

        updated = set(cur_tags)
        updated.difference_update(remove_set)
        updated.update(add_set)

        if updated == set(cur_tags):
            return "YES"

        new_tags = list(updated)
        update_url = f"{self.BASE_URL}/data/entities/2.0/domain-profile?domain={domain}&tab=COMPANY_PROFILE"
        update_payload = {
            "id": dp_id,
            "name": domain,
            "domain": domain,
            "keywords": {"value": {"HASHTAGS": new_tags}},
            "dataset": "internal",
        }
        return await self._send_put(session, update_url, update_payload, working_tok or token)

    async def add_domain_hashtag(
        self,
        session: aiohttp.ClientSession,
        domain: str,
        tag: str = "NO",
        domain_profile_id: Optional[str] = None,
        token: Optional[str] = None,
    ) -> str:
        if not tag or tag == "NO":
            return "NO"
        fetch_ok, cur_tags, dp_id, working_tok = await self._fetch_current_hashtags(
            session, domain, domain_profile_id=domain_profile_id, token=token
        )
        if not fetch_ok or not dp_id:
            return "NO"

        if tag in cur_tags:
            return "YES"

        new_tags = list(cur_tags) + [tag]
        update_url = f"{self.BASE_URL}/data/entities/2.0/domain-profile?domain={domain}&tab=COMPANY_PROFILE"
        update_payload = {
            "id": dp_id,
            "keywords": {"value": {"HASHTAGS": new_tags}},
            "dataset": "internal",
        }
        return await self._send_put(session, update_url, update_payload, working_tok or token)

    async def remove_domain_hashtag(
        self,
        session: aiohttp.ClientSession,
        domain: str,
        tag: str = "NO",
        domain_profile_id: Optional[str] = None,
        token: Optional[str] = None,
    ) -> str:
        if not tag or tag == "NO":
            return "NO"
        fetch_ok, cur_tags, dp_id, working_tok = await self._fetch_current_hashtags(
            session, domain, domain_profile_id=domain_profile_id, token=token
        )
        if not fetch_ok or not dp_id:
            return "NO"

        if tag not in cur_tags:
            return "YES"

        new_tags = [t for t in cur_tags if t != tag]
        update_url = f"{self.BASE_URL}/data/entities/2.0/domain-profile?domain={domain}&tab=COMPANY_PROFILE"
        update_payload = {
            "id": dp_id,
            "keywords": {"value": {"HASHTAGS": new_tags}},
            "dataset": "internal",
        }
        return await self._send_put(session, update_url, update_payload, working_tok or token)

