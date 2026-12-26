"""Bounded service evidence derived only from an alert's cached observations."""
import re

from backend.alert_history import _encoded_size, _fields, container_matches_service


def _pick(row, aliases):
    if not isinstance(row, dict):
        return {}
    result = {}
    for key, names in aliases.items():
        for name in names.split():
            value = _fields(row, name)
            if name in value and value[name] != '':
                item = value[name]
                if key == 'error' and isinstance(item, str) and re.search(
                    r'(?i)password|passwd|token|secret|authorization|api[_-]?key|bearer|://[^ ]+@|[?&][a-z0-9_-]+=', item
                ):
                    item = '[REDACTED]'
                result[key] = item
                break
    return result


def build_service_evidence(hit):
    kind = hit.get('kind')
    if kind not in ('docker_service', 'swarm_restart'):
        return {}
    result = _fields(hit, 'kind service event value threshold status')
    current = (hit.get('_swarm_current') or {}) if kind == 'swarm_restart' else {}
    if not isinstance(current, dict):
        current = {}
    result.update(_fields(current, 'image replicas_text replicas_actual replicas_desired running_tasks update_state spec_version'))
    if kind == 'swarm_restart' and hit.get('_swarm_snapshot_at'):
        result['sampled_at'] = hit['_swarm_snapshot_at']
    task_aliases = {
        'id': 'id ID', 'name': 'name Name', 'node': 'node Node',
        'current': 'current CurrentState', 'desired': 'desired DesiredState',
        'error': 'error Error', 'image': 'image Image',
        'created_at': 'created_at CreatedAt', 'updated_at': 'updated_at UpdatedAt',
    }
    service_name = str(hit.get('service') or '')

    def belongs(row):
        if not isinstance(row, dict) or not service_name:
            return False
        task_service = str(row.get('service') or '')
        task_name = str(row.get('name') or row.get('Name') or '').lstrip(' _\\')
        return ((not task_service or task_service == service_name) and
                (not task_name or task_name.startswith(service_name + '.')))

    result['tasks'] = [_pick(row, task_aliases) for row in (current.get('tasks') or [])[:40]
                       if belongs(row)]
    nodes, containers = [], []
    service = service_name
    for node in (hit.get('_snapshot_nodes') or [])[:30]:
        if not isinstance(node, dict):
            continue
        identity = _fields(node, 'id region region_label node role sampled_at containers_at')
        stats = _fields(node.get('stats'), 'cpu mem mem_used mem_total disk_pct load1 cpu_iowait cpu_steal net_rx_rate net_tx_rate')
        if stats:
            identity['stats'] = stats
        nodes.append(identity)
        if service == '@docker' or (hit.get('rule') or {}).get('snapshot_docker') is False:
            continue
        raw_stats = node.get('container_stats') or []
        for container in (node.get('containers') or [])[:80]:
            if len(containers) >= 40:
                break
            if not isinstance(container, dict) or not container_matches_service(container, service):
                continue
            item = _pick(container, {
                'id': 'ID Id id', 'name': 'Names Name name', 'image': 'Image image',
                'status': 'Status status', 'state': 'State state', 'restarts': 'RestartCount restart_count restarts',
                'started_at': 'StartedAt started_at', 'error': 'Error error',
            })
            cid = str(item.get('id') or '').lower()
            name = str(item.get('name') or '').lstrip('/')
            for stat in raw_stats:
                if not isinstance(stat, dict):
                    continue
                sid = str(stat.get('ID') or stat.get('Container') or '').lower()
                sname = str(stat.get('Name') or '').lstrip('/')
                if ((cid and sid and (cid.startswith(sid) or sid.startswith(cid))) or (name and name == sname)):
                    item.update(_pick(stat, {'cpu': 'CPUPerc', 'mem': 'MemUsage', 'mem_pct': 'MemPerc',
                                             'net_io': 'NetIO', 'block_io': 'BlockIO', 'pids': 'PIDs'}))
                    break
            item.update(_fields(node, 'node role region containers_at'))
            containers.append(item)
            if len(containers) >= 40:
                break
    result['nodes'] = nodes
    result['containers'] = containers
    # Bound evidence before it is embedded in the larger machine snapshot.
    if _encoded_size(result) > 65536:
        result['details_trimmed'] = True
        for section in ('containers', 'tasks', 'nodes'):
            while result[section] and _encoded_size(result) > 65536:
                result[section].pop()
    return result


def filter_service_evidence(evidence, allowed_nodes, manager_allowed):
    """Restrict archived evidence to the same machine scope as the snapshot."""
    if not isinstance(evidence, dict):
        return {}, False
    allowed = {(str(node.get('region') or ''), str(node.get('role') or ''))
               for node in allowed_nodes if isinstance(node, dict)}
    out = dict(evidence)
    restricted = False
    for section in ('nodes', 'containers'):
        rows = evidence.get(section) or []
        kept = [row for row in rows if isinstance(row, dict) and
                (str(row.get('region') or ''), str(row.get('role') or '')) in allowed]
        restricted |= len(kept) != len(rows)
        out[section] = kept
    if evidence.get('kind') == 'swarm_restart' and not manager_allowed:
        for key in ('tasks', 'image', 'replicas_text', 'replicas_actual', 'replicas_desired',
                    'running_tasks', 'update_state', 'spec_version', 'sampled_at'):
            if key in out:
                restricted |= bool(out.pop(key))
    return out, restricted
