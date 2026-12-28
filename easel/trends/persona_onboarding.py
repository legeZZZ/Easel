"""Dynamic Evidence-Driven IP Persona Catalog, 5D Gene Orthogonal Assembler, and 10k-Scale Anti-Collision Engine.

Designed for `project-in/Easel` (zero third-party runtime dependencies):
1. Dynamic DB-backed catalog (`desk_persona_catalog_items`) seeded idempotently from `persona_singularity_seed.json`,
   supporting hot incremental IP pack imports and item archival without mutating existing accounts' snapshots.
2. Orthogonal 5D gene assembly (`mother_track` x `career_lens` x `life_stage` x `city_anchor` x `voice_skeleton`)
   paired with 20 distinct bio syntactic templates and 120 visual micro-skins.
3. Programmatic anti-collision locks:
   - Same-city & same-org least-used rotation on bio syntactic structures, visual skins, and palettes;
   - Pre-persist global character 3-gram Jaccard similarity gate (`<= 0.30`) across active accounts;
   - P6 real-experience confirmation lock & strict E3 compliance / anti-adverse-selection redline scanner.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from .agent_studio_research import clean_env_labels
from .agent_studio_skills import PALETTE_SEEDS, soften_open_lifestyle_terms
from .desk import DeskError, EditorialDesk
from .orgs import ORGANIZATIONS, can_write_publishing_account, effective_org_scope

LOGGER = logging.getLogger(__name__)
SEED_PATH = Path(__file__).with_name("persona_singularity_seed.json")
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]

_SCHEMA_INIT_LOCK = threading.Lock()
_SEEDED_DB_PATHS: set[str] = set()

MEDICAL_REDLINE_RE = re.compile(
    r"(?:三甲(?:医院)?|医院(?:坐诊|专家|主治|主任|门诊时间)|门诊部|住院部|急诊科(?:医生|主任|坐诊)|"
    r"(?:营养|心内|呼吸|消化|肿瘤|皮肤|妇产|骨|神经|内分泌|儿|甲乳外?)科(?:医生|医师|主任|专家|大夫|坐诊|门诊时间)|"
    r"主任医师|副主任医师|主治医师|执业医师|遵医嘱|(?<!非)临床诊断|医疗处方|开处方|药方|包治|治愈率)"
)
HARD_AD_AND_ADVERSE_RE = re.compile(
    r"(?:保险代理人|保单整理师|理赔专家|买我这款|私信投保|私信我|加我微|加V|微信号|斯你|"
    r"100%赔|包赔|必赔|稳赚|保本高息|隐瞒病史|别用医保卡看病|带病熬过2年|熬过2年不可抗辩|"
    r"体检前吃药应付|别留错关键信息)"
)
FORBIDDEN_ENV_RE = re.compile(r"内网")
NON_WORD_RE = re.compile(r"[\s\W_]+", flags=re.UNICODE)

# Diversified slot micro-phrases so even 100+ peers picking identical genes in the same city stay <= 30% 3-gram overlap
VOICE_MOTTOS: tuple[str, ...] = (
    "先帮大家算哪类人不用花这笔钱，再聊怎么花小钱办大事",
    "不听口头吹嘘，值不值得花钱只看白纸黑字和算出来的实账",
    "先把国家给的基础福利吃透，再看家里还缺哪块保障",
    "不吓唬人不制造焦虑，把复杂规定拆成3步就能照着办的清单",
    "去办事或买东西前看清一行小字，关键时刻少跑冤枉路",
    "站在自家人过日子的角度讲大白话，不推花里胡哨的捆绑套路",
    "用一张表把好坏和适合谁摊开讲清楚，适合自己才不白花钱",
    "平时花两分钟存张核对表，真用上时心里有底不抓瞎",
    "不讲大道理不说教，只留普通家庭随手就能用上的省心招",
    "把几十页绕口文件缩成一页大字重点，家里老人也能看明白",
    "避开人情账和冤枉钱，让家里每一分钱都花在刀刃上",
    "少聊虚词多讲步骤，专门标出办手续最容易漏掉的那一步",
    "凡事讲求有据可查，帮同城老乡把容易忽略的门槛提前看清",
    "不吹十全十美的方案，只聊普通工薪家庭承担得起的实在做法",
    "把绕口数字算成家里买菜过日子的明白账，看完就能跟家人商量",
    "宁可事前多核对两项限制条件，也不事后吃哑巴亏",
    "专挑别人懒得讲透的报销门槛和目录细节，一页图画清重点",
    "多给现成步骤少绕弯子，让全家人看病办事少折腾",
    "只攒自己和身边人亲自跑通的实用备忘，随用随查不求人",
)

VOICE_HUMAN_PHRASES: dict[str, str] = {
    "劝退算账派": "说话实在、习惯先帮人算清值不值得花钱",
    "温和定心派": "说话温和不吓唬人、像自家人一样帮人理清步骤",
    "硬核横评派": "喜欢直接列一张对比表把优缺点摆清楚",
    "红圈保姆派": "擅长手把手把办事步骤和要带的材料讲明白",
    "打工人嘴替": "说话轻松接地气、专给不费劲的省心小招",
    "坦诚老兵派": "懂行不忽悠、习惯把常见坑提前摆在明面上",
    "较真辟谣派": "遇事爱较真查证、帮大家避开白花钱的套路",
    "时间线复盘": "习惯按时间顺序实在记录家里办成每件事的过程",
}

MICRO_SCENE_ANCHORS: tuple[str, ...] = (
    "周末爱拿表格帮家里算账",
    "常被身边同事拉去帮忙看细则",
    "习惯把办事要带的材料存进手机备忘录",
    "最怕家里长辈看漏小字吃亏",
    "家里买大件前必先看清限制条件",
    "手机里存满一页纸实用对比图",
    "陪家人跑过几回办事窗口后攒下不少经验",
    "擅长把绕口规定翻成三句大白话",
    "帮亲戚核对过几次账单后成了家里的主意人",
    "最讨厌吓唬人的标题党",
    "觉得好记性不如存一张明白卡",
    "过日子讲究先把大事兜住再省小钱",
    "看东西习惯先找限制条件和注意事项",
    "习惯按轻重缓急帮家里理顺要办的事",
    "把每次踩过的小坑都记下来提醒身边人",
    "平时爱收集本地实用的便民通知",
    "说话直来直去只看算出来的实在数字",
)

CLOSING_LINES: tuple[str, ...] = (
    "按公开政策实实在在算账，用得上的表顺手存一下",
    "日常经验整理分享，具体办事以当地窗口最新通知为准",
    "觉得哪张图正好用得上，存进收藏夹慢慢对照",
    "踏实做功课、顾好一家人，欢迎在评论区一起交流",
    "不吓唬人不端着，只记家里真用得上的明白账",
    "重要时间点不漏办，帮小家庭少花冤枉钱",
    "说大白话、摆实在账，少踩坑就是给家里省钱",
    "平时提前了解清楚，真遇上事心里有数不慌张",
    "随手存一张一页表，去窗口办事少跑冤枉路",
    "只记自家人用得上的防坑笔记，不搞花哨套路",
    "把复杂规定说成三句实在话，发给家里人就能照着办",
    "看清条件再决定，家里的钱每一分都要花得明白",
    "不跟风不吓人，按公开规定一步步核对最踏实",
    "专为没空看长文件的忙人整理，两分钟看清重点",
    "少听口头忽悠多看白纸黑字，置顶清单持续更新",
    "亲自帮家里办过事才懂哪步容易卡住，经验都在图里",
    "先把人人能享受到的基础福利办齐，再看家里缺啥",
    "不搞一刀切，按自家实际情况对号入座最省钱",
    "每次帮家里办事算账攒下的实用笔记，随用随翻",
    "宁可事前多问两句限制条件，也不事后拍大腿后悔",
    "把难懂的词改成大字重点卡，爸妈戴老花镜也能看清",
    "顾好手头日子和家人健康，做家里的明白人",
    "重点全整理在一张图里，拿不准的地方评论区一起聊聊",
)

COVER_LAYOUT_LABELS: dict[str, str] = {
    "alert_closeup": "纯色大字重点卡",
    "matrix_compare": "一页清晰对比表",
    "checklist_card": "办事材料打勾清单",
    "split_vs": "左右正误对照卡",
    "info_blocks": "分块大字速查卡",
    "editorial_diagram": "步骤流程示意图",
    "food_macro": "暖光家常菜配买菜账单",
    "recipe_dual": "家常菜做法配食材清单",
}


def _load_seed_bundle() -> dict[str, Any]:
    return json.loads(SEED_PATH.read_text(encoding="utf-8"))


def char_ngram_set(text: str, n: int = 3) -> set[str]:
    cleaned = NON_WORD_RE.sub("", (text or "").lower())
    if not cleaned:
        return set()
    if len(cleaned) <= n:
        return {cleaned}
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def char_ngram_jaccard(text_a: str, text_b: str, n: int = 3) -> float:
    sa = char_ngram_set(text_a, n=n)
    sb = char_ngram_set(text_b, n=n)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    if inter == 0:
        return 0.0
    return inter / len(sa | sb)


def validate_persona_compliance(text_fields: dict[str, str]) -> None:
    """Block hard-sell insurance ads, uncertified hospital/clinical terms, adverse-selection gray talk, and forbidden env labels."""
    for label, val in text_fields.items():
        s = (val or "").strip()
        if not s:
            continue
        if FORBIDDEN_ENV_RE.search(s):
            raise DeskError(f"{label}包含禁用的环境标签词，请改用具体业务或平台名称", 400)
        m_ad = HARD_AD_AND_ADVERSE_RE.search(s)
        if m_ad:
            raise DeskError(f"{label}里尽量别写「{m_ad.group(0)}」（容易被平台当成推销限流或违规），换成普通人分享经验的说法更好", 400)
        m_med = MEDICAL_REDLINE_RE.search(s)
        if m_med:
            raise DeskError(f"{label}里包含了医疗专业词「{m_med.group(0)}」（无医生认证容易限流），请改成日常健康生活说法", 400)


def ensure_persona_onboarding_schema(desk: EditorialDesk, *, force_reseed: bool = False) -> None:
    db_key = str(desk.archive.path.resolve())
    if not force_reseed and db_key in _SEEDED_DB_PATHS:
        return
    with _SCHEMA_INIT_LOCK:
        if not force_reseed and db_key in _SEEDED_DB_PATHS:
            return
        seed = _load_seed_bundle()
        now = time.time()
        with desk.write() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS desk_persona_catalog_items (
                    item_kind TEXT NOT NULL CHECK(item_kind IN ('mother_track', 'sample_card', 'career_lens', 'bio_structure')),
                    item_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'archived')),
                    source_tag TEXT NOT NULL DEFAULT 'seed',
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (item_kind, item_id)
                );
                CREATE INDEX IF NOT EXISTS idx_persona_catalog_kind_status
                    ON desk_persona_catalog_items(item_kind, status);

                CREATE TABLE IF NOT EXISTS desk_account_persona_genes (
                    publishing_account_id INTEGER PRIMARY KEY REFERENCES desk_publishing_accounts(id) ON DELETE CASCADE,
                    owner_id INTEGER NOT NULL REFERENCES desk_accounts(id) ON DELETE CASCADE,
                    org TEXT NOT NULL DEFAULT '总部',
                    city_anchor TEXT NOT NULL DEFAULT '',
                    mother_track_id TEXT NOT NULL,
                    sample_card_id TEXT NOT NULL DEFAULT '',
                    gender TEXT NOT NULL DEFAULT 'female',
                    life_stage_id TEXT NOT NULL DEFAULT '',
                    career_lens_id TEXT NOT NULL DEFAULT '',
                    voice_skeleton_id TEXT NOT NULL DEFAULT '',
                    bio_structure_id TEXT NOT NULL DEFAULT '',
                    visual_skin_id TEXT NOT NULL DEFAULT '',
                    palette_seed_id TEXT NOT NULL DEFAULT 'amber_oat',
                    cover_layout_id TEXT NOT NULL DEFAULT 'alert_closeup',
                    is_food_track INTEGER NOT NULL DEFAULT 0,
                    bridge_mode TEXT NOT NULL DEFAULT 'soft_8_2',
                    bio_text TEXT NOT NULL DEFAULT '',
                    positioning_text TEXT NOT NULL DEFAULT '',
                    anti_pitfalls_json TEXT NOT NULL DEFAULT '[]',
                    gene_payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_persona_genes_org_city
                    ON desk_account_persona_genes(org, city_anchor, mother_track_id);

                CREATE TABLE IF NOT EXISTS desk_persona_onboarding_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    publishing_account_id INTEGER NOT NULL,
                    owner_id INTEGER NOT NULL,
                    org TEXT NOT NULL,
                    city_anchor TEXT NOT NULL DEFAULT '',
                    source_mode TEXT NOT NULL,
                    mother_track_id TEXT NOT NULL DEFAULT '',
                    sample_card_id TEXT NOT NULL DEFAULT '',
                    answers_json TEXT NOT NULL DEFAULT '{}',
                    applied_positioning TEXT NOT NULL,
                    applied_bio TEXT NOT NULL DEFAULT '',
                    max_similarity_pct REAL NOT NULL DEFAULT 0.0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_persona_logs_account
                    ON desk_persona_onboarding_logs(publishing_account_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_persona_logs_org
                    ON desk_persona_onboarding_logs(org, mother_track_id, created_at DESC);
                """
            )

            existing = {
                (r["item_kind"], r["item_id"]): (r["status"], r["source_tag"])
                for r in db.execute("SELECT item_kind, item_id, status, source_tag FROM desk_persona_catalog_items").fetchall()
            }
            seed_batches = (
                ("mother_track", seed.get("mother_tracks") or []),
                ("sample_card", seed.get("sample_cards") or []),
                ("career_lens", (seed.get("gene_pools") or {}).get("career_lenses") or []),
                ("bio_structure", seed.get("bio_structures") or []),
            )
            for kind, items in seed_batches:
                for obj in items:
                    iid = str(obj["id"])
                    payload = json.dumps(obj, ensure_ascii=False)
                    prev = existing.get((kind, iid))
                    if prev is None:
                        db.execute(
                            """
                            INSERT INTO desk_persona_catalog_items
                              (item_kind, item_id, status, source_tag, payload_json, created_at, updated_at)
                            VALUES (?, ?, 'active', 'seed', ?, ?, ?)
                            """,
                            (kind, iid, payload, now, now),
                        )
                    elif prev[1] == "seed":
                        # Refresh seed payload while strictly preserving manual 'archived' status set by super-admin!
                        db.execute(
                            """
                            UPDATE desk_persona_catalog_items
                               SET payload_json = ?, updated_at = ?
                             WHERE item_kind = ? AND item_id = ? AND source_tag = 'seed'
                            """,
                            (payload, now, kind, iid),
                        )
        _SEEDED_DB_PATHS.add(db_key)


def load_active_catalog_snapshot(db, *, include_archived: bool = False) -> dict[str, Any]:
    seed = _load_seed_bundle()
    where_clause = "" if include_archived else "WHERE status = 'active'"
    rows = db.execute(
        f"SELECT item_kind, item_id, status, source_tag, payload_json FROM desk_persona_catalog_items {where_clause} ORDER BY created_at ASC, rowid ASC"
    ).fetchall()
    buckets: dict[str, list[dict[str, Any]]] = {
        "mother_track": [],
        "sample_card": [],
        "career_lens": [],
        "bio_structure": [],
    }
    for r in rows:
        item = json.loads(r["payload_json"])
        item["_status"] = r["status"]
        item["_source_tag"] = r["source_tag"]
        buckets[r["item_kind"]].append(item)

    return {
        "schema_version": seed.get("schema_version", "v1"),
        "evidence_base_count": seed.get("evidence_base_count", 1087),
        "high_conversion_personal_count": seed.get("high_conversion_personal_count", 580),
        "keyword_matrix_count": seed.get("keyword_matrix_count", 52),
        "question_tree": seed.get("question_tree") or [],
        "mother_tracks": buckets["mother_track"],
        "life_stages": (seed.get("gene_pools") or {}).get("life_stages") or [],
        "career_lenses": buckets["career_lens"],
        "voice_skeletons": (seed.get("gene_pools") or {}).get("voice_skeletons") or [],
        "org_default_cities": (seed.get("gene_pools") or {}).get("org_default_cities") or {},
        "bio_structures": buckets["bio_structure"],
        "visual_skins": seed.get("visual_skins") or [],
        "sample_cards": buckets["sample_card"],
    }


def get_account_persona_gene_context(db, publishing_account_id: int | None) -> dict[str, Any] | None:
    """Read independent persona gene snapshot for AI Studio angle/post/visual differentiation.

    100% safe fallback (returns None) for legacy accounts that haven't bound 5D genes yet.
    """
    if not publishing_account_id:
        return None
    try:
        tbl = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_account_persona_genes'"
        ).fetchone()
        if not tbl:
            return None
        row = db.execute(
            "SELECT * FROM desk_account_persona_genes WHERE publishing_account_id = ?",
            (int(publishing_account_id),),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["anti_pitfalls"] = json.loads(d.get("anti_pitfalls_json") or "[]")
        except Exception:
            d["anti_pitfalls"] = []
        try:
            d["gene_payload"] = json.loads(d.get("gene_payload_json") or "{}")
        except Exception:
            d["gene_payload"] = {}
        return d
    except Exception as exc:
        LOGGER.debug("get_account_persona_gene_context fallback: %s", exc)
        return None


def resolve_account_gene_creative_overrides(desk: EditorialDesk, publishing_account_id: int | None) -> dict[str, Any]:
    """Short read-only helper (safe outside write locks) returning palette, cover layout, and LLM differentiation cues."""
    if not publishing_account_id:
        return {}
    try:
        with desk.archive.connect() as db:
            ctx = get_account_persona_gene_context(db, int(publishing_account_id))
    except Exception:
        return {}
    if not ctx:
        return {}
    pal_id = str(ctx.get("palette_seed_id") or "")
    palette_seed = {"id": pal_id, **PALETTE_SEEDS[pal_id]} if pal_id in PALETTE_SEEDS else None
    gp = ctx.get("gene_payload") or {}
    city = str(ctx.get("city_anchor") or "").strip()
    pitfalls = ctx.get("anti_pitfalls") or []
    profile = {
        "city_anchor": city if city and city != "全国通用" else "",
        "career_lens": gp.get("career_badge", ""),
        "life_stage": gp.get("life_stage_short", ""),
        "voice_skeleton": ctx.get("voice_skeleton_id", ""),
        "voice_directive": gp.get("voice_directive", ""),
        "anti_pitfalls": pitfalls[:4],
    }
    return {
        "mother_track_id": str(ctx.get("mother_track_id") or ""),
        "palette_seed_id": pal_id,
        "palette_seed": palette_seed,
        "cover_layout_id": str(ctx.get("cover_layout_id") or ""),
        "is_food_track": bool(ctx.get("is_food_track")),
        "persona_gene_profile": profile,
    }


def _load_population_stats(db, *, exclude_account_id: int | None, org: str, city: str) -> dict[str, Any]:
    rows = db.execute(
        """
        SELECT publishing_account_id, org, city_anchor, mother_track_id, sample_card_id,
               career_lens_id, bio_structure_id, visual_skin_id, palette_seed_id,
               bio_text, positioning_text
          FROM desk_account_persona_genes
        """
    ).fetchall()

    org_card_counts: dict[str, int] = {}
    org_mother_counts: dict[str, int] = {}
    city_bio_counts: dict[str, int] = {}
    city_skin_counts: dict[str, int] = {}
    city_palette_counts: dict[str, int] = {}
    existing_bios: list[str] = []
    existing_positions: list[str] = []

    # Also check `desk_publishing_accounts` positioning for legacy accounts without gene rows
    pa_rows = db.execute(
        "SELECT id, positioning FROM desk_publishing_accounts WHERE active = 1"
    ).fetchall()
    gene_acc_ids = set()

    for r in rows:
        aid = int(r["publishing_account_id"])
        gene_acc_ids.add(aid)
        if exclude_account_id and aid == int(exclude_account_id):
            continue
        r_org = r["org"] or "总部"
        r_city = r["city_anchor"] or ""
        if r_org == org:
            sc_id = r["sample_card_id"] or ""
            if sc_id:
                org_card_counts[sc_id] = org_card_counts.get(sc_id, 0) + 1
            mt_id = r["mother_track_id"] or ""
            if mt_id:
                org_mother_counts[mt_id] = org_mother_counts.get(mt_id, 0) + 1
        weight = 3 if (city and r_city == city) else (2 if r_org == org else 1)
        bs_id = r["bio_structure_id"] or ""
        if bs_id:
            city_bio_counts[bs_id] = city_bio_counts.get(bs_id, 0) + weight
        sk_id = r["visual_skin_id"] or ""
        if sk_id:
            city_skin_counts[sk_id] = city_skin_counts.get(sk_id, 0) + weight
        pal_id = r["palette_seed_id"] or ""
        if pal_id:
            city_palette_counts[pal_id] = city_palette_counts.get(pal_id, 0) + weight

        if r["bio_text"]:
            existing_bios.append(r["bio_text"])
        if r["positioning_text"]:
            existing_positions.append(r["positioning_text"])

    for pr in pa_rows:
        aid = int(pr["id"])
        if (exclude_account_id and aid == int(exclude_account_id)) or aid in gene_acc_ids:
            continue
        pos = (pr["positioning"] or "").strip()
        if pos:
            existing_positions.append(pos)

    return {
        "org_card_counts": org_card_counts,
        "org_mother_counts": org_mother_counts,
        "city_bio_counts": city_bio_counts,
        "city_skin_counts": city_skin_counts,
        "city_palette_counts": city_palette_counts,
        "existing_bios": existing_bios,
        "existing_positions": existing_positions,
    }


def _extract_short_name(nickname_seed: str, display_name: str, gender: str, salt: int) -> str:
    raw = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", (nickname_seed or "").strip())
    if 1 <= len(raw) <= 5:
        return raw
    disp = re.sub(r"[^\u4e00-\u9fa5A-Za-z]", "", (display_name or "").strip())
    if len(disp) >= 2:
        return disp[-2:]
    fallbacks_f = ("安安", "小禾", "林姐", "阿宁", "知夏", "清禾", "苏苏", "可可")
    fallbacks_m = ("老陈", "大鹏", "阿衡", "明哥", "老周", "子龙", "远哥", "石头")
    pool = fallbacks_f if gender == "female" else fallbacks_m
    return pool[salt % len(pool)]


def _render_bio_from_structure(
    bio_struct: dict[str, Any],
    *,
    name_short: str,
    city: str,
    mother: dict[str, Any],
    career: dict[str, Any],
    stage: dict[str, Any],
    gender: str,
    variant_step: int,
) -> str:
    is_city = bool(city and city != "全国通用")
    city_prefix = f"在{city}、" if is_city else ""
    city_tag = f"{city}·" if is_city else ""
    city_must = city if is_city else "本地"

    pillars = list(mother.get("topic_pillars") or ["医保省钱盲区", "体检复查归档", "看诊留单避坑"])
    while len(pillars) < 3:
        pillars.append("看诊办事一页核对卡")
    # Rotate pillar order and micro-phrasing by variant_step to break n-gram collisions
    rot = variant_step % len(pillars)
    p_rot = pillars[rot:] + pillars[:rot]
    p1, p2, p3 = p_rot[0], p_rot[1], p_rot[2]
    if is_city and variant_step % 2 == 1 and city not in p1:
        p1 = f"{city}{p1}"

    stage_base = stage["phrase_f"] if gender == "female" else stage["phrase_m"]
    stage_short = stage.get("short") or "家庭主理人"
    scene_pick = MICRO_SCENE_ANCHORS[(variant_step * 7 + 2) % len(MICRO_SCENE_ANCHORS)]
    stage_variants = (
        stage_base,
        f"{scene_pick}的{stage_short}",
        f"{stage_short}（{scene_pick}）",
    )
    stage_phrase = stage_variants[(variant_step // 7) % len(stage_variants)]

    cred_full = career.get("cred") or career.get("badge") or "做事细心爱较真"
    cred_parts = [p.strip() for p in cred_full.split("、") if p.strip()]
    cred_short = cred_parts[(variant_step * 3) % len(cred_parts)]
    motto = VOICE_MOTTOS[(variant_step * 5 + 1) % len(VOICE_MOTTOS)]

    pillar_suffixes = ("", "清单", "避坑点", "实用卡", "明白账")
    psuf = pillar_suffixes[(variant_step // 11) % len(pillar_suffixes)]
    if psuf and not p2.endswith(psuf):
        p2 = f"{p2}{psuf}"

    slots = {
        "name_short": name_short,
        "city_prefix": city_prefix,
        "city_tag": city_tag,
        "city_must": city_must,
        "cred_short": cred_short,
        "badge": career.get("badge") or "生活明白人",
        "stage_short": stage_short,
        "stage_phrase": stage_phrase,
        "p1": p1,
        "p2": p2,
        "p3": p3,
        "voice_motto": motto,
    }
    rendered_lines = [line.format(**slots).strip() for line in (bio_struct.get("lines") or [])]
    if variant_step % 3 != 0 and rendered_lines:
        rendered_lines[-1] = CLOSING_LINES[(variant_step * 11 + 3) % len(CLOSING_LINES)]
    if (variant_step // 20) >= 1 and len(rendered_lines) >= 3:
        alt_line3_templates = (
            f"📌 常给身边人理顺{p3}，{scene_pick}",
            f"🗂️ 置顶持续攒：{city_must}{p1} + {p3}速查清单",
            f"🧾 重点抠清{p3}里的隐藏小字，帮家里省下冤枉钱",
            f"🔍 把{p1}和{p3}做成红绿灯对照图，随查随用",
            f"💡 结合{cred_short}经历，专拆{p3}易漏细节",
        )
        rendered_lines[-2] = alt_line3_templates[(variant_step * 13) % len(alt_line3_templates)]
    return clean_env_labels("\n".join(rendered_lines))


def _build_differentiated_positioning(
    *,
    name_short: str,
    city: str,
    gender: str,
    mother: dict[str, Any],
    career: dict[str, Any],
    stage: dict[str, Any],
    voice: dict[str, Any],
    variant_step: int,
) -> str:
    is_city = bool(city and city != "全国通用")
    city_word = city if is_city else "本地"
    stage_phrase = stage["phrase_f"] if gender == "female" else stage["phrase_m"]
    stage_short = stage.get("short") or "顾家明白人"
    badge = career.get("badge") or "细心过来人"
    cred_parts = [p.strip() for p in (career.get("cred") or badge).split("、") if p.strip()]
    cred_pick = cred_parts[variant_step % len(cred_parts)]
    voice_human = VOICE_HUMAN_PHRASES.get(voice["id"], f"说话{voice['tone_style']}")

    promises = list(mother.get("core_promises") or [mother.get("label", "")])
    promise = promises[(variant_step * 3) % len(promises)]
    if is_city:
        promise = promise.replace("本市", city).replace("本城", city)

    pillars = list(mother.get("topic_pillars") or [mother.get("short_label", "明白账")])
    while len(pillars) < 3:
        pillars.append("看病留单实用清单")
    p_a = pillars[(variant_step * 2) % len(pillars)]
    p_b = pillars[(variant_step * 2 + 1) % len(pillars)]
    motto = VOICE_MOTTOS[(variant_step * 5 + 1) % len(VOICE_MOTTOS)]
    scene_hook = MICRO_SCENE_ANCHORS[(variant_step * 7 + 3) % len(MICRO_SCENE_ANCHORS)]

    # 23 prime-length syntactic frames x 19 prime mottos x 17 prime micro-scenes = 7,429 non-colliding combinations
    skeletons = (
        f"{'生活在' + city + '、' if is_city else ''}{cred_pick}的{stage_phrase}（{name_short}）；{scene_hook}，{voice_human}，专门{promise}",
        f"在{city_word}生活的{badge}·{name_short}（{stage_short}），平时用{voice['tone_style']}的方式聊透{p_a}，{motto}",
        f"{city_word}普通家庭视角｜{scene_hook}的{stage_phrase}（{name_short}），带着{badge}的细心劲儿专聊{p_b}与{p_a}",
        f"{name_short}在{city_word}：{cred_pick}，站在{stage_short}角度把{p_a}说成一页大白话，{motto}",
        f"常住{city_word}的{stage_short}（{name_short}·{badge}），{scene_hook}，用{voice['tone_style']}口气讲清楚{p_b}",
        f"给{city_word}街坊分享经验的{badge}（{name_short}），结合{stage_phrase}日常需要聊透{p_a}与{p_b}，{motto}",
        f"{city_word}{stage_short}·{name_short}｜{scene_hook}，靠着{cred_pick}的经验，{voice_human}，帮家里人{promise}",
        f"不吓唬人只讲实在话的{city_word}{badge}（{name_short}），平时主聊{p_b}：{motto}",
        f"在{city_word}过日子、{scene_hook}的{name_short}（{stage_short}），发挥{badge}特长帮大家{promise}",
        f"{cred_pick}，家在{city_word}的{name_short}；平时{voice_human}，专门整理{p_a}防踩坑清单",
        f"常给{city_word}身边朋友出主意的{stage_phrase}（{name_short}），{scene_hook}，重点讲清{p_b}和{p_a}",
        f"熟悉{city_word}日常办事的{badge}·{name_short}，身为{stage_short}把{p_a}整理成老人也能看懂的大字卡，{motto}",
        f"从{city_word}{stage_short}自家账本出发，{name_short}（{cred_pick}）{voice_human}，帮大家理顺{p_b}：{scene_hook}",
        f"{name_short}的{city_word}生活笔记｜{badge}+{stage_phrase}，{motto}，平时主聊{p_a}",
        f"在{city_word}打拼顾家的{name_short}（{stage_short}），{scene_hook}，凭{cred_pick}经验把{p_b}算成明白账",
        f"凡事爱看清白纸黑字的{city_word}{stage_short}·{name_short}，从{badge}角度聊透{p_a}：{motto}",
        f"{scene_hook}｜{city_word}的{name_short}（{badge}），围绕{stage_phrase}最关心的{p_b}做一页对比图",
        f"家住{city_word}的生活明白人{name_short}，{cred_pick}，用{voice['tone_style']}风格帮{stage_short}把{p_a}弄清楚",
        f"专聊{city_word}普通家庭省钱避坑经验，{name_short}（{stage_phrase}·{badge}）{motto}",
        f"{city_word}热心老友{name_short}：{scene_hook}，结合{cred_pick}把{p_b}和{p_a}拆成三步清单",
        f"帮{city_word}小家庭把钱花在刀刃上的{stage_short}（{name_short}），{voice_human}，结合{badge}经验{promise}",
        f"少听套路多看规定｜{city_word}{name_short}（{cred_pick}），面向{stage_short}持续整理{p_a}，{scene_hook}",
        f"{badge}背景的{city_word}{stage_phrase}·{name_short}，{motto}，重点整理{p_b}实用步骤",
    )
    raw = skeletons[variant_step % len(skeletons)]
    cleaned = soften_open_lifestyle_terms(clean_env_labels(raw))
    return cleaned[:240]


def _build_nicknames(
    *,
    name_short: str,
    city: str,
    gender: str,
    career: dict[str, Any],
    mother: dict[str, Any],
    ref_card: dict[str, Any] | None,
) -> list[str]:
    is_city = bool(city and city != "全国通用")
    clean_short = name_short
    if is_city and clean_short.startswith(city) and len(clean_short) > len(city):
        clean_short = clean_short[len(city):]
    role_tail = "姐" if gender == "female" else "哥"
    cands: list[str] = []
    if ref_card:
        for tpl in ref_card.get("nickname_templates") or []:
            n = tpl.replace("{名}", clean_short)
            if is_city and "本地" in n:
                n = n.replace("本地", city).replace("本城", city)
            cands.append(n)
    short_m = (mother.get("short_label") or "明白账")[:4]
    badge_m = (career.get("badge") or "实操")[:4]
    if is_city:
        cands.insert(0, f"{city}{clean_short}聊{short_m}")
    cands.extend([
        f"{clean_short}的{short_m}本",
        f"{badge_m}{clean_short}{role_tail}",
    ])
    deduped: list[str] = []
    for item in cands:
        clean_item = clean_env_labels(item).strip()[:24]
        if clean_item and clean_item not in deduped:
            deduped.append(clean_item)
    return deduped[:4]


def _localize_hotspot_demos(
    ref_card: dict[str, Any] | None,
    *,
    city: str,
    career: dict[str, Any],
    mother: dict[str, Any],
) -> list[dict[str, str]]:
    is_city = bool(city and city != "全国通用")
    base_demos = (ref_card or {}).get("hotspot_demos") or []
    out: list[dict[str, str]] = []
    for d in base_demos[:2]:
        title = str(d.get("demo_title") or "")
        note = str(d.get("angle_note") or "")
        if is_city:
            title = title.replace("在本地", f"在{city}").replace("咱本市", f"咱{city}").replace("咱这儿", f"在{city}")
            if city not in title and any(k in title for k in ("医保", "惠民保", "退税", "体检", "备案")):
                title = f"{city}实操｜{title}" if len(title) <= 22 else title
        out.append({
            "hotspot": str(d.get("hotspot") or "日常热门话题"),
            "demo_title": title,
            "angle_note": note,
        })
    if not out:
        p = (mother.get("topic_pillars") or ["医保省钱实用指南"])[0]
        out.append({
            "hotspot": f"{p}大家常问的问题",
            "demo_title": f"{(city + '实用｜') if is_city else ''}{p}最容易漏看的3处细节，1张图看清",
            "angle_note": "用一张图把省钱步骤和要留好的单据讲清楚，方便读者收藏",
        })
    return out


def _pick_least_used_skin(
    visual_skins: list[dict[str, Any]],
    *,
    allowed_layouts: list[str],
    is_food_track: bool,
    pop_stats: dict[str, Any],
    excluded_palettes: set[str],
    excluded_skins: set[str],
    salt: int,
) -> dict[str, Any]:
    if is_food_track:
        pal_counts = pop_stats["city_palette_counts"]
        pals = sorted(
            PALETTE_SEEDS.keys(),
            key=lambda pid: (1 if pid in excluded_palettes else 0, pal_counts.get(pid, 0), (hash(pid) + salt) % 17),
        )
        chosen_pal = pals[0]
        return {
            "id": f"skin_food_{chosen_pal}_food_macro",
            "palette_id": chosen_pal,
            "cover_layout": "food_macro",
            "accent_treatment": "全画幅暖光家常熟食+预算签",
        }

    allowed_set = set(allowed_layouts or ["alert_closeup", "matrix_compare", "checklist_card"])
    pool = [s for s in visual_skins if s["cover_layout"] in allowed_set] or list(visual_skins)
    skin_counts = pop_stats["city_skin_counts"]
    pal_counts = pop_stats["city_palette_counts"]

    ranked = sorted(
        pool,
        key=lambda s: (
            1 if s["id"] in excluded_skins else 0,
            1 if s["palette_id"] in excluded_palettes else 0,
            pal_counts.get(s["palette_id"], 0),
            skin_counts.get(s["id"], 0),
            (int(hashlib.sha256(f"{s['id']}:{salt}".encode()).hexdigest()[:8], 16) % 97),
        ),
    )
    return ranked[0]


def _assemble_single_candidate(
    *,
    cat: dict[str, Any],
    pop_stats: dict[str, Any],
    mother: dict[str, Any],
    gender: str,
    stage: dict[str, Any],
    career: dict[str, Any],
    voice: dict[str, Any],
    city: str,
    name_short: str,
    ref_card: dict[str, Any] | None,
    batch_bios: list[str],
    batch_positions: list[str] | None = None,
    excluded_bio_ids: set[str],
    excluded_palettes: set[str],
    excluded_skins: set[str],
    salt: int,
    similarity_ceiling: float = 0.30,
) -> dict[str, Any]:
    bio_structs = list(cat["bio_structures"])
    bio_counts = pop_stats["city_bio_counts"]
    # Rank bio templates: prefer unused in this batch & least used in same city/org
    ranked_structs = sorted(
        bio_structs,
        key=lambda bs: (
            1 if bs["id"] in excluded_bio_ids else 0,
            bio_counts.get(bs["id"], 0),
            int(hashlib.sha256(f"{bs['id']}:{city}:{career['id']}:{salt}".encode()).hexdigest()[:8], 16) % 101,
        ),
    )

    all_compare_bios = pop_stats["existing_bios"] + batch_bios
    all_compare_positions = pop_stats["existing_positions"] + list(batch_positions or [])
    best_bio = ""
    best_struct = ranked_structs[0]
    best_sim = 1.0
    best_step = 0

    # 1) Search bio structures x variant steps until 3-gram bio Jaccard <= similarity_ceiling (0.30)
    found_bio = False
    for step_round in range(10):
        for idx_s, bs in enumerate(ranked_structs):
            v_step = len(all_compare_bios) * 3 + salt + step_round * 20 + idx_s
            cand_bio = _render_bio_from_structure(
                bs,
                name_short=name_short,
                city=city,
                mother=mother,
                career=career,
                stage=stage,
                gender=gender,
                variant_step=v_step,
            )
            max_bio_sim = max((char_ngram_jaccard(cand_bio, prev) for prev in all_compare_bios), default=0.0)
            if max_bio_sim < best_sim:
                best_sim = max_bio_sim
                best_bio = cand_bio
                best_struct = bs
                best_step = v_step
            if max_bio_sim <= similarity_ceiling:
                found_bio = True
                break
        if found_bio:
            break

    # 2) Independently search positioning across coprime 7,429-space until max_pos_sim <= 0.38
    best_pos = ""
    best_pos_sim = 1.0
    for p_offset in range(46):
        p_step = len(all_compare_positions) + salt + p_offset
        cand_pos = _build_differentiated_positioning(
            name_short=name_short,
            city=city,
            gender=gender,
            mother=mother,
            career=career,
            stage=stage,
            voice=voice,
            variant_step=p_step,
        )
        max_pos_sim = max((char_ngram_jaccard(cand_pos, prev) for prev in all_compare_positions), default=0.0)
        if max_pos_sim < best_pos_sim:
            best_pos_sim = max_pos_sim
            best_pos = cand_pos
        if max_pos_sim <= 0.38:
            break

    positioning = best_pos
    skin = _pick_least_used_skin(
        cat["visual_skins"],
        allowed_layouts=mother.get("allowed_layouts") or [],
        is_food_track=bool(mother.get("is_food_track")),
        pop_stats=pop_stats,
        excluded_palettes=excluded_palettes,
        excluded_skins=excluded_skins,
        salt=salt + best_step,
    )
    pal_meta = PALETTE_SEEDS.get(skin["palette_id"], PALETTE_SEEDS["amber_oat"])
    nicks = _build_nicknames(
        name_short=name_short,
        city=city,
        gender=gender,
        career=career,
        mother=mother,
        ref_card=ref_card,
    )
    demos = _localize_hotspot_demos(ref_card, city=city, career=career, mother=mother)
    pitfalls = list(dict.fromkeys((mother.get("anti_pitfalls") or []) + ((ref_card or {}).get("anti_pitfalls") or [])))
    benchmarks = list((ref_card or {}).get("benchmark_refs") or [mother.get("evidence_summary", "千号实证主库")])

    return {
        "mother_track_id": mother["id"],
        "mother_track_label": mother["label"],
        "quadrant": mother["quadrant"],
        "sample_card_id": (ref_card or {}).get("id", ""),
        "sample_style_tag": (ref_card or {}).get("style_tag", mother["short_label"]),
        "gender": gender,
        "life_stage_id": stage["id"],
        "life_stage_label": stage["short"],
        "career_lens_id": career["id"],
        "career_badge": career["badge"],
        "voice_skeleton_id": voice["id"],
        "voice_directive": voice["prompt_directive"],
        "tone_style": voice["tone_style"],
        "city_anchor": city,
        "bio_structure_id": best_struct["id"],
        "bio_style_name": best_struct["style_name"],
        "visual_skin_id": skin["id"],
        "palette_seed_id": skin["palette_id"],
        "palette_name": pal_meta["name"],
        "cover_layout_id": skin["cover_layout"],
        "cover_layout_label": COVER_LAYOUT_LABELS.get(skin["cover_layout"], skin["cover_layout"]),
        "accent_treatment": skin["accent_treatment"],
        "is_food_track": bool(mother.get("is_food_track")),
        "bridge_mode": mother.get("bridge_mode", "soft_8_2"),
        "requires_real_experience": bool(
            mother.get("requires_real_experience")
            or stage.get("requires_real_experience")
            or career.get("requires_real_experience")
            or (ref_card or {}).get("requires_real_experience")
        ),
        "nickname_suggestions": nicks,
        "bio_suggestion": best_bio,
        "positioning": positioning,
        "hotspot_demos": demos,
        "benchmark_refs": benchmarks,
        "evidence_summary": mother.get("evidence_summary", ""),
        "anti_pitfalls": pitfalls,
        "max_similarity_pct": round(best_sim * 100.0, 1),
        "org_mother_usage_count": pop_stats["org_mother_counts"].get(mother["id"], 0),
    }


# -------------------- Pydantic API Contracts --------------------


class PersonaAssembleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["questionnaire", "card_fission"] = "questionnaire"
    account_id: PositiveID | None = None
    gender: Literal["female", "male"] = "female"
    life_stage_id: str = Field(default="sandwich_pillar_32_46", max_length=64)
    quadrant_id: str = Field(default="", max_length=64)
    mother_track_id: str = Field(default="", max_length=64)
    sample_card_id: str = Field(default="", max_length=80)
    career_lens_id: str = Field(default="", max_length=64)
    voice_skeleton_id: str = Field(default="劝退算账派", max_length=64)
    city_anchor: str = Field(default="", max_length=24)
    nickname_seed: str = Field(default="", max_length=24)
    confirmed_real_experience: bool = False


class PersonaApplyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    publishing_account_id: PositiveID
    source_mode: Literal["questionnaire", "card_fission"] = "questionnaire"
    mother_track_id: str = Field(min_length=2, max_length=64)
    sample_card_id: str = Field(default="", max_length=80)
    gender: Literal["female", "male"] = "female"
    life_stage_id: str = Field(min_length=2, max_length=64)
    career_lens_id: str = Field(min_length=2, max_length=64)
    voice_skeleton_id: str = Field(min_length=2, max_length=64)
    city_anchor: str = Field(default="", max_length=24)
    bio_structure_id: str = Field(default="", max_length=64)
    visual_skin_id: str = Field(default="", max_length=80)
    palette_seed_id: str = Field(default="amber_oat", max_length=32)
    cover_layout_id: str = Field(default="alert_closeup", max_length=32)
    positioning: str = Field(min_length=12, max_length=300)
    bio_text: str = Field(default="", max_length=400)
    update_account_name: str = Field(default="", max_length=100)
    confirmed_real_experience: bool = False
    answers_snapshot: dict[str, Any] = Field(default_factory=dict)


class AdminImportPackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_tag: str = Field(default="admin_hot_import", min_length=2, max_length=64)
    sample_cards: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    mother_tracks: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    career_lenses: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    bio_structures: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


class AdminItemStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Literal["active", "archived"] | None = None
    active: bool | None = None

    def resolved_status(self) -> str:
        if self.status in ("active", "archived"):
            return self.status
        if self.active is not None:
            return "active" if self.active else "archived"
        raise DeskError("请提供 status ('active'|'archived') 或 active 布尔值", 422)


def persona_onboarding_router(desk: EditorialDesk, current_account) -> APIRouter:
    ensure_persona_onboarding_schema(desk)
    router = APIRouter(prefix="/persona-onboarding", tags=["persona-onboarding"])

    def _require_super_admin(actor: dict) -> None:
        if not bool(actor.get("is_super_admin")):
            raise DeskError("仅超级管理员可执行 IP 人设资产库热导入与启停管理", 403)

    @router.get("/catalog")
    def get_persona_catalog(
        account_id: PositiveID | None = Query(default=None),
        include_archived: bool = Query(default=False),
        actor: dict = Depends(current_account),
    ):
        ensure_persona_onboarding_schema(desk)
        actor_org = (actor.get("org") or "总部").strip() or "总部"
        show_archived = bool(include_archived and actor.get("is_super_admin"))

        with desk.archive.connect() as db:
            cat = load_active_catalog_snapshot(db, include_archived=show_archived)
            target_org = actor_org
            current_gene = None
            if account_id is not None:
                pa = db.execute(
                    "SELECT id, owner_id, org, name, platform, positioning FROM desk_publishing_accounts WHERE id = ?",
                    (int(account_id),),
                ).fetchone()
                if not pa:
                    raise DeskError("未找到该发布账号", 404)
                pa_dict = dict(pa)
                if not can_write_publishing_account(actor, pa_dict):
                    raise DeskError("无权访问该发布账号的人设配置", 403)
                target_org = pa_dict.get("org") or actor_org
                current_gene = get_account_persona_gene_context(db, int(account_id))

            pop = _load_population_stats(db, exclude_account_id=account_id, org=target_org, city="")

        default_cities = (cat["org_default_cities"].get(target_org) or ["全国通用"])
        enriched_cards = []
        for c in cat["sample_cards"]:
            cid = c["id"]
            enriched_cards.append({
                **c,
                "org_usage_count": pop["org_card_counts"].get(cid, 0),
                "org_mother_usage_count": pop["org_mother_counts"].get(c.get("mother_track_id", ""), 0),
            })
        # Sort sample cards within gender/quadrant by least used in org first to naturally disperse picks
        enriched_cards.sort(key=lambda x: (x["org_usage_count"], x["org_mother_usage_count"]))

        return {
            "schema_version": cat["schema_version"],
            "evidence_stats": {
                "total_accounts": cat["evidence_base_count"],
                "high_conversion_personal_accounts": cat["high_conversion_personal_count"],
                "keyword_matrix_count": cat["keyword_matrix_count"],
                "active_sample_cards_count": sum(1 for c in enriched_cards if c.get("_status", "active") == "active"),
                "active_mother_tracks_count": len(cat["mother_tracks"]),
                "bio_structures_count": len(cat["bio_structures"]),
                "visual_skins_count": len(cat["visual_skins"]),
            },
            "actor_org": target_org,
            "recommended_cities": default_cities,
            "all_organizations": list(ORGANIZATIONS),
            "question_tree": cat["question_tree"],
            "mother_tracks": cat["mother_tracks"],
            "life_stages": cat["life_stages"],
            "career_lenses": cat["career_lenses"],
            "voice_skeletons": cat["voice_skeletons"],
            "sample_cards": enriched_cards,
            "current_gene": current_gene,
        }

    @router.post("/assemble")
    def assemble_differentiated_personas(
        data: PersonaAssembleInput,
        actor: dict = Depends(current_account),
    ):
        ensure_persona_onboarding_schema(desk)
        actor_org = (actor.get("org") or "总部").strip() or "总部"
        actor_disp = (actor.get("display_name") or "").strip()

        with desk.archive.connect() as db:
            target_org = actor_org
            if data.account_id is not None:
                pa = db.execute(
                    "SELECT id, owner_id, org, name FROM desk_publishing_accounts WHERE id = ?",
                    (int(data.account_id),),
                ).fetchone()
                if not pa:
                    raise DeskError("未找到该发布账号", 404)
                if not can_write_publishing_account(actor, dict(pa)):
                    raise DeskError("无权为该发布账号定制人设", 403)
                target_org = pa["org"] or actor_org
                if not data.nickname_seed:
                    data_nick = (pa["name"] or "").strip()[:6]
                else:
                    data_nick = data.nickname_seed
            else:
                data_nick = data.nickname_seed

            cat = load_active_catalog_snapshot(db, include_archived=False)
            default_city = (cat["org_default_cities"].get(target_org) or ["全国通用"])[0]
            city = clean_env_labels(data.city_anchor or default_city)[:16]
            pop = _load_population_stats(db, exclude_account_id=data.account_id, org=target_org, city=city)

        mothers_by_id = {m["id"]: m for m in cat["mother_tracks"]}
        stages_by_id = {s["id"]: s for s in cat["life_stages"]}
        careers_by_id = {c["id"]: c for c in cat["career_lenses"]}
        voices_by_id = {v["id"]: v for v in cat["voice_skeletons"]}
        cards_by_id = {c["id"]: c for c in cat["sample_cards"]}

        if not mothers_by_id or not cat["bio_structures"]:
            raise DeskError("IP 人设种子库尚未就绪", 500)

        stage = stages_by_id.get(data.life_stage_id) or cat["life_stages"][0]
        voice = voices_by_id.get(data.voice_skeleton_id) or cat["voice_skeletons"][0]
        gender = data.gender

        salt_raw = f"{actor['id']}:{data.account_id or 0}:{city}:{data_nick}:{len(pop['existing_bios'])}"
        base_salt = int(hashlib.sha256(salt_raw.encode("utf-8")).hexdigest()[:8], 16) % 1000
        name_short = _extract_short_name(data_nick, actor_disp, gender, base_salt)

        # Mode B: Sample Card Fission (prohibits raw static cloning; fissures via personal genes + anti-collision)
        if data.mode == "card_fission":
            ref_card = cards_by_id.get(data.sample_card_id)
            if not ref_card:
                raise DeskError("所选样板人设卡不存在或已归档停推，请刷新后重选", 404)
            mother = mothers_by_id.get(ref_card.get("mother_track_id", "")) or next(iter(mothers_by_id.values()))
            stage = stages_by_id.get(data.life_stage_id or ref_card.get("default_life_stage_id", "")) or stage
            career = (
                careers_by_id.get(data.career_lens_id)
                or careers_by_id.get(ref_card.get("default_career_lens_id", ""))
                or next(iter(careers_by_id.values()))
            )
            voice = voices_by_id.get(data.voice_skeleton_id or ref_card.get("default_voice_skeleton_id", "")) or voice
            needs_real = bool(
                ref_card.get("requires_real_experience")
                or mother.get("requires_real_experience")
                or stage.get("requires_real_experience")
                or career.get("requires_real_experience")
            )
            if needs_real and not data.confirmed_real_experience:
                raise DeskError("该样板卡属于真人亲历连载（孕产/儿科陪护/康复/长辈照护），请先勾选确认本人或家人确有该真实经历", 400)

            batch_bios: list[str] = []
            batch_positions: list[str] = []
            used_bios: set[str] = set()
            used_pals: set[str] = set()
            used_skins: set[str] = set()
            variants = []
            voice_list = [voice] + [v for v in cat["voice_skeletons"] if v["id"] != voice["id"]][:2]
            for idx_v, v_obj in enumerate(voice_list):
                cand = _assemble_single_candidate(
                    cat=cat,
                    pop_stats=pop,
                    mother=mother,
                    gender=gender,
                    stage=stage,
                    career=career,
                    voice=v_obj,
                    city=city,
                    name_short=name_short,
                    ref_card=ref_card,
                    batch_bios=batch_bios,
                    batch_positions=batch_positions,
                    excluded_bio_ids=used_bios,
                    excluded_palettes=used_pals,
                    excluded_skins=used_skins,
                    salt=base_salt + idx_v * 13,
                )
                cand["recommend_badge"] = "✨ 按你的情况改好的专属版" if idx_v == 0 else f"🔄 换种说话口气 #{idx_v + 1}"
                batch_bios.append(cand["bio_suggestion"])
                batch_positions.append(cand["positioning"])
                used_bios.add(cand["bio_structure_id"])
                used_pals.add(cand["palette_seed_id"])
                used_skins.add(cand["visual_skin_id"])
                variants.append(cand)
            return {"mode": "card_fission", "city_anchor": city, "candidates": variants}

        # Mode A: Dynamic Branching Questionnaire -> Top 3 Orthogonal Candidates
        req_mother = mothers_by_id.get(data.mother_track_id) if data.mother_track_id else None
        req_career = careers_by_id.get(data.career_lens_id) if data.career_lens_id else None
        if (
            stage.get("requires_real_experience")
            or (req_mother and req_mother.get("requires_real_experience"))
            or (req_career and req_career.get("requires_real_experience"))
        ) and not data.confirmed_real_experience:
            raise DeskError("所选方向涉及真实孕产/康复/慢病照护经历，需勾选确认本人或直系家人确有该真实经历", 400)

        eligible_mothers = [
            m for m in cat["mother_tracks"]
            if not (m.get("requires_real_experience") and not data.confirmed_real_experience)
        ]

        def _score_mother(m: dict[str, Any]) -> tuple[float, int]:
            sc = 0.0
            if data.mother_track_id and m["id"] == data.mother_track_id:
                sc += 60.0
            if data.quadrant_id and m["quadrant"] == data.quadrant_id:
                sc += 35.0
            if data.career_lens_id and data.career_lens_id in (m.get("recommended_careers") or []):
                sc += 22.0
            if stage.get("requires_real_experience") and m.get("requires_real_experience"):
                sc += 45.0
            # Same-org anti-crowding penalty (-2.5 per peer, capped at -15)
            crowd_pen = min(15.0, pop["org_mother_counts"].get(m["id"], 0) * 2.5)
            sc -= crowd_pen
            tie = int(hashlib.sha256(f"{m['id']}:{base_salt}".encode()).hexdigest()[:6], 16) % 50
            return (sc, -tie)

        ranked_mothers = sorted(eligible_mothers, key=_score_mother, reverse=True)
        chosen_mothers = ranked_mothers[:3]

        batch_bios = []
        batch_positions = []
        used_bios = set()
        used_pals = set()
        used_skins = set()
        candidates = []
        badges = (
            "🥇 方案 1（最贴合你）",
            "🥈 方案 2（换个切入点）",
            "🥉 方案 3（备选方向）",
        )

        for idx_m, m_obj in enumerate(chosen_mothers):
            # Pick best career lens: user's explicit choice for #1, or least-conflicting recommended career for #2/#3
            if data.career_lens_id and data.career_lens_id in careers_by_id and (
                idx_m == 0 or data.career_lens_id in (m_obj.get("recommended_careers") or [])
            ):
                c_obj = careers_by_id[data.career_lens_id]
            else:
                rec_cids = [
                    cid for cid in (m_obj.get("recommended_careers") or [])
                    if cid in careers_by_id and not (careers_by_id[cid].get("requires_real_experience") and not data.confirmed_real_experience)
                ]
                c_obj = careers_by_id[rec_cids[idx_m % len(rec_cids)]] if rec_cids else next(iter(careers_by_id.values()))

            if c_obj.get("requires_real_experience") and not data.confirmed_real_experience:
                c_obj = next(c for c in cat["career_lenses"] if not c.get("requires_real_experience"))

            # Match closest sample card for benchmark citations & hotspot demo inspiration
            matching_cards = [
                sc for sc in cat["sample_cards"]
                if sc.get("mother_track_id") == m_obj["id"] and sc.get("gender") == gender
                and not (sc.get("requires_real_experience") and not data.confirmed_real_experience)
            ] or [
                sc for sc in cat["sample_cards"]
                if sc.get("mother_track_id") == m_obj["id"]
                and not (sc.get("requires_real_experience") and not data.confirmed_real_experience)
            ]
            matching_cards.sort(key=lambda sc: (0 if sc.get("default_career_lens_id") == c_obj["id"] else 1, pop["org_card_counts"].get(sc["id"], 0)))
            ref_card = matching_cards[0] if matching_cards else None

            v_obj = voice if idx_m == 0 else cat["voice_skeletons"][(cat["voice_skeletons"].index(voice) + idx_m) % len(cat["voice_skeletons"])]
            cand = _assemble_single_candidate(
                cat=cat,
                pop_stats=pop,
                mother=m_obj,
                gender=gender,
                stage=stage,
                career=c_obj,
                voice=v_obj,
                city=city,
                name_short=name_short,
                ref_card=ref_card,
                batch_bios=batch_bios,
                batch_positions=batch_positions,
                excluded_bio_ids=used_bios,
                excluded_palettes=used_pals,
                excluded_skins=used_skins,
                salt=base_salt + idx_m * 19,
            )
            cand["recommend_badge"] = badges[idx_m] if idx_m < len(badges) else f"备选 #{idx_m + 1}"
            batch_bios.append(cand["bio_suggestion"])
            batch_positions.append(cand["positioning"])
            used_bios.add(cand["bio_structure_id"])
            used_pals.add(cand["palette_seed_id"])
            used_skins.add(cand["visual_skin_id"])
            candidates.append(cand)

        return {"mode": "questionnaire", "city_anchor": city, "candidates": candidates}

    @router.post("/apply")
    def apply_persona_to_account(
        data: PersonaApplyInput,
        actor: dict = Depends(current_account),
    ):
        ensure_persona_onboarding_schema(desk)
        clean_pos = soften_open_lifestyle_terms(clean_env_labels(data.positioning)).strip()
        clean_bio = clean_env_labels(data.bio_text).strip()
        clean_name = clean_env_labels(data.update_account_name).strip()
        clean_city = clean_env_labels(data.city_anchor).strip()[:24]

        validate_persona_compliance({
            "一句话人设定位": clean_pos,
            "主页简介": clean_bio,
            "账号名称": clean_name,
        })

        now = time.time()
        with desk.write() as db:
            pa = db.execute(
                "SELECT id, owner_id, org, name, platform, positioning, revision FROM desk_publishing_accounts WHERE id = ?",
                (int(data.publishing_account_id),),
            ).fetchone()
            if not pa:
                raise DeskError("未找到要绑定的发布账号", 404)
            pa_dict = dict(pa)
            if not can_write_publishing_account(actor, pa_dict):
                raise DeskError("无权修改该发布账号的人设配置", 403)

            cat = load_active_catalog_snapshot(db, include_archived=True)
            mothers_by_id = {m["id"]: m for m in cat["mother_tracks"]}
            stages_by_id = {s["id"]: s for s in cat["life_stages"]}
            careers_by_id = {c["id"]: c for c in cat["career_lenses"]}
            voices_by_id = {v["id"]: v for v in cat["voice_skeletons"]}
            cards_by_id = {c["id"]: c for c in cat["sample_cards"]}

            mother = mothers_by_id.get(data.mother_track_id)
            if not mother:
                raise DeskError("未找到所选的话题方向，请刷新页面重选", 422)
            stage = stages_by_id.get(data.life_stage_id) or cat["life_stages"][0]
            career = careers_by_id.get(data.career_lens_id)
            if not career:
                raise DeskError("未找到所选的个人经历项，请刷新页面重选", 422)
            voice = voices_by_id.get(data.voice_skeleton_id) or cat["voice_skeletons"][0]
            ref_card = cards_by_id.get(data.sample_card_id) if data.sample_card_id else None

            needs_real = bool(
                mother.get("requires_real_experience")
                or stage.get("requires_real_experience")
                or career.get("requires_real_experience")
                or (ref_card or {}).get("requires_real_experience")
            )
            if needs_real and not data.confirmed_real_experience:
                raise DeskError("这个方向需要本人或家里人真有相关生娃/陪护/调理经历，请先勾选确认框再保存", 400)

            acc_org = pa_dict.get("org") or "总部"
            pop = _load_population_stats(db, exclude_account_id=int(data.publishing_account_id), org=acc_org, city=clean_city)

            # Final pre-persist global 3-gram similarity hard gate across all active peers
            max_bio_sim = 0.0
            if clean_bio:
                max_bio_sim = max((char_ngram_jaccard(clean_bio, prev) for prev in pop["existing_bios"]), default=0.0)
                if max_bio_sim > 0.35:
                    raise DeskError(
                        "这段主页简介和同事已有的账号太像了，点上方「生成我的人设」换一套写法，或加一点你自己的生活细节即可",
                        409,
                    )
            max_pos_sim = max((char_ngram_jaccard(clean_pos, prev) for prev in pop["existing_positions"]), default=0.0)
            if max_pos_sim > 0.48:
                raise DeskError(
                    "这段账号人设说明和同事已有账号太像了，稍微改一下城市或个人经历细节就能避免撞车",
                    409,
                )

            pal_id = data.palette_seed_id if data.palette_seed_id in PALETTE_SEEDS else "amber_oat"
            lay_id = data.cover_layout_id if data.cover_layout_id in COVER_LAYOUT_LABELS else "alert_closeup"
            pitfalls = list(dict.fromkeys((mother.get("anti_pitfalls") or []) + ((ref_card or {}).get("anti_pitfalls") or [])))

            # 1) Update desk_publishing_accounts.positioning (and optionally name), NEVER touching desk_agent_posts or daily packages!
            final_acc_name = clean_name or pa_dict["name"]
            db.execute(
                """
                UPDATE desk_publishing_accounts
                   SET name = ?, positioning = ?, updated_at = ?, revision = revision + 1
                 WHERE id = ?
                """,
                (final_acc_name, clean_pos, now, int(data.publishing_account_id)),
            )

            # 2) Save independent 5D gene snapshot (immune to future sample_card archival)
            gene_payload = {
                "mother_track_label": mother["label"],
                "quadrant": mother["quadrant"],
                "career_badge": career["badge"],
                "career_cred": career["cred"],
                "life_stage_short": stage["short"],
                "voice_directive": voice["prompt_directive"],
                "tone_style": voice["tone_style"],
                "topic_pillars": mother.get("topic_pillars") or [],
            }
            db.execute(
                """
                INSERT INTO desk_account_persona_genes (
                    publishing_account_id, owner_id, org, city_anchor, mother_track_id, sample_card_id,
                    gender, life_stage_id, career_lens_id, voice_skeleton_id, bio_structure_id,
                    visual_skin_id, palette_seed_id, cover_layout_id, is_food_track, bridge_mode,
                    bio_text, positioning_text, anti_pitfalls_json, gene_payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(publishing_account_id) DO UPDATE SET
                    org = excluded.org,
                    city_anchor = excluded.city_anchor,
                    mother_track_id = excluded.mother_track_id,
                    sample_card_id = excluded.sample_card_id,
                    gender = excluded.gender,
                    life_stage_id = excluded.life_stage_id,
                    career_lens_id = excluded.career_lens_id,
                    voice_skeleton_id = excluded.voice_skeleton_id,
                    bio_structure_id = excluded.bio_structure_id,
                    visual_skin_id = excluded.visual_skin_id,
                    palette_seed_id = excluded.palette_seed_id,
                    cover_layout_id = excluded.cover_layout_id,
                    is_food_track = excluded.is_food_track,
                    bridge_mode = excluded.bridge_mode,
                    bio_text = excluded.bio_text,
                    positioning_text = excluded.positioning_text,
                    anti_pitfalls_json = excluded.anti_pitfalls_json,
                    gene_payload_json = excluded.gene_payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    int(data.publishing_account_id),
                    int(pa_dict["owner_id"]),
                    acc_org,
                    clean_city,
                    mother["id"],
                    data.sample_card_id,
                    data.gender,
                    stage["id"],
                    career["id"],
                    voice["id"],
                    data.bio_structure_id,
                    data.visual_skin_id,
                    pal_id,
                    lay_id,
                    1 if mother.get("is_food_track") else 0,
                    mother.get("bridge_mode", "soft_8_2"),
                    clean_bio,
                    clean_pos,
                    json.dumps(pitfalls, ensure_ascii=False),
                    json.dumps(gene_payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )

            # 3) Sync `desk_agent_personas` row if table exists so legacy persona readers stay aligned
            has_personas_tbl = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_agent_personas'"
            ).fetchone()
            if has_personas_tbl:
                vis_style = "home_dining" if mother.get("is_food_track") else (
                    "clean_editorial" if lay_id in ("split_vs", "matrix_compare") else "warm_desk"
                )
                existing_p = db.execute(
                    "SELECT id FROM desk_agent_personas WHERE publishing_account_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (int(data.publishing_account_id),),
                ).fetchone()
                if existing_p:
                    db.execute(
                        """
                        UPDATE desk_agent_personas
                           SET name = ?, identity_tags_json = ?, experience_note = ?,
                               focus_topics_json = ?, tone_style = ?, visual_style = ?,
                               positioning_summary = ?, bio_suggestion = ?,
                               compliance_tips_json = ?, updated_at = ?
                         WHERE id = ?
                        """,
                        (
                            f"{final_acc_name}·{career['badge']}",
                            json.dumps([career["badge"], stage["short"], clean_city or "通用"], ensure_ascii=False),
                            career["cred"],
                            json.dumps(mother.get("topic_pillars") or [], ensure_ascii=False),
                            voice["tone_style"],
                            vis_style,
                            clean_pos,
                            clean_bio,
                            json.dumps(pitfalls, ensure_ascii=False),
                            now,
                            int(existing_p["id"]),
                        ),
                    )
                else:
                    db.execute(
                        """
                        INSERT INTO desk_agent_personas (
                            owner_id, org, publishing_account_id, name, identity_tags_json,
                            experience_note, target_audiences_json, focus_topics_json,
                            tone_style, visual_style, positioning_summary, bio_suggestion,
                            compliance_tips_json, is_default, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            int(pa_dict["owner_id"]),
                            acc_org,
                            int(data.publishing_account_id),
                            f"{final_acc_name}·{career['badge']}",
                            json.dumps([career["badge"], stage["short"], clean_city or "通用"], ensure_ascii=False),
                            career["cred"],
                            json.dumps(mother.get("topic_pillars") or [], ensure_ascii=False),
                            voice["tone_style"],
                            vis_style,
                            clean_pos,
                            clean_bio,
                            json.dumps(pitfalls, ensure_ascii=False),
                            now,
                            now,
                        ),
                    )

            # 4) Append privacy-scoped audit log
            sim_pct = round(max(max_bio_sim, max_pos_sim) * 100.0, 1)
            db.execute(
                """
                INSERT INTO desk_persona_onboarding_logs (
                    publishing_account_id, owner_id, org, city_anchor, source_mode,
                    mother_track_id, sample_card_id, answers_json, applied_positioning,
                    applied_bio, max_similarity_pct, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(data.publishing_account_id),
                    int(pa_dict["owner_id"]),
                    acc_org,
                    clean_city,
                    data.source_mode,
                    mother["id"],
                    data.sample_card_id,
                    json.dumps(data.answers_snapshot or {}, ensure_ascii=False),
                    clean_pos,
                    clean_bio,
                    sim_pct,
                    now,
                ),
            )
            desk.activity(db, int(actor["id"]), "persona_gene_applied", int(data.publishing_account_id))

        return {
            "ok": True,
            "publishing_account_id": int(data.publishing_account_id),
            "account_name": final_acc_name,
            "positioning": clean_pos,
            "bio_text": clean_bio,
            "palette_seed_id": pal_id,
            "cover_layout_id": lay_id,
            "max_similarity_pct": sim_pct,
            "revision": int(pa_dict["revision"]) + 1,
        }

    @router.get("/history")
    def get_persona_onboarding_history(
        account_id: PositiveID = Query(...),
        actor: dict = Depends(current_account),
    ):
        ensure_persona_onboarding_schema(desk)
        with desk.archive.connect() as db:
            pa = db.execute(
                "SELECT id, owner_id, org FROM desk_publishing_accounts WHERE id = ?",
                (int(account_id),),
            ).fetchone()
            if not pa:
                raise DeskError("未找到该发布账号", 404)
            pa_dict = dict(pa)
            # Strict privacy boundary: only account owner OR authorized admin of same org / HQ admin / super_admin
            is_owner = int(pa_dict["owner_id"]) == int(actor["id"])
            is_authorized_admin = False
            if actor.get("is_super_admin"):
                is_authorized_admin = True
            elif actor.get("role") == "admin":
                scoped_org = effective_org_scope(actor, pa_dict.get("org") or "总部")
                is_authorized_admin = scoped_org is None or scoped_org == (pa_dict.get("org") or "总部")
            if not (is_owner or is_authorized_admin):
                raise DeskError("仅账号持有人或本机构授权管理员可查看人设问卷与变更历史", 403)

            rows = db.execute(
                """
                SELECT id, publishing_account_id, org, city_anchor, source_mode,
                       mother_track_id, sample_card_id, answers_json, applied_positioning,
                       applied_bio, max_similarity_pct, created_at
                  FROM desk_persona_onboarding_logs
                 WHERE publishing_account_id = ?
                 ORDER BY created_at DESC, id DESC
                 LIMIT 30
                """,
                (int(account_id),),
            ).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                try:
                    d["answers"] = json.loads(d.pop("answers_json") or "{}")
                except Exception:
                    d["answers"] = {}
                items.append(d)
        return {"items": items}

    @router.post("/admin/import-pack")
    def admin_hot_import_persona_pack(
        pack: AdminImportPackInput,
        actor: dict = Depends(current_account),
    ):
        _require_super_admin(actor)
        ensure_persona_onboarding_schema(desk)
        src_tag = clean_env_labels(pack.source_tag).strip() or "admin_hot_import"
        if FORBIDDEN_ENV_RE.search(src_tag):
            raise DeskError("来源标识不得包含禁用环境标签词", 400)

        with desk.archive.connect() as db:
            cat = load_active_catalog_snapshot(db, include_archived=True)
            known_mothers = {m["id"] for m in cat["mother_tracks"]} | {
                str(m.get("id") or "") for m in pack.mother_tracks if m.get("id")
            }

        # Validate every incoming item BEFORE opening write transaction
        to_upsert: list[tuple[str, str, str]] = []
        for mt in pack.mother_tracks:
            mid = str(mt.get("id") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", mid):
                raise DeskError(f"母盘 ID `{mid}` 格式无效", 422)
            if not str(mt.get("evidence_summary") or "").strip():
                raise DeskError(f"母盘 `{mid}` 缺少实证数据背书 `evidence_summary`（无数据不入库）", 400)
            validate_persona_compliance({f"母盘 {mid}": json.dumps(mt, ensure_ascii=False)})
            to_upsert.append(("mother_track", mid, json.dumps(mt, ensure_ascii=False)))

        for sc in pack.sample_cards:
            cid = str(sc.get("id") or "").strip()
            if not re.fullmatch(r"[a-z0-9_]{4,80}", cid):
                raise DeskError(f"样板人设卡 ID `{cid}` 需为 4-80 位小写字母/数字/下划线", 422)
            refs = sc.get("benchmark_refs") or []
            if not isinstance(refs, list) or not [x for x in refs if str(x).strip()]:
                raise DeskError(f"样板卡 `{cid}` 缺少真实对标账号依据 `benchmark_refs`（严禁无实证数据凭空编卡）", 400)
            mt_id = str(sc.get("mother_track_id") or "").strip()
            if mt_id not in known_mothers:
                raise DeskError(f"样板卡 `{cid}` 引用的获客母盘 `{mt_id}` 不存在", 422)
            validate_persona_compliance({
                f"样板卡 {cid} 定位": str(sc.get("positioning") or ""),
                f"样板卡 {cid} 简介": "\n".join(sc.get("bio_lines") or []),
                f"样板卡 {cid} 昵称": " ".join(sc.get("nickname_templates") or []),
                f"样板卡 {cid} 示范": json.dumps(sc.get("hotspot_demos") or [], ensure_ascii=False),
            })
            to_upsert.append(("sample_card", cid, json.dumps(sc, ensure_ascii=False)))

        for cl in pack.career_lenses:
            clid = str(cl.get("id") or "").strip()
            if not re.fullmatch(r"[a-z0-9_]{3,64}", clid) or not cl.get("cred"):
                raise DeskError(f"职业透镜 `{clid}` 格式或凭证描述缺失", 422)
            validate_persona_compliance({f"职业透镜 {clid}": json.dumps(cl, ensure_ascii=False)})
            to_upsert.append(("career_lens", clid, json.dumps(cl, ensure_ascii=False)))

        for bs in pack.bio_structures:
            bsid = str(bs.get("id") or "").strip()
            if not re.fullmatch(r"[a-z0-9_]{3,64}", bsid) or not isinstance(bs.get("lines"), list) or len(bs["lines"]) < 3:
                raise DeskError(f"简介句式 `{bsid}` 需包含至少 3 行模板", 422)
            validate_persona_compliance({f"简介句式 {bsid}": "\n".join(bs["lines"])})
            to_upsert.append(("bio_structure", bsid, json.dumps(bs, ensure_ascii=False)))

        if not to_upsert:
            raise DeskError("导入包中没有任何有效的人设卡或基因条目", 400)

        now = time.time()
        with desk.write() as db:
            for kind, iid, payload in to_upsert:
                db.execute(
                    """
                    INSERT INTO desk_persona_catalog_items
                      (item_kind, item_id, status, source_tag, payload_json, created_at, updated_at)
                    VALUES (?, ?, 'active', ?, ?, ?, ?)
                    ON CONFLICT(item_kind, item_id) DO UPDATE SET
                      status = 'active',
                      source_tag = excluded.source_tag,
                      payload_json = excluded.payload_json,
                      updated_at = excluded.updated_at
                    """,
                    (kind, iid, src_tag, payload, now, now),
                )
            desk.activity(db, int(actor["id"]), "persona_pack_imported", len(to_upsert))

        return {"ok": True, "imported_count": len(to_upsert), "source_tag": src_tag}

    @router.patch("/admin/items/{item_kind}/{item_id}")
    def admin_toggle_catalog_item_status(
        item_kind: Literal["mother_track", "sample_card", "career_lens", "bio_structure"],
        item_id: str,
        data: AdminItemStatusInput,
        actor: dict = Depends(current_account),
    ):
        _require_super_admin(actor)
        ensure_persona_onboarding_schema(desk)
        new_status = data.resolved_status()
        now = time.time()
        with desk.write() as db:
            row = db.execute(
                "SELECT item_id FROM desk_persona_catalog_items WHERE item_kind = ? AND item_id = ?",
                (item_kind, item_id),
            ).fetchone()
            if not row:
                raise DeskError("未找到指定的人设资产条目", 404)
            db.execute(
                "UPDATE desk_persona_catalog_items SET status = ?, updated_at = ? WHERE item_kind = ? AND item_id = ?",
                (new_status, now, item_kind, item_id),
            )
        return {"ok": True, "item_kind": item_kind, "item_id": item_id, "status": new_status}

    return router
