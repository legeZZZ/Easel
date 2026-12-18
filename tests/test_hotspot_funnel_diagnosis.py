"""Deterministic rates, privacy boundaries, and full-window diagnosis/export."""
import csv
import io
from datetime import date

import pytest

from easel.trends.funnel_diagnosis import Diagnosis, assess, previous_window
from tests.test_hotspot_matrix_funnel import URL, get, register, team, upload


def works(account, org, *, views=1000, interactions=30, followers=1, impressions=4000,
          size=5, platform="douyin", kind="video"):
    return [{"account_id": account, "org": org, "account_name": str(account),
             "work_uid": f"{account}:{i}", "title": f"作品{i}", "platform": platform,
             "platform_label": platform, "content_type": kind, "views": views, "impressions": impressions,
             "interactions": interactions, "followers_gained": followers,
             "likes": interactions, "comments": 0, "shares": 0} for i in range(size)]


def analyze(group, previous=(), others=(), **options):
    return Diagnosis({"org": "all", "account_id": None, **options},
                     [{"sync_stale": False}], group, previous, group + list(others))


def test_priority_is_not_largest_and_self_is_excluded():
    current = works(1, "上海")
    current[0]["followers_gained"] = 0
    old = works(1, "上海", interactions=50)
    peers = sum((works(i, "北京", interactions=i * 20) for i in [2, 3, 4]), [])
    diag = analyze(current, old, peers, account_id=1)
    assert diag.overall["priority"] == "view_interaction"
    assert diag.overall["largest"] == "interaction_follow"
    stage = diag.overall["steps"]["view_interaction"]
    assert (stage["value"], stage["decay_pct"], stage["previous_pct"], stage["peer_pct"]) == (3, 97, 5, 6)
    assert stage["status"] == "critical" and stage["change_pp"] == -2 and stage["change_pct"] == -40
    assert diag.overall["steps"]["interaction_follow"]["status"] == "improving"
    assert diag.overall["steps"]["view_follow"]["decay_pct"] is None
    assert analyze(current, old, peers, org="上海").overall["steps"]["view_interaction"]["peer_pct"] == 6
    assert analyze(current, old, peers[:10], account_id=1).overall["steps"]["view_interaction"]["status"] == "warning"
    assert analyze(current, old, peers[:10], account_id=1).overall["steps"]["view_interaction"]["peer_pct"] is None
    assert analyze(current[:4], old, peers, account_id=1).overall["priority"] is None
    assert analyze(current, old, peers, account_id=1).detail("view_interaction", "account", 0, 10)["advice"]


def test_mix_matched_references_and_contributions():
    now = works(1, "上海", interactions=20) + works(2, "广东", interactions=30, views=3000, kind="image_text")
    old = works(1, "上海", interactions=50) + works(2, "广东", interactions=20, kind="image_text")
    pool = sum((works(i, "湖北", interactions=40) + works(i, "湖北", interactions=80, kind="image_text")
                for i in (3, 4, 5)), [])
    diag = analyze(now, old, pool)
    step = diag.overall["steps"]["view_interaction"]
    assert step["peer_pct"] == 7 and step["previous_pct"] == 2.75
    assert step["value"] == 1.25 and step["gap"] == 300
    for dim in ("org", "account", "platform", "content"):
        result = diag.detail("view_interaction", dim, 0, 50)
        assert sum(i["contribution_pct"] for i in result["items"]) == pytest.approx(100)
        assert result["positive_gap"] == 300
    assert diag.detail("view_interaction", "org", 1, 1)["items"][0]["contribution_pct"] == 50
    assert len(diag.detail("view_interaction", "content", 0, 10)["examples"]) == 2


def test_signed_gaps_examples_and_missing_values():
    group = works(1, "上海", interactions=0) + works(2, "深圳", interactions=100)
    prev = works(1, "上海", interactions=50) + works(2, "深圳", interactions=50)
    details = analyze(group, prev).detail("view_interaction", "account", 0, 20)
    assert details["positive_gap"] == 250 and details["leaders"][0]["contribution_pct"] == 100
    assert details["improvements"][0]["gap"] == -250
    assert len(details["examples"][0]["problems"]) == len(details["examples"][0]["benchmarks"]) == 5
    assert details["examples"][0]["problems"][0]["work"]["org"] == "上海"
    group = works(1, "上海", impressions=None, followers=-3, interactions=1300)
    steps = analyze(group).overall["steps"]
    assert steps["exposure_view"]["value"] is None
    assert steps["view_interaction"]["value"] == 130 and steps["view_interaction"]["decay_pct"] is None
    assert steps["interaction_follow"]["note"] == "净流失" and steps["interaction_follow"]["decay_pct"] is None
    assert analyze(works(1, "上海", views=0)).overall["steps"]["view_interaction"]["value"] is None
    sparse = works(1, "上海") + works(1, "上海", interactions=None, size=6)
    result = analyze(sparse, prev).overall["steps"]["view_interaction"]
    assert result["count"] == 5 and result["denominator"] == 5000 and result["status"] == "insufficient"


def test_calendar_and_thresholds():
    assert previous_window(date(2024, 3, 1), date(2024, 3, 31), "last_month") == (date(2024, 2, 1), date(2024, 2, 29))
    assert previous_window(date(2026, 1, 1), date(2026, 1, 7), "custom") == (date(2025, 12, 25), date(2025, 12, 31))
    assert previous_window(date(2026, 1, 1), date(2026, 1, 1), "1d") == (date(2025, 12, 31),) * 2
    assert assess(8, 10, 10, True) == "critical"
    assert assess(9, 10, None, True) == "warning"
    assert assess(11, 10, 14, True) == "warning"
    assert assess(11, 10, None, True) == "improving"
    assert assess(9.5, 10, 10, True) == "stable"
    assert assess(0, 0, None, True) == assess(1, 10, 10, False) == "insufficient"


def test_visible_reference_and_export(team):
    _, hq, sh = team
    target = register(sh, "douyin", "上海健康")
    def make_rows(account, day, likes):
        return "".join(f"{account}{day}{i},测试{account},{day} 10:30,1000,4000,{likes},0,0,1,2,视频,\n"
                       for i in range(5))
    upload(sh, target, make_rows(1, "2026-12-05", 30) + make_rows(1, "2026-11-05", 50))
    for i in range(3):
        other = register(hq, "douyin", f"不可见{i}", platform_account=f"other{i}")
        upload(hq, other, make_rows(i+2, "2026-12-05", 80))
    board = get(hq, org="上海")
    assert board["scope"]["previous_start"] == "2026-10-31"
    assert board["diagnosis"]["steps"]["view_interaction"]["status"] == "critical"
    local = get(sh)["diagnosis"]["steps"]["view_interaction"]
    assert local["status"] == "warning" and local["peer_pct"] is None
    params = {"stage": "view_interaction", "dimension": "content"}
    result = get(sh, "/diagnosis", **params, limit=2)
    assert result["total"] == 5 and len(result["items"]) == 2
    assert "不可见" not in str(result) and "不可见" not in str(get(sh, "/export"))
    assert result["items"][0]["previous_pct"] == 5 and result["items"][0]["change_pp"] is None
    assert sh.get(URL + "/diagnosis", params={**params, "org": "北京"}).status_code == 403
    assert sh.get(URL + "/diagnosis", params={**params, "account_id": other}).status_code == 404
    assert sh.get(URL + "/diagnosis", params={**params, "stage": "oops"}).status_code == 422
    report = get(hq, "/export", org="上海")
    record = next(csv.DictReader(io.StringIO(report["csv_content"][1:])))
    assert float(record["观看 → 互动衰减(%)"]) == 97
    assert float(record["观看 → 互动估算缺口"]) == 100
    assert record["优先优化"] == "观看 → 互动" and record["重点建议"]
    assert "97.00%" in report["briefing_text"]
    custom = get(hq, "/export", org="上海", stage="exposure_view", dimension="content")
    assert "曝光 → 观看 · 按作品" in custom["briefing_text"]
    assert "曝光 → 观看 · 按作品" in custom["csv_content"]


def test_stale_and_incomplete_pause_advice_and_keep_ranked_examples():
    current = works(1, "上海", size=10)
    for i, work in enumerate(current):
        work["views"] = 100 * (i + 1)
        work["interactions"] = 1
    previous = works(1, "上海", interactions=100)
    accounts = [{"id": 1, "sync_stale": True, "has_data": True}]
    stale = Diagnosis({"org": "上海", "account_id": 1}, accounts, current, previous, current)
    assert stale.overall["steps"]["view_interaction"]["status_label"] == "待同步"
    result = stale.detail("view_interaction", "content", 0, 3)
    assert len(result["advice"]) == 1 and "同步" in result["advice"][0]["action"]
    examples = result["examples"][0]
    assert examples["median"] == 550 and len(examples["benchmarks"]) == 5
    assert examples["benchmarks"][0]["denominator"] == 600
    assert all(r["gap"] > 0 for r in examples["benchmarks"])
    none = analyze(works(1, "上海", impressions=None)).detail("exposure_view", "org", 0, 25)
    assert "曝光" in none["advice"][0]["action"]
    assert none["positive_gap"] is None and not none["examples"]


def test_signals_require_real_fields_and_use_the_same_cohort():
    current = works(1, "上海", interactions=15)
    old = works(1, "上海", interactions=50)
    for work in current:
        work["five_sec_rate_pct"] = 12
        work["completion_rate_pct"] = 20
    for work in old:
        work["five_sec_rate_pct"] = 80
        work["completion_rate_pct"] = None
    advice = analyze(current, old).detail("view_interaction", "account", 0, 10)["advice"]
    assert 1 <= len(advice) <= 3
    assert "5秒完播率" in [a["metric"] for a in advice]
    assert "完播率" not in [a["metric"] for a in advice]
    assert len(set(a["action"] for a in advice)) == len(advice)
