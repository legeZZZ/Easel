"""Dual-track live web research and concept-triggered factual guardrails for Agent Studio.

Strictly uses Python 3.12 stdlib only (zero new third-party dependencies) and never holds SQLite locks during I/O.
Zero hardcoded persona hijacking: account_positioning is always the sole primary anchor.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
import logging
import os
import re
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request as UrlRequest, build_opener

from .llm_client import _emit_llm_telemetry

LOGGER = logging.getLogger(__name__)

DEFAULT_ZHIPU_WEB_SEARCH_URL = "https://open.bigmodel.cn/api/paas/v4/web_search"
DEFAULT_ZHIPU_MCP_WEB_SEARCH_URL = "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
ENV_LABEL_CLEAN_RE = re.compile(r"(?:\u5185\u7f51|\u5916\u7f51|intranet|dmz)", re.IGNORECASE)

# Legacy static hard-insurance examples kept only to detect & gently prompt old cloned accounts to upgrade
LEGACY_HARD_INSURANCE_EXAMPLES: tuple[str, ...] = (
    "专注0-12岁儿童医疗险与门急诊险挑选对比，帮新手爸妈看懂条款少花冤枉钱",
    "拆解百万医疗险保证续保、免赔额与院外特药责任，帮三口之家把保障预算花在刀刃上",
    "专聊体检结节、三高与50-70岁父母防癌及医疗险怎么选，讲透健康告知与核保条件",
    "一线服务家庭客户，用大白话整理医保共济、异地就医备案与医疗险理赔材料清单",
    "专注50-75岁中老年日常健康养生、慢病生活调理与换季防病避坑科普",
)

# Diverse V8 open-topic lifestyle persona examples (never lock narrow topic cages; catch any daily hotspot)
PERSONA_REFERENCE_EXAMPLES: list[dict[str, str]] = [
    {
        "tag": "前财务算账派",
        "text": "做过6年财务的二胎家庭主理人，习惯用算明白账的口吻，结合热搜拆解饮食真相、运动防护与家庭看诊省钱避坑清单",
    },
    {
        "tag": "95后较真成分党",
        "text": "独居养猫的95后打工人，爱扒生活热搜背后的真实健康数据、体检报告门道与年轻人看诊不花冤枉钱攻略",
    },
    {
        "tag": "前老师清单控",
        "text": "当过老师的温和实在派，擅长把复杂的日常健康误区、换季防护与家人办事留单流程整理成一页大白话清单",
    },
    {
        "tag": "职场运动老友",
        "text": "爱跑步打球的85后奶爸，常和同龄人聊科学运动不伤身、中年体能回血与突发磕碰看诊留单的实用常识",
    },
    {
        "tag": "陪诊明白人子女",
        "text": "常陪退休爸妈体检办事的独生子女，用过来人视角聊长辈防摔控糖、饮食辟谣与跨城看诊省心门道",
    },
    {
        "tag": "通用生活明白人",
        "text": "身边懂健康与办事门道的生活明白人，用接地气的大白话拆解热门健康传言、日常防病动作与看诊避坑提醒",
    },
]

INSURANCE_POSITIONING_RE = re.compile(
    r"(?:医疗险|重疾|意外险|少儿险|儿童险|防癌险|防癌医疗|惠民保|百万医疗|中高端医疗|特需|学平险|孕中险|长护险|护理险|年金险|增额终身寿|寿险|家财险|医保|共济|理赔|报销|核保|健康告知|投保|续保|免赔|保单|健康险|养老险|商业险|保障规划|保障避坑|保险)"
)

# Strictly true ONLY when the user explicitly positions the account around cooking / recipes / bentos / meals.
# General wellness/senior health/fitness/sleep accounts MUST NOT be routed into food_macro / recipe_dual!
FOOD_RECIPE_POSITIONING_RE = re.compile(
    r"(?:食谱|菜谱|做饭|带饭|便当|家常菜|熟食|煲汤|汤煲|美食|厨房|烹饪|减脂餐|控糖餐|一日三餐|周食谱)"
)

# Objective Factual Anti-Hallucination Rules:
# Triggered ONLY when the account positioning or topic explicitly involves these factual/regulatory concepts.
# Contains ZERO fake hot topics and ZERO forced cooking/bento/office-worker templates.
CONCEPT_FACT_CARDS: list[dict] = [
    {
        "id": "child_medical_insurance",
        "label": "少儿医疗险与儿童就医保障",
        "is_insurance": True,
        "keywords": ("儿童", "少儿", "宝宝", "孩子", "新生儿", "婴幼儿", "小学生", "儿科", "学平险", "未成年", "门诊险", "宝妈"),
        "strong_keywords": ("儿童医疗", "少儿医疗", "少儿险", "少儿保", "宝宝保", "学平险", "门诊险", "儿童保"),
        "search_terms": "少儿医疗险 学平险 门诊住院 报销条款 免赔额",
        "guardrails": [
            "分清4层少儿医疗保障分工：①少儿居民医保（基础保底，无健康告知）；②学平险（百元级，侧重校园意外门急诊与小额住院）；③0免赔小额门急诊/住院医疗险（填补小额自费缺口，注意单次免赔与赔付比例）；④保证续保长期百万医疗险/少儿中高端特需医疗险（应对大额住院、院外外购药及公立特需部/国际部免排队）。",
            "少儿医疗险挑选4把核心标尺：①续保稳定性（优先保证续保20年长期医疗）；②免赔额算法（0免赔/阶梯免赔/家庭共享1万免赔 vs 固定1万免赔）；③院外外购药与特药清单是否写进主险或保证续保责任；④就诊医院范围（二级及以上公立普通部 vs 含特需部/国际部直付）。",
            "儿童常见健康告知与理赔边界：早产/低出生体重、病理性黄疸、卵圆孔未闭、热性惊厥、腺样体肥大等需核对智能核保条件；疾病住院通常有30-90天等待期，意外摔伤/骨折医疗通常无等待期；第三方侵权受伤报销遵循医疗费用补偿原则（不重复获利，具体以保单条款为准）。",
        ],
    },
    {
        "id": "substandard_senior_medical",
        "label": "带病体核保与父母医疗保障",
        "is_insurance": True,
        "keywords": (
            "结节", "囊肿", "息肉", "甲状腺", "乳腺", "肺结节", "穿刺", "乙肝",
            "三高", "高血压", "糖尿病", "慢病", "带病", "非标体", "核保", "健康告知",
            "除外", "拒保", "标体", "父母", "老人", "老年", "防癌", "惠民保", "爸妈", "高龄",
        ),
        "strong_keywords": ("防癌险", "防癌医疗", "惠民保", "核保", "健康告知", "父母医疗", "父母保", "老人险", "带病投保", "甲状腺结节", "肺结节", "乳腺结节"),
        "search_terms": "结节三高 健康告知 核保规则 除外标体",
        "guardrails": [
            "体检结节与异常分级核保客观标尺：商业医疗险核保重点看超声 TI-RADS/BI-RADS 分级、大小边界及是否手术；通常1-2级标体或除外机会较大，3级未手术在普通百万医疗多为除外承保、在中高端医疗险（保额更高且覆盖特需/国际部）核保往往更严可能除外或延期，4级及以上未手术多延期或拒保（勿盲目硬投留拒保记录），已手术且病理良性满复查期有机会冲标体（具体以产品核保结论为准）。",
            "中老年与非标体医疗险3层递进选法：①身体达标或轻度异常可过核保的，优先保证续保长期医疗险；②因三高、慢病或年龄买不了普通医疗险的，对比长期防癌医疗险或慢病版医疗险；③高龄或既往症兜底配当地惠民保。",
            "健康告知客观原则：遵循内地保险法“有限告知（有问必答、不问不答）”，重点核对近1-2年体检异常、2年内住院/手术史与长期服药史；优先走无痕智能核保或预核保。",
        ],
    },
    {
        "id": "million_medical_family",
        "label": "百万医疗险与家庭医疗保障",
        "is_insurance": True,
        "keywords": ("百万医疗", "长期医疗", "续保", "免赔额", "外购药", "特药", "DRG", "全家保", "三口之家", "家庭保障"),
        "strong_keywords": ("百万医疗", "保证续保", "院外特药", "外购药", "DRG", "全家保"),
        "search_terms": "百万医疗险 保证续保 院外外购药 DRG 免赔额 条款",
        "guardrails": [
            "百万医疗险核心条款维度：①保证续保是否明确写进合同及年限；②院外外购药械与抗癌特药报销条件；③免赔额计算方式（个人年度免赔 vs 家庭共享免赔）；④住院垫付/直付等实用服务。",
            "医保与商保结算衔接：以有医保身份投保百万医疗险的，就诊结算务必先刷基本医保（跨省住院提前办异地就医备案），否则商保报销比例通常会按合同打折。",
        ],
    },
    {
        "id": "high_end_medical",
        "label": "中高端医疗险与特需直付",
        "is_insurance": True,
        "keywords": ("高端医疗", "中高端", "特需", "国际部", "私立", "直付", "VIP门诊"),
        "strong_keywords": ("高端医疗", "中高端", "特需", "直付"),
        "search_terms": "中高端医疗险 公立医院特需部 国际部 直付 条款对比",
        "guardrails": [
            "中高端医疗险关键差异：突破普通百万医疗险「仅限二级及以上公立医院普通部」限制，可扩展至公立特需部、国际部或指定私立医疗机构；重点核对仅保住院特需还是含门急诊直付、昂贵医院除外清单与免赔选项。",
        ],
    },
    {
        "id": "critical_illness_accident",
        "label": "重疾险与意外险配置",
        "is_insurance": True,
        "keywords": ("重疾", "大病", "意外险", "伤残", "猝死", "顶梁柱", "收入补偿", "保额"),
        "strong_keywords": ("重疾", "意外险", "保额", "给付"),
        "search_terms": "重疾险 医疗险区别 意外险伤残 赔付条件",
        "guardrails": [
            "医疗险与重疾险客观分工：医疗险为报销型（凭医疗票据报销合规治疗费），重疾险为给付型（达到合同约定疾病或手术状态一次性给付保额，弥补康复期收入损失与家庭开支）。",
            "意外险核对要点：符合“外来的、突发的、非本意的、非疾病的”客观定义；重点看意外伤残按等级赔付责任与意外医疗是否不限社保；中暑、高原反应、个体疾病猝死通常不属于传统意外责任（猝死需看是否单列突发急性病身故责任）。",
        ],
    },
    {
        "id": "medicare_claim_errands",
        "label": "医保共济、异地就医备案与理赔材料",
        "is_insurance": True,
        "keywords": ("医保", "共济", "异地就医", "备案", "理赔", "报销", "单据", "出院", "长护险", "门诊统筹", "社保卡"),
        "strong_keywords": ("医保", "共济", "异地", "备案", "理赔", "报销", "长护险"),
        "search_terms": "职工医保家庭共济 异地就医备案 医疗险理赔材料 清单",
        "guardrails": [
            "医保家庭共济防错铁律：职工医保个人账户家庭共济 = 将本人医保个人账户余额授权给已参保的近亲属支付看病买药个人自付费用或代缴居民医保费，【绝不是共用医保报销限额，也不会改变家人的医保报销比例】，就诊时必须刷看病家人本人的医保码/社保卡。",
            "异地就医与出院单据核对：跨省住院前先在「国家医保服务平台」或参保地官方渠道办异地就医备案；商业医疗险报销出院前留齐正式发票（电子票据）、费用汇总明细清单、出院小结（门诊留门急诊病历）及相关检查报告。",
        ],
    },
    {
        "id": "maternal_women_health",
        "label": "孕产保障与新生儿医保衔接",
        "is_insurance": True,
        "keywords": ("孕中险", "生育险", "新生儿医保", "落地医保", "产检报销", "生育津贴", "母婴保"),
        "strong_keywords": ("孕中险", "生育险", "新生儿医保", "落地医保", "生育津贴"),
        "search_terms": "生育医保报销 新生儿落地医保 孕中险 投保条件",
        "guardrails": [
            "孕产与新生儿保障衔接：普通商业医疗险通常将生育及妊娠并发症列为免责，孕期专项保障需看孕中险投保周数与核保要求；新生儿出生后黄金窗口期（通常90天内，以当地医保局规定为准）尽快办理新生儿落地居民医保，可按规定追溯报销出生起合规住院费用。",
        ],
    },
]

GENERAL_INSURANCE_GUARDRAILS: list[str] = [
    "客观专业解读原则（尺度1）：用户未主动点名具体商业保险商品名时，用险种品类组合与核心合同条款维度做客观对比，不硬塞商品名、不承诺包赔、不留微信号等导流联系方式；具体保障责任与理赔以实际保单合同及当地规定为准。",
]

GENERAL_HEALTH_NON_MEDICAL_GUARDRAILS: list[str] = [
    "非医疗健康科普合规红线：聚焦目标人群的日常健康习惯、认知误区纠偏、身体信号自查与生活调理清单，不替代临床医疗诊断；严禁点名具体医院、科室名称、医生头衔或开具药方处方词（防止无医疗资质账号触发平台搜索未收录），且绝不生硬推销商业保险。",
]


def clean_env_labels(text: str) -> str:
    if not text:
        return ""
    return ENV_LABEL_CLEAN_RE.sub("工作台", text)


def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if os.path.exists("/etc/ssl/cert.pem"):
        try:
            stats = ctx.cert_store_stats()
            if stats.get("x509_ca", 0) == 0:
                ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
        except Exception:
            pass
    return ctx


def sanitize_external_url(raw_url: str | None) -> str:
    """Strictly allow http/https URLs without embedded credentials; strip javascript:/data: XSS vectors."""
    text = (raw_url or "").strip()
    if not text or len(text) > 1000:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("https", "http") or not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    if any(ch in text for ch in ("\r", "\n", "\t", "<", ">", '"', "'")):
        return ""
    return text


OPEN_LIFESTYLE_MARKER_RE = re.compile(
    r"(?:日常热搜|每日热搜|生活热搜|结合热搜|热搜里|热门健康|全网.*热点|生活热点|全热点|都接得住|从吃喝.{0,12}到.{0,12}(?:体检|看诊))"
)
NARROW_VERTICAL_LOCK_RE = re.compile(
    r"^(?:专注|专聊|专讲|主讲|专门测评|聚焦).{0,24}(?:险|核保|条款|食谱|菜谱|周计划|便当|中老年|50-7[05]岁)"
)
SENIOR_VERTICAL_POSITIONING_RE = re.compile(
    r"(?:中老年|老年|老人|长辈|银发|养老|退休爸妈|父母防癌|50-\d{2}岁|60-\d{2}岁)"
)


def is_open_lifestyle_positioning(positioning: str) -> bool:
    """Detect V8 open-topic lifestyle personas (who speak from personal/career identity across broad hotspots)."""
    pos = clean_env_labels((positioning or "").strip())
    if not pos or NARROW_VERTICAL_LOCK_RE.search(pos):
        return False
    domain_hits = sum(
        1
        for pat in (
            r"(?:饮食|吃喝|配料|控糖)",
            r"(?:运动|护膝|护身|骑行|夜跑|体能)",
            r"(?:体检|早筛|身体信号)",
            r"(?:看诊|留单|少跑腿|省钱避坑|避坑清单|换季防护)",
        )
        if re.search(pat, pos)
    )
    if OPEN_LIFESTYLE_MARKER_RE.search(pos) and domain_hits >= 1:
        return True
    return domain_hits >= 3


def is_senior_vertical_positioning(positioning: str) -> bool:
    """True ONLY for dedicated senior/elderly vertical accounts (never triggered by '身边老友/当过老师/一家老小')."""
    pos = clean_env_labels((positioning or "").strip())
    if not pos or is_open_lifestyle_positioning(pos):
        return False
    return bool(SENIOR_VERTICAL_POSITIONING_RE.search(pos))


def is_insurance_positioning(positioning: str) -> bool:
    pos = (positioning or "").strip()
    if not pos or is_open_lifestyle_positioning(pos):
        return False
    return bool(INSURANCE_POSITIONING_RE.search(pos))


def is_food_recipe_positioning(positioning: str) -> bool:
    pos = (positioning or "").strip()
    if not pos or is_open_lifestyle_positioning(pos) or is_insurance_positioning(pos):
        return False
    return bool(FOOD_RECIPE_POSITIONING_RE.search(pos))


def extract_positioning_core(positioning: str, max_len: int = 24) -> str:
    """Extract concise subject phrase from user's 1-sentence positioning for targeted search & offline fallbacks."""
    cleaned = clean_env_labels((positioning or "").strip())
    if not cleaned:
        return "日常实用科普"
    if is_open_lifestyle_positioning(cleaned):
        return "日常健康避坑"[:max_len]
    cleaned = re.sub(r"^扎根[\u4e00-\u9fff]{2,8}[、，,]\s*", "", cleaned)
    # Strip leading "<身份自称>，专注/记录/分享..." BEFORE comma-splitting so "<身份>，专注<核心方向>" keeps the specialty!
    without_lead = re.sub(
        r"^(?:[^，,。；;！!\n]{1,14}[，,]\s*)?(?:常记录|专门分享|常分享|专注|专聊|专讲|聚焦|深耕|常聊|分享|记录|主讲|拆解)\s*",
        "",
        cleaned,
    ).strip()
    target_text = without_lead or cleaned
    first_seg = re.split(r"[，,、。；;！!\n]", target_text)[0].strip()
    core = first_seg or target_text
    return core[:max_len]


def build_offline_positioning_ideas(positioning: str, matched_id: str = "") -> list[dict[str, str]]:
    """Deterministic offline fallback ONLY used when LLM API key is unconfigured (e.g., local unit tests)."""
    pos = clean_env_labels((positioning or "").strip())
    core = extract_positioning_core(pos, 14)

    if matched_id == "child_medical_insurance":
        return [
            {"title": "少儿医保+学平险都有了，为什么住院还差一份长期少儿医疗险？", "why_fit": "帮家长看懂医保、学平险与商业医疗险各自管哪段花费"},
            {"title": "带娃看病总跑门诊，0免赔少儿门急诊险先算清保费与免赔再买", "why_fit": "高频门诊账单精算，新手爸妈极易收藏对账"},
            {"title": "给宝宝挑长期百万医疗险别只看便宜，保证续保和外购药这4条最关键", "why_fit": "直击选购核心条款标尺，体现专业解读功底"},
            {"title": "带娃看诊排队3小时太崩溃？含特需部的少儿中高端医疗险值不值得配", "why_fit": "客观对比普通部与特需版预算差异"},
            {"title": "早产、黄疸或卵圆孔未闭的宝宝，挑少儿医疗险健康告知重点看哪几项？", "why_fit": "非标体宝宝家长刚需痛点，评论区易提问互动"},
            {"title": "孩子在校运动意外磕碰骨折，学平险和少儿意外医疗险怎么报销不吃亏？", "why_fit": "校园意外高频场景，讲清票据留存与报销顺序"},
        ]

    if is_open_lifestyle_positioning(pos):
        return [
            {"title": "一杯现制奶茶热量顶大半碗米饭？点单记住这2个替换口令少踩坑", "why_fit": "高频吃喝二阶热量算账，路人点击与收藏率高"},
            {"title": "大体重减肥别一上来猛跑5公里！护好膝盖先过这2道缓冲关", "why_fit": "反常识运动护身标尺，顺带讲清突发扭伤留单细节"},
            {"title": "拿到年度体检单别自己瞎搜吓自己！先看懂这3个分级关键词", "why_fit": "高收藏体检人话对照清单，自然建立靠谱明白人信任"},
            {"title": "寒潮室内外温差近20度！清晨起床与推门记住这3步护血管", "why_fit": "家庭群高转发换季防护卡，顺手提醒异地看诊备案"},
            {"title": "带家人去急诊或拍片检查，结账前顺手留齐哪3张单据少跑腿？", "why_fit": "买方实用办事备忘单，读者遇到事真能翻出来照做"},
            {"title": "连续熬夜加班心慌猛掉发？打工人低成本回血先停掉这2件事", "why_fit": "精准戳中职场身体信号，评论区容易对账互动"},
        ]

    if is_insurance_positioning(pos):
        return [
            {"title": f"围绕「{core}」最容易踩的3个挑选误区，买前先对这张表", "why_fit": "一页看懂核心条款硬指标，读者收藏率高"},
            {"title": f"同样配{core}，一年花几百和花几千到底差在哪几条合同责任？", "why_fit": "清晰预算分段对比，帮读者把钱花在刀刃上"},
            {"title": f"办{core}报销或投保前最容易漏掉哪一步？先核对这4样关键信息", "why_fit": "高实用办事核对卡，减少理赔与投保卡壳"},
            {"title": f"体检有小异常还能配{core}吗？记住健康告知「有问必答」原则", "why_fit": "回应读者最担心的拒赔与核保顾虑"},
            {"title": f"先刷医保还是直接报商保？一张图理清{core}报销先后衔接顺序", "why_fit": "外行读者最常问的实操流程，好懂易转发"},
            {"title": f"手头几年前配的旧保单要不要调整？对照{core}这3条标尺再决定", "why_fit": "存量保单检视刚需，提醒避免盲目退旧买新"},
        ]

    return [
        {"title": f"围绕「{core}」90%的人都容易做反的3个老习惯，快对照自查", "why_fit": "反常识认知纠偏，目标读者极易停顿对号入座"},
        {"title": f"坚持{core}不用瞎花钱买偏方！做好日常这3件小事比啥都实在", "why_fit": "去伪存真做减法，接地气好执行易收藏"},
        {"title": f"换季最怕身体出小状况？一份适合长期坚持的{core}自查清单", "why_fit": "贴合换季防护刚需，方便读者存手机随时看"},
        {"title": f"身体出现哪3个小信号说明该调整作息了？{core}实用对照卡", "why_fit": "具体身体感受切入，评论区容易接话交流"},
        {"title": f"家里人总信网上流传的养生土办法？把{core}真相一页讲清楚", "why_fit": "家庭高频转发辟谣题，利他价值强"},
        {"title": f"每天只要10分钟就能坚持下来的{core}关键动作与避坑要点", "why_fit": "低门槛可执行清单，读完马上用得上"},
    ]


def _compact_cjk_spacing(text: str) -> str:
    compact = re.sub(r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff\d])", "", text)
    return re.sub(r"\s+", " ", compact).strip()


def extract_topic_core_entities(text: str, max_len: int = 34) -> str:
    """Extract multi-clause core entities from long hotlist titles WITHOUT chopping off post-comma medical/insurance nouns ([H-5])."""
    cleaned = _compact_cjk_spacing(clean_env_labels((text or "").strip()))
    if not cleaned:
        return ""
    first_line = re.split(r"[\r\n]+", cleaned)[0].strip()
    if len(first_line) <= max_len:
        return first_line

    clauses = [c.strip() for c in re.split(r"[，,。！？!?：:；;]+", first_line) if len(c.strip()) >= 3]
    if not clauses:
        return first_line[:max_len]

    rhetorical_tail_re = re.compile(r"^(?:到底|究竟|为何|为什么|怎么看|如何看待|哪些环节|是不是|要不要|能不能|应该怎么)")
    substantive: list[str] = []
    tail_action = ""
    for idx, cl in enumerate(clauses):
        if idx > 0 and rhetorical_tail_re.search(cl):
            stripped_tail = rhetorical_tail_re.sub("", cl).lstrip("做去买配选看办")
            if len(stripped_tail) >= 2 and not tail_action:
                tail_action = stripped_tail[:6]
            if len(substantive) >= 2:
                continue
        substantive.append(cl)
        if len(substantive) >= 3:
            break

    if len(substantive) == 1:
        return substantive[0][:max_len]

    # Strip verbose commentary tails on clause 1 (e.g. '遭154位中国专家质疑' / '引发网友热议') to save budget for core entities
    c1_raw = re.sub(r"(?:遭\d+[^，,]{0,10}(?:质疑|反对)|引发[^，,]{0,8}(?:热议|争议|关注))$", "", substantive[0]).strip() or substantive[0]

    if len(substantive) >= 3:
        c3_raw = substantive[2]
        c3_budget = min(len(c3_raw), max(8, max_len // 3))
        c3 = c3_raw if len(c3_raw) <= c3_budget else c3_raw[-c3_budget:].lstrip("的了着与和及")
        rem_for_12 = max(12, max_len - len(c3) - 1)
        c2_raw = substantive[1]
        c2_budget = min(len(c2_raw), max(7, rem_for_12 // 2))
        c2 = c2_raw if len(c2_raw) <= c2_budget else c2_raw[-c2_budget:].lstrip("的了着与和及")
        c1_budget = max(5, rem_for_12 - len(c2) - 1)
        c1 = c1_raw[:c1_budget].strip()
        joined = f"{c1} {c2} {c3}".strip()
        return joined[:max_len]

    c2_raw = substantive[1]
    # Reserve at least half budget for clause 2 and anchor from its tail so Chinese head-final nouns ('...甲状腺结节') never get clipped!
    c2_budget = min(len(c2_raw), max(12, (max_len * 3) // 5))
    c2 = c2_raw if len(c2_raw) <= c2_budget else c2_raw[-c2_budget:].lstrip("的了着与和及")
    c1_budget = max(6, max_len - len(c2) - 1)
    c1 = c1_raw[:c1_budget].strip()
    joined = f"{c1} {c2}".strip()
    if tail_action and (len(joined) + 1 + len(tail_action)) <= max_len and tail_action not in joined:
        joined = f"{joined} {tail_action}"
    return joined[:max_len]


def match_domain_card(positioning: str, topic_hint: str = "") -> dict:
    """Resolve primary account domain card + fuse secondary topic-triggered factual cards ([H-6], zero non-matching hijack)."""
    pos = clean_env_labels((positioning or "").strip())
    hint = clean_env_labels((topic_hint or "").strip())
    ins_account = is_insurance_positioning(pos)
    food_recipe = is_food_recipe_positioning(pos)
    combined_hint = f"{pos} {hint}".strip()

    best_card: dict | None = None
    best_score = 0
    secondary_cards: list[tuple[int, dict]] = []

    if ins_account or (not pos and is_insurance_positioning(hint)):
        for card in CONCEPT_FACT_CARDS:
            score = 0
            topic_score = 0
            for kw in card["keywords"]:
                if kw in pos:
                    score += 4
                elif hint and kw in hint:
                    score += 1
                if hint and kw in hint:
                    topic_score += 2
            for skw in card.get("strong_keywords", ()):
                if skw in pos:
                    score += 6
                elif hint and skw in hint:
                    score += 2
                if hint and skw in hint:
                    topic_score += 3
            if score > best_score:
                best_score = score
                best_card = card
            if topic_score >= 2:
                secondary_cards.append((topic_score, card))

    if best_card is not None and best_score >= 4:
        guardrails = list(best_card["guardrails"])
        primary_terms = best_card["search_terms"]
        fused_search_hint = primary_terms

        # Fuse top topic-specific secondary concept card(s) so e.g. '专注中高端医疗险' + '甲状腺结节' gets BOTH sets of facts!
        secondary_cards.sort(key=lambda item: item[0], reverse=True)
        fused_sec_terms: list[str] = []
        for _, sec_card in secondary_cards:
            if sec_card["id"] == best_card["id"]:
                continue
            for g in sec_card["guardrails"]:
                if g not in guardrails and len(guardrails) < 6:
                    guardrails.append(g)
            if not fused_sec_terms:
                sec_words: list[str] = []
                for w in sec_card["search_terms"].split():
                    if sum(len(x) for x in sec_words) + len(sec_words) + len(w) <= 18:
                        sec_words.append(w)
                if sec_words:
                    fused_sec_terms.append(" ".join(sec_words))

        if fused_sec_terms:
            prim_words: list[str] = []
            prim_cap = max(12, 35 - len(fused_sec_terms[0]))
            for w in primary_terms.split():
                if sum(len(x) for x in prim_words) + len(prim_words) + len(w) <= prim_cap:
                    prim_words.append(w)
            compact_primary = " ".join(prim_words) or primary_terms[:14].strip()
            fused_search_hint = f"{compact_primary} {fused_sec_terms[0]}".strip()[:36]

        # Append Medicare pooling guardrail if topic also touches Medicare/claims
        if best_card["id"] != "medicare_claim_errands" and any(
            k in combined_hint for k in ("医保共济", "异地就医", "异地备案")
        ):
            med_card = next(c for c in CONCEPT_FACT_CARDS if c["id"] == "medicare_claim_errands")
            if med_card["guardrails"][0] not in guardrails and len(guardrails) < 6:
                guardrails.append(med_card["guardrails"][0])

        return {
            "id": best_card["id"],
            "label": best_card["label"],
            "is_insurance": True,
            "is_food_recipe": False,
            "search_hint": fused_search_hint,
            "guardrails": guardrails[:6],
            "seed_ideas": build_offline_positioning_ideas(pos, best_card["id"]),
        }

    if ins_account:
        core = extract_positioning_core(pos, 18)
        guardrails = list(GENERAL_INSURANCE_GUARDRAILS)
        sec_hint = ""
        secondary_cards.sort(key=lambda item: item[0], reverse=True)
        for _, sec_card in secondary_cards[:2]:
            for g in sec_card["guardrails"]:
                if g not in guardrails and len(guardrails) < 6:
                    guardrails.append(g)
            if not sec_hint:
                sec_hint = sec_card["search_terms"][:18].strip()
        s_hint = f"{core} {sec_hint}".strip()[:36] if sec_hint else f"{core} 条款规定 选购避坑"
        return {
            "id": "general_insurance",
            "label": "",
            "is_insurance": True,
            "is_food_recipe": False,
            "search_hint": s_hint,
            "guardrails": guardrails[:6],
            "seed_ideas": build_offline_positioning_ideas(pos, "general_insurance"),
        }

    core = extract_positioning_core(pos, 20)
    return {
        "id": "food_recipe_lifestyle" if food_recipe else "custom_positioning",
        "label": "",
        "is_insurance": False,
        "is_food_recipe": food_recipe,
        "search_hint": f"{core} 科学依据 实用避坑要点",
        "guardrails": list(GENERAL_HEALTH_NON_MEDICAL_GUARDRAILS),
        "seed_ideas": build_offline_positioning_ideas(pos, ""),
    }


# Bounded TTL Cache for live Zhipu web_search queries (avoids duplicate network calls across Step 1 -> Step 2)
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: OrderedDict[str, tuple[float, list[dict]]] = OrderedDict()
_SEARCH_CACHE_TTL = 900.0  # 15 minutes
_SEARCH_CACHE_MAX = 256

# Cached Streamable-HTTP MCP session for Zhipu Coding Plan's built-in `web_search_prime`
_MCP_SESSION_LOCK = threading.Lock()
_MCP_SESSION_CACHE: dict[str, object] = {"key_sig": "", "session_id": "", "created_at": 0.0}
_MCP_SESSION_TTL = 600.0  # 10 minutes
_MCP_RPC_ID_SEQ = itertools.count(2)
_MCP_PREFERRED_LOCK = threading.Lock()
_MCP_PREFERRED_KEYS: dict[str, float] = {}

# Polysemous everyday nouns where dropping the modifier causes severe cross-domain search pollution
POLYSEMOUS_SUBJECT_RULES: tuple[tuple[re.Pattern[str], str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        re.compile(r"珍珠奶茶|奶茶.*珍珠|波霸奶茶"),
        "珍珠奶茶",
        ("奶茶", "茶饮", "木薯", "粉圆", "波霸", "淀粉", "饮品", "果茶"),
        ("护肤", "面膜", "化妆品", "珍珠粉", "项链", "首饰", "珠宝", "耳环", "吊坠", "蚌"),
    ),
    (
        re.compile(r"无糖(?:可乐|饮料|茶|汽水)|代糖饮料"),
        "无糖饮料",
        ("饮料", "可乐", "代糖", "甜味剂", "阿斯巴甜", "赤藓糖醇", "血糖", "胰岛素"),
        ("工业溶剂", "化工原料批发"),
    ),
    (
        re.compile(r"玻璃纤维"),
        "日用品玻璃纤维",
        ("扎手", "拆快递", "帐篷", "支架", "蚊帐", "皮肤", "胶带"),
        ("期货报价", "建材招投标", "股价涨停"),
    ),
)


def extract_subject_qualifier(topic_text: str) -> dict | None:
    """Detect polysemous compound subjects (e.g. '珍珠奶茶') that must never degrade into bare ambiguous nouns ('珍珠')."""
    cleaned = clean_env_labels((topic_text or "").strip())
    if not cleaned:
        return None
    for pat, anchor, in_domain, blacklist in POLYSEMOUS_SUBJECT_RULES:
        if pat.search(cleaned):
            return {
                "anchor": anchor,
                "in_domain": in_domain,
                "blacklist": blacklist,
            }
    return None


UNTRUSTED_SEARCH_DOMAIN_RE = re.compile(
    r"(?:youtube\.com|youtu\.be|facebook\.com|tiktok\.com|twitter\.com|x\.com|instagram\.com|pinterest\.com)",
    re.IGNORECASE,
)


def _is_stale_or_polluted_hit(
    *,
    title: str,
    content: str,
    pub_date: str,
    url: str = "",
    qualifier: dict | None = None,
) -> bool:
    """Reject pre-2021 archival web pages, overseas UGC spam, and cross-domain polysemy pollution."""
    if url and UNTRUSTED_SEARCH_DOMAIN_RE.search(url):
        return True
    if re.search(r"^(?:199\d|200\d|201\d|2020)[-年/.]", pub_date or ""):
        return True
    if re.search(r"/(?:199\d|200\d|201\d|2020)[-/]?\d{2}[-/]", url or ""):
        return True
    if re.search(r"(?:199\d|200\d|201\d|2020)年", title or "") and not re.search(r"202[1-9]年?", title or ""):
        return True
    if re.search(r"^.{0,32}(?:199\d|200\d|201\d|2020)[年/\-.]\d{1,2}", content or ""):
        return True
    if qualifier:
        lead_zone = f"{title} {(content or '')[:110]}"
        combined = f"{title} {content}"
        has_black = any(bw in combined for bw in qualifier["blacklist"])
        has_in_lead = any(iw in lead_zone for iw in qualifier["in_domain"])
        if not has_in_lead:
            return True
        if has_black and qualifier["anchor"] not in combined:
            return True
    return False


def web_search_enabled() -> bool:
    flag = os.getenv("HOTSPOT_WEB_SEARCH_ENABLED", "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    return bool(os.getenv("ZHIPU_API_KEY", "").strip())


def _parse_mcp_sse_or_json(raw_body: str) -> dict:
    """Parse Streamable-HTTP MCP response (either `event:message / data:{...}` SSE or plain JSON)."""
    stripped = (raw_body or "").strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else {}
    for line in stripped.splitlines():
        line_s = line.strip()
        if line_s.startswith("data:"):
            payload_str = line_s[5:].strip()
            if payload_str.startswith("{"):
                obj = json.loads(payload_str)
                if isinstance(obj, dict):
                    return obj
    return {}


def _get_or_init_mcp_search_session(
    api_key: str,
    mcp_url: str,
    opener,
    timeout: float,
    *,
    force_new: bool = False,
    failed_sid: str = "",
) -> str:
    key_sig = hashlib.sha1(f"{api_key}|{mcp_url}".encode("utf-8")).hexdigest()[:16]
    now = time.time()
    with _MCP_SESSION_LOCK:
        cached_sid = str(_MCP_SESSION_CACHE.get("session_id") or "")
        cached_fresh = (
            _MCP_SESSION_CACHE.get("key_sig") == key_sig
            and bool(cached_sid)
            and (now - float(_MCP_SESSION_CACHE.get("created_at") or 0.0)) < _MCP_SESSION_TTL
        )
        if cached_fresh and (not force_new or (failed_sid and cached_sid != failed_sid)):
            return cached_sid

        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "easel-hotspots", "version": "1.0.0"},
            },
        }
        req = UrlRequest(
            mcp_url,
            data=json.dumps(init_payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            method="POST",
        )
        with opener.open(req, timeout=min(timeout, 4.0)) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id") or ""
            _ = resp.read()
        if not sid:
            raise ValueError("Missing Mcp-Session-Id from web_search_prime")
        _MCP_SESSION_CACHE["key_sig"] = key_sig
        _MCP_SESSION_CACHE["session_id"] = sid
        _MCP_SESSION_CACHE["created_at"] = time.time()
        return sid


def _call_zhipu_mcp_web_search_prime(api_key: str, clean_q: str, opener, *, timeout: float) -> list[dict]:
    """Invoke Zhipu Coding Plan's built-in `web_search_prime` MCP endpoint (zero cash-balance requirement)."""
    mcp_url = os.getenv("HOTSPOT_ZHIPU_MCP_SEARCH_URL", "").strip() or DEFAULT_ZHIPU_MCP_WEB_SEARCH_URL
    prev_sid = ""
    for attempt in range(2):
        sid = _get_or_init_mcp_search_session(
            api_key,
            mcp_url,
            opener,
            timeout,
            force_new=(attempt > 0),
            failed_sid=prev_sid,
        )
        prev_sid = sid
        call_payload = {
            "jsonrpc": "2.0",
            "id": next(_MCP_RPC_ID_SEQ),
            "method": "tools/call",
            "params": {
                "name": "web_search_prime",
                "arguments": {
                    "search_query": clean_q,
                    "content_size": "high",
                    "location": "cn",
                },
            },
        }
        req = UrlRequest(
            mcp_url,
            data=json.dumps(call_payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Mcp-Session-Id": sid,
            },
            method="POST",
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
        except HTTPError as err:
            if attempt == 0 and err.code in (400, 401, 404, 410):
                continue
            raise
        rpc_obj = _parse_mcp_sse_or_json(raw_text)
        if "error" in rpc_obj and attempt == 0:
            continue
        content_list = ((rpc_obj.get("result") or {}).get("content")) if isinstance(rpc_obj.get("result"), dict) else None
        if not isinstance(content_list, list) or not content_list:
            return []
        first_txt = str((content_list[0] or {}).get("text") or "").strip() if isinstance(content_list[0], dict) else ""
        if not first_txt:
            return []
        parsed_items = json.loads(first_txt)
        if isinstance(parsed_items, str):
            parsed_items = json.loads(parsed_items)
        return parsed_items if isinstance(parsed_items, list) else []
    return []


def zhipu_web_search(
    query: str,
    *,
    count: int = 4,
    timeout: float = 4.8,
    qualifier: dict | None = None,
) -> list[dict]:
    """Execute real-time Zhipu web search outside SQLite locks (supports both Standard `web_search` and Coding Plan `web_search_prime` MCP)."""
    if not web_search_enabled():
        return []
    clean_q = re.sub(r"[\r\n\t]+", " ", (query or "").strip())
    clean_q = re.sub(r"\s+", " ", clean_q)[:70].strip()
    if len(clean_q) < 2:
        return []

    qual_anchor = str((qualifier or {}).get("anchor") or "")
    cache_key = hashlib.sha1(f"{clean_q}|{count}|{qual_anchor}".encode("utf-8")).hexdigest()[:20]
    now = time.time()
    with _SEARCH_CACHE_LOCK:
        hit = _SEARCH_CACHE.get(cache_key)
        if hit and (now - hit[0]) < _SEARCH_CACHE_TTL:
            _SEARCH_CACHE.move_to_end(cache_key)
            return list(hit[1])

    api_key = os.getenv("ZHIPU_API_KEY", "").strip()
    key_sig = hashlib.sha1(api_key.encode("utf-8")).hexdigest()[:16]
    with _MCP_PREFERRED_LOCK:
        memo_ts = _MCP_PREFERRED_KEYS.get(key_sig, 0.0)
        memo_mcp = (now - memo_ts) < 3600.0
    prefer_coding_mcp = (
        memo_mcp
        or "/coding/" in os.getenv("HOTSPOT_GLM_URL", "").lower()
        or os.getenv("HOTSPOT_ZHIPU_SEARCH_MODE", "").strip().lower() == "mcp"
    )
    t0 = time.time()
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=_build_ssl_context()))
    search_model_used = "web_search_prime" if prefer_coding_mcp else "web_search_std"
    raw_items: list | None = None

    try:
        if prefer_coding_mcp:
            raw_items = _call_zhipu_mcp_web_search_prime(api_key, clean_q, opener, timeout=timeout)
        else:
            url = os.getenv("HOTSPOT_ZHIPU_SEARCH_URL", "").strip() or DEFAULT_ZHIPU_WEB_SEARCH_URL
            payload = {
                "search_query": clean_q,
                "search_engine": "search_std",
                "count": max(1, min(count, 5)),
                "content_size": "high",
            }
            req = UrlRequest(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with opener.open(req, timeout=timeout) as resp:
                    returned = json.loads(resp.read().decode("utf-8", errors="replace"))
                    raw_items = returned.get("search_result") if isinstance(returned, dict) else None
            except HTTPError as std_err:
                if std_err.code in (401, 403, 429):
                    with _MCP_PREFERRED_LOCK:
                        _MCP_PREFERRED_KEYS[key_sig] = time.time()
                    search_model_used = "web_search_prime"
                    raw_items = _call_zhipu_mcp_web_search_prime(api_key, clean_q, opener, timeout=timeout)
                else:
                    raise
    except (HTTPError, URLError, OSError, ValueError) as err:
        LOGGER.warning("Zhipu web_search degraded gracefully (%s)", type(err).__name__)
        _emit_llm_telemetry({
            "purpose": "agent_studio_web_search",
            "provider": "zhipu",
            "model": search_model_used,
            "status": "error",
            "latency_ms": int((time.time() - t0) * 1000),
            "error": type(err).__name__,
        })
        return []

    if not isinstance(raw_items, list):
        return []

    fresh_results: list[dict] = []
    for item in raw_items[: max(count + 4, 8)]:
        if not isinstance(item, dict):
            continue
        title = clean_env_labels(re.sub(r"\s+", " ", str(item.get("title") or "")).strip())[:90]
        media = clean_env_labels(re.sub(r"\s+", " ", str(item.get("media") or "")).strip())[:28]
        content = clean_env_labels(re.sub(r"\s+", " ", str(item.get("content") or "")).strip())[:360]
        safe_url = sanitize_external_url(str(item.get("link") or ""))
        pub_date = clean_env_labels(str(item.get("publish_date") or "").strip())[:20]
        if not title and not content:
            continue
        if _is_stale_or_polluted_hit(title=title, content=content, pub_date=pub_date, url=safe_url, qualifier=qualifier):
            continue
        fresh_results.append({
            "title": title or "相关报道",
            "media": media or "公开报道",
            "content": content,
            "url": safe_url,
            "publish_date": pub_date,
        })
        if len(fresh_results) >= count:
            break

    results = fresh_results

    _emit_llm_telemetry({
        "purpose": "agent_studio_web_search",
        "provider": "zhipu",
        "model": search_model_used,
        "status": "ok",
        "latency_ms": int((time.time() - t0) * 1000),
        "prompt_chars": len(clean_q),
        "completion_chars": sum(len(r["content"]) for r in results),
    })

    with _SEARCH_CACHE_LOCK:
        _SEARCH_CACHE[cache_key] = (time.time(), results)
        _SEARCH_CACHE.move_to_end(cache_key)
        while len(_SEARCH_CACHE) > _SEARCH_CACHE_MAX:
            _SEARCH_CACHE.popitem(last=False)

    return list(results)


def run_dual_track_research(
    *,
    source_kind: str,
    topic_text: str,
    target_topic: str,
    positioning: str,
    db_news_summary: str = "",
    db_anchor: str = "",
) -> dict:
    """Run ~1s concurrent dual-track research: Track 1 (event facts) + Track 2 (user positioning domain facts)."""
    subject_raw = (target_topic.strip() if source_kind == "imitate" and target_topic.strip() else topic_text).strip()
    subject_line = re.split(r"[\r\n]+", subject_raw)[0][:68].strip()
    qualifier = extract_subject_qualifier(subject_line)
    card = match_domain_card(positioning, f"{subject_line} {db_news_summary[:120]}")

    event_hits: list[dict] = []
    domain_hits: list[dict] = []

    if web_search_enabled() and subject_line:
        q_event = subject_line[:65]
        short_subj = extract_topic_core_entities(subject_line, max_len=32)
        q_domain = f"{short_subj} {card['search_hint']}"[:68].strip()

        def _ws(q: str, cnt: int) -> list[dict]:
            return zhipu_web_search(q, count=cnt, qualifier=qualifier) if qualifier else zhipu_web_search(q, count=cnt)

        if source_kind == "imitate" and not target_topic.strip():
            domain_hits = _ws(card["search_hint"][:65], 3)
        elif q_event == q_domain:
            event_hits = _ws(q_event, 4)
        else:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_ev = pool.submit(_ws, q_event, 3)
                fut_dm = pool.submit(_ws, q_domain, 2)
                event_hits = fut_ev.result()
                domain_hits = fut_dm.result()

    summary_points: list[str] = []
    clean_db_sum = clean_env_labels(re.sub(r"\s+", " ", (db_news_summary or "").strip()))
    if clean_db_sum:
        summary_points.append(f"热榜原文脉络：{clean_db_sum[:260]}")
    elif db_anchor:
        summary_points.append(f"话题核心脉络：{clean_env_labels(db_anchor)[:140]}")

    for h in event_hits[:3]:
        if h["content"]:
            prefix = f"【{h['media']}】" if h["media"] else ""
            snippet = h["content"][:220]
            if not any(snippet[:28] in existing for existing in summary_points):
                summary_points.append(f"{prefix}{snippet}")

    for h in domain_hits[:2]:
        if h["content"]:
            prefix = f"【专业检索·{h['media']}】" if h["media"] else "【专业检索】"
            snippet = h["content"][:200]
            if not any(snippet[:28] in existing for existing in summary_points):
                summary_points.append(f"{prefix}{snippet}")

    sources: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for h in [*event_hits, *domain_hits]:
        key = h["url"] or h["title"]
        if not key or key in seen_urls:
            continue
        seen_urls.add(key)
        sources.append({
            "title": h["title"][:60],
            "media": h["media"][:24],
            "url": h["url"],
        })
        if len(sources) >= 5:
            break

    return {
        "track_id": card["id"],
        "track_label": card["label"],
        "is_insurance_account": bool(card["is_insurance"]),
        "is_food_recipe_account": bool(card["is_food_recipe"]),
        "web_searched": bool(event_hits or domain_hits),
        "event_facts": summary_points[:4],
        "angle_facts": [],
        "domain_guardrails": list(card["guardrails"]),
        "sources": sources,
    }


def enrich_research_brief_for_angle(
    base_brief: dict,
    *,
    positioning: str,
    confirmed_title: str,
    angle_headline: str = "",
    angle_inner_value: str = "",
    topic_text: str = "",
) -> dict:
    """Step-2 targeted deep research (~0.9s): fetch authoritative mechanism/steps/clause facts for the user's confirmed angle."""
    enriched = {
        "track_id": str(base_brief.get("track_id") or ""),
        "track_label": str(base_brief.get("track_label") or ""),
        "is_insurance_account": bool(base_brief.get("is_insurance_account", is_insurance_positioning(positioning))),
        "is_food_recipe_account": bool(base_brief.get("is_food_recipe_account", is_food_recipe_positioning(positioning))),
        "web_searched": bool(base_brief.get("web_searched")),
        "event_facts": list(base_brief.get("event_facts") or []),
        "angle_facts": list(base_brief.get("angle_facts") or []),
        "domain_guardrails": list(base_brief.get("domain_guardrails") or []),
        "sources": [dict(s) for s in (base_brief.get("sources") or []) if isinstance(s, dict)],
    }

    angle_hint = f"{confirmed_title} {angle_headline} {angle_inner_value} {topic_text}".strip()
    card = match_domain_card(positioning, angle_hint[:200])
    if not enriched["track_label"] and card["label"]:
        enriched["track_id"] = card["id"]
        enriched["track_label"] = card["label"]
    for g in card["guardrails"]:
        if g not in enriched["domain_guardrails"] and len(enriched["domain_guardrails"]) < 6:
            enriched["domain_guardrails"].append(g)

    focus_title = clean_env_labels((confirmed_title or angle_headline or "").strip())
    if not web_search_enabled() or len(focus_title) < 3:
        return enriched

    # Pin polysemous core subject anchor (e.g. '珍珠奶茶') if the short angle title dropped the modifier ('珍珠真是塑料做的？')
    qualifier = extract_subject_qualifier(f"{topic_text} {focus_title}")
    pinned_prefix = ""
    if qualifier and qualifier["anchor"] not in focus_title:
        if not any(iw in focus_title for iw in qualifier["in_domain"][:2]):
            pinned_prefix = f"{qualifier['anchor']} "

    clean_head = clean_env_labels((angle_headline or "").strip())
    head_part = clean_head if (clean_head and clean_head not in focus_title) else ""
    inner_clean = re.sub(
        r"^(?:[🔥🌉\s]+|(?:首张|第1张|第一张|首)(?:内页|图|页)(?:直接)?(?:纠偏|拆解|回答|给出|点明|讲清|对比|拆)?)+",
        "",
        clean_env_labels((angle_inner_value or "").strip()),
    )
    inner_clause = re.split(r"[；;。！!\n]", inner_clean)[0][:20].strip()
    if re.search(r"^(?:[（(]?见上|同上|如上)", inner_clause):
        inner_clause = ""

    if card["is_insurance"]:
        q_angle = f"{pinned_prefix}{focus_title} {head_part} {card['search_hint']}"
    elif card["is_food_recipe"]:
        q_angle = f"{pinned_prefix}{focus_title} {inner_clause} 食材搭配 关键步骤 避坑技巧"
    else:
        q_angle = f"{pinned_prefix}{focus_title} {head_part} {inner_clause} 科学原理 真实数据"

    q_angle = re.sub(r"\s+", " ", q_angle).strip()[:68]
    angle_hits = (
        zhipu_web_search(q_angle, count=3, timeout=3.8, qualifier=qualifier)
        if qualifier
        else zhipu_web_search(q_angle, count=3, timeout=3.8)
    )
    if not angle_hits:
        return enriched

    enriched["web_searched"] = True
    new_angle_facts: list[str] = []
    for h in angle_hits[:3]:
        if not h["content"]:
            continue
        prefix = f"【锁定切口专业核实·{h['media']}】" if h["media"] else "【锁定切口专业核实】"
        snippet = h["content"][:250]
        if any(snippet[:26] in ex for ex in enriched["event_facts"]):
            continue
        if not any(snippet[:26] in ex for ex in enriched["angle_facts"] + new_angle_facts):
            new_angle_facts.append(f"{prefix}{snippet}")

    # Keep all original event_facts intact (no truncation or duplicate feeding); angle_facts is stored separately and rendered by UI
    if not new_angle_facts and angle_hits:
        first_c = angle_hits[0].get("content") or ""
        if first_c:
            prefix = f"【锁定切口专业核实·{angle_hits[0]['media']}】" if angle_hits[0].get("media") else "【锁定切口专业核实】"
            new_angle_facts.append(f"{prefix}{first_c[:250]}")
    enriched["angle_facts"] = (new_angle_facts + enriched["angle_facts"])[:4]

    seen_urls = {s.get("url") or s.get("title") for s in enriched["sources"]}
    for h in angle_hits:
        key = h["url"] or h["title"]
        if not key or key in seen_urls:
            continue
        seen_urls.add(key)
        enriched["sources"].append({
            "title": h["title"][:60],
            "media": h["media"][:24],
            "url": h["url"],
        })
        if len(enriched["sources"]) >= 6:
            break

    return enriched


# Server-side immutable LRU store for research_brief tokens ([B-4] zero client URL/prompt tampering)
_TOKEN_LOCK = threading.Lock()
_RESEARCH_TOKENS: OrderedDict[tuple[int, str], tuple[float, dict]] = OrderedDict()
_RESEARCH_TOKEN_TTL = 7200.0  # 2 hours
_RESEARCH_TOKEN_MAX = 500


def store_research_brief(actor_id: int, brief: dict) -> str:
    token = os.urandom(16).hex()
    key = (int(actor_id), token)
    with _TOKEN_LOCK:
        _RESEARCH_TOKENS[key] = (time.time(), brief)
        _RESEARCH_TOKENS.move_to_end(key)
        while len(_RESEARCH_TOKENS) > _RESEARCH_TOKEN_MAX:
            _RESEARCH_TOKENS.popitem(last=False)
    return token


def get_stored_research_brief(actor_id: int, token: str | None) -> dict | None:
    tok = (token or "").strip()
    if not tok:
        return None
    key = (int(actor_id), tok)
    now = time.time()
    with _TOKEN_LOCK:
        hit = _RESEARCH_TOKENS.get(key)
        if not hit:
            return None
        if (now - hit[0]) > _RESEARCH_TOKEN_TTL:
            _RESEARCH_TOKENS.pop(key, None)
            return None
        _RESEARCH_TOKENS.move_to_end(key)
        return dict(hit[1])


class SingleflightTTLCache:
    """Thread-safe TTL cache with per-key Singleflight coalescing ([B-1] prevents 40-thread pool stampede)."""

    def __init__(self, *, ttl_seconds: float = 1200.0, max_entries: int = 256):
        self._ttl = ttl_seconds
        self._max = max_entries
        self._lock = threading.Lock()
        self._data: OrderedDict[str, tuple[float, object]] = OrderedDict()
        self._inflight: dict[str, threading.Event] = {}

    def get_or_compute(self, key: str, compute_fn, *, bypass_cache: bool = False):
        now = time.time()
        wait_event: threading.Event | None = None
        is_leader = False

        with self._lock:
            if not bypass_cache:
                hit = self._data.get(key)
                if hit and (now - hit[0]) < self._ttl:
                    self._data.move_to_end(key)
                    return hit[1]
            existing_ev = self._inflight.get(key)
            if existing_ev is not None:
                wait_event = existing_ev
            else:
                ev = threading.Event()
                self._inflight[key] = ev
                is_leader = True

        if wait_event is not None:
            wait_event.wait(timeout=14.0)
            with self._lock:
                hit = self._data.get(key)
                if hit:
                    return hit[1]

        if not is_leader:
            return compute_fn()

        try:
            val = compute_fn()
            with self._lock:
                self._data[key] = (time.time(), val)
                self._data.move_to_end(key)
                while len(self._data) > self._max:
                    _data_pop = self._data.popitem(last=False)
                    del _data_pop
            return val
        finally:
            with self._lock:
                ev = self._inflight.pop(key, None)
                if ev is not None:
                    ev.set()
