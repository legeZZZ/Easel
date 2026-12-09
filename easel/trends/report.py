"""Render a current hotspot snapshot as source-attributed Markdown."""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit, urlunsplit

from .editorial import editorial_topics

BEIJING_TIME = timezone(timedelta(hours=8))
STATUS = {"fresh": "近期数据", "stale": "榜单过期", "error": "采集失败", "pending": "待采集"}
TIME_BASIS = {"snapshot": "榜单时间", "collected": "采集时间"}


def _plain(value: str) -> str:
    return " ".join(re.sub(r"</?[a-zA-Z][^>]*>", "", html.unescape(value)).split())


def _text(value: str) -> str:
    value = html.escape(_plain(value), quote=False)
    return re.sub(r"([\\`*_\[\]|#!])", r"\\\1", value)


def _time(value: float | None) -> str:
    return datetime.fromtimestamp(value, BEIJING_TIME).isoformat(timespec="seconds") if value is not None else "暂无"


def _link(value: str) -> str:
    if not value:
        return "暂无"
    parsed = urlsplit(value)
    if parsed.hostname in ("toutiao.com", "www.toutiao.com") and re.fullmatch(r"/trending/\d+/?", parsed.path):
        value = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    url = quote(value, safe=":/?#[]@!$&'()*+,;=%-._~")
    return f"[查看平台条目](<{url}>)"


def _overview(signals: list[dict]) -> tuple[str, str]:
    for signal in signals:
        summary = _plain(signal.get("summary", ""))
        if not summary or summary == _plain(signal["title"]):
            continue
        sentences = re.findall(r"[^。！？!?]+[。！？!?]*", summary)
        if not sentences:
            continue
        excerpt = "".join(sentences[:2]).strip()
        if len(excerpt) > 320:
            excerpt = sentences[0].strip() if len(sentences[0].strip()) <= 320 else excerpt[:320] + "…"
        return _text(excerpt), f"{_text(signal['label'])}条目摘要节录"

    titles = {}
    for signal in signals:
        titles.setdefault(_plain(signal["title"]), signal["label"])
    excerpt = "".join(f"{_text(label)}列出话题「{_text(title)}」。" for title, label in list(titles.items())[:2])
    return excerpt, "原榜标题"


def render_markdown(snapshot: dict) -> str:
    sources = {source["id"]: source for source in snapshot["sources"]}
    events = snapshot["events"]
    minutes = snapshot["freshness_seconds"] // 60
    lines = [
        "# 实时社会热点", "",
        f"- **最近检查（北京时间）** {_time(snapshot['checked_at'])}",
        f"- **榜单时效窗口** {minutes} 分钟",
        f"- **参与排名** {snapshot['fresh_sources']}/{len(sources)} 个榜单",
        f"- **本次输出** {len(events)} 条，目前共有 {snapshot['event_count']} 条在榜话题",
        "- **排序口径** 按同时在榜的平台数、最佳名次和升幅排序。",
        "- **概述口径** 优先节录榜单条目摘要，其余依据原榜标题。",
    ]
    candidates = editorial_topics(events)
    if events:
        lines.extend(("", "## 健康保险与健康生活选题", ""))
        for direction in ("健康保险", "健康生活"):
            count = sum(topic["direct"] and topic["direction"] == direction for topic in candidates)
            lines.append(f"- **{direction}直接相关** {count} 条")
        if candidates:
            lines.extend(("", "| 综合排名 | 热点 | 方向 | 相关性 | 榜单命中依据 | 可写角度 |",
                          "| ---: | --- | --- | --- | --- | --- |"))
            for topic in candidates:
                relevance = "直接相关" if topic["direct"] else "延伸角度"
                lines.append(f"| {topic['rank']} | {_text(topic['title'])} | {topic['direction']} | {relevance} | "
                             f"{_text(topic['platform'])}「{_text(topic['keyword'])}」 | {topic['angle']} |")
    lines.extend((
        "", "## 榜单状态", "",
        "| 平台 | 状态 | 数据时间（北京时间） | 时间口径 |",
        "| --- | --- | --- | --- |",
    ))
    for source in sources.values():
        basis = TIME_BASIS[source["time_basis"]] if source["data_at"] else "暂无"
        lines.append(f"| {_text(source['label'])} | {STATUS[source['status']]} | {_time(source['data_at'])} | {basis} |")
    if not events:
        lines.extend(("", "## 当前热点", "", f"近 {minutes} 分钟内暂无可用的在榜话题。"))

    for event in events:
        signals = event["signals"]
        overview, basis = _overview(signals)
        lines.extend((
            "", f"## {event['overall_rank']:02d}. {_text(event['title'])}", "",
            f"- **事件 ID** {event['id']}",
            f"- **在榜平台数** {event['source_count']}",
            "", "### 事件概述", "", f"> {overview}", "", f"**概述依据** {basis}",
            "", "### 热点来源", "",
            "| 平台 | 名次 | 升幅 | 数据时间（北京时间） | 时间口径 | 原榜标题 | 来源链接 |",
            "| --- | ---: | ---: | --- | --- | --- | --- |",
        ))
        for signal in signals:
            basis = TIME_BASIS[sources[signal["source"]]["time_basis"]]
            gain = f"+{signal['rank_gain']}" if signal["rank_gain"] else "—"
            lines.append(f"| {_text(signal['label'])} | {signal['rank']} | {gain} | {_time(signal['data_at'])} | "
                         f"{basis} | {_text(signal['title'])} | {_link(signal['url'])} |")
    return "\n".join(lines) + "\n"


def render_archived_markdown(data: dict) -> str:
    lines = ["# 热点小时快照", "", f"- **查询窗口（UTC，含起点）** {data['from']}",
             f"- **查询窗口（UTC，不含终点）** {data['to']}",
             f"- **查询时刻（UTC）** {data['as_of']}", f"- **每平台上限** {data['per_platform_limit']} 条"]
    if data["next_before"] is not None:
        lines.append(f"- **下一页** `before={data['next_before']}`")
    if not data["snapshots"]:
        lines.extend(("", "该时段暂无已完成的小时快照。"))
    for snapshot in data["snapshots"]:
        lines.extend(("", f"## {snapshot['scheduled_at']}（UTC）", "", f"- **快照 ID** `{snapshot['id']}`",
                      f"- **采集完成（UTC）** {snapshot['captured_at']}"))
        for source in snapshot["platforms"]:
            data_time = source["data_at"] or "暂无"
            lines.extend(("", f"### {_text(source['label'])}", "", f"- **平台 ID** `{source['platform']}`",
                          f"- **数据来源** {_text(source['provider'])} · {_link(source['board_url'])}",
                          f"- **榜单状态** {STATUS[source['status']]} · {TIME_BASIS[source['time_basis']]} {data_time}"))
            for item in source["items"]:
                overview, basis = _overview([{**item, "label": source["label"]}])
                lines.extend(("", f"- **第 {item['rank']} 名** {_text(item['title'])} · 话题 ID `{item['topic_id']}` · {_link(item['url'])}",
                              f"  - **事件概述** {overview}", f"  - **概述依据** {basis}"))
    return "\n".join(lines) + "\n"
