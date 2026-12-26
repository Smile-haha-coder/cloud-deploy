#!/usr/bin/env python3
"""Generate the PowerDesigner XML PDM from the checked-in MySQL DDL.

PowerDesigner 16.5's bundled DBMS definition is MySQL 5.0. The DDL is the
authoritative MySQL 8 definition, including checks and ON UPDATE expressions.
"""
import argparse
import re
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if not __package__:
    sys.path.insert(0, str(ROOT.parent))
from database.operational_schema import OPERATIONS_DDL, SCHEMA_MODULES

NS = {'a': 'attribute', 'c': 'collection', 'o': 'object'}
TABLE_SQL = re.compile(r"CREATE TABLE IF NOT EXISTS\s+(\w+)\s*\((.*?)\n\) ENGINE=.*?COMMENT='([^']*)';", re.S)
for prefix, uri in NS.items():
    ET.register_namespace(prefix, uri)


def tag(prefix, name):
    return '{%s}%s' % (NS[prefix], name)


def attr(parent, name, text):
    ET.SubElement(parent, tag('a', name)).text = str(text)


def collection(parent, name):
    return ET.SubElement(parent, tag('c', name))


class Ids:
    def __init__(self):
        self.value = 0

    def new(self):
        self.value += 1
        return 'o' + str(self.value)


def entity(parent, kind, ids, name=None, code=None):
    node = ET.SubElement(parent, tag('o', kind), {'Id': ids.new()})
    attr(node, 'ObjectID', str(uuid.uuid4()).upper())
    if name is not None:
        attr(node, 'Name', name)
    if code is not None:
        attr(node, 'Code', code)
    return node


def reference(parent, kind, identifier):
    ET.SubElement(parent, tag('o', kind), {'Ref': identifier})


def parse_ddl(text):
    tables = []
    for match in TABLE_SQL.finditer(text):
        name, body, comment = match.groups()
        columns, primary, indexes, checks = [], [], [], []
        for line in body.splitlines():
            line = line.strip().rstrip(',')
            if not line:
                continue
            col = re.match(r'([a-z]\w*)\s+([A-Z]+(?:\(\d+\))?(?:\s+UNSIGNED)?)(.*)', line)
            if col:
                code, dtype, rest = col.groups()
                default = re.search(r"\bDEFAULT\s+(CURRENT_TIMESTAMP\(6\)|'[^']*'|NULL|\d+)", rest)
                label = re.search(r"\bCOMMENT\s+'([^']*)'", rest)
                columns.append(dict(code=code, dtype=dtype, mandatory='NOT NULL' in rest,
                                    identity='AUTO_INCREMENT' in rest,
                                    default=default.group(1) if default else '',
                                    comment=label.group(1) if label else ''))
                if 'PRIMARY KEY' in rest:
                    primary.append(code)
            elif line.startswith('PRIMARY KEY'):
                primary.extend(part.strip() for part in re.search(r'\(([^)]*)\)', line).group(1).split(','))
            elif line.startswith(('KEY ', 'UNIQUE KEY ')):
                idx = re.match(r'(UNIQUE )?KEY\s+(\w+)\s*\(([^)]*)\)', line)
                indexes.append((idx.group(2), [p.strip() for p in idx.group(3).split(',')], bool(idx.group(1))))
            elif line.startswith(('CONSTRAINT ', 'FOREIGN KEY ')):
                checks.append(line)
        tables.append((name, comment, columns, primary, indexes, checks))
    if not tables:
        raise ValueError('DDL 中未找到数据表')
    return tables


def sync_ddl():
    path = ROOT / 'mysql_ddl.sql'
    text = path.read_text(encoding='utf-8')
    tables = {match.group(1): match.group() for match in TABLE_SQL.finditer(text)}
    tables.update(OPERATIONS_DDL)
    listed = [table for _, names in SCHEMA_MODULES.values() for table in names]
    if len(listed) != len(set(listed)) or set(listed) != set(tables):
        raise ValueError('模块定义与 DDL 表不一致')
    modules = ['-- ' + label + '\n\n' + '\n\n'.join(tables[name] for name in names)
               for label, names in SCHEMA_MODULES.values()]
    header = "-- CloudDeploy Pro MySQL 8.0.11+ 全量建表脚本。\nSET NAMES utf8mb4;\nSET time_zone = '+00:00';\n\n"
    path.write_text(header + '\n\n'.join(modules) + '\n', encoding='utf-8')


def table_symbol(symbols, ids, table_id, index):
    symbol = ET.SubElement(symbols, tag('o', 'TableSymbol'), {'Id': ids.new()})
    x, y = (index % 3) * 16000, (index // 3) * 13000
    attr(symbol, 'Rect', f'(({x},{y}), ({x + 13500},{y + 10500}))')
    reference(collection(symbol, 'Object'), 'Table', table_id)


def generate():
    tables = parse_ddl((ROOT / 'mysql_ddl.sql').read_text(encoding='utf-8'))
    ids = Ids()
    root = ET.Element('Model')
    wrapper = ET.SubElement(root, tag('o', 'RootObject'), {'Id': ids.new()})
    model = entity(collection(wrapper, 'Children'), 'Model', ids, 'CloudDeploy Pro', 'CLOUDDEPLOY_PRO')
    model_guid = model.find(tag('a', 'ObjectID')).text
    attr(model, 'Comment', 'MySQL 8 DDL 为权威定义；打开后可在较新 PowerDesigner 中切换到 MySQL 8 DBMS。')
    dbms = entity(collection(model, 'DBMS'), 'Shortcut', ids, 'MySQL 5.0', 'MYSQL50')
    attr(dbms, 'TargetStereotype', '')
    attr(dbms, 'TargetID', 'F4F16ECD-F2F1-4006-AF6F-638D5C65F35E')
    attr(dbms, 'TargetClassID', '4BA9F647-DAB1-11D1-9944-006097355D9B')
    diagrams = collection(model, 'PhysicalDiagrams')
    diagram = entity(diagrams, 'PhysicalDiagram', ids,
                     'CloudDeploy 数据模型', 'CLOUDDEPLOY_DIAGRAM')
    symbols = collection(diagram, 'Symbols')
    reference(collection(model, 'DefaultDiagram'), 'PhysicalDiagram', diagram.attrib['Id'])
    table_nodes = collection(model, 'Tables')
    objects = {}
    for index, (name, comment, columns, primary, indexes, checks) in enumerate(tables):
        table = entity(table_nodes, 'Table', ids, comment or name, name)
        details = comment + ('\n' + '\n'.join(checks) if checks else '')
        attr(table, 'Comment', details)
        table_symbol(symbols, ids, table.attrib['Id'], index)
        col_nodes, col_ids = collection(table, 'Columns'), {}
        for col in columns:
            node = entity(col_nodes, 'Column', ids, col['code'], col['code'])
            col_ids[col['code']] = node.attrib['Id']
            if col['comment']:
                attr(node, 'Comment', col['comment'])
            if col['default']:
                attr(node, 'DefaultValue', col['default'])
            attr(node, 'DataType', col['dtype'])
            length = re.search(r'\((\d+)\)', col['dtype'])
            if length:
                attr(node, 'Length', length.group(1))
            if col['identity']:
                attr(node, 'Identity', 1)
            if col['mandatory']:
                attr(node, 'Mandatory', 1)
        if primary:
            key = entity(collection(table, 'Keys'), 'Key', ids, 'PK_' + name, 'PK_' + name)
            key_columns = collection(key, 'Key.Columns')
            for code in primary:
                reference(key_columns, 'Column', col_ids[code])
        if indexes:
            index_nodes = collection(table, 'Indexes')
            for code, names, unique in indexes:
                node = entity(index_nodes, 'Index', ids, code, code)
                if unique:
                    attr(node, 'Unique', 1)
                index_columns = collection(node, 'IndexColumns')
                for colname in names:
                    ic = entity(index_columns, 'IndexColumn', ids)
                    reference(collection(ic, 'Column'), 'Column', col_ids[colname])
        if primary:
            reference(collection(table, 'PrimaryKey'), 'Key', key.attrib['Id'])
            objects[name] = (table.attrib['Id'], key.attrib['Id'], col_ids)
    for code, (label, names) in SCHEMA_MODULES.items():
        module = entity(diagrams, 'PhysicalDiagram', ids, label, code)
        module_symbols = collection(module, 'Symbols')
        for index, name in enumerate(names):
            table_symbol(module_symbols, ids, objects[name][0], index)
    relations = []
    for child, _, _, _, _, constraints in tables:
        for constraint in constraints:
            match = re.match(r'FOREIGN KEY\s+\(([^)]+)\) REFERENCES\s+(\w+)\s+\(([^)]+)\)', constraint)
            if match:
                child_fields, parent, parent_fields = match.groups()
                relations.append((child, parent, child_fields.split(','), parent_fields.split(',')))
    if relations:
        refs = collection(model, 'References')
        for child, parent, child_fields, parent_fields in relations:
            parent_id, key_id, parent_columns = objects[parent]
            child_id, _, child_columns = objects[child]
            code = 'FK_' + child + '_' + '_'.join(col.strip() for col in child_fields)
            relation = entity(refs, 'Reference', ids, code, code)
            reference(collection(relation, 'ParentTable'), 'Table', parent_id)
            reference(collection(relation, 'ChildTable'), 'Table', child_id)
            reference(collection(relation, 'ParentKey'), 'Key', key_id)
            joins = collection(relation, 'Joins')
            for child_col, parent_col in zip(child_fields, parent_fields):
                join = entity(joins, 'ReferenceJoin', ids)
                reference(collection(join, 'Object1'), 'Column', parent_columns[parent_col.strip()])
                reference(collection(join, 'Object2'), 'Column', child_columns[child_col.strip()])
    target = entity(collection(model, 'TargetModels'), 'TargetModel', ids, 'MySQL 5.0', 'MYSQL50')
    attr(target, 'TargetModelURL', 'file:///%_DBMS%/mysql50.xdb')
    attr(target, 'TargetModelID', 'F4F16ECD-F2F1-4006-AF6F-638D5C65F35E')
    attr(target, 'TargetModelClassID', '4BA9F647-DAB1-11D1-9944-006097355D9B')
    reference(collection(target, 'SessionShortcuts'), 'Shortcut', dbms.attrib['Id'])
    ET.indent(root, space='  ')
    pi = ('<?xml version="1.0" encoding="UTF-8"?>\n'
          f'<?PowerDesigner AppLocale="UTF16" ID="{{{model_guid}}}" Name="CloudDeploy Pro" '
          f'Objects="{ids.value}" Symbols="{2 * len(tables)}" Target="MySQL 5.0" '
          'Type="{CDE44E21-9669-11D1-9914-006097355D9B}" '
          'signature="PDM_DATA_MODEL_XML" version="16.5.0.3982"?>\n')
    output = ROOT / 'clouddeploy_mysql.pdm'
    output.write_text(pi + ET.tostring(root, encoding='unicode') + '\n', encoding='utf-8')
    print(f'Generated {output.name}: {len(tables)} tables')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sync-ddl', action='store_true', help='按模块刷新 MySQL DDL 后生成模型')
    if parser.parse_args().sync_ddl:
        sync_ddl()
    generate()
