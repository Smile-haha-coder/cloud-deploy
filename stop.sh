#!/usr/bin/env bash
# 停止 CloudDeploy Pro Web（配套 run.sh）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${SCRIPT_DIR}"

PORT="${PORT:-18080}"
PID_FILES=("bin/web-${PORT}.pid" "bin/web.pid")

if [[ ! "${PORT}" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "[ERROR] PORT 必须在 1 到 65535 之间: ${PORT}" >&2
  exit 2
fi

echo "[web] 停止服务 (port=${PORT}) ..."
killed=0
killed_pids=" "

process_command() {
  ps -p "$1" -o command= 2>/dev/null || true
}

is_cdp_process() {
  local pid="$1" command cwd
  command="$(process_command "${pid}")"
  [[ "${command}" == *web_server.py* ]] || return 1
  if [[ -e "/proc/${pid}/cwd" ]]; then
    cwd="$(readlink -f "/proc/${pid}/cwd" 2>/dev/null || true)"
    [[ "${cwd}" == "${SCRIPT_DIR}" ]] || return 1
  fi
  return 0
}

kill_pid() {
  local pid="$1" attempt
  [[ "${pid}" =~ ^[0-9]+$ ]] || return 0
  [[ "${killed_pids}" != *" ${pid} "* ]] || return 0
  kill -0 "${pid}" 2>/dev/null || return 0
  if ! is_cdp_process "${pid}"; then
    echo "[WARN] 跳过 PID ${pid}：不是当前目录的 web_server.py" >&2
    return 0
  fi
  kill -TERM "${pid}" 2>/dev/null || true
  for attempt in {1..50}; do
    kill -0 "${pid}" 2>/dev/null || break
    sleep 0.1
  done
  if kill -0 "${pid}" 2>/dev/null; then
    kill -KILL "${pid}" 2>/dev/null || true
  fi
  echo "  已结束 PID ${pid}"
  killed=1
  killed_pids+="${pid} "
}

# 1) 优先读取端口专用 PID 文件，并兼容旧版 bin/web.pid。
for pid_file in "${PID_FILES[@]}"; do
  [[ -f "${pid_file}" ]] || continue
  pid="$(tr -d ' \t\r\n' < "${pid_file}" || true)"
  if [[ -n "${pid}" ]]; then
    kill_pid "${pid}"
  fi
  rm -f "${pid_file}"
done

# 2) PID 文件缺失时按监听端口查找，但只结束当前目录的 web_server.py。
pids=""
if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -t -iTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
elif command -v fuser >/dev/null 2>&1; then
  pids="$(fuser "${PORT}/tcp" 2>/dev/null | tr -cs '0-9' ' ' || true)"
elif command -v ss >/dev/null 2>&1; then
  pids="$(ss -lptn "sport = :${PORT}" 2>/dev/null | sed -n 's/.*pid=\([0-9]\+\).*/\1/p' | sort -u || true)"
fi
for pid in ${pids}; do
  kill_pid "${pid}"
done

# 3) 最后查找当前目录启动但尚未监听的服务进程。
if command -v pgrep >/dev/null 2>&1; then
  while read -r pid; do
    [[ -n "${pid}" ]] && kill_pid "${pid}"
  done < <(pgrep -f '[p]ython3? .*web_server\.py' 2>/dev/null || true)
fi

if [[ "${killed}" -eq 1 ]]; then
  echo "[web] 已停止"
else
  echo "[web] 未发现当前目录监听 ${PORT} 的服务（可能已停止）"
fi
