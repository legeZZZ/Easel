"""Kuaishou profile cards, independent of per-work cumulative observations."""
import hashlib
import json
import time
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .desk import DeskError
from .follower_snapshots import SHANGHAI, Count, record_daily, snapshot_router
from .kuaishou_ingest import match_account
from .note_ingest import json_text, sync_time

UPLOAD_PATH = "/api/v1/collectors/kuaishou/account-overviews"
# Keep abbreviated display strings verbatim. They are not exact integer counts.
Magnitude = Annotated[str, Field(pattern=r"^[0-9]{1,13}(\.[0-9]{1,4})?[万亿]$")]
SignedMagnitude = Annotated[str, Field(pattern=r"^[+-]?[0-9]{1,13}(\.[0-9]{1,4})?[万亿]$")]
Exact = Annotated[int, Field(strict=True, ge=0, le=10**12)]
Signed = Annotated[int, Field(strict=True, ge=-(10**12), le=10**12)]


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    views: Signed | SignedMagnitude | None
    likes: Signed | SignedMagnitude | None
    net_fans: Signed | SignedMagnitude | None
    comments: Signed | SignedMagnitude | None
    shares: Signed | SignedMagnitude | None


class Metrics(Changes):
    views: Exact | Magnitude
    likes: Exact | Magnitude
    comments: Exact | Magnitude
    shares: Exact | Magnitude
    net_fans: Signed | SignedMagnitude
    completion_pct: float | None = Field(strict=True, ge=0, le=100, allow_inf_nan=False)


class Overview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1.0"]
    source: Literal["kuaishou_profile"]
    platform: Literal["kuaishou"]
    account_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    batch_id: UUID
    captured_at: AwareDatetime
    period_days: Literal[7, 30, 90]
    followers_count: Count | None
    followers_display: Magnitude | None
    metrics: Metrics
    yesterday: Changes

    @model_validator(mode="after")
    def validate_total(self):
        if self.followers_count is not None and self.followers_display is not None:
            raise ValueError("粉丝总数冲突")
        return self


def save(desk, actor, data):
    key = str(data.batch_id)
    digest = hashlib.sha256(json_text(data.model_dump(mode="json")).encode()).hexdigest()
    receipt = dict(status="accepted", batch_id=key, accepted_count=1, period_days=data.period_days,
                   followers_count=data.followers_count, followers_display=data.followers_display)
    now = time.time()
    captured = data.captured_at.timestamp()
    day = data.captured_at.astimezone(SHANGHAI).date().isoformat()
    with desk.write() as db:
        aid = match_account(db, actor["id"], data)
        old = db.execute("SELECT account_id,digest FROM desk_kuaishou_overviews WHERE batch_id=?", (key,)).fetchone()
        if old:
            if old["account_id"] != aid or old["digest"] != digest:
                raise DeskError("同一编号已用于其他数据", 409)
            return {**receipt, "duplicate": True}, False
        if not now-86400 <= captured <= now+300:
            raise DeskError("请核对电脑时间并刷新快手首页", 422)
        db.execute("INSERT INTO desk_kuaishou_bindings VALUES (?,?,NULL,?) ON CONFLICT(account_id) DO NOTHING",
                   (aid, data.account_id, now))
        db.execute("""INSERT INTO desk_kuaishou_overviews
            (batch_id,account_id,digest,captured_at,period_days,observed_day,summary)
            VALUES (?,?,?,?,?,?,?)""", (key,aid,digest,captured,data.period_days,day,
            json_text(data.model_dump(include={"followers_count","followers_display","metrics","yesterday"}))))
        if data.followers_count is not None:
            account = db.execute("SELECT * FROM desk_publishing_accounts WHERE id=?", (aid,)).fetchone()
            record_daily(db, account, data, now)
        desk.activity(db, actor["id"], "kuaishou_overview", aid)
        return receipt, True


def collector_router(desk, cookie):
    with desk.archive.connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS desk_kuaishou_overviews (
                batch_id TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
                digest TEXT NOT NULL, captured_at REAL NOT NULL, period_days INTEGER NOT NULL,
                observed_day TEXT NOT NULL, summary TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS desk_ks_period ON desk_kuaishou_overviews(account_id,period_days,observed_day DESC);
        """)
    return snapshot_router(desk, cookie, UPLOAD_PATH, Overview, save)


def history(db, aid):
    rows = db.execute("""
        SELECT * FROM (SELECT *,ROW_NUMBER() OVER (
            PARTITION BY period_days,observed_day ORDER BY captured_at DESC,rowid DESC
        ) AS pos FROM desk_kuaishou_overviews WHERE account_id=?)
        WHERE pos=1 ORDER BY captured_at DESC LIMIT 90
    """, (aid,)).fetchall()
    return {"items": [dict(period_days=r["period_days"], observed_day=r["observed_day"],
                           captured_at=sync_time(r["captured_at"]), **json.loads(r["summary"])) for r in rows]}
