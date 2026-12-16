from secrets import token_hex

import pytest
from fastapi.testclient import TestClient

from easel.trends.archive import HOUR, HotspotArchive, iso
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.event_groups import annotate_event_groups


def groups(*titles, gap=0, summary=""):
    topics = [{"topic_id": i, "title": title, "last_seen_at": iso(i * gap * HOUR)}
              for i, title in enumerate(titles, 1)]
    annotate_event_groups(topics, {1: summary})
    return [topic.get("event_group_id", topic["topic_id"]) for topic in topics]


@pytest.mark.parametrize("title,follow_up", [
    ("医保局通报集采药支付新规", "医保局通报集采药支付新规，未来5年将逐步实现定额报销，如何解读？"),
    ("甘肃会宁地震救援进展", "甘肃会宁地震后各方救灾物资运抵震区"),
    ("90后女子靠AI宠物视频月入超10万", "90后靠AI宠物视频月入超10万元"),
    ("DeepSeek发布V4.1新模型", "如何评价 Deepseek V4.1-Flash-1214？"),
])
def test_follow_ups_share_one_ranking_slot(title, follow_up):
    assert groups(title, follow_up, gap=24) == [1, 1]
    assert groups(title, follow_up, gap=49) == [1, 2]


@pytest.mark.parametrize("title,other", [
    ("中央气象台继续发布暴雪黄色预警", "安徽阜阳变更发布暴雪黄色预警"),
    ("北京发布暴雪橙色预警", "上海发布暴雪橙色预警"),
    ("DeepSeek发布V4.1新模型", "DeepSeek发布V4.2新模型"),
    ("GPT-6.3 Astra能听出骰子落点", "博主用GPT-6.3Astra复原圆明园"),
    ("医保局通报集采药支付新规", "国家医保局已追回医保基金312亿"),
    ("如何看待长期失眠", "如何看待青少年睡眠不足"),
])
def test_different_events_stay_separate(title, other):
    assert groups(title, other) == [1, 2]


def test_summary_corroborates_but_cannot_link_unrelated_headlines():
    assert groups("OpenAI 发布新工具，AI 操作电脑速度提升26倍", "ChatGPT能替人操作电脑了",
                  "全新语音功能上线", summary="ChatGPT 可通过全新语音功能操作自己的电脑") == [1, 1, 3]


def test_no_transitive_merges():
    assert groups("甘肃会宁地震救援进展", "甘肃会宁地震救援进展及暴雪天气交通管制",
                  "暴雪天气交通管制最新进展") == [1, 1, 3]


def test_spotlight_grouping_is_opt_in_and_preserves_original_topics(tmp_path):
    path = tmp_path / "archive.db"
    archive = HotspotArchive(path)
    snapshot = 500000 * HOUR
    with archive.connect() as db:
        db.execute("INSERT INTO hourly_runs VALUES (?, ?, ?)", (snapshot, snapshot, snapshot))
        for platform, topic, title in [("weibo", 1, "医保局通报集采药支付新规"),
                                       ("zhihu", 2, "如何解读医保局通报的集采药支付新规？")]:
            db.execute("INSERT INTO hourly_sources VALUES (?, ?, ?, '', '', 'fresh', 'snapshot', ?, ?, NULL, 1)",
                       (snapshot, platform, platform, snapshot, snapshot))
            db.execute("INSERT INTO hourly_entries VALUES (?, ?, 'a', ?, 1, ?, '', '')",
                       (snapshot, platform, topic, title))
    settings = CloudSettings(path, token_hex(), token_hex())
    with TestClient(create_app(settings, schedule=False)) as client:
        def fetch(**params):
            response = client.get(f"/api/v1/spotlight/{snapshot}", params={"hours": 24, **params},
                                  headers={"Authorization": "Bearer " + settings.read_token})
            assert response.status_code == 200
            return response.json()["topics"]

        original = fetch()
        grouped = fetch(group_events=True)
        assert [topic["topic_id"] for topic in grouped] == [1, 2]
        assert grouped[1].pop("event_group_id") == 1
        assert grouped == original
        assert fetch(platform="zhihu", group_events=True) == [original[1]]
        assert fetch() == original
