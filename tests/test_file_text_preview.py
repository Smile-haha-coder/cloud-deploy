import io
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from main import SSHManager, MinioManager


class TextPreviewTests(unittest.TestCase):
    def test_ssh_unknown_suffix_requires_explicit_text_and_rejects_binary(self):
        ssh = SSHManager.__new__(SSHManager)
        sftp = Mock()
        ssh._sftp_open_conn = Mock(return_value=(sftp, None))
        sftp.stat.return_value = SimpleNamespace(st_mode=stat.S_IFREG, st_size=5)
        sftp.file.side_effect = [io.BytesIO(b'hello'), io.BytesIO(b'x'*5000+b'\0')]
        self.assertFalse(ssh.fs_read_text('cid', '/a.custom')['ok'])
        sftp.file.assert_not_called()
        self.assertEqual(ssh.fs_read_text('cid', '/a.custom', as_text=True)['content'], 'hello')
        self.assertFalse(ssh.fs_read_text('cid', '/a.custom', as_text=True)['ok'])
        self.assertFalse(ssh.fs_read_text('cid', '/a.zip', as_text=True)['ok'])
        sftp.stat.return_value.st_size = ssh.FS_PREVIEW_MAX + 1
        self.assertTrue(ssh.fs_read_text('cid', '/a.custom', as_text=True)['too_large'])
        self.assertEqual(sftp.file.call_count, 2)

    def test_minio_unknown_suffix_is_opt_in(self):
        manager = MinioManager.__new__(MinioManager)
        client = Mock()
        manager._client_from_cfg = Mock(return_value=(client, {}, None))
        client.stat_object.return_value = SimpleNamespace(size=3, content_type='')
        client.get_object.return_value.read.side_effect = [b'abc', b'a\0b']
        args = ({}, 'CN', 'logs', 'info.custom')
        self.assertTrue(manager.peek(*args)['blocked'])
        self.assertEqual(manager.peek(*args, as_text=True)['text'], 'abc')
        self.assertTrue(manager.peek(*args, as_text=True)['blocked'])
