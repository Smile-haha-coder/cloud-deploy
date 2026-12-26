-- CloudDeploy Pro 全量物理模型，适用 MySQL 8.0.16+。
-- 请预先创建并选中本应用专用空数据库，使用 InnoDB 和 utf8mb4。
-- 本文件只建表；初始化数据由 migrate_to_mysql.py 生成，Web 首次启动亦可自动导入。
-- 所有时间为 UTC；is_deleted 为逻辑删除标识，revision 为聚合行版本。
-- data_json 是与应用实际读写事务对应的聚合；机器和权限不额外创建冗余表。
-- 密钥及证书的文件内容不存入数据库，必须保留对应的持久化目录。
SET NAMES utf8mb4;
SET time_zone = '+00:00';

CREATE TABLE IF NOT EXISTS cdp_schema_version (
  id TINYINT UNSIGNED NOT NULL PRIMARY KEY COMMENT '固定为 1',
  schema_version INT UNSIGNED NOT NULL COMMENT '物理模型版本',
  source_summary JSON NOT NULL COMMENT '迁移来源摘要，不含凭据',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  CONSTRAINT chk_cdp_schema_id CHECK (id = 1),
  CONSTRAINT chk_cdp_schema_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='模式版本及一次性初始化标记';

CREATE TABLE IF NOT EXISTS cdp_config_section (
  section_key VARCHAR(120) NOT NULL PRIMARY KEY COMMENT '配置根节点',
  ordinal INT UNSIGNED NOT NULL COMMENT '原配置中的顺序',
  data_json JSON NOT NULL COMMENT '值；实体集合使用 JSON null 标记',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  KEY ix_cdp_section_order (is_deleted, ordinal),
  CONSTRAINT chk_cdp_section_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='配置根节点及扩展字段';

CREATE TABLE IF NOT EXISTS cdp_role (
  role_id VARCHAR(120) NOT NULL PRIMARY KEY COMMENT '现有角色 ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '角色在原配置数组中的顺序',
  data_json JSON NOT NULL COMMENT '角色名称、权限及扩展字段',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  KEY ix_cdp_role_order (is_deleted, ordinal),
  CONSTRAINT chk_cdp_role_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='角色配置';

CREATE TABLE IF NOT EXISTS cdp_user (
  user_id VARCHAR(120) NOT NULL PRIMARY KEY COMMENT '现有用户 ID',
  ordinal INT UNSIGNED NOT NULL COMMENT '用户在原配置数组中的顺序',
  data_json JSON NOT NULL COMMENT '账号目录；敏感资料独立存放',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  KEY ix_cdp_user_order (is_deleted, ordinal),
  CONSTRAINT chk_cdp_user_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户账号目录';

CREATE TABLE IF NOT EXISTS cdp_region (
  region_code VARCHAR(120) NOT NULL PRIMARY KEY COMMENT '现有大区编码',
  ordinal INT UNSIGNED NOT NULL COMMENT '大区在原配置映射中的顺序',
  data_json JSON NOT NULL COMMENT '大区及机器聚合，含所属用户和可见范围，不新增共享登录凭据',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  KEY ix_cdp_region_order (is_deleted, ordinal),
  CONSTRAINT chk_cdp_region_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='大区和机器配置聚合';

CREATE TABLE IF NOT EXISTS cdp_user_profile (
  user_id VARCHAR(120) NOT NULL PRIMARY KEY COMMENT '逻辑关联 cdp_user',
  data_json JSON NOT NULL COMMENT '口令及 OCI 账号资料',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  CONSTRAINT chk_cdp_profile_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户私有资料';

CREATE TABLE IF NOT EXISTS cdp_user_preference (
  user_id VARCHAR(120) NOT NULL PRIMARY KEY COMMENT '逻辑关联 cdp_user',
  data_json JSON NOT NULL COMMENT '用户个人偏好，包括机器账号和大区密钥引用',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  CONSTRAINT chk_cdp_preference_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='用户个人偏好';

CREATE TABLE IF NOT EXISTS cdp_runtime_state (
  state_type VARCHAR(64) NOT NULL COMMENT '会话、上传、发布记录等类型',
  owner_user_id VARCHAR(120) NOT NULL DEFAULT '' COMMENT '空字符串代表共享或未分配',
  data_json JSON NOT NULL COMMENT '有序的状态记录集合',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'system' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  PRIMARY KEY (state_type, owner_user_id),
  KEY ix_cdp_state_owner (owner_user_id, is_deleted, state_type),
  CONSTRAINT chk_cdp_state_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='运行历史和状态聚合';

CREATE TABLE IF NOT EXISTS cdp_legacy_recovery (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY COMMENT '无法直接迁移的原始文件记录编号',
  source_path VARCHAR(512) NOT NULL COMMENT '相对应用根目录的原路径',
  reason VARCHAR(255) NOT NULL COMMENT '保留原因',
  raw_content LONGBLOB NOT NULL COMMENT '原始字节，可能包含敏感数据',
  is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '删除标识：0正常，1已删除',
  created_by VARCHAR(120) NOT NULL DEFAULT 'migration' COMMENT '创建人 ID 或系统身份',
  updated_by VARCHAR(120) NOT NULL DEFAULT 'migration' COMMENT '最后修改人 ID 或系统身份',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间，UTC',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '最后修改时间，UTC',
  deleted_by VARCHAR(120) DEFAULT NULL COMMENT '删除人 ID 或系统身份',
  deleted_at DATETIME(6) DEFAULT NULL COMMENT '删除时间，UTC',
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行版本号',
  CONSTRAINT chk_cdp_recovery_deleted CHECK (is_deleted IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='无法安全归属或解析的旧数据原文';

