"""Insert missing public notice and resource-image templates.

Templates are shared (scope_user_id = 0). Existing rows are left untouched.

    python database/seed_notice_templates.py cloud_deploy_dev cloud_deploy
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.operations import insert, record_rows
from database.relational_storage import Repository
from database.snowflake import runtime_generator
from mysql_storage import MySQLStorage


def _env_file() -> dict:
    path = ROOT / 'bin' / 'conf' / 'mysql.env'
    values = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip()
    return values


def seed_database(database: str) -> dict:
    env = _env_file()
    user = quote(env['CDP_MYSQL_USER'], safe='')
    password = quote(env.get('CDP_MYSQL_PASSWORD', ''), safe='')
    host = env['CDP_MYSQL_HOST']
    port = env.get('CDP_MYSQL_PORT') or '3306'
    store = MySQLStorage(f'mysql://{user}:{password}@{host}:{port}/{database}')
    added = 0
    connection = store._connect()
    try:
        with connection.cursor(store._dict_cursor) as cursor:
            repo = Repository(cursor, runtime_generator(), 'migration')
            repo.read_index()
            from app_scheduler import public_template_rows
            fresh = public_template_rows()
            cursor.execute(
                'SELECT external_code FROM NOTIFICATION_TEMPLATE WHERE scope_user_id=0 AND del_flag=0')
            present = {row['external_code'] for row in cursor.fetchall()}
            missing = [row for row in fresh if row['id'] not in present]
            cursor.execute(
                'SELECT id FROM STATE_COLLECTION WHERE state_key=%s AND scope_user_id=0',
                ('notify_templates',))
            if not cursor.fetchone():
                insert(repo, 'STATE_COLLECTION', {'state_key': 'notify_templates', 'scope_user_id': 0})
            if missing:
                cursor.execute(
                    'SELECT COALESCE(MAX(ordinal), -1) AS ordinal FROM NOTIFICATION_TEMPLATE WHERE scope_user_id=0')
                start = int(cursor.fetchone()['ordinal']) + 1
                for offset, (item, fields) in enumerate(record_rows(repo, 'notify_templates', 0, missing)):
                    fields['ordinal'] = start + offset
                    insert(repo, 'NOTIFICATION_TEMPLATE', fields)
                    added += 1
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return {'database': database, 'added': added}


def main(argv: list[str]) -> int:
    names = argv[1:] or ['cloud_deploy_dev', 'cloud_deploy']
    failed = 0
    for name in names:
        try:
            result = seed_database(name)
        except Exception as exc:
            failed += 1
            print(f'{name}: failed ({type(exc).__name__}: {exc})')
            continue
        print(f"{result['database']}: shared templates added {result['added']}")
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
