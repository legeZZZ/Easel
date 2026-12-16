"""Pure-backend hourly AI hotspot pipeline: live news verification, dynamic open tagging, semantic event-chain clustering, and zero-latency SQL read API.

Design contracts:
1. ZERO hardcoded topic/category regexes, region tables, or mechanical per-category caps.
   Eligibility, open dynamic category tags, news context, and same-event clustering are 100% inferred by AI from verified facts.
2. ZERO page-level real-time LLM or web-search calls. All AI work runs in the hourly background pipeline;
   GET /api/v1/desk/hotspot-briefing performs pure fast SQLite reads (<20ms) for instant huddle switching.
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

from .agent_studio_research import clean_env_labels, sanitize_external_url, web_search_enabled, zhipu_web_search
from .archive import HOUR, HotspotArchive, PLATFORM_WEIGHTS, iso
from .desk import EditorialDesk
from .llm_client import ContentSafetyFilterError, LLMError, call_llm_json, llm_config

LOGGER = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
BriefingMode = Literal["curated", "raw_top"]
BriefingTrack = Literal["main", "all", "health", "insurance", "ai"]
VALID_TRACKS = ("health", "insurance", "ai")
RAW_TOP_EXEMPT_COUNT = 48
MAX_CURATED_24H_POOL = 140

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_ai_topic_profiles (
    topic_id INTEGER PRIMARY KEY,
    source_sig TEXT NOT NULL DEFAULT '',
    native_summary_len INTEGER NOT NULL DEFAULT 0,
    recheck_count INTEGER NOT NULL DEFAULT 0,
    curated_eligible INTEGER NOT NULL CHECK(curated_eligible IN (0, 1)) DEFAULT 0,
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
"""

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_INITIALIZED_PATHS: set[str] = set()
_PIPELINE_LOCK = threading.Lock()
_WEB_SEARCH_SEM = threading.Semaphore(1)

# Temporal-only freshness regexes (strictly objective date parsing to drop multi-year stale web archives)
_DATE_YMD_RE = re.compile(
    r"(?<!\d)(199\d|20[0-3]\d)\s*[-/.年]\s*(1[0-2]|0?[1-9])(?:\s*[-/.月]\s*(3[01]|[12]\d|0?[1-9]))?(?!\d)"
)
_YEAR_ONLY_RE = re.compile(r"(?<!\d)(199\d|20[0-2]\d)\s*年")
_URL_YEAR_RE = re.compile(
    r"/(?:t)?(199\d|20[0-2]\d)(?:[-/_]?(1[0-2]|0[1-9])(?:[-/_]?(3[01]|[12]\d|0[1-9]))?)?(?=[/_.-]|$)"
)

STAGE0_TRIAGE_PROMPT = """你是内容团队的热点初筛主编。请对以下新上榜热搜词条做第一道语义初筛，挑出「值得去查证新闻背景、有可能切入健康/医疗/饮食食安/消费避坑/公共安全/养老医保/职场身心/AI科技」的候选词条。

【筛选原则】：
1. `investigate = true`：任何直接或潜在关联以下方向的话题（宁可放进来查证事实后再精筛，不要漏掉真热点）：
   - 疾病症状、看病就医、体检早筛、急救避险、医美/手术风险、药品与器械；
   - 饮食营养、食品安全曝光、超市网红食品/饮品测评辟谣、消费品质量与新国标；
   - 医保新政、集采与原研药、医疗花费与商业保险、个人养老金、老年照护；
   - 极端天气（暴雪/寒潮/高温/地震）与户外/居家出行安全；
   - 职场作息、加班工时、睡眠心理、现代生活状态；
   - 人工智能（AI）、大模型、前沿科技应用突破。
2. `investigate = false`：100% 明确无任何上述专业切入价值的话题，例如：
   - 纯娱乐明星八卦绯闻、红毯造型、影视剧综艺宣发、演唱会抢票；
   - 纯体育赛事比分输赢、转会消息、纯电子竞技/游戏版本更新；
   - 纯国际外交军事冲突、宏观股市涨跌、纯民事财产争端；
   - 平台空洞固定营销口号（如“超日常美食教程速来get”“今日份穿搭分享”）。
3. 为每条词条给出一个直白贴切的 4~6 字动态话题标签 `tag`（如“影视文娱动态”“体育赛事焦点”“食品安全曝光”等）。

仅输出严格 JSON 对象（输入中的每个 `topic_id` 都必须返回）：
{
  "items": [
    {"topic_id": 101, "investigate": true, "tag": "4~6字贴切标签"}
  ]
}"""

STAGE1_PROFILE_PROMPT = """你是健康、生活避坑与医疗保障内容团队的「午会热点深度读解主编」。
请仔细阅读给定的【热榜标题组】、【原榜自带导语】与【联网检索近期报道】，先核实该热搜到底发生了什么真实事件，再完成准入判断、动态标签定性与背景提炼。

【第一铁律：事实核实与防脑补红线】：
1. 先核对【原榜自带导语】和【联网检索近期报道】是否确实在讲当前热搜标题所指的事件：
   - 若既有原榜导语又有匹配报道，或其中之一能说清事件来龙去脉，置 `"has_verified_fact": true`，且 **100% 仅依据材料中明确出现的事实** 撰写 `one_liner` 与 `what_happened`，**严禁编造材料未提及的时间、地点、人物细节或数据**！若报道仅描述某一局部地点或受访村落的情况（如“某受访村暂无伤亡”），必须保留范围定语，严禁泛化成全局结论！
   - 若原榜无导语，且联网检索结果为空、或是同名无关事物/往年旧事串台，必须诚实置 `"has_verified_fact": false`，绝不允许凭标题脑补编故事！
2. 严禁使用任何部署环境标签字眼，严禁官话套话。

【第二铁律：午会精选准入判断（`curated_eligible`）】：
读完真实新闻原委后，严格判断它是否值得放入团队 15 分钟午会的「今日可切入事件精选」：
- 置 `true`：事件具备真实、自然的【疾病预防 / 就医体检 / 饮食食安 / 消费辟谣避坑 / 极端天气与居家出行安全 / 医保集采与个人养老保障 / 职场作息与心理健康 / AI科技应用】讨论价值与干货增量空间。
- 置 `false`（宁缺毋滥，严禁强行拉郎配！）：
  1. **纯看热闹的生活乌龙趣闻、搞笑段子、萌宠日常、普通做菜教程**——例如“1米48妈妈带1米72女儿打针被认成小孩”（本质只是身高反差认错人的医院趣闻，不要硬扯身高焦虑！）、“一家人打雪仗场面失控”、“辣椒炒肉怎么炒才好吃”，哪怕字面沾了“打针/雪/肉”，只要没有严肃专业切入空间，一律置 `false`！
  2. 纯娱乐明星影视综艺、纯体育比分、纯民事争产诉讼、纯时政军事财经。

【第三铁律：开放式动态标签（`suggested_tag`）与赛道归属（`tracks`）】：
- `suggested_tag`：**不设死分类框**！根据该事件的**真实新闻本质**，用 **4~6 个汉字** 给出最准确直白的分类标签（例如：`体检与肿瘤早筛`、`医美手术警示`、`食品安全曝光`、`营养与消费辟谣`、`医药与集采动态`、`养老与税优政策`、`极端天气与避险`、`消费与出行安全`、`职场作息与心理`、`AI技术与应用`；若 `curated_eligible=false` 也如实标 `社会生活趣闻`、`文体娱乐动态` 等）。绝对禁止张冠李戴！
- `tracks`：从 `["health", "insurance", "ai"]` 中选择真正自然契合的赛道（可选 1~2 项；若 `curated_eligible=false` 则填 `[]`）：
  - `"health"`：疾病信号、就医诊疗、饮食食安、消费辟谣、天气与公共安全防护、作息心理；
  - `"insurance"`：医保报销、原研药/集采、看病医疗花费、商业医疗险/重疾/意外险、个人养老金与养老照护；
  - `"ai"`：人工智能、大模型、智能体与前沿科技。

【第四铁律：多视角切入示范（`multi_angles`）】：
给出 3 个不同定位视角的切入示范（结合该事件最自然的 3 个不同受众/人设切入面，动态命名 `role`，如 `健康避坑科普` / `就医实操指南` / `医疗花费与保障`；纯科技题可为 `大众AI科普` / `工作生活实测` / `身心效率延伸`）。
- `title`：14~22 字小红书高点击大白话标题，首屏留悬念不泄底，严禁出现“普通人先自查这3件事”“从XX视角看”等万金油套话！
- `rationale`：一句话（24~48 字）点明谁刷到会停 + 滑完能带走什么具体二阶干货。

仅输出严格 JSON 对象：
{
  "has_verified_fact": true,
  "curated_eligible": true,
  "tracks": ["health"],
  "suggested_tag": "4~6字精准动态标签",
  "one_liner": "18~38字一句话核心事实速览（直说发生了什么事）",
  "what_happened": "65~150字新闻前因后果：2~3句话讲清起因、核心事实/数字或官方专家结论",
  "public_focus": "35~85字大众讨论与情绪槽点：网友在评论区最关心、最担忧或吵得最凶的点",
  "multi_angles": [
    {"role": "具体切入角色1", "title": "14~22字小红书大白话标题", "rationale": "谁会停 + 交付什么具体可收藏增量"},
    {"role": "具体切入角色2", "title": "14~22字小红书大白话标题", "rationale": "谁会停 + 交付什么具体可收藏增量"},
    {"role": "具体切入角色3", "title": "14~22字小红书大白话标题", "rationale": "谁会停 + 交付什么具体可收藏增量"}
  ]
}"""

STAGE2_CLUSTER_PROMPT = """你是内容团队的总编，正在为每天 15 分钟的午会整理当前 24 小时热点清单。
输入是一批已经核实过真实新闻背景的热点（每条含 `id`、`title`、`heat`、`fact` 一句话事实）。
请你站在全局视角一次性完成【同一事件链彻底归并】与【开放式动态标签收敛对齐】。

【一、同一事件链 / 同一具体问题归并规则（核心！）】：
1. **必须彻底归并入同一簇（`primary_id` + `related_ids`）的情况**：
   - **同一场新闻事件链的所有报道角度、衍生讨论与后续进展必须收进同一个簇，不要拆成多个碎簇**：
     * 例如“濒死病猪宰销被曝光”+“病猪肉检验员是同一个名字”同属一场问题猪肉食安事件；
     * 同一场地震的震情伤亡、救援进展、安置板房调拨、雪夜破冰保通等词条，必须全部归入同一个地震事件簇；
     * 同一项民航充电宝新规的官方回应、旧产品过渡期、新国标涨价至400元、行业破局讨论，必须全部归入同一个充电宝新规事件簇；
     * 同一轮全国寒潮暴雪引发的多地暴雪预警、积雪破极值、高速管制、融雪除冰等衍生热搜，聚成 1~2 个寒潮暴雪事件簇，避免十几条下雪刷屏；
   - **完全相同的具体问题换了种问法**：例如“男子肝功能正常却查出肝癌晚期”与“男子肝功能检查正常却查出肝癌晚期”与“肝功能正常仍可能患肝癌”；“穿羽绒服两层比穿多层更暖”与“羽绒服里穿得越多越暖和吗”。
   - 归并时：选信息最核心、热度最高的 1 条作为 `primary_id`，其余同事件衍生词条 ID 全部放入 `related_ids`。
2. **绝对禁止合并（必须各自独立成簇，`related_ids: []`）的情况**：
   - **只要是两件独立的事情或两个不同的具体问题，哪怕它们同属一个大行业/大领域，也绝对不能合并！**
   - 例如：《山姆“抗炎三件套”是智商税吗》、《看似在控糖实则巨升糖的食物》、《今年的车厘子品质下滑》虽然都和饮食消费有关，但它们是 **3 件完全独立的事**，必须各自独立成簇！同理，《脂肪肝发展到肝癌只有4步》与《男子肝功能正常却查出肝癌晚期》讲的是两个不同的医学知识点，也应各自独立成簇！

【二、开放式动态标签归纳与措辞收敛（`tag`）】：
1. 为每个事件簇赋予最贴合其真实事件本质的 **4~6 字动态分类标签**（不锁死固定枚举，随当天热点自然生成）。
2. **全窗口近义标签必须严格收敛对齐**：把整个列表里领域/性质相近的独立事件簇统一成同一个干净的标签名，使全表最终严格收敛在 **6~10 个** 清晰的动态标签类别以内（方便页面顶部生成整洁的标签筛选胶囊，严禁留下单条孤立的近义碎标签！）。
3. **标签准确性自检**：每个簇的 `tag` 必须 100% 符合该簇的真实新闻内容，严禁张冠李戴（如讲免疫系统报警/肝癌早筛/肠胃镜陪诊应归入健康医疗/疾病早筛类标签，绝不能标成天气或职场；讲断骨增高致残归入健康医疗/医美避坑类，绝不能标成职场心理）。

【三、完整性要求】：
- 输入中的每一个 `id` 都必须且只能出现在某一个簇的主 ID（`p`）或关联列表（`r`）中，不重不漏。

仅输出严格紧凑的 JSON 对象（使用短键名 `p`=主词条ID、`r`=同事件折叠关联ID数组、`t`=4~6字收敛动态标签；不要复述标题和背景，不要任何解释文字）：
{
  "clusters": [
    {"p": 101, "r": [201, 305], "t": "4~6字收敛动态标签"},
    {"p": 102, "r": [], "t": "4~6字收敛动态标签"}
  ]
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
        if db_key != ":memory:":
            _SCHEMA_INITIALIZED_PATHS.add(db_key)


def normalize_dynamic_tag(raw_tag: str | None, *, fallback: str = "综合热议") -> str:
    cleaned = clean_env_labels(str(raw_tag or "").strip())
    cleaned = re.sub(r"[#＃【】\[\]\"'“”‘’《》()（）\r\n\t]+", "", cleaned).strip()
    cleaned = re.sub(r"\s+", "", cleaned)
    if len(cleaned) < 2:
        return fallback
    return cleaned[:10]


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
    """Return (has_stale_date, has_explicit_fresh_date) using purely objective calendar dates."""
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
    """Drop multi-year stale archives using purely objective temporal metadata; semantic relevance is judged by AI."""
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
                content[:120],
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


def _headline_only_angles(title: str) -> list[dict[str, str]]:
    clean_t = clean_env_labels(re.sub(r"[？?！!。]+$", "", (title or "").strip()))[:18] or "当期热搜"
    return [
        {
            "role": "日常避坑视角",
            "title": f"刷到「{clean_t}」先别跟风，看清事实再行动",
            "rationale": "面向刷到热搜好奇真相的读者，待官方详情披露后拆解核心避坑点",
        },
        {
            "role": "实操应对视角",
            "title": f"围绕「{clean_t}」普通家庭最该留意的实操细节",
            "rationale": "面向需要具体行动指南的读者，把新闻讨论转化为可收藏的核对清单",
        },
    ]


def _parse_valid_tracks(raw_json: str | None) -> list[str]:
    try:
        parsed = json.loads(raw_json or "[]")
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    return list(dict.fromkeys(t for t in parsed if t in VALID_TRACKS))


def _make_source_sig(title: str, native_summary: str) -> str:
    raw = f"{(title or '').strip()[:60]}||{(native_summary or '').strip()[:160]}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def reconcile_cluster_partition(
    raw_clusters: list[dict],
    universe_ids: list[int],
    heat_by_tid: dict[int, float],
    verified_by_tid: dict[int, bool],
    fallback_tag_by_tid: dict[int, str],
) -> list[dict[str, Any]]:
    """Enforce Exact Mathematical Partition over universe_ids (zero hallucinated IDs, zero duplicates, zero dropped IDs)."""
    universe_set = set(universe_ids)
    seen: set[int] = set()
    cleaned_clusters: list[dict[str, Any]] = []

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

        # Elect best primary: prefer verified background + highest heat_score (keeps original primary if close to top heat)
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
        tag = normalize_dynamic_tag(raw_tag_val, fallback=fallback_tag_by_tid.get(primary_id, "综合热议"))
        cleaned_clusters.append({
            "primary_id": primary_id,
            "related_ids": related_ids,
            "tag": tag,
        })

    # Zero-Drop Guarantee: append any omitted universe IDs as standalone clusters sorted by heat
    missing = sorted(universe_set - seen, key=lambda t: (-heat_by_tid.get(t, 0.0), t))
    for tid in missing:
        cleaned_clusters.append({
            "primary_id": tid,
            "related_ids": [],
            "tag": normalize_dynamic_tag(fallback_tag_by_tid.get(tid), fallback="综合热议"),
        })

    cleaned_clusters.sort(
        key=lambda c: (
            -max([heat_by_tid.get(c["primary_id"], 0.0), *(heat_by_tid.get(r, 0.0) for r in c["related_ids"])]),
            c["primary_id"],
        )
    )
    return cleaned_clusters


def _collect_raw_window_topics(
    archive: HotspotArchive,
    target_snap: int,
    hours: int,
    platform_filter: str | None = None,
) -> dict[int, dict[str, Any]]:
    """Read raw hourly_entries in [period_start, target_snap] and compute objective platform ranks & heat scores."""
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
        for tr in VALID_TRACKS:
            for tid, grp in archive._topic_inference_groups(db, in_window_tids, target_snap, tr, limit=60).items():
                grok_angles_by_tid.setdefault(int(tid), []).extend(grp)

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
            "heat_score": heat,
            "in_board": in_board,
            "last_seen": last_seen,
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


def _call_triage_with_bisect(chunk: list[dict]) -> tuple[list[dict], str]:
    """Batch AI triage with binary isolation on Zhipu 1301 ContentSafetyFilterError."""
    payload = {
        "topics": [
            {
                "topic_id": c["topic_id"],
                "title": c["title"],
                "excerpt": c["best_native_summary"][:90],
            }
            for c in chunk
        ]
    }
    try:
        parsed, used_model = call_llm_json(
            STAGE0_TRIAGE_PROMPT,
            payload,
            max_tokens=2200,
            timeout=25,
            thinking=False,
            reasoning_effort="minimal",
            required_keys=("items",),
            purpose="hotspot_briefing_triage",
        )
        items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
        return items, used_model
    except ContentSafetyFilterError:
        if len(chunk) <= 1:
            only = chunk[0]
            return [{
                "topic_id": only["topic_id"],
                "investigate": False,
                "tag": "综合资讯",
                "_safety_filtered": True,
            }], "safety-filter"
        mid = len(chunk) // 2
        left_items, m1 = _call_triage_with_bisect(chunk[:mid])
        right_items, m2 = _call_triage_with_bisect(chunk[mid:])
        return left_items + right_items, (m1 if m1 != "safety-filter" else m2)


def _validate_stage1_profile(parsed: dict) -> None:
    if not isinstance(parsed.get("has_verified_fact"), bool):
        raise LLMError("has_verified_fact must be boolean")
    if not isinstance(parsed.get("curated_eligible"), bool):
        raise LLMError("curated_eligible must be boolean")
    tag = str(parsed.get("suggested_tag") or "").strip()
    if len(tag) < 2:
        raise LLMError("suggested_tag missing")
    if parsed.get("has_verified_fact"):
        if len(str(parsed.get("one_liner") or "").strip()) < 8:
            raise LLMError("one_liner too short")
        if len(str(parsed.get("what_happened") or "").strip()) < 15:
            raise LLMError("what_happened too short")


def _build_single_topic_profile_lockfree(topic: dict, *, prev_row: dict | None, now_ts: float) -> dict[str, Any]:
    """Run serialized web_search (if native summary is short) + Stage-1 AI profile inference completely outside SQLite locks."""
    tid = int(topic["topic_id"])
    headlines = [h["title"] for h in topic["platform_headlines"] if h.get("title")] or [topic["title"]]
    native_snips: list[dict[str, str]] = topic["native_snippets"]
    native_len = len(topic["best_native_summary"])
    recheck_count = (int(prev_row["recheck_count"]) + 1) if prev_row is not None else 0
    sig = _make_source_sig(topic["title"], topic["best_native_summary"])

    web_hits: list[dict] = []
    if web_search_enabled() and native_len < 80:
        best_q = max(headlines, key=lambda h: min(len(h), 40))
        with _WEB_SEARCH_SEM:
            raw_hits = zhipu_web_search(best_q[:62], count=4, timeout=4.8)
            web_hits = filter_fresh_event_snippets(raw_hits, headlines, reference_ts=now_ts)
            if not web_hits and topic["title"] != best_q:
                raw_hits2 = zhipu_web_search(topic["title"][:62], count=4, timeout=4.5)
                web_hits = filter_fresh_event_snippets(raw_hits2, headlines, reference_ts=now_ts)

    sources_out: list[dict[str, str]] = []
    seen_src: set[str] = set()
    for s_item in [*native_snips, *web_hits]:
        s_key = s_item["url"] or f"{s_item['media']}:{s_item['title']}"
        if s_key in seen_src:
            continue
        seen_src.add(s_key)
        sources_out.append({
            "media": s_item["media"][:28],
            "title": s_item["title"][:80],
            "url": s_item["url"],
        })
        if len(sources_out) >= 4:
            break

    # Pre-LLM Circuit Breaker: zero native summary (<20 chars) AND zero fresh web search hits -> never ask LLM to invent stories!
    if native_len < 20 and not web_hits:
        # Ask LLM ONLY for eligibility/tag classification on bare headline, or keep safe headline_only record without fabricated facts
        bare_eligible = 0
        bare_tracks: list[str] = []
        bare_tag = normalize_dynamic_tag(prev_row["suggested_tag"] if prev_row else "", fallback="热榜新词")
        bare_angles = _headline_only_angles(topic["title"])
        if llm_config():
            try:
                cls_parsed, used_m = call_llm_json(
                    STAGE1_PROFILE_PROMPT,
                    {
                        "primary_title": topic["title"],
                        "platform_headlines": [f"{h['label']} #{h['rank']}：{h['title']}" for h in topic["platform_headlines"][:4]],
                        "native_board_summaries": [],
                        "recent_web_results": [],
                        "note": (
                            "当前无原榜导语且无检索报道，has_verified_fact 必须填 false；"
                            "对字面含义不明、无法从标题直接确认具体健康/医疗/保障事实的裸热搜，curated_eligible 必须填 false。"
                        ),
                    },
                    max_tokens=700,
                    timeout=16,
                    thinking=False,
                    reasoning_effort="minimal",
                    purpose="hotspot_briefing_bare_classify",
                )
                bare_eligible = 1 if bool(cls_parsed.get("curated_eligible")) else 0
                bare_tracks = [t for t in (cls_parsed.get("tracks") or []) if t in VALID_TRACKS]
                if bare_eligible and not bare_tracks:
                    bare_tracks = ["health"]
                bare_tag = normalize_dynamic_tag(cls_parsed.get("suggested_tag"), fallback=bare_tag)
            except ContentSafetyFilterError:
                return _safety_filtered_profile_record(tid, sig, native_len, recheck_count, topic, now_ts)
            except LLMError:
                pass

        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": bare_eligible,
            "tracks": bare_tracks,
            "suggested_tag": bare_tag,
            "one_liner": _build_first_sentence(topic["best_native_summary"], 42) or "热榜新上词条，原榜仅标题暂无权威报道详讯",
            "what_happened": (
                topic["best_native_summary"]
                if native_len >= 12
                else "该词条刚冲上平台热榜，原榜仅提供标题，暂未检索到匹配的近期权威报道详讯。建议点击下方原榜链接查看实时动态。"
            ),
            "public_focus": f"建议结合各平台原榜实时评论区，观察读者对「{topic['title'][:24]}」的具体疑问。",
            "multi_angles": bare_angles,
            "sources": [s for s in sources_out if "导语" in s["media"]],
            "source_status": "headline_only",
            "model": "",
            "evaluated_at": now_ts,
        }

    llm_payload = {
        "primary_title": topic["title"],
        "platform_headlines": [f"{h['label']} #{h['rank']}：{h['title']}" for h in topic["platform_headlines"][:5]],
        "native_board_summaries": [{"source": s["media"], "excerpt": s["content"][:480]} for s in native_snips],
        "recent_web_results": [
            {
                "media": w["media"],
                "title": w["title"],
                "publish_date": w.get("publish_date", ""),
                "snippet": w["content"][:340],
            }
            for w in web_hits[:4]
        ],
    }

    try:
        parsed, used_model = call_llm_json(
            STAGE1_PROFILE_PROMPT,
            llm_payload,
            max_tokens=1500,
            timeout=20,
            thinking=False,
            reasoning_effort="minimal",
            required_keys=("has_verified_fact", "curated_eligible", "suggested_tag"),
            validator=_validate_stage1_profile,
            purpose="hotspot_briefing_profile",
        )
    except ContentSafetyFilterError:
        # Retry once with purely native board title+summary (in case third-party web snippet contained sensitive text)
        if web_hits and native_len >= 20:
            try:
                parsed, used_model = call_llm_json(
                    STAGE1_PROFILE_PROMPT,
                    {**llm_payload, "recent_web_results": []},
                    max_tokens=1300,
                    timeout=18,
                    thinking=False,
                    reasoning_effort="minimal",
                    required_keys=("has_verified_fact", "curated_eligible", "suggested_tag"),
                    validator=_validate_stage1_profile,
                    purpose="hotspot_briefing_profile_native_only",
                )
                web_hits = []
                sources_out = [s for s in sources_out if "导语" in s["media"]]
            except (ContentSafetyFilterError, LLMError):
                return _safety_filtered_profile_record(tid, sig, native_len, recheck_count, topic, now_ts)
        else:
            return _safety_filtered_profile_record(tid, sig, native_len, recheck_count, topic, now_ts)
    except LLMError as err:
        LOGGER.warning("Stage-1 profile LLM degraded for topic_id=%s: %s", tid, err)
        combined = " ".join(x["content"] for x in [*native_snips, *web_hits]).strip()
        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": int(prev_row["curated_eligible"]) if prev_row else 0,
            "tracks": _parse_valid_tracks(prev_row["tracks_json"]) if prev_row else [],
            "suggested_tag": normalize_dynamic_tag(prev_row["suggested_tag"] if prev_row else "", fallback="综合热议"),
            "one_liner": _build_first_sentence(combined, 44) or "已获取热榜线索，后台下一轮自动重试提炼",
            "what_happened": combined[:220] or "暂未完成结构化摘要提炼，请参考下方原榜链接。",
            "public_focus": "",
            "multi_angles": _headline_only_angles(topic["title"]),
            "sources": sources_out,
            "source_status": "degraded_retryable",
            "model": "",
            "evaluated_at": now_ts,
        }

    eligible = 1 if bool(parsed.get("curated_eligible")) else 0
    raw_tracks = parsed.get("tracks") if isinstance(parsed.get("tracks"), list) else []
    tracks = list(dict.fromkeys(t for t in raw_tracks if t in VALID_TRACKS))
    if eligible and not tracks:
        tracks = ["health"]
    tag = normalize_dynamic_tag(parsed.get("suggested_tag"), fallback="综合热议")
    clean_angles = _clean_multi_angles(parsed.get("multi_angles")) or _headline_only_angles(topic["title"])

    # In-flight Anti-Hallucination Circuit Breaker: whenever AI judged web results were off-topic/mismatched
    if not parsed.get("has_verified_fact"):
        native_only_sources = [s for s in sources_out if "导语" in s["media"]]
        has_rich_native = native_len >= 45
        return {
            "topic_id": tid,
            "source_sig": sig,
            "native_summary_len": native_len,
            "recheck_count": recheck_count,
            "curated_eligible": eligible,
            "tracks": tracks,
            "suggested_tag": tag,
            "one_liner": (
                _build_first_sentence(topic["best_native_summary"], 44)
                if has_rich_native
                else (_build_first_sentence(topic["best_native_summary"], 42) or "热榜新上词条，暂未检出权威媒体详讯")
            ),
            "what_happened": (
                topic["best_native_summary"][:260]
                if native_len >= 12
                else "该词条刚冲上平台热榜，原榜仅提供标题，且暂未检索到匹配的近期权威报道详讯。建议点击下方原榜链接查看实时动态。"
            ),
            "public_focus": clean_env_labels(str(parsed.get("public_focus") or "").strip())[:160]
            or f"建议结合各平台实时评论区观察读者对「{topic['title'][:24]}」的讨论焦点。",
            "multi_angles": clean_angles if has_rich_native else _headline_only_angles(topic["title"]),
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
        "curated_eligible": eligible,
        "tracks": tracks,
        "suggested_tag": tag,
        "one_liner": clean_env_labels(str(parsed.get("one_liner") or "").strip())[:64],
        "what_happened": clean_env_labels(str(parsed.get("what_happened") or "").strip())[:300],
        "public_focus": clean_env_labels(str(parsed.get("public_focus") or "").strip())[:200],
        "multi_angles": clean_angles,
        "sources": sources_out,
        "source_status": "web_verified" if web_hits else "native_summary",
        "model": used_model,
        "evaluated_at": now_ts,
    }


def _clean_multi_angles(raw_angles: Any) -> list[dict[str, str]]:
    if not isinstance(raw_angles, list):
        return []
    out: list[dict[str, str]] = []
    for ang in raw_angles[:3]:
        if not isinstance(ang, dict):
            continue
        t = clean_env_labels(str(ang.get("title") or "").strip()).strip("《》\"'“”")[:38]
        r = clean_env_labels(str(ang.get("role") or "切入视角").strip())[:16] or "切入视角"
        rat = clean_env_labels(str(ang.get("rationale") or "").strip())[:120]
        if len(t) >= 4:
            out.append({"role": r, "title": t, "rationale": rat})
    return out


def _safety_filtered_profile_record(
    tid: int,
    sig: str,
    native_len: int,
    recheck_count: int,
    topic: dict,
    now_ts: float,
) -> dict[str, Any]:
    native_txt = topic["best_native_summary"]
    return {
        "topic_id": tid,
        "source_sig": sig,
        "native_summary_len": native_len,
        "recheck_count": recheck_count,
        "curated_eligible": 0,
        "tracks": [],
        "suggested_tag": "社会资讯",
        "one_liner": _build_first_sentence(native_txt, 44) or "平台在榜词条，点击下方原榜链接查看详情",
        "what_happened": native_txt[:220] or "该词条详情请直接点击下方原榜链接查看原始报道。",
        "public_focus": "",
        "multi_angles": [],
        "sources": [{"media": s["media"][:28], "title": s["title"][:80], "url": s["url"]} for s in topic["native_snippets"][:1]],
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
                tracks_json, suggested_tag, one_liner, what_happened, public_focus,
                multi_angles_json, sources_json, source_status, model, evaluated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(topic_id) DO UPDATE SET
                source_sig = excluded.source_sig,
                native_summary_len = excluded.native_summary_len,
                recheck_count = excluded.recheck_count,
                curated_eligible = excluded.curated_eligible,
                tracks_json = excluded.tracks_json,
                suggested_tag = excluded.suggested_tag,
                one_liner = excluded.one_liner,
                what_happened = excluded.what_happened,
                public_focus = excluded.public_focus,
                multi_angles_json = excluded.multi_angles_json,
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


def _run_stage2_window_clustering_lockfree(
    candidates: list[dict[str, Any]],
    profiles_by_tid: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], str]:
    """Run global Stage-2 AI event-chain clustering & dynamic tag harmonization with Exact Mathematical Partition guarantee."""
    if not candidates:
        return [], ""

    universe_ids = [int(c["topic_id"]) for c in candidates]
    heat_by_tid = {int(c["topic_id"]): float(c["heat_score"]) for c in candidates}
    verified_by_tid = {
        tid: (profiles_by_tid.get(tid, {}).get("source_status") in ("web_verified", "native_summary"))
        for tid in universe_ids
    }
    fallback_tag_by_tid = {
        tid: normalize_dynamic_tag(profiles_by_tid.get(tid, {}).get("suggested_tag"), fallback="综合热议")
        for tid in universe_ids
    }

    # Isolate safety_filtered items from global LLM prompt so they never poison the whole batch with 1301
    safe_for_llm = [
        c for c in candidates
        if profiles_by_tid.get(int(c["topic_id"]), {}).get("source_status") != "safety_filtered"
    ]
    if len(safe_for_llm) <= 1 or not llm_config():
        return reconcile_cluster_partition([], universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid), ""

    llm_items = []
    for c in safe_for_llm[:MAX_CURATED_24H_POOL]:
        tid = int(c["topic_id"])
        prof = profiles_by_tid.get(tid, {})
        llm_items.append({
            "id": tid,
            "title": c["title"][:46],
            "heat": c["heat_score"],
            "fact": (prof.get("one_liner") or c["best_native_summary"][:42] or c["title"][:32])[:46],
        })

    try:
        # Note: GLM-5.3-Flash counts internal thinking tokens + JSON output tokens toward max_tokens (supports up to 96K+)
        parsed, used_model = call_llm_json(
            STAGE2_CLUSTER_PROMPT,
            {"hotspots": llm_items},
            max_tokens=24000,
            timeout=150,
            thinking=False,
            reasoning_effort="minimal",
            allow_model_fallback=False,
            required_keys=("clusters",),
            purpose="hotspot_briefing_cluster",
        )
        raw_clusters = parsed.get("clusters") if isinstance(parsed.get("clusters"), list) else []
        reconciled = reconcile_cluster_partition(
            raw_clusters, universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid
        )
        return reconciled, used_model
    except (ContentSafetyFilterError, LLMError) as err:
        LOGGER.warning("Stage-2 window clustering degraded to standalone partition: %s", err)
        reconciled = reconcile_cluster_partition([], universe_ids, heat_by_tid, verified_by_tid, fallback_tag_by_tid)
        return reconciled, ""


def run_hourly_briefing_pipeline(
    desk: EditorialDesk,
    stop: Any = None,
    *,
    target_snapshot_id: int | None = None,
) -> dict[str, Any]:
    """Full automated hourly background pipeline: Triage -> Serialized Web Fact Check & Profile -> Global Clustering & Tagging."""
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

        raw_topics_map = _collect_raw_window_topics(desk.archive, snap_id, hours=24)
        if not raw_topics_map:
            return {"snapshot_id": snap_id, "triaged": 0, "profiled": 0, "curated_clusters": 0, "raw_top_clusters": 0}

        ordered_topics = sorted(
            raw_topics_map.values(),
            key=lambda t: (-float(t["heat_score"]), -int(t["in_board"]), int(t["best_rank"]), int(t["topic_id"])),
        )
        raw_top_exempt_ids = {int(t["topic_id"]) for t in ordered_topics[:RAW_TOP_EXEMPT_COUNT]}

        with desk.archive.connect() as db:
            tid_json = json.dumps(sorted(raw_topics_map.keys()))
            existing_profiles = {
                int(r["topic_id"]): dict(r)
                for r in db.execute(
                    "SELECT * FROM desk_ai_topic_profiles WHERE topic_id IN (SELECT value FROM json_each(?))",
                    (tid_json,),
                ).fetchall()
            }

        now_ts = time.time()
        need_triage: list[dict] = []
        need_deep_profile: list[dict] = []

        for topic in ordered_topics:
            tid = int(topic["topic_id"])
            prev = existing_profiles.get(tid)
            native_len = len(topic["best_native_summary"])
            if prev is None:
                if tid in raw_top_exempt_ids:
                    # Top cross-platform hits go directly to deep fact-checking (eligibility still strictly judged in Stage 1!)
                    need_deep_profile.append(topic)
                else:
                    need_triage.append(topic)
                continue

            st = prev["source_status"]
            age_sec = max(0.0, now_ts - float(prev["evaluated_at"]))
            prev_native_len = int(prev["native_summary_len"] or 0)
            rechecks = int(prev["recheck_count"] or 0)

            # Upgrade previously screened_out topic if it later surged into overall Top 42
            if st == "screened_out" and tid in raw_top_exempt_ids:
                need_deep_profile.append(topic)
            # Re-verify once if topic was bare headline_only/degraded and gained native summary or matured >=35min while in board
            elif st == "degraded_retryable" and age_sec >= 600 and rechecks < 2:
                need_deep_profile.append(topic)
            elif st == "headline_only" and (
                (native_len >= 45 and prev_native_len < 30)
                or (topic["in_board"] and rechecks < 1 and age_sec >= 2100)
            ):
                need_deep_profile.append(topic)

        # Stage 0: Batch AI Triage for non-top unseen topics (no hardcoded regexes!)
        triaged_count = 0
        screened_out_records: list[dict[str, Any]] = []
        for idx in range(0, len(need_triage), 32):
            if stop is not None and stop.is_set():
                return {"snapshot_id": snap_id, "aborted": True}
            chunk = need_triage[idx : idx + 32]
            chunk_by_id = {int(c["topic_id"]): c for c in chunk}
            try:
                triage_items, used_m = _call_triage_with_bisect(chunk)
            except LLMError as err:
                LOGGER.warning("Stage-0 triage batch failed, promoting top items to deep profile: %s", err)
                need_deep_profile.extend(chunk[:12])
                continue

            returned_by_id: dict[int, dict] = {}
            for item in triage_items:
                try:
                    returned_by_id[int(item.get("topic_id", 0))] = item
                except (TypeError, ValueError):
                    continue

            for tid, cand in chunk_by_id.items():
                triaged_count += 1
                verdict = returned_by_id.get(tid)
                if verdict and verdict.get("_safety_filtered"):
                    rec = _safety_filtered_profile_record(
                        tid, _make_source_sig(cand["title"], cand["best_native_summary"]),
                        len(cand["best_native_summary"]), 0, cand, time.time(),
                    )
                    screened_out_records.append(rec)
                    existing_profiles[tid] = {
                        **rec,
                        "tracks_json": "[]",
                        "multi_angles_json": "[]",
                        "sources_json": json.dumps(rec["sources"], ensure_ascii=False),
                    }
                elif verdict is None or bool(verdict.get("investigate")):
                    need_deep_profile.append(cand)
                else:
                    tag = normalize_dynamic_tag(verdict.get("tag"), fallback="综合资讯")
                    native_txt = cand["best_native_summary"]
                    rec = {
                        "topic_id": tid,
                        "source_sig": _make_source_sig(cand["title"], native_txt),
                        "native_summary_len": len(native_txt),
                        "recheck_count": 0,
                        "curated_eligible": 0,
                        "tracks": [],
                        "suggested_tag": tag,
                        "one_liner": _build_first_sentence(native_txt, 44) or cand["title"][:40],
                        "what_happened": native_txt[:240],
                        "public_focus": "",
                        "multi_angles": [],
                        "sources": [{"media": s["media"][:28], "title": s["title"][:80], "url": s["url"]} for s in cand["native_snippets"][:1]],
                        "source_status": "screened_out",
                        "model": used_m,
                        "evaluated_at": time.time(),
                    }
                    screened_out_records.append(rec)
                    existing_profiles[tid] = {
                        **rec,
                        "tracks_json": "[]",
                        "multi_angles_json": "[]",
                        "sources_json": json.dumps(rec["sources"], ensure_ascii=False),
                    }

        if screened_out_records:
            _save_profile_records(desk, screened_out_records)

        # Stage 1: Bounded 6-worker concurrent AI profile inference with Semaphore(1)-serialized MCP web_search
        need_deep_profile.sort(key=lambda t: (-float(t["heat_score"]), -int(t["in_board"]), int(t["best_rank"])))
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
                        "tracks_json": json.dumps(rec["tracks"], ensure_ascii=False),
                        "multi_angles_json": json.dumps(rec["multi_angles"], ensure_ascii=False),
                        "sources_json": json.dumps(rec["sources"], ensure_ascii=False),
                    }
            if batch_records:
                _save_profile_records(desk, batch_records)

        if stop is not None and stop.is_set():
            return {"snapshot_id": snap_id, "aborted": True}

        # Stage 2A: Global 24h AI Event-Chain Clustering & Dynamic Open Tagging for `curated` pool (up to 140 eligible events across all tracks)
        curated_candidates = [
            t for t in ordered_topics
            if int(existing_profiles.get(int(t["topic_id"]), {}).get("curated_eligible") or 0) == 1
        ][:MAX_CURATED_24H_POOL]
        raw_top_candidates = ordered_topics[:RAW_TOP_EXEMPT_COUNT]

        # Idempotency Short-Circuit for 60s background polling ticks within the same hour:
        # If zero new topics were triaged/profiled and both digests for snap_id already exist (not due for degraded retry), skip Stage 2!
        if triaged_count == 0 and profiled_count == 0:
            with desk.archive.connect() as db:
                existing_digests = {
                    r["mode"]: dict(r)
                    for r in db.execute(
                        "SELECT mode, model, created_at FROM desk_ai_window_digests WHERE snapshot_id = ?",
                        (snap_id,),
                    ).fetchall()
                }
            if "curated" in existing_digests and "raw_top" in existing_digests:
                now_chk = time.time()
                cur_ok = bool(existing_digests["curated"]["model"]) or len(curated_candidates) <= 1 or (now_chk - float(existing_digests["curated"]["created_at"]) < 600)
                raw_ok = bool(existing_digests["raw_top"]["model"]) or len(raw_top_candidates) <= 1 or (now_chk - float(existing_digests["raw_top"]["created_at"]) < 600)
                if cur_ok and raw_ok:
                    return {
                        "snapshot_id": snap_id,
                        "triaged": 0,
                        "profiled": 0,
                        "curated_clusters": 0,
                        "raw_top_clusters": 0,
                        "up_to_date": True,
                    }

        # Stage 2A: Global 24h AI Event-Chain Clustering & Dynamic Open Tagging for `curated` pool
        curated_clusters, curated_model = _run_stage2_window_clustering_lockfree(curated_candidates, existing_profiles)

        if stop is not None and stop.is_set():
            return {"snapshot_id": snap_id, "aborted": True}

        # Stage 2B: Global 24h AI Event-Chain Deduplication & Open Tagging for `raw_top` pool
        raw_top_clusters, raw_top_model = _run_stage2_window_clustering_lockfree(raw_top_candidates, existing_profiles)

        # Atomic publication of finished digests + lightweight 30-day retention cleanup
        created_ts = time.time()
        retention_cutoff = snap_id - 30 * 86400
        with desk.write() as db:
            db.executemany("""
                INSERT INTO desk_ai_window_digests(snapshot_id, mode, clusters_json, model, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_id, mode) DO UPDATE SET
                    clusters_json = excluded.clusters_json,
                    model = excluded.model,
                    created_at = excluded.created_at
            """, [
                (snap_id, "curated", json.dumps(curated_clusters, ensure_ascii=False), curated_model, created_ts),
                (snap_id, "raw_top", json.dumps(raw_top_clusters, ensure_ascii=False), raw_top_model, created_ts),
            ])
            db.execute("DELETE FROM desk_ai_window_digests WHERE snapshot_id < ?", (retention_cutoff,))

        return {
            "snapshot_id": snap_id,
            "triaged": triaged_count,
            "profiled": profiled_count,
            "curated_clusters": len(curated_clusters),
            "raw_top_clusters": len(raw_top_clusters),
        }
    finally:
        _PIPELINE_LOCK.release()


def _hydrate_topic_card(raw_topic: dict, prof: dict | None, dynamic_tag: str) -> dict[str, Any]:
    """Assemble a full standalone topic card from SQLite raw observation + AI profile (zero LLM calls)."""
    tag = normalize_dynamic_tag(dynamic_tag, fallback="热榜速览")
    one_liner = ""
    what_happened = ""
    public_focus = ""
    multi_angles: list[dict] = []
    sources: list[dict] = []
    tracks: list[str] = []
    source_status = "headline_only"

    if prof is not None:
        source_status = prof.get("source_status") or "headline_only"
        one_liner = clean_env_labels(prof.get("one_liner") or "")
        what_happened = clean_env_labels(prof.get("what_happened") or "")
        public_focus = clean_env_labels(prof.get("public_focus") or "")
        try:
            tracks = [t for t in json.loads(prof.get("tracks_json") or "[]") if t in VALID_TRACKS]
        except Exception:
            tracks = []
        try:
            multi_angles = json.loads(prof.get("multi_angles_json") or "[]")
        except Exception:
            multi_angles = []
        try:
            sources = json.loads(prof.get("sources_json") or "[]")
        except Exception:
            sources = []

    if not one_liner:
        one_liner = _build_first_sentence(raw_topic["best_native_summary"], 44) or "点击查看各平台原榜详情"
    if not what_happened:
        what_happened = (
            raw_topic["best_native_summary"][:240]
            if raw_topic["best_native_summary"]
            else "该词条暂未附带原榜长导语，可点击下方原榜链接查看实时动态。"
        )
    if not sources and raw_topic["native_snippets"]:
        s0 = raw_topic["native_snippets"][0]
        sources = [{"media": s0["media"][:28], "title": s0["title"][:80], "url": s0["url"]}]
    if not multi_angles:
        multi_angles = _headline_only_angles(raw_topic["title"])

    return {
        "topic_id": raw_topic["topic_id"],
        "title": raw_topic["title"],
        "dynamic_tag": tag,
        "theme_key": tag,
        "theme_label": tag,
        "tracks": tracks,
        "heat_score": raw_topic["heat_score"],
        "in_board": raw_topic["in_board"],
        "last_seen_at": raw_topic["last_seen_at"],
        "best_rank": raw_topic["best_rank"],
        "rising": raw_topic["rising"],
        "signals": raw_topic["signals"],
        "platform_headlines": raw_topic["platform_headlines"],
        "one_liner": one_liner,
        "what_happened": what_happened,
        "public_focus": public_focus,
        "multi_angles": multi_angles,
        "sources": sources,
        "source_status": source_status,
        "grok_angles": raw_topic["grok_angles"],
        "related_items": [],
    }


def load_window_briefing_sql_only(
    desk: EditorialDesk,
    *,
    snapshot_id: int | None = None,
    hours: int = 24,
    mode: BriefingMode = "curated",
    track_filter: BriefingTrack = "main",
    platform_filter: str | None = None,
) -> dict[str, Any]:
    """100% pure SQL read endpoint (<20ms): zero network I/O, zero LLM calls, seamless grace fallback during hourly runs."""
    ensure_hotspot_briefing_schema(desk)
    archive = desk.archive
    hours = max(1, min(int(hours or 24), 168))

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

        # [B-1] Grace fallback: if requesting the brand-new latest_snap while background pipeline is still computing its digest,
        # transparently serve the most recent ready digest within the last 2 hours so users NEVER see an empty/half-baked board!
        effective_snap = requested_snap
        effective_captured_at = snap_row["completed_at"]
        has_exact_digest = db.execute(
            "SELECT 1 FROM desk_ai_window_digests WHERE snapshot_id = ? AND mode = ?",
            (requested_snap, mode),
        ).fetchone()
        if not has_exact_digest and requested_snap == latest_snap:
            ready_prev = db.execute("""
                SELECT d.snapshot_id, r.completed_at
                FROM desk_ai_window_digests d
                JOIN hourly_runs r ON r.id = d.snapshot_id AND r.completed_at IS NOT NULL
                WHERE d.mode = ? AND d.snapshot_id >= ? AND d.snapshot_id < ?
                ORDER BY d.snapshot_id DESC LIMIT 1
            """, (mode, latest_snap - 2 * HOUR, latest_snap)).fetchone()
            if ready_prev:
                effective_snap = int(ready_prev["snapshot_id"])
                effective_captured_at = ready_prev["completed_at"]

    raw_topics_map = _collect_raw_window_topics(archive, effective_snap, hours=hours, platform_filter=platform_filter)
    if not raw_topics_map:
        return {
            "snapshot_id": requested_snap,
            "effective_snapshot_id": effective_snap,
            "scheduled_at": iso(effective_snap),
            "captured_at": iso(effective_captured_at),
            "hours": hours,
            "mode": mode,
            "track": track_filter,
            "themes": [],
            "items": [],
            "total_clusters": 0,
            "related_folded_count": 0,
        }

    period_start = effective_snap - (hours - 1) * HOUR
    with archive.connect() as db:
        tid_json = json.dumps(sorted(raw_topics_map.keys()))
        profiles_by_tid = {
            int(r["topic_id"]): dict(r)
            for r in db.execute(
                "SELECT * FROM desk_ai_topic_profiles WHERE topic_id IN (SELECT value FROM json_each(?))",
                (tid_json,),
            ).fetchall()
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

    any_curated_profiles = any(int(p.get("curated_eligible") or 0) == 1 for p in profiles_by_tid.values())

    # Filter active topics in this window slice.
    # For 24h curated mode, slice [:MAX_CURATED_24H_POOL] BEFORE track_filter so active_tids is strictly covered by Stage-2 curated_candidates!
    ordered_raw_ids = [
        tid
        for tid, _ in sorted(
            raw_topics_map.items(),
            key=lambda kv: (-float(kv[1]["heat_score"]), -int(kv[1]["in_board"]), int(kv[1]["best_rank"]), kv[0]),
        )
    ]
    if mode == "curated":
        curated_universe: list[int] = []
        for tid in ordered_raw_ids:
            prof = profiles_by_tid.get(tid)
            if profiles_by_tid and any_curated_profiles:
                if not prof or int(prof.get("curated_eligible") or 0) != 1:
                    continue
            elif prof is not None and int(prof.get("curated_eligible") or 0) == 0:
                continue
            curated_universe.append(tid)
        if hours <= 24 and not platform_filter:
            curated_universe = curated_universe[:MAX_CURATED_24H_POOL]
        eligible_ordered: list[int] = []
        for tid in curated_universe:
            prof = profiles_by_tid.get(tid)
            if profiles_by_tid and any_curated_profiles and prof is not None:
                t_tracks = _parse_valid_tracks(prof.get("tracks_json")) or ["health"]
                if track_filter == "main" and not any(t in ("health", "insurance") for t in t_tracks):
                    continue
                if track_filter in VALID_TRACKS and track_filter not in t_tracks:
                    continue
            eligible_ordered.append(tid)
    else:
        # [M-1] In raw_top mode, ignore track_filter so Top 30 always displays the true cross-platform panorama
        eligible_ordered = list(ordered_raw_ids)
    active_tids: set[int] = set(eligible_ordered)

    # Project stored AI clusters onto active_tids (handles 6h/24h/72h/168h & single-platform slices cleanly)
    assigned: set[int] = set()
    projected_groups: list[tuple[list[int], str]] = []

    for d_row in digest_rows:
        try:
            stored_clusters = json.loads(d_row["clusters_json"] or "[]")
        except Exception:
            stored_clusters = []
        for cl in stored_clusters:
            if not isinstance(cl, dict):
                continue
            members_raw = [cl.get("primary_id"), *(cl.get("related_ids") or [])]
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
                tag = normalize_dynamic_tag(cl.get("tag"), fallback="热榜速览")
                projected_groups.append((active_members, tag))

    # Any active topic not yet covered by a stored digest (e.g. cold-start before first hourly run or >24h residual)
    residual_tids = sorted(
        active_tids - assigned,
        key=lambda t: (-float(raw_topics_map[t]["heat_score"]), -int(raw_topics_map[t]["in_board"]), t),
    )
    for tid in residual_tids:
        prof = profiles_by_tid.get(tid)
        fallback_tag = normalize_dynamic_tag(prof.get("suggested_tag") if prof else "", fallback="热榜速览")
        projected_groups.append(([tid], fallback_tag))

    # Build final hydrated cluster cards & sibling fact sharing
    items_out: list[dict[str, Any]] = []
    related_folded_count = 0

    for member_ids, cluster_tag in projected_groups:
        # Elect display primary for current slice (single-platform view prioritizes currently ranked signal)
        if platform_filter:
            ordered_members = sorted(
                member_ids,
                key=lambda t: (
                    -int(raw_topics_map[t]["in_board"]),
                    int(raw_topics_map[t]["best_rank"]),
                    -float(raw_topics_map[t]["heat_score"]),
                    t,
                ),
            )
        else:
            # Keep stored primary if it's active and within 75% of max heat; otherwise promote highest heat member
            max_h = max(float(raw_topics_map[t]["heat_score"]) for t in member_ids)
            first_m = member_ids[0]
            if float(raw_topics_map[first_m]["heat_score"]) >= max_h * 0.75:
                ordered_members = [first_m, *sorted([t for t in member_ids if t != first_m], key=lambda t: (-float(raw_topics_map[t]["heat_score"]), t))]
            else:
                ordered_members = sorted(member_ids, key=lambda t: (-float(raw_topics_map[t]["heat_score"]), t))

        primary_tid = ordered_members[0]
        primary_card = _hydrate_topic_card(raw_topics_map[primary_tid], profiles_by_tid.get(primary_tid), cluster_tag)
        related_cards = [
            _hydrate_topic_card(raw_topics_map[rtid], profiles_by_tid.get(rtid), cluster_tag)
            for rtid in ordered_members[1:]
        ]

        # [H-1.4] Sibling verified background sharing: if primary had bare headline_only, enrich from verified sibling in same AI cluster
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

        # Aggregate cross-platform headline variants across same-event cluster for title intuition comparison
        combined_headlines = list(primary_card["platform_headlines"])
        seen_ph = {(h["platform"], h["title"]) for h in combined_headlines}
        for rc in related_cards:
            for h in rc["platform_headlines"]:
                key = (h["platform"], h["title"])
                if key not in seen_ph and len(combined_headlines) < 8:
                    seen_ph.add(key)
                    combined_headlines.append(h)
        primary_card["platform_headlines"] = combined_headlines
        primary_card["related_items"] = related_cards
        primary_card["related_count"] = len(related_cards)
        related_folded_count += len(related_cards)
        items_out.append(primary_card)

    if platform_filter:
        items_out.sort(
            key=lambda c: (-int(c["in_board"]), int(c["best_rank"]), -float(c["heat_score"]), int(c["topic_id"]))
        )
    else:
        items_out.sort(
            key=lambda c: (
                -max([float(c["heat_score"]), *(float(r["heat_score"]) for r in c["related_items"])]),
                -int(c["in_board"]),
                int(c["topic_id"]),
            )
        )

    if mode == "raw_top":
        items_out = items_out[:30]
        related_folded_count = sum(len(c["related_items"]) for c in items_out)

    # Dynamic open tag counts (reflects AI-generated tags for the current window)
    tag_stats: dict[str, dict[str, Any]] = {}
    for card in items_out:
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
        "themes": themes_summary,
        "items": items_out,
        "total_clusters": len(items_out),
        "related_folded_count": related_folded_count,
    }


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
        _actor: dict = Depends(admin_dep),
    ):
        return load_window_briefing_sql_only(
            desk,
            snapshot_id=snapshot_id,
            hours=hours,
            mode=mode,
            track_filter=track,
            platform_filter=platform,
        )

    return router
