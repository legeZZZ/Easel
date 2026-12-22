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
from easel.trends.wechat_mcn_ingest import (
    COOP_UPLOAD_PATH,
    UPLOAD_PATH,
    VIDEO_UPLOAD_PATH,
    WECHAT_MCN_EXTENSION_ORIGIN,
    ensure_wechat_mcn_schema,
)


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

    def test_v020_legacy_migration_coop_roster_commutativity_and_single_video_rbac(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Simulate legacy v0.1.0 SQLite DB where latest_batch_id was NOT NULL REFERENCES desk_wechat_mcn_batches ([Blocker-1])
            legacy_db = Path(tmp) / "legacy_v010.sqlite3"
            conn = sqlite3.connect(legacy_db)
            conn.executescript("""
                CREATE TABLE desk_wechat_mcn_batches (
                    batch_id TEXT PRIMARY KEY,
                    payload_hash TEXT NOT NULL,
                    accepted_count INTEGER NOT NULL,
                    captured_at TEXT NOT NULL,
                    received_at REAL NOT NULL,
                    source TEXT NOT NULL,
                    source_file_name TEXT,
                    source_sha256 TEXT,
                    range_type TEXT NOT NULL,
                    period_label TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    is_full_roster INTEGER NOT NULL,
                    search_filter_empty INTEGER NOT NULL,
                    applied_to_latest INTEGER NOT NULL DEFAULT 1,
                    uploaded_by INTEGER,
                    warnings_json TEXT NOT NULL DEFAULT '[]'
                );
                INSERT INTO desk_wechat_mcn_batches VALUES (
                    '11111111-1111-4111-8111-111111111111', 'h', 2, '2026-12-17T10:00:00Z', 1700000000.0,
                    'mcn_video_finder_csv_export', 'old.csv', NULL, '30d', '近30天数据',
                    '2026-11-17', '2026-12-16', 1, 1, 1, NULL, '[]'
                );
                CREATE TABLE desk_wechat_mcn_authors (
                    author_id TEXT PRIMARY KEY,
                    author_name TEXT NOT NULL,
                    manager_raw TEXT NOT NULL,
                    mapped_org TEXT,
                    in_latest_roster INTEGER NOT NULL DEFAULT 1,
                    matched_account_id INTEGER,
                    match_method TEXT,
                    match_conflict TEXT,
                    latest_batch_id TEXT NOT NULL REFERENCES desk_wechat_mcn_batches(batch_id),
                    period_range_type TEXT NOT NULL,
                    period_label TEXT NOT NULL,
                    period_start_date TEXT NOT NULL,
                    period_end_date TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    followers_count INTEGER NOT NULL DEFAULT 0,
                    followers_gained INTEGER NOT NULL DEFAULT 0,
                    published_videos INTEGER NOT NULL DEFAULT 0,
                    views INTEGER NOT NULL DEFAULT 0,
                    recommends INTEGER NOT NULL DEFAULT 0,
                    comments INTEGER NOT NULL DEFAULT 0,
                    shares INTEGER NOT NULL DEFAULT 0,
                    likes INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                INSERT INTO desk_wechat_mcn_authors VALUES (
                    'sphShenzhenLegacy1', '深圳资深号', '深圳管理员2', '深圳', 1, NULL, NULL, NULL,
                    '11111111-1111-4111-8111-111111111111', '30d', '近30天数据', '2026-11-17', '2026-12-16',
                    '2026-12-17T10:00:00Z', 3600, 120, 8, 95000, 500, 80, 1200, 750, 1700000000.0
                );
                INSERT INTO desk_wechat_mcn_authors VALUES (
                    'sphDepartedDup01', '同名老师', '广东管理员1', '广东', 1, NULL, NULL, NULL,
                    '11111111-1111-4111-8111-111111111111', '30d', '近30天数据', '2026-11-17', '2026-12-16',
                    '2026-12-17T10:00:00Z', 200, 0, 1, 500, 5, 0, 1, 3, 1700000000.0
                );
            """)
            conn.commit()
            conn.close()

            read_tok = token_hex(24)
            write_tok = token_hex(24)
            settings = CloudSettings(
                database=legacy_db,
                read_token=read_tok,
                write_token=write_tok,
                team_owner_username="hq_boss",
            )
            app = create_app(settings, schedule=False)
            ensure_wechat_mcn_schema(app.state.archive)

            hq_client = TestClient(app, base_url="https://lezhiliang.site")
            hb_client = TestClient(app, base_url="https://lezhiliang.site")
            from easel.trends.desk import EditorialDesk
            ed = EditorialDesk(app.state.archive, team_owner_username="hq_boss")
            hq_inv = ed.invite("hq_boss", "总部总管", "admin", org="总部")
            hq_client.post(
                "/api/v1/desk/activate",
                json={"code": hq_inv["code"], "password": "Password123!"},
                headers={"Origin": "https://lezhiliang.site"},
            ).raise_for_status()

            hb_inv = ed.invite("hb_adm", "河北管理员", "admin", org="河北")
            hb_client.post(
                "/api/v1/desk/activate",
                json={"code": hb_inv["code"], "password": "Password123!"},
                headers={"Origin": "https://lezhiliang.site"},
            ).raise_for_status()

            same_origin = {"Origin": "https://lezhiliang.site"}
            # Pre-register a Hebei account with manually entered followers_count=888 (not yet in stat batch!) ([Blocker-2])
            hb_acc = hb_client.post("/api/v1/desk/publishing-accounts", headers=same_origin, json={
                "platform": "wechat_channels",
                "name": "河北今日新签号",
                "platform_account": "sphHebeiBrandNew",
                "positioning": "河北养老规划",
                "org": "河北",
                "followers_count": 888,
            }).raise_for_status().json()
            self.assertEqual(hb_acc["followers_count"], 888)

            # 2. Upload single-video detail batch FIRST (before cooperation batch) to verify order-independent reconciliation ([High-5])
            vid_batch_id = str(uuid4())
            vid_payload = {
                "schema_version": "1.0",
                "batch_id": vid_batch_id,
                "platform": "wechat_channels",
                "source": "mcn_single_video_csv_export",
                "captured_at": "2026-12-22T03:45:00Z",
                "source_file_name": "视频号机构主播直播单篇视频数据.csv",
                "source_sha256": "b" * 64,
                "period": {
                    "range_type": "30d",
                    "label": "近30天数据",
                    "start_date": "2026-11-22",
                    "end_date": "2026-12-21",
                    "timezone": "Asia/Shanghai",
                },
                "completeness": {
                    "is_full_export": True,
                    "all_metrics_checked": True,
                    "total_rows": 3,
                    "unique_video_count": 3,
                },
                "videos": [
                    {
                        "video_id": "export/VidHebeiNew01",
                        "description": "",
                        "author_name": "河北今日新签号",
                        "publish_date": "2026-12-21",
                        "completion_rate_pct": 55.25,
                        "avg_play_duration_sec": 12.4,
                        "metrics": {
                            "views": 3200,
                            "recommends": 60,
                            "likes": 90,
                            "comments": 15,
                            "shares": 103,
                            "shares_raw": None,
                            "follows": 6,
                            "chat_timeline_shares": 100,
                            "set_ringtone": 1,
                            "set_status": 0,
                            "set_moments_cover": 2,
                        },
                    },
                    {
                        "video_id": "export/VidShenzhen02",
                        "description": "#深圳健康\n多行描述测试",
                        "author_name": "深圳资深号",
                        "publish_date": "2026-12-20",
                        "completion_rate_pct": None,
                        "avg_play_duration_sec": None,
                        "metrics": {
                            "views": 8800,
                            "recommends": 120,
                            "likes": 200,
                            "comments": 30,
                            "shares": 250,
                            "shares_raw": None,
                            "follows": 12,
                            "chat_timeline_shares": 250,
                            "set_ringtone": 0,
                            "set_status": 0,
                            "set_moments_cover": 0,
                        },
                    },
                    {
                        "video_id": "export/VidDupName03",
                        "description": "同名防跨省串号测试",
                        "author_name": "同名老师",
                        "publish_date": "2026-12-19",
                        "completion_rate_pct": 10.0,
                        "avg_play_duration_sec": 4.0,
                        "metrics": {
                            "views": 500,
                            "recommends": 2,
                            "likes": 5,
                            "comments": 0,
                            "shares": 1,
                            "shares_raw": None,
                            "follows": 0,
                            "chat_timeline_shares": 1,
                            "set_ringtone": 0,
                            "set_status": 0,
                            "set_moments_cover": 0,
                        },
                    },
                ],
                "warnings": [],
            }
            rv = hq_client.post(
                VIDEO_UPLOAD_PATH,
                headers={"Authorization": f"Bearer {write_tok}", "Idempotency-Key": vid_batch_id},
                json=vid_payload,
            )
            self.assertEqual(rv.status_code, 201, rv.text)
            self.assertEqual(rv.json()["accepted_count"], 3)

            # 3. Upload cooperation batch with:
            # - sphShenzhenLegacy1 having manager_raw="" (from "-") -> MUST keep mapped_org="深圳" & views=95000 ([High-2])
            # - sphHebeiBrandNew (no stat batch yet!) -> MUST insert cleanly under PRAGMA foreign_keys=ON & keep followers_count=888 ([Blocker-1/2])
            # - sphHebeiDup02 named "同名老师" (colliding with departed Guangdong sphDepartedDup01) -> video must NOT leak to Hebei! ([High-5])
            coop_id_1 = str(uuid4())
            coop_payload_1 = {
                "schema_version": "1.0",
                "batch_id": coop_id_1,
                "platform": "wechat_channels",
                "source": "mcn_member_video_csv_export",
                "captured_at": "2026-12-22T03:50:00Z",
                "source_file_name": "视频合作作者数据.csv",
                "source_sha256": "c" * 64,
                "completeness": {
                    "is_full_roster": True,
                    "search_filter_empty": True,
                    "expiring_only_unchecked": True,
                    "total_rows": 3,
                    "unique_author_count": 3,
                    "verified_observed_count": 3,
                },
                "authors": [
                    {
                        "author_id": "sphShenzhenLegacy1",
                        "author_name": "深圳资深号",
                        "coop_start_date": "2025-06-01",
                        "coop_end_date": "2027-06-01",
                        "manager_raw": "",
                        "mapped_org": None,
                        "content_mgmt_authorized": True,
                        "comment_mgmt_authorized": True,
                        "is_verified": True,
                        "verification_type": "enterprise",
                    },
                    {
                        "author_id": "sphHebeiBrandNew",
                        "author_name": "河北今日新签号",
                        "coop_start_date": "2026-12-22",
                        "coop_end_date": "2027-01-10",
                        "manager_raw": "河北管理员2",
                        "mapped_org": "河北",
                        "content_mgmt_authorized": True,
                        "comment_mgmt_authorized": False,
                        "is_verified": True,
                        "verification_type": "personal",
                    },
                    {
                        "author_id": "sphHebeiDup02",
                        "author_name": "同名老师",
                        "coop_start_date": "2026-12-20",
                        "coop_end_date": "2028-12-20",
                        "manager_raw": "河北管理员2",
                        "mapped_org": "河北",
                        "content_mgmt_authorized": False,
                        "comment_mgmt_authorized": False,
                        "is_verified": False,
                        "verification_type": "none",
                    },
                ],
                "warnings": [],
            }
            rc1 = hq_client.post(
                COOP_UPLOAD_PATH,
                headers={"Authorization": f"Bearer {write_tok}", "Idempotency-Key": coop_id_1},
                json=coop_payload_1,
            )
            self.assertEqual(rc1.status_code, 201, rc1.text)
            cov1 = rc1.json()["coverage_summary"]
            # Departed sphDepartedDup01 excluded from authoritative coop roster -> mcn_total == 3! ([High-1])
            self.assertEqual(cov1["mcn_total"], 3)
            self.assertEqual(cov1["authorized_content_count"], 2)
            self.assertEqual(cov1["verified_count"], 2)
            self.assertEqual(cov1["expiring_30d_count"], 1)

            # Followers count 888 on Hebei brand-new account MUST NOT be overwritten with 0!
            hb_acc_after = hb_client.get(f"/api/v1/desk/publishing-accounts/{hb_acc['id']}").raise_for_status().json()["account"]
            self.assertEqual(hb_acc_after["followers_count"], 888)

            # Shenzhen author kept org="深圳" and views=95000 despite coop manager_raw=""
            sz_list = hq_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-authors?org=深圳").raise_for_status().json()
            self.assertEqual(sz_list["total"], 1)
            self.assertEqual(sz_list["items"][0]["views"], 95000)
            self.assertEqual(sz_list["items"][0]["verification_type"], "enterprise")

            # 4. Subsequent bare local CSV import (is_verified=null) MUST preserve existing verification_type! ([High-3])
            bare_coop_csv = (
                "\ufeff视频合作作者数据,,,,,\r\n说明,,,,,\r\n"
                "作者信息,作者ID,合作开始时间,合作结束时间,负责管理员,内容管理,评论管理\r\n"
                "深圳资深号,sphShenzhenLegacy1,2025.06.01,2027.06.01,-,已授权,已授权\r\n"
                "河北今日新签号,sphHebeiBrandNew,2026.12.22,2027.01.10,河北管理员2,已授权,未授权\r\n"
                "同名老师,sphHebeiDup02,2026.12.20,2028.12.20,河北管理员2,未授权,未授权\r\n"
            ).encode("utf-8")
            r_bare = hq_client.post(
                "/api/v1/desk/matrix-dashboard/wechat-mcn-import?filename=coop.csv",
                headers={"Origin": "https://lezhiliang.site", "Content-Type": "application/octet-stream"},
                content=bare_coop_csv,
            )
            self.assertEqual(r_bare.status_code, 201, r_bare.text)
            self.assertEqual(r_bare.json()["dataset_kind"], "cooperation")
            sz_after_bare = hq_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-authors?org=深圳").raise_for_status().json()["items"][0]
            self.assertTrue(sz_after_bare["is_verified"])
            self.assertEqual(sz_after_bare["verification_type"], "enterprise")

            # 5. Re-importing older T+1 stat batch (2026-12-21, missing sphHebeiBrandNew) MUST NOT shrink mcn_total below 3! ([High-1])
            stat_2 = make_csv_bytes([
                ["深圳资深号", "sphShenzhenLegacy1", "深圳管理员2", "3700", "130", "9", "99000", "520", "85", "1250", "790"],
            ])
            r_stat2 = hq_client.post(
                "/api/v1/desk/matrix-dashboard/wechat-mcn-import?range_type=30d&end_date=2026-12-21",
                headers={"Origin": "https://lezhiliang.site", "Content-Type": "application/octet-stream"},
                content=stat_2,
            )
            self.assertEqual(r_stat2.status_code, 201, r_stat2.text)
            self.assertEqual(r_stat2.json()["coverage_summary"]["mcn_total"], 3)

            # 6. Verify single-video RBAC: Hebei admin sees ONLY VidHebeiNew01 (NOT Shenzhen video, and NOT ambiguous duplicate-name video!)
            hb_vids = hb_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-videos").raise_for_status().json()
            self.assertEqual(hb_vids["total"], 1)
            self.assertEqual(hb_vids["items"][0]["video_id"], "export/VidHebeiNew01")
            self.assertEqual(hb_vids["items"][0]["shares"], 103)
            self.assertEqual(hb_vids["items"][0]["author_verification_type"], "personal")
            self.assertEqual(hb_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-videos?org=深圳").status_code, 403)

            hq_vids = hq_client.get("/api/v1/desk/matrix-dashboard/wechat-mcn-videos").raise_for_status().json()
            self.assertEqual(hq_vids["total"], 3)
            dup_item = next(x for x in hq_vids["items"] if x["video_id"] == "export/VidDupName03")
            self.assertIsNone(dup_item["author_id"])
            self.assertIn("同名作者", dup_item["author_match_conflict"] or "")

    def test_real_local_coop_4615_and_video_9939_csv_end_to_end_when_present(self):
        coop_path = Path("/Users/bob/Downloads/视频合作作者数据.csv")
        vid_path = Path("/Users/bob/Downloads/视频号机构主播直播单篇视频数据.csv")
        if not coop_path.exists() and not vid_path.exists():
            self.skipTest("No local real coop/video CSV samples present")

        with tempfile.TemporaryDirectory() as tmp:
            _, _, hq_client, _, _ = self._setup_clients(tmp)
            headers = {"Origin": "https://lezhiliang.site", "Content-Type": "application/octet-stream"}

            if coop_path.exists():
                rc = hq_client.post(
                    "/api/v1/desk/matrix-dashboard/wechat-mcn-import?filename=视频合作作者数据.csv",
                    headers=headers,
                    content=coop_path.read_bytes(),
                )
                self.assertEqual(rc.status_code, 201, rc.text)
                self.assertEqual(rc.json()["dataset_kind"], "cooperation")
                self.assertEqual(rc.json()["accepted_count"], 4615)

            if vid_path.exists():
                rv = hq_client.post(
                    "/api/v1/desk/matrix-dashboard/wechat-mcn-import?filename=视频号机构主播直播单篇视频数据.csv&range_type=30d&end_date=2026-12-21",
                    headers=headers,
                    content=vid_path.read_bytes(),
                )
                self.assertEqual(rv.status_code, 201, rv.text)
                self.assertEqual(rv.json()["dataset_kind"], "video_detail")
                self.assertEqual(rv.json()["accepted_count"], 9939)
                vsum = rv.json()["coverage_summary"]["video_summary"]
                self.assertEqual(vsum["video_count"], 9939)
                self.assertEqual(vsum["shares"], 332526)


if __name__ == "__main__":
    unittest.main()
