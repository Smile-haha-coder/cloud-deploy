"""Render SQL data scripts without interpolation of raw source strings."""
from datetime import date
from decimal import Decimal
from math import isfinite

SQL_HEADER = "SET NAMES utf8mb4;\nSET time_zone = '+00:00';\n"


def sql_text(value):
    data = str(value).encode('utf-8')
    return 'CONVERT(0x%s USING utf8mb4)' % data.hex() if data else "''"


def sql_literal(value):
    if value is None:
        return 'NULL'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)) and isfinite(value):
        return str(value)
    if isinstance(value, bytes):
        return '0x' + value.hex() if value else "''"
    if isinstance(value, (str, date)):
        return sql_text(str(value))
    raise TypeError(f'不支持的迁移字段类型 {type(value).__name__}')


def render_inserts(records):
    lines = ['-- 含账号凭据，请限制文件访问权限。', SQL_HEADER.rstrip(), 'START TRANSACTION;']
    for table, items in records.items():
        for row in items:
            names = ','.join(f'`{key}`' for key in row)
            values = ','.join(sql_literal(value) for value in row.values())
            lines.append(f'INSERT INTO `{table}` ({names}) VALUES ({values});')
    return '\n'.join([*lines, 'COMMIT;', ''])
