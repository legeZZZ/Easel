"""Current-page collection shared by the Douyin, Kuaishou and Channels adapters."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from .desk import DeskError
from .note_ingest import EXTENSION_ORIGIN, json_text, receipts, utc

# Only these fixed table names are interpolated into SQL.
TABLES = {"douyin": "desk_douyin", "wechat_channels": "desk_channels", "kuaishou": "desk_kuaishou"}
MAX_BYTES = 2 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS {prefix}_bindings (
    account_id INTEGER PRIMARY KEY REFERENCES desk_publishing_accounts(id),
    source_account_id TEXT NOT NULL UNIQUE, profile_id TEXT, bound_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS {prefix}_batches (
    batch_id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    payload_hash TEXT NOT NULL, accepted_count INTEGER NOT NULL, received_at REAL NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS {prefix}_batches_account ON {prefix}_batches(account_id,received_at);
CREATE TABLE IF NOT EXISTS {prefix}_notes (
    account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id), note_id TEXT NOT NULL,
    latest_batch_id TEXT NOT NULL REFERENCES {prefix}_batches(batch_id), latest_at TEXT NOT NULL,
    owner_only INTEGER NOT NULL, PRIMARY KEY(account_id,note_id)
);
CREATE TABLE IF NOT EXISTS {prefix}_observations (
    batch_id TEXT NOT NULL REFERENCES {prefix}_batches(batch_id), account_id INTEGER NOT NULL,
    note_id TEXT NOT NULL, captured_at TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(batch_id,note_id),
    FOREIGN KEY(account_id,note_id) REFERENCES {prefix}_notes(account_id,note_id)
);
"""


def display_title(title, platform):
    return title[:20] if platform == "douyin" else title


def store_batch(desk, owner_id, batch, request_hash, match_account, on_store=None):
    prefix = TABLES[batch.platform]
    batch_id = str(batch.batch_id)
    now = time.time()
    with desk.write() as db:
        account_id = match_account(db, owner_id, batch)
        prior = db.execute(f"SELECT * FROM {prefix}_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if prior:
            if prior["account_id"] != account_id or prior["payload_hash"] != request_hash:
                raise DeskError("同一批次已对应另一份采集数据", 409)
            return receipts(batch_id, prior["accepted_count"]), False
        if on_store:
            on_store(db, account_id, batch, now)
        db.execute(f"INSERT INTO {prefix}_bindings VALUES (?,?,?,?) ON CONFLICT(account_id) DO NOTHING",
                   (account_id, batch.account_id, batch.account_profile_id, now))
        db.execute(f"INSERT INTO {prefix}_batches VALUES (?,?,?,?,?,?)",
                   (batch_id, account_id, request_hash, len(batch.notes), now, json_text(batch.model_dump(mode="json"))))
        for note in batch.notes:
            observed = utc(note.captured_at)
            db.execute(f"""
                INSERT INTO {prefix}_notes VALUES (?,?,?,?,?)
                ON CONFLICT(account_id,note_id) DO UPDATE SET
                    latest_batch_id=CASE WHEN (excluded.latest_at,excluded.latest_batch_id) >
                        ({prefix}_notes.latest_at,{prefix}_notes.latest_batch_id) THEN excluded.latest_batch_id
                        ELSE {prefix}_notes.latest_batch_id END,
                    latest_at=max({prefix}_notes.latest_at,excluded.latest_at),
                    owner_only=max({prefix}_notes.owner_only,excluded.owner_only)
            """, (account_id, note.note_id, batch_id, observed, note.visibility == "owner_only"))
            db.execute(f"INSERT INTO {prefix}_observations VALUES (?,?,?,?,?)",
                       (batch_id, account_id, note.note_id, observed, json_text(note.model_dump(mode="json"))))
        desk.activity(db, owner_id, batch.platform + "_note_batch", account_id)
        return receipts(batch_id, len(batch.notes)), True


def visible_works(db, account_id, is_owner, offset, platform):
    prefix = TABLES[platform]
    from .note_ingest import sync_time
    order = "julianday(json_extract(o.payload,'$.published_at'))" if platform == "kuaishou" else "b.received_at"
    rows = db.execute(f"""
        SELECT n.note_id,n.owner_only,o.payload,b.received_at,COUNT(*) OVER() AS total
        FROM {prefix}_notes n
        JOIN {prefix}_observations o ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
        JOIN {prefix}_batches b ON b.batch_id=o.batch_id
        WHERE n.account_id=? AND (? OR n.owner_only=0)
        ORDER BY {order} DESC,n.note_id DESC LIMIT 31 OFFSET ?
    """, (account_id, is_owner, offset)).fetchall()
    items = []
    for row in rows[:30]:
        note = json.loads(row["payload"])
        if platform == "wechat_channels":
            note["metrics"]["recommends"] = note.get("recommends")
        if platform == "kuaishou":
            note["metrics"].update(completion_rate_pct=note["completion_rate_pct"], boost_views=note["boost_views"])
        items.append({"note_id": row["note_id"], "title": display_title(note["title"], platform), "metrics": note["metrics"],
                      "published_at": note["published_at"], "received_at": sync_time(row["received_at"]),
                      "owner_only": bool(row["owner_only"])})
    return {"items": items, "total": rows[0]["total"] if rows else 0,
            "next_offset": offset + 30 if len(rows) > 30 else None}


def matrix_rows(db, account_id, is_owner, platform):
    """Return latest visible plugin rows and all captured IDs to suppress duplicate imports."""
    prefix = TABLES[platform]
    known = {row[0] for row in db.execute(f"SELECT note_id FROM {prefix}_notes WHERE account_id=?", (account_id,))}
    rows = db.execute(f"""
        SELECT o.payload,n.owner_only,b.received_at FROM {prefix}_notes n
        JOIN {prefix}_observations o ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
        JOIN {prefix}_batches b ON b.batch_id=o.batch_id
        WHERE n.account_id=? AND (? OR n.owner_only=0)
    """, (account_id, is_owner)).fetchall()
    result = []
    for row in rows:
        note = json.loads(row["payload"])
        m = note["metrics"]
        result.append({"content_key": note["note_id"], "title": display_title(note["title"], platform),
                       "published_at": note["published_at"], "public_url": None,
                       "content_type": "image_text" if note["note_type"] == 1 else "video",
                       "owner_only": bool(row["owner_only"]), "source": platform + "_plugin",
                       "updated_at": row["received_at"], "impressions": m["impressions"], "views": m["views"],
                       "likes": m["likes"], "comments": m["comments"], "collects": m["favorites"],
                       "shares": m["shares"], "followers_gained": m["followers_gained"],
                       "avg_watch_sec": m["average_view_seconds"],
                       "ctr_pct": m["cover_click_rate"] * 100 if m["cover_click_rate"] is not None else None,
                       "completion_rate_pct": note.get("completion_rate_pct"), "five_sec_rate_pct": None, "recommends": note.get("recommends")})
    return result, known


def collector_router(desk, session_cookie, path, platform, label, model, match_account, on_store=None):
    with desk.archive.connect() as db:
        db.executescript(SCHEMA.format(prefix=TABLES[platform]))
    router = APIRouter()

    @router.post(path, status_code=201)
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
            batch = model.model_validate_json(bytes(raw))
        except ValidationError:
            raise DeskError(f"采集批次不符合{label}数据契约", 422) from None
        if key != str(batch.batch_id):
            raise DeskError("幂等键与采集批次编号不一致", 422)
        digest = hashlib.sha256(json_text(batch.model_dump(mode="json")).encode()).hexdigest()
        receipt, created = await run_in_threadpool(store_batch, desk, actor["id"], batch, digest, match_account, on_store)
        if platform == "kuaishou":
            receipt["followers_count"] = batch.followers_count
        if not created:
            response.status_code = 200
        return receipt

    return router
