---
name: clouddeploy-ops
description: >-
  Applies CloudDeploy (云平台运维平台) hard constraints and feature boundaries
  from the V1.2 ops architecture plan. Use when changing this repository's
  deploy, rollback, Swarm, Docker, monitoring, alerts, bastion, SSH, WebSSH,
  permissions, notifications, scheduler, external API, or any production
  machine interaction. Also use when the user mentions 预发, 区域灰度, 滚动更新,
  start-first, 零停机, 中国区, swarm.yml, Nacos, 扩缩容, Drain, 成果物, or K3s.
---

# CloudDeploy 运维规范

本仓库是自研 AI 运维平台（Python + 浏览器，CD）。Jenkins 只做 CI。业务服务源码和部署模板在另一个仓库的 `doc/运维/生产环境/部署模板/`，不在这里。

改代码前先读本文件。功能清单与页面对应见 [features.md](features.md)。

## 最高约束

客户利益至上。发布、重启、扩缩容、排空节点的目标都是生产服务持续可用，客户 0 感知。不要用关网关、先停后启、或在生产上做联调来换实现简单。

## 环境与发布顺序

- 预发与生产物理隔离（独立数据库、中间件、实例）。预发做内部联调；生产只服务真实客户。未在预发验证的包不得直接发生产。
- 生产用区域灰度，不用机房内实例金丝雀。顺序固定：中国数据中心先发并观察，确认后再发海外（亚太、北美、欧洲）。
- 成果物经香港 MinIO 中转。海外机房在本机房 Manager 上构建镜像，不把中国区镜像直接当海外运行镜像。
- 跨时区发布时按目标机房修正 `swarm.yml` 的 `TZ`。中国区机器直连登录；海外走堡垒机会话。

## 滚动更新（发布路径必须保持）

单机房发布是先起新容器、健康检查通过后再停老容器。

- `update_config.order: start-first`，`failure_action: rollback`，`parallelism: 1`，`monitor: 30s`。回滚同样 `start-first`。
- 健康检查打容器内 `http://localhost:<SERVER_PORT>/monitor/health`。`start_period: 90s`，`interval: 10s`，`timeout: 5s`，`retries: 3`。Docker 进程刚起来不等于就绪，不得在健康检查通过前停老容器。
- 发布全程不关 Gateway 维护开关。`cloud-app`、`cloud-device` 以及其余业务服务同一套模式。
- 新容器注册自己的 overlay IP，老容器只注销自己的 IP。禁止再把 Nacos 注册 IP 写死成服务名（会在注销时把新实例一起删掉）。
- 平台驱动的是 Manager 上的 `docker stack deploy` 和既有 shell。不要在平台里重写一套镜像构建或调度器。`docker stack deploy -c FILE` 会按文件里的服务名更新，选错文件会改到别的服务。

替换 `swarm.yml` 时，`placement.constraints` 必须写成 YAML 列表，不能包成一个带引号的字符串。

## 部署模板不得退回的五项

平台若改写或确认 `Dockerfile`、`bootstrap.yml`、`swarm.yml`，必须保住这些结果：

1. **不映射宿主机端口。** 删除 `ports: "@SERVER_PORT:@SERVER_PORT"`。容器仍监听 `SERVER_PORT`。同一机房 nginx、nacos、gateway、业务服务使用同一个 Stack 名，走 overlay DNS。公网只留 80/443。
2. **Nacos 只注册 overlay 网卡。** `spring.cloud.inetutils.preferred-networks: ["10.0."]`。不要注册 `172.18.0.0/16`（docker_gwbridge，跨 Worker 不通）。
3. **优雅停机。** Dockerfile 使用 `CMD exec java ...`，让 java 成为 PID 1。`server.shutdown: graceful`，`timeout-per-shutdown-phase: 30s`，`stop_grace_period: 35s`（必须大于 30s，否则默认 10s SIGKILL 打断优雅停机）。
4. **调度。** `reservations.memory: 1024M`，`placement.max_replicas_per_node: 1`，`constraints` 含 `node.role == worker`。业务容器不跑在 Manager 上。
5. **无限自愈。** `restart_policy.condition: any`，`delay: 20s`，`max_attempts: 0`，`window: 120s`。告警可以在连续失败达到 3 次时通知，不得把重启次数改回有限次数。

健康检查与 `deploy` 同级，不要缩进进 `deploy`。

## 集群、扩缩容与留存

- Swarm 的 `advertise-addr`、节点通信用内网 IP。海外安全组源网段 `10.0.0.0/16`，中国大陆 `172.16.0.0/16`。`2377`、`7946`、`5789` 和中间件端口不对公网。`2275`、`2376` 保持关闭，不要改 `docker.service` 去暴露 Docker API。
- `/etc/hosts` 只服务 CD 分发，不参与 Swarm 组网。星型：只有 Manager 记录全部 Worker；Worker 只记录自己和 Manager。绑定内网 IP。
- SSH 只允许 Manager 登录 Worker。Worker 之间不互登。私钥留在 Manager，不进 Git，不进数据库。
- 下线 Worker：先在 Manager 上 `docker node update --availability drain`，确认该节点没有 Running 任务，再 `swarm leave` 和 `node rm`。禁止对在线节点 `docker swarm leave --force`。
- 服务副本数不能超过 Worker 台数（受 `max_replicas_per_node: 1` 限制）。`docker service scale` 是运行态；若要长期保持多副本，必须同步部署配置里的 `REPLICAS`，否则下次 `stack deploy` 会把副本打回模板值。
- 业务服务保持无状态。定时任务归 `cloud-job`（XXL-Job）或加分布式锁。文件走 MinIO，不写容器本地盘当共享存储。
- 留存：Jenkins 构建机每个服务保留最近 **3** 个成果物；机房 Manager 保留最近 **2** 个（当前版 + 上一版，供回滚）；滚动更新或回滚收敛后，Worker 只留最终正在运行的那一个镜像。Worker 清理必须发生在收敛之后。

## 本平台运行约束

- 生产机负载尽量低。后台监控复用机器池里已有的 SSH 连接和已采集数据。
- 告警历史、归档快照、列表和刷新只读已落库或缓存的数据。禁止为了补历史去开 SSH、在被监控机器上跑命令，或触发一次新采集。
- 同一大区的部署按提交顺序串行；不同大区各有执行线程，互不阻塞。任务使用提交当时的配置、版本、机器、包地址和凭据快照。
- 当前只支持单个 Web 写入实例。重启不会恢复尚未完成的部署。不要假设多进程之间同一大区互斥。
- 权限分三层，不要混用：角色决定能开哪些菜单、能做哪些操作；资源范围决定能看见哪些大区和机器；OCI 身份只用于堡垒机会话。角色没勾的菜单不要隐式放开。新增大区或机器的所属用户是当前登录用户。
- 生产发布、回滚、配置变更、Web 终端高危命令要留审计（操作人、时间、目标机房、结果）。
- 密钥和私钥不进数据库、不进 Git。登录密码只存 PBKDF2。MySQL 8.0.11+。生产库 `cloud_deploy`，本机开发库 `cloud_deploy_dev`。审计时间用 UTC。业务主键用雪花 ID。

## 开发库与生产库一起改

改到会进 MySQL 的模板、配置或表结构时，开发库和生产库都要覆盖。只改开发库，生产发布后仍是旧数据。

- 能由新代码在启动时补齐的公共模板，走现有的模板整理，不另写一份只更新开发库的数据。
- 必须落库、代码启动又不会自己补的变更，改完开发库后把生产要执行的 SQL 留在 `database/` 下，文件名写明日期和用途。不要把生产库密码写进仓库。
- 生产包发布并重启之后，明确提醒执行这份 SQL。已接入启动迁移的变更由进程自己执行，并在发布说明里写上“启动后自动执行，无需手工 SQL”。
- 告警历史、归档和刷新仍然只读已落库的数据，不为了补历史去连生产机器。

## 现在不要做的事

除非用户明确要求，不要实现这些规划项：

- 单机房在线约 1,000～5,000 台时继续用 Swarm。K3s 要等到单机房迈向 6,000～10,000 台，且 MySQL / Redis / MinIO 已迁到云托管之后。不要提前加 K3s、HPA、三层探针。
- 不要在机房内做按用户或按比例的金丝雀，也不要为此改 Gateway 路由。
- Jenkins 自动调用本平台 CD 接口只作预留。外部接口管理已存在，不要再做一条绕过本平台的发布通道。
- 不要在本仓库改 `cloud-gateway` 的负载均衡缓存，也不要改业务服务 Java 代码。网关 `ttl: 5s` 属于业务仓库。

## 代码入口

| 区域 | 位置 |
| --- | --- |
| 部署、回滚、stack deploy | `main.py` 的 `deploy()`。阶段：`package`、`worker`、`manager`、`full`、`rollback` |
| SSH 连接池与采集缓存 | `machine_pool.py` |
| HTTP / 页面 | `web_server.py`，`frontend/` |
| REST | `backend/http_api.py` |
| 告警历史 | `backend/alert_history.py` |
| 外部应用接口 | `backend/external_api.py` |
| 库表与资源权限 | `STORAGE.md`，`database/RESOURCE_ACCESS.md` |
