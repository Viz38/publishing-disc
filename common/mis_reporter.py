"""Daily MIS Longlist reporter for Discovery-Engine.

Reads the previous day's processed rows from `SHEET1_ID` (`CF_EXTRACTING_SHEET_NAME`)
and appends/updates the daily summary row in `MIS_SHEET_ID` (`MIS_LONGLIST_TAB`).
"""

import logging
import os
from datetime import datetime, timedelta
from typing import List
import requests
from common.pipeline_engine import get_gspread_client_General
from common.sheet_registry import get_sheet_id, get_sheet_int, get_sheet_str

logger = logging.getLogger(__name__)

OPERATIONS_SHEET_ID = get_sheet_id("SHEET1_ID")
OPERATIONS_TAB = get_sheet_str("CF_EXTRACTING_SHEET_NAME")
MIS_SHEET_ID = get_sheet_id("MIS_SHEET_ID")
LONGLIST_TAB = get_sheet_str("MIS_LONGLIST_TAB")


def _col(row: List[str], idx: int) -> str:
    return str(row[idx]).strip() if idx < len(row) and row[idx] is not None else ""


def _parse_any_date(date_str: str | None):
    if not date_str:
        return (datetime.now() - timedelta(days=1)).date()
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unsupported date format: {date_str!r}")


def _close_gspread_client(gc) -> None:
    try:
        http_client = getattr(gc, "http_client", None)
        sess = getattr(http_client, "session", None)
        if sess is not None and hasattr(sess, "close"):
            sess.close()
    except Exception:
        pass


def record_previous_day_mis(date_str: str | None = None, gc=None) -> dict:
    """Compute previous day's metrics from operations sheet and write to MIS Longlist."""
    owns_gc = gc is None
    if owns_gc:
        gc = get_gspread_client_General()
    try:
        return _record_previous_day_mis_impl(gc, date_str=date_str)
    finally:
        if owns_gc:
            _close_gspread_client(gc)


def _record_previous_day_mis_impl(gc, date_str: str | None = None) -> dict:
    ops_ws = gc.open_by_key(OPERATIONS_SHEET_ID).worksheet(OPERATIONS_TAB)
    all_rows = ops_ws.get_all_values()
    if len(all_rows) < 3:
        return {"status": "skipped", "reason": "no data rows"}

    data_rows = [r for r in all_rows[2:] if _col(r, 0)]
    if not data_rows:
        return {"status": "skipped", "reason": "no domains"}

    target_dt = _parse_any_date(date_str)
    target_date = target_dt.strftime("%d-%m-%Y")

    domains_picked = len(data_rows)
    parked = 0
    redirecting = 0
    non_working = 0
    working = 0
    scraped_websites = 0
    sd_ld = 0
    industry_pred = 0
    feed_pred = 0
    company_name = 0
    fy_found = 0
    logo_found = 0
    address_found = 0
    social_found = 0
    contact_found = 0
    published = 0

    from common.schema_constants import (
        COL_ADDRESS, COL_COMPANY_NAME, COL_EMAIL, COL_ERROR_REASON,
        COL_FEED_NUM, COL_FY, COL_IF_NAME, COL_IF_NUM, COL_LD,
        COL_LINKEDIN, COL_LOGO, COL_PHONE, COL_PUBLISHED_STATUS,
        COL_SCRAPING_STATUS, COL_SD, COL_SOCIAL_MEDIA, COL_WRITE_API_STATUS,
    )
    for r in data_rows:
        tc_status = _col(r, COL_SCRAPING_STATUS).upper()
        err_reason = _col(r, COL_ERROR_REASON).lower()
        if tc_status == "SUCCESS":
            working += 1
        elif "park" in err_reason:
            parked += 1
        elif "redirect" in err_reason:
            redirecting += 1
        elif tc_status:
            non_working += 1

        if tc_status == "SUCCESS":
            scraped_websites += 1

        if _col(r, COL_SD) or _col(r, COL_LD):
            sd_ld += 1
        if _col(r, COL_IF_NUM) or _col(r, COL_IF_NAME):
            industry_pred += 1
        if _col(r, COL_FEED_NUM):
            feed_pred += 1
        _skip_vals = {"", "-", "NOT FOUND", "MISMATCH", "NO_DATA", "PARKED_LLM"}
        if _col(r, COL_COMPANY_NAME).upper() not in _skip_vals: company_name += 1
        if _col(r, COL_FY).upper() not in _skip_vals: fy_found += 1
        if _col(r, COL_LOGO).upper() not in _skip_vals: logo_found += 1
        if _col(r, COL_ADDRESS).upper() not in _skip_vals: address_found += 1
        if _col(r, COL_LINKEDIN).upper() not in _skip_vals or _col(r, COL_SOCIAL_MEDIA).upper() not in _skip_vals:
            social_found += 1
        if _col(r, COL_EMAIL).upper() not in _skip_vals or _col(r, COL_PHONE).upper() not in _skip_vals:
            contact_found += 1
        _pub_st = _col(r, COL_PUBLISHED_STATUS).upper()
        if _pub_st != "ALREADY_PUBLISHED" and (_pub_st == "PUBLISHED" or _col(r, COL_WRITE_API_STATUS).upper() in ("TRUE", "YES", "DONE")):
            published += 1

    row_payload = [
        target_date,
        domains_picked,
        parked,
        redirecting,
        non_working,
        working,
        scraped_websites,
        sd_ld,
        industry_pred,
        feed_pred,
        company_name,
        fy_found,
        logo_found,
        address_found,
        social_found,
        contact_found,
        published,
    ]

    mis_ss = gc.open_by_key(MIS_SHEET_ID)
    longlist_ws = mis_ss.worksheet(LONGLIST_TAB)
    existing_dates = longlist_ws.col_values(1)

    if target_date in existing_dates:
        row_num = existing_dates.index(target_date) + 1
        longlist_ws.update(range_name=f"A{row_num}:Q{row_num}", values=[row_payload], value_input_option="RAW")
    else:
        longlist_ws.append_row(row_payload, value_input_option="RAW")

    mis_ws = mis_ss.worksheet("MIS")
    mis_ws.update(range_name="B1", values=[[target_date]], value_input_option="RAW")

    # Roll up Daily, Weekly (Mon-Sun), and Monthly summaries from Longlist into MIS
    month_start = target_dt.replace(day=1)
    if target_dt.month == 12:
        month_end = target_dt.replace(year=target_dt.year + 1, month=1, day=1) - timedelta(days=1)
    else:
        month_end = target_dt.replace(month=target_dt.month + 1, day=1) - timedelta(days=1)
    raw_week_start = target_dt - timedelta(days=target_dt.weekday())  # Monday
    raw_week_end = raw_week_start + timedelta(days=6)                 # Sunday
    week_start = max(month_start, raw_week_start)
    week_end = min(month_end, raw_week_end)

    longlist_rows = longlist_ws.get_all_values()[1:]  # skip header
    weekly_totals = [0] * 16
    monthly_totals = [0] * 16

    for lr in longlist_rows:
        d_str = _col(lr, 0)
        if not d_str:
            continue
        try:
            d_val = _parse_any_date(d_str)
        except ValueError:
            continue
        nums = [int(float(_col(lr, i) or 0)) for i in range(1, 17)]
        if week_start <= d_val <= week_end:
            weekly_totals = [w + n for w, n in zip(weekly_totals, nums)]
        if month_start <= d_val <= month_end:
            monthly_totals = [m + n for m, n in zip(monthly_totals, nums)]

    daily_row = row_payload
    weekly_row = [f"{week_start.isoformat()} to {week_end.isoformat()}"] + weekly_totals
    monthly_row = [f"{month_start.isoformat()} to {month_end.isoformat()}"] + monthly_totals

    vertical_rows = [[d, w, m] for d, w, m in zip(daily_row, weekly_row, monthly_row)]
    mis_ws.batch_update(
        [
            {"range": "C4:E20", "values": vertical_rows},
        ],
        value_input_option="RAW",
    )

    return {"status": "ok", "date": target_date, "domains_picked": domains_picked}


def fetch_published_domains_for_range(start_date_dmy: str, end_date_dmy: str) -> dict:
    """Query Tracxn API for Unified_Engine_Processed published domains in [start_date_dmy, end_date_dmy] (DD-MM-YYYY)."""
    token = os.getenv("TRACXN_ACCESS_TOKEN") or os.getenv("TRACXN_API_TOKEN")
    if not token:
        return {"error": "TRACXN_ACCESS_TOKEN not configured", "typeCounts": {"A": 0, "B": 0, "C": 0}, "topFeeds": [], "publishedDomains": []}

    start_dt = datetime.strptime(start_date_dmy, "%d-%m-%Y").date()
    end_dt = datetime.strptime(end_date_dmy, "%d-%m-%Y").date()

    headers = {
        "accessToken": token,
        "Content-Type": "application/json",
        "X-Request-Source": "vishnu.bhagirathan@tracxn.com | Python | MIS Dashboard API | Discovery-Engine",
    }

    type_counts = {"A": 0, "B": 0, "C": 0}
    feed_counts = {}
    published_domains = []
    from_idx = 0
    page_size = 100

    with requests.Session() as http_sess:
        while True:
            resp = http_sess.post(
                "https://platform.tracxn.com/api/2.2/domains",
                headers=headers,
                json={
                    "filter": {
                        "status": ["PUBLISHED"],
                        "hashTags": ["Unified_Engine_Processed"],
                    },
                    "from": from_idx,
                    "size": page_size,
                },
                timeout=20,
            )
            if resp.status_code != 200:
                return {"error": f"Tracxn API HTTP {resp.status_code}", "typeCounts": type_counts, "topFeeds": [], "publishedDomains": published_domains}

            items = resp.json().get("result", [])
            for item in items:
                pd = item.get("companyPublishDate") or {}
                if not (isinstance(pd, dict) and pd.get("day") and pd.get("month") and pd.get("year")):
                    continue
                pd_date = datetime(pd["year"], pd["month"], pd["day"]).date()
                if pd_date < start_dt or pd_date > end_dt:
                    continue

                bml = item.get("businessModelList") or []
                curation = (bml[0].get("feedCurationType") or "") if bml else ""
                d_type = curation[0].upper() if curation and curation[0].upper() in ("A", "B", "C") else "A"
                type_counts[d_type] += 1

                sectors = (item.get("sectorList") or [[]])[0] or []
                feed_obj = next((s for s in sectors if isinstance(s, dict) and s.get("type") == "FEED"), None)
                feed_name = feed_obj.get("name", "Unassigned") if feed_obj else "Unassigned"
                feed_counts[feed_name] = feed_counts.get(feed_name, 0) + 1

                published_domains.append({
                    "domain": item.get("domain", ""),
                    "name": item.get("name", ""),
                    "type": d_type,
                    "feed": feed_name,
                    "publishDate": pd_date.strftime("%d-%m-%Y"),
                })

            if len(items) < page_size or from_idx + page_size >= 10000:
                break
            from_idx += page_size

    top_feeds = sorted(
        [{"feed": k, "count": v} for k, v in feed_counts.items()],
        key=lambda x: x["count"],
        reverse=True,
    )
    return {
        "typeCounts": type_counts,
        "topFeeds": top_feeds,
        "publishedDomains": published_domains,
    }


def sync_data_points_mis(date_str: str | None = None, gc=None) -> dict:
    """Compute Automation + Manual data-point counts, log to Longlist (DataPoints), and update Data Points - MIS."""
    owns_gc = gc is None
    if owns_gc:
        gc = get_gspread_client_General()
    try:
        return _sync_data_points_mis_impl(gc, date_str=date_str)
    finally:
        if owns_gc:
            _close_gspread_client(gc)


def _sync_data_points_mis_impl(gc, date_str: str | None = None) -> dict:
    target_dt = (datetime.now() - timedelta(days=1)).date() if not date_str else datetime.strptime(date_str, "%d-%m-%Y").date()
    target_dmy = target_dt.strftime("%d-%m-%Y")

    # 1. Automation counts from CF_IF_Engine_Database
    from common.schema_constants import (
        COL_ADDRESS, COL_COMPANY_NAME, COL_EMAIL, COL_FY, COL_LINKEDIN,
        COL_LOGO, COL_PHONE, COL_PUBLISHED_STATUS, COL_SOCIAL_MEDIA, COL_WRITE_API_STATUS,
    )
    ops_ws = gc.open_by_key(OPERATIONS_SHEET_ID).worksheet(OPERATIONS_TAB)
    auto_counts = [0] * 9  # Total Published, Name, Logo, FY, HQ, LinkedIn, Other SM, Email, Phone
    for r in ops_ws.get_all_values()[2:]:
        if not _col(r, 0):
            continue
        _pub_st = _col(r, COL_PUBLISHED_STATUS).upper()
        pub = _pub_st != "ALREADY_PUBLISHED" and (_pub_st == "PUBLISHED" or _col(r, COL_WRITE_API_STATUS).upper() in ("TRUE", "YES", "DONE"))
        if not pub:
            continue
        auto_counts[0] += 1
        if _col(r, COL_COMPANY_NAME): auto_counts[1] += 1
        if _col(r, COL_LOGO): auto_counts[2] += 1
        if _col(r, COL_FY): auto_counts[3] += 1
        if _col(r, COL_ADDRESS): auto_counts[4] += 1
        li = _col(r, COL_LINKEDIN).lower()
        sm = _col(r, COL_SOCIAL_MEDIA).lower()
        if "linkedin" in li or "linkedin" in sm:
            auto_counts[5] += 1
        if any(k in sm for k in ("facebook", "twitter", "x.com", "instagram", "youtube")):
            auto_counts[6] += 1
        if "@" in _col(r, COL_EMAIL):
            auto_counts[7] += 1
        if any(ch.isdigit() for ch in _col(r, COL_PHONE)):
            auto_counts[8] += 1

    # 2. Manual counts from IE - Assignment History (MANUAL_ROSTER_SHEET_ID) for target_dmy
    cfg_ss = gc.open_by_key(get_sheet_id("MANUAL_ROSTER_SHEET_ID"))
    hist_gid = get_sheet_int("MANUAL_HISTORY_GID")
    hist_ws = cfg_ss.get_worksheet_by_id(hist_gid) if hist_gid is not None else None
    man_counts = [0] * 9
    if hist_ws:
        for hr in hist_ws.get_all_values()[1:]:
            if _col(hr, 0) != target_dmy:
                continue
            man_counts[0] += int(float(_col(hr, 13) or 0))  # Completed
            man_counts[1] += int(float(_col(hr, 6) or 0))   # Company Name
            man_counts[2] += int(float(_col(hr, 8) or 0))   # Logo
            man_counts[3] += int(float(_col(hr, 7) or 0))   # FY
            man_counts[4] += int(float(_col(hr, 9) or 0))   # HQ
            man_counts[5] += int(float(_col(hr, 10) or 0))  # Social Media -> LinkedIn
            man_counts[7] += int(float(_col(hr, 11) or 0))  # Contact -> Email

    overall_counts = [a + m for a, m in zip(auto_counts, man_counts)]

    # 3. Append to Longlist (DataPoints) (gid=1163290633)
    mis_ss = gc.open_by_key(MIS_SHEET_ID)
    ll_ws = mis_ss.get_worksheet_by_id(1163290633)
    ll_ws.append_rows(
        [
            [target_dmy, "Automation"] + auto_counts,
            [target_dmy, "Manual"] + man_counts,
            [target_dmy, "Overall"] + overall_counts,
        ],
        value_input_option="RAW",
    )

    # 4. Compute 1W (7d) and 1M (30d) daily averages using ONLY days with processed domains (Total Published > 0)
    w_start = target_dt - timedelta(days=6)
    m_start = target_dt - timedelta(days=29)
    buckets = {
        ("Overall", "1W"): [], ("Overall", "1M"): [],
        ("Automation", "1W"): [], ("Automation", "1M"): [],
        ("Manual", "1W"): [], ("Manual", "1M"): [],
    }
    for lr in ll_ws.get_all_values()[1:]:
        d_s, src = _col(lr, 0), _col(lr, 1)
        if src not in ("Overall", "Automation", "Manual") or not d_s:
            continue
        try:
            dv = datetime.strptime(d_s, "%d-%m-%Y").date()
        except ValueError:
            continue
        nums = [int(float(_col(lr, i) or 0)) for i in range(2, 11)]
        if nums[0] <= 0:
            continue  # Skip days with 0 processed domains
        if w_start <= dv <= target_dt:
            buckets[(src, "1W")].append(nums)
        if m_start <= dv <= target_dt:
            buckets[(src, "1M")].append(nums)

    def _avg(rows_list):
        if not rows_list:
            return [0] * 9
        n = len(rows_list)
        return [round(sum(r[i] for r in rows_list) / n, 1) for i in range(9)]

    o_1w, o_1m = _avg(buckets[("Overall", "1W")]), _avg(buckets[("Overall", "1M")])
    a_1w, a_1m = _avg(buckets[("Automation", "1W")]), _avg(buckets[("Automation", "1M")])
    m_1w, m_1m = _avg(buckets[("Manual", "1W")]), _avg(buckets[("Manual", "1M")])

    dp_ws = mis_ss.get_worksheet_by_id(1779598364)
    grid = [
        [overall_counts[i], o_1w[i], o_1m[i], auto_counts[i], a_1w[i], a_1m[i], man_counts[i], m_1w[i], m_1m[i]]
        for i in range(9)
    ]
    dp_ws.update(range_name="C5:K13", values=grid, value_input_option="RAW")
    return {"status": "ok", "date": target_dmy, "overall_1d": overall_counts[0]}


def sync_payload_mis(date_str: str | None = None, gc=None) -> dict:
    """Log per-payload processed counts to Longlist (Payload) and update Payload - MIS (1D, 1W avg, 1M avg, Last Month avg)."""
    owns_gc = gc is None
    if owns_gc:
        gc = get_gspread_client_General()
    try:
        return _sync_payload_mis_impl(gc, date_str=date_str)
    finally:
        if owns_gc:
            _close_gspread_client(gc)


def _sync_payload_mis_impl(gc, date_str: str | None = None) -> dict:
    target_dt = (datetime.now() - timedelta(days=1)).date() if not date_str else datetime.strptime(date_str, "%d-%m-%Y").date()
    target_dmy = target_dt.strftime("%d-%m-%Y")

    ops_ws = gc.open_by_key(OPERATIONS_SHEET_ID).worksheet(OPERATIONS_TAB)
    payload_counts = {}
    total_count = 0
    for r in ops_ws.get_all_values()[2:]:
        if not _col(r, 0):
            continue
        total_count += 1
        # Match by Filter Group Name (Col D) or Funnel Name (Col B)
        pname = _col(r, 3) or _col(r, 1) or "Other"
        payload_counts[pname] = payload_counts.get(pname, 0) + 1

    # Also include Manual "Done" domains from per-IE sheets
    from common.manual_router import _extract_sheet_id, CONFIG_SHEET_ID, CONFIG_TAB_NAME
    ie_ws = gc.open_by_key(CONFIG_SHEET_ID).worksheet(CONFIG_TAB_NAME)
    for ir in ie_ws.get_all_values()[1:]:
        sid = _extract_sheet_id(_col(ir, 7))
        if not sid:
            continue
        try:
            ie_ss = gc.open_by_key(sid)
            for tab_name in ("Discovery", "CPT"):
                for mr in ie_ss.worksheet(tab_name).get_all_values()[1:]:
                    if _col(mr, 0) and _col(mr, 64).lower() == "done":
                        total_count += 1
                        pname = _col(mr, 3) or _col(mr, 1) or "Other"
                        payload_counts[pname] = payload_counts.get(pname, 0) + 1
        except Exception:
            pass

    payload_counts["Total"] = total_count

    mis_ss = gc.open_by_key(MIS_SHEET_ID)
    ll_ws = mis_ss.get_worksheet_by_id(231606235)  # Longlist (Payload)
    ll_rows = [[target_dmy, k, v] for k, v in payload_counts.items()]
    if ll_rows:
        ll_ws.append_rows(ll_rows, value_input_option="RAW")

    w_start = target_dt - timedelta(days=6)
    m_start = target_dt - timedelta(days=29)
    cur_m_start = target_dt.replace(day=1)
    prev_m_end = cur_m_start - timedelta(days=1)
    prev_m_start = prev_m_end.replace(day=1)

    buckets = {}  # { (payload, window): [counts] }
    for lr in ll_ws.get_all_values()[1:]:
        d_s, pname = _col(lr, 0), _col(lr, 1)
        cnt = int(float(_col(lr, 2) or 0))
        if not d_s or not pname or cnt <= 0:
            continue
        try:
            dv = datetime.strptime(d_s, "%d-%m-%Y").date()
        except ValueError:
            continue
        if w_start <= dv <= target_dt:
            buckets.setdefault((pname, "1W"), []).append(cnt)
        if m_start <= dv <= target_dt:
            buckets.setdefault((pname, "1M"), []).append(cnt)
        if prev_m_start <= dv <= prev_m_end:
            buckets.setdefault((pname, "LM"), []).append(cnt)

    def _avg(lst):
        return round(sum(lst) / len(lst), 1) if lst else 0

    p_ws = mis_ss.get_worksheet_by_id(237362720)  # Payload - MIS
    p_vals = p_ws.get_all_values()
    out_rows = []
    for r in p_vals[3:]:  # Row 4 onwards
        pname = _col(r, 1)
        if not pname:
            out_rows.append(["", "", "", ""])
            continue
        d1 = payload_counts.get(pname, 0)
        w1 = _avg(buckets.get((pname, "1W"), []))
        m1 = _avg(buckets.get((pname, "1M"), []))
        lm = _avg(buckets.get((pname, "LM"), []))
        out_rows.append([d1, w1, m1, lm])

    if out_rows:
        p_ws.update(range_name=f"C4:F{len(out_rows) + 3}", values=out_rows, value_input_option="RAW")
    return {"status": "ok", "date": target_dmy, "total": total_count}


def sync_processing_payload_mis(date_str: str | None = None, gc=None) -> dict:
    """Compute per-payload Processed, 6-reason Rejected, Published, and Type A/A1/A2/B/C/Others -> Longlist & Processing Payload - MIS."""
    owns_gc = gc is None
    if owns_gc:
        gc = get_gspread_client_General()
    try:
        return _sync_processing_payload_mis_impl(gc, date_str=date_str)
    finally:
        if owns_gc:
            _close_gspread_client(gc)


def _sync_processing_payload_mis_impl(gc, date_str: str | None = None) -> dict:
    target_dt = (datetime.now() - timedelta(days=1)).date() if not date_str else datetime.strptime(date_str, "%d-%m-%Y").date()
    target_dmy = target_dt.strftime("%d-%m-%Y")

    ops_ws = gc.open_by_key(OPERATIONS_SHEET_ID).worksheet(OPERATIONS_TAB)
    # 14 metrics: Processed, Rejected, 6 reasons, Published, Type A, Type A1, Type A2, Type B, Type C, Others
    stats = {}

    def _ensure(pname: str):
        if pname not in stats:
            stats[pname] = [0] * 15
        return stats[pname]

    from common.schema_constants import (
        COL_ERROR_REASON, COL_IF_NAME, COL_IF_NUM, COL_PUBLISHED_STATUS,
        COL_SCRAPING_STATUS, COL_WRITE_API_STATUS,
    )
    for r in ops_ws.get_all_values()[2:]:
        if not _col(r, 0):
            continue
        pname = _col(r, 3) or _col(r, 1) or "Other"
        for key in (pname, "Total"):
            s = _ensure(key)
            s[0] += 1  # Processed

            _pub_st = _col(r, COL_PUBLISHED_STATUS).upper()
            pub = _pub_st != "ALREADY_PUBLISHED" and (_pub_st == "PUBLISHED" or _col(r, COL_WRITE_API_STATUS).upper() in ("TRUE", "YES", "DONE"))
            if pub:
                s[8] += 1  # Published
                s[14] += 1  # Others (default until Type A1/A2/B/C is resolved)
                continue

            tc_st = _col(r, COL_SCRAPING_STATUS).upper()
            err_r = _col(r, COL_ERROR_REASON).lower()
            if not tc_st:
                continue
            if_val = (_col(r, COL_IF_NUM) + " " + _col(r, COL_IF_NAME)).upper()
            if "not working" in err_r or tc_st == "FAILED":
                s[2] += 1
            elif "park" in err_r:
                s[4] += 1
            elif "redirect" in err_r:
                s[7] += 1
            elif "irrelevant" in if_val.lower():
                s[5] += 1
            else:
                s[6] += 1
            s[1] += 1  # Rejected = sum of 6 reasons

    for s in stats.values():
        s[9] = s[10] + s[11]  # Type A = Type A1 + Type A2

    mis_ss = gc.open_by_key(MIS_SHEET_ID)
    ll_ws = mis_ss.get_worksheet_by_id(1411233635)  # Longlist (Processing Payload)
    ll_rows = [[target_dmy, k] + v for k, v in stats.items()]
    if ll_rows:
        ll_ws.append_rows(ll_rows, value_input_option="RAW")

    pp_ws = mis_ss.get_worksheet_by_id(1801274732)  # Processing Payload - MIS
    pp_vals = pp_ws.get_all_values()
    out_rows = []
    for r in pp_vals[3:]:  # Row 4 onwards
        pname = _col(r, 1)
        out_rows.append(stats.get(pname, [0] * 15) if pname else [""] * 15)

    if out_rows:
        pp_ws.update(range_name=f"C4:Q{len(out_rows) + 3}", values=out_rows, value_input_option="RAW")
    return {"status": "ok", "date": target_dmy, "payloads": len(stats)}


def run_all_daily_mis_updates(date_str: str | None = None) -> dict:
    """Run all 5 daily MIS & Longlist updates once before the engine resets for the next day."""
    if (
        os.getenv("ENABLE_PYTHON_LEGACY_MIS_WRITER", "false").strip().lower() != "true"
        or os.getenv("MIS_WRITER_ROLE", "").strip().lower() != "aggregator"
    ):
        logger.warning(
            "Skipping legacy common.mis_reporter writes to MIS_SHEET_ID "
            "(requires ENABLE_PYTHON_LEGACY_MIS_WRITER=true and MIS_WRITER_ROLE=aggregator)."
        )
        return {"status": "skipped", "reason": "multi_desktop_overwrite_guard"}

    from common.manual_router import sync_manual_mis_and_history

    shared_gc = get_gspread_client_General()
    results = {}
    try:
        for name, fn in (
            ("processing_mis", lambda d: record_previous_day_mis(d, gc=shared_gc)),
            ("data_points_mis", lambda d: sync_data_points_mis(d, gc=shared_gc)),
            ("payload_mis", lambda d: sync_payload_mis(d, gc=shared_gc)),
            ("processing_payload_mis", lambda d: sync_processing_payload_mis(d, gc=shared_gc)),
            ("manual_mis", sync_manual_mis_and_history),
        ):
            try:
                results[name] = fn(date_str)
            except Exception as exc:
                results[name] = {"status": "error", "error": str(exc)}
    finally:
        _close_gspread_client(shared_gc)
    return results
