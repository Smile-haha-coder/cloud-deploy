"""Small, read-only collectors sent over an existing SSH transport.

No remote agents, files, schedules or credentials are installed by these scripts.
"""
import copy
import hashlib
import json
import re
import shlex
import threading
import time
import ipaddress


class CollectionCache:
    """Coalesce identical in-flight reads; bound reuse to a fraction of a poll."""

    def __init__(self):
        self.lock = threading.Lock()
        self.entries = {}
        self.generation = 0

    def invalidate(self):
        with self.lock:
            self.generation += 1
            self.entries.clear()

    def read(self, key, ttl, loader, force=False):
        with self.lock:
            entry = self.entries.get(key)
            if entry and (not entry['event'].is_set() or (not force and time.monotonic() - entry['at'] < ttl)):
                owner = False
            else:
                entry = {'event': threading.Event(), 'at': 0, 'value': None}
                self.entries[key] = entry
                # Remove completed obsolete configuration variants only.
                for old in list(self.entries):
                    if len(self.entries) <= 12:
                        break
                    if old != key and self.entries[old]['event'].is_set():
                        self.entries.pop(old, None)
                owner = True
        if owner:
            start = time.monotonic()
            try:
                value = loader()
                value = dict(value or {})
                value['collected_at'] = time.time()
                value['duration_ms'] = round((time.monotonic() - start) * 1000)
                entry['value'] = value
            except Exception as exc:
                entry['value'] = {'ok': False, 'error': str(exc)[:300]}
            finally:
                entry['at'] = time.monotonic()
                entry['event'].set()
        elif not entry['event'].wait(100):
            return {'ok': False, 'error': '等待采集超时，请检查 SSH 连接'}
        return copy.deepcopy(entry['value'])


def collection_key(section, cfg, deploy):
    # Configuration (including sudo overrides) affects privileges. Never reuse
    # another configuration's result; keep only a digest in the key.
    raw = json.dumps([cfg or {}, deploy or {}], sort_keys=True, default=str)
    return section, hashlib.sha256(raw.encode('utf-8')).digest()


def apply_counter_rates(stats, previous):
    current = stats.pop('_counters', None)
    if not isinstance(current, dict):
        return
    if previous and current.get('boot') == previous.get('boot') and current.get('uptime', 0) <= previous.get('uptime', 0):
        return
    if previous and current.get('boot') == previous.get('boot') and current.get('interfaces') == previous.get('interfaces'):
        dt = current.get('uptime', 0) - previous.get('uptime', 0)
        total = current.get('total', 0) - previous.get('total', 0)
        idle = current.get('idle', 0) - previous.get('idle', 0)
        if 0.05 < dt < 120 and total > 0 and 0 <= idle <= total:
            stats['cpu'] = round((total - idle) * 100 / total, 1)
            stats['sample_seconds'] = round(dt, 3)
            for field in ('rx', 'tx'):
                delta = current.get(field, 0) - previous.get(field, 0)
                stats['net_' + field + '_rate'] = round(delta / dt, 1) if delta >= 0 else None
    previous.clear()
    previous.update(current)


def network_command(action, payload):
    """Compose argv, never accept shell fragments from a form."""
    p = payload if isinstance(payload, dict) else {}
    if action == 'create':
        name = str(p.get('name') or '').strip()
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}', name):
            raise ValueError('网络名称需为 1–63 位字母、数字、点、横线或下划线')
        if name in ('ingress', 'bridge', 'host', 'none', 'docker_gwbridge'):
            raise ValueError('不能使用系统网络名称')
        args = ['docker', 'network', 'create', '--driver', 'overlay', '--scope', 'swarm']
        if p.get('attachable') is True:
            args += ['--attachable']
        if p.get('encrypted') is True:
            args += ['--opt', 'encrypted']
        subnet = str(p.get('subnet') or '').strip()
        if subnet:
            subnet = str(ipaddress.IPv4Network(subnet, strict=True))
            args += ['--subnet', subnet]
        args += [name]
    elif action == 'remove':
        ref = str(p.get('id') or '').strip()
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', ref):
            raise ValueError('网络 ID 无效')
        args = ['docker', 'network', 'rm', ref]
    else:
        raise ValueError('不支持的网络操作')
    return ' '.join(shlex.quote(arg) for arg in args)


OVERVIEW_HELPERS = r'''
def process_counters():
 # Keep these counters in the sampler's memory only.
 rows={};complete=True
 try:
  with os.scandir('/proc') as entries:
   for entry in entries:
    if not entry.name.isdigit(): continue
    if len(rows)>=20000:
     complete=False;break
    try:
     with open('/proc/'+entry.name+'/stat',errors='replace') as stream: raw=stream.read(4096)
     fields=raw[raw.rindex(')')+2:].split()
     rows[int(entry.name)]=(int(fields[19]),int(fields[11])+int(fields[12]),int(fields[21]),
                             raw[raw.index('(')+1:raw.rindex(')')][:120])
    except (FileNotFoundError,ProcessLookupError): pass
    except (OSError,ValueError,IndexError): complete=False
 except OSError: complete=False
 return rows,complete

def process_cpu_sample(first,cur,total_kb):
 before=first.get('process_counters');after=cur.get('process_counters')
 dt=cur.get('uptime',0)-first.get('uptime',0)
 result={'top':[],'seconds':round(max(0,dt),3),'status':'unavailable','exited':0}
 if not before or not after or dt<=0 or dt>=120 or not first.get('boot') or first['boot']!=cur.get('boot'):
  return result
 old,old_ok=before;new,new_ok=after
 if not old or not new: return result
 host_ticks=cur.get('total',0)-first.get('total',0)
 try:
  hz=os.sysconf('SC_CLK_TCK');page_kb=os.sysconf('SC_PAGE_SIZE')/1024
  if hz<=0 or page_kb<=0: return result
 except (OSError,ValueError): return result
 result['exited']=sum(1 for pid,row in old.items() if pid not in new or new[pid][0]!=row[0])
 candidates=[];complete=old_ok and new_ok and not result['exited']
 for pid,(start,ticks,rss,name) in new.items():
  previous=old.get(pid)
  if previous and previous[0]==start: delta=ticks-previous[1]
  elif start>=int(first['uptime']*hz): delta=ticks
  else:
   complete=False;continue
  if delta<0:
   complete=False;continue
  if delta: candidates.append((delta,pid,start,rss,name))
 candidates.sort(reverse=True)
 users={}
 try:
  with open('/etc/passwd',errors='replace') as stream:
   for line in stream:
    fields=line.split(':',3)
    if len(fields)>=3: users[fields[2]]=fields[0][:32]
 except OSError: pass
 for delta,pid,start,rss,name in candidates[:5]:
  row={'pid':pid,'name':name,'cpu':round(delta*100/hz/dt,1),
       'rss_kb':max(0,int(rss*page_kb)),
       'mem':round(max(0,rss*page_kb)*100/total_kb,1) if total_kb else None,'user':'—'}
  if host_ticks>0: row['host_cpu']=round(delta*100/host_ticks,2)
  try:
   base='/proc/%s/'%pid
   with open(base+'stat',errors='replace') as stream: raw=stream.read(4096)
   if int(raw[raw.rindex(')')+2:].split()[19])!=start:
    complete=False
   else:
    uid=os.stat(base).st_uid
    row['user']=users.get(str(uid),str(uid))
    row=process_identity(row)
  except (OSError,ValueError,IndexError):
   complete=False
  result['top'].append(row)
 result['status']='ok' if complete else 'partial'
 return result

def counters(include_processes=False):
 v=list(map(int,open('/proc/stat').readline().split()[1:9]))
 rx=tx=0;interfaces={}
 for ln in open('/proc/net/dev').readlines()[2:]:
  p=ln.split();name=p[0].rstrip(':')
  if len(p)<10 or name=='lo' or name.startswith(('docker','veth','br-','virbr','tun','tap')): continue
  incoming,outgoing=int(p[1]),int(p[9])
  rx+=incoming;tx+=outgoing;interfaces[name]=(incoming,outgoing)
 try: boot=open('/proc/sys/kernel/random/boot_id').read().strip()
 except Exception: boot=''
 processes=process_counters() if include_processes else None
 return {'idle':v[3]+v[4],'user':v[0]+v[1],'sys':v[2],'iowait':v[4],'steal':v[7],'total':sum(v),'rx':rx,'tx':tx,
  **({'process_counters':processes} if include_processes else {}),
  'interfaces':sorted(interfaces),'interface_counters':interfaces,'boot':boot,'uptime':float(open('/proc/uptime').read().split()[0])}
def memory_pressure():
 try:
  with open('/proc/pressure/memory') as stream:
   return float(stream.readline().split()[1].split('=',1)[1])
 except (OSError,IndexError,ValueError):
  return None
def overview_extras():
 global _cpu_model
 extra={}
 try:
  if '_cpu_model' not in globals():
   with open('/proc/cpuinfo') as src:
    _cpu_model=next((s.split(':',1)[1].strip()[:120] for s in src.read(4096).splitlines() if s.startswith('model name') and ':' in s),'')
  if _cpu_model: extra['cpu_model']=_cpu_model
  with open('/proc/net/snmp') as src:
   rows=[s.split() for s in src if s.startswith('Tcp:')]
  extra['tcp_connections']=int(rows[1][rows[0].index('CurrEstab')])
 except (OSError,ValueError,IndexError): pass
 return extra
def overview_from(first,cur):
 mt,mu,st,su=mem();u=shutil.disk_usage('/')
 dt=max(0.001,cur['uptime']-first['uptime'])
 total=cur['total']-first['total'];idle=cur['idle']-first['idle']
 same_interfaces=first['interfaces']==cur['interfaces']
 interfaces=[]
 for name in cur['interfaces'][:8]:
  if name not in first.get('interface_counters',{}) or name not in cur.get('interface_counters',{}): continue
  before=first['interface_counters'][name];after=cur['interface_counters'][name]
  rx,tx=after[0]-before[0],after[1]-before[1]
  if min(rx,tx)<0: continue
  row={'name':name,'rx_rate':round(rx/dt,1),'tx_rate':round(tx/dt,1)}
  speed=0
  try:
   if os.path.exists('/sys/class/net/'+name+'/device'):
    with open('/sys/class/net/'+name+'/speed') as stream: speed=int(stream.read())
    if speed>0: row.update(speed_mbps=speed,speed_source='系统链路')
  except (OSError,ValueError): pass
  interfaces.append(row)
 def cpu_share(key):
  if key not in first or key not in cur: return None
  delta=cur[key]-first[key]
  return round(delta*100/total,1) if total>0 and 0<=delta<=total else None
 return {**({'cpu_sample':process_cpu_sample(first,cur,mt)} if 'process_counters' in cur else {}),
  'cpu':round((total-idle)*100/total,1) if total>0 and 0<=idle<=total else 0,
  **overview_extras(),'cpu_user':cpu_share('user'),'cpu_sys':cpu_share('sys'),
  'cpu_iowait':cpu_share('iowait'),'cpu_steal':cpu_share('steal'),'mem_psi_some_avg10':memory_pressure(),
  'mem_total':mt,'mem_used':mu,'swap_total':st,'swap_used':su,
  'disk_used':u.used//1024,'disk_total':u.total//1024,'disk_pct':str(round(u.used*100/u.total,1) if u.total else 0),
  'net_rx':cur['rx'],'net_tx':cur['tx'],'net_rx_rate':max(0,round((cur['rx']-first['rx'])/dt,1)) if same_interfaces else None,
  'net_tx_rate':max(0,round((cur['tx']-first['tx'])/dt,1)) if same_interfaces else None,
  'load':' '.join(open('/proc/loadavg').read().split()[:3]),'uptime':int(cur['uptime']),
  'cores':os.cpu_count() or 1,'hostname':os.uname().nodename,
  'os':' '.join((os.uname().sysname,os.uname().release,os.uname().machine)),'timezone':tzname(),
  'sample_seconds':round(dt,3),'interfaces':interfaces,'_counters':cur}
def overview():
 first=counters()
 time.sleep(0.08)
 return overview_from(first,counters())
'''


DOCKER_HELPERS = r'''
def docker():
 from concurrent.futures import ThreadPoolExecutor
 info={'available':False,'error':'','run_uid':os.geteuid(),'warnings':[]}
 try: base=json.loads(run("docker info --format '{{json .}}'",8))
 except Exception as e:
  info['error']=str(e)[:220];return info
 info.update(available=True,version=base.get('ServerVersion',''))
 cmds={'containers':"docker ps -a --format '{{json .}}'",'images':"docker images --format '{{json .}}'",
  'stats':"docker stats --no-stream --format '{{json .}}'",
  'networks':"docker network ls --no-trunc --format '{{json .}}'",'volumes':"docker volume ls --format '{{json .}}'"}
 swarm=base.get('Swarm') or {};sw={'active':swarm.get('LocalNodeState')=='active','state':swarm.get('LocalNodeState',''),'control':bool(swarm.get('ControlAvailable')),'node_id':swarm.get('NodeID',''),'nodes':[],'services':[],'stacks':[]}
 if swarm.get('ControlAvailable'):
  cmds.update(nodes="docker node ls --format '{{json .}}'",services="docker service ls --format '{{json .}}'",stacks="docker stack ls --format '{{json .}}'")
 def collect(item):
  key,cmd=item
  try:
   raw=run(cmd,22 if key=='stats' else 10)
   return key,[json.loads(x) for x in raw.splitlines() if x.strip()],''
  except Exception as e: return key,[],str(e)[:180]
 with ThreadPoolExecutor(max_workers=6) as pool:
  for key,value,error in pool.map(collect,cmds.items()):
   (sw if key in ('nodes','services','stacks') else info)[key]=value
   if error: info['warnings'].append(key+': '+error)
 info['swarm']=sw;return info
'''


SWARM_SNAPSHOT_SCRIPT = r'''
import json,os,subprocess,time
from concurrent.futures import ThreadPoolExecutor
start=time.monotonic()
def run(args):
 p=subprocess.run(['docker']+args,capture_output=True,text=True,timeout=12)
 if p.returncode: raise RuntimeError((p.stderr or p.stdout or 'Docker command failed')[:240])
 return p.stdout.strip()
def lines(args):
 return [json.loads(x) for x in run(args+['--format','{{json .}}']).splitlines() if x.strip()]
def inspect(kind,ids,verbose=False):
 out=[]
 for offset in range(0,len(ids),100):
  out.extend(json.loads(run([kind,'inspect']+(['--verbose'] if verbose else [])+ids[offset:offset+100]) or '[]'))
 return out
info={'ok':True,'active':False,'state':'','error':'','local':{},'nodes':[],'services':[],'tasks':[],'networks':[],'warnings':[]}
try:
 base=json.loads(run(['info','--format','{{json .}}']));sw=base.get('Swarm') or {}
 info.update(state=sw.get('LocalNodeState',''),active=sw.get('LocalNodeState')=='active')
 info['local']={'hostname':base.get('Name',''),'node_id':sw.get('NodeID',''),'addr':sw.get('NodeAddr',''),'control':sw.get('ControlAvailable',False)}
 if not info['active']:
  state=info['state'] or '未知'
  info.update(ok=False,error='节点未加入活跃 Swarm（Docker 状态：'+state+'）')
  print(json.dumps(info));raise SystemExit
 if not sw.get('ControlAvailable'): raise RuntimeError('当前连接是 Worker，请选择 Manager 查询集群')
 def nodes():
  rows=lines(['node','ls']);details=inspect('node',[x['ID'] for x in rows]);out=[]
  for n in details:
   sp=n.get('Spec') or {};de=n.get('Description') or {};st=n.get('Status') or {};mg=n.get('ManagerStatus') or {};pl=de.get('Platform') or {}
   out.append({'id':n['ID'],'hostname':de.get('Hostname',''),'status':st.get('State',''),'availability':sp.get('Availability',''),
    'manager':sp.get('Role')=='manager','leader':mg.get('Leader',False),'reachability':mg.get('Reachability',''),
    'addr':st.get('Addr',''),'engine':(de.get('Engine') or {}).get('EngineVersion',''),'arch':pl.get('Architecture',''),
    'os':pl.get('OS',''),'labels':sp.get('Labels') or {},'role':sp.get('Role','worker'),
    'memory_total_bytes':(de.get('Resources') or {}).get('MemoryBytes')})
  return {'nodes':out}
 def services():
  rows=lines(['service','ls']);byid={r['ID']:r for r in rows};ids=list(byid)
  details=inspect('service',ids);out=[];tasks=[];names=sorted((s.get('Name','') for s in rows),key=lambda name:-len(name))
  if ids:
   for offset in range(0,len(ids),100):
    for t in lines(['service','ps','--no-trunc']+ids[offset:offset+100]):
     name=str(t.get('Name','')).strip().lstrip('\\_ ').strip()
     service=next((svc for svc in names if name.startswith(svc+'.')),'')
     tasks.append({'id':t.get('ID',''),'name':name,'service':service,'node':t.get('Node',''),'desired':t.get('DesiredState',''),
      'current':t.get('CurrentState',''),'error':t.get('Error',''),'image':t.get('Image','')})
  for s in details:
   sp=s.get('Spec') or {};tt=sp.get('TaskTemplate') or {};ep=s.get('Endpoint') or {};up=s.get('UpdateStatus') or {};uc=sp.get('UpdateConfig') or {}
   row=next((v for k,v in byid.items() if s['ID'].startswith(k)),{})
   name=sp.get('Name','');mode=sp.get('Mode') or {};pub=ep.get('Ports') or []
   images=sorted(set(t['image'] for t in tasks if t['service']==name and t['current'].lower().startswith('running') and t['desired'].lower()=='running'))
   out.append({'id':s['ID'],'name':name,'stack':(sp.get('Labels') or {}).get('com.docker.stack.namespace',''),
    'mode':row.get('Mode') or ('replicated' if 'Replicated' in mode else 'global'),
    'replicas':row.get('Replicas',''),'image':(tt.get('ContainerSpec') or {}).get('Image',''),'ports':row.get('Ports',''),
    'published_ports':pub,'networks':[n.get('Target','') for n in tt.get('Networks',[])],
    'vips':ep.get('VirtualIPs') or [],'endpoint_mode':(sp.get('EndpointSpec') or {}).get('Mode','vip'),
    'constraints':(tt.get('Placement') or {}).get('Constraints') or [],
    'update_state':up.get('State',''),'update_message':up.get('Message',''),'update_order':uc.get('Order',''),
    'spec_version':(s.get('Version') or {}).get('Index'),
    'failure_action':uc.get('FailureAction',''),'update_parallelism':uc.get('Parallelism',0),
    'max_replicas_per_node':(tt.get('Placement') or {}).get('MaxReplicas',0),'running_images':images,'running_image':','.join(images)})
  return {'services':out,'tasks':tasks}
 def networks():
  rows=lines(['network','ls']);out=[]
  for n in inspect('network',[r['ID'] for r in rows],True):
   ipam=(n.get('IPAM') or {}).get('Config') or [];opts=n.get('Options') or {}
   out.append({'id':n.get('Id',''),'name':n.get('Name',''),'driver':n.get('Driver',''),'scope':n.get('Scope',''),
    'ingress':n.get('Ingress',False),'attachable':n.get('Attachable',False),'internal':n.get('Internal',False),
    'encrypted':'encrypted' in opts,'subnets':[v.get('Subnet','') for v in ipam if v.get('Subnet')],
    'peers':[{'name':p.get('Name',''),'ip':p.get('IP','')} for p in n.get('Peers',[])],
    'local_endpoints':len(n.get('Containers') or {}),'mtu':opts.get('com.docker.network.driver.mtu','')})
  return {'networks':out}
 with ThreadPoolExecutor(max_workers=3) as pool:
  futures={pool.submit(fn):name for name,fn in [('nodes',nodes),('services',services),('networks',networks)]}
  for future,name in futures.items():
   try: info.update(future.result())
   except Exception as e: info['warnings'].append(name+': '+str(e)[:240])
 if any(w.startswith(('nodes:','services:')) for w in info['warnings']):
  info['ok']=False;info['error']='部分集群数据采集失败：'+'; '.join(info['warnings'])
except Exception as e: info.update(ok=False,error=str(e)[:300])
info['collector_ms']=round((time.monotonic()-start)*1000)
print(json.dumps(info,ensure_ascii=False))
'''


NODE_STATS_COMMON = r'''
import json,os,time,subprocess,shutil
def run(cmd,t=12):
 return subprocess.check_output(cmd,shell=True,text=True,errors='replace',timeout=t).strip()
def mem():
 d={}
 for ln in open('/proc/meminfo'):
  if ':' in ln:
   k,v=ln.split(':');d[k.strip()]=int(v.split()[0])
 t=d.get('MemTotal',0);a=d.get('MemAvailable',d.get('MemFree',0))
 st=d.get('SwapTotal',0);sf=d.get('SwapFree',0);return t,t-a,st,st-sf
def tzname():
 try:
  return open('/etc/timezone').read().strip()
 except Exception: pass
 try:
  p=os.readlink('/etc/localtime')
  i=p.find('zoneinfo/')
  if i>=0: return p[i+9:]
 except Exception: pass
 try:
  import time as _t; z=_t.strftime('%Z'); return z or ''
 except Exception: return ''
def process_identity(row):
 import re
 base='/proc/%s/'%row['pid']
 try:
  with open(base+'cgroup') as stream:
   cgroup=stream.read(8192)
  match=re.search(r'(?:/docker/|/docker-)([0-9a-f]{64}|[0-9a-f]{12})(?:\.scope)?(?=[/\n]|$)',cgroup)
  if match: row['container_id']=match.group(1)
  elif 0<len(cgroup)<8192 and not re.search(r'(?:/docker/|/docker-)',cgroup): row['docker_association']='none'
 except OSError: pass
 if row.get('name') in ('java','javaw'):
  try:
   with open(base+'cmdline','rb') as stream:
    argv=stream.read(8192).split(b'\0')
   if b'-jar' in argv:
    jar=os.path.basename(argv[argv.index(b'-jar')+1]).decode(errors='replace')
    if re.fullmatch(r'[\w.+-]{1,120}\.jar',jar): row['workload']=jar
  except (OSError,IndexError): pass
 return row
def procs():
 ranked=ranked_processes('rss',10)
 if ranked: return ranked
 rows=[]
 for pid in os.listdir('/proc'):
  if not pid.isdigit(): continue
  try:
   st={}
   for ln in open('/proc/%s/status'%pid):
    if ':' in ln:
     k,v=ln.split(':',1);st[k.strip()]=v.strip()
   rss=int(st.get('VmRSS','0 kB').split()[0])
   if rss<=0: continue
   rows.append((rss,int(pid),st.get('Name','?')[:64]))
  except Exception: continue
 rows.sort(key=lambda x:-x[0])
 total=mem()[0]
 return [process_identity({'pid':pid,'mem':round(rss*100/total,1) if total else None,
  'rss_kb':rss,'name':name}) for rss,pid,name in rows[:10]]
def ranked_processes(sort_by,limit):
 try:
  lines=subprocess.check_output(['ps','-eo','pid,user,pcpu,pmem,rss,comm','--no-headers','--sort=-'+sort_by],
   text=True,errors='replace',timeout=6).splitlines()
  out=[]
  for line in lines[:limit]:
   p=line.strip().split(None,5)
   if len(p)<6: continue
   try:
    out.append(process_identity({'pid':int(p[0]),'user':p[1][:32],'cpu':float(p[2]),'mem':float(p[3]),
     'rss_kb':int(p[4]),'name':p[5][:120]}))
   except (TypeError,ValueError): continue
  return out
 except Exception: return []
def cpu_top():
 return ranked_processes('pcpu',5)
def process_report():
 import re
 rows=procs()
 report={'procs':rows}
 ids={row['container_id'][:12] for row in rows if row.get('container_id')}
 if not ids: return report
 try:
  # One name lookup for the entire live sample, never one inspect per PID.
  output=subprocess.check_output(['docker','ps','--no-trunc','--format','{{.ID}} {{.Names}}'],
   stderr=subprocess.DEVNULL,text=True,errors='replace',timeout=3)
 except (OSError,subprocess.SubprocessError):
  return report
 matches=[]
 for line in output.splitlines():
  cid,_,name=line.partition(' ')
  if cid[:12] in ids and re.fullmatch(r'[0-9a-f]{64}',cid) and name.strip():
   matches.append({'ID':cid,'Names':name.strip()})
 report['process_containers']=matches
 return report
'''


DISK_HELPERS = r'''
def deleted_open_files():
 import stat
 deadline=time.monotonic()+0.75
 seen=set();total=checked=denied=0;limited=False
 with os.scandir('/proc') as processes:
  for process in processes:
   if time.monotonic()>=deadline or checked>=4096:
    limited=True;break
   if not process.name.isdigit(): continue
   try:
    with os.scandir(process.path+'/fd') as descriptors:
     for fd in descriptors:
      if checked>=4096 or time.monotonic()>=deadline:
       limited=True;break
      checked+=1
      try:
       if not os.readlink(fd.path).endswith(' (deleted)'): continue
       info=fd.stat()
       identity=(info.st_dev,info.st_ino)
       if info.st_nlink==0 and stat.S_ISREG(info.st_mode) and identity not in seen:
        seen.add(identity);total+=info.st_blocks*512
      except PermissionError: denied+=1
      except OSError: pass
   except PermissionError: denied+=1
   except OSError: pass
 return {'allocated_kb':total//1024,'file_count':len(seen),'partial':limited or denied>0}

def _disk_int(v):
 try: return int(str(v).rstrip('%'))
 except Exception: return 0
def _disk_container_logs():
 # Only inspect Docker's log directory metadata. Never read log contents.
 deadline=time.monotonic()+2.5
 result={'items':[],'partial':False}
 try:
  info=subprocess.run(['docker','info','--format','{{.DockerRootDir}}'],
   capture_output=True,text=True,timeout=2)
  root=info.stdout.strip()
  if info.returncode or not os.path.isabs(root): raise ValueError('Docker 数据目录不可用')
  directory=os.path.join(root,'containers')
  with os.scandir(directory) as entries:
   for index,entry in enumerate(entries):
    if index>=300 or time.monotonic()>=deadline:
     result['partial']=True;break
    if not entry.is_dir(follow_symlinks=False): continue
    size=0;count=0
    try:
     with os.scandir(entry.path) as files:
      for n,file in enumerate(files):
       if n>=100 or time.monotonic()>=deadline:
        result['partial']=True;break
       if not (file.name.startswith(entry.name+'-') and '.log' in file.name): continue
       if file.is_file(follow_symlinks=False):
        size+=file.stat(follow_symlinks=False).st_size;count+=1
    except OSError: result['partial']=True
    if count: result['items'].append({'id':entry.name,'used_kb':(size+1023)//1024,'path':entry.path})
  result['items'].sort(key=lambda row:-row['used_kb'])
  result['items']=result['items'][:10]
  # Resolve names without opening container configuration or log contents.
  if result['items'] and time.monotonic()<deadline:
   try:
    names=subprocess.run(['docker','ps','-a','--no-trunc','--format','{{.ID}}\t{{.Names}}'],
     capture_output=True,text=True,timeout=max(0.1,deadline-time.monotonic()))
    by_id=dict(line.split('\t',1) for line in names.stdout.splitlines() if '\t' in line)
    for row in result['items']: row['name']=by_id.get(row['id'],'')
   except (OSError,ValueError,subprocess.TimeoutExpired): pass
 except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
  result['error']='容器日志大小暂不可用'
 return result

def _disk_top(path,limit=12,max_seconds=32,low_priority=False):
 from concurrent.futures import ThreadPoolExecutor
 from itertools import islice
 start=time.monotonic();path=os.path.normpath(str(path or '/'))
 try: limit=max(5,min(40,int(limit or 12)))
 except Exception: limit=12
 if not path.startswith('/') or not os.path.isdir(path):
  return {'path':path,'items':[],'parent_used_kb':0,'limit':limit,'truncated':False,
   'timed_out':False,'duration_ms':round((time.monotonic()-start)*1000),
   'error':'目录不存在或不可访问'}
 def finish(rows=(),skipped=(),limited=False,error=''):
  ordered=sorted(rows,key=lambda row:(-row['used_kb'],row['path']))
  return {'path':path,'items':ordered[:limit],'parent_used_kb':sum(row['used_kb'] for row in rows),
   'limit':limit,'truncated':len(rows)>limit,'timed_out':any(kind=='timeout' for _,kind in skipped),
   'incomplete':bool(skipped or limited),'skipped_count':len(skipped),
   'skipped_paths':[item for item,_ in skipped[:limit]],'limited':limited,
   'duration_ms':round((time.monotonic()-start)*1000),'error':error}
 if not shutil.which('du'):
  return finish(error='服务器未安装 du')
 ignored={'/proc','/sys','/dev','/run'}
 # Leave virtual and network mounts out of local disk analysis.
 try:
  with open('/proc/self/mountinfo',encoding='utf-8') as mounts:
   for line in mounts:
    prefix,_,filesystem=line.partition(' - ')
    if filesystem.split()[:1] in (['nfs'],['nfs4'],['cifs'],['smb3'],['fuse.sshfs'],['autofs']):
     ignored.add(prefix.split()[4].replace('\\040',' '))
 except OSError: pass
 if any(path==mount or path.startswith(mount+'/') for mount in ignored):
  return finish(error='请选择本机磁盘目录')
 try:
  with os.scandir(path) as listing:
   children=list(islice((entry.path for entry in listing if entry.path not in ignored and entry.is_dir(follow_symlinks=False)),301))
 except OSError:
  return finish(error='目录无法读取')
 try: budget=max(1,min(32,float(max_seconds or 32)))
 except Exception: budget=32
 deadline=start+budget
 def scan(child):
  remaining=deadline-time.monotonic()
  if remaining<=0: return None,(child,'timeout')
  try:
   # Each child is bounded independently so a large subtree cannot hide every other result.
   priority=[]
   if low_priority:
    if shutil.which('nice'): priority+=['nice','-n','19']
    if shutil.which('ionice'): priority+=['ionice','-c','3']
   result=subprocess.run(priority+['du','-x','-s','-k','-P','--',child],capture_output=True,text=True,errors='replace',timeout=min(12,remaining))
   if result.returncode!=0: return None,(child,'unreadable')
   size=int(result.stdout.split(None,1)[0])
   return {'path':child,'used_kb':size,'is_dir':True},None
  except subprocess.TimeoutExpired: return None,(child,'timeout')
  except (IndexError,ValueError,OSError): return None,(child,'unreadable')
 rows=[];skipped=[]
 with ThreadPoolExecutor(max_workers=3) as workers:
  for result,problem in workers.map(scan,sorted(children[:300])):
   if result is not None: rows.append(result)
   if problem is not None: skipped.append(problem)
 return finish(rows,skipped,len(children)>300)
def disk():
 mounts=[];seen=set();inode={}
 try:
  for line in run('df -Pi',5).splitlines()[1:]:
   p=line.split()
   if len(p)>=6 and p[-1] not in inode:
    inode[p[-1]]={'inode_total':_disk_int(p[-5]),'inode_used':_disk_int(p[-4]),'inode_pct':p[-2]}
 except Exception: pass
 try:
  for line in run('df -PTk',5).splitlines()[1:]:
   p=line.split()
   if len(p)<7: continue
   mount=p[-1]
   if mount in seen or mount.startswith(('/proc','/sys','/dev','/run')): continue
   seen.add(mount)
   total=int(p[-5]);used=int(p[-4]);avail=int(p[-3])
   row={'filesystem':' '.join(p[:-6]) or p[0],'type':p[-6],'mount':mount,
    'total_kb':total,'used_kb':used,'avail_kb':avail,'used_pct':_disk_int(p[-2])}
   row.update(inode.get(mount,{}));mounts.append(row)
 except Exception as e:
  return {'mounts':[],'top':[],'top_scope':'/','top_pending':True,'error':str(e)[:180]}
 mounts.sort(key=lambda x:-x.get('used_pct',0))
 root=next((m for m in mounts if m.get('mount')=='/'),mounts[0] if mounts else {})
 # Directory usage is intentionally not collected here. It is an on-demand,
 # one-level query so the normal node detail request stays fast.
 return {'mounts':mounts[:80],'top':[],'root':root,'top_scope':'/','top_pending':True,'error':''}
'''
SWARM_USAGE_HELPERS = r'''
def swarm_usage():
 import re
 from concurrent.futures import ThreadPoolExecutor

 warnings=[]
 def docker_run(args, allow_partial=False):
  result=subprocess.run(['docker']+args,capture_output=True,text=True,timeout=12)
  if result.returncode:
   error=(result.stderr or 'Docker command failed').strip()[:180]
   if not allow_partial or not result.stdout.strip():
    raise RuntimeError(error)
   warnings.append(error)
  return result.stdout.splitlines()

 def memory_bytes(value):
  match=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*([KMGTPE]?i?B)\s*',value,re.IGNORECASE)
  if not match:
   return None
  amount,unit=match.groups()
  unit=unit.lower()
  power='bkmgtpe'.index(unit[0])
  return round(float(amount)*(1024 if 'i' in unit else 1000)**power)

 rows={}
 aliases={}
 try:
  template='{{.ID}}\t{{.Names}}\t{{.Label "com.docker.swarm.task.id"}}\t{{.Label "com.docker.swarm.service.name"}}'
  for line in docker_run(['ps','--no-trunc','--filter','label=com.docker.swarm.task.id','--format',template]):
   parts=line.split('\t')
   if len(parts)==4 and parts[2] and re.fullmatch(r'[0-9a-f]{12,64}',parts[0]):
    key,name,task_id,service=parts
    rows[key]={'task_id':task_id,'service':service}
    for alias in (key[:12],name.lstrip('/')):
     aliases[alias]=None if alias in aliases else key
 except Exception as error:
  return {'tasks':[],'warnings':[str(error)]}
 def find_row(*keys):
  for key in keys:
   key=str(key or '').lstrip('/')
   candidate=rows.get(key) or rows.get(aliases.get(key)) or rows.get(key[:12])
   if candidate is not None:
    return candidate
  return None

 def memory():
  for line in docker_run(['stats','--no-stream','--no-trunc','--format','{{json .}}']+list(rows),True):
   try: stats=json.loads(line)
   except ValueError: continue
   if not isinstance(stats,dict): continue
   used,_,limit=str(stats.get('MemUsage') or '').partition('/')
   row=find_row(stats.get('ID'),stats.get('Container'),stats.get('Name'))
   value=memory_bytes(used)
   if row is not None and value is not None and (value>0 or not limit.strip() or memory_bytes(limit)):
    row['memory_bytes']=value

 node_id=''
 with ThreadPoolExecutor(max_workers=2) as pool:
  identity=pool.submit(docker_run,['info','--format','{{.Swarm.NodeID}}'])
  if rows:
   stats=pool.submit(memory)
   try:
    stats.result()
   except Exception as error:
    warnings.append(str(error))
  try:
   node_id=''.join(identity.result()).strip()
  except Exception as error:
   warnings.append(str(error))
 return {'node_id':node_id,'tasks':list(rows.values()),'warnings':warnings}

def swarm_node_metrics():
 usage=swarm_usage()
 try:
  stats=overview()
 except (OSError,ValueError,IndexError):
  stats={}
 if stats.get('mem_total'):
  usage['memory_total_bytes']=stats['mem_total']*1024
 stats['swarm_usage']=usage
 return stats
'''

NODE_STATS_HELPERS = NODE_STATS_COMMON + OVERVIEW_HELPERS + DISK_HELPERS + DOCKER_HELPERS + SWARM_USAGE_HELPERS

POOL_HELPERS = r'''
def pool_metrics(docker_needed, swarm_needed, manager, cluster_script, service_names):
 from concurrent.futures import ThreadPoolExecutor
 def collect_swarm(docker_job):
  if manager: return pool_swarm(cluster_script,service_names)
  local=docker_job.result().get('swarm') or {}
  if swarm_needed or local.get('active'):
   return pool_swarm(cluster_script if local.get('control') else '',service_names)
  return None
 with ThreadPoolExecutor(max_workers=4) as workers:
  docker_job=workers.submit(docker)
  disk_job=workers.submit(disk)
  procs_job=workers.submit(procs)
  swarm_job=workers.submit(collect_swarm,docker_job)
  data={'docker':docker_job.result(),'disk':disk_job.result(),'procs':procs_job.result(),'cpu_top':cpu_top()}
  try:
   with os.scandir('/proc') as entries: data['processes']=sum(1 for item in entries if item.name.isdigit())
   users=subprocess.run(['who'],capture_output=True,text=True,timeout=1)
   if users.returncode==0: data['logged_users']=len(set(line.split()[0] for line in users.stdout.splitlines() if line.strip()))
  except (OSError,ValueError,subprocess.TimeoutExpired): pass
  swarm=swarm_job.result()
  if swarm is not None: data['swarm']=swarm
 def docker_command(args):
  p=subprocess.run(['docker']+args,capture_output=True,text=True,timeout=8)
  if p.returncode:
   err=p.stderr.lower()
   reason=('permission' if 'permission denied' in err else 'daemon' if 'cannot connect' in err else
           'timeout' if 'timeout' in err else 'command')
   raise RuntimeError(reason)
  return p.stdout
 if docker_needed:
  doc=data['docker']
  try:
   rows=doc.get('containers')
   if rows is None or any(w.startswith('containers:') for w in doc.get('warnings',[])):
    # Confirm the list independently if docker info or the parallel ps failed.
    raw=docker_command(['ps','-a','--format','{{json .}}'])
    rows=[json.loads(line) for line in raw.splitlines() if line.strip()]
    doc['containers']=rows
    doc['containers_fallback']=True
   verified=[]
   for row in rows:
    if not isinstance(row,dict) or not row.get('Names'): raise ValueError('invalid row')
    labels=','.join(label for label in (row.get('Labels') or '').split(',') if label.startswith('com.docker.compose.service='))
    verified.append({**{k:row.get(k,'') for k in ('Names','State','Status')},'Labels':labels})
   data['containers']=verified
   doc['containers_verified']=True
  except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
   doc['containers_verified']=False
   doc['containers_error']=('timeout' if isinstance(exc,subprocess.TimeoutExpired) else
                            'missing' if isinstance(exc,FileNotFoundError) else
                            str(exc) if isinstance(exc,RuntimeError) else 'invalid')
 return data
def pool_swarm(cluster_script,service_names):
 swarm={}
 try:
  swarm['usage']=swarm_usage()
 except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired):
  pass
 if cluster_script:
  try:
    from contextlib import redirect_stdout
    from io import StringIO
    output=StringIO()
    try:
     with redirect_stdout(output):
      exec(cluster_script,{})
    except SystemExit:
     pass
    cluster=json.loads(output.getvalue())
    swarm['snapshot']=cluster
    swarm['signals']={}
    for service in cluster.get('services',[]):
     name=service.get('name')
     if not name:
      continue
     matching=sorted(t.get('id','')+'|'+t.get('image','') for t in cluster.get('tasks',[])
                     if t.get('service')==name and t.get('desired','').lower()=='running')
     swarm['signals'][name]={'image':service.get('image',''),'spec_version':service.get('spec_version'),
                             'update_state':service.get('update_state',''),'task_sig':'|'.join(matching)}
  except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired):
   pass
 return swarm
'''


def pool_script(docker_needed, swarm_needed, manager, service_names):
    names = sorted(name for name in set(service_names) if re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', name))
    script = NODE_STATS_HELPERS + POOL_HELPERS
    script += f'\nprint(json.dumps(pool_metrics({bool(docker_needed)!r},{bool(swarm_needed)!r},{bool(manager)!r},{SWARM_SNAPSHOT_SCRIPT!r},{names!r}),ensure_ascii=False))'
    return script
