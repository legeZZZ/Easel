"""Pure-backend hourly AI hotspot enrichment & categorization on top of existing Grok/spotlight tracks.

Design contracts:
1. Preserve 100% of `archive.spotlight` candidate topics and Grok/track `grok_angles` (Health, Health Insurance, AI) without dropping or hiding health/insurance angles.
2. Use hourly background AI strictly for:
   (a) Verifying & summarizing real news background context (`one_liner`, `what_happened`, `public_focus`, `sources`);
   (b) Classifying `content_kind` (`event` = 时效热点事件 vs `evergreen` = 常青科普话题) by real news facts rather than rigid title regexes;
   (c) Semantic event-chain deduplication (`related_items`) and open dynamic category tagging (`dynamic_tag`).
3. ZERO page-level real-time LLM or web-search calls: `GET /api/v1/desk/hotspot-briefing` performs pure fast SQLite reads (including batch mini trend trajectories).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import re
import threading
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .agent_studio_research import clean_env_labels, sanitize_external_url, web_search_enabled, zhipu_web_search
from .archive import HOUR, HotspotArchive, PLATFORM_WEIGHTS, iso
from .desk import EditorialDesk
from .llm_client import ContentSafetyFilterError, LLMError, call_llm_json, llm_config

LOGGER = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
BriefingMode = Literal["curated", "raw_top"]
BriefingTrack = Literal["main", "all", "health", "insurance", "ai"]
ContentKind = Literal["event", "evergreen"]
VALID_TRACKS = ("health", "insurance", "ai")
RAW_TOP_EXEMPT_COUNT = 42
MAX_STAGE2_POOL = 120
MAX_DYNAMIC_TAGS_PER_KIND = 9
CARRYOVER_AGE_HOURS = 18
DIGEST_VERSION = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_ai_topic_profiles (
    topic_id INTEGER PRIMARY KEY,
    source_sig TEXT NOT NULL DEFAULT '',
    native_summary_len INTEGER NOT NULL DEFAULT 0,
    recheck_count INTEGER NOT NULL DEFAULT 0,
    curated_eligible INTEGER NOT NULL CHECK(curated_eligible IN (0, 1)) DEFAULT 1,
    content_kind TEXT NOT NULL DEFAULT '',
    tracks_json TEXT NOT NULL DEFAULT '[]',
    suggested_tag TEXT NOT NULL DEFAULT '',
    one_liner TEXT NOT NULL DEFAULT '',
    what_happened TEXT NOT NULL DEFAULT '',
    public_focus TEXT NOT NULL DEFAULT '',
    multi_angles_json TEXT NOT NULL DEFAULT '[]',
    sources_json TEXT NOT NULL DEFAULT '[]',
    source_status TEXT NOT NULL CHECK(
        source_status IN (
            'native_summary',
            'web_verified',
            'headline_only',
            'screened_out',
            'safety_filtered',
            'degraded_retryable'
        )
    ) DEFAULT 'headline_only',
    model TEXT NOT NULL DEFAULT '',
    evaluated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_ai_topic_profiles_eval
    ON desk_ai_topic_profiles(curated_eligible, evaluated_at DESC);

CREATE TABLE IF NOT EXISTS desk_ai_window_digests (
    snapshot_id INTEGER NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('curated', 'raw_top')),
    clusters_json TEXT NOT NULL DEFAULT '[]',
    model TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    PRIMARY KEY(snapshot_id, mode)
);
CREATE INDEX IF NOT EXISTS desk_ai_window_digests_snap
    ON desk_ai_window_digests(mode, snapshot_id DESC);

CREATE TABLE IF NOT EXISTS desk_briefing_reviewed_topics (
    org TEXT NOT NULL,
    topic_id INTEGER NOT NULL,
    reviewed_by INTEGER NOT NULL DEFAULT 0,
    reviewed_at REAL NOT NULL,
    PRIMARY KEY(org, topic_id)
);
CREATE INDEX IF NOT EXISTS desk_briefing_reviewed_org_time
    ON desk_briefing_reviewed_topics(org, reviewed_at DESC);
"""

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_INITIALIZED_PATHS: set[str] = set()
_PIPELINE_LOCK = threading.Lock()
_WEB_SEARCH_SEM = threading.Semaphore(1)

_DATE_YMD_RE = re.compile(
    r"(?<!\d)(199\d|20[0-3]\d)\s*[-/.年]\s*(1[0-2]|0?[1-9])(?:\s*[-/.月]\s*(3[01]|[12]\d|0?[1-9]))?(?!\d)"
)
_YEAR_ONLY_RE = re.compile(r"(?<!\d)(199\d|20[0-2]\d)\s*年")
_URL_YEAR_RE = re.compile(
    r"/(?:t)?(199\d|20[0-2]\d)(?:[-/_]?(1[0-2]|0[1-9])(?:[-/_]?(3[01]|[12]\d|0[1-9]))?)?(?=[/_.-]|$)"
)

STAGE1_PROFILE_PROMPT = """你是健康与健康险内容团队的「热点背景核实与提炼编辑」。
请仔细阅读给定的【热榜标题组】、【原榜自带导语】与【联网检索近期报道】，核实该热搜到底发生了什么真实事件，提炼客观新闻背景、判断时效类型并给出精准动态归类标签。

【第一铁律：事实核实与防脑补红线】：
1. 先核对【原榜自带导语】和【联网检索近期报道】是否确实在讲当前热搜标题所指的事件：
   - 若既有原榜导语又有匹配报道，或其中之一能说清事件来龙去脉，置 `"has_verified_fact": true`，且 **100% 仅依据材料中明确出现的事实** 撰写 `one_liner` 与 `what_happened`，**严禁编造材料未提及的时间、地点、人物细节或数据**！若报道仅描述某一局部地点（如“某受访村暂无伤亡”），必须保留范围定语，严禁泛化成全局结论！
   - 若原榜无导语，且联网检索结果为空、或是同名无关事物/往年旧事串台，必须诚实置 `"has_verified_fact": false`，绝不允许凭标题脑补编故事！
2. 严禁使用任何部署环境标签字眼，直白客观交代新闻原委，不讲官话套话。

【第二铁律：时效热点事件 vs 常青科普话题分档（`content_kind`）】：
根据核实后的真实内容（绝不死套标题句式！），二选一填 `"event"` 或 `"evergreen"`：
- `"event"`（**时效热点事件**）：有明确近期发生时间、具体当事人物/病例、具体地域、企业/机构动作、新政策/新国标/年底节点、突发天气灾情或当期最新进展的新闻事件（哪怕标题是疑问句，只要背后是一起刚发生的具体新闻或真实病例，如《武汉这轮暴雪为什么下得又急又大》《男子肝功能正常却查出肝癌晚期》《1米63女子花39万断骨增高后坐轮椅》《民航局充电宝新规》《个人养老金1.2万元额度将清零》，一律填 `"event"`！）。
- `"evergreen"`（**常青科普话题**）：无特定突发新闻节点、平时或当季随时都能做的通用健康医学科普问答、饮食营养常识、日常习惯讨论、食谱教程或平台常驻泛话题（如《穿羽绒服两层比穿多层更暖》《看似在控糖实则巨升糖的食物》《这些症状可能是免疫系统在报警》《陈皮怎么泡茶》《超日常美食教程速来get》《我的家庭旅行更像是打副本》）。

【第三铁律：开放式动态归类标签（`suggested_tag`）】：
- 根据该事件的真实内容与切入主题，用 **4~6 个汉字** 给出准确直白的归类标签（不设固定死枚举；例如：`疾病早筛与防治`、`寒潮防冻与防摔`、`饮食控糖与食安`、`医保与养老保障`、`少儿医疗与接种`、`睡眠与心理作息`、`运动与外出防护`、`大模型与应用` 等）。严禁张冠李戴！

仅输出严格 JSON 对象：
{
  "has_verified_fact": true,
  "content_kind": "event",
  "suggested_tag": "4~6字精准动态归类标签",
  "one_liner": "18~38字一句话新闻核心事实（直说发生了什么事）",
  "what_happened": "65~150字新闻背景前因后果：2~3句话讲清事件起因、核心事实/数字或官方专家结论",
  "public_focus": "35~85字舆论关注点：网友在评论区最关心、最担忧或讨论最多的焦点"
}"""

STAGE2_CLUSTER_PROMPT_MAIN = """你是健康与健康险内容团队的主编，正在把当前 24 小时已筛出的【健康 & 健康险热点候选】做提炼归类，供团队 15 分钟午会快速浏览。
输入是一批已有健康/保险切入点的热点（每条含 `id`、`title`、`heat`、`fact` 一句话新闻背景、`angle` 健康/保险切入方向）。
请你站在全局视角一次性完成【同一事件链去重归并】、【时效事件 vs 常青科普分档（`k`）】与【开放式动态分类标签收敛（`t`）】。

【一、同一事件链 / 同一具体问题归并规则】：
1. **必须归并入同一簇（主词条 `p` + 衍生关联词条数组 `r`）的情况**：
   - **同一场新闻事件的不同报道角度或后续进展**：例如同一轮寒潮暴雪引发的多地暴雪预警/积雪破极值/停课/雪天外卖热搜（聚成 1~2 个寒潮降雪事件簇，避免十几条下雪刷屏）；“濒死病猪宰销被曝光”与“哈尔滨红肠直播间紧急晒肉源”；同一项充电宝乘机新规的回应与过渡期；同一场冰雪大世界开园与万人蹦迪；
   - **完全相同的具体问题换了种问法**：例如“男子肝功能正常却查出肝癌晚期”与“男子肝功能检查正常却查出肝癌晚期”；“穿羽绒服两层比穿多层更暖”与“羽绒服里穿得越多越暖和吗”；“看似在控糖实则巨升糖的食物”与“为什么现在人都要控糖”。
   - 选信息最核心、热度最高的 1 条作为 `p`，其余同事件衍生词条 ID 全部放入 `r`。
2. **绝对禁止合并（必须各自独立成簇，`r: []`）的情况**：
   - **只要是两件独立的事情或两个不同的具体问题，哪怕同属饮食或同属疾病领域，也绝对不能合并！**（如《脂肪肝发展到肝癌只有4步》与《男子肝功能正常却查出肝癌晚期》绝不合并；《鱼火锅痛风》、《控糖巨升糖食物》、《车厘子品质下滑》绝不合并！）
   - **不要把当期具体突发新闻事件与无新闻背景的通用常青科普混折进同一个簇**（例如具体某地暴雪灾情归为 `"event"` 簇，而通用的《穿羽绒服两层比穿多层更暖》单独作为 `"evergreen"` 簇）。

【二、时效热点事件 vs 常青科普话题分档（`k`）】：
为每个簇准确标记 `"k": "event"` 或 `"evergreen"`：
- `"event"`（时效热点事件）：有具体近期发生时间、具体人物/病例、具体地点、企业/官方动作、新规/年底清零政策节点或最新灾情进展的当期事件（如多地暴雪寒潮、福建男子肝功正常查出肝癌病例、女子39万断骨增高坐轮椅、濒死病猪宰销、充电宝新规、个人养老金月底清零、名创优品分层社保、车厘子今年品质差等）。
- `"evergreen"`（常青科普话题）：无特定新闻发生时间节点、平时随时可做的通用健康科普问答、生活习惯讨论、家常菜谱或平台常驻泛话题（如穿羽绒服两层更暖、控糖巨升糖食物、脂肪肝到肝癌4步、免疫系统报警症状、陈皮怎么泡茶、超日常美食教程速来get、家庭旅行像打副本等）。

【三、开放式动态分类词表先行与严格收敛（`taxonomy` + `t`）】：
1. **先归纳当期分类词表 `taxonomy`**：纵览全部输入热点，根据当天真实出现的事件主题动态归纳出 **5~8 个互斥、清晰的 4~6 字分类标签**（不设固定死枚举，随当天热点自然生成，例如 `寒潮防冻与防摔`、`疾病早筛与防治`、`饮食控糖与食安`、`医保与养老保障`、`少儿医疗与防护`、`睡眠与职场心理`、`运动与出行安全` 等）。
2. **严格使用词表归类**：每个簇的 `"t"` **必须 100% 取自你刚拟定的 `taxonomy` 数组**，把性质相近的事件归入同一大类，**严禁每条单独起一个一次性细碎标签**（杜绝同时出现“寒潮防冻”和“雪天防摔”、“食安曝光”和“肉类造假”这类近义碎词），同时严禁张冠李戴！

【四、完整性要求】：
- 输入中的每一个 `id` 都必须且只能出现在某一个簇的 `p` 或 `r` 中，不重不漏。

仅输出严格紧凑的 JSON 对象（先给 5~8 个动态分类词表 `taxonomy`，再给 `clusters`：`p`=主ID，`r`=同事件折叠ID数组，`t`=取自taxonomy的分类标签，`k`="event"或"evergreen"）：
{
  "taxonomy": ["4~6字动态类别A", "4~6字动态类别B"],
  "clusters": [
    {"p": 101, "r": [201, 305], "t": "4~6字动态类别A", "k": "event"},
    {"p": 102, "r": [], "t": "4~6字动态类别B", "k": "evergreen"}
  ]
}"""

STAGE2_CLUSTER_PROMPT_GENERIC = """你是内容团队的主编，正在对当前 24 小时热榜话题做【同一事件链去重归并】、【时效事件 vs 常青话题分档（`k`）】与【开放式动态分类词表收敛（`taxonomy` + `t`）】。
输入是一批热点（每条含 `id`、`title`、`heat`、`fact` 一句话新闻背景）。

1. **同一事件链归并**：只把同一场具体新闻事件的不同报道进展、或完全相同问题的不同标题归并进同一簇（`p` 为主词条 ID，`r` 为同事件衍生词条 ID 数组）；两件独立的事情绝对禁止合并（`r: []`）。
2. **时效分档（`k`）**：有具体新近事件、产品发布、人物动态、赛事/政策进展的填 `"event"`；无时效限制的通用科普问答、日常讨论或平台固定口号填 `"evergreen"`。
3. **动态词表先行（`taxonomy` + `t`）**：先根据全表真实内容动态归纳 **5~8 个** 互斥的 4~6 字分类标签放入 `"taxonomy"`，再让每个簇的 `"t"` 严格取自 `"taxonomy"`，严禁张冠李戴，严禁留下单条孤立近义碎标签。
4. **不重不漏**：输入中的每个 `id` 必须且只能出现一次。

仅输出严格紧凑的 JSON 对象：
{
  "taxonomy": ["4~6字动态类别A", "4~6字动态类别B"],
  "clusters": [
    {"p": 101, "r": [201], "t": "4~6字动态类别A", "k": "event"}
  ]
}"""

STAGE2_TAG_MERGE_PROMPT = """你是内容团队主编，正在把午会热点看板上过碎的分类标签合并收敛为 **6~9 个** 清晰、互斥的 4~6 字动态分类标签。
输入是一组当前标签（含簇数量 `count` 与代表标题 `samples`）。
请根据这些热点的真实主题动态归纳出 **6~9 个** 4~6 字大类标签放入 `taxonomy`，并在 `mapping` 中把输入的**每一个原标签**映射到 `taxonomy` 中的某一个标签：
1. 近义碎标签必须合并（如“寒潮防冻”、“暴雪预警”、“雪天骑手”统一合并为同一个冰雪防寒标签；“食安曝光”、“肉类造假”统一合并）。
2. **绝对禁止跨领域张冠李戴**：严禁把无关领域硬塞进特定天气或特定疾病标签（例如绝不能把“充电宝新国标/消费品抽检”塞进“冰雪防寒”！若有独立消费品/出行法规/民生热点，应在 `taxonomy` 中保留“消费与出行安全”或“民生与消费避坑”独立大类，总大类数控制在 6~9 个）。

仅输出严格 JSON 对象：
{
  "taxonomy": ["4~6字大类1", "4~6字大类2"],
  "mapping": {
    "原标签A": "4~6字大类1",
    "原标签B": "4~6字大类1"
  }
}"""


def ensure_hotspot_briefing_schema(desk: EditorialDesk) -> None:
    db_key = str(desk.archive.path.resolve())
    if db_key in _SCHEMA_INITIALIZED_PATHS:
        return
    with _SCHEMA_LOCK:
        if db_key in _SCHEMA_INITIALIZED_PATHS:
            return
        with desk.write() as db:
            db.executescript(SCHEMA)
            cols = {str(r[1]) for r in db.execute("PRAGMA table_info(desk_ai_topic_profiles)").fetchall()}
            if "content_kind" not in cols:
                db.execute("ALTER TABLE desk_ai_topic_profiles ADD COLUMN content_kind TEXT NOT NULL DEFAULT ''")
        if db_key != ":memory:":
            _SCHEMA_INITIALIZED_PATHS.add(db_key)


def normalize_dynamic_tag(raw_tag: str | None, *, fallback: str = "热点速览") -> str:
    cleaned = clean_env_labels(str(raw_tag or "").strip())
    cleaned = re.sub(r"[#＃【】\[\]\"'“”‘’《》()（）\r\n\t]+", "", cleaned).strip()
    cleaned = re.sub(r"\s+", "", cleaned)
    if len(cleaned) < 2:
        return fallback
    return cleaned[:10]


def normalize_content_kind(raw_kind: Any, *, fallback: str = "") -> str:
    val = str(raw_kind or "").strip().lower()
    if val in ("event", "breaking", "news") or "时效" in val or "事件" in val:
        return "event"
    if val in ("evergreen", "general", "faq", "qa") or "常青" in val or "科普" in val:
        return "evergreen"
    return fallback


def _fallback_kind_from_raw(raw_topic: dict[str, Any] | None) -> ContentKind:
    if raw_topic and raw_topic.get("topic_kind") == "evergreen":
        return "evergreen"
    return "event"


def _build_first_sentence(text: str, max_len: int = 44) -> str:
    cleaned = clean_env_labels(re.sub(r"\s+", " ", (text or "").strip()))
    if not cleaned:
        return ""
    first = re.split(r"[。！？!?；;\n]", cleaned)[0].strip()
    if len(first) <= max_len:
        return first
    return first[: max_len - 1].rstrip("，,、 ") + "…"


def _probe_dates_status(
    text: str,
    *,
    curr_year: int,
    now_dt: datetime,
    cutoff_dt: datetime,
    mentioned_years: set[int],
) -> tuple[bool, bool]:
    has_stale = False
    has_fresh = False
    for m in _DATE_YMD_RE.finditer(text or ""):
        yr, mo = int(m.group(1)), int(m.group(2))
        dy = int(m.group(3)) if m.group(3) else 15
        if yr in mentioned_years or yr > curr_year:
            continue
        try:
            cand_dt = datetime(yr, mo, min(dy, 28), tzinfo=SHANGHAI)
        except ValueError:
            cand_dt = datetime(yr, mo, 1, tzinfo=SHANGHAI)
        if cand_dt < cutoff_dt:
            has_stale = True
        elif cand_dt <= now_dt + timedelta(days=2):
            has_fresh = True
    if not has_stale:
        for m in _YEAR_ONLY_RE.finditer(text or ""):
            yr = int(m.group(1))
            if yr < curr_year and yr not in mentioned_years:
                if not (curr_year - yr == 1 and now_dt.month == 1):
                    has_stale = True
                    break
    return has_stale, has_fresh


def filter_fresh_event_snippets(
    hits: list[dict],
    headlines: list[str],
    *,
    reference_ts: float | None = None,
    max_age_days: int = 40,
) -> list[dict]:
    """Drop multi-year stale archives using purely objective temporal metadata."""
    if not hits:
        return []
    now_dt = datetime.fromtimestamp(reference_ts if reference_ts is not None else time.time(), SHANGHAI)
    curr_year = now_dt.year
    cutoff_dt = now_dt - timedelta(days=max_age_days)
    headline_blob = " ".join(h for h in headlines if h)
    mentioned_years = {int(m.group(1)) for m in _YEAR_ONLY_RE.finditer(headline_blob)}

    valid: list[dict] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        title = clean_env_labels(str(hit.get("title") or "").strip())
        content = clean_env_labels(str(hit.get("content") or "").strip())
        pub_date = str(hit.get("publish_date") or "").strip()
        url = sanitize_external_url(str(hit.get("url") or hit.get("link") or ""))
        if not title and not content:
            continue

        pub_stale, pub_fresh = _probe_dates_status(
            pub_date, curr_year=curr_year, now_dt=now_dt, cutoff_dt=cutoff_dt, mentioned_years=mentioned_years
        )
        title_stale, _ = _probe_dates_status(
            title, curr_year=curr_year, now_dt=now_dt, cutoff_dt=cutoff_dt, mentioned_years=mentioned_years
        )
        url_stale = False
        url_fresh = False
        if url:
            for um in _URL_YEAR_RE.finditer(url):
                yr = int(um.group(1))
                mo = int(um.group(2)) if um.group(2) else None
                dy = int(um.group(3)) if um.group(3) else None
                if yr in mentioned_years or yr > curr_year:
                    continue
                if mo is not None:
                    try:
                        cand_dt = datetime(yr, mo, min(dy or 28, 28), tzinfo=SHANGHAI)
                    except ValueError:
                        cand_dt = datetime(yr, mo, 1, tzinfo=SHANGHAI)
                    if cand_dt < cutoff_dt:
                        url_stale = True
                        break
                    if cand_dt <= now_dt + timedelta(days=2):
                        url_fresh = True
                elif yr < curr_year and not (curr_year - yr == 1 and now_dt.month == 1):
                    url_stale = True
                    break

        if pub_stale or title_stale or url_stale:
            continue

        if not (pub_fresh or url_fresh):
            body_stale, _ = _probe_dates_status(
                content[:140],
                curr_year=curr_year,
                now_dt=now_dt,
                cutoff_dt=cutoff_dt,
                mentioned_years=mentioned_years,
            )
            if body_stale:
                continue

        valid.append({
            "title": title[:90] or "相关报道",
            "media": clean_env_labels(str(hit.get("media") or "公开报道").strip())[:28] or "公开报道",
            "content": content[:380],
            "url": url,
            "publish_date": clean_env_labels(pub_date)[:20],
        })

    return valid


def _make_source_sig(title: str, native_summary: str) -> str:
    raw = f"{(title or '').strip()[:60]}||{(native_summary or '').strip()[:160]}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def reconcile_cluster_partition(
    raw_clusters: list[dict],
    universe_ids: list[int],
    heat_by_tid: dict[int, float],
    verified_by_tid: dict[int, bool],
    fallback_tag_by_tid: dict[int, str],
    fallback_kind_by_tid: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Enforce Exact Mathematical Partition over universe_ids (zero hallucinated IDs, zero duplicates, zero dropped IDs)."""
    universe_set = set(universe_ids)
    seen: set[int] = set()
    cleaned_clusters: list[dict[str, Any]] = []
    fb_kinds = fallback_kind_by_tid or {}

    for entry in raw_clusters or []:
        if not isinstance(entry, dict):
            continue
        raw_members: list[int] = []
        p_raw = entry.get("primary_id") if "primary_id" in entry else entry.get("p")
        try:
            if p_raw is not None:
                raw_members.append(int(p_raw))
        except (TypeError, ValueError):
            pass
        rel_seq = entry.get("related_ids") if "related_ids" in entry else entry.get("r")
        for r_id in rel_seq or []:
            try:
                raw_members.append(int(r_id))
            except (TypeError, ValueError):
                continue

        valid_members: list[int] = []
        for tid in raw_members:
            if tid in universe_set and tid not in seen:
                seen.add(tid)
                valid_members.append(tid)
        if not valid_members:
            continue

        max_heat = max(heat_by_tid.get(t, 0.0) for t in valid_members)
        first_cand = valid_members[0]
        if (
            heat_by_tid.get(first_cand, 0.0) >= max_heat * 0.75
            and (verified_by_tid.get(first_cand, False) or not any(verified_by_tid.get(t, False) for t in valid_members))
        ):
            primary_id = first_cand
        else:
            primary_id = max(
                valid_members,
                key=lambda t: (1 if verified_by_tid.get(t, False) else 0, heat_by_tid.get(t, 0.0), -t),
            )

        related_ids = sorted(
            [t for t in valid_members if t != primary_id],
            key=lambda t: (-heat_by_tid.get(t, 0.0), t),
        )
        raw_tag_val = entry.get("tag") if "tag" in entry else entry.get("t")
        tag = normalize_dynamic_tag(raw_tag_val, fallback=fallback_tag_by_tid.get(primary_id, "热点速览"))
        raw_kind_val = entry.get("kind") if "kind" in entry else entry.get("k")
        kind = normalize_content_kind(raw_kind_val, fallback=fb_kinds.get(primary_id) or "event") or "event"
        cleaned_clusters.append({
            "primary_id": primary_id,
            "related_ids": related_ids,
            "tag": tag,
            "kind": kind,
        })

    missing = sorted(universe_set - seen, key=lambda t: (-heat_by_tid.get(t, 0.0), t))
    for tid in missing:
        cleaned_clusters.append({
            "primary_id": tid,
            "related_ids": [],
            "tag": normalize_dynamic_tag(fallback_tag_by_tid.get(tid), fallback="热点速览"),
            "kind": normalize_content_kind(fb_kinds.get(tid), fallback="event") or "event",
        })

    cleaned_clusters.sort(
        key=lambda c: (
            -max([heat_by_tid.get(c["primary_id"], 0.0), *(heat_by_tid.get(r, 0.0) for r in c["related_ids"])]),
            c["primary_id"],
        )
    )
    return cleaned_clusters


def _attach_entry_headlines_and_summaries(
    archive: HotspotArchive,
    topics_by_tid: dict[int, dict[str, Any]],
    target_snap: int,
    hours: int,
    platform_filter: str | None = None,
) -> None:
    if not topics_by_tid:
        return
    period_start = target_snap - (hours - 1) * HOUR
    tid_json = json.dumps(sorted(topics_by_tid.keys()))
    with archive.connect() as db:
        rows = db.execute("""
            SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.url, e.summary, s.label
            FROM hourly_entries e
            JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
            WHERE e.snapshot_id BETWEEN ? AND ?
              AND s.status = 'fresh'
              AND e.topic_id IN (SELECT value FROM json_each(?))
              AND (? IS NULL OR e.platform = ?)
            ORDER BY e.snapshot_id DESC, e.rank ASC, e.platform ASC
        """, (period_start, target_snap, tid_json, platform_filter, platform_filter)).fetchall()

    headlines_by_tid: dict[int, list[dict[str, Any]]] = {}
    native_by_tid: dict[int, list[dict[str, str]]] = {}
    for r in rows:
        tid = int(r["topic_id"])
        plat = r["platform"]
        lbl = r["label"] or plat
        t_clean = clean_env_labels(r["title"].strip())
        url_clean = sanitize_external_url(r["url"])
        h_list = headlines_by_tid.setdefault(tid, [])
        if not any(x["platform"] == plat and x["title"] == t_clean for x in h_list):
            h_list.append({
                "platform": plat,
                "label": lbl,
                "rank": int(r["rank"]),
                "title": t_clean,
                "url": url_clean,
                "snapshot_id": int(r["snapshot_id"]),
            })
        summ = clean_env_labels(re.sub(r"\s+", " ", (r["summary"] or "").strip()))
        if summ:
            s_list = native_by_tid.setdefault(tid, [])
            if not any(summ[:30] in x["content"] for x in s_list):
                s_list.append({
                    "media": f"{lbl}导语",
                    "title": t_clean,
                    "content": summ[:600],
                    "url": url_clean,
                })

    for tid, t_obj in topics_by_tid.items():
        n_snips = sorted(native_by_tid.get(tid, []), key=lambda x: -len(x["content"]))
        sigs = t_obj.get("signals") or []
        t_obj["best_rank"] = min((int(s["rank"]) for s in sigs), default=99)
        t_obj["platform_headlines"] = headlines_by_tid.get(tid, [])[:6]
        t_obj["native_snippets"] = n_snips[:2]
        t_obj["best_native_summary"] = n_snips[0]["content"] if n_snips else ""


def _collect_spotlight_window_topics(
    archive: HotspotArchive,
    target_snap: int,
    hours: int,
    track_filter: BriefingTrack,
    platform_filter: str | None = None,
) -> dict[int, dict[str, Any]]:
    """Collect 100% genuine `archive.spotlight` candidate topics & their Grok/track health/insurance/AI angles."""
    if track_filter == "all":
        query_tracks: tuple[str, ...] = ("health", "insurance", "ai")
    elif track_filter == "main":
        query_tracks = ("health", "insurance")
    else:
        query_tracks = (track_filter,)

    merged: dict[int, dict[str, Any]] = {}
    angle_keys_by_tid: dict[int, set[tuple[str, int]]] = {}

    for tr in query_tracks:
        spot_items = archive.spotlight(
            target_snap,
            track=tr,  # type: ignore[arg-type]
            platform=platform_filter,
            unmatched=False,
            hours=hours,
            include_angles=True,
        )
        for item in spot_items:
            tid = int(item["topic_id"])
            existing = merged.get(tid)
            if existing is None:
                sigs = [
                    {
                        "platform": s["platform"],
                        "label": s["label"],
                        "rank": int(s["rank"]),
                        "title": clean_env_labels(s["title"]),
                        "url": sanitize_external_url(s["url"]),
                    }
                    for s in (item.get("signals") or [])
                ]
                angles_copy = list(item.get("grok_angles") or [])
                angle_keys_by_tid[tid] = {(str(a.get("run_id")), int(a.get("result_index", 0))) for a in angles_copy}
                merged[tid] = {
                    "topic_id": tid,
                    "title": clean_env_labels(item["title"]),
                    "topic_kind": item.get("topic_kind") or "event",
                    "directions": list(item.get("directions") or []),
                    "grok_directions": list(item.get("grok_directions") or []),
                    "heat_score": float(item.get("heat_score") or 0.0),
                    "in_board": bool(item.get("in_board")),
                    "last_seen_at": item.get("last_seen_at"),
                    "rising": list(item.get("rising") or []),
                    "signals": sigs,
                    "grok_angles": angles_copy,
                }
            else:
                for d in item.get("directions") or []:
                    if d not in existing["directions"]:
                        existing["directions"].append(d)
                for gd in item.get("grok_directions") or []:
                    if gd not in existing["grok_directions"]:
                        existing["grok_directions"].append(gd)
                seen_ak = angle_keys_by_tid.setdefault(tid, set())
                for ang in item.get("grok_angles") or []:
                    ak = (str(ang.get("run_id")), int(ang.get("result_index", 0)))
                    if ak not in seen_ak:
                        seen_ak.add(ak)
                        existing["grok_angles"].append(ang)

    _attach_entry_headlines_and_summaries(archive, merged, target_snap, hours, platform_filter=platform_filter)
    return merged


def _collect_raw_window_topics(
    archive: HotspotArchive,
    target_snap: int,
    hours: int,
    platform_filter: str | None = None,
) -> dict[int, dict[str, Any]]:
    period_start = target_snap - (hours - 1) * HOUR
    lookback = period_start - 2 * HOUR

    with archive.connect() as db:
        entry_rows = db.execute("""
            SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.url, e.summary, s.label
            FROM hourly_entries e
            JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
            WHERE e.snapshot_id BETWEEN ? AND ?
              AND s.status = 'fresh'
              AND (? IS NULL OR e.platform = ?)
            ORDER BY e.snapshot_id DESC, e.rank ASC, e.platform ASC
        """, (lookback, target_snap, platform_filter, platform_filter)).fetchall()

        in_window_tids = {int(r["topic_id"]) for r in entry_rows if int(r["snapshot_id"]) >= period_start}
        if not in_window_tids:
            return {}

        grok_angles_by_tid: dict[int, list[dict]] = {}
        seen_ak_by_tid: dict[int, set[tuple[str, int]]] = {}
        for tr in VALID_TRACKS:
            for tid, grp in archive._topic_inference_groups(db, in_window_tids, target_snap, tr, limit=60).items():
                tid_i = int(tid)
                seen_ak = seen_ak_by_tid.setdefault(tid_i, set())
                bucket_list = grok_angles_by_tid.setdefault(tid_i, [])
                for ang in grp:
                    ak = (str(ang.get("run_id")), int(ang.get("result_index", 0)))
                    if ak not in seen_ak:
                        seen_ak.add(ak)
                        bucket_list.append(ang)

    observations: dict[int, dict[int, dict[str, dict]]] = {}
    native_snippets_by_tid: dict[int, list[dict[str, str]]] = {}
    headlines_by_tid: dict[int, list[dict[str, Any]]] = {}

    for r in entry_rows:
        tid = int(r["topic_id"])
        if tid not in in_window_tids:
            continue
        snap = int(r["snapshot_id"])
        plat = r["platform"]
        observations.setdefault(tid, {}).setdefault(snap, {}).setdefault(plat, dict(r))
        if snap >= period_start:
            t_clean = clean_env_labels(r["title"].strip())
            url_clean = sanitize_external_url(r["url"])
            lbl = r["label"] or plat
            h_list = headlines_by_tid.setdefault(tid, [])
            if not any(x["platform"] == plat and x["title"] == t_clean for x in h_list):
                h_list.append({
                    "platform": plat,
                    "label": lbl,
                    "rank": int(r["rank"]),
                    "title": t_clean,
                    "url": url_clean,
                    "snapshot_id": snap,
                })
            summ = clean_env_labels(re.sub(r"\s+", " ", (r["summary"] or "").strip()))
            if summ:
                s_list = native_snippets_by_tid.setdefault(tid, [])
                if not any(summ[:30] in x["content"] for x in s_list):
                    s_list.append({
                        "media": f"{lbl}导语",
                        "title": t_clean,
                        "content": summ[:600],
                        "url": url_clean,
                    })

    topics: dict[int, dict[str, Any]] = {}
    for tid, obs in observations.items():
        in_period_snaps = [s for s in obs if s >= period_start]
        if not in_period_snaps:
            continue
        last_seen = max(in_period_snaps)
        in_board = last_seen == target_snap
        signals = sorted(obs[last_seen].values(), key=lambda s: int(s["rank"]))

        rising = []
        momentum = 0.0
        for sig in signals:
            plat = sig["platform"]
            hist = [obs.get(last_seen - off * HOUR, {}).get(plat) for off in (2, 1, 0)]
            ranks = [int(p["rank"]) if p is not None else None for p in hist]
            changes = [prev - nxt for prev, nxt in zip(ranks, ranks[1:]) if prev is not None and nxt is not None]
            if changes:
                momentum += PLATFORM_WEIGHTS.get(plat, 1.0) * sum(changes) / len(changes)
            if in_board and len(changes) == 2 and all(c > 0 for c in changes):
                rising.append({"platform": plat, "label": sig["label"], "ranks": ranks})

        rank_points = sum(PLATFORM_WEIGHTS.get(s["platform"], 1.0) * (31 - int(s["rank"])) / 3.0 for s in signals)
        momentum_points = max(-10.0, min(10.0, momentum * 0.5))
        age_hours = max(0.0, (target_snap - last_seen) / HOUR)
        heat = round(max(0.0, rank_points + momentum_points) * (2.0 ** (-age_hours / 6.0)), 1)

        n_snips = sorted(native_snippets_by_tid.get(tid, []), key=lambda x: -len(x["content"]))
        best_native = n_snips[0]["content"] if n_snips else ""
        topics[tid] = {
            "topic_id": tid,
            "title": clean_env_labels(signals[0]["title"]),
            "topic_kind": "event",
            "directions": [],
            "grok_directions": [],
            "heat_score": heat,
            "in_board": in_board,
            "last_seen_at": iso(last_seen),
            "best_rank": min(int(s["rank"]) for s in signals),
            "rising": rising,
            "signals": [
                {
                    "platform": s["platform"],
                    "label": s["label"],
                    "rank": int(s["rank"]),
                    "title": clean_env_labels(s["title"]),
                    "url": sanitize_external_url(s["url"]),
                }
                for s in signals
            ],
            "platform_headlines": headlines_by_tid.get(tid, [])[:6],
            "native_snippets": n_snips[:2],
            "best_native_summary": best_native,
            "grok_angles": grok_angles_by_tid.get(tid, []),
        }
    return topics


def _validate_stage1_profile(parsed: dict) -> None:
    if not isinstance(parsed.get("has_verified_fact"), bool):
        raise LLMError("has_verified_fact must be boolean")
    tag = str(parsed.get("suggested_tag") or "").strip()
    if len(tag) < 2:
        raise LLMError("suggested_tag missing")
    if parsed.get("has_verified_fact"):
        if len(str(parsed.get("one_liner") or "").strip()) < 8:
            raise LLMError("one_liner too short")
        if len(str(parsed.get("what_happened") or "").strip()) < 15:
            raise LLMError("what_happened too short")


def _build_single_topic_profile_lockfree(
    topic: dict[str, Any],
    *,
    prev_row: dict | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Fetch & verify news background context + content_kind + suggested category tag outside any DB write lock."""
    now_ts = now_ts if now_ts is not None else time.time()
    tid = int(topic["topic_id"])
    headlines = [h["title"] for h in topic.get("platform_headlines") or []] or [topic["title"]]
    native_snips = list(topic.get("native_snippets") or [])
    native_len = len(topic.get("best_native_summary") or "")
    sig = _make_source_sig(topic["title"], topic.get("best_native_summary") or "")
    recheck_count = (int(prev_row["recheck_count"]) + 1) if prev_row else 0
    prev_kind = normalize_content_kind(prev_row.get("content_kind") if prev_row else "", fallback="")

    web_hits: list[dict] = []
    if native_len < 110 and web_search_enabled():
        query = headlines[0][:64]
        try:
            with _WEB_SEARCH_SEM:
                raw_hits = zhipu_web_search(query, count=5, timeout=14)
            web_hits = filter_fresh_event_snippets(raw_hits, headlines, reference_ts=now_ts)[:4]
        except Exception as exc:
            LOGGER.warning("Hotspot briefing web search failed for topic_id=%s (%s): %s", tid, query, exc)

    sources_out: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for s in native_snips[:2]:
        u = s.get("url") or ""
        if u and u in seen_urls:
            continue
        if u:
            seen_urls.add(u)
        sources_out.append({"media": s["media"][:28], "title": s["title"][:80], "url": u})
    for w in web_hits:
        u = w.get("url") or ""
        if u and u in seen_urls:
            continue
        if u:
            seen_urls.add(u)
        sources_out.append({"media": w["media"][:28], "title": w["title"][:80], "url": u})

    if native_len < 12 and not web_hits:
        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": 1,
            "content_kind": prev_kind,
            "tracks": [],
            "suggested_tag": normalize_dynamic_tag(prev_row["suggested_tag"] if prev_row else "", fallback="热点速览"),
            "one_liner": "热榜新上词条，暂未检出权威媒体详讯",
            "what_happened": "该词条刚冲上平台热榜，原榜仅提供标题，且暂未检索到匹配的近期权威报道详讯。可结合下方切入点或点击原榜链接查看实时动态。",
            "public_focus": "",
            "multi_angles": [],
            "sources": sources_out,
            "source_status": "headline_only",
            "model": "circuit-breaker",
            "evaluated_at": now_ts,
        }

    if not llm_config():
        combined = " ".join(x["content"] for x in [*native_snips, *web_hits]).strip()
        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": 1,
            "content_kind": prev_kind,
            "tracks": [],
            "suggested_tag": "热点速览",
            "one_liner": _build_first_sentence(combined, 44) or "已提取原榜报道线索",
            "what_happened": combined[:240] or "请点击下方报道或原榜链接查看完整上下文。",
            "public_focus": "",
            "multi_angles": [],
            "sources": sources_out,
            "source_status": "web_verified" if web_hits else "native_summary",
            "model": "",
            "evaluated_at": now_ts,
        }

    llm_payload = {
        "headlines": headlines[:5],
        "native_board_summaries": [
            {"source": s["media"], "title": s["title"], "excerpt": s["content"][:420]}
            for s in native_snips[:2]
        ],
        "recent_news_reports": [
            {
                "media": w["media"],
                "title": w["title"],
                "publish_date": w["publish_date"],
                "excerpt": w["content"][:340],
            }
            for w in web_hits
        ],
    }

    try:
        parsed, used_model = call_llm_json(
            STAGE1_PROFILE_PROMPT,
            llm_payload,
            max_tokens=1200,
            timeout=25,
            thinking=False,
            reasoning_effort="minimal",
            required_keys=("has_verified_fact", "suggested_tag"),
            validator=_validate_stage1_profile,
            purpose="hotspot_briefing_profile",
        )
    except ContentSafetyFilterError:
        if web_hits and native_snips:
            try:
                parsed, used_model = call_llm_json(
                    STAGE1_PROFILE_PROMPT,
                    {**llm_payload, "recent_news_reports": []},
                    max_tokens=1100,
                    timeout=18,
                    thinking=False,
                    reasoning_effort="minimal",
                    required_keys=("has_verified_fact", "suggested_tag"),
                    validator=_validate_stage1_profile,
                    purpose="hotspot_briefing_profile_native_only",
                )
                web_hits = []
                sources_out = [s for s in sources_out if "导语" in s["media"]]
            except (ContentSafetyFilterError, LLMError):
                return _safety_filtered_profile_record(tid, sig, native_len, recheck_count, topic, now_ts, prev_kind)
        else:
            return _safety_filtered_profile_record(tid, sig, native_len, recheck_count, topic, now_ts, prev_kind)
    except LLMError as err:
        LOGGER.warning("Stage-1 profile LLM degraded for topic_id=%s: %s", tid, err)
        combined = " ".join(x["content"] for x in [*native_snips, *web_hits]).strip()
        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": 1,
            "content_kind": prev_kind,
            "tracks": [],
            "suggested_tag": normalize_dynamic_tag(prev_row["suggested_tag"] if prev_row else "", fallback="热点速览"),
            "one_liner": _build_first_sentence(combined, 44) or "已获取热榜线索，后台下一轮自动重试提炼",
            "what_happened": combined[:220] or "暂未完成结构化摘要提炼，请参考下方原榜链接。",
            "public_focus": "",
            "multi_angles": [],
            "sources": sources_out,
            "source_status": "degraded_retryable",
            "model": "",
            "evaluated_at": now_ts,
        }

    tag = normalize_dynamic_tag(parsed.get("suggested_tag"), fallback="热点速览")
    inferred_kind = normalize_content_kind(parsed.get("content_kind"), fallback=prev_kind)

    if not parsed.get("has_verified_fact"):
        native_only_sources = [s for s in sources_out if "导语" in s["media"]]
        has_rich_native = native_len >= 45
        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": 1,
            "content_kind": inferred_kind,
            "tracks": [],
            "suggested_tag": tag,
            "one_liner": (
                _build_first_sentence(topic.get("best_native_summary") or "", 44)
                if has_rich_native
                else (_build_first_sentence(topic.get("best_native_summary") or "", 42) or "热榜新上词条，暂未检出权威媒体详讯")
            ),
            "what_happened": (
                (topic.get("best_native_summary") or "")[:260]
                if native_len >= 12
                else "该词条刚冲上平台热榜，原榜仅提供标题，且暂未检索到匹配的近期权威报道详讯。建议点击下方原榜链接查看实时动态。"
            ),
            "public_focus": clean_env_labels(str(parsed.get("public_focus") or "").strip())[:160],
            "multi_angles": [],
            "sources": native_only_sources,
            "source_status": "native_summary" if has_rich_native else "headline_only",
            "model": used_model,
            "evaluated_at": now_ts,
        }

    return {
        "topic_id": tid,
        "source_sig": sig,
        "native_summary_len": native_len,
        "recheck_count": recheck_count,
        "curated_eligible": 1,
        "content_kind": inferred_kind or "event",
        "tracks": [],
        "suggested_tag": tag,
        "one_liner": clean_env_labels(str(parsed.get("one_liner") or "").strip())[:64],
        "what_happened": clean_env_labels(str(parsed.get("what_happened") or "").strip())[:300],
        "public_focus": clean_env_labels(str(parsed.get("public_focus") or "").strip())[:200],
        "multi_angles": [],
        "sources": sources_out,
        "source_status": "web_verified" if web_hits else "native_summary",
        "model": used_model,
        "evaluated_at": now_ts,
    }


def _safety_filtered_profile_record(
    tid: int,
    sig: str,
    native_len: int,
    recheck_count: int,
    topic: dict,
    now_ts: float,
    prev_kind: str = "",
) -> dict[str, Any]:
    native_txt = topic.get("best_native_summary") or ""
    return {
        "topic_id": tid,
        "source_sig": sig,
        "native_summary_len": native_len,
        "recheck_count": recheck_count,
        "curated_eligible": 1,
        "content_kind": prev_kind or "event",
        "tracks": [],
        "suggested_tag": "社会资讯",
        "one_liner": _build_first_sentence(native_txt, 44) or "平台在榜词条，点击下方原榜链接查看详情",
        "what_happened": native_txt[:220] or "该词条详情请直接点击下方原榜链接查看原始报道。",
        "public_focus": "",
        "multi_angles": [],
        "sources": [{"media": s["media"][:28], "title": s["title"][:80], "url": s["url"]} for s in (topic.get("native_snippets") or [])[:1]],
        "source_status": "safety_filtered",
        "model": "safety-filter",
        "evaluated_at": now_ts,
    }


def _save_profile_records(desk: EditorialDesk, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    with desk.write() as db:
        db.executemany("""
            INSERT INTO desk_ai_topic_profiles(
                topic_id, source_sig, native_summary_len, recheck_count, curated_eligible,
                content_kind, tracks_json, suggested_tag, one_liner, what_happened, public_focus,
                multi_angles_json, sources_json, source_status, model, evaluated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(topic_id) DO UPDATE SET
                source_sig = excluded.source_sig,
                native_summary_len = excluded.native_summary_len,
                recheck_count = excluded.recheck_count,
                content_kind = CASE WHEN excluded.content_kind != '' THEN excluded.content_kind ELSE desk_ai_topic_profiles.content_kind END,
                suggested_tag = excluded.suggested_tag,
                one_liner = excluded.one_liner,
                what_happened = excluded.what_happened,
                public_focus = excluded.public_focus,
                sources_json = excluded.sources_json,
                source_status = excluded.source_status,
                model = excluded.model,
                evaluated_at = excluded.evaluated_at
        """, [
            (
                r["topic_id"],
                r["source_sig"],
                r["native_summary_len"],
                r["recheck_count"],
                r["curated_eligible"],
                r.get("content_kind") or "",
                json.dumps(r["tracks"], ensure_ascii=False),
                r["suggested_tag"],
                r["one_liner"],
                r["what_happened"],
                r["public_focus"],
                json.dumps(r["multi_angles"], ensure_ascii=False),
                json.dumps(r["sources"], ensure_ascii=False),
                r["source_status"],
                r["model"],
                r["evaluated_at"],
            )
            for r in records
        ])


_TAG_STOP_CHARS = frozenset("与和及的之类话题事件动态热闻速览科普关注指南日常")


def _tag_core_tokens(tag: str) -> tuple[set[str], set[str]]:
    clean = normalize_dynamic_tag(tag, fallback="")
    core_chars = {ch for ch in clean if ch not in _TAG_STOP_CHARS}
    if not core_chars and clean:
        core_chars = set(clean)
    bigrams = {
        clean[i : i + 2]
        for i in range(max(0, len(clean) - 1))
        if not any(c in _TAG_STOP_CHARS for c in clean[i : i + 2])
    }
    return core_chars, bigrams


def _tag_lexical_similarity(tag_a: str, tag_b: str) -> float:
    a = normalize_dynamic_tag(tag_a, fallback="")
    b = normalize_dynamic_tag(tag_b, fallback="")
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 2 and len(b) >= 2 and (a in b or b in a):
        return 0.85
    chars_a, bg_a = _tag_core_tokens(a)
    chars_b, bg_b = _tag_core_tokens(b)
    if not chars_a or not chars_b:
        return 0.0
    shared_bg = len(bg_a & bg_b)
    shared_ch = len(chars_a & chars_b)
    if shared_bg == 0 and shared_ch < 2:
        return 0.0
    denom = max(1.0, float(min(len(chars_a), len(chars_b))))
    return (1.35 * shared_bg + 0.6 * shared_ch) / denom


def _snap_clusters_to_taxonomy(raw_clusters: list[dict], raw_taxonomy: Any) -> list[dict]:
    if not isinstance(raw_taxonomy, list) or not raw_clusters:
        return raw_clusters
    taxonomy: list[str] = []
    for t_item in raw_taxonomy:
        norm = normalize_dynamic_tag(str(t_item or ""), fallback="")
        if len(norm) >= 2 and norm not in taxonomy:
            taxonomy.append(norm)
    taxonomy = taxonomy[:MAX_DYNAMIC_TAGS_PER_KIND]
    if not taxonomy:
        return raw_clusters

    taxonomy_set = set(taxonomy)
    out: list[dict] = []
    for cl in raw_clusters:
        if not isinstance(cl, dict):
            continue
        cl_copy = dict(cl)
        raw_t = cl_copy.get("tag") if "tag" in cl_copy else cl_copy.get("t")
        norm_t = normalize_dynamic_tag(str(raw_t or ""), fallback="")
        if norm_t and norm_t not in taxonomy_set:
            best_tax = max(taxonomy, key=lambda tx: _tag_lexical_similarity(norm_t, tx))
            if _tag_lexical_similarity(norm_t, best_tax) >= 0.42:
                if "tag" in cl_copy:
                    cl_copy["tag"] = best_tax
                else:
                    cl_copy["t"] = best_tax
        out.append(cl_copy)
    return out


def consolidate_excess_tags_deterministic(
    clusters: list[dict[str, Any]],
    *,
    tag_field: str = "tag",
    kind_field: str = "kind",
    max_tags: int = MAX_DYNAMIC_TAGS_PER_KIND,
) -> list[dict[str, Any]]:
    """Zero-I/O (<1ms) tag deduplication & cap per content_kind: merges near-synonym tags & prevents 40+ singleton floods."""
    if not clusters or max_tags < 2:
        return clusters

    by_kind: dict[str, list[dict[str, Any]]] = {"event": [], "evergreen": []}
    for cl in clusters:
        ck = "evergreen" if cl.get(kind_field) == "evergreen" else "event"
        by_kind[ck].append(cl)

    for ck, group in by_kind.items():
        counts: dict[str, int] = {}
        first_idx: dict[str, int] = {}
        for idx, cl in enumerate(group):
            tg = normalize_dynamic_tag(cl.get(tag_field), fallback="热点速览")
            cl[tag_field] = tg
            counts[tg] = counts.get(tg, 0) + 1
            if tg not in first_idx:
                first_idx[tg] = idx

        # Pass 1: Collapse near-duplicate sibling tags (e.g. '寒潮防滑防摔' -> '寒潮防冻与防摔') into higher-count canonicals
        ordered_initial = sorted(counts.keys(), key=lambda t: (-counts[t], first_idx[t]))
        canonicals: list[str] = []
        canon_counts: dict[str, int] = {}
        syn_remap: dict[str, str] = {}
        for tg in ordered_initial:
            if canonicals:
                best_c = max(canonicals, key=lambda c: _tag_lexical_similarity(tg, c))
                if _tag_lexical_similarity(tg, best_c) >= 0.55:
                    syn_remap[tg] = best_c
                    canon_counts[best_c] += counts[tg]
                    continue
            canonicals.append(tg)
            canon_counts[tg] = counts[tg]
            syn_remap[tg] = tg

        for cl in group:
            cl[tag_field] = syn_remap.get(cl[tag_field], cl[tag_field])

        if len(canonicals) <= max_tags:
            continue

        # Pass 2: Select mutually distinct top anchors so duplicate sub-themes never consume multiple anchor slots
        umbrella = "综合健康科普" if ck == "evergreen" else "民生与社会热点"
        ordered_tags = sorted(canonicals, key=lambda t: (-canon_counts[t], first_idx[t]))
        anchor_cap = max_tags - 1
        anchors: list[str] = []
        for tg in ordered_tags:
            if tg == umbrella:
                continue
            if len(anchors) >= anchor_cap:
                break
            if anchors and max(_tag_lexical_similarity(tg, a) for a in anchors) >= 0.44:
                continue
            anchors.append(tg)
        if len(anchors) < anchor_cap:
            for tg in ordered_tags:
                if tg != umbrella and tg not in anchors and len(anchors) < anchor_cap:
                    anchors.append(tg)
        anchor_set = set(anchors)

        remap: dict[str, str] = {}
        unmatched_tail: list[str] = []
        for tg in ordered_tags:
            if tg in anchor_set:
                remap[tg] = tg
                continue
            if anchors:
                best_a = max(anchors, key=lambda a: _tag_lexical_similarity(tg, a))
                if _tag_lexical_similarity(tg, best_a) >= 0.34:
                    remap[tg] = best_a
                    continue
            unmatched_tail.append(tg)

        if len(unmatched_tail) == 1 and (len(anchor_set) + 1) <= max_tags:
            remap[unmatched_tail[0]] = unmatched_tail[0]
        else:
            for tg in unmatched_tail:
                remap[tg] = umbrella

        for cl in group:
            cl[tag_field] = remap.get(cl[tag_field], cl[tag_field])

    return clusters


def _llm_merge_excess_tags_lockfree(
    clusters: list[dict[str, Any]],
    cand_by_tid: dict[int, dict[str, Any]],
    *,
    max_tags: int = MAX_DYNAMIC_TAGS_PER_KIND,
    stop: Any = None,
) -> list[dict[str, Any]]:
    """Fast (~2-3s) lock-free AI pass that consolidates >8 fragmented tags per content_kind into 5~8 clean categories."""
    if not clusters or not llm_config():
        return clusters

    by_kind: dict[str, list[dict[str, Any]]] = {"event": [], "evergreen": []}
    for cl in clusters:
        ck = "evergreen" if cl.get("kind") == "evergreen" else "event"
        by_kind[ck].append(cl)

    for ck, group in by_kind.items():
        if stop is not None and stop.is_set():
            break
        tag_buckets: dict[str, list[str]] = {}
        for cl in group:
            tg = normalize_dynamic_tag(cl.get("tag"), fallback="热点速览")
            title = (cand_by_tid.get(int(cl["primary_id"])) or {}).get("title") or ""
            b_list = tag_buckets.setdefault(tg, [])
            if title and len(b_list) < 2:
                b_list.append(title[:32])
        if len(tag_buckets) <= max_tags:
            continue

        tag_payload = [
            {"tag": tg, "count": sum(1 for c in group if c.get("tag") == tg), "samples": samples}
            for tg, samples in sorted(tag_buckets.items(), key=lambda kv: -len(kv[1]))
        ]
        try:
            parsed, _ = call_llm_json(
                STAGE2_TAG_MERGE_PROMPT,
                {"kind": ck, "tags": tag_payload},
                max_tokens=4500,
                timeout=25,
                thinking=False,
                reasoning_effort="minimal",
                allow_model_fallback=False,
                required_keys=("mapping",),
                purpose="hotspot_briefing_tag_merge",
            )
            raw_map = parsed.get("mapping") if isinstance(parsed.get("mapping"), dict) else {}
            raw_tax = parsed.get("taxonomy") if isinstance(parsed.get("taxonomy"), list) else []
            allowed_tax: list[str] = []
            for tx in raw_tax:
                nt = normalize_dynamic_tag(str(tx or ""), fallback="")
                if len(nt) >= 2 and nt not in allowed_tax:
                    allowed_tax.append(nt)
            allowed_tax = allowed_tax[:max_tags]
            allowed_set = set(allowed_tax)

            clean_map: dict[str, str] = {}
            for k_old, v_new in raw_map.items():
                old_norm = normalize_dynamic_tag(str(k_old or ""), fallback="")
                new_norm = normalize_dynamic_tag(str(v_new or ""), fallback="")
                if not old_norm or len(new_norm) < 2:
                    continue
                if allowed_set and new_norm not in allowed_set:
                    best_tx = max(allowed_tax, key=lambda tx: _tag_lexical_similarity(new_norm, tx))
                    if _tag_lexical_similarity(new_norm, best_tx) >= 0.35:
                        new_norm = best_tx
                clean_map[old_norm] = new_norm

            for cl in group:
                cur_t = normalize_dynamic_tag(cl.get("tag"), fallback="热点速览")
                if cur_t in clean_map:
                    cl["tag"] = clean_map[cur_t]
        except (ContentSafetyFilterError, LLMError) as exc:
            LOGGER.warning("Stage-2 excess tag merge fallback to deterministic consolidation (%s): %s", ck, exc)

    return consolidate_excess_tags_deterministic(clusters, tag_field="tag", kind_field="kind", max_tags=max_tags)


def _run_stage2_window_clustering_lockfree(
    candidates: list[dict[str, Any]],
    profiles_by_tid: dict[int, dict[str, Any]],
    *,
    system_prompt: str,
    include_angle_hint: bool = False,
    stop: Any = None,
) -> tuple[list[dict[str, Any]], str, bool]:
    """Run global Stage-2 AI event-chain clustering, content_kind classification & 5~8 dynamic tag harmonization.

    Returns `(clusters, used_model, is_ok)` where `is_ok=True` when clustering genuinely succeeded or pool `<= 1`.
    """
    if not candidates:
        return [], "", True

    cand_by_tid = {int(c["topic_id"]): c for c in candidates}
    universe_ids = [int(c["topic_id"]) for c in candidates]
    heat_by_tid = {int(c["topic_id"]): float(c["heat_score"]) for c in candidates}
    verified_by_tid = {
        tid: profiles_by_tid.get(tid, {}).get("source_status") in ("web_verified", "native_summary")
        for tid in universe_ids
    }
    fallback_tag_by_tid = {
        tid: normalize_dynamic_tag(profiles_by_tid.get(tid, {}).get("suggested_tag"), fallback="热点速览")
        for tid in universe_ids
    }
    fallback_kind_by_tid = {
        tid: normalize_content_kind(
            profiles_by_tid.get(tid, {}).get("content_kind"),
            fallback=_fallback_kind_from_raw(cand_by_tid.get(tid)),
        )
        for tid in universe_ids
    }

    safe_for_llm = [
        c for c in candidates
        if profiles_by_tid.get(int(c["topic_id"]), {}).get("source_status") != "safety_filtered"
    ]
    if len(safe_for_llm) <= 1:
        trivial = reconcile_cluster_partition(
            [], universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid, fallback_kind_by_tid
        )
        return trivial, "", True
    if not llm_config():
        degraded = consolidate_excess_tags_deterministic(
            reconcile_cluster_partition(
                [], universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid, fallback_kind_by_tid
            )
        )
        return degraded, "", False

    llm_items = []
    for c in safe_for_llm[:MAX_STAGE2_POOL]:
        tid = int(c["topic_id"])
        prof = profiles_by_tid.get(tid, {})
        entry: dict[str, Any] = {
            "id": tid,
            "title": c["title"][:46],
            "heat": c["heat_score"],
            "fact": (prof.get("one_liner") or (c.get("best_native_summary") or "")[:42] or c["title"][:32])[:46],
        }
        if include_angle_hint:
            angs = c.get("grok_angles") or []
            if angs:
                entry["angle"] = clean_env_labels(str(angs[0].get("angle") or ""))[:38]
        llm_items.append(entry)

    # For <= 54 items run single global shot; for > 54 items jump straight to pre-grouped bisect to avoid 70s gateway timeouts!
    if len(llm_items) <= 54:
        try:
            parsed, used_model = call_llm_json(
                system_prompt,
                {"hotspots": llm_items},
                max_tokens=16000,
                timeout=68,
                thinking=False,
                reasoning_effort="minimal",
                allow_model_fallback=False,
                required_keys=("clusters",),
                purpose="hotspot_briefing_cluster",
            )
            raw_clusters = parsed.get("clusters") if isinstance(parsed.get("clusters"), list) else []
            raw_clusters = _snap_clusters_to_taxonomy(raw_clusters, parsed.get("taxonomy"))
            reconciled = reconcile_cluster_partition(
                raw_clusters, universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid, fallback_kind_by_tid
            )
            reconciled = _llm_merge_excess_tags_lockfree(reconciled, cand_by_tid, stop=stop)
            return reconciled, used_model, True
        except (ContentSafetyFilterError, LLMError) as err:
            LOGGER.warning("Stage-2 full-batch clustering failed (%d items): %s", len(llm_items), err)

    # Pre-grouped bisect retry: group by Stage-1 (kind, suggested_tag) so same-event items land in the same half!
    if len(llm_items) > 16 and not (stop is not None and stop.is_set()):
        grouped_items = sorted(
            llm_items,
            key=lambda it: (
                fallback_kind_by_tid.get(int(it["id"]), "event"),
                fallback_tag_by_tid.get(int(it["id"]), ""),
                -float(it.get("heat") or 0.0),
                int(it["id"]),
            ),
        )
        mid = len(grouped_items) // 2
        halves = (grouped_items[:mid], grouped_items[mid:])
        combined_raw: list[dict] = []
        chunk_model = ""
        bisect_ok = True
        for half in halves:
            if stop is not None and stop.is_set():
                bisect_ok = False
                break
            try:
                p_half, m_half = call_llm_json(
                    system_prompt,
                    {"hotspots": half},
                    max_tokens=12000,
                    timeout=52,
                    thinking=False,
                    reasoning_effort="minimal",
                    allow_model_fallback=False,
                    required_keys=("clusters",),
                    purpose="hotspot_briefing_cluster",
                )
                c_half = p_half.get("clusters") if isinstance(p_half.get("clusters"), list) else []
                combined_raw.extend(_snap_clusters_to_taxonomy(c_half, p_half.get("taxonomy")))
                chunk_model = chunk_model or m_half
            except (ContentSafetyFilterError, LLMError) as half_err:
                LOGGER.warning("Stage-2 bisect chunk failed (%d items): %s", len(half), half_err)
                bisect_ok = False
                break

        if bisect_ok and combined_raw:
            reconciled = reconcile_cluster_partition(
                combined_raw, universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid, fallback_kind_by_tid
            )
            reconciled = _llm_merge_excess_tags_lockfree(reconciled, cand_by_tid, stop=stop)
            return reconciled, chunk_model or "chunked", True

    reconciled = consolidate_excess_tags_deterministic(
        reconcile_cluster_partition(
            [], universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid, fallback_kind_by_tid
        )
    )
    return reconciled, "", False


def run_hourly_briefing_pipeline(
    desk: EditorialDesk,
    stop: Any = None,
    *,
    target_snapshot_id: int | None = None,
) -> dict[str, Any]:
    """Hourly background AI job: enrich spotlight & raw-top topics with verified news context, event/evergreen kind & dynamic clusters."""
    if not llm_config():
        return {"snapshot_id": None, "triaged": 0, "profiled": 0, "curated_clusters": 0, "raw_top_clusters": 0}

    ensure_hotspot_briefing_schema(desk)
    if not _PIPELINE_LOCK.acquire(blocking=False):
        return {"snapshot_id": None, "skipped": "already_running"}

    try:
        with desk.archive.connect() as db:
            if target_snapshot_id is None:
                snap_row = db.execute(
                    "SELECT id FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if not snap_row:
                    return {"snapshot_id": None, "triaged": 0, "profiled": 0, "curated_clusters": 0, "raw_top_clusters": 0}
                snap_id = int(snap_row["id"])
            else:
                snap_id = int(target_snapshot_id)

        spotlight_main_map = _collect_spotlight_window_topics(desk.archive, snap_id, hours=24, track_filter="main")
        spotlight_ai_map = _collect_spotlight_window_topics(desk.archive, snap_id, hours=24, track_filter="ai")
        raw_topics_map = _collect_raw_window_topics(desk.archive, snap_id, hours=24)

        if not spotlight_main_map and not spotlight_ai_map and not raw_topics_map:
            return {"snapshot_id": snap_id, "triaged": 0, "profiled": 0, "curated_clusters": 0, "raw_top_clusters": 0}

        ordered_main = sorted(
            spotlight_main_map.values(),
            key=lambda t: (-bool(t.get("grok_angles")), -float(t["heat_score"]), -int(t["in_board"]), int(t["topic_id"])),
        )[:MAX_STAGE2_POOL]
        ordered_ai = sorted(
            spotlight_ai_map.values(),
            key=lambda t: (-bool(t.get("grok_angles")), -float(t["heat_score"]), -int(t["in_board"]), int(t["topic_id"])),
        )[:MAX_STAGE2_POOL]
        ordered_raw_top = sorted(
            raw_topics_map.values(),
            key=lambda t: (-float(t["heat_score"]), -int(t["in_board"]), int(t["best_rank"]), int(t["topic_id"])),
        )[:RAW_TOP_EXEMPT_COUNT]

        target_by_tid: dict[int, dict[str, Any]] = {}
        for item in (*ordered_main, *ordered_ai, *ordered_raw_top):
            tid = int(item["topic_id"])
            if tid not in target_by_tid:
                target_by_tid[tid] = item

        with desk.archive.connect() as db:
            tid_json = json.dumps(sorted(target_by_tid.keys()))
            existing_profiles = {
                int(r["topic_id"]): dict(r)
                for r in db.execute(
                    "SELECT * FROM desk_ai_topic_profiles WHERE topic_id IN (SELECT value FROM json_each(?))",
                    (tid_json,),
                ).fetchall()
            }

        now_ts = time.time()
        need_deep_profile: list[dict[str, Any]] = []
        for tid, topic in target_by_tid.items():
            prev = existing_profiles.get(tid)
            native_len = len(topic.get("best_native_summary") or "")
            if prev is None:
                need_deep_profile.append(topic)
                continue
            st = prev["source_status"]
            age_sec = max(0.0, now_ts - float(prev["evaluated_at"]))
            prev_native_len = int(prev["native_summary_len"] or 0)
            rechecks = int(prev["recheck_count"] or 0)
            if st == "screened_out":
                need_deep_profile.append(topic)
            elif st == "degraded_retryable" and age_sec >= 600 and rechecks < 2:
                need_deep_profile.append(topic)
            elif st == "headline_only" and (
                (native_len >= 45 and prev_native_len < 30)
                or (topic["in_board"] and rechecks < 1 and age_sec >= 2100)
            ):
                need_deep_profile.append(topic)

        need_deep_profile.sort(key=lambda t: (-float(t["heat_score"]), -int(t["in_board"]), int(t["topic_id"])))
        profiled_count = 0
        batch_size = 12
        for b_start in range(0, len(need_deep_profile), batch_size):
            if stop is not None and stop.is_set():
                return {"snapshot_id": snap_id, "aborted": True}
            batch = need_deep_profile[b_start : b_start + batch_size]
            batch_records: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=min(6, len(batch))) as pool:
                fut_map = {
                    pool.submit(
                        _build_single_topic_profile_lockfree,
                        cand,
                        prev_row=existing_profiles.get(int(cand["topic_id"])),
                        now_ts=time.time(),
                    ): cand
                    for cand in batch
                }
                for fut in as_completed(fut_map):
                    rec = fut.result()
                    batch_records.append(rec)
                    profiled_count += 1
                    rtid = int(rec["topic_id"])
                    existing_profiles[rtid] = {
                        **rec,
                        "tracks_json": "[]",
                        "multi_angles_json": "[]",
                        "sources_json": json.dumps(rec["sources"], ensure_ascii=False),
                    }
            if batch_records:
                _save_profile_records(desk, batch_records)

        if stop is not None and stop.is_set():
            return {"snapshot_id": snap_id, "aborted": True}

        with desk.archive.connect() as db:
            existing_digests = {
                r["mode"]: dict(r)
                for r in db.execute(
                    "SELECT mode, model, clusters_json, created_at FROM desk_ai_window_digests WHERE snapshot_id = ?",
                    (snap_id,),
                ).fetchall()
            }
            latest_inf_row = db.execute("SELECT MAX(stored_at) AS max_ts FROM inference_runs").fetchone()
            latest_inf_ts = float(latest_inf_row["max_ts"] or 0.0) if latest_inf_row else 0.0

        prev_cur_parsed: dict[str, Any] = {}
        prev_raw_parsed: dict[str, Any] = {}
        if "curated" in existing_digests:
            try:
                cand_p = json.loads(existing_digests["curated"]["clusters_json"] or "{}")
                if isinstance(cand_p, dict) and cand_p.get("v") == DIGEST_VERSION:
                    prev_cur_parsed = cand_p
            except Exception:
                prev_cur_parsed = {}
        if "raw_top" in existing_digests:
            try:
                cand_r = json.loads(existing_digests["raw_top"]["clusters_json"] or "{}")
                if isinstance(cand_r, dict) and cand_r.get("v") == DIGEST_VERSION:
                    prev_raw_parsed = cand_r
            except Exception:
                prev_raw_parsed = {}

        inf_covered = (
            "curated" in existing_digests
            and float(existing_digests["curated"]["created_at"]) >= latest_inf_ts
        )
        reuse_main = bool(
            profiled_count == 0
            and inf_covered
            and prev_cur_parsed.get("main_ok") is True
            and isinstance(prev_cur_parsed.get("main"), list)
        )
        reuse_ai = bool(
            profiled_count == 0
            and inf_covered
            and prev_cur_parsed.get("ai_ok") is True
            and isinstance(prev_cur_parsed.get("ai"), list)
        )
        reuse_raw = bool(
            profiled_count == 0
            and prev_raw_parsed.get("ok") is True
            and isinstance(prev_raw_parsed.get("items"), list)
        )

        if reuse_main and reuse_ai and reuse_raw:
            return {
                "snapshot_id": snap_id,
                "triaged": 0,
                "profiled": 0,
                "curated_clusters": 0,
                "raw_top_clusters": 0,
                "up_to_date": True,
            }

        # 10-minute cooldown before retrying failed Stage-2 sub-pools when no new profiles or inference runs arrived
        now_chk = time.time()
        cur_cooldown = bool(
            profiled_count == 0
            and inf_covered
            and "curated" in existing_digests
            and (now_chk - float(existing_digests["curated"]["created_at"]) < 600)
        )
        raw_cooldown = bool(
            profiled_count == 0
            and "raw_top" in existing_digests
            and (now_chk - float(existing_digests["raw_top"]["created_at"]) < 600)
        )
        if (reuse_main or cur_cooldown) and (reuse_ai or cur_cooldown) and (reuse_raw or raw_cooldown):
            return {
                "snapshot_id": snap_id,
                "triaged": 0,
                "profiled": 0,
                "curated_clusters": 0,
                "raw_top_clusters": 0,
                "up_to_date": True,
            }

        if reuse_main:
            main_clusters = prev_cur_parsed["main"]
            main_model = existing_digests["curated"]["model"] or "reused"
            main_ok = True
        else:
            main_clusters, main_model, main_ok = _run_stage2_window_clustering_lockfree(
                ordered_main,
                existing_profiles,
                system_prompt=STAGE2_CLUSTER_PROMPT_MAIN,
                include_angle_hint=True,
                stop=stop,
            )
        if stop is not None and stop.is_set():
            return {"snapshot_id": snap_id, "aborted": True}

        if reuse_ai:
            ai_clusters = prev_cur_parsed["ai"]
            ai_model = existing_digests["curated"]["model"] or "reused"
            ai_ok = True
        else:
            ai_clusters, ai_model, ai_ok = _run_stage2_window_clustering_lockfree(
                ordered_ai,
                existing_profiles,
                system_prompt=STAGE2_CLUSTER_PROMPT_GENERIC,
                include_angle_hint=False,
                stop=stop,
            )
        if stop is not None and stop.is_set():
            return {"snapshot_id": snap_id, "aborted": True}

        if reuse_raw:
            raw_top_clusters = prev_raw_parsed["items"]
            raw_top_model = existing_digests["raw_top"]["model"] or "reused"
            raw_top_ok = True
        else:
            raw_top_clusters, raw_top_model, raw_top_ok = _run_stage2_window_clustering_lockfree(
                ordered_raw_top,
                existing_profiles,
                system_prompt=STAGE2_CLUSTER_PROMPT_GENERIC,
                include_angle_hint=False,
                stop=stop,
            )

        # Never overwrite an already-succeeded sub-pool on this snapshot with a degraded singleton fallback!
        if not main_ok and prev_cur_parsed.get("main_ok") is True and isinstance(prev_cur_parsed.get("main"), list):
            main_clusters = prev_cur_parsed["main"]
            main_ok = True
            main_model = existing_digests["curated"]["model"] or "preserved"
        if not ai_ok and prev_cur_parsed.get("ai_ok") is True and isinstance(prev_cur_parsed.get("ai"), list):
            ai_clusters = prev_cur_parsed["ai"]
            ai_ok = True
        if not raw_top_ok and prev_raw_parsed.get("ok") is True and isinstance(prev_raw_parsed.get("items"), list):
            raw_top_clusters = prev_raw_parsed["items"]
            raw_top_ok = True
            raw_top_model = existing_digests["raw_top"]["model"] or "preserved"

        # Backfill AI-inferred content_kind onto desk_ai_topic_profiles for multi-day / single-platform views
        kind_updates: list[tuple[str, int]] = []
        seen_ku: set[int] = set()
        for cl_group, group_ok, model_used in (
            (main_clusters, main_ok, main_model),
            (ai_clusters, ai_ok, ai_model),
            (raw_top_clusters, raw_top_ok, raw_top_model),
        ):
            if not group_ok or not model_used:
                continue
            for cl in cl_group:
                k_val = normalize_content_kind(cl.get("kind"), fallback="")
                if not k_val:
                    continue
                for m_tid in (cl["primary_id"], *cl["related_ids"]):
                    if m_tid not in seen_ku:
                        seen_ku.add(m_tid)
                        kind_updates.append((k_val, int(m_tid)))

        curated_model = (main_model or ai_model) if (main_ok and ai_ok) else ""
        raw_saved_model = raw_top_model if raw_top_ok else ""
        curated_payload = {
            "v": DIGEST_VERSION,
            "main_ok": main_ok,
            "ai_ok": ai_ok,
            "main": main_clusters,
            "ai": ai_clusters,
        }
        raw_top_payload = {"v": DIGEST_VERSION, "ok": raw_top_ok, "items": raw_top_clusters}
        created_ts = time.time()
        retention_cutoff = snap_id - 30 * 86400
        with desk.write() as db:
            if kind_updates:
                db.executemany(
                    "UPDATE desk_ai_topic_profiles SET content_kind = ? WHERE topic_id = ?",
                    kind_updates,
                )
            db.executemany("""
                INSERT INTO desk_ai_window_digests(snapshot_id, mode, clusters_json, model, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_id, mode) DO UPDATE SET
                    clusters_json = excluded.clusters_json,
                    model = excluded.model,
                    created_at = excluded.created_at
            """, [
                (snap_id, "curated", json.dumps(curated_payload, ensure_ascii=False), curated_model, created_ts),
                (snap_id, "raw_top", json.dumps(raw_top_payload, ensure_ascii=False), raw_saved_model, created_ts),
            ])
            db.execute("DELETE FROM desk_ai_window_digests WHERE snapshot_id < ?", (retention_cutoff,))

        return {
            "snapshot_id": snap_id,
            "triaged": 0,
            "profiled": profiled_count,
            "curated_clusters": len(main_clusters),
            "ai_clusters": len(ai_clusters),
            "raw_top_clusters": len(raw_top_clusters),
        }
    finally:
        _PIPELINE_LOCK.release()


def _hydrate_topic_card(
    raw_topic: dict,
    prof: dict | None,
    dynamic_tag: str,
    cluster_kind: str = "",
) -> dict[str, Any]:
    """Assemble a standalone topic card combining original spotlight Grok angles + verified AI news background & content_kind."""
    tag = normalize_dynamic_tag(dynamic_tag, fallback="热点速览")
    one_liner = ""
    what_happened = ""
    public_focus = ""
    sources: list[dict] = []
    source_status = "headline_only"
    prof_kind = ""

    if prof is not None:
        source_status = prof.get("source_status") or "headline_only"
        one_liner = clean_env_labels(prof.get("one_liner") or "")
        what_happened = clean_env_labels(prof.get("what_happened") or "")
        public_focus = clean_env_labels(prof.get("public_focus") or "")
        prof_kind = normalize_content_kind(prof.get("content_kind"), fallback="")
        try:
            sources = json.loads(prof.get("sources_json") or "[]")
        except Exception:
            sources = []

    resolved_kind = (
        normalize_content_kind(cluster_kind, fallback="")
        or prof_kind
        or _fallback_kind_from_raw(raw_topic)
    )

    best_native = raw_topic.get("best_native_summary") or ""
    if not one_liner:
        one_liner = _build_first_sentence(best_native, 44)
    if not what_happened:
        what_happened = (
            best_native[:240]
            if best_native
            else "该词条刚上榜暂未附带详讯，后台将在整点自动补充核实报道，也可点击下方原榜链接查看实时动态。"
        )
    if not sources and raw_topic.get("native_snippets"):
        s0 = raw_topic["native_snippets"][0]
        sources = [{"media": s0["media"][:28], "title": s0["title"][:80], "url": s0["url"]}]

    return {
        "topic_id": raw_topic["topic_id"],
        "title": raw_topic["title"],
        "content_kind": resolved_kind,
        "topic_kind": resolved_kind,
        "directions": list(raw_topic.get("directions") or []),
        "grok_directions": list(raw_topic.get("grok_directions") or []),
        "dynamic_tag": tag,
        "theme_key": tag,
        "theme_label": tag,
        "heat_score": raw_topic["heat_score"],
        "in_board": raw_topic["in_board"],
        "last_seen_at": raw_topic["last_seen_at"],
        "best_rank": raw_topic.get("best_rank", 99),
        "rising": list(raw_topic.get("rising") or []),
        "signals": list(raw_topic.get("signals") or []),
        "platform_headlines": list(raw_topic.get("platform_headlines") or []),
        "one_liner": one_liner,
        "what_happened": what_happened,
        "public_focus": public_focus,
        "sources": sources,
        "source_status": source_status,
        "grok_angles": [dict(a) for a in (raw_topic.get("grok_angles") or [])],
        "mini_series": [],
        "sparkline": [],
        "related_items": [],
    }


def _extract_digest_clusters(raw_json: str | None, track_filter: BriefingTrack, mode: BriefingMode) -> list[dict]:
    try:
        parsed = json.loads(raw_json or "[]")
    except Exception:
        return []
    if isinstance(parsed, dict):
        if mode == "curated":
            if track_filter == "ai":
                return parsed.get("ai") or []
            if track_filter == "all":
                return [*(parsed.get("main") or []), *(parsed.get("ai") or [])]
            return parsed.get("main") or []
        return parsed.get("items") or []
    return parsed if isinstance(parsed, list) else []


def _attach_mini_trends_sql(
    archive: HotspotArchive,
    items: list[dict[str, Any]],
    effective_snap: int,
    hours: int,
    platform_filter: str | None = None,
) -> dict[str, Any]:
    """Attach compact per-platform rank trajectories & 1-line sparklines to every primary & related card in 1 SQL query."""
    if hours <= 48:
        step_sec = HOUR
    elif hours <= 72:
        step_sec = 3 * HOUR
    else:
        step_sec = 6 * HOUR
    start_snap = effective_snap - (hours - 1) * HOUR
    slot_count = max(2, int((effective_snap - start_snap) // step_sec) + 1)

    trend_meta = {
        "start_snap": start_snap,
        "end_snap": effective_snap,
        "start_at": iso(start_snap),
        "end_at": iso(effective_snap),
        "step_sec": step_sec,
        "slots": slot_count,
    }
    if not items:
        return trend_meta

    cards_by_tid: dict[int, list[dict[str, Any]]] = {}
    for it in items:
        cards_by_tid.setdefault(int(it["topic_id"]), []).append(it)
        for rel in it.get("related_items") or []:
            cards_by_tid.setdefault(int(rel["topic_id"]), []).append(rel)

    tid_json = json.dumps(sorted(cards_by_tid.keys()))
    with archive.connect() as db:
        rows = db.execute("""
            SELECT e.topic_id, e.snapshot_id, e.platform, e.rank, s.label
            FROM hourly_entries e
            JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
            WHERE e.topic_id IN (SELECT value FROM json_each(?))
              AND e.snapshot_id BETWEEN ? AND ?
              AND s.status = 'fresh'
              AND (? IS NULL OR e.platform = ?)
            ORDER BY e.snapshot_id ASC, e.rank ASC
        """, (tid_json, start_snap, effective_snap, platform_filter, platform_filter)).fetchall()

    # per_tid_plat[tid][plat] = {"label": lbl, "slots": {slot_idx: (best_rank, snap_ts)}}
    per_tid_plat: dict[int, dict[str, dict[str, Any]]] = {}
    per_tid_best_slot: dict[int, dict[int, int]] = {}

    for r in rows:
        tid = int(r["topic_id"])
        snap = int(r["snapshot_id"])
        plat = str(r["platform"])
        rnk = min(30, max(1, int(r["rank"])))
        lbl = str(r["label"] or plat)
        slot = min(slot_count - 1, max(0, int((snap - start_snap) // step_sec)))

        p_entry = per_tid_plat.setdefault(tid, {}).setdefault(plat, {"label": lbl, "slots": {}})
        prev_pt = p_entry["slots"].get(slot)
        if prev_pt is None or rnk < prev_pt[0]:
            p_entry["slots"][slot] = (rnk, snap)

        b_slots = per_tid_best_slot.setdefault(tid, {})
        if slot not in b_slots or rnk < b_slots[slot]:
            b_slots[slot] = rnk

    for tid, card_list in cards_by_tid.items():
        plat_map = per_tid_plat.get(tid, {})
        series_list: list[dict[str, Any]] = []
        for plat, pdata in plat_map.items():
            pts = [[sl, val[0], val[1]] for sl, val in sorted(pdata["slots"].items())]
            if not pts:
                continue
            best_r = min(pt[1] for pt in pts)
            series_list.append({
                "platform": plat,
                "label": pdata["label"],
                "best_rank": best_r,
                "points": pts,
            })
        series_list.sort(key=lambda s: (s["best_rank"], -len(s["points"]), s["platform"]))
        series_list = series_list[:5]
        spark = [[sl, rnk] for sl, rnk in sorted(per_tid_best_slot.get(tid, {}).items())]

        for c_obj in card_list:
            c_obj["mini_series"] = series_list
            c_obj["sparkline"] = spark

    return trend_meta


def _is_digest_usable_for_track(parsed: Any, mode: BriefingMode, track_filter: BriefingTrack) -> bool:
    if not isinstance(parsed, dict) or parsed.get("v") != DIGEST_VERSION:
        return False
    if mode == "raw_top":
        return bool(parsed.get("ok", True))
    if track_filter == "ai":
        return bool(parsed.get("ai_ok", True))
    if track_filter == "all":
        return bool(parsed.get("main_ok", True)) and bool(parsed.get("ai_ok", True))
    return bool(parsed.get("main_ok", True))


def _diversify_cards_by_tag(
    cards: list[dict[str, Any]],
    *,
    curated_mode: bool,
    max_consecutive: int = 1,
    min_score_ratio: float = 0.55,
    top_n: int = 16,
) -> list[dict[str, Any]]:
    """Prevent 3-5 identical-theme hotspots from clumping together in top midday-huddle ranks."""
    if len(cards) <= 2:
        return list(cards)
    remaining = list(cards)
    result: list[dict[str, Any]] = []
    while remaining:
        pick_idx = 0
        head = remaining[0]
        head_tag = head.get("dynamic_tag") or ""
        if (
            len(result) >= max_consecutive
            and len(result) < top_n
            and head_tag
            and all((r.get("dynamic_tag") or "") == head_tag for r in result[-max_consecutive:])
        ):
            head_has_ang = bool(head.get("grok_angles"))
            min_allowed = float(head.get("event_score") or 0.0) * min_score_ratio
            for idx in range(1, len(remaining)):
                cand = remaining[idx]
                if (cand.get("dynamic_tag") or "") == head_tag:
                    continue
                if curated_mode and bool(cand.get("grok_angles")) != head_has_ang:
                    continue
                if float(cand.get("event_score") or 0.0) >= min_allowed:
                    pick_idx = idx
                    break
        result.append(remaining.pop(pick_idx))
    return result


def load_window_briefing_sql_only(
    desk: EditorialDesk,
    *,
    snapshot_id: int | None = None,
    hours: int = 24,
    mode: BriefingMode = "curated",
    track_filter: BriefingTrack = "main",
    platform_filter: str | None = None,
    viewer_org: str = "总部",
) -> dict[str, Any]:
    """100% pure SQLite read endpoint: preserves original Grok/spotlight tracks & angles + overlays AI clustering, event/evergreen kind, news context, event sorting & mini trends."""
    ensure_hotspot_briefing_schema(desk)
    archive = desk.archive
    hours = max(1, min(int(hours or 24), 168))
    org_key = (viewer_org or "").strip() or "总部"

    with archive.connect() as db:
        latest_row = db.execute(
            "SELECT id, completed_at FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not latest_row:
            return {
                "snapshot_id": None,
                "effective_snapshot_id": None,
                "scheduled_at": None,
                "captured_at": None,
                "hours": hours,
                "mode": mode,
                "track": track_filter,
                "kind_counts": {"event": 0, "evergreen": 0},
                "reviewed_counts": {"event": 0, "evergreen": 0},
                "trend_meta": None,
                "themes": [],
                "items": [],
                "total_clusters": 0,
                "related_folded_count": 0,
            }
        latest_snap = int(latest_row["id"])

        if snapshot_id is None:
            requested_snap = latest_snap
            snap_row = latest_row
        else:
            snap_row = db.execute(
                "SELECT id, completed_at FROM hourly_runs WHERE id = ? AND completed_at IS NOT NULL",
                (int(snapshot_id),),
            ).fetchone()
            if not snap_row:
                raise HTTPException(404, "未找到对应小时快照")
            requested_snap = int(snap_row["id"])

        effective_snap = requested_snap
        effective_captured_at = snap_row["completed_at"]
        exact_row = db.execute(
            "SELECT clusters_json FROM desk_ai_window_digests WHERE snapshot_id = ? AND mode = ?",
            (requested_snap, mode),
        ).fetchone()
        has_valid_digest = False
        if exact_row:
            try:
                p_chk = json.loads(exact_row["clusters_json"] or "{}")
                has_valid_digest = _is_digest_usable_for_track(p_chk, mode, track_filter)
            except Exception:
                has_valid_digest = False

        if not has_valid_digest and requested_snap == latest_snap:
            prev_rows = db.execute("""
                SELECT d.snapshot_id, d.clusters_json, r.completed_at
                FROM desk_ai_window_digests d
                JOIN hourly_runs r ON r.id = d.snapshot_id AND r.completed_at IS NOT NULL
                WHERE d.mode = ? AND d.snapshot_id >= ? AND d.snapshot_id < ?
                ORDER BY d.snapshot_id DESC LIMIT 3
            """, (mode, latest_snap - 2 * HOUR, latest_snap)).fetchall()
            for pr in prev_rows:
                try:
                    p_prev = json.loads(pr["clusters_json"] or "{}")
                    if not _is_digest_usable_for_track(p_prev, mode, track_filter):
                        continue
                except Exception:
                    continue
                effective_snap = int(pr["snapshot_id"])
                effective_captured_at = pr["completed_at"]
                break

    if mode == "curated":
        raw_topics_map = _collect_spotlight_window_topics(
            archive, effective_snap, hours=hours, track_filter=track_filter, platform_filter=platform_filter
        )
    else:
        raw_topics_map = _collect_raw_window_topics(
            archive, effective_snap, hours=hours, platform_filter=platform_filter
        )

    if not raw_topics_map:
        return {
            "snapshot_id": requested_snap,
            "effective_snapshot_id": effective_snap,
            "scheduled_at": iso(effective_snap),
            "captured_at": iso(effective_captured_at),
            "hours": hours,
            "mode": mode,
            "track": track_filter,
            "kind_counts": {"event": 0, "evergreen": 0},
            "reviewed_counts": {"event": 0, "evergreen": 0},
            "trend_meta": None,
            "themes": [],
            "items": [],
            "total_clusters": 0,
            "related_folded_count": 0,
        }

    period_start = effective_snap - (hours - 1) * HOUR
    lookback_7d = effective_snap - 7 * 86400
    review_cutoff = time.time() - 14 * 86400
    with archive.connect() as db:
        tid_json = json.dumps(sorted(raw_topics_map.keys()))
        profiles_by_tid = {
            int(r["topic_id"]): dict(r)
            for r in db.execute(
                "SELECT * FROM desk_ai_topic_profiles WHERE topic_id IN (SELECT value FROM json_each(?))",
                (tid_json,),
            ).fetchall()
        }
        first_seen_by_tid = {
            int(r["topic_id"]): int(r["first_snap"])
            for r in db.execute("""
                SELECT topic_id, MIN(snapshot_id) AS first_snap
                FROM hourly_entries
                WHERE topic_id IN (SELECT value FROM json_each(?))
                  AND snapshot_id BETWEEN ? AND ?
                GROUP BY topic_id
            """, (tid_json, lookback_7d, effective_snap)).fetchall()
        }
        reviewed_tids = {
            int(r["topic_id"])
            for r in db.execute("""
                SELECT topic_id FROM desk_briefing_reviewed_topics
                WHERE org = ? AND reviewed_at >= ?
                  AND topic_id IN (SELECT value FROM json_each(?))
            """, (org_key, review_cutoff, tid_json)).fetchall()
        }
        if hours <= 24:
            digest_rows = db.execute(
                "SELECT clusters_json FROM desk_ai_window_digests WHERE snapshot_id = ? AND mode = ?",
                (effective_snap, mode),
            ).fetchall()
        else:
            digest_rows = db.execute("""
                SELECT clusters_json FROM desk_ai_window_digests
                WHERE mode = ? AND snapshot_id BETWEEN ? AND ?
                ORDER BY snapshot_id DESC
            """, (mode, period_start, effective_snap)).fetchall()

    ordered_ids = [
        tid
        for tid, _ in sorted(
            raw_topics_map.items(),
            key=lambda kv: (
                -bool(kv[1].get("grok_angles")) if mode == "curated" else 0,
                -float(kv[1]["heat_score"]),
                -int(kv[1]["in_board"]),
                int(kv[1].get("best_rank", 99)),
                kv[0],
            ),
        )
    ]
    if mode == "curated" and hours <= 24 and not platform_filter:
        ordered_ids = ordered_ids[:MAX_STAGE2_POOL]
    active_tids: set[int] = set(ordered_ids)

    assigned: set[int] = set()
    projected_groups: list[tuple[list[int], str, str]] = []
    for d_row in digest_rows:
        stored_clusters = _extract_digest_clusters(d_row["clusters_json"], track_filter, mode)
        for cl in stored_clusters:
            if not isinstance(cl, dict):
                continue
            p_val = cl.get("primary_id") if "primary_id" in cl else cl.get("p")
            r_vals = (cl.get("related_ids") if "related_ids" in cl else cl.get("r")) or []
            members_raw = [p_val, *r_vals]
            active_members: list[int] = []
            for m_id in members_raw:
                try:
                    tid_val = int(m_id)
                except (TypeError, ValueError):
                    continue
                if tid_val in active_tids and tid_val not in assigned:
                    assigned.add(tid_val)
                    active_members.append(tid_val)
            if active_members:
                raw_t = cl.get("tag") if "tag" in cl else cl.get("t")
                tag = normalize_dynamic_tag(raw_t, fallback="热点速览")
                raw_k = cl.get("kind") if "kind" in cl else cl.get("k")
                c_kind = normalize_content_kind(raw_k, fallback="")
                projected_groups.append((active_members, tag, c_kind))

    residual_tids = [tid for tid in ordered_ids if tid not in assigned]
    for tid in residual_tids:
        prof = profiles_by_tid.get(tid)
        fallback_tag = normalize_dynamic_tag(prof.get("suggested_tag") if prof else "", fallback="热点速览")
        fallback_k = normalize_content_kind(prof.get("content_kind") if prof else "", fallback="")
        projected_groups.append(([tid], fallback_tag, fallback_k))

    items_out: list[dict[str, Any]] = []
    related_folded_count = 0

    for member_ids, cluster_tag, cluster_kind in projected_groups:
        if platform_filter:
            ordered_members = sorted(
                member_ids,
                key=lambda t: (
                    -int(raw_topics_map[t]["in_board"]),
                    int(raw_topics_map[t].get("best_rank", 99)),
                    -float(raw_topics_map[t]["heat_score"]),
                    t,
                ),
            )
        else:
            max_h = max(float(raw_topics_map[t]["heat_score"]) for t in member_ids)
            first_m = member_ids[0]
            first_has_ang = bool(raw_topics_map[first_m].get("grok_angles"))
            any_has_ang = any(bool(raw_topics_map[t].get("grok_angles")) for t in member_ids)
            if float(raw_topics_map[first_m]["heat_score"]) >= max_h * 0.75 and (first_has_ang or not any_has_ang):
                ordered_members = [
                    first_m,
                    *sorted([t for t in member_ids if t != first_m], key=lambda t: (-float(raw_topics_map[t]["heat_score"]), t)),
                ]
            else:
                ordered_members = sorted(
                    member_ids,
                    key=lambda t: (-bool(raw_topics_map[t].get("grok_angles")), -float(raw_topics_map[t]["heat_score"]), t),
                )

        primary_tid = ordered_members[0]
        primary_card = _hydrate_topic_card(
            raw_topics_map[primary_tid], profiles_by_tid.get(primary_tid), cluster_tag, cluster_kind
        )
        related_cards = [
            _hydrate_topic_card(
                raw_topics_map[rtid], profiles_by_tid.get(rtid), cluster_tag, primary_card["content_kind"]
            )
            for rtid in ordered_members[1:]
        ]

        if primary_card["source_status"] not in ("web_verified", "native_summary"):
            donor = next(
                (rc for rc in related_cards if rc["source_status"] in ("web_verified", "native_summary")),
                None,
            )
            if donor is not None:
                primary_card["one_liner"] = donor["one_liner"]
                primary_card["what_happened"] = donor["what_happened"]
                if not primary_card["public_focus"] and donor["public_focus"]:
                    primary_card["public_focus"] = donor["public_focus"]
                if donor["sources"]:
                    primary_card["sources"] = donor["sources"]
                primary_card["source_status"] = donor["source_status"]

        combined_angles = list(primary_card["grok_angles"])
        seen_run_idx = {(str(a.get("run_id")), int(a.get("result_index", 0))) for a in combined_angles}
        seen_angle_txt = {re.sub(r"\s+", "", str(a.get("angle") or "")) for a in combined_angles}
        for rc in related_cards:
            for d in rc["directions"]:
                if d not in primary_card["directions"]:
                    primary_card["directions"].append(d)
            for gd in rc["grok_directions"]:
                if gd not in primary_card["grok_directions"]:
                    primary_card["grok_directions"].append(gd)
            for ang in rc["grok_angles"]:
                ak = (str(ang.get("run_id")), int(ang.get("result_index", 0)))
                norm_txt = re.sub(r"\s+", "", str(ang.get("angle") or ""))
                if ak not in seen_run_idx and norm_txt not in seen_angle_txt:
                    seen_run_idx.add(ak)
                    seen_angle_txt.add(norm_txt)
                    ang_copy = dict(ang)
                    if rc["title"] != primary_card["title"]:
                        ang_copy["from_related_title"] = rc["title"]
                    combined_angles.append(ang_copy)
        primary_card["grok_angles"] = combined_angles

        # Count true distinct platforms BEFORE truncating headlines to 8, and keep >=1 representative per platform!
        all_cluster_cards = [primary_card, *related_cards]
        distinct_plats: set[str] = set()
        all_raw_headlines: list[dict[str, Any]] = []
        for c_member in all_cluster_cards:
            for sig in c_member.get("signals") or []:
                if sig.get("platform"):
                    distinct_plats.add(str(sig["platform"]))
            for h in c_member.get("platform_headlines") or []:
                if h.get("platform"):
                    distinct_plats.add(str(h["platform"]))
                    all_raw_headlines.append(h)

        best_per_plat: dict[str, dict[str, Any]] = {}
        for h in all_raw_headlines:
            pl = str(h["platform"])
            prev_h = best_per_plat.get(pl)
            if prev_h is None or int(h.get("rank", 99)) < int(prev_h.get("rank", 99)):
                best_per_plat[pl] = h

        combined_headlines: list[dict[str, Any]] = []
        seen_ph: set[tuple[str, str]] = set()
        for h in sorted(best_per_plat.values(), key=lambda x: (int(x.get("rank", 99)), str(x.get("platform", "")))):
            key = (str(h["platform"]), str(h["title"]))
            if key not in seen_ph and len(combined_headlines) < 8:
                seen_ph.add(key)
                combined_headlines.append(h)
        for h in all_raw_headlines:
            if len(combined_headlines) >= 8:
                break
            key = (str(h["platform"]), str(h["title"]))
            if key not in seen_ph:
                seen_ph.add(key)
                combined_headlines.append(h)

        platform_count = max(1, len(distinct_plats))
        member_first_snaps = [first_seen_by_tid.get(int(m), effective_snap) for m in ordered_members]
        earliest_snap = min(member_first_snaps) if member_first_snaps else effective_snap
        newest_member_snap = max(member_first_snaps) if member_first_snaps else effective_snap
        event_age_hours = round(max(0.0, (effective_snap - earliest_snap) / HOUR), 1)
        cluster_in_board = bool(primary_card["in_board"] or any(rc["in_board"] for rc in related_cards))
        cluster_rising = bool(primary_card["rising"] or any(rc["rising"] for rc in related_cards))

        is_carryover = bool(
            hours <= 24
            and primary_card["content_kind"] == "event"
            and (effective_snap - earliest_snap) >= CARRYOVER_AGE_HOURS * HOUR
        )
        has_fresh_followup = bool(
            is_carryover
            and len(ordered_members) > 1
            and (effective_snap - newest_member_snap) <= 6 * HOUR
            and cluster_in_board
        )
        carryover_status = "updated" if has_fresh_followup else ("carryover" if is_carryover else "fresh")

        peak_heat = max([float(primary_card["heat_score"]), *(float(rc["heat_score"]) for rc in related_cards)])
        rel_heats = sorted((float(rc["heat_score"]) for rc in related_cards), reverse=True)[:3]
        fold_bonus = min(10.0, sum(rel_heats) * 0.22) + min(len(related_cards), 4) * 1.8
        plat_bonus = max(0, min(platform_count, 5) - 1) * 4.5
        board_bonus = (3.5 if cluster_in_board else 0.0) + (2.2 if cluster_rising else 0.0)

        angle_bonus = 0.0
        if mode == "curated":
            ang_cnt = len(primary_card["grok_angles"])
            dirs = set(primary_card["directions"]) | {str(a.get("direction") or "") for a in primary_card["grok_angles"]}
            dual_dir = ("healthy_living" in dirs or "health" in dirs) and ("health_insurance" in dirs or "insurance" in dirs)
            angle_bonus = (9.5 if ang_cnt >= 2 else (7.0 if ang_cnt == 1 else 0.0)) + (2.5 if dual_dir else 0.0)
            if primary_card["source_status"] in ("web_verified", "native_summary"):
                angle_bonus += 1.8

        raw_event_score = peak_heat + fold_bonus + plat_bonus + board_bonus + angle_bonus
        if carryover_status == "updated":
            event_score = round(raw_event_score * 0.65, 2)
        elif carryover_status == "carryover":
            event_score = round(raw_event_score * 0.40, 2)
        else:
            event_score = round(raw_event_score, 2)

        is_reviewed = any(int(m) in reviewed_tids for m in ordered_members)

        primary_card["platform_headlines"] = combined_headlines
        primary_card["related_items"] = related_cards
        primary_card["related_count"] = len(related_cards)
        primary_card["cluster_member_ids"] = [int(m) for m in ordered_members]
        primary_card["platform_count"] = platform_count
        primary_card["event_score"] = event_score
        primary_card["event_age_hours"] = event_age_hours
        primary_card["is_carryover"] = is_carryover
        primary_card["carryover_status"] = carryover_status
        primary_card["is_reviewed"] = is_reviewed
        for rc in related_cards:
            rc["is_reviewed"] = is_reviewed
            rc["platform_count"] = max(1, len({str(s.get("platform")) for s in (rc.get("signals") or []) if s.get("platform")}))

        related_folded_count += len(related_cards)
        items_out.append(primary_card)

    # Guarantee clean <=8 tags per content_kind even in multi-day (72h/168h) or unclustered fallback reads
    consolidate_excess_tags_deterministic(
        items_out, tag_field="dynamic_tag", kind_field="content_kind", max_tags=MAX_DYNAMIC_TAGS_PER_KIND
    )
    for card in items_out:
        tg = card["dynamic_tag"]
        card["theme_key"] = tg
        card["theme_label"] = tg
        for rc in card["related_items"]:
            rc["dynamic_tag"] = tg
            rc["theme_key"] = tg
            rc["theme_label"] = tg

    if platform_filter:
        # Objective single-platform rank ordering first, slice Top 30 for raw_top, then sink reviewed items to bottom
        items_out.sort(
            key=lambda c: (-int(c["in_board"]), int(c["best_rank"]), -float(c["event_score"]), int(c["topic_id"]))
        )
        if mode == "raw_top":
            items_out = items_out[:30]
        items_out.sort(
            key=lambda c: (
                int(bool(c["is_reviewed"])),
                -int(c["in_board"]),
                int(c["best_rank"]),
                -float(c["event_score"]),
                int(c["topic_id"]),
            )
        )
    else:
        # Objective event+hotspot composite ordering first, slice Top 30 for raw_top BEFORE sinking reviewed items
        items_out.sort(
            key=lambda c: (
                -bool(c["grok_angles"]) if mode == "curated" else 0,
                -float(c["event_score"]),
                -int(c["in_board"]),
                int(c["topic_id"]),
            )
        )
        if mode == "raw_top":
            items_out = items_out[:30]

        reordered: list[dict[str, Any]] = []
        for target_kind in ("event", "evergreen"):
            unreviewed = [c for c in items_out if c.get("content_kind") == target_kind and not c.get("is_reviewed")]
            reviewed = [c for c in items_out if c.get("content_kind") == target_kind and c.get("is_reviewed")]
            diversified_unrev = _diversify_cards_by_tag(
                unreviewed, curated_mode=(mode == "curated"), max_consecutive=1, min_score_ratio=0.55, top_n=16
            )
            reordered.extend(diversified_unrev)
            reordered.extend(reviewed)
        items_out = reordered

    related_folded_count = sum(len(c["related_items"]) for c in items_out)

    trend_meta = _attach_mini_trends_sql(
        archive, items_out, effective_snap=effective_snap, hours=hours, platform_filter=platform_filter
    )

    kind_counts = {"event": 0, "evergreen": 0}
    reviewed_counts = {"event": 0, "evergreen": 0}
    tag_stats: dict[str, dict[str, Any]] = {}
    for card in items_out:
        ck = "evergreen" if card.get("content_kind") == "evergreen" else "event"
        kind_counts[ck] += 1
        if card.get("is_reviewed"):
            reviewed_counts[ck] += 1
        tg = card["dynamic_tag"]
        st = tag_stats.setdefault(tg, {"theme_key": tg, "theme_label": tg, "clusters": 0, "related": 0, "total": 0})
        st["clusters"] += 1
        st["related"] += len(card["related_items"])
        st["total"] += 1 + len(card["related_items"])

    themes_summary = sorted(tag_stats.values(), key=lambda x: (-x["clusters"], -x["total"], x["theme_key"]))

    return {
        "snapshot_id": requested_snap,
        "effective_snapshot_id": effective_snap,
        "scheduled_at": iso(effective_snap),
        "captured_at": iso(effective_captured_at),
        "hours": hours,
        "mode": mode,
        "track": track_filter,
        "kind_counts": kind_counts,
        "reviewed_counts": reviewed_counts,
        "trend_meta": trend_meta,
        "themes": themes_summary,
        "items": items_out,
        "total_clusters": len(items_out),
        "related_folded_count": related_folded_count,
    }


class BriefingReviewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic_ids: list[int] = Field(min_length=1, max_length=64)
    reviewed: bool = True


def hotspot_briefing_router(desk: EditorialDesk, admin_dep) -> APIRouter:
    router = APIRouter(prefix="/hotspot-briefing", tags=["热点走势速览"])
    ensure_hotspot_briefing_schema(desk)

    @router.get("")
    def get_hotspot_briefing(
        snapshot_id: Annotated[int | None, Query(gt=0, le=253402300799)] = None,
        hours: Annotated[int, Query(ge=1, le=168)] = 24,
        mode: BriefingMode = "curated",
        track: BriefingTrack = "main",
        platform: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] = None,
        actor: dict = Depends(admin_dep),
    ):
        org_key = (str(actor.get("org") or "")).strip() or "总部"
        return load_window_briefing_sql_only(
            desk,
            snapshot_id=snapshot_id,
            hours=hours,
            mode=mode,
            track_filter=track,
            platform_filter=platform,
            viewer_org=org_key,
        )

    @router.put("/reviewed")
    def set_briefing_topics_reviewed(
        body: BriefingReviewUpdate,
        actor: dict = Depends(admin_dep),
    ):
        clean_ids: list[int] = []
        seen_ids: set[int] = set()
        for raw_id in body.topic_ids:
            tid = int(raw_id)
            if not (1 <= tid <= 9223372036854775807):
                raise HTTPException(422, "话题标识超出有效范围")
            if tid not in seen_ids:
                seen_ids.add(tid)
                clean_ids.append(tid)

        org_key = (str(actor.get("org") or "")).strip() or "总部"
        actor_id = int(actor.get("id") or 0)
        now_ts = time.time()
        expire_before = now_ts - 14 * 86400

        with desk.write() as db:
            db.execute("DELETE FROM desk_briefing_reviewed_topics WHERE reviewed_at < ?", (expire_before,))
            if body.reviewed:
                db.executemany("""
                    INSERT INTO desk_briefing_reviewed_topics(org, topic_id, reviewed_by, reviewed_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(org, topic_id) DO UPDATE SET
                        reviewed_by = excluded.reviewed_by,
                        reviewed_at = excluded.reviewed_at
                """, [(org_key, tid, actor_id, now_ts) for tid in clean_ids])
            else:
                tid_json = json.dumps(clean_ids)
                db.execute(
                    "DELETE FROM desk_briefing_reviewed_topics WHERE org = ? AND topic_id IN (SELECT value FROM json_each(?))",
                    (org_key, tid_json),
                )

        return {"ok": True, "org": org_key, "reviewed": body.reviewed, "topic_ids": clean_ids}

    return router
