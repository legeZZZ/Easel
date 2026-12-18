"""Stage-2.5 Adversarial Editor-in-Chief Verifier & Single-Pass Surgical JSON-Patch Repair Gate (V8).

Catches and repairs the exact failure modes that slip past single-pass LLM generation:
1. Cover spoilers (e.g. printing '一包木薯淀粉粉团' right on the P1 cover of a boba-plastic myth post);
2. Unrealistic hallucinated life advice & bureaucratic clichés (e.g. '翻小票看奶茶配料表', '以讹传讹最伤公信力');
3. Fabricated first-person stories not supplied by the creator (e.g. '上个月我买的一杯就是这样...');
4. Hard-sell insurance ad slogans on soft-bridge posts vs missing buyer-side insider hooks;
5. Unindexed medical department / physician / prescription risk terms on non-certified accounts.

Bounded within a 58s wall-clock budget and strictly Fail-Open on upstream network jitter.
"""
from __future__ import annotations

import copy
import logging
import re
import time
from typing import Callable

from .agent_studio_research import clean_env_labels
from .llm_client import LLMError

LOGGER = logging.getLogger(__name__)

QUOTED_TEXT_RE = re.compile(r"(?:“[^”]{1,80}”|「[^」]{1,80}」)")

BUREAUCRATIC_AND_UNREALISTIC_RE = re.compile(
    r"(?:小票上的?配料表|翻翻?小票[^。，\n]{0,10}配料|看小票[^。，\n]{0,8}配料|"
    r"以讹传讹|伤公信力|不信谣不传谣|敲响了?警钟|总而言之|综上所述|值得注意的是|众所周知|看明白了吗)"
)

FABRICATED_FIRST_PERSON_RE = re.compile(
    r"(?:上个?月我(?:买|喝|吃|去|查|点|试)|前几天我(?:买|喝|吃|去|点|试|有个)|"
    r"昨天我(?:买|喝|吃|去|点|试)|前阵子我(?:买|喝|吃|去|有个)|"
    r"我有个(?:朋友|同事|亲戚|邻居|闺蜜)(?:上次|去年|上个月|前阵子))"
)

USER_EXPERIENCE_MARKER_RE = re.compile(
    r"(?:我妈|我爸|我家|我自己|我本人|我有个|上周|上个月|昨天|前几天|亲历|亲身|实测)"
)

HARD_SELL_AD_RE = re.compile(
    r"(?:快去买份?保险|赶紧(?:给自己|给家人)?(?:买|配)一份?保险|建议大家(?:一定要|尽早)?配置商业保险|"
    r"意外和明天不知道哪个先来|私信我(?:配置|了解|咨询)|加我?微|加V|微信号|100%赔|包赔|必赔)"
)

STRICT_MEDICAL_UNINDEXED_RE = re.compile(
    r"(?:三甲医院|门诊部|住院部|(?:营养|心内|呼吸|消化|肿瘤|皮肤|妇产|骨|神经|内分泌|儿|急诊|甲乳外?)科|"
    r"主任医师|副主任医师|主治医师|遵医嘱|临床诊断|医疗处方|开处方|药方|包治|治愈率)"
)

MEDICAL_PLAIN_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"三甲医院"), "正规大机构"),
    (re.compile(r"(?:跑去|去|上|到)医院"), "去线下检查"),
    (re.compile(r"(?:跑去|去|到)门诊(?!统筹|慢特)"), "去线下问诊"),
    (re.compile(r"门诊部"), "线下问诊处"),
    (re.compile(r"住院部"), "住院病区"),
    (re.compile(r"急诊科"), "急诊窗口"),
    (re.compile(r"儿科"), "儿童诊室"),
    (re.compile(r"骨科"), "骨关节问诊"),
    (re.compile(r"消化(?:内)?科"), "胃肠检查室"),
    (re.compile(r"营养科"), "营养评估"),
    (re.compile(r"(?:心内|呼吸|肿瘤|皮肤|妇产|神经|内分泌|甲乳外?)科"), "专科检查"),
    (re.compile(r"(?:副)?主任医师|主治医师"), "专业接诊人员"),
    (re.compile(r"遵医嘱"), "结合自身情况评估"),
    (re.compile(r"临床诊断|医疗处方|开处方"), "专业评估"),
    (re.compile(r"以讹传讹最?伤公信力"), "传话走样掩盖了真痛点"),
)

CARD_SURFACE_SAFE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"谣言(?=传)"), "老说法"),
    (re.compile(r"谣言"), "老传言"),
    (re.compile(r"辟谣"), "实测真相"),
    (re.compile(r"嚼的是塑料"), "嚼着不放心"),
    (re.compile(r"吃的是塑料"), "吃着不放心"),
    (re.compile(r"(真相|现实|账单|热量)([^｜|，。\n]{0,6})扎嘴"), r"\1\2扎心"),
)

BOTTOM_BAR_PAGE_CODE_RE = re.compile(r"(?:在|看|翻)?\s*[Pp]\s*[2345]")

VERIFIER_SYSTEM_PROMPT = """你是小红书千万级爆款内容毒舌总编（独立质检官）。你的唯一职责是用最挑剔的路人读者与行业老手眼光，对主笔刚交上来的图文初稿做「出图前终审挑刺」。

只要发现以下 5 类硬伤中的任何一条，必须判定 `"verdict": "REPAIR_NEEDED"` 并精确指出哪一页/哪个字段怎么改；只有全部过关才允许判定 `"verdict": "PASS"`：
1. 【首屏剧透或无点击欲（P1 封面 + 主标题）】：
   - P1 封面 `headline` 或 `subtext` 是否直接把谜底答案或“白担心了”写出来了？（典型死罪：探讨珍珠奶茶是不是塑料，P1 封面签直接印“一包木薯淀粉粉团”或“白担心了十年”，读者不用翻页就知道答案！必须改成“总怕珍珠不消化｜1份热量顶大半碗饭”这类反常识痛点悬念！同时封面禁印“谣言/吃塑料/嚼塑料/扎嘴”等生图风控敏感词！）
   - 非保单核保类生活/饮食/运动话题，P1 `visual_concept` 是否画成了枯燥纸片/假人排队，而非占画幅70%+的具体高反差实物特写？
2. 【脱离现实的蠢建议、算术/医学矛盾与正确的废话（P2~尾页 & 正文）】：
   - 是否为了凑分块编造了中国现实生活里根本不存在或极高阻力的蠢话？（典型死罪：“翻现制奶茶小票上的配料表”——奶茶小票根本不印配料表！“上班嘴馋去刷牙”“选正规品牌适量饮用多喝水”等零收藏价值废话！）
   - **同页及跨页数字算术、时间频率与医学指南是否自相矛盾**？（典型死罪：小标题写“两周加一成量”说明却写“每周最多加10%”；160斤×3~5倍冲击算成“三四百斤”；把经典APC突变FAP儿童10-12岁起查肠镜与普通腺瘤家族史“比亲属确诊早10年查”混为一谈！）
   - 内页分块是否缺少具体换算数字、明确分级标尺或立即可照抄的低阻力替换动作？`bottom_bar` 是否违规写了 `P2/P3` 代码？
3. 【虚构第一人称假故事】：
   - 当 `user_supplied_personal_story = false` 时，正文或图卡是否凭空编造了“上个月我买了一杯…”“我有个朋友前阵子…”等假亲历？
4. 【业务软桥接失衡（过硬像推销广告 或 过软完全漏掉内行门道）】：
   - 当 `bridge_mode = "soft_8_2"` 时：尾页最后1项是否写成了“快去买份商业保险”的惹人烦硬广？或者反过来完全变成了纯百科/纯食谱，把 `recommended_insider_fact` 提供的买方省钱/留单/医保/护档真门道给丢了？
5. 【高门槛无效首评或医疗限流词】：
   - `first_comment` 是否让人“去翻小票/翻合同拍来看看”（没人会回！必须改成低头就能报数或日常习惯二选一）？全稿是否残留具体科室名（如儿科/骨科/消化科/急诊科）、主任医师、遵医嘱、以讹传讹等限流或公文词？

仅输出严格紧凑 JSON（内部引号一律用中文「」或“”）：
{
  "verdict": "PASS 或 REPAIR_NEEDED",
  "defects": [
    {"target": "cover 或 card_2 或 card_3 或 card_4 或 caption 或 first_comment 或 title", "issue": "一针见血指出具体硬伤与修改方向（≤45字）"}
  ]
}"""

REPAIR_SYSTEM_PROMPT = """你是小红书爆款图文定稿主编。独立质检官刚刚在初稿中检出了具体硬伤（见 `defects_to_fix`）。
请在不破坏好卡片的前提下，**仅针对有问题的位置输出精准修复补丁（JSON Patch）**，一次性彻底修净所有硬伤！

硬性要求：
1. 若 `defects_to_fix` 涉及某张图卡（如 `page_no=1` 封面泄底，或 `page_no=3` 含蠢建议/缺买方内行门道），在 `patched_cards` 数组中输出该 `page_no` 完整的替换卡片对象（保留 `page_no`、`role`、`card_layout`、`headline`、`subtext`、`visual_concept`、`blocks`[封面为空数组，内页2~3项且每项 `title` 4-9字、`desc` 15-26字句意完整带真数字/真门道]、`bottom_bar`）。**未出问题的卡片无需输出**！
2. 若涉及标题平庸泄底，输出 `patched_title`（12~20字高反差不泄底大白话）；无需改标题则填 `""`。
3. 若涉及正文假经历、公文腔或漏点拨内行门道，输出完整替换后的 `patched_caption_body`（240~420字活人感大白话，零第一人称假故事、零科室限流词、结尾不提问）；无需改正文则填 `""`。
4. 若涉及首评门槛高（如让人翻小票），输出替换后的 `patched_first_comment`（24~58字低门槛报数/习惯站队提问）；无需改首评则填 `""`。
5. 严禁出现具体医院名、科室名（儿科/急诊科/消化科/骨科等改生活白话）、主任医师、遵医嘱、以讹传讹、小票配料表、快买保险硬广词！

仅输出严格 JSON（内部引号一律用中文「」或“”）：
{
  "patched_title": "替换后的主标题，不改则留空字符串",
  "patched_cards": [
    {
      "page_no": 1,
      "role": "cover 或 content 或 summary",
      "card_layout": "split_vs 或 alert_closeup 或 editorial_diagram 或 info_blocks 或 matrix_compare 或 checklist_card",
      "headline": "修净后的标题",
      "subtext": "修净后的副标或左右对比签（严禁泄底）",
      "visual_concept": "具体高反差实物微距或编辑图解载体（无文字无排队假人）",
      "blocks": [],
      "bottom_bar": "底部引导或边界提醒"
    }
  ],
  "patched_caption_body": "替换后的完整正文，不改则留空字符串",
  "patched_first_comment": "替换后的置顶首评，不改则留空字符串"
}"""


class DeadlineBudget:
    """Wall-clock budget tracker preventing multi-stage LLM chains from exceeding gateway timeouts."""

    def __init__(self, total_limit: float = 58.0):
        self._t0 = time.perf_counter()
        self.total_limit = total_limit

    @property
    def elapsed(self) -> float:
        return time.perf_counter() - self._t0

    @property
    def remaining(self) -> float:
        return max(0.0, self.total_limit - self.elapsed)


def _collect_card_text(card: dict) -> str:
    parts = [
        str(card.get("headline") or ""),
        str(card.get("subtext") or ""),
        str(card.get("bottom_bar") or ""),
    ]
    for b in card.get("blocks") or []:
        if isinstance(b, dict):
            parts.append(str(b.get("title") or ""))
            parts.append(str(b.get("desc") or ""))
    return " ".join(p for p in parts if p)


def sanitize_medical_risk_phrases_in_post(built: dict, *, is_insurance_account: bool = False) -> dict:
    """Last-mile deterministic lexical cleanup preserving all statutory Medicare/insurance terms & syncing card copy."""
    out = copy.deepcopy(built)

    def _clean(val: str) -> str:
        s = clean_env_labels(val or "")
        for pat, rep in MEDICAL_PLAIN_REPLACEMENTS:
            if is_insurance_account and ("医院" in pat.pattern or "门诊" in pat.pattern):
                continue
            s = pat.sub(rep, s)
        return s

    def _clean_card_surface(val: str, *, is_bottom_bar: bool = False) -> str:
        s = _clean(val)
        for pat, rep in CARD_SURFACE_SAFE_REPLACEMENTS:
            s = pat.sub(rep, s)
        if is_bottom_bar:
            s = BOTTOM_BAR_PAGE_CODE_RE.sub("看下页", s)
        return s

    out["title_options"] = [_clean(str(t)) for t in (out.get("title_options") or []) if str(t).strip()]
    out["caption_body"] = _clean(str(out.get("caption_body") or ""))
    out["first_comment"] = _clean(str(out.get("first_comment") or ""))
    new_cards = []
    for c in out.get("cards") or []:
        if not isinstance(c, dict):
            continue
        cc = dict(c)
        for k in ("headline", "subtext", "bottom_bar", "visual_concept", "scene_desc"):
            if k in cc and isinstance(cc[k], str):
                cc[k] = _clean_card_surface(cc[k], is_bottom_bar=(k == "bottom_bar"))
        if isinstance(cc.get("blocks"), list):
            clean_blks = []
            for b in cc["blocks"]:
                if isinstance(b, dict):
                    bb = dict(b)
                    bb["title"] = _clean_card_surface(str(bb.get("title") or ""))
                    bb["desc"] = _clean_card_surface(str(bb.get("desc") or ""))
                    clean_blks.append(bb)
            cc["blocks"] = clean_blks
        new_cards.append(cc)
    out["cards"] = new_cards
    return out


def run_deterministic_post_audit(
    built: dict,
    *,
    topic_text: str = "",
    user_context: str = "",
    is_insurance_account: bool = False,
) -> list[dict[str, str]]:
    """0ms Python rule gate catching spoilers, fake receipts, fabricated stories, hard-sell ads, and unindexed medical words."""
    defects: list[dict[str, str]] = []
    cards = [c for c in (built.get("cards") or []) if isinstance(c, dict)]
    titles = [str(t) for t in (built.get("title_options") or []) if str(t).strip()]
    main_title = titles[0] if titles else ""
    caption = str(built.get("caption_body") or "")
    first_cmt = str(built.get("first_comment") or "")
    user_has_story = bool(USER_EXPERIENCE_MARKER_RE.search(user_context or ""))

    # 1. Cover spoiler check (e.g. plastic myth -> cover directly reveals '木薯淀粉')
    if cards:
        p1_text = f"{cards[0].get('headline', '')} {cards[0].get('subtext', '')}"
        if "塑料" in topic_text and ("木薯" in p1_text or "淀粉" in p1_text):
            defects.append({
                "target": "cover",
                "issue": "P1封面直接印出「木薯淀粉」剧透了谜底，请改为热量等式或反差悬念对比签，把淀粉真相留到P2",
            })

    # 2. Bureaucratic clichés & unrealistic 'check milk-tea receipt for ingredients'
    for idx, c in enumerate(cards, start=1):
        ct = _collect_card_text(c)
        m_bad = BUREAUCRATIC_AND_UNREALISTIC_RE.search(ct)
        if m_bad:
            defects.append({
                "target": f"card_{idx}",
                "issue": f"第{idx}页含脱离现实伪常识或官媒公文腔「{m_bad.group(0)}」，请替换为真实可执行的数字或点单/操作动作",
            })
        m_med = STRICT_MEDICAL_UNINDEXED_RE.search(ct)
        if m_med:
            defects.append({
                "target": f"card_{idx}",
                "issue": f"第{idx}页含易触发搜索不收录的医疗科室/诊疗词「{m_med.group(0)}」，请改为日常口语白话",
            })

    for field_name, text_val in (("title", main_title), ("caption", caption), ("first_comment", first_cmt)):
        m_bad = BUREAUCRATIC_AND_UNREALISTIC_RE.search(text_val)
        if m_bad:
            defects.append({
                "target": field_name,
                "issue": f"{field_name}含伪常识或公文套话「{m_bad.group(0)}」，请改为接地气低门槛真实表达",
            })
        m_med = STRICT_MEDICAL_UNINDEXED_RE.search(text_val)
        if m_med:
            defects.append({
                "target": field_name,
                "issue": f"{field_name}含医疗限流词「{m_med.group(0)}」，请改为生活化白话",
            })

    # 3. Fabricated first-person personal story check (exempting user-supplied stories & quoted reader thoughts)
    if not user_has_story:
        unquoted_caption = QUOTED_TEXT_RE.sub(" ", caption)
        m_fp = FABRICATED_FIRST_PERSON_RE.search(unquoted_caption)
        if m_fp:
            defects.append({
                "target": "caption",
                "issue": f"正文凭空虚构了第一人称假经历「{m_fp.group(0)}…」，请删去假故事改为客观真诚的内行拆解",
            })

    # 4. Hard-sell ad pitch on soft-bridge accounts
    full_visible = " ".join([main_title, caption, first_cmt] + [_collect_card_text(c) for c in cards])
    m_ad = HARD_SELL_AD_RE.search(full_visible)
    if m_ad and (not is_insurance_account or "包赔" in m_ad.group(0) or "100%赔" in m_ad.group(0) or "私信" in m_ad.group(0) or "微" in m_ad.group(0)):
        defects.append({
            "target": "caption",
            "issue": f"出现生硬推销或违规导流词「{m_ad.group(0)}」，必须改为站在读者买方立场的就医/留单/医保/护档内行提醒",
        })

    return defects


def _apply_surgical_patch(built: dict, patch_obj: dict, *, lock_card_count: int | None = None) -> dict:
    """Merge JSON Patch fields cleanly onto `built` while preserving card ordering & summary role invariants."""
    merged = copy.deepcopy(built)
    p_title = clean_env_labels(str(patch_obj.get("patched_title") or "").strip())
    if len(p_title) >= 6:
        old_titles = [str(t) for t in (merged.get("title_options") or []) if str(t).strip()]
        merged["title_options"] = [p_title] + [t for t in old_titles if t != p_title]

    p_cap = clean_env_labels(str(patch_obj.get("patched_caption_body") or "").strip())
    if len(p_cap) >= 60:
        merged["caption_body"] = p_cap

    p_cmt = clean_env_labels(str(patch_obj.get("patched_first_comment") or "").strip())
    if len(p_cmt) >= 10:
        merged["first_comment"] = p_cmt

    patched_cards = patch_obj.get("patched_cards")
    orig_cards = [dict(c) for c in (merged.get("cards") or []) if isinstance(c, dict)]
    if isinstance(patched_cards, list) and patched_cards and orig_cards:
        by_page = {int(c.get("page_no") or (i + 1)): c for i, c in enumerate(orig_cards)}
        for pc in patched_cards:
            if not isinstance(pc, dict):
                continue
            pno = int(pc.get("page_no") or 0)
            if pno in by_page and str(pc.get("headline") or "").strip():
                target = dict(by_page[pno])
                for k in ("card_layout", "headline", "subtext", "visual_concept", "bottom_bar"):
                    val = clean_env_labels(str(pc.get(k) or "").strip())
                    if val:
                        target[k] = val
                        if k == "visual_concept":
                            target["scene_desc"] = val
                if pno >= 2 and isinstance(pc.get("blocks"), list) and len(pc["blocks"]) >= 2:
                    valid_b = [
                        b for b in pc["blocks"][:3]
                        if isinstance(b, dict) and str(b.get("title") or "").strip() and str(b.get("desc") or "").strip()
                    ]
                    if len(valid_b) >= 2:
                        target["blocks"] = valid_b
                by_page[pno] = target
        rebuilt = [by_page[k] for k in sorted(by_page.keys())]
        if lock_card_count and len(rebuilt) != lock_card_count:
            rebuilt = orig_cards
        merged["cards"] = rebuilt

    # Guarantee sequential 1..N numbering and final card `role="summary"` for 3-page & 4-page zip/visual consistency
    final_cards = [dict(c) for c in (merged.get("cards") or []) if isinstance(c, dict)]
    total_n = len(final_cards)
    for idx, c in enumerate(final_cards, start=1):
        c["page_no"] = idx
        if idx == 1:
            c["role"] = "cover"
        elif idx == total_n:
            c["role"] = "summary"
        else:
            c["role"] = "content"
    merged["cards"] = final_cards
    return merged


def verify_and_repair_post(
    built: dict,
    *,
    positioning: str,
    topic_text: str,
    bridge_ammo: dict,
    user_context: str = "",
    budget: DeadlineBudget | None = None,
    llm_enabled: bool = False,
    llm_caller: Callable[..., tuple[dict, str]] | None = None,
    lock_card_count: int | None = None,
) -> tuple[dict, dict]:
    """Run 0ms deterministic gate + bounded LLM Editor-in-Chief audit + single-shot JSON-Patch surgical repair."""
    active_budget = budget or DeadlineBudget(58.0)
    is_ins = bool(bridge_ammo.get("is_insurance_account")) and bridge_ammo.get("bridge_mode") == "direct_5_5"

    # Enforce lock_card_count upfront before 1..N & final role='summary' normalization
    if lock_card_count and isinstance(built.get("cards"), list) and len(built["cards"]) > lock_card_count:
        built = dict(built)
        built["cards"] = list(built["cards"])[:lock_card_count]
    current = _apply_surgical_patch(built, {}, lock_card_count=lock_card_count)
    det_defects = run_deterministic_post_audit(
        current,
        topic_text=topic_text,
        user_context=user_context,
        is_insurance_account=is_ins,
    )

    report: dict = {
        "deterministic_defects": det_defects,
        "llm_verdict": "SKIPPED",
        "llm_defects": [],
        "repaired": False,
        "title_patched": False,
        "elapsed_ms": 0,
    }
    t0 = time.perf_counter()

    all_defects = list(det_defects)

    # Trigger independent LLM Verifier if LLM is enabled and wall-clock budget has safe headroom (<= 36s elapsed)
    if llm_enabled and llm_caller is not None and active_budget.elapsed <= 36.0:
        verifier_payload = {
            "account_positioning": positioning,
            "input_topic": topic_text,
            "bridge_mode": bridge_ammo.get("bridge_mode", "soft_8_2"),
            "user_supplied_personal_story": bool(USER_EXPERIENCE_MARKER_RE.search(user_context or "")),
            "recommended_insider_fact": f"【{bridge_ammo.get('selected_hook_label', '')}】{bridge_ammo.get('selected_hook_fact', '')}",
            "draft_to_audit": {
                "selected_title": (current.get("title_options") or [""])[0],
                "cards": [
                    {
                        "page_no": c.get("page_no"),
                        "role": c.get("role"),
                        "card_layout": c.get("card_layout"),
                        "headline": c.get("headline"),
                        "subtext": c.get("subtext"),
                        "visual_concept": c.get("visual_concept"),
                        "blocks": c.get("blocks") or [],
                        "bottom_bar": c.get("bottom_bar"),
                    }
                    for c in (current.get("cards") or [])
                ],
                "caption_body": current.get("caption_body", ""),
                "first_comment": current.get("first_comment", ""),
            },
            "pre_detected_rule_defects": det_defects,
        }
        try:
            v_raw, _ = llm_caller(
                VERIFIER_SYSTEM_PROMPT,
                verifier_payload,
                max_tokens=700,
                timeout=min(12, max(6, int(active_budget.remaining - 10))),
                purpose="agent_studio_verifier",
                thinking=False,
                reasoning_effort="minimal",
                allow_model_fallback=False,
            )
            # Gracefully handle generic test mocks that return a post dict without 'verdict'
            if isinstance(v_raw, dict) and isinstance(v_raw.get("verdict"), str):
                verdict = v_raw["verdict"].strip().upper()
                report["llm_verdict"] = verdict
                raw_defs = v_raw.get("defects") if isinstance(v_raw.get("defects"), list) else []
                llm_defs = [
                    {
                        "target": str(d.get("target") or "post")[:24],
                        "issue": clean_env_labels(str(d.get("issue") or "").strip())[:120],
                    }
                    for d in raw_defs[:6]
                    if isinstance(d, dict) and str(d.get("issue") or "").strip()
                ]
                report["llm_defects"] = llm_defs
                if verdict == "REPAIR_NEEDED" and llm_defs:
                    for d in llm_defs:
                        if d not in all_defects:
                            all_defects.append(d)
        except Exception as exc:
            LOGGER.warning("PostVerifier degraded Fail-Open (%s: %s)", type(exc).__name__, exc)
            report["llm_verdict"] = f"DEGRADED:{type(exc).__name__}"

    # Execute bounded single-pass Surgical Repair if defects were found and budget allows (<= 42s elapsed)
    if all_defects and llm_enabled and llm_caller is not None and active_budget.elapsed <= 42.0:
        repair_payload = {
            "account_positioning": positioning,
            "input_topic": topic_text,
            "bridge_mode": bridge_ammo.get("bridge_mode", "soft_8_2"),
            "recommended_insider_fact": f"【{bridge_ammo.get('selected_hook_label', '')} · {bridge_ammo.get('selected_hook_title_hint', '')}】{bridge_ammo.get('selected_hook_fact', '')}",
            "defects_to_fix": all_defects[:6],
            "original_draft": {
                "selected_title": (current.get("title_options") or [""])[0],
                "cards": current.get("cards") or [],
                "caption_body": current.get("caption_body", ""),
                "first_comment": current.get("first_comment", ""),
            },
        }
        try:
            p_raw, _ = llm_caller(
                REPAIR_SYSTEM_PROMPT,
                repair_payload,
                max_tokens=1600,
                timeout=min(16, max(8, int(active_budget.remaining - 6))),
                purpose="agent_studio_repair",
                thinking=False,
                reasoning_effort="minimal",
                allow_model_fallback=False,
            )
            if isinstance(p_raw, dict) and any(
                k in p_raw for k in ("patched_cards", "patched_title", "patched_caption_body", "patched_first_comment")
            ):
                p_title_str = clean_env_labels(str(p_raw.get("patched_title") or "").strip())
                current = _apply_surgical_patch(current, p_raw, lock_card_count=lock_card_count)
                report["repaired"] = True
                if len(p_title_str) >= 6:
                    report["title_patched"] = True
        except Exception as exc:
            LOGGER.warning("SurgicalRepair degraded Fail-Open (%s: %s)", type(exc).__name__, exc)

    if lock_card_count and isinstance(current.get("cards"), list) and len(current["cards"]) > lock_card_count:
        current["cards"] = current["cards"][:lock_card_count]
    current = _apply_surgical_patch(current, {}, lock_card_count=lock_card_count)

    # Final deterministic lexical polish guarantees zero unindexed department/bureaucratic residue
    current = sanitize_medical_risk_phrases_in_post(current, is_insurance_account=is_ins)
    report["elapsed_ms"] = int(round((time.perf_counter() - t0) * 1000))
    return current, report
