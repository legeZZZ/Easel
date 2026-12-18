"""Account-centric Mode-A rolling hotspot dispatch board, Zhipu GLM two-stage screening, and draft handoff."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Annotated, Any, Literal
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from .archive import ArchiveConflict, EVENT_TITLE, EVERGREEN_TITLE, HOUR, HotspotArchive, PLATFORM_WEIGHTS, iso
from .creations import template_draft
from .desk import DeskError, EditorialDesk
from .editorial import (
    INSURANCE_CATEGORIES,
    TRACK_DIRECTIONS,
    Track,
    ai_category,
    headline_directions,
    insurance_category,
)
from .llm_client import ContentSafetyFilterError, LLMError, call_llm_json, llm_config
from .publishing_accounts import ensure_publishing_accounts_schema
from .publishing_audiences import GROUPS as AUDIENCE_GROUPS

LOGGER = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]

INSURANCE_HINTS = re.compile(r"保险|医保|理赔|保单|重疾|医疗险|保障|报销|共济|参保|百万医疗|门诊险|长护险")
AI_HINTS = re.compile(
    r"(?i)(?<![a-z0-9])(?:ai|aigc|llm|gpt|chatgpt|deepseek|agent)(?![a-z0-9])"
    r"|人工智能|大模型|智能体|生成式|机器学习|编程开发"
)
SPORTS_HINTS = re.compile(r"运动|爬山|徒步|跑步|健身|膝盖|关节|拉伸|减脂|锻炼|户外|心率")
TOKEN_SPLIT = re.compile(r"[\s,，。、/·|；;：:（）()\-]+")
VALID_AI_CATEGORIES = ("AI科普", "AI讲解", "AI工具", "AI产业", "AI生活")
VALID_INSURANCE_CATEGORIES = tuple(INSURANCE_CATEGORIES.values())
MAX_ANGLES_PER_ITEM = 12
STAGE1_EVAL_VERSION = 2

AUDIENCE_LABELS: dict[str, str] = {
    leaf_id: leaf_label
    for _, _, leaves in AUDIENCE_GROUPS
    for leaf_id, leaf_label in leaves
}
AUDIENCE_GROUP_BY_ID: dict[str, str] = {
    leaf_id: group_id
    for group_id, _, leaves in AUDIENCE_GROUPS
    for leaf_id, _ in leaves
}

ANGLE_PREFIX_STRIP_RE = re.compile(
    r"^(?:切入点|切入角度|标题思路|封面标题|建议标题|笔记标题|推荐标题|角度\s*\d*|方案\s*\d*)[：:\-\s]+"
)
BANNED_ANGLE_PATTERNS = re.compile(
    r"事件里的健康问题|日常健康行动清单|家属就医协作清单|技术原理与边界|可复现的工具工作流|从.{1,18}视角(?:看|拆解|解读)"
)

STAGE1_SYSTEM_PROMPT = """你是健康与保险内容矩阵的总编，负责对跨平台实时热榜做第一轮选题准入筛选。
核心目标：宁缺毋滥、高度懂人性与舆论体感，只放行真正适合【健康赛道】或【保险赛道】（以及少量明确属于课外【AI赛道】）且顺应读者真实情绪重心的好题。

一、准入标准（eligible = true，必须先通过「舆论主矛盾对齐测试」）：
- **舆论主矛盾对齐测试（黄金标尺）**：普通读者刷到这条热搜（结合 `title` 与 `summary`）时，他心里真正关心、担忧或想替自己与家人确认的核心问题，必须本身就是**「疾病症状早筛、急救避险自保、饮食日用健康避坑、职场身心过劳调理、或医疗医保养老保障」**。
1. 核心直接相关：
   - health（健康赛道）：真实疾病/临床手术/症状预警、公共场所或居家安全避险、食品安全曝光与饮食营养辟谣、睡眠作息与职场抑郁过劳、运动损伤防护、慢病管理、体检早筛、节气养生。
   - insurance（保险赛道）：医保新政/基金监管/异地就医/家庭共济、个人养老金税优、商业医疗险/重疾险/意外险、家庭大病医疗康复费用规划、养老长护保障。
   - ai（课外AI赛道）：仅当话题明确围绕人工智能、大模型、智能体或AI应用变革时才标记 "ai"。
2. 顺人性的社会/生活热点自然延展（大众本就在担心安全或健康风险）：
   - 例如：极端暴雪寒潮/高温预警→防摔骨折与心脑血管防护；名人或运动员真实临床手术/公开病情→同款伤病早筛与就医常识；公共轨道交通突发故障疏散/劣质取暖神器安全隐患→现场避险自救；重大食安查处/外卖乱象→买菜点餐避坑清单。

二、反人性硬切与无关话题一票否决（eligible = false，出现以下任一情形必须直接剔除，严禁抽离局部字眼硬编科普！）：
1. **人际恶意冲突 / 故意施暴 / 治安纠纷附带伤情（严禁硬切急救！）**：
   - 如《高校女生向服务员泼热咖啡只愿赔钱》《顾客店员口角动手》《路怒别车殴打》《街头/校园肢体冲突》。此类事件大众愤怒的主矛盾是**谴责施暴者态度、道德追责与劳动者尊严**，烫伤/擦伤只是人为冲突附带结果——**严禁冷血抽离伤情硬切“热咖啡烫伤冲水急救/外伤冷敷/意外险理赔”**（在评论区属毫无共情硬蹭流量）！
2. **道德公愤 / 婚恋伦理狗血 / 极罕见机构行政失职侵权追责**：
   - 如炫富翻车、出轨婆媳骂战、医院多年前行政失职抱错婴儿换回追责（大众关注医院侵权赔偿责任，**严禁硬编“孩子体检血型不对劲别忽视/防抱错清单”等制造荒谬焦虑的伪科普**）。
3. **失联寻人 / 凶杀命案 / 自杀或独居身亡等重度悲剧**：
   - 如《3岁女童失联》《留学生长期独居身亡》，缺乏普适日常预防抓手，严禁消费悲剧。
4. **字面含身体/医疗/物品词但主矛盾完全无关**：
   - 如《考研考生须摘眼镜检查》（防作弊安检）、《欧盟因成瘾性对TikTok开罚单》（海外跨国平台反垄断监管）、《马拉松封路被指扰民》（市政交通投诉）、《小学生把重生写进作文》；以及纯时政外交、军事冲突、宏观股价、纯体育比分输赢、游戏电竞。
5. **纯娱乐明星八卦 / 猎奇吐槽（无真实临床诊疗事实）**：
   - 如明星日常产后亮相、体重身材凡尔赛、高价水果刺客或吃播猎奇吐槽。

三、传播广度（scope）：
- "broad"：全民高共鸣大热点，可拆出饮食、反差辟谣、急救红线、就医清单、运动防护等 2~5 个完全不同维度供多账号错位创作。
- "vertical"：垂直细分话题，只适合 1~2 个精准对口人设账号。

四、输出格式（仅输出严格 JSON 对象，不要任何解释文字）：
{
  "items": [
    {
      "topic_id": 123,
      "eligible": true,
      "tracks": ["health"],
      "scope": "broad",
      "anchor": "一句话点明具体的生理健康风险或医保保障锚点（12~35字）",
      "direction": "healthy_living",
      "category": null,
      "base_angle": "14~22字小红书大白话读者痛点标题（禁用“切入点：”等前缀）",
      "reject_reason": ""
    }
  ]
}
注意：
- direction 仅限："healthy_living"、"healthy_sports"、"health_insurance"、"ai_content"。
- 当 tracks 含 "insurance" 且主方向为保险时，direction 填 "health_insurance"，category 必填以下四选一："少儿保险"、"成人保险"、"理赔案例"、"新政解读"。
- 当主方向为 "ai_content" 时，category 必填以下五选一："AI科普"、"AI讲解"、"AI工具"、"AI产业"、"AI生活"。
- 当主方向为健康（healthy_living / healthy_sports）时，category 必须为 null。
- 输入中的每个 topic_id 都必须在 items 中返回一条结果。"""

STAGE2_SYSTEM_PROMPT = """你是小红书与短视频MCN矩阵的金牌主编，专精【热点-账号精准匹配】与【小红书高点击差异化切入角度】。
现在给你 1 条已通过初筛的热点话题，以及候选账号列表（含账号名、定位人设、目标受众）。

核心铁律（必须严格执行）：
一、热点-账号匹配规则（宁缺毋滥，绝不硬凑）：
1. 仔细阅读每个账号的 `positioning`（定位与人设语气）和 `audiences`。只选择人设真正契合的账号（`fit_score` 65~98 分；低于 65 分的账号直接不要输出！）。
2. 尊重人设性格差异：
   - 食养/营养类账号：只切怎么吃、食材搭配、节气调理、厨房饮食避坑；
   - 反差科普类账号：只切反常识误区辟谣（“你以为的…其实是错的”）；
   - 保命技巧/急救防护类账号：只切危险红线信号、3步急救自查、绝对不能做的动作；
   - 就医/家庭健康普及类账号：只切挂什么科、就诊前准备什么、家属照护核对清单；
   - 冷静提醒/健康搭子类账号：克制不煽情、讲常识说实话、帮读者去伪存真；
   - 运动/爬山户外类账号：只切运动损伤保护、心肺体能、户外安全装备与恢复；
   - 家庭热点封面/生活类账号：切一家老小高频生活场景痛点、居家实操防坑（含养宠家庭健康）；
   - 保险/医保类账号：只切医保报销条件、商保理赔材料清单、免责条款防坑。
3. 数量上限：若话题 `scope` 为 `"vertical"`，最多选 1~2 个最对口账号；若 `scope` 为 `"broad"`，可选 2~5 个账号，但不同账号切入维度必须完全错开！若没有真正契合的账号，`matches` 返回空数组 `[]`。
4. **反人性硬切兜底否决**：复核 `topic` 的标题与摘要，若事件主矛盾实为人际冲突泼洒殴打、道德公愤骂战、失联命案悲剧或极罕见机构行政失职纠纷（如泼热咖啡欺负店员、医院抱错婴儿追责），必须直接返回 `"matches": []`，绝不为任何账号强编急救或体检切口！

二、切入角度与小红书标题规则（决定点击率与完播交付）：
1. 为每个匹配账号生成 2 个备选切口（`angles`）：
   - `title`：直接可用的小红书封面/发布大白话标题（14~22字最佳，不低于10字不超过28字）。要有具体人群/症状/场景/数字抓手。
   - 严禁出现后台黑话与套话：绝对禁止出现“切入点”、“标题思路”、“从XX视角”、“事件里的健康问题”、“日常健康行动清单”、“科普一下”、书名号《》。
   - 同一热点分给多个账号时，各账号的 `title` 在【目标读者场景】【核心疑问】【交付动作】上必须彻底区分，字面严禁雷同！
2. 每个切口必须回答“选题三问”：
   - `hook_who`：谁刷到前2秒会停下？（具体场景人群，≤20字）
   - `deliverable`：滑完带走哪条具体可执行清单/自查法？（≤30字）
   - `comment_cta`：评论区读者会接什么话或问什么？（≤22字）

仅输出严格 JSON 对象：
{
  "matches": [
    {
      "account_id": 2,
      "fit_score": 88,
      "reason": "契合食养定位，避开临床急救，专讲换季润燥食谱（≤40字）",
      "angles": [
        {
          "title": "喉咙干痒别乱喝凉茶！3道润燥汤全家能喝",
          "hook_who": "换季嗓子干痛、怕孩子咳嗽加重的宝妈",
          "deliverable": "分寒热体质对照的3款家常食养方与忌口表",
          "comment_cta": "引导晒出自家止咳润燥做法或体质提问"
        }
      ]
    }
  ]
}"""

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

CREATE TABLE IF NOT EXISTS desk_ai_evaluated_topics (
    topic_id INTEGER PRIMARY KEY,
    first_snapshot_id INTEGER NOT NULL,
    last_snapshot_id INTEGER NOT NULL,
    best_rank INTEGER NOT NULL DEFAULT 30,
    has_summary INTEGER NOT NULL DEFAULT 0,
    recheck_count INTEGER NOT NULL DEFAULT 0,
    eligible INTEGER NOT NULL CHECK(eligible IN (0, 1)),
    tracks_json TEXT NOT NULL DEFAULT '[]',
    scope TEXT NOT NULL DEFAULT 'vertical' CHECK(scope IN ('broad', 'vertical')),
    anchor TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT 'healthy_living',
    category TEXT,
    base_angle TEXT NOT NULL DEFAULT '',
    reject_reason TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    model TEXT NOT NULL DEFAULT '',
    stage2_status TEXT NOT NULL DEFAULT 'pending' CHECK(stage2_status IN ('pending', 'done', 'failed')),
    stage2_accounts_sig TEXT NOT NULL DEFAULT '',
    stage2_retries INTEGER NOT NULL DEFAULT 0,
    eval_version INTEGER NOT NULL DEFAULT 1,
    evaluated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_ai_evaluated_topics_snap
    ON desk_ai_evaluated_topics(eligible, last_snapshot_id DESC);

CREATE TABLE IF NOT EXISTS desk_ai_account_angles (
    topic_id INTEGER NOT NULL,
    publishing_account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id),
    fit_score REAL NOT NULL DEFAULT 70,
    angles_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    model TEXT NOT NULL,
    account_sig TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY(topic_id, publishing_account_id)
);
CREATE INDEX IF NOT EXISTS desk_ai_account_angles_acc
    ON desk_ai_account_angles(publishing_account_id, topic_id);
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


def parse_audience_ids(raw: list[str] | str | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x) in AUDIENCE_LABELS]
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x) in AUDIENCE_LABELS]
    except Exception:
        pass
    return []


def format_audience_labels(raw: list[str] | str | None) -> list[str]:
    return [AUDIENCE_LABELS[aid] for aid in parse_audience_ids(raw) if aid in AUDIENCE_LABELS]


def infer_account_track(positioning: str, audience_ids: list[str] | str | None = None) -> Track:
    text = positioning or ""
    if INSURANCE_HINTS.search(text):
        return "insurance"
    if AI_HINTS.search(text):
        return "ai"
    aud_ids = parse_audience_ids(audience_ids)
    if aud_ids:
        groups = {AUDIENCE_GROUP_BY_ID.get(aid) for aid in aud_ids} - {None}
        if groups == {"protection"}:
            return "insurance"
        if groups == {"ai"}:
            return "ai"
    return "health"


def compute_account_sig(acc: dict) -> str:
    aud = sorted(parse_audience_ids(acc.get("audience_ids")))
    track = infer_account_track(acc.get("positioning", ""), aud)
    raw = f"{acc['id']}|{acc.get('name','')}|{acc.get('positioning','')}|{','.join(aud)}|{track}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def compute_accounts_signature(accounts: list[dict]) -> str:
    parts = sorted(compute_account_sig(a) for a in accounts)
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def short_topic_name(title: str) -> str:
    cleaned = re.sub(r"^[#【\[「『]+|[#】\]」』]+$", "", title.strip())
    return cleaned[:12] + ("…" if len(cleaned) > 12 else "")


LEADING_TAG_RE = re.compile(r"^(?:【[^】]{1,14}】|\[[^\]]{1,14}\])\s*")
INLINE_TITLE_EXTRACT_RE = re.compile(r"(?:^|[；;，,。\n])\s*(?:建议)?标题(?:思路)?[：:\s]*([^\n；;]{8,36})")


def sanitize_angle_title(raw_title: str) -> str:
    raw = (raw_title or "").strip()
    if not raw:
        return ""
    m_inline = INLINE_TITLE_EXTRACT_RE.search(raw)
    if m_inline:
        raw = m_inline.group(1).strip()
    else:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        raw = lines[0] if lines else raw
    cleaned = LEADING_TAG_RE.sub("", raw)
    cleaned = ANGLE_PREFIX_STRIP_RE.sub("", cleaned)
    cleaned = LEADING_TAG_RE.sub("", cleaned)
    cleaned = cleaned.strip(" \t\r\n\"'“”‘’《》")
    if cleaned.startswith("【") and cleaned.endswith("】"):
        cleaned = cleaned[1:-1].strip()
    cleaned = re.sub(r"[《》]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:48]


def is_valid_editorial_title(title: str) -> bool:
    if len(title) < 8 or len(title) > 36:
        return False
    if BANNED_ANGLE_PATTERNS.search(title):
        return False
    return True


def titles_too_similar(title_a: str, title_b: str, threshold: float = 0.58) -> bool:
    a = re.sub(r"[^\w\u4e00-\u9fff]", "", title_a.lower())
    b = re.sub(r"[^\w\u4e00-\u9fff]", "", title_b.lower())
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) >= 8 and (a in b or b in a)):
        return True
    return SequenceMatcher(None, a, b).ratio() > threshold


def compose_three_questions_desc(angle_obj: dict) -> str:
    hook = str(angle_obj.get("hook_who") or "").strip(" ｜|。")
    deliverable = str(angle_obj.get("deliverable") or "").strip(" ｜|。")
    cta = str(angle_obj.get("comment_cta") or "").strip(" ｜|。")
    parts = []
    if hook:
        parts.append(f"谁会停：{hook[:28]}")
    if deliverable:
        parts.append(f"内页交付：{deliverable[:42]}")
    if cta:
        parts.append(f"评论接话：{cta[:30]}")
    if parts:
        return "｜".join(parts)[:200]
    fallback = str(angle_obj.get("desc") or "").strip()
    return (fallback or "对照榜单事实整理目标读者可直接自查的行动清单")[:200]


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


def compute_topic_age_hours(topic: dict, ref_snapshot_id: int) -> float:
    last_seen = topic.get("last_seen_at")
    if last_seen:
        try:
            seen_ts = datetime.fromisoformat(str(last_seen)).timestamp()
            return max(0.0, (ref_snapshot_id - seen_ts) / 3600.0)
        except Exception:
            pass
    last_snap = topic.get("last_snapshot_id")
    if last_snap:
        return max(0.0, (ref_snapshot_id - int(last_snap)) / 3600.0)
    return 0.0


def classify_topic_pool(topic: dict, ref_snapshot_id: int, override: str | None) -> str | None:
    if override == "dismissed":
        return None
    if override in ("hot", "evergreen"):
        return override
    age_hours = compute_topic_age_hours(topic, ref_snapshot_id)
    heat = float(topic.get("heat_score") or 0.0)
    in_board = bool(topic.get("in_board"))
    if age_hours > 168.0 and not in_board:
        return None
    if age_hours <= 24.0 and heat > 0.0:
        if topic.get("topic_kind") == "event":
            return "hot"
        if topic.get("ai_eligible") and topic.get("topic_kind") != "evergreen":
            return "hot"
    if age_hours <= 168.0:
        return "evergreen"
    return None


def load_effective_overrides(db, target_day_key: str) -> dict[int, str]:
    min_day_key = (date.fromisoformat(target_day_key) - timedelta(days=7)).isoformat()
    out: dict[int, str] = {}
    for r in db.execute("""
        SELECT day_key, topic_id, pool_override
        FROM desk_topic_overrides
        WHERE day_key >= ? AND day_key <= ?
        ORDER BY day_key ASC, updated_at ASC
    """, (min_day_key, target_day_key)).fetchall():
        tid = int(r["topic_id"])
        ov = r["pool_override"]
        if r["day_key"] == target_day_key:
            out[tid] = ov
        elif ov == "dismissed":
            out[tid] = "dismissed"
        else:
            out.pop(tid, None)
    return out


def load_recent_locked_topics(db, target_day_key: str) -> dict[int, set[int]]:
    min_day_key = (date.fromisoformat(target_day_key) - timedelta(days=7)).isoformat()
    locked: dict[int, set[int]] = {}
    for r in db.execute("""
        SELECT publishing_account_id, topic_id
        FROM desk_account_dispatches
        WHERE day_key >= ? AND day_key < ? AND state IN ('confirmed', 'drafted')
    """, (min_day_key, target_day_key)).fetchall():
        locked.setdefault(int(r["publishing_account_id"]), set()).add(int(r["topic_id"]))
    return locked


def collect_merged_topics(archive: HotspotArchive, snapshot_id: int, overrides: dict[int, str]) -> list[dict]:
    with archive.connect() as db:
        ai_eval_rows = {
            int(r["topic_id"]): dict(r)
            for r in db.execute(
                "SELECT * FROM desk_ai_evaluated_topics WHERE first_snapshot_id <= ?",
                (snapshot_id,),
            ).fetchall()
        }
        has_prof_tbl = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_topic_profiles'"
        ).fetchone()
        vetoed_profile_tids: set[int] = set()
        if has_prof_tbl:
            p_cols = {str(r[1]) for r in db.execute("PRAGMA table_info(desk_ai_topic_profiles)").fetchall()}
            if "editorial_tier" in p_cols:
                vetoed_profile_tids = {
                    int(r["topic_id"])
                    for r in db.execute(
                        "SELECT topic_id FROM desk_ai_topic_profiles WHERE editorial_tier = 'X' OR curated_eligible = 0"
                    ).fetchall()
                }

    merged: dict[int, dict] = {}
    for track in ("health", "insurance", "ai"):
        for item in archive.spotlight(snapshot_id, track=track, workbench=True, include_angles=True):
            tid = int(item["topic_id"])
            if tid in vetoed_profile_tids and overrides.get(tid) not in ("hot", "evergreen"):
                continue
            eval_row = ai_eval_rows.get(tid)
            raw_angles = list(item.get("grok_angles") or [])
            if eval_row and not eval_row["eligible"]:
                # Strip stale self-generated glm-* angles once Stage-1 revokes eligibility
                raw_angles = [a for a in raw_angles if not str(a.get("run_id") or "").startswith("glm-")]
            has_external_angles = any(
                not str(a.get("run_id") or "").startswith("glm-")
                for a in raw_angles
            )
            if eval_row and not eval_row["eligible"] and not has_external_angles and overrides.get(tid) not in ("hot", "evergreen"):
                continue

            enriched = {
                **item,
                "grok_angles": raw_angles,
                "ai_eligible": bool(eval_row and eval_row["eligible"]),
                "scope": eval_row["scope"] if eval_row else "broad",
                "anchor": eval_row["anchor"] if eval_row else "",
            }
            pool = classify_topic_pool(enriched, snapshot_id, overrides.get(tid))
            if pool is None:
                continue

            tagged_angles = [{**ang, "track": ang.get("track") or track} for ang in raw_angles]
            existing = merged.get(tid)
            if existing is None:
                merged[tid] = {
                    **enriched,
                    "primary_track": track,
                    "tracks": [track],
                    "pool": pool,
                    "grok_angles": tagged_angles,
                }
            else:
                if track not in existing["tracks"]:
                    existing["tracks"].append(track)
                if float(item["heat_score"]) > float(existing["heat_score"]):
                    existing["heat_score"] = item["heat_score"]
                    existing["primary_track"] = track
                if pool == "hot":
                    existing["pool"] = "hot"
                seen_angles = {(a.get("run_id"), a.get("result_index"), a.get("track")) for a in existing["grok_angles"]}
                for ang in tagged_angles:
                    key = (ang.get("run_id"), ang.get("result_index"), ang.get("track"))
                    if key not in seen_angles:
                        seen_angles.add(key)
                        existing["grok_angles"].append(ang)

    # Supplement any AI-eligible topics within 7d window that fell outside archive.spotlight's LIMIT 20 inference window
    missing_eligible_ids = [
        tid for tid, erow in ai_eval_rows.items()
        if erow["eligible"]
        and tid not in merged
        and tid not in vetoed_profile_tids
        and overrides.get(tid) != "dismissed"
        and int(erow["first_snapshot_id"]) <= snapshot_id
        and int(erow["last_snapshot_id"]) >= snapshot_id - 168 * HOUR
    ]
    if missing_eligible_ids:
        with archive.connect() as db:
            entry_rows = db.execute("""
                SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.url, e.summary, s.label
                FROM hourly_entries e
                JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
                WHERE e.topic_id IN (SELECT value FROM json_each(?))
                  AND e.snapshot_id BETWEEN ? AND ?
                  AND s.status = 'fresh'
                ORDER BY e.snapshot_id DESC, e.rank ASC
            """, (json.dumps(missing_eligible_ids), snapshot_id - 168 * HOUR, snapshot_id)).fetchall()
        by_tid: dict[int, list[dict]] = {}
        for r in entry_rows:
            by_tid.setdefault(int(r["topic_id"]), []).append(dict(r))
        for tid, erows in by_tid.items():
            eval_row = ai_eval_rows[tid]
            last_snap = max(int(r["snapshot_id"]) for r in erows)
            latest_signals_map: dict[str, dict] = {}
            for r in erows:
                if int(r["snapshot_id"]) == last_snap and r["platform"] not in latest_signals_map:
                    latest_signals_map[r["platform"]] = r
            signals = sorted(latest_signals_map.values(), key=lambda s: int(s["rank"]))
            rank_pts = sum(PLATFORM_WEIGHTS.get(s["platform"], 1) * (31 - int(s["rank"])) / 3 for s in signals)
            age_h = max(0.0, (snapshot_id - last_snap) / HOUR)
            heat = round(max(0.0, rank_pts) * (2 ** (-age_h / 6.0)), 1)
            tracks = [t for t in json.loads(eval_row["tracks_json"] or "[]") if t in ("health", "insurance", "ai")] or ["health"]
            if any(EVENT_TITLE.search(s["title"]) for s in signals):
                synth_kind = "event"
            elif any(EVERGREEN_TITLE.search(s["title"]) for s in signals):
                synth_kind = "evergreen"
            else:
                synth_kind = "topic"
            synth = {
                "topic_id": tid,
                "title": signals[0]["title"] if signals else eval_row["base_angle"],
                "heat_score": heat,
                "in_board": last_snap == snapshot_id,
                "last_seen_at": iso(last_snap),
                "last_snapshot_id": last_snap,
                "topic_kind": synth_kind,
                "signals": signals,
                "ai_eligible": True,
                "scope": eval_row["scope"],
                "anchor": eval_row["anchor"],
                "primary_track": tracks[0],
                "tracks": tracks,
                "grok_angles": [{
                    "angle": eval_row["base_angle"],
                    "reason": eval_row["anchor"],
                    "direction": eval_row["direction"],
                    "category": eval_row["category"],
                    "track": tracks[0],
                    "run_id": None,
                    "result_index": None,
                }] if eval_row["base_angle"] else [],
            }
            pool = classify_topic_pool(synth, snapshot_id, overrides.get(tid))
            if pool is not None:
                synth["pool"] = pool
                merged[tid] = synth

    # Offline fallback only when zero topics were matched AND AI hasn't screened this window yet
    if not merged and not ai_eval_rows:
        for item in archive.spotlight(snapshot_id, track=None, workbench=True, unmatched=True):
            tid = int(item["topic_id"])
            pool = classify_topic_pool(item, snapshot_id, overrides.get(tid))
            if pool is None:
                continue
            detected_tracks = [
                tr for tr in ("health", "insurance", "ai")
                if headline_directions([item["title"]], tr)
            ] or ["health"]
            merged[tid] = {
                **item,
                "ai_eligible": False,
                "scope": "broad",
                "anchor": "",
                "primary_track": detected_tracks[0],
                "tracks": detected_tracks,
                "pool": pool,
                "grok_angles": [],
            }

    for tid, t in merged.items():
        eval_row = ai_eval_rows.get(tid)
        if eval_row and eval_row["eligible"]:
            for tr in json.loads(eval_row["tracks_json"] or "[]"):
                if tr in ("health", "insurance", "ai") and tr not in t["tracks"]:
                    t["tracks"].append(tr)

    return sorted(
        merged.values(),
        key=lambda t: (0 if t["pool"] == "hot" else 1, -float(t["heat_score"]), int(t["topic_id"])),
    )


def normalize_direction_and_category(
    track: Track,
    raw_direction: str | None,
    raw_category: str | None,
    angle_title: str,
    angle_desc: str,
    topic_title: str,
) -> tuple[str, str | None]:
    valid_dirs = TRACK_DIRECTIONS[track]
    if track == "insurance":
        direction = "health_insurance"
        cat = insurance_category(raw_category, angle_title, angle_desc, topic_title)
        category = cat if cat in VALID_INSURANCE_CATEGORIES else "成人保险"
    elif track == "ai":
        direction = "ai_content"
        if raw_category in VALID_AI_CATEGORIES:
            category = raw_category
        else:
            category = ai_category(angle_title, angle_desc) or "AI科普"
    else:
        if raw_direction in valid_dirs:
            direction = raw_direction
        elif SPORTS_HINTS.search(f"{angle_title} {angle_desc} {topic_title}"):
            direction = "healthy_sports"
        else:
            direction = "healthy_living"
        category = None
    return direction, category


def build_clean_fallback_angles(account_row: dict, topic: dict, acc_track: Track) -> tuple[list[dict], str]:
    short_t = short_topic_name(topic["title"])
    pos = account_row.get("positioning", "")
    persona_short = pos.split("，")[0].split("。")[0].split("|")[0].strip()[:16] or account_row["name"]

    if acc_track == "insurance":
        candidates = [
            (f"{short_t}：报销条件与理赔材料3步核对", "谁会停：近期有就医报销或配置医疗险需求的家庭｜内页交付：报销起付线、目录范围与必留单据清单｜评论接话：异地或门诊能否报销提问"),
            (f"遇到{short_t}，已有保单先查这3条免责细节", "谁会停：手里有医疗险/重疾险怕踩坑的投保人｜内页交付：就诊医院等级、等待期与报案时限自查表｜评论接话：引导对照自家保单条款留言"),
        ]
    elif acc_track == "ai":
        candidates = [
            (f"{short_t}实测：普通人能直接用上的3个场景", "谁会停：想用AI提效但怕踩坑的职场人｜内页交付：真实可用边界、操作步骤与替代方案｜评论接话：你最想拿它解决哪一步工作"),
            (f"别只看热闹！{short_t}背后的真实门槛与用法", "谁会停：关注AI新工具落地的创作者｜内页交付：核心亮点与不适用场景一页对比｜评论接话：实测体验交流"),
        ]
    elif re.search(r"食养|营养|饮食|吃", pos):
        candidates = [
            (f"从{short_t}看日常怎么吃：3道家常搭配避坑", "谁会停：负责全家三餐、注重食养调理的读者｜内页交付：宜吃与少吃清单及家常替代表｜评论接话：晒出日常餐桌做法或体质提问"),
            (f"别再盲目忌口！{short_t}背后的饮食营养真相", "谁会停：容易被饮食传言困扰的养生人群｜内页交付：3条科学吃法与分量参照｜评论接话：日常食材搭配答疑"),
        ]
    elif re.search(r"反差|辟谣|敲黑板", pos):
        candidates = [
            (f"别再做错了！关于{short_t}最容易踩的3个误区", "谁会停：习惯凭经验处理却越弄越糟的读者｜内页交付：常见错误做法 vs 正确应对对照卡｜评论接话：你中了哪一条误区"),
            (f"以为在养生其实伤身？{short_t}的真相反着来", "谁会停：对反常识健康真相好奇的年轻读者｜内页交付：3个反直觉医学常识与自查信号｜评论接话：身边长辈常见误区吐槽"),
        ]
    elif re.search(r"保命|急救|应急", pos):
        candidates = [
            (f"关键时刻能救命！{short_t}出现这3个信号立刻就医", "谁会停：担心突发风险、想存下应急口诀的读者｜内页交付：红线预警症状与黄金处置3步卡｜评论接话：转发家人群提醒"),
            (f"遇到{short_t}千万别硬扛，记住这套自查自救顺序", "谁会停：独自居住或家有老人孩子的照护者｜内页交付：能做与绝对不能做的急救红黑榜｜评论接话：家庭常备应急准备提问"),
        ]
    elif SPORTS_HINTS.search(pos):
        candidates = [
            (f"爱运动的人注意！{short_t}背后的体能与关节保护", "谁会停：有爬山徒步或日常运动习惯的人群｜内页交付：运动前后自查指标与恢复动作清单｜评论接话：运动后身体反馈交流"),
            (f"结合{short_t}聊聊：安全锻炼不伤身的3条底线", "谁会停：想靠运动改善体质的新手｜内页交付：强度控制、装备准备与停止信号｜评论接话：个人运动习惯答疑"),
        ]
    elif re.search(r"就医|家庭|门诊", pos):
        candidates = [
            (f"去医院前先看！{short_t}挂什么科、准备哪3样信息", "谁会停：准备带家人就诊却怕跑冤枉路的家属｜内页交付：科室选择、症状记录表与必问医生3句话｜评论接话：就诊经历与检查单疑问"),
            (f"一家老小都要懂：{short_t}居家观察与就医分界线", "谁会停：负责家庭健康管理的照护者｜内页交付：居家护理要点与必须去医院的指征｜评论接话：家庭照护细节提问"),
        ]
    else:
        candidates = [
            (f"{short_t}冲上热搜，普通人最该先自查这3件事", f"谁会停：刷到新闻担心自己与家人中招的读者｜内页交付：结合「{persona_short}」整理的3步自查与避坑清单｜评论接话：对照自身习惯留言打卡"),
            (f"把{short_t}讲透：不焦虑、直接照做的实用防护卡", "谁会停：讨厌贩卖焦虑、只想要靠谱结论的读者｜内页交付：已证实事实、高危人群与日常防护动作｜评论接话：你最关心的细节提问"),
        ]

    angles: list[dict] = []
    for raw_t, desc in candidates:
        clean_t = sanitize_angle_title(raw_t)
        direction, category = normalize_direction_and_category(acc_track, None, None, clean_t, desc, topic["title"])
        angles.append({
            "title": clean_t,
            "desc": desc,
            "direction": direction,
            "category": category,
        })
    reason = f"契合「{persona_short}」人设定位，热度 {topic['heat_score']}。"
    return angles, reason


def build_angles_for_account(
    archive: HotspotArchive,
    account_row: dict,
    topic: dict,
    snapshot_id: int,
    acc_track: Track,
    stage2_entry: dict | None = None,
) -> tuple[list[dict], str, str]:
    if stage2_entry and stage2_entry.get("angles"):
        normalized: list[dict] = []
        for ang in stage2_entry["angles"][:3]:
            clean_t = sanitize_angle_title(ang.get("title", ""))
            if not clean_t:
                continue
            desc = (ang.get("desc") or compose_three_questions_desc(ang))[:200]
            direction, category = normalize_direction_and_category(
                acc_track, ang.get("direction"), ang.get("category"), clean_t, desc, topic["title"],
            )
            normalized.append({
                "title": clean_t,
                "desc": desc,
                "direction": direction,
                "category": category,
            })
        if normalized:
            return normalized, (stage2_entry.get("reason") or "AI 结合账号人设深度匹配")[:200], "glm"

    angles: list[dict] = []
    for ga in topic.get("grok_angles") or []:
        if ga.get("track") and ga.get("track") != acc_track:
            continue
        title = sanitize_angle_title(ga.get("angle") or "")
        if not title or BANNED_ANGLE_PATTERNS.search(title):
            continue
        desc = (ga.get("reason") or "对照榜单来源整理读者可直接执行的核对清单")[:200]
        direction, category = normalize_direction_and_category(
            acc_track, ga.get("direction"), ga.get("category"), title, desc, topic["title"],
        )
        angles.append({
            "title": title,
            "desc": desc,
            "direction": direction,
            "category": category,
            "run_id": ga.get("run_id"),
            "result_index": ga.get("result_index"),
        })
        if len(angles) >= 2:
            break

    fallback_angles, fallback_reason = build_clean_fallback_angles(account_row, topic, acc_track)
    for fb in fallback_angles:
        if len(angles) >= 3:
            break
        if all(not titles_too_similar(existing["title"], fb["title"]) for existing in angles):
            angles.append(fb)

    origin = "grok" if any(a.get("run_id") for a in angles) else "rule"
    anchor_note = f"（锚点：{topic['anchor'][:28]}）" if topic.get("anchor") else ""
    persona_short = account_row.get("positioning", "").split("，")[0].split("。")[0].split("|")[0].strip()[:16]
    reason = f"匹配「{persona_short or account_row['name']}」{anchor_note}，热度 {topic['heat_score']}。" if origin != "glm" else fallback_reason
    return angles[:3], reason[:200], origin


def score_topic_for_account(
    account_row: dict,
    acc_track: Track,
    kw_list: list[str],
    topic: dict,
    stage2_entry: dict | None = None,
    global_assigned_count: int = 0,
) -> float:
    score = float(topic.get("heat_score") or 0.0)
    if stage2_entry:
        score += 140.0 + float(stage2_entry.get("fit_score") or 70.0)
    if acc_track in topic.get("tracks", []):
        score += 35.0
    track_angles = [
        a.get("angle", "")
        for a in (topic.get("grok_angles") or [])
        if not a.get("track") or a.get("track") == acc_track
    ]
    text = topic["title"] + " " + topic.get("anchor", "") + " " + " ".join(track_angles)
    hits = sum(1 for kw in kw_list if kw in text)
    score += hits * 18.0
    score -= 6.0 * global_assigned_count
    return score


def rank_candidates_for_account(
    account_row: dict,
    acc_track: Track,
    kw_list: list[str],
    topics: list[dict],
    *,
    stage2_for_acc: dict[int, dict] | None = None,
    stage2_done_topics: set[int] | None = None,
    global_counts: dict[int, int] | None = None,
) -> list[dict]:
    s2_acc = stage2_for_acc or {}
    s2_done = stage2_done_topics or set()
    g_counts = global_counts or {}

    def allowed(topic: dict) -> bool:
        tid = int(topic["topic_id"])
        if tid in s2_acc:
            return True
        if tid in s2_done:
            # Stage 2 explicitly evaluated this topic against active personas and rejected this account (<65 fit)
            return False
        if acc_track not in topic.get("tracks", []):
            return False
        if (s2_acc or s2_done) and kw_list:
            # When AI Stage-2 is active, unscreened legacy evergreen topics must match at least 1 persona keyword
            track_angles = [
                a.get("angle", "")
                for a in (topic.get("grok_angles") or [])
                if not a.get("track") or a.get("track") == acc_track
            ]
            blob = topic["title"] + " " + topic.get("anchor", "") + " " + " ".join(track_angles)
            return any(kw in blob for kw in kw_list)
        return True

    eligible_topics = [t for t in topics if allowed(t)]
    same_hot = sorted(
        [t for t in eligible_topics if t["pool"] == "hot"],
        key=lambda t: -score_topic_for_account(
            account_row, acc_track, kw_list, t, s2_acc.get(int(t["topic_id"])), g_counts.get(int(t["topic_id"]), 0),
        ),
    )
    same_ever = sorted(
        [t for t in eligible_topics if t["pool"] == "evergreen"],
        key=lambda t: -score_topic_for_account(
            account_row, acc_track, kw_list, t, s2_acc.get(int(t["topic_id"])), g_counts.get(int(t["topic_id"]), 0),
        ),
    )
    if same_hot or same_ever or s2_done:
        return same_hot + same_ever

    # Only fall back across tracks when offline raw snapshot has zero track-tagged topics and zero Stage 2 runs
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
    """Legacy xAI direct batch helper kept compatible for unit tests and xAI-only environments."""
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
                {"title": sanitize_angle_title(str(a.get("title", "")))[:60], "desc": str(a.get("desc", "")).strip()[:200]}
                for a in (entry.get("angles") or [])
                if sanitize_angle_title(str(a.get("title", "")))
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
    hours = int(round(compute_topic_age_hours(topic, snapshot_id)))
    prefix = "实时" if topic["pool"] == "hot" else "常青"
    if topic.get("in_board") or hours == 0:
        age = "当前在榜"
    elif hours < 24:
        age = f"{hours}h前"
    else:
        age = f"{max(1, hours // 24)}天前"
    return f"{prefix} · {age} · 热度{topic['heat_score']}"


def topic_summary_and_source(archive: HotspotArchive, topic: dict, snapshot_id: int) -> tuple[str, str]:
    signals = topic.get("signals") or []
    source = " / ".join(dict.fromkeys(s.get("label") or s.get("platform", "") for s in signals[:3])) or "跨平台热榜"
    evidence = archive.topic_evidence(int(topic["topic_id"]), snapshot_id)
    summaries = [row["summary"].strip() for row in evidence if (row.get("summary") or "").strip()]
    if summaries:
        summary = summaries[0][:220]
    elif topic.get("anchor"):
        summary = str(topic["anchor"])[:220]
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


class DispatchEngine:
    """Singleton coordinator for hourly Stage-1/Stage-2 LLM evaluation and Mode-A slot reconciliation."""

    def __init__(self, desk: EditorialDesk) -> None:
        self.desk = desk
        self.archive = desk.archive
        self.eval_lock = threading.Lock()
        self.reconcile_lock = threading.Lock()
        self.ensure_schema()

    def ensure_schema(self) -> None:
        ensure_publishing_accounts_schema(self.archive)
        with self.desk.write() as db:
            db.executescript(SCHEMA)
            cols = {str(r[1]) for r in db.execute("PRAGMA table_info(desk_ai_evaluated_topics)").fetchall()}
            if "eval_version" not in cols:
                db.execute("ALTER TABLE desk_ai_evaluated_topics ADD COLUMN eval_version INTEGER NOT NULL DEFAULT 1")

    def load_active_accounts(self, db, org_filter: str | None = None) -> list[dict]:
        rows = [dict(r) for r in db.execute("""
            SELECT p.id, p.owner_id, a.display_name AS owner_name, p.platform, p.name, p.positioning, p.audience_ids, p.org
            FROM desk_publishing_accounts p
            JOIN desk_accounts a ON a.id = p.owner_id
            WHERE p.active = 1 AND (? IS NULL OR p.org = ?)
            ORDER BY p.id
        """, (org_filter, org_filter)).fetchall()]
        for acc in rows:
            acc["audience_labels"] = format_audience_labels(acc.get("audience_ids"))
            acc["track"] = infer_account_track(acc["positioning"], acc.get("audience_ids"))
            acc["account_sig"] = compute_account_sig(acc)
        return rows

    def load_stage2_state(
        self, db, snapshot_id: int, accounts: list[dict]
    ) -> tuple[dict[int, dict[int, dict]], dict[int, set[int]]]:
        if not snapshot_id or not accounts:
            return {}, {}
        sig_by_acc = {int(a["id"]): a["account_sig"] for a in accounts}
        done_by_acc: dict[int, set[int]] = {int(a["id"]): set() for a in accounts}
        has_llm = bool(llm_config())
        for r in db.execute("""
            SELECT topic_id, scope, stage2_status, stage2_accounts_sig
            FROM desk_ai_evaluated_topics
            WHERE eligible = 1 AND first_snapshot_id <= ?
        """, (snapshot_id,)).fetchall():
            tid = int(r["topic_id"])
            eval_sigs = {s for s in (r["stage2_accounts_sig"] or "").split(",") if s}
            if r["stage2_status"] == "done" and eval_sigs:
                for aid, asig in sig_by_acc.items():
                    if asig in eval_sigs:
                        done_by_acc[aid].add(tid)
            elif has_llm and r["stage2_status"] == "pending" and r["scope"] == "vertical":
                for aid in sig_by_acc:
                    done_by_acc[aid].add(tid)

        s2_by_acc: dict[int, dict[int, dict]] = {}
        for r in db.execute("""
            SELECT a.topic_id, a.publishing_account_id, a.fit_score, a.angles_json, a.reason, a.model, a.account_sig
            FROM desk_ai_account_angles a
            JOIN desk_ai_evaluated_topics t ON t.topic_id = a.topic_id
            WHERE t.eligible = 1 AND t.first_snapshot_id <= ?
        """, (snapshot_id,)).fetchall():
            aid = int(r["publishing_account_id"])
            expected_sig = sig_by_acc.get(aid)
            if not expected_sig or (r["account_sig"] and r["account_sig"] != expected_sig):
                continue
            try:
                angs = json.loads(r["angles_json"])
            except Exception:
                angs = []
            if not angs:
                continue
            s2_by_acc.setdefault(aid, {})[int(r["topic_id"])] = {
                "fit_score": float(r["fit_score"]),
                "angles": angs,
                "reason": r["reason"],
                "model": r["model"],
            }
        return s2_by_acc, done_by_acc

    def _call_stage1_chunk_with_bisect(self, chunk: list[dict]) -> tuple[list[dict], str]:
        payload = {
            "topics": [
                {
                    "topic_id": c["topic_id"],
                    "title": c["title"],
                    "platforms": c["platforms"],
                    "best_rank": c["best_rank"],
                    "summary": c["summary"][:160],
                }
                for c in chunk
            ],
        }
        try:
            data, used_model = call_llm_json(STAGE1_SYSTEM_PROMPT, payload, max_tokens=3000, timeout=35)
            items = data.get("items") if isinstance(data.get("items"), list) else []
            return items, used_model
        except ContentSafetyFilterError:
            if len(chunk) <= 1:
                only = chunk[0]
                LOGGER.warning("Stage-1 content safety filter isolated topic_id=%s", only["topic_id"])
                return [{
                    "topic_id": only["topic_id"],
                    "eligible": False,
                    "tracks": [],
                    "scope": "vertical",
                    "anchor": "",
                    "direction": "healthy_living",
                    "category": None,
                    "base_angle": "",
                    "reject_reason": "safety_filter",
                }], "safety-filter"
            mid = len(chunk) // 2
            left_items, m1 = self._call_stage1_chunk_with_bisect(chunk[:mid])
            right_items, m2 = self._call_stage1_chunk_with_bisect(chunk[mid:])
            model_name = m1 if m1 != "safety-filter" else m2
            return left_items + right_items, model_name

    def run_stage1_screening(self, stop: Any = None, *, target_snapshot_id: int | None = None) -> dict:
        if not llm_config():
            return {"evaluated": 0, "new_eligible": 0, "model": None}

        with self.archive.connect() as db:
            if target_snapshot_id is None:
                snap_row = db.execute(
                    "SELECT id FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if not snap_row:
                    return {"evaluated": 0, "new_eligible": 0, "model": None}
                latest_snap = int(snap_row["id"])
            else:
                latest_snap = int(target_snapshot_id)

            raw_rows = db.execute("""
                SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.summary, s.label
                FROM hourly_entries e
                JOIN hourly_runs r ON r.id = e.snapshot_id AND r.completed_at IS NOT NULL
                JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
                WHERE e.snapshot_id BETWEEN ? AND ?
                  AND s.status = 'fresh'
                  AND e.rank BETWEEN 1 AND 30
                ORDER BY e.snapshot_id DESC, e.rank ASC
            """, (latest_snap - 24 * HOUR, latest_snap)).fetchall()

            existing_eval = {
                int(r["topic_id"]): dict(r)
                for r in db.execute("SELECT * FROM desk_ai_evaluated_topics").fetchall()
            }
            has_prof_tbl = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_topic_profiles'"
            ).fetchone()
            profile_context_by_tid: dict[int, str] = {}
            if has_prof_tbl:
                for pr in db.execute(
                    "SELECT topic_id, what_happened, public_focus FROM desk_ai_topic_profiles WHERE what_happened != '' OR public_focus != ''"
                ).fetchall():
                    wh = (pr["what_happened"] or "").strip()
                    pf = (pr["public_focus"] or "").strip()
                    ctx_str = f"{wh} 舆论焦点：{pf}".strip() if pf else wh
                    if ctx_str:
                        profile_context_by_tid[int(pr["topic_id"])] = ctx_str[:220]

        if not raw_rows:
            return {"evaluated": 0, "new_eligible": 0, "model": None}

        candidates_map: dict[int, dict] = {}
        for r in raw_rows:
            tid = int(r["topic_id"])
            snap = int(r["snapshot_id"])
            rank = int(r["rank"])
            summ = (r["summary"] or "").strip()
            c = candidates_map.get(tid)
            if c is None:
                candidates_map[tid] = {
                    "topic_id": tid,
                    "first_snapshot_id": snap,
                    "last_snapshot_id": snap,
                    "best_rank": rank,
                    "title": r["title"],
                    "summary": summ,
                    "platforms": [r["label"] or r["platform"]],
                    "evidence": [{"snapshot_id": snap, "platform": r["platform"], "rank": rank}],
                    "seen_ev": {(snap, r["platform"])},
                }
            else:
                c["first_snapshot_id"] = min(c["first_snapshot_id"], snap)
                c["last_snapshot_id"] = max(c["last_snapshot_id"], snap)
                c["best_rank"] = min(c["best_rank"], rank)
                if not c["summary"] and summ:
                    c["summary"] = summ
                lbl = r["label"] or r["platform"]
                if lbl not in c["platforms"] and len(c["platforms"]) < 4:
                    c["platforms"].append(lbl)
                ev_key = (snap, r["platform"])
                if ev_key not in c["seen_ev"] and len(c["evidence"]) < 5:
                    c["seen_ev"].add(ev_key)
                    c["evidence"].append({"snapshot_id": snap, "platform": r["platform"], "rank": rank})

        to_screen: list[dict] = []
        fresh_last_snap_updates: list[tuple[int, int, int]] = []
        for tid, cand in candidates_map.items():
            if tid in profile_context_by_tid and len(profile_context_by_tid[tid]) > len(cand["summary"]):
                cand["summary"] = profile_context_by_tid[tid]
            has_summ = 1 if len(cand["summary"]) >= 20 else 0
            prev = existing_eval.get(tid)
            if prev is None:
                cand["recheck_count"] = 0
                to_screen.append(cand)
            else:
                if cand["last_snapshot_id"] > int(prev["last_snapshot_id"]) or cand["best_rank"] < int(prev["best_rank"]):
                    fresh_last_snap_updates.append((cand["last_snapshot_id"], min(cand["best_rank"], int(prev["best_rank"])), tid))
                prev_ver = int(prev.get("eval_version") or 1)
                needs_version_upgrade = (
                    prev_ver < STAGE1_EVAL_VERSION
                    and prev["reject_reason"] != "safety_filter"
                    and int(prev["eligible"]) == 1
                    and cand["last_snapshot_id"] >= latest_snap - 72 * HOUR
                )
                if needs_version_upgrade:
                    cand["recheck_count"] = int(prev["recheck_count"])
                    cand["first_snapshot_id"] = min(cand["first_snapshot_id"], int(prev["first_snapshot_id"]))
                    to_screen.append(cand)
                elif (
                    int(prev["eligible"]) == 0
                    and prev["reject_reason"] != "safety_filter"
                    and int(prev["recheck_count"]) < 1
                    and (
                        (cand["best_rank"] <= 5 and int(prev["best_rank"]) > 5)
                        or (has_summ and not int(prev["has_summary"]))
                    )
                ):
                    cand["recheck_count"] = int(prev["recheck_count"]) + 1
                    cand["first_snapshot_id"] = min(cand["first_snapshot_id"], int(prev["first_snapshot_id"]))
                    to_screen.append(cand)

        if fresh_last_snap_updates:
            with self.desk.write() as db:
                db.executemany(
                    "UPDATE desk_ai_evaluated_topics SET last_snapshot_id = MAX(last_snapshot_id, ?), best_rank = MIN(best_rank, ?) WHERE topic_id = ?",
                    fresh_last_snap_updates,
                )

        if not to_screen:
            return {"evaluated": 0, "new_eligible": 0, "model": None}

        to_screen.sort(key=lambda c: (0 if c["last_snapshot_id"] == latest_snap else 1, c["best_rank"], -len(c["platforms"])))
        to_screen = to_screen[:48]
        screen_ids = [c["topic_id"] for c in to_screen]
        with self.archive.connect() as db:
            min_snaps = {
                int(r["topic_id"]): int(r["min_snap"])
                for r in db.execute(
                    "SELECT topic_id, MIN(snapshot_id) AS min_snap FROM hourly_entries "
                    "WHERE topic_id IN (SELECT value FROM json_each(?)) GROUP BY topic_id",
                    (json.dumps(screen_ids),),
                ).fetchall()
            }
        for cand in to_screen:
            if cand["topic_id"] in min_snaps:
                cand["first_snapshot_id"] = min(cand["first_snapshot_id"], min_snaps[cand["topic_id"]])

        now_ts = time.time()
        run_id = f"glm-{latest_snap}-{int(now_ts)}-{uuid4().hex[:6]}"
        evaluated_rows: list[tuple] = []
        inference_results: list[dict] = []
        used_model_final: str | None = None

        for idx in range(0, len(to_screen), 16):
            if stop is not None and stop.is_set():
                break
            chunk = to_screen[idx:idx + 16]
            chunk_by_id = {c["topic_id"]: c for c in chunk}
            try:
                returned_items, used_model = self._call_stage1_chunk_with_bisect(chunk)
                if used_model and used_model != "safety-filter":
                    used_model_final = used_model
            except LLMError as err:
                LOGGER.warning("Stage-1 screening batch failed: %s", err)
                continue

            by_tid = {}
            for item in returned_items:
                try:
                    by_tid[int(item.get("topic_id", 0))] = item
                except (TypeError, ValueError):
                    continue

            for tid, cand in chunk_by_id.items():
                item = by_tid.get(tid)
                if item is None:
                    continue
                eligible = 1 if bool(item.get("eligible")) else 0
                raw_tracks = item.get("tracks") if isinstance(item.get("tracks"), list) else []
                tracks = [t for t in raw_tracks if t in ("health", "insurance", "ai")]
                if eligible and not tracks:
                    tracks = ["health"]
                scope = "broad" if item.get("scope") == "broad" else "vertical"
                anchor = str(item.get("anchor") or "").strip()[:120]
                raw_base = sanitize_angle_title(str(item.get("base_angle") or ""))
                base_angle = raw_base if is_valid_editorial_title(raw_base) else f"{short_topic_name(cand['title'])}：普通人先自查这3件事"
                reject_reason = str(item.get("reject_reason") or "").strip()[:120]
                primary_tr: Track = tracks[0] if tracks else "health"
                direction, category = normalize_direction_and_category(
                    primary_tr,
                    str(item.get("direction") or ""),
                    item.get("category"),
                    base_angle,
                    anchor or cand["title"],
                    cand["title"],
                )

                evaluated_rows.append((
                    tid,
                    cand["first_snapshot_id"],
                    cand["last_snapshot_id"],
                    cand["best_rank"],
                    1 if len(cand["summary"]) >= 20 else 0,
                    cand["recheck_count"],
                    eligible,
                    json.dumps(tracks, ensure_ascii=False),
                    scope,
                    anchor,
                    direction,
                    category,
                    base_angle if eligible else "",
                    reject_reason if not eligible else "",
                    run_id if eligible else None,
                    used_model_final or "glm-4.7",
                    "pending" if eligible else "done",
                    "",
                    0,
                    STAGE1_EVAL_VERSION,
                    now_ts,
                ))

                if eligible and cand["evidence"]:
                    for tr in tracks[:2]:
                        if len(inference_results) >= 95:
                            break
                        tr_dir, tr_cat = normalize_direction_and_category(
                            tr, str(item.get("direction") or ""), item.get("category"), base_angle, anchor or cand["title"], cand["title"],
                        )
                        res_entry: dict[str, Any] = {
                            "topic_id": tid,
                            "direction": tr_dir,
                            "relevance": round(max(0.65, min(0.98, 1.0 - (cand["best_rank"] - 1) * 0.01)), 2),
                            "reason": (anchor or f"跨平台热榜第 {cand['best_rank']} 名选题")[:1200],
                            "angle": base_angle[:800],
                            "evidence": cand["evidence"][:5],
                        }
                        if tr_cat is not None:
                            res_entry["category"] = tr_cat
                        inference_results.append(res_entry)

        if inference_results:
            snap_union = sorted({ev["snapshot_id"] for r in inference_results for ev in r["evidence"]})
            batch_payload = {
                "run_id": run_id,
                "model": used_model_final or "glm-4.7",
                "snapshot_ids": snap_union,
                "summary": f"自动增量筛选 {len(evaluated_rows)} 条热榜，准入 {sum(1 for r in evaluated_rows if r[6] == 1)} 条。",
                "results": inference_results,
            }
            try:
                self.archive.save_inference(batch_payload)
            except ArchiveConflict as err:
                LOGGER.warning("Stage-1 save_inference skipped on conflict: %s", err)

        if evaluated_rows:
            revoked_tids = [int(r[0]) for r in evaluated_rows if int(r[6]) == 0]
            with self.desk.write() as db:
                db.executemany("""
                    INSERT INTO desk_ai_evaluated_topics(
                        topic_id, first_snapshot_id, last_snapshot_id, best_rank, has_summary, recheck_count,
                        eligible, tracks_json, scope, anchor, direction, category, base_angle, reject_reason,
                        run_id, model, stage2_status, stage2_accounts_sig, stage2_retries, eval_version, evaluated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(topic_id) DO UPDATE SET
                        last_snapshot_id = MAX(desk_ai_evaluated_topics.last_snapshot_id, excluded.last_snapshot_id),
                        best_rank = MIN(desk_ai_evaluated_topics.best_rank, excluded.best_rank),
                        has_summary = MAX(desk_ai_evaluated_topics.has_summary, excluded.has_summary),
                        recheck_count = excluded.recheck_count,
                        eligible = excluded.eligible,
                        tracks_json = excluded.tracks_json,
                        scope = excluded.scope,
                        anchor = excluded.anchor,
                        direction = excluded.direction,
                        category = excluded.category,
                        base_angle = excluded.base_angle,
                        reject_reason = excluded.reject_reason,
                        run_id = CASE
                            WHEN excluded.eligible = 0 THEN NULL
                            ELSE COALESCE(excluded.run_id, desk_ai_evaluated_topics.run_id)
                        END,
                        model = excluded.model,
                        stage2_status = excluded.stage2_status,
                        stage2_accounts_sig = CASE
                            WHEN excluded.eligible = 1 THEN ''
                            ELSE desk_ai_evaluated_topics.stage2_accounts_sig
                        END,
                        eval_version = excluded.eval_version,
                        evaluated_at = excluded.evaluated_at
                """, evaluated_rows)
                if revoked_tids:
                    rev_json = json.dumps(revoked_tids)
                    db.execute(
                        "DELETE FROM desk_ai_account_angles WHERE topic_id IN (SELECT value FROM json_each(?))",
                        (rev_json,),
                    )
                    db.execute(
                        "DELETE FROM desk_account_dispatches WHERE topic_id IN (SELECT value FROM json_each(?)) AND state = 'ai'",
                        (rev_json,),
                    )

        new_eligible = sum(1 for r in evaluated_rows if r[6] == 1)
        return {"evaluated": len(evaluated_rows), "new_eligible": new_eligible, "model": used_model_final}

    def _evaluate_single_topic_stage2(self, topic_task: dict, candidate_accounts: list[dict], stop: Any = None) -> dict:
        if stop is not None and stop.is_set():
            return {"topic_id": topic_task["topic_id"], "model": None, "matches": [], "aborted": True}
        user_payload = {
            "topic": {
                "topic_id": topic_task["topic_id"],
                "title": topic_task["title"],
                "summary": topic_task["summary"][:200],
                "platforms": topic_task["platforms"],
                "scope": topic_task["scope"],
                "anchor": topic_task["anchor"],
                "tracks": topic_task["tracks"],
            },
            "accounts": [
                {
                    "account_id": a["id"],
                    "name": a["name"],
                    "platform": a["platform"],
                    "track": a["track"],
                    "positioning": a["positioning"][:240],
                    "audiences": a["audience_labels"][:6],
                }
                for a in candidate_accounts
            ],
        }
        data, used_model = call_llm_json(STAGE2_SYSTEM_PROMPT, user_payload, max_tokens=2800, timeout=35)
        raw_matches = data.get("matches") if isinstance(data.get("matches"), list) else []
        acc_by_id = {int(a["id"]): a for a in candidate_accounts}

        parsed_matches: list[dict] = []
        for m in raw_matches:
            try:
                aid = int(m.get("account_id", 0))
                fit = float(m.get("fit_score", 0))
            except (TypeError, ValueError):
                continue
            if aid not in acc_by_id or fit < 65.0:
                continue
            acc = acc_by_id[aid]
            clean_angles: list[dict] = []
            for ang in (m.get("angles") or []):
                if not isinstance(ang, dict):
                    continue
                t_clean = sanitize_angle_title(str(ang.get("title") or ""))
                if not is_valid_editorial_title(t_clean):
                    continue
                if any(titles_too_similar(t_clean, prev["title"], 0.65) for prev in clean_angles):
                    continue
                desc = compose_three_questions_desc(ang)
                d_norm, c_norm = normalize_direction_and_category(
                    acc["track"], None, None, t_clean, desc, topic_task["title"],
                )
                clean_angles.append({
                    "title": t_clean,
                    "desc": desc,
                    "direction": d_norm,
                    "category": c_norm,
                })
                if len(clean_angles) >= 3:
                    break
            if clean_angles:
                parsed_matches.append({
                    "account_id": aid,
                    "account_sig": acc["account_sig"],
                    "fit_score": min(99.0, round(fit, 1)),
                    "reason": str(m.get("reason") or f"契合「{acc['name']}」定位")[:200],
                    "angles": clean_angles,
                })

        parsed_matches.sort(key=lambda x: -x["fit_score"])
        max_accounts = 2 if topic_task["scope"] == "vertical" else 5

        accepted: list[dict] = []
        taken_primary_titles: list[str] = []
        for m in parsed_matches:
            if len(accepted) >= max_accounts:
                break
            distinct_angles = [
                ang for ang in m["angles"]
                if all(not titles_too_similar(ang["title"], prev_t, 0.58) for prev_t in taken_primary_titles)
            ]
            if not distinct_angles:
                continue
            m["angles"] = distinct_angles[:2]
            taken_primary_titles.append(distinct_angles[0]["title"])
            accepted.append(m)

        cand_sigs_str = ",".join(sorted(a["account_sig"] for a in candidate_accounts))
        return {
            "topic_id": topic_task["topic_id"],
            "model": used_model,
            "matches": accepted,
            "cand_sigs": cand_sigs_str,
            "aborted": False,
        }

    def run_stage2_account_angles(
        self, stop: Any = None, *, max_topics: int = 12, target_snapshot_id: int | None = None
    ) -> dict:
        if not llm_config():
            return {"evaluated_topics": 0, "matched_pairs": 0, "model": None}

        with self.archive.connect() as db:
            if target_snapshot_id is None:
                snap_row = db.execute(
                    "SELECT id FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if not snap_row:
                    return {"evaluated_topics": 0, "matched_pairs": 0, "model": None}
                latest_snap = int(snap_row["id"])
            else:
                latest_snap = int(target_snapshot_id)
            accounts = self.load_active_accounts(db)
            if not accounts:
                return {"evaluated_topics": 0, "matched_pairs": 0, "model": None}

            candidate_rows = [dict(r) for r in db.execute("""
                SELECT * FROM desk_ai_evaluated_topics
                WHERE eligible = 1
                  AND first_snapshot_id <= ?
                  AND last_snapshot_id >= ?
                ORDER BY CASE WHEN last_snapshot_id = ? THEN 0 ELSE 1 END,
                         best_rank ASC,
                         last_snapshot_id DESC
                LIMIT 60
            """, (latest_snap, latest_snap - 72 * HOUR, latest_snap)).fetchall()]

            pending_rows: list[dict] = []
            cand_accs_by_tid: dict[int, list[dict]] = {}
            for row in candidate_rows:
                tid = int(row["topic_id"])
                tracks = [t for t in json.loads(row["tracks_json"] or "[]") if t in ("health", "insurance", "ai")] or ["health"]
                allowed_tracks = set(tracks)
                if "health" in allowed_tracks or "insurance" in allowed_tracks:
                    cand_accs = [a for a in accounts if a["track"] in ("health", "insurance")]
                else:
                    cand_accs = [a for a in accounts if a["track"] in allowed_tracks]
                cand_accs_by_tid[tid] = cand_accs
                needed_sigs = {a["account_sig"] for a in cand_accs}
                eval_sigs = {s for s in (row["stage2_accounts_sig"] or "").split(",") if s}
                needs_run = (
                    row["stage2_status"] == "pending"
                    or (row["stage2_status"] == "failed" and int(row["stage2_retries"]) < 3)
                    or (bool(needed_sigs) and not needed_sigs.issubset(eval_sigs) and int(row["last_snapshot_id"]) >= latest_snap - 24 * HOUR)
                )
                if needs_run:
                    pending_rows.append(row)
                    if len(pending_rows) >= max_topics:
                        break

            if not pending_rows:
                return {"evaluated_topics": 0, "matched_pairs": 0, "model": None}

            tids = [int(r["topic_id"]) for r in pending_rows]
            entry_rows = db.execute("""
                SELECT e.topic_id, e.title, e.summary, s.label, e.platform
                FROM hourly_entries e
                JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
                WHERE e.topic_id IN (SELECT value FROM json_each(?))
                  AND e.snapshot_id BETWEEN ? AND ?
                  AND s.status = 'fresh'
                ORDER BY e.snapshot_id DESC, e.rank ASC
            """, (json.dumps(tids), latest_snap - 96 * HOUR, latest_snap)).fetchall()

        meta_by_tid: dict[int, dict] = {}
        for er in entry_rows:
            tid = int(er["topic_id"])
            m = meta_by_tid.get(tid)
            lbl = er["label"] or er["platform"]
            summ = (er["summary"] or "").strip()
            if m is None:
                meta_by_tid[tid] = {"title": er["title"], "summary": summ, "platforms": [lbl]}
            else:
                if not m["summary"] and summ:
                    m["summary"] = summ
                if lbl not in m["platforms"] and len(m["platforms"]) < 4:
                    m["platforms"].append(lbl)

        tasks: list[tuple[dict, list[dict]]] = []
        done_sig_updates: list[tuple[str, int]] = []
        cleared_tids: list[int] = []
        for row in pending_rows:
            tid = int(row["topic_id"])
            tracks = [t for t in json.loads(row["tracks_json"] or "[]") if t in ("health", "insurance", "ai")] or ["health"]
            meta = meta_by_tid.get(tid, {"title": row["base_angle"] or f"话题#{tid}", "summary": "", "platforms": []})
            cand_accs = cand_accs_by_tid.get(tid, [])
            if not cand_accs:
                done_sig_updates.append(("", tid))
                cleared_tids.append(tid)
                continue

            tasks.append(({
                "topic_id": tid,
                "title": meta["title"],
                "summary": meta["summary"],
                "platforms": meta["platforms"],
                "scope": row["scope"],
                "anchor": row["anchor"],
                "tracks": tracks,
            }, cand_accs))

        now_ts = time.time()
        failed_tids: list[tuple[int, int]] = []
        angle_upserts: list[tuple] = []
        prev_sigs_by_tid = {
            int(r["topic_id"]): {s for s in (r["stage2_accounts_sig"] or "").split(",") if s}
            for r in pending_rows
        }
        used_model_final: str | None = None

        if tasks:
            with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as pool:
                future_map = {}
                for t_obj, c_accs in tasks:
                    if stop is not None and stop.is_set():
                        break
                    future_map[pool.submit(self._evaluate_single_topic_stage2, t_obj, c_accs, stop)] = t_obj["topic_id"]

                for fut in as_completed(future_map):
                    tid = future_map[fut]
                    try:
                        res = fut.result()
                        if res.get("aborted"):
                            continue
                        used_model_final = res["model"] or used_model_final
                        merged_sigs = sorted(prev_sigs_by_tid.get(tid, set()) | {s for s in res["cand_sigs"].split(",") if s})
                        done_sig_updates.append((",".join(merged_sigs), tid))
                        cleared_tids.append(tid)
                        for m in res["matches"]:
                            angle_upserts.append((
                                tid,
                                m["account_id"],
                                m["fit_score"],
                                json.dumps(m["angles"], ensure_ascii=False),
                                m["reason"],
                                res["model"] or "glm-4.7",
                                m["account_sig"],
                                now_ts,
                            ))
                    except ContentSafetyFilterError:
                        LOGGER.warning("Stage-2 safety filter on topic_id=%s; marking max retries", tid)
                        failed_tids.append((3, tid))
                    except Exception as err:
                        LOGGER.warning("Stage-2 failed on topic_id=%s: %s", tid, err)
                        failed_tids.append((1, tid))

        if done_sig_updates or failed_tids or angle_upserts:
            with self.desk.write() as db:
                valid_acc_ids = {int(r["id"]) for r in db.execute("SELECT id FROM desk_publishing_accounts").fetchall()}
                safe_upserts = [u for u in angle_upserts if int(u[1]) in valid_acc_ids]
                if cleared_tids:
                    db.execute(
                        "DELETE FROM desk_ai_account_angles WHERE topic_id IN (SELECT value FROM json_each(?))",
                        (json.dumps(cleared_tids),),
                    )
                if safe_upserts:
                    db.executemany("""
                        INSERT INTO desk_ai_account_angles(
                            topic_id, publishing_account_id, fit_score, angles_json, reason, model, account_sig, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(topic_id, publishing_account_id) DO UPDATE SET
                            fit_score = excluded.fit_score,
                            angles_json = excluded.angles_json,
                            reason = excluded.reason,
                            model = excluded.model,
                            account_sig = excluded.account_sig,
                            updated_at = excluded.updated_at
                    """, safe_upserts)
                if done_sig_updates:
                    db.executemany("""
                        UPDATE desk_ai_evaluated_topics
                        SET stage2_status = 'done', stage2_accounts_sig = ?, stage2_retries = 0
                        WHERE topic_id = ?
                    """, done_sig_updates)
                for inc, ftid in failed_tids:
                    db.execute("""
                        UPDATE desk_ai_evaluated_topics
                        SET stage2_status = 'failed', stage2_retries = stage2_retries + ?
                        WHERE topic_id = ?
                    """, (inc, ftid))

        return {"evaluated_topics": len(done_sig_updates), "matched_pairs": len(angle_upserts), "model": used_model_final}

    def reconcile_day_dispatches(
        self,
        *,
        day: str = "today",
        now_ts: float | None = None,
        replace_ai: bool = False,
        force_refill: bool = False,
        grok_override_map: dict[tuple[int, int], dict] | None = None,
    ) -> dict:
        with self.reconcile_lock:
            now = time.time() if now_ts is None else now_ts
            day_key, start_ts, end_ts, is_today = resolve_day_window(day, now)
            snapshot_id = find_snapshot_for_day(self.archive, start_ts, end_ts, is_today)
            if snapshot_id is None:
                return {"refreshed": 0, "snapshot_id": None, "day_key": day_key}

            with self.archive.connect() as db:
                accounts = self.load_active_accounts(db)
                overrides = load_effective_overrides(db, day_key)
                recent_locked = load_recent_locked_topics(db, day_key)
                s2_by_acc, s2_done_by_acc = self.load_stage2_state(db, snapshot_id, accounts)
                rows_by_acc: dict[int, list[dict]] = {}
                for row in db.execute(
                    "SELECT id, publishing_account_id, topic_id, snapshot_id, state, origin, selected_idx, angles_json "
                    "FROM desk_account_dispatches WHERE day_key = ?",
                    (day_key,),
                ):
                    rows_by_acc.setdefault(int(row["publishing_account_id"]), []).append(dict(row))

            topics = collect_merged_topics(self.archive, snapshot_id, overrides)
            if not accounts or not topics:
                return {"refreshed": 0, "snapshot_id": snapshot_id, "day_key": day_key}

            topic_lookup = {int(t["topic_id"]): t for t in topics}
            valid_topic_ids = set(topic_lookup.keys())
            stale_ids: list[int] = []
            to_insert: list[tuple] = []
            global_counts: dict[int, int] = {}
            taken_titles_by_topic: dict[int, list[str]] = {}

            # Seed global_counts & taken_titles with already locked items today so diversity & anti-collision respect locked picks
            for acc_rows in rows_by_acc.values():
                for r in acc_rows:
                    if r["state"] in ("confirmed", "drafted"):
                        tid_locked = int(r["topic_id"])
                        global_counts[tid_locked] = global_counts.get(tid_locked, 0) + 1
                        try:
                            l_angs = json.loads(r["angles_json"])
                            l_idx = min(max(0, int(r["selected_idx"])), max(0, len(l_angs) - 1))
                            if l_angs and l_angs[l_idx].get("title"):
                                taken_titles_by_topic.setdefault(tid_locked, []).append(l_angs[l_idx]["title"])
                        except Exception:
                            pass

            # Order accounts with fewer Stage-2 matches first so specialized accounts get first pick before broad accounts
            ordered_accounts = sorted(
                accounts,
                key=lambda a: (len(s2_by_acc.get(int(a["id"]), {})) or 99, int(a["id"])),
            )

            for acc in ordered_accounts:
                aid = int(acc["id"])
                acc_rows = rows_by_acc.get(aid, [])
                acc_s2 = s2_by_acc.get(aid, {})
                acc_s2_done = s2_done_by_acc.get(aid, set())
                has_new_glm_for_acc = bool(acc_s2) and any(
                    r["state"] == "ai" and r.get("origin") != "glm" for r in acc_rows
                )

                if not acc_rows:
                    slots_to_fill = 3
                    excluded_topics = set(recent_locked.get(aid, set()))
                else:
                    prior_active_count = sum(1 for r in acc_rows if r["state"] != "removed")
                    acc_stale = [
                        int(r["id"])
                        for r in acc_rows
                        if r["state"] == "ai"
                        and (
                            replace_ai
                            or force_refill
                            or has_new_glm_for_acc
                            or int(r["snapshot_id"]) != snapshot_id
                            or overrides.get(int(r["topic_id"])) == "dismissed"
                            or int(r["topic_id"]) not in valid_topic_ids
                        )
                    ]
                    if not acc_stale and not force_refill:
                        for r in acc_rows:
                            if r["state"] == "ai":
                                try:
                                    k_angs = json.loads(r["angles_json"])
                                    k_idx = min(max(0, int(r["selected_idx"])), max(0, len(k_angs) - 1))
                                    if k_angs and k_angs[k_idx].get("title"):
                                        taken_titles_by_topic.setdefault(int(r["topic_id"]), []).append(k_angs[k_idx]["title"])
                                except Exception:
                                    pass
                        continue
                    stale_ids.extend(acc_stale)
                    stale_set = set(acc_stale)
                    kept_rows = [r for r in acc_rows if int(r["id"]) not in stale_set]
                    active_kept = [r for r in kept_rows if r["state"] != "removed"]
                    removed_count = sum(1 for r in kept_rows if r["state"] == "removed")
                    if force_refill or removed_count == 0:
                        max_desired = 3
                    else:
                        max_desired = min(3, max(prior_active_count, 3 - removed_count))
                    slots_to_fill = max(0, min(3 - len(active_kept), max_desired - len(active_kept)))
                    # Always exclude topics kept today (including 'removed' today!) plus 7-day cross-day locked cooldown
                    excluded_topics = {int(r["topic_id"]) for r in kept_rows} | set(recent_locked.get(aid, set()))

                if slots_to_fill <= 0:
                    continue

                acc_track: Track = acc["track"]
                filled = 0

                if grok_override_map:
                    for (ga_id, gt_id), gdata in grok_override_map.items():
                        if ga_id != aid or gt_id in excluded_topics or filled >= slots_to_fill:
                            continue
                        t = topic_lookup.get(gt_id)
                        if not t:
                            continue
                        norm_angles = []
                        for ga_item in gdata["angles"]:
                            d_norm, c_norm = normalize_direction_and_category(
                                acc_track, None, None, ga_item["title"], ga_item.get("desc", ""), t["title"],
                            )
                            norm_angles.append({
                                "title": ga_item["title"],
                                "desc": ga_item.get("desc", ""),
                                "direction": d_norm,
                                "category": c_norm,
                            })
                        to_insert.append((
                            day_key, aid, gt_id, snapshot_id, acc_track, t["pool"],
                            t["title"], short_topic_name(t["title"]), 0,
                            json.dumps(norm_angles, ensure_ascii=False), gdata["reason"], "ai", "grok", now,
                        ))
                        if norm_angles:
                            taken_titles_by_topic.setdefault(gt_id, []).append(norm_angles[0]["title"])
                        excluded_topics.add(gt_id)
                        global_counts[gt_id] = global_counts.get(gt_id, 0) + 1
                        filled += 1

                if filled < slots_to_fill:
                    kws = keywords_from_positioning(acc["positioning"])
                    ranked_all = rank_candidates_for_account(
                        acc, acc_track, kws, topics,
                        stage2_for_acc=acc_s2,
                        stage2_done_topics=acc_s2_done,
                        global_counts=global_counts,
                    )
                    for topic in ranked_all:
                        if filled >= slots_to_fill:
                            break
                        tid = int(topic["topic_id"])
                        if tid in excluded_topics:
                            continue
                        angles, reason, origin = build_angles_for_account(
                            self.archive, acc, topic, snapshot_id, acc_track, acc_s2.get(tid),
                        )
                        taken_for_tid = taken_titles_by_topic.get(tid, [])
                        sel_idx = next(
                            (
                                idx for idx, ang in enumerate(angles)
                                if all(not titles_too_similar(ang["title"], prev_t, 0.58) for prev_t in taken_for_tid)
                            ),
                            0,
                        )
                        if angles:
                            taken_titles_by_topic.setdefault(tid, []).append(angles[sel_idx]["title"])
                        to_insert.append((
                            day_key, aid, tid, snapshot_id, acc_track, topic["pool"],
                            topic["title"], short_topic_name(topic["title"]), sel_idx,
                            json.dumps(angles, ensure_ascii=False), reason, "ai", origin, now,
                        ))
                        excluded_topics.add(tid)
                        global_counts[tid] = global_counts.get(tid, 0) + 1
                        filled += 1

            inserted_cnt = 0
            if stale_ids or to_insert:
                with self.desk.write() as db:
                    if stale_ids:
                        db.execute(
                            "DELETE FROM desk_account_dispatches WHERE id IN (SELECT value FROM json_each(?)) AND state = 'ai'",
                            (json.dumps(stale_ids),),
                        )
                    if to_insert:
                        live_counts = {
                            int(r["publishing_account_id"]): int(r["cnt"])
                            for r in db.execute(
                                "SELECT publishing_account_id, COUNT(*) AS cnt "
                                "FROM desk_account_dispatches WHERE day_key = ? AND state != 'removed' "
                                "GROUP BY publishing_account_id",
                                (day_key,),
                            ).fetchall()
                        }
                        safe_insert: list[tuple] = []
                        for row_tuple in to_insert:
                            target_aid = int(row_tuple[1])
                            cur = live_counts.get(target_aid, 0)
                            if cur >= 3:
                                continue
                            safe_insert.append(row_tuple)
                            live_counts[target_aid] = cur + 1
                        if safe_insert:
                            db.executemany("""
                                INSERT INTO desk_account_dispatches(
                                    day_key, publishing_account_id, topic_id, snapshot_id, track, pool,
                                    topic_title, short_title, selected_idx, angles_json, reason, state, origin, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(day_key, publishing_account_id, topic_id) DO NOTHING
                            """, safe_insert)
                            inserted_cnt = len(safe_insert)

            return {"refreshed": inserted_cnt, "snapshot_id": snapshot_id, "day_key": day_key}

    def run_incremental_pipeline(
        self,
        stop: Any = None,
        *,
        day: str = "today",
        target_snapshot_id: int | None = None,
        force_reconcile: bool = False,
        force_refill: bool = False,
        blocking: bool = False,
    ) -> dict:
        acquired = self.eval_lock.acquire(blocking=blocking, timeout=2.0 if blocking else -1)
        if not acquired:
            return {"status": "busy", "refreshed": 0}
        try:
            s1 = {"evaluated": 0, "new_eligible": 0, "model": None}
            s2 = {"evaluated_topics": 0, "matched_pairs": 0, "model": None}
            if llm_config() and (stop is None or not stop.is_set()):
                s1 = self.run_stage1_screening(stop=stop, target_snapshot_id=target_snapshot_id)
                if stop is None or not stop.is_set():
                    s2 = self.run_stage2_account_angles(stop=stop, target_snapshot_id=target_snapshot_id)

            should_replace = force_reconcile or force_refill or s1["new_eligible"] > 0 or s2["evaluated_topics"] > 0
            rec = self.reconcile_day_dispatches(
                day=day,
                replace_ai=should_replace,
                force_refill=force_refill,
            )
            cfg = llm_config()
            used_model = s2["model"] or s1["model"] or (cfg["model"] if cfg else None)
            return {
                "status": "ok",
                "stage1": s1,
                "stage2": s2,
                "refreshed": rec["refreshed"],
                "snapshot_id": rec["snapshot_id"],
                "generator": used_model or "rule",
            }
        finally:
            self.eval_lock.release()

    def on_external_inference(self) -> None:
        try:
            self.reconcile_day_dispatches(day="today", replace_ai=True)
        except Exception:
            LOGGER.exception("Failed to reconcile dispatches after external inference push")


def get_dispatch_engine(desk: EditorialDesk) -> DispatchEngine:
    engine = getattr(desk, "_dispatch_engine", None)
    if engine is None:
        engine = DispatchEngine(desk)
        setattr(desk, "_dispatch_engine", engine)
    return engine


def hotspot_dispatch_router(desk: EditorialDesk, account_dep, editor_dep) -> APIRouter:
    router = APIRouter(prefix="/dispatch")
    engine = get_dispatch_engine(desk)

    def authorize_account(db, actor: dict, publishing_account_id: int) -> dict:
        row = db.execute("""
            SELECT id, owner_id, platform, name, positioning, audience_ids, org, active
            FROM desk_publishing_accounts
            WHERE id = ? AND active = 1
        """, (publishing_account_id,)).fetchone()
        if not row:
            raise DeskError("找不到正在使用的发布账号", 404)
        if actor["role"] == "agent" and row["owner_id"] != actor["id"]:
            raise DeskError("只能操作自己名下的发布账号", 403)
        acc = dict(row)
        actor_org = actor.get("org") or "总部"
        if actor_org != "总部" and (acc.get("org") or "总部") != actor_org:
            raise DeskError("只能操作本机构名下的发布账号", 403)
        acc["track"] = infer_account_track(acc["positioning"], acc.get("audience_ids"))
        return acc

    @router.get("")
    def get_dispatch(
        day: Literal["today", "yesterday"] = "today",
        include_extra: bool = False,
        actor: dict = Depends(account_dep),
    ):
        now_ts = time.time()
        day_key, start_ts, end_ts, is_today = resolve_day_window(day, now_ts)
        snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)

        if snapshot_id is not None:
            engine.reconcile_day_dispatches(day=day, now_ts=now_ts)

        actor_org = actor.get("org") or "总部"
        org_scope = None if actor_org == "总部" else actor_org
        with desk.archive.connect() as db:
            all_accounts = engine.load_active_accounts(db, org_scope)
            overrides = load_effective_overrides(db, day_key)
            ref_snap = snapshot_id or int(now_ts)
            ai_stat_row = db.execute("""
                SELECT COUNT(*) AS screened_cnt,
                       SUM(CASE WHEN eligible = 1 THEN 1 ELSE 0 END) AS eligible_cnt,
                       MAX(evaluated_at) AS last_eval,
                       (
                           SELECT model FROM desk_ai_evaluated_topics
                           WHERE first_snapshot_id <= ? AND model != ''
                           ORDER BY evaluated_at DESC LIMIT 1
                       ) AS last_model
                FROM desk_ai_evaluated_topics
                WHERE first_snapshot_id <= ? AND last_snapshot_id >= ?
            """, (ref_snap, ref_snap, ref_snap - 24 * HOUR)).fetchone()

        extra_account_count = sum(1 for a in all_accounts if a["track"] == "ai")
        visible_accounts = all_accounts if include_extra else [a for a in all_accounts if a["track"] != "ai"]
        visible_acc_ids = {int(a["id"]) for a in visible_accounts}

        topics = collect_merged_topics(desk.archive, snapshot_id, overrides) if snapshot_id is not None else []

        with desk.archive.connect() as db:
            dispatch_rows = [dict(r) for r in db.execute("""
                SELECT * FROM desk_account_dispatches
                WHERE day_key = ? AND state != 'removed'
                ORDER BY id ASC
            """, (day_key,)).fetchall()]

        picks_by_acc: dict[int, list[dict]] = {int(a["id"]): [] for a in visible_accounts}
        assigned_visible_tids: set[int] = set()
        for drow in dispatch_rows:
            aid = int(drow["publishing_account_id"])
            tid = int(drow["topic_id"])
            if aid not in visible_acc_ids:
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

        can_edit_pool = (actor["role"] in ("editor", "admin")) and (
            (actor.get("org") or "总部") == "总部" or bool(actor.get("is_super_admin"))
        )
        is_admin_role = actor["role"] in ("editor", "admin")
        accounts_out = []
        for acc in visible_accounts:
            aid = int(acc["id"])
            can_write = is_admin_role or (acc["owner_id"] == actor["id"])
            acc_picks = sorted(
                picks_by_acc.get(aid, []),
                key=lambda p: (
                    0 if p["state"] in ("drafted", "confirmed") else 1,
                    0 if p["pool"] == "hot" else 1,
                    p["id"],
                ),
            )[:3]
            for pick in acc_picks:
                assigned_visible_tids.add(int(pick["topic_id"]))
            accounts_out.append({
                "id": aid,
                "name": acc["name"],
                "platform": acc["platform"],
                "track": acc["track"],
                "owner_id": acc["owner_id"],
                "owner_name": acc["owner_name"],
                "positioning": acc["positioning"],
                "can_write": can_write,
                "picks": acc_picks,
            })

        topic_meta: dict[int, dict] = {}
        for t in topics:
            tid = int(t["topic_id"])
            t_tracks = set(t.get("tracks") or ["health"])
            if not include_extra and not (t_tracks & {"health", "insurance"}) and tid not in assigned_visible_tids:
                continue
            src, summ = topic_summary_and_source(desk.archive, t, snapshot_id) if snapshot_id else ("热榜", t["title"])
            topic_meta[tid] = {
                "topic_id": tid,
                "pool": t["pool"],
                "tracks": sorted(t_tracks),
                "scope": t.get("scope", "broad"),
                "title": t["title"],
                "short_title": short_topic_name(t["title"]),
                "heat_score": t["heat_score"],
                "freshness": freshness_label(t, snapshot_id) if snapshot_id else t["pool"],
                "source": src,
                "summary": summ,
                "assigned_count": 0,
            }

        for acc_item in accounts_out:
            for pick in acc_item["picks"]:
                ptid = int(pick["topic_id"])
                if ptid in topic_meta:
                    topic_meta[ptid]["assigned_count"] += 1

        all_hot = [m for m in topic_meta.values() if m["pool"] == "hot"]
        top_hot_ids = {m["topic_id"] for m in all_hot[:8]}
        hot_pool = all_hot[:8] + [m for m in all_hot[8:] if m["assigned_count"] > 0 and m["topic_id"] not in top_hot_ids]
        hot_pool = hot_pool[:16]
        evergreen_pool = [m for m in topic_meta.values() if m["pool"] == "evergreen"][:12]

        cfg = llm_config()
        last_eval_ts = float(ai_stat_row["last_eval"]) if ai_stat_row and ai_stat_row["last_eval"] else None
        return {
            "day": day,
            "day_key": day_key,
            "snapshot_id": snapshot_id,
            "snapshot_at": iso(snapshot_id) if snapshot_id else None,
            "include_extra": include_extra,
            "extra_account_count": extra_account_count,
            "can_manage_pool": can_edit_pool,
            "ai_status": {
                "enabled": bool(cfg),
                "provider": cfg["provider"] if cfg else None,
                "model": (ai_stat_row["last_model"] if ai_stat_row and ai_stat_row["last_model"] else None) or (cfg["model"] if cfg else None),
                "last_evaluated_at": iso(last_eval_ts) if last_eval_ts else None,
                "screened_24h": int(ai_stat_row["screened_cnt"] or 0) if ai_stat_row else 0,
                "eligible_24h": int(ai_stat_row["eligible_cnt"] or 0) if ai_stat_row else 0,
            },
            "hot_pool": hot_pool,
            "evergreen_pool": evergreen_pool,
            "accounts": accounts_out,
        }

    @router.put("/topics/{topic_id}/pool")
    def update_topic_pool(topic_id: PositiveID, body: TopicPoolInput, actor: dict = Depends(editor_dep)):
        now = time.time()
        day_key, _, _, _ = resolve_day_window(body.day, now)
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

        engine.reconcile_day_dispatches(day=body.day, now_ts=now, replace_ai=True)
        return {"topic_id": topic_id, "pool": body.pool, "day_key": day_key}

    @router.post("/refresh")
    def refresh_dispatches(body: DispatchRefreshInput, actor: dict = Depends(editor_dep)):
        now_ts = time.time()
        day_key, start_ts, end_ts, is_today = resolve_day_window(body.day, now_ts)
        snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)
        if snapshot_id is None:
            return {"refreshed": 0, "generator": "empty", "snapshot_id": None}

        cfg = llm_config()
        if body.use_grok and cfg:
            if cfg["provider"] == "zhipu":
                result = engine.run_incremental_pipeline(
                    day=body.day,
                    target_snapshot_id=snapshot_id,
                    force_reconcile=True,
                    force_refill=True,
                    blocking=True,
                )
                if result.get("status") == "busy":
                    raise DeskError("正在刷新推荐，请稍后再试", 409)
                with desk.write() as db:
                    desk.activity(db, actor["id"], "dispatch_refresh")
                return {
                    "refreshed": result["refreshed"],
                    "generator": result["generator"],
                    "snapshot_id": result["snapshot_id"],
                }
            # xAI fallback path
            with desk.archive.connect() as db:
                accounts = engine.load_active_accounts(db)
                overrides = load_effective_overrides(db, day_key)
            topics = collect_merged_topics(desk.archive, snapshot_id, overrides)
            grok_map = try_grok_account_angles(accounts, topics)
            rec = engine.reconcile_day_dispatches(
                day=body.day,
                now_ts=now_ts,
                replace_ai=True,
                force_refill=True,
                grok_override_map=grok_map,
            )
            with desk.write() as db:
                desk.activity(db, actor["id"], "dispatch_refresh")
            return {
                "refreshed": rec["refreshed"],
                "generator": "grok" if grok_map else "rule",
                "snapshot_id": snapshot_id,
            }

        rec = engine.reconcile_day_dispatches(
            day=body.day, now_ts=now_ts, replace_ai=True, force_refill=True,
        )
        with desk.write() as db:
            desk.activity(db, actor["id"], "dispatch_refresh")
        return {"refreshed": rec["refreshed"], "generator": "rule", "snapshot_id": snapshot_id}

    @router.post("/items", status_code=201)
    def add_dispatch_item(body: DispatchAddInput, actor: dict = Depends(account_dep)):
        now_ts = time.time()
        day_key, start_ts, end_ts, is_today = resolve_day_window(body.day, now_ts)
        snapshot_id = find_snapshot_for_day(desk.archive, start_ts, end_ts, is_today)
        if snapshot_id is None:
            raise DeskError("当前没有可用的榜单快照", 409)

        with desk.archive.connect() as db:
            acc = authorize_account(db, actor, body.publishing_account_id)
            overrides = load_effective_overrides(db, day_key)
            s2_row = db.execute("""
                SELECT fit_score, angles_json, reason, model, account_sig
                FROM desk_ai_account_angles
                WHERE topic_id = ? AND publishing_account_id = ?
            """, (body.topic_id, acc["id"])).fetchone()

        s2_entry = None
        if s2_row and (not s2_row["account_sig"] or s2_row["account_sig"] == compute_account_sig(acc)):
            try:
                s2_entry = {
                    "fit_score": float(s2_row["fit_score"]),
                    "angles": json.loads(s2_row["angles_json"]),
                    "reason": s2_row["reason"],
                    "model": s2_row["model"],
                }
            except Exception:
                s2_entry = None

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
                "tracks": [acc["track"]],
                "anchor": "",
            }

        acc_track: Track = acc["track"]
        angles, reason, _ = build_angles_for_account(desk.archive, acc, topic, snapshot_id, acc_track, s2_entry)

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
                json.dumps(angles, ensure_ascii=False), f"人工补充：{reason}"[:200], now,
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
            references = desk.cases(db, choice_row["track"], choice_row["direction"], org=actor.get("org"))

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
