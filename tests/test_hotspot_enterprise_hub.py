import io
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.note_ingest import EXTENSION_ORIGIN, METRICS, UPLOAD_PATH
from easel.trends.orgs import ORGANIZATIONS, sanitize_csv_cell
from easel.trends.spark_studio import fetch_safe_public_page_snippets

SHANGHAI = timezone(timedelta(hours=8))
XHS_PROFILE_SH = "a" * 24
NOTE_PUB = "1" * 24
NOTE_PRIV = "2" * 24


def build_xhs_note(note_id: str, profile_id: str, published_iso: str, captured_iso: str,
                   *, views=1200, impressions=10000, ctr=0.12, likes=80, comments=15,
                   favorites=45, shares=10, followers=6, note_type=1, visibility="unknown"):
    return {
        "note_id": note_id,
        "title": f"实测科普笔记-{note_id[:4]}",
        "cover_url": None,
        "published_at": published_iso,
        "published_text": "近期",
        "note_type": note_type,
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
        "public_url": f"https://www.xiaohongshu.com/user/profile/{profile_id}/{note_id}?xsec_token=secret_tok_123",
        "link_status": "captured",
        "visibility": visibility,
        "link_captured_at": captured_iso,
    }


def build_xhs_batch(notes: list[dict], profile_id: str, captured_iso: str):
    return {
        "schema_version": "1.0",
        "batch_id": str(uuid4()),
        "platform": "xiaohongshu",
        "source": "creator_data_analysis_dom_with_list_ids",
        "account_id": profile_id,
        "started_at": captured_iso,
        "finished_at": captured_iso,
        "scope": {
            "type": "all_platform_available",
            "note_type": "all",
            "published_from": "2026-06-01",
            "published_to": "2026-12-12",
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


def build_sample_xlsx_bytes(*, inject_xxe: bool = False, pub_date_str: str = "2026-12-10 12:30") -> bytes:
    """Build a minimal valid OOXML .xlsx testing sharedStrings (<rPh> stripping),
    styles.xml percentage detection (0.128 -> 12.8%), sparse <c r="F2"> coordinates, and inlineStr.
    """
    buf = io.BytesIO()
    doctype = '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>\n' if inject_xxe else ""
    workbook_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
{doctype}<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="作品数据" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""

    rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""

    # sharedStrings[0] has <rPh> phonetic furigana that MUST NOT corrupt header matching!
    shared_xml = """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="5" uniqueCount="5">
  <si><r><t>作品标题</t></r><rPh sb="0" eb="2"><t>ZUOPIN</t></rPh></si>
  <si><t>发布时间</t></si>
  <si><t>播放量</t></si>
  <si><t>完播率</t></si>
  <si><t>封面点击率</t></si>
</sst>"""

    # style index 0 = general, style index 1 = numFmtId 10 (0.00% built-in percentage!)
    styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <cellXfs count="2">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
    <xf numFmtId="10" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>
  </cellXfs>
</styleSheet>"""

    # Row 1: A1=作品标题, B1=发布时间, C1=播放量, D1=完播率, F1(sparse! skipping E1)=封面点击率, G1(inlineStr)=点赞量
    # Row 2: A2(inlineStr)=快手冬季心脑血管防护实拍, B2(inlineStr)=pub_date_str, C2=25000, D2(s="1" %)=0.128 (->12.8%), F2(inlineStr)="0.8%" (->0.8%), G2=640
    sheet_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="s"><v>1</v></c>
      <c r="C1" t="s"><v>2</v></c>
      <c r="D1" t="s"><v>3</v></c>
      <c r="F1" t="s"><v>4</v></c>
      <c r="G1" t="inlineStr"><is><t>点赞量</t></is></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>快手冬季心脑血管防护实拍</t></is></c>
      <c r="B2" t="inlineStr"><is><t>{pub_date_str}</t></is></c>
      <c r="C2"><v>25000</v></c>
      <c r="D2" s="1"><v>0.128</v></c>
      <c r="F2" t="inlineStr"><is><t>0.8%</t></is></c>
      <c r="G2"><v>640</v></c>
    </row>
  </sheetData>
</worksheet>"""

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


class EnterpriseHubIntegrationTests(unittest.TestCase):
    def test_sqlite_12_step_fk_safe_migration_preserves_child_fks_and_unlocks_kuaishou(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "legacy_fk.sqlite3"
            archive = HotspotArchive(db_path)
            desk = EditorialDesk(archive)

            # Simulate legacy 3-platform desk_publishing_accounts + active child FK rows BEFORE migration
            inv = desk.invite("legacy_admin", "老管理员", "admin")
            conn = sqlite3.connect(db_path, isolation_level=None)
            try:
                uid = conn.execute("SELECT id FROM desk_accounts WHERE username = 'legacy_admin'").fetchone()[0]
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.executescript("""
                    DROP TABLE IF EXISTS desk_publishing_accounts;
                    CREATE TABLE desk_publishing_accounts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_id INTEGER NOT NULL REFERENCES desk_accounts(id) ON DELETE CASCADE,
                        name TEXT NOT NULL,
                        platform TEXT NOT NULL CHECK(platform IN ('douyin', 'xiaohongshu', 'wechat_channels')),
                        platform_account TEXT NOT NULL DEFAULT '',
                        profile_url TEXT NOT NULL DEFAULT '',
                        positioning TEXT NOT NULL,
                        audience_json TEXT NOT NULL DEFAULT '[]',
                        active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                        revision INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    CREATE TABLE legacy_child_ref (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id INTEGER NOT NULL REFERENCES desk_publishing_accounts(id) ON DELETE CASCADE
                    );
                """)
                conn.execute("""
                    INSERT INTO desk_publishing_accounts(owner_id, name, platform, platform_account, positioning, created_at, updated_at)
                    VALUES (?, '存量小红书号', 'xiaohongshu', 'xhs_old', '存量定位', 1700000000, 1700000000)
                """, (uid,))
                conn.execute("INSERT INTO legacy_child_ref(account_id) VALUES (1)")
                conn.execute("PRAGMA foreign_keys = ON")
            finally:
                conn.close()

            # Boot create_app -> triggers 12-step FK-safe rebuild
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="legacy_admin")
            app = create_app(settings, schedule=False)
            with TestClient(app, base_url="https://testserver") as client:
                pw = "EnterpriseMigration42!"
                client.post("/api/v1/desk/activate", json={"code": inv["code"], "password": pw}).raise_for_status()
                ks = client.post("/api/v1/desk/publishing-accounts", json={
                    "name": "新增快手健康号",
                    "platform": "kuaishou",
                    "platform_account": "ks_health_01",
                    "positioning": "中老年慢病运动科普",
                    "org": "山东",
                    "followers_count": 8800,
                }).raise_for_status().json()
                self.assertEqual(ks["platform"], "kuaishou")
                self.assertEqual(ks["org"], "山东")
                self.assertEqual(ks["followers_count"], 8800)

            # Verify child table DDL was NEVER corrupted to desk_publishing_accounts_old and FK check is clean
            verify_conn = sqlite3.connect(db_path)
            try:
                child_sql = verify_conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='legacy_child_ref'"
                ).fetchone()[0]
                self.assertIn("desk_publishing_accounts", child_sql)
                self.assertNotIn("_old", child_sql)
                fk_violations = verify_conn.execute("PRAGMA foreign_key_check").fetchall()
                self.assertEqual(fk_violations, [])
            finally:
                verify_conn.close()

    def test_m1_m2_m3_end_to_end_org_isolation_privacy_import_sparks_handoff_and_insights(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "enterprise_hub.sqlite3"
            archive = HotspotArchive(db_path)
            desk = EditorialDesk(archive)
            settings = CloudSettings(db_path, token_hex(), token_hex(), team_owner_username="hq_admin")
            app = create_app(settings, schedule=False)
            pw = "EnterpriseHubTest2026!"
            base = "/api/v1/desk"

            now_dt = datetime.now(SHANGHAI)
            recent_iso = (now_dt - timedelta(days=1)).replace(microsecond=0).isoformat()
            recent_str = (now_dt - timedelta(days=1)).strftime("%Y-%m-%d %H:%M")

            with (TestClient(app, base_url="https://testserver") as hq_client,
                  TestClient(app, base_url="https://testserver") as sh_client,
                  TestClient(app, base_url="https://testserver") as bj_client):

                # 1. Static HTML & Zero External CDN contract
                html = hq_client.get("/").raise_for_status().text
                for expected_id in (
                    'id="matrix-dashboard"',
                    'id="spark-studio"',
                    'id="platform-insights"',
                    'id="accounts-overview"',
                    'id="hotspot-dispatch"',
                    '沪ICP备2026064807号-1',
                ):
                    self.assertIn(expected_id, html)
                for banned_cdn in ("fonts.googleapis.com", "cdn.tailwindcss.com", "unpkg.com", "jsdelivr"):
                    self.assertNotIn(banned_cdn, html)
                self.assertEqual(hq_client.get("/static/enterprise-hub.js").status_code, 200)
                self.assertEqual(hq_client.get("/static/enterprise-hub.css").status_code, 200)

                # 2. Invite & Activate HQ Admin, Shanghai Agent, Beijing Editor
                hq_inv = desk.invite("hq_admin", "总部总控", "admin", org="总部")
                hq_actor = hq_client.post(f"{base}/activate", json={"code": hq_inv["code"], "password": pw}).raise_for_status().json()

                sh_inv = desk.invite("sh_agent", "上海主理人", "admin", hq_actor, org="上海")
                sh_client.post(f"{base}/activate", json={"code": sh_inv["code"], "password": pw}).raise_for_status()

                bj_inv = desk.invite("bj_editor", "北京运营", "admin", hq_actor, org="北京")
                bj_client.post(f"{base}/activate", json={"code": bj_inv["code"], "password": pw}).raise_for_status()

                # 3. Register 4-platform accounts across orgs (including formula-injection name check)
                sh_xhs = sh_client.post(f"{base}/publishing-accounts", json={
                    "name": "上海小柏健康号",
                    "platform": "xiaohongshu",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{XHS_PROFILE_SH}",
                    "positioning": "家庭常见症状就医避坑清单",
                    "org": "北京",  # Non-HQ user trying to spoof org="北京" must be forced to their own org="上海"!
                    "followers_count": 5000,
                }).raise_for_status().json()
                self.assertEqual(sh_xhs["org"], "上海")

                sh_dy = sh_client.post(f"{base}/publishing-accounts", json={
                    "name": "=CMD|' /C calc'!A0上海抖音号",
                    "platform": "douyin",
                    "platform_account": "dy_sh_01",
                    "positioning": "职场急救与体检报告解读视频",
                    "followers_count": 12000,
                }).raise_for_status().json()

                bj_wx = bj_client.post(f"{base}/publishing-accounts", json={
                    "name": "北京视频号健康讲堂",
                    "platform": "wechat_channels",
                    "platform_account": "wx_bj_01",
                    "positioning": "三甲养老与医保新政解读",
                    "followers_count": 20000,
                }).raise_for_status().json()
                self.assertEqual(bj_wx["org"], "北京")

                hq_ks = hq_client.post(f"{base}/publishing-accounts", json={
                    "name": "总部快手银发科普",
                    "platform": "kuaishou",
                    "platform_account": "ks_hq_01",
                    "positioning": "父母慢病居家护理实拍",
                    "org": "总部",
                    "followers_count": 15000,
                }).raise_for_status().json()

                # 4. Ingest XHS public note + owner_only private note
                pub_note = build_xhs_note(NOTE_PUB, XHS_PROFILE_SH, recent_iso, recent_iso, views=3200, impressions=20000, ctr=0.16, followers=18)
                priv_note = build_xhs_note(NOTE_PRIV, XHS_PROFILE_SH, recent_iso, recent_iso, views=999999, impressions=999999, visibility="owner_only")
                xhs_batch = build_xhs_batch([pub_note, priv_note], XHS_PROFILE_SH, recent_iso)
                sh_client.post(
                    UPLOAD_PATH,
                    json=xhs_batch,
                    headers={"Origin": EXTENSION_ORIGIN, "Idempotency-Key": xhs_batch["batch_id"]},
                ).raise_for_status()

                # 5. Stream-import GB18030 CSV onto Shanghai Douyin account + XLSX onto HQ Kuaishou account
                dy_csv_gbk = (
                    "作品名称,发布时间,播放量,完播率,5s完播率,平均播放时长,点赞量,评论量,收藏量,分享量,涨粉量\n"
                    f"体检报告3个高危箭头别硬扛,{recent_str},1.5万,42.5%,68.0%,01:12,520,86,310,95,42\n"
                ).encode("gb18030")
                imp_dy = sh_client.post(
                    f"{base}/matrix-dashboard/import?publishing_account_id={sh_dy['id']}&filename=douyin.csv&followers_count=12100",
                    content=dy_csv_gbk,
                    headers={"Content-Type": "application/octet-stream"},
                ).raise_for_status().json()
                self.assertEqual(imp_dy["imported_count"], 1)

                # Malicious XXE .xlsx MUST be rejected with 400
                bad_xlsx = build_sample_xlsx_bytes(inject_xxe=True, pub_date_str=recent_str)
                xxe_resp = hq_client.post(
                    f"{base}/matrix-dashboard/import?publishing_account_id={hq_ks['id']}&filename=evil.xlsx",
                    content=bad_xlsx,
                    headers={"Content-Type": "application/octet-stream"},
                )
                self.assertEqual(xxe_resp.status_code, 400)

                # Valid sparse/<rPh>/styles% .xlsx import
                good_xlsx = build_sample_xlsx_bytes(inject_xxe=False, pub_date_str=recent_str)
                imp_ks = hq_client.post(
                    f"{base}/matrix-dashboard/import?publishing_account_id={hq_ks['id']}&filename=ks.xlsx",
                    content=good_xlsx,
                    headers={"Content-Type": "application/octet-stream"},
                ).raise_for_status().json()
                self.assertEqual(imp_ks["imported_count"], 1)

                # Also test XHS report deduplication against plugin note (same title & minute -> must not double count!)
                xhs_dup_csv = (
                    "笔记标题,发布时间,观看量,点赞量\n"
                    f"实测科普笔记-{NOTE_PUB[:4]},{recent_iso[:16].replace('T', ' ')},3200,80\n"
                ).encode("utf-8")
                sh_client.post(
                    f"{base}/matrix-dashboard/import?publishing_account_id={sh_xhs['id']}&filename=xhs_dup.csv",
                    content=xhs_dup_csv,
                    headers={"Content-Type": "application/octet-stream"},
                ).raise_for_status()

                # 6. Verify Org Isolation & Privacy Redlines on Matrix Dashboard
                # Shanghai client explicitly requesting ?org=北京 gets strict 403, and ?org=all is locked to 上海!
                self.assertEqual(sh_client.get(f"{base}/matrix-dashboard?time_range=30d&org=北京").status_code, 403)
                sh_board = sh_client.get(f"{base}/matrix-dashboard?time_range=30d&org=all").raise_for_status().json()
                self.assertEqual(sh_board["scope"]["effective_org"], "上海")
                self.assertFalse(sh_board["scope"]["is_hq"])
                self.assertEqual({a["org"] for a in sh_board["by_account"]}, {"上海"})
                # Owner sees both public (3200) and private (999999) XHS notes + Douyin (15000)
                self.assertEqual(sh_board["macro"]["views"], 3200 + 999999 + 15000)

                # Cross-org write/read blocks
                self.assertEqual(sh_client.get(f"{base}/matrix-dashboard?account_id={bj_wx['id']}").status_code, 404)
                self.assertEqual(
                    sh_client.patch(f"{base}/matrix-dashboard/accounts/{bj_wx['id']}/meta", json={"followers_count": 1}).status_code,
                    403,
                )
                self.assertEqual(
                    sh_client.patch(f"{base}/matrix-dashboard/accounts/{sh_xhs['id']}/meta", json={"org": "北京"}).status_code,
                    403,
                )

                # HQ Admin sees all 4 accounts across orgs, NEVER sees owner_only=1 note (999999) or xsec_token!
                hq_board = hq_client.get(f"{base}/matrix-dashboard?time_range=30d").raise_for_status().json()
                self.assertTrue(hq_board["scope"]["is_hq"])
                self.assertEqual(hq_board["macro"]["total_accounts"], 4)
                # Total views for HQ = 3200 (XHS pub, deduplicated!) + 15000 (Douyin 1.5万) + 25000 (Kuaishou xlsx) = 43200
                self.assertEqual(hq_board["macro"]["views"], 43200)
                for w in hq_board["by_content"]["items"]:
                    self.assertNotIn("secret_tok_123", w.get("public_url") or "")
                    if w["platform"] == "kuaishou":
                        self.assertAlmostEqual(w["completion_rate_pct"], 12.8, places=1)
                        self.assertAlmostEqual(w["ctr_pct"], 0.8, places=1)

                # Follower snapshot delta across 2 days on HQ Kuaishou account
                day1 = (now_dt.date() - timedelta(days=5)).isoformat()
                day2 = now_dt.date().isoformat()
                hq_client.patch(
                    f"{base}/matrix-dashboard/accounts/{hq_ks['id']}/meta",
                    json={"followers_count": 15000, "observed_day": day1},
                ).raise_for_status()
                hq_client.patch(
                    f"{base}/matrix-dashboard/accounts/{hq_ks['id']}/meta",
                    json={"followers_count": 15320, "observed_day": day2},
                ).raise_for_status()
                ks_diag = hq_client.get(f"{base}/matrix-dashboard?time_range=30d&account_id={hq_ks['id']}").raise_for_status().json()
                self.assertEqual(ks_diag["single_account"]["account"]["net_fans"], 320)

                # Export sanitization & owner_only protection
                exp = hq_client.get(f"{base}/matrix-dashboard/export?time_range=30d").raise_for_status().json()
                self.assertNotIn("999999", exp["briefing_text"])
                self.assertIn("'=CMD|", exp["csv_content"])

                # 7. M2 Spark Studio: SSRF check, GLM parse, custom tags, private-work link guard, handoff
                self.assertEqual(fetch_safe_public_page_snippets("http://www.xiaohongshu.com/explore/123"), [])
                self.assertEqual(fetch_safe_public_page_snippets("https://127.0.0.1/admin"), [])
                self.assertEqual(fetch_safe_public_page_snippets("https://evil.example.com/post"), [])

                with (patch("easel.trends.spark_studio.llm_config", return_value={"api_key": "k", "base_url": "u", "model": "glm-4.7"}),
                      patch("easel.trends.spark_studio.call_llm_json", return_value=({
                          "title": "体检报告3个指标异常先别慌",
                          "content_type": "视频",
                          "metrics": {"m1": "12w", "m2": "4200", "m3": "", "m4": "680"},
                          "strengths": "前3秒直接亮体检单红字箭头",
                          "viral_reason": "打中职场人体检后不敢看报告的普遍焦虑",
                          "takeaway": "开头第1句直接给判断标准",
                      }, "glm-4.7"))):
                    parsed_sp = sh_client.post(f"{base}/sparks/parse", json={
                        "raw_text": "7.42 复制打开抖音看看【体检报告3个指标异常先别慌】点赞4200 评论680",
                        "platform": "抖音",
                    }).raise_for_status().json()
                    self.assertEqual(parsed_sp["parse_status"], "ai_extracted")
                    self.assertEqual(parsed_sp["title"], "体检报告3个指标异常先别慌")

                # Custom tag persistence
                sh_client.post(f"{base}/sparks/tags", json={"category": "hooks", "tag": "门诊真实对话感"}).raise_for_status()

                # Blocking owner_only=1 note from binding to shared Spark
                priv_bind_resp = sh_client.post(f"{base}/sparks", json={
                    "kind": "work",
                    "title": "试图绑定私密笔记",
                    "platform": "小红书",
                    "content_type": "图文",
                    "strengths": "测试",
                    "linked_account_id": sh_xhs["id"],
                    "linked_work_uid": f"xhs:{NOTE_PRIV}",
                })
                self.assertEqual(priv_bind_resp.status_code, 403)

                # Create valid Idea Spark, vote, comment, bind public work, and handoff to Creator Desk
                created_spark = sh_client.post(f"{base}/sparks", json={
                    "kind": "idea",
                    "title": "父母体检单上哪3项写着异常其实不用治",
                    "platform": "小红书",
                    "content_type": "图文",
                    "format": "高信息密度图文卡",
                    "directions": ["避坑指南 / 风险排查"],
                    "hooks": ["门诊真实对话感"],
                    "description": "首图放一张老花镜压着的体检单，列出窦性心律不齐、轻度骨质增生等常见生理性变化。",
                }).raise_for_status().json()

                vote_res = hq_client.post(f"{base}/sparks/{created_spark['id']}/vote").raise_for_status().json()
                self.assertEqual(vote_res["votes"], 2)

                hq_client.post(f"{base}/sparks/{created_spark['id']}/comments", json={
                    "body": "非常适合小柏和阿衡分别从家属视角与慢病视角切入！",
                }).raise_for_status()

                # Handoff Spark to Creator Desk -> must create choice & draft and pass GET /desk/overview cleanly!
                handoff = sh_client.post(f"{base}/sparks/{created_spark['id']}/handoff", json={
                    "publishing_account_id": sh_xhs["id"],
                    "content_type": "image_text",
                    "kind": "monologue",
                }).raise_for_status().json()
                self.assertGreater(handoff["choice_id"], 0)
                self.assertGreater(handoff["draft_id"], 0)

                desk_ov = sh_client.get(f"{base}/choices?track=health").raise_for_status().json()
                choice_ids = [c["id"] for c in desk_ov["items"]]
                self.assertIn(handoff["choice_id"], choice_ids)
                sh_client.post(f"{base}/choices/{handoff['choice_id']}/drafts", json={"kind": "series"}).raise_for_status()

                # Bind public XHS work to the spark to complete full L1->L5 attribution closed loop!
                sh_client.put(f"{base}/sparks/{created_spark['id']}", json={
                    "linked_account_id": sh_xhs["id"],
                    "linked_work_uid": f"xhs:{NOTE_PUB}",
                    "status": "已产出验证",
                }).raise_for_status()

                sparks_list = hq_client.get(f"{base}/sparks").raise_for_status().json()
                self.assertIn("门诊真实对话感", sparks_list["tag_options"]["hooks"])
                matched_sp = next(s for s in sparks_list["items"] if s["id"] == created_spark["id"])
                self.assertEqual(matched_sp["linked_work"]["views"], 3200)

                # 8. M3 Platform Insights: Monotonic Funnel, Hourly Sources Health & Org Scope
                with desk.write() as db:
                    snap_id = int(now_dt.timestamp()) // 3600 * 3600
                    db.execute("INSERT OR IGNORE INTO hourly_runs(id, started_at, completed_at) VALUES (?, ?, ?)", (snap_id, snap_id, snap_id + 2))
                    db.execute("""
                        INSERT OR IGNORE INTO hourly_sources(snapshot_id, platform, label, provider, board_url, status, time_basis, item_count)
                        VALUES (?, 'weibo', '微博', 'NewsNow', 'https://s.weibo.com', 'fresh', 'realtime', 30)
                    """, (snap_id,))
                hq_insights = hq_client.get(f"{base}/platform-insights?period=30d").raise_for_status().json()
                steps = [s["count"] for s in hq_insights["funnel"]["steps"]]
                self.assertEqual(len(steps), 5)
                self.assertTrue(steps[0] >= steps[1] >= steps[2] >= steps[3] >= steps[4], f"Non-monotonic funnel: {steps}")
                self.assertGreaterEqual(steps[4], 1)

                self.assertEqual(sh_client.get(f"{base}/platform-insights?period=30d&org=北京").status_code, 403)
                sh_insights = sh_client.get(f"{base}/platform-insights?period=30d&org=all").raise_for_status().json()
                self.assertEqual(sh_insights["scope"]["effective_org"], "上海")

                # 9. Adversarial Review Regression Assertions (Blockers / Highs / Mediums)
                # Blocker-1: all <select name="org"> dropdowns in index.html match ORGANIZATIONS (incl. 深圳) 1-to-1
                import re
                self.assertIn("深圳", ORGANIZATIONS)
                org_select_matches = re.findall(r'<select name="org">([\s\S]*?)</select>', html)
                self.assertGreaterEqual(len(org_select_matches), 4)
                for select_inner in org_select_matches:
                    html_orgs = tuple(re.findall(r'<option value="([^"]+)">', select_inner))
                    self.assertEqual(html_orgs, ORGANIZATIONS)
                sz_acc = hq_client.post(f"{base}/publishing-accounts", json={
                    "platform": "xiaohongshu",
                    "name": "深圳健康科普号",
                    "platform_account": "sz_health_01",
                    "positioning": "深圳机构家庭医疗保障科普",
                    "org": "深圳",
                }).raise_for_status().json()
                self.assertEqual(sz_acc["org"], "深圳")
                sz_filtered = hq_client.get(f"{base}/matrix-dashboard?time_range=30d&org=深圳").raise_for_status().json()
                self.assertEqual(sz_filtered["scope"]["effective_org"], "深圳")
                self.assertEqual([a["name"] for a in sz_filtered["by_account"]], ["深圳健康科普号"])

                # Blocker-2: note_ingest cross-org IDOR blocked (Beijing editor cannot read Shanghai XHS notes/trends/observations)
                self.assertEqual(bj_client.get(f"{base}/publishing-accounts/{sh_xhs['id']}/notes").status_code, 404)
                self.assertEqual(bj_client.get(f"{base}/publishing-accounts/{sh_xhs['id']}/sync-trend").status_code, 404)
                self.assertEqual(
                    bj_client.get(f"{base}/publishing-accounts/{sh_xhs['id']}/notes/{NOTE_PUB}/observations").status_code,
                    404,
                )

                # High-1: javascript: source_url rejected (422), xsec_token stripped, owner_only=1 never matched in /sparks/parse
                js_xss_resp = sh_client.post(f"{base}/sparks", json={
                    "kind": "work",
                    "title": "恶意脚本链接测试",
                    "platform": "小红书",
                    "content_type": "图文",
                    "source_url": "javascript:alert(1)",
                    "strengths": "测试",
                })
                self.assertEqual(js_xss_resp.status_code, 422)

                tok_spark = sh_client.post(f"{base}/sparks", json={
                    "kind": "work",
                    "title": "正常链接自动剥离token",
                    "platform": "小红书",
                    "content_type": "图文",
                    "source_url": f"https://www.xiaohongshu.com/explore/{NOTE_PUB}?xsec_token=secret_tok_123&xsec_source=pc",
                    "strengths": "测试",
                }).raise_for_status().json()
                listed_tok_sp = next(
                    s for s in hq_client.get(f"{base}/sparks").raise_for_status().json()["items"]
                    if s["id"] == tok_spark["id"]
                )
                self.assertNotIn("xsec_token", listed_tok_sp["source_url"])

                priv_parse = sh_client.post(f"{base}/sparks/parse", json={
                    "url": f"https://www.xiaohongshu.com/user/profile/{XHS_PROFILE_SH}/{NOTE_PRIV}?xsec_token=secret_tok_123",
                    "platform": "小红书",
                }).raise_for_status().json()
                self.assertNotEqual(priv_parse["parse_status"], "own_synced")
                self.assertNotIn("secret_tok_123", priv_parse["source_url"])

                # High-2: Beijing editor cannot edit/delete Shanghai spark or edit Shanghai Creator Desk draft
                self.assertEqual(
                    bj_client.put(f"{base}/sparks/{created_spark['id']}", json={"status": "待采用"}).status_code,
                    403,
                )
                self.assertEqual(bj_client.delete(f"{base}/sparks/{created_spark['id']}").status_code, 403)
                bj_choices = bj_client.get(f"{base}/choices?track=health").raise_for_status().json()["items"]
                self.assertNotIn(handoff["choice_id"], [c["id"] for c in bj_choices])
                self.assertEqual(
                    bj_client.put(
                        f"{base}/drafts/{handoff['draft_id']}",
                        json={"body": "跨省越权篡改", "revision": 1700000000.0},
                    ).status_code,
                    404,
                )

                # High-3: NaN / Inf / 1e500 CSV & legacy .xls return clean 200/400 without 500 crash
                nan_csv = (
                    "作品名称,发布时间,播放量,完播率,平均播放时长\n"
                    f"边界数值测试,{recent_str},inf,NaN,1e500\n"
                ).encode("utf-8")
                nan_res = sh_client.post(
                    f"{base}/matrix-dashboard/import?publishing_account_id={sh_dy['id']}&filename=nan.csv",
                    content=nan_csv,
                    headers={"Content-Type": "application/octet-stream"},
                )
                self.assertEqual(nan_res.status_code, 200)

                xls_res = sh_client.post(
                    f"{base}/matrix-dashboard/import?publishing_account_id={sh_dy['id']}&filename=legacy.xls",
                    content=b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1fake_ole2",
                    headers={"Content-Type": "application/octet-stream"},
                )
                self.assertEqual(xls_res.status_code, 400)

                # Medium-1: login-report includes accurate org per member
                lr = hq_client.get(f"{base}/login-report?days=7").raise_for_status().json()
                org_by_user = {it["username"]: it["org"] for it in lr["items"]}
                self.assertEqual(org_by_user["sh_agent"], "上海")
                self.assertEqual(org_by_user["bj_editor"], "北京")

                # Low-2a: multiline leading newline formula sanitization
                self.assertTrue(str(sanitize_csv_cell("\n=CMD|' /C calc'!A0")).startswith("'"))


if __name__ == "__main__":
    unittest.main()
