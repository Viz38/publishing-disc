"""System hygiene, process-group termination, log rotation, and stale /tmp sweep helpers.

Shared by Sheet1..4/api.py, pipeline_engine.py, and advance_precrawl.py to keep
tmpfs RAM-disks (<5%), log files, and browser child processes strictly bounded.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import time
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("SystemHygiene")

_STALE_DIR_PREFIXES = (
    "playwright_chromiumdev_profile-",
    "playwright_firefoxdev_profile-",
    "playwright-artifacts-",
)
_STALE_FILE_PREFIXES = (
    "tmpaddon-",
    "tmp",
)
_ORPHAN_BROWSER_TOKENS = (
    "camoucat-bin",
    "camoufox",
    "playwright/driver/node",
    "headless_shell",
    "chrome-headless",
    "chromium",
)


def build_rotating_file_handler(
    filepath: str,
    max_bytes: int = 50 * 1024 * 1024,
    backup_count: int = 3,
    encoding: str = "utf-8",
) -> RotatingFileHandler:
    """Creates a bounded RotatingFileHandler so api.logs/discovery.log never grow unboundedly."""
    parent = os.path.dirname(os.path.abspath(filepath))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return RotatingFileHandler(
        filepath,
        mode="a",
        maxBytes=max(1024, int(max_bytes)),
        backupCount=max(1, int(backup_count)),
        encoding=encoding,
    )


def _is_owned_by_current_user(st: os.stat_result) -> bool:
    try:
        return st.st_uid == os.getuid()
    except AttributeError:
        return True


def _matches_stale_temp_name(name: str, is_dir: bool) -> bool:
    if is_dir:
        return name.startswith(_STALE_DIR_PREFIXES)
    if name.startswith("tmpaddon-"):
        return True
    # Python tempfile.NamedTemporaryFile / mkstemp artifacts: tmp<8-char-alnum_>
    if name.startswith("tmp") and 8 <= len(name) <= 18 and "." not in name:
        return True
    return False


def sweep_stale_temp_artifacts(
    dirs: Optional[Iterable[str]] = None,
    max_age_minutes: float = 60.0,
) -> Dict[str, Any]:
    """Safely removes stale Playwright/Camoufox profile dirs and old temp files older than max_age_minutes.

    Never touches active/recent profiles (< max_age_minutes), unrelated files, or files owned by other users.
    """
    target_dirs: List[str] = []
    if dirs is not None:
        target_dirs = [str(d) for d in dirs if d]
    else:
        for cand in ("/tmp", os.environ.get("TMPDIR", "")):
            if cand and cand not in target_dirs:
                target_dirs.append(cand)

    cutoff = time.time() - (max(1.0, float(max_age_minutes)) * 60.0)
    removed_count = 0
    errors = 0

    for d in target_dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            with os.scandir(d) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if not _is_owned_by_current_user(st):
                            continue
                        if st.st_mtime >= cutoff:
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if not _matches_stale_temp_name(entry.name, is_dir=is_dir):
                            continue
                        if is_dir:
                            shutil.rmtree(entry.path, ignore_errors=False)
                        else:
                            os.unlink(entry.path)
                        removed_count += 1
                    except FileNotFoundError:
                        continue
                    except Exception:
                        errors += 1
        except Exception as exc:
            logger.debug(f"Temp sweep skipped {d}: {exc}")

    if removed_count > 0:
        logger.info(
            f"🧹 [SystemHygiene] Swept {removed_count} stale temp artifacts (> {max_age_minutes:.0f}m old)."
        )
    return {"removed_count": removed_count, "errors": errors}


def reap_orphaned_browsers(min_age_minutes: float = 30.0) -> int:
    """Terminates reparented (ppid==1) browser/driver processes owned by current user older than min_age_minutes."""
    reaped = 0
    try:
        import psutil
    except Exception:
        return 0

    now = time.time()
    min_age_sec = max(60.0, float(min_age_minutes) * 60.0)
    try:
        my_uid = os.getuid()
    except AttributeError:
        my_uid = None

    for proc in psutil.process_iter(["pid", "ppid", "uids", "create_time", "cmdline", "name"]):
        try:
            info = proc.info
            if info.get("ppid") != 1:
                continue
            if my_uid is not None:
                uids = info.get("uids")
                if uids is not None and getattr(uids, "real", None) != my_uid:
                    continue
            ctime = float(info.get("create_time") or now)
            if (now - ctime) < min_age_sec:
                continue
            cmd = " ".join(info.get("cmdline") or [info.get("name") or ""]).lower()
            if not any(tok in cmd for tok in _ORPHAN_BROWSER_TOKENS):
                continue
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except psutil.TimeoutExpired:
                proc.kill()
            reaped += 1
        except Exception:
            continue

    if reaped > 0:
        logger.warning(f"🧹 [SystemHygiene] Reaped {reaped} orphaned browser/driver process(es) (ppid=1, >{min_age_minutes:.0f}m).")
    return reaped


def terminate_process_group(pid: Optional[int], grace_sec: float = 3.0) -> bool:
    """Terminates a child process AND its entire process group (Node/Playwright/Camoufox children).

    Sends SIGTERM first, waits up to `grace_sec` for exit, then escalates to SIGKILL.
    """
    if not pid or pid <= 0:
        return False
    pgid = None
    try:
        pgid = os.getpgid(pid)
    except Exception:
        pgid = None

    # Never signal our own process group!
    try:
        my_pgid = os.getpgid(0)
        if pgid == my_pgid:
            pgid = None
    except Exception:
        pass

    sent = False
    try:
        if pgid is not None and hasattr(os, "killpg"):
            os.killpg(pgid, signal.SIGTERM)
            sent = True
        else:
            os.kill(pid, signal.SIGTERM)
            sent = True
    except ProcessLookupError:
        return True
    except Exception:
        try:
            os.kill(pid, signal.SIGTERM)
            sent = True
        except Exception:
            return False

    deadline = time.monotonic() + max(0.0, float(grace_sec))
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.1)

    try:
        if pgid is not None and hasattr(os, "killpg"):
            os.killpg(pgid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except Exception:
        pass
    return sent


def run_periodic_hygiene(
    root_dir: Optional[str] = None,
    max_age_minutes: float = 60.0,
    orphan_min_age_minutes: float = 30.0,
    include_storage_cleanup: bool = False,
    retention_days: int = 7,
) -> Dict[str, Any]:
    """Runs temp sweep + orphan browser reaping (+ optional 7-day storage cleanup) synchronously (call via to_thread)."""
    dirs: List[str] = ["/tmp"]
    env_tmp = os.environ.get("TMPDIR", "").strip()
    if env_tmp and env_tmp not in dirs:
        dirs.append(env_tmp)
    if root_dir:
        repo_tmp = os.path.join(root_dir, ".tmp")
        if repo_tmp not in dirs:
            dirs.append(repo_tmp)

    sweep_res = sweep_stale_temp_artifacts(dirs=dirs, max_age_minutes=max_age_minutes)
    reaped = reap_orphaned_browsers(min_age_minutes=orphan_min_age_minutes)
    storage_cleaned = False
    if include_storage_cleanup and root_dir:
        try:
            from common.storage_cleaner import clean_old_storage
            clean_old_storage(root_dir, retention_days=retention_days)
            storage_cleaned = True
        except Exception as exc:
            logger.debug(f"clean_old_storage skipped: {exc}")
    return {
        "removed_temp": sweep_res.get("removed_count", 0),
        "reaped_browsers": reaped,
        "storage_cleaned": storage_cleaned,
    }
