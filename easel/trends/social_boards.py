"""Public ranked boards with a known snapshot time or a first-party collection time."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from easel.trends.builtin import fetch_json
from easel.trends.protocol import CollectorError, MAX_ITEMS, source_summary, validate_payload, web_url

BOARD_URLS = {
    "baidu": "https://top.baidu.com/api/board?platform=pc&tab=realtime",
    "douyin": "https://aweme.snssdk.com/aweme/v1/hot/search/list/",
    "toutiao": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
    "zhihu": "https://api.zhihu.com/topstory/hot-list?limit=50",
    "xiaohongshu": "https://solarhell.github.io/hot-search-crawler/latest.json",
}
CHINA_TIME = timezone(timedelta(hours=8))


def _board_time(value: str, pattern: str) -> str:
    return datetime.strptime(value, pattern).replace(tzinfo=CHINA_TIME).astimezone(timezone.utc).isoformat()


def parse_board(platform: str, response: dict, collected_at: str) -> dict:
    fetched_at = collected_at
    if platform == "baidu" and response.get("success") is True:
        card = next(card for card in response["data"]["cards"] if card.get("component") == "hotList")
        rows = card["content"]
        fields = "word", "rawUrl", "query"
    elif platform == "douyin" and response.get("status_code") == 0:
        board = response["data"]
        fetched_at = _board_time(board["active_time"], "%Y-%m-%d %H:%M:%S")
        rows = board["word_list"]
        fields = "word", "", ""
    elif platform == "toutiao" and response.get("status") == "success":
        request_time = response.get("impr_id", "")[:14]
        if request_time.isdigit():
            fetched_at = _board_time(request_time, "%Y%m%d%H%M%S")
        rows = response["data"]
        fields = "Title", "Url", "QueryWord"
    elif platform == "zhihu":
        raw_rows = response["data"]
        if not isinstance(raw_rows, list):
            raise CollectorError("invalid_response")
        rows = []
        for position, row in enumerate(raw_rows, 1):
            target = row.get("target") if isinstance(row, dict) else None
            if isinstance(target, dict):
                rows.append({**target, "rank": position, "summary": row.get("excerpt") or target.get("excerpt")})
        fields = "title", "url", ""
    elif platform == "xiaohongshu":
        board = next(board for board in response["boards"] if board.get("platform") == platform)
        if board.get("ok") is not True:
            raise CollectorError("http_failed")
        fetched_at, rows = board["fetched_at"], board["items"]
        fields = "title", "url", ""
    else:
        raise CollectorError("invalid_response")
    if not isinstance(rows, list):
        raise CollectorError("invalid_response")

    title_field, url_field, alias_field = fields
    items = []
    for position, row in enumerate(rows[:MAX_ITEMS], 1):
        if not isinstance(row, dict) or not isinstance(row.get(title_field), str) or not row[title_field].strip():
            continue
        title, url = row[title_field], row.get(url_field)
        rank = row.get("position" if platform == "douyin" else "rank", position)
        if type(rank) is not int or not 1 <= rank <= MAX_ITEMS:
            rank = position
        if platform == "douyin":
            identifier = str(row.get("sentence_id", ""))
            url = "https://www.douyin.com/hot/" + identifier if identifier.isascii() and identifier.isdigit() else (
                "https://www.douyin.com/search/" + quote(title, safe=""))
        elif platform == "baidu":
            url = url or row.get("url")
            identifier = url
        elif platform == "toutiao":
            identifier = row.get("ClusterIdStr") or row.get("ClusterId")
        elif platform == "zhihu":
            identifier = row.get("id")
            if str(identifier).isdigit() and row.get("type") == "question":
                url = f"https://www.zhihu.com/question/{identifier}"
        else:
            identifier = None
        try:
            url = web_url(url, optional=True)
        except CollectorError:
            url = ""
        item = {"title": title, "url": url, "rank": rank}
        if platform == "baidu" and (summary := source_summary(row.get("desc"))):
            item["summary"] = summary
        if platform == "zhihu" and (summary := source_summary(row.get("summary"))):
            item["summary"] = summary
        if type(identifier) in (str, int) and str(identifier).strip():
            item["id"] = str(identifier)[:512]
        alias = row.get(alias_field)
        if isinstance(alias, str) and alias.strip() and alias.strip() != title.strip():
            item["aliases"] = [alias]
        items.append(item)
    if not items:
        raise CollectorError("invalid_response")
    return validate_payload({"version": 1, "fetched_at": fetched_at, "items": items})


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in BOARD_URLS:
        return 2
    platform = sys.argv[1]
    try:
        response = fetch_json(BOARD_URLS[platform])
        payload = parse_board(platform, response, datetime.now(timezone.utc).isoformat())
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError, CollectorError):
        print(f"{platform} board unavailable", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
