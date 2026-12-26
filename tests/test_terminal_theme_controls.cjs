const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');
const start=html.indexOf('const MON_TERMINAL_FONTS=');
const end=html.indexOf('function monBuildXtermOptions()',start);
assert.ok(start>=0&&end>start);
const source=html.slice(start,end);
function fixture(saved={}){
  const fields=Object.fromEntries(['mt-font','mt-font-custom','mt-bg','mt-fg','mt-cursor','mt-sel','mt-prompt','mt-user'].map(k=>[k,{value:'',readOnly:false,style:{}}]));
  const defaults={background:'#10161E',foreground:'#F1F5FA',cursor:'#7EADF2',selectionBackground:'rgba(126,173,242,.28)',promptColor:'#66BF9B',userColor:'#79BED4'};
  const css={'--terminal-bg':'#FFFFFF','--terminal-fg':'#172033','--terminal-cursor':'#2868C7','--terminal-select':'rgba(40,104,199,.18)'};
  const resized=[];
  const ctx=vm.createContext({
    DEF_CFG:{terminal:{console_theme:defaults}},MON_TERM_THEME:{...defaults,green:'#66BF9B',cyan:'#79BED4'},
    CFG:{terminal:{console_theme:saved}},document:{documentElement:{dataset:{uiTheme:'light'}},getElementById:k=>fields[k]},
    getComputedStyle:()=>({getPropertyValue:k=>css[k]||''}),
    themeHex:c=>/^#[0-9a-f]{6}$/i.test(c),_hexLum:()=>1,monUpdateThemePreview:()=>{},
    monTermInst:{a:{term:{options:{}}},b:{term:{options:{}}}},monQueueTermResize:id=>resized.push(id),
  });
  vm.runInContext(source,ctx);
  return {ctx,fields,resized,run:s=>vm.runInContext(s,ctx)};
}
test('automatic colors follow the active CSS theme',()=>{
  const f=fixture();
  assert.equal(f.run('monGetConsoleTheme().background'),'#FFFFFF');
  f.ctx.document.documentElement.dataset.uiTheme='dark';
  assert.equal(f.run('monGetConsoleTheme().foreground'),'#172033');
  assert.equal(f.run('monBuildXtermTheme().red'),'#B42336');
});
test('legacy custom colors and explicit custom mode are retained',()=>{
  assert.equal(fixture({background:'#112233'}).run('monGetConsoleTheme().background'),'#112233');
  assert.equal(fixture({colorMode:'custom',background:'#10161E'}).run('monGetConsoleTheme().background'),'#10161E');
  assert.equal(fixture({colorMode:'auto',background:'#112233'}).run('monGetConsoleTheme().background'),'#FFFFFF');
});
test('opening automatic mode preserves custom draft and toggling restores it',()=>{
  const f=fixture();
  f.run("monThemeDraftCustom=['#123456','#234567','#345678','rgba(1,2,3,.2)','#456789','#567890'];monSetConsoleColorMode('auto',true)");
  assert.equal(f.fields['mt-bg'].value,'#FFFFFF');
  assert.equal(f.fields['mt-bg'].readOnly,true);
  f.run("monSetConsoleColorMode('custom')");
  assert.equal(f.fields['mt-bg'].value,'#123456');
  assert.equal(f.fields['mt-bg'].readOnly,false);
  f.fields['mt-bg'].value='#ABCDEF';
  f.run("monSetConsoleColorMode('auto');monSetConsoleColorMode('custom')");
  assert.equal(f.fields['mt-bg'].value,'#ABCDEF');
});
test('font selection and custom font preview update existing terminals',()=>{
  const f=fixture();
  f.fields['mt-font'].value='__custom__';
  f.fields['mt-font-custom'].value='My Mono, monospace';
  f.run('monTerminalFontChanged()');
  assert.equal(f.fields['mt-font-custom'].style.display,'');
  assert.equal(f.ctx.monTermInst.a.term.options.fontFamily,'My Mono, monospace');
  assert.equal(f.ctx.monTermInst.b.term.options.fontFamily,'My Mono, monospace');
  assert.deepEqual(f.resized,['a','b']);
  f.fields['mt-font'].value='Consolas,monospace';
  f.run('monTerminalFontChanged()');
  assert.equal(f.ctx.monTermInst.a.term.options.fontFamily,'Consolas,monospace');
  assert.equal(f.fields['mt-font-custom'].style.display,'none');
});
test('cancel restores saved terminal options and save applies immediately',()=>{
  assert.match(html,/if\(id==='mo-mon-theme'&&monFontPreviewActive\)\{monFontPreviewActive=false;monApplyConsoleThemeAll\(\)\}/);
  assert.match(html,/CFG\.terminal\.console_theme=theme;\s*monFontPreviewActive=false;\s*monApplyConsoleThemeAll\(\)/);
});

test('light workspace uses bright prompts on a dark glass terminal',()=>{
  const f=fixture();
  f.ctx.getComputedStyle=()=>({getPropertyValue:k=>k==='--terminal-bg'?'#101c2b':''});
  f.ctx._hexLum=()=>0.01;
  assert.equal(f.run('monGetConsoleTheme().promptColor'),'#66BF9B');
  assert.equal(f.run('monGetConsoleTheme().userColor'),'#79BED4');
});
