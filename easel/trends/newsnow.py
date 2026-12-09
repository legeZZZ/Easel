"""Adapt NewsNow's public source API to Easel's trend collector contract."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from easel.trends.builtin import fetch_json
from easel.trends.protocol import MAX_ITEMS, CollectorError, source_summary, validate_payload, web_url

DEFAULT_URL = "https://newsnow.busiyi.world/api/s"


def _date(value: object) -> str | None:
    if type(value) not in (int, float) or value <= 0:
        return None
    try:
        seconds = value / 1000 if value >= 10**11 else value
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def parse_newsnow(value: object) -> dict:
    if not isinstance(value, dict) or value.get("status") not in ("success", "cache"):
        raise CollectorError("invalid_response")
    rows = value.get("items")
    if not isinstance(rows, list):
        raise CollectorError("invalid_response")
    items = []
    for rank, row in enumerate(rows[:MAX_ITEMS], 1):
        if not isinstance(row, dict) or not isinstance(row.get("title"), str) or not row["title"].strip():
            continue
        try:
            url = web_url(row.get("url"), optional=True)
        except CollectorError:
            url = ""
        item = {"title": row["title"][:1000], "url": url, "published_at": _date(row.get("pubDate")), "rank": rank}
        extra = row.get("extra")
        if isinstance(extra, dict) and (summary := source_summary(extra.get("hover"))):
            item["summary"] = summary
        if type(row.get("id")) in (str, int) and str(row["id"]).strip():
            item["id"] = str(row["id"])[:512]
        items.append(item)
    if rows and not items:
        raise CollectorError("invalid_response")
    return validate_payload({"version": 1, "fetched_at": _date(value.get("updatedTime")), "items": items})


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    try:
        base = web_url(os.environ.get("EASEL_NEWSNOW_URL", DEFAULT_URL))
        separator = "&" if "?" in base else "?"
        payload = parse_newsnow(fetch_json(base + separator + urlencode({"id": sys.argv[1]})))
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except (OSError, ValueError, CollectorError):
        print("NewsNow source unavailable", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
