import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive, hour_id
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.hotspot_briefing import (
    enrich_topic_cluster,
    filter_fresh_event_snippets,
    should_merge_into_cluster,
)

SHANGHAI = timezone(timedelta(hours=8))


class HotspotBriefingTests(unittest.TestCase):
    def test_event_merge_boundaries_and_hard_vetoes(self):
        # True same-event pairs across platforms
        self.assertTrue(
            should_merge_into_cluster(
                "如何看待 OpenAI 发布 Skydive，AI 操作电脑速度提升 26 倍？",
                "Skydive会成为人类的贾维斯吗",
            )
        )
        self.assertTrue(
            should_merge_into_cluster(
                "研究员实测GPT-6.3仅凭一张碎纸扫描图，20分钟还原碎纸文件",
                "Astra20分钟还原碎纸文件引热议",
            )
        )
        # Province <-> capital city compatibility (武汉 belongs to 湖北)
        self.assertTrue(
            should_merge_into_cluster(
                "湖北武汉暴雪积雪深度突破12月极值",
                "武汉暴雪积雪深度为什么突破12月极值？",
            )
        )

        # Hard Veto 1: Different provinces with identical weather template
        self.assertFalse(
            should_merge_into_cluster(
                "湖南发布雨雪冰冻和暴雪双黄色预警",
                "湖北发布雨雪冰冻和暴雪双黄色预警",
            )
        )
        # Hard Veto 2: Conflicting age numbers
        self.assertFalse(
            should_merge_into_cluster(
                "14岁男孩高烧挂儿科门诊引发讨论",
                "3岁男孩高烧挂儿科门诊引发讨论",
            )
        )
        # Hard Veto 3: Same brand, completely different incidents
        self.assertFalse(
            should_merge_into_cluster(
                "山姆“抗炎三件套”是智商税吗",
                "山姆回应麻薯盒内发现活鼠事件",
            )
        )
        # Hard Veto 3b: Same English tech brand, completely different incidents
        self.assertFalse(
            should_merge_into_cluster(
                "DeepSeek心理医生让我崩溃",
                "DeepSeek发布V4.1-Flash模型在榜单拿下41分",
            )
        )
        # Hard Veto 4: Media framing boilerplate + generic roles
        self.assertFalse(
            should_merge_into_cluster(
                "官方通报女子在医院门口被撞",
                "官方通报女子去医院体检漏诊",
            )
        )

    def test_stale_news_and_off_topic_anchor_hard_drop(self):
        ref_dt = datetime(2026, 12, 16, 12, 0, tzinfo=SHANGHAI)
        # Multi-headline cluster (Any-Headline matching must NOT drop authoritative news matching primary headline)
        headlines = ["珍珠奶茶的珍珠真是塑料做的？谣言", "喝珍珠奶茶会消化不良吗"]
        raw_hits = [
            {
                "title": "2002年央视曝光化妆品珍珠粉造假黑幕",
                "media": "历史档案",
                "content": "部分劣质化妆品假珍珠粉掺入滑石粉。",
                "url": "https://news.example.com/2002/05/pearl.html",
                "publish_date": "2002-05-12",
            },
            {
                "title": "如何鉴别首饰ABS塑料假珍珠与天然淡水珍珠",
                "media": "珠宝百科",
                "content": "塑料珍珠手感较轻，表面镀层易脱落。",
                "url": "https://jewel.example.com/guide",
                "publish_date": "2026-12-10",
            },
            {
                "title": "往年珍珠奶茶抽检合格率通报",
                "media": "地方晚报",
                "content": "现制珍珠奶茶与木薯珍珠抽检结果公布。",
                "url": "https://news.sina.com.cn/c/2021-05-12/doc-ikmxzfmk123.shtml",
                "publish_date": "",
            },
            {
                "title": "辟谣：珍珠奶茶里的珍珠并非塑料，实为木薯淀粉制成",
                "media": "科普中国",
                "content": "针对近期热搜讨论，食品工程专家解释珍珠奶茶中的Q弹口感来自木薯淀粉与食用胶，并非塑料。",
                "url": "https://kepu.example.com/2026/12/milktea-tapioca",
                "publish_date": "2026-12-15",
            },
        ]
        filtered = filter_fresh_event_snippets(raw_hits, headlines, reference_ts=ref_dt.timestamp())
        self.assertEqual(len(filtered), 1)
        self.assertIn("木薯淀粉", filtered[0]["title"])

        # Fresh report referencing historical record in body MUST NOT be falsely dropped when publish_date is fresh
        snow_hits = [
            {
                "title": "湖北5地积雪深度突破12月历史极值",
                "media": "央视新闻",
                "content": "12月16日，湖北武汉等地出现大暴雪，多地积雪深度突破2008年以来12月极值。",
                "url": "https://news.example.com/2026-12-16/snow.html",
                "publish_date": "2026-12-16",
            },
            {
                "title": "湖北暴雪道路结冰预警",
                "media": "旧档案",
                "content": "湖北多地发布暴雪预警。",
                "url": "https://news.example.com/t20210112_9981.html",
                "publish_date": "",
            },
        ]
        snow_filtered = filter_fresh_event_snippets(
            snow_hits, ["湖北5地积雪深度突破12月极值"], reference_ts=ref_dt.timestamp()
        )
        self.assertEqual(len(snow_filtered), 1)
        self.assertEqual(snow_filtered[0]["media"], "央视新闻")

    def test_theme_diversity_folding_cross_cluster_summary_zero_hallucination_and_rbac(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "briefing.sqlite3"
            archive = HotspotArchive(db_path)
            now = datetime(2026, 12, 16, 12, 5, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)

            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", now, now, None, 10),
                )
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "zhihu", "知乎热榜", "直取", "https://www.zhihu.com/hot", "fresh", "collected", now, now, None, 4),
                )

                weibo_entries = [
                    # Same liver cancer event on Weibo (no summary) -> will merge with Zhihu tid=201 (with rich summary)
                    ("w1", 101, 1, "男子肝功能正常却查出肝癌晚期", "https://s.weibo.com/1", ""),
                    # 4 separate regional snow/cold-wave events -> 2 visible + 2 folded under weather_safety
                    ("w2", 102, 2, "河南这场暴雪积雪破纪录了", "https://s.weibo.com/2", ""),
                    ("w3", 103, 3, "湖北发布暴雪冰冻双预警", "https://s.weibo.com/3", ""),
                    ("w4", 104, 5, "湖南发布雨雪冰冻和暴雪预警", "https://s.weibo.com/5", ""),
                    ("w5", 105, 7, "穿羽绒服两层比穿多层更保暖", "https://s.weibo.com/7", ""),
                    # Cryptic bare headline with zero summary and zero web search hits -> must trigger headline_only circuit breaker
                    ("w6", 106, 4, "奶茶界正式迎来超长时代", "https://s.weibo.com/4", ""),
                    # Marketing noise & civil dispute false hits -> filtered out in curated mode
                    ("w7", 107, 6, "超日常美食教程速来get", "https://s.weibo.com/6", ""),
                    ("w8", 108, 8, "男子捡到边牧合拍成网红后原主人起诉索要自媒体收益", "https://s.weibo.com/8", ""),
                ]
                for item_id, tid, rank, title, url, summ in weibo_entries:
                    db.execute(
                        "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                        (bucket, "weibo", item_id, tid, rank, title, url, summ),
                    )

                zhihu_summary = (
                    "42岁陈先生每年单位体检转氨酶和胆红素均在正常范围，近期因右肩隐痛就诊，"
                    "经肝脏超声与甲胎蛋白检查确诊原发性肝癌晚期。肝胆外科医生提醒肝功能正常不代表无肿瘤。"
                )
                db.execute(
                    "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                    (
                        bucket,
                        "zhihu",
                        "z1",
                        201,
                        3,
                        "为什么男子每年体检肝功能正常，却突然查出肝癌晚期？",
                        "https://www.zhihu.com/question/201",
                        zhihu_summary,
                    ),
                )

            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="owner_super")
            desk = EditorialDesk(archive, team_owner_username=settings.team_owner_username)
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"

            root_inv = desk.invite("owner_super", "总编", "admin", org="总部")
            with (
                TestClient(app, base_url="https://testserver") as admin_client,
                TestClient(app, base_url="https://testserver") as agent_client,
            ):
                admin_client.post(
                    f"{base}/activate",
                    json={"code": root_inv["code"], "password": "SuperPass88!"},
                ).raise_for_status()

                ag = admin_client.post(
                    f"{base}/members",
                    json={"username": "agent_u1", "display_name": "普通代理人", "role": "agent", "initial_password": "Init888!"},
                ).raise_for_status().json()
                agent_client.post(f"{base}/login", json={"username": "agent_u1", "password": ag["initial_password"]}).raise_for_status()
                agent_client.post(f"{base}/password", json={"new_password": "AgentPass88!", "confirmation": "AgentPass88!"}).raise_for_status()

                # 1. RBAC: Normal agent MUST receive 403 on briefing endpoints
                self.assertEqual(agent_client.get(f"{base}/hotspot-briefing").status_code, 403)
                self.assertEqual(agent_client.post(f"{base}/hotspot-briefing/101/enrich").status_code, 403)

                # 2. Curated list deduplication, noise removal & theme folding
                res = admin_client.get(f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated"})
                self.assertEqual(res.status_code, 200)
                data = res.json()

                visible_titles = [it["title"] for it in data["items"]]
                self.assertNotIn("超日常美食教程速来get", visible_titles)
                self.assertNotIn("男子捡到边牧合拍成网红后原主人起诉索要自媒体收益", visible_titles)

                # Verify tid=101 (Weibo) and tid=201 (Zhihu) merged into 1 event cluster and shared Zhihu's summary!
                liver_card = next(it for it in data["items"] if 101 in it["member_topic_ids"])
                self.assertIn(201, liver_card["member_topic_ids"])
                self.assertEqual(liver_card["merged_count"], 2)
                self.assertIn("转氨酶", liver_card["what_happened"])
                self.assertGreaterEqual(len(liver_card["platform_headlines"]), 2)

                # Verify weather_safety capped at 2 visible items + 2 folded_peers
                weather_cards = [it for it in data["items"] if it["theme_key"] == "weather_safety"]
                self.assertEqual(len(weather_cards), 2)
                self.assertEqual(len(weather_cards[1]["folded_peers"]), 2)
                self.assertEqual(data["folded_count"], 2)

                # 3. Cross-member enrichment: enriching primary tid=101 uses member tid=201's native summary & writes cache for both
                with patch.dict(os.environ, {"ZHIPU_API_KEY": "", "XAI_API_KEY": ""}, clear=False):
                    enr_liver = admin_client.post(
                        f"{base}/hotspot-briefing/{liver_card['topic_id']}/enrich",
                        json={"snapshot_id": bucket, "hours": 24},
                    ).raise_for_status().json()
                    self.assertEqual(enr_liver["source_status"], "native_summary")
                    self.assertIn("甲胎蛋白", enr_liver["what_happened"])

                # 4. Zero-Hallucination Circuit Breaker: bare headline tid=106 with empty web_search MUST NOT call LLM!
                with (
                    patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key-for-circuit-test"}, clear=False),
                    patch("easel.trends.hotspot_briefing.zhipu_web_search", return_value=[]),
                    patch("easel.trends.hotspot_briefing.call_llm_json") as mocked_llm,
                ):
                    enr_bare = enrich_topic_cluster(desk, 106, snapshot_id=bucket, hours=24, force_refresh=True)
                    mocked_llm.assert_not_called()
                    self.assertEqual(enr_bare["source_status"], "headline_only")
                    self.assertIn("暂未检索到匹配的近期权威报道", enr_bare["what_happened"])

                # 5. Quick Spark Idea Capture contract from huddle pane -> Spark Studio
                spark_resp = admin_client.post(
                    f"{base}/sparks",
                    json={
                        "kind": "idea",
                        "title": "肝功能正常≠肝没问题！体检漏查这2项等于白做",
                        "platform": "小红书",
                        "content_type": "图文",
                        "format": "图文笔记",
                        "source_url": "https://www.zhihu.com/question/201",
                        "directions": ["热点借势"],
                        "hooks": [],
                        "description": f"【关联热点】{liver_card['title']}\n【新闻背景】{enr_liver['what_happened']}",
                        "takeaway": "午会热点切入灵感",
                    },
                )
                self.assertEqual(spark_resp.status_code, 201)
                sparks_list = admin_client.get(f"{base}/sparks").raise_for_status().json()["items"]
                self.assertEqual(sparks_list[0]["title"], "肝功能正常≠肝没问题！体检漏查这2项等于白做")
                self.assertEqual(sparks_list[0]["content_type"], "图文")

    def test_static_xss_and_env_label_hygiene_on_briefing_files(self):
        root = Path(__file__).resolve().parents[1]
        js_file = root / "easel" / "trends" / "cloud_static" / "hotspot-briefing.js"
        js_text = js_file.read_text(encoding="utf-8")
        for forbidden_dom in ("inner" + "HTML", "outer" + "HTML", "insertAdjacent" + "HTML"):
            self.assertNotIn(forbidden_dom, js_text)

        banned_env_word = "\u5185\u7f51"
        for rel in (
            "easel/trends/hotspot_briefing.py",
            "easel/trends/cloud_static/hotspot-briefing.js",
            "easel/trends/cloud_static/hotspot-briefing.css",
            "easel/trends/cloud_static/index.html",
        ):
            content = (root / rel).read_text(encoding="utf-8")
            if rel.endswith(".py"):
                # Allow only the regex escape literal \u5185\u7f51 if present, never raw Chinese env label
                self.assertNotIn(banned_env_word, content, f"Forbidden env label found in {rel}")
            else:
                self.assertNotIn(banned_env_word, content, f"Forbidden env label found in {rel}")

        html_text = (root / "easel" / "trends" / "cloud_static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("沪ICP备2026064807号-1", html_text)
        self.assertIn("hotspot-briefing.js?v=briefing-2", html_text)
        self.assertIn("hotspot-briefing.css?v=briefing-2", html_text)


if __name__ == "__main__":
    unittest.main()
