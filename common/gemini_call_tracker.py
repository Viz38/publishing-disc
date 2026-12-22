"""Thread-safe, atomic daily Gemini API call counter persisted per sheet.

Stores `<base_dir>/Logs/gemini_calls_YYYY-MM-DD.json` so restarts never lose counts
and the v1 MIS Snapshot API can expose exact per-sheet Gemini API call totals.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("GeminiCallTracker")
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_LOCK = threading.Lock()
_KNOWN_TYPES = ("if_pred", "if_val", "feed_pred", "feed_check", "direct", "other")

_STATE: Dict[str, Any] = {
    "base_dir": "",
    "date_iso": "",
    "total_calls": 0,
    "by_type": {k: 0 for k in _KNOWN_TYPES},
    "dirty_since_flush": 0,
    "last_flush_ts": 0.0,
}

_FLUSH_EVERY_CALLS = 10
_FLUSH_INTERVAL_SEC = 10.0


def _current_logical_date_iso() -> str:
    now_ist = datetime.datetime.now(_IST)
    today_iso = now_ist.strftime("%Y-%m-%d")
    try:
        from common.mis_snapshot_api import resolve_mis_snapshot_date
        return resolve_mis_snapshot_date(today_iso, now_ist=now_ist)
    except Exception:
        if 0 <= now_ist.hour < 6:
            return (now_ist - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        return today_iso


def _tracker_path(base_dir: str, date_iso: str) -> str:
    ldir = os.path.join(base_dir, "Logs")
    os.makedirs(ldir, exist_ok=True)
    return os.path.join(ldir, f"gemini_calls_{date_iso}.json")


def _load_file_unlocked(base_dir: str, date_iso: str) -> Dict[str, Any]:
    path = _tracker_path(base_dir, date_iso)
    by_type = {k: 0 for k in _KNOWN_TYPES}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                raw_bt = data.get("by_type") or {}
                for k, v in raw_bt.items():
                    by_type[str(k)] = int(v or 0)
                return {
                    "date_iso": date_iso,
                    "total_calls": int(data.get("total_calls") or sum(by_type.values())),
                    "by_type": by_type,
                    "updated_at_ist": str(data.get("updated_at_ist") or ""),
                }
        except Exception as e:
            logger.warning(f"Could not read Gemini call tracker {path}: {e}")
    return {
        "date_iso": date_iso,
        "total_calls": 0,
        "by_type": by_type,
        "updated_at_ist": "",
    }


def _flush_unlocked(force: bool = False) -> None:
    base_dir = _STATE["base_dir"]
    date_iso = _STATE["date_iso"]
    if not base_dir or not date_iso:
        return
    now_ts = time.monotonic()
    if not force:
        if _STATE["dirty_since_flush"] == 0:
            return
        if _STATE["dirty_since_flush"] < _FLUSH_EVERY_CALLS and (now_ts - _STATE["last_flush_ts"]) < _FLUSH_INTERVAL_SEC:
            return
    payload = {
        "date_iso": date_iso,
        "total_calls": int(_STATE["total_calls"]),
        "by_type": {k: int(v) for k, v in _STATE["by_type"].items()},
        "updated_at_ist": datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST"),
    }
    try:
        path = _tracker_path(base_dir, date_iso)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        _STATE["dirty_since_flush"] = 0
        _STATE["last_flush_ts"] = now_ts
    except Exception as e:
        logger.warning(f"Could not flush Gemini call tracker: {e}")


def init_gemini_call_tracker(base_dir: str, date_iso: Optional[str] = None) -> Dict[str, Any]:
    """Initializes or switches the tracker to `base_dir` and loads existing counts for today."""
    if not base_dir:
        return get_gemini_call_stats()
    target_date = date_iso or _current_logical_date_iso()
    with _LOCK:
        if _STATE["base_dir"] and _STATE["dirty_since_flush"] > 0:
            _flush_unlocked(force=True)
        loaded = _load_file_unlocked(base_dir, target_date)
        _STATE["base_dir"] = base_dir
        _STATE["date_iso"] = target_date
        _STATE["total_calls"] = int(loaded["total_calls"])
        _STATE["by_type"] = dict(loaded["by_type"])
        _STATE["dirty_since_flush"] = 0
        _STATE["last_flush_ts"] = time.monotonic()
        return {
            "date_iso": target_date,
            "total_calls": int(_STATE["total_calls"]),
            "by_type": dict(_STATE["by_type"]),
            "updated_at_ist": loaded.get("updated_at_ist", ""),
        }


def record_gemini_call(call_type: str = "other", count: int = 1, base_dir: Optional[str] = None) -> int:
    """Increments the daily Gemini API call counter and returns the new total."""
    inc = max(0, int(count))
    ctype = str(call_type or "other").strip().lower()
    if ctype not in _KNOWN_TYPES:
        ctype = "other"
    with _LOCK:
        active_dir = base_dir or _STATE["base_dir"]
        if not active_dir:
            return 0
        logical_date = _current_logical_date_iso()
        if _STATE["base_dir"] != active_dir or _STATE["date_iso"] != logical_date:
            if _STATE["base_dir"] and _STATE["dirty_since_flush"] > 0:
                _flush_unlocked(force=True)
            loaded = _load_file_unlocked(active_dir, logical_date)
            _STATE["base_dir"] = active_dir
            _STATE["date_iso"] = logical_date
            _STATE["total_calls"] = int(loaded["total_calls"])
            _STATE["by_type"] = dict(loaded["by_type"])
            _STATE["dirty_since_flush"] = 0
            _STATE["last_flush_ts"] = time.monotonic()
        if inc > 0:
            _STATE["total_calls"] += inc
            _STATE["by_type"][ctype] = _STATE["by_type"].get(ctype, 0) + inc
            _STATE["dirty_since_flush"] += inc
            _flush_unlocked(force=False)
        return int(_STATE["total_calls"])


def flush_gemini_call_tracker(base_dir: Optional[str] = None) -> None:
    """Forces an atomic write of any buffered counts to disk."""
    with _LOCK:
        if base_dir and _STATE["base_dir"] != base_dir:
            return
        _flush_unlocked(force=True)


def get_gemini_call_stats(date_iso: Optional[str] = None, base_dir: Optional[str] = None) -> Dict[str, Any]:
    """Reads stats for `date_iso` (defaults to current logical IST date)."""
    with _LOCK:
        target_dir = base_dir or _STATE["base_dir"]
        target_date = date_iso or _STATE["date_iso"] or _current_logical_date_iso()
        if not target_dir:
            return {
                "date_iso": target_date,
                "total_calls": 0,
                "by_type": {k: 0 for k in _KNOWN_TYPES},
                "updated_at_ist": "",
            }
        if target_dir == _STATE["base_dir"] and target_date == _STATE["date_iso"]:
            return {
                "date_iso": target_date,
                "total_calls": int(_STATE["total_calls"]),
                "by_type": dict(_STATE["by_type"]),
                "updated_at_ist": datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            }
        return _load_file_unlocked(target_dir, target_date)
