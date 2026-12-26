import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import Mock

from backend.ssh_folders import add_folder
from database.relational_storage import RelationalStorage
from storage import LocalJsonStorage


class SshFolderAddTests(unittest.TestCase):
    def test_validation(self):
        for name in ('', '  ', None, '未分组', '__ungrouped__', 'prod', 'legacy'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                add_folder({'ssh_folders': ['prod'], 'ssh_hosts': [{'folder': 'legacy'}]}, name)
        self.assertEqual(add_folder({'ssh_folders': ['prod']}, ' test '), ['prod', 'test'])

    def test_local_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LocalJsonStorage(directory, directory, os.path.join(directory, 'config.json'))
            store.save_user_prefs('alice', {'theme': 'dark', 'terminal': {
                'ssh_folders': ['prod'], 'ssh_hosts': [{'id': 'a', 'password': 'secret'}]}})
            result = store.add_ssh_folder('alice', 'test')
            self.assertEqual(result['ssh_folders'], ['prod', 'test'])
            prefs = store.load_user_prefs('alice')
            self.assertEqual(prefs['theme'], 'dark')
            self.assertEqual(prefs['terminal']['ssh_hosts'][0]['password'], 'secret')
            self.assertFalse(store.add_ssh_folder('alice', 'test')['ok'])
            self.assertEqual(store.load_user_prefs('bob'), {})

    def test_mysql_updates_only_preference_row(self):
        store = RelationalStorage.__new__(RelationalStorage)
        repo = Mock()
        repo.cursor.fetchone.return_value = {'id': 42}
        original = {'theme': 'dark', 'machine_creds': {}, 'terminal': {
            'ssh_folders': ['prod'], 'ssh_hosts': [{'id': 'a', 'password': 'secret'}]}}
        repo.rows.return_value = [{'data_json': json.dumps(original)}]
        store._repository = Mock(return_value=nullcontext((repo, None)))
        result = store.add_ssh_folder('alice', 'test')
        self.assertTrue(result['ok'])
        store._repository.assert_called_once_with(write=True, index=False)
        repo.rows.assert_called_once_with('cdp_user_preference', {'user_id': 42}, active=True, lock=True)
        table, rows, scope = repo.sync.call_args.args
        self.assertEqual(table, 'cdp_user_preference')
        self.assertEqual(scope, {'user_id': 42})
        updated = json.loads(rows[0]['data_json'])
        self.assertEqual(updated['terminal']['ssh_folders'], ['prod', 'test'])
        self.assertEqual(updated['terminal']['ssh_hosts'], original['terminal']['ssh_hosts'])
        self.assertEqual(updated['machine_creds'], {})
        self.assertEqual(updated['theme'], 'dark')

    def test_unknown_user_and_duplicate_do_not_write(self):
        store = RelationalStorage.__new__(RelationalStorage)
        repo = Mock()
        store._repository = Mock(return_value=nullcontext((repo, None)))
        repo.cursor.fetchone.return_value = None
        self.assertFalse(store.add_ssh_folder('missing', 'test')['ok'])
        repo.sync.assert_not_called()
        repo.cursor.fetchone.return_value = {'id': 42}
        repo.rows.return_value = [{'data_json': json.dumps({'terminal': {'ssh_folders': ['prod']}})}]
        self.assertFalse(store.add_ssh_folder('alice', 'prod')['ok'])
        repo.sync.assert_not_called()
