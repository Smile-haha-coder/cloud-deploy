import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from main import AppAPI


class SSLReplaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = Path(tmp.name)
        for name in ('fullchain.cer', 'mqtt.key'):
            (source / name).touch()
        self.job = {
            'id': 'job', 'source_dir': str(source),
            'mappings': [
                {'local': 'fullchain.cer', 'remote': '/host/tls/current/fullchain.pem'},
                {'local': 'mqtt.key', 'remote': '/host/tls/current/privkey.pem'},
            ],
            'targets': [{'region': 'CN', 'machine_id': 'm1'}],
        }
        self.app = AppAPI.__new__(AppAPI)
        self.app._ssl_cert_cfg = Mock(return_value=({}, {'replace_jobs': [self.job]}))
        self.app._resolve_region_machine = Mock(return_value=({}, {'id': 'm1', 'role': 'manager'}, ''))
        self.app._machine_conn_type = Mock(return_value='direct')
        self.app._bastion_can_access_machine = Mock(return_value=True)
        self.app._L = Mock()
        self.calls = Mock()
        self.calls.upload.return_value = {'ok': True}
        self.calls.exec.return_value = {'ok': True}
        self.calls.https.return_value = {'ok': True, 'status': 204}
        self.app._ssh_put_file_snapshot = self.calls.upload
        self.app._ssl_cert_oneshot_exec = self.calls.exec
        self.app.http_probe = self.calls.https

    def test_existing_nginx_task_and_https_run_in_order(self):
        self.job.update(restart_nginx=True, nginx_cmd='nginx -s reload',
                        post_https={'url': 'https://ops.example.invalid/reload', 'method': 'POST'})
        self.job['targets'].append({'region': 'CN', 'machine_id': 'm2'})
        result = self.app.ssl_cert_replace('job')
        self.assertTrue(result['ok'])
        self.assertTrue(result['results'][0]['nginx']['ok'])
        self.assertEqual([item[0] for item in self.calls.mock_calls],
                         ['upload', 'upload', 'exec', 'upload', 'upload', 'exec', 'https'])
        self.calls.https.assert_called_once_with(
            'https://ops.example.invalid/reload', 'POST', 15, '', None, '', https_only=True,
        )

    def test_upload_failure_skips_actions(self):
        self.job.update(restart_nginx=True, post_https={'url': 'https://ops.example.invalid'})
        self.calls.upload.side_effect = [{'ok': True}, {'ok': False, 'error': '上传失败'}]
        result = self.app.ssl_cert_replace('job')
        self.assertFalse(result['ok'])
        self.assertEqual(result['error'], 'CN/m1：上传失败')
        self.calls.exec.assert_not_called()
        self.calls.https.assert_not_called()

    def test_invalid_https_configuration_does_not_upload_files(self):
        self.job['post_https'] = {'url': 'http://ops.example.invalid'}
        self.assertFalse(self.app.ssl_cert_replace('job')['ok'])
        self.calls.upload.assert_not_called()

    def test_https_failure_is_not_reported_as_an_upload_failure(self):
        self.job['post_https'] = {'url': 'https://ops.example.invalid'}
        self.calls.https.return_value = {'ok': False, 'status': 503, 'error': 'HTTP 503'}
        result = self.app.ssl_cert_replace('job')
        self.assertFalse(result['ok'])
        self.assertTrue(result['results'][0]['ok'])
        self.assertIn('HTTP 503', result['error'])

    def test_emqx_stages_both_files_before_switch_and_refresh(self):
        self.job['emqx_refresh'] = {'service': 'mqtt_emqx', 'container_dir': '/opt/emqx/data/tls'}
        self.job['check_port'] = 8884
        result = self.app.ssl_cert_replace('job')
        self.assertTrue(result['results'][0]['emqx']['ok'])
        paths = [Path(call.args[-1]) for call in self.calls.upload.call_args_list]
        self.assertEqual(paths[0].parent, paths[1].parent)
        version = paths[0].parent.name
        self.assertTrue(version.startswith('cert.'))
        self.assertEqual({path.name for path in paths}, {'fullchain.pem', 'privkey.pem'})
        command = self.calls.exec.call_args.args[2]
        self.assertIn('label=com.docker.swarm.service.name=mqtt_emqx', command)
        self.assertIn('/opt/emqx/data/tls/' + version, command)
        self.assertLess(command.index('openssl pkey'), command.index('mv -Tf'))
        self.assertLess(command.index('mv -Tf'), command.index('ssl:clear_pem_cache()'))
        self.assertIn('pending=8884', command)
        self.assertIn('nsenter -t "$pid" -n openssl s_client', command)
        self.assertIn('[ "$expected" = "$actual" ]', command)
        self.assertEqual([item[0] for item in self.calls.mock_calls], ['upload', 'upload', 'exec'])

    def test_emqx_docker_runtime_matches_the_container_name(self):
        self.job['emqx_refresh'] = {
            'runtime': 'docker', 'service': 'mqtt.emqx',
            'container_dir': '/opt/emqx/data/mqtt-tls',
        }
        result = self.app.ssl_cert_replace('job')
        self.assertTrue(result['results'][0]['emqx']['ok'])
        command = self.calls.exec.call_args.args[2]
        self.assertIn('name=^/mqtt\\.emqx$', command)
        self.assertNotIn('com.docker.swarm.service.name', command)
        self.assertIn('正好一个运行中的 EMQX 容器', command)
        self.assertNotIn('EMQX Swarm 容器', command)

    def test_emqx_rejects_an_unknown_runtime_before_uploading(self):
        self.job['emqx_refresh'] = {
            'runtime': 'k3s', 'service': 'emqx', 'container_dir': '/opt/emqx/data/tls',
        }
        self.assertIn('Docker 容器或 Swarm 服务', self.app.ssl_cert_replace('job')['error'])
        self.calls.upload.assert_not_called()

    def test_emqx_verifies_all_configured_ports_and_reports_a_partial_failure(self):
        self.job['emqx_refresh'] = {
            'service': 'mqtt_emqx', 'container_dir': '/opt/emqx/data/tls',
            'verify_ports': [8883, 8884, 8883],
        }
        self.job['post_https'] = {'url': 'https://ops.example.invalid'}
        self.calls.exec.return_value = {
            'ok': False, 'output': '已验证 EMQX 端口 8883 出示目标证书\n',
            'error': 'EMQX 端口 8884 未出示目标证书',
        }
        failed = self.app.ssl_cert_replace('job')
        self.assertFalse(failed['ok'])
        self.assertIn('8884', failed['error'])
        self.assertEqual(failed['results'][0]['emqx']['verified_ports'], [8883])
        self.assertIn("pending='8883 8884'", self.calls.exec.call_args.args[2])
        self.calls.https.assert_not_called()

        self.calls.exec.return_value = {
            'ok': True, 'output': '已验证 EMQX 端口 8883 出示目标证书\n已验证 EMQX 端口 8884 出示目标证书\n',
        }
        success = self.app.ssl_cert_replace('job')
        self.assertTrue(success['ok'])
        self.assertEqual(success['results'][0]['emqx']['verified_ports'], [8883, 8884])
        self.calls.https.assert_called_once()

    def test_emqx_rejects_invalid_verify_ports_before_uploading(self):
        self.job['emqx_refresh'] = {
            'service': 'mqtt_emqx', 'container_dir': '/opt/emqx/data/tls',
            'verify_ports': [8883, 65536],
        }
        self.assertIn('1–65535', self.app.ssl_cert_replace('job')['error'])
        self.calls.upload.assert_not_called()

    def test_after_successful_emqx_refresh_nginx_error_is_reported(self):
        self.job.update(restart_nginx=True,
                        emqx_refresh={'service': 'mqtt_emqx', 'container_dir': '/opt/emqx/data/tls'})
        self.calls.exec.side_effect = [{'ok': True}, {'ok': False, 'error': 'nginx 配置无效'}]
        result = self.app.ssl_cert_replace('job')
        self.assertFalse(result['ok'])
        self.assertEqual(result['error'], 'CN/m1：nginx 配置无效')

    def detect_emqx(self, *containers):
        rows = ['\t'.join(json.dumps(field) for field in container) for container in containers]
        self.calls.exec.return_value = {
            'ok': True, 'output': '\n'.join(['CDP_EMQX_MOUNTS', *rows, 'CDP_EMQX_MOUNTS_END']),
        }
        return self.app.ssl_cert_detect_emqx(
            self.job['targets'][0], [mapping['remote'] for mapping in self.job['mappings']],
            user_id='alice',
        )

    def test_emqx_detection_maps_the_host_directory_through_the_actual_bind(self):
        emqx = ['/iot_emqx.1.abc', 'emqx/emqx:5.8.6@sha256:abcdef',
                {'com.docker.swarm.service.name': 'iot_emqx'},
                [{'Type': 'bind', 'Source': '/host', 'Destination': '/opt/emqx/data'}]]
        nginx = ['/iot_nginx.1.abc', 'nginx:1.27',
                 {'com.docker.swarm.service.name': 'iot_nginx'}, emqx[3]]
        self.assertEqual(self.detect_emqx(emqx, nginx), {
            'ok': True, 'runtime': 'swarm', 'service': 'iot_emqx', 'container_dir': '/opt/emqx/data/tls',
        })
        command = self.calls.exec.call_args.args[2]
        self.assertIn('docker inspect --type container', command)
        self.assertIn('{{json .Name}}', command)
        self.assertNotIn('--filter label=com.docker.swarm.service.name', command)
        self.calls.upload.assert_not_called()

    def test_emqx_detection_reads_a_plain_docker_container_name(self):
        emqx = ['/mqtt.emqx', 'emqx/emqx:5.8.6', None, [
            {'Type': 'bind', 'Source': '/host/tls', 'Destination': '/opt/emqx/data/mqtt-tls'},
        ]]
        swarm = ['/other.1.abc', 'emqx/emqx:5.8.6',
                 {'com.docker.swarm.service.name': 'other_emqx'},
                 [{'Type': 'bind', 'Source': '/elsewhere', 'Destination': '/opt/emqx/data'}]]
        self.assertEqual(self.detect_emqx(emqx, swarm), {
            'ok': True, 'runtime': 'docker', 'service': 'mqtt.emqx',
            'container_dir': '/opt/emqx/data/mqtt-tls',
        })

    def test_emqx_detection_does_not_choose_between_services_or_shadowed_mounts(self):
        data = {'Type': 'bind', 'Source': '/host', 'Destination': '/opt/emqx/data'}
        current = {'Type': 'volume', 'Source': '/other', 'Destination': '/opt/emqx/data/tls/current'}
        first = ['/iot_emqx.1.abc', 'emqx/emqx:5.8.6',
                 {'com.docker.swarm.service.name': 'iot_emqx'}, [data]]
        second = ['/other_emqx.1.abc', 'emqx/emqx:5.8.6',
                  {'com.docker.swarm.service.name': 'other_emqx'}, [data]]
        same_service = ['/iot_emqx.2.abc', 'emqx/emqx:5.8.6',
                        {'com.docker.swarm.service.name': 'iot_emqx'},
                        [{'Type': 'bind', 'Source': '/other', 'Destination': '/data'}]]
        self.assertIn('多个', self.detect_emqx(first, second)['error'])
        self.assertIn('多个', self.detect_emqx(first, first)['error'])
        self.assertIn('多个', self.detect_emqx(first, same_service)['error'])
        shadowed = [first[0], first[1], first[2], [data, current]]
        self.assertIn('没有', self.detect_emqx(shadowed)['error'])

    def test_emqx_detection_checks_machine_permissions_before_ssh(self):
        self.app._bastion_can_access_machine.return_value = False
        self.assertIn('无法访问', self.detect_emqx()['error'])
        self.calls.exec.assert_not_called()

    def test_issue_sync_copies_root_certs_then_hands_them_to_the_login_user(self):
        import os
        import tempfile
        root = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(root, ignore_errors=True))
        app = AppAPI.__new__(AppAPI)
        app._L = Mock()
        app._ssl_cert_cfg = Mock(return_value=({}, {
            'issues': [{'id': 'iss_1', 'domains': ['qamsong.com', '*.qamsong.com'], 'dns_api': 'dns_ali'}],
            'mother': {'region': 'CN', 'machine_id': 'm1', 'sudo': True},
            'container': {'name': 'acme.sh'},
            'dns_creds': [{'id': 'dns_ali', 'env': {'Ali_Key': 'key', 'Ali_Secret': 'secret'}}],
            'sync': {'remote_root': '/root/.acme.sh', 'local_root': root, 'after_issue': True},
        }))
        app._ssl_cert_resolve_mother = Mock(return_value=('CN', {'id': 'm1', 'role': 'manager'}, ''))
        staged = {}

        def exec_cmd(region, machine, command, timeout=120, machine_sessions=None, use_sudo=True, cfg=None):
            if '--issue' in command:
                return {'ok': True, 'output': 'Cert success.'}
            if 'ls -1' in command:
                return {'ok': True, 'output': 'qamsong.com_ecc'}
            if 'cp -a' in command and 'docker cp' in command:
                self.assertTrue(use_sudo)
                self.assertIn('chown -R "$SUDO_USER"', command)
                self.assertIn('/root/.acme.sh/profiles/iss_1/qamsong.com_ecc/.', command)
                self.assertIn('acme.sh:/acme.sh/profiles/iss_1/qamsong.com_ecc/.', command)
                staged['path'] = '/tmp/ssl_sync_iss_1_test'
                return {'ok': True, 'output': staged['path']}
            if command.startswith('rm -rf'):
                return {'ok': True, 'output': ''}
            return {'ok': False, 'error': 'unexpected ' + command[:80], 'output': ''}

        app._ssl_cert_oneshot_exec = exec_cmd
        app._open_sftp_client = Mock(return_value=(Mock(), ''))
        fetched = []

        def fetch(sftp, remote, local):
            fetched.append(remote)
            os.makedirs(local, exist_ok=True)
            with open(os.path.join(local, 'fullchain.cer'), 'w', encoding='utf-8') as handle:
                handle.write('cert')
            return ['fullchain.cer']

        app._ssl_cert_sftp_fetch_tree = fetch
        result = app.ssl_cert_issue('iss_1', force=True, user_id='alice')
        self.assertTrue(result['ok'], result.get('error'))
        self.assertFalse(result.get('sync_error'))
        self.assertEqual(fetched, [staged['path']])
        self.assertTrue(any(name.endswith('fullchain.cer') for name in result['synced']))

    def test_strict_https_does_not_accept_redirect_or_error_body(self):
        app = AppAPI.__new__(AppAPI)
        for status in (302, 401):
            with patch('urllib.request.build_opener') as opener:
                opener.return_value.open.side_effect = HTTPError(
                    'https://ops.example.invalid', status, 'failed', {}, BytesIO(b'OK'),
                )
                result = app.http_probe('https://ops.example.invalid', expect_contains='OK', https_only=True)
                self.assertEqual(result, {'ok': False, 'status': status, 'error': f'HTTP {status}'})
                self.assertIsNone(opener.call_args.args[0].redirect_request())
