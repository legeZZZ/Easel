"""Current public works on Kuaishou Creator's article analysis page."""
from typing import Literal

from pydantic import Field, model_validator

from . import creator_ingest
from .desk import DeskError
from .douyin_ingest import DouyinBatch, DouyinNote
from .follower_snapshots import Count as FanCount, record_daily
from .note_ingest import Count, NoteMetrics

UPLOAD_PATH = "/api/v1/collectors/kuaishou/note-batches"


class KuaishouMetrics(NoteMetrics):
    views: Count
    likes: Count
    comments: Count
    favorites: Count
    followers_gained: Count
    impressions: None = None
    shares: None = None
    cover_click_rate: None = None
    average_view_seconds: None = None
    danmaku: None = None


class KuaishouNote(DouyinNote):
    cover_url: None = None
    visibility: Literal["unknown"]
    metrics: KuaishouMetrics
    completion_rate_pct: float | None = Field(strict=True, ge=0, le=100, allow_inf_nan=False)
    boost_views: Count | None
    note_type: Literal[2]


class KuaishouBatch(DouyinBatch):
    platform: Literal["kuaishou"]
    source: Literal["kuaishou_public_article_dom"]
    account_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    account_profile_id: None = None
    notes: list[KuaishouNote] = Field(min_length=1, max_length=100)
    followers_count: FanCount | None

    @property
    def captured_at(self):
        return self.finished_at

    @model_validator(mode="after")
    def validate_page(self):
        pages = self.completeness.pages
        if len(pages) != 1 or pages[0].count != len(self.notes) or self.completeness.owner_only_ids:
            raise ValueError("快手公开作品页数量或范围有误")
        if pages[0].captured_at != self.finished_at or self.started_at != self.finished_at:
            raise ValueError("采集时间不一致")
        if any(n.published_at > n.captured_at or n.captured_at != self.finished_at for n in self.notes):
            raise ValueError("快手作品发布时间或采集时间异常")
        return self


def match_account(db, owner_id, batch):
    rows = db.execute("""
        SELECT p.id,p.org,a.org AS actor_org FROM desk_publishing_accounts p
        JOIN desk_accounts a ON a.id=p.owner_id
        WHERE p.owner_id=? AND p.active=1 AND p.platform='kuaishou' AND p.platform_account=?
    """, (owner_id, batch.account_id)).fetchall()
    if len(rows) != 1:
        raise DeskError("快手账号未匹配。请核对登录人，把下方标识填入本人名下对应的在用快手账号。", 409)
    row = rows[0]
    if (row["actor_org"] or "总部") not in ("总部", row["org"] or "总部"):
        raise DeskError("当前快手账号不在你的机构内", 403)
    conflicts = db.execute("""
        SELECT 1 FROM desk_kuaishou_bindings
        WHERE (source_account_id=? AND account_id<>?) OR (account_id=? AND source_account_id<>?)
    """, (batch.account_id, row["id"], row["id"], batch.account_id)).fetchone()
    if conflicts:
        raise DeskError("快手账号绑定冲突，请核对原登记记录。", 403)
    return row["id"]


def save_followers(db, account_id, batch, now):
    if not now - 86400 <= batch.finished_at.timestamp() <= now + 300:
        raise DeskError("采集时间异常，请核对电脑时间并刷新快手作品分析页", 422)
    if batch.followers_count is not None:
        account = db.execute("SELECT * FROM desk_publishing_accounts WHERE id=?", (account_id,)).fetchone()
        record_daily(db, account, batch, now)


def summary(db, account_id):
    # Count each public work once across every page. A missing rate is not zero.
    return dict(db.execute("""
        SELECT SUM(json_extract(o.payload,'$.metrics.views')) AS views,
               SUM(json_extract(o.payload,'$.metrics.likes')) AS likes,
               SUM(json_extract(o.payload,'$.metrics.comments')) AS comments,
               SUM(json_extract(o.payload,'$.metrics.favorites')) AS favorites,
               SUM(json_extract(o.payload,'$.metrics.followers_gained')) AS followers_gained,
               AVG(json_extract(o.payload,'$.completion_rate_pct')) AS completion_rate_pct
        FROM desk_kuaishou_notes n JOIN desk_kuaishou_observations o
        ON o.batch_id=n.latest_batch_id AND o.note_id=n.note_id
        WHERE n.account_id=? AND n.owner_only=0
    """, (account_id,)).fetchone())


def collector_router(desk, session_cookie):
    return creator_ingest.collector_router(desk, session_cookie, UPLOAD_PATH, "kuaishou", "快手",
                                          KuaishouBatch, match_account, on_store=save_followers)
