"""Editable IP, content, and business-purpose relationships."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .editorial import INSURANCE_BOUNDARIES, INSURANCE_CATEGORIES, INSURANCE_POSITIONING

Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
Title = Annotated[str, Field(min_length=1, max_length=100)]
Detail = Annotated[str, Field(max_length=500)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class IPType(Input):
    id: Key
    name: Title
    identity: Detail = ""
    positioning: Detail = ""


class Content(Input):
    id: Key
    name: Title
    audience: Title
    topic: Title
    format: Detail = ""
    description: Detail = ""
    series: Detail = ""


class Goal(Input):
    id: Key
    name: Title
    category: Title
    description: Detail = ""


class Path(Input):
    id: Key
    ip_id: Key
    content_id: Key
    goal_id: Key
    approach: Detail = ""
    next_step: Detail = ""


class Planning(Input):
    ips: list[IPType] = Field(default_factory=list, max_length=60)
    contents: list[Content] = Field(default_factory=list, max_length=120)
    goals: list[Goal] = Field(default_factory=list, max_length=60)
    paths: list[Path] = Field(default_factory=list, max_length=400)

    @model_validator(mode="after")
    def check_links(self):
        for entries in (self.ips, self.contents, self.goals, self.paths):
            if len({item.id for item in entries}) != len(entries):
                raise ValueError("同一类矩阵记录的标识必须唯一")
        ips = {item.id for item in self.ips}
        contents = {item.id for item in self.contents}
        goals = {item.id for item in self.goals}
        used = set()
        for path in self.paths:
            if path.ip_id not in ips or path.content_id not in contents or path.goal_id not in goals:
                raise ValueError("每条创作路径须关联已有的 IP、内容特征和经营目的")
            key = (path.ip_id, path.content_id, path.goal_id)
            if key in used:
                raise ValueError("这组 IP、内容特征和经营目的已配置")
            used.add(key)
        return self


def default_planning(track: str) -> Planning:
    if track == "insurance":
        approaches = ("用家庭就医清单讲合同和材料核对", "用成人就医场景讲合同与办理顺序",
                      "用已注明的虚构示例或获同意的匿名经历讲材料和补件",
                      "核对公开文件、适用人群、适用地区和生效日期")
        categories = list(INSURANCE_CATEGORIES.items())
        return Planning(
            ips=[IPType(id="insurance-agent", name="健康保险职业人", identity="健康险代理人",
                        positioning=INSURANCE_POSITIONING)],
            contents=[Content(id=id_, name=name, audience="正在办理健康险相关事项的家属", topic=name)
                      for id_, name in categories],
            goals=[Goal(id="family-help", name="家属办事指引", category="专业科普", description=INSURANCE_BOUNDARIES)],
            paths=[Path(id=id_, ip_id="insurance-agent", content_id=id_, goal_id="family-help", approach=approach,
                        next_step="核对原始文件和已有保单，以合同和当地规定为准")
                   for (id_, _), approach in zip(categories, approaches)],
        )
    if track != "health":
        return Planning()
    ips = [
        ("tcm", "中医", "中医师", "讲节气与养生依据"),
        ("food", "药食", "营养专业人员", "讲食材与食养"),
        ("wellness", "养生", "生活创作者", "示范日常习惯"),
        ("education", "健康科普", "健康编辑", "把问题变成行动卡"),
        ("chronic", "慢病", "专科医生", "讲心脑血管与随访"),
        ("insurance", "保险服务", "代理人", "讲理赔和服务协作"),
    ]
    contents = [
        ("rest", "老年人 × 作息放松", "老年人", "作息放松", "科普解读、日常示范",
         "节气作息、睡眠和放松", "好好睡觉、好好放松"),
        ("nutrition", "家庭 × 食材与食养", "家庭", "食材与食养", "科普解读、实拍",
         "家常食材、选用依据和适用范围", "好好吃饭"),
        ("activity", "家庭 × 饮食与运动", "家庭", "饮食与运动", "实拍、行动卡",
         "一餐怎么选、一家人怎么动", "好好吃饭、好好运动"),
        ("children", "少儿 × 日常习惯", "少儿及家长", "日常习惯", "场景示范、清单",
         "用家庭场景做记录和安排", "五好生活"),
        ("followup", "老年人 × 随访与并发症", "老年人及家属", "随访与并发症", "政策解读、清单",
         "共用随访主题，分工讲资料和风险", "心脑血管随访系列"),
        ("claims", "老年人 × 理赔案例", "老年人及家属、候选人", "理赔案例", "案例演绎、清单",
         "共用一份注有示例标识的出院材料", ""),
    ]
    goals = [
        ("reach", "曝光与涨粉", "传播", "用季节话题带回作息系列"),
        ("belief", "传播健康理念", "传播", "把五好生活做成家庭行动卡"),
        ("trust", "建立专业信任", "客户", "讲依据、适用范围和就医边界"),
        ("service", "客户经营", "客户", "用随访准备清单回应持续需求"),
        ("acquire", "获客", "客户", "面向家庭讲材料准备与咨询路径"),
        ("recruit", "增员", "团队", "面向候选人讲岗位协作与成长"),
    ]
    paths = [
        ("tcm", "rest", "reach", "解释节气作息建议的依据和适用范围", "看作息系列的下一篇"),
        ("wellness", "rest", "reach", "演示日常怎么安排休息和放松", "关注作息系列"),
        ("tcm", "nutrition", "trust", "讲节气食养的来源与适用范围", "查看配套食材说明"),
        ("food", "nutrition", "trust", "用家常食材示范怎么选、怎么搭配", "收藏食材选择清单"),
        ("food", "activity", "belief", "用一餐实拍讲家庭饮食选择", "挑一顿饭实践"),
        ("wellness", "activity", "belief", "示范全家怎么开始日常活动", "安排一次家庭活动"),
        ("education", "activity", "belief", "把饮食与运动的建议做成行动卡", "保存家庭行动卡"),
        ("education", "children", "belief", "用家庭情景展示如何记录和安排日常习惯", "选一个习惯开始记录"),
        ("education", "followup", "trust", "把随访要带的资料和待问问题做成清单", "收藏就诊准备清单"),
        ("education", "followup", "service", "按家属实际遇到的随访问题整理准备步骤", "对照清单准备下一次随访"),
        ("chronic", "followup", "trust", "由专科医生解释适用范围、风险和就医边界", "查看随访系列的专业解读"),
        ("chronic", "followup", "service", "围绕复诊时容易遗漏的问题做系列答疑", "记录下次随访想问的问题"),
        ("insurance", "claims", "acquire", "从家庭视角解释怎么整理材料及核对咨询入口", "核对材料清单和官方咨询入口"),
        ("insurance", "claims", "recruit", "从代理人视角讲岗位分工、交接和服务协作", "了解岗位职责与成长路径"),
    ]
    return Planning(
        ips=[IPType(id=k, name=n, identity=i, positioning=p) for k, n, i, p in ips],
        contents=[Content(id=k, name=n, audience=a, topic=t, format=f, description=d, series=s)
                  for k, n, a, t, f, d, s in contents],
        goals=[Goal(id=k, name=n, category=c, description=d) for k, n, c, d in goals],
        paths=[Path(id=f"{i}-{c}-{g}", ip_id=i, content_id=c, goal_id=g, approach=a, next_step=s)
               for i, c, g, a, s in paths],
    )
