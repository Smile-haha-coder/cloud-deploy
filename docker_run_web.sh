#!/usr/bin/env bash
# CloudDeploy Pro Web：构建并启动 cloud-deploy。
# 直连: 18888 -> cloud-deploy:18080；滚动: 18888 -> cloud-deploy-edge -> blue/green:18080。
# 首次直连迁移加 --migrate-rolling；后续可加 --rolling，默认观察 15s。
# 会话和终端连接属于原进程；切流时可能需要重新登录、重连。
# 包不携带版本，版本只在 Docker 启动时指定：
#   ./docker_run_web.sh dist/cdp-web.tar.gz --version 1.0.0
#   ./docker_run_web.sh --version 1.0.0
#   ./docker_run_web.sh dist/cdp-web.tar.gz --version 1.0.0 --full
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
IMAGE_NAME="cloud-deploy"
CONTAINER_NAME="cloud-deploy"
DATA_ROOT="/cloud/docker/cloud-deploy"
HOST_PORT="18888"
CONTAINER_PORT="18080"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-45}"
APP_VERSION=""
TARBALL=""
DO_STOP=0
DO_LOGS=0
NO_CACHE=0
BUILD_ONLY=0
REPLACE_LEGACY=0
ROLLING=0
MIGRATE=0
DRAIN=15
ORIGINAL_ARGS=("$@")

usage() {
  cat <<EOF
用法:
  \$0 <tar.gz> --version VER           构建 cloud-deploy:VER 并启动
  \$0 <tar.gz> --version VER --full    全量构建
  \$0 --version VER                   使用已有 cloud-deploy:VER 启动
  \$0 --stop                          停止并删除 cloud-deploy 容器
  \$0 --logs                          跟踪 cloud-deploy 日志

选项:
  --rolling              单机蓝绿滚动更新，同版本也替换；已有入口自动沿用
  --migrate-rolling      首次将直绑 18888 的运行容器迁到滚动入口（短暂中断）
  --drain-seconds N      切流后观察并等待旧请求结束（默认 15 秒，1~600）
  滚动模式需要 flock、支持调度锁的新版包及 nginx:stable-alpine（可用 CDP_NGINX_IMAGE 指定）。
  例：$0 dist/cdp-web.tar.gz --version 1.0.1 --rolling
  --version VER          Docker 镜像版本（运行/构建必填）
  --full / --no-cache    全量构建，保留运行容器和回滚镜像
  --build-only          构建镜像，当前服务继续运行
  --replace-legacy      从 cloud-oci 切换，启动失败时恢复旧服务
  --health-timeout N     健康检查超时秒数（默认 ${HEALTH_TIMEOUT}）
  --stop                 停止并删除当前模式容器（滚动模式包括入口与两个槽位）
  --logs                 跟踪 cloud-deploy 日志
  -h, --help             帮助

固定挂载:
  ${DATA_ROOT}/conf  -> /app/bin/conf
  ${DATA_ROOT}/key   -> /app/bin/conf/keys
  ${DATA_ROOT}/log   -> /app/bin/log
  ${DATA_ROOT}/cache -> /app/bin/cache

固定端口:
  http://127.0.0.1:${HOST_PORT}/ -> 容器内 ${CONTAINER_PORT}
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --rolling) ROLLING=1; shift ;;
    --migrate-rolling) ROLLING=1; MIGRATE=1; shift ;;
    --drain-seconds)
      [[ ${2:-} =~ ^[1-9][0-9]{0,2}$ ]] && (( $2 <= 600 )) || { echo "[ERROR] --drain-seconds 需要 1~600" >&2; exit 2; }
      DRAIN="$2"; ROLLING=1; shift 2 ;;
    --version)
      [[ $# -ge 2 ]] || { echo "[ERROR] --version 需要参数" >&2; exit 2; }
      APP_VERSION="$2"; shift 2 ;;
    --full|--no-cache)
      NO_CACHE=1; shift ;;
    --build-only)
      BUILD_ONLY=1; shift ;;
    --replace-legacy)
      REPLACE_LEGACY=1; shift ;;
    --health-timeout)
      [[ $# -ge 2 ]] || { echo "[ERROR] --health-timeout 需要参数" >&2; exit 2; }
      HEALTH_TIMEOUT="$2"; shift 2 ;;
    --stop|stop)
      DO_STOP=1; shift ;;
    --logs|logs)
      DO_LOGS=1; shift ;;
    -h|--help|help)
      usage; exit 0 ;;
    -*)
      echo "[ERROR] 未知参数: $1" >&2; usage; exit 2 ;;
    *)
      if [[ -n "$TARBALL" ]]; then
        echo "[ERROR] 只能指定一个 tar.gz" >&2; exit 2
      fi
      TARBALL="$1"; shift ;;
  esac
done

if ! [[ "${HEALTH_TIMEOUT}" =~ ^[0-9]+$ ]] || (( HEALTH_TIMEOUT < 5 || HEALTH_TIMEOUT > 600 )); then
  echo "[ERROR] --health-timeout 必须在 5 到 600 秒之间" >&2; exit 2
fi
if [[ -n "${APP_VERSION}" ]] && ! [[ "${APP_VERSION}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
  echo "[ERROR] 版本号无效: ${APP_VERSION}" >&2; exit 2
fi
command -v docker >/dev/null 2>&1 || { echo "[ERROR] 未找到 docker，请先安装 Docker" >&2; exit 1; }

require_docker_access() {
  if docker info >/dev/null 2>&1; then
    return 0
  fi

  # Docker socket access is commonly restricted to root/the docker group.
  # If sudo can access the daemon, restart the whole script as root so file
  # operations under /cloud and all subsequent Docker commands use one identity.
  if [[ "$(id -u)" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
    echo "[docker] 当前用户无法访问 Docker，尝试通过 sudo 重新运行 ..."
    if sudo -v && sudo docker info >/dev/null 2>&1; then
      exec sudo -- "${SCRIPT_DIR}/docker_run_web.sh" "${ORIGINAL_ARGS[@]}"
    fi
  fi

  echo "[ERROR] 无法连接 Docker daemon；当前用户没有 /var/run/docker.sock 的访问权限，或 Docker 服务未运行。" >&2
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "        请使用 sudo 运行此脚本，或让管理员将当前用户加入 docker 组并重新登录。" >&2
  else
    echo "        请确认 Docker 服务正在运行：sudo systemctl start docker" >&2
  fi
  docker info >&2 || true
  return 1
}

CONF_DIR="${DATA_ROOT}/conf"
KEY_DIR="${DATA_ROOT}/key"
LOG_DIR="${DATA_ROOT}/log"
CACHE_DIR="${DATA_ROOT}/cache"
HOST_WEB_LOG="${LOG_DIR}/web_server.log"
FULL_IMAGE="${IMAGE_NAME}:${APP_VERSION}"

container_exists() { docker container inspect "$1" >/dev/null 2>&1; }

published_container() {
  docker ps --filter "publish=${HOST_PORT}" --format '{{.Names}}' 2>/dev/null | awk 'NR==1 {print; exit}'
}

# docker stop can return before the host port is released, and an older
# rollback container may still be the one publishing it.
release_published_port() {
  local extra="${1:-}" holder="" deadline=$((SECONDS + 20))
  while (( SECONDS < deadline )); do
    holder="$(published_container || true)"
    if [[ -z "${holder}" ]]; then
      return 0
    fi
    if [[ "${holder}" != "${CONTAINER_NAME}" && "${holder}" != "${extra}" \
          && "${holder}" != ${CONTAINER_NAME}-rollback-* ]]; then
      echo "[ERROR] 端口 ${HOST_PORT} 已被 ${holder} 占用" >&2
      return 1
    fi
    echo "[docker] 释放端口 ${HOST_PORT}，停止 ${holder}"
    docker stop -t 30 "${holder}" >/dev/null || return 1
    sleep 1
  done
  holder="$(published_container || true)"
  echo "[ERROR] 端口 ${HOST_PORT} 仍被 ${holder:-未知进程} 占用" >&2
  return 1
}

ensure_data_dirs() {
  mkdir -p "${CONF_DIR}" "${KEY_DIR}" "${LOG_DIR}" "${CACHE_DIR}" \
    "${LOG_DIR}/terminal" "${LOG_DIR}/deploy" "${LOG_DIR}/docker" \
    "${CACHE_DIR}/users" "${CONF_DIR}/users" "${CONF_DIR}/ssl_certs"
  touch "${HOST_WEB_LOG}" || true
  chmod 640 "${HOST_WEB_LOG}" 2>/dev/null || true
}

wait_for_service() {
  local name="$1" deadline status
  deadline=$((SECONDS + HEALTH_TIMEOUT))
  while (( SECONDS < deadline )); do
    status="$(docker inspect -f '{{.State.Status}}' "${name}" 2>/dev/null || true)"
    if [[ "${status}" != "running" ]]; then
      echo "[ERROR] 容器 ${name} 状态为 ${status:-missing}" >&2; return 1
    fi
    if docker exec "${name}" python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${CONTAINER_PORT}/api/health', timeout=3).read()" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "[ERROR] ${name} 在 ${HEALTH_TIMEOUT} 秒内未通过 /api/health" >&2; return 1
}

seed_config() {
  ensure_data_dirs
  [[ -f "${CONF_DIR}/config.json" ]] && return
  echo "[docker] 未发现 ${CONF_DIR}/config.json；空库首次迁移前请放置原配置及密钥。" >&2
}

check_storage_configuration() {
  if [[ -f "${CONF_DIR}/mysql.env" ]]; then
    if ! grep -Eq '^CDP_MYSQL_DSN=.+$' "${CONF_DIR}/mysql.env" && \
       ! grep -Eq '^CDP_STORAGE=local[[:space:]]*$' "${CONF_DIR}/mysql.env" && \
       { ! grep -Eq '^CDP_MYSQL_HOST=.+$' "${CONF_DIR}/mysql.env" || \
         ! grep -Eq '^CDP_MYSQL_DATABASE=.+$' "${CONF_DIR}/mysql.env" || \
         ! grep -Eq '^CDP_MYSQL_USER=.+$' "${CONF_DIR}/mysql.env"; }; then
      echo "[ERROR] ${CONF_DIR}/mysql.env 缺少数据库连接配置；旧容器未停止。" >&2
      return 1
    fi
  elif [[ -z "${CDP_MYSQL_DSN:-}" && "${CDP_STORAGE:-mysql}" != "local" ]] && \
       [[ -z "${CDP_MYSQL_HOST:-}" || -z "${CDP_MYSQL_DATABASE:-}" || -z "${CDP_MYSQL_USER:-}" ]]; then
    echo "[ERROR] 请先配置 ${CONF_DIR}/mysql.env；旧容器未停止。" >&2
    return 1
  fi
}

# A single public port belongs to the proxy. Only managed slots join this network.
EDGE=cloud-deploy-edge
NET=cloud-deploy-web
ROUTES="${DATA_ROOT}/routes"
ROUTE="${ROUTES}/default.conf"
MANAGED="com.clouddeploy.rolling"
managed() {
  [[ "$(docker inspect -f '{{index .Config.Labels "com.clouddeploy.rolling"}}' "$1" 2>/dev/null)" == "$2" ]]
}

lock_deploy() {
  command -v flock >/dev/null || { echo "[ERROR] 需要 util-linux 的 flock" >&2; exit 1; }
  mkdir -p "$DATA_ROOT"
  exec 9>>"$DATA_ROOT/deploy.lock"
  flock -n 9 || { echo "[ERROR] 另一个发布正在执行" >&2; exit 1; }
}

write_route() {
  cat > "$ROUTE.tmp" <<EOF
# active $1
map \$http_upgrade \$connection_upgrade { default upgrade; '' close; }
server {
  listen 8080;
  client_max_body_size 0;
  resolver 127.0.0.11 valid=5s ipv6=off;
  location / {
    set \$backend http://$1:$CONTAINER_PORT;
    proxy_pass \$backend;
    proxy_http_version 1.1;
    proxy_set_header Host \$http_host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$remote_addr;
    proxy_set_header Upgrade \$http_upgrade;
    proxy_set_header Connection \$connection_upgrade;
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    proxy_hide_header X-CDP-Slot;
    add_header X-CDP-Slot "$1" always;
  }
}
EOF
  mv -f "$ROUTE.tmp" "$ROUTE"
}

# A successful reload signal alone does not prove the new workers serve traffic.
route_ready() {
  local headers
  headers="$(docker exec "$EDGE" wget -T 4 -S -O /dev/null http://127.0.0.1:8080/api/health 2>&1)" &&
    grep -Eiq "^[[:space:]]*X-CDP-Slot: $1[[:space:]]*$" <<< "$headers"
}
wait_route() {
  local until_sec=$((SECONDS + 20))
  while (( SECONDS < until_sec )); do
    if route_ready "$1"; then return 0; fi
    sleep 1
  done
  echo "[ERROR] 入口未确认 $1 健康" >&2
  return 1
}
reload_edge() {
  docker exec "$EDGE" nginx -t && docker exec "$EDGE" nginx -s reload
}

rolling_run() (
  set -e
  local old="" next=cloud-deploy-blue direct="" switched=0 created=0 committed=0
  local i edge_image="${CDP_NGINX_IMAGE:-nginx:stable-alpine}"
  if [[ "$(docker image inspect -f '{{index .Config.Labels "com.clouddeploy.rolling"}}' "$FULL_IMAGE")" != web ]]; then
    echo "[ERROR] 该镜像不支持后台调度交接，请用新版脚本和新版 Web 包重新构建" >&2
    exit 1
  fi
  mkdir -p "$ROUTES"
  if container_exists "$EDGE"; then
    managed "$EDGE" edge || { echo "[ERROR] 入口容器不属于本脚本" >&2; exit 1; }
    old="$(awk 'NR==1 && $1=="#" && $2=="active" {print $3}' "$ROUTE")"
    case "$old" in
      cloud-deploy-blue) next=cloud-deploy-green ;;
      cloud-deploy-green) ;;
      *) echo "[ERROR] 无法识别当前路由" >&2; exit 1 ;;
    esac
    managed "$old" slot && route_ready "$old" || { echo "[ERROR] 当前入口与路由不一致或服务不健康，未切换" >&2; exit 1; }
  else
    if container_exists "$CONTAINER_NAME"; then direct="$CONTAINER_NAME"
    elif (( REPLACE_LEGACY )) && container_exists cloud-oci; then direct=cloud-oci
    fi
    if [[ -n "$direct" ]]; then
      (( MIGRATE )) || { echo "[ERROR] 首次接管端口需 --migrate-rolling，切换时会短暂中断" >&2; exit 2; }
      [[ "$(docker inspect -f '{{.State.Status}}' "$direct")" == running ]] || { echo "[ERROR] 原容器未运行，请先确认原服务状态" >&2; exit 1; }
      # Legacy instances do not participate in the scheduler lock.
      exec 8>>"$CACHE_DIR/rolling-scheduler.lock"
      flock -n 8 || { echo "[ERROR] 调度锁已被占用" >&2; exit 1; }
    fi
    docker image inspect "$edge_image" >/dev/null 2>&1 || docker pull "$edge_image"
    docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null
  fi
  if container_exists "$next"; then
    managed "$next" slot && [[ "$(docker inspect -f '{{.State.Status}}' "$next")" == exited ]] ||
      { echo "[ERROR] 备用槽 $next 被占用，保留现场" >&2; exit 1; }
    docker rm "$next" >/dev/null
  fi
  rollback_route() {
    local rc=$?
    trap - EXIT INT TERM
    (( committed == 0 )) || exit "$rc"
    echo "[rollback] 发布未完成，恢复原入口" >&2
    if (( switched )); then
      if [[ -n "$old" ]]; then
        write_route "$old"
        reload_edge && wait_route "$old" || { echo "[ERROR] 恢复路由未确认，保留两套实例" >&2; exit 1; }
      else
        if managed "$EDGE" edge; then docker rm -f "$EDGE" >/dev/null; fi
        if [[ -n "$direct" ]]; then docker start "$direct" >/dev/null; fi
      fi
    fi
    if (( created )) && managed "$next" slot; then docker rm -f "$next" >/dev/null; fi
    exit "$rc"
  }
  trap rollback_route EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  echo "[1/4] 启动 $FULL_IMAGE → $next"
  created=1
  start_service_container "$next" --network "$NET" --label "$MANAGED=slot" -e CDP_ROLLING=1
  echo "[2/4] 等待新实例 /api/health"
  wait_for_service "$next"
  echo "[3/4] 切换入口 $HOST_PORT，验证新路由"
  switched=1
  write_route "$next"
  if [[ -n "$old" ]]; then
    reload_edge
  else
    if [[ -n "$direct" ]]; then docker stop -t 30 "$direct" >/dev/null; fi
    docker run -d --name "$EDGE" --network "$NET" --restart unless-stopped \
      --label "$MANAGED=edge" -p "$HOST_PORT:8080" -v "$ROUTES:/etc/nginx/conf.d:ro" "$edge_image" >/dev/null
  fi
  wait_route "$next"
  echo "[4/4] 观察入口，等待旧请求结束"
  for ((i=0;i<DRAIN;i++)); do
    sleep 1
    route_ready "$next" || { echo "[ERROR] 观察期入口检查失败" >&2; exit 1; }
  done
  committed=1
  if [[ -n "$old" ]]; then
    docker stop -t 30 "$old" >/dev/null || { echo "[ERROR] 已切流，旧实例 $old 停止失败，请检查调度交接" >&2; exit 1; }
  fi
  if [[ -n "$direct" ]]; then
    flock -u 8
    if [[ "$direct" == "$CONTAINER_NAME" ]]; then docker rename "$direct" "$backup_name"; fi
  fi
  echo "[ok] $FULL_IMAGE · $next · http://127.0.0.1:$HOST_PORT/"
)

do_run_container() {
  local backup_name="${CONTAINER_NAME}-rollback-$$" previous=""
  local -a storage_env=()
  ensure_data_dirs
  # Keep credentials in a host-only env file; pass it to Docker without
  # expanding or echoing the DSN in this script.
  if [[ -f "${CONF_DIR}/mysql.env" ]]; then
    storage_env+=(--env-file "${CONF_DIR}/mysql.env")
  elif [[ -n "${CDP_MYSQL_DSN:-}" ]]; then
    storage_env+=(-e CDP_MYSQL_DSN -e CDP_STORAGE)
  elif [[ -n "${CDP_MYSQL_HOST:-}" && -n "${CDP_MYSQL_DATABASE:-}" && -n "${CDP_MYSQL_USER:-}" ]]; then
    storage_env+=(-e CDP_MYSQL_HOST -e CDP_MYSQL_PORT -e CDP_MYSQL_DATABASE -e CDP_MYSQL_USER
                  -e CDP_MYSQL_PASSWORD -e CDP_MYSQL_SSL_CA -e CDP_STORAGE)
  elif [[ "${CDP_STORAGE:-mysql}" == "local" ]]; then
    storage_env+=(-e CDP_STORAGE=local)
  else
    echo "[ERROR] 请先配置 ${CONF_DIR}/mysql.env，旧容器未停止。" >&2
    return 1
  fi
  if ! docker image inspect "${FULL_IMAGE}" >/dev/null 2>&1; then
    echo "[ERROR] 镜像不存在: ${FULL_IMAGE}" >&2
    echo "        请先执行: $0 dist/cdp-web.tar.gz --version ${APP_VERSION}" >&2
    return 1
  fi
  start_service_container() {
    docker run -d --name "$1" --restart unless-stopped \
      "${@:2}" \
      -v "${CONF_DIR}:/app/bin/conf" -v "${KEY_DIR}:/app/bin/conf/keys" \
      -v "${LOG_DIR}:/app/bin/log" -v "${CACHE_DIR}:/app/bin/cache" \
      -e PYTHONUNBUFFERED=1 -e CDP_LOG_DIR=/app/bin/log -e CDP_APP_VERSION="${APP_VERSION}" \
      "${storage_env[@]}" \
      --health-cmd="python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:${CONTAINER_PORT}/api/health', timeout=3).read()\"" \
      --health-interval=5s --health-timeout=4s --health-start-period=10s --health-retries=6 \
      "${FULL_IMAGE}" >/dev/null
  }
  if (( ROLLING )) || container_exists "$EDGE"; then
    rolling_run
    return
  fi
  if container_exists "${CONTAINER_NAME}"; then
    previous="${backup_name}"
    docker rename "${CONTAINER_NAME}" "${backup_name}"
  elif [[ "${REPLACE_LEGACY}" -eq 1 ]] && container_exists cloud-oci; then
    previous=cloud-oci
  fi
  if [[ -n "${previous}" ]] && ! docker stop -t 30 "${previous}" >/dev/null; then
    if [[ "${previous}" == "${backup_name}" ]]; then docker rename "${backup_name}" "${CONTAINER_NAME}"; fi
    echo "[ERROR] 无法停止旧服务 ${previous}" >&2
    return 1
  fi
  if ! release_published_port "${previous}"; then
    if [[ "${previous}" == "${backup_name}" ]] && container_exists "${backup_name}"; then
      docker rename "${backup_name}" "${CONTAINER_NAME}"
      previous="${CONTAINER_NAME}"
    fi
    if [[ -n "${previous}" ]]; then docker start "${previous}" >/dev/null 2>&1 || true; fi
    return 1
  fi
  echo "[docker] 启动 ${FULL_IMAGE} ..."
  if ! start_service_container "$CONTAINER_NAME" -p "$HOST_PORT:$CONTAINER_PORT"; then
    docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true
    if release_published_port "${previous}" && start_service_container "$CONTAINER_NAME" -p "$HOST_PORT:$CONTAINER_PORT"; then
      :
    else
      echo "[ERROR] 新 cloud-deploy 容器创建失败" >&2
      docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true
      if [[ -n "${previous}" ]]; then
        if [[ "${previous}" == "${backup_name}" ]]; then
          docker rename "${backup_name}" "${CONTAINER_NAME}"
          previous="${CONTAINER_NAME}"
        fi
        docker start "${previous}" >/dev/null
        echo "[rollback] 已恢复 ${previous}"
      fi
      return 1
    fi
  fi
  if ! wait_for_service "${CONTAINER_NAME}"; then
    docker logs --tail 120 "${CONTAINER_NAME}" >&2 || true
    docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true
    if [[ -n "${previous}" ]]; then
      if [[ "${previous}" == "${backup_name}" ]]; then
        docker rename "${backup_name}" "${CONTAINER_NAME}"
        previous="${CONTAINER_NAME}"
      fi
      docker start "${previous}" >/dev/null
      if wait_for_service "${previous}"; then
        echo "[rollback] 新版本启动失败，已恢复 ${previous}"
      else
        echo "[ERROR] 新旧服务均未通过健康检查" >&2
      fi
    fi
    return 1
  fi
  if [[ -n "${previous}" ]]; then echo "[docker] 已保留回滚容器 ${previous}"; fi
  echo
  echo "[ok] cloud-deploy 已启动"
  echo "  URL:      http://127.0.0.1:${HOST_PORT}/"
  echo "  镜像:     ${FULL_IMAGE}"
  echo "  容器:     ${CONTAINER_NAME}"
  echo "  数据目录: ${DATA_ROOT}"
  echo "  看日志:   $0 --logs"
}

if [[ "${DO_STOP}" -eq 1 ]]; then
  require_docker_access || exit 1
  lock_deploy
  if container_exists "$EDGE"; then
    managed "$EDGE" edge || { echo "[ERROR] 未识别的入口容器" >&2; exit 1; }
    docker rm -f "$EDGE" >/dev/null
    for slot in cloud-deploy-blue cloud-deploy-green; do
      if managed "$slot" slot; then docker rm -f "$slot" >/dev/null; fi
    done
    echo "[docker] 滚动入口和实例已停止"; exit 0
  fi
  echo "[docker] 停止 cloud-deploy ..."
  docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true
  echo "[docker] cloud-deploy 已停止"; exit 0
fi
if [[ "${DO_LOGS}" -eq 1 ]]; then
  if [[ -f "${HOST_WEB_LOG}" ]]; then
    echo "[docker] 跟踪文件日志: ${HOST_WEB_LOG}"; tail -n 200 -F "${HOST_WEB_LOG}"
  else
    require_docker_access || exit 1
    echo "[docker] 尚未生成文件日志，改用 docker logs"; docker logs -f --tail 200 "${CONTAINER_NAME}"
  fi
  exit 0
fi

if [[ -z "${APP_VERSION}" ]]; then
  echo "[ERROR] Docker 启动必须指定版本，例如: $0 --version 1.0.0" >&2
  usage; exit 2
fi
FULL_IMAGE="${IMAGE_NAME}:${APP_VERSION}"
if [[ "${BUILD_ONLY}" -eq 0 ]]; then check_storage_configuration || exit 1; fi

if [[ -z "${TARBALL}" ]]; then
  [[ "${BUILD_ONLY}" -eq 0 ]] || { echo "[ERROR] --build-only 需要发布包" >&2; exit 2; }
  [[ "${NO_CACHE}" -eq 0 ]] || { echo "[ERROR] --full/--no-cache 必须同时指定 docker web tar.gz" >&2; exit 2; }
  require_docker_access || exit 1
  lock_deploy
  APP_SRC="${SCRIPT_DIR}"
  do_run_container
  exit $?
fi

if [[ ! -f "${TARBALL}" ]]; then
  if [[ -f "${SCRIPT_DIR}/${TARBALL}" ]]; then TARBALL="${SCRIPT_DIR}/${TARBALL}"; else
    echo "[ERROR] 文件不存在: ${TARBALL}" >&2; exit 1
  fi
fi
TARBALL="$(cd "$(dirname "${TARBALL}")" && pwd)/$(basename "${TARBALL}")"

if [[ -f "${TARBALL}.sha256" ]]; then
  expected_sha="$(awk 'NF {print $1; exit}' "${TARBALL}.sha256")"
  if command -v sha256sum >/dev/null 2>&1; then
    actual_sha="$(sha256sum "${TARBALL}" | awk '{print $1}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual_sha="$(shasum -a 256 "${TARBALL}" | awk '{print $1}')"
  else
    echo "[ERROR] 找到校验文件，但系统没有 sha256sum/shasum" >&2; exit 1
  fi
  [[ "${actual_sha}" == "${expected_sha}" ]] || { echo "[ERROR] tar.gz SHA256 校验失败" >&2; exit 1; }
  echo "[docker] SHA256 校验通过"
else
  echo "[WARN] 未找到 ${TARBALL}.sha256，将依赖包内 manifest 校验"
fi

# Fail or elevate before extracting files or sending a build context to Docker.
# This keeps daemon permission errors from surfacing later as misleading
# "read/write on closed pipe" messages during docker build.
require_docker_access || exit 1

lock_deploy
BUILD_ROOT="$(mktemp -d /tmp/cloud-deploy-docker.XXXXXX)"
cleanup() { rm -rf "${BUILD_ROOT}"; }
trap cleanup EXIT
echo "[docker] 解压成果物 ..."
while IFS= read -r member; do
  case "${member}" in
    /*|../*|*/../*|*/..) echo "[ERROR] tar.gz 包含不安全路径: ${member}" >&2; exit 1 ;;
  esac
done < <(tar -tzf "${TARBALL}")
tar --no-same-owner --no-same-permissions -xzf "${TARBALL}" -C "${BUILD_ROOT}"

APP_SRC=""
if [[ -d "${BUILD_ROOT}/cdp-web" && -f "${BUILD_ROOT}/cdp-web/web_server.py" ]]; then
  APP_SRC="${BUILD_ROOT}/cdp-web"
elif [[ -f "${BUILD_ROOT}/web_server.py" ]]; then
  APP_SRC="${BUILD_ROOT}"
else
  found="$(find "${BUILD_ROOT}" -maxdepth 3 -type f -name web_server.py 2>/dev/null | head -n 1 || true)"
  [[ -n "${found}" ]] && APP_SRC="$(dirname "${found}")"
fi
if [[ -z "${APP_SRC}" || ! -f "${APP_SRC}/web_server.py" ]]; then
  echo "[ERROR] tar.gz 中未找到 web_server.py，请确认是 pack_web 产物" >&2; exit 1
fi
[[ -f "${APP_SRC}/manifest.json" ]] || { echo "[ERROR] tar.gz 缺少 manifest.json，请用当前 pack_web.py 重新打包" >&2; exit 1; }
command -v sha256sum >/dev/null 2>&1 || { echo "[ERROR] 部署机缺少 sha256sum，无法校验 manifest" >&2; exit 1; }

manifest_count=0
while IFS=$'\t' read -r rel expected; do
  [[ -n "${rel}" ]] || continue
  case "${rel}" in
    /*|../*|*/../*|*/..) echo "[ERROR] manifest 包含不安全路径: ${rel}" >&2; exit 1 ;;
  esac
  [[ -f "${APP_SRC}/${rel}" ]] || { echo "[ERROR] manifest 文件缺失: ${rel}" >&2; exit 1; }
  actual="$(sha256sum "${APP_SRC}/${rel}" | awk '{print $1}')"
  [[ "${actual}" == "${expected}" ]] || { echo "[ERROR] manifest 校验失败: ${rel}" >&2; exit 1; }
  manifest_count=$((manifest_count + 1))
done < <(sed -n 's/^    "\([^"]*\)": "\([0-9a-f]\{64\}\)"[,]*/\1\t\2/p' "${APP_SRC}/manifest.json")
[[ "${manifest_count}" -gt 0 ]] || { echo "[ERROR] manifest 没有可校验的文件记录" >&2; exit 1; }
echo "[docker] manifest 校验通过 (${manifest_count} files)"

REQUIRED_APP_FILES=(manifest.json web_server.py main.py mysql_storage.py backend/http_api.py backend/resource_image.py database/mysql_ddl.sql database/migrate_to_mysql.py database/bootstrap_mysql.py database/upgrade_operations.py database/task_queue.py frontend/index.html frontend/transport.js frontend/tasks.js frontend/feedback.js frontend/list_refresh.js frontend/config_diff.js frontend/workspace_ui.js frontend/workspace_ui.css frontend/workspace_layout.js frontend/workspace_layout.css frontend/ops_ui.js frontend/ops_ui.css)
missing=()
for file in "${REQUIRED_APP_FILES[@]}"; do
  [[ -f "${APP_SRC}/${file}" ]] || missing+=("${file}")
done
if [[ -n "${missing[*]:-}" ]]; then
  echo "[ERROR] tar.gz 缺少运行文件: ${missing[*]}" >&2; exit 1
fi
seed_config
ROLLING_LABEL=""
if grep -q 'class _RollingScheduler' "$APP_SRC/web_server.py"; then
  ROLLING_LABEL="LABEL com.clouddeploy.rolling=web"
elif (( ROLLING )) || container_exists "$EDGE"; then
  echo "[ERROR] Web 包不支持滚动调度交接，请重新打包" >&2; exit 1
fi

cat > "${BUILD_ROOT}/docker-entrypoint.sh" <<'ENTRY'
#!/usr/bin/env bash
set -euo pipefail
cd /app
LOG_DIR="${CDP_LOG_DIR:-/app/bin/log}"
mkdir -p "${LOG_DIR}" "${LOG_DIR}/terminal" "${LOG_DIR}/deploy" "${LOG_DIR}/docker"
LOG_FILE="${LOG_DIR}/web_server.log"
DAY_LOG="${LOG_DIR}/web_server-$(date +%Y%m%d).log"
ts() { date '+%F %T'; }
{
  echo "========== $(ts) cloud-oci container start =========="
  echo "cwd=$(pwd) version=${CDP_APP_VERSION:-unknown}"
  echo "log_file=${LOG_FILE}"
} | tee -a "${LOG_FILE}" | tee -a "${DAY_LOG}" >/dev/null
set -m
PID_FILE=/app/bin/cache/web-18080.pid
if [[ "${CDP_ROLLING:-}" == 1 ]]; then PID_FILE=/tmp/web-18080.pid; fi
python3 -u web_server.py --host 0.0.0.0 --port 18080 --no-browser --pid-file "$PID_FILE" \
  > >(tee -a "${LOG_FILE}" "${DAY_LOG}") 2>&1 &
PID=$!
_term() {
  echo "$(ts) [entrypoint] stopping pid=${PID} ..." | tee -a "${LOG_FILE}" || true
  kill -TERM "${PID}" 2>/dev/null || true
  wait "${PID}" 2>/dev/null || true
  exit 0
}
trap _term TERM INT
set +e
wait "${PID}"
EC=$?
set -e
echo "$(ts) [entrypoint] web_server exited code=${EC}" | tee -a "${LOG_FILE}" "${DAY_LOG}" || true
exit "${EC}"
ENTRY
chmod +x "${BUILD_ROOT}/docker-entrypoint.sh"

cat > "${BUILD_ROOT}/Dockerfile" <<EOF
FROM python:3.10-slim-bookworm
$ROLLING_LABEL
ENV PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1 \\
    PYTHONIOENCODING=utf-8 \\
    PYTHONUTF8=1 \\
    PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PIP_DEFAULT_TIMEOUT=120 \\
    CDP_LOG_DIR=/app/bin/log
WORKDIR /app
RUN set -eux; \\
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then sed -i 's/deb.debian.org/mirrors.aliyun.com/g; s/security.debian.org/mirrors.aliyun.com/g' /etc/apt/sources.list.d/debian.sources; fi; \\
    if [ -f /etc/apt/sources.list ]; then sed -i 's/deb.debian.org/mirrors.aliyun.com/g; s/security.debian.org/mirrors.aliyun.com/g' /etc/apt/sources.list; fi; \\
    apt-get update; apt-get install -y --no-install-recommends ca-certificates bash; \\
    rm -rf /var/lib/apt/lists/*
COPY requirements-web.txt /tmp/requirements-web.txt
RUN set -eux; \\
    pip install --no-cache-dir -i "https://mirrors.aliyun.com/pypi/simple/" --trusted-host mirrors.aliyun.com --prefer-binary -r /tmp/requirements-web.txt; \\
    python3 -c 'from requests.utils import should_bypass_proxies'; \\
    rm -f /tmp/requirements-web.txt
RUN set -eux; \\
    apt-get update; apt-get install -y --no-install-recommends fonts-noto-cjk; \\
    rm -rf /var/lib/apt/lists/*
COPY app/ /app/
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh && mkdir -p /app/bin/conf/keys /app/bin/conf/ssl_certs /app/bin/cache/users /app/bin/log/terminal /app/bin/log/deploy /app/bin/log/docker
EXPOSE 18080
ENTRYPOINT ["/docker-entrypoint.sh"]
EOF

CTX="${BUILD_ROOT}/ctx"
mkdir -p "${CTX}/app"
cp -f "${APP_SRC}/requirements-web.txt" "${CTX}/requirements-web.txt"
cp -a "${APP_SRC}/." "${CTX}/app/"
cp -f "${BUILD_ROOT}/docker-entrypoint.sh" "${CTX}/docker-entrypoint.sh"
chmod +x "${CTX}/docker-entrypoint.sh"
rm -rf "${CTX}/app/bin/cache"/* "${CTX}/app/bin/log"/* 2>/dev/null || true

if [[ "${NO_CACHE}" -eq 1 ]]; then
  echo "[docker] 全量构建 ${FULL_IMAGE} ..."
  docker build --no-cache -t "${FULL_IMAGE}" -f "${BUILD_ROOT}/Dockerfile" "${CTX}"
else
  echo "[docker] 增量构建 ${FULL_IMAGE} ..."
  docker build -t "${FULL_IMAGE}" -f "${BUILD_ROOT}/Dockerfile" "${CTX}"
fi
if [[ "${BUILD_ONLY}" -eq 0 ]]; then do_run_container; fi

