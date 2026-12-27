(() => {
 const params=new URLSearchParams(location.search);
 for(const [k,v] of Object.entries({rows:16,machinePool:'yes',ops:'demo',nodeboard:'demo',notifyTemplates:'yes',dockerMenus:'yes',transfers:'dense'}))if(!params.has(k))params.set(k,v);
 history.replaceState(null,'',location.pathname+'?'+params+location.hash);
 const now=Date.now();
 const items=Array.from({length:26},(_,i)=>{
  const k=i%4,region=['AP','EU','NA'][i%3],role=i%2?'worker1':'manager',at=new Date(now-i*360000).toISOString();
  return {id:'preview-'+i,event:['内存使用率过高','CPU 使用率过高','根分区磁盘使用率过高','Swarm 副本不足'][k],kind:k===3?'swarm_restart':'resource',category:k===3?'swarm':'resource',service:k===3?'cloud_api':'',metric:['内存','CPU','磁盘','副本'][k],alert_level:['critical','important','normal'][i%3],state:i>8?'recovered':'open',status:i>8?'recovered':'alert',count:1,at,first_at:at,duration:'3 分 12 秒',value:['86%','94%','91%','2 / 3'][k],threshold:['80%','90%','85%','3 / 3'][k],region,machines:[{region,role,node:role,region_label:{AP:'亚太',EU:'欧洲',NA:'北美'}[region],ip:'192.0.2.'+(10+i),id:region+':'+role}],deliveries:[{ok:true,channel:'邮件',at,title:'模拟告警'}]};
 });
 const api=(name,args)=>{
  if(name==='save_user_prefs'){if(args[1]?.theme)localStorage.setItem('demo-appearance',JSON.stringify(args[1].theme));return {ok:true}}
  if(name==='get_dashboard_node_alerts')return {ok:true,alerts:items.slice(0,9),errors:[],updated_at:now};
  if(name==='get_ops_alert_controls')return {ok:true,windows:[],policies:[]};
  if(name==='list_ops_alert_records'){
   const page=+args[0]||1,size=+args[1]||20,filters=args.find(a=>a&&typeof a==='object')||{};
   const rows=items.filter(r=>(!filters.status||r.state===filters.status)&&(!filters.region||r.region===filters.region)&&(!filters.kind||r.category===filters.kind)&&(!filters.level||r.alert_level===filters.level));
   return {ok:true,items:rows.slice((page-1)*size,page*size),total:rows.length,pages:Math.ceil(rows.length/size),regions:{AP:'亚太',EU:'欧洲',NA:'北美'},states:{open:9,recovered:17,acknowledged:0,muted:0,suppressed:0,maintenance:0}}
  }
  if(name==='get_ops_alert_record'){
   const item=items.find(r=>r.id===args[0])||items[0],time=Math.floor(Date.parse(item.at)/1000),cpu=item.metric==='CPU'?94:31;
   const proc={name:'java',pid:3124,container_name:'cloud-api',cpu:cpu-6,mem:45,rss_kb:3774874,user:'app'};
   const node={...item.machines[0],sampled_at:time,containers_at:time,stats:{cpu,cores:8,mem:86,mem_used:7214203,mem_total:8388608,swap_used:320000,swap_total:2097152,disk_pct:91,disk_used:95420416,disk_total:104857600,net_tx_rate:10240,net_rx_rate:102400,uptime:1602345,os:'Linux 5.15.0 x86_64',load1:1.36,load5:1.64,load15:1.65},procs:[proc,{name:'nginx',pid:2654,cpu:1.6,mem:0.9,rss_kb:74752,user:'nginx',container_name:'nginx'}],cpu_top:[proc,{name:'dockerd',pid:985,cpu:3.8,mem:1.1,rss_kb:92274,user:'root'}],mounts:[{mount:'/',device:'/dev/vda1',type:'ext4',inode_pct:18,used_pct:91,used_kb:95420416,total_kb:104857600}],container_log_top:[{name:'cloud-api',path:'/var/log/cloud-api/app.log',used_kb:5242880}],containers:[{Names:'cloud-api',Status:'Up 2 days',Image:'demo/cloud-api:1.0'},{Names:'nginx',Status:'Up 8 days',Image:'nginx:1.24'}],container_stats:[{Name:'cloud-api',CPUPerc:'28%',MemUsage:'3.6GiB / 4GiB',MemPerc:'90%'},{Name:'nginx',CPUPerc:'1.6%',MemUsage:'73MiB / 1GiB',MemPerc:'7.1%'}]};
   return {ok:true,item,snapshot:{nodes:[node],service_evidence:{replicas_text:'2 / 3',tasks:[{name:'cloud_api.3',node:'worker1',error:'模拟任务异常'}]}},analysis:{machines:[{id:node.id,node:node.node,points:Array.from({length:16},(_,i)=>({at:time-(15-i)*60,cpu:cpu-15+i,memory:71+i,disk:76+i}))}]}};
  }
 };
 window.staticMock=api;
 window.fetch=async url=>{
  const path=String(url);
  if(path.endsWith('email_layouts.json'))return Response.json(window.demoEmail);
  if(path.endsWith('/api-docs/schema'))return Response.json({ok:true,regions:[],services:[],storage_business_ids:[],package_suffix:'-prod'});
  if(path.includes('/api/v1/api-test/')||path.includes('/api/v1/external'))return Response.json({ok:true,items:[],vars:[]});
  return Response.json({ok:false,error:'演示环境不执行真实请求'},{status:403});
 };
 document.addEventListener('DOMContentLoaded',()=>{
  const el=document.querySelector('#sb-mode-ind');if(el)el.textContent='模拟环境';
  const brand=document.querySelector('.ws-brand-caption');if(brand)brand.textContent='模拟环境 · 请勿输入真实凭据';
  const area=document.querySelector('.tb-acts,.tb-right');
  if(area){const b=document.createElement('b');b.textContent='模拟环境';b.style.cssText='color:var(--acc);white-space:nowrap;font-size:11px';area.prepend(b)}
 });
})();

window.demoEmail={"node_themes": {"classic": {"label": "经典蓝", "colors": {"#193553": "#193553", "#132d50": "#132d50", "#102a48": "#102a48", "#172d48": "#172d48", "#3274c8": "#3274c8", "#1760ac": "#1760ac", "#206abb": "#206abb", "#195eab": "#195eab", "#f1f5fa": "#f1f5fa", "#edf5ff": "#edf5ff", "#f4f7fb": "#f4f7fb", "#e3ebf4": "#e3ebf4", "#dde6ef": "#dde6ef", "#e5ecf6": "#e5ecf6"}}, "jade": {"label": "松石绿", "colors": {"#193553": "#104943", "#132d50": "#104943", "#102a48": "#104943", "#172d48": "#104943", "#3274c8": "#087e71", "#1760ac": "#087e71", "#206abb": "#087e71", "#195eab": "#087e71", "#f1f5fa": "#e6f6f1", "#edf5ff": "#e6f6f1", "#f4f7fb": "#eff7f4", "#e3ebf4": "#cde6df", "#dde6ef": "#cde6df", "#e5ecf6": "#cde6df"}}, "iris": {"label": "鸢尾紫", "colors": {"#193553": "#3e306c", "#132d50": "#3e306c", "#102a48": "#3e306c", "#172d48": "#3e306c", "#3274c8": "#7452ba", "#1760ac": "#7452ba", "#206abb": "#7452ba", "#195eab": "#7452ba", "#f1f5fa": "#f1edfd", "#edf5ff": "#f1edfd", "#f4f7fb": "#f6f4fc", "#e3ebf4": "#dfd9f2", "#dde6ef": "#dfd9f2", "#e5ecf6": "#dfd9f2"}}, "ink": {"label": "石墨灰", "colors": {"#193553": "#242b36", "#132d50": "#242b36", "#102a48": "#242b36", "#172d48": "#242b36", "#3274c8": "#526173", "#1760ac": "#526173", "#206abb": "#526173", "#195eab": "#526173", "#f1f5fa": "#eff1f4", "#edf5ff": "#eff1f4", "#f4f7fb": "#f4f5f6", "#e3ebf4": "#dce0e6", "#dde6ef": "#dce0e6", "#e5ecf6": "#dce0e6"}}, "amber": {"label": "琥珀金", "colors": {"#193553": "#724110", "#132d50": "#724110", "#102a48": "#724110", "#172d48": "#724110", "#3274c8": "#aa6517", "#1760ac": "#aa6517", "#206abb": "#aa6517", "#195eab": "#aa6517", "#f1f5fa": "#fff4dc", "#edf5ff": "#fff4dc", "#f4f7fb": "#fcf7ed", "#e3ebf4": "#eeddbd", "#dde6ef": "#eeddbd", "#e5ecf6": "#eeddbd"}}, "clay": {"label": "陶土橙", "colors": {"#193553": "#7d3928", "#132d50": "#7d3928", "#102a48": "#7d3928", "#172d48": "#7d3928", "#3274c8": "#bc5731", "#1760ac": "#bc5731", "#206abb": "#bc5731", "#195eab": "#bc5731", "#f1f5fa": "#fff0e6", "#edf5ff": "#fff0e6", "#f4f7fb": "#fff8f4", "#e3ebf4": "#f0d9c9", "#dde6ef": "#f0d9c9", "#e5ecf6": "#f0d9c9"}}, "rose": {"label": "暖玫瑰", "colors": {"#193553": "#77334c", "#132d50": "#77334c", "#102a48": "#77334c", "#172d48": "#77334c", "#3274c8": "#b04b70", "#1760ac": "#b04b70", "#206abb": "#b04b70", "#195eab": "#b04b70", "#f1f5fa": "#fcecf2", "#edf5ff": "#fcecf2", "#f4f7fb": "#fff7fa", "#e3ebf4": "#eed6df", "#dde6ef": "#eed6df", "#e5ecf6": "#eed6df"}}}, "scopes": {"node": "节点监控", "balance": "费用余额", "ssl": "证书预警", "test": "发版测试", "acceptance": "发版验收", "general": "系统通知"}, "icons": {"warning": {"label": "告警", "symbol": "⚠"}, "info": {"label": "信息", "symbol": "ℹ"}, "check": {"label": "完成", "symbol": "✓"}}, "logo": "<img src=\"{{logo_src}}\" alt=\"Logo\" height=\"26\" style=\"display:block;height:26px;width:auto;max-width:132px;object-fit:contain;margin:0 0 10px;border:0\">", "default_layout": "clean", "brand": "<div style=\"margin-top:7px;color:#6b7280;font-size:13px;line-height:1.5\">{{icon}}{{category}}</div>", "ssl_item": "<table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" style=\"width:100%;table-layout:fixed;margin:0;border-bottom:1px solid #eef1f4;color:#3d4754;line-height:1.5\"><tr><td style=\"padding:12px 10px;overflow-wrap:anywhere;word-wrap:break-word\"><div style=\"color:#58687d;font-size:12px\">{{env}}</div><div style=\"margin-top:2px;color:#1f2937;font-size:15px;font-weight:600\">{{host}}</div><div style=\"margin-top:3px;font-size:13px\">到期 {{expire_at}}</div><div style=\"margin-top:2px;color:#58687d;font-size:12px\">{{status}} · {{impact}}</div></td><td width=\"64\" valign=\"middle\" align=\"right\" style=\"background:#f7f8fa;padding:12px 10px;color:#58687d;font-size:12px;white-space:nowrap\"><div style=\"color:#995203;font-size:18px;font-weight:600;line-height:1\">{{days_left}}</div><div style=\"margin-top:3px\">天</div></td></tr></table>", "layouts": {"clouddeploy": {"label": "CloudDeploy · 云端简报", "canvas": "#edf3fa", "border": "#d7e4f2", "accent": "#1765bf", "header": "#ffffff", "title_color": "#11213d", "label_color": "#355373", "body_color": "#203651", "footer": "#f3f7fc", "muted": "#506784", "card_bg": "#ffffff", "card_header": "#f2f7fd", "table_head": "#eaf2fc", "heading_color": "#11213d"}, "clean": {"label": "清爽简洁", "canvas": "#f3f5f8", "border": "#e4e7ec", "accent": "#175cd3", "header": "#ffffff", "title_color": "#142944", "label_color": "#315d91", "body_color": "#24354a", "footer": "#f5f8fc", "muted": "#4d6078", "card_bg": "#ffffff", "card_header": "#edf4ff", "table_head": "#f3f7fc", "heading_color": "#142944"}, "navy": {"label": "深蓝商务", "canvas": "#f1f4f9", "border": "#d0d5dd", "accent": "#175cd3", "header": "#162d50", "title_color": "#ffffff", "label_color": "#c8defe", "body_color": "#20314a", "footer": "#f0f5fc", "muted": "#465c79", "card_bg": "#f8fbff", "card_header": "#eaf1fb", "table_head": "#e1eaf5", "heading_color": "#162d50"}, "warm": {"label": "柔和暖色", "canvas": "#f6f4f1", "border": "#e7e5e4", "accent": "#b54708", "header": "#ffffff", "title_color": "#292524", "label_color": "#57534e", "body_color": "#44403c", "footer": "#fafaf9", "muted": "#78716c", "card_bg": "#fffdf9", "card_header": "#f5eee5", "table_head": "#f5efe8", "heading_color": "#292524"}, "signal": {"label": "深夜信号", "canvas": "#e8eef6", "border": "#d5deea", "accent": "#e11d48", "header": "#0b1220", "title_color": "#f8fafc", "label_color": "#d3e3f7", "body_color": "#1e293b", "footer": "#f8fafc", "muted": "#60738b", "card_bg": "#ffffff", "card_header": "#f2f6fc", "table_head": "#f1f5f9", "heading_color": "#0f172a"}, "incident": {"label": "告警焦点", "canvas": "#fbf0ef", "border": "#ebd6d9", "accent": "#b62742", "header": "#401723", "title_color": "#fff7fa", "label_color": "#ffe1e7", "body_color": "#3d2534", "footer": "#fbf3f5", "muted": "#79515f", "card_bg": "#ffffff", "card_header": "#fdf3f6", "table_head": "#f9e9ee", "heading_color": "#402437"}, "report": {"label": "资源报告", "canvas": "#e9f4f2", "border": "#cee4df", "accent": "#087d76", "header": "#edfaf7", "title_color": "#103f3f", "label_color": "#145d59", "body_color": "#254b4d", "footer": "#f0f9f7", "muted": "#486d71", "card_bg": "#ffffff", "card_header": "#f0faf7", "table_head": "#e7f4f1", "heading_color": "#103f3f"}}, "timestamp": "<span class=\"cd-stamp\"><span> · </span>{{time}}</span>", "font_family": "Arial,'PingFang SC','Microsoft YaHei','Hiragino Sans GB',sans-serif", "responsive_css": "body{-webkit-text-size-adjust:100%;margin:0}table{border-spacing:0;mso-table-lspace:0;mso-table-rspace:0;max-width:100%}td,th,h1,div,a{overflow-wrap:anywhere;word-wrap:break-word}img{max-width:100%;height:auto}pre,code{white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere}.cd-scroll{max-width:100%;overflow-x:auto}.cd-content a{overflow-wrap:anywhere}.cd-table{border:1px solid #e6e9ef;border-collapse:collapse}.cd-table th,.cd-table td{border-bottom:1px solid #e6e9ef;padding:10px 12px}.cd-table th{background:#f5f7fa;color:#344459}.cd-table tbody tr:nth-child(even){background:#fafbfc}.cd-content th{font-weight:600;text-align:left}@media only screen and (max-width:620px){.cd-shell{padding:8px 4px!important}.cd-card{max-width:100%!important;border-radius:8px!important}.cd-pad{padding-left:16px!important;padding-right:16px!important}.cd-title{font-size:18px!important}.cd-content{padding-top:16px!important;padding-bottom:20px!important}.cd-content td,.cd-content th{white-space:normal!important;word-break:break-word}.cd-scroll{display:block!important;width:100%!important;overflow-x:auto!important;-webkit-overflow-scrolling:touch}.cd-stamp{display:block;margin-top:4px}.cd-stamp span{display:none}}@media only screen and (max-width:360px){.cd-pad{padding-left:12px!important;padding-right:12px!important}}", "markup": ["<table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" border=\"0\" bgcolor=\"{{canvas}}\" style=\"width:100%;table-layout:fixed;margin:0;padding:0;background:{{canvas}};font-family:Arial,'PingFang SC','Microsoft YaHei','Hiragino Sans GB',sans-serif;color:#263449;font-size:14px;line-height:1.7\">", "<tr><td align=\"center\" class=\"cd-shell\" style=\"padding:24px 12px\">", "<table role=\"presentation\" class=\"cd-card\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" border=\"0\" bgcolor=\"#ffffff\" style=\"width:100%;table-layout:fixed;max-width:720px;background:#ffffff;border:{{card_border}};border-radius:10px\">", "<tr><td class=\"cd-pad\" style=\"padding:24px 28px 20px;overflow-wrap:anywhere;border-bottom:1px solid #e6e9ef\">", "{{logo}}<h1 class=\"cd-title\" style=\"margin:0;color:#15243a;font-size:21px;font-weight:600;line-height:1.45;word-break:break-word\">{{title}}</h1>{{status}}", "</td></tr>", "<tr><td class=\"cd-pad cd-content\" style=\"padding:22px 28px 28px;color:#2e3c50;font-size:14px;line-height:1.75;word-wrap:break-word;overflow-wrap:anywhere\">{{content}}</td></tr>", "<tr><td class=\"cd-pad\" style=\"padding:14px 28px;border-radius:0 0 10px 10px;background:#fafbfc;border-top:1px solid #e6e9ef;color:#606e82;font-size:12px;line-height:1.5\">本邮件由 CloudDeploy 运维平台自动发送，请勿回复{{timestamp}}</td></tr>", "</table></td></tr></table>"], "milestones": {"test": {"title": "待测试 · {{service}} {{version}}", "instruction": "请根据本次变更完成验证，并记录测试结果及发现的问题。", "action_label": "填写测试记录", "markdown": "**请完成发布测试**\n\n- 服务：{{service}}\n- 版本：{{version}}\n- 发布：{{release_by}} · {{release_time}}\n\n### 待办\n请按本次变更逐项验证，并记录结果及发现的问题。\n{{action_link}}\n\n### 本次变更\n{{change_detail}}"}, "acceptance": {"title": "待验收 · {{service}} {{version}}", "instruction": "请核对测试结果与本次变更，并记录验收结论和备注。", "action_label": "填写验收记录", "markdown": "**请完成发布验收**\n\n- 服务：{{service}}\n- 版本：{{version}}\n- 发布：{{release_by}} · {{release_time}}\n\n### 待办\n请核对测试结果与发布变更，再填写验收结论。\n{{action_link}}\n\n### 测试结果\n{{test_results}}\n\n### 本次变更\n{{change_detail}}"}}, "milestone_email": {"release": "<p style=\"margin:0 0 15px;color:#69543f;font-size:12px;line-height:1.7\">发布人&nbsp; <strong>{{release_by}}</strong> &nbsp;·&nbsp; 发布时间&nbsp; {{release_time}}</p>", "action": "<table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" style=\"width:100%;margin:0 0 18px;background:#fcf2e4;border-left:4px solid #a94d0b;border-radius:6px\"><tr><td style=\"padding:12px 14px;color:#48331f\"><strong style=\"display:block;margin-bottom:4px\">待办事项</strong><div>{{instruction}}</div>{{button}}</td></tr></table>", "button": "<p style=\"margin:11px 0 1px\"><a href=\"{{url}}\" style=\"display:inline-block;padding:8px 15px;border-radius:6px;background:#a94d0b;color:#fff;text-decoration:none;font-size:13px;font-weight:bold\">{{label}} &rsaquo;</a></p>", "section": "<div style=\"margin:0 0 16px\"><h2 style=\"margin:0 0 8px;padding:0 0 6px;border-bottom:1px solid #e5d5c1;color:#48331f;font-size:15px;line-height:1.4\">{{heading}}</h2>{{content}}</div>", "entry": "<div style=\"padding:9px 0;border-bottom:1px solid #eee4d7\"><strong style=\"color:#48331f\">{{label}}</strong><div style=\"color:#5c4b3b;font-size:13px;line-height:1.65\">{{content}}</div></div>", "code": "<pre style=\"margin:5px 0;padding:8px;background:#faf4eb;border-radius:5px;color:#443426;font:12px/1.55 Consolas,monospace;white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere\">{{text}}</pre>", "comparison": "<table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" style=\"width:100%;table-layout:fixed;border-spacing:0;margin:6px 0\"><tr><td width=\"50%\" valign=\"top\" style=\"padding:8px;background:#fbefe6;border:1px solid #e8d5c6\"><strong>变更前</strong>{{before}}</td><td width=\"50%\" valign=\"top\" style=\"padding:8px;background:#edf5eb;border:1px solid #d5e4d2\"><strong>变更后</strong>{{after}}</td></tr></table>"}, "node_responsive_css": "body{-webkit-text-size-adjust:100%}table{max-width:100%}td,th,h1,div,a{overflow-wrap:anywhere;word-break:break-word}.cd-summary{table-layout:fixed}.cd-summary th:first-child{width:34%}.cd-node td{vertical-align:top}@media only screen and (max-width:560px){.cd-outer{padding:5px!important}.cd-panel{padding:11px!important;border-radius:10px!important}h1{font-size:17px!important;margin:7px 0!important}.cd-brand{font-size:16px!important}.cd-summary,.cd-summary tbody,.cd-summary tr{display:block!important;width:100%!important}.cd-summary thead{display:none!important}.cd-summary td{box-sizing:border-box;display:inline-block!important;padding:5px 2px!important;width:33.33%!important;vertical-align:top;text-align:left!important;border:0!important;font-size:12px!important}.cd-summary td:first-child{width:100%!important;padding-top:9px!important;border-top:1px solid #e1e7ef!important}.cd-summary td:first-child br{display:none}.cd-summary td:first-child span:last-child{margin-left:6px}.cd-summary td small{display:block!important;font-size:11px!important;line-height:16px!important;color:#64748b;margin-bottom:4px}.cd-summary td span{padding:0!important;background:transparent!important}.cd-big{font-size:19px!important}.cd-top td{padding:6px 2px!important;font-size:11px!important}.cd-tile{padding:7px!important}.cd-tile span{float:none!important;display:block!important}.cd-action{white-space:nowrap}.cd-action a{padding:6px!important}.cd-foot{padding:5px!important}}@media only screen and (max-width:560px){.cd-value{font-size:27px!important}} .cd-incident,.cd-incident table,.cd-incident td,.cd-incident th,.cd-incident a,.cd-incident h1,.cd-incident h3{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei UI','Microsoft YaHei','Noto Sans CJK SC',Arial,sans-serif!important;font-variant-numeric:tabular-nums}.cd-incident{font-size:14px;line-height:1.6;-webkit-text-size-adjust:100%}.cd-incident b,.cd-incident strong{font-weight:600}.cd-incident .cd-banner h1{font-size:26px!important;font-weight:700;line-height:1.35!important;letter-spacing:.01em}.cd-banner td{font-size:14px;line-height:1.6}.cd-banner td strong{font-size:36px!important;font-weight:700;letter-spacing:-.02em}.cd-incident .cd-pad>a{font-size:14px;font-weight:600;line-height:1.5}.cd-incident .cd-res td:first-child,.cd-incident .cd-lines td:first-child{font-weight:600;color:#1d344f}.cd-incident .cd-res td:nth-child(2) b{display:inline-block;min-width:3.8em;text-align:right}.cd-incident small{font-size:12px;line-height:1.6;color:#5c7089}.cd-incident *{box-sizing:border-box}.cd-incident img{max-width:100%;height:auto}@media(max-width:670px){.cd-incident .cd-pad{padding:12px!important}.cd-banner td{box-sizing:border-box;display:block;width:100%!important;padding:14px!important;text-align:left!important}.cd-banner td+td{padding-top:0!important}.cd-incident .cd-banner h1{font-size:21px!important;margin:12px 0 4px!important}.cd-banner td strong{font-size:30px!important}.cd-incident .cd-res td:nth-child(2) b{min-width:0;text-align:left}.cd-incident .cd-res,.cd-incident .cd-lines,.cd-incident .cd-res tbody,.cd-incident .cd-lines tbody{display:block;width:100%}.cd-incident .cd-res thead,.cd-incident .cd-lines thead{display:none}.cd-incident .cd-lines tr,.cd-incident .cd-res tr{display:block;padding:6px 0 9px;border-bottom:1px solid #dbe5f0}.cd-incident .cd-lines td,.cd-incident .cd-res td{display:block;width:auto!important;font-size:13px!important;text-align:right!important;padding:4px 8px!important;border:0!important;overflow:hidden}.cd-incident .cd-lines td:first-child,.cd-incident .cd-res td:first-child{background:#f1f5fa;color:#183656;font-weight:600;text-align:left!important;font-size:14px!important;padding:7px 8px!important;margin-bottom:3px}.cd-incident td small{display:block!important;float:left;margin-right:10px;font-size:12px!important;font-weight:400}.cd-incident td:first-child small{display:none!important}.cd-incident .cd-res .cd-meter{max-width:38%!important}}@media(max-width:359px){.cd-incident .cd-pad:first-child span{float:none!important;display:block}.cd-incident .cd-res td{font-size:12px!important}}.cd-incident{box-shadow:none!important;border-radius:10px!important;overflow-wrap:anywhere}.cd-incident h1{font-size:21px!important;font-weight:600!important;line-height:1.45!important}.cd-incident img{max-width:100%;height:auto}.cd-incident pre,.cd-incident code{white-space:pre-wrap;overflow-wrap:anywhere}.cd-incident .cd-scroll{max-width:100%;overflow-x:auto}@media only screen and (max-width:620px){.cd-outer{padding:8px 4px!important}.cd-incident .cd-pad{padding:16px 12px!important}.cd-incident h1{font-size:18px!important}.cd-incident a{box-sizing:border-box;max-width:100%;white-space:normal!important}}", "monitor_alerts": {"resource": {"name": "服务器资源", "description": "CPU、内存、磁盘、Docker 服务和 Swarm 共用这一套版式。告警项随指标变化，系统、容器和集群信息一并展示。", "layout": "v8", "email": ["<div style=\"display:none;max-height:0;overflow:hidden\">{{preheader}}</div>", "<div class=\"cd-outer\" style=\"padding:16px 10px;background:#f3f4f6\">", "<div class=\"cd-incident\" style=\"max-width:1060px;margin:0 auto;background:#ffffff;color:#1f2937;border:1px solid #e5e7eb;border-radius:12px;box-shadow:0 4px 14px rgba(15,23,42,.05)\">", "<div class=\"cd-pad\" style=\"padding:24px 26px 20px\">", "<h1 style=\"margin:0 0 8px;color:{{mail_color}};font-size:22px;line-height:1.4;font-weight:700\">{{focus_icon}} {{focus_node}} {{focus_event}}</h1>", "<div style=\"font-size:14px;color:#374151;line-height:1.8\"><b>{{time_label}}：</b>{{time}}</div>", "<div style=\"margin-top:14px;padding:12px 16px;border-radius:6px;background:{{mail_panel}};border-left:4px solid {{mail_color}}\">", "<table class=\"cd-reading\" role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"width:100%;border-collapse:collapse;table-layout:fixed\">", "<tr><td colspan=\"2\" style=\"color:{{mail_color}};font-size:16px;line-height:22px;font-weight:700\">{{focus_state}}</td></tr>", "<tr><td valign=\"middle\" style=\"color:#374151;font-size:13px;line-height:19px;padding:3px 0\">{{focus_reading_label}}</td>", "<td align=\"right\" valign=\"middle\" style=\"text-align:right;padding:3px 0;color:{{mail_color}};font-size:28px;font-weight:700;line-height:34px\">{{focus_value}}</td></tr>", "<tr><td style=\"font-size:13px;line-height:20px;color:#64748b\">{{headline}}</td>", "<td align=\"right\" style=\"text-align:right;font-size:13px;line-height:20px\">{{action_buttons_html}}</td></tr></table></div>", "<div aria-label=\"告警节点总览\">{{alert_items_html}}</div>", "<div aria-label=\"节点资源明细\">{{snapshot}}</div>", "<div style=\"margin-top:24px;padding-top:14px;border-top:1px solid #e5e7eb;text-align:center;color:#6b7280;font-size:12px;line-height:1.8\">规则：{{rule_name}}　·　重复通知间隔 {{cooldown}}<br>Cloud Deploy · 服务器监控自动通知</div>", "</div></div></div>"], "dingtalk": ["### {{ding_mark}} {{ding_level}} · {{ding_scope}}", "", "{{ding_identity}}**{{ding_headline}}**", "", "> 告警阈值：{{ding_threshold}} · {{ding_duration_status}}", "> ", "> {{ding_time_label}}：{{time}}", "", "---", "", "{{snapshot_image}}", "", "---", "", "> *告警冷却 {{cooldown}} · CloudDeploy*"], "dingtalk_service": ["### {{ding_mark}} {{ding_level}} · {{ding_scope}}", "", "{{ding_identity}}**{{ding_headline}}**", "", "> {{ding_condition}} · {{ding_duration_status}}", "> ", "> {{ding_time_label}}：{{time}}", "", "---", "", "{{snapshot_image}}", "", "---", "", "> *告警冷却 {{cooldown}} · CloudDeploy*"], "dingtalk_heartbeat": ["### {{ding_mark}} {{ding_level}} · {{ding_scope}}", "", "{{ding_identity}}**{{ding_headline}}**", "", "> {{ding_condition}}", "> ", "> {{ding_time_label}}：{{time}}", "", "---", "", "{{snapshot_image}}", "", "---", "", "> *告警冷却 {{cooldown}} · CloudDeploy*"], "previous_dingtalk": ["### {{ding_mark}} {{ding_level}} · {{ding_scope}}", "", "**{{ding_headline}}**", "", "> 告警阈值：{{ding_threshold}} · {{ding_duration_status}}", "> ", "> {{ding_time_label}}：{{time}}", "", "---", "", "#### {{ding_section}}", "", "{{ding_nodes}}", "", "---", "", "#### 监控详情", "", "{{snapshot_image}}", "", "---", "", "> *告警冷却 {{cooldown}} · CloudDeploy*"]}}, "wordmark": "<div style=\"font:bold 15px/1.4 Arial,sans-serif;color:#165bbe;margin-bottom:12px\">CloudDeploy</div>", "script_markup": ["<table role=\"presentation\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" border=\"0\" bgcolor=\"#f6f7f9\" style=\"width:100%;table-layout:fixed;margin:0;padding:0;background:#f6f7f9;font-family:Arial,'PingFang SC','Microsoft YaHei','Hiragino Sans GB',sans-serif;color:#263449;font-size:14px;line-height:1.7\">", "<tr><td align=\"center\" class=\"cd-shell\" style=\"padding:24px 12px\">", "<table role=\"presentation\" class=\"cd-card\" width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" border=\"0\" bgcolor=\"#ffffff\" style=\"width:100%;table-layout:fixed;max-width:1040px;background:#ffffff;border:1px solid #e7eaee;border-radius:10px\">", "<tr><td class=\"cd-pad cd-content\" style=\"padding:22px 28px 28px;color:#2e3c50;font-size:14px;line-height:1.75;word-wrap:break-word;overflow-wrap:anywhere\">{{content}}</td></tr>", "</table></td></tr></table>"]};

window.__CDP_WEB_MODE__=true;
window.__CDP_WEB_BRIDGE__=true;
window.__CDP_MACHINE_POOL__=new URLSearchParams(location.search).get('machinePool')==='yes';
document.documentElement.classList.add('cdp-web-mode');
const previewSessions=[];
const previewConnections=new Map(),previewNetExtra=[],previewNetRemoved=new Set(),previewCandidates=[],previewDismissed=new Set();
const previewSwarmRouting=new URLSearchParams(location.search).get('swarmRouting')==='yes';
const previewDockerMenus=new URLSearchParams(location.search).get('dockerMenus')==='yes';
const previewSshLaunches=[];
const previewStackFiles=new Map([['/opt/stacks/app.yml','services:\n  web:\n    image: nginx:1.27\n']]);
function previewDocker(role,region){
 const control=region==='CN'&&previewSwarmRouting?role==='worker1':role==='manager';
 const containers=previewDockerMenus?[{ID:'a57fa88d22ce',Names:'cloud_api.1.preview',Image:'app:1',Status:'Up 2 hours',State:'running',CreatedAt:'2026-11-26 10:00:00'}]:[];
 return {available:true,version:'27.3.1',containers,images:[],stats:[],
   networks:[{ID:'net-preview',Name:'app_backend',Driver:'overlay',Scope:'swarm'}],
   volumes:[{Name:'service_data',Driver:'local',Scope:'local'}],
   swarm:{active:region!=='CN'||role!=='manager',control,node_id:'n-'+role,nodes:[],services:control?[{Name:'cloud_api',Mode:'replicated',Replicas:'2/2',Image:'app:1'}]:[],stacks:control?[{Name:'cloud'}]:[]}};
}
let previewSyncCalls=0;
let previewRequests=['created','reused','failed','created'].map((status,i)=>({id:'preview-request-'+i,user_id:'preview',region:i%2?'EU':'AP',role:i%2?'worker1':'manager',mode:i%2?'reuse_or_create':'create',status,duration_ms:800+i*235,at:new Date(Date.now()-i*900000).toISOString(),expire_time:new Date(Date.now()+3600000).toISOString(),session_id:'preview-session-'+i,session_name:'cdp-'+(i%2?'EU-worker1':'AP-manager'),error:status==='failed'?'OCI 创建失败（隔离演示）':''}));
let previewActive=0,previewMaxActive=0,previewSnapshotCalls=0;
const previewNodeMetricReads=[];
const previewRowCount=Math.min(120,Math.max(1,Number(new URLSearchParams(location.search).get('rows'))||1));
function previewConfig(){
 const c=JSON.parse(JSON.stringify(DEF_CFG));
 c.users=[{id:'preview',login:'demo',name:'演示用户',password:'',role_id:'admin',enabled:true,user_ocid:'preview-user',tenancy_ocid:'preview-tenancy',fingerprint:'preview',key_file:'preview.pem'}];
 c.roles=[{id:'admin',name:'管理员',perms:['*'],builtin:true}];
 c.global.active_user_id='preview';
 if(previewRowCount>1)c.users.push(...Array.from({length:previewRowCount},(_,i)=>({id:'demo-'+i,login:'operator'+i,name:'演示运维 '+(i+1),password:'',role_id:'ops',enabled:true})));
 const params=new URLSearchParams(location.search);
 if(params.get('nodeboard')==='demo')c.nodeboard={version:2,selected:['m:AP:manager','m:EU:manager','m:NA:manager'],interval:5000,updated_at:1};
 if(params.get('nodeboard')==='fallback')c.nodeboard={version:2,selected:['m:AP:manager','m:AP:worker1','m:EU:manager','m:NA:worker1'],interval:5000,updated_at:2};
 c.theme={preset:params.get('theme')||'cloud',accent:'',font:'clarity'};
 if(params.get('role')==='readonly'){c.users[0].role_id='readonly';c.roles.push({id:'readonly',name:'只读',perms:['dashboard','opsmon','logs']})}
 c.deploy.services=['cloud-api','cloud-web'];
 c.terminal.ssh_hosts=[{id:'preview-build',name:'构建服务器',host:'build.example.invalid',port:22,user:'deploy',auth_mode:'key',key_file:'preview.pem',folder:'发布环境'}];
 c.deploy.oneclick={src_host_id:'preview-build',remote_dir:'/opt/packages',minio_code:'minio_shared'};
 c.upload.minio_configs={minio_shared:{name:'演示 MinIO',endpoint:'storage.example.invalid',bucket:'release',access_key:'preview',secret_key:'preview',secure:true}};
 c.upload.default_minio_code='minio_shared';
 c.ops_monitor.oracle_balance.last_result={ok:true,availableBalance:12840.50,accountBalance:15000,unsettledBillAmt:2159.50,currencyCode:'CNY',company:'演示工作空间',checkedAt:'2026-11-09 19:00:00'};
 c.ops_monitor.ssl.domains=[{id:'ssl-demo',name:'业务网关',host:'api.example.invalid',port:443,enabled:true,days_left:86,expire_at:'2027-02-03 00:00:00',last_check:'2026-11-09 19:00:00',ok:true,status:'正常'}];
 if(params.get('notifyTemplates')==='yes'){
   c.ops_monitor.notify.accounts=[{id:'preview-email',type:'email',name:'运行通知邮件',enabled:true}];
   c.ops_monitor.notify.templates_initialized=true;
   c.ops_monitor.notify.templates=[{
     id:'tpl_ssl_default',scope:'ssl',name:'SSL 到期默认模板',title_tpl:'默认证书告警',
     body_tpl:'{{detail}}',item_tpl:'{{index}} {{host}}',email_layout:'clean',
   }];
   c.ops_monitor.ssl.alert_rules=[
     {id:'ssl-custom',name:'旧版证书告警',scope:'all',alert_days:90,notify_ways:[
       {id:'way-custom',account_id:'preview-email',title_tpl:'旧证书标题',body_tpl:'旧证书正文 {{detail}}',item_tpl:'{{index}} 旧条目 {{host}}'},
     ]},
     {id:'ssl-default',name:'默认证书告警',scope:'all',alert_days:90,notify_ways:[
       {id:'way-default',account_id:'preview-email'},
     ]},
   ];
 }
 c.ops_monitor.ssl_cert={
   mother:{region:'AP',machine_id:'AP:manager',role:'manager',sudo:true},
   container:{name:'acme.sh',fingerprint:'bc42a742f9d1e012'},
   ca_server:'letsencrypt',
   account_email:'ops@example.invalid',
   dns_creds:[{id:'dns_ali',api:'dns_ali',env:{Ali_Key:'demo',Ali_Secret:'demo'}}],
   issues:[
     {id:'iss_prod',name:'生产环境证书',enabled:true,dns_api:'dns_ali',domains:['demo.example.invalid','*demo.example.invalid'],keylength:'ec-256',last_issued_at:'',last_issue_ok:null},
     {id:'iss_pre',name:'预发环境证书',enabled:true,dns_api:'dns_ali',domains:['demo.example.invalid','*demo.example.invalid'],keylength:'ec-256',last_issued_at:'2026-11-25 14:06:16',last_issue_ok:true},
   ],
   issue_history:[
     {id:'ih_pre_1',at:'2026-11-25 14:06:16',issue_id:'iss_pre',name:'预发环境证书',domains:['demo.example.invalid','*demo.example.invalid'],ok:true,cleaned:false,source:'auto',synced_count:7,local_dir:'bin/cache/ssl_issued/demo.example.invalid',remote_cert_dir:'/acme.sh/demo.example.invalid_ecc'},
   ],
   replace_jobs:[],
 };
 c.global.bastion_keepalive={enabled:true,start_time:'08:00',end_time:'23:59',renew_minutes:30,machine_ids:['AP:manager'],owner_user_id:'preview'};
 c.global.config_backup.enabled=true;
 c.ops_monitor.oracle_balance.url='';c.ops_monitor.oracle_balance.token='';c.ops_monitor.oracle_balance.auto.enabled=true;
 c.ops_monitor.ssl.auto.enabled=true;
 const regions=[['AP','亚太新加坡','10.0.1'],['EU','欧洲法兰克福','10.0.2'],['NA','北美圣何塞','10.0.3']];
 if(previewSwarmRouting)regions.push(['CN','中国','10.0.4']);
 for(const [code,name,ip] of regions){
   c.regions[code]={name,type:'bastion',bastion_ocid:'preview',bastion_host:'bastion.example.invalid',ssh_user:'ubuntu',key_file:'preview.pem',machines:['manager','worker1','worker2'].map((role,i)=>({role,deploy_role:i===0?'manager':'worker',ip:ip+'.'+(10+i),machine_ocid:'preview-'+code+'-'+role}))};
 }
 if(previewSwarmRouting)c.regions.CN.machines.push({role:'pre',ip:'10.0.4.13'});
 if(params.get('machines')==='many'){
   for(const [code,rd] of Object.entries(c.regions)){
     const ip=rd.machines[0].ip.split('.').slice(0,3).join('.');
     rd.machines.push(...Array.from({length:10},(_,i)=>({role:'worker'+(i+3),deploy_role:'worker',ip:ip+'.'+(i+13),machine_ocid:'preview-'+code+'-extra'+i})));
   }
 }
 if(params.get('uploads')==='dense'){
   for(let i=0;i<15;i++){
     const code=i<3?['AP','EU','NA'][i]:'REGION'+(i+1);
     if(!c.regions[code])c.regions[code]={...c.regions.AP,name:'演示大区 '+(i+1)};
     c.upload.minio_configs['minio-'+(i+1)]={name:'演示 MinIO '+(i+1),endpoint:'storage-'+(i+1)+'.example.invalid',bucket:'release',access_key:'preview',secret_key:'preview',secure:true};
   }
 }
 if(!previewSessions.length){
   const sessions=params.get('ops')==='demo'?['AP','EU','NA'].flatMap(region=>['manager','worker1','worker2'].map(role=>[region,role,location.hash==='#servers'?({manager:6570000,worker1:4590000,worker2:1050000})[role]:7200000])):[['AP','manager',7200000],['AP','worker1',900000],['EU','manager',3600000],['NA','worker1',5400000]];
   if(previewSwarmRouting)for(const role of ['manager','worker1','worker2'])sessions.push(['CN',role,7200000]);
   for(const [region,role,left] of sessions){
     previewSessions.push({id:region+role,region,role,session_name:'cdp-'+region+'-'+role,bastion_config_id:region+':'+role,session_ocid:'preview-'+region+role,create_time:new Date(Date.now()-(location.hash==='#servers'?7200000-left:3600000)).toISOString(),expire_time:new Date(Date.now()+left).toISOString(),applied_by:'demo',applied_by_id:'preview',owner_user_id:'preview',local_applied_by:'demo',local_applied_by_id:'preview',local_request_id:'bas_preview_'+region.toLowerCase()+'_'+role,ownership_verified:'created',synced_at:new Date().toISOString(),lifecycle_state:'ACTIVE',source:'oci',ip:c.regions[region].machines.find(m=>m.role===role).ip});
   }
 }
 return c;
}
let previewSaved=null;
let previewMachinePoolSettings={mode:'all',machine_ids:[],revision:0,collection_interval_seconds:60,refresh_interval_seconds:15,
  archive_interval_seconds:30,archive_batch_size:1000};
// Script management examples are isolated to this browser tab.
const demoScriptEpoch=Math.floor(Date.now()/1000);
const demoDbJobs=[
 {name:'订单库每日备份',database:'orders',kind:'backup',role:'worker1',clock:'02:00',status:'healthy'},
 {name:'报表库清理',database:'reports',kind:'sql',role:'worker2',clock:'03:00',status:'failed'}
].map((j,i)=>({...j,id:String(i+1).repeat(32),region:'AP',target_label:'亚太新加坡 / '+j.role,
  clocks:[j.clock],timeout:30,enabled:true,install_attempted:true,retain_count:7,defaults:'/etc/mysql/client.cnf',
  sql:j.kind==='sql'?'SELECT CURRENT_DATE;':'',backup_directory_ready:!i,backup_destination:'/srv/backups/orders',
  state:{status:j.status,exit_code:i,finished_at:demoScriptEpoch-1800*(i+1),checked_at:demoScriptEpoch-60}}));
const demoMachines=[['AP','manager','archive','0 3 * * *','success'],['AP','worker1','billing.py','','success'],
 ['NA','manager','inspect','*/10 * * * *','running'],['EU','worker2','cache-clean','','idle']].map(([region,role,name,cron,status],i)=>({
 region,role,checked_at:demoScriptEpoch-20,files:[{name,source:'/opt/jobs/'+name+(i===1?'':'.sh'),managed:i===3?'':'/cloud/deploy/monitor/script/'+name+'/job.sh',mtime:demoScriptEpoch-700,auto:!!cron,cron:cron?[cron+' /cloud/deploy/monitor/script/'+name+'/run.sh']:[],last_run:i>1?'':String(demoScriptEpoch-3600),last_exit:i>1?null:0,running:status==='running',
 status,finished_at:i>1?0:demoScriptEpoch-3600,exit_code:i>1?null:0,content:i===1?'print("billing: 7 days")':'#!/bin/sh\necho "task finished"',different:i===1}],logs:[],results:[]}));
function previewScriptCall(name,args){
 const db=name==='database_cron_ops';
 const [region,role]=args;
 const action=db?args[0]:args[2],data=db?args[1]||{}:{},key=db?data.id:args[3],content=args[4]||'';
 const ok={ok:true},fail=error=>({ok:false,error});
 if(action==='inventory')return {...ok,items:demoMachines};
 if(db&&action==='list')return {...ok,items:demoDbJobs,permissions:['read','create','update','delete'],daily_check_hour:3};
 if(db&&['test_connection','test'].includes(action))return {...ok,source:'local'};
 let target=demoMachines.find(t=>t.region===region&&t.role===role);
 if(!db&&!target){target={region,role,files:[],logs:[],results:[],checked_at:demoScriptEpoch};demoMachines.push(target)}
 if(action==='list')return {...ok,...target};
 if(action==='sync_all')return {...ok,items:target.files};
 const items=db?demoDbJobs:target.files;
 let item=items.find(v=>db?v.id===key:v.name===key);
 if(action==='save'||action==='create'){
   if(action==='create'&&item)return fail('已存在同名脚本');
   if(!item){item=db?{id:String(Date.now()).padStart(32,'0'),state:{status:'draft'}}:{name:key};items.push(item)}
   Object.assign(item,db?data:{managed:'/cloud/deploy/monitor/script/'+key+'/job.sh',content,mtime:Math.floor(Date.now()/1000)});
   return {...ok,item};
 }
 if(!item)return fail('未找到模拟脚本');
 const state=db?item.state:item;
 const title=item.name;
 const entry={name:db?'orders.sql.gz':'report.csv',path:db?'/srv/backups/orders/orders.sql.gz':'/cloud/deploy/monitor/result/'+title+'/report.csv',size:32768,mtime:demoScriptEpoch-45,modified_at:demoScriptEpoch-45};
 const text=state.exit_code?'[ERROR] 磁盘空间不足，退出码 1':'[INFO] '+title+'\n[INFO] 处理 862 条记录\n[INFO] 完成';
 switch(action){
   case 'directory':return {...ok,path:item.backup_destination,directory:item.backup_destination};
   case 'get':case 'check':return {...ok,item,state,status:state.status};
   case 'status':return {...ok,status:{running:item.status==='running',scheduled:item.auto,cron:item.cron.join('\n'),last_exit:item.last_exit,last_run:item.last_run}};
   case 'logs':return {...ok,text,entries:[{name:'1798329600-ABC123.log',size:181,modified_at:demoScriptEpoch-45}],name:'1798329600-ABC123.log',state};
   case 'artifacts':return {...ok,items:[entry],data:[],results:[entry],logs:[{name:'job.log',size:181,mtime:demoScriptEpoch-45}]};
   case 'read':{const value=args[5]==='log'?text:args[5]==='result'?'date,count\n2026-12-27,862':item.content;return {...ok,content:value,text:value}}
   case 'compare':{
     const managed=item.content||item.sql||'orders',source=item.different?'print("billing: 30 days")':managed;
     return {...ok,item,comparison:{status:'in_sync',details:[],checked_at:demoScriptEpoch},same:!item.different,equal:!item.different,managed,source:item.source,managed_content:managed,source_content:source};
   }
   case 'run':
     state.status='running';state.running=true;state.started_at=Math.floor(Date.now()/1000);
     setTimeout(()=>Object.assign(state,{status:db?'healthy':'success',running:false,last_run:String(Math.floor(Date.now()/1000)),last_exit:0,finished_at:Math.floor(Date.now()/1000),exit_code:0}),4200);
     return {...ok,item,state,status:state.status};
   case 'schedule':item.cron=[JSON.parse(content).cron];item.auto=true;return ok;
   case 'unschedule':item.cron=[];item.auto=false;return ok;
   case 'pause':item.enabled=false;state.status='disabled';return {...ok,item};
   case 'apply':case 'sync':case 'push':case 'pull':case 'relink':
     if(db){item.enabled=item.install_attempted=true;state.status='waiting'}
     else{item.managed='/cloud/deploy/monitor/script/'+item.name+'/job.sh';if(action==='pull'&&item.different)item.content='print("billing: 30 days")';item.different=false}
     return {...ok,item};
   case 'delete_prepare':case 'remove_remote':
     if(state.status==='running')return fail('请等待执行结束');
     item.demoReceipt='demo-'+key;item.cleanup_pending=true;item.enabled=false;item.auto=false;item.cron=[];
     return {...ok,remote_verified:true,verified:true,delete_token:item.demoReceipt,receipt:item.demoReceipt};
   case 'delete':
     if(!item.demoReceipt||(db?data.delete_token!==item.demoReceipt:!content.includes(item.demoReceipt)))return fail('请先核验远端清理结果');
     items.splice(items.indexOf(item),1);return ok;
   default:return fail('此操作未提供模拟数据');
 }
}
window.cdpBackend=new Proxy({}, {get:(_,name)=>async (...args)=>{
 if(name==='monitor_script_ops'||name==='database_cron_ops')return previewScriptCall(name,args);
 const data=window.staticMock(name,args);if(data!==undefined)return data;
 if(name==='get_machine_pool_settings'){
   const settings=previewMachinePoolSettings;
   document.documentElement.dataset.previewPoolSettingsReads=String(Number(document.documentElement.dataset.previewPoolSettingsReads||0)+1);
   const latest=new Date().toISOString();
   return {ok:true,settings,running:true,interval_seconds:settings.collection_interval_seconds,
     archive:{state:'running',pending:7,archived_at:latest},items:[
     {id:'1',role:'manager',ip:'10.0.1.10',state:'online',reason:'',attempted_at:latest,sampled_at:latest},
     {id:'2',role:'worker1',ip:'10.0.1.11',state:'disconnected',reason:'连接或采集超时',attempted_at:'2026-11-24T02:00:04Z',sampled_at:'2026-11-24T02:00:01Z'},
     {id:'3',role:'worker2',ip:'10.0.1.12',state:'disconnected',reason:'无有效堡垒机会话'}
   ].map(row=>{
     const enabled=settings.mode==='all'||settings.mode==='selected'&&settings.machine_ids.includes(row.id);
     return {...row,region:'AP',region_name:'亚太新加坡',supported:true,enabled,state:enabled?row.state:'disabled'};
   })};
 }
 if(name==='get_machine_pool_logs'){
   return {ok:true,live_available:true,items:[{attempted_at:'2026-11-24T02:00:04Z',state:'error',
     reason:args[1]?'历史采集超时':'实时采集超时'}]};
 }
 if(name==='save_machine_pool_settings'){
   const value=args[0];
   if(value.revision!==previewMachinePoolSettings.revision)return {ok:false,code:'stale_settings',error:'配置已更新'};
   previewMachinePoolSettings={...value,revision:value.revision+1};
   return {ok:true,settings:previewMachinePoolSettings};
 }
 if(name==='get_machine_pool_snapshots'){
   document.documentElement.dataset.previewPoolReads=String(Number(document.documentElement.dataset.previewPoolReads||0)+1);
   const roles=['manager','worker1','worker2'];
   const snapshot={ok:true,active:true,state:'active',local:{node_id:'pool-manager'},networks:[],
     nodes:roles.map((role,i)=>({id:'pool-'+role,hostname:role,addr:'10.0.1.'+(i+10),role:i?'worker':'manager',manager:!i,status:'ready'})),
     services:[{id:'svc1',name:'cloud_api',replicas:'2/2',image:'app:1',mode:'replicated'}],
     tasks:[{id:'pool-t1',node:'worker1',service:'cloud_api',current:'Running',desired:'Running',image:'app:1'},
            {id:'pool-t2',node:'worker2',service:'cloud_api',current:'Running',desired:'Running',image:'app:1'}]};
   const board=new URLSearchParams(location.search).get('nodeboard');
   const targets=(args[0]||[]).filter(target=>board!=='fallback'||target.region!=='NA');
   return {ok:true,items:targets.map(target=>{
     const ix=roles.indexOf(target.role),sampled_at=Math.floor(Date.now()/1000);
     if(board==='fallback'&&target.region==='EU')return {...target,managed:false,state:'disabled',reason:'机器未启用后台采集'};
     if(board==='fallback'&&target.role==='worker1')return {...target,managed:true,state:'waiting'};
     if(board==='demo'&&target.region==='EU')return {...target,source:'redis',state:'error',reason:'无有效堡垒机会话'};
     const stale=board==='demo'&&target.region==='NA';
     const redisSnapshot=target.region==='CN'&&previewSwarmRouting?
       {...snapshot,ok:false,active:false,error:'过期的 Swarm 状态'}:snapshot;
     return {...target,state:stale?'stale':'ok',source:'redis',reason:stale?'实时采样已过期':'',sampled_at:sampled_at-(stale?45:0),
       ...(args[3]==='docker'?{resources:{docker:previewDocker(target.role,target.region)},resources_at:sampled_at}:{}),
       stats:{ssh_channel_ms:({AP:43,EU:167,NA:198}[target.region]||9)+ix*3+(targets.length===1?sampled_at%7:0),ssh_channel_at:sampled_at,cpu:20+ix,mem_total:16*1048576,mem_used:(6+ix)*1048576,disk_total:128*1048576,disk_used:64*1048576,cores:8,hostname:target.role},
       swarm:{collected_at:sampled_at,snapshot:args[1]&&ix===0?redisSnapshot:undefined,usage:{node_id:'pool-'+target.role,
         tasks:ix>0?[{task_id:'pool-t'+ix,service:'cloud_api',memory_bytes:ix*1048576}]:[]}}};
   })};
 }
 if(name==='get_config'){
   document.documentElement.dataset.previewConfigReads=String(Number(document.documentElement.dataset.previewConfigReads||0)+1);
   const cfg=previewSaved||previewConfig();try{cfg.theme=JSON.parse(localStorage.getItem('demo-appearance'))||cfg.theme}catch{}return cfg;
 }
 if(name==='get_sessions')return previewSessions;
 if(name==='ssh_list_dir_direct'){const dir=String(args[1]||'/opt/packages').replace(/\/$/,'');return {ok:true,dirs:[{name:'archive',path:dir+'/archive',mtime:1794240000}],files:Array.from({length:Math.max(8,previewRowCount)},(_,i)=>({name:(i%2?'cloud-web':'cloud-api')+'-prod_2026.11.'+(i+1)+'.tar.gz',path:dir+'/'+(i%2?'cloud-web':'cloud-api')+'-prod_2026.11.'+(i+1)+'.tar.gz',size:10485760+i*1024,mtime:1794240000-i*600}))}}
 if(name==='list_release_versions')return {ok:true,dir:'/cloud/deploy/package/release/'+args[1],manager:'manager',versions:['2026.11.9','2026.11.8'].map(ver=>({ver,file:args[1]+'-prod_'+ver+'.tar.gz'}))};
 if(name==='check_release_images'){const ok=new URLSearchParams(location.search).get('imagecheck')!=='fail';return {ok,image:args[1]+':'+args[2],results:[{role:'worker1',ip:'10.0.1.11',ok,image:args[1]+':'+args[2]}]}}
 if(name==='get_deploy_history')return Array.from({length:previewRowCount},(_,i)=>{const row={id:'demo-release-'+i,kind:'deploy',region:'AP',region_name:'亚太新加坡',start:'2026-11-09T09:30:00Z',end:'2026-11-09T09:36:40Z',phase:'ready',status:'ok',services:{'cloud-api':'2026.11.'+(i+1)},machines:['manager','worker1'],summary:'演示发布记录 '+(i+1)};if(i===0)row.config_compares=[{kind:'swarm',svc:'cloud-api',ver:'2026.11.1',path:'/opt/cloud/swarm.yml',role:'manager',state:'已确认',before:'image: cloud-api:1\\nreplicas: 1\\n',after:'image: cloud-api:2\\nreplicas: 2\\n',before_exists:true,after_exists:true}];return row});
 if(name==='get_upload_history')return previewRowCount>1?Array.from({length:previewRowCount},(_,i)=>({id:'demo-upload-'+i,time:'2026-11-09T09:30:00Z',rgn:'AP',files:[{name:'cloud-api-prod_'+(i+1)+'.tar.gz',size:1048576,url:'https://storage.example.invalid/release/demo-'+i+'.tar.gz',ok:true,status:'done'}]})):[];
 if(name==='get_minio_xfer_history'||name==='get_recent_logs')return [];
 if(name==='ssh_fs_xfer_list')return {ok:true,items:new URLSearchParams(location.search).get('transfers')==='dense'?Array.from({length:18},(_,i)=>({id:'preview-xfer-'+i,kind:i%2?'up':'down',status:i%5===0?'err':'ok',pct:i%5===0?34:100,name:'cloud-api-prod_2026.11.'+(i+1)+'.tar.gz',machine:'AP · worker1',host:'10.0.1.11',region:'AP',role:'worker1',via:'bastion',size:10485760,done:i%5===0?3565158:10485760,src:'/opt/packages/release-'+i+'.tar.gz',dst:'D:/Preview/release-'+i+'.tar.gz',t0:Date.now()-120000-i*300000,t1:Date.now()-60000-i*300000,error:i%5===0?'连接中断（隔离演示）':''})):[]};

 if(name==='get_scheduler_status')return {ok:true,running:true,timezone:'Asia/Shanghai',interval_sec:15,last_tick_at:Date.now()/1000,bastion_pending:0,jobs:{},history:[{job:'opsmon:preview',at:'2026-11-09 18:30:00',ok:true,result:{balance:{ok:true},ssl:{ok:true}}},{job:'config_backup',at:'2026-11-09 18:00:00',ok:true,result:{file:'config_backup_demo.json'}}]};
 if(name==='sync_bastion_sessions'){
   document.documentElement.dataset.previewSyncCalls=String(++previewSyncCalls);
   const mode=new URLSearchParams(location.search).get('sync');
   const regions=(args[0]?[args[0]]:['AP','EU','NA']);
   previewSessions.filter(row=>regions.includes(row.region)).forEach(row=>row.synced_at=new Date().toISOString());
   const issues=mode==='denied'?[{region:regions[0],code:'audit_access',severity:'warning',message:'OCI 审计记录不可读取，暂不能核验未知会话',action:'请管理员确认该堡垒机所在区间的 read audit-events 权限及资源范围。',detail:'403 NotAuthorizedOrNotFound（隔离演示）'}]:[];
   if(mode==='info'||mode==='denied')regions.forEach(region=>issues.push({region,code:'unverified',severity:'info',message:'2 个会话归属尚未确认，未导入',action:'可能由其他人申请或审计记录尚未就绪；无需修改密钥，可稍后重试。'}));
   previewCandidates.splice(0,previewCandidates.length,...((mode==='denied'||mode==='info')?[...regions.map(region=>({id:'preview-unverified-'+region,region,role:'worker2',session_name:'legacy-'+region+'-worker2',ip:'10.0.'+(region==='AP'?1:region==='EU'?2:3)+'.12',can_confirm:true,key_matches:true,create_time:new Date(Date.now()-600000).toISOString(),expire_time:new Date(Date.now()+3600000).toISOString(),session_ttl_in_seconds:4200})),...regions.filter(region=>region==='AP').map(region=>({id:'preview-invalid-'+region,region,role:'worker1',session_name:'旧密钥会话',ip:'10.0.1.11',can_confirm:false,reason:'SSH 公钥与当前大区配置不匹配'}))].filter(item=>!previewDismissed.has(item.region+':'+item.id)):[]));
   const synced=previewSessions.filter(s=>!args[0]||s.region===args[0]);
   return {ok:true,unverified_candidates:previewCandidates.slice(),count:synced.length,sessions:previewSessions,synced_at:new Date().toISOString(),issues,skipped_count:issues.filter(i=>i.code==='unverified').length*2,origin_counts:{local_current_user:synced.length,local_system_user:0,oci_current_user:0,manual:0,cached:0},region_results:regions.map(region=>{const count=previewSessions.filter(row=>row.region===region).length;return{region,ok:true,count,skipped_count:mode==='info'||mode==='denied'?2:0,origin_counts:{local_current_user:count,local_system_user:0,oci_current_user:0,manual:0,cached:0}}})};
 }


 if(name==='ssh_connect'||name==='ssh_connect_direct'){
   const region=name==='ssh_connect'?args[1]:args[9]||'AP',role=name==='ssh_connect'?args[2]:args[10]||'build';
   const interactive=(name==='ssh_connect'?args[7]:args[11])!==false;
   previewConnections.set(args[0],{id:args[0],region,role,interactive,ip:name==='ssh_connect_direct'?args[1]:'10.0.'+(region==='EU'?2:region==='NA'?3:region==='CN'?4:1)+'.'+(role==='manager'?10:role==='worker1'?11:12)});
   previewSshLaunches.push({region,role,interactive});
   document.documentElement.dataset.previewSshLaunches=JSON.stringify(previewSshLaunches);
   document.documentElement.dataset.previewConnections=String(previewConnections.size);
   return {ok:true};
 }
 if(name==='ssh_connections')return [...previewConnections.values()].filter(row=>row.interactive);
 if(name==='ssh_disconnect'){previewConnections.delete(args[0]);return {ok:true}}
 if(name==='ssh_stack_file'){
   const [,action,path,stack,content]=args;
   if(action==='read'){
     if(!previewStackFiles.has(path))return {ok:false,error:'远程文件不存在'};
     return {ok:true,path,content:previewStackFiles.get(path)};
   }
   if(action==='save'){previewStackFiles.set(path,content);return {ok:true,path}}
   if(action==='start'&&!previewStackFiles.has(path))return {ok:false,error:'远程文件不存在'};
   const node=document.documentElement;
   node.dataset.previewStackAction=JSON.stringify({action,path,stack,role:previewConnections.get(args[0])?.role});
   return {ok:true,path,stack};
 }
 if(name==='ssh_send'||name==='ssh_resize'||name==='bastion_set_keepalive')return {ok:true};
 if(name==='ssh_node_stats'){
   const delay=Number(new URLSearchParams(location.search).get('metricsDelay'))||60;
   await new Promise(resolve=>setTimeout(resolve,delay));
   if(new URLSearchParams(location.search).get('metrics')==='fail'&&String(args[0]).includes('worker2'))return {ok:false,error:'节点连接超时（隔离演示）'};
   const connection=previewConnections.get(args[0]);
   const ix=connection?.role==='worker1'?1:connection?.role==='worker2'?2:0;
   if(['overview','swarm_usage','swarm_usage_only'].includes(args[1]))previewNodeMetricReads.push([ix,args[1]]);
   const base={cpu:[28.6,51.2,17.4][ix],mem_total:16*1024*1024,mem_used:(6+ix*2)*1024*1024,swap_total:0,swap_used:0,disk_total:120*1024*1024,disk_used:(42+ix*8)*1024*1024,disk_pct:String((42+ix*8)/1.2),net_rx:4294967296,net_tx:2147483648,net_rx_rate:120000+ix*420000,net_tx_rate:80000+ix*310000,load:'0.35 0.28 0.22',uptime:396000,cores:8,hostname:'cloud-'+(ix?'worker'+ix:'manager'),timezone:'Asia/Shanghai'};
   if(args[1]==='procs')return {ok:true,stats:{procs:[{pid:1234,name:'java',cpu:12.5,mem:18.2,rss_kb:2048000}]},collected_at:Date.now()/1000,duration_ms:delay};
   const legacyUsage=new URLSearchParams(location.search).get('usage')==='legacy';
   if(new URLSearchParams(location.search).get('ops')==='demo')base.mem_total=[8,16,32][ix]*1024*1024;
   if(['swarm_usage','swarm_usage_only'].includes(args[1])){
     if(new URLSearchParams(location.search).get('usage')==='unsupported')return {ok:true,stats:base};
     const role=previewConnections.get(args[0])?.role;
     const tasks=role==='worker1'?[['t1',96],['t4',250],['t6',35]]:role==='worker2'?[['t2',104],['t5',300]]:[];
     const services={t1:'cloud_api',t2:'cloud_api',t4:'cloud_web',t5:'cloud_web',t6:'cloud_cache'};
     const memory_total_bytes=(role==='worker1'?16:role==='worker2'?32:8)*1073741824;
     return {ok:true,stats:{...(legacyUsage||args[1]==='swarm_usage_only'?{}:base),swarm_usage:{
       node_id:legacyUsage&&role!=='worker2'?undefined:'n-'+role,
       memory_total_bytes:legacyUsage?undefined:memory_total_bytes,
       tasks:tasks.map(([task_id,memory])=>({task_id,service:services[task_id],memory_bytes:memory*1048576})),warnings:[]
     }},collected_at:Date.now()/1000,duration_ms:delay};
   }
   if(args[1]==='docker')return {ok:true,stats:{docker:previewDocker(connection?.role,connection?.region)},source:'ssh',collected_at:Date.now()/1000,duration_ms:delay};
   if(args[1]==='disk')return {ok:true,stats:{disk:{root:{mount:'/',filesystem:'/dev/sda1',type:'ext4',total_kb:120*1024*1024,used_kb:(42+ix*8)*1024*1024,avail_kb:(78-ix*8)*1024*1024,used_pct:(42+ix*8)/1.2,inode_pct:31.4},mounts:[{mount:'/',filesystem:'/dev/sda1',type:'ext4',total_kb:120*1024*1024,used_kb:(42+ix*8)*1024*1024,avail_kb:(78-ix*8)*1024*1024,used_pct:(42+ix*8)/1.2,inode_pct:31.4},{mount:'/data',filesystem:'/dev/sdb1',type:'xfs',total_kb:512*1024*1024,used_kb:(180+ix*12)*1024*1024,avail_kb:(332-ix*12)*1024*1024,used_pct:(180+ix*12)/5.12,inode_pct:12.7}],top:[{path:'/var',used_kb:10*1024*1024},{path:'/opt',used_kb:8*1024*1024},{path:'/home',used_kb:5*1024*1024}],top_scope:'/',error:''}},collected_at:Date.now()/1000,duration_ms:delay};
   return {ok:true,stats:base,source:'ssh',collected_at:Date.now()/1000,duration_ms:delay};
 }
 if(name==='ssh_node_disk_top'){
   const path=String(args[1]||'/').replace(/\\/g,'/').replace(/\/+/g,'/')||'/';
   const base=path==='/'?76000000:24000000;
   return {ok:true,stats:{disk_top:{path,parent_used_kb:base,items:[{path:path==='/'?'/var':path+'/data',used_kb:12000000,is_dir:true},{path:path==='/'?'/opt':path+'/logs',used_kb:6000000,is_dir:true}],incomplete:path==='/',skipped_count:path==='/'?1:0,skipped_paths:path==='/'?['/archive']:[],limit:Number(args[2])||12,truncated:false,duration_ms:22}},collected_at:Date.now()/1000,duration_ms:22};
 }
 if(name==='ssh_node_identity'){
   const connection=previewConnections.get(args[0]);return {ok:true,hostname:connection?.role||'manager',ips:[connection?.ip||'10.0.1.10']};
 }
 if(name==='ssh_swarm_snapshot'){
   const connection=previewConnections.get(args[0]),region=connection?.region||'AP',octet=region==='EU'?2:region==='NA'?3:region==='CN'?4:1;
   previewActive++;previewMaxActive=Math.max(previewMaxActive,previewActive);previewSnapshotCalls++;
   document.documentElement.dataset.previewSwarmMaxActive=String(previewMaxActive);
   document.documentElement.dataset.previewSwarmCalls=String(previewSnapshotCalls);
   document.documentElement.dataset.previewSwarmStarted=String(Date.now());
   const delay=Number(new URLSearchParams(location.search).get('swarmDelay'))||90;
   await new Promise(resolve=>setTimeout(resolve,delay));previewActive--;
   const actual=region==='CN'&&previewSwarmRouting?'worker1':'manager';
   if(region==='CN'&&connection?.role!==actual)return {ok:false,active:false,error:'Docker 状态：inactive',source:'ssh'};
   const prefix='10.0.'+octet+'.';
   const networks=[{id:'net-app',name:'app_backend',driver:'overlay',scope:'swarm',attachable:true,encrypted:true,subnets:['10.42.0.0/24'],peers:[{name:'manager',ip:prefix+'10'},{name:'worker1',ip:prefix+'11'}],local_endpoints:2,mtu:'1450'},
     {id:'net-ingress',name:'ingress',driver:'overlay',scope:'swarm',ingress:true,subnets:['10.0.0.0/24'],peers:[],local_endpoints:1},
     {id:'net-unused',name:'staging_tools',driver:'overlay',scope:'swarm',attachable:true,subnets:['10.50.0.0/24'],peers:[],local_endpoints:0},
     {id:'net-bridge',name:'bridge',driver:'bridge',scope:'local',subnets:['172.17.0.0/16'],peers:[],local_endpoints:0},...previewNetExtra].filter(n=>!previewNetRemoved.has(n.id));
   return {ok:true,active:true,state:'active',source:'ssh',collected_at:Date.now()/1000,duration_ms:delay,local:{hostname:actual,node_id:'n-'+actual,addr:prefix+(actual==='manager'?'10':'11'),control:true},
     nodes:['manager','worker1','worker2'].filter(role=>region!=='CN'||role!=='manager').map(role=>{const i=['manager','worker1','worker2'].indexOf(role);return {id:'n-'+role,hostname:role,status:'ready',availability:'active',manager:role===actual,leader:role===actual,role:role===actual?'manager':'worker',addr:prefix+(10+i),engine:'27.3.1',os:'linux',arch:'amd64',labels:{},memory_total_bytes:[8,16,32][i]*1073741824}}),
     services:[{id:'svc-api',name:'cloud_api',mode:'replicated',replicas:'2/3',image:'registry.example.invalid/cloud-api:2026.11.10',ports:'*:8080->8080/tcp',published_ports:[{PublishedPort:8080,TargetPort:8080,Protocol:'tcp',PublishMode:'ingress'}],networks:['net-app'],vips:[{NetworkID:'net-app',Addr:'10.42.0.10/24'}],endpoint_mode:'vip',constraints:['node.role == worker'],update_state:'paused',update_message:'1 task failed to start',update_order:'start-first'},
       {id:'svc-web',name:'cloud_web',mode:'replicated',replicas:'2/2',image:'nginx:1.27',ports:'*:443->443/tcp',published_ports:[{PublishedPort:443,TargetPort:443,Protocol:'tcp',PublishMode:'host'}],networks:['net-app'],vips:[{NetworkID:'net-app',Addr:'10.42.0.11/24'}],endpoint_mode:'vip',constraints:[]},
       {id:'svc-redis',name:'cloud_cache',mode:'replicated',replicas:'1/1',image:'redis:7',ports:'',networks:['net-app'],vips:[{NetworkID:'net-app',Addr:'10.42.0.12/24'}],endpoint_mode:'vip'}],
     tasks:[{id:'t1',name:'cloud_api.1',service:'cloud_api',node:'worker1',desired:'Running',current:'Running 2 hours ago',error:'',image:'cloud-api:2026.11.10'},
       {id:'t2',name:'cloud_api.2',service:'cloud_api',node:'worker2',desired:'Running',current:'Running 2 hours ago',error:'',image:'cloud-api:2026.11.10'},
       {id:'t3',name:'cloud_api.3',service:'cloud_api',node:'worker2',desired:'Running',current:'Rejected 1 minute ago',error:'No such image: cloud-api:2026.11.10',image:'cloud-api:2026.11.10'},
       {id:'t4',name:'cloud_web.1',service:'cloud_web',node:'worker1',desired:'Running',current:'Running 2 hours ago',error:'',image:'nginx:1.27'},
       {id:'t5',name:'cloud_web.2',service:'cloud_web',node:'worker2',desired:'Running',current:'Running 2 hours ago',error:'',image:'nginx:1.27'},
       {id:'t6',name:'cloud_cache.1',service:'cloud_cache',node:'worker1',desired:'Running',current:'Running 2 hours ago',error:'',image:'redis:7'}],networks,warnings:[]};
 }
 if(name==='ssh_swarm_network'){
   if(args[1]==='create'){const payload=args[2];previewNetExtra.push({id:'net-created-'+previewNetExtra.length,name:payload.name,driver:'overlay',scope:'swarm',attachable:payload.attachable,encrypted:payload.encrypted,subnets:[payload.subnet||'10.60.0.0/24'],peers:[],local_endpoints:0})}
   else previewNetRemoved.add(args[2].id);
   return {ok:true,output:'完成（隔离演示）'};
 }
 if(name==='ssh_network_probe')return {ok:true,host:args[1],addresses:['10.0.1.11'],items:args[2].map(port=>({port,ok:port!==7946,ms:port===7946?2001:1.8,address:'10.0.1.11',source:previewConnections.get(args[0])?.ip||'10.0.1.10',error:port===7946?'timed out（隔离演示）':''}))};
 if(name==='ssh_exec')return {ok:true,output:'[隔离演示] 服务日志正常，未执行真实命令。'};

 if(name==='get_bastion_requests')return {ok:true,items:previewRequests};
 if(name==='delete_bastion_requests'){previewRequests=previewRequests.filter(r=>!args[0].includes(r.id)||r.status==='running');return {ok:true,items:previewRequests}}
 if(name==='get_unverified_bastion_sessions')return {ok:true,items:previewCandidates};
 if(name==='dismiss_nonimportable_bastion_candidates'){let cleared=0;for(let i=previewCandidates.length-1;i>=0;i--){if(previewCandidates[i].can_confirm===false){previewDismissed.add(previewCandidates[i].region+':'+previewCandidates[i].id);previewCandidates.splice(i,1);cleared++}}return {ok:true,cleared,items:previewCandidates.slice()}}
 if(name==='confirm_bastion_session'){
   const candidate=previewCandidates.find(c=>c.region===args[0]&&c.id===args[1]);
   if(!candidate||!candidate.can_confirm||args[3]!==true)return {ok:false,error:'请确认本人会话'};
   const row={...candidate,owner_user_id:'preview',applied_by_id:'preview',applied_by:'演示用户',ownership_verified:'manual',preferred_for_machine:true,source:'oci',synced_at:new Date().toISOString(),lifecycle_state:'ACTIVE',session_ocid:candidate.id,bastion_session_id:candidate.id,bastion_config_id:candidate.region+':'+candidate.role,bastion_host:'bastion.example.invalid',ssh_command:'echo DEMO_ONLY'};
   previewCandidates.splice(previewCandidates.indexOf(candidate),1);previewSessions.forEach(s=>{if(s.region===row.region&&s.role===row.role)s.preferred_for_machine=false});previewSessions.push(row);
   return {ok:true,session:row,sessions:previewSessions,unverified_candidates:previewCandidates.slice()};
 }
 if(name==='request_bastion'||name==='create_bastion'){
   document.documentElement.dataset.previewBasOperation=name;
   const [region,role]=args,existing=previewSessions.find(r=>r.region===region&&r.role===role&&new Date(r.expire_time)>new Date()),reused=name==='request_bastion'&&!args[3]&&!!existing;
   const req='preview-bas-'+Date.now(),id='preview-created-'+Date.now();
   const session=reused?{...existing,bastion_session_id:existing.session_ocid}: {id,region,role,machine_name:role,session_name:'cdp-'+region+'-'+role,ip:'10.0.1.10',owner_user_id:'preview',applied_by_id:'preview',applied_by:'demo',local_applied_by_id:'preview',local_applied_by:'demo',local_request_id:req,session_ocid:id,bastion_session_id:id,bastion_config_id:region+':'+role,ownership_verified:'created',lifecycle_state:'ACTIVE',create_time:new Date().toISOString(),expire_time:new Date(Date.now()+10800000).toISOString(),ssh_cmd:'echo DEMO_ONLY',ssh_command:'echo DEMO_ONLY',bastion_host:'bastion.example.invalid'};
   if(!reused)previewSessions.push(session);
   previewRequests.unshift({id:req,user_id:'preview',region,role,mode:name==='create_bastion'?'create':args[3]?'renew':'reuse_or_create',status:reused?'reused':'created',duration_ms:reused?120:1200,at:new Date().toISOString(),session_id:session.session_ocid,session_name:session.session_name,expire_time:session.expire_time});
   const result={ok:true,reused,session,user_id:'preview'};
   if(new URLSearchParams(location.search).get('basInstant')==='1')window.onBastionResult(req,result);else setTimeout(()=>window.onBastionResult(req,result),100);
   return {ok:true,req_id:req,status:'running'};
 }
 if(name==='save_config'){previewSaved=JSON.parse(args[0]);return {ok:true}}
 if(name==='save_bastion_keepalive'){(previewSaved||=previewConfig()).global.bastion_keepalive=args[0];return {ok:true,bastion_keepalive:args[0]}}
 if(name==='get_app_info')return {version:'preview',timezone:'Asia/Shanghai'};
 if(name==='get_logs'||name==='search_logs')return previewRowCount>1?Array.from({length:previewRowCount},(_,i)=>`[2026-11-09 17:30:00] [INFO] [部署] [@preview] 演示操作记录 ${i+1} | ${i%5===0?'发布检查通过：已检查目标机器、镜像与服务状态。'.repeat(12):'发布检查通过'}`):[];
 if(name==='get_log_files'||name==='list_log_files')return {ok:true,items:[],files:[]};
 if(name==='get_log_stats'||name==='get_terminal_log_stats')return {ok:true,files:0,total_mb:0};
 if(name==='list_config_backups')return {ok:true,items:[]};
 if(name==='minio_list_buckets')return {ok:true,buckets:['release','backups']};
 if(name==='minio_list_objects')return {ok:true,objects:[],prefixes:[]};
 if(name==='ssl_cert_list_dir'){
   return {ok:true,path:args[1]||'bin/cache/ssl_issued/demo.example.invalid',items:[
     {name:'fullchain.cer',is_dir:false,size:4096},
     {name:'demo.example.invalid.key',is_dir:false,size:241},
     {name:'demo.example.invalid.cer',is_dir:false,size:2240},
     {name:'ca.cer',is_dir:false,size:1856},
     {name:'demo.example.invalid.csr',is_dir:false,size:980},
     {name:'demo.example.invalid.csr.conf',is_dir:false,size:420},
     {name:'demo.example.invalid.conf',is_dir:false,size:640},
   ]};
 }
 if(name==='check_ssl_expiry'){
   let rows=[];try{rows=JSON.parse(args[0]||'[]')}catch(_){}
   return {ok:true,items:rows.map(r=>({id:r.id,host:r.host,port:r.port||443,ok:true,days_left:89,expire_date:'2027-02-22 23:59:59'}))};
 }
 return {ok:true,items:[]};
}});
document.addEventListener('DOMContentLoaded',()=>{
 if(new URLSearchParams(location.search).get('uploads')==='dense'){
   ulQueue.push(...Array.from({length:12},(_,i)=>({id:'preview-file-'+i,name:'cloud-api-prod_2026.11.'+(i+1)+'.tar.gz',size:10485760,path:'D:/Preview/cloud-api-prod_2026.11.'+(i+1)+'.tar.gz',st:'pend',prog:0})));
 }
 const before='version: "3.8"\nservices:\n  cloud-api:\n    image: registry.example.invalid/cloud-api:v1\n    environment:\n      APP_ENV: production\n      LOG_LEVEL: info\n      OLD_FEATURE: enabled\n    deploy:\n      replicas: 2\n      restart_policy:\n        condition: on-failure\n';
 const after='version: "3.8"\nservices:\n  cloud-api:\n    image: registry.example.invalid/cloud-api:v2\n    environment:\n      APP_ENV: production\n      LOG_LEVEL: debug\n      CACHE_ENABLED: true\n    deploy:\n      replicas: 3\n      restart_policy:\n        condition: on-failure\n';
 if(new URLSearchParams(location.search).get('confirm')==='demo')setTimeout(()=>openSwarmConfirmModal('preview-deploy-0',{
   svc:'cloud-api',ver:'v2',region:'AP',region_name:'亚太新加坡',stage:'stack',timeout:600,
   deadline_ms:Date.now()+600000,confirm_id:'preview-confirm',user_id:'preview',
   files:[{name:'cloud-api-swarm.yml',path:'/demo/swarm.yml',target:'/demo/cloud-api-swarm.yml',
     content:after,original_content:before,original_exists:true,exists:true,required:true}],
 }),1800);
 if(new URLSearchParams(location.search).get('queue')!=='demo')return;
 for(const [i,status] of ['running','ok'].entries()){
   const item={id:'preview-job-'+i,deployId:'preview-deploy-'+i,rgn:i?'EU':'AP',phase:i?'manager':'full',label:i?'EU · cloud-web · 回滚（演示）':'AP · cloud-api · 部署（演示）',status,pct:i?100:62,stepIdx:1,cur:i?'滚动更新检测通过':'Worker 正在构建与检测镜像',steps:[{node:'manager',key:'prepare',name:'准备部署包'},{node:'worker1',key:'build',name:'构建与检测'}],log:[],logText:'隔离演示日志：目标检查完成。',logOpen:false,ts:Date.now(),svcs:['cloud-api'],fromOcd:false};
   if(!i&&new URLSearchParams(location.search).get('diff')==='demo')item.configDiffs=[{key:'preview',kind:'swarm',svc:'cloud-api',ver:'v2',state:'已确认',before,after,before_exists:true,after_exists:true}];
   depJobs.push(item);
 }
});
window.cdpWebSession=async()=>({ok:true,user:{id:'preview',login:'demo',name:'演示用户'},expires_at:Date.now()+86400000});

// Deep link for reviewing the resource tabs, including after a reload.
if(location.hash==='#alert-usage'){
  const q=new URLSearchParams(location.search);
  if(!q.has('ops_record')){
    q.set('ops_alert','1');q.set('ops_kind','history');q.set('ops_record','preview-0');
    history.replaceState(null,'',location.pathname+'?'+q+location.hash);
  }
  document.addEventListener('DOMContentLoaded',()=>{
    const observer=new MutationObserver(()=>{
      const panel=document.querySelector('.acd-evidence');
      if(!panel)return;
      observer.disconnect();
      requestAnimationFrame(()=>panel.scrollIntoView({block:'start',behavior:'instant'}));
    });
    observer.observe(document.getElementById('ma-panel-detail')||document.body,{childList:true,subtree:true});
    setTimeout(()=>observer.disconnect(),15000);
  });
}

// Inventory preview
if(['#servers','#swarm','#scripts','#visibility'].includes(location.hash)){
 const dest=location.hash.slice(1);
 window.addEventListener('load',()=>{
   let n=0;
   function visit(){
     if(typeof nav==='function' && typeof getActiveUserId==='function' && getActiveUserId() && !document.body.classList.contains('app-booting')){if(dest==='visibility'){nav('config','visibility');cfgTab('visibility')}else nav(dest);}
     else if(++n<100)setTimeout(visit,100);
   }
   setTimeout(visit,450);
 });
}
