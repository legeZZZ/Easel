"""Domain Skill Packs, 12-Scenario Insider Cognitive-Gap Playbook, and Adaptive 3-4 Page Orchestrator (V8).

Eliminates the two fatal extremes in institutional agent content generation:
1. Hard-sell insurance brochures (0 public traffic on cold-start accounts);
2. Pure encyclopedic / recipe water-posts with zero business conversion bridge (e.g. 'boba is tapioca starch, check receipt').

Core Formula:
  Real-Life Persona Lens (catches ANY broad hotspot: sports, critical illness, food, weather, parenting, work stress)
  x First 80% Second-Order Actionable Value (specific numbers, calorie/cost equivalents, low-friction swaps -> CTR & Saves)
  + Last 20% Buyer-Side Insider Healthcare/Medicare/Record-Keeping Know-How (5 rotating hook categories, zero product sales pitch).
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from .agent_studio_research import clean_env_labels, is_food_recipe_positioning, is_insurance_positioning

BridgeMode = Literal["stealth_9_1", "soft_8_2", "direct_5_5"]
HookCategory = Literal[
    "medical_record_receipt",
    "medicare_saving_blindspot",
    "out_of_pocket_bill_truth",
    "checkup_archive_shield",
    "family_emergency_prep",
]

HOOK_CATEGORY_LABELS: dict[str, str] = {
    "medical_record_receipt": "看病沟通与留单门道",
    "medicare_saving_blindspot": "医保省钱与备案盲区",
    "out_of_pocket_bill_truth": "真实隐形开销明白账",
    "checkup_archive_shield": "体检分级与健康档案保护",
    "family_emergency_prep": "家庭应急预案与报销盲区",
}

# 6 Readable Editorial Magazine Palette Seeds for Same-Org Anti-Collision
PALETTE_SEEDS: dict[str, dict[str, str]] = {
    "amber_oat": {
        "name": "暖杏燕麦配琥珀金",
        "surface": "温润暖杏米白编辑质感纸底，画面干净通透留白舒适",
        "ink": "深墨黑端正粗黑体主标题配深炭灰清晰正文",
        "accent": "暖琥珀金单点荧光笔刷高亮与松石绿、琥珀黄、珊瑚红圆角标签",
        "highlight_word": "暖琥珀金",
    },
    "mist_teal": {
        "name": "柔雾瓷白配松石青",
        "surface": "清爽柔雾瓷白杂志编辑纸底，层次利落高级",
        "ink": "深墨青端正粗黑体主标题配深石板灰说明字",
        "accent": "清透松石青单点荧光笔刷高亮与森林绿、暖杏黄、珊瑚橙圆角标签",
        "highlight_word": "松石青",
    },
    "sage_linen": {
        "name": "亚麻米白配森系绿",
        "surface": "温暖天然亚麻米白手账纸底，呼吸感强",
        "ink": "深棕墨粗黑体主标题配端正深灰说明字",
        "accent": "清新豆蔻绿单点荧光笔刷高亮与翠绿、暖黄、砖红状态标签",
        "highlight_word": "豆蔻绿",
    },
    "coral_cream": {
        "name": "奶油暖白配珊瑚橙",
        "surface": "明亮奶油暖白铜版杂志纸底，光感温和通透",
        "ink": "深炭黑醒目粗黑体主标题配深灰黑体说明",
        "accent": "活力暖珊瑚橙单点荧光笔刷高亮与青绿、琥珀黄、朱砂红标签",
        "highlight_word": "暖珊瑚橙",
    },
    "sand_walnut": {
        "name": "暖砂米杏配胡桃棕",
        "surface": "温润暖砂米杏纹理纸底配自然木质近景光影",
        "ink": "浓郁深咖啡棕粗黑体主标题配深棕灰正文",
        "accent": "焦糖琥珀色单点荧光笔刷高亮与橄榄绿、暖金、珊瑚红标签",
        "highlight_word": "焦糖琥珀色",
    },
    "cloud_indigo": {
        "name": "云母浅白配雾霾蓝",
        "surface": "干净云母浅灰白现代期刊纸底，理性清爽",
        "ink": "深海墨蓝粗黑体主标题配深炭灰正文",
        "accent": "清亮晴空蓝单点荧光笔刷高亮与松石绿、明黄、珊瑚红标签",
        "highlight_word": "晴空蓝",
    },
}

# 12 High-Frequency Hotspot Scenarios x Verified Mainland Healthcare / Medicare / Underwriting Insider Facts
INSIDER_BRIDGE_PLAYBOOK: list[dict] = [
    {
        "id": "sports_joint_acute",
        "scenario": "跑步健身、球类竞技、大体重减肥与运动损伤",
        "keywords": (
            "跑步", "夜跑", "晨跑", "马拉松", "半马", "健身", "撸铁", "深蹲", "跳绳", "爬山", "徒步",
            "足球", "篮球", "羽毛球", "网球", "滑雪", "运动", "膝盖", "半月板", "韧带", "跟腱",
            "扭伤", "崴脚", "拉伤", "横纹肌", "积液", "球星", "进球", "竞技", "C罗", "梅西", "夺冠",
        ),
        "second_order_hint": (
            "挖掘普通人运动最易做反的二阶身体机理（如大体重跑步膝关节承受体重3-5倍冲击力、臀中肌无力导致膝内扣、"
            "运动后立刻冰敷vs热敷时间窗、或高龄运动员体脂与恢复睡眠铁律），给低门槛自测数字或2步保护动作。"
        ),
        "hooks": [
            {
                "category": "medical_record_receipt",
                "title_hint": "拍核磁开单前讲清受伤起因",
                "fact": (
                    "运动扭伤看门诊拍核磁（MRI）前有个极易吃亏的细节：普通意外险只保「突发性、外来外力」导致的扭伤摔伤，"
                    "不保长期姿势不当积攒的「慢性劳损或退行性变」。如果确系打球踩空或跑步崴脚突发受伤，问诊时务必把具体受伤时间与外力经过讲清楚，"
                    "避免病历笼统写成陈旧性劳损而在报销意外医疗时卡壳。"
                ),
            },
            {
                "category": "family_emergency_prep",
                "title_hint": "运动中暑与横纹肌溶解报销盲区",
                "fact": (
                    "跑马或高强度暴汗运动诱发的急性中暑、高原反应或横纹肌溶解，在医学与多数传统百元意外险条款里属于「自身疾病反应」而非外来意外伤害；"
                    "常参加比赛或户外徒步的人，记得核对手头保障是否单列了突发急性病或运动专项医疗责任，异地参赛急诊留齐病历与明细发票。"
                ),
            },
        ],
    },
    {
        "id": "food_drink_metabolic",
        "scenario": "奶茶饮品、高糖高脂零食、外卖火锅与食品安全辟谣",
        "keywords": (
            "奶茶", "珍珠", "波霸", "果茶", "咖啡", "无糖", "可乐", "代糖", "饮料", "零食", "火锅",
            "烧烤", "外卖", "甜品", "蛋糕", "面包", "粗粮", "主食", "米饭", "淀粉", "塑化剂", "塑料",
            "添加剂", "配料", "热量", "大卡", "控糖", "减脂", "尿酸", "痛风", "脂肪肝", "吃播", "谣言",
        ),
        "second_order_hint": (
            "遇到陈年食品谣言（如塑料珍珠、致癌传言）严禁写正面辟谣公文腔！必须跃迁至读者真正肉疼的二阶真相："
            "① 直观热量/含糖折算日常食物等式（如1份黑糖波霸约160-200大卡≈大半碗白米饭）；"
            "② 真实食品工程原理（如冰奶茶珍珠变硬不是塑料，而是木薯支链淀粉在低温下「老化回生」，和隔夜冷米饭变硬同源）；"
            "③ 点单/买菜零痛苦平替口令（如波霸换寒天晶球/蒟蒻+三分糖立省150+大卡且保留嚼劲）。严禁编造“看现制奶茶小票配料表”！"
        ),
        "hooks": [
            {
                "category": "checkup_archive_shield",
                "title_hint": "别在门诊随口开慢病药留处方记录",
                "fact": (
                    "爱喝甜饮或重口外卖，体检查出轻度脂肪肝、尿酸偏高或血糖临界很常见，靠管住嘴复查大都能逆转；"
                    "但千万别在没到用药标准时，去医院随口让开盒降脂、降尿酸或降糖药备着（更别拿自己医保卡替长辈开三高药）——"
                    "医保名下留下的慢病门诊处方记录，以后配长期健康保障时比体检单上的小箭头难解释得多。"
                ),
            },
            {
                "category": "medical_record_receipt",
                "title_hint": "急性肠胃炎急诊必留三张单",
                "fact": (
                    "夏天贪凉或吃坏肚子半夜跑急诊输液，很多人结完账把纸条一揉就扔；其实不管是职工医保门诊统筹还是百元小额门急诊保障，"
                    "把「急诊病历本记录+电子发票+费用明细清单」手机拍齐存好，合规医药费很多都能顺手报回来。"
                ),
            },
        ],
    },
    {
        "id": "polyp_nodule_screening",
        "scenario": "肠息肉、胃肠镜早筛、甲状腺/乳腺/肺结节与体检异常",
        "keywords": (
            "息肉", "肠息肉", "结肠", "直肠", "胃镜", "肠镜", "消化道", "便血", "腹泻", "便秘",
            "结节", "甲状腺", "乳腺", "肺结节", "磨玻璃", "囊肿", "肌瘤", "穿刺", "活检", "病理",
            "体检", "早筛", "癌变", "家族史", "遗传",
        ),
        "second_order_hint": (
            "拆解普通人最关心的两个二阶实操点：① 哪些高危信号或家族史必须把筛查年龄提前（避开空泛吓唬，给明确筛查时间窗与身体预警对比）；"
            "② 查出息肉或结节后报告单上真正决定风险高低的关键词（如腺瘤性vs炎性增生性息肉、超声TI-RADS 1-3级vs4级）。"
        ),
        "hooks": [
            {
                "category": "checkup_archive_shield",
                "title_hint": "切完息肉务必存好病理分型报告",
                "fact": (
                    "做胃肠镜顺手切掉小息肉后，千万别觉得切干净了就把检查单随手丢掉！日后给家人或自己配长期医疗保障时，"
                    "审核核心只认那张《病理活检报告单》——写明「炎性或增生性息肉」且复查正常通常能顺利标体通过，"
                    "没留病理单导致性质不明，反而最容易被一刀切卡住延期或除外。"
                ),
            },
            {
                "category": "out_of_pocket_bill_truth",
                "title_hint": "无痛胃肠镜麻醉费与筛查时机门道",
                "fact": (
                    "很多人不知道做无痛胃肠镜时，检查费本身能走医保门诊统筹，但几百元的静脉全麻药与部分一次性耗材常属自费；"
                    "另外若有消化道或结节家族史、趁身体还没症状没开检查单前先把基础医疗保障垫好底，能避免查出异常等待复查期内的保障空窗。"
                ),
            },
        ],
    },
    {
        "id": "stress_hair_sleep_work",
        "scenario": "职场高压、骤然白发脱发、熬夜失眠、情绪透支与过劳",
        "keywords": (
            "白发", "黑头发", "染发", "脱发", "掉发", "斑秃", "熬夜", "失眠", "早醒", "压力", "高压",
            "过劳", "加班", "裁员", "汇报", "职场", "焦虑", "内耗", "疲惫", "犯困", "心慌", "猝死",
            "娜然", "打工人",
        ),
        "second_order_hint": (
            "讲透短期高压熬夜伤身的真实生理机制（如交感神经暴走消耗酪氨酸酶致毛囊黑色素断供、「压力白发」早期改善睡眠营养能否逆转、"
            "或频繁染发避开对苯二胺与头皮接触的实操技巧），给打工人低阻力可执行回血动作。"
        ),
        "hooks": [
            {
                "category": "checkup_archive_shield",
                "title_hint": "失眠心慌去排查时慎留情绪类诊断词",
                "fact": (
                    "连续高压加班出现失眠、心慌或猛冒白发，去查个心电图和甲功排除器质问题很稳妥；"
                    "但如果各项指标都正常，千万别为了多开两盒助眠药，随口让门诊病历写上「焦虑状态、抑郁状态或神经衰弱」——"
                    "这类精神心理诊断一旦写进医保电子病历，后续配置商业健康保障极易在智能审核一步被直接拦截。"
                ),
            },
            {
                "category": "family_emergency_prep",
                "title_hint": "普通意外险通常不保过劳突发疾病",
                "fact": (
                    "高压职场人常有个误区：以为买了百元意外险就能兜底加班晕倒或突发心脑急症。"
                    "其实疾病引发的晕厥抢救不属于传统意外定义，挑保障时得专门看清有没有包含「住院医疗垫付」和单列的「突发急性病责任」。"
                ),
            },
        ],
    },
    {
        "id": "cold_wave_senior_fall",
        "scenario": "寒潮暴雪降温、室内外温差、中老年晨练护心脑与滑倒防摔",
        "keywords": (
            "雨雪", "暴雪", "冰冻", "寒潮", "降温", "冷空气", "暖冬", "低温", "防寒", "保暖",
            "羽绒服", "取暖", "电热毯", "冻伤", "路滑", "摔倒", "摔跤", "骨折", "心梗", "脑梗",
            "血管", "血压", "晨练", "老人", "长辈", "父母", "爸妈",
        ),
        "second_order_hint": (
            "聚焦断崖式降温里最危险的「室内外20度温差骤变（清晨起床/推门出门/洗澡前后血管剧烈收缩）」或「雪天滑倒后黄金60秒别硬拽起身"
            "（防股骨颈未移位骨折被拽错位）」，给出家人一眼看懂的3步实操保护。"
        ),
        "hooks": [
            {
                "category": "medicare_saving_blindspot",
                "title_hint": "父母异地过冬1分钟手机医保备案",
                "fact": (
                    "冬天接老家父母来城里同住或去南方过冬，最怕降温突发住院或滑倒骨折——没备案直接跨省住院，医保报销比例普遍少报10%到20%！"
                    "提前在手机「国家医保服务平台」花1分钟帮爸妈办好异地就医备案，真用上时出院直接刷卡按高比例结算，省下大几千。"
                ),
            },
            {
                "category": "medical_record_receipt",
                "title_hint": "滑倒骨折就诊务必先刷医保再报商保",
                "fact": (
                    "长辈冬天路滑摔伤去骨科看诊，结账时切记「先刷本人的医保卡/电子医保凭证」！"
                    "家里若给老人配过孝心意外险或百万医疗，绝大部分以有社保身份投保的合同规定：未先经医保结算的，后续报销比例会从100%直接打折到60%。"
                ),
            },
        ],
    },
    {
        "id": "child_campus_clinic",
        "scenario": "少儿换季发烧急诊、校园运动磕碰骨折与儿童成长健康",
        "keywords": (
            "男孩", "女孩", "儿童", "少儿", "宝宝", "孩子", "小学生", "幼儿园", "校园", "学校",
            "体育课", "儿科", "发烧", "流感", "肺炎", "腺样体", "近视", "长高", "玩具", "家长", "宝妈",
        ),
        "second_order_hint": (
            "站在焦虑爸妈视角，先给清晰可对号入座的居家观察红绿灯边界（什么情况在家护理、出现哪2个信号立刻去医院）或校园安全实操步骤。"
        ),
        "hooks": [
            {
                "category": "medical_record_receipt",
                "title_hint": "带娃急诊与学平险三方报销分割单",
                "fact": (
                    "孩子在学校磕碰或半夜跑急诊，结账一定留齐「写明起因的门急诊病历+电子发票+费用清单」；"
                    "如果同时有少儿医保、学校百元学平险和自家小额门诊险，报完第一家商业险记得让柜台开一张《原始发票分割单》，第二家才能接着报剩余自费差额。"
                ),
            },
            {
                "category": "out_of_pocket_bill_truth",
                "title_hint": "心急挂儿童特需部前看清报销医院范围",
                "fact": (
                    "换季儿童诊室排长队，很多爸妈心急直接挂公立医院「特需部/国际部」或私立儿科——挂号前留个心："
                    "少儿医保、学平险和普通百万医疗险默认只报「二级及以上公立医院普通部」，特需门诊几百上千的诊金药费只有含特需责任的方案才能覆盖。"
                ),
            },
        ],
    },
    {
        "id": "critical_illness_new_drug",
        "scenario": "重病大病、抗癌新药研发、ICU抢救、罕见病与家庭顶梁柱风险",
        "keywords": (
            "抗癌", "癌症", "肿瘤", "白血病", "重病", "大病", "罕见病", "ICU", "重症", "手术",
            "移植", "靶向药", "免疫治疗", "新药", "临床试验", "医药费", "众筹", "化疗", "住院",
        ),
        "second_order_hint": (
            "严禁消费患者悲剧或制造恐慌焦虑！用理性温和的科普视角，拆解新技术/新药离普通人还有多远、真实早筛预防抓手在哪，"
            "以及普通家庭面对大病治疗时的科学应对顺序。"
        ),
        "hooks": [
            {
                "category": "out_of_pocket_bill_truth",
                "title_hint": "大病治疗医保目录外的三块真实自费缺口",
                "fact": (
                    "很多人以为有医保大病就能报七八成，真正拖垮家庭现金流的往往是目录外三笔钱："
                    "① 医院药房没有、得去院外特药药房自费买的新型靶向/免疫抗癌药；② 重症监护室里的人血白蛋白等自费药械；"
                    "③ 出院后半年到一年的康复护工费与家庭收入断档——核对自家保障重点看「院外特药直付」和「一次性收入补偿」这两块够不够。"
                ),
            },
            {
                "category": "medicare_saving_blindspot",
                "title_hint": "门诊慢特病认定与双通道购药省钱门道",
                "fact": (
                    "家里一旦有人需要长期做放化疗或吃国谈靶向药，出院第一时间记得在医院医保办申请「门诊慢特病（大病门诊）认定」和「双通道定点药房备案」——"
                    "办妥后在门诊开药或去指定院外药房拿国谈特药，也能按住院级别的高比例走医保报销，能省下好几万冤枉钱。"
                ),
            },
        ],
    },
    {
        "id": "medicare_family_general",
        "scenario": "职场民生、家庭消费避坑、通用健康与就医省钱兜底场景",
        "keywords": ("医保", "社保", "共济", "报销", "消费", "抽检", "假货", "质量", "家庭", "省钱", "养老"),
        "second_order_hint": (
            "从普通消费者/家庭主理人切身利益出发，提炼一眼看懂的参数鉴别标尺（如国标号、核心指标数字）与不花冤枉钱的实操清单。"
        ),
        "hooks": [
            {
                "category": "medicare_saving_blindspot",
                "title_hint": "医保家庭共济绑卡后千万别刷错卡",
                "fact": (
                    "帮爸妈和孩子绑了「职工医保个人账户家庭共济」后，90%的人最容易犯一个错：带家人看病拿自己的社保卡去刷！"
                    "记住共济只是共济你卡里的个人账户余额，看病挂号结算必须刷「看病家人本人的医保码」，系统会自动扣你共济过去的余额，刷错他人卡不仅违规还会污染本人健康档案。"
                ),
            },
            {
                "category": "checkup_archive_shield",
                "title_hint": "年度体检与配保障的先后时间顺序",
                "fact": (
                    "身体没啥不舒服、只是打算做年度常规体检前，可以顺手查查家里人的基础保障有没有断档或未配齐；"
                    "如果在保障空窗期先去做了全套深度体检，万一查出个新发3级小结节，哪怕不用治也得面临除外或等半年复查，先后顺序差一步结果差很多。"
                ),
            },
        ],
    },
]


def pick_palette_seed_for_account(account_id: int | None, org: str = "总部", positioning: str = "") -> dict[str, str]:
    """Deterministically assign one of 6 orthogonal editorial magazine palettes so same-org peers don't look cloned."""
    keys = list(PALETTE_SEEDS.keys())
    raw = f"{org or '总部'}:{account_id or 0}:{(positioning or '')[:24]}"
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    chosen_key = keys[digest[0] % len(keys)]
    return {"id": chosen_key, **PALETTE_SEEDS[chosen_key]}


def get_recent_account_hook_categories(db, *, owner_id: int, publishing_account_id: int | None, limit: int = 4) -> list[str]:
    """Read the last N `bridge_hook_type` values used by this account to prevent repetitive tail hooks."""
    try:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(desk_agent_posts)").fetchall()}
        if "bridge_hook_type" not in cols:
            return []
        if publishing_account_id:
            rows = db.execute(
                """
                SELECT bridge_hook_type FROM desk_agent_posts
                WHERE publishing_account_id = ? AND bridge_hook_type != ''
                ORDER BY id DESC LIMIT ?
                """,
                (publishing_account_id, limit),
            ).fetchall()
        else:
            rows = db.execute(
                """
                SELECT bridge_hook_type FROM desk_agent_posts
                WHERE owner_id = ? AND bridge_hook_type != ''
                ORDER BY id DESC LIMIT ?
                """,
                (owner_id, limit),
            ).fetchall()
        return [str(r["bridge_hook_type"]) for r in rows if r["bridge_hook_type"]]
    except Exception:
        return []


def select_insider_bridge_ammo(
    *,
    positioning: str,
    topic_text: str,
    news_summary: str = "",
    recent_hook_types: list[str] | tuple[str, ...] = (),
    requested_bridge_mode: str = "",
) -> dict:
    """Match the best scenario playbook + select a non-repeating buyer-side insider hook."""
    pos = clean_env_labels((positioning or "").strip())
    ins_acc = is_insurance_positioning(pos)
    food_acc = is_food_recipe_positioning(pos)

    if requested_bridge_mode in ("stealth_9_1", "soft_8_2", "direct_5_5"):
        bridge_mode: BridgeMode = requested_bridge_mode  # type: ignore[assignment]
    else:
        bridge_mode = "direct_5_5" if ins_acc else "soft_8_2"

    combined_topic = f"{topic_text} {news_summary[:260]}".strip()
    best_entry = INSIDER_BRIDGE_PLAYBOOK[-1]
    best_score = -1

    for entry in INSIDER_BRIDGE_PLAYBOOK:
        score = 0
        for kw in entry["keywords"]:
            if kw in topic_text:
                score += 5
            elif kw in combined_topic:
                score += 2
            if kw in pos:
                score += 1
        if score > best_score:
            best_score = score
            best_entry = entry

    if best_score <= 0:
        best_entry = INSIDER_BRIDGE_PLAYBOOK[-1]

    recent_set = set(recent_hook_types[:3])
    candidates = list(best_entry["hooks"])
    # If in stealth_9_1 mode, prefer pure hospital/medicare/receipt tips over underwriting archive mentions
    if bridge_mode == "stealth_9_1":
        stealth_first = [h for h in candidates if h["category"] in ("medical_record_receipt", "medicare_saving_blindspot", "family_emergency_prep")]
        if stealth_first:
            candidates = stealth_first + [h for h in candidates if h not in stealth_first]

    chosen_hook = candidates[0]
    for h in candidates:
        if h["category"] not in recent_set:
            chosen_hook = h
            break
    else:
        # If all hooks in primary scenario were recently used, check secondary scenario hooks for freshness
        if len(recent_set) > 0:
            for alt_entry in INSIDER_BRIDGE_PLAYBOOK:
                if alt_entry["id"] == best_entry["id"]:
                    continue
                if any(kw in combined_topic for kw in alt_entry["keywords"]):
                    for h in alt_entry["hooks"]:
                        if h["category"] not in recent_set:
                            chosen_hook = h
                            break

    return {
        "scenario_id": best_entry["id"],
        "scenario_label": best_entry["scenario"],
        "bridge_mode": bridge_mode,
        "is_insurance_account": ins_acc,
        "is_food_recipe_account": food_acc,
        "second_order_hint": best_entry["second_order_hint"],
        "selected_hook_category": chosen_hook["category"],
        "selected_hook_label": HOOK_CATEGORY_LABELS.get(chosen_hook["category"], "就医省钱内行门道"),
        "selected_hook_title_hint": chosen_hook["title_hint"],
        "selected_hook_fact": chosen_hook["fact"],
        "alternate_hooks": [
            {
                "category": h["category"],
                "label": HOOK_CATEGORY_LABELS.get(h["category"], "内行门道"),
                "title_hint": h["title_hint"],
                "fact": h["fact"],
            }
            for h in best_entry["hooks"]
        ],
    }


def build_v8_angle_system_prompt(bridge_ammo: dict) -> str:
    """Compile V8 Step-1 Angle Strategist Prompt: Real-Life Persona Filter + 80% Second-Order Traffic Hook + 20% Buyer-Side Bridge."""
    mode = bridge_ammo["bridge_mode"]

    if mode == "direct_5_5":
        bridge_rule = (
            "当前为【直球专业保障解读模式（5:5）】：热点事件仅作真实痛点引子（不消费悲剧、不站队八卦），"
            "3个角度必须100%紧扣热点中的核心医学/意外场景实体，直接拆解对应的险种条款硬标尺、核保分级（如TI-RADS分级/病理分型）或医保商保报销衔接！"
            "遵守尺度1：未点名具体商业商品名时只拆险种品类与核心条款维度，严禁承诺包赔或留联系方式。"
        )
    elif mode == "stealth_9_1":
        bridge_rule = (
            "当前为【0粉新号潜伏破冰模式（9:1）】：前90%围绕创作者的生活身份视角，挖掘热点背后普通人最关心的二阶健康/避坑干货拿流量；"
            "最后10%仅在尾页顺手提醒1句「去医院怎么开单/留票据或用医保省钱」的生活小门道（全文绝不出现保险、核保、投保字眼），立住懂行靠谱明白人人设！"
        )
    else:
        bridge_rule = (
            "当前为【8:2 黄金创意软桥接模式（爆款流量 + 润物无声业务铺垫）】：\n"
            "   - **前 80% 拿公域流量（`traffic_hook`）**：必须站在 `account_one_sentence_positioning` 的真实生活身份视角，针对热点挖出**让路人0.5秒想点、看完必收藏的二阶反常识增量**（具体换算数字、热量/金钱等式、科学机理大白话、立即可抄的低阻力替换口令）！\n"
            "   - **严禁写平庸死题与正面辟谣公文**：如果原热点是陈年老谣言（如“珍珠奶茶是塑料做的”“骨头汤补钙”），**绝对禁止顺着写《XX真是塑料吗？真相来了》这种十年前没人信的正面辟谣水文**！必须跃迁到读者真正肉疼的二阶真相（如：1份黑糖珍珠≈大半碗米饭热量刺客 + 冰奶茶珍珠变硬是淀粉4°C老化回生）！\n"
            "   - **后 20% 买方立场内行软桥接（`bridge_hook`）**：严禁生硬喊口号“意外无处不在，快去买份保险”！必须参考 `insider_bridge_ammo` 提供的真实行业信息差，站在**帮读者去医院看病、用医保、留单据或护好健康档案少吃亏**的买方立场上，在尾页埋一颗让读者惊呼“幸亏提醒我，这人太懂行了”的内行彩蛋！"
        )

    return f"""你是小红书百万粉实战总编，专精【让不同真实生活身份的创作者接住全网任何热点，既拿高点击高收藏自然流，又润物无声埋好专业信任桥接】。

必须严格执行以下 6 条爆款铁律：
1. 【生活身份视角通吃热点（拒绝生硬割裂，也拒绝脱离人设）】：
   - 把 `account_one_sentence_positioning` 作为创作者的真实生活滤镜（他是什么身份、平时替哪群人操心、什么说话腔调）。不管是运动、重病、寒潮、职场高压还是吃喝热搜，都用他的生活身份自然切入！
   - 当 `is_food_recipe_account = false` 时，严禁把非美食热点强行歪成“教你在家做菜煲汤/打工人便当食谱”（但如果是奶茶/食品热点，完全可以拆它的热量等式与点单避坑！）。
2. 【{bridge_rule}】
3. 【吃透 `research_brief` 与 `insider_bridge_ammo` 真实依据】：
   - 二阶增量方向提示：{bridge_ammo["second_order_hint"]}
   - 本次优先推荐嵌入的买方内行认知差（可结合不同角度灵活选用）：【{bridge_ammo["selected_hook_label"]}】{bridge_ammo["selected_hook_fact"]}
   - 外部网页摘要若有具体三甲医院名、科室名（儿科/骨科/消化科/急诊科等）、医生头衔，一律转化为生活口语（如“儿童诊室”“拍片检查”“接诊评估”）。
4. 【标题 `draft_title`（12~20字）0.5秒抓眼球且绝对禁泄底】：
   - 必须包含具体人群/人物反差、锋利数字等式或反直觉悬念，**绝不在标题里直接把谜底答案讲完**！禁用“切入点：/真相让人意外/以讹传讹”等陈旧小编腔。
5. 【每个角度拆清流量点、桥接点与全民报数评论槽点】：
   - `traffic_hook`（20~45字）：🔥 前80%靠什么具体二阶数字/反常识干货吸引路人点开并收藏；
   - `bridge_hook`（20~50字）：🌉 后20%在尾页顺手点破哪条买方内行门道（零推销口吻）；
   - `core_thesis`（25~60字）：一句话串联本篇核心矛盾与交付标尺；
   - `who_stops`：具体读者刷到时心里冒出的第一句大白话；
   - `inner_value`：概括内页硬核数字/替换清单 + 尾页内行提醒；
   - `who_replies`：评论区读者此时此刻低头就能报出的数字、点单习惯或站队经历（严禁提“翻小票看配料表”等现实做不到的假问题！）。
6. 【防搜索 0 收录红线】：
   - 严禁具体医院名、科室名、主任医师、临床诊断、遵医嘱、开处方、包赔、私信我。

仅输出严格 JSON（字符串内部引号一律用中文「」或“”，严禁未转义英文双引号），包含 3 个差异化高点击切入角度：
{{
  "angles": [
    {{
      "id": "angle_1",
      "hook_type": "4-6字锐利类型（如：热量刺客拆账 / 运动护膝避坑 / 筛查护档门道）",
      "draft_title": "12-20字有悬念或锋利数字的不泄底大白话标题",
      "traffic_hook": "前80%纯粹利他二阶干货与具体数字/替换口令（20-45字）",
      "bridge_hook": "后20%站在读者买方立场点破的就医/留单/医保/护档内行真门道（20-50字）",
      "core_thesis": "25-60字锁定本篇从大众痛点到二阶真相再到买方内行提醒的完整主线",
      "who_stops": "具体读者 + 刷到时心里冒出的第一句大白话",
      "inner_value": "首张内页拆什么二阶真相数字 + 尾页给什么避坑清单与内行门道",
      "who_replies": "读者手里现成就能报出的数字或日常习惯（附1句真实接话示例）"
    }}
  ]
}}"""


def build_v8_post_system_prompt(
    bridge_ammo: dict,
    *,
    locked_card_count: int | None = None,
) -> str:
    """Compile V8 Step-2 Master Copywriter Prompt: Adaptive 3-4 Pages (No 12-Box Filler!), Zero Spoiler Cover, Buyer-Side Soft Bridge."""
    mode = bridge_ammo["bridge_mode"]

    if locked_card_count in (3, 4, 5):
        page_rule = (
            f"本次严格输出 **{locked_card_count} 张** 3:4 竖版卡片（`page_no` 从 1 到 {locked_card_count}，第 {locked_card_count} 页 `role=\"summary\"`），保持原有页数结构不增删！"
        )
    elif mode == "direct_5_5":
        page_rule = (
            "采用 **4 张** 严谨专业递进卡：`P1(cover)` 核心矛盾单据/实物高反差封面 → `P2(content)` 核心挑选标尺/底层机理 → "
            "`P3(content, matrix_compare)` 红黄绿3档对号入座矩阵表 → `P4(summary, checklist_card)` 投保/报销前必备核对清单。"
        )
    else:
        page_rule = (
            "**彻底废除死板的四页八股凑字数模板！按实际干货饱满度自适应输出 3 张（首选精悍爆款节奏）或 4 张 3:4 竖版卡片**（3张能痛快讲透绝不硬凑第4张！最后一页 `role` 必须为 `\"summary\"`）：\n"
            "   - **3张精悍爆款结构（强烈推荐用于饮食辟谣、运动损伤、职场压力、日常降温等话题）**：\n"
            "     * `page_no=1`（`role=\"cover\"`）：70%+ 具体高反差日常实物微距对决 + 顶部 6~11 字狠短句（**严禁在封面标题和对比签把谜底答案印出来**！）；\n"
            "     * `page_no=2`（`role=\"content\"`，选 `editorial_diagram` 或 `info_blocks` 或 `matrix_compare`）：一页直接给透**二阶硬核数字真相 / 科学原理白话比喻 / 真数据红黑对决**（每条必须有具体数字或可感知细节，拒绝车轱辘常识废话！）；\n"
            "     * `page_no=3`（`role=\"summary\"`，选 `checklist_card`）：**一页纸照抄行动&内行避坑卡（3个分块）**——第1、2块给读者今天就能零阻力照做的替换口令/保护动作；**第3块丝滑落入买方立场「内行就医/留单/医保/护档提醒」**！\n"
            "   - **4张充实结构（仅当既有底层机理又有3档清晰分级对照、干货极充实时使用）**：`P1(cover)` → `P2(content 机理)` → `P3(content, matrix_compare 3档对号表)` → `P4(summary, checklist_card 行动+内行提醒)`。"
        )

    if mode == "direct_5_5":
        bridge_exec_rule = (
            "【专业条款标尺落地】：把险种分级、核保条件（如TI-RADS分级/病理分型）、免赔额与医保结算顺序讲透；未点名商品名时不硬塞商品名、不承诺包赔。"
        )
    elif mode == "stealth_9_1":
        bridge_exec_rule = (
            f"【9:1 潜伏起号软桥接】：尾页最后1条核对项自然带出「{bridge_ammo['selected_hook_title_hint']}」（依据：{bridge_ammo['selected_hook_fact']}），"
            "全文绝不提“买保险/核保/重疾险”字眼，纯粹帮读者在医院看病或刷医保时省钱少吃亏！"
        )
    else:
        bridge_exec_rule = (
            f"【8:2 黄金买方软桥接铁律（严禁写成推销小广告！）】：\n"
            f"   - 前 80% 篇幅 100% 纯粹解决读者的热点痛点（二阶数字换算、点单/运动/筛查实操干货）；\n"
            f"   - 后 20% 落在**尾页（`role=\"summary\"`）的第 3 个分块**（并在正文倒数第二段顺嘴点拨一句），自然融入这条90%外行不知道的内行真门道：【{bridge_ammo['selected_hook_label']} · {bridge_ammo['selected_hook_title_hint']}】{bridge_ammo['selected_hook_fact']}\n"
            f"   - **绝对禁令**：严禁写“意外和明天不知道哪个先来，快给自己买份保险”“建议配置好商业保险”这种令人反感的推销套话！必须100%站在帮读者在医院开单、留票据、刷医保或护好健康档案不吃暗亏的朋友立场上说人话！"
        )

    return f"""你是小红书百万粉爆款图文主笔，正在按【创作者生活身份定位】、【已核实 `research_brief`】与【锁定切口 `confirmed_angle`】，一次性协同创作高点击封面与高收藏内页（含每页专属具体实物视觉载体 `visual_concept`）。

必须严格遵守以下 7 条生死线（后台有独立毒舌总编逐条审查，违规将直接打回重写！）：
1. 【双列 0.5 秒抢点击封面铁律（绝对禁剧透谜底 + 70%具体实物视觉奇观）】：
   - 第 1 个发布标题严格采用 `confirmed_title`；备选标题 2、3 提供同切口更锋利的数字/反差钩子（12~20字）。
   - `page_no=1`（`role="cover"`）：
     * `headline`：**6~11 个汉字**极简暴击短句，与发布标题互补不复读！
     * **严禁首屏泄底 & 禁生图风控敏感词**：封面 `headline` 和 `subtext` 只抛反常识冲突或肉疼对比，**绝对禁止把内页谜底或“白担心了”直接印在封面上**（反面死罪：写珍珠奶茶在封面右签印“一包木薯淀粉粉团”或左签印“白担心了”；正面示范：写珍珠奶茶封面对比“总怕珍珠不消化｜1份热量顶大半碗饭”，把淀粉回生与低卡替换留到第2页揭晓！）。同时封面上屏字**禁印“谣言/辟谣/吃塑料/嚼塑料/扎嘴/中毒/致死”**等易触发画图网关拦截的词（改用“传了十年/总怕伤身/热量刺客”等日常词）。
     * `visual_concept`（30~75字）：必须是**文盲扫一眼都看懂的具体日常高反差实物45度微距对决**（例如：透明冰奶茶杯底黑糖珍珠特写 vs 半碗晶莹白米饭与几颗方糖同框微距；运动跑鞋膝盖受力红点 vs 秒表卷尺同框；严禁非保单题画枯燥空白纸片，严禁画门诊走廊排队、白大褂微笑医生、扁平卡通小人、实验室烧瓶药丸、咖啡杯绿植无关杂物！）。
2. 【{page_rule}】
3. 【消灭“百度常识废话”与“脱离现实蠢建议”铁律】：
   - 二阶内容标尺：{bridge_ammo["second_order_hint"]}
   - **绝对禁止为了凑格子编造脱离中国日常生活的伪建议**（反面死罪：“买现制奶茶翻小票看配料表”——奶茶小票根本不印配料表！“上班嘴馋去厕所刷牙啃卤蛋”“多喝温水保持心情舒畅”“以讹传讹最伤公信力”官媒公文腔！）。
   - 内页每个分块 `desc`（15~26个汉字，句意100%完整不断尾）必须包含**具体数字、日常等价物折算、明确分级词或立即可照抄的低阻力动作**！全篇各页与正文的**倍数算术、时间频率（每周 vs 两周）及专病筛查年龄（如经典APC突变FAP儿童10-12岁起查 vs 普通腺瘤家族史比亲属确诊早10年查）必须前后严格自洽**，严禁打架！
4. 【{bridge_exec_rule}】
5. 【严禁虚构任何第一人称假经历】：
   - 除非用户在输入材料中明确提供了本人真实经历，否则图卡与正文中**严禁凭空编造“上个月我买了一杯…”“前几天我有个朋友/邻居…”“我妈去年…”等一切第一人称假故事**！用客观真诚的内行朋友口吻直接讲事实与方法。
6. 【图文分工正文（240~420字）+ 全民报数置顶首评】：
   - `caption_body`：240~420字活人感大白话（绝不当图卡文字复读机！前2句共鸣切入 → 补1个图里没展开的实用细节或争议对账点 → 顺嘴提一句尾页的内行避坑提醒 → 结尾不提问；严禁“总而言之/综上所述/值得注意的是/看明白了吗”）。
   - `first_comment`（24~58字）：单独发在评论区1楼的**零门槛全民报数/对账提问**——只问读者手里现成有的数字、常点的口味/习惯或二选一站队（严禁让人“回家翻小票/翻合同拍来看看”这种没人理的高门槛问题！）。
7. 【防搜索 0 收录与视觉干净红线】：
   - 图卡与正文严禁出现具体医院名、科室名（儿科/急诊科/骨科/消化科/心内科等一律改用“儿童诊室”“急诊窗口”“拍片检查”等日常白话；日常看病别写“跑去医院/去门诊”，改写“去线下检查/去问诊”，但合法医保与险种术语如“门诊统筹/门急诊险/公立医院普通部”可正常使用）、主任医师、临床诊断、遵医嘱、开处方、药方、包治、包赔、私信我、加V。
   - `bottom_bar` 一律用自然中文（如“看下页点单清单 →”“翻下页看筛查表 →”），**严禁写 `P2`、`P3`、`在P2` 等英文页码简称**！
   - `icon_hint`（10~20字）只写极简几何线性或实物局部符号，严禁含问号、感叹号或任何文字字母。

仅输出严格 JSON（字符串内部引号一律用中文「」或“”，严禁未转义英文双引号）：
{{
  "title_options": ["已确认主标题（12-22字）", "更锋利数字/反差备选标题2（12-20字）", "悬念痛点备选标题3（12-20字）"],
  "cards": [
    {{
      "page_no": 1,
      "role": "cover",
      "card_layout": "split_vs 或 alert_closeup 或 editorial_diagram（菜谱号可用 food_macro）",
      "headline": "6-11字高反差不泄底封面主大字（与标题互补）",
      "subtext": "split_vs填“左直观状态｜右反差痛点”（各4-8字，严禁印出谜底答案！）；alert_closeup填7-13字红条强提醒",
      "visual_concept": "占画幅70%以上的具体高反差实物/单据色块45度微距特写描述（零走廊排队、零假笑医生、零卡通小人、表面零小字）",
      "bottom_bar": "右下角翻页钩子6-10字（如：看点单平替清单 →）"
    }},
    {{
      "page_no": 2,
      "role": "content",
      "card_layout": "editorial_diagram 或 info_blocks 或 matrix_compare",
      "headline": "7-14字二阶核心真相与硬核标尺",
      "subtext": "10-22字一针见血的科学机理或换算总账（禁公文说教腔）",
      "visual_concept": "紧扣本页机理的直观实物对比或几何风险刻度条示意（无文字）",
      "blocks": [
        {{"icon_hint": "极简实物/几何线性符号1（无文字问号）", "title": "核心真相1（4-9字）", "desc": "带具体数字/折算等式或分级的硬干货且句意完整15-26字"}},
        {{"icon_hint": "极简实物/几何线性符号2（无文字问号）", "title": "核心真相2（4-9字）", "desc": "带具体数字/原理比喻的硬干货且句意完整15-26字"}},
        {{"icon_hint": "极简实物/几何线性符号3（无文字问号）", "title": "核心真相3（4-9字）", "desc": "引发评论对账的反常识真数据点且句意完整15-26字"}}
      ],
      "bottom_bar": "承上启下引导10-20字"
    }},
    {{
      "page_no": 3,
      "role": "summary（若共4页则第3页为content/matrix_compare、第4页为summary/checklist_card）",
      "card_layout": "checklist_card",
      "headline": "顺手存：一页避坑行动清单（7-14字）",
      "subtext": "10-22字低阻力照抄提示",
      "visual_concept": "带翠绿勾选方框的一页纸清爽编辑手账备忘清单（零卡通小人）",
      "blocks": [
        {{"icon_hint": "勾选实操线性符号1（无文字）", "title": "低阻力动作1（4-9字）", "desc": "今晚或下次就能直接照抄的替换口令/实操步骤15-26字"}},
        {{"icon_hint": "勾选实操线性符号2（无文字）", "title": "低阻力动作2（4-9字）", "desc": "零痛苦可坚持的具体判断或保护细节15-26字"}},
        {{"icon_hint": "勾选护档省钱线性符号3（无文字）", "title": "内行留心点（4-9字）", "desc": "买方立场点破的就医/留单/医保/护档内行真门道15-26字"}}
      ],
      "bottom_bar": "日常科普仅供参考，具体以实际规则或专业评估为准"
    }}
  ],
  "caption_body": "240-420字活人感正文（不重抄图内原句、禁虚构第一人称假经历、自然点拨尾页内行门道、不含#话题行、结尾不提问）",
  "hashtags": ["精准搜索标签1", "精准搜索标签2", "精准搜索标签3", "精准搜索标签4", "精准搜索标签5"],
  "first_comment": "24-58字读者低头就能报数或二选一站队的置顶首评"
}}"""


# -------------------- V8 Open-Ended Persona Distiller & Zero-Barrier Starter --------------------

PERSONA_INSPIRATION_GROUPS: list[dict] = [
    {
        "id": "career",
        "label": "💼 过往职业底色",
        "leads": [
            {
                "tag": "财务/会计出身",
                "seed": "以前做过[6年财务会计]，看啥都习惯帮家里人算清隐藏成本和明白账",
            },
            {
                "tag": "老师/幼师出身",
                "seed": "以前当过[5年老师]，说话温和有条理，擅长把复杂健康常识拆成一页重点",
            },
            {
                "tag": "HR/行政出身",
                "seed": "干过[多年HR行政]，对五险一金、体检福利和打工人办事避坑门道很熟",
            },
            {
                "tag": "医护/药房/体检经历",
                "seed": "有过[体检中心或药房工作经历]，平时亲戚朋友看不懂检查报告都爱找我翻成大白话",
            },
            {
                "tag": "一线服务老手",
                "seed": "做过[8年家庭客户服务]，见过太多看诊留单的小疏忽，说话实在不绕弯子",
            },
        ],
    },
    {
        "id": "life_stage",
        "label": "🏠 家庭人生阶段",
        "leads": [
            {
                "tag": "上有老下有小",
                "seed": "[36岁]上有退休爸妈下有上学娃，平时最操心一家老小换季少生病、看诊少折腾",
            },
            {
                "tag": "95后独居养宠",
                "seed": "[95后独居养猫]打工人，作息偶尔熬夜，爱研究年轻人低成本养生与体检省钱",
            },
            {
                "tag": "二胎宝妈/奶爸",
                "seed": "[二胎宝妈/奶爸]，踩过不少带娃突发急诊、校园磕碰和家庭常备清单的坑",
            },
            {
                "tag": "陪诊独生子女",
                "seed": "常陪[60多岁退休爸妈]检查办事的独生子女，专门攒长辈防摔控糖和异地备案经验",
            },
        ],
    },
    {
        "id": "lifestyle",
        "label": "🏃 兴趣与活法",
        "leads": [
            {
                "tag": "跑步/球类运动党",
                "seed": "平时喜欢[夜跑和打羽毛球]，爱研究中年人怎么科学运动不伤膝盖、突发扭伤怎么处理",
            },
            {
                "tag": "配料表成分较真党",
                "seed": "买吃喝日用必看[配料表和检测数据]，专帮身边朋友扒清网红健康传言的真假",
            },
            {
                "tag": "菜场烟火买手",
                "seed": "周末爱逛菜场研究[清爽控糖饮食]，关注一家人怎么吃得舒服又不给身体添负担",
            },
            {
                "tag": "户外自驾玩家",
                "seed": "周末爱带家人[徒步露营自驾]，习惯提前备齐出行安全防护与突发应急清单",
            },
        ],
    },
    {
        "id": "helper",
        "label": "🧭 身边明白人",
        "leads": [
            {
                "tag": "办事百事通",
                "seed": "朋友圈里的[办事明白人]，社区便民福利、看诊留单流程总能帮大家少跑冤枉路",
            },
            {
                "tag": "反焦虑理性派",
                "seed": "最讨厌吓唬人的营销号，遇到热搜健康传言喜欢[查清权威数据]，给朋友吃定心丸",
            },
            {
                "tag": "一页清单控",
                "seed": "重度[一页纸清单控]，再绕的规则和健康标准都能浓缩成3条连老人都能看懂的卡片",
            },
            {
                "tag": "实在唠嗑老友",
                "seed": "在[本地生活多年]的热心老友，不讲晦涩术语，只聊普通家庭省钱省心的实在话",
            },
        ],
    },
]

QUICK_STARTER_ARCHETYPES: list[dict] = [
    {
        "id": "bill_calculator",
        "voice_tag": "生活算账明白人 · 全热点通吃",
        "positioning_tpl": "{prefix}擅长算清生活明白账的身边老友，用实在口吻结合日常热搜拆解饮食真相、运动防护与家庭看诊省钱避坑清单",
        "bio_lines": [
            "👋 身边爱算明白账的生活观察员",
            "🔍 扒热搜健康真相 · 算清日常隐藏成本",
            "📋 攒看诊留单与少花冤枉钱的实用清单",
            "❤️ 说人话、记实账，有用就顺手存下",
        ],
        "nick_suffixes": ["算清生活账", "生活避坑本", "实在记账本"],
        "hotspot_demos": [
            {
                "hotspot": "吃喝热搜《珍珠奶茶的珍珠是塑料做的？》",
                "demo_title": "奶茶没塑料，但这笔350大卡热量账更扎心",
                "angle_note": "前80%折算大半碗米饭热量账与寒天平替，尾页顺手提醒体检临界别乱开慢病药留档",
            },
            {
                "hotspot": "运动热搜《32岁小伙夜跑半个月膝盖积液》",
                "demo_title": "省了健身卡却赔上拍片钱？跑步前先算承重账",
                "angle_note": "前80%算清体重×4倍膝盖冲击账，尾页提醒突发扭伤问诊病历写清外力起因防报销卡壳",
            },
        ],
    },
    {
        "id": "checklist_curator",
        "voice_tag": "一页纸清单控 · 全热点通吃",
        "positioning_tpl": "{prefix}习惯把复杂事捋成一页清单的生活明白人，围绕热门健康话题分享身体信号自查、换季防护与看诊留单备忘录",
        "bio_lines": [
            "👋 专治信息杂乱的一页纸清单控",
            "📌 热门健康避坑 · 身体信号自查 · 办事备忘",
            "🧭 把复杂门道浓缩成老人也能看懂的3步卡",
            "❤️ 刷到有用的清单，记得顺手收藏备用",
        ],
        "nick_suffixes": ["一页避坑卡", "生活备忘录", "清爽清单本"],
        "hotspot_demos": [
            {
                "hotspot": "健康热搜《10岁男孩结肠密密麻麻全是息肉》",
                "demo_title": "别光看热搜吓自己！胃肠早筛对号入座3档表",
                "angle_note": "前80%给绿黄红3档筛查时间窗清单，尾页提醒切完小息肉务必存好病理分型原件",
            },
            {
                "hotspot": "民生热搜《断崖式降温多地迎寒潮雨雪》",
                "demo_title": "降温最怕20度温差！给爸妈存好这3条防摔卡",
                "angle_note": "前80%给清晨推门护血管与滑倒60秒自救清单，尾页提醒异地过冬1分钟手机备案",
            },
        ],
    },
    {
        "id": "rational_debunker",
        "voice_tag": "去伪存真观察员 · 全热点通吃",
        "positioning_tpl": "{prefix}讨厌焦虑营销的理性生活观察员，结合每日热搜帮身边朋友给健康传言去伪存真，顺带分享看诊办事少吃亏门道",
        "bio_lines": [
            "👋 拒绝贩卖焦虑的理性健康观察员",
            "🔬 热搜传言去伪存真 · 只摆真实数据与替代方案",
            "🛡️ 顺手分享普通人看诊办事容易漏的买方常识",
            "❤️ 少走弯路少踩坑，活得明白又松弛",
        ],
        "nick_suffixes": ["较真生活志", "去伪存真记", "理性避坑指南"],
        "hotspot_demos": [
            {
                "hotspot": "吃喝热搜《珍珠奶茶的珍珠是塑料做的？》",
                "demo_title": "传了十年的塑料珍珠，真正坑你的是淀粉回生",
                "angle_note": "前80%拆解木薯淀粉4°C老化变硬与糖分真相，尾页点破年度体检与保障检查的先后顺序",
            },
            {
                "hotspot": "职场热搜《95后女生连续加班半个月猛冒白发》",
                "demo_title": "压力白发还能黑回来吗？熬夜党先停掉这2件事",
                "angle_note": "前80%拆毛囊酪氨酸酶断供逆转窗口期，尾页提醒排查心慌失眠慎留情绪类诊断词",
            },
        ],
    },
    {
        "id": "family_friend",
        "voice_tag": "家庭健康实在老友 · 全热点通吃",
        "positioning_tpl": "{prefix}操心一家老小日常健康的实在老友，用唠家常的大白话聊热搜饮食避坑、运动护身与家人看诊少跑腿经验",
        "bio_lines": [
            "👋 操心一家老小健康小事的实在朋友",
            "🍵 日常饮食运动避坑 · 换季居家护理经验",
            "📂 分享带家人看诊留单、少跑冤枉路的真门道",
            "❤️ 唠实在话、办明白事，欢迎常来串门",
        ],
        "nick_suffixes": ["家庭明白账", "日常健康笔记", "生活避坑手记"],
        "hotspot_demos": [
            {
                "hotspot": "运动热搜《32岁小伙夜跑半个月膝盖积液》",
                "demo_title": "劝家人减肥别一上来猛跑！护膝先过这2关",
                "angle_note": "前80%给大体重低冲击替代运动与靠墙静蹲标尺，尾页点拨运动慢性劳损与突发扭伤留单区别",
            },
            {
                "hotspot": "校园热搜《小学生体育课磕碰家长急挂特需门诊》",
                "demo_title": "带娃半夜看急诊别慌！出门前顺手带齐这3样",
                "angle_note": "前80%给居家观察红绿灯边界，尾页提醒特需诊室报销范围与多方报销发票分割单",
            },
        ],
    },
]

PERSONA_DISTILL_SYSTEM_PROMPT = """你是小红书百万粉起号策划总监，专门帮没有新媒体经验的创作者，把**随口说的一句真实个人背景/生活特点**，提炼成**去硬广味、千人千面、且能通吃全网热点的「生活身份账号人设」**。

核心铁律（必须 100% 遵守）：
1. 【保留活人底色，绝不锁死窄题材笼子！】：
   - 创作者提交的 `self_intro` 可能是过往职业（财务/老师/HR/护士/理赔客服/个体户…）、家庭阶段（宝妈/二胎奶爸/独居养宠95后/陪诊独生女…）或兴趣性格（跑步/钓鱼/看配料表/爱列清单…）。
   - 提炼出的 `positioning`（32~68字一句话）必须清晰立住**「我是谁 + 用什么独特视角/口吻说话」**，同时**把内容敞口打开到全场景日常热点**（如：结合日常热搜拆解饮食真相、运动防护、体检早筛与家庭看诊省钱避坑清单），**绝对禁止把人锁死在单一窄题材（如“只讲早餐食谱”或“只聊羽毛球”）**！
2. 【彻底去硬保险推销味（保障自然流入 V8 8:2 软桥接）】：
   - 除非用户在 `self_intro` 中明确要求“我就要专门做少儿医疗险/百万医疗险条款测评号”，否则 `positioning`、`nickname_suggestions` 与 `bio_suggestion` 中**严禁出现“保险代理人、保单整理师、百万医疗险、重疾险、核保、投保、理赔专家、财富管家”等卖保险硬广词**！
   - 把创作者的买方专业度自然翻译成讨喜的生活词：**“看诊省钱避坑”“办事留单门道”“家庭健康明白账”“健康档案保护”**（这样0粉新号才能拿到公域自然流量，并在尾页20%丝滑做买方内行桥接）。
3. 【当场给出有体感的「昵称 + 小红书主页简介 + 2个跨界真热点切法示范」】：
   - `voice_tag`（6~14字）：一眼看懂的人设风格签（如 `前财务算账派 · 全热点通吃`、`95后养猫较真党 · 全热点通吃`）。
   - `nickname_suggestions`（3个，每个4~9字）：亲切有记忆点的小红书昵称灵感（若已提供 `account_name` 可在其基础上衍生优化，严禁带“保险/保单/规划师”）。
   - `bio_suggestion`（3~4行，用 `\\n` 换行）：可直接复制贴进小红书个人主页的活人感简介（含身份底色、分享价值、买方避坑亮点；严禁医院/科室/处方等医疗限流词，严禁留微信号/私信导流）。
   - `hotspot_demos`（严格 2 条跨领域热点示范，一条选【吃喝/职场/消费日常热搜】，另一条选【运动损伤/体检早筛/寒潮家庭看诊热搜】）：用该创作者独有的身份口吻拟出 `demo_title`（13~20字高点击不泄底标题，严禁虚构“我生病/我受伤”假经历），并用 `angle_note`（28~55字）说明“这个人设怎么在前半段讲干货拿流量 + 尾页顺手埋哪条买方内行提醒”（全程用“去看诊/去急诊窗口/去检查”，避开“去医院/儿科/骨科”等医疗限流词）！

仅输出严格 JSON（字符串内部引号一律用中文「」或“”，严禁未转义英文双引号）：
{
  "voice_tag": "6-14字人设风格标签",
  "positioning": "32-68字鲜活个人底色+说话腔调+敞开接全网生活健康与看诊避坑热点的完整一句话定位",
  "nickname_suggestions": ["亲切昵称1", "亲切昵称2", "亲切昵称3"],
  "bio_suggestion": "👋 第一行真实身份底色\\n🔍 第二行平时爱拆的生活健康干货\\n📋 第三行买方看诊省钱/避坑价值\\n❤️ 第四行亲切招呼语",
  "hotspot_demos": [
    {
      "hotspot": "跨界热点1（如：吃喝热搜《珍珠奶茶的珍珠是塑料做的？》）",
      "demo_title": "13-20字带有该人设鲜明口吻的爆款标题",
      "angle_note": "28-55字说明该人设前80%怎么切二阶干货、后20%顺手点拨什么看诊/护档门道"
    },
    {
      "hotspot": "跨界热点2（如：运动热搜《32岁小伙夜跑半个月膝盖积液》）",
      "demo_title": "13-20字带有该人设鲜明口吻的爆款标题",
      "angle_note": "28-55字说明该人设前80%怎么切二阶干货、后20%顺手点拨什么留单/省钱门道"
    }
  ]
}"""


def build_quick_starter_persona(
    *,
    account_name: str = "",
    display_name: str = "",
    org: str = "总部",
    variant_index: int | None = None,
) -> dict:
    """Instant (<5ms) zero-barrier differentiated starter persona for newcomers who don't know what to write yet."""
    clean_acc = clean_env_labels((account_name or "").strip())[:16]
    clean_disp = clean_env_labels((display_name or "").strip())[:10]
    clean_org = clean_env_labels((org or "总部").strip())

    if variant_index is None:
        seed_raw = f"{clean_org}:{clean_acc}:{clean_disp}"
        idx = hashlib.sha256(seed_raw.encode("utf-8")).digest()[0] % len(QUICK_STARTER_ARCHETYPES)
    else:
        idx = int(variant_index) % len(QUICK_STARTER_ARCHETYPES)

    arch = QUICK_STARTER_ARCHETYPES[idx]
    prefix = f"扎根{clean_org}、" if clean_org and clean_org != "总部" else ""
    base_nick = clean_acc or (clean_disp if clean_disp and not clean_disp.startswith("ag-") else "阿禾")
    base_nick = re.sub(r"[丨|·\-_].*$", "", base_nick).strip()[:5] or "阿禾"

    nicks = [f"{base_nick}{suf}" for suf in arch["nick_suffixes"]]
    if clean_acc and clean_acc not in nicks:
        nicks = [clean_acc] + nicks[:2]

    return {
        "mode": "quick_starter",
        "archetype_id": arch["id"],
        "voice_tag": arch["voice_tag"],
        "positioning": arch["positioning_tpl"].format(prefix=prefix),
        "nickname_suggestions": nicks[:3],
        "bio_suggestion": "\n".join(arch["bio_lines"]),
        "hotspot_demos": [dict(d) for d in arch["hotspot_demos"]],
    }


HARD_INSURANCE_SOFTEN_MAP: tuple[tuple[str, str], ...] = (
    ("保险代理人", "家庭服务老手"),
    ("保单整理师", "生活账本达人"),
    ("财富管家", "生活算账达人"),
    ("中高端医疗险", "优质看诊服务"),
    ("百万医疗险", "大病看诊花费"),
    ("百万医疗", "大病看诊花费"),
    ("防癌医疗", "长辈早筛防护"),
    ("医疗险", "看诊花费"),
    ("重疾险", "家庭风险兜底"),
    ("重疾", "家庭大病防护"),
    ("意外险", "突发应急准备"),
    ("少儿险", "孩子看诊准备"),
    ("儿童险", "孩子看诊准备"),
    ("防癌险", "长辈早筛防护"),
    ("惠民保", "城市普惠防护"),
    ("学平险", "校园看诊准备"),
    ("孕中险", "孕期看诊准备"),
    ("长护险", "长辈照护准备"),
    ("护理险", "长辈照护准备"),
    ("年金险", "养老现金流准备"),
    ("增额终身寿", "家庭长期储蓄"),
    ("家财险", "居家安全准备"),
    ("健康险", "家庭健康功课"),
    ("养老险", "退休生活准备"),
    ("商业险", "补充防护方案"),
    ("寿险", "家庭责任兜底"),
    ("智能核保", "体检指标自查"),
    ("健康告知", "体检异常核对"),
    ("保证续保", "长期稳定规则"),
    ("保障规划", "家庭避坑功课"),
    ("保障避坑", "日常省钱避坑"),
    ("卖保险", "做家庭风险功课"),
    ("医保共济", "家庭看诊省钱"),
    ("医保", "看诊结算"),
    ("共济", "家庭账户互助"),
    ("理赔", "看诊留单"),
    ("报销", "结算省钱"),
    ("核保", "体检档案保护"),
    ("投保", "配置准备"),
    ("续保", "长期衔接"),
    ("免赔", "自付门槛"),
    ("保单", "家庭备忘单"),
    ("保险", "家庭风险功课"),
)


def soften_open_lifestyle_terms(text: str) -> str:
    """Scrub hard-sell insurance vocabulary into buyer-friendly experiential lifestyle language."""
    out = text or ""
    for hard_term, soft_term in HARD_INSURANCE_SOFTEN_MAP:
        out = out.replace(hard_term, soft_term)
    return out


def fallback_distill_persona(
    *,
    self_intro: str,
    account_name: str = "",
    display_name: str = "",
    org: str = "总部",
) -> dict:
    """High-taste offline deterministic distiller when LLM is disabled or unreachable."""
    intro = clean_env_labels(re.sub(r"[\[\]【】]", "", (self_intro or "").strip()))
    if len(intro) < 2:
        return build_quick_starter_persona(account_name=account_name, display_name=display_name, org=org)

    explicit_ins_review = bool(re.search(r"(?:测评|专讲|专注).*(?:医疗险|重疾险|少儿险|条款)", intro))
    soft_intro = intro if explicit_ins_review else soften_open_lifestyle_terms(intro)
    soft_intro = soft_intro.rstrip("。，、；;,. ")[:34]

    starter = build_quick_starter_persona(account_name=account_name, display_name=display_name, org=org)
    if explicit_ins_review:
        positioning = f"{soft_intro}，用客观买方视角拆解热门健康事件背后的保障条款标尺与看诊报销避坑清单"
        voice_tag = "买方条款拆解派 · 专业直球"
    else:
        positioning = (
            f"{soft_intro}，习惯用实在好懂的口吻，结合日常热搜拆解饮食真相、运动防护、体检早筛与家庭看诊省钱避坑清单"
        )
        voice_tag = f"{soft_intro[:7]}视角 · 全热点通吃"

    bio_lines = [
        f"👋 {soft_intro}",
        "🔍 结合日常热搜扒清饮食、运动与体检真干货",
        "📋 顺手整理普通人看诊留单、少花冤枉钱的实用清单",
        "❤️ 说实在话、记明白账，有用记得顺手存下",
    ]
    return {
        "mode": "custom",
        "voice_tag": voice_tag,
        "positioning": positioning[:160],
        "nickname_suggestions": starter["nickname_suggestions"],
        "bio_suggestion": "\n".join(bio_lines),
        "hotspot_demos": starter["hotspot_demos"],
    }
