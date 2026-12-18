"""Team-visible lifetime performance of works published in a Shanghai date window."""
from __future__ import annotations

import csv
import io
import time
from collections import defaultdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query

from .archive import iso
from .desk import DeskError, EditorialDesk
from .matrix_dashboard import (
    SHANGHAI, PositiveID, TimeRange, avg_optional, load_visible_matrix_data,
    normalize_platform_filter, resolve_matrix_window, serialize_work_for_api, weighted_ctr_pct,
)
from .funnel_diagnosis import (
    STEPS, Diagnosis, Dimension, Stage, paired, previous_window, ratio, recommendations,
)
from .orgs import PLATFORM_LABELS, PLATFORMS_ORDER, effective_org_scope, is_hq_actor, sanitize_csv_cell

STAGES = {"impressions": "曝光", "views": "观看", "interactions": "共同互动", "followers_gained": "作品涨粉"}
TYPES = {"all": "全部载体", "image_text": "图文", "video": "视频"}


def summarize(accounts, works):
    published = len({w["account_id"] for w in works})
    timestamps = [a["last_sync_ts"] for a in accounts if a["last_sync_ts"] is not None]
    deltas = [a["delta"] for a in accounts if a["delta"] is not None]
    result = {
        "account_count": len(accounts), "published_accounts": published,
        "published_pct": ratio(published, len(accounts)), "posts": len(works),
        "posts_per_publisher": ratio(len(works), published, 1),
        "synced_accounts": len(timestamps), "synced_pct": ratio(len(timestamps), len(accounts)),
        "stale_accounts": sum(a["sync_stale"] and a["has_data"] for a in accounts),
        "last_sync_at": iso(max(timestamps, default=None)),
        "account_net_fans": sum(deltas) if deltas else None, "snapshot_accounts": len(deltas),
        "legacy_posts": sum(bool(w.get("legacy_report")) for w in works),
        "sources": sorted({w["source"] for w in works} |
                          ({"report_import"} if any(w.get("supplemented") for w in works) else set())),
        "coverage": {},
    }
    for key in STAGES:
        values = [w[key] for w in works if w[key] is not None]
        result[key] = sum(values) if values else None
        result["coverage"][key] = {"count": len(values), "pct": ratio(len(values), len(works))}
    result["views_per_post"] = ratio(result["views"], result["coverage"]["views"]["count"], 1)
    result["rates"] = {
        "view_exposure_pct": paired(works, "views", "impressions"),
        "interaction_pct": paired(works, "interactions", "views"),
        "followers_per_1000": paired(works, "followers_gained", "views", 1000),
    }
    return result


def platform_metrics(platform, works):
    def total(key):
        vals = [w[key] for w in works if w[key] is not None]
        return sum(vals) if vals else None

    if platform == "wechat_channels":
        return {"recommends": total("recommends"), "share_pct": paired(works, "shares", "views")["value"],
                "likes": total("likes")}
    if platform == "xiaohongshu":
        return {"ctr_pct": weighted_ctr_pct(works), "collect_pct": paired(works, "collects", "views")["value"]}
    metrics = {"completion_pct": avg_optional(works, "completion_rate_pct", only_video=True),
               "avg_watch_sec": avg_optional(works, "avg_watch_sec", only_video=True)}
    if platform == "douyin":
        metrics.update(five_sec_pct=avg_optional(works, "five_sec_rate_pct", only_video=True),
                       collects=total("collects"))
    return metrics


def ranked(rows):
    return sorted(rows, key=lambda r: (r["views"] is None, -(r["views"] or 0)))


def grouped(accounts, works, key):
    members, posts = defaultdict(list), defaultdict(list)
    for a in accounts:
        members[a[key]].append(a)
    for w in works:
        posts[w[key]].append(w)
    return members, posts


def overview(data: Diagnosis):
    scope, accounts, works = data.scope, data.accounts, data.current
    org_checks = data.group_comparisons("org")
    platform_checks = data.group_comparisons("platform")
    overall = summarize(accounts, works)
    organizations = []
    members, posts = grouped(accounts, works, "org")
    for org, group in members.items():
        row = {"org": org, "diagnosis": org_checks.get(org), **summarize(group, posts[org])}
        if scope["national"]:
            row["contribution_pct"] = ratio(row["views"], overall["views"])
        organizations.append(row)
    platforms = []
    members, posts = grouped(accounts, works, "platform")
    for platform in PLATFORMS_ORDER:
        if scope["platform"] not in ("all", platform):
            continue
        platforms.append({"platform": platform, "label": PLATFORM_LABELS[platform],
                          **summarize(members[platform], posts[platform]), "diagnosis": platform_checks.get(platform),
                          "native": platform_metrics(platform, posts[platform])})
    return {"scope": scope, "overall": overall, "diagnosis": data.overall, "by_org": ranked(organizations), "by_platform": platforms}


def account_rows(data: Diagnosis, *, diagnostics=False):
    accounts, works = data.accounts, data.current
    checks = data.group_comparisons("account") if diagnostics else {}
    posts = defaultdict(list)
    for w in works:
        posts[w["account_id"]].append(w)
    return ranked([{"id": a["id"], "name": a["name"], "org": a["org"], "platform": a["platform"],
                    "diagnosis": checks.get(a["id"]), **summarize([a], posts[a["id"]])} for a in accounts])


def matrix_funnel_router(desk: EditorialDesk, account_dep):
    router = APIRouter(prefix="/matrix-dashboard/funnel")

    def selection(
        time_range: TimeRange = "30d", start_date: str | None = None, end_date: str | None = None,
        org: str | None = None, platform: str | None = None,
        content_type: Literal["all", "video", "image_text"] = "all",
        account_id: PositiveID | None = None, actor: dict = Depends(account_dep),
    ):
        now = time.time()
        start, end, _, label = resolve_matrix_window(time_range, start_date, end_date, now)
        code = normalize_platform_filter(platform)
        effective = effective_org_scope(actor, org)
        prev_start, prev_end = previous_window(start, end, time_range)
        with desk.archive.connect() as db:
            db.execute("BEGIN")  # One read snapshot for works, visibility and account deltas.
            # The caller's organization boundary applies even to the anonymous peer pool.
            # Filter the target separately so authorized other accounts can serve as peers.
            _, visible, works = load_visible_matrix_data(
                db, actor, platform_code=code, now_ts=now, funnel=True,
            )
            accounts = [a for a in visible if (effective is None or a["org"] == effective)
                        and (account_id is None or a["id"] == account_id)]
            if account_id is not None and not accounts:
                raise DeskError("未找到该矩阵账号或不在当前筛选权限内", 404)
            for a in accounts:
                logs = db.execute("""
                    SELECT followers_count FROM desk_account_follower_logs
                    WHERE publishing_account_id=? AND observed_day BETWEEN ? AND ? ORDER BY observed_day
                """, (a["id"], start.isoformat(), end.isoformat())).fetchall()
                a["delta"] = logs[-1][0] - logs[0][0] if len(logs) >= 2 else None
        if content_type != "all":
            works = [w for w in works if w["content_type"] == content_type]
        ids = {a["id"] for a in accounts}
        pool = [w for w in works if not w.get("undated") and start <= w["pub_day"] <= end]
        current = [w for w in pool if w["account_id"] in ids]
        previous = [w for w in works if prev_start and not w.get("undated") and w["account_id"] in ids
                    and prev_start <= w["pub_day"] <= prev_end]
        scope = {
            "previous_start": prev_start and prev_start.isoformat(),
            "previous_end": prev_end and prev_end.isoformat(),
            "org": effective or "all", "platform": code or "all", "content_type": content_type,
            "account_id": account_id, "account_name": accounts[0]["name"] if account_id else None,
            "national": is_hq_actor(actor) and effective is None and account_id is None,
            "start_day": start.isoformat(), "end_day": end.isoformat(), "period_label": label,
            "generated_at": datetime.fromtimestamp(now, SHANGHAI).isoformat(timespec="seconds"),
            "undated_posts": sum(bool(w.get("undated")) for w in works if w["account_id"] in ids),
        }
        return Diagnosis(scope, accounts, current, previous, pool)

    @router.get("")
    def get_funnel(data=Depends(selection)):
        return overview(data)

    @router.get("/diagnosis")
    def diagnose(stage: Stage, dimension: Dimension = "org", offset: int = Query(0, ge=0),
                 limit: int = Query(25, ge=1, le=200), data=Depends(selection)):
        return data.detail(stage, dimension, offset, limit)

    @router.get("/details")
    def details(dimension: Literal["account", "content"] = "account",
                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
                data=Depends(selection)):
        if dimension == "account":
            rows = account_rows(data)
            items = rows[offset:offset+limit]
        else:
            rows = ranked(data.current)
            items = [serialize_work_for_api(w) for w in rows[offset:offset+limit]]
        return {"scope": data.scope, "dimension": dimension, "total": len(rows), "items": items,
                "offset": offset, "limit": limit}

    @router.get("/export")
    def export(stage: Stage | None = None, dimension: Dimension | None = None,
               data=Depends(selection), actor: dict = Depends(account_dep)):
        report = build_report(data, stage, dimension)
        with desk.write() as db:
            desk.activity(db, actor["id"], "matrix_funnel_export")
        return report

    return router


def build_report(data: Diagnosis, selected_stage=None, dimension=None):
    board = overview(data)
    s, total = board["scope"], board["overall"]
    scope_name = s["org"] if s["org"] != "all" else "全国矩阵"
    if s["account_id"] is not None:
        scope_name = data.accounts[0]["org"]
    period = f'{s["start_day"]} 至 {s["end_day"]}'
    selection = " · ".join(filter(None, [scope_name, PLATFORM_LABELS.get(s["platform"], "四平台"),
                                        TYPES[s["content_type"]], s["account_name"]]))

    def fmt(value, suffix=""):
        if value is None:
            return "—"
        return f"{value:,}{suffix}" if isinstance(value, int) else f"{value:,.2f}{suffix}"

    rates = total["rates"]
    lines = [
        "【MCN 矩阵经营简报】", f'{selection} · {s["period_label"]}（{period}）',
        f'生成时间 {s["generated_at"]}，按发布日期统计作品截至最近同步的累计表现。',
        f'登记 {total["account_count"]} 个账号，{total["published_accounts"]} 个账号发布 {total["posts"]} 篇作品。',
        f'曝光 {fmt(total["impressions"])}，观看 {fmt(total["views"])}，篇均观看 {fmt(total["views_per_post"])}，'
        f'观看曝光比 {fmt(rates["view_exposure_pct"]["value"], "%")}。',
        f'共同互动 {fmt(total["interactions"])}，互动率 {fmt(rates["interaction_pct"]["value"], "%")}，'
        f'作品涨粉 {fmt(total["followers_gained"])}，千次观看涨粉 {fmt(rates["followers_per_1000"]["value"])}。',
        f'账号快照净增粉 {fmt(total["account_net_fans"])}（{total["snapshot_accounts"]} 个账号有可比快照）。',
        "指标覆盖率  " + " · ".join(f'{label} {fmt(total["coverage"][key]["pct"], "%")}'
                                for key, label in STAGES.items()),
    ]
    if s["national"]:
        top = [f'{r["org"]} {fmt(r["contribution_pct"], "%")}' for r in board["by_org"] if r["views"]][:3]
        if top:
            lines.append("观看贡献领先机构  " + "、".join(top))
    for row in board["by_platform"]:
        if row["account_count"]:
            lines.append(f'{row["label"]}  观看 {fmt(row["views"])}，共同互动率 '
                         f'{fmt(row["rates"]["interaction_pct"]["value"], "%")}。')
    for row in board["by_org"]:
        missing = row["account_count"] - row["synced_accounts"]
        if missing or row["stale_accounts"]:
            lines.append(f'{row["org"]}待跟进  未同步 {missing} 个账号，超过24小时未更新 {row["stale_accounts"]} 个。')
    if total["legacy_posts"]:
        lines.append(f'含 {total["legacy_posts"]} 篇旧报表作品，未知零值未计入，请重新导入确认。')
    if s["undated_posts"]:
        lines.append(f'另有 {s["undated_posts"]} 篇缺少发布日期，未计入本期。')
    lines.append("共同互动为赞、评、分享之和。比率只使用两项指标均有效的作品，— 表示数据不足。")

    diagnostic = board["diagnosis"]
    focus = selected_stage or diagnostic["selected"]
    stage = diagnostic["steps"][focus]
    dimension = dimension or ("org" if s["national"] else "content" if s["account_id"] else "account")
    sources = [r for r in data.attribution(focus, dimension) if (r["gap"] or 0) > 0][:3]
    advice = recommendations(data, focus)
    lines.extend(["", f'上期对照 {s["previous_start"] or "—"} 至 {s["previous_end"] or "—"}，不同发布批次的累计观察时长可能不同。'])
    for step in diagnostic["steps"].values():
        change = fmt(step["change_pp"], " 个百分点")
        extra = "辅助指标" if step["stage"] == "view_follow" else f'衰减 {fmt(step["decay_pct"], "%")}'
        extra = step["note"] or extra
        lines.append(f'{step["label"]}  数量比 {fmt(step["value"], "%")}，{extra}，'
                     f'上期 {fmt(step["previous_pct"], "%")}，同类 {fmt(step["peer_pct"], "%")}，'
                     f'变化 {change}，{step["status_label"]}（{step["count"]} 篇）。')
    if diagnostic["largest"]:
        lines.append(f'衰减最大  {STEPS[diagnostic["largest"]][0]}')
    if diagnostic["priority"]:
        lines.append("优先优化  " + STEPS[diagnostic["priority"]][0])
    dim_label = {"org": "机构", "platform": "平台", "account": "账号", "content": "作品"}[dimension]
    lines.append(f'本次归因  {stage["label"]} · 按{dim_label}')
    if sources:
        lines.append("估算正缺口贡献  " + "、".join(
            f'{r["name"]} {fmt(r["contribution_pct"], "%")}（缺口 {fmt(r["gap"])}）' for r in sources))
    for item in advice:
        lines.append(f'建议  {item["action"]}。复测 {item["metric"]}（{item["period"]}）。')
    lines.append("各段独立配对。互动至涨粉为数量比，估算缺口不代表真实流失人数。")

    buf = io.StringIO()
    writer = csv.writer(buf)
    header = ["统计范围", "发布日期", "生成时间", "维度", "机构", "平台", "账号ID", "账号",
              "登记账号", "发布账号", "发布占比(%)", "作品数", "每发布账号作品数", "篇均观看",
              "已同步账号", "同步率(%)", "超24小时未更新", "最近同步时间", "账号快照净增粉",
              "快照可比账号数", "旧报表作品数", "数据来源"]
    if s["national"]:
        header.append("全国观看贡献率(%)")
    for label in STAGES.values():
        header.extend([label, label + "有效作品数", label + "覆盖率(%)"])
    for label in ("观看曝光比(%)", "共同互动率(%)", "千次观看涨粉"):
        header.extend([label, label + "配对作品数", label + "分子", label + "分母"])
    header.extend(["上期起始", "上期结束", "优先优化", "最大衰减", "本次归因", "重点建议", "主要影响来源"])
    for label, _, _ in STEPS.values():
        header.extend([label + suffix for suffix in ("数量比(%)", "衰减(%)", "上期(%)", "同类(%)", "环比(pp)",
                                                    "估算缺口", "超出参考量", "参考来源", "诊断", "配对篇数", "配对覆盖(%)", "说明")])
    writer.writerow(header)

    def write_row(dim, row):
        cells = [selection, period, s["generated_at"], dim, row.get("org", ""),
                 PLATFORM_LABELS.get(row.get("platform"), ""), row.get("id"), row.get("name", ""),
                 row["account_count"], row["published_accounts"], row["published_pct"], row["posts"],
                 row["posts_per_publisher"], row["views_per_post"], row["synced_accounts"], row["synced_pct"],
                 row["stale_accounts"], row["last_sync_at"], row["account_net_fans"], row["snapshot_accounts"],
                 row["legacy_posts"], "、".join(row["sources"])]
        if s["national"]:
            cells.append(row.get("contribution_pct"))
        for key in STAGES:
            cells.extend([row[key], row["coverage"][key]["count"], row["coverage"][key]["pct"]])
        for metric in row["rates"].values():
            cells.extend([metric["value"], metric["count"], metric["numerator"], metric["denominator"]])
        check = row.get("diagnosis") or {}
        cells.extend([s["previous_start"], s["previous_end"],
                      STEPS[check["priority"]][0] if check.get("priority") else None,
                      STEPS[check["largest"]][0] if check.get("largest") else None,
                      f'{stage["label"]} · 按{dim_label}' if dim == "汇总" else None,
                      "；".join(item["action"] for item in advice) if dim == "汇总" else None,
                      "、".join(f'{r["name"]} {fmt(r["contribution_pct"], "%")}' for r in sources)
                      if dim == "汇总" else None])
        for key in STEPS:
            step = check.get("steps", {}).get(key, {})
            cells.extend(step.get(k) for k in ("value", "decay_pct", "previous_pct", "peer_pct", "change_pp"))
            gap = step.get("gap")
            cells.extend([max(0, gap), max(0, -gap)] if gap is not None else [None, None])
            cells.extend(step.get(k) for k in ("reference", "status_label", "count", "coverage_pct", "note"))
        writer.writerow([sanitize_csv_cell(cell) for cell in cells])

    write_row("汇总", {**total, "diagnosis": diagnostic})
    for dim, rows in (("机构", board["by_org"]), ("平台", board["by_platform"]), ("账号", account_rows(data, diagnostics=True))):
        for row in rows:
            write_row(dim, row)
    return {"scope_name": scope_name, "scope": s, "period_label": period, "account_count": total["account_count"],
            "content_count": total["posts"], "briefing_text": "\n".join(lines), "csv_content": "\ufeff" + buf.getvalue()}
