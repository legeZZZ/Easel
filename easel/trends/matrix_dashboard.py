"""M1 Enterprise Multi-Platform Matrix Dashboard, Creator Report Importer, and Multi-Dimension Exporter."""
from __future__ import annotations

import csv
import io
import json
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .archive import iso
from .desk import DeskError, EditorialDesk
from .note_ingest import sync_time
from .creator_ingest import TABLES, display_title, matrix_rows
from .orgs import (
    ORGANIZATIONS,
    PLATFORM_BY_LABEL,
    PLATFORM_LABELS,
    PLATFORM_META,
    PLATFORMS_ORDER,
    PlatformCode,
    can_write_publishing_account,
    effective_org_scope,
    is_hq_actor,
    sanitize_csv_cell,
    validate_org,
)
from .publishing_accounts import ensure_publishing_accounts_schema
from .report_importer import MAX_UPLOAD_BYTES, normalize_title_for_key, parse_creator_report_bytes
from .wechat_mcn_ingest import (
    MAX_BATCH_BYTES as MAX_MCN_CSV_BYTES,
    WechatMcnAuthorBatch,
    WechatMcnCooperationBatch,
    WechatMcnVideoDetailBatch,
    ensure_wechat_mcn_schema,
    json_text as mcn_json_text,
    parse_any_wechat_mcn_csv_bytes,
    query_wechat_mcn_authors_page,
    query_wechat_mcn_coverage,
    query_wechat_mcn_videos_page,
    store_wechat_mcn_batch,
    store_wechat_mcn_coop_batch,
    store_wechat_mcn_video_batch,
)

SHANGHAI = timezone(timedelta(hours=8))
STALE_SECONDS = 24 * 3600
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]
TimeRange = Literal["1d", "7d", "30d", "90d", "custom", "last_week", "last_month"]
XHS_NOTE_TYPES: dict[int, str] = {1: "image_text", 2: "video"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_platform_contents (
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    content_key TEXT NOT NULL,
    platform TEXT NOT NULL CHECK(platform IN ('douyin','xiaohongshu','wechat_channels','kuaishou')),
    content_type TEXT NOT NULL CHECK(content_type IN ('video','image_text')),
    title TEXT NOT NULL,
    published_at TEXT NOT NULL,
    public_url TEXT,
    impressions INTEGER,
    views INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    collects INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    recommends INTEGER,
    followers_gained INTEGER NOT NULL DEFAULT 0,
    completion_rate_pct REAL,
    five_sec_rate_pct REAL,
    avg_watch_sec REAL,
    ctr_pct REAL,
    available_fields TEXT,
    source TEXT NOT NULL DEFAULT 'report_import',
    imported_by INTEGER REFERENCES desk_accounts(id),
    updated_at REAL NOT NULL,
    PRIMARY KEY(publishing_account_id, content_key)
);
CREATE INDEX IF NOT EXISTS desk_platform_contents_acc_pub
    ON desk_platform_contents(publishing_account_id, published_at DESC);

CREATE TABLE IF NOT EXISTS desk_account_follower_logs (
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    observed_day TEXT NOT NULL,
    followers_count INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(publishing_account_id, observed_day)
);

CREATE TABLE IF NOT EXISTS desk_work_attributions (
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    work_uid TEXT NOT NULL,
    choice_id INTEGER REFERENCES desk_choices(id),
    spark_id INTEGER,
    linked_by INTEGER REFERENCES desk_accounts(id),
    linked_at REAL NOT NULL,
    PRIMARY KEY(publishing_account_id, work_uid)
);
"""


class AccountMetaPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    org: str | None = Field(default=None, max_length=24)
    followers_count: int | None = Field(default=None, ge=0, le=10**10)
    observed_day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @field_validator("org")
    @classmethod
    def check_org(cls, value: str | None) -> str | None:
        return validate_org(value) if value is not None else None


def ensure_matrix_dashboard_schema(desk: EditorialDesk) -> None:
    ensure_publishing_accounts_schema(desk.archive)
    with desk.write() as db:
        db.executescript(SCHEMA)
    # executescript commits its transaction. Serialize the check and migration across workers.
    with desk.write() as db:
        if "available_fields" not in {r[1] for r in db.execute("PRAGMA table_info(desk_platform_contents)")}:
            db.execute("ALTER TABLE desk_platform_contents ADD COLUMN available_fields TEXT")


def shanghai_date(iso_text: str) -> date | None:
    try:
        dt = datetime.fromisoformat(iso_text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt.astimezone(SHANGHAI).date()
    except Exception:
        return None


def shanghai_minute_key(iso_text: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return (iso_text or "")[:16]


def resolve_matrix_window(
    time_range: TimeRange,
    start_date: str | None,
    end_date: str | None,
    now_ts: float | None = None,
) -> tuple[date, date, int, str]:
    today = datetime.fromtimestamp(time.time() if now_ts is None else now_ts, SHANGHAI).date()
    if time_range == "last_week":
        monday = today - timedelta(days=today.weekday())
        return monday - timedelta(days=7), monday - timedelta(days=1), 7, "上周"
    if time_range == "last_month":
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last, last.day, "上月"
    if time_range == "1d":
        yest = today - timedelta(days=1)
        return yest, yest, 1, "昨日(1天)"
    if time_range == "7d":
        return today - timedelta(days=6), today, 7, "近7天"
    if time_range == "30d":
        return today - timedelta(days=29), today, 30, "近30天"
    if time_range == "90d":
        return today - timedelta(days=89), today, 90, "近90天"

    if not start_date or not end_date:
        raise DeskError("自定义时段需同时传入 start_date 与 end_date（YYYY-MM-DD）", 422)
    try:
        s_day = date.fromisoformat(start_date)
        e_day = date.fromisoformat(end_date)
    except ValueError as err:
        raise DeskError("日期格式无效，请使用 YYYY-MM-DD", 422) from err
    if s_day > e_day:
        s_day, e_day = e_day, s_day
    span = (e_day - s_day).days + 1
    if span > 366:
        raise DeskError("自定义统计跨度不能超过 366 天", 422)
    return s_day, e_day, span, f"{s_day.isoformat()} 至 {e_day.isoformat()}（{span}天）"


def normalize_platform_filter(raw: str | None) -> PlatformCode | None:
    if not raw or raw.strip() in ("", "all"):
        return None
    mapped = PLATFORM_BY_LABEL.get(raw.strip())
    if not mapped:
        raise DeskError("不支持的平台筛选值", 422)
    return mapped


def weighted_ctr_pct(works: list[dict]) -> float | None:
    num = 0.0
    den = 0
    plain: list[float] = []
    for w in works:
        ctr = w.get("ctr_pct")
        if ctr is None:
            continue
        plain.append(float(ctr))
        imp = w.get("impressions")
        if imp is not None and imp > 0:
            num += imp * float(ctr)
            den += imp
    if den > 0:
        return round(num / den, 2)
    if plain:
        return round(sum(plain) / len(plain), 2)
    return None


def avg_optional(works: list[dict], field: str, *, only_video: bool = False) -> float | None:
    vals = [
        float(w[field])
        for w in works
        if (not only_video or w["content_type"] == "video") and w.get(field) is not None
    ]
    return round(sum(vals) / len(vals), 2) if vals else None


def _apply_funnel_report(work: dict, report: dict) -> None:
    """Only supplement a public plugin work on an exact account + stable ID match."""
    imported = work["source"] == "report_import"
    raw = report["available_fields"]
    if raw is None:
        # Old reports defaulted missing counts to zero and could infer CTR.
        available = {k for k, v in report.items() if v is not None}
        for key in ("views", "likes", "comments", "shares", "collects", "followers_gained"):
            if report[key] == 0:
                available.discard(key)
        available.discard("ctr_pct")
        work["legacy_report"] = True
    else:
        available = set(json.loads(raw))
    if imported and "published_at" not in available:
        work["undated"] = True
    for key in ("impressions", "views", "likes", "comments", "shares", "collects", "recommends",
                "followers_gained", "completion_rate_pct", "five_sec_rate_pct", "avg_watch_sec", "ctr_pct"):
        if imported:
            if key not in available:
                work[key] = None
        elif work[key] is None and key in available and report[key] is not None:
            work[key] = report[key]
            work["supplemented"] = True


def load_visible_matrix_data(
    db,
    actor: dict,
    *,
    requested_org: str | None = None,
    platform_code: PlatformCode | None = None,
    now_ts: float | None = None,
    funnel: bool = False,
    only_account_id: int | None = None,
) -> tuple[str | None, list[dict], list[dict]]:
    """Single source of truth for matrix accounts & works enforcing Blocker-3 (owner_only) & Blocker-4 (org)."""
    now = time.time() if now_ts is None else now_ts
    org_scope = effective_org_scope(actor, requested_org)

    accounts = [dict(r) for r in db.execute("""
        SELECT p.id, p.owner_id, a.display_name AS owner_name, p.platform, p.name,
               p.platform_account, p.profile_url, p.positioning, p.org, p.followers_count,
               p.active, p.updated_at, p.revision
        FROM desk_publishing_accounts p
        JOIN desk_accounts a ON a.id = p.owner_id
        WHERE p.active = 1
          AND (? IS NULL OR p.org = ?)
          AND (? IS NULL OR p.platform = ?)
          AND (? IS NULL OR p.id = ?)
        ORDER BY p.id ASC
    """, (org_scope, org_scope, platform_code, platform_code, only_account_id, only_account_id)).fetchall()]

    if not accounts:
        return org_scope, [], []

    attributions: dict[tuple[int, str], dict] = {}
    for ar in (() if funnel else db.execute("SELECT * FROM desk_work_attributions")):
        attributions[(int(ar["publishing_account_id"]), ar["work_uid"])] = {
            "choice_id": ar["choice_id"],
            "spark_id": ar["spark_id"],
        }

    all_works: list[dict] = []
    for acc in accounts:
        aid = int(acc["id"])
        is_owner = not funnel and int(acc["owner_id"]) == int(actor["id"])
        acc["is_owner"] = is_owner
        acc["org"] = acc.get("org") or "总部"
        acc["platform_label"] = PLATFORM_LABELS.get(acc["platform"], acc["platform"])
        acc["can_write"] = can_write_publishing_account(actor, acc)

        sync_candidates: list[float] = []
        seen_xhs_ids: set[str] = set()
        seen_xhs_minute_titles: set[tuple[str, str]] = set()
        private_xhs_pairs: set[tuple[str, str]] = set()
        acc_works: list[dict] = []

        if acc["platform"] == "xiaohongshu":
            if is_owner:
                b_row = db.execute(
                    "SELECT MAX(received_at) AS last_sync FROM desk_xhs_batches WHERE account_id = ?",
                    (aid,),
                ).fetchone()
            else:
                b_row = db.execute("""
                    SELECT MAX(b.received_at) AS last_sync
                    FROM desk_xhs_batches b
                    WHERE b.account_id = ? AND EXISTS (
                        SELECT 1 FROM desk_xhs_observations o
                        JOIN desk_xhs_notes n ON n.account_id = o.account_id AND n.note_id = o.note_id
                        WHERE o.batch_id = b.batch_id AND n.owner_only = 0
                    )
                """, (aid,)).fetchone()
            if b_row and b_row["last_sync"] is not None:
                sync_candidates.append(float(b_row["last_sync"]))

            xhs_rows = db.execute("""
                SELECT n.note_id, n.owner_only, o.title, o.published_at, o.public_url, o.note_type,
                       o.impressions, o.views, o.cover_click_rate, o.likes, o.comments,
                       o.favorites, o.shares, o.followers_gained, o.average_view_seconds
                FROM desk_xhs_notes n
                JOIN desk_xhs_observations o ON o.batch_id = n.latest_batch_id AND o.note_id = n.note_id
                WHERE n.account_id = ? AND (? OR n.owner_only = 0)
            """, (aid, is_owner)).fetchall()

            # Suppress matching report copies even when the private note itself is hidden.
            if not is_owner:
                for hidden in db.execute("""
                    SELECT n.note_id, o.published_at, o.title
                    FROM desk_xhs_notes n JOIN desk_xhs_observations o
                    ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
                    WHERE n.account_id=? AND n.owner_only=1
                """, (aid,)):
                    seen_xhs_ids.add(hidden["note_id"])
                    private_xhs_pairs.add((
                        shanghai_minute_key(hidden["published_at"]), normalize_title_for_key(hidden["title"]),
                    ))
            for xr in xhs_rows:
                nid = xr["note_id"]
                seen_xhs_ids.add(nid)
                seen_xhs_minute_titles.add((
                    shanghai_minute_key(xr["published_at"]),
                    normalize_title_for_key(xr["title"]),
                ))
                pub_day = shanghai_date(xr["published_at"])
                if pub_day is None:
                    continue
                views = int(xr["views"] or 0)
                likes = int(xr["likes"] or 0)
                comments = int(xr["comments"] or 0)
                collects = int(xr["favorites"] or 0)
                shares = int(xr["shares"] or 0)
                ctr_pct = round(float(xr["cover_click_rate"]) * 100.0, 2) if xr["cover_click_rate"] is not None else None
                work_uid = f"xhs:{nid}"
                attr = attributions.get((aid, work_uid), {})
                work_obj = {
                    "work_uid": work_uid,
                    "content_id": nid,
                    "account_id": aid,
                    "account_name": acc["name"],
                    "org": acc["org"],
                    "platform": "xiaohongshu",
                    "platform_label": "小红书",
                    "content_type": XHS_NOTE_TYPES.get(xr["note_type"], "image_text"),
                    "title": xr["title"],
                    "published_at": xr["published_at"],
                    "pub_day": pub_day,
                    "date_str": pub_day.isoformat(),
                    "public_url": xr["public_url"] if is_owner else None,
                    "owner_only": bool(xr["owner_only"]),
                    "impressions": xr["impressions"],
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "collects": collects,
                    "shares": shares,
                    "recommends": None,
                    "interactions": likes + comments + collects + shares,
                    "followers_gained": int(xr["followers_gained"] or 0),
                    "completion_rate_pct": None,
                    "five_sec_rate_pct": None,
                    "avg_watch_sec": round(float(xr["average_view_seconds"]), 1) if xr["average_view_seconds"] is not None else None,
                    "ctr_pct": ctr_pct,
                    "source": "xhs_plugin",
                    "choice_id": attr.get("choice_id"),
                    "spark_id": attr.get("spark_id"),
                }
                if funnel:
                    for field in ("views", "likes", "comments", "shares", "followers_gained"):
                        work_obj[field] = xr[field]
                    work_obj["collects"] = xr["favorites"]
                acc_works.append(work_obj)

        imp_rows = [dict(row) for row in db.execute("""
            SELECT * FROM desk_platform_contents WHERE publishing_account_id = ?
        """, (aid,)).fetchall()]
        if funnel:
            reports = {r["content_key"]: r for r in imp_rows}
        if acc["platform"] in TABLES:
            platform = acc["platform"]
            prefix = TABLES[platform]
            plugin_rows, plugin_ids = matrix_rows(db, aid, is_owner, platform)
            # Never expose a private plugin work through a previously imported report row.
            private_pairs = {
                (shanghai_minute_key(json.loads(row["payload"])["published_at"]),
                 normalize_title_for_key(display_title(json.loads(row["payload"])["title"], platform)))
                for row in db.execute(f"""
                    SELECT o.payload FROM {prefix}_notes n JOIN {prefix}_observations o
                    ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
                    WHERE n.account_id=? AND n.owner_only=1
                """, (aid,))
            }
            plugin_pairs = {(shanghai_minute_key(row["published_at"]), normalize_title_for_key(row["title"]))
                            for row in plugin_rows} | private_pairs

            # Kuaishou analysis cards expose no public work ID. Only reconcile a
            # unique full title + publication minute within the same account.
            if platform == "kuaishou":
                def ks_pair(row):
                    return (shanghai_minute_key(row["published_at"]), " ".join(row["title"].split()))
                plugin_counts = Counter(ks_pair(w) for w in plugin_rows)
                report_counts = Counter(ks_pair(w) for w in imp_rows)
                unique = {ks_pair(w): w for w in plugin_rows if w["title"] and plugin_counts[ks_pair(w)] == 1}

            def duplicate_import(row):
                key = row["content_key"]
                pair = (shanghai_minute_key(row["published_at"]), normalize_title_for_key(display_title(row["title"], platform)))
                if key in plugin_ids or pair in private_pairs:
                    return True
                if platform == "kuaishou":
                    match = unique.get(ks_pair(row))
                    if match is None or report_counts[ks_pair(row)] != 1:
                        return False
                    if funnel:
                        reports[match["content_key"]] = row
                    else:
                        available = set(json.loads(row["available_fields"] or "[]"))
                        for field in ("shares", "impressions", "ctr_pct", "avg_watch_sec", "completion_rate_pct"):
                            if field in available and match[field] is None:
                                match[field] = row[field]
                    return True
                return key.startswith("auto:") and pair in plugin_pairs

            imp_rows = [row for row in imp_rows if not duplicate_import(row)]
            imp_rows.extend(plugin_rows)

        for ir in imp_rows:
            ckey = ir["content_key"]
            if acc["platform"] == "xiaohongshu":
                dedup_pair = (shanghai_minute_key(ir["published_at"]), normalize_title_for_key(ir["title"]))
                auto_match = (not funnel or ckey.startswith("auto:")) and dedup_pair in seen_xhs_minute_titles
                if ckey in seen_xhs_ids or dedup_pair in private_xhs_pairs or auto_match:
                    continue
            sync_candidates.append(float(ir["updated_at"]))
            pub_day = shanghai_date(ir["published_at"])
            if pub_day is None:
                continue
            raw_url = ir["public_url"]
            if raw_url and "xsec_token=" in raw_url and not is_owner:
                safe_url = None
            else:
                safe_url = raw_url
            likes = int(ir["likes"] or 0)
            comments = int(ir["comments"] or 0)
            collects = int(ir["collects"] or 0)
            shares = int(ir["shares"] or 0)
            recommends = int(ir["recommends"]) if (acc["platform"] == "wechat_channels" and ir["recommends"] is not None) else None
            work_prefix = {"douyin_plugin": "dy", "wechat_channels_plugin": "wx", "kuaishou_plugin": "ks"}.get(ir["source"], "imp")
            work_uid = f"{work_prefix}:{ckey}"
            attr = attributions.get((aid, work_uid), {})
            work_obj = {
                "work_uid": work_uid,
                "content_id": ckey,
                "account_id": aid,
                "account_name": acc["name"],
                "org": acc["org"],
                "platform": acc["platform"],
                "platform_label": acc["platform_label"],
                "content_type": ir["content_type"],
                "title": ir["title"],
                "published_at": ir["published_at"],
                "pub_day": pub_day,
                "date_str": pub_day.isoformat(),
                "public_url": safe_url,
                "owner_only": bool(ir.get("owner_only", False)),
                "impressions": ir["impressions"],
                "views": int(ir["views"] or 0),
                "likes": likes,
                "comments": comments,
                "collects": collects,
                "shares": shares,
                "recommends": recommends,
                "interactions": likes + comments + collects + shares + (recommends or 0),
                "followers_gained": int(ir["followers_gained"] or 0),
                "completion_rate_pct": round(float(ir["completion_rate_pct"]), 2) if ir["completion_rate_pct"] is not None else None,
                "five_sec_rate_pct": round(float(ir["five_sec_rate_pct"]), 2) if ir["five_sec_rate_pct"] is not None else None,
                "avg_watch_sec": round(float(ir["avg_watch_sec"]), 1) if ir["avg_watch_sec"] is not None else None,
                "ctr_pct": round(float(ir["ctr_pct"]), 2) if ir["ctr_pct"] is not None else None,
                "source": ir["source"],
                "choice_id": attr.get("choice_id"),
                "spark_id": attr.get("spark_id"),
            }
            if ir["source"] == "kuaishou_plugin" and ir["shares"] is None:
                work_obj["shares"] = None
            if funnel:
                for field in ("views", "likes", "comments", "shares", "collects", "followers_gained"):
                    work_obj[field] = ir[field]
            acc_works.append(work_obj)

        if funnel:
            for work in acc_works:
                report = reports.get(work["content_id"])
                if report:
                    _apply_funnel_report(work, report)
                    if work.get("supplemented"):
                        sync_candidates.append(float(report["updated_at"]))
                parts = [work[key] for key in ("likes", "comments", "shares")]
                work["interactions"] = sum(parts) if None not in parts else None
                work["public_url"] = None

        last_sync_ts = max(sync_candidates) if sync_candidates else None
        acc["has_data"] = bool(last_sync_ts is not None or acc_works)
        acc["last_sync_ts"] = last_sync_ts
        acc["last_sync_at"] = sync_time(last_sync_ts) if last_sync_ts is not None else None
        acc["sync_stale"] = (last_sync_ts is None) or ((now - last_sync_ts) > STALE_SECONDS)
        acc["all_works_count"] = len(acc_works)
        all_works.extend(acc_works)

    return org_scope, accounts, all_works


def compute_account_health(all_acc_works: list[dict], window_works: list[dict], today: date) -> tuple[str, bool, int | None]:
    if not all_acc_works:
        return "待同步", False, None
    sorted_works = sorted(all_acc_works, key=lambda w: w["published_at"], reverse=True)
    latest_day = max(w["pub_day"] for w in all_acc_works)
    missed_days = max(0, (today - latest_day).days)
    if missed_days > 5:
        return "断更预警", True, missed_days
    if len(sorted_works) >= 4:
        avg_views = sum(w["views"] for w in sorted_works) / len(sorted_works)
        if avg_views >= 100 and all(w["views"] < 0.5 * avg_views for w in sorted_works[:3]):
            return "流量下滑", True, missed_days
    win_views = sum(w["views"] for w in window_works)
    win_fans = sum(w["followers_gained"] for w in window_works)
    max_v = max((w["views"] for w in window_works), default=0)
    if win_views >= 50000 or win_fans >= 50 or (len(window_works) >= 2 and max_v >= 3000):
        return "高增长", False, missed_days
    return "稳定", False, missed_days


def serialize_work_for_api(w: dict) -> dict:
    return {k: v for k, v in w.items() if k != "pub_day"}


def build_single_account_diagnosis(
    acc_summary: dict,
    acc_window_works: list[dict],
    start_day: date,
    end_day: date,
) -> dict:
    plat = acc_summary["platform"]
    meta = PLATFORM_META.get(plat, PLATFORM_META["xiaohongshu"])
    has_w = len(acc_window_works) > 0
    sum_f = lambda field: sum(int(w.get(field) or 0) for w in acc_window_works)

    avg_comp = avg_optional(acc_window_works, "completion_rate_pct", only_video=True)
    avg_5s = avg_optional(acc_window_works, "five_sec_rate_pct", only_video=True)
    avg_sec = avg_optional(acc_window_works, "avg_watch_sec", only_video=False)
    avg_ctr = weighted_ctr_pct(acc_window_works)
    tot_imp = sum(int(w["impressions"]) for w in acc_window_works if w.get("impressions") is not None)

    if plat == "douyin":
        focus_metrics = [
            {"label": "5秒完播率", "weight": "极高权重", "value": f"{avg_5s:.1f}%" if avg_5s is not None else "-", "sub": "决定视频能否突破冷启动流量池", "tip": "抖音视频前 5 秒留存率均值（图文无此指标）。"},
            {"label": "整体完播率 (视频)", "weight": "极高权重", "value": f"{avg_comp:.1f}%" if avg_comp is not None else "-", "sub": "核心赛马指标，直接拉动推荐", "tip": "该账号周期内所有视频内容的平均完整播放率。"},
            {"label": "平均播放时长", "weight": "高权重", "value": f"{round(avg_sec)} 秒" if avg_sec is not None else "-", "sub": "衡量中后段内容留存深度", "tip": "单条作品的平均观看停留秒数。"},
            {"label": "评论 + 转发总量", "weight": "中高权重", "value": sum_f("comments") + sum_f("shares") if has_w else None, "sub": f"评论 {sum_f('comments')} · 转发 {sum_f('shares')}", "tip": "抖音深度互动指标，权重高于单纯点赞。"},
        ]
    elif plat == "xiaohongshu":
        focus_metrics = [
            {"label": "平均封面点击率 (CTR)", "weight": "极高权重", "value": f"{avg_ctr:.1f}%" if avg_ctr is not None else "-", "sub": "建议 ≥10%，首图与标题决定点击", "tip": "按曝光量加权计算的周期平均封面点击率。"},
            {"label": "周期总曝光量", "weight": "高权重", "value": tot_imp if tot_imp > 0 else None, "sub": "衡量封面触达与搜索长尾流量", "tip": "该账号周期内笔记累计曝光次数。"},
            {"label": "收藏总数 (CES核心)", "weight": "高权重", "value": sum_f("collects") if has_w else None, "sub": "干货价值与复看意愿核心体现", "tip": "小红书 CES 评分体系中，收藏与评论是核心高权重互动。"},
            {"label": "评论 + 分享总量", "weight": "中高权重", "value": sum_f("comments") + sum_f("shares") if has_w else None, "sub": f"评论 {sum_f('comments')} · 分享 {sum_f('shares')}", "tip": "评论区讨论与分享转发可直接撬动二次推荐。"},
        ]
    elif plat == "wechat_channels":
        focus_metrics = [
            {"label": "好友/社群转发总量", "weight": "极高权重", "value": sum_f("shares") if has_w else None, "sub": "微信生态冷启动第一驱动力", "tip": "视频号作品被转发至微信好友、社群及朋友圈的总次数。"},
            {"label": "推荐 (红心) 总数", "weight": "高权重", "value": sum_f("recommends") if has_w else None, "sub": "触发社交推荐链扩散", "tip": "微信视频号特有的推荐(红心)互动数。"},
            {"label": "视频平均完播率", "weight": "中高权重", "value": f"{avg_comp:.1f}%" if avg_comp is not None else "-", "sub": "支撑公域推荐池持续放量", "tip": "该账号视频类内容的平均完整播放率（图文不适用）。"},
            {"label": "平均播放时长", "weight": "中高权重", "value": f"{round(avg_sec)} 秒" if avg_sec is not None else "-", "sub": "反映内容实用性与共鸣度", "tip": "单条作品的平均观看停留秒数。"},
        ]
    else:
        focus_metrics = [
            {"label": "平均封面点击率 (CTR)", "weight": "极高权重", "value": f"{avg_ctr:.1f}%" if avg_ctr is not None else "-", "sub": "双列发现页获客第一道门槛", "tip": "作品点击播放数 ÷ 封面曝光数的周期均值。"},
            {"label": "视频平均完播率", "weight": "极高权重", "value": f"{avg_comp:.1f}%" if avg_comp is not None else "-", "sub": "决定是否进入更大推荐流量池", "tip": "该账号视频类内容的平均完整播放率。"},
            {"label": "评论互动总量", "weight": "高权重", "value": sum_f("comments") if has_w else None, "sub": "社区高粘性核心风向标", "tip": "该账号周期内获得的累计评论数。"},
            {"label": "收藏 + 分享总量", "weight": "中高权重", "value": sum_f("collects") + sum_f("shares") if has_w else None, "sub": f"收藏 {sum_f('collects')} · 分享 {sum_f('shares')}", "tip": "周期内作品收藏与分享总数之和。"},
        ]

        if any(w["shares"] is None for w in acc_window_works):
            focus_metrics[-1] = {"label": "收藏总量", "weight": "中高权重", "value": sum_f("collects"),
                                 "sub": "公开作品列表未提供分享量", "tip": "周期内作品收藏量合计。"}

    # Daily series across [start_day, end_day] (bucketed cleanly if > 60 days)
    span_days = (end_day - start_day).days + 1
    day_list = [start_day + timedelta(days=i) for i in range(span_days)]
    views_by_day = {d: 0 for d in day_list}
    inter_by_day = {d: 0 for d in day_list}
    posts_by_day = {d: 0 for d in day_list}
    for w in acc_window_works:
        pd = w["pub_day"]
        if pd in views_by_day:
            views_by_day[pd] += w["views"]
            inter_by_day[pd] += w["interactions"]
            posts_by_day[pd] += 1

    top_by_view = max(acc_window_works, key=lambda w: w["views"], default=None)
    top_by_inter = max(acc_window_works, key=lambda w: w["interactions"], default=None)

    return {
        "account": acc_summary,
        "mechanism": meta["mechanism"],
        "platform_note": meta["note"],
        "focus_metrics": focus_metrics,
        "trend": {
            "dates": [d.strftime("%m/%d") for d in day_list],
            "views": [views_by_day[d] for d in day_list],
            "interactions": [inter_by_day[d] for d in day_list],
            "posts": [posts_by_day[d] for d in day_list],
        },
        "peaks": {
            "top_views": serialize_work_for_api(top_by_view) if top_by_view else None,
            "top_interactions": serialize_work_for_api(top_by_inter) if top_by_inter else None,
        },
        "contents": [
            serialize_work_for_api(w)
            for w in sorted(acc_window_works, key=lambda x: (x["views"], x["published_at"]), reverse=True)
        ],
    }


def matrix_dashboard_router(desk: EditorialDesk, account_dep, hq_admin_dep=None) -> APIRouter:
    router = APIRouter(prefix="/matrix-dashboard")
    ensure_matrix_dashboard_schema(desk)
    ensure_wechat_mcn_schema(desk.archive)
    hq_dep = hq_admin_dep or account_dep

    def load_follower_delta(db, account_id: int, start_day: date, end_day: date) -> int | None:
        rows = db.execute("""
            SELECT followers_count FROM desk_account_follower_logs
            WHERE publishing_account_id = ? AND observed_day BETWEEN ? AND ?
            ORDER BY observed_day ASC
        """, (account_id, start_day.isoformat(), end_day.isoformat())).fetchall()
        if len(rows) >= 2:
            return int(rows[-1]["followers_count"]) - int(rows[0]["followers_count"])
        return None

    @router.get("")
    def get_matrix_dashboard(
        time_range: TimeRange = "30d",
        start_date: str | None = None,
        end_date: str | None = None,
        org: str | None = None,
        platform: str | None = None,
        content_type: Literal["all", "video", "image_text"] = "all",
        account_id: PositiveID | None = None,
        actor: dict = Depends(account_dep),
    ):
        now_ts = time.time()
        today = datetime.fromtimestamp(now_ts, SHANGHAI).date()
        start_day, end_day, span_days, period_label = resolve_matrix_window(time_range, start_date, end_date, now_ts)
        plat_code = normalize_platform_filter(platform)

        with desk.archive.connect() as db:
            org_scope, accounts, all_works = load_visible_matrix_data(
                db, actor, requested_org=org, platform_code=plat_code, now_ts=now_ts,
            )
            org_counts_all: dict[str, int] = {}
            allowed_base_org = None if is_hq_actor(actor) else (actor.get("org") or "总部")
            for r in db.execute("""
                SELECT org, COUNT(*) AS cnt FROM desk_publishing_accounts
                WHERE active = 1 AND (? IS NULL OR org = ?)
                GROUP BY org
            """, (allowed_base_org, allowed_base_org)).fetchall():
                org_counts_all[r["org"] or "总部"] = int(r["cnt"])

            follower_deltas = {
                int(a["id"]): load_follower_delta(db, int(a["id"]), start_day, end_day)
                for a in accounts
            }
            wechat_mcn_coverage = query_wechat_mcn_coverage(db, org_scope=org_scope)

        if account_id is not None and not any(int(a["id"]) == account_id for a in accounts):
            raise DeskError("未找到该矩阵账号或不在当前筛选权限内", 404)

        works_by_acc_all: dict[int, list[dict]] = {int(a["id"]): [] for a in accounts}
        window_works: list[dict] = []
        for w in all_works:
            aid = int(w["account_id"])
            if aid in works_by_acc_all:
                works_by_acc_all[aid].append(w)
            if start_day <= w["pub_day"] <= end_day:
                if content_type == "all" or w["content_type"] == content_type:
                    window_works.append(w)

        works_by_acc_win: dict[int, list[dict]] = {int(a["id"]): [] for a in accounts}
        for w in window_works:
            works_by_acc_win.setdefault(int(w["account_id"]), []).append(w)

        # Build By-Account summaries
        account_rows: list[dict] = []
        for acc in accounts:
            aid = int(acc["id"])
            aw_all = works_by_acc_all.get(aid, [])
            aw_win = works_by_acc_win.get(aid, [])
            status_label, is_alert, missed_days = compute_account_health(aw_all, aw_win, today)
            v_posts = sum(1 for w in aw_win if w["content_type"] == "video")
            i_posts = sum(1 for w in aw_win if w["content_type"] == "image_text")
            views = sum(w["views"] for w in aw_win)
            likes = sum(w["likes"] for w in aw_win)
            comments = sum(w["comments"] for w in aw_win)
            collects = sum(w["collects"] for w in aw_win)
            shares = sum(w["shares"] or 0 for w in aw_win)
            if aw_win and all(w["shares"] is None for w in aw_win):
                shares = None
            recommends = (
                sum(int(w["recommends"] or 0) for w in aw_win)
                if acc["platform"] == "wechat_channels" else None
            )
            interactions = sum(w["interactions"] for w in aw_win)
            attr_fans = sum(w["followers_gained"] for w in aw_win)
            snap_delta = follower_deltas.get(aid)
            net_fans = snap_delta if snap_delta is not None else attr_fans
            max_views = max((w["views"] for w in aw_win), default=0)
            inter_rate = round((interactions / views) * 100.0, 2) if views > 0 else None

            account_rows.append({
                "id": aid,
                "name": acc["name"],
                "platform": acc["platform"],
                "platform_label": acc["platform_label"],
                "org": acc["org"],
                "owner_id": acc["owner_id"],
                "owner_name": acc["owner_name"],
                "is_owner": acc["is_owner"],
                "can_write": acc["can_write"],
                "profile_url": acc["profile_url"],
                "positioning": acc["positioning"],
                "followers_count": acc["followers_count"],
                "net_fans": net_fans,
                "followers_gained": attr_fans,
                "follower_snapshot_delta": snap_delta,
                "has_data": acc["has_data"],
                "has_window_content": len(aw_win) > 0,
                "last_sync_at": acc["last_sync_at"],
                "sync_stale": acc["sync_stale"],
                "video_posts": v_posts,
                "image_posts": i_posts,
                "total_posts": v_posts + i_posts,
                "views": views,
                "max_views": max_views,
                "likes": likes,
                "comments": comments,
                "collects": collects,
                "shares": shares,
                "recommends": recommends,
                "interactions": interactions,
                "interaction_rate_pct": inter_rate,
                "ctr_pct": weighted_ctr_pct(aw_win),
                "completion_rate_pct": avg_optional(aw_win, "completion_rate_pct", only_video=True),
                "status": status_label,
                "alert": is_alert,
                "missed_days": missed_days,
            })

        # Build By-Platform summaries
        active_platforms = [plat_code] if plat_code else list(PLATFORMS_ORDER)
        platform_rows: list[dict] = []
        for p_code in active_platforms:
            p_accs = [a for a in account_rows if a["platform"] == p_code]
            p_works = [w for w in window_works if w["platform"] == p_code]
            v_cnt = sum(1 for w in p_works if w["content_type"] == "video")
            i_cnt = sum(1 for w in p_works if w["content_type"] == "image_text")
            p_views = sum(w["views"] for w in p_works)
            p_inter = sum(w["interactions"] for w in p_works)
            p_fans = sum(a["net_fans"] for a in p_accs)
            counts = [a["followers_count"] for a in p_accs if a["followers_count"] is not None]
            p_meta = PLATFORM_META[p_code]
            platform_rows.append({
                "platform": p_code,
                "platform_label": p_meta["label"],
                "color": p_meta["color"],
                "account_count": len(p_accs),
                "followers_count": sum(counts) if counts else None,
                "followers_known_accounts": len(counts),
                "followers_compared_accounts": sum(a["follower_snapshot_delta"] is not None for a in p_accs),
                "video_posts": v_cnt,
                "image_posts": i_cnt,
                "total_posts": v_cnt + i_cnt,
                "views": p_views,
                "interactions": p_inter,
                "net_fans": p_fans,
                "interaction_rate_pct": round((p_inter / p_views) * 100.0, 2) if p_views > 0 else None,
                "completion_rate_pct": avg_optional(p_works, "completion_rate_pct", only_video=True),
                "ctr_pct": weighted_ctr_pct(p_works) if p_code != "wechat_channels" else None,
                "note": p_meta["note"],
                "mcn_coverage": (
                    {
                        "has_mcn_data": wechat_mcn_coverage["has_mcn_data"],
                        "mcn_total": wechat_mcn_coverage["mcn_total"],
                        "covered_count": wechat_mcn_coverage["covered_count"],
                        "uncovered_count": wechat_mcn_coverage["uncovered_count"],
                        "coverage_rate_pct": wechat_mcn_coverage["coverage_rate_pct"],
                    }
                    if p_code == "wechat_channels" else None
                ),
            })

        # Scoped KPIs (Single-Account vs Matrix Macro)
        scoped_works = works_by_acc_win[account_id] if account_id is not None else window_works
        tot_v_posts = sum(1 for w in scoped_works if w["content_type"] == "video")
        tot_i_posts = sum(1 for w in scoped_works if w["content_type"] == "image_text")
        tot_views = sum(w["views"] for w in scoped_works)
        tot_inter = sum(w["interactions"] for w in scoped_works)
        tot_impressions = sum(int(w["impressions"]) for w in scoped_works if w.get("impressions") is not None)

        if account_id is not None:
            sel_acc = next(a for a in account_rows if a["id"] == account_id)
            tot_net_fans = sel_acc["net_fans"]
            single_diag = build_single_account_diagnosis(sel_acc, scoped_works, start_day, end_day)
        else:
            tot_net_fans = sum(a["net_fans"] for a in account_rows)
            single_diag = None

        active_healthy_cnt = sum(1 for a in account_rows if a["status"] != "断更预警")
        alert_cnt = sum(1 for a in account_rows if a["alert"])
        stale_cnt = sum(1 for a in account_rows if a["sync_stale"])

        # By-Content peaks & list
        videos = [w for w in scoped_works if w["content_type"] == "video"]
        images = [w for w in scoped_works if w["content_type"] == "image_text"]
        top_v_view = max(videos, key=lambda w: w["views"], default=None)
        top_v_inter = max(videos, key=lambda w: w["interactions"], default=None)
        top_i_view = max(images, key=lambda w: w["views"], default=None)
        top_i_inter = max(images, key=lambda w: w["interactions"], default=None)

        sorted_contents = [
            serialize_work_for_api(w)
            for w in sorted(scoped_works, key=lambda x: (x["views"], x["published_at"]), reverse=True)[:500]
        ]

        return {
            "scope": {
                "actor_org": actor.get("org") or "总部",
                "is_hq": is_hq_actor(actor),
                "effective_org": org_scope or "all",
                "scope_title": (
                    f"机构整体数据（{org_scope}）" if org_scope else "大盘整体数据（全国矩阵汇总）"
                ),
                "time_range": time_range,
                "period_label": period_label,
                "start_day": start_day.isoformat(),
                "end_day": end_day.isoformat(),
                "days": span_days,
                "organizations": list(ORGANIZATIONS),
                "org_account_counts": org_counts_all,
            },
            "macro": {
                "total_accounts": len(account_rows),
                "active_accounts": active_healthy_cnt,
                "alert_accounts": alert_cnt,
                "stale_accounts": stale_cnt,
                "video_posts": tot_v_posts,
                "image_posts": tot_i_posts,
                "total_posts": tot_v_posts + tot_i_posts,
                "impressions": tot_impressions,
                "views": tot_views,
                "interactions": tot_inter,
                "interaction_rate_pct": round((tot_inter / tot_views) * 100.0, 2) if tot_views > 0 else None,
                "ctr_pct": weighted_ctr_pct(scoped_works),
                "net_fans": tot_net_fans,
            },
            "by_platform": platform_rows,
            "by_account": account_rows,
            "by_content": {
                "video_count": len(videos),
                "image_count": len(images),
                "top_video_views": serialize_work_for_api(top_v_view) if top_v_view else None,
                "top_video_interactions": serialize_work_for_api(top_v_inter) if top_v_inter else None,
                "top_image_views": serialize_work_for_api(top_i_view) if top_i_view else None,
                "top_image_interactions": serialize_work_for_api(top_i_inter) if top_i_inter else None,
                "items": sorted_contents,
            },
            "single_account": single_diag,
            "wechat_mcn_coverage": wechat_mcn_coverage,
        }

    @router.patch("/accounts/{account_id}/meta")
    def patch_account_meta(
        account_id: PositiveID,
        body: AccountMetaPatch,
        actor: dict = Depends(account_dep),
    ):
        now = time.time()
        obs_day = body.observed_day or datetime.fromtimestamp(now, SHANGHAI).date().isoformat()
        with desk.write() as db:
            row = db.execute(
                "SELECT * FROM desk_publishing_accounts WHERE id = ?",
                (account_id,),
            ).fetchone()
            if not row:
                raise DeskError("找不到该发布账号", 404)
            acc = dict(row)
            if not can_write_publishing_account(actor, acc):
                raise DeskError("无权修改该发布账号信息", 403)

            next_org = acc.get("org") or "总部"
            if body.org is not None:
                if not is_hq_actor(actor) and body.org != (actor.get("org") or "总部"):
                    raise DeskError("分省机构成员不能将账号划归至其他机构", 403)
                next_org = body.org

            next_fol = body.followers_count if "followers_count" in body.model_fields_set else acc.get("followers_count")
            db.execute("""
                UPDATE desk_publishing_accounts
                SET org = ?, followers_count = ?, updated_at = ?, revision = revision + 1
                WHERE id = ?
            """, (next_org, next_fol, now, account_id))
            if next_org != (acc.get("org") or "总部"):
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "desk_agent_posts" in tables:
                    db.execute(
                        "UPDATE desk_agent_posts SET org = ?, updated_at = ? WHERE publishing_account_id = ?",
                        (next_org, now, account_id),
                    )
                if "desk_agent_daily_packages" in tables:
                    db.execute(
                        "UPDATE desk_agent_daily_packages SET org = ?, updated_at = ? WHERE publishing_account_id = ?",
                        (next_org, now, account_id),
                    )

            if next_fol is not None and "followers_count" in body.model_fields_set:
                db.execute("""
                    INSERT INTO desk_account_follower_logs(publishing_account_id, observed_day, followers_count, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(publishing_account_id, observed_day) DO UPDATE SET
                        followers_count = excluded.followers_count,
                        updated_at = excluded.updated_at
                """, (account_id, obs_day, next_fol, now))
            desk.activity(db, actor["id"], "publishing_account_meta", account_id)

        return {"id": account_id, "org": next_org, "followers_count": next_fol, "observed_day": obs_day}

    @router.post("/import")
    async def import_creator_report(
        request: Request,
        publishing_account_id: PositiveID,
        filename: str = Query(default="report.csv", max_length=240),
        followers_count: int | None = Query(default=None, ge=0, le=10**10),
        actor: dict = Depends(account_dep),
    ):
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise DeskError("上传报表体积不能超过 8MB", 413)
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)

        def _process() -> dict:
            with desk.archive.connect() as db:
                row = db.execute(
                    "SELECT * FROM desk_publishing_accounts WHERE id = ? AND active = 1",
                    (publishing_account_id,),
                ).fetchone()
            if not row:
                raise DeskError("找不到对应的在用发布账号", 404)
            acc = dict(row)
            if not can_write_publishing_account(actor, acc):
                raise DeskError("只能为本人或本机构名下账号导入数据报表", 403)

            parsed = parse_creator_report_bytes(raw_bytes, filename=filename, platform=acc["platform"])
            now = time.time()
            today_str = datetime.fromtimestamp(now, SHANGHAI).date().isoformat()

            upserts = [
                (
                    publishing_account_id,
                    item["content_key"],
                    acc["platform"],
                    item["content_type"],
                    item["title"],
                    item["published_at"],
                    item["public_url"],
                    item["impressions"],
                    item["views"],
                    item["likes"],
                    item["comments"],
                    item["collects"],
                    item["shares"],
                    item["recommends"],
                    item["followers_gained"],
                    item["completion_rate_pct"],
                    item["five_sec_rate_pct"],
                    item["avg_watch_sec"],
                    item["ctr_pct"],
                    json.dumps(item["available_fields"]),
                    "report_import",
                    actor["id"],
                    now,
                )
                for item in parsed["items"]
            ]

            with desk.write() as db:
                db.executemany("""
                    INSERT INTO desk_platform_contents(
                        publishing_account_id, content_key, platform, content_type, title, published_at,
                        public_url, impressions, views, likes, comments, collects, shares, recommends,
                        followers_gained, completion_rate_pct, five_sec_rate_pct, avg_watch_sec, ctr_pct,
                        available_fields, source, imported_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(publishing_account_id, content_key) DO UPDATE SET
                        available_fields = excluded.available_fields,
                        content_type = excluded.content_type,
                        title = excluded.title,
                        published_at = excluded.published_at,
                        public_url = COALESCE(excluded.public_url, desk_platform_contents.public_url),
                        impressions = COALESCE(excluded.impressions, desk_platform_contents.impressions),
                        views = excluded.views,
                        likes = excluded.likes,
                        comments = excluded.comments,
                        collects = excluded.collects,
                        shares = excluded.shares,
                        recommends = COALESCE(excluded.recommends, desk_platform_contents.recommends),
                        followers_gained = excluded.followers_gained,
                        completion_rate_pct = COALESCE(excluded.completion_rate_pct, desk_platform_contents.completion_rate_pct),
                        five_sec_rate_pct = COALESCE(excluded.five_sec_rate_pct, desk_platform_contents.five_sec_rate_pct),
                        avg_watch_sec = COALESCE(excluded.avg_watch_sec, desk_platform_contents.avg_watch_sec),
                        ctr_pct = COALESCE(excluded.ctr_pct, desk_platform_contents.ctr_pct),
                        imported_by = excluded.imported_by,
                        updated_at = excluded.updated_at
                """, upserts)
                if followers_count is not None:
                    db.execute(
                        "UPDATE desk_publishing_accounts SET followers_count = ?, updated_at = ? WHERE id = ?",
                        (followers_count, now, publishing_account_id),
                    )
                    db.execute("""
                        INSERT INTO desk_account_follower_logs(publishing_account_id, observed_day, followers_count, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(publishing_account_id, observed_day) DO UPDATE SET
                            followers_count = excluded.followers_count,
                            updated_at = excluded.updated_at
                    """, (publishing_account_id, today_str, followers_count, now))
                desk.activity(db, actor["id"], "matrix_report_import", publishing_account_id)

            return {
                "publishing_account_id": publishing_account_id,
                "account_name": acc["name"],
                "platform": acc["platform"],
                "imported_count": len(upserts),
                "skipped_rows": parsed["skipped_rows"],
                "matched_columns": parsed["matched_columns"],
                "imported_at": iso(now),
            }

        return await run_in_threadpool(_process)

    @router.get("/export")
    def export_matrix_report(
        time_range: TimeRange = "7d",
        start_date: str | None = None,
        end_date: str | None = None,
        org: str | None = None,
        platform: str | None = None,
        dims: str = "overview,org,platform,account,content",
        actor: dict = Depends(account_dep),
    ):
        board = get_matrix_dashboard(
            time_range=time_range,
            start_date=start_date,
            end_date=end_date,
            org=org,
            platform=platform,
            content_type="all",
            account_id=None,
            actor=actor,
        )
        selected_dims = {d.strip() for d in dims.split(",") if d.strip()}
        scope = board["scope"]
        macro = board["macro"]
        acc_rows = board["by_account"]
        plat_rows = board["by_platform"]
        content_info = board["by_content"]

        def fmt_n(n: int | float | None) -> str:
            if n is None:
                return "-"
            val = float(n)
            if abs(val) >= 1e8:
                return f"{val / 1e8:.2f}亿"
            if abs(val) >= 1e4:
                return f"{val / 1e4:.1f}w"
            return f"{int(round(val)):,}"

        def fmt_gain(n):
            return ("+" if n >= 0 else "") + fmt_n(n)

        scope_name = scope["effective_org"] if scope["effective_org"] != "all" else "全国矩阵"
        lines = [
            "【MCN 矩阵经营数据简报】",
            f"统计范围：{scope_name} | 统计时段：{scope['period_label']}",
            "----------------------------------------",
        ]

        if "overview" in selected_dims:
            mcn_cov = board.get("wechat_mcn_coverage") or {}
            mcn_lines: list[str] = []
            if mcn_cov.get("has_mcn_data") and (not platform or normalize_platform_filter(platform) == "wechat_channels"):
                rate_txt = f"{mcn_cov['coverage_rate_pct']:.2f}%" if mcn_cov.get("coverage_rate_pct") is not None else "-"
                mcn_lines.append(
                    f"• 视频号 MCN 覆盖：平台已覆盖 {mcn_cov['covered_count']} / MCN在册 {mcn_cov['mcn_total']} 个"
                    f"（覆盖率 {rate_txt}，未覆盖 {mcn_cov['uncovered_count']} 个）"
                )
            lines.extend([
                "① 整体大盘汇总",
                f"• 接入账号：{macro['total_accounts']} 个（正常活跃 {macro['active_accounts']} 个）",
                *mcn_lines,
                f"• 周期发布：{macro['total_posts']} 篇（视频 {macro['video_posts']} 条 / 图文 {macro['image_posts']} 篇）",
                f"• 总流量：{fmt_n(macro['views'])} | 总互动：{fmt_n(macro['interactions'])} | 净增粉：{fmt_gain(macro['net_fans'])}",
                "",
            ])

        if "org" in selected_dims:
            lines.append("② 分机构业绩排行")
            org_agg: dict[str, dict] = {}
            for a in acc_rows:
                o = org_agg.setdefault(a["org"], {"org": a["org"], "accs": 0, "views": 0, "inter": 0, "fans": 0})
                o["accs"] += 1
                o["views"] += a["views"]
                o["inter"] += a["interactions"]
                o["fans"] += a["net_fans"]
            for idx, o in enumerate(sorted(org_agg.values(), key=lambda x: -x["views"]), start=1):
                lines.append(f"  {idx}. {o['org']}（{o['accs']}号）：流量 {fmt_n(o['views'])} | 互动 {fmt_n(o['inter'])} | 净增粉 {fmt_gain(o['fans'])}")
            lines.append("")

        if "platform" in selected_dims:
            lines.append("③ 分平台渠道表现")
            for p in plat_rows:
                if p["account_count"] == 0 and p["total_posts"] == 0:
                    continue
                rate_str = f"{p['interaction_rate_pct']:.2f}%" if p["interaction_rate_pct"] is not None else "-"
                lines.append(f"  • {p['platform_label']}（{p['account_count']}号）：发布 {p['total_posts']} 篇 | 流量 {fmt_n(p['views'])} | 互动 {fmt_n(p['interactions'])} | 互动率 {rate_str}")
            lines.append("")

        if "account" in selected_dims:
            lines.append("④ 头部标杆账号 TOP3 & 异常预警")
            ranked_accs = sorted(acc_rows, key=lambda x: -x["views"])
            for idx, a in enumerate(ranked_accs[:3], start=1):
                lines.append(f"  TOP{idx} {a['name']}（{a['org']}·{a['platform_label']}）：流量 {fmt_n(a['views'])} | 净增粉 {fmt_gain(a['net_fans'])}")
            alerts = [a for a in acc_rows if a["alert"]]
            if alerts:
                alert_desc = "、".join(f"{a['name']}({a['org']}/{a['status']})" for a in alerts)
                lines.append(f"  ⚠️ 异常督办：{alert_desc}")
            lines.append("")

        if "content" in selected_dims:
            lines.append("⑤ 周期爆款内容峰值")
            tv = content_info["top_video_views"]
            ti = content_info["top_image_views"]
            if tv:
                lines.append(f"  🎬 最高视频：《{tv['title']}》（{tv['account_name']}·{tv['platform_label']} | 流量 {fmt_n(tv['views'])}）")
            if ti:
                lines.append(f"  🖼️ 最高图文：《{ti['title']}》（{ti['account_name']}·{ti['platform_label']} | 流量 {fmt_n(ti['views'])}）")
            if not tv and not ti:
                lines.append("  • 当前周期暂无已同步作品样本")

        # Build formula-safe CSV
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        writer.writerow([
            "账号名称", "平台", "所属机构", "当前粉丝数", "周期发布(视/图)", "周期总流量",
            "单条最高流量", "点赞", "评论", "收藏", "转发", "推荐(视频号)",
            "平台内互动率(%)", "周期净增粉", "健康状态", "最近同步时间",
        ])
        for a in sorted(acc_rows, key=lambda x: -x["views"]):
            writer.writerow([
                sanitize_csv_cell(a["name"]),
                sanitize_csv_cell(a["platform_label"]),
                sanitize_csv_cell(a["org"]),
                a["followers_count"] if a["followers_count"] is not None else "",
                sanitize_csv_cell(f"{a['video_posts']}视/{a['image_posts']}图"),
                a["views"],
                a["max_views"],
                a["likes"],
                a["comments"],
                a["collects"],
                a["shares"],
                a["recommends"] if a["recommends"] is not None else "-",
                a["interaction_rate_pct"] if a["interaction_rate_pct"] is not None else "-",
                a["net_fans"],
                sanitize_csv_cell(a["status"]),
                sanitize_csv_cell(a["last_sync_at"] or "待同步"),
            ])

        with desk.write() as db:
            desk.activity(db, actor["id"], "matrix_report_export")

        return {
            "scope_name": scope_name,
            "period_label": scope["period_label"],
            "account_count": len(acc_rows),
            "content_count": len(content_info["items"]),
            "briefing_text": "\n".join(lines).strip(),
            "csv_content": "\ufeff" + csv_buf.getvalue(),
        }

    @router.get("/wechat-mcn-authors")
    def list_wechat_mcn_authors(
        org: str | None = None,
        coverage: Literal[
            "all",
            "covered",
            "uncovered",
            "uncovered_active",
            "content_authorized",
            "verified",
            "expiring_30d",
        ] = "all",
        q: str = Query(default="", max_length=120),
        sort_by: Literal[
            "views", "followers_count", "published_videos", "followers_gained",
            "interactions", "recommends", "likes", "shares", "comments", "coop_end_date",
        ] = "views",
        sort_dir: Literal["desc", "asc"] = "desc",
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
        actor: dict = Depends(account_dep),
    ):
        with desk.archive.connect() as db:
            return query_wechat_mcn_authors_page(
                db,
                actor=actor,
                requested_org=org,
                coverage=coverage,
                q=q,
                sort_by=sort_by,
                sort_dir=sort_dir,
                limit=limit,
                offset=offset,
            )

    @router.get("/wechat-mcn-videos")
    def list_wechat_mcn_videos(
        org: str | None = None,
        author_id: str | None = Query(default=None, max_length=80),
        q: str = Query(default="", max_length=160),
        sort_by: Literal[
            "views", "shares", "likes", "recommends", "comments", "follows",
            "interactions", "completion_rate_pct", "avg_play_duration_sec", "publish_date",
        ] = "views",
        sort_dir: Literal["desc", "asc"] = "desc",
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0, le=200_000)] = 0,
        actor: dict = Depends(account_dep),
    ):
        with desk.archive.connect() as db:
            return query_wechat_mcn_videos_page(
                db,
                actor=actor,
                requested_org=org,
                author_id=author_id,
                q=q,
                sort_by=sort_by,
                sort_dir=sort_dir,
                limit=limit,
                offset=offset,
            )

    @router.post("/wechat-mcn-import", status_code=201)
    async def import_wechat_mcn_csv(
        request: Request,
        filename: str = Query(default="视频号机构作者视频数据.csv", max_length=240),
        range_type: Literal["7d", "30d", "custom"] = "30d",
        start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        is_full_roster: bool = Query(default=True),
        allow_roster_shrink: bool = Query(default=False),
        actor: dict = Depends(hq_dep),
    ):
        if not is_hq_actor(actor) and not bool(actor.get("is_super_admin")):
            raise DeskError("仅总部管理员或超级管理员可上传全机构 MCN 数据表格", 403)

        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_MCN_CSV_BYTES:
                raise DeskError("上传的视频号 MCN 表格体积不能超过 20MB", 413)
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)

        def _process() -> dict:
            import hashlib as _hashlib
            kind, batch = parse_any_wechat_mcn_csv_bytes(
                raw_bytes,
                filename=filename,
                range_type=range_type,
                start_date=start_date,
                end_date=end_date,
                is_full_roster=is_full_roster,
            )
            payload_dict = batch.model_dump(mode="json")
            payload_hash = _hashlib.sha256(mcn_json_text(payload_dict).encode("utf-8")).hexdigest()
            actor_id = int(actor["id"])
            if isinstance(batch, WechatMcnCooperationBatch):
                receipt, _ = store_wechat_mcn_coop_batch(
                    desk,
                    actor_id,
                    batch,
                    payload_hash,
                    allow_roster_shrink=allow_roster_shrink,
                )
                period_dump = None
            elif isinstance(batch, WechatMcnVideoDetailBatch):
                receipt, _ = store_wechat_mcn_video_batch(
                    desk,
                    actor_id,
                    batch,
                    payload_hash,
                )
                period_dump = batch.period.model_dump(mode="json")
            elif isinstance(batch, WechatMcnAuthorBatch):
                receipt, _ = store_wechat_mcn_batch(
                    desk,
                    actor_id,
                    batch,
                    payload_hash,
                    allow_roster_shrink=allow_roster_shrink,
                )
                period_dump = batch.period.model_dump(mode="json")
            else:
                raise DeskError("未知的 MCN 数据批次类型", 422)

            return {
                **receipt,
                "dataset_kind": kind,
                "period": period_dump,
                "warnings": batch.warnings,
            }

        return await run_in_threadpool(_process)

    return router
