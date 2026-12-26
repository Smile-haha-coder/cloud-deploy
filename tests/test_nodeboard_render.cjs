'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'..','frontend','ops_ui.js'),'utf8');
const start=source.indexOf('function nodeBoardPatchNode(');
const end=source.indexOf('function nodeBoardPatchGrid(',start);
assert.ok(start>=0&&end>start);
const context={};
vm.runInNewContext(source.slice(start,end),context);

// Minimal DOM implementation for exercising in-place meter updates.
class Element {
  constructor(name,attrs={},children=[]){
    this.nodeType=1;this.nodeName=name;this.attrs={...attrs};this.childNodes=children;
  }
  get attributes(){return Object.entries(this.attrs).map(([name,value])=>({name,value}))}
  hasAttribute(k){return k in this.attrs}
  getAttribute(k){return this.attrs[k]??null}
  setAttribute(k,v){this.attrs[k]=v}
  removeAttribute(k){delete this.attrs[k]}
  isEqualNode(){return false}
  appendChild(n){this.childNodes.push(n)}
  cloneNode(){return new Element(this.nodeName,this.attrs,this.childNodes.map(n=>n.cloneNode(true)))}
}
test('refresh updates the meter in place and keeps its parent mounted',()=>{
  const meter=new Element('I',{style:'width:20%'});
  const track=new Element('DIV',{class:'nb-meter'},[meter]);
  const next=new Element('DIV',{class:'nb-meter'},[new Element('I',{style:'width:75%'})]);
  context.nodeBoardPatchNode(track,next);
  assert.equal(track.childNodes[0],meter);
  assert.equal(meter.getAttribute('style'),'width:75%');
});
test('refresh removes obsolete attributes',()=>{
  const node=new Element('DIV',{class:'old',title:'old'});
  context.nodeBoardPatchNode(node,new Element('DIV',{class:'new'}));
  assert.equal(node.getAttribute('class'),'new');
  assert.equal(node.getAttribute('title'),null);
});
