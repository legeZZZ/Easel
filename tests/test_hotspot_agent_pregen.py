"""End-to-end tests for V8 Phase 2: Branch Agency Daily Ready-to-Publish Finished Post + Free Creation Dual Mode."""
from __future__ import annotations

import io
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

from easel.trends import agent_studio, agent_studio_pregen
from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk


class BranchDailyPregenTests(unittest.TestCase):
    def setUp(self):
        self.env_patcher = patch.dict(
            os.environ,
            {
                "ZHIPU_API_KEY": "",
                "XAI_API_KEY": "",
                "HOTSPOT_WEB_SEARCH_ENABLED": "0",
            },
        )
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "pregen_test.sqlite3"
        self.archive = HotspotArchive(self.db_path)
        self.desk = EditorialDesk(self.archive, team_owner_username="hq_super")
        self.settings = CloudSettings(self.db_path, token_hex(), token_hex(), team_owner_username="hq_super")
        self.app = create_app(self.settings, schedule=False)
        self.pw = "BranchReady2026!#"

    def tearDown(self):
        self.tmpdir.cleanup()

    def _activate_member(self, username: str, display_name: str, role: str = "agent", org: str = "江苏") -> tuple[TestClient, dict]:
        inv = self.desk.invite(username, display_name, role, org=org)
        client = TestClient(self.app, base_url="https://testserver")
        resp = client.post("/api/v1/desk/activate", json={"code": inv["code"], "password": self.pw})
        self.assertEqual(resp.status_code, 200, resp.text)
        return client, resp.json()

    def test_branch_only_pregen_dormancy_pause_quota_isolation_anticollision_and_zip_download(self):
        # 1. HQ member vs 3 Jiangsu branch members (2 active with identical copied persona, 1 dormant > 5d)
        hq_client, hq_user = self._activate_member("hq_super", "总部管理员", role="admin", org="总部")
        js_client1, js_user1 = self._activate_member("js_agent_1", "江苏小李", role="agent", org="江苏")
        js_client2, js_user2 = self._activate_member("js_agent_2", "江苏小王", role="agent", org="江苏")
        dormant_client, dormant_user = self._activate_member("js_dormant", "休眠老张", role="agent", org="江苏")
        self.addCleanup(hq_client.close)
        self.addCleanup(js_client1.close)
        self.addCleanup(js_client2.close)
        self.addCleanup(dormant_client.close)

        shared_capsule_pos = "分享全家好好吃饭、好好睡觉与热搜健康真相的日常避坑笔记"

        hq_acc = hq_client.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "xiaohongshu",
                "name": "总部测试号",
                "platform_account": "hq_xhs_01",
                "positioning": shared_capsule_pos,
            },
        ).raise_for_status().json()

        # Agent 1 registers BOTH Xiaohongshu & WeChat Channels -> scheduled pregen MUST only auto-run primary Xiaohongshu!
        js_acc1_xhs = js_client1.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "xiaohongshu",
                "name": "小李健康手账",
                "platform_account": "li_xhs_01",
                "positioning": shared_capsule_pos,
            },
        ).raise_for_status().json()
        js_client1.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "wechat_channels",
                "name": "小李视频号",
                "platform_account": "li_wx_01",
                "positioning": shared_capsule_pos,
            },
        ).raise_for_status()

        js_acc2_xhs = js_client2.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "xiaohongshu",
                "name": "小王健康手账",
                "platform_account": "wang_xhs_01",
                "positioning": shared_capsule_pos,
            },
        ).raise_for_status().json()

        dormant_acc = dormant_client.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "xiaohongshu",
                "name": "老张断更号",
                "platform_account": "zhang_xhs_01",
                "positioning": shared_capsule_pos,
            },
        ).raise_for_status().json()

        # Backdate dormant_user's activity & account updated_at to 7 days ago (> 5d threshold)
        seven_days_ago = time.time() - 7 * 86400.0
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE desk_activity SET occurred_at = ? WHERE account_id = ?", (seven_days_ago, dormant_user["id"]))
            conn.execute("UPDATE desk_publishing_accounts SET created_at = ?, updated_at = ? WHERE id = ?", (seven_days_ago, seven_days_ago, dormant_acc["id"]))
            conn.commit()

        # HQ bootstrap MUST have daily_ready_enabled=False and 403 on manual daily-ready endpoint
        hq_boot = hq_client.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
        self.assertFalse(hq_boot["daily_ready_enabled"])
        hq_forbid = hq_client.post("/api/v1/desk/agent-studio/daily-ready/generate", json={"publishing_account_id": hq_acc["id"]})
        self.assertEqual(hq_forbid.status_code, 403)

        # Dormant account BEFORE wakeup shows status='dormant' in /daily-ready (check via direct DB before /bootstrap touches activity)
        with self.desk.archive.connect() as db:
            pre_pkgs = agent_studio_pregen.get_daily_packages_for_accounts(db, [dormant_acc["id"]])
        self.assertEqual(pre_pkgs[str(dormant_acc["id"])]["status"], "dormant")

        # 2. Run morning scheduled pre-generation batch with mocked Dreamina upstream
        task_counter = 0

        def fake_submit(prompt: str, size: str = "1080x1440") -> str:
            nonlocal task_counter
            task_counter += 1
            return f"pregen-task-{task_counter}"

        def fake_query(task_id: str) -> dict:
            return {
                "status": "SUCCESS",
                "image_url": f"https://p3-dreamina-sign.byteimg.com/tos-cn-i-tb4s082cfz/{task_id}.jpg",
                "fail_reason": "",
            }

        # Valid fake JPEG bytes for ZIP package test
        fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

        with patch("easel.trends.agent_studio.verify_safe_image_url", side_effect=lambda u: u):
            batch_res = agent_studio_pregen.run_daily_branch_pregen_step(
                self.desk,
                max_accounts=10,
                submit_image_fn=fake_submit,
                query_image_fn=fake_query,
                image_poll_interval=0.02,
            )

        # Exactly 2 accounts should be processed: js_acc1_xhs and js_acc2_xhs!
        # (HQ skipped, js_agent_1's secondary WeChat Channels skipped, dormant_user skipped!)
        self.assertEqual(batch_res["processed"], 2)
        self.assertEqual(batch_res["ready"], 2)

        # Re-running scheduled step on the same day is 100% idempotent (0 new accounts processed)
        batch_again = agent_studio_pregen.run_daily_branch_pregen_step(
            self.desk,
            max_accounts=10,
            submit_image_fn=fake_submit,
            query_image_fn=fake_query,
            image_poll_interval=0.02,
        )
        self.assertEqual(batch_again["processed"], 0)

        # 3. Verify bootstrap for js_client1 & js_client2: ready finished posts, anti-collision topics, and 0 manual quota deducted!
        b1 = js_client1.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
        b2 = js_client2.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
        self.assertTrue(b1["daily_ready_enabled"])
        pkg1 = b1["daily_packages"][str(js_acc1_xhs["id"])]
        pkg2 = b2["daily_packages"][str(js_acc2_xhs["id"])]
        self.assertEqual(pkg1["status"], "ready")
        self.assertEqual(pkg2["status"], "ready")
        # Anti-collision: same org + identical copied persona MUST NOT pick the same topic_title!
        self.assertNotEqual(pkg1["topic_title"], pkg2["topic_title"])
        # Manual quota MUST remain completely untouched (used == 0)!
        self.assertEqual(b1["quota"]["used"], 0)
        self.assertEqual(b1["quota"]["remaining"], b1["quota"]["limit"])

        # Free Creation ALSO remains 100% available alongside ready-made package!
        free_post = js_client1.post(
            "/api/v1/desk/agent-studio/posts",
            json={
                "publishing_account_id": js_acc1_xhs["id"],
                "source_kind": "question",
                "source_input": "客户问体检甘油三酯轻度偏高怎么调理与投保",
            },
        ).raise_for_status().json()
        self.assertNotEqual(free_post["id"], pkg1["post"]["id"])

        # 1-click ZIP download works straight on the pre-generated finished post!
        with patch("easel.trends.agent_studio.fetch_safe_image_bytes", return_value=(fake_jpeg, "image/jpeg")):
            zresp = js_client1.get(f"/api/v1/desk/agent-studio/posts/{pkg1['post']['id']}/package")
            self.assertEqual(zresp.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(zresp.content), "r") as zf:
                names = zf.namelist()
                self.assertIn("01-封面.jpg", names)
                self.assertIn("发布文案与首评.txt", names)

        # 4. Verify deleting a pre-generated post transitions package status to 'deleted' cleanly (no null crash!)
        js_client2.delete(f"/api/v1/desk/agent-studio/posts/{pkg2['post']['id']}").raise_for_status()
        after_del = js_client2.get(f"/api/v1/desk/agent-studio/daily-ready?account_id={js_acc2_xhs['id']}").raise_for_status().json()
        self.assertEqual(after_del["package"]["status"], "deleted")
        self.assertIsNone(after_del["package"]["post"])

        # 5. Verify 1-click wakeup on dormant account restores activity and generates finished package!
        with patch("easel.trends.agent_studio.verify_safe_image_url", side_effect=lambda u: u):
            woken_pkg = agent_studio_pregen.trigger_manual_daily_ready_wakeup(
                self.desk,
                actor=dormant_user,
                publishing_account_id=dormant_acc["id"],
                run_synchronously=True,
                submit_image_fn=fake_submit,
                query_image_fn=fake_query,
                image_poll_interval=0.02,
            )
        self.assertEqual(woken_pkg["status"], "ready")
        self.assertIsNotNone(woken_pkg["post"])

        # 6. Verify org cascade across all tables & clean SQLite foreign_key_check
        self.desk.update_member(js_user1["id"], {"org": "浙江"}, hq_user)
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            pkg_org = conn.execute(
                "SELECT org FROM desk_agent_daily_packages WHERE publishing_account_id = ?",
                (js_acc1_xhs["id"],),
            ).fetchone()["org"]
            self.assertEqual(pkg_org, "浙江")
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            self.assertEqual(fk_issues, [])

    def test_live_hotspot_picker_async_http_wakeup_and_partial_to_ready_promotion(self):
        gd_client, gd_user = self._activate_member("gd_runner", "广东阿杰", role="agent", org="广东")
        self.addCleanup(gd_client.close)
        gd_acc = gd_client.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "xiaohongshu",
                "name": "阿杰夜跑笔记",
                "platform_account": "ajie_run_01",
                "positioning": "爱跑步健身的职场人，常分享运动护膝与体能恢复避坑",
            },
        ).raise_for_status().json()

        # Seed a verified live hotspot in hourly_runs + hourly_sources + hourly_entries + desk_ai_topic_profiles
        now = time.time()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("INSERT INTO hourly_runs(id, started_at, completed_at) VALUES (1001, ?, ?)", (now, now))
            conn.execute(
                """
                INSERT INTO hourly_sources(snapshot_id, platform, label, provider, board_url, status, time_basis, data_at, checked_at, item_count)
                VALUES (1001, 'weibo', '微博热搜', 'live', 'https://s.weibo.com', 'fresh', 'now', ?, ?, 1)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO hourly_entries(snapshot_id, platform, item_id, topic_id, rank, title, url, summary)
                VALUES (1001, 'weibo', 'item_1', 8801, 3, '32岁小伙坚持夜跑减肥半个月膝盖积液无法下蹲', 'https://s.weibo.com/1', '夜跑过量导致滑膜积液')
                """
            )
            conn.execute(
                """
                INSERT INTO desk_ai_topic_profiles(topic_id, curated_eligible, tracks_json, one_liner, what_happened, public_focus, source_status, evaluated_at)
                VALUES (8801, 1, '["health"]', '小伙夜跑半月致膝盖积液', '32岁小伙每晚硬跑5公里半个月后膝关节积液无法下蹲', '大体重跑步伤膝与恢复', 'web_verified', ?)
                """,
                (now,),
            )
            conn.commit()

        # Simulate cards 1..2 succeeding immediately while final card stays PROCESSING -> package becomes 'partial'
        submitted: list[str] = []

        def fake_submit(prompt: str, size: str = "1080x1440") -> str:
            tid = f"async-task-{len(submitted) + 1}"
            submitted.append(tid)
            return tid

        def fake_partial_query(task_id: str) -> dict:
            if task_id.endswith("-3") or task_id.endswith("-4"):
                return {"status": "PROCESSING", "image_url": "", "fail_reason": ""}
            return {
                "status": "SUCCESS",
                "image_url": f"https://p3-dreamina-sign.byteimg.com/tos-cn-i-tb4s082cfz/{task_id}.jpg",
                "fail_reason": "",
            }

        orig_exec = agent_studio_pregen.execute_daily_package_pipeline
        with (
            patch("easel.trends.agent_studio.verify_safe_image_url", side_effect=lambda u: u),
            patch("easel.trends.agent_studio.submit_dreamina_image_upstream", side_effect=fake_submit),
            patch("easel.trends.agent_studio.query_dreamina_task_upstream", side_effect=fake_partial_query),
            patch.object(
                agent_studio_pregen,
                "execute_daily_package_pipeline",
                side_effect=lambda *a, **kw: orig_exec(
                    *a, **{**kw, "image_poll_interval": 0.02, "image_poll_timeout": 0.06}
                ),
            ),
        ):
            t0 = time.perf_counter()
            resp = gd_client.post(
                "/api/v1/desk/agent-studio/daily-ready/generate",
                json={"publishing_account_id": gd_acc["id"]},
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertLess(elapsed_ms, 500.0)  # Non-blocking async start!

            # Wait briefly for background daemon thread to finish partial state
            deadline = time.time() + 5.0
            pkg = None
            while time.time() < deadline:
                poll_r = gd_client.get(f"/api/v1/desk/agent-studio/daily-ready?account_id={gd_acc['id']}").raise_for_status().json()
                pkg = poll_r["package"]
                if pkg["status"] in ("partial", "ready"):
                    break
                time.sleep(0.05)

            self.assertIsNotNone(pkg)
            self.assertEqual(pkg["source_kind"], "hotspot")
            self.assertIn("夜跑", pkg["topic_title"])
            self.assertEqual(pkg["status"], "partial")

        # Now when client polls remaining PROCESSING tasks via GET /tasks/{task_id} and upstream finishes, package MUST auto-promote to 'ready'!
        def fake_all_done_query(task_id: str) -> dict:
            return {
                "status": "SUCCESS",
                "image_url": f"https://p3-dreamina-sign.byteimg.com/tos-cn-i-tb4s082cfz/{task_id}.jpg",
                "fail_reason": "",
            }

        with (
            patch("easel.trends.agent_studio.verify_safe_image_url", side_effect=lambda u: u),
            patch("easel.trends.agent_studio.query_dreamina_task_upstream", side_effect=fake_all_done_query),
        ):
            for c in pkg["post"]["cards"]:
                if c["image_status"] != "success" and c["active_task_id"]:
                    gd_client.get(f"/api/v1/desk/agent-studio/tasks/{c['active_task_id']}").raise_for_status()

        promoted = gd_client.get(f"/api/v1/desk/agent-studio/daily-ready?account_id={gd_acc['id']}").raise_for_status().json()
        self.assertEqual(promoted["package"]["status"], "ready")

    def test_online_llm_pregen_preserves_v8_traffic_and_bridge_hooks_without_fallback_degradation(self):
        """Regression test for [Blocker-A]: online ZHIPU_API_KEY path must pass keyword-only fallback_list cleanly."""
        zj_client, zj_user = self._activate_member("zj_mom", "浙江林姐", role="agent", org="浙江")
        self.addCleanup(zj_client.close)
        zj_acc = zj_client.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "platform": "xiaohongshu",
                "name": "林姐家庭健康备忘",
                "platform_account": "lin_zj_01",
                "positioning": "操心一家老小健康的二胎宝妈，常分享体检筛查与就医留单大白话清单",
            },
        ).raise_for_status().json()

        purposes_called: list[str] = []

        def fake_online_llm(sys_prompt: str, payload: dict, **kwargs):
            purpose = kwargs.get("purpose", "")
            purposes_called.append(purpose)
            if purpose == "agent_studio_pregen_ideas":
                return (
                    {
                        "ideas": [
                            {"title": "带娃看急诊忘留这3张纸，报销白跑两趟", "why_fit": "二胎宝妈高频就医留单痛点"},
                        ]
                    },
                    "glm-5.3-flash",
                )
            if purpose == "agent_studio_pregen_angles":
                return (
                    {
                        "angles": [
                            {
                                "hook_type": "留单省钱清单",
                                "draft_title": "带娃看夜间急诊，这3张单子少一张都难报",
                                "traffic_hook": "🔥急诊发票没附费用明细清单，回去补打要排半天队",
                                "bridge_hook": "🌉病历写清突发高热或外力扭伤时间线，门急诊报销不卡壳",
                                "core_thesis": "拆清少儿夜间急诊必留三张单据与病历描述要点",
                                "who_stops": "刚带娃跑过夜间急诊的宝妈",
                                "inner_value": "首页拆三张必留单据，尾页给病历描述与拍照归档顺序",
                                "who_replies": "报自家上次急诊花了多少钱",
                            },
                            {
                                "hook_type": "备选切口2",
                                "draft_title": "孩子半夜发烧去检查，先拍齐这三张纸",
                                "traffic_hook": "🔥电子发票加明细单缺一不可",
                                "bridge_hook": "🌉医保统筹与少儿门急诊险衔接顺序",
                                "core_thesis": "少儿夜间就医单据收纳",
                                "who_stops": "二胎宝妈",
                                "inner_value": "三张纸收纳法",
                                "who_replies": "报数互动",
                            },
                            {
                                "hook_type": "备选切口3",
                                "draft_title": "少儿急诊报销总卡壳？多半漏了这张纸",
                                "traffic_hook": "🔥机打病历本别随手塞包底丢了",
                                "bridge_hook": "🌉先走医保再报商保少儿门急诊险",
                                "core_thesis": "急诊单据防丢指南",
                                "who_stops": "宝妈群体",
                                "inner_value": "理赔单据清单",
                                "who_replies": "评论区打卡",
                            },
                        ]
                    },
                    "glm-5.3-flash",
                )
            if purpose == "agent_studio_pregen_post":
                return (
                    {
                        "title_options": ["带娃看夜间急诊，这3张单子少一张都难报"],
                        "cards": [
                            {
                                "page_no": 1,
                                "role": "cover",
                                "card_layout": "split_vs",
                                "headline": "急诊单据别乱扔",
                                "subtext": "只留一张发票｜缺明细白跑两趟",
                                "visual_concept": "木桌左侧单张皱折收费凭条，右侧整齐牛皮档案袋配三张色块单据微距",
                                "blocks": [],
                                "bottom_bar": "看下页留单清单 →",
                            },
                            {
                                "page_no": 2,
                                "role": "content",
                                "card_layout": "info_blocks",
                                "headline": "离院前必核对3样原件",
                                "subtext": "手机当场拍进相册建个文件夹最稳",
                                "visual_concept": "三格清晰单据核对示意框",
                                "blocks": [
                                    {"icon_hint": "病历折页线性符号", "title": "机打门急诊病历", "desc": "核对主诉写清突发症状时间与起因，别留空白页"},
                                    {"icon_hint": "票据印章线性符号", "title": "电子发票加明细", "desc": "自助机或小程序把电子发票和费用明细清单一起存好"},
                                ],
                                "bottom_bar": "看下页报销衔接 →",
                            },
                            {
                                "page_no": 3,
                                "role": "summary",
                                "card_layout": "checklist_card",
                                "headline": "顺手存：宝妈留单3步卡",
                                "subtext": "照着做一次备齐不返工",
                                "visual_concept": "一页纸翠绿勾选备忘清单",
                                "blocks": [
                                    {"icon_hint": "手机相册线性符号", "title": "离院前拍原件", "desc": "病历、发票、检查报告现场拍清晰原图防热敏纸褪色"},
                                    {"icon_hint": "档案夹线性符号", "title": "内行报销顺序", "desc": "先走少儿医保门诊统筹结算，剩余自付再交0免赔少儿门急诊险"},
                                ],
                                "bottom_bar": "日常科普仅供参考",
                            },
                        ],
                        "caption_body": (
                            "半夜带娃跑急诊本来就手忙脚乱，很多宝妈结完账只揣了张发票回家，等后面想走少儿门急诊险报销时才发现缺了费用明细清单或机打病历。"
                            "记住离院前花30秒用手机把门急诊病历、电子发票和费用明细单拍进专门相册，既防热敏纸褪色，后面办报销也一次顺过不折腾。"
                        ),
                        "hashtags": ["少儿门急诊险", "宝妈就医清单", "儿童健康档案"],
                        "first_comment": "你家娃上次看急诊单据都留全了吗？全留好的扣1，丢过单子的扣2！",
                    },
                    "glm-5.3-flash",
                )
            if purpose == "agent_studio_verifier":
                return ({"verdict": "PASS", "defects": []}, "glm-5.3-flash")
            if purpose == "agent_studio_visual_director":
                return (
                    {
                        "suite_style_spec": {
                            "archetype": "desk_document_editorial",
                            "palette_desc": "明亮奶油暖白铜版纸底",
                            "typography_desc": "深炭黑粗黑体主标题",
                        },
                        "card_prompts": [],
                    },
                    "glm-5.3-flash",
                )
            raise AssertionError(f"Unexpected purpose: {purpose}")

        online_seq = 0

        def fake_online_submit(p: str, s: str = "1080x1440") -> str:
            nonlocal online_seq
            online_seq += 1
            return f"online-task-{online_seq}"

        with (
            patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-online-key", "HOTSPOT_WEB_SEARCH_ENABLED": "0"}),
            patch("easel.trends.agent_studio_pregen.call_llm_json", side_effect=fake_online_llm),
            patch("easel.trends.agent_studio.verify_safe_image_url", side_effect=lambda u: u),
        ):
            res = agent_studio_pregen.run_daily_branch_pregen_step(
                self.desk,
                max_accounts=2,
                submit_image_fn=fake_online_submit,
                query_image_fn=lambda tid: {
                    "status": "SUCCESS",
                    "image_url": f"https://p3-dreamina-sign.byteimg.com/tos-cn-i-tb4s082cfz/{tid}.jpg",
                    "fail_reason": "",
                },
                image_poll_interval=0.02,
            )

        self.assertEqual(res["processed"], 1)
        self.assertEqual(res["ready"], 1)
        self.assertIn("agent_studio_pregen_angles", purposes_called)
        self.assertIn("agent_studio_pregen_post", purposes_called)
        boot = zj_client.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
        pkg = boot["daily_packages"][str(zj_acc["id"])]
        self.assertEqual(pkg["status"], "ready")
        # MUST preserve real LLM V8 hooks & title (NOT degraded to fallback_angles[0])!
        self.assertEqual(pkg["post"]["selected_title"], "带娃看夜间急诊，这3张单子少一张都难报")
        self.assertIn("费用明细清单", pkg["post"]["selected_angle"]["traffic_hook"])
        self.assertIn("少儿门急诊险", pkg["post"]["caption_body"])
        self.assertIn("0免赔少儿门急诊险", pkg["post"]["cards"][2]["blocks"][1]["desc"])


if __name__ == "__main__":
    unittest.main()
