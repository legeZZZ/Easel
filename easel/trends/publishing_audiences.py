"""Audience labels for editorial planning, shared across publishing platforms."""

GROUPS = (
    ("life-stage", "生活阶段与家庭角色", (
        ("early-childhood-parents", "备孕、孕产与婴幼儿家庭"),
        ("school-age-parents", "学龄儿童与青少年的家长"),
        ("young-adults", "大学生与初入职场人群"),
        ("working-adults", "在职与通勤人群"),
        ("midlife-adults", "中年人群"),
        ("older-adults", "银发与退休人群"),
        ("family-caregivers", "长辈照护者与家庭健康管理者"),
    )),
    ("daily-health", "日常健康兴趣", (
        ("nutrition", "饮食营养与科学控重"),
        ("exercise", "日常运动与健身入门"),
        ("sleep", "睡眠与规律作息"),
        ("relaxation", "压力管理与身心放松"),
        ("screening", "体检与健康早筛"),
        ("seasonal-wellness", "中医养生与节气食养"),
    )),
    ("care-needs", "就医与健康管理需求", (
        ("chronic-care", "慢病管理与定期随访"),
        ("cardiometabolic", "血压、血糖与血脂管理"),
        ("medical-navigation", "就医、陪诊与复诊准备"),
        ("recovery", "康复与长期照护"),
    )),
    ("protection", "保险与保障需求", (
        ("insurance-newcomers", "想了解健康保险的新人"),
        ("family-protection", "有家庭保障规划需求"),
        ("dependent-protection", "关注孩子或父母的保障"),
        ("claims-support", "关注理赔与就医服务"),
    )),
    ("ai", "AI 与内容创作", (
        ("ai-beginners", "AI 入门学习者"),
        ("ai-work", "职场 AI 提效人群"),
        ("ai-creators", "图文、短视频与 AI 创作者"),
        ("ai-builders", "AI 开发者与行业观察者"),
    )),
)

AUDIENCE_TREE = [
    {"id": group, "label": label, "children": [{"id": key, "label": name} for key, name in leaves]}
    for group, label, leaves in GROUPS
]
AUDIENCE_IDS = {key for _, _, leaves in GROUPS for key, _ in leaves}
