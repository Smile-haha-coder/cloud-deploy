const {test}=require('node:test');
const assert=require('node:assert/strict');
const {extract,diff,makeDraft,requestParts,h}=require('../frontend/api_test_ui.js');
const {prepare}=require('../frontend/api_test_engine.js');
const {createHmac}=require('node:crypto');

test('OpenAPI parameter editor preserves order, duplicates, escaping and variable substitution',async()=>{
  const op={path:'/test/{path}',method:'GET',params:[
    {in:'path',name:'path',required:true,value:'a/b'},
    {in:'query',name:'q',value:'{{keyword}}'},{in:'query',name:'q',value:'x&y'},
    {in:'header',name:'X-Auth',value:'{{token}}'}]};
  const draft=makeDraft(op);
  const args=requestParts(draft,{});
  const req=await prepare({...args,env:{keyword:'x y',baseUrl:'https://app.test',token:'ok'}});
  assert.equal(req.url,'https://app.test/test/a%2Fb?q=x%20y&q=x%26y');
  assert.equal(req.headers['X-Auth'],'ok');
  draft.params[0].value='';
  assert.throws(()=>requestParts(draft,{}),/path/);
  assert.equal(op.params[0].value,'a/b');
});
test('JSON response extraction is limited to own keys and indices',()=>{
  assert.equal(extract({items:[{token:'test'}]},'$.items[0].token'),'test');
  assert.throws(()=>extract({},'$.constructor'));
  assert.throws(()=>extract({},'$.absent'));
  assert.ok(!h('<script>"').includes('<'));
  assert.deepEqual(diff([{id:'a'},{id:'b'}],[{id:'a',path:'/1'},{id:'c'}]),{added:1,changed:1,removed:1});
});
test('the exact built-in signature sample signs the final UTF-8 body',async()=>{
  const src=require('node:fs').readFileSync(require.resolve('../frontend/api_test_ui.js'),'utf8');
  const sample=src.match(/const example=.([^`]+?)`;/)[1];
  const req=await prepare({method:'POST',url:'https://app.test',env:{appId:'app',appSecret:'test'},
    body:'{"name":"测试"}',scripts:[sample]});
  const headers=req.headers;
  assert.match(headers.timestamp,/^\d{13}$/);
  assert.equal(headers.sign,createHmac('sha256','test').update('app'+headers.timestamp+headers.nonce+req.body).digest('hex'));
});
