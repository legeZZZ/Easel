"""Account-centric daily hotspot dispatch board, topic pool overrides, and claim/draft handoff."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Annotated, Literal
from urllib.request import Request as UrlRequest, urlopen

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from .archive import HOUR, HotspotArchive, iso
from .creations import template_draft, topic_options
from .desk import DeskError, EditorialDesk
from .editorial import INSURANCE_CATEGORIES, TRACK_DIRECTIONS, Track, ai_category, insurance_category

SHANGHAI = timezone(timedelta(hours=8))
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]
INSURANCE_HINTS = re.compile(r"保险|医保|理赔|保单|重疾|医疗险|保障|报销|共济|参保")
AI_HINTS = re.compile(r"(?i)\bai\b|人工智能|大模型|智能体|算法|工具|数码|科技|编程")
TOKEN_SPLIT = re.compile(r"[\s,，。、/·|；;：:（）()\-]+")
VALID_AI_CATEGORIES = ("AI科普", "AI讲解", "AI工具", "AI产业", "AI生活")
MAX_ANGLES_PER_ITEM = 12

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_topic_overrides (
    day_key TEXT NOT NULL,
    topic_id INTEGER NOT NULL,
    pool_override TEXT NOT NULL CHECK(pool_override IN ('hot','evergreen','dismissed')),
    updated_by INTEGER NOT NULL REFERENCES desk_accounts(id),
    updated_at REAL NOT NULL,
    PRIMARY KEY(day_key, topic_id)
);
CREATE TABLE IF NOT EXISTS desk_account_dispatches (
    id INTEGER PRIMARY KEY,
    day_key TEXT NOT NULL,
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    topic_id INTEGER NOT NULL,
    snapshot_id INTEGER NOT NULL,
    track TEXT NOT NULL CHECK(track IN ('health','ai','insurance')),
    pool TEXT NOT NULL CHECK(pool IN ('hot','evergreen')),
    topic_title TEXT NOT NULL,
    short_title TEXT NOT NULL,
    selected_idx INTEGER NOT NULL DEFAULT 0,
    angles_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('ai','confirmed','drafted','removed')) DEFAULT 'ai',
    choice_id INTEGER REFERENCES desk_choices(id),
    draft_id INTEGER REFERENCES desk_drafts(id),
    origin TEXT NOT NULL DEFAULT 'rule',
    updated_at REAL NOT NULL,
    UNIQUE(day_key, publishing_account_id, topic_id)
);
CREATE INDEX IF NOT EXISTS desk_account_dispatches_day_acc
    ON desk_account_dispatches(day_key, publishing_account_id, id);
"""


class TopicPoolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pool: Literal["hot", "evergreen", "dismissed"]
    day: Literal["today", "yesterday"] = "today"


class DispatchUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    selected_idx: int | None = Field(default=None, ge=0, le=20)
    custom_angle: str | None = Field(default=None, min_length=1, max_length=120)
    state: Literal["ai", "confirmed"] | None = None
    content_type: Literal["image_text", "video_monologue", "video_interview"] = "image_text"


class DispatchAddInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Literal["today", "yesterday"] = "today"
    publishing_account_id: PositiveID
    topic_id: PositiveID
    content_type: Literal["image_text", "video_monologue", "video_interview"] = "image_text"


class DispatchDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content_type: Literal["image_text", "video_monologue", "video_interview"] = "image_text"
    kind: Literal["monologue", "series"] = "monologue"


class DispatchRefreshInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: Literal["today", "yesterday"] = "today"
    use_grok: bool = True


def infer_account_track(positioning: str) -> Track:
    if INSURANCE_HINTS.search(positioning):
        return "insurance"
    if AI_HINTS.search(positioning):
        return "ai"
    return "health"


def short_topic_name(title: str) -> str:
    cleaned = re.sub(r"^[#【\[「『]+|[#】\]」』]+$", "", title.strip())
    return cleaned[:12] + ("…" if len(cleaned) > 12 else "")


def keywords_from_positioning(positioning: str) -> list[str]:
    tokens = [part.strip() for part in TOKEN_SPLIT.split(positioning) if len(part.strip()) >= 2]
    out: list[str] = []
    for token in tokens:
        if len(token) <= 8:
            out.append(token)
        else:
            for idx in range(0, len(token) - 1, 2):
                out.append(token[idx:idx + 2])
    return out[:16]


def resolve_day_window(day_param: str, now_ts: float) -> tuple[str, int, int, bool]:
    today = datetime.fromtimestamp(now_ts, SHANGHAI).date()
    target: date = today if day_param == "today" else (today - timedelta(days=1))
    start_ts = int(datetime.combine(target, dt_time.min, SHANGHAI).timestamp())
    end_ts = int(datetime.combine(target + timedelta(days=1), dt_time.min, SHANGHAI).timestamp()) - 1
    return target.isoformat(), start_ts, end_ts, day_param == "today"


def find_snapshot_for_day(archive: HotspotArchive, start_ts: int, end_ts: int, is_today: bool) -> int | None:
    with archive.connect() as db:
        row = db.execute("""
            SELECT id FROM hourly_runs
            WHERE completed_at IS NOT NULL AND id BETWEEN ? AND ?
            ORDER BY id DESC LIMIT 1
        """, (start_ts, end_ts)).fetchone()
        if row:
            return int(row["id"])
        if is_today:
            fallback = db.execute("""
                SELECT id FROM hourly_runs
                WHERE completed_at IS NOT NULL AND id >= ?
                ORDER BY id DESC LIMIT 1
            """, (start_ts - 24 * HOUR,)).fetchone()
            if fallback:
                return int(fallback["id"])
    return None


def collect_merged_topics(archive: HotspotArchive, snapshot_id: int, overrides: dict[int, str]) -> list[dict]:
    merged: dict[int, dict] = {}
    for track in ("health", "insurance", "ai"):
        for item in archive.spotlight(snapshot_id, track=track, workbench=True, include_angles=True):
            tid = int(item["topic_id"])
            override = overrides.get(tid)
            if override == "dismissed":
                continue
            pool = override if override in ("hot", "evergreen") else ("hot" if item["topic_kind"] == "event" else "evergreen")
            tagged_angles = [{**ang, "track": ang.get("track") or track} for ang in (item.get("grok_angles") or [])]
            existing = merged.get(tid)
            if existing is None:
                merged[tid] = {
                    **item,
                    "primary_track": track,
                    "tracks": [track],
                    "pool": pool,
                    "grok_angles": tagged_angles,
                }
            else:
                if track not in existing["tracks"]:
                    existing["tracks"].append(track)
                if item["heat_score"] > existing["heat_score"]:
                    existing["heat_score"] = item["heat_score"]
                    existing["primary_track"] = track
                existing["pool"] = pool
                seen_angles = {(a.get("run_id"), a.get("result_index"), a.get("track")) for a in existing["grok_angles"]}
                for ang in tagged_angles:
                    key = (ang.get("run_id"), ang.get("result_index"), ang.get("track"))
                    if key not in seen_angles:
                        seen_angles.add(key)
                        existing["grok_angles"].append(ang)

    if not merged:
        for item in archive.spotlight(snapshot_id, track=None, workbench=True, unmatched=True):
            tid = int(item["topic_id"])
            override = overrides.get(tid)
            if override == "dismissed":
                continue
            pool = override if override in ("hot", "evergreen") else ("hot" if item["topic_kind"] == "event" else "evergreen")
            merged[tid] = {
                **item,
                "primary_track": "health",
                "tracks": ["health"],
                "pool": pool,
                "grok_angles": [],
            }

    return sorted(merged.values(), key=lambda t: (0 if t["pool"] == "hot" else 1, -t["heat_score"], t["topic_id"]))


def normalize_direction_and_category(
    track: Track,
    raw_direction: str | None,
    raw_category: str | None,
    angle_title: str,
    angle_desc: str,
    topic_title: str,
) -> tuple[str, str | None]:
    valid_dirs = TRACK_DIRECTIONS[track]
    direction = raw_direction if raw_direction in valid_dirs else valid_dirs[0]
    if track == "insurance":
        cat = insurance_category(raw_category, angle_title, angle_desc, topic_title)
        category = cat if cat in INSURANCE_CATEGORIES.values() else "成人保险"
    elif track == "ai":
        if raw_category in VALID_AI_CATEGORIES:
            category = raw_category
        else:
            category = ai_category(angle_title, angle_desc) or "AI科普"
    else:
        category = None
    return direction, category


def build_angles_for_account(
    archive: HotspotArchive,
    account_row: dict,
    topic: dict,
    snapshot_id: int,
    acc_track: Track,
) -> tuple[list[dict], str]:
    tid = int(topic["topic_id"])
    persona_short = account_row["positioning"].split("，")[0].split("。")[0][:18]
    angles: list[dict] = []

    for ga in topic.get("grok_angles") or []:
        if ga.get("track") and ga.get("track") != acc_track:
            continue
        title = (ga.get("angle") or "").strip()
        if not title:
            continue
        desc = (ga.get("reason") or "结合榜单来源梳理可执行要点")[:200]
        direction, category = normalize_direction_and_category(
            acc_track, ga.get("direction"), ga.get("category"), title, desc, topic["title"],
        )
        angles.append({
            "title": title[:60],
            "desc": desc,
            "direction": direction,
            "category": category,
            "run_id": ga.get("run_id"),
            "result_index": ga.get("result_index"),
        })
        if len(angles) >= 2:
            break

    try:
        opts = topic_options(archive, tid, snapshot_id, acc_track, include_grok=False)["options"]
    except DeskError:
        opts = []

    for opt in opts:
        if len(angles) >= 3:
            break
        raw_angle = opt["angle"]
        framed = f"{raw_angle}：{short_topic_name(topic['title'])}" if len(raw_angle) <= 12 else raw_angle
        if all(existing["title"] != framed for existing in angles):
            desc = f"面向{opt['audience']} · {opt['reason']}"[:200]
            direction, category = normalize_direction_and_category(
                acc_track, opt.get("direction"), opt.get("category"), framed, desc, topic["title"],
            )
            angles.append({
                "title": framed[:60],
                "desc": desc,
                "direction": direction,
                "category": category,
            })

    if not angles:
        fallback_title = f"从{persona_short}视角拆解：{short_topic_name(topic['title'])}"[:60]
        fallback_desc = f"结合账号定位「{account_row['positioning'][:40]}」梳理读者可直接对照的实用清单。"
        direction, category = normalize_direction_and_category(
            acc_track, None, None, fallback_title, fallback_desc, topic["title"],
        )
        angles.append({
            "title": fallback_title,
            "desc": fallback_desc,
            "direction": direction,
            "category": category,
        })

    reason = f"匹配定位「{persona_short}」，热度 {topic['heat_score']}。"
    return angles[:3], reason


def score_topic_for_account(account_row: dict, acc_track: Track, kw_list: list[str], topic: dict) -> float:
    score = float(topic["heat_score"])
    if acc_track in topic.get("tracks", []):
        score += 35.0
    track_angles = [
        a.get("angle", "")
        for a in (topic.get("grok_angles") or [])
        if not a.get("track") or a.get("track") == acc_track
    ]
    text = topic["title"] + " " + " ".join(track_angles)
    hits = sum(1 for kw in kw_list if kw in text)
    score += hits * 18.0
    return score


def rank_candidates_for_account(account_row: dict, acc_track: Track, kw_list: list[str], topics: list[dict]) -> list[dict]:
    same_hot = sorted(
        [t for t in topics if t["pool"] == "hot" and acc_track in t.get("tracks", [])],
        key=lambda t: -score_topic_for_account(account_row, acc_track, kw_list, t),
    )
    same_ever = sorted(
        [t for t in topics if t["pool"] == "evergreen" and acc_track in t.get("tracks", [])],
        key=lambda t: -score_topic_for_account(account_row, acc_track, kw_list, t),
    )
    if same_hot or same_ever:
        return same_hot + same_ever
    # Only fall back across tracks when an unmatched raw snapshot has zero topics in this track
    fallback_hot = sorted(
        [t for t in topics if t["pool"] == "hot"],
        key=lambda t: -score_topic_for_account(account_row, acc_track, kw_list, t),
    )
    fallback_ever = sorted(
        [t for t in topics if t["pool"] == "evergreen"],
        key=lambda t: -score_topic_for_account(account_row, acc_track, kw_list, t),
    )
    return fallback_hot + fallback_ever


def try_grok_account_angles(accounts: list[dict], topics: list[dict]) -> dict[tuple[int, int], dict] | None:
    api_key = os.getenv("XAI_API_KEY", "").strip()
    model = (os.getenv("HOTSPOT_XAI_MODEL", "").strip() or "grok-3-mini")
    if not api_key or not accounts or not topics:
        return None

    context = {
        "accounts": [
            {"account_id": a["id"], "name": a["name"], "positioning": a["positioning"][:160]}
            for a in accounts[:20]
        ],
        "topics": [
            {"topic_id": t["topic_id"], "pool": t["pool"], "title": t["title"], "heat_score": t["heat_score"]}
            for t in topics[:12]
        ],
    }
    prompt = (
        "你是矩阵选题总编。为每个账号从给定 topics 中挑选最多 3 个最匹配其定位的话题（实时 hot 优先，不足用 evergreen 补位；"
        "同一话题分给多个账号时切入角度必须明显不同）。仅输出严格 JSON："
        '{"items":[{"account_id":1,"topic_id":2,"reason":"一句话适配依据","angles":[{"title":"18字内直白切入角","desc":"一句话执行说明"}]}]}'
    )
    payload = {
        "model": model,
        "store": False,
        "max_output_tokens": 2400,
        "input": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
    }
    req = UrlRequest(
        "https://api.x.ai/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(req, timeout=25) as resp:
            returned = json.load(resp)
        if returned.get("status") != "completed":
            return None
        raw_text = "\n".join(
            part["text"]
            for item in returned.get("output", []) if item.get("type") == "message"
            for part in item.get("content", []) if part.get("type") == "output_text"
        ).strip()
        match = re.search(r"\{[\s\S]*\}", raw_text)
        if not match:
            return None
        parsed = json.loads(match.group(0))
        valid_acc = {a["id"] for a in accounts}
        valid_top = {int(t["topic_id"]) for t in topics}
        out: dict[tuple[int, int], dict] = {}
        per_acc_count: dict[int, int] = {}
        for entry in parsed.get("items") or []:
            aid = int(entry.get("account_id", 0))
            tid = int(entry.get("topic_id", 0))
            if aid not in valid_acc or tid not in valid_top or per_acc_count.get(aid, 0) >= 3:
                continue
            angs = [
                {"title": str(a.get("title", "")).strip()[:60], "desc": str(a.get("desc", "")).strip()[:200]}
                for a in (entry.get("angles") or [])
                if str(a.get("title", "")).strip()
            ]
            if not angs:
                continue
            out[(aid, tid)] = {
                "reason": str(entry.get("reason") or "AI 结合账号人设匹配")[:200],
                "angles": angs[:3],
            }
            per_acc_count[aid] = per_acc_count.get(aid, 0) + 1
        return out or None
    except Exception:
        return None


def freshness_label(topic: dict, snapshot_id: int) -> str:
    try:
        seen_ts = datetime.fromisoformat(topic["last_seen_at"]).timestamp()
        hours = max(0, int(round((snapshot_id - seen_ts) / 3600)))
    except Exception:
        hours = 0
    prefix = "实时" if topic["pool"] == "hot" else "常青"
    age = "当前在榜" if topic.get("in_board") or hours == 0 else f"{hours}h前"
    return f"{prefix} · {age} · 热度{topic['heat_score']}"


def topic_summary_and_source(archive: HotspotArchive, topic: dict, snapshot_id: int) -> tuple[str, str]:
    signals = topic.get("signals") or []
    source = " / ".join(dict.fromkeys(s.get("label") or s.get("platform", "") for s in signals[:3])) or "跨平台热榜"
    evidence = archive.topic_evidence(int(topic["topic_id"]), snapshot_id)
    summaries = [row["summary"].strip() for row in evidence if (row.get("summary") or "").strip()]
    if summaries:
        summary = summaries[0][:220]
    elif signals:
        summary = "；".join(f"{s.get('label') or s.get('platform')}第{s['rank']}名《{s['title']}》" for s in signals[:3])
    else:
        summary = topic["title"]
    return source, summary


def build_choice_option(archive: HotspotArchive, row: dict, selected_angle: dict) -> dict:
    track: Track = row["track"]
    evidence = archive.topic_evidence(int(row["topic_id"]), int(row["snapshot_id"]))
    desc = selected_angle.get("desc") or row["reason"]
    direction, category = normalize_direction_and_category(
        track, selected_angle.get("direction"), selected_angle.get("category"),
        selected_angle["title"], desc, row["topic_title"],
    )
    option_id = f"dispatch:{row['id']}"
    return {
        "option_id": option_id,
        "topic_id": int(row["topic_id"]),
        "track": track,
        "topic_title": row["topic_title"],
        "direction": direction,
        "category": category,
        "angle": selected_angle["title"],
        "question": desc,
        "reason": desc,
        "audience": {"ai": "关注 AI 的观众", "insurance": "正在办理健康险相关事项的家属", "health": "关注健康的读者"}[track],
        "format": "图文或口播",
        "evidence": evidence,
        "origin": "dispatch",
    }


def upsert_claim_for_dispatch(
    db,
    desk: EditorialDesk,
    archive: HotspotArchive,
    actor: dict,
    dispatch_row: dict,
    account_owner_id: int,
    content_type: str,
) -> int:
    angles = json.loads(dispatch_row["angles_json"])
    idx = min(max(0, int(dispatch_row["selected_idx"])), len(angles) - 1)
    option = build_choice_option(archive, dispatch_row, angles[idx])
    now = time.time()

    choice = db.execute("""
        INSERT INTO desk_choices(account_id, topic_id, track, direction, option_id, topic_title, angle, details,
                                 run_id, result_index, selected_at, active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        ON CONFLICT(account_id, option_id) DO UPDATE SET
            active = 1,
            track = excluded.track,
            direction = excluded.direction,
            angle = excluded.angle,
            details = excluded.details,
            run_id = excluded.run_id,
            result_index = excluded.result_index
        RETURNING id
    """, (
        account_owner_id,
        option["topic_id"],
        option["track"],
        option["direction"],
        option["option_id"],
        option["topic_title"],
        option["angle"],
        json.dumps(option, ensure_ascii=False),
        angles[idx].get("run_id"),
        angles[idx].get("result_index"),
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
    """, (choice_id, int(dispatch_row["publishing_account_id"]), content_type, now, now))
    desk.activity(db, actor["id"], "claim", choice_id)
    return choice_id


def hotspot_dispatch_router(desk: EditorialDesk, account_dep, editor_dep) -> APIRouter:
    router = APIRouter(prefix="/dispatch")
    refresh_lock = threading.Lock()

    with desk.archive.connect() as db:
        db.executescript(SCHEMA)

    def load_day_overrides(db, day_key: str) -> dict[int, str]:
        return {
            int(r["topic_id"]): r["pool_override"]
            for r in db.execute(
                "SELECT topic_id, pool_override FROM desk_topic_overrides WHERE day_key = ?",
                (day_key,),
            ).fetchall()
        }

    def authorize_account(db, actor: dict, publishing_account_id: int) -> dict:
        row = db.execute("""
            SELECT id, owner_id, platform, name, positioning, active
            FROM desk_publishing_accounts
            WHERE id = ? AND active = 1
        """, (publishing_account_id,)).fetchone()
        if not row:
            raise DeskError("找不到正在使用的发布账号", 404)
        if actor["role"] == "agent" and row["owner_id"] != actor["id"]:
            raise DeskError("只能操作自己名下的发布账号", 403)
        return dict(row)

    def ensure_day_dispatches(
        day_key: str,
        snapshot_id: int,
        accounts: list[dict],
        topics: list[dict],
        overrides: dict[int, str],
        *,
        replace_ai: bool = False,
    ) -> int:
        if not accounts or not topics:
            return 0

        with desk.archive.connect() as db:
            rows_by_acc: dict[int, list[dict]] = {}
            for row in db.execute(
                "SELECT id, publishing_account_id, topic_id, snapshot_id, state "
                "FROM desk_account_dispatches WHERE day_key = ?",
                (day_key,),
            ):
                rows_by_acc.setdefault(int(row["publishing_account_id"]), []).append(dict(row))

        stale_ids: list[int] = []
        to_insert: list[tuple] = []
        now = time.time()

        for acc in accounts:
            aid = int(acc["id"])
            acc_rows = rows_by_acc.get(aid, [])
            if not acc_rows:
                # Account not yet initialized for this day -> seed up to 3 recommendations
                slots_to_fill = 3
                excluded_topics: set[int] = set()
            else:
                acc_stale = [
                    int(r["id"])
                    for r in acc_rows
                    if r["state"] == "ai"
                    and (
                        replace_ai
                        or int(r["snapshot_id"]) != snapshot_id
                        or overrides.get(int(r["topic_id"])) == "dismissed"
                    )
                ]
                if not acc_stale:
                    # Respect existing state (including slots emptied via user 'removed' action)
                    continue
                stale_ids.extend(acc_stale)
                stale_set = set(acc_stale)
                kept_rows = [r for r in acc_rows if int(r["id"]) not in stale_set]
                active_kept = [r for r in kept_rows if r["state"] != "removed"]
                removed_count = sum(1 for r in kept_rows if r["state"] == "removed")
                max_desired = max(0, 3 - removed_count) if not replace_ai else 3
                slots_to_fill = max(0, min(3 - len(active_kept), max_desired - len(active_kept)))
                excluded_topics = {int(r["topic_id"]) for r in kept_rows}

            if slots_to_fill <= 0:
                continue

            acc_track = infer_account_track(acc["positioning"])
            kws = keywords_from_positioning(acc["positioning"])
            ranked_all = rank_candidates_for_account(acc, acc_track, kws, topics)
            candidates = [t for t in ranked_all if int(t["topic_id"]) not in excluded_topics][:slots_to_fill]

            for topic in candidates[:slots_to_fill]:
                angles, reason = build_angles_for_account(desk.archive, acc, topic, snapshot_id, acc_track)
                to_insert.append((
                    day_key, aid, int(topic["topic_id"]), snapshot_id, acc_track, topic["pool"],
                    topic["title"], short_topic_name(topic["title"]), 0,
                    json.dumps(angles, ensure_ascii=False), reason, "ai", "rule", now,
                ))

        if stale_ids or to_insert:
            with desk.write() as db:
                if stale_ids:
                    db.execute(
                        "DELETE FROM desk_account_dispatches WHERE id IN (SELECT value FROM json_each(?)) AND state = 'ai'",
                        (json.dumps(stale_ids),),
                    )
                if to_insert:
                    db.executemany("""
                        INSERT INTO desk_account_dispatches(
                            day_key, publishing_account_id, topic_id, snapshot_id, track, pool,
                            topic_title, short_title, selected_idx, angles_json, reason, state, origin, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(day_key, publishing_account_id, topic_id) DO NOTHING
                    """, to_insert)
        return len(to_insert)

    @router.get("")
    def get_dispatch(day: Literal["today", "yesterday"] = "today", actor: dict = Depends(account_dep)):
        now_ts = time.time()
        day_key, start_ts, end_ts, is_today = resolve_day_window(day, now_ts)
        snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)

        with desk.archive.connect() as db:
            accounts = [dict(r) for r in db.execute("""
                SELECT p.id, p.owner_id, a.display_name AS owner_name, p.platform, p.name, p.positioning
                FROM desk_publishing_accounts p
                JOIN desk_accounts a ON a.id = p.owner_id
                WHERE p.active = 1
                ORDER BY p.id
            """).fetchall()]
            overrides = load_day_overrides(db, day_key)

        topics = collect_merged_topics(desk.archive, snapshot_id, overrides) if snapshot_id is not None else []
        if snapshot_id is not None and topics and accounts:
            ensure_day_dispatches(day_key, snapshot_id, accounts, topics, overrides)

        topic_meta: dict[int, dict] = {}
        for t in topics:
            tid = int(t["topic_id"])
            src, summ = topic_summary_and_source(desk.archive, t, snapshot_id) if snapshot_id else ("热榜", t["title"])
            topic_meta[tid] = {
                "topic_id": tid,
                "pool": t["pool"],
                "title": t["title"],
                "short_title": short_topic_name(t["title"]),
                "heat_score": t["heat_score"],
                "freshness": freshness_label(t, snapshot_id) if snapshot_id else t["pool"],
                "source": src,
                "summary": summ,
                "assigned_count": 0,
            }

        with desk.archive.connect() as db:
            dispatch_rows = [dict(r) for r in db.execute("""
                SELECT * FROM desk_account_dispatches
                WHERE day_key = ? AND state != 'removed'
                ORDER BY id ASC
            """, (day_key,)).fetchall()]

        picks_by_acc: dict[int, list[dict]] = {int(a["id"]): [] for a in accounts}
        for drow in dispatch_rows:
            aid = int(drow["publishing_account_id"])
            tid = int(drow["topic_id"])
            if aid not in picks_by_acc:
                continue
            if overrides.get(tid) == "dismissed" and drow["state"] == "ai":
                continue
            angles = json.loads(drow["angles_json"])
            sel = min(max(0, int(drow["selected_idx"])), max(0, len(angles) - 1))
            item = {
                "id": drow["id"],
                "publishing_account_id": aid,
                "topic_id": tid,
                "snapshot_id": drow["snapshot_id"],
                "track": drow["track"],
                "pool": overrides.get(tid) if overrides.get(tid) in ("hot", "evergreen") else drow["pool"],
                "topic_title": drow["topic_title"],
                "short_title": drow["short_title"],
                "selected_idx": sel,
                "angles": angles,
                "reason": drow["reason"],
                "state": drow["state"],
                "choice_id": drow["choice_id"],
                "draft_id": drow["draft_id"],
                "origin": drow["origin"],
            }
            picks_by_acc[aid].append(item)

        can_edit_pool = actor["role"] in ("editor", "admin")
        accounts_out = []
        for acc in accounts:
            aid = int(acc["id"])
            can_write = can_edit_pool or (acc["owner_id"] == actor["id"])
            acc_picks = sorted(
                picks_by_acc.get(aid, []),
                key=lambda p: (
                    0 if p["state"] in ("drafted", "confirmed") else 1,
                    0 if p["pool"] == "hot" else 1,
                    p["id"],
                ),
            )[:3]
            for pick in acc_picks:
                ptid = pick["topic_id"]
                if ptid in topic_meta:
                    topic_meta[ptid]["assigned_count"] += 1
            accounts_out.append({
                "id": aid,
                "name": acc["name"],
                "platform": acc["platform"],
                "owner_id": acc["owner_id"],
                "owner_name": acc["owner_name"],
                "positioning": acc["positioning"],
                "can_write": can_write,
                "picks": acc_picks,
            })

        all_hot = [m for m in topic_meta.values() if m["pool"] == "hot"]
        top_hot_ids = {m["topic_id"] for m in all_hot[:8]}
        hot_pool = all_hot[:8] + [m for m in all_hot[8:] if m["assigned_count"] > 0 and m["topic_id"] not in top_hot_ids]
        hot_pool = hot_pool[:16]
        evergreen_pool = [m for m in topic_meta.values() if m["pool"] == "evergreen"][:12]

        return {
            "day": day,
            "day_key": day_key,
            "snapshot_id": snapshot_id,
            "snapshot_at": iso(snapshot_id) if snapshot_id else None,
            "can_manage_pool": can_edit_pool,
            "hot_pool": hot_pool,
            "evergreen_pool": evergreen_pool,
            "accounts": accounts_out,
        }

    @router.put("/topics/{topic_id}/pool")
    def update_topic_pool(topic_id: PositiveID, body: TopicPoolInput, actor: dict = Depends(editor_dep)):
        now = time.time()
        day_key, start_ts, end_ts, is_today = resolve_day_window(body.day, now)
        with desk.write() as db:
            db.execute("""
                INSERT INTO desk_topic_overrides(day_key, topic_id, pool_override, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(day_key, topic_id) DO UPDATE SET
                    pool_override = excluded.pool_override,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
            """, (day_key, topic_id, body.pool, actor["id"], now))
            if body.pool == "dismissed":
                db.execute("""
                    DELETE FROM desk_account_dispatches
                    WHERE day_key = ? AND topic_id = ? AND state = 'ai'
                """, (day_key, topic_id))
            else:
                db.execute("""
                    UPDATE desk_account_dispatches SET pool = ?, updated_at = ?
                    WHERE day_key = ? AND topic_id = ? AND state != 'removed'
                """, (body.pool, now, day_key, topic_id))
            desk.activity(db, actor["id"], f"topic_pool_{body.pool}", topic_id)

        snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)
        if snapshot_id is not None:
            with desk.archive.connect() as db:
                accounts = [dict(r) for r in db.execute(
                    "SELECT id, owner_id, platform, name, positioning FROM desk_publishing_accounts WHERE active = 1 ORDER BY id"
                ).fetchall()]
                overrides = load_day_overrides(db, day_key)
            topics = collect_merged_topics(desk.archive, snapshot_id, overrides)
            if topics and accounts:
                ensure_day_dispatches(day_key, snapshot_id, accounts, topics, overrides, replace_ai=True)

        return {"topic_id": topic_id, "pool": body.pool, "day_key": day_key}

    @router.post("/refresh")
    def refresh_dispatches(body: DispatchRefreshInput, actor: dict = Depends(editor_dep)):
        if not refresh_lock.acquire(blocking=False):
            raise DeskError("正在刷新推荐，请稍后再试", 409)
        try:
            now_ts = time.time()
            day_key, start_ts, end_ts, is_today = resolve_day_window(body.day, now_ts)
            snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)
            if snapshot_id is None:
                return {"refreshed": 0, "generator": "empty", "snapshot_id": None}

            with desk.archive.connect() as db:
                accounts = [dict(r) for r in db.execute("""
                    SELECT id, owner_id, platform, name, positioning
                    FROM desk_publishing_accounts WHERE active = 1 ORDER BY id
                """).fetchall()]
                overrides = load_day_overrides(db, day_key)

            topics = collect_merged_topics(desk.archive, snapshot_id, overrides)
            if not topics or not accounts:
                return {"refreshed": 0, "generator": "empty", "snapshot_id": snapshot_id}

            grok_map = try_grok_account_angles(accounts, topics) if body.use_grok else None
            generator = "grok" if grok_map else "rule"
            topic_lookup = {int(t["topic_id"]): t for t in topics}

            with desk.write() as db:
                db.execute("DELETE FROM desk_account_dispatches WHERE day_key = ? AND state = 'ai'", (day_key,))
                excluded_by_acc: dict[int, set[int]] = {}
                active_cnt_by_acc: dict[int, int] = {}
                for r in db.execute(
                    "SELECT publishing_account_id, topic_id, state FROM desk_account_dispatches WHERE day_key = ?",
                    (day_key,),
                ):
                    aid_r = int(r["publishing_account_id"])
                    excluded_by_acc.setdefault(aid_r, set()).add(int(r["topic_id"]))
                    if r["state"] != "removed":
                        active_cnt_by_acc[aid_r] = active_cnt_by_acc.get(aid_r, 0) + 1

                inserted = 0
                now = time.time()
                for acc in accounts:
                    aid = int(acc["id"])
                    excluded = set(excluded_by_acc.get(aid, set()))
                    active_cnt = active_cnt_by_acc.get(aid, 0)
                    acc_track = infer_account_track(acc["positioning"])

                    if grok_map:
                        for (ga_id, gt_id), gdata in grok_map.items():
                            if ga_id != aid or gt_id in excluded or active_cnt >= 3:
                                continue
                            t = topic_lookup.get(gt_id)
                            if not t:
                                continue
                            normalized_angles = []
                            for ga_item in gdata["angles"]:
                                d_norm, c_norm = normalize_direction_and_category(
                                    acc_track, None, None, ga_item["title"], ga_item.get("desc", ""), t["title"],
                                )
                                normalized_angles.append({
                                    "title": ga_item["title"],
                                    "desc": ga_item.get("desc", ""),
                                    "direction": d_norm,
                                    "category": c_norm,
                                })
                            db.execute("""
                                INSERT INTO desk_account_dispatches(
                                    day_key, publishing_account_id, topic_id, snapshot_id, track, pool,
                                    topic_title, short_title, selected_idx, angles_json, reason, state, origin, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'ai', 'grok', ?)
                                ON CONFLICT(day_key, publishing_account_id, topic_id) DO NOTHING
                            """, (
                                day_key, aid, gt_id, snapshot_id, acc_track, t["pool"],
                                t["title"], short_topic_name(t["title"]),
                                json.dumps(normalized_angles, ensure_ascii=False), gdata["reason"], now,
                            ))
                            excluded.add(gt_id)
                            active_cnt += 1
                            inserted += 1

                    if active_cnt < 3:
                        kws = keywords_from_positioning(acc["positioning"])
                        for t in rank_candidates_for_account(acc, acc_track, kws, topics):
                            tid = int(t["topic_id"])
                            if tid in excluded:
                                continue
                            angles, reason = build_angles_for_account(desk.archive, acc, t, snapshot_id, acc_track)
                            db.execute("""
                                INSERT INTO desk_account_dispatches(
                                    day_key, publishing_account_id, topic_id, snapshot_id, track, pool,
                                    topic_title, short_title, selected_idx, angles_json, reason, state, origin, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'ai', 'rule', ?)
                                ON CONFLICT(day_key, publishing_account_id, topic_id) DO NOTHING
                            """, (
                                day_key, aid, tid, snapshot_id, acc_track, t["pool"],
                                t["title"], short_topic_name(t["title"]),
                                json.dumps(angles, ensure_ascii=False), reason, now,
                            ))
                            excluded.add(tid)
                            active_cnt += 1
                            inserted += 1
                            if active_cnt >= 3:
                                break

                desk.activity(db, actor["id"], "dispatch_refresh")
            return {"refreshed": inserted, "generator": generator, "snapshot_id": snapshot_id}
        finally:
            refresh_lock.release()

    @router.post("/items", status_code=201)
    def add_dispatch_item(body: DispatchAddInput, actor: dict = Depends(account_dep)):
        now_ts = time.time()
        day_key, start_ts, end_ts, is_today = resolve_day_window(body.day, now_ts)
        snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)
        if snapshot_id is None:
            raise DeskError("当前没有可用的榜单快照", 409)

        with desk.archive.connect() as db:
            acc = authorize_account(db, actor, body.publishing_account_id)
            overrides = load_day_overrides(db, day_key)

        topics = collect_merged_topics(desk.archive, snapshot_id, overrides)
        topic = next((t for t in topics if int(t["topic_id"]) == body.topic_id), None)
        if not topic:
            evidence = desk.archive.topic_evidence(body.topic_id, snapshot_id)
            if not evidence:
                raise DeskError("找不到该热点话题", 404)
            topic = {
                "topic_id": body.topic_id,
                "title": evidence[0]["title"],
                "pool": overrides.get(body.topic_id) if overrides.get(body.topic_id) in ("hot", "evergreen") else "hot",
                "heat_score": 50.0,
                "grok_angles": [],
                "tracks": ["health"],
            }

        acc_track = infer_account_track(acc["positioning"])
        angles, reason = build_angles_for_account(desk.archive, acc, topic, snapshot_id, acc_track)

        with desk.write() as db:
            acc = authorize_account(db, actor, body.publishing_account_id)
            now = time.time()

            other_active = db.execute("""
                SELECT id, state, pool FROM desk_account_dispatches
                WHERE day_key = ? AND publishing_account_id = ? AND topic_id != ? AND state != 'removed'
                ORDER BY CASE WHEN state = 'ai' THEN 0 ELSE 1 END,
                         CASE WHEN pool = 'evergreen' THEN 0 ELSE 1 END,
                         id DESC
            """, (day_key, acc["id"], body.topic_id)).fetchall()
            locked_cnt = sum(1 for r in other_active if r["state"] in ("confirmed", "drafted"))
            if locked_cnt >= 3:
                raise DeskError("该账号当日已锁满 3 条选题，请先移出一条再添加", 409)
            if len(other_active) >= 3:
                excess = len(other_active) - 2
                evict_ids = [int(r["id"]) for r in other_active if r["state"] == "ai"][:excess]
                if evict_ids:
                    db.execute(
                        "UPDATE desk_account_dispatches SET state = 'removed', updated_at = ? "
                        "WHERE id IN (SELECT value FROM json_each(?))",
                        (now, json.dumps(evict_ids)),
                    )

            row = db.execute("""
                INSERT INTO desk_account_dispatches(
                    day_key, publishing_account_id, topic_id, snapshot_id, track, pool,
                    topic_title, short_title, selected_idx, angles_json, reason, state, origin, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'confirmed', 'manual', ?)
                ON CONFLICT(day_key, publishing_account_id, topic_id) DO UPDATE SET
                    selected_idx = CASE
                        WHEN desk_account_dispatches.state = 'removed' THEN 0
                        ELSE desk_account_dispatches.selected_idx
                    END,
                    angles_json = CASE
                        WHEN desk_account_dispatches.state = 'removed' THEN excluded.angles_json
                        ELSE desk_account_dispatches.angles_json
                    END,
                    reason = CASE
                        WHEN desk_account_dispatches.state = 'removed' THEN excluded.reason
                        ELSE desk_account_dispatches.reason
                    END,
                    origin = CASE
                        WHEN desk_account_dispatches.state = 'removed' THEN 'manual'
                        ELSE desk_account_dispatches.origin
                    END,
                    state = CASE
                        WHEN desk_account_dispatches.state = 'drafted' THEN 'drafted'
                        ELSE 'confirmed'
                    END,
                    updated_at = excluded.updated_at
                RETURNING *
            """, (
                day_key, acc["id"], body.topic_id, snapshot_id, acc_track, topic["pool"],
                topic["title"], short_topic_name(topic["title"]),
                json.dumps(angles, ensure_ascii=False), f"人工补充：{reason}", now,
            )).fetchone()
            choice_id = upsert_claim_for_dispatch(
                db, desk, desk.archive, actor, dict(row), int(acc["owner_id"]), body.content_type,
            )
            db.execute("UPDATE desk_account_dispatches SET choice_id = ? WHERE id = ?", (choice_id, row["id"]))
        return {"id": row["id"], "choice_id": choice_id, "state": row["state"]}

    @router.put("/items/{item_id}")
    def update_dispatch_item(item_id: PositiveID, body: DispatchUpdateInput, actor: dict = Depends(account_dep)):
        with desk.write() as db:
            row = db.execute(
                "SELECT * FROM desk_account_dispatches WHERE id = ? AND state != 'removed'",
                (item_id,),
            ).fetchone()
            if not row:
                raise DeskError("找不到这条推荐记录", 404)
            acc = authorize_account(db, actor, int(row["publishing_account_id"]))
            if row["state"] == "drafted":
                raise DeskError("该选题已生成初稿，请前往创作与复盘直接修改稿件", 409)

            angles = json.loads(row["angles_json"])
            selected_idx = int(row["selected_idx"])

            if body.custom_angle:
                existing_idx = next((i for i, a in enumerate(angles) if a.get("title") == body.custom_angle), None)
                if existing_idx is not None:
                    selected_idx = existing_idx
                else:
                    if len(angles) >= MAX_ANGLES_PER_ITEM:
                        raise DeskError(f"单条排期切口数量已达上限（最多 {MAX_ANGLES_PER_ITEM} 个）", 400)
                    custom_desc = "人工补充的差异化切入角度。"
                    d_norm, c_norm = normalize_direction_and_category(
                        row["track"], None, None, body.custom_angle, custom_desc, row["topic_title"],
                    )
                    angles.append({
                        "title": body.custom_angle,
                        "desc": custom_desc,
                        "direction": d_norm,
                        "category": c_norm,
                    })
                    selected_idx = len(angles) - 1
            elif body.selected_idx is not None:
                if body.selected_idx >= len(angles):
                    raise DeskError("所选切入角度超出范围", 422)
                selected_idx = body.selected_idx

            new_state = body.state if body.state is not None else row["state"]

            now = time.time()
            updated_dict = {
                **dict(row),
                "angles_json": json.dumps(angles, ensure_ascii=False),
                "selected_idx": selected_idx,
                "state": new_state,
            }
            choice_id = row["choice_id"]
            if new_state == "confirmed":
                choice_id = upsert_claim_for_dispatch(
                    db, desk, desk.archive, actor, updated_dict, int(acc["owner_id"]), body.content_type,
                )
            elif new_state == "ai" and choice_id:
                db.execute("UPDATE desk_choices SET active = 0 WHERE id = ?", (choice_id,))

            db.execute("""
                UPDATE desk_account_dispatches
                SET angles_json = ?, selected_idx = ?, state = ?, choice_id = ?, updated_at = ?
                WHERE id = ?
            """, (updated_dict["angles_json"], selected_idx, new_state, choice_id, now, item_id))

        return {"id": item_id, "selected_idx": selected_idx, "angles": angles, "state": new_state, "choice_id": choice_id}

    @router.delete("/items/{item_id}")
    def delete_dispatch_item(item_id: PositiveID, actor: dict = Depends(account_dep)):
        with desk.write() as db:
            row = db.execute(
                "SELECT * FROM desk_account_dispatches WHERE id = ? AND state != 'removed'",
                (item_id,),
            ).fetchone()
            if not row:
                raise DeskError("找不到这条推荐记录", 404)
            authorize_account(db, actor, int(row["publishing_account_id"]))
            if row["state"] == "drafted":
                raise DeskError("该选题已生成初稿，不可从排期移出", 409)
            if row["choice_id"]:
                db.execute("UPDATE desk_choices SET active = 0 WHERE id = ?", (row["choice_id"],))
            db.execute(
                "UPDATE desk_account_dispatches SET state = 'removed', choice_id = NULL, updated_at = ? WHERE id = ?",
                (time.time(), item_id),
            )
            desk.activity(db, actor["id"], "dispatch_remove", item_id)
        return {"deleted": item_id}

    @router.post("/items/{item_id}/draft")
    def create_dispatch_draft(item_id: PositiveID, body: DispatchDraftInput, actor: dict = Depends(account_dep)):
        with desk.write() as db:
            row = db.execute(
                "SELECT * FROM desk_account_dispatches WHERE id = ? AND state != 'removed'",
                (item_id,),
            ).fetchone()
            if not row:
                raise DeskError("找不到这条推荐记录", 404)
            acc = authorize_account(db, actor, int(row["publishing_account_id"]))
            drow = dict(row)
            choice_id = upsert_claim_for_dispatch(
                db, desk, desk.archive, actor, drow, int(acc["owner_id"]), body.content_type,
            )
            existing = db.execute(
                "SELECT id FROM desk_drafts WHERE choice_id = ? AND kind = ?",
                (choice_id, body.kind),
            ).fetchone()
            if existing:
                draft_id = int(existing["id"])
                db.execute("""
                    UPDATE desk_account_dispatches
                    SET state = 'drafted', choice_id = ?, draft_id = ?, updated_at = ?
                    WHERE id = ?
                """, (choice_id, draft_id, time.time(), item_id))
                return {"item_id": item_id, "choice_id": choice_id, "draft_id": draft_id, "track": drow["track"]}
            choice_row = db.execute("SELECT * FROM desk_choices WHERE id = ?", (choice_id,)).fetchone()
            references = desk.cases(db, choice_row["track"], choice_row["direction"])

        option = json.loads(choice_row["details"])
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
            db.execute("""
                UPDATE desk_account_dispatches
                SET state = 'drafted', choice_id = ?, draft_id = ?, updated_at = ?
                WHERE id = ?
            """, (choice_id, draft_id, now, item_id))

        return {"item_id": item_id, "choice_id": choice_id, "draft_id": draft_id, "track": drow["track"]}

    return router
