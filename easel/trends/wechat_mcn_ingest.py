"""WeChat Channels MCN institution author roster, cooperation ledger & single-video metrics ingest, coverage reconciliation, and query helpers."""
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
COOP_UPLOAD_PATH = "/api/v1/collectors/wechat-channels/cooperation-batches"
VIDEO_UPLOAD_PATH = "/api/v1/collectors/wechat-channels/video-detail-batches"

WECHAT_MCN_EXTENSION_ORIGIN = "chrome-extension://pdafbbgmeoplemdiilimlnddjljejelp"
ALLOWED_MCN_EXTENSION_ORIGINS = frozenset({WECHAT_MCN_EXTENSION_ORIGIN, EXTENSION_ORIGIN})
MAX_BATCH_BYTES = 20 * 1024 * 1024
SPH_ID_RE = re.compile(r"^sph[A-Za-z0-9_-]{4,64}$", re.IGNORECASE)
EMPTY_DASH_VALUES = frozenset({"", "-", "--", "—"})

AUTHORS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS desk_wechat_mcn_authors (
    author_id TEXT PRIMARY KEY,
    author_name TEXT NOT NULL,
    manager_raw TEXT NOT NULL DEFAULT '',
    mapped_org TEXT,
    in_latest_roster INTEGER NOT NULL DEFAULT 1 CHECK(in_latest_roster IN (0,1)),
    in_latest_stat_roster INTEGER NOT NULL DEFAULT 0 CHECK(in_latest_stat_roster IN (0,1)),
    in_latest_coop_roster INTEGER NOT NULL DEFAULT 0 CHECK(in_latest_coop_roster IN (0,1)),
    matched_account_id INTEGER REFERENCES desk_publishing_accounts(id),
    match_method TEXT CHECK(match_method IN ('author_id','author_name') OR match_method IS NULL),
    match_conflict TEXT,
    latest_batch_id TEXT REFERENCES desk_wechat_mcn_batches(batch_id),
    period_range_type TEXT,
    period_label TEXT,
    period_start_date TEXT,
    period_end_date TEXT,
    captured_at TEXT,
    followers_count INTEGER NOT NULL DEFAULT 0,
    followers_gained INTEGER NOT NULL DEFAULT 0,
    published_videos INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    recommends INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    latest_coop_batch_id TEXT REFERENCES desk_wechat_mcn_coop_batches(batch_id),
    coop_captured_at TEXT,
    coop_start_date TEXT,
    coop_end_date TEXT,
    coop_manager_raw TEXT NOT NULL DEFAULT '',
    coop_mapped_org TEXT,
    content_mgmt_authorized INTEGER CHECK(content_mgmt_authorized IN (0,1) OR content_mgmt_authorized IS NULL),
    comment_mgmt_authorized INTEGER CHECK(comment_mgmt_authorized IN (0,1) OR comment_mgmt_authorized IS NULL),
    is_verified INTEGER CHECK(is_verified IN (0,1) OR is_verified IS NULL),
    verification_type TEXT CHECK(verification_type IN ('none','personal','enterprise','other') OR verification_type IS NULL),
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_roster_org
    ON desk_wechat_mcn_authors(in_latest_roster, mapped_org);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_matched
    ON desk_wechat_mcn_authors(matched_account_id);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_coop_end
    ON desk_wechat_mcn_authors(in_latest_roster, coop_end_date);
"""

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

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_coop_batches (
    batch_id TEXT PRIMARY KEY,
    payload_hash TEXT NOT NULL,
    accepted_count INTEGER NOT NULL,
    captured_at TEXT NOT NULL,
    received_at REAL NOT NULL,
    source TEXT NOT NULL,
    source_file_name TEXT,
    source_sha256 TEXT,
    is_full_roster INTEGER NOT NULL CHECK(is_full_roster IN (0,1)),
    search_filter_empty INTEGER NOT NULL CHECK(search_filter_empty IN (0,1)),
    expiring_only_unchecked INTEGER NOT NULL DEFAULT 1 CHECK(expiring_only_unchecked IN (0,1)),
    verified_observed_count INTEGER NOT NULL DEFAULT 0,
    applied_to_latest INTEGER NOT NULL DEFAULT 1 CHECK(applied_to_latest IN (0,1)),
    uploaded_by INTEGER REFERENCES desk_accounts(id),
    warnings_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_coop_batches_fresh
    ON desk_wechat_mcn_coop_batches(captured_at DESC, received_at DESC);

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

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_coop_observations (
    batch_id TEXT NOT NULL REFERENCES desk_wechat_mcn_coop_batches(batch_id),
    author_id TEXT NOT NULL,
    author_name TEXT NOT NULL,
    coop_start_date TEXT NOT NULL,
    coop_end_date TEXT NOT NULL,
    manager_raw TEXT NOT NULL,
    mapped_org TEXT,
    content_mgmt_authorized INTEGER NOT NULL CHECK(content_mgmt_authorized IN (0,1)),
    comment_mgmt_authorized INTEGER NOT NULL CHECK(comment_mgmt_authorized IN (0,1)),
    is_verified INTEGER CHECK(is_verified IN (0,1) OR is_verified IS NULL),
    verification_type TEXT CHECK(verification_type IN ('none','personal','enterprise','other') OR verification_type IS NULL),
    PRIMARY KEY(batch_id, author_id)
);

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_video_batches (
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
    is_full_export INTEGER NOT NULL CHECK(is_full_export IN (0,1)),
    all_metrics_checked INTEGER NOT NULL DEFAULT 1 CHECK(all_metrics_checked IN (0,1)),
    applied_to_latest INTEGER NOT NULL DEFAULT 1 CHECK(applied_to_latest IN (0,1)),
    uploaded_by INTEGER REFERENCES desk_accounts(id),
    warnings_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_video_batches_fresh
    ON desk_wechat_mcn_video_batches(end_date DESC, captured_at DESC, received_at DESC);

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_videos (
    video_id TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL,
    publish_date TEXT NOT NULL,
    matched_author_id TEXT,
    match_conflict TEXT,
    in_latest_batch INTEGER NOT NULL DEFAULT 1 CHECK(in_latest_batch IN (0,1)),
    latest_batch_id TEXT NOT NULL REFERENCES desk_wechat_mcn_video_batches(batch_id),
    period_range_type TEXT NOT NULL,
    period_label TEXT NOT NULL,
    period_start_date TEXT NOT NULL,
    period_end_date TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    completion_rate_pct REAL,
    avg_play_duration_sec REAL,
    views INTEGER NOT NULL DEFAULT 0,
    recommends INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    shares_raw INTEGER,
    follows INTEGER NOT NULL DEFAULT 0,
    chat_timeline_shares INTEGER NOT NULL DEFAULT 0,
    set_ringtone INTEGER NOT NULL DEFAULT 0,
    set_status INTEGER NOT NULL DEFAULT 0,
    set_moments_cover INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_videos_latest_views
    ON desk_wechat_mcn_videos(in_latest_batch, views DESC);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_videos_matched_author
    ON desk_wechat_mcn_videos(matched_author_id);
CREATE INDEX IF NOT EXISTS desk_wechat_mcn_videos_pub_date
    ON desk_wechat_mcn_videos(in_latest_batch, publish_date DESC);

CREATE TABLE IF NOT EXISTS desk_wechat_mcn_video_observations (
    batch_id TEXT NOT NULL REFERENCES desk_wechat_mcn_video_batches(batch_id),
    video_id TEXT NOT NULL,
    description TEXT NOT NULL,
    author_name TEXT NOT NULL,
    publish_date TEXT NOT NULL,
    completion_rate_pct REAL,
    avg_play_duration_sec REAL,
    views INTEGER NOT NULL,
    recommends INTEGER NOT NULL,
    likes INTEGER NOT NULL,
    comments INTEGER NOT NULL,
    shares INTEGER NOT NULL,
    shares_raw INTEGER,
    follows INTEGER NOT NULL,
    chat_timeline_shares INTEGER NOT NULL,
    set_ringtone INTEGER NOT NULL,
    set_status INTEGER NOT NULL,
    set_moments_cover INTEGER NOT NULL,
    PRIMARY KEY(batch_id, video_id)
);
"""

CSV_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "author_name": ("作者名称", "视频号名称", "作者昵称", "昵称"),
    "author_id": ("作者id", "视频号id", "finderuniqueid"),
    "manager_raw": ("管理员", "归属管理员", "所属管理员", "负责管理员"),
    "followers_count": ("关注者", "粉丝数", "当前粉丝数", "总粉丝数"),
    "followers_gained": ("新增关注", "净增关注", "涨粉数", "新增粉丝"),
    "published_videos": ("发表量", "发布量", "发表视频数", "作品数"),
    "views": ("播放量", "观看量", "浏览量"),
    "recommends": ("推荐", "推荐量", "推荐数", "红心推荐"),
    "comments": ("评论量", "评论数", "评论"),
    "shares": ("分享量", "分享数", "转发量", "转发"),
    "likes": ("喜欢", "点赞", "点赞量", "点赞数", "喜欢数"),
}

COOP_CSV_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "author_name": ("作者信息", "作者名称", "视频号名称", "作者昵称"),
    "author_id": ("作者id", "视频号id", "finderuniqueid"),
    "coop_start_date": ("合作开始时间", "签约开始时间", "开始时间"),
    "coop_end_date": ("合作结束时间", "签约结束时间", "结束时间"),
    "manager_raw": ("负责管理员", "管理员", "归属管理员", "所属管理员"),
    "content_mgmt": ("内容管理", "内容管理授权", "代发表授权"),
    "comment_mgmt": ("评论管理", "评论管理授权", "代评论授权"),
}

VIDEO_CSV_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "description": ("视频描述", "视频标题", "作品描述", "视频"),
    "video_id": ("视频id", "作品id", "exportid"),
    "author_name": ("作者昵称", "作者名称", "视频号名称", "昵称"),
    "publish_date": ("发布时间", "发表时间", "创建时间"),
    "completion_rate": ("完播率",),
    "avg_play_duration": ("平均播放时长", "平均观看时长"),
    "views": ("播放量", "播放", "观看量"),
    "recommends": ("推荐", "推荐量", "红心推荐"),
    "likes": ("喜欢", "点赞", "点赞量"),
    "comments": ("评论量", "评论数", "评论"),
    "shares_raw": ("分享量", "分享数", "分享"),
    "follows": ("关注量", "关注", "新增关注"),
    "chat_timeline_shares": ("转发聊天和朋友圈", "转发好友和朋友圈"),
    "set_ringtone": ("设为铃声",),
    "set_status": ("设为状态",),
    "set_moments_cover": ("设为朋友圈封面",),
}

NonNegInt = Annotated[int, Field(strict=True, ge=0, le=10**12)]
SignedInt = Annotated[int, Field(strict=True, ge=-(10**9), le=10**10)]
VerificationType = Literal["none", "personal", "enterprise", "other"]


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


# --- Dataset A: Cooperation Roster Models ---

class WechatMcnCoopCompleteness(ContractModel):
    is_full_roster: bool
    search_filter_empty: bool
    expiring_only_unchecked: bool = True
    total_rows: Annotated[int, Field(strict=True, ge=0, le=100_000)]
    unique_author_count: Annotated[int, Field(strict=True, ge=0, le=100_000)]
    verified_observed_count: Annotated[int, Field(strict=True, ge=0, le=100_000)] = 0

    @model_validator(mode="after")
    def check_full_flags(self):
        if self.is_full_roster and (not self.search_filter_empty or not self.expiring_only_unchecked):
            raise ValueError("存在搜索词或即将到期过滤时不能标记为全量合作作者名册")
        return self


class WechatMcnCoopAuthorItem(ContractModel):
    author_id: str = Field(pattern=r"^sph[A-Za-z0-9_-]{4,64}$")
    author_name: str = Field(min_length=1, max_length=120)
    coop_start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    coop_end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    manager_raw: str = Field(max_length=200)
    mapped_org: str | None = Field(default=None, max_length=24)
    content_mgmt_authorized: bool
    comment_mgmt_authorized: bool
    is_verified: bool | None = None
    verification_type: VerificationType | None = None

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

    @model_validator(mode="after")
    def check_dates_and_verification_pair(self):
        try:
            date.fromisoformat(self.coop_start_date)
            date.fromisoformat(self.coop_end_date)
        except ValueError as exc:
            raise ValueError("合作起止日期无效") from exc
        if self.is_verified is None:
            if self.verification_type is not None:
                raise ValueError("is_verified 为 null 时 verification_type 必须同时为 null")
        elif self.is_verified is False:
            if self.verification_type != "none":
                raise ValueError("is_verified 为 false 时 verification_type 必须为 'none'")
        else:
            if self.verification_type not in ("personal", "enterprise", "other"):
                raise ValueError("is_verified 为 true 时 verification_type 须为 'personal'、'enterprise' 或 'other'")
        return self


class WechatMcnCooperationBatch(ContractModel):
    schema_version: Literal["1.0"] = "1.0"
    batch_id: UUID
    platform: Literal["wechat_channels"] = "wechat_channels"
    source: Literal["mcn_member_video_csv_export"] = "mcn_member_video_csv_export"
    captured_at: AwareDatetime
    source_file_name: Annotated[str, Field(min_length=1, max_length=240)] | None = None
    source_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    completeness: WechatMcnCoopCompleteness
    authors: list[WechatMcnCoopAuthorItem] = Field(min_length=1, max_length=50_000)
    warnings: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_unique_authors(self):
        seen: set[str] = set()
        for item in self.authors:
            key = item.author_id.lower()
            if key in seen:
                raise ValueError(f"批次内包含重复的合作作者 ID: {item.author_id}")
            seen.add(key)
        if self.completeness.unique_author_count != len(self.authors):
            raise ValueError("unique_author_count 与实际合作作者条数不一致")
        return self


# --- Dataset B: Single Video Detail Models ---

class WechatMcnVideoCompleteness(ContractModel):
    is_full_export: bool
    all_metrics_checked: bool = True
    total_rows: Annotated[int, Field(strict=True, ge=0, le=200_000)]
    unique_video_count: Annotated[int, Field(strict=True, ge=0, le=200_000)]

    @model_validator(mode="after")
    def check_metrics_flag(self):
        if self.is_full_export and not self.all_metrics_checked:
            raise ValueError("未勾选全部数据类型时不能标记为完整单篇视频导出")
        return self


class WechatMcnVideoMetrics(ContractModel):
    views: NonNegInt
    recommends: NonNegInt
    likes: NonNegInt
    comments: NonNegInt
    shares: NonNegInt
    shares_raw: NonNegInt | None = None
    follows: NonNegInt
    chat_timeline_shares: NonNegInt
    set_ringtone: NonNegInt
    set_status: NonNegInt
    set_moments_cover: NonNegInt


class WechatMcnVideoItem(ContractModel):
    video_id: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    author_name: str = Field(min_length=1, max_length=120)
    publish_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    completion_rate_pct: Annotated[float, Field(ge=0.0, le=1000.0)] | None = None
    avg_play_duration_sec: Annotated[float, Field(ge=0.0, le=86400.0)] | None = None
    metrics: WechatMcnVideoMetrics

    @field_validator("video_id", "author_name")
    @classmethod
    def strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("视频ID与作者昵称不能为空")
        return cleaned

    @field_validator("description")
    @classmethod
    def normalize_desc(cls, value: str) -> str:
        return (value or "").replace("\r\n", "\n").strip()

    @model_validator(mode="after")
    def check_publish_date(self):
        try:
            date.fromisoformat(self.publish_date)
        except ValueError as exc:
            raise ValueError("发布日期格式无效") from exc
        return self


class WechatMcnVideoDetailBatch(ContractModel):
    schema_version: Literal["1.0"] = "1.0"
    batch_id: UUID
    platform: Literal["wechat_channels"] = "wechat_channels"
    source: Literal["mcn_single_video_csv_export"] = "mcn_single_video_csv_export"
    captured_at: AwareDatetime
    source_file_name: Annotated[str, Field(min_length=1, max_length=240)] | None = None
    source_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    period: WechatMcnPeriod
    completeness: WechatMcnVideoCompleteness
    videos: list[WechatMcnVideoItem] = Field(min_length=1, max_length=100_000)
    warnings: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_unique_videos(self):
        seen: set[str] = set()
        for item in self.videos:
            if item.video_id in seen:
                raise ValueError(f"批次内包含重复的视频ID: {item.video_id}")
            seen.add(item.video_id)
        if self.completeness.unique_video_count != len(self.videos):
            raise ValueError("unique_video_count 与实际视频条数不一致")
        return self


def _migrate_legacy_authors_table_if_needed(conn: sqlite3.Connection) -> None:
    """Losslessly rebuild v0.1.0 desk_wechat_mcn_authors when latest_batch_id has NOT NULL constraint ([Blocker-1])."""
    cols = conn.execute("PRAGMA table_info(desk_wechat_mcn_authors)").fetchall()
    if not cols:
        return
    col_by_name = {r[1]: r for r in cols}
    latest_batch_notnull = bool(col_by_name.get("latest_batch_id", (0, "", "", 0))[3] == 1)
    missing_coop = "in_latest_coop_roster" not in col_by_name
    if not latest_batch_notnull and not missing_coop:
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TABLE IF EXISTS desk_wechat_mcn_authors_v2")
        conn.execute("""
            CREATE TABLE desk_wechat_mcn_authors_v2 (
                author_id TEXT PRIMARY KEY,
                author_name TEXT NOT NULL,
                manager_raw TEXT NOT NULL DEFAULT '',
                mapped_org TEXT,
                in_latest_roster INTEGER NOT NULL DEFAULT 1 CHECK(in_latest_roster IN (0,1)),
                in_latest_stat_roster INTEGER NOT NULL DEFAULT 0 CHECK(in_latest_stat_roster IN (0,1)),
                in_latest_coop_roster INTEGER NOT NULL DEFAULT 0 CHECK(in_latest_coop_roster IN (0,1)),
                matched_account_id INTEGER REFERENCES desk_publishing_accounts(id),
                match_method TEXT CHECK(match_method IN ('author_id','author_name') OR match_method IS NULL),
                match_conflict TEXT,
                latest_batch_id TEXT REFERENCES desk_wechat_mcn_batches(batch_id),
                period_range_type TEXT,
                period_label TEXT,
                period_start_date TEXT,
                period_end_date TEXT,
                captured_at TEXT,
                followers_count INTEGER NOT NULL DEFAULT 0,
                followers_gained INTEGER NOT NULL DEFAULT 0,
                published_videos INTEGER NOT NULL DEFAULT 0,
                views INTEGER NOT NULL DEFAULT 0,
                recommends INTEGER NOT NULL DEFAULT 0,
                comments INTEGER NOT NULL DEFAULT 0,
                shares INTEGER NOT NULL DEFAULT 0,
                likes INTEGER NOT NULL DEFAULT 0,
                latest_coop_batch_id TEXT REFERENCES desk_wechat_mcn_coop_batches(batch_id),
                coop_captured_at TEXT,
                coop_start_date TEXT,
                coop_end_date TEXT,
                coop_manager_raw TEXT NOT NULL DEFAULT '',
                coop_mapped_org TEXT,
                content_mgmt_authorized INTEGER CHECK(content_mgmt_authorized IN (0,1) OR content_mgmt_authorized IS NULL),
                comment_mgmt_authorized INTEGER CHECK(comment_mgmt_authorized IN (0,1) OR comment_mgmt_authorized IS NULL),
                is_verified INTEGER CHECK(is_verified IN (0,1) OR is_verified IS NULL),
                verification_type TEXT CHECK(verification_type IN ('none','personal','enterprise','other') OR verification_type IS NULL),
                updated_at REAL NOT NULL
            )
        """)
        conn.execute("""
            INSERT INTO desk_wechat_mcn_authors_v2 (
                author_id, author_name, manager_raw, mapped_org,
                in_latest_roster, in_latest_stat_roster, in_latest_coop_roster,
                matched_account_id, match_method, match_conflict,
                latest_batch_id, period_range_type, period_label, period_start_date, period_end_date,
                captured_at, followers_count, followers_gained, published_videos,
                views, recommends, comments, shares, likes, updated_at
            )
            SELECT
                author_id, author_name, manager_raw, mapped_org,
                in_latest_roster, in_latest_roster, 0,
                matched_account_id, match_method, match_conflict,
                latest_batch_id, period_range_type, period_label, period_start_date, period_end_date,
                captured_at, followers_count, followers_gained, published_videos,
                views, recommends, comments, shares, likes, updated_at
            FROM desk_wechat_mcn_authors
        """)
        conn.execute("DROP TABLE desk_wechat_mcn_authors")
        conn.execute("ALTER TABLE desk_wechat_mcn_authors_v2 RENAME TO desk_wechat_mcn_authors")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_roster_org
                ON desk_wechat_mcn_authors(in_latest_roster, mapped_org)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_matched
                ON desk_wechat_mcn_authors(matched_account_id)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS desk_wechat_mcn_authors_coop_end
                ON desk_wechat_mcn_authors(in_latest_roster, coop_end_date)
        """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def ensure_wechat_mcn_schema(archive: HotspotArchive) -> None:
    ensure_publishing_accounts_schema(archive)
    conn = sqlite3.connect(archive.path, timeout=15)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.executescript(SCHEMA)
        _migrate_legacy_authors_table_if_needed(conn)
        conn.executescript(AUTHORS_TABLE_DDL)
        conn.commit()
    finally:
        conn.close()


def _norm_header(cell: str) -> str:
    cleaned = (cell or "").strip().lower().lstrip("\ufeff")
    return re.sub(r"[\s_\-（）()【】\[\]/%％:：·.]+", "", cleaned)


def _norm_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name or "").strip()


def _decode_csv_text(raw_bytes: bytes) -> str:
    if not raw_bytes:
        raise DeskError("上传的 CSV 文件为空", 422)
    if len(raw_bytes) > MAX_BATCH_BYTES:
        raise DeskError("上传文件体积不能超过 20 MB", 413)
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    raise DeskError("无法识别 CSV 文件编码，请使用 UTF-8 或 GB18030 编码导出的官方表格", 422)


def _locate_csv_header(
    rows: list[list[str]],
    alias_dict: dict[str, tuple[str, ...]],
    anchor_cols: set[str],
) -> tuple[int | None, dict[str, int]]:
    alias_lookup: dict[str, str] = {}
    for canonical, aliases in alias_dict.items():
        for al in aliases:
            alias_lookup[_norm_header(al)] = canonical

    for idx, row in enumerate(rows[:12]):
        candidate: dict[str, int] = {}
        for c_idx, cell in enumerate(row):
            norm = _norm_header(cell)
            if norm in alias_lookup and alias_lookup[norm] not in candidate:
                candidate[alias_lookup[norm]] = c_idx
        if anchor_cols.issubset(candidate.keys()):
            return idx, candidate
    return None, {}


def detect_wechat_mcn_csv_kind(rows: list[list[str]]) -> Literal["author", "cooperation", "video_detail"]:
    if not rows:
        raise DeskError("CSV 文件无有效内容", 422)
    vid_idx, _ = _locate_csv_header(rows, VIDEO_CSV_COL_ALIASES, {"video_id", "completion_rate", "views"})
    if vid_idx is not None:
        return "video_detail"
    coop_idx, _ = _locate_csv_header(rows, COOP_CSV_COL_ALIASES, {"author_id", "coop_start_date", "content_mgmt"})
    if coop_idx is not None:
        return "cooperation"
    auth_idx, _ = _locate_csv_header(rows, CSV_COL_ALIASES, {"author_name", "author_id", "followers_count", "views"})
    if auth_idx is not None:
        return "author"
    raise DeskError(
        "未识别到视频号机构管理平台标准 CSV 表头（支持「视频合作作者数据.csv」「视频号机构作者视频数据.csv」「视频号机构主播直播单篇视频数据.csv」）",
        422,
    )


def _parse_int_cell(raw: str, field_label: str, row_no: int, *, allow_negative: bool = False) -> int:
    txt = (raw or "").strip().replace(",", "").replace("，", "")
    if txt in EMPTY_DASH_VALUES:
        return 0
    try:
        val = int(txt)
    except ValueError as exc:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」数值格式无效: {raw!r}", 422) from exc
    if not allow_negative and val < 0:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」不能为负数: {val}", 422)
    return val


def _parse_optional_nonneg_int_cell(raw: str, field_label: str, row_no: int) -> int | None:
    txt = (raw or "").strip().replace(",", "").replace("，", "")
    if txt in EMPTY_DASH_VALUES:
        return None
    try:
        val = int(txt)
    except ValueError as exc:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」数值格式无效: {raw!r}", 422) from exc
    if val < 0:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」不能为负数: {val}", 422)
    return val


def _parse_date_cell(raw: str, field_label: str, row_no: int) -> str:
    txt = (raw or "").strip()
    m = re.fullmatch(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?", txt)
    if not m:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」日期格式无效: {raw!r}", 422)
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError as exc:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」日期不存在: {raw!r}", 422) from exc
    return d.isoformat()


def _parse_percent_or_none(raw: str, field_label: str, row_no: int) -> float | None:
    txt = (raw or "").strip().replace(",", "").replace("，", "")
    if txt in EMPTY_DASH_VALUES:
        return None
    cleaned = re.sub(r"[%％]$", "", txt).strip()
    try:
        val = float(cleaned)
    except ValueError as exc:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」百分比格式无效: {raw!r}", 422) from exc
    if val < 0 or val > 1000:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」百分比超出范围: {raw!r}", 422)
    return round(val, 2)


def _parse_duration_sec_or_none(raw: str, field_label: str, row_no: int) -> float | None:
    txt = (raw or "").strip().replace(",", "").replace("，", "")
    if txt in EMPTY_DASH_VALUES:
        return None
    m = re.fullmatch(r"(?:(\d+)分)?(\d+(?:\.\d+)?)(?:秒|s)?", txt, re.IGNORECASE)
    if not m:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」时长格式无效: {raw!r}", 422)
    mins = int(m.group(1)) if m.group(1) else 0
    secs = float(m.group(2))
    total = round(mins * 60 + secs, 2)
    if total < 0 or total > 86400:
        raise DeskError(f"CSV 第 {row_no} 行「{field_label}」时长超出范围: {raw!r}", 422)
    return total


def _parse_auth_grant_bool(raw: str, field_label: str, row_no: int) -> bool:
    txt = (raw or "").strip()
    if txt == "已授权" or "已授权" in txt:
        return True
    if txt == "未授权" or "未授权" in txt or txt in EMPTY_DASH_VALUES:
        return False
    raise DeskError(f"CSV 第 {row_no} 行「{field_label}」授权状态无法识别: {raw!r}", 422)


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
    text = _decode_csv_text(raw_bytes)
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise DeskError("CSV 文件无有效内容", 422)

    header_row_idx, col_map = _locate_csv_header(
        rows,
        CSV_COL_ALIASES,
        {"author_name", "author_id", "followers_count", "views"},
    )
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
    unassigned_managers = 0

    for r_offset, row in enumerate(rows[header_row_idx + 1:], start=header_row_idx + 2):
        if not any((c or "").strip() for c in row):
            continue
        total_data_rows += 1

        def cell(key: str) -> str:
            ci = col_map[key]
            return (row[ci] if ci < len(row) else "").strip()

        aid = cell("author_id")
        aname = cell("author_name")
        raw_mgr = cell("manager_raw")
        mgr = "" if raw_mgr in EMPTY_DASH_VALUES else raw_mgr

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

        mapped_org = map_wechat_mcn_manager_to_org(mgr) if mgr else None
        if not mgr:
            unassigned_managers += 1
        elif mapped_org is None:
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

    if unassigned_managers > 0 and len(warnings) < 90:
        warnings.append(f"有 {unassigned_managers} 位作者未分配二级管理员，保留既有机构归属或归入未标明机构")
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


def parse_wechat_mcn_coop_csv_bytes(
    raw_bytes: bytes,
    *,
    filename: str = "视频合作作者数据.csv",
    is_full_roster: bool = True,
    search_filter_empty: bool = True,
    expiring_only_unchecked: bool = True,
    batch_id: UUID | None = None,
    captured_at: datetime | None = None,
) -> WechatMcnCooperationBatch:
    text = _decode_csv_text(raw_bytes)
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise DeskError("CSV 文件无有效内容", 422)

    header_row_idx, col_map = _locate_csv_header(
        rows,
        COOP_CSV_COL_ALIASES,
        {"author_id", "coop_start_date", "content_mgmt"},
    )
    missing_cols = sorted(set(COOP_CSV_COL_ALIASES.keys()) - set(col_map.keys()))
    if header_row_idx is None or missing_cols:
        raise DeskError(
            "未识别到视频号机构后台「视频合作作者」标准 7 列表头（需含作者信息、作者ID、合作开始时间、合作结束时间、负责管理员、内容管理、评论管理）",
            422,
        )

    authors: list[WechatMcnCoopAuthorItem] = []
    seen_ids: set[str] = set()
    warnings: list[str] = []
    total_data_rows = 0
    unmapped_managers: set[str] = set()
    unassigned_managers = 0

    for r_offset, row in enumerate(rows[header_row_idx + 1:], start=header_row_idx + 2):
        if not any((c or "").strip() for c in row):
            continue
        total_data_rows += 1

        def cell(key: str) -> str:
            ci = col_map[key]
            return (row[ci] if ci < len(row) else "").strip()

        aid = cell("author_id")
        aname = cell("author_name")
        raw_mgr = cell("manager_raw")
        mgr = "" if raw_mgr in EMPTY_DASH_VALUES else raw_mgr

        if not SPH_ID_RE.fullmatch(aid):
            raise DeskError(f"CSV 第 {r_offset} 行「作者ID」格式无效（应为 sph 开头唯一标识）: {aid!r}", 422)
        if not aname:
            raise DeskError(f"CSV 第 {r_offset} 行「作者信息」为空（作者ID: {aid}）", 422)
        aid_lower = aid.lower()
        if aid_lower in seen_ids:
            if len(warnings) < 50:
                warnings.append(f"忽略重复合作作者ID行（第 {r_offset} 行: {aid}）")
            continue
        seen_ids.add(aid_lower)

        coop_start = _parse_date_cell(cell("coop_start_date"), "合作开始时间", r_offset)
        coop_end = _parse_date_cell(cell("coop_end_date"), "合作结束时间", r_offset)

        mapped_org = map_wechat_mcn_manager_to_org(mgr) if mgr else None
        if not mgr:
            unassigned_managers += 1
        elif mapped_org is None:
            unmapped_managers.add(mgr)

        authors.append(
            WechatMcnCoopAuthorItem(
                author_id=aid,
                author_name=aname[:120],
                coop_start_date=coop_start,
                coop_end_date=coop_end,
                manager_raw=mgr[:200],
                mapped_org=mapped_org,
                content_mgmt_authorized=_parse_auth_grant_bool(cell("content_mgmt"), "内容管理", r_offset),
                comment_mgmt_authorized=_parse_auth_grant_bool(cell("comment_mgmt"), "评论管理", r_offset),
                is_verified=None,
                verification_type=None,
            )
        )

    if not authors:
        raise DeskError("CSV 表格中没有解析到任何有效合作作者行", 422)

    if unassigned_managers > 0 and len(warnings) < 90:
        warnings.append(f"有 {unassigned_managers} 位合作作者未分配二级管理员（原表显示为 '-'），入库时将保留既有已知机构归属")
    if unmapped_managers and len(warnings) < 90:
        sample_mgrs = "、".join(sorted(unmapped_managers)[:5])
        warnings.append(f"有 {len(unmapped_managers)} 类负责管理员未识别出具体省份（如：{sample_mgrs}）")

    eff_full = bool(is_full_roster and search_filter_empty and expiring_only_unchecked)
    cap_dt = (captured_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    return WechatMcnCooperationBatch(
        schema_version="1.0",
        batch_id=batch_id or uuid4(),
        platform="wechat_channels",
        source="mcn_member_video_csv_export",
        captured_at=cap_dt,
        source_file_name=(filename or "视频合作作者数据.csv").strip()[:240],
        source_sha256=sha256_hex,
        completeness=WechatMcnCoopCompleteness(
            is_full_roster=eff_full,
            search_filter_empty=bool(search_filter_empty),
            expiring_only_unchecked=bool(expiring_only_unchecked),
            total_rows=total_data_rows,
            unique_author_count=len(authors),
            verified_observed_count=0,
        ),
        authors=authors,
        warnings=warnings,
    )


def parse_wechat_mcn_video_csv_bytes(
    raw_bytes: bytes,
    *,
    filename: str = "视频号机构主播直播单篇视频数据.csv",
    range_type: Literal["7d", "30d", "custom"] = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    is_full_export: bool = True,
    all_metrics_checked: bool = True,
    batch_id: UUID | None = None,
    captured_at: datetime | None = None,
) -> WechatMcnVideoDetailBatch:
    text = _decode_csv_text(raw_bytes)
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise DeskError("CSV 文件无有效内容", 422)

    header_row_idx, col_map = _locate_csv_header(
        rows,
        VIDEO_CSV_COL_ALIASES,
        {"video_id", "completion_rate", "views"},
    )
    missing_cols = sorted(set(VIDEO_CSV_COL_ALIASES.keys()) - set(col_map.keys()))
    if header_row_idx is None or missing_cols:
        raise DeskError(
            "未识别到视频号机构后台「单篇视频详情」标准 16 列表头（请确认导出前已勾选「数据类型 -> 全部」）",
            422,
        )

    period = resolve_default_mcn_period(range_type, start_date, end_date)
    videos: list[WechatMcnVideoItem] = []
    seen_vids: set[str] = set()
    warnings: list[str] = []
    total_data_rows = 0
    empty_shares_fallback = 0

    for r_offset, row in enumerate(rows[header_row_idx + 1:], start=header_row_idx + 2):
        if not any((c or "").strip() for c in row):
            continue
        total_data_rows += 1

        def raw_cell(key: str) -> str:
            ci = col_map[key]
            return row[ci] if ci < len(row) else ""

        vid = raw_cell("video_id").strip()
        desc = raw_cell("description").replace("\r\n", "\n").strip()
        aname = raw_cell("author_name").strip()

        if not vid or len(vid) > 160:
            raise DeskError(f"CSV 第 {r_offset} 行「视频ID」为空或长度异常", 422)
        if not aname:
            raise DeskError(f"CSV 第 {r_offset} 行「作者昵称」为空（视频ID: {vid}）", 422)

        if vid in seen_vids:
            if len(warnings) < 50:
                warnings.append(f"忽略重复视频ID行（第 {r_offset} 行: {vid}）")
            continue
        seen_vids.add(vid)

        pub_date = _parse_date_cell(raw_cell("publish_date"), "发布时间", r_offset)
        comp_rate = _parse_percent_or_none(raw_cell("completion_rate"), "完播率", r_offset)
        avg_dur = _parse_duration_sec_or_none(raw_cell("avg_play_duration"), "平均播放时长", r_offset)

        views = _parse_int_cell(raw_cell("views"), "播放量", r_offset)
        recommends = _parse_int_cell(raw_cell("recommends"), "推荐", r_offset)
        likes = _parse_int_cell(raw_cell("likes"), "喜欢", r_offset)
        comments = _parse_int_cell(raw_cell("comments"), "评论量", r_offset)
        shares_raw = _parse_optional_nonneg_int_cell(raw_cell("shares_raw"), "分享量", r_offset)
        follows = _parse_int_cell(raw_cell("follows"), "关注量", r_offset)
        chat_timeline = _parse_int_cell(raw_cell("chat_timeline_shares"), "转发聊天和朋友圈", r_offset)
        set_ringtone = _parse_int_cell(raw_cell("set_ringtone"), "设为铃声", r_offset)
        set_status = _parse_int_cell(raw_cell("set_status"), "设为状态", r_offset)
        set_cover = _parse_int_cell(raw_cell("set_moments_cover"), "设为朋友圈封面", r_offset)

        if shares_raw is None:
            empty_shares_fallback += 1
        eff_shares = shares_raw if shares_raw is not None else (chat_timeline + set_ringtone + set_status + set_cover)

        videos.append(
            WechatMcnVideoItem(
                video_id=vid,
                description=desc[:4000],
                author_name=aname[:120],
                publish_date=pub_date,
                completion_rate_pct=comp_rate,
                avg_play_duration_sec=avg_dur,
                metrics=WechatMcnVideoMetrics(
                    views=views,
                    recommends=recommends,
                    likes=likes,
                    comments=comments,
                    shares=eff_shares,
                    shares_raw=shares_raw,
                    follows=follows,
                    chat_timeline_shares=chat_timeline,
                    set_ringtone=set_ringtone,
                    set_status=set_status,
                    set_moments_cover=set_cover,
                ),
            )
        )

    if not videos:
        raise DeskError("CSV 表格中没有解析到任何有效单篇视频记录", 422)

    if empty_shares_fallback > 0 and len(warnings) < 90:
        warnings.append(
            f"官方导出表中 {empty_shares_fallback} 行「分享量」父列为空，已按「转发聊天和朋友圈+设为铃声+设为状态+设为朋友圈封面」自动合成有效分享量"
        )

    eff_full = bool(is_full_export and all_metrics_checked)
    cap_dt = (captured_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    return WechatMcnVideoDetailBatch(
        schema_version="1.0",
        batch_id=batch_id or uuid4(),
        platform="wechat_channels",
        source="mcn_single_video_csv_export",
        captured_at=cap_dt,
        source_file_name=(filename or "视频号机构主播直播单篇视频数据.csv").strip()[:240],
        source_sha256=sha256_hex,
        period=period,
        completeness=WechatMcnVideoCompleteness(
            is_full_export=eff_full,
            all_metrics_checked=bool(all_metrics_checked),
            total_rows=total_data_rows,
            unique_video_count=len(videos),
        ),
        videos=videos,
        warnings=warnings,
    )


def parse_any_wechat_mcn_csv_bytes(
    raw_bytes: bytes,
    *,
    filename: str = "wechat-mcn.csv",
    range_type: Literal["7d", "30d", "custom"] = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    is_full_roster: bool = True,
) -> tuple[Literal["author", "cooperation", "video_detail"], WechatMcnAuthorBatch | WechatMcnCooperationBatch | WechatMcnVideoDetailBatch]:
    text = _decode_csv_text(raw_bytes)
    rows = list(csv.reader(io.StringIO(text)))
    kind = detect_wechat_mcn_csv_kind(rows)
    if kind == "cooperation":
        return kind, parse_wechat_mcn_coop_csv_bytes(
            raw_bytes,
            filename=filename,
            is_full_roster=is_full_roster,
            search_filter_empty=is_full_roster,
            expiring_only_unchecked=is_full_roster,
        )
    if kind == "video_detail":
        return kind, parse_wechat_mcn_video_csv_bytes(
            raw_bytes,
            filename=filename,
            range_type=range_type,
            start_date=start_date,
            end_date=end_date,
            is_full_export=is_full_roster,
            all_metrics_checked=is_full_roster,
        )
    return kind, parse_wechat_mcn_csv_bytes(
        raw_bytes,
        filename=filename,
        range_type=range_type,
        start_date=start_date,
        end_date=end_date,
        is_full_roster=is_full_roster,
        search_filter_empty=is_full_roster,
    )


def _iso_to_shanghai_day(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(SHANGHAI).date().isoformat()
    except ValueError:
        return None


def _recompute_effective_mcn_roster(db: sqlite3.Connection, now_ts: float) -> None:
    """Commutatively synthesize `in_latest_roster` from `in_latest_coop_roster` and `in_latest_stat_roster` ([High-1])."""
    latest_full_coop = db.execute("""
        SELECT captured_at
        FROM desk_wechat_mcn_coop_batches
        WHERE applied_to_latest = 1 AND is_full_roster = 1
        ORDER BY captured_at DESC, received_at DESC
        LIMIT 1
    """).fetchone()

    latest_full_stat = db.execute("""
        SELECT end_date
        FROM desk_wechat_mcn_batches
        WHERE applied_to_latest = 1 AND is_full_roster = 1
        ORDER BY end_date DESC, captured_at DESC, received_at DESC
        LIMIT 1
    """).fetchone()

    if latest_full_coop is None:
        any_coop = db.execute(
            "SELECT 1 FROM desk_wechat_mcn_coop_batches WHERE applied_to_latest = 1 LIMIT 1"
        ).fetchone()
        if any_coop is None:
            db.execute("""
                UPDATE desk_wechat_mcn_authors
                SET in_latest_roster = in_latest_stat_roster, updated_at = ?
                WHERE in_latest_roster != in_latest_stat_roster
            """, (now_ts,))
        else:
            db.execute("""
                UPDATE desk_wechat_mcn_authors
                SET in_latest_roster = CASE WHEN in_latest_stat_roster = 1 OR in_latest_coop_roster = 1 THEN 1 ELSE 0 END,
                    updated_at = ?
                WHERE in_latest_roster != (CASE WHEN in_latest_stat_roster = 1 OR in_latest_coop_roster = 1 THEN 1 ELSE 0 END)
            """, (now_ts,))
        return

    coop_day = _iso_to_shanghai_day(latest_full_coop[0])
    stat_end_day = latest_full_stat[0] if latest_full_stat is not None else None

    if stat_end_day is None or (coop_day is not None and coop_day >= stat_end_day):
        # Cooperation ledger is at least as fresh as stat period end: real-time contract roster is authoritative
        db.execute("""
            UPDATE desk_wechat_mcn_authors
            SET in_latest_roster = in_latest_coop_roster, updated_at = ?
            WHERE in_latest_roster != in_latest_coop_roster
        """, (now_ts,))
    else:
        # Stat batch is newer than last full coop export: keep coop members + brand-new stat authors never seen in coop
        db.execute("""
            UPDATE desk_wechat_mcn_authors
            SET in_latest_roster = CASE
                    WHEN in_latest_coop_roster = 1 THEN 1
                    WHEN in_latest_stat_roster = 1 AND latest_coop_batch_id IS NULL THEN 1
                    ELSE 0
                END,
                updated_at = ?
            WHERE in_latest_roster != (
                CASE
                    WHEN in_latest_coop_roster = 1 THEN 1
                    WHEN in_latest_stat_roster = 1 AND latest_coop_batch_id IS NULL THEN 1
                    ELSE 0
                END
            )
        """, (now_ts,))


def reconcile_wechat_mcn_video_authors(db: sqlite3.Connection, now_ts: float | None = None) -> dict:
    """Link single-video rows to desk_wechat_mcn_authors via strict full-table unique nickname matching ([High-5])."""
    now = time.time() if now_ts is None else now_ts
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "desk_wechat_mcn_videos" not in tables or "desk_wechat_mcn_authors" not in tables:
        return {"video_matched": 0, "video_conflicts": 0}

    vid_rows = db.execute(
        "SELECT video_id, author_name, matched_author_id, match_conflict FROM desk_wechat_mcn_videos"
    ).fetchall()
    if not vid_rows:
        return {"video_matched": 0, "video_conflicts": 0}

    # Include BOTH active and historical authors to prevent cross-org misattribution on departed duplicate names
    author_ids_by_name: dict[str, list[str]] = {}
    for r in db.execute("SELECT author_id, author_name FROM desk_wechat_mcn_authors ORDER BY author_id ASC").fetchall():
        nm = _norm_name(r[1])
        if nm:
            author_ids_by_name.setdefault(nm, []).append(r[0])

    updates: list[tuple] = []
    matched_cnt = 0
    conflict_cnt = 0

    for vr in vid_rows:
        vid, aname, cur_matched, cur_conflict = vr[0], vr[1], vr[2], vr[3]
        nm = _norm_name(aname)
        cands = author_ids_by_name.get(nm, [])
        if len(cands) == 1:
            next_matched = cands[0]
            next_conflict = None
            matched_cnt += 1
        elif len(cands) > 1:
            next_matched = None
            next_conflict = f"MCN名册存在 {len(cands)} 个同名作者（{aname}），暂不自动归并"
            conflict_cnt += 1
        else:
            next_matched = None
            next_conflict = None

        if cur_matched != next_matched or cur_conflict != next_conflict:
            updates.append((next_matched, next_conflict, now, vid))

    if updates:
        db.executemany("""
            UPDATE desk_wechat_mcn_videos
            SET matched_author_id = ?, match_conflict = ?, updated_at = ?
            WHERE video_id = ?
        """, updates)

    return {"video_matched": matched_cnt, "video_conflicts": conflict_cnt}


def reconcile_wechat_mcn_matches(db: sqlite3.Connection, now_ts: float | None = None) -> dict:
    """Idempotently reconcile MCN authors against desk_publishing_accounts inside an open write transaction.

    Guarantees:
    - Never triggers UNIQUE(platform, platform_account) violations against active=0 accounts ([High-2]).
    - Preserves non-sph platform_account values (such as creator plugin v2_...@finder IDs).
    - Requires bidirectional uniqueness for nickname-based matching.
    - Clears stale matched_account_id when accounts are deactivated, renamed, or rebound ([High-3]).
    - Syncs followers_count ONLY when author has a real stat snapshot (`latest_batch_id IS NOT NULL`) ([Blocker-2]).
    """
    now = time.time() if now_ts is None else now_ts
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "desk_wechat_mcn_authors" not in tables or "desk_publishing_accounts" not in tables:
        return {"matched": 0, "backfilled_sph": 0, "conflicts": 0}

    mcn_rows = [
        dict(r)
        for r in db.execute("""
            SELECT author_id, author_name, in_latest_roster, matched_account_id, match_method,
                   match_conflict, latest_batch_id, followers_count, period_end_date, captured_at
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

        obs_day = m["period_end_date"] or ""
        has_real_stat_snapshot = bool(m["latest_batch_id"]) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs_day))
        if next_acc_id is not None and m["in_latest_roster"] == 1 and has_real_stat_snapshot:
            fol_val = int(m["followers_count"])
            if has_follower_logs:
                # Re-matching a roster must not make an older report newer than a
                # same-day homepage snapshot. Legacy undated reports only fill gaps.
                try:
                    sampled_at = datetime.fromisoformat((m["captured_at"] or "").replace("Z", "+00:00"))
                    observed_at = sampled_at.timestamp() if sampled_at.tzinfo else 0
                except ValueError:
                    observed_at = 0
                saved = db.execute("""
                    INSERT INTO desk_account_follower_logs(publishing_account_id, observed_day, followers_count, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(publishing_account_id, observed_day) DO UPDATE SET
                        followers_count = excluded.followers_count,
                        updated_at = excluded.updated_at
                    WHERE excluded.updated_at > desk_account_follower_logs.updated_at
                """, (next_acc_id, obs_day, fol_val, observed_at)).rowcount
                if not saved:
                    continue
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

    reconcile_wechat_mcn_video_authors(db, now)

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

    obs_rows: list[tuple] = []
    author_rows: list[tuple] = []
    for item in batch.authors:
        clean_mgr = "" if item.manager_raw in EMPTY_DASH_VALUES else item.manager_raw
        eff_mapped_org = item.mapped_org or (map_wechat_mcn_manager_to_org(clean_mgr) if clean_mgr else None)
        if eff_mapped_org not in ORG_SET:
            eff_mapped_org = None
        m = item.metrics
        obs_rows.append((
            batch_id,
            item.author_id,
            item.author_name,
            clean_mgr,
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
            clean_mgr,
            eff_mapped_org,
            1,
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
            prev_stat_cnt = int(
                db.execute("SELECT COUNT(*) FROM desk_wechat_mcn_authors WHERE in_latest_stat_roster = 1").fetchone()[0]
            )
            if prev_stat_cnt >= 100 and len(batch.authors) < (prev_stat_cnt * 0.5) and not allow_roster_shrink:
                raise DeskError(
                    f"当前统计表在册作者为 {prev_stat_cnt} 人，本次全量批次仅 {len(batch.authors)} 人（骤降超过 50%），"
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
                db.execute("UPDATE desk_wechat_mcn_authors SET in_latest_stat_roster = 0, updated_at = ?", (now,))

            db.executemany("""
                INSERT INTO desk_wechat_mcn_authors(
                    author_id, author_name, manager_raw, mapped_org,
                    in_latest_roster, in_latest_stat_roster,
                    latest_batch_id, period_range_type, period_label, period_start_date, period_end_date,
                    captured_at, followers_count, followers_gained, published_videos,
                    views, recommends, comments, shares, likes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(author_id) DO UPDATE SET
                    author_name = excluded.author_name,
                    manager_raw = CASE WHEN excluded.manager_raw != '' THEN excluded.manager_raw ELSE desk_wechat_mcn_authors.manager_raw END,
                    mapped_org = COALESCE(excluded.mapped_org, desk_wechat_mcn_authors.coop_mapped_org, desk_wechat_mcn_authors.mapped_org),
                    in_latest_stat_roster = 1,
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

            _recompute_effective_mcn_roster(db, now)
            reconcile_stats = reconcile_wechat_mcn_matches(db, now)

        if actor_id is not None:
            desk.activity(db, actor_id, "wechat_mcn_batch_import")

        cov = query_wechat_mcn_coverage(db, org_scope=None)

    return make_mcn_receipt(
        batch_id,
        len(batch.authors),
        {
            "dataset_kind": "author",
            "applied_to_latest": is_fresh,
            "reconcile": reconcile_stats,
            "coverage_summary": cov,
        },
    ), True


def store_wechat_mcn_coop_batch(
    desk: EditorialDesk,
    actor_id: int | None,
    batch: WechatMcnCooperationBatch,
    payload_hash: str,
    *,
    allow_roster_shrink: bool = False,
) -> tuple[dict, bool]:
    ensure_wechat_mcn_schema(desk.archive)
    batch_id = str(batch.batch_id)
    captured_iso = utc(batch.captured_at)
    now = time.time()

    obs_rows: list[tuple] = []
    author_rows: list[tuple] = []
    for item in batch.authors:
        clean_mgr = "" if item.manager_raw in EMPTY_DASH_VALUES else item.manager_raw
        eff_mapped_org = item.mapped_org or (map_wechat_mcn_manager_to_org(clean_mgr) if clean_mgr else None)
        if eff_mapped_org not in ORG_SET:
            eff_mapped_org = None
        is_ver_int = None if item.is_verified is None else int(item.is_verified)

        obs_rows.append((
            batch_id,
            item.author_id,
            item.author_name,
            item.coop_start_date,
            item.coop_end_date,
            clean_mgr,
            eff_mapped_org,
            int(item.content_mgmt_authorized),
            int(item.comment_mgmt_authorized),
            is_ver_int,
            item.verification_type,
        ))
        author_rows.append((
            item.author_id,
            item.author_name,
            clean_mgr,
            eff_mapped_org,
            1,
            1,
            batch_id,
            captured_iso,
            item.coop_start_date,
            item.coop_end_date,
            clean_mgr,
            eff_mapped_org,
            int(item.content_mgmt_authorized),
            int(item.comment_mgmt_authorized),
            is_ver_int,
            item.verification_type,
            now,
        ))

    with desk.write() as db:
        prior = db.execute(
            "SELECT payload_hash, accepted_count FROM desk_wechat_mcn_coop_batches WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        if prior:
            if prior["payload_hash"] != payload_hash:
                raise DeskError("同一合作作者批次编号已对应另一份不同的采集数据", 409)
            cov = query_wechat_mcn_coverage(db, org_scope=None)
            return make_mcn_receipt(batch_id, int(prior["accepted_count"]), {"coverage_summary": cov}), False

        latest_applied = db.execute("""
            SELECT captured_at
            FROM desk_wechat_mcn_coop_batches
            WHERE applied_to_latest = 1
            ORDER BY captured_at DESC, received_at DESC
            LIMIT 1
        """).fetchone()

        is_fresh = True
        if latest_applied is not None and captured_iso < latest_applied["captured_at"]:
            is_fresh = False

        if is_fresh and batch.completeness.is_full_roster:
            prev_coop_cnt = int(
                db.execute("SELECT COUNT(*) FROM desk_wechat_mcn_authors WHERE in_latest_coop_roster = 1").fetchone()[0]
            )
            if prev_coop_cnt >= 100 and len(batch.authors) < (prev_coop_cnt * 0.5) and not allow_roster_shrink:
                raise DeskError(
                    f"当前合作名册在册作者为 {prev_coop_cnt} 人，本次全量批次仅 {len(batch.authors)} 人（骤降超过 50%），"
                    "疑似导出前未清空搜索或即将到期筛选；请核查表格或显式确认缩减名册后重试",
                    409,
                )

        db.execute("""
            INSERT INTO desk_wechat_mcn_coop_batches(
                batch_id, payload_hash, accepted_count, captured_at, received_at,
                source, source_file_name, source_sha256, is_full_roster,
                search_filter_empty, expiring_only_unchecked, verified_observed_count,
                applied_to_latest, uploaded_by, warnings_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            batch_id,
            payload_hash,
            len(batch.authors),
            captured_iso,
            now,
            batch.source,
            batch.source_file_name,
            batch.source_sha256,
            int(batch.completeness.is_full_roster),
            int(batch.completeness.search_filter_empty),
            int(batch.completeness.expiring_only_unchecked),
            int(batch.completeness.verified_observed_count),
            int(is_fresh),
            actor_id,
            json_text(batch.warnings),
        ))

        db.executemany("""
            INSERT INTO desk_wechat_mcn_coop_observations(
                batch_id, author_id, author_name, coop_start_date, coop_end_date,
                manager_raw, mapped_org, content_mgmt_authorized, comment_mgmt_authorized,
                is_verified, verification_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, obs_rows)

        reconcile_stats = {"matched": 0, "backfilled_sph": 0, "conflicts": 0}
        if is_fresh:
            if batch.completeness.is_full_roster:
                db.execute("UPDATE desk_wechat_mcn_authors SET in_latest_coop_roster = 0, updated_at = ?", (now,))

            db.executemany("""
                INSERT INTO desk_wechat_mcn_authors(
                    author_id, author_name, manager_raw, mapped_org,
                    in_latest_roster, in_latest_coop_roster,
                    latest_coop_batch_id, coop_captured_at, coop_start_date, coop_end_date,
                    coop_manager_raw, coop_mapped_org,
                    content_mgmt_authorized, comment_mgmt_authorized,
                    is_verified, verification_type, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(author_id) DO UPDATE SET
                    author_name = excluded.author_name,
                    manager_raw = CASE WHEN excluded.coop_manager_raw != '' THEN excluded.coop_manager_raw ELSE desk_wechat_mcn_authors.manager_raw END,
                    mapped_org = COALESCE(excluded.coop_mapped_org, desk_wechat_mcn_authors.mapped_org),
                    in_latest_coop_roster = 1,
                    latest_coop_batch_id = excluded.latest_coop_batch_id,
                    coop_captured_at = excluded.coop_captured_at,
                    coop_start_date = excluded.coop_start_date,
                    coop_end_date = excluded.coop_end_date,
                    coop_manager_raw = excluded.coop_manager_raw,
                    coop_mapped_org = excluded.coop_mapped_org,
                    content_mgmt_authorized = excluded.content_mgmt_authorized,
                    comment_mgmt_authorized = excluded.comment_mgmt_authorized,
                    is_verified = COALESCE(excluded.is_verified, desk_wechat_mcn_authors.is_verified),
                    verification_type = COALESCE(excluded.verification_type, desk_wechat_mcn_authors.verification_type),
                    updated_at = excluded.updated_at
            """, author_rows)

            _recompute_effective_mcn_roster(db, now)
            reconcile_stats = reconcile_wechat_mcn_matches(db, now)

        if actor_id is not None:
            desk.activity(db, actor_id, "wechat_mcn_coop_batch_import")

        cov = query_wechat_mcn_coverage(db, org_scope=None)

    return make_mcn_receipt(
        batch_id,
        len(batch.authors),
        {
            "dataset_kind": "cooperation",
            "applied_to_latest": is_fresh,
            "reconcile": reconcile_stats,
            "coverage_summary": cov,
        },
    ), True


def store_wechat_mcn_video_batch(
    desk: EditorialDesk,
    actor_id: int | None,
    batch: WechatMcnVideoDetailBatch,
    payload_hash: str,
) -> tuple[dict, bool]:
    ensure_wechat_mcn_schema(desk.archive)
    batch_id = str(batch.batch_id)
    captured_iso = utc(batch.captured_at)
    now = time.time()

    obs_rows: list[tuple] = []
    video_rows: list[tuple] = []
    for v in batch.videos:
        m = v.metrics
        obs_rows.append((
            batch_id,
            v.video_id,
            v.description,
            v.author_name,
            v.publish_date,
            v.completion_rate_pct,
            v.avg_play_duration_sec,
            m.views,
            m.recommends,
            m.likes,
            m.comments,
            m.shares,
            m.shares_raw,
            m.follows,
            m.chat_timeline_shares,
            m.set_ringtone,
            m.set_status,
            m.set_moments_cover,
        ))
        video_rows.append((
            v.video_id,
            v.description,
            v.author_name,
            v.publish_date,
            1,
            batch_id,
            batch.period.range_type,
            batch.period.label,
            batch.period.start_date,
            batch.period.end_date,
            captured_iso,
            v.completion_rate_pct,
            v.avg_play_duration_sec,
            m.views,
            m.recommends,
            m.likes,
            m.comments,
            m.shares,
            m.shares_raw,
            m.follows,
            m.chat_timeline_shares,
            m.set_ringtone,
            m.set_status,
            m.set_moments_cover,
            now,
        ))

    with desk.write() as db:
        prior = db.execute(
            "SELECT payload_hash, accepted_count FROM desk_wechat_mcn_video_batches WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        if prior:
            if prior["payload_hash"] != payload_hash:
                raise DeskError("同一单篇视频批次编号已对应另一份不同的采集数据", 409)
            cov = query_wechat_mcn_coverage(db, org_scope=None)
            return make_mcn_receipt(batch_id, int(prior["accepted_count"]), {"coverage_summary": cov}), False

        latest_applied = db.execute("""
            SELECT end_date, captured_at
            FROM desk_wechat_mcn_video_batches
            WHERE applied_to_latest = 1
            ORDER BY end_date DESC, captured_at DESC, received_at DESC
            LIMIT 1
        """).fetchone()

        is_fresh = True
        if latest_applied is not None:
            if (batch.period.end_date, captured_iso) < (latest_applied["end_date"], latest_applied["captured_at"]):
                is_fresh = False

        db.execute("""
            INSERT INTO desk_wechat_mcn_video_batches(
                batch_id, payload_hash, accepted_count, captured_at, received_at,
                source, source_file_name, source_sha256, range_type, period_label,
                start_date, end_date, is_full_export, all_metrics_checked,
                applied_to_latest, uploaded_by, warnings_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            batch_id,
            payload_hash,
            len(batch.videos),
            captured_iso,
            now,
            batch.source,
            batch.source_file_name,
            batch.source_sha256,
            batch.period.range_type,
            batch.period.label,
            batch.period.start_date,
            batch.period.end_date,
            int(batch.completeness.is_full_export),
            int(batch.completeness.all_metrics_checked),
            int(is_fresh),
            actor_id,
            json_text(batch.warnings),
        ))

        db.executemany("""
            INSERT INTO desk_wechat_mcn_video_observations(
                batch_id, video_id, description, author_name, publish_date,
                completion_rate_pct, avg_play_duration_sec, views, recommends,
                likes, comments, shares, shares_raw, follows,
                chat_timeline_shares, set_ringtone, set_status, set_moments_cover
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, obs_rows)

        vid_reconcile = {"video_matched": 0, "video_conflicts": 0}
        if is_fresh:
            if batch.completeness.is_full_export:
                db.execute("UPDATE desk_wechat_mcn_videos SET in_latest_batch = 0, updated_at = ?", (now,))

            db.executemany("""
                INSERT INTO desk_wechat_mcn_videos(
                    video_id, description, author_name, publish_date,
                    in_latest_batch, latest_batch_id,
                    period_range_type, period_label, period_start_date, period_end_date,
                    captured_at, completion_rate_pct, avg_play_duration_sec,
                    views, recommends, likes, comments, shares, shares_raw, follows,
                    chat_timeline_shares, set_ringtone, set_status, set_moments_cover, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    description = excluded.description,
                    author_name = excluded.author_name,
                    publish_date = excluded.publish_date,
                    in_latest_batch = 1,
                    latest_batch_id = excluded.latest_batch_id,
                    period_range_type = excluded.period_range_type,
                    period_label = excluded.period_label,
                    period_start_date = excluded.period_start_date,
                    period_end_date = excluded.period_end_date,
                    captured_at = excluded.captured_at,
                    completion_rate_pct = excluded.completion_rate_pct,
                    avg_play_duration_sec = excluded.avg_play_duration_sec,
                    views = excluded.views,
                    recommends = excluded.recommends,
                    likes = excluded.likes,
                    comments = excluded.comments,
                    shares = excluded.shares,
                    shares_raw = excluded.shares_raw,
                    follows = excluded.follows,
                    chat_timeline_shares = excluded.chat_timeline_shares,
                    set_ringtone = excluded.set_ringtone,
                    set_status = excluded.set_status,
                    set_moments_cover = excluded.set_moments_cover,
                    updated_at = excluded.updated_at
            """, video_rows)

            vid_reconcile = reconcile_wechat_mcn_video_authors(db, now)

        if actor_id is not None:
            desk.activity(db, actor_id, "wechat_mcn_video_batch_import")

        cov = query_wechat_mcn_coverage(db, org_scope=None)

    return make_mcn_receipt(
        batch_id,
        len(batch.videos),
        {
            "dataset_kind": "video_detail",
            "applied_to_latest": is_fresh,
            "reconcile": vid_reconcile,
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
            "authorized_content_count": 0,
            "authorized_comment_count": 0,
            "verified_count": 0,
            "expiring_30d_count": 0,
            "coop_synced": False,
            "coop_last_captured_at": None,
            "period": None,
            "last_synced_at": None,
            "totals": {"followers_count": 0, "followers_gained": 0, "published_videos": 0, "views": 0, "interactions": 0},
            "video_summary": {"has_video_data": False, "video_count": 0, "distinct_authors": 0, "views": 0, "shares": 0, "likes": 0, "period": None},
            "by_org": [],
        }

    author_cols = {r[1] for r in db.execute("PRAGMA table_info(desk_wechat_mcn_authors)").fetchall()}
    has_coop_cols = "content_mgmt_authorized" in author_cols

    latest_batch = db.execute("""
        SELECT batch_id, range_type, period_label, start_date, end_date, captured_at, received_at, is_full_roster
        FROM desk_wechat_mcn_batches
        WHERE applied_to_latest = 1
        ORDER BY end_date DESC, captured_at DESC, received_at DESC
        LIMIT 1
    """).fetchone()

    latest_coop_batch = None
    if "desk_wechat_mcn_coop_batches" in tables:
        latest_coop_batch = db.execute("""
            SELECT batch_id, captured_at, received_at, is_full_roster
            FROM desk_wechat_mcn_coop_batches
            WHERE applied_to_latest = 1
            ORDER BY captured_at DESC, received_at DESC
            LIMIT 1
        """).fetchone()

    eff_org_expr = "COALESCE(p.org, m.mapped_org, m.coop_mapped_org)" if has_coop_cols else "COALESCE(p.org, m.mapped_org)"
    params: tuple = ()
    where_org = ""
    if org_scope is not None:
        where_org = f"AND {eff_org_expr} = ?"
        params = (org_scope,)

    extra_select = (
        "m.content_mgmt_authorized, m.comment_mgmt_authorized, m.is_verified, m.coop_end_date,"
        if has_coop_cols
        else "NULL AS content_mgmt_authorized, NULL AS comment_mgmt_authorized, NULL AS is_verified, NULL AS coop_end_date,"
    )

    rows = db.execute(f"""
        SELECT
            {eff_org_expr} AS effective_org,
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
            {extra_select}
            p.id AS matched_pid
        FROM desk_wechat_mcn_authors m
        LEFT JOIN desk_publishing_accounts p
            ON p.id = m.matched_account_id AND p.active = 1 AND p.platform = 'wechat_channels'
        WHERE m.in_latest_roster = 1 {where_org}
    """, params).fetchall()

    today_sh = datetime.now(SHANGHAI).date()
    today_iso = today_sh.isoformat()
    soon_iso = (today_sh + timedelta(days=30)).isoformat()

    mcn_total = len(rows)
    covered_count = 0
    uncovered_active = 0
    conflict_count = 0
    auth_content_cnt = 0
    auth_comment_cnt = 0
    verified_cnt = 0
    expiring_30d_cnt = 0
    tot_fol = 0
    tot_gain = 0
    tot_vids = 0
    tot_views = 0
    tot_inter = 0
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
        elif views > 0 or vids > 0:
            uncovered_active += 1

        if r["match_conflict"]:
            conflict_count += 1
        if r["content_mgmt_authorized"] == 1:
            auth_content_cnt += 1
        if r["comment_mgmt_authorized"] == 1:
            auth_comment_cnt += 1
        if r["is_verified"] == 1:
            verified_cnt += 1
        cend = r["coop_end_date"]
        if cend and today_iso <= cend <= soon_iso:
            expiring_30d_cnt += 1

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
    last_synced_ts: float | None = None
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
        last_synced_ts = float(latest_batch["received_at"])

    if latest_coop_batch is not None:
        coop_rec = float(latest_coop_batch["received_at"])
        if last_synced_ts is None or coop_rec > last_synced_ts:
            last_synced_ts = coop_rec

    # Summarize single-video details respecting strict org_scope
    video_summary = {
        "has_video_data": False,
        "video_count": 0,
        "distinct_authors": 0,
        "views": 0,
        "shares": 0,
        "likes": 0,
        "period": None,
    }
    if "desk_wechat_mcn_video_batches" in tables and "desk_wechat_mcn_videos" in tables:
        latest_vbatch = db.execute("""
            SELECT batch_id, range_type, period_label, start_date, end_date, captured_at, received_at, is_full_export
            FROM desk_wechat_mcn_video_batches
            WHERE applied_to_latest = 1
            ORDER BY end_date DESC, captured_at DESC, received_at DESC
            LIMIT 1
        """).fetchone()
        if latest_vbatch is not None:
            v_rec = float(latest_vbatch["received_at"])
            if last_synced_ts is None or v_rec > last_synced_ts:
                last_synced_ts = v_rec
            if org_scope is not None:
                v_agg = db.execute(f"""
                    SELECT
                        COUNT(*) AS cnt,
                        COUNT(DISTINCT v.author_name) AS auth_cnt,
                        COALESCE(SUM(v.views), 0) AS views_sum,
                        COALESCE(SUM(v.shares), 0) AS shares_sum,
                        COALESCE(SUM(v.likes), 0) AS likes_sum
                    FROM desk_wechat_mcn_videos v
                    JOIN desk_wechat_mcn_authors m ON m.author_id = v.matched_author_id
                    LEFT JOIN desk_publishing_accounts p
                        ON p.id = m.matched_account_id AND p.active = 1 AND p.platform = 'wechat_channels'
                    WHERE v.in_latest_batch = 1 AND {eff_org_expr} = ?
                """, (org_scope,)).fetchone()
            else:
                v_agg = db.execute("""
                    SELECT
                        COUNT(*) AS cnt,
                        COUNT(DISTINCT author_name) AS auth_cnt,
                        COALESCE(SUM(views), 0) AS views_sum,
                        COALESCE(SUM(shares), 0) AS shares_sum,
                        COALESCE(SUM(likes), 0) AS likes_sum
                    FROM desk_wechat_mcn_videos
                    WHERE in_latest_batch = 1
                """).fetchone()

            video_summary = {
                "has_video_data": True,
                "video_count": int(v_agg["cnt"] or 0),
                "distinct_authors": int(v_agg["auth_cnt"] or 0),
                "views": int(v_agg["views_sum"] or 0),
                "shares": int(v_agg["shares_sum"] or 0),
                "likes": int(v_agg["likes_sum"] or 0),
                "period": {
                    "batch_id": latest_vbatch["batch_id"],
                    "range_type": latest_vbatch["range_type"],
                    "label": latest_vbatch["period_label"],
                    "start_date": latest_vbatch["start_date"],
                    "end_date": latest_vbatch["end_date"],
                    "captured_at": latest_vbatch["captured_at"],
                    "is_full_export": bool(latest_vbatch["is_full_export"]),
                },
            }

    has_any_mcn = (latest_batch is not None) or (latest_coop_batch is not None) or video_summary["has_video_data"]

    return {
        "has_mcn_data": has_any_mcn,
        "mcn_total": mcn_total,
        "covered_count": covered_count,
        "uncovered_count": uncovered_count,
        "uncovered_active_count": uncovered_active,
        "coverage_rate_pct": coverage_rate_pct,
        "outside_mcn_accounts_count": outside_mcn_cnt,
        "conflict_count": conflict_count,
        "authorized_content_count": auth_content_cnt,
        "authorized_comment_count": auth_comment_cnt,
        "verified_count": verified_cnt,
        "expiring_30d_count": expiring_30d_cnt,
        "coop_synced": latest_coop_batch is not None,
        "coop_last_captured_at": latest_coop_batch["captured_at"] if latest_coop_batch is not None else None,
        "period": period_obj,
        "last_synced_at": iso(last_synced_ts) if last_synced_ts is not None else None,
        "totals": {
            "followers_count": tot_fol,
            "followers_gained": tot_gain,
            "published_videos": tot_vids,
            "views": tot_views,
            "interactions": tot_inter,
        },
        "video_summary": video_summary,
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
    "coop_end_date": "COALESCE(m.coop_end_date, '9999-12-31')",
}


def query_wechat_mcn_authors_page(
    db: sqlite3.Connection,
    *,
    actor: dict,
    requested_org: str | None = None,
    coverage: Literal[
        "all",
        "covered",
        "uncovered",
        "uncovered_active",
        "content_authorized",
        "verified",
        "expiring_30d",
    ] = "all",
    q: str = "",
    sort_by: str = "views",
    sort_dir: Literal["desc", "asc"] = "desc",
    limit: int = 50,
    offset: int = 0,
) -> dict:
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

    author_cols = {r[1] for r in db.execute("PRAGMA table_info(desk_wechat_mcn_authors)").fetchall()}
    has_coop_cols = "content_mgmt_authorized" in author_cols
    eff_org_expr = "COALESCE(p.org, m.mapped_org, m.coop_mapped_org)" if has_coop_cols else "COALESCE(p.org, m.mapped_org)"

    clauses = ["m.in_latest_roster = 1"]
    params: list = []

    if unmapped_only:
        clauses.append(f"{eff_org_expr} IS NULL")
    elif org_scope is not None:
        clauses.append(f"{eff_org_expr} = ?")
        params.append(org_scope)

    if coverage == "covered":
        clauses.append("p.id IS NOT NULL")
    elif coverage == "uncovered":
        clauses.append("p.id IS NULL")
    elif coverage == "uncovered_active":
        clauses.append("p.id IS NULL AND (m.views > 0 OR m.published_videos > 0)")
    elif coverage == "content_authorized":
        clauses.append("m.content_mgmt_authorized = 1" if has_coop_cols else "1 = 0")
    elif coverage == "verified":
        clauses.append("m.is_verified = 1" if has_coop_cols else "1 = 0")
    elif coverage == "expiring_30d":
        if has_coop_cols:
            today_sh = datetime.now(SHANGHAI).date()
            clauses.append("m.coop_end_date BETWEEN ? AND ?")
            params.extend([today_sh.isoformat(), (today_sh + timedelta(days=30)).isoformat()])
        else:
            clauses.append("1 = 0")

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
    if sort_by == "coop_end_date" and not has_coop_cols:
        sort_expr = "m.views"
    dir_sql = "ASC" if sort_dir == "asc" else "DESC"

    base_from = """
        FROM desk_wechat_mcn_authors m
        LEFT JOIN desk_publishing_accounts p
            ON p.id = m.matched_account_id AND p.active = 1 AND p.platform = 'wechat_channels'
        LEFT JOIN desk_accounts u
            ON u.id = p.owner_id
    """

    total = int(db.execute(f"SELECT COUNT(*) {base_from} WHERE {where_sql}", params).fetchone()[0])

    coop_select = (
        """
            m.latest_batch_id,
            m.coop_start_date,
            m.coop_end_date,
            m.content_mgmt_authorized,
            m.comment_mgmt_authorized,
            m.is_verified,
            m.verification_type,
        """
        if has_coop_cols
        else """
            m.latest_batch_id,
            NULL AS coop_start_date,
            NULL AS coop_end_date,
            NULL AS content_mgmt_authorized,
            NULL AS comment_mgmt_authorized,
            NULL AS is_verified,
            NULL AS verification_type,
        """
    )

    rows = db.execute(f"""
        SELECT
            m.author_id,
            m.author_name,
            m.manager_raw,
            COALESCE(m.mapped_org, m.coop_mapped_org) AS mapped_org,
            {eff_org_expr} AS effective_org,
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
            {coop_select}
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
        has_stat = r["latest_batch_id"] is not None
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
            "has_stat_snapshot": has_stat,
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
            "coop_start_date": r["coop_start_date"],
            "coop_end_date": r["coop_end_date"],
            "content_mgmt_authorized": None if r["content_mgmt_authorized"] is None else bool(r["content_mgmt_authorized"]),
            "comment_mgmt_authorized": None if r["comment_mgmt_authorized"] is None else bool(r["comment_mgmt_authorized"]),
            "is_verified": None if r["is_verified"] is None else bool(r["is_verified"]),
            "verification_type": r["verification_type"],
        })

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


VIDEO_SORT_SQL_MAP: dict[str, str] = {
    "views": "v.views",
    "shares": "v.shares",
    "likes": "v.likes",
    "recommends": "v.recommends",
    "comments": "v.comments",
    "follows": "v.follows",
    "interactions": "(v.recommends + v.likes + v.comments + v.shares)",
    "completion_rate_pct": "COALESCE(v.completion_rate_pct, -1)",
    "avg_play_duration_sec": "COALESCE(v.avg_play_duration_sec, -1)",
    "publish_date": "v.publish_date",
}


def query_wechat_mcn_videos_page(
    db: sqlite3.Connection,
    *,
    actor: dict,
    requested_org: str | None = None,
    author_id: str | None = None,
    q: str = "",
    sort_by: str = "views",
    sort_dir: Literal["desc", "asc"] = "desc",
    limit: int = 50,
    offset: int = 0,
) -> dict:
    unmapped_only = False
    if requested_org == "__unmapped__":
        if not is_hq_actor(actor):
            raise DeskError("分省机构成员仅限查看本机构数据", 403)
        org_scope = None
        unmapped_only = True
    else:
        org_scope = effective_org_scope(actor, requested_org)

    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "desk_wechat_mcn_videos" not in tables:
        return {"total": 0, "limit": limit, "offset": offset, "items": []}

    eff_org_expr = "COALESCE(p.org, m.mapped_org, m.coop_mapped_org)"
    clauses = ["v.in_latest_batch = 1"]
    params: list = []

    if unmapped_only:
        clauses.append(f"(v.matched_author_id IS NULL OR {eff_org_expr} IS NULL)")
    elif org_scope is not None:
        # Strict RBAC: branch actors ONLY see videos deterministically linked to an author in their org ([High-5])
        clauses.append(f"v.matched_author_id IS NOT NULL AND {eff_org_expr} = ?")
        params.append(org_scope)

    if author_id and author_id.strip():
        clauses.append("LOWER(v.matched_author_id) = ?")
        params.append(author_id.strip().lower())

    q_clean = (q or "").strip()
    if q_clean:
        like_pat = f"%{q_clean.lower()}%"
        clauses.append("""(
            LOWER(v.description) LIKE ?
            OR LOWER(v.author_name) LIKE ?
            OR LOWER(v.video_id) LIKE ?
            OR LOWER(COALESCE(v.matched_author_id, '')) LIKE ?
        )""")
        params.extend([like_pat, like_pat, like_pat, like_pat])

    where_sql = " AND ".join(clauses)
    sort_expr = VIDEO_SORT_SQL_MAP.get(sort_by, "v.views")
    dir_sql = "ASC" if sort_dir == "asc" else "DESC"

    base_from = """
        FROM desk_wechat_mcn_videos v
        LEFT JOIN desk_wechat_mcn_authors m
            ON m.author_id = v.matched_author_id
        LEFT JOIN desk_publishing_accounts p
            ON p.id = m.matched_account_id AND p.active = 1 AND p.platform = 'wechat_channels'
    """

    total = int(db.execute(f"SELECT COUNT(*) {base_from} WHERE {where_sql}", params).fetchone()[0])

    rows = db.execute(f"""
        SELECT
            v.video_id,
            v.description,
            v.author_name,
            v.publish_date,
            v.matched_author_id,
            v.match_conflict,
            v.completion_rate_pct,
            v.avg_play_duration_sec,
            v.views,
            v.recommends,
            v.likes,
            v.comments,
            v.shares,
            v.shares_raw,
            v.follows,
            v.chat_timeline_shares,
            v.set_ringtone,
            v.set_status,
            v.set_moments_cover,
            (v.recommends + v.likes + v.comments + v.shares) AS interactions,
            v.period_label,
            v.period_start_date,
            v.period_end_date,
            {eff_org_expr} AS effective_org,
            p.id AS publishing_account_id,
            m.is_verified AS author_is_verified,
            m.verification_type AS author_verification_type
        {base_from}
        WHERE {where_sql}
        ORDER BY {sort_expr} {dir_sql}, v.views DESC, v.video_id ASC
        LIMIT ? OFFSET ?
    """, [*params, limit, offset]).fetchall()

    items: list[dict] = []
    for r in rows:
        items.append({
            "video_id": r["video_id"],
            "description": r["description"],
            "author_name": r["author_name"],
            "author_id": r["matched_author_id"],
            "author_match_conflict": r["match_conflict"],
            "author_is_verified": None if r["author_is_verified"] is None else bool(r["author_is_verified"]),
            "author_verification_type": r["author_verification_type"],
            "effective_org": r["effective_org"] or "未标明机构",
            "is_covered": r["publishing_account_id"] is not None,
            "publishing_account_id": r["publishing_account_id"],
            "publish_date": r["publish_date"],
            "completion_rate_pct": r["completion_rate_pct"],
            "avg_play_duration_sec": r["avg_play_duration_sec"],
            "views": int(r["views"]),
            "recommends": int(r["recommends"]),
            "likes": int(r["likes"]),
            "comments": int(r["comments"]),
            "shares": int(r["shares"]),
            "shares_raw": r["shares_raw"],
            "follows": int(r["follows"]),
            "chat_timeline_shares": int(r["chat_timeline_shares"]),
            "set_ringtone": int(r["set_ringtone"]),
            "set_status": int(r["set_status"]),
            "set_moments_cover": int(r["set_moments_cover"]),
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


async def _authenticate_mcn_collector_request(
    request: Request,
    desk: EditorialDesk,
    session_cookie: str,
    write_token: str,
    owner_usernames: frozenset[str],
) -> int | None:
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header:
        scheme, _, cred = auth_header.partition(" ")
        dedicated_tok = os.getenv("HOTSPOT_MCN_INGEST_TOKEN", "").strip()
        valid_tokens = [t for t in (write_token, dedicated_tok) if t and len(t) >= 24]
        if scheme.lower() != "bearer" or not cred or not any(
            secrets.compare_digest(cred.encode("utf-8"), expected.encode("utf-8"))
            for expected in valid_tokens
        ):
            raise DeskError("写入令牌无效或已过期", 401)
        return None

    origin = request.headers.get("origin") or ""
    if origin not in ALLOWED_MCN_EXTENSION_ORIGINS:
        raise DeskError("请配置 Bearer 写入令牌，或从视频号MCN采集插件上传", 403)
    actor = await run_in_threadpool(desk.account, request.cookies.get(session_cookie))
    if not actor or actor.get("must_change_password"):
        raise DeskError("请先用同一浏览器登录矩阵看板工作台，或在插件中填写写入令牌", 401)
    if not _is_hq_admin_actor(actor, owner_usernames):
        raise DeskError("仅总部管理员或超级管理员可同步全机构 MCN 数据", 403)
    return int(actor["id"])


async def _read_bounded_body(request: Request) -> bytes:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BATCH_BYTES:
            raise DeskError("单次上报批次不能超过 20 MB", 413)
        raw.extend(chunk)
    return bytes(raw)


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
        actor_id = await _authenticate_mcn_collector_request(
            request, desk, session_cookie, write_token, owner_usernames
        )
        raw = await _read_bounded_body(request)
        try:
            batch = WechatMcnAuthorBatch.model_validate_json(raw)
        except ValidationError:
            raise DeskError("采集批次不符合视频号 MCN 作者周期数据契约 v1.0", 422) from None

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

    @router.post(COOP_UPLOAD_PATH, status_code=201)
    async def upload_wechat_mcn_coop_batch(
        request: Request,
        response: Response,
        key: Annotated[str, Header(alias="Idempotency-Key")],
        allow_roster_shrink: bool = Query(default=False),
    ):
        actor_id = await _authenticate_mcn_collector_request(
            request, desk, session_cookie, write_token, owner_usernames
        )
        raw = await _read_bounded_body(request)
        try:
            batch = WechatMcnCooperationBatch.model_validate_json(raw)
        except ValidationError:
            raise DeskError("采集批次不符合视频号 MCN 合作作者名册契约 v1.0", 422) from None

        if key != str(batch.batch_id):
            raise DeskError("Idempotency-Key 请求头与批次 batch_id 不一致", 422)

        payload_hash = hashlib.sha256(json_text(batch.model_dump(mode="json")).encode("utf-8")).hexdigest()
        receipt, created = await run_in_threadpool(
            store_wechat_mcn_coop_batch,
            desk,
            actor_id,
            batch,
            payload_hash,
            allow_roster_shrink=allow_roster_shrink,
        )
        if not created:
            response.status_code = 200
        return receipt

    @router.post(VIDEO_UPLOAD_PATH, status_code=201)
    async def upload_wechat_mcn_video_batch(
        request: Request,
        response: Response,
        key: Annotated[str, Header(alias="Idempotency-Key")],
    ):
        actor_id = await _authenticate_mcn_collector_request(
            request, desk, session_cookie, write_token, owner_usernames
        )
        raw = await _read_bounded_body(request)
        try:
            batch = WechatMcnVideoDetailBatch.model_validate_json(raw)
        except ValidationError:
            raise DeskError("采集批次不符合视频号 MCN 单篇视频详情契约 v1.0", 422) from None

        if key != str(batch.batch_id):
            raise DeskError("Idempotency-Key 请求头与批次 batch_id 不一致", 422)

        payload_hash = hashlib.sha256(json_text(batch.model_dump(mode="json")).encode("utf-8")).hexdigest()
        receipt, created = await run_in_threadpool(
            store_wechat_mcn_video_batch,
            desk,
            actor_id,
            batch,
            payload_hash,
        )
        if not created:
            response.status_code = 200
        return receipt

    return router
