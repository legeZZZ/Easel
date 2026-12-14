from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from secrets import token_hex
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from easel.trends import agent_studio
from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import DeskError, EditorialDesk
from easel.trends.llm_client import ContentSafetyFilterError


class AgentStudioTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "hotspots.sqlite3"
        self.archive = HotspotArchive(self.db_path)
        self.desk = EditorialDesk(self.archive)
        self.settings = CloudSettings(self.db_path, token_hex(), token_hex(), team_owner_username="hq_admin")
        self.app = create_app(self.settings, schedule=False)
        self.pw = "AgentStudio2026!#"

    def tearDown(self):
        self.tmpdir.cleanup()

    def _activate_member(self, username: str, display_name: str, role: str, org: str = "总部") -> TestClient:
        inv = self.desk.invite(username, display_name, role, org=org)
        client = TestClient(self.app, base_url="https://testserver")
        resp = client.post("/api/v1/desk/activate", json={"code": inv["code"], "password": self.pw})
        self.assertEqual(resp.status_code, 200, resp.text)
        return client

    def test_zero_account_cold_start_persona_account_sync_and_ownership_guard(self):
        with (
            self._activate_member("gd_agent1", "林姐", "agent", org="广东") as agent1,
            self._activate_member("gd_agent2", "小陈", "agent", org="广东") as agent2,
        ):
            boot = agent1.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
            self.assertEqual(boot["actor"]["org"], "广东")
            self.assertEqual(boot["personas"], [])
            self.assertGreaterEqual(len(boot["presets"]["identity_tags"]), 4)

            hs = agent1.get("/api/v1/desk/agent-studio/hotspots").raise_for_status().json()
            self.assertGreaterEqual(len(hs["items"]), 3)

            # Cold start without publishing account succeeds
            gen = agent1.post(
                "/api/v1/desk/agent-studio/personas/generate",
                json={
                    "name": "林姐聊保障",
                    "identity_tags": ["资深健康保障顾问", "二胎宝妈"],
                    "experience_note": "一线服务家庭6年，帮上百家庭理清旧保单",
                    "target_audiences": ["给孩子配保障的新手爸妈"],
                    "focus_topics": ["家庭保障避坑与配置思路"],
                    "tone_style": "实在唠嗑",
                },
            ).raise_for_status().json()
            preview = gen["preview"]
            saved = agent1.post(
                "/api/v1/desk/agent-studio/personas",
                json={
                    "name": preview["name"],
                    "identity_tags": preview["identity_tags"],
                    "experience_note": preview["experience_note"],
                    "target_audiences": preview["target_audiences"],
                    "focus_topics": preview["focus_topics"],
                    "tone_style": preview["tone_style"],
                    "visual_style": "warm_desk",
                    "positioning_summary": preview["positioning_summary"],
                    "bio_suggestion": preview["bio_suggestion"],
                    "columns": preview["columns"],
                    "voice_sample": preview["voice_sample"],
                    "compliance_tips": preview["compliance_tips"],
                },
            ).raise_for_status().json()
            self.assertIsNone(saved["publishing_account_id"])
            self.assertEqual(saved["org"], "广东")

            # Register own publishing account and bind -> increments revision and syncs positioning
            own_acc = agent1.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "林姐的家庭笔记",
                    "platform_account": "linjie_xhs_01",
                    "positioning": "初始定位",
                },
            ).raise_for_status().json()
            self.assertEqual(own_acc["revision"], 1)

            other_acc = agent2.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "小陈说保障",
                    "platform_account": "xiaochen_xhs_02",
                    "positioning": "小陈原定位",
                },
            ).raise_for_status().json()

            # Binding colleague's publishing_account_id must be rejected with 403
            forbidden = agent1.put(
                f"/api/v1/desk/agent-studio/personas/{saved['id']}",
                json={
                    "name": "林姐聊保障",
                    "publishing_account_id": other_acc["id"],
                    "positioning_summary": "企图覆盖他人定位",
                    "bio_suggestion": "简介",
                },
            )
            self.assertEqual(forbidden.status_code, 403)

            # Binding own account updates positioning and increments revision safely
            updated = agent1.put(
                f"/api/v1/desk/agent-studio/personas/{saved['id']}",
                json={
                    "name": "林姐聊保障",
                    "publishing_account_id": own_acc["id"],
                    "positioning_summary": "专注二胎家庭保障避坑与就医清单整理",
                    "bio_suggestion": preview["bio_suggestion"],
                    "columns": preview["columns"],
                },
            ).raise_for_status().json()
            self.assertEqual(updated["publishing_account_id"], own_acc["id"])
            refreshed_accs = agent1.get("/api/v1/desk/publishing-accounts?scope=mine").raise_for_status().json()["items"]
            self.assertEqual(refreshed_accs[0]["positioning"], "专注二胎家庭保障避坑与就医清单整理")
            self.assertEqual(refreshed_accs[0]["revision"], 2)

    def test_lateral_and_cross_org_isolation_plus_safety_filter_and_compliance_scan(self):
        with (
            self._activate_member("gd_a", "广东甲", "agent", org="广东") as gd_a,
            self._activate_member("gd_b", "广东乙", "agent", org="广东") as gd_b,
            self._activate_member("gd_ed", "广东督导", "editor", org="广东") as gd_ed,
            self._activate_member("js_ed", "江苏督导", "editor", org="江苏") as js_ed,
        ):
            post = gd_a.post(
                "/api/v1/desk/agent-studio/posts",
                json={
                    "source_kind": "question",
                    "source_input": "医保个人账户家庭共济怎么绑定给父母用？",
                },
            ).raise_for_status().json()
            post_id = post["id"]
            self.assertEqual(len(post["cards"]), 4)

            # Same-province colleague agent MUST NOT read or edit private post (404)
            self.assertEqual(gd_b.get(f"/api/v1/desk/agent-studio/posts/{post_id}").status_code, 404)
            self.assertEqual(gd_b.delete(f"/api/v1/desk/agent-studio/posts/{post_id}").status_code, 404)

            # Cross-province editor MUST NOT read Guangdong post or org bootstrap
            self.assertEqual(js_ed.get(f"/api/v1/desk/agent-studio/posts/{post_id}").status_code, 404)
            self.assertEqual(js_ed.get("/api/v1/desk/agent-studio/bootstrap?scope=org&org=广东").status_code, 403)

            # Same-province editor CAN read in org review mode, but CANNOT mutate or spend agent's quota
            self.assertEqual(gd_ed.get(f"/api/v1/desk/agent-studio/posts/{post_id}").status_code, 200)
            org_boot = gd_ed.get("/api/v1/desk/agent-studio/bootstrap?scope=org").raise_for_status().json()
            self.assertEqual(len(org_boot["posts"]), 1)
            self.assertEqual(
                gd_ed.post(f"/api/v1/desk/agent-studio/posts/{post_id}/cards/1/image", json={}).status_code,
                404,
            )

            # Compliance notices highlight medical / promotional risk words after manual edit
            edited = gd_a.put(
                f"/api/v1/desk/agent-studio/posts/{post_id}",
                json={
                    "selected_title": post["selected_title"],
                    "title_options": post["title_options"],
                    "visual_style": "warm_desk",
                    "cards": [
                        {"page_no": c["page_no"], "role": c["role"], "headline": c["headline"], "subtext": c["subtext"], "scene_desc": c["scene_desc"]}
                        for c in post["cards"]
                    ],
                    "caption_body": "建议去三甲心内科遵医嘱开医疗处方，这款保障100%赔，不懂私信我。",
                    "hashtags": ["医保共济"],
                    "first_comment": "欢迎讨论",
                },
            ).raise_for_status().json()
            self.assertEqual(len(edited["compliance_notices"]), 2)

            # Zhipu 1301 ContentSafetyFilterError returns friendly 422 instead of 500
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key-for-1301-test"}),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=ContentSafetyFilterError("1301 blocked")),
            ):
                blocked = gd_a.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={"source_kind": "question", "source_input": "触发敏感拦截词测试"},
                )
                self.assertEqual(blocked.status_code, 422)
                self.assertIn("日常白话", blocked.json()["detail"])

    def test_concurrent_quota_reservation_refund_and_delete_preservation(self):
        inv = self.desk.invite("quota_agent", "配额测试员", "agent", org="上海")
        with TestClient(self.app, base_url="https://testserver") as setup_client:
            setup_client.post("/api/v1/desk/activate", json={"code": inv["code"], "password": self.pw}).raise_for_status()
            session_cookies = dict(setup_client.cookies)
            created = [
                setup_client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={"source_kind": "question", "source_input": f"测试配额稿件 {i}"},
                ).raise_for_status().json()
                for i in range(3)
            ]

        import threading
        import time as _time
        cnt_lock = threading.Lock()
        call_counter = {"count": 0}

        def fake_submit(prompt: str, size: str = "1776x2368") -> str:
            _time.sleep(0.04)
            with cnt_lock:
                call_counter["count"] += 1
                idx = call_counter["count"]
            return f"task-concurrent-{idx}"

        targets = [(created[i // 4]["id"], (i % 4) + 1) for i in range(10)]

        def worker(pair: tuple[int, int]) -> int:
            pid, pno = pair
            with TestClient(self.app, base_url="https://testserver", cookies=session_cookies) as c:
                r = c.post(f"/api/v1/desk/agent-studio/posts/{pid}/cards/{pno}/image", json={})
                return r.status_code

        with (
            patch.dict(os.environ, {"HOTSPOT_DREAMINA_DAILY_LIMIT": "3"}),
            patch("easel.trends.agent_studio.submit_dreamina_image_upstream", side_effect=fake_submit),
        ):
            with ThreadPoolExecutor(max_workers=10) as pool:
                codes = list(pool.map(worker, targets))

            self.assertEqual(codes.count(200), 3, f"Unexpected status codes: {codes}")
            self.assertEqual(codes.count(429), 7, f"Unexpected status codes: {codes}")
            self.assertEqual(call_counter["count"], 3)

            # Deleting post MUST NOT refund used quota (ON DELETE SET NULL)
            with TestClient(self.app, base_url="https://testserver", cookies=session_cookies) as c:
                c.delete(f"/api/v1/desk/agent-studio/posts/{created[0]['id']}").raise_for_status()
                still_limited = c.post(f"/api/v1/desk/agent-studio/posts/{created[2]['id']}/cards/4/image", json={})
                self.assertEqual(still_limited.status_code, 429)

        # Upstream submission failure MUST automatically refund reservation (RESERVE_FAILED)
        with (
            patch.dict(os.environ, {"HOTSPOT_DREAMINA_DAILY_LIMIT": "4"}),
            patch("easel.trends.agent_studio.submit_dreamina_image_upstream", side_effect=DeskError("上游繁忙", 502)),
            TestClient(self.app, base_url="https://testserver", cookies=session_cookies) as c,
        ):
            fail_resp = c.post(f"/api/v1/desk/agent-studio/posts/{created[2]['id']}/cards/4/image", json={})
            self.assertEqual(fail_resp.status_code, 502)
            boot = c.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
            self.assertEqual(boot["quota"]["used"], 3)
            self.assertEqual(boot["quota"]["remaining"], 1)

    def test_ssrf_defenses_task_fencing_and_text_edit_preserves_images(self):
        with self._activate_member("sec_agent", "安全测试员", "agent", org="北京") as client:
            post = client.post(
                "/api/v1/desk/agent-studio/posts",
                json={"source_kind": "question", "source_input": "家庭体检报告整理技巧"},
            ).raise_for_status().json()
            pid = post["id"]

            # 1. Second-order SSRF block: PUT /posts/{id} rejects injected image_url field (422 extra_forbidden)
            injected_cards = [
                {
                    "page_no": c["page_no"],
                    "role": c["role"],
                    "headline": c["headline"],
                    "subtext": c["subtext"],
                    "scene_desc": c["scene_desc"],
                    "image_url": "https://evil.example.com/ssrf.jpg",
                }
                for c in post["cards"]
            ]
            bad_put = client.put(
                f"/api/v1/desk/agent-studio/posts/{pid}",
                json={
                    "selected_title": post["selected_title"],
                    "visual_style": "warm_desk",
                    "cards": injected_cards,
                    "caption_body": post["caption_body"],
                },
            )
            self.assertEqual(bad_put.status_code, 422)

            # 2. Task fencing: late T1 result must not overwrite newer T2 task on page 1
            with patch("easel.trends.agent_studio.submit_dreamina_image_upstream", side_effect=["task-T1", "task-T2"]):
                client.post(f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/image", json={"force_regenerate": True}).raise_for_status()
                client.post(f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/image", json={"force_regenerate": True}).raise_for_status()

            safe_url_t1 = "https://iobs-download-jkx-sz.pingan.com.cn/download/ehis-content-dmz-prd/old-t1.jpg"
            safe_url_t2 = "https://iobs-download-jkx-sz.pingan.com.cn/download/ehis-content-dmz-prd/new-t2.jpg"
            public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("140.205.94.189", 443))]

            with (
                patch("socket.getaddrinfo", return_value=public_dns),
                patch(
                    "easel.trends.agent_studio.query_dreamina_task_upstream",
                    return_value={"status": "SUCCESS", "image_url": safe_url_t1, "fail_reason": ""},
                ),
            ):
                t1_res = client.get("/api/v1/desk/agent-studio/tasks/task-T1").raise_for_status().json()
                # T1 completed in tasks table, but card 1 must still wait on active task-T2!
                self.assertEqual(t1_res["card"]["active_task_id"], "task-T2")
                self.assertEqual(t1_res["card"]["image_status"], "processing")

            with (
                patch("socket.getaddrinfo", return_value=public_dns),
                patch(
                    "easel.trends.agent_studio.query_dreamina_task_upstream",
                    return_value={"status": "SUCCESS", "image_url": safe_url_t2, "fail_reason": ""},
                ),
            ):
                t2_res = client.get("/api/v1/desk/agent-studio/tasks/task-T2").raise_for_status().json()
                self.assertEqual(t2_res["card"]["image_status"], "success")
                self.assertIn("/cards/1/file?disposition=inline", t2_res["card"]["preview_url"])

            # 3. Editing post text MUST preserve ready image state on card 1
            after_edit = client.put(
                f"/api/v1/desk/agent-studio/posts/{pid}",
                json={
                    "selected_title": "手改后的新标题",
                    "visual_style": "warm_desk",
                    "cards": [
                        {"page_no": c["page_no"], "role": c["role"], "headline": f"新大字{c['page_no']}", "subtext": c["subtext"], "scene_desc": c["scene_desc"]}
                        for c in post["cards"]
                    ],
                    "caption_body": "手改后的新正文",
                    "hashtags": ["体检报告"],
                    "first_comment": "新首评",
                },
            ).raise_for_status().json()
            self.assertEqual(after_edit["cards"][0]["image_status"], "success")
            self.assertEqual(after_edit["cards"][0]["active_task_id"], "task-T2")

            # 4. Proxy file download enforces security headers and blocks SSRF targets
            with patch("easel.trends.agent_studio.fetch_safe_image_bytes", return_value=(b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")):
                dl = client.get(f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/file?disposition=attachment")
                self.assertEqual(dl.status_code, 200)
                self.assertEqual(dl.headers["x-content-type-options"], "nosniff")
                self.assertEqual(dl.headers["content-security-policy"], "default-src 'none'")
                self.assertIn("attachment;", dl.headers["content-disposition"])

            # Direct unit verification of verify_safe_image_url SSRF guards
            with self.assertRaises(DeskError):
                agent_studio.verify_safe_image_url("http://iobs.pingan.com.cn/plain.jpg")
            with self.assertRaises(DeskError):
                agent_studio.verify_safe_image_url("https://evil.attacker.com/a.jpg")
            private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
            with patch("socket.getaddrinfo", return_value=private_dns), self.assertRaises(DeskError):
                agent_studio.verify_safe_image_url(safe_url_t2)

    def test_codebase_hygiene_zero_banned_labels_zero_inner_html_and_fk_clean(self):
        root = Path(__file__).resolve().parents[1]
        targets = [
            root / "easel/trends/agent_studio.py",
            root / "easel/trends/cloud_static/agent-studio.js",
            root / "easel/trends/cloud_static/agent-studio.css",
        ]
        banned_label = "\u5185\u7f51"
        for file_path in targets:
            content = file_path.read_text(encoding="utf-8")
            self.assertNotIn(banned_label, content, f"Banned environment label found in {file_path.name}")
            if file_path.suffix == ".js":
                self.assertNotIn("innerHTML", content, f"Unsafe innerHTML found in {file_path.name}")
                self.assertNotIn("outerHTML", content, f"Unsafe outerHTML found in {file_path.name}")
                self.assertNotIn("insertAdjacentHTML", content, f"Unsafe insertAdjacentHTML found in {file_path.name}")

        index_html = (root / "easel/trends/cloud_static/index.html").read_text(encoding="utf-8")
        self.assertIn("沪ICP备2026064807号-1", index_html)
        self.assertEqual(index_html.count('id="publishing-back-link"'), 1)

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            self.assertEqual(fk_issues, [])


if __name__ == "__main__":
    unittest.main()
