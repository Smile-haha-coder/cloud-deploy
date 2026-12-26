"""Restricted outbound HTTP support for the administrator API tester.

The module deliberately has no dependency on application state or routing.  A
caller must provide an exact, administrator-approved origin for every request.
"""
from __future__ import annotations

import base64
import codecs
import http.client
import ipaddress
import math
import re
import socket
import ssl
import threading
import time
from email.message import Message
from urllib.parse import urlsplit


MAX_TARGETS = 100
MAX_REQUEST_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 30.0
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_HEADER_COUNT = 64
MAX_HEADER_BYTES = 32 * 1024
MAX_HEADER_VALUE_BYTES = 8192
MAX_CONCURRENT_REQUESTS = 4
_REQUEST_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)

_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_BLOCKED_REQUEST_HEADERS = frozenset({
    'connection', 'content-length', 'expect', 'host', 'keep-alive', 'cookie', 'cookie2',
    'proxy-authenticate', 'proxy-authorization', 'proxy-connection',
    'te', 'trailer', 'transfer-encoding', 'upgrade',
})
_BLOCKED_METADATA_HOSTS = frozenset({
    'metadata',
    'metadata.google.internal',
    'metadata.azure.internal',
    'metadata.tencentyun.com',
    'instance-data',
    'localhost',
})
_BLOCKED_METADATA_IPS = frozenset({
    ipaddress.ip_address('100.100.100.200'),  # Alibaba Cloud metadata
    ipaddress.ip_address('168.63.129.16'),    # Azure platform virtual IP
    ipaddress.ip_address('fd00:ec2::254'),    # AWS IPv6 metadata endpoint
})


class ProxyError(ValueError):
    """A safe, user-displayable failure from validation or an upstream call."""


def _host_parts(host: str) -> tuple[str, str]:
    """Return (canonical host, unbracketed host) for an origin hostname."""
    if not isinstance(host, str) or not host:
        raise ValueError('origin host is required')
    if '%' in host or any(ord(char) < 33 or ord(char) == 127 for char in host):
        raise ValueError('origin host is invalid')
    host = host.rstrip('.')
    if not host or host.endswith('.'):
        raise ValueError('origin host is invalid')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if ':' in host:
            raise ValueError('IPv6 origins must use brackets') from None
        try:
            ascii_host = host.encode('idna').decode('ascii').lower()
        except (UnicodeError, ValueError):
            raise ValueError('origin host is invalid') from None
        if len(ascii_host) > 253 or not ascii_host:
            raise ValueError('origin host is invalid')
        labels = ascii_host.split('.')
        if any(not label or len(label) > 63 or not re.fullmatch(
                r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', label) for label in labels):
            raise ValueError('origin host is invalid')
        # Some resolver implementations accept abbreviated or integer IPv4
        # spellings.  Do not let those spellings sidestep literal IP checks.
        if re.fullmatch(r'[0-9.]+', ascii_host):
            raise ValueError('numeric origin host must be a canonical IP address')
        return ascii_host, ascii_host

    if address.version == 4:
        return str(address), str(address)
    canonical = address.compressed.lower()
    return f'[{canonical}]', canonical


def _parse_origin(value: str, *, allow_path: bool) -> tuple[str, str, int, str]:
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise ValueError('origin URL is invalid')
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('origin URL contains whitespace or control characters')
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ValueError('origin URL is invalid') from None
    scheme = parsed.scheme.lower()
    if scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('origin must use http:// or https:// and include a host')
    if parsed.username is not None or parsed.password is not None or '@' in parsed.netloc:
        raise ValueError('origin URL must not contain user information')
    if '%' in parsed.netloc:
        raise ValueError('encoded hosts and IPv6 zone identifiers are not allowed')
    if parsed.query or parsed.fragment or '?' in value or '#' in value:
        raise ValueError('origin URL must not contain a query or fragment')
    if not allow_path and parsed.path not in ('', '/'):
        raise ValueError('targets must be exact origins without a path')
    if allow_path and parsed.path and not parsed.path.startswith('/'):
        raise ValueError('request URL path is invalid')

    authority = parsed.netloc
    if (authority.endswith(']') or ':' not in authority) and parsed.hostname:
        # Swagger servers and URL.toString() omit the default HTTP(S) port.
        return _parse_origin(f'{scheme}://{authority}:' + ('443' if scheme == 'https' else '80'),
                             allow_path=False)
    if authority.startswith('['):
        close = authority.find(']')
        if close < 0 or authority[close + 1:close + 2] != ':':
            raise ValueError('origin must include an explicit port')
        port_text = authority[close + 2:]
        if not port_text.isdigit():
            raise ValueError('origin port is invalid')
    else:
        if authority.count(':') != 1:
            raise ValueError('origin must include an explicit port')
        _, port_text = authority.rsplit(':', 1)
        if not port_text.isdigit():
            raise ValueError('origin port is invalid')
    try:
        port = int(port_text, 10)
        parsed_port = parsed.port
    except (ValueError, OverflowError):
        raise ValueError('origin port is invalid') from None
    if not 1 <= port <= 65535 or parsed_port != port:
        raise ValueError('origin port must be between 1 and 65535')

    try:
        canonical_host, connect_host = _host_parts(parsed.hostname or '')
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    try:
        literal = ipaddress.ip_address(connect_host)
    except ValueError:
        literal = None
    if literal is not None:
        _validate_address(literal)
    elif (connect_host.lower() in _BLOCKED_METADATA_HOSTS
          or connect_host.lower().endswith(('.metadata.google.internal', '.localhost'))):
        raise ValueError('metadata service targets are not allowed')

    origin = f'{scheme}://{canonical_host}:{port}'
    return origin, connect_host, port, scheme


def normalize_targets(items) -> list[str]:
    """Validate and canonicalize an allowlist of exact HTTP(S) origins.

    RFC1918 IPv4 and ULA IPv6 origins are allowed when explicitly listed.
    Loopback, link-local, metadata, multicast, unspecified and reserved
    addresses are always rejected, both here and after DNS resolution.
    """
    if not isinstance(items, (list, tuple)) or len(items) > MAX_TARGETS:
        raise ValueError(f'targets must be a list of at most {MAX_TARGETS} origins')
    normalized = []
    seen = set()
    for item in items:
        origin, _, _, _ = _parse_origin(item, allow_path=False)
        if origin not in seen:
            normalized.append(origin)
            seen.add(origin)
    return normalized


def _validate_address(address: ipaddress._BaseAddress) -> None:
    if getattr(address, 'ipv4_mapped', None) is not None:
        address = address.ipv4_mapped
    if (address in _BLOCKED_METADATA_IPS or address.is_loopback or address.is_link_local
            or address.is_unspecified or address.is_multicast or address.is_reserved):
        raise ValueError('target resolves to a prohibited address')
    if not (address.is_private or address.is_global):
        raise ValueError('target resolves to an unsupported address range')


def _parse_request_url(url: str) -> tuple[str, str, int, str, str]:
    if not isinstance(url, str) or len(url) > 8192:
        raise ValueError('request URL is invalid')
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError('request URL contains whitespace or control characters')
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise ValueError('request URL is invalid') from None
    if parsed.fragment:
        raise ValueError('request URL must not contain a fragment')
    origin, host, port, scheme = _parse_origin(
        f'{parsed.scheme}://{parsed.netloc}', allow_path=False)
    path = parsed.path or '/'
    if '\\' in path + parsed.query or any(ord(char) > 126 for char in path + parsed.query):
        raise ValueError('request URL path and query must be ASCII and percent-encoded')
    request_target = path + (('?' + parsed.query) if parsed.query else '')
    if not request_target.startswith('/'):
        raise ValueError('request URL path is invalid')
    return origin, host, port, scheme, request_target


def _validated_headers(headers) -> dict[str, str]:
    if headers is None:
        return {}
    if not isinstance(headers, dict) or len(headers) > MAX_HEADER_COUNT:
        raise ValueError('headers must be an object with at most 64 entries')
    result = {}
    total = 0
    for name, value in headers.items():
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            raise ValueError('request header name is invalid')
        if name.lower() in _BLOCKED_REQUEST_HEADERS:
            raise ValueError(f'request header {name} is controlled by the proxy')
        if not isinstance(value, str):
            raise ValueError(f'request header {name} must be text')
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError(f'request header {name} contains a control character')
        value_bytes = value.encode('utf-8')
        if len(value_bytes) > MAX_HEADER_VALUE_BYTES:
            raise ValueError(f'request header {name} is too large')
        total += len(name.encode('ascii')) + len(value_bytes)
        if total > MAX_HEADER_BYTES:
            raise ValueError('request headers are too large')
        result[name] = value
    return result


def _request_body(body: dict) -> bytes:
    if 'bodyBase64' in body:
        encoded = body['bodyBase64']
        if not isinstance(encoded, str) or len(encoded) > ((MAX_REQUEST_BYTES + 2) // 3) * 4 + 8:
            raise ValueError('bodyBase64 is invalid or too large')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, base64.binascii.Error):
            raise ValueError('bodyBase64 must contain valid base64') from None
    else:
        value = body.get('body', '')
        if not isinstance(value, str):
            raise ValueError('body must be text')
        raw = value.encode('utf-8')
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError('request body is too large')
    return raw


def _request_options(body: dict) -> tuple[str, str, dict[str, str], bytes, float]:
    if not isinstance(body, dict):
        raise ValueError('request body must be an object')
    origin, host, port, scheme, path = _parse_request_url(body.get('url'))
    method = body.get('method', 'GET')
    if not isinstance(method, str) or method not in {
            'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}:
        raise ValueError('method must be GET, POST, PUT, PATCH, DELETE, HEAD or OPTIONS')
    headers = _validated_headers(body.get('headers', {}))
    request_body = _request_body(body)
    if 'timeout' in body:
        timeout = body['timeout']
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError('timeout must be a number of seconds')
        timeout = float(timeout)
        if not math.isfinite(timeout) or not 0.1 <= timeout <= MAX_TIMEOUT_SECONDS:
            raise ValueError(f'timeout must be between 0.1 and {MAX_TIMEOUT_SECONDS:g} seconds')
    else:
        timeout = DEFAULT_TIMEOUT_SECONDS
    return origin, f'{scheme}://{host}:{port}{path}', headers, request_body, timeout


def _resolve_address(host: str, port: int):
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise ProxyError('target name could not be resolved') from None
    allowed = []
    seen = set()
    for info in infos:
        family, socktype, proto, _, sockaddr = info
        try:
            address = ipaddress.ip_address(sockaddr[0])
            _validate_address(address)
        except ValueError:
            raise ProxyError('target resolves to a prohibited address') from None
        key = (family, socktype, proto, sockaddr)
        if key not in seen:
            allowed.append(info)
            seen.add(key)
    if not allowed:
        raise ProxyError('target name did not resolve to a usable address')
    return allowed[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP connection that uses one already-validated DNS answer."""

    def __init__(self, host, port, address_info, timeout):
        super().__init__(host, port, timeout=timeout)
        self._address_info = address_info

    def _raw_socket(self):
        family, socktype, proto, _, sockaddr = self._address_info
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(self.timeout)
            sock.connect(sockaddr)
            return sock
        except BaseException:
            sock.close()
            raise

    def connect(self):
        self.sock = self._raw_socket()


class _PinnedHTTPSConnection(_PinnedHTTPConnection):
    """HTTPS connection pinned to an IP while validating the original host."""

    default_port = 443

    def __init__(self, host, port, address_info, timeout):
        super().__init__(host, port, address_info, timeout)
        self._context = ssl.create_default_context()

    def connect(self):
        raw = self._raw_socket()
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _open_connection(host, port, address_info, scheme, timeout):
    if scheme == 'https':
        return _PinnedHTTPSConnection(host, port, address_info, timeout)
    return _PinnedHTTPConnection(host, port, address_info, timeout)


def _content_length(headers, limit):
    values = [value.strip() for name, value in headers if name.lower() == 'content-length']
    if not values:
        return
    if any(not value.isdigit() for value in values) or len(set(values)) != 1:
        raise ProxyError('upstream returned an invalid content length')
    if int(values[0]) > limit:
        raise ProxyError('upstream response is too large')


def _remaining(deadline, connection):
    value = deadline - time.monotonic()
    if value <= 0:
        raise ProxyError('upstream request timed out')
    sock = getattr(connection, 'sock', None)
    if sock is not None:
        sock.settimeout(value)
    return value


def _perform_request(body, targets, *, max_response_bytes=MAX_RESPONSE_BYTES):
    origin, _, headers, request_body, timeout = _request_options(body)
    allowed_origins = set(normalize_targets(targets))
    request_origin, host, port, scheme, request_target = _parse_request_url(body['url'])
    if request_origin not in allowed_origins:
        raise ProxyError('request origin is not in the administrator target allowlist')

    started = time.monotonic()
    if not _REQUEST_SLOTS.acquire(timeout=min(timeout, 1.0)):
        raise ProxyError('proxy is busy; try the request again')
    connection = None
    try:
        deadline = started + timeout
        address_info = _resolve_address(host, port)
        connection = _open_connection(host, port, address_info, scheme,
                                      max(0.1, deadline - time.monotonic()))
        _remaining(deadline, connection)
        connection.connect()
        _remaining(deadline, connection)
        outgoing = dict(headers)
        outgoing.setdefault('Accept-Encoding', 'identity')
        outgoing['Connection'] = 'close'
        outgoing['Content-Length'] = str(len(request_body))
        connection.request(body.get('method', 'GET'), request_target,
                           body=request_body, headers=outgoing)
        _remaining(deadline, connection)
        response = connection.getresponse()
        response_headers = response.getheaders()
        _content_length(response_headers, max_response_bytes)
        chunks = []
        size = 0
        while True:
            _remaining(deadline, connection)
            block = response.read1(min(64 * 1024, max_response_bytes - size + 1))
            if not block:
                break
            size += len(block)
            if size > max_response_bytes:
                raise ProxyError('upstream response is too large')
            chunks.append(block)
        _remaining(deadline, connection)
        return {
            'status': int(response.status),
            'statusText': str(response.reason or ''),
            'headers': response_headers,
            'raw_body': b''.join(chunks),
            'durationMs': max(0, int((time.monotonic() - started) * 1000)),
        }
    except ProxyError:
        raise
    except (socket.timeout, TimeoutError):
        raise ProxyError('upstream request timed out') from None
    except ssl.SSLCertVerificationError:
        raise ProxyError('upstream TLS certificate verification failed') from None
    except ssl.SSLError:
        raise ProxyError('upstream TLS connection failed') from None
    except (http.client.HTTPException, OSError, ValueError):
        raise ProxyError('upstream request failed') from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
        _REQUEST_SLOTS.release()


def _header_dict(headers) -> dict[str, str]:
    result = {}
    names = {}
    for name, value in headers:
        key = str(name)
        folded = key.lower()
        if folded in names:
            existing = names[folded]
            result[existing] = result[existing] + ', ' + str(value)
        else:
            names[folded] = key
            result[key] = str(value)
    return result


def _media_type(content_type: str) -> str:
    if not content_type or not content_type.strip():
        return ''
    message = Message()
    message['content-type'] = content_type or ''
    return (message.get_content_type() or '').lower()


def _is_text_media_type(content_type: str) -> bool:
    media_type = _media_type(content_type)
    return (media_type.startswith('text/') or media_type in {
        'application/json', 'application/x-json', 'application/xml',
        'application/xhtml+xml', 'application/javascript', 'application/x-javascript',
        'application/ecmascript', 'text/ecmascript', 'application/yaml',
        'application/x-yaml', 'text/yaml', 'text/x-yaml',
        'application/x-www-form-urlencoded',
    } or media_type.endswith(('+json', '+xml')))


def _charset(content_type: str) -> str:
    message = Message()
    message['content-type'] = content_type or ''
    return message.get_content_charset() or 'utf-8'


def _as_text(raw: bytes, content_type: str) -> str:
    try:
        encoding = codecs.lookup(_charset(content_type)).name
    except LookupError:
        encoding = 'utf-8'
    return raw.decode(encoding, errors='replace')


def send_request(body, targets) -> dict:
    """Send one bounded HTTP(S) request to an approved exact origin."""
    result = _perform_request(body, targets)
    response_headers = _header_dict(result['headers'])
    content_type = next((value for name, value in result['headers']
                         if name.lower() == 'content-type'), '')
    content_encoding = next((value.lower() for name, value in result['headers']
                             if name.lower() == 'content-encoding'), 'identity')
    raw = result.pop('raw_body')
    if content_encoding not in ('', 'identity'):
        is_text = False
    else:
        is_text = _is_text_media_type(content_type)
        if not content_type and b'\0' not in raw:
            try:
                raw.decode('utf-8')
                is_text = True
            except UnicodeDecodeError:
                pass
    output = {
        'status': result['status'],
        'statusText': result['statusText'],
        'headers': response_headers,
        'body': _as_text(raw, content_type) if is_text else '',
        'durationMs': result['durationMs'],
        'size': len(raw),
    }
    if not is_text:
        output['binary'] = True
        output['bodyBase64'] = base64.b64encode(raw).decode('ascii')
    return output


_DOCUMENT_TYPES = frozenset({
    'application/json', 'application/x-json', 'text/json',
    'text/html', 'application/xhtml+xml',
    'application/yaml', 'application/x-yaml', 'text/yaml', 'text/x-yaml',
    'application/javascript', 'application/x-javascript', 'text/javascript',
    'application/ecmascript', 'text/ecmascript', 'text/plain',
})


def fetch_document(url, targets, headers=None) -> str:
    """Fetch a small, read-only JSON/HTML/YAML/JavaScript document."""
    body = {'url': url, 'method': 'GET', 'headers': headers or {},
            'timeout': DEFAULT_TIMEOUT_SECONDS}
    result = _perform_request(body, targets, max_response_bytes=MAX_DOCUMENT_BYTES)
    if not 200 <= result['status'] < 300:
        raise ProxyError(f'document request returned HTTP {result["status"]}')
    content_type = next((value for name, value in result['headers']
                         if name.lower() == 'content-type'), '')
    media_type = _media_type(content_type)
    if media_type not in _DOCUMENT_TYPES and not media_type.endswith('+json'):
        raise ProxyError('document content type is not supported')
    content_encoding = next((value.lower() for name, value in result['headers']
                             if name.lower() == 'content-encoding'), 'identity')
    if content_encoding not in ('', 'identity'):
        raise ProxyError('compressed document responses are not supported')
    try:
        return _as_text(result['raw_body'], content_type)
    except (LookupError, UnicodeError):
        raise ProxyError('document could not be decoded as text') from None

