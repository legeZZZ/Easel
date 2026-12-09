"""Member-owned publishing accounts and the team directory."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from .archive import iso
from .desk import DeskError, EditorialDesk
from .publishing_audiences import AUDIENCE_IDS, AUDIENCE_TREE

Platform = Literal["douyin", "xiaohongshu", "wechat_channels"]
PositiveId = Annotated[int, Field(gt=0, le=9223372036854775807)]
HOSTS = {
    "douyin": {"douyin.com", "www.douyin.com", "m.douyin.com", "v.douyin.com", "iesdouyin.com", "www.iesdouyin.com"},
    "xiaohongshu": {"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com",
                   "xhslink.com", "www.xhslink.com", "xhslink.cn", "www.xhslink.cn"},
    "wechat_channels": {"channels.weixin.qq.com", "weixin.qq.com", "finder.video.qq.com"},
}
PLATFORM_NAMES = {"douyin": "抖音", "xiaohongshu": "小红书", "wechat_channels": "微信视频号"}
SHARE_HOSTS = "|".join(re.escape(host) for host in sorted(set().union(*HOSTS.values())))
SHARE_LINK = re.compile(
    rf"(?:https?://|(?<![A-Za-z0-9_./@-])(?:{SHARE_HOSTS})(?=[/?#]))[A-Za-z0-9._~:/?#\[\]@!$&()*+,;=%-]*",
    flags=re.IGNORECASE,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_publishing_accounts (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    platform TEXT NOT NULL CHECK(platform IN ('douyin','xiaohongshu','wechat_channels')),
    name TEXT NOT NULL, platform_account TEXT, profile_url TEXT, profile_key TEXT,
    positioning TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
    audience_ids TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL, updated_at REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
    CHECK(platform_account IS NOT NULL OR profile_url IS NOT NULL),
    UNIQUE(platform,platform_account), UNIQUE(platform,profile_key)
);
CREATE INDEX IF NOT EXISTS desk_publishing_accounts_owner ON desk_publishing_accounts(owner_id,id);
"""

FIELDS = """
    SELECT p.id,p.owner_id,a.display_name AS owner_name,p.platform,p.name,p.platform_account,
           p.profile_url,p.positioning,p.active,p.audience_ids,p.created_at,p.updated_at,p.revision
    FROM desk_publishing_accounts p JOIN desk_accounts a ON a.id=p.owner_id
"""


def profile_key(url: str) -> str:
    link = urlsplit(url)
    host = link.hostname.removeprefix("www.")
    if host in {"m.douyin.com", "m.xiaohongshu.com"}:
        host = host.removeprefix("m.")
    path = link.path.rstrip("/")
    identity_prefix = {"douyin.com": "/user/", "xiaohongshu.com": "/user/profile/"}.get(host)
    if identity_prefix and path.startswith(identity_prefix):
        return host + identity_prefix + path[len(identity_prefix):].split("/")[0]
    if host in {"v.douyin.com", "xhslink.com", "xhslink.cn"}:
        return host + path
    return urlunsplit(("", host, path, link.query, link.fragment))


def normalize_profile(value: str, platform: Platform) -> str:
    links = list(dict.fromkeys(match.group().rstrip(").,;!") for match in SHARE_LINK.finditer(value)))
    if not links:
        raise ValueError("没有识别到主页链接，请粘贴从账号主页复制的分享内容")
    if len(links) > 1:
        raise ValueError("请只粘贴一个账号的主页分享链接")
    raw = links[0]
    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw
    try:
        link = urlsplit(raw)
        host = (link.hostname or "").removesuffix(".")
        port = link.port
    except ValueError:
        raise ValueError("主页链接格式有误，请从账号主页重新复制") from None
    if not host or link.username is not None or link.password is not None or port not in {None, 80, 443}:
        raise ValueError("主页链接格式有误，请从账号主页重新复制")
    if host not in HOSTS[platform]:
        raise ValueError(f"链接域名与所选平台「{PLATFORM_NAMES[platform]}」不匹配，请核对平台和主页链接")
    if not (link.path.strip("/") or link.query or link.fragment):
        raise ValueError("链接只包含平台官网，请从要登记的账号主页复制分享链接")
    normalized = urlunsplit(("https", host, link.path, link.query, link.fragment))
    if len(normalized) > 1200:
        raise ValueError("主页链接太长，请从账号主页重新复制")
    return normalized


class PublishingAccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    platform: Platform
    name: str = Field(min_length=1, max_length=100)
    platform_account: str | None = Field(default=None, max_length=120)
    profile_url: str | None = Field(default=None, max_length=2400)
    positioning: str = Field(min_length=1, max_length=800)
    active: bool = True
    audience_ids: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("audience_ids")
    @classmethod
    def known_audience_ids(cls, value: list[str]) -> list[str]:
        if not AUDIENCE_IDS.issuperset(value):
            raise ValueError("请从目标人群选项中选择标签")
        return list(dict.fromkeys(value))

    @field_validator("platform_account")
    @classmethod
    def clean_account(cls, value: str | None) -> str | None:
        value = unicodedata.normalize("NFKC", value or "").removeprefix("@").strip()
        if len(value) > 120 or any(char.isspace() or ord(char) < 32 or char in "/\\?#" for char in value):
            raise ValueError("平台账号标识请填写抖音号、小红书号或视频号 ID")
        return value or None

    @field_validator("profile_url")
    @classmethod
    def clean_profile(cls, value: str | None, info: ValidationInfo) -> str | None:
        if not value:
            return None
        if (platform := info.data.get("platform")) is not None:
            return normalize_profile(value, platform)
        return value

    @model_validator(mode="after")
    def check_reference(self):
        if self.platform_account is None and self.profile_url is None:
            raise ValueError("请至少填写平台账号标识或主页分享链接")
        return self

    def values(self) -> tuple:
        key = profile_key(self.profile_url) if self.profile_url else None
        return self.platform, self.name, self.platform_account, self.profile_url, key, self.positioning, self.active


class PublishingAccountUpdate(PublishingAccountInput):
    revision: PositiveId


def serialize(row) -> dict:
    return {**dict(row), "active": bool(row["active"]), "created_at": iso(row["created_at"]),
            "updated_at": iso(row["updated_at"]), "audience_ids": json.loads(row["audience_ids"])}


def publishing_accounts_router(desk: EditorialDesk, account) -> APIRouter:
    router = APIRouter(prefix="/publishing-accounts")
    with desk.archive.connect() as db:
        db.executescript(SCHEMA)
    with desk.write() as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(desk_publishing_accounts)")}
        if "audience_ids" not in columns:
            db.execute("ALTER TABLE desk_publishing_accounts ADD COLUMN audience_ids TEXT NOT NULL DEFAULT '[]'")

    @router.get("")
    def list_accounts(scope: Literal["mine", "team"] = "mine", actor: dict = Depends(account)):
        with desk.archive.connect() as db:
            rows = db.execute(FIELDS + """
                WHERE (? IS NULL OR p.owner_id=?) ORDER BY p.active DESC,p.updated_at DESC,p.id DESC
            """, (None if scope == "team" else actor["id"], actor["id"])).fetchall()
        return {"items": [serialize(row) for row in rows], "audience_tree": AUDIENCE_TREE}

    @router.get("/{account_id}")
    def get_account(account_id: PositiveId, actor: dict = Depends(account)):
        with desk.archive.connect() as db:
            row = db.execute(FIELDS + " WHERE p.id=?", (account_id,)).fetchone()
        if row is None:
            raise DeskError("找不到这个发布账号", 404)
        return {"account": serialize(row), "audience_tree": AUDIENCE_TREE, "is_owner": row["owner_id"] == actor["id"]}

    @router.post("", status_code=201)
    def register(data: PublishingAccountInput, actor: dict = Depends(account)):
        now = time.time()
        with desk.write() as db:
            row = db.execute("""
                INSERT INTO desk_publishing_accounts(owner_id,platform,name,platform_account,profile_url,profile_key,
                    positioning,active,audience_ids,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id
            """, (actor["id"], *data.values(), json.dumps(data.audience_ids), now, now)).fetchone()
            if row is None:
                raise DeskError("该平台账号已登记，请核对账号标识或主页链接", 409)
            desk.activity(db, actor["id"], "publishing_account_create", row["id"])
            return serialize(db.execute(FIELDS + " WHERE p.id=?", (row["id"],)).fetchone())

    @router.put("/{account_id}")
    def edit(account_id: PositiveId, data: PublishingAccountUpdate, actor: dict = Depends(account)):
        with desk.write() as db:
            current = db.execute("""
                SELECT revision FROM desk_publishing_accounts WHERE id=? AND owner_id=?
            """, (account_id, actor["id"])).fetchone()
            if current is None:
                raise DeskError("找不到你的发布账号", 404)
            if current["revision"] != data.revision:
                raise DeskError("账号资料已更新，请刷新后再保存", 409)
            audience = json.dumps(data.audience_ids) if "audience_ids" in data.model_fields_set else None
            try:
                db.execute("""
                    UPDATE desk_publishing_accounts SET platform=?,name=?,platform_account=?,profile_url=?,profile_key=?,
                        positioning=?,active=?,audience_ids=COALESCE(?,audience_ids),updated_at=?,revision=revision+1
                        WHERE id=? AND owner_id=?
                """, (*data.values(), audience, time.time(), account_id, actor["id"]))
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                    raise
                raise DeskError("该平台账号已登记，请核对账号标识或主页链接", 409) from None
            desk.activity(db, actor["id"], "publishing_account_edit", account_id)
            return serialize(db.execute(FIELDS + " WHERE p.id=?", (account_id,)).fetchone())

    return router
