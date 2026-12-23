"""
Batch exporter for external-redirecting domains detected pre-TC.

Writes deduplicated rows (`Filter Group Name`, `Sub Filter Name`, `Primary Domain`,
`Primary Domain Profile ID`, `Redirecting Domain`, `Redirecting Domain Profile ID`)
to `REDIRECTING_SHEET_ID` (`gid=0`)
in batches of 10 rows, resolving Primary Domain Profile IDs in batches of 25 via
Tracxn `POST https://platform.tracxn.com/api/2.2/domains/`.
"""

import logging
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests

from common.sheet_registry import get_sheet_id, get_sheet_int
from common.tracxn_domain_ingestor import get_gspread_client, retry_call

logger = logging.getLogger("RedirectingExporter")

_REDIRECT_LOCK = threading.Lock()
_REDIRECT_BUFFER: List[Dict[str, str]] = []
_REDIRECT_LAST_FLUSH_TS: float = 0.0
_CACHED_GC: Any = None
_CACHED_WS_META: Dict[str, Any] = {}  # (sid, gid) -> {"ts": float, "ws": ws, "existing": list, "existing_src": set}
_WS_CACHE_TTL_SEC = 120.0
_HTTP_SESSION: Optional[requests.Session] = None


def _get_http_session() -> requests.Session:
    global _HTTP_SESSION
    if _HTTP_SESSION is None:
        _HTTP_SESSION = requests.Session()
    return _HTTP_SESSION


def _get_cached_gspread_client() -> Any:
    global _CACHED_GC
    if _CACHED_GC is None:
        _CACHED_GC = get_gspread_client()
    return _CACHED_GC

TRACXN_DOMAINS_V22_URL = "https://platform.tracxn.com/api/2.2/domains/"
TRACXN_REQUEST_SOURCE = (
    "vishnu.bhagirathan@tracxn.com | Python | Redirecting Domain Lookup | Discovery-Engine"
)


def get_redirecting_sheet_id() -> str:
    return get_sheet_id("REDIRECTING_SHEET_ID")


def get_redirecting_sheet_gid() -> Optional[int]:
    return get_sheet_int("REDIRECTING_SHEET_GID")


def normalize_host(url_or_domain: str) -> str:
    u = str(url_or_domain or "").strip().lower()
    if not u:
        return ""
    if "://" in u:
        u = urlparse(u).netloc or u
    u = u.split("/")[0].split("?")[0].split(":")[0]
    if u.startswith("www."):
        u = u[4:]
    return u


def lookup_primary_domain_profile_ids(
    domains: Sequence[str],
    tokens: Optional[Sequence[str]] = None,
    batch_size: int = 25,
) -> Dict[str, str]:
    """
    Batch-queries Tracxn v2.2 `/api/2.2/domains/` (25 domains per request) to
    resolve `Primary Domain Profile ID` for each destination host.
    """
    if tokens is None:
        raw_pool = (
            os.getenv("TRACXN_ACCESS_TOKENS", "")
            or os.getenv("TRACXN_API_TOKENS", "")
            or os.getenv("TRACXN_API_TOKEN", "")
        )
        tok_list = [t.strip() for t in raw_pool.replace("\n", ",").split(",") if t.strip()]
    else:
        tok_list = [str(t).strip() for t in tokens if str(t).strip()]

    unique = sorted({normalize_host(d) for d in domains if normalize_host(d) and "." in normalize_host(d)})
    if not tok_list or not unique:
        return {}

    out: Dict[str, str] = {}
    tok_idx = 0
    step = max(1, min(int(batch_size), 50))
    http_sess = _get_http_session()
    for i in range(0, len(unique), step):
        batch = unique[i : i + step]
        for attempt in range(min(3, len(tok_list))):
            tok = tok_list[(tok_idx + attempt) % len(tok_list)]
            try:
                resp = http_sess.post(
                    TRACXN_DOMAINS_V22_URL,
                    headers={
                        "accessToken": tok,
                        "Content-Type": "application/json",
                        "X-Request-Source": TRACXN_REQUEST_SOURCE,
                    },
                    json={"dataset": "internal", "filter": {"domain": batch}, "size": len(batch)},
                    timeout=30,
                )
                if resp.status_code == 200:
                    for item in resp.json().get("result", []):
                        d = normalize_host(item.get("domain", ""))
                        pid = (
                            str(item.get("domainProfileId") or "").strip()
                            if "domainProfileId" in item
                            else str(item.get("id") or "").strip()
                        )
                        if d and pid:
                            out[d] = pid
                    break
                if resp.status_code in (401, 403, 429):
                    continue
                logger.warning(f"Redirecting lookup HTTP {resp.status_code}: {resp.text[:160]}")
                break
            except Exception as exc:
                logger.warning(f"Redirecting Tracxn lookup failed: {exc}")
                break
        tok_idx += 1
    return out


def resolve_or_create_primary_domain(
    primary_domain: str,
    tokens: Optional[Sequence[str]] = None,
) -> Tuple[str, str, bool]:
    """
    Resolve `domainProfileId` for `primary_domain` on Tracxn.
    If not present on Tracxn yet, creates it via `common.domain_creator.ensure_domains_on_tracxn`.
    Returns `(normalized_host, domain_profile_id, was_created)`.
    """
    host = normalize_host(primary_domain)
    if not host or "." not in host:
        return host, "", False
    existing = lookup_primary_domain_profile_ids([host], tokens=tokens)
    if existing.get(host):
        return host, existing[host], False
    try:
        from common.domain_creator import ensure_domains_on_tracxn

        res = ensure_domains_on_tracxn([host]) or {}
        info = res.get(host) or {}
        dp_id = str(info.get("domain_profile_id") or "").strip()
        status = str(info.get("status") or "").strip().lower()
        was_created = status.startswith("created_") and bool(dp_id)
        return host, dp_id, was_created
    except Exception as exc:
        logger.warning(f"resolve_or_create_primary_domain failed for {host}: {exc}")
        return host, "", False


def is_p0_redirect_record(rec: Dict[str, Any]) -> bool:
    """
    Returns True if the redirecting domain record originates from a P0 filter/payload
    (matching word-boundary `P0` in Filter Group Name or Sub Filter Name, matching `is_p0_payload`).
    """
    if not isinstance(rec, dict):
        return False
    combined = f"{rec.get('filter_group_name') or ''} {rec.get('sub_filter_name') or ''}"
    return bool(re.search(r"\bp0\b", combined, re.IGNORECASE))


def _is_p0_sheet_row(row: Sequence[Any]) -> bool:
    fg = str(row[0] if len(row) > 0 else "")
    sf = str(row[1] if len(row) > 1 else "")
    return bool(re.search(r"\bp0\b", f"{fg} {sf}", re.IGNORECASE))


def _find_p0_insert_row(existing_rows: Sequence[Sequence[Any]]) -> int:
    """
    Finds the 1-based sheet row index where new P0 redirecting rows should be inserted so they
    sit strictly ABOVE all unprocessed non-P0 rows while keeping already-processed (`Done`)
    rows and existing top P0 rows intact (never detaching Cols G..J).
    Data rows begin at Row 3 (index 2).
    """
    insert_at = 3
    for idx, row in enumerate(existing_rows[2:], start=3):
        col_g = str(row[6] if len(row) > 6 else "").strip().lower()
        if col_g == "done" or _is_p0_sheet_row(row):
            insert_at = idx + 1
        else:
            break
    return insert_at


def push_redirecting_domains_to_sheet(
    records: Sequence[Dict[str, str]],
    gc: Any = None,
    sheet_id: Optional[str] = None,
    gid: Optional[int] = None,
    profile_id_lookup_fn: Optional[Callable[[List[str]], Dict[str, str]]] = None,
    batch_size: int = 200,
    sleep_sec: float = 0.25,
) -> int:
    """
    Deduplicates redirecting domain records against existing Col E entries in
    the Redirecting sheet and writes new rows (`A..F`) in batches of `batch_size`,
    reusing a cached gspread client & worksheet snapshot to minimize Sheets API calls.
    """
    target_sid = (sheet_id or get_redirecting_sheet_id()).strip()
    target_gid = get_redirecting_sheet_gid() if gid is None else gid
    if not records or not target_sid:
        return 0

    clean_batch: List[Dict[str, str]] = []
    seen_local: set = set()
    for rec in records:
        src = normalize_host(rec.get("redirecting_domain", ""))
        dest = normalize_host(rec.get("primary_domain", ""))
        if not src or not dest or src == dest or src in seen_local:
            continue
        seen_local.add(src)
        clean_batch.append({
            "filter_group_name": str(rec.get("filter_group_name") or "").strip(),
            "sub_filter_name": str(rec.get("sub_filter_name") or "").strip(),
            "primary_domain": dest,
            "primary_profile_id": str(rec.get("primary_profile_id") or "").strip(),
            "redirecting_domain": src,
            "redirecting_profile_id": str(rec.get("redirecting_profile_id") or "").strip(),
        })
    if not clean_batch:
        return 0

    cache_key = f"{target_sid}:{target_gid}"
    now_m = time.monotonic()
    with _REDIRECT_LOCK:
        cached_meta = _CACHED_WS_META.get(cache_key) if gc is None else None
        if cached_meta is not None and (now_m - cached_meta.get("ts", 0.0)) < _WS_CACHE_TTL_SEC:
            ws = cached_meta["ws"]
            existing = cached_meta["existing"]
            existing_src = cached_meta["existing_src"]
        else:
            client = gc or _get_cached_gspread_client()
            sh = retry_call(lambda: client.open_by_key(target_sid))
            ws_list = retry_call(lambda: sh.worksheets())
            ws = (next((w for w in ws_list if getattr(w, "id", None) == target_gid), None) if target_gid is not None else None) or sh.get_worksheet(0)
            existing = retry_call(lambda: ws.get_all_values())
            existing_src = {
                normalize_host(r[4])
                for r in existing[2:]
                if len(r) > 4 and str(r[4] or "").strip()
            }
            if gc is None:
                _CACHED_WS_META[cache_key] = {
                    "ts": time.monotonic(),
                    "ws": ws,
                    "existing": existing,
                    "existing_src": existing_src,
                }

        pending = [r for r in clean_batch if r["redirecting_domain"] not in existing_src]
        if not pending:
            return 0

        missing_primary = [r["primary_domain"] for r in pending if not r["primary_profile_id"]]
        if missing_primary:
            lookup_fn = profile_id_lookup_fn or lookup_primary_domain_profile_ids
            resolved_pids = lookup_fn(missing_primary) or {}
            for r in pending:
                if not r["primary_profile_id"]:
                    r["primary_profile_id"] = str(resolved_pids.get(r["primary_domain"], "") or "").strip()

        p0_rows: List[List[str]] = []
        non_p0_rows: List[List[str]] = []
        for r in pending:
            row_vals = [
                r["filter_group_name"],
                r["sub_filter_name"],
                r["primary_domain"],
                r["primary_profile_id"],
                r["redirecting_domain"],
                r["redirecting_profile_id"],
            ]
            if is_p0_redirect_record(r):
                p0_rows.append(row_vals)
            else:
                non_p0_rows.append(row_vals)

        written = 0
        step = max(1, int(batch_size))

        try:
            # 1. Insert P0 rows at the top (right below Done / existing P0 rows, above all non-P0 pending rows)
            if p0_rows:
                insert_row = _find_p0_insert_row(existing)
                for i in range(0, len(p0_rows), step):
                    chunk = p0_rows[i : i + step]
                    target_r = insert_row + i
                    retry_call(lambda c=chunk, tr=target_r: ws.insert_rows(c, row=tr, value_input_option="USER_ENTERED"))
                    written += len(chunk)
                    if sleep_sec > 0 and ((i + step) < len(p0_rows) or non_p0_rows):
                        time.sleep(sleep_sec)
                existing[insert_row - 1 : insert_row - 1] = p0_rows

            # 2. Append Non-P0 rows at the bottom (offset by len(p0_rows) inserted above)
            if non_p0_rows:
                start_row = max(3, len(existing) + 1)
                for i in range(0, len(non_p0_rows), step):
                    chunk = non_p0_rows[i : i + step]
                    r_start = start_row + i
                    r_end = r_start + len(chunk) - 1
                    rng = f"A{r_start}:F{r_end}"
                    retry_call(lambda r=rng, c=chunk: ws.update(range_name=r, values=c, value_input_option="USER_ENTERED"))
                    written += len(chunk)
                    if sleep_sec > 0 and (i + step) < len(non_p0_rows):
                        time.sleep(sleep_sec)
                existing.extend(non_p0_rows)

            for r in pending:
                existing_src.add(r["redirecting_domain"])
        except Exception:
            _CACHED_WS_META.pop(cache_key, None)
            raise

    logger.info(
        f"Exported {written} redirecting domain(s) ({len(p0_rows)} P0 at top, {len(non_p0_rows)} non-P0) "
        f"to {target_sid} (gid={target_gid})."
    )
    return written


def enqueue_redirecting_domain(
    record: Dict[str, str],
    gc: Any = None,
    sheet_id: Optional[str] = None,
    gid: Optional[int] = None,
    batch_size: int = 50,
    flush_interval_sec: float = 30.0,
) -> int:
    """
    Buffers a redirecting domain record in memory and flushes in batches (instead of
    issuing 3 Google Sheets API calls per individual redirecting domain).
    """
    global _REDIRECT_LAST_FLUSH_TS
    if not isinstance(record, dict):
        return 0
    to_flush: List[Dict[str, str]] = []
    now_m = time.monotonic()
    with _REDIRECT_LOCK:
        _REDIRECT_BUFFER.append(dict(record))
        if _REDIRECT_LAST_FLUSH_TS <= 0.0:
            _REDIRECT_LAST_FLUSH_TS = now_m
        if len(_REDIRECT_BUFFER) >= max(1, int(batch_size)) or (
            flush_interval_sec > 0 and (now_m - _REDIRECT_LAST_FLUSH_TS) >= flush_interval_sec
        ):
            to_flush = list(_REDIRECT_BUFFER)
            _REDIRECT_BUFFER.clear()
            _REDIRECT_LAST_FLUSH_TS = now_m
    if to_flush:
        return push_redirecting_domains_to_sheet(to_flush, gc=gc, sheet_id=sheet_id, gid=gid)
    return 0


def flush_redirecting_buffer(
    gc: Any = None,
    sheet_id: Optional[str] = None,
    gid: Optional[int] = None,
) -> int:
    """Flushes any remaining buffered redirecting domain records to the Redirecting Sheet."""
    global _REDIRECT_LAST_FLUSH_TS
    with _REDIRECT_LOCK:
        if not _REDIRECT_BUFFER:
            return 0
        to_flush = list(_REDIRECT_BUFFER)
        _REDIRECT_BUFFER.clear()
        _REDIRECT_LAST_FLUSH_TS = time.monotonic()
    return push_redirecting_domains_to_sheet(to_flush, gc=gc, sheet_id=sheet_id, gid=gid)
