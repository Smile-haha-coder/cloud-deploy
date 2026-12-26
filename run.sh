#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${SCRIPT_DIR}"
umask 077

PORT="${PORT:-18080}"
HOST="${HOST:-0.0.0.0}"
PID_FILE="${PID_FILE:-bin/web-{port}.pid}"
REQ_FILE="requirements-web.txt"
REQ_STAMP="bin/cache/.requirements-web.sha256"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] 未找到 python3，请先安装 Python 3.10+" >&2
  echo "  Ubuntu/Debian: sudo apt update && sudo apt install -y python3 python3-pip" >&2
  echo "  CentOS/RHEL:   sudo yum install -y python3 python3-pip" >&2
  exit 1
fi

python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "[ERROR] 需要 Python 3.10+，当前: $(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')" >&2
  exit 1
}

for required in web_server.py main.py frontend/index.html "${REQ_FILE}"; do
  if [[ ! -f "${required}" ]]; then
    echo "[ERROR] 缺少运行文件: ${required}；请重新解压最新 Web 包" >&2
    exit 1
  fi
done

mkdir -p \
  bin/conf/keys bin/conf/users bin/conf/ssl_certs \
  bin/cache/users bin/log/terminal bin/log/deploy bin/log/docker

if [[ ! -f bin/conf/config.json ]] && [[ -f default/default-config.json ]]; then
  cp default/default-config.json bin/conf/config.json
  echo "[web] 已写入默认配置: bin/conf/config.json"
fi

requirements_hash() {
  python3 - "${REQ_FILE}" <<'PY'
import hashlib, pathlib, sys
print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())
PY
}

dependencies_ready() {
  python3 - <<'PY' >/dev/null 2>&1
import paramiko, minio, oci, pymysql
PY
}

if [[ "${SKIP_PIP:-0}" != "1" ]]; then
  req_hash="$(requirements_hash)"
  installed_hash="$(cat "${REQ_STAMP}" 2>/dev/null || true)"
  if [[ "${installed_hash}" == "${req_hash}" ]] && dependencies_ready; then
    echo "[web] Python 依赖未变化，跳过 pip"
  else
    echo "[web] 安装/更新依赖 (${REQ_FILE}) ..."
    python3 -m pip install --disable-pip-version-check -q -r "${REQ_FILE}" || {
      echo "[ERROR] pip 安装失败。可手动执行: python3 -m pip install -r ${REQ_FILE}" >&2
      exit 1
    }
    dependencies_ready || {
      echo "[ERROR] 依赖安装后仍无法导入 paramiko/minio/oci/pymysql" >&2
      exit 1
    }
    printf '%s\n' "${req_hash}" > "${REQ_STAMP}"
  fi
else
  echo "[web] SKIP_PIP=1，跳过依赖安装"
fi

echo "Starting CloudDeploy Pro Web (full backend)..."
echo "  URL:  http://127.0.0.1:${PORT}/  (HOST=${HOST})"
echo "  存储: ${CDP_STORAGE:-mysql}"
echo "  stop: PORT=${PORT} ./stop.sh"

# exec 让 Web 服务直接接收 TERM/INT；PID 文件由 web_server.py 原子创建并清理。
exec python3 -u web_server.py \
  --host "${HOST}" \
  --port "${PORT}" \
  --no-browser \
  --pid-file "${PID_FILE}" \
  "$@"
