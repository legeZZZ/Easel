"""M2 Spark Studio: team-shared viral work breakdown, GLM-4.7 analysis, idea tags, voting, and attribution."""
from __future__ import annotations

import html
import ipaddress
import json
import logging
import re
import socket
import time
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request as UrlRequest, build_opener

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .archive import iso
from .creations import template_draft
from .desk import DeskError, EditorialDesk
from .hotspot_dispatch import infer_account_track, normalize_direction_and_category
from .llm_client import LLMError, call_llm_json, llm_config
from .matrix_dashboard import ensure_matrix_dashboard_schema, load_visible_matrix_data
from .orgs import PLATFORM_BY_LABEL, PLATFORM_LABELS, can_write_publishing_account, effective_org_scope

LOGGER = logging.getLogger(__name__)
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]
SparkKind = Literal["work", "idea"]
SparkStatus = Literal["待采用", "已排期拍摄", "已产出验证"]
SparkPlatform = Literal["抖音", "小红书", "微信视频号", "快手", "全平台通用"]

URL_EXTRACT_RE = re.compile(r"https?://[^\s<>\"'“”‘’）】\]]+", re.IGNORECASE)
TITLE_TAG_RE = re.compile(r"<title[^>]*>([\s\S]{1,300}?)</title>", re.IGNORECASE)
META_OG_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:title|og:description|description)["\'][^>]+content=["\']([^"\']{1,500})["\']',
    re.IGNORECASE,
)

ALLOWED_SOCIAL_SUFFIXES = (
    "douyin.com",
    "iesdouyin.com",
    "xiaohongshu.com",
    "xhslink.com",
    "xhslink.cn",
    "weixin.qq.com",
    "video.qq.com",
    "kuaishou.com",
    "gifshow.com",
)

SENSITIVE_URL_QUERY_KEYS = frozenset({"xsec_token", "xsec_source"})


def sanitize_spark_source_url(raw_url: str | None) -> str:
    """Enforce http(s):// scheme (blocking javascript:/data:) and strip personal XHS xsec_token params."""
    text = (raw_url or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("参考链接仅支持 http:// 或 https:// 网址")
    filtered_q = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in SENSITIVE_URL_QUERY_KEYS
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(filtered_q), ""))


def can_edit_spark(actor: dict, row) -> bool:
    if int(row["author_id"]) == int(actor["id"]):
        return True
    if actor["role"] not in ("admin", "editor"):
        return False
    actor_org = actor.get("org") or "总部"
    row_org = (row["author_org"] if "author_org" in row.keys() else None) or "总部"
    return actor_org == "总部" or actor_org == row_org

DEFAULT_TAG_PRESETS = {
    "platforms": ["全平台通用", "抖音", "小红书", "微信视频号", "快手"],
    "formats": ["短视频", "图文笔记", "口播干货", "实测对比", "情景剧"],
    "directions": ["客户痛点解答", "热点借势", "实用干货清单", "避坑指南", "情绪/故事共鸣", "产品/工具测评"],
    "hooks": ["3秒强反差钩子", "高CTR对比封面", "高收藏模板清单", "转发给家人裂变", "评论区争议互动"],
    "strengths": ["前3秒强反差钩子", "封面大字报高CTR", "干货清单可直接收藏", "大字慢速易读懂", "真实场景强代入", "节奏紧凑无废话"],
    "virals": ["踩中大众刚需痛点", "极强社群/好友转发欲", "情绪共鸣引发评论讨论", "借势当下热门话题", "信息差/反常识揭秘", "低门槛可模仿复刻"],
}

SPARK_PARSE_PROMPT = """你是资深新媒体内容主编，负责帮运营团队拆解一条公域热门作品。
输入包含来源平台、用户粘贴的分享口令/文案以及可选的网页公开标题摘要。

请严格遵守以下真实性原则：
1. 只能提取输入文本中明确出现的公开互动数字（如点赞、收藏、评论、转发）。**严禁编造或猜测**任何未在输入中出现的播放量、曝光量、封面点击率(CTR)或完播率！未出现的指标一律填空字符串 `""`。
2. 结合平台分发机制（抖音重前3秒与完播、小红书重首图CTR与收藏评论、视频号重社群转发与红心推荐、快手重双列封面与老铁评论），提炼具体、不空洞的：
   - `strengths`（内容优势，35~90字）
   - `viral_reason`（火爆原因，35~90字）
   - `takeaway`（团队可借鉴/复用的具体创作公式，25~70字）

仅输出严格 JSON 对象：
{
  "title": "提炼后的作品标题（10~40字）",
  "content_type": "视频",
  "metrics": {"m1": "", "m2": "", "m3": "", "m4": ""},
  "strengths": "...",
  "viral_reason": "...",
  "takeaway": "..."
}"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_sparks (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('work', 'idea')),
    title TEXT NOT NULL,
    platform TEXT NOT NULL,
    content_type TEXT NOT NULL DEFAULT '视频',
    format TEXT NOT NULL DEFAULT '短视频',
    source_url TEXT NOT NULL DEFAULT '',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    strengths TEXT NOT NULL DEFAULT '',
    viral_reason TEXT NOT NULL DEFAULT '',
    takeaway TEXT NOT NULL DEFAULT '',
    directions_json TEXT NOT NULL DEFAULT '[]',
    hooks_json TEXT NOT NULL DEFAULT '[]',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('待采用', '已排期拍摄', '已产出验证')) DEFAULT '待采用',
    linked_account_id INTEGER REFERENCES desk_publishing_accounts(id),
    linked_work_uid TEXT,
    linked_choice_id INTEGER REFERENCES desk_choices(id),
    author_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    author_org TEXT NOT NULL DEFAULT '总部',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_sparks_created ON desk_sparks(created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS desk_spark_votes (
    spark_id INTEGER NOT NULL REFERENCES desk_sparks(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    created_at REAL NOT NULL,
    PRIMARY KEY(spark_id, account_id)
);

CREATE TABLE IF NOT EXISTS desk_spark_comments (
    id INTEGER PRIMARY KEY,
    spark_id INTEGER NOT NULL REFERENCES desk_sparks(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    author_org TEXT NOT NULL DEFAULT '总部',
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_spark_comments_spark ON desk_spark_comments(spark_id, id ASC);

CREATE TABLE IF NOT EXISTS desk_spark_custom_tags (
    category TEXT NOT NULL CHECK(category IN ('formats', 'directions', 'hooks')),
    tag TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES desk_accounts(id),
    created_at REAL NOT NULL,
    PRIMARY KEY(category, tag)
);
"""


class SparkParseInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Literal["抖音", "小红书", "微信视频号", "快手"] = "抖音"
    url: str = Field(default="", max_length=2400)
    raw_text: str = Field(default="", max_length=4000)


class SparkItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: SparkKind
    title: str = Field(min_length=1, max_length=240)
    platform: SparkPlatform = "全平台通用"
    content_type: Literal["视频", "图文"] = "视频"
    format: str = Field(default="短视频", max_length=40)
    source_url: str = Field(default="", max_length=1200)
    metrics: dict[str, str] = Field(default_factory=dict)
    strengths: str = Field(default="", max_length=1500)
    viral_reason: str = Field(default="", max_length=1500)
    takeaway: str = Field(default="", max_length=1000)
    directions: list[str] = Field(default_factory=list, max_length=16)
    hooks: list[str] = Field(default_factory=list, max_length=16)
    description: str = Field(default="", max_length=3000)
    status: SparkStatus = "待采用"
    linked_account_id: PositiveID | None = None
    linked_work_uid: str | None = Field(default=None, max_length=160)

    @field_validator("source_url")
    @classmethod
    def _clean_source_url(cls, v: str) -> str:
        return sanitize_spark_source_url(v)


class SparkPatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str | None = Field(default=None, min_length=1, max_length=240)
    platform: SparkPlatform | None = None
    content_type: Literal["视频", "图文"] | None = None
    format: str | None = Field(default=None, max_length=40)
    source_url: str | None = Field(default=None, max_length=1200)
    metrics: dict[str, str] | None = None
    strengths: str | None = Field(default=None, max_length=1500)
    viral_reason: str | None = Field(default=None, max_length=1500)
    takeaway: str | None = Field(default=None, max_length=1000)
    directions: list[str] | None = Field(default=None, max_length=16)
    hooks: list[str] | None = Field(default=None, max_length=16)
    description: str | None = Field(default=None, max_length=3000)
    status: SparkStatus | None = None
    linked_account_id: PositiveID | None = None
    linked_work_uid: str | None = Field(default=None, max_length=160)

    @field_validator("source_url")
    @classmethod
    def _clean_patch_source_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return sanitize_spark_source_url(v)


class SparkCommentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    body: str = Field(min_length=1, max_length=1000)


class SparkCustomTagInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category: Literal["formats", "directions", "hooks"]
    tag: str = Field(min_length=1, max_length=32)


class SparkHandoffInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publishing_account_id: PositiveID
    content_type: Literal["image_text", "video_monologue", "video_interview"] = "video_monologue"
    kind: Literal["monologue", "series"] = "monologue"


def ensure_spark_studio_schema(desk: EditorialDesk) -> None:
    ensure_matrix_dashboard_schema(desk)
    with desk.write() as db:
        db.executescript(SCHEMA)


def _is_allowed_social_host(hostname: str) -> bool:
    host = hostname.lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_SOCIAL_SUFFIXES)


def _verify_safe_social_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError("仅支持 https 协议作品链接")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("链接格式不合法")
    if parsed.port not in (None, 443):
        raise ValueError("仅支持标准 443 端口")
    host = (parsed.hostname or "").strip()
    if not host or not _is_allowed_social_host(host):
        raise ValueError("仅支持抖音、小红书、微信视频号或快手官方分享链接")
    # Resolve all IPs and reject non-global addresses (SSRF / DNS-rebinding defense)
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError("域名无法解析")
    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not ip_obj.is_global:
            raise ValueError("目标地址不在公网安全范围内")
    return url


class _SafeSocialRedirectHandler(HTTPRedirectHandler):
    def __init__(self) -> None:
        super().__init__()
        self.hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > 3:
            raise ValueError("重定向次数过多")
        _verify_safe_social_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_safe_public_page_snippets(url: str) -> list[str]:
    """Bounded, SSRF-safe best-effort fetch of public <title>/og:title without bypassing anti-bot gates."""
    try:
        safe_url = _verify_safe_social_url(url)
        opener = build_opener(ProxyHandler({}), _SafeSocialRedirectHandler())
        req = UrlRequest(
            safe_url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; EaselEditorialPreview/1.0)",
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            },
        )
        with opener.open(req, timeout=3.5) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype and "application/xhtml" not in ctype:
                return []
            raw = resp.read(196608).decode("utf-8", errors="replace")
    except Exception:
        return []

    snippets: list[str] = []
    m_title = TITLE_TAG_RE.search(raw)
    if m_title:
        t = html.unescape(re.sub(r"\s+", " ", m_title.group(1))).strip()
        if t and not any(b in t for b in ("验证码", "安全验证", "请登录", "访问受限", "抖音-记录美好生活")):
            snippets.append(t)
    for m_og in META_OG_RE.finditer(raw):
        val = html.unescape(re.sub(r"\s+", " ", m_og.group(1))).strip()
        if val and val not in snippets and not any(b in val for b in ("验证码", "安全验证")):
            snippets.append(val)
        if len(snippets) >= 3:
            break
    return snippets


def detect_platform_from_text(text: str, default_plat: str) -> str:
    low = text.lower()
    if "xiaohongshu" in low or "xhslink" in low or "小红书" in text:
        return "小红书"
    if "channels.weixin" in low or "weixin.qq.com" in low or "视频号" in text:
        return "微信视频号"
    if "kuaishou" in low or "gifshow" in low or "快手" in text:
        return "快手"
    if "douyin" in low or "iesdouyin" in low or "抖音" in text:
        return "抖音"
    return default_plat


def format_own_work_metrics(work: dict) -> dict[str, str]:
    def fn(v: int | float | None) -> str:
        if v is None:
            return ""
        n = float(v)
        return f"{n / 10000:.1f}w" if n >= 10000 else str(int(round(n)))

    plat = work["platform"]
    if plat == "xiaohongshu":
        return {
            "m1": fn(work.get("views")),
            "m2": fn(int(work.get("likes") or 0) + int(work.get("collects") or 0)),
            "m3": f"{work['ctr_pct']:.1f}%" if work.get("ctr_pct") is not None else "",
            "m4": fn(int(work.get("comments") or 0) + int(work.get("shares") or 0)),
        }
    if plat == "wechat_channels":
        return {
            "m1": fn(work.get("views")),
            "m2": fn(work.get("shares")),
            "m3": fn(work.get("recommends")),
            "m4": fn(work.get("comments")),
        }
    if plat == "kuaishou":
        ctr_s = f"CTR {work['ctr_pct']:.1f}%" if work.get("ctr_pct") is not None else ""
        comp_s = f"完播 {work['completion_rate_pct']:.1f}%" if work.get("completion_rate_pct") is not None else ""
        return {
            "m1": fn(work.get("views")),
            "m2": fn(work.get("likes")),
            "m3": " / ".join(x for x in (ctr_s, comp_s) if x),
            "m4": fn(int(work.get("comments") or 0) + int(work.get("collects") or 0)),
        }
    # Douyin
    s5 = f"5s {work['five_sec_rate_pct']:.1f}%" if work.get("five_sec_rate_pct") is not None else ""
    sc = f"完播 {work['completion_rate_pct']:.1f}%" if work.get("completion_rate_pct") is not None else ""
    return {
        "m1": fn(work.get("views")),
        "m2": fn(work.get("likes")),
        "m3": " / ".join(x for x in (s5, sc) if x),
        "m4": fn(int(work.get("comments") or 0) + int(work.get("shares") or 0)),
    }


def spark_studio_router(desk: EditorialDesk, account_dep) -> APIRouter:
    router = APIRouter(prefix="/sparks")
    ensure_spark_studio_schema(desk)

    def validate_and_record_work_link(
        db,
        actor: dict,
        spark_id: int | None,
        linked_account_id: int | None,
        linked_work_uid: str | None,
        linked_choice_id: int | None = None,
    ) -> None:
        if not linked_account_id or not linked_work_uid:
            return
        acc_row = db.execute(
            "SELECT * FROM desk_publishing_accounts WHERE id = ?",
            (linked_account_id,),
        ).fetchone()
        if not acc_row:
            raise DeskError("关联的发布账号不存在", 404)
        acc = dict(acc_row)
        if not can_write_publishing_account(actor, acc):
            raise DeskError("无权关联该发布账号名下的作品", 403)

        if linked_work_uid.startswith("xhs:"):
            nid = linked_work_uid[4:]
            nrow = db.execute(
                "SELECT owner_only FROM desk_xhs_notes WHERE account_id = ? AND note_id = ?",
                (linked_account_id, nid),
            ).fetchone()
            if not nrow:
                raise DeskError("找不到指定的小红书已同步笔记", 404)
            if int(nrow["owner_only"]) == 1:
                raise DeskError("私密笔记不可关联至团队共享火种卡片", 403)
        elif linked_work_uid.startswith(("dy:", "wx:", "ks:")):
            table = {"dy": "desk_douyin_notes", "wx": "desk_channels_notes", "ks": "desk_kuaishou_notes"}[linked_work_uid[:2]]
            nrow = db.execute(
                f"SELECT owner_only FROM {table} WHERE account_id=? AND note_id=?",
                (linked_account_id, linked_work_uid[3:]),
            ).fetchone()
            if not nrow:
                raise DeskError("找不到指定的已同步作品", 404)
            if nrow["owner_only"]:
                raise DeskError("私密作品不可关联至团队共享火种卡片", 403)
        elif linked_work_uid.startswith("imp:"):
            ckey = linked_work_uid[4:]
            irow = db.execute(
                "SELECT 1 FROM desk_platform_contents WHERE publishing_account_id = ? AND content_key = ?",
                (linked_account_id, ckey),
            ).fetchone()
            if not irow:
                raise DeskError("找不到指定的已导入作品记录", 404)
        else:
            raise DeskError("作品标识格式无效", 422)

        if spark_id is not None:
            db.execute("""
                INSERT INTO desk_work_attributions(publishing_account_id, work_uid, choice_id, spark_id, linked_by, linked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(publishing_account_id, work_uid) DO UPDATE SET
                    choice_id = COALESCE(excluded.choice_id, desk_work_attributions.choice_id),
                    spark_id = excluded.spark_id,
                    linked_by = excluded.linked_by,
                    linked_at = excluded.linked_at
            """, (linked_account_id, linked_work_uid, linked_choice_id, spark_id, actor["id"], time.time()))

    def load_tag_options(db, org_scope: str | None = None) -> dict[str, list[str]]:
        opts = {k: list(v) for k, v in DEFAULT_TAG_PRESETS.items()}
        for r in db.execute(
            """
            SELECT t.category, t.tag
            FROM desk_spark_custom_tags t
            LEFT JOIN desk_accounts a ON a.id = t.created_by
            WHERE (? IS NULL OR COALESCE(NULLIF(a.org, ''), '总部') = ?)
            ORDER BY t.created_at ASC
            """,
            (org_scope, org_scope),
        ).fetchall():
            cat = r["category"]
            if cat in opts and r["tag"] not in opts[cat]:
                opts[cat].append(r["tag"])
        return opts

    @router.get("")
    def list_sparks(
        kind: Literal["all", "work", "idea"] = "all",
        platform: str = "all",
        status: str = "all",
        q: str = "",
        actor: dict = Depends(account_dep),
    ):
        query = q.strip().lower()
        org_scope = effective_org_scope(actor)
        with desk.archive.connect() as db:
            rows = [dict(r) for r in db.execute("""
                SELECT s.*, a.display_name AS author_name,
                       (SELECT COUNT(*) FROM desk_spark_votes v WHERE v.spark_id = s.id) AS votes,
                       EXISTS(SELECT 1 FROM desk_spark_votes v2 WHERE v2.spark_id = s.id AND v2.account_id = ?) AS voted
                FROM desk_sparks s
                JOIN desk_accounts a ON a.id = s.author_id
                WHERE (? IS NULL OR COALESCE(NULLIF(s.author_org, ''), '总部') = ?)
                ORDER BY s.created_at DESC, s.id DESC
                LIMIT 300
            """, (actor["id"], org_scope, org_scope)).fetchall()]

            visible_spark_ids = {int(r["id"]) for r in rows}
            comments_by_spark: dict[int, list[dict]] = {}
            for cr in db.execute("""
                SELECT c.*, a.display_name AS author_name
                FROM desk_spark_comments c
                JOIN desk_accounts a ON a.id = c.author_id
                ORDER BY c.id ASC
            """).fetchall():
                sid = int(cr["spark_id"])
                if sid not in visible_spark_ids:
                    continue
                comments_by_spark.setdefault(sid, []).append({
                    "id": cr["id"],
                    "author": cr["author_name"],
                    "author_org": cr["author_org"] or "总部",
                    "body": cr["body"],
                    "created_at": iso(cr["created_at"]),
                })

            # Visible works lookup (respecting actor org & owner_only=0 for shared cards)
            _, vis_accounts, vis_works = load_visible_matrix_data(db, actor)
            vis_work_map = {
                (int(w["account_id"]), w["work_uid"]): w
                for w in vis_works
                if not w.get("owner_only")
            }
            tag_options = load_tag_options(db, org_scope)

        counts = {"all": len(rows), "work": 0, "idea": 0}
        for r in rows:
            counts[r["kind"]] = counts.get(r["kind"], 0) + 1

        items_out: list[dict] = []
        for r in rows:
            if kind != "all" and r["kind"] != kind:
                continue
            if platform != "all" and r["platform"] != platform:
                continue
            if status != "all" and r["status"] != status:
                continue

            directions = json.loads(r["directions_json"] or "[]")
            hooks = json.loads(r["hooks_json"] or "[]")
            metrics = json.loads(r["metrics_json"] or "{}")

            if query:
                blob = " ".join([
                    r["title"], r["platform"], r["strengths"], r["viral_reason"],
                    r["takeaway"], r["description"], r["format"],
                    " ".join(directions), " ".join(hooks),
                ]).lower()
                if query not in blob:
                    continue

            linked_summary = None
            if r["linked_account_id"] and r["linked_work_uid"]:
                lw = vis_work_map.get((int(r["linked_account_id"]), r["linked_work_uid"]))
                if lw:
                    linked_summary = {
                        "account_id": lw["account_id"],
                        "account_name": lw["account_name"],
                        "work_uid": lw["work_uid"],
                        "title": lw["title"],
                        "views": lw["views"],
                        "interactions": lw["interactions"],
                        "followers_gained": lw["followers_gained"],
                    }

            editable = can_edit_spark(actor, r)
            sid = int(r["id"])
            try:
                safe_src_url = sanitize_spark_source_url(r["source_url"])
            except ValueError:
                safe_src_url = ""
            items_out.append({
                "id": sid,
                "kind": r["kind"],
                "title": r["title"],
                "platform": r["platform"],
                "content_type": r["content_type"],
                "format": r["format"],
                "source_url": safe_src_url,
                "metrics": metrics,
                "strengths": r["strengths"],
                "viral_reason": r["viral_reason"],
                "takeaway": r["takeaway"],
                "directions": directions,
                "hooks": hooks,
                "description": r["description"],
                "status": r["status"],
                "linked_account_id": r["linked_account_id"] if linked_summary else None,
                "linked_work_uid": r["linked_work_uid"] if linked_summary else None,
                "linked_choice_id": r["linked_choice_id"],
                "linked_work": linked_summary,
                "author": r["author_name"],
                "author_org": r["author_org"] or "总部",
                "created_at": iso(r["created_at"]),
                "updated_at": iso(r["updated_at"]),
                "votes": int(r["votes"]),
                "voted": bool(r["voted"]),
                "can_edit": editable,
                "comments": comments_by_spark.get(sid, []),
            })

        writable_acc_ids = {int(a["id"]) for a in vis_accounts if a["can_write"]}
        # Candidate accounts & public writable works for attribution picker
        candidate_works = [
            {
                "account_id": w["account_id"],
                "account_name": w["account_name"],
                "platform_label": w["platform_label"],
                "work_uid": w["work_uid"],
                "title": w["title"],
                "views": w["views"],
                "published_at": w["date_str"],
            }
            for w in sorted(vis_works, key=lambda x: x["published_at"], reverse=True)
            if not w.get("owner_only") and int(w["account_id"]) in writable_acc_ids
        ][:200]

        return {
            "counts": counts,
            "tag_options": tag_options,
            "items": items_out,
            "candidate_accounts": [
                {"id": a["id"], "name": a["name"], "platform": a["platform"], "platform_label": a["platform_label"], "org": a["org"]}
                for a in vis_accounts if a["can_write"]
            ],
            "candidate_works": candidate_works,
        }

    @router.post("/parse")
    def parse_work_for_spark(body: SparkParseInput, actor: dict = Depends(account_dep)):
        combined_input = f"{body.url}\n{body.raw_text}".strip()
        if not combined_input:
            raise DeskError("请粘贴作品分享链接、口令或标题文案后再点击解析", 400)

        urls = [m.group(0).rstrip(").,;!?，。；！") for m in URL_EXTRACT_RE.finditer(combined_input)]
        raw_extracted_url = urls[0] if urls else ""
        try:
            extracted_url = sanitize_spark_source_url(raw_extracted_url)
        except ValueError:
            extracted_url = ""
        detected_plat = detect_platform_from_text(combined_input, body.platform)

        # 1. Check if URL or ID matches our own PUBLIC visible synced works in SQLite (never leak owner_only=1!)
        own_match = None
        if extracted_url:
            with desk.archive.connect() as db:
                _, _, vis_works = load_visible_matrix_data(db, actor)
            clean_u = extracted_url.split("?", 1)[0].rstrip("/")
            for w in vis_works:
                if w.get("owner_only"):
                    continue
                w_url = (w.get("public_url") or "").split("?", 1)[0].rstrip("/")
                if (w_url and w_url == clean_u) or (len(w["content_id"]) >= 16 and w["content_id"] in clean_u):
                    own_match = w
                    break

        if own_match:
            detected_plat = own_match["platform_label"]
            base_metrics = format_own_work_metrics(own_match)
            base_title = own_match["title"]
            base_ctype = "视频" if own_match["content_type"] == "video" else "图文"
            snippets = [f"自有已同步作品《{base_title}》，播放/观看 {own_match['views']}，互动 {own_match['interactions']}，涨粉 {own_match['followers_gained']}"]
        else:
            base_metrics = {"m1": "", "m2": "", "m3": "", "m4": ""}
            base_title = ""
            base_ctype = "图文" if detected_plat == "小红书" else "视频"
            snippets = fetch_safe_public_page_snippets(extracted_url) if extracted_url else []

        # Strip raw URL from share text to inspect remaining human copy
        copy_without_url = URL_EXTRACT_RE.sub("", combined_input).strip()
        evidence_text = "\n".join(x for x in [copy_without_url, *snippets] if x).strip()

        if not evidence_text and not own_match:
            return {
                "parse_status": "manual_input_required",
                "platform": detected_plat,
                "source_url": extracted_url,
                "title": "",
                "content_type": base_ctype,
                "metrics": base_metrics,
                "strengths": "",
                "viral_reason": "",
                "takeaway": "",
                "notice": "该平台公域链接受访问保护未返回公开标题；请直接把分享口令里的标题或文案一并粘贴进来，AI 即可自动提炼优势与爆因（外部他人账号的后台 CTR/完播率不自动伪造）。",
            }

        if llm_config():
            try:
                parsed_ai, used_model = call_llm_json(
                    SPARK_PARSE_PROMPT,
                    {
                        "platform": detected_plat,
                        "input_copy_and_meta": evidence_text[:2000],
                    },
                    max_tokens=1400,
                    timeout=28,
                    purpose="spark_parse",
                )
                ai_metrics = parsed_ai.get("metrics") if isinstance(parsed_ai.get("metrics"), dict) else {}
                merged_metrics = {
                    k: (base_metrics.get(k) or str(ai_metrics.get(k) or "").strip()[:32])
                    for k in ("m1", "m2", "m3", "m4")
                }
                ai_ctype = "图文" if parsed_ai.get("content_type") == "图文" else "视频"
                return {
                    "parse_status": "own_synced" if own_match else "ai_extracted",
                    "model": used_model,
                    "platform": detected_plat,
                    "source_url": extracted_url,
                    "title": (base_title or str(parsed_ai.get("title") or "").strip() or copy_without_url[:60])[:240],
                    "content_type": base_ctype if own_match else ai_ctype,
                    "metrics": merged_metrics,
                    "strengths": str(parsed_ai.get("strengths") or "").strip()[:1000],
                    "viral_reason": str(parsed_ai.get("viral_reason") or "").strip()[:1000],
                    "takeaway": str(parsed_ai.get("takeaway") or "").strip()[:800],
                    "notice": (
                        "已匹配团队自有同步作品并带出真实后台指标，AI 已生成拆解初稿。"
                        if own_match else
                        f"已由 {used_model} 根据公开分享内容生成拆解初稿（他人后台私密 CTR/完播率留空供选填估算）。"
                    ),
                }
            except LLMError as err:
                LOGGER.warning("Spark AI parse fallback on LLMError: %s", err)

        fallback_title = (base_title or (snippets[0] if snippets else copy_without_url.splitlines()[0]))[:120]
        return {
            "parse_status": "own_synced" if own_match else "basic_extracted",
            "model": None,
            "platform": detected_plat,
            "source_url": extracted_url,
            "title": fallback_title,
            "content_type": base_ctype,
            "metrics": base_metrics,
            "strengths": "",
            "viral_reason": "",
            "takeaway": "",
            "notice": "已提取基础标题信息，请点选下方标签或补充优势与火爆原因。",
        }

    @router.post("", status_code=201)
    def create_spark(body: SparkItemInput, actor: dict = Depends(account_dep)):
        now = time.time()
        clean_metrics = {k: str(v).strip()[:40] for k, v in body.metrics.items() if k in ("m1", "m2", "m3", "m4")}
        clean_dirs = list(dict.fromkeys(d.strip()[:32] for d in body.directions if d.strip()))
        clean_hooks = list(dict.fromkeys(h.strip()[:32] for h in body.hooks if h.strip()))

        with desk.write() as db:
            validate_and_record_work_link(db, actor, None, body.linked_account_id, body.linked_work_uid)
            cur = db.execute("""
                INSERT INTO desk_sparks(
                    kind, title, platform, content_type, format, source_url, metrics_json,
                    strengths, viral_reason, takeaway, directions_json, hooks_json, description,
                    status, linked_account_id, linked_work_uid, author_id, author_org, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                body.kind,
                body.title,
                body.platform,
                body.content_type,
                body.format,
                body.source_url,
                json.dumps(clean_metrics, ensure_ascii=False),
                body.strengths,
                body.viral_reason,
                body.takeaway,
                json.dumps(clean_dirs, ensure_ascii=False),
                json.dumps(clean_hooks, ensure_ascii=False),
                body.description,
                body.status,
                body.linked_account_id,
                body.linked_work_uid,
                actor["id"],
                actor.get("org") or "总部",
                now,
                now,
            ))
            spark_id = int(cur.lastrowid)
            db.execute(
                "INSERT OR IGNORE INTO desk_spark_votes(spark_id, account_id, created_at) VALUES (?, ?, ?)",
                (spark_id, actor["id"], now),
            )
            if body.linked_account_id and body.linked_work_uid:
                validate_and_record_work_link(db, actor, spark_id, body.linked_account_id, body.linked_work_uid)
            desk.activity(db, actor["id"], f"spark_create_{body.kind}", spark_id)
        return {"id": spark_id, "status": body.status}

    @router.put("/{spark_id}")
    def update_spark(spark_id: PositiveID, body: SparkPatchInput, actor: dict = Depends(account_dep)):
        now = time.time()
        fields_set = body.model_fields_set

        with desk.write() as db:
            existing = db.execute("SELECT * FROM desk_sparks WHERE id = ?", (spark_id,)).fetchone()
            if not existing:
                raise DeskError("找不到这条火种记录", 404)
            if not can_edit_spark(actor, existing):
                raise DeskError("仅创建人或本机构运营管理员可编辑火种内容", 403)

            next_title = body.title if "title" in fields_set and body.title is not None else existing["title"]
            next_plat = body.platform if "platform" in fields_set and body.platform is not None else existing["platform"]
            next_ctype = body.content_type if "content_type" in fields_set and body.content_type is not None else existing["content_type"]
            next_fmt = body.format if "format" in fields_set and body.format is not None else existing["format"]
            next_url = body.source_url if "source_url" in fields_set and body.source_url is not None else existing["source_url"]
            next_str = body.strengths if "strengths" in fields_set and body.strengths is not None else existing["strengths"]
            next_vir = body.viral_reason if "viral_reason" in fields_set and body.viral_reason is not None else existing["viral_reason"]
            next_take = body.takeaway if "takeaway" in fields_set and body.takeaway is not None else existing["takeaway"]
            next_desc = body.description if "description" in fields_set and body.description is not None else existing["description"]
            next_status = body.status if "status" in fields_set and body.status is not None else existing["status"]

            if "metrics" in fields_set and body.metrics is not None:
                clean_metrics = {k: str(v).strip()[:40] for k, v in body.metrics.items() if k in ("m1", "m2", "m3", "m4")}
                next_metrics_json = json.dumps(clean_metrics, ensure_ascii=False)
            else:
                next_metrics_json = existing["metrics_json"]

            if "directions" in fields_set and body.directions is not None:
                clean_dirs = list(dict.fromkeys(d.strip()[:32] for d in body.directions if d.strip()))
                next_dirs_json = json.dumps(clean_dirs, ensure_ascii=False)
            else:
                next_dirs_json = existing["directions_json"]

            if "hooks" in fields_set and body.hooks is not None:
                clean_hooks = list(dict.fromkeys(h.strip()[:32] for h in body.hooks if h.strip()))
                next_hooks_json = json.dumps(clean_hooks, ensure_ascii=False)
            else:
                next_hooks_json = existing["hooks_json"]

            next_link_acc = body.linked_account_id if "linked_account_id" in fields_set else existing["linked_account_id"]
            next_link_uid = body.linked_work_uid if "linked_work_uid" in fields_set else existing["linked_work_uid"]

            if "linked_account_id" in fields_set or "linked_work_uid" in fields_set:
                db.execute("UPDATE desk_work_attributions SET spark_id = NULL WHERE spark_id = ?", (spark_id,))
                validate_and_record_work_link(
                    db, actor, spark_id, next_link_acc, next_link_uid, existing["linked_choice_id"],
                )

            db.execute("""
                UPDATE desk_sparks SET
                    title = ?, platform = ?, content_type = ?, format = ?, source_url = ?,
                    metrics_json = ?, strengths = ?, viral_reason = ?, takeaway = ?,
                    directions_json = ?, hooks_json = ?, description = ?, status = ?,
                    linked_account_id = ?, linked_work_uid = ?, updated_at = ?
                WHERE id = ?
            """, (
                next_title,
                next_plat,
                next_ctype,
                next_fmt,
                next_url,
                next_metrics_json,
                next_str,
                next_vir,
                next_take,
                next_dirs_json,
                next_hooks_json,
                next_desc,
                next_status,
                next_link_acc,
                next_link_uid,
                now,
                spark_id,
            ))
            desk.activity(db, actor["id"], "spark_update", spark_id)
        return {"id": spark_id, "status": next_status}

    @router.delete("/{spark_id}")
    def delete_spark(spark_id: PositiveID, actor: dict = Depends(account_dep)):
        with desk.write() as db:
            existing = db.execute("SELECT author_id, author_org FROM desk_sparks WHERE id = ?", (spark_id,)).fetchone()
            if not existing:
                raise DeskError("找不到这条火种记录", 404)
            if not can_edit_spark(actor, existing):
                raise DeskError("仅创建人或本机构运营管理员可删除火种记录", 403)
            db.execute("UPDATE desk_work_attributions SET spark_id = NULL WHERE spark_id = ?", (spark_id,))
            db.execute("DELETE FROM desk_sparks WHERE id = ?", (spark_id,))
            desk.activity(db, actor["id"], "spark_delete", spark_id)
        return {"deleted": spark_id}

    def _require_visible_spark(db, spark_id: int, actor: dict):
        spark = db.execute("SELECT * FROM desk_sparks WHERE id = ?", (spark_id,)).fetchone()
        if not spark:
            raise DeskError("找不到这条火种记录", 404)
        actor_org = actor.get("org") or "总部"
        spark_org = (spark["author_org"] if "author_org" in spark.keys() else None) or "总部"
        if actor_org != "总部" and spark_org != actor_org and int(spark["author_id"]) != int(actor["id"]):
            raise DeskError("找不到这条火种记录", 404)
        return spark

    @router.post("/{spark_id}/vote")
    def toggle_vote(spark_id: PositiveID, actor: dict = Depends(account_dep)):
        now = time.time()
        with desk.write() as db:
            _require_visible_spark(db, spark_id, actor)
            exists = db.execute(
                "SELECT 1 FROM desk_spark_votes WHERE spark_id = ? AND account_id = ?",
                (spark_id, actor["id"]),
            ).fetchone()
            if exists:
                db.execute(
                    "DELETE FROM desk_spark_votes WHERE spark_id = ? AND account_id = ?",
                    (spark_id, actor["id"]),
                )
                voted = False
            else:
                db.execute(
                    "INSERT INTO desk_spark_votes(spark_id, account_id, created_at) VALUES (?, ?, ?)",
                    (spark_id, actor["id"], now),
                )
                voted = True
            cnt = int(db.execute("SELECT COUNT(*) FROM desk_spark_votes WHERE spark_id = ?", (spark_id,)).fetchone()[0])
        return {"spark_id": spark_id, "voted": voted, "votes": cnt}

    @router.post("/{spark_id}/comments", status_code=201)
    def add_comment(spark_id: PositiveID, body: SparkCommentInput, actor: dict = Depends(account_dep)):
        now = time.time()
        with desk.write() as db:
            _require_visible_spark(db, spark_id, actor)
            cur = db.execute("""
                INSERT INTO desk_spark_comments(spark_id, author_id, author_org, body, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (spark_id, actor["id"], actor.get("org") or "总部", body.body, now))
            cid = int(cur.lastrowid)
            desk.activity(db, actor["id"], "spark_comment", spark_id)
        return {
            "id": cid,
            "author": actor["display_name"],
            "author_org": actor.get("org") or "总部",
            "body": body.body,
            "created_at": iso(now),
        }

    @router.post("/tags", status_code=201)
    def add_custom_tag(body: SparkCustomTagInput, actor: dict = Depends(account_dep)):
        org_scope = effective_org_scope(actor)
        with desk.write() as db:
            db.execute("""
                INSERT OR IGNORE INTO desk_spark_custom_tags(category, tag, created_by, created_at)
                VALUES (?, ?, ?, ?)
            """, (body.category, body.tag, actor["id"], time.time()))
            opts = load_tag_options(db, org_scope)
        return {"category": body.category, "tag": body.tag, "tag_options": opts}

    @router.post("/{spark_id}/handoff")
    def handoff_spark_to_draft(
        spark_id: PositiveID,
        body: SparkHandoffInput,
        actor: dict = Depends(account_dep),
    ):
        """High-4 safe handoff into desk_choices + desk_choice_claims + desk_drafts with valid evidence."""
        with desk.write() as db:
            spark = _require_visible_spark(db, spark_id, actor)
            acc_row = db.execute(
                "SELECT * FROM desk_publishing_accounts WHERE id = ? AND active = 1",
                (body.publishing_account_id,),
            ).fetchone()
            if not acc_row:
                raise DeskError("找不到目标在用发布账号", 404)
            acc = dict(acc_row)
            if not can_write_publishing_account(actor, acc):
                raise DeskError("无权为该发布账号认领建稿", 403)

            acc_track = infer_account_track(acc["positioning"], acc.get("audience_ids"))
            summary_parts = [
                spark["takeaway"],
                spark["strengths"],
                spark["viral_reason"],
                spark["description"],
            ]
            reason_text = "；".join(p.strip() for p in summary_parts if (p or "").strip())[:400] or spark["title"]
            direction, category = normalize_direction_and_category(
                acc_track, None, None, spark["title"], reason_text, spark["title"],
            )
            plat_code = PLATFORM_BY_LABEL.get(spark["platform"], acc["platform"])
            evidence = []
            if spark["source_url"] and spark["source_url"].startswith(("http://", "https://")):
                evidence.append({
                    "platform": plat_code,
                    "label": f"火种工坊·{PLATFORM_LABELS.get(plat_code, spark['platform'])}",
                    "rank": 1,
                    "title": spark["title"],
                    "url": spark["source_url"],
                })

            option_id = f"spark:{spark_id}:{acc['id']}"
            option = {
                "option_id": option_id,
                "topic_id": 0,
                "spark_id": spark_id,
                "track": acc_track,
                "topic_title": spark["title"],
                "direction": direction,
                "category": category,
                "angle": spark["title"][:120],
                "question": reason_text,
                "reason": reason_text,
                "audience": {"ai": "关注 AI 的观众", "insurance": "正在办理健康险相关事项的家属", "health": "关注健康的读者"}[acc_track],
                "format": spark["format"] or "图文或口播",
                "evidence": evidence,
                "origin": "spark",
            }
            now = time.time()
            owner_id = int(acc["owner_id"])
            choice = db.execute("""
                INSERT INTO desk_choices(account_id, topic_id, track, direction, option_id, topic_title, angle, details,
                                         run_id, result_index, selected_at, active)
                VALUES (?, 0, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, 1)
                ON CONFLICT(account_id, option_id) DO UPDATE SET
                    active = 1,
                    track = excluded.track,
                    direction = excluded.direction,
                    angle = excluded.angle,
                    details = excluded.details
                RETURNING id
            """, (
                owner_id,
                acc_track,
                direction,
                option_id,
                option["topic_title"],
                option["angle"],
                json.dumps(option, ensure_ascii=False),
                now,
            )).fetchone()
            choice_id = int(choice["id"])

            db.execute("""
                INSERT INTO desk_choice_claims(choice_id, publishing_account_id, content_type, claimed_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(choice_id) DO UPDATE SET
                    publishing_account_id = excluded.publishing_account_id,
                    content_type = excluded.content_type,
                    updated_at = excluded.updated_at
            """, (choice_id, acc["id"], body.content_type, now, now))

            references = desk.cases(db, acc_track, direction, org=actor.get("org"))

        draft_body = template_draft(option, body.kind, references)

        with desk.write() as db:
            now = time.time()
            inserted = db.execute("""
                INSERT INTO desk_drafts(choice_id, kind, body, generator, case_ids, generated_at, updated_at, updated_by)
                VALUES (?, ?, ?, 'template-v1', ?, ?, ?, ?)
                ON CONFLICT(choice_id, kind) DO NOTHING
                RETURNING id
            """, (choice_id, body.kind, draft_body, json.dumps([r["id"] for r in references]), now, now, actor["id"])).fetchone()
            if inserted:
                draft_id = int(inserted["id"])
                desk.activity(db, actor["id"], "generate", draft_id)
            else:
                draft_id = int(db.execute(
                    "SELECT id FROM desk_drafts WHERE choice_id = ? AND kind = ?",
                    (choice_id, body.kind),
                ).fetchone()["id"])

            next_status = "已产出验证" if spark["status"] == "已产出验证" else "已排期拍摄"
            db.execute("""
                UPDATE desk_sparks
                SET status = ?, linked_account_id = COALESCE(linked_account_id, ?), linked_choice_id = ?, updated_at = ?
                WHERE id = ?
            """, (next_status, acc["id"], choice_id, now, spark_id))
            desk.activity(db, actor["id"], "spark_handoff", spark_id)

        return {"spark_id": spark_id, "choice_id": choice_id, "draft_id": draft_id, "track": acc_track, "status": next_status}

    return router
