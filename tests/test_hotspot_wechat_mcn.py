from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from fastapi.testclient import TestClient

from easel.trends.cloud import CloudSettings, create_app
from easel.trends.orgs import ORGANIZATIONS, map_wechat_mcn_manager_to_org
from easel.trends.wechat_mcn_ingest import UPLOAD_PATH, WECHAT_MCN_EXTENSION_ORIGIN


def make_csv_bytes(rows: list[list[str]], encoding: str = "utf-8-sig") -> bytes:
    lines = [
        "视频号机构作者视频数据,,,,,",
        "由于服务器缓存，以及指标计算方法和统计时间的差异，数据可能存在微小误差，一般在1%左右，不影响分析结果。,,,,,",
        "作者名称,作者ID,管理员,关注者,新增关注,发表量,播放量,推荐,评论量,分享量,喜欢",
    ]
    for r in rows:
        lines.append(",".join(str(x) for x in r) + ",")
    return "\r\n".join(lines).encode(encoding)


class WechatMcnIngestAndCoverageTests(unittest.TestCase):
    def _setup_clients(self, tmp_dir: str):
        db_path = Path(tmp_dir) / "hotspots.sqlite3"
        read_tok = token_hex(24)
        write_tok = token_hex(24)
        settings = CloudSettings(
            database=db_path,
            read_token=read_tok,
            write_token=write_tok,
            team_owner_username="hq_boss",
        )
        app = create_app(settings, schedule=False)
        hq_client = TestClient(app, base_url="https://lezhiliang.site")
        hebei_admin_client = TestClient(app, base_url="https://lezhiliang.site")
        agent_client = TestClient(app, base_url="https://lezhiliang.site")

        desk = app.state.archive
        # Activate HQ super admin
        from easel.trends.desk import EditorialDesk
        ed = EditorialDesk(desk, team_owner_username="hq_boss")
        inv = ed.invite("hq_boss", "总部总管", "admin", org="总部")
        hq_client.post(
            "/api/v1/desk/activate",
            json={"code": inv["code"], "password": "Password123!"},
            headers={"Origin": "https://lezhiliang.site"},
        ).raise_for_status()

        # Provision Hebei branch admin & regular agent
        hb_inv = ed.invite("hebei_adm", "河北管理员", "admin", org="河北")
        hebei_admin_client.post(
            "/api/v1/desk/activate",
            json={"code": hb_inv["code"], "password": "Password123!"},
            headers={"Origin": "https://lezhiliang.site"},
        ).raise_for_status()

        ag_inv = ed.invite("gd_agent", "广东代理人", "agent", org="广东")
        agent_client.post(
            "/api/v1/desk/activate",
            json={"code": ag_inv["code"], "password": "Password123!"},
            headers={"Origin": "https://lezhiliang.site"},
        ).raise_for_status()

        return app, write_tok, hq_client, hebei_admin_client, agent_client

    def test_org_mapping_and_hebei_inclusion(self):
        self.assertIn("河北", ORGANIZATIONS)
        self.assertEqual(len(ORGANIZATIONS), 27)
        self.assertEqual(map_wechat_mcn_manager_to_org("河北管理员2"), "河北")
        self.assertEqual(map_wechat_mcn_manager_to_org("苏州二级管理员"), "江苏")
        self.assertEqual(map_wechat_mcn_manager_to_org("东莞管理员2"), "广东")
        self.assertEqual(map_wechat_mcn_manager_to_org("广东深圳管理员"), "深圳")
        self.assertEqual(map_wechat_mcn_manager_to_org("内蒙管理员2"), "内蒙古")
        self.assertIsNone(map_wechat_mcn_manager_to_org("未知外部协理"))

    def test_collector_dual_auth_rbac_idempotency_and_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, write_tok, hq_client, hb_client, ag_client = self._setup_clients(tmp)
            same_origin = {"Origin": "https://lezhiliang.site"}

            # 1. Pre-register WeChat Channels accounts covering key matching edge cases:
            # (a) Exact sph match (registered in 广东, while MCN says 深圳 -> tests cross-org invariant!)
            acc_sph = hq_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "老昵称号",
                "platform_account": "sphExactMatch01",
                "positioning": "家庭健康保障科普",
                "org": "广东",
            }).raise_for_status().json()

            # (b) Nickname-only account (empty platform_account, has profile_url -> should auto-backfill sph!)
            acc_nick_empty = hq_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "河北王老师讲保",
                "profile_url": "https://channels.weixin.qq.com/heb_wang",
                "positioning": "河北医疗险科普",
                "org": "河北",
            }).raise_for_status().json()

            # (c) Creator-plugin v2_...@finder account -> should match by unique nickname WITHOUT overwriting v2_ ID!
            acc_v2 = hq_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "苏州阿保健康",
                "platform_account": "v2_060000231003b20faec8c@finder",
                "positioning": "江苏健康生活",
                "org": "江苏",
            }).raise_for_status().json()

            # (d) Inactive account holding sphInactive99 + active account with same nickname -> must NOT crash UNIQUE!
            acc_inact = hq_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "停用重名号",
                "platform_account": "sphInactive99",
                "positioning": "历史旧号",
                "org": "四川",
                "active": False,
            }).raise_for_status().json()
            self.assertFalse(acc_inact["active"])
            hq_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "停用重名号",
                "profile_url": "https://channels.weixin.qq.com/dup_active",
                "positioning": "新开同名号",
                "org": "四川",
                "active": True,
            }).raise_for_status()

            # (e) Non-MCN outside account -> must be tracked in outside_mcn_accounts_count without pushing rate > 100%
            hq_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "未签约自建视频号",
                "platform_account": "sphOutsideSelf01",
                "positioning": "自建科普号",
                "org": "河北",
            }).raise_for_status()

            batch_id = str(uuid4())
            batch_payload = {
                "schema_version": "1.0",
                "batch_id": batch_id,
                "platform": "wechat_channels",
                "source": "mcn_video_finder_csv_export",
                "captured_at": "2026-12-17T10:00:00Z",
                "source_file_name": "视频号机构作者视频数据.csv",
                "source_sha256": "a" * 64,
                "period": {
                    "range_type": "30d",
                    "label": "近30天数据",
                    "start_date": "2026-11-17",
                    "end_date": "2026-12-16",
                    "timezone": "Asia/Shanghai",
                },
                "completeness": {
                    "is_full_roster": True,
                    "search_filter_empty": True,
                    "total_rows": 5,
                    "unique_author_count": 5,
                },
                "authors": [
                    {
                        "author_id": "sphExactMatch01",
                        "author_name": "改名后的新昵称",
                        "manager_raw": "深圳管理员2",
                        "mapped_org": "深圳",
                        "metrics": {
                            "followers_count": 2500,
                            "followers_gained": 120,
                            "published_videos": 6,
                            "views": 48000,
                            "recommends": 300,
                            "comments": 45,
                            "shares": 610,
                            "likes": 420,
                        },
                    },
                    {
                        "author_id": "sphHebeiWang02",
                        "author_name": "河北王老师讲保",
                        "manager_raw": "河北管理员2",
                        "mapped_org": "河北",
                        "metrics": {
                            "followers_count": 680,
                            "followers_gained": -4,
                            "published_videos": 4,
                            "views": 9200,
                            "recommends": 50,
                            "comments": 12,
                            "shares": 33,
                            "likes": 61,
                        },
                    },
                    {
                        "author_id": "sphSuzhouAbao03",
                        "author_name": "苏州阿保健康",
                        "manager_raw": "苏州二级管理员",
                        "mapped_org": "江苏",
                        "metrics": {
                            "followers_count": 910,
                            "followers_gained": 28,
                            "published_videos": 5,
                            "views": 15600,
                            "recommends": 88,
                            "comments": 9,
                            "shares": 44,
                            "likes": 95,
                        },
                    },
                    {
                        "author_id": "sphInactive99",
                        "author_name": "停用重名号",
                        "manager_raw": "四川管理员2",
                        "mapped_org": "四川",
                        "metrics": {
                            "followers_count": 50,
                            "followers_gained": 0,
                            "published_videos": 0,
                            "views": 10,
                            "recommends": 0,
                            "comments": 0,
                            "shares": 0,
                            "likes": 0,
                        },
                    },
                    {
                        "author_id": "sphHebeiUncov05",
                        "author_name": "河北待拓展潜力号",
                        "manager_raw": "河北管理员2",
                        "mapped_org": "河北",
                        "metrics": {
                            "followers_count": 1300,
                            "followers_gained": 85,
                            "published_videos": 9,
                            "views": 72000,
                            "recommends": 510,
                            "comments": 66,
                            "shares": 890,
                            "likes": 600,
                        },
                    },
                ],
                "warnings": [],
            }

            # 2. RBAC & Auth checks on collector endpoint
            ext_headers = {"Origin": WECHAT_MCN_EXTENSION_ORIGIN, "Idempotency-Key": batch_id}
            self.assertEqual(ag_client.post(UPLOAD_PATH, headers=ext_headers, json=batch_payload).status_code, 403)
            self.assertEqual(hb_client.post(UPLOAD_PATH, headers=ext_headers, json=batch_payload).status_code, 403)
            self.assertEqual(
                hq_client.post(UPLOAD_PATH, headers={"Origin": "https://evil.example", "Idempotency-Key": batch_id}, json=batch_payload).status_code,
                403,
            )
            self.assertEqual(
                ag_client.post(UPLOAD_PATH, headers={"Authorization": "Bearer wrong_token_value_1234567890", "Idempotency-Key": batch_id}, json=batch_payload).status_code,
                401,
            )

            # HQ Admin via extension cookie auth succeeds (201), retry with Bearer token returns idempotent 200!
            r1 = hq_client.post(UPLOAD_PATH, headers=ext_headers, json=batch_payload)
            self.assertEqual(r1.status_code, 201, r1.text)
            self.assertEqual(r1.json()["accepted_count"], 5)

            r2 = ag_client.post(
                UPLOAD_PATH,
                headers={"Authorization": f"Bearer {write_tok}", "Idempotency-Key": batch_id},
                json=batch_payload,
            )
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["accepted_count"], 5)

            # Conflicting payload with same batch_id -> 409
            mutated = json.loads(json.dumps(batch_payload))
            mutated["authors"][0]["metrics"]["views"] = 99999
            self.assertEqual(
                hq_client.post(UPLOAD_PATH, headers=ext_headers, json=mutated).status_code,
                409,
            )

            # 3. Verify sph auto-backfill vs v2_...@finder preservation
            wang_detail = hq_client.get(f"/api/v1/desk/publishing-accounts/{acc_nick_empty['id']}").raise_for_status().json()["account"]
            self.assertEqual(wang_detail["platform_account"], "sphHebeiWang02")
            self.assertEqual(wang_detail["followers_count"], 680)

            v2_detail = hq_client.get(f"/api/v1/desk/publishing-accounts/{acc_v2['id']}").raise_for_status().json()["account"]
            self.assertEqual(v2_detail["platform_account"], "v2_060000231003b20faec8c@finder")
            self.assertEqual(v2_detail["followers_count"], 910)

            sph_detail = hq_client.get(f"/api/v1/desk/publishing-accounts/{acc_sph['id']}").raise_for_status().json()["account"]
            self.assertEqual(sph_detail["followers_count"], 2500)

            # 4. Verify mathematical invariant N = covered + uncovered across national & per-org views
            board_hq = hq_client.get("/api/v1/desk/matrix-dashboard").raise_for_status().json()
            cov = board_hq["wechat_mcn_coverage"]
            self.assertTrue(cov["has_mcn_data"])
            self.assertEqual(cov["mcn_total"], 5)
            self.assertEqual(cov["covered_count"], 3)
            self.assertEqual(cov["uncovered_count"], 2)
            self.assertEqual(cov["coverage_rate_pct"], 60.0)
            # sphOutsideSelf01 + active dup_active are 2 active non-matched platform accounts
            self.assertEqual(cov["outside_mcn_accounts_count"], 2)

            for b in cov["by_org"]:
                self.assertEqual(b["mcn_total"], b["covered_count"] + b["uncovered_count"])
                self.assertTrue(0.0 <= (b["coverage_rate_pct"] or 0.0) <= 100.0)

            # 5. Verify strict branch org isolation for Hebei admin ([High-4])
            board_hb = hb_client.get("/api/v1/desk/matrix-dashboard").raise_for_status().json()
            hb_cov = board_hb["wechat_mcn_coverage"]
            self.assertEqual(hb_cov["mcn_total"], 2)
            self.assertEqual(hb_cov["covered_count"], 1)
            self.assertEqual(hb_cov["uncovered_count"], 1)
            self.assertEqual(hb_cov["coverage_rate_pct"], 50.0)
            self.assertEqual([x["org"] for x in hb_cov["by_org"]], ["河北"])
            self.assertEqual(hb_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-authors?org=广东").status_code, 403)
            self.assertEqual(hb_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-authors?org=__unmapped__").status_code, 403)

            hb_page = hb_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-authors?q=苏州").raise_for_status().json()
            self.assertEqual(hb_page["total"], 0)

            # 6. Post-import real-time registration & deactivation updates coverage immediately ([High-3])
            newly_reg = hb_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "河北待拓展潜力号",
                "platform_account": "sphHebeiUncov05",
                "positioning": "河北重疾科普",
                "org": "河北",
            }).raise_for_status().json()

            hb_cov_after = hb_client.get("/api/v1/desk/matrix-dashboard").raise_for_status().json()["wechat_mcn_coverage"]
            self.assertEqual(hb_cov_after["covered_count"], 2)
            self.assertEqual(hb_cov_after["uncovered_count"], 0)
            self.assertEqual(hb_cov_after["coverage_rate_pct"], 100.0)

            # Deactivate newly registered account -> coverage drops back to 50% immediately
            hb_client.put(f"/api/v1/desk/publishing-accounts/{newly_reg['id']}", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "河北待拓展潜力号",
                "platform_account": "sphHebeiUncov05",
                "positioning": "河北重疾科普",
                "org": "河北",
                "active": False,
                "revision": newly_reg["revision"],
            }).raise_for_status()
            hb_cov_deact = hb_client.get("/api/v1/desk/matrix-dashboard").raise_for_status().json()["wechat_mcn_coverage"]
            self.assertEqual(hb_cov_deact["covered_count"], 1)
            self.assertEqual(hb_cov_deact["coverage_rate_pct"], 50.0)

            # 7. Out-of-order stale batch does NOT rollback latest followers_count or roster ([High-1])
            stale_id = str(uuid4())
            stale_batch = {
                **batch_payload,
                "batch_id": stale_id,
                "captured_at": "2026-12-01T10:00:00Z",
                "period": {
                    "range_type": "7d",
                    "label": "近7天数据",
                    "start_date": "2026-11-24",
                    "end_date": "2026-11-30",
                    "timezone": "Asia/Shanghai",
                },
                "completeness": {
                    "is_full_roster": True,
                    "search_filter_empty": True,
                    "total_rows": 1,
                    "unique_author_count": 1,
                },
                "authors": [
                    {
                        "author_id": "sphExactMatch01",
                        "author_name": "旧历史快照昵称",
                        "manager_raw": "深圳管理员2",
                        "mapped_org": "深圳",
                        "metrics": {
                            "followers_count": 100,
                            "followers_gained": 5,
                            "published_videos": 1,
                            "views": 200,
                            "recommends": 1,
                            "comments": 0,
                            "shares": 0,
                            "likes": 1,
                        },
                    }
                ],
            }
            stale_resp = hq_client.post(
                UPLOAD_PATH,
                headers={"Authorization": f"Bearer {write_tok}", "Idempotency-Key": stale_id},
                json=stale_batch,
            ).raise_for_status().json()
            self.assertFalse(stale_resp["applied_to_latest"])
            self.assertEqual(stale_resp["coverage_summary"]["mcn_total"], 5)
            sph_still = hq_client.get(f"/api/v1/desk/publishing-accounts/{acc_sph['id']}").raise_for_status().json()["account"]
            self.assertEqual(sph_still["followers_count"], 2500)

    def test_workbench_csv_import_gb18030_shrink_breaker_and_real_3914_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, hq_client, hb_client, _ = self._setup_clients(tmp)
            same_origin = {"Origin": "https://lezhiliang.site", "Content-Type": "application/octet-stream"}

            # Branch admin blocked from uploading global MCN CSV
            small_gb_csv = make_csv_bytes(
                [["燕赵科普号", "sphHebeiGb001", "河北管理员2", "320", "15", "3", "6800", "40", "5", "22", "51"]],
                encoding="gb18030",
            )
            self.assertEqual(
                hb_client.post("/api/v1/desk/matrix-dashboard/wechat-mcn-import?range_type=30d&end_date=2026-12-15", headers=same_origin, content=small_gb_csv).status_code,
                403,
            )

            # HQ admin imports GB18030 CSV cleanly
            r_gb = hq_client.post(
                "/api/v1/desk/matrix-dashboard/wechat-mcn-import?range_type=30d&end_date=2026-12-15",
                headers=same_origin,
                content=small_gb_csv,
            )
            self.assertEqual(r_gb.status_code, 201, r_gb.text)
            self.assertEqual(r_gb.json()["accepted_count"], 1)

            # Upload real 3914-row CSV (if present locally) or synthetic 150-row CSV to verify shrink circuit breaker
            real_csv_path = Path("/Users/bob/Downloads/视频号机构作者视频数据.csv")
            if real_csv_path.exists():
                full_bytes = real_csv_path.read_bytes()
                expected_cnt = 3914
            else:
                full_bytes = make_csv_bytes([
                    [f"机构作者{i}", f"sphSynthetic{i:05d}", "河北管理员2" if i % 2 == 0 else "东莞管理员2", "100", "2", "1", "500", "5", "1", "2", "6"]
                    for i in range(150)
                ])
                expected_cnt = 150

            r_full = hq_client.post(
                "/api/v1/desk/matrix-dashboard/wechat-mcn-import?range_type=30d&end_date=2026-12-16",
                headers=same_origin,
                content=full_bytes,
            )
            self.assertEqual(r_full.status_code, 201, r_full.text)
            self.assertEqual(r_full.json()["accepted_count"], expected_cnt)
            self.assertEqual(r_full.json()["coverage_summary"]["mcn_total"], expected_cnt)

            if expected_cnt == 3914:
                org_map = {x["org"]: x["mcn_total"] for x in r_full.json()["coverage_summary"]["by_org"]}
                self.assertEqual(org_map.get("河北"), 386)
                self.assertEqual(org_map.get("江苏"), 450)  # 394 + 5 + 51(苏州)
                self.assertEqual(org_map.get("广东"), 602)  # 567 + 3 + 32(东莞)
                self.assertEqual(org_map.get("深圳"), 312)
                self.assertEqual(org_map.get("内蒙古"), 40)
                self.assertNotIn("未标明机构", org_map)

            # Paginated search endpoint test
            p_res = hq_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-authors?coverage=uncovered_active&limit=20&offset=0").raise_for_status().json()
            self.assertGreater(p_res["total"], 0)
            self.assertLessEqual(len(p_res["items"]), 20)

            # 50% Roster-shrink circuit breaker test: uploading 1-row CSV as full roster must fail with 409!
            r_shrink_blocked = hq_client.post(
                "/api/v1/desk/matrix-dashboard/wechat-mcn-import?range_type=30d&end_date=2026-12-17&is_full_roster=true",
                headers=same_origin,
                content=small_gb_csv,
            )
            self.assertEqual(r_shrink_blocked.status_code, 409)

            # Partial roster (is_full_roster=false) succeeds without wiping existing roster!
            r_partial = hq_client.post(
                "/api/v1/desk/matrix-dashboard/wechat-mcn-import?range_type=30d&end_date=2026-12-17&is_full_roster=false",
                headers=same_origin,
                content=small_gb_csv,
            )
            self.assertEqual(r_partial.status_code, 201)
            self.assertGreaterEqual(r_partial.json()["coverage_summary"]["mcn_total"], expected_cnt)


if __name__ == "__main__":
    unittest.main()
