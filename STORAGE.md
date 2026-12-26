# MySQL 配置与迁移

## 数据库连接

Web 启动时读取 `bin/conf/mysql.env`。参考 [连接配置示例](database/mysql.env.example)，复制为该路径并填写：

```text
CDP_MYSQL_HOST=数据库主机
CDP_MYSQL_PORT=3306
CDP_MYSQL_DATABASE=数据库名
CDP_MYSQL_USER=用户名
CDP_MYSQL_PASSWORD=密码
```

一行一个 `KEY=VALUE`，值不要加引号；密码中的 `@`、`#`、`=` 等可直接填写。可选 `CDP_MYSQL_SSL_CA=/证书路径`。进程中已设置的同名环境变量优先；也可直接设置 `CDP_MYSQL_DSN`，其优先于分项配置，DSN 中的用户名和密码需要 URL 编码。通过 `CDP_MYSQL_ENV_FILE` 可指定其他连接文件。

生产库使用 `cloud_deploy`，本机开发库使用 `cloud_deploy_dev`。Docker 使用宿主机 `/cloud/docker/cloud-deploy/conf/mysql.env`，容器内的 `127.0.0.1` 指容器自身。数据库主机须填写容器能够访问的地址，连接文件应限制读取权限。

## 业务、接口和数据表

| 业务或接口 | 数据表 |
| --- | --- |
| 机构 | `ORGANIZATION`，默认机构 `id=1` |
| 用户、角色、用户组 | `USER_ACCOUNT`、`ACCESS_ROLE`、`USER_GROUP`，关联在 `USER_ROLE`、`USER_GROUP_MEMBER` |
| 大区和机器 | `REGION`、`MACHINE`，以内部 ID 记录归属，地址、端口和旧版默认登录参数单独建列 |
| 资源授权 | `USER_REGION`、`USER_MACHINE`、`GROUP_REGION`、`GROUP_MACHINE`、`USER_RESOURCE_SCOPE` |
| 个人资料、设置及登录凭据 | `USER_ACCOUNT.password` 保存系统登录密码，OCI 字段独立存放。机器凭据来自 `USER_CREDENTIAL`，界面偏好来自 `USER_PREFERENCE` |
| 公共配置 | `CONFIG_ITEM`，以 `config_key` 和 JSON `config_value` 保存发布配置、节点监控规则等 |
| 共享发布记录和里程碑 | `PUBLIC_STATE` |
| 堡垒机会话、申请、个人上传和通知记录 | `USER_STATE`，以数值 `user_id` 归属 |
| 历史数据和模型版本 | `LEGACY_RECORD`、`SCHEMA_VERSION` |

`get_config`、`save_config` 和个人设置接口沿用原格式。用户、角色、组、大区和机器的数据由各自业务表提供。机器优先按大区和唯一角色名关联；历史角色缺失或重复时按顺序关联。资源授权见 [资源与部署设计](database/RESOURCE_ACCESS.md)。

查看公共节点告警需要监控告警菜单权限，并且只返回当前账号可访问的机器结果。涉及多台机器的聚合告警要求访问全部参与机器。发布记录按发布菜单和大区机器权限读取，任务归属和原始日志仍按执行账号管理。监控共用一套规则，由指定账号执行并使用该账号的凭据和通知渠道。管理员维护共享规则；费用、证书和通知账号等账号绑定设置仍归用户。

用户登录名、大区名称、机器地址、所属用户及登录凭据等常用数据使用独立字段；`field_mask` 保留旧配置中“字段缺失”和“空值”的区别。数据库更改应通过接口完成。

所有表以 `id` 为主键。业务记录由应用生成雪花 ID，纯关联表采用自增 ID，默认机构使用固定 ID 1。表间按本库数字 ID 关联，由应用校验关系。`smile-oci` 等业务编码保留在 `user_code`。业务表使用 `org_id`、`del_flag`、`creator`、`modifier`、`created`、`modified`。纯关联表物理增删并保留审计字段。审计时间使用 UTC。

| 新增业务 | 主要表 |
| --- | --- |
| 自动化任务与执行 | `TASK_DEFINITION`、`TASK_RUN`、`TASK_RUN_LOG` |
| 堡垒机 | `BASTION_SESSION`、`BASTION_REQUEST`、`BASTION_CANDIDATE_DISMISSAL` |
| 节点监控 | `MACHINE_SAMPLE`、`MONITOR_RULE`、`MONITOR_GROUP`、`MONITOR_GROUP_MACHINE`、`MONITOR_CHECK`、`ALERT_EVENT`、`ALERT_EVENT_MACHINE` |
| 通知 | `NOTIFICATION_ACCOUNT`、`NOTIFICATION_TEMPLATE`、`NOTIFICATION_DELIVERY` |
| 部署与发布 | `DEPLOYMENT`、`DEPLOYMENT_TARGET`、`DEPLOYMENT_SERVICE`、`RELEASE_MILESTONE`、`RELEASE_PLAN` |
| 文件与操作历史 | `UPLOAD_RECORD`、`TRANSFER_RECORD`、`OPS_EVENT` |

节点按机器、采集来源和分钟保存指标。自动化运行日志和操作事件摘要写入 MySQL；SSH 会话全文及部署详细输出使用 `bin/log` 下的日志文件。队列以两个工作线程执行，重启后继续处理待执行记录，已开始的运行标为中断并保留已有日志。队列支持余额、证书、节点告警、堡垒机保活和配置备份。大区部署的执行线程和等待队列由当前 Web 进程管理。

前端静态资源在 `frontend/`，HTTP 资源接口在 `backend/http_api.py`。`/api/v1` 提供用户、角色、用户组、大区、机器和任务计划的 CRUD，以及队列、运行明细、日志、机器采集历史、告警和业务历史查询。堡垒机申请支持提交与删除记录，部署历史支持删除记录。终端、传输、实时部署、页面配置等操作使用现有 `/api/rpc` 和 SSE，统一使用 Web 会话和对应权限。

Web 写入实例的默认雪花节点号为 0，1023 留给迁移工具，可通过 `CDP_SNOWFLAKE_WORKER` 设置节点号。找不到现役资源的旧凭据继续关联停用的历史账号或机器，避免恢复为可用资源。

保留字段中的扩展数据和无法安全归属的历史原文；密钥、证书、日志和备份仍放在持久化目录。数据库与 DML 可能含明文凭据，私钥文件不存入数据库。

## 首次启动及升级

1. 停止旧实例写入，备份数据库、配置、密钥、证书及缓存。数据库要求 MySQL 8.0.11+ 和 InnoDB，必须先创建数据库并授予连接账号建表、重命名表及读写权限；低于要求的版本会在建表或升级前停止。
2. 将原 `conf` 放到 `bin/conf`，共享密钥放到 `bin/conf/keys`，个人密钥保留在 `bin/conf/users/<用户>/keys`。如有历史缓存，同步放到 `bin/cache`。配置 `mysql.env` 后启动 Web。
3. 专用空库在 Web 对外提供服务前自动建表并迁移；已初始化的新版数据库只校验版本，不重新导入。非空但无法识别的库、缺失密钥或不完整的初始化会拒绝继续。
4. v4 专用库备份后使用 `run_web.bat` 或 `./run.sh` 自动升级 v5，移除原业务表上的强制外键，并迁移历史与配置记录。
5. v2 专用库重建前停止写入。使用 `database/rebuild_mysql.py` 导出备份与重建脚本，空库验证后再执行重建。

如需从其他目录初始化空库，可在 `bin/conf/mysql.env` 另加：

```text
CDP_MIGRATION_CONF_DIR=C:/备份/conf
CDP_MIGRATION_KEY_DIR=C:/备份/key
CDP_MIGRATION_SKIP_CACHE=1
```

路径填写实际位置，`CDP_MIGRATION_SKIP_CACHE=1` 表示不迁移缓存目录中的历史状态；配置目录中的用户资料、偏好和通知记录仍会迁移。源目录须保持可读，直至初始化完成。启动时会补齐程序目录中缺少的密钥和证书；遇到同名但内容不同的文件会停止，不覆盖已有文件或配置。以上设置只影响首次空库初始化，已初始化的数据库不会再次导入。

Docker 将宿主机 `/cloud/docker/cloud-deploy/conf` 挂载到 `/app/bin/conf`，将 `/cloud/docker/cloud-deploy/key` 单独挂载到 `/app/bin/conf/keys`。共享密钥应放在 `key`。发布包只包含程序和结构定义，空库部署前需准备全量数据库快照及其引用的资源文件，或使用配置迁移流程。

## DDL、PDM 与离线 DML

- `database/mysql_ddl.sql`：MySQL 8.0.11+ 全量建表脚本，包含 45 张表。
- `database/clouddeploy_mysql.pdm`：由 DDL 生成的 PowerDesigner 模型；PowerDesigner 16.5 采用 MySQL 5.0 DBMS 定义，MySQL 8 细节以 DDL 为准。
- `database/migrate_to_mysql.py`：从旧配置生成离线 DML：

```powershell
python database/migrate_to_mysql.py --conf-dir "源配置目录" --key-dir "共享密钥目录" --cache-dir "源缓存目录" --output "安全目录/mysql_seed.sql"
```

未提供缓存时将 `--cache-dir` 指向该源目录下不存在的 `cache`，避免误读其他安装的缓存。仅需人工导入时，先在专用空库执行 DDL，再执行 DML；不能使用 `mysql --force`。自动启动迁移从部署目录或显式指定的源目录读取当前内容，不自动执行离线 DML。快照变化后应在停止写入并备份后重新生成。

运行时目前只支持单个 Web 写入实例；初始化锁用于防止并发迁移，不提供多实例写入协调。数据库应单独备份，回退旧 JSON 前须考虑 MySQL 中已产生的更新。
