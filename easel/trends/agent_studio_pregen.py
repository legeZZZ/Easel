"""Branch Agency Daily Pre-Generated Ready-to-Publish Package Engine (V8 Phase 2).

Automatically prepares 1 complete finished Xiaohongshu image-text post (full V8 verified copy + 1080x1440 Dreamina cards)
before morning agency meetings for active branch publishing accounts (`org != '总部'`), while:
- Keeping Free Creation 100% intact so agency members can choose either mode;
- Auto-pausing dormant accounts (`> 5 days` without activity) to protect Dreamina quota, with `<100ms` 1-click async wake-up;
- Separating background pre-generation image tasks (`is_auto_pregen = 1`) from personal manual redraw quota, guarded by
  per-account (`<= 8`/day) and global (`HOTSPOT_PREGEN_GLOBAL_DAILY_LIMIT = 400`) circuit breakers;
- Preventing same-branch (`org`) topic & visual palette collisions across colleagues.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from difflib import SequenceMatcher
import json
import logging
import os
import re
import threading
import time
from typing import Callable

from . import agent_studio
from .agent_studio_research import (
    clean_env_labels,
    enrich_research_brief_for_angle,
    extract_positioning_core,
    match_domain_card,
    run_dual_track_research,
)
from .agent_studio_skills import (
    build_v8_angle_system_prompt,
    build_v8_post_system_prompt,
    get_recent_account_hook_categories,
    pick_palette_seed_for_account,
    select_insider_bridge_ammo,
)
from .agent_studio_verifier import DeadlineBudget, verify_and_repair_post
from .agent_studio_visual import direct_suite_visual_prompts
from .persona_onboarding import resolve_account_gene_creative_overrides
from .archive import iso
from .desk import DeskError, EditorialDesk
from .llm_client import ContentSafetyFilterError, LLMError, call_llm_json, llm_enabled_for_desk

LOGGER = logging.getLogger(__name__)

LEASE_TIMEOUT_SECONDS = 300.0
SCHEDULED_RETRY_COOLDOWN_SECONDS = 1800.0
MAX_SCHEDULED_ATTEMPTS = 2
MAX_MANUAL_ATTEMPTS = 3
MAX_AUTO_PREGEN_IMAGES_PER_ACCOUNT = 8
DEFAULT_GLOBAL_PREGEN_DAILY_LIMIT = 400
DEFAULT_DORMANT_PAUSE_DAYS = 5

_SCHEMA_READY_PATHS: set[str] = set()
_SCHEMA_LOCK = threading.Lock()
_DAILY_ACTIVITY_TOUCH_LOCK = threading.Lock()
_DAILY_ACTIVITY_TOUCHED: dict[tuple[int, str], float] = {}
_WAKEUP_THREADS_LOCK = threading.Lock()
_IN_FLIGHT_WAKEUPS: set[tuple[str, int]] = set()
_BATCH_STEP_LOCK = threading.Lock()


def dormant_pause_days() -> int:
    raw = os.getenv("HOTSPOT_PREGEN_DORMANT_DAYS", "").strip()
    if raw.isdigit():
        return max(1, min(int(raw), 60))
    return DEFAULT_DORMANT_PAUSE_DAYS


def global_pregen_daily_limit() -> int:
    raw = os.getenv("HOTSPOT_PREGEN_GLOBAL_DAILY_LIMIT", "").strip()
    if raw.isdigit():
        return max(4, min(int(raw), 5000))
    return DEFAULT_GLOBAL_PREGEN_DAILY_LIMIT


def ensure_agent_pregen_schema(desk: EditorialDesk) -> None:
    """Idempotently migrate pre-generation tables & indexes AFTER `ensure_agent_studio_schema` completes."""
    db_key = str(desk.archive.path.resolve())
    if db_key in _SCHEMA_READY_PATHS:
        return
    with _SCHEMA_LOCK:
        if db_key in _SCHEMA_READY_PATHS:
            return
        agent_studio.ensure_agent_studio_schema(desk)
        with desk.write() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS desk_agent_daily_packages (
                    id INTEGER PRIMARY KEY,
                    day_key TEXT NOT NULL,
                    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id) ON DELETE CASCADE,
                    owner_id INTEGER NOT NULL REFERENCES desk_accounts(id) ON DELETE CASCADE,
                    org TEXT NOT NULL DEFAULT '总部',
                    post_id INTEGER REFERENCES desk_agent_posts(id) ON DELETE SET NULL,
                    topic_id INTEGER,
                    topic_title TEXT NOT NULL DEFAULT '',
                    source_kind TEXT NOT NULL DEFAULT 'hotspot' CHECK(source_kind IN ('hotspot', 'question')),
                    status TEXT NOT NULL CHECK(status IN ('generating', 'ready', 'partial', 'failed')),
                    stage_text TEXT NOT NULL DEFAULT '',
                    trigger_kind TEXT NOT NULL CHECK(trigger_kind IN ('scheduled', 'manual_wakeup')),
                    attempt_count INTEGER NOT NULL DEFAULT 1,
                    fail_reason TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(day_key, publishing_account_id)
                );
                CREATE INDEX IF NOT EXISTS desk_agent_daily_packages_day_org
                    ON desk_agent_daily_packages(day_key, org, status);
                CREATE INDEX IF NOT EXISTS desk_agent_daily_packages_owner
                    ON desk_agent_daily_packages(owner_id, day_key);
                CREATE INDEX IF NOT EXISTS desk_agent_daily_packages_post
                    ON desk_agent_daily_packages(post_id);
                CREATE INDEX IF NOT EXISTS desk_activity_acc_time
                    ON desk_activity(account_id, occurred_at DESC);
                """
            )
            task_cols = {r["name"] for r in db.execute("PRAGMA table_info(desk_dreamina_tasks)").fetchall()}
            if "is_auto_pregen" not in task_cols:
                db.execute("ALTER TABLE desk_dreamina_tasks ADD COLUMN is_auto_pregen INTEGER NOT NULL DEFAULT 0")
            post_cols = {r["name"] for r in db.execute("PRAGMA table_info(desk_agent_posts)").fetchall()}
            if "is_daily_pregen" not in post_cols:
                db.execute("ALTER TABLE desk_agent_posts ADD COLUMN is_daily_pregen INTEGER NOT NULL DEFAULT 0")
        _SCHEMA_READY_PATHS.add(db_key)


def is_branch_actor_eligible(actor: dict) -> bool:
    """Dual-anchor check part 1: only non-HQ branch personnel need ready-to-publish finished packages."""
    org = (actor.get("org") or "总部").strip() or "总部"
    return org != "总部"


def is_account_daily_ready_eligible(pa_row: dict, actor_org: str) -> bool:
    """Dual-anchor check part 2: both member org and publishing account org must be branch agencies with active positioning."""
    pa_org = (pa_row.get("org") or "总部").strip() or "总部"
    clean_actor_org = (actor_org or "总部").strip() or "总部"
    if pa_org == "总部" or clean_actor_org == "总部":
        return False
    if not int(pa_row.get("active") or 0):
        return False
    return len(str(pa_row.get("positioning") or "").strip()) >= 2


def touch_daily_studio_activity(
    desk: EditorialDesk,
    account_id: int,
    *,
    action: str = "agent_studio_active",
    object_id: int | None = None,
    now: float | None = None,
) -> None:
    """Record at most 1 lightweight daily activity row per member so download-only branch users stay active in the 5d window."""
    ts = now if now is not None else time.time()
    day_key = agent_studio.shanghai_day_key(ts)
    mem_key = (int(account_id), day_key)
    with _DAILY_ACTIVITY_TOUCH_LOCK:
        if mem_key in _DAILY_ACTIVITY_TOUCHED and action == "agent_studio_active":
            return
        if len(_DAILY_ACTIVITY_TOUCHED) > 4096:
            _DAILY_ACTIVITY_TOUCHED.clear()
        _DAILY_ACTIVITY_TOUCHED[mem_key] = ts
    try:
        with desk.write() as db:
            recent = db.execute(
                "SELECT 1 FROM desk_activity WHERE account_id = ? AND occurred_at >= ? LIMIT 1",
                (int(account_id), ts - 3600.0 if action != "agent_studio_active" else ts - 18 * 3600.0),
            ).fetchone()
            if not recent or action != "agent_studio_active":
                desk.activity(db, int(account_id), action, object_id)
    except Exception as exc:
        LOGGER.debug("touch_daily_studio_activity skipped: %s", exc)


def is_publishing_account_recently_active(db, *, owner_id: int, publishing_account_id: int, pa_updated_at: float, now: float) -> bool:
    """Check whether the branch account was active within the 5-day window (desk_activity, account edit, or plugin sync)."""
    cutoff = now - dormant_pause_days() * 86400.0
    if float(pa_updated_at or 0) >= cutoff:
        return True
    act = db.execute(
        "SELECT 1 FROM desk_activity WHERE account_id = ? AND occurred_at >= ? LIMIT 1",
        (int(owner_id), cutoff),
    ).fetchone()
    if act:
        return True
    has_xhs = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_xhs_batches'"
    ).fetchone()
    if has_xhs:
        xb = db.execute(
            "SELECT 1 FROM desk_xhs_batches WHERE account_id = ? AND received_at >= ? LIMIT 1",
            (int(publishing_account_id), cutoff),
        ).fetchone()
        if xb:
            return True
    return False


def _titles_overlap(a: str, b: str) -> bool:
    ca = re.sub(r"\W+", "", (a or "").lower())
    cb = re.sub(r"\W+", "", (b or "").lower())
    if not ca or not cb:
        return False
    if ca in cb or cb in ca:
        return True
    return SequenceMatcher(None, ca, cb).ratio() > 0.55


def _select_topic_for_branch_account(
    db,
    *,
    publishing_account_id: int,
    owner_id: int,
    org: str,
    acc_name: str,
    positioning: str,
    day_key: str,
    now: float,
) -> dict:
    """Pick today's best verified hotspot (avoiding 14d self-history & same-org today collisions), or rotated evergreen topic."""
    cutoff_14d = now - 14 * 86400.0
    cutoff_30d = now - 30 * 86400.0
    cutoff_48h = now - 48 * 3600.0

    recent_self_rows = db.execute(
        """
        SELECT topic_id, source_input, selected_title, created_at
        FROM desk_agent_posts
        WHERE publishing_account_id = ? AND created_at >= ?
        """,
        (publishing_account_id, cutoff_30d),
    ).fetchall()
    used_topic_ids_14d: set[int] = set()
    recent_self_titles: list[str] = []
    for r in recent_self_rows:
        if r["topic_id"] and float(r["created_at"] or 0) >= cutoff_14d:
            used_topic_ids_14d.add(int(r["topic_id"]))
        for col in ("source_input", "selected_title"):
            val = str(r[col] or "").strip()
            if val:
                recent_self_titles.append(val)

    org_today_rows = db.execute(
        """
        SELECT p.topic_id, p.topic_title, g.selected_title
        FROM desk_agent_daily_packages p
        LEFT JOIN desk_agent_posts g ON g.id = p.post_id
        WHERE p.day_key = ? AND p.org = ? AND p.publishing_account_id != ?
          AND p.status IN ('generating', 'ready', 'partial')
        """,
        (day_key, org, publishing_account_id),
    ).fetchall()
    org_used_topic_ids: set[int] = set()
    org_used_titles: list[str] = []
    for r in org_today_rows:
        if r["topic_id"]:
            org_used_topic_ids.add(int(r["topic_id"]))
        for col in ("topic_title", "selected_title"):
            val = str(r[col] or "").strip()
            if val:
                org_used_titles.append(val)

    # Dismissed topics guard
    dismissed_ids: set[int] = set()
    has_overrides = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_topic_overrides'"
    ).fetchone()
    if has_overrides:
        for r in db.execute(
            "SELECT topic_id FROM desk_topic_overrides WHERE day_key = ? AND pool_override = 'dismissed'",
            (day_key,),
        ).fetchall():
            dismissed_ids.add(int(r["topic_id"]))

    candidates: list[dict] = []

    # Priority 1: Account-specific AI dispatch matches (`desk_ai_account_angles` joined with verified profiles/evaluations)
    has_ai_angles = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_account_angles'"
    ).fetchone()
    has_eval = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_evaluated_topics'"
    ).fetchone()
    has_prof = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_topic_profiles'"
    ).fetchone()
    has_prof_tier = False
    if has_prof:
        p_cols = {str(r[1]) for r in db.execute("PRAGMA table_info(desk_ai_topic_profiles)").fetchall()}
        has_prof_tier = "editorial_tier" in p_cols
        for vr in db.execute(
            f"SELECT topic_id FROM desk_ai_topic_profiles WHERE curated_eligible = 0{''' OR editorial_tier IN ('X', 'C')''' if has_prof_tier else ''}"
        ).fetchall():
            dismissed_ids.add(int(vr["topic_id"]))
    if has_eval:
        for er in db.execute("SELECT topic_id FROM desk_ai_evaluated_topics WHERE eligible = 0").fetchall():
            dismissed_ids.add(int(er["topic_id"]))

    curated_boost_tids: set[int] = set()
    has_curated = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_curated_topics'"
    ).fetchone()
    if has_curated:
        for cr in db.execute(
            "SELECT topic_id, member_topic_ids_json FROM desk_curated_topics WHERE active = 1 AND org IN ('总部', ?) AND selected_at >= ?",
            (org, cutoff_48h),
        ).fetchall():
            if cr["topic_id"] is not None:
                curated_boost_tids.add(int(cr["topic_id"]))
            try:
                for mid in json.loads(cr["member_topic_ids_json"] or "[]"):
                    curated_boost_tids.add(int(mid))
            except Exception:
                pass

    if has_ai_angles and has_eval:
        prof_join = "LEFT JOIN desk_ai_topic_profiles tp ON tp.topic_id = aa.topic_id" if has_prof else ""
        prof_cols = (
            ", COALESCE(tp.source_status, '') AS p_status, COALESCE(tp.what_happened, tp.one_liner, '') AS p_summary"
            if has_prof
            else ", '' AS p_status, '' AS p_summary"
        )
        rows = db.execute(
            f"""
            SELECT aa.topic_id, aa.fit_score, aa.reason, et.anchor, et.base_angle,
                   (SELECT he.title FROM hourly_entries he WHERE he.topic_id = aa.topic_id ORDER BY he.snapshot_id DESC, he.rank ASC LIMIT 1) AS raw_title
                   {prof_cols}
            FROM desk_ai_account_angles aa
            JOIN desk_ai_evaluated_topics et ON et.topic_id = aa.topic_id
            {prof_join}
            WHERE aa.publishing_account_id = ?
              AND et.eligible = 1
              AND et.evaluated_at >= ?
            ORDER BY aa.fit_score DESC, et.best_rank ASC LIMIT 16
            """,
            (publishing_account_id, cutoff_48h),
        ).fetchall()
        for r in rows:
            tid = int(r["topic_id"])
            p_st = str(r["p_status"] or "")
            if tid in dismissed_ids or tid in used_topic_ids_14d:
                continue
            if p_st in ("screened_out", "safety_filtered"):
                continue
            title = clean_env_labels(str(r["raw_title"] or "").strip())
            if not title or any(_titles_overlap(title, st) for st in recent_self_titles):
                continue
            candidates.append({
                "topic_id": tid,
                "title": title,
                "summary": clean_env_labels(str(r["p_summary"] or r["anchor"] or "").strip()),
                "account_bridge": clean_env_labels(str(r["reason"] or "").strip()),
                "score": float(r["fit_score"] or 75.0) + (18.0 if tid in curated_boost_tids else 0.0),
            })

    # Priority 2: Verified 48h `desk_ai_topic_profiles` (`native_summary` / `web_verified`)
    if not candidates and has_prof:
        pos_card = match_domain_card(positioning)
        pos_tokens = [
            tok for tok in re.split(r"[\s,，。、/·|；;：:（）()\-]+", f"{positioning} {pos_card.get('search_hint', '')}")
            if len(tok) >= 2
        ][:12]
        rows = db.execute(
            """
            SELECT tp.topic_id, tp.one_liner, tp.what_happened, tp.public_focus, tp.tracks_json,
                   (SELECT he.title FROM hourly_entries he WHERE he.topic_id = tp.topic_id ORDER BY he.snapshot_id DESC, he.rank ASC LIMIT 1) AS raw_title
            FROM desk_ai_topic_profiles tp
            WHERE tp.curated_eligible = 1
              AND tp.source_status IN ('native_summary', 'web_verified')
              AND tp.evaluated_at >= ?
            ORDER BY tp.evaluated_at DESC LIMIT 25
            """,
            (cutoff_48h,),
        ).fetchall()
        for r in rows:
            tid = int(r["topic_id"])
            if tid in dismissed_ids or tid in used_topic_ids_14d:
                continue
            tracks_txt = str(r["tracks_json"] or "")
            if '"ai"' in tracks_txt and '"health"' not in tracks_txt and '"insurance"' not in tracks_txt:
                continue
            title = clean_env_labels(str(r["raw_title"] or "").strip())
            if not title or any(_titles_overlap(title, st) for st in recent_self_titles):
                continue
            wh = clean_env_labels(str(r["what_happened"] or r["one_liner"] or "").strip())
            pf = clean_env_labels(str(r["public_focus"] or "").strip())
            full_sum = f"{wh} 舆论关注焦点：{pf}".strip() if pf else wh
            blob = f"{title} {full_sum}"
            kw_bonus = sum(3.0 for tok in pos_tokens if tok in blob)
            candidates.append({
                "topic_id": tid,
                "title": title,
                "summary": full_sum[:600],
                "account_bridge": "",
                "score": 72.0 + min(kw_bonus, 21.0) + (18.0 if tid in curated_boost_tids else 0.0),
            })
        candidates.sort(key=lambda c: c["score"], reverse=True)

    # Prefer topics NOT already taken by a colleague in the SAME org today
    if candidates:
        non_colliding = [
            c for c in candidates
            if c["topic_id"] not in org_used_topic_ids
            and not any(_titles_overlap(c["title"], ot) for ot in org_used_titles)
        ]
        chosen = non_colliding[0] if non_colliding else candidates[publishing_account_id % len(candidates)]
        return {
            "source_kind": "hotspot",
            "topic_id": chosen["topic_id"],
            "topic_title": chosen["title"],
            "news_summary": chosen["summary"],
            "account_bridge": chosen["account_bridge"],
        }

    # Priority 3: Evergreen persona-tailored topic fallback with same-org & 30d anti-collision rotation
    card = match_domain_card(positioning)
    seeds = list(card["seed_ideas"])
    exclude_all = recent_self_titles + org_used_titles

    if llm_enabled_for_desk():
        try:
            day_ord = int(datetime.strptime(day_key, "%Y-%m-%d").toordinal())
        except ValueError:
            day_ord = int(now // 86400)
        idea_payload = {
            "account_name": acc_name,
            "account_positioning": positioning,
            "is_insurance_account": card["is_insurance"],
            "variation_batch": (publishing_account_id + day_ord) % 7,
            "exclude_recent_or_colleague_topics": exclude_all[:14],
        }
        try:
            raw_ideas, _ = call_llm_json(
                agent_studio.IDEAS_SYSTEM_PROMPT,
                idea_payload,
                max_tokens=900,
                timeout=12,
                purpose="agent_studio_pregen_ideas",
                required_keys=("ideas",),
            )
            idea_list = raw_ideas.get("ideas") if isinstance(raw_ideas, dict) else []
            if isinstance(idea_list, list):
                for item in idea_list:
                    if not isinstance(item, dict):
                        continue
                    cand_t = clean_env_labels(str(item.get("title") or "").strip())[:48]
                    if len(cand_t) >= 6 and not any(_titles_overlap(cand_t, ex) for ex in exclude_all):
                        return {
                            "source_kind": "question",
                            "topic_id": None,
                            "topic_title": cand_t,
                            "news_summary": "",
                            "account_bridge": clean_env_labels(str(item.get("why_fit") or "").strip())[:80],
                        }
        except Exception as exc:
            LOGGER.info("Pregen evergreen LLM ideas fell back to rotated domain seeds: %s", exc)

    try:
        day_ord = int(datetime.strptime(day_key, "%Y-%m-%d").toordinal())
    except ValueError:
        day_ord = 1
    if seeds:
        start_idx = (publishing_account_id * 3 + day_ord) % len(seeds)
        ordered_seeds = seeds[start_idx:] + seeds[:start_idx]
        for s in ordered_seeds:
            st = clean_env_labels(str(s.get("title") or "").strip())
            if st and not any(_titles_overlap(st, ex) for ex in exclude_all):
                return {
                    "source_kind": "question",
                    "topic_id": None,
                    "topic_title": st,
                    "news_summary": "",
                    "account_bridge": clean_env_labels(str(s.get("why_fit") or "").strip()),
                }
        pick = ordered_seeds[0]
        return {
            "source_kind": "question",
            "topic_id": None,
            "topic_title": clean_env_labels(str(pick.get("title") or "日常健康与家庭体检避坑清单")),
            "news_summary": "",
            "account_bridge": clean_env_labels(str(pick.get("why_fit") or "")),
        }

    return {
        "source_kind": "question",
        "topic_id": None,
        "topic_title": f"围绕{extract_positioning_core(positioning, 14)}最实用的3条日常避坑清单",
        "news_summary": "",
        "account_bridge": "",
    }


def _try_acquire_daily_package_lease(
    desk: EditorialDesk,
    *,
    day_key: str,
    publishing_account_id: int,
    owner_id: int,
    org: str,
    trigger_kind: str,
    now: float,
) -> dict | None:
    """Atomically acquire or recover a `generating` lease for `(day_key, publishing_account_id)`."""
    max_attempts = MAX_MANUAL_ATTEMPTS if trigger_kind == "manual_wakeup" else MAX_SCHEDULED_ATTEMPTS
    stale_before = now - LEASE_TIMEOUT_SECONDS
    sched_retry_before = now - SCHEDULED_RETRY_COOLDOWN_SECONDS

    with desk.write() as db:
        # Global daily auto-pregen circuit breaker
        global_used = int(
            db.execute(
                """
                SELECT COUNT(*) AS cnt FROM desk_dreamina_tasks
                WHERE day_key = ? AND COALESCE(is_auto_pregen, 0) = 1 AND status != 'RESERVE_FAILED'
                """,
                (day_key,),
            ).fetchone()["cnt"]
            or 0
        )
        if global_used >= global_pregen_daily_limit():
            if trigger_kind == "manual_wakeup":
                raise DeskError("今日系统自动备图总配额已满，请切到「自由选题创作」手动生成", 429)
            return None

        existing = db.execute(
            "SELECT * FROM desk_agent_daily_packages WHERE day_key = ? AND publishing_account_id = ?",
            (day_key, publishing_account_id),
        ).fetchone()

        if existing is None:
            db.execute(
                """
                INSERT INTO desk_agent_daily_packages(
                    day_key, publishing_account_id, owner_id, org, status, stage_text,
                    trigger_kind, attempt_count, fail_reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'generating', '正在匹配今日对口热点与切入角度…', ?, 1, '', ?, ?)
                """,
                (day_key, publishing_account_id, owner_id, org, trigger_kind, now, now),
            )
            row = db.execute(
                "SELECT * FROM desk_agent_daily_packages WHERE day_key = ? AND publishing_account_id = ?",
                (day_key, publishing_account_id),
            ).fetchone()
            return dict(row) if row else None

        st = str(existing["status"])
        post_exists = False
        if existing["post_id"]:
            post_exists = bool(
                db.execute("SELECT 1 FROM desk_agent_posts WHERE id = ?", (int(existing["post_id"]),)).fetchone()
            )
        attempts = int(existing["attempt_count"] or 1)
        upd = float(existing["updated_at"] or 0)

        # Already generating and lease is fresh -> do not double-run
        if st == "generating" and upd >= stale_before:
            return None

        # Ready with valid post -> nothing to do
        if st == "ready" and post_exists:
            return None

        # Partial with valid post -> only manual wakeup retries remaining images/post
        if st == "partial" and post_exists and trigger_kind != "manual_wakeup":
            return None

        # Scheduled cooldown on failed attempts
        if st == "failed" and trigger_kind == "scheduled" and upd > sched_retry_before:
            return None

        if attempts >= max_attempts and not (st == "generating" and upd < stale_before):
            if trigger_kind == "manual_wakeup":
                raise DeskError("本账号今日成品包重生成次数已达上限，可直接微调现有稿件或使用自由创作", 429)
            return None

        cur = db.execute(
            """
            UPDATE desk_agent_daily_packages
            SET status = 'generating',
                stage_text = '正在匹配今日对口热点与切入角度…',
                trigger_kind = ?,
                fail_reason = '',
                attempt_count = attempt_count + 1,
                owner_id = ?,
                org = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (trigger_kind, owner_id, org, now, int(existing["id"])),
        )
        if cur.rowcount < 1:
            return None
        row = db.execute("SELECT * FROM desk_agent_daily_packages WHERE id = ?", (int(existing["id"]),)).fetchone()
        return dict(row) if row else None


def _update_package_stage(desk: EditorialDesk, package_id: int, stage_text: str) -> None:
    try:
        with desk.write() as db:
            db.execute(
                "UPDATE desk_agent_daily_packages SET stage_text = ?, updated_at = ? WHERE id = ? AND status = 'generating'",
                (stage_text[:120], time.time(), package_id),
            )
    except Exception:
        pass


def execute_daily_package_pipeline(
    desk: EditorialDesk,
    *,
    package_id: int,
    day_key: str,
    publishing_account_id: int,
    stop_event: asyncio.Event | threading.Event | None = None,
    submit_image_fn: Callable[[str, str], str] | None = None,
    query_image_fn: Callable[[str], dict] | None = None,
    image_poll_interval: float = 4.0,
    image_poll_timeout: float = 165.0,
) -> dict:
    """Execute full lock-free V8 copy + PostVerifier + VisualDirector + Dreamina 1080x1440 pipeline for 1 branch account."""
    ensure_agent_pregen_schema(desk)
    submit_fn = submit_image_fn or agent_studio.submit_dreamina_image_upstream
    query_fn = query_image_fn or agent_studio.query_dreamina_task_upstream

    def _is_stopped() -> bool:
        return bool(stop_event is not None and stop_event.is_set())

    try:
        now = time.time()
        with desk.archive.connect() as db:
            pa = db.execute(
                """
                SELECT pa.*, a.org AS owner_org, a.display_name AS owner_name,
                       COALESCE(a.disabled, 0) AS owner_disabled
                FROM desk_publishing_accounts pa
                JOIN desk_accounts a ON a.id = pa.owner_id
                WHERE pa.id = ?
                """,
                (publishing_account_id,),
            ).fetchone()
            if not pa or int(pa["owner_disabled"]) or not int(pa["active"]):
                raise DeskError("发布账号已停用或不存在", 404)

            owner_id = int(pa["owner_id"])
            org = (pa["org"] or "总部").strip() or "总部"
            acc_name = str(pa["name"] or "").strip()
            positioning = clean_env_labels(str(pa["positioning"] or "").strip())
            if not is_account_daily_ready_eligible(dict(pa), str(pa["owner_org"] or org)):
                raise DeskError("仅已填写人设定位的分支机构启用账号可生成每日成品包", 422)

            topic_choice = _select_topic_for_branch_account(
                db,
                publishing_account_id=publishing_account_id,
                owner_id=owner_id,
                org=org,
                acc_name=acc_name,
                positioning=positioning,
                day_key=day_key,
                now=now,
            )
            recent_hooks = get_recent_account_hook_categories(
                db, owner_id=owner_id, publishing_account_id=publishing_account_id
            )

        source_kind = topic_choice["source_kind"]
        topic_id = topic_choice["topic_id"]
        topic_title = topic_choice["topic_title"]
        news_summary = topic_choice["news_summary"]
        account_bridge = topic_choice["account_bridge"]

        with desk.write() as db:
            db.execute(
                "UPDATE desk_agent_daily_packages SET topic_id = ?, topic_title = ?, source_kind = ?, updated_at = ? WHERE id = ?",
                (topic_id, topic_title[:200], source_kind, time.time(), package_id),
            )

        if _is_stopped():
            raise DeskError("后台任务已停止", 503)

        # Step 1: Dual-track research + V8 Angle selection (outside SQLite locks)
        research_brief = run_dual_track_research(
            source_kind=source_kind,
            topic_text=topic_title,
            target_topic="",
            positioning=positioning,
            db_news_summary=news_summary,
            db_anchor=account_bridge,
        )
        bridge_ammo = select_insider_bridge_ammo(
            positioning=positioning,
            topic_text=topic_title,
            news_summary=news_summary[:160],
            recent_hook_types=recent_hooks,
            requested_bridge_mode="soft_8_2",
        )
        fallback_angles = agent_studio._fallback_angles(
            source_kind=source_kind,
            source_input=topic_title,
            target_topic="",
            positioning=positioning,
        )

        gene_pregen = resolve_account_gene_creative_overrides(desk, publishing_account_id)
        chosen_angle: dict
        if llm_enabled_for_desk():
            v8_angle_prompt = build_v8_angle_system_prompt(bridge_ammo)
            ang_payload = {
                "account_name": acc_name,
                "account_one_sentence_positioning": positioning,
                "persona_gene_profile": gene_pregen.get("persona_gene_profile") or None,
                "is_insurance_account": research_brief["is_insurance_account"],
                "is_food_recipe_account": research_brief.get("is_food_recipe_account", False),
                "bridge_mode": bridge_ammo["bridge_mode"],
                "source_kind": source_kind,
                "input_topic": topic_title,
                "hotspot_matched_direction": account_bridge,
                "insider_bridge_ammo": {
                    "scenario": bridge_ammo["scenario_label"],
                    "recommended_hook_category": bridge_ammo["selected_hook_label"],
                    "recommended_title_hint": bridge_ammo["selected_hook_title_hint"],
                    "verified_insider_fact": bridge_ammo["selected_hook_fact"],
                },
                "research_brief": {
                    "event_facts": research_brief["event_facts"],
                    "domain_guardrails": research_brief["domain_guardrails"],
                },
            }
            try:
                raw_ang, _ = call_llm_json(
                    v8_angle_prompt,
                    ang_payload,
                    max_tokens=2000,
                    timeout=32,
                    purpose="agent_studio_pregen_angles",
                    thinking=True,
                    reasoning_effort="low",
                    required_keys=("angles",),
                    validator=agent_studio._validate_angles_llm_output,
                )
                norm_angles = agent_studio._normalize_angles_output(
                    raw_ang.get("angles") or [],
                    fallback_list=fallback_angles,
                    allow_fallback_pad=False,
                    is_food_track=bool(research_brief.get("is_food_recipe_account")),
                )
                chosen_angle = norm_angles[0] if norm_angles else fallback_angles[0]
            except Exception as exc:
                LOGGER.warning("Pregen angles fell back to deterministic angle on %s: %s", topic_title, exc)
                chosen_angle = fallback_angles[0]
        else:
            chosen_angle = fallback_angles[0]

        locked_title = clean_env_labels(str(chosen_angle.get("draft_title") or topic_title).strip())[:30]
        _update_package_stage(desk, package_id, f"已锁定切口《{locked_title[:16]}》，正在撰写与总编审校全篇…")

        if _is_stopped():
            raise DeskError("后台任务已停止", 503)

        # Step 2: Angle deep search + V8 Post Writer + Stage 2.5 PostVerifier + Stage 3 VisualDirector (outside locks)
        budget = DeadlineBudget(58.0)
        research_brief = enrich_research_brief_for_angle(
            research_brief,
            positioning=positioning,
            confirmed_title=locked_title,
            angle_headline=str(chosen_angle.get("core_thesis") or chosen_angle.get("cover_headline") or ""),
            angle_inner_value=str(chosen_angle.get("inner_value") or ""),
            topic_text=topic_title,
        )
        food_track = agent_studio.is_food_lifestyle_track(positioning, research_brief)
        dummy_input = agent_studio.PostCreateInput(
            publishing_account_id=publishing_account_id,
            source_kind=source_kind,
            source_input=topic_title,
            topic_id=topic_id,
            selected_title=locked_title,
        )

        generator = "template-v3"
        if llm_enabled_for_desk():
            mode_instruction = (
                "这是一条热点话题。请结合 `research_brief.event_facts` 与 `research_brief.angle_facts`，"
                "严格围绕 `confirmed_title` 与 `confirmed_angle` 协同定稿：前80%给有具体换算数字/替换口令的二阶干货拿高点击收藏（P1封面严禁泄底），"
                "尾页最后1项丝滑落入买方立场内行提醒（严禁写快买保险硬广，严禁编造小票看配料表或第一人称假经历）！"
                if source_kind == "hotspot"
                else "这是围绕本账号人设定位精选的高收藏实操题，请结合 `research_brief.angle_facts` 与买方内行认知差写出高密度图文卡！"
            )
            v8_post_prompt = build_v8_post_system_prompt(bridge_ammo)
            post_payload = {
                "account_name": acc_name,
                "account_positioning": positioning,
                "persona_gene_profile": gene_pregen.get("persona_gene_profile") or None,
                "is_insurance_account": research_brief["is_insurance_account"],
                "is_food_recipe_account": food_track,
                "bridge_mode": bridge_ammo["bridge_mode"],
                "creation_mode": source_kind,
                "mode_guidance": mode_instruction,
                "input_material": topic_title,
                "target_new_topic": "",
                "extra_requirement": "",
                "visual_photography_style": agent_studio.VISUAL_STYLES["warm_desk"]["label"],
                "confirmed_angle": chosen_angle,
                "confirmed_title": locked_title,
                "insider_bridge_ammo": {
                    "hook_label": bridge_ammo["selected_hook_label"],
                    "hook_title_hint": bridge_ammo["selected_hook_title_hint"],
                    "verified_insider_fact": bridge_ammo["selected_hook_fact"],
                },
                "research_brief": {
                    "event_facts": research_brief["event_facts"],
                    "angle_facts": research_brief.get("angle_facts") or [],
                    "domain_guardrails": research_brief["domain_guardrails"],
                },
            }
            raw_post, used_model = call_llm_json(
                v8_post_prompt,
                post_payload,
                max_tokens=4400,
                timeout=42,
                purpose="agent_studio_pregen_post",
                thinking=True,
                reasoning_effort="low",
                required_keys=("cards", "caption_body"),
                validator=agent_studio._validate_post_llm_output,
            )
            generator = used_model
            titles = [
                agent_studio._trim_complete_phrase(clean_env_labels(str(t).strip()), 30)
                for t in (raw_post.get("title_options") if isinstance(raw_post.get("title_options"), list) else [])
                if str(t).strip()
            ][:5] or [locked_title]
            tags = [
                clean_env_labels(str(h).strip().lstrip("#"))[:20]
                for h in (raw_post.get("hashtags") if isinstance(raw_post.get("hashtags"), list) else [])
                if str(h).strip().lstrip("#")
            ][:8] or [extract_positioning_core(positioning, 10), "实用避坑清单"]
            first_cmt = clean_env_labels(str(raw_post.get("first_comment") or "").strip())[:450]
            built = {
                "title_options": titles,
                "cards": raw_post["cards"],
                "caption_body": clean_env_labels(str(raw_post.get("caption_body") or "").strip())[:4500],
                "hashtags": tags,
                "first_comment": first_cmt or f"关于「{locked_title}」，你或家里人平时最常选哪种做法？",
            }
        else:
            built = agent_studio._fallback_post(dummy_input, positioning, acc_name)

        built, verifier_report = verify_and_repair_post(
            built,
            positioning=positioning,
            topic_text=topic_title,
            bridge_ammo=bridge_ammo,
            user_context=topic_title,
            budget=budget,
            llm_enabled=llm_enabled_for_desk(),
            llm_caller=call_llm_json,
        )
        title_options = list(built["title_options"])
        if locked_title and not verifier_report.get("title_patched"):
            title_options = [locked_title] + [t for t in title_options if t != locked_title]
        selected_title = title_options[0]

        cards = agent_studio._normalize_generated_cards(
            built["cards"],
            "warm_desk",
            topic_subject=selected_title,
            is_food_track=food_track,
        )
        use_lifestyle_palette = (
            not research_brief.get("is_insurance_account")
            or bridge_ammo.get("bridge_mode") != "direct_5_5"
        )
        palette_seed = (
            gene_pregen.get("palette_seed")
            or (
                pick_palette_seed_for_account(publishing_account_id, org, positioning)
                if use_lifestyle_palette
                else None
            )
        )
        suite_style_spec, cards = direct_suite_visual_prompts(
            cards,
            positioning=positioning,
            post_title=selected_title,
            core_thesis=str(chosen_angle.get("core_thesis") or chosen_angle.get("inner_value") or ""),
            is_food_track=food_track,
            is_insurance=bool(research_brief.get("is_insurance_account")),
            palette_seed=palette_seed,
            skip_llm_director=(budget.elapsed > 46.0),
            llm_enabled=llm_enabled_for_desk(),
            llm_caller=call_llm_json,
        )

        # Persist post inside short transaction (strictly using 'hotspot' or 'question' for source_kind!)
        save_ts = time.time()
        clean_research = agent_studio._sanitize_research_brief_for_client(research_brief)
        with desk.write() as db:
            cur = db.execute(
                """
                INSERT INTO desk_agent_posts(
                    owner_id, org, persona_id, publishing_account_id, positioning_snapshot, angle_json, research_json, target_topic,
                    suite_style_json, bridge_hook_type, bridge_mode, verifier_report_json, is_daily_pregen,
                    source_kind, source_input, topic_id, visual_style,
                    selected_title, title_options_json, cards_json, caption_body, hashtags_json,
                    first_comment, generator, revision, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, '', ?, ?, ?, ?, 1, ?, ?, ?, 'warm_desk', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    owner_id,
                    org,
                    publishing_account_id,
                    positioning,
                    json.dumps(chosen_angle, ensure_ascii=False),
                    json.dumps(clean_research, ensure_ascii=False),
                    json.dumps(suite_style_spec, ensure_ascii=False),
                    str(bridge_ammo["selected_hook_category"]),
                    str(bridge_ammo["bridge_mode"]),
                    json.dumps(verifier_report, ensure_ascii=False),
                    source_kind,
                    topic_title,
                    topic_id,
                    selected_title,
                    json.dumps(title_options, ensure_ascii=False),
                    json.dumps(cards, ensure_ascii=False),
                    built["caption_body"],
                    json.dumps(built["hashtags"], ensure_ascii=False),
                    built["first_comment"],
                    generator,
                    save_ts,
                    save_ts,
                ),
            )
            post_id = int(cur.lastrowid)
            db.execute(
                "UPDATE desk_agent_daily_packages SET post_id = ?, stage_text = ?, updated_at = ? WHERE id = ?",
                (post_id, f"文案定稿完成，正在渲染全套 {len(cards)} 张高清配图…", save_ts, package_id),
            )

        # Step 3: Reserve & submit Dreamina 1080x1440 tasks (`is_auto_pregen = 1`, guarded by per-account <= 8/day cap)
        size_str = agent_studio.dreamina_image_size()
        pending_tasks: dict[int, tuple[int, str]] = {}  # page_no -> (reservation_id, upstream_task_id)

        for idx, c in enumerate(cards):
            if _is_stopped():
                break
            pno = int(c["page_no"])
            prompt_str = str(c.get("image_prompt") or "")
            res_ts = time.time()
            with desk.write() as db:
                acc_auto_used = int(
                    db.execute(
                        """
                        SELECT COUNT(*) AS cnt FROM desk_dreamina_tasks t
                        JOIN desk_agent_posts g ON g.id = t.post_id
                        WHERE g.publishing_account_id = ? AND t.day_key = ?
                          AND COALESCE(t.is_auto_pregen, 0) = 1 AND t.status != 'RESERVE_FAILED'
                        """,
                        (publishing_account_id, day_key),
                    ).fetchone()["cnt"]
                    or 0
                )
                global_auto_used = int(
                    db.execute(
                        """
                        SELECT COUNT(*) AS cnt FROM desk_dreamina_tasks
                        WHERE day_key = ? AND COALESCE(is_auto_pregen, 0) = 1 AND status != 'RESERVE_FAILED'
                        """,
                        (day_key,),
                    ).fetchone()["cnt"]
                    or 0
                )
                if acc_auto_used >= MAX_AUTO_PREGEN_IMAGES_PER_ACCOUNT or global_auto_used >= global_pregen_daily_limit():
                    break
                rcur = db.execute(
                    """
                    INSERT INTO desk_dreamina_tasks(
                        task_id, account_id, org, day_key, post_id, page_no, prompt, size,
                        status, is_auto_pregen, created_at, updated_at
                    ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, 'RESERVING', 1, ?, ?)
                    """,
                    (owner_id, org, day_key, post_id, pno, prompt_str, size_str, res_ts, res_ts),
                )
                res_id = int(rcur.lastrowid)

            if idx > 0 and image_poll_interval >= 1.0:
                time.sleep(0.25)

            try:
                up_tid = submit_fn(prompt_str, size_str)
            except Exception as exc:
                fail_msg = exc.args[0] if isinstance(exc, DeskError) and exc.args else "配图服务暂忙"
                with desk.write() as db:
                    db.execute(
                        "UPDATE desk_dreamina_tasks SET status = 'RESERVE_FAILED', fail_reason = ?, updated_at = ? WHERE id = ?",
                        (str(fail_msg)[:160], time.time(), res_id),
                    )
                    c["image_status"] = "failed"
                    c["fail_reason"] = str(fail_msg)[:160]
                    db.execute(
                        "UPDATE desk_agent_posts SET cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                        (json.dumps(cards, ensure_ascii=False), time.time(), post_id),
                    )
                continue

            sub_ts = time.time()
            c["active_reservation_id"] = res_id
            c["active_task_id"] = up_tid
            c["image_status"] = "processing"
            c["fail_reason"] = ""
            with desk.write() as db:
                db.execute(
                    "UPDATE desk_dreamina_tasks SET task_id = ?, status = 'PROCESSING', updated_at = ? WHERE id = ?",
                    (up_tid, sub_ts, res_id),
                )
                db.execute(
                    "UPDATE desk_agent_posts SET cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                    (json.dumps(cards, ensure_ascii=False), sub_ts, post_id),
                )
            pending_tasks[pno] = (res_id, up_tid)

        # Poll submitted tasks outside SQLite locks
        t_poll0 = time.time()
        total_cards = len(cards)
        while pending_tasks and not _is_stopped() and (time.time() - t_poll0) < image_poll_timeout:
            if stop_event is not None and isinstance(stop_event, threading.Event):
                if stop_event.wait(timeout=image_poll_interval):
                    break
            else:
                time.sleep(image_poll_interval)
            if _is_stopped():
                break

            changed_cards = False
            for pno in list(pending_tasks.keys()):
                _, up_tid = pending_tasks[pno]
                try:
                    up_res = query_fn(up_tid)
                except Exception as exc:
                    LOGGER.debug("Pregen poll transient error on %s: %s", up_tid, exc)
                    continue
                new_st = str(up_res.get("status") or "PROCESSING")
                img_url = str(up_res.get("image_url") or "")
                f_reason = str(up_res.get("fail_reason") or "")
                if new_st == "SUCCESS":
                    try:
                        agent_studio.verify_safe_image_url(img_url)
                    except DeskError as err:
                        new_st = "FAILED"
                        img_url = ""
                        f_reason = err.args[0]

                if new_st in ("SUCCESS", "FAILED"):
                    pending_tasks.pop(pno, None)
                    p_ts = time.time()
                    for c in cards:
                        if int(c["page_no"]) == pno:
                            if new_st == "SUCCESS":
                                c["image_status"] = "success"
                                c["has_image"] = True
                                c["fail_reason"] = ""
                            else:
                                c["image_status"] = "failed"
                                c["fail_reason"] = f_reason or "配图生成未通过"
                            changed_cards = True
                    with desk.write() as db:
                        db.execute(
                            "UPDATE desk_dreamina_tasks SET status = ?, image_url = ?, fail_reason = ?, updated_at = ? WHERE task_id = ?",
                            (new_st, img_url, f_reason[:160], p_ts, up_tid),
                        )

            ready_now = sum(1 for c in cards if c.get("image_status") == "success")
            if changed_cards:
                with desk.write() as db:
                    db.execute(
                        "UPDATE desk_agent_posts SET cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                        (json.dumps(cards, ensure_ascii=False), time.time(), post_id),
                    )
                    db.execute(
                        "UPDATE desk_agent_daily_packages SET stage_text = ?, updated_at = ? WHERE id = ?",
                        (f"正在绘制高清配图（已完成 {ready_now}/{total_cards} 张）…", time.time(), package_id),
                    )

        ready_cnt = sum(1 for c in cards if c.get("image_status") == "success")
        final_status = "ready" if ready_cnt >= total_cards and total_cards > 0 else ("partial" if ready_cnt > 0 else "failed")
        final_stage = (
            f"今日全套 {ready_cnt} 张高清图文成品已备好，可直接保存发布"
            if final_status == "ready"
            else (
                f"已备好完整文案与 {ready_cnt}/{total_cards} 张配图，剩余配图可点重绘补齐"
                if final_status == "partial"
                else "文案已生成，配图服务暂忙，可点一键重绘配图"
            )
        )
        # Note: even if 0 images succeeded due to transient Dreamina outage, the verified post exists so treat as 'partial'
        if final_status == "failed" and post_id:
            final_status = "partial"
        with desk.write() as db:
            db.execute(
                """
                UPDATE desk_agent_daily_packages
                SET status = ?, stage_text = ?, fail_reason = '', updated_at = ?
                WHERE id = ?
                """,
                (final_status, final_stage, time.time(), package_id),
            )
    except (DeskError, ContentSafetyFilterError, LLMError) as err:
        msg = err.args[0] if err.args else "成品包自动生成暂忙，请稍后重试或使用自由创作"
        with desk.write() as db:
            db.execute(
                "UPDATE desk_agent_daily_packages SET status = 'failed', stage_text = '', fail_reason = ?, updated_at = ? WHERE id = ?",
                (clean_env_labels(str(msg))[:180], time.time(), package_id),
            )
    except Exception as exc:
        LOGGER.exception("Unexpected error in execute_daily_package_pipeline(pkg=%s)", package_id)
        with desk.write() as db:
            db.execute(
                "UPDATE desk_agent_daily_packages SET status = 'failed', stage_text = '', fail_reason = ?, updated_at = ? WHERE id = ?",
                ("生成服务暂时繁忙，请点击重试或切至自由创作", time.time(), package_id),
            )

    with desk.archive.connect() as db:
        return get_daily_packages_for_accounts(db, [publishing_account_id], day_key=day_key).get(str(publishing_account_id), {})


def promote_daily_package_if_post_ready(db, post_id: int, cards: list[dict], now: float) -> None:
    """Called inside `poll_image_task` transaction when a card finishes: promote `'partial'`/`'generating'` package to `'ready'`."""
    if not cards or not all(c.get("image_status") == "success" for c in cards):
        return
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_agent_daily_packages'"
    ).fetchone()
    if not has_tbl:
        return
    db.execute(
        """
        UPDATE desk_agent_daily_packages
        SET status = 'ready',
            stage_text = ?,
            fail_reason = '',
            updated_at = ?
        WHERE post_id = ? AND status IN ('generating', 'partial')
        """,
        (f"今日全套 {len(cards)} 张高清图文成品已备好，可直接保存发布", now, int(post_id)),
    )


def serialize_daily_package_row(pkg_row, post_row, *, is_dormant: bool = False) -> dict:
    """Serialize a daily package + full hydrated post (or virtual `'deleted'`/`'dormant'` state)."""
    if pkg_row is None:
        return {
            "status": "dormant" if is_dormant else "empty",
            "is_dormant": is_dormant,
            "stage_text": (
                f"该账号超过 {dormant_pause_days()} 天未打开工作台，已自动暂停清晨备稿以节省配图额度"
                if is_dormant
                else "今日成品包尚未生成，可一键立即备好全套图文"
            ),
            "fail_reason": "",
            "topic_title": "",
            "source_kind": "hotspot",
            "post": None,
        }

    st = str(pkg_row["status"])
    now_ts = time.time()
    if st == "generating" and (now_ts - float(pkg_row["updated_at"] or 0)) > LEASE_TIMEOUT_SECONDS:
        st = "failed"
    post_obj = agent_studio._serialize_post(post_row, include_cards=True) if post_row is not None else None

    if st in ("ready", "partial") and post_obj is None:
        return {
            "id": int(pkg_row["id"]),
            "day_key": pkg_row["day_key"],
            "publishing_account_id": int(pkg_row["publishing_account_id"]),
            "status": "deleted",
            "is_dormant": False,
            "stage_text": "今日预制稿已被删除，如需可点击重新生成今日成品",
            "fail_reason": "",
            "topic_title": pkg_row["topic_title"] or "",
            "source_kind": pkg_row["source_kind"] or "hotspot",
            "updated_at": iso(pkg_row["updated_at"]),
            "post": None,
        }

    return {
        "id": int(pkg_row["id"]),
        "day_key": pkg_row["day_key"],
        "publishing_account_id": int(pkg_row["publishing_account_id"]),
        "status": st,
        "is_dormant": False,
        "stage_text": pkg_row["stage_text"] or "",
        "fail_reason": (pkg_row["fail_reason"] or ("生成超时，请点击重新生成" if st == "failed" else "")),
        "topic_title": pkg_row["topic_title"] or "",
        "source_kind": pkg_row["source_kind"] or "hotspot",
        "trigger_kind": pkg_row["trigger_kind"] or "scheduled",
        "attempt_count": int(pkg_row["attempt_count"] or 1),
        "updated_at": iso(pkg_row["updated_at"]),
        "post": post_obj,
    }


def get_daily_packages_for_accounts(
    db,
    account_ids: list[int],
    *,
    day_key: str | None = None,
    now: float | None = None,
) -> dict[str, dict]:
    """Batch-load today's daily ready package dictionary (`{str(publishing_account_id): serialized_pkg}`) for `/bootstrap`."""
    if not account_ids:
        return {}
    ts = now if now is not None else time.time()
    dkey = day_key or agent_studio.shanghai_day_key(ts)
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_agent_daily_packages'"
    ).fetchone()
    if not has_tbl:
        return {}

    placeholders = ",".join("?" for _ in account_ids)
    pa_rows = db.execute(
        f"""
        SELECT pa.id, pa.owner_id, pa.org, pa.active, pa.positioning, pa.updated_at, a.org AS owner_org
        FROM desk_publishing_accounts pa
        JOIN desk_accounts a ON a.id = pa.owner_id
        WHERE pa.id IN ({placeholders})
        """,
        tuple(account_ids),
    ).fetchall()
    pa_by_id = {int(r["id"]): dict(r) for r in pa_rows}

    pkg_rows = db.execute(
        f"""
        SELECT * FROM desk_agent_daily_packages
        WHERE day_key = ? AND publishing_account_id IN ({placeholders})
        """,
        (dkey, *account_ids),
    ).fetchall()
    pkg_by_acc = {int(r["publishing_account_id"]): r for r in pkg_rows}

    post_ids = [int(r["post_id"]) for r in pkg_rows if r["post_id"]]
    posts_by_id: dict[int, object] = {}
    if post_ids:
        p_ph = ",".join("?" for _ in post_ids)
        for pr in db.execute(f"{agent_studio.POST_SELECT_SQL} WHERE g.id IN ({p_ph})", tuple(post_ids)).fetchall():
            posts_by_id[int(pr["id"])] = pr

    out: dict[str, dict] = {}
    for aid in account_ids:
        pa_info = pa_by_id.get(int(aid))
        if not pa_info or not is_account_daily_ready_eligible(pa_info, str(pa_info.get("owner_org") or "")):
            continue
        pkg_r = pkg_by_acc.get(int(aid))
        post_r = posts_by_id.get(int(pkg_r["post_id"])) if (pkg_r and pkg_r["post_id"]) else None
        dormant = False
        if pkg_r is None:
            dormant = not is_publishing_account_recently_active(
                db,
                owner_id=int(pa_info["owner_id"]),
                publishing_account_id=int(aid),
                pa_updated_at=float(pa_info["updated_at"] or 0),
                now=ts,
            )
        out[str(aid)] = serialize_daily_package_row(pkg_r, post_r, is_dormant=dormant)
    return out


def trigger_manual_daily_ready_wakeup(
    desk: EditorialDesk,
    *,
    actor: dict,
    publishing_account_id: int,
    run_synchronously: bool = False,
    submit_image_fn: Callable[[str, str], str] | None = None,
    query_image_fn: Callable[[str], dict] | None = None,
    image_poll_interval: float = 4.0,
) -> dict:
    """Validate ownership & branch eligibility, record wakeup activity, acquire lease, and start background worker (<100ms)."""
    ensure_agent_pregen_schema(desk)
    if not is_branch_actor_eligible(actor):
        raise DeskError("每日预制成品直发仅面向分支机构人员，总部账号请直接使用自由选题创作", 403)

    now = time.time()
    day_key = agent_studio.shanghai_day_key(now)
    with desk.archive.connect() as db:
        pa_row = db.execute(
            """
            SELECT id, owner_id, org, name, platform, positioning, active, revision
            FROM desk_publishing_accounts
            WHERE id = ? AND owner_id = ?
            """,
            (publishing_account_id, int(actor["id"])),
        ).fetchone()
        if not pa_row:
            raise DeskError("找不到你名下的这个发布账号", 404)
        pa = dict(pa_row)
        if not is_account_daily_ready_eligible(pa, str(actor.get("org") or "总部")):
            raise DeskError("请先启用该分支机构账号并填写一句话人设定位", 422)

    touch_daily_studio_activity(
        desk,
        int(actor["id"]),
        action="daily_ready_wakeup",
        object_id=publishing_account_id,
        now=now,
    )

    leased = _try_acquire_daily_package_lease(
        desk,
        day_key=day_key,
        publishing_account_id=publishing_account_id,
        owner_id=int(actor["id"]),
        org=str(pa["org"] or actor.get("org") or "总部"),
        trigger_kind="manual_wakeup",
        now=now,
    )
    if leased is None:
        with desk.archive.connect() as db:
            existing = get_daily_packages_for_accounts(db, [publishing_account_id], day_key=day_key, now=now)
            return existing.get(str(publishing_account_id)) or {"status": "generating"}

    pkg_id = int(leased["id"])
    flight_key = (day_key, int(publishing_account_id))

    if run_synchronously:
        return execute_daily_package_pipeline(
            desk,
            package_id=pkg_id,
            day_key=day_key,
            publishing_account_id=publishing_account_id,
            submit_image_fn=submit_image_fn,
            query_image_fn=query_image_fn,
            image_poll_interval=image_poll_interval,
        )

    def _bg_worker() -> None:
        try:
            execute_daily_package_pipeline(
                desk,
                package_id=pkg_id,
                day_key=day_key,
                publishing_account_id=publishing_account_id,
                submit_image_fn=submit_image_fn,
                query_image_fn=query_image_fn,
                image_poll_interval=image_poll_interval,
            )
        finally:
            with _WAKEUP_THREADS_LOCK:
                _IN_FLIGHT_WAKEUPS.discard(flight_key)

    with _WAKEUP_THREADS_LOCK:
        if flight_key not in _IN_FLIGHT_WAKEUPS:
            _IN_FLIGHT_WAKEUPS.add(flight_key)
            t = threading.Thread(target=_bg_worker, name=f"pregen-wakeup-{publishing_account_id}", daemon=True)
            t.start()

    with desk.archive.connect() as db:
        return get_daily_packages_for_accounts(db, [publishing_account_id], day_key=day_key, now=now)[str(publishing_account_id)]


def list_scheduled_candidate_accounts(
    desk: EditorialDesk,
    *,
    day_key: str | None = None,
    now: float | None = None,
    limit: int = 2,
) -> list[dict]:
    """Select up to `limit` active (`<=5d`) primary branch publishing accounts needing today's scheduled pre-generation."""
    ensure_agent_pregen_schema(desk)
    ts = now if now is not None else time.time()
    dkey = day_key or agent_studio.shanghai_day_key(ts)
    stale_before = ts - LEASE_TIMEOUT_SECONDS
    retry_before = ts - SCHEDULED_RETRY_COOLDOWN_SECONDS

    with desk.archive.connect() as db:
        rows = db.execute(
            """
            WITH ranked_accounts AS (
                SELECT pa.id, pa.owner_id, pa.org, pa.platform, pa.name, pa.positioning, pa.updated_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY pa.owner_id
                           ORDER BY CASE WHEN pa.platform = 'xiaohongshu' THEN 0 ELSE 1 END,
                                    pa.updated_at DESC, pa.id ASC
                       ) AS rn
                FROM desk_publishing_accounts pa
                JOIN desk_accounts a ON a.id = pa.owner_id
                WHERE pa.active = 1
                  AND pa.org != '总部'
                  AND COALESCE(NULLIF(a.org, ''), '总部') != '总部'
                  AND pa.platform IN ('xiaohongshu', 'douyin')
                  AND LENGTH(TRIM(pa.positioning)) >= 2
                  AND a.password_hash IS NOT NULL
                  AND COALESCE(a.must_change_password, 0) = 0
                  AND COALESCE(a.disabled, 0) = 0
            )
            SELECT r.*, pkg.status AS pkg_status, pkg.attempt_count AS pkg_attempts,
                   pkg.updated_at AS pkg_updated_at, pkg.post_id AS pkg_post_id
            FROM ranked_accounts r
            LEFT JOIN desk_agent_daily_packages pkg
                   ON pkg.day_key = ? AND pkg.publishing_account_id = r.id
            WHERE r.rn = 1
            ORDER BY r.updated_at DESC, r.id ASC
            """,
            (dkey,),
        ).fetchall()

        picked: list[dict] = []
        for r in rows:
            aid = int(r["id"])
            oid = int(r["owner_id"])
            if not is_publishing_account_recently_active(
                db,
                owner_id=oid,
                publishing_account_id=aid,
                pa_updated_at=float(r["updated_at"] or 0),
                now=ts,
            ):
                continue

            pst = r["pkg_status"]
            if pst is not None:
                attempts = int(r["pkg_attempts"] or 1)
                pupd = float(r["pkg_updated_at"] or 0)
                if pst in ("ready", "partial"):
                    continue
                if pst == "generating" and pupd >= stale_before:
                    continue
                if pst == "failed" and (attempts >= MAX_SCHEDULED_ATTEMPTS or pupd > retry_before):
                    continue

            picked.append(dict(r))
            if len(picked) >= limit:
                break
        return picked


def run_daily_branch_pregen_step(
    desk: EditorialDesk,
    stop_event: threading.Event | None = None,
    *,
    max_accounts: int = 1,
    now: float | None = None,
    submit_image_fn: Callable[[str, str], str] | None = None,
    query_image_fn: Callable[[str], dict] | None = None,
    image_poll_interval: float = 4.0,
) -> dict:
    """Process at most `max_accounts` active branch accounts in one bounded step without blocking hourly board snapshots."""
    if not _BATCH_STEP_LOCK.acquire(blocking=False):
        return {"processed": 0, "skipped": "busy"}
    try:
        ensure_agent_pregen_schema(desk)
        ts = now if now is not None else time.time()
        dkey = agent_studio.shanghai_day_key(ts)
        cands = list_scheduled_candidate_accounts(desk, day_key=dkey, now=ts, limit=max(1, max_accounts))
        processed = 0
        ready = 0
        for cand in cands:
            if stop_event is not None and stop_event.is_set():
                break
            leased = _try_acquire_daily_package_lease(
                desk,
                day_key=dkey,
                publishing_account_id=int(cand["id"]),
                owner_id=int(cand["owner_id"]),
                org=str(cand["org"]),
                trigger_kind="scheduled",
                now=time.time(),
            )
            if not leased:
                continue
            pkg_out = execute_daily_package_pipeline(
                desk,
                package_id=int(leased["id"]),
                day_key=dkey,
                publishing_account_id=int(cand["id"]),
                stop_event=stop_event,
                submit_image_fn=submit_image_fn,
                query_image_fn=query_image_fn,
                image_poll_interval=image_poll_interval,
            )
            processed += 1
            if pkg_out.get("status") == "ready":
                ready += 1
        return {"day_key": dkey, "processed": processed, "ready": ready}
    finally:
        _BATCH_STEP_LOCK.release()


async def daily_pregen_loop(desk: EditorialDesk, stop: asyncio.Event) -> None:
    """Independent background loop in `cloud.py` running gently during 06:05~11:59 Asia/Shanghai without blocking `hourly`."""
    thread_stop = threading.Event()

    async def _forward_stop() -> None:
        await stop.wait()
        thread_stop.set()

    stop_watcher = asyncio.create_task(_forward_stop())
    try:
        while not stop.is_set():
            now_ts = time.time()
            sh_now = datetime.fromtimestamp(now_ts, tz=agent_studio.SHANGHAI)
            in_morning_window = (6 <= sh_now.hour <= 11) and not (sh_now.hour == 6 and sh_now.minute < 5)
            # Avoid starting a heavy job in the 2 minutes right before the top of an hour so SQLite/LLM bandwidth stays clear
            near_top_of_hour = sh_now.minute >= 58

            wait_sec = 45.0
            if in_morning_window and not near_top_of_hour and llm_enabled_for_desk():
                try:
                    res = await asyncio.to_thread(run_daily_branch_pregen_step, desk, thread_stop, max_accounts=1)
                    if res.get("processed", 0) > 0:
                        LOGGER.info("Daily branch ready-post step completed: %s", res)
                        wait_sec = 6.0  # Quickly step to next active branch account while staying cancellable
                    else:
                        wait_sec = 90.0  # All active accounts done for today; check gently for newly created accounts
                except Exception:
                    LOGGER.exception("Daily branch pregen step failed")
                    wait_sec = 90.0

            try:
                await asyncio.wait_for(stop.wait(), timeout=wait_sec)
            except asyncio.TimeoutError:
                pass
    finally:
        thread_stop.set()
        stop_watcher.cancel()
        try:
            await stop_watcher
        except asyncio.CancelledError:
            pass
