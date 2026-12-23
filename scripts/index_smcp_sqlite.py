#!/usr/bin/env python3
"""
One-time idempotent SQLite index migration for `smcp_lookup.sqlite3` (4.53M rows).

Adds indexed `root_domain` and `linkedin_slug` columns to the `lookup` table and
enables WAL mode + ANALYZE so website/LinkedIn lookups execute as <0.5 ms B-tree
index seeks instead of 3-8s 1.5 GB full-table LIKE scans.

Usage:
    python3 scripts/index_smcp_sqlite.py [--db /path/to/smcp_lookup.sqlite3]
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, Any
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

_MULTI_PART_TLDS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk",
    "co.in", "net.in", "org.in", "ac.in",
    "com.au", "net.au", "org.au",
    "com.br", "com.mx", "com.sg", "com.hk",
    "co.jp", "co.kr", "co.za", "co.nz",
}

_LI_SLUG_RE = re.compile(r"linkedin\.com/company/([^/?#]+)", re.IGNORECASE)


def extract_root_domain(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if "://" in s:
        host = urlparse(s).hostname or ""
    else:
        host = s.split("/")[0].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    last_two = ".".join(parts[-2:])
    if last_two in _MULTI_PART_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last_two


def extract_linkedin_slug(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    m = _LI_SLUG_RE.search(s)
    if not m:
        return ""
    return m.group(1).strip().strip("/")


def index_smcp_database(db_path: str, batch_size: int = 50000) -> Dict[str, Any]:
    """Idempotently adds and indexes `root_domain` and `linkedin_slug` on `lookup`."""
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError(f"SQLite database not found: {p}")

    t0 = time.monotonic()
    conn = sqlite3.connect(str(p), timeout=60.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-64000")
        conn.execute("PRAGMA temp_store=MEMORY")

        cur = conn.cursor()
        cols = {row[1] for row in cur.execute("PRAGMA table_info(lookup)").fetchall()}
        if not cols:
            raise RuntimeError("Table `lookup` does not exist in target SQLite database.")

        added_cols = []
        if "root_domain" not in cols:
            conn.execute("ALTER TABLE lookup ADD COLUMN root_domain TEXT")
            added_cols.append("root_domain")
        if "linkedin_slug" not in cols:
            conn.execute("ALTER TABLE lookup ADD COLUMN linkedin_slug TEXT")
            added_cols.append("linkedin_slug")
        if added_cols:
            conn.commit()

        # Backfill only rows where root_domain IS NULL or linkedin_slug IS NULL
        total_updated = 0
        last_rowid = 0
        while True:
            rows = cur.execute(
                "SELECT rowid, domain, website, linkedin_url FROM lookup "
                "WHERE rowid > ? AND (root_domain IS NULL OR linkedin_slug IS NULL) "
                "ORDER BY rowid LIMIT ?",
                (last_rowid, batch_size),
            ).fetchall()
            if not rows:
                break
            updates = []
            for rowid, dom, site, li_url in rows:
                last_rowid = rowid
                rd = extract_root_domain(site or dom)
                slug = extract_linkedin_slug(li_url)
                updates.append((rd, slug, rowid))
            conn.executemany(
                "UPDATE lookup SET root_domain = ?, linkedin_slug = ? WHERE rowid = ?",
                updates,
            )
            conn.commit()
            total_updated += len(updates)
            if total_updated % 250000 == 0:
                print(f"[index_smcp_sqlite] Backfilled {total_updated:,} rows in {time.monotonic() - t0:.1f}s...", flush=True)

        conn.execute("CREATE INDEX IF NOT EXISTS idx_lookup_root_domain ON lookup(root_domain)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lookup_li_slug ON lookup(linkedin_slug)")
        conn.execute("ANALYZE")
        conn.commit()

        indexes = {row[1] for row in cur.execute("PRAGMA index_list(lookup)").fetchall()}
        elapsed = round(time.monotonic() - t0, 2)
        return {
            "db_path": str(p),
            "added_columns": added_cols,
            "rows_backfilled": total_updated,
            "root_domain_indexed": "idx_lookup_root_domain" in indexes,
            "linkedin_slug_indexed": "idx_lookup_li_slug" in indexes,
            "elapsed_sec": elapsed,
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Add B-tree indexes to smcp_lookup.sqlite3")
    parser.add_argument(
        "--db",
        default=str(ROOT_DIR / "smcp_lookup.sqlite3"),
        help="Path to smcp_lookup.sqlite3 (default: <repo>/smcp_lookup.sqlite3)",
    )
    parser.add_argument("--batch-size", type=int, default=50000)
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"[index_smcp_sqlite] Database not found at {args.db}; skipping.", flush=True)
        return 0
    stats = index_smcp_database(args.db, batch_size=args.batch_size)
    print(f"[index_smcp_sqlite] Done: {stats}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
