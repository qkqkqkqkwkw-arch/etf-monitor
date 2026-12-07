#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch public ETF dashboard tables from WorkBuddy into static JSON files for GitHub Pages."""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_URL = "https://www.workbuddy.link/space/api/page/share/database/query"
PAGE_ID = "ffC49Y2bs3mh8E8SIPaifi"
DAILY_DB = "6dF7CR0cJll8IDp5tObuzF"
COT_DB = "jDyCXGWy3hbMbHl7nzSta9"


def post_query(database_id, page_size=200, retries=3):
    payload = {
        "databaseId": database_id,
        "sorts": [{"property": "日期", "direction": "descending"}],
        "pageSize": page_size,
        "startCursor": None,
        "pageId": PAGE_ID,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "etf-monitor-pages-sync/1.0",
    }

    last_err = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(API_URL, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            if parsed.get("code") != 0:
                raise RuntimeError(f"API error for {database_id}: {parsed.get('msg') or parsed}")
            results = (parsed.get("data") or {}).get("results") or []
            if not results:
                raise RuntimeError(f"Empty results returned for {database_id}")
            return results
        except Exception as exc:
            last_err = exc
            print(f"[warn] attempt {attempt}/{retries} failed for {database_id}: {exc}", file=sys.stderr)
            if attempt < retries:
                time.sleep(attempt * 2)
    raise RuntimeError(f"Failed to fetch {database_id}: {last_err}")


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))


def main():
    parser = argparse.ArgumentParser(description="Sync WorkBuddy ETF tables to static JSON.")
    parser.add_argument("--out", required=True, help="Output directory for JSON files")
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    synced_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    daily = post_query(DAILY_DB, page_size=200)
    cot = post_query(COT_DB, page_size=200)

    write_json(os.path.join(args.out, "daily.json"), {"syncedAt": synced_at, "results": daily})
    write_json(os.path.join(args.out, "daily-30.json"), {"syncedAt": synced_at, "results": daily[:30]})
    write_json(os.path.join(args.out, "cot.json"), {"syncedAt": synced_at, "results": cot})
    write_json(
        os.path.join(args.out, "meta.json"),
        {
            "syncedAt": synced_at,
            "dailyCount": len(daily),
            "dailyLatest": str((daily[0] or {}).get("日期", ""))[:10],
            "cotCount": len(cot),
            "cotLatest": str((cot[0] or {}).get("日期", ""))[:10],
        },
    )

    print(
        f"Synced daily={len(daily)} (latest={str(daily[0].get('日期', ''))[:10]}), "
        f"cot={len(cot)} (latest={str(cot[0].get('日期', ''))[:10]}) -> {args.out}"
    )


if __name__ == "__main__":
    main()
