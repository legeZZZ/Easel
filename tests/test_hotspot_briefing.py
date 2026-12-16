import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch

from fastapi.testclient import TestClient

from easel.trends.archive import HOUR, HotspotArchive, hour_id
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.hotspot_briefing import (
    filter_fresh_event_snippets,
    reconcile_cluster_partition,
    run_hourly_briefing_pipeline,
)
from easel.trends.llm_client import ContentSafetyFilterError

SHANGHAI = timezone(timedelta(hours=8))


class HotspotBriefingTests(unittest.TestCase):
    def test_exact_mathematical_partition_reconciliation_guards_against_llm_defects(self):
        universe = [101, 102, 103, 104, 105]
        heat = {101: 28.0, 102: 24.0, 103: 19.0, 104: 15.0, 105: 9.0}
        verified = {101: True, 102: True, 103: True, 104: False, 105: True}
        fallback_tags = {
            101: "疾病早筛与就医",
            102: "疾病早筛与就医",
            103: "饮食控糖与食安",
            104: "寒潮防冻与防摔",
            105: "医保与养老新政",
        }
        raw_llm_clusters = [
            {"p": 99999, "r": [88888], "t": "幻觉分类"},
            {"p": 102, "r": [101, 99999], "t": " #疾病早筛与就医 "},
            {"p": 101, "r": [103], "t": "饮食控糖与食安"},
            {"p": 104, "r": [], "t": ""},
        ]
        reconciled = reconcile_cluster_partition(raw_llm_clusters, universe, heat, verified, fallback_tags)
        all_out = [tid for c in reconciled for tid in (c["primary_id"], *c["related_ids"])]
        self.assertEqual(len(all_out), len(universe))
        self.assertEqual(set(all_out), set(universe))

        c_first = next(c for c in reconciled if 101 in (c["primary_id"], *c["related_ids"]))
        self.assertEqual(c_first["primary_id"], 102)
        self.assertEqual(c_first["related_ids"], [101])
        self.assertEqual(c_first["tag"], "疾病早筛与就医")

    def test_temporal_freshness_filter_drops_stale_years_without_hardcoded_topic_rules(self):
        ref_ts = datetime(2026, 12, 16, 12, 0, tzinfo=SHANGHAI).timestamp()
        hits = [
            {
                "title": "2002年旧档案报道",
                "content": "多年前的旧报道",
                "publish_date": "2002-05-12",
                "url": "https://news.example.com/2002/05/12/a.html",
            },
            {
                "title": "医生提示五个身体迹象可能是免疫系统在报警",
                "content": "12月16日风湿免疫科专家解读：反复口腔溃疡与持续低热需排查免疫紊乱，创2023年以来冬季门诊新高。",
                "publish_date": "2026-12-16",
                "url": "https://news.example.com/2026-12-16/immune.html",
            },
        ]
        filtered = filter_fresh_event_snippets(hits, ["这些症状可能是免疫系统在报警"], reference_ts=ref_ts)
        self.assertEqual(len(filtered), 1)
        self.assertIn("免疫系统在报警", filtered[0]["title"])

    def test_preserves_grok_health_insurance_angles_and_adds_ai_categorization_plus_news_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            desk = EditorialDesk(archive)
            settings = CloudSettings(
                database=archive.path,
                read_token=token_hex(16),
                write_token=token_hex(16),
                team_owner_username="owner_super",
            )
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"

            now = datetime(2026, 12, 16, 12, 5, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now + 2))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", now, now, None, 10),
                )
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "zhihu", "知乎热榜", "转接", "https://www.zhihu.com/", "fresh", "snapshot", now, now, None, 10),
                )
                # Include 2 unrelated social/car topics (201, 202) NOT in Grok/spotlight, plus 5 genuine Grok health/insurance topics!
                entries = [
                    (bucket, "weibo", "w201", 201, 1, "60万的保时捷卖13万都没人要", "https://s.weibo.com/201", ""),
                    (bucket, "weibo", "w202", 202, 2, "奶龙IP方发布维权律师声明", "https://s.weibo.com/202", ""),
                    (bucket, "zhihu", "z101", 101, 3, "男子肝功能检查正常却查出肝癌晚期", "https://www.zhihu.com/question/101", "福建48岁乙肝男子每年体检肝功能正常，因未查肝脏B超和甲胎蛋白，突发腹痛确诊肝癌晚期。"),
                    (bucket, "weibo", "w102", 102, 5, "男子肝功能正常却查出肝癌晚期", "https://s.weibo.com/102", ""),
                    (bucket, "weibo", "w103", 103, 6, "山姆“抗炎三件套”是智商税吗", "https://s.weibo.com/103", ""),
                    (bucket, "weibo", "w104", 104, 8, "这些症状可能是免疫系统在报警", "https://s.weibo.com/104", ""),
                    (bucket, "weibo", "w105", 105, 9, "奶茶界正式迎来超长时代", "https://s.weibo.com/105", ""),
                ]
                db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", entries)

                # Store genuine Grok inference_run with BOTH health & insurance angles (just like production!)
                grok_payload = {
                    "run_id": "grok-20261216-1107",
                    "model": "grok",
                    "snapshot_ids": [bucket],
                    "summary": "Grok 健康与保险选题切入点",
                    "results": [
                        {
                            "topic_id": 101,
                            "direction": "healthy_living",
                            "angle": "肝功能正常≠肝没事：肝癌筛查必看B超+AFP",
                            "reason": "常规肝功能抽血只看转氨酶，漏查B超和甲胎蛋白是普遍误区",
                            "relevance": 0.94,
                            "evidence": [{"platform": "zhihu", "rank": 3, "snapshot_id": bucket}],
                        },
                        {
                            "topic_id": 102,
                            "direction": "health_insurance",
                            "category": "成人保险",
                            "angle": "【成人保险】体检正常不代表不用配：重疾险和医疗险各管哪一块",
                            "reason": "趁体检指标正常配置保障，讲清医疗险报住院费与重疾险补收入损失",
                            "relevance": 0.91,
                            "evidence": [{"platform": "weibo", "rank": 5, "snapshot_id": bucket}],
                        },
                        {
                            "topic_id": 103,
                            "direction": "healthy_living",
                            "angle": "山姆抗炎三件套火了：菜场平替食材怎么搭一样抗炎",
                            "reason": "拆解花青素与Omega-3抗炎原理及高性价比平替",
                            "relevance": 0.86,
                            "evidence": [{"platform": "weibo", "rank": 6, "snapshot_id": bucket}],
                        },
                        {
                            "topic_id": 104,
                            "direction": "healthy_living",
                            "angle": "反复口腔溃疡还总累？5个免疫系统报警信号别乱吃补品",
                            "reason": "免疫力失衡非越强越好，明确挂号排查科室",
                            "relevance": 0.88,
                            "evidence": [{"platform": "weibo", "rank": 8, "snapshot_id": bucket}],
                        },
                        {
                            "topic_id": 105,
                            "direction": "healthy_living",
                            "angle": "超大杯奶茶喝爽背后：隐形添加糖与咖啡因对照表",
                            "reason": "现制茶饮控糖减负实用点单技巧",
                            "relevance": 0.78,
                            "evidence": [{"platform": "weibo", "rank": 9, "snapshot_id": bucket}],
                        },
                    ],
                }
                db.execute(
                    "INSERT INTO inference_runs VALUES (?,?,?)",
                    ("grok-20261216-1107", now + 1, json.dumps(grok_payload, ensure_ascii=False)),
                )
                db.execute("INSERT INTO inference_snapshots VALUES (?,?)", ("grok-20261216-1107", bucket))

            def fake_web_search(query: str, *, count: int = 5, timeout: int = 14):
                if "山姆" in query:
                    return [{
                        "title": "山姆抗炎三件套被疯抢，临床营养师解读并非神药",
                        "media": "澎湃新闻",
                        "publish_date": "2026-12-16",
                        "content": "冷冻蓝莓、三文鱼和特级初榨橄榄油在社交平台被封为山姆抗炎三件套。临床营养科医生指出天然食材含抗炎成分，但无法抵消熬夜与高糖饮食。",
                        "url": "https://www.thepaper.cn/newsDetail_forward_20261216_sam",
                    }]
                if "免疫系统" in query:
                    return [{
                        "title": "身体出现这五个迹象，可能是免疫系统在报警",
                        "media": "生命时报",
                        "publish_date": "2026-12-16",
                        "content": "风湿免疫科专家提醒：频繁口腔溃疡、伤口愈合慢、莫名低烧疲乏等5个信号提示免疫功能紊乱，切忌盲目吃蛋白粉进补。",
                        "url": "https://www.lifetimes.cn/2026-12-16/immune",
                    }]
                if "肝癌" in query:
                    return [{
                        "title": "40岁男子肝功能检查全正常，因骨痛就医查出肝癌晚期",
                        "media": "福建卫生报",
                        "publish_date": "2026-12-16",
                        "content": "福建医科大学附属第一医院接诊患者肝功能抽血全正常，因未查甲胎蛋白与肝脏超声，确诊时已肝癌晚期。",
                        "url": "https://www.fjwsh.cn/2026-12-16/liver",
                    }]
                if "奶茶" in query:
                    # Mismatched search result to test has_verified_fact=False circuit breaker
                    return [{
                        "title": "某地奶茶店员操作失误致洒漏",
                        "media": "地方资讯",
                        "publish_date": "2026-12-16",
                        "content": "店员打包时杯盖未扣紧。",
                        "url": "https://news.example.com/2026-12-16/unrelated",
                    }]
                return []

            def fake_llm_json(system_prompt: str, user_payload: dict, *, purpose: str = "", **kwargs):
                if purpose == "hotspot_briefing_profile":
                    title = user_payload["headlines"][0]
                    if "肝癌" in title:
                        return {
                            "has_verified_fact": True,
                            "content_kind": "event",
                            "suggested_tag": "疾病早筛与就医",
                            "one_liner": "福建男子每年体检肝功能正常，因漏查B超和甲胎蛋白确诊肝癌晚期",
                            "what_happened": "患者有乙肝病史但每年常规抽血肝功能均正常，从未加做肝脏B超与甲胎蛋白（AFP），出现症状就医时已属肝癌晚期。医生提示70%早期肝癌无痛感且肝功能可正常。",
                            "public_focus": "网友惊讶原来查肝功能抽血查不出早期肝癌，纷纷询问体检该加哪几项。",
                        }, "glm-5.3-flash"
                    if "山姆" in title:
                        return {
                            "has_verified_fact": True,
                            "content_kind": "event",
                            "suggested_tag": "饮食营养与辟谣",
                            "one_liner": "蓝莓、三文鱼、橄榄油被捧为山姆抗炎三件套，营养师称有益但非神药",
                            "what_happened": "社交平台热炒山姆抗炎三件套引发抢购，临床营养专家指出天然食材确含抗炎成分，但单靠网红爆品无法抵消熬夜高糖饮食。",
                            "public_focus": "高价网红健康食材到底是真管用还是中产智商税引发讨论。",
                        }, "glm-5.3-flash"
                    if "免疫系统" in title:
                        return {
                            "has_verified_fact": True,
                            "content_kind": "evergreen",
                            "suggested_tag": "疾病早筛与就医",
                            "one_liner": "风湿免疫科医生提示反复口腔溃疡、莫名疲乏等5种迹象警惕免疫功能紊乱",
                            "what_happened": "医生科普反复溃疡、伤口难愈、持续疲乏可能是免疫系统异常信号，并提醒免疫力讲求平衡而非盲目进补。",
                            "public_focus": "很多打工人对号入座自己常年口腔溃疡和疲惫，关心该挂什么科检查。",
                        }, "glm-5.3-flash"
                    if "奶茶" in title:
                        return {
                            "has_verified_fact": False,
                            "content_kind": "event",
                            "suggested_tag": "饮食营养与辟谣",
                            "one_liner": "编造内容应被熔断",
                            "what_happened": "编造内容应被熔断",
                            "public_focus": "",
                        }, "glm-5.3-flash"
                    return {
                        "has_verified_fact": False,
                        "content_kind": "event",
                        "suggested_tag": "综合热议",
                        "one_liner": "",
                        "what_happened": "",
                        "public_focus": "",
                    }, "glm-5.3-flash"

                if purpose == "hotspot_briefing_cluster":
                    ids_in = [item["id"] for item in user_payload["hotspots"]]
                    if 201 not in ids_in:
                        # Spotlight main pool: verify 201 (Porsche) & 202 (Nailong) NEVER entered spotlight!
                        self.assertNotIn(202, ids_in)
                        return {
                            "clusters": [
                                {"p": 101, "r": [102], "t": "疾病早筛与就医", "k": "event"},
                                {"p": 103, "r": [], "t": "饮食营养与辟谣", "k": "event"},
                                {"p": 104, "r": [], "t": "疾病早筛与就医", "k": "evergreen"},
                                {"p": 105, "r": [], "t": "饮食营养与辟谣", "k": "event"},
                            ]
                        }, "glm-5.3-flash"
                    return {
                        "clusters": [{"p": tid, "r": [], "t": "全网热议", "k": "event"} for tid in ids_in]
                    }, "glm-5.3-flash"
                raise AssertionError(f"Unexpected LLM purpose: {purpose}")

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.zhipu_web_search", side_effect=fake_web_search),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=fake_llm_json),
            ):
                stats = run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertEqual(stats["snapshot_id"], bucket)
                self.assertEqual(stats["curated_clusters"], 4)

            # 60s polling idempotency check: zero LLM & zero web_search calls on repeat tick!
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.zhipu_web_search", side_effect=AssertionError("Must not call web_search on idempotent tick")),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=AssertionError("Must not call LLM on idempotent tick")),
            ):
                stats2 = run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertTrue(stats2.get("up_to_date"))

            root_inv = desk.invite("owner_super", "总编", "admin", org="总部")
            with (
                TestClient(app, base_url="https://testserver") as admin_client,
                TestClient(app, base_url="https://testserver") as agent_client,
            ):
                admin_client.post(f"{base}/activate", json={"code": root_inv["code"], "password": "SuperPass88!"}).raise_for_status()
                ag = admin_client.post(
                    f"{base}/members",
                    json={"username": "agent_u1", "display_name": "普通代理人", "role": "agent", "initial_password": "Init888!"},
                ).raise_for_status().json()
                agent_client.post(f"{base}/login", json={"username": "agent_u1", "password": ag["initial_password"]}).raise_for_status()
                agent_client.post(f"{base}/password", json={"new_password": "AgentPass88!", "confirmation": "AgentPass88!"}).raise_for_status()

                self.assertEqual(agent_client.get(f"{base}/hotspot-briefing").status_code, 403)

                with (
                    patch("easel.trends.hotspot_briefing.zhipu_web_search", side_effect=AssertionError("Page GET must NEVER call web_search")),
                    patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=AssertionError("Page GET must NEVER call LLM")),
                ):
                    curated = admin_client.get(
                        f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated", "track": "main"}
                    ).raise_for_status().json()

                    curated_ids = [it["topic_id"] for it in curated["items"]]
                    # 1. Unrelated Porsche (201) & Nailong IP (202) NEVER pollute the Health+Insurance spotlight board!
                    self.assertNotIn(201, curated_ids)
                    self.assertNotIn(202, curated_ids)
                    self.assertEqual(set(curated_ids), {102, 103, 104, 105})

                    # 2. Merged liver-cancer cluster (Weibo #5 high-heat 102 + related Zhihu 101) preserves BOTH Grok's health angle AND adult-insurance angle + event kind + mini_series!
                    self.assertEqual(curated["kind_counts"], {"event": 3, "evergreen": 1})
                    self.assertEqual(curated["trend_meta"]["slots"], 24)
                    liver = next(it for it in curated["items"] if it["topic_id"] == 102)
                    self.assertEqual(liver["content_kind"], "event")
                    self.assertEqual(liver["dynamic_tag"], "疾病早筛与就医")
                    self.assertIn("甲胎蛋白", liver["what_happened"])
                    self.assertEqual([r["topic_id"] for r in liver["related_items"]], [101])
                    self.assertTrue(len(liver["mini_series"]) >= 1)
                    self.assertEqual(liver["mini_series"][0]["platform"], "weibo")
                    self.assertTrue(len(liver["sparkline"]) >= 1)

                    immune = next(it for it in curated["items"] if it["topic_id"] == 104)
                    self.assertEqual(immune["content_kind"], "evergreen")
                    liver_angles = [a["angle"] for a in liver["grok_angles"]]
                    self.assertEqual(len(liver_angles), 2)
                    self.assertTrue(any("B超+AFP" in a for a in liver_angles))
                    self.assertTrue(any("【成人保险】" in a for a in liver_angles))

                    # 3. Insurance-only track switch returns topic 102 directly with its adult-insurance Grok angle & verified background!
                    ins_only = admin_client.get(
                        f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated", "track": "insurance"}
                    ).raise_for_status().json()
                    self.assertEqual([it["topic_id"] for it in ins_only["items"]], [102])
                    self.assertIn("【成人保险】", ins_only["items"][0]["grok_angles"][0]["angle"])
                    self.assertIn("甲胎蛋白", ins_only["items"][0]["what_happened"])

                    # 4. Bare headline 105 triggered has_verified_fact=False anti-hallucination circuit breaker while keeping its Grok angle!
                    milktea = next(it for it in curated["items"] if it["topic_id"] == 105)
                    self.assertEqual(milktea["source_status"], "headline_only")
                    self.assertNotIn("编造内容", milktea["what_happened"])
                    self.assertEqual(len(milktea["grok_angles"]), 1)
                    self.assertIn("隐形添加糖", milktea["grok_angles"][0]["angle"])

    def test_static_hygiene_direct_grok_angles_visible_and_zero_xss(self):
        root = Path(__file__).resolve().parents[1]
        js_text = (root / "easel" / "trends" / "cloud_static" / "hotspot-briefing.js").read_text(encoding="utf-8")
        for forbidden_dom in ("inner" + "HTML", "outer" + "HTML", "insertAdjacent" + "HTML", "/enrich"):
            self.assertNotIn(forbidden_dom, js_text)

        banned_env_word = "\u5185\u7f51"
        for rel in (
            "easel/trends/hotspot_briefing.py",
            "easel/trends/cloud_static/hotspot-briefing.js",
            "easel/trends/cloud_static/hotspot-briefing.css",
            "easel/trends/cloud_static/index.html",
        ):
            content = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn(banned_env_word, content, f"Forbidden env label found in {rel}")

        html_text = (root / "easel" / "trends" / "cloud_static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("沪ICP备2026064807号-1", html_text)
        self.assertIn("hotspot-briefing.js?v=briefing-6", html_text)
        self.assertIn("hotspot-briefing.css?v=briefing-6", html_text)
        self.assertIn("dashboard.js?v=briefing-6", html_text)
        self.assertIn('id="briefing-kind-switch"', html_text)
        self.assertIn('id="briefing-mini-chart"', html_text)
        self.assertNotIn('id="trend-disclosure"', html_text)
        self.assertNotIn("briefing-reveal-angles", html_text)
        self.assertNotIn("briefing-angles-body", html_text)
        self.assertIn('id="topic-angles"', html_text)


if __name__ == "__main__":
    unittest.main()
