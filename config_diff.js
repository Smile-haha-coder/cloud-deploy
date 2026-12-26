/* Deployment configuration comparison. Works in the browser and in Node tests. */
(function(root, factory){
  const api=factory();
  if(typeof module==='object'&&module.exports)module.exports=api;
  if(root)root.CdpConfigDiff=api;
})(typeof globalThis!=='undefined'?globalThis:this, function(){
  'use strict';
  const MAX_CELLS=1200000;

  function linesOf(value){
    const text=String(value??'').replace(/\r\n?/g,'\n');
    if(!text)return{lines:[],newline:false};
    const newline=text.endsWith('\n');
    const lines=text.split('\n');
    if(newline)lines.pop();
    return{lines,newline};
  }

  function uniqueAnchors(a,b,a0,a1,b0,b1){
    const old=new Map(),next=new Map();
    for(let i=a0;i<a1;i++){
      const x=old.get(a[i]);
      old.set(a[i],x?{count:x.count+1,index:x.index}:{count:1,index:i});
    }
    for(let i=b0;i<b1;i++){
      const x=next.get(b[i]);
      next.set(b[i],x?{count:x.count+1,index:x.index}:{count:1,index:i});
    }
    const candidates=[];
    for(let i=a0;i<a1;i++){
      const x=old.get(a[i]),y=next.get(a[i]);
      if(x.count===1&&y?.count===1)candidates.push([i,y.index]);
    }
    const tails=[],previous=new Int32Array(candidates.length).fill(-1);
    for(let i=0;i<candidates.length;i++){
      const value=candidates[i][1];
      let lo=0,hi=tails.length;
      while(lo<hi){const mid=(lo+hi)>>1;if(candidates[tails[mid]][1]<value)lo=mid+1;else hi=mid}
      if(lo)previous[i]=tails[lo-1];
      tails[lo]=i;
    }
    const out=[];
    let index=tails.length?tails[tails.length-1]:-1;
    while(index>=0){out.push(candidates[index]);index=previous[index]}
    return out.reverse();
  }

  function operations(a,b){
    const out=[];
    let approximate=false;
    const same=(i,j)=>out.push({type:'same',old:a[i],next:b[j],oldNo:i+1,newNo:j+1});
    const del=i=>out.push({type:'remove',old:a[i],oldNo:i+1});
    const add=j=>out.push({type:'add',next:b[j],newNo:j+1});
    function fallback(a0,a1,b0,b1){
      // Bound memory and runtime for very large regions with repeated lines.
      // Matching is monotonic but may not be the shortest possible diff.
      approximate=true;
      const positions=new Map();
      for(let j=b0;j<b1;j++){
        if(!positions.has(b[j]))positions.set(b[j],[]);
        positions.get(b[j]).push(j);
      }
      const offsets=new Map();
      let next=b0,old=a0;
      for(let i=a0;i<a1;i++){
        const list=positions.get(a[i])||[];
        let k=offsets.get(a[i])||0;
        while(k<list.length&&list[k]<next)k++;
        offsets.set(a[i],k);
        if(k>=list.length)continue;
        const j=list[k];
        while(old<i)del(old++);
        while(next<j)add(next++);
        same(i,j);old=i+1;next=j+1;
      }
      while(old<a1)del(old++);
      while(next<b1)add(next++);
    }
    function walk(a0,a1,b0,b1,depth){
      while(a0<a1&&b0<b1&&a[a0]===b[b0])same(a0++,b0++);
      let suffix=0;
      while(a0<a1-suffix&&b0<b1-suffix&&a[a1-1-suffix]===b[b1-1-suffix])suffix++;
      const ae=a1-suffix,be=b1-suffix,n=ae-a0,m=be-b0;
      if(!n){for(let j=b0;j<be;j++)add(j)}
      else if(!m){for(let i=a0;i<ae;i++)del(i)}
      else if(n*m<=MAX_CELLS){
        const width=m+1,table=new Uint32Array((n+1)*width);
        for(let i=n-1;i>=0;i--){
          for(let j=m-1;j>=0;j--){
            const k=i*width+j;
            table[k]=a[a0+i]===b[b0+j]?1+table[(i+1)*width+j+1]
              :Math.max(table[(i+1)*width+j],table[k+1]);
          }
        }
        let i=0,j=0;
        while(i<n&&j<m){
          if(a[a0+i]===b[b0+j]){same(a0+i,b0+j);i++;j++}
          else if(table[(i+1)*width+j]>=table[i*width+j+1])del(a0+i++);
          else add(b0+j++);
        }
        while(i<n)del(a0+i++);
        while(j<m)add(b0+j++);
      }else{
        const anchors=depth<30?uniqueAnchors(a,b,a0,ae,b0,be):[];
        if(!anchors.length)fallback(a0,ae,b0,be);
        else{
          let i=a0,j=b0;
          for(const [ai,bj] of anchors){walk(i,ai,j,bj,depth+1);same(ai,bj);i=ai+1;j=bj+1}
          walk(i,ae,j,be,depth+1);
        }
      }
      for(let k=suffix;k>0;k--)same(a1-k,b1-k);
    }
    walk(0,a.length,0,b.length,0);
    return{ops:out,approximate};
  }

  function lineKey(value){
    const match=String(value||'').match(/^\s*(?:-\s*)?([^:#\[\]{}]+?):(?:\s|$)/);
    return match?match[1].trim():'';
  }
  function similar(left,right){
    const a=String(left||'').trim(),b=String(right||'').trim();
    if(!a||!b)return false;
    const ak=lineKey(a),bk=lineKey(b);
    if(ak||bk)return !!ak&&ak===bk;
    let prefix=0,suffix=0;
    while(prefix<Math.min(a.length,b.length)&&a[prefix]===b[prefix])prefix++;
    while(suffix<Math.min(a.length,b.length)-prefix&&a[a.length-1-suffix]===b[b.length-1-suffix])suffix++;
    return (prefix+suffix)/Math.max(a.length,b.length)>=0.55;
  }

  function compare(before,after){
    const left=linesOf(before),right=linesOf(after);
    const result=operations(left.lines,right.lines);
    const rows=[],stats={added:0,removed:0,modified:0};
    const push=(kind,l,r)=>{
      rows.push({kind,left:l?.old??null,right:r?.next??null,leftNo:l?.oldNo??null,rightNo:r?.newNo??null});
      if(kind==='add')stats.added++;
      else if(kind==='remove')stats.removed++;
      else if(kind==='change')stats.modified++;
    };
    for(let i=0;i<result.ops.length;){
      const op=result.ops[i];
      if(op.type==='same'){push('same',op,op);i++;continue}
      const removed=[],added=[];
      while(i<result.ops.length&&result.ops[i].type!=='same'){
        const item=result.ops[i++];
        (item.type==='remove'?removed:added).push(item);
      }
      let x=0,y=0;
      while(x<removed.length||y<added.length){
        if(x>=removed.length){push('add',null,added[y++]);continue}
        if(y>=added.length){push('remove',removed[x++],null);continue}
        if(similar(removed[x].old,added[y].next)){push('change',removed[x++],added[y++]);continue}
        const nextOld=removed.slice(x+1,x+9).findIndex(item=>similar(item.old,added[y].next));
        const nextNew=added.slice(y+1,y+9).findIndex(item=>similar(removed[x].old,item.next));
        if(nextNew>=0&&(nextOld<0||nextNew<=nextOld))push('add',null,added[y++]);
        else push('remove',removed[x++],null);
      }
    }
    if(left.lines.length&&right.lines.length&&left.newline!==right.newline){
      rows.push({kind:'change',left:left.newline?'文件末尾有换行':'文件末尾无换行',
        right:right.newline?'文件末尾有换行':'文件末尾无换行',leftNo:null,rightNo:null,meta:true});
      stats.modified++;
    }
    return{rows,stats,approximate:result.approximate};
  }

  function escape(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
  function visibleRows(rows,onlyChanges){
    if(!onlyChanges)return rows;
    const keep=new Set();
    rows.forEach((row,i)=>{if(row.kind!=='same')for(let k=Math.max(0,i-2);k<=Math.min(rows.length-1,i+2);k++)keep.add(k)});
    const out=[];let omitted=0;
    rows.forEach((row,i)=>{
      if(!keep.has(i)){omitted++;return}
      if(omitted){out.push({kind:'gap',count:omitted});omitted=0}
      out.push(row);
    });
    if(omitted)out.push({kind:'gap',count:omitted});
    return out;
  }
  function render(result,onlyChanges){
    const {rows,stats}=result;
    if(!rows.length)return '<div class="cfgdiff-empty">两侧均为空文件</div>';
    if(onlyChanges&&!stats.added&&!stats.removed&&!stats.modified)return '<div class="cfgdiff-empty">两份配置内容一致</div>';
    const line=(text,number,kind,side,meta)=>{
      const marker=kind==='add'&&side==='right'?'+':kind==='remove'&&side==='left'?'−':kind==='change'?'~':'';
      const state=text===null?'blank':kind;
      const label=kind==='add'?'新增':kind==='remove'?'删除':kind==='change'?'修改':'未变化';
      return `<div class="cfgdiff-cell ${side} ${state}${meta?' meta':''}"${marker?` aria-label="${label}"`:''}>`+
        `<span class="cfgdiff-num">${number??''}</span><span class="cfgdiff-mark">${marker}</span>`+
        `<code>${text===null?'':escape(text)||' '}</code></div>`;
    };
    return visibleRows(rows,onlyChanges).map(row=>row.kind==='gap'
      ?`<div class="cfgdiff-gap">··· 已折叠 ${row.count} 行未变化内容 ···</div>`
      :`<div class="cfgdiff-row">${line(row.left,row.leftNo,row.kind,'left',row.meta)}${line(row.right,row.rightNo,row.kind,'right',row.meta)}</div>`).join('');
  }
  return{compare,render};
});
