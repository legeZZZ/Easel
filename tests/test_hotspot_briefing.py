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
    DIGEST_VERSION,
    MAX_DYNAMIC_TAGS_PER_KIND,
    apply_editorial_reviews_to_clusters,
    consolidate_excess_tags_deterministic,
    filter_fresh_event_snippets,
    reconcile_cluster_partition,
    run_hourly_briefing_pipeline,
)
from easel.trends.llm_client import ContentSafetyFilterError, LLMError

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
                if purpose == "hotspot_briefing_editorial":
                    return {
                        "reviews": [
                            {
                                "p": cl["p"],
                                "merge_into": None,
                                "k": cl["k"],
                                "tier": "A",
                                "focus": True,
                            }
                            for cl in user_payload["clusters"]
                        ]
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
        self.assertIn("hotspot-briefing.js?v=briefing-10", html_text)
        self.assertIn("hotspot-briefing.css?v=briefing-10", html_text)
        self.assertIn("curated-topics.js?v=curated-1", html_text)
        self.assertIn("curated-topics.css?v=curated-1", html_text)
        self.assertIn("dashboard.js?v=briefing-10", html_text)
        self.assertIn('id="briefing-kind-switch"', html_text)
        self.assertIn('id="briefing-mini-chart"', html_text)
        self.assertNotIn('id="trend-disclosure"', html_text)
        self.assertNotIn("briefing-reveal-angles", html_text)
        self.assertNotIn("briefing-angles-body", html_text)
        self.assertNotIn("午会已过", js_text)
        self.assertIn('id="topic-angles"', html_text)

    def test_tag_consolidation_bisect_retry_and_anti_degradation_protection(self):
        # 1. Deterministic lexical consolidation caps 25 fragmented tags into <= MAX_DYNAMIC_TAGS_PER_KIND
        fragmented = [
            {"primary_id": i, "related_ids": [], "tag": tg, "kind": "event"}
            for i, tg in enumerate([
                "寒潮防冻与防摔", "寒潮防冻与防摔", "寒潮防滑防摔", "暴雪冰冻防御", "雨雪冰冻防范",
                "疾病早筛与防治", "疾病早筛与防治", "肝癌早筛科普", "肠癌早筛检查",
                "饮食控糖与食安", "饮食控糖与食安", "肉类造假食安", "食品安全监管",
                "医保与养老保障", "养老与税优政策",
                "少儿医疗与防护", "儿童流感防治",
                "睡眠与职场心理",
                "消费与出行安全",
                "文旅娱乐资讯", "篮球赛场动态", "酒店卫生曝光", "网红访华热闻", "赛事管制动态", "医美手术警示",
            ], start=1)
        ]
        consolidated = consolidate_excess_tags_deterministic(fragmented)
        unique_event_tags = {c["tag"] for c in consolidated}
        self.assertLessEqual(len(unique_event_tags), MAX_DYNAMIC_TAGS_PER_KIND)
        # Near-synonyms like 寒潮防滑防摔 -> 寒潮防冻与防摔, 肝癌早筛科普 -> 疾病早筛与防治
        self.assertEqual(consolidated[2]["tag"], "寒潮防冻与防摔")
        self.assertEqual(consolidated[7]["tag"], "疾病早筛与防治")

        # 2. Bisect retry on >16 items timeout + main_ok=False never overwrites previous valid digest
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            desk = EditorialDesk(archive)
            now = datetime(2026, 12, 17, 13, 5, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now + 2))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", now, now, None, 22),
                )
                entries = [
                    (bucket, "weibo", f"w{300+i}", 300 + i, i, f"寒潮降雪测试热点{i}" if i in (1, 18) else f"独立健康测试事件{i}", f"https://s.weibo.com/{300+i}", f"第{i}条原榜自带新闻导语说明核心事件进展与医学提醒细节，超过四十五字免联网检索。")
                    for i in range(1, 21)
                ]
                # Add 2 AI topics so ai_clusters also runs!
                entries.extend([
                    (bucket, "weibo", "w501", 501, 21, "国产大模型发布新推理架构", "https://s.weibo.com/501", "国产大模型发布最新推理架构提升长文本准确率并降低部署门槛。"),
                    (bucket, "weibo", "w502", 502, 22, "AI辅助医学影像早筛落地多家医院", "https://s.weibo.com/502", "人工智能辅助肺结节影像筛查系统在多家三甲医院投入临床使用。"),
                ])
                db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", entries)
                grok_results = [
                    {
                        "topic_id": 300 + i,
                        "direction": "healthy_living",
                        "angle": f"健康切口{i}",
                        "reason": "健康关联",
                        "relevance": 0.85,
                        "evidence": [{"platform": "weibo", "rank": i, "snapshot_id": bucket}],
                    }
                    for i in range(1, 21)
                ] + [
                    {
                        "topic_id": 501,
                        "direction": "ai_content",
                        "angle": "AI架构解读",
                        "reason": "AI热点",
                        "relevance": 0.9,
                        "evidence": [{"platform": "weibo", "rank": 21, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 502,
                        "direction": "ai_content",
                        "angle": "AI医疗落地",
                        "reason": "AI热点",
                        "relevance": 0.9,
                        "evidence": [{"platform": "weibo", "rank": 22, "snapshot_id": bucket}],
                    },
                ]
                db.execute(
                    "INSERT INTO inference_runs VALUES (?,?,?)",
                    ("grok-bisect", now + 1, json.dumps({"run_id": "grok-bisect", "model": "grok", "snapshot_ids": [bucket], "results": grok_results}, ensure_ascii=False)),
                )
                db.execute("INSERT INTO inference_snapshots VALUES (?,?)", ("grok-bisect", bucket))

            def bisect_llm(system_prompt: str, user_payload: dict, *, purpose: str = "", **kwargs):
                if purpose == "hotspot_briefing_profile":
                    t0 = user_payload["headlines"][0]
                    stg = "寒潮防冻与防摔" if "寒潮" in t0 else f"细碎标签{t0[-2:]}"
                    return {
                        "has_verified_fact": True,
                        "content_kind": "event",
                        "suggested_tag": stg,
                        "one_liner": f"{t0}的一句话核实新闻背景摘要事实",
                        "what_happened": f"{t0}的完整前因后果与医院专家提醒细节记录。",
                        "public_focus": "网友高度关注防护措施。",
                    }, "glm-5.3-flash"
                if purpose == "hotspot_briefing_cluster":
                    items = user_payload["hotspots"]
                    # Simulate full 20-item main batch timing out, while <=12-item bisect chunks succeed!
                    if len(items) >= 18:
                        raise LLMError("Simulated 75s gateway timeout on large batch")
                    ids = [it["id"] for it in items]
                    if 301 in ids and 318 in ids:
                        other_ids = [x for x in ids if x not in (301, 318)]
                        return {
                            "taxonomy": ["寒潮防冻与防摔", "碎片类A", "碎片类B", "碎片类C", "碎片类D"],
                            "clusters": [
                                {"p": 301, "r": [318], "t": "寒潮防冻与防摔", "k": "event"},
                                *[{"p": x, "r": [], "t": f"子批标签{x % 6}", "k": "event"} for x in other_ids],
                            ],
                        }, "glm-5.3-flash"
                    return {
                        "taxonomy": ["综合健康A", "综合健康B"],
                        "clusters": [{"p": x, "r": [], "t": f"另批标签{x % 6}", "k": "event"} for x in ids],
                    }, "glm-5.3-flash"
                if purpose == "hotspot_briefing_tag_merge":
                    mapping = {}
                    for entry in user_payload["tags"]:
                        tg = entry["tag"]
                        mapping[tg] = "寒潮防冻与防摔" if "寒潮" in tg else "日常健康防护"
                    return {
                        "taxonomy": ["寒潮防冻与防摔", "日常健康防护"],
                        "mapping": mapping,
                    }, "glm-5.3-flash"
                if purpose == "hotspot_briefing_editorial":
                    return {
                        "reviews": [
                            {
                                "p": cl["p"],
                                "merge_into": None,
                                "k": cl["k"],
                                "tier": "A",
                                "focus": idx < 10,
                            }
                            for idx, cl in enumerate(user_payload["clusters"])
                        ]
                    }, "glm-5.3-flash"
                raise AssertionError(f"Unexpected purpose {purpose}")

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=bisect_llm),
            ):
                res = run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertEqual(res["curated_clusters"], 19)  # 20 items with (301, 318) folded across pre-grouped bisect!

            with archive.connect() as db:
                cur_row = db.execute(
                    "SELECT clusters_json, model FROM desk_ai_window_digests WHERE snapshot_id = ? AND mode = 'curated'",
                    (bucket,),
                ).fetchone()
                parsed_cur = json.loads(cur_row["clusters_json"])
                self.assertEqual(parsed_cur["v"], DIGEST_VERSION)
                self.assertTrue(parsed_cur["main_ok"])
                main_tags = {c["tag"] for c in parsed_cur["main"]}
                self.assertLessEqual(len(main_tags), MAX_DYNAMIC_TAGS_PER_KIND)
                snow_cluster = next(c for c in parsed_cur["main"] if 301 in (c["primary_id"], *c["related_ids"]))
                self.assertEqual(set([snow_cluster["primary_id"], *snow_cluster["related_ids"]]), {301, 318})

            # Now simulate a subsequent re-run where main FAILS completely (both full & bisect fail), while AI succeeds:
            # Verify existing main_ok=True clusters are NEVER overwritten by degraded singletons!
            with archive.connect() as db:
                db.execute(
                    "INSERT INTO inference_runs VALUES (?,?,?)",
                    ("grok-new-tick", time.time() + 10 if False else now + 99999999, json.dumps({"run_id": "grok-new-tick", "model": "grok", "snapshot_ids": [bucket], "results": []}, ensure_ascii=False)),
                )

            def broken_main_llm(system_prompt: str, user_payload: dict, *, purpose: str = "", **kwargs):
                if purpose == "hotspot_briefing_cluster":
                    ids = [it["id"] for it in user_payload["hotspots"]]
                    if any(300 < x < 400 for x in ids):
                        raise LLMError("Complete main cluster outage")
                    return {"clusters": [{"p": x, "r": [], "t": "AI动态", "k": "event"} for x in ids]}, "glm-5.3-flash"
                raise LLMError("Outage")

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=broken_main_llm),
            ):
                run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)

            with archive.connect() as db:
                cur_after = json.loads(
                    db.execute(
                        "SELECT clusters_json FROM desk_ai_window_digests WHERE snapshot_id = ? AND mode = 'curated'",
                        (bucket,),
                    ).fetchone()["clusters_json"]
                )
                self.assertTrue(cur_after["main_ok"])
                self.assertEqual(len(cur_after["main"]), 19)

    def test_event_composite_sorting_carryover_diversification_and_org_reviewed_sink(self):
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

            now = datetime(2026, 12, 17, 12, 5, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)
            old_bucket = bucket - 24 * HOUR  # 24h ago (>= 18h carryover!)

            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (old_bucket, old_bucket + 1, old_bucket + 2))
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now + 2))
                for snap in (old_bucket, bucket):
                    for plat, lbl in (("weibo", "微博热搜"), ("baidu", "百度热搜"), ("toutiao", "头条热榜")):
                        db.execute(
                            "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (snap, plat, lbl, "直取", "https://example.com/", "fresh", "snapshot", snap, snap, None, 10),
                        )

                # Topic 601 appeared 24h ago (carryover event!) and is still #2 on Weibo today
                # Topic 602 is a brand-new 1-platform Weibo #3 food item (tag: 饮食控糖与食安)
                # Topic 603 is a brand-new 1-platform Weibo #4 food item (same tag: 饮食控糖与食安 -> should be diversified!)
                # Topic 604 + 605 is a brand-new 3-platform folded disease event (#4 on Weibo/Baidu/Toutiao -> multi-platform resonance!)
                entries = [
                    (old_bucket, "weibo", "w601_old", 601, 2, "昨日暴雪预警持续生效", "https://s.weibo.com/601", "昨日起寒潮暴雪持续影响交通。"),
                    (bucket, "weibo", "w601", 601, 2, "昨日暴雪预警持续生效", "https://s.weibo.com/601", "昨日起寒潮暴雪持续影响交通。"),
                    (bucket, "weibo", "w602", 602, 3, "网红零食高糖测评引发热议", "https://s.weibo.com/602", "多款网红零食含糖量超标引发控糖讨论。"),
                    (bucket, "weibo", "w603", 603, 4, "现制果茶隐形糖分调查", "https://s.weibo.com/603", "营养科实测果茶含糖量。"),
                    (bucket, "weibo", "w604", 604, 5, "5岁男童流感后突发暴发性心肌炎", "https://s.weibo.com/604", "儿科ICU抢救5岁流感并发暴发性心肌炎患儿，提醒高烧退后精神萎靡立即就医。"),
                    (bucket, "baidu", "b604", 604, 4, "5岁男童流感后突发暴发性心肌炎", "https://www.baidu.com/s?wd=604", "儿科ICU抢救流感心肌炎患儿。"),
                    (bucket, "toutiao", "t605", 605, 5, "医生提醒儿童流感警惕心肌炎信号", "https://www.toutiao.com/605", "儿童流感合并心肌炎早期识别要点。"),
                ]
                db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", entries)

                grok_payload = {
                    "run_id": "grok-sort",
                    "model": "grok",
                    "snapshot_ids": [bucket],
                    "results": [
                        {"topic_id": tid, "direction": "healthy_living", "angle": f"切入点{tid}", "reason": "r", "relevance": 0.9,
                         "evidence": [{"platform": "weibo", "rank": 3, "snapshot_id": bucket}]}
                        for tid in (601, 602, 603, 604, 605)
                    ],
                }
                db.execute("INSERT INTO inference_runs VALUES (?,?,?)", ("grok-sort", now + 1, json.dumps(grok_payload, ensure_ascii=False)))
                db.execute("INSERT INTO inference_snapshots VALUES (?,?)", ("grok-sort", bucket))

                # Seed profiles & v4 digest directly
                for tid, tg, title in (
                    (601, "寒潮防冻与防摔", "昨日暴雪"),
                    (602, "饮食控糖与食安", "网红零食高糖"),
                    (603, "饮食控糖与食安", "果茶糖分"),
                    (604, "少儿医疗与防护", "5岁男童流感心肌炎"),
                    (605, "少儿医疗与防护", "儿童流感心肌炎信号"),
                ):
                    db.execute("""
                        INSERT INTO desk_ai_topic_profiles(
                            topic_id, source_sig, native_summary_len, recheck_count, curated_eligible,
                            content_kind, tracks_json, suggested_tag, one_liner, what_happened, public_focus,
                            multi_angles_json, sources_json, source_status, model, evaluated_at
                        ) VALUES (?, 'sig', 60, 0, 1, 'event', '[]', ?, ?, ?, '', '[]', '[]', 'native_summary', 'glm-5.3-flash', ?)
                    """, (tid, tg, f"{title}摘要", f"{title}详情背景", now))

                digest_v4 = {
                    "v": DIGEST_VERSION,
                    "main_ok": True,
                    "ai_ok": True,
                    "main": [
                        {"primary_id": 601, "related_ids": [], "tag": "寒潮防冻与防摔", "kind": "event"},
                        {"primary_id": 602, "related_ids": [], "tag": "饮食控糖与食安", "kind": "event"},
                        {"primary_id": 603, "related_ids": [], "tag": "饮食控糖与食安", "kind": "event"},
                        {"primary_id": 604, "related_ids": [605], "tag": "少儿医疗与防护", "kind": "event"},
                    ],
                    "ai": [],
                }
                db.execute(
                    "INSERT INTO desk_ai_window_digests VALUES (?, 'curated', ?, 'glm-5.3-flash', ?)",
                    (bucket, json.dumps(digest_v4, ensure_ascii=False), now + 2),
                )

            hq_inv = desk.invite("owner_super", "总部主编", "admin", org="总部")
            sz_inv = desk.invite("sz_admin", "深圳管理员", "admin", org="深圳")
            with (
                TestClient(app, base_url="https://testserver") as hq_client,
                TestClient(app, base_url="https://testserver") as sz_client,
            ):
                hq_client.post(f"{base}/activate", json={"code": hq_inv["code"], "password": "SuperPass88!"}).raise_for_status()
                sz_client.post(f"{base}/activate", json={"code": sz_inv["code"], "password": "SzAdminPass88!"}).raise_for_status()

                data = hq_client.get(
                    f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated", "track": "main"}
                ).raise_for_status().json()
                items = data["items"]
                ordered_tids = [it["topic_id"] for it in items]

                # 1. Brand-new 3-platform folded child myocarditis event (604+605) MUST outrank 1-platform food items & 24h carryover snowstorm (601)!
                self.assertEqual(ordered_tids[0], 604)
                self.assertEqual(items[0]["platform_count"], 3)
                self.assertFalse(items[0]["is_carryover"])

                # 2. 24h-old snowstorm (601) is flagged is_carryover=True and demoted behind fresh events despite Weibo #2!
                snow_item = next(it for it in items if it["topic_id"] == 601)
                self.assertTrue(snow_item["is_carryover"])
                self.assertEqual(snow_item["carryover_status"], "carryover")
                self.assertGreater(ordered_tids.index(601), ordered_tids.index(602))

                # 3. Anti-clumping: the two '饮食控糖与食安' items (602, 603) are interleaved cleanly if another viable tag exists
                self.assertEqual(set(ordered_tids), {601, 602, 603, 604})

    def test_editorial_gatekeeper_merges_cross_chunk_filters_x_locks_c_and_protects_a_gems(self):
        # 1. Union-Find cross-chunk merge + cycle resistance + strict X-tier isolation
        base_clusters = [
            {"primary_id": 701, "related_ids": [702], "tag": "冰雪寒潮防护", "kind": "event"},
            {"primary_id": 703, "related_ids": [], "tag": "寒潮降雪预警", "kind": "event"},
            {"primary_id": 704, "related_ids": [], "tag": "儿童家庭安全", "kind": "event"},
            {"primary_id": 705, "related_ids": [], "tag": "生活防烫常识", "kind": "event"},
        ]
        heat_map = {701: 12.0, 702: 9.0, 703: 14.0, 704: 8.0, 705: 2.0}
        ver_map = {701: True, 702: True, 703: True, 704: True, 705: True}
        reviews = [
            # 701 and 703 point to each other (2-cycle!) AND 703 points to 702 (a related_id!) -> must merge cleanly without loop!
            {"p": 701, "merge_into": 703, "k": "event", "tier": "A", "focus": True},
            {"p": 703, "merge_into": 702, "k": "event", "tier": "A", "focus": False},
            # 704 is X (missing child tragedy) trying to merge_into 701 -> MUST be rejected so X never pollutes 701!
            {"p": 704, "merge_into": 701, "k": "event", "tier": "X", "focus": True},
            # 705 refined from event -> evergreen
            {"p": 705, "merge_into": None, "k": "evergreen", "tier": "A", "focus": True},
        ]
        refined = apply_editorial_reviews_to_clusters(base_clusters, reviews, heat_by_tid=heat_map, verified_by_tid=ver_map)
        all_ids = [t for c in refined for t in (c["primary_id"], *c["related_ids"])]
        self.assertEqual(sorted(all_ids), [701, 702, 703, 704, 705])
        self.assertEqual(len(refined), 3)
        snow = next(c for c in refined if 701 in (c["primary_id"], *c["related_ids"]))
        self.assertEqual(set([snow["primary_id"], *snow["related_ids"]]), {701, 702, 703})
        self.assertEqual(snow["tier"], "A")
        self.assertTrue(snow["focus"])
        tragedy = next(c for c in refined if c["primary_id"] == 704)
        self.assertEqual(tragedy["tier"], "X")
        self.assertFalse(tragedy["focus"])
        scald = next(c for c in refined if c["primary_id"] == 705)
        self.assertEqual(scald["kind"], "evergreen")

        # 2. End-to-end API projection: X never resurrects via residual_tids, C locked to is_focus=False, in-board carryover A gem protected in is_focus=True, plus half-pipeline Stage-2.5 retry!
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

            now = datetime(2026, 12, 18, 9, 5, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)
            old_bucket = bucket - 22 * HOUR

            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (old_bucket, old_bucket + 1, old_bucket + 2))
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now + 2))
                for snap in (old_bucket, bucket):
                    db.execute(
                        "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (snap, "weibo", "微博热搜", "直取", "https://s.weibo.com/", "fresh", "snapshot", snap, snap, None, 15),
                    )
                # 801: 22h-old carryover A-tier gem still on board at #30 (个人养老金1.2万额度将清零)
                # 802..806: 5 fresh A-tier medical/food-safety events
                # 807: fresh high-rank C-tier literal false-positive (京沪考研考生须摘眼镜检查)
                # 808: X-tier tragedy (广东3岁女童失联超6日)
                # 809: dead off-board B-tier from 22h ago at rank #29 (heat ~ 0.1)
                entries = [
                    (old_bucket, "weibo", "w801_o", 801, 10, "个人养老金1.2万额度将清零", "https://s.weibo.com/801", "年底前缴存个人养老金可享1.2万元税前扣除。"),
                    (bucket, "weibo", "w801", 801, 30, "个人养老金1.2万额度将清零", "https://s.weibo.com/801", "年底前缴存个人养老金可享1.2万元税前扣除。"),
                    (bucket, "weibo", "w802", 802, 2, "京沪考研考生须摘眼镜检查", "https://s.weibo.com/802", "考研安检严防智能眼镜拍摄作弊，入场须摘眼镜核验。"),
                    (bucket, "weibo", "w803", 803, 3, "广东一3岁女童失联超6日", "https://s.weibo.com/803", "警方与救援队持续搜寻失联女童。"),
                    (old_bucket, "weibo", "w809_o", 809, 29, "某公司实行每周4.5天工作制", "https://s.weibo.com/809", "某企业试行周五下午弹性休假制度引发职场讨论。"),
                ]
                for idx_a, tid_a in enumerate((804, 805, 806, 807, 808), start=4):
                    entries.append((bucket, "weibo", f"w{tid_a}", tid_a, idx_a, f"核心医疗食安热点{tid_a}", f"https://s.weibo.com/{tid_a}", f"第{tid_a}号临床医学与食品安全权威通报详情超过四十五字直接采信。"))
                db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", entries)

                grok_res = [
                    {
                        "topic_id": tid,
                        "direction": "health_insurance" if tid == 801 else "healthy_living",
                        "category": "新政解读" if tid == 801 else None,
                        "angle": f"切口{tid}",
                        "reason": "r",
                        "relevance": 0.92,
                        "evidence": [{"platform": "weibo", "rank": 5, "snapshot_id": bucket}],
                    }
                    for tid in (801, 802, 803, 804, 805, 806, 807, 808, 809)
                ]
                db.execute("INSERT INTO inference_runs VALUES (?,?,?)", ("grok-g", now + 1, json.dumps({"run_id": "grok-g", "model": "grok", "snapshot_ids": [bucket], "results": grok_res}, ensure_ascii=False)))
                db.execute("INSERT INTO inference_snapshots VALUES (?,?)", ("grok-g", bucket))

            stage25_attempts = {"n": 0}
            cluster_calls = {"n": 0}

            def gate_llm(system_prompt: str, user_payload: dict, *, purpose: str = "", **kwargs):
                if purpose == "hotspot_briefing_profile":
                    t0 = user_payload["headlines"][0]
                    return {
                        "has_verified_fact": True,
                        "content_kind": "event",
                        "suggested_tag": "医保与养老保障" if "养老金" in t0 else "疾病早筛与食安",
                        "one_liner": f"{t0}的一句话核实新闻事实背景",
                        "what_happened": f"{t0}的完整核实新闻事实来龙去脉与专家结论。",
                        "public_focus": "网友热议。",
                    }, "glm-5.3-flash"
                if purpose == "hotspot_briefing_cluster":
                    ids = [it["id"] for it in user_payload["hotspots"]]
                    if "健康 & 健康险热点候选" in system_prompt:
                        cluster_calls["n"] += 1
                    return {
                        "taxonomy": ["医保与养老保障", "疾病早筛与食安", "职场与社会"],
                        "clusters": [{"p": x, "r": [], "t": "医保与养老保障" if x == 801 else "疾病早筛与食安", "k": "event"} for x in ids],
                    }, "glm-5.3-flash"
                if purpose == "hotspot_briefing_editorial":
                    stage25_attempts["n"] += 1
                    if stage25_attempts["n"] <= 2:
                        raise LLMError("Transient Stage-2.5 timeout on both medium and low attempts of Run 1")
                    revs = []
                    for cl in user_payload["clusters"]:
                        pid = cl["p"]
                        if pid == 803:
                            revs.append({"p": pid, "merge_into": None, "k": "event", "tier": "X", "focus": False})
                        elif pid == 802:
                            revs.append({"p": pid, "merge_into": None, "k": "event", "tier": "C", "focus": False})
                        elif pid == 809:
                            revs.append({"p": pid, "merge_into": None, "k": "event", "tier": "B", "focus": False})
                        else:
                            revs.append({"p": pid, "merge_into": None, "k": "event", "tier": "A", "focus": True})
                    return {"reviews": revs}, "glm-5.3-flash"
                raise AssertionError(f"Unexpected purpose {purpose}")

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=gate_llm),
            ):
                # Run 1: Stage-2 succeeds, Stage-2.5 fails -> main_cluster_ok=True, main_editorial_ok=False
                run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertEqual(cluster_calls["n"], 1)
                # Backdate created_at past 600s cooldown -> Run 2 must reuse Stage-2 clusters (cluster_calls stays 1!) and only retry Stage-2.5!
                with desk.write() as db:
                    db.execute("UPDATE desk_ai_window_digests SET created_at = created_at - 700 WHERE snapshot_id = ?", (bucket,))
                run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertEqual(cluster_calls["n"], 1)
                self.assertEqual(stage25_attempts["n"], 3)

            inv = desk.invite("owner_super", "总编", "admin", org="总部")
            with TestClient(app, base_url="https://testserver") as client:
                client.post(f"{base}/activate", json={"code": inv["code"], "password": "SuperPass88!"}).raise_for_status()
                resp = client.get(
                    f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated", "track": "main"}
                ).raise_for_status().json()

                ret_ids = [it["topic_id"] for it in resp["items"]]
                # X tragedy (803) MUST NOT appear or resurrect via residual_tids!
                self.assertNotIn(803, ret_ids)
                # C false-positive (802: 考研摘眼镜) and dead off-board B (809) MUST be secondary (is_focus=False)!
                focus_ids = [it["topic_id"] for it in resp["items"] if it["is_focus"]]
                secondary_ids = [it["topic_id"] for it in resp["items"] if not it["is_focus"]]
                self.assertIn(801, focus_ids)       # Carryover in-board A gem (个人养老金清零) protected in Focus!
                self.assertNotIn(802, focus_ids)    # 考研摘眼镜 blocked from Focus!
                self.assertIn(802, secondary_ids)
                self.assertIn(809, secondary_ids)
                self.assertEqual(resp["focus_counts"]["event"], len(focus_ids))
                self.assertEqual(resp["secondary_counts"]["event"], len(secondary_ids))


if __name__ == "__main__":
    unittest.main()
