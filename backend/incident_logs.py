"""Bounded incident capture. Only scheduler events can enqueue work."""

import json
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.fernet import Fernet

LOG = logging.getLogger(__name__)
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="incident")
_lock = threading.Lock()
_busy = set()
_next_cleanup = 0


def policy(rule):
    raw = rule.get("incident_logs")
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return None
    if rule.get("type") not in ("docker_service", "swarm_restart"):
        return None
    return (
        raw.get("minutes")
        if type(raw.get("minutes")) is int and raw["minutes"] in (1, 3, 5)
        else 5,
        raw.get("days")
        if type(raw.get("days")) is int and raw["days"] in (1, 3, 7)
        else 7,
    )


def root():
    from main import CONF_DIR

    return Path(CONF_DIR) / "incident-logs"


def cipher(create=False):
    path = root().parent / "keys" / ".incident.key"
    with _lock:
        if create and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with os.fdopen(
                    os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
                ) as f:
                    f.write(Fernet.generate_key())
            except FileExistsError:
                pass
        return Fernet(path.read_bytes())


def save(data):
    folder = root()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = cipher(True).encrypt(json.dumps(data, ensure_ascii=False).encode())
    tmp = folder / (data["id"] + ".tmp")
    tmp.write_bytes(token)
    tmp.replace(tmp.with_suffix(".bin"))


def purge():
    global _next_cleanup
    now = time.time()
    if now < _next_cleanup:
        return
    _next_cleanup = now + 3600
    for file in root().glob("*.*"):
        if (
            re.fullmatch(r"\d{10}-[0-9a-f]{32}\.(bin|tmp)", file.name)
            and int(file.name[:10]) <= now
        ):
            file.unlink(missing_ok=True)


def read(key, owner, can_access):
    if not re.fullmatch(r"\d{10}-[0-9a-f]{32}", key):
        return {"message": "没有可用归档"}
    if int(key[:10]) <= time.time():
        return {"message": "归档已到期"}
    try:
        doc = json.loads(cipher().decrypt((root() / (key + ".bin")).read_bytes()))
    except Exception:
        return {"message": "归档不可用，请检查归档目录和密钥"}
    if doc["id"] != key or doc["owner"] != owner:
        return {"message": "无权查看该归档"}
    allowed = [n for n in doc["nodes"] if can_access(n)]
    if not allowed:
        return {"message": "当前账号无权查看该机器的日志，或机器已移除"}
    return {
        "nodes": allowed,
        "expires": doc["expires"],
        "message": doc.get("message", ""),
        "analysis": doc.get("analysis", "")
        if len(allowed) == len(doc["nodes"])
        else "",
    }


def analyze(nodes):
    """Local extension point. No uploads or external API calls."""
    if any("OOMKilled=true" in line for n in nodes for line in n.get("lines", [])):
        return "Docker 标记了 OOM 终止。请对照容器内存限额、主机内存曲线和重启前的负载，不能仅据此判断内存泄漏。"
    return ""


def _capture(pool, doc, node, minutes, service):
    try:
        result = pool.collect_incident(node["region"], node["role"], service, minutes)
        lines = result.get("lines") or []
        node["lines"] = [str(x)[:600] for x in lines[:200]]
        node["message"] = str(result.get("message") or "")[:160]
        doc["analysis"] = analyze(doc["nodes"])
    except Exception:
        node["message"] = "机器池连接不可用、权限不足或采集超时，未补采"
    finally:
        with _lock:
            _busy.discard((node["region"], node["role"]))
        try:
            save(doc)
        except Exception:
            LOG.warning("Incident archive write failed for %s", doc["id"])


def start(pool, owner, hit, options):
    minutes, days = options
    expires = int(time.time()) + days * 86400
    key = str(expires) + "-" + uuid.uuid4().hex
    targets = [
        {
            "region": n["region"],
            "role": n["role"],
            "id": n.get("id"),
            "message": "等待采集",
            "lines": [],
        }
        for n in hit.get("_snapshot_nodes") or []
        if n.get("region") and n.get("role")
    ]
    if not targets:
        return ""
    doc = {"id": key, "owner": owner, "expires": expires, "nodes": targets}
    service = str(hit.get("service") or "")
    # MachinePool.collect_docker_incident uses the same five-minute collector.
    cached = {(row.get("region"), row.get("role")): row
              for row in hit.get("_docker_diagnostics") or []
              if minutes == 5 and isinstance(row, dict) and isinstance(row.get("lines"), list)}
    jobs = []
    for n in targets:
        pair = n["region"], n["role"]
        if pair in cached:
            result = cached[pair]
            n["lines"] = [str(line)[:600] for line in result["lines"][:200]]
            n["message"] = str(result.get("message") or "")[:160]
            continue
        with _lock:
            if not pool or service == "@docker":
                n["message"] = "未取得可用的容器采集通道"
            elif pair in _busy or len(_busy) >= 2:
                n["message"] = "采集并发已满，已跳过以保护心跳"
            else:
                _busy.add(pair)
                jobs.append(n)
    try:
        doc["analysis"] = analyze(targets)
        save(doc)
        if jobs:
            _workers.submit(_run, pool, doc, jobs, minutes, service)
    except Exception:
        with _lock:
            for n in jobs:
                _busy.discard((n["region"], n["role"]))
        LOG.warning("Incident archive unavailable")
        return ""
    return key


def _run(pool, doc, jobs, minutes, service):
    for n in jobs:
        _capture(pool, doc, n, minutes, service)


def collector(service, minutes):
    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", service
    ) or minutes not in (1, 3, 5):
        raise ValueError("invalid incident target")
    return "service=%r\nseconds=%d\n" % (service, minutes * 60) + SCRIPT


# Static, stdin-only collector. Never ask dockerd to stream or decompress logs.
SCRIPT = r"""
import os, json, time, re, stat, signal, subprocess, datetime
signal.alarm(4)
lines = []
def finish(msg):
    print(json.dumps(dict(lines=lines, message=msg), ensure_ascii=False))
    raise SystemExit
def cmd(args):
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        try:
            output=child.stdout.read(8193)
            if len(output)>8192:
                raise ValueError('oversize')
            if child.wait(timeout=1):
                raise subprocess.CalledProcessError(child.returncode,args)
            return output.decode().strip()
        finally:
            if child.poll() is None:
                child.kill()
fmt = '{{.Id}}|{{.State.Status}}|{{.State.ExitCode}}|{{.State.OOMKilled}}|{{.RestartCount}}|{{.HostConfig.LogConfig.Type}}|{{.LogPath}}'
try:
    try:
        raw = cmd(['docker','inspect','--type','container','--format',fmt,service])
    except subprocess.CalledProcessError:
        cid = ''
        for label in ('com.docker.swarm.service.name=', 'com.docker.compose.service='):
            cid = cmd(['docker','ps','-a','--limit','1','--filter','label='+label+service,'--format','{{.ID}}'])
            if cid:
                break
        if not re.fullmatch('[a-f0-9]{12,64}', cid):
            finish('本机没有匹配的容器，可能已被替换')
        raw = cmd(['docker','inspect','--type','container','--format',fmt,cid])
    cid,status,code,oom,count,driver,path = raw.split('|')
    if not re.fullmatch('[a-f0-9]{64}',cid):
        finish('容器标识无效')
    lines.append('Docker   '+cid[:12]+'  '+status+'  exitCode='+code+'  OOMKilled='+oom+'  restarts='+count)
    if driver!='json-file' or not path.endswith('/containers/'+cid+'/'+cid+'-json.log'):
        finish('当前日志驱动不支持受限尾读，仅保存退出状态')
    cutoff=time.time()-seconds
    try:
        kernel=cmd(['journalctl','-k','--no-pager','-o','short-iso','--since','-'+str(seconds)+' seconds','-n','30'])
        for line in kernel.splitlines():
            if cid in line and re.search(r'oom|out of memory',line,re.I):
                lines.append('内核   '+line[:19]+'  OOM 事件关联 '+cid[:12])
    except Exception:
        pass
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            finish('跳过非普通文件')
        offset=max(0,os.fstat(f.fileno()).st_size-240*1024)
        f.seek(offset)
        rows=f.read(240*1024).splitlines()[int(offset>0):]
    # Output only diagnostic tokens, not raw payloads, URLs, secrets or request bodies.
    tokens=re.compile(r'\b(?:[A-Za-z_$][\w$]{0,63}(?:Exception|Error)|Exception|(?-i:ERROR)(?!\s*[=:])|WARN(?:ING)?|FATAL|panic|OOM|timeout|timed out|killed|out of memory|connection refused|no space left on device|GC pause|segmentation fault|permission denied|too many open files|broken pipe|deadlock|heap space)\b|\b(?:exit(?:\s*code|\s*status)?|return\s*code)\s*[=: ]\s*[-+]?\d{1,5}\b',re.I)
    known={name.lower():name for name in ('NullPointerException','OutOfMemoryError','StackOverflowError','TimeoutException','SocketTimeoutException','IllegalStateException','IOException','ConnectException','RuntimeException','SQLException','ClassNotFoundException','IllegalArgumentException','RedisConnectionException','RejectedExecutionException','Exception')}
    phrases={name.lower():name for name in ('ERROR','WARN','WARNING','FATAL','panic','OOM','timeout','timed out','killed','out of memory','connection refused','no space left on device','GC pause','segmentation fault','permission denied','too many open files','broken pipe','deadlock','heap space')}
    def safe_token(value):
        lower=value.lower()
        if lower in known: return known[lower]
        if lower in phrases: return phrases[lower]
        if lower.endswith('exception'): return '自定义 Exception'
        if lower.endswith('error'): return '自定义 Error'
        number=re.search(r'[-+]?\d{1,5}$',value)
        if number and int(number.group())!=0: return '退出码 '+str(int(number.group()))
        return ''
    # Keep the newest bounded window in chronological order for archive and mail previews.
    for raw in rows[-(200-len(lines)):]:
        try:
            item=json.loads(raw)
            ts=item['time']
            dt=datetime.datetime.strptime(ts[:19],'%Y-%m-%dT%H:%M:%S').replace(tzinfo=datetime.timezone.utc)
            if dt.timestamp()<cutoff:
                continue
            errors=list(dict.fromkeys(filter(None,(safe_token(m.group()) for m in tokens.finditer(item['log'][:4096])))))
            if errors:
                lines.append('应用   '+ts[:19]+'Z   '+' '.join(errors[:5]))
        except (ValueError, KeyError, TypeError):
            continue
    finish('仅保留脱敏异常摘要，应用日志时间为 UTC。'+('已截取文件尾部。' if offset else ''))
except Exception:
    finish('未能安全读取容器日志，未重试')
"""
