"""
Official 62-Column Operations Schema Constants (Columns A through BJ / 0-indexed as 0 to 61).

Matches `FWD Engine 1..4 - Processing Team` (`SHEET1_ID`..`SHEET4_ID`,
tab `CF_IF_Engine_Database`, `gid=0`):
  - Cols A..Q   (0..16):  INPUT (Domain .. Tracxn Platform Descriptions + Titles + Headings)
  - Cols R..S   (17..18): Engine Status (Engine Pick Time, Engine Clear Time)
  - Cols T..AG  (19..32): TECH CRAWLER STATUS (Crawling Status, Job ID, TimeStamp, Status,
                          Final URL, S3 - HTML, S3 - Markdown, HTTP Status, Signals, Raw Data,
                          TimeStamp, URL, Error - Code, Error - Reason)
  - Cols AH..AR (33..43): LLM Predictions (SD, LD, Industry Number/Name/ID, Feed Number/Name/ID,
                          Feed Verification, Publish Funnel Name/ID)
  - Cols AS..AW (44..48): TRACNX APIs (CF->IF Movement/Time, IF->PF Movement/Time, Hashtags)
  - Cols AX..BE (49..56): Company Data Points (Company Name, FY, Logo, Address, Linkedin,
                          Social Media, Email, Phone)
  - Col  BF     (57):     Published Status
  - Cols BG..BJ (58..61): Failure / Manual Curation (Curation Type, Manual Work to be done,
                          Curation Sheet, CDP Sheet)
"""

import csv as _csv
import datetime as _dt
import inspect
import logging
import os as _os
import re
from typing import Any, Dict, Final, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

TOTAL_SCHEMA_COLUMNS: Final[int] = 62
OP_SCHEMA_COL_COUNT: Final[int] = 62
OP_TOTAL_SCHEMA_COLUMNS: Final[int] = 62

# =============================================================================
# Section 1: INPUT (Cols 1-17 / A-Q / idx 0-16)
# =============================================================================
COL_DOMAIN: Final[int] = 0
COL_FUNNEL_NAME: Final[int] = 1
COL_FUNNEL_ID: Final[int] = 2
COL_FILTER_GROUP_NAME: Final[int] = 3
COL_FILTER_GROUP_ID: Final[int] = 4
COL_FILTER_NAME: Final[int] = 5
COL_FILTER_ID: Final[int] = 6
COL_PAYLOAD: Final[int] = 7
COL_PLATFORM_LINK: Final[int] = 8
COL_DOMAIN_STATUS: Final[int] = 9
COL_DOMAIN_PROFILE_ID: Final[int] = 10
COL_GLOBAL_PUBLISHED_STATUS: Final[int] = 11
COL_RESERVED_L: Final[int] = 11
COL_PUBLISHED_DATE: Final[int] = 12
COL_HASHTAG_INPUT: Final[int] = 13
COL_PS2_VARIABLE: Final[int] = 14
COL_PS2_SCORE: Final[int] = 15
COL_TRACXN_PLATFORM_DESC: Final[int] = 16

# =============================================================================
# Section 2: Engine Status (Cols 18-19 / R-S / idx 17-18)
# =============================================================================
COL_ENGINE_PICKED_TIME: Final[int] = 17      # Col R
COL_ENGINE_CLEARED_TIME: Final[int] = 18     # Col S

# =============================================================================
# Section 3: TECH CRAWLER STATUS (Cols 20-33 / T-AG / idx 19-32)
# =============================================================================
COL_CRAWLING_STATUS: Final[int] = 19         # Col T
COL_TC_JOB_ID: Final[int] = 20               # Col U (all TC job IDs newline-separated)
COL_TC_JOB_GEN_TIME: Final[int] = 21         # Col V
COL_TC_TIMESTAMP: Final[int] = 21            # Alias
COL_SCRAPING_PICK_TIME: Final[int] = 21      # Alias
COL_TC_STATUS: Final[int] = 22               # Col W
COL_SCRAPING_STATUS: Final[int] = 22         # Alias
COL_TC_FINAL_URL: Final[int] = 23            # Col X
COL_TC_S3_HTML: Final[int] = 24              # Col Y
COL_TC_S3_MARKDOWN: Final[int] = 25          # Col Z
COL_TC_HTTP_STATUS: Final[int] = 26          # Col AA
COL_TC_SIGNALS: Final[int] = 27              # Col AB
COL_SCRAPING_TYPE: Final[int] = 27           # Alias
COL_RAW_DATA: Final[int] = 28                # Col AC
COL_TC_COMPLETED_TIME: Final[int] = 29       # Col AD
COL_TC_DONE_TIMESTAMP: Final[int] = 29       # Alias
COL_SCRAPING_CLEAR_TIME: Final[int] = 29     # Alias
COL_TC_URL: Final[int] = 30                  # Col AE
COL_TC_DONE_URL: Final[int] = 30             # Alias
COL_ERROR_CODE: Final[int] = 31              # Col AF
COL_ERROR_REASON: Final[int] = 32            # Col AG

# =============================================================================
# Section 4: LLM Predictions (Cols 34-44 / AH-AR / idx 33-43)
# =============================================================================
COL_SD: Final[int] = 33                      # Col AH
COL_LD: Final[int] = 34                      # Col AI
COL_GEMINI_IF_STATUS: Final[int] = 35        # Col AJ (Industry Number)
COL_IF_NUM: Final[int] = 35
COL_GEMINI_IF_NAME: Final[int] = 36          # Col AK
COL_IF_NAME: Final[int] = 36
COL_GEMINI_IF_ID: Final[int] = 37            # Col AL
COL_IF_ID: Final[int] = 37
COL_FEED_NUMBER: Final[int] = 38             # Col AM
COL_FEED_NUM: Final[int] = 38
COL_FEED_NAME: Final[int] = 39               # Col AN
COL_FEED_ID: Final[int] = 40                 # Col AO
COL_FEED_VERIFICATION: Final[int] = 41       # Col AP
COL_PUBLISH_FUNNEL_NAME: Final[int] = 42     # Col AQ
COL_PUBLISH_FUNNEL_ID: Final[int] = 43       # Col AR

# =============================================================================
# Section 5: TRACNX APIs (Cols 45-49 / AS-AW / idx 44-48)
# =============================================================================
COL_WRITE_API_STATUS: Final[int] = 44        # Col AS: CF->IF Movement
COL_CF_IF_TIME: Final[int] = 45              # Col AT: CF->IF Movement Time
COL_WRITE_API_PF_STATUS: Final[int] = 46     # Col AU: IF->PF Movement
COL_IF_PF_TIME: Final[int] = 47              # Col AV: IF->PF Movement Time
COL_TAGS_ADDED_PROFILE: Final[int] = 48      # Col AW: Hashtags
COL_HASHTAGS_ADDED: Final[int] = 48

# =============================================================================
# Section 6: Company Data Points (Cols 50-57 / AX-BE / idx 49-56)
# =============================================================================
COL_COMPANY_NAME: Final[int] = 49            # Col AX
COL_FY: Final[int] = 50                      # Col AY
COL_LOGO: Final[int] = 51                    # Col AZ
COL_ADDRESS: Final[int] = 52                 # Col BA
COL_LINKEDIN: Final[int] = 53                # Col BB
COL_SOCIAL_MEDIA: Final[int] = 54            # Col BC
COL_EMAIL: Final[int] = 55                   # Col BD
COL_PHONE: Final[int] = 56                   # Col BE

# =============================================================================
# Section 7: Published & Failure / Manual Curation (Cols 58-62 / BF-BJ / idx 57-61)
# =============================================================================
COL_PUBLISHED_STATUS: Final[int] = 57        # Col BF: Status
COL_CURATION_TYPE: Final[int] = 58           # Col BG: Curation Type
COL_MANUAL_WORK: Final[int] = 59             # Col BH: Manual Work to be done
COL_CURATION_SHEET: Final[int] = 60          # Col BI: Curation Sheet
COL_CDP_SHEET: Final[int] = 61               # Col BJ: CDP Sheet

# Compatibility aliases for legacy callers referencing removed columns
COL_ELIGIBLE_CPT: Final[int] = COL_PUBLISHED_STATUS
COL_SOURCE: Final[int] = COL_FILTER_NAME

# Operations OP_IDX_* Aliases (single source of truth)
OP_IDX_DOMAIN: Final[int] = COL_DOMAIN
OP_IDX_PLATFORM_LINK: Final[int] = COL_PLATFORM_LINK
OP_IDX_PROFILE_ID: Final[int] = COL_DOMAIN_PROFILE_ID
OP_IDX_HASHTAG_INPUT: Final[int] = COL_HASHTAG_INPUT
OP_IDX_TC_JOB_ID: Final[int] = COL_TC_JOB_ID
OP_IDX_TC_STATUS: Final[int] = COL_TC_STATUS
OP_IDX_TC_FINAL_URL: Final[int] = COL_TC_FINAL_URL
OP_IDX_TC_S3_HTML: Final[int] = COL_TC_S3_HTML
OP_IDX_TC_S3_MARKDOWN: Final[int] = COL_TC_S3_MARKDOWN
OP_IDX_TC_HTTP_STATUS: Final[int] = COL_TC_HTTP_STATUS
OP_IDX_TC_SIGNALS: Final[int] = COL_TC_SIGNALS
OP_IDX_RAW_DATA: Final[int] = COL_RAW_DATA
OP_IDX_ERROR_CODE: Final[int] = COL_ERROR_CODE
OP_IDX_ERROR_REASON: Final[int] = COL_ERROR_REASON
OP_IDX_SD: Final[int] = COL_SD
OP_IDX_LD: Final[int] = COL_LD
OP_IDX_IF_NUM: Final[int] = COL_IF_NUM
OP_IDX_IF_NAME: Final[int] = COL_IF_NAME
OP_IDX_IF_ID: Final[int] = COL_IF_ID
OP_IDX_FEED_NUM: Final[int] = COL_FEED_NUM
OP_IDX_FEED_NAME: Final[int] = COL_FEED_NAME
OP_IDX_FEED_ID: Final[int] = COL_FEED_ID
OP_IDX_FEED_VERIFICATION: Final[int] = COL_FEED_VERIFICATION
OP_IDX_PUB_FUNNEL_NAME: Final[int] = COL_PUBLISH_FUNNEL_NAME
OP_IDX_PUB_FUNNEL_ID: Final[int] = COL_PUBLISH_FUNNEL_ID
OP_IDX_CF_IF_STATUS: Final[int] = COL_WRITE_API_STATUS
OP_IDX_CF_IF_TIME: Final[int] = COL_CF_IF_TIME
OP_IDX_IF_PF_STATUS: Final[int] = COL_WRITE_API_PF_STATUS
OP_IDX_IF_PF_TIME: Final[int] = COL_IF_PF_TIME
OP_IDX_HASHTAGS_ADDED: Final[int] = COL_HASHTAGS_ADDED
OP_IDX_ELIGIBLE_CPT: Final[int] = COL_PUBLISHED_STATUS
OP_IDX_COMPANY_NAME: Final[int] = COL_COMPANY_NAME
OP_IDX_FY: Final[int] = COL_FY
OP_IDX_LOGO: Final[int] = COL_LOGO
OP_IDX_ADDRESS: Final[int] = COL_ADDRESS
OP_IDX_LINKEDIN: Final[int] = COL_LINKEDIN
OP_IDX_SOCIAL_MEDIA: Final[int] = COL_SOCIAL_MEDIA
OP_IDX_EMAIL: Final[int] = COL_EMAIL
OP_IDX_PHONE: Final[int] = COL_PHONE
OP_IDX_PUBLISHED_STATUS: Final[int] = COL_PUBLISHED_STATUS
OP_IDX_CURATION_TYPE: Final[int] = COL_CURATION_TYPE
OP_IDX_MANUAL_WORK: Final[int] = COL_MANUAL_WORK
OP_IDX_CURATION_SHEET: Final[int] = COL_CURATION_SHEET
OP_IDX_CDP_SHEET: Final[int] = COL_CDP_SHEET
OP_IDX_SOURCE: Final[int] = COL_FILTER_NAME
OP_IDX_CONTACT_DETAILS: Final[int] = COL_EMAIL
OP_IDX_MANUAL_TEAM: Final[int] = COL_MANUAL_WORK
OP_IDX_MANUAL_REASON: Final[int] = COL_ERROR_REASON
OP_IDX_TDP_ID: Final[int] = COL_PUBLISHED_STATUS  # Stored in cache/SS; not a main sheet col
OP_IDX_SS_HANDOFF: Final[int] = COL_PUBLISHED_STATUS

from common.sheet_registry import get_sheet_id as _get_sheet_id

OPS_TEMPLATE_SHEET_ID: str = _get_sheet_id("SHEET1_ID")

_r1 = [""] * TOTAL_SCHEMA_COLUMNS
_r1[0] = "INPUT"
_r1[17] = "Engine Status"
_r1[19] = "TECH CRALWER STATUS"
_r1[33] = "LLM Predictions"
_r1[44] = "TRACNX APIs"
_r1[49] = "Company Data Points"
_r1[57] = "Published"
_r1[58] = "Failure"
OPS_ROW1_HEADERS: Final[Tuple[str, ...]] = tuple(_r1)

OPS_ROW2_HEADERS: Final[Tuple[str, ...]] = (
    # 0..16 (A..Q)
    "Domain",
    "Funnel Name",
    "Funnel ID",
    "Filter Group Name",
    "Filter Group ID",
    "Filter Name",
    "Filter ID",
    "Payload",
    "Platform Link",
    "Domain Status",
    "Domain Profile ID",
    "Global Published Status",
    "Published Date",
    "HashTag",
    "PS2 Variable",
    "PS2 Score",
    "Tracxn Platform\n(Descriptions + Titles + Headings)",
    # 17..18 (R..S)
    "Engine Pick Time",
    "Engine Clear Time",
    # 19..32 (T..AG)
    "Crawling Status",
    "Job ID",
    "TimeStamp",
    "Status",
    "Final URL",
    "S3 - HTML",
    "S3 - Markdown",
    "HTTP Status",
    "Signals",
    "Raw Data",
    "TimeStamp",
    "URL",
    "Error - Code",
    "Error - Reason",
    # 33..43 (AH..AR)
    "SD",
    "LD",
    "Industry Prediction\n(Industry Number)",
    "Industry Prediction\n(Industry Funnel Name)",
    "Industry Funnel ID",
    "Feed Prediction\n(Feed Number)",
    "Feed Name",
    "Feed ID",
    "Feed Verification\n(SR/SS Prompts)",
    "Publish Funnel Name",
    "Publish Funnel ID",
    # 44..48 (AS..AW)
    "CF->IF Movement",
    "CF->IF Movement Time",
    "IF->PF Movement",
    "IF->PF Movement Time",
    "Hashtags",
    # 49..56 (AX..BE)
    "Company Name",
    "FY",
    "Logo",
    "Address",
    "Linkedin",
    "Social Media",
    "Email",
    "Phone",
    # 57 (BF)
    "Status",
    # 58..61 (BG..BJ)
    "Curation Type",
    "Manual Work to be done",
    "Curation Sheet",
    "CDP Sheet",
)

# 37-Column IE FWD Console Headers (gid=1699589395 in Roster Col N sheets)
IE_CONSOLE_HEADERS: Final[Tuple[str, ...]] = (
    "Domain",
    "Funnel Name",
    "Funnel ID",
    "Filter Group Name",
    "Filter Group ID",
    "Filter Name",
    "Filter ID",
    "Payload",
    "Platform Link",
    "Domain Status",
    "Domain Profile ID",
    "Global Published Status",
    "Published Date",
    "HashTag",
    "PS2 Variable",
    "PS2 Score",
    "Tracxn Platform\n(Descriptions + Titles + Headings)",
    "Assigned Time",
    "Clear Time",
    "SD",
    "LD",
    "Industry Name",
    "Industry Funnel ID",
    "Feed Name",
    "Feed ID",
    "Company Name",
    "FY",
    "Logo",
    "Address",
    "Linkedin",
    "Social Media",
    "Email",
    "Phone",
    "Curation",
    "Company Data Points",
    "Status",
    "Comments",
)

IE_TOTAL_SCHEMA_COLUMNS: Final[int] = len(IE_CONSOLE_HEADERS)  # 37 (Cols A..AK)
IE_IDX_ASSIGNED_TIME: Final[int] = 17
IE_IDX_CLEAR_TIME: Final[int] = 18
IE_IDX_SD: Final[int] = 19
IE_IDX_LD: Final[int] = 20
IE_IDX_INDUSTRY_NAME: Final[int] = 21
IE_IDX_INDUSTRY_ID: Final[int] = 22
IE_IDX_FEED_NAME: Final[int] = 23
IE_IDX_FEED_ID: Final[int] = 24
IE_IDX_COMPANY_NAME: Final[int] = 25
IE_IDX_FY: Final[int] = 26
IE_IDX_LOGO: Final[int] = 27
IE_IDX_ADDRESS: Final[int] = 28
IE_IDX_LINKEDIN: Final[int] = 29
IE_IDX_SOCIAL_MEDIA: Final[int] = 30
IE_IDX_EMAIL: Final[int] = 31
IE_IDX_PHONE: Final[int] = 32
IE_IDX_CURATION_REQ: Final[int] = 33
IE_IDX_CDP_REQ: Final[int] = 34
IE_IDX_MANUAL_STATUS: Final[int] = 35
IE_IDX_FUNNEL_COMMENTS: Final[int] = 36


def build_ie_added_fill_requests(
    sheet_id: int,
    start_row: int,
    end_row: int,
    *,
    col_count: int = IE_TOTAL_SCHEMA_COLUMNS,
) -> List[Dict[str, Any]]:
    """Clear explicit row background fill (so Conditional Formatting works) and ensure data rows are not bold."""
    if end_row <= start_row:
        return []
    return [{
        "repeatCell": {
            "range": {
                "sheetId": int(sheet_id),
                "startRowIndex": int(start_row),
                "endRowIndex": int(end_row),
                "startColumnIndex": 0,
                "endColumnIndex": max(int(col_count or IE_TOTAL_SCHEMA_COLUMNS), 1),
            },
            "cell": {
                "userEnteredFormat": {
                    "textFormat": {"bold": False},
                }
            },
            "fields": "userEnteredFormat.backgroundColor,userEnteredFormat.backgroundColorStyle,userEnteredFormat.textFormat.bold",
        }
    }]

COLUMN_INDEX_MAP: Final[Dict[int, str]] = {
    i: h.replace("\n", " ") for i, h in enumerate(OPS_ROW2_HEADERS)
}


def col_letter(idx: int) -> str:
    """Convert a 0-based column index to an A1 column letter (0 -> A, 61 -> BJ)."""
    out = ""
    n = int(idx) + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def is_p0_payload(row: Sequence[Any]) -> bool:
    """
    Returns True ONLY if the domain originates from a P0 filter/payload.
    Inspects Filter Group Name (Col D), Filter Name (Col F), Payload (Col H), and HashTag (Col N).
    """
    if not row:
        return False
    checks = []
    for idx in (COL_FILTER_GROUP_NAME, COL_FILTER_NAME, COL_PAYLOAD, COL_HASHTAG_INPUT):
        if len(row) > idx and row[idx]:
            checks.append(str(row[idx]))
    combined = " ".join(checks)
    return bool(re.search(r"\bp0\b", combined, re.IGNORECASE))


def _detect_legacy_row_schema(src: Sequence[Any]) -> str:
    """
    Detects whether a CSV/sheet row uses the canonical 62-col (`A..BJ`) layout or a legacy
    layout (`49col`, `57col`, `67col`).
    """
    n = len(src)
    if n == 49:
        return "49col"
    if n == 57:
        return "57col"
    if n == 67:
        return "67col"

    # Guard against a 57-col row that was naively padded to 62 cols:
    # In 57-col, Col V (idx 21) holds TC Job ID (`bu-daily_render_...`) while Col U (idx 20)
    # holds Crawling Status (`DONE` / `To be checked` / empty).
    if n >= 22:
        c20 = str(src[20] or "").strip()
        c21 = str(src[21] or "").strip()
        if "bu-daily_render_" in c21 and "bu-daily_render_" not in c20:
            return "57col"
    return "62col"


def convert_legacy_row_to_62col(
    row: Sequence[Any],
    cache_rec: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Converts a row from any legacy schema (`49col`, `57col`, `67col`) or canonical `62col`
    into the exact 62-column (`A..BJ`) Operations schema without column shifting or
    polluting Col AH (`SD`, idx 33) with literal `'SUCCESS'`.
    """
    out = [""] * TOTAL_SCHEMA_COLUMNS
    src = [str(x) if x is not None else "" for x in (row or [])]
    if not src:
        return out

    def _get(idx: int) -> str:
        return src[idx] if idx < len(src) else ""

    schema = _detect_legacy_row_schema(src)

    if schema == "49col":
        # Section 1: A..L (0..11)
        for i in range(min(12, len(src))):
            out[i] = src[i]
        out[COL_ENGINE_PICKED_TIME] = _get(12)
        out[COL_ENGINE_CLEARED_TIME] = _get(13)
        out[COL_TC_JOB_GEN_TIME] = _get(14)
        out[COL_TC_COMPLETED_TIME] = _get(15)
        out[COL_TC_STATUS] = _get(16)
        out[COL_TC_SIGNALS] = _get(17)
        out[COL_ERROR_CODE] = _get(18)
        out[COL_ERROR_REASON] = _get(19)
        out[COL_SD] = _get(20)
        out[COL_LD] = _get(21)
        out[COL_IF_NUM] = _get(22)
        out[COL_IF_NAME] = _get(23)
        out[COL_IF_ID] = _get(24)
        out[COL_FEED_NUM] = _get(25)
        out[COL_FEED_NAME] = _get(26)
        out[COL_FEED_ID] = _get(27)
        out[COL_FEED_VERIFICATION] = _get(28)
        out[COL_PUBLISH_FUNNEL_NAME] = _get(29)
        out[COL_PUBLISH_FUNNEL_ID] = _get(30)
        out[COL_WRITE_API_STATUS] = _get(31)
        out[COL_WRITE_API_PF_STATUS] = _get(32)
        out[COL_HASHTAGS_ADDED] = _get(33)
        # Company Data Points: old AJ..AQ (35..42) -> new AX..BE (49..56)
        for offset in range(8):
            out[COL_COMPANY_NAME + offset] = _get(35 + offset)
        out[COL_PUBLISHED_STATUS] = _get(43)
        out[COL_CURATION_TYPE] = _get(44)
        out[COL_MANUAL_WORK] = _get(45)
        out[COL_CURATION_SHEET] = _get(46)
        out[COL_CDP_SHEET] = _get(47)
    elif schema in ("57col", "67col"):
        # Section 1: A..Q (0..16) are identical
        for i in range(min(17, len(src))):
            out[i] = src[i]
        # Old Col R (17) was Database Added Time (removed in 62-col)
        out[COL_ENGINE_PICKED_TIME] = _get(18)
        out[COL_ENGINE_CLEARED_TIME] = _get(19)
        # Old Cols U..AH (20..33) shift by -1 to Cols T..AG (19..32)
        for old_idx in range(20, 34):
            out[old_idx - 1] = _get(old_idx)
        # Downstream LLM & Tracxn columns (skip old Col AI idx 34 NIM Status = 'SUCCESS')
        out[COL_IF_NUM] = _get(37)
        out[COL_IF_NAME] = _get(38)
        out[COL_IF_ID] = _get(39)
        out[COL_FEED_NUM] = _get(43)
        out[COL_FEED_NAME] = _get(44)
        out[COL_PUBLISH_FUNNEL_NAME] = _get(46)
        out[COL_PUBLISH_FUNNEL_ID] = _get(47)
        out[COL_WRITE_API_STATUS] = _get(49)
        out[COL_CF_IF_TIME] = _get(50)
        out[COL_WRITE_API_PF_STATUS] = _get(51)
        out[COL_IF_PF_TIME] = _get(52)
        out[COL_HASHTAGS_ADDED] = _get(55)
        if schema == "67col":
            for offset in range(8):
                out[COL_COMPANY_NAME + offset] = _get(57 + offset)
            out[COL_PUBLISHED_STATUS] = _get(65)
            out[COL_CURATION_TYPE] = _get(66)
    else:
        for i in range(min(len(src), TOTAL_SCHEMA_COLUMNS)):
            out[i] = src[i]

    # Hydrate missing TC fields from discovery_cache.csv (crucial when upgrading 49-col rows)
    if cache_rec and isinstance(cache_rec, dict):
        if not out[COL_TC_JOB_ID].strip():
            out[COL_TC_JOB_ID] = str(cache_rec.get("tc_job_id") or "").strip()
        if not out[COL_CRAWLING_STATUS].strip():
            out[COL_CRAWLING_STATUS] = str(cache_rec.get("engineClearedStatus") or "").strip()
        if not out[COL_TC_FINAL_URL].strip():
            out[COL_TC_FINAL_URL] = str(cache_rec.get("tc_final_url") or "").strip()
        if not out[COL_TC_S3_HTML].strip():
            out[COL_TC_S3_HTML] = str(cache_rec.get("tc_s3_html") or "").strip()
        if not out[COL_TC_S3_MARKDOWN].strip():
            out[COL_TC_S3_MARKDOWN] = str(cache_rec.get("tc_s3_markdown") or "").strip()
        if not out[COL_TC_URL].strip():
            out[COL_TC_URL] = str(cache_rec.get("tc_url") or "").strip()

    if str(out[COL_SD]).strip().upper() == "SUCCESS":
        out[COL_SD] = ""
    return out


def auto_upgrade_csv_to_62col(
    csv_path: str,
    cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[bool, int]:
    """
    Inspects `csv_path` (`next_day_pre_crawl.csv` or `local_sheet.csv`) and atomically
    rewrites it to the canonical 62-column (`A..BJ`) schema if any row uses a legacy
    49/57/67-column layout or misaligned TC Job ID column.

    Returns `(was_upgraded, row_count)`. Idempotent on already-canonical 62-col CSVs.
    """
    if not csv_path or not _os.path.exists(csv_path) or _os.path.getsize(csv_path) == 0:
        return False, 0

    raw_rows: List[List[str]] = []
    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        for r in _csv.reader(f):
            if r and any(str(c).strip() for c in r):
                raw_rows.append(r)

    if not raw_rows:
        return False, 0

    needs_upgrade = any(
        len(r) != TOTAL_SCHEMA_COLUMNS or _detect_legacy_row_schema(r) != "62col"
        for r in raw_rows
    )
    if not needs_upgrade:
        return False, len(raw_rows)

    upgraded_rows: List[List[str]] = []
    for r in raw_rows:
        dom_k = str(r[0] or "").strip().lower()
        c_rec = (cache_map or {}).get(dom_k)
        upgraded_rows.append(convert_legacy_row_to_62col(r, cache_rec=c_rec))

    tmp_path = f"{csv_path}.upgrade.tmp.{_os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            _csv.writer(f).writerows(upgraded_rows)
        _os.replace(tmp_path, csv_path)
        logger.info(
            f"🔄 Auto-upgraded legacy CSV {csv_path} ({len(upgraded_rows)} rows) to canonical "
            f"{TOTAL_SCHEMA_COLUMNS}-column Operations layout."
        )
        return True, len(upgraded_rows)
    except Exception as e:
        logger.warning(f"Failed atomic CSV upgrade for {csv_path}: {e}")
        if _os.path.exists(tmp_path):
            try:
                _os.remove(tmp_path)
            except Exception:
                pass
        return False, len(raw_rows)


def sanitize_precrawl_row_to_op(
    row: Sequence[Any],
    cache_rec: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Normalizes any 49/57/62/67-column pre-crawl row into the canonical 62-column (`A..BJ`)
    Operations layout without writing literal `'SUCCESS'` into Col AH (`SD`, idx 33).
    """
    return convert_legacy_row_to_62col(row, cache_rec=cache_rec)


_HEX24_RE = re.compile(r"^[0-9a-fA-F]{24}$")


def is_valid_domain_profile_id(val: Any) -> bool:
    """Returns True ONLY for genuine 24-char hexadecimal Mongo/Tracxn Domain Profile IDs (rejects 43-char base64 entity IDs)."""
    return bool(_HEX24_RE.fullmatch(str(val or "").strip()))


def build_op_company_row(
    company: Dict[str, Any],
    funnel_name: str,
    funnel_id: str,
    filter_group_name: str,
    filter_group_id: str,
    filter_name: str,
    filter_id: str,
    payload_str: str,
    added_time_str: str = "",
    default_crawling_status: str = "",
) -> List[str]:
    """
    Builds a canonical 62-column Operations row (`A..BJ`) from a Tracxn `/api/2.2/domains`
    company object for both advance pre-crawl and live ingestion.
    Never writes literal `'SUCCESS'` into Col AH (`SD`, idx 33).
    """
    row = [""] * TOTAL_SCHEMA_COLUMNS
    domain = str(company.get("domain", "") or "").strip()
    row[COL_DOMAIN] = domain
    row[COL_FUNNEL_NAME] = funnel_name
    row[COL_FUNNEL_ID] = funnel_id
    row[COL_FILTER_GROUP_NAME] = filter_group_name
    row[COL_FILTER_GROUP_ID] = filter_group_id
    row[COL_FILTER_NAME] = filter_name
    row[COL_FILTER_ID] = filter_id
    row[COL_PAYLOAD] = payload_str
    row[COL_PLATFORM_LINK] = company.get("tracxnUrl", "") or f"https://tracxn.com/d/companies/{company.get('id', '')}"
    row[COL_DOMAIN_STATUS] = str(company.get("domainStatus", "") or "")
    raw_dp_id = str(company.get("domainProfileId", "") or "").strip()
    if not is_valid_domain_profile_id(raw_dp_id):
        alt_id = str(company.get("id", "") or "").strip()
        raw_dp_id = alt_id if is_valid_domain_profile_id(alt_id) else ""
    row[COL_DOMAIN_PROFILE_ID] = raw_dp_id
    row[COL_GLOBAL_PUBLISHED_STATUS] = str(company.get("globalPublishedStatus", "") or "")

    pub_date = company.get("companyPublishDate") or {}
    if pub_date and isinstance(pub_date, dict) and "year" in pub_date:
        try:
            d = _dt.date(pub_date["year"], pub_date.get("month", 1), pub_date.get("day", 1))
            row[COL_PUBLISHED_DATE] = d.strftime("%d/%b/%Y")
        except Exception:
            row[COL_PUBLISHED_DATE] = ""

    kws = company.get("keywords", {}) or {}
    hash_tags = kws.get("hashTags", [])
    row[COL_HASHTAG_INPUT] = ", ".join(hash_tags) if isinstance(hash_tags, list) else str(hash_tags or "-")

    ps_list = company.get("publishabilityScoreList", []) or []
    if ps_list and isinstance(ps_list, list):
        vars_list = ps_list[0].get("variables", []) or []
        if vars_list:
            row[COL_PS2_VARIABLE] = vars_list[0].get("source", {}).get("variableName", "")
            row[COL_PS2_SCORE] = str(vars_list[0].get("score", ""))

    wk = company.get("websiteKeywords", {}).get("homePage", {}) or {}
    head = wk.get("head", {}) or {}
    body = wk.get("body", {}) or {}
    title = head.get("title", {}).get("currentValue", "")
    h1_list = body.get("h1", {}).get("value", []) or []
    h2_list = body.get("h2", {}).get("value", []) or []
    desc_list = head.get("description", {}).get("value", []) or []

    row[COL_TRACXN_PLATFORM_DESC] = (
        f"Title :- {title}\n"
        f"Heading 1 :- {', '.join(h1_list) if isinstance(h1_list, list) else str(h1_list)}\n"
        f"Heading 2 :- {', '.join(h2_list) if isinstance(h2_list, list) else str(h2_list)}\n"
        f"Description :- {', '.join(desc_list) if isinstance(desc_list, list) else str(desc_list)}"
    )
    if default_crawling_status:
        row[COL_CRAWLING_STATUS] = default_crawling_status

    raw_tags: List[str] = []
    if isinstance(hash_tags, list):
        raw_tags.extend(str(t).strip().lower() for t in hash_tags)
    elif isinstance(hash_tags, str):
        raw_tags.extend(t.strip().lower() for t in hash_tags.split(","))
    c_ht = company.get("hashTags", [])
    if isinstance(c_ht, list):
        raw_tags.extend(str(t).strip().lower() for t in c_ht)
    elif isinstance(c_ht, str):
        raw_tags.extend(t.strip().lower() for t in c_ht.split(","))

    if any("bu_llm_sr_incorrectprediction" in t for t in raw_tags):
        detailed_desc = str(company.get("detailedDescription") or "").strip()
        if detailed_desc and len(detailed_desc) > 10:
            from common.sr_integration import (
                is_valid_sd_ld,
                sanitize_sd_ld_pair,
                strip_domain_url_prefix,
            )
            clean_desc = strip_domain_url_prefix(detailed_desc)
            sd_val, ld_val = sanitize_sd_ld_pair("", clean_desc)
            if is_valid_sd_ld(sd_val, ld_val):
                row[COL_CRAWLING_STATUS] = "DONE"
                row[COL_TC_JOB_ID] = ""
                row[COL_TC_STATUS] = "SUCCESS"
                row[COL_RAW_DATA] = "Raw Data Appended - csv only"
                row[COL_SD] = sd_val
                row[COL_LD] = ld_val

    return row


async def append_rows_anchored(
    ws: Any,
    rows: List[List[Any]],
    table_range: str = "A1:BJ2",
    value_input_option: str = "USER_ENTERED",
) -> Any:
    """
    Append rows anchored to the full header table range (`A1:BJ2`) so Google Sheets'
    implicit table detection starts at Column A.
    """
    if not rows:
        return None
    clean_rows = [["" if v is None else v for v in r] for r in rows]
    res = ws.append_rows(
        clean_rows,
        value_input_option=value_input_option,
        insert_data_option="INSERT_ROWS",
        table_range=table_range,
    )
    return await res if inspect.isawaitable(res) else res


def _norm_hdr(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def build_old_to_new_column_map(old_row2: Iterable[Any]) -> Dict[int, int]:
    """
    Build `{old_idx: new_idx}` from legacy 49/57/64/67/70-column Operations Row 2
    headers to the canonical 62-column (`A..BJ`) indices.
    Cols `0..16` (`A..Q`) preserve 1:1 identity when present.
    """
    hdrs = [_norm_hdr(h) for h in old_row2]
    mapping: Dict[int, int] = {i: i for i in range(min(12, len(hdrs)))}
    assigned_new: set = set(mapping.values())

    def _assign(old_i: int, new_i: int) -> None:
        if new_i not in assigned_new:
            mapping[old_i] = new_i
            assigned_new.add(new_i)

    for old_i, h in enumerate(hdrs):
        if old_i < 12 or not h:
            continue
        if h == "published date":
            _assign(old_i, COL_PUBLISHED_DATE)
        elif h == "hashtag":
            _assign(old_i, COL_HASHTAG_INPUT)
        elif h == "ps2 variable":
            _assign(old_i, COL_PS2_VARIABLE)
        elif h == "ps2 score":
            _assign(old_i, COL_PS2_SCORE)
        elif h.startswith("tracxn platform"):
            _assign(old_i, COL_TRACXN_PLATFORM_DESC)
        elif h == "engine pick time":
            _assign(old_i, COL_ENGINE_PICKED_TIME)
        elif h == "engine clear time":
            _assign(old_i, COL_ENGINE_CLEARED_TIME)
        elif h == "crawling status":
            _assign(old_i, COL_CRAWLING_STATUS)
        elif h == "job id":
            _assign(old_i, COL_TC_JOB_ID)
        elif h == "final url":
            _assign(old_i, COL_TC_FINAL_URL)
        elif h == "s3 - html":
            _assign(old_i, COL_TC_S3_HTML)
        elif h == "s3 - markdown":
            _assign(old_i, COL_TC_S3_MARKDOWN)
        elif h == "http status":
            _assign(old_i, COL_TC_HTTP_STATUS)
        elif h == "signals":
            _assign(old_i, COL_TC_SIGNALS)
        elif h == "raw data":
            _assign(old_i, COL_RAW_DATA)
        elif h == "url":
            _assign(old_i, COL_TC_URL)
        elif h == "error - code":
            _assign(old_i, COL_ERROR_CODE)
        elif h == "error - reason":
            _assign(old_i, COL_ERROR_REASON)
        elif h == "sd":
            _assign(old_i, COL_SD)
        elif h == "ld":
            _assign(old_i, COL_LD)
        elif "industry funnel number" in h or "industry number" in h:
            _assign(old_i, COL_IF_NUM)
        elif "industry funnel name" in h:
            _assign(old_i, COL_IF_NAME)
        elif h == "industry funnel id":
            _assign(old_i, COL_IF_ID)
        elif "feed number" in h or h.startswith("feed prediction"):
            _assign(old_i, COL_FEED_NUM)
        elif h == "feed name":
            _assign(old_i, COL_FEED_NAME)
        elif h == "feed id":
            _assign(old_i, COL_FEED_ID)
        elif h.startswith("feed verification"):
            _assign(old_i, COL_FEED_VERIFICATION)
        elif h == "publish funnel name":
            _assign(old_i, COL_PUBLISH_FUNNEL_NAME)
        elif h == "publish funnel id":
            _assign(old_i, COL_PUBLISH_FUNNEL_ID)
        elif h == "cf->if movement":
            _assign(old_i, COL_WRITE_API_STATUS)
        elif h == "cf->if movement time":
            _assign(old_i, COL_CF_IF_TIME)
        elif h == "if->pf movement":
            _assign(old_i, COL_WRITE_API_PF_STATUS)
        elif h == "if->pf movement time":
            _assign(old_i, COL_IF_PF_TIME)
        elif h in ("hashtags", "hashtags added"):
            _assign(old_i, COL_HASHTAGS_ADDED)
        elif h == "company name":
            _assign(old_i, COL_COMPANY_NAME)
        elif h == "fy":
            _assign(old_i, COL_FY)
        elif h == "logo":
            _assign(old_i, COL_LOGO)
        elif h == "address":
            _assign(old_i, COL_ADDRESS)
        elif h == "linkedin":
            _assign(old_i, COL_LINKEDIN)
        elif h == "social media":
            _assign(old_i, COL_SOCIAL_MEDIA)
        elif h == "email":
            _assign(old_i, COL_EMAIL)
        elif h == "phone":
            _assign(old_i, COL_PHONE)
        elif h == "published status":
            _assign(old_i, COL_PUBLISHED_STATUS)
        elif h == "curation type":
            _assign(old_i, COL_CURATION_TYPE)
        elif h in ("manual work to be done", "manual team routing"):
            _assign(old_i, COL_MANUAL_WORK)
        elif h == "curation sheet":
            _assign(old_i, COL_CURATION_SHEET)
        elif h == "cdp sheet":
            _assign(old_i, COL_CDP_SHEET)

    timestamps_seen = 0
    for old_i, h in enumerate(hdrs):
        if old_i < 12 or old_i in mapping:
            continue
        if h == "timestamp":
            timestamps_seen += 1
            if timestamps_seen == 1 and COL_TC_JOB_GEN_TIME not in assigned_new:
                _assign(old_i, COL_TC_JOB_GEN_TIME)
            elif timestamps_seen >= 2 and COL_TC_COMPLETED_TIME not in assigned_new:
                _assign(old_i, COL_TC_COMPLETED_TIME)
        elif h == "status":
            if old_i < 35 and COL_TC_STATUS not in assigned_new:
                _assign(old_i, COL_TC_STATUS)
            elif old_i >= 35 and COL_PUBLISHED_STATUS not in assigned_new:
                _assign(old_i, COL_PUBLISHED_STATUS)
    return mapping


def is_62col_schema_headers(row2: Iterable[Any], col_count: Optional[int] = None) -> bool:
    """Return True if Row 2 already matches the 62-col A..BJ Operations schema."""
    hdrs = [_norm_hdr(h) for h in row2]
    if len(hdrs) != TOTAL_SCHEMA_COLUMNS:
        return False
    if col_count is not None and col_count != TOTAL_SCHEMA_COLUMNS:
        return False
    return (
        hdrs[0] == "domain"
        and hdrs[17] == "engine pick time"
        and hdrs[20] == "job id"
        and hdrs[33] == "sd"
        and hdrs[34] == "ld"
        and hdrs[57] == "status"
        and hdrs[61] == "cdp sheet"
    )


is_49col_schema_headers = is_62col_schema_headers


# Section-divider columns requiring a SOLID_MEDIUM black left border across all rows:
# R (17), T (19), AH (33), AS (44), AX (49), BF (57)
SECTION_LEFT_BORDER_COLS: Final[Tuple[int, ...]] = (
    COL_ENGINE_PICKED_TIME,   # Col R  (idx 17)
    COL_CRAWLING_STATUS,      # Col T  (idx 19)
    COL_SD,                   # Col AH (idx 33)
    COL_WRITE_API_STATUS,     # Col AS (idx 44)
    COL_COMPANY_NAME,         # Col AX (idx 49)
    COL_PUBLISHED_STATUS,     # Col BF (idx 57)
)


async def apply_section_left_borders(ws: Any, end_row: Optional[int] = None) -> bool:
    """
    Draws a SOLID_MEDIUM black left border on section-divider columns
    (R, T, AH, AS, AX, BF) across all rows of `ws`.
    Supports both sync `gspread.Worksheet` and async `gspread_asyncio` worksheets.
    """
    ss = getattr(ws, "spreadsheet", None)
    sheet_id = getattr(ws, "id", None)
    if ss is None or sheet_id is None or not hasattr(ss, "batch_update"):
        return False

    row_end = end_row or getattr(ws, "row_count", None) or 1000
    border_spec = {
        "style": "SOLID_MEDIUM",
        "width": 2,
        "color": {"red": 0.0, "green": 0.0, "blue": 0.0},
    }
    requests_body = [
        {
            "updateBorders": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": int(row_end),
                    "startColumnIndex": int(col_idx),
                    "endColumnIndex": int(col_idx) + 1,
                },
                "left": border_spec,
            }
        }
        for col_idx in SECTION_LEFT_BORDER_COLS
    ]
    try:
        res = ss.batch_update({"requests": requests_body})
        if inspect.isawaitable(res):
            await res
        return True
    except Exception as border_err:
        logger.warning(f"Could not apply section left borders on '{getattr(ws, 'title', '')}': {border_err}")
        return False


def apply_section_left_borders_sync(ws: Any, end_row: Optional[int] = None) -> bool:
    """Synchronous helper to draw SOLID_MEDIUM black left borders on R, T, AH, AS, AX, BF."""
    import asyncio
    return asyncio.run(apply_section_left_borders(ws, end_row=end_row))


async def ensure_operations_62col_schema(ws: Any) -> bool:
    """
    Automatically migrate an Operations `CF_IF_Engine_Database` worksheet to the
    canonical 62-column `A..BJ` schema (`FWD Engine 1..4`) if headers differ.
    Always ensures SOLID_MEDIUM left borders are drawn on R, T, AH, AS, AX, BF.
    Returns True if migration ran, False if already on 62-col schema.
    """
    row2_res = ws.row_values(2) if hasattr(ws, "row_values") else None
    if row2_res is not None:
        row2_fast = await row2_res if inspect.isawaitable(row2_res) else row2_res
        if is_62col_schema_headers(row2_fast, col_count=getattr(ws, "col_count", None)):
            await apply_section_left_borders(ws)
            return False

    all_rows_res = ws.get_all_values()
    all_rows = await all_rows_res if inspect.isawaitable(all_rows_res) else all_rows_res
    if not all_rows or len(all_rows) < 2:
        return False

    row2 = all_rows[1]
    col_count = getattr(ws, "col_count", None)
    if is_62col_schema_headers(row2, col_count=col_count):
        await apply_section_left_borders(ws)
        return False

    col_map = build_old_to_new_column_map(row2)
    migrated_rows: List[List[Any]] = [list(OPS_ROW1_HEADERS), list(OPS_ROW2_HEADERS)]
    for old_r in all_rows[2:]:
        new_r = [""] * TOTAL_SCHEMA_COLUMNS
        for old_i, new_i in col_map.items():
            if old_i < len(old_r):
                val = old_r[old_i]
                if val != "" and new_r[new_i] == "":
                    new_r[new_i] = val
        migrated_rows.append(new_r)

    if col_count is not None and col_count < TOTAL_SCHEMA_COLUMNS and hasattr(ws, "resize"):
        res_grow = ws.resize(cols=TOTAL_SCHEMA_COLUMNS)
        if inspect.isawaitable(res_grow):
            await res_grow

    chunk_size = 4000
    for start in range(0, len(migrated_rows), chunk_size):
        chunk = migrated_rows[start : start + chunk_size]
        end_row = start + len(chunk)
        rng = f"A{start + 1}:BJ{end_row}"
        upd_res = ws.update(range_name=rng, values=chunk, value_input_option="RAW")
        if inspect.isawaitable(upd_res):
            await upd_res

    if hasattr(ws, "resize") and (col_count is None or col_count != TOTAL_SCHEMA_COLUMNS):
        res_trim = ws.resize(cols=TOTAL_SCHEMA_COLUMNS)
        if inspect.isawaitable(res_trim):
            await res_trim

    await apply_section_left_borders(ws, end_row=max(len(migrated_rows), getattr(ws, "row_count", 0) or 0))

    logger.info(
        f"✅ Migrated '{getattr(ws, 'title', 'CF_IF_Engine_Database')}' "
        f"({len(migrated_rows) - 2} data rows) to 62-col A..BJ schema."
    )
    return True


ensure_operations_49col_schema = ensure_operations_62col_schema
