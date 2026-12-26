import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from backend.api_test import dispatch
from backend.api_test_import import import_document
from backend.api_test_proxy import normalize_targets


class MemoryStore:
    def __init__(self):
        self.records = {}

    def load_runtime_state(self, key, uid):
        return deepcopy(self.records.get((uid, key)))

    def save_runtime_state(self, key, uid, data):
        self.records[uid, key] = deepcopy(data)


def sample():
    return {'openapi': '3.1.0', 'info': {'title': 'demo'}, 'servers': [{'url': '/api'}],
            'paths': {'/pets/{id}': {
                'parameters': [{'name': 'id', 'in': 'path', 'schema': {'type': 'integer'}}],
                'post': {'tags': ['pets'], 'requestBody': {'content': {'application/json': {
                    'schema': {'$ref': '#/components/schemas/Pet'}}}}}}},
            'components': {'schemas': {'Pet': {'type': 'object', 'properties': {
                'id': {'type': 'string', 'readOnly': True},
                'name': {'type': 'string', 'example': 'dog'},
                'friends': {'type': 'array', 'items': {'$ref': '#/components/schemas/Pet'}}}}}}}


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.api = SimpleNamespace(uid='one', admin=False, can=lambda m,a: m=='api-test',
                                   store=MemoryStore())

    def call(self, method, path, **body):
        return dispatch(self.api, method, path.split('/'), body)

    def test_discovery_groups_and_credential_boundary(self):
        docs = {
            'https://doc.test/p/swagger-ui/index.html': '<html>swagger</html>',
            'https://doc.test/p/v3/api-docs/swagger-config': json.dumps({'urls': [
                {'name': 'A', 'url': '/p/a'}, {'name': 'B', 'url': 'https://b.test/b'}]}),
            'https://doc.test/p/a': json.dumps(sample()), 'https://b.test/b': json.dumps(sample())}
        with patch('backend.api_test_import.fetch_document', side_effect=lambda url, *args, **kw:docs[url]) as read:
            result = import_document({'url':next(iter(docs)), 'headers':{'Authorization':'foo'}}, [])
            self.assertEqual(read.call_args.kwargs['headers'], None)
            self.assertEqual(result['groups'], ['A','B'])
            self.assertEqual(result['baseUrl'], 'https://doc.test/api')
            self.assertEqual(len(result['operations']), 2)
            op = result['operations'][0]
            self.assertEqual(json.loads(op['body']), {'name':'dog','friends':[None]})
            self.assertTrue(op['params'][0]['required'])

    def test_yaml_swagger_and_form(self):
        raw = """swagger: '2.0'
host: test.example
basePath: /demo
paths:
  /file:
    post:
      parameters:
        - {in: formData, name: file, type: file}
"""
        data = self.call('POST','import', text=raw)
        self.assertEqual(data['baseUrl'], 'https://test.example/demo')
        self.assertEqual(data['operations'][0]['params'][0]['type'], 'file')
        with self.assertRaises(ValueError):
            self.call('POST','import',text='<script>bad</script>')

    def test_redirected_ui_probes_same_prefix_without_following_location(self):
        def read(url, targets, headers=None):
            if url.endswith('/v3/api-docs'):
                return json.dumps(sample())
            raise ValueError('document request returned HTTP 302')
        with patch('backend.api_test_import.fetch_document', side_effect=read) as fetch:
            doc = self.call('POST', 'import', url='https://app.test/d/swagger-ui.html#/paths')
            self.assertEqual(doc['operations'][0]['tag'], 'pets')
            self.assertTrue(all(c.args[0].startswith('https://app.test/d/') for c in fetch.call_args_list))

    def test_springfox_context_prefixed_group(self):
        root = 'https://app.test/cloud-boss'
        docs = {
            root + '/swagger-ui.html': '<html>Springfox</html>',
            root + '/swagger-resources': json.dumps([
                {'name': 'api', 'location': '/v2/api-docs?group=api', 'swaggerVersion': '2.0'}]),
            root + '/v2/api-docs?group=api': json.dumps({
                'swagger': '2.0', 'host': 'app.test', 'basePath': '/cloud-boss/',
                'paths': {'/pets': {'get': {'summary': 'Pets'}}}}),
        }
        def read(url, targets, headers=None):
            if url not in docs:
                raise ValueError('HTTP 404')
            return docs[url]
        with patch('backend.api_test_import.fetch_document', side_effect=read) as fetch:
            result = import_document({'url': root + '/swagger-ui.html'}, [])
        self.assertEqual(result['groups'], ['api'])
        self.assertEqual(result['baseUrl'], root)
        self.assertEqual(result['operations'][0]['path'], '/pets')
        self.assertNotIn('https://app.test/v2/api-docs?group=api',
                         [call.args[0] for call in fetch.call_args_list])

    def test_springfox_root_location_fallback(self):
        root = 'https://app.test/cloud-boss'
        docs = {
            root + '/swagger-ui.html': '<html>Springfox</html>',
            root + '/swagger-resources': json.dumps([{'name': 'api', 'location': '/v2/api-docs'}]),
            'https://app.test/v2/api-docs': json.dumps(sample()),
        }
        def read(url, targets, headers=None):
            if url not in docs:
                raise ValueError('HTTP 404')
            return docs[url]
        with patch('backend.api_test_import.fetch_document', side_effect=read):
            result = import_document({'url': root + '/swagger-ui.html'}, [])
        self.assertEqual(result['groups'], ['api'])
        self.assertEqual(len(result['operations']), 1)

    def test_send_permission_does_not_follow_legacy_crud(self):
        from web_server import _web_has_action
        role = {'id': 'operator', 'perms': ['api-test']}
        cfg = {'users': [{'id': 'one', 'role_id': 'operator'}], 'roles': [role]}
        self.assertFalse(_web_has_action(cfg, 'one', 'api-test', 'send'))
        role['actions'] = {'api-test': ['read','send']}
        self.assertTrue(_web_has_action(cfg, 'one', 'api-test', 'send'))
        self.assertFalse(_web_has_action(cfg, 'one', 'api-test', 'delete'))

    def test_private_projects_and_secrets(self):
        project = self.call('POST','import',text=json.dumps(sample()))
        project.update(vars={'password':'private'},headers={'Authorization':'Bearer {{token}}'})
        item = self.call('POST','projects',**project)['item']
        path = 'projects/'+item['id']
        self.assertNotIn('private', repr(self.api.store.records))
        self.assertEqual(item['headers']['Authorization'], 'Bearer {{token}}')
        self.call('PATCH',path,**item)
        self.assertFalse(self.call('PATCH',path,**item)['ok'])
        self.api.uid='two'
        self.assertEqual(self.call('GET','projects')['items'], [])
        with self.assertRaises(LookupError):
            self.call('GET',path)

    def test_send_is_explicit_and_history_is_minimal(self):
        self.api.can=lambda m,a:a=='read'
        with self.assertRaises(PermissionError):
            self.call('POST','send',url='https://test.example/abc')
        with self.assertRaises(PermissionError):
            self.call('PATCH','targets',items=[])
        self.api.admin=True
        self.assertEqual(normalize_targets(['https://test.example']),['https://test.example:443'])
        with patch('backend.api_test_proxy.send_request',return_value={'status':200,'durationMs':12,'body':'private'}):
            self.call('POST','send',url='https://test.example/?token=private',body='private')
        self.assertNotIn('private',repr(self.call('GET','history')))
