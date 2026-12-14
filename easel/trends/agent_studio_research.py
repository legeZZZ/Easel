"""Dual-track live web research, 8-vertical domain guardrails, and Lingxi topic seed loader for Agent Studio V3.

Strictly uses Python 3.12 stdlib only (zero new third-party dependencies) and never holds SQLite locks during I/O.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
import json
import logging
import os
from pathlib import Path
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
ENV_LABEL_CLEAN_RE = re.compile(r"(?:\u5185\u7f51|\u5916\u7f51|intranet|dmz)", re.IGNORECASE)
HTML_TAG_RE = re.compile(r"<[^>]+>")

# 5 Permanent 1-sentence persona reference examples shown above the account positioning input
PERSONA_REFERENCE_EXAMPLES: list[dict[str, str]] = [
    {
        "tag": "少儿险解读",
        "text": "专注0-12岁儿童医疗险与门急诊险挑选对比，帮新手爸妈看懂条款少花冤枉钱",
    },
    {
        "tag": "家庭百万医疗",
        "text": "拆解百万医疗险保证续保、免赔额与院外特药责任，帮三口之家把保障预算花在刀刃上",
    },
    {
        "tag": "带病体/父母医疗",
        "text": "专聊体检结节、三高与50-70岁父母防癌及医疗险怎么选，讲透健康告知与核保条件",
    },
    {
        "tag": "就医与理赔实操",
        "text": "一线服务家庭客户，用大白话整理医保共济、异地就医备案与医疗险理赔材料清单",
    },
    {
        "tag": "家常食养健康",
        "text": "二胎宝妈，常记录一家四口不折腾的家常熟食周计划与换季日常健康习惯",
    },
]

# 8 Vertical Domain Calibration & Anti-Hallucination Cards + High-Engagement Seed Topics
DOMAIN_TRACK_CARDS: list[dict] = [
    {
        "id": "child_medical_insurance",
        "label": "少儿医疗险与儿童就医保障",
        "is_insurance": True,
        "keywords": ("儿童", "少儿", "宝宝", "孩子", "新生儿", "婴幼儿", "小学生", "儿科", "学平险", "未成年", "门诊险", "宝妈"),
        "must_also_match_insurance_unless_explicit": ("儿童医疗", "少儿医疗", "少儿险", "少儿保", "宝宝保", "学平险", "门诊险", "儿童保"),
        "search_hint": "少儿医疗险 学平险 门诊住院 报销条款 免赔额",
        "guardrails": [
            "分清4层少儿医疗保障分工：①少儿居民医保（基础保底，无健康告知）；②学平险（百元级，侧重校园意外门急诊与小额住院）；③0免赔小额门急诊/住院医疗险（填补感冒发烧肺炎自费小额缺口，注意单次免赔与赔付比例）；④保证续保长期百万医疗险/少儿中高端特需医疗险（应对大额住院、院外外购药及公立特需部/国际部免排队）。",
            "少儿医疗险挑选4把核心标尺：①续保稳定性（优先保证续保20年长期医疗，防停售或理赔后无法续保）；②免赔额算法（0免赔/阶梯免赔/家庭共享1万免赔 vs 固定1万免赔）；③外购药与院外特药清单是否写进主险或保证续保责任；④就诊医院范围（二级及以上公立普通部 vs 含特需部/国际部直付）。",
            "儿童常见健康告知与理赔边界：早产/低出生体重、新生儿病理性黄疸、卵圆孔未闭、热性惊厥、腺样体肥大、近期支气管肺炎住院史需逐项核对智能核保条件；疾病住院通常有30-90天等待期，意外摔伤/骨折医疗通常无等待期；涉及校园第三方侵权受伤时，可讲清意外医疗/学平险报销与责任方赔偿遵循医疗费用补偿原则（不重复获利，具体以条款为准）。",
        ],
        "seed_ideas": [
            {"title": "少儿医保+学平险都有了，为什么住院还差一份长期少儿医疗险？", "why_fit": "帮家长一眼看懂医保、学平险与商业医疗险各自管哪段花费"},
            {"title": "孩子换季总跑儿科门诊，少儿门诊险真能省钱吗？算清保费和免赔额再买", "why_fit": "高频门诊账单精算，新手爸妈极易收藏对账"},
            {"title": "给宝宝挑长期百万医疗险别只看便宜，保证续保和外购药这4条漏看最吃亏", "why_fit": "直击选购核心条款标尺，体现专业解读功底"},
            {"title": "儿科排队3小时太崩溃？带特需部的少儿中高端医疗险到底值不值得配", "why_fit": "切中流感季儿科排队痛点，客观对比普通部与特需版预算"},
            {"title": "早产、黄疸或卵圆孔未闭的宝宝，挑少儿医疗险健康告知重点看哪几项？", "why_fit": "非标体宝宝家长刚需痛点，评论区极易提问互动"},
            {"title": "孩子在校运动意外磕碰骨折，学平险和少儿意外医疗险怎么报销不吃亏？", "why_fit": "校园意外高频场景，讲清急诊发票留存与报销顺序"},
            {"title": "孩子住院出院前，哪4张单据一定要当场核对留好？理赔少跑一趟清单", "why_fit": "高收藏办事工具卡，家长随手存手机备用"},
            {"title": "0免赔百万医疗险和1万免赔版保费差多少？哪类孩子更适合上0免赔", "why_fit": "热门0免赔医疗险测评切口，帮家长按预算做减法"},
        ],
        "track_hot_topics": [
            {
                "title": "小红书「少儿医疗险」近7日互动超2.5万：0免赔医疗险与门诊险到底怎么搭不踩坑？",
                "anchor": "家长集中纠结小额门诊险保费贵、百万医疗1万免赔够不着，急需清晰搭配账单",
                "account_bridge": "直接用一张花费分段图对比「少儿医保 + 百元意外/学平险 + 0免赔或长期百万医疗」三套预算方案，帮家长按孩子体质对号入座。",
            },
            {
                "title": "家长热议「儿科排长队与特需门诊报销」：儿童中高端医疗险一年多花多少钱才值？",
                "anchor": "换季儿科就诊高峰下，公立特需部免排队直付成为高关注对比点",
                "account_bridge": "算清普通百万医疗险与含公立特需部少儿中高端医疗险的保费差价、免赔条件与适用年龄段，给出不盲目跟风的选购标准。",
            },
            {
                "title": "少儿医疗险理赔求问高赞帖热议：孩子出院结算漏拿哪份材料最容易卡壳补件？",
                "anchor": "灵犀话题榜显示少儿理赔求问帖互动超6000评，病历与费用清单核对是最高频痛点",
                "account_bridge": "整理孩子门急诊与住院出院前必核的4样原件清单（发票、费用明细、出院小结、外购药处方凭证），做成家长必存核对卡。",
            },
        ],
    },
    {
        "id": "substandard_senior_medical",
        "label": "带病体核保与父母中老年医疗保障",
        "is_insurance": True,
        "keywords": ("结节", "三高", "高血压", "糖尿病", "慢病", "带病", "非标体", "核保", "健康告知", "父母", "老人", "老年", "防癌", "惠民保", "爸妈", "高龄"),
        "must_also_match_insurance_unless_explicit": ("防癌", "惠民保", "核保", "健康告知", "父母", "爸妈", "老人", "结节", "三高", "慢病", "带病"),
        "search_hint": "结节三高 带病体 父母防癌医疗险 惠民保 健康告知 核保规则",
        "guardrails": [
            "中老年与非标体医疗险3层递进选法：①身体达标或轻度异常可走智能核保（标体或除外承保）的，优先保证续保长期百万医疗险；②因三高、冠心病或年龄超限买不了普通百万医疗的，退选终身/长期防癌医疗险（专保原位癌与恶性肿瘤住院及特药）或慢病版百万医疗；③高龄（70岁+）或严重既往症兜底必配当地政府指导惠民保。",
            "健康告知核心铁律：遵循内地保险法“有限告知（有问必答、不问不答）”，核对近1-2年体检异常、2年内住院/手术史与长期服药史；优先用线上智能核保测试结论（不留人工拒保记录）；乳腺/甲状腺结节重点看TI-RADS/BI-RADS分级（1-2级通常标体机会大，3级常除外承保，4级及以上多延期/拒保，具体以产品核保规则为准）。",
            "父母意外险配套提醒：50-75岁老人摔倒骨折高发，除防癌/惠民保外，搭配意外险重点看「意外医疗0免赔、不限社保目录（含进口骨科自费钢板钉子）」及意外骨折津贴，不买返还型高溢价意外险。",
        ],
        "seed_ideas": [
            {"title": "体检出甲状腺/乳腺结节还能买百万医疗险吗？先看报告上这1个分级数字", "why_fit": "年轻人和宝妈体检最高频疑问，看分级对号入座极易收藏"},
            {"title": "给55-70岁有高血压的爸妈配医疗险，防癌医疗险和惠民保怎么选不花冤枉钱？", "why_fit": "独生子女给父母配保障头号难题，清晰阶梯对比"},
            {"title": "买医疗险做健康告知最忌讳哪2件事？记住「有问必答」防日后理赔扯皮", "why_fit": "直击拒赔焦虑核心，建立专业靠谱信任感"},
            {"title": "几十块的惠民保和几百块的百万医疗险差在哪？哪3类家人一定要留着惠民保", "why_fit": "每年惠民保参保季全民刚需对比题"},
            {"title": "老人摔倒骨折住院花几万，买父母意外险漏看「不限社保」这4个字亏大了", "why_fit": "骨科进口耗材自费痛点具体直观，子女转发率高"},
            {"title": "吃着降压药还能投保哪些医疗险？慢病版医疗险挑选看清这3个条件", "why_fit": "三高人群精准选题，解决“买不了”痛点"},
        ],
        "track_hot_topics": [
            {
                "title": "小红书「父母保障配置」单篇收藏超7.2万：50-70岁父母预算3000内怎么配齐医疗与意外？",
                "anchor": "子女怕被高价重疾险割韭菜，急需按父母年龄与三高情况分层的实在搭配表",
                "account_bridge": "按「身体健康 vs 有三高结节 vs 70岁以上高龄」三种情况列出医疗险/防癌险/惠民保+意外险的减法清单。",
            },
            {
                "title": "「保险公司拒赔怎么办」话题互动2.2万：90%医疗险理赔纠纷都栽在投保前健康告知这一步",
                "anchor": "大量读者分不清体检小毛病哪些要告知、哪些不用告知",
                "account_bridge": "用一张自查表讲清健康告知常问的「2年内住院、1年内体检异常、慢性病史」3条红线与智能核保正确用法。",
            },
        ],
    },
    {
        "id": "million_medical_family",
        "label": "百万医疗险测评与家庭医疗保障规划",
        "is_insurance": True,
        "keywords": ("百万医疗", "长期医疗", "续保", "免赔额", "外购药", "特药", "DRG", "全家保", "三口之家", "家庭保障"),
        "must_also_match_insurance_unless_explicit": ("百万医疗", "保证续保", "院外特药", "外购药", "DRG", "全家保"),
        "search_hint": "百万医疗险 保证续保20年 院外外购药 DRG 免赔额 挑选标准",
        "guardrails": [
            "百万医疗险4大生死条款：①保证续保写进合同（如保证续保20年，期间停售、理赔过或健康变差均不影响续保）；②院外外购药械责任（DRG/DIP住院控费背景下，不仅看抗癌特药清单，还要看普通住院院外外购药械是否可报、有无清单限制）；③免赔额（1万年度免赔 vs 0免赔/无理赔递减/家庭共享免赔额）；④增值服务实用性（住院垫付/直付、重疾绿通）。",
            "医保与商业医疗险关系：国家基本医保是所有商业医疗险的基石——有医保身份投保但就诊未先用医保结算，商业医疗险赔付比例通常会从100%打折至60%左右，务必先刷医保再报商保。",
            "尺度1客观测评原则：默认用条款维度（续保期、免赔额、外购药范围、医院等级、家庭单折扣）教读者看懂好坏标准；仅当用户明确点名某具体产品求拆解时，客观列出其公开责任与限制条件，绝不承诺包赔。",
        ],
        "seed_ideas": [
            {"title": "同样一年几百块，真·保证续保20年和1年期百万医疗险差在哪行字？", "why_fit": "一眼教读者翻合同看续保条款，收藏率极高"},
            {"title": "医院推行DRG结算后，挑百万医疗险为什么一定要盯紧「院外外购药」这一条？", "why_fit": "紧扣当下住院自费买药痛点，专业度拉满"},
            {"title": "一家三口一起买百万医疗险，「家庭共享1万免赔额」到底能省多少钱？", "why_fit": "三口之家配置实用算账题，通俗好懂"},
            {"title": "抽屉里好几年前买的旧百万医疗险，要不要换成新版？先对这3条再决定", "why_fit": "老保单检视刚需，提醒切勿盲目退旧买新导致重新过等待期"},
            {"title": "0免赔百万医疗险火遍全网，它是真香还是续保暗藏涨价坑？客观拆解", "why_fit": "直面热门品类优缺点，不吹不黑更容易涨粉"},
            {"title": "有医保身份却没刷医保卡直接自费住院，百万医疗险为什么只赔60%？", "why_fit": "真实理赔高频踩坑点，异地未备案就诊必看提醒"},
        ],
        "track_hot_topics": [
            {
                "title": "小红书「医疗资源与医疗自由」互动6.2万：大病住院自费药怎么靠长期医疗险兜底？",
                "anchor": "院外购药与进口自费耗材成为家庭医疗支出最大焦虑源",
                "account_bridge": "拆解普通家庭如何用「基本医保 + 含外购药械责任的长期百万医疗险」覆盖住院内外的自费大头。",
            },
            {
                "title": "「百万医疗险对比表」搜索高热：挑长期医疗险先看哪4项硬指标不被宣传词绕晕？",
                "anchor": "读者面对几十款医疗险名词眼花缭乱，最需要一页可照着打勾的对比标尺",
                "account_bridge": "把续保写进合同年限、院外普通外购药、家庭共享免赔、住院垫付4项硬指标做成一页对照打勾卡。",
            },
        ],
    },
    {
        "id": "high_end_medical",
        "label": "中高端医疗险与特需/国际部直付",
        "is_insurance": True,
        "keywords": ("高端医疗", "中高端", "特需", "国际部", "私立", "直付", "颐享", "VIP门诊"),
        "must_also_match_insurance_unless_explicit": ("高端医疗", "中高端", "特需", "直付"),
        "search_hint": "中高端医疗险 公立医院特需部 国际部 直付 挑选对比",
        "guardrails": [
            "中高端医疗险核心差异：突破普通百万医疗险「仅限二级及以上公立医院普通部」限制，扩展至公立医院特需部、国际部、干部保健科及指定私立医院；就医无需抢普通号排长队、可住单人间，院外药限制大幅放宽。",
            "选购3大看点：①仅保住院+特殊门诊的「中端医疗险」（千元至两三千元级，性价比高） vs 含日常门急诊直付的「高端医疗险」（万元级）；②昂贵医院清单与直付网络覆盖；③免赔额选项与既往症核保尺度。",
        ],
        "seed_ideas": [
            {"title": "一年两千多就能去公立医院特需部住院？「中端医疗险」和普通百万医疗差在哪", "why_fit": "打破“特需医疗都要好几万”的认知反差，中产家庭极关注"},
            {"title": "带娃或陪父母看病不想排队抢号，含特需部的医疗险怎么挑性价比最高？", "why_fit": "从真实就医体验切入，讲透仅住院特需 vs 含门诊特需的预算差"},
            {"title": "医疗险里的「直付」和「垫付」差一个字体验差多远？买前看清医院清单", "why_fit": "清晰拆解就医结算方式，实用不枯燥"},
            {"title": "外资私立医院能报吗？挑中高端医疗险最容易踩的「昂贵医院除外」坑", "why_fit": "精准避坑干货，吸引高意向读者收藏"},
        ],
        "track_hot_topics": [
            {
                "title": "「医疗资源与医疗自由」6.2万互动热议：普通中产配中端特需医疗险是不是智商税？",
                "anchor": "千元级特需住院医疗险走红，读者最关心相比普通百万医疗到底多了哪些就医选择权",
                "account_bridge": "客观对比普通百万医疗与中端特需医疗在床位环境、专家号源、院外进口药审批与年保费上的真实账单。",
            },
        ],
    },
    {
        "id": "critical_illness_accident",
        "label": "重疾险与意外险家庭配置避坑",
        "is_insurance": True,
        "keywords": ("重疾", "大病", "意外险", "伤残", "猝死", "顶梁柱", "收入补偿", "保额"),
        "must_also_match_insurance_unless_explicit": ("重疾", "意外险", "保额", "给付"),
        "search_hint": "重疾险 医疗险区别 意外险伤残 挑选标准 理赔条件",
        "guardrails": [
            "医疗险与重疾险本质分工：医疗险是「报销型」（拿医院发票实报实销治病钱），重疾险是「给付型」（达到合同约定疾病状态直接赔一笔30-50万现金，顶替生病2-3年无法工作的收入损失、房贷与康复营养费），两者互补不冲突。",
            "重疾险买保额重于买期限：预算有限时优先做足保额（30-50万）、不盲目选返还型挤占保额；重点看高发轻中症定义与等待期条款。意外险重点看「意外伤残按等级比例赔付 + 意外医疗0免赔不限社保」，注意中暑、高原反应、疾病猝死通常不属于传统意外责任（猝死需看是否单列突发急性病身故责任）。",
        ],
        "seed_ideas": [
            {"title": "有了百万医疗险报销医药费，为什么生场大病家里还是缺一笔重疾险的钱？", "why_fit": "用误工费+康复费账单讲透医疗险与重疾险的根本区别"},
            {"title": "年入10-30万的家庭顶梁柱配重疾险，怎么花小钱把保额做足50万不踩返还坑？", "why_fit": "工薪家庭刚需预算规划，减法思路最讨喜"},
            {"title": "买意外险别只盯着身故保额！漏看「意外伤残」和「不限社保」关键时刻少赔大半", "why_fit": "百元意外险高频踩坑点，一页对比表秒懂"},
            {"title": "重疾险不是确诊就赔？用大白话看懂28种高发重疾里的3类真实理赔条件", "why_fit": "回应「重疾险拒赔」热搜误解，客观专业涨信任"},
        ],
        "track_hot_topics": [
            {
                "title": "灵犀榜「重疾险拒赔」3643互动 &「意外险推荐」2.0万互动：哪些情况意外险和重疾险其实不赔？",
                "anchor": "读者对“确诊即赔”和“凡是突发都算意外”误解极深",
                "account_bridge": "把最容易误会的3类边界（中暑/个案猝死与意外险、重疾状态达标条件、等待期查出异常）讲成大白话避坑卡。",
            },
        ],
    },
    {
        "id": "medicare_claim_errands",
        "label": "医保家庭共济、异地就医备案与理赔实操",
        "is_insurance": True,
        "keywords": ("医保", "共济", "异地就医", "备案", "理赔", "报销", "单据", "出院", "长护险", "门诊统筹", "社保卡"),
        "must_also_match_insurance_unless_explicit": ("医保", "共济", "异地", "备案", "理赔", "报销", "长护险"),
        "search_hint": "职工医保家庭共济 异地就医备案 商业医疗险理赔材料 清单",
        "guardrails": [
            "医保家庭共济铁律（严禁写错！）：职工医保个人账户家庭共济 = 把本人医保卡个人账户里的余额授权给已参保的父母/配偶/子女支付看病买药的个人自付费用（或代缴居民医保费），【绝不是共用医保报销额度，也不会把家人的报销比例变成职工医保比例】！就诊时必须刷看病那位家人自己的医保码/社保卡！",
            "异地就医备案要点：跨省/跨统筹区住院前先在「国家医保服务平台」App或当地医保小程序办备案（急诊抢救可按规定视同备案或出院前补办）；区分「异地长期居住人员」与「临时外出就医人员」（临时外出报销比例通常比参保地低10%-20%左右，各地规定不同，以参保地官方口径为准）。",
            "商业医疗险出院必留4大件：①加盖财政/医疗收费章的正式发票（或电子票据原件）；②医疗费用汇总明细清单；③出院记录/出院小结（门诊看病留门急诊病历）；④相关病理/影像检查报告（如有院外购药需留医院处方及药店发票）。",
        ],
        "seed_ideas": [
            {"title": "绑了医保家庭共济，带爸妈看病到底刷谁的医保卡？90%的人第一步就刷错了", "why_fit": "医保共济最高频实操误区，收藏转发极高"},
            {"title": "带父母去外地大城市住院，出发前手机漏办「异地备案」会少报销多少？", "why_fit": "灵犀榜2.6万收藏爆款母题，3步手机操作卡读者抢着存"},
            {"title": "住院出院当天别急着走！这4张纸当场在病案窗口核对齐，报销理赔少跑两趟", "why_fit": "陪护家属刚需清单，实用工具属性极强"},
            {"title": "医保报完还能再用商业医疗险报一次吗？一张图理清先刷医保再申请理赔的顺序", "why_fit": "外行读者最常问的基础报销流程，清晰易懂"},
            {"title": "老人出院后失能需要请人照护，医保长护险和商业护理险是一回事吗？", "why_fit": "养老照护新兴痛点，厘清地方试点服务与商保给付两套规则"},
        ],
        "track_hot_topics": [
            {
                "title": "小红书热门收藏榜前十占6篇：「异地就医医保备案」与「城乡居民医保3.4万互动」办事指南",
                "anchor": "陪家人跨城看病与年底居民医保缴费期，读者最需要手机就能照着办的步骤卡",
                "account_bridge": "做成3步办事核对卡：出门前哪查备案 → 医院收费处确认异地联网直接结算 → 出院留齐票据明细接续商业险报销。",
            },
        ],
    },
    {
        "id": "maternal_women_health",
        "label": "孕产育儿保障与女性健康规划",
        "is_insurance": True,
        "keywords": ("孕", "产检", "生育", "新生儿", "好孕", "月子", "女性医疗", "乳腺", "HPV"),
        "must_also_match_insurance_unless_explicit": ("孕中险", "生育险", "新生儿医保", "好孕", "母婴保"),
        "search_hint": "生育医保报销 新生儿落地医保 孕中险 投保条件",
        "guardrails": [
            "准妈妈与新生儿保障时间轴：①孕早期（通常孕28周前且产检无重大异常）可了解孕中险（覆盖特定妊娠并发症住院及新生儿先天疾病/一出生黄疸肺炎住院）；②产前确认生育医保定点与生育津贴申领条件；③宝宝出生后90天黄金期内尽快办理「新生儿落地居民医保」（可追溯报销出生之日起合规住院医疗费，各地细则以当地医保局为准），满28天健康达标再配齐少儿商业长期医疗险。",
        ],
        "seed_ideas": [
            {"title": "宝宝出生后90天内一定要办完这1件事！新生儿落地医保和商业少儿险衔接时间表", "why_fit": "准爸妈必存时间轴，错过90天追溯期真金白银吃亏"},
            {"title": "怀孕后还能买医疗险吗？普通百万医疗险和「孕中险」保的根本不是一回事", "why_fit": "准妈妈高频盲区：普通医疗险通常免责生育与妊娠并发症"},
            {"title": "产检和生娃怎么用好生育险？建档前先核对这3项，津贴和报销不漏领", "why_fit": "职场准妈妈高收藏办事清单"},
        ],
        "track_hot_topics": [
            {
                "title": "准爸妈热议「新生儿一出生住进保温箱怎么报销」：落地医保与母婴医疗险衔接攻略",
                "anchor": "新生儿黄疸、早产住院动辄上万，产前产后怎么办手续最省钱",
                "account_bridge": "按「孕28周前 → 出生90天内办落地医保追溯报销 → 满月后配长期少儿医疗」画清三步省心路线。",
            },
        ],
    },
    {
        "id": "seasonal_diet_lifestyle",
        "label": "家常食养、身体小信号与日常健康生活",
        "is_insurance": False,
        "keywords": ("食养", "做饭", "带饭", "便当", "汤", "家常", "饮食", "控糖", "抗炎", "减脂", "睡眠", "作息", "养生", "运动", "拉伸", "手脚冰凉", "胀气"),
        "must_also_match_insurance_unless_explicit": (),
        "search_hint": "家常食养 营养搭配 生活作息调理 实用做法",
        "guardrails": [
            "大健康纯图文高留存铁律（经15账号实测验证）：无边框45°餐桌全画幅中式家常熟食特写 + 省心周计划/集中采购克重清单，收藏与转粉率远高于生食材抠图海报和纯文字备忘录。",
            "严守非医疗生活定位：专注日常三餐搭配、厨房技巧与作息微调，绝不点名任何医院、科室、主任医师或开处方词（防无医疗资质账号搜索0收录），也绝不生硬拐去推销商业保险。",
        ],
        "seed_ideas": [
            {"title": "天冷下班不想切菜折腾？这5道15分钟热乎家常砂锅菜连吃一周不重样", "why_fit": "烟火气熟食周清单，打工人和宝妈极高收藏率"},
            {"title": "早起10分钟搞定5天打工人热乎带饭便当，周末一次买齐食材省心省钱", "why_fit": "带采购清单的实操食谱，主页转粉率高"},
            {"title": "冷冻肉直接泡水化冻又腥又柴？厨房2招15分钟快速解冻，肉嫩不流血水", "why_fit": "家家户户天天碰到的反常识厨房细节，评论区极易互动"},
            {"title": "吃完饭总觉得肚子胀气不舒服？日常三餐这4样少碰、换这4样温热家常菜试试", "why_fit": "具体身体小感受+家常替换表，看完马上用得上"},
            {"title": "冬天手脚冰凉别只会多喝热水，3道菜市场随手买齐的暖身家常汤煲", "why_fit": "应季高频痛点，45°热汤特写点击率稳"},
            {"title": "明明睡够8小时白天还是哈欠连天？改掉睡前这3个假休息习惯精神头好太多", "why_fit": "上班族高共鸣作息自查题，评论区易对号入座"},
        ],
        "track_hot_topics": [
            {
                "title": "入冬降温热议「打工人快手暖身晚餐」：不点重油外卖，15分钟一锅端家常热菜清单",
                "anchor": "寒潮降温下热乎熟食与砂锅煲搜索收藏暴涨",
                "account_bridge": "结合日常家常食养人设，按「荤素一锅出 + 采购简单 + 15分钟上桌」整理3~5道热乎晚餐搭配。",
            },
            {
                "title": "办公室久坐族热议「午饭后犯困胀气怎么调三餐」：主食和蔬菜顺序换一下差别有多大",
                "anchor": "普通上班族更容易接受不挨饿、不吃冷草的中式热食顺序调整",
                "account_bridge": "用左右餐盘对比展示「先吃一碗温热绿叶菜与去皮鸡腿鱼虾、最后吃半碗杂粮饭」的饱腹不犯困搭法。",
            },
        ],
    },
]

INSURANCE_POSITIONING_RE = re.compile(
    r"(?:医疗险|重疾|意外险|少儿险|儿童险|防癌|惠民保|百万医疗|中高端医疗|特需|学平险|孕中险|长护险|护理险|医保|共济|理赔|报销|核保|健康告知|投保|续保|免赔|保单|健康险|养老险|商业险|保障规划|保障避坑|保险)"
)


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


def is_insurance_positioning(positioning: str) -> bool:
    return bool(INSURANCE_POSITIONING_RE.search(positioning or ""))


def match_domain_card(positioning: str, topic_hint: str = "") -> dict:
    """Match the most specific vertical domain guardrail card based on account positioning first."""
    pos = (positioning or "").strip()
    ins_account = is_insurance_positioning(pos)

    best_card = None
    best_score = -1

    for card in DOMAIN_TRACK_CARDS:
        if ins_account and not card["is_insurance"]:
            continue
        if not ins_account and card["is_insurance"]:
            # Pure lifestyle/health account stays on lifestyle card unless positioning itself is empty & topic_hint is explicitly insurance
            if pos:
                continue
        score = 0
        for kw in card["keywords"]:
            if kw in pos:
                score += 4
            elif topic_hint and kw in topic_hint:
                score += 1
        for strong_kw in card.get("must_also_match_insurance_unless_explicit", ()):
            if strong_kw in pos:
                score += 6
        if score > best_score:
            best_score = score
            best_card = card

    if best_card is not None and best_score > 0:
        return best_card
    if ins_account:
        return next(c for c in DOMAIN_TRACK_CARDS if c["id"] == "million_medical_family")
    return next(c for c in DOMAIN_TRACK_CARDS if c["id"] == "seasonal_diet_lifestyle")


_LINGXI_CACHE_LOCK = threading.Lock()
_LINGXI_CACHED_ITEMS: list[dict] | None = None


def load_lingxi_seed_topics() -> list[dict]:
    """Fail-soft loader for optional Lingxi report JSON files on production disk (returns [] in local/CI)."""
    global _LINGXI_CACHED_ITEMS
    with _LINGXI_CACHE_LOCK:
        if _LINGXI_CACHED_ITEMS is not None:
            return list(_LINGXI_CACHED_ITEMS)

        lingxi_dir = Path(__file__).resolve().parent / "lingxi_data"
        extracted: list[dict] = []
        try:
            ideas_path = lingxi_dir / "ideas.json"
            if ideas_path.is_file():
                data = json.loads(ideas_path.read_text(encoding="utf-8"))
                for plan in (data.get("plans") or [])[:8]:
                    if not isinstance(plan, dict):
                        continue
                    title = clean_env_labels(str(plan.get("title") or "").strip())
                    action = clean_env_labels(str(plan.get("action") or "").strip())
                    stage = clean_env_labels(str(plan.get("stage") or "灵犀高互动选题").strip())
                    if title:
                        extracted.append({
                            "title": title,
                            "anchor": action[:80] or "小红书近期高收藏实证保险办事母题",
                            "category": stage,
                        })
            topics_path = lingxi_dir / "topics.json"
            if topics_path.is_file():
                tdata = json.loads(topics_path.read_text(encoding="utf-8"))
                for note in (tdata.get("notes") or [])[:12]:
                    if not isinstance(note, dict):
                        continue
                    ntitle = clean_env_labels(html.unescape(HTML_TAG_RE.sub("", str(note.get("title") or ""))).strip())
                    cat = clean_env_labels(str(note.get("category") or note.get("topic") or "近期热议").strip())
                    if len(ntitle) >= 6:
                        extracted.append({
                            "title": ntitle[:48],
                            "anchor": f"小红书「{cat}」近期高互动读者关切问题",
                            "category": cat,
                        })
        except (OSError, ValueError, TypeError):
            extracted = []

        _LINGXI_CACHED_ITEMS = extracted
        return list(extracted)


# Bounded TTL Cache for live Zhipu web_search queries (avoids duplicate network calls across Step 1 -> Step 2)
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: OrderedDict[str, tuple[float, list[dict]]] = OrderedDict()
_SEARCH_CACHE_TTL = 900.0  # 15 minutes
_SEARCH_CACHE_MAX = 256


def web_search_enabled() -> bool:
    flag = os.getenv("HOTSPOT_WEB_SEARCH_ENABLED", "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    return bool(os.getenv("ZHIPU_API_KEY", "").strip())


def zhipu_web_search(query: str, *, count: int = 4, timeout: float = 3.8) -> list[dict]:
    """Execute real-time Zhipu web_search outside SQLite locks; 100% fail-soft returning [] on any network issue."""
    if not web_search_enabled():
        return []
    clean_q = re.sub(r"[\r\n\t]+", " ", (query or "").strip())
    clean_q = re.sub(r"\s+", " ", clean_q)[:70].strip()
    if len(clean_q) < 2:
        return []

    cache_key = hashlib.sha1(f"{clean_q}|{count}".encode("utf-8")).hexdigest()[:20]
    now = time.time()
    with _SEARCH_CACHE_LOCK:
        hit = _SEARCH_CACHE.get(cache_key)
        if hit and (now - hit[0]) < _SEARCH_CACHE_TTL:
            _SEARCH_CACHE.move_to_end(cache_key)
            return list(hit[1])

    api_key = os.getenv("ZHIPU_API_KEY", "").strip()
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
    t0 = time.time()
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=_build_ssl_context()))
    try:
        with opener.open(req, timeout=timeout) as resp:
            returned = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (HTTPError, URLError, OSError, ValueError) as err:
        LOGGER.warning("Zhipu web_search degraded gracefully (%s)", type(err).__name__)
        _emit_llm_telemetry({
            "purpose": "agent_studio_web_search",
            "provider": "zhipu",
            "model": "web_search_std",
            "status": "error",
            "latency_ms": int((time.time() - t0) * 1000),
            "error": type(err).__name__,
        })
        return []

    raw_items = returned.get("search_result") if isinstance(returned, dict) else None
    if not isinstance(raw_items, list):
        return []

    results: list[dict] = []
    for item in raw_items[:count]:
        if not isinstance(item, dict):
            continue
        title = clean_env_labels(re.sub(r"\s+", " ", str(item.get("title") or "")).strip())[:90]
        media = clean_env_labels(re.sub(r"\s+", " ", str(item.get("media") or "")).strip())[:28]
        content = clean_env_labels(re.sub(r"\s+", " ", str(item.get("content") or "")).strip())[:360]
        safe_url = sanitize_external_url(str(item.get("link") or ""))
        pub_date = clean_env_labels(str(item.get("publish_date") or "").strip())[:20]
        if not title and not content:
            continue
        results.append({
            "title": title or "相关报道",
            "media": media or "公开报道",
            "content": content,
            "url": safe_url,
            "publish_date": pub_date,
        })

    _emit_llm_telemetry({
        "purpose": "agent_studio_web_search",
        "provider": "zhipu",
        "model": "web_search_std",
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
    """Run ~1s concurrent dual-track research: Track 1 (event facts) + Track 2 (account domain rules) + Guardrail Card."""
    subject_raw = (target_topic.strip() if source_kind == "imitate" and target_topic.strip() else topic_text).strip()
    subject_line = re.split(r"[\r\n]+", subject_raw)[0][:68].strip()
    card = match_domain_card(positioning, f"{subject_line} {db_news_summary[:120]}")

    event_hits: list[dict] = []
    domain_hits: list[dict] = []

    if web_search_enabled() and subject_line:
        q_event = subject_line[:65]
        # Build targeted Track-2 query bridging topic keywords with the account's professional domain
        short_subj = re.split(r"[，。！？!?：:；;]", subject_line)[0][:26].strip()
        q_domain = f"{short_subj} {card['search_hint']}"[:68].strip()

        if source_kind == "imitate" and not target_topic.strip():
            # Only Track-2 domain search needed when migrating reference structure without a news event
            domain_hits = zhipu_web_search(f"{positioning[:28]} {card['search_hint']}", count=3)
        elif q_event == q_domain:
            event_hits = zhipu_web_search(q_event, count=4)
        else:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_ev = pool.submit(zhipu_web_search, q_event, count=3)
                fut_dm = pool.submit(zhipu_web_search, q_domain, count=2)
                event_hits = fut_ev.result()
                domain_hits = fut_dm.result()

    summary_points: list[str] = []
    clean_db_sum = clean_env_labels(re.sub(r"\s+", " ", (db_news_summary or "").strip()))
    if clean_db_sum:
        summary_points.append(f"热榜原文脉络：{clean_db_sum[:260]}")
    elif db_anchor:
        summary_points.append(f"话题核心痛点：{clean_env_labels(db_anchor)[:140]}")

    for h in event_hits[:3]:
        if h["content"]:
            prefix = f"【{h['media']}】" if h["media"] else ""
            snippet = h["content"][:220]
            if not any(snippet[:28] in existing for existing in summary_points):
                summary_points.append(f"{prefix}{snippet}")

    for h in domain_hits[:2]:
        if h["content"]:
            prefix = f"【规则检索·{h['media']}】" if h["media"] else "【规则检索】"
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
        "web_searched": bool(event_hits or domain_hits),
        "event_facts": summary_points[:4],
        "domain_guardrails": list(card["guardrails"]),
        "sources": sources,
    }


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
                    self._data.popitem(last=False)
            return val
        finally:
            with self._lock:
                ev = self._inflight.pop(key, None)
                if ev is not None:
                    ev.set()
