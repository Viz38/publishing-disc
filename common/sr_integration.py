"""
SR Engine Integration Module for Operations Branch (55-Column Schema: Cols A-BC).

Ports Short Description (SD) & Long Description (LD) generation, parsing,
Tracxn profile description/hashtag syncing, and Operations CPT eligibility
from publishing-sr into Discovery Engine while using Main Fleet Gemini models.
"""

import logging
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("SRIntegration")

from common.schema_constants import (
    OP_IDX_ADDRESS,
    OP_IDX_CDP_SHEET,
    OP_IDX_CF_IF_STATUS,
    OP_IDX_CF_IF_TIME,
    OP_IDX_COMPANY_NAME,
    OP_IDX_CONTACT_DETAILS,
    OP_IDX_CURATION_SHEET,
    OP_IDX_CURATION_TYPE,
    OP_IDX_DOMAIN,
    OP_IDX_ELIGIBLE_CPT,
    OP_IDX_EMAIL,
    OP_IDX_ERROR_CODE,
    OP_IDX_ERROR_REASON,
    OP_IDX_FEED_ID,
    OP_IDX_FEED_NAME,
    OP_IDX_FEED_NUM,
    OP_IDX_FEED_VERIFICATION,
    OP_IDX_FY,
    OP_IDX_HASHTAG_INPUT,
    OP_IDX_HASHTAGS_ADDED,
    OP_IDX_IF_ID,
    OP_IDX_IF_NAME,
    OP_IDX_IF_NUM,
    OP_IDX_IF_PF_STATUS,
    OP_IDX_IF_PF_TIME,
    OP_IDX_LD,
    OP_IDX_LINKEDIN,
    OP_IDX_LOGO,
    OP_IDX_MANUAL_REASON,
    OP_IDX_MANUAL_TEAM,
    OP_IDX_MANUAL_WORK,
    OP_IDX_PHONE,
    OP_IDX_PLATFORM_LINK,
    OP_IDX_PROFILE_ID,
    OP_IDX_PUB_FUNNEL_ID,
    OP_IDX_PUB_FUNNEL_NAME,
    OP_IDX_PUBLISHED_STATUS,
    OP_IDX_RAW_DATA,
    OP_IDX_SD,
    OP_IDX_SOCIAL_MEDIA,
    OP_IDX_SOURCE,
    OP_IDX_SS_HANDOFF,
    OP_IDX_TC_FINAL_URL,
    OP_IDX_TC_HTTP_STATUS,
    OP_IDX_TC_JOB_ID,
    OP_IDX_TC_S3_HTML,
    OP_IDX_TC_S3_MARKDOWN,
    OP_IDX_TC_SIGNALS,
    OP_IDX_TC_STATUS,
    OP_IDX_TDP_ID,
    OP_SCHEMA_COL_COUNT,
)

# Legacy alias names retained for backward compatibility with older tests/callers
OP_IDX_NIM_STATUS = OP_IDX_SD
OP_IDX_NIM_SUMMARY = OP_IDX_LD
OP_IDX_SUMMARY_INPUT = OP_IDX_LD
OP_IDX_IF_NAME_2 = OP_IDX_IF_NAME
OP_IDX_IF_VALIDATION = OP_IDX_FEED_VERIFICATION
OP_IDX_FUNNEL_RECHECK = OP_IDX_FEED_VERIFICATION
OP_IDX_IE_ASSIGNED = OP_IDX_CURATION_SHEET
OP_IDX_MANUAL_STATUS = OP_IDX_MANUAL_WORK

from common.sheet_registry import get_sheet_id

CONFIG_SHEET_ID = get_sheet_id("CONFIG_SHEET_ID")

_FALLBACK_SD_LD_PROMPT = (
    "You are a professional company profile writer for a business intelligence database.\n"
    "Using ONLY the provided Company Description / Website Extraction, generate:\n"
    "Short Description: <concise 8-12 word one-line summary of what the company does, no trailing period>\n"
    "Long Description: <clear 2-4 sentence factual paragraph describing the company's products, services, and target market>\n\n"
    "If the provided text lacks enough information, output strictly: Content insufficient for generating SD or LD.\n\n"
    "Input:\nXX"
)

_CACHED_SD_LD_PROMPT: Optional[str] = None
_CACHED_CONSOLIDATED_PROMPTS: Optional[Dict[str, Any]] = None

INVALID_SR_VALUES = {
    "",
    "NO_DATA",
    "PARKED_LLM",
    "FAILED",
    "NONE",
    "NULL",
    "SUCCESS",
    "N/A",
    "CONTENT INSUFFICIENT",
    "INSUFFICIENT CONTENT",
    "CONTENT INSUFFICIENT FOR GENERATING SD OR LD",
}

_ABSTENTION_PHRASES = (
    "content insufficient for generating sd or ld",
    "content insufficient",
    "insufficient content",
    "insufficient information",
    "this website is under construction",
    "website is under construction",
    "site is under construction",
    "page is under construction",
)

_REFUSAL_SIGNALS = (
    "i cannot",
    "not available",
    "no information",
    "insufficient data",
    "cannot provide",
    "don't have access",
    "does not contain",
)

_MAX_VALID_SD_WORDS = 20


def _contains_abstention(text: Any) -> bool:
    low = str(text or "").strip().lower()
    return any(p in low for p in _ABSTENTION_PHRASES)


def prep_summary_input(domain: str, nim_summary: str) -> str:
    """Builds Col AK (Industry Prediction Summary Input) from Col AJ (NIM Summary) without duplicating prefixes."""
    summary_clean = str(nim_summary or "").strip()
    if not summary_clean:
        return ""
    summary_clean = re.sub(
        r"^(?:Domain URL\s*:[^\n]*\n+Company Description\s*:\s*\n*)+",
        "",
        summary_clean,
        flags=re.IGNORECASE,
    ).strip()
    dom_clean = str(domain or "").strip()
    if dom_clean:
        return f"Domain URL : {dom_clean}\n\nCompany Description: \n{summary_clean}"
    return summary_clean


def extract_descriptions(text: str) -> Tuple[str, str]:
    """
    Parses Short Description (SD) and Long Description (LD) from Gemini output.
    Ported from publishing-sr/sr_common/utils.py.
    """
    if not text or len(text) < 10:
        return "", ""

    json_sd = re.search(
        r'["\']\*?\*?(?:Short Description|SD)\*?\*?["\']:\s*["\'](.*?)["\']',
        text,
        re.IGNORECASE | re.DOTALL,
    )
    json_ld = re.search(
        r'["\']\*?\*?(?:Long Description|LD)\*?\*?["\']:\s*["\'](.*?)["\']',
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if json_sd and json_ld:
        sd, ld = json_sd.group(1).strip(), json_ld.group(1).strip()
    else:
        sd_matches = re.findall(
            r'\*?\*?(?:Short Description|SD)\*?\*?:\*?\*?\s*(.*?)(?=\n\*?\*?(?:Long Description|LD)\*?\*?:|\n\n|\Z)',
            text,
            re.IGNORECASE | re.DOTALL,
        )
        ld_matches = re.findall(
            r'\*?\*?(?:Long Description|LD)\*?\*?:\*?\*?\s*(.*?)(?=\n\*?\*?(?:Short Description|SD)\*?\*?:|\Z)',
            text,
            re.IGNORECASE | re.DOTALL,
        )

        valid_sds = [
            s.strip()
            for s in sd_matches
            if s.strip()
            and not (
                s.strip().startswith(("<", "["))
                or any(
                    ph in s.lower()
                    for ph in (
                        "[your",
                        "<exactly",
                        "<10-word",
                        "do not end with a period",
                        "high-performance vl3",
                        "example output",
                    )
                )
            )
        ]
        valid_lds = [
            l.strip()
            for l in ld_matches
            if l.strip()
            and not (
                l.strip().startswith(("<", "["))
                or any(
                    ph in l.lower()
                    for ph in (
                        "[the exact same",
                        "<maximum",
                        "<same",
                        "word for word",
                        "high-performance vl3",
                        "example output",
                    )
                )
            )
        ]

        sd = valid_sds[-1] if valid_sds else ""
        ld = valid_lds[-1] if valid_lds else ""

    sd = " ".join(sd.split()).rstrip(".")
    ld = " ".join(ld.split())

    # Check abstentions/refusals BEFORE returning (sd, ld) so echoed lines like
    # "SD: Content insufficient for generating SD or LD" map to NO_DATA instead of saved text.
    if _contains_abstention(sd) or _contains_abstention(ld):
        return "NO_DATA", "NO_DATA"

    if sd and ld:
        return sd, ld

    text_lower = text.strip().lower()
    if _contains_abstention(text_lower[-500:]):
        return "NO_DATA", "NO_DATA"

    if any(sig in text_lower[-300:] for sig in _REFUSAL_SIGNALS):
        return "NO_DATA", "NO_DATA"

    if "parked" in text_lower[-500:] and any(
        w in text_lower[-500:] for w in ("domain", "site", "page")
    ):
        return "PARKED_LLM", "PARKED_LLM"

    return sd, ld


_SD_LD_LABEL_PREFIX_RE = re.compile(
    r"^(?:\*{1,2}|_{1,2})?\s*(?:Short\s+Description|Long\s+Description|SD|LD)\s*(?:\*{1,2}|_{1,2})?\s*:\s*(?:\*{1,2}|_{1,2})?\s*",
    flags=re.IGNORECASE,
)


def _clean_strict_desc_text(text: Any) -> str:
    """Strips Domain URL prefixes, accidental SD:/LD: labels, markdown wrappers, and outer quotes."""
    s = strip_domain_url_prefix(text)
    if not s:
        return ""
    # Iteratively strip leading markdown/label prefixes & surrounding quotes
    for _ in range(3):
        prev = s
        s = _SD_LD_LABEL_PREFIX_RE.sub("", s).strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'", "`"):
            s = s[1:-1].strip()
        s = re.sub(r"^\*{1,2}(.*?)\*{1,2}$", r"\1", s).strip()
        if s == prev:
            break
    return " ".join(s.split())


def is_valid_sd_ld(sd: Any, ld: Any) -> bool:
    """
    Returns True strictly if both SD and LD are non-empty, not refusal/abstention tokens,
    not run-on SDs (>20 words), and distinct (SD is NOT a duplicate copy of the full LD).
    """
    sd_s = _clean_strict_desc_text(sd).rstrip(".").strip()
    ld_s = _clean_strict_desc_text(ld).strip()
    if not sd_s or not ld_s:
        return False
    if sd_s.upper() in INVALID_SR_VALUES or ld_s.upper() in INVALID_SR_VALUES:
        return False
    if _contains_abstention(sd_s) or _contains_abstention(ld_s):
        return False
    if len(sd_s.split()) > _MAX_VALID_SD_WORDS:
        return False
    if sd_s.lower() == ld_s.rstrip(".").strip().lower():
        return False
    if len(ld_s) <= len(sd_s):
        return False
    return True


def validate_sd_ld_format(
    sd: Any,
    ld: Any,
    min_sd_words: int = 10,
    max_sd_words: int = 10,
    min_ld_words: int = 35,
    max_ld_words: int = 200,
) -> Tuple[bool, str]:
    """
    Strictly validates an (SD, LD) pair against the official SD/LD prompt contract:
      - Passes is_valid_sd_ld(sd, ld)
      - SD word count within [min_sd_words, max_sd_words] (default exactly 10)
      - SD does not end with a period
      - LD word count within [min_ld_words, max_ld_words]
      - LD ends with a period and starts with SD (case-insensitive)
      - No leftover markdown emphasis/code fences or launching-soon stubs
    Returns (is_ok, reason).
    """
    raw_sd = str(sd or "").strip()
    sd_s = _clean_strict_desc_text(sd).rstrip(".").strip()
    ld_s = _clean_strict_desc_text(ld).strip()
    if not is_valid_sd_ld(sd_s, ld_s):
        return False, "Invalid or empty SD/LD content"
    if raw_sd.endswith("."):
        return False, "SD must not end with a period"
    sd_wc = len(sd_s.split())
    if not (min_sd_words <= sd_wc <= max_sd_words):
        return False, f"SD word count {sd_wc} outside [{min_sd_words}, {max_sd_words}]"
    ld_wc = len(ld_s.split())
    if not (min_ld_words <= ld_wc <= max_ld_words):
        return False, f"LD word count {ld_wc} outside [{min_ld_words}, {max_ld_words}]"
    if not ld_s.endswith("."):
        return False, "LD must end with a period"
    if not ld_s.lower().startswith(sd_s.lower()):
        return False, "LD must start with exact SD text"
    if "**" in ld_s or "```" in ld_s or "**" in sd_s or "```" in sd_s:
        return False, "SD/LD contains disallowed markdown formatting"
    ld_low = ld_s.lower()
    if "launching soon" in ld_low or "coming soon" in ld_low:
        return False, "LD contains placeholder launching/coming soon text"
    return True, ""


_DOMAIN_PREFIX_RE = re.compile(
    r"^(?:Domain URL\s*:[^\n]*\n+Company Description\s*:\s*\n*)+",
    flags=re.IGNORECASE,
)

# Common abbreviations that end in a period and must NOT split Sentence 1 of LD
_NON_SENTENCE_END_RE = re.compile(
    r"(?:"
    r"\b(?:U\.S|U\.K|U\.A\.E|E\.U|A\.I|B\.V|S\.A|S\.L|S\.R\.L|P\.C|L\.L\.C|Inc|Ltd|Co|Corp|Dr|Mr|Mrs|Ms|St|Jr|Sr|Prof|No|vs|etc|e\.g|i\.e|Fig|Approx|Est)"
    r"|\b[A-Z]"
    r"|\d"
    r")$",
    flags=re.IGNORECASE,
)


def strip_domain_url_prefix(text: Any) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    return _DOMAIN_PREFIX_RE.sub("", s).strip()


def extract_sd_from_ld(ld: Any) -> str:
    """
    Deterministically extracts the Short Description (Sentence 1, without trailing period)
    from a Long Description (LD) per the official SD/LD prompt contract:
      LD = '<Exact 10-word SD>. <Sentence 2>. <Sentence 3>...'
    Preserves abbreviations (U.S., Inc., A.I., e.g.) and decimals (3.5) inside Sentence 1.
    """
    clean = _clean_strict_desc_text(ld)
    if not clean or clean.upper() in INVALID_SR_VALUES:
        return ""
    clean = " ".join(clean.split())

    for m in re.finditer(r"\.(?:\s+|$)", clean):
        idx = m.start()
        prefix = clean[:idx]
        # Skip abbreviations, initials, or decimals like "3.5" / "U.S." / "Inc."
        if idx + 1 < len(clean) and clean[idx + 1].isdigit():
            continue
        if _NON_SENTENCE_END_RE.search(prefix):
            continue
        candidate = prefix.strip().rstrip(".")
        if len(candidate) >= 15:
            return candidate

    return clean.rstrip(".").strip()


def sanitize_sd_ld_pair(sd: Any, ld: Any) -> Tuple[str, str]:
    """
    Strictly normalizes an (SD, LD) pair for sheet & Tracxn publishing, stripping
    accidental markdown/labels/quotes and healing duplicate states where:
      - Phase 2 off-by-1 wrote full LD into SD and left LD empty, OR
      - Both SD and LD hold identical multi-sentence LD paragraphs.
    """
    sd_s = _clean_strict_desc_text(sd)
    ld_s = _clean_strict_desc_text(ld)

    if sd_s.upper() in INVALID_SR_VALUES:
        sd_s = sd_s if sd_s.upper() in ("NO_DATA", "PARKED_LLM") else ""
    if ld_s.upper() in INVALID_SR_VALUES:
        ld_s = ld_s if ld_s.upper() in ("NO_DATA", "PARKED_LLM") else ""

    if sd_s in ("NO_DATA", "PARKED_LLM") or ld_s in ("NO_DATA", "PARKED_LLM"):
        return sd_s, ld_s

    # Case 1: LD is missing, but SD actually contains a multi-sentence LD paragraph
    if sd_s and not ld_s:
        extracted = extract_sd_from_ld(sd_s)
        if extracted and len(sd_s) > len(extracted) + 15:
            return extracted, sd_s
        return sd_s.rstrip(".").strip(), ld_s

    # Case 2: SD is missing, but LD is present
    if ld_s and not sd_s:
        return extract_sd_from_ld(ld_s), ld_s

    # Case 3: Both present, check if SD is accidentally the full LD (exact match or multi-sentence)
    if sd_s and ld_s:
        extracted = extract_sd_from_ld(ld_s)
        sd_norm = " ".join(sd_s.split()).rstrip(".")
        ld_norm = " ".join(ld_s.split()).rstrip(".")
        if extracted and (
            sd_norm == ld_norm
            or (len(sd_norm) > len(extracted) + 15 and sd_norm.startswith(extracted))
        ):
            return extracted, ld_s
        return sd_norm, ld_s

    return sd_s, ld_s


def parse_consolidated_prompts(
    discovery_rows: Sequence[Sequence[Any]],
    sr_rows: Sequence[Sequence[Any]],
) -> Dict[str, Any]:
    """Parses 'Discovery - Prompts' and 'SR - Prompts' tab rows into a structured dict."""
    result: Dict[str, Any] = {
        "discovery": {
            "summarization": "",
            "industry_prediction": "",
            "if_validation": "",
            "feed_by_industry": {},
        },
        "sr": {},
    }
    for r in discovery_rows[1:] if discovery_rows else []:
        if len(r) < 4:
            continue
        step = str(r[1] or "").strip().lower()
        industry = str(r[2] or "").strip()
        prompt = str(r[3] or "").strip()
        if not prompt:
            continue
        if step == "summarization":
            result["discovery"]["summarization"] = prompt
        elif step in ("sd/ld", "gemini prompt sd ld"):
            result["sr"]["sd_ld"] = prompt
            result["sr"]["SD/LD"] = prompt
        elif step == "industry prediction":
            result["discovery"]["industry_prediction"] = prompt
        elif step == "if validation":
            result["discovery"]["if_validation"] = prompt
        elif step == "feed prediction" and industry:
            result["discovery"]["feed_by_industry"][industry] = prompt

    for r in sr_rows[1:] if sr_rows else []:
        if len(r) < 3:
            continue
        step = str(r[1] or "").strip()
        prompt = str(r[2] or "").strip()
        if step.lower() == "gemini prompt sd ld" and prompt and not result["sr"].get("sd_ld"):
            result["sr"][step] = prompt
            result["sr"]["sd_ld"] = prompt

    return result


_CONSOLIDATED_PROMPTS_LOCK = threading.Lock()
_CONSOLIDATED_PROMPTS_FAIL_TS: float = 0.0
_CONSOLIDATED_PROMPTS_FAIL_TTL: float = 60.0


def load_consolidated_prompts(gc: Any = None, sheet_id: Optional[str] = None) -> Dict[str, Any]:
    """Loads and caches Discovery & SR prompts from the consolidated prompt repository (with cold-start lock & 60s negative TTL)."""
    global _CACHED_CONSOLIDATED_PROMPTS, _CACHED_SD_LD_PROMPT, _CONSOLIDATED_PROMPTS_FAIL_TS
    if _CACHED_CONSOLIDATED_PROMPTS is not None:
        return _CACHED_CONSOLIDATED_PROMPTS

    sid = (sheet_id or get_sheet_id("CONFIG_SHEET_ID") or CONFIG_SHEET_ID).strip()
    if gc is None or not sid:
        return {"discovery": {"summarization": "", "industry_prediction": "", "if_validation": "", "feed_by_industry": {}}, "sr": {}}

    with _CONSOLIDATED_PROMPTS_LOCK:
        if _CACHED_CONSOLIDATED_PROMPTS is not None:
            return _CACHED_CONSOLIDATED_PROMPTS
        if _CONSOLIDATED_PROMPTS_FAIL_TS > 0 and (time.monotonic() - _CONSOLIDATED_PROMPTS_FAIL_TS) < _CONSOLIDATED_PROMPTS_FAIL_TTL:
            return {"discovery": {"summarization": "", "industry_prediction": "", "if_validation": "", "feed_by_industry": {}}, "sr": {}}
        try:
            sh = gc.open_by_key(sid)
            disc_rows = sh.worksheet("Discovery - Prompts").get_all_values()
            sr_rows = sh.worksheet("SR - Prompts").get_all_values()
            parsed = parse_consolidated_prompts(disc_rows, sr_rows)
            _CACHED_CONSOLIDATED_PROMPTS = parsed
            _CONSOLIDATED_PROMPTS_FAIL_TS = 0.0
            if parsed["sr"].get("sd_ld"):
                _CACHED_SD_LD_PROMPT = parsed["sr"]["sd_ld"]
            return parsed
        except Exception as e:
            _CONSOLIDATED_PROMPTS_FAIL_TS = time.monotonic()
            logger.warning(f"Could not load consolidated prompts from {sid}: {e}")
            return {"discovery": {"summarization": "", "industry_prediction": "", "if_validation": "", "feed_by_industry": {}}, "sr": {}}


def load_sr_sd_ld_prompt(gc: Any = None, prompts_sheet_id: Optional[str] = None) -> str:
    """Loads SR SD/LD prompt from consolidated 'SR - Prompts' ('Gemini Prompt SD LD') and caches it."""
    global _CACHED_SD_LD_PROMPT
    if _CACHED_SD_LD_PROMPT:
        return _CACHED_SD_LD_PROMPT

    if gc is not None:
        data = load_consolidated_prompts(gc, sheet_id=prompts_sheet_id)
        sd_ld = data.get("sr", {}).get("sd_ld", "")
        if sd_ld:
            _CACHED_SD_LD_PROMPT = sd_ld
            return _CACHED_SD_LD_PROMPT

    return _FALLBACK_SD_LD_PROMPT


async def generate_sr_sd_ld_async(
    domain: str,
    col_ak_input: str,
    gemini_fn: Callable[..., Any],
    gemini_token: str = "",
    prompt_template: Optional[str] = None,
    session: Any = None,
) -> Tuple[str, str]:
    """
    Generates SR Short Description (SD) and Long Description (LD) using Col AK
    (`Industry Prediction Summary Input`) and Main Fleet Gemini API.
    """
    from common.local_cache import is_nim_drain_cutoff_window, is_5am_ist_cutoff
    if is_nim_drain_cutoff_window() or is_5am_ist_cutoff():
        return "", ""
    content = str(col_ak_input or "").strip()
    if not content:
        return "", ""

    tpl = prompt_template or _CACHED_SD_LD_PROMPT or _FALLBACK_SD_LD_PROMPT
    if "XX" in tpl:
        prompt_msg = tpl.replace("XX", content)
    else:
        prompt_msg = f"{tpl}\n\n{content}"

    try:
        res = await gemini_fn(prompt_msg, gemini_token, session=session)
        raw_text = res.get("output", "") if isinstance(res, dict) else str(res or "")
        return extract_descriptions(raw_text)
    except Exception as e:
        logger.error(f"SR SD/LD Gemini generation failed for {domain}: {e}")
        return "", ""


def merge_sr_and_discovery_hashtags(
    existing_hashtags: Sequence[str],
    sd: str,
    ld: str,
    cf_if_status: str,
    if_pf_status: str,
    tag_status_if: str = "",
    tag_status_pf: str = "",
    tag_status_discovery: str = "",
    is_low_webscrap: bool = False,
    is_incorrect_pred: bool = False,
) -> List[str]:
    """
    Combines SR and Discovery hashtags into a deduplicated ordered list for Col BB.
    Applies all existing Discovery hashtag conditions plus SR SD/LD tags.
    """
    seen = set()
    merged: List[str] = []

    def _add(tag: str) -> None:
        t = str(tag or "").strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            merged.append(t)

    for t in existing_hashtags or []:
        _add(t)

    valid_sr = is_valid_sd_ld(sd, ld)
    if valid_sr:
        _add("bu_llm_sd_ld")
    elif is_incorrect_pred:
        _add("bu_llm_sr_incorrectprediction")
    elif is_low_webscrap:
        _add("bu_llm_sr_lowwebscrap")

    cf_done = str(cf_if_status or "").strip().upper() == "DONE"
    pf_done = str(if_pf_status or "").strip().upper() == "DONE"

    if str(tag_status_if or "").strip().upper() in ("YES", "TRUE") or cf_done:
        _add("bu_llm_industry_prediction")
    if str(tag_status_pf or "").strip().upper() in ("YES", "TRUE") or pf_done:
        _add("bu_llm_feed_prediction")
    if cf_done and pf_done and str(tag_status_discovery or "").strip().upper() in ("YES", "TRUE", ""):
        if str(tag_status_discovery or "").strip().upper() in ("YES", "TRUE"):
            _add("bu_llm_discovery_processing")

    return merged


def is_operations_row_eligible_for_cpt(row: Sequence[Any]) -> bool:
    """
    Returns True iff all previous CPT eligibility conditions hold on the Operations
    55-column schema AND both SD (Col AL / idx 37) and LD (Col AM / idx 38) are present:
      - Col AZ (idx 51, CF->IF Movement) == 'DONE'
      - Col BA (idx 52, IF->PF Movement) == 'DONE'
      - Col AW (idx 48, Publish Funnel Name) starts with 'publishing funnel'
      - Col AL (idx 37, SD) and Col AM (idx 38, LD) are valid & non-empty
    """
    if not row or len(row) <= OP_IDX_IF_PF_STATUS:
        return False
    az = str(row[OP_IDX_CF_IF_STATUS] or "").strip().upper()
    ba = str(row[OP_IDX_IF_PF_STATUS] or "").strip().upper()
    aw = str(row[OP_IDX_PUB_FUNNEL_NAME] or "").strip().lower()
    sd = row[OP_IDX_SD] if len(row) > OP_IDX_SD else ""
    ld = row[OP_IDX_LD] if len(row) > OP_IDX_LD else ""
    return (
        az == "DONE"
        and ba == "DONE"
        and aw.startswith("publishing funnel")
        and is_valid_sd_ld(sd, ld)
    )


async def sync_sr_profile_descriptions_async(
    domain_profile_id: str,
    sd: str,
    ld: str,
    hashtags: Sequence[str],
    token: str,
    session: Any = None,
) -> bool:
    """
    Writes SD, LD, and combined hashtags to Tracxn domain-profile API (2.0).
    """
    from common.local_cache import is_tracxn_write_cutoff_window, is_5am_ist_cutoff
    if is_tracxn_write_cutoff_window() or is_5am_ist_cutoff():
        return False
    if os.getenv("ENABLE_TRACXN_WRITE_APIS", "true").strip().lower() in ("false", "0", "no"):
        logger.info(f"[DRY-RUN] ENABLE_TRACXN_WRITE_APIS=false — skipping sync_sr_profile_descriptions_async({domain_profile_id})")
        return False
    if not domain_profile_id or not token or not is_valid_sd_ld(sd, ld):
        return False

    sd, ld = sanitize_sd_ld_pair(sd, ld)
    if not is_valid_sd_ld(sd, ld):
        return False

    import aiohttp

    url = "https://platform.tracxn.com/data/entities/2.0/domain-profile"
    domains_url = "https://platform.tracxn.com/api/2.2/domains"
    headers = {
        "Content-Type": "application/json",
        "accessToken": token,
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | SR Profile Update | Discovery-Engine",
    }
    payload: Dict[str, Any] = {
        "id": domain_profile_id,
        "description": {"value": ld},
        "shortDescription": {"value": sd},
        "publishingDepth": {"value": "Pub 2 - Partial"},
    }
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        close_sess = True
    try:
        # Fetch & merge existing Tracxn hashtags before PUTting so Unified_Engine_Processed
        # and pre-existing tags are NEVER wiped! If fetch fails, omit keywords completely.
        req_tags = [str(t).strip() for t in (hashtags or []) if str(t).strip()]
        if req_tags:
            existing_tags: Optional[List[str]] = None
            try:
                async with active_sess.post(
                    domains_url,
                    json={"dataset": "internal", "filter": {"id": [str(domain_profile_id).strip()]}, "size": 1},
                    headers=headers,
                    ssl=False,
                ) as get_resp:
                    if get_resp.status == 200:
                        gdata = await get_resp.json()
                        res_list = (gdata or {}).get("result") or []
                        if res_list and isinstance(res_list[0], dict):
                            kws = res_list[0].get("keywords") or {}
                            raw_existing = kws.get("hashTags") if isinstance(kws, dict) else []
                            existing_tags = [str(t).strip() for t in (raw_existing or []) if str(t).strip()]
            except Exception as g_err:
                logger.warning(f"SR hashtag pre-fetch failed for {domain_profile_id} (omitting keywords to avoid wipe): {g_err}")

            if existing_tags is not None:
                seen_lower = {t.lower() for t in existing_tags}
                merged_tags = list(existing_tags)
                for rt in req_tags:
                    if rt.lower() not in seen_lower:
                        seen_lower.add(rt.lower())
                        merged_tags.append(rt)
                payload["keywords"] = {"value": {"HASHTAGS": merged_tags}}

        async with active_sess.put(url, json=payload, headers=headers, ssl=False) as resp:
            await resp.read()
            if resp.status == 200:
                return True
            logger.warning(f"SR profile update returned HTTP {resp.status} for {domain_profile_id}")
            return False
    except Exception as e:
        logger.warning(f"SR profile update failed for {domain_profile_id}: {e}")
        return False
    finally:
        if close_sess:
            await active_sess.close()
