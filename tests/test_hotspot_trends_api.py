import json
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex, token_urlsafe

from fastapi.testclient import TestClient

from easel.trends.archive import HotspotArchive, hour_id
from easel.trends.cloud import CloudSettings, create_app
from easel.trends.desk import EditorialDesk
from easel.trends.hotspot_briefing import DIGEST_VERSION, ensure_hotspot_briefing_schema
from easel.trends.hotspot_trends_api import _format_grok_angles, _serialize_trend_card, parse_trends_api_tokens

SHANGHAI = timezone(timedelta(hours=8))


class HotspotTrendsApiTests(unittest.TestCase):
    def _seed_briefing_fixture(self, archive: HotspotArchive, desk: EditorialDesk) -> int:
        ensure_hotspot_briefing_schema(desk)
        now = datetime(2026, 12, 22, 18, 5, tzinfo=SHANGHAI).timestamp()
        bucket = hour_id(now)
        with archive.connect() as db:
            db.execute("INSERT INTO hourly_runs VALUES (?,?,?)", (bucket, now, now + 2))
            db.execute(
                "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (bucket, "weibo", "微博热搜", "转接", "https://s.weibo.com/", "fresh", "snapshot", now, now, None, 10),
            )
            db.execute(
                "INSERT INTO hourly_sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (bucket, "zhihu", "知乎热榜", "转接", "https://www.zhihu.com/", "fresh", "snapshot", now, now, None, 10),
            )
            entries = [
                # Primary event on Weibo #2 + folded related item on Zhihu #6 (101 + 102)
                (
                    bucket,
                    "weibo",
                    "w101",
                    101,
                    2,
                    "男子肝功能检查正常却查出肝癌晚期",
                    "https://s.weibo.com/101",
                    "福建48岁乙肝男子每年体检肝功能正常，因漏查肝脏B超与甲胎蛋白确诊肝癌晚期。",
                ),
                (
                    bucket,
                    "zhihu",
                    "z102",
                    102,
                    6,
                    "男子肝功能正常却查出肝癌晚期",
                    "https://www.zhihu.com/question/102",
                    "",
                ),
                # Evergreen focus item (103)
                (
                    bucket,
                    "weibo",
                    "w103",
                    103,
                    6,
                    "看似在控糖实则巨升糖的食物",
                    "https://s.weibo.com/103",
                    "营养科医生盘点糯米制品、无糖糊精冲调粉等高GI隐形升糖食物。",
                ),
                # Secondary C-tier item (104) -> is_focus=False in curated mode, still returned in full candidate pool
                (
                    bucket,
                    "weibo",
                    "w104",
                    104,
                    18,
                    "冬日陈皮泡水小妙招",
                    "https://s.weibo.com/104",
                    "日常陈皮温水冲泡饮用注意事项。",
                ),
                # Incomplete headline_only item (105) -> filtered out by default require_complete=True
                (
                    bucket,
                    "weibo",
                    "w105",
                    105,
                    9,
                    "某刚上榜突发词条暂无详讯",
                    "https://s.weibo.com/105",
                    "",
                ),
                # Incomplete empty public_focus item (106) -> filtered out by default require_complete=True
                (
                    bucket,
                    "weibo",
                    "w106",
                    106,
                    11,
                    "今冬第四场全国性寒潮来袭",
                    "https://s.weibo.com/106",
                    "气象部门发布全国性寒潮降温预警，中东部大部降温明显。",
                ),
                # Rejected X-tier item (107) -> never returned in curated trends
                (
                    bucket,
                    "weibo",
                    "w107",
                    107,
                    4,
                    "顾客争执泼热咖啡致店员受伤",
                    "https://s.weibo.com/107",
                    "门店内发生消费争执泼洒热饮纠纷。",
                ),
                # AI-only track item (108) -> excluded in track=main, included in track=ai or track=all
                (
                    bucket,
                    "zhihu",
                    "z108",
                    108,
                    7,
                    "开源大模型推理成本再降七成",
                    "https://www.zhihu.com/question/108",
                    "新一代稀疏注意力架构大幅降低端侧与云端推理显存占用。",
                ),
            ]
            db.executemany("INSERT INTO hourly_entries VALUES (?,?,?,?,?,?,?,?)", entries)

            grok_payload = {
                "run_id": "grok-20261222-1800",
                "model": "glm-4.7",
                "snapshot_ids": [bucket],
                "summary": "热点切入点测试批次",
                "results": [
                    {
                        "topic_id": 101,
                        "direction": "healthy_living",
                        "angle": "肝功能正常≠肝没事：乙肝人群防癌筛查必查肝脏B超+甲胎蛋白",
                        "reason": "拆解转氨酶指标盲区与高危人群半年一次联合筛查标准",
                        "relevance": 0.95,
                        "evidence": [{"platform": "weibo", "rank": 2, "snapshot_id": bucket}],
                    },
                    # Duplicate angle wording in another batch/index to verify deduplication
                    {
                        "topic_id": 101,
                        "direction": "healthy_living",
                        "angle": "肝功能正常≠肝没事：乙肝人群防癌筛查必查肝脏B超+甲胎蛋白",
                        "reason": "重复推演切口应被自动去重",
                        "relevance": 0.90,
                        "evidence": [{"platform": "weibo", "rank": 2, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 102,
                        "direction": "health_insurance",
                        "category": "成人保险",
                        "angle": "体检肝功正常就能随便买医疗险？投保前先核对乙肝大小三阳健康告知",
                        "reason": "同事件关联词条切入点自动合并到主事件",
                        "relevance": 0.91,
                        "evidence": [{"platform": "zhihu", "rank": 6, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 103,
                        "direction": "healthy_living",
                        "angle": "嘴上戒糖血糖却飙升：无糖冲调粉和糯米早餐的升糖真相",
                        "reason": "帮控糖读者识别糊精与高支链淀粉陷阱",
                        "relevance": 0.89,
                        "evidence": [{"platform": "weibo", "rank": 6, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 104,
                        "direction": "healthy_living",
                        "angle": "陈皮泡水不是人人适合：胃酸过多与服药期饮用提醒",
                        "reason": "次要常青候选也具备完整切入点",
                        "relevance": 0.72,
                        "evidence": [{"platform": "weibo", "rank": 18, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 105,
                        "direction": "healthy_living",
                        "angle": "刚上榜未核实背景词条的临时切口",
                        "reason": "验证 source_status=headline_only 会被 require_complete 拦截",
                        "relevance": 0.65,
                        "evidence": [{"platform": "weibo", "rank": 9, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 106,
                        "direction": "healthy_living",
                        "angle": "寒潮降温心脑血管清晨防护清单",
                        "reason": "验证 public_focus 为空时会被 require_complete 拦截",
                        "relevance": 0.84,
                        "evidence": [{"platform": "weibo", "rank": 11, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 107,
                        "direction": "healthy_living",
                        "angle": "热饮烫伤冲脱泡盖送急救步骤",
                        "reason": "人际冲突硬切急救，已被总编判 X 淘汰",
                        "relevance": 0.50,
                        "evidence": [{"platform": "weibo", "rank": 4, "snapshot_id": bucket}],
                    },
                    {
                        "topic_id": 108,
                        "direction": "ai_content",
                        "category": "AI产业",
                        "angle": "【AI产业】大模型推理成本暴降70%后，哪些本地应用最先受益",
                        "reason": "AI 赛道专属切入点",
                        "relevance": 0.92,
                        "evidence": [{"platform": "zhihu", "rank": 7, "snapshot_id": bucket}],
                    },
                ],
            }
            db.execute(
                "INSERT INTO inference_runs VALUES (?,?,?)",
                ("grok-20261222-1800", now + 1, json.dumps(grok_payload, ensure_ascii=False)),
            )
            db.execute("INSERT INTO inference_snapshots VALUES (?,?)", ("grok-20261222-1800", bucket))

        profiles = [
            (
                101,
                "sig101",
                40,
                0,
                1,
                "event",
                "A",
                '["health","insurance"]',
                "疾病早筛与防治",
                "福建48岁乙肝男子每年肝功正常，因未查B超与AFP确诊肝癌晚期。",
                "福建一名48岁男子有乙肝病史，每年常规体检肝功能转氨酶均显示正常，但长期未做肝脏超声和甲胎蛋白筛查，近期因右上腹痛就诊查出肝癌晚期。",
                "网友集中讨论普通体检肝功能为什么查不出早期肝癌、高危人群必查项目及体检套餐漏检隐患。",
                '[{"media":"澎湃新闻","title":"肝功能正常却查出肝癌晚期？医生提醒两项筛查不能省","url":"https://www.thepaper.cn/news_101"}]',
                "web_verified",
                "glm-4.7",
                now + 2,
            ),
            (
                102,
                "sig102",
                0,
                0,
                1,
                "event",
                "A",
                '["health","insurance"]',
                "疾病早筛与防治",
                "同事件知乎衍生词条",
                "同事件知乎衍生词条详讯",
                "同事件讨论焦点",
                "[]",
                "headline_only",
                "glm-4.7",
                now + 2,
            ),
            (
                103,
                "sig103",
                36,
                0,
                1,
                "evergreen",
                "A",
                '["health"]',
                "饮食控糖与食安",
                "糯米制品与无糖糊精冲调粉等食物看似不甜实则高GI快速升糖。",
                "临床营养科医生科普指出，不少标榜无蔗糖的糊精冲调糊、糯米早餐及烤红薯升糖指数远超白米饭，控糖人群仅凭甜度判断极易踩坑。",
                "评论区热议早餐到底能吃什么主食、配料表麦芽糊精怎么看，以及控糖期主食替代方案。",
                '[{"media":"生命时报","title":"不甜却巨升糖的隐形高GI食物清单","url":"https://www.lifetimes.cn/103"}]',
                "web_verified",
                "glm-4.7",
                now + 2,
            ),
            (
                104,
                "sig104",
                20,
                0,
                1,
                "evergreen",
                "C",
                '["health"]',
                "饮食控糖与食安",
                "陈皮温水泡饮的日常注意事项。",
                "中医与营养师提示陈皮虽能理气健脾，但胃酸分泌过多及正在服用特定药物人群不宜浓饮。",
                "网友关注陈皮年份真假辨别与哪些体质不适合天天喝陈皮水。",
                "[]",
                "native_summary",
                "glm-4.7",
                now + 2,
            ),
            (
                105,
                "sig105",
                0,
                0,
                1,
                "event",
                "B",
                '["health"]',
                "热点速览",
                "热榜新上词条，暂未检出权威媒体详讯",
                "该词条刚冲上平台热榜，原榜仅提供标题，且暂未检索到匹配的近期权威报道详讯。建议点击下方原榜链接查看实时动态。",
                "凭标题猜测的临时焦点",
                "[]",
                "headline_only",
                "glm-4.7",
                now + 2,
            ),
            (
                106,
                "sig106",
                28,
                0,
                1,
                "event",
                "B",
                '["health"]',
                "寒潮防冻与防摔",
                "今冬第四场全国性寒潮将影响中东部大部地区。",
                "气象部门21日发布预警，今冬第四场全国性寒潮将带来大风降温天气，北方与江南多地气温降幅达8至12摄氏度。",
                "",
                "[]",
                "web_verified",
                "glm-4.7",
                now + 2,
            ),
            (
                107,
                "sig107",
                20,
                0,
                0,
                "event",
                "X",
                '["health"]',
                "社会资讯",
                "门店消费纠纷泼洒热咖啡。",
                "某咖啡门店因取餐等待爆发言语冲突并泼洒饮品。",
                "网友讨论服务业情绪管理与纠纷处理。",
                "[]",
                "web_verified",
                "glm-4.7",
                now + 2,
            ),
            (
                108,
                "sig108",
                32,
                0,
                1,
                "event",
                "A",
                '["ai"]',
                "大模型与应用",
                "新一代稀疏注意力架构使开源大模型推理成本下降七成。",
                "多家开源团队联合发布原生稀疏注意力推理方案，在长上下文任务中保持精度的同时将显存与算力开销降低约70%。",
                "开发者热议本地显卡部署门槛下降、API降价空间及垂直Agent落地场景。",
                '[{"media":"机器之心","title":"稀疏注意力推理架构实测成本下降70%","url":"https://www.jiqizhixin.com/108"}]',
                "web_verified",
                "glm-4.7",
                now + 2,
            ),
        ]
        with desk.write() as db:
            db.executemany(
                """
                INSERT INTO desk_ai_topic_profiles(
                    topic_id, source_sig, native_summary_len, recheck_count, curated_eligible,
                    content_kind, editorial_tier, tracks_json, suggested_tag, one_liner,
                    what_happened, public_focus, sources_json, source_status, model, evaluated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                profiles,
            )
            digest_payload = {
                "v": DIGEST_VERSION,
                "hours": 24,
                "main": [
                    {"p": 101, "r": [102], "t": "疾病早筛与防治", "k": "event", "tier": "A", "focus": True},
                    {"p": 103, "r": [], "t": "饮食控糖与食安", "k": "evergreen", "tier": "A", "focus": True},
                    {"p": 104, "r": [], "t": "饮食控糖与食安", "k": "evergreen", "tier": "C", "focus": False},
                    {"p": 105, "r": [], "t": "热点速览", "k": "event", "tier": "B", "focus": False},
                    {"p": 106, "r": [], "t": "寒潮防冻与防摔", "k": "event", "tier": "B", "focus": True},
                ],
                "ai": [
                    {"p": 108, "r": [], "t": "大模型与应用", "k": "event", "tier": "A", "focus": True},
                ],
            }
            db.execute(
                "INSERT INTO desk_ai_window_digests(snapshot_id, mode, clusters_json, model, created_at) VALUES (?,?,?,?,?)",
                (bucket, "curated", json.dumps(digest_payload, ensure_ascii=False), "glm-4.7", now + 3),
            )
        return bucket

    def test_token_parser_accepts_comma_separated_strong_tokens_and_ignores_weak_entries(self):
        t1 = token_urlsafe(24)
        t2 = token_urlsafe(24)
        parsed = parse_trends_api_tokens(f" {t1} , short_tok , 含中文令牌123456789012345678901234 , {t2} ")
        self.assertEqual(parsed, (t1, t2))
        self.assertEqual(parse_trends_api_tokens(""), ())
        self.assertEqual(parse_trends_api_tokens("too_short_12345"), ())

    def test_unconfigured_or_weak_token_keeps_app_healthy_and_returns_503_while_rejecting_reused_rw_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            read_tok = token_hex(16)
            write_tok = token_hex(16)
            for disabled_val in ("", "short_weak_token"):
                settings = CloudSettings(
                    database=archive.path,
                    read_token=read_tok,
                    write_token=write_tok,
                    trends_api_token=disabled_val,
                )
                with TestClient(create_app(settings, schedule=False)) as client:
                    self.assertEqual(client.get("/healthz").status_code, 200)
                    res = client.get("/api/v1/hotspots/trends")
                    self.assertEqual(res.status_code, 503)

            # Reusing read_token or write_token as trends_api_token must raise ValueError at startup
            for reused in (read_tok, write_tok, f"{token_urlsafe(24)},{write_tok}"):
                bad_settings = CloudSettings(
                    database=archive.path,
                    read_token=read_tok,
                    write_token=write_tok,
                    trends_api_token=reused,
                )
                with self.assertRaises(ValueError):
                    bad_settings.validate()

    def test_isolated_bearer_auth_token_rotation_and_empty_db_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            read_tok = token_hex(16)
            write_tok = token_hex(16)
            trends_tok_primary = token_urlsafe(24)
            trends_tok_rotated = token_urlsafe(24)
            settings = CloudSettings(
                database=archive.path,
                read_token=read_tok,
                write_token=write_tok,
                trends_api_token=f"{trends_tok_primary},{trends_tok_rotated}",
            )
            auth_primary = {"Authorization": f"Bearer {trends_tok_primary}"}
            with TestClient(create_app(settings, schedule=False)) as client:
                # Empty DB: default query returns 200 with empty items; explicit snapshot_id returns 404
                empty_ok = client.get("/api/v1/hotspots/trends", headers=auth_primary)
                self.assertEqual(empty_ok.status_code, 200)
                self.assertEqual(empty_ok.json()["items"], [])
                self.assertIsNone(empty_ok.json()["snapshot_id"])
                self.assertEqual(
                    client.get("/api/v1/hotspots/trends?snapshot_id=1700000000", headers=auth_primary).status_code,
                    404,
                )

                # Missing, non-ASCII, or oversized (>512 chars) token -> 401
                r_no_auth = client.get("/api/v1/hotspots/trends")
                self.assertEqual(r_no_auth.status_code, 401)
                self.assertEqual(r_no_auth.headers.get("WWW-Authenticate"), "Bearer")
                self.assertEqual(r_no_auth.headers.get("Cache-Control"), "no-store")
                self.assertEqual(
                    client.get(
                        "/api/v1/hotspots/trends",
                        headers={"Authorization": "Bearer " + ("A" * 2048)},
                    ).status_code,
                    401,
                )

                # Existing read/write tokens CANNOT access /api/v1/hotspots/trends
                self.assertEqual(
                    client.get("/api/v1/hotspots/trends", headers={"Authorization": f"Bearer {read_tok}"}).status_code,
                    401,
                )
                self.assertEqual(
                    client.get("/api/v1/hotspots/trends", headers={"Authorization": f"Bearer {write_tok}"}).status_code,
                    401,
                )

                # Trends token CANNOT access internal read/write endpoints
                self.assertEqual(
                    client.get("/api/v1/hotspots", headers={"Authorization": f"Bearer {trends_tok_primary}"}).status_code,
                    401,
                )

                # Both primary and rotated trends tokens succeed
                for valid_tok in (trends_tok_primary, trends_tok_rotated):
                    ok_res = client.get("/api/v1/hotspots/trends", headers={"Authorization": f"Bearer {valid_tok}"})
                    self.assertEqual(ok_res.status_code, 200)

    def test_serializer_hardens_none_nan_and_unsafe_urls(self):
        angles = _format_grok_angles(
            [
                {
                    "track": "health",
                    "direction": "healthy_living",
                    "category": None,
                    "angle": "冬季控压清晨三不要",
                    "reason": "规避晨峰血压风险",
                    "relevance": math.nan,
                }
            ]
        )
        self.assertEqual(angles[0]["relevance"], 0.0)
        self.assertEqual(angles[0]["category"], "健康生活")
        serialized = _serialize_trend_card(
            {
                "topic_id": 999,
                "title": "测试卡片",
                "heat_score": None,
                "event_score": math.inf,
                "best_rank": None,
                "platform_count": None,
                "related_count": None,
                "signals": [{"platform": "weibo", "label": "微博", "rank": None, "title": "测试", "url": "javascript:alert(1)"}],
                "sources": [{"media": "测试源", "title": "报道", "url": "javascript:void(0)"}],
            },
            angles,
        )
        self.assertEqual(serialized["heat_score"], 0.0)
        self.assertEqual(serialized["event_score"], 0.0)
        self.assertEqual(serialized["best_rank"], 99)
        self.assertEqual(serialized["platform_count"], 1)
        self.assertEqual(serialized["signals"][0]["url"], "")
        self.assertEqual(serialized["sources"][0]["url"], "")

    def test_default_contract_returns_full_health_insurance_candidates_with_complete_four_elements(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = HotspotArchive(Path(tmp) / "hotspots.sqlite3")
            desk = EditorialDesk(archive)
            bucket = self._seed_briefing_fixture(archive, desk)
            trends_tok = token_urlsafe(24)
            settings = CloudSettings(
                database=archive.path,
                read_token=token_hex(16),
                write_token=token_hex(16),
                trends_api_token=trends_tok,
            )
            auth = {"Authorization": f"Bearer {trends_tok}"}
            with TestClient(create_app(settings, schedule=False)) as client:
                res = client.get("/api/v1/hotspots/trends", headers=auth)
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertEqual(body["snapshot_id"], bucket)
                self.assertEqual(body["effective_snapshot_id"], bucket)
                self.assertEqual(body["track"], "main")
                self.assertEqual(body["focus_only"], False)
                self.assertEqual(body["require_complete"], True)

                returned_ids = [item["topic_id"] for item in body["items"]]
                # 101 (focus event), 103 (focus evergreen), 104 (secondary C-tier evergreen) are complete!
                # 102 is folded into 101; 105 is headline_only; 106 lacks public_focus; 107 is X-tier; 108 is AI track.
                self.assertEqual(set(returned_ids), {101, 103, 104})
                self.assertEqual(body["total"], 3)
                self.assertEqual(body["total_candidates"], 3)
                self.assertFalse(body["has_more"])

                # Focus items (101, 103) must rank ahead of secondary candidate (104)
                self.assertTrue(body["items"][0]["is_focus"])
                self.assertTrue(body["items"][1]["is_focus"])
                self.assertFalse(body["items"][2]["is_focus"])
                self.assertEqual(body["items"][2]["topic_id"], 104)

                # Verify workbench-consistent field names & merged deduplicated angles on cluster 101
                liver_card = next(item for item in body["items"] if item["topic_id"] == 101)
                self.assertEqual(liver_card["title"], "男子肝功能检查正常却查出肝癌晚期")
                self.assertIn("甲胎蛋白", liver_card["what_happened"])
                self.assertIn("普通体检肝功能", liver_card["public_focus"])
                self.assertEqual(liver_card["related_count"], 1)
                self.assertNotIn("related_items", liver_card)
                self.assertEqual(len(liver_card["grok_angles"]), 2)
                angle_categories = {a["category"] for a in liver_card["grok_angles"]}
                self.assertEqual(angle_categories, {"健康生活", "成人保险"})

                # Filter controls: focus_only, kind, require_complete=false, track=all, limit
                focus_res = client.get("/api/v1/hotspots/trends?focus_only=true", headers=auth).json()
                self.assertEqual({i["topic_id"] for i in focus_res["items"]}, {101, 103})

                event_res = client.get("/api/v1/hotspots/trends?kind=event", headers=auth).json()
                self.assertEqual([i["topic_id"] for i in event_res["items"]], [101])

                relaxed_res = client.get("/api/v1/hotspots/trends?require_complete=false", headers=auth).json()
                self.assertEqual({i["topic_id"] for i in relaxed_res["items"]}, {101, 103, 104, 105, 106})
                self.assertNotIn(107, {i["topic_id"] for i in relaxed_res["items"]})

                all_tracks_res = client.get("/api/v1/hotspots/trends?track=all", headers=auth).json()
                self.assertEqual({i["topic_id"] for i in all_tracks_res["items"]}, {101, 103, 104, 108})

                limited_res = client.get("/api/v1/hotspots/trends?limit=2", headers=auth).json()
                self.assertEqual(len(limited_res["items"]), 2)
                self.assertEqual(limited_res["total"], 2)
                self.assertEqual(limited_res["total_candidates"], 3)
                self.assertTrue(limited_res["has_more"])
                self.assertTrue(all(i["is_focus"] for i in limited_res["items"]))


if __name__ == "__main__":
    unittest.main()
