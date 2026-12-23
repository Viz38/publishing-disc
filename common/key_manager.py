import os
import json
import time
import hashlib
import logging
import asyncio
import threading
from collections import defaultdict, deque
from typing import List, Optional, Dict, Set, Any, Tuple
import aiohttp

logger = logging.getLogger(__name__)

# Same-desktop sibling sheet pairs:
# Desktop-5080 hosts Sheets 1 & 2; Desktop-5321 hosts Sheets 3 & 4.
_DEVICE_SIBLING_MAP: Dict[int, List[int]] = {
    1: [2],
    2: [1],
    3: [4],
    4: [3],
}


def _default_repo_root() -> str:
    env_root = os.getenv("DISCOVERY_ROOT_DIR", "").strip()
    if env_root:
        return env_root
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_active_sheet_num(explicit: Optional[int] = None) -> Optional[int]:
    """Return active sheet number (1..4) from explicit arg or ACTIVE_SHEET_NUM env."""
    if explicit is not None:
        try:
            n = int(explicit)
            if 1 <= n <= 4:
                return n
        except Exception:
            pass
    raw = os.getenv("ACTIVE_SHEET_NUM", "").strip()
    if raw.isdigit():
        n = int(raw)
        if 1 <= n <= 4:
            return n
    return None


_SHEET_ACTIVE_CACHE: Dict[Tuple[int, str], Tuple[float, bool]] = {}
_SHEET_ACTIVE_TTL_SEC = 5.0


def _is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except Exception:
        return False
    # Check Linux /proc/<pid>/stat for zombie ('Z') state
    proc_stat = f"/proc/{pid}/stat"
    try:
        if os.path.exists(proc_stat):
            with open(proc_stat, "r", encoding="utf-8", errors="ignore") as f:
                data = f.read()
            rparen = data.rfind(")")
            if rparen != -1:
                fields = data[rparen + 1:].strip().split()
                if fields and fields[0] == "Z":
                    return False
    except Exception:
        pass
    return True


def is_sheet_active_on_host(sheet_num: int, root_dir: Optional[str] = None, use_cache: bool = True) -> bool:
    """
    Check whether a sibling sheet on the same local desktop is currently running.
    Returns False if idle, stopped, .stop_requested exists, or PID is dead.
    Uses a short 5s TTL cache by default to avoid repeated disk scans during key syncs.
    """
    root = root_dir or _default_repo_root()
    cache_key = (int(sheet_num), root)
    now_mono = time.monotonic()
    if use_cache:
        cached = _SHEET_ACTIVE_CACHE.get(cache_key)
        if cached is not None and (now_mono - cached[0]) < _SHEET_ACTIVE_TTL_SEC:
            return cached[1]

    sheet_dir = os.path.join(root, f"Sheet{sheet_num}")
    active = False
    if not os.path.exists(os.path.join(sheet_dir, ".stop_requested")):
        state_file = os.path.join(sheet_dir, ".active_state.json")
        if os.path.exists(state_file):
            try:
                with open(state_file, "r", encoding="utf-8") as f:
                    st = json.load(f)
                if isinstance(st, dict):
                    status_val = str(st.get("status") or "").strip().lower()
                    is_marked_active = bool(st.get("active")) or status_val in ("running", "starting")
                    if is_marked_active:
                        pid = st.get("pid")
                        if isinstance(pid, int) and pid > 0:
                            active = _is_pid_alive(pid)
                        else:
                            mtime = os.path.getmtime(state_file)
                            active = (time.time() - mtime) < 1800
            except Exception:
                active = False

    _SHEET_ACTIVE_CACHE[cache_key] = (now_mono, active)
    return active


def get_idle_sibling_sheets(sheet_num: int, root_dir: Optional[str] = None) -> List[int]:
    """Return same-device sibling sheet numbers (1<->2 on 5080, 3<->4 on 5321) that are currently idle or stopped."""
    try:
        s_num = int(sheet_num)
    except Exception:
        return []
    hw_siblings = _DEVICE_SIBLING_MAP.get(s_num, [])
    ident = resolve_host_identity()
    if ident in ("Desktop-5080", "Desktop-5321"):
        local_sheets = set(get_local_fleet_sheets())
        candidates = [s for s in hw_siblings if s in local_sheets]
    else:
        candidates = list(hw_siblings)
    return [
        sib
        for sib in candidates
        if not is_sheet_active_on_host(sib, root_dir=root_dir)
    ]


def _parse_csv_env(env_name: str, env_map: Optional[Dict[str, Optional[str]]] = None) -> List[str]:
    raw = (env_map.get(env_name) if env_map is not None else os.getenv(env_name)) or ""
    raw = str(raw).strip().strip('"').strip("'")
    return list(dict.fromkeys(
        x.strip() for x in raw.split(",") if x.strip() and not x.strip().startswith("<")
    ))


def _load_single_sheet_tracxn_tokens(
    sheet_num: int,
    env_map: Optional[Dict[str, Optional[str]]] = None,
) -> List[str]:
    dedicated = _parse_csv_env(f"SHEET{sheet_num}_TRACXN_API_TOKENS", env_map=env_map)
    if dedicated:
        return dedicated
    # Fallback: deterministically shard global TRACXN_API_TOKENS across 4 sheets
    pool = _parse_csv_env("TRACXN_API_TOKENS", env_map=env_map)
    if pool:
        sharded = [t for idx, t in enumerate(pool) if idx % 4 == (sheet_num - 1)]
        return sharded or pool
    single = ((env_map.get("TRACXN_API_TOKEN") if env_map is not None else os.getenv("TRACXN_API_TOKEN")) or "").strip()
    return [single] if single else []


def get_sheet_tracxn_tokens(
    sheet_num: Optional[int] = None,
    include_idle_sibling: bool = True,
    root_dir: Optional[str] = None,
    env_map: Optional[Dict[str, Optional[str]]] = None,
) -> List[str]:
    """
    Returns dedicated Tracxn API tokens for `sheet_num` (or ACTIVE_SHEET_NUM).
    - When sibling sheet on the same desktop is running: returns ONLY this sheet's 4 dedicated tokens.
    - When sibling sheet on the same desktop is idle/stopped and include_idle_sibling=True:
      borrows sibling's tokens so the active sheet runs at full desktop capacity (8 tokens).
    - Never borrows tokens from the other desktop (5080 <-> 5321).
    """
    s_num = get_active_sheet_num(sheet_num)
    if s_num is None:
        pool = _parse_csv_env("TRACXN_API_TOKENS", env_map=env_map)
        if pool:
            return pool
        single = ((env_map.get("TRACXN_API_TOKEN") if env_map is not None else os.getenv("TRACXN_API_TOKEN")) or "").strip()
        return [single] if single else []

    tokens = list(_load_single_sheet_tracxn_tokens(s_num, env_map=env_map))
    if include_idle_sibling:
        for sib in get_idle_sibling_sheets(s_num, root_dir=root_dir):
            tokens.extend(_load_single_sheet_tracxn_tokens(sib, env_map=env_map))
    return list(dict.fromkeys(tokens))

class TracxnKeyManager:
    """
    Thread-safe, round-robin token manager for Tracxn API.
    Supports pooling up to 30+ tokens with automatic backoff on rate-limited tokens,
    permanent deactivation for invalid/expired tokens (401/403),
    startup pre-flight token validation, and local sliding-window rate limiting.
    """

    PREFLIGHT_URL = "https://platform.tracxn.com/utils/web-scraper/fetch/url/track"

    def __init__(
        self,
        tokens: Optional[List[str]] = None,
        max_rate_per_sec: int = 2,
        max_rate_per_min: int = 65,
        sheet_num: Optional[int] = None,
        root_dir: Optional[str] = None,
        include_idle_sibling: bool = True,
    ):
        self.invalid_tokens: Set[str] = set()
        self.sheet_num: Optional[int] = get_active_sheet_num(sheet_num)
        self.root_dir: Optional[str] = root_dir
        self.include_idle_sibling: bool = include_idle_sibling
        if tokens is not None:
            raw_tokens = [str(t).strip() for t in tokens if str(t).strip()]
        else:
            raw_tokens = get_sheet_tracxn_tokens(
                sheet_num=self.sheet_num,
                include_idle_sibling=self.include_idle_sibling,
                root_dir=self.root_dir,
            )

        self.tokens: List[str] = [t for t in raw_tokens if t and t not in self.invalid_tokens]
        self._index = 0
        self._penalties: Dict[str, float] = {}
        self.max_rate_per_sec = max_rate_per_sec
        self.max_rate_per_min = max_rate_per_min
        self._call_history: Dict[str, deque] = defaultdict(deque)
        self._lock = threading.RLock()

    def set_tokens(self, new_tokens: List[str]) -> bool:
        """Thread-safely replace the active token list (e.g., on sibling borrow/release). Returns True if changed."""
        cleaned = list(dict.fromkeys(
            str(t).strip() for t in (new_tokens or []) if str(t).strip() and str(t).strip() not in self.invalid_tokens
        ))
        with self._lock:
            if cleaned == self.tokens:
                return False
            new_set = set(cleaned)
            for old_t in list(self._penalties.keys()):
                if old_t not in new_set:
                    self._penalties.pop(old_t, None)
            for old_t in list(self._call_history.keys()):
                if old_t not in new_set:
                    self._call_history.pop(old_t, None)
            self.tokens = cleaned
            self._index = (self._index % len(self.tokens)) if self.tokens else 0
            return True

    def get_active_tokens_count(self) -> int:
        now = time.time()
        with self._lock:
            return sum(1 for t in self.tokens if self._penalties.get(t, 0) <= now)

    def mark_invalid(self, token: str) -> None:
        """
        Permanently deactivates an invalid or expired token so it is never used again.
        """
        if not token:
            return
        with self._lock:
            self.invalid_tokens.add(token)
            if token in self.tokens:
                self.tokens.remove(token)
            if token in self._penalties:
                del self._penalties[token]
            if token in self._call_history:
                del self._call_history[token]
            if self.tokens:
                self._index = self._index % len(self.tokens)
            else:
                self._index = 0
        logger.warning(
            f"Permanently put Tracxn token ...{token[-6:]} to sleep (expired/invalid). "
            f"Active tokens remaining: {len(self.tokens)}"
        )

    def mark_rate_limited(self, token: str, penalty_sec: float = 60.0) -> None:
        """
        Temporarily marks a token as penalized until time.time() + penalty_sec.
        Default 60s per /tracxn-api skill specification for rate limit backoff.
        """
        if token and token not in self.invalid_tokens:
            with self._lock:
                self._penalties[token] = time.time() + penalty_sec
            logger.warning(f"Tracxn token ...{token[-6:]} penalized for {penalty_sec:.1f}s")

    def penalize_token(self, token: str, cooldown_seconds: float = 60.0) -> None:
        self.mark_rate_limited(token, penalty_sec=cooldown_seconds)

    def handle_http_error(self, token: str, status_code: int) -> None:
        """
        Applies penalties and rotation policies based on Tracxn HTTP response codes:
        - 401: Unauthorized / Expired -> Permanently disabled (put to sleep).
        - 403: Forbidden / Access Denied -> Permanently disabled (put to sleep).
        - 429: Too Many Requests -> 60s cooldown per /tracxn-api skill.
        - 5xx: Server error -> 5.0s cooldown.
        """
        if not token:
            return
        if status_code in (401, 403):
            self.mark_invalid(token)
        elif status_code == 429:
            self.mark_rate_limited(token, penalty_sec=60.0)
        elif status_code >= 500:
            self.mark_rate_limited(token, penalty_sec=5.0)
        else:
            self.mark_rate_limited(token, penalty_sec=10.0)

    async def validate_token(self, token: str, session: aiohttp.ClientSession) -> bool:
        """
        Probes a single token against the Tracxn API to verify if it is valid or expired.
        """
        headers = {
            "Content-Type": "application/json",
            "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Token Validation | Discovery Engine 5",
            "accessToken": token,
        }
        payload = {"jobId": "preflight_probe_test"}
        try:
            async with session.post(
                self.PREFLIGHT_URL,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
                ssl=False,
            ) as resp:
                if resp.status in (200, 201, 202):
                    return True
                elif resp.status in (401, 403):
                    self.mark_invalid(token)
                    return False
                elif resp.status == 429:
                    self.mark_rate_limited(token, penalty_sec=60.0)
                    return True
                else:
                    return True
        except Exception as e:
            logger.warning(f"Error probing Tracxn token ...{token[-6:]}: {e}. Retaining in pool.")
            return True

    async def validate_and_prune_all_tokens(
        self, session: Optional[aiohttp.ClientSession] = None
    ) -> Dict[str, List[str]]:
        """
        Tests all available Tracxn tokens at startup/restart.
        Permanently sleeps any invalid/expired tokens (401/403).
        Returns a dict with 'valid' and 'invalid' token lists.
        """
        with self._lock:
            candidate_tokens = list(self.tokens)

        if not candidate_tokens:
            logger.warning("No Tracxn tokens available to validate.")
            return {"valid": [], "invalid": list(self.invalid_tokens)}

        logger.info(f"Pre-flight testing {len(candidate_tokens)} Tracxn tokens...")

        should_close_session = False
        active_session = session
        if active_session is None:
            active_session = aiohttp.ClientSession()
            should_close_session = True

        valid_list = []
        invalid_list = []

        try:
            tasks = [self.validate_token(tok, active_session) for tok in candidate_tokens]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for tok, res in zip(candidate_tokens, results):
                if res is True:
                    valid_list.append(tok)
                else:
                    invalid_list.append(tok)
        finally:
            if should_close_session:
                await active_session.close()

        logger.info(
            f"Tracxn token pre-flight audit complete: {len(valid_list)} valid, "
            f"{len(invalid_list)} put to permanent sleep."
        )
        return {"valid": valid_list, "invalid": invalid_list}

    def validate_and_prune_all_tokens_sync(self) -> Dict[str, List[str]]:
        """
        Synchronous wrapper for validate_and_prune_all_tokens.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(asyncio.run, self.validate_and_prune_all_tokens())
                return future.result()
        else:
            return asyncio.run(self.validate_and_prune_all_tokens())

    def _prune_history(self, token: str, now: float) -> None:
        q = self._call_history[token]
        cutoff = now - 60.0
        while q and q[0] <= cutoff:
            q.popleft()

    def can_consume(self, token: str) -> bool:
        """
        Checks whether token is within its rate limits (both 1s burst and 60s window).
        """
        if token in self.invalid_tokens:
            return False
        with self._lock:
            now = time.time()
            self._prune_history(token, now)
            q = self._call_history[token]
            if len(q) >= self.max_rate_per_min:
                return False
            calls_in_1s = sum(1 for t in reversed(q) if t > now - 1.0)
            return calls_in_1s < self.max_rate_per_sec

    def record_call(self, token: str) -> None:
        """
        Records an API call timestamp for the specified token.
        """
        if token in self.invalid_tokens:
            return
        with self._lock:
            now = time.time()
            self._prune_history(token, now)
            self._call_history[token].append(now)

    def reload_tokens_from_env(self, env_path: Optional[str] = None) -> int:
        """
        Dynamically re-reads TRACXN_API_TOKENS from .env file into the active pool.
        Clears penalty and invalid status for any tokens refreshed in the new environment.
        Returns the number of active valid tokens loaded.
        """
        try:
            target_env = env_path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
            vals = None
            if os.path.exists(target_env):
                try:
                    from dotenv import dotenv_values
                    vals = dotenv_values(target_env)
                except Exception:
                    vals = None

            eff_sheet = get_active_sheet_num(self.sheet_num)
            raw_tokens = get_sheet_tracxn_tokens(
                sheet_num=eff_sheet,
                include_idle_sibling=self.include_idle_sibling,
                root_dir=self.root_dir,
                env_map=vals,
            )
            if not raw_tokens:
                raw_tokens = get_sheet_tracxn_tokens(
                    sheet_num=eff_sheet,
                    include_idle_sibling=self.include_idle_sibling,
                    root_dir=self.root_dir,
                )

            with self._lock:
                new_tokens = [t for t in raw_tokens if t]
                # If fresh tokens were provided, clear invalid/penalty state
                for t in new_tokens:
                    self.invalid_tokens.discard(t)
                    if t in self._penalties and self._penalties[t] > time.time() + 60.0:
                        del self._penalties[t]

                self.tokens = [t for t in new_tokens if t and t not in self.invalid_tokens]
                if self.tokens:
                    self._index = self._index % len(self.tokens)
                else:
                    self._index = 0

            logger.info(f"🔄 Dynamic token reload: {len(self.tokens)} active tokens in pool.")
            return len(self.tokens)
        except Exception as e:
            logger.warning(f"Error reloading tokens from env: {e}")
            return len(self.tokens)

    def acquire_sync(self, token: Optional[str] = None, timeout: float = 90.0) -> str:
        """
        Synchronously acquires permission to make an API call using the given token (or next available).
        Blocks/sleeps if the token is currently at its rate ceiling, rotating across candidates first.
        Times out after `timeout` seconds (default 45s) and returns "" if no tokens available.
        """
        tok = token or self.get_next_token()
        start_time = time.time()
        reloaded = False
        while True:
            if not tok or len(self.tokens) == 0:
                if not reloaded:
                    self.reload_tokens_from_env()
                    reloaded = True
                    tok = token or self.get_next_token()
                if not tok:
                    if time.time() - start_time > timeout:
                        logger.error(f"TracxnKeyManager: Token acquisition timed out after {timeout}s (pool exhausted).")
                        return ""
                    time.sleep(0.5)
                    tok = token or self.get_next_token()
                    continue

            with self._lock:
                now = time.time()
                if tok in self.invalid_tokens or tok not in self.tokens:
                    tok = self._get_next_token_unlocked(now)
                    if not tok:
                        continue
                penalty_until = self._penalties.get(tok, 0)
                if penalty_until > now:
                    wait_time = max(0.05, penalty_until - now)
                else:
                    self._prune_history(tok, now)
                    q = self._call_history[tok]
                    if len(q) >= self.max_rate_per_min:
                        wait_time = max(0.02, 60.0 - (now - q[0]) + 0.05)
                    else:
                        calls_in_1s = [t for t in q if t > now - 1.0]
                        if len(calls_in_1s) >= self.max_rate_per_sec:
                            wait_time = max(0.02, 1.0 - (now - calls_in_1s[0]) + 0.05)
                        else:
                            q.append(now)
                            return tok

            if time.time() - start_time > timeout:
                logger.error(f"TracxnKeyManager: Token acquisition timed out after {timeout}s.")
                return ""

            if token is None:
                next_tok = self.get_next_token()
                if next_tok != tok and self.can_consume(next_tok):
                    tok = next_tok
                    continue

            time.sleep(min(wait_time, 0.5))

    async def acquire(self, token: Optional[str] = None, timeout: float = 90.0) -> str:
        """
        Asynchronously acquires permission to make an API call using the given token (or next available).
        Sleeps asynchronously if all candidate tokens are currently saturated.
        Times out after `timeout` seconds (default 90s, > 60s sliding window) and returns "" if no tokens available.
        """
        tok = token or self.get_next_token()
        start_time = time.time()
        reloaded = False
        while True:
            if not tok or len(self.tokens) == 0:
                if not reloaded:
                    self.reload_tokens_from_env()
                    reloaded = True
                    tok = token or self.get_next_token()
                if not tok:
                    if time.time() - start_time > timeout:
                        logger.error(f"TracxnKeyManager: Async token acquisition timed out after {timeout}s (pool exhausted).")
                        return ""
                    await asyncio.sleep(0.5)
                    tok = token or self.get_next_token()
                    continue

            with self._lock:
                now = time.time()
                if tok in self.invalid_tokens or tok not in self.tokens:
                    tok = self._get_next_token_unlocked(now)
                    if not tok:
                        continue
                penalty_until = self._penalties.get(tok, 0)
                if penalty_until > now:
                    wait_time = max(0.05, penalty_until - now)
                else:
                    self._prune_history(tok, now)
                    q = self._call_history[tok]
                    if len(q) >= self.max_rate_per_min:
                        wait_time = max(0.02, 60.0 - (now - q[0]) + 0.05)
                    else:
                        calls_in_1s = [t for t in q if t > now - 1.0]
                        if len(calls_in_1s) >= self.max_rate_per_sec:
                            wait_time = max(0.02, 1.0 - (now - calls_in_1s[0]) + 0.05)
                        else:
                            q.append(now)
                            return tok

            if time.time() - start_time > timeout:
                logger.error(f"TracxnKeyManager: Async token acquisition timed out after {timeout}s.")
                return ""

            if token is None:
                next_tok = self.get_next_token()
                if next_tok != tok and self.can_consume(next_tok):
                    tok = next_tok
                    continue

            await asyncio.sleep(min(wait_time, 0.5))

    def _get_next_token_unlocked(self, now: Optional[float] = None) -> str:
        """
        Returns the next available token in round-robin order without acquiring lock.
        Caller must hold self._lock.
        """
        if not self.tokens:
            return ""

        now = now if now is not None else time.time()
        n = len(self.tokens)

        # 1. Prefer unpenalized and unsaturated token
        for _ in range(n):
            token = self.tokens[self._index % n]
            self._index = (self._index + 1) % n

            if token not in self.invalid_tokens and self._penalties.get(token, 0) <= now:
                self._prune_history(token, now)
                q = self._call_history[token]
                if len(q) < self.max_rate_per_min:
                    calls_in_1s = sum(1 for t in reversed(q) if t > now - 1.0)
                    if calls_in_1s < self.max_rate_per_sec:
                        return token

        # 2. Fallback to unpenalized (even if near saturation)
        for _ in range(n):
            token = self.tokens[self._index % n]
            self._index = (self._index + 1) % n
            if token not in self.invalid_tokens and self._penalties.get(token, 0) <= now:
                return token

        # 3. Fallback to earliest penalized valid token
        valid_candidates = [t for t in self.tokens if t not in self.invalid_tokens]
        if not valid_candidates:
            return ""
        earliest_token = min(valid_candidates, key=lambda t: self._penalties.get(t, 0))
        return earliest_token

    def get_next_token(self) -> str:
        """
        Returns the next available token in round-robin order.
        Prioritizes tokens that are not penalized, not invalid, and not currently saturated.
        """
        with self._lock:
            return self._get_next_token_unlocked()

    def get_token(self) -> str:
        return self.get_next_token()

    @classmethod
    def from_env(cls, max_rate_per_sec: int = 2, max_rate_per_min: int = 65) -> "TracxnKeyManager":
        return cls(max_rate_per_sec=max_rate_per_sec, max_rate_per_min=max_rate_per_min)


class NIMKeyManager:
    """
    Thread-safe, round-robin key manager for Nvidia NIM API keys.
    Supports asynchronous and synchronous token rotation, rate-limit cooldowns,
    permanent deactivation for invalid/expired keys (401/403),
    and startup pre-flight testing across all configured keys.
    """

    PREFLIGHT_URL = "https://integrate.api.nvidia.com/v1/models"

    # SHA-256 hash digests of historically deactivated NIM keys to avoid storing plaintext tokens in git
    KNOWN_EXPIRED_NIM_KEY_HASHES: Set[str] = {
        "7a0f8c299bd0beaef86255b7d145f18334bb3ad95181928673e16b5f8ee9729d",  # HTTP 403 Forbidden
        "dd9fb9f95bda0f5c1f6343111510b8c77e53e55df5d8648e00d1892326e2f16e",  # HTTP 403 Forbidden
        "0cc5c3fbb30514be83b82bad53dc68b50113cc97e4cc36c930831db81b469a8d",  # Stalling: >50s socket timeouts
    }

    @classmethod
    def is_key_expired_or_invalid(cls, key: str) -> bool:
        if not key:
            return True
        k_hash = hashlib.sha256(str(key).strip().encode("utf-8")).hexdigest()
        return k_hash in cls.KNOWN_EXPIRED_NIM_KEY_HASHES

    def __init__(self, keys: Optional[List[str]] = None):
        self.invalid_keys: Set[str] = set()

        # Load expired keys from environment variable if present
        env_expired = os.getenv("EXPIRED_NIM_KEYS", "")
        if env_expired:
            for k in env_expired.split(","):
                if k.strip():
                    self.invalid_keys.add(k.strip())

        if keys is not None:
            raw_keys = [str(k).strip() for k in keys if str(k).strip()]
        else:
            raw_env_keys = os.getenv("NIM_API_KEYS", "")
            if raw_env_keys:
                raw_keys = [k.strip() for k in raw_env_keys.split(",") if k.strip()]
            else:
                raw_keys = []

        # Auto-blacklist any keys whose SHA-256 hash matches known expired keys
        for k in raw_keys:
            if self.is_key_expired_or_invalid(k):
                self.invalid_keys.add(k)

        self.keys: List[str] = [k for k in raw_keys if k and k not in self.invalid_keys]
        self._index = 0
        self._penalties: Dict[str, float] = {}
        self.max_in_flight_per_key: int = 2
        self._in_flight: Dict[str, int] = {}
        self._last_used: Dict[str, float] = {}
        self._min_interval: float = 0.25  # seconds between calls on the SAME key
        self._lock = threading.RLock()
        self._async_lock: Optional[asyncio.Lock] = None
        self._async_condition: Optional[asyncio.Condition] = None
        self._async_conditions: Dict[int, asyncio.Condition] = {}
        self._notify_pending: Set[int] = set()
        self._notify_tasks: Set[asyncio.Task] = set()

    def set_keys(self, new_keys: List[str]) -> bool:
        """Thread-safely replace the active NIM key list (e.g., on sibling borrow/release). Returns True if changed."""
        cleaned = list(dict.fromkeys(
            str(k).strip()
            for k in (new_keys or [])
            if str(k).strip()
            and str(k).strip() not in self.invalid_keys
            and not self.is_key_expired_or_invalid(str(k).strip())
        ))
        with self._lock:
            if cleaned == self.keys:
                return False
            new_set = set(cleaned)
            # Prune removed keys' penalties & timestamps, but retain _in_flight until release_key() runs
            for old_k in list(self._penalties.keys()):
                if old_k not in new_set:
                    self._penalties.pop(old_k, None)
            for old_k in list(self._last_used.keys()):
                if old_k not in new_set:
                    self._last_used.pop(old_k, None)
            self.keys = cleaned
            self._index = (self._index % len(self.keys)) if self.keys else 0
        self._schedule_notify(wake_all=True)
        return True

    def _get_async_lock(self) -> asyncio.Lock:
        if self._async_lock is None:
            self._async_lock = asyncio.Lock()
        return self._async_lock

    def _get_async_condition(self) -> asyncio.Condition:
        loop_id = id(asyncio.get_running_loop())
        cond = self._async_conditions.get(loop_id)
        if cond is None:
            if len(self._async_conditions) > 16:
                self._async_conditions.clear()
            cond = asyncio.Condition()
            self._async_conditions[loop_id] = cond
            self._async_condition = cond
        return cond

    async def _notify_key_available(self, loop_id: int, wake_all: bool = False) -> None:
        try:
            cond = self._async_conditions.get(loop_id) or self._async_condition
            if cond is not None:
                async with cond:
                    if wake_all:
                        cond.notify_all()
                    else:
                        cond.notify(1)
        finally:
            self._notify_pending.discard(loop_id)

    def _schedule_notify(self, wake_all: bool = False) -> None:
        """Coalesced loop-safe wakeup without fire-and-forget task buildup or thundering herd."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop_id = id(loop)
        if loop_id not in self._async_conditions and self._async_condition is None:
            return
        if not wake_all and loop_id in self._notify_pending:
            return
        self._notify_pending.add(loop_id)
        task = loop.create_task(self._notify_key_available(loop_id, wake_all=wake_all))
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    def release_key(self, key: str) -> None:
        """
        Releases an in-flight reservation on a NIM key so it can be leased by other workers.
        """
        if not key:
            return
        with self._lock:
            if key in self._in_flight:
                self._in_flight[key] -= 1
                if self._in_flight[key] <= 0:
                    del self._in_flight[key]
        self._schedule_notify(wake_all=False)

    def get_total_keys(self) -> int:
        with self._lock:
            return len(self.keys)

    def get_active_keys_count(self) -> int:
        now = time.time()
        with self._lock:
            return sum(1 for k in self.keys if self._penalties.get(k, 0) <= now)

    @property
    def total_tokens(self) -> int:
        return self.get_total_keys()

    def mark_rate_limited(self, key: str, penalty_sec: float = 2.5, cooldown_seconds: Optional[float] = None) -> None:
        sec = cooldown_seconds if cooldown_seconds is not None else penalty_sec
        if key and key not in self.invalid_keys:
            with self._lock:
                self._penalties[key] = time.time() + sec
            logger.warning(f"NIM key ...{key[-6:]} penalized for {sec:.1f}s")

    def penalize_key(self, key: str, cooldown_seconds: float = 2.5) -> None:
        self.mark_rate_limited(key, penalty_sec=cooldown_seconds)

    def mark_invalid(self, key: str) -> None:
        """
        Permanently deactivates an invalid or expired NIM key so it is never used again.
        """
        if not key:
            return
        with self._lock:
            self.invalid_keys.add(key)
            self._in_flight.pop(key, None)
            if key in self.keys:
                self.keys.remove(key)
            if key in self._penalties:
                del self._penalties[key]
            if key in self._last_used:
                del self._last_used[key]
            if self.keys:
                self._index = self._index % len(self.keys)
            else:
                self._index = 0
        logger.warning(
            f"Permanently put NIM key ...{key[-6:]} to sleep (expired/invalid). "
            f"Active keys remaining: {len(self.keys)}"
        )

    def update_keys(self, new_keys: List[str]) -> int:
        """
        Dynamically updates the active key set (e.g. during fleet rebalancing).
        Preserves existing penalty states and in-flight tracking for surviving keys.
        Cleans up in-flight counters and penalties for keys that are no longer in the assigned shard.
        Returns the count of active keys after update.
        """
        with self._lock:
            cleaned = []
            for k in new_keys:
                k_str = str(k).strip()
                if k_str and k_str not in self.invalid_keys and not self.is_key_expired_or_invalid(k_str):
                    cleaned.append(k_str)

            # Clean up tracking for removed keys (retain _in_flight until active requests call release_key)
            new_key_set = set(cleaned)
            removed_keys = [k for k in self.keys if k not in new_key_set]
            for rk in removed_keys:
                self._last_used.pop(rk, None)
                self._penalties.pop(rk, None)

            self.keys = cleaned
            if self.keys:
                self._index = self._index % len(self.keys)
            else:
                self._index = 0
            count = len(self.keys)

        logger.info(f"NIMKeyManager keys updated dynamically to {count} keys.")
        self._schedule_notify(wake_all=True)
        return count

    async def validate_key(self, key: str, session: aiohttp.ClientSession) -> bool:
        """
        Probes a single NIM key against the Nvidia API models endpoint.
        """
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        }
        try:
            async with session.get(
                self.PREFLIGHT_URL,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
                ssl=False,
            ) as resp:
                if resp.status in (200, 201, 202):
                    return True
                elif resp.status in (401, 403):
                    self.mark_invalid(key)
                    return False
                elif resp.status == 429:
                    self.mark_rate_limited(key, penalty_sec=25.0)
                    return True
                else:
                    return True
        except Exception as e:
            logger.warning(f"Error probing NIM key ...{key[-6:]}: {e}. Retaining in pool.")
            return True

    async def validate_and_prune_all_keys(
        self, session: Optional[aiohttp.ClientSession] = None
    ) -> Dict[str, List[str]]:
        """
        Tests all available NIM keys at startup/restart.
        Permanently sleeps any invalid/expired keys (401/403).
        Returns a dict with 'valid' and 'invalid' key lists.
        """
        with self._lock:
            candidate_keys = list(self.keys)

        if not candidate_keys:
            logger.warning("No NIM keys available to validate.")
            return {"valid": [], "invalid": list(self.invalid_keys)}

        logger.info(f"Pre-flight testing {len(candidate_keys)} NIM keys...")

        should_close_session = False
        active_session = session
        if active_session is None:
            active_session = aiohttp.ClientSession()
            should_close_session = True

        valid_list = []
        invalid_list = []

        try:
            tasks = [self.validate_key(k, active_session) for k in candidate_keys]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for k, res in zip(candidate_keys, results):
                if res is True:
                    valid_list.append(k)
                else:
                    invalid_list.append(k)
        finally:
            if should_close_session:
                await active_session.close()

        logger.info(
            f"NIM key pre-flight audit complete: {len(valid_list)} valid, "
            f"{len(invalid_list)} put to permanent sleep."
        )
        return {"valid": valid_list, "invalid": invalid_list}

    def validate_and_prune_all_keys_sync(self) -> Dict[str, List[str]]:
        """
        Synchronous wrapper for validate_and_prune_all_keys.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(asyncio.run, self.validate_and_prune_all_keys())
                return future.result()
        else:
            return asyncio.run(self.validate_and_prune_all_keys())

    def get_next_key(self) -> str:
        with self._lock:
            if not self.keys:
                return ""

            now = time.time()
            n = len(self.keys)

            # Pass 1: find a key under capacity, not penalized, and respecting min_interval
            for _ in range(n):
                key = self.keys[self._index % n]
                self._index = (self._index + 1) % n
                if key not in self.invalid_keys and self._penalties.get(key, 0) <= now:
                    if self._in_flight.get(key, 0) < self.max_in_flight_per_key:
                        last_t = self._last_used.get(key, 0)
                        if now - last_t >= self._min_interval:
                            self._in_flight[key] = self._in_flight.get(key, 0) + 1
                            self._last_used[key] = now
                            return key

            # Pass 2: any key under capacity
            available_under_capacity = [
                k for k in self.keys
                if k not in self.invalid_keys
                and self._penalties.get(k, 0) <= now
                and self._in_flight.get(k, 0) < self.max_in_flight_per_key
            ]
            if available_under_capacity:
                chosen = min(available_under_capacity, key=lambda k: self._last_used.get(k, 0))
                self._in_flight[chosen] = self._in_flight.get(chosen, 0) + 1
                self._last_used[chosen] = now
                return chosen

            return ""

    async def get_next_key_async(self, timeout: float = 60.0):
        """
        Leases a NIM key with controlled concurrency (up to max_in_flight_per_key)
        and rate-limiting / penalty awareness.
        If all keys are at capacity or penalized, waits on async condition until a key is released.
        """
        cond = self._get_async_condition()
        start_time = time.time()

        while time.time() - start_time < timeout:
            async with cond:
                now = time.time()
                with self._lock:
                    if not self.keys:
                        return "", 0.0

                    n = len(self.keys)

                    # Pass 1: key not penalized, under capacity, respecting min_interval
                    for _ in range(n):
                        key = self.keys[self._index % n]
                        self._index = (self._index + 1) % n
                        if key not in self.invalid_keys and self._penalties.get(key, 0) <= now:
                            if self._in_flight.get(key, 0) < self.max_in_flight_per_key:
                                last_t = self._last_used.get(key, 0)
                                if now - last_t >= self._min_interval:
                                    self._in_flight[key] = self._in_flight.get(key, 0) + 1
                                    self._last_used[key] = now
                                    return key, 0.0

                    # Pass 2: free keys that are under capacity but used recently (< min_interval)
                    available_under_capacity = [
                        k for k in self.keys
                        if k not in self.invalid_keys
                        and self._penalties.get(k, 0) <= now
                        and self._in_flight.get(k, 0) < self.max_in_flight_per_key
                    ]
                    if available_under_capacity:
                        earliest_key = min(available_under_capacity, key=lambda k: self._last_used.get(k, 0))
                        wait_time = max(0.05, self._min_interval - (now - self._last_used.get(earliest_key, 0)))
                        self._in_flight[earliest_key] = self._in_flight.get(earliest_key, 0) + 1
                        self._last_used[earliest_key] = now + wait_time
                        return earliest_key, wait_time

                    # Pass 3: All keys are either currently at capacity or penalized
                    valid_candidates = [k for k in self.keys if k not in self.invalid_keys]
                    if not valid_candidates:
                        return "", 0.0

                    # Calculate minimum wait until next penalty expires or default wait
                    penalized = [self._penalties[k] for k in valid_candidates if self._penalties.get(k, 0) > now]
                    min_wait = max(0.05, min(penalized) - now) if penalized else 1.0

                # Release lock and wait for release_key notification or penalty expiration
                wait_sec = min(min_wait, 1.0)
                try:
                    await asyncio.wait_for(cond.wait(), timeout=wait_sec)
                except asyncio.TimeoutError:
                    pass

        return "", 0.0

    def get_key(self) -> str:
        return self.get_next_key()

    @classmethod
    def from_env(cls) -> "NIMKeyManager":
        return cls()

    @classmethod
    def for_sheet(
        cls,
        sheet_num: int,
        total_sheets: Optional[int] = None,
        keys: Optional[List[str]] = None
    ) -> "NIMKeyManager":
        eff_total = total_sheets if total_sheets is not None else get_fleet_sheet_count()
        sharded = get_sharded_nim_keys(sheet_num, total_sheets=eff_total, keys=keys)
        logger.info(
            f"Initialized dedicated NIMKeyManager for Sheet {sheet_num}/{eff_total} "
            f"with {len(sharded)} isolated keys (0 cross-process collisions)."
        )
        return cls(keys=sharded)


def get_combined_nim_keys_from_env() -> List[str]:
    """
    Collects deduplicated NIM keys across `NIM_API_KEYS` and Operations stage-specific pools
    (`NIM_SD_LD_API_KEYS`, `NIM_IF_API_KEYS`, `NIM_FEED_API_KEYS`, `NIM_FEED_GENERATION_API_KEYS`).
    """
    env_vars = (
        "NIM_API_KEYS",
        "NIM_SD_LD_API_KEYS",
        "NIM_IF_API_KEYS",
        "NIM_FEED_API_KEYS",
        "NIM_FEED_GENERATION_API_KEYS",
    )
    return list(dict.fromkeys(
        k.strip()
        for env_name in env_vars
        for k in os.getenv(env_name, "").split(",")
        if k.strip()
    ))


def resolve_host_identity() -> str:
    """Resolve current desktop identity ('Desktop-5080', 'Desktop-5321', 'Device-Vishnu', or 'Desktop-Local')."""
    try:
        node = os.uname().nodename
    except Exception:
        node = ""
    combined = " ".join([
        os.getenv("WORKER_IDENTITY", ""),
        os.getenv("FLEET_HOST_ID", ""),
        node,
        os.getenv("USER", ""),
        os.getenv("USERNAME", ""),
    ]).lower()
    if "532" in combined:
        return "Desktop-5321"
    if "508" in combined:
        return "Desktop-5080"
    if "vishnu" in combined:
        return "Device-Vishnu"
    return os.getenv("WORKER_IDENTITY", "").strip() or "Desktop-Local"


def get_local_fleet_sheets() -> List[int]:
    """
    Resolve which sheet numbers (1..4) this host should run from a shared `.env`.
    - When `FLEET_SHEETS=auto` (or blank): uses `FLEET_SHEETS_5080` ('1,2'), `FLEET_SHEETS_5321` ('3,4'),
      or `FLEET_SHEETS_VISHNU` ('1,2,3,4') according to `resolve_host_identity()`.
    - When `FLEET_SHEETS` explicitly lists sheet numbers (e.g. '1,2' or '3'), parses them directly.
    """
    from common.sheet_registry import ensure_env_loaded
    ensure_env_loaded()
    raw = os.getenv("FLEET_SHEETS", "").strip().lower()
    if not raw or raw == "auto":
        ident = resolve_host_identity()
        if ident == "Desktop-5080":
            raw = os.getenv("FLEET_SHEETS_5080", "1,2")
        elif ident == "Desktop-5321":
            raw = os.getenv("FLEET_SHEETS_5321", "3,4")
        elif ident == "Device-Vishnu":
            raw = os.getenv("FLEET_SHEETS_VISHNU", "1,2,3,4")
        else:
            raw = "1,2,3,4"
    elif raw == "4":
        return [1, 2, 3, 4]
    out: List[int] = []
    for part in str(raw).split(","):
        p = part.strip()
        if p.isdigit() and 1 <= int(p) <= 4 and int(p) not in out:
            out.append(int(p))
    return out or [1, 2, 3, 4]


def get_fleet_sheet_count() -> int:
    """Returns cluster-wide active fleet sheet count (4 when FLEET_SHEETS is 'auto' or comma-separated)."""
    raw = os.getenv("FLEET_SHEETS", "").strip()
    if raw.isdigit():
        return max(1, min(4, int(raw)))
    return 4


def get_fleet_role() -> str:
    """Detects fleet role ('main' or 'nim') from FLEET_ROLE env or hostname."""
    role = os.getenv("FLEET_ROLE", "").strip().lower()
    if role in ("main", "nim"):
        return role
    hostname = os.uname().nodename.lower()
    if any(tag in hostname for tag in ("9048", "048")):
        return "nim"
    if any(tag in hostname for tag in ("5080", "508", "5321", "532")):
        return "main"
    return ""


def filter_keys_for_fleet_role(valid_keys: List[str]) -> List[str]:
    """
    Partitions NIM keys according to fleet allocation:
    - Main fleet: receives the first MAIN_FLEET_MAX_NIM_KEYS keys (default 40).
    - NIM fleet: receives all remaining keys when reading from a shared pool (>40 keys),
      or all keys directly when .env is already physically isolated (<=40 keys).
    """
    role = get_fleet_role()
    max_main_keys_raw = os.getenv("MAIN_FLEET_MAX_NIM_KEYS", "40").strip()
    max_main_keys = int(max_main_keys_raw) if max_main_keys_raw.isdigit() else 40

    if role == "main":
        return valid_keys[:max_main_keys]
    elif role == "nim":
        if len(valid_keys) > 40:
            return valid_keys[max_main_keys:]
        return valid_keys
    return valid_keys


def get_sharded_nim_keys(
    sheet_num: int,
    total_sheets: Optional[int] = None,
    keys: Optional[List[str]] = None,
    invalid_keys: Optional[Set[str]] = None
) -> List[str]:
    """
    Partitions the full NIM key pool into balanced, interleaved subsets for each sheet.
    Filters out permanently expired/invalid keys (e.g. 401/403).
    Uses round-robin interleaving so that fast and slow keys are distributed evenly across
    all sheets, completely avoiding clustered stalling.
    Ensures 0 key collision across parallel sheet processes.
    """
    eff_total = total_sheets if total_sheets is not None else get_fleet_sheet_count()
    if sheet_num < 1 or sheet_num > eff_total:
        raise ValueError(f"sheet_num must be between 1 and {eff_total}, got {sheet_num}")

    if keys is not None:
        raw_keys = [str(k).strip() for k in keys if str(k).strip()]
    else:
        raw_env = os.getenv("NIM_API_KEYS", "")
        if raw_env:
            raw_keys = [k.strip() for k in raw_env.split(",") if k.strip()]
        else:
            raw_keys = []

    if not raw_keys:
        return []

    bad_keys = set(invalid_keys or [])
    valid_candidates = [
        k for k in raw_keys
        if k and k not in bad_keys and not NIMKeyManager.is_key_expired_or_invalid(k)
    ]
    if not valid_candidates:
        valid_candidates = [k for k in raw_keys if k]

    # Partition based on fleet role (main fleet gets 10 keys; NIM fleet gets remaining 39 keys)
    valid_candidates = filter_keys_for_fleet_role(valid_candidates)

    # Interleaved round-robin distribution across eff_total sheets:
    # When FLEET_SHEETS=1, Sheet 1 receives 100% of valid keys.
    assigned = [k for idx, k in enumerate(valid_candidates) if idx % eff_total == (sheet_num - 1)]
    return assigned


def split_nim_keys_for_stages(
    keys: List[str],
    summary_ratio: float = 0.6,
) -> tuple[List[str], List[str]]:
    """
    Partitions a pool of NIM keys into two disjoint sub-pools:
    1. summary_keys (default 60% of keys) for Stage 1 Summarization.
    2. if_keys (default 40% of keys) for Stage 2 Industry Funnel Prediction.

    Ensures 0 key collision between Summarization workers and Industry Funnel workers.
    """
    clean_keys = [str(k).strip() for k in keys if str(k).strip()]
    total = len(clean_keys)
    if total <= 1:
        return clean_keys, list(clean_keys)

    num_summary = max(1, min(total - 1, round(total * summary_ratio)))
    summary_keys = clean_keys[:num_summary]
    if_keys = clean_keys[num_summary:]
    return summary_keys, if_keys


def split_nim_keys_for_3_stages(
    keys: List[str],
) -> tuple[List[str], List[str], List[str]]:
    """
    Partitions a pool of NIM keys into three disjoint sub-pools:
    1. summary_keys (e.g. 14 keys when total=40) for Stage 1 Summarization.
    2. if_keys (e.g. 13 keys when total=40) for Stage 2 Industry Funnel Prediction.
    3. feed_keys (e.g. 13 keys when total=40) for Stage 3 Feed Prediction.

    Ensures 0 key collision across all 3 concurrent NIM pipeline stages.
    """
    clean_keys = [str(k).strip() for k in keys if str(k).strip()]
    total = len(clean_keys)
    if total <= 2:
        return clean_keys, list(clean_keys), list(clean_keys)

    base = total // 3
    rem = total % 3
    n_summary = base + (1 if rem > 0 else 0)
    n_if = base + (1 if rem > 1 else 0)
    n_feed = total - n_summary - n_if

    summary_keys = clean_keys[:n_summary]
    if_keys = clean_keys[n_summary:n_summary + n_if]
    feed_keys = clean_keys[n_summary + n_if:]
    return summary_keys, if_keys, feed_keys


def get_all_nim_keys(
    keys: Optional[List[str]] = None,
    invalid_keys: Optional[Set[str]] = None
) -> List[str]:
    """
    Returns all valid, unexpired NIM keys in the fleet pool.
    Filters out permanently expired/invalid keys (e.g. 401/403).
    """
    if keys is not None:
        raw_keys = [str(k).strip() for k in keys if str(k).strip()]
    else:
        raw_env = os.getenv("NIM_API_KEYS", "")
        if raw_env:
            raw_keys = [k.strip() for k in raw_env.split(",") if k.strip()]
        else:
            raw_keys = []

    if not raw_keys:
        return []

    bad_keys = set(invalid_keys or [])
    valid_candidates = [
        k for k in raw_keys
        if k and k not in bad_keys and not NIMKeyManager.is_key_expired_or_invalid(k)
    ]
    if not valid_candidates:
        valid_candidates = [k for k in raw_keys if k]

    # Partition based on fleet role (main fleet gets 10 keys; NIM fleet gets remaining 39 keys)
    return filter_keys_for_fleet_role(valid_candidates)


def _load_single_sheet_nim_keys(stage: str, sheet_num: int) -> List[str]:
    """Load strictly dedicated NVIDIA NIM keys for one sheet & stage (SD_LD, IF, FEED, or CDP)."""
    st = str(stage or "").strip().upper()
    dedicated = _parse_csv_env(f"SHEET{sheet_num}_NIM_{st}_API_KEYS")
    if dedicated:
        return [k for k in dedicated if not NIMKeyManager.is_key_expired_or_invalid(k)]

    # Fallback: deterministic 4-way shard of legacy stage pool
    if st == "CDP":
        def _nk_sort(name: str) -> int:
            try:
                return int(name.split("_")[-1])
            except Exception:
                return 999
        nk_names = sorted(
            [k for k in os.environ if k.startswith("NVIDIA_KEY_") and os.environ[k].strip()],
            key=_nk_sort,
        )
        pool = list(dict.fromkeys(os.environ[k].strip() for k in nk_names))
    else:
        pool = _parse_csv_env(f"NIM_{st}_API_KEYS")
    if not pool:
        return []
    return list(get_sharded_nim_keys(sheet_num, total_sheets=4, keys=pool))


def get_sheet_nim_keys(
    stage: str,
    sheet_num: Optional[int] = None,
    include_idle_sibling: bool = True,
    root_dir: Optional[str] = None,
) -> List[str]:
    """
    Returns dedicated NVIDIA NIM keys for `stage` ('SD_LD', 'IF', 'FEED', 'CDP') on `sheet_num`.
    When the sibling sheet on the same desktop is idle/stopped and include_idle_sibling=True,
    temporarily borrows the sibling's keys for that stage.
    """
    s_num = get_active_sheet_num(sheet_num)
    st = str(stage or "").strip().upper()
    if s_num is None:
        if st == "CDP":
            def _nk_sort(name: str) -> int:
                try:
                    return int(name.split("_")[-1])
                except Exception:
                    return 999
            nk_names = sorted(
                [k for k in os.environ if k.startswith("NVIDIA_KEY_") and os.environ[k].strip()],
                key=_nk_sort,
            )
            return list(dict.fromkeys(os.environ[k].strip() for k in nk_names))
        return _parse_csv_env(f"NIM_{st}_API_KEYS")

    keys = list(_load_single_sheet_nim_keys(st, s_num))
    if include_idle_sibling:
        for sib in get_idle_sibling_sheets(s_num, root_dir=root_dir):
            keys.extend(_load_single_sheet_nim_keys(st, sib))
    return list(dict.fromkeys(keys))


def get_sheet_all_nim_keys(
    sheet_num: Optional[int] = None,
    include_idle_sibling: bool = True,
    root_dir: Optional[str] = None,
) -> List[str]:
    """Returns deduplicated union of SD_LD, IF, FEED, and CDP NVIDIA keys for this sheet (+ idle sibling)."""
    all_keys: List[str] = []
    for st in ("SD_LD", "IF", "FEED", "CDP"):
        all_keys.extend(
            get_sheet_nim_keys(
                st,
                sheet_num=sheet_num,
                include_idle_sibling=include_idle_sibling,
                root_dir=root_dir,
            )
        )
    return list(dict.fromkeys(all_keys))


def sync_sheet_key_managers(
    sheet_num: int,
    tracxn_km: Optional[TracxnKeyManager] = None,
    nim_stage_managers: Optional[Dict[str, NIMKeyManager]] = None,
    combined_nim_km: Optional[NIMKeyManager] = None,
    root_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Reconciles active Tracxn & NIM key managers with the live state of same-desktop sibling sheets.
    Computes idle_siblings ONCE per call (instead of 9x repeated disk scans).
    - Sibling idle/stopped -> borrows sibling's keys for maximum throughput.
    - Sibling running -> immediately releases borrowed keys so there is ZERO cross-sheet collision.
    """
    idle_sibs = get_idle_sibling_sheets(sheet_num, root_dir=root_dir)
    active_sheets = [sheet_num] + [s for s in idle_sibs if s != sheet_num]
    changed = False

    if tracxn_km is not None:
        desired_tc: List[str] = []
        for s_id in active_sheets:
            desired_tc.extend(_load_single_sheet_tracxn_tokens(s_id))
        desired_tc = list(dict.fromkeys(desired_tc))
        if desired_tc and tracxn_km.set_tokens(desired_tc):
            changed = True

    stage_cache: Dict[str, List[str]] = {}
    if nim_stage_managers:
        for stage_name, mgr in nim_stage_managers.items():
            if mgr is None:
                continue
            st_upper = str(stage_name or "").strip().upper()
            desired_stage: List[str] = []
            for s_id in active_sheets:
                desired_stage.extend(_load_single_sheet_nim_keys(st_upper, s_id))
            desired_stage = list(dict.fromkeys(desired_stage))
            stage_cache[st_upper] = desired_stage
            if desired_stage and mgr.set_keys(desired_stage):
                changed = True

    if combined_nim_km is not None:
        desired_all: List[str] = []
        for st_upper in ("SD_LD", "IF", "FEED", "CDP"):
            if st_upper in stage_cache:
                desired_all.extend(stage_cache[st_upper])
            else:
                for s_id in active_sheets:
                    desired_all.extend(_load_single_sheet_nim_keys(st_upper, s_id))
        desired_all = list(dict.fromkeys(desired_all))
        if desired_all and combined_nim_km.set_keys(desired_all):
            changed = True

    if changed:
        logger.info(
            f"🔄 [Sheet{sheet_num} Key Sync] idle_siblings={idle_sibs} | "
            f"Tracxn={len(tracxn_km.tokens) if tracxn_km else '-'} | "
            f"CombinedNIM={len(combined_nim_km.keys) if combined_nim_km else '-'}"
        )

    return {
        "sheet_num": sheet_num,
        "idle_siblings": idle_sibs,
        "changed": changed,
    }
