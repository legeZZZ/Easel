import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from easel.trends.archive import HOUR, HotspotArchive, hour_id
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.hotspot_dispatch import (
    get_dispatch_engine,
    infer_account_track,
    sanitize_angle_title,
    titles_too_similar,
    try_grok_account_angles,
)
from easel.trends.llm_client import extract_first_json_object
from easel.trends.note_ingest import EXTENSION_ORIGIN, METRICS, UPLOAD_PATH

SHANGHAI = timezone(timedelta(hours=8))
SOURCE_A = "a" * 24
SOURCE_B = "b" * 24
NOTE_1 = "1" * 24
NOTE_2 = "2" * 24
NOTE_PRIV = "3" * 24


def make_note(note_id: str, source: str, published_iso: str, captured_iso: str,
              *, impressions=1000, views=100, ctr=0.10, likes=12, comments=3,
              favorites=8, shares=2, followers=1, visibility="unknown"):
    return {
        "note_id": note_id,
        "title": f"测试笔记-{note_id[:4]}",
        "cover_url": None,
        "published_at": published_iso,
        "published_text": "近期",
        "note_type": 1,
        "metrics": {
            **dict.fromkeys(METRICS),
            "impressions": impressions,
            "views": views,
            "cover_click_rate": ctr,
            "likes": likes,
            "comments": comments,
            "favorites": favorites,
            "shares": shares,
            "followers_gained": followers,
        },
        "raw_metrics": dict.fromkeys(METRICS),
        "captured_at": captured_iso,
        "public_url": f"https://www.xiaohongshu.com/user/profile/{source}/{note_id}?xsec_token=ok",
        "link_status": "captured",
        "visibility": visibility,
        "link_captured_at": captured_iso,
    }


def make_batch(notes: list[dict], source: str, captured_iso: str):
    return {
        "schema_version": "1.0",
        "batch_id": str(uuid4()),
        "platform": "xiaohongshu",
        "source": "creator_data_analysis_dom_with_list_ids",
        "account_id": source,
        "started_at": captured_iso,
        "finished_at": captured_iso,
        "scope": {
            "type": "all_platform_available",
            "note_type": "all",
            "published_from": "2026-06-01",
            "published_to": "2026-12-10",
            "platform_notice": "近半年",
        },
        "completeness": {
            "rows_complete": True,
            "expected_total": len(notes),
            "collected_total": len(notes),
            "pages": [],
            "links_complete": True,
            "missing_link_ids": [],
            "missing_field_ids": [n["note_id"] for n in notes],
            "owner_only_ids": [n["note_id"] for n in notes if n["visibility"] == "owner_only"],
            "link_access_verified": False,
            "complete": True,
        },
        "notes": notes,
        "warnings": [],
    }


class OverviewBoardsIntegrationTests(unittest.TestCase):
    def test_accounts_overview_7d_30d_privacy_shanghai_bucketing_and_note_trends(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "overview.sqlite3"
            archive = HotspotArchive(db_path)
            desk = EditorialDesk(archive)
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            pw = "Overview boards test 42!"
            base = "/api/v1/desk"

            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as agent):
                # Check static assets & HTML mount
                index_html = admin.get("/").raise_for_status().text
                self.assertIn('id="accounts-overview-link"', index_html)
                self.assertIn('id="hotspot-dispatch-link"', index_html)
                self.assertIn('id="accounts-overview"', index_html)
                self.assertIn('id="hotspot-dispatch"', index_html)
                self.assertEqual(admin.get("/static/overview-boards.js").status_code, 200)
                self.assertEqual(admin.get("/static/overview-boards.css").status_code, 200)

                root_inv = desk.invite("admin", "运营主管", "admin")
                admin_actor = admin.post(f"{base}/activate", json={"code": root_inv["code"], "password": pw}).json()
                ag_inv = desk.invite("agent1", "创作者甲", "admin", admin_actor)
                agent.post(f"{base}/activate", json={"code": ag_inv["code"], "password": pw}).raise_for_status()

                acc_synced = agent.post(f"{base}/publishing-accounts", json={
                    "name": "小柏的家庭笔记",
                    "platform": "xiaohongshu",
                    "positioning": "家庭健康热点实用科普",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{SOURCE_A}",
                }).raise_for_status().json()

                acc_stale = admin.post(f"{base}/publishing-accounts", json={
                    "name": "暖暖健康研究所",
                    "platform": "xiaohongshu",
                    "positioning": "中老年慢病家属照护",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{SOURCE_B}",
                }).raise_for_status().json()

                # Douyin account should not pollute Xiaohongshu overview rows
                dy_acc = admin.post(f"{base}/publishing-accounts", json={
                    "name": "抖音口播号",
                    "platform": "douyin",
                    "positioning": "健康口播",
                    "platform_account": "dy_health_01",
                }).raise_for_status().json()

                # Note 1 published today in Shanghai time (00:00+08:00 -> 16:00Z previous calendar day in UTC)
                now_sh = datetime.now(SHANGHAI)
                today_0000_sh = now_sh.replace(hour=0, minute=0, second=0, microsecond=0)
                pub_today_utc = today_0000_sh.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

                ten_days_ago_sh = (now_sh - timedelta(days=10)).replace(hour=12, minute=0, second=0, microsecond=0)
                pub_10d_utc = ten_days_ago_sh.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                cap_dt_2 = max(now_sh, today_0000_sh + timedelta(seconds=10))
                cap_dt_1 = cap_dt_2 - timedelta(seconds=5)
                cap_iso_1 = cap_dt_1.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                cap_iso_2 = cap_dt_2.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

                b1 = make_batch([
                    make_note(NOTE_1, SOURCE_A, pub_today_utc, cap_iso_1,
                              impressions=2000, views=200, ctr=0.10, likes=20, comments=4, favorites=15, shares=5, followers=3),
                    make_note(NOTE_2, SOURCE_A, pub_10d_utc, cap_iso_1,
                              impressions=1000, views=50, ctr=0.05, likes=6, comments=1, favorites=4, shares=1, followers=1),
                    make_note(NOTE_PRIV, SOURCE_A, pub_today_utc, cap_iso_1,
                              impressions=5000, views=500, ctr=0.20, likes=99, visibility="owner_only"),
                ], SOURCE_A, cap_iso_1)

                r_up = agent.post(UPLOAD_PATH, json=b1, headers={
                    "Idempotency-Key": b1["batch_id"],
                    "Origin": EXTENSION_ORIGIN,
                })
                self.assertEqual(r_up.status_code, 201, r_up.text)

                # Upload a second observation on a different day for NOTE_1 so it has a multi-day trend
                b2 = make_batch([
                    make_note(NOTE_1, SOURCE_A, pub_today_utc, cap_iso_2,
                              impressions=2600, views=320, ctr=0.12, likes=30, comments=6, favorites=22, shares=8, followers=5),
                ], SOURCE_A, cap_iso_2)
                r_up2 = agent.post(UPLOAD_PATH, json=b2, headers={
                    "Idempotency-Key": b2["batch_id"],
                    "Origin": EXTENSION_ORIGIN,
                })
                self.assertEqual(r_up2.status_code, 201)
                with desk.write() as db:
                    yesterday_epoch = (now_sh - timedelta(days=1)).timestamp()
                    db.execute("UPDATE desk_xhs_batches SET received_at = ? WHERE batch_id = ?",
                               (yesterday_epoch, b1["batch_id"]))

                # 1. Non-owner (admin) overview: should NOT include NOTE_PRIV, should only include 7d note (NOTE_1)
                ov7_team = admin.get(f"{base}/accounts-overview?days=7").raise_for_status().json()
                self.assertEqual(ov7_team["macro"]["account_count"], 2)
                self.assertEqual(ov7_team["stale_account_count"], 1)
                self.assertEqual(ov7_team["macro"]["posts"], 1)
                self.assertEqual(ov7_team["macro"]["views"], 320)
                self.assertEqual(ov7_team["macro"]["likes"], 30)
                self.assertEqual(ov7_team["macro"]["comments"], 6)
                self.assertEqual(ov7_team["macro"]["favorites"], 22)
                self.assertEqual(ov7_team["macro"]["shares"], 8)
                self.assertEqual(ov7_team["macro"]["followers_gained"], 5)
                self.assertAlmostEqual(ov7_team["macro"]["ctr"], 0.12, places=4)
                # Verify today's Shanghai bucket (last index) holds NOTE_1 even though UTC timestamp was previous calendar day
                synced_row = next(i for i in ov7_team["items"] if i["account_id"] == acc_synced["id"])
                stale_row = next(i for i in ov7_team["items"] if i["account_id"] == acc_stale["id"])
                self.assertEqual(synced_row["daily"]["views"][-1], 320)
                self.assertFalse(synced_row["sync_stale"])
                self.assertTrue(stale_row["sync_stale"])
                self.assertIsNone(stale_row["daily"]["views"][-1])

                # 2. 30-day overview includes NOTE_2 (10 days ago)
                ov30_team = admin.get(f"{base}/accounts-overview?days=30").raise_for_status().json()
                self.assertEqual(ov30_team["macro"]["posts"], 2)
                self.assertEqual(ov30_team["macro"]["views"], 320 + 50)

                # 3. Owner (agent) overview DOES include NOTE_PRIV
                ov7_owner = agent.get(f"{base}/accounts-overview?days=7").raise_for_status().json()
                self.assertEqual(ov7_owner["macro"]["posts"], 2)
                self.assertEqual(ov7_owner["macro"]["views"], 320 + 500)

                # 4. Note details & 7d/30d multi-day vs single-snapshot trend
                notes_team = admin.get(f"{base}/accounts-overview/{acc_synced['id']}/notes?days=7").raise_for_status().json()
                self.assertEqual([n["note_id"] for n in notes_team["items"]], [NOTE_1, NOTE_2])
                n1_detail = next(n for n in notes_team["items"] if n["note_id"] == NOTE_1)
                n2_detail = next(n for n in notes_team["items"] if n["note_id"] == NOTE_2)
                self.assertIsNone(n1_detail["public_url"])  # hidden for non-owner
                self.assertFalse(n1_detail["single_snapshot"])  # 2 sync days (yesterday=200, today=320)
                self.assertEqual(n1_detail["trend_views"][-2:], [200, 320])
                self.assertTrue(n2_detail["single_snapshot"])  # only 1 observation on yesterday's batch

                notes_owner = agent.get(f"{base}/accounts-overview/{acc_synced['id']}/notes?days=30").raise_for_status().json()
                self.assertEqual(len(notes_owner["items"]), 3)
                self.assertIsNotNone(notes_owner["items"][0]["public_url"])
                self.assertEqual(admin.get(f"{base}/accounts-overview/{dy_acc['id']}/notes").status_code, 404)

    def test_hotspot_dispatch_empty_snapshot_evergreen_fill_permissions_and_multi_account_draft_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "dispatch.sqlite3"
            archive = HotspotArchive(db_path)
            desk = EditorialDesk(archive)
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            pw = "Dispatch board test 42!"
            base = "/api/v1/desk"

            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as agent_a,
                  TestClient(app, base_url="https://testserver") as agent_b):
                root_inv = desk.invite("admin", "总编", "admin")
                admin_actor = admin.post(f"{base}/activate", json={"code": root_inv["code"], "password": pw}).json()
                inv_a = desk.invite("agenta", "成员A", "admin", admin_actor, org="上海")
                inv_b = desk.invite("agentb", "成员B", "admin", admin_actor, org="广东")
                agent_a.post(f"{base}/activate", json={"code": inv_a["code"], "password": pw}).raise_for_status()
                agent_b.post(f"{base}/activate", json={"code": inv_b["code"], "password": pw}).raise_for_status()

                # Agent A owns TWO accounts (health + insurance) to test multi-account same-owner claim isolation
                acc_a1 = agent_a.post(f"{base}/publishing-accounts", json={
                    "name": "阿衡不折腾",
                    "platform": "xiaohongshu",
                    "positioning": "职场健康饮食与作息科普",
                    "platform_account": "aheng_01",
                }).raise_for_status().json()
                acc_a2 = agent_a.post(f"{base}/publishing-accounts", json={
                    "name": "小蔡的保险攻略",
                    "platform": "xiaohongshu",
                    "positioning": "家庭医疗险与医保报销理赔指南",
                    "platform_account": "xiaocai_02",
                }).raise_for_status().json()

                # 1. Empty snapshot graceful response (no 500)
                empty_disp = agent_a.get(f"{base}/dispatch?day=today").raise_for_status().json()
                self.assertIsNone(empty_disp["snapshot_id"])
                self.assertEqual(empty_disp["hot_pool"], [])
                self.assertEqual(len(empty_disp["accounts"]), 2)

                # 2. Seed real hourly snapshot with event + evergreen topics across health / insurance / ai
                now = time.time()
                bucket = hour_id(now)
                with archive.connect() as db:
                    db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                    db.execute("INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               (bucket, "weibo", "微博", "热搜", "https://example.com/", "fresh", "snapshot", now, now, None, 5))
                    entries = [
                        (bucket, "weibo", "i1", 101, 1, "医院通报流感急诊患者激增提醒防护", "https://example.com/101", "多地急诊呼吸科排长队"),
                        (bucket, "weibo", "i2", 102, 2, "国家医保局发布跨省医保共济新规", "https://example.com/102", "个人账户跨省家庭共济"),
                        (bucket, "weibo", "i3", 103, 3, "入冬日常睡眠作息与饮食调理指南", "https://example.com/103", "冬季常青养生参考"),
                        (bucket, "weibo", "i4", 104, 4, "最新大模型AI智能体编程工具开源发布", "https://example.com/104", "AI 开发者社区热议"),
                        (bucket, "weibo", "i5", 105, 5, "如何核对百万医疗险理赔材料日常建议", "https://example.com/105", "常青医疗险理赔教程"),
                    ]
                    db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", entries)

                disp = agent_a.get(f"{base}/dispatch?day=today").raise_for_status().json()
                self.assertEqual(disp["snapshot_id"], bucket)
                self.assertFalse(disp["can_manage_pool"])
                all_pool_ids = {t["topic_id"] for t in disp["hot_pool"] + disp["evergreen_pool"]}
                self.assertTrue({101, 102, 103}.issubset(all_pool_ids))
                self.assertNotIn(104, all_pool_ids)  # Pure AI topic hidden by default (include_extra=false)

                disp_extra = agent_a.get(f"{base}/dispatch?day=today&include_extra=true").raise_for_status().json()
                extra_pool_ids = {t["topic_id"] for t in disp_extra["hot_pool"] + disp_extra["evergreen_pool"]}
                self.assertTrue({101, 102, 103, 104}.issubset(extra_pool_ids))

                acc1_view = next(a for a in disp["accounts"] if a["id"] == acc_a1["id"])
                acc2_view = next(a for a in disp["accounts"] if a["id"] == acc_a2["id"])
                self.assertTrue(acc1_view["can_write"])
                self.assertGreaterEqual(len(acc1_view["picks"]), 2)
                self.assertGreaterEqual(len(acc2_view["picks"]), 2)

                # 3. Permission enforcement: Agent B cannot modify Agent A's picks or manage global topic pool
                target_item = acc1_view["picks"][0]
                self.assertEqual(
                    agent_b.put(f"{base}/dispatch/items/{target_item['id']}", json={"state": "confirmed"}).status_code,
                    403,
                )
                self.assertEqual(
                    agent_a.put(f"{base}/dispatch/topics/101/pool", json={"pool": "evergreen"}).status_code,
                    403,
                )
                self.assertEqual(
                    agent_a.post(f"{base}/dispatch/refresh", json={"day": "today", "use_grok": False}).status_code,
                    403,
                )

                # 4. Admin can override topic classification & refresh without overwriting confirmed picks
                agent_a.put(
                    f"{base}/dispatch/items/{target_item['id']}",
                    json={"custom_angle": "打工人防流感3步实用清单", "state": "confirmed"},
                ).raise_for_status()
                admin.put(f"{base}/dispatch/topics/103/pool", json={"pool": "hot"}).raise_for_status()
                admin.post(f"{base}/dispatch/refresh", json={"day": "today", "use_grok": False}).raise_for_status()

                after_refresh = admin.get(f"{base}/dispatch?day=today").raise_for_status().json()
                self.assertTrue(after_refresh["can_manage_pool"])
                kept = next(
                    p for a in after_refresh["accounts"] if a["id"] == acc_a1["id"]
                    for p in a["picks"] if p["id"] == target_item["id"]
                )
                self.assertEqual(kept["state"], "confirmed")
                self.assertEqual(kept["angles"][kept["selected_idx"]]["title"], "打工人防流感3步实用清单")

                # 5. Admin hands off BOTH of Agent A's accounts on the SAME topic (102) -> separate choices, visible to Agent A!
                add1 = admin.post(f"{base}/dispatch/items", json={
                    "day": "today", "publishing_account_id": acc_a1["id"], "topic_id": 102,
                }).raise_for_status().json()
                add2 = admin.post(f"{base}/dispatch/items", json={
                    "day": "today", "publishing_account_id": acc_a2["id"], "topic_id": 102,
                }).raise_for_status().json()
                self.assertNotEqual(add1["choice_id"], add2["choice_id"])

                d1 = admin.post(f"{base}/dispatch/items/{add1['id']}/draft", json={
                    "content_type": "image_text", "kind": "monologue",
                }).raise_for_status().json()
                d2 = admin.post(f"{base}/dispatch/items/{add2['id']}/draft", json={
                    "content_type": "video_monologue", "kind": "monologue",
                }).raise_for_status().json()
                self.assertNotEqual(d1["draft_id"], d2["draft_id"])
                self.assertEqual(d2["track"], "insurance")

                # Verify Agent A (the actual account owner) sees both claimed choices & generated drafts in Creator Desk!
                choices_health = agent_a.get(f"{base}/choices?track=health").raise_for_status().json()["items"]
                choices_ins = agent_a.get(f"{base}/choices?track=insurance").raise_for_status().json()["items"]
                c1 = next(c for c in choices_health if c["id"] == d1["choice_id"])
                c2 = next(c for c in choices_ins if c["id"] == d2["choice_id"])
                self.assertEqual(c1["claim"]["publishing_account_id"], acc_a1["id"])
                self.assertEqual(c2["claim"]["publishing_account_id"], acc_a2["id"])
                self.assertTrue(len(c1["drafts"]) == 1 and len(c1["drafts"][0]["body"]) > 20)
                self.assertTrue(len(c2["drafts"]) == 1 and len(c2["drafts"][0]["body"]) > 20)

                # 6. Drafted item locks angle edit and removal (409)
                self.assertEqual(
                    admin.put(f"{base}/dispatch/items/{add1['id']}", json={"custom_angle": "尝试改已建稿角度"}).status_code,
                    409,
                )
                self.assertEqual(admin.delete(f"{base}/dispatch/items/{add1['id']}").status_code, 409)

    def test_adversarial_regressions_remove_slot_angle_update_cross_day_track_isolation_and_grok_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "regressions.sqlite3"
            archive = HotspotArchive(db_path)
            desk = EditorialDesk(archive)
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            pw = "Regression test 42!"
            base = "/api/v1/desk"
            write_hdr = {"Authorization": f"Bearer {settings.write_token}"}

            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as agent):
                root_inv = desk.invite("admin", "总编", "admin")
                admin_actor = admin.post(f"{base}/activate", json={"code": root_inv["code"], "password": pw}).json()
                inv = desk.invite("agent1", "成员1", "admin", admin_actor)
                agent.post(f"{base}/activate", json={"code": inv["code"], "password": pw}).raise_for_status()

                # Pure owner_only batch on SOURCE_B must keep has_data=False and last_sync_at=None for non-owners
                acc_priv = agent.post(f"{base}/publishing-accounts", json={
                    "name": "仅私密测试号",
                    "platform": "xiaohongshu",
                    "positioning": "健康饮食生活科普",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{SOURCE_B}",
                }).raise_for_status().json()
                acc_ins = agent.post(f"{base}/publishing-accounts", json={
                    "name": "家庭医保攻略",
                    "platform": "xiaohongshu",
                    "positioning": "医疗险理赔与医保共济指南",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{SOURCE_A}",
                }).raise_for_status().json()

                now_sh = datetime.now(SHANGHAI)
                cap_iso = now_sh.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                only_priv_batch = make_batch([
                    make_note(NOTE_PRIV, SOURCE_B, cap_iso, cap_iso, views=888, visibility="owner_only"),
                ], SOURCE_B, cap_iso)
                agent.post(UPLOAD_PATH, json=only_priv_batch, headers={
                    "Idempotency-Key": only_priv_batch["batch_id"],
                    "Origin": EXTENSION_ORIGIN,
                }).raise_for_status()

                team_ov = admin.get(f"{base}/accounts-overview?days=7").raise_for_status().json()
                priv_row_team = next(i for i in team_ov["items"] if i["account_id"] == acc_priv["id"])
                self.assertFalse(priv_row_team["has_data"])
                self.assertIsNone(priv_row_team["last_sync_at"])
                self.assertTrue(priv_row_team["sync_stale"])

                owner_ov = agent.get(f"{base}/accounts-overview?days=7").raise_for_status().json()
                priv_row_owner = next(i for i in owner_ov["items"] if i["account_id"] == acc_priv["id"])
                self.assertTrue(priv_row_owner["has_data"])
                self.assertIsNotNone(priv_row_owner["last_sync_at"])
                self.assertEqual(priv_row_owner["totals"]["views"], 888)

                # Seed both yesterday and today snapshots with shared topic 201 (cross-track Grok angles) + 202..204
                now_ts = time.time()
                today_bucket = hour_id(now_ts)
                yest_bucket = today_bucket - 24 * HOUR
                with archive.connect() as db:
                    for b_id in (yest_bucket, today_bucket):
                        db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (b_id, b_id + 1, b_id + 2))
                        db.execute("INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                   (b_id, "weibo", "微博", "热搜", "https://example.com/", "fresh", "snapshot", b_id, b_id, None, 4))
                        db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", [
                            (b_id, "weibo", "g1", 201, 1, "国家医保局通报流感住院医保报销新规", "https://example.com/201", "医保与呼吸科同步关注"),
                            (b_id, "weibo", "g2", 202, 2, "医院急诊提醒冬季高血压防护", "https://example.com/202", "心脑血管防护"),
                            (b_id, "weibo", "g3", 203, 3, "商业医疗险续保与理赔新规发布", "https://example.com/203", "续保条款核对"),
                            (b_id, "weibo", "g4", 204, 4, "日常睡眠作息饮食建议", "https://example.com/204", "常青睡眠"),
                        ])

                # Post cross-track Grok inference on topic 201: 2 health angles FIRST, 1 insurance angle THIRD
                inf_payload = {
                    "run_id": "cross-track-run",
                    "model": "grok",
                    "snapshot_ids": [yest_bucket, today_bucket],
                    "results": [
                        {"topic_id": 201, "direction": "healthy_living", "relevance": 0.9, "reason": "健康视角1",
                         "angle": "健康号切口A", "evidence": [{"snapshot_id": today_bucket, "platform": "weibo", "rank": 1}]},
                        {"topic_id": 201, "direction": "healthy_sports", "relevance": 0.85, "reason": "健康视角2",
                         "angle": "健康号切口B", "evidence": [{"snapshot_id": today_bucket, "platform": "weibo", "rank": 1}]},
                        {"topic_id": 201, "direction": "health_insurance", "relevance": 0.92, "reason": "理赔报销核对",
                         "angle": "医保报销清单切口", "category": "claim_case",
                         "evidence": [{"snapshot_id": today_bucket, "platform": "weibo", "rank": 1}]},
                    ],
                }
                self.assertEqual(admin.post("/api/v1/inferences", json=inf_payload, headers=write_hdr).status_code, 201)

                # A. Cross-track isolation: Insurance account must receive ONLY insurance Grok angle (not healthy_living!)
                disp_today = agent.get(f"{base}/dispatch?day=today").raise_for_status().json()
                ins_acc_view = next(a for a in disp_today["accounts"] if a["id"] == acc_ins["id"])
                ins_pick_201 = next(p for p in ins_acc_view["picks"] if p["topic_id"] == 201)
                ins_angle_titles = [a["title"] for a in ins_pick_201["angles"]]
                self.assertIn("医保报销清单切口", ins_angle_titles)
                self.assertNotIn("健康号切口A", ins_angle_titles)
                self.assertNotIn("健康号切口B", ins_angle_titles)

                # B. Confirmed angle switch & custom_angle update the SAME choice_id in-place (zero orphan desk_choices!)
                c_first = agent.put(f"{base}/dispatch/items/{ins_pick_201['id']}", json={"state": "confirmed"}).raise_for_status().json()
                c_custom = agent.put(
                    f"{base}/dispatch/items/{ins_pick_201['id']}",
                    json={"custom_angle": "异地医保共济理赔3步核对"},
                ).raise_for_status().json()
                c_switch = agent.put(
                    f"{base}/dispatch/items/{ins_pick_201['id']}",
                    json={"selected_idx": 0},
                ).raise_for_status().json()
                self.assertEqual(c_first["choice_id"], c_custom["choice_id"])
                self.assertEqual(c_first["choice_id"], c_switch["choice_id"])

                ins_choices = agent.get(f"{base}/choices?track=insurance").raise_for_status().json()["items"]
                active_201_choices = [c for c in ins_choices if c["topic_id"] == 201 and c["active"]]
                self.assertEqual(len(active_201_choices), 1)
                self.assertEqual(active_201_choices[0]["direction"], "health_insurance")

                # C. Cross-day isolation: Drafting topic 201 on yesterday does NOT overwrite today's choice_id,
                #    and today's pool override does NOT pollute yesterday's pool!
                disp_yest = agent.get(f"{base}/dispatch?day=yesterday").raise_for_status().json()
                yest_ins = next(a for a in disp_yest["accounts"] if a["id"] == acc_ins["id"])
                yest_201 = next(p for p in yest_ins["picks"] if p["topic_id"] == 201)
                yest_draft = agent.post(f"{base}/dispatch/items/{yest_201['id']}/draft", json={
                    "content_type": "image_text", "kind": "monologue",
                }).raise_for_status().json()
                self.assertNotEqual(yest_draft["choice_id"], c_first["choice_id"])

                admin.put(f"{base}/dispatch/topics/202/pool", json={"pool": "dismissed", "day": "today"}).raise_for_status()
                yest_after_override = agent.get(f"{base}/dispatch?day=yesterday").raise_for_status().json()
                yest_pool_ids = {t["topic_id"] for t in yest_after_override["hot_pool"] + yest_after_override["evergreen_pool"]}
                self.assertIn(202, yest_pool_ids)

                # D. Remove pick does NOT resurrect on GET /dispatch, freeing slot (< 3) for manual add!
                disp_today_latest = agent.get(f"{base}/dispatch?day=today").raise_for_status().json()
                ins_latest = next(a for a in disp_today_latest["accounts"] if a["id"] == acc_ins["id"])
                before_cnt = len(ins_latest["picks"])
                unconfirmed_pick = next(p for p in ins_latest["picks"] if p["state"] == "ai")
                agent.delete(f"{base}/dispatch/items/{unconfirmed_pick['id']}").raise_for_status()
                after_del = agent.get(f"{base}/dispatch?day=today").raise_for_status().json()
                ins_after_del = next(a for a in after_del["accounts"] if a["id"] == acc_ins["id"])
                self.assertEqual(len(ins_after_del["picks"]), before_cnt - 1)
                self.assertNotIn(unconfirmed_pick["topic_id"], {p["topic_id"] for p in ins_after_del["picks"]})

                # Re-adding manually restores slot cleanly
                re_added = agent.post(f"{base}/dispatch/items", json={
                    "day": "today",
                    "publishing_account_id": acc_ins["id"],
                    "topic_id": unconfirmed_pick["topic_id"],
                }).raise_for_status().json()
                self.assertEqual(re_added["state"], "confirmed")
                after_readd = agent.get(f"{base}/dispatch?day=today").raise_for_status().json()
                ins_after_readd = next(a for a in after_readd["accounts"] if a["id"] == acc_ins["id"])
                self.assertEqual(len(ins_after_readd["picks"]), before_cnt)

        # E. Unit test try_grok_account_angles with mocked urlopen (valid, malformed JSON, timeout error)
        sample_accs = [{"id": 1, "name": "测试号", "positioning": "医保科普"}]
        sample_tops = [{"topic_id": 201, "pool": "hot", "title": "医保新规", "heat_score": 88.0}]

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.close()

        valid_api_body = json.dumps({
            "status": "completed",
            "output": [{
                "type": "message",
                "content": [{
                    "type": "output_text",
                    "text": json.dumps({
                        "items": [{
                            "account_id": 1,
                            "topic_id": 201,
                            "reason": "契合医保定位",
                            "angles": [{"title": "3步看懂新规", "desc": "逐条核对报销比例"}],
                        }],
                    }, ensure_ascii=False),
                }],
            }],
        }, ensure_ascii=False).encode("utf-8")

        with patch.dict(os.environ, {"XAI_API_KEY": "test-xai-key"}):
            with patch("easel.trends.hotspot_dispatch.urlopen", return_value=FakeResp(valid_api_body)):
                res_ok = try_grok_account_angles(sample_accs, sample_tops)
                self.assertIsNotNone(res_ok)
                self.assertEqual(res_ok[(1, 201)]["angles"][0]["title"], "3步看懂新规")

            malformed_body = json.dumps({
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "not json at all"}]}],
            }).encode("utf-8")
            with patch("easel.trends.hotspot_dispatch.urlopen", return_value=FakeResp(malformed_body)):
                self.assertIsNone(try_grok_account_angles(sample_accs, sample_tops))

            with patch("easel.trends.hotspot_dispatch.urlopen", side_effect=TimeoutError("network timeout")):
                self.assertIsNone(try_grok_account_angles(sample_accs, sample_tops))

    def test_mode_a_zhipu_glm_pipeline_safety_bisect_24h_redline_7d_cooldown_and_anti_collision(self):
        from urllib.error import HTTPError

        # 1. Track inference false-positive protection & helper symmetry/robustness
        self.assertEqual(infer_account_track("AI内容"), "ai")
        self.assertEqual(infer_account_track("家庭健康自查工具与数码办公久坐调理"), "health")
        self.assertEqual(infer_account_track("综合生活指南", ["insurance-newcomers", "claims-support"]), "insurance")
        self.assertEqual(infer_account_track("创作分享", ["ai-beginners", "ai-work"]), "ai")
        self.assertEqual(titles_too_similar("医保报销清单三步核对法", "医保"), titles_too_similar("医保", "医保报销清单三步核对法"))
        self.assertFalse(titles_too_similar("医保报销清单三步核对法", "医保"))
        self.assertEqual(extract_first_json_object('说明{备注}: {"items": [1]}'), {"items": [1]})
        self.assertEqual(
            sanitize_angle_title("【AI工具】Excel世界冠军 vs AI\n演示用AI写公式、做透视表"),
            "Excel世界冠军 vs AI",
        )
        self.assertEqual(
            sanitize_angle_title("睡眠、饮水、步行等可坚持的小习惯；标题：我坚持了一年的5个健康小习惯"),
            "我坚持了一年的5个健康小习惯",
        )

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "mode_a_glm.sqlite3"
            archive = HotspotArchive(db_path)
            desk = EditorialDesk(archive)
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            pw = "Mode A GLM test 42!"
            base = "/api/v1/desk"
            write_hdr = {"Authorization": f"Bearer {settings.write_token}"}

            with TestClient(app, base_url="https://testserver") as admin:
                root_inv = desk.invite("admin", "总编", "admin")
                admin.post(f"{base}/activate", json={"code": root_inv["code"], "password": pw}).raise_for_status()

                acc_ai = admin.post(f"{base}/publishing-accounts", json={
                    "name": "乐谈AI",
                    "platform": "xiaohongshu",
                    "positioning": "AI内容",
                    "platform_account": "letan_ai",
                }).raise_for_status().json()
                acc_food = admin.post(f"{base}/publishing-accounts", json={
                    "name": "暖暖健康研究所",
                    "platform": "xiaohongshu",
                    "positioning": "科学食养与日常养生，分享食物营养、四季食养、健康饮食",
                    "platform_account": "nuannuan_food",
                    "audience_ids": ["nutrition", "seasonal-wellness"],
                }).raise_for_status().json()
                acc_myth = admin.post(f"{base}/publishing-accounts", json={
                    "name": "乔乔敲黑板",
                    "platform": "xiaohongshu",
                    "positioning": "反差科普，常见健康误区辟谣与实用自查工具",
                    "platform_account": "qiaoqiao_myth",
                }).raise_for_status().json()
                acc_climb = admin.post(f"{base}/publishing-accounts", json={
                    "name": "四处逛逛的山水",
                    "platform": "wechat_channels",
                    "positioning": "爬山，分享运动健康知识",
                    "platform_account": "shanshui_climb",
                    "audience_ids": ["exercise"],
                }).raise_for_status().json()

                now_ts = time.time()
                curr_snap = hour_id(now_ts)
                snap_48h = curr_snap - 48 * HOUR
                snap_10d = curr_snap - 240 * HOUR

                with archive.connect() as db:
                    for s_id in (snap_10d, snap_48h, curr_snap):
                        db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (s_id, s_id + 1, s_id + 2))
                        db.execute(
                            "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (s_id, "weibo", "微博", "热搜", "https://example.com/", "fresh", "snapshot", s_id, s_id, None, 5),
                        )
                    db.execute(
                        "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                        (snap_10d, "weibo", "old10d", 901, 1, "十天前旧流感通报", "https://example.com/901", "十天前旧闻"),
                    )
                    db.execute(
                        "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                        (snap_48h, "weibo", "old48h", 902, 2, "两天前冬季泡脚养生讨论", "https://example.com/902", "48小时前热议"),
                    )
                    db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", [
                        (curr_snap, "weibo", "c1", 301, 1, "敏感突发事件触发内容拦截测试", "https://example.com/301", ""),
                        (curr_snap, "weibo", "c2", 302, 2, "多地降温医院呼吸道与咽喉干痛患者增多", "https://example.com/302", "换季降温呼吸道防护"),
                        (curr_snap, "weibo", "c3", 303, 3, "冬季吃红薯控糖与胃反酸注意事项上热搜", "https://example.com/303", "红薯食养控糖"),
                        (curr_snap, "weibo", "c4", 304, 4, "某娱乐明星红毯造型热议", "https://example.com/304", "纯娱乐八卦"),
                        (curr_snap, "weibo", "c5", 309, 5, "历史冷却测试话题：熬夜护肝自查", "https://example.com/309", "昨日已拍过的话题"),
                    ])

                # Seed old external inferences for 901 (10d ago -> must be completely excluded!) and 902 (48h ago -> evergreen!)
                admin.post("/api/v1/inferences", headers=write_hdr, json={
                    "run_id": "legacy-stale-run",
                    "model": "grok",
                    "snapshot_ids": [snap_10d, snap_48h],
                    "results": [
                        {"topic_id": 901, "direction": "healthy_living", "relevance": 0.9, "reason": "旧闻",
                         "angle": "十天前旧闻切口", "evidence": [{"snapshot_id": snap_10d, "platform": "weibo", "rank": 1}]},
                        {"topic_id": 902, "direction": "healthy_living", "relevance": 0.88, "reason": "泡脚水温",
                         "angle": "冬天泡脚不是人人适合！这3类人要当心", "evidence": [{"snapshot_id": snap_48h, "platform": "weibo", "rank": 2}]},
                    ],
                }).raise_for_status()

                # Seed 2-day-ago confirmed row on topic 309 for acc_food to test 7-day cross-day cooldown
                two_days_ago_key = (datetime.fromtimestamp(now_ts, SHANGHAI).date() - timedelta(days=2)).isoformat()
                with desk.write() as db:
                    db.execute("""
                        INSERT INTO desk_account_dispatches(
                            day_key, publishing_account_id, topic_id, snapshot_id, track, pool,
                            topic_title, short_title, selected_idx, angles_json, reason, state, origin, updated_at
                        ) VALUES (?, ?, 309, ?, 'health', 'hot', '历史冷却话题', '历史冷却', 0,
                                  '[{"title":"前天已采纳标题","desc":"说明","direction":"healthy_living","category":null}]',
                                  '前天已采纳', 'confirmed', 'glm', ?)
                    """, (two_days_ago_key, acc_food["id"], snap_48h, now_ts - 172800))

                class FakeGLMResp(io.BytesIO):
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        self.close()

                def fake_zhipu_urlopen(req, timeout=35):
                    body = json.loads(req.data.decode("utf-8"))
                    self.assertEqual(body.get("thinking"), {"type": "disabled"})
                    user_msg = json.loads(body["messages"][1]["content"])

                    # Stage 1 batch screening
                    if "topics" in user_msg:
                        tids_in_req = [t["topic_id"] for t in user_msg["topics"]]
                        if 301 in tids_in_req:
                            err_fp = io.BytesIO('{"error":{"code":"1301","message":"系统检测到输入可能包含敏感内容"}}'.encode("utf-8"))
                            raise HTTPError(req.full_url, 400, "Bad Request", {}, err_fp)
                        out_items = []
                        for t in user_msg["topics"]:
                            tid = t["topic_id"]
                            if tid == 302:
                                out_items.append({
                                    "topic_id": 302, "eligible": True, "tracks": ["health"], "scope": "broad",
                                    "anchor": "换季降温呼吸道黏膜干燥与误用药物风险", "direction": "healthy_living",
                                    "category": None, "base_angle": "降温嗓子干痛别硬扛，3步区分普通受凉与感染",
                                })
                            elif tid in (303, 309):
                                out_items.append({
                                    "topic_id": tid, "eligible": True, "tracks": ["health"], "scope": "vertical",
                                    "anchor": "薯类升糖指数与胃酸分泌调理", "direction": "healthy_living",
                                    "category": None, "base_angle": "冬天吃红薯反酸升糖？换个吃法更养胃",
                                })
                            else:
                                out_items.append({
                                    "topic_id": tid, "eligible": False, "tracks": [], "scope": "vertical",
                                    "anchor": "", "direction": "healthy_living", "category": None,
                                    "base_angle": "", "reject_reason": "纯娱乐八卦无健康锚点",
                                })
                        resp_json = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"items": out_items}, ensure_ascii=False)}}]}
                        return FakeGLMResp(json.dumps(resp_json, ensure_ascii=False).encode("utf-8"))

                    # Stage 2 per-topic persona matching & angles
                    topic_id = user_msg["topic"]["topic_id"]
                    if topic_id == 302:
                        matches = [
                            {
                                "account_id": acc_food["id"],
                                "fit_score": 92,
                                "reason": "食养定位契合换季润燥食谱",
                                "angles": [{
                                    "title": "切入点：《降温喉咙干痒别乱喝凉茶！3道润燥汤全家能喝》",
                                    "hook_who": "换季嗓子干痛怕孩子咳嗽的宝妈",
                                    "deliverable": "分寒热体质的3款家常润燥汤与忌口清单",
                                    "comment_cta": "晒出自家润燥做法或体质提问",
                                }],
                            },
                            {
                                "account_id": acc_myth["id"],
                                "fit_score": 89,
                                "reason": "反差辟谣定位契合止咳用药误区",
                                "angles": [
                                    {
                                        # Intentionally colliding duplicate with acc_food to test SequenceMatcher anti-collision!
                                        "title": "降温喉咙干痒别乱喝凉茶！3道润燥汤全家都能喝",
                                        "hook_who": "重复测试",
                                        "deliverable": "重复测试",
                                        "comment_cta": "重复测试",
                                    },
                                    {
                                        "title": "嗓子一疼就吃消炎药？这3个止咳误区越吃越严重",
                                        "hook_who": "一感冒咽痛就自己乱吃抗生素的打工人",
                                        "deliverable": "细菌与病毒咽痛自查对照表及3个停药红线",
                                        "comment_cta": "你家里药箱常备错哪一种",
                                    },
                                ],
                            },
                        ]
                    elif topic_id == 303:
                        # Vertical nutrition topic ONLY matches acc_food; acc_climb is omitted (<65 fit)
                        matches = [{
                            "account_id": acc_food["id"],
                            "fit_score": 94,
                            "reason": "精准对口日常食材升糖与脾胃调理",
                            "angles": [{
                                "title": "烤红薯比米饭还升糖？记住这3招吃对不反酸",
                                "hook_who": "爱吃红薯又怕血糖飙升或烧心的中老年与控重党",
                                "deliverable": "蒸煮烤GI值对比及放凉吃抗性淀粉实操法",
                                "comment_cta": "你平时喜欢蒸着吃还是烤着吃",
                            }],
                        }]
                    elif topic_id == 309:
                        matches = [{
                            "account_id": acc_food["id"],
                            "fit_score": 95,
                            "reason": "历史冷却话题高分测试",
                            "angles": [{
                                "title": "熬夜后喝护肝茶有用吗？食养师给你的3条补救餐单",
                                "hook_who": "加班熬夜党",
                                "deliverable": "次日早餐抗炎搭配",
                                "comment_cta": "昨晚几点睡的",
                            }],
                        }]
                    else:
                        matches = []
                    resp_json = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"matches": matches}, ensure_ascii=False)}}]}
                    return FakeGLMResp(json.dumps(resp_json, ensure_ascii=False).encode("utf-8"))

                engine = get_dispatch_engine(desk)
                with patch.dict(os.environ, {"ZHIPU_API_KEY": "test-zhipu-key", "HOTSPOT_GLM_MODEL": "glm-4.7"}):
                    with patch("easel.trends.llm_client.urlopen", side_effect=fake_zhipu_urlopen):
                        run_res = engine.run_incremental_pipeline(force_reconcile=True)
                        self.assertEqual(run_res["status"], "ok")
                        self.assertEqual(run_res["generator"], "glm-4.7")
                        self.assertGreaterEqual(run_res["stage1"]["new_eligible"], 2)

                        # Verify 301 poison pill was isolated with safety_filter while 302/303 succeeded!
                        with archive.connect() as db:
                            r301 = db.execute("SELECT eligible, reject_reason FROM desk_ai_evaluated_topics WHERE topic_id = 301").fetchone()
                            self.assertEqual(r301["eligible"], 0)
                            self.assertEqual(r301["reject_reason"], "safety_filter")

                        # Verify GET /dispatch default hides AI account (乐谈AI), hides >7d stale 901, demotes 48h 902 to evergreen
                        disp_default = admin.get(f"{base}/dispatch?day=today").raise_for_status().json()
                        self.assertTrue(disp_default["ai_status"]["enabled"])
                        self.assertEqual(disp_default["extra_account_count"], 1)
                        visible_acc_ids = {a["id"] for a in disp_default["accounts"]}
                        self.assertNotIn(acc_ai["id"], visible_acc_ids)
                        self.assertIn(acc_myth["id"], visible_acc_ids)  # "实用自查工具" stayed in health!

                        hot_ids = {t["topic_id"] for t in disp_default["hot_pool"]}
                        ever_ids = {t["topic_id"] for t in disp_default["evergreen_pool"]}
                        self.assertIn(302, hot_ids)
                        self.assertIn(303, hot_ids)
                        self.assertNotIn(304, hot_ids | ever_ids)  # Gossip rejected by Stage 1
                        self.assertNotIn(901, hot_ids | ever_ids)  # 10d zero-heat topic eliminated
                        self.assertNotIn(902, hot_ids)             # 48h topic barred from 24h hot_pool
                        self.assertIn(902, ever_ids)               # 48h topic placed in evergreen_pool

                        # Verify include_extra=true shows 乐谈AI
                        disp_with_ai = admin.get(f"{base}/dispatch?day=today&include_extra=true").raise_for_status().json()
                        self.assertIn(acc_ai["id"], {a["id"] for a in disp_with_ai["accounts"]})

                        # Verify prefix stripping, 3-question desc, anti-collision, 7d cooldown (309 excluded!), and vertical non-forcing
                        food_view = next(a for a in disp_default["accounts"] if a["id"] == acc_food["id"])
                        myth_view = next(a for a in disp_default["accounts"] if a["id"] == acc_myth["id"])
                        climb_view = next(a for a in disp_default["accounts"] if a["id"] == acc_climb["id"])

                        food_tids = {p["topic_id"] for p in food_view["picks"]}
                        self.assertIn(302, food_tids)
                        self.assertIn(303, food_tids)
                        self.assertNotIn(309, food_tids)  # 7-day cross-day cooldown blocked 309!

                        food_302 = next(p for p in food_view["picks"] if p["topic_id"] == 302)
                        myth_302 = next(p for p in myth_view["picks"] if p["topic_id"] == 302)
                        self.assertEqual(food_302["angles"][0]["title"], "降温喉咙干痒别乱喝凉茶！3道润燥汤全家能喝")
                        self.assertIn("谁会停：", food_302["angles"][0]["desc"])
                        self.assertIn("内页交付：", food_302["angles"][0]["desc"])
                        self.assertEqual(myth_302["angles"][0]["title"], "嗓子一疼就吃消炎药？这3个止咳误区越吃越严重")

                        # Vertical topic 303 was NOT force-assigned to climbing account!
                        self.assertNotIn(303, {p["topic_id"] for p in climb_view["picks"]})

                        # High-1 regression: Editing an unrelated AI account must NOT wipe out climb_view's Stage-2 rejection barrier on 303!
                        admin.put(f"{base}/publishing-accounts/{acc_ai['id']}", json={
                            "name": "乐谈AI",
                            "platform": "xiaohongshu",
                            "positioning": "AI内容与大模型实测更新",
                            "platform_account": "letan_ai",
                            "revision": acc_ai["revision"],
                        }).raise_for_status()
                        disp_after_ai_edit = admin.get(f"{base}/dispatch?day=today").raise_for_status().json()
                        climb_after_ai_edit = next(a for a in disp_after_ai_edit["accounts"] if a["id"] == acc_climb["id"])
                        self.assertNotIn(303, {p["topic_id"] for p in climb_after_ai_edit["picks"]})

                        # Lock food_302 as confirmed, then simulate next hour rolling refresh -> food_302 stays locked!
                        admin.put(f"{base}/dispatch/items/{food_302['id']}", json={"state": "confirmed"}).raise_for_status()
                        admin.post(f"{base}/dispatch/refresh", json={"day": "today", "use_grok": True}).raise_for_status()
                        after_roll = admin.get(f"{base}/dispatch?day=today").raise_for_status().json()
                        food_after = next(a for a in after_roll["accounts"] if a["id"] == acc_food["id"])
                        kept_302 = next(p for p in food_after["picks"] if p["topic_id"] == 302)
                        self.assertEqual(kept_302["state"], "confirmed")


if __name__ == "__main__":
    unittest.main()
