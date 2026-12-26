"""Thread-safe, atomic daily external API call counter (Serper & CompanyEnrich) persisted per sheet.

Stores `<base_dir>/Logs/external_api_calls_YYYY-MM-DD.json` so restarts never lose counts
and the v1 MIS Snapshot API can expose exact per-sheet Serper & Enrichment API call totals
for cost monitoring and analysis.
"""

from __future__ import annotations

import atexit
import datetime
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("ExternalApiTracker")
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_LOCK = threading.Lock()
_KNOWN_PROVIDERS = ("serper", "enrichment")
_KNOWN_OUTCOMES = ("hit", "miss", "error")


def _empty_provider_bucket() -> Dict[str, int]:
    return {"total": 0, "hit": 0, "miss": 0, "error": 0}


def _empty_by_provider() -> Dict[str, Dict[str, int]]:
    return {p: _empty_provider_bucket() for p in _KNOWN_PROVIDERS}


_STATE: Dict[str, Any] = {
    "base_dir": "",
    "date_iso": "",
    "pinned_date": False,
    "by_provider": _empty_by_provider(),
    "dirty_since_flush": 0,
    "last_flush_ts": 0.0,
}

_CIRCUIT_LOCK = threading.Lock()
_CIRCUIT_STATE: Dict[str, Dict[str, Any]] = {}
_DEFAULT_CREDIT_COOLDOWN_SEC = float(os.getenv("EXTERNAL_API_CREDIT_COOLDOWN_SEC", "1800") or 1800.0)


def _norm_provider(provider: str) -> str:
    prov = str(provider or "").strip().lower()
    if prov in ("companyenrich", "company_enrich", "enrich"):
        return "enrichment"
    return prov


def is_credit_exhausted_response(provider: str, status_code: int, body_text: str = "") -> bool:
    """Detects credit-exhaustion HTTP responses for Serper (400/402) and CompanyEnrich (402)."""
    prov = _norm_provider(provider)
    low = str(body_text or "").lower()
    credit_markers = (
        "not enough credits",
        "insufficient credit",
        "out of credits",
        "payment required",
        "upgrade your plan",
        "credit balance",
        "quota exceeded",
    )
    if prov == "serper":
        if status_code == 402:
            return True
        if status_code in (400, 403, 429) and any(m in low for m in credit_markers):
            return True
        return False
    if prov == "enrichment":
        if status_code == 402:
            return True
        if status_code in (400, 403, 429) and any(m in low for m in credit_markers):
            return True
        return False
    return status_code == 402


def trip_provider_circuit(
    provider: str,
    reason: str = "",
    cooldown_sec: Optional[float] = None,
) -> None:
    """Opens the credit-exhaustion circuit breaker for `provider` for `cooldown_sec` seconds."""
    prov = _norm_provider(provider)
    if not prov:
        return
    cd = float(cooldown_sec if cooldown_sec is not None else _DEFAULT_CREDIT_COOLDOWN_SEC)
    now_mono = time.monotonic()
    until_mono = now_mono + max(1.0, cd)
    now_ist = datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
    with _CIRCUIT_LOCK:
        prev = _CIRCUIT_STATE.get(prov)
        was_open = bool(prev and prev.get("open_until", 0.0) > now_mono)
        _CIRCUIT_STATE[prov] = {
            "open_until": until_mono,
            "reason": str(reason or "credit exhausted")[:200],
            "tripped_at_ist": now_ist,
            "cooldown_sec": cd,
        }
    if not was_open:
        logger.error(
            f"🚨 [ExternalAPI Circuit Breaker] Tripped '{prov}' for {int(cd)}s due to credit exhaustion: {reason}. "
            f"Skipping outbound '{prov}' calls until cooldown expires or credits are topped up."
        )


def is_provider_circuit_open(provider: str) -> bool:
    """Returns True while `provider` is in credit-exhaustion cooldown."""
    prov = _norm_provider(provider)
    if not prov:
        return False
    now_mono = time.monotonic()
    with _CIRCUIT_LOCK:
        st = _CIRCUIT_STATE.get(prov)
        if not st:
            return False
        if st.get("open_until", 0.0) > now_mono:
            return True
        # Cooldown elapsed -> allow a half-open probe
        _CIRCUIT_STATE.pop(prov, None)
        return False


def reset_provider_circuit(provider: Optional[str] = None) -> None:
    """Clears open circuit state for one provider (or all providers if None)."""
    with _CIRCUIT_LOCK:
        if provider is None:
            _CIRCUIT_STATE.clear()
        else:
            _CIRCUIT_STATE.pop(_norm_provider(provider), None)


def get_provider_circuit_status() -> Dict[str, Dict[str, Any]]:
    """Returns current circuit-breaker status for known providers."""
    now_mono = time.monotonic()
    out: Dict[str, Dict[str, Any]] = {}
    with _CIRCUIT_LOCK:
        for prov in _KNOWN_PROVIDERS:
            st = _CIRCUIT_STATE.get(prov)
            if st and st.get("open_until", 0.0) > now_mono:
                out[prov] = {
                    "open": True,
                    "remaining_sec": int(st["open_until"] - now_mono),
                    "reason": st.get("reason", ""),
                    "tripped_at_ist": st.get("tripped_at_ist", ""),
                }
            else:
                out[prov] = {"open": False, "remaining_sec": 0, "reason": "", "tripped_at_ist": ""}
    return out

_FLUSH_EVERY_CALLS = 10
_FLUSH_INTERVAL_SEC = 10.0


def _current_logical_date_iso() -> str:
    now_ist = datetime.datetime.now(_IST)
    today_iso = now_ist.strftime("%Y-%m-%d")
    try:
        from common.daily_lifecycle import resolve_mis_snapshot_date
        return resolve_mis_snapshot_date(today_iso, now_ist=now_ist)
    except Exception:
        if 0 <= now_ist.hour < 6:
            return (now_ist - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        return today_iso


def _tracker_path(base_dir: str, date_iso: str) -> str:
    ldir = os.path.join(base_dir, "Logs")
    os.makedirs(ldir, exist_ok=True)
    return os.path.join(ldir, f"external_api_calls_{date_iso}.json")


def _normalize_by_provider(raw: Any) -> Dict[str, Dict[str, int]]:
    out = _empty_by_provider()
    if isinstance(raw, dict):
        for p, bucket in raw.items():
            key = str(p).strip().lower()
            if not key:
                continue
            if key not in out:
                out[key] = _empty_provider_bucket()
            if isinstance(bucket, dict):
                h = int(bucket.get("hit") or 0)
                m = int(bucket.get("miss") or 0)
                e = int(bucket.get("error") or 0)
                t = int(bucket.get("total") or (h + m + e))
                out[key] = {"total": max(t, h + m + e), "hit": h, "miss": m, "error": e}
    return out


def _snapshot_payload(date_iso: str, by_provider: Dict[str, Dict[str, int]], updated_at_ist: str = "") -> Dict[str, Any]:
    norm = {k: dict(v) for k, v in by_provider.items()}
    serper_total = int(norm.get("serper", {}).get("total", 0))
    enrichment_total = int(norm.get("enrichment", {}).get("total", 0))
    return {
        "date_iso": date_iso,
        "serper_calls": serper_total,
        "enrichment_calls": enrichment_total,
        "total_calls": serper_total + enrichment_total,
        "by_provider": norm,
        "updated_at_ist": updated_at_ist,
    }


def _load_file_unlocked(base_dir: str, date_iso: str) -> Dict[str, Any]:
    path = _tracker_path(base_dir, date_iso)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                bp = _normalize_by_provider(data.get("by_provider"))
                return _snapshot_payload(date_iso, bp, str(data.get("updated_at_ist") or ""))
        except Exception as e:
            logger.warning(f"Could not read external API call tracker {path}: {e}")
    return _snapshot_payload(date_iso, _empty_by_provider(), "")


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
    payload = _snapshot_payload(
        date_iso,
        _STATE["by_provider"],
        datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST"),
    )
    try:
        path = _tracker_path(base_dir, date_iso)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        _STATE["dirty_since_flush"] = 0
        _STATE["last_flush_ts"] = now_ts
    except Exception as e:
        logger.warning(f"Could not flush external API call tracker: {e}")


def init_external_api_tracker(base_dir: str, date_iso: Optional[str] = None) -> Dict[str, Any]:
    """Initializes or switches the tracker to `base_dir` and loads existing counts for today."""
    if not base_dir:
        return get_external_api_stats()
    pinned = bool(date_iso)
    target_date = date_iso or _current_logical_date_iso()
    with _LOCK:
        if _STATE["base_dir"] and _STATE["dirty_since_flush"] > 0:
            _flush_unlocked(force=True)
        loaded = _load_file_unlocked(base_dir, target_date)
        _STATE["base_dir"] = base_dir
        _STATE["date_iso"] = target_date
        _STATE["pinned_date"] = pinned
        _STATE["by_provider"] = _normalize_by_provider(loaded.get("by_provider"))
        _STATE["dirty_since_flush"] = 0
        _STATE["last_flush_ts"] = time.monotonic()
        return _snapshot_payload(target_date, _STATE["by_provider"], loaded.get("updated_at_ist", ""))


def record_external_api_call(
    provider: str,
    outcome: str = "hit",
    count: int = 1,
    base_dir: Optional[str] = None,
) -> int:
    """Increments the daily external API call counter for `provider` ('serper' | 'enrichment')."""
    inc = max(0, int(count))
    prov = _norm_provider(provider)
    if not prov:
        return 0
    out_key = str(outcome or "hit").strip().lower()
    if out_key not in _KNOWN_OUTCOMES:
        out_key = "hit"
    with _LOCK:
        active_dir = base_dir or _STATE["base_dir"]
        if not active_dir:
            return 0
        # Automatically roll over across midnight IST unless caller explicitly pinned a test date
        if active_dir == _STATE["base_dir"] and _STATE.get("pinned_date") and _STATE["date_iso"]:
            logical_date = _STATE["date_iso"]
        else:
            logical_date = _current_logical_date_iso()
        if _STATE["base_dir"] != active_dir or _STATE["date_iso"] != logical_date:
            dir_changed = _STATE["base_dir"] != active_dir
            if _STATE["base_dir"] and _STATE["dirty_since_flush"] > 0:
                _flush_unlocked(force=True)
            loaded = _load_file_unlocked(active_dir, logical_date)
            _STATE["base_dir"] = active_dir
            _STATE["date_iso"] = logical_date
            if dir_changed:
                _STATE["pinned_date"] = False
            _STATE["by_provider"] = _normalize_by_provider(loaded.get("by_provider"))
            _STATE["dirty_since_flush"] = 0
            _STATE["last_flush_ts"] = time.monotonic()
        if prov not in _STATE["by_provider"]:
            _STATE["by_provider"][prov] = _empty_provider_bucket()
        if inc > 0:
            _STATE["by_provider"][prov]["total"] += inc
            _STATE["by_provider"][prov][out_key] += inc
            _STATE["dirty_since_flush"] += inc
            _flush_unlocked(force=False)
        return int(_STATE["by_provider"][prov]["total"])


def flush_external_api_tracker(base_dir: Optional[str] = None) -> None:
    """Forces an atomic write of any buffered counts to disk."""
    with _LOCK:
        if base_dir and _STATE["base_dir"] != base_dir:
            return
        _flush_unlocked(force=True)


def get_external_api_stats(date_iso: Optional[str] = None, base_dir: Optional[str] = None) -> Dict[str, Any]:
    """Reads stats for `date_iso` (defaults to current logical IST date)."""
    with _LOCK:
        target_dir = base_dir or _STATE["base_dir"]
        if date_iso:
            target_date = date_iso
        elif _STATE.get("pinned_date") and _STATE["date_iso"]:
            target_date = _STATE["date_iso"]
        else:
            target_date = _current_logical_date_iso()
        if not target_dir:
            return _snapshot_payload(target_date, _empty_by_provider(), "")
        if target_dir == _STATE["base_dir"] and target_date == _STATE["date_iso"]:
            return _snapshot_payload(
                target_date,
                _STATE["by_provider"],
                datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            )
        return _load_file_unlocked(target_dir, target_date)


atexit.register(flush_external_api_tracker)
