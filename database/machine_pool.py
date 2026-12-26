"""Durable machine pool snapshots and history."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import math

from database.model_v4 import decode, encode
from database.operations import METRICS, unpack_record, utc_now


SETTINGS_KEY = 'machine_pool_settings'
DEFAULT_REFRESH_INTERVAL = 15
DEFAULT_ARCHIVE_INTERVAL = 30
DEFAULT_ARCHIVE_BATCH = 1000
RETENTION_DEFAULTS = {'retention_enabled': True, 'raw_retention_days': 1,
                      'rollup_retention_days': 30, 'log_retention_days': 30}
COLLECTOR_LOCK_IDLE_SECONDS = 45
ARCHIVE_LOCK_IDLE_SECONDS = 120
RAW_SOURCE = 'pool_2s'
ROLLUP_SOURCE = 'pool_1m'
ROLLUP_PEAK_SOURCE = 'pool_1m_max'
ROLLUP_LOW_SOURCE = 'pool_1m_min'
LIVE_SESSION = (
    "b.org_id=1 AND b.del_flag=0 AND b.expires_at>UTC_TIMESTAMP(6) "
    "AND COALESCE(UPPER(b.session_state),'') IN ('ACTIVE','') "
    "AND COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(b.extra_json,'$.invalid_reason')),'null'),'')='' "
    "AND COALESCE(NULLIF(b.session_ocid,''),NULLIF(JSON_UNQUOTE(JSON_EXTRACT(b.extra_json,'$.bastion_session_id')),'null'),"
    "NULLIF(JSON_UNQUOTE(JSON_EXTRACT(b.extra_json,'$.id')),'null'),'')<>''"
)
MACHINE_COLUMNS = 'm.id,m.machine_role,m.ip_address,m.conn_type,r.region_code,r.region_name,r.region_type'
MACHINE_SCOPE = 'FROM MACHINE m JOIN REGION r ON r.id=m.region_id AND r.del_flag=0 '
MACHINE_FILTER = "WHERE m.org_id=1 AND m.del_flag=0 AND m.machine_role IS NOT NULL AND m.machine_role<>''"


def _settings(repo, lock=False):
    rows = repo.rows('cdp_public_state', {'state_key': SETTINGS_KEY}, lock=lock)
    row = rows[0] if rows else None
    saved = (decode(row['data_json']) or {}) if row and not row['del_flag'] else {}
    return row, {
        'mode': saved.get('mode', 'all'), 'machine_ids': saved.get('machine_ids', []),
        'revision': saved.get('revision', 0),
        'collection_interval_seconds': saved.get('collection_interval_seconds'),
        'refresh_interval_seconds': saved.get('refresh_interval_seconds', DEFAULT_REFRESH_INTERVAL),
        'archive_interval_seconds': saved.get('archive_interval_seconds', DEFAULT_ARCHIVE_INTERVAL),
        'archive_batch_size': saved.get('archive_batch_size', DEFAULT_ARCHIVE_BATCH),
        **{key: saved.get(key, default) for key, default in RETENTION_DEFAULTS.items()},
    }


def read_settings(store):
    with store._repository(index=False) as (repo, _):
        return _settings(repo)[1]


def write_settings(store, mode, machine_ids, revision, eligible, *, collection_interval=None, refresh_interval=None,
                   archive_interval=None, archive_batch=None, retention=None):
    if mode not in ('all', 'selected', 'off') or type(revision) is not int or revision < 0:
        raise ValueError('机器池采集配置无效')
    if not isinstance(machine_ids, list) or any(not isinstance(mid, str) or mid not in eligible for mid in machine_ids):
        raise ValueError('设备列表已变化，请刷新后重新选择')
    if collection_interval is not None and (type(collection_interval) is not int or not 30 <= collection_interval <= 86400):
        raise ValueError('后台采集间隔须为 30–86400 秒的整数')
    if refresh_interval is not None and (type(refresh_interval) is not int or not 5 <= refresh_interval <= 300):
        raise ValueError('页面刷新间隔须为 5–300 秒的整数')
    if archive_interval is not None and (type(archive_interval) is not int or not 5 <= archive_interval <= 600):
        raise ValueError('归档间隔须为 5–600 秒的整数')
    if archive_batch is not None and (type(archive_batch) is not int or not 50 <= archive_batch <= 2000):
        raise ValueError('归档批量须为 50–2000 条的整数')
    retention = {key: value for key, value in (retention or {}).items() if key in RETENTION_DEFAULTS}
    if 'retention_enabled' in retention and type(retention['retention_enabled']) is not bool:
        raise ValueError('自动清理开关无效')
    for key, label in (('raw_retention_days', '原始采样'), ('rollup_retention_days', '分钟汇总'),
                       ('log_retention_days', '采集日志')):
        if key in retention and (type(retention[key]) is not int or not 1 <= retention[key] <= 365):
            raise ValueError(f'{label}保留天数须为 1–365 的整数')
    with store._repository(write=True, index=False) as (repo, _):
        row, current = _settings(repo, lock=True)
        if revision != current['revision']:
            return None
        result = {**current, 'mode': mode, 'machine_ids': list(dict.fromkeys(machine_ids)) if mode == 'selected' else [],
                  'revision': revision + 1}
        if collection_interval is not None:
            result['collection_interval_seconds'] = collection_interval
        if refresh_interval is not None:
            result['refresh_interval_seconds'] = refresh_interval
        if archive_interval is not None:
            result['archive_interval_seconds'] = archive_interval
        if archive_batch is not None:
            result['archive_batch_size'] = archive_batch
        result.update(retention)
        fields = {'data_json': encode(result), 'del_flag': 0}
        if row:
            repo.update('cdp_public_state', row['id'], fields)
        else:
            repo.insert('cdp_public_state', {'state_key': SETTINGS_KEY, **fields})
        return result


def read_catalog(store):
    with store._repository(index=False) as (repo, _):
        rules = _settings(repo)[1]
        repo.cursor.execute(
            f'SELECT {MACHINE_COLUMNS},'
            'p.attempted_at,p.sampled_at,p.state_code,p.error_code,live.machine_id IS NOT NULL AS has_session '
            f'{MACHINE_SCOPE}'
            'LEFT JOIN MACHINE_POOL_SNAPSHOT p ON p.machine_id=m.id AND p.del_flag=0 '
            'LEFT JOIN (SELECT DISTINCT b.machine_id FROM BASTION_SESSION b '
            'JOIN USER_ACCOUNT u ON u.id=b.scope_user_id AND u.del_flag=0 AND COALESCE(u.enabled,1)=1 '
            'WHERE ' + LIVE_SESSION + ') live ON live.machine_id=m.id '
            f'{MACHINE_FILTER} ORDER BY r.ordinal,m.ordinal,m.id')
        return rules, repo.cursor.fetchall()


def read_inventory(store):
    with store._repository(index=False) as (repo, _):
        repo.cursor.execute(f'SELECT {MACHINE_COLUMNS},m.id AS machine_id,m.region_id,r.region_code AS target_region,'
                            'm.machine_role AS target_role,p.attempted_at AS last_attempt,p.sampled_at AS last_sample,'
                            f'p.state_code,p.error_code {MACHINE_SCOPE}'
                            f'LEFT JOIN MACHINE_POOL_SNAPSHOT p ON p.machine_id=m.id AND p.del_flag=0 {MACHINE_FILTER}')
        return repo.cursor.fetchall()


@contextmanager
def collector_lease(store, *, archive=False):
    namespace = 'cdp:machine-archive:' if archive else 'cdp:machine-pool:'
    key = namespace + hashlib.sha256(store.display_location().encode()).hexdigest()[:32]
    idle_seconds = ARCHIVE_LOCK_IDLE_SECONDS if archive else COLLECTOR_LOCK_IDLE_SECONDS
    connection = store._connect(io_timeout=5)
    try:
        with connection.cursor() as cur:
            # MySQL closes stranded TCP sessions and releases their locks.
            cur.execute('SET SESSION wait_timeout=%s', (idle_seconds,))
            cur.execute('SELECT GET_LOCK(%s,0)', (key,))
            acquired = cur.fetchone()[0]
            if acquired is None:
                raise RuntimeError('MySQL 未能检查机器池采集锁')
        yield connection if acquired == 1 else None
    finally:
        # PyMySQL may already have closed the connection on a socket error.
        if connection.open:
            connection.close()


def active_sessions(store):
    with store._repository(index=False) as (repo, _):
        repo.cursor.execute(
            'SELECT b.*,m.region_id AS target_region_id,m.machine_role AS target_role,r.region_code AS target_region,'
            'u.user_code AS cache_owner,p.attempted_at AS last_attempt,p.sampled_at AS last_sample,p.state_code,p.error_code '
            'FROM BASTION_SESSION b JOIN MACHINE m ON m.id=b.machine_id AND m.del_flag=0 '
            'JOIN REGION r ON r.id=m.region_id AND r.del_flag=0 '
            'JOIN USER_ACCOUNT u ON u.id=b.scope_user_id AND u.del_flag=0 AND COALESCE(u.enabled,1)=1 '
            'LEFT JOIN MACHINE_POOL_SNAPSHOT p ON p.machine_id=m.id AND p.del_flag=0 '
            'WHERE ' + LIVE_SESSION + ' '
            'ORDER BY p.attempted_at,b.machine_id,b.expires_at DESC,b.id DESC')
        return [(row, unpack_record('sessions', row)) for row in repo.cursor.fetchall()]


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).replace(tzinfo=None)


def archive_records(row, snapshot, samples, *, log=False):
    mid = str(row['machine_id'])
    rid = str(row.get('target_region_id') or row['region_id'])
    records = [{'kind': 'snapshot', 'machine_id': mid, 'snapshot': snapshot, 'log': log}]
    records.extend({'kind': 'sample', 'machine_id': mid, 'region_id': rid, 'time': stamp, 'metrics': metrics}
                   for stamp, metrics in samples)
    return records


def write_archive(store, records, pending_rollups=(), *, include_open=False):
    snapshots, samples, logs = {}, [], []
    rollups = set(pending_rollups)
    for record in records:
        mid = record['machine_id']
        if record['kind'] == 'snapshot':
            snapshot = record['snapshot']
            old = snapshots.get(mid, snapshot)
            latest_state = snapshot if snapshot['attempted_at'] >= old['attempted_at'] else old
            latest_stats = snapshot if (snapshot['sampled_at'] or 0) >= (old['sampled_at'] or 0) else old
            snapshots[mid] = {**latest_state, 'sampled_at': latest_stats['sampled_at'], 'stats': latest_stats['stats']}
            if record.get('log'):
                logs.append((mid, timestamp(snapshot['attempted_at']), snapshot['state'], snapshot['error']))
        elif record['kind'] == 'sample':
            rid, stamp, metrics = record['region_id'], record['time'], record['metrics']
            values = [metrics.get(key) for key in METRICS]
            samples.append((mid, rid, timestamp(stamp), [value if isinstance(value, (float, int))
                            and math.isfinite(value) else None for value in values]))
            rollups.add((mid, rid, stamp // 60 * 60))
        else:
            raise ValueError('未知机器池归档记录')
    minute = int(utc_now().replace(tzinfo=timezone.utc).timestamp()) // 60 * 60
    deferred = {key for key in rollups if key[2] >= minute} if not include_open else set()
    with store._repository(index=False) as (repo, _):
        _write_snapshots(repo, snapshots)
        if logs:
            repo.cursor.executemany(
                'INSERT INTO MACHINE_POOL_LOG (id,org_id,machine_id,attempted_at,state_code,error_code,creator,modifier,created,modified) '
                'VALUES (%s,1,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(),UTC_TIMESTAMP()) ON DUPLICATE KEY UPDATE id=id',
                [(repo.generator.next(), *log, repo.actor, repo.actor) for log in logs])
        _write_samples(repo, samples, rollups - deferred)
    return deferred


def _write_snapshots(repo, snapshots):
    if not snapshots:
        return
    repo.cursor.executemany(
        'INSERT INTO MACHINE_POOL_SNAPSHOT '
        '(id,org_id,machine_id,attempted_at,sampled_at,state_code,stats_json,error_code,creator,modifier,created,modified) '
        'VALUES (%s,1,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(),UTC_TIMESTAMP()) '
        'ON DUPLICATE KEY UPDATE '
        'stats_json=IF(sampled_at IS NULL OR VALUES(sampled_at)>=sampled_at,COALESCE(VALUES(stats_json),stats_json),stats_json),'
        'sampled_at=COALESCE(GREATEST(sampled_at,VALUES(sampled_at)),sampled_at,VALUES(sampled_at)),'
        'state_code=IF(VALUES(attempted_at)>=attempted_at,VALUES(state_code),state_code),'
        'error_code=IF(VALUES(attempted_at)>=attempted_at,VALUES(error_code),error_code),'
        'attempted_at=GREATEST(attempted_at,VALUES(attempted_at)),'
        'del_flag=0,modifier=VALUES(modifier),modified=UTC_TIMESTAMP()',
        [(repo.generator.next(), mid, timestamp(value['attempted_at']),
          timestamp(value['sampled_at']) if value.get('sampled_at') is not None else None,
          value['state'], encode(value['stats']) if value.get('stats') else None,
          value['error'], repo.actor, repo.actor) for mid, value in sorted(snapshots.items())])


def _write_samples(repo, samples, rollups):
    cur = repo.cursor
    cols = ','.join(METRICS.values())
    if samples:
        marks = ','.join(['%s'] * len(METRICS))
        cur.executemany(
            f'INSERT INTO MACHINE_SAMPLE (id,org_id,machine_id,region_id,sampled_at,source_code,{cols},'
            f'creator,modifier,created,modified) VALUES (%s,1,%s,%s,%s,%s,{marks},%s,%s,UTC_TIMESTAMP(),UTC_TIMESTAMP()) '
            'ON DUPLICATE KEY UPDATE id=id',
            [(repo.generator.next(), mid, rid, ts, RAW_SOURCE, *values, repo.actor, repo.actor)
             for mid, rid, ts, values in sorted(samples, key=lambda row: (row[0], row[2]))])
    fields = tuple(METRICS.values())
    statistics = ','.join(f'{fn}({field}) AS {label}_{field}' for field in fields
                          for fn, label in (('AVG', 'mean'), ('MAX', 'peak'), ('MIN', 'low')))
    values = ','.join(f'CASE k.kind WHEN 0 THEN s.mean_{field} WHEN 1 THEN s.peak_{field} ELSE s.low_{field} END'
                      for field in fields)
    update = ','.join(
        f'{field}=CASE VALUES(source_code) '
        f"WHEN '{ROLLUP_PEAK_SOURCE}' THEN COALESCE(GREATEST({field},VALUES({field})),{field},VALUES({field})) "
        f"WHEN '{ROLLUP_LOW_SOURCE}' THEN COALESCE(LEAST({field},VALUES({field})),{field},VALUES({field})) "
        f'ELSE VALUES({field}) END' for field in fields)
    for mid, rid, stamp in sorted(rollups):
        start = timestamp(stamp)
        cur.execute(f'INSERT INTO MACHINE_SAMPLE (id,org_id,machine_id,region_id,sampled_at,source_code,{cols},'
                    f'creator,modifier,created,modified) '
                    f'SELECT k.sample_id,1,%s,%s,%s,k.source,{values},%s,%s,UTC_TIMESTAMP(),UTC_TIMESTAMP() '
                    f'FROM (SELECT COUNT(*) AS samples,{statistics} FROM MACHINE_SAMPLE '
                    'WHERE machine_id=%s AND source_code=%s AND sampled_at>=%s AND sampled_at<%s AND del_flag=0) s '
                    'CROSS JOIN (SELECT %s AS sample_id,%s AS source,0 AS kind '
                    'UNION ALL SELECT %s,%s,1 UNION ALL SELECT %s,%s,2) k WHERE s.samples>0 '
                    f'ON DUPLICATE KEY UPDATE {update},modifier=VALUES(modifier),modified=UTC_TIMESTAMP()',
                    (mid, rid, start, repo.actor, repo.actor, mid, RAW_SOURCE, start, start + timedelta(minutes=1),
                     repo.generator.next(), ROLLUP_SOURCE, repo.generator.next(), ROLLUP_PEAK_SOURCE,
                     repo.generator.next(), ROLLUP_LOW_SOURCE))


def write_snapshot(store, row, latest, samples, error=None):
    stamp, stats = latest if latest else (None, None)
    state = 'ok' if stats else 'waiting' if error == 'sampler_starting' else 'error'
    snapshot = {'attempted_at': utc_now().replace(tzinfo=timezone.utc).timestamp(), 'sampled_at': stamp,
                'state': state, 'stats': stats, 'error': error}
    write_archive(store, archive_records(row, snapshot, samples), include_open=True)
    return snapshot if stats else None


def write_details(store, machine_id, details):
    now = int(utc_now().replace(tzinfo=timezone.utc).timestamp())
    updates = {}
    resources = {key: details[key] for key in ('docker', 'procs', 'cpu_top', 'disk') if key in details}
    if 'containers' in details or resources:
        updates['docker_json'] = encode({'collected_at': now, 'items': details.get('containers'), 'resources': resources})
    if 'swarm' in details:
        updates['swarm_json'] = encode({**details['swarm'], 'collected_at': now})
    if updates:
        with store._repository(index=False) as (repo, _):
            repo.cursor.execute(f'UPDATE MACHINE_POOL_SNAPSHOT SET {",".join(key+"=%s" for key in updates)} '
                                'WHERE machine_id=%s AND del_flag=0', (*updates.values(), machine_id))


def expire_history(store):
    now = utc_now()
    backlog = False
    # Keep cleanup transactions small so retention cannot hold locks across
    # all history sources while the live sampler is writing new samples.
    for key, source, limit in (('raw_retention_days', RAW_SOURCE, 1000),
                               *(('rollup_retention_days', source, 1000)
                                 for source in (ROLLUP_SOURCE, ROLLUP_PEAK_SOURCE, ROLLUP_LOW_SOURCE)),
                               ('log_retention_days', None, 5000)):
        with store._repository(write=True, index=False) as (repo, _):
            _, settings = _settings(repo, lock=True)
            if not settings['retention_enabled']:
                return False
            cutoff = now - timedelta(days=settings[key])
            if source is None:
                deleted = repo.cursor.execute('DELETE FROM MACHINE_POOL_LOG WHERE attempted_at<%s '
                                              'ORDER BY attempted_at LIMIT %s', (cutoff, limit))
            else:
                deleted = repo.cursor.execute('DELETE FROM MACHINE_SAMPLE WHERE source_code=%s AND sampled_at<%s '
                                              'ORDER BY sampled_at LIMIT %s', (source, cutoff, limit))
            backlog = backlog or deleted >= limit
    return backlog


def read_logs(store, machine_id, limit=100):
    with store._repository(index=False) as (repo, _):
        repo.cursor.execute('SELECT attempted_at,state_code,error_code FROM MACHINE_POOL_LOG '
                            'WHERE machine_id=%s AND org_id=1 AND del_flag=0 ORDER BY attempted_at DESC LIMIT %s',
                            (machine_id, limit))
        return [{'attempted_at': row['attempted_at'].replace(tzinfo=timezone.utc).timestamp(),
                 'state': row['state_code'], 'error': row['error_code']} for row in repo.cursor.fetchall()]


def read_alert_analysis_history(store, nodes, end, minutes, *, include_logs=False, metrics=('cpu', 'memory', 'disk')):
    pairs = []
    for node in nodes:
        identifier = str(node.get('id') or '')
        if identifier.isascii() and identifier.isdigit() and len(identifier) <= 19 and 0 < int(identifier) < 1 << 63:
            pairs.append((int(identifier), node['region'], node['role']))
    pairs = list(dict.fromkeys(pairs))[:30]
    if not pairs:
        return {}, {}
    marks = ','.join('(%s,%s,%s)' for _ in pairs)
    identities = tuple(value for pair in pairs for value in pair)
    begin = end - timedelta(minutes=minutes)
    final_minute = end.replace(second=0, microsecond=0)
    join = (' JOIN MACHINE m ON m.id=t.machine_id AND m.del_flag=0 '
            'JOIN REGION r ON r.id=m.region_id AND r.del_flag=0 '
            f'WHERE (m.id,r.region_code,m.machine_role) IN ({marks}) AND t.org_id=1 AND t.del_flag=0 ')
    bucket = "TIMESTAMPDIFF(SECOND,'1970-01-01',t.sampled_at) DIV 60 * 60"
    columns = []
    fields = {**METRICS, 'memory': METRICS['mem']}
    for key in ('cpu', 'memory', 'disk', 'swap', 'load1'):
        if key not in metrics:
            continue
        field = fields[key]
        columns.append(
            f"COALESCE(AVG(CASE WHEN t.source_code='{RAW_SOURCE}' THEN t.{field} END),"
            f"MAX(CASE WHEN t.source_code='{ROLLUP_SOURCE}' THEN t.{field} END),"
            f"AVG(CASE WHEN t.source_code NOT IN ('{RAW_SOURCE}','{ROLLUP_SOURCE}',"
            f"'{ROLLUP_PEAK_SOURCE}') THEN t.{field} END)) AS {key}"
        )
        columns.append(
            f"MAX(CASE WHEN t.source_code IN ('{RAW_SOURCE}','{ROLLUP_PEAK_SOURCE}') "
            f"THEN t.{field} END) AS {key}_peak"
        )
    series, logs = {}, {}
    with store._repository(index=False) as (repo, _):
        if columns:
            repo.cursor.execute(
                f'SELECT t.machine_id,{bucket} AS bucket_at,{",".join(columns)} FROM MACHINE_SAMPLE t{join}'
                'AND t.sampled_at BETWEEN %s AND %s AND t.source_code<>%s '
                'AND (t.source_code NOT IN (%s,%s) OR t.sampled_at<%s) '
                'GROUP BY t.machine_id,bucket_at ORDER BY t.machine_id,bucket_at',
                (*identities, begin, end, ROLLUP_LOW_SOURCE, ROLLUP_SOURCE, ROLLUP_PEAK_SOURCE, final_minute))
            for row in repo.cursor.fetchall():
                stamp = int(row['bucket_at'])
                series.setdefault(str(row['machine_id']), []).append({
                    'at': stamp, **{name: float(value) for name, value in row.items()
                                    if name not in ('machine_id', 'bucket_at') and value is not None}
                })
        if include_logs:
            repo.cursor.execute(
                'SELECT t.machine_id,t.state_code,t.error_code,MAX(t.attempted_at) AS last_at,COUNT(*) AS count '
                f'FROM MACHINE_POOL_LOG t{join}AND t.attempted_at BETWEEN %s AND %s '
                'GROUP BY t.machine_id,t.state_code,t.error_code ORDER BY last_at DESC',
                (*identities, begin, end))
            for row in repo.cursor.fetchall():
                logs.setdefault(str(row['machine_id']), []).append({
                    'at': row['last_at'].replace(tzinfo=timezone.utc).timestamp(),
                    'state': row['state_code'], 'error': row['error_code'], 'count': row['count']
                })
    return series, logs


def read_snapshots(store, keys):
    pairs = sorted(set(keys))
    if not pairs:
        return {}
    with store._repository(index=False) as (repo, _):
        marks = ','.join('(%s,%s)' for _ in pairs)
        repo.cursor.execute(
            'SELECT r.region_code,m.machine_role,m.id AS machine_id,p.attempted_at,p.sampled_at,p.state_code,'
            'p.stats_json,p.docker_json,p.swarm_json,p.error_code '
            'FROM MACHINE_POOL_SNAPSHOT p JOIN MACHINE m ON m.id=p.machine_id AND m.del_flag=0 '
            'JOIN REGION r ON r.id=m.region_id AND r.del_flag=0 '
            f'WHERE p.org_id=1 AND p.del_flag=0 AND (r.region_code,m.machine_role) IN ({marks})',
            tuple(value for key in pairs for value in key))
        result = {}
        for row in repo.cursor.fetchall():
            docker = decode(row['docker_json']) if row['docker_json'] is not None else None
            result[(row['region_code'], row['machine_role'])] = {
                'machine_id': str(row['machine_id']),
                'attempted_at': row['attempted_at'].replace(tzinfo=timezone.utc).timestamp(),
                'sampled_at': row['sampled_at'].replace(tzinfo=timezone.utc).timestamp() if row['sampled_at'] else None,
                'state': row['state_code'], 'stats': decode(row['stats_json']) if row['stats_json'] is not None else None,
                'containers': docker.get('items') if isinstance(docker, dict) else docker,
                'containers_at': docker.get('collected_at') if isinstance(docker, dict) else None,
                'resources': docker.get('resources') if isinstance(docker, dict) else None,
                'resources_at': docker.get('collected_at') if isinstance(docker, dict) else None,
                'swarm': decode(row['swarm_json']) if row['swarm_json'] is not None else None,
                'error': row['error_code'],
            }
        return result
