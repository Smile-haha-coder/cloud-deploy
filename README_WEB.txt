CloudDeploy Pro — Docker Web 部署说明
=====================================

主流程入口
----------

Web 默认使用 MySQL；在 bin/conf/mysql.env 配置数据库连接，首次部署准备专用空库、
原配置和密钥，服务开始监听前自动建表和迁移。完整 DDL、PDM、业务表、接口约定和
Docker 配置见 STORAGE.md。

1. Windows 运行 `run_web.bat`，停止使用 `stop_web.bat 18080`。
2. Linux 运行 `./run.sh`，停止使用 `./stop.sh`。
3. 使用 `pack_web.bat` 生成 `dist/cdp-web.tar.gz`，或在 Linux 运行 `python3 pack_web.py`。
4. 使用 `docker_run_web.sh` 按指定版本构建并启动 Docker。

后端性能日志
------------

Windows 和 Linux 日志位于 `bin/log/backend-18080.log`，文件名使用实际监听端口。
Docker 宿主机日志位于 `/cloud/docker/cloud-deploy/log/backend-18080.log`。
日志同步输出到控制台，每个文件达到 10 MB 后滚动，保留 4 份历史。

`http.request` 记录接口总耗时（elapsed_ms）、SQL 次数和总耗时（sql_count、sql_ms）、
连接获取时间（connection_ms）和后端串行锁等待时间（api_lock_ms）。浏览器的
`X-Request-ID` 响应头可关联同一请求的日志。默认单条 SQL 达到 100 毫秒记录
`mysql.slow`，SQL 失败记录 `mysql.error` 和 MySQL 错误码。日志仅记录操作类型、表名和代码位置，
避免写入 SQL 参数、原始异常消息和请求内容。

可在 `bin/conf/mysql.env` 设置 `CDP_MYSQL_SLOW_MS=0` 临时查看每条 SQL 的耗时，配置随启动读取。
既有库启动时自动补建缺失的历史索引。账号缺少 ALTER 权限或遇到锁等待时，服务会记录
`mysql.index_deferred` 并继续启动，下一次启动会再次尝试。

Docker Web 打包
---------------

```bat
pack_web.bat
pack_web.bat --tests
```

产物固定为 `dist/cdp-web.tar.gz`，同时生成 `.sha256`。每次打包不包含版本；
manifest 只记录运行文件的 SHA256，不记录包版本。

证书替换部署
------------

「预警中心 → 域名 SSL → 证书申请 → 替换部署」的任务可选重载 Nginx、刷新 EMQX 证书或
调用 HTTPS。每台目标机器上传成功后刷新 EMQX，再执行该机器的 Nginx 重载。所有目标
成功后，由 CloudDeploy 服务端调用一次 HTTPS 接口。任务中填写 URL、方法，以及接口需要
的请求头、请求体、超时和响应匹配内容。HTTPS 校验证书，接受 HTTP 2xx，不跟随重定向。

EMQX 5.8.6 的 Swarm 示例

1. 点「EMQX 模板」，选择覆盖实际 MQTT 域名的证书目录和正在运行 EMQX 任务的机器。
   CloudDeploy 会读取该节点的 Swarm 容器和绑定挂载，在唯一匹配时填入服务名及容器内目录。
   也可点「识别 EMQX」重查，或用 docker service ls 查完整服务名后手动填写。
   目标节点上的 SSH 用户需要能通过现有 sudo 配置执行文件安装、Docker、OpenSSL 和 flock。
2. 模板复用 /cloud/docker/emqx5.8.6/data:/opt/emqx/data，预填两条远程路径：
   /cloud/docker/emqx5.8.6/data/mqtt-tls/current/fullchain.pem
   /cloud/docker/emqx5.8.6/data/mqtt-tls/current/privkey.pem
   检查源文件对应完整服务端证书链和未加密私钥。容器内证书根目录是 current 的上一级，
   本例为 /opt/emqx/data/mqtt-tls。EMQX 通过根目录下的 current 路径读取当前证书。
   有效期检测端口预填 8883，检测域名填写客户端实际使用的 MQTT 主机名。
   替换后的「证书验证端口」预填 8883 和 8884，指纹全部一致后任务才会成功。
3. 保存后点「检测」和「替换」，先发布固定路径上的证书。CloudDeploy 校验证书与私钥，
   切换 current 链接后，在任务容器内执行 emqx eval 'ssl:clear_pem_cache().'。
   CLI 无法连接 Erlang 节点时，等待 PEM 缓存检查，并在容器网络内用新 TLS 连接核对各验证端口
   出示的证书 SHA-256 指纹。执行日志会逐个记录端口的验证结果。
4. 第一次通过 EMQX 管理 API，用 API Key 和 Secret 调用 PUT /api/v5/listeners/ssl%3Adefault。
   请求体为：
   {"id":"ssl:default","type":"ssl","ssl_options":{"certfile":"/opt/emqx/data/mqtt-tls/current/fullchain.pem","keyfile":"/opt/emqx/data/mqtt-tls/current/privkey.pem"}}
   保留双向 TLS 的设备 CA 配置。若 8884 的 ssl:app_ssl_listener 共用证书，也给该监听器
   设置同样的两条路径。换证后用带设备证书的新连接检查线上证书。
5. 后续在 CloudDeploy 运行原替换任务即可。EMQX 模板默认启用容器内刷新，只有额外的
   通知或联动接口需要调用时才开启「调用 HTTPS」。

机器池
------

后台按机器聚合 MySQL 中未过期的堡垒机会话。机器共享同一份最新指标与历史，
前端按账号的机器查看权限读取。Swarm 的 SSH 运维操作使用操作员本人的连接。
管理员可在「系统设置 → 机器池」勾选堡垒机和 SSH 直连机器。直连使用有访问权限的启用账号已保存的机器凭据，优先使用机器归属人的配置。
Linux 设备使用登录账号下的 `~/.local/state/clouddeploy/<机器ID>/collector.py`，需要 Python 3。
脚本每 2 秒将节点基础指标写入轮转文件，后台每 5 秒读取增量。已运行的脚本直接复用。
暂停、设备退出采集范围或 Web 服务停止时尝试结束脚本。失联时脚本在约 60 秒租约到期后自行退出。
Docker / Swarm 单独采集，默认 60 秒，可用 `CDP_MACHINE_POOL_INTERVAL_SECONDS` 设置初始值。
页面默认每 15 秒读取一次心跳，显示最近同步尝试、最近成功和断开原因。
「节点大看板 → 历史数据」可查趋势、区间统计和采样明细。MySQL 保留 24 小时的 2 秒明细及 30 天分钟均值。
节点告警由独立任务线程读取机器池实时数据，使用监控告警页面中的启用状态、规则、频率和通知渠道。

配置 Redis 5.0 或更新版本后，机器池从 Redis 提供实时指标、容器状态和最近的采集状态变更。
后台按「归档间隔」或「归档批量」先到者写入 MySQL，默认 30 秒或 1,000 条。
归档事务提交成功才移除待写记录。分钟均值在该分钟结束后生成，迟到的采样会补算。
「系统设置 → 机器池 → 采集日志」可切换实时日志和归档历史，归档状态日志保留 30 天。
Redis 配置读取 `bin/conf/redis.env`，Docker 使用宿主机 `/cloud/docker/cloud-deploy/conf/redis.env`。
请在 Redis 服务端启用持久化，并使用 `noeviction` 或仅淘汰带 TTL 键的策略保护待归档队列。
Redis 不可用时改为直接写 MySQL。参考 `database/redis.env.example`，部署包不包含真实连接文件。
MySQL 连接池默认最多借出 20 个、保留 5 个空闲连接、等待上限 3 秒，可在 `mysql.env` 调整。

小维助手与钉钉群机器人
------------

网页 AI 助手默认关闭。登录后在「系统设置 → 外观」开启，悬浮图标默认在右下角，可拖动。
开启状态和位置保存在当前账号使用的浏览器中。网页和钉钉使用同一套内置运维查询指令。
输入「查看大区」「查看 na 大区机器」「最近部署」「最近告警」或「可用功能」。
在网页输入「打开应用部署」可以直接切到相应功能。实际的发布、回滚和重启从各功能页操作。

1. 在钉钉开放平台「应用开发 → 企业内部应用」创建钉钉应用，在应用中添加机器人能力并选择 Stream 接收方式。发布后在同企业群里按应用机器人名称搜索并添加。群设置里的自定义 Webhook 机器人用于发送告警，双向对话通过应用机器人接入。
2. 将 AppSecret 单独写入 Web 服务端 `bin/conf/dingtalk.secret`，文件只包含密钥本身。
   Docker 宿主路径为 `/cloud/docker/cloud-deploy/conf/dingtalk.secret`。也可通过服务进程的
   `CDP_DINGTALK_APP_SECRET` 环境变量提供密钥。Windows 旧环境需安装新版 `requirements-web.txt`。
   Web 服务需能通过 HTTPS 和 WebSocket 访问钉钉开放平台。
3. 管理员进入「系统设置 → 钉钉数据源」，填写同一应用的 AppKey 和企业 Corp ID，启用并保存。
   长连接可先启用。群、大区或成员授权为空时，群内查询保持关闭。
4. 在目标群 @机器人并发送「绑定信息」，然后在设置页点「刷新状态」获取群会话 ID 和发送人的成员 ID。
   将群会话 ID、大区编码和「钉钉成员 ID = 系统登录名」填入授权范围，每行一项。
   机器人按绑定账号的节点资源、Swarm 菜单和机器查看权限处理查询，结果在授权群内可见。

群内示例：

- 单独 `@小维`，或发送 `@小维 帮助`，获取操作提示。授权前也能查看通用指令示例。
- `@小维 我想查看 na 大区的 worker1 机器的实时资源采集`，也可发送 `@小维 资源 na worker1`。
- `@小维 我想看 cn 大区 manager Swarm 服务详情`，列出服务及副本状态。
- `@小维 Swarm cn manager qc_cloud-app`，按服务名查询镜像、端口和更新状态。
- `@小维 cn 大区最近部署` 或 `@小维 最近告警`，查看当前授权范围内的最近记录。

机器人读取机器池的最新有效采样和 Manager 快照，使用应用配置的时区显示采集时间。
堡垒机目标需要可用会话，直连目标需要已配置机器池可用凭据。Swarm 服务由机器池识别的 Manager 节点采集。
单套系统请在一台 Web 实例上提供 AppSecret。更新密钥后可重启该服务，或在该实例上重新保存数据源。

钉钉告警使用「通知设置」中的群 Webhook。规则里通知人留空时，直接发送群消息。
选中的成员需在用户通知偏好中填写钉钉用户 ID，并属于机器人所在群。勾选 @全员会提醒全群。
带 @ 的卡片模板会以 Markdown 发送。实际投递结果可在通知设置的发送记录查看。

Docker 启动
-----------

```bash
./docker_run_web.sh dist/cdp-web.tar.gz --version 1.0.0
./docker_run_web.sh dist/cdp-web.tar.gz --version 1.0.0 --build-only
./docker_run_web.sh --version 1.0.0
./docker_run_web.sh dist/cdp-web.tar.gz --version 1.0.0 --full
./docker_run_web.sh --stop
./docker_run_web.sh --logs
```

固定参数：

- 镜像：`cloud-deploy:<版本>`
- 容器：`cloud-deploy`
- 宿主数据目录：`/cloud/docker/cloud-deploy`
- 容器内部端口：`18080`
- 宿主外部端口：`18888`
- 挂载：`conf`、`key`、`log`、`cache`

Docker 启动和构建均需指定 `--version`。可用 `--build-only` 预构建镜像，
`--full` 或 `--no-cache` 仅禁用构建缓存。替换失败时会尝试启动旧容器。

从 cloud-oci 迁移到 MySQL v8
------------------------------

1. 保留旧容器和旧库，先在 `cloud_deploy_dev` 恢复源库全量备份并验证可启动。
   本机 mysql.env 指向开发库。只验证页面时可设置 `CDP_DISABLE_BACKGROUND=1`，此时机器池也停用。
   若需验证机器池和堡垒机续期，可设置 `CDP_DISABLE_BACKGROUND=0` 和 `CDP_BACKGROUND_JOBS=bastion`，避免开发环境自动运行其他受管理的任务。
2. 停止生产写入后获取最终数据库快照，将它导入全新空库 `cloud_deploy`。
   启动迁移账号需要建表、修改表和更新数据的权限。应用启动时会升级到 v8，
   转换用户登录密码验证值，补充最近登录字段并保存旧角色的操作权限。
3. 将数据库引用的密钥、证书和业务文件按原相对路径放入新数据目录。共享 SSH
   密钥放到单独挂载的 `key/`，用户密钥与 SSL 证书放在 `conf/` 下。
   准备新库的 mysql.env 和所需 Redis、钉钉配置，限制密钥与连接配置的文件权限。
   可以为新容器创建空的日志、缓存目录。
4. 使用 `./docker_run_web.sh --version <版本> --replace-legacy` 切换到新镜像。
   启动后检查 `/api/health`、登录、密钥路径和后台调度。新服务一旦开始写入，
   回滚时应先评估新旧库之间的新增数据，避免回切后遗漏。
