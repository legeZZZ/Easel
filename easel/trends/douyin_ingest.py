"""Passive Douyin creator observations and owner binding."""
from __future__ import annotations

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from . import creator_ingest
from .desk import DeskError
from .note_ingest import Batch, Completeness, Note

UPLOAD_PATH = "/api/v1/collectors/douyin/note-batches"
DouyinID = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,29}$")]
ProfileID = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{10,200}$")]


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


def matrix_rows(db, account_id, is_owner):
    return creator_ingest.matrix_rows(db, account_id, is_owner, "douyin")


def visible_works(db, account_id, is_owner, offset):
    return creator_ingest.visible_works(db, account_id, is_owner, offset, "douyin")


def collector_router(desk, session_cookie):
    return creator_ingest.collector_router(desk, session_cookie, UPLOAD_PATH, "douyin", "抖音", DouyinBatch, match_account)
