"""Synthetic end-to-end funnel fixtures. No network or production database."""
import csv
import io
from datetime import datetime
from secrets import token_hex

import pytest
from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.matrix_dashboard import SHANGHAI, resolve_matrix_window
from easel.trends.note_ingest import EXTENSION_ORIGIN, UPLOAD_PATH
from tests.test_hotspot_enterprise_hub import (
    NOTE_PRIV, NOTE_PUB, XHS_PROFILE_SH, build_xhs_batch, build_xhs_note,
)

BASE = "/api/v1/desk"
BOARD = BASE + "/matrix-dashboard"
URL = BOARD + "/funnel"
DATES = {"time_range": "custom", "start_date": "2026-12-01", "end_date": "2026-12-31"}
HEADER = "作品ID,作品标题,发布时间,播放量,曝光量,点赞量,评论量,分享量,涨粉量,收藏量,作品类型,推荐量\n"


@pytest.fixture
def team(tmp_path):
    path = tmp_path / "funnel.sqlite3"
    desk = EditorialDesk(HotspotArchive(path))
    app = create_app(CloudSettings(path, token_hex(), token_hex(), team_owner_username="hq"), schedule=False)
    with TestClient(app, base_url="https://testserver") as hq, TestClient(app, base_url="https://testserver") as sh:
        actor = None
        for client, name, org in [(hq, "hq", "总部"), (sh, "sh", "上海")]:
            invite = desk.invite(name, name, "admin", actor, org=org)
            actor = client.post(BASE + "/activate", json={"code": invite["code"],
                                "password": "FunnelTest2026!"}).raise_for_status().json()
        yield desk, hq, sh


def register(client, platform, name, **kwargs):
    account = {"name": name, "platform": platform, "positioning": "健康科普内容",
               "platform_account": "test_" + platform, **kwargs}
    return client.post(BASE + "/publishing-accounts", json=account).raise_for_status().json()["id"]


def upload(client, aid, rows):
    return client.post(BOARD + "/import", params={"publishing_account_id": aid},
                       content=(HEADER + rows).encode()).raise_for_status()


def get(client, suffix="", **params):
    return client.get(URL + suffix, params={**DATES, **params}).raise_for_status().json()


def test_pairing_coverage_and_export(team):
    desk, hq, sh = team
    assert get(hq)["overall"]["views"] is None
    wx = register(sh, "wechat_channels", "=测试视频号")
    ks = register(hq, "kuaishou", "总部快手")
    rows = ("11,有效作品,2026-12-01 00:00,100,1000,2,1,1,-1,12,视频,8\n"
            "12,缺值,2026-12-31 23:59,400,,2,,0,,1,图文,0\n"
            "13,零值,2026-12-05 12:00,0,0,0,0,0,0,0,视频,0\n"
            "14,时间未知,,8888,10000,80,9,0,1,0,视频,9\n"
            "15,上月,2026-11-30 23:59,999,2000,2,1,1,0,0,视频,0\n")
    upload(sh, wx, rows)
    upload(sh, wx, rows)
    upload(hq, ks, "22,快手作品,2026-12-10 12:00,500,,0,0,0,,0,视频,\n")
    with desk.write() as db:
        db.executemany("INSERT INTO desk_account_follower_logs VALUES (?,?,?,1)",
                       [(wx, "2026-12-01", 99), (wx, "2026-12-31", 110)])
    board = get(hq)
    total = board["overall"]
    assert total["views"] == sum(r["views"] for r in board["by_org"]) == 1000
    assert sum(r["contribution_pct"] for r in board["by_org"]) == 100
    assert total["posts"] == 4 and board["scope"]["undated_posts"] == 1
    assert total["coverage"]["interactions"]["count"] == 3
    assert total["coverage"]["followers_gained"]["pct"] == 50
    assert total["interactions"] == 4 and total["account_net_fans"] == 11
    assert total["rates"]["interaction_pct"]["value"] == round(4 / 600 * 100, 4)
    assert total["rates"]["view_exposure_pct"]["value"] == 10
    assert total["rates"]["followers_per_1000"]["value"] == -10
    assert board["by_platform"][2]["native"]["recommends"] == 8
    assert get(hq, content_type="image_text")["overall"]["interactions"] is None
    report = get(hq, "/export", content_type="video")
    assert report["csv_content"].startswith("\ufeff")
    records = list(csv.DictReader(io.StringIO(report["csv_content"][1:])))
    assert int(records[0]["观看"]) == get(hq, content_type="video")["overall"]["views"] == 600
    assert any(r["账号"] == "'=测试视频号" for r in records)
    assert "2026-12-31" in report["briefing_text"] and "视频" in report["briefing_text"]
    assert "contribution_pct" not in get(sh)["by_org"][0]
    assert get(sh, "/details")["total"] == 1
    for suffix in ("", "/details", "/export"):
        assert sh.get(URL + suffix, params={"org": "北京"}).status_code == 403
        assert sh.get(URL + suffix, params={"account_id": ks}).status_code == 404
        assert "总部快手" not in str(get(sh, suffix))


def test_private_and_supplement(team):
    _, hq, sh = team
    aid = register(sh, "xiaohongshu", "科普笔记", profile_url="https://www.xiaohongshu.com/user/profile/" + XHS_PROFILE_SH)
    when = "2026-12-09T08:00:00Z"
    public = build_xhs_note(NOTE_PUB, XHS_PROFILE_SH, when, when, followers=None, views=100, likes=0)
    private = build_xhs_note(NOTE_PRIV, XHS_PROFILE_SH, when, when, visibility="owner_only")
    batch = build_xhs_batch([public, private], XHS_PROFILE_SH, when)
    sh.post(UPLOAD_PATH, json=batch, headers={"Origin": EXTENSION_ORIGIN,
            "Idempotency-Key": batch["batch_id"]}).raise_for_status()
    upload(sh, aid, f"{NOTE_PUB},公开,2026-12-09 16:00,999,10000,56,8,2,5,3,图文,\n"
                    f"{NOTE_PRIV},私密,2026-12-09 16:00,77777,,3,4,1,5,3,图文,\n"
                    f",{private['title']},2026-12-09 16:00,77777,,3,4,1,5,3,图文,\n")
    for client in (hq, sh):
        row = get(client)["overall"]
        assert row["posts"] == 1 and row["views"] == 100 and row["followers_gained"] == 5
        works = get(client, "/details", dimension="content")
        assert works["total"] == 1 and works["items"][0]["likes"] == 0
        assert works["items"][0]["public_url"] is None
        assert get(client, "/export")["content_count"] == 1
        diagnosis = get(client, "/diagnosis", stage="view_interaction", dimension="content")
        assert diagnosis["total"] == 1 and NOTE_PRIV not in str(diagnosis)
        assert diagnosis["examples"][0]["benchmarks"][0]["work"]["public_url"] is None


def test_full_window_legacy_and_paging(team):
    desk, hq, _ = team
    aid = register(hq, "douyin", "抖音科普")
    upload(hq, aid, "".join(f"{i},视频{i},2026-12-12 12:00,1,,0,0,0,,0,视频,\n" for i in range(501)))
    with desk.write() as db:
        db.execute("UPDATE desk_platform_contents SET available_fields=NULL WHERE content_key='1'")
    total = get(hq)["overall"]
    assert total["views"] == 501 and total["legacy_posts"] == 1
    assert total["coverage"]["interactions"]["count"] == 500
    assert total["rates"]["interaction_pct"]["value"] == 0
    assert total["rates"]["followers_per_1000"]["value"] is None
    assert len(get(hq, "/details", dimension="content", offset=500)["items"]) == 1
    assert get(hq, "/export")["content_count"] == 501
    assert get(hq, start_date="2026-11-30", end_date="2026-11-30")["overall"]["published_accounts"] == 0


def test_calendar():
    now = datetime(2024, 3, 1, 0, 1, tzinfo=SHANGHAI).timestamp()
    assert str(resolve_matrix_window("last_month", None, None, now)[1]) == "2024-02-29"
    now = datetime(2026, 1, 5, 0, 1, tzinfo=SHANGHAI).timestamp()
    start, end, *_ = resolve_matrix_window("last_week", None, None, now)
    assert (str(start), str(end)) == ("2025-12-29", "2026-01-04")


def test_migration_and_douyin_supplement(team):
    from easel.trends.douyin_ingest import UPLOAD_PATH as DY_PATH
    from easel.trends.matrix_dashboard import ensure_matrix_dashboard_schema
    from tests.test_hotspot_douyin_ingest import NID, PRIVATE, SEC, payload

    desk, hq, _ = team
    aid = register(hq, "douyin", "抖音科普", profile_url="https://www.douyin.com/user/" + SEC)
    with desk.write() as db:
        db.execute("ALTER TABLE desk_platform_contents DROP COLUMN available_fields")
        db.execute("""INSERT INTO desk_platform_contents(publishing_account_id,content_key,platform,content_type,
                      title,published_at,updated_at) VALUES (?,'old','douyin','video','旧作品','2026-12-04',1)""", (aid,))
    ensure_matrix_dashboard_schema(desk)
    ensure_matrix_dashboard_schema(desk)
    assert get(hq)["overall"]["legacy_posts"] == 1
    batch = payload(private=True)
    hq.post(DY_PATH, json=batch, headers={"Origin": EXTENSION_ORIGIN,
            "Idempotency-Key": batch["batch_id"]}).raise_for_status()
    upload(hq, aid, f"{NID},抖音作品,2026-12-12 16:00,400,800,80,1,2,0,4,视频,\n"
                    f"{PRIVATE},私密作品,2026-12-12 16:00,10000,25000,3,0,0,8,8,视频,\n")
    record = get(hq, account_id=aid, platform="douyin")["overall"]
    assert record["posts"] == 2 and record["views"] == 100
    assert record["impressions"] == 800 and record["followers_gained"] == 0
    assert record["interactions"] == 3
    assert record["rates"]["view_exposure_pct"]["value"] == 12.5
    assert record["rates"]["followers_per_1000"]["value"] == 0
    assert get(hq, "/details", account_id=aid, dimension="content")["total"] == 2


def test_zero_denominator_and_time_filters(team):
    _, hq, _ = team
    aid = register(hq, "kuaishou", "小吴说健康")
    upload(hq, aid, "22,快手作品,2026-12-10 12:00,0,0,0,0,0,0,0,视频,\n")
    result = get(hq)["overall"]
    assert result["views_per_post"] == 0 and result["followers_gained"] == 0
    assert all(item["value"] is None for item in result["rates"].values())
    for shortcut in ("last_week", "last_month"):
        assert get(hq, time_range=shortcut)["scope"]["start_day"] == hq.get(
            BOARD, params={"time_range": shortcut}).raise_for_status().json()["scope"]["start_day"]
    assert hq.get(URL, params={"time_range": "custom"}).status_code == 422
