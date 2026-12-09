"""CLI entry point for the rule-based hotspot monitor."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

from easel.direct_api import read_settings
from easel.trends.monitor import STATE_FILE, TrendMonitor, monitor_snapshot, monitor_sources
from easel.trends.report import render_markdown
from easel.trends.sources import ConfigError


def cmd_trends(args) -> int:
    root = Path(__file__).resolve().parents[2]
    state = root / "outputs" / STATE_FILE
    limit = max(1, min(args.limit, 150))
    try:
        environment = read_settings(root / ".env")
        boards = monitor_sources(root, environment)
        if args.action == "show":
            result = monitor_snapshot(state, limit, boards=boards)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.format == "json" else render_markdown(result).rstrip())
            return 0
        monitor = TrendMonitor(state, boards, environment)
        if args.action == "scan":
            alerts = monitor.scan(refresh=True)
            result = monitor_snapshot(state, limit, boards=boards)
            print(json.dumps({**result, "new_alerts": alerts}, ensure_ascii=False, indent=2)
                  if args.format == "json" else render_markdown(result).rstrip())
            return 0 if result["fresh_sources"] else 1
        print("正在监测热点。首次成功拉取建立基线，新提醒将输出到终端。", file=sys.stderr, flush=True)
        while True:
            alerts = monitor.scan()
            if alerts:
                wanted = set(alerts)
                result = monitor_snapshot(state, 150, boards=boards)
                events = [event for event in result["events"] if event["id"] in wanted]
                if args.format == "json":
                    for event in events:
                        print(json.dumps(event, ensure_ascii=False), flush=True)
                elif events:
                    print(render_markdown({**result, "events": events}), flush=True)
            time.sleep(5)
    except KeyboardInterrupt:
        return 0
    except (ConfigError, OSError, sqlite3.Error) as error:
        print(f"热点监测失败：{error}", file=sys.stderr)
        return 1
