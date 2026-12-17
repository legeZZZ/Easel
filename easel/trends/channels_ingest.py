"""WeChat Channels creator-page collection. Never bind by nickname."""
from typing import Literal

from pydantic import Field

from . import creator_ingest
from .desk import DeskError
from .douyin_ingest import DouyinBatch, DouyinNote
from .note_ingest import Count

UPLOAD_PATH = "/api/v1/collectors/wechat_channels/note-batches"


class ChannelsNote(DouyinNote):
    cover_url: None = None
    recommends: Count | None = None


class ChannelsBatch(DouyinBatch):
    platform: Literal["wechat_channels"]
    account_id: str = Field(pattern=r"^[A-Za-z0-9_.-][A-Za-z0-9_.@-]{0,119}$")
    account_profile_id: None = None
    notes: list[ChannelsNote] = Field(min_length=1, max_length=100)


def match_account(db, owner_id, batch):
    row = db.execute("""
        SELECT id FROM desk_publishing_accounts
        WHERE owner_id=? AND active=1 AND platform='wechat_channels' AND platform_account=?
    """, (owner_id, batch.account_id)).fetchone()
    binding = db.execute("""
        SELECT account_id,source_account_id FROM desk_channels_bindings
        WHERE source_account_id=? OR account_id=?
    """, (batch.account_id, row["id"] if row else None)).fetchone()
    if binding and (not row or binding["account_id"] != row["id"] or binding["source_account_id"] != batch.account_id):
        raise DeskError("视频号账号已绑定，请核对工作台登录人、在用状态及原登记标识。", 403)
    if not row:
        raise DeskError("视频号账号未匹配，请在本人名下的在用微信视频号填写下方平台账号标识。", 409)
    return row["id"]


def collector_router(desk, session_cookie):
    return creator_ingest.collector_router(desk, session_cookie, UPLOAD_PATH, "wechat_channels", "视频号",
                                          ChannelsBatch, match_account)
