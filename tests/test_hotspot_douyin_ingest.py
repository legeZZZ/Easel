"""Synthetic integration tests: no live account data or external uploads."""
import copy
import tempfile
import unittest
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from fastapi.testclient import TestClient
from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.douyin_ingest import UPLOAD_PATH
from easel.trends.note_ingest import EXTENSION_ORIGIN, METRICS

UID = "1234567890123456789"
SEC = "MS4wLjABAAAAfixture123456"
NID = "7654321098765432101"
PRIVATE = "7654321098765432102"
UTC = "2026-12-13T08:00:00Z"


def payload(private=False):
    notes = [{"note_id": NID, "title": "合成抖音作品", "cover_url": None,
              "published_at": "2026-12-12T08:00:00Z", "published_text": "1797062400", "note_type": 2,
              "metrics": {**dict.fromkeys(METRICS), "views": 100, "likes": 0},
              "raw_metrics": dict.fromkeys(METRICS), "captured_at": UTC,
              "public_url": None, "link_status": "missing", "visibility": "unknown", "link_captured_at": None}]
    if private:
        notes.append({**copy.deepcopy(notes[0]), "note_id": PRIVATE, "title": "私密合成作品", "visibility": "owner_only"})
    return {"schema_version": "1.0", "batch_id": str(uuid4()), "platform": "douyin",
            "source": "creator_existing_page_response", "account_id": UID, "account_profile_id": SEC,
            "started_at": UTC, "finished_at": UTC,
            "scope": {"type": "loaded_page", "note_type": "current_filter", "published_from": None,
                      "published_to": None, "platform_notice": "当前页"},
            "completeness": {"rows_complete": False, "expected_total": None, "collected_total": len(notes),
                             "pages": [], "links_complete": False, "missing_link_ids": [n["note_id"] for n in notes],
                             "missing_field_ids": [], "owner_only_ids": [PRIVATE] if private else [],
                             "link_access_verified": False, "complete": False}, "notes": notes, "warnings": []}


class DouyinIngestTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "desk.sqlite3"
        self.desk = EditorialDesk(HotspotArchive(path))
        self.app = create_app(CloudSettings(path, token_hex(), token_hex(), team_owner_username="admin"), schedule=False)
        self.owner = TestClient(self.app, base_url="https://testserver")
        self.member = TestClient(self.app, base_url="https://testserver")
        self.anon = TestClient(self.app, base_url="https://testserver")
        for client in [self.owner, self.member, self.anon]:
            self.addCleanup(client.close)
        invite = self.desk.invite("admin", "测试运营", "admin")
        actor = self.owner.post("/api/v1/desk/activate", json={"code": invite["code"], "password": "Douyin test password 42!"}).json()
        invite = self.desk.invite("member", "测试成员", "agent", actor)
        self.member.post("/api/v1/desk/activate", json={"code": invite["code"], "password": "Douyin test password 42!"}).raise_for_status()
        self.account = self.owner.post("/api/v1/desk/publishing-accounts", json={
            "name": "测试抖音", "positioning": "内容测试", "platform": "douyin", "profile_url": f"https://www.douyin.com/user/{SEC}",
        }).raise_for_status().json()

    def upload(self, value, client=None, origin=EXTENSION_ORIGIN):
        return (client or self.owner).post(UPLOAD_PATH, json=value, headers={"Origin": origin, "Idempotency-Key": value["batch_id"]})

    def board(self, client):
        return client.get("/api/v1/desk/matrix-dashboard", params={"time_range": "custom", "start_date": "2026-12-01", "end_date": "2026-12-31"}).raise_for_status().json()

    def test_ingestion_idempotency_latest_and_privacy(self):
        first = payload(private=True)
        self.assertEqual(self.upload(first, self.anon).status_code, 401)
        self.assertEqual(self.upload(first, origin="https://testserver").status_code, 403)
        result = self.upload(first)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["accepted_count"], 2)
        self.assertEqual(self.upload(first).status_code, 200)
        changed = copy.deepcopy(first); changed["notes"][0]["metrics"]["views"] = 999
        self.assertEqual(self.upload(changed).status_code, 409)
        self.assertEqual(self.upload(first, self.member).status_code, 403)
        owner_works = self.board(self.owner)["by_content"]["items"]
        member_works = self.board(self.member)["by_content"]["items"]
        self.assertEqual(len(owner_works), 2)
        self.assertEqual([w["content_id"] for w in member_works], [NID])
        self.assertEqual(member_works[0]["source"], "douyin_plugin")
        older = payload(); older["notes"][0]["metrics"]["views"] = 1
        for k in ["started_at", "finished_at"]: older[k] = "2026-12-13T07:00:00Z"
        older["notes"][0]["captured_at"] = older["started_at"]
        self.assertEqual(self.upload(older).status_code, 201)
        self.assertEqual(self.board(self.member)["by_content"]["items"][0]["views"], 100)
        with self.desk.archive.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM desk_douyin_observations").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM desk_xhs_observations").fetchone()[0], 0)

    def test_reject_malformed_or_wrong_account(self):
        b = payload(); b["account_id"] = "bad"
        self.assertEqual(self.upload(b).status_code, 422)
        b = payload(); b["account_profile_id"] = "MS4wLjABAAAAother000000"; b["account_id"] = "999999"
        self.assertEqual(self.upload(b).status_code, 409)
        b = payload(); b["notes"][0]["metrics"]["views"] = -1
        self.assertEqual(self.upload(b).status_code, 422)
        b = payload(); b["notes"][0]["note_id"] = int(NID)
        self.assertEqual(self.upload(b).status_code, 422)
        b = payload(); b["notes"][0]["public_url"] = "https://evil.test/a"
        self.assertEqual(self.upload(b).status_code, 422)
        b = payload(); b["notes"].append(copy.deepcopy(b["notes"][0])); b["completeness"]["collected_total"] = 2
        self.assertEqual(self.upload(b).status_code, 422)

    def test_private_only_batch_not_visible_to_team(self):
        b = payload(); b["notes"][0]["visibility"] = "owner_only"; b["completeness"]["owner_only_ids"] = [NID]
        self.assertEqual(self.upload(b).status_code, 201)
        board = self.board(self.member)
        self.assertEqual(board["by_content"]["items"], [])
        with self.desk.archive.connect() as db:
            from easel.trends.douyin_ingest import matrix_rows
            self.assertEqual(matrix_rows(db, self.account["id"], False), ([], {NID}))

    def test_uid_binding_without_profile(self):
        self.owner.put(f'/api/v1/desk/publishing-accounts/{self.account["id"]}', json={
            **{k: self.account[k] for k in ["name", "positioning", "platform", "revision"]},
            "platform_account": UID, "profile_url": None, "active": True,
        }).raise_for_status()
        b = payload(); b["account_profile_id"] = None
        self.assertEqual(self.upload(b).status_code, 201)

    def test_import_dedup_and_private_work_link(self):
        b = payload(private=True)
        self.assertEqual(self.upload(b).status_code, 201)
        with self.desk.write() as db:
            for note in b["notes"]:
                db.execute("""
                    INSERT INTO desk_platform_contents(publishing_account_id,content_key,platform,content_type,
                        title,published_at,views,updated_at)
                    VALUES (?,?,'douyin','video',?,?,999,1)
                """, (self.account["id"], note["note_id"], note["title"], note["published_at"]))
        works = self.board(self.member)["by_content"]["items"]
        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]["views"], 100)
        self.assertEqual(works[0]["work_uid"], f"dy:{NID}")
        for nid, expected in [(PRIVATE, 403), (NID, 201)]:
            result = self.owner.post("/api/v1/desk/sparks", json={
                "kind": "work", "title": "合成关联测试", "platform": "抖音", "content_type": "视频",
                "linked_account_id": self.account["id"], "linked_work_uid": f"dy:{nid}",
            })
            self.assertEqual(result.status_code, expected, result.text)

    def test_account_detail_includes_old_posts_and_filters_private(self):
        path = f'/api/v1/desk/publishing-accounts/{self.account["id"]}/douyin-works'
        b = payload(private=True)
        prefix = "测" * 19 + "📚"
        b["notes"][0]["title"] = prefix + "历史标题"
        b["notes"][0]["published_at"] = "2020-01-01T00:00:00Z"
        self.assertEqual(self.upload(b).status_code, 201)
        self.assertEqual(self.owner.get(path).raise_for_status().json()["total"], 2)
        data = self.member.get(path).raise_for_status().json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["note_id"], NID)
        self.assertEqual(data["items"][0]["metrics"]["views"], 100)
        self.assertEqual(data["items"][0]["title"], prefix)
        self.assertNotIn(PRIVATE, str(data))
        self.assertEqual(self.anon.get(path).status_code, 401)

    def test_wrong_key_and_oversize_body(self):
        b = payload()
        result = self.owner.post(UPLOAD_PATH, json=b, headers={"Origin": EXTENSION_ORIGIN, "Idempotency-Key": str(uuid4())})
        self.assertEqual(result.status_code, 422)
        result = self.owner.post(UPLOAD_PATH, content=b" " * (2*1024*1024+1),
                                 headers={"Origin": EXTENSION_ORIGIN, "Idempotency-Key": str(uuid4())})
        self.assertEqual(result.status_code, 413)
