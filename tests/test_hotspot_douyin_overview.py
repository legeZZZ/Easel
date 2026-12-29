from datetime import datetime, timedelta
from uuid import uuid4

from easel.trends.douyin_overview import UPLOAD_PATH, SHANGHAI
from easel.trends.note_ingest import EXTENSION_ORIGIN
from tests.test_hotspot_matrix_funnel import team, register, BASE, BOARD


def test_home(team):
    _, hq, sh = team
    aid = register(hq, "douyin", "演示", platform_account="12345")
    now = datetime.now(SHANGHAI)
    end = now.date()-timedelta(days=1)
    data = dict(schema_version="1.0", source="douyin_home", platform="douyin", account_id="12345",
                batch_id=str(uuid4()), captured_at=now.isoformat(), period_days=30, start_date=(end-timedelta(days=29)).isoformat(),
                end_date=end.isoformat(), fan_index=22, followers_count=None,
                metrics=dict(views=0, profile_views=2, likes=0, comments=0, shares=0, net_fans=-2))

    def send(client, **change):
        return client.post(UPLOAD_PATH, json={**data,**change},headers={"Origin":EXTENSION_ORIGIN,"Idempotency-Key":data["batch_id"]})

    path = f"{BASE}/publishing-accounts/{aid}/douyin-overviews"
    assert send(sh).status_code in (403,409)
    assert send(hq,period_days=1).status_code == 422
    assert send(hq,fan_index=-1).status_code == 422
    assert send(hq).status_code == 201
    assert send(hq).json()["duplicate"]
    assert send(hq,fan_index=23).status_code == 409
    assert sh.get(path).status_code == 404
    assert hq.get(BOARD).json()["by_account"][0]["followers_count"] is None
    data.update(batch_id=str(uuid4()),period_days=1,start_date=end.isoformat(),metrics=None,followers_count=101,fan_index=None)
    assert send(hq).status_code == 201
    rows = {r["period_days"]:r for r in hq.get(path).json()["items"]}
    assert rows[30]["metrics"]["net_fans"] == -2 and rows[30]["fan_index"] == 22
    assert rows[1]["metrics"] is None
    acc = hq.get(BOARD).json()["by_account"][0]
    assert acc["followers_count"] == 101 and acc["total_posts"] == 0
