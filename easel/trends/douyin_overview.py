"""Douyin homepage account statistics. Fan index is not a follower count."""
import hashlib
import json
import time
from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .desk import DeskError
from .douyin_ingest import DouyinID, ProfileID, match_account
from .follower_snapshots import SHANGHAI, record_daily, snapshot_router
from .note_ingest import Count, json_text, sync_time

UPLOAD_PATH = "/api/v1/collectors/douyin/account-overviews"


class Metrics(BaseModel):
    model_config = ConfigDict(extra="forbid")
    views: Count
    profile_views: Count
    likes: Count
    shares: Count
    comments: Count
    net_fans: int = Field(strict=True, ge=-(10**12), le=10**12)


class Overview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1.0"]
    platform: Literal["douyin"]
    source: Literal["douyin_home"]
    account_id: DouyinID
    account_profile_id: ProfileID | None = None
    batch_id: UUID
    captured_at: AwareDatetime
    period_days: Literal[1, 7, 30]
    start_date: date
    end_date: date
    fan_index: Count | None
    followers_count: Count | None
    metrics: Metrics | None

    @model_validator(mode="after")
    def consistent(self):
        if (self.start_date > self.end_date or (self.end_date-self.start_date).days+1 != self.period_days
                or self.end_date >= self.captured_at.astimezone(SHANGHAI).date()):
            raise ValueError("统计周期不一致")
        if self.fan_index is None and self.followers_count is None and self.metrics is None:
            raise ValueError("没有数据")
        if self.followers_count is not None and self.followers_count > 10**10:
            raise ValueError("粉丝人数异常")
        return self


def save(desk, actor, data):
    key = str(data.batch_id)
    digest = hashlib.sha256(json_text(data.model_dump(mode="json")).encode()).hexdigest()
    receipt = dict(status="accepted", batch_id=key, accepted_count=1, period_days=data.period_days,
                   fan_index=data.fan_index, followers_count=data.followers_count, has_metrics=data.metrics is not None)
    now = time.time()
    captured = data.captured_at.timestamp()
    with desk.write() as db:
        aid = match_account(db, actor["id"], data)
        account = db.execute("SELECT * FROM desk_publishing_accounts WHERE id=?", (aid,)).fetchone()
        if (actor.get("org") or "总部") not in ("总部", account["org"] or "总部"):
            raise DeskError("账号不在本机构内", 403)
        old = db.execute("SELECT account_id,digest FROM desk_douyin_overviews WHERE batch_id=?", (key,)).fetchone()
        if old:
            if old["account_id"] != aid or old["digest"] != digest:
                raise DeskError("同一编号已用于其他数据", 409)
            return {**receipt, "duplicate": True}, False
        if not now-86400 <= captured <= now+300:
            raise DeskError("请核对电脑时间并刷新抖音首页", 422)
        db.execute("INSERT INTO desk_douyin_bindings VALUES (?,?,?,?) ON CONFLICT(account_id) DO NOTHING",
                   (aid, data.account_id, data.account_profile_id, now))
        db.execute("""INSERT INTO desk_douyin_overviews
            (batch_id,account_id,digest,captured_at,period_days,start_date,end_date,fan_index,followers_count,metrics)
            VALUES (?,?,?,?,?,?,?,?,?,?)""", (key, aid, digest, captured, data.period_days, data.start_date.isoformat(),
            data.end_date.isoformat(), data.fan_index, data.followers_count,
            json_text(data.metrics.model_dump()) if data.metrics else None))
        if data.followers_count is not None:
            record_daily(db, account, data, now)
        desk.activity(db, actor["id"], "douyin_overview", aid)
        return receipt, True


def collector_router(desk, cookie):
    with desk.archive.connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS desk_douyin_overviews (
                batch_id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
                digest TEXT NOT NULL, captured_at REAL NOT NULL, period_days INTEGER NOT NULL,
                start_date TEXT NOT NULL, end_date TEXT NOT NULL, fan_index INTEGER, followers_count INTEGER, metrics TEXT
            );
            CREATE INDEX IF NOT EXISTS desk_douyin_period ON desk_douyin_overviews(account_id,period_days,end_date DESC);
        """)
    return snapshot_router(desk, cookie, UPLOAD_PATH, Overview, save)


def history(db, aid):
    rows = db.execute("""
        SELECT * FROM (SELECT *,ROW_NUMBER() OVER (
            PARTITION BY period_days,end_date ORDER BY captured_at DESC,rowid DESC
        ) AS pos FROM desk_douyin_overviews WHERE account_id=?)
        WHERE pos=1 ORDER BY captured_at DESC LIMIT 90
    """, (aid,)).fetchall()
    return {"items": [dict(period_days=r["period_days"], start_date=r["start_date"], end_date=r["end_date"],
                           captured_at=sync_time(r["captured_at"]), fan_index=r["fan_index"],
                           followers_count=r["followers_count"], metrics=json.loads(r["metrics"]) if r["metrics"] else None)
                      for r in rows]}
