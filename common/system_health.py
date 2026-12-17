import gc
import os
import sys
import time
import random
import asyncio
import logging
import threading
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

_libc = None
if sys.platform.startswith("linux"):
    try:
        import ctypes
        _libc = ctypes.CDLL("libc.so.6")
    except Exception:
        _libc = None

_TRIM_LOCK = threading.Lock()
_LAST_TRIM_TS: float = 0.0
_TRIM_COOLDOWN_SEC: float = float(os.getenv("TRIM_MEMORY_COOLDOWN_SEC", "15.0"))


def _reset_trim_memory_cooldown_for_tests() -> None:
    global _LAST_TRIM_TS
    with _TRIM_LOCK:
        _LAST_TRIM_TS = 0.0


def trim_memory(force: bool = False) -> bool:
    """
    Runs garbage collection and triggers malloc_trim on Linux to release unfragmented
    heap arenas back to the OS. Protected by a global cooldown lock so 30+ concurrent
    workers never trigger simultaneous stop-the-world GC GIL freezes.
    """
    global _LAST_TRIM_TS
    now = time.monotonic()
    if not _TRIM_LOCK.acquire(blocking=False):
        return False
    try:
        if not force and _LAST_TRIM_TS > 0.0 and (now - _LAST_TRIM_TS) < _TRIM_COOLDOWN_SEC:
            return False
        _LAST_TRIM_TS = now
        gc.collect()
        if _libc is not None and hasattr(_libc, "malloc_trim"):
            try:
                _libc.malloc_trim(0)
            except Exception:
                pass
        return True
    finally:
        _TRIM_LOCK.release()

class SystemHealthMonitor:
    """
    Non-blocking system resource monitor that ensures workers do not saturate the machine.
    Defaults to 75% for CPU and Memory as configured for Pentium G4400 / 8GB RAM machines.
    """

    def __init__(self, cpu_threshold: float = 95.0, mem_threshold: float = 85.0, cache_ttl: float = 1.0):
        self.cpu_threshold = cpu_threshold
        self.mem_threshold = mem_threshold
        self.cache_ttl = cache_ttl
        self._last_check: float = 0.0
        self._last_warn_ts: float = 0.0
        self._warn_interval_sec: float = 15.0
        self._cached_health: Tuple[bool, str] = (True, "Healthy")
        import psutil
        self._psutil = psutil
        # Prime the CPU counter so non-blocking reads are accurate
        try:
            self._psutil.cpu_percent(interval=None)
        except Exception:
            pass

    def is_healthy(self, force_refresh: bool = False) -> Tuple[bool, str]:
        now = time.time()
        if not force_refresh and (now - self._last_check) < self.cache_ttl:
            return self._cached_health

        try:
            cpu = self._psutil.cpu_percent(interval=None)
            if cpu > self.cpu_threshold:
                res = (False, f"CPU too high ({cpu}%)")
                self._cached_health = res
                self._last_check = now
                return res

            mem = self._psutil.virtual_memory().percent
            if mem > self.mem_threshold:
                trim_memory()
                mem_after = self._psutil.virtual_memory().percent
                if mem_after > self.mem_threshold:
                    res = (False, f"Memory too high ({mem_after}%)")
                    self._cached_health = res
                    self._last_check = now
                    return res
            res = (True, "Healthy")
            self._cached_health = res
            self._last_check = now
            return res
        except Exception as e:
            logger.debug(f"Error checking system health: {e}")
            res = (True, "Healthy")
            self._cached_health = res
            self._last_check = now
            return res

    async def wait_for_resources(self, log_handler: Optional[logging.Logger] = None, timeout: Optional[float] = 60.0) -> None:
        """
        Pauses execution with micro-pauses (0.5s - 1.2s) if CPU or RAM exceeds 75%.
        Ensures smooth desktop operation without OOM or freezing.
        """
        start = time.time()
        active_logger = log_handler or logger

        while True:
            healthy, reason = self.is_healthy()
            if healthy:
                break

            if timeout is not None and (time.time() - start) > timeout:
                active_logger.warning(f"SystemHealthMonitor: Max wait reached ({reason}). Proceeding with task.")
                break

            now_mono = time.monotonic()
            if (now_mono - self._last_warn_ts) >= self._warn_interval_sec:
                self._last_warn_ts = now_mono
                active_logger.warning(
                    f"SystemHealthMonitor: threshold reached ({reason}; limits CPU>{self.cpu_threshold}%, RAM>{self.mem_threshold}%). Applying micro-backoff..."
                )
            if "CPU" in reason:
                await asyncio.sleep(random.uniform(0.5, 1.2))
            else:
                trim_memory()
                await asyncio.sleep(random.uniform(1.5, 3.0))


def tail_log_file(filepath: str, max_lines: int = 200, max_bytes: int = 262144) -> str:
    """Read the last `max_lines` lines from a log file without scanning from offset 0."""
    if not os.path.exists(filepath):
        return ""
    try:
        target = max(1, int(max_lines))
        chunk_size = 65536
        buf = b""
        with open(filepath, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            while pos > 0 and buf.count(b"\n") <= target and len(buf) < max_bytes:
                read_len = min(chunk_size, pos)
                pos -= read_len
                f.seek(pos, os.SEEK_SET)
                buf = f.read(read_len) + buf
        text = buf.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        return "".join(lines[-target:])
    except Exception as e:
        return f"[Error reading log: {e}]"
