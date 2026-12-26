const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync('frontend/workspace_ui.js','utf8');
test('tree navigation respects permissions and independent expansion',()=>{
  const tree={hidden:true,innerHTML:'',querySelector:()=>null};
  const ctx=vm.createContext({
    document:{activeElement:null,querySelector:()=>({append(){}}),getElementById:()=>tree},
    canAccess:p=>p!=='secret',isLoggedIn:()=>true,escH:String,
    workspaceIcon:()=>'',workspacePageTabMeta:p=>({title:p,icon:'home'}),
    workspaceSearchAliases:()=>'',
  });
  vm.runInContext(`const WORKSPACE_CATEGORIES={resources:{label:'资源',pages:['a','secret']},operations:{label:'运维',pages:['b']}};
    const workspaceNav={layout:'tree',expanded:{resources:true,operations:false}};`+
    source.slice(source.indexOf('function workspaceRenderTree('),source.indexOf('function workspaceNavSync(')),ctx);
  vm.runInContext("workspaceRenderTree('a','')",ctx);
  assert.match(tree.innerHTML,/data-tree-category="resources" aria-expanded="true"/);
  assert.match(tree.innerHTML,/data-tree-category="operations" aria-expanded="false"/);
  assert.doesNotMatch(tree.innerHTML,/secret/);
  vm.runInContext("workspaceRenderTree('a','b')",ctx);
  assert.match(tree.innerHTML,/data-tree-page="b"/);
  assert.doesNotMatch(tree.innerHTML,/data-tree-page="a"/);
});
