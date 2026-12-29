"""Kuaishou public analysis card ingestion, idempotency and dashboard coverage."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from easel.trends.kuaishou_ingest import UPLOAD_PATH
from easel.trends.note_ingest import EXTENSION_ORIGIN, METRICS
from tests.test_hotspot_matrix_funnel import BASE, BOARD, URL, register, team, upload


def batch():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    at = now.isoformat()
    notes = []
    for i, (views, comments, likes, favorites, fans, rate, boost) in enumerate([
        (3686, 3, 21, 1, 1, 8.7, 979), (3058, 4, 12, 1, 0, 29.7, None), (3749, 7, 16, 4, 3, 21.6, 239),
    ]):
        published = (now - timedelta(days=1, minutes=i)).isoformat()
        metrics = dict.fromkeys(METRICS)
        metrics.update(views=views, comments=comments, likes=likes, favorites=favorites, followers_gained=fans)
        notes.append(dict(note_id=str(1000+i), title=f"演示作品{i}", published_at=published, published_text=published,
                          captured_at=at, note_type=2, visibility="unknown", link_status="missing",
                          metrics=metrics, raw_metrics=dict.fromkeys(METRICS), boost_views=boost, completion_rate_pct=rate))
    ids = [n["note_id"] for n in notes]
    return dict(schema_version="1.0", platform="kuaishou", source="kuaishou_public_article_dom",
                account_id="ks_" + "a"*32, batch_id=str(uuid4()), followers_count=13, started_at=at, finished_at=at,
                notes=notes, warnings=[], scope=dict(type="loaded_page", note_type="current_filter", published_from=None,
                published_to=None, platform_notice="公开作品"), completeness=dict(rows_complete=False, expected_total=None,
                collected_total=3, pages=[dict(page=1, count=3, captured_at=at)], links_complete=False, missing_link_ids=ids,
                missing_field_ids=ids, owner_only_ids=[], link_access_verified=False, complete=False))


def send(client, data, origin=EXTENSION_ORIGIN):
    return client.post(UPLOAD_PATH, json=data, headers={"Idempotency-Key": data["batch_id"], "Origin": origin})


def test_kuaishou_snapshot_and_repeated_page(team):
    desk, hq, sh = team
    data = batch()
    aid = register(hq, "kuaishou", "演示快手", platform_account=data["account_id"])
    assert send(hq, data).status_code == 201
    assert send(hq, data).status_code == 200
    assert send(hq, {**data, "followers_count": 15}).status_code == 409
    url = f"{BASE}/publishing-accounts/{aid}/kuaishou-works"
    assert sh.get(url).status_code == 404
    detail = hq.get(url).raise_for_status().json()
    assert detail["total"] == 3 and detail["followers_count"] == 13
    assert detail["summary"] == dict(views=10493, likes=49, comments=14, favorites=6, followers_gained=4,
                                     completion_rate_pct=20)
    assert detail["items"][0]["metrics"]["boost_views"] == 979
    board = hq.get(BOARD).raise_for_status().json()
    acc = board["by_account"][0]
    assert (acc["views"], acc["likes"], acc["comments"], acc["collects"]) == (10493,49,14,6)
    assert acc["shares"] is None and acc["followers_gained"] == 4 and acc["followers_count"] == 13
    assert board["macro"]["total_posts"] == 3
    assert all(w["work_uid"].startswith("ks:") for w in board["by_content"]["items"])
    assert hq.get(BOARD, params={"account_id":aid}).raise_for_status().json()["single_account"]["contents"]
    current = hq.get(URL, params={"platform":"kuaishou"}).raise_for_status().json()["by_platform"][0]
    assert current["sources"] == ["kuaishou_plugin"]
    assert current["views"] == 10493 and current["interactions"] is None
    assert current["native"]["completion_pct"] == 20.0
    later = (datetime.fromisoformat(data["finished_at"]) + timedelta(seconds=2)).isoformat()
    data.update(batch_id=str(uuid4()), started_at=later, finished_at=later, followers_count=0)
    for row in data["notes"]:
        row["captured_at"] = later
    data["completeness"]["pages"][0]["captured_at"] = later
    data["notes"][0]["metrics"]["views"] += 10
    assert send(hq,data).status_code == 201
    assert hq.get(BOARD).json()["macro"]["views"] == 10503
    assert hq.get(url).json()["followers_count"] == 0
    with desk.archive.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM desk_account_follower_logs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM desk_kuaishou_notes").fetchone()[0] == 3


def test_kuaishou_report_overlap(team):
    _, hq, _ = team
    data = batch()
    aid = register(hq, "kuaishou", "演示快手", platform_account=data["account_id"])
    send(hq, data).raise_for_status()
    published = datetime.fromisoformat(data["notes"][0]["published_at"]).astimezone(timezone(timedelta(hours=8)))
    upload(hq, aid, f"555,演示作品0,{published:%Y-%m-%d %H:%M},100,6000,2,1,7,1,12,视频,\n")
    board = hq.get(BOARD).raise_for_status().json()
    assert board["macro"]["total_posts"] == 3 and board["macro"]["views"] == 10493
    assert board["by_account"][0]["shares"] == 7
    funnel = hq.get(URL).raise_for_status().json()["overall"]
    assert funnel["posts"] == 3 and funnel["impressions"] == 6000
    assert funnel["coverage"]["interactions"]["count"] == 1


def test_kuaishou_rejects_unverified_batches(team):
    _, hq, sh = team
    data = batch()
    assert send(hq,data).status_code == 409
    register(hq, "kuaishou", "演示快手", platform_account=data["account_id"])
    assert send(hq,data,origin="https://cp.kuaishou.com").status_code == 403
    assert send(sh,data).status_code in (403,409)
    for change in [{"visibility":"owner_only"}, {"completion_rate_pct":101}, {"boost_views":-1},
                   {"note_id":"1001"}, {"metrics":{**data["notes"][0]["metrics"],"views":"1万"}}]:
        assert send(hq,{**data,"notes":[{**data["notes"][0], **change}, *data["notes"][1:]]}).status_code == 422
    assert send(hq,{**data,"followers_count":False}).status_code == 422
    assert hq.get(BOARD).json()["macro"]["total_posts"] == 0


def test_kuaishou_owner_can_update_generated_code(team):
    _, hq, _ = team
    data = batch()
    aid = register(hq, "kuaishou", "演示快手", platform_account=data["account_id"])
    send(hq, data).raise_for_status()
    url = f"{BASE}/publishing-accounts/{aid}"
    current = hq.get(url).json()["account"]
    new_id = "ks_" + "b"*32
    changed = {**data, "batch_id":str(uuid4()), "account_id":new_id, "followers_count":None}
    assert send(hq,changed).status_code == 409
    hq.put(url, json=dict(platform="kuaishou", name=current["name"], positioning=current["positioning"],
                          platform_account=new_id,revision=current["revision"])).raise_for_status()
    assert send(hq,changed).status_code == 201
    assert send(hq,data).status_code == 409
    detail = hq.get(url+"/kuaishou-works").json()
    assert detail["total"] == 3 and detail["followers_count"] == 13


def test_kuaishou_summary_counts_all_pages(team):
    _, hq, _ = team
    data = batch()
    aid = register(hq, "kuaishou", "演示快手", platform_account=data["account_id"])
    for i in range(11):
        data["batch_id"] = str(uuid4())
        data["completeness"]["pages"][0]["page"] = i+1
        for j,note in enumerate(data["notes"]):
            note["note_id"] = str(1000+3*i+j)
            note["title"] = f"作品{i}-{j}"
        ids = [n["note_id"] for n in data["notes"]]
        data["completeness"].update(missing_link_ids=ids,missing_field_ids=ids)
        send(hq,data).raise_for_status()
    url = f"{BASE}/publishing-accounts/{aid}/kuaishou-works"
    first = hq.get(url).json()
    assert first["total"] == 33 and first["next_offset"] == 30
    assert first["summary"]["views"] == 10493*11
    last = hq.get(url+"?offset=30").json()
    assert last["next_offset"] is None
    assert len({w["note_id"] for w in first["items"]+last["items"]}) == 33


def test_profile_overview(team):
    from easel.trends.kuaishou_overview import UPLOAD_PATH as profile_path
    _, hq, sh = team
    data = batch()
    aid = register(hq,"kuaishou","演示快手",platform_account=data["account_id"])
    payload = {k:data[k] for k in ("schema_version","platform","batch_id","account_id","followers_count")}
    payload.update(source="kuaishou_profile",captured_at=data["finished_at"],period_days=7,followers_display=None,
                   metrics=dict(views="1万",likes=49,net_fans=12,completion_pct=15.6,comments=14,shares=1),
                   yesterday=dict(views=8,likes=4,net_fans=-2,comments=1,shares=0))

    def post(client, **change):
        return client.post(profile_path,json={**payload,**change},headers={
            "Origin":EXTENSION_ORIGIN,"Idempotency-Key":payload["batch_id"]})

    assert post(sh).status_code == 409
    assert post(hq,period_days=1).status_code == 422
    assert post(hq,metrics={**payload["metrics"],"views":"坏数据"}).status_code == 422
    assert post(hq).status_code == 201
    assert post(hq).json()["duplicate"]
    assert post(hq,followers_count=10).status_code == 409
    for days in (30,90):
        payload.update(batch_id=str(uuid4()),period_days=days,followers_count=None,followers_display="1.2万")
        assert post(hq).status_code == 201
    path = f"{BASE}/publishing-accounts/{aid}/kuaishou-overviews"
    assert sh.get(path).status_code == 404
    items = hq.get(path).json()["items"]
    assert {r["period_days"] for r in items} == {7,30,90}
    assert items[0]["metrics"]["views"] == "1万" and items[0]["yesterday"]["net_fans"] == -2
    account = hq.get(BOARD).json()["by_account"][0]
    assert account["followers_count"] == 13 and account["views"] == 0 and account["total_posts"] == 0
