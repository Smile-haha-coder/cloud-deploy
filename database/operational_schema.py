"""Structured columns for operational documents and append-only telemetry."""
from __future__ import annotations

from dataclasses import dataclass

from database.performance_indexes import PERFORMANCE_INDEXES


@dataclass(frozen=True)
class Field:
    key: str
    column: str
    sql: str
    comment: str


@dataclass(frozen=True)
class Record:
    table: str
    comment: str
    fields: tuple[Field, ...]
    target: bool = False
    indexes: tuple[str, ...] = ()


def field(key, column, sql, comment):
    return Field(key, column, sql, comment)


_EXTERNAL = field('id', 'external_code', 'VARCHAR(512)', '业务标识')
_STATUS = field('status', 'status_code', 'VARCHAR(64)', '状态')
_TITLE = field('title', 'title', 'VARCHAR(512)', '标题')
_NAME = field('name', 'display_name', 'VARCHAR(512)', '名称')
_KIND = field('kind', 'kind_code', 'VARCHAR(64)', '类别')
_AT = field('at', 'event_label', 'VARCHAR(64)', '原始时间')
_ERROR = field('error', 'error_text', 'TEXT', '错误信息')
_SUMMARY = field('summary', 'summary', 'TEXT', '摘要')

RECORDS = {
    'sessions': Record('BASTION_SESSION', '堡垒机会话', (
        field('session_name', 'session_name', 'VARCHAR(512)', '会话名称'),
        field('session_ocid', 'session_ocid', 'VARCHAR(512)', 'OCI会话标识'),
        field('create_time', 'started_at', 'DATETIME(6)', '会话开始时间'),
        field('expire_time', 'expires_at', 'DATETIME(6)', '会话到期时间'),
        field('synced_at', 'synced_at', 'DATETIME(6)', '同步时间'),
        field('lifecycle_state', 'session_state', 'VARCHAR(32)', '会话状态'),
        field('ip', 'ip_address', 'VARCHAR(255)', '目标地址'),
        field('ssh_user', 'ssh_user', 'VARCHAR(255)', 'SSH用户名'),
        field('ssh_command', 'ssh_command', 'TEXT', 'SSH命令'),
        field('bastion_host', 'bastion_host', 'VARCHAR(255)', '接入地址'),
        field('ssh_key_fingerprint', 'key_fingerprint', 'VARCHAR(128)', '密钥指纹'),
        field('local_applied_by_id', 'applicant_user_id', 'BIGINT', '申请用户ID'),
        field('ownership_verified', 'verify_type', 'VARCHAR(32)', '归属核验方式'),
        field('local_request_id', 'request_code', 'VARCHAR(120)', '申请记录编码'),
        field('preferred_for_machine', 'preferred', 'TINYINT', '默认使用标识'),
    ), target=True, indexes=('KEY ix_bastion_session_expiry (scope_user_id,expires_at)',)),
    'bastion_requests': Record('BASTION_REQUEST', '堡垒机申请', (_EXTERNAL, _STATUS, _ERROR,
        field('mode', 'request_type', 'VARCHAR(32)', '申请方式'),
        field('at', 'requested_at', 'DATETIME(6)', '申请时间'),
        field('duration_ms', 'duration_ms', 'INT', '耗时毫秒'),
        field('session_id', 'session_ocid', 'VARCHAR(512)', 'OCI会话标识'),
    ), target=True),
    'bastion_hidden_candidates': Record('BASTION_CANDIDATE_DISMISSAL', '堡垒机会话忽略记录', (_EXTERNAL,), target=True),
    'uploads': Record('UPLOAD_RECORD', '上传记录', (_EXTERNAL, _NAME, _STATUS, _AT, _ERROR,
        field('bucket', 'bucket_name', 'VARCHAR(255)', '存储桶'),
        field('path', 'object_path', 'VARCHAR(1024)', '对象路径'))),
    'minio_xfers': Record('TRANSFER_RECORD', '文件传输记录', (_EXTERNAL, _NAME, _STATUS, _AT, _ERROR,
        field('size', 'byte_size', 'BIGINT', '字节数'),
        field('direction', 'direction_code', 'VARCHAR(32)', '传输方向'))),
    'deploys': Record('DEPLOYMENT', '部署记录', (_EXTERNAL, _STATUS, _KIND, _SUMMARY,
        field('phase', 'phase_code', 'VARCHAR(64)', '阶段'),
        field('start', 'started_label', 'VARCHAR(64)', '原始开始时间'),
        field('end', 'finished_label', 'VARCHAR(64)', '原始结束时间')), target=True),
    'milestones': Record('RELEASE_MILESTONE', '版本里程碑', (_EXTERNAL,
        field('svc', 'service_code', 'VARCHAR(255)', '服务编码'),
        field('ver', 'version_name', 'VARCHAR(255)', '版本'),
        field('end', 'released_label', 'VARCHAR(64)', '原始发布时间'),
        field('swarm_path', 'manifest_path', 'VARCHAR(1024)', '发布文件路径')), target=True),
    'milestone_plans': Record('RELEASE_PLAN', '版本发布计划', (_EXTERNAL, _TITLE, _STATUS,
        field('svc', 'service_code', 'VARCHAR(255)', '服务编码'),
        field('ver', 'version_name', 'VARCHAR(255)', '版本'))),
    'ops_notify_send_logs': Record('NOTIFICATION_DELIVERY', '通知投递记录', (_EXTERNAL, _TITLE, _KIND, _AT, _ERROR, _SUMMARY,
        field('type', 'channel_code', 'VARCHAR(64)', '渠道类型'),
        field('account_id', 'account_code', 'VARCHAR(255)', '发送账号编码'),
        field('level', 'level_code', 'VARCHAR(32)', '级别'),
        field('ok', 'success', 'TINYINT', '成功标识'))),
    'external_api_calls': Record('EXTERNAL_API_CALL', '外部接口调用链路', (_EXTERNAL, _NAME, _STATUS,
        field('endpoint', 'endpoint_code', 'VARCHAR(80)', '接口路径'),
        field('app_id', 'app_code', 'VARCHAR(40)', '应用编码'),
        field('request_id', 'request_code', 'VARCHAR(120)', '请求追踪编码'),
        field('caller_ip', 'ip_address', 'VARCHAR(64)', '调用来源地址'),
        field('started_at', 'started_at', 'VARCHAR(64)', '请求开始时间'),
        field('completed_at', 'completed_at', 'VARCHAR(64)', '请求完成时间'),
        field('duration_ms', 'duration_ms', 'INT', '耗时毫秒'),
        field('http_status', 'http_status', 'INT', 'HTTP状态码')),
        indexes=('KEY ix_external_call_app_time (app_code,created)',
                 'KEY ix_external_call_status_time (status_code,created)',
                 'KEY ix_external_call_request (request_code)')),
    'notify_accounts': Record('NOTIFICATION_ACCOUNT', '通知账号', (_EXTERNAL, _NAME,
        field('type', 'channel_code', 'VARCHAR(64)', '渠道类型'),
        field('enabled', 'enabled', 'TINYINT', '启用标识'),
        field('host', 'host_name', 'VARCHAR(255)', '服务地址'),
        field('port', 'port_number', 'INT', '端口'),
        field('user', 'login_name', 'VARCHAR(255)', '登录名'))),
    'notify_templates': Record('NOTIFICATION_TEMPLATE', '通知模板', (_EXTERNAL, _NAME, _KIND,
        field('title_tpl', 'title_template', 'TEXT', '标题模板'),
        field('body_tpl', 'body_template', 'TEXT', '正文模板'),
        field('enabled', 'enabled', 'TINYINT', '启用标识'))),
    'node_rules': Record('MONITOR_RULE', '节点告警规则', (_EXTERNAL, _NAME,
        field('type', 'rule_type', 'VARCHAR(64)', '规则类型'),
        field('enabled', 'enabled', 'TINYINT', '启用标识'),
        field('metric', 'metric_code', 'VARCHAR(32)', '指标编码'),
        field('op', 'compare_code', 'VARCHAR(16)', '比较方式'),
        field('threshold', 'threshold_value', 'DOUBLE', '阈值'),
        field('duration_sec', 'duration_seconds', 'INT', '持续秒数'),
        field('cooldown_min', 'cooldown_minutes', 'INT', '冷却分钟'),
        field('aggregate', 'aggregate_code', 'VARCHAR(16)', '聚合方式'),
        field('service_name', 'service_code', 'VARCHAR(255)', '服务编码'))),
    'node_groups': Record('MONITOR_GROUP', '节点告警分组', (_EXTERNAL, _NAME,
        field('enabled', 'enabled', 'TINYINT', '启用标识'))),
}

AUDIT_FIELDS = (
    "org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID'",
    "del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]'",
    "creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人'",
    "modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人'",
    "created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间'",
    "modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间'",
)


def ddl(table, comment, fields, indexes=(), *, link=False):
    identity = "id BIGINT NOT NULL" + (" AUTO_INCREMENT" if link else "") + " COMMENT '主键ID'"
    audit = AUDIT_FIELDS[2:] if link else AUDIT_FIELDS
    performance = [f'KEY {name} ({columns})' for name, columns in PERFORMANCE_INDEXES.get(table, {}).items()]
    columns = [identity, *fields, *audit, 'PRIMARY KEY (id)', *indexes, *performance]
    return (f'CREATE TABLE IF NOT EXISTS {table} (\n  ' + ',\n  '.join(columns)
            + f"\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='{comment}';")


def record_ddl(record):
    target_columns = (
        "region_id BIGINT DEFAULT NULL COMMENT '大区ID'",
        "machine_id BIGINT DEFAULT NULL COMMENT '机器ID'",
    ) if record.target else ()
    return ddl(record.table, record.comment, (
        "scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID'",
        *target_columns,
        "record_key CHAR(64) NOT NULL COMMENT '记录去重键'",
        "ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序'",
        *(f"{f.column} {f.sql} COMMENT '{f.comment}'" for f in record.fields),
        "extra_json JSON NOT NULL COMMENT '扩展属性'",
    ), (f"UNIQUE KEY uk_{record.table.lower()} (scope_user_id,record_key)",
        f"KEY ix_{record.table.lower()}_scope (scope_user_id,del_flag,ordinal)", *record.indexes))


SUPPLEMENTAL = {
    'STATE_COLLECTION': ddl('STATE_COLLECTION', '业务记录集合', (
        "state_key VARCHAR(64) NOT NULL COMMENT '记录类型'",
        "scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID'",
    ), ("UNIQUE KEY uk_state_collection (state_key,scope_user_id)",)),
    'TASK_DEFINITION': ddl('TASK_DEFINITION', '自动化任务', (
        "task_key VARCHAR(120) NOT NULL COMMENT '任务编码'",
        "task_name VARCHAR(255) NOT NULL COMMENT '任务名称'",
        "task_type VARCHAR(40) NOT NULL COMMENT '任务类型'",
        "owner_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '执行用户ID'",
        "managed TINYINT NOT NULL DEFAULT 0 COMMENT '系统管理'",
        "enabled TINYINT NOT NULL DEFAULT 1 COMMENT '启用标识'",
        "schedule_type VARCHAR(16) NOT NULL COMMENT '计划类型'",
        "interval_seconds INT DEFAULT NULL COMMENT '运行间隔秒数'",
        "schedule_hour TINYINT DEFAULT NULL COMMENT '定点小时'",
        "schedule_minute TINYINT DEFAULT NULL COMMENT '定点分钟'",
        "schedule_weekday TINYINT DEFAULT NULL COMMENT '定点星期'",
        "schedule_day TINYINT DEFAULT NULL COMMENT '定点日期'",
        "timezone_name VARCHAR(64) NOT NULL COMMENT '时区'",
        "next_run_at DATETIME(6) DEFAULT NULL COMMENT '下次运行时间'",
    ), ("UNIQUE KEY uk_task_key (task_key)", "KEY ix_task_due (enabled,del_flag,next_run_at)")),
    'TASK_RUN': ddl('TASK_RUN', '任务运行队列', (
        "task_id BIGINT NOT NULL COMMENT '任务ID'",
        "owner_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '执行用户ID'",
        "task_type VARCHAR(40) NOT NULL COMMENT '任务类型'",
        "status_code VARCHAR(20) NOT NULL COMMENT '运行状态'",
        "trigger_type VARCHAR(16) NOT NULL COMMENT '触发方式'",
        "enqueued_at DATETIME(6) NOT NULL COMMENT '入队时间'",
        "started_at DATETIME(6) DEFAULT NULL COMMENT '开始时间'",
        "finished_at DATETIME(6) DEFAULT NULL COMMENT '结束时间'",
        "worker_token VARCHAR(64) DEFAULT NULL COMMENT '执行实例标识'",
        "result_json JSON DEFAULT NULL COMMENT '执行结果'",
        "error_text TEXT COMMENT '错误摘要'",
    ), ("KEY ix_task_claim (status_code,enqueued_at,id)",
        "KEY ix_task_active (task_id,status_code)", "KEY ix_task_runs_user (owner_user_id,enqueued_at)")),
    'TASK_RUN_LOG': ddl('TASK_RUN_LOG', '任务执行日志', (
        "run_id BIGINT NOT NULL COMMENT '运行ID'",
        "logged_at DATETIME(6) NOT NULL COMMENT '日志时间'",
        "level_code VARCHAR(16) NOT NULL COMMENT '日志级别'",
        "message TEXT NOT NULL COMMENT '日志内容'",
    ), ("KEY ix_task_log_run (run_id,logged_at,id)",)),
    'MACHINE_POOL_SNAPSHOT': ddl('MACHINE_POOL_SNAPSHOT', '机器池最新快照', (
        "machine_id BIGINT NOT NULL COMMENT '机器ID'",
        "attempted_at DATETIME(6) NOT NULL COMMENT '最近采集时间'",
        "sampled_at DATETIME(6) DEFAULT NULL COMMENT '指标采样时间'",
        "state_code VARCHAR(24) NOT NULL COMMENT '采集状态'",
        "stats_json JSON DEFAULT NULL COMMENT '节点指标'",
        "docker_json JSON DEFAULT NULL COMMENT '容器运行状态'",
        "swarm_json JSON DEFAULT NULL COMMENT '服务与任务指标'",
        "error_code VARCHAR(32) DEFAULT NULL COMMENT '采集错误编码'",
    ), ("UNIQUE KEY uk_machine_pool_machine (machine_id)",)),
    'MACHINE_POOL_LOG': ddl('MACHINE_POOL_LOG', '机器池采集状态日志', (
        "machine_id BIGINT NOT NULL COMMENT '机器ID'",
        "attempted_at DATETIME(6) NOT NULL COMMENT '采集时间'",
        "state_code VARCHAR(24) NOT NULL COMMENT '采集状态'",
        "error_code VARCHAR(32) DEFAULT NULL COMMENT '采集错误编码'",
    ), ("UNIQUE KEY uk_machine_pool_log (machine_id,attempted_at)",
        "KEY ix_machine_pool_log_time (attempted_at)")),
    'MACHINE_SAMPLE': ddl('MACHINE_SAMPLE', '机器监控采样', (
        "machine_id BIGINT NOT NULL COMMENT '机器ID'",
        "region_id BIGINT NOT NULL COMMENT '大区ID'",
        "sampled_at DATETIME NOT NULL COMMENT '采样时间'",
        "source_code VARCHAR(24) NOT NULL COMMENT '采集来源'",
        "cpu_percent DOUBLE DEFAULT NULL COMMENT 'CPU使用率'",
        "memory_percent DOUBLE DEFAULT NULL COMMENT '内存使用率'",
        "disk_percent DOUBLE DEFAULT NULL COMMENT '根分区使用率'",
        "swap_percent DOUBLE DEFAULT NULL COMMENT '交换区使用率'",
        "load_1 DOUBLE DEFAULT NULL COMMENT '一分钟负载'",
    ), ("UNIQUE KEY uk_machine_sample (machine_id,sampled_at,source_code)",
        "KEY ix_machine_sample_time (sampled_at,id)")),
    'MONITOR_CHECK': ddl('MONITOR_CHECK', '节点监控执行', (
        "check_key CHAR(64) NOT NULL COMMENT '检查标识'",
        "checked_at DATETIME(6) NOT NULL COMMENT '检查时间'",
        "checked_label VARCHAR(64) DEFAULT NULL COMMENT '检查显示时间'",
        "targets INT NOT NULL COMMENT '目标数'",
        "checked_count INT NOT NULL COMMENT '成功采集数'",
        "alert_count INT NOT NULL COMMENT '告警数'",
        "success TINYINT NOT NULL COMMENT '检查是否成功'",
    ), ("UNIQUE KEY uk_monitor_check (check_key)", "KEY ix_monitor_check_time (checked_at,id)")),
    'ALERT_EVENT': ddl('ALERT_EVENT', '告警与采集异常', (
        "check_id BIGINT NOT NULL COMMENT '检查ID'",
        "event_no INT NOT NULL COMMENT '检查内序号'",
        "event_type VARCHAR(24) NOT NULL COMMENT '事件类型'",
        "event_code VARCHAR(120) DEFAULT NULL COMMENT '规则编码'",
        "metric_code VARCHAR(32) DEFAULT NULL COMMENT '指标编码'",
        "event_text VARCHAR(512) DEFAULT NULL COMMENT '告警描述'",
        "region_label VARCHAR(255) DEFAULT NULL COMMENT '原始大区标识'",
        "target_label VARCHAR(255) DEFAULT NULL COMMENT '原始机器标识'",
        "details_json JSON NOT NULL COMMENT '事件详情'",
    ), ("UNIQUE KEY uk_alert_check_event (check_id,event_no)",)),
    'ALERT_EVENT_MACHINE': ddl('ALERT_EVENT_MACHINE', '告警关联机器', (
        "event_id BIGINT NOT NULL COMMENT '告警ID'",
        "machine_id BIGINT NOT NULL COMMENT '机器ID'",
    ), ("UNIQUE KEY uk_alert_machine (event_id,machine_id)", "KEY ix_alert_machine (machine_id,event_id)"), link=True),
    'MONITOR_GROUP_MACHINE': ddl('MONITOR_GROUP_MACHINE', '监控分组关联机器', (
        "group_id BIGINT NOT NULL COMMENT '监控分组ID'",
        "machine_id BIGINT NOT NULL COMMENT '机器ID'",
        "ordinal INT NOT NULL COMMENT '排序'",
    ), ("UNIQUE KEY uk_monitor_group_machine (group_id,machine_id)",), link=True),
    'DEPLOYMENT_TARGET': ddl('DEPLOYMENT_TARGET', '发布目标机器', (
        "deployment_id BIGINT NOT NULL COMMENT '发布记录ID'",
        "machine_id BIGINT NOT NULL COMMENT '机器ID'",
        "ordinal INT NOT NULL COMMENT '排序'",
    ), ("UNIQUE KEY uk_deployment_target (deployment_id,machine_id)",), link=True),
    'DEPLOYMENT_SERVICE': ddl('DEPLOYMENT_SERVICE', '发布服务版本', (
        "deployment_id BIGINT NOT NULL COMMENT '发布记录ID'",
        "service_code VARCHAR(255) NOT NULL COMMENT '服务编码'",
        "version_name VARCHAR(255) NOT NULL COMMENT '版本名称'",
    ), ("UNIQUE KEY uk_deployment_svc (deployment_id,service_code)",), link=True),
    'OPS_EVENT': ddl('OPS_EVENT', '系统与操作事件', (
        "owner_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '操作用户ID'",
        "machine_id BIGINT DEFAULT NULL COMMENT '机器ID'",
        "event_at DATETIME(6) NOT NULL COMMENT '事件时间'",
        "level_code VARCHAR(16) NOT NULL COMMENT '级别'",
        "module_name VARCHAR(64) NOT NULL COMMENT '模块'",
        "message VARCHAR(512) NOT NULL COMMENT '事件摘要'",
        "detail_text TEXT COMMENT '事件详情'",
    ), ("KEY ix_ops_event_user (owner_user_id,event_at,id)", "KEY ix_ops_event_time (event_at,id)")),
}

OPERATIONS_DDL = {**{spec.table: record_ddl(spec) for spec in RECORDS.values()}, **SUPPLEMENTAL}
OPERATION_LINK_TABLES = frozenset({'ALERT_EVENT_MACHINE', 'MONITOR_GROUP_MACHINE',
                                  'DEPLOYMENT_TARGET', 'DEPLOYMENT_SERVICE'})

SCHEMA_MODULES = {
    'SYSTEM': ('系统基础', ('ORGANIZATION', 'SCHEMA_VERSION', 'CONFIG_ITEM', 'PUBLIC_STATE',
                        'USER_STATE', 'STATE_COLLECTION', 'LEGACY_RECORD', 'OPS_EVENT')),
    'ACCESS': ('用户与权限', ('USER_ACCOUNT', 'ACCESS_ROLE', 'USER_GROUP', 'USER_ROLE',
                         'USER_GROUP_MEMBER', 'USER_PREFERENCE', 'USER_CREDENTIAL')),
    'RESOURCE': ('机器资源', ('REGION', 'MACHINE', 'USER_REGION', 'GROUP_REGION',
                          'USER_MACHINE', 'GROUP_MACHINE', 'USER_RESOURCE_SCOPE')),
    'BASTION': ('堡垒机', ('BASTION_SESSION', 'BASTION_REQUEST', 'BASTION_CANDIDATE_DISMISSAL')),
    'STORAGE': ('文件与存储', ('UPLOAD_RECORD', 'TRANSFER_RECORD')),
    'RELEASE': ('部署发布', ('DEPLOYMENT', 'DEPLOYMENT_TARGET', 'DEPLOYMENT_SERVICE',
                         'RELEASE_PLAN', 'RELEASE_MILESTONE')),
    'AUTOMATION': ('自动化任务', ('TASK_DEFINITION', 'TASK_RUN', 'TASK_RUN_LOG')),
    'MONITOR': ('监控告警', ('MACHINE_POOL_SNAPSHOT', 'MACHINE_POOL_LOG', 'MACHINE_SAMPLE', 'MONITOR_CHECK', 'MONITOR_RULE', 'MONITOR_GROUP',
                         'MONITOR_GROUP_MACHINE', 'ALERT_EVENT', 'ALERT_EVENT_MACHINE')),
    'NOTIFICATION': ('通知', ('NOTIFICATION_ACCOUNT', 'NOTIFICATION_TEMPLATE', 'NOTIFICATION_DELIVERY')),
}
