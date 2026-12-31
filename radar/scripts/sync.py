"""Render a file:// snapshot using the same archive methods as Easel's read routes."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

# Extra topics for the radar's five filters. Keep the workbench's topic identity and score.
GROUPS = [
    (2, "医保政策", r"医保|门诊统筹|异地就医|新农合"),
    (4, "养老保障", r"养老保险|养老金|延迟退休"),
    (4, "养老照护", r"养老|长护险|长期护理|老年人|失能老人|适老化"),
    (3, "商业保险", r"商业保险|商业险|人身险|人寿保险|意外险|重疾险|医疗险|健康险|惠民保|投保|理赔|保险公司"),
    (1, "呼吸道疾病", r"流感|肺炎|呼吸道|哮喘|支原体|新冠"),
    (1, "心脑血管", r"心梗|脑梗|卒中|冠心病|血压|心脏病|猝死"),
    (1, "传染病", r"艾滋|传染病|疫苗|疾控|登革热|乙肝"),
    (5, "饮食营养", r"植物蛋白|蛋白食物|营养|膳食|食品安全|食物中毒|控糖|减脂|减肥"),
    (1, "健康筛查", r"体检|筛查|早筛|确诊|血糖|糖尿病|胰岛素"),
    (1, "就医服务", r"就医|看病|就诊|挂号|门诊|住院|医疗费"),
    (1, "用药", r"中药材|处方药|药价|新药|用药|药品|药效"),
    (1, "疾病与治疗", r"癌症|[肠肺胃肝乳腺]癌|肿瘤|治疗|急救|罕见病|病情"),
    (5, "睡眠与情绪", r"失眠|睡不着|熬夜|睡眠|心理健康|抑郁"),
    (5, "气温变化", r"寒潮|高温预警|中暑|冻伤"),
    (5, "运动健康", r"健身|徒步|马拉松|骑行|运动损伤"),
    (5, "日常防护", r"健康风险|过敏|防晒|护肤|防跌倒"),
]

def classify(item):
    for cat, group, pattern in GROUPS:
        if re.search(pattern, item["title"]):
            return cat, group
    directions = item["directions"]
    if "health_insurance" in directions:
        return 3, "保险保障"
    if "healthy_sports" in directions:
        return 5, "运动健康"
    if "healthy_living" in directions:
        return 5, "健康生活"


def safe_link(value):
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname and not url.username and "\\" not in value:
            return value
    except ValueError:
        pass
    return ""


def open_archive(root, database):
    sys.path.insert(0, str(root))
    from easel.trends.archive import HotspotArchive
    from easel.trends.editorial import inference_track

    class Reader(HotspotArchive):
        def __init__(self):
            # Skip the production constructor's schema migrations.
            self.path = database

        @contextmanager
        def connect(self):
            with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.create_function("inference_track", 3, inference_track, deterministic=True)
                yield db
    return Reader()


def latest(archive):
    with archive.connect() as db:
        return db.execute("SELECT MAX(snapshot_id) FROM hourly_entries").fetchone()[0]


def export_feed(archive, stamp):
    from easel.trends.editorial import editorial_topics
    if not stamp:
        raise ValueError("暂无成功采集的榜单")
    candidates = archive.spotlight(stamp, hours=168, include_angles=True)
    topics = {}
    for item in candidates:
        match = classify(item)
        if not match:
            continue
        cat, group = match
        suggestions = editorial_topics([{**item, "overall_rank": 1}])
        angle = next((a["angle"] for a in item["grok_angles"] if a.get("angle")), "")
        topics[item["topic_id"]] = dict(topic_id=item["topic_id"], title=item["title"],
            heat_score=item["heat_score"], cat=cat, group=group, points=[],
            angle=angle or (suggestions[0]["angle"] if suggestions else ""))
    snapshots = archive.snapshots(168, now=stamp, limit=168)["snapshots"]
    if not snapshots or snapshots[0]["id"] != stamp:
        raise ValueError("归档正在更新，请稍后重试")
    for snap in snapshots:
        for board in snap["platforms"]:
            if board["status"] != "fresh":
                continue
            for row in board["items"]:
                topic = topics.get(row["topic_id"])
                if topic is None:
                    continue
                topic["points"].append(dict(at=snap["id"], platform=board["platform"], label=board["label"],
                    rank=row["rank"], title=row["title"], url=safe_link(row["url"]), summary=row["summary"] or ""))
    items = sorted((t for t in topics.values() if t["points"]), key=lambda t: (-t["heat_score"],-t["points"][0]["at"],t["topic_id"]))
    if not items:
        raise ValueError("本期未检出医健或保险话题，保留上一期")
    return dict(snapshot=stamp, captured=snapshots[0]["captured_at"], items=items)


START = '<script id="easel-feed" type="application/json">'
def update(path, data):
    html = path.read_text(encoding="utf-8")
    head, found, rest = html.partition(START)
    old, end, tail = rest.partition("</script>")
    if not found or not end:
        raise ValueError(f"{path.name} 缺少数据标记，未修改")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    if old == payload:
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as temp:
        temp.write(head + START + payload + end + tail)
    os.chmod(temp.name, path.stat().st_mode & 0o777)
    os.replace(temp.name, path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--easel", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("pages", nargs="+", type=Path)
    args = parser.parse_args()
    archive = open_archive(args.easel, args.db)
    if args.watch:
        import fcntl
        guard = args.pages[0].resolve().parent / ".radar-sync.lock"
        lock = guard.open("a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("已有同步进程在运行。")
            return
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
    last = None
    while True:
        try:
            stamp = latest(archive)
            if not last or stamp > last:
                data = export_feed(archive, stamp)
                for path in args.pages:
                    update(path, data)
                last = stamp
                captured = datetime.fromisoformat(data["captured"]).astimezone(timezone(timedelta(hours=8)))
                print(f"已同步 {len(data['items'])} 条热点，采集于 {captured:%Y-%m-%d %H:%M}（北京时间）。刷新健闻雷达即可查看。", flush=True)
        except (OSError, ValueError, sqlite3.Error) as exc:
            if not args.watch:
                raise
            print(f"同步暂停，稍后重试。{exc}", flush=True)
        if not args.watch:
            return
        time.sleep(90)
        if not guard.exists() or not args.pages[0].exists():
            return


if __name__ == "__main__":
    main()
