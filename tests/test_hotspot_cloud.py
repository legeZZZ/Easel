import tempfile
import time
import unittest
from pathlib import Path
from secrets import token_hex

from fastapi.testclient import TestClient

from easel.trends.archive import HOUR, HotspotArchive, hour_id, iso
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.monitor import MonitorSource, TrendMonitor, monitor_snapshot
from easel.trends.protocol import validate_payload
from easel.trends.sources import Source


class HotspotCloudTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "archive.db"
        self.archive = HotspotArchive(self.path)
        self.board = MonitorSource(Source("baidu", "百度热搜", "rss", True, 10, 120, 3600, {}), "collected")
        self.monitor = TrendMonitor(self.path, [self.board], {})
        self.bucket = hour_id(time.time())

    def seed(self, moment, rank=None, error=None, *, items=None):
        if error:
            self.monitor.record(self.board, None, error, observed=moment)
        else:
            if items is None:
                items = [{"id": "a", "title": "医疗险相关话题", "rank": rank}] if rank else []
            self.monitor.record(self.board, validate_payload({"version": 1, "fetched_at": iso(moment), "items": items}), observed=moment)
        self.assertTrue(self.archive.claim(moment))
        self.assertFalse(self.archive.claim(moment + 1))
        sources = monitor_snapshot(self.path, boards=[self.board], now=moment)["sources"]
        self.assertTrue(self.archive.save_snapshot(moment, moment + 2, sources))
        self.assertFalse(self.archive.save_snapshot(moment, moment + 3, sources))

    def test_trajectory_distinguishes_ranked_off_board_error_and_missed_hour(self):
        self.seed(self.bucket - 4 * HOUR + 10, 12)
        self.seed(self.bucket - 3 * HOUR + 10, 4)
        self.seed(self.bucket - 2 * HOUR + 10)
        self.seed(self.bucket + 10, error="timeout")
        data = self.archive.snapshots(5, now=self.bucket + 20)
        topic = data["snapshots"][-1]["platforms"][0]["items"][0]["topic_id"]
        points = self.archive.trajectory(topic, 5, now=self.bucket + 20)["series"][0]["points"]
        self.assertEqual([(p["rank"], p["status"]) for p in points],
                         [(12, "ranked"), (4, "ranked"), (None, "off_board"), (None, "missing"), (None, "error")])
        self.assertEqual(data["snapshots"][0]["platforms"][0]["items"], [])

    def test_dashboard_fallback_uses_earlier_board_outside_window_without_copying_ranks(self):
        initial, last_board, gap = (self.bucket - offset * HOUR for offset in (9, 8, 1))
        self.seed(initial + 1, error="timeout")
        self.seed(last_board + 1, 12)
        self.seed(gap + 1, error="timeout")
        self.seed(self.bucket + 1, 3)
        settings = CloudSettings(self.path, token_hex(), token_hex())
        read = {"Authorization": "Bearer " + settings.read_token}
        path = "/api/v1/hotspots"
        with TestClient(create_app(settings, schedule=False)) as client:
            snapshots = client.get(path, params={"hours": 6, "include_fallback": True}, headers=read).json()["snapshots"]
            fresh, failed = [snapshot["platforms"][0] for snapshot in snapshots]
            self.assertNotIn("last_success", fresh)
            self.assertEqual(failed["status"], "error")
            self.assertEqual(failed["items"], [])
            self.assertEqual(failed["last_success"], {"snapshot_id": last_board, "data_at": iso(last_board + 1),
                                                     "time_basis": "collected"})
            raw = client.get(path, params={"hours": 6}, headers=read).json()["snapshots"][1]["platforms"][0]
            self.assertNotIn("last_success", raw)
            oldest = client.get(path, params={"start": iso(initial), "end": iso(last_board), "include_fallback": True},
                                headers=read).json()["snapshots"][0]["platforms"][0]
            self.assertNotIn("last_success", oldest)
            topic = fresh["items"][0]["topic_id"]
            trajectory = client.get(f"/api/v1/topics/{topic}/trajectory?hours=10", headers=read).json()["series"][0]
            ranks = {point["snapshot_id"]: point["rank"] for point in trajectory["points"]}
            self.assertIsNone(ranks[gap])
            self.assertEqual(ranks[last_board], 12)

    def test_inference_api_round_trip_with_scoped_tokens_and_evidence(self):
        self.seed(self.bucket, 3)
        settings = CloudSettings(self.path, token_hex(), token_hex())
        read = {"Authorization": "Bearer " + settings.read_token}
        write = {"Authorization": "Bearer " + settings.write_token}
        with TestClient(create_app(settings, schedule=False)) as client:
            self.assertEqual(client.get("/api/v1/hotspots").status_code, 401)
            self.assertEqual(client.get("/api/v1/hotspots", headers=write).status_code, 401)
            data = client.get("/api/v1/hotspots", headers=read).json()
            self.assertEqual(data["window_hours"], 6)
            snapshot = data["snapshots"][0]
            markdown = client.get("/api/v1/hotspots?format=md", headers=read)
            self.assertTrue(markdown.headers["content-type"].startswith("text/markdown"))
            self.assertIn(f"**快照 ID** `{self.bucket}`", markdown.text)
            self.assertIn("**第 3 名** 医疗险相关话题", markdown.text)
            topic = snapshot["platforms"][0]["items"][0]["topic_id"]
            payload = {"run_id": "test-grok", "model": "grok", "snapshot_ids": [self.bucket], "results": [
                {"topic_id": topic, "direction": "health_insurance", "relevance": 0.8, "reason": "相关",
                 "angle": "核对保障条款", "evidence": [{"snapshot_id": self.bucket, "platform": "baidu", "rank": 3}]}]}
            self.assertEqual(client.post("/api/v1/inferences", json=payload, headers=read).status_code, 401)
            self.assertEqual(client.post("/api/v1/inferences", json=payload, headers=write).status_code, 201)
            self.assertEqual(client.post("/api/v1/inferences", json=payload, headers=write).status_code, 200)
            self.assertEqual(client.post("/api/v1/inferences", json={**payload, "summary": "冲突"}, headers=write).status_code, 409)
            payload["run_id"] = "wrong-evidence"
            payload["results"][0]["evidence"][0]["rank"] = 1
            self.assertEqual(client.post("/api/v1/inferences", json=payload, headers=write).status_code, 409)
            rows = client.get(f"/api/v1/inferences?snapshot_id={self.bucket}", headers=read).json()["runs"]
            self.assertEqual([row["run_id"] for row in rows], ["test-grok"])

    def test_event_window_and_topic_pagination_across_multiple_days(self):
        older, recent = self.bucket - 49 * HOUR, self.bucket - 2 * HOUR
        self.seed(older + 1, 16)
        self.seed(recent + 1, 7)
        self.seed(self.bucket + 1, 3)
        settings = CloudSettings(self.path, token_hex(), token_hex())
        auth = {"Authorization": "Bearer " + settings.read_token}
        with TestClient(create_app(settings, schedule=False)) as client:
            rolling = client.get("/api/v1/hotspots", params={"hours": 72}, headers=auth).json()
            self.assertEqual([row["id"] for row in rolling["snapshots"]], [self.bucket, recent, older])
            topic = rolling["snapshots"][0]["platforms"][0]["items"][0]["topic_id"]
            params = {"start": iso(older), "end": iso(self.bucket), "topic_id": topic, "limit": 1}
            first = client.get("/api/v1/hotspots", params=params, headers=auth).json()
            self.assertEqual([row["id"] for row in first["snapshots"]], [recent])
            self.assertEqual(first["next_before"], recent)
            second = client.get("/api/v1/hotspots", params={**params, "before": first["next_before"]}, headers=auth).json()
            self.assertEqual([row["id"] for row in second["snapshots"]], [older])
            self.assertIsNone(second["next_before"])
            markdown = client.get("/api/v1/hotspots", params={**params, "format": "md"}, headers=auth)
            self.assertEqual(markdown.headers["X-Next-Before"], str(recent))
            self.assertIn(f"before={recent}", markdown.text)
            points = client.get(f"/api/v1/topics/{topic}/trajectory", headers=auth,
                                params={"start": iso(older), "end": iso(self.bucket), "limit": 2}).json()
            self.assertEqual(points["window_hours"], 49)
            self.assertEqual(points["next_before"], recent)
            self.assertEqual([(p["snapshot_id"], p["rank"]) for p in points["series"][0]["points"]],
                             [(recent, 7), (recent + HOUR, None)])
            invalid = client.get("/api/v1/hotspots", params={**params, "hours": 48}, headers=auth)
            self.assertEqual(invalid.status_code, 422)
            no_timezone = client.get("/api/v1/hotspots", params={**params, "start": "2026-11-24T12:00:00"}, headers=auth)
            self.assertEqual(no_timezone.status_code, 422)

    def test_spotlight_requires_two_improvements_and_marks_each_angle_independently(self):
        self.seed(self.bucket - 2 * HOUR + 10, 18)
        self.seed(self.bucket - HOUR + 10, 9)
        self.seed(self.bucket + 10, 3)
        settings = CloudSettings(self.path, token_hex(), token_hex())
        read = {"Authorization": "Bearer " + settings.read_token}
        write = {"Authorization": "Bearer " + settings.write_token}
        with TestClient(create_app(settings, schedule=False)) as client:
            response = client.get(f"/api/v1/spotlight/{self.bucket}", headers=read).json()
            topic = response["topics"][0]
            self.assertEqual(topic["directions"], ["health_insurance"])
            self.assertEqual(topic["rising"], [{"platform": "baidu", "label": "百度热搜", "ranks": [18, 9, 3]}])
            self.assertEqual(client.get(f"/api/v1/spotlight/{self.bucket - HOUR}", headers=read).json()["topics"][0]["rising"], [])
            angle = {"topic_id": topic["topic_id"], "direction": "healthy_sports", "relevance": .7, "reason": "验证",
                     "angle": "切入点甲", "evidence": [{"snapshot_id": self.bucket, "platform": "baidu", "rank": 3}]}
            batch = {"run_id": "test-matrix", "model": "grok", "snapshot_ids": [self.bucket],
                     "results": [angle, {**angle, "angle": "切入点乙"}]}
            self.assertEqual(client.post("/api/v1/inferences", json=batch, headers=write).status_code, 201)
            path = "/api/v1/selections/test-matrix/2"
            self.assertEqual(client.put(path, json={"selected": True}, headers=read).status_code, 401)
            self.assertTrue(client.put(path, json={"selected": True}, headers=write).json()["selected"])
            rows = client.get("/api/v1/inferences?run_id=test-matrix", headers=read).json()["runs"][0]["results"]
            self.assertEqual([(row["result_index"], row["selected"]) for row in rows], [(1, False), (2, True)])
            self.assertEqual(rows[1]["topic_title"], "医疗险相关话题")
            detailed = client.get(f"/api/v1/spotlight/{self.bucket}?track=health&hours=24&include_angles=true",
                                  headers=read).json()["topics"][0]["grok_angles"]
            self.assertEqual([(row["run_id"], row["result_index"], row["selected"]) for row in detailed],
                             [("test-matrix", 1, False), ("test-matrix", 2, True)])
            historical = client.get(f"/api/v1/spotlight/{self.bucket - HOUR}?track=insurance&hours=24&include_angles=true",
                                    headers=read).json()["topics"][0]
            self.assertEqual(historical["grok_angles"], [])
            picked = client.get("/api/v1/selections?direction=healthy_sports", headers=read).json()["items"]
            self.assertEqual([item["angle"] for item in picked], ["切入点乙"])
            self.assertFalse(client.put(path, json={"selected": False}, headers=write).json()["selected"])
            self.assertEqual(client.get("/api/v1/selections", headers=read).json()["items"], [])
            storage = client.get("/api/v1/storage", headers=read).json()
            self.assertEqual(storage["entry_count"], 3)
            self.assertEqual(len(storage["recent_hours"]), 3)
            self.assertGreater(storage["database_bytes"], 0)

    def test_spotlight_ranks_health_angles_by_heat_and_recovers_grok_topics(self):
        def item(title, rank):
            return {"id": title, "title": title, "rank": rank, "url": f"https://example.com/{rank}"}

        earlier, previous = self.bucket - 2 * HOUR, self.bucket - HOUR
        self.seed(earlier + 1, items=[item("游泳训练", 20), item("医疗险新规", 8), item("通勤新政策", 7),
                                      item("音乐节演出", 18)])
        self.seed(previous + 1, items=[item("游泳训练", 12), item("医疗险新规", 8), item("通勤新政策", 4)])
        self.seed(self.bucket + 1, items=[item("游泳训练", 7), item("医疗险新规", 8), item("新款手机亮相", 22),
                                          item("影视剧开播", 1)])
        snapshots = self.archive.snapshots(3, now=self.bucket + 20)["snapshots"]
        topic_ids = {entry["title"]: entry["topic_id"] for snap in snapshots
                     for entry in snap["platforms"][0]["items"]}

        def angle(title, direction, snapshot, rank):
            return {"topic_id": topic_ids[title], "direction": direction, "relevance": 0.8,
                    "reason": "测试匹配", "angle": "测试切入点",
                    "evidence": [{"snapshot_id": snapshot, "platform": "baidu", "rank": rank}]}

        settings = CloudSettings(self.path, token_hex(), token_hex())
        read = {"Authorization": "Bearer " + settings.read_token}
        write = {"Authorization": "Bearer " + settings.write_token}
        with TestClient(create_app(settings, schedule=False)) as client:
            payload = {"run_id": "grok-recommendations", "model": "grok",
                       "snapshot_ids": [earlier, previous, self.bucket], "results": [
                           angle("通勤新政策", "healthy_living", previous, 4),
                           angle("新款手机亮相", "healthy_living", self.bucket, 22),
                           angle("音乐节演出", "other", earlier, 18),
                       ]}
            self.assertEqual(client.post("/api/v1/inferences", json=payload, headers=write).status_code, 201)
            ranked = client.get(f"/api/v1/spotlight/{self.bucket}", headers=read).json()["topics"]
            self.assertEqual([topic["title"] for topic in ranked],
                             ["游泳训练", "通勤新政策", "医疗险新规", "新款手机亮相", "影视剧开播"])
            self.assertGreater(ranked[-1]["heat_score"], ranked[-2]["heat_score"])
            self.assertEqual(ranked[0]["rising"][0]["ranks"], [20, 12, 7])
            historical = ranked[1]
            self.assertEqual(historical["grok_directions"], ["healthy_living"])
            self.assertEqual(ranked[3]["directions"], ["healthy_living"])
            self.assertFalse(historical["in_board"])
            self.assertEqual(historical["last_seen_at"], iso(previous))
            self.assertEqual(historical["signals"][0]["url"], "https://example.com/4")
            self.assertEqual(historical["rising"], [])
            earlier_topics = client.get(f"/api/v1/spotlight/{earlier}", headers=read).json()["topics"]
            self.assertEqual(next(topic for topic in earlier_topics if topic["title"] == "通勤新政策")["directions"], [])
            previous_topics = client.get(f"/api/v1/spotlight/{previous}", headers=read).json()["topics"]
            previous_heat = next(topic["heat_score"] for topic in previous_topics if topic["title"] == "通勤新政策")
            self.assertLess(historical["heat_score"], previous_heat)

    def test_ai_track_includes_tagged_legacy_and_explicit_angles_with_original_indexes(self):
        previous = self.bucket - HOUR
        self.seed(previous + 1, items=[{"id": "support", "title": "客服转人工引热议", "rank": 4}])
        self.seed(self.bucket + 1, items=[{"id": "ai", "title": "DeepSeek 发布大模型", "rank": 3},
                                          {"id": "health", "title": "医疗险新规", "rank": 8},
                                          {"id": "other", "title": "乐队发新歌", "rank": 12}])
        snapshots = self.archive.snapshots(2, now=self.bucket + 20)["snapshots"]
        entries = {item["rank"]: (item["topic_id"], snap["id"]) for snap in snapshots
                   for item in snap["platforms"][0]["items"]}

        def angle(rank, direction, label, reason="测试分类"):
            topic, snapshot = entries[rank]
            return {"topic_id": topic, "direction": direction, "relevance": 0.8, "reason": reason, "angle": label,
                    "evidence": [{"snapshot_id": snapshot, "platform": "baidu", "rank": rank}]}

        settings = CloudSettings(self.path, token_hex(), token_hex())
        read = {"Authorization": "Bearer " + settings.read_token}
        write = {"Authorization": "Bearer " + settings.write_token}
        with TestClient(create_app(settings, schedule=False)) as client:
            batch = {"run_id": "mixed-tracks", "model": "grok", "snapshot_ids": [previous, self.bucket],
                     "summary": "混合批次", "results": [
                         angle(8, "health_insurance", "核查保障范围"),
                         angle(4, "other", "梳理转人工路径", "【AI生活】测试旧批次"),
                         angle(8, "ai_content", "【AI工具】整理公开条款"),
                         angle(12, "other", "复盘音乐发行"),
                     ]}
            path = "/api/v1/inferences"
            self.assertEqual(client.post(path, json=batch, headers=write).status_code, 201)
            self.assertEqual(client.post(path, json=batch, headers=write).status_code, 200)
            latest = {**batch, "run_id": "health-only", "results": [batch["results"][0]]}
            self.assertEqual(client.post(path, json=latest, headers=write).status_code, 201)

            ai = client.get(f"{path}?track=ai&limit=1", headers=read).json()["runs"]
            self.assertEqual([run["run_id"] for run in ai], ["mixed-tracks"])
            self.assertEqual(ai[0]["summary"], "")
            self.assertEqual([(row["result_index"], row["direction"], row["track"], row["category"])
                              for row in ai[0]["results"]],
                             [(2, "other", "ai", "AI生活"), (3, "ai_content", "ai", "AI工具")])
            health = client.get(f"{path}?track=health&run_id=mixed-tracks", headers=read).json()["runs"]
            self.assertEqual(health, [])
            insurance = client.get(f"{path}?track=insurance&run_id=mixed-tracks", headers=read).json()["runs"][0]
            self.assertEqual([(row["result_index"], row["category"]) for row in insurance["results"]], [(1, "新政解读")])
            categories = {"child_insurance": "少儿保险", "adult_insurance": "成人保险",
                          "claim_case": "理赔案例", "policy_update": "新政解读"}
            new_batch = {**batch, "run_id": "insurance-categories", "results": [
                {**angle(8, "health_insurance", "办理时应核对的资料"), "category": category}
                for category in categories
            ] + [angle(8, "child_insurance", "新生儿办理准备")]}
            self.assertEqual(client.post(path, json=new_batch, headers=write).status_code, 201)
            self.assertEqual(client.post(path, json=new_batch, headers=write).status_code, 200)
            classified = client.get(f"{path}?track=insurance&run_id=insurance-categories", headers=read).json()["runs"][0]
            self.assertEqual([row["category"] for row in classified["results"]], [*categories.values(), "少儿保险"])
            unfiltered = client.get(f"{path}?run_id=mixed-tracks", headers=read).json()["runs"][0]
            self.assertEqual(len(unfiltered["results"]), 4)
            self.assertEqual(unfiltered["summary"], "混合批次")

            spotlight = f"/api/v1/spotlight/{self.bucket}"
            ai_topics = client.get(f"{spotlight}?track=ai", headers=read).json()["topics"]
            self.assertEqual({topic["topic_id"] for topic in ai_topics}, {entries[rank][0] for rank in (3, 4, 8)})
            legacy = next(topic for topic in ai_topics if topic["topic_id"] == entries[4][0])
            self.assertFalse(legacy["in_board"])
            self.assertEqual(legacy["grok_directions"], ["ai_content"])
            health_topics = client.get(f"{spotlight}?track=health", headers=read).json()["topics"]
            self.assertEqual(health_topics, [])
            insurance_topics = client.get(f"{spotlight}?track=insurance&include_angles=true", headers=read).json()["topics"]
            self.assertEqual([topic["topic_id"] for topic in insurance_topics], [entries[8][0]])
            self.assertEqual(client.get(f"{spotlight}?track=invalid", headers=read).status_code, 422)
            for track in ("ai", "insurance"):
                missed = client.get(f"{spotlight}?track={track}&workbench=true&unmatched=true", headers=read).json()["topics"]
                self.assertEqual([topic["topic_id"] for topic in missed], [entries[3][0], entries[12][0]])
                self.assertTrue(all(topic["in_board"] and not topic["grok_directions"] for topic in missed))
            unmatched_health = client.get(f"{spotlight}?track=health&unmatched=true", headers=read).json()["topics"]
            self.assertIn(entries[8][0], {topic["topic_id"] for topic in unmatched_health})
            historical = f"/api/v1/spotlight/{previous}?unmatched=true"
            self.assertEqual(client.get(historical + "&track=ai", headers=read).json()["topics"], [])
            prior_health = client.get(historical + "&track=health", headers=read).json()["topics"]
            self.assertEqual([topic["topic_id"] for topic in prior_health], [entries[4][0]])

            for index in (1, 2, 3, 4):
                selected = f"/api/v1/selections/mixed-tracks/{index}"
                self.assertTrue(client.put(selected, json={"selected": True}, headers=write).json()["selected"])
            picks = client.get("/api/v1/selections?track=ai&limit=1", headers=read).json()
            self.assertEqual([row["result_index"] for row in picks["items"]], [3])
            older = client.get(f"/api/v1/selections?track=ai&before={picks['next_before']}", headers=read).json()
            self.assertEqual([row["result_index"] for row in older["items"]], [2])
            self.assertEqual(client.get("/api/v1/selections?track=health", headers=read).json()["items"], [])
            picks = client.get("/api/v1/selections?track=insurance", headers=read).json()
            self.assertEqual([row["result_index"] for row in picks["items"]], [1])

    def test_explicit_spotlight_window_restores_archived_topics_and_preserves_platform_rank(self):
        archived = self.bucket - 4 * 24 * HOUR
        self.seed(archived + 1, items=[{"id": "old", "title": "向太自曝体内装有十个心脏支架", "rank": 16}])
        self.seed(self.bucket + 1, items=[{"id": "now", "title": "医疗险新规发布", "rank": 3}])
        snapshots = self.archive.snapshots(168, now=self.bucket + 2)["snapshots"]
        older_topic = snapshots[1]["platforms"][0]["items"][0]["topic_id"]
        recent_topic = snapshots[0]["platforms"][0]["items"][0]["topic_id"]
        settings = CloudSettings(self.path, token_hex(), token_hex())
        read = {"Authorization": "Bearer " + settings.read_token}
        write = {"Authorization": "Bearer " + settings.write_token}
        with TestClient(create_app(settings, schedule=False)) as client:
            inference = {"run_id": "older-angle", "model": "grok", "snapshot_ids": [archived],
                         "results": [{"topic_id": older_topic, "direction": "health_insurance", "relevance": .9,
                                      "reason": "保障核对", "angle": "如何查阅合同",
                                      "evidence": [{"snapshot_id": archived, "platform": "baidu", "rank": 16}]}]}
            self.assertEqual(client.post("/api/v1/inferences", json=inference, headers=write).status_code, 201)
            path = f"/api/v1/spotlight/{self.bucket}"
            daily = client.get(path, params={"track": "insurance", "hours": 24}, headers=read).json()["topics"]
            self.assertEqual([row["topic_id"] for row in daily], [recent_topic])
            week = client.get(path, params={"track": "insurance", "hours": 168, "platform": "baidu",
                                           "include_angles": True}, headers=read).json()["topics"]
            self.assertEqual([row["topic_id"] for row in week], [recent_topic, older_topic])
            self.assertEqual(week[1]["topic_kind"], "event")
            self.assertEqual(week[1]["last_seen_at"], iso(archived))
            self.assertEqual(week[1]["signals"][0]["rank"], 16)
            self.assertFalse(week[1]["in_board"])
            self.assertEqual(week[1]["grok_angles"][0]["angle"], "如何查阅合同")
            missed = client.get(path, params={"track": "insurance", "hours": 168, "unmatched": True}, headers=read).json()["topics"]
            self.assertEqual([row["topic_id"] for row in missed], [recent_topic])
            self.assertEqual(client.get(path, params={"hours": 168, "platform": "weibo"}, headers=read).json()["topics"], [])
