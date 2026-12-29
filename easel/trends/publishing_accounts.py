"""Member-owned publishing accounts, 12-step FK-safe schema migration, and the team directory."""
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

from .archive import HotspotArchive, iso
from .desk import DeskError, EditorialDesk
from .orgs import ORGANIZATIONS, validate_org
from .publishing_audiences import AUDIENCE_IDS, AUDIENCE_TREE

Platform = Literal["douyin", "xiaohongshu", "wechat_channels", "kuaishou"]
PositiveId = Annotated[int, Field(gt=0, le=9223372036854775807)]
HOSTS = {
    "douyin": {"douyin.com", "www.douyin.com", "m.douyin.com", "v.douyin.com", "iesdouyin.com", "www.iesdouyin.com"},
    "xiaohongshu": {"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com",
                    "xhslink.com", "www.xhslink.com", "xhslink.cn", "www.xhslink.cn"},
    "wechat_channels": {"channels.weixin.qq.com", "weixin.qq.com", "finder.video.qq.com"},
    "kuaishou": {"kuaishou.com", "www.kuaishou.com", "v.kuaishou.com", "m.gifshow.com"},
}
PLATFORM_NAMES = {
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "wechat_channels": "微信视频号",
    "kuaishou": "快手",
}
SHARE_HOSTS = "|".join(re.escape(host) for host in sorted(set().union(*HOSTS.values())))
SHARE_LINK = re.compile(
    rf"(?:https?://|(?<![A-Za-z0-9_./@-])(?:{SHARE_HOSTS})(?=[/?#]))[A-Za-z0-9._~:/?#\[\]@!$&()*+,;=%-]*",
    flags=re.IGNORECASE,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_publishing_accounts (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    platform TEXT NOT NULL CHECK(platform IN ('douyin','xiaohongshu','wechat_channels','kuaishou')),
    name TEXT NOT NULL, platform_account TEXT, profile_url TEXT, profile_key TEXT,
    positioning TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
    audience_ids TEXT NOT NULL DEFAULT '[]',
    org TEXT NOT NULL DEFAULT '总部',
    followers_count INTEGER,
    created_at REAL NOT NULL, updated_at REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
    CHECK(platform_account IS NOT NULL OR profile_url IS NOT NULL),
    UNIQUE(platform,platform_account), UNIQUE(platform,profile_key)
);
CREATE INDEX IF NOT EXISTS desk_publishing_accounts_owner ON desk_publishing_accounts(owner_id,id);
CREATE INDEX IF NOT EXISTS desk_publishing_accounts_org ON desk_publishing_accounts(org,id);
"""

FIELDS = """
    SELECT p.id,p.owner_id,a.display_name AS owner_name,p.platform,p.name,p.platform_account,
           p.profile_url,p.positioning,p.active,p.audience_ids,p.org,p.followers_count,
           p.created_at,p.updated_at,p.revision
    FROM desk_publishing_accounts p JOIN desk_accounts a ON a.id=p.owner_id
"""


def ensure_publishing_accounts_schema(archive: HotspotArchive) -> None:
    """Idempotently create or upgrade desk_publishing_accounts using SQLite's 12-step FK-safe method.

    CRITICAL: Never RENAME the old table in SQLite 3.26+, as that rewrites child table FK definitions!
    Instead: PRAGMA foreign_keys=OFF (outside transaction) -> CREATE _new -> INSERT -> DROP old -> RENAME _new.
    """
    conn = sqlite3.connect(archive.path, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='desk_publishing_accounts'"
        ).fetchone()
        if row is None:
            conn.executescript(SCHEMA)
            return

        ddl = row["sql"] or ""
        if "'kuaishou'" not in ddl:
            conn.execute("PRAGMA foreign_keys = OFF")
            fk_state = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            if fk_state != 0:
                raise RuntimeError("无法在表迁移前临时关闭 SQLite foreign_keys")
            conn.execute("BEGIN IMMEDIATE")
            try:
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(desk_publishing_accounts)")}
                conn.execute("DROP TABLE IF EXISTS desk_publishing_accounts_new")
                conn.execute("""
                    CREATE TABLE desk_publishing_accounts_new (
                        id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
                        platform TEXT NOT NULL CHECK(platform IN ('douyin','xiaohongshu','wechat_channels','kuaishou')),
                        name TEXT NOT NULL, platform_account TEXT, profile_url TEXT, profile_key TEXT,
                        positioning TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
                        audience_ids TEXT NOT NULL DEFAULT '[]',
                        org TEXT NOT NULL DEFAULT '总部',
                        followers_count INTEGER,
                        created_at REAL NOT NULL, updated_at REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                        CHECK(platform_account IS NOT NULL OR profile_url IS NOT NULL),
                        UNIQUE(platform,platform_account), UNIQUE(platform,profile_key)
                    )
                """)
                pa_expr = "NULLIF(platform_account, '')" if "platform_account" in cols else "NULL"
                pu_expr = "NULLIF(profile_url, '')" if "profile_url" in cols else "NULL"
                pk_expr = "profile_key" if "profile_key" in cols else "NULL"
                aud_expr = "audience_ids" if "audience_ids" in cols else ("audience_json" if "audience_json" in cols else "'[]'")
                org_expr = "org" if "org" in cols else "'总部'"
                fol_expr = "followers_count" if "followers_count" in cols else "NULL"
                conn.execute(f"""
                    INSERT INTO desk_publishing_accounts_new(
                        id, owner_id, platform, name, platform_account, profile_url, profile_key,
                        positioning, active, audience_ids, org, followers_count, created_at, updated_at, revision
                    )
                    SELECT id, owner_id, platform, name, {pa_expr}, {pu_expr}, {pk_expr},
                           positioning, active, {aud_expr}, {org_expr}, {fol_expr}, created_at, updated_at, revision
                    FROM desk_publishing_accounts
                """)
                conn.execute("DROP TABLE desk_publishing_accounts")
                conn.execute("ALTER TABLE desk_publishing_accounts_new RENAME TO desk_publishing_accounts")
                conn.execute("CREATE INDEX IF NOT EXISTS desk_publishing_accounts_owner ON desk_publishing_accounts(owner_id,id)")
                conn.execute("CREATE INDEX IF NOT EXISTS desk_publishing_accounts_org ON desk_publishing_accounts(org,id)")
                fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
                if fk_errors:
                    raise RuntimeError(f"表结构升级外键校验未通过: {len(fk_errors)} 项")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.execute("PRAGMA foreign_keys = ON")
            return

        # Table already supports kuaishou -> ensure optional columns & indexes exist
        conn.execute("BEGIN IMMEDIATE")
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(desk_publishing_accounts)")}
            if "audience_ids" not in cols:
                conn.execute("ALTER TABLE desk_publishing_accounts ADD COLUMN audience_ids TEXT NOT NULL DEFAULT '[]'")
            if "org" not in cols:
                conn.execute("ALTER TABLE desk_publishing_accounts ADD COLUMN org TEXT NOT NULL DEFAULT '总部'")
            if "followers_count" not in cols:
                conn.execute("ALTER TABLE desk_publishing_accounts ADD COLUMN followers_count INTEGER")
            conn.execute("CREATE INDEX IF NOT EXISTS desk_publishing_accounts_owner ON desk_publishing_accounts(owner_id,id)")
            conn.execute("CREATE INDEX IF NOT EXISTS desk_publishing_accounts_org ON desk_publishing_accounts(org,id)")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def profile_key(url: str) -> str:
    link = urlsplit(url)
    host = link.hostname.removeprefix("www.")
    if host in {"m.douyin.com", "m.xiaohongshu.com"}:
        host = host.removeprefix("m.")
    path = link.path.rstrip("/")
    identity_prefix = {
        "douyin.com": "/user/",
        "xiaohongshu.com": "/user/profile/",
        "kuaishou.com": "/profile/",
    }.get(host)
    if identity_prefix and path.startswith(identity_prefix):
        return host + identity_prefix + path[len(identity_prefix):].split("/")[0]
    if host in {"v.douyin.com", "xhslink.com", "xhslink.cn", "v.kuaishou.com"}:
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
    org: str = Field(default="总部", max_length=24)
    followers_count: int | None = Field(default=None, ge=0, le=10**10)

    @field_validator("name", "positioning")
    @classmethod
    def sanitize_env_terms(cls, value: str) -> str:
        cleaned = re.sub(r"(?:\u5185\u7f51|\u5916\u7f51|intranet|dmz)", "工作台", value or "", flags=re.IGNORECASE).strip()
        if not cleaned:
            raise ValueError("该项不能为空")
        return cleaned

    @field_validator("org")
    @classmethod
    def check_org(cls, value: str) -> str:
        return validate_org(value)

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
            raise ValueError("平台账号标识请填写抖音号、小红书号、视频号或快手 ID")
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
    d = dict(row)
    return {
        **d,
        "org": d.get("org") or "总部",
        "followers_count": d.get("followers_count"),
        "active": bool(row["active"]),
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
        "audience_ids": json.loads(row["audience_ids"]),
    }


def publishing_accounts_router(desk: EditorialDesk, account) -> APIRouter:
    router = APIRouter(prefix="/publishing-accounts")
    ensure_publishing_accounts_schema(desk.archive)

    @router.get("")
    def list_accounts(scope: Literal["mine", "team"] = "mine", actor: dict = Depends(account)):
        is_agent = actor["role"] == "agent"
        if is_agent and scope == "team":
            raise DeskError("普通账号仅可查看自己名下的发布账号", 403)
        actor_org = actor.get("org") or "总部"
        org_filter = None if actor_org == "总部" else actor_org
        owner_filter = actor["id"] if (is_agent or scope == "mine") else None
        with desk.archive.connect() as db:
            rows = db.execute(FIELDS + """
                WHERE (? IS NULL OR p.owner_id=?)
                  AND (? IS NULL OR p.org=?)
                ORDER BY p.active DESC,p.updated_at DESC,p.id DESC
            """, (owner_filter, owner_filter, org_filter, org_filter)).fetchall()
        return {"items": [serialize(row) for row in rows], "audience_tree": AUDIENCE_TREE, "organizations": list(ORGANIZATIONS)}

    @router.get("/{account_id}")
    def get_account(account_id: PositiveId, actor: dict = Depends(account)):
        with desk.archive.connect() as db:
            row = db.execute(FIELDS + " WHERE p.id=?", (account_id,)).fetchone()
        if row is None:
            raise DeskError("找不到这个发布账号", 404)
        if actor["role"] == "agent" and int(row["owner_id"]) != int(actor["id"]):
            raise DeskError("找不到这个发布账号", 404)
        actor_org = actor.get("org") or "总部"
        if actor_org != "总部" and (row["org"] or "总部") != actor_org:
            raise DeskError("找不到这个发布账号", 404)
        return {"account": serialize(row), "audience_tree": AUDIENCE_TREE, "is_owner": row["owner_id"] == actor["id"]}

    @router.get("/{account_id}/kuaishou-overviews")
    def kuaishou_overviews(account_id: PositiveId, actor: dict = Depends(account)):
        detail = get_account(account_id, actor)
        if detail["account"]["platform"] != "kuaishou":
            raise DeskError("找不到这个快手账号", 404)
        from .kuaishou_overview import history
        with desk.archive.connect() as db:
            return history(db, account_id)

    @router.get("/{account_id}/douyin-overviews")
    def douyin_overviews(account_id: PositiveId, actor: dict = Depends(account)):
        detail = get_account(account_id, actor)
        if detail["account"]["platform"] != "douyin":
            raise DeskError("找不到这个抖音账号", 404)
        from .douyin_overview import history
        with desk.archive.connect() as db:
            return history(db, account_id)

    @router.get("/{account_id}/douyin-works")
    def douyin_works(account_id: PositiveId, offset: Annotated[int, Field(ge=0, le=9223372036854775807)] = 0,
                     actor: dict = Depends(account)):
        detail = get_account(account_id, actor)
        if detail["account"]["platform"] != "douyin":
            raise DeskError("找不到这个抖音账号", 404)
        from .douyin_ingest import visible_works
        with desk.archive.connect() as db:
            return visible_works(db, account_id, detail["is_owner"], offset)

    @router.get("/{account_id}/kuaishou-works")
    def kuaishou_works(account_id: PositiveId, offset: Annotated[int, Field(ge=0, le=9223372036854775807)] = 0,
                       actor: dict = Depends(account)):
        detail = get_account(account_id, actor)
        if detail["account"]["platform"] != "kuaishou":
            raise DeskError("找不到这个快手账号", 404)
        from .creator_ingest import visible_works
        from .kuaishou_ingest import summary
        with desk.archive.connect() as db:
            result = visible_works(db, account_id, detail["is_owner"], offset, "kuaishou")
            if not offset:
                result["summary"] = summary(db, account_id)
            result["followers_count"] = detail["account"]["followers_count"]
            return result

    @router.get("/{account_id}/channels-followers")
    def channels_followers(account_id: PositiveId, actor: dict = Depends(account)):
        detail = get_account(account_id, actor)
        if detail["account"]["platform"] != "wechat_channels":
            raise DeskError("找不到这个视频号账号", 404)
        from .channels_followers import history
        with desk.archive.connect() as db:
            return history(db, account_id)

    @router.get("/{account_id}/channels-works")
    def channels_works(account_id: PositiveId, offset: Annotated[int, Field(ge=0, le=9223372036854775807)] = 0,
                     actor: dict = Depends(account)):
        detail = get_account(account_id, actor)
        if detail["account"]["platform"] != "wechat_channels":
            raise DeskError("找不到这个视频号账号", 404)
        from .creator_ingest import visible_works
        with desk.archive.connect() as db:
            return visible_works(db, account_id, detail["is_owner"], offset, "wechat_channels")

    @router.post("", status_code=201)
    def register(data: PublishingAccountInput, actor: dict = Depends(account)):
        now = time.time()
        actor_org = actor.get("org") or "总部"
        can_assign_org = actor["role"] in ("admin", "editor") and actor_org == "总部"
        assigned_org = data.org if can_assign_org else actor_org
        with desk.write() as db:
            row = db.execute("""
                INSERT INTO desk_publishing_accounts(owner_id,platform,name,platform_account,profile_url,profile_key,
                    positioning,active,audience_ids,org,followers_count,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id
            """, (actor["id"], *data.values(), json.dumps(data.audience_ids), assigned_org, data.followers_count, now, now)).fetchone()
            if row is None:
                raise DeskError("该平台账号已登记，请核对账号标识或主页链接", 409)
            if data.platform == "wechat_channels":
                from .wechat_mcn_ingest import reconcile_wechat_mcn_matches
                reconcile_wechat_mcn_matches(db, now)
            desk.activity(db, actor["id"], "publishing_account_create", row["id"])
            return serialize(db.execute(FIELDS + " WHERE p.id=?", (row["id"],)).fetchone())

    @router.put("/{account_id}")
    def edit(account_id: PositiveId, data: PublishingAccountUpdate, actor: dict = Depends(account)):
        with desk.write() as db:
            current = db.execute("""
                SELECT revision, org, followers_count, platform FROM desk_publishing_accounts WHERE id=? AND owner_id=?
            """, (account_id, actor["id"])).fetchone()
            if current is None:
                raise DeskError("找不到你的发布账号", 404)
            if current["revision"] != data.revision:
                raise DeskError("账号资料已更新，请刷新后再保存", 409)
            audience = json.dumps(data.audience_ids) if "audience_ids" in data.model_fields_set else None
            actor_org = actor.get("org") or "总部"
            can_assign_org = actor["role"] in ("admin", "editor") and actor_org == "总部"
            new_org = (data.org if can_assign_org else None) if "org" in data.model_fields_set else None
            has_fol = "followers_count" in data.model_fields_set
            new_fol = data.followers_count if has_fol else current["followers_count"]
            edit_now = time.time()
            try:
                db.execute("""
                    UPDATE desk_publishing_accounts SET platform=?,name=?,platform_account=?,profile_url=?,profile_key=?,
                        positioning=?,active=?,audience_ids=COALESCE(?,audience_ids),org=COALESCE(?,org),
                        followers_count=?,updated_at=?,revision=revision+1
                        WHERE id=? AND owner_id=?
                """, (*data.values(), audience, new_org, new_fol, edit_now, account_id, actor["id"]))
                if data.platform == current["platform"] == "kuaishou" and data.platform_account:
                    # A changed nickname/avatar can require the owner to explicitly
                    # replace a generated registration code on the same desk record.
                    db.execute("""
                        UPDATE desk_kuaishou_bindings SET source_account_id=?,bound_at=?
                        WHERE account_id=? AND source_account_id GLOB 'ks_*' AND source_account_id<>?
                    """, (data.platform_account, edit_now, account_id, data.platform_account))
                if new_org and new_org != (current["org"] or "总部"):
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                    if "desk_agent_posts" in tables:
                        db.execute(
                            "UPDATE desk_agent_posts SET org=?, updated_at=? WHERE publishing_account_id=?",
                            (new_org, edit_now, account_id),
                        )
                    if "desk_agent_daily_packages" in tables:
                        db.execute(
                            "UPDATE desk_agent_daily_packages SET org=?, updated_at=? WHERE publishing_account_id=?",
                            (new_org, edit_now, account_id),
                        )
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                    raise
                raise DeskError("该平台账号已登记，请核对账号标识或主页链接", 409) from None
            if data.platform == "wechat_channels" or current["platform"] == "wechat_channels":
                from .wechat_mcn_ingest import reconcile_wechat_mcn_matches
                reconcile_wechat_mcn_matches(db, edit_now)
            desk.activity(db, actor["id"], "publishing_account_edit", account_id)
            return serialize(db.execute(FIELDS + " WHERE p.id=?", (account_id,)).fetchone())

    return router
