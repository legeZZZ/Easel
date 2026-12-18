"""Read-only diagnostics for paired, cumulative work counts. Never infer user journeys."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import islice
from statistics import median
from typing import Literal

from .matrix_dashboard import serialize_work_for_api
from .orgs import PLATFORM_LABELS

Stage = Literal["exposure_view", "view_interaction", "interaction_follow", "view_follow"]
Dimension = Literal["org", "platform", "account", "content"]
STEPS = {
    "exposure_view": ("曝光 → 观看", "views", "impressions"),
    "view_interaction": ("观看 → 互动", "interactions", "views"),
    "interaction_follow": ("互动 → 涨粉", "followers_gained", "interactions"),
    "view_follow": ("观看 → 涨粉", "followers_gained", "views"),
}
STATUS = {"critical": "重点优化", "warning": "需要关注", "improving": "表现改善",
          "stable": "基本稳定", "insufficient": "样本不足"}


@dataclass(frozen=True)
class Rules:
    min_posts: int = 5
    coverage: float = 50
    min_peers: int = 3
    decline: float = 20
    watch: float = 10
    peer_gap: float = 15
    growth: float = 10


DEFAULTS = Rules()


def previous_window(start, end, period):
    if start == date.min:
        return None, None
    last = start - timedelta(days=1)
    if period == "last_month":
        return last.replace(day=1), last
    return date.fromordinal(max(1, last.toordinal() - (end - start).days)), last


def ratio(n, d, scale=100):
    return round(n * scale / d, 4) if d and n is not None else None


def paired(works, numerator, denominator, scale=100):
    """Missing is different from an observed zero."""
    n = d = count = 0
    for work in works:
        if work[numerator] is not None and work[denominator] is not None:
            n += work[numerator]
            d += work[denominator]
            count += 1
    return {"value": ratio(n, d, scale), "count": count,
            "numerator": n if count else None, "denominator": d if count else None}


def cohort(w):
    return w["platform"], w["content_type"]


def buckets(works, key):
    result = defaultdict(list)
    for w in works:
        result[key(w)].append(w)
    return result


def relative(current, base):
    if current is None or base is None or base <= 0:
        return None
    return round((current - base) * 100 / base, 6)


def assess(current, previous, peer, enough, rules=DEFAULTS):
    change, gap = relative(current, previous), relative(current, peer)
    if not enough or (change is None and gap is None):
        return "insufficient"
    behind = gap is not None and gap <= -rules.peer_gap
    if behind and change is not None and change <= -rules.decline:
        return "critical"
    if behind or (change is not None and change <= -rules.watch):
        return "warning"
    if change is not None and change >= rules.growth:
        return "improving"
    return "stable"


def choose(steps):
    valid = [v for k, v in steps.items() if k != "view_follow" and v["decay_pct"] is not None]
    largest = max(valid, key=lambda v: v["decay_pct"], default=None)
    alerts = [v for v in steps.values() if v["status"] in ("warning", "critical")]
    priority = min(alerts, key=lambda v: (
        v["status"] != "critical",
        v["change_pct"] if v["change_pct"] is not None else float("inf"),
        v["peer_delta_pct"] if v["peer_delta_pct"] is not None else float("inf"),
    ), default=None)
    first = next((s for s in steps.values() if s["value"] is not None), steps["exposure_view"])
    return {"steps": steps, "largest": largest and largest["stage"], "priority": priority and priority["stage"],
            "selected": (priority or largest or first)["stage"]}


class PeerIndex:
    """Sorted account rates per platform and format, with leave-one-out medians."""

    def __init__(self, pool, rules):
        self.rules = rules
        self.entries = {}
        self.indices = {}
        self.org_refs = {}
        for key, group in buckets(pool, cohort).items():
            accounts = buckets(group, lambda w: w["account_id"])
            for stage, (_, n, d) in STEPS.items():
                values = []
                for aid, works in accounts.items():
                    p = paired(works, n, d)
                    if (p["value"] is not None and p["count"] >= rules.min_posts
                            and p["count"] * 100 >= rules.coverage * len(works)):
                        values.append((100 * p["numerator"] / p["denominator"], aid, works[0]["org"]))
                values.sort()
                self.entries[key, stage] = values
                self.indices[key, stage] = {a: i for i, (_, a, _) in enumerate(values)}

    def get(self, key, stage, *, account=None, org=None):
        rows = self.entries.get((key, stage), ())
        if account is None and org is not None:
            cache_key = (key, stage, org)
            if cache_key not in self.org_refs:
                values = [v for v, _, owner_org in rows if owner_org != org]
                self.org_refs[cache_key] = median(values) if len(values) >= self.rules.min_peers else None
            return self.org_refs[cache_key]
        excluded = self.indices.get((key, stage), {}).get(account, len(rows))
        size = len(rows) - int(excluded < len(rows))
        if size < self.rules.min_peers + int(account is None):
            return None
        lo, hi = (size - 1) // 2, size // 2
        return (rows[lo + int(lo >= excluded)][0] + rows[hi + int(hi >= excluded)][0]) / 2


class Diagnosis:
    def __init__(self, scope, accounts, current, previous, pool, rules=DEFAULTS):
        self.scope, self.accounts = scope, accounts
        self.current, self.previous = current, previous
        self.rules = rules
        self.peers = PeerIndex(pool, rules)
        self.org = None if scope["org"] == "all" else scope["org"]
        self.account = scope["account_id"]
        self.stale_ids = {a["id"] for a in accounts if a["sync_stale"] and a.get("has_data")}
        self.now_groups = buckets(current, cohort)
        self.old_groups = buckets(previous, cohort)
        self.overall = choose({stage: self.step(stage, current, self.now_groups, self.old_groups)
                               for stage in STEPS})

    def enough(self, pair, size):
        return (pair["value"] is not None and pair["count"] >= self.rules.min_posts
                and pair["count"] * 100 >= self.rules.coverage * size)

    def step(self, stage, works, groups, old, account=None, org=None):
        label, n, d = STEPS[stage]
        pair = paired(works, n, d)
        value = pair["value"]
        # Standardize both references to the present mix. Never substitute a missing
        # cohort with another platform. Only matched strata contribute to the gap.
        base_total = peer_total = matched = expected = actual = 0
        history_weight = peer_weight = 0
        bases = set()
        for key, batch in groups.items():
            p = paired(batch, n, d)
            weight = p["denominator"]
            if not weight:
                continue
            prior = old.get(key, [])
            before = paired(prior, n, d)
            historical = (100 * before["numerator"] / before["denominator"]
                          if self.enough(before, len(prior)) else None)
            other = self.peers.get(key, stage, account=account or self.account, org=org or self.org)
            if historical is not None:
                history_weight += weight
                base_total += historical * weight
            if other is not None:
                peer_weight += weight
                peer_total += other * weight
            ref = historical if historical is not None else other
            if ref is not None:
                bases.add("上期" if historical is not None else "同类")
                matched += weight
                expected += weight * ref / 100
                actual += p["numerator"]
        total = pair["denominator"]
        previous = base_total / total if total and history_weight == total else None
        peer = peer_total / total if total and peer_weight == total else None
        enough = self.enough(pair, len(works))
        raw = pair["numerator"] * 100 / total if total else None
        stale = bool(self.stale_ids and pair["count"] and all(
            w["account_id"] in self.stale_ids for w in works if w[n] is not None and w[d] is not None
        ))
        status = assess(raw, previous, peer, enough and not stale, self.rules)
        note = ""
        if pair["numerator"] is not None and pair["numerator"] < 0:
            note = "净流失"
        elif raw is not None and raw > 100:
            note = "下游量高于上游量"
        elif value is None:
            note = "上游量为零" if total == 0 else "暂无配对数据"
        return {
            **pair, "stage": stage, "label": label, "coverage_pct": ratio(pair["count"], len(works)),
            "note": note, "enough": enough, "stale": stale, "status": status,
            "status_label": "待同步" if stale else STATUS[status],
            "decay_pct": round(100 - raw, 4) if not note and stage != "view_follow" else None,
            "previous_pct": round(previous, 6) if previous is not None else None,
            "peer_pct": round(peer, 6) if peer is not None else None,
            "change_pp": round(raw - previous, 6) if previous is not None else None,
            "change_pct": relative(raw, previous), "peer_delta_pct": relative(raw, peer),
            "gap": round(expected - actual, 6) if matched else None,
            "reference": " + ".join(sorted(bases)) or None,
            "matched_pct": ratio(matched, total),
        }

    def compare(self, works, previous, *, account=None, org=None):
        now, old = buckets(works, cohort), buckets(previous, cohort)
        return choose({k: self.step(k, works, now, old, account, org) for k in STEPS})

    def groups(self, dimension):
        field = {"account": "account_id", "org": "org", "platform": "platform"}[dimension]
        return (buckets(self.current, lambda w: w[field]), buckets(self.previous, lambda w: w[field]))

    def group_comparisons(self, dimension):
        now, old = self.groups(dimension)
        return {key: self.compare(group, old[key], **({dimension: key} if dimension != "platform" else {}))
                for key, group in now.items()}

    def content_rows(self, stage):
        _, n, d = STEPS[stage]
        previous = buckets(self.previous, lambda w: (w["account_id"], cohort(w)))
        refs = {}
        rows = []
        for w in self.current:
            if not w[d] or w[n] is None:
                continue
            aid, key = w["account_id"], cohort(w)
            if (aid, key) not in refs:
                old = previous[aid, key]
                p = paired(old, n, d)
                prior = 100 * p["numerator"] / p["denominator"] if self.enough(p, len(old)) else None
                peer = self.peers.get(key, stage, account=aid)
                refs[aid, key] = prior, peer
            prior, peer = refs[aid, key]
            ref = prior if prior is not None else peer
            value = ratio(w[n], w[d], 100)
            rows.append({"key": w["work_uid"], "name": w["title"], "value": value,
                         "previous_pct": prior, "peer_pct": peer, "change_pp": None, "count": 1,
                         "numerator": w[n], "denominator": w[d], "work": w,
                         "reference": "账号上期" if prior is not None else "同类" if peer is not None else None,
                         "gap": round(w[d] * ref / 100 - w[n], 6) if ref is not None else None})
        return rows

    def attribution(self, stage, dimension):
        if dimension == "content":
            rows = self.content_rows(stage)
        else:
            now, old = self.groups(dimension)
            rows = []
            for key, group in now.items():
                meta = group[0]
                options = {dimension: key} if dimension != "platform" else {}
                step = self.step(stage, group, buckets(group, cohort), buckets(old[key], cohort), **options)
                name = {"org": meta["org"], "platform": meta["platform_label"], "account": meta["account_name"]}
                rows.append({"key": key, "name": name[dimension], **step})
        total = sum(r["gap"] for r in rows if (r["gap"] or 0) > 0)
        for row in rows:
            gap = row["gap"]
            row["contribution_pct"] = ratio(max(0, gap), total) if gap is not None else None
        rows.sort(key=lambda r: (r["gap"] is None, -(r["gap"] or 0)))
        return rows

    def examples(self, content):
        candidates = buckets(content, lambda r: cohort(r["work"]))
        output = []
        for key, items in candidates.items():
            threshold = median(i["denominator"] for i in items)
            problems = [r for r in items if (r["gap"] or 0) > 0][:5]
            benchmarks = sorted((r for r in items if r["denominator"] >= threshold),
                                key=lambda r: -r["numerator"] / r["denominator"])[:5]
            output.append({"platform": key[0], "content_type": key[1], "median": threshold,
                           "problems": [public_row(r) for r in problems],
                           "benchmarks": [public_row(r) for r in benchmarks]})
        return sorted(output, key=lambda g: -sum(r["gap"] for r in g["problems"]))

    def detail(self, stage, dimension, offset, limit):
        rows = self.attribution(stage, dimension)
        content = rows if dimension == "content" else self.attribution(stage, "content")
        top = [r for r in rows[:3] if (r["gap"] or 0) > 0]
        improved = islice((r for r in reversed(rows) if (r["gap"] or 0) < 0), 3)
        return {
            "scope": self.scope, "stage": stage, "dimension": dimension,
            "total": len(rows), "offset": offset, "limit": limit,
            "items": [public_row(r) for r in rows[offset:offset+limit]],
            "leaders": [public_row(r) for r in top],
            "positive_gap": (round(sum(max(0, r["gap"] or 0) for r in rows), 6)
                             if any(r["gap"] is not None for r in rows) else None),
            "improvements": [public_row(r) for r in improved],
            "examples": self.examples(content),
            "advice": recommendations(self, stage),
        }


def public_row(row):
    return {**row, "work": serialize_work_for_api(row["work"])} if "work" in row else row


# Each hypothesis is a test, never a claim about the contents of an unseen work.
EXPERIMENTS = {
    "exposure_view": ("封面或标题可能没有传达阅读收益", "同主题分别测试结果型标题与问题型标题，保持发布时间相近", "观看曝光比"),
    "view_interaction": ("观看后的参与动机可能不足", "将结尾换成具体的场景提问，与原结尾对照", "共同互动率"),
    "interaction_follow": ("互动之后持续关注的理由可能不够明确", "用同主题系列预告替换泛化关注提示，并核对主页介绍", "涨粉互动数量比、千次观看涨粉"),
    "view_follow": ("流量人群和账号定位可能存在偏差", "在同一选题下对照两种受众切入点，分别记录带粉情况", "千次观看涨粉"),
}
SIGNALS = {
    "ctr_pct": ("封面点击率", "保留主题，只调整首图文字层级，对照两版封面"),
    "collects": ("收藏率", "将实用步骤整理为可保存的清单，对照原版"),
    "likes": ("点赞率", "对照两种观点表达，检查受众共鸣"),
    "shares": ("分享率", "增加明确的转发对象和适用场景，对比分享表现"),
    "comments": ("评论率", "把宽泛提问改成两个具体选项，对比评论表现"),
    "recommends": ("推荐率", "对照个人经验与亲友场景两种开头，观察推荐表现"),
    "five_sec_rate_pct": ("5秒完播率", "开头直接展示结果，压缩前五秒铺垫"),
    "completion_rate_pct": ("完播率", "精简重复段落，用同题短版对照原版"),
    "avg_watch_sec": ("平均观看时长", "测试更早呈现关键步骤，保持视频总时长接近"),
    "followers_gained": ("千次观看涨粉", "测试连续内容预告，并检查账号主页能否承接关注"),
}
NATIVE = {
    "douyin": ("five_sec_rate_pct", "completion_rate_pct", "avg_watch_sec"),
    "kuaishou": ("completion_rate_pct", "avg_watch_sec", "followers_gained"),
    "xiaohongshu": ("ctr_pct", "collects", "comments"),
    "wechat_channels": ("recommends", "shares", "likes"),
}


def signal(works, key, rules):
    if key.endswith("_pct") or key == "avg_watch_sec":
        values = [w[key] for w in works if w.get(key) is not None]
        if len(values) < rules.min_posts or len(values) * 100 < len(works) * rules.coverage:
            return None
        if key == "ctr_pct":
            measured = [w for w in works if w.get(key) is not None and w.get("impressions")]
            if len(measured) == len(values):
                return sum(w[key] * w["impressions"] for w in measured) / sum(w["impressions"] for w in measured)
        return sum(values) / len(values)
    pair = paired(works, key, "views", 1000 if key == "followers_gained" else 100)
    if pair["count"] >= rules.min_posts and pair["count"] * 100 >= len(works) * rules.coverage:
        return pair["value"]
    return None


def recommendations(diag, stage):
    step = diag.overall["steps"][stage]
    _, numerator, denominator = STEPS[stage]
    stale = len(diag.stale_ids)
    advice = []

    def add(evidence, hypothesis, action, metric, period="下一批 10 篇同类作品，两组各 5 篇", group=None):
        advice.append({"evidence": evidence, "hypothesis": hypothesis, "action": action,
                       "metric": metric, "period": period, "group": group})

    if not step["enough"] or stale:
        missing = len(diag.current) - step["count"]
        tasks = []
        if missing:
            fields = {"impressions": "曝光", "views": "观看", "interactions": "点赞、评论和分享",
                      "followers_gained": "作品涨粉"}
            absent = [fields[k] for k in (denominator, numerator) if any(w[k] is None for w in diag.current)]
            tasks.append("按作品 ID 补录" + "、".join(absent))
        if stale:
            tasks.append(f"重新同步 {stale} 个过期账号")
        if step["count"] < diag.rules.min_posts:
            tasks.append(f"将有效样本补至至少 {diag.rules.min_posts} 篇")
        if not tasks:
            tasks.append("检查上游量是否为零，积累有效流量后再比较")
        action = "，".join(tasks)
        add(f"共 {step['count']} 篇配对作品，缺字段 {missing} 篇，{stale} 个账号超 24 小时未同步",
            "样本或同步情况可能影响判断", action, "配对覆盖率、有效篇数、同步时间", "补齐后立即复查")
        if not step["enough"] or step["stale"]:
            return advice
    if step["status"] == "insufficient":
        add(f"本期数量比 {step['value']:.2f}%，缺少可用的正值对照",
            "暂时无法判断经营表现是否走弱", "补充上期同平台、同载体作品，或延长观察周期",
            "上期可比样本数、同类有效账号数", "补齐对照样本后")
        return advice

    hypothesis, action, metric = EXPERIMENTS[stage]
    evidence = f"{step['label']} 本期 {step['value']:.2f}%"
    if step["previous_pct"] is not None:
        evidence += f"，上期 {step['previous_pct']:.2f}%（{step['change_pp']:+.2f} 个百分点）"
    if step["peer_pct"] is not None:
        evidence += f"，同类参考 {step['peer_pct']:.2f}%"
    if step["status"] in ("stable", "improving"):
        hypothesis = "现有表现未触发预警，可用对照实验验证能否延续"
    if step["note"] == "净流失":
        evidence += f"，作品合计净流失 {abs(step['numerator'])} 粉丝"
    add(evidence, hypothesis, action, metric)

    signals = []
    for key, group in diag.now_groups.items():
        platform, kind = key
        old = diag.old_groups.get(key, [])
        keys = set(NATIVE[platform])
        if stage == "view_interaction":
            keys.update(("comments", "likes", "shares"))
        elif stage.endswith("follow"):
            keys.add("followers_gained")
        elif stage == "exposure_view":
            keys.add("ctr_pct")
        if kind != "video":
            keys.difference_update(("completion_rate_pct", "five_sec_rate_pct", "avg_watch_sec"))
        # Only inspect auxiliary signals on the selected stage's paired observations.
        def eligible(batch):
            return [w for w in batch if w[numerator] is not None and w[denominator] is not None]
        current_sample, old_sample = eligible(group), eligible(old)
        for field in sorted(keys):
            current = signal(current_sample, field, diag.rules)
            previous = signal(old_sample, field, diag.rules)
            change = relative(current, previous)
            if change is not None and change <= -diag.rules.watch:
                signals.append((change, key, field, current, previous))
    used = set()
    for _, group, field, current, previous in sorted(signals):
        if len(advice) >= 3:
            break
        if field in used:
            continue
        used.add(field)
        name, action = SIGNALS[field]
        unit = {"avg_watch_sec": " 秒", "followers_gained": " 人"}.get(field, "%")
        origin = PLATFORM_LABELS[group[0]] + ("视频" if group[1] == "video" else "图文")
        add(f"{origin}的{name}从 {previous:.2f}{unit} 降至 {current:.2f}{unit}",
            f"{name}下降可能影响整体表现，需通过同类作品验证", action, name, group=group)
    return advice
