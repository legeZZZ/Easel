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
    ensure_hotspot_briefing_schema,
    filter_fresh_event_snippets,
    load_window_briefing_sql_only,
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
            101: "食品安全曝光",
            102: "食品安全曝光",
            103: "营养与消费辟谣",
            104: "热榜新词",
            105: "体检与肿瘤早筛",
        }
        # Simulate buggy LLM output:
        # - Hallucinates id=999
        # - Duplicates id=102 across two clusters
        # - Picks low-heat unverified id=104 as primary over high-heat verified id=105
        # - Completely forgets to output id=103!
        raw_llm_clusters = [
            {"primary_id": 101, "related_ids": [102, 999], "tag": "#食品安全曝光#"},
            {"primary_id": 102, "related_ids": [], "tag": "重复簇应被消解"},
            {"primary_id": 104, "related_ids": [105], "tag": "【体检与肿瘤早筛】"},
        ]
        reconciled = reconcile_cluster_partition(raw_llm_clusters, universe, heat, verified, fallback_tags)

        # Verify Exact Partition: every universe ID appears ONCE and ONLY ONCE, zero 999
        seen_all = []
        for c in reconciled:
            seen_all.append(c["primary_id"])
            seen_all.extend(c["related_ids"])
        self.assertEqual(sorted(seen_all), sorted(universe))
        self.assertEqual(len(seen_all), len(universe))

        # 103 was never lost -> recovered as standalone cluster with its own dynamic tag!
        c_103 = next(c for c in reconciled if c["primary_id"] == 103)
        self.assertEqual(c_103["related_ids"], [])
        self.assertEqual(c_103["tag"], "营养与消费辟谣")

        # 105 (verified) promoted over 104 (unverified lower-heat)
        c_105 = next(c for c in reconciled if 105 in (c["primary_id"], *c["related_ids"]))
        self.assertEqual(c_105["primary_id"], 105)
        self.assertEqual(c_105["related_ids"], [104])
        self.assertEqual(c_105["tag"], "体检与肿瘤早筛")

    def test_temporal_freshness_drops_stale_archives_but_preserves_fresh_historical_comparisons(self):
        ref_dt = datetime(2026, 12, 16, 12, 0, tzinfo=SHANGHAI)
        raw_hits = [
            {
                "title": "2002年央视曝光假珍珠粉黑幕",
                "media": "旧档案",
                "content": "部分劣质化妆品掺入滑石粉。",
                "url": "https://news.example.com/2002/05/pearl.html",
                "publish_date": "2002-05-12",
            },
            {
                "title": "往年抽检合格率通报",
                "media": "地方晚报",
                "content": "抽检结果公布。",
                "url": "https://news.sina.com.cn/c/2021-05-12/doc-ikmxzfmk123.shtml",
                "publish_date": "",
            },
            {
                "title": "历史预警归档",
                "media": "旧闻网",
                "content": "多地发布预警。",
                "url": "https://news.example.com/t20210112_9981.html",
                "publish_date": "",
            },
            {
                "title": "湖北5地积雪深度突破12月历史极值",
                "media": "央视新闻",
                "content": "12月16日，湖北武汉等地出现大暴雪，多地积雪深度突破1961年以来12月极值。",
                "url": "https://news.example.com/2026-12-16/snow.html",
                "publish_date": "2026-12-16",
            },
        ]
        filtered = filter_fresh_event_snippets(raw_hits, ["湖北5地积雪深度突破12月极值"], reference_ts=ref_dt.timestamp())
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["media"], "央视新闻")

    def test_pure_backend_ai_pipeline_zero_page_llm_dynamic_tags_and_grace_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "ai_briefing.sqlite3"
            archive = HotspotArchive(db_path)
            now = datetime(2026, 12, 16, 12, 5, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)

            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", now, now, None, 7),
                )
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "zhihu", "知乎热榜", "直取", "https://www.zhihu.com/hot", "fresh", "collected", now, now, None, 2),
                )

                weibo_rows = [
                    # Event chain A (pork safety: 2 related entries that share almost zero literal characters!)
                    ("w1", 101, 1, "媒体四问濒死病猪宰销事件", "https://s.weibo.com/1", ""),
                    ("w2", 102, 5, "哈尔滨红肠直播间紧急晒肉源", "https://s.weibo.com/5", ""),
                    # Independent food topic B (must NOT be folded under pork safety!)
                    ("w3", 103, 3, "山姆抗炎三件套是智商税吗", "https://s.weibo.com/3", ""),
                    # Independent medical topic C (previously mis-tagged as weather due to old anchor "预警"!)
                    ("w4", 104, 4, "这些症状可能是免疫系统在报警", "https://s.weibo.com/4", ""),
                    # Pure trivia topic D (previously mis-tagged as workplace mental health due to old anchor "焦虑"!)
                    ("w5", 105, 6, "1米48妈妈带1米72女儿打针被当小孩", "https://s.weibo.com/6", ""),
                    # Bare cryptic headline E where web search returns off-topic mismatch -> must trigger has_verified_fact=False circuit breaker
                    ("w6", 106, 8, "奶茶界正式迎来超长时代", "https://s.weibo.com/8", ""),
                    # Sensitive topic F triggering Zhipu 1301 ContentSafetyFilterError -> must be isolated cleanly
                    ("w7", 107, 12, "敏感突发争议词条", "https://s.weibo.com/12", ""),
                ]
                for item_id, tid, rank, title, url, summ in weibo_rows:
                    db.execute(
                        "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                        (bucket, "weibo", item_id, tid, rank, title, url, summ),
                    )

                db.execute(
                    "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                    (
                        bucket,
                        "zhihu",
                        "z1",
                        101,
                        2,
                        "如何看待哈尔滨定点屠宰场被曝收购濒死病猪并开具合格证流入市场？",
                        "https://www.zhihu.com/question/101",
                        "央视记者暗访发现哈尔滨某定点屠宰场收购濒死病猪，加盖检疫印章流入多地市场，当地已成立联合调查组彻查。",
                    ),
                )

            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="owner_super")
            desk = EditorialDesk(archive, team_owner_username=settings.team_owner_username)
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"

            def fake_web_search(query: str, **kwargs):
                if "红肠" in query:
                    return [{
                        "title": "受问题猪肉报道波及，哈尔滨多家红肠直播间现场晒检疫票据自证肉源",
                        "media": "极目新闻",
                        "content": "濒死病猪宰销曝光次日，多家本地红肠品牌在直播间主动展示生猪屠宰检疫合格证明回应消费者担忧。",
                        "url": "https://news.example.com/2026-12-16/sausage.html",
                        "publish_date": "2026-12-16",
                    }]
                if "山姆" in query:
                    return [{
                        "title": "营养师测评山姆网红抗炎三件套：天然食材有益但非神药",
                        "media": "生命时报",
                        "content": "近期社交平台热捧野生蓝莓、三文鱼和特级初榨橄榄油为山姆抗炎三件套，临床营养专家指出均衡饮食比单买网红爆品更重要。",
                        "url": "https://news.example.com/2026-12-16/sams.html",
                        "publish_date": "2026-12-16",
                    }]
                if "免疫系统" in query:
                    return [{
                        "title": "风湿免疫科医生提醒：反复口腔溃疡、莫名低烧等5个信号警惕免疫系统异常",
                        "media": "人民日报健康",
                        "content": "医生指出经常疲劳、伤口愈合慢、反复口腔溃疡可能是免疫功能紊乱信号，免疫力并非越强越好。",
                        "url": "https://news.example.com/2026-12-16/immune.html",
                        "publish_date": "2026-12-16",
                    }]
                if "1米48妈妈" in query:
                    return [{
                        "title": "1米48宝妈带1米72女儿去医院打针，医生误把女儿当家长引网友逗乐",
                        "media": "都市快报",
                        "content": "妈妈身材娇小穿休闲装，14岁女儿身高1米72，护士核对信息时闹出乌龙。",
                        "url": "https://news.example.com/2026-12-16/mom.html",
                        "publish_date": "2026-12-16",
                    }]
                if "奶茶" in query:
                    # Off-topic unrelated result to test AI has_verified_fact=False circuit breaker
                    return [{
                        "title": "长跑马拉松补给站饮水指南",
                        "media": "体育周报",
                        "content": "冬季马拉松每5公里设置饮水点。",
                        "url": "https://news.example.com/2026-12-16/run.html",
                        "publish_date": "2026-12-16",
                    }]
                return []

            def fake_llm_json(system_prompt: str, user_payload: dict, **kwargs):
                purpose = kwargs.get("purpose", "")
                if "profile" in purpose or "bare_classify" in purpose:
                    title = user_payload.get("primary_title", "")
                    if "敏感突发" in title:
                        raise ContentSafetyFilterError("1301 content safety filter")
                    if "濒死病猪" in title:
                        return {
                            "has_verified_fact": True,
                            "curated_eligible": True,
                            "tracks": ["health"],
                            "suggested_tag": "食品安全曝光",
                            "one_liner": "哈尔滨一定点屠宰场被曝收购濒死病猪盖章外流，官方已成立调查组彻查",
                            "what_happened": "媒体暗访曝光哈尔滨某定点屠宰场违规收购濒死病猪并开具检疫合格证流入市场，当地多部门已联合立案彻查。",
                            "public_focus": "问题猪肉流向了哪些菜场和加工厂、日常买肉怎么辨别死猪肉成为评论区最大焦虑点。",
                            "multi_angles": [
                                {"role": "买菜避坑指南", "title": "菜场挑猪肉看哪3处颜色弹性？避开问题肉", "rationale": "家庭采购高频刚需"},
                                {"role": "厨房食安科普", "title": "冰箱囤肉别直接下锅！生熟分开防交叉感染", "rationale": "居家下厨安全规范"},
                            ],
                        }, "glm-5.3-flash"
                    if "红肠直播间" in title:
                        return {
                            "has_verified_fact": True,
                            "curated_eligible": True,
                            "tracks": ["health"],
                            "suggested_tag": "食品安全曝光",
                            "one_liner": "受濒死病猪事件波及，多家哈尔滨红肠直播间紧急晒检疫票据自证肉源",
                            "what_happened": "问题猪肉事件曝光后，消费者涌入本地肉制品直播间追问原料，多家红肠品牌现场展示检疫单据回应。",
                            "public_focus": "网友热议加工肉制品配料与原料溯源怎么看才放心。",
                            "multi_angles": [
                                {"role": "配料表解读", "title": "买香肠火腿先翻背面看这2行！肉源等级一眼清", "rationale": "超市选购实用标尺"},
                                {"role": "加工肉摄入建议", "title": "家里爱吃红肠腊味？搭配这2类果蔬减轻代谢负担", "rationale": "家庭餐桌平衡技巧"},
                            ],
                        }, "glm-5.3-flash"
                    if "山姆" in title:
                        return {
                            "has_verified_fact": True,
                            "curated_eligible": True,
                            "tracks": ["health"],
                            "suggested_tag": "营养与消费辟谣",
                            "one_liner": "蓝莓、三文鱼、橄榄油被捧为山姆抗炎三件套，营养师称有益但非神药",
                            "what_happened": "社交平台热炒山姆抗炎三件套引发抢购，临床营养专家指出天然食材确含抗炎成分，但单靠网红爆品无法抵消熬夜高糖饮食。",
                            "public_focus": "高价网红健康食材到底是真管用还是中产智商税引发两派争论。",
                            "multi_angles": [
                                {"role": "平替食养方案", "title": "不用花大几百抢抗炎三件套！菜场3样平替一样管用", "rationale": "高性价比反焦虑食养"},
                                {"role": "抗炎误区纠偏", "title": "一边吃抗炎蓝莓一边喝奶茶熬夜？这3件事才真促炎", "rationale": "反常识生活习惯纠偏"},
                            ],
                        }, "glm-5.3-flash"
                    if "免疫系统" in title:
                        return {
                            "has_verified_fact": True,
                            "curated_eligible": True,
                            "tracks": ["health"],
                            "suggested_tag": "疾病与身体信号",
                            "one_liner": "风湿免疫科医生提示反复口腔溃疡、莫名低烧等5种迹象警惕免疫功能紊乱",
                            "what_happened": "医生科普反复溃疡、伤口难愈、持续疲乏可能是免疫系统异常信号，并提醒免疫力讲求平衡而非盲目进补。",
                            "public_focus": "很多打工人对号入座自己常年口腔溃疡和疲惫，关心该挂什么科检查。",
                            "multi_angles": [
                                {"role": "身体信号自查", "title": "总长口腔溃疡还睡不醒？别乱吃补品先对这5个信号", "rationale": "纠偏盲目补免疫力误区"},
                                {"role": "就医检查实操", "title": "怀疑免疫力出问题去医院挂啥科？先认准这2项基础排查", "rationale": "清晰挂号指引高收藏"},
                            ],
                        }, "glm-5.3-flash"
                    if "1米48妈妈" in title:
                        # Pure harmless hospital confusion trivia -> AI accurately rejects from curated huddle!
                        return {
                            "has_verified_fact": True,
                            "curated_eligible": False,
                            "tracks": [],
                            "suggested_tag": "民生生活趣闻",
                            "one_liner": "1米48娇小宝妈带1米72女儿打针被护士误认成小孩，身高反差逗乐网友",
                            "what_happened": "一位身高1米48的妈妈陪14岁1米72的女儿去医院打针，医护核对时误把女儿当家长。",
                            "public_focus": "评论区都在晒自家最萌身高差趣事。",
                            "multi_angles": [],
                        }, "glm-5.3-flash"
                    if "奶茶" in title:
                        # Mismatched search hit -> AI honestly sets has_verified_fact=False!
                        return {
                            "has_verified_fact": False,
                            "curated_eligible": True,
                            "tracks": ["health"],
                            "suggested_tag": "营养与消费辟谣",
                            "one_liner": "编造的内容应当被熔断丢弃",
                            "what_happened": "编造的内容应当被熔断丢弃",
                            "public_focus": "现制茶饮分量与含糖量讨论",
                            "multi_angles": [
                                {"role": "控糖点单攻略", "title": "点超大杯奶茶怎么选不爆糖？记住这2个基底替换法", "rationale": "高频点单减糖技巧"},
                                {"role": "咖啡因提醒", "title": "下午喝大杯奶茶晚上睁眼到天亮？茶底咖啡因对照表", "rationale": "防失眠实用参照"},
                            ],
                        }, "glm-5.3-flash"

                if purpose == "hotspot_briefing_cluster":
                    ids_in = [item["id"] for item in user_payload["hotspots"]]
                    # Verify safety_filtered tid=107 was isolated BEFORE global clustering prompt!
                    self.assertNotIn(107, ids_in)
                    if 105 not in ids_in:
                        # Curated pool clustering: merge 101 + 102 (same pork event chain!), keep 103, 104, 106 standalone!
                        return {
                            "clusters": [
                                {"primary_id": 101, "related_ids": [102], "tag": "食品安全与消费"},
                                {"primary_id": 103, "related_ids": [], "tag": "食品安全与消费"},
                                {"primary_id": 104, "related_ids": [], "tag": "疾病与身体信号"},
                                {"primary_id": 106, "related_ids": [], "tag": "食品安全与消费"},
                            ]
                        }, "glm-5.3-flash"
                    # Raw top clustering
                    return {
                        "clusters": [
                            {"primary_id": 101, "related_ids": [102], "tag": "食品安全与消费"},
                            {"primary_id": 103, "related_ids": [], "tag": "食品安全与消费"},
                            {"primary_id": 104, "related_ids": [], "tag": "疾病与身体信号"},
                            {"primary_id": 105, "related_ids": [], "tag": "民生生活趣闻"},
                            {"primary_id": 106, "related_ids": [], "tag": "食品安全与消费"},
                        ]
                    }, "glm-5.3-flash"
                raise AssertionError(f"Unexpected LLM call purpose: {purpose}")

            # Step A: Run hourly background AI pipeline ONCE
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.zhipu_web_search", side_effect=fake_web_search),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=fake_llm_json),
            ):
                stats = run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertEqual(stats["snapshot_id"], bucket)
                self.assertEqual(stats["curated_clusters"], 4)

            # [B-NEW-1] 60s polling idempotency test: re-running pipeline on same snapshot MUST make ZERO web_search & ZERO LLM calls!
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_briefing.zhipu_web_search", side_effect=AssertionError("Idempotent tick must NOT call web_search!")),
                patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=AssertionError("Idempotent tick must NOT call LLM!")),
            ):
                stats2 = run_hourly_briefing_pipeline(desk, target_snapshot_id=bucket)
                self.assertTrue(stats2.get("up_to_date"))
                self.assertEqual(stats2["triaged"], 0)
                self.assertEqual(stats2["profiled"], 0)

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

                # 1. RBAC: Normal agent gets 403, and legacy page-level /enrich endpoint is completely gone (404/405)!
                self.assertEqual(agent_client.get(f"{base}/hotspot-briefing").status_code, 403)
                self.assertIn(admin_client.post(f"{base}/hotspot-briefing/101/enrich").status_code, (404, 405))

                # 2. ZERO page-level LLM or WebSearch calls during GET requests!
                with (
                    patch("easel.trends.hotspot_briefing.zhipu_web_search", side_effect=AssertionError("Page GET must NEVER call web_search!")),
                    patch("easel.trends.hotspot_briefing.call_llm_json", side_effect=AssertionError("Page GET must NEVER call LLM!")),
                ):
                    curated = admin_client.get(
                        f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated"}
                    ).raise_for_status().json()

                    # Trivia topic 105 ("1米48妈妈带1米72女儿打针被当小孩") & safety_filtered 107 are cleanly excluded from curated!
                    curated_ids = [it["topic_id"] for it in curated["items"]]
                    self.assertNotIn(105, curated_ids)
                    self.assertNotIn(107, curated_ids)

                    # Same-event pork entries (101 + 102) are merged into 1 cluster with related_items=[102]
                    pork_cluster = next(it for it in curated["items"] if it["topic_id"] == 101)
                    self.assertEqual([r["topic_id"] for r in pork_cluster["related_items"]], [102])
                    self.assertIn("检疫票据", pork_cluster["related_items"][0]["one_liner"])

                    # Independent topics sharing the same dynamic tag "食品安全与消费" (101, 103, 106) are ALL top-level visible!
                    self.assertIn(103, curated_ids)
                    self.assertIn(106, curated_ids)

                    # Immune system topic 104 has accurate AI dynamic tag "疾病与身体信号" (never weather!)
                    immune_card = next(it for it in curated["items"] if it["topic_id"] == 104)
                    self.assertEqual(immune_card["dynamic_tag"], "疾病与身体信号")
                    self.assertIn("反复溃疡", immune_card["what_happened"])
                    self.assertIn("口腔溃疡", immune_card["one_liner"])

                    # Bare headline 106 with has_verified_fact=False triggered anti-hallucination circuit breaker & stripped mismatched URLs
                    milktea_card = next(it for it in curated["items"] if it["topic_id"] == 106)
                    self.assertEqual(milktea_card["source_status"], "headline_only")
                    self.assertNotIn("编造的内容", milktea_card["what_happened"])
                    self.assertEqual(milktea_card["sources"], [])

                    # Raw Top 30 ignores track filter and includes trivia 105 with its accurate "民生生活趣闻" tag
                    raw_top = admin_client.get(
                        f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "raw_top", "track": "ai"}
                    ).raise_for_status().json()
                    mom_card = next(it for it in raw_top["items"] if it["topic_id"] == 105)
                    self.assertEqual(mom_card["dynamic_tag"], "民生生活趣闻")

                    # [B-1] Grace fallback test: simulate next hour snapshot (bucket + HOUR) captured BEFORE background pipeline finishes
                    next_bucket = bucket + HOUR
                    with archive.connect() as db:
                        db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (next_bucket, now + HOUR, now + HOUR))
                        db.execute(
                            "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (next_bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", now + HOUR, now + HOUR, None, 1),
                        )
                        db.execute(
                            "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                            (next_bucket, "weibo", "w_new", 901, 1, "刚抓入尚未跑流水线的新热搜", "https://s.weibo.com/901", ""),
                        )
                    grace = admin_client.get(
                        f"{base}/hotspot-briefing", params={"snapshot_id": next_bucket, "hours": 24, "mode": "curated"}
                    ).raise_for_status().json()
                    self.assertEqual(grace["snapshot_id"], next_bucket)
                    self.assertEqual(grace["effective_snapshot_id"], bucket)
                    self.assertEqual(len(grace["items"]), 4)

    def test_static_zero_hardcode_xss_and_env_label_hygiene(self):
        root = Path(__file__).resolve().parents[1]
        py_text = (root / "easel" / "trends" / "hotspot_briefing.py").read_text(encoding="utf-8")
        # Verify hardcoded regex/region/cap tables are completely gone
        for banned_hardcode in ("THEME_DEFS", "_REGION_GROUPS", "MAX_VISIBLE_PER_THEME", "should_merge_into_cluster", "desk_ai_evaluated_topics"):
            self.assertNotIn(banned_hardcode, py_text)

        js_text = (root / "easel" / "trends" / "cloud_static" / "hotspot-briefing.js").read_text(encoding="utf-8")
        for forbidden_dom in ("inner" + "HTML", "outer" + "HTML", "insertAdjacent" + "HTML", "/enrich"):
            self.assertNotIn(forbidden_dom, js_text)

        banned_env_word = "\u5185\u7f51"
        for rel in (
            "easel/trends/hotspot_briefing.py",
            "easel/trends/cloud_static/hotspot-briefing.js",
            "easel/trends/cloud_static/hotspot-briefing.css",
            "easel/trends/cloud_static/index.html",
            "deploy/hotspots/AGENTS.md",
        ):
            content = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn(banned_env_word, content, f"Forbidden env label found in {rel}")

        html_text = (root / "easel" / "trends" / "cloud_static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("沪ICP备2026064807号-1", html_text)
        self.assertIn("hotspot-briefing.js?v=briefing-4", html_text)
        self.assertIn("hotspot-briefing.css?v=briefing-4", html_text)
        self.assertNotIn("briefing-refresh-btn", html_text)

    def test_curated_24h_pool_aligns_across_track_filters_without_unclustered_residuals(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "pool.sqlite3")
            desk = EditorialDesk(archive)
            bucket = 1797433200
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, bucket, bucket + 5))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", bucket, bucket, None, 10),
                )
                entries = [
                    (601, 1, "大模型A发布", '["ai"]', "碎标签AI1"),
                    (602, 2, "大模型B发布", '["ai"]', "碎标签AI2"),
                    (603, 3, "大模型C发布", '["ai"]', "碎标签AI3"),
                    (604, 4, "男子肝功能检查正常却查出肝癌晚期", '["health"]', "碎标签肝癌1"),
                    (605, 5, "男子肝功能正常却查出肝癌晚期", '["health"]', "碎标签肝癌2"),
                    (606, 6, "池外尾项不应混入主赛道引发碎标签", '["health"]', "未收敛碎标签尾项"),
                ]
                for tid, rnk, title, _, _ in entries:
                    db.execute(
                        "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                        (bucket, "weibo", f"k{tid}", tid, rnk, title, f"https://s.weibo.com/{tid}", ""),
                    )
            ensure_hotspot_briefing_schema(desk)
            with desk.write() as db:
                for tid, _, title, tracks_j, raw_tag in entries:
                    db.execute(
                        """INSERT INTO desk_ai_topic_profiles(
                            topic_id, source_sig, native_summary_len, recheck_count, curated_eligible,
                            tracks_json, suggested_tag, one_liner, what_happened, public_focus,
                            multi_angles_json, sources_json, source_status, model, evaluated_at
                        ) VALUES (?,?,?,?,1,?,?,?,?,?,'[]','[]','web_verified','glm-5.3-flash',?)""",
                        (tid, "sig", 0, 0, tracks_j, raw_tag, title, title, "", float(bucket)),
                    )
                clusters = [
                    {"primary_id": 601, "related_ids": [602, 603], "tag": "AI科技前沿"},
                    {"primary_id": 604, "related_ids": [605], "tag": "疾病与早筛"},
                ]
                db.execute(
                    "INSERT INTO desk_ai_window_digests VALUES (?,?,?,?,?)",
                    (bucket, "curated", json.dumps(clusters, ensure_ascii=False), "glm-5.3-flash", float(bucket)),
                )

            with patch("easel.trends.hotspot_briefing.MAX_CURATED_24H_POOL", 5):
                res_main = load_window_briefing_sql_only(desk, snapshot_id=bucket, hours=24, mode="curated", track_filter="main")
                self.assertEqual([it["topic_id"] for it in res_main["items"]], [604])
                self.assertEqual([r["topic_id"] for r in res_main["items"][0]["related_items"]], [605])
                self.assertEqual([t["theme_key"] for t in res_main["themes"]], ["疾病与早筛"])


if __name__ == "__main__":
    unittest.main()
