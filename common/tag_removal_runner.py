"""
Daily 00:30 IST & one-shot CLI runner for removing expired 'bu_OR_tagremoval' tags.

Reads the Tracker Google Sheet strictly via `.env` (`TAG_REMOVAL_HISTORY_SHEET_ID`,
`TAG_REMOVAL_HISTORY_SHEET_NAME`), checks Col D ('Tag to be removed on') in IST:
  1. Skips rows already marked 'Tag Removed' in Col E (0 API calls).
  2. For rows where Col D == Today (IST) and Col E != 'Tag Removed':
       - Batch-fetches existing keywords.hashTags via POST /api/2.2/domains (chunks of 40).
       - Issues 1 PUT /data/entities/2.0/domain-profile ONLY when 'bu_OR_tagremoval' is present.
       - Writes 'Tag Removed' in Col E and clears Col F on success (or if already absent).
       - Preserves Col E and writes API/HTTP error message into Col F on failure.
  3. Deletes 'Tag Removed' rows once Today (IST) >= Col D + 30 days (bottom-to-top).
  4. Logs every Tracxn API request and full HTTP response (omitting accessToken).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import ie_router  # noqa: E402
from common.key_manager import TracxnKeyManager, ensure_env_loaded  # noqa: E402
from common.tracxn_client import TracxnClient  # noqa: E402

ensure_env_loaded()

logger = logging.getLogger("or_engine.tag_removal")

DOMAINS_API_URL = f"{TracxnClient.BASE_URL}/api/2.2/domains"
UPDATE_PROFILE_URL = f"{TracxnClient.BASE_URL}/data/entities/2.0/domain-profile"
REQUEST_SOURCE = "OR Engine Tag Removal Scheduler"
TARGET_HASHTAG = ie_router.REJECT_TAG_REMOVAL_HASHTAG
TARGET_HASHTAG_LOWER = TARGET_HASHTAG.lower()
STATUS_TAG_REMOVED = "Tag Removed"
POST_REMOVAL_RETENTION_DAYS = 30
BATCH_LOOKUP_SIZE = 40
DAILY_TARGET_HOUR_IST = 0
DAILY_TARGET_MINUTE_IST = 30


def _clean(val: Any) -> str:
    return str(val).strip() if val is not None else ""


def parse_tracker_date(raw_val: Any) -> Optional[datetime.date]:
    """Parse Tracker Col D cell value (e.g. '15 Jan 2027' or '2027-01-15') into a date."""
    if isinstance(raw_val, datetime.datetime):
        return (raw_val.astimezone(ie_router.IST) if raw_val.tzinfo else raw_val).date()
    if isinstance(raw_val, datetime.date):
        return raw_val
    norm = ie_router._normalize_history_date_token(raw_val)
    if not norm:
        return None
    try:
        return datetime.date.fromisoformat(norm[:10])
    except ValueError:
        return None


def compute_seconds_until_next_ist_time(
    target_hour: int = DAILY_TARGET_HOUR_IST,
    target_minute: int = DAILY_TARGET_MINUTE_IST,
    now_dt: Optional[datetime.datetime] = None,
) -> float:
    """Return seconds from `now_dt` (default now in IST) until the next `HH:MM` IST run."""
    if now_dt is None:
        now_ist = datetime.datetime.now(ie_router.IST)
    elif now_dt.tzinfo is not None:
        now_ist = now_dt.astimezone(ie_router.IST)
    else:
        now_ist = now_dt.replace(tzinfo=ie_router.IST)

    target_today = now_ist.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    next_run = target_today if target_today > now_ist else target_today + datetime.timedelta(days=1)
    return max(1.0, (next_run - now_ist).total_seconds())


def _load_tracxn_tokens(tokens: Optional[Iterable[str]] = None) -> List[str]:
    if tokens is not None:
        return [_clean(t) for t in tokens if _clean(t)]
    ensure_env_loaded()
    tkm = TracxnKeyManager.from_env()
    out = list(getattr(tkm, "tokens", []) or [])
    primary = _clean(os.getenv("TRACXN_API_TOKEN", ""))
    if primary and primary not in out:
        out.insert(0, primary)
    return out


def _normalize_tag_list(item: Dict[str, Any]) -> List[str]:
    kw = item.get("keywords")
    raw = (kw.get("hashTags") if isinstance(kw, dict) else None) or item.get("hashTags") or []
    if isinstance(raw, list):
        return [_clean(t) for t in raw if _clean(t)]
    if isinstance(raw, str):
        return [t.strip() for t in raw.split(",") if t.strip()]
    return []


def build_contiguous_delete_requests(
    sheet_id: int,
    row_indices_zero_based: Iterable[int],
) -> List[Dict[str, Any]]:
    """Build descending contiguous `deleteDimension` requests so upper row indices never shift."""
    desc = sorted({int(i) for i in row_indices_zero_based if int(i) >= 1}, reverse=True)
    if not desc:
        return []
    requests: List[Dict[str, Any]] = []
    range_end = desc[0] + 1
    range_start = desc[0]
    for idx in desc[1:]:
        if idx == range_start - 1:
            range_start = idx
        else:
            requests.append({
                "deleteDimension": {
                    "range": {
                        "sheetId": int(sheet_id),
                        "dimension": "ROWS",
                        "startIndex": range_start,
                        "endIndex": range_end,
                    }
                }
            })
            range_end = idx + 1
            range_start = idx
    requests.append({
        "deleteDimension": {
            "range": {
                "sheetId": int(sheet_id),
                "dimension": "ROWS",
                "startIndex": range_start,
                "endIndex": range_end,
            }
        }
    })
    return requests


async def _request_tracxn_json(
    session: Any,
    method: str,
    url: str,
    payload: Dict[str, Any],
    tokens: List[str],
    token_cursor: List[int],
    label: str,
) -> Dict[str, Any]:
    """Execute HTTP POST/PUT with token rotation on 401/403/429 and log full req/res safely."""
    max_attempts = max(len(tokens), 3)
    last_err = "Unknown Tracxn API error"
    last_status = 0
    payload_str = json.dumps(payload, separators=(",", ":"))

    for attempt in range(max_attempts):
        tok_idx = (token_cursor[0] + attempt) % len(tokens)
        tok = tokens[tok_idx]
        headers = {
            "Content-Type": "application/json",
            "X-Request-Source": REQUEST_SOURCE,
            "accessToken": tok,
        }
        logger.info(
            f"[Tracxn REQ] {label} (attempt {attempt + 1}/{max_attempts}, token#{tok_idx + 1}) | "
            f"{method.upper()} {url} | payload={payload_str}"
        )
        try:
            req_fn = session.post if method.upper() == "POST" else session.put
            async with req_fn(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                last_status = int(resp.status)
                body_text = (await resp.text()) or ""
                logger.info(f"[Tracxn RES] {label} | HTTP {last_status} | body={body_text}")
                try:
                    parsed = json.loads(body_text) if body_text.strip() else {}
                except Exception:
                    parsed = {"raw": body_text}

                if last_status in (401, 403, 429):
                    msg = parsed.get("message") if isinstance(parsed, dict) else body_text[:300]
                    last_err = f"HTTP {last_status}: {msg or body_text[:300]}"
                    token_cursor[0] = (tok_idx + 1) % len(tokens)
                    if attempt < max_attempts - 1:
                        await asyncio.sleep(0.5 if last_status == 429 else 0.2)
                        continue
                    return {"ok": False, "status": last_status, "data": parsed, "error": last_err}

                err_code = parsed.get("errorCode") if isinstance(parsed, dict) else None
                if 200 <= last_status < 300 and err_code is None:
                    token_cursor[0] = (tok_idx + 1) % len(tokens)
                    return {"ok": True, "status": last_status, "data": parsed, "error": ""}

                msg = parsed.get("message") if isinstance(parsed, dict) else body_text[:300]
                last_err = f"HTTP {last_status}: {msg or body_text[:300]}"
                if last_status >= 500 and attempt < max_attempts - 1:
                    await asyncio.sleep(0.5)
                    continue
                return {"ok": False, "status": last_status, "data": parsed, "error": last_err}
        except Exception as exc:
            last_err = f"Request Exception: {type(exc).__name__}: {exc}"
            logger.warning(f"[Tracxn ERR] {label} | {last_err}")
            if attempt < max_attempts - 1:
                await asyncio.sleep(0.5)
                continue

    return {"ok": False, "status": last_status, "data": None, "error": last_err}


async def _batch_fetch_hashtags(
    session: Any,
    due_rows: List[Dict[str, Any]],
    tokens: List[str],
    token_cursor: List[int],
    summary: Dict[str, Any],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[int, str]]:
    """Batch-fetch current hashtags in chunks of 40 via POST /api/2.2/domains."""
    by_dp: Dict[str, Dict[str, Any]] = {}
    by_dom: Dict[str, Dict[str, Any]] = {}
    row_errors: Dict[int, str] = {}

    async def _run_group(rows: List[Dict[str, Any]], filter_key: str, key_getter: Callable[[Dict[str, Any]], str]) -> None:
        unique_keys: List[str] = []
        seen = set()
        for r in rows:
            kv = key_getter(r)
            if kv and kv not in seen:
                seen.add(kv)
                unique_keys.append(kv)

        for idx in range(0, len(unique_keys), BATCH_LOOKUP_SIZE):
            chunk = unique_keys[idx: idx + BATCH_LOOKUP_SIZE]
            payload = {"dataset": "internal", "filter": {filter_key: chunk}, "size": 100}
            summary["api_post_calls"] += 1
            res = await _request_tracxn_json(
                session,
                "POST",
                DOMAINS_API_URL,
                payload,
                tokens,
                token_cursor,
                f"batchLookup_{filter_key}_chunk{(idx // BATCH_LOOKUP_SIZE) + 1}",
            )
            if not res["ok"]:
                chunk_set = set(chunk)
                for r in rows:
                    if key_getter(r) in chunk_set:
                        row_errors[r["row_num"]] = res["error"] or "Tracxn batch lookup failed"
                continue
            items = (res["data"] or {}).get("result", []) if isinstance(res["data"], dict) else []
            for item in items:
                dp = _clean(item.get("domainProfileId") or item.get("id"))
                dom = _clean(item.get("domain")).lower()
                entry = {"domainProfileId": dp, "domain": dom, "hashTags": _normalize_tag_list(item)}
                if dp and dp not in by_dp:
                    by_dp[dp] = entry
                if dom and dom not in by_dom:
                    by_dom[dom] = entry

    with_dp = [r for r in due_rows if r["dp_id"]]
    without_dp = [r for r in due_rows if not r["dp_id"]]
    if with_dp:
        await _run_group(with_dp, "domainProfileId", lambda r: r["dp_id"])
    if without_dp:
        await _run_group(without_dp, "domain", lambda r: r["domain"])
    return by_dp, by_dom, row_errors


async def run_tag_removal_once(
    agc: Any,
    *,
    sheet_id: str = "",
    tab_name: str = "",
    session: Optional[Any] = None,
    tokens: Optional[Iterable[str]] = None,
    now_dt: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """
    Execute one pass against Tracker (`TAG_REMOVAL_HISTORY_SHEET_ID`):
      - Remove `bu_OR_tagremoval` for rows where Col D == Today (IST) and Col E != 'Tag Removed'.
      - Update Col E / Col F in Tracker only.
      - Prune 'Tag Removed' rows where Today (IST) >= Col D + 30 days.
    """
    now_ist = (
        (now_dt.astimezone(ie_router.IST) if now_dt.tzinfo else now_dt.replace(tzinfo=ie_router.IST))
        if now_dt is not None
        else datetime.datetime.now(ie_router.IST)
    )
    today_date = now_ist.date()
    summary: Dict[str, Any] = {
        "today_ist": today_date.isoformat(),
        "checked_rows": 0,
        "due_today": 0,
        "api_post_calls": 0,
        "api_put_calls": 0,
        "tags_removed": 0,
        "already_absent": 0,
        "errors": 0,
        "pruned_count": 0,
    }

    target_sheet_id = ie_router._resolve_tag_history_sheet_id(sheet_id)
    if not target_sheet_id:
        logger.warning("[TagRemoval] TAG_REMOVAL_HISTORY_SHEET_ID is not configured in .env; skipping.")
        return summary
    target_tab = ie_router._resolve_tag_history_tab_name(tab_name)

    agc = await ie_router._ensure_agc(agc)
    sh = await ie_router._open_by_key_with_failover(agc, target_sheet_id)
    ws = await sh.worksheet(target_tab)
    rows = await ie_router._ws_get_all_values(ws)

    if len(rows) <= 1:
        logger.info(f"[TagRemoval] '{target_tab}' has no data rows. Exiting (0 API calls).")
        return summary

    summary["checked_rows"] = len(rows) - 1
    due_rows: List[Dict[str, Any]] = []
    prune_rows: List[Tuple[int, str, datetime.date]] = []

    for r_num, row in enumerate(rows[1:], start=2):
        domain = _clean(row[0] if len(row) > 0 else "").lower()
        dp_id = _clean(row[1] if len(row) > 1 else "")
        rem_date = parse_tracker_date(row[3] if len(row) > 3 else "")
        status = _clean(row[4] if len(row) > 4 else "")
        if not domain or rem_date is None:
            continue
        if status == STATUS_TAG_REMOVED:
            if (today_date - rem_date).days >= POST_REMOVAL_RETENTION_DAYS:
                prune_rows.append((r_num - 1, domain, rem_date))
            continue
        if rem_date == today_date:
            due_rows.append({"row_num": r_num, "domain": domain, "dp_id": dp_id, "status": status})

    summary["due_today"] = len(due_rows)
    logger.info(
        f"[TagRemoval] Date={summary['today_ist']} IST | checkedRows={summary['checked_rows']} | "
        f"dueToday={len(due_rows)} | pruneEligible={len(prune_rows)}"
    )

    cell_updates: List[Dict[str, Any]] = []
    if due_rows:
        active_tokens = _load_tracxn_tokens(tokens)
        if not active_tokens:
            raise RuntimeError("No Tracxn API tokens configured in .env.")
        token_cursor = [0]

        close_sess = False
        active_sess = session
        if active_sess is None:
            active_sess = aiohttp.ClientSession()
            close_sess = True

        try:
            by_dp, by_dom, row_errors = await _batch_fetch_hashtags(
                active_sess, due_rows, active_tokens, token_cursor, summary
            )
            for item in due_rows:
                r_num = item["row_num"]
                dom = item["domain"]
                if r_num in row_errors:
                    cell_updates.append({"range": f"F{r_num}", "values": [[row_errors[r_num]]]})
                    summary["errors"] += 1
                    continue
                found = (item["dp_id"] and by_dp.get(item["dp_id"])) or by_dom.get(dom)
                if not found:
                    cell_updates.append({"range": f"F{r_num}", "values": [["Domain not found in Tracxn lookup"]]})
                    summary["errors"] += 1
                    continue

                cur_tags = found["hashTags"]
                if not any(t.lower() == TARGET_HASHTAG_LOWER for t in cur_tags):
                    cell_updates.append({"range": f"E{r_num}", "values": [[STATUS_TAG_REMOVED]]})
                    cell_updates.append({"range": f"F{r_num}", "values": [[""]]})
                    summary["already_absent"] += 1
                    logger.info(f"[TagRemoval] Row {r_num} ({dom}): '{TARGET_HASHTAG}' already absent -> '{STATUS_TAG_REMOVED}' (0 PUT calls).")
                    continue

                resolved_dp = found["domainProfileId"] or item["dp_id"]
                if not resolved_dp:
                    cell_updates.append({"range": f"F{r_num}", "values": [["Missing Domain Profile ID for hashtag update"]]})
                    summary["errors"] += 1
                    continue

                new_tags = [t for t in cur_tags if t.lower() != TARGET_HASHTAG_LOWER]
                put_url = f"{UPDATE_PROFILE_URL}?domain={urllib.parse.quote(dom, safe='')}&tab=COMPANY_PROFILE"
                put_payload = {
                    "id": resolved_dp,
                    "keywords": {"value": {"HASHTAGS": new_tags}},
                    "dataset": "internal",
                }
                summary["api_put_calls"] += 1
                put_res = await _request_tracxn_json(
                    active_sess,
                    "PUT",
                    put_url,
                    put_payload,
                    active_tokens,
                    token_cursor,
                    f"removeTag_row{r_num}_{dom}",
                )
                if put_res["ok"]:
                    cell_updates.append({"range": f"E{r_num}", "values": [[STATUS_TAG_REMOVED]]})
                    cell_updates.append({"range": f"F{r_num}", "values": [[""]]})
                    summary["tags_removed"] += 1
                    logger.info(f"[TagRemoval] Row {r_num} ({dom}): removed '{TARGET_HASHTAG}' -> '{STATUS_TAG_REMOVED}'.")
                else:
                    cell_updates.append({"range": f"F{r_num}", "values": [[put_res["error"]]]})
                    summary["errors"] += 1
                    logger.warning(f"[TagRemoval] Row {r_num} ({dom}) PUT failed -> {put_res['error']}")
        finally:
            if close_sess:
                await active_sess.close()

    if cell_updates:
        await ws.batch_update(cell_updates, value_input_option="USER_ENTERED")

    if prune_rows:
        ws_id = int(getattr(ws, "id", 0) or 0)
        delete_reqs = build_contiguous_delete_requests(ws_id, [p[0] for p in prune_rows])
        await ie_router._book_batch_update(sh, {"requests": delete_reqs})
        summary["pruned_count"] = len(prune_rows)
        pruned_desc = ", ".join(f"{dom}({dt.isoformat()})" for _idx, dom, dt in prune_rows)
        logger.info(
            f"[TagRemoval] Pruned {len(prune_rows)} expired '{STATUS_TAG_REMOVED}' row(s) "
            f"(>= {POST_REMOVAL_RETENTION_DAYS}d past Col D): {pruned_desc}"
        )

    logger.info(f"[TagRemoval] Summary: {json.dumps(summary)}")
    return summary


async def run_daily_tag_removal_scheduler(
    agc_or_getter: Any,
    *,
    target_hour: int = DAILY_TARGET_HOUR_IST,
    target_minute: int = DAILY_TARGET_MINUTE_IST,
) -> None:
    """Sleep until 00:30 IST each day and run `run_tag_removal_once` once per IST date."""
    last_run_date: Optional[datetime.date] = None
    while True:
        wait_sec = compute_seconds_until_next_ist_time(target_hour, target_minute)
        logger.info(f"[TagRemoval Scheduler] Next 00:30 IST check scheduled in {wait_sec:.0f}s.")
        await asyncio.sleep(wait_sec)
        today_ist = datetime.datetime.now(ie_router.IST).date()
        if last_run_date == today_ist:
            await asyncio.sleep(65.0)
            continue
        last_run_date = today_ist
        try:
            agc = await agc_or_getter() if callable(agc_or_getter) else agc_or_getter
            await run_tag_removal_once(agc)
        except Exception as err:
            logger.error(f"[TagRemoval Scheduler] Daily 00:30 IST run failed: {err}", exc_info=True)


def _configure_cli_logging() -> None:
    log_dir = ROOT / "Sheet1" / "Logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "tag_removal.log"
    fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    root = logging.getLogger()
    if not root.handlers:
        root.setLevel(logging.INFO)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    if not any(isinstance(h, logging.FileHandler) and Path(getattr(h, "baseFilename", "")) == log_file for h in logger.handlers):
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    logger.setLevel(logging.INFO)


async def _cli_main() -> int:
    _configure_cli_logging()
    from common.pipeline_engine import get_gspread_client

    agcm = await get_gspread_client()
    summary = await run_tag_removal_once(agcm)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_cli_main()))
