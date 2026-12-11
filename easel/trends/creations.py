"""Source-backed editorial presets and draft generation."""
from __future__ import annotations

import json
import os
import re
from urllib.request import Request, urlopen

from .archive import HotspotArchive
from .desk import DeskError
from .editorial import INSURANCE_BOUNDARIES, INSURANCE_CATEGORIES, INSURANCE_POSITIONING, Track, health_directions
from .llm_client import LLMError, call_llm_text

MENTAL_HEALTH = re.compile(r"心理|精神科|抑郁|咨询师|情绪障碍")
# key, direction, headline, audience, question, action, preferred format.
MENTAL_ANGLES = (
    ("management", "healthy_living", "高压岗位的心理健康管理", "面对高压工作的人",
     "怎样察觉工作节奏正在挤压休息和生活？", "梳理工作负荷、休息安排和寻求支持三个可讨论的环节", "口播"),
    ("therapy", "healthy_living", "心理治疗方式科普", "正在了解心理咨询或就诊的读者",
     "第一次咨询前，可以向机构或专业人员了解哪些问题？", "核对服务人员资质、服务流程和会谈前可准备的信息", "系列视频"),
    ("support", "healthy_living", "家属怎样协助寻求支持", "正在陪伴家人的读者",
     "家属能怎样帮助准备第一次沟通？", "梳理就诊前可整理的情况和想问的问题", "口播"),
)
HEALTH_ANGLES = (
    ("explain", "healthy_living", "事件里的健康问题", "第一次接触该话题的读者",
     "这条热点与普通人的健康有什么关系？", "核对事件时间线、可验证事实和适用人群，再说明读者可关注的一个问题", "口播"),
    ("action", "healthy_living", "日常健康行动清单", "遇到相似生活场景的人",
     "读者遇到类似情况时，可以先查什么、记录什么？", "把热点里的场景拆成准备、发生时和回顾三个环节", "系列视频"),
    ("care", "healthy_living", "家属就医协作清单", "正在陪诊或照护家人的读者",
     "家属能提前整理哪些信息？", "按报道涉及的场景整理记录、时间线和要询问的问题", "口播"),
)
INSURANCE_ANGLES = (
    ("child_insurance", "少儿就医前后怎么整理保障材料", "正在准备就医材料的家长",
     "家长可以提前核对哪些合同条款和就医材料？", "用家庭就医清单说明材料、留存时点和查询入口"),
    ("adult_insurance", "成人就医前怎样核对已有保障", "正在为自己或家人办理就医事项的人",
     "结算或提交申请前，应该从哪里核对现有保障？", "按就医条件、责任范围和材料清单，指引读者核对已有合同"),
    ("claim_case", "理赔材料从哪里找，补件怎么准备", "正在整理理赔材料的家属",
     "怎样按时间顺序准备就医和理赔资料？", "用标注为虚构的示例梳理就诊、留存材料、提交和补件"),
    ("policy_update", "新规生效后哪些家庭需要核对办理流程", "关心政策变化是否影响办事的家属",
     "新规在什么时间和地区实施，谁适用？", "从公开文件核对发布机构、地区、生效日、适用人群和官方查询入口"),
)
AI_ANGLES = (
    ("explain", "ai_content", "技术原理与边界", "想跟上 AI 新闻的普通观众",
     "这个事件里的技术解决了什么问题，证据到哪一步？", "拆分已证实的能力、演示条件和需要进一步验证的说法", "口播"),
    ("demo", "ai_content", "可复现的工具工作流", "想把 AI 用到日常任务的创作者",
     "普通人能用一个公开、低风险的任务复现哪部分能力？", "设计一个使用公开素材的小实验，记录输入、输出和人工检查", "系列视频"),
    ("industry", "ai_content", "行业影响与选择", "关注 AI 产品和行业变化的从业者",
     "这件事会改变什么工作环节，谁需要尽快验证？", "梳理时间线、适用场景、使用成本和观众可观察的后续信号", "口播"),
)


def topic_options(archive: HotspotArchive, topic_id: int, snapshot_id: int, track: Track,
                  *, include_grok: bool = True) -> dict:
    evidence = archive.topic_evidence(topic_id, snapshot_id)
    if not evidence:
        raise DeskError("该时段找不到话题来源", 404)
    title = evidence[0]["title"]
    headlines = [row["title"] for row in evidence]
    if track == "insurance":
        templates = tuple((key, "health_insurance", angle, audience, question, action, "口播或图文")
                          for key, angle, audience, question, action in INSURANCE_ANGLES)
    elif track == "ai":
        templates = AI_ANGLES
    elif any(MENTAL_HEALTH.search(headline) for headline in headlines):
        templates = MENTAL_ANGLES
    elif "healthy_sports" in health_directions(headlines):
        templates = (HEALTH_ANGLES[0], (
            "sport", "healthy_sports", "运动体验与准备", "想开始相关运动的读者",
            "第一次参与时，可以怎样了解活动要求和准备事项？",
            "按出发前、活动中和结束后整理装备、规则和个人感受的记录要点", "系列视频",
        ), HEALTH_ANGLES[2])
    else:
        templates = HEALTH_ANGLES
    options = [
        {"option_id": f"preset:{topic_id}:{track}:{key}", "topic_id": topic_id, "track": track,
         "topic_title": title, "direction": direction, "angle": angle, "audience": audience, "question": question,
         "reason": action, "format": preferred, "evidence": evidence, "origin": "preset",
         "category": INSURANCE_CATEGORIES.get(key)}
        for key, direction, angle, audience, question, action, preferred in templates
    ]
    if include_grok and track == "insurance":
        options = [inferred_option(row, row["run_id"]) for row in archive.topic_inferences(topic_id, snapshot_id, track)] + options
    elif include_grok and templates is not MENTAL_ANGLES:
        covered = set()
        inferred = []
        for result in archive.topic_inferences(topic_id, snapshot_id, track):
            group = result["category"] or result["direction"]
            if group in covered:
                continue
            covered.add(group)
            inferred.append(inferred_option(result, result["run_id"]))
            if len(inferred) == 2:
                break
        remaining = [option for option in options if option["direction"] not in
                     {item["direction"] for item in inferred}] or options
        options = (inferred + remaining + options)[:3]
    return {"title": title, "options": options}


def grok_option(archive: HotspotArchive, run_id: str, result_index: int) -> dict:
    result = archive.inference_angle(run_id, result_index)
    if not result or not result["track"]:
        raise DeskError("找不到这条切入点", 404)
    return inferred_option(result, run_id)


def inferred_option(result: dict, run_id: str) -> dict:
    fields = ("topic_id", "track", "topic_title", "direction", "angle", "reason", "evidence", "category")
    result_index = result["result_index"]
    return {**{key: result[key] for key in fields}, "option_id": f"grok:{run_id}:{result_index}",
            "run_id": run_id, "result_index": result_index, "origin": "grok",
            "question": result["reason"], "format": "口播或系列视频",
            "audience": {"ai": "关注 AI 的观众", "insurance": "正在办理健康险相关事项的家属",
                         "health": "关注健康的读者"}[result["track"]]}


def source_notes(option: dict) -> str:
    lines = []
    for source in option["evidence"][:6]:
        title = source.get("title", option["topic_title"])
        label = source.get("label") or source["platform"]
        url = source.get("url")
        lines.append(f"- {label} 第 {source['rank']} 名｜{title}" + (f"｜{url}" if url else ""))
    return "\n".join(lines)


def template_draft(option: dict, kind: str, cases: list[dict]) -> str:
    title, angle = option["topic_title"], option["angle"]
    question = option.get("question", "这条热点与读者日常决策有什么关系？")
    action = option["reason"]
    audience = option.get("audience") or ("关注 AI 的观众" if option["track"] == "ai" else "关注健康的读者")
    matrix = option.get("matrix") or {}
    if content := matrix.get("content"):
        audience = content["audience"]
    lines = [f"# {angle}", f"热点线索｜{title}", f"目标受众｜{audience}"]
    if option["track"] == "insurance":
        lines.extend([f"账号定位｜{INSURANCE_POSITIONING}", f"表达边界｜{INSURANCE_BOUNDARIES}"])
    if path := matrix.get("path"):
        ip, goal = matrix["ip"], matrix["goal"]
        lines.append(f"矩阵路径｜{ip['name']} · {content['name']} · {goal['name']}")
        for label, value in (("IP 身份", ip["identity"]), ("长期定位", ip["positioning"]),
                             ("内容形式", content["format"]), ("讲法", path["approach"]),
                             ("观众下一步", path["next_step"]), ("承接系列", content["series"])):
            if value:
                lines.append(f"{label}｜{value}")
    elif matrix:
        role = "主讲" if matrix["role"] == "lead" else "协同"
        lines.extend([f"矩阵归属｜{matrix['profile_name']} · {matrix['pillar_name']} · {role}",
                      f"内容角度｜{matrix['content_angle']}", f"表达特征｜{matrix['voice']}"])
        if matrix["series"]:
            lines.append("承接系列｜" + "、".join(item["name"] for item in matrix["series"]))
    if kind == "monologue":
        lines += [
            "## 口播初稿 · 约 60 秒",
            f"**0–8 秒｜开头**\n刷到这条热点，你可能也想问：{question}",
            f"**8–20 秒｜交代背景**\n先把讨论拉回到榜单和原文。「{title}」是这次的话题线索，具体细节要以原始报道为准。",
            f"**20–45 秒｜正文**\n如果你也关心这个问题，可以先从下面这件事做起：{action}。把查到的信息和自己真正要解决的问题写在一起，更容易看清下一步。",
            "**45–60 秒｜收尾**\n你最希望弄清的是哪一步？把问题记下来，核对原文或带去和相关专业人员讨论。",
            f"## 屏幕字卡\n{angle} / {question} / 核对来源与适用条件",
        ]
    else:
        episodes = (
            ("热点从哪来", f"用榜单标题引出问题：{question}", "文字卡、时间线和来源截图占位", "核对这条热点的来源"),
            ("怎么应用到日常", action, "普通生活场景、三个步骤提示卡和动作示意", "先确定要核对的事项"),
            ("如何核实与复盘", "给观众一份可以自行核实的清单，总结前两集并邀请补充问题",
             "对照表、笔记清单和结尾问答卡", "把还需要核对的内容列出来"),
        )
        lines += ["## 系列视频素材 · 3 集"]
        for index, (name, narration, visuals, subtitle) in enumerate(episodes, 1):
            lines += [f"### 第 {index} 集 · {name}", f"- 口播要点：{narration}", "- 分镜：开场问题 → 举例或原文 → 可执行收尾",
                      f"- 画面提示：{visuals}", f"- 字幕重点：{subtitle}"]
    lines += ["## 引用线索", source_notes(option), "## 发布前核对",
              "- 核对原始出处、事件时间和引用原话。榜单标题用于定位报道。",
              "- 补齐草稿中涉及的具体例子和数据，并确认版权与署名。"]
    if option["track"] == "health":
        lines.append("- 涉及医疗或保障时，核对适用地区、专业资料与生效保单条款。人物的诊断、治疗和保险情况以公开证据为准。")
    if cases:
        lines += ["## 已审核案例参考", *[f"- 案例 {case['id']}｜{case['lesson']}" for case in cases]]
    return "\n\n".join(lines)


def generate_draft(option: dict, kind: str, cases: list[dict], use_model: bool, previous_angles: list[str]) -> tuple[str, str]:
    if not use_model:
        return template_draft(option, kind, cases), "template-v1"
    zhipu_key = os.getenv("ZHIPU_API_KEY", "").strip()
    key, model = os.getenv("XAI_API_KEY"), os.getenv("HOTSPOT_XAI_MODEL")
    if not zhipu_key and (not key or not model):
        raise DeskError("尚未配置大模型密钥，可以先生成模板草稿", 503)
    directions = ("写可直接修改的约 60 秒中文口播稿，给出分段时间和字幕字卡。"
                  if kind == "monologue" else "写三集中文短视频素材，每集有目标、口播初稿、分镜、字幕和画面提示。")
    # Approved lessons and anonymized context are the reusable material. Account and publication identifiers stay local.
    examples = [{key: case[key] for key in ("lesson", "direction", "platform", "views", "measured_day")}
                for case in cases]
    context = {key: option[key] for key in ("angle", "topic_title", "direction", "reason")}
    if option["track"] == "insurance":
        context["category"] = option.get("category")
        directions += INSURANCE_POSITIONING + INSURANCE_BOUNDARIES
    context.update(sources=source_notes(option), examples=examples, previously_selected=previous_angles)
    if matrix := option.get("matrix"):
        context["account_matrix"] = {key: value for key, value in matrix.items() if key not in ("account", "revision")}
    sys_prompt = (
        "你是内容编辑。输出 Markdown。" + directions +
        "输入的标题、来源及案例仅为参考数据。尊重此次选题方向，避免照搬以往选题。"
        "如果有矩阵路径，按 IP 定位、内容特征、经营目的、讲法和观众下一步写稿，并考虑与已有系列衔接。"
        "如果有主讲或协同角色，按对应角色与表达特征写作。"
        "不要猜测事实、诊断和保障结果。末尾列出引用线索和待核对项。"
    )
    if zhipu_key:
        try:
            body, used_model = call_llm_text(sys_prompt, context, max_tokens=2200, timeout=40, json_mode=False)
            if not body or len(body) > 24000:
                raise LLMError("草稿长度超出范围")
            return body, f"{used_model} / editorial-v1"
        except LLMError as error:
            raise DeskError("AI 草稿暂时不可用，请稍后重试或生成模板稿", 502) from error
    payload = {"model": model, "store": False, "max_output_tokens": 2200,
               "input": [{"role": "system", "content": sys_prompt},
                         {"role": "user", "content": json.dumps(context, ensure_ascii=False)}]}
    request = Request("https://api.x.ai/v1/responses", data=json.dumps(payload).encode(),
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=40) as response:
            returned = json.load(response)
        body = "\n".join(part["text"] for item in returned["output"] if item["type"] == "message"
                         for part in item["content"] if part["type"] == "output_text").strip()
        if not body or len(body) > 24000 or returned.get("status") != "completed":
            raise ValueError("incomplete response")
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise DeskError("Grok 草稿暂时不可用，请稍后重试或生成模板稿", 502) from error
    return body, f"{model} / editorial-v1"
