'use strict';
(() => {
  const $=id=>document.getElementById(id);
  const make=(tag,text,cls)=>{
    const node=document.createElement(tag);
    if(text!==undefined) node.textContent=text;
    if(cls) node.className=cls;
    return node;
  };
  const set=(id,text)=>{$(id).textContent=text;};
  const count=n=>n.toLocaleString('en-US');
  const data=JSON.parse($('data').textContent);
  const totals=data.summary;
  const title=u=>u.revisions.map(r=>data.revisions[r]).join(', ');
  const unitRows=Object.entries(data.units).map(([run,u])=>({run:Number(run),...u}));
  const partition=o=>o.client+'-'+o.target;
  const contexts=new Map(unitRows.map(u=>[partition(u),data.clients[u.client]+' / '+data.targets[u.target]]));
  for(const [key,label] of contexts){
    const opt=make('option',label);
    opt.value=key;
    $('context').append(opt);
  }
  $('workspace').hidden=contexts.size<2;
  set('overview',count(totals.loaded)+' of '+count(totals.functions)+' recorded type checks loaded from disk. '+
      count(totals.feature_loads)+' matched across library feature changes.');
  set('limits',data.toolchain.rustc.split('\n')[0]+' · '+count(data.audit_checks)+' ordinary Cargo audits. '+
    'The table covers named functions and methods. It excludes '+count(totals.expanded)+' generated or missing spans, '+
    count(totals.other_bodies)+' other bodies and '+count(totals.truncated)+' entries above the recording limit. '+
    'Matching compiler fingerprints alone cannot establish identical program behavior.');
  const all=data.functions.map((owner,i)=>{
    const byRun=new Map(owner.reads.map(r=>[r.run,r]));
    const first=owner.reads[0];
    const versions=new Set(owner.reads.map(r=>r.typeck));
    const hits=owner.reads.reduce((sum,r)=>sum+Number(r.loaded),0);
    const search=[owner.key,...new Set(owner.reads.map(r=>r.name+' '+r.file))].join(' ').toLowerCase();
    return {owner,i,first,byRun,changed:versions.size>1,hits,search};
  });
  const PAGE=12;
  let page=0, filtered=[], selected=null, builds=[], column=0, focused;
  const status=r=>!r?'gap':r.loaded?'cached':r.color==='green'?'same':'fresh';
  const labels={gap:'Unobserved',cached:'Loaded from disk',same:'Recomputed, green',fresh:'Computed'};
  const tokens=(id,values)=>{
    const box=$(id);
    box.replaceChildren();
    if(values.length) box.append(...values.map(v=>make('span',v)));
    else box.append(make('span','None'));
  };
  function icon(kind){
    const ns='http://www.w3.org/2000/svg';
    const svg=document.createElementNS(ns,'svg');
    svg.setAttribute('viewBox','0 0 16 16');
    svg.setAttribute('aria-hidden','true');
    const path=document.createElementNS(ns,'path');
    path.setAttribute('d',({cached:'M8 2v9m-4-4 4 4 4-4M4 14h8',fresh:'M5 8h6',gap:'M6.5 8h3',same:'M4 4a5.5 5.5 0 1 1-1 7M4 1v4h4'})[kind]);
    path.setAttribute('stroke','currentColor');
    path.setAttribute('stroke-width',kind==='fresh'?'3':'1.5');
    path.setAttribute('stroke-linecap','round');
    path.setAttribute('stroke-linejoin','round');
    path.setAttribute('fill','none');
    svg.append(path);
    return svg;
  }
  function choose(item,col,keyboard=false){
    selected=item;column=col;
    if(!selected){$('detail').hidden=true;return;}
    const u=builds[col];
    const row=item.byRun.get(u.run);
    const kind=status(row);
    if(focused){
      focused.setAttribute('aria-pressed','false');
      focused.tabIndex=-1;
      focused.closest('tr').querySelector('th').classList.remove('active');
    }
    $('rows').querySelectorAll('thead .active').forEach(n=>n.classList.remove('active'));
    const cell=$('rows').querySelector('[data-entry="'+item.i+'"][data-column="'+col+'"]');
    if(cell){
      focused=cell;
      cell.setAttribute('aria-pressed','true');
      cell.tabIndex=0;
      cell.closest('tr').querySelector('th').classList.add('active');
      $('rows').querySelector('[data-header="'+col+'"]').classList.add('active');
      if(keyboard) cell.focus({preventScroll:true});
      cell.scrollIntoView({block:'nearest',inline:'nearest'});
    }
    $('detail').hidden=false;
    set('run',title(u)+' · Run '+u.run);
    set('function',(row||item.first).name);
    set('site',row?row.file+' · Line '+row.line+', column '+row.column:'No recorded source location in this build');
    set('state',labels[kind]);
    const messages={
      fresh:'The type-check provider ran for this function.',
      same:'The provider ran again. Rustc marked the result unchanged.',
      cached:row?.previous!=null?'The preceding observation has the same compiler key and type-check fingerprint.':'Rustc loaded this result. There is no matching observation in the preceding successful unit.',
      gap:u.status==='fail'?'The client failed to compile. Failed units have no positive function receipts.':
        u.status==='unknown'?'This build could not be classified.':'The function may be inactive or outside the recorded set. This cell gives no evidence about its result.'
    };
    set('explain',messages[kind]);
    const previous=row?.previous;
    const jump=previous==null?-1:builds.findIndex(v=>v.run===previous);
    $('jump').hidden=jump<0;
    if(jump>=0){
      set('jump','View run '+previous+' →');
      $('jump').onclick=()=>choose(item,jump,true);
    }
    set('guard',u.guard.when);
    set('requests',count(u.guard.count)+(u.guard.count===1?' request':' requests')+' in this group. Checked with '+
        (u.local.length?u.local.join(', '):'no additional flags')+'.');
    tokens('enabled',u.status==='unknown'?['Unknown']:u.features);
    tokens('upstream',u.status==='unknown'?['Unknown']:u.api);
    set('key',item.owner.key);
    $('fingerprints').hidden=!row;
    if(row){
      set('typeck',row.typeck);
      set('borrowck',row.borrowck);
    }
    const absent=item.owner.unobserved.reduce((n,v)=>n+v.condition.count*v.revisions.length,0);
    set('missing',absent?'No result for this key in '+count(absent)+' supported '+(absent===1?'build.':'builds.'):'Observed throughout the requested family.');
  }
  function render(){
    const pageRows=filtered.slice(page*PAGE,(page+1)*PAGE);
    $('empty').hidden=!!pageRows.length;
    $('page').hidden=$('viewport').hidden=!pageRows.length;
    const table=$('rows');table.replaceChildren();focused=null;
    $('detail').hidden=true;
    if(!pageRows.length){
      set('emptyNote',all.length?'Try another name, file or filter.':'No supported function returned a recorded result.');
      $('clear').hidden=!all.length;
      return;
    }
    set('range',(page*PAGE+1)+'–'+(page*PAGE+pageRows.length)+' of '+count(filtered.length));
    $('prev').disabled=!page;
    $('more').disabled=(page+1)*PAGE>=filtered.length;
    const small=matchMedia('(max-width:600px)').matches;
    const width=small?118:182;
    table.style.minWidth=(width+builds.length*(small?38:30)+12)+'px';
    const cols=make('colgroup');
    const label=make('col');label.style.width=width+'px';cols.append(label);
    cols.append(...builds.map(()=>make('col')));table.append(cols);
    const head=table.createTHead(),releases=head.insertRow(),runs=head.insertRow();
    releases.append(make('th','Revision','label-cell'));runs.append(make('th','Function','label-cell'));
    let group=null,prev;
    for(const [col,u] of builds.entries()){
      const name=title(u);
      if(!group||prev!==name){
        group=make('th',name);group.scope='colgroup';group.title=name;
        releases.append(group);prev=name;
      }else group.colSpan++;
      const th=make('th',String(u.run));th.scope='col';th.dataset.header=col;
      th.title='Run '+u.run+' · '+name+' · '+u.guard.when;
      runs.append(th);
    }
    const body=table.createTBody();
    for(const [ri,item] of pageRows.entries()){
      const tr=body.insertRow(), heading=make('th',undefined,'label-cell');
      const fn=item.first;
      heading.title=fn.name+' · '+fn.file+' line '+fn.line+' · '+item.owner.key;
      heading.scope='row';
      heading.append(make('span',fn.name,'mono'));
      tr.append(heading);
      for(const [col,u] of builds.entries()){
        const read=item.byRun.get(u.run),kind=status(read);
        const td=tr.insertCell();
        const b=make('button',undefined,kind);
        b.type='button'; b.dataset.entry=item.i;b.dataset.column=col;
        b.title=(read||fn).name+' · '+title(u)+' · Run '+u.run+' · '+labels[kind]+' · '+u.guard.when;
        b.setAttribute('aria-label',b.title);b.setAttribute('aria-pressed','false');b.tabIndex=-1;
        b.append(icon(kind));
        b.onclick=()=>choose(item,col);
        b.onkeydown=e=>{
          const move={ArrowDown:[1,0],ArrowUp:[-1,0],ArrowRight:[0,1],ArrowLeft:[0,-1]}[e.key];
          if(!move)return;
          e.preventDefault();
          const nr=ri+move[0],nc=col+move[1];
          if(nr>=0&&nr<pageRows.length&&nc>=0&&nc<builds.length)choose(pageRows[nr],nc,true);
        };
        td.append(b);
      }
    }
    if(!pageRows.includes(selected)){
      selected=pageRows[0];
      column=builds.findIndex(u=>selected.byRun.get(u.run)?.previous!=null);
      if(column<0) column=builds.findIndex(u=>selected.byRun.has(u.run));
    }
    choose(selected,Math.max(0,column));
  }
  function filter(){
    const key=$('context').value, text=$('search').value.trim().toLowerCase(), scope=$('scope').value;
    builds=unitRows.filter(u=>partition(u)===key);
    set('crate',contexts.get(key)||'No completed observations');
    filtered=all.filter(item=>partition(item.owner)===key&&item.search.includes(text)&&
      (scope==='all'||(scope==='loaded'&&item.hits)||(scope==='changed'&&item.changed)||
       (scope==='absent'&&item.owner.unobserved.length)));
    filtered.sort((a,b)=>Number(b.changed)-Number(a.changed)||b.hits-a.hits||
      a.first.name.localeCompare(b.first.name)||a.owner.key.localeCompare(b.owner.key));
    selected=null;page=0;render();
  }
  $('context').onchange=filter;
  $('scope').onchange=filter;
  $('search').oninput=filter;
  $('prev').onclick=()=>{page--;render();};
  $('more').onclick=()=>{page++;render();};
  $('clear').onclick=()=>{$('search').value='';$('scope').value='all';filter();$('search').focus();};
  $('download').onclick=()=>{
    const blob=new Blob([JSON.stringify(data,null,2)+'\n'],{type:'application/json'});
    const url=URL.createObjectURL(blob),a=make('a');
    a.download='branchline-owners.json';a.href=url;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  filter();
})();
