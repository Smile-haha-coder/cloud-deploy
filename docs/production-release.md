# CloudDeploy 生产发布

可以直接给 AI 这条指令。

> 按 `docs/production-release.md` 发布 CloudDeploy 生产，仅打包本次确认的改动。完成预发验证、生产切换和线上检查。

如需清理，在同一条指令里加上「成功后删除停用的旧 CloudDeploy 容器」。

当前生产入口为 `http://10.10.0.10:18888/`，容器名为 `cloud-deploy`，镜像为 `cloud-deploy:<版本>`。宿主数据在 `/cloud/docker/cloud-deploy`，数据库为 `cloud_deploy`。用现有授权的 SSH 和 sudo 方式操作，账号、密钥及数据库密码从原有配置读取。

## 1. 测试并打包

1. 读取 [AGENTS.md](../AGENTS.md) 和 [运维规范](../.cursor/skills/clouddeploy-ops/SKILL.md)。检查线上当前镜像和健康状态，将当前版本记作 `PREVIOUS_VERSION`，确认本次新版本号 `VERSION`。镜像标签一旦发布就不复用。
2. 在仓库根目录运行本次改动涉及的测试。用当前线上发布包的 `manifest.json` 对照候选包。工作区有其他未发布改动时，在临时目录以线上包为基线，只合入已确认的改动，再用 `pack_web.py` 打包。

```powershell
# Windows，在已确认发布范围的源码根目录运行。下面是 SSH 日志与工作区相关改动的测试示例。
node --test tests/test_ssh_business_logs.cjs tests/test_workspace_layout.cjs
if ($LASTEXITCODE -ne 0) { throw '前端测试失败' }
python -m pytest -q -p no:cacheprovider tests/test_business_logs.py
if ($LASTEXITCODE -ne 0) { throw '后端测试失败' }
$Version = $env:CDP_RELEASE_VERSION
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw '请先设置 CDP_RELEASE_VERSION' }
python pack_web.py --out "dist/cdp-web-mysql-v8-$Version.tar.gz"
if ($LASTEXITCODE -ne 0) { throw '打包失败' }
```

测试失败先处理，或对照线上基线确认属于已有问题并记录。将 `.tar.gz` 和同名 `.sha256` 上传到生产主机的同一个临时目录。发布脚本从候选包中提取，避免脚本版本与产物不一致。

## 2. 构建并验证同一镜像

在生产主机上传目录内为当前 Bash 会话设置 `VERSION`，与发布包一致，然后构建镜像。

```bash
set -euo pipefail
: "${VERSION:?请先设置本次发布版本 VERSION}"
PACKAGE="cdp-web-mysql-v8-${VERSION}.tar.gz"
sha256sum -c "${PACKAGE}.sha256"
tar -xOf "$PACKAGE" cdp-web/docker_run_web.sh > ./docker_run_web.sh
sudo bash ./docker_run_web.sh "$PACKAGE" --version "$VERSION" --build-only
sudo docker image inspect -f '{{.Id}}' "cloud-deploy:${VERSION}"
```

用该镜像启动隔离验证实例。临时应用和独立 MySQL 8.0.11+ 容器可接入 Docker `--internal` 网络。应用设置 `CDP_DISABLE_BACKGROUND=1`，通过 `CDP_MYSQL_HOST`、`CDP_MYSQL_DATABASE`、`CDP_MYSQL_USER`、`CDP_MYSQL_PASSWORD` 指向测试库。空库启动所需的测试配置参考 [fixture_config](../tests/test_mysql_bootstrap.py)。用 `docker exec` 检查容器内 `http://127.0.0.1:18080/api/health`，并验证本次改动的实际行为。验证通过后，记下镜像 ID 为 `VALIDATED_IMAGE_ID`，再移除临时实例。

## 3. 切换生产并检查

在同一上传目录继续执行。先核对生产当前版本、健康状态、候选镜像 ID，并确认没有进行中的部署。这个服务只有一个生产写入实例，替换容器时 SSH 会话可能断开。

```bash
set -euo pipefail
: "${PREVIOUS_VERSION:?请先设置发布前确认的线上版本}"
: "${VERSION:?请先设置本次发布版本 VERSION}"
: "${VALIDATED_IMAGE_ID:?请先填写已通过预发验证的镜像 ID}"
test "$(sudo docker inspect -f '{{.Config.Image}} {{.State.Health.Status}}' cloud-deploy)" \
  = "cloud-deploy:${PREVIOUS_VERSION} healthy"
test "$(sudo docker image inspect -f '{{.Id}}' "cloud-deploy:${VERSION}")" = "$VALIDATED_IMAGE_ID"

sudo docker exec -i cloud-deploy python3 - <<'PY'
from database.connection_config import configure_mysql_environment
configure_mysql_environment('/app')
from main import app_storage
with app_storage()._transaction() as conn, conn.cursor() as cursor:
    cursor.execute("SELECT COUNT(*) AS active FROM DEPLOYMENT WHERE del_flag=0 AND status_code='running'")
    row = cursor.fetchone()
    active = row['active'] if isinstance(row, dict) else row[0]
    if active:
        raise SystemExit('有部署在运行，暂缓生产切换')
PY

sudo env HEALTH_TIMEOUT=75 bash ./docker_run_web.sh --version "$VERSION"
sudo timeout 60 bash -c 'until [ "$(docker inspect -f "{{.State.Health.Status}}" cloud-deploy)" = healthy ]; do sleep 2; done'
test "$(sudo docker inspect -f '{{.Config.Image}}' cloud-deploy)" = "cloud-deploy:${VERSION}"
curl -fsS --max-time 5 http://127.0.0.1:18888/api/health \
  | python3 -c 'import json, sys; raise SystemExit(0 if json.load(sys.stdin).get("ok") else 1)'
```

从使用端再访问生产入口，核对 `/api/health` 返回 `ok: true`，并检查本次改动在实际页面或接口上可用。报告新版本、测试结果和容器状态。

## 回滚与清理

- **启动失败**时，`docker_run_web.sh` 会尝试恢复旧容器。先确认实际运行镜像及 `/api/health`，再看 `sudo docker logs --tail 100 cloud-deploy`。启动成功但验收失败时，用 `sudo env HEALTH_TIMEOUT=75 bash ./docker_run_web.sh --version "$PREVIOUS_VERSION"` 回切，并重新验证。涉及数据库升级时，按该次发布的数据库回退方案处理。
- **清理**只在新版本通过线上验收且本次已授权清理时执行。先用 `sudo docker ps -a --filter name=cloud-deploy-rollback- --format '{{.Names}} {{.Image}} {{.Status}}'` 列出候选。确认每个容器名为 `cloud-deploy-rollback-<数字>`、镜像是旧版 `cloud-deploy`、状态为 `Exited`，再逐个执行 `sudo docker rm <已核对的容器名>`。最后检查仅 `cloud-deploy` 在运行当前镜像。清理命令不使用 `-f` 或 `-v`。
