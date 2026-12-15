"""
Official 57-Column Master Schema Constants (Columns A through BE / 0-indexed as 0 to 56).
Adheres strictly to GEMINI.md Section 4: Complete Column-by-Column Reference.
Eliminates magic numbers across all discovery pipeline sheets.
"""

from typing import Dict, Final

TOTAL_SCHEMA_COLUMNS: Final[int] = 57

# =============================================================================
# Section 1: Input Metadata (Cols 1-17 / A-Q / idx 0-16)
# =============================================================================
COL_DOMAIN: Final[int] = 0                  # Col A: Domain input (Total row count from Row 3 downwards)
COL_FUNNEL_NAME: Final[int] = 1             # Col B: Funnel Name
COL_FUNNEL_ID: Final[int] = 2               # Col C: Funnel ID
COL_FILTER_GROUP_NAME: Final[int] = 3       # Col D: Filter Group Name
COL_FILTER_GROUP_ID: Final[int] = 4         # Col E: Filter Group ID
COL_FILTER_NAME: Final[int] = 5             # Col F: Filter Name
COL_FILTER_ID: Final[int] = 6               # Col G: Filter ID
COL_PAYLOAD: Final[int] = 7                 # Col H: Payload metadata JSON
COL_PLATFORM_LINK: Final[int] = 8           # Col I: Tracxn platform URL
COL_DOMAIN_STATUS: Final[int] = 9           # Col J: HTTP status code
COL_DOMAIN_PROFILE_ID: Final[int] = 10      # Col K: Tracxn profile ID
COL_RESERVED_L: Final[int] = 11             # Col L: Reserved
COL_PUBLISHED_DATE: Final[int] = 12         # Col M: Domain publish timestamp
COL_INPUT_HASHTAG: Final[int] = 13          # Col N: Pre-existing input hashtags
COL_PS2_VARIABLE: Final[int] = 14           # Col O: Platform variable data
COL_PS2_SCORE: Final[int] = 15              # Col P: Platform relevance score
COL_TRACXN_DESCRIPTIONS: Final[int] = 16    # Col Q: Existing platform overview

# =============================================================================
# Section 2: Engine Stats (Cols 18-20 / R-T / idx 17-19)
# =============================================================================
COL_DB_ADDED_TIME: Final[int] = 17          # Col R: Database Added Time
COL_ENGINE_PICKED_TIME: Final[int] = 18     # Col S: Engine Pick Time
COL_ENGINE_CLEARED_TIME: Final[int] = 19    # Col T: Engine Clear Time

# =============================================================================
# Section 3: Tech Crawler (Cols 21-34 / U-AH / idx 20-33)
# =============================================================================
COL_CRAWLING_STATUS: Final[int] = 20        # Col U: DONE / To be checked
COL_TC_JOB_ID: Final[int] = 21              # Col V: Tech Crawler Job ID
COL_TC_JOB_GEN_TIME: Final[int] = 22        # Col W: Job Generation Timestamp
COL_TC_STATUS: Final[int] = 23              # Col X: Crawler Status (SUCCESS / FAILED)
COL_FINAL_URL: Final[int] = 24              # Col Y: Final resolved redirected URL
COL_S3_HTML: Final[int] = 25                # Col Z: S3 HTML link
COL_S3_MARKDOWN: Final[int] = 26            # Col AA: S3 Markdown link
COL_HTTP_STATUS: Final[int] = 27            # Col AB: Response code (200, 404, etc.)
COL_SIGNALS: Final[int] = 28                # Col AC: Scraper diagnostic signals
COL_RAW_DATA: Final[int] = 29               # Col AD: Scraped Markdown text (strictly capped at 49,000 chars)
COL_TC_COMPLETED_TIME: Final[int] = 30      # Col AE: Crawler completion timestamp
COL_VALIDATED_URL: Final[int] = 31          # Col AF: Crawler validated URL
COL_RESERVED_AG: Final[int] = 32            # Col AG: Reserved
COL_RESERVED_AH: Final[int] = 33            # Col AH: Reserved

# =============================================================================
# Section 4: AI Predictions (Cols 35-49 / AI-AW / idx 34-48)
# =============================================================================
COL_NIM_STATUS: Final[int] = 34             # Col AI: NIM Status (SUCCESS / NO_CONTENT / FAILED)
COL_NIM_SUMMARY: Final[int] = 35            # Col AJ: NIM Summary text (Llama 3 70B output)
COL_GEMINI_IF_INPUT: Final[int] = 36        # Col AK: Prompt input for Industry Funnel
COL_GEMINI_IF_STATUS: Final[int] = 37       # Col AL: Industry Funnel Status
COL_GEMINI_IF_NAME: Final[int] = 38         # Col AM: Target Industry Funnel Name
COL_GEMINI_IF_ID: Final[int] = 39           # Col AN: Target Industry Funnel ID
COL_VALIDATION_INPUT: Final[int] = 40       # Col AO: Prompt input for validation check
COL_VALIDATION_FLAG: Final[int] = 41        # Col AP: Validation flag (Yes / Different IF Found)
COL_FEED_INPUT: Final[int] = 42             # Col AQ: Prompt input for Feed classification
COL_FEED_NUMBER: Final[int] = 43            # Col AR: Gemini Output Feed Number (e.g. 27)
COL_FEED_NAME: Final[int] = 44              # Col AS: Feed Name (e.g. Marketing Services)
COL_RESERVED_AT: Final[int] = 45            # Col AT: Reserved
COL_PUBLISH_FUNNEL_NAME: Final[int] = 46    # Col AU: Publish Funnel Name
COL_PUBLISH_FUNNEL_ID: Final[int] = 47      # Col AV: Publish Funnel ID
COL_RESERVED_AW: Final[int] = 48            # Col AW: Reserved

# =============================================================================
# Section 5: Tracxn Movement & Hashtags (Cols 50-57 / AX-BE / idx 49-56)
# =============================================================================
COL_WRITE_API_STATUS: Final[int] = 49       # Col AX: CF->IF Write API Status (TRUE / FALSE)
COL_MOVEMENT_TIME: Final[int] = 50          # Col AY: CF->IF Movement Timestamp
COL_WRITE_API_PF_STATUS: Final[int] = 51    # Col AZ: IF->PF Write API Status
COL_MOVEMENT_PF_TIME: Final[int] = 52       # Col BA: IF->PF Movement Timestamp
COL_TAG_STATUS_IF: Final[int] = 53          # Col BB: Industry Funnel Tag flag
COL_TAG_STATUS_PF: Final[int] = 54          # Col BC: Publish Funnel Tag flag
COL_TAGS_ADDED_PROFILE: Final[int] = 55     # Col BD: Tags Added to Profile
COL_HASHTAG_DISCOVERY: Final[int] = 56      # Col BE: bu_llm_discovery_processing (yes/no)

# Mapping of index to official column name
COLUMN_INDEX_MAP: Final[Dict[int, str]] = {
    0: "Domain",
    1: "Funnel Name",
    2: "Funnel ID",
    3: "Filter Group Name",
    4: "Filter Group ID",
    5: "Filter Name",
    6: "Filter ID",
    7: "Payload",
    8: "Platform Link",
    9: "Domain Status",
    10: "Domain Profile ID",
    11: "Reserved_L",
    12: "Published Date",
    13: "HashTag",
    14: "PS2 Variable",
    15: "PS2 Score",
    16: "Tracxn Platform (Descriptions)",
    17: "Database Added Time",
    18: "Engine Pick Time",
    19: "Engine Clear Time",
    20: "Crawling Status",
    21: "Job ID",
    22: "TimeStamp_Gen",
    23: "Status",
    24: "Final URL",
    25: "S3 - HTML",
    26: "S3 - Markdown",
    27: "HTTP Status",
    28: "Signals",
    29: "Raw Data",
    30: "TimeStamp_Comp",
    31: "Validated URL",
    32: "Reserved_AG",
    33: "Reserved_AH",
    34: "NIM Status",
    35: "NIM Summary",
    36: "Gemini Input (IF)",
    37: "Gemini Output (IF Status)",
    38: "Gemini Output (IF Name)",
    39: "Gemini Output (IF ID)",
    40: "Gemini Input (Validation)",
    41: "Gemini Output (IF Validation)",
    42: "Gemini Input (Feed)",
    43: "Gemini Output (Feed Number)",
    44: "Feed Name",
    45: "Reserved_AT",
    46: "Publish Funnel Name",
    47: "Publish Funnel ID",
    48: "Reserved_AW",
    49: "Write API Status",
    50: "Movement Time",
    51: "Write API Status (PF)",
    52: "Movement Time (PF)",
    53: "bu_llm_industry_prediction",
    54: "bu_llm_feed_prediction",
    55: "Tags Added to Profile",
    56: "Hashtag (bu_llm_discovery_processing)",
}

# =============================================================================
# Operations 67-Column Schema (Cols A..BO / idx 0..66) & 37-Col IE Console Schema
# =============================================================================
import re as _re
from typing import Any, Iterable, List, Tuple

OP_TOTAL_SCHEMA_COLUMNS: Final[int] = 67  # Cols A (0) .. BO (66)
IE_TOTAL_SCHEMA_COLUMNS: Final[int] = 37  # Cols A (0) .. AK (36)

# 37-Column IE Console Indices (mirrors Main Sheet A..Q + IE Ops R..AK)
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

IE_CONSOLE_HEADERS: Final[Tuple[str, ...]] = (
    "Domain", "Funnel Name", "Funnel ID", "Filter Group Name", "Filter Group ID",
    "Filter Name", "Filter ID", "Payload", "Platform Link", "Domain Status",
    "Domain Profile ID", "Global Published Status", "Published Date", "HashTag",
    "PS2 Variable", "PS2 Score", "Tracxn Platform\n(Descriptions + Titles + Headings)",
    "Assigned Time", "Clear Time",
    "SD", "LD", "Industry Name", "Industry Funnel ID", "Feed Name", "Feed ID",
    "Company Name", "FY", "Logo", "Address", "Linkedin", "Social Media", "Email", "Phone",
    "Curation", "Company Data Points", "Status", "Comments",
)

def is_p0_payload(row: Iterable[Any]) -> bool:
    """Returns True if row belongs to a P0 payload (checked across Filter Group, Filter Name, Payload)."""
    vals = list(row or [])
    for idx in (3, 5, 7, 13):  # Filter Group Name, Filter Name, Payload, HashTag
        if idx < len(vals):
            txt = str(vals[idx] or "").upper()
            if _re.search(r"(?:^|[^A-Z0-9])P0(?:$|[^A-Z0-9])", txt):
                return True
    return False

def pad_row_to_op_schema(row: List[Any], width: int = OP_TOTAL_SCHEMA_COLUMNS) -> List[str]:
    """Pads or truncates a spreadsheet row to the 67-column Operations schema width."""
    out = [str(c) if c is not None else "" for c in (row or [])]
    if len(out) < width:
        out.extend([""] * (width - len(out)))
    return out[:width]


def sanitize_precrawl_row_to_op(row: List[Any]) -> List[str]:
    """
    Normalizes a pre-crawled / ingested row (either legacy 57-col or 67-col) to the 67-col
    Operations schema and strips legacy `'SUCCESS'` status markers from Col AI (SD, idx 34).
    """
    out = pad_row_to_op_schema(row, OP_TOTAL_SCHEMA_COLUMNS)
    if out[34].strip().upper() in ("SUCCESS", "FAILED", "NO_DATA"):
        out[34] = ""
    return out


def build_op_company_row(
    company: Dict[str, Any],
    funnel_name: str,
    funnel_id: str,
    filter_group_name: str,
    filter_group_id: str,
    filter_name: str,
    filter_id: str,
    payload_str: str,
    added_time_str: str,
    default_crawling_status: str = "",
) -> List[str]:
    """
    Builds a canonical 67-column Operations row (`A..BO`) from a Tracxn `/api/2.2/domains`
    company object for both advance pre-crawl and live ingestion.
    Never writes literal `'SUCCESS'` into Col AI (`SD`, idx 34).
    """
    import datetime as _dt

    row = [""] * OP_TOTAL_SCHEMA_COLUMNS
    domain = str(company.get("domain", "") or "").strip()
    row[0] = domain
    row[1] = funnel_name
    row[2] = funnel_id
    row[3] = filter_group_name
    row[4] = filter_group_id
    row[5] = filter_name
    row[6] = filter_id
    row[7] = payload_str
    row[8] = company.get("tracxnUrl", "") or f"https://tracxn.com/d/companies/{company.get('id', '')}"
    row[9] = str(company.get("domainStatus", "") or "")
    row[10] = str(company.get("domainProfileId", "") or company.get("id", "") or "")
    row[11] = str(company.get("globalPublishedStatus", "") or "")

    pub_date = company.get("companyPublishDate") or {}
    if pub_date and isinstance(pub_date, dict) and "year" in pub_date:
        try:
            d = _dt.date(pub_date["year"], pub_date.get("month", 1), pub_date.get("day", 1))
            row[12] = d.strftime("%d/%b/%Y")
        except Exception:
            row[12] = ""

    kws = company.get("keywords", {}) or {}
    hash_tags = kws.get("hashTags", [])
    row[13] = ", ".join(hash_tags) if isinstance(hash_tags, list) else str(hash_tags or "-")

    ps_list = company.get("publishabilityScoreList", []) or []
    if ps_list and isinstance(ps_list, list) and len(ps_list) > 0:
        vars_list = ps_list[0].get("variables", []) or []
        if vars_list and len(vars_list) > 0:
            row[14] = vars_list[0].get("source", {}).get("variableName", "")
            row[15] = str(vars_list[0].get("score", ""))

    wk = company.get("websiteKeywords", {}).get("homePage", {}) or {}
    head = wk.get("head", {}) or {}
    body = wk.get("body", {}) or {}
    title = head.get("title", {}).get("currentValue", "")
    h1_list = body.get("h1", {}).get("value", []) or []
    h2_list = body.get("h2", {}).get("value", []) or []
    desc_list = head.get("description", {}).get("value", []) or []

    row[16] = (
        f"Title :- {title}\n"
        f"Heading 1 :- {', '.join(h1_list) if isinstance(h1_list, list) else str(h1_list)}\n"
        f"Heading 2 :- {', '.join(h2_list) if isinstance(h2_list, list) else str(h2_list)}\n"
        f"Description :- {', '.join(desc_list) if isinstance(desc_list, list) else str(desc_list)}"
    )
    row[17] = added_time_str
    if default_crawling_status:
        row[20] = default_crawling_status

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

    # Keep Col AI (SD) blank on Operations so SR generates a valid SD+LD pair cleanly.
    if any("bu_llm_sr_incorrectprediction" in t for t in raw_tags):
        detailed_desc = str(company.get("detailedDescription") or "").strip()
        if detailed_desc and len(detailed_desc) > 10:
            ld_summary = (
                detailed_desc
                if detailed_desc.startswith("Domain URL :")
                else f"Domain URL : {domain}\n\nCompany Description: \n{detailed_desc}"
            )
            row[20] = "DONE"
            row[21] = ""
            row[23] = "SUCCESS"
            row[29] = "Raw Data Appended - csv only"
            row[35] = ld_summary

    return row

def build_ie_added_fill_requests(sheet_id: int, start_row_0idx: int, end_row_0idx: int) -> List[Dict[str, Any]]:
    """Minimal formatting helper for newly appended IE rows."""
    return [
        {
            "repeatCell": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": int(start_row_0idx),
                    "endRowIndex": int(end_row_0idx),
                    "startColumnIndex": IE_IDX_MANUAL_STATUS,
                    "endColumnIndex": IE_IDX_MANUAL_STATUS + 1,
                },
                "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        }
    ]
