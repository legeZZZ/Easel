import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from easel.trends.monitor import BOARD_FRESHNESS, SCHEMA, MonitorSource, TrendMonitor, monitor_snapshot
from easel.trends.newsnow import parse_newsnow
from easel.trends.protocol import validate_payload
from easel.trends.report import render_markdown
from easel.trends.social_boards import parse_board
from easel.trends.sources import Source


NOW = 1795510000


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def source(identifier):
    return MonitorSource(Source(identifier, identifier, "rss", True, 10, 120, 3600, {}))


def snapshot(now, *topics):
    return validate_payload({"version": 1, "fetched_at": iso(now),
                             "items": [{"title": topic} if isinstance(topic, str) else topic for topic in topics]})


class TrendMonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "events.db"
        self.a, self.b = source("weibo"), source("toutiao")
        self.monitor = TrendMonitor(self.path, [self.a, self.b], {})

    def test_board_alias_merges_matching_topics_and_preserves_display_titles(self):
        title = "外交部回应‘黄仁勋重回英伟达’"
        other = {"title": "中方回应黄仁勋复职", "aliases": ["外交部回应黄仁勋重返英伟达"], "rank": 1}
        self.assertEqual(self.monitor.record(self.b, snapshot(NOW, other), observed=NOW), [])
        self.assertEqual(self.monitor.record(self.a, snapshot(NOW, title, "英伟达宣布黄仁勋复职"), observed=NOW + 1), [])
        result = monitor_snapshot(self.path, boards=[self.a, self.b], now=NOW + 2)
        self.assertEqual(result["event_count"], 2)
        top = result["events"][0]
        self.assertEqual((top["title"], top["source_count"], top["best_rank"]), (title, 2, 1))
        self.assertEqual([signal["title"] for signal in top["signals"]], [title, other["title"]])

    def test_rank_and_alert_survive_restart_but_failed_board_stops_counting(self):
        title = "某城市发布首批无人驾驶公交线路"
        self.assertEqual(self.monitor.record(self.a, snapshot(NOW, {"title": title, "rank": 9}), observed=NOW), [])
        first = self.monitor.record(self.a, snapshot(NOW + 30, {"title": title, "rank": 3}), observed=NOW + 30)
        self.assertEqual(len(first), 1)
        restarted = TrendMonitor(self.path, [self.a, self.b], {})
        self.assertEqual(restarted.record(self.a, snapshot(NOW + 30, title), observed=NOW + 31), [])
        self.assertEqual(restarted.record(self.b, snapshot(NOW + 32, "另一话题"), observed=NOW + 32), [])
        self.assertEqual(restarted.record(self.b, snapshot(NOW + 33, title), observed=NOW + 33), [])
        result = monitor_snapshot(self.path, now=NOW + 34)
        event = result["events"][0]
        self.assertEqual((event["id"], event["alerted_at"], event["source_count"]), (first[0], NOW + 30, 2))
        weibo_signal = next(signal for signal in event["signals"] if signal["source"] == "weibo")
        self.assertEqual((weibo_signal["rank"], weibo_signal["rank_gain"]), (3, 6))
        restarted.record(self.a, None, "timeout", observed=NOW + 35)
        result = monitor_snapshot(self.path, now=NOW + 36)
        self.assertEqual(result["events"][0]["source_count"], 1)
        self.assertEqual(next(row for row in result["sources"] if row["id"] == "weibo")["status"], "error")

    def test_old_snapshots_removed_topics_and_historic_announcements_stay_out(self):
        title = "仍在榜的话题"
        self.monitor.record(self.a, snapshot(NOW, title, "已下榜"), observed=NOW)
        self.monitor.record(self.a, snapshot(NOW + 2, title), observed=NOW + 2)
        self.monitor.record(self.b, snapshot(NOW, "缓存中的话题"), observed=NOW + BOARD_FRESHNESS + 1)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE sources SET kind = 'official' WHERE id = ?", (self.b.collector.id,))
        result = monitor_snapshot(self.path, now=NOW + 3)
        self.assertEqual([event["title"] for event in result["events"]], [title])
        self.assertEqual([row["id"] for row in result["sources"]], [self.a.collector.id])
        expired = monitor_snapshot(self.path, now=NOW + BOARD_FRESHNESS + 3)
        self.assertEqual((expired["events"], expired["fresh_sources"], expired["sources"][0]["status"]), ([], 0, "stale"))

    def test_separate_platform_titles_can_converge_after_a_new_alias(self):
        title = "机关回应同一话题"
        other = "另一个平台最初的标题"
        self.monitor.record(self.a, snapshot(NOW, title), observed=NOW)
        self.monitor.record(self.b, snapshot(NOW, other), observed=NOW + 1)
        self.assertEqual(monitor_snapshot(self.path, now=NOW + 2)["event_count"], 2)
        self.monitor.record(self.b, snapshot(NOW + 3, {"title": other, "aliases": [title]}), observed=NOW + 3)
        result = monitor_snapshot(self.path, now=NOW + 4)
        self.assertEqual((result["event_count"], result["events"][0]["source_count"]), (1, 2))

    def test_source_adapters_keep_native_timestamps_aliases_and_ranks(self):
        payload = parse_newsnow({"status": "cache", "updatedTime": NOW * 1000,
                                 "items": [{}, {"id": 12, "title": "一条热搜"}]})
        self.assertEqual((payload["fetched_at"], payload["items"][0]["rank"]), (iso(NOW), 2))
        board = parse_board("douyin", {"status_code": 0, "data": {"active_time": "2026-11-24 17:00:00",
                            "word_list": [{"word": "抖音话题", "position": 5, "sentence_id": "123"}]}}, iso(NOW))
        self.assertEqual(board["fetched_at"], "2026-11-24T09:00:00+00:00")
        self.assertEqual((board["items"][0]["rank"], board["items"][0]["url"]), (5, "https://www.douyin.com/hot/123"))
        headline = parse_board("toutiao", {"status": "success", "impr_id": "20261124170100ABC", "data": [
            {"Title": "话题标题", "QueryWord": "平台检索词", "ClusterId": "42"}]}, iso(NOW))
        self.assertEqual(headline["items"][0]["aliases"], ["平台检索词"])

        baidu_rank = parse_board("baidu", {
            "success": True,
            "data": {
                "cards": [
                    {"component": "banner", "content": []},
                    {
                        "component": "rankList",
                        "content": [
                            {"word": "", "desc": "无效占位"},
                            {
                                "word": "个人养老金年度额度月底清零",
                                "query": "个人养老金抵税攻略",
                                "rawUrl": "https://www.baidu.com/s?wd=%E4%B8%AA%E4%BA%BA%E5%85%BB%E8%80%81%E9%87%91",
                                "desc": "年底前缴存个人养老金最高可享12000元税前扣除额度。",
                            },
                            {
                                "word": "5岁孩子流感引发暴发性心肌炎",
                                "url": "https://www.baidu.com/s?wd=%E6%B5%81%E6%84%9F%E5%BF%83%E8%82%8C%E7%82%8E",
                                "desc": "儿科急诊提醒高烧后精神萎靡需高度警惕心肌炎信号。",
                            },
                        ],
                    },
                ]
            },
        }, iso(NOW))
        self.assertEqual([it["rank"] for it in baidu_rank["items"]], [1, 2])
        self.assertEqual(baidu_rank["items"][0]["title"], "个人养老金年度额度月底清零")
        self.assertEqual(baidu_rank["items"][0]["aliases"], ["个人养老金抵税攻略"])
        self.assertIn("12000元", baidu_rank["items"][0]["summary"])

        baidu_nested = parse_board("baidu", {
            "success": True,
            "data": {
                "cards": [
                    {
                        "component": "realtimeBoard",
                        "content": [{"content": [{"word": "嵌套榜单兼容词条", "appUrl": "https://www.baidu.com/s?wd=1"}]}],
                    }
                ]
            },
        }, iso(NOW))
        self.assertEqual(baidu_nested["items"][0]["title"], "嵌套榜单兼容词条")

    def test_markdown_attributes_summary_and_falls_back_to_ranked_titles(self):
        title = "最新话题 | [原始标签]"
        original_url = "https://www.toutiao.com/trending/42/?log_pb=sample&style_id=1"
        self.monitor.record(self.a, snapshot(NOW, title), observed=NOW)
        self.monitor.record(self.b, snapshot(NOW, {"title": title, "url": original_url,
                             "summary": "<b>公告文字。</b>同一事件的第二句。其他补充。"}, "只有榜单标题"), observed=NOW + 1)
        result = monitor_snapshot(self.path, boards=[self.a, self.b], now=NOW + 2)
        text = render_markdown(result)
        self.assertIn("## 01. 最新话题 \\| \\[原始标签\\]", text)
        self.assertIn("> 公告文字。同一事件的第二句。", text)
        self.assertIn("**概述依据** toutiao条目摘要节录", text)
        self.assertIn("**概述依据** 原榜标题", text)
        self.assertIn("https://www.toutiao.com/trending/42/>", text)
        self.assertNotIn("log_pb", text)

    def test_older_monitor_database_can_keep_history_and_add_summaries(self):
        path = self.path.with_name("legacy.db")
        with sqlite3.connect(path) as db:
            db.executescript(SCHEMA.replace("    summary TEXT NOT NULL DEFAULT '',\n", ""))
            db.execute("INSERT INTO sources VALUES ('weibo', 'weibo', 'board', ?, ?, 1, NULL)", (NOW, NOW))
            db.execute("INSERT INTO events VALUES (1, '已有话题', 0, ?, ?, NULL, NULL)", (NOW, NOW))
            db.execute("INSERT INTO signals VALUES ('weibo', 'existing', 1, '已有话题', '', '', NULL, ?, 1, 0)", (NOW,))
        old = monitor_snapshot(path, now=NOW + 1)
        self.assertEqual(old["events"][0]["signals"][0]["summary"], "")
        TrendMonitor(path, [self.a], {}).record(self.a, snapshot(NOW + 2, {"id": "existing", "title": "已有话题",
                                                                         "summary": "新收到的原榜摘要。"}), observed=NOW + 2)
        new = monitor_snapshot(path, now=NOW + 3)
        self.assertEqual((new["events"][0]["id"], new["events"][0]["signals"][0]["summary"]), (1, "新收到的原榜摘要。"))

    def test_editorial_shortlist_preserves_ranks_and_matches_original_platform_titles(self):
        self.monitor.record(self.a, snapshot(NOW, "公司发布新品", "异地就医医保办理流程更新",
                            "肝不好的人会有哪些身体信号", "羽绒服为何穿两三年就不保暖",
                            "车险理赔手续变化"), observed=NOW)
        result = monitor_snapshot(self.path, now=NOW + 1)
        text = render_markdown(result)
        candidates = text.split("## 健康保险与健康生活选题", 1)[1].split("## 榜单状态", 1)[0]
        self.assertIn("| 2 | 异地就医医保办理流程更新 | 健康保险 | 直接相关 |", candidates)
        self.assertIn("| 3 | 肝不好的人会有哪些身体信号 | 健康生活 | 直接相关 | weibo「肝不好」 |", candidates)
        self.assertIn("| 4 | 羽绒服为何穿两三年就不保暖 | 健康生活 | 延伸角度 |", candidates)
        self.assertNotIn("车险理赔", candidates)
        self.assertIn("## 05. 车险理赔手续变化", text)
