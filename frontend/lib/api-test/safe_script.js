(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ApiTestSafeScript = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const FORBIDDEN = new Set([
    '__proto__', 'prototype', 'constructor', 'this', 'new', 'function', 'class',
    'eval', 'Function', 'globalThis', 'window', 'document', 'self', 'fetch',
    'XMLHttpRequest', 'WebSocket', 'importScripts', 'require', 'process', 'location',
    'navigator', 'setTimeout', 'setInterval', 'postMessage', 'Worker', 'SharedWorker'
  ]);
  const SAFE_FN = Symbol('safe function');
  const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

  function utf8(value) {
    const s = String(value == null ? '' : value);
    if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(s);
    const escaped = unescape(encodeURIComponent(s));
    const out = new Uint8Array(escaped.length);
    for (let i = 0; i < escaped.length; i++) out[i] = escaped.charCodeAt(i);
    return out;
  }
  function bytesToHex(bytes) { return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join(''); }
  function hexToBytes(hex) { const out = new Uint8Array(hex.length / 2); for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16); return out; }
  function concatBytes(a, b) { const out = new Uint8Array(a.length + b.length); out.set(a); out.set(b, a.length); return out; }
  function md5Bytes(input) {
    const bitLen = input.length * 8, paddedLen = (((input.length + 8) >>> 6) + 1) * 64;
    const data = new Uint8Array(paddedLen); data.set(input); data[input.length] = 0x80;
    const dv = new DataView(data.buffer); dv.setUint32(paddedLen - 8, bitLen >>> 0, true); dv.setUint32(paddedLen - 4, Math.floor(bitLen / 0x100000000), true);
    let a0 = 0x67452301, b0 = 0xefcdab89, c0 = 0x98badcfe, d0 = 0x10325476;
    const shifts = [7,12,17,22,7,12,17,22,7,12,17,22,7,12,17,22,5,9,14,20,5,9,14,20,5,9,14,20,5,9,14,20,4,11,16,23,4,11,16,23,4,11,16,23,4,11,16,23,6,10,15,21,6,10,15,21,6,10,15,21,6,10,15,21];
    const k = new Uint32Array(64); for (let i = 0; i < 64; i++) k[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 0x100000000) >>> 0;
    const rotl = (x, n) => (x << n) | (x >>> (32 - n));
    for (let off = 0; off < paddedLen; off += 64) {
      const m = new Uint32Array(16); for (let j = 0; j < 16; j++) m[j] = dv.getUint32(off + j * 4, true);
      let a = a0, b = b0, c = c0, d = d0;
      for (let i = 0; i < 64; i++) {
        let f, g;
        if (i < 16) { f = (b & c) | (~b & d); g = i; }
        else if (i < 32) { f = (d & b) | (~d & c); g = (5 * i + 1) & 15; }
        else if (i < 48) { f = b ^ c ^ d; g = (3 * i + 5) & 15; }
        else { f = c ^ (b | ~d); g = (7 * i) & 15; }
        const nextD = c; c = b; b = (b + rotl((a + f + k[i] + m[g]) >>> 0, shifts[i])) >>> 0; a = d; d = nextD;
      }
      a0 = (a0 + a) >>> 0; b0 = (b0 + b) >>> 0; c0 = (c0 + c) >>> 0; d0 = (d0 + d) >>> 0;
    }
    const out = new Uint8Array(16), ov = new DataView(out.buffer); ov.setUint32(0, a0, true); ov.setUint32(4, b0, true); ov.setUint32(8, c0, true); ov.setUint32(12, d0, true); return out;
  }
  const SHA256_K = new Uint32Array([
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
  ]);
  function sha256Bytes(input) {
    const bitLen = input.length * 8, paddedLen = Math.ceil((input.length + 9) / 64) * 64;
    const data = new Uint8Array(paddedLen); data.set(input); data[input.length] = 0x80;
    const dv = new DataView(data.buffer); dv.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false); dv.setUint32(paddedLen - 4, bitLen >>> 0, false);
    let h = new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
    const w = new Uint32Array(64), rr = (x,n) => (x >>> n) | (x << (32-n));
    for (let off=0; off<paddedLen; off+=64) {
      for(let i=0;i<16;i++) w[i]=dv.getUint32(off+i*4,false);
      for(let i=16;i<64;i++){const x=w[i-15],y=w[i-2],s0=rr(x,7)^rr(x,18)^(x>>>3),s1=rr(y,17)^rr(y,19)^(y>>>10);w[i]=(w[i-16]+s0+w[i-7]+s1)>>>0;}
      let [a,b,c,d,e,f,g,hh]=h;
      for(let i=0;i<64;i++){const S1=rr(e,6)^rr(e,11)^rr(e,25),ch=(e&f)^(~e&g),t1=(hh+S1+ch+SHA256_K[i]+w[i])>>>0;const S0=rr(a,2)^rr(a,13)^rr(a,22),maj=(a&b)^(a&c)^(b&c),t2=(S0+maj)>>>0;hh=g;g=f;f=e;e=(d+t1)>>>0;d=c;c=b;b=a;a=(t1+t2)>>>0;}
      h[0]=(h[0]+a)>>>0;h[1]=(h[1]+b)>>>0;h[2]=(h[2]+c)>>>0;h[3]=(h[3]+d)>>>0;h[4]=(h[4]+e)>>>0;h[5]=(h[5]+f)>>>0;h[6]=(h[6]+g)>>>0;h[7]=(h[7]+hh)>>>0;
    }
    const out=new Uint8Array(32),ov=new DataView(out.buffer);for(let i=0;i<8;i++)ov.setUint32(i*4,h[i],false);return out;
  }
  function sha1Bytes(input) {
    const bitLen=input.length*8,paddedLen=Math.ceil((input.length+9)/64)*64,data=new Uint8Array(paddedLen);data.set(input);data[input.length]=0x80;
    const dv=new DataView(data.buffer);dv.setUint32(paddedLen-8,Math.floor(bitLen/0x100000000),false);dv.setUint32(paddedLen-4,bitLen>>>0,false);
    let h0=0x67452301,h1=0xefcdab89,h2=0x98badcfe,h3=0x10325476,h4=0xc3d2e1f0;const w=new Uint32Array(80),rol=(x,n)=>(x<<n)|(x>>>(32-n));
    for(let off=0;off<paddedLen;off+=64){for(let i=0;i<16;i++)w[i]=dv.getUint32(off+i*4,false);for(let i=16;i<80;i++)w[i]=rol(w[i-3]^w[i-8]^w[i-14]^w[i-16],1)>>>0;let a=h0,b=h1,c=h2,d=h3,e=h4;for(let i=0;i<80;i++){let f,k;if(i<20){f=(b&c)|(~b&d);k=0x5a827999;}else if(i<40){f=b^c^d;k=0x6ed9eba1;}else if(i<60){f=(b&c)|(b&d)|(c&d);k=0x8f1bbcdc;}else{f=b^c^d;k=0xca62c1d6;}const t=(rol(a,5)+f+e+k+w[i])>>>0;e=d;d=c;c=rol(b,30)>>>0;b=a;a=t;}h0=(h0+a)>>>0;h1=(h1+b)>>>0;h2=(h2+c)>>>0;h3=(h3+d)>>>0;h4=(h4+e)>>>0;}
    const out=new Uint8Array(20),ov=new DataView(out.buffer);[h0,h1,h2,h3,h4].forEach((v,i)=>ov.setUint32(i*4,v,false));return out;
  }
  function digestBytes(algorithm, value) { const a=String(algorithm).toUpperCase();const data=value instanceof Uint8Array?value:utf8(value);if(a==='MD5')return md5Bytes(data);if(a==='SHA1'||a==='SHA-1')return sha1Bytes(data);if(a==='SHA256'||a==='SHA-256')return sha256Bytes(data);throw new Error('不支持的摘要算法: '+algorithm); }
  function hmacBytes(algorithm, dataValue, keyValue) {
    const block=64;let key=utf8(keyValue),data=utf8(dataValue);if(key.length>block)key=digestBytes(algorithm,key);const inner=new Uint8Array(block),outer=new Uint8Array(block);for(let i=0;i<block;i++){const v=i<key.length?key[i]:0;inner[i]=v^0x36;outer[i]=v^0x5c;}return digestBytes(algorithm,concatBytes(outer,digestBytes(algorithm,concatBytes(inner,data))));
  }
  function base64(bytes) {
    if (typeof Buffer !== 'undefined') return Buffer.from(bytes).toString('base64');
    let s='';for(let i=0;i<bytes.length;i+=0x8000)s+=String.fromCharCode.apply(null,bytes.subarray(i,i+0x8000));return btoa(s);
  }
  const cryptoApi={
    digestBytes, hmacBytes, hex(bytes){return bytesToHex(bytes);},
    hash(algorithm,data,format){const bytes=digestBytes(algorithm,data);return encode(bytes,format);},
    hmac(algorithm,data,key,format){return encode(hmacBytes(algorithm,data,key),format);},
    encode(bytes,format){return encode(bytes,format);},
    uuid(){if(typeof crypto!=='undefined'&&crypto.randomUUID)return crypto.randomUUID();const b=new Uint8Array(16);if(typeof crypto!=='undefined'&&crypto.getRandomValues)crypto.getRandomValues(b);else for(let i=0;i<16;i++)b[i]=Math.random()*256|0;b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;const h=bytesToHex(b);return h.slice(0,8)+'-'+h.slice(8,12)+'-'+h.slice(12,16)+'-'+h.slice(16,20)+'-'+h.slice(20);}
  };
  function encode(bytes,format){const f=String(format||'hex').toLowerCase();const h=bytesToHex(bytes);if(f==='hex')return h;if(f==='upper')return h.toUpperCase();if(f==='base64')return base64(bytes);throw new Error('签名格式仅支持 hex、upper、base64');}

  function tokenize(source) {
    if (typeof source !== 'string') throw new Error('pre 脚本必须是字符串');
    if (source.length > 65536) throw new Error('pre 脚本超过 64 KB 限制');
    const tokens=[];let i=0,line=1,col=1;
    const push=(type,value,startLine,startCol)=>tokens.push({type,value,line:startLine,col:startCol});
    const advance=()=>{const ch=source[i++];if(ch==='\n'){line++;col=1;}else col++;return ch;};
    while(i<source.length){const ch=source[i];if(/\s/.test(ch)){advance();continue;}if(ch==='/'&&source[i+1]==='/'){while(i<source.length&&advance()!=='\n'){}continue;}if(ch==='/'&&source[i+1]==='*'){advance();advance();let done=false;while(i<source.length){if(source[i]==='*'&&source[i+1]==='/'){advance();advance();done=true;break;}advance();}if(!done)throw new Error('未闭合的注释');continue;}
      const sl=line,sc=col;if(ch==='\''||ch==='"'){const quote=advance();let raw='',closed=false;while(i<source.length){const c=advance();if(c===quote){closed=true;break;}if(c==='\\'){if(i>=source.length)break;const e=advance();const map={n:'\n',r:'\r',t:'\t',b:'\b',f:'\f',v:'\v',0:'\0'};raw+=own(map,e)?map[e]:e;}else raw+=c;}if(!closed)throw new Error(`第 ${sl} 行字符串未闭合`);push('literal',raw,sl,sc);continue;}
      const number=/^(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?/.exec(source.slice(i));if(number){for(let n=0;n<number[0].length;n++)advance();push('literal',Number(number[0]),sl,sc);continue;}
      const ident=/^[A-Za-z_$][\w$]*/.exec(source.slice(i));if(ident){for(let n=0;n<ident[0].length;n++)advance();if(FORBIDDEN.has(ident[0]))throw new Error(`不允许的标识符: ${ident[0]}`);push('id',ident[0],sl,sc);continue;}
      const op=['===','!==','**=','==','!=','<=','>=','&&','||','??','+=','-=','*=','/=','++','--','**'].find(x=>source.startsWith(x,i));if(op){for(let n=0;n<op.length;n++)advance();push('op',op,sl,sc);continue;}
      if('+-*/%<>=!?:.,;(){}[]'.includes(ch)){advance();push('op',ch,sl,sc);continue;}
      throw new Error(`第 ${line} 行包含不支持的字符: ${ch}`);
    }
    tokens.push({type:'eof',value:'<eof>',line,col});return tokens;
  }
  class Parser {
    constructor(source){this.t=tokenize(source);this.i=0;this.depth=0;}
    peek(v){const t=this.t[this.i];return v===undefined?t:t.value===v;}
    take(){return this.t[this.i++];}
    eat(v){if(this.peek(v)){this.i++;return true;}return false;}
    need(v){if(!this.eat(v)){const t=this.peek();throw new Error(`第 ${t.line} 行预期 ${v}，收到 ${t.value}`);}}
    program(){const body=[];while(!this.peek('<eof>'))body.push(this.statement());return body;}
    statement(){if(this.eat(';'))return {type:'empty'};if(this.eat('{')){const body=[];while(!this.peek('}')&&!this.peek('<eof>'))body.push(this.statement());this.need('}');return {type:'block',body};}if(this.eat('if')){this.need('(');const test=this.expression();this.need(')');const yes=this.statement();const no=this.eat('else')?this.statement():null;return {type:'if',test,yes,no};}if(this.peek('let')||this.peek('const')||this.peek('var')){this.take();const items=[];do{const name=this.take();if(name.type!=='id')throw new Error('变量声明需要变量名');let init=null;if(this.eat('='))init=this.expression();items.push({name:name.value,init});}while(this.eat(','));this.eat(';');return {type:'decl',items};}const expr=this.expression();this.eat(';');return {type:'expr',expr};}
    expression(min=0){if(++this.depth>80)throw new Error('表达式嵌套超过限制');let left=this.prefix();left=this.postfix(left);while(true){const op=this.peek().value;const prec=({ '=':1,'+=':1,'-=':1,'*=':1,'/=':1,'?':2,'??':3,'||':3,'&&':4,'==':5,'!=':5,'===':5,'!==':5,'<':6,'>':6,'<=':6,'>=':6,'+':7,'-':7,'*':8,'/':8,'%':8,'**':9})[op]||0;if(prec<min||!prec)break;this.take();if(op==='?'){const yes=this.expression();this.need(':');const no=this.expression(2);left={type:'conditional',test:left,yes,no};continue;}const right=this.expression(prec+(prec===1||op==='**'?0:1));left={type:prec===1?'assign':'binary',op,left,right};}this.depth--;return left;}
    prefix(){const t=this.take();if(t.type==='literal')return {type:'literal',value:t.value};if(t.type==='id'){if(t.value==='true')return {type:'literal',value:true};if(t.value==='false')return {type:'literal',value:false};if(t.value==='null')return {type:'literal',value:null};if(t.value==='undefined')return {type:'literal',value:undefined};return {type:'id',name:t.value};}if(t.value==='!'||t.value==='+'||t.value==='-'||t.value==='++'||t.value==='--'){return {type:'unary',op:t.value,value:this.expression(9)};}if(t.value==='('){const e=this.expression();this.need(')');return e;}if(t.value==='['){const items=[];if(!this.peek(']'))do{items.push(this.expression());}while(this.eat(','));this.need(']');return {type:'array',items};}if(t.value==='{'){const entries=[];if(!this.peek('}'))do{const key=this.take();if(key.type!=='id'&&key.type!=='literal')throw new Error('对象字面量键必须是标识符或字符串');const name=String(key.value);if(FORBIDDEN.has(name))throw new Error(`不允许的对象属性: ${name}`);this.need(':');entries.push([name,this.expression()]);}while(this.eat(','));this.need('}');return {type:'object',entries};}throw new Error(`第 ${t.line} 行不支持的语法: ${t.value}`);}
    postfix(node){while(true){if(this.eat('.')){const key=this.take();if(key.type!=='id')throw new Error('成员属性名无效');if(FORBIDDEN.has(key.value))throw new Error(`不允许的成员属性: ${key.value}`);node={type:'member',object:node,key:{type:'literal',value:key.value}};continue;}if(this.eat('[')){const key=this.expression();this.need(']');node={type:'member',object:node,key};continue;}if(this.eat('(')){const args=[];if(!this.peek(')'))do{args.push(this.expression());}while(this.eat(','));this.need(')');node={type:'call',callee:node,args};continue;}if(this.peek('++')||this.peek('--')){const op=this.take().value;node={type:'postfix',op,value:node};continue;}break;}return node;}
  }

  function safeObject(){return Object.create(null);}
  function callable(fn){const obj=Object.create(null);Object.defineProperty(obj,SAFE_FN,{value:fn});return obj;}
  function execute(source, context, options) {
    const opts=options||{};const maxSteps=Math.max(100,Math.min(100000,Number(opts.maxSteps)||20000));let steps=0;
    const request=context.request||{};const globals=context.globals||safeObject(),environment=context.env||context.environment||safeObject(),variables=context.vars||safeObject();const logs=context.logs||[];
    const special=new WeakMap();
    const wrapSpecial=(type,data)=>{const o=safeObject();special.set(o,{type,data});return o;};
    const getStore=(store,key)=>own(store,key)?store[key]:undefined;const setStore=(store,key,value)=>{if(FORBIDDEN.has(key))throw new Error('不允许设置该变量名');store[key]=value;return value;};
    const resolve=(key)=>own(variables,key)?variables[key]:(own(environment,key)?environment[key]:getStore(globals,key));
    const storeApi=(type,store)=>{const o=wrapSpecial(type,store);o.get=callable(key=>getStore(store,String(key)));o.set=callable((key,value)=>setStore(store,String(key),value));o.has=callable(key=>own(store,String(key)));return o;};
    const reqBody=wrapSpecial('body',request);const reqHeaders=wrapSpecial('headers',request);reqHeaders.upsert=callable((key,value)=>{if(key&&typeof key==='object'){value=key.value;key=key.key;}
      if(!key||value==null)throw Error('请提供请求头的名称和值');
      const name=String(key),low=name.toLowerCase();for(const old of Object.keys(request.headers||{}))if(old.toLowerCase()===low)delete request.headers[old];if(!request.headers)request.headers=safeObject();request.headers[name]=String(value);return String(value);});
    const pm=wrapSpecial('pm',{});pm.globals=storeApi('globals',globals);pm.environment=storeApi('env',environment);pm.variables=storeApi('vars',variables);pm.request=wrapSpecial('request',request);pm.request.body=reqBody;pm.request.headers=reqHeaders;
    const cryptoObj=wrapSpecial('crypto',{});cryptoObj.uuid=callable(()=>cryptoApi.uuid());cryptoObj.md5=callable(v=>cryptoApi.hash('MD5',v,'hex'));cryptoObj.sha256=callable(v=>cryptoApi.hash('SHA256',v,'hex'));for(const hash of ['SHA256','SHA1'])cryptoObj['hmac'+hash]=callable((data,key)=>{
      if(key==null||key==='')throw Error('HMAC 密钥未设置');
      return cryptoApi.hmac(hash,data,key,'hex');
    });
    const consoleObj=wrapSpecial('console',{});consoleObj.log=callable((...args)=>{logs.push(args.map(v=>typeof v==='string'?v:JSON.stringify(v)).join(' '));return undefined;});consoleObj.info=consoleObj.log;consoleObj.warn=consoleObj.log;consoleObj.error=consoleObj.log;
    const jsonObj=wrapSpecial('json',{});jsonObj.stringify=callable(v=>JSON.stringify(v));jsonObj.parse=callable(v=>JSON.parse(String(v)));
    const locals=safeObject();const dateApi=safeObject();dateApi.now=callable(()=>Date.now());
    const rootVars={Date:dateApi,pm,crypto:cryptoObj,console:consoleObj,JSON:jsonObj,String:callable(v=>String(v)),Number:callable(v=>Number(v)),Boolean:callable(v=>Boolean(v)),Math:(()=>{const m=safeObject();for(const n of ['floor','ceil','round','abs','min','max','trunc'])m[n]=callable((...a)=>Math[n](...a.map(Number)));m.random=callable(()=>Math.random());return m;})()};
    function fail(message){throw new Error(message);}
    function getProp(obj,key){if(FORBIDDEN.has(String(key)))return fail('不允许访问属性: '+key);if(obj==null)return fail('不能读取空值的属性');const name=String(key);if((typeof obj==='number'||typeof obj==='string')&&name==='toString')return callable(()=>String(obj));
      if(typeof obj==='string'){if(name==='length')return obj.length;const methods={toLowerCase:()=>obj.toLowerCase(),toUpperCase:()=>obj.toUpperCase(),trim:()=>obj.trim(),includes:(v)=>obj.includes(String(v)),startsWith:v=>obj.startsWith(String(v)),endsWith:v=>obj.endsWith(String(v)),slice:(a,b)=>obj.slice(a,b),substring:(a,b)=>obj.substring(a,b),replace:(a,b)=>obj.replace(String(a),String(b)),split:(v)=>obj.split(String(v))};if(own(methods,name))return callable(methods[name]);if(/^\d+$/.test(name))return obj[Number(name)];return undefined;}if(Array.isArray(obj)){if(name==='length')return obj.length;if(name==='join')return callable(sep=>obj.join(sep===undefined?',':String(sep)));if(name==='includes')return callable(v=>obj.includes(v));if(name==='slice')return callable((a,b)=>obj.slice(a,b));if(/^\d+$/.test(name))return obj[Number(name)];return undefined;}if(typeof obj==='object'){const meta=special.get(obj);if(meta&&meta.type==='body'&&name==='raw')return String(meta.data.body==null?'':meta.data.body);if(meta&&meta.type==='request'&&name==='method')return String(meta.data.method||'GET');if(meta&&meta.type==='request'&&name==='url')return String(meta.data.url||'');if(meta&&meta.type==='request'&&name==='body')return reqBody;if(meta&&meta.type==='request'&&name==='headers')return reqHeaders;if(own(obj,name))return obj[name];return undefined;}return undefined;}
    function setProp(obj,key,value){const name=String(key);if(FORBIDDEN.has(name))return fail('不允许设置属性: '+name);if(obj==null||typeof obj!=='object')return fail('只能设置安全对象属性');const meta=special.get(obj);if(meta&&meta.type==='body'&&name==='raw'){meta.data.body=String(value==null?'':value);return value;}if(meta&&meta.type==='request'&&(name==='url'||name==='method')){meta.data[name]=String(value);return value;}if(meta&&meta.type==='headers'){if(!meta.data.headers)meta.data.headers=safeObject();for(const old of Object.keys(meta.data.headers))if(old.toLowerCase()===name.toLowerCase())delete meta.data.headers[old];meta.data.headers[name]=String(value);return value;}if(Array.isArray(obj)&&/^\d+$/.test(name)){obj[Number(name)]=value;return value;}obj[name]=value;return value;}
    function reference(node){if(node.type==='id'){if(own(locals,node.name))return {get:()=>locals[node.name],set:v=>(locals[node.name]=v)};if(own(rootVars,node.name))return {get:()=>rootVars[node.name],set:()=>fail('不能覆盖内置对象')};return fail('未定义变量: '+node.name);}if(node.type==='member'){const o=evalExpr(node.object),k=evalExpr(node.key);return {get:()=>getProp(o,k),set:v=>setProp(o,k,v)};}return fail('赋值目标无效');}
    function evalExpr(node){if(++steps>maxSteps)fail('pre 脚本超过执行步数限制');switch(node.type){case'literal':return node.value;case'id':if(own(locals,node.name))return locals[node.name];if(own(rootVars,node.name))return rootVars[node.name];return resolve(node.name);case'array':return node.items.map(evalExpr);case'object':{const o=safeObject();for(const [k,v]of node.entries)o[k]=evalExpr(v);return o;}case'member':return getProp(evalExpr(node.object),evalExpr(node.key));case'call':{let fn=evalExpr(node.callee);if(!fn||!fn[SAFE_FN])fail('只允许调用 pm、console、crypto 和内置安全函数');const args=node.args.map(evalExpr);return fn[SAFE_FN](...args);}case'unary':{if(node.op==='!')return !evalExpr(node.value);if(node.op==='+')return +evalExpr(node.value);if(node.op==='-')return -evalExpr(node.value);const ref=reference(node.value),n=Number(ref.get())+(node.op==='++'?1:-1);ref.set(n);return n;}case'postfix':{const ref=reference(node.value),old=Number(ref.get());ref.set(old+(node.op==='++'?1:-1));return old;}case'assign':{const ref=reference(node.left),right=evalExpr(node.right);if(node.op==='=')return ref.set(right);const old=ref.get();const op=node.op.slice(0,-1);return ref.set(binary(op,old,right));}case'binary':if(node.op==='&&'){const l=evalExpr(node.left);return l&&evalExpr(node.right);}if(node.op==='||'){const l=evalExpr(node.left);return l||evalExpr(node.right);}if(node.op==='??'){const l=evalExpr(node.left);return l==null?evalExpr(node.right):l;}return binary(node.op,evalExpr(node.left),evalExpr(node.right));case'conditional':return evalExpr(node.test)?evalExpr(node.yes):evalExpr(node.no);default:fail('不支持的表达式');}}
    function binary(op,a,b){switch(op){case'+':return typeof a==='string'||typeof b==='string'?String(a)+String(b):Number(a)+Number(b);case'-':return Number(a)-Number(b);case'*':return Number(a)*Number(b);case'/':return Number(a)/Number(b);case'%':return Number(a)%Number(b);case'**':return Number(a)**Number(b);case'==':return a==b;case'!=':return a!=b;case'===':return a===b;case'!==':return a!==b;case'<':return a<b;case'>':return a>b;case'<=':return a<=b;case'>=':return a>=b;default:fail('不支持的运算符: '+op);}}
    function runStatements(stmts){for(const stmt of stmts){if(++steps>maxSteps)fail('pre 脚本超过执行步数限制');if(stmt.type==='empty')continue;if(stmt.type==='block'){runStatements(stmt.body);continue;}if(stmt.type==='decl'){for(const it of stmt.items)locals[it.name]=it.init?evalExpr(it.init):undefined;continue;}if(stmt.type==='expr'){evalExpr(stmt.expr);continue;}if(stmt.type==='if'){runStatements([evalExpr(stmt.test)?stmt.yes:(stmt.no||{type:'empty'})]);continue;}fail('不支持的语句');}}
    const parser=new Parser(source);runStatements(parser.program());return {globals,env:environment,vars:variables,request,logs,steps};
  }
  return {execute,crypto:cryptoApi,tokenize};
});
