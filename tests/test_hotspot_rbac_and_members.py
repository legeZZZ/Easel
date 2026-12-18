import tempfile
import time
import unittest
from pathlib import Path
from secrets import token_hex

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive, hour_id, iso
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk


class ThreeTierRbacAndMemberProvisionTests(unittest.TestCase):
    def test_normal_agent_strict_module_lockdown_and_own_account_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "rbac_agent.sqlite3"
            archive = HotspotArchive(db_path)
            now = time.time()
            bucket = hour_id(now)
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博", "热搜", "https://example.com/", "fresh", "snapshot", now, now, None, 1),
                )
                db.execute(
                    "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "k1", 1, 1, "儿童门诊医保报销指南", "https://example.com/1", "少儿医保报销热点"),
                )

            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="owner_super")
            desk = EditorialDesk(archive, team_owner_username=settings.team_owner_username)
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"

            root_inv = desk.invite("owner_super", "乐志亮", "admin", org="总部")
            with (
                TestClient(app, base_url="https://testserver") as super_client,
                TestClient(app, base_url="https://testserver") as colleague_admin,
                TestClient(app, base_url="https://testserver") as agent_client,
            ):
                super_client.post(f"{base}/activate", json={"code": root_inv["code"], "password": "SuperPass88!"}).raise_for_status()

                # Create an HQ Admin colleague + an HQ Normal Agent with 8-char initial password
                adm_created = super_client.post(f"{base}/members", json={
                    "username": "hq_colleague",
                    "display_name": "总部同事",
                    "role": "admin",
                    "org": "总部",
                }).raise_for_status().json()
                colleague_admin.post(f"{base}/login", json={
                    "username": "hq_colleague",
                    "password": adm_created["initial_password"],
                }).raise_for_status()
                colleague_admin.post(f"{base}/password", json={
                    "new_password": "Admin88!",
                    "confirmation": "Admin88!",
                }).raise_for_status()

                colleague_xhs = colleague_admin.post(f"{base}/publishing-accounts", json={
                    "name": "同事小红书号",
                    "platform": "xiaohongshu",
                    "platform_account": "colleague_xhs_01",
                    "positioning": "家庭重疾险配置科普",
                }).raise_for_status().json()
                colleague_dy = colleague_admin.post(f"{base}/publishing-accounts", json={
                    "name": "同事抖音号",
                    "platform": "douyin",
                    "platform_account": "colleague_dy_01",
                    "positioning": "父母养老防癌险科普",
                }).raise_for_status().json()

                # Reject all-whitespace initial password
                self.assertEqual(super_client.post(f"{base}/members", json={
                    "username": "bad_pw_user",
                    "display_name": "弱密码",
                    "role": "agent",
                    "initial_password": "        ",
                }).status_code, 422)

                ag_created = super_client.post(f"{base}/members", json={
                    "username": "agent01",
                    "display_name": "代理人小王",
                    "role": "agent",
                    "org": "总部",
                    "initial_password": "Init888!",
                }).raise_for_status().json()
                self.assertEqual(ag_created["role"], "agent")
                self.assertTrue(ag_created["must_change_password"])

                # First login with 8-char initial password -> must_change_password=True
                login_res = agent_client.post(f"{base}/login", json={
                    "username": "agent01",
                    "password": "Init888!",
                }).raise_for_status().json()
                self.assertTrue(login_res["must_change_password"])
                # Before changing password, /api/v1/hotspots returns 401
                self.assertEqual(agent_client.get("/api/v1/hotspots").status_code, 401)

                # Reject whitespace-only new password, accept 8-char personal password
                self.assertEqual(agent_client.post(f"{base}/password", json={
                    "new_password": "        ",
                    "confirmation": "        ",
                }).status_code, 422)
                pw_res = agent_client.post(f"{base}/password", json={
                    "new_password": "MyPass8!",
                    "confirmation": "MyPass8!",
                }).raise_for_status().json()
                self.assertFalse(pw_res["must_change_password"])
                self.assertEqual(pw_res["role"], "agent")
                self.assertFalse(pw_res["can_manage_members"])

                # 1. Allowed functional area #1: 我的账号 (ONLY own accounts; HQ agent CANNOT spoof org='上海'!)
                own_xhs = agent_client.post(f"{base}/publishing-accounts", json={
                    "name": "小王少儿险科普",
                    "platform": "xiaohongshu",
                    "platform_account": "wang_xhs_01",
                    "positioning": "专注0-12岁儿童医疗险与门急诊险挑选对比，帮新手爸妈少花冤枉钱",
                    "org": "上海",  # Attempted org spoofing by HQ normal agent!
                }).raise_for_status().json()
                self.assertEqual(own_xhs["org"], "总部")

                edited_own = agent_client.put(f"{base}/publishing-accounts/{own_xhs['id']}", json={
                    "name": "小王少儿险科普",
                    "platform": "xiaohongshu",
                    "platform_account": "wang_xhs_01",
                    "positioning": "专注0-12岁儿童医疗险与门急诊险挑选对比，帮新手爸妈少花冤枉钱",
                    "org": "广东",  # Attempted org spoofing on PUT!
                    "active": True,
                    "revision": own_xhs["revision"],
                }).raise_for_status().json()
                self.assertEqual(edited_own["org"], "总部")

                mine_list = agent_client.get(f"{base}/publishing-accounts").raise_for_status().json()["items"]
                self.assertEqual([a["id"] for a in mine_list], [own_xhs["id"]])
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{own_xhs['id']}").status_code, 200)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{own_xhs['id']}/notes").status_code, 200)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{own_xhs['id']}/sync-trend").status_code, 200)

                # Agent CANNOT see team accounts or any colleague's account details / works
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts?scope=team").status_code, 403)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{colleague_xhs['id']}").status_code, 404)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{colleague_xhs['id']}/notes").status_code, 404)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{colleague_xhs['id']}/sync-trend").status_code, 404)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{colleague_dy['id']}").status_code, 404)
                self.assertEqual(agent_client.get(f"{base}/publishing-accounts/{colleague_dy['id']}/douyin-works").status_code, 404)

                # 2. Allowed functional area #2: 图文创作 (ONLY scope=mine; scope=org returns 403)
                boot = agent_client.get(f"{base}/agent-studio/bootstrap").raise_for_status().json()
                self.assertEqual([a["id"] for a in boot["my_accounts"]], [own_xhs["id"]])
                self.assertEqual(agent_client.get(f"{base}/agent-studio/bootstrap?scope=org").status_code, 403)
                self.assertEqual(
                    agent_client.get(f"{base}/agent-studio/ideas?account_id={own_xhs['id']}").status_code,
                    200,
                )
                self.assertEqual(
                    agent_client.get(f"{base}/agent-studio/hotspots?account_id={own_xhs['id']}").status_code,
                    200,
                )
                self.assertEqual(
                    agent_client.get(f"{base}/agent-studio/ideas?account_id={colleague_xhs['id']}").status_code,
                    403,
                )
                self.assertEqual(
                    agent_client.get(f"{base}/agent-studio/hotspots?account_id={colleague_xhs['id']}").status_code,
                    403,
                )

                # 3. ALL other workbench modules & root hotspot APIs MUST return 403 for Normal Agent!
                forbidden_gets = [
                    "/api/v1/hotspots",
                    "/api/v1/storage",
                    "/api/v1/inferences",
                    "/api/v1/selections",
                    f"/api/v1/spotlight/{bucket}",
                    "/api/v1/topics/1/trajectory",
                    f"{base}/matrix-dashboard",
                    f"{base}/matrix-dashboard/export",
                    f"{base}/accounts-overview",
                    f"{base}/dispatch",
                    f"{base}/sparks",
                    f"{base}/curated-topics",
                    f"{base}/official-topics",
                    f"{base}/platform-insights",
                    f"{base}/lingxi-report/topics",
                    f"{base}/team",
                    f"{base}/choices",
                    f"{base}/marks",
                    f"{base}/notes",
                    f"{base}/cases?track=health",
                    f"{base}/topics/1/options?snapshot_id={bucket}&track=health",
                    f"{base}/claims?topic_id=1&track=health",
                    f"{base}/matrix/catalog?track=health",
                    f"{base}/matrix/assignments?track=health",
                    f"{base}/login-report",
                    f"{base}/activity",
                ]
                for path in forbidden_gets:
                    resp = agent_client.get(path)
                    self.assertEqual(resp.status_code, 403, f"Expected 403 for normal agent on GET {path}, got {resp.status_code}")

                # Machine Bearer ReadToken still works even if an agent cookie happens to be attached
                machine_hdr = {"Authorization": f"Bearer {settings.read_token}"}
                self.assertEqual(agent_client.get("/api/v1/hotspots", headers=machine_hdr).status_code, 200)
                self.assertEqual(agent_client.get(f"{base}/matrix/reference?track=health", headers=machine_hdr).status_code, 200)

    def test_provincial_admin_org_isolation_across_sparks_dispatch_matrix_and_cases(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "rbac_branch.sqlite3"
            archive = HotspotArchive(db_path)
            now = time.time()
            bucket = hour_id(now)
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                db.execute(
                    "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "微博", "热搜", "https://example.com/", "fresh", "snapshot", now, now, None, 1),
                )
                db.execute(
                    "INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                    (bucket, "weibo", "k1", 101, 1, "医院急诊提醒流感防护", "https://example.com/101", "多地呼吸门诊排长队"),
                )
            archive.save_inference({
                "run_id": "branch-run-1",
                "model": "grok",
                "snapshot_ids": [bucket],
                "results": [{
                    "topic_id": 101,
                    "direction": "healthy_living",
                    "relevance": 0.9,
                    "reason": "冬季防护热点",
                    "angle": "居家防护3步清单",
                    "evidence": [{"snapshot_id": bucket, "platform": "weibo", "rank": 1}],
                }],
            })

            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="super_hq")
            desk = EditorialDesk(archive, team_owner_username=settings.team_owner_username)
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"
            root_inv = desk.invite("super_hq", "超级总控", "admin", org="总部")

            with (
                TestClient(app, base_url="https://testserver") as super_hq,
                TestClient(app, base_url="https://testserver") as hq_admin,
                TestClient(app, base_url="https://testserver") as gd_admin,
                TestClient(app, base_url="https://testserver") as sh_admin,
            ):
                super_hq.post(f"{base}/activate", json={"code": root_inv["code"], "password": "SuperPass88!"}).raise_for_status()

                batch_res = super_hq.post(f"{base}/members/batch", json={
                    "items": [
                        {"username": "hq_adm", "display_name": "总部管理员", "role": "admin", "org": "总部", "initial_password": "InitPass88!"},
                        {"username": "gd_adm", "display_name": "广东管理员", "role": "admin", "org": "广东", "initial_password": "InitPass88!"},
                        {"username": "gd_ag", "display_name": "广东代理人", "role": "agent", "org": "广东", "initial_password": "InitPass88!"},
                        {"username": "sh_adm", "display_name": "上海管理员", "role": "admin", "org": "上海", "initial_password": "InitPass88!"},
                    ],
                }).raise_for_status().json()
                self.assertEqual(batch_res["count"], 4)

                with TestClient(app, base_url="https://testserver") as gd_agent:
                    for cli, uname in ((hq_admin, "hq_adm"), (gd_admin, "gd_adm"), (gd_agent, "gd_ag"), (sh_admin, "sh_adm")):
                        cli.post(f"{base}/login", json={"username": uname, "password": "InitPass88!"}).raise_for_status()
                        cli.post(f"{base}/password", json={"new_password": "NewPass88!", "confirmation": "NewPass88!"}).raise_for_status()

                    gd_agent_acc = gd_agent.post(f"{base}/publishing-accounts", json={
                        "name": "广东代理人少儿险号",
                        "platform": "xiaohongshu",
                        "platform_account": "gd_agent_xhs_01",
                        "positioning": "日常居家健康习惯与防病科普",
                    }).raise_for_status().json()

                # Regular HQ admin is NOT super admin -> 403 on member management
                self.assertFalse(hq_admin.get(f"{base}/me").json()["can_manage_members"])
                self.assertEqual(hq_admin.post(f"{base}/members", json={"display_name": "越权开号"}).status_code, 403)
                self.assertEqual(gd_admin.get(f"{base}/login-report").status_code, 403)

                gd_acc = gd_admin.post(f"{base}/publishing-accounts", json={
                    "name": "广东健康号",
                    "platform": "xiaohongshu",
                    "platform_account": "gd_xhs_01",
                    "positioning": "岭南汤水食养与日常健康",
                }).raise_for_status().json()
                sh_acc = sh_admin.post(f"{base}/publishing-accounts", json={
                    "name": "上海健康号",
                    "platform": "xiaohongshu",
                    "platform_account": "sh_xhs_01",
                    "positioning": "职场白领健康饮食科普",
                }).raise_for_status().json()

                # 1. Spark Studio Cross-Org Isolation ([Blocker-1.1])
                sh_spark = sh_admin.post(f"{base}/sparks", json={
                    "kind": "idea",
                    "title": "上海专属选题点子",
                    "platform": "小红书",
                    "content_type": "图文",
                    "description": "上海机构内部共创点子",
                }).raise_for_status().json()
                gd_spark = gd_admin.post(f"{base}/sparks", json={
                    "kind": "idea",
                    "title": "广东专属选题点子",
                    "platform": "小红书",
                    "content_type": "图文",
                    "description": "广东机构内部共创点子",
                }).raise_for_status().json()

                gd_visible_sparks = gd_admin.get(f"{base}/sparks").raise_for_status().json()["items"]
                self.assertEqual([s["id"] for s in gd_visible_sparks], [gd_spark["id"]])
                self.assertEqual(gd_admin.post(f"{base}/sparks/{sh_spark['id']}/vote").status_code, 404)
                self.assertEqual(gd_admin.post(f"{base}/sparks/{sh_spark['id']}/comments", json={"body": "跨省评论"}).status_code, 404)
                self.assertEqual(gd_admin.post(f"{base}/sparks/{sh_spark['id']}/handoff", json={
                    "publishing_account_id": gd_acc["id"],
                    "content_type": "image_text",
                    "kind": "monologue",
                }).status_code, 404)
                # HQ admin sees both provinces' sparks
                self.assertEqual(len(hq_admin.get(f"{base}/sparks").raise_for_status().json()["items"]), 2)

                # 2. Hotspot Dispatch Global Pool Protection & Branch Admin Account Write Permission ([Blocker-1.2], [High-1])
                gd_disp = gd_admin.get(f"{base}/dispatch?day=today").raise_for_status().json()
                self.assertFalse(gd_disp["can_manage_pool"])
                self.assertEqual({a["id"] for a in gd_disp["accounts"]}, {gd_acc["id"], gd_agent_acc["id"]})
                # Provincial admin MUST retain can_write=True on accounts owned by agents in their own province!
                gd_agent_disp_row = next(a for a in gd_disp["accounts"] if a["id"] == gd_agent_acc["id"])
                self.assertTrue(gd_agent_disp_row["can_write"])
                self.assertEqual(gd_admin.put(f"{base}/dispatch/topics/101/pool", json={"pool": "dismissed"}).status_code, 403)
                self.assertEqual(gd_admin.post(f"{base}/dispatch/refresh", json={"day": "today", "use_grok": False}).status_code, 403)
                self.assertTrue(hq_admin.get(f"{base}/dispatch?day=today").raise_for_status().json()["can_manage_pool"])

                # 3. 3D Matrix Global Catalog & Assignments Isolation ([Blocker-1.3])
                cat = gd_admin.get(f"{base}/matrix/catalog?track=health").raise_for_status().json()
                self.assertEqual(
                    gd_admin.put(f"{base}/matrix/catalog?track=health", json={"revision": cat["revision"], "catalog": cat["catalog"]}).status_code,
                    403,
                )
                sh_admin.post(f"{base}/matrix/assignments/branch-run-1/1", json={"profile_id": "family", "pillar_id": "sleep"}).raise_for_status()
                self.assertEqual(gd_admin.get(f"{base}/matrix/assignments?track=health").raise_for_status().json()["items"], [])
                self.assertEqual(len(hq_admin.get(f"{base}/matrix/assignments?track=health").raise_for_status().json()["items"]), 1)

                # 4. AI Cases Cross-Org Isolation ([Blocker-1.4])
                sh_choice = sh_admin.put(f"{base}/choices", json={
                    "option_id": "grok:branch-run-1:1",
                    "run_id": "branch-run-1",
                    "result_index": 1,
                }).raise_for_status().json()
                sh_draft = sh_admin.post(f"{base}/choices/{sh_choice['id']}/drafts", json={"kind": "monologue"}).raise_for_status().json()
                sh_pub = sh_admin.post(f"{base}/drafts/{sh_draft['id']}/publications", json={
                    "platform": "小红书",
                    "channel": sh_acc["name"],
                    "url": "https://example.com/sh-case-1",
                    "published_at": iso(now),
                    "promotion": "organic",
                }).raise_for_status().json()
                sh_admin.put(f"{base}/publications/{sh_pub['id']}/case", json={"lesson": "上海内部高转化复盘总结经验十个字以上"}).raise_for_status()

                self.assertEqual(gd_admin.get(f"{base}/cases?track=health").raise_for_status().json()["items"], [])
                self.assertEqual(len(sh_admin.get(f"{base}/cases?track=health").raise_for_status().json()["items"]), 1)
                self.assertEqual(len(hq_admin.get(f"{base}/cases?track=health").raise_for_status().json()["items"]), 1)

                # Dispatch one-click draft by Guangdong admin for Guangdong agent's account must NOT inject Shanghai's AI case! ([High-2])
                gd_pick = gd_agent_disp_row["picks"][0]
                gd_disp_draft = gd_admin.post(f"{base}/dispatch/items/{gd_pick['id']}/draft", json={
                    "content_type": "image_text",
                    "kind": "monologue",
                }).raise_for_status().json()
                gd_choices = gd_admin.get(f"{base}/choices?track=health").raise_for_status().json()["items"]
                gd_created_choice = next(c for c in gd_choices if c["id"] == gd_disp_draft["choice_id"])
                self.assertEqual(gd_created_choice["drafts"][0]["case_ids"], [])
                self.assertNotIn("上海内部高转化复盘总结经验", gd_created_choice["drafts"][0]["body"])

                # Spark custom tags are also org-scoped ([Low-2])
                sh_admin.post(f"{base}/sparks/tags", json={"category": "hooks", "tag": "上海内测专属钩子"}).raise_for_status()
                self.assertNotIn("上海内测专属钩子", gd_admin.get(f"{base}/sparks").json()["tag_options"]["hooks"])
                self.assertIn("上海内测专属钩子", hq_admin.get(f"{base}/sparks").json()["tag_options"]["hooks"])

    def test_super_admin_multi_owner_batch_rollback_reset_lockout_org_cascade_and_disable_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "rbac_super.sqlite3"
            archive = HotspotArchive(db_path)
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="ag-lezhiliang")
            desk = EditorialDesk(archive, team_owner_username=settings.team_owner_username)
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"

            root_inv = desk.invite("ag-lezhiliang", "乐志亮", "agent", org="总部")
            with (
                TestClient(app, base_url="https://testserver") as le_super,
                TestClient(app, base_url="https://testserver") as chen_super,
                TestClient(app, base_url="https://testserver") as agent_client,
                TestClient(app, base_url="https://testserver") as probe_client,
            ):
                # Even though invited with 'agent', team_owner_username normalizes to admin + is_super_admin=True ([Blocker-3.1])
                le_me = le_super.post(f"{base}/activate", json={"code": root_inv["code"], "password": "SuperPass88!"}).raise_for_status().json()
                self.assertEqual(le_me["role"], "admin")
                self.assertTrue(le_me["is_super_admin"])
                self.assertTrue(le_me["can_manage_members"])

                # Provision 陈梁煜 and promote to second Super Admin
                chen_created = le_super.post(f"{base}/members", json={
                    "username": "ag-chenliangyu",
                    "display_name": "陈梁煜",
                    "role": "admin",
                    "org": "总部",
                }).raise_for_status().json()
                promoted = le_super.patch(f"{base}/members/{chen_created['id']}", json={
                    "is_super_admin": True,
                }).raise_for_status().json()
                self.assertTrue(promoted["is_super_admin"])
                self.assertEqual(promoted["role"], "admin")

                chen_super.post(f"{base}/login", json={
                    "username": "ag-chenliangyu",
                    "password": chen_created["initial_password"],
                }).raise_for_status()
                chen_me = chen_super.post(f"{base}/password", json={
                    "new_password": "ChenSuper88!",
                    "confirmation": "ChenSuper88!",
                }).raise_for_status().json()
                self.assertTrue(chen_me["is_super_admin"])
                self.assertTrue(chen_me["can_manage_members"])

                # Guard checks ([High-5]): Chen cannot disable/demote himself, and cannot disable/demote env-bound Le
                self.assertEqual(chen_super.patch(f"{base}/members/{chen_me['id']}", json={"disabled": True}).status_code, 400)
                self.assertEqual(chen_super.patch(f"{base}/members/{chen_me['id']}", json={"is_super_admin": False}).status_code, 400)
                self.assertEqual(chen_super.post(f"{base}/members/{chen_me['id']}/reset-password", json={}).status_code, 400)
                self.assertEqual(chen_super.patch(f"{base}/members/{le_me['id']}", json={"disabled": True}).status_code, 409)
                self.assertEqual(chen_super.patch(f"{base}/members/{le_me['id']}", json={"is_super_admin": False}).status_code, 409)

                # Atomic batch rollback on conflict + invite_hash overwrite invalidation ([High-2], [High-4])
                pending_inv = chen_super.post(f"{base}/invitations", json={
                    "username": "pending_agent",
                    "display_name": "待激活号",
                    "role": "agent",
                    "org": "广东",
                }).raise_for_status().json()

                # Conflict with already activated 'ag-chenliangyu' must roll back the entire batch!
                self.assertEqual(chen_super.post(f"{base}/members/batch", json={
                    "items": [
                        {"username": "brand_new_01", "display_name": "新成员1", "role": "agent"},
                        {"username": "ag-chenliangyu", "display_name": "冲突号", "role": "agent"},
                    ],
                }).status_code, 409)
                report_usernames = {r["username"] for r in chen_super.get(f"{base}/login-report").json()["items"]}
                self.assertNotIn("brand_new_01", report_usernames)

                # Converting 'pending_agent' into initialized account invalidates old invite code!
                upgraded_agent = chen_super.post(f"{base}/members", json={
                    "username": "pending_agent",
                    "display_name": "正式代理人张三",
                    "role": "agent",
                    "org": "总部",
                }).raise_for_status().json()
                self.assertEqual(
                    probe_client.post(f"{base}/activate", json={"code": pending_inv["code"], "password": "Bypass88!"}).status_code,
                    400,
                )

                # Agent logs in, sets password, registers publishing account in '总部'
                agent_client.post(f"{base}/login", json={
                    "username": "pending_agent",
                    "password": upgraded_agent["initial_password"],
                }).raise_for_status()
                agent_client.post(f"{base}/password", json={
                    "new_password": "AgentPass88!",
                    "confirmation": "AgentPass88!",
                }).raise_for_status()
                pub_acc = agent_client.post(f"{base}/publishing-accounts", json={
                    "name": "张三少儿医疗险",
                    "platform": "xiaohongshu",
                    "platform_account": "zhangsan_xhs",
                    "positioning": "少儿医疗险挑选避坑",
                }).raise_for_status().json()
                self.assertEqual(pub_acc["org"], "总部")

                # Chen moves Zhangsan's org from '总部' -> '广东': session revoked immediately & publishing account org cascaded! ([High-3])
                chen_super.patch(f"{base}/members/{upgraded_agent['id']}", json={"org": "广东"}).raise_for_status()
                self.assertEqual(agent_client.get(f"{base}/me").status_code, 401)

                agent_client.post(f"{base}/login", json={"username": "pending_agent", "password": "AgentPass88!"}).raise_for_status()
                after_move_accs = agent_client.get(f"{base}/publishing-accounts").raise_for_status().json()["items"]
                self.assertEqual(len(after_move_accs), 1)
                self.assertEqual(after_move_accs[0]["org"], "广东")
                boot_accs = agent_client.get(f"{base}/agent-studio/bootstrap").raise_for_status().json()["my_accounts"]
                self.assertEqual(len(boot_accs), 1)

                # Simulate 10 failed login attempts locking out 'pending_agent' (429), then reset password clears lockout! ([Medium-2])
                for _ in range(10):
                    probe_client.post(f"{base}/login", json={"username": "pending_agent", "password": "WrongPassword!"})
                self.assertEqual(
                    probe_client.post(f"{base}/login", json={"username": "pending_agent", "password": "AgentPass88!"}).status_code,
                    429,
                )

                reset_res = chen_super.post(f"{base}/members/{upgraded_agent['id']}/reset-password", json={}).raise_for_status().json()
                # Previous active session is immediately revoked
                self.assertEqual(agent_client.get(f"{base}/me").status_code, 401)
                # Immediate login with new reset password succeeds (429 user lockout cleared!) with must_change_password=True
                relogin = agent_client.post(f"{base}/login", json={
                    "username": "pending_agent",
                    "password": reset_res["initial_password"],
                }).raise_for_status().json()
                self.assertTrue(relogin["must_change_password"])
                agent_client.post(f"{base}/password", json={
                    "new_password": "ResetNew88!",
                    "confirmation": "ResetNew88!",
                }).raise_for_status()

                # Disable account: kicks active session immediately; wrong password -> 401 (no enumeration), right password -> 403
                chen_super.patch(f"{base}/members/{upgraded_agent['id']}", json={"disabled": True}).raise_for_status()
                self.assertEqual(agent_client.get(f"{base}/me").status_code, 401)
                self.assertEqual(
                    probe_client.post(f"{base}/login", json={"username": "pending_agent", "password": "WrongPassword!"}).status_code,
                    401,
                )
                self.assertEqual(
                    probe_client.post(f"{base}/login", json={"username": "pending_agent", "password": "ResetNew88!"}).status_code,
                    403,
                )

                # Disabling a pending invite account via PATCH permanently wipes invite_hash -> 400 even if re-enabled later ([High-2])
                inv2 = chen_super.post(f"{base}/invitations", json={
                    "username": "inv_disabled",
                    "display_name": "撤回邀请",
                    "role": "agent",
                }).raise_for_status().json()
                inv2_row = next(r for r in chen_super.get(f"{base}/login-report").json()["items"] if r["username"] == "inv_disabled")
                chen_super.patch(f"{base}/members/{inv2_row['id']}", json={"disabled": True}).raise_for_status()
                self.assertEqual(
                    probe_client.post(f"{base}/activate", json={"code": inv2["code"], "password": "ValidPass88!"}).status_code,
                    400,
                )
                chen_super.patch(f"{base}/members/{inv2_row['id']}", json={"disabled": False}).raise_for_status()
                self.assertEqual(
                    probe_client.post(f"{base}/activate", json={"code": inv2["code"], "password": "ValidPass88!"}).status_code,
                    400,
                )


if __name__ == "__main__":
    unittest.main()
