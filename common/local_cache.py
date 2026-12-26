import atexit
import os
import csv
import json
import queue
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

def is_tc_gen_cutoff_window(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST is >= 22:45:00 (or inside 00:00-00:04:59 cutoff).
    After 22:45 IST, no NEW Tech Crawler jobs are submitted so late jobs are not orphaned in
    PROCESSING at midnight; existing TC polling, Waterfall fallback, NIM, and Gemini continue.
    """
    dt = _to_ist(current_dt, now_dt)
    if dt.hour == 0 and dt.minute < 5:
        return True
    return (dt.hour == 22 and dt.minute >= 45) or dt.hour == 23


def is_pre_cutoff_window(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST (UTC+5:30) is >= 23:00:00 (11:00 PM IST) or inside 00:00-00:04:59 cutoff.
    At 11:00 PM IST all scraping halts so in-flight rows can finish predictions before 11:30 PM.
    """
    dt = _to_ist(current_dt, now_dt)
    if dt.hour == 0 and dt.minute < 5:
        return True
    return dt.hour == 23


def is_nim_drain_cutoff_window(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST is >= 23:30:00 (11:30 PM IST) or inside 00:00-00:04:59 cutoff.
    At 11:30 PM IST all predictions (NIM & Gemini) stop.
    """
    dt = _to_ist(current_dt, now_dt)
    if dt.hour == 0 and dt.minute < 5:
        return True
    return dt.hour == 23 and dt.minute >= 30


def is_tracxn_write_cutoff_window(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST is >= 23:45:00 (11:45 PM IST) or inside 00:00-00:04:59 cutoff.
    At 11:45 PM IST all Tracxn API calls stop so everything settles by 12:00 AM for an accurate MIS.
    """
    dt = _to_ist(current_dt, now_dt)
    if dt.hour == 0 and dt.minute < 5:
        return True
    return dt.hour == 23 and dt.minute >= 45

def is_before_4am_ist(current_dt: Optional[datetime.datetime] = None, now_dt: Optional[datetime.datetime] = None) -> bool:
    """
    Returns True if current time in IST (UTC+5:30) is outside the nightly wind-down / midnight cutoff window.
    Between 23:00:00 and 00:04:59 IST, pipeline retries of previously failed phases are halted
    in preparation for the 12:00 AM daily refresh window.
    """
    dt = _to_ist(current_dt, now_dt)
    if dt.hour == 23 or (dt.hour == 0 and dt.minute < 5):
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

class LocalSheetCache:
    """
    Local CSV cache for Discovery Engine pipelines.
    Provides redundancy, prevents re-doing already completed steps,
    and supports granular step-level retry.
    """
    CSV_FIELDS = [
        "domain", "domain_profile_id", "enginePickedTime", "engineClearedTime", "engineClearedStatus", "engineTimeTaken",
        "tc_job_id", "tc_job_gen_time", "tc_completed_time", "tc_status", "tc_final_url",
        "tc_s3_html", "tc_s3_markdown", "tc_http_status", "tc_signals", "tc_url",
        "tc_error_code", "tc_error_reason", "scraping_type", "scrappingBeautySoup", "tc_raw_html",
        "summary_status", "output_data_summery",
        "output_data_if", "output_data_if_name", "output_data_if_id",
        "output_data_if_validation", "output_data_feed",
        "final_feed_name", "final_feed_id", "feed_verification", "final_pub_funnel_name", "final_pub_funnel_id",
        "cf_if_status", "cf_if_time", "if_pf_status", "if_pf_time",
        "tag_status_if", "tag_status_pf", "discovery_bq", "gsheet_synced", "updated_at",
        "col_ak_input", "sr_sd", "sr_ld", "combined_hashtags", "eligible_cpt",
        "cdp_company_name", "cdp_fy", "cdp_logo", "cdp_address",
        "cdp_linkedin", "cdp_social_media", "cdp_email", "cdp_phone", "cdp_contact_details",
        "cdp_published_status", "tdp_id", "ss_handoff", "curation_type",
        "manual_team", "manual_reason", "curation_sheet", "cdp_sheet", "source"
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
        self._write_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._writer_closed: bool = False
        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name=f"LocalCacheWriter-{os.path.basename(os.path.dirname(os.path.abspath(self.csv_path)))}",
            daemon=True,
        )
        self._writer_thread.start()
        atexit.register(self._atexit_flush)
        self.load()

    def _atexit_flush(self) -> None:
        try:
            self.flush(timeout=10.0)
        except Exception:
            pass

    def _write_append_sync(self, full_rec: Dict[str, str]) -> None:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.csv_path)), exist_ok=True)
            file_exists = os.path.exists(self.csv_path) and os.path.getsize(self.csv_path) > 0
            with open(self.csv_path, mode="a", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=self.CSV_FIELDS)
                if not file_exists:
                    writer.writeheader()
                writer.writerow(full_rec)
        except Exception as e:
            logging.warning(f"Error appending record to local cache {self.csv_path}: {e}")

    def _write_compact_sync(self, snapshot: List[Dict[str, Any]]) -> None:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.csv_path)), exist_ok=True)
            tmp_path = f"{self.csv_path}.tmp.{os.getpid()}.{threading.get_ident()}"
            with open(tmp_path, mode="w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=self.CSV_FIELDS)
                writer.writeheader()
                for r in snapshot:
                    unpacked = self._unpack_from_ram(r)
                    writer.writerow({k: unpacked.get(k, "") for k in self.CSV_FIELDS})
            os.replace(tmp_path, self.csv_path)
            logging.debug(f"Compacted {len(snapshot)} unique domain records to {self.csv_path}")
        except Exception as e:
            logging.warning(f"Error compacting local cache to {self.csv_path}: {e}")

    def _writer_loop(self) -> None:
        """Single background writer thread handling CSV appends and compactions off the event loop."""
        while True:
            try:
                op, payload = self._write_queue.get()
            except Exception:
                break
            try:
                if op == "append":
                    self._write_append_sync(payload)
                elif op == "compact":
                    self._write_compact_sync(payload)
                elif op == "barrier":
                    payload.set()
                elif op == "stop":
                    if payload is not None:
                        payload.set()
                    break
            except Exception as exc:
                logging.debug(f"LocalSheetCache writer error ({op}): {exc}")
            finally:
                try:
                    self._write_queue.task_done()
                except Exception:
                    pass

    def flush(self, timeout: float = 30.0) -> bool:
        """Waits until all queued background CSV appends and compactions are persisted to disk."""
        if self._writer_closed or not self._writer_thread.is_alive():
            return True
        ev = threading.Event()
        self._write_queue.put(("barrier", ev))
        return ev.wait(timeout=max(0.1, float(timeout)))

    def close(self, timeout: float = 10.0) -> None:
        """Flushes pending disk writes and shuts down the background writer thread cleanly."""
        if self._writer_closed:
            return
        self._writer_closed = True
        ev = threading.Event()
        try:
            self._write_queue.put(("stop", ev))
            ev.wait(timeout=max(0.1, float(timeout)))
            if self._writer_thread.is_alive():
                self._writer_thread.join(timeout=2.0)
        except Exception:
            pass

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

    _HEAVY_BLOB_FIELDS = ("scrappingBeautySoup", "tc_raw_html")
    _BLOB_COMPRESS_MIN_CHARS = 512

    @staticmethod
    def _compress_blob(val: Any) -> Any:
        if isinstance(val, (bytes, bytearray)):
            return bytes(val)
        s = str(val or "")
        if len(s) >= LocalSheetCache._BLOB_COMPRESS_MIN_CHARS:
            import zlib
            return zlib.compress(s.encode("utf-8", errors="replace"), level=3)
        return s

    @staticmethod
    def _decompress_blob(val: Any) -> str:
        if isinstance(val, (bytes, bytearray)):
            import zlib
            try:
                return zlib.decompress(val).decode("utf-8", errors="replace")
            except Exception:
                return ""
        return str(val or "")

    @staticmethod
    def _should_evict_heavy_blobs(rec: Dict[str, Any]) -> bool:
        """Evict 49KB+ raw HTML/Markdown from RAM once downstream stages no longer need them."""
        sum_st = str(rec.get("summary_status") or "").strip().upper()
        if sum_st in ("NO_CONTENT", "FAILED_NO_CONTENT"):
            return True
        if sum_st == "FAILED":
            # Keep compressed raw text in RAM so Post-Pass-1 Tier 1 NIM recovery can retry SD/LD without re-scraping
            return False
        has_summary = sum_st == "SUCCESS" or len(str(rec.get("sr_ld") or rec.get("output_data_summery") or "").strip()) > 10
        has_terminal_or_done = bool(
            str(rec.get("cdp_published_status") or "").strip()
            or str(rec.get("manual_team") or "").strip()
            or str(rec.get("feed_verification") or "").strip()
            or (
                str(rec.get("cdp_company_name") or "").strip()
                and str(rec.get("if_num") or "").strip()
                and str(rec.get("feed_num") or "").strip()
            )
        )
        return has_summary and has_terminal_or_done

    def _pack_for_ram(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        evict = self._should_evict_heavy_blobs(rec)
        packed: Dict[str, Any] = {}
        for k, v in rec.items():
            if k in self._HEAVY_BLOB_FIELDS:
                if evict or not v:
                    continue
                packed[k] = self._compress_blob(v)
            elif v is not None and v != "":
                packed[k] = v
        return packed

    def _unpack_from_ram(self, rec: Dict[str, Any]) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for k, v in rec.items():
            if k in self._HEAVY_BLOB_FIELDS:
                out[k] = self._decompress_blob(v)
            else:
                out[k] = str(v or "")
        return out

    def load(self):
        needs_header_upgrade = False
        with self._lock:
            if not os.path.exists(self.csv_path) or os.path.getsize(self.csv_path) == 0:
                return
            try:
                with open(self.csv_path, mode="r", encoding="utf-8", newline="", errors="ignore") as f:
                    reader = csv.DictReader(f)
                    needs_header_upgrade = bool(reader.fieldnames and list(reader.fieldnames) != self.CSV_FIELDS)
                    count = 0
                    for row in reader:
                        row.pop(None, None)
                        norm_d = self._normalize(row.get("domain", ""))
                        if norm_d:
                            clean_row = {k: row.get(k, "") for k in self.CSV_FIELDS if k in row and row.get(k, "") != ""}
                            self._cache[norm_d] = self._pack_for_ram(clean_row)
                            count += 1
                    logging.info(f"Loaded {count} cached domain records from local cache: {self.csv_path}")
            except Exception as e:
                logging.warning(f"Could not load local cache from {self.csv_path}: {e}")
        if needs_header_upgrade:
            logging.info(f"Upgrading stale CSV cache header in {self.csv_path} to {len(self.CSV_FIELDS)} canonical fields.")
            self.compact(force=True)

    def get(self, domain: str) -> Optional[Dict[str, str]]:
        norm_d = self._normalize(domain)
        with self._lock:
            raw = self._cache.get(norm_d)
            if raw is None:
                return None
            return self._unpack_from_ram(raw)

    def get_record(self, domain: str) -> Optional[Dict[str, str]]:
        """Alias for get(domain) for compatibility."""
        return self.get(domain)

    def update(self, domain: str, record: Dict[str, Any]):
        """Alias for save_record for compatibility."""
        return self.save_record(domain, record)

    def compact(self, force: bool = False, sync: bool = False) -> None:
        """
        Deduplicates the local cache CSV file on disk.
        Offloads compaction to the background writer thread by default so the asyncio event loop
        never stalls on 145-500 MB CSV rewrites; pass sync=True to block until complete.
        """
        with self._lock:
            if not force and self._appended_count < self._compaction_threshold:
                return
            snapshot = [dict(r) for r in self._cache.values()]
            self._appended_count = 0

        if sync or self._writer_closed or not self._writer_thread.is_alive():
            self._write_compact_sync(snapshot)
        else:
            self._write_queue.put(("compact", snapshot))

    def save_record(self, domain: str, record: Dict[str, Any]):
        """
        Updates in-memory cache in <0.1 ms and enqueues CSV append + periodic compaction
        on the background daemon writer thread (zero event-loop blocking).
        """
        norm_d = self._normalize(domain)
        if not norm_d:
            return

        snapshot_for_compact: Optional[List[Dict[str, Any]]] = None
        with self._lock:
            existing_raw = self._cache.get(norm_d)
            merged = self._unpack_from_ram(existing_raw) if existing_raw else {}
            for k, v in record.items():
                if v is not None and str(v).strip() != "":
                    # Cap string size to prevent CSV bloat while strictly preserving full 49k raw text
                    merged[k] = str(v)[:49500]

            merged["domain"] = norm_d
            full_rec = {k: str(merged.get(k, "") or "") for k in self.CSV_FIELDS}
            self._cache[norm_d] = self._pack_for_ram(merged)
            self._appended_count += 1
            if self._appended_count >= self._compaction_threshold:
                snapshot_for_compact = [dict(r) for r in self._cache.values()]
                self._appended_count = 0

        if self._writer_closed or not self._writer_thread.is_alive():
            self._write_append_sync(full_rec)
            if snapshot_for_compact is not None:
                self._write_compact_sync(snapshot_for_compact)
        else:
            self._write_queue.put(("append", full_rec))
            if snapshot_for_compact is not None:
                self._write_queue.put(("compact", snapshot_for_compact))

    def rotate_daily_cache(self, archive_dir: str, current_dt: Optional[datetime.datetime] = None) -> str:
        """
        Rotates the current discovery_cache.csv into archive_dir with a date stamp
        (e.g. discovery_cache_YYYY-MM-DD.csv) and starts a fresh discovery_cache.csv.
        Clears the in-memory cache index.
        """
        # Drain queued background writes before archiving discovery_cache.csv
        self.flush(timeout=30.0)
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
        has_summary = bool(rec.get("sr_ld") or rec.get("sr_sd") or rec.get("output_data_summery"))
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
        Merges existing sheet row with cached CSV data strictly adhering to the 57-column master schema.
        Returns (hydrated_row, can_direct_write).
        can_direct_write is True if all pipeline steps are present in CSV
        and Google Sheets was never updated (missing engineClearedTime/summary).
        """
        rec = self.get(domain)
        if not rec:
            return row, False

        # Operations 62-col (A..BJ, idx 0..61) hydration from discovery cache
        from common.schema_constants import (
            COL_ADDRESS, COL_CDP_SHEET, COL_CF_IF_TIME, COL_COMPANY_NAME, COL_CRAWLING_STATUS,
            COL_CURATION_SHEET, COL_CURATION_TYPE, COL_EMAIL, COL_ENGINE_CLEARED_TIME,
            COL_ENGINE_PICKED_TIME, COL_ERROR_CODE, COL_ERROR_REASON, COL_FEED_ID,
            COL_FEED_NAME, COL_FEED_NUM, COL_FEED_VERIFICATION, COL_FY,
            COL_HASHTAGS_ADDED, COL_IF_ID, COL_IF_NAME, COL_IF_NUM, COL_IF_PF_TIME, COL_LD,
            COL_LINKEDIN, COL_LOGO, COL_MANUAL_WORK, COL_PHONE,
            COL_PUBLISHED_STATUS, COL_PUBLISH_FUNNEL_ID, COL_PUBLISH_FUNNEL_NAME,
            COL_RAW_DATA, COL_SD, COL_SOCIAL_MEDIA, COL_TC_COMPLETED_TIME, COL_TC_FINAL_URL,
            COL_TC_HTTP_STATUS, COL_TC_JOB_GEN_TIME, COL_TC_JOB_ID, COL_TC_S3_HTML,
            COL_TC_S3_MARKDOWN, COL_TC_SIGNALS, COL_TC_STATUS, COL_TC_URL,
            COL_WRITE_API_PF_STATUS, COL_WRITE_API_STATUS, TOTAL_SCHEMA_COLUMNS,
        )
        hydrated = list(row)
        if len(hydrated) < TOTAL_SCHEMA_COLUMNS:
            hydrated.extend([""] * (TOTAL_SCHEMA_COLUMNS - len(hydrated)))
        hydrated = hydrated[:TOTAL_SCHEMA_COLUMNS]

        fill_map = (
            (COL_ENGINE_PICKED_TIME, "enginePickedTime"),
            (COL_ENGINE_CLEARED_TIME, "engineClearedTime"),
            (COL_CRAWLING_STATUS, "engineClearedStatus"),
            (COL_TC_JOB_ID, "tc_job_id"),
            (COL_TC_JOB_GEN_TIME, "tc_job_gen_time"),
            (COL_TC_STATUS, "tc_status"),
            (COL_TC_FINAL_URL, "tc_final_url"),
            (COL_TC_S3_HTML, "tc_s3_html"),
            (COL_TC_S3_MARKDOWN, "tc_s3_markdown"),
            (COL_TC_HTTP_STATUS, "tc_http_status"),
            (COL_TC_SIGNALS, "tc_signals"),
            (COL_TC_COMPLETED_TIME, "tc_completed_time"),
            (COL_TC_URL, "tc_url"),
            (COL_ERROR_CODE, "tc_error_code"),
            (COL_ERROR_REASON, "tc_error_reason"),
            (COL_SD, "sr_sd"),
            (COL_LD, "sr_ld"),
            (COL_IF_NUM, "output_data_if"),
            (COL_IF_NAME, "output_data_if_name"),
            (COL_IF_ID, "output_data_if_id"),
            (COL_FEED_NUM, "output_data_feed"),
            (COL_FEED_NAME, "final_feed_name"),
            (COL_FEED_ID, "final_feed_id"),
            (COL_FEED_VERIFICATION, "feed_verification"),
            (COL_PUBLISH_FUNNEL_NAME, "final_pub_funnel_name"),
            (COL_PUBLISH_FUNNEL_ID, "final_pub_funnel_id"),
            (COL_WRITE_API_STATUS, "cf_if_status"),
            (COL_CF_IF_TIME, "cf_if_time"),
            (COL_WRITE_API_PF_STATUS, "if_pf_status"),
            (COL_IF_PF_TIME, "if_pf_time"),
            (COL_HASHTAGS_ADDED, "combined_hashtags"),
            (COL_COMPANY_NAME, "cdp_company_name"),
            (COL_FY, "cdp_fy"),
            (COL_LOGO, "cdp_logo"),
            (COL_ADDRESS, "cdp_address"),
            (COL_LINKEDIN, "cdp_linkedin"),
            (COL_SOCIAL_MEDIA, "cdp_social_media"),
            (COL_EMAIL, "cdp_email"),
            (COL_PHONE, "cdp_phone"),
            (COL_PUBLISHED_STATUS, "cdp_published_status"),
            (COL_CURATION_TYPE, "curation_type"),
            (COL_MANUAL_WORK, "manual_team"),
            (COL_CURATION_SHEET, "curation_sheet"),
            (COL_CDP_SHEET, "cdp_sheet"),
        )
        for col_i, key in fill_map:
            if not hydrated[col_i] and rec.get(key):
                hydrated[col_i] = rec[key]
        if not hydrated[COL_RAW_DATA] and rec.get("scrappingBeautySoup"):
            hydrated[COL_RAW_DATA] = "Raw Data Appended - csv only"

        # Can directly write if fully completed in CSV but missing in sheet
        can_direct_write = self.is_fully_completed(domain) and (
            not str(row[COL_ENGINE_CLEARED_TIME] if len(row) > COL_ENGINE_CLEARED_TIME else "").strip()
            or not str(row[COL_SD] if len(row) > COL_SD else "").strip()
        )
        return hydrated, can_direct_write


    @staticmethod
    def build_full_write_row(
        domain: str,
        hydrated_row: List[Any],
        is_cf_sheet: bool = True,
        record: Optional[Dict[str, Any]] = None,
        cache_instance: Optional[Any] = None
    ) -> List[Any]:
        """
        Legacy compatibility method redirected strictly to build_57col_write_row.
        Returns the exact 57-column row.
        """
        return LocalSheetCache.build_57col_write_row(domain, hydrated_row, record=record, cache_instance=cache_instance)


    @staticmethod
    def build_57col_write_row(
        domain: str,
        hydrated_row: List[Any],
        record: Optional[Dict[str, Any]] = None,
        cache_instance: Optional[Any] = None
    ) -> List[Any]:
        """Builds a 62-column (A..BJ, idx 0..61) Operations row from hydrated sheet + cache."""
        from common.schema_constants import (
            COL_ADDRESS, COL_CDP_SHEET, COL_CF_IF_TIME, COL_COMPANY_NAME, COL_CRAWLING_STATUS,
            COL_CURATION_SHEET, COL_CURATION_TYPE, COL_EMAIL, COL_ENGINE_CLEARED_TIME,
            COL_ENGINE_PICKED_TIME, COL_ERROR_CODE, COL_ERROR_REASON, COL_FEED_ID,
            COL_FEED_NAME, COL_FEED_NUM, COL_FEED_VERIFICATION, COL_FY,
            COL_HASHTAGS_ADDED, COL_IF_ID, COL_IF_NAME, COL_IF_NUM, COL_IF_PF_TIME, COL_LD,
            COL_LINKEDIN, COL_LOGO, COL_MANUAL_WORK, COL_PHONE,
            COL_PUBLISHED_STATUS, COL_PUBLISH_FUNNEL_ID, COL_PUBLISH_FUNNEL_NAME,
            COL_RAW_DATA, COL_SD, COL_SOCIAL_MEDIA, COL_TC_COMPLETED_TIME, COL_TC_FINAL_URL,
            COL_TC_HTTP_STATUS, COL_TC_JOB_GEN_TIME, COL_TC_JOB_ID, COL_TC_S3_HTML,
            COL_TC_S3_MARKDOWN, COL_TC_SIGNALS, COL_TC_STATUS, COL_TC_URL,
            COL_WRITE_API_PF_STATUS, COL_WRITE_API_STATUS, TOTAL_SCHEMA_COLUMNS,
        )
        rec = record or (cache_instance.get(domain) if cache_instance else {}) or {}

        in_row = list(hydrated_row)
        if len(in_row) < TOTAL_SCHEMA_COLUMNS:
            in_row = in_row + [""] * (TOTAL_SCHEMA_COLUMNS - len(in_row))

        row_out = [""] * TOTAL_SCHEMA_COLUMNS
        # 1. Input Metadata (Cols A..Q / idx 0..16)
        for i in range(17):
            row_out[i] = in_row[i]

        # 2. Cols R..BJ (idx 17..61)
        write_map = (
            (COL_ENGINE_PICKED_TIME, "enginePickedTime"),
            (COL_ENGINE_CLEARED_TIME, "engineClearedTime"),
            (COL_CRAWLING_STATUS, "engineClearedStatus"),
            (COL_TC_JOB_ID, "tc_job_id"),
            (COL_TC_JOB_GEN_TIME, "tc_job_gen_time"),
            (COL_TC_STATUS, "tc_status"),
            (COL_TC_FINAL_URL, "tc_final_url"),
            (COL_TC_S3_HTML, "tc_s3_html"),
            (COL_TC_S3_MARKDOWN, "tc_s3_markdown"),
            (COL_TC_HTTP_STATUS, "tc_http_status"),
            (COL_TC_SIGNALS, "tc_signals"),
            (COL_TC_COMPLETED_TIME, "tc_completed_time"),
            (COL_TC_URL, "tc_url"),
            (COL_ERROR_CODE, "tc_error_code"),
            (COL_ERROR_REASON, "tc_error_reason"),
            (COL_SD, "sr_sd"),
            (COL_LD, "sr_ld"),
            (COL_IF_NUM, "output_data_if"),
            (COL_IF_NAME, "output_data_if_name"),
            (COL_IF_ID, "output_data_if_id"),
            (COL_FEED_NUM, "output_data_feed"),
            (COL_FEED_NAME, "final_feed_name"),
            (COL_FEED_ID, "final_feed_id"),
            (COL_FEED_VERIFICATION, "feed_verification"),
            (COL_PUBLISH_FUNNEL_NAME, "final_pub_funnel_name"),
            (COL_PUBLISH_FUNNEL_ID, "final_pub_funnel_id"),
            (COL_WRITE_API_STATUS, "cf_if_status"),
            (COL_CF_IF_TIME, "cf_if_time"),
            (COL_WRITE_API_PF_STATUS, "if_pf_status"),
            (COL_IF_PF_TIME, "if_pf_time"),
            (COL_HASHTAGS_ADDED, "combined_hashtags"),
            (COL_COMPANY_NAME, "cdp_company_name"),
            (COL_FY, "cdp_fy"),
            (COL_LOGO, "cdp_logo"),
            (COL_ADDRESS, "cdp_address"),
            (COL_LINKEDIN, "cdp_linkedin"),
            (COL_SOCIAL_MEDIA, "cdp_social_media"),
            (COL_EMAIL, "cdp_email"),
            (COL_PHONE, "cdp_phone"),
            (COL_PUBLISHED_STATUS, "cdp_published_status"),
            (COL_CURATION_TYPE, "curation_type"),
            (COL_MANUAL_WORK, "manual_team"),
            (COL_CURATION_SHEET, "curation_sheet"),
            (COL_CDP_SHEET, "cdp_sheet"),
        )
        for col_i, key in write_map:
            row_out[col_i] = rec.get(key) or in_row[col_i] or ""
        row_out[COL_RAW_DATA] = "Raw Data Appended - csv only" if rec.get("scrappingBeautySoup") else (in_row[COL_RAW_DATA] or "")

        return row_out[:TOTAL_SCHEMA_COLUMNS]


def is_pid_alive(pid: Optional[int]) -> bool:
    """Checks if a process ID is currently running (rejects POSIX zombie/<defunct> processes)."""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        import psutil
        proc = psutil.Process(pid)
        if str(proc.status() or "").lower() == "zombie":
            return False
    except Exception:
        pass
    return True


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

        # 3. 11:00 PM - 12:05 AM IST wind-down & blackout window: Do not auto-resume during nightly shutdown
        if is_pre_cutoff_window(current_dt) or is_5am_ist_cutoff(current_dt):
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
