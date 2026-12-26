"""MySQL / MariaDB cron deployment and daily health checks."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
from shlex import quote
import threading
import time
import uuid

from backend.diagnostics import LOG


PREF = 'database_cron_jobs'
DAILY_CHECK_HOUR = 8
ROOT = '/var/lib/clouddeploy/database-cron'
BACKUP_ROOT = '/var/lib/clouddeploy/database-backups'
JOB_ID = re.compile(r'[a-f0-9]{32}')
RUNNER = re.compile(r'[a-zA-Z_][a-zA-Z0-9_.-]{0,63}')
PROBE = re.compile(r'^__CDP_DB_STATE__ ([a-z_]+)(?: (\d+) (\d+) (\d+) (\d+) (\d+))?\s*$', re.M)
BACKUP_SOURCE = r'local|docker:[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}'
SOURCE_LINE = re.compile(rf'^__CDP_DB_(SOURCE|CANDIDATE)__ ({BACKUP_SOURCE})$', re.M)
TERMINAL_CONTROL = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
STATUS_DETAIL = re.compile(r'^__CDP_DB_DETAIL__ ([a-z_]+)$', re.M)
CRON_DIFF_DETAILS = {
    'mode': '远端 cron 文件的所有者或权限与预期不同',
    'entries': '远端 cron 的时间、执行账号或脚本路径与已保存配置不同',
}
STATUSES = {
    'waiting': '等待首次执行', 'healthy': '已就绪', 'running': '执行中',
    'disabled': '已停用', 'missing': '定时任务已丢失', 'changed': '远端 cron 内容与配置不一致',
    'daemon': 'cron 服务未运行', 'files': '脚本或数据库连接配置不可用',
    'backup_dir': '备份目录不可写',
    'source_unavailable': '备份数据库无法访问',
    'failed': '最近一次执行失败', 'overdue': '超过计划时间仍未完成',
    'unknown': '无法确认远端状态', 'draft': '待下发', 'unconfirmed': '下发待确认',
}
HEALTHY = {'waiting', 'healthy', 'running'}


def _absolute_path(value):
    return re.fullmatch(r'/[A-Za-z0-9_./-]{1,250}', value) and all(
        part not in ('', '.', '..') for part in value.split('/')[1:])


def backup_directory(job):
    return job.get('backup_dir') or f'{BACKUP_ROOT}/{job["id"]}'


def published_backup_directory(job):
    if job.get('deployed_backup_dir'):
        return job['deployed_backup_dir']
    if job.get('kind') == 'backup' and job.get('target') and (
            job.get('enabled') or (job.get('state') or {}).get('status') == 'disabled'):
        return backup_directory(job)
    return ''


def normalize(values):
    name = str(values.get('name') or '').strip()
    clocks = values.get('clocks') or [str(values.get('clock') or '')]
    database = str(values.get('database') or '').strip()
    defaults = str(values.get('defaults') or '').strip()
    sql = str(values.get('sql') or '').replace('\r\n', '\n').replace('\r', '\n')
    if not name or len(name) > 80 or any(ord(ch) < 32 for ch in name):
        raise ValueError('请填写任务名称（最多 80 字）')
    if not isinstance(clocks, list) or len(clocks) > 24 or not all(isinstance(clock, str) and
            re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', clock, re.ASCII) for clock in clocks):
        raise ValueError('请选择 1 至 24 个每天执行的时间')
    clocks = sorted(set(clocks))
    if not database or len(database) > 64 or any(ord(ch) < 32 for ch in database):
        raise ValueError('请填写数据库名（最多 64 字）')
    kind = values.get('kind') or 'sql'
    exclude_tables, backup_dir = [], ''
    retain_count, source_hint = 7, ''
    if kind == 'backup':
        if defaults and not _absolute_path(defaults):
            raise ValueError('已有连接配置不是有效的服务器绝对路径')
        try:
            retain_count = int(values.get('retain_count', 7))
        except (TypeError, ValueError):
            retain_count = 0
        if not 1 <= retain_count <= 365:
            raise ValueError('备份保留份数支持 1 至 365')
        source_hint = str(values.get('source_hint') or '').strip()
        if source_hint:
            if source_hint.lower() == 'local' or source_hint == '本机':
                source_hint = 'local'
            else:
                container = re.sub(r'^docker\s*[:：]\s*', '', source_hint, flags=re.I)
                source_hint = f'docker:{container}'
            if not re.fullmatch(BACKUP_SOURCE, source_hint):
                raise ValueError('请填写 Docker 容器名或 local，也可留空自动识别')
        if database.startswith('-') or '.' in database:
            raise ValueError('请填写单个数据库名称')
        backup_dir = str(values.get('backup_dir') or '').strip().rstrip('/')
        if str(values.get('backup_dir') or '').strip() and not _absolute_path(backup_dir):
            raise ValueError('备份目录请填写服务器上的绝对路径')
        if backup_dir == ROOT or backup_dir.startswith(ROOT + '/'):
            raise ValueError('备份目录不能位于任务脚本目录下')
        entries = values.get('exclude_tables') or []
        if isinstance(entries, str):
            entries = entries.splitlines()
        if not isinstance(entries, list) or len(entries) > 256:
            raise ValueError('最多可以排除 256 张表，每行一个表名')
        for entry in entries:
            table = str(entry).strip()
            if not table:
                continue
            if table.startswith(database + '.'):
                table = table[len(database) + 1:]
            if len(table) > 64 or not table or re.search(r'[.*?\x00-\x1f\x7f]', table):
                raise ValueError('每行填写一个准确表名，也可填写当前库名.表名')
            if table not in exclude_tables:
                exclude_tables.append(table)
        sql = ''
    elif kind == 'sql':
        if not _absolute_path(defaults):
            raise ValueError('连接配置请填写服务器上的绝对文件路径，如 /home/ubuntu/.my.cnf')
        if not sql.strip() or '\x00' in sql or len(sql.encode('utf-8')) > 128_000:
            raise ValueError('请填写有效的 SQL，大小上限为 128 KB')
    else:
        raise ValueError('任务类型无效')
    try:
        max_minutes = int(values.get('max_minutes'))
    except (TypeError, ValueError):
        max_minutes = 0
    if not 1 <= max_minutes <= 240:
        raise ValueError('最长执行时间需在 1 至 240 分钟之间')
    return dict(name=name, clock=clocks[0], clocks=clocks, database=database, defaults=defaults, sql=sql,
                kind=kind, backup_dir=backup_dir, exclude_tables=exclude_tables, max_minutes=max_minutes,
                retain_count=retain_count, source_hint=source_hint)


def _write_file(target, contents):
    marker = f'CDP_DB_{uuid.uuid4().hex}'
    return f'cat > {target} <<\'{marker}\'\n{contents}\n{marker}\n'


def _backup_program(job):
    database = job['database']
    exclusions = ' '.join(quote(f'--ignore-table={database}.{table}') for table in job['exclude_tables'])
    name = re.sub(r'[^a-zA-Z0-9_-]+', '_', database).strip('_') or 'mysql'
    archive_name = re.sub(r'[^\w.-]', '_', database).strip('._') or 'mysql'
    settings = (
        f'#!/bin/bash\nexport LC_ALL=C\ndatabase={quote(database)}\nout={quote(backup_directory(job))}\n'
        f'legacy_defaults={quote(job["defaults"])}\nsource_hint={quote(job["source_hint"])}\n'
        f'archive_name={quote(archive_name)}\n'
        f'prefix={name}-{job["id"]}\nretain={int(job["retain_count"])}\nexclusions=({exclusions})\n'
    )
    return settings + Path(__file__).with_name('database_backup.sh').read_text(encoding='utf-8')


BACKUP_PREFLIGHT = r'''
detect_rc=0
source=$(timeout 24s runuser -u "$LOGIN" -- bash "$stage/$INPUT" detect) || detect_rc=$?
case "$detect_rc" in
  0) ;;
  2|3) exit "$detect_rc" ;;
  124) echo '__CDP_DB_ERROR__ 数据库来源识别超时'; exit 1 ;;
  *) echo '__CDP_DB_ERROR__ 无法执行数据库来源识别，请查看 SSH 日志'; exit 1 ;;
esac
printf '%s\n' "$source" > "$stage/source"
chmod 0644 "$stage/source"
preflight_rc=0
timeout -k 3s 35s runuser -u "$LOGIN" -- bash "$stage/$INPUT" preflight "$stage" \
  2>"$stage/preflight.err" || preflight_rc=$?
if [ "$preflight_rc" -ne 0 ]; then
  if [ "$preflight_rc" -eq 124 ] || [ "$preflight_rc" -eq 137 ]; then
    echo '__CDP_DB_ERROR__ 已识别数据库，但备份权限预检超时'
  elif grep -qiE 'access denied|command denied|privilege' "$stage/preflight.err"; then
    echo '__CDP_DB_ERROR__ 已连接数据库，但识别到的账号缺少备份权限，请检查备份账号授权'
  else
    echo '__CDP_DB_ERROR__ 已识别数据库，但试导出未通过，请检查数据库账号和导出客户端'
  fi
  exit 1
fi
rm -f -- "$stage/preflight.err"
'''

SQL_CLIENT_CHECK = r'''
client=$(command -v mysql || command -v mariadb) ||
  { echo '__CDP_DB_ERROR__ 未安装 mysql 或 mariadb 客户端'; exit 1; }
runuser -u "$LOGIN" -- test -f "$DEFAULTS" &&
runuser -u "$LOGIN" -- test -r "$DEFAULTS" ||
  { echo '__CDP_DB_ERROR__ SSH 用户无法读取数据库连接配置文件'; exit 1; }
'''


def _test_connection_script(job, runner):
    preamble = (
        'set -e\nexport LC_ALL=C\nexport PATH=/usr/sbin:/usr/bin:/sbin:/bin\numask 077\n'
        f'LOGIN={quote(runner)}\nDEFAULTS={quote(job["defaults"])}\nDATABASE={quote(job["database"])}\n'
    )
    if job['kind'] == 'backup':
        return preamble + r'''
stage=$(mktemp -d /tmp/.cdp-db-test.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
INPUT=backup.sh
''' + _write_file('"$stage/$INPUT"', _backup_program(job)) + r'''
chmod 0755 "$stage"
chmod 0444 "$stage/$INPUT"
''' + BACKUP_PREFLIGHT + r'''
echo '__CDP_DB_OK__'
printf '__CDP_DB_SOURCE__ %s\n' "$source"
'''
    return preamble + SQL_CLIENT_CHECK + r'''
if ! timeout 10s runuser -u "$LOGIN" -- "$client" "--defaults-file=$DEFAULTS" \
    --connect-timeout=5 "--database=$DATABASE" --batch --execute='SELECT 1' >/dev/null 2>&1; then
  echo '__CDP_DB_ERROR__ MySQL 连接失败，请检查连接配置、账号及数据库名'
  exit 1
fi
echo '__CDP_DB_OK__'
'''


def remote_script(job, runner, action):
    """Build the exact script to upload. Creating a cron entry never runs SQL."""
    job_id = job['id']
    if not JOB_ID.fullmatch(job_id) or not RUNNER.fullmatch(runner):
        raise ValueError('任务编号或远端 SSH 用户无效')
    if action == 'test_connection':
        return _test_connection_script(job, runner)
    if action == 'apply':
        job = {**job, **normalize(job)}
    is_backup = job.get('kind') == 'backup'
    automatic = is_backup and 'retain_count' in job
    clocks = job.get('clocks') or [job['clock']]
    revision_fields = ('sql', 'clock', 'database', 'defaults', 'max_minutes')
    if is_backup:
        revision_fields += ('kind', 'backup_dir', 'exclude_tables')
    if automatic:
        revision_fields += ('retain_count', 'source_hint')
    if len(clocks) > 1:
        revision_fields += ('clocks',)
    revision = hashlib.sha256(json.dumps([job[key] for key in revision_fields] + [runner],
                                         ensure_ascii=False).encode()).hexdigest()[:24]
    directory = f'{ROOT}/{job_id}'
    cron = f'/etc/cron.d/cdp-db-{job_id}'
    cron_lines = '\n'.join(f'{int(clock[3:])} {int(clock[:2])} * * * {runner} {directory}/{revision}/run.sh'
                           for clock in clocks)
    header = (
        'set -e\nexport LC_ALL=C\nexport PATH=/usr/sbin:/usr/bin:/sbin:/bin\nunset TZ\numask 077\n'
        f'BASE={directory}\nREV={revision}\nREL="$BASE/$REV"\nCRON={cron}\n'
        f'LOGIN={quote(runner)}\nCLOCKS={quote(" ".join(clocks))}\n'
        f'DEFAULTS={quote(job["defaults"])}\nCRON_ENTRIES={quote(cron_lines)}\n'
        f'AUTO={int(automatic)}\n'
        f'BACKUP={quote(backup_directory(job) if is_backup else "")}\n'
        f'INPUT={"backup.sh" if is_backup else "job.sql"}\n'
        f'LIMIT={int(job["max_minutes"]) * 60}\n'
    )
    cron_matches = r'''
expected_cron() { printf 'SHELL=/bin/sh\nPATH=/usr/sbin:/usr/bin:/sbin:/bin\n%s\n' "$CRON_ENTRIES"; }
cron_matches() { [ -f "$CRON" ] && [ "$(cat "$CRON")" = "$(expected_cron)" ]; }
cron_mode_matches() { [ "$(stat -c '%u:%a' "$CRON" 2>/dev/null)" = '0:644' ]; }
'''
    lock = r'''
exec 9<"$BASE"
flock -n 9 || { echo '__CDP_DB_ERROR__ 任务正在执行，请稍后重试'; exit 1; }
'''
    if action in ('pause', 'delete'):
        body = f'''if [ -d "$BASE" ]; then
{lock}
fi
rm -f -- "$CRON"
'''
        if action == 'delete':
            body += 'rm -rf -- "$BASE"\n'
        else:
            body += '[ ! -d "$REL" ] || rm -f -- "$REL/activated"\n'
        return header + body + "echo '__CDP_DB_OK__'\n"
    if action == 'check':
        return header + cron_matches + r'''
state() { printf '__CDP_DB_STATE__ %s\n' "$1"; exit 0; }
[ -f "$CRON" ] || state missing
cron_mode_matches || { echo '__CDP_DB_DETAIL__ mode'; state changed; }
cron_matches || { echo '__CDP_DB_DETAIL__ entries'; state changed; }
[ -x "$REL/run.sh" ] && [ -r "$REL/$INPUT" ] && [ -r "$REL/activated" ] || state files
if [ "$AUTO" = 1 ]; then
  [ -s "$REL/source" ] || state files
  timeout 16s runuser -u "$LOGIN" -- bash "$REL/$INPUT" verify "$REL" >/dev/null 2>&1 || state source_unavailable
else
  [ -x "$REL/client" ] && runuser -u "$LOGIN" -- test -r "$DEFAULTS" || state files
fi
if [ -n "$BACKUP" ]; then
  runuser -u "$LOGIN" -- test -d "$BACKUP" &&
  runuser -u "$LOGIN" -- test -w "$BACKUP" &&
  runuser -u "$LOGIN" -- test -x "$BACKUP" || state backup_dir
fi
if ! pgrep -x 'cron|crond' >/dev/null; then
  if command -v pgrep >/dev/null; then state daemon; fi
  state unknown
fi
now=$(date +%s)
expected=0
for clock in $CLOCKS; do
  due=$(date -d "today $clock" +%s)
  if [ "$due" -gt "$now" ]; then due=$(date -d "yesterday $clock" +%s); fi
  if [ "$due" -gt "$expected" ]; then expected=$due; fi
done
activated=$(cat "$REL/activated")
started=0; finished=0; rc=0
file="$REL/state/last"
if [ -f "$file" ] && [ ! -L "$file" ]; then
  values=$(timeout 2s runuser -u "$LOGIN" -- head -c 100 -- "$file" || true)
  if [[ "$values" =~ ^[0-9]{1,12}\ [0-9]{1,12}\ [0-9]{1,3}$ ]]; then
    read -r started finished rc <<< "$values"
  fi
fi
status=waiting
exec 9<"$BASE"
if ! flock -sn 9; then status=running
elif [ "$expected" -ge "$activated" ] &&
     [ "$now" -gt "$((expected + LIMIT + 900))" ] && [ "$started" -lt "$expected" ]; then status=overdue
elif [ "$rc" -ne 0 ]; then status=failed
elif [ "$finished" -gt 0 ]; then status=healthy
fi
printf '__CDP_DB_STATE__ %s %s %s %s %s %s\n' "$status" "$started" "$finished" "$rc" "$expected" "$now"
'''
    if is_backup:
        invoke = f'''timeout -k 15s {int(job['max_minutes']) * 60}s bash "$rel/backup.sh" run "$rel" > /dev/null 2>&1'''
        prepare_client = ''
        contents = _backup_program(job)
        prepare_backup = r'''
command -v gzip >/dev/null || { echo "__CDP_DB_ERROR__ 缺少 gzip"; exit 1; }
if [ ! -d "$BACKUP" ]; then
  if [ "$(id -u)" != 0 ]; then
    echo "__CDP_DB_ERROR__ 创建备份目录需要 sudo 权限"
    exit 1
  fi
  # Create only missing directories; retain permissions on existing paths.
  if ! (umask 022; mkdir -p -- "$(dirname -- "$BACKUP")"); then
    echo "__CDP_DB_ERROR__ sudo 无法创建备份目录的上级路径"
    exit 1
  fi
  if mkdir -m 0700 -- "$BACKUP"; then
    if ! chown --no-dereference -- "$LOGIN:" "$BACKUP"; then
      rmdir -- "$BACKUP" 2>/dev/null || true
      echo "__CDP_DB_ERROR__ sudo 无法将新建备份目录授权给 SSH 用户"
      exit 1
    fi
  elif [ ! -d "$BACKUP" ]; then
    echo "__CDP_DB_ERROR__ sudo 无法创建备份目录"
    exit 1
  fi
fi
runuser -u "$LOGIN" -- test -w "$BACKUP" &&
runuser -u "$LOGIN" -- test -x "$BACKUP" ||
  { echo "__CDP_DB_ERROR__ SSH 用户无法访问或写入备份目录，请检查已有目录及上级目录的权限"; exit 1; }
'''
    else:
        invoke = f'''timeout -k 15s {int(job['max_minutes']) * 60}s "$rel/client" \\
  --defaults-file={quote(job['defaults'])} --binary-mode --skip-force --database={quote(job['database'])} \\
  < "$rel/job.sql" > /dev/null 2>&1'''
        prepare_client = SQL_CLIENT_CHECK
        contents = job['sql']
        prepare_backup = ''
    runner_code = f'''#!/bin/sh
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
base={directory}
rel="$base/{revision}"
exec 9<"$base"
flock -w 45 9 || exit 1
started=$(date +%s)
rc=0
{invoke} || rc=$?
result=$(mktemp "$rel/state/.last.XXXXXX")
printf '%s %s %s\\n' "$started" "$(date +%s)" "$rc" > "$result"
mv -f -- "$result" "$rel/state/last"
exit "$rc"
'''
    return header + cron_matches + r'''
[ -d /etc/cron.d ] || { echo '__CDP_DB_ERROR__ 目标机器没有 /etc/cron.d'; exit 1; }
for tool in flock timeout runuser pgrep; do
  command -v "$tool" >/dev/null || { echo "__CDP_DB_ERROR__ 缺少 $tool"; exit 1; }
done
''' + prepare_client + r'''
install -d -m 0755 -- "$BASE"
''' + lock + prepare_backup + r'''
stage=$(mktemp -d "$BASE/.stage.XXXXXX")
tmp=$(mktemp /etc/cron.d/.cdp-db.XXXXXX)
trap 'rm -rf -- "$stage"; rm -f -- "$tmp"' EXIT
''' + _write_file('"$stage/$INPUT"', contents) + _write_file('"$stage/run.sh"', runner_code) + r'''
chmod 0755 "$stage" "$stage/run.sh"
chown "$LOGIN" "$stage/$INPUT"
chmod 0400 "$stage/$INPUT"
if [ "$AUTO" = 1 ]; then
  install -d -m 0755 -- "$BASE/archive-index"
  install -d -m 0700 -o "$LOGIN" -- "$BASE/archive-index/$LOGIN"
''' + BACKUP_PREFLIGHT + r'''
else
  ln -s -- "$client" "$stage/client"
fi
install -d -m 0700 -o "$LOGIN" -- "$stage/state"
if [ -d "$REL" ]; then
  mv -Tf -- "$stage/$INPUT" "$REL/$INPUT"
  mv -Tf -- "$stage/run.sh" "$REL/run.sh"
  if [ "$AUTO" = 1 ]; then mv -Tf -- "$stage/source" "$REL/source"
  else mv -Tf -- "$stage/client" "$REL/client"; fi
  [ -d "$REL/state" ] || mv -T -- "$stage/state" "$REL/state"
else
  mv -T -- "$stage" "$REL"
fi
if [ ! -f "$REL/activated" ] || ! cron_matches; then
  date +%s > "$REL/activated"
fi
expected_cron > "$tmp"
chmod 0644 "$tmp"
mv -T -- "$tmp" "$CRON"
if ! cron_mode_matches || ! cron_matches; then
  echo '__CDP_DB_ERROR__ cron 已写入，但回读配置校验不一致'
  exit 1
fi
find "$BASE" -mindepth 1 -maxdepth 1 -type d -name '????????????????????????' ! -name "$REV" -exec rm -rf -- {} +
echo '__CDP_DB_OK__'
if [ "$AUTO" = 1 ]; then printf '__CDP_DB_SOURCE__ %s\n' "$source"; fi
'''


def _terminal_text(response):
    return TERMINAL_CONTROL.sub('', str(response.get('output') or '').replace('\r', ''))


def read_result(response):
    output = _terminal_text(response)
    match = PROBE.search(output)
    if not response.get('ok') or not match:
        return {'status': 'unknown', 'detail': str(response.get('error') or '远端未返回有效状态')[:300]}
    status = match[1] if match[1] in STATUSES else 'unknown'
    result = {'status': status}
    if status == 'changed':
        detail = STATUS_DETAIL.search(output)
        if detail and detail[1] in CRON_DIFF_DETAILS:
            result['detail'] = CRON_DIFF_DETAILS[detail[1]]
    if match[2] is not None:
        started, finished, code, expected, now = map(int, match.groups()[1:])
        result.update(started_at=started, finished_at=finished, exit_code=code if finished else None,
                      expected_at=expected, remote_at=now)
    return result


class DatabaseScripts:
    def __init__(self, api):
        self.api = api
        self.locks = tuple(threading.Lock() for _ in range(32))

    def _jobs(self, uid):
        return (self.api._cfg_mgr.load_user_prefs(uid) or {}).get(PREF) or {}

    def _save(self, uid, job, *, delete=False):
        with self.api._config_update_lock:
            prefs = self.api._cfg_mgr.load_user_prefs(uid) or {}
            jobs = dict(prefs.get(PREF) or {})
            if delete:
                jobs.pop(job['id'], None)
            else:
                if job['id'] not in jobs and len(jobs) >= 50:
                    raise ValueError('每个用户最多可保存 50 个数据库任务')
                jobs[job['id']] = job
            prefs[PREF] = jobs
            saved = self.api._cfg_mgr.save_user_prefs(uid, prefs)
            if not saved.get('ok'):
                raise RuntimeError(saved.get('error') or '保存任务失败')

    def _remote(self, cfg, uid, job, action):
        api = self.api
        target, fingerprint, error = self._resolve_target(cfg, uid, job)
        if error:
            return {'ok': False, 'error': error}
        if job.get('target') and job['target'] != fingerprint:
            return {'ok': False, 'error': '目标机器已变更，请核对原机器上的 cron'}
        conn_id = f'dbcron_{uuid.uuid4().hex}'
        timeout = 75 if action in ('apply', 'test_connection') and job.get('kind') == 'backup' else 35
        if job.get('ssh_host_id'):
            global_cfg = cfg.get('global') or {}
            runner = api._machine_ssh_user(target, global_cfg.get('ssh_user') or '')
            password = str(target.get('password') or '')
            key = str(target.get('key_file') or global_cfg.get('key_file') or '').strip()
            mode = str(target.get('auth_mode') or 'key').strip().lower()
            if mode not in ('key', 'password', 'auto'):
                mode = 'key'
            if mode == 'auto':
                mode = 'password' if password else 'key'
            if mode == 'key' and not key and password:
                mode = 'password'
            if (mode == 'key' and not key) or (mode == 'password' and not password):
                return {'ok': False, 'error': '请先在 SSH 终端保存该机器的连接凭据'}
            deploy = dict(cfg.get('deploy') or {})
            deploy['sudo_password'] = target.get('sudo_password') or password or deploy.get('sudo_password') or ''
            response = api._ssh_mgr.run_deploy_shell(
                {**cfg, 'deploy': deploy}, conn_id, str(target['host']).strip(), int(target.get('port') or 22),
                runner, key, '', timeout=timeout, password=password, auth_mode=mode,
                script=remote_script(job, runner, action),
            )
        else:
            region = job['region']
            rc = (cfg.get('regions') or {}).get(region) or {}
            direct = api._machine_conn_type(target, rc) == 'direct'
            ssh_user = rc.get('ssh_user') or (cfg.get('global') or {}).get('ssh_user', 'ubuntu')
            login = api._merge_deploy_machine_auth(target, region, cfg=cfg)
            runner = api._machine_ssh_user(login, '' if direct else ssh_user)
            ctx = {'rc': rc, 'ssh_user': ssh_user, 'key_file': rc.get('key_file') or '',
                   'default_port': int(rc.get('ssh_port') or (cfg.get('global') or {}).get('ssh_port') or 22)}
            response = api._quick_shell_on_machine(
                region, target, '', ctx, step='dbcron', timeout=timeout,
                script=remote_script(job, runner, action), conn_id=conn_id, runtime_cfg=cfg,
            )
        output = _terminal_text(response)
        if action == 'check':
            return response
        sources = SOURCE_LINE.findall(output)
        if response.get('ok') and '__CDP_DB_OK__' in output.splitlines():
            source = next((value for kind, value in sources if kind == 'SOURCE'), '')
            return {'ok': True, 'target': fingerprint, 'backup_source': source}
        candidates = list(dict.fromkeys(value for kind, value in sources if kind == 'CANDIDATE'))
        if len(candidates) > 1:
            return {'ok': False, 'error': '多个实例可以访问同名数据库，请选择备份来源',
                    'source_candidates': candidates}
        error = next((line.split(' ', 1)[1] for line in output.splitlines()
                      if line.startswith('__CDP_DB_ERROR__ ')), '')
        return {'ok': False, 'error': error or response.get('error') or '远端操作未完成'}

    def _resolve_target(self, cfg, uid, job):
        host_id = job.get('ssh_host_id')
        if host_id:
            host, _ = self.api._resolve_term_host(host_id, uid, cfg=cfg)
            address = str((host or {}).get('host') or '').strip()
            if not address:
                return None, '', '未找到当前账号保存的终端机器'
            try:
                port = int(host.get('port') or 22)
            except (TypeError, ValueError):
                port = 0
            if not 1 <= port <= 65535:
                return None, '', '终端机器的 SSH 端口无效'
            return host, 'terminal:' + json.dumps([address, port]), ''
        region, role = job.get('region'), job.get('role')
        machines = ((cfg.get('regions') or {}).get(region) or {}).get('machines') or []
        machine = next((row for row in machines if row.get('role') == role), None)
        if not region or not role or not machine or not self.api._bastion_can_access_machine(cfg, uid, region, role):
            return None, '', '目标大区机器不存在或当前用户没有访问权限'
        return machine, str(machine.get('id') or '') + '|' + str(machine.get('ip') or ''), ''

    @staticmethod
    def _missing_machine(cfg, job):
        if job.get('ssh_host_id'):
            return False
        machines = ((cfg.get('regions') or {}).get(job.get('region')) or {}).get('machines') or []
        return not any(m.get('role') == job.get('role') for m in machines)

    @staticmethod
    def _target_label(job):
        return job.get('target_label') or f'{job.get("region", "")} / {job.get("role", "")}'

    def _check(self, cfg, uid, job):
        try:
            response = self._remote(cfg, uid, job, 'check')
        except ValueError as exc:
            response = {'ok': False, 'error': str(exc)}
        state = read_result(response)
        state['checked_at'] = int(time.time())
        status = state['status']
        if status not in HEALTHY and ('finished_at' not in state):
            previous = job.get('state') or {}
            state.update({key: previous[key] for key in ('started_at', 'finished_at', 'exit_code') if key in previous})
        job['state'] = state
        if status in HEALTHY:
            job.pop('incident', None)
        else:
            job.setdefault('incident', {'id': uuid.uuid4().hex, 'sent': False})
        self._save(uid, job)
        incident = job.get('incident')
        if incident and not incident['sent']:
            message = STATUSES[status]
            detail = state.get('detail') or (f'退出码 {state["exit_code"]}' if status == 'failed' else '')
            result = self.api.send_ops_notify({
                'kind': 'database_cron', 'level': 'warn',
                'title': f'【数据库定时任务】{job["name"]} · {message}',
                'body': f'{self._target_label(job)}\n数据库：{job["database"]}\n'
                        f'每天 {"、".join(job.get("clocks") or [job["clock"]])}（服务器时间）\n{message}'
                        + (f'\n{detail}' if detail else ''),
                'targets': [{'type': 'inbox', 'inbox_priority': 'silent'}],
            }, uid)
            if result.get('sent'):
                incident['sent'] = True
                self._save(uid, job)
        return state

    def _check_job(self, cfg, uid, job_id, *, min_checked=0):
        with self.locks[int(job_id[:2], 16) % len(self.locks)]:
            job = self._jobs(uid).get(job_id)
            if not job or not job.get('enabled'):
                return None
            if (job.get('state') or {}).get('checked_at', 0) >= min_checked > 0:
                return None
            return self._check(cfg, uid, job)

    def check_daily(self, cfg, uid, now):
        if 'read' not in self.api._bastion_user_menu_actions(cfg, uid, 'scripts'):
            return {'ok': False, 'error': '当前用户没有脚本权限'}
        since = now.replace(hour=DAILY_CHECK_HOUR, minute=0, second=0, microsecond=0)
        from app_time import get_tzinfo
        cutoff = int(since.replace(tzinfo=get_tzinfo()).timestamp())
        jobs = [job_id for job_id, job in self._jobs(uid).items() if job.get('enabled')
                and JOB_ID.fullmatch(job_id) and (job.get('state') or {}).get('checked_at', 0) < cutoff]
        if not jobs or now < since:
            return {'ok': True, 'checked': 0}
        cfg = self.api._config_for_user(cfg, uid)
        checked, errors = 0, 0
        with ThreadPoolExecutor(max_workers=min(3, len(jobs))) as pool:
            for future in [pool.submit(self._check_job, cfg, uid, job_id, min_checked=cutoff) for job_id in jobs]:
                try:
                    checked += future.result() is not None
                except Exception:
                    errors += 1
                    LOG.exception('database_cron.check_failed')
        return {'ok': not errors, 'checked': checked, 'errors': errors}

    def handle(self, action, payload, uid, cfg):
        actions = self.api._bastion_user_menu_actions(cfg, uid, 'scripts') if uid else set()
        if 'read' not in actions:
            return {'ok': False, 'error': '没有脚本管理权限'}
        payload = payload if isinstance(payload, dict) else {}
        jobs = self._jobs(uid)
        if action == 'list':
            items = [self.summary(job) for job in reversed(list(jobs.values()))
                     if job.get('ssh_host_id') or self._missing_machine(cfg, job) or
                     self.api._bastion_can_access_machine(cfg, uid, job['region'], job['role'])]
            return {'ok': True, 'items': items,
                    'daily_check_hour': DAILY_CHECK_HOUR,
                    'permissions': sorted(actions)}
        job_id = str(payload.get('id') or '')
        if action == 'test_connection':
            if job_id and (not JOB_ID.fullmatch(job_id) or job_id not in jobs):
                return {'ok': False, 'error': '任务不存在'}
            job = jobs.get(job_id) or {}
            if ('update' if job else 'create') not in actions:
                return {'ok': False, 'error': '没有测试此任务的权限'}
            draft = job.get('draft') or job
            kind = payload.get('kind') or draft.get('kind') or 'backup'
            defaults = payload.get('defaults')
            if defaults is None and kind == draft.get('kind'):
                defaults = draft.get('defaults')
            options = normalize({
                'name': '数据库连接测试', 'clock': '00:00', 'max_minutes': 1, 'sql': 'SELECT 1;',
                'kind': kind, 'database': payload.get('database'), 'defaults': defaults,
                'source_hint': payload.get('source_hint'), 'exclude_tables': payload.get('exclude_tables'),
            })
            selected = {field: str(payload.get(field) or '').strip()
                        for field in ('ssh_host_id', 'region', 'role')}
            target = job if not any(selected.values()) or all(
                selected[k] == (job.get(k) or '') for k in selected) else selected
            runtime = self.api._config_for_user(cfg, uid)
            return self._remote(runtime, uid, {**target, **options, 'id': job_id or uuid.uuid4().hex}, action)
        if not job_id and action == 'save':
            job_id = uuid.uuid4().hex
        if not JOB_ID.fullmatch(job_id):
            return {'ok': False, 'error': '无效的任务编号'}
        with self.locks[int(job_id[:2], 16) % len(self.locks)]:
            job = self._jobs(uid).get(job_id)
            permission = {'get': 'read', 'directory': 'read', 'save': 'update' if job else 'create', 'apply': 'update', 'pause': 'update',
                          'check': 'read', 'delete': 'delete', 'forget': 'delete', 'manual_cleanup': 'delete'}.get(action)
            if not permission or permission not in actions:
                return {'ok': False, 'error': '没有执行此操作的权限'}
            if not job and action != 'save':
                return {'ok': False, 'error': '任务不存在'}
            if job and not job.get('ssh_host_id') and not self._missing_machine(cfg, job) and not self.api._bastion_can_access_machine(
                    cfg, uid, job['region'], job['role']):
                return {'ok': False, 'error': '请选择有权限访问的机器'}
            if action == 'get':
                return {'ok': True, 'item': job}
            if action == 'manual_cleanup':
                if not job.get('install_attempted'):
                    return {'ok': False, 'error': '该任务尚未下发'}
                from backend.machine_dependencies import cleanup_command
                return {'ok': True, 'manual_command': cleanup_command(job_id)}
            if action == 'forget':
                _, fingerprint, error = self._resolve_target(self.api._config_for_user(cfg, uid), uid, job)
                if not error and fingerprint == job.get('target'):
                    return {'ok': False, 'error': '目标仍可用，请使用正常删除'}
                if not payload.get('confirmed'):
                    return {'ok': False, 'error': '请先确认已处理远端任务'}
                self._save(uid, job, delete=True)
                return {'ok': True}
            if action == 'save':
                target_fields = {}
                if not job or ((not job.get('install_attempted') or payload.get('retarget')) and
                               any(key in payload for key in ('ssh_host_id', 'region', 'role'))):
                    host_id = str(payload.get('ssh_host_id') or '').strip()
                    region = str(payload.get('region') or '').strip()
                    role = str(payload.get('role') or '').strip()
                    target_fields = dict(ssh_host_id=host_id, region=region, role=role, target_label='')
                    target_cfg = self.api._config_for_user(cfg, uid) if host_id else cfg
                    target, _, error = self._resolve_target(target_cfg, uid, target_fields)
                    if error:
                        return {'ok': False, 'error': error}
                    if host_id:
                        folder = str(target.get('folder') or '').strip() or '未分组'
                        name = str(target.get('name') or target['host']).strip()
                        target_fields.update(region='', role='', target_label=f'SSH 终端 / {folder} / {name}')
                if (payload.get('kind') == 'backup' and job and job.get('kind') == 'backup'
                        and 'defaults' not in payload):
                    payload = {**payload, 'defaults': (job.get('draft') or job).get('defaults', '')}
                content = normalize(payload)
                changed = job and target_fields and any(
                    target_fields.get(key, '') != job.get(key, '') for key in ('ssh_host_id', 'region', 'role'))
                if changed and job.get('install_attempted'):
                    if 'delete' not in actions:
                        return {'ok': False, 'error': '清理原机器上的脚本需要删除权限'}
                    if not payload.get('retarget'):
                        return {'ok': False, 'error': '请确认清理原机器上的任务'}
                    runtime = self.api._config_for_user(cfg, uid)
                    response = self._remote(runtime, uid, job, 'delete')
                    if not response.get('ok'):
                        from backend.machine_dependencies import cleanup_command
                        return {'ok': False, 'error': response.get('error') or '原机器清理失败',
                                'manual_command': cleanup_command(job_id)}
                    job = {'id': job_id}
                if job and job.get('enabled'):
                    # Keep checking the deployed revision while an edit remains a draft.
                    job['draft'] = content
                else:
                    job = {**(job or {}), **target_fields, **content, 'id': job_id}
                self._save(uid, job)
                return {'ok': True, 'item': self.summary(job)}
            if action == 'check' and not job.get('enabled'):
                return {'ok': False, 'error': '请先下发任务'}
            if action == 'delete' and not job.get('install_attempted'):
                self._save(uid, job, delete=True)
                return {'ok': True}
            cfg = self.api._config_for_user(cfg, uid)
            if action == 'directory':
                directory = published_backup_directory(job)
                if not directory:
                    return {'ok': False, 'error': '任务下发后可打开备份目录'}
                _, fingerprint, error = self._resolve_target(cfg, uid, job)
                if error or fingerprint != job['target']:
                    return {'ok': False, 'error': error or '目标机器已变更，请核对原机器上的备份目录'}
                return {'ok': True, 'path': directory}
            if action == 'check':
                self._check(cfg, uid, job)
                return {'ok': True, 'item': self.summary(job)}
            if action == 'apply':
                recipe = {**job, **(job.get('draft') or {})}
                if recipe.get('kind') == 'backup' and 'source_hint' in payload:
                    recipe['source_hint'] = payload['source_hint']
                content = normalize(recipe)
                # Retain the local record if SSH disconnects after installing cron.
                _, fingerprint, error = self._resolve_target(cfg, uid, job)
                if error:
                    return {'ok': False, 'error': error}
                job.setdefault('target', fingerprint)
                job['install_attempted'] = True
                if not job.get('enabled'):
                    job['state'] = {'status': 'unconfirmed'}
                self._save(uid, job)
                job = {**job, **content}
            response = self._remote(cfg, uid, job, action)
            if not response['ok']:
                if action == 'delete':
                    _, fingerprint, error = self._resolve_target(cfg, uid, job)
                    if error or fingerprint != job.get('target'):
                        from backend.machine_dependencies import cleanup_command
                        response['manual_command'] = cleanup_command(job_id)
                if action == 'apply':
                    response['item'] = self.summary(self._jobs(uid)[job_id])
                return response
            if action == 'delete':
                self._save(uid, job, delete=True)
                return {'ok': True}
            if action == 'apply':
                job.update(enabled=True, target=response['target'], state={'status': 'waiting'},
                           backup_source=response.get('backup_source') or '')
                if job.get('kind') == 'backup':
                    job['deployed_backup_dir'] = backup_directory(job)
                job.pop('draft', None)
            else:
                directory = published_backup_directory(job)
                job = {**job, **(job.get('draft') or {}), 'enabled': False, 'state': {'status': 'disabled'}}
                if directory:
                    job['deployed_backup_dir'] = directory
                job.pop('draft', None)
            job.pop('incident', None)
            self._save(uid, job)
            return {'ok': True, 'item': self.summary(job)}

    @staticmethod
    def summary(job):
        fields = ('id', 'name', 'region', 'role', 'ssh_host_id', 'target_label', 'database', 'clock',
                  'clocks', 'enabled', 'state', 'backup_source')
        result = {key: job[key] for key in fields if key in job}
        result['install_attempted'] = bool(job.get('install_attempted'))
        result['kind'] = job.get('kind') or 'sql'
        destination = published_backup_directory(job)
        result['backup_directory_ready'] = bool(destination)
        if result['kind'] == 'backup':
            result['backup_destination'] = destination or backup_directory(job)
            result['retain_count'] = job.get('retain_count')
            result['exclude_count'] = len(job.get('exclude_tables') or [])
        if job.get('draft'):
            result['draft'] = {key: job['draft'][key] for key in ('name', 'clock', 'clocks') if key in job['draft']}
        return result
