'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(require('node:path').join(__dirname,'../frontend/index.html'),'utf8');
function fixture(kind,count){
  const cols=Array.from({length:count},()=>({style:{}}));
  const heads=cols.map((_,i)=>({textContent:'列'+i,getBoundingClientRect:()=>({width:150}),appendChild(h){this.handle=h}}));
  const table={dataset:{rmColumns:kind},style:{},tHead:{rows:[{cells:heads}]},querySelectorAll:()=>cols};
  const classes=new Set(),storage={};
  const document={querySelectorAll:()=>[table],body:{classList:{add:v=>classes.add(v),remove:v=>classes.delete(v)}},
    createElement:()=>({events:{},setAttribute(){},setPointerCapture(){},addEventListener(k,v){this.events[k]=v}})};
  const localStorage={getItem:k=>storage[k]??null,setItem:(k,v)=>storage[k]=v};
  const ctx={document,localStorage};
  vm.createContext(ctx);
  vm.runInContext(html.slice(html.indexOf('const rmMachineColumnDefaults='),html.indexOf('function rMchRows(){')),ctx);
  ctx.initRmMachineColumns();
  return {ctx,cols,heads,table,classes,storage};
}
test('bastion and ssh columns resize independently and retain sizes',()=>{
  for(const [kind,count] of [['bas',6],['ssh',8]]){
    const f=fixture(kind,count),handle=f.heads[1].handle;
    assert.match(f.table.style.width,/max\(100%/);
    f.ctx.initRmMachineColumns();
    assert.equal(f.heads[1].handle,handle);
    const event=(x)=>({button:0,pointerId:7,clientX:x,preventDefault(){}});
    handle.events.pointerdown(event(100));
    handle.events.pointermove(event(180));
    assert.equal(f.cols[1].style.width,'230px');
    handle.events.pointerup(event(180));
    assert.equal(f.classes.size,0);
    assert.equal(JSON.parse(f.storage['cd-rm-columns-'+kind])[1],230);
    handle.events.keydown({key:'ArrowLeft',preventDefault(){}});
    assert.equal(f.cols[1].style.width,'214px');
  }
});
