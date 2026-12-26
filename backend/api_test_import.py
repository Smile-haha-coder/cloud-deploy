"""Parse Swagger 2 and OpenAPI 3 without evaluating pages or loading remote refs."""
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from backend.api_test_proxy import fetch_document

MAX_DOC = 8 * 1024 * 1024
VERBS = ('get', 'put', 'post', 'delete', 'options', 'head', 'patch')


def _decode(text):
    if not isinstance(text, str) or len(text.encode('utf-8')) > MAX_DOC:
        raise ValueError('文档不能超过 8 MB')
    text = text.lstrip('\ufeff \r\n\t')
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if text.startswith('<') or not re.search(r'(?m)^(?:openapi|swagger)\s*:', text):
            return None
        import yaml

        class Loader(yaml.SafeLoader):
            depth = 0

            def compose_node(self, parent, index):
                if self.check_event(yaml.AliasEvent) or self.depth > 64:
                    raise ValueError('YAML 不支持别名或过深嵌套')
                self.depth += 1
                node = super().compose_node(parent, index)
                self.depth -= 1
                return node

        try:
            data = yaml.load(text, Loader=Loader)
            return json.loads(json.dumps(data, default=str))
        except yaml.YAMLError:
            raise ValueError('YAML 格式无效') from None


def _is_doc(doc):
    return isinstance(doc, dict) and (str(doc.get('swagger', '')) == '2.0'
            or str(doc.get('openapi', '')).startswith('3.')) and isinstance(doc.get('paths'), dict)


def _base(doc, url):
    parts = urlsplit(url)
    origin = f'{parts.scheme}://{parts.netloc}' if parts.netloc else ''
    if doc.get('swagger'):
        host = doc.get('host')
        if host:
            scheme = (doc.get('schemes') or [parts.scheme or 'https'])[0]
            origin = f'{scheme}://{host}'
        return (origin + str(doc.get('basePath') or '')).rstrip('/')
    server = (doc.get('servers') or [{}])[0]
    base = str(server.get('url') or origin)
    for name, item in (server.get('variables') or {}).items():
        base = base.replace('{'+name+'}', str(item.get('default', '')))
    return urljoin(url, base).rstrip('/')


def _string(value):
    if value is None:
        return ''
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _parse(doc, group, warnings):
    nodes = 0

    def resolve(obj):
        seen = set()
        while isinstance(obj, dict) and '$ref' in obj:
            ref = obj['$ref']
            if not isinstance(ref, str) or not ref.startswith('#/') or ref in seen or len(seen) > 30:
                warnings.add('外部或循环引用已跳过')
                return {}
            seen.add(ref)
            obj = doc
            for token in ref[2:].split('/'):
                obj = obj.get(token.replace('~1', '/').replace('~0', '~'), {}) if isinstance(obj, dict) else {}
        return obj if isinstance(obj, dict) else {}

    def example(schema, parents=()):
        nonlocal nodes
        nodes += 1
        if nodes > 100000:
            raise ValueError('文档展开过大，请选择单个分组')
        schema = resolve(schema)
        if len(parents) >= 12 or id(schema) in parents:
            return None
        parents += (id(schema),)
        for name in ('example', 'default'):
            if name in schema:
                return schema[name]
        if schema.get('enum'):
            return schema['enum'][0]
        for name in ('oneOf', 'anyOf'):
            if schema.get(name):
                return example(schema[name][0], parents)
        if schema.get('allOf') or schema.get('properties') or schema.get('type') == 'object':
            result = {}
            for item in schema.get('allOf') or []:
                part = example(item, parents)
                if isinstance(part, dict):
                    result.update(part)
            for key, item in (schema.get('properties') or {}).items():
                if not resolve(item).get('readOnly'):
                    result[key] = example(item, parents)
            return result
        if schema.get('type') == 'array':
            return [example(schema.get('items'), parents)]
        return {'integer': 0, 'number': 0, 'boolean': False}.get(str(schema.get('type')), '')

    def param(name, where, item, required):
        schema = resolve(item.get('schema') or item)
        kind = schema.get('type', 'string')
        if schema.get('format') == 'binary':
            kind = 'file'
        value = item.get('example')
        if value is None:
            value = example(schema) if any(k in schema for k in ('example', 'default', 'enum')) else ''
        return dict(name=name, required=bool(required), description=item.get('description', ''),
                    value=_string(value), type=kind, enum=schema.get('enum') or [], **{'in': where})

    for path, raw in doc['paths'].items():
        if not path.startswith('/') or path.startswith('//'):
            continue
        entry = resolve(raw)
        for verb in VERBS:
            if verb not in entry:
                continue
            op = resolve(entry[verb])
            params, content, body = [], '', ''
            fields = {}
            for item in (entry.get('parameters') or []) + (op.get('parameters') or []):
                item = resolve(item)
                if item.get('in') and item.get('name'):
                    fields[item['in'], item['name']] = item
            consumes = op.get('consumes') or doc.get('consumes') or []
            for (where, name), item in fields.items():
                if where == 'body':
                    content = (consumes or ['application/json'])[0]
                    body = example(item.get('schema'))
                else:
                    if where == 'formData':
                        content = (consumes or ['multipart/form-data'])[0]
                    params.append(param(name, where, item, where == 'path' or item.get('required')))
            media = resolve(op.get('requestBody')).get('content') or {}
            if media:
                content = 'application/json' if 'application/json' in media else next(iter(media))
                encoding = media[content]
                schema = resolve(encoding.get('schema'))
                if content in ('multipart/form-data', 'application/x-www-form-urlencoded'):
                    for name, item in (schema.get('properties') or {}).items():
                        params.append(param(name, 'formData', resolve(item), name in (schema.get('required') or [])))
                elif 'example' in encoding:
                    body = encoding['example']
                elif encoding.get('examples'):
                    body = resolve(next(iter(encoding['examples'].values()))).get('value', '')
                else:
                    body = example(schema)
            if not isinstance(body, str) or ('json' in content and body):
                body = json.dumps(body, ensure_ascii=False, indent=2)
            method = verb.upper()
            yield dict(id=f'{group}|{method} {path}', method=method, path=path,
                       summary=op.get('summary') or op.get('operationId') or path,
                       description=op.get('description') or '', tag=(op.get('tags') or ['未分组'])[0],
                       group=group, params=params, contentType=content, body=body)


def _documents(body, targets, warnings):
    url = (body.get('url') or '').strip()
    if body.get('text'):
        yield '', _decode(body['text']), url
        return
    origin = urlsplit(url)
    if origin.scheme not in ('http', 'https') or not origin.hostname:
        raise ValueError('请提供有效的 Swagger 地址或本地文件')
    fetched = {}
    budget = 0

    def read(address):
        nonlocal budget
        if address not in fetched:
            if len(fetched) >= 36:
                raise ValueError('分组过多，请单独指定分组')
            headers = body.get('headers') if urlsplit(address)[:2] == origin[:2] else None
            text = fetch_document(address, targets, headers=headers)
            budget += len(text.encode('utf-8'))
            if budget > 16 * 1024 * 1024:
                raise ValueError('分组文档总量超过 16 MB')
            fetched[address] = text
        return fetched[address]

    def links(data):
        if isinstance(data, dict):
            rows = data.get('urls') or [data]
        else:
            rows = data if isinstance(data, list) else []
        return [(str(x.get('name') or ''), x.get('url') or x.get('location'))
                for x in rows if isinstance(x, dict) and (x.get('url') or x.get('location'))]

    url = url.split('#', 1)[0]
    try:
        raw = read(url)
    except ValueError as exc:
        if ('HTTP 3' not in str(exc) or not re.search(
                r'/(?:swagger-ui(?:\.html|/.*)?|doc\.html)$', origin.path)):
            raise
        # Swagger UI commonly redirects to its index. Probe only known endpoints
        # on the original service, never follow an arbitrary Location header.
        raw = ''
    doc = _decode(raw)
    if _is_doc(doc):
        yield '', doc, url
        return
    rows = links(doc)
    config_address = url
    prefix = re.split(r'/(?:swagger-ui(?:\.html|/|$)|doc\.html)', origin.path)[0].rstrip('/')
    root = f'{origin.scheme}://{origin.netloc}{prefix}/'
    # Only inspect static configuration strings. Never run imported JavaScript.
    query = parse_qs(origin.query)
    candidates = [urljoin(url, item) for key in ('configUrl', 'url') for item in query.get(key, [])[:1]]
    candidates += [urljoin(url, item) for item in re.findall(
        r"""(?:configUrl|url)["']?\s*:\s*["']([^"'\s]+)["']""", raw) if 'petstore.swagger.io' not in item]
    candidates += [root + endpoint for endpoint in ('v3/api-docs/swagger-config', 'swagger-resources',
                                                    'swagger-ui/swagger-initializer.js', 'v3/api-docs', 'v2/api-docs')]
    attempts = 0
    while not rows and candidates and attempts < 10:
        attempts += 1
        address = candidates.pop(0)
        if address in fetched:
            continue
        try:
            raw = read(address)
            config = _decode(raw)
        except ValueError:
            continue
        if _is_doc(config):
            yield '', config, address
            return
        rows = links(config)
        if rows:
            config_address = address
        if not rows and address.endswith('.js'):
            candidates[:0] = [urljoin(url, item) for item in re.findall(
                r"""(?:configUrl|url)["']?\s*:\s*["']([^"'\s]+)["']""", raw) if 'petstore.swagger.io' not in item]
    if len(rows) > 30 and not body.get('group'):
        raise ValueError('超过 30 个分组，请指定分组名称')
    for name, location in rows:
        if body.get('group') and name != body['group']:
            continue
        fallback = None
        # Springfox returns locations such as /v2/api-docs?group=api. Its UI
        # prepends the application context (which may be a reverse-proxy prefix).
        # Standard URL joining would discard that prefix.
        source = urlsplit(config_address)
        if (source.path.endswith('/swagger-resources') and isinstance(location, str)
                and location.startswith('/') and not location.startswith('//')):
            context = source.path[:-len('/swagger-resources')].rstrip('/')
            if context and not (location == context or location.startswith(context + '/')):
                fallback = f'{source.scheme}://{source.netloc}{location}'
                location = context + location
            address = f'{source.scheme}://{source.netloc}{location}'
        else:
            address = urljoin(url, location)
        try:
            doc = _decode(read(address))
        except ValueError:
            doc = None
        # Some installations publish absolute root paths rather than paths
        # relative to the Springfox context. Keep supporting those locations.
        if not _is_doc(doc) and fallback:
            try:
                doc = _decode(read(fallback))
                if _is_doc(doc):
                    address = fallback
            except ValueError:
                doc = None
        if not _is_doc(doc):
            warnings.add(f'无法加载分组 {name or location}')
            continue
        yield name, doc, address


def import_document(body, targets):
    warnings, groups, operations = set(), [], []
    title, base = '', ''
    size = 0
    try:
        for group, doc, url in _documents(body, targets, warnings):
            if not _is_doc(doc):
                raise ValueError('文档应为 Swagger 2.0 或 OpenAPI 3.x')
            title = title or (doc.get('info') or {}).get('title') or '接口项目'
            current = _base(doc, url)
            if base and current != base:
                warnings.add('分组服务地址不同，请核对当前环境的 baseUrl')
            base = base or current
            if group:
                groups.append(group)
            for op in _parse(doc, group, warnings):
                size += len(json.dumps(op, ensure_ascii=False).encode('utf-8'))
                if size > 12 * 1024 * 1024:
                    raise ValueError('接口展开后超过 12 MB，请指定分组')
                operations.append(op)
    except (TypeError, AttributeError, IndexError, KeyError, RecursionError):
        raise ValueError('文档结构无效或嵌套过深') from None
    if not operations:
        raise ValueError('未发现接口，请核对分组、目标授权或直接填写文档 JSON 地址')
    return dict(title=title, baseUrl=base, groups=groups, operations=operations, warnings=sorted(warnings))
