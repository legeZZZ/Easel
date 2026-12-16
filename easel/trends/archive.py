"""Hourly platform rankings and external inference results kept in SQLite."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from math import ceil
from pathlib import Path

from .editorial import TRACK_DIRECTIONS, Track, ai_category, headline_directions, inference_track, insurance_category
from .event_groups import annotate_event_groups
from .monitor import MonitorSource, TrendMonitor, monitor_snapshot

HOUR = 3600
LEASE_SECONDS = 600
PLATFORM_WEIGHTS = {"weibo": 1.40, "baidu": 1.30, "toutiao": 1.30, "zhihu": 0.75}
EVENT_TITLE = re.compile(
    r"今[日天晚]|昨[日天晚]|首[次发例]|近日|突发|刚刚|最新|新版|新规|正式|将于|"
    r"发布|官宣|通报|回应|辟谣|曝出|开售|开幕|发生|获刑|出任|复职|发射|冲突|遭遇|"
    r"爆发|确诊|立案|公布|启动|召回|宣布|涉嫌|遇难|现场|夺冠|破纪录|自曝|接受心理治疗|"
    r"(?:\d{1,2}月\d{1,2}日)"
)
EVERGREEN_TITLE = re.compile(r"^为什么|^如何|^怎样|^怎么|^哪些|^有没有|^有什么|^什么是|能不能|日常|小技巧|建议|教程")
PROVIDERS = {
    "weibo": ("NewsNow 转接", "https://s.weibo.com/top/summary"),
    "baidu": ("平台直取", "https://top.baidu.com/board?tab=realtime"),
    "douyin": ("平台直取", "https://www.douyin.com/hot/"),
    "toutiao": ("平台直取", "https://www.toutiao.com/trending/"),
    "zhihu": ("平台直取", "https://www.zhihu.com/hot"),
    "xiaohongshu": ("第三方快照", "https://github.com/solarhell/hot-search-crawler"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS hourly_runs (
    id INTEGER PRIMARY KEY, started_at REAL NOT NULL, completed_at REAL
);
CREATE TABLE IF NOT EXISTS hourly_sources (
    snapshot_id INTEGER NOT NULL REFERENCES hourly_runs(id), platform TEXT NOT NULL, label TEXT NOT NULL,
    provider TEXT NOT NULL, board_url TEXT NOT NULL, status TEXT NOT NULL, time_basis TEXT NOT NULL,
    data_at REAL, checked_at REAL, error_code TEXT, item_count INTEGER NOT NULL,
    PRIMARY KEY(snapshot_id, platform)
);
CREATE INDEX IF NOT EXISTS hourly_sources_last_board ON hourly_sources(platform, snapshot_id)
    WHERE status = 'fresh' AND item_count > 0;
CREATE TABLE IF NOT EXISTS hourly_entries (
    snapshot_id INTEGER NOT NULL, platform TEXT NOT NULL, item_id TEXT NOT NULL, topic_id INTEGER NOT NULL,
    rank INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, summary TEXT NOT NULL,
    PRIMARY KEY(snapshot_id, platform, item_id),
    FOREIGN KEY(snapshot_id, platform) REFERENCES hourly_sources(snapshot_id, platform)
);
CREATE INDEX IF NOT EXISTS hourly_entries_topic ON hourly_entries(topic_id, snapshot_id, platform);
CREATE INDEX IF NOT EXISTS hourly_entries_rank ON hourly_entries(snapshot_id, platform, rank);
CREATE TABLE IF NOT EXISTS inference_runs (
    run_id TEXT PRIMARY KEY, stored_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inference_snapshots (
    run_id TEXT NOT NULL REFERENCES inference_runs(run_id), snapshot_id INTEGER NOT NULL REFERENCES hourly_runs(id),
    PRIMARY KEY(run_id, snapshot_id)
);
CREATE INDEX IF NOT EXISTS inference_by_snapshot ON inference_snapshots(snapshot_id, run_id);
CREATE TABLE IF NOT EXISTS selected_angles (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES inference_runs(run_id),
    result_index INTEGER NOT NULL, topic_id INTEGER NOT NULL, direction TEXT NOT NULL, selected_at REAL NOT NULL,
    UNIQUE(run_id, result_index)
);
CREATE INDEX IF NOT EXISTS selected_angles_topic ON selected_angles(topic_id, id);
"""


def iso(value: float | None) -> str | None:
    if value is not None:
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
    return None


def hour_id(now: float) -> int:
    return int(now) // HOUR * HOUR


def window_start(now: float, hours: int) -> int:
    return max(0, hour_id(now) - (hours - 1) * HOUR)


@dataclass(frozen=True)
class ArchiveWindow:
    start: float
    end: float

    @classmethod
    def rolling(cls, now: float, hours: int) -> ArchiveWindow:
        return cls(window_start(now, hours), hour_id(now) + HOUR)

    @property
    def hours(self) -> int:
        return ceil(self.end / HOUR) - ceil(self.start / HOUR)


class ArchiveConflict(ValueError):
    pass


class HotspotArchive:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.row_factory = sqlite3.Row
            db.create_function("inference_track", 3, inference_track, deterministic=True)
            yield db

    def claim(self, now: float) -> bool:
        with self.connect() as db:
            result = db.execute("""
                INSERT INTO hourly_runs (id, started_at) VALUES (?, ?)
                ON CONFLICT(id) DO UPDATE SET started_at=excluded.started_at
                WHERE hourly_runs.completed_at IS NULL AND hourly_runs.started_at <= ?
            """, (hour_id(now), now, now - LEASE_SECONDS))
            return bool(result.rowcount)

    def capture(self, monitor: TrendMonitor, boards: list[MonitorSource]) -> bool:
        started = time.time()
        if not self.claim(started):
            return False
        monitor.scan(refresh=True)
        finished = time.time()
        snapshot = monitor_snapshot(self.path, 1, boards=boards, now=finished)
        return self.save_snapshot(started, finished, snapshot["sources"])

    def save_snapshot(self, started: float, finished: float, sources: list[dict]) -> bool:
        bucket = hour_id(started)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT started_at, completed_at FROM hourly_runs WHERE id = ?", (bucket,)).fetchone()
            if not run or run["started_at"] != started or run["completed_at"] is not None:
                return False
            for source in sources:
                platform = source["id"]
                provider, url = PROVIDERS.get(platform, ("自定义来源", ""))
                error_code = source["error"]["code"] if source["error"] else None
                count = 0
                if source["status"] == "fresh":
                    count = db.execute("SELECT COUNT(*) FROM signals WHERE source = ? AND rank BETWEEN 1 AND 30",
                                       (platform,)).fetchone()[0]
                db.execute("INSERT INTO hourly_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (bucket, platform, source["label"], provider, url, source["status"], source["time_basis"],
                            source["data_at"], source["checked_at"], error_code, count))
                if count:
                    db.execute("""
                        INSERT INTO hourly_entries
                        SELECT ?, source, item_id, event_id, rank, title, url, summary FROM signals
                        WHERE source = ? AND rank BETWEEN 1 AND 30 ORDER BY rank LIMIT 30
                    """, (bucket, platform))
            db.execute("UPDATE hourly_runs SET completed_at = ? WHERE id = ?", (finished, bucket))
        return True

    def snapshots(self, hours: int, platform: str | None = None, *, now: float | None = None,
                  window: ArchiveWindow | None = None, topic_id: int | None = None,
                  limit: int = 24, before: int | None = None, include_fallback: bool = False) -> dict:
        now = time.time() if now is None else now
        window = window or ArchiveWindow.rolling(now, hours)
        end = min(window.end, before) if before is not None else window.end
        run_filter = ""
        run_params = [window.start, end]
        platform_filter = " AND platform = ?" if platform else ""
        platform_params = [platform] if platform else []
        if topic_id is not None:
            run_filter = f" AND EXISTS (SELECT 1 FROM hourly_entries WHERE snapshot_id = r.id AND topic_id = ?{platform_filter})"
            run_params.extend([topic_id, *platform_params])
        runs = {}
        next_before = None
        with self.connect() as db:
            db.execute("BEGIN")
            rows = db.execute(f"""
                SELECT id, completed_at FROM hourly_runs r WHERE id >= ? AND id < ? AND completed_at IS NOT NULL
                {run_filter} ORDER BY id DESC LIMIT ?
            """, (*run_params, limit + 1)).fetchall()
            next_before = rows[limit - 1]["id"] if len(rows) > limit else None
            runs = {row["id"]: {"id": row["id"], "scheduled_at": iso(row["id"]), "captured_at": iso(row["completed_at"]),
                                "platforms": {}} for row in rows[:limit]}
            if runs:
                slots = ",".join("?" for _ in runs)
                source_params = (*runs, *platform_params)
                for row in db.execute(f"SELECT * FROM hourly_sources WHERE snapshot_id IN ({slots}){platform_filter} ORDER BY platform",
                                      source_params):
                    source = {key: row[key] for key in ("platform", "label", "provider", "board_url", "status", "time_basis",
                                                         "error_code", "item_count")}
                    source.update(data_at=iso(row["data_at"]), checked_at=iso(row["checked_at"]), items=[])
                    if include_fallback and row["status"] != "fresh":
                        last_board = db.execute("""
                            SELECT snapshot_id, data_at, time_basis FROM hourly_sources
                            WHERE platform = ? AND snapshot_id < ? AND status = 'fresh' AND item_count > 0
                            ORDER BY snapshot_id DESC LIMIT 1
                        """, (row["platform"], row["snapshot_id"])).fetchone()
                        if last_board:
                            source["last_success"] = {"snapshot_id": last_board["snapshot_id"],
                                                      "data_at": iso(last_board["data_at"]),
                                                      "time_basis": last_board["time_basis"]}
                    runs[row["snapshot_id"]]["platforms"][row["platform"]] = source
                item_filter = " AND topic_id = ?" if topic_id is not None else ""
                item_params = (*source_params, topic_id) if topic_id is not None else source_params
                for row in db.execute(f"""
                    SELECT * FROM hourly_entries WHERE snapshot_id IN ({slots}){platform_filter}{item_filter} ORDER BY rank, item_id
                """, item_params):
                    source = runs[row["snapshot_id"]]["platforms"][row["platform"]]
                    source["items"].append({key: row[key] for key in ("item_id", "topic_id", "rank", "title", "url", "summary")})
        snapshots = [{**run, "platforms": list(run["platforms"].values())} for run in runs.values()]
        return {"window_hours": window.hours, "from": iso(window.start), "to": iso(window.end), "as_of": iso(now),
                "per_platform_limit": 30, "refresh_seconds": HOUR, "next_before": next_before, "snapshots": snapshots}

    def trajectory(self, topic_id: int, hours: int, *, now: float | None = None, window: ArchiveWindow | None = None,
                   limit: int = 168, before: int | None = None) -> dict | None:
        now = time.time() if now is None else now
        window = window or ArchiveWindow.rolling(now, hours)
        lower = ceil(window.start / HOUR) * HOUR
        upper = min(window.end, before) if before is not None else window.end
        end = max(lower, ceil(upper / HOUR) * HOUR)
        start = max(lower, end - limit * HOUR)
        with self.connect() as db:
            db.execute("BEGIN")
            latest = db.execute("""SELECT title FROM hourly_entries WHERE topic_id = ?
                                    ORDER BY snapshot_id DESC, rank LIMIT 1""", (topic_id,)).fetchone()
            if latest is None:
                return None
            sources = {(row["snapshot_id"], row["platform"]): row for row in db.execute("""
                SELECT snapshot_id, platform, label, status FROM hourly_sources WHERE snapshot_id >= ? AND snapshot_id < ?
            """, (start, end))}
            ranks = {(row["snapshot_id"], row["platform"]): row["rank"] for row in db.execute("""
                SELECT snapshot_id, platform, MIN(rank) AS rank FROM hourly_entries
                WHERE topic_id = ? AND snapshot_id >= ? AND snapshot_id < ? GROUP BY snapshot_id, platform
            """, (topic_id, start, end))}
        platforms = {name: row["label"] for (_, name), row in sources.items()}
        series = []
        for platform, label in sorted(platforms.items()):
            points = []
            for bucket in range(start, end, HOUR):
                source = sources.get((bucket, platform))
                rank = ranks.get((bucket, platform))
                status = ("ranked" if rank is not None else "off_board") if source and source["status"] == "fresh" else (
                    source["status"] if source else "missing")
                points.append({"snapshot_id": bucket, "scheduled_at": iso(bucket), "rank": rank, "status": status})
            series.append({"platform": platform, "label": label, "points": points})
        return {"topic_id": topic_id, "title": latest["title"], "window_hours": window.hours, "from": iso(window.start),
                "to": iso(window.end), "page_hours": (end - start) // HOUR, "next_before": start if start > lower else None,
                "series": series}

    def save_inference(self, payload: dict) -> tuple[dict, bool]:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT stored_at, payload FROM inference_runs WHERE run_id = ?", (payload["run_id"],)).fetchone()
            if existing:
                if existing["payload"] != encoded:
                    raise ArchiveConflict("run_id 已对应另一份推理结果")
                return {**payload, "stored_at": iso(existing["stored_at"])}, False
            snapshot_ids = set(payload["snapshot_ids"])
            for snapshot_id in snapshot_ids:
                if not db.execute("SELECT 1 FROM hourly_runs WHERE id = ? AND completed_at IS NOT NULL", (snapshot_id,)).fetchone():
                    raise ArchiveConflict(f"找不到已完成的快照 {snapshot_id}")
            for result in payload["results"]:
                for evidence in result["evidence"]:
                    snapshot_id = evidence["snapshot_id"]
                    keys = (snapshot_id, evidence["platform"], evidence["rank"], result["topic_id"])
                    if snapshot_id not in snapshot_ids or not db.execute("""
                        SELECT 1 FROM hourly_entries WHERE snapshot_id = ? AND platform = ? AND rank = ? AND topic_id = ?
                    """, keys).fetchone():
                        raise ArchiveConflict("推理依据需引用所选快照中该话题的真实平台名次")
            stored_at = time.time()
            db.execute("INSERT INTO inference_runs VALUES (?, ?, ?)", (payload["run_id"], stored_at, encoded))
            db.executemany("INSERT INTO inference_snapshots VALUES (?, ?)", ((payload["run_id"], item) for item in snapshot_ids))
        return {**payload, "stored_at": iso(stored_at)}, True

    def spotlight(self, snapshot_id: int, track: Track | None = None, *, workbench: bool = False,
                  unmatched: bool = False, hours: int | None = None, platform: str | None = None,
                  include_angles: bool = False, group_events: bool = False) -> list[dict]:
        active_track = track or "health"
        ranked_tracks = (active_track,) if track else ("health", "insurance")
        directions = tuple(tag for candidate in ranked_tracks for tag in TRACK_DIRECTIONS[candidate])
        period_start = snapshot_id - (hours - 1) * HOUR if hours is not None else snapshot_id
        lookback = period_start - (26 if hours is None and workbench and not unmatched else 2) * HOUR
        with self.connect() as db:
            db.execute("BEGIN")
            rows = db.execute("""
                SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.url, e.summary, s.label
                FROM hourly_entries e JOIN hourly_sources s ON s.snapshot_id=e.snapshot_id AND s.platform=e.platform
                WHERE e.snapshot_id BETWEEN ? AND ? AND s.status='fresh'
                    AND (? IS NULL OR e.platform=?)
                ORDER BY e.rank, e.platform, e.item_id
            """, (lookback, snapshot_id, platform, platform)).fetchall()

            candidates = {row["topic_id"] for row in rows if row["snapshot_id"] >= period_start}
            grok_directions: dict[int, set[str]] = {}
            if hours is not None or unmatched:
                for candidate in ranked_tracks:
                    for topic, tags in self._matched_directions(db, candidates, snapshot_id, candidate).items():
                        grok_directions.setdefault(topic, set()).update(tags)
                if unmatched:
                    candidates -= grok_directions.keys()
            else:
                for row in self._inference_rows(db, 20, track=track):
                    for angle in json.loads(row["payload"])["results"]:
                        angle_track = inference_track(angle["direction"], angle["angle"], angle["reason"])
                        if angle_track in ranked_tracks and all(
                            evidence["snapshot_id"] <= snapshot_id for evidence in angle["evidence"]
                        ):
                            direction = TRACK_DIRECTIONS[angle_track][0] if angle_track != "health" else angle["direction"]
                            grok_directions.setdefault(angle["topic_id"], set()).add(direction)
            historical = grok_directions.keys() - candidates if hours is None and not unmatched else set()
            recent_events = {
                row["topic_id"] for row in rows
                if hours is None and workbench and not unmatched and row["snapshot_id"] >= snapshot_id - 24 * HOUR
                and EVENT_TITLE.search(row["title"])
                and any(headline_directions([row["title"]], candidate) for candidate in ranked_tracks)
            }
            if historical:
                rows.extend(db.execute("""
                    WITH last_seen AS (
                        SELECT topics.value AS topic_id, (
                            SELECT MAX(e.snapshot_id) FROM hourly_entries e
                            WHERE e.topic_id=topics.value AND e.snapshot_id <= ?
                        ) AS snapshot_id
                        FROM json_each(?) topics
                    )
                    SELECT e.snapshot_id, e.topic_id, e.platform, e.rank, e.title, e.url, e.summary, s.label
                    FROM last_seen ls JOIN hourly_entries e ON e.topic_id=ls.topic_id
                        AND e.snapshot_id BETWEEN ls.snapshot_id - ? AND ls.snapshot_id
                    JOIN hourly_sources s ON s.snapshot_id=e.snapshot_id AND s.platform=e.platform
                    WHERE s.status='fresh'
                    ORDER BY e.rank, e.platform, e.item_id
                """, (snapshot_id, json.dumps(sorted(historical)), 2 * HOUR)))
            angles = {}
            if include_angles and not unmatched:
                for candidate in ranked_tracks:
                    groups = self._topic_inference_groups(
                        db, set(grok_directions) & (candidates | historical), snapshot_id, candidate,
                    )
                    for topic, group in groups.items():
                        angles.setdefault(topic, []).extend(group)

        observations: dict[int, dict[int, dict[str, sqlite3.Row]]] = {}
        for row in rows:
            topic_id = row["topic_id"]
            if topic_id in candidates or topic_id in historical or topic_id in recent_events:
                observed = observations.setdefault(topic_id, {}).setdefault(row["snapshot_id"], {})
                observed.setdefault(row["platform"], row)

        summaries = {}
        result = []
        for topic_id, observed in observations.items():
            last_seen = max(observed)
            in_board = last_seen == snapshot_id
            signals = sorted(observed[last_seen].values(), key=lambda signal: signal["rank"])
            grok = grok_directions.get(topic_id, set())
            titles = [signal["title"] for signal in signals]
            matched = {tag for candidate in ranked_tracks for tag in headline_directions(titles, candidate)} | grok
            if track and not matched and not unmatched:
                continue
            rising = []
            momentum = 0.0
            for signal in signals:
                source_id = signal["platform"]
                history = [
                    observed.get(last_seen - offset * HOUR, {}).get(source_id)
                    for offset in (2, 1, 0)
                ]
                ranks = [point["rank"] if point is not None else None for point in history]
                changes = [previous - next_rank for previous, next_rank in zip(ranks, ranks[1:])
                           if previous is not None and next_rank is not None]
                if changes:
                    momentum += PLATFORM_WEIGHTS.get(source_id, 1) * sum(changes) / len(changes)
                if in_board and len(changes) == 2 and all(change > 0 for change in changes):
                    rising.append({"platform": source_id, "label": signal["label"], "ranks": ranks})

            rank_points = sum(PLATFORM_WEIGHTS.get(signal["platform"], 1) * (31 - signal["rank"]) / 3
                              for signal in signals)
            momentum_points = max(-10, min(10, momentum * 0.5))
            age_hours = (snapshot_id - last_seen) / HOUR
            heat = max(0, rank_points + momentum_points) * 2 ** (-age_hours / 6)
            headlines = [signal["title"] for signal in signals]
            if any(EVENT_TITLE.search(title) for title in headlines):
                topic_kind = "event"
            elif any(EVERGREEN_TITLE.search(title) for title in headlines):
                topic_kind = "evergreen"
            else:
                topic_kind = "event" if rising else "review"
            result.append({
                "topic_id": topic_id,
                "title": signals[0]["title"],
                "topic_kind": topic_kind,
                "directions": [tag for tag in directions if tag in matched],
                "grok_directions": [tag for tag in directions if tag in grok],
                "rising": rising,
                "in_board": in_board,
                "last_seen_at": iso(last_seen),
                "heat_score": round(heat, 1),
                "signals": [{key: signal[key] for key in ("platform", "label", "rank", "title", "url")}
                            for signal in signals],
            })
            if group_events and not platform:
                summaries[topic_id] = max((signal["summary"] for signal in signals), key=len)
            if include_angles:
                result[-1]["grok_angles"] = angles.get(topic_id, [])
        result.sort(key=lambda topic: (-bool(topic["directions"] and not unmatched), -topic["heat_score"],
                                       -topic["in_board"], topic["topic_id"]))
        if summaries:
            annotate_event_groups(result, summaries)
        return result

    @staticmethod
    def _matched_directions(db: sqlite3.Connection, topic_ids: set[int], snapshot_id: int,
                            track: Track) -> dict[int, set[str]]:
        matches: dict[int, set[str]] = {}
        if not topic_ids:
            return matches
        for row in db.execute("""
            SELECT DISTINCT json_extract(angle.value,'$.topic_id') AS topic_id,
                   json_extract(angle.value,'$.direction') AS direction
            FROM inference_runs r,json_each(r.payload,'$.results') angle
            WHERE json_extract(angle.value,'$.topic_id') IN (SELECT value FROM json_each(?))
            AND inference_track(json_extract(angle.value,'$.direction'),json_extract(angle.value,'$.angle'),
                                json_extract(angle.value,'$.reason'))=?
            AND NOT EXISTS (
                SELECT 1 FROM json_each(angle.value,'$.evidence') evidence
                WHERE json_extract(evidence.value,'$.snapshot_id')>?
            )
        """, (json.dumps(sorted(topic_ids)), track, snapshot_id)):
            direction = TRACK_DIRECTIONS[track][0] if track != "health" else row["direction"]
            matches.setdefault(row["topic_id"], set()).add(direction)
        return matches

    def topic_evidence(self, topic_id: int, snapshot_id: int) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT e.snapshot_id,e.title,e.summary,e.url,e.platform,e.rank,s.label
                FROM hourly_entries e JOIN hourly_sources s
                ON s.snapshot_id=e.snapshot_id AND s.platform=e.platform
                WHERE e.topic_id=? AND e.snapshot_id=(
                    SELECT MAX(prior.snapshot_id) FROM hourly_entries prior
                    WHERE prior.topic_id=e.topic_id AND prior.snapshot_id<=?)
                ORDER BY e.rank,e.platform LIMIT 12
            """, (topic_id, snapshot_id))]

    def inference_angle(self, run_id: str, result_index: int) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM inference_runs WHERE run_id=?", (run_id,)).fetchone()
            results = json.loads(row["payload"])["results"] if row else []
            if not 1 <= result_index <= len(results):
                return None
            return self._inference_result(db, result_index, results[result_index - 1], None)

    def topic_inferences(self, topic_id: int, snapshot_id: int, track: Track) -> list[dict]:
        with self.connect() as db:
            return self._topic_inference_groups(db, {topic_id}, snapshot_id, track, limit=12).get(topic_id, [])

    def _topic_inference_groups(self, db: sqlite3.Connection, topic_ids: set[int], snapshot_id: int,
                                track: Track, *, limit: int = -1) -> dict[int, list[dict]]:
        groups: dict[int, list[dict]] = {}
        if not topic_ids:
            return groups
        rows = db.execute("""
            SELECT r.run_id,r.stored_at,json_extract(r.payload,'$.model') AS model,
                   CAST(item.key AS INTEGER)+1 AS result_index,item.value,g.selected_at
            FROM inference_runs r JOIN json_each(r.payload,'$.results') item
            LEFT JOIN selected_angles g ON g.run_id=r.run_id AND g.result_index=CAST(item.key AS INTEGER)+1
            WHERE json_extract(item.value,'$.topic_id') IN (SELECT value FROM json_each(?))
            AND inference_track(json_extract(item.value,'$.direction'),json_extract(item.value,'$.angle'),
                                json_extract(item.value,'$.reason'))=?
            AND NOT EXISTS (
                SELECT 1 FROM json_each(item.value,'$.evidence') e WHERE json_extract(e.value,'$.snapshot_id')>?
            )
            ORDER BY r.stored_at DESC,r.run_id,result_index LIMIT ?
        """, (json.dumps(sorted(topic_ids)), track, snapshot_id, limit))
        for row in rows:
            result = self._inference_result(db, row["result_index"], json.loads(row["value"]), row["selected_at"])
            groups.setdefault(result["topic_id"], []).append({
                "run_id": row["run_id"], "stored_at": iso(row["stored_at"]), "model": row["model"], **result,
            })
        return groups

    def _inference_result(self, db: sqlite3.Connection, index: int, result: dict, selected_at: float | None) -> dict:
        evidence = []
        for pointer in result["evidence"]:
            row = db.execute("""
                SELECT e.title, e.url, s.label FROM hourly_entries e JOIN hourly_sources s
                    ON s.snapshot_id=e.snapshot_id AND s.platform=e.platform
                WHERE e.snapshot_id=? AND e.platform=? AND e.rank=? AND e.topic_id=? LIMIT 1
            """, (pointer["snapshot_id"], pointer["platform"], pointer["rank"], result["topic_id"])).fetchone()
            evidence.append({**pointer, **dict(row)} if row else pointer)
        title = next((source["title"] for source in evidence if source.get("title")), f"话题 #{result['topic_id']}")
        track = inference_track(result["direction"], result["angle"], result["reason"])
        category = result.get("category")
        if track == "insurance":
            category = insurance_category(category or (result["direction"] if result["direction"] != "health_insurance" else None),
                                          result["angle"], result["reason"], title)
        elif track == "ai":
            category = category or ai_category(result["angle"], result["reason"])
        return {**result, "result_index": index, "topic_title": title, "evidence": evidence, "track": track,
                "category": category,
                "selected": selected_at is not None, "selected_at": iso(selected_at)}

    def _inference_rows(self, db: sqlite3.Connection, limit: int, run_id: str | None = None,
                        snapshot_id: int | None = None, track: Track | None = None) -> sqlite3.Cursor:
        return db.execute("""
            SELECT r.payload, r.stored_at FROM inference_runs r
            WHERE (:run_id IS NULL OR r.run_id = :run_id)
            AND (:snapshot_id IS NULL OR EXISTS (
                SELECT 1 FROM inference_snapshots s WHERE s.run_id = r.run_id AND s.snapshot_id = :snapshot_id
            ))
            AND (:track IS NULL OR EXISTS (
                SELECT 1 FROM json_each(r.payload, '$.results') angle
                WHERE inference_track(json_extract(angle.value, '$.direction'),
                    json_extract(angle.value, '$.angle'), json_extract(angle.value, '$.reason')) = :track
            ))
            ORDER BY r.stored_at DESC, r.run_id LIMIT :limit
        """, {"run_id": run_id, "snapshot_id": snapshot_id, "track": track, "limit": limit})

    def inferences(self, limit: int, run_id: str | None, snapshot_id: int | None,
                   track: Track | None = None) -> list[dict]:
        with self.connect() as db:
            db.execute("BEGIN")
            runs = []
            for row in self._inference_rows(db, limit, run_id, snapshot_id, track):
                run = json.loads(row["payload"])
                marks = dict(db.execute("SELECT result_index, selected_at FROM selected_angles WHERE run_id=?", (run["run_id"],)))
                results = [self._inference_result(db, index, result, marks.get(index))
                           for index, result in enumerate(run["results"], 1)
                           if not track or inference_track(result["direction"], result["angle"], result["reason"]) == track]
                if len(results) != len(run["results"]):
                    run["summary"] = ""
                run["results"] = results
                runs.append({**run, "stored_at": iso(row["stored_at"])})
            return runs

    def select_angle(self, run_id: str, result_index: int, selected: bool) -> dict | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM inference_runs WHERE run_id=?", (run_id,)).fetchone()
            results = json.loads(row["payload"])["results"] if row else []
            if not 1 <= result_index <= len(results):
                return None
            result = results[result_index - 1]
            if selected:
                db.execute("""
                    INSERT INTO selected_angles (run_id,result_index,topic_id,direction,selected_at) VALUES (?,?,?,?,?)
                    ON CONFLICT(run_id,result_index) DO NOTHING
                """, (run_id, result_index, result["topic_id"], result["direction"], time.time()))
            else:
                db.execute("DELETE FROM selected_angles WHERE run_id=? AND result_index=?", (run_id, result_index))
            mark = db.execute("SELECT selected_at FROM selected_angles WHERE run_id=? AND result_index=?",
                              (run_id, result_index)).fetchone()
            return {"run_id": run_id, **self._inference_result(db, result_index, result, mark["selected_at"] if mark else None)}

    def selections(self, limit: int, before: int | None, topic_id: int | None, direction: str | None,
                   track: Track | None = None) -> dict:
        with self.connect() as db:
            db.execute("BEGIN")
            rows = db.execute("""
                SELECT s.*, r.payload FROM selected_angles s JOIN inference_runs r USING(run_id)
                WHERE (:before IS NULL OR s.id < :before) AND (:topic IS NULL OR s.topic_id = :topic)
                AND (:direction IS NULL OR s.direction = :direction)
                AND (:track IS NULL OR inference_track(s.direction,
                    json_extract(r.payload, '$.results[' || (s.result_index - 1) || '].angle'),
                    json_extract(r.payload, '$.results[' || (s.result_index - 1) || '].reason')) = :track)
                ORDER BY s.id DESC LIMIT :limit
            """, {"before": before, "topic": topic_id, "direction": direction, "track": track,
                  "limit": limit + 1}).fetchall()
            items = []
            for row in rows[:limit]:
                result = json.loads(row["payload"])["results"][row["result_index"] - 1]
                items.append({"id": row["id"], "run_id": row["run_id"],
                              **self._inference_result(db, row["result_index"], result, row["selected_at"])})
        return {"items": items, "next_before": rows[limit - 1]["id"] if len(rows) > limit else None}

    def storage(self) -> dict:
        with self.connect() as db:
            snapshot_count = db.execute("SELECT COUNT(*) FROM hourly_runs WHERE completed_at IS NOT NULL").fetchone()[0]
            entries = db.execute("SELECT COUNT(*) FROM hourly_entries").fetchone()[0]
            recent = db.execute("""
                SELECT r.id, COUNT(e.item_id) AS entries FROM (
                    SELECT id FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 24
                ) r LEFT JOIN hourly_entries e ON e.snapshot_id=r.id GROUP BY r.id ORDER BY r.id DESC
            """).fetchall()
        def size(path: Path) -> int:
            try:
                return path.stat().st_size
            except FileNotFoundError:
                return 0

        total = sum(size(Path(f"{self.path}{suffix}")) for suffix in ("", "-wal", "-shm"))
        disk = shutil.disk_usage(self.path.parent)
        return {"database_bytes": total, "disk_free_bytes": disk.free, "disk_total_bytes": disk.total,
                "low_disk": disk.free < max(5 * 1024**3, disk.total * .15), "snapshot_count": snapshot_count,
                "entry_count": entries, "estimated_daily_bytes": round(total * 24 / snapshot_count) if snapshot_count else None,
                "recent_hours": [{"scheduled_at": iso(row["id"]), "entries": row["entries"]} for row in recent]}
