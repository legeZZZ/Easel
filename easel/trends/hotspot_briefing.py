"""Event-clustered hotspot briefing, theme diversity control, and verified news background cards for daily team huddles.

Strictly stdlib-only for external I/O, never holds SQLite write locks during network/LLM calls,
and keeps existing /api/v1/hotspots and /api/v1/spotlight machine contracts 100% intact.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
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
from .archive import EVENT_TITLE, EVERGREEN_TITLE, HOUR, HotspotArchive, PLATFORM_WEIGHTS, iso
from .desk import EditorialDesk
from .editorial import AI_HEADLINE, headline_directions
from .llm_client import ContentSafetyFilterError, LLMError, call_llm_json, llm_config

LOGGER = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
PositiveTopicId = Annotated[int, Field(gt=0, le=9223372036854775807)]
BriefingMode = Literal["curated", "raw_top"]
BriefingTrack = Literal["main", "all", "health", "insurance", "ai"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_topic_briefings (
    topic_id INTEGER PRIMARY KEY,
    cluster_sig TEXT NOT NULL DEFAULT '',
    theme_key TEXT NOT NULL DEFAULT 'social_life',
    one_liner TEXT NOT NULL DEFAULT '',
    what_happened TEXT NOT NULL DEFAULT '',
    public_focus TEXT NOT NULL DEFAULT '',
    multi_angles_json TEXT NOT NULL DEFAULT '[]',
    sources_json TEXT NOT NULL DEFAULT '[]',
    source_status TEXT NOT NULL CHECK(
        source_status IN ('native_summary', 'web_verified', 'headline_only', 'degraded_retryable')
    ) DEFAULT 'headline_only',
    model TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_topic_briefings_updated ON desk_topic_briefings(updated_at DESC);
"""

# 1. Noise & slogan filter for curated huddle mode
HOTSPOT_NOISE_TITLE_RE = re.compile(
    r"(?:速来\s*get|香晕了|更像是打副本|随手拍|日常\s*vlog|穿搭分享|今日份快乐|挑战一下|变装|卡点|"
    r"氛围感拉满|好物分享|宝藏店铺|ootd|plog|快来抄作业|美到失语|帅到犯规)",
    re.IGNORECASE,
)

OFF_TOPIC_ENTERTAINMENT_LEGAL_RE = re.compile(
    r"(?:起诉索要.{0,10}收益|原主人.{0,8}讨要|离婚.{0,8}财产|恋情曝光|绯闻|粉丝应援|演唱会抢票|"
    r"票房破\d|新歌上线|红毯造型|综艺路透|转会费|比分\d)"
)

HEALTH_ANCHOR_GUARD_RE = re.compile(
    r"(?:医|病|药|险|保|癌|瘤|炎|痛|症|急救|ICU|猝死|手术|体检|筛查|血|肝|肾|胃|肺|心|脑|骨|"
    r"骨折|摔|冻|寒潮|暴雪|降温|积雪|中暑|热射病|地震|失温|溺水|中毒|起火|爆炸|睡眠|熬夜|"
    r"失眠|过劳|工时|焦虑|抑郁|饮食|食|奶茶|茶|咖啡|糖|脂|肥|瘦|营养|辟谣|谣言|毒|菌|孕|儿|老)"
)

# 2. Province / major city canonical mapping for Hard Veto against false cross-region event merges
_REGION_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("北京", ("北京", "京城")),
    ("上海", ("上海", "沪上")),
    ("天津", ("天津",)),
    ("重庆", ("重庆",)),
    ("广东", ("广东", "广州", "深圳", "东莞", "佛山", "珠海", "汕头", "惠州", "湛江")),
    ("浙江", ("浙江", "杭州", "宁波", "温州", "绍兴", "嘉兴", "金华", "义乌")),
    ("江苏", ("江苏", "南京", "苏州", "无锡", "常州", "徐州", "南通", "扬州")),
    ("山东", ("山东", "济南", "青岛", "烟台", "潍坊", "临沂", "淄博")),
    ("河南", ("河南", "郑州", "洛阳", "开封", "南阳", "许昌", "新乡")),
    ("湖北", ("湖北", "武汉", "宜昌", "襄阳", "荆州", "黄冈", "十堰")),
    ("湖南", ("湖南", "长沙", "株洲", "湘潭", "衡阳", "岳阳", "常德", "张家界")),
    ("四川", ("四川", "成都", "绵阳", "宜宾", "乐山", "泸州")),
    ("陕西", ("陕西", "西安", "咸阳", "宝鸡", "延安", "榆林")),
    ("河北", ("河北", "石家庄", "唐山", "保定", "邯郸", "秦皇岛")),
    ("福建", ("福建", "福州", "厦门", "泉州", "漳州", "莆田")),
    ("安徽", ("安徽", "合肥", "芜湖", "蚌埠", "阜阳", "黄山")),
    ("江西", ("江西", "南昌", "赣州", "九江", "景德镇", "上饶")),
    ("辽宁", ("辽宁", "沈阳", "大连", "鞍山", "锦州")),
    ("黑龙江", ("黑龙江", "哈尔滨", "齐齐哈尔", "牡丹江", "大庆")),
    ("吉林", ("吉林", "长春", "延边")),
    ("山西", ("山西", "太原", "大同", "运城", "晋中")),
    ("广西", ("广西", "南宁", "桂林", "柳州", "北海")),
    ("云南", ("云南", "昆明", "大理", "丽江", "西双版纳")),
    ("贵州", ("贵州", "贵阳", "遵义", "六盘水")),
    ("甘肃", ("甘肃", "兰州", "天水", "会宁", "酒泉", "敦煌")),
    ("内蒙古", ("内蒙古", "呼和浩特", "包头", "鄂尔多斯", "呼伦贝尔")),
    ("新疆", ("新疆", "乌鲁木齐", "喀什", "伊犁", "阿勒泰")),
    ("海南", ("海南", "海口", "三亚")),
    ("宁夏", ("宁夏", "银川")),
    ("青海", ("青海", "西宁")),
    ("西藏", ("西藏", "拉萨")),
    ("香港", ("香港",)),
    ("澳门", ("澳门",)),
    ("台湾", ("台湾", "台北", "高雄")),
)

_CITY_TO_PROVINCE: dict[str, str] = {
    alias: province
    for province, aliases in _REGION_GROUPS
    for alias in aliases
}
_REGION_RE = re.compile("|".join(sorted(_CITY_TO_PROVINCE.keys(), key=len, reverse=True)))

# Boilerplate & generic news framing words that carry ZERO event-clustering weight
_CLUSTER_BOILERPLATE_RE = re.compile(
    r"(?:如何看待|怎么看待|怎样看待|如何评价|怎么评价|为什么|为何|到底是什么|是什么|是真的吗|真的吗|"
    r"有道理吗|符合你心理预期吗|这个做法咋样|能长期落地吗|有用吗|技术含量有多高|究竟有什么意义|"
    r"官方通报|最新通报|警方通报|情况通报|权威发布|正式发布|发布预警|双预警|黄色预警|橙色预警|红色预警|蓝色预警|"
    r"冲上热搜|引发热议|引热议|网友热议|全网热议|登上热搜|火上热搜|刷屏|曝光|回应|辟谣|否认|自曝|媒体称|专家称|"
    r"今日|昨日|近日|刚刚|突发|最新|正式|宣布|表示|透露|提醒|注意|警惕|千万别|别再|"
    r"一男子|一女子|一名男子|一名女子|男子|女子|老人|老伯|大爷|大妈|男孩|女孩|小伙|宝妈|医生|医院|专家|研究员)"
)

_GENERIC_ASCII_TOKENS = frozenset({
    "ai", "app", "vip", "icu", "ct", "mri", "dna", "rna", "ceo", "ipo", "gdp", "kpi",
    "gpt", "llm", "api", "pro", "max", "plus", "mini", "air", "web", "usb", "pdf", "ppt",
})

# High-frequency tech/consumer brand names that can have multiple distinct trending news items on the same day
_BRAND_ASCII_TOKENS = frozenset({
    "deepseek", "openai", "chatgpt", "claude", "gemini", "grok", "qwen", "kimi", "doubao",
    "iphone", "apple", "ipad", "macbook", "huawei", "xiaomi", "tesla", "byd", "oppo", "vivo",
})

# Critical quantified numbers that veto merging when conflicting (e.g. 14岁 vs 3岁, 第十批 vs 第九批)
_QUANTIFIED_NUM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("age", re.compile(r"(\d{1,3})\s*岁")),
    ("batch", re.compile(r"第\s*([一二三四五六七八九十百\d]+)\s*[批轮次代期]")),
    ("quake", re.compile(r"(\d+(?:\.\d+)?)\s*级地震")),
)

# 3. Theme definitions (8 clear operational categories + fallback)
THEME_DEFS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "policy_insurance",
        "医药与医保新政",
        re.compile(
            r"医保|原研药|仿制药|集采|报销|理赔|拒赔|医疗险|重疾险|百万医疗|惠民保|长护险|少儿险|意外险|"
            r"门诊统筹|异地就医|家庭共济|个人账户|健康告知|核保|保单|新医保|药价|医药代表|商业险"
        ),
    ),
    (
        "weather_safety",
        "气候与防寒避险",
        re.compile(
            r"暴雪|寒潮|积雪|大雪|雨雪|冰冻|降温|低温|羽绒服|保暖|失温|冻伤|供暖|取暖|雪地|雪后|"
            r"台风|暴雨|高温|热射病|中暑|地震|余震|预警|防灾|沙尘|回南天|三伏"
        ),
    ),
    (
        "clinical_alert",
        "突发病例与警示",
        re.compile(
            r"进\s*ICU|住进\s*ICU|确诊|查出.{0,6}癌|肝癌|肺癌|胃癌|肠癌|乳腺癌|白血病|晚期|猝死|心梗|脑梗|"
            r"脑出血|酮症|酸中毒|中毒|休克|败血症|器官衰竭|抢救|急诊|罕见病|寄生虫|横纹肌溶解"
        ),
    ),
    (
        "diet_rumor",
        "饮食与消费辟谣",
        re.compile(
            r"奶茶|珍珠|火锅|奶酪|排骨|牛腩|肥肉|猪肉|牛肉|鸡肉|车厘子|草莓|水果|蔬菜|抗炎|智商税|辟谣|谣言|"
            r"配料表|添加剂|防腐剂|反式脂肪|无糖|代糖|控糖|升糖|咖啡|隔夜菜|外卖|剩菜|果蔬|食用油|致癌物|食品安全|山姆|盒马|超市|食材"
        ),
    ),
    (
        "chronic_checkup",
        "诊疗与慢病体检",
        re.compile(
            r"支架|搭桥|冠心病|心脏|血管|结节|穿刺|甲状腺|肺结节|乳腺|息肉|囊肿|体检|肝功能|转氨酶|"
            r"高血压|低血糖|糖尿病|血脂|尿酸|痛风|慢病|流感|甲流|支原体|疫苗|发烧|咳嗽|便秘|肠胃|指南|专家质疑"
        ),
    ),
    (
        "daily_accident",
        "居家与出行安全",
        re.compile(
            r"充电宝|新国标|起火|自燃|爆炸|摔倒|滑倒|屁股墩|尾椎|骨折|溺水|冰水|救人|救援|卡喉|海姆立克|"
            r"烫伤|烧伤|触电|一氧化碳|燃气|电梯|安全带|头盔"
        ),
    ),
    (
        "work_mental",
        "作息与职场心理",
        re.compile(
            r"工作时长|缩短工时|加班|过劳|熬夜|失眠|睡眠|早醒|沉迷|短剧|戒断|上瘾|焦虑|抑郁|心理|"
            r"精神内耗|久坐|颈椎|腰椎|打工人|休假|年假|疲劳"
        ),
    ),
    (
        "ai_tech",
        "AI与前沿科技",
        re.compile(
            r"(?i)(?<![a-z0-9])(?:ai|aigc|llm|gpt|chatgpt|deepseek|openai|claude|gemini|grok|skydive|codex|jepa|astra|sora)(?![a-z0-9])|"
            r"人工智能|大模型|智能体|豆包|通义千问|生成式|机器人|算力|芯片"
        ),
    ),
)

THEME_LABELS: dict[str, str] = {
    **{k: label for k, label, _ in THEME_DEFS},
    "social_life": "民生与生活延伸",
}

MAX_VISIBLE_PER_THEME = 2

BRIEFING_SYSTEM_PROMPT = """你是健康与医疗保障内容团队的「午会热点速览主编」。
你的任务是根据输入提供的【热榜标题组】、【原榜自带导语】与【近期核实新闻片段】，为团队 10 分钟午会整理一份真实、简练、一眼看懂来龙去脉的新闻背景卡，并给出 3 个不同定位的切入示范。

【事实红线（必须 100% 遵守）】：
1. 只能依据输入材料中明确出现的事实提炼 `one_liner` 和 `what_happened`！**严禁编造材料中未提及的时间、地点、人物身份、伤亡数字、医院名称或政策细则**。
2. 如果输入材料仅说明了某项讨论或现象，就客观概括该讨论或现象本身，不要脑补不存在的幕后故事。
3. 严禁使用任何部署环境标签字眼，严禁出现官话公文腔。

【多视角切入示范铁律（培养团队切入网感）】：
- 给出 3 个截然不同人设维度的切入示范（若话题核心为健康/生活/社会事件，3 个角色分别为：`泛健康生活`、`就医与避坑实操`、`家庭保障与政策`；若话题纯属 AI 科技热点，3 个角色分别为：`大众AI科普`、`工作生活实测`、`健康与效率延伸`）。
- 每个切口的 `title` 必须是 **14~22 字小红书高点击大白话标题**：首屏留悬念不泄底、有具体场景/人群/反常识冲突；**严禁出现“普通人先自查这3件事”、“从XX视角看”、“事件里的健康问题”、“科普一下”等万金油套话**！
- `rationale` 用一句话（24~48字）点透：**谁刷到会停 + 滑完能带走什么具体二阶干货**。

仅输出严格 JSON 对象（不要任何额外解释）：
{
  "one_liner": "18~38字列表一句话核心事实速览（直说发生了什么事，勿写空话）",
  "what_happened": "65~150字新闻前因后果：2~3句话讲清起因、核心事实/争议数字或专业结论",
  "public_focus": "35~80字大众讨论与情绪槽点：网友在评论区最关心、最害怕或吵得最凶的点在哪",
  "multi_angles": [
    {
      "role": "泛健康生活",
      "title": "14~22字小红书大白话标题",
      "rationale": "谁会停 + 交付什么具体可收藏增量"
    },
    {
      "role": "就医与避坑实操",
      "title": "14~22字小红书大白话标题",
      "rationale": "谁会停 + 交付什么具体可收藏增量"
    },
    {
      "role": "家庭保障与政策",
      "title": "14~22字小红书大白话标题",
      "rationale": "谁会停 + 交付什么具体可收藏增量"
    }
  ]
}"""


class _InflightSlot:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: dict | None = None


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_BY_SIG: dict[str, _InflightSlot] = {}
_ENRICH_RATE_LOCK = threading.Lock()
_ENRICH_USER_TIMESTAMPS: dict[int, list[float]] = {}
_SCHEMA_LOCK = threading.Lock()
_SCHEMA_INITIALIZED_PATHS: set[str] = set()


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


def extract_regions(title: str) -> set[str]:
    return {_CITY_TO_PROVINCE[m.group(0)] for m in _REGION_RE.finditer(title or "")}


def extract_quantified_nums(title: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for key, pat in _QUANTIFIED_NUM_PATTERNS:
        matches = {m.group(1) for m in pat.finditer(title or "")}
        if matches:
            out[key] = matches
    return out


def _core_cluster_features(title: str) -> tuple[str, set[str], set[str]]:
    """Return (cleaned_cjk_str, cjk_bigrams, distinctive_ascii_tokens) after stripping framing boilerplate."""
    norm = re.sub(r"\s+", " ", (title or "").strip()).lower()
    ascii_tokens = {
        tok for tok in re.findall(r"[a-z][a-z0-9_.-]{2,}", norm)
        if tok not in _GENERIC_ASCII_TOKENS and not tok.isdigit()
    }
    stripped = _CLUSTER_BOILERPLATE_RE.sub(" ", norm)
    # Also strip region names from bigram calculation so two unrelated events in the same province don't merge on province name
    stripped = _REGION_RE.sub(" ", stripped)
    cjk_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", stripped)
    bigrams: set[str] = set()
    for chunk in cjk_chunks:
        for i in range(len(chunk) - 1):
            bigrams.add(chunk[i : i + 2])
    compact_cjk = "".join(cjk_chunks)
    return compact_cjk, bigrams, ascii_tokens


def should_merge_into_cluster(centroid_title: str, candidate_title: str) -> bool:
    """Conservative centroid-anchored event equivalence check with region & number hard vetoes."""
    if not centroid_title or not candidate_title:
        return False
    if centroid_title.strip() == candidate_title.strip():
        return True

    # Hard Veto 1: Conflicting explicit provinces/cities (e.g. 湖南暴雪 vs 湖北暴雪)
    reg_a = extract_regions(centroid_title)
    reg_b = extract_regions(candidate_title)
    if reg_a and reg_b and not (reg_a & reg_b):
        return False

    # Hard Veto 2: Conflicting ages / batch numbers / earthquake magnitudes
    num_a = extract_quantified_nums(centroid_title)
    num_b = extract_quantified_nums(candidate_title)
    for k in num_a.keys() & num_b.keys():
        if not (num_a[k] & num_b[k]):
            return False

    cjk_a, bi_a, asc_a = _core_cluster_features(centroid_title)
    cjk_b, bi_b, asc_b = _core_cluster_features(candidate_title)

    # Rule A: Shared distinctive English/model proper noun (e.g. "skydive", "jepa", "astra", "codex")
    # Common big brands (e.g. "deepseek", "iphone") require >=2 shared CJK bigrams so distinct brand news won't collide.
    shared_asc = asc_a & asc_b
    if shared_asc:
        non_brand_asc = shared_asc - _BRAND_ASCII_TOKENS
        if non_brand_asc:
            longest_asc = max(len(t) for t in non_brand_asc)
            if longest_asc >= 5 or (longest_asc >= 3 and len(bi_a & bi_b) >= 1):
                return True
        elif len(bi_a & bi_b) >= 2:
            return True

    # Rule B: Shared >= 5-char contiguous non-boilerplate CJK core phrase (e.g. "肝功能正常", "还原碎纸文件", "抗炎三件套")
    if len(cjk_a) >= 5 and len(cjk_b) >= 5:
        match = SequenceMatcher(None, cjk_a, cjk_b).find_longest_match(0, len(cjk_a), 0, len(cjk_b))
        if match.size >= 5:
            return True
        if match.size == 4 and len(bi_a & bi_b) >= 4:
            return True

    # Rule C: High substantive CJK bigram Dice similarity
    if not bi_a or not bi_b:
        return False
    common = bi_a & bi_b
    if len(common) < 3:
        return False
    # If regions matched (e.g. 武汉暴雪 vs 湖北积雪), slightly lower bigram threshold is safe if core weather/action overlaps
    same_region_bonus = 0.06 if (reg_a and reg_b and (reg_a & reg_b)) else 0.0
    dice = (2.0 * len(common)) / (len(bi_a) + len(bi_b))
    return (dice + same_region_bonus) >= 0.56


def classify_theme(title: str, anchor: str = "", summary: str = "", primary_track: str = "") -> str:
    """Assign one of the 8 operational huddle themes (or social_life fallback)."""
    headline_text = f"{title} {anchor}".strip()
    # Check title + anchor first so broad summary mentions don't hijack primary theme
    for key, _label, pattern in THEME_DEFS:
        if key == "ai_tech" and primary_track in ("health", "insurance") and not AI_HEADLINE.search(title):
            continue
        if pattern.search(headline_text):
            return key
    if summary:
        for key, _label, pattern in THEME_DEFS:
            if pattern.search(summary[:180]):
                return key
    if primary_track == "insurance":
        return "policy_insurance"
    if primary_track == "ai":
        return "ai_tech"
    return "social_life"


def is_curated_noise(topic: dict) -> bool:
    """Filter out marketing slogans, pure entertainment/civil-dispute false hits, and low-rank evergreen fluff."""
    title = (topic.get("title") or "").strip()
    if not title:
        return True
    if HOTSPOT_NOISE_TITLE_RE.search(title):
        return True
    if OFF_TOPIC_ENTERTAINMENT_LEGAL_RE.search(title) and not HEALTH_ANCHOR_GUARD_RE.search(title):
        return True
    # Suppress pure evergreen Q&A fluff unless it is currently a top-6 hot discussion or carries an event marker
    best_rank = min((int(s.get("rank") or 30) for s in (topic.get("signals") or [])), default=30)
    if EVERGREEN_TITLE.search(title) and not EVENT_TITLE.search(title) and best_rank > 8:
        return True
    return False


_ANCHOR_PARTICLE_SPLIT_RE = re.compile(
    r"[的了是在有和与及被把将让给对向从到为真是非不也还却都就又或个只条场轮次更最很太挺里上中下前后内吗呢吧啊呀哦嘛哇]+"
)
_ANCHOR_GENERIC_WORDS = frozenset({
    "谣言", "真相", "热搜", "事件", "问题", "情况", "做法", "原因", "影响", "变化", "正式", "迎来", "时代",
})


def _extract_single_headline_anchors(headline: str) -> tuple[list[str], list[str], list[tuple[str, ...]]]:
    """Return (ascii_anchors, cjk_anchors, compound_groups) for a single headline."""
    _cjk_str, _bigrams, ascii_tokens = _core_cluster_features(headline)
    regions = list(extract_regions(headline))
    cleaned = _CLUSTER_BOILERPLATE_RE.sub(" ", headline or "")
    segs = [
        s for chunk in _ANCHOR_PARTICLE_SPLIT_RE.split(cleaned)
        for s in re.findall(r"[\u4e00-\u9fff]{2,}", chunk)
        if len(s) >= 2 and s not in _ANCHOR_GENERIC_WORDS
    ]
    compound_groups: list[tuple[str, ...]] = []
    for pseg in segs[:2]:
        if len(pseg) >= 4:
            grp = tuple(
                pseg[i : i + 2]
                for i in range(len(pseg) - 1)
                if pseg[i : i + 2] not in _ANCHOR_GENERIC_WORDS
            )
            if len(grp) >= 3:
                compound_groups.append(grp)

    cjk_anchors: list[str] = []
    for seg in segs:
        if len(seg) == 2:
            cjk_anchors.append(seg)
        else:
            for i in range(0, len(seg) - 1):
                bi = seg[i : i + 2]
                if bi not in _ANCHOR_GENERIC_WORDS:
                    cjk_anchors.append(bi)
    for r in regions:
        if r not in cjk_anchors:
            cjk_anchors.append(r)
    seen: set[str] = set()
    dedup_cjk: list[str] = []
    for item in cjk_anchors:
        if item not in seen:
            seen.add(item)
            dedup_cjk.append(item)
    return sorted(ascii_tokens), dedup_cjk[:10], compound_groups


def _matches_headline_anchor_spec(blob_lower: str, spec: tuple[list[str], list[str], list[tuple[str, ...]]]) -> bool:
    asc_anchors, cjk_anchors, compound_groups = spec
    if asc_anchors and not any(tok in blob_lower for tok in asc_anchors):
        return False
    if any(sum(1 for bi in grp if bi in blob_lower) < 2 for grp in compound_groups):
        return False
    if cjk_anchors:
        matched_cjk = sum(1 for tok in cjk_anchors if tok in blob_lower)
        if len(cjk_anchors) <= 2:
            required = len(cjk_anchors)
        elif len(cjk_anchors) <= 4:
            required = min(3, len(cjk_anchors) - 1)
        else:
            required = min(3, max(2, int(len(cjk_anchors) * 0.5)))
        if matched_cjk < required:
            return False
    return True


_DATE_YMD_RE = re.compile(
    r"(?<!\d)(199\d|20[0-3]\d)\s*[-/.年]\s*(1[0-2]|0?[1-9])(?:\s*[-/.月]\s*(3[01]|[12]\d|0?[1-9]))?(?!\d)"
)
_YEAR_ONLY_RE = re.compile(r"(?<!\d)(199\d|20[0-2]\d)\s*年")
_URL_YEAR_RE = re.compile(
    r"/(?:t)?(199\d|20[0-2]\d)(?:[-/_]?(1[0-2]|0[1-9])(?:[-/_]?(3[01]|[12]\d|0[1-9]))?)?(?=[/_.-]|$)"
)


def _probe_dates_status(
    text: str,
    *,
    curr_year: int,
    now_dt: datetime,
    cutoff_dt: datetime,
    mentioned_years: set[int],
    check_bare_year: bool = True,
) -> tuple[bool, bool]:
    """Return (has_stale_date, has_explicit_fresh_date) for a metadata string."""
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
    if check_bare_year and not has_stale:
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
    """Hard-drop stale years/dates (e.g. 2002-2025 archives when current year is 2026) and off-topic search hits."""
    if not hits:
        return []
    now_dt = datetime.fromtimestamp(reference_ts if reference_ts is not None else time.time(), SHANGHAI)
    curr_year = now_dt.year
    cutoff_dt = now_dt - timedelta(days=max_age_days)
    clean_headlines = [h.strip() for h in headlines if h and h.strip()]
    headline_blob = " ".join(clean_headlines)
    mentioned_years = {int(m.group(1)) for m in _YEAR_ONLY_RE.finditer(headline_blob)}

    headline_specs = [_extract_single_headline_anchors(h) for h in clean_headlines[:4]]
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

        # 1. Layered Temporal Freshness Check:
        #    a) pub_date, title, and url MUST NOT contain any stale year/date.
        #    b) If pub_date or url explicitly confirms a fresh recent date, DO NOT discard because body text
        #       references a historical record (e.g. "积雪突破2008年以来极值" or "继2015年版指南后").
        #    c) Only when explicit fresh publication date is absent, inspect content[:120] for stale dates.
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

        has_explicit_fresh_date = pub_fresh or url_fresh
        if not has_explicit_fresh_date:
            body_stale, _ = _probe_dates_status(
                content[:120],
                curr_year=curr_year,
                now_dt=now_dt,
                cutoff_dt=cutoff_dt,
                mentioned_years=mentioned_years,
            )
            if body_stale:
                continue

        # 2. Core entity Anchor Gate (Any-Headline matching across cluster variants + compound modifier guard)
        blob_lower = f"{title} {content}".lower()
        if headline_specs and not any(_matches_headline_anchor_spec(blob_lower, spec) for spec in headline_specs):
            continue

        valid.append({
            "title": title[:90] or "相关报道",
            "media": clean_env_labels(str(hit.get("media") or "公开报道").strip())[:28] or "公开报道",
            "content": content[:360],
            "url": url,
            "publish_date": clean_env_labels(pub_date)[:20],
        })

    return valid


def _fallback_multi_angles(title: str, anchor: str, theme_key: str) -> list[dict[str, str]]:
    """Deterministic multi-perspective discussion prompts when LLM is offline or headline-only."""
    clean_t = clean_env_labels(re.sub(r"[？?！!。]+$", "", title.strip()))
    short_t = clean_t[:16]
    hint = clean_env_labels(anchor)[:36] if anchor else f"围绕「{short_t}」引发的公众疑问"
    if theme_key == "ai_tech":
        return [
            {
                "role": "大众AI科普",
                "title": f"{short_t}到底改了啥？普通人能看懂的大白话拆解",
                "rationale": f"面向被技术名词劝退的大众读者，用生活类比讲清核心变化（{hint}）",
            },
            {
                "role": "工作生活实测",
                "title": f"实测{short_t}：真能省时间还是看个热闹？",
                "rationale": "面向想提效的职场人，对比真实可用场景与目前容易踩坑的边界",
            },
            {
                "role": "健康与效率延伸",
                "title": f"{short_t}热议背后：把省下的精力还给睡眠与生活",
                "rationale": "面向长期久坐盯屏人群，从工具变革延伸到工作节奏与身心减负",
            },
        ]
    return [
        {
            "role": "泛健康生活",
            "title": f"刷到「{short_t}」先别慌，日常最容易踩的误区在这",
            "rationale": f"面向刷到热搜担心中招的家庭读者，纠偏反直觉习惯并给出可执行替代做法（{hint}）",
        },
        {
            "role": "就医与避坑实操",
            "title": f"遇到{short_t}类似情况，先观察哪几点、挂什么科？",
            "rationale": "面向需要实操指引的家属，分清居家观察边界与去医院前要准备的关键信息",
        },
        {
            "role": "家庭保障与政策",
            "title": f"从{short_t}看医疗花费：医保和商业医疗险各自管哪段",
            "rationale": "面向关注看病成本的家庭，客观拆解目录内外报销规则与单据留存细节",
        },
    ]


def _make_cluster_sig(headlines: list[str], native_summary: str) -> str:
    raw = "|".join(sorted(h.strip()[:50] for h in headlines[:4])) + "||" + (native_summary or "").strip()[:120]
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _validate_briefing_llm_output(parsed: dict) -> None:
    for key in ("one_liner", "what_happened", "public_focus"):
        val = str(parsed.get(key) or "").strip()
        if len(val) < 10:
            raise LLMError(f"Briefing field {key} too short")
    angles = parsed.get("multi_angles")
    if not isinstance(angles, list):
        raise LLMError("Briefing multi_angles must be a list")
    valid_titles = [
        a for a in angles
        if isinstance(a, dict) and len(str(a.get("title") or "").strip()) >= 4
    ]
    if len(valid_titles) < 2:
        raise LLMError("Briefing multi_angles must contain at least 2 valid non-empty items")


def _build_first_sentence(text: str, max_len: int = 44) -> str:
    cleaned = clean_env_labels(re.sub(r"\s+", " ", (text or "").strip()))
    if not cleaned:
        return ""
    first = re.split(r"[。！？!?；;\n]", cleaned)[0].strip()
    if len(first) <= max_len:
        return first
    return first[: max_len - 1].rstrip("，,、 ") + "…"


def load_window_clusters(
    desk: EditorialDesk,
    *,
    snapshot_id: int | None = None,
    hours: int = 24,
    mode: BriefingMode = "curated",
    track_filter: BriefingTrack = "main",
    platform_filter: str | None = None,
) -> dict[str, Any]:
    """Load, filter, event-cluster, and theme-diversify topics for the selected window (pure fast SQLite reads)."""
    archive: HotspotArchive = desk.archive
    hours = max(1, min(int(hours or 24), 168))

    with archive.connect() as db:
        if snapshot_id is None:
            row = db.execute(
                "SELECT id, completed_at FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return {
                    "snapshot_id": None,
                    "scheduled_at": None,
                    "captured_at": None,
                    "hours": hours,
                    "mode": mode,
                    "track": track_filter,
                    "themes": [],
                    "items": [],
                    "total_clusters": 0,
                    "folded_count": 0,
                    "merged_duplicates_count": 0,
                }
            target_snap = int(row["id"])
            captured_at = row["completed_at"]
        else:
            row = db.execute(
                "SELECT id, completed_at FROM hourly_runs WHERE id = ? AND completed_at IS NOT NULL",
                (int(snapshot_id),),
            ).fetchone()
            if not row:
                raise HTTPException(404, "未找到对应小时快照")
            target_snap = int(row["id"])
            captured_at = row["completed_at"]

        period_start = target_snap - (hours - 1) * HOUR
        lookback = period_start - 2 * HOUR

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
            return {
                "snapshot_id": target_snap,
                "scheduled_at": iso(target_snap),
                "captured_at": iso(captured_at),
                "hours": hours,
                "mode": mode,
                "track": track_filter,
                "themes": [],
                "items": [],
                "total_clusters": 0,
                "folded_count": 0,
                "merged_duplicates_count": 0,
            }

        tid_json = json.dumps(sorted(in_window_tids))

        # Optional Stage-1 AI evaluation metadata if table exists
        ai_eval_by_tid: dict[int, dict] = {}
        has_eval_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_evaluated_topics'"
        ).fetchone()
        if has_eval_table:
            for r in db.execute(
                "SELECT * FROM desk_ai_evaluated_topics WHERE topic_id IN (SELECT value FROM json_each(?))",
                (tid_json,),
            ).fetchall():
                ai_eval_by_tid[int(r["topic_id"])] = dict(r)

        # Cached news background briefings
        briefings_by_tid: dict[int, dict] = {}
        has_briefing_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_topic_briefings'"
        ).fetchone()
        if has_briefing_table:
            for r in db.execute(
                "SELECT * FROM desk_topic_briefings WHERE topic_id IN (SELECT value FROM json_each(?))",
                (tid_json,),
            ).fetchall():
                briefings_by_tid[int(r["topic_id"])] = dict(r)

        # Existing Grok/GLM angles for claim & matrix assignment compatibility
        grok_angles_by_tid: dict[int, list[dict]] = {}
        for tr in ("health", "insurance", "ai"):
            for tid, grp in archive._topic_inference_groups(db, in_window_tids, target_snap, tr, limit=60).items():
                grok_angles_by_tid.setdefault(int(tid), []).extend(grp)

    # Build raw topic observations
    observations: dict[int, dict[int, dict[str, dict]]] = {}
    best_native_summary: dict[int, tuple[str, str]] = {}  # tid -> (platform_label, summary_text)
    all_titles_by_tid: dict[int, list[dict]] = {}

    for r in entry_rows:
        tid = int(r["topic_id"])
        if tid not in in_window_tids:
            continue
        snap = int(r["snapshot_id"])
        plat = r["platform"]
        row_d = dict(r)
        observations.setdefault(tid, {}).setdefault(snap, {}).setdefault(plat, row_d)
        if snap >= period_start:
            summ = clean_env_labels((r["summary"] or "").strip())
            if summ and len(summ) > len(best_native_summary.get(tid, ("", ""))[1]):
                best_native_summary[tid] = (r["label"] or plat, summ)
            t_clean = clean_env_labels(r["title"].strip())
            existing_titles = all_titles_by_tid.setdefault(tid, [])
            if not any(x["platform"] == plat and x["title"] == t_clean for x in existing_titles):
                existing_titles.append({
                    "platform": plat,
                    "label": r["label"] or plat,
                    "rank": int(r["rank"]),
                    "title": t_clean,
                    "url": sanitize_external_url(r["url"]),
                    "snapshot_id": snap,
                })

    raw_topics: list[dict] = []
    for tid, obs in observations.items():
        in_period_snaps = [s for s in obs if s >= period_start]
        if not in_period_snaps:
            continue
        last_seen = max(in_period_snaps)
        in_board = last_seen == target_snap
        signals = sorted(obs[last_seen].values(), key=lambda s: int(s["rank"]))

        # Compute momentum & heat score identically to HotspotArchive.spotlight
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

        eval_row = ai_eval_by_tid.get(tid)
        titles_list = [s["title"] for s in signals]
        rule_tracks: list[str] = []
        for tr in ("health", "insurance", "ai"):
            if headline_directions(titles_list, tr):
                rule_tracks.append(tr)
        inferred_theme = classify_theme(signals[0]["title"], "", best_native_summary.get(tid, ("", ""))[1], "")
        if inferred_theme == "policy_insurance" and "insurance" not in rule_tracks:
            rule_tracks.append("insurance")
        elif inferred_theme == "ai_tech" and "ai" not in rule_tracks:
            rule_tracks.append("ai")
        elif inferred_theme not in ("social_life", "policy_insurance", "ai_tech") and "health" not in rule_tracks:
            rule_tracks.append("health")

        eval_tracks: list[str] = []
        ai_eligible: bool | None = None
        anchor = ""
        if eval_row is not None:
            ai_eligible = bool(eval_row.get("eligible"))
            anchor = clean_env_labels(str(eval_row.get("anchor") or "").strip())
            if ai_eligible:
                for tr in json.loads(eval_row.get("tracks_json") or "[]"):
                    if tr in ("health", "insurance", "ai") and tr not in eval_tracks:
                        eval_tracks.append(tr)

        g_angles = grok_angles_by_tid.get(tid, [])
        angle_tracks = list(dict.fromkeys(a.get("track") for a in g_angles if a.get("track") in ("health", "insurance", "ai")))
        merged_tracks = list(dict.fromkeys([*eval_tracks, *angle_tracks, *rule_tracks]))

        native_plat, native_sum = best_native_summary.get(tid, ("", ""))
        raw_topics.append({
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
            "headline_variants": all_titles_by_tid.get(tid, []),
            "native_summary": native_sum,
            "native_summary_source": native_plat,
            "ai_eligible": ai_eligible,
            "anchor": anchor,
            "tracks": merged_tracks,
            "grok_angles": g_angles,
        })

    # Filter according to mode & track_filter
    filtered_raw: list[dict] = []
    for item in raw_topics:
        if mode == "curated":
            if is_curated_noise(item):
                continue
            # If AI explicitly rejected this topic AND it has no manual/external Grok angles, respect rejection
            if item["ai_eligible"] is False and not any(
                not str(a.get("run_id") or "").startswith("glm-") for a in item["grok_angles"]
            ):
                continue
            # Must match at least one domain track (via AI evaluation, Grok angles, or editorial headline rules)
            if not item["tracks"]:
                continue
            if track_filter == "main" and not any(t in ("health", "insurance") for t in item["tracks"]):
                continue
            if track_filter in ("health", "insurance", "ai") and track_filter not in item["tracks"]:
                continue
        else:
            # raw_top mode: unfiltered cross-platform board view (optional track filter only if explicitly specific)
            if track_filter in ("health", "insurance", "ai") and track_filter not in item["tracks"]:
                continue
        filtered_raw.append(item)

    # Sort by heat descending before centroid-anchored event clustering
    filtered_raw.sort(key=lambda t: (-float(t["heat_score"]), -int(t["in_board"]), int(t["best_rank"]), int(t["topic_id"])))

    clusters: list[dict] = []
    merged_duplicates_count = 0

    for cand in filtered_raw:
        matched_cluster: dict | None = None
        for cl in clusters:
            if should_merge_into_cluster(cl["title"], cand["title"]):
                matched_cluster = cl
                break
        if matched_cluster is None:
            clusters.append({
                "primary_topic_id": cand["topic_id"],
                "member_topic_ids": [cand["topic_id"]],
                "title": cand["title"],
                "heat_score": cand["heat_score"],
                "in_board": cand["in_board"],
                "last_seen": cand["last_seen"],
                "last_seen_at": cand["last_seen_at"],
                "best_rank": cand["best_rank"],
                "rising": list(cand["rising"]),
                "signals": list(cand["signals"]),
                "headline_variants": list(cand["headline_variants"]),
                "native_summary": cand["native_summary"],
                "native_summary_source": cand["native_summary_source"],
                "anchor": cand["anchor"],
                "tracks": list(cand["tracks"]),
                "grok_angles": list(cand["grok_angles"]),
            })
        else:
            merged_duplicates_count += 1
            matched_cluster["member_topic_ids"].append(cand["topic_id"])
            matched_cluster["in_board"] = matched_cluster["in_board"] or cand["in_board"]
            if cand["last_seen"] > matched_cluster["last_seen"]:
                matched_cluster["last_seen"] = cand["last_seen"]
                matched_cluster["last_seen_at"] = cand["last_seen_at"]
            matched_cluster["best_rank"] = min(matched_cluster["best_rank"], cand["best_rank"])
            # Boost cluster heat mildly when corroborated across separate board entries without double-counting same platform
            existing_plats = {s["platform"] for s in matched_cluster["signals"]}
            for sig in cand["signals"]:
                if sig["platform"] not in existing_plats:
                    matched_cluster["signals"].append(sig)
                    existing_plats.add(sig["platform"])
            matched_cluster["signals"].sort(key=lambda s: int(s["rank"]))
            for r_item in cand["rising"]:
                if not any(x["platform"] == r_item["platform"] for x in matched_cluster["rising"]):
                    matched_cluster["rising"].append(r_item)
            for hv in cand["headline_variants"]:
                if not any(x["platform"] == hv["platform"] and x["title"] == hv["title"] for x in matched_cluster["headline_variants"]):
                    matched_cluster["headline_variants"].append(hv)
            # Share longest native summary across merged topics (e.g. Zhihu 500-char excerpt enriches Weibo short title!)
            if len(cand["native_summary"]) > len(matched_cluster["native_summary"]):
                matched_cluster["native_summary"] = cand["native_summary"]
                matched_cluster["native_summary_source"] = cand["native_summary_source"]
            if not matched_cluster["anchor"] and cand["anchor"]:
                matched_cluster["anchor"] = cand["anchor"]
            for tr in cand["tracks"]:
                if tr not in matched_cluster["tracks"]:
                    matched_cluster["tracks"].append(tr)
            seen_ang = {(a.get("run_id"), a.get("result_index"), a.get("topic_id")) for a in matched_cluster["grok_angles"]}
            for ga in cand["grok_angles"]:
                key = (ga.get("run_id"), ga.get("result_index"), ga.get("topic_id"))
                if key not in seen_ang:
                    seen_ang.add(key)
                    matched_cluster["grok_angles"].append(ga)

    if mode == "raw_top":
        clusters = clusters[:30]

    # Attach theme classification & cached/instant briefing fields
    now_ts = time.time()
    enriched_clusters: list[dict] = []
    for cl in clusters:
        primary_tr = cl["tracks"][0] if cl["tracks"] else ""
        theme_key = classify_theme(cl["title"], cl["anchor"], cl["native_summary"], primary_tr)

        # Look up cached briefing on primary or any merged member topic_id
        cached_row: dict | None = None
        for mtid in cl["member_topic_ids"]:
            cand_b = briefings_by_tid.get(mtid)
            if cand_b is not None:
                if cached_row is None or float(cand_b["updated_at"]) > float(cached_row["updated_at"]):
                    cached_row = cand_b

        # Order platform_headlines nicely (best rank per platform, up to 6)
        variants_sorted = sorted(cl["headline_variants"], key=lambda x: (-int(x["snapshot_id"]), int(x["rank"])))
        platform_headlines: list[dict] = []
        seen_ph: set[tuple[str, str]] = set()
        for hv in variants_sorted:
            ph_key = (hv["platform"], hv["title"])
            if ph_key in seen_ph:
                continue
            seen_ph.add(ph_key)
            platform_headlines.append({
                "platform": hv["platform"],
                "label": hv["label"],
                "rank": hv["rank"],
                "title": hv["title"],
                "url": hv["url"],
            })
            if len(platform_headlines) >= 6:
                break

        briefing_ready = False
        needs_enrich = True
        source_status = "pending"
        one_liner = ""
        what_happened = ""
        public_focus = ""
        multi_angles: list[dict] = []
        sources: list[dict] = []

        if cached_row is not None:
            st = cached_row["source_status"]
            age_sec = max(0.0, now_ts - float(cached_row["updated_at"]))
            # Retry degraded_retryable after 10 min, headline_only after 20 min if still hot
            retry_expired = (
                (st == "degraded_retryable" and age_sec >= 600)
                or (st == "headline_only" and age_sec >= 1200 and len(cl["native_summary"]) >= 50)
                or (st == "headline_only" and age_sec >= 1800)
            )
            source_status = st
            one_liner = clean_env_labels(cached_row["one_liner"])
            what_happened = clean_env_labels(cached_row["what_happened"])
            public_focus = clean_env_labels(cached_row["public_focus"])
            try:
                multi_angles = json.loads(cached_row["multi_angles_json"] or "[]")
            except Exception:
                multi_angles = []
            try:
                sources = json.loads(cached_row["sources_json"] or "[]")
            except Exception:
                sources = []
            briefing_ready = st in ("native_summary", "web_verified") or (st == "headline_only" and not retry_expired)
            needs_enrich = not briefing_ready

        # Instant zero-latency preview fallback before LLM enrichment runs
        if not one_liner:
            if cl["native_summary"]:
                one_liner = _build_first_sentence(cl["native_summary"], 46)
            elif cl["anchor"]:
                one_liner = _build_first_sentence(cl["anchor"], 46)
            elif len(platform_headlines) > 1:
                alt = next((p["title"] for p in platform_headlines if p["title"] != cl["title"]), "")
                if alt:
                    one_liner = f"多平台热议：亦称「{alt[:34]}」"

        if not what_happened and cl["native_summary"]:
            what_happened = cl["native_summary"][:220]
            if not sources and cl["native_summary_source"]:
                first_url = next((s["url"] for s in cl["signals"] if s["url"]), "")
                sources = [{"media": f"{cl['native_summary_source']}原榜导语", "title": cl["title"], "url": first_url}]

        if not multi_angles:
            multi_angles = _fallback_multi_angles(cl["title"], cl["anchor"], theme_key)

        enriched_clusters.append({
            "topic_id": cl["primary_topic_id"],
            "member_topic_ids": cl["member_topic_ids"],
            "merged_count": len(cl["member_topic_ids"]),
            "title": cl["title"],
            "theme_key": theme_key,
            "theme_label": THEME_LABELS.get(theme_key, "民生与生活延伸"),
            "tracks": cl["tracks"],
            "heat_score": cl["heat_score"],
            "in_board": cl["in_board"],
            "last_seen_at": cl["last_seen_at"],
            "best_rank": cl["best_rank"],
            "rising": cl["rising"],
            "signals": cl["signals"],
            "platform_headlines": platform_headlines,
            "one_liner": one_liner,
            "what_happened": what_happened,
            "public_focus": public_focus,
            "multi_angles": multi_angles,
            "sources": sources,
            "source_status": source_status,
            "briefing_ready": briefing_ready,
            "needs_enrich": needs_enrich,
            "grok_angles": cl["grok_angles"],
            "folded_peers": [],
        })

    # Theme statistics & diversity folding (cap each theme at MAX_VISIBLE_PER_THEME in curated overview)
    theme_counts: dict[str, dict[str, Any]] = {}
    visible_items: list[dict] = []
    theme_second_card: dict[str, dict] = {}
    folded_count = 0

    for item in enriched_clusters:
        tk = item["theme_key"]
        stat = theme_counts.setdefault(tk, {
            "theme_key": tk,
            "theme_label": item["theme_label"],
            "total": 0,
            "visible": 0,
            "folded": 0,
        })
        stat["total"] += 1

        if mode == "curated" and stat["visible"] >= MAX_VISIBLE_PER_THEME:
            stat["folded"] += 1
            folded_count += 1
            anchor_card = theme_second_card.get(tk)
            if anchor_card is not None:
                anchor_card["folded_peers"].append(item)
            else:
                visible_items.append(item)
        else:
            stat["visible"] += 1
            visible_items.append(item)
            if stat["visible"] == MAX_VISIBLE_PER_THEME:
                theme_second_card[tk] = item

    themes_summary = sorted(theme_counts.values(), key=lambda x: (-x["total"], x["theme_key"]))

    return {
        "snapshot_id": target_snap,
        "scheduled_at": iso(target_snap),
        "captured_at": iso(captured_at),
        "hours": hours,
        "mode": mode,
        "track": track_filter,
        "themes": themes_summary,
        "items": visible_items,
        "total_clusters": len(enriched_clusters),
        "folded_count": folded_count,
        "merged_duplicates_count": merged_duplicates_count,
    }


def _find_cluster_for_topic(
    desk: EditorialDesk,
    topic_id: int,
    snapshot_id: int | None,
    hours: int = 24,
) -> tuple[int, dict] | None:
    """Locate the event cluster containing topic_id (checks curated first, then raw_top across window)."""
    for mode in ("curated", "raw_top"):
        data = load_window_clusters(desk, snapshot_id=snapshot_id, hours=hours, mode=mode, track_filter="all")
        snap = data["snapshot_id"]
        if not snap:
            return None
        for card in data["items"]:
            if topic_id in card["member_topic_ids"]:
                return snap, card
            for peer in card.get("folded_peers") or []:
                if topic_id in peer["member_topic_ids"]:
                    return snap, peer
    # Direct single-topic fallback from hourly_entries if outside top 30 raw_top
    with desk.archive.connect() as db:
        rows = db.execute("""
            SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.url, e.summary, s.label
            FROM hourly_entries e
            JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
            WHERE e.topic_id = ? AND (? IS NULL OR e.snapshot_id <= ?)
            ORDER BY e.snapshot_id DESC, e.rank ASC LIMIT 12
        """, (topic_id, snapshot_id, snapshot_id)).fetchall()
    if not rows:
        return None
    latest_snap = int(rows[0]["snapshot_id"])
    native_sum = ""
    native_src = ""
    headlines = []
    signals = []
    seen_p = set()
    for r in rows:
        s_txt = clean_env_labels((r["summary"] or "").strip())
        if len(s_txt) > len(native_sum):
            native_sum = s_txt
            native_src = r["label"] or r["platform"]
        t_clean = clean_env_labels(r["title"].strip())
        if r["platform"] not in seen_p:
            seen_p.add(r["platform"])
            signals.append({
                "platform": r["platform"],
                "label": r["label"] or r["platform"],
                "rank": int(r["rank"]),
                "title": t_clean,
                "url": sanitize_external_url(r["url"]),
            })
        if not any(h["title"] == t_clean and h["platform"] == r["platform"] for h in headlines):
            headlines.append({
                "platform": r["platform"],
                "label": r["label"] or r["platform"],
                "rank": int(r["rank"]),
                "title": t_clean,
                "url": sanitize_external_url(r["url"]),
            })
    theme_key = classify_theme(signals[0]["title"], "", native_sum, "")
    return latest_snap, {
        "topic_id": topic_id,
        "member_topic_ids": [topic_id],
        "title": signals[0]["title"],
        "theme_key": theme_key,
        "theme_label": THEME_LABELS.get(theme_key, "民生与生活延伸"),
        "signals": signals,
        "platform_headlines": headlines[:6],
        "one_liner": _build_first_sentence(native_sum, 46),
        "what_happened": native_sum[:220],
        "public_focus": "",
        "multi_angles": _fallback_multi_angles(signals[0]["title"], "", theme_key),
        "sources": [],
    }


def enrich_topic_cluster(
    desk: EditorialDesk,
    topic_id: int,
    *,
    snapshot_id: int | None = None,
    hours: int = 24,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Three-phase lock-free news background enrichment with Singleflight & strict anti-hallucination guardrails."""
    ensure_hotspot_briefing_schema(desk)

    # Phase 1: Short read-only DB lookup of the full event cluster (gathers all member_topic_ids & native summaries)
    located = _find_cluster_for_topic(desk, topic_id, snapshot_id, hours=hours)
    if located is None:
        raise HTTPException(404, "未找到该热点话题")
    ref_snap, cluster = located
    member_tids: list[int] = sorted(set(int(x) for x in cluster["member_topic_ids"]))

    # Gather longest native summary & anchor across all member_topic_ids
    with desk.archive.connect() as db:
        tid_json = json.dumps(member_tids)
        sum_rows = db.execute("""
            SELECT e.platform, s.label, e.title, e.summary, e.url
            FROM hourly_entries e
            JOIN hourly_sources s ON s.snapshot_id = e.snapshot_id AND s.platform = e.platform
            WHERE e.topic_id IN (SELECT value FROM json_each(?))
              AND e.snapshot_id BETWEEN ? AND ?
              AND LENGTH(TRIM(e.summary)) > 0
            ORDER BY LENGTH(e.summary) DESC, e.snapshot_id DESC
            LIMIT 4
        """, (tid_json, ref_snap - max(hours, 24) * HOUR, ref_snap)).fetchall()

        anchor_text = ""
        has_eval = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_evaluated_topics'"
        ).fetchone()
        if has_eval:
            arow = db.execute(
                "SELECT anchor FROM desk_ai_evaluated_topics WHERE topic_id IN (SELECT value FROM json_each(?)) AND LENGTH(anchor) > 0 LIMIT 1",
                (tid_json,),
            ).fetchone()
            if arow:
                anchor_text = clean_env_labels(str(arow["anchor"] or "").strip())

        if not force_refresh:
            existing = db.execute("""
                SELECT * FROM desk_topic_briefings
                WHERE topic_id IN (SELECT value FROM json_each(?))
                ORDER BY updated_at DESC LIMIT 1
            """, (tid_json,)).fetchone()
            if existing is not None:
                st = existing["source_status"]
                age = max(0.0, time.time() - float(existing["updated_at"]))
                if st in ("native_summary", "web_verified") or (st == "headline_only" and age < 1200) or (st == "degraded_retryable" and age < 600):
                    return _format_briefing_response(cluster, dict(existing))

    headlines = [h["title"] for h in (cluster.get("platform_headlines") or []) if h.get("title")] or [cluster["title"]]
    native_snippets: list[dict[str, str]] = []
    for sr in sum_rows:
        cleaned_s = clean_env_labels(re.sub(r"\s+", " ", (sr["summary"] or "").strip()))
        if cleaned_s and not any(cleaned_s[:30] in x["content"] for x in native_snippets):
            native_snippets.append({
                "media": f"{sr['label'] or sr['platform']}热榜导语",
                "title": clean_env_labels(sr["title"].strip()),
                "content": cleaned_s[:600],
                "url": sanitize_external_url(sr["url"]),
            })

    native_combined_len = sum(len(x["content"]) for x in native_snippets)
    sig = _make_cluster_sig(headlines, native_snippets[0]["content"] if native_snippets else "")

    # Singleflight coordination across concurrent huddle viewers & background prewarmer
    is_leader = False
    with _INFLIGHT_LOCK:
        slot = _INFLIGHT_BY_SIG.get(sig)
        if slot is None:
            slot = _InflightSlot()
            _INFLIGHT_BY_SIG[sig] = slot
            is_leader = True

    if not is_leader:
        completed = slot.event.wait(timeout=20.0)
        if completed and slot.result is not None:
            return {**slot.result, "topic_id": cluster["topic_id"], "member_topic_ids": member_tids}
        # Follower timeout: NEVER stampede into duplicate web_search + LLM calls
        return {
            "topic_id": cluster["topic_id"],
            "member_topic_ids": member_tids,
            "theme_key": cluster["theme_key"],
            "theme_label": cluster["theme_label"],
            "one_liner": cluster.get("one_liner") or _build_first_sentence(anchor_text, 44),
            "what_happened": cluster.get("what_happened") or "正在检索并核实最新报道详情，请稍候几秒再试…",
            "public_focus": cluster.get("public_focus") or "",
            "multi_angles": cluster.get("multi_angles") or _fallback_multi_angles(cluster["title"], anchor_text, cluster["theme_key"]),
            "sources": cluster.get("sources") or [],
            "source_status": "pending",
            "briefing_ready": False,
        }

    # Phase 2: Lock-free network search & LLM summarization
    try:
        web_hits: list[dict] = []
        # Query live web search whenever native summary is short (< 80 chars) or force_refresh requested
        if web_search_enabled() and (native_combined_len < 80 or force_refresh):
            # Pick the most informative headline (prefer longer descriptive headline over cryptic 6-char tag)
            best_query_title = max(headlines, key=lambda h: min(len(h), 38))
            raw_hits = zhipu_web_search(best_query_title[:62], count=5, timeout=4.8)
            web_hits = filter_fresh_event_snippets(raw_hits, headlines, reference_ts=time.time())
            # If longest title was a question that missed, try primary title once if different
            if not web_hits and cluster["title"] != best_query_title:
                raw_hits2 = zhipu_web_search(cluster["title"][:62], count=5, timeout=4.5)
                web_hits = filter_fresh_event_snippets(raw_hits2, headlines, reference_ts=time.time())

        sources_out: list[dict[str, str]] = []
        seen_src: set[str] = set()
        for item in [*native_snippets, *web_hits]:
            s_key = item["url"] or f"{item['media']}:{item['title']}"
            if s_key in seen_src:
                continue
            seen_src.add(s_key)
            sources_out.append({
                "media": item["media"][:28],
                "title": item["title"][:80],
                "url": item["url"],
            })
            if len(sources_out) >= 4:
                break

        has_solid_evidence = (native_combined_len >= 45) or (len(web_hits) >= 1)
        theme_key = cluster["theme_key"]
        fallback_angles = _fallback_multi_angles(cluster["title"], anchor_text, theme_key)

        if not has_solid_evidence:
            # Zero-Hallucination Circuit Breaker: DO NOT call LLM to invent fake news stories from a bare headline!
            short_native = native_snippets[0]["content"] if native_snippets else ""
            one_liner = (
                _build_first_sentence(short_native, 44)
                or _build_first_sentence(anchor_text, 44)
                or "热榜新上词条，暂未检出权威媒体详讯"
            )
            what_happened = (
                short_native
                if len(short_native) >= 18
                else "该词条刚冲上平台热榜，原榜仅提供标题，且暂未检索到匹配的近期权威报道详讯。为避免拼凑失实背景，建议点击下方原榜链接查看实时动态。"
            )
            public_focus = (
                f"话题切入提示：{anchor_text}"
                if anchor_text
                else f"建议围绕「{cluster['title']}」在各平台的实时评论区观察读者真实疑问后再切入。"
            )
            record = {
                "cluster_sig": sig,
                "theme_key": theme_key,
                "one_liner": one_liner,
                "what_happened": what_happened,
                "public_focus": public_focus,
                "multi_angles": fallback_angles,
                "sources": sources_out,
                "source_status": "headline_only",
                "model": "",
                "updated_at": time.time(),
            }
        elif not llm_config():
            # Offline deterministic extraction from real native/web evidence (used in local unit tests without API key)
            combined_text = " ".join(x["content"] for x in [*native_snippets, *web_hits]).strip()
            record = {
                "cluster_sig": sig,
                "theme_key": theme_key,
                "one_liner": _build_first_sentence(combined_text, 44) or cluster["title"][:38],
                "what_happened": combined_text[:180],
                "public_focus": anchor_text or f"公众重点关注「{cluster['title'][:22]}」背后的实操应对与避坑细节。",
                "multi_angles": fallback_angles,
                "sources": sources_out,
                "source_status": "web_verified" if web_hits else "native_summary",
                "model": "offline-extractive",
                "updated_at": time.time(),
            }
        else:
            llm_payload = {
                "primary_title": cluster["title"],
                "theme": cluster["theme_label"],
                "platform_headlines": [
                    f"{h['label']} #{h['rank']}：{h['title']}" for h in (cluster.get("platform_headlines") or [])[:5]
                ],
                "native_board_summaries": [
                    {"source": s["media"], "excerpt": s["content"][:450]} for s in native_snippets[:2]
                ],
                "verified_recent_news": [
                    {
                        "media": w["media"],
                        "title": w["title"],
                        "publish_date": w.get("publish_date", ""),
                        "snippet": w["content"][:320],
                    }
                    for w in web_hits[:4]
                ],
            }
            try:
                parsed, used_model = call_llm_json(
                    BRIEFING_SYSTEM_PROMPT,
                    llm_payload,
                    max_tokens=1400,
                    timeout=18,
                    thinking=False,
                    reasoning_effort="minimal",
                    required_keys=("one_liner", "what_happened", "public_focus", "multi_angles"),
                    validator=_validate_briefing_llm_output,
                    purpose="hotspot_briefing_enrich",
                )
                clean_angles: list[dict[str, str]] = []
                for ang in (parsed.get("multi_angles") or [])[:3]:
                    if not isinstance(ang, dict):
                        continue
                    a_title = clean_env_labels(str(ang.get("title") or "").strip()).strip("《》\"'“”")[:36]
                    a_role = clean_env_labels(str(ang.get("role") or "切入视角").strip())[:16]
                    a_rat = clean_env_labels(str(ang.get("rationale") or "").strip())[:110]
                    if a_title:
                        clean_angles.append({"role": a_role, "title": a_title, "rationale": a_rat})
                if len(clean_angles) < 2:
                    clean_angles = fallback_angles

                record = {
                    "cluster_sig": sig,
                    "theme_key": theme_key,
                    "one_liner": clean_env_labels(str(parsed["one_liner"]).strip())[:60],
                    "what_happened": clean_env_labels(str(parsed["what_happened"]).strip())[:280],
                    "public_focus": clean_env_labels(str(parsed["public_focus"]).strip())[:180],
                    "multi_angles": clean_angles,
                    "sources": sources_out,
                    "source_status": "web_verified" if web_hits else "native_summary",
                    "model": used_model,
                    "updated_at": time.time(),
                }
            except (LLMError, ContentSafetyFilterError) as err:
                LOGGER.warning("Hotspot briefing LLM degraded gracefully for topic_id=%s: %s", topic_id, err)
                combined_text = " ".join(x["content"] for x in [*native_snippets, *web_hits]).strip()
                record = {
                    "cluster_sig": sig,
                    "theme_key": theme_key,
                    "one_liner": _build_first_sentence(combined_text, 44) or _build_first_sentence(anchor_text, 44),
                    "what_happened": combined_text[:200] or "已获取基础热榜线索，结构化提炼稍后自动重试。",
                    "public_focus": anchor_text or f"围绕「{cluster['title'][:22]}」的现实影响与应对讨论。",
                    "multi_angles": fallback_angles,
                    "sources": sources_out,
                    "source_status": "degraded_retryable",
                    "model": "",
                    "updated_at": time.time(),
                }

        # Phase 3: Short atomic write to desk_topic_briefings across all member_topic_ids in this event cluster
        angles_encoded = json.dumps(record["multi_angles"], ensure_ascii=False)
        sources_encoded = json.dumps(record["sources"], ensure_ascii=False)
        with desk.write() as db:
            db.executemany("""
                INSERT INTO desk_topic_briefings(
                    topic_id, cluster_sig, theme_key, one_liner, what_happened, public_focus,
                    multi_angles_json, sources_json, source_status, model, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(topic_id) DO UPDATE SET
                    cluster_sig = excluded.cluster_sig,
                    theme_key = excluded.theme_key,
                    one_liner = excluded.one_liner,
                    what_happened = excluded.what_happened,
                    public_focus = excluded.public_focus,
                    multi_angles_json = excluded.multi_angles_json,
                    sources_json = excluded.sources_json,
                    source_status = excluded.source_status,
                    model = excluded.model,
                    updated_at = excluded.updated_at
            """, [
                (
                    mtid,
                    record["cluster_sig"],
                    record["theme_key"],
                    record["one_liner"],
                    record["what_happened"],
                    record["public_focus"],
                    angles_encoded,
                    sources_encoded,
                    record["source_status"],
                    record["model"],
                    record["updated_at"],
                )
                for mtid in member_tids
            ])

        resp = {
            "topic_id": cluster["topic_id"],
            "member_topic_ids": member_tids,
            "theme_key": record["theme_key"],
            "theme_label": THEME_LABELS.get(record["theme_key"], "民生与生活延伸"),
            "one_liner": record["one_liner"],
            "what_happened": record["what_happened"],
            "public_focus": record["public_focus"],
            "multi_angles": record["multi_angles"],
            "sources": record["sources"],
            "source_status": record["source_status"],
            "briefing_ready": record["source_status"] in ("native_summary", "web_verified", "headline_only"),
        }
        slot.result = resp
        return resp
    finally:
        slot.event.set()
        with _INFLIGHT_LOCK:
            _INFLIGHT_BY_SIG.pop(sig, None)


def _format_briefing_response(cluster: dict, row: dict) -> dict[str, Any]:
    try:
        angles = json.loads(row.get("multi_angles_json") or "[]")
    except Exception:
        angles = []
    try:
        sources = json.loads(row.get("sources_json") or "[]")
    except Exception:
        sources = []
    tk = row.get("theme_key") or cluster["theme_key"]
    return {
        "topic_id": cluster["topic_id"],
        "member_topic_ids": cluster["member_topic_ids"],
        "theme_key": tk,
        "theme_label": THEME_LABELS.get(tk, "民生与生活延伸"),
        "one_liner": clean_env_labels(row.get("one_liner") or ""),
        "what_happened": clean_env_labels(row.get("what_happened") or ""),
        "public_focus": clean_env_labels(row.get("public_focus") or ""),
        "multi_angles": angles or cluster.get("multi_angles") or [],
        "sources": sources,
        "source_status": row.get("source_status") or "headline_only",
        "briefing_ready": True,
    }


def prewarm_top_briefings(desk: EditorialDesk, stop: Any = None, *, limit: int = 12) -> dict[str, int]:
    """Incrementally prewarm top curated event cards after hourly snapshot (checks stop.is_set() before each item)."""
    if not llm_config() and not web_search_enabled():
        return {"checked": 0, "enriched": 0}
    ensure_hotspot_briefing_schema(desk)
    overview = load_window_clusters(desk, hours=24, mode="curated", track_filter="main")
    snap_id = overview.get("snapshot_id")
    if not snap_id:
        return {"checked": 0, "enriched": 0}

    candidates = [item for item in overview["items"] if item.get("needs_enrich")][: max(1, min(limit, 16))]
    enriched_count = 0
    for idx, item in enumerate(candidates):
        if stop is not None and stop.is_set():
            break
        try:
            res = enrich_topic_cluster(desk, int(item["topic_id"]), snapshot_id=snap_id, hours=24)
            if res.get("source_status") in ("native_summary", "web_verified", "headline_only"):
                enriched_count += 1
        except Exception:
            LOGGER.warning("Background briefing prewarm skipped topic_id=%s", item.get("topic_id"), exc_info=True)
    return {"checked": len(candidates), "enriched": enriched_count}


class BriefingEnrichInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: int | None = Field(default=None, gt=0, le=253402300799)
    hours: int = Field(default=24, ge=1, le=168)
    force_refresh: bool = False


def _check_enrich_rate_limit(actor_id: int, *, force_refresh: bool) -> None:
    now = time.time()
    cap = 12 if force_refresh else 45
    with _ENRICH_RATE_LOCK:
        bucket = [t for t in _ENRICH_USER_TIMESTAMPS.get(actor_id, []) if now - t < 60.0]
        if len(bucket) >= cap:
            raise HTTPException(429, "背景刷新请求过于频繁，请稍候片刻再试")
        bucket.append(now)
        _ENRICH_USER_TIMESTAMPS[actor_id] = bucket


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
        return load_window_clusters(
            desk,
            snapshot_id=snapshot_id,
            hours=hours,
            mode=mode,
            track_filter=track,
            platform_filter=platform,
        )

    @router.post("/{topic_id}/enrich")
    def enrich_hotspot_briefing(
        topic_id: PositiveTopicId,
        body: BriefingEnrichInput | None = None,
        actor: dict = Depends(admin_dep),
    ):
        params = body or BriefingEnrichInput()
        _check_enrich_rate_limit(int(actor["id"]), force_refresh=params.force_refresh)
        return enrich_topic_cluster(
            desk,
            int(topic_id),
            snapshot_id=params.snapshot_id,
            hours=params.hours,
            force_refresh=params.force_refresh,
        )

    return router
