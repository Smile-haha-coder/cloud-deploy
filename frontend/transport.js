(function(){
  if(window.__CDP_WEB_BRIDGE__)return;
  window.__CDP_WEB_BRIDGE__=true;
  window.__CDP_WEB_MODE__=true;
  window.__CDP_MACHINE_POOL__=true;
  document.documentElement.classList.add('cdp-web-mode');
  window.__CDP_WEB_API__=location.origin;
  var base=location.origin;
  let stream=null, reconnect=null, generation=0;
  let sessionRequest=null;
  const inFlight=new Map();
  const coalesce=new Set(['web_auth_login','web_auth_logout','get_app_info','get_config','get_sessions',
    'get_user_prefs','get_scheduler_status','get_upload_history','get_minio_xfer_history','get_deploy_history',
    'save_config','save_user_prefs','save_node_monitor','save_bastion_keepalive','request_bastion','create_bastion',
    'deploy','minio_upload','scheduler_run_job','bastion_keepalive_run','delete_bastion_requests',
    'delete_deploy_history','backup_config_now','send_ops_notify']);
  function stopEvents(){
    generation++;
    clearTimeout(reconnect);
    if(stream)stream.close();
    stream=null;
  }
  function expired(){
    stopEvents();
    window.dispatchEvent(new Event('cdp-auth-expired'));
  }
  function accountHeaders(headers={}){
    const account=window.cdpRequestAccount?.();
    return account?{...headers,'X-CDP-Account':encodeURIComponent(account)}:headers;
  }
  window.cdpAccountHeaders=accountHeaders;
  function getSession(){
    if(!sessionRequest){
      sessionRequest=fetch(base+'/api/auth/session',{cache:'no-store',headers:accountHeaders()}).then(response=>{
        if(response.status===401)return null;
        if(!response.ok)throw Error('会话状态不可用');
        return response.json();
      }).finally(()=>{sessionRequest=null});
    }
    return sessionRequest;
  }
  window.cdpWebSession=getSession;
  window.cdpSessionExpired=expired;
  function rpc(name, args, signal, onBatch){
    const body=JSON.stringify({method:name,args:Array.prototype.slice.call(args||[])});
    const account=window.cdpRequestAccount?.()||'';
    const key=JSON.stringify([account,body]);
    const shared=!signal&&(coalesce.has(name)||/^(get|list|save|delete|create|update|cancel|clear)_/.test(name));
    let request;
    if(shared){
      if(!inFlight.has(key))inFlight.set(key,send(name,body,account).finally(()=>inFlight.delete(key)));
      request=inFlight.get(key).then(value=>structuredClone(value));
    }else request=send(name,body,account,signal,onBatch);
    return window.CdpFeedback?.observe(request) || request;
  }
  async function readLogStream(response, onBatch, account, signal){
    const reader=response.body.getReader(), decoder=new TextDecoder();
    const fragments=[];
    let complete=false;
    try{
      while(true){
        const {value,done}=await reader.read();
        if(signal?.aborted)throw Error('查询已停止');
        if(account&&window.cdpRequestAccount?.()!==account)throw Error('登录账号已切换');
        const lines=decoder.decode(value,{stream:!done}).split('\n');
        const tail=done?'':lines.pop();
        if(lines.length && fragments.length){
          lines[0]=fragments.join('')+lines[0];
          fragments.length=0;
        }
        if(tail)fragments.push(tail);
        for(const line of lines){
          if(!line.trim())continue;
          const event=JSON.parse(line);
          if(event.ok===false || event.error)throw Error(event.error||'查询失败');
          if(event.ok===true && event.result){
            complete=true;
            return event.result;
          }
          onBatch(event);
        }
        if(done)throw Error('日志流中断，未收到查询统计');
      }
    }finally{
      if(!complete)await reader.cancel().catch(()=>{});
      reader.releaseLock();
    }
  }
  function send(name,body,account,signal,onBatch){
    const streamLogs=name==='query_terminal_business_logs' && typeof onBatch==='function' && typeof ReadableStream!=='undefined';
    return fetch(base+'/api/rpc',{
      method:'POST',
      headers:accountHeaders({'Content-Type':'application/json',...(streamLogs?{Accept:'application/x-ndjson'}:{})}),
      body,
      signal
    }).then(function(r){
      if(streamLogs && r.ok && r.body && r.headers.get('Content-Type')?.includes('application/x-ndjson'))return readLogStream(r,onBatch,account,signal);
      return r.text().then(function(text){
        if(account&&window.cdpRequestAccount?.()!==account)throw Error('登录账号已切换');
        var trimmed=(text||'').trim();
        var j=null;
        if(trimmed){
          try{ j=JSON.parse(trimmed); }
          catch(_){
            var snip=trimmed.replace(/\s+/g,' ').slice(0,140);
            var hint=/^</.test(trimmed)?('（收到 HTML，多为 404/网关页，请确认 Web 后端已启动）'):'';
            throw new Error('接口返回非 JSON (HTTP '+r.status+')'+hint+': '+snip);
          }
        }
        if(r.status===401||j?.code==='AUTH_REQUIRED')expired();
        if(j && j.ok===false && j.raise){
          var e=new Error(j.error||'rpc error');
          e.rpc=j;
          throw e;
        }
        if(!r.ok && !(j && typeof j==='object')) throw new Error('HTTP '+r.status);
        if(name==='web_auth_login'&&j?.result?.ok){stopEvents();connectEvents(true)}
        if(name==='web_auth_logout')stopEvents();
        if(j?.ok&&j.result?.ok!==false)window.CdpFeedback?.mutation?.(name);
        return j ? j.result : null;
      });
    });
  }
  var api=new Proxy({},{
    get:function(_, prop){
      if(prop==='then')return undefined;
      return function(){ return rpc(prop, arguments); };
    }
  });
  window.cdpBackend=api;
  window.cdpWebRpcWithSignal=(name,args,signal,onBatch)=>rpc(name,args,signal,onBatch);
  async function connectEvents(verified=false){
    const current=generation;
    try{
      if(!verified&&!await getSession()){
        if(current===generation&&window.__CDP_EVENT_SOURCE__)expired();
        return;
      }
      if(current!==generation)return;
      const es=stream=new EventSource(base+'/api/events');
      es.onopen=()=>{if(current===generation)window.onOpsInboxChanged?.()};
      es.onmessage=function(ev){
        const allowed=new Set(['onBackendSchedulerEvent','onOpsInboxChanged','onBastionProgress','onBastionResult','onDeployEvent',
          'onDownloadDone','onDownloadProgress','onSSHDisconnect','onSSHOutput','onSSHOutputBatch','onSwarmJobEvt',
          'onUploadDone','onUploadFileDone','onUploadProgress']);
        try{
          const message=JSON.parse(ev.data);
          if(allowed.has(message.event)&&Array.isArray(message.args)&&typeof window[message.event]==='function'){
            window[message.event](...message.args);
          }
        }catch(error){ console.error('[web-event]',error); }
      };
      es.onerror=function(){
        es.close();
        if(current===generation){stream=null;reconnect=setTimeout(connectEvents,1500)}
      };
      window.__CDP_EVENT_SOURCE__=es;
    }catch(e){
      if(current===generation)reconnect=setTimeout(connectEvents,3000);
    }
  }
  connectEvents();
  setTimeout(function(){
    try{ window.dispatchEvent(new Event('cdp-web-ready')); }catch(_){}
  }, 30);
})();
