"""
Centralized 38-column Main Console and 22-column IE Console schema constants.

Authoritative Main Console Layout (`Console`, Columns A..AL, indices 0..37):
  0 (A):  Ticket ID
  1 (B):  Domain
  2 (C):  Domain Profile ID
  3 (D):  Platform link
  4 (E):  Engine Pick Time
  5 (F):  Engine Clear Time
  6 (G):  Pick Time
  7 (H):  Clear Time
  8 (I):  Status
  9 (J):  Type
 10 (K):  Error - Code
 11 (L):  Error - Reason
 12 (M):  SD
 13 (N):  LD
 14 (O):  Industry Num
 15 (P):  Industry Name
 16 (Q):  Industry ID
 17 (R):  Feed Num
 18 (S):  Feed Name
 19 (T):  Feed ID
 20 (U):  Feed Verification
 21 (V):  Publish Funnel Name
 22 (W):  Publish Funnel ID
 23 (X):  CF->IF Movement
 24 (Y):  IF->PF Movement
 25 (Z):  Hashtags Added
 26 (AA): Eligible for CPT?
 27 (AB): Company Name
 28 (AC): FY
 29 (AD): Logo
 30 (AE): Address
 31 (AF): Linkedin
 32 (AG): Social Media
 33 (AH): Email
 34 (AI): Phone
 35 (AJ): Status (Published)
 36 (AK): Curation Type
 37 (AL): Manual Work to be done
"""

import inspect
import re
from typing import Any, Dict, Final, Iterable, List, Tuple

TOTAL_SCHEMA_COLUMNS: Final[int] = 38
CONSOLE_INGEST_COLUMNS: Final[int] = 41
IE_TOTAL_SCHEMA_COLUMNS: Final[int] = 23

MAIN_CONSOLE_HEADERS: Final[Tuple[str, ...]] = (
    "Ticket ID",
    "Domain",
    "Domain Profile ID",
    "Platform link",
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
    "Industry Num",
    "Industry Name",
    "Industry ID",
    "Feed Num",
    "Feed Name",
    "Feed ID",
    "Feed Verification",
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
    "Status (Published)",
    "Curation Type",
    "Manual Work to be done",
)

IE_CONSOLE_HEADERS: Final[Tuple[str, ...]] = (
    "Ticket ID",
    "Domain",
    "Profile ID",
    "Platform link",
    "Assigned Time",
    "Clear Time",
    "SD",
    "LD",
    "Industry Name",
    "Industry ID",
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
)

COLUMN_INDEX_MAP: Final[Dict[int, str]] = {
    idx: name for idx, name in enumerate(MAIN_CONSOLE_HEADERS)
}

IE_COLUMN_INDEX_MAP: Final[Dict[int, str]] = {
    idx: name for idx, name in enumerate(IE_CONSOLE_HEADERS)
}

# 0-based column indices for Main Console (38 columns: A..AL)
IDX_TICKET_ID: Final[int] = 0
IDX_DOMAIN: Final[int] = 1
IDX_PROFILE_ID: Final[int] = 2
IDX_PLATFORM_LINK: Final[int] = 3
IDX_ENGINE_PICK_TIME: Final[int] = 4
IDX_ENGINE_CLEAR_TIME: Final[int] = 5
IDX_PICK_TIME: Final[int] = 6
IDX_CLEAR_TIME: Final[int] = 7
IDX_STATUS: Final[int] = 8
IDX_TYPE: Final[int] = 9
IDX_ERROR_CODE: Final[int] = 10
IDX_ERROR_REASON: Final[int] = 11
IDX_SD: Final[int] = 12
IDX_LD: Final[int] = 13
IDX_INDUSTRY_NUM: Final[int] = 14
IDX_INDUSTRY_NAME: Final[int] = 15
IDX_INDUSTRY_ID: Final[int] = 16
IDX_FEED_NUM: Final[int] = 17
IDX_FEED_NAME: Final[int] = 18
IDX_FEED_ID: Final[int] = 19
IDX_FEED_VERIFICATION: Final[int] = 20
IDX_PUB_FUNNEL_NAME: Final[int] = 21
IDX_PUB_FUNNEL_ID: Final[int] = 22
IDX_CF_IF_MOVEMENT: Final[int] = 23
IDX_IF_PF_MOVEMENT: Final[int] = 24
IDX_HASHTAGS_ADDED: Final[int] = 25
IDX_ELIGIBLE_CPT: Final[int] = 26
IDX_COMPANY_NAME: Final[int] = 27
IDX_FY: Final[int] = 28
IDX_LOGO: Final[int] = 29
IDX_ADDRESS: Final[int] = 30
IDX_LINKEDIN: Final[int] = 31
IDX_SOCIAL_MEDIA: Final[int] = 32
IDX_EMAIL: Final[int] = 33
IDX_PHONE: Final[int] = 34
IDX_PUBLISHED_STATUS: Final[int] = 35
IDX_CURATION_TYPE: Final[int] = 36
IDX_MANUAL_WORK: Final[int] = 37
IDX_CURATION_SHEET: Final[int] = 38
IDX_CDP_SHEET: Final[int] = 39
IDX_SOURCE: Final[int] = 40

# 0-based column indices for IE Console (23 columns: A..W)
IE_IDX_TICKET_ID: Final[int] = 0
IE_IDX_DOMAIN: Final[int] = 1
IE_IDX_PROFILE_ID: Final[int] = 2
IE_IDX_PLATFORM_LINK: Final[int] = 3
IE_IDX_ASSIGNED_TIME: Final[int] = 4
IE_IDX_CLEAR_TIME: Final[int] = 5
IE_IDX_SD: Final[int] = 6
IE_IDX_LD: Final[int] = 7
IE_IDX_INDUSTRY_NAME: Final[int] = 8
IE_IDX_INDUSTRY_ID: Final[int] = 9
IE_IDX_FEED_NAME: Final[int] = 10
IE_IDX_FEED_ID: Final[int] = 11
IE_IDX_COMPANY_NAME: Final[int] = 12
IE_IDX_FY: Final[int] = 13
IE_IDX_LOGO: Final[int] = 14
IE_IDX_ADDRESS: Final[int] = 15
IE_IDX_LINKEDIN: Final[int] = 16
IE_IDX_SOCIAL_MEDIA: Final[int] = 17
IE_IDX_EMAIL: Final[int] = 18
IE_IDX_PHONE: Final[int] = 19
IE_IDX_CURATION_STATUS: Final[int] = 20
IE_IDX_CDP_STATUS: Final[int] = 21
IE_IDX_STATUS: Final[int] = 22
IE_IDX_FUNNEL_COMMENTS: Final[int] = 23

IE_BASE_STATUS_SPECS: Final[Tuple[Tuple[str, Dict[str, float], Dict[str, float]], ...]] = (
    ("Pending", {"red": 0.957, "green": 0.800, "blue": 0.800}, {"red": 0.600, "green": 0.100, "blue": 0.100}),
    ("WIP", {"red": 0.988, "green": 0.898, "blue": 0.804}, {"red": 0.706, "green": 0.373, "blue": 0.024}),
    ("Done", {"red": 0.851, "green": 0.918, "blue": 0.827}, {"red": 0.153, "green": 0.306, "blue": 0.075}),
)
IE_ESCALATED_STATUS_SPEC: Final[Tuple[str, Dict[str, float], Dict[str, float]]] = (
    "Escalated", {"red": 0.918, "green": 0.859, "blue": 0.980}, {"red": 0.357, "green": 0.173, "blue": 0.565}
)
IE_STATUS_STYLE_SPECS: Final[Tuple[Tuple[str, Dict[str, float], Dict[str, float]], ...]] = (
    IE_BASE_STATUS_SPECS + (IE_ESCALATED_STATUS_SPEC,)
)
IE_MANAGER_EXTRA_STATUS_SPECS: Final[Tuple[Tuple[str, Dict[str, float], Dict[str, float]], ...]] = (
    ("Reject", {"red": 0.902, "green": 0.722, "blue": 0.686}, {"red": 0.498, "green": 0.090, "blue": 0.055}),
)


def get_ie_status_specs(include_reject: bool = False) -> Tuple[Tuple[str, Dict[str, float], Dict[str, float]], ...]:
    """Return status options: Managers get Reject (no Escalated); IEs get Escalated (no Reject)."""
    if include_reject:
        return IE_BASE_STATUS_SPECS + IE_MANAGER_EXTRA_STATUS_SPECS
    return IE_STATUS_STYLE_SPECS


def build_ie_status_col_w_requests(
    sheet_id: int,
    row_count: int,
    *,
    include_reject: bool = False,
) -> List[Dict[str, Any]]:
    """Build Sheets API requests for Col W dropdown ('Pending'/'WIP'/'Done'/'Escalated'|'Reject') and colors."""
    specs = get_ie_status_specs(include_reject=include_reject)
    end_row = max(int(row_count or 0), 3)
    w_range = {
        "sheetId": int(sheet_id),
        "startRowIndex": 2,
        "endRowIndex": end_row,
        "startColumnIndex": IE_IDX_STATUS,
        "endColumnIndex": IE_IDX_STATUS + 1,
    }
    reqs: List[Dict[str, Any]] = [
        {
            "copyPaste": {
                "source": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": IE_IDX_CURATION_STATUS,
                    "endColumnIndex": IE_IDX_CURATION_STATUS + 1,
                },
                "destination": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": IE_IDX_STATUS,
                    "endColumnIndex": IE_IDX_STATUS + 1,
                },
                "pasteType": "PASTE_FORMAT",
            }
        },
        {
            "copyPaste": {
                "source": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 1,
                    "endRowIndex": 2,
                    "startColumnIndex": IE_IDX_CDP_STATUS,
                    "endColumnIndex": IE_IDX_CDP_STATUS + 1,
                },
                "destination": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 1,
                    "endRowIndex": 2,
                    "startColumnIndex": IE_IDX_STATUS,
                    "endColumnIndex": IE_IDX_STATUS + 1,
                },
                "pasteType": "PASTE_FORMAT",
            }
        },
        {
            "updateBorders": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": end_row,
                    "startColumnIndex": IE_IDX_STATUS,
                    "endColumnIndex": IE_IDX_STATUS + 1,
                },
                "left": {
                    "style": "SOLID_MEDIUM",
                    "colorStyle": {"rgbColor": {"red": 0.0, "green": 0.0, "blue": 0.0}},
                },
            }
        },
        {
            "setDataValidation": {
                "range": w_range,
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [{"userEnteredValue": val} for val, _, _ in specs],
                    },
                    "showCustomUi": True,
                    "strict": True,
                },
            }
        },
    ]
    for label, bg_rgb, fg_rgb in specs:
        reqs.append(
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [w_range],
                        "booleanRule": {
                            "condition": {
                                "type": "TEXT_EQ",
                                "values": [{"userEnteredValue": label}],
                            },
                            "format": {
                                "backgroundColor": bg_rgb,
                                "textFormat": {"foregroundColor": fg_rgb, "bold": True},
                            },
                        },
                    },
                    "index": 0,
                }
            }
        )
    return reqs

_SDLD_PATTERN = re.compile(
    r"(?:\*{0,2})SD\s*[:\-]\*{0,2}\s*(.*?)\s*(?:\*{0,2})LD\s*[:\-]\*{0,2}\s*(.*)",
    re.DOTALL | re.IGNORECASE,
)
_SD_ONLY_PATTERN = re.compile(r"^(?:\*{0,2})SD\s*[:\-]\*{0,2}\s*", re.IGNORECASE)
_LD_ONLY_PATTERN = re.compile(r"(?:\*{0,2})LD\s*[:\-]\*{0,2}\s*", re.IGNORECASE)

_ABSTENTION_MARKERS: Final[Tuple[str, ...]] = (
    "content insufficient for generating sd or ld",
    "content is insufficient for generating sd or ld",
    "insufficient content for generating sd or ld",
    "insufficient content to generate sd or ld",
    "content insufficient to generate sd or ld",
    "insufficient information for generating sd or ld",
    "not enough information to generate sd or ld",
)


def is_sdld_insufficient(text: str) -> bool:
    """Return True if NIM output explicitly abstained due to insufficient website content."""
    cleaned = re.sub(r"[*_`\"']+", "", str(text or "")).strip().lower()
    if not cleaned:
        return False
    return any(marker in cleaned for marker in _ABSTENTION_MARKERS)


def split_sd_ld(text: str) -> Tuple[str, str]:
    """
    Parse Short Description (SD) and Long Description (LD) from NIM summary output.

    Supports both plain (`SD: ... LD: ...`) and markdown (`**SD:** ... **LD:** ...`) formats.
    Returns ("", "") when the text is empty or indicates insufficient content.
    """
    raw = str(text or "").strip()
    if not raw or is_sdld_insufficient(raw):
        return "", ""

    match = _SDLD_PATTERN.search(raw)
    if match:
        sd = re.sub(r"^\*+|\*+$", "", match.group(1).strip()).strip()
        ld = re.sub(r"^\*+|\*+$", "", match.group(2).strip()).strip()
        if is_sdld_insufficient(sd) or is_sdld_insufficient(ld):
            return "", ""
        return sd, ld

    if _SD_ONLY_PATTERN.match(raw) and not _LD_ONLY_PATTERN.search(raw):
        return _SD_ONLY_PATTERN.sub("", raw).strip(), ""

    return "", ""


def pad_row(row: Iterable[Any], width: int = TOTAL_SCHEMA_COLUMNS) -> List[str]:
    """Normalize a spreadsheet row sequence to exactly `width` string cells."""
    cells = ["" if v is None else str(v) for v in row]
    if len(cells) < width:
        cells.extend([""] * (width - len(cells)))
    elif len(cells) > width:
        cells = cells[:width]
    return cells


# Main Console section divider columns requiring persistent thickness-2 borders:
# Left border width 2: Col E (4), Col M (12), Col X (23), Col AB (27), Col AJ (35), Col AK (36), Col AO (40)
# Right border width 2: Col F (5)
# Cleared left border: Col I (8)
CONSOLE_LEFT_BORDER_COL_INDICES: Tuple[int, ...] = (4, 12, 23, 27, 35, 36, 40)
CONSOLE_RIGHT_BORDER_COL_INDICES: Tuple[int, ...] = (5,)
CONSOLE_CLEAR_LEFT_BORDER_COL_INDICES: Tuple[int, ...] = (8,)


def build_console_left_border_requests(sheet_id: int, row_count: int) -> List[Dict[str, Any]]:
    """Build Google Sheets `updateBorders` requests enforcing section divider borders on Main Console."""
    end_row = max(int(row_count or 0), 3)
    border_spec = {
        "style": "SOLID_MEDIUM",
        "colorStyle": {"rgbColor": {"red": 0.0, "green": 0.0, "blue": 0.0}},
    }
    reqs: List[Dict[str, Any]] = [
        {
            "updateBorders": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": end_row,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                },
                "left": dict(border_spec),
            }
        }
        for col_idx in CONSOLE_LEFT_BORDER_COL_INDICES
    ]
    reqs.extend(
        {
            "updateBorders": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": end_row,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                },
                "right": dict(border_spec),
            }
        }
        for col_idx in CONSOLE_RIGHT_BORDER_COL_INDICES
    )
    reqs.extend(
        {
            "updateBorders": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": 0,
                    "endRowIndex": end_row,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                },
                "left": {"style": "NONE"},
            }
        }
        for col_idx in CONSOLE_CLEAR_LEFT_BORDER_COL_INDICES
    )
    return reqs


IE_ADDED_CELL_BG_HEX: Final[str] = "#fefefe"
IE_ADDED_CELL_BG_RGB: Final[Dict[str, float]] = {
    "red": 254.0 / 255.0,
    "green": 254.0 / 255.0,
    "blue": 254.0 / 255.0,
}


def build_ie_added_fill_requests(
    sheet_id: int,
    row_number: int,
    col_indices: Iterable[int],
) -> List[Dict[str, Any]]:
    """Build Sheets repeatCell requests marking IE-added data points with #fefefe."""
    r_idx = int(row_number) - 1
    if r_idx < 2:
        return []
    return [
        {
            "repeatCell": {
                "range": {
                    "sheetId": int(sheet_id),
                    "startRowIndex": r_idx,
                    "endRowIndex": r_idx + 1,
                    "startColumnIndex": int(col_idx),
                    "endColumnIndex": int(col_idx) + 1,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": dict(IE_ADDED_CELL_BG_RGB),
                    }
                },
                "fields": "userEnteredFormat.backgroundColor",
            }
        }
        for col_idx in sorted(set(int(c) for c in col_indices if int(c) >= 0))
    ]


def build_ie_funnel_comments_col_requests(
    sheet_id: int,
    row_count: int,
    col_idx: int,
    source_header_col_idx: int,
) -> List[Dict[str, Any]]:
    """Build Sheets API requests to format manager-only Funnel / Comments column at `col_idx`."""
    end_row = max(int(row_count or 0), 3)
    sid = int(sheet_id)
    c_idx = int(col_idx)
    src_idx = int(source_header_col_idx)
    border = {"style": "SOLID_MEDIUM", "colorStyle": {"rgbColor": {"red": 0.0, "green": 0.0, "blue": 0.0}}}
    return [
        {
            "copyPaste": {
                "source": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": src_idx, "endColumnIndex": src_idx + 1},
                "destination": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": c_idx, "endColumnIndex": c_idx + 1},
                "pasteType": "PASTE_FORMAT",
            }
        },
        {
            "updateCells": {
                "rows": [
                    {"values": [{"userEnteredValue": {"stringValue": "Funnel"}}]},
                    {"values": [{"userEnteredValue": {"stringValue": "Comments"}}]},
                ],
                "start": {"sheetId": sid, "rowIndex": 0, "columnIndex": c_idx},
                "fields": "userEnteredValue",
            }
        },
        {
            "repeatCell": {
                "range": {"sheetId": sid, "startRowIndex": 2, "endRowIndex": end_row, "startColumnIndex": c_idx, "endColumnIndex": c_idx + 1},
                "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "BOTTOM", "textFormat": {"fontFamily": "Arial"}}},
                "fields": "userEnteredFormat(wrapStrategy,verticalAlignment,textFormat)",
            }
        },
        {
            "updateBorders": {
                "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": end_row, "startColumnIndex": c_idx, "endColumnIndex": c_idx + 1},
                "left": dict(border),
                "right": dict(border),
            }
        },
        {
            "updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c_idx, "endIndex": c_idx + 1},
                "properties": {"pixelSize": 220},
                "fields": "pixelSize",
            }
        },
    ]


async def append_rows_anchored(
    ws: Any,
    rows: List[List[Any]],
    *,
    table_range: str,
    value_input_option: str = "USER_ENTERED",
) -> Any:
    """Append rows anchored to an explicit Col-A table_range (when supported) so stray cells cannot shift columns."""
    kwargs: Dict[str, Any] = {"value_input_option": value_input_option}
    try:
        sig = inspect.signature(ws.append_rows)
        if "table_range" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            kwargs["table_range"] = table_range
    except (ValueError, TypeError):
        pass
    return await ws.append_rows(rows, **kwargs)



