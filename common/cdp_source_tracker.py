"""Thread-safe, atomic daily CDP winning-source tracker persisted per sheet.

Records `<base_dir>/Logs/cdp_sources_YYYY-MM-DD.json` mapping:
    { domain: { field: normalized_source } }

Normalized source keys (matching Main - MIS Section 3):
  - downloaded_data
  - website
  - linkedin
  - ddgs
  - serper
  - third_party_enrichment
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("CdpSourceTracker")
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_LOCK = threading.Lock()

CDP_FIELDS = ("company_name", "fy", "logo", "address", "linkedin", "social_media", "email", "phone")
CDP_SOURCES = (
    "downloaded_data",
    "website",
    "linkedin",
    "ddgs",
    "serper",
    "third_party_enrichment",
)

_STATE: Dict[str, Any] = {
    "base_dir": "",
    "date_iso": "",
    "by_domain": {},
    "dirty_count": 0,
    "last_flush_ts": 0.0,
}

_FLUSH_EVERY = 20
_FLUSH_INTERVAL_SEC = 15.0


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
    return os.path.join(ldir, f"cdp_sources_{date_iso}.json")


def _normalize_source(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if s in CDP_SOURCES:
        return s
    if any(k in s for k in ("smcp", "sqlite", "downloaded", "local_db")):
        return "downloaded_data"
    if any(k in s for k in ("ddgs", "duckduckgo")):
        return "ddgs"
    if "serper" in s:
        return "serper"
    if any(k in s for k in ("companyenrich", "third_party", "3rd", "enrich", "tracxn_api", "smcp_api")):
        return "third_party_enrichment"
    if any(k in s for k in ("railway", "linkedin")):
        return "linkedin"
    return "website"


def _load_unlocked(base_dir: str, date_iso: str) -> Dict[str, Dict[str, str]]:
    path = _tracker_path(base_dir, date_iso)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("by_domain"), dict):
            return data["by_domain"]
    except Exception as e:
        logger.warning(f"Could not read CDP source tracker {path}: {e}")
    return {}


def _flush_unlocked(force: bool = False) -> None:
    base_dir = _STATE["base_dir"]
    date_iso = _STATE["date_iso"]
    if not base_dir or not date_iso:
        return
    now_ts = time.monotonic()
    if not force:
        if _STATE["dirty_count"] == 0:
            return
        if _STATE["dirty_count"] < _FLUSH_EVERY and (now_ts - _STATE["last_flush_ts"]) < _FLUSH_INTERVAL_SEC:
            return
    payload = {
        "date_iso": date_iso,
        "updated_at_ist": datetime.datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "by_domain": _STATE["by_domain"],
    }
    try:
        path = _tracker_path(base_dir, date_iso)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
        _STATE["dirty_count"] = 0
        _STATE["last_flush_ts"] = now_ts
    except Exception as e:
        logger.warning(f"Could not flush CDP source tracker: {e}")


def init_cdp_source_tracker(base_dir: str, date_iso: Optional[str] = None) -> None:
    if not base_dir:
        return
    target_date = date_iso or _current_logical_date_iso()
    with _LOCK:
        if _STATE["base_dir"] and _STATE["dirty_count"] > 0:
            _flush_unlocked(force=True)
        _STATE["base_dir"] = base_dir
        _STATE["date_iso"] = target_date
        _STATE["by_domain"] = _load_unlocked(base_dir, target_date)
        _STATE["dirty_count"] = 0
        _STATE["last_flush_ts"] = time.monotonic()


def record_cdp_sources(
    domain: str,
    field_sources: Optional[Dict[str, str]],
    base_dir: Optional[str] = None,
) -> None:
    dom = str(domain or "").strip().lower()
    if not dom or not isinstance(field_sources, dict) or not field_sources:
        return
    cleaned = {}
    for k, v in field_sources.items():
        fk = str(k or "").strip().lower()
        if fk in CDP_FIELDS and str(v or "").strip():
            cleaned[fk] = _normalize_source(str(v))
    if not cleaned:
        return
    with _LOCK:
        active_dir = base_dir or _STATE["base_dir"]
        if not active_dir:
            return
        logical_date = _current_logical_date_iso()
        if _STATE["base_dir"] != active_dir or _STATE["date_iso"] != logical_date:
            if _STATE["base_dir"] and _STATE["dirty_count"] > 0:
                _flush_unlocked(force=True)
            _STATE["base_dir"] = active_dir
            _STATE["date_iso"] = logical_date
            _STATE["by_domain"] = _load_unlocked(active_dir, logical_date)
            _STATE["dirty_count"] = 0
            _STATE["last_flush_ts"] = time.monotonic()
        existing = _STATE["by_domain"].get(dom) or {}
        existing.update(cleaned)
        _STATE["by_domain"][dom] = existing
        _STATE["dirty_count"] += 1
        _flush_unlocked(force=False)


def flush_cdp_source_tracker(base_dir: Optional[str] = None) -> None:
    with _LOCK:
        if base_dir and _STATE["base_dir"] != base_dir:
            return
        _flush_unlocked(force=True)


def aggregate_cdp_sources(date_iso: Optional[str] = None, base_dir: Optional[str] = None) -> Dict[str, Dict[str, int]]:
    """Returns `{ field: { source: count } }` across all 8 fields x 6 normalized sources."""
    out = {f: {s: 0 for s in CDP_SOURCES} for f in CDP_FIELDS}
    with _LOCK:
        target_dir = base_dir or _STATE["base_dir"]
        target_date = date_iso or _STATE["date_iso"] or _current_logical_date_iso()
        if not target_dir:
            return out
        if target_dir == _STATE["base_dir"] and target_date == _STATE["date_iso"]:
            by_dom = dict(_STATE["by_domain"])
        else:
            by_dom = _load_unlocked(target_dir, target_date)
    for _dom, fmap in by_dom.items():
        if not isinstance(fmap, dict):
            continue
        for f, src in fmap.items():
            if f in out:
                ns = _normalize_source(src)
                out[f][ns] += 1
    return out
