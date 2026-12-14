"""Passive Douyin creator observations, owner binding and matrix projection."""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, Request, Response
from pydantic import Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

from .desk import DeskError
from .note_ingest import (Batch, Completeness, EXTENSION_ORIGIN, Note, json_text, receipts, utc)

UPLOAD_PATH = "/api/v1/collectors/douyin/note-batches"
DouyinID = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,29}$")]
ProfileID = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{10,200}$")]
MAX_BYTES = 2 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_douyin_bindings (
    account_id INTEGER PRIMARY KEY REFERENCES desk_publishing_accounts(id),
    source_account_id TEXT NOT NULL UNIQUE, profile_id TEXT, bound_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_douyin_batches (
    batch_id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    payload_hash TEXT NOT NULL, accepted_count INTEGER NOT NULL, received_at REAL NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_douyin_batches_account ON desk_douyin_batches(account_id,received_at);
CREATE TABLE IF NOT EXISTS desk_douyin_notes (
    account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id), note_id TEXT NOT NULL,
    latest_batch_id TEXT NOT NULL REFERENCES desk_douyin_batches(batch_id), latest_at TEXT NOT NULL,
    owner_only INTEGER NOT NULL, PRIMARY KEY(account_id,note_id)
);
CREATE TABLE IF NOT EXISTS desk_douyin_observations (
    batch_id TEXT NOT NULL REFERENCES desk_douyin_batches(batch_id), account_id INTEGER NOT NULL,
    note_id TEXT NOT NULL, captured_at TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(batch_id,note_id),
    FOREIGN KEY(account_id,note_id) REFERENCES desk_douyin_notes(account_id,note_id)
);
"""


class DouyinNote(Note):
    note_id: DouyinID
    # This collector does not capture signed/share links; do not accept arbitrary URLs.
    public_url: None = None
    link_status: Literal["missing"]
    link_captured_at: None = None

    @model_validator(mode="after")
    def note_link(self):
        return self


class DouyinCompleteness(Completeness):
    missing_link_ids: list[DouyinID] = Field(max_length=100)
    missing_field_ids: list[DouyinID] = Field(max_length=100)
    owner_only_ids: list[DouyinID] = Field(max_length=100)
    rows_complete: Literal[False]
    links_complete: Literal[False]
    complete: Literal[False]


class DouyinBatch(Batch):
    platform: Literal["douyin"]
    source: Literal["creator_existing_page_response"]
    account_id: DouyinID
    account_profile_id: ProfileID | None = None
    account_reference: None = None
    completeness: DouyinCompleteness
    notes: list[DouyinNote] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def current_page(self):
        if self.scope.type != "loaded_page":
            raise ValueError("仅接收当前页观察数据")
        for note in self.notes:
            if not self.started_at <= note.captured_at <= self.finished_at:
                raise ValueError("作品采集时间不在批次范围内")
        return self


def profile_identity(value):
    try:
        link = urlsplit(value or "")
        if link.scheme == "https" and link.netloc in {"www.douyin.com", "douyin.com", "m.douyin.com"}:
            match = re.fullmatch(r"/user/([A-Za-z0-9_-]{1,200})/?", link.path)
            return match[1] if match else None
    except ValueError:
        pass
    return None


def match_account(db, owner_id, batch):
    bound = db.execute("SELECT * FROM desk_douyin_bindings WHERE source_account_id=?", (batch.account_id,)).fetchone()
    matches = []
    for row in db.execute("""
        SELECT p.*,b.source_account_id FROM desk_publishing_accounts p
        LEFT JOIN desk_douyin_bindings b ON b.account_id=p.id
        WHERE p.owner_id=? AND p.platform='douyin' AND p.active=1
    """, (owner_id,)):
        profile = profile_identity(row["profile_url"])
        identities = {batch.account_id, batch.account_profile_id} - {None}
        if bound:
            if bound["account_id"] == row["id"] and (not profile or profile in identities):
                return row["id"]
        elif row["source_account_id"] is None:
            if profile in identities or (not profile and row["platform_account"] == batch.account_id):
                matches.append(row["id"])
    if bound:
        raise DeskError("当前抖音账号与工作台登录人或登记主页不匹配", 403)
    if len(matches) != 1:
        raise DeskError("请在本人名下登记抖音账号，填写 /user/ 开头的个人主页长链接或数字 UID（不是自定义抖音号）", 409)
    return matches[0]


def store_batch(desk, owner_id, batch, request_hash):
    batch_id = str(batch.batch_id)
    now = time.time()
    with desk.write() as db:
        account_id = match_account(db, owner_id, batch)
        prior = db.execute("SELECT * FROM desk_douyin_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if prior:
            if prior["account_id"] != account_id or prior["payload_hash"] != request_hash:
                raise DeskError("同一批次已对应另一份采集数据", 409)
            return receipts(batch_id, prior["accepted_count"]), False
        db.execute("INSERT INTO desk_douyin_bindings VALUES (?,?,?,?) ON CONFLICT(account_id) DO NOTHING",
                   (account_id, batch.account_id, batch.account_profile_id, now))
        db.execute("INSERT INTO desk_douyin_batches VALUES (?,?,?,?,?,?)",
                   (batch_id, account_id, request_hash, len(batch.notes), now, json_text(batch.model_dump(mode="json"))))
        for note in batch.notes:
            observed = utc(note.captured_at)
            db.execute("""
                INSERT INTO desk_douyin_notes VALUES (?,?,?,?,?)
                ON CONFLICT(account_id,note_id) DO UPDATE SET
                    latest_batch_id=CASE WHEN (excluded.latest_at,excluded.latest_batch_id) >
                        (desk_douyin_notes.latest_at,desk_douyin_notes.latest_batch_id) THEN excluded.latest_batch_id
                        ELSE desk_douyin_notes.latest_batch_id END,
                    latest_at=max(desk_douyin_notes.latest_at,excluded.latest_at),
                    owner_only=max(desk_douyin_notes.owner_only,excluded.owner_only)
            """, (account_id, note.note_id, batch_id, observed, note.visibility == "owner_only"))
            db.execute("INSERT INTO desk_douyin_observations VALUES (?,?,?,?,?)",
                       (batch_id, account_id, note.note_id, observed, json_text(note.model_dump(mode="json"))))
        desk.activity(db, owner_id, "douyin_note_batch", account_id)
        return receipts(batch_id, len(batch.notes)), True


def visible_works(db, account_id, is_owner, offset):
    from .note_ingest import sync_time
    rows = db.execute("""
        SELECT n.note_id,n.owner_only,o.payload,b.received_at,COUNT(*) OVER() AS total
        FROM desk_douyin_notes n
        JOIN desk_douyin_observations o ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
        JOIN desk_douyin_batches b ON b.batch_id=o.batch_id
        WHERE n.account_id=? AND (? OR n.owner_only=0)
        ORDER BY b.received_at DESC,n.note_id DESC LIMIT 31 OFFSET ?
    """, (account_id, is_owner, offset)).fetchall()
    items = []
    for row in rows[:30]:
        note = json.loads(row["payload"])
        items.append({"note_id": row["note_id"], "title": note["title"][:20], "metrics": note["metrics"],
                      "published_at": note["published_at"], "received_at": sync_time(row["received_at"]),
                      "owner_only": bool(row["owner_only"])})
    return {"items": items, "total": rows[0]["total"] if rows else 0,
            "next_offset": offset + 30 if len(rows) > 30 else None}


def matrix_rows(db, account_id, is_owner):
    """Return latest visible plugin rows and all captured IDs to suppress duplicate imports."""
    known = {row[0] for row in db.execute("SELECT note_id FROM desk_douyin_notes WHERE account_id=?", (account_id,))}
    rows = db.execute("""
        SELECT o.payload,n.owner_only,b.received_at FROM desk_douyin_notes n
        JOIN desk_douyin_observations o ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
        JOIN desk_douyin_batches b ON b.batch_id=o.batch_id
        WHERE n.account_id=? AND (? OR n.owner_only=0)
    """, (account_id, is_owner)).fetchall()
    result = []
    for row in rows:
        note = json.loads(row["payload"])
        m = note["metrics"]
        result.append({"content_key": note["note_id"], "title": note["title"][:20],
                       "published_at": note["published_at"], "public_url": None,
                       "content_type": "image_text" if note["note_type"] == 1 else "video",
                       "owner_only": bool(row["owner_only"]), "source": "douyin_plugin",
                       "updated_at": row["received_at"], "impressions": m["impressions"], "views": m["views"],
                       "likes": m["likes"], "comments": m["comments"], "collects": m["favorites"],
                       "shares": m["shares"], "followers_gained": m["followers_gained"],
                       "avg_watch_sec": m["average_view_seconds"],
                       "ctr_pct": m["cover_click_rate"] * 100 if m["cover_click_rate"] is not None else None,
                       "completion_rate_pct": None, "five_sec_rate_pct": None, "recommends": None})
    return result, known


def collector_router(desk, session_cookie):
    with desk.archive.connect() as db:
        db.executescript(SCHEMA)
    router = APIRouter()

    @router.post(UPLOAD_PATH, status_code=201)
    async def upload(request: Request, response: Response,
                     key: Annotated[str, Header(alias="Idempotency-Key")]):
        if request.headers.get("origin") != EXTENSION_ORIGIN:
            raise DeskError("请从热点工作台的作品采集扩展上传", 403)
        actor = await run_in_threadpool(desk.account, request.cookies.get(session_cookie))
        if not actor or actor["must_change_password"]:
            raise DeskError("请先用同一 Chrome 登录热点工作台", 401)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BYTES:
                raise DeskError("本次采集批次超过 2 MB", 413)
            raw.extend(chunk)
        try:
            batch = DouyinBatch.model_validate_json(bytes(raw))
        except ValidationError:
            raise DeskError("采集批次不符合抖音数据契约", 422) from None
        if key != str(batch.batch_id):
            raise DeskError("幂等键与采集批次编号不一致", 422)
        digest = hashlib.sha256(json_text(batch.model_dump(mode="json")).encode()).hexdigest()
        receipt, created = await run_in_threadpool(store_batch, desk, actor["id"], batch, digest)
        if not created:
            response.status_code = 200
        return receipt

    return router
