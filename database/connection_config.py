"""Read the local Web MySQL connection file without logging credentials."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

KEYS = {'CDP_STORAGE', 'CDP_MYSQL_DSN', 'CDP_MYSQL_HOST', 'CDP_MYSQL_PORT',
        'CDP_DISABLE_BACKGROUND', 'CDP_BACKGROUND_JOBS',
        'CDP_MYSQL_DATABASE', 'CDP_MYSQL_USER', 'CDP_MYSQL_PASSWORD', 'CDP_MYSQL_SSL_CA', 'CDP_MYSQL_SLOW_MS',
        'CDP_MYSQL_POOL_MAX_ACTIVE', 'CDP_MYSQL_POOL_MAX_IDLE', 'CDP_MYSQL_POOL_WAIT_SECONDS',
        'CDP_MACHINE_POOL_INTERVAL_SECONDS',
        'CDP_MIGRATION_CONF_DIR', 'CDP_MIGRATION_KEY_DIR', 'CDP_MIGRATION_SKIP_CACHE', 'CDP_SNOWFLAKE_WORKER'}


def configure_mysql_environment(base_dir):
    path = Path(os.environ.get('CDP_MYSQL_ENV_FILE') or Path(base_dir) / 'bin' / 'conf' / 'mysql.env')
    if path.is_file():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            key, separator, value = line.partition('=')
            if separator and key in KEYS and key not in os.environ:
                os.environ[key] = value
    if os.environ.get('CDP_MYSQL_DSN'):
        return
    if os.environ.get('CDP_STORAGE', '').strip().lower() == 'local':
        return
    host = os.environ.get('CDP_MYSQL_HOST', '').strip()
    database = os.environ.get('CDP_MYSQL_DATABASE', '').strip()
    user = os.environ.get('CDP_MYSQL_USER', '').strip()
    if not any((host, database, user)):
        if path.is_file():
            raise ValueError('请在 bin/conf/mysql.env 填写数据库主机、库名和用户名')
        return
    if not all((host, database, user)) or any(char in host for char in '/@?# '):
        raise ValueError('mysql.env 必须填写有效的 CDP_MYSQL_HOST、CDP_MYSQL_DATABASE 和 CDP_MYSQL_USER')
    port = os.environ.get('CDP_MYSQL_PORT', '3306').strip()
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError('mysql.env 的 CDP_MYSQL_PORT 必须为 1 到 65535')
    if ':' in host and not host.startswith('['):
        host = '[' + host + ']'
    password = os.environ.get('CDP_MYSQL_PASSWORD', '')
    dsn = f'mysql://{quote(user, safe="")}:{quote(password, safe="")}@{host}:{port}/{quote(database, safe="")}'
    ca = os.environ.get('CDP_MYSQL_SSL_CA', '').strip()
    if ca:
        dsn += '?ssl_ca=' + quote(ca, safe='')
    os.environ['CDP_MYSQL_DSN'] = dsn
