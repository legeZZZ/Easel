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

from easel.trends.archive import HOUR, HotspotArchive, hour_id
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.hotspot_dispatch import get_dispatch_engine

SHANGHAI = timezone(timedelta(hours=8))


class CuratedTopicsOfficialCampaignsAndAntiHardPivotTests(unittest.TestCase):
    def test_anti_hard_pivot_rescreen_purges_coffee_splash_and_blocks_resurrection(self):
        """Verify STAGE1_EVAL_VERSION=2 re-screens old eligible=1 hard-pivots and purges them from dispatch, briefing & studio."""
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            desk = EditorialDesk(archive, team_owner_username="owner_super")
            settings = CloudSettings(
                database=archive.path,
                read_token=token_hex(16),
                write_token=token_hex(16),
                team_owner_username="owner_super",
            )
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"
            engine = get_dispatch_engine(desk)

            now = datetime(2026, 12, 18, 14, 10, tzinfo=SHANGHAI).timestamp()
            bucket = hour_id(now)

            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now + 2))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博热搜", "直取", "https://s.weibo.com/", "fresh", "snapshot", now, now, None, 10),
                )
                # 901: Hard-pivot interpersonal conflict (泼咖啡) previously accepted under eval_version=1!
                # 902: Genuine pediatric fracture warning (5岁男孩手肿10天发现骨折)
                db.executemany(
                    "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                    [
                        (
                            bucket,
                            "weibo",
                            "w901",
                            901,
                            2,
                            "向服务员泼咖啡女生起初只愿赔钱",
                            "https://s.weibo.com/901",
                            "女生在咖啡厅与店员口角后将热咖啡泼向店员颈胸，起初只愿赔钱拒绝道歉引发网友愤怒谴责。",
                        ),
                        (
                            bucket,
                            "weibo",
                            "w902",
                            902,
                            4,
                            "5岁男孩手肿10天家长才发现是骨折",
                            "https://s.weibo.com/902",
                            "男童摔伤后手背持续肿胀10天拍片确诊骨折，骨科提醒儿童青枝骨折痛感不剧烈勿盲目揉按热敷。",
                        ),
                    ],
                )
            # Legacy glm-* inference run created before anti-hard-pivot upgrade
            archive.save_inference({
                "run_id": f"glm-{bucket}-legacy1",
                "model": "glm-5.3-flash",
                "snapshot_ids": [bucket],
                "results": [
                    {
                        "topic_id": 901,
                        "direction": "healthy_living",
                        "relevance": 0.96,
                        "reason": "热咖啡泼洒颈胸部烫伤急救",
                        "angle": "被热咖啡烫伤第一时间该做什么",
                        "evidence": [{"platform": "weibo", "rank": 2, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 902,
                        "direction": "healthy_living",
                        "relevance": 0.94,
                        "reason": "儿童青枝骨折识别信号",
                        "angle": "孩子手肿10天才知骨折，这些信号别忽视",
                        "evidence": [{"platform": "weibo", "rank": 4, "snapshot_id": bucket}],
                    },
                ],
            })

            with desk.write() as db:
                # Seed legacy eval_version=1 eligible=1 row for 901 + stale account angle
                db.execute(
                    """
                    INSERT INTO desk_ai_evaluated_topics(
                        topic_id, first_snapshot_id, last_snapshot_id, best_rank, has_summary, recheck_count,
                        eligible, tracks_json, scope, anchor, direction, category, base_angle, reject_reason,
                        run_id, model, stage2_status, stage2_accounts_sig, stage2_retries, eval_version, evaluated_at
                    ) VALUES (?, ?, ?, 2, 1, 0, 1, '["health"]', 'broad', '热咖啡烫伤急救', 'healthy_living', NULL,
                              '被热咖啡烫伤第一时间该做什么', '', ?, 'glm-5.3-flash', 'done', 'sig1', 0, 1, ?)
                    """,
                    (901, bucket, bucket, f"glm-{bucket}-legacy1", now - 600),
                )

            def fake_stage1_llm(system_prompt: str, user_payload: dict, **kwargs):
                self.assertIn("舆论主矛盾对齐测试", system_prompt)
                items_out = []
                for t in user_payload["topics"]:
                    if t["topic_id"] == 901:
                        items_out.append({
                            "topic_id": 901,
                            "eligible": False,
                            "tracks": [],
                            "scope": "vertical",
                            "anchor": "",
                            "direction": "healthy_living",
                            "category": None,
                            "base_angle": "",
                            "reject_reason": "人际施暴道德公愤事件，严禁硬切烫伤急救",
                        })
                    else:
                        items_out.append({
                            "topic_id": t["topic_id"],
                            "eligible": True,
                            "tracks": ["health"],
                            "scope": "broad",
                            "anchor": "儿童磕碰后隐匿骨折识别信号",
                            "direction": "healthy_living",
                            "category": None,
                            "base_angle": "孩子手肿10天才知骨折，这3个表现别当小扭伤",
                            "reject_reason": "",
                        })
                return {"items": items_out}, "glm-5.3-flash"

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                patch("easel.trends.hotspot_dispatch.call_llm_json", side_effect=fake_stage1_llm),
            ):
                res = engine.run_stage1_screening(target_snapshot_id=bucket)
                self.assertEqual(res["evaluated"], 2)
                self.assertEqual(res["new_eligible"], 1)

            root_inv = desk.invite("owner_super", "总编", "admin", org="总部")
            with (
                TestClient(app, base_url="https://testserver") as admin_client,
                TestClient(app, base_url="https://testserver") as agent_client,
            ):
                admin_client.post(f"{base}/activate", json={"code": root_inv["code"], "password": "SuperPass88!"}).raise_for_status()
                ag = admin_client.post(
                    f"{base}/members",
                    json={"username": "ag_test", "display_name": "代理人小李", "role": "agent", "initial_password": "Init888!"},
                ).raise_for_status().json()
                agent_client.post(f"{base}/login", json={"username": "ag_test", "password": ag["initial_password"]}).raise_for_status()
                agent_client.post(f"{base}/password", json={"new_password": "AgentPass88!", "confirmation": "AgentPass88!"}).raise_for_status()
                own_acc = agent_client.post(
                    f"{base}/publishing-accounts",
                    json={
                        "name": "小李家庭健康笔记",
                        "platform": "xiaohongshu",
                        "platform_account": "li_xhs_01",
                        "positioning": "二胎宝妈，踩过带娃磕碰急诊的坑，分享日常家庭健康与服务避坑清单",
                    },
                ).raise_for_status().json()

                # 1. Briefing curated spotlight automatically strips revoked glm-* hard-pivot 901!
                brief = admin_client.get(
                    f"{base}/hotspot-briefing", params={"snapshot_id": bucket, "hours": 24, "mode": "curated", "track": "main"}
                ).raise_for_status().json()
                brief_tids = [it["topic_id"] for it in brief["items"]]
                self.assertNotIn(901, brief_tids)
                self.assertIn(902, brief_tids)

                # 2. Agent Studio /hotspots fallback NEVER resurrects 901 from hourly_entries!
                seen_studio_cand_ids: list[int] = []

                def fake_studio_match(sys_p: str, u_payload: dict, **kw):
                    self.assertIn("反人性硬切一票否决", sys_p)
                    for c in u_payload["candidates"]:
                        seen_studio_cand_ids.append(int(c["topic_id"]))
                    return {
                        "matches": [
                            {
                                "topic_id": c["topic_id"],
                                "fit_score": 88,
                                "suggested_angle": "孩子磕碰手肿别大意！3个骨折信号必看",
                                "account_bridge": "站在二胎宝妈视角拆儿童隐匿青枝骨折识别信号，尾页提醒急诊拍片单据留存",
                            }
                            for c in u_payload["candidates"]
                        ]
                    }, "glm-5.3-flash"

                with (
                    patch.dict(os.environ, {"ZHIPU_API_KEY": "test-key"}, clear=False),
                    patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_studio_match),
                ):
                    hs_resp = agent_client.get(f"{base}/agent-studio/hotspots?account_id={own_acc['id']}&refresh=true").raise_for_status().json()
                self.assertNotIn(901, seen_studio_cand_ids)
                self.assertIn(902, seen_studio_cand_ids)
                hs_tids = [it["topic_id"] for it in hs_resp["items"]]
                self.assertNotIn(901, hs_tids)
                self.assertIn(902, hs_tids)

    def test_curated_library_drift_merge_official_topics_rbac_and_studio_handoff(self):
        """Verify 1-click curation, Primary-ID drift intersection, super-admin official topics, C/X non-boost & Agent Studio handoff."""
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            desk = EditorialDesk(archive, team_owner_username="owner_super")
            settings = CloudSettings(
                database=archive.path,
                read_token=token_hex(16),
                write_token=token_hex(16),
                team_owner_username="owner_super",
            )
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"

            now = datetime(2026, 12, 18, 14, 20, tzinfo=SHANGHAI).timestamp()
            b1 = hour_id(now - HOUR)
            b2 = hour_id(now)

            with archive.connect() as db:
                for snap in (b1, b2):
                    db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (snap, snap + 1, snap + 2))
                    db.execute(
                        "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (snap, "xiaohongshu", "小红书热点", "直取", "https://www.xiaohongshu.com/", "fresh", "snapshot", snap, snap, None, 10),
                    )
                # 1001 & 1002 belong to the same sugar-control cluster; at b2, 1002 becomes primary_id (Primary-ID Drift!)
                # 1003 is a C-tier false-positive containing keyword '控糖' in title -> MUST NEVER be promoted to focus by official tag!
                db.executemany(
                    "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                    [
                        (b1, "xiaohongshu", "x1001", 1001, 6, "中国人更瘦却更易得糖尿病", "https://www.xiaohongshu.com/1001", "内脏脂肪与精制碳水导致瘦人血糖异常。"),
                        (b2, "xiaohongshu", "x1001b", 1001, 12, "中国人更瘦却更易得糖尿病", "https://www.xiaohongshu.com/1001", "内脏脂肪与精制碳水导致瘦人血糖异常。"),
                        (b2, "xiaohongshu", "x1002", 1002, 2, "看似在控糖实则巨升糖的食物", "https://www.xiaohongshu.com/1002", "营养师盘点无糖麦片与糯玉米等高GI隐形升糖食物。"),
                        (b2, "xiaohongshu", "x1003", 1003, 3, "明星晒剧组控糖搞笑花絮", "https://www.xiaohongshu.com/1003", "综艺娱乐剧组花絮搞笑玩梗无医学内容。"),
                    ],
                )
            archive.save_inference({
                "run_id": "grok-curated-test",
                "model": "grok",
                "snapshot_ids": [b1, b2],
                "results": [
                    {
                        "topic_id": tid,
                        "direction": "healthy_living",
                        "relevance": 0.91,
                        "reason": "控糖饮食认知",
                        "angle": f"切入角度{tid}",
                        "evidence": [
                            {
                                "platform": "xiaohongshu",
                                "rank": 6 if tid == 1001 else (2 if tid == 1002 else 3),
                                "snapshot_id": b2 if tid != 1001 else b1,
                            }
                        ],
                    }
                    for tid in (1001, 1002, 1003)
                ],
            })

            with desk.write() as db:
                from easel.trends.hotspot_briefing import DIGEST_VERSION, ensure_hotspot_briefing_schema
                ensure_hotspot_briefing_schema(desk)
                digest_b2 = {
                    "v": DIGEST_VERSION,
                    "main_cluster_ok": True,
                    "main_editorial_ok": True,
                    "main_ok": True,
                    "ai_ok": True,
                    "main": [
                        # Cluster 1: primary drifted from 1001 -> 1002!
                        {"primary_id": 1002, "related_ids": [1001], "tag": "饮食控糖科普", "kind": "evergreen", "tier": "B", "focus": True},
                        # Cluster 2: C-tier celebrity fluff even though title contains '控糖'!
                        {"primary_id": 1003, "related_ids": [], "tag": "娱乐花絮", "kind": "event", "tier": "C", "focus": False},
                    ],
                    "ai": [],
                }
                db.execute(
                    "INSERT INTO desk_ai_window_digests VALUES (?, 'curated', ?, 'glm-5.3-flash', ?)",
                    (b2, json.dumps(digest_b2, ensure_ascii=False), now),
                )

            super_inv = desk.invite("owner_super", "超级管理员", "admin", org="总部")
            sz_adm_inv = desk.invite("sz_admin", "深圳管理员", "admin", org="深圳")

            with (
                TestClient(app, base_url="https://testserver") as super_client,
                TestClient(app, base_url="https://testserver") as hq_client,
                TestClient(app, base_url="https://testserver") as sz_client,
                TestClient(app, base_url="https://testserver") as sz_agent_client,
            ):
                super_client.post(f"{base}/activate", json={"code": super_inv["code"], "password": "SuperPass88!"}).raise_for_status()
                hq_created = super_client.post(
                    f"{base}/members",
                    json={"username": "hq_editor", "display_name": "总部编辑", "role": "admin", "org": "总部", "initial_password": "Init888!"},
                ).raise_for_status().json()
                hq_client.post(f"{base}/login", json={"username": "hq_editor", "password": hq_created["initial_password"]}).raise_for_status()
                hq_client.post(f"{base}/password", json={"new_password": "HqAdminPass88!", "confirmation": "HqAdminPass88!"}).raise_for_status()
                sz_client.post(f"{base}/activate", json={"code": sz_adm_inv["code"], "password": "SzAdminPass88!"}).raise_for_status()

                ag = super_client.post(
                    f"{base}/members",
                    json={"username": "sz_agent1", "display_name": "深圳代理人", "role": "agent", "org": "深圳", "initial_password": "Init888!"},
                ).raise_for_status().json()
                sz_agent_client.post(f"{base}/login", json={"username": "sz_agent1", "password": ag["initial_password"]}).raise_for_status()
                sz_agent_client.post(f"{base}/password", json={"new_password": "AgentPass88!", "confirmation": "AgentPass88!"}).raise_for_status()
                sz_pub = sz_agent_client.post(
                    f"{base}/publishing-accounts",
                    json={
                        "name": "深圳控糖饮食号",
                        "platform": "xiaohongshu",
                        "platform_account": "sz_sugar_01",
                        "positioning": "分享家常控糖饮食与三餐搭配清单",
                    },
                ).raise_for_status().json()

                # 1. Non-super-admin HQ admin CANNOT create official platform topics (403); Super-admin CAN!
                self.assertEqual(
                    hq_client.post(f"{base}/official-topics", json={"platform": "xiaohongshu", "tag_name": "#控糖挑战"}).status_code,
                    403,
                )
                off_created = super_client.post(
                    f"{base}/official-topics",
                    json={
                        "platform": "xiaohongshu",
                        "tag_name": "#控糖挑战",
                        "keywords": "升糖, 胰岛素, 血糖",
                        "boost_note": "小红书当期控糖扶持活动",
                        "expires_on": "2027-01-15",
                    },
                ).raise_for_status().json()
                self.assertEqual(off_created["display_tag"], "#控糖挑战")
                self.assertIn("控糖", off_created["match_terms"])

                # Expired official topic must NOT appear in active_official_topics!
                super_client.post(
                    f"{base}/official-topics",
                    json={
                        "platform": "douyin",
                        "tag_name": "去年过期话题",
                        "expires_on": "2025-01-01",
                    },
                ).raise_for_status()

                # 2. HQ editor picks topic 1001 at b1; at b2 primary drifted to 1002 (with 1001 in related_ids) ->
                #    Briefing MUST still show is_curated_library=True via member intersection, and re-toggling merges without duplicate row!
                t1 = hq_client.post(
                    f"{base}/curated-topics/toggle",
                    json={
                        "topic_id": 1001,
                        "member_topic_ids": [1001],
                        "title": "中国人更瘦却更易得糖尿病",
                        "content_kind": "evergreen",
                        "dynamic_tag": "饮食控糖科普",
                        "what_happened": "内脏脂肪与精制碳水导致瘦人血糖异常。",
                        "angle": "看着不胖也控糖：警惕内脏脂肪",
                    },
                ).raise_for_status().json()
                self.assertTrue(t1["selected"])
                cid = t1["item"]["id"]

                brief = hq_client.get(
                    f"{base}/hotspot-briefing", params={"snapshot_id": b2, "hours": 24, "mode": "curated", "track": "main"}
                ).raise_for_status().json()
                self.assertEqual(len(brief["active_official_topics"]), 1)
                self.assertEqual(brief["active_official_topics"][0]["display_tag"], "#控糖挑战")

                sugar_card = next(it for it in brief["items"] if it["topic_id"] == 1002)
                self.assertTrue(sugar_card["is_curated_library"])
                self.assertEqual(sugar_card["curated_library_id"], cid)
                self.assertEqual(sugar_card["official_topics"][0]["display_tag"], "#控糖挑战")

                # C-tier celebrity fluff (1003) MUST NOT match official topic or enter focus!
                celeb_card = next(it for it in brief["items"] if it["topic_id"] == 1003)
                self.assertFalse(celeb_card["is_focus"])
                self.assertEqual(celeb_card["official_topics"], [])

                # Adding a second angle on drifted primary 1002 updates the SAME curated entry (no duplicate row!)
                t2 = hq_client.post(
                    f"{base}/curated-topics/toggle",
                    json={
                        "topic_id": 1002,
                        "member_topic_ids": [1002, 1001],
                        "title": "看似在控糖实则巨升糖的食物",
                        "content_kind": "evergreen",
                        "dynamic_tag": "饮食控糖科普",
                        "angle": "这4种伪控糖食物升糖比米饭还快",
                        "selected": True,
                    },
                ).raise_for_status().json()
                self.assertEqual(t2["item"]["id"], cid)
                self.assertEqual(len(t2["item"]["selected_angles"]), 2)

                # Branch admin CANNOT delete HQ global curated pick (403)
                self.assertEqual(sz_client.delete(f"{base}/curated-topics/{cid}").status_code, 403)

                # 3. Normal agent in Shenzhen immediately sees both the official topic & HQ curated topic in Agent Studio /hotspots!
                ag_hs = sz_agent_client.get(f"{base}/agent-studio/hotspots?account_id={sz_pub['id']}").raise_for_status().json()
                src_types = [it["source_type"] for it in ag_hs["items"]]
                self.assertIn("official", src_types)
                self.assertIn("curated", src_types)

                # Creating a post linked to curated_topic_id + official_tag locks '#控糖挑战' into hashtags[0] & increments post_count!
                created_post = sz_agent_client.post(
                    f"{base}/agent-studio/posts",
                    json={
                        "publishing_account_id": sz_pub["id"],
                        "source_kind": "hotspot",
                        "source_input": "看似在控糖实则巨升糖的食物",
                        "topic_id": 1002,
                        "curated_topic_id": cid,
                        "official_tag": "#控糖挑战",
                        "selected_title": "以为在控糖其实巨升糖的3种早餐",
                    },
                ).raise_for_status().json()
                self.assertEqual(created_post["hashtags"][0], "控糖挑战")

                cur_list = sz_client.get(f"{base}/curated-topics").raise_for_status().json()
                self.assertEqual(len(cur_list["items"]), 1)
                self.assertEqual(cur_list["items"][0]["post_count"], 1)


if __name__ == "__main__":
    unittest.main()
