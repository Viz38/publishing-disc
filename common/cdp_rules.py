"""Single source of truth for the CDP publish gate.

Rule: valid Company Name AND at least one of (Logo, FY, Address, LinkedIn).
"""
import re
from typing import Any, Dict, List

INVALID_CDP_VALUES = {"", "-", "NOT FOUND", "MISMATCH", "NO_DATA", "PARKED_LLM", "N/A", "NONE", "NULL"}
SKIP_INSUFFICIENT_CDP = "Skipped (Insufficient CDP)"
SKIP_LABELS_UPPER = {"SKIPPED (NO COMPANY NAME)", SKIP_INSUFFICIENT_CDP.upper()}

_YEAR_RE = re.compile(r"(18|19|20)\d{2}")


def _s(val: Any) -> str:
    return str(val or "").strip()


def is_valid_company_name(val: Any) -> bool:
    return _s(val).upper() not in INVALID_CDP_VALUES


def is_valid_logo(val: Any) -> bool:
    s = _s(val)
    return s.upper() not in INVALID_CDP_VALUES and s.lower().startswith(("http://", "https://"))


def is_valid_fy(val: Any) -> bool:
    return bool(_YEAR_RE.fullmatch(_s(val)))


def is_valid_address(val: Any) -> bool:
    s = _s(val)
    return s.upper() not in INVALID_CDP_VALUES and len(s) >= 3


def is_valid_linkedin(val: Any) -> bool:
    s = _s(val)
    return s.upper() not in INVALID_CDP_VALUES and "linkedin.com/" in s.lower()


def missing_publish_cdp(cdp: Dict[str, Any]) -> List[str]:
    """Returns human-readable missing requirements ([] when publishable)."""
    cdp = cdp if isinstance(cdp, dict) else {}
    missing: List[str] = []
    if not is_valid_company_name(cdp.get("company_name")):
        missing.append("Company Name")
    if not (
        is_valid_logo(cdp.get("logo"))
        or is_valid_fy(cdp.get("fy"))
        or is_valid_address(cdp.get("address"))
        or is_valid_linkedin(cdp.get("linkedin"))
    ):
        missing.append("any one of Logo/FY/Address/LinkedIn")
    return missing


def has_min_publish_cdp(cdp: Dict[str, Any]) -> bool:
    return not missing_publish_cdp(cdp)
