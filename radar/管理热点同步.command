#!/bin/zsh
set -eu
project="${0:A:h:h}"
cd "$project/radar"
python=$(command -v python3)
db="${HOTSPOT_DB:-}"
pages=(dist/index.html)
log="$project/radar/dist/sync.log"

running() {
  [[ -f dist/.radar-sync.lock ]] || return 1
  local pid=$(cat dist/.radar-sync.lock)
  [[ "$pid" == <-> ]] && ps -p "$pid" -o command= | grep -Fq "$project/radar/scripts/sync.py --watch"
}

start_sync() {
  if running; then
    echo "后台同步已在运行。"
    return
  fi
  "$python" - "$project" "$db" "$log" "${pages[@]}" <<'PY'
import subprocess, sys
_, root, db, log, *pages = sys.argv
with open(log, 'a') as stream:
    subprocess.Popen([sys.executable, root+'/radar/scripts/sync.py','--watch','--db',db,*pages],
        stdin=subprocess.DEVNULL,stdout=stream,stderr=stream,start_new_session=True)
PY
  sleep 1
  if running; then
    echo "已启动。每 90 秒检查一次本机 Easel 归档。刷新页面可查看更新。"
  else
    tail -5 "$log"
    return 1
  fi
}

if [[ $# -gt 0 ]]; then
  choice="$1"
else
  if running; then echo "健闻雷达正在同步"; else echo "健闻雷达未在同步"; fi
  echo "1  立即更新并开启后台同步"
  echo "2  只更新一次"
  echo "3  停止后台同步"
  echo "其他键退出"
  read -r 'choice?请选择并按回车  '
fi
case "$choice" in
  1|2)
    if [[ ! -f dist/index.html ]]; then
      echo "请先在 radar 目录运行 npm ci 和 npm run build。"
      exit 1
    fi
    if [[ -z "$db" ]]; then read -r 'db?请输入 Easel 的 SQLite 归档绝对路径  '; fi
    "$python" scripts/sync.py --db "$db" "${pages[@]}"
    if [[ "$choice" == 1 ]]; then start_sync; fi
    ;;
  3)
    if running; then kill -TERM "$(cat dist/.radar-sync.lock)"; fi
    echo "已停止健闻雷达同步，Easel 服务不受影响。"
    ;;
esac
