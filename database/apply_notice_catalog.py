"""Move notice templates into the public library.

Templates are not stored per account. Account-owned copies are folded into the
shared catalog when their id is missing there, then removed. User preferences
keep accounts, not template bodies.

    python database/apply_notice_catalog.py cloud_deploy_dev cloud_deploy
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.operations import release_user_templates
from database.relational_storage import Repository
from database.snowflake import runtime_generator
from mysql_storage import MySQLStorage


def _env_file() -> dict:
    values = {}
    for line in (ROOT / 'bin' / 'conf' / 'mysql.env').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip()
    return values


def _storage(database: str) -> MySQLStorage:
    env = _env_file()
    user = quote(env['CDP_MYSQL_USER'], safe='')
    password = quote(env.get('CDP_MYSQL_PASSWORD', ''), safe='')
    host = env['CDP_MYSQL_HOST']
    port = env.get('CDP_MYSQL_PORT') or '3306'
    return MySQLStorage(f'mysql://{user}:{password}@{host}:{port}/{database}')


def apply_database(database: str) -> dict:
    store = _storage(database)
    connection = store._connect()
    try:
        with connection.cursor(store._dict_cursor) as cursor:
            repo = Repository(cursor, runtime_generator(), 'notice-catalog')
            repo.read_index()
            result = release_user_templates(repo)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return {'database': database, **result}


def main(argv: list[str]) -> int:
    names = argv[1:] or ['cloud_deploy_dev', 'cloud_deploy']
    failed = 0
    for name in names:
        try:
            result = apply_database(name)
        except Exception as exc:
            failed += 1
            print(f'{name}: failed ({type(exc).__name__}: {exc})')
            continue
        print(f"{result['database']}: folded {result['folded']}, removed {result['removed']}, preferences {result['preferences']}")
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
