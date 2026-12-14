"""Agent Studio V2: account-linked 1-sentence persona, 2-step methodology note creator, and Dreamina 2K pipeline."""
from __future__ import annotations

import contextlib
from difflib import SequenceMatcher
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
VisualStyleId = Literal["warm_desk", "home_dining", "clean_editorial", "sunny_home"]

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

# Visual styles ONLY control camera angle, lighting, color temperature, and clean typography negative space.
# Subject props MUST come 100% from each card's topic-specific scene_desc (never force generic coffee+notebook!).
VISUAL_STYLES: dict[str, dict[str, str]] = {
    "warm_desk": {
        "label": "自然光生活现场实拍（推荐通用）",
        "desc": "45度人眼微距自然光实拍，真实还原当页具体动作与实物细节，无海报框",
        "prompt_prefix": (
            "45度人眼视角自然光近景真实生活商业摄影，色彩温润真实有生活烟火气，主体焦点锐利、背景自然浅景深虚化"
        ),
    },
    "home_dining": {
        "label": "45°家常烟火餐桌特写",
        "desc": "全画幅刚出锅热气光泽质感，适合家常食养、节气汤水与三餐搭配话题",
        "prompt_prefix": (
            "45度餐桌斜俯视微距自然光美食生活摄影，呈现真实食材与刚出锅家常熟食的温热光泽与细腻肌理，无摆拍假感"
        ),
    },
    "clean_editorial": {
        "label": "清爽双侧实物对照微距",
        "desc": "明亮日光下左右或上下直观实物对比，适合误区辨析、选品对照与办事准备",
        "prompt_prefix": (
            "明亮均匀自然日光下的近景实物对照商业摄影，左右或前后主体对比直观分明，色调干净通透利落"
        ),
    },
    "sunny_home": {
        "label": "阳光居家松弛实景",
        "desc": "通透窗边晨光居家生活质感，适合育儿日常、父母养老与居家健康习惯",
        "prompt_prefix": (
            "明亮通透的居家窗边自然晨光实景摄影，光线柔和温暖，展现真实松弛的中国家庭生活现场"
        ),
    },
}

PRESET_OPTIONS = {
    "positioning_examples": [
        "二胎宝妈，常记录一家四口不折腾的家常食养和带娃看病少跑腿经验",
        "独生女，分享给爸妈备养老、异地就医备案和家庭实用健康避坑清单",
        "35岁职场打工人，记录抗疲劳快手带饭、体检指标日常调理与家庭保障常识",
        "在一线服务很多家庭，习惯用大白话把医保共济和就医办事流程整理成一页清单",
    ],
    "identity_tags": [
        "二胎宝妈", "独生子女养老准备", "家常食养记录者", "健康生活实践者",
        "就医办事少跑腿分享", "家庭健康避坑笔记", "职场打工人自救", "三口之家主理人",
    ],
    "target_audiences": [
        "注重日常食养的家庭主理人", "关心父母看病养老的子女", "给孩子管三餐健康的新手爸妈",
        "久坐疲惫的职场上班族", "想搞懂医保办事流程的普通人", "30-45岁家庭顶梁柱",
    ],
    "focus_topics": [
        "换季家常食养与快手三餐", "日常身体小信号自查与作息调理", "医保共济与异地就医办事清单",
        "体检常见异常指标的生活习惯调整", "独生子女父母养老与照护准备", "家庭基础保障避坑常识",
    ],
    "tone_styles": [
        {"id": "实在唠嗑", "label": "实在唠嗑", "desc": "像身边认真查过资料的朋友聊天，接地气、不说教"},
        {"id": "干货清单", "label": "干货清单", "desc": "开门见山给判断和对照表，看完就想顺手收藏"},
        {"id": "温暖陪伴", "label": "温暖陪伴", "desc": "共情日常家庭小难处，温和讲清准备事项，不吓唬人"},
        {"id": "理性拆解", "label": "理性拆解", "desc": "摆事实讲逻辑，把复杂规则翻译成外行一眼懂的白话"},
    ],
    "visual_styles": [
        {"id": k, "label": v["label"], "desc": v["desc"]}
        for k, v in VISUAL_STYLES.items()
    ],
    "question_capsules": [
        "天冷下班不想大动干戈，有哪些15分钟就能端上桌的热乎家常菜？",
        "冷冻肉直接泡水化冻到底对不对？平时做饭怎么快速解冻又不柴？",
        "医保卡里的个人账户余额怎么绑给爸妈买药看病？手机上几步能办好？",
        "吃完饭总觉得肚子胀爱打嗝，日常三餐哪几样要少碰、哪几样吃了舒服？",
        "带爸妈去外地看病住院，出发前漏做哪一步会少报销一大截？",
        "睡够8小时白天还是累，除了早睡还有哪几个容易忽略的生活小习惯？",
    ],
}

MEDICAL_RISK_RE = re.compile(
    r"(?:三甲|医院|门诊部?|住院部|急诊科?|(?:营养|心内|呼吸|消化|肿瘤|皮肤|妇产|骨|神经|内分泌|儿)科|主任医师|主治医师|遵医嘱|临床诊断|医疗处方|开处方|药方|包治|治愈率)"
)
INSURANCE_RISK_RE = re.compile(
    r"(?:100%赔|包赔|必赔|稳赚|保本高息|秒赔到账|私信我|加我微|加V|微信号|扫码领|点击链接购买)"
)
AI_CLICHE_RE = re.compile(
    r"(?:总而言之|综上所述|值得注意的是|需要指出的是|众所周知|看明白了吗|听懂了吗|建议做好(?:以下)?三件事|评论区点题|揪最多)"
)
INSURANCE_TOPIC_RE = re.compile(r"(?:医保|保单|理赔|报销|医疗险|重疾|意外险|长护险|商业险|投保|续保|免赔|共济|备案)")
ENV_LABEL_CLEAN_RE = re.compile(r"(?:\u5185\u7f51|\u5916\u7f51|intranet|dmz)", re.IGNORECASE)


def clean_env_labels(text: str) -> str:
    if not text:
        return ""
    return ENV_LABEL_CLEAN_RE.sub("工作台", text)


ANGLE_SYSTEM_PROMPT = """你是小红书实战图文主编，正在帮一位普通创作者（根据其「一句话账号人设」）围绕输入话题策划 **3 个差异化高点击切入角度**。

必须严格遵守我们经真实流量验证的 6 条硬方法论：
1. 【先找真痛点与反常点，绝不硬蹭保险】：
   - 先看这件事本身哪里吸引人（反常冲突、切身损失/账单数字、大多数人天天做错的生活细节）。
   - 如果话题是日常饮食、作息、身体小信号或生活常识，**100% 专注讲透健康生活本身，严禁生拉硬拽拐去推销保险或自封“家庭保单整理师”**！只有话题本身就在聊医保办事、就医花费或保障规则时才讲相关经验。
2. 【每个角度必须通过「选题三问」检验】：
   - `who_stops`（① 谁会停）：写出具体哪类人刷到会停一下，以及**他心里冒出的第一句大白话**（如“我家天天就是泡水解冻的，怪不得肉又腥又柴！”）。
   - `inner_value`（② 内页兑现）：点进来第 1 张内页立刻回答什么核心问题，尾页能带走什么可直接照做的清单/对照表。
   - `who_replies`（③ 评论接话）：哪类读者手里有现成的经历、体检数字或生活习惯能顺口接话（给一句真实读者可能会留的接话例子）。
3. 【发布标题 ≤ 20 字大白话 + 首屏绝不泄底】：
   - `draft_title` 严格控制在 **12~20 个字**，一眼看懂，用反差、具体数字或生活痛点提问做钩子。
   - **严禁在标题里把具体答案或底牌提前抖光（不泄底）**！严禁出现“切入点：”“科普一下”“浅谈”等后台黑话。
4. 【封面大字与发布标题分工互补（严禁原样照抄标题）】：
   - `cover_headline`（封面主大字，**6~12 个汉字**）：给最直观的冲突、悬念或结果判断，必须和 `draft_title` **互补提供不同信息**，字面不能简单重复标题！
   - `cover_subtext`（封面副句，**8~18 个汉字**）：补足适用对象、数量或对比条件。
5. 【封面画面必须通过「360px 遮字盲测」+ 严禁万能茶杯笔记本】：
   - `cover_scene`（封面实拍画面描述，28~65字）：把封面缩到手机双列小图、遮住所有字，光看画面也必须一眼看出这篇在讲什么！必须直接拍出这件事里的**具体动作瞬间、左右实物对比或前后变化**。
   - ❌ 严禁示例：“木桌摆放笔记本、钢笔与热茶/咖啡绿植”（套哪篇都行的空洞静物）、“写满字的清单纸/手机密麻小字”（会产生乱码）、“带外边框/红叉绿勾贴纸/卡通小人的科普海报”。
   - ✅ 合格示例：“厨房料理台左右并排对照：左侧水盆泡着发白渗血水的冻肉，右侧密封袋装冻肉在细水流下快速解冻，肉质鲜亮紧实” 或 “45度木质餐桌中央一砂锅刚揭盖热气腾腾的板栗烧鸡特写，汤汁浓郁油亮”。
6. 【合规防限流红线】：
   - 严禁出现具体医院、科室（如营养科/心内科）、主任医师、临床诊断、遵医嘱、开处方等医疗主体词（防无医疗资质账号搜索 0 收录）；严禁点名具体商业保险公司/产品或留导流词。

仅输出严格 JSON 对象，包含 3 个角度（建议分别侧重：①反常识/误区冲突 ②直观对比/省心实操清单 ③切身场景/数字账单）：
{
  "angles": [
    {
      "id": "angle_1",
      "hook_type": "4-6字切口类型（如：反常识误区 / 实物对照清单 / 办事少跑腿）",
      "draft_title": "12-20字不泄底大白话发布标题",
      "cover_headline": "6-12字封面主大字（与发布标题互补不重复）",
      "cover_subtext": "8-18字封面副句（对象/条件/对比）",
      "cover_scene": "通过遮字盲测的具体实物动作或左右对比实拍画面描述（表面禁印任何小字）",
      "who_stops": "具体读者 + 刷到时心里冒出的第一句话",
      "inner_value": "首张内页直接回答什么 + 尾页给什么可收藏清单",
      "who_replies": "读者手头有什么现成经历/习惯可接话（附1句读者留言示例）"
    }
  ]
}"""


POST_SYSTEM_PROMPT = """你是小红书实战爆款图文主编，正在帮创作者按【已确认的账号一句话人设】与【已拍板的切入角度】撰写一套 3:4 竖版图文成稿（默认 4 张卡片；干货极其充实最多 5 张，干货精炼可 3 张，绝不注水凑页）。

必须严格执行以下 6 条铁律：
1. 【严格锁死已选角度与人设，绝不跑题或硬蹭】：
   - 若输入提供了 `confirmed_angle`，第 1 个标题必须沿用 `confirmed_angle.draft_title`，第 1 张封面（`page_no=1, role="cover"`）必须沿用已确认的封面构想，内页紧紧围绕 `confirmed_angle.inner_value` 兑现承诺！
   - 严格贴合创作者的 `account_positioning` 说话，**严禁替创作者编造没提供过的亲身理赔案例或自封“家庭保单整理师”**；非保险话题严禁硬拐保险推销。
2. 【内页按「初次观看者连续产生的疑问」推进（严禁教材目录体）】：
   - `page_no=1`（`role="cover"`）：高点击互补封面。
   - `page_no=2`（`role="content"`，**第 1 张内页**）：**开门见山！第一眼直接回答读者点进来最想知道的核心问题/直接给结论**！严禁写“一、什么是XX / 二、背景原因”这种让人划走的教材铺垫！
   - 中间内页（`role="content"`）：顺着读者看完上一张后自然冒出的下一个追问往下讲（比如“为什么会这样 / 哪几种情况最容易踩坑 / 具体怎么挑”）。
   - 最后一页（`role="summary"`，**尾页**）：固定落到一张**可顺手收藏照做的一页行动核对清单 / 对比速查卡**。
3. 【2K 视觉生图防糊字与去海报味死律（极其重要！）】：
   - 图片由 2K 视觉模型直接渲染，图上文字必须精炼锐利：
     * 普通页 `headline`：**6~12 个汉字**；`subtext`：**10~22 个汉字**（用 `·` 分隔 2~3 个核心短词，不写长句）。
     * 尾页（`role="summary"`）专属清单格式：`headline` **6~11 个汉字**（如“顺手存：3步快手清单”）；`subtext` 用 `｜` 分隔 **2~3 条极简行动短句（每条 ≤11 字，总长严格 ≤36 字，例如：“① 冷藏提前一晚下移｜② 急用套密封袋冲凉水｜③ 切半块留半块别反复冻”）**。
   - 每页 `scene_desc`（30~65字真实摄影画面）：必须直接拍出当页讲的**具体实物、对比或动作瞬间**（遮住字也看得出在讲什么）！
     * **严禁万能空洞静物**（禁“木桌+笔记本+钢笔+茶杯/咖啡+绿植”）；
     * **严禁“画中字”**（拍摄的物体、包装袋、纸张、手机屏幕表面**严禁出现任何印刷小字、手写便签字或表格线**，防止视觉模型生成伪汉字乱码！）；
     * **严禁海报框元素**（禁外边框、活页环、红叉绿勾贴纸、Q版卡通小人、医院宣传栏框、苹果备忘录纯文字底图）。
4. 【图文分工：发布正文绝不当图片复读机】：
   - `caption_body` 严格控制在 **250~450 字（硬上限 ≤ 700 字）**，分段透气（可用 `•` 列 2~3 条补充细节）。
   - **严禁把图片卡片上的文字原封不动重抄一遍**！正文只做 3 件事：
     ① 前两句用真实生活场景或高频痛点自然开口；
     ② 补充图上放不下的关键细节、适用条件边界或省心小窍门；
     ③ 结尾轻量自然顺一句日常记录方向（如“平时常顺手记这类省心家常清单，用得上可以先存着”），**严禁写“评论区点题揪最多安排”防冷启动 0 评尴尬，且正文结尾不要提问（把唯一提问权留给作者首评）**！
5. 【强制去 AI 腔与去爹味（`text-polisher` 活人语感）】：
   - 严禁出现：“总而言之”“综上所述”“值得注意的是”“需要指出的是”“众所周知”；
   - 严禁出现：“不是A，而是B”机械金句排比；
   - 严禁出现：“看明白了吗？”“听懂了吗？”“建议大家做好以下三件事”等爹味居高临下说教。
6. 【独立作者首评（破 0 评）+ 防限流合规红线】：
   - `first_comment`（25~65字）：单独写一条发帖后立刻贴在评论区第 1 条的「作者首评」，围绕 `who_replies` 问一个 90% 读者手头现成有习惯/数字/经历能秒接的低门槛问题（或二选一），语气像朋友随口聊。
   - **全面禁用医疗限流词**：严禁出现具体医院、科室（营养科/心内科/急诊科等）、主任医师、临床诊断、遵医嘱、医疗处方、药方、包治等词（防无医疗资质账号进复审池导致搜索 0 收录）；
   - **全面禁用保险违规词**：严禁点名具体商业保险公司或产品名，严禁承诺“包赔/100%报销”，严禁留“私信我/加V/领资料”等导流词。

仅输出严格 JSON 对象，结构如下：
{
  "title_options": ["已确认主标题（≤20字）", "差异化备选标题2（≤20字）", "差异化备选标题3（≤20字）"],
  "cards": [
    {"page_no": 1, "role": "cover", "headline": "封面主大字6-12字", "subtext": "封面副句8-18字", "scene_desc": "具体实物对比或动作自然光实拍描述（物体表面禁印小字）"},
    {"page_no": 2, "role": "content", "headline": "直接答疑结论6-12字", "subtext": "核心判断短词10-22字", "scene_desc": "对应当页主题的具体实物特写描述（物体表面禁印小字）"},
    {"page_no": 3, "role": "content", "headline": "进阶细节/避坑6-12字", "subtext": "关键区分点10-22字", "scene_desc": "对应当页主题的具体实物对照实拍描述（物体表面禁印小字）"},
    {"page_no": 4, "role": "summary", "headline": "顺手存：行动清单", "subtext": "① 短句一≤11字｜② 短句二≤11字｜③ 短句三≤11字", "scene_desc": "干净清爽的主题实物收尾静物实拍（严禁纸张便签印字）"}
  ],
  "caption_body": "250-450字活人感正文（不重抄图内字、不含#话题行、结尾不提问）",
  "hashtags": ["精准标签1", "精准标签2", "精准标签3", "精准标签4", "精准标签5"],
  "first_comment": "单独发在评论区第1条的低门槛接话首评"
}"""


PERSONA_SYSTEM_PROMPT = """你是新媒体账号定位助手，帮创作者把真实身份与常聊方向整理成简洁自然的小红书主页简介（3~4行大白话，去医疗限流词、去推销腔、禁留联系方式，绝不使用“家庭保单整理师”“财富管家”等低质头衔）。
仅输出严格 JSON：
{
  "name": "亲切账号昵称（4~10字）",
  "positioning_summary": "一句话人设概括（20~50字大白话）",
  "bio_suggestion": "3~4行小红书主页简介（换行分隔）",
  "columns": [
    {"name": "常聊方向1", "desc": "一句话说明", "example_title": "≤20字大白话示范标题"}
  ],
  "voice_sample": "40~60字日常平实说话示范",
  "compliance_tips": ["避开具体医院科室与处方词防未收录", "不点名具体产品不留联系方式", "发布AI配图主动勾选合成声明"]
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
    publishing_account_id INTEGER REFERENCES desk_publishing_accounts(id) ON DELETE SET NULL,
    positioning_snapshot TEXT NOT NULL DEFAULT '',
    angle_json TEXT NOT NULL DEFAULT '{}',
    target_topic TEXT NOT NULL DEFAULT '',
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
CREATE INDEX IF NOT EXISTS desk_agent_posts_pub_acc ON desk_agent_posts(publishing_account_id, updated_at DESC);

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
    status TEXT NOT NULL CHECK(status IN ('RESERVING', 'PENDING', 'PROCESSING', 'FAILED', 'SUCCESS', 'RESERVE_FAILED')),
    image_url TEXT NOT NULL DEFAULT '',
    fail_reason TEXT NOT NULL DEFAULT '',
    last_polled_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS desk_dreamina_tasks_quota ON desk_dreamina_tasks(account_id, day_key, status);
CREATE INDEX IF NOT EXISTS desk_dreamina_tasks_post ON desk_dreamina_tasks(post_id, page_no, id DESC);
"""

POST_SELECT_SQL = """
SELECT g.*,
       a.display_name AS owner_name,
       p.name AS persona_name,
       pa.name AS account_name,
       pa.platform AS account_platform,
       pa.positioning AS account_live_positioning
FROM desk_agent_posts g
JOIN desk_accounts a ON a.id = g.owner_id
LEFT JOIN desk_agent_personas p ON p.id = g.persona_id
LEFT JOIN desk_publishing_accounts pa ON pa.id = g.publishing_account_id
"""


def ensure_agent_studio_schema(desk: EditorialDesk) -> None:
    """Idempotently initialize tables and add V2 columns onto existing SQLite databases without breaking FKs."""
    ensure_publishing_accounts_schema(desk.archive)
    with desk.archive.connect() as conn:
        # Step 1: Ensure base tables exist (for existing DBs, CREATE TABLE IF NOT EXISTS is a no-op on desk_agent_posts)
        conn.executescript(
            """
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
                publishing_account_id INTEGER REFERENCES desk_publishing_accounts(id) ON DELETE SET NULL,
                positioning_snapshot TEXT NOT NULL DEFAULT '',
                angle_json TEXT NOT NULL DEFAULT '{}',
                target_topic TEXT NOT NULL DEFAULT '',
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
        )

    # Step 2: Idempotent column migration for existing V1 desk_agent_posts tables (nullable FK default NULL!)
    with desk.write() as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(desk_agent_posts)").fetchall()}
        if "publishing_account_id" not in cols:
            db.execute(
                "ALTER TABLE desk_agent_posts ADD COLUMN publishing_account_id INTEGER REFERENCES desk_publishing_accounts(id) ON DELETE SET NULL"
            )
        if "positioning_snapshot" not in cols:
            db.execute("ALTER TABLE desk_agent_posts ADD COLUMN positioning_snapshot TEXT NOT NULL DEFAULT ''")
        if "angle_json" not in cols:
            db.execute("ALTER TABLE desk_agent_posts ADD COLUMN angle_json TEXT NOT NULL DEFAULT '{}'")
        if "target_topic" not in cols:
            db.execute("ALTER TABLE desk_agent_posts ADD COLUMN target_topic TEXT NOT NULL DEFAULT ''")
        db.execute(
            "CREATE INDEX IF NOT EXISTS desk_agent_posts_pub_acc ON desk_agent_posts(publishing_account_id, updated_at DESC)"
        )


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
        "User-Agent": "AIMCN-AgentStudio/2.0",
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
        headers={"User-Agent": "AIMCN-AgentStudio/2.0", "Accept": "image/*"},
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
    """Build 1776x2368 2K prompt anchored on concrete topic scene_desc, preventing poster frames & micro-text garbling."""
    style = VISUAL_STYLES.get(visual_style) or VISUAL_STYLES["warm_desk"]
    clean_scene = clean_env_labels(re.sub(r"\s+", " ", (scene_desc or "").strip()))[:200]
    clean_head = clean_env_labels(re.sub(r"[\r\n\"“”]+", " ", (headline or "").strip()))[:20]
    sub_limit = 42 if role == "summary" else 32
    clean_sub = clean_env_labels(re.sub(r"[\r\n\"“”]+", " ", (subtext or "").strip()))[:sub_limit]

    parts = [
        "小红书3:4竖版2K超高清真实摄影图。",
        style["prompt_prefix"] + "。",
    ]
    if clean_scene:
        parts.append(f"核心实拍画面主体（占据画面中下部视觉重心，遮住文字也能一眼看懂主题）：{clean_scene}。")

    if render_text and clean_head:
        if role == "summary":
            parts.append(
                "画面上半部约42%留出干净柔和的浅暖色虚化留白区，在留白区顶部用醒目端正的深色现代粗黑体排版主大字："
                f"“{clean_head}”"
            )
            if clean_sub:
                items = [seg.strip() for seg in re.split(r"[｜|]+", clean_sub) if seg.strip()]
                joined_items = "  ".join(items[:3])
                parts.append(
                    f"，紧接主大字下方整齐纵向排列清晰中等偏大字号黑体核对短句：“{joined_items}”，"
                    "字距行距宽绰舒适、笔画锐利准确无粘连无重影，绝不画表格线框。"
                )
            else:
                parts.append("，文字边缘锐利清晰、笔画准确无错字无重影。")
        else:
            space_hint = (
                "画面顶部约三分之一留出干净通透的浅色虚化呼吸区（不遮挡核心实物主体），"
                if role == "cover"
                else "画面上方留出干净清爽的浅色留白排版区，"
            )
            text_clause = f"{space_hint}用醒目端正的深色现代粗黑体清晰排版中文大字：“{clean_head}”"
            if clean_sub:
                text_clause += f"，紧接下方用精致清晰的中大号黑体排版短句：“{clean_sub}”"
            text_clause += "，文字笔画锐利准确、无错别字、无粘连重影。"
            parts.append(text_clause)
    else:
        parts.append("整幅画面纯粹干净，不包含任何排版文字、字母或水印。")

    parts.append(
        "重要限制：拍摄的实物、器皿、食材、包装或纸张表面严禁出现任何印刷小字、手写便签微缩字或密麻表格；"
        "满画幅真实自然光影，严禁外边框、严禁活页环、严禁红叉绿勾贴纸、严禁Q版卡通小人、严禁医院宣传栏海报框、无水印。"
    )
    return "".join(parts)


def scan_compliance_notices(
    *texts: str,
    caption_body: str = "",
    draft_title: str = "",
    cover_headline: str = "",
) -> list[str]:
    joined = "\n".join(t for t in texts if t)
    notices: list[str] = []

    med_hits = sorted(set(MEDICAL_RISK_RE.findall(joined)))
    if med_hits:
        sample = "、".join(med_hits[:4])
        notices.append(
            f"防搜索未收录提醒：检测到医疗主体或处方词（{sample}）。无医疗资质账号含此类词易被平台收入复审池导致搜不到，建议改为日常口语。"
        )
    ins_hits = sorted(set(INSURANCE_RISK_RE.findall(joined)))
    if ins_hits:
        sample = "、".join(ins_hits[:4])
        notices.append(
            f"合规红线提醒：检测到承诺赔付或导流敏感词（{sample}），发布前请删除或改为客观规则说明。"
        )
    cliche_hits = sorted(set(AI_CLICHE_RE.findall(joined)))
    if cliche_hits:
        sample = "、".join(cliche_hits[:3])
        notices.append(
            f"去 AI 套话提醒：检测到说教或模板词（{sample}），建议删掉换成朋友平时聊天的自然口吻。"
        )
    if draft_title and cover_headline:
        t_norm = re.sub(r"[^\w\u4e00-\u9fff]", "", draft_title)
        c_norm = re.sub(r"[^\w\u4e00-\u9fff]", "", cover_headline)
        if t_norm and c_norm and SequenceMatcher(None, t_norm, c_norm).ratio() > 0.72:
            notices.append("封面与标题互补提醒：当前封面大字与发布标题字面重合较高，建议让封面给直观结果、标题留悬念钩子。")
    if caption_body:
        clean_cap = caption_body.strip()
        if len(clean_cap) > 750:
            notices.append(f"正文字数提醒：当前正文 {len(clean_cap)} 字偏长（建议 250~450 字、上限 ≤750 字），精炼不复读图内文字完播更高。")
        tail_seg = clean_cap[-32:] if len(clean_cap) > 32 else clean_cap
        if "？" in tail_seg or "?" in tail_seg:
            notices.append("首评互动提醒：正文结尾含提问句，建议把全文唯一提问留给「作者首评」，避免分散评论转化。")
    return notices


def _ensure_complementary_cover_headline(draft_title: str, cover_headline: str) -> str:
    t_clean = re.sub(r"[^\w\u4e00-\u9fff]", "", draft_title or "")
    c_clean = re.sub(r"[^\w\u4e00-\u9fff]", "", cover_headline or "")
    if not cover_headline.strip():
        return (draft_title.strip()[:10] + "？")[:12]
    if t_clean and c_clean and SequenceMatcher(None, t_clean, c_clean).ratio() > 0.72:
        # Trim to crisp core phrase so cover & title don't duplicate word-for-word
        parts = [p.strip() for p in re.split(r"[，,！!？?：:；;]", cover_headline) if p.strip()]
        if len(parts) >= 2:
            return parts[-1][:12]
    return cover_headline.strip()[:14]


def _extract_topic_subject(raw_input: str, target_topic: str = "") -> str:
    base = (target_topic or raw_input or "").strip()
    base = re.sub(r"（切入建议：.*?）", "", base)
    base = re.sub(r"\s+", " ", base).strip()
    first_clause = re.split(r"[，。！？!?；;\n]", base)[0].strip()
    return (first_clause[:14] if first_clause else base[:14]) or "日常健康小习惯"


def _fallback_angles(
    *,
    source_kind: str,
    source_input: str,
    target_topic: str,
    positioning: str,
) -> list[dict]:
    subj = _extract_topic_subject(source_input, target_topic)
    short = subj[:9]
    is_ins = bool(INSURANCE_TOPIC_RE.search(f"{subj} {source_input[:120]}"))

    if is_ins:
        return [
            {
                "id": "angle_1",
                "hook_type": "少跑腿避坑",
                "draft_title": f"办「{short}」别白跑！很多人漏了第1步"[:20],
                "cover_headline": "漏这一步白跑一趟",
                "cover_subtext": f"{short} · 手机提前办好再出门"[:18],
                "cover_scene": "明亮桌面上左手拿着社保卡、右手握手机展示清爽的办理进度勾选界面（屏幕无密麻小字），旁放装好的单据透明文件袋",
                "who_stops": f"正准备给家人办{short}的人：“啊？出门前还要先在手机上操作一步？”",
                "inner_value": "第1张内页直接给手机端3分钟办理顺序，尾页附带出门必带材料核对卡",
                "who_replies": "最近刚办过或卡在某一步的读者（例：“我上周去窗口才被提醒要先线上备案，白排半小时”）",
            },
            {
                "id": "angle_2",
                "hook_type": "明白账对照",
                "draft_title": f"同样是{short}，怎么差出好几千块？"[:20],
                "cover_headline": "差在哪3个细节？",
                "cover_subtext": "办前对一遍 · 少花冤枉钱",
                "cover_scene": "自然光桌面上左右并排摆放两份红蓝标签区分的费用结算收纳夹与计算器实物对比，清晰直观（纸面无印刷小字）",
                "who_stops": "担心多花冤枉钱的家庭主理人：“到底哪几个地方容易算漏？”",
                "inner_value": "第1张内页直接拆开最容易吃亏的2个门槛条件，尾页给自查3问清单",
                "who_replies": "算过家里医疗开销账单的读者（例：“异地没备案那次真的少报了一大截”）",
            },
            {
                "id": "angle_3",
                "hook_type": "一页纸清单",
                "draft_title": f"花3分钟理清{short}，关键时刻不抓瞎"[:20],
                "cover_headline": f"{short[:7]}一页理清"[:12],
                "cover_subtext": "条件 · 步骤 · 易忘细节",
                "cover_scene": "阳光窗边桌面整齐分类摆放家庭医保卡夹、彩色索引贴与三份不同颜色的透明资料袋近景实拍（无文字便签）",
                "who_stops": "平时没空研究规则的上班族：“先存下来，家里老人用得上”",
                "inner_value": "第1张内页直接回答谁能用、怎么绑，尾页给3步核对速查卡",
                "who_replies": "给父母办过家庭共济或异地手续的子女（例：“跨省给爸妈买药现在也能直接刷吗？”）",
            },
        ]

    return [
        {
            "id": "angle_1",
            "hook_type": "反常识误区",
            "draft_title": f"关于{short}，原来很多人都做反了？"[:20],
            "cover_headline": "别再这样硬扛了！",
            "cover_subtext": f"{short} · 左右一比就明白"[:18],
            "cover_scene": f"厨房与餐桌自然光近景左右直观实物对比：围绕「{short}」把常见错误做法的食材器皿放左侧、正确清爽的家常做法实物放右侧（表面无小字）",
            "who_stops": f"平时经常遇到{short}困扰的人：“难道我平时一直习惯的做法反而不对？”",
            "inner_value": "第1张内页直接揭晓最容易踩的误区与替代做法，尾页给日常3条顺手行动卡",
            "who_replies": "有同样生活习惯的读者（例：“我家一直都是按左边那样做的，难怪每次效果不好！”）",
        },
        {
            "id": "angle_2",
            "hook_type": "省心实操派",
            "draft_title": f"不用大动干戈！{short}这样安排真省心"[:20],
            "cover_headline": "10分钟家常搞定",
            "cover_subtext": "不折腾 · 好坚持 · 全家爱吃",
            "cover_scene": f"45度木质餐桌近景实拍：刚出锅冒着温热白气的家常熟食主碗C位特写，搭配两小碟清爽配菜与木筷，契合「{short}」浓郁烟火气",
            "who_stops": "怕麻烦、没时间折腾复杂养生法的上班族和宝妈：“这个看起来简单接地气，今晚就能试”",
            "inner_value": "第1张内页直接给最省时间的家常搭配方案，尾页给一周顺手准备清单",
            "who_replies": "平时自己做饭带饭的读者（例：“求问天冷早上来不及的话，前一天晚上备好行不行？”）",
        },
        {
            "id": "angle_3",
            "hook_type": "自查对照卡",
            "draft_title": f"碰到{short}先别慌，对照这3点自查"[:20],
            "cover_headline": "先看这3个小信号",
            "cover_subtext": "日常调作息 · 少走弯路",
            "cover_scene": f"清晨柔和阳光洒在居家窗台，温水玻璃杯、当季新鲜果蔬与透气家居日常物件构成「{short}」舒缓生活现场特写（无任何印刷字）",
            "who_stops": f"最近刚好有{short}感受的读者：“看看我中了哪几条”",
            "inner_value": "第1张内页直接给3个可马上对照的生活习惯诱因，尾页给早晚微调清单",
            "who_replies": "想对号入座聊聊自己作息的读者（例：“第2条简直在演我，一熬夜第二天准这样”）",
        },
    ]


def _fallback_persona(data: "PersonaGenerateInput", display_name: str) -> dict:
    base_name = clean_env_labels((data.name or display_name or "生活笔记").strip())[:12]
    tags = [clean_env_labels(t) for t in (data.identity_tags[:3] or ["健康生活记录者"])]
    auds = [clean_env_labels(t) for t in (data.target_audiences[:2] or ["普通家庭"])]
    topics = [clean_env_labels(t) for t in (data.focus_topics[:3] or ["家常食养与作息", "就医办事少跑腿", "日常健康避坑"])]
    exp = clean_env_labels((data.experience_note or "平时喜欢把家里实测好用的健康习惯和办事流程记成明白清单").strip())
    return {
        "name": base_name,
        "positioning_summary": f"{'、'.join(tags)}，常结合自身经历给{'、'.join(auds)}分享{topics[0]}与实用避坑清单。",
        "bio_suggestion": "\n".join([
            f"👋 {' · '.join(tags)}",
            f"📝 {exp[:22]}",
            f"💡 常聊：{' / '.join(topics[:2])}",
            "❤️ 说大白话、记实在账，有用就顺手存下",
        ]),
        "columns": [
            {"name": "家常不折腾", "desc": f"用省心好坚持的方式记录{topics[0]}", "example_title": "不用早起折腾！家常三餐这样搭省心又舒服"},
            {"name": "办事少跑腿", "desc": "把容易漏的步骤整理成一页核对卡", "example_title": "带家人办事别白跑！出门前先花2分钟核对这一步"},
            {"name": "日常小避坑", "desc": "普通家庭容易忽略的生活误区对照", "example_title": "天天都在做的小习惯，原来很多人都弄反了？"},
        ],
        "voice_sample": "平时家里遇到这类小问题，我习惯先把最容易踩的坑捋成两三条记下来，省得临时手忙脚乱。",
        "compliance_tips": [
            "正文与简介避开具体医院、科室、遵医嘱等医疗主体词，防平台搜索未收录",
            "不点名具体商业保险产品或公司，不承诺赔付结果，不留联系方式",
            "发布 AI 辅助生成的配图时，主动勾选平台合成内容声明",
        ],
    }


def _fallback_post(
    data: "PostCreateInput",
    positioning: str,
    account_name: str,
) -> dict:
    subj = _extract_topic_subject(data.source_input, data.target_topic)
    short = subj[:10]
    angle = data.selected_angle
    is_ins = bool(INSURANCE_TOPIC_RE.search(f"{subj} {data.source_input[:120]}"))

    confirmed_title = (
        (data.selected_title or "").strip()
        or (angle.draft_title.strip() if angle and angle.draft_title else "")
    )

    if is_ins:
        default_titles = [
            f"办「{short}」别白跑！很多人漏了第1步"[:20],
            f"花3分钟理清{short}，家人办事少走弯路"[:20],
            f"关于{short}，出门前先核对这3个细节"[:20],
        ]
        titles = [confirmed_title] + [t for t in default_titles if t != confirmed_title] if confirmed_title else default_titles
        cards = [
            {
                "page_no": 1,
                "role": "cover",
                "headline": (angle.cover_headline if angle and angle.cover_headline else "漏这一步白跑一趟")[:12],
                "subtext": (angle.cover_subtext if angle and angle.cover_subtext else f"{short} · 办前3分钟自查")[:20],
                "scene_desc": (
                    angle.cover_scene
                    if angle and angle.cover_scene
                    else "自然光桌面上左手持社保卡、右手拿手机展示清爽的办理勾选进度界面（无密麻小字），旁放透明单据收纳袋"
                ),
            },
            {
                "page_no": 2,
                "role": "content",
                "headline": "先给结论：线上就能预办",
                "subtext": "先绑关系或备案 · 再去现场直接刷",
                "scene_desc": "明亮窗边桌面近景：两张家庭成员社保卡并排放在手机旁，画面清爽直观展现绑定共用关系（表面无印刷小字）",
            },
            {
                "page_no": 3,
                "role": "content",
                "headline": "最容易卡壳的2个细节",
                "subtext": "看清统筹区范围 · 留好结算原始单据",
                "scene_desc": "双侧实物对照摄影：左侧为整理归类的三色透明单据夹整齐利落，右侧为杂乱揉皱的纸团对比鲜明（纸面无字）",
            },
            {
                "page_no": 4,
                "role": "summary",
                "headline": "顺手存：3步核对清单",
                "subtext": "① 出门前手机先查备案｜② 核对本人与家人卡状态｜③ 单据拍照按月归档",
                "scene_desc": "阳光桌面上分类收纳好的蓝色家庭证件夹与洁净回形针静物实拍，色调清爽干练（无便签印刷字）",
            },
        ]
        body = (
            f"身边不少朋友等到急着带家人办事时，才临时去查「{short}」怎么弄，结果到了现场才发现少做了一步线上操作。\n\n"
            "把平时最容易漏的几个关键细节补在下面，办之前顺手对一眼：\n"
            "• 很多基础绑定和跨区备案现在直接在官方小程序或 App 就能花两三分钟提交，不用专门跑线下窗口排队；\n"
            "• 留意区分“个人账户余额共济”和“报销待遇标准”是两码事——绑了共济是用卡里余额帮家人付自付部分，报销比例依然按看病那位家人的参保地规则算；\n"
            "• 每次结算完的发票、费用明细单顺手在手机相册建个单独相册拍下来，后续要查账或补手续时省心太多。\n\n"
            "各地具体细则略有差别，实际办理时以当地官方页面提示和具体条款为准。平时常顺手记这类少跑腿的家常办事清单，用得上可以先存着。"
        )
        tags = ["医保办事常识", "少跑腿清单", "家庭实用经验", "异地就医准备", "生活避坑笔记"]
        first_cmt = "你们上次给家里老人或孩子办这类手续时，是在手机上直接搞定的，还是跑了一趟线下才办好？"
    else:
        default_titles = [
            f"关于{short}，原来很多人都做反了？"[:20],
            f"不用大动干戈！{short}这样安排真省心"[:20],
            f"碰到{short}别瞎折腾，记住这3个小习惯"[:20],
        ]
        titles = [confirmed_title] + [t for t in default_titles if t != confirmed_title] if confirmed_title else default_titles
        cards = [
            {
                "page_no": 1,
                "role": "cover",
                "headline": (angle.cover_headline if angle and angle.cover_headline else "别再这样硬扛了！")[:12],
                "subtext": (angle.cover_subtext if angle and angle.cover_subtext else f"{short} · 家常省心做法")[:20],
                "scene_desc": (
                    angle.cover_scene
                    if angle and angle.cover_scene
                    else f"45度木质餐桌自然光近景：围绕「{short}」呈现刚出锅热气腾腾的家常熟食碗与清爽时蔬直观搭配（无任何印刷字）"
                ),
            },
            {
                "page_no": 2,
                "role": "content",
                "headline": "直接说答案：先减负再补",
                "subtext": "停掉常见踩坑习惯 · 比买一堆补品管用",
                "scene_desc": "明亮厨房台面左右实物对照：左侧油腻重口外卖盒推远，右侧清爽温热的杂粮饭与家常炖菜近景特写",
            },
            {
                "page_no": 3,
                "role": "content",
                "headline": "平时最容易忽略的细节",
                "subtext": "做法越简单 · 越能天天坚持下来",
                "scene_desc": "清晨阳光餐桌实拍：分装整齐的新鲜当季食材与温热白瓷汤碗，带着自然水珠与温润生活烟火气",
            },
            {
                "page_no": 4,
                "role": "summary",
                "headline": "顺手存：日常3条清单",
                "subtext": "① 三餐七分饱少油腻｜② 趁热吃熟食少生冷｜③ 睡前留半小时松弛",
                "scene_desc": "温暖居家餐桌收尾实景：干净清透的温水杯与新鲜柠檬片、当季时令蔬果自然光微距（无任何纸张文字）",
            },
        ]
        body = (
            f"前阵子跟家里人聊起「{short}」，发现越是天天碰到的小事，大家越容易凭老习惯硬扛，或者一时兴起搞一套特别复杂的计划，坚持两天就累得放弃了。\n\n"
            "图片里放了最核心的判断，这里补几个平时实操下来更好坚持的小细节：\n"
            "• 先做减法比盲目做加法管用得多——把最耗精力的那个小习惯换掉，身体往往两三天就能感觉到轻松一点；\n"
            "• 家里做饭不用追求花哨食材，菜市场随手买得到的应季家常菜，少放重油重糖、趁热乎吃，脾胃和精神头都会舒服不少；\n"
            "• 每个人日常作息和体质底子不同，如果遇到持续不舒服的情况，还是及时找专业人士当面评估更稳妥。\n\n"
            "平时常记录这类不折腾的家常食养与生活小习惯，觉得顺手可以先存下来对照试试。"
        )
        tags = ["家常食养记录", "不折腾健康习惯", "日常生活小窍门", "打工人自救指南", "健康生活笔记"]
        first_cmt = f"碰到「{short}」这种情况，你们平时一般是怎么处理的？有没有试过简单好坚持的土办法？"

    return {
        "title_options": titles[:3],
        "cards": cards,
        "caption_body": body,
        "hashtags": tags,
        "first_comment": first_cmt,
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
    visual_style: VisualStyleId = "warm_desk"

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


class AccountPositioningUpdateInput(StudioInput):
    positioning: str = Field(min_length=2, max_length=800)
    revision: PositiveID | None = None


class SelectedAngleInput(StudioInput):
    id: str = Field(default="angle_1", max_length=32)
    hook_type: str = Field(default="", max_length=32)
    draft_title: str = Field(min_length=2, max_length=60)
    cover_headline: str = Field(default="", max_length=30)
    cover_subtext: str = Field(default="", max_length=60)
    cover_scene: str = Field(default="", max_length=240)
    who_stops: str = Field(default="", max_length=200)
    inner_value: str = Field(default="", max_length=200)
    who_replies: str = Field(default="", max_length=200)


class AnglesGenerateInput(StudioInput):
    publishing_account_id: PositiveID | None = None
    custom_positioning: str = Field(default="", max_length=800)
    source_kind: Literal["hotspot", "question", "imitate"] = "question"
    source_input: str = Field(min_length=2, max_length=3500)
    target_topic: str = Field(default="", max_length=200)
    topic_id: PositiveID | None = None


class PostCreateInput(StudioInput):
    publishing_account_id: PositiveID | None = None
    custom_positioning: str = Field(default="", max_length=800)
    persona_id: PositiveID | None = None
    source_kind: Literal["hotspot", "question", "imitate"] = "question"
    source_input: str = Field(min_length=2, max_length=3500)
    target_topic: str = Field(default="", max_length=200)
    topic_id: PositiveID | None = None
    selected_angle: SelectedAngleInput | None = None
    selected_title: str | None = Field(default=None, max_length=60)
    visual_style: VisualStyleId | None = None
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
    visual_style: VisualStyleId = "warm_desk"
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
    visual_style: VisualStyleId | None = None
    render_text: bool = True
    force_regenerate: bool = True


def _serialize_persona(row) -> dict:
    keys = row.keys()
    return {
        "id": int(row["id"]),
        "owner_id": int(row["owner_id"]),
        "owner_name": row["owner_name"] if "owner_name" in keys else "",
        "org": row["org"] or "总部",
        "publishing_account_id": int(row["publishing_account_id"]) if row["publishing_account_id"] else None,
        "account_name": (row["account_name"] if "account_name" in keys else None) or "",
        "account_platform": (row["account_platform"] if "account_platform" in keys else None) or "",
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


def _decorate_cards_for_client(post_id: int, cards: list[dict], *, post_updated_at: float | None = None) -> list[dict]:
    out: list[dict] = []
    total = len(cards)
    now_ts = time.time()
    is_stale_reserving = bool(
        post_updated_at is not None and (now_ts - float(post_updated_at)) > RESERVATION_STALE_SECONDS
    )
    for idx, raw in enumerate(cards, start=1):
        page_no = int(raw.get("page_no") or idx)
        status = str(raw.get("image_status") or "idle")
        active_task = str(raw.get("active_task_id") or "")
        fail_reason = str(raw.get("fail_reason") or "")
        if status == "processing" and not active_task and is_stale_reserving:
            status = "failed"
            fail_reason = fail_reason or "配图任务提交超时，请点击重绘"
        has_ready_img = status == "success" and bool(raw.get("has_image") or raw.get("active_task_id"))
        base_file = f"/api/v1/desk/agent-studio/posts/{post_id}/cards/{page_no}/file"
        token_q = quote(active_task or str(int(now_ts)))
        default_role = "cover" if page_no == 1 else ("summary" if page_no == total and total >= 3 else "content")
        role = raw.get("role") if raw.get("role") in ("cover", "content", "summary") else default_role
        out.append({
            "page_no": page_no,
            "role": role,
            "headline": str(raw.get("headline") or ""),
            "subtext": str(raw.get("subtext") or ""),
            "scene_desc": str(raw.get("scene_desc") or ""),
            "render_text": bool(raw.get("render_text", True)),
            "image_prompt": str(raw.get("image_prompt") or ""),
            "active_task_id": active_task,
            "image_status": status,
            "fail_reason": fail_reason,
            "preview_url": f"{base_file}?disposition=inline&v={token_q}" if has_ready_img else "",
            "download_url": f"{base_file}?disposition=attachment&v={token_q}" if has_ready_img else "",
        })
    return out


def _serialize_post(row, *, include_cards: bool = True) -> dict:
    keys = row.keys()
    post_id = int(row["id"])
    raw_cards = json.loads(row["cards_json"] or "[]")
    post_upd = float(row["updated_at"]) if ("updated_at" in keys and row["updated_at"]) else None
    cards = _decorate_cards_for_client(post_id, raw_cards, post_updated_at=post_upd) if include_cards else []
    ready_count = sum(1 for c in raw_cards if c.get("image_status") == "success")
    hashtags = json.loads(row["hashtags_json"] or "[]")
    caption = row["caption_body"] or ""
    first_comment = row["first_comment"] or ""
    selected_title = row["selected_title"] or ""
    cover_headline = str(raw_cards[0].get("headline") or "") if raw_cards else ""
    card_texts = " ".join(f"{c.get('headline', '')} {c.get('subtext', '')}" for c in raw_cards)
    notices = scan_compliance_notices(
        selected_title,
        caption,
        first_comment,
        card_texts,
        caption_body=caption,
        draft_title=selected_title,
        cover_headline=cover_headline,
    )
    pub_acc_id = int(row["publishing_account_id"]) if ("publishing_account_id" in keys and row["publishing_account_id"]) else None
    acc_name = (row["account_name"] if "account_name" in keys else None) or ""
    acc_platform = (row["account_platform"] if "account_platform" in keys else None) or ""
    persona_name = (row["persona_name"] if "persona_name" in keys else None) or ""
    pos_snap = (row["positioning_snapshot"] if "positioning_snapshot" in keys else None) or ""
    if not pos_snap and "account_live_positioning" in keys and row["account_live_positioning"]:
        pos_snap = row["account_live_positioning"]
    try:
        angle_obj = json.loads((row["angle_json"] if "angle_json" in keys else "") or "{}")
        if not isinstance(angle_obj, dict):
            angle_obj = {}
    except ValueError:
        angle_obj = {}

    return {
        "id": post_id,
        "owner_id": int(row["owner_id"]),
        "owner_name": row["owner_name"] if "owner_name" in keys else "",
        "org": row["org"] or "总部",
        "publishing_account_id": pub_acc_id,
        "account_name": acc_name,
        "account_platform": acc_platform,
        "positioning_snapshot": pos_snap,
        "selected_angle": angle_obj,
        "target_topic": (row["target_topic"] if "target_topic" in keys else "") or "",
        "persona_id": int(row["persona_id"]) if row["persona_id"] else None,
        "persona_name": acc_name or persona_name,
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


def _normalize_generated_cards(
    raw_cards: list,
    visual_style: str,
    *,
    topic_subject: str = "",
    locked_cover: SelectedAngleInput | None = None,
) -> list[dict]:
    normalized: list[dict] = []
    if not isinstance(raw_cards, list):
        raw_cards = []
    valid_items = [c for c in raw_cards[:5] if isinstance(c, dict)]
    total = len(valid_items)
    subj_hint = topic_subject or "日常生活场景"

    for idx, item in enumerate(valid_items, start=1):
        if idx == 1:
            role = "cover"
        elif idx == total and total >= 3:
            role = "summary"
        else:
            role = str(item.get("role") or "content")
            if role not in ("content", "summary"):
                role = "content"

        headline = clean_env_labels(str(item.get("headline") or item.get("title") or f"关键要点 {idx}").strip())[:20]
        sub_cap = 46 if role == "summary" else 36
        subtext = clean_env_labels(str(item.get("subtext") or item.get("subtitle") or item.get("body") or "").strip())[:sub_cap]
        scene_desc = clean_env_labels(
            str(
                item.get("scene_desc")
                or item.get("visual_concept")
                or f"围绕「{subj_hint}」的真实生活现场实物近景自然光摄影（表面无任何印刷小字）"
            ).strip()
        )[:200]

        # Enforce [B-2]: Page 1 cover strictly inherits user-confirmed angle cover design & visual blind-test scene
        if idx == 1 and locked_cover is not None:
            if locked_cover.cover_headline.strip():
                headline = clean_env_labels(locked_cover.cover_headline.strip())[:20]
            if locked_cover.cover_subtext.strip():
                subtext = clean_env_labels(locked_cover.cover_subtext.strip())[:36]
            if locked_cover.cover_scene.strip():
                scene_desc = clean_env_labels(locked_cover.cover_scene.strip())[:200]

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


def _normalize_angles_output(
    raw_angles: list,
    *,
    fallback_list: list[dict],
) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw_angles, list):
        raw_angles = []
    for idx, item in enumerate(raw_angles[:3], start=1):
        if not isinstance(item, dict):
            continue
        fb = fallback_list[(idx - 1) % len(fallback_list)]
        draft_title = clean_env_labels(str(item.get("draft_title") or item.get("title") or fb["draft_title"]).strip())
        draft_title = re.sub(r"^(?:切入点|拟定标题|标题)[：:\s]*", "", draft_title)[:22]
        raw_cover_head = clean_env_labels(str(item.get("cover_headline") or fb["cover_headline"]).strip())
        cover_head = _ensure_complementary_cover_headline(draft_title, raw_cover_head)
        cover_sub = clean_env_labels(str(item.get("cover_subtext") or fb["cover_subtext"]).strip())[:22]
        cover_scene = clean_env_labels(str(item.get("cover_scene") or fb["cover_scene"]).strip())[:200]
        out.append({
            "id": f"angle_{idx}",
            "hook_type": clean_env_labels(str(item.get("hook_type") or fb["hook_type"]).strip())[:16],
            "draft_title": draft_title or fb["draft_title"],
            "cover_headline": cover_head or fb["cover_headline"],
            "cover_subtext": cover_sub or fb["cover_subtext"],
            "cover_scene": cover_scene or fb["cover_scene"],
            "who_stops": clean_env_labels(str(item.get("who_stops") or fb["who_stops"]).strip())[:160],
            "inner_value": clean_env_labels(str(item.get("inner_value") or fb["inner_value"]).strip())[:160],
            "who_replies": clean_env_labels(str(item.get("who_replies") or fb["who_replies"]).strip())[:160],
        })
    while len(out) < 3 and len(fallback_list) >= 3:
        nxt = dict(fallback_list[len(out)])
        nxt["id"] = f"angle_{len(out) + 1}"
        out.append(nxt)
    return out[:3]


def agent_studio_router(desk: EditorialDesk, current_account) -> APIRouter:
    ensure_agent_studio_schema(desk)
    router = APIRouter(prefix="/agent-studio", tags=["代理人创作台"])
    guard_mutex = threading.Lock()
    in_flight_users: set[int] = set()

    @contextlib.contextmanager
    def _user_llm_guard(account_id: int):
        uid = int(account_id)
        with guard_mutex:
            if uid in in_flight_users:
                raise DeskError("AI 正在为你生成中，请稍候片刻勿重复点击", 409)
            in_flight_users.add(uid)
        try:
            yield
        finally:
            with guard_mutex:
                in_flight_users.discard(uid)

    def _verify_owned_publishing_account(db, actor: dict, publishing_account_id: int | None) -> dict | None:
        if publishing_account_id is None:
            return None
        acc = db.execute(
            """
            SELECT id, owner_id, org, name, platform, platform_account, profile_url, positioning, active, revision
            FROM desk_publishing_accounts WHERE id = ?
            """,
            (publishing_account_id,),
        ).fetchone()
        if acc is None or int(acc["owner_id"]) != int(actor["id"]):
            raise DeskError("仅可使用或修改你本人名下登记的发布账号", 403)
        actor_org = actor.get("org") or "总部"
        if actor_org != "总部" and (acc["org"] or "总部") != actor_org:
            raise DeskError("不可跨机构绑定发布账号", 403)
        return dict(acc)

    def _resolve_account_and_positioning(
        db,
        actor: dict,
        *,
        publishing_account_id: int | None,
        custom_positioning: str,
        persona_id: int | None = None,
    ) -> tuple[dict | None, dict | None, str, str]:
        """Resolve (publishing_account_dict, legacy_persona_dict, account_display_name, effective_positioning)."""
        acc_dict: dict | None = None
        persona_dict: dict | None = None

        if publishing_account_id is not None:
            acc_dict = _verify_owned_publishing_account(db, actor, publishing_account_id)

        if persona_id is not None:
            p_row = db.execute("SELECT * FROM desk_agent_personas WHERE id = ?", (persona_id,)).fetchone()
            if not p_row or int(p_row["owner_id"]) != int(actor["id"]):
                raise DeskError("所选人设记录不存在或不属于当前账号", 404)
            persona_dict = _serialize_persona(p_row)
            if acc_dict is None and persona_dict.get("publishing_account_id"):
                actor_org = actor.get("org") or "总部"
                maybe_acc = db.execute(
                    """
                    SELECT id, owner_id, org, name, platform, platform_account, profile_url, positioning, active, revision
                    FROM desk_publishing_accounts WHERE id = ? AND owner_id = ?
                    """,
                    (persona_dict["publishing_account_id"], actor["id"]),
                ).fetchone()
                if maybe_acc and (actor_org == "总部" or (maybe_acc["org"] or "总部") == actor_org):
                    acc_dict = dict(maybe_acc)

        if acc_dict is None and not custom_positioning.strip() and persona_dict is None:
            actor_org = actor.get("org") or "总部"
            if actor_org == "总部":
                first_acc = db.execute(
                    """
                    SELECT id, owner_id, org, name, platform, platform_account, profile_url, positioning, active, revision
                    FROM desk_publishing_accounts
                    WHERE owner_id = ? AND active = 1
                    ORDER BY updated_at DESC, id DESC LIMIT 1
                    """,
                    (actor["id"],),
                ).fetchone()
            else:
                first_acc = db.execute(
                    """
                    SELECT id, owner_id, org, name, platform, platform_account, profile_url, positioning, active, revision
                    FROM desk_publishing_accounts
                    WHERE owner_id = ? AND active = 1 AND org = ?
                    ORDER BY updated_at DESC, id DESC LIMIT 1
                    """,
                    (actor["id"], actor_org),
                ).fetchone()
            if first_acc:
                acc_dict = dict(first_acc)

        effective_pos = (
            custom_positioning.strip()
            or (acc_dict["positioning"].strip() if acc_dict and acc_dict.get("positioning") else "")
            or (persona_dict["positioning_summary"].strip() if persona_dict and persona_dict.get("positioning_summary") else "")
            or "关注日常健康生活、家常食养与实用办事避坑清单的真实分享者"
        )
        display_name = (
            (acc_dict["name"] if acc_dict else "")
            or (persona_dict["name"] if persona_dict else "")
            or actor["display_name"]
        )
        return acc_dict, persona_dict, display_name, clean_env_labels(effective_pos)[:800]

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
                        f"{POST_SELECT_SQL} WHERE g.org = ? ORDER BY g.updated_at DESC, g.id DESC LIMIT 40",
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
                        f"{POST_SELECT_SQL} ORDER BY g.updated_at DESC, g.id DESC LIMIT 40"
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
                    f"{POST_SELECT_SQL} WHERE g.owner_id = ? ORDER BY g.updated_at DESC, g.id DESC LIMIT 30",
                    (actor["id"],),
                ).fetchall()

            actor_org = actor.get("org") or "总部"
            if actor_org == "总部":
                my_accounts = db.execute(
                    """
                    SELECT id, platform, name, platform_account, profile_url, positioning, active, org, revision
                    FROM desk_publishing_accounts
                    WHERE owner_id = ? AND active = 1
                    ORDER BY updated_at DESC, id DESC
                    """,
                    (actor["id"],),
                ).fetchall()
            else:
                my_accounts = db.execute(
                    """
                    SELECT id, platform, name, platform_account, profile_url, positioning, active, org, revision
                    FROM desk_publishing_accounts
                    WHERE owner_id = ? AND active = 1 AND org = ?
                    ORDER BY updated_at DESC, id DESC
                    """,
                    (actor["id"], actor_org),
                ).fetchall()
            inactive_cnt_row = db.execute(
                "SELECT COUNT(*) AS cnt FROM desk_publishing_accounts WHERE owner_id = ? AND active = 0",
                (actor["id"],),
            ).fetchone()
            last_pos_row = db.execute(
                """
                SELECT positioning_snapshot FROM desk_agent_posts
                WHERE owner_id = ? AND positioning_snapshot != ''
                ORDER BY updated_at DESC, id DESC LIMIT 1
                """,
                (actor["id"],),
            ).fetchone()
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
            "inactive_account_count": int(inactive_cnt_row["cnt"] or 0),
            "last_custom_positioning": (last_pos_row["positioning_snapshot"] if last_pos_row else "") or "",
            "personas": [_serialize_persona(r) for r in persona_rows],
            "posts": [_serialize_post(r, include_cards=True) for r in post_rows],
        }

    @router.patch("/accounts/{account_id}/positioning")
    def update_owned_account_positioning(
        account_id: PositiveID,
        data: AccountPositioningUpdateInput,
        actor: dict = Depends(current_account),
    ):
        now = time.time()
        clean_pos = clean_env_labels(data.positioning.strip())[:800]
        if len(clean_pos) < 2:
            raise DeskError("请用一句话填写账号人设或常聊方向（至少 2 个字）", 422)

        with desk.write() as db:
            acc = _verify_owned_publishing_account(db, actor, account_id)
            if data.revision is not None and int(acc["revision"]) != int(data.revision):
                raise DeskError("该账号定位刚在其他窗口更新过，请刷新页面后重试", 409)
            db.execute(
                """
                UPDATE desk_publishing_accounts
                SET positioning = ?, updated_at = ?, revision = revision + 1
                WHERE id = ? AND owner_id = ?
                """,
                (clean_pos, now, account_id, actor["id"]),
            )
            desk.activity(db, int(actor["id"]), "agent_account_positioning_update", account_id)
            updated = db.execute(
                """
                SELECT id, platform, name, platform_account, profile_url, positioning, active, org, revision
                FROM desk_publishing_accounts WHERE id = ?
                """,
                (account_id,),
            ).fetchone()

        notices = scan_compliance_notices(clean_pos)
        return {"account": dict(updated), "compliance_notices": notices}

    @router.get("/hotspots")
    def list_agent_hotspots(
        account_id: PositiveID | None = None,
        persona_id: PositiveID | None = None,
        positioning: str = Query(default="", max_length=400),
        actor: dict = Depends(current_account),
    ):
        now = time.time()
        cutoff_snap = int(now - 72 * 3600)
        focus_texts: list[str] = []
        if positioning.strip():
            focus_texts.append(positioning.strip())

        with desk.archive.connect() as db:
            if account_id:
                acc_row = db.execute(
                    "SELECT owner_id, org, positioning FROM desk_publishing_accounts WHERE id = ?",
                    (account_id,),
                ).fetchone()
                if acc_row and _can_read_row(actor, acc_row) and acc_row["positioning"]:
                    focus_texts.append(acc_row["positioning"])
            if persona_id:
                p_row = db.execute(
                    "SELECT owner_id, org, focus_topics_json, target_audiences_json, positioning_summary FROM desk_agent_personas WHERE id = ?",
                    (persona_id,),
                ).fetchone()
                if p_row and _can_read_row(actor, p_row):
                    focus_texts.extend(json.loads(p_row["focus_topics_json"] or "[]"))
                    focus_texts.extend(json.loads(p_row["target_audiences_json"] or "[]"))
                    if p_row["positioning_summary"]:
                        focus_texts.append(p_row["positioning_summary"])

            items: list[dict] = []
            seen_titles: set[str] = set()
            has_eval_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_ai_evaluated_topics'"
            ).fetchone()
            if has_eval_table:
                eval_rows = db.execute(
                    """
                    SELECT e.topic_id, e.tracks_json, e.anchor, e.direction, e.category, e.base_angle, e.last_snapshot_id,
                           (SELECT h.title FROM hourly_entries h WHERE h.topic_id = e.topic_id ORDER BY h.snapshot_id DESC, h.rank ASC LIMIT 1) AS raw_title
                    FROM desk_ai_evaluated_topics e
                    WHERE e.eligible = 1 AND e.last_snapshot_id >= ?
                    ORDER BY e.last_snapshot_id DESC, e.best_rank ASC
                    LIMIT 28
                    """,
                    (cutoff_snap,),
                ).fetchall()
                for r in eval_rows:
                    tracks = json.loads(r["tracks_json"] or "[]")
                    if not any(t in ("health", "insurance") for t in tracks):
                        continue
                    raw_title = clean_env_labels((r["raw_title"] or "").strip())
                    if not raw_title or raw_title in seen_titles:
                        continue
                    seen_titles.add(raw_title)
                    track_label = "医保与保障" if "insurance" in tracks or r["direction"] == "health_insurance" else "健康生活"
                    clean_angle = re.sub(r"^切入点[：:\s]*", "", clean_env_labels((r["base_angle"] or raw_title).strip()))
                    items.append({
                        "topic_id": int(r["topic_id"]),
                        "title": raw_title,
                        "suggested_angle": clean_angle,
                        "anchor": clean_env_labels((r["anchor"] or "贴近日常健康与家庭实用决策").strip()),
                        "track_label": clean_env_labels(r["category"] or track_label),
                    })
                    if len(items) >= 12:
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
                        title = clean_env_labels((r["title"] or "").strip())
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
                            "anchor": clean_env_labels((r["summary"] or "结合日常健康习惯与生活场景切入").strip()[:60]),
                            "track_label": "医保与保障" if "health_insurance" in dirs else "健康热点",
                        })
                        if len(items) >= 12:
                            break

        if not items:
            items = [
                {
                    "topic_id": None,
                    "title": "换季昼夜温差大，打工人一周快手热乎三餐怎么搭不折腾？",
                    "suggested_angle": "早起10分钟搞定一周家常热乎带饭，不啃冷沙拉",
                    "anchor": "家常熟食清单，天然高收藏高留存",
                    "track_label": "季节食养常青题",
                },
                {
                    "topic_id": None,
                    "title": "职工医保个人账户家庭共济扩围，家人看病买药怎么绑？",
                    "suggested_angle": "医保卡里的钱怎么给爸妈用？手机3步办好别白跑",
                    "anchor": "高频刚需办事指南，家庭读者易收藏转发",
                    "track_label": "医保办事常青题",
                },
                {
                    "topic_id": None,
                    "title": "冷冻肉直接泡水化冻又腥又柴？厨房快速解冻怎么做才对？",
                    "suggested_angle": "晚饭急着下锅，肉还冻得硬邦邦？你家也泡水解冻吗",
                    "anchor": "家家户户每天碰到的厨房反常识细节，极易引发评论接话",
                    "track_label": "健康生活常青题",
                },
            ]

        if focus_texts:
            kw_text = " ".join(focus_texts)
            tokens = ("食", "餐", "汤", "吃", "睡", "娃", "宝妈", "养老", "父母", "医保", "共济", "报销", "体检", "运动")
            items.sort(
                key=lambda x: sum(1 for tok in tokens if tok in kw_text and tok in (x["title"] + x["anchor"] + x["suggested_angle"])),
                reverse=True,
            )

        return {"items": items[:10]}

    @router.post("/angles")
    def generate_topic_angles(data: AnglesGenerateInput, actor: dict = Depends(current_account)):
        with desk.archive.connect() as db:
            acc_dict, _, acc_name, effective_pos = _resolve_account_and_positioning(
                db,
                actor,
                publishing_account_id=data.publishing_account_id,
                custom_positioning=data.custom_positioning,
            )

        fb_angles = _fallback_angles(
            source_kind=data.source_kind,
            source_input=data.source_input,
            target_topic=data.target_topic,
            positioning=effective_pos,
        )

        with _user_llm_guard(int(actor["id"])):
            if not llm_enabled_for_desk():
                angles = fb_angles
                generator = "template-v2"
            else:
                if data.source_kind == "imitate":
                    if data.target_topic.strip():
                        mode_guide = (
                            f"用户粘贴了一篇参考好作品文案，并指定想借它的开篇钩子与分页推进节奏，写一个全新的具体主题：「{data.target_topic.strip()}」。"
                            "请围绕该新主题策划 3 个切入角度，严禁照抄参考帖原句！"
                        )
                    else:
                        mode_guide = (
                            "用户粘贴了一篇参考好作品文案（未指定新题）。请拆解其吸引停顿的钩子结构与清单节奏，"
                            "结合当前创作者的「一句话人设」，迁移衍生出 3 个适合该创作者本人写的全新选题切入角度，严禁照抄参考帖原句！"
                        )
                elif data.source_kind == "hotspot":
                    mode_guide = "这是一条今日热点话题。请结合创作者的一句话人设找最自然的生活切口，绝不复述新闻通稿，非保险题绝不硬拐保险。"
                else:
                    mode_guide = "这是创作者想聊的日常问题或生活观察。请提炼出最抓人的反差或痛点切口，非保险题绝不硬拐保险。"

                llm_payload = {
                    "account_name": acc_name,
                    "account_one_sentence_positioning": effective_pos,
                    "source_kind": data.source_kind,
                    "mode_guidance": mode_guide,
                    "input_material": data.source_input,
                    "target_new_topic": data.target_topic,
                }
                try:
                    raw, used_model = call_llm_json(
                        ANGLE_SYSTEM_PROMPT,
                        llm_payload,
                        max_tokens=2200,
                        timeout=25,
                        purpose="agent_studio_angles",
                    )
                    generator = used_model
                except ContentSafetyFilterError as err:
                    raise DeskError(
                        "输入话题含敏感医疗或疾病词触发安全拦截，请换用日常白话（如“换季嗓子干”“住院开销报销”）后重试",
                        422,
                    ) from err
                except LLMError:
                    angles = fb_angles
                    generator = "template-fallback"
                else:
                    raw_list = raw.get("angles") if isinstance(raw, dict) else None
                    angles = _normalize_angles_output(raw_list or [], fallback_list=fb_angles)

        return {
            "angles": angles,
            "effective_positioning": effective_pos,
            "account_id": acc_dict["id"] if acc_dict else None,
            "account_name": acc_name,
            "generator": generator,
        }

    # Keep V1 persona routes intact for backward compatibility & zero-breakage rollback
    @router.post("/personas/generate")
    def generate_persona_preview(data: PersonaGenerateInput, actor: dict = Depends(current_account)):
        with desk.archive.connect() as db:
            _verify_owned_publishing_account(db, actor, data.publishing_account_id)

        with _user_llm_guard(int(actor["id"])):
            if not llm_enabled_for_desk():
                generated = _fallback_persona(data, actor["display_name"])
                model_used = "template-v2"
            else:
                payload = {
                    "agent_name": data.name or actor["display_name"],
                    "identity_tags": data.identity_tags or ["健康生活分享者"],
                    "real_experience": data.experience_note or "平时喜欢记录家里实测好用的健康习惯与办事清单",
                    "target_audiences": data.target_audiences or ["普通家庭主理人"],
                    "focus_topics": data.focus_topics or ["家常食养", "办事避坑清单"],
                    "tone_style": data.tone_style,
                }
                try:
                    raw, model_used = call_llm_json(
                        PERSONA_SYSTEM_PROMPT,
                        payload,
                        max_tokens=1500,
                        timeout=25,
                        purpose="agent_studio_persona",
                    )
                except ContentSafetyFilterError as err:
                    raise DeskError(
                        "填写的经历中含具体疾病或敏感词触发安全拦截，请换用日常口语后重试",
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
                                "name": clean_env_labels(str(c.get("name")).strip())[:24],
                                "desc": clean_env_labels(str(c.get("desc") or "").strip())[:120],
                                "example_title": clean_env_labels(str(c.get("example_title") or "").strip())[:40],
                            })
                    generated = {
                        "name": clean_env_labels(str(raw.get("name") or data.name or fb["name"]).strip())[:32],
                        "positioning_summary": clean_env_labels(str(raw.get("positioning_summary") or fb["positioning_summary"]).strip())[:300],
                        "bio_suggestion": clean_env_labels(str(raw.get("bio_suggestion") or fb["bio_suggestion"]).strip())[:500],
                        "columns": cols or fb["columns"],
                        "voice_sample": clean_env_labels(str(raw.get("voice_sample") or fb["voice_sample"]).strip())[:400],
                        "compliance_tips": [
                            clean_env_labels(str(t).strip())[:120]
                            for t in (raw.get("compliance_tips") if isinstance(raw.get("compliance_tips"), list) else fb["compliance_tips"])
                            if str(t).strip()
                        ][:6] or fb["compliance_tips"],
                    }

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
                    clean_env_labels(data.name),
                    json.dumps(data.identity_tags, ensure_ascii=False),
                    clean_env_labels(data.experience_note),
                    json.dumps(data.target_audiences, ensure_ascii=False),
                    json.dumps(data.focus_topics, ensure_ascii=False),
                    data.tone_style,
                    data.visual_style,
                    clean_env_labels(data.positioning_summary),
                    clean_env_labels(data.bio_suggestion),
                    json.dumps([c.model_dump() for c in data.columns], ensure_ascii=False),
                    clean_env_labels(data.voice_sample),
                    json.dumps(data.compliance_tips, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            persona_id = int(cur.lastrowid)
            if acc and data.sync_account_positioning and data.positioning_summary.strip():
                synced_pos = clean_env_labels(data.positioning_summary.strip())[:800]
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
                    clean_env_labels(data.name),
                    json.dumps(data.identity_tags, ensure_ascii=False),
                    clean_env_labels(data.experience_note),
                    json.dumps(data.target_audiences, ensure_ascii=False),
                    json.dumps(data.focus_topics, ensure_ascii=False),
                    data.tone_style,
                    data.visual_style,
                    clean_env_labels(data.positioning_summary),
                    clean_env_labels(data.bio_suggestion),
                    json.dumps([c.model_dump() for c in data.columns], ensure_ascii=False),
                    clean_env_labels(data.voice_sample),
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
                    (clean_env_labels(data.positioning_summary.strip())[:800], now, acc["id"], actor["id"]),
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
        with desk.archive.connect() as db:
            acc_dict, persona_dict, acc_name, effective_pos = _resolve_account_and_positioning(
                db,
                actor,
                publishing_account_id=data.publishing_account_id,
                custom_positioning=data.custom_positioning,
                persona_id=data.persona_id,
            )

        visual_style = data.visual_style or (persona_dict["visual_style"] if persona_dict else "warm_desk")
        if visual_style not in VISUAL_STYLES:
            visual_style = "warm_desk"

        topic_subj = _extract_topic_subject(data.source_input, data.target_topic)
        locked_title = clean_env_labels(
            (data.selected_title or "").strip()
            or (data.selected_angle.draft_title.strip() if data.selected_angle else "")
        )[:30]

        with _user_llm_guard(int(actor["id"])):
            if not llm_enabled_for_desk():
                built = _fallback_post(data, effective_pos, acc_name)
                generator = "template-v2"
            else:
                if data.source_kind == "imitate":
                    if data.target_topic.strip():
                        mode_instruction = (
                            f"这是一篇参考好作品文案，请只借鉴其开篇停顿节奏与分页信息密度，围绕全新指定主题「{data.target_topic.strip()}」100%重新原创，严禁照抄参考帖原句！"
                        )
                    else:
                        mode_instruction = (
                            "这是一篇参考好作品文案，请只借鉴其叙事结构与卡片信息密度，结合创作者人设与已确认切口100%重新原创，严禁照抄原句！"
                        )
                elif data.source_kind == "hotspot":
                    mode_instruction = "这是一条今日热门话题，请紧扣已选切口与普通人切身场景直接展开，严禁复述新闻通稿，非保险题绝不硬拐保险。"
                else:
                    mode_instruction = "这是创作者想解答的具体生活问题或观察，请开门见山给结论与可收藏清单，非保险题绝不硬拐保险。"

                llm_payload = {
                    "account_name": acc_name,
                    "account_positioning": effective_pos,
                    "creation_mode": data.source_kind,
                    "mode_guidance": mode_instruction,
                    "input_material": data.source_input,
                    "target_new_topic": data.target_topic,
                    "extra_requirement": data.extra_note,
                    "visual_photography_style": VISUAL_STYLES[visual_style]["label"],
                    "confirmed_angle": data.selected_angle.model_dump() if data.selected_angle else None,
                    "confirmed_title": locked_title,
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
                    built = _fallback_post(data, effective_pos, acc_name)
                    generator = "template-fallback"
                else:
                    fb = _fallback_post(data, effective_pos, acc_name)
                    titles = [
                        clean_env_labels(str(t).strip())[:30]
                        for t in (raw.get("title_options") if isinstance(raw.get("title_options"), list) else [])
                        if str(t).strip()
                    ][:5] or fb["title_options"]
                    raw_cards = raw.get("cards") if isinstance(raw.get("cards"), list) and len(raw.get("cards")) >= 3 else fb["cards"]
                    tags = [
                        clean_env_labels(str(h).strip().lstrip("#"))[:20]
                        for h in (raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else [])
                        if str(h).strip().lstrip("#")
                    ][:8] or fb["hashtags"]
                    built = {
                        "title_options": titles,
                        "cards": raw_cards,
                        "caption_body": clean_env_labels(str(raw.get("caption_body") or fb["caption_body"]).strip())[:4500],
                        "hashtags": tags,
                        "first_comment": clean_env_labels(str(raw.get("first_comment") or fb["first_comment"]).strip())[:450],
                    }

        # Enforce [B-2]: Strictly lock confirmed title and Page 1 cover design from Step 1
        title_options = list(built["title_options"])
        if locked_title:
            title_options = [locked_title] + [t for t in title_options if t != locked_title]
        selected_title = title_options[0]

        cards = _normalize_generated_cards(
            built["cards"],
            visual_style,
            topic_subject=topic_subj,
            locked_cover=data.selected_angle,
        )
        if not cards:
            cards = _normalize_generated_cards(
                _fallback_post(data, effective_pos, acc_name)["cards"],
                visual_style,
                topic_subject=topic_subj,
                locked_cover=data.selected_angle,
            )

        now = time.time()
        actor_org = actor.get("org") or "总部"
        persona_id_to_save = persona_dict["id"] if persona_dict else None
        pub_acc_id_to_save = acc_dict["id"] if acc_dict else None
        angle_dict = data.selected_angle.model_dump() if data.selected_angle else {}

        with desk.write() as db:
            cur = db.execute(
                """
                INSERT INTO desk_agent_posts(
                    owner_id, org, persona_id, publishing_account_id, positioning_snapshot, angle_json, target_topic,
                    source_kind, source_input, topic_id, visual_style,
                    selected_title, title_options_json, cards_json, caption_body, hashtags_json,
                    first_comment, generator, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    actor["id"],
                    actor_org,
                    persona_id_to_save,
                    pub_acc_id_to_save,
                    effective_pos,
                    json.dumps(angle_dict, ensure_ascii=False),
                    clean_env_labels(data.target_topic[:200]),
                    data.source_kind,
                    clean_env_labels(data.source_input[:3500]),
                    data.topic_id,
                    visual_style,
                    selected_title,
                    json.dumps(title_options[:5], ensure_ascii=False),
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
            row = db.execute(f"{POST_SELECT_SQL} WHERE g.id = ?", (post_id,)).fetchone()
        return _serialize_post(row)

    @router.get("/posts/{post_id}")
    def get_post(post_id: PositiveID, actor: dict = Depends(current_account)):
        with desk.archive.connect() as db:
            row = db.execute(f"{POST_SELECT_SQL} WHERE g.id = ?", (post_id,)).fetchone()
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
                clean_head = clean_env_labels(item.headline)
                clean_sub = clean_env_labels(item.subtext)
                clean_scene = clean_env_labels(item.scene_desc)
                prompt = build_dreamina_2k_prompt(
                    role=item.role,
                    headline=clean_head,
                    subtext=clean_sub,
                    scene_desc=clean_scene,
                    visual_style=data.visual_style,
                    render_text=item.render_text,
                )
                merged_cards.append({
                    "page_no": idx,
                    "role": item.role,
                    "headline": clean_head,
                    "subtext": clean_sub,
                    "scene_desc": clean_scene,
                    "render_text": item.render_text,
                    "image_prompt": prompt,
                    "active_task_id": str(prev.get("active_task_id") or ""),
                    "active_reservation_id": int(prev.get("active_reservation_id") or 0),
                    "image_status": str(prev.get("image_status") or "idle"),
                    "has_image": bool(prev.get("has_image", False)),
                    "fail_reason": str(prev.get("fail_reason") or ""),
                })

            clean_sel_title = clean_env_labels(data.selected_title)
            clean_tags = [clean_env_labels(t.strip().lstrip("#"))[:20] for t in data.hashtags if t.strip().lstrip("#")]
            title_opts = [clean_env_labels(t.strip())[:60] for t in data.title_options if t.strip()]
            if clean_sel_title not in title_opts:
                title_opts.insert(0, clean_sel_title)

            db.execute(
                """
                UPDATE desk_agent_posts
                SET visual_style = ?, selected_title = ?, title_options_json = ?, cards_json = ?,
                    caption_body = ?, hashtags_json = ?, first_comment = ?, revision = revision + 1, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (
                    data.visual_style,
                    clean_sel_title,
                    json.dumps(title_opts[:6], ensure_ascii=False),
                    json.dumps(merged_cards, ensure_ascii=False),
                    clean_env_labels(data.caption_body),
                    json.dumps(clean_tags[:10], ensure_ascii=False),
                    clean_env_labels(data.first_comment),
                    now,
                    post_id,
                    actor["id"],
                ),
            )
            row = db.execute(f"{POST_SELECT_SQL} WHERE g.id = ?", (post_id,)).fetchone()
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
            pos_snap = (row["positioning_snapshot"] if "positioning_snapshot" in row.keys() else "") or ""

        if not llm_enabled_for_desk():
            raise DeskError("当前环境未配置大模型密钥，可直接手动编辑文案", 503)

        with _user_llm_guard(int(actor["id"])):
            payload = {
                "account_positioning": pos_snap,
                "user_edit_instruction": data.instruction,
                "current_selected_title": row["selected_title"],
                "current_title_options": current_titles,
                "current_cards": [
                    {
                        "page_no": c.get("page_no"),
                        "role": c.get("role"),
                        "headline": c.get("headline"),
                        "subtext": c.get("subtext"),
                        "scene_desc": c.get("scene_desc"),
                    }
                    for c in current_cards
                ],
                "current_caption_body": row["caption_body"],
                "current_hashtags": current_tags,
                "current_first_comment": row["first_comment"],
            }
            try:
                raw, used_model = call_llm_json(
                    POST_SYSTEM_PROMPT + "\n\n请根据 user_edit_instruction 修改上述图文稿，保持卡片页数、去AI套话、正文250~450字不复读图内字、独立首评与防限流合规红线不变。",
                    payload,
                    max_tokens=3400,
                    timeout=28,
                    purpose="agent_studio_refine",
                )
            except ContentSafetyFilterError as err:
                raise DeskError("修改指令或内容触发安全过滤，请换用日常口语表达后重试", 422) from err
            except LLMError as err:
                raise DeskError("AI 改稿暂时繁忙，请稍后重试或直接在文本框微调", 502) from err

        now = time.time()
        with desk.write() as db:
            latest = db.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ? AND owner_id = ?", (post_id, actor["id"])).fetchone()
            if not latest:
                raise DeskError("稿件不存在", 404)
            latest_cards = {int(c.get("page_no") or i): c for i, c in enumerate(json.loads(latest["cards_json"] or "[]"), 1)}
            new_raw_cards = raw.get("cards") if isinstance(raw.get("cards"), list) and raw.get("cards") else current_cards
            rebuilt = _normalize_generated_cards(new_raw_cards, visual_style, topic_subject=row["selected_title"])
            for c in rebuilt:
                prev = latest_cards.get(c["page_no"]) or {}
                c["render_text"] = bool(prev.get("render_text", True))
                c["image_prompt"] = build_dreamina_2k_prompt(
                    role=c["role"],
                    headline=c["headline"],
                    subtext=c["subtext"],
                    scene_desc=c["scene_desc"],
                    visual_style=visual_style,
                    render_text=c["render_text"],
                )
                c["active_task_id"] = str(prev.get("active_task_id") or "")
                c["active_reservation_id"] = int(prev.get("active_reservation_id") or 0)
                c["image_status"] = str(prev.get("image_status") or "idle")
                c["has_image"] = bool(prev.get("has_image", False))
                c["fail_reason"] = str(prev.get("fail_reason") or "")

            raw_titles = raw.get("title_options") if isinstance(raw.get("title_options"), list) else []
            titles = [clean_env_labels(str(t).strip())[:30] for t in raw_titles if str(t).strip()][:5] or current_titles or [row["selected_title"]]
            raw_tags = raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else []
            tags = [clean_env_labels(str(h).strip().lstrip("#"))[:20] for h in raw_tags if str(h).strip().lstrip("#")][:8] or current_tags
            caption = clean_env_labels(str(raw.get("caption_body") or row["caption_body"]).strip())[:4500]
            first_cmt = clean_env_labels(str(raw.get("first_comment") or row["first_comment"]).strip())[:450]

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
            updated_row = db.execute(f"{POST_SELECT_SQL} WHERE g.id = ?", (post_id,)).fetchone()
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
                target_card["headline"] = clean_env_labels(data.headline.strip())[:30]
            if data.subtext is not None:
                target_card["subtext"] = clean_env_labels(data.subtext.strip())[:80]
            if data.scene_desc is not None and data.scene_desc.strip():
                target_card["scene_desc"] = clean_env_labels(data.scene_desc.strip())[:240]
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
