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
from easel.trends.channels_ingest import UPLOAD_PATH
from easel.trends.note_ingest import EXTENSION_ORIGIN, METRICS

UID = "v2_example@finder"
NID = "7654321098765432101"
PRIVATE = "7654321098765432102"
UTC = "2026-12-13T08:00:00Z"


def payload(private=False):
    notes = [{"note_id": NID, "title": "合成视频号作品", "cover_url": None, "recommends": 8,
              "published_at": "2026-12-12T08:00:00Z", "published_text": "1797062400", "note_type": 2,
              "metrics": {**dict.fromkeys(METRICS), "views": 100, "likes": 0},
              "raw_metrics": dict.fromkeys(METRICS), "captured_at": UTC,
              "public_url": None, "link_status": "missing", "visibility": "unknown", "link_captured_at": None}]
    if private:
        notes.append({**copy.deepcopy(notes[0]), "note_id": PRIVATE, "title": "私密合成作品", "visibility": "owner_only"})
    return {"schema_version": "1.0", "batch_id": str(uuid4()), "platform": "wechat_channels",
            "source": "creator_existing_page_response", "account_id": UID,
            "started_at": UTC, "finished_at": UTC,
            "scope": {"type": "loaded_page", "note_type": "current_filter", "published_from": None,
                      "published_to": None, "platform_notice": "当前页"},
            "completeness": {"rows_complete": False, "expected_total": None, "collected_total": len(notes),
                             "pages": [], "links_complete": False, "missing_link_ids": [n["note_id"] for n in notes],
                             "missing_field_ids": [], "owner_only_ids": [PRIVATE] if private else [],
                             "link_access_verified": False, "complete": False}, "notes": notes, "warnings": []}


class ChannelsIngestTest(unittest.TestCase):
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
        actor = self.owner.post("/api/v1/desk/activate", json={"code": invite["code"], "password": "Channels test password 42!"}).json()
        invite = self.desk.invite("member", "测试成员", "admin", actor)
        self.member.post("/api/v1/desk/activate", json={"code": invite["code"], "password": "Channels test password 42!"}).raise_for_status()
        self.account = self.owner.post("/api/v1/desk/publishing-accounts", json={
            "name": "测试视频号", "positioning": "内容测试", "platform": "wechat_channels", "platform_account": UID,
        }).raise_for_status().json()

    def upload(self, value, client=None, origin=EXTENSION_ORIGIN):
        return (client or self.owner).post(UPLOAD_PATH, json=value, headers={"Origin": origin, "Idempotency-Key": value["batch_id"]})

    def board(self, client):
        return client.get("/api/v1/desk/matrix-dashboard", params={"time_range": "custom", "start_date": "2026-12-01", "end_date": "2026-12-31"}).raise_for_status().json()

    def test_channels_batch_and_visibility(self):
        b = payload(private=True)
        b["notes"][0]["title"] = "视频号" * 12
        self.assertEqual(self.upload(b, self.anon).status_code, 401)
        self.assertEqual(self.upload(b, origin="https://testserver").status_code, 403)
        self.assertEqual(self.upload(b, self.member).status_code, 409)
        response = self.upload(b)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["accepted_count"], 2)
        self.assertEqual(self.upload(b).status_code, 200)
        self.assertEqual(self.upload(b, self.member).status_code, 403)
        changed = copy.deepcopy(b)
        changed["notes"][0]["recommends"] = 1
        self.assertEqual(self.upload(changed).status_code, 409)
        path = f'/api/v1/desk/publishing-accounts/{self.account["id"]}/channels-works'
        self.assertEqual(self.owner.get(path).raise_for_status().json()["total"], 2)
        data = self.member.get(path).raise_for_status().json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["metrics"]["recommends"], 8)
        self.assertEqual(data["items"][0]["title"], "视频号" * 12)
        self.assertEqual(self.owner.get(path.replace("channels-", "douyin-")).status_code, 404)
        rows = self.board(self.member)["by_content"]["items"]
        self.assertEqual([r["work_uid"] for r in rows], ["wx:" + NID])
        self.assertEqual(rows[0]["source"], "wechat_channels_plugin")
        self.assertEqual(rows[0]["recommends"], 8)
        self.assertEqual(rows[0]["likes"], 0)
        self.assertEqual(len(self.board(self.owner)["by_content"]["items"]), 2)

    def test_channels_rejects_wrong_account_and_malformed_data(self):
        self.assertEqual(self.upload(dict(payload(), account_id="unknown@finder")).status_code, 409)
        self.assertEqual(self.upload(dict(payload(), platform="douyin")).status_code, 422)
        bad = payload()
        bad["notes"][0]["recommends"] = -1
        self.assertEqual(self.upload(bad).status_code, 422)
        self.assertEqual(self.board(self.owner)["by_content"]["items"], [])
