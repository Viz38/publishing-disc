import os
import sys
import json
import csv
import time
import logging
import datetime
import asyncio
from typing import List, Dict, Any, Optional, Set, Tuple
import requests
import gspread
from google.oauth2.service_account import Credentials
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

load_dotenv(os.path.join(BASE_DIR, ".env"))

from common.key_manager import TracxnKeyManager
from common.gsheet_circuit_breaker import is_csv_only_mode, set_csv_only_mode, is_doc_too_large_error
from common.domain_filter_validator import is_domain_leaked, batch_validate_domains
def classify_filter_category(
    filter_group_name: str = "",
    filter_name: str = "",
    payload_str: str = "",
) -> str:
    fg_lower = (filter_group_name or "").lower()
    text = f"{filter_group_name} {filter_name} {payload_str}".lower()
    if "bu_llm_brightdata_set3" in text or "set 3" in text or "set3" in text or "fy25 & fy24" in text:
        return "bright_data_set3"
    elif (
        "unpublished domains - product" in fg_lower
        or "unpublished domains" in text
        or "domaindbwli" in text
        or "usage" in text
        or "product - cf" in text
    ):
        return "usage_based"
    return "others"


def get_effective_budget(
    base_budget: float,
    target_date=None,
    filter_group_name: str = "",
    filter_name: str = "",
    payload_str: str = "",
) -> float:
    return base_budget
from common.dynamic_domain_fetcher import DynamicDomainFetcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("TracxnDomainIngestor")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

TARGET_SHEETS = [
    {
        "sheet_num": 1,
        "sheet_id": "1IWXqnR52IzpFewE0QS0tlJFT65nJE_fmIoJs8ps9nZo",
        "name": "Discovery Operations - Engine 1"
    },
    {
        "sheet_num": 2,
        "sheet_id": "1QGraMZOJjc-EIZlt_CieOVpr1jxw6tLa_QnWgWHou5I",
        "name": "Discovery Operations - Engine 2"
    },
    {
        "sheet_num": 3,
        "sheet_id": "1MHdkFCsoAY0V7ix_pJ5SpWFq3EFpJEug2ntJk1FkEl8",
        "name": "Discovery Operations - Engine 3"
    },
    {
        "sheet_num": 4,
        "sheet_id": "1z3wH--c2qHGlNqW0e-6Mc8IVqh_kN5_fbWjILM4FxQM",
        "name": "Discovery Operations - Engine 4"
    }
]

FUNNELS = [
    {"name": "CENTRAL FUNNEL", "id": "5dc559138787070a80be21ba"},
    {"name": "Central Funnel (Backlog)", "id": "64197f01a6dcff6572453ead"}
]

TRACXN_API_URL = "https://platform.tracxn.com/api/2.2/domains"

_use_backup_sa = False

def get_gspread_client(use_backup: Optional[bool] = None):
    global _use_backup_sa
    if use_backup is None:
        use_backup = _use_backup_sa
    primary = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    backup = os.getenv("GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON")
    creds_json = (backup or primary) if use_backup else (primary or backup)
    creds_dict = json.loads(creds_json)
    if isinstance(creds_dict.get("private_key"), str):
        creds_dict["private_key"] = creds_dict["private_key"].replace("\\n", "\n")
    creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
    return gspread.authorize(creds)

def rotate_gspread_service_account() -> bool:
    """Toggle between primary and backup Google service accounts if both are configured."""
    global _use_backup_sa
    if os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") and os.getenv("GOOGLE_BACKUP_SERVICE_ACCOUNT_JSON"):
        _use_backup_sa = not _use_backup_sa
        return True
    return False

def retry_call(fn, max_retries=10, delay=5, on_rate_limit=None):
    rate_limit_hits = 0
    for attempt in range(1, max_retries + 1):
        try:
            return fn()
        except Exception as e:
            err_str = str(e)
            non_retryable = isinstance(e, PermissionError) or type(e).__name__ in (
                "SpreadsheetNotFound",
                "WorksheetNotFound",
            ) or "403" in err_str or "404" in err_str
            if non_retryable or attempt == max_retries:
                raise
            sleep_time = delay
            if "Quota exceeded" in err_str or "429" in err_str:
                rate_limit_hits += 1
                rotated = rotate_gspread_service_account()
                if rotated and on_rate_limit:
                    try:
                        on_rate_limit()
                    except Exception as cb_err:
                        logger.warning(f"Rate-limit client refresh callback failed: {cb_err}")
                # Immediate 2s failover on odd hits when backup SA exists; once both SAs hit 429, back off properly.
                sleep_time = 2 if (rotated and rate_limit_hits % 2 == 1) else max(delay, 25)
                logger.warning(
                    f"Rate limit / 429 hit (attempt {attempt}/{max_retries})"
                    f"{' — rotated SA' if rotated else ''}. Sleeping {sleep_time}s..."
                )
            else:
                logger.warning(f"API call failed (attempt {attempt}/{max_retries}): {type(e).__name__}: {e!r}. Retrying in {sleep_time}s...")
            time.sleep(sleep_time)
            delay = min(delay * 2, 60)

EXCLUDED_OR_REJECT_HASHTAG = "bu_OR_tagremoval"


def ensure_payload_excludes_hashtag(payload: Dict[str, Any], tag: str = EXCLUDED_OR_REJECT_HASHTAG) -> Dict[str, Any]:
    """Ensure Tracxn query payload's `filter.and` excludes `tag` (both string and list forms)."""
    if not isinstance(payload, dict) or not tag:
        return payload
    flt = payload.setdefault("filter", {})
    if not isinstance(flt, dict):
        return payload
    and_list = flt.get("and")
    if not isinstance(and_list, list):
        and_list = []
        flt["and"] = and_list
    has_str = False
    has_list = False
    tag_low = tag.lower()
    for clause in and_list:
        if not isinstance(clause, dict):
            continue
        not_obj = clause.get("not")
        if not isinstance(not_obj, dict):
            continue
        ht = not_obj.get("hashTags")
        if isinstance(ht, str) and ht.strip().lower() == tag_low:
            has_str = True
        elif isinstance(ht, list) and any(str(x).strip().lower() == tag_low for x in ht):
            has_list = True
    if not has_str:
        and_list.append({"not": {"hashTags": tag}})
    if not has_list:
        and_list.append({"not": {"hashTags": [tag]}})
    return payload


class TracxnDomainIngestor:
    def __init__(self, key_manager: Optional[TracxnKeyManager] = None):
        self.key_manager = key_manager or TracxnKeyManager()
        self.gc = get_gspread_client()

    def fetch_tracxn_domains(self, payload: Dict[str, Any], max_results: int, start_offset: int = 0) -> Dict[str, Any]:
        """
        Calls Tracxn API using token rotation from TracxnKeyManager.
        Fetches up to max_results companies in pages of 100.
        """
        results = []
        total_coverage = 0
        from_offset = start_offset
        exc_retries = 0

        while len(results) < max_results:
            page_payload = dict(payload)
            page_size = min(100, max_results - len(results))
            page_payload["from"] = from_offset
            page_payload["size"] = page_size

            token = self.key_manager.get_next_token()
            if not token:
                logger.error("No active Tracxn token available!")
                break

            headers = {
                "Content-Type": "application/json",
                "accessToken": token,
                "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | Domain Ingestion | Discovery-Engine"
            }

            try:
                resp = requests.post(TRACXN_API_URL, json=page_payload, headers=headers, timeout=30)
                if resp.status_code == 200:
                    data = resp.json()
                    total_coverage = data.get("total_count", total_coverage)
                    page_items = data.get("result", [])
                    if not page_items:
                        break
                    results.extend(page_items)
                    from_offset += page_size
                    if from_offset >= total_coverage:
                        break
                elif resp.status_code == 403:
                    is_unauth = False
                    try:
                        err_data = resp.json()
                        if err_data.get("errorCode") == 403000000 or "unauthorized" in str(err_data.get("message", "")).lower():
                            is_unauth = True
                    except Exception:
                        if "unauthorized" in resp.text.lower():
                            is_unauth = True

                    if is_unauth and page_payload.get("dataset") != "search":
                        logger.info(f"Tracxn 403000000 unauthorized dataset error on '{page_payload.get('dataset')}'. Falling back to 'search' without penalizing token.")
                        payload["dataset"] = "search"
                        page_payload["dataset"] = "search"
                        continue

                    self.key_manager.handle_http_error(token, resp.status_code)
                    logger.warning(f"Tracxn token invalid/expired (status {resp.status_code}). Rotating token...")
                    continue
                elif resp.status_code == 401:
                    self.key_manager.handle_http_error(token, resp.status_code)
                    logger.warning(f"Tracxn token invalid/expired (status {resp.status_code}). Rotating token...")
                    continue
                elif resp.status_code == 429:
                    self.key_manager.handle_http_error(token, resp.status_code)
                    logger.warning("Tracxn rate limit 429 hit. Rotating token...")
                    time.sleep(2)
                    continue
                else:
                    self.key_manager.handle_http_error(token, resp.status_code)
                    logger.warning(f"Tracxn error status {resp.status_code}: {resp.text[:200]}")
                    break
            except Exception as e:
                exc_retries += 1
                logger.error(f"Tracxn request exception (attempt {exc_retries}/3): {e}")
                if "timeout" in str(e).lower() and payload.get("dataset") != "search":
                    logger.info("Tracxn timeout hit; falling back to dataset='search'...")
                    payload["dataset"] = "search"
                    page_payload["dataset"] = "search"
                if exc_retries >= 3:
                    logger.warning(f"Exceeded 3 retry attempts on Tracxn API. Breaking.")
                    break
                time.sleep(2)
                continue

        return {"total_coverage": total_coverage, "items": results[:max_results]}

    def parse_company_to_57col(
        self,
        company: Dict[str, Any],
        funnel_name: str,
        funnel_id: str,
        filter_group_name: str,
        filter_group_id: str,
        filter_name: str,
        filter_id: str,
        payload_str: str,
        added_time_str: str,
        source: str = "",
    ) -> List[Any]:
        row = [""] * 41

        domain = company.get("domain", "")
        profile_id = company.get("domainProfileId", "") or company.get("id", "")
        platform_link = (
            f"https://platform.tracxn.com/e/company/companyprofile/{profile_id}/"
            if profile_id else company.get("tracxnUrl", "")
        )

        row[0] = company.get("ticket_id", "")  # Col A: Ticket ID
        row[1] = domain         # Col B: Domain
        row[2] = profile_id     # Col C: Domain Profile ID
        row[3] = platform_link  # Col D: Platform link
        row[4] = added_time_str or datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")  # Col E: Engine Pick Time
        row[40] = str(source or filter_group_name or "").strip()  # Col AO: Source
        return row

    def repopulate_clean_domains(
        self,
        fetch_fn,
        budget: int,
        fleet_seen: Set[str],
        daily_seen: Set[str],
        filter_metadata: Dict[str, Any],
        max_loop_iterations: int = 20,
        historical_seen: Optional[Set[str]] = None
    ) -> List[List[Any]]:
        """
        Executes the self-healing ingestion loop:
        1. Ingests domains from fetch_fn.
        2. Evaluates the 3 criteria (sameAs, status == PUBLISHED, feeds tagged) -> removes invalid.
        3. Evaluates duplicates (intra-batch, fleet_seen from prior sheets, daily_seen, 7-day historical_seen) -> removes duplicates.
        4. Repopulates the removed count from fetch_fn.
        5. Loops steps 2-4 until budget is fulfilled with 100% clean, unique domains.
        """
        clean_rows: List[List[Any]] = []
        clean_domains: Set[str] = set()
        offset = 0
        loop_count = 0

        while len(clean_rows) < budget and loop_count < max_loop_iterations:
            loop_count += 1
            needed = budget - len(clean_rows)
            page_size = max(needed, 100)
            items = fetch_fn(page_size, offset)
            if not items:
                break
            offset += len(items)

            for item in items:
                dom = (item.get("domain") or "").strip().lower()
                if not dom or "." not in dom:
                    continue

                # Step 2: Check 3 criteria
                is_leaked, reason = is_domain_leaked(item)
                if is_leaked:
                    logger.info(f"Purging leaked domain '{dom}' (Reason: {reason})")
                    continue

                # Step 3: Check duplicates (fleet, today's daily, 7-day history)
                if dom in clean_domains or dom in fleet_seen or dom in daily_seen or (historical_seen and dom in historical_seen):
                    logger.info(f"Purging duplicate domain '{dom}' (already in active fleet or 7-day history)")
                    continue

                # Step 4: Add clean row
                clean_domains.add(dom)
                row_57 = self.parse_company_to_57col(
                    company=item,
                    funnel_name=filter_metadata.get("funnel_name", ""),
                    funnel_id=filter_metadata.get("funnel_id", ""),
                    filter_group_name=filter_metadata.get("filter_group_name", ""),
                    filter_group_id=filter_metadata.get("filter_group_id", ""),
                    filter_name=filter_metadata.get("filter_name", ""),
                    filter_id=filter_metadata.get("filter_id", ""),
                    payload_str=filter_metadata.get("payload_str", ""),
                    added_time_str=filter_metadata.get("added_time_str", "")
                )
                clean_rows.append(row_57)
                if len(clean_rows) >= budget:
                    break

        return clean_rows

    def audit_and_repopulate_rows(
        self,
        candidate_rows: List[List[Any]],
        fetch_replacement_fn,
        target_budget: int,
        fleet_seen: Set[str],
        daily_seen: Set[str],
        filter_metadata: Dict[str, Any],
        max_loop_iterations: int = 20,
        historical_seen: Optional[Set[str]] = None
    ) -> List[List[Any]]:
        """
        Post-ingestion validation, deduplication, and self-healing repopulation:
        1. Checks all candidate rows for the 3 criteria (via batch_validate_domains).
        2. Discards leaked rows and duplicate rows (including 7-day historical).
        3. Fetches replacement domains using fetch_replacement_fn.
        4. Validates replacements against the 3 criteria and duplicates.
        5. Loops until target_budget of 100% clean, verified, non-duplicate rows is reached.
        """
        # Step 1: Batch validate initial candidates (Col B / index 1 is Domain in 38-col schema)
        candidate_domains = [r[1].strip().lower() for r in candidate_rows if r and len(r) > 1 and r[1]]
        val_map = batch_validate_domains(candidate_domains)

        clean_rows: List[List[Any]] = []
        clean_domains: Set[str] = set()

        for r in candidate_rows:
            if not r or len(r) <= 1 or not r[1]:
                continue
            dom = r[1].strip().lower()
            is_leaked, reason = val_map.get(dom, (False, ""))
            if is_leaked:
                logger.info(f"Post-ingestion audit purged leaked domain '{dom}' (Reason: {reason})")
                continue
            if dom in clean_domains or dom in fleet_seen or dom in daily_seen or (historical_seen and dom in historical_seen):
                logger.info(f"Post-ingestion audit purged duplicate domain '{dom}' (already in fleet or 7-day history)")
                continue
            clean_domains.add(dom)
            clean_rows.append(r)

        # Step 2: Repopulate if short of budget
        loop_count = 0
        while len(clean_rows) < target_budget and loop_count < max_loop_iterations:
            loop_count += 1
            needed = target_budget - len(clean_rows)
            rep_items = fetch_replacement_fn(needed, filter_metadata)
            if not rep_items:
                break

            potential_candidates = []
            for item in rep_items:
                dom = (item.get("domain") or "").strip().lower()
                if not dom or "." not in dom:
                    continue
                is_leaked, reason = is_domain_leaked(item)
                if is_leaked:
                    logger.info(f"Purging leaked replacement domain '{dom}' (Reason: {reason})")
                    continue
                if dom in clean_domains or dom in fleet_seen or dom in daily_seen or (historical_seen and dom in historical_seen):
                    logger.info(f"Purging duplicate replacement domain '{dom}'")
                    continue
                potential_candidates.append(item)

            if not potential_candidates:
                continue

            # Batch validate remaining candidates
            rep_doms = [(it.get("domain") or "").strip().lower() for it in potential_candidates]
            rep_val_map = batch_validate_domains(rep_doms)

            for item in potential_candidates:
                dom = (item.get("domain") or "").strip().lower()
                is_leaked, reason = rep_val_map.get(dom, (False, ""))
                if is_leaked:
                    logger.info(f"Purging leaked replacement domain '{dom}' after validation (Reason: {reason})")
                    continue
                if dom in clean_domains:
                    continue

                clean_domains.add(dom)
                row_57 = self.parse_company_to_57col(
                    company=item,
                    funnel_name=filter_metadata.get("funnel_name", ""),
                    funnel_id=filter_metadata.get("funnel_id", ""),
                    filter_group_name=filter_metadata.get("filter_group_name", ""),
                    filter_group_id=filter_metadata.get("filter_group_id", ""),
                    filter_name=filter_metadata.get("filter_name", ""),
                    filter_id=filter_metadata.get("filter_id", ""),
                    payload_str=filter_metadata.get("payload_str", ""),
                    added_time_str=filter_metadata.get("added_time_str", "")
                )
                clean_rows.append(row_57)
                if len(clean_rows) >= target_budget:
                    break

        return clean_rows

    @staticmethod
    def _clean_ticket_domain(raw_dom: str) -> str:
        d = (raw_dom or "").strip().lower()
        d = d.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0].strip()
        if d.startswith("www."):
            d = d[4:]
        return d

    @staticmethod
    def _open_ticket_worksheet(sh: Any, tsid: str, is_secondary: bool, secondary_gid: int = 1281303344) -> Any:
        """Open Tracking Sheet (TS1 index 0) or TS2 `DB` tab (gid=1281303344, never `DB_old`)."""
        if is_secondary:
            if hasattr(sh, "get_worksheet_by_id"):
                try:
                    return sh.get_worksheet_by_id(secondary_gid)
                except Exception:
                    pass
            try:
                return sh.worksheet("DB")
            except Exception:
                pass
        return sh.get_worksheet(0)

    @staticmethod
    def _ticket_sheet_url(sheet_id: str, gid: int = 0) -> str:
        sid = str(sheet_id or "").strip()
        if not sid:
            return ""
        return f"https://docs.google.com/spreadsheets/d/{sid}/edit?gid={int(gid)}#gid={int(gid)}"

    @staticmethod
    def _is_open_or_blank_status(val: Any) -> bool:
        """Return True iff cell text is empty or 'open' (case-insensitive)."""
        return str(val or "").strip().lower() in ("", "open")

    @classmethod
    def _is_ticket_row_eligible(
        cls,
        er: List[Any],
        *,
        is_ts1: bool,
        is_secondary: bool,
    ) -> bool:
        """Check Col Q blank AND TS1 Cols J/K/L or TS2 Col I are empty/'open' (case-insensitive)."""
        col_q = str(er[16] if len(er) > 16 else "").strip()
        if col_q:
            return False
        if is_ts1:
            return all(cls._is_open_or_blank_status(er[c] if len(er) > c else "") for c in (9, 10, 11))
        if is_secondary:
            return cls._is_open_or_blank_status(er[8] if len(er) > 8 else "")
        return True

    def _collect_ticket_maps(
        self,
        extra_sheet_id: str,
        secondary_ticket_sheet_id: str,
        s_name: str,
        refresh_fn: Any,
        secondary_gid: int = 1281303344,
    ) -> Tuple[Dict[str, str], List[Tuple[str, str, str, str]]]:
        """
        Load Ticket IDs across ALL rows in TS1 and TS2 (`DB` gid=1281303344),
        preferring blank Col Q rows when duplicates exist. Collect extra_open_rows
        strictly from TS1 open rows with valid Domain Profile IDs, and track
        per-domain source URLs on `self._last_ticket_source_urls`.
        """
        ticket_sheet_ids: List[str] = []
        for tsid in (extra_sheet_id, secondary_ticket_sheet_id):
            if tsid and tsid not in ticket_sheet_ids:
                ticket_sheet_ids.append(tsid)

        ticket_map: Dict[str, str] = {}
        ticket_is_open: Dict[str, bool] = {}
        ticket_source_url_map: Dict[str, str] = {}
        extra_open_rows: List[Tuple[str, str, str, str]] = []
        extra_open_seen: Set[str] = set()
        ts1_missing_dp_rows: Dict[str, int] = {}

        for tsid in ticket_sheet_ids:
            is_ts1 = (tsid == extra_sheet_id)
            is_secondary = (tsid == secondary_ticket_sheet_id and not is_ts1)
            sheet_url = self._ticket_sheet_url(tsid, secondary_gid if is_secondary else 0)
            try:
                logger.info(f"[{s_name}] Pre-fetching tickets from {tsid}...")
                extra_sh = retry_call(
                    lambda sid=tsid: self.gc.open_by_key(sid),
                    max_retries=3,
                    delay=2,
                    on_rate_limit=refresh_fn,
                )
                extra_ws = self._open_ticket_worksheet(extra_sh, tsid, is_secondary=is_secondary, secondary_gid=secondary_gid)
                extra_rows = retry_call(
                    lambda ws=extra_ws: ws.get_all_values(),
                    max_retries=3,
                    delay=2,
                    on_rate_limit=refresh_fn,
                ) or []
                for row_idx_1, er in enumerate(extra_rows[1:], start=2):
                    if not er or len(er) <= 2:
                        continue
                    dom_norm = self._clean_ticket_domain(er[2] if len(er) > 2 else "")
                    if not dom_norm or "tracxn.com" in dom_norm or "." not in dom_norm:
                        continue
                    is_open = self._is_ticket_row_eligible(
                        er,
                        is_ts1=is_ts1,
                        is_secondary=is_secondary,
                    )
                    ticket_id = str(er[0] or "").strip()
                    if ticket_id:
                        prev_open = ticket_is_open.get(dom_norm)
                        same_sheet = (ticket_source_url_map.get(dom_norm) == sheet_url)
                        # Primary sheet (TS1) wins over secondary fallback (TS2); within the same sheet prefer open/latest
                        if dom_norm not in ticket_map or (same_sheet and ((is_open and not prev_open) or is_open == prev_open)):
                            ticket_map[dom_norm] = ticket_id
                            ticket_is_open[dom_norm] = is_open
                            if sheet_url:
                                ticket_source_url_map[dom_norm] = sheet_url

                    # Collect open unassigned extra domains from TS1 (including missing-DP rows for Tracxn creation)
                    if is_ts1 and is_open and dom_norm not in extra_open_seen:
                        raw_profile_id = str(er[3] if len(er) > 3 else "").strip()
                        has_valid_dp = bool(
                            raw_profile_id
                            and " " not in raw_profile_id
                            and len(raw_profile_id) <= 40
                            and not raw_profile_id.lower().startswith("request")
                        )
                        profile_id = raw_profile_id if has_valid_dp else ""
                        if not profile_id:
                            ts1_missing_dp_rows[dom_norm] = row_idx_1
                        extra_open_seen.add(dom_norm)
                        if sheet_url:
                            ticket_source_url_map.setdefault(dom_norm, sheet_url)
                        platform_link = (
                            f"https://platform.tracxn.com/e/company/companyprofile/{profile_id}/"
                            if profile_id else (str(er[5]).strip() if len(er) > 5 else "")
                        )
                        extra_open_rows.append((ticket_id, dom_norm, profile_id, platform_link))
                logger.info(f"[{s_name}] Mapped {len(ticket_map)} ticket IDs (after {tsid}, extra_open={len(extra_open_rows)}).")
            except Exception as e:
                logger.warning(f"[{s_name}] Failed to fetch tickets from {tsid}: {type(e).__name__}: {e!r}")

        self._last_ticket_source_urls = ticket_source_url_map
        self._last_ts1_missing_dp_rows = ts1_missing_dp_rows
        return ticket_map, extra_open_rows

    def _resolve_and_backfill_extra_rows(
        self,
        extra_rows: List[Tuple[str, str, str, str]],
        extra_sheet_id: str,
        s_name: str,
        refresh_fn: Any,
    ) -> List[Tuple[str, str, str, str]]:
        """
        Ensure any TS1 open rows missing a Domain Profile ID are created/resolved on
        Tracxn first (single-dot or DoubleDot VD), exclude subdomains with an existing
        parent root domain, and backfill resolved IDs to TS1 Col D & Col F.
        """
        if not extra_rows:
            return extra_rows

        missing_domains = [dom for _tid, dom, pid, _link in extra_rows if dom and not str(pid or "").strip()]
        if not missing_domains:
            return extra_rows

        from common.domain_creator import ensure_domains_on_tracxn

        res_map = ensure_domains_on_tracxn(missing_domains, key_manager=self.key_manager)
        ts1_row_map: Dict[str, int] = dict(getattr(self, "_last_ts1_missing_dp_rows", {}) or {})
        ts1_updates: List[Dict[str, Any]] = []
        resolved_rows: List[Tuple[str, str, str, str]] = []

        for ticket_id, dom, pid, platform_link in extra_rows:
            if str(pid or "").strip():
                resolved_rows.append((ticket_id, dom, pid, platform_link))
                continue

            info = res_map.get(dom, {})
            st = str(info.get("status") or "")
            new_dp = str(info.get("domain_profile_id") or "").strip()

            if st == "parent_domain_exists":
                logger.info(f"[{s_name}] Skipping TS1 subdomain '{dom}' (Parent Domain Exists: {info.get('parent_domain')}).")
                continue
            if not new_dp:
                logger.warning(f"[{s_name}] Could not resolve/create Tracxn ID for TS1 domain '{dom}' ({st}: {info.get('error_message')}).")
                continue

            new_link = f"https://platform.tracxn.com/e/company/companyprofile/{new_dp}/"
            resolved_rows.append((ticket_id, dom, new_dp, new_link))
            ts1_row_num = ts1_row_map.get(dom)
            if ts1_row_num:
                ts1_updates.append({"range": f"D{ts1_row_num}", "values": [[new_dp]]})
                ts1_updates.append({"range": f"F{ts1_row_num}", "values": [[new_link]]})

        if ts1_updates and extra_sheet_id:
            try:
                ts1_sh = retry_call(
                    lambda: self.gc.open_by_key(extra_sheet_id),
                    max_retries=3,
                    delay=2,
                    on_rate_limit=refresh_fn,
                )
                ts1_ws = ts1_sh.get_worksheet(0)
                retry_call(
                    lambda: ts1_ws.batch_update(ts1_updates, value_input_option="USER_ENTERED"),
                    max_retries=3,
                    delay=3,
                    on_rate_limit=refresh_fn,
                )
                logger.info(f"[{s_name}] Backfilled {len(ts1_updates) // 2} created/resolved Domain Profile ID(s) into TS1.")
            except Exception as ts1_err:
                logger.warning(f"[{s_name}] Failed writing created DP IDs back to TS1: {ts1_err}")

        return resolved_rows

    def ingest_domains_for_sheet(
        self,
        sheet_cfg: Dict[str, Any],
        clear_first: bool = True,
        fleet_seen: Optional[Set[str]] = None,
        append_only: Optional[bool] = None,
    ) -> int:
        s_name = sheet_cfg["name"]
        s_id = sheet_cfg["sheet_id"]
        if fleet_seen is None:
            fleet_seen = set()
        logger.info(f"\n==========================================")
        logger.info(f"[{s_name}] Ingesting fresh domains (Sheet ID: {s_id}, fleet_seen: {len(fleet_seen)})...")
        logger.info(f"==========================================")

        target_ws_name = (os.getenv("CF_EXTRACTING_SHEET_NAME", "Console") or "Console").strip()
        sh = None
        db_ws = None

        def _open_sheet_and_ws():
            nonlocal sh, db_ws
            sh = self.gc.open_by_key(s_id)
            for candidate_name in (target_ws_name, "Console", "CF_IF_Engine_Database"):
                if not candidate_name:
                    continue
                try:
                    db_ws = sh.worksheet(candidate_name)
                    return sh, db_ws
                except Exception:
                    continue
            db_ws = sh.get_worksheet(0)
            return sh, db_ws

        def _refresh_gspread_handles():
            self.gc = get_gspread_client()
            _open_sheet_and_ws()

        retry_call(_open_sheet_and_ws, on_rate_limit=_refresh_gspread_handles)

        # 1. Read Payload Tab (from local 'Source Mapping' tab)
        from common.budget_allocator import load_payload_rows_for_sheet
        try:
            payload_rows, source_desc = retry_call(
                lambda: load_payload_rows_for_sheet(self.gc, s_id, s_name, sheet_cfg.get("sheet_num")),
                on_rate_limit=_refresh_gspread_handles,
            )
            logger.info(f"[{s_name}] Payloads loaded successfully from {source_desc} ({len(payload_rows)-2} definition rows)")
        except Exception as e:
            logger.error(f"[{s_name}] Failed to load payloads: {e}")
            return 0

        if len(payload_rows) < 3:
            logger.warning(f"[{s_name}] No payload definitions in '{source_desc}'.")
            return 0

        # Resolve local sheet directory for CSV-only mode
        from common.fleet_deduplicator import TARGET_SHEETS as FLEET_TARGET_SHEETS
        folder = sheet_cfg.get("folder")
        if not folder:
            for ts in FLEET_TARGET_SHEETS:
                if ts.get("id") == s_id or ts.get("sheet_id") == s_id:
                    folder = ts.get("folder")
                    break
        if not folder and "sheet_num" in sheet_cfg:
            folder = f"Sheet{sheet_cfg['sheet_num']}"
        sheet_dir = os.path.join(BASE_DIR, folder) if folder else None

        use_csv_only = is_csv_only_mode(sheet_dir) if sheet_dir else False
        if use_csv_only and sheet_dir and db_ws is not None and db_ws.row_count < 20000:
            logger.info(f"[{s_name}] Clearing stale .csv_only_mode flag (worksheet rows={db_ws.row_count}).")
            set_csv_only_mode(sheet_dir, False)
            use_csv_only = False

        if append_only is not None:
            clear_first = not bool(append_only)

        existing_console_seen: Set[str] = set()
        base_write_row = 3

        # 2. Clear Database if requested (Rows 3+, Columns A:AO), OR inspect existing rows for incremental append
        if clear_first and not use_csv_only:
            last_row = db_ws.row_count
            if last_row > 2:
                try:
                    logger.info(f"[{s_name}] Clearing old data from Row 3 to Row {last_row}...")
                    retry_call(
                        lambda: db_ws.batch_clear([f"A3:AO{last_row}"]),
                        max_retries=5,
                        delay=15,
                        on_rate_limit=_refresh_gspread_handles,
                    )
                    logger.info(f"[{s_name}] Database cleared successfully.")
                except Exception as ce:
                    if is_doc_too_large_error(ce):
                        logger.critical(f"[{s_name}] 🚨 Database clear failed (doc too large: {ce})! Switching to CSV-only mode.")
                        use_csv_only = True
                        if sheet_dir:
                            set_csv_only_mode(sheet_dir, True)
                    else:
                        logger.error(f"[{s_name}] ⚠️ Database clear failed after retries ({ce}); continuing in sheet mode.")
        elif not clear_first:
            if not use_csv_only and db_ws is not None:
                try:
                    existing_vals = retry_call(
                        lambda: db_ws.get_all_values(),
                        max_retries=3,
                        delay=5,
                        on_rate_limit=_refresh_gspread_handles,
                    ) or []
                    last_pop = 2
                    for r_idx_1, er in enumerate(existing_vals[2:], start=3):
                        if er and any(str(c or "").strip() for c in er):
                            last_pop = r_idx_1
                        dom_val = self._clean_ticket_domain(er[1] if len(er) > 1 else "")
                        if dom_val and "." in dom_val:
                            existing_console_seen.add(dom_val)
                    base_write_row = last_pop + 1
                    logger.info(f"[{s_name}] Incremental append mode: {len(existing_console_seen)} existing domains; appending from Row {base_write_row}.")
                except Exception as ex_read:
                    logger.warning(f"[{s_name}] Could not read existing Console rows before append: {ex_read}")
            elif use_csv_only and sheet_dir:
                local_sheet_csv = os.path.join(sheet_dir, "local_sheet.csv")
                if os.path.exists(local_sheet_csv):
                    try:
                        with open(local_sheet_csv, "r", encoding="utf-8", errors="ignore") as f_ex:
                            for er in csv.reader(f_ex):
                                dom_val = self._clean_ticket_domain(er[1] if len(er) > 1 else "")
                                if dom_val:
                                    existing_console_seen.add(dom_val)
                    except Exception:
                        pass

        # 3. Process each payload row
        from common.fleet_deduplicator import (
            DailyProcessedRegistry,
            TARGET_SHEETS as FLEET_TARGET_SHEETS,
            clean_and_deduplicate_all_sheets
        )
        registry = DailyProcessedRegistry()
        daily_seen = set()
        historical_seen = set()
        logger.info(f"[{s_name}] 7-day historical & daily registry exclusion disabled for OR Engine (unique domains).")

        cross_sheet_seen = set()
        fleet_count_cfg = int(os.getenv("FLEET_SHEETS", str(len(FLEET_TARGET_SHEETS) or 1)) or 1)
        if fleet_count_cfg > 1 and len(FLEET_TARGET_SHEETS) > 1:
            seen_sids = {s_id}
            all_other_sheets = []
            for s_cfg in list(FLEET_TARGET_SHEETS):
                sid = s_cfg.get("id")
                if sid and sid not in seen_sids:
                    seen_sids.add(sid)
                    all_other_sheets.append(s_cfg)
            for other_s in all_other_sheets:
                try:
                    other_sh = retry_call(lambda osid=other_s["id"]: self.gc.open_by_key(osid), max_retries=2, delay=2, on_rate_limit=_refresh_gspread_handles)
                    other_ws = other_sh.worksheet("Console")
                    col_vals = other_ws.col_values(2)
                    for d in col_vals[2:]:
                        if d and d.strip():
                            cross_sheet_seen.add(d.strip().lower())
                except Exception as ex:
                    logger.warning(f"[{s_name}] Could not load domains from {other_s.get('name', other_s.get('id'))} for cross-sheet exclusion: {ex}")
            logger.info(f"[{s_name}] Loaded {len(cross_sheet_seen)} active domains from other fleet sheets to exclude.")

        # Pre-fetch Ticket IDs across TS1 (idx 0) and TS2 DB (gid=1281303344)
        extra_sheet_id = os.getenv("EXTRA_DOMAINS_SHEET_ID", "1XYUucPCGEMYD1e_3u_GAGHpUUL0XUk9EznF6aHoLaMo").strip()
        secondary_ticket_sheet_id = os.getenv("SECONDARY_TICKET_SHEET_ID", "1N_eEkkNPaKSdNn_gQXVoILAza6uF9rm897eqT4svRMM").strip()
        secondary_gid = int(os.getenv("SECONDARY_TICKET_GID", "1281303344") or 1281303344)
        self._last_ticket_source_urls = {}
        ticket_map, extra_open_rows = self._collect_ticket_maps(
            extra_sheet_id=extra_sheet_id,
            secondary_ticket_sheet_id=secondary_ticket_sheet_id,
            s_name=s_name,
            refresh_fn=_refresh_gspread_handles,
            secondary_gid=secondary_gid,
        )
        ticket_source_map: Dict[str, str] = dict(getattr(self, "_last_ticket_source_urls", {}) or {})
        default_ts1_url = self._ticket_sheet_url(extra_sheet_id, 0)

        new_rows_57 = []
        domain_seen = existing_console_seen | set(daily_seen) | set(historical_seen) | cross_sheet_seen | fleet_seen
        added_time_str = datetime.datetime.now().strftime("%d/%b/%Y %H:%M:%S")

        # Row 0 & 1 are headers, payload data starts at row index 2 (Row 3/4)
        for idx in range(2, len(payload_rows)):
            p_row = payload_rows[idx]
            if not p_row or not p_row[0]:
                continue

            filter_group_name = p_row[0]
            filter_name = p_row[1] if len(p_row) > 1 else ""
            filter_id = p_row[2] if len(p_row) > 2 else ""
            raw_payload = p_row[10] if len(p_row) > 10 and p_row[10] else (p_row[3] if len(p_row) > 3 else "")
            filter_group_id = p_row[4] if len(p_row) > 4 else ""
            
            custom_payload_template = None
            if raw_payload and raw_payload.strip():
                try:
                    parsed_p = json.loads(raw_payload.strip())
                    if isinstance(parsed_p, dict):
                        custom_payload_template = parsed_p
                        logger.info(f"[{s_name}] Using dynamic sheet payload from tab for '{filter_name}' ({len(raw_payload)} chars)")
                except Exception as pe:
                    logger.warning(f"[{s_name}] Could not parse JSON payload from sheet for '{filter_name}': {pe}")

            budget_str = p_row[5].replace(",", "").strip() if len(p_row) > 5 else ""
            if budget_str:
                try:
                    budget = int(budget_str)
                except ValueError:
                    budget = 0

                if budget <= 0:
                    logger.info(f"[{s_name}] Skipping payload '{filter_name}' (explicit budget 0)")
                    continue

                effective_b = get_effective_budget(
                    budget,
                    filter_group_name=filter_group_name,
                    filter_name=filter_name,
                    payload_str=raw_payload,
                )
                if effective_b != budget:
                    cat = classify_filter_category(filter_group_name, filter_name, raw_payload)
                    logger.info(f"[{s_name}] 🏖️ Weekend 10k fleet policy applied: {budget} -> {effective_b} for '{filter_name}' (category: {cat})")
                budget = effective_b
            else:
                budget = float("inf")
                logger.info(f"[{s_name}] No budget count specified for payload '{filter_name}'. Clearing all available domains.")

            funnel_selection = p_row[7] if len(p_row) > 7 else "All"

            active_funnels = []
            if "All" in funnel_selection or not funnel_selection:
                active_funnels = FUNNELS
            else:
                active_funnels = [f for f in FUNNELS if f["name"] == funnel_selection or f["id"] == funnel_selection]
                if not active_funnels:
                    active_funnels = FUNNELS

            logger.info(f"[{s_name}] Processing payload '{filter_name}' (Filter ID: {filter_id}, Budget: {budget})")

            cf_coverage = 0
            backlog_coverage = 0
            domain_added_count = 0

            for funnel in active_funnels:
                f_name = funnel["name"]
                f_id = funnel["id"]

                if custom_payload_template:
                    query_payload = json.loads(json.dumps(custom_payload_template))
                    ensure_payload_excludes_hashtag(query_payload, EXCLUDED_OR_REJECT_HASHTAG)
                    payload_str = json.dumps(query_payload)
                else:
                    query_payload = {
                        "sort": [{"sortField": "funnelStatusUpdatedDate", "order": "ASC"}],
                        "filter": {
                            "funnelId": [f_id],
                            "funnelFilterId": [filter_id]
                        },
                        "from": 0,
                        "size": 100,
                        "datatype": "companies",
                        "dataset": "funnelassignment"
                    }
                    ensure_payload_excludes_hashtag(query_payload, EXCLUDED_OR_REJECT_HASHTAG)
                    payload_str = json.dumps(query_payload)

                # If assigned budget is already satisfied from previous funnels,
                # do a lightweight coverage query (size=1) solely to update metadata
                if domain_added_count >= budget:
                    cov_res = self.fetch_tracxn_domains(query_payload, max_results=1)
                    cov = cov_res.get("total_coverage", 0)
                    if f_id == "5dc559138787070a80be21ba":
                        cf_coverage = cov
                    else:
                        backlog_coverage = cov
                    continue

                needed_for_funnel = budget - domain_added_count
                fetcher = DynamicDomainFetcher(
                    key_manager=self.key_manager,
                    stagnation_item_threshold=2500,
                    max_window_coverage=85000,
                )

                def accept_item_fn(item: Dict[str, Any]) -> bool:
                    nonlocal domain_added_count
                    dom = (item.get("domain") or "").strip().lower()
                    if not dom or "." not in dom:
                        return False

                    # Step 2: Check 3 criteria in-flight
                    is_leaked, reason = is_domain_leaked(item)
                    if is_leaked:
                        logger.info(f"[{s_name}] Purging leaked domain '{dom}' in-flight (Reason: {reason})")
                        return False

                    # Step 3: Check duplicates (fleet, daily, intra-batch)
                    if dom in domain_seen:
                        return False

                    domain_seen.add(dom)
                    item_with_ticket = item if item.get("ticket_id") or dom not in ticket_map else {**item, "ticket_id": ticket_map[dom]}
                    row_source = ticket_source_map.get(dom) or (default_ts1_url if item_with_ticket.get("ticket_id") else filter_group_name)
                    row_57 = self.parse_company_to_57col(
                        company=item_with_ticket,
                        funnel_name=f_name,
                        funnel_id=f_id,
                        filter_group_name=filter_group_name,
                        filter_group_id=filter_group_id,
                        filter_name=filter_name,
                        filter_id=filter_id,
                        payload_str=payload_str,
                        added_time_str=added_time_str,
                        source=row_source,
                    )
                    new_rows_57.append(row_57)
                    domain_added_count += 1
                    return True

                fetch_res = fetcher.fetch_for_budget(
                    base_payload=query_payload,
                    budget=needed_for_funnel,
                    accept_item_fn=accept_item_fn,
                    source_label=s_name,
                    filter_name=filter_name,
                )

                funnel_coverage = fetch_res.total_coverage
                if f_id == "5dc559138787070a80be21ba":
                    cf_coverage = funnel_coverage
                else:
                    backlog_coverage = funnel_coverage

                if custom_payload_template:
                    break

            # Update coverage in payload tab if local payload worksheet exists
            payload_ws = locals().get("payload_ws")
            if payload_ws:
                payload_row_num = idx + 1
                update_range = f"O{payload_row_num}:Q{payload_row_num}"
                try:
                    retry_call(lambda: payload_ws.update(
                        range_name=update_range,
                        values=[[cf_coverage, backlog_coverage, domain_added_count]]
                    ), max_retries=2, delay=1)
                except Exception as e:
                    logger.warning(f"[{s_name}] Could not update payload coverage cells: {e}")

        # 3.5. Pick remaining extra domains from EXTRA_DOMAINS_SHEET_ID that did not come via payloads
        if extra_open_rows:
            extra_open_rows = self._resolve_and_backfill_extra_rows(
                extra_rows=extra_open_rows,
                extra_sheet_id=extra_sheet_id,
                s_name=s_name,
                refresh_fn=_refresh_gspread_handles,
            )
            extra_added = 0
            for ticket_id, dom, profile_id, platform_link in extra_open_rows:
                if dom in domain_seen:
                    continue
                domain_seen.add(dom)
                row_41 = [""] * 41
                row_41[0] = ticket_id
                row_41[1] = dom
                row_41[2] = profile_id
                row_41[3] = platform_link
                row_41[4] = added_time_str
                row_41[40] = ticket_source_map.get(dom) or default_ts1_url
                new_rows_57.append(row_41)
                extra_added += 1
            logger.info(f"[{s_name}] Added {extra_added} extra domains from {extra_sheet_id}.")

        # 4. Post-Ingestion Audit & Criteria Verification across candidate rows (Col B / index 1 is Domain)
        if new_rows_57:
            logger.info(f"[{s_name}] Running post-ingestion verification across {len(new_rows_57)} candidate domains...")
            candidate_domains = [r[1].strip().lower() for r in new_rows_57 if r and len(r) > 1 and r[1]]
            dp_id_map = {
                r[1].strip().lower(): str(r[2]).strip()
                for r in new_rows_57
                if r and len(r) > 2 and r[1] and str(r[2]).strip()
            }
            val_map = batch_validate_domains(candidate_domains, domain_profile_ids=dp_id_map)

            verified_rows = []
            leaked_purged = 0
            dups_purged = 0
            sheet_clean_doms = set()

            for r in new_rows_57:
                if not r or len(r) <= 1 or not r[1]:
                    continue
                dom = r[1].strip().lower()
                is_leaked, reason = val_map.get(dom, (False, ""))
                if is_leaked:
                    logger.warning(f"[{s_name}] Post-ingestion audit purged leaked domain '{dom}' (Reason: {reason})")
                    leaked_purged += 1
                    continue
                if dom in sheet_clean_doms or dom in existing_console_seen or dom in fleet_seen or dom in daily_seen or (historical_seen and dom in historical_seen):
                    logger.warning(f"[{s_name}] Post-ingestion audit purged duplicate domain '{dom}'")
                    dups_purged += 1
                    continue
                sheet_clean_doms.add(dom)
                verified_rows.append(r)

            logger.info(f"[{s_name}] Post-ingestion audit complete: {len(verified_rows)} verified clean, {leaked_purged} leaked purged, {dups_purged} duplicates purged.")
            new_rows_57 = verified_rows
            fleet_seen.update(sheet_clean_doms)

        # 5. Write new domains to Console starting at Row 3 (or local_sheet.csv if CSV-only mode)
        if new_rows_57:
            total_new = len(new_rows_57)
            logger.info(f"[{s_name}] Total unique domains collected: {total_new}. Writing rows...")

            # Record newly ingested clean domains into the daily processed registry
            new_clean_doms = [r[1].strip().lower() for r in new_rows_57 if r and len(r) > 1 and r[1]]
            if new_clean_doms:
                try:
                    registry.record_daily_processed(new_clean_doms)
                    logger.info(f"[{s_name}] 📝 Recorded {len(new_clean_doms)} unique domains into daily processed registry.")
                except Exception as rpe:
                    logger.warning(f"[{s_name}] Could not record ingested domains into daily registry: {rpe}")

            if not use_csv_only:
                try:
                    # Ensure row & 41-col capacity (preserve user-added trailing columns >= 41)
                    target_needed_rows = base_write_row + total_new + 10
                    if db_ws.row_count < target_needed_rows or int(getattr(db_ws, "col_count", 41) or 41) < 41:
                        retry_call(
                            lambda: db_ws.resize(rows=max(int(getattr(db_ws, "row_count", 0) or 0), target_needed_rows), cols=max(41, int(getattr(db_ws, "col_count", 41) or 41))),
                            max_retries=5,
                            delay=15,
                            on_rate_limit=_refresh_gspread_handles,
                        )

                    # Push in chunks of 500 (Cols A..AO / 41 cols)
                    CHUNK_SIZE = 500
                    for start_idx in range(0, total_new, CHUNK_SIZE):
                        chunk = [((list(r) + [""] * 41)[:41]) for r in new_rows_57[start_idx : start_idx + CHUNK_SIZE]]
                        write_start_row = base_write_row + start_idx
                        write_end_row = write_start_row + len(chunk) - 1
                        target_range = f"A{write_start_row}:AO{write_end_row}"
                        logger.info(f"[{s_name}] Writing chunk {target_range} ({len(chunk)} rows)...")
                        retry_call(
                            lambda tr=target_range, ch=chunk: db_ws.update(range_name=tr, values=ch),
                            max_retries=5,
                            delay=15,
                            on_rate_limit=_refresh_gspread_handles,
                        )
                        time.sleep(1.5)

                    try:
                        from common.schema_constants import build_console_left_border_requests
                        effective_rows = max(int(getattr(db_ws, "row_count", 0) or 0), write_end_row)
                        reqs = build_console_left_border_requests(db_ws.id, effective_rows)
                        retry_call(
                            lambda r_list=reqs: db_ws.spreadsheet.batch_update({"requests": r_list}),
                            max_retries=3,
                            delay=5,
                            on_rate_limit=_refresh_gspread_handles,
                        )
                    except Exception as b_err:
                        logger.warning(f"[{s_name}] Left-border enforcement skipped: {b_err}")

                    logger.info(f"[{s_name}] ✅ Ingestion complete! Added {total_new} domains to {db_ws.title}.")
                except Exception as we:
                    if is_doc_too_large_error(we):
                        logger.critical(f"[{s_name}] 🚨 Sheet write failed (doc too large: {we})! Switching to CSV-only mode.")
                        use_csv_only = True
                        if sheet_dir:
                            set_csv_only_mode(sheet_dir, True)
                    else:
                        logger.error(f"[{s_name}] ⚠️ Sheet write failed ({we}); falling back to CSV staging for this run without locking CSV-only mode.")
                        use_csv_only = True

            if use_csv_only and sheet_dir:
                local_sheet_csv = os.path.join(sheet_dir, "local_sheet.csv")
                logger.info(f"[{s_name}] 📂 [CSV-Only Mode] Staging {total_new} domains directly into {local_sheet_csv}...")
                csv_mode = "a" if (not clear_first and os.path.exists(local_sheet_csv)) else "w"
                with open(local_sheet_csv, csv_mode, encoding="utf-8", newline="") as f_out:
                    writer = csv.writer(f_out)
                    writer.writerows(new_rows_57)
                logger.info(f"[{s_name}] ✅ Staged {total_new} domains into {local_sheet_csv}")

            return total_new
        else:
            logger.info(f"[{s_name}] No new domains returned for active payloads.")
            return 0

    def start_discovery_engine_all_sheets(self, clear_first: bool = True, start_tc_jobs: bool = False) -> Dict[str, int]:
        """
        Executes sequential clearing of rows 3+ and fresh Tracxn domain ingestion across all 4 target sheets:
        1. Ingests domains for Sheet 1.
        2. Evaluates the 3 criteria (sameAs, status == PUBLISHED, feeds tagged) -> removes invalid.
        3. Evaluates duplicates -> removes duplicates.
        4. Repopulates until required number of domains matching all criteria are found.
        5. Passes verified clean domains into fleet_seen for Sheet 2.
        6. Optionally triggers background Tech Crawler Job ID creation.
        7. Repeats for Sheet 2 -> Sheet 3 -> Sheet 4.
        """
        summary = {}
        fleet_seen: Set[str] = set()

        for s_cfg in TARGET_SHEETS:
            s_name = s_cfg["name"]
            logger.info(f"\n==========================================")
            logger.info(f"[{s_name}] Ingesting fresh domains with sequential fleet handoff ({len(fleet_seen)} domains in fleet_seen)...")
            logger.info(f"==========================================")
            count = self.ingest_domains_for_sheet(s_cfg, clear_first=clear_first, fleet_seen=fleet_seen)
            summary[s_name] = count

            if start_tc_jobs:
                logger.info(f"[{s_name}] Tech Crawler background job generation skipped in OR Engine (Waterfall mode).")

        logger.info("\n==========================================")
        logger.info("🎉 All 4 Sheets Ingestion Summary:")
        for name, cnt in summary.items():
            logger.info(f"  - {name}: {cnt} domains")
        logger.info("==========================================")
        return summary

if __name__ == "__main__":
    ingestor = TracxnDomainIngestor()
    ingestor.start_discovery_engine_all_sheets(clear_first=True)
