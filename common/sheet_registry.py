"""
Canonical Google Sheets & tab reference registry sourced exclusively from `.env`.

Every spreadsheet in the fleet is defined once in `.env` under one canonical
environment variable name and looked up from here without duplicate aliases or
hardcoded spreadsheet IDs anywhere in Python modules.
"""

import os
from pathlib import Path
from typing import Dict

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - optional fallback if dotenv unavailable
    load_dotenv = None

_ROOT_DIR = Path(__file__).resolve().parent.parent
_ENV_LOADED = False

CANONICAL_MAIN_SHEET_KEYS: Dict[int, str] = {
    1: "SHEET1_ID",
    2: "SHEET2_ID",
    3: "SHEET3_ID",
    4: "SHEET4_ID",
}


def ensure_env_loaded() -> None:
    """Load root `.env` once with `override=False` so runtime env vars always take precedence."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    if load_dotenv is not None:
        env_path = _ROOT_DIR / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)
    _ENV_LOADED = True


def get_sheet_str(env_key: str, default: str = "") -> str:
    """Read a trimmed string value from `.env`/environment by canonical key."""
    ensure_env_loaded()
    val = os.getenv(env_key)
    if val is None:
        return default
    cleaned = val.strip()
    return cleaned or default


def get_sheet_id(env_key: str) -> str:
    """Read a canonical Google Spreadsheet ID purely from `.env`/environment."""
    return get_sheet_str(env_key, "")


def get_sheet_int(env_key: str, default: int = 0) -> int:
    """Read an integer GID/port value from `.env`/environment with safe fallback."""
    raw = get_sheet_str(env_key, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def get_main_sheet_id(sheet_num: int) -> str:
    """Return `SHEET{1..4}_ID` from environment."""
    key = CANONICAL_MAIN_SHEET_KEYS.get(int(sheet_num), f"SHEET{int(sheet_num)}_ID")
    return get_sheet_id(key)


def get_main_sheet_ids() -> Dict[int, str]:
    """Return `{1: SHEET1_ID, ..., 4: SHEET4_ID}` filtered to non-empty IDs."""
    return {num: sid for num in (1, 2, 3, 4) if (sid := get_main_sheet_id(num))}


def get_config_sheet_id() -> str:
    """Return canonical `CONFIG_SHEET_ID` from `.env`/environment."""
    return get_sheet_id("CONFIG_SHEET_ID")
