"""WeChat Channels MCN institution author roster & period metrics ingest, coverage reconciliation, and query helpers."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from .archive import HotspotArchive, iso
from .desk import DeskError, EditorialDesk
from .note_ingest import EXTENSION_ORIGIN, json_text, utc
from .orgs import (
    ORG_SET,
    ORGANIZATIONS,
    effective_org_scope,
    is_hq_actor,
    map_wechat_mcn_manager_to_org,
    validate_org,
)
from .publishing_accounts import ensure_publishing_accounts_schema

SHANGHAI = timezone(timedelta(hours=8))
UPLOAD_PATH = "/api/v1/collectors/wechat-channels/author-batches"
WECHAT_MCN_EXTENSION_ORIGIN = "chrome-extension://pdafbbgmeoplemdiilimlnddjljejelp"
ALLOWED_MCN_EXTENSION_ORIGINS = frozenset({WECHAT_MCN_EXTENSION_ORIGIN, EXTENSION_ORIGIN})
MAX_BATCH_BYTES = 8 * 1024 * 1024
SPH_ID_RE = re.compile(r"^sph[A-Za-z0-9_-]{4,64}$", re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_account_follower_logs (
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    observed_day TEXT NOT NULL,
    followers_count INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(publishing_account_id, observed_day)
);

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_batches (
    batch_id TEXT PRIMARY KEY,
    payload_hash TEXT NOT NULL,
    accepted_count INTEGER NOT NULL,
    captured_at TEXT NOT NULL,
    received_at REAL NOT NULL,
    source TEXT NOT NULL,
    source_file_name TEXT,
    source_sha256 TEXT,
    range_type TEXT NOT NULL CHECK(range_type IN ('7d','30d','custom')),
    period_label TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    is_full_roster INTEGER NOT NULL CHECK(is_full_roster IN (0,1)),
    search_filter_empty INTEGER NOT NULL CHECK(search_filter_empty IN (0,1)),
    applied_to_latest INTEGER NOT NULL DEFAULT 1 CHECK(applied_to_latest IN (0,1)),
    uploaded_by INTEGER REFERENCES desk_accounts(id),
    warnings_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_batches_fresh
    ON desk_wechat_mcn_batches(end_date DESC, captured_at DESC, received_at DESC);

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_authors (
    author_id TEXT PRIMARY KEY,
    author_name TEXT NOT NULL,
    manager_raw TEXT NOT NULL,
    mapped_org TEXT,
    in_latest_roster INTEGER NOT NULL DEFAULT 1 CHECK(in_latest_roster IN (0,1)),
    matched_account_id INTEGER REFERENCES desk_publishing_accounts(id),
    match_method TEXT CHECK(match_method IN ('author_id','author_name') OR match_method IS NULL),
    match_conflict TEXT,
    latest_batch_id TEXT NOT NULL REFERENCES desk_wechat_mcn_batches(batch_id),
    period_range_type TEXT NOT NULL,
    period_label TEXT NOT NULL,
    period_start_date TEXT NOT NULL,
    period_end_date TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    followers_count INTEGER NOT NULL DEFAULT 0,
    followers_gained INTEGER NOT NULL DEFAULT 0,
    published_videos INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    recommends INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_roster_org
    ON desk_wechat_mcn_authors(in_latest_roster, mapped_org);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_matched
    ON desk_wechat_mcn_authors(matched_account_id);

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_observations (
    batch_id TEXT NOT NULL REFERENCES desk_wechat_mcn_batches(batch_id),
    author_id TEXT NOT NULL,
    author_name TEXT NOT NULL,
    manager_raw TEXT NOT NULL,
    mapped_org TEXT,
    followers_count INTEGER NOT NULL,
    followers_gained INTEGER NOT NULL,
    published_videos INTEGER NOT NULL,
    views INTEGER NOT NULL,
    recommends INTEGER NOT NULL,
    comments INTEGER NOT NULL,
    shares INTEGER NOT NULL,
    likes INTEGER NOT NULL,
    PRIMARY KEY(batch_id, author_id)
);
"""

CSV_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "author_name": ("作者名称", "视频号名称", "作者昵称", "昵称"),
    "author_id": ("作者id", "视频号id", "finderuniqueid"),
    "manager_raw": ("管理员", "归属管理员", "所属管理员"),
    "followers_count": ("关注者", "粉丝数", "当前粉丝数", "总粉丝数"),
    "followers_gained": ("新增关注", "净增关注", "涨粉数", "新增粉丝"),
    "published_videos": ("发表量", "发布量", "发表视频数", "作品数"),
    "views": ("播放量", "观看量", "浏览量"),
    "recommends": ("推荐", "推荐量", "推荐数", "红心推荐"),
    "comments": ("评论量", "评论数", "评论"),
    "shares": ("分享量", "分享数", "转发量", "转发"),
    "likes": ("喜欢", "点赞", "点赞量", "点赞数", "喜欢数"),
}

NonNegInt = Annotated[int, Field(strict=True, ge=0, le=10**12)]
SignedInt = Annotated[int, Field(strict=True, ge=-(10**9), le=10**10)]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WechatMcnPeriod(ContractModel):
    range_type: Literal["7d", "30d", "custom"]
    label: str = Field(min_length=1, max_length=64)
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"

    @model_validator(mode="after")
    def check_dates(self):
        try:
            s_day = date.fromisoformat(self.start_date)
            e_day = date.fromisoformat(self.end_date)
        except ValueError as exc:
            raise ValueError("统计周期起止日期无效") from exc
        if s_day > e_day:
            raise ValueError("统计起始日期不能晚于结束日期")
        return self


class WechatMcnCompleteness(ContractModel):
    is_full_roster: bool
    search_filter_empty: bool
    total_rows: Annotated[int, Field(strict=True, ge=0, le=100_000)]
    unique_author_count: Annotated[int, Field(strict=True, ge=0, le=100_000)]

    @model_validator(mode="after")
    def check_search_flag(self):
        if self.is_full_roster and not self.search_filter_empty:
            raise ValueError("搜索框存在过滤词时不能标记为全量在册名录")
        return self


class WechatMcnAuthorMetrics(ContractModel):
    followers_count: NonNegInt
    followers_gained: SignedInt
    published_videos: NonNegInt
    views: NonNegInt
    recommends: NonNegInt
    comments: NonNegInt
    shares: NonNegInt
    likes: NonNegInt


class WechatMcnAuthorItem(ContractModel):
    author_id: str = Field(pattern=r"^sph[A-Za-z0-9_-]{4,64}$")
    author_name: str = Field(min_length=1, max_length=120)
    manager_raw: str = Field(max_length=200)
    mapped_org: str | None = Field(default=None, max_length=24)
    metrics: WechatMcnAuthorMetrics

    @field_validator("author_name", "manager_raw")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("mapped_org")
    @classmethod
    def check_mapped_org(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_org(value)


class WechatMcnAuthorBatch(ContractModel):
    schema_version: Literal["1.0"] = "1.0"
    batch_id: UUID
    platform: Literal["wechat_channels"] = "wechat_channels"
    source: Literal["mcn_video_finder_csv_export"] = "mcn_video_finder_csv_export"
    captured_at: AwareDatetime
    source_file_name: Annotated[str, Field(min_length=1, max_length=240)] | None = None
    source_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    period: WechatMcnPeriod
    completeness: WechatMcnCompleteness
    authors: list[WechatMcnAuthorItem] = Field(min_length=1, max_length=50_000)
    warnings: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_unique_authors(self):
        seen: set[str] = set()
        for item in self.authors:
            key = item.author_id.lower()
            if key in seen:
                raise ValueError(f"批次内包含重复的视频号作者 ID: {item.author_id}")
            seen.add(key)
        if self.completeness.unique_author_count != len(self.authors):
            raise ValueError("unique_author_count 与实际作者条数不一致")
        return self


def ensure_wechat_mcn_schema(archive: HotspotArchive) -> None:
    ensure_publishing_accounts_schema(archive)
    conn = sqlite3.connect(archive.path, timeout=15)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _norm_header(cell: str) -> str:
    cleaned = (cell or "").strip().lower().lstrip("\ufeff")
    return re.sub(r"[\s_\-（）()【】\[\]/%％:：·.]+", "", cleaned)


def _norm_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name or "").strip()


def _parse_int_cell(raw: str, field_label: str, row_no: int, *, allow_negative: bool = False) -> int:
    txt = (raw or "").strip().replace(",", "").replace("，", "")
    if txt in ("", "-", "--", "—"):
        return 0
    try:
        val = int(txt)
    except ValueError as exc:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」数值格式无效: {raw!r}", 422) from exc
    if not allow_negative and val < 0:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」不能为负数: {val}", 422)
    return val


def resolve_default_mcn_period(
    range_type: Literal["7d", "30d", "custom"],
    start_date: str | None = None,
    end_date: str | None = None,
    *,
    now_ts: float | None = None,
) -> WechatMcnPeriod:
    ts = time.time() if now_ts is None else now_ts
    today_sh = datetime.fromtimestamp(ts, SHANGHAI).date()
    default_end = today_sh - timedelta(days=1)

    if range_type == "custom":
        if not start_date or not end_date:
            raise DeskError("自定义统计周期须同时填写起始日期和结束日期", 422)
        e_day = date.fromisoformat(end_date)
        s_day = date.fromisoformat(start_date)
        label = f"自定义（{s_day.isoformat()} 至 {e_day.isoformat()}）"
    else:
        e_day = date.fromisoformat(end_date) if end_date else default_end
        span = 7 if range_type == "7d" else 30
        s_day = date.fromisoformat(start_date) if start_date else (e_day - timedelta(days=span - 1))
        label = "近7天数据" if range_type == "7d" else "近30天数据"

    try:
        return WechatMcnPeriod(
            range_type=range_type,
            label=label,
            start_date=s_day.isoformat(),
            end_date=e_day.isoformat(),
            timezone="Asia/Shanghai",
        )
    except ValidationError as exc:
        raise DeskError("统计周期日期范围不合法，请核对起止日期", 422) from exc


def parse_wechat_mcn_csv_bytes(
    raw_bytes: bytes,
    *,
    filename: str = "视频号机构作者视频数据.csv",
    range_type: Literal["7d", "30d", "custom"] = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    is_full_roster: bool = True,
    search_filter_empty: bool = True,
    batch_id: UUID | None = None,
    captured_at: datetime | None = None,
) -> WechatMcnAuthorBatch:
    if not raw_bytes:
        raise DeskError("上传的 CSV 文件为空", 422)
    if len(raw_bytes) > MAX_BATCH_BYTES:
        raise DeskError("上传文件体积不能超过 8 MB", 413)

    text: str | None = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise DeskError("无法识别 CSV 文件编码，请使用 UTF-8 或 GB18030 编码导出的官方表格", 422)

    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise DeskError("CSV 文件无有效内容", 422)

    alias_lookup: dict[str, str] = {}
    for canonical, aliases in CSV_COL_ALIASES.items():
        for al in aliases:
            alias_lookup[_norm_header(al)] = canonical

    header_row_idx: int | None = None
    col_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:12]):
        candidate: dict[str, int] = {}
        for c_idx, cell in enumerate(row):
            norm = _norm_header(cell)
            if norm in alias_lookup and alias_lookup[norm] not in candidate:
                candidate[alias_lookup[norm]] = c_idx
        if {"author_name", "author_id", "followers_count", "views"}.issubset(candidate.keys()):
            header_row_idx = idx
            col_map = candidate
            break

    missing_cols = sorted(set(CSV_COL_ALIASES.keys()) - set(col_map.keys()))
    if header_row_idx is None or missing_cols:
        raise DeskError(
            "未识别到视频号机构后台「作者数据」标准 11 列表头（需含作者名称、作者ID、管理员、关注者、新增关注、发表量、播放量、推荐、评论量、分享量、喜欢）",
            422,
        )

    period = resolve_default_mcn_period(range_type, start_date, end_date)
    authors: list[WechatMcnAuthorItem] = []
    seen_ids: set[str] = set()
    warnings: list[str] = []
    total_data_rows = 0
    unmapped_managers: set[str] = set()

    for r_offset, row in enumerate(rows[header_row_idx + 1:], start=header_row_idx + 2):
        if not any((c or "").strip() for c in row):
            continue
        total_data_rows += 1

        def cell(key: str) -> str:
            ci = col_map[key]
            return (row[ci] if ci < len(row) else "").strip()

        aid = cell("author_id")
        aname = cell("author_name")
        mgr = cell("manager_raw")
        if not SPH_ID_RE.fullmatch(aid):
            raise DeskError(f"CSV 第 {r_offset} 行「作者ID」格式无效（应为 sph 开头唯一标识）: {aid!r}", 422)
        if not aname:
            raise DeskError(f"CSV 第 {r_offset} 行「作者名称」为空（作者ID: {aid}）", 422)
        aid_lower = aid.lower()
        if aid_lower in seen_ids:
            if len(warnings) < 50:
                warnings.append(f"忽略重复作者ID行（第 {r_offset} 行: {aid}）")
            continue
        seen_ids.add(aid_lower)

        mapped_org = map_wechat_mcn_manager_to_org(mgr)
        if mapped_org is None and mgr:
            unmapped_managers.add(mgr)

        metrics = WechatMcnAuthorMetrics(
            followers_count=_parse_int_cell(cell("followers_count"), "关注者", r_offset),
            followers_gained=_parse_int_cell(cell("followers_gained"), "新增关注", r_offset, allow_negative=True),
            published_videos=_parse_int_cell(cell("published_videos"), "发表量", r_offset),
            views=_parse_int_cell(cell("views"), "播放量", r_offset),
            recommends=_parse_int_cell(cell("recommends"), "推荐", r_offset),
            comments=_parse_int_cell(cell("comments"), "评论量", r_offset),
            shares=_parse_int_cell(cell("shares"), "分享量", r_offset),
            likes=_parse_int_cell(cell("likes"), "喜欢", r_offset),
        )
        authors.append(
            WechatMcnAuthorItem(
                author_id=aid,
                author_name=aname[:120],
                manager_raw=mgr[:200],
                mapped_org=mapped_org,
                metrics=metrics,
            )
        )

    if not authors:
        raise DeskError("CSV 表格中没有解析到任何有效作者行", 422)

    if unmapped_managers and len(warnings) < 90:
        sample_mgrs = "、".join(sorted(unmapped_managers)[:5])
        warnings.append(f"有 {len(unmapped_managers)} 类管理员名称未识别出具体省份（如：{sample_mgrs}），已归入未标明机构")

    eff_full = bool(is_full_roster and search_filter_empty)
    cap_dt = (captured_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    return WechatMcnAuthorBatch(
        schema_version="1.0",
        batch_id=batch_id or uuid4(),
        platform="wechat_channels",
        source="mcn_video_finder_csv_export",
        captured_at=cap_dt,
        source_file_name=(filename or "视频号机构作者视频数据.csv").strip()[:240],
        source_sha256=sha256_hex,
        period=period,
        completeness=WechatMcnCompleteness(
            is_full_roster=eff_full,
            search_filter_empty=bool(search_filter_empty),
            total_rows=total_data_rows,
            unique_author_count=len(authors),
        ),
        authors=authors,
        warnings=warnings,
    )


def reconcile_wechat_mcn_matches(db: sqlite3.Connection, now_ts: float | None = None) -> dict:
    """Idempotently reconcile MCN authors against desk_publishing_accounts inside an open write transaction.

    Guarantees:
    - Never triggers UNIQUE(platform, platform_account) violations against active=0 accounts ([High-2]).
    - Preserves non-sph platform_account values (such as creator plugin v2_...@finder IDs).
    - Requires bidirectional uniqueness for nickname-based matching.
    - Clears stale matched_account_id when accounts are deactivated, renamed, or rebound ([High-3]).
    - Syncs followers_count and desk_account_follower_logs respecting observed_day freshness ([High-1]).
    """
    now = time.time() if now_ts is None else now_ts
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "desk_wechat_mcn_authors" not in tables or "desk_publishing_accounts" not in tables:
        return {"matched": 0, "backfilled_sph": 0, "conflicts": 0}

    mcn_rows = [
        dict(r)
        for r in db.execute("""
            SELECT author_id, author_name, in_latest_roster, matched_account_id, match_method,
                   match_conflict, followers_count, period_end_date
            FROM desk_wechat_mcn_authors
            ORDER BY in_latest_roster DESC, author_id ASC
        """).fetchall()
    ]
    if not mcn_rows:
        return {"matched": 0, "backfilled_sph": 0, "conflicts": 0}

    acc_rows = [
        dict(r)
        for r in db.execute("""
            SELECT id, name, platform_account, org, active, followers_count
            FROM desk_publishing_accounts
            WHERE platform = 'wechat_channels'
            ORDER BY id ASC
        """).fetchall()
    ]

    all_pa_lower: dict[str, dict] = {}
    active_sph_to_acc: dict[str, dict] = {}
    inactive_sph_to_acc: dict[str, dict] = {}
    acc_is_sph: dict[int, bool] = {}

    for acc in acc_rows:
        aid = int(acc["id"])
        raw_pa = (acc["platform_account"] or "").strip()
        pa_low = raw_pa.lower()
        is_sph = bool(raw_pa and SPH_ID_RE.fullmatch(raw_pa))
        acc_is_sph[aid] = is_sph
        if pa_low:
            all_pa_lower[pa_low] = acc
        if is_sph:
            if acc["active"] == 1:
                active_sph_to_acc[pa_low] = acc
            else:
                inactive_sph_to_acc[pa_low] = acc

    claimed_acc_ids: set[int] = set()
    resolved: dict[str, tuple[int | None, str | None, str | None]] = {}

    # Pass 1: Deterministic sph author_id match
    for m in mcn_rows:
        m_id = m["author_id"]
        m_low = m_id.lower()
        if m_low in active_sph_to_acc:
            acc = active_sph_to_acc[m_low]
            acc_id = int(acc["id"])
            claimed_acc_ids.add(acc_id)
            resolved[m_id] = (acc_id, "author_id", None)
        elif m_low in inactive_sph_to_acc:
            resolved[m_id] = (None, None, "对应平台账号已停用")

    # Pass 2: Bidirectional unique nickname match for remaining authors
    mcn_name_counts: dict[str, int] = {}
    for m in mcn_rows:
        if m["in_latest_roster"] == 1 or m["author_id"] not in resolved:
            nm = _norm_name(m["author_name"])
            if nm:
                mcn_name_counts[nm] = mcn_name_counts.get(nm, 0) + 1

    eligible_accs_by_name: dict[str, list[dict]] = {}
    for acc in acc_rows:
        acc_id = int(acc["id"])
        if acc["active"] != 1 or acc_id in claimed_acc_ids or acc_is_sph[acc_id]:
            continue
        nm = _norm_name(acc["name"])
        if nm:
            eligible_accs_by_name.setdefault(nm, []).append(acc)

    backfilled_sph = 0
    for m in mcn_rows:
        m_id = m["author_id"]
        if m_id in resolved:
            continue
        nm = _norm_name(m["author_name"])
        cands = eligible_accs_by_name.get(nm, [])
        if not cands:
            resolved[m_id] = (None, None, None)
        elif len(cands) > 1:
            resolved[m_id] = (None, None, f"平台存在 {len(cands)} 个同名在用视频号，请填写 sph 账号标识消歧")
        elif mcn_name_counts.get(nm, 0) > 1:
            resolved[m_id] = (None, None, f"MCN名册存在 {mcn_name_counts[nm]} 个同名作者，请填写 sph 账号标识消歧")
        else:
            acc = cands[0]
            acc_id = int(acc["id"])
            if acc_id in claimed_acc_ids:
                resolved[m_id] = (None, None, None)
                continue
            claimed_acc_ids.add(acc_id)
            match_method = "author_name"
            raw_pa = (acc["platform_account"] or "").strip()
            m_low = m_id.lower()
            if not raw_pa and m_low not in all_pa_lower:
                db.execute("""
                    UPDATE desk_publishing_accounts
                    SET platform_account = ?, updated_at = ?, revision = revision + 1
                    WHERE id = ? AND (platform_account IS NULL OR platform_account = '')
                """, (m_id, now, acc_id))
                all_pa_lower[m_low] = acc
                match_method = "author_id"
                backfilled_sph += 1
            resolved[m_id] = (acc_id, match_method, None)

    updates_mcn: list[tuple] = []
    matched_cnt = 0
    conflicts_cnt = 0
    has_follower_logs = "desk_account_follower_logs" in tables
    max_obs_by_acc: dict[int, str] = {}
    if has_follower_logs:
        for r in db.execute(
            "SELECT publishing_account_id, MAX(observed_day) AS max_day FROM desk_account_follower_logs GROUP BY publishing_account_id"
        ).fetchall():
            if r["max_day"]:
                max_obs_by_acc[int(r["publishing_account_id"])] = str(r["max_day"])

    acc_by_id = {int(a["id"]): a for a in acc_rows}

    for m in mcn_rows:
        m_id = m["author_id"]
        next_acc_id, next_method, next_conflict = resolved.get(m_id, (None, None, None))
        if next_acc_id is not None and m["in_latest_roster"] == 1:
            matched_cnt += 1
        if next_conflict:
            conflicts_cnt += 1
        if (
            m["matched_account_id"] != next_acc_id
            or m["match_method"] != next_method
            or m["match_conflict"] != next_conflict
        ):
            updates_mcn.append((next_acc_id, next_method, next_conflict, now, m_id))

        if next_acc_id is not None and m["in_latest_roster"] == 1:
            obs_day = m["period_end_date"]
            fol_val = int(m["followers_count"])
            if has_follower_logs and re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs_day or ""):
                db.execute("""
                    INSERT INTO desk_account_follower_logs(publishing_account_id, observed_day, followers_count, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(publishing_account_id, observed_day) DO UPDATE SET
                        followers_count = excluded.followers_count,
                        updated_at = excluded.updated_at
                """, (next_acc_id, obs_day, fol_val, now))
            prev_max_day = max_obs_by_acc.get(next_acc_id)
            cur_acc = acc_by_id.get(next_acc_id)
            if cur_acc is not None and (prev_max_day is None or obs_day >= prev_max_day or cur_acc["followers_count"] is None):
                if cur_acc["followers_count"] != fol_val:
                    db.execute(
                        "UPDATE desk_publishing_accounts SET followers_count = ?, updated_at = ? WHERE id = ?",
                        (fol_val, now, next_acc_id),
                    )
                max_obs_by_acc[next_acc_id] = max(prev_max_day or obs_day, obs_day)

    if updates_mcn:
        db.executemany("""
            UPDATE desk_wechat_mcn_authors
            SET matched_account_id = ?, match_method = ?, match_conflict = ?, updated_at = ?
            WHERE author_id = ?
        """, updates_mcn)

    return {
        "matched": matched_cnt,
        "backfilled_sph": backfilled_sph,
        "conflicts": conflicts_cnt,
    }


def make_mcn_receipt(batch_id: str, accepted_count: int, extra: dict | None = None) -> dict:
    base = {
        "status": "accepted",
        "batch_id": batch_id,
        "accepted_count": accepted_count,
        "receipt_id": batch_id,
    }
    if extra:
        base.update(extra)
    return base


def store_wechat_mcn_batch(
    desk: EditorialDesk,
    actor_id: int | None,
    batch: WechatMcnAuthorBatch,
    payload_hash: str,
    *,
    allow_roster_shrink: bool = False,
) -> tuple[dict, bool]:
    ensure_wechat_mcn_schema(desk.archive)
    batch_id = str(batch.batch_id)
    captured_iso = utc(batch.captured_at)
    now = time.time()

    # Pre-compute normalized rows outside SQLite write lock
    obs_rows: list[tuple] = []
    author_rows: list[tuple] = []
    incoming_ids: list[str] = []
    for item in batch.authors:
        eff_mapped_org = item.mapped_org or map_wechat_mcn_manager_to_org(item.manager_raw)
        if eff_mapped_org not in ORG_SET:
            eff_mapped_org = None
        m = item.metrics
        incoming_ids.append(item.author_id)
        obs_rows.append((
            batch_id,
            item.author_id,
            item.author_name,
            item.manager_raw,
            eff_mapped_org,
            m.followers_count,
            m.followers_gained,
            m.published_videos,
            m.views,
            m.recommends,
            m.comments,
            m.shares,
            m.likes,
        ))
        author_rows.append((
            item.author_id,
            item.author_name,
            item.manager_raw,
            eff_mapped_org,
            1,
            batch_id,
            batch.period.range_type,
            batch.period.label,
            batch.period.start_date,
            batch.period.end_date,
            captured_iso,
            m.followers_count,
            m.followers_gained,
            m.published_videos,
            m.views,
            m.recommends,
            m.comments,
            m.shares,
            m.likes,
            now,
        ))

    with desk.write() as db:
        prior = db.execute(
            "SELECT payload_hash, accepted_count FROM desk_wechat_mcn_batches WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        if prior:
            if prior["payload_hash"] != payload_hash:
                raise DeskError("同一批次编号已对应另一份不同的采集数据", 409)
            cov = query_wechat_mcn_coverage(db, org_scope=None)
            return make_mcn_receipt(batch_id, int(prior["accepted_count"]), {"coverage_summary": cov}), False

        latest_applied = db.execute("""
            SELECT end_date, captured_at
            FROM desk_wechat_mcn_batches
            WHERE applied_to_latest = 1
            ORDER BY end_date DESC, captured_at DESC, received_at DESC
            LIMIT 1
        """).fetchone()

        is_fresh = True
        if latest_applied is not None:
            if (batch.period.end_date, captured_iso) < (latest_applied["end_date"], latest_applied["captured_at"]):
                is_fresh = False

        if is_fresh and batch.completeness.is_full_roster:
            prev_roster_cnt = int(
                db.execute("SELECT COUNT(*) FROM desk_wechat_mcn_authors WHERE in_latest_roster = 1").fetchone()[0]
            )
            if prev_roster_cnt >= 100 and len(batch.authors) < (prev_roster_cnt * 0.5) and not allow_roster_shrink:
                raise DeskError(
                    f"当前在册作者为 {prev_roster_cnt} 人，本次全量批次仅 {len(batch.authors)} 人（骤降超过 50%），"
                    "疑似导出前未清空搜索框过滤；请核查表格或显式确认缩减名册后重试",
                    409,
                )

        db.execute("""
            INSERT INTO desk_wechat_mcn_batches(
                batch_id, payload_hash, accepted_count, captured_at, received_at,
                source, source_file_name, source_sha256, range_type, period_label,
                start_date, end_date, is_full_roster, search_filter_empty,
                applied_to_latest, uploaded_by, warnings_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            batch_id,
            payload_hash,
            len(batch.authors),
            captured_iso,
            now,
            batch.source,
            batch.source_file_name,
            batch.source_sha256,
            batch.period.range_type,
            batch.period.label,
            batch.period.start_date,
            batch.period.end_date,
            int(batch.completeness.is_full_roster),
            int(batch.completeness.search_filter_empty),
            int(is_fresh),
            actor_id,
            json_text(batch.warnings),
        ))

        db.executemany("""
            INSERT INTO desk_wechat_mcn_observations(
                batch_id, author_id, author_name, manager_raw, mapped_org,
                followers_count, followers_gained, published_videos,
                views, recommends, comments, shares, likes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, obs_rows)

        reconcile_stats = {"matched": 0, "backfilled_sph": 0, "conflicts": 0}
        if is_fresh:
            if batch.completeness.is_full_roster:
                db.execute("UPDATE desk_wechat_mcn_authors SET in_latest_roster = 0, updated_at = ?", (now,))

            db.executemany("""
                INSERT INTO desk_wechat_mcn_authors(
                    author_id, author_name, manager_raw, mapped_org, in_latest_roster,
                    latest_batch_id, period_range_type, period_label, period_start_date, period_end_date,
                    captured_at, followers_count, followers_gained, published_videos,
                    views, recommends, comments, shares, likes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(author_id) DO UPDATE SET
                    author_name = excluded.author_name,
                    manager_raw = excluded.manager_raw,
                    mapped_org = excluded.mapped_org,
                    in_latest_roster = 1,
                    latest_batch_id = excluded.latest_batch_id,
                    period_range_type = excluded.period_range_type,
                    period_label = excluded.period_label,
                    period_start_date = excluded.period_start_date,
                    period_end_date = excluded.period_end_date,
                    captured_at = excluded.captured_at,
                    followers_count = excluded.followers_count,
                    followers_gained = excluded.followers_gained,
                    published_videos = excluded.published_videos,
                    views = excluded.views,
                    recommends = excluded.recommends,
                    comments = excluded.comments,
                    shares = excluded.shares,
                    likes = excluded.likes,
                    updated_at = excluded.updated_at
            """, author_rows)

            reconcile_stats = reconcile_wechat_mcn_matches(db, now)

        if actor_id is not None:
            desk.activity(db, actor_id, "wechat_mcn_batch_import")

        cov = query_wechat_mcn_coverage(db, org_scope=None)

    return make_mcn_receipt(
        batch_id,
        len(batch.authors),
        {
            "applied_to_latest": is_fresh,
            "reconcile": reconcile_stats,
            "coverage_summary": cov,
        },
    ), True


def query_wechat_mcn_coverage(db: sqlite3.Connection, *, org_scope: str | None) -> dict:
    """Compute mathematically consistent MCN coverage stats where N_org = covered_org + uncovered_org ([Blocker-4])."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "desk_wechat_mcn_authors" not in tables:
        return {
            "has_mcn_data": False,
            "mcn_total": 0,
            "covered_count": 0,
            "uncovered_count": 0,
            "uncovered_active_count": 0,
            "coverage_rate_pct": None,
            "outside_mcn_accounts_count": 0,
            "conflict_count": 0,
            "period": None,
            "last_synced_at": None,
            "totals": {"followers_count": 0, "followers_gained": 0, "published_videos": 0, "views": 0, "interactions": 0},
            "by_org": [],
        }

    latest_batch = db.execute("""
        SELECT batch_id, range_type, period_label, start_date, end_date, captured_at, received_at, is_full_roster
        FROM desk_wechat_mcn_batches
        WHERE applied_to_latest = 1
        ORDER BY end_date DESC, captured_at DESC, received_at DESC
        LIMIT 1
    """).fetchone()

    params: tuple = ()
    where_org = ""
    if org_scope is not None:
        where_org = "AND COALESCE(p.org, m.mapped_org) = ?"
        params = (org_scope,)

    rows = db.execute(f"""
        SELECT
            COALESCE(p.org, m.mapped_org) AS effective_org,
            CASE WHEN p.id IS NOT NULL THEN 1 ELSE 0 END AS is_covered,
            m.followers_count,
            m.followers_gained,
            m.published_videos,
            m.views,
            m.recommends,
            m.comments,
            m.shares,
            m.likes,
            m.match_conflict,
            p.id AS matched_pid
        FROM desk_wechat_mcn_authors m
        LEFT JOIN desk_publishing_accounts p
            ON p.id = m.matched_account_id AND p.active = 1 AND p.platform = 'wechat_channels'
        WHERE m.in_latest_roster = 1 {where_org}
    """, params).fetchall()

    mcn_total = len(rows)
    covered_count = 0
    uncovered_active = 0
    conflict_count = 0
    tot_fol = 0
    tot_gain = 0
    tot_vids = 0
    tot_views = 0
    tot_inter = 0
    matched_pids: set[int] = set()
    org_buckets: dict[str, dict] = {}

    for r in rows:
        eff_org = r["effective_org"] or "未标明机构"
        cov = int(r["is_covered"]) == 1
        vids = int(r["published_videos"] or 0)
        views = int(r["views"] or 0)
        inter = int(r["recommends"] or 0) + int(r["comments"] or 0) + int(r["shares"] or 0) + int(r["likes"] or 0)
        fol = int(r["followers_count"] or 0)
        gain = int(r["followers_gained"] or 0)

        if cov:
            covered_count += 1
            if r["matched_pid"] is not None:
                matched_pids.add(int(r["matched_pid"]))
        elif views > 0 or vids > 0:
            uncovered_active += 1

        if r["match_conflict"]:
            conflict_count += 1

        tot_fol += fol
        tot_gain += gain
        tot_vids += vids
        tot_views += views
        tot_inter += inter

        b = org_buckets.setdefault(eff_org, {
            "org": eff_org,
            "mcn_total": 0,
            "covered_count": 0,
            "uncovered_count": 0,
            "uncovered_active_count": 0,
            "followers_count": 0,
            "published_videos": 0,
            "views": 0,
            "interactions": 0,
        })
        b["mcn_total"] += 1
        if cov:
            b["covered_count"] += 1
        else:
            b["uncovered_count"] += 1
            if views > 0 or vids > 0:
                b["uncovered_active_count"] += 1
        b["followers_count"] += fol
        b["published_videos"] += vids
        b["views"] += views
        b["interactions"] += inter

    uncovered_count = mcn_total - covered_count
    coverage_rate_pct = round((covered_count / mcn_total) * 100.0, 2) if mcn_total > 0 else None

    by_org_list: list[dict] = []
    for b in sorted(org_buckets.values(), key=lambda x: (-x["mcn_total"], x["org"])):
        b_tot = b["mcn_total"]
        b["coverage_rate_pct"] = round((b["covered_count"] / b_tot) * 100.0, 2) if b_tot > 0 else None
        by_org_list.append(b)

    # Count active platform wechat_channels accounts NOT in MCN roster (isolated from coverage numerator)
    if org_scope is not None:
        plat_wc_rows = db.execute("""
            SELECT id FROM desk_publishing_accounts
            WHERE platform = 'wechat_channels' AND active = 1 AND org = ?
        """, (org_scope,)).fetchall()
    else:
        plat_wc_rows = db.execute("""
            SELECT id FROM desk_publishing_accounts
            WHERE platform = 'wechat_channels' AND active = 1
        """).fetchall()
    all_matched_global = {
        int(r[0])
        for r in db.execute("""
            SELECT matched_account_id FROM desk_wechat_mcn_authors
            WHERE in_latest_roster = 1 AND matched_account_id IS NOT NULL
        """).fetchall()
    }
    outside_mcn_cnt = sum(1 for r in plat_wc_rows if int(r["id"]) not in all_matched_global)

    period_obj = None
    last_synced_at = None
    if latest_batch is not None:
        period_obj = {
            "batch_id": latest_batch["batch_id"],
            "range_type": latest_batch["range_type"],
            "label": latest_batch["period_label"],
            "start_date": latest_batch["start_date"],
            "end_date": latest_batch["end_date"],
            "captured_at": latest_batch["captured_at"],
            "is_full_roster": bool(latest_batch["is_full_roster"]),
        }
        last_synced_at = iso(float(latest_batch["received_at"]))

    return {
        "has_mcn_data": latest_batch is not None and mcn_total > 0 or (latest_batch is not None),
        "mcn_total": mcn_total,
        "covered_count": covered_count,
        "uncovered_count": uncovered_count,
        "uncovered_active_count": uncovered_active,
        "coverage_rate_pct": coverage_rate_pct,
        "outside_mcn_accounts_count": outside_mcn_cnt,
        "conflict_count": conflict_count,
        "period": period_obj,
        "last_synced_at": last_synced_at,
        "totals": {
            "followers_count": tot_fol,
            "followers_gained": tot_gain,
            "published_videos": tot_vids,
            "views": tot_views,
            "interactions": tot_inter,
        },
        "by_org": by_org_list,
    }


SORT_SQL_MAP: dict[str, str] = {
    "views": "m.views",
    "followers_count": "m.followers_count",
    "published_videos": "m.published_videos",
    "followers_gained": "m.followers_gained",
    "interactions": "(m.recommends + m.comments + m.shares + m.likes)",
    "recommends": "m.recommends",
    "likes": "m.likes",
    "shares": "m.shares",
    "comments": "m.comments",
}


def query_wechat_mcn_authors_page(
    db: sqlite3.Connection,
    *,
    actor: dict,
    requested_org: str | None = None,
    coverage: Literal["all", "covered", "uncovered", "uncovered_active"] = "all",
    q: str = "",
    sort_by: str = "views",
    sort_dir: Literal["desc", "asc"] = "desc",
    limit: int = 50,
    offset: int = 0,
) -> dict:
    # Special HQ-only filter value "__unmapped__" for authors without province marker
    unmapped_only = False
    if requested_org == "__unmapped__":
        if not is_hq_actor(actor):
            raise DeskError("分省机构成员仅限查看本机构数据", 403)
        org_scope = None
        unmapped_only = True
    else:
        org_scope = effective_org_scope(actor, requested_org)

    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "desk_wechat_mcn_authors" not in tables:
        return {"total": 0, "limit": limit, "offset": offset, "items": []}

    clauses = ["m.in_latest_roster = 1"]
    params: list = []

    if unmapped_only:
        clauses.append("COALESCE(p.org, m.mapped_org) IS NULL")
    elif org_scope is not None:
        clauses.append("COALESCE(p.org, m.mapped_org) = ?")
        params.append(org_scope)

    if coverage == "covered":
        clauses.append("p.id IS NOT NULL")
    elif coverage == "uncovered":
        clauses.append("p.id IS NULL")
    elif coverage == "uncovered_active":
        clauses.append("p.id IS NULL AND (m.views > 0 OR m.published_videos > 0)")

    q_clean = (q or "").strip()
    if q_clean:
        like_pat = f"%{q_clean.lower()}%"
        clauses.append("""(
            LOWER(m.author_name) LIKE ?
            OR LOWER(m.author_id) LIKE ?
            OR LOWER(m.manager_raw) LIKE ?
            OR LOWER(COALESCE(p.name, '')) LIKE ?
            OR LOWER(COALESCE(u.display_name, '')) LIKE ?
        )""")
        params.extend([like_pat, like_pat, like_pat, like_pat, like_pat])

    where_sql = " AND ".join(clauses)
    sort_expr = SORT_SQL_MAP.get(sort_by, "m.views")
    dir_sql = "ASC" if sort_dir == "asc" else "DESC"

    base_from = """
        FROM desk_wechat_mcn_authors m
        LEFT JOIN desk_publishing_accounts p
            ON p.id = m.matched_account_id AND p.active = 1 AND p.platform = 'wechat_channels'
        LEFT JOIN desk_accounts u
            ON u.id = p.owner_id
    """

    total = int(db.execute(f"SELECT COUNT(*) {base_from} WHERE {where_sql}", params).fetchone()[0])

    rows = db.execute(f"""
        SELECT
            m.author_id,
            m.author_name,
            m.manager_raw,
            m.mapped_org,
            COALESCE(p.org, m.mapped_org) AS effective_org,
            m.followers_count,
            m.followers_gained,
            m.published_videos,
            m.views,
            m.recommends,
            m.comments,
            m.shares,
            m.likes,
            (m.recommends + m.comments + m.shares + m.likes) AS interactions,
            m.period_label,
            m.period_start_date,
            m.period_end_date,
            m.match_method,
            m.match_conflict,
            p.id AS publishing_account_id,
            p.name AS publishing_account_name,
            p.org AS publishing_account_org,
            u.display_name AS owner_name
        {base_from}
        WHERE {where_sql}
        ORDER BY {sort_expr} {dir_sql}, m.followers_count DESC, m.author_id ASC
        LIMIT ? OFFSET ?
    """, [*params, limit, offset]).fetchall()

    items: list[dict] = []
    for r in rows:
        is_cov = r["publishing_account_id"] is not None
        m_org = r["mapped_org"]
        p_org = r["publishing_account_org"]
        items.append({
            "author_id": r["author_id"],
            "author_name": r["author_name"],
            "manager_raw": r["manager_raw"],
            "mcn_mapped_org": m_org,
            "effective_org": r["effective_org"] or "未标明机构",
            "is_covered": is_cov,
            "coverage_status": "covered" if is_cov else "uncovered",
            "publishing_account_id": r["publishing_account_id"],
            "publishing_account_name": r["publishing_account_name"],
            "publishing_account_org": p_org,
            "owner_name": r["owner_name"],
            "org_mismatch": bool(is_cov and m_org and p_org and m_org != p_org),
            "match_method": r["match_method"] if is_cov else None,
            "match_conflict": r["match_conflict"],
            "followers_count": int(r["followers_count"]),
            "followers_gained": int(r["followers_gained"]),
            "published_videos": int(r["published_videos"]),
            "views": int(r["views"]),
            "recommends": int(r["recommends"]),
            "comments": int(r["comments"]),
            "shares": int(r["shares"]),
            "likes": int(r["likes"]),
            "interactions": int(r["interactions"]),
            "period_label": r["period_label"],
            "period_start_date": r["period_start_date"],
            "period_end_date": r["period_end_date"],
        })

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


def _is_hq_admin_actor(actor: dict | None, owner_usernames: frozenset[str]) -> bool:
    if not actor or actor.get("must_change_password"):
        return False
    is_super = bool(actor.get("is_super_admin")) or (actor.get("username", "").lower() in owner_usernames)
    if is_super:
        return True
    return actor.get("role") in ("admin", "editor") and is_hq_actor(actor)


def wechat_mcn_collector_router(
    desk: EditorialDesk,
    session_cookie: str,
    *,
    write_token: str,
    team_owner_username: str = "",
) -> APIRouter:
    ensure_wechat_mcn_schema(desk.archive)
    router = APIRouter()
    owner_usernames = frozenset(
        u.strip().lower() for u in (team_owner_username or "").split(",") if u.strip()
    )

    @router.post(UPLOAD_PATH, status_code=201)
    async def upload_wechat_mcn_batch(
        request: Request,
        response: Response,
        key: Annotated[str, Header(alias="Idempotency-Key")],
        allow_roster_shrink: bool = Query(default=False),
    ):
        auth_header = (request.headers.get("authorization") or "").strip()
        actor_id: int | None = None

        if auth_header:
            scheme, _, cred = auth_header.partition(" ")
            dedicated_tok = os.getenv("HOTSPOT_MCN_INGEST_TOKEN", "").strip()
            valid_tokens = [t for t in (write_token, dedicated_tok) if t and len(t) >= 24]
            if scheme.lower() != "bearer" or not cred or not any(
                secrets.compare_digest(cred.encode("utf-8"), expected.encode("utf-8"))
                for expected in valid_tokens
            ):
                raise DeskError("写入令牌无效或已过期", 401)
        else:
            origin = request.headers.get("origin") or ""
            if origin not in ALLOWED_MCN_EXTENSION_ORIGINS:
                raise DeskError("请配置 Bearer 写入令牌，或从视频号MCN采集插件上传", 403)
            actor = await run_in_threadpool(desk.account, request.cookies.get(session_cookie))
            if not actor or actor.get("must_change_password"):
                raise DeskError("请先用同一浏览器登录矩阵看板工作台，或在插件中填写写入令牌", 401)
            if not _is_hq_admin_actor(actor, owner_usernames):
                raise DeskError("仅总部管理员或超级管理员可同步全机构 MCN 作者名录", 403)
            actor_id = int(actor["id"])

        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BATCH_BYTES:
                raise DeskError("单次上报批次不能超过 8 MB", 413)
            raw.extend(chunk)

        try:
            batch = WechatMcnAuthorBatch.model_validate_json(bytes(raw))
        except ValidationError:
            raise DeskError("采集批次不符合视频号 MCN 作者数据契约 v1.0", 422) from None

        if key != str(batch.batch_id):
            raise DeskError("Idempotency-Key 请求头与批次 batch_id 不一致", 422)

        payload_hash = hashlib.sha256(json_text(batch.model_dump(mode="json")).encode("utf-8")).hexdigest()
        receipt, created = await run_in_threadpool(
            store_wechat_mcn_batch,
            desk,
            actor_id,
            batch,
            payload_hash,
            allow_roster_shrink=allow_roster_shrink,
        )
        if not created:
            response.status_code = 200
        return receipt

    return router
