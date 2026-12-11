"""
Company Data Points (Col AB..AI) extractor for OR Engine.
Replicates cpt_pipeline_new lookup & extraction flow:
1. Local SQLite lookup (smcp_lookup.sqlite3)
2. Local JSON caches (ce_cache.json, rw_cache.json, logo_picks.json)
3. CompanyEnrich API (COMPANYENRICH_API_KEY)
4. LLM fallback (NIM / Gemini / Groq / OpenRouter) on scraped website text
"""

import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent
SMCP_DB_PATH = ROOT_DIR / "smcp_lookup.sqlite3"
CE_CACHE_PATH = ROOT_DIR / "ce_cache.json"
LOGO_PICKS_PATH = ROOT_DIR / "logo_picks.json"

CDP_KEYS = (
    "company_name",
    "fy",
    "logo",
    "address",
    "linkedin",
    "social_media",
    "email",
    "phone",
)

_CE_CACHE: Optional[Dict[str, Any]] = None
_LOGO_PICKS: Optional[Dict[str, Any]] = None


def _load_json_cache(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception as e:
        logger.debug(f"Could not load {path.name}: {e}")
        return {}


def _get_ce_cache() -> Dict[str, Any]:
    global _CE_CACHE
    if _CE_CACHE is None:
        _CE_CACHE = _load_json_cache(CE_CACHE_PATH)
    return _CE_CACHE


def _get_logo_picks() -> Dict[str, Any]:
    global _LOGO_PICKS
    if _LOGO_PICKS is None:
        _LOGO_PICKS = _load_json_cache(LOGO_PICKS_PATH)
    return _LOGO_PICKS


def _norm_domain(domain: str) -> str:
    d = (domain or "").strip().lower()
    d = d.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0]
    return d[4:] if d.startswith("www.") else d


def _lookup_smcp_sqlite(domain: str) -> Dict[str, str]:
    """Best-effort lookup in smcp_lookup.sqlite3 if present."""
    if not SMCP_DB_PATH.exists():
        return {}
    dom = _norm_domain(domain)
    if not dom:
        return {}
    try:
        conn = sqlite3.connect(f"file:{SMCP_DB_PATH}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 5")
        tables = [r[0] for r in cur.fetchall()]
        for tbl in tables:
            try:
                cur.execute(f"SELECT * FROM \"{tbl}\" WHERE domain = ? LIMIT 1", (dom,))
                row = cur.fetchone()
                if row:
                    d = dict(row)
                    return {
                        "company_name": str(d.get("company_name") or d.get("name") or ""),
                        "fy": str(d.get("fy") or d.get("founded_year") or ""),
                        "logo": str(d.get("logo") or d.get("logo_url") or ""),
                        "address": str(d.get("address") or d.get("location") or ""),
                        "linkedin": str(d.get("linkedin") or d.get("linkedin_url") or ""),
                        "social_media": str(d.get("social_media") or ""),
                        "email": str(d.get("email") or ""),
                        "phone": str(d.get("phone") or ""),
                    }
            except Exception:
                continue
        conn.close()
    except Exception as e:
        logger.debug(f"smcp_lookup.sqlite3 lookup skipped for {dom}: {e}")
    return {}


async def _lookup_companyenrich(session: Any, domain: str) -> Dict[str, str]:
    """Query CompanyEnrich API if COMPANYENRICH_API_KEY is configured."""
    api_key = os.getenv("COMPANYENRICH_API_KEY", "").strip()
    if not api_key or session is None:
        return {}
    dom = _norm_domain(domain)
    try:
        url = f"https://api.companyenrich.com/companies/enrich?domain={dom}"
        headers = {"Authorization": f"Bearer {api_key}"}
        async with session.get(url, headers=headers, timeout=10) as resp:
            if resp.status != 200:
                return {}
            data = await resp.json()
            if not isinstance(data, dict):
                return {}
            socials = data.get("socials") or {}
            loc = data.get("location") or {}
            addr = ", ".join(p for p in [loc.get("city"), loc.get("state"), loc.get("country")] if p)
            return {
                "company_name": str(data.get("name") or ""),
                "fy": str(data.get("foundedYear") or ""),
                "logo": str(data.get("logoUrl") or ""),
                "address": addr,
                "linkedin": str(socials.get("linkedin_url") or ""),
                "social_media": ", ".join(
                    str(v) for k, v in socials.items() if k != "linkedin_url" and v
                ) if isinstance(socials, dict) else "",
                "email": "",
                "phone": "",
            }
    except Exception as e:
        logger.debug(f"CompanyEnrich lookup failed for {dom}: {e}")
        return {}


_NVIDIA_KEY_IDX = 0


def _get_dedicated_nvidia_keys() -> list[str]:
    """Return dedicated NVIDIA_KEY_1..N keys reserved for Company Data Points only."""
    keys = []
    for k, v in sorted(os.environ.items()):
        if re.fullmatch(r"NVIDIA_KEY_\d+", k) and v.strip():
            keys.append(v.strip())
    return keys


async def _call_dedicated_nvidia_nim(session: Any, prompt: str, max_tokens: int = 512) -> str:
    """Call NVIDIA NIM using the dedicated NVIDIA_KEY_* pool (never touches NIM_API_KEY_*)."""
    global _NVIDIA_KEY_IDX
    keys = _get_dedicated_nvidia_keys()
    if not keys or session is None:
        return ""
    key = keys[_NVIDIA_KEY_IDX % len(keys)]
    _NVIDIA_KEY_IDX += 1
    url = "https://integrate.api.nvidia.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload = {
        "model": os.getenv("CPT_NIM_MODEL", "meta/llama-3.3-70b-instruct"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0,
        "max_tokens": max_tokens,
    }
    try:
        async with session.post(url, headers=headers, json=payload, timeout=20) as resp:
            if resp.status != 200:
                return ""
            data = await resp.json()
            return str(data["choices"][0]["message"]["content"] or "")
    except Exception as e:
        logger.debug(f"Dedicated NVIDIA_KEY_* NIM call failed: {e}")
        return ""


async def extract_company_data_points(
    session: Any,
    domain: str,
    scraped_text: str = "",
    nim_caller: Any = None,
) -> Dict[str, str]:
    """
    Populate Company Data Points (AB..AI) using:
    1. smcp_lookup.sqlite3 + ce_cache.json + logo_picks.json
    2. CompanyEnrich API (for missing fields)
    3. LLM fallback (via nim_caller) on scraped_text for any remaining fields
    """
    result: Dict[str, str] = {k: "" for k in CDP_KEYS}
    dom = _norm_domain(domain)
    if not dom:
        return result

    # 1. Local SQLite & JSON caches
    for src in (_lookup_smcp_sqlite(dom),):
        for k in CDP_KEYS:
            if not result[k] and src.get(k):
                result[k] = str(src[k]).strip()

    ce_entry = _get_ce_cache().get(dom)
    if isinstance(ce_entry, dict):
        for k in CDP_KEYS:
            if not result[k] and ce_entry.get(k):
                result[k] = str(ce_entry[k]).strip()

    logo_entry = _get_logo_picks().get(dom)
    if not result["logo"] and isinstance(logo_entry, str) and logo_entry.strip():
        result["logo"] = logo_entry.strip()

    # 2. CompanyEnrich API if key fields still missing
    if not result["company_name"] or not result["linkedin"] or not result["fy"]:
        ce_live = await _lookup_companyenrich(session, dom)
        for k in CDP_KEYS:
            if not result[k] and ce_live.get(k):
                result[k] = str(ce_live[k]).strip()

    # 3. LLM fallback on scraped website text using dedicated NVIDIA_KEY_* pool
    missing = [k for k in CDP_KEYS if not result[k]]
    caller = nim_caller or _call_dedicated_nvidia_nim
    if missing and scraped_text and len(scraped_text.strip()) >= 50:
        prompt = (
            f"Extract company data points for {dom} from the website text below. "
            f"Return ONLY valid JSON with keys: {', '.join(missing)}. "
            "Use empty string '' if not found.\n\n"
            f"Website text:\n{scraped_text[:6000]}"
        )
        try:
            raw = await caller(session, prompt, max_tokens=512)
            if raw:
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    parsed = json.loads(m.group(0))
                    for k in missing:
                        val = parsed.get(k, "")
                        if val and not result[k]:
                            result[k] = str(val).strip()
        except Exception as e:
            logger.debug(f"LLM CDP fallback failed for {dom}: {e}")

    return result
