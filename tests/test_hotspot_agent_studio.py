from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import os
from pathlib import Path
from secrets import token_hex
import socket
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

from easel.trends import agent_studio, agent_studio_research, agent_studio_skills, agent_studio_verifier, agent_studio_visual
from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import DeskError, EditorialDesk
from easel.trends.llm_client import ContentSafetyFilterError


class AgentStudioTests(unittest.TestCase):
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

    def test_v1_to_v2_sqlite_column_migration_preserves_existing_posts_and_fks(self):
        mig_dir = tempfile.TemporaryDirectory()
        self.addCleanup(mig_dir.cleanup)
        legacy_db = Path(mig_dir.name) / "legacy_v1.sqlite3"
        arch = HotspotArchive(legacy_db)
        desk = EditorialDesk(arch)
        inv = desk.invite("legacy_agent", "老用户", "agent", org="上海")
        with sqlite3.connect(legacy_db) as conn:
            acc_id = int(conn.execute("SELECT id FROM desk_accounts WHERE username = 'legacy_agent'").fetchone()[0])
        now = time.time()

        # Simulate V1 production desk_agent_posts table BEFORE V2 columns existed
        with sqlite3.connect(legacy_db) as conn:
            conn.executescript(
                """
                CREATE TABLE desk_agent_personas (
                    id INTEGER PRIMARY KEY,
                    owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
                    org TEXT NOT NULL DEFAULT '总部',
                    publishing_account_id INTEGER,
                    name TEXT NOT NULL,
                    identity_tags_json TEXT NOT NULL DEFAULT '[]',
                    experience_note TEXT NOT NULL DEFAULT '',
                    target_audiences_json TEXT NOT NULL DEFAULT '[]',
                    focus_topics_json TEXT NOT NULL DEFAULT '[]',
                    tone_style TEXT NOT NULL DEFAULT '实在唠嗑',
                    visual_style TEXT NOT NULL DEFAULT 'warm_desk',
                    positioning_summary TEXT NOT NULL DEFAULT '',
                    bio_suggestion TEXT NOT NULL DEFAULT '',
                    columns_json TEXT NOT NULL DEFAULT '[]',
                    voice_sample TEXT NOT NULL DEFAULT '',
                    compliance_tips_json TEXT NOT NULL DEFAULT '[]',
                    is_default INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE desk_agent_posts (
                    id INTEGER PRIMARY KEY,
                    owner_id INTEGER NOT NULL REFERENCES desk_accounts(id),
                    org TEXT NOT NULL DEFAULT '总部',
                    persona_id INTEGER REFERENCES desk_agent_personas(id) ON DELETE SET NULL,
                    source_kind TEXT NOT NULL CHECK(source_kind IN ('hotspot', 'question', 'imitate')),
                    source_input TEXT NOT NULL,
                    topic_id INTEGER,
                    visual_style TEXT NOT NULL DEFAULT 'warm_desk',
                    selected_title TEXT NOT NULL,
                    title_options_json TEXT NOT NULL DEFAULT '[]',
                    cards_json TEXT NOT NULL DEFAULT '[]',
                    caption_body TEXT NOT NULL DEFAULT '',
                    hashtags_json TEXT NOT NULL DEFAULT '[]',
                    first_comment TEXT NOT NULL DEFAULT '',
                    generator TEXT NOT NULL DEFAULT 'glm-4.7',
                    revision INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            conn.execute(
                """
                INSERT INTO desk_agent_posts(
                    owner_id, org, persona_id, source_kind, source_input, visual_style,
                    selected_title, title_options_json, cards_json, caption_body,
                    hashtags_json, first_comment, generator, revision, created_at, updated_at
                ) VALUES (?, '上海', NULL, 'question', '存量V1测试题', 'warm_desk', '存量V1标题', '["存量V1标题"]', '[]', '存量正文', '[]', '存量首评', 'glm-4.7', 1, ?, ?)
                """,
                (acc_id, now, now),
            )

        app = create_app(CloudSettings(legacy_db, token_hex(), token_hex(), team_owner_username="hq_admin"), schedule=False)
        with TestClient(app, base_url="https://testserver") as client:
            client.post("/api/v1/desk/activate", json={"code": inv["code"], "password": self.pw}).raise_for_status()
            boot = client.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
            self.assertEqual(len(boot["posts"]), 1)
            self.assertEqual(boot["posts"][0]["selected_title"], "存量V1标题")
            self.assertIsNone(boot["posts"][0]["publishing_account_id"])

        with sqlite3.connect(legacy_db) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_account_one_sentence_positioning_sync_optimistic_lock_and_idor_guard(self):
        with (
            self._activate_member("gd_agent1", "林姐", "agent", org="广东") as agent1,
            self._activate_member("gd_agent2", "小陈", "agent", org="广东") as agent2,
        ):
            own_acc = agent1.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "林姐的家常食养",
                    "platform_account": "linjie_xhs_01",
                    "positioning": "二胎宝妈，常记录一家四口不折腾的家常食养",
                },
            ).raise_for_status().json()
            self.assertEqual(own_acc["revision"], 1)

            other_acc = agent2.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "小陈生活记",
                    "platform_account": "xiaochen_xhs_02",
                    "positioning": "独生子，记录给父母备养老与就医办事经验",
                },
            ).raise_for_status().json()

            # IDOR guard: agent1 cannot modify or use agent2's account positioning
            forbidden_patch = agent1.patch(
                f"/api/v1/desk/agent-studio/accounts/{other_acc['id']}/positioning",
                json={"positioning": "越权篡改定位"},
            )
            self.assertEqual(forbidden_patch.status_code, 403)

            forbidden_angles = agent1.post(
                "/api/v1/desk/agent-studio/angles",
                json={
                    "publishing_account_id": other_acc["id"],
                    "source_kind": "question",
                    "source_input": "冬天煲什么汤省心？",
                },
            )
            self.assertEqual(forbidden_angles.status_code, 403)

            # Inline positioning update increments revision and enforces optimistic lock
            patched = agent1.patch(
                f"/api/v1/desk/agent-studio/accounts/{own_acc['id']}/positioning",
                json={
                    "positioning": "二胎宝妈，专注分享15分钟快手热乎带饭和换季家常汤煲",
                    "revision": 1,
                },
            ).raise_for_status().json()
            self.assertEqual(patched["account"]["revision"], 2)
            self.assertEqual(patched["account"]["positioning"], "二胎宝妈，专注分享15分钟快手热乎带饭和换季家常汤煲")

            # Stale revision=1 is rejected with 409
            stale = agent1.patch(
                f"/api/v1/desk/agent-studio/accounts/{own_acc['id']}/positioning",
                json={"positioning": "旧版本覆盖尝试", "revision": 1},
            )
            self.assertEqual(stale.status_code, 409)

            # Inactive account count hint works when user deactivates their account
            agent1.put(
                f"/api/v1/desk/publishing-accounts/{own_acc['id']}",
                json={
                    "platform": "xiaohongshu",
                    "name": "林姐的家常食养",
                    "platform_account": "linjie_xhs_01",
                    "positioning": patched["account"]["positioning"],
                    "active": False,
                    "revision": 2,
                },
            ).raise_for_status()
            boot_after = agent1.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
            self.assertEqual(boot_after["my_accounts"], [])
            self.assertEqual(boot_after["inactive_account_count"], 1)

    def test_two_step_angles_to_post_locks_title_and_cover_and_enforces_methodology(self):
        with self._activate_member("sh_agent", "阿衡", "agent", org="上海") as client:
            acc = client.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "阿衡不折腾",
                    "platform_account": "aheng_xhs_2026",
                    "positioning": "职场打工人，记录早起10分钟家常熟食带饭与身体小信号日常调理",
                },
            ).raise_for_status().json()

            # Step 1: Generate 3 angles on a pure daily health/cooking topic (must NOT force insurance sales or coffee/notebook)
            ang_res = client.post(
                "/api/v1/desk/agent-studio/angles",
                json={
                    "publishing_account_id": acc["id"],
                    "source_kind": "question",
                    "source_input": "冷冻肉直接泡水化冻到底对不对？平时做饭怎么快速解冻又不柴？",
                },
            ).raise_for_status().json()
            self.assertEqual(len(ang_res["angles"]), 3)
            chosen = ang_res["angles"][0]
            self.assertTrue(chosen["who_stops"])
            self.assertTrue(chosen["inner_value"])
            self.assertTrue(chosen["who_replies"])
            self.assertNotIn("保单", chosen["draft_title"] + chosen["cover_scene"])
            self.assertNotIn("笔记本", chosen["cover_scene"])

            # Also verify imitate mode with target_topic works cleanly
            imit_angles = client.post(
                "/api/v1/desk/agent-studio/angles",
                json={
                    "publishing_account_id": acc["id"],
                    "source_kind": "imitate",
                    "source_input": "参考爆款：天冷下班不想切菜？这6锅一锅端砂锅煲连吃一周不重样！",
                    "target_topic": "早起10分钟5天带饭便当",
                },
            ).raise_for_status().json()
            self.assertEqual(len(imit_angles["angles"]), 3)
            self.assertIn("早起10分钟", imit_angles["angles"][0]["draft_title"] + imit_angles["angles"][0]["cover_subtext"] + imit_angles["angles"][0]["cover_scene"])

            # Step 2: Create post with mocked LLM trying to override user's tweaked title & cover -> Server MUST enforce [B-2] lock!
            user_tweaked_title = "晚饭急着下锅，冻肉泡水就毁了？"
            locked_angle = {
                "id": "angle_1",
                "hook_type": "反常识误区",
                "draft_title": user_tweaked_title,
                "cover_headline": "泡水化冻又腥又柴！",
                "cover_subtext": "厨房2招快解冻 · 肉嫩不流血水",
                "cover_scene": "厨房台面左右对比：左侧水盆泡着发白冻肉，右侧密封袋装肉在细水流下解冻鲜亮紧实",
                "who_stops": "做饭主理人：“我家天天泡水化冻！”",
                "inner_value": "首张内页直接给密封袋隔水法，尾页给存肉3步清单",
                "who_replies": "天天做饭的读者晒自家解冻习惯",
            }
            mock_llm_post = {
                "title_options": ["模型擅自篡改的新标题", "备选标题二", "备选标题三"],
                "cards": [
                    {"page_no": 1, "role": "cover", "headline": "模型擅自改封面字", "subtext": "擅自改副句", "scene_desc": "模型擅自改画面"},
                    {"page_no": 2, "role": "content", "headline": "直接给答案：套袋冲凉水", "subtext": "隔绝生水 · 导热快15分钟软化", "scene_desc": "透明密封袋装冻肉放在细流水龙头下近景实拍"},
                    {"page_no": 3, "role": "content", "headline": "买回分装压扁冻更快", "subtext": "按顿切分 · 薄片受热面积大", "scene_desc": "厨房案板上按每顿分量压平分装好的鲜肉保鲜袋整齐排列"},
                    {"page_no": 4, "role": "summary", "headline": "顺手存：存肉解冻3步", "subtext": "① 买回按顿切块压扁冻｜② 提前一晚移冷藏室｜③ 急用套密封袋冲凉水", "scene_desc": "明亮干净厨房台面收尾实景"},
                ],
                "caption_body": "每次下班回家急着做晚饭，从冷冻室掏出一整块硬邦邦的肉最让人头疼。很多人顺手丢水盆里泡着，结果外层泡发白了里面还冻着，炒出来又腥又柴。\n\n图里放了最快手的隔水法，再补两个平时省心的小窍门：\n• 周末采购回来的鲜肉先按一顿的量切好、装袋压成薄片再冻，受热面积大，解冻能省一半时间；\n• 解冻完的肉尽量当顿吃完，反复冻融最容易影响口感。\n\n平时常顺手记这类不折腾的厨房家常小经验，用得上可以先存着。",
                "hashtags": ["厨房小窍门", "家常做饭技巧", "打工人带饭"],
                "first_comment": "你们平时下班急着用冻肉，是用微波炉解冻档、泡水，还是提前一晚放冷藏？",
            }
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.call_llm_json", return_value=(mock_llm_post, "glm-4.7")),
            ):
                created = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "question",
                        "source_input": "冷冻肉直接泡水化冻到底对不对？",
                        "selected_angle": locked_angle,
                        "selected_title": user_tweaked_title,
                        "visual_style": "home_dining",
                    },
                ).raise_for_status().json()

            self.assertEqual(created["selected_title"], user_tweaked_title)
            self.assertEqual(created["title_options"][0], user_tweaked_title)
            # V7 single-source invariant: Step-1 stale cover guesses MUST NOT overwrite Stage-2 co-designed P1 cover!
            self.assertEqual(created["cards"][0]["headline"], "模型擅自改封面字")
            self.assertEqual(created["cards"][0]["subtext"], "擅自改副句")
            self.assertEqual(created["publishing_account_id"], acc["id"])
            self.assertEqual(created["account_name"], "阿衡不折腾")
            self.assertIn("核对", created["cards"][3]["image_prompt"])
            self.assertIn("严禁出现任何微缩印刷小字", created["cards"][3]["image_prompt"])
            self.assertNotIn("#", created["cards"][3]["image_prompt"])
            self.assertEqual(created["compliance_notices"], [])

            # Verify refine_post preserves render_text=False and guards non-list title_options/hashtags ([M-2])
            client.put(
                f"/api/v1/desk/agent-studio/posts/{created['id']}",
                json={
                    "selected_title": created["selected_title"],
                    "title_options": created["title_options"],
                    "visual_style": "home_dining",
                    "cards": [
                        {
                            "page_no": c["page_no"],
                            "role": c["role"],
                            "headline": c["headline"],
                            "subtext": c["subtext"],
                            "scene_desc": c["scene_desc"],
                            "render_text": False if c["page_no"] == 2 else True,
                        }
                        for c in created["cards"]
                    ],
                    "caption_body": created["caption_body"],
                    "hashtags": created["hashtags"],
                    "first_comment": created["first_comment"],
                },
            ).raise_for_status()

            malformed_refine = {
                "title_options": "非数组异常字符串不应被拆成单字",
                "hashtags": "非数组标签",
                "cards": mock_llm_post["cards"],
                "caption_body": "微调后的口语化短正文，不重复图内文字。",
                "first_comment": "你们平时下班做饭提前解冻吗？",
            }
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.call_llm_json", return_value=(malformed_refine, "glm-4.7")),
            ):
                refined = client.post(
                    f"/api/v1/desk/agent-studio/posts/{created['id']}/refine",
                    json={"instruction": "语气更像朋友唠嗑"},
                ).raise_for_status().json()
            self.assertEqual(refined["selected_title"], user_tweaked_title)
            self.assertFalse(refined["cards"][1]["render_text"])

            # Verify stale Stage-A/B orphan processing card without active_task_id auto-downgrades to failed ([M-1])
            stale_cards = agent_studio._decorate_cards_for_client(
                created["id"],
                [{"page_no": 2, "role": "content", "headline": "测试孤儿态", "image_status": "processing", "active_task_id": ""}],
                post_updated_at=time.time() - 200.0,
            )
            self.assertEqual(stale_cards[0]["image_status"], "failed")
            self.assertIn("超时", stale_cards[0]["fail_reason"])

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
                    "custom_positioning": "分享家庭医保办事少跑腿清单",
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

            # Compliance & methodology notices catch medical words, insurance promises, AI cliches, and trailing question in caption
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
                    "caption_body": "总而言之，建议去三甲心内科遵医嘱开医疗处方，这款保障100%赔，不懂私信我，大家看明白了吗？",
                    "hashtags": ["医保共济"],
                    "first_comment": "欢迎讨论",
                },
            ).raise_for_status().json()
            self.assertGreaterEqual(len(edited["compliance_notices"]), 4)

            # Zhipu 1301 ContentSafetyFilterError returns friendly 422 on both /angles and /posts
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key-for-1301-test"}),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=ContentSafetyFilterError("1301 blocked")),
            ):
                blocked_ang = gd_a.post(
                    "/api/v1/desk/agent-studio/angles",
                    json={"custom_positioning": "生活记录", "source_kind": "question", "source_input": "触发敏感拦截词测试"},
                )
                self.assertEqual(blocked_ang.status_code, 422)
                blocked_post = gd_a.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={"source_kind": "question", "source_input": "触发敏感拦截词测试"},
                )
                self.assertEqual(blocked_post.status_code, 422)
                self.assertIn("日常白话", blocked_post.json()["detail"])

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
        cnt_lock = threading.Lock()
        call_counter = {"count": 0}

        def fake_submit(prompt: str, size: str = "1776x2368") -> str:
            time.sleep(0.04)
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
                json={"source_kind": "question", "source_input": "家庭体检报告日常整理技巧"},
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
                    "caption_body": "手改后的新正文，简洁利落不重复图上大字。",
                    "hashtags": ["体检记录"],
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

            with self.assertRaises(DeskError):
                agent_studio.verify_safe_image_url("http://iobs.pingan.com.cn/plain.jpg")
            with self.assertRaises(DeskError):
                agent_studio.verify_safe_image_url("https://evil.attacker.com/a.jpg")
            private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
            with patch("socket.getaddrinfo", return_value=private_dns), self.assertRaises(DeskError):
                agent_studio.verify_safe_image_url(safe_url_t2)

    def test_v3_ideas_hotspots_dual_track_research_and_child_medical_insurance_fidelity(self):
        banned_word = "\u5185\u7f51"
        with (
            self._activate_member("child_ins_agent", "小周", "agent", org="总部") as client,
            self._activate_member("other_agent", "小李", "agent", org="总部") as other_client,
        ):
            # 1. Publishing account creation sanitizes banned environment labels ([M-3])
            acc = client.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": f"test1{banned_word}",
                    "platform_account": "test1_child_ins",
                    "positioning": "儿童医疗险解读、推荐",
                },
            ).raise_for_status().json()
            self.assertNotIn(banned_word, acc["name"])
            self.assertEqual(acc["name"], "test1工作台")

            # 2. Verify vertical concept cards & custom positioning resolve accurately without hijacking
            expected_tracks = [
                ("儿童医疗险解读、推荐", "child_medical_insurance"),
                ("父母医疗险推荐", "substandard_senior_medical"),
                ("百万医疗险测评与三口之家保障", "million_medical_family"),
                ("特需医疗险与国际部直付推荐", "high_end_medical"),
                ("重疾险与意外险测评推荐", "critical_illness_accident"),
                ("医保共济与异地就医理赔清单", "medicare_claim_errands"),
                ("孕中险与新生儿落地医保攻略", "maternal_women_health"),
                ("二胎宝妈记录一家四口家常熟食周计划", "food_recipe_lifestyle"),
                ("专注中老年健康养生", "custom_positioning"),
                ("专注养老金与年金险规划", "general_insurance"),
            ]
            for pos_text, exp_id in expected_tracks:
                self.assertEqual(agent_studio_research.match_domain_card(pos_text)["id"], exp_id, pos_text)

            # GET /ideas returns 6 child-medical-insurance-specific ideas (never generic soup/cooking)
            ideas_res = client.get(f"/api/v1/desk/agent-studio/ideas?account_id={acc['id']}").raise_for_status().json()
            self.assertEqual(len(ideas_res["items"]), 6)
            self.assertIn("少儿医疗险", ideas_res["track_label"])
            joined_ideas = " ".join(i["title"] for i in ideas_res["items"])
            self.assertTrue(any(k in joined_ideas for k in ("少儿", "儿科", "医疗险", "学平险", "门诊险")))
            self.assertNotIn("砂锅", joined_ideas)

            # 3. Populate multi-platform hourly_entries (short empty vs long Zhihu summary) + unrelated topic ([H-3])
            snap_ts = int(time.time()) // 3600 * 3600
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO hourly_runs(id, started_at, completed_at) VALUES (?, ?, ?)",
                    (snap_ts, float(snap_ts), float(snap_ts + 5)),
                )
                conn.execute(
                    """
                    INSERT INTO hourly_sources(snapshot_id, platform, label, provider, board_url, status, time_basis, item_count)
                    VALUES
                      (?, 'weibo', '微博', 'test', 'https://s.weibo.com', 'fresh', 'now', 2),
                      (?, 'zhihu', '知乎', 'test', 'https://www.zhihu.com', 'fresh', 'now', 1)
                    """,
                    (snap_ts, snap_ts),
                )
                # Topic 11697: Weibo has empty summary, Zhihu has full 9yo PE finger fracture & medical fee advance dispute summary
                conn.execute(
                    """
                    INSERT INTO hourly_entries(snapshot_id, platform, item_id, topic_id, rank, title, url, summary)
                    VALUES
                      (?, 'weibo', 'wb-1', 11697, 3, '西安一小学家长群接龙驱逐9岁转校生，校方被判存在过错', 'https://s.weibo.com/1', ''),
                      (?, 'zhihu', 'zh-1', 11697, 5, '西安一小学家长群接龙驱逐9岁转校生，校方被判存在过错', 'https://zhihu.com/q/1', '事件起因是一名9岁小学生在体育课与同学碰撞导致手指骨折，双方家长围绕急诊医药费垫付与后续赔偿产生分歧，最终演变为家长群接龙矛盾。'),
                      (?, 'weibo', 'wb-2', 99002, 4, '冬季不锈钢炒锅怎么开锅不粘锅', 'https://s.weibo.com/2', '厨房铁锅不锈钢锅日常养护技巧')
                    """,
                    (snap_ts, snap_ts, snap_ts),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO desk_ai_evaluated_topics(
                        topic_id, first_snapshot_id, last_snapshot_id, best_rank, eligible,
                        tracks_json, category, anchor, base_angle, evaluated_at
                    )
                    VALUES
                      (11697, ?, ?, 3, 1, '["health"]', '校园与儿童健康', '9岁小学生体育课手指骨折引发医药费垫付纠纷', '校园运动受伤医药费垫付与报销', ?),
                      (99002, ?, ?, 4, 1, '["health"]', '居家生活', '厨房锅具日常养护', '不锈钢锅不粘技巧', ?)
                    """,
                    (snap_ts, snap_ts, float(snap_ts), snap_ts, snap_ts, float(snap_ts)),
                )

            hs_res = client.get(f"/api/v1/desk/agent-studio/hotspots?account_id={acc['id']}").raise_for_status().json()
            self.assertGreaterEqual(len(hs_res["items"]), 1)
            hs_titles = [it["title"] for it in hs_res["items"]]
            self.assertNotIn("冬季不锈钢炒锅怎么开锅不粘锅", hs_titles)
            matched_11697 = next((it for it in hs_res["items"] if it["topic_id"] == 11697), None)
            self.assertIsNotNone(matched_11697)
            self.assertEqual(matched_11697["source_type"], "realtime")
            self.assertIn("手指骨折", matched_11697["news_summary"])
            self.assertTrue(matched_11697["account_bridge"])
            self.assertTrue(all(it["source_type"] == "realtime" for it in hs_res["items"]))

            # 4. Dual-track web_search + URL XSS sanitization ([B-2]) + research_token persistence ([B-4]) + child medical fidelity ([H-2])
            self.assertEqual(agent_studio_research.sanitize_external_url("javascript:alert(1)"), "")
            self.assertEqual(agent_studio_research.sanitize_external_url("data:text/html,<script>alert(1)</script>"), "")
            self.assertEqual(agent_studio_research.sanitize_external_url("https://user:pass@example.com/a"), "")
            self.assertEqual(agent_studio_research.sanitize_external_url("https://news.qq.com/rain/a/20261214A01"), "https://news.qq.com/rain/a/20261214A01")

            fake_search_hits = [
                {
                    "title": "9岁小学生体育课手指骨折医药费垫付争议始末",
                    "media": "央广网",
                    "content": "9岁男童校内体育课意外手指骨折，急诊拍片固定花费数千元，家长就垫付与学平险报销顺序产生争议。",
                    "url": "https://news.cnr.cn/native/gd/20261214/t1.shtml",
                    "publish_date": "2026-12-14",
                },
                {
                    "title": "恶意注入链接测试",
                    "media": "测试源",
                    "content": "少儿医疗险与学平险意外门急诊0免赔报销需保留急诊病历与发票原件。",
                    "url": "javascript:alert(document.cookie)",
                    "publish_date": "2026-12-14",
                },
            ]
            with (
                patch("easel.trends.agent_studio_research.web_search_enabled", return_value=True),
                patch("easel.trends.agent_studio_research.zhipu_web_search", return_value=fake_search_hits) as mock_ws,
            ):
                ang_out = client.post(
                    "/api/v1/desk/agent-studio/angles",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "topic_id": 11697,
                        "source_input": "西安一小学家长群接龙驱逐9岁转校生，校方被判存在过错",
                        "account_bridge": matched_11697["account_bridge"],
                    },
                ).raise_for_status().json()
                self.assertEqual(mock_ws.call_count, 2)

            rb = ang_out["research_brief"]
            self.assertTrue(rb["web_searched"])
            self.assertTrue(rb["is_insurance_account"])
            self.assertEqual(rb["track_id"], "child_medical_insurance")
            urls = [s["url"] for s in rb["sources"]]
            self.assertIn("https://news.cnr.cn/native/gd/20261214/t1.shtml", urls)
            self.assertTrue(all(not u.startswith("javascript:") for u in urls))
            self.assertTrue(ang_out["research_token"])

            # Angles for child medical insurance account MUST stay faithful to child medical insurance ([H-2])
            all_angle_text = " ".join(a["draft_title"] + a["cover_headline"] + a["inner_value"] for a in ang_out["angles"])
            self.assertTrue(any(k in all_angle_text for k in ("医疗险", "学平险", "医保", "报销", "免赔")))

            # Cross-user cannot read another user's stored research_token ([B-4])
            other_acc_id = int(
                sqlite3.connect(self.db_path)
                .execute("SELECT id FROM desk_accounts WHERE username = 'other_agent'")
                .fetchone()[0]
            )
            self.assertIsNone(agent_studio_research.get_stored_research_brief(other_acc_id, ang_out["research_token"]))

            # Step 2: Create post reuses stored research_token WITHOUT calling zhipu_web_search again
            with patch("easel.trends.agent_studio_research.zhipu_web_search") as mock_ws_step2:
                post_out = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "topic_id": 11697,
                        "source_input": "西安一小学家长群接龙驱逐9岁转校生，校方被判存在过错",
                        "research_token": ang_out["research_token"],
                        "selected_angle": ang_out["angles"][0],
                        "selected_title": ang_out["angles"][0]["draft_title"],
                    },
                ).raise_for_status().json()
                mock_ws_step2.assert_not_called()

            self.assertEqual(post_out["research_brief"]["track_id"], "child_medical_insurance")
            self.assertTrue(post_out["research_brief"]["web_searched"])

            # 5. Freeform refine protects rendered P1 cover unless user explicitly mentions cover/title ([H-4])
            pid = post_out["id"]
            orig_p1_head = post_out["cards"][0]["headline"]
            orig_p1_sub = post_out["cards"][0]["subtext"]
            with sqlite3.connect(self.db_path) as conn:
                cards_db = agent_studio.json.loads(
                    conn.execute("SELECT cards_json FROM desk_agent_posts WHERE id = ?", (pid,)).fetchone()[0]
                )
                cards_db[0]["image_status"] = "success"
                cards_db[0]["has_image"] = True
                cards_db[0]["active_task_id"] = "task-cover-ready"
                conn.execute("UPDATE desk_agent_posts SET cards_json = ? WHERE id = ?", (agent_studio.json.dumps(cards_db, ensure_ascii=False), pid))

            llm_mutated_cover_reply = {
                "title_options": ["模型试图偷偷改掉的总标题"],
                "cards": [
                    {"page_no": 1, "role": "cover", "headline": "模型偷偷改封面大字", "subtext": "偷偷改副句", "scene_desc": "偷偷改画面"},
                    {"page_no": 2, "role": "content", "headline": "学平险+少儿医疗怎么搭", "subtext": "先看0免赔门急诊与住院分工", "scene_desc": "儿童就诊病历本与核对清单实拍"},
                    {"page_no": 3, "role": "summary", "headline": "家长必存报销4件套", "subtext": "① 急诊病历｜② 正式发票｜③ 费用清单｜④ 检查报告", "scene_desc": "桌面整齐文件袋实拍"},
                ],
                "caption_body": "按要求把第二页讲得更直白了，带娃遇到校园磕碰先把急诊病历和发票留齐。",
                "hashtags": ["儿童医疗险", "少儿医保", "学平险"],
                "first_comment": "你们家娃学校的学平险和商业少儿医疗险是怎么搭配的？",
            }
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.call_llm_json", return_value=(llm_mutated_cover_reply, "glm-4.7")),
            ):
                # Body-only refine MUST keep rendered P1 cover headline & subtext intact
                refined_body = client.post(
                    f"/api/v1/desk/agent-studio/posts/{pid}/refine",
                    json={"instruction": "把第2页写得更接地气一点，补充急诊发票提醒"},
                ).raise_for_status().json()
                self.assertEqual(refined_body["cards"][0]["headline"], orig_p1_head)
                self.assertEqual(refined_body["cards"][0]["subtext"], orig_p1_sub)
                self.assertEqual(refined_body["cards"][0]["image_status"], "success")

                # Explicit cover edit instruction ALLOWS updating P1 cover headline
                refined_cover = client.post(
                    f"/api/v1/desk/agent-studio/posts/{pid}/refine",
                    json={"instruction": "把封面大字和标题改得更抓眼球"},
                ).raise_for_status().json()
                self.assertEqual(refined_cover["cards"][0]["headline"], "模型偷偷改封面大字")

    def test_v4_1080p_info_block_cards_compliance_and_zip_release_package(self):
        self.assertEqual(agent_studio.dreamina_image_size(), "1080x1440")
        with (
            self._activate_member("v4_owner", "周代理", "agent", org="上海") as owner,
            self._activate_member("v4_peer", "同事乙", "agent", org="上海") as peer,
            self._activate_member("v4_editor", "上海督导", "editor", org="上海") as editor,
        ):
            acc = owner.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "小周讲少儿险",
                    "platform_account": "zhou_child_ins",
                    "positioning": "儿童医疗险解读、推荐",
                },
            ).raise_for_status().json()

            post = owner.post(
                "/api/v1/desk/agent-studio/posts",
                json={
                    "publishing_account_id": acc["id"],
                    "source_kind": "question",
                    "source_input": "娃在校意外骨折医药费垫付谈崩，自家学平险和少儿医疗险怎么先报销？",
                },
            ).raise_for_status().json()
            pid = post["id"]

            # 1. Insurance account routes P1 to non-food editorial cover and P2/P3/P4 to differentiated high-save layouts with zero #Hex leakage
            self.assertIn(post["cards"][0]["card_layout"], ("split_vs", "alert_closeup", "editorial_diagram"))
            self.assertIn(post["cards"][1]["card_layout"], ("info_blocks", "editorial_diagram"))
            self.assertEqual(post["cards"][2]["card_layout"], "matrix_compare")
            self.assertEqual(post["cards"][3]["card_layout"], "checklist_card")
            self.assertEqual(len(post["cards"][1]["blocks"]), 3)
            self.assertNotIn("#F6F3EB", post["cards"][1]["image_prompt"])
            self.assertIn("要点卡", post["cards"][1]["image_prompt"])
            self.assertIn("严禁任何文字字母", post["cards"][1]["image_prompt"])

            # 2. Compliance scan catches risky medical/promise words hidden inside blocks[*].desc or bottom_bar ([B-2])
            edited_cards = []
            for c in post["cards"]:
                blks = list(c.get("blocks") or [])
                if c["page_no"] == 2 and blks:
                    blks[0] = {
                        "icon_hint": blks[0]["icon_hint"],
                        "title": "报销要点更新",
                        "desc": "去三甲儿科就诊这款100%赔",
                    }
                edited_cards.append({
                    "page_no": c["page_no"],
                    "role": c["role"],
                    "card_layout": "food_macro" if c["page_no"] == 1 else c["card_layout"],  # Cross-track layout must be rejected back to non-food!
                    "headline": c["headline"],
                    "subtext": c["subtext"],
                    "scene_desc": c["scene_desc"],
                    "blocks": blks if c["role"] != "cover" else None,
                    "bottom_bar": c.get("bottom_bar") or "",
                })
            updated = owner.put(
                f"/api/v1/desk/agent-studio/posts/{pid}",
                json={
                    "selected_title": "娃骨折垫付谈崩，按这3步先报销/测试:特殊*字符?",
                    "title_options": post["title_options"],
                    "cards": edited_cards,
                    "caption_body": post["caption_body"],
                    "hashtags": post["hashtags"],
                    "first_comment": post["first_comment"],
                },
            ).raise_for_status().json()
            self.assertNotEqual(updated["cards"][0]["card_layout"], "food_macro")
            self.assertGreaterEqual(len(updated["compliance_notices"]), 2)
            self.assertIn("去三甲儿科就诊这款100%赔", updated["cards"][1]["image_prompt"])

            # 3. 0-image post returns friendly 409 on /package ([H-2])
            empty_pkg = owner.get(f"/api/v1/desk/agent-studio/posts/{pid}/package")
            self.assertEqual(empty_pkg.status_code, 409)

            # 4. Submit 1080x1440 image on P1 & P4, mark SUCCESS, and verify .zip package streaming, security & IDOR
            captured_sizes: list[str] = []

            def fake_submit_1080(prompt: str, size: str = "1080x1440") -> str:
                captured_sizes.append(size)
                return f"task-1080-{len(captured_sizes)}"

            safe_img_url = "https://iobs-download-jkx-sz.pingan.com.cn/download/ehis-content-dmz-prd/v4-card.jpg"
            public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("140.205.94.189", 443))]

            with patch("easel.trends.agent_studio.submit_dreamina_image_upstream", side_effect=fake_submit_1080):
                owner.post(
                    f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/image",
                    json={"force_regenerate": True},
                ).raise_for_status()
                owner.post(
                    f"/api/v1/desk/agent-studio/posts/{pid}/cards/4/image",
                    json={
                        "headline": "顺手存：家长必存3步",
                        "blocks": [
                            {"icon_hint": "医保卡图标", "title": "先刷少儿医保", "desc": "有医保身份先刷医保结算不打折"},
                            {"icon_hint": "票据图标", "title": "留齐4张单据", "desc": "门诊病历、发票、费用清单、拍片单"},
                        ],
                        "bottom_bar": "具体报销以保单条款为准",
                        "force_regenerate": True,
                    },
                ).raise_for_status()

            self.assertEqual(captured_sizes, ["1080x1440", "1080x1440"])

            with (
                patch("socket.getaddrinfo", return_value=public_dns),
                patch(
                    "easel.trends.agent_studio.query_dreamina_task_upstream",
                    return_value={"status": "SUCCESS", "image_url": safe_img_url, "fail_reason": ""},
                ),
            ):
                owner.get("/api/v1/desk/agent-studio/tasks/task-1080-1").raise_for_status()
                owner.get("/api/v1/desk/agent-studio/tasks/task-1080-2").raise_for_status()

            # Colleague agent in same org MUST NOT download private post package (404)
            self.assertEqual(peer.get(f"/api/v1/desk/agent-studio/posts/{pid}/package").status_code, 404)

            # Owner and same-org editor CAN download valid .zip release package
            fake_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF-v4-1080p"
            with patch("easel.trends.agent_studio.fetch_safe_image_bytes", return_value=(fake_jpg, "image/jpeg")):
                pkg_res = owner.get(f"/api/v1/desk/agent-studio/posts/{pid}/package")
                self.assertEqual(pkg_res.status_code, 200, pkg_res.text)
                self.assertEqual(pkg_res.headers["content-type"], "application/zip")
                self.assertIn("no-store", pkg_res.headers["cache-control"])
                self.assertEqual(pkg_res.headers["x-package-images"], "2/4")
                self.assertIn("filename*=UTF-8''", pkg_res.headers["content-disposition"])

                ed_pkg = editor.get(f"/api/v1/desk/agent-studio/posts/{pid}/package")
                self.assertEqual(ed_pkg.status_code, 200)

            with zipfile.ZipFile(io.BytesIO(pkg_res.content), "r") as zf:
                names = zf.namelist()
                self.assertEqual(names, ["01-封面.jpg", "04-尾页清单.jpg", "发布文案与首评.txt"])
                for n in names:
                    self.assertNotIn("..", n)
                    self.assertNotIn("/", n)
                self.assertEqual(zf.read("01-封面.jpg"), fake_jpg)
                txt_content = zf.read("发布文案与首评.txt").decode("utf-8")
                self.assertIn("已打包 2/4 张配图", txt_content)
                self.assertIn("作者首评", txt_content)
                self.assertIn("AI 生成/辅助生成", txt_content)

    def test_v5_zero_preset_poisoning_for_senior_wellness_and_custom_accounts(self):
        """Regression guard for all 5 preset-poisoning vectors discovered on test2 ('专注中老年健康养生')."""
        # Vector 1 & 2: No forced '家常食养' label, no '45°餐桌/熟食周计划' guardrail, no '百万医疗' hijack on annuity
        self.assertEqual(agent_studio_research.extract_positioning_core("我是阿衡，专注中老年健康养生"), "中老年健康养生")
        self.assertFalse(agent_studio_research.is_insurance_positioning("专注中老年防癌抗衰与日常养生"))
        senior_card = agent_studio_research.match_domain_card("专注中老年健康养生")
        self.assertEqual(senior_card["id"], "custom_positioning")
        self.assertEqual(senior_card["label"], "")
        self.assertFalse(senior_card["is_insurance"])
        self.assertFalse(senior_card["is_food_recipe"])
        joined_guardrails = " ".join(senior_card["guardrails"])
        for poisoned_term in ("45°餐桌", "熟食", "周计划", "集中采购", "打工人", "外卖"):
            self.assertNotIn(poisoned_term, joined_guardrails)

        annuity_card = agent_studio_research.match_domain_card("专注养老金与年金险规划")
        self.assertEqual(annuity_card["id"], "general_insurance")
        self.assertEqual(annuity_card["label"], "")
        self.assertTrue(annuity_card["is_insurance"])

        # Vector 5: Visual layout routing strictly distinguishes non-recipe wellness vs explicit recipe accounts
        self.assertFalse(agent_studio.is_food_lifestyle_track("专注中老年健康养生"))
        self.assertFalse(
            agent_studio.is_food_lifestyle_track("专注中老年健康养生", {"track_id": "seasonal_diet_lifestyle"})
        )
        self.assertTrue(agent_studio.is_food_lifestyle_track("二胎宝妈记录一家四口家常熟食周计划"))

        with self._activate_member("test2_senior", "test2", "agent", org="上海") as client:
            acc = client.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "test2",
                    "platform_account": "test2_senior_wellness",
                    "positioning": "专注中老年健康养生",
                },
            ).raise_for_status().json()

            # Vector 4: /ideas passes zero reference_seed_examples/domain_track and never pads LLM output with cooking seeds
            captured_idea_payloads: list[dict] = []

            def fake_ideas_llm(sys_prompt: str, payload: dict, **kwargs):
                captured_idea_payloads.append(payload)
                return (
                    {
                        "ideas": [
                            {"title": "60岁后晨起最伤血管的3个猛动作，醒来先缓3分钟", "why_fit": "直击中老年晨起护心脑刚需"},
                            {"title": "中老年控糖别光戒白米饭！这3种伪粗粮升糖更快", "why_fit": "长辈日常饮食误区高收藏"},
                            {"title": "夜里总在凌晨3点醒？适合中老年的4个温和助眠习惯", "why_fit": "精准回应中老年睡眠痛点"},
                            {"title": "老人腿脚发软别盲目暴走1万步，护膝养肌记住这3招", "why_fit": "防摔护骨实操清单易转发"},
                        ]
                    },
                    "glm-4.7",
                )

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_ideas_llm),
            ):
                ideas_res = client.get(f"/api/v1/desk/agent-studio/ideas?account_id={acc['id']}").raise_for_status().json()

            self.assertEqual(len(captured_idea_payloads), 1)
            self.assertNotIn("reference_seed_examples", captured_idea_payloads[0])
            self.assertNotIn("domain_track", captured_idea_payloads[0])
            self.assertEqual(len(ideas_res["items"]), 4)  # Must NOT pad 2 cooking seeds to force 6!
            self.assertEqual(ideas_res["track_label"], "")

            # Vector 3: /hotspots filters out '速来get' noise, never injects fake 'track_hot' items, and returns [] honestly when unmatched
            snap_ts = int(time.time()) // 3600 * 3600
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO hourly_runs(id, started_at, completed_at) VALUES (?, ?, ?)",
                    (snap_ts, float(snap_ts), float(snap_ts + 3)),
                )
                conn.execute(
                    """
                    INSERT INTO hourly_entries(snapshot_id, platform, item_id, topic_id, rank, title, url, summary)
                    VALUES
                      (?, 'douyin', 'dy-noise', 88001, 2, '超日常美食教程速来get', 'https://douyin.com/1', ''),
                      (?, 'weibo', 'wb-unrelated', 88002, 5, '9岁小学生校园运动手指骨折医药费纠纷', 'https://s.weibo.com/2', '小学生体育课碰撞受伤垫付争议')
                    """,
                    (snap_ts, snap_ts),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO desk_ai_evaluated_topics(
                        topic_id, first_snapshot_id, last_snapshot_id, best_rank, eligible,
                        tracks_json, category, anchor, base_angle, evaluated_at
                    )
                    VALUES
                      (88001, ?, ?, 2, 1, '["health"]', '生活美食', '日常美食制作', '美食教程', ?),
                      (88002, ?, ?, 5, 1, '["health"]', '校园意外', '小学生骨折垫付', '校园意外报销', ?)
                    """,
                    (snap_ts, snap_ts, float(snap_ts), snap_ts, snap_ts, float(snap_ts)),
                )

            hs_empty = client.get(f"/api/v1/desk/agent-studio/hotspots?account_id={acc['id']}").raise_for_status().json()
            self.assertEqual(hs_empty["items"], [])

            # Now insert 190 historical rank=1..2 unrelated rows across older snapshots + a rank=8 matching senior item in latest snapshot
            with sqlite3.connect(self.db_path) as conn:
                for idx in range(190):
                    old_sid = snap_ts - ((idx % 10) + 1) * 3600
                    conn.execute(
                        "INSERT OR IGNORE INTO hourly_runs(id, started_at, completed_at) VALUES (?, ?, ?)",
                        (old_sid, float(old_sid), float(old_sid + 2)),
                    )
                    conn.execute(
                        """
                        INSERT INTO hourly_entries(snapshot_id, platform, item_id, topic_id, rank, title, url, summary)
                        VALUES (?, 'weibo', ?, ?, ?, ?, 'https://s.weibo.com/x', '')
                        """,
                        (old_sid, f"old-noise-{idx}", 90000 + idx, (idx % 2) + 1, f"无关娱乐赛事热搜话题{idx}"),
                    )
                conn.execute(
                    """
                    INSERT INTO hourly_entries(snapshot_id, platform, item_id, topic_id, rank, title, url, summary)
                    VALUES (?, 'toutiao', 'tt-senior', 88003, 8, '寒潮降温提醒中老年人晨练避开低温时段防心脑血管意外', 'https://toutiao.com/3', '强冷空气来袭早晚温差大，提醒60岁以上中老年人推迟清晨出门晨练时间并注意头颈保暖。')
                    """,
                    (snap_ts,),
                )
            hs_matched = client.get(
                f"/api/v1/desk/agent-studio/hotspots?account_id={acc['id']}&refresh=1"
            ).raise_for_status().json()
            self.assertEqual(len(hs_matched["items"]), 1)
            self.assertEqual(hs_matched["items"][0]["topic_id"], 88003)
            self.assertEqual(hs_matched["items"][0]["source_type"], "realtime")

            # When LLM explicitly screens out all candidates (returns {"matches": []}), offline keyword fallback MUST NOT override it!
            time.sleep(0.01)
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.REFRESH_COOLDOWN_SECONDS", 0.0),
                patch("easel.trends.agent_studio.call_llm_json", return_value=({"matches": []}, "glm-4.7")),
            ):
                hs_llm_empty = client.get(
                    f"/api/v1/desk/agent-studio/hotspots?account_id={acc['id']}&refresh=1"
                ).raise_for_status().json()
                self.assertEqual(hs_llm_empty["items"], [])

            # Offline angles & post for '专注中老年健康养生' must use split_vs/alert_closeup + info_blocks and ZERO bento/takeout/office-worker text
            ang_res = client.post(
                "/api/v1/desk/agent-studio/angles",
                json={
                    "publishing_account_id": acc["id"],
                    "source_kind": "question",
                    "source_input": "入冬降温后中老年人早上起床和出门散步要注意哪3件事？",
                },
            ).raise_for_status().json()
            self.assertFalse(ang_res["research_brief"]["is_food_recipe_account"])
            for ang in ang_res["angles"]:
                self.assertIn(ang["cover_layout"], ("split_vs", "alert_closeup"))

            post_res = client.post(
                "/api/v1/desk/agent-studio/posts",
                json={
                    "publishing_account_id": acc["id"],
                    "source_kind": "question",
                    "source_input": "入冬降温后中老年人早上起床和出门散步要注意哪3件事？",
                    "research_token": ang_res["research_token"],
                    "selected_angle": ang_res["angles"][0],
                    "selected_title": ang_res["angles"][0]["draft_title"],
                },
            ).raise_for_status().json()
            self.assertIn(post_res["cards"][0]["card_layout"], ("split_vs", "alert_closeup"))
            self.assertNotIn("美食食养首图", post_res["cards"][0]["image_prompt"])
            full_blob = agent_studio.json.dumps(post_res, ensure_ascii=False)
            for poisoned_word in ("打工人", "外卖盒", "冷冻肉", "便当", "砂锅"):
                self.assertNotIn(poisoned_word, full_blob)

    def test_v6_json_quote_repair_anti_child_swallow_step2_angle_search_and_no_midword_slice(self):
        """Regression guard for post_id=3 defects: inner-dict swallow, silent fallback masquerade, missing angle search, and mid-sentence slicing."""
        from easel.trends.llm_client import LLMError, extract_first_json_object

        # 1. Unescaped ASCII quotes inside Chinese prose (including comma-separated `"A", "B"` and `["髋部"]`) MUST be repaired cleanly!
        raw_with_unescaped_quotes = (
            '{"title_options": ["长辈摔跤后别急着拉起，做错一步伤更重"], '
            '"cards": [{"page_no": 1, "role": "cover", "headline": "摔跤别急着拉起", "desc": "重点排查["髋部"]疼痛"}], '
            '"caption_body": "很多人以为"马上把老人扶起来", "赶紧揉一揉"是孝顺，其实生拉硬拽极易造成二次骨折错位。\n记住先问痛再查能动。", '
            '"hashtags": ["中老年健康养生", "雪天防滑"]}'
        )
        repaired_obj = extract_first_json_object(raw_with_unescaped_quotes, required_keys=("cards", "caption_body"))
        self.assertIn("cards", repaired_obj)
        self.assertIn("马上把老人扶起来", repaired_obj["caption_body"])
        self.assertIn("赶紧揉一揉", repaired_obj["caption_body"])
        self.assertEqual(repaired_obj["hashtags"], ["中老年健康养生", "雪天防滑"])

        # Long pipe-separated `split_vs` subtext (>32 chars) MUST preserve BOTH left and right labels without cutting at `｜`!
        long_pair = "错误做法：一看到摔倒就心急生拉硬拽｜正确做法：先保持原姿问清髋腰剧痛处"
        split_prompt = agent_studio.build_dreamina_card_prompt(
            role="cover",
            headline="摔跤别急着拉起",
            subtext=long_pair,
            card_layout="split_vs",
            scene_desc="雪地左右分屏对比",
        )
        self.assertIn("左侧标签清晰写", split_prompt)
        self.assertIn("右侧标签清晰写", split_prompt)

        # Genuinely truncated outer JSON MUST raise LLMError instead of returning inner {"page_no": 1} dict!
        truncated_outer = '{"title_options": ["长辈摔跤"], "cards": [{"page_no": 1, "role": "cover", "headline": "摔跤别急着拉起"}]'
        with self.assertRaises(LLMError):
            extract_first_json_object(truncated_outer, required_keys=("cards", "caption_body"))

        # 2. Phrase protection & icon symbol sanitization (zero '先做减法更' half-sentence or '?' icon prompt)
        full_sub = "中老年健康养生常见踩坑点，先做减法更稳妥"
        prompt_out = agent_studio.build_dreamina_card_prompt(
            role="content",
            headline="摔倒后黄金60秒先排雷",
            subtext=full_sub,
            card_layout="info_blocks",
            blocks=[
                {"icon_hint": "放大镜问号?警示图标!", "title": "1. 先问剧痛部位", "desc": "保持原姿势轻声询问髋部、腰背与后脑有无剧痛"},
                {"icon_hint": "手指微动检查扁平图标", "title": "2. 观察肢体活动", "desc": "看手指脚趾能否自主微动，排查麻木或关节变形"},
            ],
            bottom_bar="怀疑骨折或头晕时务必原地垫厚衣保暖，切勿心急弯腰自行架上私家车后座颠簸送去检查",
        )
        self.assertIn(full_sub, prompt_out)
        self.assertNotIn("问号", prompt_out)
        self.assertNotIn("?", prompt_out)
        # Overlong >28-char bottom_bar trims cleanly at natural comma boundary rather than mid-word
        self.assertIn("“怀疑骨折或头晕时务必原地垫厚衣保暖”", prompt_out)
        self.assertNotIn("私家车后", prompt_out)

        with self._activate_member("v6_senior_user", "测试员", "agent", org="上海") as client:
            acc = client.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "银发健康记",
                    "platform_account": "yinfa_health_01",
                    "positioning": "专注中老年健康养生",
                },
            ).raise_for_status().json()

            # 3. Production LLM mode MUST reject corrupted child-dict/failed responses (502) instead of silently saving a Franken-post!
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio_research.web_search_enabled", return_value=False),
                patch("easel.trends.agent_studio.call_llm_json", return_value=({"page_no": 1, "headline": "单卡残片"}, "glm-4.7")),
            ):
                bad_resp = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "source_input": "直击湖北雪后现状",
                        "selected_title": "长辈摔跤后别急着拉起，做错一步伤更重",
                    },
                )
                self.assertEqual(bad_resp.status_code, 502)

            # 4. Step-2 targeted angle deep search queries the confirmed angle (NOT just generic '直击湖北雪后现状')!
            angle_queries: list[str] = []

            def fake_angle_ws(q: str, **kwargs):
                angle_queries.append(q)
                return [
                    {
                        "title": "老人雪天摔倒5步标准化排雷操作",
                        "media": "健康科普报",
                        "content": "老人摔倒切忌立即生拉硬拽，易致未移位髋部股骨颈骨裂错位；应保持原姿势先查意识呼吸、问疼痛部位。",
                        "url": "https://news.qq.com/rain/a/20261215FALL01",
                        "publish_date": "2026-12-15",
                    }
                ]

            valid_v6_post = {
                "title_options": ["长辈摔跤后别急着拉起，做错一步伤更重", "雪天老人滑倒千万别一把拽起"],
                "cards": [
                    {
                        "page_no": 1,
                        "role": "cover",
                        "card_layout": "split_vs",
                        "headline": "摔跤别急着拉起",
                        "subtext": "生拉硬拽起身｜先问痛查能动",
                        "scene_desc": "雪地左右对比：左侧硬拽胳膊老人痛苦，右侧蹲身侧先询问",
                        "bottom_bar": "看摔后处理3步 →",
                    },
                    {
                        "page_no": 2,
                        "role": "content",
                        "card_layout": "info_blocks",
                        "headline": "硬拽易让骨裂变错位",
                        "subtext": "雪天穿得厚看不出伤，黄金60秒按这3步排查",
                        "blocks": [
                            {"icon_hint": "保持卧姿呼唤意识扁平图标", "title": "保持原姿问意识", "desc": "先轻声呼唤看能否清楚回话，排查头晕胸闷诱因"},
                            {"icon_hint": "询问髋部腰背痛点扁平图标", "title": "重点问3处剧痛", "desc": "问大腿根髋部、腰背和后脑有无刺痛或不敢受力"},
                            {"icon_hint": "手指脚趾轻微活动扁平图标", "title": "轻动指趾看知觉", "desc": "让长辈自己轻动手指脚趾，观察有无麻木或变形"},
                        ],
                        "bottom_bar": "下页看：哪3种红灯信号一步都不能挪 →",
                    },
                    {
                        "page_no": 3,
                        "role": "content",
                        "card_layout": "info_blocks",
                        "headline": "红绿灯分情况处理",
                        "subtext": "看清能不能动再决定，切忌好心办坏事",
                        "blocks": [
                            {"icon_hint": "髋部剧痛禁止搬动扁平图标", "title": "红灯：髋腰剧痛变形", "desc": "大腿根痛或双腿长短不一，原地垫衣保暖等专业救援"},
                            {"icon_hint": "头晕呕吐平卧侧头扁平图标", "title": "红灯：头晕恶心嗜睡", "desc": "磕到后脑或意识模糊绝对别扶坐，防脑血管二次意外"},
                            {"icon_hint": "借椅子分步缓慢起身图标", "title": "绿灯：无痛缓借力起", "desc": "确认无剧痛眩晕，先翻身跪姿扶稳固椅凳分两段慢起"},
                        ],
                        "bottom_bar": "注意：怀疑骨折切勿弯腰硬塞进私家车后座",
                    },
                    {
                        "page_no": 4,
                        "role": "summary",
                        "card_layout": "info_blocks",
                        "headline": "顺手存：事后观察与防摔卡",
                        "subtext": "就算当时能走，回家48小时也要盯这3点",
                        "blocks": [
                            {"icon_hint": "48小时日历观察肿痛图标", "title": "盯48小时迟发伤", "desc": "留意次日是否新发局部肿胀淤青、头痛犯困或步态歪"},
                            {"icon_hint": "深齿防滑鞋底特写扁平图标", "title": "换深纹软胶防滑鞋", "desc": "雪天避开硬塑料平底鞋，选深锯齿橡胶底抓地更稳"},
                            {"icon_hint": "企鹅小碎步手不插兜图标", "title": "走企鹅步手别插兜", "desc": "微屈膝小碎步慢走，双手放口袋外随时保持身体平衡"},
                        ],
                        "bottom_bar": "日常科普仅供参考，摔后不适请及时做专业拍片检查",
                    },
                ],
                "caption_body": "雨雪冰冻天路面结暗冰，家里长辈穿得厚、反应慢，稍不留神滑一跤太常见了。很多子女第一反应是心疼赶紧一把拉起来，却不知道老年人骨质脆，本来只是没移位的轻微骨裂，硬拽一把反而可能错位伤到周围血管。\n\n图里把现场前60秒排雷、红绿灯判断和回家后的48小时观察清单全拆清楚了。再补一个很多人不知道的细节：万一怀疑伤了大腿根（髋部）或腰背，千万别为了赶时间把老人弯着腰硬塞进自家小轿车后座，原地拿厚羽绒服垫在身下隔绝冰面失温、等专业担架固定转运才最稳妥。\n\n主页常聊中老年日常养护与换季防病细节，先存好转给家里人备着。",
                "hashtags": ["中老年健康养生", "雪天防滑", "老人摔倒处理", "父母健康防护"],
                "first_comment": "雪天路滑，你们给爸妈买过最好穿防滑的冬鞋是哪种底？平时他们出门听劝吗？",
            }
            captured_post_llm_kwargs: list[dict] = []

            def fake_post_llm(sys_prompt: str, payload: dict, **kwargs):
                captured_post_llm_kwargs.append({"payload": payload, "kwargs": kwargs})
                return (valid_v6_post, "glm-4.7")

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio_research.web_search_enabled", return_value=True),
                patch("easel.trends.agent_studio_research.zhipu_web_search", side_effect=fake_angle_ws),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_post_llm),
            ):
                good_post = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "source_input": "直击湖北雪后现状",
                        "selected_title": "长辈摔跤后别急着拉起，做错一步伤更重",
                        "selected_angle": {
                            "id": "angle_3",
                            "hook_type": "做法正误对比",
                            "draft_title": "长辈摔跤后别急着拉起，做错一步伤更重",
                            "cover_layout": "split_vs",
                            "cover_headline": "摔跤别急着拉起",
                            "cover_subtext": "生拉硬拽起身｜先问痛查能动",
                            "cover_cta": "看摔后处理3步 →",
                            "cover_scene": "雪地左右对比：左侧硬拽胳膊老人痛苦，右侧蹲身侧先询问",
                            "inner_value": "首张内页纠偏生拉硬拽误区并给黄金60秒3步排查",
                        },
                    },
                ).raise_for_status().json()

            # Verify Step 2 searched the confirmed angle specifically AND enabled thinking=True!
            self.assertTrue(any("长辈摔跤后别急着拉起" in q for q in angle_queries), angle_queries)
            self.assertTrue(captured_post_llm_kwargs[0]["kwargs"].get("thinking"))
            self.assertTrue(good_post["research_brief"]["angle_facts"])
            self.assertIn("髋部股骨颈", good_post["research_brief"]["angle_facts"][0])

    def test_v7_four_stage_visual_director_multi_concept_fusion_and_3phase_redraw(self):
        """End-to-end architectural regression test for the test1 ('专注中高端医疗险' + '甲状腺结节') mismatch root causes."""
        long_thyroid_topic = (
            "美国新版甲状腺癌指南遭154位中国专家质疑，体检查出 1 厘米以下的可疑甲状腺结节，到底要不要做穿刺？"
        )
        # 1. Stage 1: Zero comma-truncation (2-clause & 3-clause) + Multi-concept word-boundary fusion
        extracted = agent_studio_research.extract_topic_core_entities(long_thyroid_topic)
        self.assertIn("甲状腺结节", extracted)
        self.assertIn("甲状腺结节", agent_studio._extract_topic_subject(long_thyroid_topic))
        three_clause = "某地老人清晨雪后出门买菜，被好心路人一把生拉硬拽扶起，最终查出髋部股骨颈错位骨折"
        self.assertIn("股骨颈错位骨折", agent_studio_research.extract_topic_core_entities(three_clause))

        fused_card = agent_studio_research.match_domain_card("专注中高端医疗险", long_thyroid_topic)
        self.assertEqual(fused_card["id"], "high_end_medical")
        self.assertLessEqual(len(fused_card["search_hint"]), 38)
        self.assertIn("核保规则", fused_card["search_hint"])
        self.assertTrue(any("TI-RADS" in g for g in fused_card["guardrails"]), fused_card["guardrails"])
        self.assertGreaterEqual(len(fused_card["guardrails"]), 4)

        # Verify Coding Plan Streamable-HTTP MCP SSE `web_search_prime` parser handles double-encoded JSON text cleanly
        sse_sample = (
            'id:2\nevent:message\n'
            'data:{"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"\\"[{\\\\\\"title\\\\\\":\\\\\\"甲状腺指南\\\\\\",'
            '\\\\\\"link\\\\\\":\\\\\\"https://news.qq.com/a/1\\\\\\",\\\\\\"content\\\\\\":\\\\\\"154位专家质疑\\\\\\"}]\\""}]}}\n\n'
        )
        parsed_rpc = agent_studio_research._parse_mcp_sse_or_json(sse_sample)
        inner_txt = parsed_rpc["result"]["content"][0]["text"]
        unwrapped = agent_studio.json.loads(agent_studio.json.loads(inner_txt))
        self.assertEqual(unwrapped[0]["title"], "甲状腺指南")

        # 2. Stage 4 VisualPromptAuditor: strips #Hex, px, dual-color '浅蓝或暖黄', hallway queues, hospital signboards,
        # normalizes ASCII quotes, exempts negative cliché clauses ('严禁画扁平卡通小人'), catches truncated tail copy,
        # rejects unquoted bare copy, and locks ANTI_GIBBERISH_SUFFIX <= 1900 chars.
        sample_cover = {
            "page_no": 1,
            "role": "cover",
            "card_layout": "split_vs",
            "headline": "结节投保中高端医疗怎么选？",
            "subtext": "1至3级智核直通｜4级人工核保评估",
            "visual_concept": "浅橡木桌面左右对决：左侧为带分级色条的超声检查单折页，右侧为盖有标体与除外双色印签的中高端医疗核保结论卡",
            "bottom_bar": "看3档核保对照 →",
            "render_text": True,
        }
        # Valid 2-line split prompt with ASCII quotes + negative cliché reminder + #Hex/px/dual-color/signboard -> preserved & cleaned!
        dirty_director_prompt = (
            "小红书3比4竖版封面，背景#F6F3EB配48px大字（浅蓝或暖黄高亮），远景三甲医院大楼虚化（严禁画扁平卡通小人与门诊走廊排队）。"
            '上方双行标题第一行"结节投保中高端"，第二行"医疗怎么选？"。'
            "桌面左右摆放超声分级色块单据与核保结论卡，左签“1至3级智核直通”，右签“4级人工核保评估”，"
            "右下角深色胶囊“看3档核保对照 →”。" + ("补充光影质感细节，" * 80)
        )
        audited = agent_studio_visual.audit_and_finalize_card_prompt(
            dirty_director_prompt,
            card=sample_cover,
            page_no=1,
            total_cards=4,
            post_title="有甲状腺结节买中高端医疗险？核保细节必看",
        )
        self.assertLessEqual(len(audited), 1900)
        self.assertTrue(audited.endswith(agent_studio_visual.ANTI_GIBBERISH_SUFFIX))
        self.assertNotIn("#F6F3EB", audited)
        self.assertNotIn("48px", audited)
        self.assertNotIn("浅蓝或暖黄", audited)
        self.assertNotIn("三甲医院大楼", audited)
        self.assertNotIn('"', audited)
        self.assertIn("“结节投保中高端”", audited)
        self.assertIn("“医疗怎么选？”", audited)
        self.assertNotIn("“结节投保中高端医疗怎么选？”", audited)  # Zero double-title ghosting!

        # A-not-A verb phrase ('穿不穿刺') splits cleanly without tearing '穿不' / '穿刺', and duplicate highlight quote rebuilds!
        self.assertEqual(
            agent_studio_visual.split_cover_headline_two_lines("结节穿不穿刺吵翻天"),
            ("结节穿不穿刺", "吵翻天"),
        )
        dup_highlight_prompt = (
            "1080乘1440封面，第一行“结节投保中高端医疗怎么选？”，第二行同样粗黑体其中“怎么选？”用琥珀黄高亮，"
            "左签“1至3级智核直通”，右签“4级人工核保评估”，右下角“看3档核保对照 →”。"
        )
        dedup_rebuilt = agent_studio_visual.audit_and_finalize_card_prompt(
            dup_highlight_prompt,
            card=sample_cover,
            page_no=1,
            total_cards=4,
        )
        self.assertEqual(dedup_rebuilt.count("怎么选"), 1)

        # Overlong prompt (>1800 chars BEFORE bottom_bar) where truncation cuts bottom_bar MUST rebuild cleanly ([High-1])!
        tail_cut_prompt = (
            "小红书3比4竖版封面，上方排“结节投保中高端医疗怎么选？”，左签“1至3级智核直通”，右签“4级人工核保评估”。"
            + ("细腻自然光影与纸张肌理描述，" * 145)
            + "右下角深色胶囊“看3档核保对照 →”。"
        )
        rebuilt_from_tail_cut = agent_studio_visual.audit_and_finalize_card_prompt(
            tail_cut_prompt,
            card=sample_cover,
            page_no=1,
            total_cards=4,
        )
        self.assertIn("“看3档核保对照 →”", rebuilt_from_tail_cut)

        # Bare unquoted copy (0 quotes) MUST NOT slip through ([High-2]) -> triggers editorial rebuild with proper `“...”`!
        unquoted_bare_prompt = (
            "小红书3比4竖版封面，上方排结节投保中高端医疗怎么选，左签1至3级智核直通，右签4级人工核保评估，"
            "桌面摆放单据对照，右下角写看3档核保对照。"
        )
        rebuilt_from_unquoted = agent_studio_visual.audit_and_finalize_card_prompt(
            unquoted_bare_prompt,
            card=sample_cover,
            page_no=1,
            total_cards=4,
        )
        self.assertIn("“1至3级智核直通”", rebuilt_from_unquoted)

        # Positive cliché stock prompt ('门诊走廊排队') triggers automatic deterministic editorial rebuild!
        cliche_prompt = (
            "上方排“结节投保中高端医疗怎么选？”，左签“1至3级智核直通”，右签“4级人工核保评估”，"
            "下方左侧画门诊走廊排队人群，右侧画白大褂医生微笑看诊，右下角“看3档核保对照 →”。"
        )
        rebuilt_from_cliche = agent_studio_visual.audit_and_finalize_card_prompt(
            cliche_prompt,
            card=sample_cover,
            page_no=1,
            total_cards=4,
        )
        self.assertNotIn("门诊走廊排队", rebuilt_from_cliche)
        self.assertNotIn("白大褂医生微笑", rebuilt_from_cliche)
        self.assertIn("超声检查单折页", rebuilt_from_cliche)

        # render_text=False produces pure text-free background prompt
        no_text_card = dict(sample_cover, render_text=False)
        no_text_prompt = agent_studio_visual.audit_and_finalize_card_prompt("", card=no_text_card, page_no=1, total_cards=4)
        self.assertIn("严禁出现任何排版文字", no_text_prompt)

        # [Blocker-1] Real `llm_client.call_llm_json` signature integration test (mocking ONLY `call_llm_text`, NOT `call_llm_json`!)
        raw_text_calls: list[dict] = []

        def fake_low_level_llm_text(sys_prompt: str, user_payload, **kw):
            raw_text_calls.append(kw)
            return (
                agent_studio.json.dumps(
                    {
                        "suite_style_spec": {
                            "archetype": "desk_document_editorial",
                            "palette_desc": "温润暖杏米白纸底与浅橡木桌面微距",
                            "typography_desc": "深墨黑粗黑体配单色暖琥珀黄高亮",
                        },
                        "card_prompts": [
                            {
                                "page_no": 1,
                                "card_layout": "split_vs",
                                "visual_concept": "超声分级单据与核保结论签对照",
                                "image_prompt": (
                                    "小红书3比4竖版封面，上方排“结节投保中高端医疗怎么选？”，"
                                    "左签“1至3级智核直通”，右签“4级人工核保评估”，右下角“看3档核保对照 →”，"
                                    "桌面左右呈现超声分级色块单据与核保结论签微距对照。"
                                ),
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                "glm-4.7",
            )

        with patch("easel.trends.llm_client.call_llm_text", side_effect=fake_low_level_llm_text):
            real_style, real_cards = agent_studio_visual.direct_suite_visual_prompts(
                [dict(sample_cover)],
                positioning="专注中高端医疗险",
                post_title="有甲状腺结节买中高端医疗险？核保细节必看",
                is_insurance=True,
                llm_enabled=True,
                llm_caller=agent_studio.call_llm_json,
            )
        self.assertEqual(len(raw_text_calls), 1)
        self.assertFalse(raw_text_calls[0]["allow_model_fallback"])
        self.assertFalse(raw_text_calls[0]["thinking"])
        self.assertEqual(raw_text_calls[0]["reasoning_effort"], "minimal")
        self.assertTrue(real_cards[0]["prompt_llm_sig"])
        self.assertEqual(real_style["archetype"], "desk_document_editorial")

        # Verify DEFAULT_GLM_MODEL is upgraded to glm-5.3-flash and enforces minimal reasoning_effort per GLM-5 spec
        from easel.trends import llm_client as lc
        self.assertEqual(lc.DEFAULT_GLM_MODEL, "glm-5.3-flash")
        sent_glm_bodies: list[dict] = []

        class _FakeHttpResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"choices":[{"finish_reason":"stop","message":{"content":"{\\"ok\\":true}"}}]}'

        def _fake_urlopen(req, timeout=15):
            sent_glm_bodies.append(agent_studio.json.loads(req.data.decode("utf-8")))
            return _FakeHttpResp()

        with patch("easel.trends.llm_client.urlopen", side_effect=_fake_urlopen):
            lc._call_zhipu_once("https://open.bigmodel.cn/api/coding/paas/v4/chat/completions", "k", "glm-5.3-flash", "sys", "u", max_tokens=500, timeout=10, json_mode=True, thinking=False)
            lc._call_zhipu_once("https://open.bigmodel.cn/api/coding/paas/v4/chat/completions", "k", "glm-5.3-flash", "sys", "u", max_tokens=500, timeout=10, json_mode=True, thinking=True)
        self.assertEqual(sent_glm_bodies[0]["thinking"], {"type": "enabled"})
        self.assertEqual(sent_glm_bodies[0]["reasoning_effort"], "minimal")
        self.assertEqual(sent_glm_bodies[1]["thinking"], {"type": "enabled"})
        self.assertEqual(sent_glm_bodies[1]["reasoning_effort"], "minimal")

        # 3. Full API pipeline: Stage 1 -> Stage 2 -> Stage 3 VisualDirector -> Zero-LLM PUT -> 3-Phase Lock-Free Redraw
        with self._activate_member("v7_test1_owner", "陈瞒", "agent", org="上海") as client:
            acc = client.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "platform": "xiaohongshu",
                    "name": "test1",
                    "platform_account": "test1_highend_med",
                    "positioning": "专注中高端医疗险",
                },
            ).raise_for_status().json()

            stage2_post_reply = {
                "title_options": ["体检查出甲状腺结节，买中高端医疗险看这3档"],
                "cards": [
                    {
                        "page_no": 1,
                        "role": "cover",
                        "card_layout": "split_vs",
                        "headline": "结节投保怎么过核保？",
                        "subtext": "1至3级智核过｜4级人工看穿刺",
                        "visual_concept": "暖光橡木桌面左右近景对照：左侧为带绿黄红分级色条的超声报告折页，右侧为中高端医疗险标体与除外核保结论签",
                        "bottom_bar": "看3档核保对照 →",
                    },
                    {
                        "page_no": 2,
                        "role": "content",
                        "card_layout": "editorial_diagram",
                        "headline": "核保不看穿刺争议看分级",
                        "subtext": "商保风控只认近半年超声TI-RADS等级与边界特征",
                        "visual_concept": "超声1至4级几何风险刻度条与放大镜聚焦毫米刻度尺特写",
                        "blocks": [
                            {"icon_hint": "超声分级几何色阶标尺符号", "title": "先看TI-RADS分级", "desc": "报告写明1至3级且边界清晰，多数产品可走线上智能核保"},
                            {"icon_hint": "毫米几何卡尺刻度符号", "title": "再看大小与钙化", "desc": "关注是否小于1厘米、有无点状强回声钙化与血流异常信号"},
                            {"icon_hint": "双通道分流箭头几何符号", "title": "勿盲目穿刺留记录", "desc": "未达穿刺指征先核对核保尺度，避免近期新发手术住院延期"},
                        ],
                        "bottom_bar": "下页看：1至4级对号入座核保结果表 →",
                    },
                    {
                        "page_no": 3,
                        "role": "content",
                        "card_layout": "matrix_compare",
                        "headline": "结节投保中高端3档对照",
                        "subtext": "翻开手头最近一次超声报告直接对号入座",
                        "visual_concept": "松石绿、琥珀黄、珊瑚红三行左窄右宽清晰对照矩阵表格",
                        "blocks": [
                            {"icon_hint": "松石绿圆环安心符号", "title": "1-2级囊性良性", "desc": "多数中高端医疗险智能核保可标体承保，特需直付不受限"},
                            {"icon_hint": "琥珀黄刻度留意符号", "title": "3级且无高危描述", "desc": "常见甲状腺疾病除外承保，部分核保宽松产品人工可争标体"},
                            {"icon_hint": "珊瑚红盾牌审慎符号", "title": "4级及以上或伴钙化", "desc": "智核通常拒保或延期，需提交半年复查或穿刺良性走人工核保"},
                        ],
                        "bottom_bar": "既往症免责条款：投保前已查出结节注意除外边界",
                    },
                    {
                        "page_no": 4,
                        "role": "summary",
                        "card_layout": "checklist_card",
                        "headline": "顺手存：投保前必备3样",
                        "subtext": "递交中高端医疗险人工核保前一次备齐不返工",
                        "visual_concept": "带翠绿勾选方框的一页纸清爽编辑备忘手账清单",
                        "blocks": [
                            {"icon_hint": "勾选报告折页线性符号", "title": "近6个月超声原件", "desc": "拍全超声图文描述与TI-RADS明确分级，勿只拍体检汇总页"},
                            {"icon_hint": "勾选甲功化验单线性符号", "title": "同步附上甲功五项", "desc": "TSH与抗体指标全部正常能显著提升人工核保通过概率"},
                            {"icon_hint": "勾选多司预核保线性符号", "title": "优先走无痕智能核保", "desc": "线上智核不留拒保底档，多对比含特需直付责任的长期版本"},
                        ],
                        "bottom_bar": "日常科普仅供参考，具体核保结论以保司条款与正式审核为准",
                    },
                ],
                "caption_body": "最近关于1厘米以下甲状腺结节要不要穿刺的专家讨论很热，不少打算配中高端医疗险的朋友翻出体检单都在问：不去穿刺会不会买不了医疗险？\n\n图里把1到4级对应的核保路径整理成了一页对照表，再补两个挑中高端医疗险很实用的经验：\n• 中高端医疗险最大的优势不仅是公立特需部/国际部直付不用排队，部分高端版本在人工核保尺度或既往症责任上也比普通版更灵活；\n• 如果体检汇总只写了“甲状腺结节”没写TI-RADS几级，先去开具明确分级的专项超声复查单再投保，往往比直接裸投划算得多。\n\n主页常聊中高端医疗险条款对比与体检异常核保实操，先把对照表存好备查。",
                "hashtags": ["中高端医疗险", "甲状腺结节核保", "带病投保避坑", "特需医疗直付"],
                "first_comment": "翻开你或家人最近的体检单，甲状腺超声写的是TI-RADS几级？有没有遇到过智能核保卡壳？",
            }
            stage3_director_reply = {
                "suite_style_spec": {
                    "archetype": "desk_document_editorial",
                    "palette_desc": "温润暖杏米白编辑质感纸底与浅橡木桌面微距，柔和45度窗边自然光",
                    "typography_desc": "深墨黑端正粗黑体主标题，配单色暖琥珀金荧光笔刷重点强调",
                },
                "card_prompts": [
                    {
                        "page_no": 1,
                        "card_layout": "split_vs",
                        "visual_concept": "浅橡木桌面左右对决：左侧超声分级色条报告单，右侧中高端医疗核保结论卡",
                        "image_prompt": (
                            "小红书3比4竖版高点击实物对照封面，温润暖杏米白编辑纸底。上方百分之二十四紧凑排双行深墨粗黑体："
                            "第一行“结节投保”，第二行“怎么过核保？”（仅在核保二字下垫一抹暖琥珀金荧光笔刷）。"
                            "下方百分之七十六细白线分隔左右桌面45度微距实拍：左侧为带绿黄红几何色阶条的超声检查报告单折页与银色放大镜，"
                            "右侧为质感厚实的深青色中高端医疗保障卡夹与盖有通过印签的核保结论卡（纸面仅几何色块示意）。"
                            "左右上方悬浮白底圆角胶囊签，左侧“1至3级智核过”，右侧“4级人工看穿刺”，右下角深炭黑胶囊“看3档核保对照 →”。"
                        ),
                    }
                ],
            }

            llm_calls: list[str] = []

            def fake_multi_stage_llm(sys_prompt: str, payload: dict, **kwargs):
                purpose = kwargs.get("purpose", "")
                llm_calls.append(purpose)
                if purpose == "agent_studio_post":
                    return (stage2_post_reply, "glm-4.7")
                if purpose == "agent_studio_verifier":
                    return ({"verdict": "PASS", "defects": []}, "glm-4.7")
                if purpose == "agent_studio_visual_director":
                    return (stage3_director_reply, "glm-4.7")
                if purpose == "agent_studio_visual_single":
                    t_card = payload["target_card"]
                    return (
                        {
                            "page_no": payload["page_no"],
                            "card_layout": t_card["card_layout"],
                            "visual_concept": payload.get("user_custom_scene") or "定制重绘单据对照画面",
                            "image_prompt": (
                                f"小红书3比4竖版定制重绘封面，上方排“{t_card['headline']}”，"
                                f"对比签“{t_card['subtext']}”，右下角“{t_card['bottom_bar']}”，"
                                f"画面呈现：{payload.get('user_custom_scene') or '定制单据微距对照'}。"
                            ),
                        },
                        "glm-4.7",
                    )
                raise AssertionError(f"Unexpected LLM purpose: {purpose}")

            # Pass a stale Step-1 selected_angle containing the old buggy '普通部排队等｜特需部快直付' cover fields
            stale_step1_angle = {
                "id": "angle_1",
                "hook_type": "核保分级标尺",
                "draft_title": "有甲状腺结节买中高端医疗险？核保细节必看",
                "core_thesis": "紧扣1厘米以下甲状腺结节超声TI-RADS 1-3级与4级分界，拆清中高端医疗险智核与人核路径",
                "cover_headline": "旧阶段盲猜废标题",
                "cover_subtext": "普通部排队等｜特需部快直付",
                "cover_scene": "门诊走廊排队 vs 特需诊室白大褂医生微笑看诊",
                "inner_value": "P2拆TI-RADS分级机理，P3给1-4级三档核保矩阵，P4给投保前3样材料清单",
            }
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio_research.web_search_enabled", return_value=False),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_multi_stage_llm),
            ):
                created = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "source_input": long_thyroid_topic,
                        "selected_angle": stale_step1_angle,
                        "selected_title": stale_step1_angle["draft_title"],
                    },
                ).raise_for_status().json()

            self.assertEqual(llm_calls, ["agent_studio_post", "agent_studio_verifier", "agent_studio_visual_director"])
            self.assertEqual(created["suite_style_spec"]["archetype"], "desk_document_editorial")
            # P1 MUST come from Stage-2 + Stage-3 single-source truth, NEVER overwritten by stale '普通部排队等'!
            self.assertEqual(created["cards"][0]["headline"], "结节投保怎么过核保？")
            self.assertEqual(created["cards"][0]["subtext"], "1至3级智核过｜4级人工看穿刺")
            self.assertNotIn("普通部排队等", created["cards"][0]["image_prompt"])
            self.assertIn("超声检查报告单折页", created["cards"][0]["image_prompt"])
            self.assertEqual(created["cards"][2]["card_layout"], "matrix_compare")
            self.assertEqual(created["cards"][3]["card_layout"], "checklist_card")
            self.assertGreaterEqual(len(created["research_brief"]["domain_guardrails"]), 4)
            self.assertTrue(any("TI-RADS" in g for g in created["research_brief"]["domain_guardrails"]))

            # PUT /posts/{id} MUST make ZERO LLM calls, keep unchanged P1 VisualDirector prompt, and refresh edited P2 prompt!
            llm_calls.clear()
            pid = created["id"]
            p1_director_prompt = created["cards"][0]["image_prompt"]
            put_cards = [
                {
                    "page_no": c["page_no"],
                    "role": c["role"],
                    "card_layout": c["card_layout"],
                    "headline": "核保核心只盯超声分级" if c["page_no"] == 2 else c["headline"],
                    "subtext": c["subtext"],
                    "scene_desc": c["scene_desc"],
                    "blocks": c["blocks"] if c["role"] != "cover" else None,
                    "bottom_bar": c["bottom_bar"],
                }
                for c in created["cards"]
            ]
            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_multi_stage_llm),
            ):
                saved = client.put(
                    f"/api/v1/desk/agent-studio/posts/{pid}",
                    json={
                        "selected_title": created["selected_title"],
                        "title_options": created["title_options"],
                        "cards": put_cards,
                        "caption_body": created["caption_body"],
                        "hashtags": created["hashtags"],
                        "first_comment": created["first_comment"],
                    },
                ).raise_for_status().json()
            self.assertEqual(llm_calls, [])  # Strictly zero LLM calls inside PUT!
            self.assertEqual(saved["cards"][0]["image_prompt"], p1_director_prompt)
            self.assertIn("“核保核心只盯超声分级”", saved["cards"][1]["image_prompt"])

            # 3-Phase submit_card_image: unchanged P1 skips LLM; edited P1 triggers single-card VisualDirector outside DB lock
            submitted_prompts: list[str] = []

            def fake_dreamina_submit(prompt: str, size: str = "1080x1440") -> str:
                submitted_prompts.append(prompt)
                return f"task-v7-{len(submitted_prompts)}"

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_multi_stage_llm),
                patch("easel.trends.agent_studio.submit_dreamina_image_upstream", side_effect=fake_dreamina_submit),
            ):
                # Unchanged P1 -> 0 LLM calls, uses Stage-3 VisualDirector prompt directly
                client.post(f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/image", json={"force_regenerate": True}).raise_for_status()
                self.assertEqual(llm_calls, [])
                self.assertEqual(submitted_prompts[-1], p1_director_prompt)

                # Edited P1 scene + headline -> triggers single-card VisualDirector in Phase 2 without clobbering P2..P4!
                redraw_res = client.post(
                    f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/image",
                    json={
                        "headline": "甲状腺结节投保必看",
                        "scene_desc": "木桌左侧放超声报告色阶条，右侧放特需直付核保通过卡",
                        "force_regenerate": True,
                    },
                ).raise_for_status().json()
                self.assertEqual(llm_calls, ["agent_studio_visual_single"])
                self.assertIn("“甲状腺结节投保必看”", submitted_prompts[-1])
                self.assertIn("特需直付核保通过卡", redraw_res["card"]["visual_concept"])

                # Explicit empty scene_desc="" clears old carrier so VisualDirector generates fresh carrier ([Medium-1])
                cleared_res = client.post(
                    f"/api/v1/desk/agent-studio/posts/{pid}/cards/1/image",
                    json={
                        "headline": "结节核保新标尺",
                        "scene_desc": "",
                        "force_regenerate": True,
                    },
                ).raise_for_status().json()
                self.assertEqual(cleared_res["card"]["visual_concept"], "定制重绘单据对照画面")

            # Verify sibling P2 edited headline was NOT overwritten by P1's Phase-3 commit
            after_p1_redraw = client.get(f"/api/v1/desk/agent-studio/posts/{pid}").raise_for_status().json()
            self.assertEqual(after_p1_redraw["cards"][1]["headline"], "核保核心只盯超声分级")

    def test_v8_polysemous_search_verifier_repair_3page_adaptive_and_hook_rotation(self):
        """V8 regression test covering boba-tea polysemous search pinning, PostVerifier JSON-Patch repair, 3-page layout, and hook rotation."""
        boba_topic = "珍珠奶茶的珍珠是塑料做的？谣言"
        # 1. Polysemous anchor pinning & stale/off-topic filtering
        anchor = agent_studio_research.extract_subject_qualifier(boba_topic)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["anchor"], "珍珠奶茶")
        self.assertTrue(
            agent_studio_research._is_stale_or_polluted_hit(
                title="珍珠粉面膜与珍珠项链保养全攻略",
                content="2002年5月11日，天然海水珍珠粉美白护肤与珠宝鉴定指南",
                pub_date="2002-05-11",
                qualifier=anchor,
            )
        )
        self.assertFalse(
            agent_studio_research._is_stale_or_polluted_hit(
                title="珍珠奶茶里的珍珠到底是什么做的？糖油热量真相拆解",
                content="2025年11月报道：回顾2012年塑化剂传言，黑糖珍珠主料为木薯淀粉，一份珍珠热量约等于半碗白米饭。",
                pub_date="2025-11-18",
                qualifier=anchor,
            )
        )
        # Reject overseas UGC spam & unrelated sidebar bronze-relic noise
        self.assertTrue(
            agent_studio_research._is_stale_or_polluted_hit(
                title="流氓跑不伤膝盖",
                content="运动视频",
                pub_date="2025-10-01",
                url="https://www.youtube.com/watch?v=abc",
            )
        )
        self.assertTrue(
            agent_studio_research._is_stale_or_polluted_hit(
                title="收藏了解！这些珍贵青铜器都出土自陕西宝鸡",
                content="陕西宝鸡青铜器博物院馆藏文物展。" + ("正文内容" * 40) + "侧边栏推荐：奶茶优惠券",
                pub_date="2025-10-01",
                qualifier=anchor,
            )
        )

        # Verify lexical sanitizer NEVER mangles statutory Medicare/insurance terms or normal '菠萝扎嘴', and splits '10岁娃的肠道警报' cleanly
        sanitized_sample = agent_studio_verifier.sanitize_medical_risk_phrases_in_post({
            "title_options": ["测试标题"],
            "cards": [
                {
                    "page_no": 1,
                    "headline": "以为嚼的是塑料",
                    "subtext": "谣言传了十年｜真相比你想的更扎嘴",
                    "bottom_bar": "筛查口诀在P2 →",
                    "blocks": [],
                }
            ],
            "caption_body": "菠萝扎嘴其实是蛋白酶；0免赔少儿门急诊险、职工医保门诊统筹与二级及以上公立医院普通部不该被误改；跑去医院开药才需转写。",
            "first_comment": "评论区聊聊",
        })
        self.assertEqual(sanitized_sample["cards"][0]["headline"], "以为嚼着不放心")
        self.assertEqual(sanitized_sample["cards"][0]["subtext"], "老说法传了十年｜真相比你想的更扎心")
        self.assertEqual(sanitized_sample["cards"][0]["bottom_bar"], "筛查口诀看下页 →")
        self.assertIn("菠萝扎嘴", sanitized_sample["caption_body"])
        self.assertIn("0免赔少儿门急诊险", sanitized_sample["caption_body"])
        self.assertIn("职工医保门诊统筹", sanitized_sample["caption_body"])
        self.assertIn("二级及以上公立医院普通部", sanitized_sample["caption_body"])
        self.assertIn("去线下检查开药", sanitized_sample["caption_body"])
        self.assertEqual(agent_studio_visual.split_cover_headline_two_lines("10岁娃的肠道警报"), ("10岁娃的", "肠道警报"))
        norm_ang = agent_studio._normalize_angles_output(
            [
                {
                    "draft_title": "32岁小伙夜跑半月，膝盖先撑不住了",
                    "traffic_hook": "🔥跑步冲击是体重3~5倍",
                    "bridge_hook": "🌉拍核磁前讲清受伤外力起因",
                    "inner_value": "（见上）",
                    "who_stops": "夜跑上班族",
                    "who_replies": "报跑量",
                }
            ],
            fallback_list=[],
        )
        self.assertNotIn("见上", norm_ang[0]["inner_value"])
        self.assertIn("跑步冲击是体重3~5倍", norm_ang[0]["inner_value"])

        search_queries_sent: list[str] = []

        def fake_web_search(query: str, count: int = 3, timeout: float = 3.8, qualifier: dict | None = None) -> list[dict]:
            search_queries_sent.append(query)
            return [
                {
                    "title": "珍珠奶茶里的珍珠到底是什么做的？糖油热量真相拆解",
                    "media": "科普中国",
                    "url": "https://health.example.com/2025/boba-truth",
                    "publish_date": "2025-11-18",
                    "content": "2025年11月报道：回顾2012年塑化剂传言，黑糖珍珠主料为木薯淀粉，一份珍珠热量约等于半碗白米饭。",
                },
            ]

        base_brief = {
            "track_id": "health_lifestyle",
            "track_label": "日常健康生活",
            "event_facts": [],
            "angle_facts": [],
            "domain_guardrails": [],
            "sources": [],
        }
        with (
            patch("easel.trends.agent_studio_research.web_search_enabled", return_value=True),
            patch("easel.trends.agent_studio_research.zhipu_web_search", side_effect=fake_web_search),
        ):
            # Notice confirmed_title dropped '奶茶' ('珍珠真是塑料做的？'), yet pinned_prefix MUST restore '珍珠奶茶'!
            enriched = agent_studio_research.enrich_research_brief_for_angle(
                base_brief,
                positioning="分享全家好好吃饭与热搜健康真相的日常避坑笔记",
                confirmed_title="珍珠真是塑料做的？真相让人意外",
                angle_headline="嚼着像塑料谁敢喝？",
                angle_inner_value="半碗饭热量换算",
                topic_text=boba_topic,
            )
        self.assertEqual(len(search_queries_sent), 1)
        self.assertTrue(search_queries_sent[0].startswith("珍珠奶茶 "), search_queries_sent[0])
        self.assertEqual(len(enriched["angle_facts"]), 1)
        self.assertIn("半碗白米饭", enriched["angle_facts"][0])

        # 2. Deterministic + LLM PostVerifier & Single-Pass Surgical JSON-Patch Repair + 3-page layout preservation + hook rotation
        with self._activate_member("v8_creator", "机构伙伴小周", "agent", org="江苏") as client:
            acc = client.post(
                "/api/v1/desk/publishing-accounts",
                json={
                    "name": "小周的生活避坑手账",
                    "platform": "xiaohongshu",
                    "platform_account": "xiaozhou_xhs_01",
                    "positioning": "分享全家好好吃饭、好好睡觉与热搜健康真相的日常避坑笔记",
                },
            ).raise_for_status().json()

            # Simulate old Post #7 defective LLM draft (3 pages): P1 spoiler, P2 '以讹传讹', P3 '小票上的配料表', caption fake story + '消化科'
            flawed_3page_draft = {
                "title_options": ["珍珠真是塑料做的？真相让人意外", "喝奶茶总怕嚼塑料？真正伤身的是这口隐形糖", "奶茶配料避坑指南"],
                "selected_title": "珍珠真是塑料做的？真相让人意外",
                "cards": [
                    {
                        "page_no": 1,
                        "role": "cover",
                        "card_layout": "split_vs",
                        "headline": "珍珠是塑料做的？",
                        "subtext": "一杯奶茶里的珍珠｜一包木薯淀粉粉团",
                        "visual_concept": "冰奶茶黑珍珠微距对比桌面玻璃碗原料",
                        "blocks": [],
                        "bottom_bar": "右滑看热量换算 →",
                    },
                    {
                        "page_no": 2,
                        "role": "content",
                        "card_layout": "info_blocks",
                        "headline": "不是塑料，是半碗糖油饭",
                        "subtext": "塑化剂旧闻被传成塑料，以讹传讹最伤公信力",
                        "visual_concept": "奶茶杯旁摆放半碗白米饭与方糖块微距换算图解",
                        "blocks": [
                            {"icon_hint": "热量换算符号", "title": "1勺黑糖珍珠=半碗饭", "desc": "木薯淀粉煮透后吸满黑糖浆，单份配料热量直奔160大卡"},
                            {"icon_hint": "植脂末警示符号", "title": "奶精基底藏反式脂肪", "desc": "点单盯紧鲜牛乳标识，避开植脂末勾兑的高脂奶盖基底"},
                        ],
                        "bottom_bar": "管住配料和糖度，解馋不爆卡",
                    },
                    {
                        "page_no": 3,
                        "role": "summary",
                        "card_layout": "checklist_card",
                        "headline": "点奶茶不踩坑3条铁律",
                        "subtext": "下次点单照着勾选就够了",
                        "visual_concept": "带绿色勾选框的一页清爽点单避坑备忘清单",
                        "blocks": [
                            {"icon_hint": "勾选配料符号", "title": "翻看小票上的配料表", "desc": "拿到奶茶先看小票上的配料表确认有没有奇怪添加剂"},
                            {"icon_hint": "勾选换配料符号", "title": "珍珠换成寒天或仙草", "desc": "同样有咀嚼感但热量直降七成，选微糖或无糖鲜奶底"},
                            {"icon_hint": "勾选体检符号", "title": "体检前3天断高糖饮品", "desc": "避免空腹血糖一过性飙高留档，影响后续健康告知评估"},
                        ],
                        "bottom_bar": "日常饮食科普仅供参考",
                    },
                ],
                "caption_body": (
                    "很多人喝奶茶嚼到硬芯就怀疑是塑料。上个月我买的一杯就是这样，后来问了三甲医院消化科主任医师才知道，"
                    "珍珠其实是木薯淀粉做的。真正要注意的是糖油热量，年度体检前3天记得停掉高糖奶茶，免得空腹血糖异常记入体检档案影响买保险。"
                ),
                "hashtags": ["珍珠奶茶", "奶茶热量换算", "体检避坑"],
                "first_comment": "你最近喝的奶茶珍珠软糯吗？去翻翻小票上的配料表评论区聊聊！",
            }

            repair_patch_reply = {
                "patched_title": "嚼奶茶珍珠怕是塑料？真正刺客藏在半碗糖饭里",
                "patched_cards": [
                    {
                        "page_no": 1,
                        "role": "cover",
                        "card_layout": "split_vs",
                        "headline": "嚼着像塑料谁敢喝？",
                        "subtext": "以为是胶鞋底｜其实是半碗糖油饭",
                        "visual_concept": "琥珀色黑糖珍珠冰奶茶吸管特写与半碗白米饭加六块方糖同框微距对比",
                        "blocks": [],
                        "bottom_bar": "右滑看3步换单法 →",
                    },
                    {
                        "page_no": 3,
                        "role": "summary",
                        "card_layout": "checklist_card",
                        "headline": "解馋不爆卡3条点单铁律",
                        "subtext": "下次打开点单小程序直接照抄",
                        "visual_concept": "带翠绿勾选框的一页清爽奶茶换单与体检护档清单",
                        "blocks": [
                            {"icon_hint": "勾选基底符号", "title": "基底认准鲜牛乳标识", "desc": "点单页避开植脂末风味饮料，选纯鲜奶加无糖茶底更清爽"},
                            {"icon_hint": "勾选小料符号", "title": "珍珠换寒天热量降7成", "desc": "用脆波波寒天或纯仙草替代黑糖珍珠，保留嚼劲少吃半碗饭"},
                            {"icon_hint": "勾选体检护档符号", "title": "体检前3天停高糖奶茶", "desc": "防空腹血糖与甘油三酯一过性飘红留档，省去后续复查核保麻烦"},
                        ],
                        "bottom_bar": "日常饮食与体检备忘仅供参考",
                    },
                ],
                "patched_caption_body": (
                    "不少朋友嚼到煮夹生或冰镇变硬的奶茶珍珠，第一反应都是怕吃到塑料。其实那种Q弹嚼劲来自木薯淀粉糊化，"
                    "真正该提防的不是塑料，而是熬煮黑糖珍珠吸进去的那半碗饭热量。\n\n"
                    "平时嘴馋想喝，直接把黑糖珍珠换成寒天或无糖仙草，基底认准鲜牛乳，一杯就能省下近150大卡。"
                    "另外提醒个很容易吃亏的细节：单位年度体检前3天记得停掉高糖奶茶和夜宵，不少人因为前晚一杯全糖奶茶导致空腹血糖临时飘红，"
                    "一旦写进体检汇总留档，后面办健康类保障审核还得自费复查糖化血红蛋白自证清白。"
                ),
                "patched_first_comment": "你平时点奶茶默认几分糖：A.无糖/三分糖克制派 B.至少半糖快乐派？评论区报个字母！",
            }

            v8_llm_calls: list[str] = []

            def fake_v8_llm(sys_prompt: str, payload: dict, **kwargs):
                purpose = kwargs.get("purpose", "")
                v8_llm_calls.append(purpose)
                if purpose == "agent_studio_post":
                    return (flawed_3page_draft, "glm-5.3-flash")
                if purpose == "agent_studio_verifier":
                    # Deterministic audit already found P1/P2/P3/caption/first_comment issues; LLM verifier confirms
                    return (
                        {
                            "verdict": "REPAIR_NEEDED",
                            "defects": [
                                {"target": "cover", "issue": "P1副标直接写出木薯淀粉泄底，需改为反常识热量悬念"},
                                {"target": "card_3", "issue": "奶茶小票没有配料表，需改为小程序真实换单动作"},
                            ],
                        },
                        "glm-5.3-flash",
                    )
                if purpose == "agent_studio_repair":
                    return (repair_patch_reply, "glm-5.3-flash")
                if purpose == "agent_studio_visual_director":
                    return (
                        {
                            "suite_style_spec": {
                                "archetype": "food_lifestyle_closeup",
                                "palette_desc": "明亮奶油暖白铜版杂志纸底",
                                "typography_desc": "深炭黑粗黑体主标题配暖珊瑚橙单点高亮",
                            },
                            "card_prompts": [],
                        },
                        "glm-5.3-flash",
                    )
                if purpose == "agent_studio_refine":
                    # Attempt to return 4 cards during refine of a 3-card post -> must stay locked to 3 cards!
                    extra_cards = list(payload["current_cards"]) + [
                        {
                            "page_no": 4,
                            "role": "summary",
                            "card_layout": "checklist_card",
                            "headline": "多余第4页",
                            "subtext": "不应扩页",
                            "visual_concept": "备忘清单",
                            "blocks": [{"icon_hint": "勾选", "title": "测试项一", "desc": "测试说明文字保持完整长度"}],
                            "bottom_bar": "仅供参考",
                        }
                    ]
                    return (
                        {
                            "selected_title": payload["current_selected_title"],
                            "title_options": [payload["current_selected_title"]],
                            "cards": extra_cards,
                            "caption_body": payload["current_caption_body"],
                            "hashtags": payload["current_hashtags"],
                            "first_comment": payload["current_first_comment"],
                        },
                        "glm-5.3-flash",
                    )
                raise AssertionError(f"Unexpected purpose: {purpose}")

            with (
                patch.dict(os.environ, {"ZHIPU_API_KEY": "fake-key"}),
                patch("easel.trends.agent_studio_research.web_search_enabled", return_value=False),
                patch("easel.trends.agent_studio.call_llm_json", side_effect=fake_v8_llm),
            ):
                post1 = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "source_input": boba_topic,
                    },
                ).raise_for_status().json()

                # Verify verifier + repair executed cleanly
                self.assertIn("agent_studio_verifier", v8_llm_calls)
                self.assertIn("agent_studio_repair", v8_llm_calls)
                self.assertEqual(len(post1["cards"]), 3)
                # 3-page summary card MUST stay role='summary' & card_layout='checklist_card' (NOT hijacked to matrix_compare!)
                self.assertEqual(post1["cards"][2]["role"], "summary")
                self.assertEqual(post1["cards"][2]["card_layout"], "checklist_card")
                # Cover spoiler,小票配料表,以讹传讹,上个月我买,消化科 MUST all be eliminated!
                self.assertNotIn("木薯淀粉", post1["cards"][0]["subtext"])
                self.assertIn("半碗糖油饭", post1["cards"][0]["subtext"])
                self.assertNotIn("以讹传讹", post1["cards"][1]["subtext"])
                self.assertNotIn("小票", post1["cards"][2]["blocks"][0]["title"])
                self.assertNotIn("小票", post1["first_comment"])
                self.assertNotIn("上个月我买", post1["caption_body"])
                self.assertNotIn("消化科", post1["caption_body"])
                self.assertTrue(post1["bridge_hook_type"])
                first_hook = post1["bridge_hook_type"]

                # Second consecutive post on the SAME account with the SAME scenario MUST rotate to a different bridge_hook_type!
                post2 = client.post(
                    "/api/v1/desk/agent-studio/posts",
                    json={
                        "publishing_account_id": acc["id"],
                        "source_kind": "hotspot",
                        "source_input": "无糖奶茶真的不升血糖吗？实测结果出炉",
                    },
                ).raise_for_status().json()
                self.assertNotEqual(post2["bridge_hook_type"], first_hook)

                # Refine on 3-page post1 MUST lock target_card_count=3 and never accidentally expand to 4 pages
                refined = client.post(
                    f"/api/v1/desk/agent-studio/posts/{post1['id']}/refine",
                    json={"instruction": "把标题语气改得更亲切一点"},
                ).raise_for_status().json()
                self.assertEqual(len(refined["cards"]), 3)
                self.assertEqual(refined["cards"][2]["role"], "summary")

    def test_v8_open_ended_persona_distiller_quick_starter_and_explicit_soft_bridge_mode(self):
        from easel.trends import agent_studio_skills

        # 1. Explicit soft_8_2 / stealth_9_1 bridge_mode must NOT be overridden by is_insurance_positioning
        ins_pos = "干过8年理赔客服的二胎爸爸，平时聊日常健康与医保看诊避坑"
        self.assertTrue(agent_studio_research.is_insurance_positioning(ins_pos))
        soft_ammo = agent_studio_skills.select_insider_bridge_ammo(
            positioning=ins_pos,
            topic_text="32岁小伙夜跑半个月膝盖积液",
            requested_bridge_mode="soft_8_2",
        )
        self.assertEqual(soft_ammo["bridge_mode"], "soft_8_2")
        self.assertIn("8:2 黄金创意软桥接模式", agent_studio_skills.build_v8_angle_system_prompt(soft_ammo))
        self.assertIn("8:2 黄金买方软桥接铁律", agent_studio_skills.build_v8_post_system_prompt(soft_ammo))

        # Meanwhile, empty requested_bridge_mode on pure insurance vertical accounts keeps legacy direct_5_5 default
        default_ins_ammo = agent_studio_skills.select_insider_bridge_ammo(
            positioning="专注0-12岁儿童医疗险与门急诊险挑选对比",
            topic_text="儿童门急诊报销",
            requested_bridge_mode="",
        )
        self.assertEqual(default_ins_ammo["bridge_mode"], "direct_5_5")
        self.assertIn("直球专业保障解读模式（5:5）", agent_studio_skills.build_v8_angle_system_prompt(default_ins_ammo))

        with self._activate_member("agent_zhejiang_persona", "林姐", "agent", org="浙江") as client:

            boot = client.get("/api/v1/desk/agent-studio/bootstrap").raise_for_status().json()
            self.assertEqual(len(boot["presets"]["persona_inspiration_groups"]), 4)
            self.assertEqual(len(boot["presets"]["legacy_clone_examples"]), 5)

            # 2. Zero-barrier quick_starter produces 4 distinct non-cloning open-topic personas
            seen_pos = set()
            for v_idx in range(4):
                qs_res = client.post(
                    "/api/v1/desk/agent-studio/personas/distill",
                    json={"mode": "quick_starter", "account_name": "林姐生活记", "variant_index": v_idx},
                ).raise_for_status().json()
                pv = qs_res["preview"]
                self.assertEqual(pv["mode"], "quick_starter")
                self.assertIn("浙江", pv["positioning"])
                self.assertFalse(agent_studio_research.is_insurance_positioning(pv["positioning"]))
                self.assertFalse(agent_studio_research.is_food_recipe_positioning(pv["positioning"]))
                self.assertEqual(len(pv["nickname_suggestions"]), 3)
                self.assertEqual(len(pv["hotspot_demos"]), 2)
                seen_pos.add(pv["positioning"])
            self.assertEqual(len(seen_pos), 4)

            # 3. Empty self_intro in custom mode returns 422
            bad_res = client.post(
                "/api/v1/desk/agent-studio/personas/distill",
                json={"mode": "custom", "self_intro": "[]"},
            )
            self.assertEqual(bad_res.status_code, 422)

            # 4. Offline deterministic custom distill scrubs hard-sell insurance labels unless explicitly requested
            off_res = client.post(
                "/api/v1/desk/agent-studio/personas/distill",
                json={
                    "mode": "custom",
                    "self_intro": "干了5年保险理赔和报销审核，平时喜欢跑步和研究减脂餐的二胎爸爸",
                    "account_name": "老周算账",
                },
            ).raise_for_status().json()
            off_pv = off_res["preview"]
            self.assertNotIn("卖保险", off_pv["positioning"])
            self.assertTrue(agent_studio_research.is_open_lifestyle_positioning(off_pv["positioning"]))
            self.assertFalse(agent_studio_research.is_insurance_positioning(off_pv["positioning"]))
            self.assertFalse(agent_studio_research.is_food_recipe_positioning(off_pv["positioning"]))
            self.assertFalse(agent_studio_research.is_senior_vertical_positioning(off_pv["positioning"]))

            # Offline ideas & extract_positioning_core for V8 open-topic personas never produce awkward "坚持扎根浙江..." fragments
            qs_pos = "扎根浙江、擅长算清生活明白账的身边老友，用实在口吻结合日常热搜拆解饮食真相、运动防护与家庭看诊省钱避坑清单"
            self.assertEqual(agent_studio_research.extract_positioning_core(qs_pos, 14), "日常健康避坑")
            self.assertFalse(agent_studio_research.is_senior_vertical_positioning(qs_pos))
            off_ideas = agent_studio_research.build_offline_positioning_ideas(qs_pos)
            self.assertEqual(len(off_ideas), 6)
            for item in off_ideas:
                self.assertNotIn("扎根浙江", item["title"])
                self.assertNotIn("、", item["title"])

            # 5. Online LLM custom distill sanitizes accidental hard-sell terms & preserves vivid cross-hotspot demos
            def fake_llm_distill(system_prompt, user_payload, **kwargs):
                return (
                    {
                        "voice_tag": "95后养猫较真党 · 全热点通吃",
                        "positioning": "95后独居养两只猫的成分较真打工人，爱扒日常热搜背后的健康真相、体检报告门道与百万医疗险看诊省钱清单",
                        "nickname_suggestions": ["阿橘成分笔记", "金牌保单整理师小陈", "养猫较真派小陈", "小陈生活明白账"],
                        "bio_suggestion": "👋 95后独居两猫铲屎官 · 配料表较真党\n🔍 扒热搜健康传言 · 翻译体检单人话\n📋 攒年轻人看诊办事不花冤枉钱攻略\n❤️ 有用记得顺手存下",
                        "hotspot_demos": [
                            {
                                "hotspot": "吃喝热搜《珍珠奶茶的珍珠是塑料做的？》",
                                "demo_title": "配料表党扒完奶茶：没塑料但糖油账吓人",
                                "angle_note": "前80%拆木薯淀粉老化与350大卡热量等式，尾页提醒体检尿酸临界别随手开慢病药留档",
                            },
                            {
                                "hotspot": "职场热搜《95后连续加班半个月猛冒白发》",
                                "demo_title": "熬夜冒白发别急着染！打工人先看这2个指标",
                                "angle_note": "前80%拆酪氨酸酶断供逆转窗口，尾页提醒排查心慌失眠慎留焦虑诊断词",
                            },
                        ],
                    },
                    "glm-4.7",
                )

            with (
                patch.object(agent_studio, "llm_enabled_for_desk", return_value=True),
                patch.object(agent_studio, "call_llm_json", side_effect=fake_llm_distill),
            ):
                llm_res = client.post(
                    "/api/v1/desk/agent-studio/personas/distill",
                    json={
                        "mode": "custom",
                        "self_intro": "95后独居养两只猫，平时买东西必看配料表，经常熬夜加班",
                        "account_name": "小陈",
                    },
                ).raise_for_status().json()
                llm_pv = llm_res["preview"]
                self.assertEqual(llm_res["generator"], "glm-4.7")
                self.assertNotIn("百万医疗险", llm_pv["positioning"])
                self.assertIn("大病看诊花费", llm_pv["positioning"])
                self.assertNotIn("金牌保单整理师小陈", llm_pv["nickname_suggestions"])
                self.assertEqual(len(llm_pv["hotspot_demos"]), 2)
                self.assertEqual(llm_res["compliance_notices"], [])

                # And saving that positioning directly into /api/v1/desk/publishing-accounts works seamlessly
                saved_acc = client.post(
                    "/api/v1/desk/publishing-accounts",
                    json={
                        "platform": "xiaohongshu",
                        "name": llm_pv["nickname_suggestions"][0],
                        "platform_account": "xiaochen_cat_95",
                        "positioning": llm_pv["positioning"],
                        "active": True,
                    },
                ).raise_for_status().json()
                self.assertEqual(saved_acc["positioning"], llm_pv["positioning"])

    def test_codebase_hygiene_zero_banned_labels_zero_inner_html_and_fk_clean(self):
        root = Path(__file__).resolve().parents[1]
        targets = [
            root / "easel/trends/agent_studio.py",
            root / "easel/trends/agent_studio_pregen.py",
            root / "easel/trends/agent_studio_research.py",
            root / "easel/trends/agent_studio_visual.py",
            root / "easel/trends/agent_studio_skills.py",
            root / "easel/trends/agent_studio_verifier.py",
            root / "easel/trends/publishing_accounts.py",
            root / "easel/trends/cloud_static/agent-studio.js",
            root / "easel/trends/cloud_static/agent-studio.css",
            root / "easel/trends/cloud_static/publishing-accounts.js",
        ]
        banned_label = "\u5185\u7f51"
        for file_path in targets:
            content = file_path.read_text(encoding="utf-8")
            self.assertNotIn(banned_label, content, f"Banned environment label found in {file_path.name}")
            if file_path.suffix == ".js":
                self.assertNotIn("innerHTML", content, f"Unsafe innerHTML found in {file_path.name}")
                self.assertNotIn("outerHTML", content, f"Unsafe outerHTML found in {file_path.name}")
                self.assertNotIn("insertAdjacentHTML", content, f"Unsafe insertAdjacentHTML found in {file_path.name}")

        self.assertEqual(agent_studio.clean_env_labels(f"来自{banned_label}环境"), "来自工作台环境")

        index_html = (root / "easel/trends/cloud_static/index.html").read_text(encoding="utf-8")
        self.assertNotIn(banned_label, index_html)
        self.assertIn("沪ICP备2026064807号-1", index_html)
        self.assertIn('id="publishing-positioning-examples"', index_html)
        self.assertEqual(index_html.count('id="publishing-back-link"'), 1)

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            self.assertEqual(fk_issues, [])


if __name__ == "__main__":
    unittest.main()
