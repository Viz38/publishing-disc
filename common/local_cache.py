import os
import csv
import json
import threading
import logging
import datetime
import shutil
from typing import Dict, Any, Optional, Tuple, List

IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

def get_now_ist() -> datetime.datetime:
    """Returns the current datetime in Indian Standard Time (IST, UTC+5:30)."""
    return datetime.datetime.now(IST_TZ)

def _to_ist(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    """Converts a datetime (or current wall time) to IST (UTC+5:30)."""
    dt = current_dt or now_dt
    if dt is None:
        return get_now_ist()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST_TZ)
    return dt.astimezone(IST_TZ)

def is_5am_ist_cutoff(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST (UTC+5:30) is within the daily midnight cutoff window (00:00:00 - 00:04:59 IST).
    Ingestion / sheet cleanup refreshes domains at 12:00 AM IST, so any pipeline running in this window must halt.
    """
    dt = _to_ist(current_dt, now_dt)
    return dt.hour == 0 and dt.minute < 5

is_cutoff_window = is_5am_ist_cutoff

def is_pre_cutoff_window(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST (UTC+5:30) is within the Pre-Cutoff Flush window (23:30:00 - 23:59:59 IST).
    During this 11:30 PM - 12:00 AM window, no new URLs are accepted for scraping; all NIM-summarized domains are flushed
    through Gemini predictions and Review & Write APIs so they are marked DONE before 12:00 AM.
    """
    dt = _to_ist(current_dt, now_dt)
    return dt.hour == 23 and dt.minute >= 30

def is_before_4am_ist(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST (UTC+5:30) is outside the nightly wind-down / midnight cutoff window.
    Between 23:30:00 and 00:04:59 IST, pipeline retries of previously failed phases are halted
    in preparation for the 12:00 AM daily refresh window.
    """
    dt = _to_ist(current_dt, now_dt)
    if (dt.hour == 23 and dt.minute >= 30) or (dt.hour == 0 and dt.minute < 5):
        return False
    return True

is_before_cutoff_retry = is_before_4am_ist


def is_nim_dead_domain(raw_data: str) -> bool:
    """
    Returns True if scraped raw data represents a dead/unreachable domain or 404/DNS error.
    Such domains cannot produce a valid company summary and are marked non-retryable ('NO_CONTENT').
    """
    if not raw_data or not str(raw_data).strip():
        return True
    s = str(raw_data).strip().lower()
    dead_signals = [
        "website is not working",
        "dns_probe_finished_nxdomain",
        "404 not found",
        "err_name_not_resolved",
        "domain has expired",
        "domain expired",
        "domain is parked",
        "this domain is parked",
        "buy this domain",
        "buy it now",
        "this site can't be reached",
        "page not found",
        "server ip address could not be found"
    ]
    for d in dead_signals:
        if d in s and len(s) < 500:
            return True
    return False

def get_ist_timestamp() -> str:
    """Returns formatted IST timestamp for logging and sheet cells."""
    return get_now_ist().strftime("%d/%b/%Y %H:%M:%S")

def get_cycle_date_ist(current_dt: Optional[datetime.datetime] = None) -> str:
    """
    Returns the daily processing cycle date string (YYYY-MM-DD) in IST.
    Daily clear & refresh happens at 12:00 AM IST (00:00 IST), so each calendar day
    from 00:00:00 to 23:59:59 IST belongs directly to its IST calendar date.
    """
    dt = _to_ist(current_dt)
    return dt.strftime("%Y-%m-%d")

def safe_str(val: Any) -> str:
    """Safely converts any value to string, stripping whitespace."""
    if val is None:
        return ""
    return str(val).strip()

LEGACY_SHEET_IDS = {
    "1Sil5fw0l0rc0aMoydtnn7ZHdDbY5hwl7D9rda7bETkc",
    "1xphjNDv0hHEr8ZXv4PEVDmnEeVrsw_XAUMGaDf8ySUY",
    "10pacDW-6EqAdWslv9DTJBrRZDsybMczwMSpmKJebWFc",
    "14kC-RUMrpJB1Ur4CGpXMh1Te-yv7qBjsINJgM7NqySY"
}

def is_57_col_schema(row: Optional[list] = None, sheet_id: Optional[str] = None) -> bool:
    """
    Returns True. All active production sheets strictly follow the 57-column master schema.
    Legacy 70/93-column schema is eliminated.
    """
    return True

class LocalSheetCache:
    """
    Local CSV cache for Discovery Engine pipelines.
    Provides redundancy, prevents re-doing already completed steps,
    and supports granular step-level retry.
    """
    CSV_FIELDS = [
        "domain", "enginePickedTime", "engineClearedTime", "engineClearedStatus", "engineTimeTaken",
        "tc_job_id", "tc_job_gen_time", "tc_status", "tc_final_url", "tc_s3_html",
        "tc_s3_markdown", "tc_http_status", "tc_signals", "tc_error_code", "tc_error_reason", "scrappingBeautySoup",
        "summary_status", "output_data_summery",
        "output_data_if", "output_data_if_name", "output_data_if_id",
        "output_data_if_validation", "output_data_feed",
        "final_feed_name", "final_feed_id", "final_pub_funnel_name", "final_pub_funnel_id",
        "cf_if_status", "cf_if_time", "if_pf_status", "if_pf_time",
        "tag_status_if", "tag_status_pf", "discovery_bq", "gsheet_synced", "updated_at"
    ]

    def __init__(self, csv_path: Optional[str] = None, cache_dir: Optional[str] = None, filename: str = ".local_cache.csv"):
        if csv_path:
            self.csv_path = csv_path
        elif cache_dir:
            self.csv_path = os.path.join(cache_dir, filename)
        else:
            self.csv_path = os.path.join(os.getcwd(), filename)

        self._cache: Dict[str, Dict[str, str]] = {}
        self._lock = threading.Lock()
        self._appended_count: int = 0
        self._compaction_threshold: int = int(os.getenv("CACHE_COMPACT_THRESHOLD", "1000"))
        self.load()

    def _normalize(self, domain: str) -> str:
        if not domain:
            return ""
        d = str(domain).strip().lower()
        if d.startswith("http://"):
            d = d[7:]
        elif d.startswith("https://"):
            d = d[8:]
        d = d.strip("/")
        if d.startswith("www."):
            d = d[4:]
        return d

    def load(self):
        with self._lock:
            if not os.path.exists(self.csv_path) or os.path.getsize(self.csv_path) == 0:
                return
            try:
                with open(self.csv_path, mode="r", encoding="utf-8", newline="", errors="ignore") as f:
                    reader = csv.DictReader(f)
                    count = 0
                    for row in reader:
                        norm_d = self._normalize(row.get("domain", ""))
                        if norm_d:
                            self._cache[norm_d] = dict(row)
                            count += 1
                    logging.info(f"Loaded {count} cached domain records from local cache: {self.csv_path}")
            except Exception as e:
                logging.warning(f"Could not load local cache from {self.csv_path}: {e}")

    def get(self, domain: str) -> Optional[Dict[str, str]]:
        norm_d = self._normalize(domain)
        with self._lock:
            return self._cache.get(norm_d)

    def get_record(self, domain: str) -> Optional[Dict[str, str]]:
        """Alias for get(domain) for compatibility."""
        return self.get(domain)

    def update(self, domain: str, record: Dict[str, Any]):
        """Alias for save_record for compatibility."""
        return self.save_record(domain, record)

    def compact(self, force: bool = False) -> None:
        """
        Deduplicates the local cache CSV file on disk.
        Atomically rewrites the file containing only the latest unique record per domain.
        """
        with self._lock:
            if not force and self._appended_count < self._compaction_threshold:
                return

            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.csv_path)), exist_ok=True)
                tmp_path = f"{self.csv_path}.tmp.{os.getpid()}"
                with open(tmp_path, mode="w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=self.CSV_FIELDS)
                    writer.writeheader()
                    for r in self._cache.values():
                        writer.writerow(r)
                os.replace(tmp_path, self.csv_path)
                self._appended_count = 0
                logging.debug(f"Compacted {len(self._cache)} unique domain records to {self.csv_path}")
            except Exception as e:
                logging.warning(f"Error compacting local cache to {self.csv_path}: {e}")

    def save_record(self, domain: str, record: Dict[str, Any]):
        """
        Appends an incremental domain update in O(1) time without rewriting the whole CSV.
        Maintains instant in-memory consistency and 100% crash durability.
        """
        norm_d = self._normalize(domain)
        if not norm_d:
            return

        with self._lock:
            existing = self._cache.get(norm_d, {})
            merged = dict(existing)
            for k, v in record.items():
                if v is not None and str(v).strip() != "":
                    # Cap string size to prevent CSV bloat while strictly preserving full 49k raw text
                    merged[k] = str(v)[:49500]

            merged["domain"] = norm_d
            self._cache[norm_d] = merged
            full_rec = {k: str(merged.get(k, "") or "") for k in self.CSV_FIELDS}

            # Fast incremental append in O(1) time
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.csv_path)), exist_ok=True)
                file_exists = os.path.exists(self.csv_path) and os.path.getsize(self.csv_path) > 0
                with open(self.csv_path, mode="a", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=self.CSV_FIELDS)
                    if not file_exists:
                        writer.writeheader()
                    writer.writerow(full_rec)
                self._appended_count += 1
            except Exception as e:
                logging.warning(f"Error appending record to local cache {self.csv_path}: {e}")

        # Debounced compaction check outside append lock if threshold met
        if self._appended_count >= self._compaction_threshold:
            self.compact(force=True)

    def rotate_daily_cache(self, archive_dir: str, current_dt: Optional[datetime.datetime] = None) -> str:
        """
        Rotates the current discovery_cache.csv into archive_dir with a date stamp
        (e.g. discovery_cache_YYYY-MM-DD.csv) and starts a fresh discovery_cache.csv.
        Clears the in-memory cache index.
        """
        if current_dt is None:
            current_dt = get_now_ist()
        elif current_dt.tzinfo is None:
            current_dt = current_dt.replace(tzinfo=IST_TZ)
        else:
            current_dt = current_dt.astimezone(IST_TZ)

        os.makedirs(archive_dir, exist_ok=True)
        date_str = current_dt.strftime("%Y-%m-%d")
        archive_filename = f"discovery_cache_{date_str}.csv"
        archive_filepath = os.path.join(archive_dir, archive_filename)

        with self._lock:
            # If cache file exists and has content, archive it
            if os.path.exists(self.csv_path) and os.path.getsize(self.csv_path) > 0:
                try:
                    shutil.copy2(self.csv_path, archive_filepath)
                    logging.info(f"📦 Archived daily cache to {archive_filepath}")
                except Exception as e:
                    logging.warning(f"Could not archive daily cache to {archive_filepath}: {e}")

            # Reset in-memory cache
            self._cache.clear()

            # Reinitialize fresh discovery_cache.csv with headers
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.csv_path)), exist_ok=True)
                tmp_file = f"{self.csv_path}.tmp.{os.getpid()}"
                with open(tmp_file, mode="w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=self.CSV_FIELDS)
                    writer.writeheader()
                os.replace(tmp_file, self.csv_path)
                logging.info(f"✨ Fresh daily discovery cache initialized at {self.csv_path}")
            except Exception as e:
                logging.error(f"Error initializing fresh daily cache: {e}")

        return archive_filepath

    def is_fully_completed(self, domain: str) -> bool:
        rec = self.get(domain)
        if not rec:
            return False
        has_summary = bool(rec.get("output_data_summery"))
        has_if = bool(rec.get("output_data_if"))
        valid_statuses = {
            "DONE", "YES", "TRUE", "MOVED", "MOVED_OUT",
            "SNOOZED", "MARKED_IRRELEVANT", "MARKED_FOR_LATER", "ESCALATED", "SKIPPED_UNASSIGNABLE", "SUCCESS", "SKIPPED"
        }
        cf_if_s = str(rec.get("cf_if_status", "")).strip().upper()
        if_pf_s = str(rec.get("if_pf_status", "")).strip().upper()
        cf_if_t = str(rec.get("cf_if_time", "")).strip()
        if_pf_t = str(rec.get("if_pf_time", "")).strip()

        has_tracxn_movement = (
            cf_if_s in valid_statuses or
            if_pf_s in valid_statuses or
            (len(cf_if_t) >= 8 and (":" in cf_if_t or "/" in cf_if_t)) or
            (len(if_pf_t) >= 8 and (":" in if_pf_t or "/" in if_pf_t))
        )
        return has_summary and has_if and has_tracxn_movement

    def hydrate_row_from_cache(self, domain: str, row: List[Any]) -> Tuple[List[Any], bool]:
        """
        Merges existing sheet row with cached CSV data strictly adhering to the 38-column Console schema (A..AL / idx 0..37).
        Returns (hydrated_row, can_direct_write).
        """
        rec = self.get(domain)
        if not rec:
            return (list(row) + [""] * max(0, 38 - len(row)))[:38], False

        hydrated = (list(row) + [""] * max(0, 38 - len(row)))[:38]

        # Col E-F (idx 4-5): Engine Pick Time / Engine Clear Time
        if not hydrated[4] and rec.get("enginePickedTime"):
            hydrated[4] = rec["enginePickedTime"]
        if not hydrated[5] and rec.get("engineClearedTime"):
            hydrated[5] = rec["engineClearedTime"]

        # Col G-L (idx 6-11): TC / Scraper telemetry
        if not hydrated[6] and rec.get("tc_job_gen_time"):
            hydrated[6] = rec["tc_job_gen_time"]
        if not hydrated[8] and rec.get("tc_status"):
            hydrated[8] = rec["tc_status"]
        if not hydrated[10] and rec.get("tc_error_code"):
            hydrated[10] = rec["tc_error_code"]
        if not hydrated[11] and rec.get("tc_error_reason"):
            hydrated[11] = rec["tc_error_reason"]

        # Col M-U (idx 12-20): SD, LD, Industry, Feed, Feed Check
        if not hydrated[13] and rec.get("output_data_summery"):
            hydrated[13] = rec["output_data_summery"]
        if not hydrated[14] and rec.get("output_data_if"):
            hydrated[14] = rec["output_data_if"]
        if not hydrated[15] and rec.get("output_data_if_name"):
            hydrated[15] = rec["output_data_if_name"]
        if not hydrated[16] and rec.get("output_data_if_id"):
            hydrated[16] = rec["output_data_if_id"]
        if not hydrated[17] and rec.get("output_data_feed"):
            hydrated[17] = rec["output_data_feed"]
        if not hydrated[18] and rec.get("final_feed_name"):
            hydrated[18] = rec["final_feed_name"]
        if not hydrated[19] and rec.get("final_feed_id"):
            hydrated[19] = rec["final_feed_id"]

        # Col V-Z (idx 21-25): PF, Movements, Hashtags
        if not hydrated[21] and rec.get("final_pub_funnel_name"):
            hydrated[21] = rec["final_pub_funnel_name"]
        if not hydrated[22] and rec.get("final_pub_funnel_id"):
            hydrated[22] = rec["final_pub_funnel_id"]
        if not hydrated[23] and rec.get("cf_if_status"):
            hydrated[23] = rec["cf_if_status"]
        if not hydrated[24] and rec.get("if_pf_status"):
            hydrated[24] = rec["if_pf_status"]
        if not hydrated[25] and rec.get("tag_status_if"):
            hydrated[25] = rec["tag_status_if"]

        can_direct_write = False
        return hydrated, can_direct_write


    @staticmethod
    def build_full_write_row(
        domain: str,
        hydrated_row: List[Any],
        is_cf_sheet: bool = True,
        record: Optional[Dict[str, Any]] = None,
        cache_instance: Optional[Any] = None
    ) -> List[Any]:
        """Returns the exact 38-column Console row."""
        return LocalSheetCache.build_38col_write_row(domain, hydrated_row, record=record, cache_instance=cache_instance)


    @staticmethod
    def build_57col_write_row(
        domain: str,
        hydrated_row: List[Any],
        record: Optional[Dict[str, Any]] = None,
        cache_instance: Optional[Any] = None
    ) -> List[Any]:
        """Compatibility alias redirected to build_38col_write_row for OR Engine Console schema."""
        return LocalSheetCache.build_38col_write_row(domain, hydrated_row, record=record, cache_instance=cache_instance)


    @staticmethod
    def build_38col_write_row(
        domain: str,
        hydrated_row: List[Any],
        record: Optional[Dict[str, Any]] = None,
        cache_instance: Optional[Any] = None
    ) -> List[Any]:
        """Builds a strict 38-column Console row (A..AL / idx 0..37)."""
        rec = record or (cache_instance.get(domain) if cache_instance else {}) or {}
        in_row = (list(hydrated_row) + [""] * max(0, 38 - len(hydrated_row)))[:38]
        row_out = list(in_row)

        row_out[4] = in_row[4] or rec.get("enginePickedTime", "")
        row_out[5] = in_row[5] or rec.get("engineClearedTime", "")
        row_out[6] = in_row[6] or rec.get("tc_job_gen_time", "")
        row_out[8] = in_row[8] or rec.get("tc_status", "")
        row_out[10] = in_row[10] or rec.get("tc_error_code", "")
        row_out[11] = in_row[11] or rec.get("tc_error_reason", "")
        row_out[13] = in_row[13] or rec.get("output_data_summery", "")
        row_out[14] = in_row[14] or rec.get("output_data_if", "")
        row_out[15] = in_row[15] or rec.get("output_data_if_name", "")
        row_out[16] = in_row[16] or rec.get("output_data_if_id", "")
        row_out[17] = in_row[17] or rec.get("output_data_feed", "")
        row_out[18] = in_row[18] or rec.get("final_feed_name", "")
        row_out[19] = in_row[19] or rec.get("final_feed_id", "")
        row_out[21] = in_row[21] or rec.get("final_pub_funnel_name", "")
        row_out[22] = in_row[22] or rec.get("final_pub_funnel_id", "")
        row_out[23] = in_row[23] or rec.get("cf_if_status", "")
        row_out[24] = in_row[24] or rec.get("if_pf_status", "")
        row_out[25] = in_row[25] or rec.get("tag_status_if", "")
        return row_out


def is_pid_alive(pid: Optional[int]) -> bool:
    """Checks if a process ID is currently running in the operating system."""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class ExecutionTracker:
    """
    Manages persistent execution state in .execution_state.json across runs.
    Tracks start_row, mode, sheet_id, PID, timestamps, and termination reasons.
    Enables autonomous smart resumption when a run was interrupted externally
    (desktop shutdowns, power cuts, OOM killer, kill -9) while respecting user cancellations
    and daily 11:30 PM IST cutoffs.
    """
    MAX_AUTO_RETRIES = 5

    def __init__(self, state_file_path: str):
        self.state_file_path = state_file_path
        self._lock = threading.RLock()

    def get_state(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not os.path.exists(self.state_file_path):
                return None
            try:
                with open(self.state_file_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return None

    def _save_state(self, state: Dict[str, Any]):
        tmp = f"{self.state_file_path}.tmp.{os.getpid()}"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.state_file_path)), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
            os.replace(tmp, self.state_file_path)
        except Exception as e:
            logging.warning(f"Error saving execution state to {self.state_file_path}: {e}")

    def record_start(
        self,
        sheet: str,
        sheet_id: str,
        start_row: int,
        mode: str,
        pid: int,
        run_id: Optional[str] = None,
        current_dt: Optional[datetime.datetime] = None
    ) -> Dict[str, Any]:
        with self._lock:
            if current_dt is None:
                current_dt = get_now_ist()
            elif current_dt.tzinfo is None:
                current_dt = current_dt.replace(tzinfo=IST_TZ)
            else:
                current_dt = current_dt.astimezone(IST_TZ)

            # Preserve or check existing retry count
            existing = self.get_state() or {}
            retry_count = existing.get("retry_count", 0)

            now_str = current_dt.strftime("%Y-%m-%d %H:%M:%S")
            date_str = get_cycle_date_ist(current_dt)
            if not run_id:
                run_id = f"{sheet}_{current_dt.strftime('%Y%m%d_%H%M%S')}"

            state = {
                "run_id": run_id,
                "sheet": sheet,
                "sheet_id": sheet_id,
                "start_row": start_row,
                "mode": mode,
                "active_pid": pid,
                "status": "running",
                "termination_reason": None,
                "start_time_ist": now_str,
                "last_heartbeat_ist": now_str,
                "date_ist": date_str,
                "retry_count": retry_count
            }
            self._save_state(state)
            return state

    def update_heartbeat(self):
        with self._lock:
            state = self.get_state()
            if state and state.get("status") == "running":
                state["last_heartbeat_ist"] = get_now_ist().strftime("%Y-%m-%d %H:%M:%S")
                self._save_state(state)

    def record_completion(self):
        with self._lock:
            state = self.get_state()
            if state:
                state["status"] = "completed"
                state["termination_reason"] = "completed"
                state["active_pid"] = None
                state["retry_count"] = 0
                state["last_heartbeat_ist"] = get_now_ist().strftime("%Y-%m-%d %H:%M:%S")
                self._save_state(state)

    def record_user_stop(self):
        with self._lock:
            state = self.get_state()
            if state:
                state["status"] = "stopped"
                state["termination_reason"] = "user_cancelled"
                state["active_pid"] = None
                state["retry_count"] = 0
                state["last_heartbeat_ist"] = get_now_ist().strftime("%Y-%m-%d %H:%M:%S")
                self._save_state(state)

    def record_5am_cutoff(self):
        with self._lock:
            state = self.get_state()
            if state:
                state["status"] = "stopped"
                state["termination_reason"] = "cutoff_5am"
                state["active_pid"] = None
                state["retry_count"] = 0
                state["last_heartbeat_ist"] = get_now_ist().strftime("%Y-%m-%d %H:%M:%S")
                self._save_state(state)

    def record_external_failure(self, exit_code: int):
        with self._lock:
            state = self.get_state()
            if state:
                state["status"] = "interrupted"
                state["termination_reason"] = "external_termination"
                state["exit_code"] = exit_code
                state["active_pid"] = None
                state["last_heartbeat_ist"] = get_now_ist().strftime("%Y-%m-%d %H:%M:%S")
                self._save_state(state)

    def increment_retry_count(self) -> int:
        with self._lock:
            state = self.get_state()
            if state:
                cnt = state.get("retry_count", 0) + 1
                state["retry_count"] = cnt
                self._save_state(state)
                return cnt
            return 0

    def reset_retry_count(self):
        with self._lock:
            state = self.get_state()
            if state:
                state["retry_count"] = 0
                self._save_state(state)

    def should_auto_resume(self, current_dt: Optional[datetime.datetime] = None) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """
        Determines if the previous execution was terminated externally (desktop shutdown, OOM, crash)
        and should be autonomously smart-resumed.
        Returns (True, state_dict) if:
          1. Previous run was marked 'running' or 'interrupted'.
          2. Previous PID is no longer alive in the operating system.
          3. Termination reason is NOT user_cancelled, NOT cutoff_5am, and NOT completed.
          4. Run belongs to the current daily cycle (today in IST, after 5am refresh).
          5. Not currently within the 5:00 - 5:05 AM IST daily refresh window.
          6. Consecutive retry count < MAX_AUTO_RETRIES.
        """
        state = self.get_state()
        if not state:
            return False, None

        if current_dt is None:
            current_dt = get_now_ist()
        elif current_dt.tzinfo is None:
            current_dt = current_dt.replace(tzinfo=IST_TZ)
        else:
            current_dt = current_dt.astimezone(IST_TZ)

        # 1. User stopped, completed, or 5am cutoff -> NEVER resume
        term_reason = state.get("termination_reason")
        if term_reason in ("user_cancelled", "cutoff_5am", "completed"):
            return False, None

        status = state.get("status")
        if status == "completed":
            return False, None

        # 2. Daily cycle check: If run was from a previous date, sheet was wiped at 11:30 PM cutoff
        run_date_ist = state.get("date_ist")
        today_cycle_ist = get_cycle_date_ist(current_dt)
        if run_date_ist != today_cycle_ist:
            return False, None

        # 3. 11:30 PM IST blackout window: Do not resume while daily sheet refresh occurs
        if is_5am_ist_cutoff(current_dt):
            return False, None

        # 4. Max auto-retries cap to prevent tight crash loops
        retry_count = state.get("retry_count", 0)
        if retry_count >= self.MAX_AUTO_RETRIES:
            return False, None

        # 5. Check if process is still running
        pid = state.get("active_pid")
        if pid and is_pid_alive(pid):
            # Process is still actively running in OS!
            return False, None

        # Process was marked running/interrupted but PID is dead, and not stopped by user:
        # This was an external/infra termination!
        return True, state
