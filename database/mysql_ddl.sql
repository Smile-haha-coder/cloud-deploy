-- CloudDeploy Pro MySQL 8.0.11+ 全量建表脚本。
SET NAMES utf8mb4;
SET time_zone = '+00:00';

-- 系统基础

CREATE TABLE IF NOT EXISTS ORGANIZATION (
  id BIGINT NOT NULL COMMENT '主键ID',
  org_name VARCHAR(128) NOT NULL COMMENT '机构名称',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='机构';

CREATE TABLE IF NOT EXISTS SCHEMA_VERSION (
  id BIGINT NOT NULL COMMENT '主键ID',
  schema_version INT UNSIGNED NOT NULL COMMENT '版本号',
  entity_sections TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '实体配置项标记',
  source_summary JSON NOT NULL COMMENT '迁移摘要',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  operational_ready TINYINT NOT NULL DEFAULT 0 COMMENT '业务数据迁移完成',
  schema_slot TINYINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '系统版本项',
  UNIQUE KEY uk_schema_slot (schema_slot),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='版本';

CREATE TABLE IF NOT EXISTS CONFIG_ITEM (
  id BIGINT NOT NULL COMMENT '主键ID',
  config_key VARCHAR(120) NOT NULL COMMENT '配置项',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  config_value JSON NOT NULL COMMENT '配置内容',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  KEY ix_section_order (del_flag, ordinal),
  UNIQUE KEY uk_config_item (config_key),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='配置';

CREATE TABLE IF NOT EXISTS PUBLIC_STATE (
  id BIGINT NOT NULL COMMENT '主键ID',
  state_key VARCHAR(64) NOT NULL COMMENT '记录类型',
  data_json JSON NOT NULL COMMENT '记录内容',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_public_state (state_key),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='公共运行记录';

CREATE TABLE IF NOT EXISTS USER_STATE (
  id BIGINT NOT NULL COMMENT '主键ID',
  state_key VARCHAR(64) NOT NULL COMMENT '记录类型',
  user_id BIGINT DEFAULT NULL COMMENT '用户ID',
  data_json JSON NOT NULL COMMENT '记录内容',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_state (state_key, user_id),
  KEY ix_state_owner (user_id, del_flag, state_key),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='运行记录';

CREATE TABLE IF NOT EXISTS STATE_COLLECTION (
  id BIGINT NOT NULL COMMENT '主键ID',
  state_key VARCHAR(64) NOT NULL COMMENT '记录类型',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_state_collection (state_key,scope_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='业务记录集合';

CREATE TABLE IF NOT EXISTS LEGACY_RECORD (
  id BIGINT NOT NULL COMMENT '主键ID',
  source_path VARCHAR(512) NOT NULL COMMENT '来源路径',
  reason VARCHAR(255) NOT NULL COMMENT '原因',
  raw_content LONGBLOB NOT NULL COMMENT '原始内容',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='历史数据';

CREATE TABLE IF NOT EXISTS OPS_EVENT (
  id BIGINT NOT NULL COMMENT '主键ID',
  owner_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '操作用户ID',
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  event_at DATETIME(6) NOT NULL COMMENT '事件时间',
  level_code VARCHAR(16) NOT NULL COMMENT '级别',
  module_name VARCHAR(64) NOT NULL COMMENT '模块',
  message VARCHAR(512) NOT NULL COMMENT '事件摘要',
  detail_text TEXT COMMENT '事件详情',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  KEY ix_ops_event_user (owner_user_id,event_at,id),
  KEY ix_ops_event_time (event_at,id),
  KEY ix_ops_event_list (del_flag,event_at),
  KEY ix_ops_event_owner_list (owner_user_id,del_flag,event_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='系统与操作事件';

-- 用户与权限

CREATE TABLE IF NOT EXISTS USER_ACCOUNT (
  id BIGINT NOT NULL COMMENT '主键ID',
  user_code VARCHAR(120) NOT NULL COMMENT '用户编码',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  login_name VARCHAR(255) DEFAULT NULL COMMENT '登录名',
  user_name VARCHAR(255) DEFAULT NULL COMMENT '用户名称',
  enabled TINYINT DEFAULT NULL COMMENT '启用标识',
  scope_enabled TINYINT DEFAULT NULL COMMENT '资源范围启用',
  field_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '字段标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  KEY ix_user_order (del_flag, ordinal),
  KEY ix_user_login (login_name, del_flag),
  UNIQUE KEY uk_user_account (user_code),
  password TEXT COMMENT '登录密码验证值',
  last_login_at DATETIME(6) DEFAULT NULL COMMENT '最近成功登录时间 UTC',
  user_ocid VARCHAR(255) DEFAULT NULL COMMENT '用户OCID',
  tenancy_ocid VARCHAR(255) DEFAULT NULL COMMENT '租户OCID',
  fingerprint VARCHAR(255) DEFAULT NULL COMMENT '密钥指纹',
  key_file VARCHAR(1024) DEFAULT NULL COMMENT '密钥路径',
  profile_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '认证字段标记',
  profile_extra JSON DEFAULT NULL COMMENT '个人资料扩展',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户';

CREATE TABLE IF NOT EXISTS EXTERNAL_API_CALL (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  status_code VARCHAR(64) COMMENT '状态',
  endpoint_code VARCHAR(80) COMMENT '接口路径',
  app_code VARCHAR(40) COMMENT '应用编码',
  request_code VARCHAR(120) COMMENT '请求追踪编号',
  ip_address VARCHAR(64) COMMENT '调用来源地址',
  started_at VARCHAR(64) COMMENT '调用开始时间',
  completed_at VARCHAR(64) COMMENT '调用结束时间',
  duration_ms INT COMMENT '耗时毫秒',
  http_status INT COMMENT 'HTTP状态码',
  extra_json JSON NOT NULL COMMENT '扩展数据',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_external_api_call (scope_user_id,record_key),
  KEY ix_external_api_call_scope (scope_user_id,del_flag,ordinal),
  KEY ix_external_call_app_time (app_code,created),
  KEY ix_external_call_status_time (status_code,created),
  KEY ix_external_call_request (request_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='外部接口调用链路';

CREATE TABLE IF NOT EXISTS ACCESS_ROLE (
  id BIGINT NOT NULL COMMENT '主键ID',
  role_code VARCHAR(120) NOT NULL COMMENT '角色编码',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  role_name VARCHAR(255) DEFAULT NULL COMMENT '角色名称',
  builtin TINYINT DEFAULT NULL COMMENT '内置标识',
  permissions JSON DEFAULT NULL COMMENT '菜单权限',
  actions JSON DEFAULT NULL COMMENT '操作权限',
  field_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '字段标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  KEY ix_role_order (del_flag, ordinal),
  UNIQUE KEY uk_access_role (role_code),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='角色';

CREATE TABLE IF NOT EXISTS USER_GROUP (
  id BIGINT NOT NULL COMMENT '主键ID',
  group_code VARCHAR(120) NOT NULL COMMENT '用户组编码',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  group_name VARCHAR(255) DEFAULT NULL COMMENT '用户组名称',
  field_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '字段标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  KEY ix_group_order (del_flag, ordinal),
  UNIQUE KEY uk_user_group (group_code),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户组';

CREATE TABLE IF NOT EXISTS USER_ROLE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  role_id BIGINT NOT NULL COMMENT '角色ID',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  KEY ix_ur_role (role_id, user_id),
  UNIQUE KEY uk_user_role (user_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户角色关联';

CREATE TABLE IF NOT EXISTS USER_GROUP_MEMBER (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  group_id BIGINT NOT NULL COMMENT '用户组ID',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_group_member (user_id, ordinal),
  KEY ix_ug_group (group_id, user_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户组关联';

CREATE TABLE IF NOT EXISTS USER_PREFERENCE (
  id BIGINT NOT NULL COMMENT '主键ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  data_json JSON NOT NULL COMMENT '用户设置',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_preference (user_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户设置';

CREATE TABLE IF NOT EXISTS USER_CREDENTIAL (
  id BIGINT NOT NULL COMMENT '主键ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  credential_type VARCHAR(16) NOT NULL COMMENT '凭据类型',
  credential_key VARCHAR(255) NOT NULL COMMENT '资源标识',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  login_user VARCHAR(255) DEFAULT NULL COMMENT '登录用户',
  ssh_user VARCHAR(255) DEFAULT NULL COMMENT 'SSH用户',
  password TEXT COMMENT '登录密码',
  auth_mode VARCHAR(64) DEFAULT NULL COMMENT '认证方式',
  key_file VARCHAR(1024) DEFAULT NULL COMMENT '密钥路径',
  field_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '字段标识',
  data_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_credential (user_id, credential_type, credential_key),
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  region_id BIGINT DEFAULT NULL COMMENT '大区ID',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户凭据';

-- 机器资源

CREATE TABLE IF NOT EXISTS REGION (
  id BIGINT NOT NULL COMMENT '主键ID',
  region_code VARCHAR(120) NOT NULL COMMENT '大区编码',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  machine_split TINYINT NOT NULL DEFAULT 0 COMMENT '机器拆分标识',
  region_name VARCHAR(255) DEFAULT NULL COMMENT '大区名称',
  region_type VARCHAR(64) DEFAULT NULL COMMENT '大区类型',
  owner_user_id BIGINT DEFAULT NULL COMMENT '归属用户ID',
  visibility VARCHAR(32) DEFAULT NULL COMMENT '可见范围',
  timezone VARCHAR(64) DEFAULT NULL COMMENT '时区',
  bastion_ocid VARCHAR(255) DEFAULT NULL COMMENT '堡垒机OCID',
  bastion_host VARCHAR(255) DEFAULT NULL COMMENT '堡垒机地址',
  oci_region VARCHAR(120) DEFAULT NULL COMMENT 'OCI区域',
  ssh_user VARCHAR(255) DEFAULT NULL COMMENT '默认SSH用户',
  key_file VARCHAR(1024) DEFAULT NULL COMMENT '默认密钥路径',
  field_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '字段标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  KEY ix_region_order (del_flag, ordinal),
  UNIQUE KEY uk_region (region_code),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='大区';

CREATE TABLE IF NOT EXISTS MACHINE (
  id BIGINT NOT NULL COMMENT '主键ID',
  region_id BIGINT NOT NULL COMMENT '大区ID',
  machine_code VARCHAR(255) NOT NULL COMMENT '机器标识',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  machine_role VARCHAR(255) DEFAULT NULL COMMENT '机器角色',
  ip_address VARCHAR(255) DEFAULT NULL COMMENT '地址',
  deploy_role VARCHAR(120) DEFAULT NULL COMMENT '部署角色',
  conn_type VARCHAR(64) DEFAULT NULL COMMENT '连接类型',
  owner_user_id BIGINT DEFAULT NULL COMMENT '归属用户ID',
  visibility VARCHAR(32) DEFAULT NULL COMMENT '可见范围',
  external_code VARCHAR(255) DEFAULT NULL COMMENT '节点标识',
  machine_ocid VARCHAR(255) DEFAULT NULL COMMENT '实例OCID',
  swarm_host VARCHAR(255) DEFAULT NULL COMMENT 'Swarm地址',
  scp_host VARCHAR(255) DEFAULT NULL COMMENT '文件传输地址',
  ssh_port INT DEFAULT NULL COMMENT 'SSH端口',
  login_user VARCHAR(255) DEFAULT NULL COMMENT '默认登录用户',
  ssh_user VARCHAR(255) DEFAULT NULL COMMENT '默认SSH用户',
  password TEXT COMMENT '默认登录密码',
  auth_mode VARCHAR(64) DEFAULT NULL COMMENT '默认认证方式',
  key_file VARCHAR(1024) DEFAULT NULL COMMENT '默认密钥路径',
  field_mask INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '字段标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT '0' COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_machine (region_id, machine_code),
  KEY ix_machine_region (region_id, del_flag, ordinal),
  KEY ix_machine_ip (ip_address, del_flag),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='机器';

CREATE TABLE IF NOT EXISTS USER_REGION (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  region_id BIGINT NOT NULL COMMENT '大区ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_region (region_id, ordinal),
  KEY ix_user_region_principal (user_id, region_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户大区授权';

CREATE TABLE IF NOT EXISTS GROUP_REGION (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  region_id BIGINT NOT NULL COMMENT '大区ID',
  group_id BIGINT NOT NULL COMMENT '用户组ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_group_region (region_id, ordinal),
  KEY ix_group_region_principal (group_id, region_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户组大区授权';

CREATE TABLE IF NOT EXISTS USER_MACHINE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_machine (machine_id, ordinal),
  KEY ix_user_machine_principal (user_id, machine_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户机器授权';

CREATE TABLE IF NOT EXISTS GROUP_MACHINE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  group_id BIGINT NOT NULL COMMENT '用户组ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '排序',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_group_machine (machine_id, ordinal),
  KEY ix_group_machine_principal (group_id, machine_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户组机器授权';

CREATE TABLE IF NOT EXISTS USER_RESOURCE_SCOPE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  user_id BIGINT NOT NULL COMMENT '用户ID',
  region_id BIGINT NOT NULL COMMENT '大区ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '授权项序号',
  scope_type VARCHAR(16) NOT NULL COMMENT '范围类型',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  UNIQUE KEY uk_user_resource_scope (user_id, region_id, ordinal),
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户资源范围';

-- 堡垒机

CREATE TABLE IF NOT EXISTS BASTION_SESSION (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  region_id BIGINT DEFAULT NULL COMMENT '大区ID',
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  session_name VARCHAR(512) COMMENT '会话名称',
  session_ocid VARCHAR(512) COMMENT 'OCI会话标识',
  started_at DATETIME(6) COMMENT '会话开始时间',
  expires_at DATETIME(6) COMMENT '会话到期时间',
  synced_at DATETIME(6) COMMENT '同步时间',
  session_state VARCHAR(32) COMMENT '会话状态',
  ip_address VARCHAR(255) COMMENT '目标地址',
  ssh_user VARCHAR(255) COMMENT 'SSH用户名',
  ssh_command TEXT COMMENT 'SSH命令',
  bastion_host VARCHAR(255) COMMENT '接入地址',
  key_fingerprint VARCHAR(128) COMMENT '密钥指纹',
  applicant_user_id BIGINT COMMENT '申请用户ID',
  verify_type VARCHAR(32) COMMENT '归属核验方式',
  request_code VARCHAR(120) COMMENT '申请记录编码',
  preferred TINYINT COMMENT '默认使用标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_bastion_session (scope_user_id,record_key),
  KEY ix_bastion_session_scope (scope_user_id,del_flag,ordinal),
  KEY ix_bastion_session_expiry (scope_user_id,expires_at),
  KEY ix_bastion_live_pool (del_flag,expires_at,machine_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='堡垒机会话';

CREATE TABLE IF NOT EXISTS BASTION_REQUEST (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  region_id BIGINT DEFAULT NULL COMMENT '大区ID',
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  status_code VARCHAR(64) COMMENT '状态',
  error_text TEXT COMMENT '错误信息',
  request_type VARCHAR(32) COMMENT '申请方式',
  requested_at DATETIME(6) COMMENT '申请时间',
  duration_ms INT COMMENT '耗时毫秒',
  session_ocid VARCHAR(512) COMMENT 'OCI会话标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_bastion_request (scope_user_id,record_key),
  KEY ix_bastion_request_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='堡垒机申请';

CREATE TABLE IF NOT EXISTS BASTION_CANDIDATE_DISMISSAL (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  region_id BIGINT DEFAULT NULL COMMENT '大区ID',
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_bastion_candidate_dismissal (scope_user_id,record_key),
  KEY ix_bastion_candidate_dismissal_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='堡垒机会话忽略记录';

-- 文件与存储

CREATE TABLE IF NOT EXISTS UPLOAD_RECORD (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  status_code VARCHAR(64) COMMENT '状态',
  event_label VARCHAR(64) COMMENT '原始时间',
  error_text TEXT COMMENT '错误信息',
  bucket_name VARCHAR(255) COMMENT '存储桶',
  object_path VARCHAR(1024) COMMENT '对象路径',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_upload_record (scope_user_id,record_key),
  KEY ix_upload_record_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='上传记录';

CREATE TABLE IF NOT EXISTS TRANSFER_RECORD (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  status_code VARCHAR(64) COMMENT '状态',
  event_label VARCHAR(64) COMMENT '原始时间',
  error_text TEXT COMMENT '错误信息',
  byte_size BIGINT COMMENT '字节数',
  direction_code VARCHAR(32) COMMENT '传输方向',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_transfer_record (scope_user_id,record_key),
  KEY ix_transfer_record_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='文件传输记录';

-- 部署发布

CREATE TABLE IF NOT EXISTS DEPLOYMENT (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  region_id BIGINT DEFAULT NULL COMMENT '大区ID',
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  status_code VARCHAR(64) COMMENT '状态',
  kind_code VARCHAR(64) COMMENT '类别',
  summary TEXT COMMENT '摘要',
  phase_code VARCHAR(64) COMMENT '阶段',
  started_label VARCHAR(64) COMMENT '原始开始时间',
  finished_label VARCHAR(64) COMMENT '原始结束时间',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_deployment (scope_user_id,record_key),
  KEY ix_deployment_scope (scope_user_id,del_flag,ordinal),
  KEY ix_deployment_region_history (scope_user_id,region_id,del_flag,ordinal),
  KEY ix_deployment_external (external_code,del_flag)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='部署记录';

CREATE TABLE IF NOT EXISTS DEPLOYMENT_TARGET (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  deployment_id BIGINT NOT NULL COMMENT '发布记录ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  ordinal INT NOT NULL COMMENT '排序',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_deployment_target (deployment_id,machine_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='发布目标机器';

CREATE TABLE IF NOT EXISTS DEPLOYMENT_SERVICE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  deployment_id BIGINT NOT NULL COMMENT '发布记录ID',
  service_code VARCHAR(255) NOT NULL COMMENT '服务编码',
  version_name VARCHAR(255) NOT NULL COMMENT '版本名称',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_deployment_svc (deployment_id,service_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='发布服务版本';

CREATE TABLE IF NOT EXISTS RELEASE_PLAN (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  title VARCHAR(512) COMMENT '标题',
  status_code VARCHAR(64) COMMENT '状态',
  service_code VARCHAR(255) COMMENT '服务编码',
  version_name VARCHAR(255) COMMENT '版本',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_release_plan (scope_user_id,record_key),
  KEY ix_release_plan_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='版本发布计划';

CREATE TABLE IF NOT EXISTS RELEASE_MILESTONE (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  region_id BIGINT DEFAULT NULL COMMENT '大区ID',
  machine_id BIGINT DEFAULT NULL COMMENT '机器ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  service_code VARCHAR(255) COMMENT '服务编码',
  version_name VARCHAR(255) COMMENT '版本',
  released_label VARCHAR(64) COMMENT '原始发布时间',
  manifest_path VARCHAR(1024) COMMENT '发布文件路径',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_release_milestone (scope_user_id,record_key),
  KEY ix_release_milestone_scope (scope_user_id,del_flag,ordinal),
  KEY ix_milestone_service_history (scope_user_id,service_code,region_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='版本里程碑';

-- 自动化任务

CREATE TABLE IF NOT EXISTS TASK_DEFINITION (
  id BIGINT NOT NULL COMMENT '主键ID',
  task_key VARCHAR(120) NOT NULL COMMENT '任务编码',
  task_name VARCHAR(255) NOT NULL COMMENT '任务名称',
  task_type VARCHAR(40) NOT NULL COMMENT '任务类型',
  owner_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '执行用户ID',
  managed TINYINT NOT NULL DEFAULT 0 COMMENT '系统管理',
  enabled TINYINT NOT NULL DEFAULT 1 COMMENT '启用标识',
  schedule_type VARCHAR(16) NOT NULL COMMENT '计划类型',
  interval_seconds INT DEFAULT NULL COMMENT '运行间隔秒数',
  schedule_hour TINYINT DEFAULT NULL COMMENT '定点小时',
  schedule_minute TINYINT DEFAULT NULL COMMENT '定点分钟',
  schedule_weekday TINYINT DEFAULT NULL COMMENT '定点星期',
  schedule_day TINYINT DEFAULT NULL COMMENT '定点日期',
  timezone_name VARCHAR(64) NOT NULL COMMENT '时区',
  next_run_at DATETIME(6) DEFAULT NULL COMMENT '下次运行时间',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_task_key (task_key),
  KEY ix_task_due (enabled,del_flag,next_run_at),
  KEY ix_task_def_list (del_flag,next_run_at),
  KEY ix_task_def_owner_list (owner_user_id,del_flag,next_run_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='自动化任务';

CREATE TABLE IF NOT EXISTS TASK_RUN (
  id BIGINT NOT NULL COMMENT '主键ID',
  task_id BIGINT NOT NULL COMMENT '任务ID',
  owner_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '执行用户ID',
  task_type VARCHAR(40) NOT NULL COMMENT '任务类型',
  status_code VARCHAR(20) NOT NULL COMMENT '运行状态',
  trigger_type VARCHAR(16) NOT NULL COMMENT '触发方式',
  enqueued_at DATETIME(6) NOT NULL COMMENT '入队时间',
  started_at DATETIME(6) DEFAULT NULL COMMENT '开始时间',
  finished_at DATETIME(6) DEFAULT NULL COMMENT '结束时间',
  worker_token VARCHAR(64) DEFAULT NULL COMMENT '执行实例标识',
  result_json JSON DEFAULT NULL COMMENT '执行结果',
  error_text TEXT COMMENT '错误摘要',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  KEY ix_task_claim (status_code,enqueued_at,id),
  KEY ix_task_active (task_id,status_code),
  KEY ix_task_runs_user (owner_user_id,enqueued_at),
  KEY ix_task_run_type_queue (task_type,status_code,del_flag,enqueued_at),
  KEY ix_task_run_list (del_flag,enqueued_at),
  KEY ix_task_run_owner_list (owner_user_id,del_flag,enqueued_at),
  KEY ix_task_run_status_list (status_code,del_flag,enqueued_at),
  KEY ix_task_run_owner_status_list (owner_user_id,status_code,del_flag,enqueued_at),
  KEY ix_task_run_running_scope (owner_user_id,task_type,status_code,del_flag)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='任务运行队列';

CREATE TABLE IF NOT EXISTS TASK_RUN_LOG (
  id BIGINT NOT NULL COMMENT '主键ID',
  run_id BIGINT NOT NULL COMMENT '运行ID',
  logged_at DATETIME(6) NOT NULL COMMENT '日志时间',
  level_code VARCHAR(16) NOT NULL COMMENT '日志级别',
  message TEXT NOT NULL COMMENT '日志内容',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  KEY ix_task_log_run (run_id,logged_at,id),
  KEY ix_task_log_visible (run_id,del_flag,logged_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='任务执行日志';

-- 监控告警

CREATE TABLE IF NOT EXISTS MACHINE_POOL_SNAPSHOT (
  id BIGINT NOT NULL COMMENT '主键ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  attempted_at DATETIME(6) NOT NULL COMMENT '最近采集时间',
  sampled_at DATETIME(6) DEFAULT NULL COMMENT '指标采样时间',
  state_code VARCHAR(24) NOT NULL COMMENT '采集状态',
  stats_json JSON DEFAULT NULL COMMENT '节点指标',
  docker_json JSON DEFAULT NULL COMMENT '容器运行状态',
  swarm_json JSON DEFAULT NULL COMMENT '服务与任务指标',
  error_code VARCHAR(32) DEFAULT NULL COMMENT '采集错误编码',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_machine_pool_machine (machine_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='机器池最新快照';

CREATE TABLE IF NOT EXISTS MACHINE_POOL_LOG (
  id BIGINT NOT NULL COMMENT '主键ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  attempted_at DATETIME(6) NOT NULL COMMENT '采集时间',
  state_code VARCHAR(24) NOT NULL COMMENT '采集状态',
  error_code VARCHAR(32) DEFAULT NULL COMMENT '采集错误编码',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_machine_pool_log (machine_id,attempted_at),
  KEY ix_machine_pool_log_time (attempted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='机器池采集状态日志';

CREATE TABLE IF NOT EXISTS MACHINE_SAMPLE (
  id BIGINT NOT NULL COMMENT '主键ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  region_id BIGINT NOT NULL COMMENT '大区ID',
  sampled_at DATETIME NOT NULL COMMENT '采样时间',
  source_code VARCHAR(24) NOT NULL COMMENT '采集来源',
  cpu_percent DOUBLE DEFAULT NULL COMMENT 'CPU使用率',
  memory_percent DOUBLE DEFAULT NULL COMMENT '内存使用率',
  disk_percent DOUBLE DEFAULT NULL COMMENT '根分区使用率',
  swap_percent DOUBLE DEFAULT NULL COMMENT '交换区使用率',
  load_1 DOUBLE DEFAULT NULL COMMENT '一分钟负载',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_machine_sample (machine_id,sampled_at,source_code),
  KEY ix_machine_sample_time (sampled_at,id),
  KEY ix_machine_sample_history (machine_id,del_flag,sampled_at),
  KEY ix_machine_sample_retention (source_code,sampled_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='机器监控采样';

CREATE TABLE IF NOT EXISTS MONITOR_CHECK (
  id BIGINT NOT NULL COMMENT '主键ID',
  check_key CHAR(64) NOT NULL COMMENT '检查标识',
  checked_at DATETIME(6) NOT NULL COMMENT '检查时间',
  checked_label VARCHAR(64) DEFAULT NULL COMMENT '检查显示时间',
  targets INT NOT NULL COMMENT '目标数',
  checked_count INT NOT NULL COMMENT '成功采集数',
  alert_count INT NOT NULL COMMENT '告警数',
  success TINYINT NOT NULL COMMENT '检查是否成功',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_monitor_check (check_key),
  KEY ix_monitor_check_time (checked_at,id),
  KEY ix_monitor_check_history (del_flag,checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='节点监控执行';

CREATE TABLE IF NOT EXISTS MONITOR_RULE (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  rule_type VARCHAR(64) COMMENT '规则类型',
  enabled TINYINT COMMENT '启用标识',
  metric_code VARCHAR(32) COMMENT '指标编码',
  compare_code VARCHAR(16) COMMENT '比较方式',
  threshold_value DOUBLE COMMENT '阈值',
  duration_seconds INT COMMENT '持续秒数',
  cooldown_minutes INT COMMENT '冷却分钟',
  aggregate_code VARCHAR(16) COMMENT '聚合方式',
  service_code VARCHAR(255) COMMENT '服务编码',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_monitor_rule (scope_user_id,record_key),
  KEY ix_monitor_rule_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='节点告警规则';

CREATE TABLE IF NOT EXISTS MONITOR_GROUP (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  enabled TINYINT COMMENT '启用标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_monitor_group (scope_user_id,record_key),
  KEY ix_monitor_group_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='节点告警分组';

CREATE TABLE IF NOT EXISTS MONITOR_GROUP_MACHINE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  group_id BIGINT NOT NULL COMMENT '监控分组ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  ordinal INT NOT NULL COMMENT '排序',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_monitor_group_machine (group_id,machine_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='监控分组关联机器';

CREATE TABLE IF NOT EXISTS ALERT_EVENT (
  id BIGINT NOT NULL COMMENT '主键ID',
  check_id BIGINT NOT NULL COMMENT '检查ID',
  event_no INT NOT NULL COMMENT '检查内序号',
  event_type VARCHAR(24) NOT NULL COMMENT '事件类型',
  event_code VARCHAR(120) DEFAULT NULL COMMENT '规则编码',
  metric_code VARCHAR(32) DEFAULT NULL COMMENT '指标编码',
  event_text VARCHAR(512) DEFAULT NULL COMMENT '告警描述',
  region_label VARCHAR(255) DEFAULT NULL COMMENT '原始大区标识',
  target_label VARCHAR(255) DEFAULT NULL COMMENT '原始机器标识',
  details_json JSON NOT NULL COMMENT '事件详情',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_alert_check_event (check_id,event_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='告警与采集异常';

CREATE TABLE IF NOT EXISTS ALERT_EVENT_MACHINE (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  event_id BIGINT NOT NULL COMMENT '告警ID',
  machine_id BIGINT NOT NULL COMMENT '机器ID',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_alert_machine (event_id,machine_id),
  KEY ix_alert_machine (machine_id,event_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='告警关联机器';

-- 通知

CREATE TABLE IF NOT EXISTS NOTIFICATION_ACCOUNT (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  channel_code VARCHAR(64) COMMENT '渠道类型',
  enabled TINYINT COMMENT '启用标识',
  host_name VARCHAR(255) COMMENT '服务地址',
  port_number INT COMMENT '端口',
  login_name VARCHAR(255) COMMENT '登录名',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_notification_account (scope_user_id,record_key),
  KEY ix_notification_account_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='通知账号';

CREATE TABLE IF NOT EXISTS NOTIFICATION_TEMPLATE (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  display_name VARCHAR(512) COMMENT '名称',
  kind_code VARCHAR(64) COMMENT '类别',
  title_template TEXT COMMENT '标题模板',
  body_template TEXT COMMENT '正文模板',
  enabled TINYINT COMMENT '启用标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_notification_template (scope_user_id,record_key),
  KEY ix_notification_template_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='通知模板';

CREATE TABLE IF NOT EXISTS NOTIFICATION_DELIVERY (
  id BIGINT NOT NULL COMMENT '主键ID',
  scope_user_id BIGINT NOT NULL DEFAULT 0 COMMENT '数据范围用户ID',
  record_key CHAR(64) NOT NULL COMMENT '记录去重键',
  ordinal INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '排序',
  external_code VARCHAR(512) COMMENT '业务标识',
  title VARCHAR(512) COMMENT '标题',
  kind_code VARCHAR(64) COMMENT '类别',
  event_label VARCHAR(64) COMMENT '原始时间',
  error_text TEXT COMMENT '错误信息',
  summary TEXT COMMENT '摘要',
  channel_code VARCHAR(64) COMMENT '渠道类型',
  account_code VARCHAR(255) COMMENT '发送账号编码',
  level_code VARCHAR(32) COMMENT '级别',
  success TINYINT COMMENT '成功标识',
  extra_json JSON NOT NULL COMMENT '扩展属性',
  org_id BIGINT(20) DEFAULT NULL COMMENT '机构ID',
  del_flag INT(11) DEFAULT 0 COMMENT '删除标识[0：未删除、1：已删除]',
  creator VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '创建人',
  modifier VARCHAR(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '修改人',
  created TIMESTAMP NULL DEFAULT NULL COMMENT '创建时间',
  modified TIMESTAMP NULL DEFAULT NULL COMMENT '修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_notification_delivery (scope_user_id,record_key),
  KEY ix_notification_delivery_scope (scope_user_id,del_flag,ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='通知投递记录';
