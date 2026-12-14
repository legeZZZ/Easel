import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive, hour_id, iso
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk, password_hash


class EditorialDeskTests(unittest.TestCase):
    def test_member_management_is_owner_only_and_report_counts_unique_login_days(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            desk = EditorialDesk(HotspotArchive(path))
            settings = CloudSettings(path, token_hex(), token_hex(), team_owner_username="owner")
            root = desk.invite("admin", "乐志亮", "admin")
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"
            password = "Member report fixture 42!"
            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as owner,
                  TestClient(app, base_url="https://testserver") as member):
                admin.post(base + "/activate", json={"code": root["code"], "password": password}).raise_for_status()
                account = admin.get(base + "/me").raise_for_status().json()
                self.assertFalse(account["can_manage_members"])
                owner_invite = desk.invite("owner", "乐志亮", "agent", account)
                owner.post(base + "/activate", json={"code": owner_invite["code"], "password": password}).raise_for_status()
                self.assertTrue(owner.get(base + "/me").json()["can_manage_members"])
                self.assertEqual(admin.get(base + "/activity").status_code, 403)
                self.assertEqual(admin.get(base + "/login-report").status_code, 403)
                invite_input = {"username": "member", "display_name": "成员"}
                self.assertEqual(admin.post(base + "/invitations", json=invite_input).status_code, 403)
                invitation = owner.post(base + "/invitations", json=invite_input).raise_for_status().json()
                owner.post(base + "/invitations", json={"username": "pending", "display_name": "未使用"}).raise_for_status()
                member.post(base + "/activate", json={"code": invitation["code"], "password": password}).raise_for_status()
                self.assertEqual(member.get(base + "/login-report").status_code, 403)
                self.assertEqual(owner.get(base + "/login-report?days=5").status_code, 422)

                today = datetime.now(timezone(timedelta(hours=8))).replace(hour=0, minute=0, second=0, microsecond=0)
                owner_id = owner.get(base + "/me").json()["id"]
                member_id = member.get(base + "/me").json()["id"]
                with desk.write() as db:
                    db.execute("DELETE FROM desk_activity WHERE action IN ('login','activate')")
                    db.executemany("INSERT INTO desk_activity(account_id,action,occurred_at) VALUES (?,?,?)",
                                   [(owner_id, "login", (today - timedelta(days=day)).timestamp())
                                    for day in (1, 2, 3, 4, 8)] + [
                                        (owner_id, "login", (today - timedelta(days=1, hours=-1)).timestamp()),
                                        (member_id, "activate", (today - timedelta(days=1)).timestamp()),
                                        (member_id, "logout", (today - timedelta(days=2)).timestamp()),
                                    ])
                report = owner.get(base + "/login-report?days=7").raise_for_status().json()
                self.assertEqual(report["observed_days"], 7)
                rows = {item["username"]: item for item in report["items"]}
                self.assertEqual((rows["owner"]["active_days"], rows["owner"]["login_count"], rows["owner"]["frequency"]), (4, 5, "high"))
                self.assertEqual((rows["member"]["login_count"], rows["member"]["frequency"]), (1, "low"))
                self.assertEqual((rows["pending"]["status"], rows["pending"]["frequency"]), ("pending", "none"))
                self.assertEqual(owner.get(base + "/login-report?days=30").json()["observed_days"], 9)

    def test_claim_binds_owned_active_account_and_preserves_publication_attribution(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = HotspotArchive(path)
            now = time.time()
            bucket = hour_id(now)
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                db.execute("INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (bucket, "weibo", "微博", "测试来源", "https://example.com/", "fresh", "snapshot",
                            now, now, None, 1))
                db.execute("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                           (bucket, "weibo", "x", 1, 1, "热点测试", "https://example.com/topic", ""))
            settings = CloudSettings(path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            endpoint = "/api/v1/desk"
            desk = EditorialDesk(archive)
            root = desk.invite("admin", "管理员", "admin")
            password = "Claim fixture password 42!"
            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as agent):
                admin.post(f"{endpoint}/activate", json={"code": root["code"], "password": password}).raise_for_status()
                invitation = admin.post(f"{endpoint}/invitations", json={
                    "username": "creator", "display_name": "创作者", "role": "admin",
                }).raise_for_status().json()
                agent.post(f"{endpoint}/activate", json={
                    "code": invitation["code"], "password": password,
                }).raise_for_status()
                account_path = f"{endpoint}/publishing-accounts"
                entry = {"name": "登记账号", "platform": "xiaohongshu", "positioning": "健康内容"}
                foreign = admin.post(account_path, json={**entry, "platform_account": "someone-else"}).json()["id"]
                own = agent.post(account_path, json={**entry, "platform_account": "owner"}).json()["id"]
                inactive = agent.post(account_path, json={
                    **entry, "platform_account": "inactive", "active": False,
                }).json()["id"]
                option = agent.get(f"{endpoint}/topics/1/options", params={
                    "snapshot_id": bucket, "track": "health", "include_grok": "false",
                }).raise_for_status().json()["options"][0]
                source = {"topic_id": 1, "snapshot_id": bucket, "track": "health", "option_id": option["option_id"]}
                path_claim = f"{endpoint}/claims"
                data = {**source, "publishing_account_id": own, "content_type": "image_text"}
                for account_id in (foreign, inactive):
                    self.assertEqual(agent.put(path_claim, json={**data, "publishing_account_id": account_id}).status_code, 403)
                self.assertEqual(agent.put(path_claim, json={**data, "content_type": "other"}).status_code, 422)
                self.assertEqual(agent.get(f"{endpoint}/choices").json()["items"], [])
                claim = agent.put(path_claim, json=data).raise_for_status().json()
                self.assertEqual(agent.put(path_claim, json=data).raise_for_status().json(), claim)
                filters = {"topic_id": 1, "track": "health"}
                self.assertEqual(admin.get(path_claim, params=filters).json()["items"], [])
                self.assertEqual(agent.get(path_claim, params=filters).json()["items"][0]["content_type"], "image_text")
                choice_id = claim["choice_id"]
                draft = agent.post(f"{endpoint}/choices/{choice_id}/drafts", json={"kind": "monologue"}).json()["id"]
                agent.post(f"{endpoint}/drafts/{draft}/publications", json={
                    "platform": "小红书", "channel": "登记账号", "url": "https://example.com/post",
                    "published_at": iso(now),
                }).raise_for_status()
                modified = agent.put(path_claim, json={**data, "content_type": "video_interview"}).raise_for_status().json()
                self.assertEqual((modified["choice_id"], modified["claimed_at"]), (choice_id, claim["claimed_at"]))
                choice, = agent.get(f"{endpoint}/choices").json()["items"]
                publication, = choice["drafts"][0]["publications"]
                self.assertEqual(choice["claim"]["content_type"], "video_interview")
                self.assertEqual((publication["publishing_account_id"], publication["content_type"]), (own, "image_text"))
                insurance_options = agent.get(f"{endpoint}/topics/1/options", params={
                    "snapshot_id": bucket, "track": "insurance", "include_grok": "false",
                }).raise_for_status().json()["options"]
                self.assertEqual([option["category"] for option in insurance_options],
                                 ["少儿保险", "成人保险", "理赔案例", "新政解读"])
                insurance_catalog = agent.get(f"{endpoint}/matrix/catalog?track=insurance").raise_for_status().json()
                self.assertEqual(len(insurance_catalog["catalog"]["planning"]["paths"]), 4)
                with archive.connect() as db:
                    db.execute("""UPDATE desk_choices SET direction='health_insurance',
                                  details=json_set(details,'$.direction','health_insurance','$.reason','核对理赔补件')
                                  WHERE id=?""", (choice_id,))
                EditorialDesk(archive)
                carried = agent.get(f"{endpoint}/choices", params={"track": "insurance", "direction": "理赔案例"}).json()["items"]
                self.assertEqual([item["id"] for item in carried], [choice_id])
                self.assertEqual(carried[0]["claim"]["publishing_account_id"], own)
                self.assertEqual(agent.get(f"{endpoint}/choices?track=health").json()["items"], [])
                insurance_draft = agent.post(f"{endpoint}/choices/{choice_id}/drafts",
                                             json={"kind": "series"}).raise_for_status().json()["id"]
                result = agent.get(f"{endpoint}/choices?track=insurance").json()["items"][0]["drafts"]
                self.assertIn("以合同和当地规定为准", next(item["body"] for item in result if item["id"] == insurance_draft))

    def test_publishing_accounts_have_shared_visibility_personal_edits_and_optional_audiences(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            desk = EditorialDesk(HotspotArchive(path))
            settings = CloudSettings(path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            base = "/api/v1/desk"
            endpoint = f"{base}/publishing-accounts"
            password = "Publishing test password 2026!"
            invitation = desk.invite("admin", "管理员", "admin")
            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as first,
                  TestClient(app, base_url="https://testserver") as second):
                token_headers = {"Authorization": "Bearer " + settings.read_token}
                self.assertEqual(admin.get(endpoint, headers=token_headers).status_code, 401)
                admin.post(f"{base}/activate", json={"code": invitation["code"], "password": password}).raise_for_status()
                for client, username, name in ((first, "agent-a", "甲"), (second, "agent-b", "乙")):
                    invite = admin.post(
                        f"{base}/invitations",
                        json={"username": username, "display_name": name, "role": "admin"},
                    ).json()
                    client.post(f"{base}/activate", json={"code": invite["code"], "password": password}).raise_for_status()
                entry = {"name": "生活示范", "platform": "xiaohongshu", "positioning": "实拍家庭生活"}
                self.assertEqual(first.post(endpoint, json=entry).status_code, 422)
                self.assertEqual(first.post(endpoint, json={
                    **entry, "platform_account": "xhs-id", "audience_ids": ["unknown"],
                }).status_code, 422)
                self.assertEqual(first.post(endpoint, json={
                    **entry, "profile_url": "https://xiaohongshu.com.example.org/user/profile/123",
                }).status_code, 422)
                wrong = first.post(endpoint, json={
                    **entry, "platform_account": "xhs-123", "profile_url": "https://v.douyin.com/Example/",
                })
                self.assertEqual(wrong.status_code, 422)
                self.assertEqual(wrong.json()["detail"][0]["loc"], ["body", "profile_url"])
                self.assertIn("不匹配", wrong.json()["detail"][0]["msg"])
                root = first.post(endpoint, json={**entry, "profile_url": "https://www.xiaohongshu.com/"})
                self.assertIn("只包含平台官网", root.json()["detail"][0]["msg"])
                url = "https://www.xiaohongshu.com/user/profile/123?xsec_token=demo"
                saved = first.post(endpoint, json={
                    **entry, "profile_url": "我在小红书分享了我的主页\n" + url.replace("https://", "http://") + "。复制打开",
                    "audience_ids": ["working-adults", "sleep", "sleep"],
                }).raise_for_status().json()
                self.assertEqual((saved["owner_name"], saved["profile_url"], saved["revision"]), ("甲", url, 1))
                self.assertEqual(saved["audience_ids"], ["working-adults", "sleep"])
                self.assertEqual(second.get(endpoint).json()["items"], [])
                shared = second.get(endpoint, params={"scope": "team"}).raise_for_status().json()
                self.assertEqual(shared["items"], [saved])
                self.assertIn({"id": "sleep", "label": "睡眠与规律作息"},
                              [tag for group in shared["audience_tree"] for tag in group["children"]])
                self.assertEqual(second.post(endpoint, json={
                    **entry, "profile_url": "https://m.xiaohongshu.com/user/profile/123?xsec_token=other",
                }).status_code, 409)
                another = second.post(endpoint, json={
                    **entry, "platform": "douyin", "platform_account": "@agent2026",
                    "profile_url": "复制v.douyin.com/Example/ 打开抖音",
                }).raise_for_status().json()
                channels = second.post(endpoint, json={
                    **entry, "platform": "wechat_channels", "platform_account": "sph2026",
                }).raise_for_status().json()
                self.assertEqual((another["platform_account"], channels["platform"]), ("agent2026", "wechat_channels"))
                self.assertEqual(channels["audience_ids"], [])
                self.assertEqual(another["profile_url"], "https://v.douyin.com/Example/")
                short_link = second.post(endpoint, json={
                    **entry, "profile_url": "打开小红书「https://xhslink.cn/m/Example」",
                }).raise_for_status().json()
                self.assertEqual(short_link["profile_url"], "https://xhslink.cn/m/Example")
                self.assertEqual(admin.get(endpoint).json()["items"], [])
                team = admin.get(endpoint, params={"scope": "team"}).json()["items"]
                self.assertEqual({row["owner_name"] for row in team}, {"甲", "乙"})
                self.assertEqual(len(team), 4)
                item = f"{endpoint}/{saved['id']}"
                changes = {**entry, "profile_url": url, "revision": 1, "active": False, "positioning": "职场轻运动"}
                self.assertEqual(second.put(item, json=changes).status_code, 404)
                self.assertEqual(admin.put(item, json=changes).status_code, 404)
                edited = first.put(item, json=changes).raise_for_status().json()
                self.assertEqual((edited["positioning"], edited["active"], edited["revision"]), ("职场轻运动", False, 2))
                self.assertEqual(edited["audience_ids"], ["working-adults", "sleep"])
                self.assertEqual(first.put(item, json=changes).status_code, 409)
                self.assertEqual(first.get(endpoint).json()["items"], [edited])
                cleared = first.put(item, json={**changes, "revision": 2, "audience_ids": []}).raise_for_status().json()
                self.assertEqual(cleared["audience_ids"], [])
                self.assertEqual(len(first.get(f"{base}/matrix/catalog").json()["catalog"]["planning"]["ips"]), 6)

    def test_initial_password_and_new_login_revoke_previous_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = HotspotArchive(path)
            desk = EditorialDesk(archive)
            initial = "Initial password 2026!"
            personal = "Personal password 2026!"
            accounts = [{"username": "agent-random", "display_name": "代理人", "password_hash": password_hash(initial)}]
            self.assertEqual(desk.create_agents(accounts), 1)
            self.assertEqual(desk.create_agents(accounts), 1)
            app = create_app(CloudSettings(path, token_hex(), token_hex(), team_owner_username="admin"), schedule=False)
            endpoint = "/api/v1/desk"
            with (TestClient(app, base_url="https://testserver") as first,
                  TestClient(app, base_url="https://testserver") as second):
                login = {"username": "agent-random", "password": initial}
                self.assertTrue(first.post(f"{endpoint}/login", json=login).json()["must_change_password"])
                self.assertEqual(first.get("/api/v1/hotspots").status_code, 401)
                self.assertEqual(first.get(f"{endpoint}/publishing-accounts").status_code, 403)
                second_login = second.post(f"{endpoint}/login", json=login)
                self.assertTrue(second_login.json()["must_change_password"])
                self.assertIn("Max-Age=900", second_login.headers["set-cookie"])
                self.assertEqual(first.get(f"{endpoint}/me").status_code, 401)
                change = {"new_password": personal, "confirmation": personal}
                self.assertEqual(first.post(f"{endpoint}/password", json=change).status_code, 401)
                same = second.post(f"{endpoint}/password", json={"new_password": initial, "confirmation": initial})
                self.assertEqual(same.status_code, 400)
                self.assertIn("初始密码", same.json()["detail"])
                self.assertEqual(second.post(f"{endpoint}/password", json={**change, "confirmation": initial}).status_code, 400)
                self.assertFalse(second.post(f"{endpoint}/password", json=change).json()["must_change_password"])
                self.assertEqual(second.get(f"{endpoint}/publishing-accounts").status_code, 200)
                self.assertEqual(second.get(f"{endpoint}/choices").status_code, 403)
                self.assertEqual(first.post(f"{endpoint}/login", json=login).status_code, 401)
                self.assertEqual(first.post(f"{endpoint}/login", json={**login, "password": personal}).status_code, 200)
                self.assertEqual(first.post(f"{endpoint}/password", json={**change, "new_password": initial, "confirmation": initial}).status_code, 400)
                self.assertEqual(second.get(f"{endpoint}/me").status_code, 401)
                self.assertEqual(first.get(f"{endpoint}/team").status_code, 403)
                with archive.connect() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM desk_sessions").fetchone()[0], 1)

    def test_two_agents_publications_and_reviewed_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = HotspotArchive(path)
            now = time.time()
            bucket = hour_id(now)
            with archive.connect() as db:
                db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now))
                db.execute("INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (bucket, "weibo", "微博", "测试来源", "https://example.com/", "fresh", "snapshot",
                            now, now, None, 1))
                db.execute("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)",
                           (bucket, "weibo", "x", 1, 1, "某高管公开谈及接受心理治疗", "https://example.com/topic", ""))
            desk = EditorialDesk(archive)
            later = bucket + 3600
            self.assertEqual(archive.spotlight(later, "health"), [])
            preserved = archive.spotlight(later, "health", workbench=True)
            self.assertEqual([(row["topic_id"], row["topic_kind"], row["in_board"]) for row in preserved],
                             [(1, "event", False)])
            archive.save_inference({"run_id": "review-round", "model": "grok", "snapshot_ids": [bucket],
                                    "results": [{"topic_id": 1, "direction": "healthy_living", "relevance": 0.9,
                                                 "reason": "热点涉及心理健康话题", "angle": "了解可用的支持渠道",
                                                 "evidence": [{"snapshot_id": bucket, "platform": "weibo", "rank": 1}]}]})
            settings = CloudSettings(path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            password = "test passphrase 2026#"
            endpoint = "/api/v1/desk"
            root = desk.invite("admin", "管理员", "admin")
            with (TestClient(app, base_url="https://testserver") as admin,
                  TestClient(app, base_url="https://testserver") as first,
                  TestClient(app, base_url="https://testserver") as second,
                  TestClient(app, base_url="https://testserver") as plain_agent):
                self.assertEqual(first.get(f"{endpoint}/choices").status_code, 401)
                activation = admin.post(f"{endpoint}/activate", json={"code": root["code"], "password": password})
                self.assertEqual(activation.status_code, 200)
                self.assertIn("HttpOnly", activation.headers["set-cookie"])
                self.assertIn("Secure", activation.headers["set-cookie"])
                self.assertEqual(admin.post(f"{endpoint}/activate", json={"code": root["code"], "password": password}).status_code, 400)
                self.assertEqual(admin.post(f"{endpoint}/invitations",
                                            headers={"Origin": "https://outside.example"},
                                            json={"username": "blocked", "display_name": "拦截"}).status_code, 403)
                for client, username, label, org_name in (
                    (first, "agent-a", "甲", "上海"),
                    (second, "agent-b", "乙", "广东"),
                ):
                    row = admin.post(
                        f"{endpoint}/invitations",
                        json={"username": username, "display_name": label, "role": "admin", "org": org_name},
                    ).json()
                    self.assertEqual(client.post(f"{endpoint}/activate", json={"code": row["code"], "password": password}).status_code, 200)
                plain_inv = admin.post(
                    f"{endpoint}/invitations",
                    json={"username": "plain-agent", "display_name": "普通代理人", "role": "agent"},
                ).json()
                self.assertEqual(plain_agent.post(f"{endpoint}/activate", json={"code": plain_inv["code"], "password": password}).status_code, 200)
                self.assertEqual(first.post(f"{endpoint}/invitations",
                                            json={"username": "agent-c", "display_name": "丙"}).status_code, 403)
                note_path = f"{endpoint}/notes/review-round/1"
                params = {"run_id": "review-round", "result_index": 1}
                note = {"body": "可以从家属如何提供支持切入。", "request_id": str(uuid4())}
                saved = first.post(note_path, json=note)
                self.assertEqual(saved.status_code, 201)
                self.assertEqual(first.post(note_path, json=note).json(), saved.json())
                self.assertEqual(first.post(note_path, json={**note, "body": "修改重试正文"}).status_code, 409)
                self.assertEqual(second.post(note_path, json={"body": "也可以讲第一次咨询的准备。", "request_id": str(uuid4())}).status_code, 201)
                self.assertEqual(first.get(f"{endpoint}/marks").json()["marks"], {})
                self.assertEqual([r["registered_by"] for r in first.get(f"{endpoint}/notes", params=params).json()["items"]], ["甲"])
                note_page = admin.get(f"{endpoint}/notes?track=health&limit=1").json()
                self.assertEqual([r["registered_by"] for r in note_page["items"]], ["乙"])
                older_notes = admin.get(f"{endpoint}/notes", params={**params, "before": note_page["next_before"]}).json()["items"]
                self.assertEqual([(r["registered_by"], r["body"]) for r in older_notes], [("甲", note["body"])])
                self.assertEqual(admin.get(f"{endpoint}/notes?track=ai").json()["items"], [])
                response = first.get(f"{endpoint}/topics/1/options", params={"snapshot_id": bucket, "track": "health"})
                options = response.json()["options"]
                self.assertEqual(len(options), 3)
                self.assertEqual(options[1]["angle"], "心理治疗方式科普")
                chosen = []
                for client, index in ((first, 0), (second, 2)):
                    data = {"option_id": options[index]["option_id"], "topic_id": 1, "snapshot_id": bucket, "track": "health"}
                    result = client.put(f"{endpoint}/choices", json=data)
                    self.assertEqual(result.status_code, 200)
                    chosen.append(result.json()["id"])
                self.assertEqual([r["selected_by"] for r in first.get(f"{endpoint}/choices").json()["items"]], ["甲"])
                self.assertEqual({r["selected_by"] for r in admin.get(f"{endpoint}/choices").json()["items"]}, {"甲", "乙"})
                self.assertEqual(first.post(f"{endpoint}/choices/{chosen[1]}/drafts", json={"kind": "series"}).status_code, 404)
                result = first.post(f"{endpoint}/choices/{chosen[0]}/drafts", json={"kind": "monologue"})
                self.assertEqual(result.status_code, 200)
                draft = result.json()["id"]
                record = first.get(f"{endpoint}/choices").json()["items"][0]["drafts"][0]
                self.assertIn("约 60 秒", record["body"])
                self.assertIn("https://example.com/topic", record["body"])
                final = "# 已编辑口播"
                response = first.put(f"{endpoint}/drafts/{draft}", json={"body": final, "revision": record["revision"]})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(first.put(f"{endpoint}/drafts/{draft}",
                                           json={"body": "旧版本", "revision": record["revision"]}).status_code, 409)
                posting = {"platform": "小红书", "channel": "内容账号", "url": "https://example.com/post",
                           "published_at": iso(now), "promotion": "organic"}
                publication = first.post(f"{endpoint}/drafts/{draft}/publications", json=posting)
                self.assertEqual(publication.status_code, 200)
                pub_id = publication.json()["id"]
                metrics = f"{endpoint}/publications/{pub_id}/metrics"
                self.assertEqual(first.put(metrics, json={"day": 1, "views": 420, "likes": 0}).status_code, 200)
                self.assertEqual(second.put(metrics, json={"day": 1, "views": 5}).status_code, 404)
                self.assertEqual(admin.post(f"{endpoint}/metrics/import", json={"csv":
                    f"publication_id,day,views,likes,comments,saves,shares\n{pub_id},3,900,20,,,2"}).status_code, 200)
                case = f"{endpoint}/publications/{pub_id}/case"
                lesson = {"lesson": "用独立问题做开头，列出可以自行核对的资料来源。"}
                self.assertEqual(plain_agent.put(case, json=lesson).status_code, 403)
                approved = admin.put(case, json=lesson)
                self.assertEqual(approved.status_code, 200)
                series = admin.post(f"{endpoint}/choices/{chosen[1]}/drafts", json={"kind": "series"})
                self.assertEqual(series.status_code, 200)
                results = admin.get(f"{endpoint}/choices?track=health").json()["items"]
                self.assertEqual(results[0]["drafts"][0]["case_ids"], [approved.json()["id"]])
                self.assertIn("第 3 集", results[0]["drafts"][0]["body"])
                post = results[1]["drafts"][0]["publications"][0]
                self.assertEqual(post["publisher"], "甲")
                self.assertEqual(post["body"], final)
                self.assertEqual([(m["day"], m["views"], m["likes"]) for m in post["metrics"]],
                                 [(1, 420, 0), (3, 900, 20)])
                search = admin.get(f"{endpoint}/choices", params={"search": "家属", "track": "health"}).json()["items"]
                self.assertEqual([item["selected_by"] for item in search], ["乙"])
                self.assertEqual(first.get(f"{endpoint}/selection-history").status_code, 401)
                rows = admin.get(f"{endpoint}/selection-history", headers={"Authorization": "Bearer " + settings.read_token})
                self.assertIn("angle", rows.json()["items"][0])
                self.assertNotIn("selected_by", rows.json()["items"][0])
                self.assertEqual(first.post(f"{endpoint}/logout").status_code, 200)
                self.assertEqual(first.get(f"{endpoint}/me").status_code, 401)
                self.assertEqual(first.post(f"{endpoint}/login", json={"username": "agent-a", "password": password}).status_code, 200)
                self.assertIn("login", {entry["action"] for entry in admin.get(f"{endpoint}/activity").json()["items"]})

                matrix = f"{endpoint}/matrix"
                catalog_path = f"{matrix}/catalog?track=health"
                with archive.connect() as db:
                    row = db.execute("SELECT payload FROM desk_matrix_catalog WHERE track='health'").fetchone()
                    legacy = json.loads(row["payload"])
                    legacy.pop("planning")
                    db.execute("UPDATE desk_matrix_catalog SET payload=? WHERE track='health'", (json.dumps(legacy),))
                catalog = first.get(catalog_path).json()
                self.assertEqual(len(catalog["catalog"]["profiles"]), 10)
                self.assertEqual(sum(len(ip["cells"]) for ip in catalog["catalog"]["profiles"]), 17)
                self.assertEqual(len(catalog["catalog"]["pillars"]), 6)
                self.assertEqual(len(catalog["catalog"]["evergreen"]), 5)
                self.assertEqual(len(catalog["catalog"]["planning"]["ips"]), 6)
                self.assertEqual(len(catalog["catalog"]["planning"]["paths"]), 14)
                self.assertEqual(first.get(f"{matrix}/catalog?track=ai").json()["catalog"]["planning"]["paths"], [])
                catalog["catalog"]["accounts"].append({"id": "regular-sleep", "name": "好好睡觉",
                                                      "profile_id": "family", "platform": "视频号", "handle": "demo"})
                request = {key: value for key, value in catalog.items() if key != "track"}
                self.assertEqual(first.put(catalog_path, json=request).status_code, 403)
                saved_catalog = admin.put(catalog_path, json=request)
                self.assertEqual(saved_catalog.status_code, 200)
                self.assertEqual(admin.put(catalog_path, json=request).status_code, 409)
                machine = {"Authorization": "Bearer " + settings.read_token}
                reference = first.get(f"{matrix}/reference?track=health", headers=machine).json()
                self.assertNotIn("accounts", reference["catalog"])
                self.assertEqual(first.get(f"{matrix}/reference?track=health").status_code, 401)
                assignment_path = f"{matrix}/assignments/review-round/1"
                placement = {"profile_id": "family", "pillar_id": "sleep", "account_id": "regular-sleep"}
                self.assertEqual(first.post(assignment_path, json={**placement, "profile_id": "tcm"}).status_code, 409)
                assignment = first.post(assignment_path, json=placement)
                self.assertEqual(assignment.status_code, 201)
                self.assertEqual(first.post(assignment_path, json=placement).json(), assignment.json())
                self.assertEqual(second.post(assignment_path, json={"profile_id": "tcm", "pillar_id": "sleep"}).status_code, 201)
                self.assertEqual(second.get(f"{matrix}/assignments?track=health").json()["items"][0]["destination"]["role"], "support")
                self.assertEqual([row["registered_by"] for row in first.get(f"{matrix}/assignments?track=health").json()["items"]], ["甲"])
                team_matrix = admin.get(f"{matrix}/assignments?track=health&run_id=review-round&result_index=1").json()["items"]
                self.assertEqual({row["registered_by"] for row in team_matrix}, {"甲", "乙"})
                self.assertEqual(team_matrix[1]["destination"]["account"]["name"], "好好睡觉")

                renamed = saved_catalog.json()
                renamed["catalog"]["accounts"][0]["name"] = "睡眠频道"
                self.assertEqual(admin.put(catalog_path, json={key: value for key, value in renamed.items() if key != "track"}).status_code, 200)
                audit = first.get(f"{matrix}/assignments?track=health").json()["items"][0]
                self.assertEqual(audit["destination"]["account"]["name"], "好好睡觉")
                enrollment = first.put(f"{endpoint}/choices", json={"option_id": "grok:review-round:1",
                                       "run_id": "review-round", "result_index": 1}).json()
                self.assertEqual(first.post(f"{endpoint}/choices/{enrollment['id']}/drafts",
                                            json={"kind": "monologue"}).status_code, 200)
                connected = first.get(f"{endpoint}/choices?search=了解可用的支持渠道").json()["items"][0]["drafts"][0]
                self.assertIn("家庭健康倡导型 · 睡眠与放松 · 主讲", connected["body"])
                self.assertEqual(first.get(f"{endpoint}/notes?track=health").json()["items"][0]["body"], note["body"])

                current = admin.get(catalog_path).json()
                plan = current["catalog"]["planning"]
                plan["ips"].append({"id": "service-test", "name": "家庭服务", "identity": "健康编辑"})
                plan["contents"].append({"id": "test-content", "name": "家庭服务体验",
                                         "audience": "家属", "topic": "服务体验", "format": "清单"})
                plan["goals"].append({"id": "test-goal", "name": "建立信任", "category": "客户"})
                plan["paths"].append({"id": "test-path", "ip_id": "service-test", "content_id": "test-content",
                                      "goal_id": "test-goal", "approach": "用服务场景讲清楚", "next_step": "保存行动清单"})
                update = {"revision": current["revision"], "catalog": current["catalog"]}
                self.assertEqual(admin.put(catalog_path, json=update).status_code, 200)
                self.assertEqual(first.get(catalog_path).json()["catalog"]["planning"]["paths"][-1]["id"], "test-path")
                update["revision"] += 1
                plan["paths"].append({**plan["paths"][-1], "id": "duplicate-path"})
                self.assertEqual(admin.put(catalog_path, json=update).status_code, 422)
                self.assertEqual(first.post(assignment_path, json={"path_id": "test-path",
                                 "revision": update["revision"] - 1}).status_code, 409)
                for path_id in ("insurance-claims-acquire", "insurance-claims-recruit", "test-path"):
                    result = first.post(assignment_path, json={"path_id": path_id, "revision": update["revision"]})
                    self.assertEqual(result.status_code, 201)
                    self.assertEqual(first.post(assignment_path, json={"path_id": path_id}).json(), result.json())
                placements = first.get(f"{matrix}/assignments?track=health").json()["items"]
                self.assertEqual([row["destination"]["goal"]["name"] for row in placements[:3]],
                                 ["建立信任", "增员", "获客"])
                self.assertEqual(placements[3]["destination"]["profile_name"], "家庭健康倡导型")
                self.assertEqual(first.post(f"{endpoint}/choices/{enrollment['id']}/drafts",
                                            json={"kind": "series"}).status_code, 200)
                drafts = first.get(f"{endpoint}/choices?search=了解可用的支持渠道").json()["items"][0]["drafts"]
                self.assertTrue(any("观众下一步｜保存行动清单" in draft["body"] for draft in drafts))
                plan["paths"].pop()
                plan["goals"][-1]["name"] = "信任"
                self.assertEqual(admin.put(catalog_path, json=update).status_code, 200)
                audit = first.get(f"{matrix}/assignments?track=health").json()["items"][0]
                self.assertEqual(audit["destination"]["goal"]["name"], "建立信任")
                machine_plan = first.get(f"{matrix}/reference?track=health", headers=machine).json()["catalog"]
                self.assertEqual(machine_plan["planning"]["goals"][-1]["name"], "信任")
                self.assertNotIn("accounts", machine_plan)
