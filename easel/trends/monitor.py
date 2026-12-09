"""Poll registered sources and keep event cards and first alerts in SQLite."""
from __future__ import annotations

import re
import sqlite3
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .newsnow import DEFAULT_URL
from .protocol import CollectorError, timestamp
from .runner import collect
from .service import ERROR_MESSAGES
from .sources import ConfigError, Source, load_sources, read_document

STATE_FILE = "_trend-events.sqlite3"
EVENT_WINDOW = 48 * 3600
RETENTION = 7 * 86400
BOARD_FRESHNESS = 15 * 60
FOLLOW_UP = re.compile(r"回应|解读|否认|辟谣|网传|传闻|可能|会不会|是否|打算|拟任|如果|\?|？|\b(?:if|may|might|could|rumou?rs?|denies|reacts?|response|plans?)\b")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL,
    checked_at REAL NOT NULL, data_at REAL, item_count INTEGER NOT NULL DEFAULT 0, error TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, quality INTEGER NOT NULL,
    first_seen REAL NOT NULL, last_seen REAL NOT NULL, alerted_at REAL, alert_reason TEXT
);
CREATE TABLE IF NOT EXISTS signals (
    source TEXT NOT NULL REFERENCES sources(id), item_id TEXT NOT NULL,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    title TEXT NOT NULL, url TEXT NOT NULL, url_key TEXT NOT NULL,
    published_at TEXT, first_seen REAL NOT NULL, rank INTEGER, rank_gain INTEGER NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(source, item_id)
);
CREATE INDEX IF NOT EXISTS events_recent ON events(last_seen);
CREATE INDEX IF NOT EXISTS signals_event ON signals(event_id);
CREATE TABLE IF NOT EXISTS event_aliases (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    title TEXT NOT NULL, PRIMARY KEY(event_id, title)
);
"""


@dataclass(frozen=True)
class MonitorSource:
    collector: Source
    time_basis: str = "snapshot"


def monitor_sources(root: Path, environment: dict[str, str]) -> list[MonitorSource]:
    path = root / "config" / "trend-monitor.json"
    if not path.is_file():
        path = path.with_name("trend-monitor.example.json")
    document = read_document(path)
    boards = {row["id"]: row.get("time_basis", "snapshot") for row in document.get("sources", [])
              if isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("kind") == "board"}
    sources = load_sources(root, {**environment, "EASEL_TREND_SOURCES_CONFIG": str(path)})
    enabled = [MonitorSource(source, boards[source.id]) for source in sources if source.id in boards]
    if not enabled or any(source.time_basis not in ("snapshot", "collected") for source in enabled):
        raise ConfigError("实时热点至少需要一个已启用的热榜，时间来源需为 snapshot 或 collected")
    return enabled


def _title_key(title: str) -> tuple[str, bool, tuple[str, ...]]:
    title = unicodedata.normalize("NFKC", title).casefold()
    title = title.replace("重回", "重返")
    title = re.sub(r"正式发布(?=\s*售价)", "", title)
    title = re.sub(r"神(?:舟)?([零〇一二两三四五六七八九十百\d]+)号?(?:航天员)?乘组(?:名单)?(?:公布|确定)",
                   r"神舟\1乘组确定", title)
    follow_up = bool(FOLLOW_UP.search(title))
    key = "".join(character for character in title if character.isalnum())
    return key, follow_up, tuple(re.findall(r"\d+(?:\.\d+)?", title))


def _same_title(left: tuple, right: tuple) -> bool:
    if not left[0] or left[1:] != right[1:]:
        return False
    a, b = left[0], right[0]
    if a == b:
        return True
    if not 12 <= min(len(a), len(b)) <= max(len(a), len(b)) <= 160 or abs(len(a) - len(b)) > 10:
        return False
    matcher = SequenceMatcher(None, a, b)
    return matcher.quick_ratio() >= 0.94 and matcher.ratio() >= 0.94


def _url_key(url: str) -> str:
    if not url:
        return ""
    parsed = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in ("spm", "band_rank", "refer")]
    return urlunsplit(("https", parsed.netloc.lower(), parsed.path.rstrip("/"), urlencode(sorted(query)), ""))


def _connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro" if read_only else path, uri=read_only)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


class TrendMonitor:
    def __init__(self, path: Path, sources: list[MonitorSource], environment: dict[str, str]):
        self.path = path
        self.sources = sources
        self.environment = {**environment}
        self.environment.setdefault("EASEL_NEWSNOW_URL", DEFAULT_URL)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect(path)) as db:
            db.executescript(f"BEGIN IMMEDIATE; {SCHEMA}")
            if not any(column["name"] == "summary" for column in db.execute("PRAGMA table_info(signals)")):
                db.execute("ALTER TABLE signals ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
            db.commit()

    def scan(self, *, refresh: bool = False) -> list[int]:
        now = time.time()
        with closing(_connect(self.path)) as db:
            last_checks = dict(db.execute("SELECT id, checked_at FROM sources"))
            due = [source for source in self.sources if now - last_checks.get(source.collector.id, 0) >= (
                min(60, source.collector.refresh) if refresh else source.collector.refresh)]
            if not due:
                return []
            db.execute("DELETE FROM events WHERE last_seen < ?", (now - RETENTION,))
            db.commit()
        alerts = []
        with ThreadPoolExecutor(max_workers=5) as pool:
            pending = {pool.submit(collect, source.collector, self.environment): source for source in due}
            for task in as_completed(pending):
                source = pending[task]
                try:
                    payload = task.result()
                    age = time.time() - timestamp(payload["fetched_at"])
                    if age < -300 or age > source.collector.max_stale:
                        raise CollectorError("invalid_response" if age < 0 else "expired_data")
                except CollectorError as error:
                    self.record(source, None, error.code)
                except Exception:
                    self.record(source, None, "collector_failed")
                else:
                    alerts.extend(self.record(source, payload))
        return alerts

    def record(self, source: MonitorSource, payload: dict | None, error: str | None = None,
               *, observed: float | None = None) -> list[int]:
        now = time.time() if observed is None else observed
        identifier = source.collector.id
        with closing(_connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM sources WHERE id = ?", (identifier,)).fetchone()
            if previous is not None and previous["checked_at"] >= now:
                return []
            db.execute("""
                INSERT INTO sources (id, label, kind, checked_at, error) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET label=excluded.label, kind=excluded.kind,
                    checked_at=excluded.checked_at, error=excluded.error
            """, (identifier, source.collector.label, "board", now, error))
            if payload is None:
                return []
            data_at = timestamp(payload["fetched_at"])
            prior_data = previous["data_at"] if previous is not None else None
            if prior_data is not None and data_at <= prior_data:
                return []
            items = sorted(enumerate(payload["items"], 1), key=lambda entry: entry[1].get("rank", entry[0]))[:30]
            db.execute("UPDATE sources SET data_at = ?, item_count = ? WHERE id = ?", (data_at, len(items), identifier))
            bootstrap = prior_data is None or max(now - data_at, data_at - prior_data) > BOARD_FRESHNESS
            return self._record_items(db, source, items, now, bootstrap=bootstrap)

    def _record_items(self, db: sqlite3.Connection, source: MonitorSource, items: list[tuple[int, dict]],
                      now: float, *, bootstrap: bool) -> list[int]:
        identifier = source.collector.id
        keys = {}
        for row in db.execute("""
            SELECT event_id, signals.title FROM signals JOIN events ON events.id = signals.event_id
            JOIN sources ON sources.id = signals.source WHERE events.last_seen >= ? AND sources.kind = 'board'
            UNION SELECT event_id, event_aliases.title FROM event_aliases JOIN events ON events.id = event_aliases.event_id
            WHERE events.last_seen >= ? ORDER BY event_id DESC
        """, (now - EVENT_WINDOW, now - EVENT_WINDOW)):
            keys.setdefault(row["event_id"], set()).add(_title_key(row["title"]))
        urls = dict(db.execute("""
            SELECT url_key, event_id FROM signals JOIN events ON events.id = signals.event_id
            JOIN sources ON sources.id = signals.source
            WHERE events.last_seen >= ? AND sources.kind = 'board' AND url_key <> '' ORDER BY event_id
        """, (now - EVENT_WINDOW,)))
        prior_items = {row["item_id"]: row for row in db.execute(
            "SELECT item_id, event_id, rank FROM signals WHERE source = ?", (identifier,))}
        db.execute("UPDATE signals SET rank = NULL, rank_gain = 0 WHERE source = ? AND rank IS NOT NULL",
                   (identifier,))
        alerts = []
        active_platforms = {board.collector.id for board in self.sources} or {identifier}
        for position, item in items:
            published = item["published_at"]
            prior = prior_items.get(item["id"])
            title, url = item["title"], item["url"]
            match_keys = {_title_key(candidate) for candidate in [title, *item.get("aliases", [])]}
            match_keys = {key for key in match_keys if key[0]}
            url_key = _url_key(url)
            known = prior["event_id"] if prior is not None else urls.get(url_key)
            event_id = min((candidate for candidate, existing in keys.items() if match_keys & existing), default=known)
            if known is not None and event_id is not None:
                event_id = min(known, event_id)
            if event_id is None:
                event_id = next((candidate for candidate, existing in keys.items()
                                 if any(_same_title(key, other) for key in match_keys for other in existing)), None)
            if event_id is None:
                event_id = db.execute("INSERT INTO events (title, quality, first_seen, last_seen) VALUES (?, ?, ?, ?)",
                                      (title, 0, now, now)).lastrowid
            else:
                db.execute("UPDATE events SET last_seen = MAX(last_seen, ?) WHERE id = ?", (now, event_id))
                if known is not None and known != event_id:
                    earlier = db.execute("SELECT first_seen, alerted_at, alert_reason FROM events WHERE id = ?", (known,)).fetchone()
                    db.execute("""
                        UPDATE events SET first_seen = MIN(first_seen, ?),
                            alert_reason = COALESCE(alert_reason, ?), alerted_at = COALESCE(alerted_at, ?) WHERE id = ?
                    """, (earlier["first_seen"], earlier["alert_reason"], earlier["alerted_at"], event_id))
            keys.setdefault(event_id, set()).update(match_keys)
            db.executemany("INSERT OR IGNORE INTO event_aliases VALUES (?, ?)",
                           ((event_id, alias) for alias in item.get("aliases", [])))
            if url_key:
                urls[url_key] = event_id
            rank = item.get("rank", position)
            old_rank = prior["rank"] if prior is not None else None
            gain = max(0, old_rank - rank) if old_rank and not bootstrap else 0
            db.execute("""
                INSERT INTO signals (source, item_id, event_id, title, url, url_key, published_at, first_seen, rank, rank_gain, summary)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, item_id) DO UPDATE SET event_id=excluded.event_id, title=excluded.title, url=excluded.url,
                    url_key=excluded.url_key, published_at=COALESCE(excluded.published_at, signals.published_at),
                    rank=excluded.rank, rank_gain=excluded.rank_gain, summary=excluded.summary
            """, (identifier, item["id"], event_id, title, url, url_key, published, now, rank, gain, item.get("summary", "")))
            if bootstrap:
                continue
            if rank <= 5 and (old_rank is None or old_rank > 5):
                reason = "进入热榜前 5"
            elif gain >= 5:
                reason = f"热榜上升 {gain} 位"
            else:
                current_boards = {row[0] for row in db.execute("""
                    SELECT DISTINCT source FROM signals JOIN sources ON source = sources.id
                    WHERE event_id = ? AND rank IS NOT NULL AND sources.kind = 'board'
                        AND sources.error IS NULL AND sources.data_at >= ?
                """, (event_id, now - BOARD_FRESHNESS))}
                if old_rank is not None or len(current_boards & active_platforms) < 2:
                    continue
                reason = "多个平台在榜"
            if db.execute("UPDATE events SET alerted_at = ?, alert_reason = ? WHERE id = ? AND alerted_at IS NULL",
                          (now, reason, event_id)).rowcount:
                alerts.append(event_id)
        return alerts


def monitor_snapshot(path: Path, limit: int = 15, *, boards: list[MonitorSource] | None = None,
                     now: float | None = None) -> dict:
    cutoff = (time.time() if now is None else now) - BOARD_FRESHNESS
    requested = {board.collector.id: board for board in boards} if boards is not None else None
    initial_sources = [{"id": board.collector.id, "label": board.collector.label, "time_basis": board.time_basis,
                        "checked_at": None, "data_at": None, "item_count": 0, "status": "pending", "error": None}
                       for board in (boards or [])]
    empty = {"version": 1, "checked_at": None, "sources": initial_sources, "events": [], "event_count": 0,
             "fresh_sources": 0, "freshness_seconds": BOARD_FRESHNESS}
    if not path.is_file():
        return empty
    with closing(_connect(path, read_only=True)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sources'").fetchone() is None:
            return empty
        stored = {row["id"]: dict(row) for row in db.execute("SELECT * FROM sources WHERE kind = 'board' ORDER BY id")}
        sources = [stored.get(row["id"], row) for row in initial_sources] if requested is not None else list(stored.values())
        current = {}
        for source in sources:
            board = requested.get(source["id"]) if requested is not None else None
            source["time_basis"] = board.time_basis if board is not None else "snapshot"
            code = source["error"]
            if code:
                source["status"] = "error"
                source["error"] = {"code": code, "message": ERROR_MESSAGES.get(code, ERROR_MESSAGES["collector_failed"])}
            elif source["data_at"] is not None:
                source["status"] = "fresh" if source["data_at"] >= cutoff else "stale"
            else:
                source["status"] = "pending"
            if source["status"] == "fresh":
                current[source["id"]] = source
        events = {}
        if current:
            slots = ",".join("?" for _ in current)
            for row in db.execute(f"""
                SELECT signals.*, events.first_seen AS event_first_seen, events.alerted_at, events.alert_reason
                FROM signals JOIN events ON events.id = signals.event_id
                WHERE rank IS NOT NULL AND source IN ({slots}) ORDER BY rank, item_id
            """, tuple(current)):
                event = events.setdefault(row["event_id"], {"id": row["event_id"], "first_seen": row["event_first_seen"],
                                          "alerted_at": row["alerted_at"], "alert_reason": row["alert_reason"], "signals": {}})
                source = current[row["source"]]
                signal = {key: row[key] for key in ("source", "title", "url", "rank", "rank_gain")}
                signal["summary"] = row["summary"] if "summary" in row.keys() else ""
                event["signals"].setdefault(row["source"], {**signal, "label": source["label"], "data_at": source["data_at"]})
    source_order = {source["id"]: index for index, source in enumerate(sources)}
    for event in events.values():
        signals = sorted(event["signals"].values(), key=lambda signal: (signal["rank"], source_order[signal["source"]]))
        event.update(signals=signals, title=signals[0]["title"], source_count=len(signals), best_rank=signals[0]["rank"],
                     rank_gain=max(signal["rank_gain"] for signal in signals))
    ordered = sorted(events.values(), key=lambda event: (-event["source_count"], event["best_rank"], -event["rank_gain"],
                     sum(signal["rank"] for signal in event["signals"]), source_order[event["signals"][0]["source"]], event["id"]))
    displayed = [{**event, "overall_rank": rank} for rank, event in enumerate(ordered[:limit], 1)]
    return {**empty, "checked_at": max((row["checked_at"] for row in sources if row["checked_at"]), default=None),
            "sources": sources, "fresh_sources": len(current), "events": displayed, "event_count": len(ordered)}
