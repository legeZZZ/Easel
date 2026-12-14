"""Account-bound Xiaohongshu collection batches and attribution-ready observations."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, datetime, timezone
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from .archive import iso
from .desk import DeskError, EditorialDesk

PlatformID = Annotated[str, Field(pattern=r"^[a-f0-9]{24}$")]
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]
Count = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Text = Annotated[str, Field(max_length=2400)]
METRICS = ("impressions", "views", "cover_click_rate", "likes", "comments", "favorites",
           "followers_gained", "shares", "average_view_seconds", "danmaku")
SYNC_TOTALS = tuple(metric for metric in METRICS if metric not in ("cover_click_rate", "average_view_seconds"))
UPLOAD_PATH = "/api/v1/collectors/xiaohongshu/note-batches"
EXTENSION_ORIGIN = "chrome-extension://hckalekdfkilijopoojfoafcbihanmdk"
MAX_BATCH_BYTES = 32 * 1024 * 1024
MAX_NOTES = 20_000
HOSTS = {"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com"}
PROFILE = re.compile(r"^/user/profile/([a-f0-9]{24})(?:/|$)")
NOTE = re.compile(r"^/(?:explore/|discovery/item/|user/profile/[a-f0-9]{24}/)([a-f0-9]{24})/?$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_xhs_bindings (
    account_id INTEGER PRIMARY KEY REFERENCES desk_publishing_accounts(id),
    source_account_id TEXT NOT NULL UNIQUE, bound_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_xhs_batches (
    batch_id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    source_account_id TEXT NOT NULL, payload_hash TEXT NOT NULL, accepted_count INTEGER NOT NULL,
    started_at TEXT NOT NULL, finished_at TEXT NOT NULL, received_at REAL NOT NULL,
    scope TEXT NOT NULL, completeness TEXT NOT NULL, warnings TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'creator_data_analysis_dom_with_list_ids'
);
CREATE INDEX IF NOT EXISTS desk_xhs_batches_account ON desk_xhs_batches(account_id,received_at);
CREATE TABLE IF NOT EXISTS desk_xhs_notes (
    account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id), note_id TEXT NOT NULL,
    latest_batch_id TEXT NOT NULL REFERENCES desk_xhs_batches(batch_id), latest_at TEXT NOT NULL,
    owner_only INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account_id,note_id)
);
CREATE INDEX IF NOT EXISTS desk_xhs_notes_account_time ON desk_xhs_notes(account_id,latest_at,note_id);
CREATE TABLE IF NOT EXISTS desk_xhs_observations (
    batch_id TEXT NOT NULL REFERENCES desk_xhs_batches(batch_id), account_id INTEGER NOT NULL,
    note_id TEXT NOT NULL, captured_at TEXT NOT NULL, published_at TEXT NOT NULL, title TEXT NOT NULL,
    public_url TEXT, cover_url TEXT, note_type INTEGER, published_text TEXT NOT NULL,
    visibility TEXT NOT NULL, link_status TEXT NOT NULL, link_captured_at TEXT,
    impressions INTEGER, views INTEGER, cover_click_rate REAL, likes INTEGER, comments INTEGER,
    favorites INTEGER, followers_gained INTEGER, shares INTEGER, average_view_seconds REAL, danmaku INTEGER,
    raw_metrics TEXT NOT NULL, PRIMARY KEY(batch_id,note_id),
    FOREIGN KEY(account_id,note_id) REFERENCES desk_xhs_notes(account_id,note_id)
);
CREATE INDEX IF NOT EXISTS desk_xhs_observations_note ON desk_xhs_observations(account_id,note_id,captured_at);
"""


def utc(value: AwareDatetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def sync_time(value: float) -> str:
    return utc(datetime.fromtimestamp(value, timezone.utc))


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def xhs_path(value: str | None) -> str:
    try:
        link = urlsplit(value or "")
        if link.scheme == "https" and link.hostname in HOSTS and link.netloc.lower() == link.hostname:
            return link.path
    except ValueError:
        pass
    return ""


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoteMetrics(Contract):
    impressions: Count | None
    views: Count | None
    cover_click_rate: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None
    likes: Count | None
    comments: Count | None
    favorites: Count | None
    followers_gained: Count | None
    shares: Count | None
    average_view_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    danmaku: Count | None


class Note(Contract):
    note_id: PlatformID
    title: str = Field(max_length=500)
    cover_url: Annotated[str, Field(max_length=4096)] | None
    published_at: AwareDatetime
    published_text: Text
    note_type: Annotated[int, Field(ge=0, le=1000)] | None
    metrics: NoteMetrics
    raw_metrics: dict[str, Text | None]
    captured_at: AwareDatetime
    public_url: Annotated[str, Field(max_length=4096)] | None
    link_status: Literal["captured", "missing"]
    visibility: Literal["owner_only", "unknown"]
    link_captured_at: AwareDatetime | None

    @field_validator("raw_metrics")
    @classmethod
    def raw_keys(cls, value):
        if set(value) != set(METRICS):
            raise ValueError("原始指标与协议不符")
        return value

    @model_validator(mode="after")
    def note_link(self):
        if self.public_url is not None:
            match = NOTE.fullmatch(xhs_path(self.public_url))
            if not match or match[1] != self.note_id:
                raise ValueError("原文链接与笔记 ID 不符")
        return self


class CollectionScope(Contract):
    type: Literal["all_platform_available", "loaded_page"]
    note_type: Literal["all", "current_filter"]
    published_from: date | None
    published_to: date | None
    platform_notice: Text


class CollectionPage(Contract):
    page: PositiveID
    count: Count
    captured_at: AwareDatetime


class Completeness(Contract):
    rows_complete: bool
    expected_total: Count | None
    collected_total: Count
    pages: list[CollectionPage] = Field(max_length=MAX_NOTES)
    links_complete: bool
    missing_link_ids: list[PlatformID] = Field(max_length=MAX_NOTES)
    missing_field_ids: list[PlatformID] = Field(max_length=MAX_NOTES)
    owner_only_ids: list[PlatformID] = Field(max_length=MAX_NOTES)
    link_access_verified: Literal[False]
    complete: bool


class Batch(Contract):
    schema_version: Literal["1.0"]
    batch_id: UUID
    platform: Literal["xiaohongshu"]
    source: Literal["creator_data_analysis_dom_with_list_ids", "creator_existing_page_response"]
    account_id: PlatformID
    account_reference: Annotated[str, Field(pattern=r"^desk-xhs-[1-9][0-9]{0,18}$")] | None = None
    started_at: AwareDatetime
    finished_at: AwareDatetime
    scope: CollectionScope
    completeness: Completeness
    notes: list[Note] = Field(max_length=MAX_NOTES)
    warnings: list[Text] = Field(max_length=1000)

    @model_validator(mode="after")
    def consistent(self):
        if self.finished_at < self.started_at:
            raise ValueError("采集时间顺序有误")
        if len({note.note_id for note in self.notes}) != len(self.notes) or len(self.notes) != self.completeness.collected_total:
            raise ValueError("采集笔记数量或笔记 ID 有误")
        if self.completeness.rows_complete and self.completeness.expected_total != len(self.notes):
            raise ValueError("完整采集批次的笔记条数不一致")
        for note in self.notes:
            match = PROFILE.match(xhs_path(note.public_url))
            if match and match[1] != self.account_id:
                raise ValueError("笔记原文链接中的账号 ID 与批次不一致")
        return self


def xhs_account(db, account_id, actor: dict | None = None):
    row = db.execute("SELECT * FROM desk_publishing_accounts WHERE id=? AND platform='xiaohongshu'", (account_id,)).fetchone()
    if row is None:
        raise DeskError("未找到小红书发布账号", 404)
    if actor is not None:
        if actor["role"] == "agent" and int(row["owner_id"]) != int(actor["id"]):
            raise DeskError("未找到小红书发布账号", 404)
        actor_org = actor.get("org") or "总部"
        row_org = (row["org"] if "org" in row.keys() else None) or "总部"
        if actor_org != "总部" and row_org != actor_org:
            raise DeskError("未找到小红书发布账号", 404)
    return row


def receipts(batch_id, count):
    return {"status": "accepted", "batch_id": batch_id, "accepted_count": count, "receipt_id": batch_id}


def match_account(db, owner_id: int, source_id: str) -> int:
    bound = db.execute("SELECT account_id FROM desk_xhs_bindings WHERE source_account_id=?", (source_id,)).fetchone()
    matched = []
    for row in db.execute("""
        SELECT p.id,p.profile_url,p.platform_account,b.source_account_id
        FROM desk_publishing_accounts p LEFT JOIN desk_xhs_bindings b ON b.account_id=p.id
        WHERE p.owner_id=? AND p.platform='xiaohongshu' AND p.active=1
    """, (owner_id,)):
        profile = PROFILE.match(xhs_path(row["profile_url"]))
        identity = profile[1] if profile else row["platform_account"]
        if bound:
            if bound["account_id"] == row["id"] and (not profile or identity == source_id):
                return row["id"]
        elif row["source_account_id"] is None and identity == source_id:
            matched.append(row["id"])
    if bound:
        raise DeskError("当前小红书账号与工作台登录人或登记主页不匹配", 403)
    if len(matched) != 1:
        raise DeskError("请确认工作台已登记当前小红书账号，并填写包含账号 ID 的个人主页长链接", 409)
    return matched[0]


def store_batch(desk, owner_id: int, batch: Batch, request_hash: str) -> tuple[dict, bool]:
    batch_id = str(batch.batch_id)
    now = time.time()
    with desk.write() as db:
        account_id = match_account(db, owner_id, batch.account_id)
        if batch.account_reference not in (None, f"desk-xhs-{account_id}"):
            raise DeskError("笔记批次的登记账号不匹配", 403)
        prior = db.execute("SELECT account_id,payload_hash,accepted_count FROM desk_xhs_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if prior:
            if prior["account_id"] != account_id or prior["payload_hash"] != request_hash:
                raise DeskError("同一批次已对应另一份采集数据", 409)
            return receipts(batch_id, prior["accepted_count"]), False
        if batch.notes or batch.completeness.rows_complete:
            db.execute("INSERT INTO desk_xhs_bindings VALUES (?,?,?) ON CONFLICT(account_id) DO NOTHING",
                       (account_id, batch.account_id, now))
        db.execute("""
            INSERT INTO desk_xhs_batches(batch_id,account_id,source_account_id,payload_hash,accepted_count,
                  started_at,finished_at,received_at,scope,completeness,warnings,source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """, (batch_id, account_id, batch.account_id, request_hash, len(batch.notes), utc(batch.started_at),
              utc(batch.finished_at), now, json_text(batch.scope.model_dump(mode="json")),
              json_text(batch.completeness.model_dump(mode="json")), json_text(batch.warnings), batch.source))
        for note in batch.notes:
            observed = utc(note.captured_at)
            db.execute("""
                INSERT INTO desk_xhs_notes VALUES (?,?,?,?,?)
                ON CONFLICT(account_id,note_id) DO UPDATE SET
                  latest_batch_id=CASE WHEN (excluded.latest_at,excluded.latest_batch_id) >
                    (desk_xhs_notes.latest_at,desk_xhs_notes.latest_batch_id) THEN excluded.latest_batch_id
                    ELSE desk_xhs_notes.latest_batch_id END,
                  latest_at=max(desk_xhs_notes.latest_at,excluded.latest_at),
                  owner_only=max(desk_xhs_notes.owner_only,excluded.owner_only)
            """, (account_id, note.note_id, batch_id, observed, note.visibility == "owner_only"))
            db.execute("""
                INSERT INTO desk_xhs_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (batch_id, account_id, note.note_id, observed, utc(note.published_at), note.title,
                  note.public_url, note.cover_url, note.note_type, note.published_text, note.visibility, note.link_status,
                  utc(note.link_captured_at) if note.link_captured_at else None,
                  *(getattr(note.metrics, field) for field in METRICS), json_text(note.raw_metrics)))
        desk.activity(db, owner_id, "xiaohongshu_note_batch", account_id)
        return receipts(batch_id, len(batch.notes)), True


def note_router(desk: EditorialDesk, account) -> APIRouter:
    router = APIRouter(prefix="/publishing-accounts")
    with desk.archive.connect() as db:
        db.executescript(SCHEMA)
    with desk.write() as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(desk_xhs_batches)")}
        if "source" not in columns:
            db.execute("""
                ALTER TABLE desk_xhs_batches ADD COLUMN source TEXT NOT NULL DEFAULT 'creator_data_analysis_dom_with_list_ids'
            """)

    @router.get("/{account_id}/notes")
    def notes(account_id: PositiveID, limit: Annotated[int, Query(ge=1, le=100)] = 30,
              offset: Annotated[int, Query(ge=0)] = 0, actor: dict = Depends(account)):
        with desk.archive.connect() as db:
            row = xhs_account(db, account_id, actor)
            owner = row["owner_id"] == actor["id"]
            rows = db.execute("""
                SELECT n.owner_only,n.note_id,o.title,o.published_at,o.public_url,o.captured_at,o.note_type,b.received_at,
                       o.impressions,o.views,o.cover_click_rate,o.likes,o.comments,o.favorites,o.followers_gained,
                       o.shares,o.average_view_seconds,o.danmaku,
                       (SELECT count(*) FROM desk_xhs_observations h WHERE h.account_id=n.account_id
                            AND h.note_id=n.note_id) AS observation_count
                FROM desk_xhs_notes n JOIN desk_xhs_observations o ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
                JOIN desk_xhs_batches b ON b.batch_id=o.batch_id
                WHERE n.account_id=? AND (? OR n.owner_only=0)
                ORDER BY o.published_at DESC,n.note_id LIMIT ? OFFSET ?
            """, (account_id, owner, limit + 1, offset)).fetchall()
            publications = {}
            if rows:
                for post in db.execute("""
                    SELECT p.id,p.url,p.content_type,p.promotion,c.id AS choice_id,c.topic_id,c.topic_title,c.track,
                           c.direction,c.angle,c.option_id,c.run_id,c.result_index
                    FROM desk_publications p JOIN desk_drafts d ON d.id=p.draft_id
                    JOIN desk_choices c ON c.id=d.choice_id
                    WHERE p.publishing_account_id=? OR (p.publishing_account_id IS NULL AND p.publisher_id=?)
                    ORDER BY (p.publishing_account_id IS NULL),p.id
                """, (account_id, row["owner_id"])):
                    if match := NOTE.fullmatch(xhs_path(post["url"])):
                        publications.setdefault(match[1], {key: post[key] for key in post.keys() if key != "url"})
        items = []
        for item in rows[:limit]:
            note = dict(item)
            note["received_at"] = sync_time(note["received_at"])
            note["metrics"] = {field: note.pop(field) for field in METRICS}
            note["attribution"] = publications.get(note["note_id"])
            if not owner:
                note["public_url"] = None
            items.append(note)
        return {"items": items, "next_offset": offset + limit if len(rows) > limit else None}

    @router.get("/{account_id}/sync-trend")
    def sync_trend(account_id: PositiveID, limit: Annotated[int, Query(ge=1, le=100)] = 60,
                   actor: dict = Depends(account)):
        aggregates = ", ".join(f"CASE WHEN count(o.{metric})=count(o.note_id) THEN sum(o.{metric}) END AS {metric}"
                               for metric in SYNC_TOTALS)
        with desk.archive.connect() as db:
            db.execute("BEGIN")
            row = xhs_account(db, account_id, actor)
            params = {"account": account_id, "owner": row["owner_id"] == actor["id"], "limit": limit}
            notes = db.execute("""
                SELECT count(*) FROM desk_xhs_notes WHERE account_id=:account AND (:owner OR owner_only=0)
            """, params).fetchone()[0]
            rows = db.execute(f"""
                WITH recent AS (
                    SELECT b.batch_id,b.received_at,b.finished_at,count(*) OVER () AS sync_count
                    FROM desk_xhs_batches b WHERE b.account_id=:account AND (:owner OR EXISTS (
                        SELECT 1 FROM desk_xhs_observations o JOIN desk_xhs_notes n
                        ON n.account_id=o.account_id AND n.note_id=o.note_id
                        WHERE o.batch_id=b.batch_id AND n.owner_only=0
                    ))
                    ORDER BY b.received_at DESC,b.rowid DESC LIMIT :limit
                ), visible AS (
                    SELECT o.* FROM recent r JOIN desk_xhs_observations o ON o.batch_id=r.batch_id
                    JOIN desk_xhs_notes n ON n.account_id=o.account_id AND n.note_id=o.note_id
                    WHERE :owner OR n.owner_only=0
                )
                SELECT r.batch_id,r.received_at,r.finished_at,r.sync_count,count(o.note_id) AS note_count,
                       group_concat(o.note_id) AS note_ids,{aggregates}
                FROM recent r LEFT JOIN visible o ON o.batch_id=r.batch_id
                GROUP BY r.batch_id ORDER BY r.received_at DESC,r.batch_id DESC
            """, params).fetchall()
        items = []
        for batch in rows:
            note_ids = batch["note_ids"]
            # Compare syncs on the same visible notes even when the platform reorders the page.
            sample = hashlib.sha256(",".join(sorted(note_ids.split(","))).encode()).hexdigest() if note_ids else None
            items.append({"batch_id": batch["batch_id"], "received_at": sync_time(batch["received_at"]),
                          "captured_at": batch["finished_at"], "note_count": batch["note_count"],
                          "sample_key": sample, "metrics": {key: batch[key] for key in SYNC_TOTALS}})
        return {"items": items, "summary": {"note_count": notes, "sync_count": rows[0]["sync_count"] if rows else 0,
                                             "last_sync_at": items[0]["received_at"] if items else None}}

    @router.get("/{account_id}/notes/{note_id}/observations")
    def observations(account_id: PositiveID, note_id: PlatformID, order: Literal["capture", "sync"] = "capture",
                     actor: dict = Depends(account)):
        with desk.archive.connect() as db:
            row = xhs_account(db, account_id, actor)
            note = db.execute("SELECT owner_only FROM desk_xhs_notes WHERE account_id=? AND note_id=?",
                              (account_id, note_id)).fetchone()
            if note is None or (note["owner_only"] and row["owner_id"] != actor["id"]):
                raise DeskError("未找到可查看的笔记", 404)
            time_column = "b.received_at" if order == "sync" else "o.captured_at"
            rows = db.execute(f"""
                SELECT o.batch_id,o.captured_at,b.received_at,impressions,views,cover_click_rate,likes,comments,favorites,
                       followers_gained,shares,average_view_seconds,danmaku
                FROM desk_xhs_observations o JOIN desk_xhs_batches b ON b.batch_id=o.batch_id
                WHERE o.account_id=? AND o.note_id=?
                ORDER BY {time_column} DESC,o.batch_id DESC LIMIT 100
            """, (account_id, note_id)).fetchall()
        return {"items": [{**dict(item), "received_at": sync_time(item["received_at"])} for item in rows]}

    return router


def collector_router(desk: EditorialDesk, session_cookie: str) -> APIRouter:
    router = APIRouter()

    @router.post(UPLOAD_PATH, status_code=201)
    async def upload(request: Request, response: Response,
                     key: Annotated[str, Header(alias="Idempotency-Key")]):
        if request.headers.get("origin") != EXTENSION_ORIGIN:
            raise DeskError("请从热点工作台的笔记采集扩展上传", 403)
        actor = await run_in_threadpool(desk.account, request.cookies.get(session_cookie))
        if not actor or actor["must_change_password"]:
            raise DeskError("请先用同一 Chrome 登录热点工作台", 401)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BATCH_BYTES:
                raise DeskError("本次采集批次超过 32 MB", 413)
            raw.extend(chunk)
        try:
            batch = Batch.model_validate_json(bytes(raw))
        except ValidationError:
            raise DeskError("采集批次不符合笔记数据契约", 422) from None
        if key != str(batch.batch_id):
            raise DeskError("幂等键与采集批次编号不一致", 422)
        request_hash = hashlib.sha256(json_text(batch.model_dump(mode="json")).encode()).hexdigest()
        receipt, created = await run_in_threadpool(store_batch, desk, actor["id"], batch, request_hash)
        if not created:
            response.status_code = 200
        return receipt

    return router
