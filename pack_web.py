#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a self-contained CloudDeploy Pro Web tarball.

The source run/stop scripts are packaged verbatim. This tool never rewrites
working-tree files, so local fixes cannot be replaced by stale embedded copies.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PACKAGE_ROOT = 'cdp-web'

INCLUDE_FILES = [
    'frontend/index.html',
    'frontend/external-api.html',
    'frontend/transport.js',
    'frontend/tasks.js',
    'frontend/feedback.js',
    'frontend/list_refresh.js',
    'frontend/business_logs.js',
    'frontend/csv_preview.js',
    'frontend/database_scripts.js',
    'frontend/logo.ico',
    'frontend/config_diff.js',
    'frontend/dingtalk_bot.js',
    'frontend/assistant.js',
    'frontend/assistant.css',
    'backend/http_api.py',
    'backend/api_test.py',
    'backend/api_test_proxy.py',
    'backend/api_test_import.py',
    'frontend/api_test_ui.js',
    'frontend/api_test_engine.js',
    'frontend/api_test_worker.js',
    'frontend/api_test.css',
    'backend/alert_history.py',
    'backend/alert_controls.py',
    'backend/service_evidence.py',
    'backend/cpu_evidence.py',
    'backend/ssh_folders.py',
    'backend/alert_analysis.py',
    'backend/alert_mail.py',
    'backend/alert_samples.py',
    'backend/incident_logs.py',
    'backend/deploy_analysis.py',
    'backend/swarm_incident.py',
    'backend/terminal_audit.py',
    'backend/machine_dependencies.py',
    'frontend/terminal_audit.js',
    'backend/business_logs.py',
    'backend/terminal_docker_logs.py',
    'backend/database_scripts.py',
    'backend/database_backup.sh',
    'backend/external_api.py',
    'backend/assistant.py',
    'backend/diagnostics.py',
    'backend/dingtalk_bot.py',
    'backend/resource_image.py',
    'web_server.py',
    'main.py',
    'notify_dedup.py',
    'storage.py',
    'mysql_storage.py',
    'account_password.py',
    'database/mysql_ddl.sql',
    'database/migrate_to_mysql.py',
    'database/rebuild_mysql.py',
    'database/model_mapping.py',
    'database/model_v4.py',
    'database/relational_storage.py',
    'database/seed_sql.py',
    'database/snowflake.py',
    'database/connection_config.py',
    'database/mysql.env.example',
    'database/redis.env.example',
    'database/bootstrap_mysql.py',
    'database/upgrade_operations.py',
    'database/operational_schema.py',
    'database/performance_indexes.py',
    'database/operations.py',
    'database/task_queue.py',
    'database/machine_pool.py',
    'database/generate_pdm.py',
    'database/clouddeploy_mysql.pdm',
    'database/RESOURCE_ACCESS.md',
    'app_scheduler.py',
    'machine_pool.py',
    'node_sampler.py',
    'app_time.py',
    'bastion_sessions.py',
    'bastion_workflow.py',
    'ops_collectors.py',
    'task_runtime.py',
    'frontend/workspace_ui.js',
    'frontend/workspace_ui.css',
    'frontend/workspace_layout.js',
    'frontend/workspace_layout.css',
    'frontend/console_theme.css',
    'frontend/ops_focus.css',
    'frontend/board_tools.css', 'frontend/node_tools.css',
    'frontend/clear_ui.css',
    'frontend/ops_ui.js',
    'frontend/ops_ui.css', 'frontend/alert_center.css', 'frontend/alert_detail.css', 'frontend/alert_rules.css', 'frontend/alert_center.js', 'frontend/alert_detail.js',
    'frontend/external_api_ui.js',
    'frontend/email_layouts.json',
    'run.sh',
    'stop.sh',
    'run_web.bat',
    'start_web.bat',
    'stop_web.bat',
    'stop_web.ps1',
    '_env.bat',
    'docker_run_web.sh',
    'README_WEB.txt',
    'requirements-web.txt',
    'STORAGE.md',
]
INCLUDE_DIRS = ['frontend/lib']
EMPTY_DIRS = [
    'bin/conf/keys',
    'bin/conf/users',
    'bin/conf/ssl_certs',
    'bin/cache/users',
    'bin/log/terminal',
    'bin/log/deploy',
    'bin/log/docker',
]
PYTHON_SOURCES = [name for name in INCLUDE_FILES if name.endswith('.py')]
FRONTEND_ASSETS = [
    'database_scripts.js',
    'config_diff.js', 'tasks.js', 'transport.js', 'feedback.js', 'list_refresh.js', 'business_logs.js', 'csv_preview.js',
    'workspace_ui.js', 'workspace_ui.css',
    'workspace_layout.js', 'workspace_layout.css',
    'console_theme.css',
    'ops_focus.css',
    'board_tools.css', 'node_tools.css',
    'clear_ui.css',
    'ops_ui.js', 'ops_ui.css', 'alert_center.css', 'alert_detail.css', 'alert_rules.css', 'alert_center.js', 'alert_detail.js', 'dingtalk_bot.js',
    'external_api_ui.js',
    'api_test_ui.js', 'api_test_engine.js', 'api_test.css',
    'assistant.js', 'assistant.css',
]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _source_epoch() -> int:
    value = str(os.environ.get('SOURCE_DATE_EPOCH') or '').strip()
    if value:
        try:
            return max(0, int(value))
        except ValueError as exc:
            raise SystemExit(f'invalid SOURCE_DATE_EPOCH: {value}') from exc
    return int(datetime.now(timezone.utc).timestamp())


def _runtime_files() -> list[Path]:
    files = [ROOT / name for name in INCLUDE_FILES]
    for directory in INCLUDE_DIRS:
        base = ROOT / directory
        if base.is_dir():
            files.extend(sorted((p for p in base.rglob('*') if p.is_file()),
                                key=lambda p: p.relative_to(ROOT).as_posix()))
    return files


def _check_backend_modules(files):
    # Keep the explicit allowlist, but reject a release missing new backend modules.
    expected = {p.relative_to(ROOT).as_posix() for p in (ROOT / 'backend').rglob('*.py')}
    missing = sorted(expected.difference(files))
    if missing:
        raise SystemExit('backend modules missing from release: ' + ', '.join(missing))


def validate_sources(run_tests: bool = False):
    _check_backend_modules(INCLUDE_FILES)
    missing = [name for name in INCLUDE_FILES if not (ROOT / name).is_file()]
    missing += [name for name in INCLUDE_DIRS if not (ROOT / name).is_dir()]
    if missing:
        raise SystemExit('missing release inputs:\n  - ' + '\n  - '.join(missing))
    for name in PYTHON_SOURCES:
        source = (ROOT / name).read_text(encoding='utf-8-sig')
        try:
            compile(source, name, 'exec')
        except SyntaxError as exc:
            raise SystemExit(f'Python syntax error in {name}: {exc}') from exc

    html = (ROOT / 'frontend/index.html').read_text(encoding='utf-8')
    unlinked = [name for name in FRONTEND_ASSETS if name not in html]
    if unlinked:
        raise SystemExit('index.html does not load: ' + ', '.join(unlinked))

    for name in ('run.sh', 'stop.sh', 'docker_run_web.sh'):
        data = (ROOT / name).read_bytes()
        if not data.startswith(b'#!/usr/bin/env bash\n'):
            raise SystemExit(f'{name} must use a Unix bash shebang and LF line endings')

    if run_tests:
        print('[check] Python tests ...')
        subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'],
                       cwd=ROOT, check=True)
        node = shutil.which('node')
        if node:
            print('[check] JavaScript tests ...')
            subprocess.run([node, '--test', 'tests/test_ops_ui.cjs',
                            'tests/test_workspace_layout.cjs', 'tests/test_workspace_ui.cjs',
                            'tests/test_config_diff.cjs', 'tests/test_deploy_regions.cjs',
                            'tests/test_dashboard_refresh.cjs', 'tests/test_api_test_engine.cjs',
                            'tests/test_api_test_ui.cjs'],
                           cwd=ROOT, check=True)
            for name in FRONTEND_ASSETS:
                if name.endswith('.js'):
                    subprocess.run([node, '--check', str(Path('frontend') / name)], cwd=ROOT, check=True)
        else:
            print('[warn] node not found; JavaScript tests were skipped')


def _add_dir(tf: tarfile.TarFile, arcname: str, epoch: int):
    info = tarfile.TarInfo(arcname.rstrip('/') + '/')
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.mtime = epoch
    info.uid = info.gid = 0
    info.uname = info.gname = 'root'
    tf.addfile(info)


def _add_bytes(tf: tarfile.TarFile, arcname: str, data: bytes, epoch: int,
               mode: int = 0o644):
    import io
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.mtime = epoch
    info.uid = info.gid = 0
    info.uname = info.gname = 'root'
    tf.addfile(info, io.BytesIO(data))


def _add_file(tf: tarfile.TarFile, source: Path, arcname: str, epoch: int):
    mode = 0o755 if source.suffix == '.sh' else 0o644
    with source.open('rb') as handle:
        info = tarfile.TarInfo(arcname)
        info.size = source.stat().st_size
        info.mode = mode
        info.mtime = epoch
        info.uid = info.gid = 0
        info.uname = info.gname = 'root'
        tf.addfile(info, handle)


def build_archive(out: Path, epoch: int):
    runtime_files = _runtime_files()
    packaged_hashes = {
        path.relative_to(ROOT).as_posix(): _sha256_file(path)
        for path in runtime_files
    }
    manifest = {
        'schema': 1,
        'name': 'CloudDeploy Pro Web',
        'created_at': datetime.fromtimestamp(epoch, timezone.utc).isoformat(),
        'python_min': '3.10',
        'entrypoint': 'web_server.py',
        'files': dict(sorted(packaged_hashes.items())),
    }
    manifest_data = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')

    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(out.name + '.tmp')
    try:
        with temp.open('wb') as raw:
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=9,
                               mtime=epoch) as compressed:
                with tarfile.open(fileobj=compressed, mode='w', format=tarfile.PAX_FORMAT) as tf:
                    _add_dir(tf, PACKAGE_ROOT, epoch)
                    for path in runtime_files:
                        rel = path.relative_to(ROOT).as_posix()
                        _add_file(tf, path, f'{PACKAGE_ROOT}/{rel}', epoch)
                    for directory in EMPTY_DIRS:
                        _add_dir(tf, f'{PACKAGE_ROOT}/{directory}', epoch)
                    _add_dir(tf, f'{PACKAGE_ROOT}/bin/conf', epoch)
                    _add_bytes(tf, f'{PACKAGE_ROOT}/manifest.json', manifest_data, epoch)
        os.replace(temp, out)
    finally:
        if temp.exists():
            temp.unlink()


def verify_archive(path: Path) -> dict:
    with tarfile.open(path, 'r:gz') as tf:
        names = set(tf.getnames())
        manifest_name = f'{PACKAGE_ROOT}/manifest.json'
        if manifest_name not in names:
            raise SystemExit('archive verification failed: manifest.json is missing')
        manifest_file = tf.extractfile(manifest_name)
        if manifest_file is None:
            raise SystemExit('archive verification failed: manifest.json cannot be read')
        manifest = json.loads(manifest_file.read().decode('utf-8'))
        _check_backend_modules(manifest.get('files', {}))
        for rel, expected in manifest.get('files', {}).items():
            member_name = f'{PACKAGE_ROOT}/{rel}'
            member = tf.extractfile(member_name)
            if member is None:
                raise SystemExit(f'archive verification failed: missing {rel}')
            actual = _sha256_bytes(member.read())
            if actual != expected:
                raise SystemExit(f'archive verification failed: checksum mismatch for {rel}')
        unsafe = [name for name in names if name.startswith('/') or '..' in Path(name).parts]
        if unsafe:
            raise SystemExit(f'archive verification failed: unsafe member {unsafe[0]}')
        return manifest


def main():
    parser = argparse.ArgumentParser(description='Build CloudDeploy Pro Web tar.gz')
    parser.add_argument('--out', default='', help='output tar.gz path')
    parser.add_argument('--check-only', action='store_true', help='validate inputs without packaging')
    parser.add_argument('--tests', action='store_true', help='run Python and JavaScript tests first')
    parser.add_argument('--no-checksum', action='store_true', help='do not create .sha256 sidecar')
    args = parser.parse_args()

    validate_sources(run_tests=args.tests)
    if args.check_only:
        print('[ok] release inputs are complete')
        return

    out = Path(args.out).expanduser() if args.out else ROOT / 'dist' / 'cdp-web.tar.gz'
    if not out.is_absolute():
        out = ROOT / out
    out = out.resolve()
    epoch = _source_epoch()
    build_archive(out, epoch)
    manifest = verify_archive(out)
    digest = _sha256_file(out)
    if not args.no_checksum:
        sidecar = Path(str(out) + '.sha256')
        sidecar.write_text(f'{digest}  {out.name}\n', encoding='ascii', newline='\n')

    print(f'[ok] {out}')
    print(f'     size={out.stat().st_size} bytes')
    print(f'     sha256={digest}')
    print(f'     files={len(manifest["files"])}')
    print(f'解压: tar -xzf {out.name}')
    print('运行: cd cdp-web && chmod +x run.sh stop.sh && ./run.sh')
    print(f'Docker: ./docker_run_web.sh {out.name} --version <版本>')


if __name__ == '__main__':
    main()
