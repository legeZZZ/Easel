"""Account-level WeChat Channels homepage snapshots. No individual followers."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .channels_ingest import match_account
from .desk import DeskError
from .follower_snapshots import Count, SHANGHAI, record_daily, snapshot_router
from .note_ingest import json_text, sync_time

UPLOAD_PATH = "/api/v1/collectors/wechat_channels/fan-snapshots"
SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_channels_follower_snapshots (
    batch_id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    captured_at REAL NOT NULL, received_at REAL NOT NULL, observed_day TEXT NOT NULL,
    followers_count INTEGER NOT NULL, payload_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_channels_followers_by_day
    ON desk_channels_follower_snapshots(account_id, observed_day DESC, captured_at DESC);
"""


class ChannelFollowers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1.0"]
    source: Literal["channels_home"]
    platform: Literal["wechat_channels"]
    batch_id: UUID
    account_id: str = Field(pattern=r"^[A-Za-z0-9_.-][A-Za-z0-9_.@-]{0,119}$")
    captured_at: AwareDatetime
    followers_count: Count


def save_snapshot(desk, actor, data):
    key = str(data.batch_id)
    captured = data.captured_at.timestamp()
    day = data.captured_at.astimezone(SHANGHAI).date().isoformat()
    digest = hashlib.sha256(json_text(data.model_dump(mode="json")).encode()).hexdigest()
    receipt = {"status": "accepted", "batch_id": key, "accepted_count": 1, "followers_count": data.followers_count}
    with desk.write() as db:
        now = time.time()
        aid = match_account(db, actor["id"], data)
        account = db.execute("SELECT * FROM desk_publishing_accounts WHERE id=?", (aid,)).fetchone()
        if (actor.get("org") or "总部") not in ("总部", account["org"] or "总部"):
            raise DeskError("当前视频号不在你的机构内", 403)
        prior = db.execute("""
            SELECT account_id,payload_hash FROM desk_channels_follower_snapshots WHERE batch_id=?
        """, (key,)).fetchone()
        if prior:
            if prior["account_id"] != aid or prior["payload_hash"] != digest:
                raise DeskError("提交编号已用于另一份关注者数据，请刷新首页", 409)
            return {**receipt, "duplicate": True}, False
        if captured > now + 300 or captured < now - 86400:
            raise DeskError("采集时间异常，请核对电脑时间并刷新视频号助手首页", 422)
        db.execute("""
            INSERT INTO desk_channels_bindings(account_id,source_account_id,profile_id,bound_at)
            VALUES (?,?,NULL,?) ON CONFLICT(account_id) DO NOTHING
        """, (aid, data.account_id, now))
        db.execute("""
            INSERT INTO desk_channels_follower_snapshots
            (batch_id,account_id,captured_at,received_at,observed_day,followers_count,payload_hash)
            VALUES (?,?,?,?,?,?,?)
        """, (key, aid, captured, now, day, data.followers_count, digest))
        current = record_daily(db, account, data, now)
        desk.activity(db, actor["id"], "wechat_channels_follower_snapshot", aid)
        return {**receipt, "current": current}, True


def collector_router(desk, session_cookie):
    with desk.archive.connect() as db:
        db.executescript(SCHEMA)
    return snapshot_router(desk, session_cookie, UPLOAD_PATH, ChannelFollowers, save_snapshot)


def history(db, account_id):
    rows = db.execute("""
        SELECT observed_day,captured_at,followers_count FROM (
            SELECT observed_day,captured_at,followers_count,ROW_NUMBER() OVER (
                PARTITION BY observed_day ORDER BY captured_at DESC,received_at DESC
            ) AS position FROM desk_channels_follower_snapshots WHERE account_id=?
        ) WHERE position=1 ORDER BY observed_day DESC LIMIT 91
    """, (account_id,)).fetchall()
    return {"today": datetime.now(SHANGHAI).date().isoformat(), "items": [
        {"observed_day": row["observed_day"], "captured_at": sync_time(row["captured_at"]),
         "followers_count": row["followers_count"],
         "change": row["followers_count"] - rows[i+1]["followers_count"] if i+1 < len(rows) else None}
        for i, row in enumerate(rows[:90])
    ]}
