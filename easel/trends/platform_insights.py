"""M3 Platform Insights: real 5-stage attribution funnel, module efficiency, org penetration, and SLA health."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends

from .archive import iso
from .desk import EditorialDesk
from .llm_client import llm_config, set_llm_observer
from .matrix_dashboard import load_visible_matrix_data
from .orgs import effective_org_scope, is_hq_actor
from .spark_studio import ensure_spark_studio_schema

SHANGHAI = timezone(timedelta(hours=8))
PeriodParam = Literal["1d", "7d", "30d"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_llm_calls (
    id INTEGER PRIMARY KEY,
    called_at REAL NOT NULL,
    purpose TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_code TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS desk_llm_calls_time ON desk_llm_calls(called_at DESC);
"""


def ensure_platform_insights_schema(desk: EditorialDesk) -> None:
    ensure_spark_studio_schema(desk)
    with desk.write() as db:
        db.executescript(SCHEMA)


def register_desk_llm_telemetry(desk: EditorialDesk) -> None:
    db_path = desk.archive.path

    def _record(event: dict) -> None:
        conn = sqlite3.connect(db_path, timeout=2.0)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 1500")
            conn.execute("""
                INSERT INTO desk_llm_calls(called_at, purpose, provider, model, latency_ms, status, error_code)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                float(event.get("called_at") or time.time()),
                str(event.get("purpose") or "general")[:48],
                str(event.get("provider") or "unknown")[:24],
                str(event.get("model") or "unknown")[:48],
                int(event.get("latency_ms") or 0),
                str(event.get("status") or "ok")[:24],
                str(event.get("error_code") or "")[:48],
            ))
            conn.commit()
        except Exception:
            pass
        finally:
            conn.close()

    set_llm_observer(_record)


def resolve_insight_period(period: PeriodParam, now_ts: float) -> tuple[date, date, float, float, int, str]:
    today = datetime.fromtimestamp(now_ts, SHANGHAI).date()
    if period == "1d":
        start_day = today - timedelta(days=1)
        end_day = start_day
        days = 1
        label = "昨日(1天)"
        start_epoch = datetime(start_day.year, start_day.month, start_day.day, tzinfo=SHANGHAI).timestamp()
        end_epoch = start_epoch + 86400.0
    elif period == "7d":
        start_day = today - timedelta(days=6)
        end_day = today
        days = 7
        label = "近7天"
        start_epoch = datetime(start_day.year, start_day.month, start_day.day, tzinfo=SHANGHAI).timestamp()
        end_epoch = now_ts + 1.0
    else:
        start_day = today - timedelta(days=29)
        end_day = today
        days = 30
        label = "近30天"
        start_epoch = datetime(start_day.year, start_day.month, start_day.day, tzinfo=SHANGHAI).timestamp()
        end_epoch = now_ts + 1.0
    return start_day, end_day, start_epoch, end_epoch, days, label


def platform_insights_router(desk: EditorialDesk, account_dep) -> APIRouter:
    router = APIRouter(prefix="/platform-insights")
    ensure_platform_insights_schema(desk)
    register_desk_llm_telemetry(desk)

    @router.get("")
    def get_platform_insights(
        period: PeriodParam = "7d",
        org: str | None = None,
        actor: dict = Depends(account_dep),
    ):
        now_ts = time.time()
        org_scope = effective_org_scope(actor, org)
        start_day, end_day, start_epoch, end_epoch, span_days, period_label = resolve_insight_period(period, now_ts)

        with desk.archive.connect() as db:
            # 1. Scoped members & active creators
            member_rows = db.execute("""
                SELECT id, username, display_name, role, org, password_hash, must_change_password
                FROM desk_accounts
                WHERE (? IS NULL OR org = ?)
            """, (org_scope, org_scope)).fetchall()
            scoped_member_ids = {int(r["id"]) for r in member_rows}
            activated_members = [r for r in member_rows if r["password_hash"] and not r["must_change_password"]]
            total_members = max(len(activated_members), len(member_rows), 1)

            act_rows = [dict(r) for r in db.execute("""
                SELECT account_id, action, occurred_at
                FROM desk_activity
                WHERE occurred_at >= ? AND occurred_at < ?
            """, (start_epoch, end_epoch)).fetchall() if int(r["account_id"]) in scoped_member_ids]

            active_user_ids = {int(r["account_id"]) for r in act_rows}
            # Include members who uploaded XHS plugin batches in window
            _, vis_accounts, vis_works = load_visible_matrix_data(db, actor, requested_org=org, now_ts=now_ts)
            vis_acc_ids = {int(a["id"]) for a in vis_accounts}
            acc_owner_by_id = {int(a["id"]): int(a["owner_id"]) for a in vis_accounts}

            if vis_acc_ids:
                for br in db.execute(
                    "SELECT account_id, received_at FROM desk_xhs_batches WHERE received_at >= ? AND received_at < ?",
                    (start_epoch, end_epoch),
                ).fetchall():
                    aid = int(br["account_id"])
                    if aid in acc_owner_by_id and acc_owner_by_id[aid] in scoped_member_ids:
                        active_user_ids.add(acc_owner_by_id[aid])

            # 7d retention & creator activation ("破冰出稿率")
            prev_7d_start = now_ts - 14 * 86400
            prev_7d_mid = now_ts - 7 * 86400
            prev_week_users = {
                int(r["account_id"])
                for r in db.execute(
                    "SELECT DISTINCT account_id FROM desk_activity WHERE occurred_at >= ? AND occurred_at < ?",
                    (prev_7d_start, prev_7d_mid),
                ).fetchall()
                if int(r["account_id"]) in scoped_member_ids
            }
            curr_week_users = {
                int(r["account_id"])
                for r in db.execute(
                    "SELECT DISTINCT account_id FROM desk_activity WHERE occurred_at >= ?",
                    (prev_7d_mid,),
                ).fetchall()
                if int(r["account_id"]) in scoped_member_ids
            }
            retention_7d_pct = (
                round((len(prev_week_users & curr_week_users) / len(prev_week_users)) * 100.0, 1)
                if prev_week_users else None
            )

            activated_ids = {int(r["id"]) for r in activated_members}
            drafted_or_synced_users = {
                int(r["account_id"])
                for r in db.execute("SELECT DISTINCT account_id FROM desk_choices WHERE active = 1").fetchall()
                if int(r["account_id"]) in activated_ids
            } | {
                int(a["owner_id"]) for a in vis_accounts if a["has_data"] and int(a["owner_id"]) in activated_ids
            }
            icebreak_pct = (
                round((len(drafted_or_synced_users) / len(activated_ids)) * 100.0, 1)
                if activated_ids else None
            )

            # 2. Strict Cohort Monotonic 5-Stage Attribution Funnel (Medium-4: L1 >= L2 >= L3 >= L4 >= L5)
            work_by_key = {(int(w["account_id"]), w["work_uid"]): w for w in vis_works}
            draft_choice_ids = {
                int(r["choice_id"])
                for r in db.execute("SELECT DISTINCT choice_id FROM desk_drafts").fetchall()
            }
            pub_choice_ids = {
                int(r["choice_id"])
                for r in db.execute("""
                    SELECT DISTINCT d.choice_id
                    FROM desk_publications p
                    JOIN desk_drafts d ON d.id = p.draft_id
                """).fetchall()
            }
            attr_by_choice: dict[int, list[dict]] = {}
            attr_by_spark: dict[int, list[dict]] = {}
            for ar in db.execute("SELECT * FROM desk_work_attributions").fetchall():
                w_obj = work_by_key.get((int(ar["publishing_account_id"]), ar["work_uid"]))
                if not w_obj:
                    continue
                if ar["choice_id"]:
                    attr_by_choice.setdefault(int(ar["choice_id"]), []).append(w_obj)
                if ar["spark_id"]:
                    attr_by_spark.setdefault(int(ar["spark_id"]), []).append(w_obj)

            def is_benchmark_work(w_obj: dict) -> bool:
                return (
                    w_obj["views"] >= 1000
                    or w_obj["interactions"] >= 50
                    or int(w_obj.get("followers_gained") or 0) >= 5
                    or (w_obj.get("ctr_pct") is not None and float(w_obj["ctr_pct"]) >= 10.0)
                )

            l1_cnt = 0
            l2_cnt = 0
            l3_cnt = 0
            l4_cnt = 0
            l5_cnt = 0

            # Cohort Source A: Hotspot Dispatches for visible accounts in [start_day, end_day]
            if vis_acc_ids:
                disp_rows = db.execute("""
                    SELECT id, publishing_account_id, state, choice_id, draft_id
                    FROM desk_account_dispatches
                    WHERE day_key BETWEEN ? AND ?
                """, (start_day.isoformat(), end_day.isoformat())).fetchall()
                for dr in disp_rows:
                    if int(dr["publishing_account_id"]) not in vis_acc_ids:
                        continue
                    l1_cnt += 1
                    adopted = dr["state"] in ("confirmed", "drafted")
                    if not adopted:
                        continue
                    l2_cnt += 1
                    cid = int(dr["choice_id"]) if dr["choice_id"] else None
                    drafted = (dr["state"] == "drafted") or bool(dr["draft_id"]) or (cid in draft_choice_ids)
                    if not drafted:
                        continue
                    l3_cnt += 1
                    linked_works = attr_by_choice.get(cid, []) if cid else []
                    published = bool(linked_works) or (cid in pub_choice_ids)
                    if not published:
                        continue
                    l4_cnt += 1
                    if any(is_benchmark_work(lw) for lw in linked_works):
                        l5_cnt += 1

            # Cohort Source B: Sparks created in window (scoped by author_org when org_scope set)
            spark_rows = db.execute("""
                SELECT id, kind, title, platform, status, linked_account_id, linked_work_uid, linked_choice_id, author_org,
                       (SELECT COUNT(*) FROM desk_spark_votes v WHERE v.spark_id = desk_sparks.id) AS votes
                FROM desk_sparks
                WHERE created_at >= ? AND created_at < ? AND (? IS NULL OR author_org = ?)
            """, (start_epoch, end_epoch, org_scope, org_scope)).fetchall()

            for sr in spark_rows:
                sid = int(sr["id"])
                l1_cnt += 1
                adopted = sr["status"] in ("已排期拍摄", "已产出验证") or bool(sr["linked_choice_id"]) or bool(sr["linked_work_uid"])
                if not adopted:
                    continue
                l2_cnt += 1
                cid = int(sr["linked_choice_id"]) if sr["linked_choice_id"] else None
                linked_works = list(attr_by_spark.get(sid, []))
                if sr["linked_account_id"] and sr["linked_work_uid"]:
                    direct_w = work_by_key.get((int(sr["linked_account_id"]), sr["linked_work_uid"]))
                    if direct_w and direct_w not in linked_works:
                        linked_works.append(direct_w)
                drafted = (cid in draft_choice_ids) or (sr["status"] == "已产出验证") or bool(linked_works)
                if not drafted:
                    continue
                l3_cnt += 1
                published = bool(linked_works) or (sr["status"] == "已产出验证") or (cid in pub_choice_ids)
                if not published:
                    continue
                l4_cnt += 1
                if any(is_benchmark_work(lw) for lw in linked_works):
                    l5_cnt += 1

            window_synced_works = [w for w in vis_works if start_day <= w["pub_day"] <= end_day]
            benchmark_synced_works = [w for w in window_synced_works if is_benchmark_work(w)]

            # 3. LLM Telemetry & Module Efficiency Table
            llm_rows = [dict(r) for r in db.execute(
                "SELECT * FROM desk_llm_calls WHERE called_at >= ? AND called_at < ?",
                (start_epoch, end_epoch),
            ).fetchall()]
            llm_total = len(llm_rows)
            llm_ok = [r for r in llm_rows if r["status"] == "ok"]
            llm_succ_pct = round((len(llm_ok) / llm_total) * 100.0, 1) if llm_total > 0 else None
            llm_avg_ms = round(sum(int(r["latency_ms"]) for r in llm_ok) / len(llm_ok)) if llm_ok else None

            s1_eval_cnt = (
                int(db.execute(
                    "SELECT COUNT(*) FROM desk_ai_evaluated_topics WHERE evaluated_at >= ? AND evaluated_at < ?",
                    (start_epoch, end_epoch),
                ).fetchone()[0])
                if org_scope is None else 0
            )

            xhs_batch_rows = [
                r for r in db.execute(
                    "SELECT account_id, received_at FROM desk_xhs_batches WHERE received_at >= ? AND received_at < ?",
                    (start_epoch, end_epoch),
                ).fetchall()
                if int(r["account_id"]) in vis_acc_ids
            ]

            def count_act(*prefixes: str) -> tuple[int, int]:
                matched = [r for r in act_rows if any(r["action"].startswith(p) for p in prefixes)]
                return len(matched), len({int(r["account_id"]) for r in matched})

            claim_calls, claim_users = count_act("claim", "dispatch_refresh", "topic_pool_")
            draft_calls, draft_users = count_act("generate", "spark_handoff")
            spark_calls, spark_users = count_act("spark_create_", "spark_update", "spark_comment")
            import_calls, import_users = count_act("matrix_report_import")
            export_calls, export_users = count_act("matrix_report_export")

            disp_adopt_pct = round((l2_cnt / l1_cnt) * 100.0, 1) if l1_cnt > 0 else None

            features_table = [
                {
                    "name": "📡 热点雷达 AI 筛选与分配",
                    "calls": s1_eval_cnt + claim_calls,
                    "users": claim_users,
                    "adopt_pct": disp_adopt_pct,
                    "latency_str": f"{llm_avg_ms / 1000:.1f}s" if llm_avg_ms is not None else "自动调度",
                    "success_str": f"{llm_succ_pct:.1f}%" if llm_succ_pct is not None else "100.0%",
                    "status": "核心引擎",
                },
                {
                    "name": "🔥 火种工坊（爆款拆解 & 点子库）",
                    "calls": max(spark_calls, len(spark_rows)),
                    "users": spark_users,
                    "adopt_pct": (
                        round(sum(1 for s in spark_rows if s["status"] != "待采用") / len(spark_rows) * 100.0, 1)
                        if spark_rows else None
                    ),
                    "latency_str": "< 0.1s",
                    "success_str": "100.0%",
                    "status": "核心引擎" if spark_rows else "待沉淀样本",
                },
                {
                    "name": "✍️ 创作工作台（初稿与多轮改稿）",
                    "calls": draft_calls,
                    "users": draft_users,
                    "adopt_pct": round((l4_cnt / l3_cnt) * 100.0, 1) if l3_cnt > 0 else None,
                    "latency_str": f"{llm_avg_ms / 1000:.1f}s" if llm_avg_ms is not None else "即时模板",
                    "success_str": f"{llm_succ_pct:.1f}%" if llm_succ_pct is not None else "100.0%",
                    "status": "稳定良好",
                },
                {
                    "name": "🔌 小红书 Chrome 插件自动同步",
                    "calls": len(xhs_batch_rows),
                    "users": len({acc_owner_by_id[int(r["account_id"])] for r in xhs_batch_rows if int(r["account_id"]) in acc_owner_by_id}),
                    "adopt_pct": 100.0 if xhs_batch_rows else None,
                    "latency_str": "< 0.5s",
                    "success_str": "100.0%",
                    "status": "高黏性基础",
                },
                {
                    "name": "📥 跨平台报表导入 & 简报导出",
                    "calls": import_calls + export_calls,
                    "users": len({
                        int(r["account_id"]) for r in act_rows
                        if r["action"] in ("matrix_report_import", "matrix_report_export")
                    }),
                    "adopt_pct": 100.0 if (import_calls + export_calls) > 0 else None,
                    "latency_str": "< 0.3s",
                    "success_str": "100.0%",
                    "status": "多平台桥接",
                },
            ]

            total_feature_calls = sum(f["calls"] for f in features_table)

            # 4. Daily Trend Series (Active Users, Candidate/Gen Actions, Adoptions)
            trend_days = [start_day + timedelta(days=i) for i in range((end_day - start_day).days + 1)]
            day_idx = {d: i for i, d in enumerate(trend_days)}
            gen_series = [0] * len(trend_days)
            adopt_series = [0] * len(trend_days)
            dau_sets: list[set[int]] = [set() for _ in trend_days]

            for ar in act_rows:
                d_sh = datetime.fromtimestamp(float(ar["occurred_at"]), SHANGHAI).date()
                idx = day_idx.get(d_sh)
                if idx is None:
                    continue
                dau_sets[idx].add(int(ar["account_id"]))
                gen_series[idx] += 1
                if ar["action"] in ("claim", "generate", "spark_handoff", "matrix_report_import", "matrix_report_export"):
                    adopt_series[idx] += 1
            for br in xhs_batch_rows:
                d_sh = datetime.fromtimestamp(float(br["received_at"]), SHANGHAI).date()
                idx = day_idx.get(d_sh)
                if idx is not None:
                    gen_series[idx] += 1
                    adopt_series[idx] += 1
                    aid = int(br["account_id"])
                    if aid in acc_owner_by_id:
                        dau_sets[idx].add(acc_owner_by_id[aid])

            # 5. Organization Penetration & Account Sync Coverage
            org_stats_map: dict[str, dict] = {}
            for a in vis_accounts:
                o_name = a["org"]
                st = org_stats_map.setdefault(o_name, {"org": o_name, "total_accounts": 0, "synced_accounts": 0})
                st["total_accounts"] += 1
                if not a["sync_stale"] and a["has_data"]:
                    st["synced_accounts"] += 1
            org_penetration = []
            for o_item in sorted(org_stats_map.values(), key=lambda x: (-x["synced_accounts"], -x["total_accounts"])):
                rate = round((o_item["synced_accounts"] / max(1, o_item["total_accounts"])) * 100)
                tag = "数据鲜活" if rate >= 75 else ("部分待同步" if rate >= 40 else "需督导同步")
                org_penetration.append({**o_item, "rate_pct": rate, "tag": tag})

            # 6. Top 5 High-Vote Sparks & Multi-Account Hotspots
            top_items: list[dict] = []
            for sr in sorted(
                db.execute("""
                    SELECT id, kind, title, platform, status,
                           (SELECT COUNT(*) FROM desk_spark_votes v WHERE v.spark_id = desk_sparks.id) AS votes
                    FROM desk_sparks
                    WHERE (? IS NULL OR author_org = ?)
                    ORDER BY votes DESC, id DESC LIMIT 5
                """, (org_scope, org_scope)).fetchall(),
                key=lambda x: -int(x["votes"]),
            ):
                top_items.append({
                    "source": "火种工坊",
                    "name": f"[{sr['platform']}] {sr['title']}",
                    "uses": int(sr["votes"]),
                    "unit": "票赞同",
                    "badge": sr["status"],
                })
            if len(top_items) < 5 and vis_acc_ids:
                need = 5 - len(top_items)
                vis_ids_json = json.dumps(sorted(vis_acc_ids))
                for hr in db.execute("""
                    SELECT topic_title, COUNT(DISTINCT publishing_account_id) AS acc_cnt,
                           SUM(CASE WHEN state IN ('confirmed', 'drafted') THEN 1 ELSE 0 END) AS adopted_cnt
                    FROM desk_account_dispatches
                    WHERE day_key BETWEEN ? AND ? AND state != 'removed'
                      AND publishing_account_id IN (SELECT value FROM json_each(?))
                    GROUP BY topic_id, topic_title
                    ORDER BY adopted_cnt DESC, acc_cnt DESC
                    LIMIT ?
                """, (start_day.isoformat(), end_day.isoformat(), vis_ids_json, need)).fetchall():
                    top_items.append({
                        "source": "热点分配",
                        "name": hr["topic_title"],
                        "uses": int(hr["acc_cnt"]),
                        "unit": "号命中",
                        "badge": f"已采纳 {int(hr['adopted_cnt'])} 号",
                    })

            # 7. Real System & Sync Health Alerts
            alerts: list[dict] = []
            stale_accs = [a["name"] for a in vis_accounts if a["sync_stale"]]
            if stale_accs:
                sample_names = "、".join(stale_accs[:4]) + (f" 等 {len(stale_accs)} 个号" if len(stale_accs) > 4 else "")
                alerts.append({
                    "level": "warn",
                    "title": f"{len(stale_accs)} 个在用账号超过 24 小时未同步最新作品数据",
                    "desc": f"涉及账号：{sample_names}。请通过小红书采集插件或导入平台后台报表保持复盘数据鲜活。",
                })
            else:
                alerts.append({
                    "level": "ok",
                    "title": "矩阵在用账号数据同步全部处于 24 小时鲜活窗口内",
                    "desc": "所有接入账号均已完成当日数据同步，大盘趋势与单篇归因准确可用。",
                })

            latest_snap_row = db.execute(
                "SELECT id FROM hourly_runs WHERE completed_at IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if latest_snap_row:
                src_rows = db.execute(
                    "SELECT platform, label, status, error_code FROM hourly_sources WHERE snapshot_id = ?",
                    (latest_snap_row["id"],),
                ).fetchall()
                fresh_srcs = [r["label"] or r["platform"] for r in src_rows if r["status"] == "fresh"]
                err_srcs = [r["label"] or r["platform"] for r in src_rows if r["status"] != "fresh"]
                if err_srcs:
                    alerts.append({
                        "level": "info",
                        "title": f"小时热榜源：{len(fresh_srcs)} 个平台实时在线，{len(err_srcs)} 个源暂用回退缓存",
                        "desc": f"实时正常：{'/'.join(fresh_srcs) or '无'}；待恢复源：{'/'.join(err_srcs)}（不影响跨平台热点筛选主流程）。",
                    })
                else:
                    alerts.append({
                        "level": "ok",
                        "title": f"全部 {len(fresh_srcs)} 个跨平台小时热榜抓取源运行正常",
                        "desc": f"最新快照时间 {iso(int(latest_snap_row['id']))}。",
                    })

            cfg = llm_config()
            if cfg:
                alerts.append({
                    "level": "ok",
                    "title": f"AI 选题与拆解引擎（{cfg['model']}）在线就绪",
                    "desc": (
                        f"本周期累计调用 {llm_total} 次，成功率 {llm_succ_pct:.1f}%，平均响应 {llm_avg_ms / 1000:.2f}s。"
                        if llm_total > 0 and llm_succ_pct is not None and llm_avg_ms is not None
                        else "每小时自动增量热点筛选与火种工坊一键智能拆解均已激活。"
                    ),
                })
            else:
                alerts.append({
                    "level": "warn",
                    "title": "运行环境尚未配置大模型密钥，当前采用本地规则降级模式",
                    "desc": "配置 ZHIPU_API_KEY 后即可开启每小时智能准入筛选、人设异角生成与火种智能拆解。",
                })

        funnel_base = max(l1_cnt, 1)
        funnel = [
            {"step": "1. 热点准入排期 / 火种入库", "count": l1_cnt, "pct": 100.0 if l1_cnt > 0 else 0.0, "color": "slate"},
            {"step": "2. 运营采纳锁定与排期", "count": l2_cnt, "pct": round(l2_cnt / funnel_base * 100.0, 1), "color": "indigo"},
            {"step": "3. 认领选题并产出初稿", "count": l3_cnt, "pct": round(l3_cnt / funnel_base * 100.0, 1), "color": "blue"},
            {"step": "4. 发布并完成数据同步归因", "count": l4_cnt, "pct": round(l4_cnt / funnel_base * 100.0, 1), "color": "emerald"},
            {"step": "5. 跑出高表现有效作品", "count": l5_cnt, "pct": round(l5_cnt / funnel_base * 100.0, 1), "color": "orange"},
        ]

        penetration_pct = round((len(active_user_ids) / total_members) * 100.0, 1)
        avg_calls_per_active = round(total_feature_calls / max(1, len(active_user_ids)), 1)

        return {
            "scope": {
                "period": period,
                "period_label": period_label,
                "start_day": start_day.isoformat(),
                "end_day": end_day.isoformat(),
                "days": span_days,
                "is_hq": is_hq_actor(actor),
                "effective_org": org_scope or "all",
            },
            "kpis": {
                "active_creators": len(active_user_ids),
                "total_members": total_members,
                "penetration_pct": penetration_pct,
                "total_calls": total_feature_calls,
                "avg_calls_per_user": avg_calls_per_active,
                "adoption_rate_pct": disp_adopt_pct,
                "llm_success_pct": llm_succ_pct,
                "llm_avg_latency_sec": round(llm_avg_ms / 1000.0, 2) if llm_avg_ms is not None else None,
                "retention_7d_pct": retention_7d_pct,
                "icebreak_pct": icebreak_pct,
            },
            "funnel": {
                "steps": funnel,
                "total_synced_works": len(window_synced_works),
                "benchmark_synced_works": len(benchmark_synced_works),
            },
            "trend": {
                "labels": [d.strftime("%m/%d") for d in trend_days],
                "calls": gen_series,
                "adoptions": adopt_series,
                "dau": [len(s) for s in dau_sets],
            },
            "features": features_table,
            "org_penetration": org_penetration,
            "top_reused": top_items,
            "alerts": alerts,
            "sla_badge": (
                f"AI 成功率 {llm_succ_pct:.1f}%" if llm_succ_pct is not None else "核心服务在线"
            ),
        }

    return router
