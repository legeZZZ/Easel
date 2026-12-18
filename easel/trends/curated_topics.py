"""Curated Topic Library (精选话题库) & Super-Admin Official Platform Topics (平台官方扶持话题).

Design contracts:
1. Midday-huddle 1-click curation (`POST /api/v1/desk/curated-topics/toggle`): zero modal/form friction,
   cluster member-ID intersection (`member_topic_ids_json`) prevents Primary-ID Drift duplicates across hours,
   and natural `selected_at DESC` ordering keeps newly picked items on top without artificial TTL complexity.
2. Super-admin official platform topics (`POST/PUT/DELETE /api/v1/desk/official-topics`): strictly `is_super_admin`
   write-gated, auto-expiring by `Asia/Shanghai` date (`expires_on`), and safely matched only against non-`C/X`
   clusters so tone-deaf hard-pivots or tragedies can never be boosted back onto the board.
3. Multi-org isolation: HQ (`总部`) curates company-wide picks; branch admins (`org != '总部'`) see HQ picks +
   their own branch picks, can only mutate their own branch picks, and see org-scoped post adoption counts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import threading
import time
from typing import Annotated, Any, Callable, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .agent_studio_research import clean_env_labels
from .archive import iso
from .desk import DeskError, EditorialDesk
from .orgs import PLATFORM_LABELS, effective_org_scope, is_hq_actor

SHANGHAI = timezone(timedelta(hours=8))
PositiveId = Annotated[int, Field(gt=0, le=9223372036854775807)]
OfficialPlatform = Literal["xiaohongshu", "douyin", "wechat_channels", "kuaishou", "all"]
CuratedKind = Literal["event", "evergreen"]

OFFICIAL_PLATFORM_LABELS: dict[str, str] = {
    **PLATFORM_LABELS,
    "all": "全平台通用",
}

_OFFICIAL_SUFFIX_RE = re.compile(r"(?:挑战赛|挑战|活动|话题|打卡|计划|行动|指南|季|节)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TOKEN_SPLIT_RE = re.compile(r"[\s,，、/|；;#+]+")

# Never allow overly broad 2-char words stripped from suffixes to match every unrelated topic on the board
GENERIC_OFFICIAL_STOP_TERMS = frozenset({
    "健康", "生活", "日常", "科普", "分享", "打卡", "挑战", "活动", "话题",
    "笔记", "创作", "视频", "热门", "小红书", "抖音", "视频号", "快手", "官方",
})

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_curated_topics (
    id INTEGER PRIMARY KEY,
    org TEXT NOT NULL DEFAULT '总部',
    topic_id INTEGER,
    member_topic_ids_json TEXT NOT NULL DEFAULT '[]',
    title TEXT NOT NULL,
    content_kind TEXT NOT NULL DEFAULT 'event' CHECK(content_kind IN ('event', 'evergreen')),
    dynamic_tag TEXT NOT NULL DEFAULT '热点精选',
    what_happened TEXT NOT NULL DEFAULT '',
    public_focus TEXT NOT NULL DEFAULT '',
    selected_angles_json TEXT NOT NULL DEFAULT '[]',
    platform_summary TEXT NOT NULL DEFAULT '',
    heat_snapshot REAL NOT NULL DEFAULT 0,
    selected_by INTEGER NOT NULL REFERENCES desk_accounts(id),
    selected_by_name TEXT NOT NULL DEFAULT '',
    selected_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1))
);
CREATE INDEX IF NOT EXISTS desk_curated_topics_active_time
    ON desk_curated_topics(active, org, selected_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS desk_curated_topics_tid
    ON desk_curated_topics(topic_id);

CREATE TABLE IF NOT EXISTS desk_official_platform_topics (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL CHECK(platform IN ('xiaohongshu', 'douyin', 'wechat_channels', 'kuaishou', 'all')),
    tag_name TEXT NOT NULL,
    keywords_json TEXT NOT NULL DEFAULT '[]',
    boost_note TEXT NOT NULL DEFAULT '',
    expires_on TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
    created_by INTEGER NOT NULL REFERENCES desk_accounts(id),
    created_by_name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(platform, tag_name)
);
CREATE INDEX IF NOT EXISTS desk_official_topics_active
    ON desk_official_platform_topics(active, platform, updated_at DESC);
"""

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_INITIALIZED_PATHS: set[str] = set()


def shanghai_today_str(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=SHANGHAI)
    return dt.strftime("%Y-%m-%d")


def ensure_curated_topics_schema(desk: EditorialDesk) -> None:
    db_key = str(desk.archive.path.resolve())
    if db_key in _SCHEMA_INITIALIZED_PATHS:
        return
    with _SCHEMA_LOCK:
        if db_key in _SCHEMA_INITIALIZED_PATHS:
            return
        with desk.write() as db:
            db.executescript(SCHEMA)
            has_posts = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_agent_posts'"
            ).fetchone()
            if has_posts:
                p_cols = {str(r[1]) for r in db.execute("PRAGMA table_info(desk_agent_posts)").fetchall()}
                if "curated_topic_id" not in p_cols:
                    db.execute("ALTER TABLE desk_agent_posts ADD COLUMN curated_topic_id INTEGER")
        if db_key != ":memory:":
            _SCHEMA_INITIALIZED_PATHS.add(db_key)


def normalize_official_tag_name(raw: str) -> str:
    cleaned = clean_env_labels((raw or "").strip())
    cleaned = re.sub(r"^[#＃\s]+|[#＃\s]+$", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:40]


def parse_clean_keywords(raw_keywords: list[str] | str | None) -> list[str]:
    if isinstance(raw_keywords, str):
        tokens = _TOKEN_SPLIT_RE.split(raw_keywords)
    elif isinstance(raw_keywords, list):
        tokens = []
        for item in raw_keywords:
            tokens.extend(_TOKEN_SPLIT_RE.split(str(item or "")))
    else:
        tokens = []
    out: list[str] = []
    for tok in tokens:
        ct = normalize_official_tag_name(tok)
        if len(ct) >= 2 and ct not in GENERIC_OFFICIAL_STOP_TERMS and ct not in out:
            out.append(ct[:24])
    return out[:12]


def build_official_match_terms(tag_name: str, keywords: list[str]) -> list[str]:
    terms: list[str] = []
    clean_tag = normalize_official_tag_name(tag_name)
    if len(clean_tag) >= 2:
        terms.append(clean_tag.lower())
        stripped = _OFFICIAL_SUFFIX_RE.sub("", clean_tag).strip()
        if len(stripped) >= 2 and stripped not in GENERIC_OFFICIAL_STOP_TERMS and stripped.lower() not in terms:
            terms.append(stripped.lower())
    for kw in keywords:
        ck = normalize_official_tag_name(kw)
        if len(ck) >= 2 and ck not in GENERIC_OFFICIAL_STOP_TERMS and ck.lower() not in terms:
            terms.append(ck.lower())
    return terms


def _serialize_official_row(row: Any, today_str: str) -> dict[str, Any]:
    d = dict(row)
    exp = (d.get("expires_on") or "").strip()
    is_expired = bool(exp and exp < today_str)
    is_effective = bool(int(d.get("active") or 0) == 1 and not is_expired)
    try:
        kws = json.loads(d.get("keywords_json") or "[]")
        if not isinstance(kws, list):
            kws = []
    except Exception:
        kws = []
    tag_name = d["tag_name"]
    plat = d["platform"]
    return {
        "id": int(d["id"]),
        "platform": plat,
        "platform_label": OFFICIAL_PLATFORM_LABELS.get(plat, plat),
        "tag_name": tag_name,
        "display_tag": f"#{tag_name}",
        "keywords": kws,
        "match_terms": build_official_match_terms(tag_name, kws),
        "boost_note": clean_env_labels(d.get("boost_note") or ""),
        "expires_on": exp,
        "active": bool(d.get("active")),
        "is_expired": is_expired,
        "is_effective": is_effective,
        "created_by": int(d["created_by"]),
        "created_by_name": d.get("created_by_name") or "",
        "created_at": iso(d["created_at"]),
        "updated_at": iso(d["updated_at"]),
    }


def load_active_official_topics(
    db,
    *,
    platform_filter: str | None = None,
    today_str: str | None = None,
) -> list[dict[str, Any]]:
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_official_platform_topics'"
    ).fetchone()
    if not has_tbl:
        return []
    today = today_str or shanghai_today_str()
    rows = db.execute(
        """
        SELECT * FROM desk_official_platform_topics
        WHERE active = 1 AND (expires_on = '' OR expires_on >= ?)
        ORDER BY updated_at DESC, id DESC
        """,
        (today,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        plat = str(r["platform"])
        if platform_filter and plat not in ("all", platform_filter):
            continue
        ser = _serialize_official_row(r, today)
        if ser["is_effective"] and ser["match_terms"]:
            out.append(ser)
    return out


def match_official_topics_for_cluster(
    *,
    title: str,
    dynamic_tag: str,
    angles: list[str],
    editorial_tier: str,
    active_officials: list[dict[str, Any]],
    cluster_platforms: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Safe Track-1 collision: ONLY non-C/non-X clusters can match official campaign topics on headline/tag/angle."""
    if not active_officials or editorial_tier in ("C", "X"):
        return []
    haystack = f"{title} {dynamic_tag} {' '.join(angles[:4])}".lower()
    matched: list[dict[str, Any]] = []
    for off in active_officials:
        if any(term in haystack for term in off["match_terms"]):
            matched.append({
                "id": off["id"],
                "platform": off["platform"],
                "platform_label": off["platform_label"],
                "tag_name": off["tag_name"],
                "display_tag": off["display_tag"],
                "boost_note": off["boost_note"],
                "expires_on": off["expires_on"],
                "platform_on_board": bool(
                    off["platform"] == "all"
                    or not cluster_platforms
                    or off["platform"] in cluster_platforms
                ),
            })
    return matched


def _parse_member_tids(topic_id: Any, member_json: str | None) -> list[int]:
    ids: set[int] = set()
    if topic_id is not None:
        try:
            ids.add(int(topic_id))
        except (TypeError, ValueError):
            pass
    try:
        parsed = json.loads(member_json or "[]")
        if isinstance(parsed, list):
            for x in parsed:
                try:
                    val = int(x)
                    if val > 0:
                        ids.add(val)
                except (TypeError, ValueError):
                    continue
    except Exception:
        pass
    return sorted(ids)


def load_active_curated_lookup(db, *, viewer_org: str = "总部") -> list[dict[str, Any]]:
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_curated_topics'"
    ).fetchone()
    if not has_tbl:
        return []
    clean_org = (viewer_org or "总部").strip() or "总部"
    if clean_org == "总部":
        rows = db.execute(
            "SELECT * FROM desk_curated_topics WHERE active = 1 ORDER BY selected_at DESC, id DESC"
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM desk_curated_topics WHERE active = 1 AND org IN ('总部', ?) ORDER BY selected_at DESC, id DESC",
            (clean_org,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        all_ids = _parse_member_tids(r["topic_id"], r["member_topic_ids_json"])
        try:
            angs = json.loads(r["selected_angles_json"] or "[]")
            if not isinstance(angs, list):
                angs = []
        except Exception:
            angs = []
        out.append({
            "id": int(r["id"]),
            "org": r["org"] or "总部",
            "topic_id": int(r["topic_id"]) if r["topic_id"] is not None else None,
            "member_topic_ids": all_ids,
            "all_tids": set(all_ids),
            "title": r["title"],
            "content_kind": r["content_kind"] or "event",
            "dynamic_tag": r["dynamic_tag"] or "热点精选",
            "what_happened": r["what_happened"] or "",
            "public_focus": r["public_focus"] or "",
            "selected_angles": angs,
            "selected_by_name": r["selected_by_name"] or "",
            "selected_at": float(r["selected_at"] or 0.0),
        })
    return out


def match_curated_entry_for_cluster(
    member_ids: list[int],
    curated_entries: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not member_ids or not curated_entries:
        return None
    m_set = {int(x) for x in member_ids if x}
    for entry in curated_entries:
        if entry["all_tids"] & m_set:
            return entry
    return None


def curated_and_official_cache_sig(db, *, viewer_org: str = "总部") -> str:
    parts: list[str] = []
    clean_org = (viewer_org or "总部").strip() or "总部"
    has_cur = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_curated_topics'"
    ).fetchone()
    if has_cur:
        if clean_org == "总部":
            r1 = db.execute(
                "SELECT COUNT(*) AS c, COALESCE(MAX(updated_at), 0) AS m FROM desk_curated_topics WHERE active = 1"
            ).fetchone()
        else:
            r1 = db.execute(
                "SELECT COUNT(*) AS c, COALESCE(MAX(updated_at), 0) AS m FROM desk_curated_topics WHERE active = 1 AND org IN ('总部', ?)",
                (clean_org,),
            ).fetchone()
        parts.append(f"c{int(r1['c'])}:{int(float(r1['m']) * 10)}")
    has_off = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_official_platform_topics'"
    ).fetchone()
    if has_off:
        r2 = db.execute(
            "SELECT COUNT(*) AS c, COALESCE(MAX(updated_at), 0) AS m FROM desk_official_platform_topics WHERE active = 1"
        ).fetchone()
        parts.append(f"o{int(r2['c'])}:{int(float(r2['m']) * 10)}")
    return "|".join(parts) or "0"


class AngleItemInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    angle: str = Field(min_length=1, max_length=240)
    reason: str = Field(default="", max_length=500)
    direction: str = Field(default="", max_length=64)
    category: str | None = Field(default=None, max_length=64)
    option_id: str = Field(default="", max_length=140)


class CuratedToggleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic_id: PositiveId
    member_topic_ids: list[PositiveId] = Field(default_factory=list, max_length=60)
    title: str = Field(min_length=1, max_length=240)
    content_kind: CuratedKind = "event"
    dynamic_tag: str = Field(default="热点精选", max_length=32)
    what_happened: str = Field(default="", max_length=1200)
    public_focus: str = Field(default="", max_length=600)
    angle: str = Field(default="", max_length=240)
    angle_reason: str = Field(default="", max_length=500)
    direction: str = Field(default="", max_length=64)
    category: str | None = Field(default=None, max_length=64)
    option_id: str = Field(default="", max_length=140)
    all_angles: list[AngleItemInput] = Field(default_factory=list, max_length=12)
    platform_summary: str = Field(default="", max_length=240)
    heat_score: float = Field(default=0.0, ge=0.0, le=10000.0)
    selected: bool | None = None


class CuratedManualInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=2, max_length=200)
    content_kind: CuratedKind = "evergreen"
    dynamic_tag: str = Field(default="常青精选", max_length=32)
    what_happened: str = Field(default="", max_length=1200)
    angle: str = Field(default="", max_length=240)


class OfficialTopicInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: OfficialPlatform = "xiaohongshu"
    tag_name: str = Field(min_length=2, max_length=48)
    keywords: list[str] | str = Field(default_factory=list)
    boost_note: str = Field(default="", max_length=240)
    expires_on: str = Field(default="", max_length=16)
    active: bool = True

    @field_validator("tag_name")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        norm = normalize_official_tag_name(v)
        if len(norm) < 2:
            raise ValueError("官方话题名称至少需 2 个字符")
        return norm

    @field_validator("expires_on")
    @classmethod
    def _check_date(cls, v: str) -> str:
        val = (v or "").strip()
        if not val:
            return ""
        if not _DATE_RE.match(val):
            raise ValueError("截止日期格式须为 YYYY-MM-DD")
        try:
            datetime.strptime(val, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("请输入有效的日历截止日期") from exc
        return val


def _normalize_angle_entry(
    angle_txt: str,
    reason_txt: str = "",
    direction: str = "",
    category: str | None = None,
    option_id: str = "",
) -> dict[str, Any] | None:
    clean_a = clean_env_labels((angle_txt or "").strip())[:220]
    if not clean_a:
        return None
    return {
        "angle": clean_a,
        "reason": clean_env_labels((reason_txt or "").strip())[:360],
        "direction": clean_env_labels((direction or "").strip())[:48],
        "category": clean_env_labels((category or "").strip())[:48] if category else None,
        "option_id": clean_env_labels((option_id or "").strip())[:140],
    }


def _compute_post_counts_by_curated(
    db,
    curated_rows: list[Any],
    *,
    org_scope: str | None,
) -> dict[int, int]:
    if not curated_rows:
        return {}
    has_posts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_agent_posts'"
    ).fetchone()
    if not has_posts:
        return {int(r["id"]): 0 for r in curated_rows}

    p_cols = {str(r[1]) for r in db.execute("PRAGMA table_info(desk_agent_posts)").fetchall()}
    has_ct_col = "curated_topic_id" in p_cols
    all_tids: set[int] = set()
    all_cids: list[int] = []
    members_by_cid: dict[int, set[int]] = {}
    for r in curated_rows:
        cid = int(r["id"])
        all_cids.append(cid)
        m_ids = set(_parse_member_tids(r["topic_id"], r["member_topic_ids_json"]))
        members_by_cid[cid] = m_ids
        all_tids.update(m_ids)

    if org_scope:
        post_rows = db.execute(
            f"""
            SELECT id, topic_id, {"curated_topic_id" if has_ct_col else "NULL AS curated_topic_id"}
            FROM desk_agent_posts
            WHERE COALESCE(NULLIF(org, ''), '总部') = ?
              AND (
                topic_id IN (SELECT value FROM json_each(?))
                {("OR curated_topic_id IN (SELECT value FROM json_each(?))") if has_ct_col else ""}
              )
            """,
            (org_scope, json.dumps(sorted(all_tids)), *([json.dumps(all_cids)] if has_ct_col else [])),
        ).fetchall()
    else:
        post_rows = db.execute(
            f"""
            SELECT id, topic_id, {"curated_topic_id" if has_ct_col else "NULL AS curated_topic_id"}
            FROM desk_agent_posts
            WHERE topic_id IN (SELECT value FROM json_each(?))
               {("OR curated_topic_id IN (SELECT value FROM json_each(?))") if has_ct_col else ""}
            """,
            (json.dumps(sorted(all_tids)), *([json.dumps(all_cids)] if has_ct_col else [])),
        ).fetchall()

    counts: dict[int, int] = {}
    for cid in all_cids:
        m_set = members_by_cid[cid]
        matched_pids = {
            int(pr["id"])
            for pr in post_rows
            if (pr["curated_topic_id"] is not None and int(pr["curated_topic_id"]) == cid)
            or (pr["topic_id"] is not None and int(pr["topic_id"]) in m_set)
        }
        counts[cid] = len(matched_pids)
    return counts


def _serialize_curated_row(
    row: Any,
    *,
    post_count: int = 0,
    active_officials: list[dict[str, Any]] | None = None,
    actor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    d = dict(row)
    cid = int(d["id"])
    row_org = (d.get("org") or "总部").strip() or "总部"
    m_ids = _parse_member_tids(d.get("topic_id"), d.get("member_topic_ids_json"))
    try:
        angs = json.loads(d.get("selected_angles_json") or "[]")
        if not isinstance(angs, list):
            angs = []
    except Exception:
        angs = []
    angle_titles = [str(a.get("angle") or "") for a in angs if isinstance(a, dict) and a.get("angle")]
    off_hits = match_official_topics_for_cluster(
        title=d["title"],
        dynamic_tag=d.get("dynamic_tag") or "",
        angles=angle_titles,
        editorial_tier="A",
        active_officials=active_officials or [],
    )
    can_remove = True
    if actor is not None:
        actor_org = (actor.get("org") or "总部").strip() or "总部"
        can_remove = bool(is_hq_actor(actor) or actor.get("is_super_admin") or row_org == actor_org)
    return {
        "id": cid,
        "org": row_org,
        "topic_id": int(d["topic_id"]) if d.get("topic_id") is not None else None,
        "member_topic_ids": m_ids,
        "title": clean_env_labels(d["title"]),
        "content_kind": d.get("content_kind") or "event",
        "dynamic_tag": clean_env_labels(d.get("dynamic_tag") or "热点精选"),
        "what_happened": clean_env_labels(d.get("what_happened") or ""),
        "public_focus": clean_env_labels(d.get("public_focus") or ""),
        "selected_angles": angs,
        "platform_summary": clean_env_labels(d.get("platform_summary") or ""),
        "heat_snapshot": round(float(d.get("heat_snapshot") or 0.0), 1),
        "selected_by": int(d["selected_by"]),
        "selected_by_name": clean_env_labels(d.get("selected_by_name") or ""),
        "selected_at": iso(d["selected_at"]),
        "selected_day": datetime.fromtimestamp(float(d["selected_at"]), tz=SHANGHAI).strftime("%Y-%m-%d"),
        "updated_at": iso(d["updated_at"]),
        "active": bool(d.get("active")),
        "post_count": post_count,
        "official_topics": off_hits,
        "can_remove": can_remove,
    }


def curated_topics_router(
    desk: EditorialDesk,
    admin_dep: Callable,
    super_admin_dep: Callable,
) -> APIRouter:
    router = APIRouter(tags=["精选话题库与官方话题"])
    ensure_curated_topics_schema(desk)

    @router.get("/curated-topics")
    def list_curated_topics(
        kind: Literal["all", "event", "evergreen"] = "all",
        q: Annotated[str, Query(max_length=80)] = "",
        org: Annotated[str, Query(max_length=24)] = "all",
        actor: dict = Depends(admin_dep),
    ):
        ensure_curated_topics_schema(desk)
        org_scope = effective_org_scope(actor, org)
        actor_org = (actor.get("org") or "总部").strip() or "总部"
        today_str = shanghai_today_str()
        query_norm = (q or "").strip().lower()

        with desk.archive.connect() as db:
            if not is_hq_actor(actor):
                rows = db.execute(
                    """
                    SELECT * FROM desk_curated_topics
                    WHERE active = 1 AND org IN ('总部', ?)
                    ORDER BY selected_at DESC, id DESC
                    LIMIT 300
                    """,
                    (actor_org,),
                ).fetchall()
            elif org_scope:
                rows = db.execute(
                    """
                    SELECT * FROM desk_curated_topics
                    WHERE active = 1 AND org = ?
                    ORDER BY selected_at DESC, id DESC
                    LIMIT 300
                    """,
                    (org_scope,),
                ).fetchall()
            else:
                rows = db.execute(
                    """
                    SELECT * FROM desk_curated_topics
                    WHERE active = 1
                    ORDER BY selected_at DESC, id DESC
                    LIMIT 300
                    """
                ).fetchall()

            post_counts = _compute_post_counts_by_curated(db, rows, org_scope=org_scope)
            off_rows = db.execute(
                "SELECT * FROM desk_official_platform_topics ORDER BY active DESC, updated_at DESC, id DESC"
            ).fetchall()

        all_officials = [_serialize_official_row(r, today_str) for r in off_rows]
        active_officials = [o for o in all_officials if o["is_effective"] and o["match_terms"]]

        kind_counts = {"all": 0, "event": 0, "evergreen": 0}
        items_out: list[dict[str, Any]] = []
        for r in rows:
            ser = _serialize_curated_row(
                r,
                post_count=post_counts.get(int(r["id"]), 0),
                active_officials=active_officials,
                actor=actor,
            )
            if query_norm:
                ang_blob = " ".join(str(a.get("angle") or "") for a in ser["selected_angles"])
                off_blob = " ".join(str(o.get("tag_name") or "") for o in ser["official_topics"])
                hay = f"{ser['title']} {ser['dynamic_tag']} {ser['what_happened']} {ang_blob} {off_blob}".lower()
                if query_norm not in hay:
                    continue
            ck = "evergreen" if ser["content_kind"] == "evergreen" else "event"
            kind_counts["all"] += 1
            kind_counts[ck] += 1
            if kind != "all" and ck != kind:
                continue
            items_out.append(ser)

        return {
            "items": items_out,
            "counts": kind_counts,
            "official_topics": all_officials,
            "active_official_count": len(active_officials),
            "can_manage_official": bool(actor.get("is_super_admin")),
        }

    @router.post("/curated-topics/toggle")
    def toggle_curated_topic(data: CuratedToggleInput, actor: dict = Depends(admin_dep)):
        ensure_curated_topics_schema(desk)
        actor_org = "总部" if is_hq_actor(actor) else ((actor.get("org") or "总部").strip() or "总部")
        now = time.time()
        incoming_ids = sorted({int(data.topic_id), *(int(x) for x in data.member_topic_ids)})
        incoming_set = set(incoming_ids)

        clean_title = clean_env_labels(data.title.strip())[:200]
        clean_tag = clean_env_labels(data.dynamic_tag.strip() or "热点精选")[:24]
        clean_wh = clean_env_labels(data.what_happened.strip())[:1000]
        clean_pf = clean_env_labels(data.public_focus.strip())[:450]
        clean_plat = clean_env_labels(data.platform_summary.strip())[:200]

        clicked_angle = _normalize_angle_entry(
            data.angle, data.angle_reason, data.direction, data.category, data.option_id
        )
        fallback_angles: list[dict[str, Any]] = []
        for ai in data.all_angles[:5]:
            norm_a = _normalize_angle_entry(ai.angle, ai.reason, ai.direction, ai.category, ai.option_id)
            if norm_a and not any(x["angle"] == norm_a["angle"] for x in fallback_angles):
                fallback_angles.append(norm_a)

        with desk.write() as db:
            if actor_org != "总部" and not clicked_angle:
                hq_rows = db.execute(
                    "SELECT topic_id, member_topic_ids_json FROM desk_curated_topics WHERE org = '总部' AND active = 1"
                ).fetchall()
                for hr in hq_rows:
                    if set(_parse_member_tids(hr["topic_id"], hr["member_topic_ids_json"])) & incoming_set:
                        raise DeskError("该话题已由总部选入全司公共精选库，仅总部管理员可移出（你可在切入点卡片单独补充本机构切口）", 403)

            existing_rows = db.execute(
                "SELECT * FROM desk_curated_topics WHERE org = ? ORDER BY active DESC, selected_at DESC, id DESC",
                (actor_org,),
            ).fetchall()
            matched_row = None
            for r in existing_rows:
                row_ids = set(_parse_member_tids(r["topic_id"], r["member_topic_ids_json"]))
                if row_ids & incoming_set:
                    matched_row = r
                    break

            if matched_row is None:
                if data.selected is False:
                    return {"selected": False, "angle_selected": False, "item": None}
                init_angles = [clicked_angle] if clicked_angle else fallback_angles[:3]
                cur = db.execute(
                    """
                    INSERT INTO desk_curated_topics(
                        org, topic_id, member_topic_ids_json, title, content_kind, dynamic_tag,
                        what_happened, public_focus, selected_angles_json, platform_summary,
                        heat_snapshot, selected_by, selected_by_name, selected_at, updated_at, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    RETURNING *
                    """,
                    (
                        actor_org,
                        int(data.topic_id),
                        json.dumps(incoming_ids),
                        clean_title,
                        data.content_kind,
                        clean_tag,
                        clean_wh,
                        clean_pf,
                        json.dumps(init_angles, ensure_ascii=False),
                        clean_plat,
                        float(data.heat_score),
                        int(actor["id"]),
                        clean_env_labels(actor.get("display_name") or actor.get("username") or ""),
                        now,
                        now,
                    ),
                ).fetchone()
                desk.activity(db, int(actor["id"]), "curate_topic_add", int(cur["id"]))
                active_off = load_active_official_topics(db)
                return {
                    "selected": True,
                    "angle_selected": bool(clicked_angle),
                    "item": _serialize_curated_row(cur, post_count=0, active_officials=active_off, actor=actor),
                }

            cid = int(matched_row["id"])
            was_active = bool(matched_row["active"])
            merged_ids = sorted(set(_parse_member_tids(matched_row["topic_id"], matched_row["member_topic_ids_json"])) | incoming_set)
            try:
                cur_angles = json.loads(matched_row["selected_angles_json"] or "[]")
                if not isinstance(cur_angles, list):
                    cur_angles = []
            except Exception:
                cur_angles = []
            if not was_active:
                cur_angles = []

            angle_selected = False
            if clicked_angle:
                already_has_angle = any(
                    isinstance(a, dict) and (
                        (clicked_angle["option_id"] and a.get("option_id") == clicked_angle["option_id"])
                        or a.get("angle") == clicked_angle["angle"]
                    )
                    for a in cur_angles
                )
                target_sel = (not (was_active and already_has_angle)) if data.selected is None else bool(data.selected)
                if target_sel:
                    next_angles = [
                        clicked_angle,
                        *[
                            a for a in cur_angles
                            if isinstance(a, dict)
                            and a.get("angle") != clicked_angle["angle"]
                            and (not clicked_angle["option_id"] or a.get("option_id") != clicked_angle["option_id"])
                        ],
                    ][:6]
                    next_active = 1
                    angle_selected = True
                else:
                    next_angles = [
                        a for a in cur_angles
                        if isinstance(a, dict)
                        and a.get("angle") != clicked_angle["angle"]
                        and (not clicked_angle["option_id"] or a.get("option_id") != clicked_angle["option_id"])
                    ]
                    next_active = 1 if next_angles else 0
                    angle_selected = False
            else:
                target_sel = (not was_active) if data.selected is None else bool(data.selected)
                next_active = 1 if target_sel else 0
                next_angles = (cur_angles or fallback_angles[:3]) if next_active else []

            next_selected_at = now if (next_active == 1 and not was_active) else float(matched_row["selected_at"])
            updated = db.execute(
                """
                UPDATE desk_curated_topics
                SET topic_id = ?,
                    member_topic_ids_json = ?,
                    title = ?,
                    content_kind = ?,
                    dynamic_tag = ?,
                    what_happened = CASE WHEN ? != '' THEN ? ELSE what_happened END,
                    public_focus = CASE WHEN ? != '' THEN ? ELSE public_focus END,
                    selected_angles_json = ?,
                    platform_summary = CASE WHEN ? != '' THEN ? ELSE platform_summary END,
                    heat_snapshot = MAX(heat_snapshot, ?),
                    selected_by = CASE WHEN ? = 1 AND active = 0 THEN ? ELSE selected_by END,
                    selected_by_name = CASE WHEN ? = 1 AND active = 0 THEN ? ELSE selected_by_name END,
                    selected_at = ?,
                    updated_at = ?,
                    active = ?
                WHERE id = ?
                RETURNING *
                """,
                (
                    int(data.topic_id),
                    json.dumps(merged_ids),
                    clean_title or matched_row["title"],
                    data.content_kind,
                    clean_tag or matched_row["dynamic_tag"],
                    clean_wh,
                    clean_wh,
                    clean_pf,
                    clean_pf,
                    json.dumps(next_angles, ensure_ascii=False),
                    clean_plat,
                    clean_plat,
                    float(data.heat_score),
                    next_active,
                    int(actor["id"]),
                    next_active,
                    clean_env_labels(actor.get("display_name") or actor.get("username") or ""),
                    next_selected_at,
                    now,
                    next_active,
                    cid,
                ),
            ).fetchone()
            desk.activity(db, int(actor["id"]), "curate_topic_add" if next_active else "curate_topic_remove", cid)
            active_off = load_active_official_topics(db)
            p_cnt = _compute_post_counts_by_curated(db, [updated], org_scope=effective_org_scope(actor)).get(cid, 0)
            return {
                "selected": bool(next_active),
                "angle_selected": angle_selected,
                "item": _serialize_curated_row(updated, post_count=p_cnt, active_officials=active_off, actor=actor),
            }

    @router.post("/curated-topics/manual", status_code=201)
    def create_manual_curated_topic(data: CuratedManualInput, actor: dict = Depends(admin_dep)):
        ensure_curated_topics_schema(desk)
        actor_org = "总部" if is_hq_actor(actor) else ((actor.get("org") or "总部").strip() or "总部")
        now = time.time()
        clean_title = clean_env_labels(data.title.strip())[:200]
        ang = _normalize_angle_entry(data.angle)
        angs = [ang] if ang else []
        with desk.write() as db:
            row = db.execute(
                """
                INSERT INTO desk_curated_topics(
                    org, topic_id, member_topic_ids_json, title, content_kind, dynamic_tag,
                    what_happened, public_focus, selected_angles_json, platform_summary,
                    heat_snapshot, selected_by, selected_by_name, selected_at, updated_at, active
                ) VALUES (?, NULL, '[]', ?, ?, ?, ?, '', ?, '人工录入精选', 0, ?, ?, ?, ?, 1)
                RETURNING *
                """,
                (
                    actor_org,
                    clean_title,
                    data.content_kind,
                    clean_env_labels(data.dynamic_tag.strip() or "常青精选")[:24],
                    clean_env_labels(data.what_happened.strip())[:1000],
                    json.dumps(angs, ensure_ascii=False),
                    int(actor["id"]),
                    clean_env_labels(actor.get("display_name") or actor.get("username") or ""),
                    now,
                    now,
                ),
            ).fetchone()
            desk.activity(db, int(actor["id"]), "curate_topic_manual", int(row["id"]))
            active_off = load_active_official_topics(db)
        return _serialize_curated_row(row, post_count=0, active_officials=active_off, actor=actor)

    @router.delete("/curated-topics/{item_id}")
    def remove_curated_topic(item_id: PositiveId, actor: dict = Depends(admin_dep)):
        ensure_curated_topics_schema(desk)
        actor_org = (actor.get("org") or "总部").strip() or "总部"
        now = time.time()
        with desk.write() as db:
            row = db.execute("SELECT * FROM desk_curated_topics WHERE id = ?", (int(item_id),)).fetchone()
            if not row:
                raise DeskError("未找到该精选话题记录", 404)
            row_org = (row["org"] or "总部").strip() or "总部"
            if not is_hq_actor(actor) and not actor.get("is_super_admin") and row_org != actor_org:
                raise DeskError("仅总部管理员可移除全司公共精选话题", 403)
            db.execute(
                "UPDATE desk_curated_topics SET active = 0, updated_at = ? WHERE id = ?",
                (now, int(item_id)),
            )
            desk.activity(db, int(actor["id"]), "curate_topic_remove", int(item_id))
        return {"removed": True, "id": int(item_id)}

    @router.get("/official-topics")
    def list_official_topics(_actor: dict = Depends(admin_dep)):
        ensure_curated_topics_schema(desk)
        today_str = shanghai_today_str()
        with desk.archive.connect() as db:
            rows = db.execute(
                "SELECT * FROM desk_official_platform_topics ORDER BY active DESC, updated_at DESC, id DESC"
            ).fetchall()
        items = [_serialize_official_row(r, today_str) for r in rows]
        return {"items": items, "today": today_str}

    @router.post("/official-topics", status_code=201)
    def upsert_official_topic(data: OfficialTopicInput, actor: dict = Depends(super_admin_dep)):
        ensure_curated_topics_schema(desk)
        now = time.time()
        today_str = shanghai_today_str(now)
        kws = parse_clean_keywords(data.keywords)
        note = clean_env_labels(data.boost_note.strip())[:220]
        creator_name = clean_env_labels(actor.get("display_name") or actor.get("username") or "")
        with desk.write() as db:
            row = db.execute(
                """
                INSERT INTO desk_official_platform_topics(
                    platform, tag_name, keywords_json, boost_note, expires_on, active,
                    created_by, created_by_name, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, tag_name) DO UPDATE SET
                    keywords_json = excluded.keywords_json,
                    boost_note = excluded.boost_note,
                    expires_on = excluded.expires_on,
                    active = excluded.active,
                    updated_at = excluded.updated_at
                RETURNING *
                """,
                (
                    data.platform,
                    data.tag_name,
                    json.dumps(kws, ensure_ascii=False),
                    note,
                    data.expires_on,
                    1 if data.active else 0,
                    int(actor["id"]),
                    creator_name,
                    now,
                    now,
                ),
            ).fetchone()
            desk.activity(db, int(actor["id"]), "official_topic_upsert", int(row["id"]))
        return _serialize_official_row(row, today_str)

    @router.put("/official-topics/{official_id}")
    def update_official_topic(
        official_id: PositiveId,
        data: OfficialTopicInput,
        actor: dict = Depends(super_admin_dep),
    ):
        ensure_curated_topics_schema(desk)
        now = time.time()
        today_str = shanghai_today_str(now)
        kws = parse_clean_keywords(data.keywords)
        note = clean_env_labels(data.boost_note.strip())[:220]
        with desk.write() as db:
            existing = db.execute(
                "SELECT id FROM desk_official_platform_topics WHERE id = ?",
                (int(official_id),),
            ).fetchone()
            if not existing:
                raise DeskError("未找到该官方扶持话题配置", 404)
            conflict = db.execute(
                "SELECT id FROM desk_official_platform_topics WHERE platform = ? AND tag_name = ? AND id != ?",
                (data.platform, data.tag_name, int(official_id)),
            ).fetchone()
            if conflict:
                raise DeskError(f"该平台下已存在同名官方话题 #{data.tag_name}", 409)
            row = db.execute(
                """
                UPDATE desk_official_platform_topics
                SET platform = ?, tag_name = ?, keywords_json = ?, boost_note = ?, expires_on = ?, active = ?, updated_at = ?
                WHERE id = ?
                RETURNING *
                """,
                (
                    data.platform,
                    data.tag_name,
                    json.dumps(kws, ensure_ascii=False),
                    note,
                    data.expires_on,
                    1 if data.active else 0,
                    now,
                    int(official_id),
                ),
            ).fetchone()
            desk.activity(db, int(actor["id"]), "official_topic_update", int(official_id))
        return _serialize_official_row(row, today_str)

    @router.delete("/official-topics/{official_id}")
    def delete_official_topic(official_id: PositiveId, actor: dict = Depends(super_admin_dep)):
        ensure_curated_topics_schema(desk)
        with desk.write() as db:
            cur = db.execute(
                "DELETE FROM desk_official_platform_topics WHERE id = ? RETURNING id",
                (int(official_id),),
            ).fetchone()
            if not cur:
                raise DeskError("未找到该官方扶持话题配置", 404)
            desk.activity(db, int(actor["id"]), "official_topic_delete", int(official_id))
        return {"deleted": True, "id": int(official_id)}

    return router
