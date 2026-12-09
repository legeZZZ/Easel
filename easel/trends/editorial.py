"""Find health-related content angles from the original hot-board headlines."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class TopicRule:
    direction: str
    direct: bool
    pattern: re.Pattern[str]
    angle: str


RULES = (
    TopicRule("健康保险", True, re.compile(r"商业健康保[险險]|医疗保[险險]|医疗险|健康险|重疾险|百万医疗|惠民保|长护险|医保|门诊统筹|异地就医"),
              "从热点里的就医或保障场景切入，列出适用人群、可核对的保障范围和官方查询入口。"),
    TopicRule("健康保险", True, re.compile(r"健康告知|(?:医疗|健康险|重疾险).{0,12}(?:赔付|理赔|拒赔|核保|免赔额)|(?:理赔|拒赔).{0,12}(?:医疗险|健康险|重疾险)"),
              "围绕榜单上的争议点拆解合同条款、理赔材料和投保人能核对的时间线。"),
    TopicRule("健康生活", True, re.compile(r"肝不好|肝病|脂肪肝|肝损伤|肝癌|癌症|高血压|低血糖|糖尿病|感冒发烧|流感|疫苗|心梗|脑卒中|中暑|急救|体检|猝死"),
              "把热搜里的身体信号拆成可核验的问题，写清出处，并列出读者就医沟通时可以准备的信息。"),
    TopicRule("健康生活", True, re.compile(r"安全染发|染发.{0,6}(?:过敏|安全)|皮肤过敏|防晒|护肤成分"),
              "交代热点涉及的研究或产品处于哪个阶段，再给读者一份购买前可核对的标签和使用说明问题清单。"),
    TopicRule("健康生活", True, re.compile(r"食品安全|食物中毒|食品召回|营养标签|减脂|控糖|失眠|睡眠不足|频繁熬夜|久坐|运动损伤"),
              "用一个日常情境带出榜单里的问题，围绕读者能核对的信息或能记录的生活习惯写清单。"),
    TopicRule("健康保险", False, re.compile(r"门诊费用|住院费用|住院账单|医疗费|看病花费|就医费用"),
              "以就医账单为切口，解释读者可以从哪些位置核对个人支付、医保支付和商业险责任。"),
    TopicRule("健康生活", False, re.compile(r"一老一小|养老照护|家庭照护|托育|居家养老"),
              "从照护者角度写一份查找家庭照护或托育服务的清单，具体服务和人群引用当地公开文件。"),
    TopicRule("健康生活", False, re.compile(r"(?:落地窗|外凸窗).{0,12}限位|居家防跌倒"),
              "从有孩子或老人的家庭切入，做一份居家隐患排查清单，围绕报道提到的具体位置或设施展开。"),
    TopicRule("健康生活", False, re.compile(r"羽绒服.{0,10}不保暖|寒潮.{0,10}(?:降温|保暖)"),
              "从早晚通勤或带娃出门切入，整理不同活动场景的保暖衣物和换洗检查清单。"),
)

SPORTS = re.compile(r"跑步|马拉松|健身|运动(?:损伤|康复|处方|后|前|健康)|体育锻炼|力量训练|跳绳|步行锻炼|游泳|骑行|徒步|骑车|全民健身")
DAILY_HEALTH = re.compile(r"升糖|血糖|血脂|血压|饮食|营养|减重|肥胖|睡眠|睡觉|心脏(?:病|健康|衰竭|手术|不适|骤停|瓣膜|检查)|心理健康|抑郁|精神分裂|就诊|治疗|护肤")
HEALTH_DIRECTIONS = ("healthy_living", "healthy_sports")
Track = Literal["health", "ai", "insurance"]
INSURANCE_CATEGORIES = {
    "child_insurance": "少儿保险", "adult_insurance": "成人保险",
    "claim_case": "理赔案例", "policy_update": "新政解读",
}
TRACK_DIRECTIONS = {"health": HEALTH_DIRECTIONS, "ai": ("ai_content",), "insurance": ("health_insurance",)}
INSURANCE_POSITIONING = "把健康险里该提前知道的事，讲给正在办事的家属听。"
INSURANCE_BOUNDARIES = (
    "不推产品，不点名产品或公司，不承诺赔付，不留联系方式或引导获客。"
    "理赔案例只用明确标注的虚构示例或经当事人同意的匿名经历。"
    "说清适用人群、地区和生效时间，结论落到「以合同和当地规定为准」。"
)
AI_CATEGORY = re.compile(r"【(AI(?:科普|讲解|工具|产业|生活))】")
AI_HEADLINE = re.compile(
    r"人工智能|生成式|大模型|智能体|深度伪造|通义千问|豆包(?:助手|模型)|"
    r"(?<![a-z0-9])(?:ai|llm|aigc|chatgpt|gpt|openai|claude|anthropic|gemini|grok|"
    r"deepseek|codex|kimi|qwen|midjourney|sora)(?![a-z0-9])",
    re.IGNORECASE,
)


def health_directions(titles: list[str]) -> list[str]:
    directions = set()
    for title in titles:
        for rule in RULES:
            if rule.pattern.search(title):
                directions.add("health_insurance" if rule.direction == "健康保险" else "healthy_living")
        if DAILY_HEALTH.search(title):
            directions.add("healthy_living")
        if SPORTS.search(title):
            directions.add("healthy_sports")
    return [tag for tag in (*HEALTH_DIRECTIONS, "health_insurance") if tag in directions]


def headline_directions(titles: list[str], track: Track) -> list[str]:
    if track == "ai":
        return ["ai_content"] if any(AI_HEADLINE.search(title) for title in titles) else []
    return [tag for tag in health_directions(titles) if tag in TRACK_DIRECTIONS[track]]


def ai_category(angle: str, reason: str) -> str | None:
    match = AI_CATEGORY.search(angle) or AI_CATEGORY.search(reason)
    return match[1] if match else None


def insurance_category(category: str | None, angle: str, reason: str, title: str = "") -> str | None:
    if category:
        return INSURANCE_CATEGORIES.get(category, category)
    for value in INSURANCE_CATEGORIES.values():
        if f"【{value}】" in angle or f"【{value}】" in reason:
            return value
    for pattern, label in (
        (r"新政|新规|政策|征求意见|实施细则|生效日|发布通知|监管新规", "新政解读"),
        (r"理赔|拒赔|赔付|补件|结案|报案|报销材料|索赔|怎么赔|能否赔", "理赔案例"),
        (r"少儿|儿童|新生儿|孩子|小孩|学生|未成年人|婴幼儿", "少儿保险"),
        (r"成人|职场|中青年|中年人|老年人|父母|体检异常|既往症|健康告知|慢病|续保|退保|重疾险|重疾保障|医疗意外保障",
         "成人保险"),
    ):
        if re.search(pattern, f"{angle} {reason} {title}"):
            return label
    return None


def inference_track(direction: str, angle: str, reason: str) -> Track | None:
    if direction in HEALTH_DIRECTIONS:
        return "health"
    if direction == "health_insurance" or direction in INSURANCE_CATEGORIES:
        return "insurance"
    if direction == "ai_content" or (direction == "other" and ai_category(angle, reason)):
        return "ai"
    return None


def editorial_topics(events: list[dict]) -> list[dict]:
    candidates = []
    for event in events:
        for rule in RULES:
            match = next(((signal["label"], found.group()) for signal in event["signals"]
                          if (found := rule.pattern.search(signal["title"]))), None)
            if match is None:
                continue
            platform, keyword = match
            candidates.append({"rank": event["overall_rank"], "title": event["title"], "direction": rule.direction,
                               "direct": rule.direct, "platform": platform, "keyword": keyword, "angle": rule.angle})
            break
    return sorted(candidates, key=lambda topic: (not topic["direct"], topic["rank"]))
