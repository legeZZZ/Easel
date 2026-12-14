"""Agent Studio: simplified IP persona builder, image-text note creator, and Dreamina 2K image pipeline."""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPException as HttpClientException
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request as UrlRequest, build_opener

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .archive import HotspotArchive, iso
from .desk import DeskError, EditorialDesk
from .editorial import headline_directions
from .llm_client import ContentSafetyFilterError, LLMError, call_llm_json, llm_enabled_for_desk
from .orgs import effective_org_scope
from .publishing_accounts import ensure_publishing_accounts_schema

LOGGER = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]

DEFAULT_DREAMINA_BASE_URL = "https://ehis-content.health.pingan.com/ai-agent"
DEFAULT_DREAMINA_SIZE = "1776x2368"  # 3:4 native 2K vertical
DEFAULT_DAILY_IMAGE_LIMIT = 40
RESERVATION_STALE_SECONDS = 90.0
POLL_COOLDOWN_SECONDS = 2.0
MAX_IMAGE_DOWNLOAD_BYTES = 15 * 1024 * 1024

DEFAULT_ALLOWED_IMAGE_HOSTS = frozenset({
    "iobs.pingan.com.cn",
    "stg.iobs.pingan.com.cn",
    "iobs-download-jkx-sz.pingan.com.cn",
    "ehis-content.health.pingan.com",
    "ehis-content-dmz-web-stg1.health.pingan.com",
    "ehis-content-dmz-web-stg5.health.pingan.com",
})

ALLOWED_IMAGE_MIMES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

VISUAL_STYLES: dict[str, dict[str, str]] = {
    "warm_desk": {
        "label": "温暖木桌手账（推荐通用）",
        "desc": "自然阳光木桌、手账本与热茶，温暖生活质感，适合避坑清单与保障科普",
        "prompt_prefix": (
            "45度自然晨光斜俯拍温暖原木书桌真实商业摄影，桌面摆放质感纸质笔记本、钢笔与温热茶杯，景深柔和自然，"
            "画面上方约三分之一留出干净温暖米色虚化留白区方便清晰阅读大字"
        ),
    },
    "sunny_home": {
        "label": "阳光居家生活实景",
        "desc": "明亮客厅窗边与绿植光影，亲切松弛，适合宝妈育儿、父母养老与家庭故事",
        "prompt_prefix": (
            "明亮通透的现代居家客厅窗边真实生活摄影，柔和阳光洒在浅亚麻桌布与绿植上，生活气息浓郁而克制，"
            "画面顶部留出干净柔和浅色留白区域用于主标题排版"
        ),
    },
    "clean_editorial": {
        "label": "清爽现代杂志质感",
        "desc": "高级灰白极简桌面与专业文件夹，利落可信，适合理赔材料整理与条款对比",
        "prompt_prefix": (
            "俯视微距商业静物摄影，干净清爽的米白桌面整齐摆放莫兰迪色档案夹、便签卡与眼镜，光线均匀高级，"
            "画面上方留出纯净浅色留白排版区"
        ),
    },
    "home_dining": {
        "label": "家常烟火餐桌食养",
        "desc": "全画幅俯拍温热中式家常熟食汤水，适合日常饮食调养与节气健康话题",
        "prompt_prefix": (
            "45度餐桌近景自然光美食摄影，木质餐桌上摆放刚出锅色泽诱人的中式家常熟食与温热汤碗，带自然热气与光泽，"
            "画面顶部留出干净暖色留白区域用于大字标题"
        ),
    },
}

PRESET_OPTIONS = {
    "identity_tags": [
        "资深健康保障顾问", "家庭保单整理师", "陪诊理赔实操派", "二胎宝妈",
        "独生子女养老规划", "三口之家主理人", "健康生活实践者", "理性避坑参谋",
    ],
    "target_audiences": [
        "给孩子配保障的新手爸妈", "30-45岁家庭顶梁柱", "关心父母看病养老的子女",
        "怕踩坑的职场年轻人", "注重日常食养的家庭主理人", "想理清旧保单的家庭",
    ],
    "focus_topics": [
        "家庭保障避坑与配置思路", "医保共济与异地就医办事清单", "理赔材料准备与常见卡点",
        "体检异常后的日常健康管理", "换季家常食养与作息调理", "独生子女父母养老准备",
    ],
    "tone_styles": [
        {"id": "实在唠嗑", "label": "实在唠嗑", "desc": "像身边懂行的朋友说大实话，接地气、不端着"},
        {"id": "干货清单", "label": "干货清单", "desc": "条理清楚、一步一清单，读者看完就想收藏备用"},
        {"id": "温暖陪伴", "label": "温暖陪伴", "desc": "细腻共情家庭难处，温和讲清准备事项，不制造焦虑"},
        {"id": "理性拆解", "label": "理性拆解", "desc": "摆事实讲逻辑，把复杂规则翻译成普通人秒懂的白话"},
    ],
    "visual_styles": [
        {"id": k, "label": v["label"], "desc": v["desc"]}
        for k, v in VISUAL_STYLES.items()
    ],
    "question_capsules": [
        "医保卡里的钱怎么给爸妈看病买药用？需要几步？",
        "给刚出生的宝宝配基础保障，哪两样最实用、哪样最容易多花冤枉钱？",
        "手头有好几年前买的旧保单，怎么花10分钟自查有没有保障缺口？",
        "带父母去异地看病住院，出发前忘记做哪件事会少报销一大截？",
        "换季天冷总觉得疲惫手脚凉，普通上班族一周三餐怎么吃省心又舒服？",
        "理赔时最容易漏掉的3张纸是什么？就医当时怎么顺手留好？",
    ],
}

MEDICAL_RISK_RE = re.compile(
    r"(?:三甲|主任医师|主治医师|门诊部|住院部|急诊科|营养科|心内科|肿瘤科|儿科|妇产科|遵医嘱|临床诊断|医疗处方|开处方|包治|治愈率)"
)
INSURANCE_RISK_RE = re.compile(
    r"(?:100%赔|包赔|必赔|稳赚|保本高息|秒赔到账|私信我|加我微|加V|微信号|扫码领|点击链接购买)"
)
ENV_LABEL_CLEAN_RE = re.compile(r"(?:\u5185\u7f51|\u5916\u7f51|intranet|dmz)", re.IGNORECASE)

PERSONA_SYSTEM_PROMPT = """你是资深新媒体 IP 策划总监，专门帮保险与大健康机构的代理人打造「真实、有信任感、不招人烦」的小红书个人 IP 人设名片。

请严格遵守以下原则：
1. 拒绝假大空口号（禁用“为您保驾护航”“专业创造价值”“资深财富管家”等传统推销腔）。
2. 人设必须像一个「身边懂行、靠谱的活人朋友」，围绕用户提供的真实身份标签、经历和目标读者来写。
3. 小红书主页简介（bio_suggestion）控制在 3~4 行（每行 12~22 字），必须【去医疗敏感词】（严禁出现医院/科室/临床/处方等词，避免无医疗资质账号被限流），更严禁留微信号/电话/谐音引流词。
4. 给出 3 个非常适合持续做【图文笔记】的固定栏目（columns），每个栏目配一个让人一看就想点进去的示范标题。

仅输出严格 JSON 对象，结构如下：
{
  "name": "建议账号昵称（4~10字，亲切好记，如用户已填名称则沿用或微调优化）",
  "positioning_summary": "一句话核心定位（25~55字：我是谁 + 帮哪类人解决什么具体麻烦 + 为什么值得关注）",
  "bio_suggestion": "可直接复制到小红书主页的3~4行简介（用换行符分隔）",
  "columns": [
    {"name": "栏目1名称（4~7字）", "desc": "栏目讲什么（15~30字）", "example_title": "14~20字高点击示范标题"},
    {"name": "栏目2名称（4~7字）", "desc": "栏目讲什么（15~30字）", "example_title": "14~20字高点击示范标题"},
    {"name": "栏目3名称（4~7字）", "desc": "栏目讲什么（15~30字）", "example_title": "14~20字高点击示范标题"}
  ],
  "voice_sample": "一段40~70字的说话语气示范（展示该人设平时怎么和读者开口聊第一个痛点）",
  "compliance_tips": [
    "不点名具体商业保险产品或公司，不承诺赔付结果",
    "正文与简介避开具体医院、科室、遵医嘱等医疗主体词，防平台限流未收录",
    "不放微信号、手机号及私信导流谐音词，靠干货清单吸引自然收藏与关注"
  ]
}"""

POST_SYSTEM_PROMPT = """你是小红书爆款图文主编，正在帮一位机构代理人创作一篇【高点击封面 + 高收藏内页】的 3:4 竖版图文笔记（共 4 页：1 张封面 + 3 张干货内页）。

必须严格遵守以下硬规则：
1. 【贴合人设】：严格使用该代理人的定位与说话风格写作，说大白话、重真实生活场景，去除 AI 公文腔（禁用“总而言之”“综上所述”“值得注意的是”）。
2. 【合规与防限流红线】：
   - 严禁点名任何具体保险公司名或具体商业保险产品名；严禁承诺“包赔/100%报销/稳赚”；严禁出现“私信我/加V/领资料”等导流词。
   - 严禁出现具体医院名称、科室名称（如营养科/心内科）、“临床诊断”“遵医嘱”“医疗处方”等医疗主体词，防止普通账号被平台判入医疗复审池导致 0 收录！涉及规则或个体差异时用“以当地政策/合同条款/专业评估为准”温和表述。
3. 【图文分页与防糊字死律（极其重要！）】：
   - 输出固定 4 张卡片（page_no 从 1 到 4；第 1 张 role="cover"，第 2~3 张 role="content"，第 4 张 role="summary"）。
   - 每张图片上的文字必须【极度精炼、大字易读】，因为图片将由 2K 视觉模型直接渲染汉字：
     * `headline`（图上主大字标题）：严格控制在 **6~13 个汉字** 以内！醒目直击痛点！
     * `subtext`（图上副标题或核心短句）：严格控制在 **10~24 个汉字** 以内（可用“·”或空格分隔 2~3 个短词，严禁写长句子或超过 25 字的密麻小字！详细解释全部放进发布正文 `caption_body`）。
   - `scene_desc`（画面摄影场景描述，25~55字）：描述具体的真实自然光生活/桌面/家庭场景静物（例如“木质书桌上摊开的家庭保单分类夹、荧光笔与一杯热红茶”），**严禁出现任何边框、活页环、红叉绿勾贴纸、Q版卡通小人或医院宣传栏元素**！
4. 【标题、正文与首评】：
   - `title_options`：给 3 个差异化高点击小红书标题（每个严格 ≤ 20 字，含反差、具体数字或生活痛点）。
   - `caption_body`：320~580 字可直接复制的发布正文，分段清晰（可用 • 列要点清单补足图上没展开的细节），语气自然真诚。
   - `hashtags`：5~6 个精准话题标签（不带 # 号的纯词，如 "家庭保障规划"）。
   - `first_comment`：1 条 25~55 字的「作者首评」，用二选一站队或生活化小提问撬动路人留评（破 0 评论）。

仅输出严格 JSON 对象，结构如下：
{
  "title_options": ["标题1（≤20字）", "标题2（≤20字）", "标题3（≤20字）"],
  "cards": [
    {"page_no": 1, "role": "cover", "headline": "主大字6-13字", "subtext": "副标题短句10-22字", "scene_desc": "真实自然光摄影主体与构图描述"},
    {"page_no": 2, "role": "content", "headline": "要点一6-13字", "subtext": "关键短句10-24字", "scene_desc": "对应场景静物摄影描述"},
    {"page_no": 3, "role": "content", "headline": "要点二6-13字", "subtext": "关键短句10-24字", "scene_desc": "对应场景静物摄影描述"},
    {"page_no": 4, "role": "summary", "headline": "行动清单6-13字", "subtext": "总结短句10-24字", "scene_desc": "对应场景静物摄影描述"}
  ],
  "caption_body": "发布正文（不含#话题行）",
  "hashtags": ["标签1", "标签2", "标签3", "标签4", "标签5"],
  "first_comment": "发布后贴在评论区第1条的互动提问"
}"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_agent_personas (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    org TEXT NOT NULL DEFAULT '总部',
    publishing_account_id INTEGER REFERENCES desk_publishing_accounts(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    identity_tags_json TEXT NOT NULL DEFAULT '[]',
    experience_note TEXT NOT NULL DEFAULT '',
    target_audiences_json TEXT NOT NULL DEFAULT '[]',
    focus_topics_json TEXT NOT NULL DEFAULT '[]',
    tone_style TEXT NOT NULL DEFAULT '实在唠嗑',
    visual_style TEXT NOT NULL DEFAULT 'warm_desk',
    positioning_summary TEXT NOT NULL DEFAULT '',
    bio_suggestion TEXT NOT NULL DEFAULT '',
    columns_json TEXT NOT NULL DEFAULT '[]',
    voice_sample TEXT NOT NULL DEFAULT '',
    compliance_tips_json TEXT NOT NULL DEFAULT '[]',
    is_default INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_agent_personas_owner ON desk_agent_personas(owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS desk_agent_personas_org ON desk_agent_personas(org, updated_at DESC);

CREATE TABLE IF NOT EXISTS desk_agent_posts (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    org TEXT NOT NULL DEFAULT '总部',
    persona_id INTEGER REFERENCES desk_agent_personas(id) ON DELETE SET NULL,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('hotspot', 'question', 'imitate')),
    source_input TEXT NOT NULL,
    topic_id INTEGER,
    visual_style TEXT NOT NULL DEFAULT 'warm_desk',
    selected_title TEXT NOT NULL,
    title_options_json TEXT NOT NULL DEFAULT '[]',
    cards_json TEXT NOT NULL DEFAULT '[]',
    caption_body TEXT NOT NULL DEFAULT '',
    hashtags_json TEXT NOT NULL DEFAULT '[]',
    first_comment TEXT NOT NULL DEFAULT '',
    generator TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_agent_posts_owner ON desk_agent_posts(owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS desk_agent_posts_org ON desk_agent_posts(org, updated_at DESC);

CREATE TABLE IF NOT EXISTS desk_dreamina_tasks (
    id INTEGER PRIMARY KEY,
    task_id TEXT UNIQUE,
    account_id INTEGER NOT NULL REFERENCES desk_accounts(id),
    org TEXT NOT NULL DEFAULT '总部',
    day_key TEXT NOT NULL,
    post_id INTEGER REFERENCES desk_agent_posts(id) ON DELETE SET NULL,
    page_no INTEGER NOT NULL,
    prompt TEXT NOT NULL,
    size TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('RESERVING', 'PENDING', 'PROCESSING', 'SUCCESS', 'FAILED', 'RESERVE_FAILED')),
    image_url TEXT NOT NULL DEFAULT '',
    fail_reason TEXT NOT NULL DEFAULT '',
    last_polled_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_dreamina_tasks_quota ON desk_dreamina_tasks(account_id, day_key, status);
CREATE INDEX IF NOT EXISTS desk_dreamina_tasks_post ON desk_dreamina_tasks(post_id, page_no, id DESC);
"""


def ensure_agent_studio_schema(desk: EditorialDesk) -> None:
    ensure_publishing_accounts_schema(desk.archive)
    with desk.archive.connect() as db:
        db.executescript(SCHEMA)


def shanghai_day_key(ts: float | None = None) -> str:
    now_dt = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=SHANGHAI)
    return now_dt.strftime("%Y-%m-%d")


def dreamina_base_url() -> str:
    raw = os.getenv("HOTSPOT_DREAMINA_BASE_URL", "").strip() or DEFAULT_DREAMINA_BASE_URL
    return raw.rstrip("/")


def dreamina_daily_limit() -> int:
    raw = os.getenv("HOTSPOT_DREAMINA_DAILY_LIMIT", "").strip()
    if raw.isdigit():
        val = int(raw)
        if 1 <= val <= 500:
            return val
    return DEFAULT_DAILY_IMAGE_LIMIT


def allowed_image_hosts() -> set[str]:
    hosts = set(DEFAULT_ALLOWED_IMAGE_HOSTS)
    extra = os.getenv("HOTSPOT_DREAMINA_IMAGE_HOSTS", "").strip()
    if extra:
        for item in extra.split(","):
            h = item.strip().lower()
            if h:
                hosts.add(h)
    base_host = (urlsplit(dreamina_base_url()).hostname or "").lower()
    if base_host:
        hosts.add(base_host)
    return hosts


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


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DeskError("图片存储源返回异常跳转，已安全拦截", 502)


def _sanitize_upstream_msg(raw: str | None, fallback: str = "配图生成服务暂时繁忙，请稍后重试") -> str:
    text = (raw or "").strip()
    if not text:
        return fallback
    cleaned = ENV_LABEL_CLEAN_RE.sub("运行网关", text)
    if len(cleaned) > 100:
        cleaned = cleaned[:100] + "…"
    return cleaned


def verify_safe_image_url(raw_url: str) -> str:
    text = (raw_url or "").strip()
    if not text:
        raise DeskError("配图地址为空", 404)
    parsed = urlsplit(text)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise DeskError("仅允许加载 HTTPS 安全存储图片", 400)
    if parsed.username or parsed.password:
        raise DeskError("图片地址包含非法认证字段", 400)
    try:
        port_val = parsed.port
    except ValueError as exc:
        raise DeskError("图片地址端口格式无效", 400) from exc
    if port_val not in (None, 443):
        raise DeskError("图片地址端口不在允许范围", 400)

    host = parsed.hostname.lower().rstrip(".")
    if host not in allowed_image_hosts():
        raise DeskError(f"图片存储域名未在安全白名单内（{host}）", 403)

    try:
        addr_infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise DeskError("无法解析图片存储服务地址", 502) from exc
    if not addr_infos:
        raise DeskError("图片存储服务地址解析为空", 502)

    for info in addr_infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not ip_obj.is_global:
            raise DeskError("图片存储地址指向非公网路由，已安全阻断", 403)
    return text


def _dreamina_headers() -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "AIMCN-AgentStudio/1.0",
    }
    token = os.getenv("HOTSPOT_DREAMINA_TOKEN", "").strip()
    if token:
        headers["Authorization"] = token
    return headers


def submit_dreamina_image_upstream(prompt: str, size: str = DEFAULT_DREAMINA_SIZE) -> str:
    url = f"{dreamina_base_url()}/dreamina/textToImageDirect"
    payload = {
        "prompt": prompt[:1900],
        "count": 1,
        "size": size,
        "addLogo": False,
    }
    req = UrlRequest(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=_dreamina_headers(),
        method="POST",
    )
    ctx = _build_ssl_context()
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=22) as resp:
            returned = json.loads(resp.read().decode("utf-8", errors="replace"))
    except HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        LOGGER.warning("Dreamina submit HTTP %s: %s", err.code, body[:200])
        raise DeskError(_sanitize_upstream_msg(None, f"配图任务提交失败（HTTP {err.code}）"), 502) from err
    except (URLError, OSError, ValueError, HttpClientException) as err:
        LOGGER.warning("Dreamina submit network error: %s", err)
        raise DeskError("连接配图生成服务超时，请稍后重试", 502) from err

    if not isinstance(returned, dict):
        raise DeskError("配图生成服务返回格式异常，请稍后重试", 502)
    code = str(returned.get("code") or "")
    data = returned.get("data")
    if code != "00" or not isinstance(data, list) or not data or not str(data[0]).strip():
        msg = _sanitize_upstream_msg(str(returned.get("message") or ""), "配图任务提交未成功，请调整文字后重试")
        raise DeskError(msg, 502)
    return str(data[0]).strip()


def query_dreamina_task_upstream(task_id: str) -> dict:
    query = urlencode({"taskId": task_id})
    url = f"{dreamina_base_url()}/dreamina/task?{query}"
    headers = {k: v for k, v in _dreamina_headers().items() if k != "Content-Type"}
    req = UrlRequest(url, headers=headers, method="GET")
    ctx = _build_ssl_context()
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=12) as resp:
            returned = json.loads(resp.read().decode("utf-8", errors="replace"))
    except HTTPError as err:
        raise DeskError(f"查询配图进度失败（HTTP {err.code}）", 502) from err
    except (URLError, OSError, ValueError, HttpClientException) as err:
        raise DeskError("查询配图进度超时，请稍后重试", 502) from err

    if not isinstance(returned, dict) or str(returned.get("code") or "") != "00" or not isinstance(returned.get("data"), dict):
        msg = _sanitize_upstream_msg(str(returned.get("message") or "") if isinstance(returned, dict) else "", "配图任务状态异常")
        return {"status": "FAILED", "image_url": "", "fail_reason": msg}

    data = returned["data"]
    raw_status = str(data.get("status") or "PROCESSING").upper()
    # Strictly extract public storage URL only; never read or store private network fields
    public_url = str(data.get("internetImageUrl") or data.get("imageUrl") or "").strip()
    fail_reason = _sanitize_upstream_msg(str(data.get("failReason") or ""), "")
    if raw_status == "SUCCESS":
        if not public_url:
            return {"status": "FAILED", "image_url": "", "fail_reason": "配图已完成但未返回有效图片地址"}
        return {"status": "SUCCESS", "image_url": public_url, "fail_reason": ""}
    if raw_status == "FAILED":
        return {"status": "FAILED", "image_url": "", "fail_reason": fail_reason or "配图生成未通过审核或繁忙，请微调文字重试"}
    return {"status": "PROCESSING", "image_url": "", "fail_reason": ""}


def fetch_safe_image_bytes(image_url: str) -> tuple[bytes, str]:
    safe_url = verify_safe_image_url(image_url)
    req = UrlRequest(
        safe_url,
        headers={"User-Agent": "AIMCN-AgentStudio/1.0", "Accept": "image/*"},
        method="GET",
    )
    ctx = _build_ssl_context()
    opener = build_opener(ProxyHandler({}), _NoRedirectHandler(), HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=20) as resp:
            raw_ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if raw_ct not in ALLOWED_IMAGE_MIMES:
                raise DeskError("图片源返回格式不是有效图像", 502)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_DOWNLOAD_BYTES:
                    raise DeskError("图片文件体积超出安全上限", 502)
                chunks.append(chunk)
            if total == 0:
                raise DeskError("下载到的图片内容为空", 502)
            return b"".join(chunks), "image/jpeg" if raw_ct == "image/jpg" else raw_ct
    except DeskError:
        raise
    except (HTTPError, URLError, OSError, HttpClientException) as err:
        raise DeskError("从对象存储拉取高清原图失败，请稍后重试", 502) from err


def build_dreamina_2k_prompt(
    *,
    role: str,
    headline: str,
    subtext: str,
    scene_desc: str,
    visual_style: str = "warm_desk",
    render_text: bool = True,
) -> str:
    style = VISUAL_STYLES.get(visual_style) or VISUAL_STYLES["warm_desk"]
    clean_scene = re.sub(r"\s+", " ", (scene_desc or "").strip())[:180]
    clean_head = re.sub(r"[\r\n\"“”]+", " ", (headline or "").strip())[:22]
    clean_sub = re.sub(r"[\r\n\"“”]+", " ", (subtext or "").strip())[:36]

    parts = [
        "小红书3:4竖版2K超高清商业摄影配图。",
        style["prompt_prefix"] + "。",
    ]
    if clean_scene:
        parts.append(f"画面主体细节：{clean_scene}。")
    if render_text and clean_head:
        role_hint = "封面视觉重心突出，" if role == "cover" else "版式清爽易读，"
        text_clause = f"{role_hint}在画面上方干净留白区用清晰端正的深色现代粗黑体排版醒目中文大字：“{clean_head}”"
        if clean_sub:
            text_clause += f"，紧接下方用精致中等字号黑体排版一行短句：“{clean_sub}”"
        text_clause += "，文字边缘锐利清晰、笔画准确无错字无重影。"
        parts.append(text_clause)
    else:
        parts.append("画面纯粹干净，不包含任何文字、字母或水印。")

    parts.append(
        "真实自然光影与细腻材质纹理，满画幅无外边框、无活页环、无红叉绿勾贴纸、无卡通小人、无廉价海报模板感、无水印。"
    )
    return "".join(parts)


def scan_compliance_notices(*texts: str) -> list[str]:
    joined = "\n".join(t for t in texts if t)
    notices: list[str] = []
    med_hits = sorted(set(MEDICAL_RISK_RE.findall(joined)))
    if med_hits:
        sample = "、".join(med_hits[:4])
        notices.append(
            f"防限流提醒：检测到医疗机构/诊疗词（{sample}）。普通账号含此类词易被平台收入复审池导致搜索不收录，建议改为生活化表达。"
        )
    ins_hits = sorted(set(INSURANCE_RISK_RE.findall(joined)))
    if ins_hits:
        sample = "、".join(ins_hits[:4])
        notices.append(
            f"合规红线提醒：检测到承诺赔付或导流敏感词（{sample}），发布前请务必删除或改为客观规则说明。"
        )
    return notices


def _fallback_persona(data: "PersonaGenerateInput", display_name: str) -> dict:
    base_name = (data.name or display_name or "健康参谋").strip()[:12]
    tags = data.identity_tags[:3] or ["家庭保障参谋"]
    auds = data.target_audiences[:2] or ["普通家庭"]
    topics = data.focus_topics[:3] or ["家庭保障避坑", "就医办事清单", "日常健康调理"]
    exp = (data.experience_note or "在一线帮许多家庭理清保单与就医流程").strip()
    return {
        "name": base_name,
        "positioning_summary": f"我是{base_name}（{' / '.join(tags)}），结合真实一线经验，帮{'、'.join(auds)}用大白话理清{topics[0]}，少花冤枉钱。",
        "bio_suggestion": "\n".join([
            f"👋 {' · '.join(tags)}｜专注{topics[0]}",
            f"📋 {exp[:22]}",
            f"💡 持续分享：{ ' / '.join(topics[:2]) }",
            "❤️ 讲大白话、列明白账，做你身边的实在参谋",
        ]),
        "columns": [
            {"name": "避坑明白账", "desc": f"用一页清单讲透{topics[0]}里的常见误区", "example_title": "买前先看这3条，一年少花几千冤枉钱"},
            {"name": "办事顺手存", "desc": "就医、医保共济与材料准备的步骤卡", "example_title": "带家人办事别白跑！这4样材料顺手留好"},
            {"name": "日常小习惯", "desc": "普通家庭不折腾的饮食作息健康记录", "example_title": "换季别乱补！家常三餐这样搭省心又舒服"},
        ],
        "voice_sample": f"很多朋友一上来就问该买哪个，其实咱们普通家庭先把手里已有的医保和旧单子理清楚，往往能省下一大笔预算。",
        "compliance_tips": [
            "不点名具体商业保险产品或公司，不承诺赔付结果",
            "正文与简介避开具体医院、科室、遵医嘱等医疗主体词，防平台限流未收录",
            "不放微信号、手机号及私信导流谐音词，靠干货清单吸引自然收藏与关注",
        ],
    }


def _fallback_post(data: "PostCreateInput", persona: dict | None) -> dict:
    raw_topic = re.sub(r"\s+", " ", data.source_input.strip())
    short_topic = raw_topic[:14] if len(raw_topic) <= 14 else raw_topic[:13] + "…"
    p_name = (persona or {}).get("name") or "身边参谋"
    titles = [
        f"别急着跟风！关于{raw_topic[:9]}先看这3点"[:20],
        f"很多人漏了第2步：{raw_topic[:10]}实用清单"[:20],
        f"花3分钟理清{raw_topic[:10]}，家人少走弯路"[:20],
    ]
    cards = [
        {
            "page_no": 1,
            "role": "cover",
            "headline": f"{raw_topic[:10]}避坑清单"[:13],
            "subtext": "先看清这3件事 · 少走弯路少花钱",
            "scene_desc": "木质书桌上整齐摆放家庭健康手账本、钢笔与一杯温热茶水",
        },
        {
            "page_no": 2,
            "role": "content",
            "headline": "第一步：先查已有基础",
            "subtext": "医保与现有记录 · 先盘清再补充",
            "scene_desc": "明亮桌面上摊开分类清晰的家庭资料夹与便签清单",
        },
        {
            "page_no": 3,
            "role": "content",
            "headline": "第二步：抓准核心重点",
            "subtext": "先保大风险 · 不为花哨噱头买单",
            "scene_desc": "阳光窗边木桌上的手写预算规划卡与计算器静物特写",
        },
        {
            "page_no": 4,
            "role": "summary",
            "headline": "顺手收藏：3步自查表",
            "subtext": "核对条件 · 留好凭证 · 按需调整",
            "scene_desc": "干净桌面上的打勾核对清单笔记本与绿植柔和光影",
        },
    ]
    body = (
        f"最近经常有身边朋友问我「{short_topic}」到底该怎么准备才不踩坑。\n\n"
        f"作为{p_name}，我一直建议大家别一上来就被复杂名词绕晕，按这3步顺一遍就清清楚楚：\n"
        "• 第一步，先把家里现有的基础医保、各地共济规则或手头已有材料盘点清楚，很多基础权益其实平时就能用上；\n"
        "• 第二步，抓大放小，优先把家庭真正承担不起的大额支出缺口堵上，不盲目跟风买超出预算的复杂组合；\n"
        "• 第三步，平时办事或检查的单据凭证按时间顺手拍个照归档，关键时刻能省掉大半来回奔波的时间。\n\n"
        "把上面4张清单卡存好，有空拿出来对照勾一遍。各地政策和合同细则略有差异，办理前记得以当地官方说明和具体条款为准～"
    )
    return {
        "title_options": titles,
        "cards": cards,
        "caption_body": body,
        "hashtags": ["家庭保障规划", "实用避坑清单", "医保办事常识", "家庭健康管理", "生活经验分享"],
        "first_comment": "你们平时整理家里这类资料时，最头疼的是「看不懂规则」还是「找不到旧单据」？评论区聊聊～",
    }


class StudioInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ColumnItem(StudioInput):
    name: str = Field(min_length=1, max_length=24)
    desc: str = Field(default="", max_length=120)
    example_title: str = Field(default="", max_length=40)


class PersonaGenerateInput(StudioInput):
    name: str = Field(default="", max_length=32)
    publishing_account_id: PositiveID | None = None
    identity_tags: list[str] = Field(default_factory=list, max_length=8)
    experience_note: str = Field(default="", max_length=600)
    target_audiences: list[str] = Field(default_factory=list, max_length=6)
    focus_topics: list[str] = Field(default_factory=list, max_length=6)
    tone_style: str = Field(default="实在唠嗑", max_length=24)
    visual_style: Literal["warm_desk", "sunny_home", "clean_editorial", "home_dining"] = "warm_desk"

    @field_validator("identity_tags", "target_audiences", "focus_topics")
    @classmethod
    def clean_tag_list(cls, items: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in items:
            t = (raw or "").strip()[:32]
            if t and t not in cleaned:
                cleaned.append(t)
        return cleaned


class PersonaSaveInput(PersonaGenerateInput):
    name: str = Field(min_length=1, max_length=32)
    positioning_summary: str = Field(min_length=1, max_length=300)
    bio_suggestion: str = Field(min_length=1, max_length=500)
    columns: list[ColumnItem] = Field(default_factory=list, max_length=5)
    voice_sample: str = Field(default="", max_length=400)
    compliance_tips: list[str] = Field(default_factory=list, max_length=8)
    sync_account_positioning: bool = True


class PostCreateInput(StudioInput):
    persona_id: PositiveID | None = None
    source_kind: Literal["hotspot", "question", "imitate"] = "question"
    source_input: str = Field(min_length=2, max_length=3500)
    topic_id: PositiveID | None = None
    visual_style: Literal["warm_desk", "sunny_home", "clean_editorial", "home_dining"] | None = None
    extra_note: str = Field(default="", max_length=500)


class CardTextEditInput(StudioInput):
    page_no: int = Field(ge=1, le=9)
    role: Literal["cover", "content", "summary"] = "content"
    headline: str = Field(min_length=1, max_length=30)
    subtext: str = Field(default="", max_length=80)
    scene_desc: str = Field(default="", max_length=240)
    render_text: bool = True


class PostUpdateInput(StudioInput):
    selected_title: str = Field(min_length=1, max_length=60)
    title_options: list[str] = Field(default_factory=list, max_length=6)
    visual_style: Literal["warm_desk", "sunny_home", "clean_editorial", "home_dining"] = "warm_desk"
    cards: list[CardTextEditInput] = Field(min_length=1, max_length=9)
    caption_body: str = Field(min_length=1, max_length=5000)
    hashtags: list[str] = Field(default_factory=list, max_length=12)
    first_comment: str = Field(default="", max_length=500)


class PostRefineInput(StudioInput):
    instruction: str = Field(min_length=2, max_length=300)


class CardImageSubmitInput(StudioInput):
    headline: str | None = Field(default=None, max_length=30)
    subtext: str | None = Field(default=None, max_length=80)
    scene_desc: str | None = Field(default=None, max_length=240)
    visual_style: Literal["warm_desk", "sunny_home", "clean_editorial", "home_dining"] | None = None
    render_text: bool = True
    force_regenerate: bool = True


def _serialize_persona(row) -> dict:
    return {
        "id": int(row["id"]),
        "owner_id": int(row["owner_id"]),
        "owner_name": row["owner_name"] if "owner_name" in row.keys() else "",
        "org": row["org"] or "总部",
        "publishing_account_id": int(row["publishing_account_id"]) if row["publishing_account_id"] else None,
        "account_name": (row["account_name"] if "account_name" in row.keys() else None) or "",
        "account_platform": (row["account_platform"] if "account_platform" in row.keys() else None) or "",
        "name": row["name"],
        "identity_tags": json.loads(row["identity_tags_json"] or "[]"),
        "experience_note": row["experience_note"] or "",
        "target_audiences": json.loads(row["target_audiences_json"] or "[]"),
        "focus_topics": json.loads(row["focus_topics_json"] or "[]"),
        "tone_style": row["tone_style"] or "实在唠嗑",
        "visual_style": row["visual_style"] if row["visual_style"] in VISUAL_STYLES else "warm_desk",
        "positioning_summary": row["positioning_summary"] or "",
        "bio_suggestion": row["bio_suggestion"] or "",
        "columns": json.loads(row["columns_json"] or "[]"),
        "voice_sample": row["voice_sample"] or "",
        "compliance_tips": json.loads(row["compliance_tips_json"] or "[]"),
        "is_default": bool(row["is_default"]),
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
    }


def _decorate_cards_for_client(post_id: int, cards: list[dict]) -> list[dict]:
    out: list[dict] = []
    for idx, raw in enumerate(cards, start=1):
        page_no = int(raw.get("page_no") or idx)
        status = str(raw.get("image_status") or "idle")
        active_task = str(raw.get("active_task_id") or "")
        has_ready_img = status == "success" and bool(raw.get("has_image") or raw.get("active_task_id"))
        base_file = f"/api/v1/desk/agent-studio/posts/{post_id}/cards/{page_no}/file"
        token_q = quote(active_task or str(int(time.time())))
        out.append({
            "page_no": page_no,
            "role": raw.get("role") if raw.get("role") in ("cover", "content", "summary") else ("cover" if page_no == 1 else "content"),
            "headline": str(raw.get("headline") or ""),
            "subtext": str(raw.get("subtext") or ""),
            "scene_desc": str(raw.get("scene_desc") or ""),
            "render_text": bool(raw.get("render_text", True)),
            "image_prompt": str(raw.get("image_prompt") or ""),
            "active_task_id": active_task,
            "image_status": status,
            "fail_reason": str(raw.get("fail_reason") or ""),
            "preview_url": f"{base_file}?disposition=inline&v={token_q}" if has_ready_img else "",
            "download_url": f"{base_file}?disposition=attachment&v={token_q}" if has_ready_img else "",
        })
    return out


def _serialize_post(row, *, include_cards: bool = True) -> dict:
    post_id = int(row["id"])
    raw_cards = json.loads(row["cards_json"] or "[]")
    cards = _decorate_cards_for_client(post_id, raw_cards) if include_cards else []
    ready_count = sum(1 for c in raw_cards if c.get("image_status") == "success")
    hashtags = json.loads(row["hashtags_json"] or "[]")
    caption = row["caption_body"] or ""
    first_comment = row["first_comment"] or ""
    selected_title = row["selected_title"] or ""
    card_texts = " ".join(f"{c.get('headline', '')} {c.get('subtext', '')}" for c in raw_cards)
    notices = scan_compliance_notices(selected_title, caption, first_comment, card_texts)
    return {
        "id": post_id,
        "owner_id": int(row["owner_id"]),
        "owner_name": row["owner_name"] if "owner_name" in row.keys() else "",
        "org": row["org"] or "总部",
        "persona_id": int(row["persona_id"]) if row["persona_id"] else None,
        "persona_name": (row["persona_name"] if "persona_name" in row.keys() else None) or "",
        "source_kind": row["source_kind"],
        "source_input": row["source_input"],
        "topic_id": int(row["topic_id"]) if row["topic_id"] else None,
        "visual_style": row["visual_style"] if row["visual_style"] in VISUAL_STYLES else "warm_desk",
        "selected_title": selected_title,
        "title_options": json.loads(row["title_options_json"] or "[]"),
        "cards": cards,
        "card_count": len(raw_cards),
        "ready_image_count": ready_count,
        "caption_body": caption,
        "hashtags": hashtags,
        "first_comment": first_comment,
        "generator": row["generator"] or "",
        "revision": int(row["revision"] or 1),
        "compliance_notices": notices,
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
    }


def _quota_snapshot(db, account_id: int, now: float | None = None) -> dict:
    ts = now if now is not None else time.time()
    day_key = shanghai_day_key(ts)
    limit = dreamina_daily_limit()
    used_row = db.execute(
        """
        SELECT COUNT(*) AS cnt
        FROM desk_dreamina_tasks
        WHERE account_id = ?
          AND day_key = ?
          AND status != 'RESERVE_FAILED'
          AND NOT (status = 'RESERVING' AND created_at < ?)
        """,
        (account_id, day_key, ts - RESERVATION_STALE_SECONDS),
    ).fetchone()
    used = int(used_row["cnt"] or 0)
    return {
        "day_key": day_key,
        "used": used,
        "limit": limit,
        "remaining": max(0, limit - used),
    }


def _can_read_row(actor: dict, row) -> bool:
    if int(row["owner_id"]) == int(actor["id"]):
        return True
    if actor["role"] not in ("editor", "admin"):
        return False
    actor_org = actor.get("org") or "总部"
    row_org = (row["org"] if "org" in row.keys() else None) or "总部"
    return actor_org == "总部" or actor_org == row_org


def _normalize_generated_cards(raw_cards: list, visual_style: str) -> list[dict]:
    normalized: list[dict] = []
    if not isinstance(raw_cards, list):
        raw_cards = []
    for idx, item in enumerate(raw_cards[:6], start=1):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or ("cover" if idx == 1 else ("summary" if idx == 4 else "content")))
        if role not in ("cover", "content", "summary"):
            role = "cover" if idx == 1 else "content"
        headline = str(item.get("headline") or item.get("title") or f"核心要点 {idx}").strip()[:22]
        subtext = str(item.get("subtext") or item.get("subtitle") or item.get("body") or "").strip()[:48]
        scene_desc = str(item.get("scene_desc") or item.get("visual_concept") or "温暖木桌手账本与热茶自然光静物").strip()[:200]
        prompt = build_dreamina_2k_prompt(
            role=role,
            headline=headline,
            subtext=subtext,
            scene_desc=scene_desc,
            visual_style=visual_style,
            render_text=True,
        )
        normalized.append({
            "page_no": idx,
            "role": role,
            "headline": headline,
            "subtext": subtext,
            "scene_desc": scene_desc,
            "render_text": True,
            "image_prompt": prompt,
            "active_task_id": "",
            "active_reservation_id": 0,
            "image_status": "idle",
            "has_image": False,
            "fail_reason": "",
        })
    return normalized


def agent_studio_router(desk: EditorialDesk, current_account) -> APIRouter:
    ensure_agent_studio_schema(desk)
    router = APIRouter(prefix="/agent-studio", tags=["代理人创作台"])
    llm_locks = [threading.Lock() for _ in range(32)]

    def _acquire_user_llm_lock(account_id: int) -> threading.Lock:
        lock = llm_locks[int(account_id) % len(llm_locks)]
        if not lock.acquire(blocking=False):
            raise DeskError("AI 正在为你生成中，请稍候片刻勿重复点击", 409)
        return lock

    def _verify_owned_publishing_account(db, actor: dict, publishing_account_id: int | None) -> dict | None:
        if publishing_account_id is None:
            return None
        acc = db.execute(
            "SELECT id, owner_id, org, name, platform FROM desk_publishing_accounts WHERE id = ?",
            (publishing_account_id,),
        ).fetchone()
        if acc is None or int(acc["owner_id"]) != int(actor["id"]):
            raise DeskError("仅可绑定你本人名下登记的发布账号", 403)
        actor_org = actor.get("org") or "总部"
        if actor_org != "总部" and (acc["org"] or "总部") != actor_org:
            raise DeskError("不可跨机构绑定发布账号", 403)
        return dict(acc)

    @router.get("/bootstrap")
    def get_bootstrap(
        scope: Literal["mine", "org"] = "mine",
        org: str | None = None,
        actor: dict = Depends(current_account),
    ):
        with desk.archive.connect() as db:
            if scope == "org" and actor["role"] in ("editor", "admin"):
                target_org = effective_org_scope(actor, org)
                if target_org:
                    persona_rows = db.execute(
                        """
                        SELECT p.*, a.display_name AS owner_name, pa.name AS account_name, pa.platform AS account_platform
                        FROM desk_agent_personas p
                        JOIN desk_accounts a ON a.id = p.owner_id
                        LEFT JOIN desk_publishing_accounts pa ON pa.id = p.publishing_account_id
                        WHERE p.org = ?
                        ORDER BY p.updated_at DESC, p.id DESC LIMIT 60
                        """,
                        (target_org,),
                    ).fetchall()
                    post_rows = db.execute(
                        """
                        SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                        FROM desk_agent_posts g
                        JOIN desk_accounts a ON a.id = g.owner_id
                        LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                        WHERE g.org = ?
                        ORDER BY g.updated_at DESC, g.id DESC LIMIT 40
                        """,
                        (target_org,),
                    ).fetchall()
                else:
                    persona_rows = db.execute(
                        """
                        SELECT p.*, a.display_name AS owner_name, pa.name AS account_name, pa.platform AS account_platform
                        FROM desk_agent_personas p
                        JOIN desk_accounts a ON a.id = p.owner_id
                        LEFT JOIN desk_publishing_accounts pa ON pa.id = p.publishing_account_id
                        ORDER BY p.updated_at DESC, p.id DESC LIMIT 60
                        """
                    ).fetchall()
                    post_rows = db.execute(
                        """
                        SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                        FROM desk_agent_posts g
                        JOIN desk_accounts a ON a.id = g.owner_id
                        LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                        ORDER BY g.updated_at DESC, g.id DESC LIMIT 40
                        """
                    ).fetchall()
            else:
                persona_rows = db.execute(
                    """
                    SELECT p.*, a.display_name AS owner_name, pa.name AS account_name, pa.platform AS account_platform
                    FROM desk_agent_personas p
                    JOIN desk_accounts a ON a.id = p.owner_id
                    LEFT JOIN desk_publishing_accounts pa ON pa.id = p.publishing_account_id
                    WHERE p.owner_id = ?
                    ORDER BY p.is_default DESC, p.updated_at DESC, p.id DESC LIMIT 20
                    """,
                    (actor["id"],),
                ).fetchall()
                post_rows = db.execute(
                    """
                    SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                    FROM desk_agent_posts g
                    JOIN desk_accounts a ON a.id = g.owner_id
                    LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                    WHERE g.owner_id = ?
                    ORDER BY g.updated_at DESC, g.id DESC LIMIT 30
                    """,
                    (actor["id"],),
                ).fetchall()

            my_accounts = db.execute(
                """
                SELECT id, platform, name, platform_account, positioning, active, org
                FROM desk_publishing_accounts
                WHERE owner_id = ? AND active = 1
                ORDER BY updated_at DESC, id DESC
                """,
                (actor["id"],),
            ).fetchall()
            quota = _quota_snapshot(db, int(actor["id"]))

        return {
            "actor": {
                "id": int(actor["id"]),
                "display_name": actor["display_name"],
                "role": actor["role"],
                "org": actor.get("org") or "总部",
                "model_enabled": llm_enabled_for_desk(),
            },
            "quota": quota,
            "presets": PRESET_OPTIONS,
            "my_accounts": [dict(r) for r in my_accounts],
            "personas": [_serialize_persona(r) for r in persona_rows],
            "posts": [_serialize_post(r, include_cards=True) for r in post_rows],
        }

    @router.get("/hotspots")
    def list_agent_hotspots(
        persona_id: PositiveID | None = None,
        actor: dict = Depends(current_account),
    ):
        now = time.time()
        cutoff_snap = int(now - 72 * 3600)
        focus_keywords: list[str] = []
        with desk.archive.connect() as db:
            if persona_id:
                p_row = db.execute(
                    "SELECT owner_id, org, focus_topics_json, target_audiences_json FROM desk_agent_personas WHERE id = ?",
                    (persona_id,),
                ).fetchone()
                if p_row and _can_read_row(actor, p_row):
                    focus_keywords.extend(json.loads(p_row["focus_topics_json"] or "[]"))
                    focus_keywords.extend(json.loads(p_row["target_audiences_json"] or "[]"))

            items: list[dict] = []
            seen_titles: set[str] = set()
            has_eval_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_evaluated_topics'"
            ).fetchone()
            if has_eval_table:
                eval_rows = db.execute(
                    """
                    SELECT e.topic_id, e.tracks_json, e.anchor, e.direction, e.category, e.base_angle, e.last_snapshot_id,
                           (SELECT h.title FROM hourly_entries h WHERE h.topic_id = e.topic_id ORDER BY h.snapshot_id DESC, h.rank ASC LIMIT 1) AS raw_title,
                           (SELECT h.platform FROM hourly_entries h WHERE h.topic_id = e.topic_id ORDER BY h.snapshot_id DESC, h.rank ASC LIMIT 1) AS platform
                    FROM desk_ai_evaluated_topics e
                    WHERE e.eligible = 1 AND e.last_snapshot_id >= ?
                    ORDER BY e.last_snapshot_id DESC, e.best_rank ASC
                    LIMIT 24
                    """,
                    (cutoff_snap,),
                ).fetchall()
                for r in eval_rows:
                    tracks = json.loads(r["tracks_json"] or "[]")
                    if not any(t in ("health", "insurance") for t in tracks):
                        continue
                    raw_title = (r["raw_title"] or "").strip()
                    if not raw_title or raw_title in seen_titles:
                        continue
                    seen_titles.add(raw_title)
                    track_label = "健康险与办事" if "insurance" in tracks or r["direction"] == "health_insurance" else "健康生活"
                    items.append({
                        "topic_id": int(r["topic_id"]),
                        "title": raw_title,
                        "suggested_angle": (r["base_angle"] or raw_title).strip(),
                        "anchor": (r["anchor"] or "贴近普通家庭健康与保障决策").strip(),
                        "track_label": r["category"] or track_label,
                    })
                    if len(items) >= 10:
                        break

            if len(items) < 6:
                latest_snap = db.execute("SELECT MAX(id) AS sid FROM hourly_runs").fetchone()
                sid = int(latest_snap["sid"]) if latest_snap and latest_snap["sid"] else 0
                if sid > 0:
                    raw_entries = db.execute(
                        """
                        SELECT topic_id, title, summary, MIN(rank) AS best_rank
                        FROM hourly_entries
                        WHERE snapshot_id >= ?
                        GROUP BY topic_id, title
                        ORDER BY best_rank ASC
                        LIMIT 60
                        """,
                        (max(0, sid - 24 * 3600),),
                    ).fetchall()
                    for r in raw_entries:
                        title = (r["title"] or "").strip()
                        if not title or title in seen_titles:
                            continue
                        dirs = headline_directions(title)
                        if not any(d in ("healthy_living", "healthy_sports", "health_insurance") for d in dirs):
                            continue
                        seen_titles.add(title)
                        items.append({
                            "topic_id": int(r["topic_id"]),
                            "title": title,
                            "suggested_angle": title,
                            "anchor": (r["summary"] or "结合家庭日常健康与保障准备切入").strip()[:60],
                            "track_label": "健康险与办事" if "health_insurance" in dirs else "健康热点",
                        })
                        if len(items) >= 10:
                            break

        if not items:
            items = [
                {
                    "topic_id": None,
                    "title": "职工医保个人账户家庭共济扩围，家人看病买药怎么绑？",
                    "suggested_angle": "我医保卡里的钱怎么给爸妈用？3步办好别白跑",
                    "anchor": "刚需高频办事指南，极易获得家庭读者收藏转发",
                    "track_label": "医保共济常青题",
                },
                {
                    "topic_id": None,
                    "title": "换季昼夜温差大，打工人一周三餐怎么吃省心不折腾？",
                    "suggested_angle": "不用啃生草！早起10分钟搞定一周家常暖身带饭清单",
                    "anchor": "家常烟火气食养清单，天然高收藏高涨粉",
                    "track_label": "季节食养常青题",
                },
                {
                    "topic_id": None,
                    "title": "家庭旧保单多年没整理，哪些关键责任最容易被忽略？",
                    "suggested_angle": "翻出抽屉里的旧保单，花5分钟重点核对这4行字",
                    "anchor": "帮存量客户理清保障缺口，建立专业信任感",
                    "track_label": "家庭保障常青题",
                },
            ]

        if focus_keywords:
            kw_text = " ".join(focus_keywords)
            items.sort(
                key=lambda x: sum(1 for tok in ("医保", "理赔", "养老", "宝妈", "食养", "体检", "保障") if tok in kw_text and tok in (x["title"] + x["anchor"])),
                reverse=True,
            )

        return {"items": items[:10]}

    @router.post("/personas/generate")
    def generate_persona_preview(data: PersonaGenerateInput, actor: dict = Depends(current_account)):
        with desk.archive.connect() as db:
            _verify_owned_publishing_account(db, actor, data.publishing_account_id)

        lock = _acquire_user_llm_lock(int(actor["id"]))
        try:
            if not llm_enabled_for_desk():
                generated = _fallback_persona(data, actor["display_name"])
                model_used = "template-v1"
            else:
                payload = {
                    "agent_name": data.name or actor["display_name"],
                    "identity_tags": data.identity_tags or ["健康保障顾问"],
                    "real_experience": data.experience_note or "一线服务家庭客户，擅长把复杂规则讲成大白话",
                    "target_audiences": data.target_audiences or ["30-45岁家庭主理人"],
                    "focus_topics": data.focus_topics or ["家庭保障避坑", "就医办事清单"],
                    "tone_style": data.tone_style,
                }
                try:
                    raw, model_used = call_llm_json(
                        PERSONA_SYSTEM_PROMPT,
                        payload,
                        max_tokens=1800,
                        timeout=26,
                        purpose="agent_studio_persona",
                    )
                except ContentSafetyFilterError as err:
                    raise DeskError(
                        "填写的经历中含具体疾病或敏感词触发安全拦截，请换用日常口语（如“帮客户理清住院开销”）后重试",
                        422,
                    ) from err
                except LLMError:
                    generated = _fallback_persona(data, actor["display_name"])
                    model_used = "template-fallback"
                else:
                    fb = _fallback_persona(data, actor["display_name"])
                    raw_cols = raw.get("columns") if isinstance(raw.get("columns"), list) else []
                    cols = []
                    for c in raw_cols[:4]:
                        if isinstance(c, dict) and str(c.get("name") or "").strip():
                            cols.append({
                                "name": str(c.get("name")).strip()[:24],
                                "desc": str(c.get("desc") or "").strip()[:120],
                                "example_title": str(c.get("example_title") or "").strip()[:40],
                            })
                    generated = {
                        "name": str(raw.get("name") or data.name or fb["name"]).strip()[:32],
                        "positioning_summary": str(raw.get("positioning_summary") or fb["positioning_summary"]).strip()[:300],
                        "bio_suggestion": str(raw.get("bio_suggestion") or fb["bio_suggestion"]).strip()[:500],
                        "columns": cols or fb["columns"],
                        "voice_sample": str(raw.get("voice_sample") or fb["voice_sample"]).strip()[:400],
                        "compliance_tips": [
                            str(t).strip()[:120]
                            for t in (raw.get("compliance_tips") if isinstance(raw.get("compliance_tips"), list) else fb["compliance_tips"])
                            if str(t).strip()
                        ][:6] or fb["compliance_tips"],
                    }
        finally:
            lock.release()

        notices = scan_compliance_notices(
            generated["name"], generated["positioning_summary"], generated["bio_suggestion"], generated["voice_sample"]
        )
        return {"preview": {**data.model_dump(), **generated}, "generator": model_used, "compliance_notices": notices}

    @router.post("/personas")
    def create_persona(data: PersonaSaveInput, actor: dict = Depends(current_account)):
        now = time.time()
        actor_org = actor.get("org") or "总部"
        with desk.write() as db:
            acc = _verify_owned_publishing_account(db, actor, data.publishing_account_id)
            db.execute("UPDATE desk_agent_personas SET is_default = 0 WHERE owner_id = ?", (actor["id"],))
            cur = db.execute(
                """
                INSERT INTO desk_agent_personas(
                    owner_id, org, publishing_account_id, name, identity_tags_json, experience_note,
                    target_audiences_json, focus_topics_json, tone_style, visual_style,
                    positioning_summary, bio_suggestion, columns_json, voice_sample,
                    compliance_tips_json, is_default, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    actor["id"],
                    actor_org,
                    data.publishing_account_id,
                    data.name,
                    json.dumps(data.identity_tags, ensure_ascii=False),
                    data.experience_note,
                    json.dumps(data.target_audiences, ensure_ascii=False),
                    json.dumps(data.focus_topics, ensure_ascii=False),
                    data.tone_style,
                    data.visual_style,
                    data.positioning_summary,
                    data.bio_suggestion,
                    json.dumps([c.model_dump() for c in data.columns], ensure_ascii=False),
                    data.voice_sample,
                    json.dumps(data.compliance_tips, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            persona_id = int(cur.lastrowid)
            if acc and data.sync_account_positioning and data.positioning_summary.strip():
                synced_pos = data.positioning_summary.strip()[:800]
                db.execute(
                    """
                    UPDATE desk_publishing_accounts
                    SET positioning = ?, updated_at = ?, revision = revision + 1
                    WHERE id = ? AND owner_id = ?
                    """,
                    (synced_pos, now, acc["id"], actor["id"]),
                )
            desk.activity(db, int(actor["id"]), "agent_persona_save", persona_id)
            row = db.execute(
                """
                SELECT p.*, a.display_name AS owner_name, pa.name AS account_name, pa.platform AS account_platform
                FROM desk_agent_personas p
                JOIN desk_accounts a ON a.id = p.owner_id
                LEFT JOIN desk_publishing_accounts pa ON pa.id = p.publishing_account_id
                WHERE p.id = ?
                """,
                (persona_id,),
            ).fetchone()
        return _serialize_persona(row)

    @router.put("/personas/{persona_id}")
    def update_persona(persona_id: PositiveID, data: PersonaSaveInput, actor: dict = Depends(current_account)):
        now = time.time()
        with desk.write() as db:
            existing = db.execute("SELECT id, owner_id, org FROM desk_agent_personas WHERE id = ?", (persona_id,)).fetchone()
            if not existing or int(existing["owner_id"]) != int(actor["id"]):
                raise DeskError("找不到该人设名片或无权修改", 404)
            acc = _verify_owned_publishing_account(db, actor, data.publishing_account_id)
            db.execute("UPDATE desk_agent_personas SET is_default = 0 WHERE owner_id = ?", (actor["id"],))
            db.execute(
                """
                UPDATE desk_agent_personas
                SET publishing_account_id = ?, name = ?, identity_tags_json = ?, experience_note = ?,
                    target_audiences_json = ?, focus_topics_json = ?, tone_style = ?, visual_style = ?,
                    positioning_summary = ?, bio_suggestion = ?, columns_json = ?, voice_sample = ?,
                    compliance_tips_json = ?, is_default = 1, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (
                    data.publishing_account_id,
                    data.name,
                    json.dumps(data.identity_tags, ensure_ascii=False),
                    data.experience_note,
                    json.dumps(data.target_audiences, ensure_ascii=False),
                    json.dumps(data.focus_topics, ensure_ascii=False),
                    data.tone_style,
                    data.visual_style,
                    data.positioning_summary,
                    data.bio_suggestion,
                    json.dumps([c.model_dump() for c in data.columns], ensure_ascii=False),
                    data.voice_sample,
                    json.dumps(data.compliance_tips, ensure_ascii=False),
                    now,
                    persona_id,
                    actor["id"],
                ),
            )
            if acc and data.sync_account_positioning and data.positioning_summary.strip():
                db.execute(
                    """
                    UPDATE desk_publishing_accounts
                    SET positioning = ?, updated_at = ?, revision = revision + 1
                    WHERE id = ? AND owner_id = ?
                    """,
                    (data.positioning_summary.strip()[:800], now, acc["id"], actor["id"]),
                )
            desk.activity(db, int(actor["id"]), "agent_persona_update", persona_id)
            row = db.execute(
                """
                SELECT p.*, a.display_name AS owner_name, pa.name AS account_name, pa.platform AS account_platform
                FROM desk_agent_personas p
                JOIN desk_accounts a ON a.id = p.owner_id
                LEFT JOIN desk_publishing_accounts pa ON pa.id = p.publishing_account_id
                WHERE p.id = ?
                """,
                (persona_id,),
            ).fetchone()
        return _serialize_persona(row)

    @router.post("/posts")
    def create_post(data: PostCreateInput, actor: dict = Depends(current_account)):
        persona_dict: dict | None = None
        with desk.archive.connect() as db:
            if data.persona_id is not None:
                p_row = db.execute(
                    "SELECT * FROM desk_agent_personas WHERE id = ?",
                    (data.persona_id,),
                ).fetchone()
                if not p_row or int(p_row["owner_id"]) != int(actor["id"]):
                    raise DeskError("所选 IP 人设不存在或不属于当前账号", 404)
                persona_dict = _serialize_persona(p_row)
            else:
                p_row = db.execute(
                    "SELECT * FROM desk_agent_personas WHERE owner_id = ? ORDER BY is_default DESC, updated_at DESC LIMIT 1",
                    (actor["id"],),
                ).fetchone()
                if p_row:
                    persona_dict = _serialize_persona(p_row)

        visual_style = data.visual_style or (persona_dict["visual_style"] if persona_dict else "warm_desk")
        if visual_style not in VISUAL_STYLES:
            visual_style = "warm_desk"

        lock = _acquire_user_llm_lock(int(actor["id"]))
        try:
            if not llm_enabled_for_desk():
                built = _fallback_post(data, persona_dict)
                generator = "template-v1"
            else:
                mode_instruction = {
                    "hotspot": "这是一条今日热门话题，请紧扣普通家庭最关心的现实痛点切入，不要复述新闻通稿。",
                    "question": "这是客户日常高频疑问或代理人的真实服务感悟，请用亲切实用的清单帮忙解答。",
                    "imitate": "以下是一篇参考好作品文案，请只借鉴其节奏与卡片信息密度，案例、数字与表达必须100%重新原创，严禁照抄原句。",
                }[data.source_kind]
                llm_payload = {
                    "creation_mode": data.source_kind,
                    "mode_guidance": mode_instruction,
                    "input_material": data.source_input,
                    "extra_requirement": data.extra_note,
                    "visual_theme": VISUAL_STYLES[visual_style]["label"],
                    "agent_persona": {
                        "name": persona_dict["name"],
                        "positioning": persona_dict["positioning_summary"],
                        "identity_tags": persona_dict["identity_tags"],
                        "target_audiences": persona_dict["target_audiences"],
                        "tone_style": persona_dict["tone_style"],
                        "voice_sample": persona_dict["voice_sample"],
                    } if persona_dict else {
                        "name": actor["display_name"],
                        "positioning": "身边实在靠谱的家庭健康与保障参谋",
                        "tone_style": "实在唠嗑",
                    },
                }
                try:
                    raw, used_model = call_llm_json(
                        POST_SYSTEM_PROMPT,
                        llm_payload,
                        max_tokens=3400,
                        timeout=28,
                        purpose="agent_studio_post",
                    )
                    generator = used_model
                except ContentSafetyFilterError as err:
                    raise DeskError(
                        "选题或参考素材中含敏感医疗/疾病词触发安全过滤，请用日常白话替换具体病名/医院名后重试",
                        422,
                    ) from err
                except LLMError:
                    built = _fallback_post(data, persona_dict)
                    generator = "template-fallback"
                else:
                    fb = _fallback_post(data, persona_dict)
                    titles = [
                        str(t).strip()[:30]
                        for t in (raw.get("title_options") if isinstance(raw.get("title_options"), list) else [])
                        if str(t).strip()
                    ][:5] or fb["title_options"]
                    raw_cards = raw.get("cards") if isinstance(raw.get("cards"), list) and len(raw.get("cards")) >= 2 else fb["cards"]
                    tags = [
                        str(h).strip().lstrip("#")[:20]
                        for h in (raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else [])
                        if str(h).strip().lstrip("#")
                    ][:8] or fb["hashtags"]
                    built = {
                        "title_options": titles,
                        "cards": raw_cards,
                        "caption_body": str(raw.get("caption_body") or fb["caption_body"]).strip()[:4500],
                        "hashtags": tags,
                        "first_comment": str(raw.get("first_comment") or fb["first_comment"]).strip()[:450],
                    }
        finally:
            lock.release()

        cards = _normalize_generated_cards(built["cards"], visual_style)
        if not cards:
            cards = _normalize_generated_cards(_fallback_post(data, persona_dict)["cards"], visual_style)
        selected_title = built["title_options"][0]
        now = time.time()
        actor_org = actor.get("org") or "总部"
        persona_id_to_save = persona_dict["id"] if persona_dict else None

        with desk.write() as db:
            cur = db.execute(
                """
                INSERT INTO desk_agent_posts(
                    owner_id, org, persona_id, source_kind, source_input, topic_id, visual_style,
                    selected_title, title_options_json, cards_json, caption_body, hashtags_json,
                    first_comment, generator, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    actor["id"],
                    actor_org,
                    persona_id_to_save,
                    data.source_kind,
                    data.source_input[:3500],
                    data.topic_id,
                    visual_style,
                    selected_title,
                    json.dumps(built["title_options"], ensure_ascii=False),
                    json.dumps(cards, ensure_ascii=False),
                    built["caption_body"],
                    json.dumps(built["hashtags"], ensure_ascii=False),
                    built["first_comment"],
                    generator,
                    now,
                    now,
                ),
            )
            post_id = int(cur.lastrowid)
            desk.activity(db, int(actor["id"]), "agent_post_create", post_id)
            row = db.execute(
                """
                SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                FROM desk_agent_posts g
                JOIN desk_accounts a ON a.id = g.owner_id
                LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                WHERE g.id = ?
                """,
                (post_id,),
            ).fetchone()
        return _serialize_post(row)

    @router.get("/posts/{post_id}")
    def get_post(post_id: PositiveID, actor: dict = Depends(current_account)):
        with desk.archive.connect() as db:
            row = db.execute(
                """
                SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                FROM desk_agent_posts g
                JOIN desk_accounts a ON a.id = g.owner_id
                LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                WHERE g.id = ?
                """,
                (post_id,),
            ).fetchone()
            if not row or not _can_read_row(actor, row):
                raise DeskError("找不到这篇图文稿件", 404)
        return _serialize_post(row)

    @router.put("/posts/{post_id}")
    def update_post(post_id: PositiveID, data: PostUpdateInput, actor: dict = Depends(current_account)):
        now = time.time()
        with desk.write() as db:
            existing = db.execute(
                "SELECT id, owner_id, cards_json FROM desk_agent_posts WHERE id = ?",
                (post_id,),
            ).fetchone()
            if not existing or int(existing["owner_id"]) != int(actor["id"]):
                raise DeskError("找不到这篇图文稿件或仅作者本人可修改", 404)

            old_cards = {int(c.get("page_no") or idx): c for idx, c in enumerate(json.loads(existing["cards_json"] or "[]"), 1)}
            merged_cards: list[dict] = []
            for idx, item in enumerate(data.cards, start=1):
                prev = old_cards.get(item.page_no) or old_cards.get(idx) or {}
                prompt = build_dreamina_2k_prompt(
                    role=item.role,
                    headline=item.headline,
                    subtext=item.subtext,
                    scene_desc=item.scene_desc,
                    visual_style=data.visual_style,
                    render_text=item.render_text,
                )
                # Preserve server-managed image generation fields so concurrent image polling is never overwritten
                merged_cards.append({
                    "page_no": idx,
                    "role": item.role,
                    "headline": item.headline,
                    "subtext": item.subtext,
                    "scene_desc": item.scene_desc,
                    "render_text": item.render_text,
                    "image_prompt": prompt,
                    "active_task_id": str(prev.get("active_task_id") or ""),
                    "active_reservation_id": int(prev.get("active_reservation_id") or 0),
                    "image_status": str(prev.get("image_status") or "idle"),
                    "has_image": bool(prev.get("has_image", False)),
                    "fail_reason": str(prev.get("fail_reason") or ""),
                })

            clean_tags = [t.strip().lstrip("#")[:20] for t in data.hashtags if t.strip().lstrip("#")]
            title_opts = [t.strip()[:60] for t in data.title_options if t.strip()]
            if data.selected_title not in title_opts:
                title_opts.insert(0, data.selected_title)

            db.execute(
                """
                UPDATE desk_agent_posts
                SET visual_style = ?, selected_title = ?, title_options_json = ?, cards_json = ?,
                    caption_body = ?, hashtags_json = ?, first_comment = ?, revision = revision + 1, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (
                    data.visual_style,
                    data.selected_title,
                    json.dumps(title_opts[:6], ensure_ascii=False),
                    json.dumps(merged_cards, ensure_ascii=False),
                    data.caption_body,
                    json.dumps(clean_tags[:10], ensure_ascii=False),
                    data.first_comment,
                    now,
                    post_id,
                    actor["id"],
                ),
            )
            row = db.execute(
                """
                SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                FROM desk_agent_posts g
                JOIN desk_accounts a ON a.id = g.owner_id
                LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                WHERE g.id = ?
                """,
                (post_id,),
            ).fetchone()
        return _serialize_post(row)

    @router.post("/posts/{post_id}/refine")
    def refine_post(post_id: PositiveID, data: PostRefineInput, actor: dict = Depends(current_account)):
        with desk.archive.connect() as db:
            row = db.execute("SELECT * FROM desk_agent_posts WHERE id = ?", (post_id,)).fetchone()
            if not row or int(row["owner_id"]) != int(actor["id"]):
                raise DeskError("找不到这篇图文稿件或仅作者本人可修改", 404)
            current_cards = json.loads(row["cards_json"] or "[]")
            current_titles = json.loads(row["title_options_json"] or "[]")
            current_tags = json.loads(row["hashtags_json"] or "[]")
            visual_style = row["visual_style"] if row["visual_style"] in VISUAL_STYLES else "warm_desk"

        if not llm_enabled_for_desk():
            raise DeskError("当前环境未配置大模型密钥，可直接手动编辑文案", 503)

        lock = _acquire_user_llm_lock(int(actor["id"]))
        try:
            payload = {
                "user_edit_instruction": data.instruction,
                "current_selected_title": row["selected_title"],
                "current_title_options": current_titles,
                "current_cards": [
                    {"page_no": c.get("page_no"), "role": c.get("role"), "headline": c.get("headline"), "subtext": c.get("subtext"), "scene_desc": c.get("scene_desc")}
                    for c in current_cards
                ],
                "current_caption_body": row["caption_body"],
                "current_hashtags": current_tags,
                "current_first_comment": row["first_comment"],
            }
            try:
                raw, used_model = call_llm_json(
                    POST_SYSTEM_PROMPT + "\n\n请根据 user_edit_instruction 在保留核心事实的基础上修改上述图文稿，保持4页结构与合规要求不变。",
                    payload,
                    max_tokens=3400,
                    timeout=28,
                    purpose="agent_studio_refine",
                )
            except ContentSafetyFilterError as err:
                raise DeskError("修改指令或内容触发安全过滤，请换用日常口语表达后重试", 422) from err
            except LLMError as err:
                raise DeskError("AI 改稿暂时繁忙，请稍后重试或直接在文本框微调", 502) from err
        finally:
            lock.release()

        now = time.time()
        with desk.write() as db:
            latest = db.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ? AND owner_id = ?", (post_id, actor["id"])).fetchone()
            if not latest:
                raise DeskError("稿件不存在", 404)
            latest_cards = {int(c.get("page_no") or i): c for i, c in enumerate(json.loads(latest["cards_json"] or "[]"), 1)}
            new_raw_cards = raw.get("cards") if isinstance(raw.get("cards"), list) and raw.get("cards") else current_cards
            rebuilt = _normalize_generated_cards(new_raw_cards, visual_style)
            for c in rebuilt:
                prev = latest_cards.get(c["page_no"]) or {}
                c["active_task_id"] = str(prev.get("active_task_id") or "")
                c["active_reservation_id"] = int(prev.get("active_reservation_id") or 0)
                c["image_status"] = str(prev.get("image_status") or "idle")
                c["has_image"] = bool(prev.get("has_image", False))
                c["fail_reason"] = str(prev.get("fail_reason") or "")

            titles = [str(t).strip()[:30] for t in (raw.get("title_options") or []) if str(t).strip()][:5] or current_titles
            tags = [str(h).strip().lstrip("#")[:20] for h in (raw.get("hashtags") or []) if str(h).strip().lstrip("#")][:8] or current_tags
            caption = str(raw.get("caption_body") or row["caption_body"]).strip()[:4500]
            first_cmt = str(raw.get("first_comment") or row["first_comment"]).strip()[:450]

            db.execute(
                """
                UPDATE desk_agent_posts
                SET selected_title = ?, title_options_json = ?, cards_json = ?, caption_body = ?,
                    hashtags_json = ?, first_comment = ?, generator = ?, revision = revision + 1, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (
                    titles[0],
                    json.dumps(titles, ensure_ascii=False),
                    json.dumps(rebuilt, ensure_ascii=False),
                    caption,
                    json.dumps(tags, ensure_ascii=False),
                    first_cmt,
                    used_model,
                    now,
                    post_id,
                    actor["id"],
                ),
            )
            updated_row = db.execute(
                """
                SELECT g.*, a.display_name AS owner_name, p.name AS persona_name
                FROM desk_agent_posts g
                JOIN desk_accounts a ON a.id = g.owner_id
                LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
                WHERE g.id = ?
                """,
                (post_id,),
            ).fetchone()
        return _serialize_post(updated_row)

    @router.delete("/posts/{post_id}")
    def delete_post(post_id: PositiveID, actor: dict = Depends(current_account)):
        with desk.write() as db:
            row = db.execute("SELECT id, owner_id FROM desk_agent_posts WHERE id = ?", (post_id,)).fetchone()
            if not row or int(row["owner_id"]) != int(actor["id"]):
                raise DeskError("找不到这篇图文稿件或无权删除", 404)
            db.execute("DELETE FROM desk_agent_posts WHERE id = ? AND owner_id = ?", (post_id, actor["id"]))
        return {"deleted": post_id}

    @router.post("/posts/{post_id}/cards/{page_no}/image")
    def submit_card_image(
        post_id: PositiveID,
        page_no: Annotated[int, Field(ge=1, le=9)],
        data: CardImageSubmitInput,
        actor: dict = Depends(current_account),
    ):
        now = time.time()
        day_key = shanghai_day_key(now)
        limit = dreamina_daily_limit()
        actor_id = int(actor["id"])
        actor_org = actor.get("org") or "总部"

        # Stage A: Atomic quota reservation & card text update inside short write transaction (0 external I/O)
        with desk.write() as db:
            post = db.execute(
                "SELECT id, owner_id, visual_style, cards_json FROM desk_agent_posts WHERE id = ?",
                (post_id,),
            ).fetchone()
            if not post or int(post["owner_id"]) != actor_id:
                raise DeskError("找不到这篇图文稿件或仅作者本人可生成配图", 404)

            db.execute(
                """
                UPDATE desk_dreamina_tasks
                SET status = 'RESERVE_FAILED', fail_reason = '提交超时已自动退回额度', updated_at = ?
                WHERE account_id = ? AND status = 'RESERVING' AND created_at < ?
                """,
                (now, actor_id, now - RESERVATION_STALE_SECONDS),
            )

            in_flight = db.execute(
                """
                SELECT id, status FROM desk_dreamina_tasks
                WHERE post_id = ? AND page_no = ? AND account_id = ?
                  AND status IN ('RESERVING', 'PENDING', 'PROCESSING')
                  AND created_at >= ?
                ORDER BY id DESC LIMIT 1
                """,
                (post_id, page_no, actor_id, now - 150.0),
            ).fetchone()
            if in_flight and (in_flight["status"] == "RESERVING" or not data.force_regenerate):
                raise DeskError("该页配图正在生成中，请勿重复点击", 409)

            used_cnt = int(
                db.execute(
                    "SELECT COUNT(*) AS cnt FROM desk_dreamina_tasks WHERE account_id = ? AND day_key = ? AND status != 'RESERVE_FAILED'",
                    (actor_id, day_key),
                ).fetchone()["cnt"]
            )
            if used_cnt >= limit:
                raise DeskError(f"今日 2K 精品配图额度（{limit} 张）已用完，明日 0 点自动恢复", 429)

            cards = json.loads(post["cards_json"] or "[]")
            target_card = next((c for c in cards if int(c.get("page_no") or 0) == page_no), None)
            if target_card is None:
                raise DeskError(f"找不到第 {page_no} 页图卡", 404)

            v_style = data.visual_style or post["visual_style"] or "warm_desk"
            if v_style not in VISUAL_STYLES:
                v_style = "warm_desk"
            if data.headline is not None and data.headline.strip():
                target_card["headline"] = data.headline.strip()[:30]
            if data.subtext is not None:
                target_card["subtext"] = data.subtext.strip()[:80]
            if data.scene_desc is not None and data.scene_desc.strip():
                target_card["scene_desc"] = data.scene_desc.strip()[:240]
            target_card["render_text"] = data.render_text

            prompt = build_dreamina_2k_prompt(
                role=str(target_card.get("role") or ("cover" if page_no == 1 else "content")),
                headline=str(target_card.get("headline") or ""),
                subtext=str(target_card.get("subtext") or ""),
                scene_desc=str(target_card.get("scene_desc") or ""),
                visual_style=v_style,
                render_text=bool(target_card.get("render_text", True)),
            )
            target_card["image_prompt"] = prompt

            cur = db.execute(
                """
                INSERT INTO desk_dreamina_tasks(
                    task_id, account_id, org, day_key, post_id, page_no, prompt, size,
                    status, image_url, fail_reason, last_polled_at, created_at, updated_at
                ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, 'RESERVING', '', '', 0, ?, ?)
                """,
                (actor_id, actor_org, day_key, post_id, page_no, prompt, DEFAULT_DREAMINA_SIZE, now, now),
            )
            reservation_id = int(cur.lastrowid)
            target_card["active_reservation_id"] = reservation_id
            target_card["active_task_id"] = ""
            target_card["image_status"] = "processing"
            target_card["fail_reason"] = ""

            db.execute(
                "UPDATE desk_agent_posts SET visual_style = ?, cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                (v_style, json.dumps(cards, ensure_ascii=False), now, post_id),
            )

        # Stage B: Upstream Dreamina HTTP submit completely outside SQLite lock
        try:
            upstream_task_id = submit_dreamina_image_upstream(prompt, size=DEFAULT_DREAMINA_SIZE)
        except Exception as err:
            fail_msg = err.args[0] if isinstance(err, DeskError) and err.args else "连接配图生成服务异常，额度已自动退回"
            fail_ts = time.time()
            with desk.write() as db:
                db.execute(
                    "UPDATE desk_dreamina_tasks SET status = 'RESERVE_FAILED', fail_reason = ?, updated_at = ? WHERE id = ?",
                    (fail_msg, fail_ts, reservation_id),
                )
                latest_post = db.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ?", (post_id,)).fetchone()
                if latest_post:
                    latest_cards = json.loads(latest_post["cards_json"] or "[]")
                    for c in latest_cards:
                        if int(c.get("page_no") or 0) == page_no and int(c.get("active_reservation_id") or 0) == reservation_id:
                            c["image_status"] = "failed"
                            c["fail_reason"] = fail_msg
                    db.execute(
                        "UPDATE desk_agent_posts SET cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                        (json.dumps(latest_cards, ensure_ascii=False), fail_ts, post_id),
                    )
            if isinstance(err, DeskError):
                raise
            raise DeskError(fail_msg, 502) from err

        # Stage C: Bind task_id with generation fencing inside short write lock
        done_ts = time.time()
        with desk.write() as db:
            db.execute(
                "UPDATE desk_dreamina_tasks SET task_id = ?, status = 'PROCESSING', updated_at = ? WHERE id = ?",
                (upstream_task_id, done_ts, reservation_id),
            )
            latest_post = db.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ?", (post_id,)).fetchone()
            out_card = None
            if latest_post:
                latest_cards = json.loads(latest_post["cards_json"] or "[]")
                for c in latest_cards:
                    if int(c.get("page_no") or 0) == page_no and int(c.get("active_reservation_id") or 0) == reservation_id:
                        c["active_task_id"] = upstream_task_id
                        c["image_status"] = "processing"
                        c["fail_reason"] = ""
                db.execute(
                    "UPDATE desk_agent_posts SET cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                    (json.dumps(latest_cards, ensure_ascii=False), done_ts, post_id),
                )
                decorated = _decorate_cards_for_client(post_id, latest_cards)
                out_card = next((c for c in decorated if c["page_no"] == page_no), None)
            quota = _quota_snapshot(db, actor_id, done_ts)

        return {
            "task_id": upstream_task_id,
            "post_id": post_id,
            "page_no": page_no,
            "status": "PROCESSING",
            "card": out_card,
            "quota": quota,
        }

    @router.get("/tasks/{task_id}")
    def poll_image_task(
        task_id: Annotated[str, Field(min_length=4, max_length=120)],
        actor: dict = Depends(current_account),
    ):
        now = time.time()
        with desk.archive.connect() as db:
            t_row = db.execute("SELECT * FROM desk_dreamina_tasks WHERE task_id = ?", (task_id,)).fetchone()
            if not t_row:
                raise DeskError("找不到该配图任务", 404)
            fake_owner_row = {"owner_id": t_row["account_id"], "org": t_row["org"]}
            if not _can_read_row(actor, fake_owner_row):
                raise DeskError("找不到该配图任务", 404)

            current_status = t_row["status"]
            post_id = int(t_row["post_id"]) if t_row["post_id"] else None
            page_no = int(t_row["page_no"])

            if current_status in ("SUCCESS", "FAILED", "RESERVE_FAILED"):
                card_view = None
                if post_id:
                    p_row = db.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ?", (post_id,)).fetchone()
                    if p_row:
                        decorated = _decorate_cards_for_client(post_id, json.loads(p_row["cards_json"] or "[]"))
                        card_view = next((c for c in decorated if c["page_no"] == page_no), None)
                return {
                    "task_id": task_id,
                    "post_id": post_id,
                    "page_no": page_no,
                    "status": current_status,
                    "fail_reason": t_row["fail_reason"] or "",
                    "card": card_view,
                    "quota": _quota_snapshot(db, int(actor["id"]), now),
                }

            if now - float(t_row["last_polled_at"] or 0) < POLL_COOLDOWN_SECONDS:
                return {
                    "task_id": task_id,
                    "post_id": post_id,
                    "page_no": page_no,
                    "status": "PROCESSING",
                    "fail_reason": "",
                    "card": None,
                    "quota": _quota_snapshot(db, int(actor["id"]), now),
                }

        with desk.write() as db:
            db.execute("UPDATE desk_dreamina_tasks SET last_polled_at = ? WHERE task_id = ?", (now, task_id))

        # Outside lock: single non-blocking HTTP query to Dreamina task endpoint
        if now - float(t_row["created_at"]) > 360.0:
            upstream = {"status": "FAILED", "image_url": "", "fail_reason": "配图生成超时，请点击重绘本页"}
        else:
            upstream = query_dreamina_task_upstream(task_id)

        new_status = upstream["status"]
        image_url = upstream["image_url"]
        fail_reason = upstream["fail_reason"]
        if new_status == "SUCCESS":
            try:
                verify_safe_image_url(image_url)
            except DeskError as err:
                new_status = "FAILED"
                image_url = ""
                fail_reason = err.args[0]

        upd_ts = time.time()
        card_view = None
        with desk.write() as db:
            if new_status in ("SUCCESS", "FAILED"):
                db.execute(
                    """
                    UPDATE desk_dreamina_tasks
                    SET status = ?, image_url = ?, fail_reason = ?, updated_at = ?
                    WHERE task_id = ?
                    """,
                    (new_status, image_url, fail_reason, upd_ts, task_id),
                )
            if post_id:
                p_row = db.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ?", (post_id,)).fetchone()
                if p_row:
                    cards = json.loads(p_row["cards_json"] or "[]")
                    changed = False
                    for c in cards:
                        # Task fencing: only mutate card if this task_id is still the active task on that page
                        if int(c.get("page_no") or 0) == page_no and str(c.get("active_task_id") or "") == task_id:
                            if new_status == "SUCCESS":
                                c["image_status"] = "success"
                                c["has_image"] = True
                                c["fail_reason"] = ""
                                changed = True
                            elif new_status == "FAILED":
                                c["image_status"] = "failed"
                                c["fail_reason"] = fail_reason
                                changed = True
                    if changed:
                        db.execute(
                            "UPDATE desk_agent_posts SET cards_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                            (json.dumps(cards, ensure_ascii=False), upd_ts, post_id),
                        )
                    decorated = _decorate_cards_for_client(post_id, cards)
                    card_view = next((c for c in decorated if c["page_no"] == page_no), None)
            quota = _quota_snapshot(db, int(actor["id"]), upd_ts)

        return {
            "task_id": task_id,
            "post_id": post_id,
            "page_no": page_no,
            "status": new_status,
            "fail_reason": fail_reason,
            "card": card_view,
            "quota": quota,
        }

    @router.get("/posts/{post_id}/cards/{page_no}/file")
    def proxy_card_image_file(
        post_id: PositiveID,
        page_no: Annotated[int, Field(ge=1, le=9)],
        disposition: Literal["inline", "attachment"] = Query(default="inline"),
        actor: dict = Depends(current_account),
    ):
        with desk.archive.connect() as db:
            post = db.execute(
                "SELECT id, owner_id, org, selected_title, cards_json FROM desk_agent_posts WHERE id = ?",
                (post_id,),
            ).fetchone()
            if not post or not _can_read_row(actor, post):
                raise DeskError("找不到该配图文件", 404)
            cards = json.loads(post["cards_json"] or "[]")
            card = next((c for c in cards if int(c.get("page_no") or 0) == page_no), None)
            if not card:
                raise DeskError("找不到对应页码的图卡", 404)
            active_task_id = str(card.get("active_task_id") or "")
            if not active_task_id:
                raise DeskError("该页尚未生成配图", 404)
            t_row = db.execute(
                "SELECT status, image_url FROM desk_dreamina_tasks WHERE task_id = ? AND post_id = ?",
                (active_task_id, post_id),
            ).fetchone()
            if not t_row or t_row["status"] != "SUCCESS" or not t_row["image_url"]:
                raise DeskError("配图尚未生成完成", 404)
            source_url = t_row["image_url"]

        raw_bytes, media_type = fetch_safe_image_bytes(source_url)
        ext = ALLOWED_IMAGE_MIMES.get(media_type, ".jpg")
        role_label = "封面" if page_no == 1 else f"内页{page_no - 1}"
        ascii_name = f"note-{post_id}-p{page_no:02d}{ext}"
        utf8_name = quote(f"{page_no:02d}-{role_label}{ext}")
        disp_header = f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"

        return Response(
            content=raw_bytes,
            media_type=media_type,
            headers={
                "Content-Disposition": disp_header,
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'",
                "Cache-Control": "private, max-age=3600",
            },
        )

    return router
