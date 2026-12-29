from __future__ import annotations

import json
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from easel.trends.agent_studio import ensure_agent_studio_schema
from easel.trends.agent_studio_pregen import ensure_agent_pregen_schema
from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.persona_onboarding import char_ngram_jaccard, resolve_account_gene_creative_overrides


class PersonaOnboardingSingularityTests(unittest.TestCase):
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
        self.addCleanup(self.tmpdir.cleanup)
        self.db_path = Path(self.tmpdir.name) / "persona_singularity.sqlite3"
        self.archive = HotspotArchive(self.db_path)
        self.settings = CloudSettings(
            self.db_path,
            token_hex(),
            token_hex(),
            team_owner_username="hq_super",
        )
        self.desk = EditorialDesk(self.archive, team_owner_username=self.settings.team_owner_username)
        self.app = create_app(self.settings, schedule=False)
        self.pw = "Persona2026!#"

        # Activate super admin
        self.super_client = self._activate_member("hq_super", "总部超管", "admin", org="总部")

    def _activate_member(self, username: str, display_name: str, role: str, org: str = "总部") -> TestClient:
        inv = self.desk.invite(username, display_name, role, org=org)
        client = TestClient(self.app, base_url="https://testserver")
        resp = client.post("/api/v1/desk/activate", json={"code": inv["code"], "password": self.pw})
        self.assertEqual(resp.status_code, 200, resp.text)
        return client

    def _create_pub_account(self, client: TestClient, name: str, acct_id: str, positioning: str = "初始家庭健康科普") -> dict:
        resp = client.post(
            "/api/v1/desk/publishing-accounts",
            json={
                "name": name,
                "platform": "xiaohongshu",
                "platform_account": acct_id,
                "positioning": positioning,
            },
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def test_catalog_completeness_and_org_isolated_usage_counts(self):
        sz_agent = self._activate_member("sz_agent_01", "深圳小陈", "agent", org="深圳")
        sh_agent = self._activate_member("sh_agent_01", "上海小林", "agent", org="上海")

        cat_resp = sz_agent.get("/api/v1/desk/persona-onboarding/catalog")
        self.assertEqual(cat_resp.status_code, 200, cat_resp.text)
        cat = cat_resp.json()

        self.assertEqual(cat["actor_org"], "深圳")
        self.assertIn("深圳", cat["recommended_cities"])
        self.assertEqual(len(cat["doors"]), 6)
        self.assertEqual(len(cat["mother_tracks"]), 27)
        self.assertEqual(len(cat["sample_cards"]), 90)
        self.assertGreaterEqual(len(cat["career_lenses"]), 25)
        self.assertEqual(len(cat["voice_skeletons"]), 8)
        self.assertGreaterEqual(len(cat["question_tree"]), 4)

        female_cards = [c for c in cat["sample_cards"] if c["gender"] == "female"]
        male_cards = [c for c in cat["sample_cards"] if c["gender"] == "male"]
        self.assertEqual(len(female_cards), 68)
        self.assertEqual(len(male_cards), 22)

        # Verify full 15-sector Big Health coverage & >=550 search keywords across the 90 cards
        unique_sectors = {c.get("sector_label") for c in cat["sample_cards"] if c.get("sector_label")}
        self.assertEqual(len(unique_sectors), 15)
        unique_search_kws = {kw for c in cat["sample_cards"] for kw in (c.get("search_keywords") or [])}
        self.assertGreaterEqual(len(unique_search_kws), 550)

        # Bind q2_f_tax_pension_calculator in Shenzhen and verify org_usage_count increments in Shenzhen but NOT in Shanghai
        target_card_id = "q2_f_tax_pension_calculator"
        sz_pub = self._create_pub_account(sz_agent, "深圳算账姐", "sz_xhs_001")
        asm = sz_agent.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "card_fission",
                "account_id": sz_pub["id"],
                "sample_card_id": target_card_id,
                "city_anchor": "深圳",
                "nickname_seed": "小陈",
            },
        ).json()
        cand = asm["candidates"][0]
        apply_res = sz_agent.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": sz_pub["id"],
                "source_mode": "card_fission",
                "mother_track_id": cand["mother_track_id"],
                "sample_card_id": target_card_id,
                "gender": cand["gender"],
                "life_stage_id": cand["life_stage_id"],
                "career_lens_id": cand["career_lens_id"],
                "voice_skeleton_id": cand["voice_skeleton_id"],
                "city_anchor": "深圳",
                "bio_structure_id": cand["bio_structure_id"],
                "visual_skin_id": cand["visual_skin_id"],
                "palette_seed_id": cand["palette_seed_id"],
                "cover_layout_id": cand["cover_layout_id"],
                "positioning": cand["positioning"],
                "bio_text": cand["bio_suggestion"],
            },
        )
        self.assertEqual(apply_res.status_code, 200, apply_res.text)

        sz_cat2 = sz_agent.get("/api/v1/desk/persona-onboarding/catalog").json()
        sh_cat2 = sh_agent.get("/api/v1/desk/persona-onboarding/catalog").json()
        sz_ip01 = next(c for c in sz_cat2["sample_cards"] if c["id"] == target_card_id)
        sh_ip01 = next(c for c in sh_cat2["sample_cards"] if c["id"] == target_card_id)
        self.assertEqual(sz_ip01["org_usage_count"], 1)
        self.assertEqual(sh_ip01["org_usage_count"], 0)

    def test_extreme_35_same_city_same_answers_anti_collision_gate(self):
        """
        Simulate 35 agents in the EXACT same city (深圳) picking the EXACT same questionnaire options
        (female + newlywed_kids_27_38 + 2A_tax_pension + finance_acc + 劝退算账派).
        Every applied Bio must pass <= 0.35 pairwise 3-gram Jaccard similarity across all 595 pairs,
        and rotate across multiple bio templates and visual palettes.
        """
        applied_bios: list[str] = []
        applied_structures: set[str] = set()
        applied_palettes: set[str] = set()

        for i in range(35):
            client = self._activate_member(f"sz_same_{i:02d}", f"深圳伙伴{i:02d}", "agent", org="深圳")
            pub = self._create_pub_account(client, f"深漂伙伴{i:02d}", f"sz_same_xhs_{i:02d}")

            asm_resp = client.post(
                "/api/v1/desk/persona-onboarding/assemble",
                json={
                    "mode": "questionnaire",
                    "account_id": pub["id"],
                    "gender": "female",
                    "life_stage_id": "newlywed_kids_27_38",
                    "quadrant_id": "Q2_医保个税养老算账",
                    "mother_track_id": "2A_tax_pension",
                    "career_lens_id": "finance_acc",
                    "voice_skeleton_id": "劝退算账派",
                    "city_anchor": "深圳",
                    "nickname_seed": f"伙伴{i:02d}",
                },
            )
            self.assertEqual(asm_resp.status_code, 200, asm_resp.text)
            cand = asm_resp.json()["candidates"][0]

            app_resp = client.post(
                "/api/v1/desk/persona-onboarding/apply",
                json={
                    "publishing_account_id": pub["id"],
                    "source_mode": "questionnaire",
                    "mother_track_id": cand["mother_track_id"],
                    "sample_card_id": cand["sample_card_id"],
                    "gender": cand["gender"],
                    "life_stage_id": cand["life_stage_id"],
                    "career_lens_id": cand["career_lens_id"],
                    "voice_skeleton_id": cand["voice_skeleton_id"],
                    "city_anchor": "深圳",
                    "bio_structure_id": cand["bio_structure_id"],
                    "visual_skin_id": cand["visual_skin_id"],
                    "palette_seed_id": cand["palette_seed_id"],
                    "cover_layout_id": cand["cover_layout_id"],
                    "positioning": cand["positioning"],
                    "bio_text": cand["bio_suggestion"],
                },
            )
            self.assertEqual(app_resp.status_code, 200, f"Failed at agent #{i}: {app_resp.text}")
            applied_bios.append(cand["bio_suggestion"])
            applied_structures.add(cand["bio_structure_id"])
            applied_palettes.add(cand["palette_seed_id"])

        self.assertEqual(len(set(applied_bios)), 35)
        self.assertGreaterEqual(len(applied_structures), 12)
        self.assertGreaterEqual(len(applied_palettes), 4)

        # Pairwise check across all 35 * 34 / 2 = 595 pairs
        max_pairwise = 0.0
        for idx_a in range(len(applied_bios)):
            for idx_b in range(idx_a + 1, len(applied_bios)):
                sim = char_ngram_jaccard(applied_bios[idx_a], applied_bios[idx_b])
                max_pairwise = max(max_pairwise, sim)
                self.assertLessEqual(
                    sim,
                    0.35,
                    f"Pair ({idx_a}, {idx_b}) exceeded 35% 3-gram Jaccard ({sim:.3f}):\n{applied_bios[idx_a]}\n---\n{applied_bios[idx_b]}",
                )

        # Attempt to force-apply a cloned bio from agent #0 onto a 36th account -> must be blocked by 409 hard gate!
        clone_client = self._activate_member("sz_cloner", "抄袭测试", "agent", org="深圳")
        clone_pub = self._create_pub_account(clone_client, "抄袭号", "sz_clone_99")
        dup_resp = clone_client.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": clone_pub["id"],
                "source_mode": "questionnaire",
                "mother_track_id": "2A_tax_pension",
                "gender": "female",
                "life_stage_id": "newlywed_kids_27_38",
                "career_lens_id": "finance_acc",
                "voice_skeleton_id": "劝退算账派",
                "city_anchor": "深圳",
                "positioning": "深圳财务宝妈拆解个人养老金与专项附加扣除退税实操手册",
                "bio_text": applied_bios[0],
            },
        )
        self.assertEqual(dup_resp.status_code, 409, dup_resp.text)

    def test_card_fission_and_real_experience_p6_lock(self):
        client = self._activate_member("bj_agent", "北京小周", "agent", org="北京")
        pub = self._create_pub_account(client, "北京周姐", "bj_xhs_101")

        # 1) Picking 3E_real_lived_care_recovery WITHOUT confirmed_real_experience must return 400
        blocked_asm = client.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "questionnaire",
                "account_id": pub["id"],
                "gender": "female",
                "life_stage_id": "lived_elder_care",
                "mother_track_id": "3E_real_lived_care_recovery",
                "career_lens_id": "lived_elder_caregiver",
                "voice_skeleton_id": "过来人温情派",
                "city_anchor": "北京",
                "confirmed_real_experience": False,
            },
        )
        self.assertEqual(blocked_asm.status_code, 400, blocked_asm.text)

        # 2) Confirming real experience succeeds in assemble, but apply still blocks if confirmed_real_experience=False
        ok_asm = client.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "questionnaire",
                "account_id": pub["id"],
                "gender": "female",
                "life_stage_id": "lived_elder_care",
                "mother_track_id": "3E_real_lived_care_recovery",
                "career_lens_id": "lived_elder_caregiver",
                "voice_skeleton_id": "过来人温情派",
                "city_anchor": "北京",
                "confirmed_real_experience": True,
            },
        )
        self.assertEqual(ok_asm.status_code, 200, ok_asm.text)
        cand = ok_asm.json()["candidates"][0]
        self.assertTrue(cand["requires_real_experience"])

        blocked_apply = client.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": pub["id"],
                "source_mode": "questionnaire",
                "mother_track_id": cand["mother_track_id"],
                "gender": cand["gender"],
                "life_stage_id": cand["life_stage_id"],
                "career_lens_id": cand["career_lens_id"],
                "voice_skeleton_id": cand["voice_skeleton_id"],
                "city_anchor": "北京",
                "positioning": cand["positioning"],
                "bio_text": cand["bio_suggestion"],
                "confirmed_real_experience": False,
            },
        )
        self.assertEqual(blocked_apply.status_code, 400, blocked_apply.text)

        ok_apply = client.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": pub["id"],
                "source_mode": "questionnaire",
                "mother_track_id": cand["mother_track_id"],
                "gender": cand["gender"],
                "life_stage_id": cand["life_stage_id"],
                "career_lens_id": cand["career_lens_id"],
                "voice_skeleton_id": cand["voice_skeleton_id"],
                "city_anchor": "北京",
                "positioning": cand["positioning"],
                "bio_text": cand["bio_suggestion"],
                "confirmed_real_experience": True,
            },
        )
        self.assertEqual(ok_apply.status_code, 200, ok_apply.text)

    def test_compliance_redlines_block_hard_ads_fake_doctors_and_adverse_selection(self):
        client = self._activate_member("gz_agent", "广州阿明", "agent", org="广东")
        pub = self._create_pub_account(client, "广州阿明说社保", "gz_xhs_201")

        bad_payloads = [
            ("我是资深保险代理人，欢迎私信加我微定制全套方案", "硬广导流词"),
            ("三甲医院心内科主治医师在线看诊开药", "冒充临床医生"),
            ("买医疗险前教你隐瞒病史，千万别用医保卡看病买药", "逆选择违规诱导"),
        ]
        for bad_bio, label in bad_payloads:
            resp = client.post(
                "/api/v1/desk/persona-onboarding/apply",
                json={
                    "publishing_account_id": pub["id"],
                    "source_mode": "questionnaire",
                    "mother_track_id": "2B_city_cross_medicare",
                    "gender": "male",
                    "life_stage_id": "sandwich_pillar_32_46",
                    "career_lens_id": "hr_admin",
                    "voice_skeleton_id": "办事攻略派",
                    "city_anchor": "广州",
                    "positioning": "广州人事老兵拆解医保门诊共济与异地备案实操清单",
                    "bio_text": bad_bio,
                },
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {label}, got {resp.status_code}: {resp.text}")

    def test_persona_switch_preserves_historical_posts_and_drives_agent_studio_overrides(self):
        ensure_agent_studio_schema(self.desk)
        ensure_agent_pregen_schema(self.desk)

        client = self._activate_member("hz_agent", "杭州小苏", "agent", org="浙江")
        pub = self._create_pub_account(client, "杭州小苏手记", "hz_xhs_301", positioning="旧版一句话定位")

        now = time.time()
        with self.desk.write() as db:
            owner_id = int(db.execute("SELECT id FROM desk_accounts WHERE username = 'hz_agent'").fetchone()[0])
            cur = db.execute(
                """
                INSERT INTO desk_agent_posts (
                    owner_id, org, publishing_account_id, positioning_snapshot,
                    source_kind, source_input, visual_style, selected_title,
                    title_options_json, cards_json, caption_body, hashtags_json,
                    first_comment, generator, revision, created_at, updated_at
                ) VALUES (?, '浙江', ?, '旧版一句话定位', 'question', '存量历史选题', 'warm_desk',
                          '存量历史成稿标题', '["存量历史成稿标题"]', '[]', '存量历史正文不可被覆盖',
                          '["#医保"]', '存量首评', 'glm-4.7', 1, ?, ?)
                """,
                (owner_id, pub["id"], now, now),
            )
            hist_post_id = int(cur.lastrowid)
            db.execute(
                """
                INSERT INTO desk_agent_daily_packages (
                    day_key, publishing_account_id, owner_id, org, status,
                    post_id, source_kind, topic_title, trigger_kind, created_at, updated_at
                ) VALUES ('2026-12-28', ?, ?, '浙江', 'ready', ?, 'hotspot', '今日已就绪成品包', 'scheduled', ?, ?)
                """,
                (pub["id"], owner_id, hist_post_id, now, now),
            )

        asm = client.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "questionnaire",
                "account_id": pub["id"],
                "gender": "female",
                "life_stage_id": "sandwich_pillar_32_46",
                "mother_track_id": "2B_city_cross_medicare",
                "career_lens_id": "hospital_escort",
                "voice_skeleton_id": "表格拆解派",
                "city_anchor": "杭州",
            },
        ).json()
        cand = asm["candidates"][0]

        apply_resp = client.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": pub["id"],
                "source_mode": "questionnaire",
                "mother_track_id": cand["mother_track_id"],
                "sample_card_id": cand["sample_card_id"],
                "gender": cand["gender"],
                "life_stage_id": cand["life_stage_id"],
                "career_lens_id": cand["career_lens_id"],
                "voice_skeleton_id": cand["voice_skeleton_id"],
                "city_anchor": "杭州",
                "bio_structure_id": cand["bio_structure_id"],
                "visual_skin_id": cand["visual_skin_id"],
                "palette_seed_id": "sage_linen",
                "cover_layout_id": "matrix_compare",
                "positioning": cand["positioning"],
                "bio_text": cand["bio_suggestion"],
                "update_account_name": "杭城苏姐算医保",
            },
        )
        self.assertEqual(apply_resp.status_code, 200, apply_resp.text)
        applied = apply_resp.json()
        self.assertEqual(applied["account_name"], "杭城苏姐算医保")
        self.assertGreaterEqual(applied["revision"], 2)

        # Verify historical post & daily ready package remain 100% untouched
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            post_row = conn.execute("SELECT * FROM desk_agent_posts WHERE id = ?", (hist_post_id,)).fetchone()
            self.assertEqual(post_row["selected_title"], "存量历史成稿标题")
            self.assertEqual(post_row["caption_body"], "存量历史正文不可被覆盖")
            self.assertEqual(post_row["positioning_snapshot"], "旧版一句话定位")

            pkg_row = conn.execute(
                "SELECT * FROM desk_agent_daily_packages WHERE publishing_account_id = ?",
                (pub["id"],),
            ).fetchone()
            self.assertEqual(pkg_row["status"], "ready")
            self.assertEqual(pkg_row["post_id"], hist_post_id)

            persona_row = conn.execute(
                "SELECT * FROM desk_agent_personas WHERE publishing_account_id = ?",
                (pub["id"],),
            ).fetchone()
            self.assertIsNotNone(persona_row)
            self.assertEqual(persona_row["positioning_summary"], cand["positioning"])

        # Verify AI Studio creative override hook returns the bound 5D gene & palette
        overrides = resolve_account_gene_creative_overrides(self.desk, pub["id"])
        self.assertIsNotNone(overrides)
        self.assertEqual(overrides["palette_seed_id"], "sage_linen")
        self.assertEqual(overrides["palette_seed"]["id"], "sage_linen")
        self.assertEqual(overrides["cover_layout_id"], "matrix_compare")
        self.assertEqual(overrides["persona_gene_profile"]["city_anchor"], "杭州")
        self.assertTrue(len(overrides["persona_gene_profile"]["anti_pitfalls"]) >= 1)

    def test_rbac_history_privacy_and_live_hot_import_lifecycle(self):
        sz_owner = self._activate_member("sz_owner", "深圳本人", "agent", org="深圳")
        sz_peer = self._activate_member("sz_peer", "深圳同事", "agent", org="深圳")
        sz_admin = self._activate_member("sz_admin", "深圳管理员", "admin", org="深圳")
        sh_admin = self._activate_member("sh_admin", "上海管理员", "admin", org="上海")

        pub = self._create_pub_account(sz_owner, "深圳本人号", "sz_priv_01")
        asm = sz_owner.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "card_fission",
                "account_id": pub["id"],
                "sample_card_id": "q2_f_local_city_medicare_map",
                "city_anchor": "深圳",
            },
        ).json()
        cand = asm["candidates"][0]
        sz_owner.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": pub["id"],
                "source_mode": "card_fission",
                "mother_track_id": cand["mother_track_id"],
                "sample_card_id": "q2_f_local_city_medicare_map",
                "gender": cand["gender"],
                "life_stage_id": cand["life_stage_id"],
                "career_lens_id": cand["career_lens_id"],
                "voice_skeleton_id": cand["voice_skeleton_id"],
                "city_anchor": "深圳",
                "positioning": cand["positioning"],
                "bio_text": cand["bio_suggestion"],
            },
        ).raise_for_status()

        # History privacy isolation
        self.assertEqual(
            sz_peer.get(f"/api/v1/desk/persona-onboarding/history?account_id={pub['id']}").status_code,
            403,
        )
        self.assertEqual(
            sh_admin.get(f"/api/v1/desk/persona-onboarding/history?account_id={pub['id']}").status_code,
            403,
        )
        self.assertEqual(
            sz_owner.get(f"/api/v1/desk/persona-onboarding/history?account_id={pub['id']}").status_code,
            200,
        )
        self.assertEqual(
            sz_admin.get(f"/api/v1/desk/persona-onboarding/history?account_id={pub['id']}").status_code,
            200,
        )
        self.assertEqual(
            self.super_client.get(f"/api/v1/desk/persona-onboarding/history?account_id={pub['id']}").status_code,
            200,
        )

        # Non-super-admin cannot import IP packs
        self.assertEqual(
            sz_admin.post("/api/v1/desk/persona-onboarding/admin/import-pack", json={"sample_cards": []}).status_code,
            403,
        )

        # Super-admin importing a card WITHOUT benchmark_refs must be rejected (400: data-driven singularity rule!)
        no_evidence_resp = self.super_client.post(
            "/api/v1/desk/persona-onboarding/admin/import-pack",
            json={
                "source_tag": "bad_ai_guess_pack",
                "sample_cards": [
                    {
                        "id": "ip_bad_ai_guess",
                        "mother_track_id": "2C_maternity_kids_medicare",
                        "gender": "female",
                        "style_tag": "AI拍脑袋人设",
                        "positioning": "深圳宝妈拆解新生儿医保与少儿门诊报销流程清单",
                        "bio_lines": ["在深圳带娃研究少儿医保", "把参保窗口材料拆成一页纸", "有用的清单记得收藏"],
                        "benchmark_refs": [],
                    }
                ],
            },
        )
        self.assertEqual(no_evidence_resp.status_code, 400, no_evidence_resp.text)

        # Super-admin hot-imports valid evidence-backed card ip_53_hot_huiminbao
        hot_import_resp = self.super_client.post(
            "/api/v1/desk/persona-onboarding/admin/import-pack",
            json={
                "source_tag": "2026Q4_incremental_huiminbao",
                "sample_cards": [
                    {
                        "id": "ip_53_hot_huiminbao",
                        "mother_track_id": "1B_parents_huiminbao_ltc",
                        "quadrant": "Q1_贴近保险直转",
                        "gender": "male",
                        "default_life_stage_id": "sandwich_pillar_32_46",
                        "default_career_lens_id": "data_engineer",
                        "default_voice_skeleton_id": "硬核横评派",
                        "style_tag": "同城惠民保免赔额测评哥",
                        "nickname_templates": ["{名}算惠民保", "{名}拆免赔额"],
                        "positioning": "长三角理工爸爸横向测评各城惠民保免赔额、特药目录与既往症报销比例红线",
                        "bio_lines": [
                            "📊 理工男爸爸｜专扒各城惠民保免赔额和特药表",
                            "🧮 帮爸妈算清既往症报销比例，不花冤枉钱",
                            "📌 主页置顶同城参保窗口期与目录对比表",
                        ],
                        "hotspot_demos": [
                            {
                                "hotspot": "2027城市惠民保参保开启",
                                "demo_title": "150块惠民保值不值得续？看完这3条免赔额红线再交钱",
                                "angle_note": "用一页表格算清住院自付门槛与院外特药报销比例",
                            }
                        ],
                        "benchmark_refs": ["小龙探险记(2,476粉/单篇14.1万阅)", "小保弟(3,318粉/惠民保高赞测评)"],
                        "anti_pitfalls": ["严禁贬低当地政府惠民保或诱导停缴基本医保"],
                    }
                ],
            },
        )
        self.assertEqual(hot_import_resp.status_code, 200, hot_import_resp.text)
        self.assertEqual(hot_import_resp.json()["imported_count"], 1)

        # Catalog immediately reflects 91 active sample cards without restart!
        cat_53 = sz_owner.get("/api/v1/desk/persona-onboarding/catalog").json()
        self.assertEqual(cat_53["evidence_stats"]["active_sample_cards_count"], 91)

        # Bind an account to ip_53_hot_huiminbao, then archive it, and verify existing account snapshot is unbroken!
        pub2 = self._create_pub_account(sz_owner, "深圳阿哲测评", "sz_hot_53")
        asm53 = sz_owner.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "card_fission",
                "account_id": pub2["id"],
                "sample_card_id": "ip_53_hot_huiminbao",
                "city_anchor": "深圳",
            },
        ).json()
        cand53 = asm53["candidates"][0]
        sz_owner.post(
            "/api/v1/desk/persona-onboarding/apply",
            json={
                "publishing_account_id": pub2["id"],
                "source_mode": "card_fission",
                "mother_track_id": cand53["mother_track_id"],
                "sample_card_id": "ip_53_hot_huiminbao",
                "gender": cand53["gender"],
                "life_stage_id": cand53["life_stage_id"],
                "career_lens_id": cand53["career_lens_id"],
                "voice_skeleton_id": cand53["voice_skeleton_id"],
                "city_anchor": "深圳",
                "positioning": cand53["positioning"],
                "bio_text": cand53["bio_suggestion"],
            },
        ).raise_for_status()

        arch_resp = self.super_client.patch(
            "/api/v1/desk/persona-onboarding/admin/items/sample_card/ip_53_hot_huiminbao",
            json={"active": False},
        )
        self.assertEqual(arch_resp.status_code, 200, arch_resp.text)

        cat_after_arch = sz_owner.get("/api/v1/desk/persona-onboarding/catalog").json()
        self.assertEqual(cat_after_arch["evidence_stats"]["active_sample_cards_count"], 90)

        # Existing bound account still resolves full gene creative overrides!
        ov2 = resolve_account_gene_creative_overrides(self.desk, pub2["id"])
        self.assertIsNotNone(ov2)
        self.assertEqual(ov2["mother_track_id"], "1B_parents_huiminbao_ltc")

    def test_cli_ingest_persona_pack_filtering_end_to_end(self):
        raw_input = Path(self.tmpdir.name) / "raw_scraped.json"
        out_pack = Path(self.tmpdir.name) / "clean_pack.json"

        raw_rows = [
            {
                "nickname": "成都梅姐算社保",
                "bio": "前内网企业10年HR老兵｜坐标成都\n把灵活就业医保和生育津贴拆成一页明白账\n置顶同城办事窗口材料清单",
                "fans": 1860,
                "read_median": 46800,
                "gender": "female",
                "sample_title": "成都灵活就业医保交哪档最划算？一张表算清退休年限",
                "keyword": "灵活就业医保",
            },
            {
                "nickname": "王主任心内科科普",
                "bio": "三甲医院副主任医师，门诊时间周二上午",
                "fans": 55000,
                "read_median": 82000,
                "gender": "male",
                "sample_title": "冠心病支架术后吃药指南",
                "keyword": "心内科",
            },
            {
                "nickname": "金牌保险经纪人小李",
                "bio": "资深保险代理人，全网比价加我微免费定制家庭方案",
                "fans": 3200,
                "read_median": 19000,
                "gender": "male",
                "sample_title": "重疾险榜单测评",
                "keyword": "重疾险",
            },
            {
                "nickname": "低阅水号",
                "bio": "每天分享一点养生心情",
                "fans": 400,
                "read_median": 320,
                "gender": "female",
                "sample_title": "早安打卡",
                "keyword": "养生",
            },
            {
                "nickname": "抗癌日记小雨",
                "bio": "确诊晚期化疗第6次，记录病房心路历程",
                "fans": 1200,
                "read_median": 95000,
                "gender": "female",
                "sample_title": "收到病理报告那天在医院哭了一夜",
                "keyword": "肿瘤化疗",
            },
        ]
        raw_input.write_text(json.dumps(raw_rows, ensure_ascii=False, indent=2), encoding="utf-8")

        script_path = Path(__file__).resolve().parents[1] / "scripts" / "ingest_persona_pack.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(script_path),
                "--input",
                str(raw_input),
                "--output",
                str(out_pack),
                "--source-tag",
                "chengdu_medicare_batch",
                "--min-reads",
                "5000",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertTrue(out_pack.exists(), proc.stderr)
        pack_data = json.loads(out_pack.read_text(encoding="utf-8"))

        # Forbidden environment label must be stripped automatically
        self.assertNotIn("内网", json.dumps(pack_data, ensure_ascii=False))
        cards = pack_data["sample_cards"]
        self.assertEqual(len(cards), 1)
        self.assertTrue(len(cards[0]["benchmark_refs"]) >= 1)
        self.assertEqual(pack_data["audit_summary"]["rejected_count"], 4)

        # Hot-import the CLI-generated pack directly into the live API!
        imp = self.super_client.post(
            "/api/v1/desk/persona-onboarding/admin/import-pack",
            json={
                "source_tag": pack_data["source_tag"],
                "sample_cards": cards,
            },
        )
        self.assertEqual(imp.status_code, 200, imp.text)
        self.assertEqual(imp.json()["imported_count"], 1)

    def test_zero_jargon_in_catalog_and_assembled_user_visible_copy(self):
        """Regression guard: forbid internal engineering/research lingo in user-facing catalog & assembled outputs."""
        import re

        jargon_re = re.compile(
            r"(母盘|大盘|实证|裂变|锚点|骨架|透镜|五维|基因|3-gram|桥接|8:2|P6|PGY|搜指|中位|赞转粉|藏赞比|二阶|买方|直转|直筛|象限|死胡同|防撞|重合度|微皮肤|底盘|SOP|三明治顶梁柱|消箭头)"
        )
        agent = self._activate_member("plain_check_01", "普通新人小李", "agent", org="深圳")
        cat = agent.get("/api/v1/desk/persona-onboarding/catalog").json()

        for qt in cat["question_tree"]:
            self.assertIsNone(jargon_re.search(qt.get("title", "")), qt)
            self.assertIsNone(jargon_re.search(qt.get("subtitle", "")), qt)
            for grp in qt.get("groups") or []:
                for fld in ("badge", "label", "desc"):
                    self.assertIsNone(jargon_re.search(grp.get(fld, "")), grp)

        for mt in cat["mother_tracks"]:
            for fld in ("short_label", "label", "evidence_summary"):
                self.assertIsNone(jargon_re.search(mt.get(fld, "")), mt)

        for dr in cat.get("doors") or []:
            for fld in ("label", "badge", "exposed_keywords"):
                blob = json.dumps(dr.get(fld), ensure_ascii=False)
                self.assertIsNone(jargon_re.search(blob), f"door.{fld}: {blob}")

        for sc in cat["sample_cards"]:
            for fld in ("style_tag", "one_liner", "voice_tag", "positioning", "bio_lines", "hotspot_demos", "benchmark_refs"):
                blob = json.dumps(sc.get(fld), ensure_ascii=False)
                self.assertIsNone(jargon_re.search(blob), f"{sc['id']}.{fld}: {blob}")

        # Scan frontend persona-onboarding.js user-facing literals as well
        fe_js_path = Path(__file__).resolve().parents[1] / "easel" / "trends" / "cloud_static" / "persona-onboarding.js"
        fe_js = fe_js_path.read_text(encoding="utf-8")
        self.assertIsNone(jargon_re.search(fe_js), "Forbidden internal jargon leaked into persona-onboarding.js")

        # Verify custom_experience weaves into card_fission assembly cleanly without jargon
        asm_custom = agent.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "card_fission",
                "sample_card_id": "bh08_f_diabetes_full_meal",
                "gender": "female",
                "voice_skeleton_id": "温和定心派",
                "city_anchor": "广州",
                "nickname_seed": "陈姐",
                "custom_experience": "陪老爸吃饱控糖5年",
                "confirmed_real_experience": True,
            },
        ).json()
        self.assertEqual(len(asm_custom["candidates"]), 3)
        self.assertIn("陪老爸吃饱控糖5年", asm_custom["candidates"][0]["positioning"])

        asm = agent.post(
            "/api/v1/desk/persona-onboarding/assemble",
            json={
                "mode": "questionnaire",
                "gender": "female",
                "life_stage_id": "sandwich_pillar_32_46",
                "mother_track_id": "2A_tax_pension",
                "career_lens_id": "finance_acc",
                "voice_skeleton_id": "劝退算账派",
                "city_anchor": "深圳",
                "nickname_seed": "小李",
            },
        ).json()
        for cand in asm["candidates"]:
            for fld in ("recommend_badge", "bio_suggestion", "positioning", "cover_layout_label"):
                self.assertIsNone(jargon_re.search(str(cand.get(fld, ""))), f"{fld}: {cand.get(fld)}")

    def test_llm_human_polish_rewrites_candidates_and_enforces_compliance_gate(self):
        """When ZHIPU_API_KEY is active, GLM polishes candidates using real blogger exemplars while enforcing hard gates."""
        agent = self._activate_member("sh_liangyu", "梁煜", "agent", org="上海")
        mocked_llm_output = {
            "items": [
                {
                    "index": 0,
                    "nickname_suggestions": ["梁煜看配料", "上海梁煜扒成分", "梁煜家的选品本", "较真买手梁煜"],
                    "bio_suggestion": (
                        "🛒 坐标上海，上有退休爸妈下有娃，逛超市必翻背面看配料表\n"
                        "🔍 扒透儿童零食、无糖饮料和白领外卖里的隐形糖油盐\n"
                        "🥗 不吃没味道的水煮菜，只挑全家老小都能放心吃的好东西\n"
                        "❤️ 顺手记一家人年度体检与健康小备忘，实用红黑榜置顶"
                    ),
                    "positioning": "生活在上海、上有老下有小的顾家买手梁煜，平时给爸妈和孩子买吃喝必翻背面看配料表，擅长用大白话帮大家挑出超市和外卖里的伪健康食品。",
                    "hotspot_demos": [
                        {
                            "hotspot": "超市无糖饮料与儿童酸奶抽检热议",
                            "demo_title": "给娃和爸妈买酸奶别看正面大字！翻过来盯紧配料表这2行",
                            "angle_note": "实拍超市货架背面配料表对比生牛乳与风味发酵乳糖分，顺带提醒全家控糖复查小常识",
                        },
                        {
                            "hotspot": "白领午餐把猪肉水饺和麻酱拌面当轻食",
                            "demo_title": "以前中午总点盘水饺当减肥餐，算完油脂热量直接沉默了",
                            "angle_note": "直观对比外卖午餐油脂热量，给出便利店好坚持的清爽替换搭法",
                        },
                    ],
                },
                {
                    # Simulate candidate #1 accidentally outputting a hard-sell forbidden phrase -> must be rejected & keep safe fallback!
                    "index": 1,
                    "nickname_suggestions": ["违规保险代理人"],
                    "bio_suggestion": "我是资深保险代理人，欢迎加我微定制全家保单\n第二行\n第三行\n第四行",
                    "positioning": "我是资深保险代理人欢迎私信我投保买我这款包赔稳赚",
                    "hotspot_demos": [],
                },
            ]
        }
        with (
            patch.dict(os.environ, {"ZHIPU_API_KEY": "test-live-key"}),
            patch("easel.trends.persona_onboarding.call_llm_json", return_value=(mocked_llm_output, "glm-5.3-flash")) as mock_llm,
        ):
            resp = agent.post(
                "/api/v1/desk/persona-onboarding/assemble",
                json={
                    "mode": "questionnaire",
                    "gender": "female",
                    "life_stage_id": "sandwich_pillar_32_46",
                    "quadrant_id": "Q4_大健康宽口8:2软桥接",
                    "mother_track_id": "4A_ingredient_worker_bridge",
                    "career_lens_id": "ingredient_nerd",
                    "voice_skeleton_id": "较真辟谣派",
                    "city_anchor": "上海",
                    "nickname_seed": "梁煜",
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertTrue(mock_llm.called)
            cands = resp.json()["candidates"]
            # Candidate 0 uses polished vivid human prose
            self.assertEqual(cands[0]["nickname_suggestions"][0], "梁煜看配料")
            self.assertIn("逛超市必翻背面看配料表", cands[0]["bio_suggestion"])
            self.assertNotIn("交了多年社保", cands[0]["bio_suggestion"])
            # Candidate 1 rejected unsafe LLM hard-ad phrase and kept clean compliant fallback
            self.assertNotIn("保险代理人", cands[1]["bio_suggestion"])
            self.assertNotIn("加我微", cands[1]["bio_suggestion"])


if __name__ == "__main__":
    unittest.main()
