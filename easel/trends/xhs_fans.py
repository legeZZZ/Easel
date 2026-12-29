"""Account-level Xiaohongshu snapshots, separate from note-attributed follows."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .desk import DeskError
from .follower_snapshots import Count, SHANGHAI, record_daily, snapshot_router
from .note_ingest import PlatformID, PositiveID, json_text, match_account, sync_time, xhs_account

UPLOAD_PATH = "/api/v1/collectors/xiaohongshu/fan-snapshots"
Label = Annotated[str, Field(min_length=1, max_length=24, pattern=r"^[\p{L}\p{N} ·&/、+_-]+$")]
Percent = Annotated[float, Field(strict=True, ge=0, le=100, allow_inf_nan=False)]
SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_xhs_fan_snapshots (
    batch_id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    captured_at REAL NOT NULL, received_at REAL NOT NULL, observed_day TEXT NOT NULL,
    period_days INTEGER NOT NULL, followers_count INTEGER NOT NULL,
    gained INTEGER NOT NULL, lost INTEGER NOT NULL,
    portrait TEXT NOT NULL, payload_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_xhs_fans_recent ON desk_xhs_fan_snapshots(account_id, captured_at DESC);
"""


class FanSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1.0"]
    source: Literal["creator_fans_data"]
    platform: Literal["xiaohongshu"]
    batch_id: UUID
    account_id: PlatformID
    captured_at: AwareDatetime
    period_days: Literal[7, 30]
    followers_count: Count
    gained: Count
    lost: Count
    gender: dict[Literal["男性", "女性", "未知", "其他"], Percent] = Field(default_factory=dict)
    sources: dict[Label, Percent] = Field(default_factory=dict, max_length=20)
    interests: list[Label] = Field(default_factory=list, max_length=20)


def save_snapshot(desk, actor, data):
    key = str(data.batch_id)
    captured = data.captured_at.timestamp()
    day = data.captured_at.astimezone(SHANGHAI).date().isoformat()
    payload = data.model_dump(mode="json")
    digest = hashlib.sha256(json_text(payload).encode()).hexdigest()
    portrait = json_text({k: payload[k] for k in ("gender", "sources", "interests")})
    receipt = {"status": "accepted", "batch_id": key, "accepted_count": 1,
               "followers_count": data.followers_count, "period_days": data.period_days}
    with desk.write() as db:
        now = time.time()
        aid = match_account(db, actor["id"], data.account_id)
        account = xhs_account(db, aid, actor)
        prior = db.execute("SELECT account_id,payload_hash FROM desk_xhs_fan_snapshots WHERE batch_id=?", (key,)).fetchone()
        if prior:
            if prior["account_id"] != aid or prior["payload_hash"] != digest:
                raise DeskError("这次粉丝数据与之前提交的记录不同，请刷新后重试", 409)
            return {**receipt, "duplicate": True}, False
        if captured > now + 300 or captured < now - 86400:
            raise DeskError("采集时间异常，请核对电脑时间并刷新粉丝数据页", 422)
        db.execute("INSERT INTO desk_xhs_bindings VALUES (?,?,?) ON CONFLICT(account_id) DO NOTHING",
                   (aid, data.account_id, now))
        db.execute("""
            INSERT INTO desk_xhs_fan_snapshots
            (batch_id,account_id,captured_at,received_at,observed_day,period_days,followers_count,gained,lost,portrait,payload_hash)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (key, aid, captured, now, day, data.period_days, data.followers_count, data.gained, data.lost, portrait, digest))
        current = record_daily(db, account, data, now)
        desk.activity(db, actor["id"], "xiaohongshu_fan_snapshot", aid)
        return {**receipt, "current": current}, True


def collector_router(desk, session_cookie):
    return snapshot_router(desk, session_cookie, UPLOAD_PATH, FanSnapshot, save_snapshot)


def fans_router(desk, account):
    router = APIRouter(prefix="/publishing-accounts")
    with desk.archive.connect() as db:
        db.executescript(SCHEMA)

    @router.get("/{account_id}/fans")
    def history(account_id: PositiveID, actor: dict = Depends(account)):
        with desk.archive.connect() as db:
            row = xhs_account(db, account_id, actor)
            items = db.execute("""
                SELECT * FROM (
                    SELECT *, ROW_NUMBER() OVER (
                        PARTITION BY observed_day,period_days ORDER BY captured_at DESC,received_at DESC
                    ) AS position FROM desk_xhs_fan_snapshots WHERE account_id=?
                ) WHERE position=1 ORDER BY captured_at DESC,received_at DESC LIMIT 60
            """, (account_id,)).fetchall()
        return {"followers_count": row["followers_count"], "items": [
            {"observed_day": r["observed_day"], "captured_at": sync_time(r["captured_at"]),
             "period_days": r["period_days"], "followers_count": r["followers_count"],
             "gained": r["gained"], "lost": r["lost"], "net": r["gained"] - r["lost"],
             **json.loads(r["portrait"])} for r in items
        ]}

    return router
