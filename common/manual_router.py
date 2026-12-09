"""Python-based manual failure routing & per-IE MIS rollup.

Replaces Apps Script heavy lifting to avoid Google Apps Script daily quotas:
1. route_manual_failures_to_ies(): Routes failed rows from CF_IF_Engine_Database
   and Bulk Manual Cases - AutoAsign to eligible IEs' individual spreadsheets
   (Col E != "Out"), sets Col BM = "To be picked" and Col BN = IE Email, and
   updates Cols F & G (Assigned / Completed) in IE - Assignment Schedule.
2. sync_manual_mis_and_history(): Records yesterday's per-IE counts into
   IE - Assignment History (gid=94668863) and rolls up Daily, Weekly (Mon-Sun
   clamped to month), and Monthly summaries into Manual Assignments - MIS (gid=317958520).
"""

import re
from datetime import datetime, timedelta
from common.pipeline_engine import get_gspread_client_General

SOURCE_SHEET_ID = "1UX93IIAloSeGB-pIedxQnHZgR-aCQRtGLqCmq-QsXiA"
SOURCE_TAB_NAME = "CF_IF_Engine_Database"
CONFIG_SHEET_ID = "1zdO4IhMNUNCVVA2P5fWKAHqKLsJfQvRXV2p-L7T7BRU"
CONFIG_TAB_NAME = "IE - Assignment Schedule"
BULK_TAB_GID = 241524115
HISTORY_TAB_GID = 94668863
MIS_SHEET_ID = "1-uaHr9ngDRKHHJp66DkvaVbLYHVw-vkrXcLC3FvCes0"
MANUAL_MIS_GID = 317958520


def _extract_sheet_id(link: str) -> str:
    m = re.search(r"/d/([a-zA-Z0-9_-]+)", link)
    if m:
        return m.group(1)
    return link if link and "/" not in link else ""


def _col(row: list, idx: int) -> str:
    return str(row[idx]).strip() if idx < len(row) and row[idx] is not None else ""


def route_manual_failures_to_ies() -> dict:
    """Route failed domains to eligible IEs' individual sheets and update Cols F & G."""
    gc = get_gspread_client_General()
    config_ss = gc.open_by_key(CONFIG_SHEET_ID)
    ie_ws = config_ss.worksheet(CONFIG_TAB_NAME)
    ie_rows = ie_ws.get_all_values()[1:]
    if not ie_rows:
        return {"status": "skipped", "reason": "no IEs"}

    ie_list = []
    for idx, r in enumerate(ie_rows, 2):
        email = _col(r, 1)
        can_disc = _col(r, 2).lower() == "yes"
        can_cpt = _col(r, 3).lower() == "yes"
        is_in = _col(r, 4).lower() != "out"
        sid = _extract_sheet_id(_col(r, 7))
        ie_list.append({
            "row_num": idx,
            "email": email,
            "can_disc": can_disc,
            "can_cpt": can_cpt,
            "is_in": is_in,
            "sheet_id": sid,
        })

    disc_ies = [ie for ie in ie_list if ie["email"] and ie["is_in"] and ie["can_disc"] and ie["sheet_id"]]
    cpt_ies = [ie for ie in ie_list if ie["email"] and ie["is_in"] and ie["can_cpt"] and ie["sheet_id"]]

    per_ie_buckets = {}  # { sheet_id: {"Discovery": [], "CPT": []} }

    # 1. Source: CF_IF_Engine_Database
    src_ws = gc.open_by_key(SOURCE_SHEET_ID).worksheet(SOURCE_TAB_NAME)
    src_rows = src_ws.get_all_values()[2:]
    d_idx = c_idx = 0
    for row in src_rows:
        domain = _col(row, 0)
        if not domain:
            continue
        padded = (row + [""] * 64)[:64]
        team = _col(padded, 62)
        if team in ("Discovery - Manual", "SR - Manual") and disc_ies:
            ie = disc_ies[d_idx % len(disc_ies)]
            d_idx += 1
            per_ie_buckets.setdefault(ie["sheet_id"], {"Discovery": [], "CPT": []})["Discovery"].append(
                padded + ["To be picked", ie["email"]]
            )
        elif team == "CPT - Manual" and cpt_ies:
            ie = cpt_ies[c_idx % len(cpt_ies)]
            c_idx += 1
            per_ie_buckets.setdefault(ie["sheet_id"], {"Discovery": [], "CPT": []})["CPT"].append(
                padded + ["To be picked", ie["email"]]
            )

    # 2. Source: Bulk Manual Cases - AutoAsign
    bulk_ws = config_ss.get_worksheet_by_id(BULK_TAB_GID)
    if bulk_ws:
        bulk_rows = bulk_ws.get_all_values()[2:]
        bd_idx = bc_idx = 0
        for row in bulk_rows:
            domain = _col(row, 0)
            if not domain:
                continue
            padded = (row + [""] * 64)[:64]
            team = _col(padded, 62)
            cpt_eligible = _col(padded, 54).upper() == "YES"
            is_cpt = team == "CPT - Manual" or (not team and cpt_eligible)
            if is_cpt and cpt_ies:
                ie = cpt_ies[bc_idx % len(cpt_ies)]
                bc_idx += 1
                per_ie_buckets.setdefault(ie["sheet_id"], {"Discovery": [], "CPT": []})["CPT"].append(
                    padded + ["To be picked", ie["email"]]
                )
            elif not is_cpt and disc_ies:
                ie = disc_ies[bd_idx % len(disc_ies)]
                bd_idx += 1
                per_ie_buckets.setdefault(ie["sheet_id"], {"Discovery": [], "CPT": []})["Discovery"].append(
                    padded + ["To be picked", ie["email"]]
                )

    # 3. Push to each IE's sheet & count Assigned / Completed
    stats_values = []
    routed_total = 0
    for ie in ie_list:
        if not ie["email"] or not ie["sheet_id"]:
            stats_values.append(["", ""])
            continue
        try:
            ie_ss = gc.open_by_key(ie["sheet_id"])
            assigned = 0
            completed = 0
            for tab_name in ("Discovery", "CPT"):
                ws = ie_ss.worksheet(tab_name)
                vals = ws.get_all_values()
                existing = {_col(r, 0).lower() for r in vals[1:] if _col(r, 0)}
                to_add = per_ie_buckets.get(ie["sheet_id"], {}).get(tab_name, [])
                fresh = [r for r in to_add if _col(r, 0).lower() not in existing]
                if fresh:
                    start_row = max(len(vals), 1) + 1
                    ws.update(range_name=f"A{start_row}", values=fresh, value_input_option="RAW")
                    routed_total += len(fresh)
                    vals.extend(fresh)
                for r in vals[1:]:
                    if _col(r, 0):
                        assigned += 1
                        if _col(r, 64).lower() == "done":
                            completed += 1
            stats_values.append([assigned, completed])
        except Exception:
            stats_values.append(["", ""])

    ie_ws.update(range_name=f"F2:G{len(stats_values) + 1}", values=stats_values, value_input_option="RAW")
    return {"status": "ok", "routed": routed_total}


def sync_manual_mis_and_history(date_str: str | None = None) -> dict:
    """Log yesterday's per-IE counts to IE - Assignment History and roll up Manual Assignments - MIS."""
    gc = get_gspread_client_General()
    config_ss = gc.open_by_key(CONFIG_SHEET_ID)
    ie_ws = config_ss.worksheet(CONFIG_TAB_NAME)
    history_ws = config_ss.get_worksheet_by_id(HISTORY_TAB_GID)

    target_dt = (datetime.now() - timedelta(days=1)).date() if not date_str else datetime.strptime(date_str, "%d-%m-%Y").date()
    target_dmy = target_dt.strftime("%d-%m-%Y")

    ie_rows = ie_ws.get_all_values()[1:]
    history_rows = []
    for r in ie_rows:
        email = _col(r, 1)
        sid = _extract_sheet_id(_col(r, 7))
        if not email or not sid:
            continue
        counts = [0] * 12  # industry, feed, sd, ld, name, fy, logo, addr, social, contact, assigned, completed
        try:
            ie_ss = gc.open_by_key(sid)
            for tab_name in ("Discovery", "CPT"):
                ws = ie_ss.worksheet(tab_name)
                for row in ws.get_all_values()[1:]:
                    if not _col(row, 0):
                        continue
                    counts[10] += 1
                    if _col(row, 64).lower() == "done":
                        counts[11] += 1
                    for idx_map, col_idx in enumerate((40, 44, 37, 38, 55, 56, 57, 58, 59, 60)):
                        if _col(row, col_idx):
                            counts[idx_map] += 1
        except Exception:
            pass
        history_rows.append([target_dmy, email] + counts)

    if history_rows:
        history_ws.append_rows(history_rows, value_input_option="RAW")

    # Roll up Daily, Weekly (Mon-Sun clamped to month), Monthly into Manual Assignments - MIS
    month_start = target_dt.replace(day=1)
    month_end = (target_dt.replace(month=target_dt.month + 1, day=1) - timedelta(days=1)) if target_dt.month < 12 else target_dt.replace(day=31)
    raw_ws = target_dt - timedelta(days=target_dt.weekday())
    week_start = max(month_start, raw_ws)
    week_end = min(month_end, raw_ws + timedelta(days=6))

    all_hist = history_ws.get_all_values()[1:]
    daily_map, weekly_map, monthly_map = {}, {}, {}
    for hr in all_hist:
        d_s, em = _col(hr, 0), _col(hr, 1).lower()
        if not d_s or not em:
            continue
        try:
            dv = datetime.strptime(d_s, "%d-%m-%Y").date()
        except ValueError:
            continue
        nums = [int(float(_col(hr, i) or 0)) for i in range(2, 14)]
        # Map to MIS columns: Assigned(10), Completed(11), Industry(0), Feed(1), SD/LD(2+3), Name(4), FY(5), Logo(6), Addr(7), Social(8), Contact(9)
        mis_nums = [nums[10], nums[11], nums[0], nums[1], nums[2] + nums[3], nums[4], nums[5], nums[6], nums[7], nums[8], nums[9]]
        if dv == target_dt:
            daily_map[em] = mis_nums
        if week_start <= dv <= week_end:
            weekly_map[em] = [a + b for a, b in zip(weekly_map.get(em, [0] * 11), mis_nums)]
        if month_start <= dv <= month_end:
            monthly_map[em] = [a + b for a, b in zip(monthly_map.get(em, [0] * 11), mis_nums)]

    mis_ws = gc.open_by_key(MIS_SHEET_ID).get_worksheet_by_id(MANUAL_MIS_GID)
    mis_vals = mis_ws.get_all_values()
    updates = []
    for section_map, start_row in ((daily_map, 4), (weekly_map, 23), (monthly_map, 42)):
        block = []
        for offset in range(15):
            r_idx = start_row - 1 + offset
            if r_idx >= len(mis_vals):
                break
            em = _col(mis_vals[r_idx], 1).lower()
            block.append(section_map.get(em, [0] * 11))
        if block:
            updates.append({"range": f"C{start_row}:M{start_row + len(block) - 1}", "values": block})

    if updates:
        mis_ws.batch_update(updates, value_input_option="RAW")

    return {"status": "ok", "date": target_dmy, "ies_logged": len(history_rows)}
