"""Team-wide Xiaohongshu account data overview (Paradigm A) and note-level 7/30-day trends."""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import Field

from .desk import DeskError, EditorialDesk
from .note_ingest import sync_time

SHANGHAI = timezone(timedelta(hours=8))
STALE_SECONDS = 24 * 3600
PositiveID = Annotated[int, Field(gt=0, le=9223372036854775807)]
SUM_FIELDS = ("impressions", "views", "likes", "comments", "favorites", "shares", "followers_gained")


def shanghai_day(iso_text: str) -> date:
    return datetime.fromisoformat(iso_text).astimezone(SHANGHAI).date()


def shanghai_day_from_epoch(ts: float) -> date:
    return datetime.fromtimestamp(ts, SHANGHAI).date()


def weighted_ctr(records: list[dict]) -> float | None:
    weighted_num = 0.0
    weighted_den = 0
    plain: list[float] = []
    for rec in records:
        ctr = rec.get("cover_click_rate")
        if ctr is None:
            continue
        plain.append(float(ctr))
        imp = rec.get("impressions")
        if imp is not None and imp > 0:
            weighted_num += imp * float(ctr)
            weighted_den += imp
    if weighted_den > 0:
        return round(weighted_num / weighted_den, 6)
    if plain:
        return round(sum(plain) / len(plain), 6)
    return None


def accounts_overview_router(desk: EditorialDesk, account_dep) -> APIRouter:
    router = APIRouter(prefix="/accounts-overview")

    @router.get("")
    def overview(days: Literal["7", "30"] = "7", actor: dict = Depends(account_dep)):
        window_days = int(days)
        now_ts = time.time()
        today = datetime.fromtimestamp(now_ts, SHANGHAI).date()
        start_day = today - timedelta(days=window_days - 1)
        day_list = [start_day + timedelta(days=idx) for idx in range(window_days)]
        day_index = {d: idx for idx, d in enumerate(day_list)}
        date_labels = [d.strftime("%m/%d") for d in day_list]

        actor_org = actor.get("org") or "总部"
        org_filter = None if actor_org == "总部" else actor_org
        with desk.archive.connect() as db:
            db.execute("BEGIN")
            accounts = db.execute("""
                SELECT p.id, p.owner_id, a.display_name AS owner_name, p.name, p.positioning
                FROM desk_publishing_accounts p
                JOIN desk_accounts a ON a.id = p.owner_id
                WHERE p.platform = 'xiaohongshu' AND p.active = 1
                  AND (? IS NULL OR p.org = ?)
                ORDER BY p.id
            """, (org_filter, org_filter)).fetchall()

            items = []
            all_window_notes: list[dict] = []
            macro_totals = {field: 0 for field in ("posts", *SUM_FIELDS)}
            stale_count = 0

            for acc in accounts:
                acc_id = acc["id"]
                is_owner = acc["owner_id"] == actor["id"]

                if is_owner:
                    sync_row = db.execute(
                        "SELECT MAX(received_at) AS last_sync FROM desk_xhs_batches WHERE account_id = ?",
                        (acc_id,),
                    ).fetchone()
                else:
                    sync_row = db.execute("""
                        SELECT MAX(b.received_at) AS last_sync
                        FROM desk_xhs_batches b
                        WHERE b.account_id = ? AND EXISTS (
                            SELECT 1 FROM desk_xhs_observations o
                            JOIN desk_xhs_notes n ON n.account_id = o.account_id AND n.note_id = o.note_id
                            WHERE o.batch_id = b.batch_id AND n.owner_only = 0
                        )
                    """, (acc_id,)).fetchall()[0]

                last_sync_ts = sync_row["last_sync"] if sync_row else None
                has_data = last_sync_ts is not None
                sync_stale = (not has_data) or ((now_ts - float(last_sync_ts)) > STALE_SECONDS)
                if sync_stale:
                    stale_count += 1

                note_rows = db.execute("""
                    SELECT n.note_id, o.published_at, o.impressions, o.views, o.cover_click_rate,
                           o.likes, o.comments, o.favorites, o.shares, o.followers_gained
                    FROM desk_xhs_notes n
                    JOIN desk_xhs_observations o ON o.batch_id = n.latest_batch_id AND o.note_id = n.note_id
                    WHERE n.account_id = ? AND (? OR n.owner_only = 0)
                """, (acc_id, is_owner)).fetchall()

                total_note_count = len(note_rows)
                buckets: list[list[dict]] = [[] for _ in range(window_days)]
                acc_window_notes: list[dict] = []

                for nrow in note_rows:
                    try:
                        pub_day = shanghai_day(nrow["published_at"])
                    except ValueError:
                        continue
                    idx = day_index.get(pub_day)
                    if idx is not None:
                        rec = dict(nrow)
                        buckets[idx].append(rec)
                        acc_window_notes.append(rec)
                        all_window_notes.append(rec)

                totals = {"posts": len(acc_window_notes)}
                for field in SUM_FIELDS:
                    totals[field] = sum((rec[field] or 0) for rec in acc_window_notes)
                    macro_totals[field] += totals[field]
                macro_totals["posts"] += totals["posts"]
                totals["ctr"] = weighted_ctr(acc_window_notes)

                if not has_data:
                    daily = {key: [None] * window_days for key in ("posts", *SUM_FIELDS, "ctr")}
                else:
                    daily = {
                        "posts": [len(bucket) for bucket in buckets],
                        "ctr": [weighted_ctr(bucket) for bucket in buckets],
                    }
                    for field in SUM_FIELDS:
                        daily[field] = [sum((rec[field] or 0) for rec in bucket) for bucket in buckets]

                items.append({
                    "account_id": acc_id,
                    "name": acc["name"],
                    "owner_id": acc["owner_id"],
                    "owner_name": acc["owner_name"],
                    "is_owner": is_owner,
                    "has_data": has_data,
                    "total_note_count": total_note_count,
                    "last_sync_at": sync_time(float(last_sync_ts)) if has_data else None,
                    "sync_stale": sync_stale,
                    "totals": totals,
                    "daily": daily,
                })

        macro = {
            "account_count": len(accounts),
            **macro_totals,
            "ctr": weighted_ctr(all_window_notes),
        }
        return {
            "days": window_days,
            "start_day": start_day.isoformat(),
            "end_day": today.isoformat(),
            "dates": date_labels,
            "stale_account_count": stale_count,
            "macro": macro,
            "items": items,
        }

    @router.get("/{account_id}/notes")
    def account_notes(
        account_id: PositiveID,
        days: Literal["7", "30"] = "7",
        actor: dict = Depends(account_dep),
    ):
        window_days = int(days)
        today = datetime.fromtimestamp(time.time(), SHANGHAI).date()
        start_day = today - timedelta(days=window_days - 1)
        day_list = [start_day + timedelta(days=idx) for idx in range(window_days)]
        day_index = {d: idx for idx, d in enumerate(day_list)}
        date_labels = [d.strftime("%m/%d") for d in day_list]
        window_start_ts = datetime(start_day.year, start_day.month, start_day.day, tzinfo=SHANGHAI).timestamp()

        actor_org = actor.get("org") or "总部"
        with desk.archive.connect() as db:
            db.execute("BEGIN")
            acc = db.execute("""
                SELECT id, owner_id, platform, name, positioning, org
                FROM desk_publishing_accounts
                WHERE id = ? AND platform = 'xiaohongshu'
            """, (account_id,)).fetchone()
            if not acc or (actor_org != "总部" and (acc["org"] or "总部") != actor_org):
                raise DeskError("未找到该小红书账号", 404)

            is_owner = acc["owner_id"] == actor["id"]
            rows = db.execute("""
                SELECT n.note_id, n.owner_only, o.title, o.published_at, o.public_url, o.note_type,
                       b.received_at, o.impressions, o.views, o.cover_click_rate,
                       o.likes, o.comments, o.favorites, o.shares, o.followers_gained,
                       o.average_view_seconds,
                       (SELECT count(*) FROM desk_xhs_observations h
                        WHERE h.account_id = n.account_id AND h.note_id = n.note_id) AS observation_count
                FROM desk_xhs_notes n
                JOIN desk_xhs_observations o ON o.batch_id = n.latest_batch_id AND o.note_id = n.note_id
                JOIN desk_xhs_batches b ON b.batch_id = o.batch_id
                WHERE n.account_id = ? AND (? OR n.owner_only = 0)
                ORDER BY o.published_at DESC, n.note_id
                LIMIT 100
            """, (account_id, is_owner)).fetchall()

            note_ids = [r["note_id"] for r in rows]
            trends_by_note: dict[str, list[int | None]] = {
                nid: [None] * window_days for nid in note_ids
            }

            if note_ids:
                obs_rows = db.execute("""
                    SELECT o.note_id, b.received_at, o.views
                    FROM desk_xhs_observations o
                    JOIN desk_xhs_batches b ON b.batch_id = o.batch_id
                    JOIN desk_xhs_notes n ON n.account_id = o.account_id AND n.note_id = o.note_id
                    WHERE o.account_id = ? AND (? OR n.owner_only = 0) AND b.received_at >= ?
                        AND o.note_id IN (SELECT value FROM json_each(?))
                    ORDER BY b.received_at ASC, o.batch_id ASC
                """, (account_id, is_owner, window_start_ts, json.dumps(note_ids))).fetchall()

                for obs in obs_rows:
                    nid = obs["note_id"]
                    series = trends_by_note.get(nid)
                    if series is None or obs["views"] is None:
                        continue
                    idx = day_index.get(shanghai_day_from_epoch(float(obs["received_at"])))
                    if idx is not None:
                        series[idx] = int(obs["views"])

        notes_out = []
        for r in rows:
            nid = r["note_id"]
            series = trends_by_note[nid]
            valid_points = [pt for pt in series if pt is not None]
            try:
                in_window = start_day <= shanghai_day(r["published_at"]) <= today
            except ValueError:
                in_window = False

            notes_out.append({
                "note_id": nid,
                "title": r["title"],
                "published_at": r["published_at"],
                "received_at": sync_time(float(r["received_at"])),
                "note_type": r["note_type"],
                "owner_only": bool(r["owner_only"]),
                "public_url": r["public_url"] if is_owner else None,
                "in_window": in_window,
                "observation_count": r["observation_count"],
                "single_snapshot": len(valid_points) <= 1,
                "trend_views": series,
                "metrics": {
                    "impressions": r["impressions"],
                    "views": r["views"],
                    "ctr": r["cover_click_rate"],
                    "likes": r["likes"],
                    "comments": r["comments"],
                    "favorites": r["favorites"],
                    "shares": r["shares"],
                    "followers_gained": r["followers_gained"],
                    "average_view_seconds": r["average_view_seconds"],
                },
            })

        return {
            "account": {
                "id": acc["id"],
                "name": acc["name"],
                "positioning": acc["positioning"],
                "is_owner": is_owner,
            },
            "days": window_days,
            "dates": date_labels,
            "items": notes_out,
        }

    return router
