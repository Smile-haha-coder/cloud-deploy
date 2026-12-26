# CloudDeploy 功能边界

规划来源：《云平台运维架构整体升级方案》V1.2。下表是本仓库已有页面与规划模块的对应关系。改某一页时遵守 `SKILL.md` 的约束，不要把其他模块的职责并进来。

## 页面对应

| 分类 | 页面 id | 名称 | 规划中的职责 |
| --- | --- | --- | --- |
| 工作台 | `dashboard` | 工作台 | 入口与状态总览。只展示已有数据。 |
| 资源与交付 | `bastion` | 堡垒机会话 | 海外机房会话申请、复用、续期。中国区不走这套，直连登录。 |
| 资源与交付 | `monitor` | SSH 终端 | 浏览器里的 WebSSH。高危命令要审计。复用已有会话。 |
| 资源与交付 | `deploy` | 应用部署 | 全球四机房 CD：选成果物、下发 Manager、构建镜像、内网分发 Worker、`docker stack deploy`、回滚。 |
| 资源与交付 | `milestones` | 版本里程碑 | 按服务看发布历史、附加更新、回滚前变更。回滚前要确认伴随变更。 |
| 资源与交付 | `upload` | 文件与存储 | 上传与 MinIO。直传包和对象使用每次运行独立目录。 |
| 监控与运维 | `nodeboard` | 节点大看板 | 自选节点的资源与连接总览。读缓存。 |
| 监控与运维 | `monitoralerts` | 监控告警 | 资源、采集心跳、Docker 和 Swarm 告警。历史、刷新及[分析流水线](../../../docs/告警分析与故障排查.md)只读归档。 |
| 监控与运维 | `nodemon` | 节点监控 | CPU、内存、磁盘、进程。采样走机器池，不另开一套 SSH。 |
| 监控与运维 | `dkops` | Docker 运维 | 容器、镜像、数据卷。Worker 上不要在滚动更新未收敛时 prune 镜像。 |
| 监控与运维 | `swarm` | Swarm 集群 | 节点 Ready/Down、Manager/Worker、Drain/Active。排空后才能下线。 |
| 监控与运维 | `scripts` | 脚本与 cron | 运维脚本与远端 cron。不是业务 `@Scheduled` 的替代品。 |
| 预警与自动化 | `opsmon` | 预警中心 | 余额、SSL 证书、消息。手动检测可按配置发通知；仅刷新或打开页面只写站内信。 |
| 预警与自动化 | `notify` | 通知设置 | 账号、模板、发送记录。生产告警渠道含钉钉；主机指标可联动 WGCloud，不在本平台重写采集器。 |
| 预警与自动化 | `scheduler` | 定时任务 | 本平台自己的计划任务（余额、证书、告警、堡垒机保活、配置备份）。队列两个工作线程，重启后续跑待执行记录。 |
| 系统管理 | `logs` | 日志中心 | 操作审计与 Loki 应用日志。SSH 会话全文在 `bin/log`，摘要进 MySQL。 |
| 系统管理 | `users` | 用户与权限 | 用户、角色、用户组、OCI 绑定。菜单权限与资源范围分开。 |
| 系统管理 | `external-api` | 接口管理 | 外部应用的接口授权与调用日志。能力面是 `publish`、`collect`、`files`。不是第二条 CD 实现。 |
| 系统管理 | `config` | 系统设置 | 大区、机器、部署参数、全局存储、外观。部署用的 swarm 路径记在 `deploy.swarm_yml_map`。 |

导航定义在 `frontend/index.html` 与 `frontend/workspace_ui.js` 的 `WORKSPACE_CATEGORIES`。

## 一次发布在平台里的阶段

`main.py` 的 `deploy()` 用 `phase` 区分，不要打乱顺序或跳过收敛判断：

1. `package`：目标机房下载成果物、解压、按机房改 bootstrap / swarm（含时区）、Manager 本地构建镜像并校验。
2. `worker`：Manager 经星型内网把镜像分到 Worker（`scp` + `docker load`），再在 Manager 收尾。
3. `manager`：确认 swarm 文件后 `docker stack deploy`，轮询到滚动更新收敛。
4. `full`：先分发再部署。
5. `rollback`：Worker 镜像已核对后，Manager 用上一版 swarm 再 `stack deploy`。上一版留在 Manager，不依赖 Worker 还留着旧镜像。

同一大区串行。包的拉取和共享 MinIO 上传是同一批部署的共同前置，不按大区重复等浏览器任务位。

## 规划里有、本仓库不负责实现的部分

这些约束仍然有效，但代码不在本仓库。不要在这里补一套实现。

| 事项 | 归属 |
| --- | --- |
| Jenkins 四步 CI（拉代码、Maven 打包、渲染模板、保留最近 3 个 tar.gz） | Jenkins 与业务仓库 `doc/运维/生产环境/V2版本（自动CI+手动CD）/` |
| `Dockerfile` / `bootstrap.yml` / `swarm.yml` 模板正文 | 业务仓库 `doc/运维/生产环境/部署模板/` |
| Gateway 负载均衡缓存 `ttl: 5s` | `cloud-gateway` |
| Manager 上的巡检脚本与 Swarm 元数据每日备份 | 各机房 Manager 的 `/cloud/docker/deploy/`，不是本平台的定时任务替代品 |
| 抓拍直传、事件冷归档、Kafka 削峰、分表、EMQX 集群 | 业务架构，单机房进入数千至上万台后再做 |
| K3s / HPA / 就绪探针与存活探针分离 | 单机房在线迈向 6,000～10,000 台且有状态中间件已上云之后 |

## 容量判断（用来拒绝过度设计）

全球四个数据中心分担流量。全球出货约 1 万台时，单机房在线大约 2,000 台，稳态几十 QPS，优化后的 Swarm 够用。

| 阶段 | 单机房在线 | 平台侧态度 |
| --- | --- | --- |
| 起步 | 1,000～3,000 | 把预发隔离、区域灰度、start-first、五项模板约束做稳 |
| 增长 | 3,000～6,000 | 用现有扩缩容把 `cloud-device`、`cloud-app`、`pass-iot` 维持多副本。同步 `REPLICAS` |
| 扩张 | 6,000～1 万以上 | 才讨论 K3s 与中间件上云。先预发和中国区试点 |
| 十万台 | 2 万～5 万 | 不在当前迭代范围 |

四大流量热点（事件抓拍、重连风暴、APP 首页聚合、同步等设备回包）是业务服务的容量问题。本平台不要为它们加发布路径上的停机或旁路。
