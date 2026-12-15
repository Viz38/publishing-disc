"""
Official 49-Column Operations Schema Constants (Columns A through AW / 0-indexed as 0 to 48).

Layout:
  - Cols A..L (0..11): Operations Input & Platform Metadata
      0 (A):  Domain
      1 (B):  Funnel Name
      2 (C):  Funnel ID
      3 (D):  Filter Group Name
      4 (E):  Filter Group ID
      5 (F):  Filter Name
      6 (G):  Filter ID
      7 (H):  Payload
      8 (I):  Platform Link
      9 (J):  Domain Status
     10 (K):  Domain Profile ID
     11 (L):  Global Published Status
  - Cols M..AW (12..48): Replicated from OR-Engine Main Console Cols E..AO (37 columns)
     12 (M):  Engine Pick Time
     13 (N):  Engine Clear Time
     14 (O):  Pick Time
     15 (P):  Clear Time
     16 (Q):  Status (Scraping Status)
     17 (R):  Type (Scraping Type)
     18 (S):  Error - Code
     19 (T):  Error - Reason
     20 (U):  SD
     21 (V):  LD
     22 (W):  Industry Prediction\n(Industry Number)
     23 (X):  Industry Prediction\n(Industry Funnel Name)
     24 (Y):  Industry Funnel ID
     25 (Z):  Feed Prediction\n(Feed Number)
     26 (AA): Feed Name
     27 (AB): Feed ID
     28 (AC): Feed Verification\n(SR/SS Prompts)
     29 (AD): Publish Funnel Name
     30 (AE): Publish Funnel ID
     31 (AF): CF->IF Movement
     32 (AG): IF->PF Movement
     33 (AH): Hashtags Added
     34 (AI): Eligible for CPT?
     35 (AJ): Company Name
     36 (AK): FY
     37 (AL): Logo
     38 (AM): Address
     39 (AN): Linkedin
     40 (AO): Social Media
     41 (AP): Email
     42 (AQ): Phone
     43 (AR): Status (Published Status)
     44 (AS): Curation Type
     45 (AT): Manual Work to be done
     46 (AU): Curation Sheet
     47 (AV): CDP Sheet
     48 (AW): Source
"""

import inspect
import logging
import re
from typing import Any, Dict, Final, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

TOTAL_SCHEMA_COLUMNS: Final[int] = 49
OP_SCHEMA_COL_COUNT: Final[int] = 49

# =============================================================================
# Section 1: Operations Input & Platform Metadata (Cols 1-12 / A-L / idx 0-11)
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
COL_RESERVED_L: Final[int] = 11  # Backward-compat alias

# =============================================================================
# Section 2: Engine Status (Cols 13-14 / M-N / idx 12-13)
# =============================================================================
COL_ENGINE_PICKED_TIME: Final[int] = 12     # Col M
COL_ENGINE_CLEARED_TIME: Final[int] = 13    # Col N

# =============================================================================
# Section 3: Scraping Status (Cols 15-20 / O-T / idx 14-19)
# =============================================================================
COL_SCRAPING_PICK_TIME: Final[int] = 14     # Col O
COL_TC_JOB_GEN_TIME: Final[int] = 14        # Alias
COL_SCRAPING_CLEAR_TIME: Final[int] = 15    # Col P
COL_TC_COMPLETED_TIME: Final[int] = 15      # Alias
COL_SCRAPING_STATUS: Final[int] = 16        # Col Q
COL_TC_STATUS: Final[int] = 16              # Alias
COL_CRAWLING_STATUS: Final[int] = 16        # Alias
COL_SCRAPING_TYPE: Final[int] = 17          # Col R
COL_ERROR_CODE: Final[int] = 18             # Col S
COL_ERROR_REASON: Final[int] = 19           # Col T

# =============================================================================
# Section 4: LLM Predictions (Cols 21-31 / U-AE / idx 20-30)
# =============================================================================
COL_SD: Final[int] = 20                     # Col U
COL_LD: Final[int] = 21                     # Col V
COL_GEMINI_IF_STATUS: Final[int] = 22       # Col W (Industry Num)
COL_IF_NUM: Final[int] = 22
COL_GEMINI_IF_NAME: Final[int] = 23         # Col X
COL_IF_NAME: Final[int] = 23
COL_GEMINI_IF_ID: Final[int] = 24           # Col Y
COL_IF_ID: Final[int] = 24
COL_FEED_NUMBER: Final[int] = 25            # Col Z
COL_FEED_NUM: Final[int] = 25
COL_FEED_NAME: Final[int] = 26              # Col AA
COL_FEED_ID: Final[int] = 27                # Col AB
COL_FEED_VERIFICATION: Final[int] = 28      # Col AC
COL_PUBLISH_FUNNEL_NAME: Final[int] = 29    # Col AD
COL_PUBLISH_FUNNEL_ID: Final[int] = 30      # Col AE

# =============================================================================
# Section 5: TRACNX APIs (Cols 32-35 / AF-AI / idx 31-34)
# =============================================================================
COL_WRITE_API_STATUS: Final[int] = 31       # Col AF: CF->IF Movement
COL_WRITE_API_PF_STATUS: Final[int] = 32    # Col AG: IF->PF Movement
COL_TAGS_ADDED_PROFILE: Final[int] = 33     # Col AH: Hashtags Added
COL_HASHTAGS_ADDED: Final[int] = 33
COL_ELIGIBLE_CPT: Final[int] = 34           # Col AI: Eligible for CPT?

# =============================================================================
# Section 6: Company Data Points (Cols 36-43 / AJ-AQ / idx 35-42)
# =============================================================================
COL_COMPANY_NAME: Final[int] = 35           # Col AJ
COL_FY: Final[int] = 36                     # Col AK
COL_LOGO: Final[int] = 37                   # Col AL
COL_ADDRESS: Final[int] = 38                # Col AM
COL_LINKEDIN: Final[int] = 39               # Col AN
COL_SOCIAL_MEDIA: Final[int] = 40           # Col AO
COL_EMAIL: Final[int] = 41                  # Col AP
COL_PHONE: Final[int] = 42                  # Col AQ

# =============================================================================
# Section 7: Published / Failure / Input (Cols 44-49 / AR-AW / idx 43-48)
# =============================================================================
COL_PUBLISHED_STATUS: Final[int] = 43       # Col AR
COL_CURATION_TYPE: Final[int] = 44          # Col AS
COL_MANUAL_WORK: Final[int] = 45            # Col AT
COL_CURATION_SHEET: Final[int] = 46         # Col AU
COL_CDP_SHEET: Final[int] = 47              # Col AV
COL_SOURCE: Final[int] = 48                 # Col AW

# Operations OP_IDX_* Aliases (single source of truth for sr_integration / manual_router / mis_reporter)
OP_IDX_DOMAIN: Final[int] = COL_DOMAIN
OP_IDX_PROFILE_ID: Final[int] = COL_DOMAIN_PROFILE_ID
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
OP_IDX_IF_PF_STATUS: Final[int] = COL_WRITE_API_PF_STATUS
OP_IDX_HASHTAGS_ADDED: Final[int] = COL_HASHTAGS_ADDED
OP_IDX_ELIGIBLE_CPT: Final[int] = COL_ELIGIBLE_CPT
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
OP_IDX_SOURCE: Final[int] = COL_SOURCE
# Legacy compatibility names mapped to new positions
OP_IDX_CONTACT_DETAILS: Final[int] = COL_EMAIL
OP_IDX_MANUAL_TEAM: Final[int] = COL_MANUAL_WORK
OP_IDX_MANUAL_REASON: Final[int] = COL_ERROR_REASON

OPS_ROW1_HEADERS: Final[Tuple[str, ...]] = (
    "INPUT", "", "", "", "", "", "", "", "", "", "", "",
    "OR Engine Status", "",
    "Scraping Status", "", "", "", "", "",
    "LLM Predictions", "", "", "", "", "", "", "", "", "", "",
    "TRACNX APIs", "", "", "",
    "Company Data Points", "", "", "", "", "", "", "",
    "Published", "Failure", "", "", "", "Input",
)

OPS_ROW2_HEADERS: Final[Tuple[str, ...]] = (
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
    "Engine Pick Time",
    "Engine Clear Time",
    "Pick Time",
    "Clear Time",
    "Status",
    "Type",
    "Error - Code",
    "Error - Reason",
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
    "CF->IF Movement",
    "IF->PF Movement",
    "Hashtags Added",
    "Eligible for CPT?",
    "Company Name",
    "FY",
    "Logo",
    "Address",
    "Linkedin",
    "Social Media",
    "Email",
    "Phone",
    "Status",
    "Curation Type",
    "Manual Work to be done",
    "Curation Sheet",
    "CDP Sheet",
    "Source",
)

COLUMN_INDEX_MAP: Final[Dict[int, str]] = {
    i: h.replace("\n", " ") for i, h in enumerate(OPS_ROW2_HEADERS)
}


def col_letter(idx: int) -> str:
    """Convert a 0-based column index to an A1 column letter (0 -> A, 48 -> AW)."""
    out = ""
    n = int(idx) + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


async def append_rows_anchored(
    ws: Any,
    rows: List[List[Any]],
    table_range: str = "A1:AW2",
    value_input_option: str = "USER_ENTERED",
) -> Any:
    """
    Append rows anchored to the full header table range (`A1:AW2`) so Google Sheets'
    implicit table detection starts at Column A even if an Apps Script or filter view left an offset.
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
    Build a mapping `{old_idx: new_idx}` from legacy 57/64/67/70-column Operations
    Row 2 headers to the canonical 49-column (`A..AW`) indices.
    Cols `0..11` (`A..L`) always preserve 1:1 identity.
    """
    mapping: Dict[int, int] = {i: i for i in range(12)}
    hdrs = [_norm_hdr(h) for h in old_row2]
    assigned_new: set = set(range(12))

    def _assign(old_i: int, new_i: int) -> None:
        if new_i not in assigned_new:
            mapping[old_i] = new_i
            assigned_new.add(new_i)

    # First pass: exact/unambiguous semantic header matches from right to left or priority order
    for old_i, h in enumerate(hdrs):
        if old_i < 12 or not h:
            continue
        if h == "engine pick time":
            _assign(old_i, COL_ENGINE_PICKED_TIME)
        elif h == "engine clear time":
            _assign(old_i, COL_ENGINE_CLEARED_TIME)
        elif h == "pick time":
            _assign(old_i, COL_SCRAPING_PICK_TIME)
        elif h == "clear time":
            _assign(old_i, COL_SCRAPING_CLEAR_TIME)
        elif h == "error - code":
            _assign(old_i, COL_ERROR_CODE)
        elif h == "error - reason":
            _assign(old_i, COL_ERROR_REASON)
        elif h == "sd" or (h.startswith("gemini output - 1") and "summery" in h and "sd" not in hdrs):
            _assign(old_i, COL_SD)
        elif h == "ld":
            _assign(old_i, COL_LD)
        elif "industry funnel number" in h or "industry number" in h:
            _assign(old_i, COL_IF_NUM)
        elif "industry funnel name" in h or h == "gemini output - 2 (industry funnel name)":
            _assign(old_i, COL_IF_NAME)
        elif h == "industry funnel id" or h == "gemini output - 2 (industry funnel id)":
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
        elif h == "if->pf movement":
            _assign(old_i, COL_WRITE_API_PF_STATUS)
        elif h == "hashtags added" or "disc movement hashtag" in h:
            _assign(old_i, COL_HASHTAGS_ADDED)
        elif h.startswith("eligible for cpt"):
            _assign(old_i, COL_ELIGIBLE_CPT)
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
        elif h == "email" or h == "contact details":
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
        elif h == "source":
            _assign(old_i, COL_SOURCE)

    # Second pass: handle repeated generic names ("TimeStamp", "Status", "Type") by position
    timestamps_seen = 0
    for old_i, h in enumerate(hdrs):
        if old_i < 12 or old_i in mapping:
            continue
        if h == "timestamp":
            timestamps_seen += 1
            if timestamps_seen == 1 and COL_SCRAPING_PICK_TIME not in assigned_new:
                _assign(old_i, COL_SCRAPING_PICK_TIME)
            elif timestamps_seen >= 2 and COL_SCRAPING_CLEAR_TIME not in assigned_new:
                _assign(old_i, COL_SCRAPING_CLEAR_TIME)
        elif h == "status":
            if old_i < 35 and COL_SCRAPING_STATUS not in assigned_new:
                _assign(old_i, COL_SCRAPING_STATUS)
            elif old_i >= 35 and COL_PUBLISHED_STATUS not in assigned_new:
                _assign(old_i, COL_PUBLISHED_STATUS)
        elif h == "type" and old_i >= 12 and old_i < 30:
            _assign(old_i, COL_SCRAPING_TYPE)
    return mapping


def is_49col_schema_headers(row2: Iterable[Any], col_count: Optional[int] = None) -> bool:
    """Return True if Row 2 already matches the 49-col A..AW Operations schema."""
    hdrs = [_norm_hdr(h) for h in row2]
    if len(hdrs) != TOTAL_SCHEMA_COLUMNS:
        return False
    if col_count is not None and col_count != TOTAL_SCHEMA_COLUMNS:
        return False
    return (
        hdrs[0] == "domain"
        and hdrs[11] == "global published status"
        and hdrs[12] == "engine pick time"
        and hdrs[43] == "status"
        and hdrs[48] == "source"
    )


async def ensure_operations_49col_schema(ws: Any) -> bool:
    """
    Automatically migrate an Operations `CF_IF_Engine_Database` worksheet from the legacy
    57/64/67/70-column schema to the 49-column `A..AW` schema on first touch.

    - Keeps `Cols A..L` untouched.
    - Remaps all existing `Row 3+` cells using Row 2 header matching.
    - Writes canonical Row 1 & Row 2 headers (`A1:AW2`) and chunked data rows,
      then resizes the worksheet to `49` columns.
    Returns True if migration ran, False if already migrated.
    """
    all_rows_res = ws.get_all_values()
    all_rows = await all_rows_res if inspect.isawaitable(all_rows_res) else all_rows_res
    if not all_rows or len(all_rows) < 2:
        return False

    row2 = all_rows[1]
    col_count = getattr(ws, "col_count", None)
    if is_49col_schema_headers(row2, col_count=col_count):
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

    # Ensure >= 49 columns before writing A1:AW
    if col_count is not None and col_count < TOTAL_SCHEMA_COLUMNS and hasattr(ws, "resize"):
        res_grow = ws.resize(cols=TOTAL_SCHEMA_COLUMNS)
        if inspect.isawaitable(res_grow):
            await res_grow

    chunk_size = 4000
    for start in range(0, len(migrated_rows), chunk_size):
        chunk = migrated_rows[start : start + chunk_size]
        end_row = start + len(chunk)
        rng = f"A{start + 1}:AW{end_row}"
        upd_res = ws.update(range_name=rng, values=chunk, value_input_option="RAW")
        if inspect.isawaitable(upd_res):
            await upd_res

    if hasattr(ws, "resize") and (col_count is None or col_count != TOTAL_SCHEMA_COLUMNS):
        res_trim = ws.resize(cols=TOTAL_SCHEMA_COLUMNS)
        if inspect.isawaitable(res_trim):
            await res_trim

    logger.info(
        f"✅ Migrated '{getattr(ws, 'title', 'CF_IF_Engine_Database')}' "
        f"({len(migrated_rows) - 2} data rows) to 49-col A..AW schema."
    )
    return True
