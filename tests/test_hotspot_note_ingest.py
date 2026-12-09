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
from easel.trends.note_ingest import EXTENSION_ORIGIN, METRICS, UPLOAD_PATH

SOURCE = "b" * 24
NOTE = "a" * 24
PRIVATE = "e" * 24
UTC = "2026-12-03T08:00:00Z"
LATER = "2026-12-03T08:01:00Z"


def note(note_id, views, time=UTC, visibility="unknown"):
    return {
        "note_id": note_id, "title": "合成样例", "cover_url": None,
        "published_at": "2026-12-01T07:00:00Z", "published_text": "12-01", "note_type": 1,
        "metrics": {**dict.fromkeys(METRICS), "views": views, "likes": 0},
        "raw_metrics": dict.fromkeys(METRICS), "captured_at": time,
        "public_url": f"https://www.xiaohongshu.com/user/profile/{SOURCE}/{note_id}?xsec_token=fixture",
        "link_status": "captured", "visibility": visibility, "link_captured_at": LATER,
    }


def batch(notes, source=SOURCE):
    return {
        "schema_version": "1.0", "batch_id": str(uuid4()), "platform": "xiaohongshu",
        "source": "creator_existing_page_response", "account_id": source,
        "started_at": UTC, "finished_at": LATER,
        "scope": {"type": "loaded_page", "note_type": "current_filter", "published_from": "2026-06-03",
                  "published_to": "2026-12-03", "platform_notice": "合成样例"},
        "completeness": {"rows_complete": False, "expected_total": 3, "collected_total": len(notes), "pages": [],
                         "links_complete": True, "missing_link_ids": [],
                         "missing_field_ids": [n["note_id"] for n in notes],
                         "owner_only_ids": [n["note_id"] for n in notes if n["visibility"] == "owner_only"],
                         "link_access_verified": False, "complete": False},
        "notes": notes, "warnings": [],
    }


class XhsNotesTest(unittest.TestCase):
    def test_session_upload_retry_observations_privacy_and_exact_attribution(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "desk.sqlite3"
            archive = HotspotArchive(path)
            desk = EditorialDesk(archive)
            settings = CloudSettings(path, token_hex(), token_hex(), team_owner_username="admin")
            app = create_app(settings, schedule=False)
            password = "Note ingestion test 42!"
            base = "/api/v1/desk"
            with (TestClient(app, base_url="https://testserver") as owner,
                  TestClient(app, base_url="https://testserver") as member,
                  TestClient(app, base_url="https://testserver") as extension):
                invite = desk.invite("admin", "测试运营", "admin")
                actor = owner.post(f"{base}/activate", json={"code": invite["code"], "password": password}).json()
                invite = desk.invite("member", "测试成员", "agent", actor)
                member.post(f"{base}/activate", json={"code": invite["code"], "password": password}).raise_for_status()
                account = owner.post(f"{base}/publishing-accounts", json={
                    "name": "测试账号", "positioning": "内容测试", "platform": "xiaohongshu",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{SOURCE}",
                }).raise_for_status().json()
                account_path = f"{base}/publishing-accounts/{account['id']}"
                def upload(payload, client=owner, origin=EXTENSION_ORIGIN):
                    return client.post(UPLOAD_PATH, json=payload, headers={
                        "Idempotency-Key": payload["batch_id"], "Origin": origin,
                    })

                initial = batch([note(NOTE, 10), note(PRIVATE, 3, visibility="owner_only")])
                self.assertEqual(upload(initial, extension).status_code, 401)
                self.assertEqual(upload(initial, origin="https://testserver").status_code, 403)
                saved = upload(initial)
                self.assertEqual(saved.status_code, 201, saved.text)
                self.assertEqual(saved.json()["accepted_count"], 2)
                self.assertEqual(upload(initial).status_code, 200)
                changed = copy.deepcopy(initial)
                changed["notes"][0]["metrics"]["views"] = 11
                self.assertEqual(upload(changed).status_code, 409)
                misplaced = batch([], source="c" * 24)
                self.assertEqual(upload(misplaced).status_code, 409)
                self.assertEqual(upload(initial, member).status_code, 403)
                later = batch([note(NOTE, 20, LATER)])
                self.assertEqual(upload(later).status_code, 201)
                self.assertEqual(upload(batch([note(NOTE, 1, "2026-12-03T07:59:00Z")])).status_code, 201)

                choice = desk.choose(actor, {"topic_id": 12, "track": "health", "direction": "healthy_living",
                    "topic_title": "合成热点", "option_id": "grok:case:2", "angle": "合成切入点",
                    "run_id": "case", "result_index": 2}, True)
                draft = desk.save_draft(actor, choice["id"], "monologue", "合成草稿", "template", [])
                publication = desk.publish(actor, draft, {"platform": "小红书", "channel": "测试账号",
                    "url": f"https://www.xiaohongshu.com/explore/{NOTE}?xsec_token=other",
                    "published_at": UTC, "promotion": "organic"})
                team_notes = member.get(f"{account_path}/notes").raise_for_status().json()["items"]
                self.assertEqual([item["note_id"] for item in team_notes], [NOTE])
                latest = team_notes[0]
                self.assertEqual((latest["metrics"]["views"], latest["metrics"]["likes"], latest["metrics"]["shares"]),
                                 (20, 0, None))
                self.assertEqual(latest["observation_count"], 3)
                self.assertEqual(latest["attribution"]["id"], publication)
                self.assertEqual(latest["attribution"]["result_index"], 2)
                self.assertIsNone(latest["public_url"])
                self.assertEqual(latest["attribution"]["angle"], "合成切入点")
                self.assertEqual(latest["attribution"]["promotion"], "organic")
                self.assertTrue(latest["received_at"].endswith("+00:00"))
                self.assertEqual(member.get(f"{account_path}/notes/{PRIVATE}/observations").status_code, 404)
                history = owner.get(f"{account_path}/notes/{NOTE}/observations").raise_for_status().json()["items"]
                self.assertEqual([item["views"] for item in history], [20, 10, 1])
                history_by_sync = owner.get(f"{account_path}/notes/{NOTE}/observations?order=sync").raise_for_status().json()["items"]
                self.assertEqual([item["views"] for item in history_by_sync], [1, 20, 10])
                profile = member.get(account_path).raise_for_status().json()
                self.assertEqual(profile["account"]["id"], account["id"])
                self.assertFalse(profile["is_owner"])
                owner_trend = owner.get(f"{account_path}/sync-trend").raise_for_status().json()
                team_trend = member.get(f"{account_path}/sync-trend").raise_for_status().json()
                self.assertEqual(owner_trend["summary"]["note_count"], 2)
                self.assertEqual(team_trend["summary"]["note_count"], 1)
                self.assertEqual(owner_trend["summary"]["sync_count"], 3)
                self.assertEqual([item["metrics"]["views"] for item in owner_trend["items"]], [1, 20, 13])
                self.assertEqual([item["metrics"]["views"] for item in team_trend["items"]], [1, 20, 10])
                self.assertEqual(len({item["sample_key"] for item in team_trend["items"]}), 1)
                self.assertNotEqual(owner_trend["items"][0]["sample_key"], owner_trend["items"][-1]["sample_key"])
                self.assertIsNone(team_trend["items"][0]["metrics"]["shares"])
                owner.post(f"{base}/logout").raise_for_status()
                self.assertEqual(upload(initial).status_code, 401)
