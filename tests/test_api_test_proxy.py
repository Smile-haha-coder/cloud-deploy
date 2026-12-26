import base64
import socket
import unittest
from unittest.mock import Mock, patch

from backend import api_test_proxy


class _Response:
    def __init__(self, body=b'', headers=None, status=200, reason='OK'):
        self.status = status
        self.reason = reason
        self._headers = headers or [('Content-Type', 'application/json')]
        self._body = body
        self.read_calls = 0

    def getheaders(self):
        return list(self._headers)

    def read1(self, amount):
        self.read_calls += 1
        if not self._body:
            return b''
        result, self._body = self._body[:amount], self._body[amount:]
        return result


def _connection(response):
    conn = Mock()
    conn.sock = None
    conn.getresponse.return_value = response
    return conn


def _address(ip='10.20.30.40', port=8080):
    return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (ip, port))


class ApiTestProxyTests(unittest.TestCase):
    def test_normalize_targets_accepts_explicit_internal_origin_and_deduplicates(self):
        self.assertEqual(
            api_test_proxy.normalize_targets([
                'HTTP://Service.Example:8080',
                'http://service.example:8080',
                'http://10.20.30.40:8080',
            ]),
            ['http://service.example:8080', 'http://10.20.30.40:8080'],
        )

    def test_normalize_targets_rejects_non_origins_and_prohibited_addresses(self):
        invalid = [
            'http://example.test:',
            'http://example.test:80/docs',
            'http://user@example.test:80',
            'http://127.0.0.1:8080',
            'http://169.254.169.254:80',
            'https://[::1]:443',
            'http://metadata.google.internal:80',
        ]
        for target in invalid:
            with self.subTest(target=target), self.assertRaises(ValueError):
                api_test_proxy.normalize_targets([target])

    def test_send_request_pins_validated_ip_and_sends_base64_body_as_is(self):
        raw_request = b'\x00signed\xffbody'
        response = _Response(
            b'{"ok":true}',
            [('Content-Type', 'application/json; charset=utf-8'), ('X-Result', 'ready')],
            201, 'Created',
        )
        conn = _connection(response)
        target_info = _address()
        body = {
            'url': 'http://api.example.test:8080/v1/check?mode=raw',
            'method': 'PATCH',
            'headers': {'Content-Type': 'application/octet-stream'},
            'body': 'ignored text',
            'bodyBase64': base64.b64encode(raw_request).decode('ascii'),
            'timeout': 2,
        }
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=[target_info]),
              patch.object(api_test_proxy, '_open_connection', return_value=conn) as open_conn):
            result = api_test_proxy.send_request(body, ['http://api.example.test:8080'])

        open_conn.assert_called_once_with(
            'api.example.test', 8080, target_info, 'http', unittest.mock.ANY)
        conn.request.assert_called_once()
        args, kwargs = conn.request.call_args
        self.assertEqual(args, ('PATCH', '/v1/check?mode=raw'))
        self.assertEqual(kwargs['body'], raw_request)
        self.assertEqual(kwargs['headers']['Content-Length'], str(len(raw_request)))
        self.assertEqual(result['status'], 201)
        self.assertEqual(result['statusText'], 'Created')
        self.assertEqual(result['body'], '{"ok":true}')
        self.assertEqual(result['headers']['X-Result'], 'ready')
        self.assertEqual(result['size'], len(b'{"ok":true}'))
        conn.close.assert_called_once_with()

    def test_send_request_rejects_mixed_public_and_link_local_dns_answers(self):
        infos = [_address('10.20.30.40'), _address('169.254.169.254')]
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=infos),
              patch.object(api_test_proxy, '_open_connection') as open_conn):
            with self.assertRaisesRegex(api_test_proxy.ProxyError, 'prohibited address'):
                api_test_proxy.send_request(
                    {'url': 'http://internal.example:8080/', 'method': 'GET'},
                    ['http://internal.example:8080'],
                )
        open_conn.assert_not_called()

    def test_send_request_requires_exact_allowlisted_origin(self):
        with patch.object(api_test_proxy.socket, 'getaddrinfo') as resolve:
            with self.assertRaisesRegex(api_test_proxy.ProxyError, 'allowlist'):
                api_test_proxy.send_request(
                    {'url': 'http://api.example.test:8081/', 'method': 'GET'},
                    ['http://api.example.test:8080'],
                )
        resolve.assert_not_called()

    def test_https_connection_uses_pinned_address_and_original_tls_hostname(self):
        raw_socket = Mock()
        tls_socket = Mock()
        context = Mock()
        context.wrap_socket.return_value = tls_socket
        conn = api_test_proxy._PinnedHTTPSConnection(
            'service.example', 443, _address('10.1.2.3', 443), 3)
        conn._context = context
        with patch.object(api_test_proxy.socket, 'socket', return_value=raw_socket):
            conn.connect()
        raw_socket.connect.assert_called_once_with(('10.1.2.3', 443))
        context.wrap_socket.assert_called_once_with(raw_socket, server_hostname='service.example')
        self.assertIs(conn.sock, tls_socket)

    def test_redirect_response_is_returned_without_following_it(self):
        response = _Response(b'moved', [('Location', 'http://other.example:80/')], 302, 'Found')
        conn = _connection(response)
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=[_address()]),
              patch.object(api_test_proxy, '_open_connection', return_value=conn)):
            result = api_test_proxy.send_request(
                {'url': 'http://api.example.test:8080/', 'method': 'GET'},
                ['http://api.example.test:8080'],
            )
        self.assertEqual(result['status'], 302)
        self.assertEqual(result['headers']['Location'], 'http://other.example:80/')
        conn.request.assert_called_once()

    def test_binary_response_is_base64_encoded(self):
        payload = b'\x89PNG\x00\xff'
        response = _Response(payload, [('Content-Type', 'image/png')])
        conn = _connection(response)
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=[_address()]),
              patch.object(api_test_proxy, '_open_connection', return_value=conn)):
            result = api_test_proxy.send_request(
                {'url': 'http://api.example.test:8080/image', 'method': 'GET'},
                ['http://api.example.test:8080'],
            )
        self.assertTrue(result['binary'])
        self.assertEqual(result['body'], '')
        self.assertEqual(base64.b64decode(result['bodyBase64']), payload)

    def test_fetch_document_is_get_only_and_accepts_document_media_types(self):
        response = _Response(
            b'{"openapi":"3.1.0"}',
            [('Content-Type', 'application/json; charset=utf-8')],
        )
        conn = _connection(response)
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=[_address()]),
              patch.object(api_test_proxy, '_open_connection', return_value=conn)):
            document = api_test_proxy.fetch_document(
                'http://docs.example.test:8080/openapi.json',
                ['http://docs.example.test:8080'],
                {'Authorization': 'Bearer test-token'},
            )
        self.assertEqual(document, '{"openapi":"3.1.0"}')
        args, kwargs = conn.request.call_args
        self.assertEqual(args, ('GET', '/openapi.json'))
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer test-token')

    def test_fetch_document_rejects_redirect_and_oversized_document(self):
        redirect = _Response(b'', [('Location', '/other'), ('Content-Type', 'text/html')], 302, 'Found')
        conn = _connection(redirect)
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=[_address()]),
              patch.object(api_test_proxy, '_open_connection', return_value=conn)):
            with self.assertRaisesRegex(api_test_proxy.ProxyError, 'HTTP 302'):
                api_test_proxy.fetch_document(
                    'http://docs.example.test:8080/openapi.json',
                    ['http://docs.example.test:8080'],
                )

        oversized = _Response(
            b'', [('Content-Type', 'application/json'),
                  ('Content-Length', str(api_test_proxy.MAX_DOCUMENT_BYTES + 1))])
        conn = _connection(oversized)
        with (patch.object(api_test_proxy.socket, 'getaddrinfo', return_value=[_address()]),
              patch.object(api_test_proxy, '_open_connection', return_value=conn)):
            with self.assertRaisesRegex(api_test_proxy.ProxyError, 'too large'):
                api_test_proxy.fetch_document(
                    'http://docs.example.test:8080/openapi.json',
                    ['http://docs.example.test:8080'],
                )
        self.assertEqual(oversized.read_calls, 0)

    def test_dangerous_headers_are_rejected_before_dns(self):
        with patch.object(api_test_proxy.socket, 'getaddrinfo') as resolve:
            with self.assertRaisesRegex(ValueError, 'controlled by the proxy'):
                api_test_proxy.send_request(
                    {'url': 'http://api.example.test:8080/', 'method': 'GET',
                     'headers': {'Transfer-Encoding': 'chunked'}},
                    ['http://api.example.test:8080'],
                )
        resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
