"""
SR Engine Integration Module for Operations Branch (55-Column Schema: Cols A-BC).

Ports Short Description (SD) & Long Description (LD) generation, parsing,
Tracxn profile description/hashtag syncing, and Operations CPT eligibility
from publishing-sr into Discovery Engine while using Main Fleet Gemini models.
"""

import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("SRIntegration")

# --- Operations 67-Column Schema Indices (0-based, Cols A..BO) ---
OP_SCHEMA_COL_COUNT = 67  # Cols A (0) through BO (66)

OP_IDX_DOMAIN = 0
OP_IDX_FILTER_GROUP_NAME = 3
OP_IDX_FILTER_NAME = 5
OP_IDX_PAYLOAD = 7
OP_IDX_PLATFORM_LINK = 8
OP_IDX_PROFILE_ID = 10
OP_IDX_HASHTAG_INPUT = 13
OP_IDX_RAW_DATA = 29
OP_IDX_ERROR_CODE = 32          # AG: Error - Code
OP_IDX_ERROR_REASON = 33        # AH: Error - Reason
OP_IDX_SD = 34                  # AI: SD
OP_IDX_LD = 35                  # AJ: LD
OP_IDX_NIM_STATUS = 34          # Alias for backward compatibility
OP_IDX_NIM_SUMMARY = 35         # Alias for backward compatibility
OP_IDX_SUMMARY_INPUT = 35       # LD is used directly as prediction input
OP_IDX_IF_NUM = 36              # AK: Industry Prediction (Industry Funnel Number)
OP_IDX_IF_NAME = 37             # AL: Industry Prediction (Industry Funnel Name)
OP_IDX_IF_ID = 38               # AM: Industry Funnel ID
OP_IDX_IF_NAME_2 = 39           # AN: Industry Funnel Name
OP_IDX_IF_VALIDATION = 40       # AO: Flag - IF Verification
OP_IDX_FEED_NUM = 41            # AP: Feed Prediction
OP_IDX_FEED_NAME = 42           # AQ: Feed Name
OP_IDX_FEED_ID = 43             # AR: Feed ID
OP_IDX_FEED_VERIFICATION = 44   # AS: Feed Verification (SR Prompts)
OP_IDX_PUB_FUNNEL_NAME = 45     # AT: Publish Funnel Name
OP_IDX_PUB_FUNNEL_ID = 46       # AU: Publish Funnel ID
OP_IDX_FUNNEL_RECHECK = 47      # AV: Funnel Recheck
OP_IDX_CF_IF_STATUS = 48        # AW: CF->IF Movement
OP_IDX_IF_PF_STATUS = 49        # AX: IF->PF Movement
OP_IDX_HASHTAGS_ADDED = 50      # AY: Hashtags Added
OP_IDX_ELIGIBLE_CPT = 51        # AZ: Eligible for CPT?
OP_IDX_COMPANY_NAME = 52        # BA: Company Name
OP_IDX_FY = 53                  # BB: FY
OP_IDX_LOGO = 54                # BC: Logo
OP_IDX_ADDRESS = 55             # BD: Address
OP_IDX_LINKEDIN = 56            # BE: Linkedin
OP_IDX_SOCIAL_MEDIA = 57        # BF: Social Media
OP_IDX_EMAIL = 58               # BG: Email
OP_IDX_PHONE = 59               # BH: Phone
OP_IDX_CONTACT_DETAILS = 58     # Alias
OP_IDX_PUBLISHED_STATUS = 60    # BI: Published Status
OP_IDX_TDP_ID = 61              # BJ: TDP ID
OP_IDX_SS_HANDOFF = 62          # BK: SS Handoff
OP_IDX_IE_ASSIGNED = 63         # BL: IE Assigned
OP_IDX_MANUAL_STATUS = 64       # BM: Manual Curation Status
OP_IDX_CURATION_TYPE = 65       # BN: Curation Type
OP_IDX_MANUAL_WORK = 66         # BO: Manual Work to be done
OP_IDX_MANUAL_TEAM = 63         # Alias
OP_IDX_MANUAL_REASON = 66       # Alias

DEFAULT_SR_PROMPTS_SHEET_ID = os.getenv(
    "CONSOLIDATED_PROMPTS_SHEET_ID",
    os.getenv("SR_PROMPTS_SHEET_ID", "1gCpcTqwDwSDz7HXBU4u7U5XUhO7LnAJPjKgr4_tZ-_k"),
)
CONSOLIDATED_PROMPTS_SHEET_ID = DEFAULT_SR_PROMPTS_SHEET_ID

_CACHED_SD_LD_PROMPT: Optional[str] = None
_CACHED_CONSOLIDATED_PROMPTS: Optional[Dict[str, Any]] = None

INVALID_SR_VALUES = {"", "NO_DATA", "PARKED_LLM", "FAILED", "NONE", "NULL", "SUCCESS"}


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

    if sd and ld:
        return sd, ld

    text_lower = text.strip().lower()
    if "content insufficient for generating sd or ld" in text_lower[-500:]:
        return "NO_DATA", "NO_DATA"

    refusal_signals = (
        "i cannot",
        "not available",
        "no information",
        "insufficient data",
        "cannot provide",
        "don't have access",
        "does not contain",
    )
    if any(sig in text_lower[-300:] for sig in refusal_signals):
        return "NO_DATA", "NO_DATA"

    if "parked" in text_lower[-500:] and any(
        w in text_lower[-500:] for w in ("domain", "site", "page")
    ):
        return "PARKED_LLM", "PARKED_LLM"

    return sd, ld


def is_valid_sd_ld(sd: Any, ld: Any) -> bool:
    """Returns True if both SD and LD are non-empty and not terminal refusal tokens."""
    sd_s = str(sd or "").strip()
    ld_s = str(ld or "").strip()
    return (
        bool(sd_s)
        and bool(ld_s)
        and sd_s.upper() not in INVALID_SR_VALUES
        and ld_s.upper() not in INVALID_SR_VALUES
    )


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
        if step and prompt:
            result["sr"][step] = prompt
            if step.lower() == "gemini prompt sd ld":
                result["sr"]["sd_ld"] = prompt

    return result


def load_consolidated_prompts(gc: Any = None, sheet_id: Optional[str] = None) -> Dict[str, Any]:
    """Loads and caches Discovery & SR prompts from the consolidated prompt repository."""
    global _CACHED_CONSOLIDATED_PROMPTS, _CACHED_SD_LD_PROMPT
    if _CACHED_CONSOLIDATED_PROMPTS is not None:
        return _CACHED_CONSOLIDATED_PROMPTS

    sid = sheet_id or CONSOLIDATED_PROMPTS_SHEET_ID
    if gc is None or not sid:
        return {"discovery": {"summarization": "", "industry_prediction": "", "if_validation": "", "feed_by_industry": {}}, "sr": {}}

    try:
        sh = gc.open_by_key(sid)
        disc_rows = sh.worksheet("Discovery - Prompts").get_all_values()
        sr_rows = sh.worksheet("SR - Prompts").get_all_values()
        parsed = parse_consolidated_prompts(disc_rows, sr_rows)
        _CACHED_CONSOLIDATED_PROMPTS = parsed
        if parsed["sr"].get("sd_ld"):
            _CACHED_SD_LD_PROMPT = parsed["sr"]["sd_ld"]
        return parsed
    except Exception as e:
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

    return ""


_CACHED_FEED_CHECK_PROMPTS: Optional[Dict[str, Any]] = None


def parse_feed_check_prompts(rows: Sequence[Sequence[str]]) -> Dict[str, Any]:
    """
    Parses 'Feed Check - Prompts' tab:
    - Row 2 (index 1, Col D): generalized fallback prompt for all non-listed feeds.
    - Row 3+ (index 2+, Col C -> Col D): feed-specific prompts keyed by lowercased Feed Name.
    """
    fallback = ""
    by_feed: Dict[str, str] = {}
    if rows and len(rows) > 1:
        r2 = rows[1]
        if len(r2) > 3:
            fallback = str(r2[3] or "").strip()
    for r in (rows[2:] if rows and len(rows) > 2 else []):
        if len(r) < 4:
            continue
        feed_name = str(r[2] or "").strip().lower()
        prompt = str(r[3] or "").strip()
        if feed_name and prompt:
            by_feed[feed_name] = prompt
    return {"fallback": fallback, "by_feed": by_feed}


def load_feed_check_prompts(gc: Any = None, sheet_id: Optional[str] = None) -> Dict[str, Any]:
    """Loads and caches 'Feed Check - Prompts' from the consolidated prompt sheet."""
    global _CACHED_FEED_CHECK_PROMPTS
    if _CACHED_FEED_CHECK_PROMPTS is not None:
        return _CACHED_FEED_CHECK_PROMPTS

    sid = sheet_id or os.getenv("CONFIG_SHEET_ID", "").strip() or CONSOLIDATED_PROMPTS_SHEET_ID
    if gc is None or not sid:
        return {"fallback": "", "by_feed": {}}
    try:
        sh = gc.open_by_key(sid)
        rows = sh.worksheet("Feed Check - Prompts").get_all_values()
        _CACHED_FEED_CHECK_PROMPTS = parse_feed_check_prompts(rows)
        return _CACHED_FEED_CHECK_PROMPTS
    except Exception as e:
        logger.warning(f"Could not load 'Feed Check - Prompts' from {sid}: {e}")
        return {"fallback": "", "by_feed": {}}


def get_feed_check_prompt(feed_name: str, gc: Any = None, sheet_id: Optional[str] = None) -> str:
    """Returns feed-specific prompt (Row 3+) if present, else Row 2 generalized prompt."""
    data = load_feed_check_prompts(gc, sheet_id=sheet_id)
    key = str(feed_name or "").strip().lower()
    if key and key in data.get("by_feed", {}):
        return data["by_feed"][key]
    return data.get("fallback", "")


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
    content = str(col_ak_input or "").strip()
    if not content:
        return "", ""

    tpl = prompt_template or _CACHED_SD_LD_PROMPT
    if not tpl:
        logger.error(f"SR SD/LD prompt not loaded from consolidated sheet for {domain}.")
        return "", ""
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
    if not domain_profile_id or not token or not is_valid_sd_ld(sd, ld):
        return False

    import aiohttp

    url = "https://platform.tracxn.com/data/entities/2.0/domain-profile"
    headers = {
        "Content-Type": "application/json",
        "accessToken": token,
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | SR Profile Update | Discovery-Engine",
    }
    payload: Dict[str, Any] = {
        "id": domain_profile_id,
        "description": {"value": ld},
        "shortDescription": {"value": sd},
        "keywords": {"value": {"HASHTAGS": list(hashtags)}},
        "publishingDepth": {"value": "Pub 2 - Partial"},
    }
    close_sess = False
    active_sess = session
    if active_sess is None:
        active_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        close_sess = True
    try:
        async with active_sess.post(url, json=payload, headers=headers) as resp:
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
