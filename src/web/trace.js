'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const el = (tag,text,cls) => {
    const p = document.createElement(tag);
    if(text !== undefined) p.textContent = text;
    if(cls) p.className = cls;
    return p;
  };
  const set = (id,value) => { $(id).textContent = value; };
  const button = (text,click,cls) => {
    const b=el('button',text,cls);
    b.type='button';
    b.addEventListener('click',click);
    return b;
  };
  const count = n => n.toLocaleString('en-US');
  const list = a => a.length ? a.join(', ') : 'none';
  const data = JSON.parse($('data').textContent);
  const {view,batches} = data;
  const byId = new Map(batches.map(b=>[b.run,b]));
  const queries = new Map(view.queries.map(q=>[q.id,q]));
  const title = item => queries.get(item).aliases.join(', ');
  const cells = new Map();
  const typechecks = b=>cells.get(b.run);
  const owners = new Set();
  const positions = [];
  const stats = {typeck_loaded:0,typeck_computed:0,green_recomputed:0,nodes:0,edges:0};
  for(const b of batches) {
    const index = new Map();
    cells.set(b.run,index);
    for(const owner of b.roots) {
      index.set(owner.query,owner);
      owners.add(owner.query);
      if(b.nodes[owner.typeck].loaded)positions.push([b.run,owner.typeck]);
    }
    for(const k of Object.keys(stats))stats[k]+=b.summary[k];
  }
  const items = [...owners].sort((a,b)=>a-b);
  const firstLoad = positions.find(([r,j])=>{
    const p = byId.get(r).previous;
    return p?.changed_resolution && p.matches.some(m=>m.typeck===j);
  }) || positions[0];
  const start = firstLoad || [batches[0].run,batches[0].roots[0]?.typeck];
  const pageSize=24;
  const colSize=12;
  let top=0, left=0, active, node, currentItem;
  const trail=[];
  const codeFor = n=>n.loaded?'loaded':n.color==='green'?'again':'computed';
  const captions = {loaded:'Disk load',again:'Recomputed, green',computed:'Computed'};
  function init() {
    set('crate',view.package);
    document.title=view.package+' · Branchline compiler queries';
    for(const b of batches) {
      const name='Run '+b.run+' · '+b.revision;
      const key=b.requested.length?b.requested.join(', '):'No requested features';
      const pick=button(undefined,()=>choose(b.run));
      pick.dataset.run=b.run;
      pick.append(el('strong',name),el('small',key),el('span',b.summary.typeck_loaded+' loaded · '+b.summary.typeck_computed+' computed','label'));
      $('choices').append(pick);
      const opt=el('option',name+' · '+key);
      opt.value=b.run;
      $('picker').append(opt);
    }
    for(const [name,value] of [
      ['Batches',batches.length],['Type checks',stats.typeck_loaded+stats.typeck_computed],
      ['Disk loads',stats.typeck_loaded],['Provider calls',stats.typeck_computed],
      ['Nodes',stats.nodes],['Edges',stats.edges]]) {
      $('run').append(el('dt',name),el('dd',count(value)));
    }
    set('footer',view.package+' · '+(view.family_cache?'One cache per target':'Separate caches by target, request and items')+' · Offline report');
    set('omitted',view.omitted+' failed or unavailable batches are excluded. An interruption leaves the next successful batch without a paired predecessor.');
    if(data.audit_disagreements!==0||data.skipped_audits!==0) {
      $('warning').hidden=false;
      set('warning','Some ordinary builds disagreed or were skipped. Check the release report before relying on verdicts.');
    }
    $('picker').onchange=()=>choose(Number($('picker').value));
    $('back').onclick=()=>{if(trail.length)open(...trail.pop(),false);};
    $('reset').disabled=!firstLoad;
    if(firstLoad) {
      const prior=byId.get(firstLoad[0]).previous;
      if(prior?.changed_resolution)set('reset','First load across features');
      $('reset').onclick=()=>open(...firstLoad);
    }
    $('filter').oninput=search;
    $('download').onclick=()=>{
      const a=el('a');
      a.href=URL.createObjectURL(new Blob([$('data').textContent],{type:'application/json'}));
      a.download='branchline-trace.json';
      a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    };
    const run=view.run??start[0];
    const j=view.node??(view.run==null?start[1]:byId.get(run).roots[0]?.typeck);
    open(run,j);
  }
  function choose(id) {
    const b=byId.get(id);
    const owner=typechecks(b).get(currentItem) || b.roots[0];
    const next=active?.nodes[node]?.kind==='mir_borrowck'?owner?.borrowck:owner?.typeck;
    open(id,next);
  }
  function open(run,id,push=true) {
    if(push && active && (active.run!==run||node!==id)) {
      trail.push([active.run,node]);
      if(trail.length>200)trail.shift();
    }
    active=byId.get(run);
    node=id;
    const n=active.nodes[node];
    const owner=active.roots.find(q=>q.typeck===id||q.borrowck===id);
    currentItem=owner?.query;
    $('back').disabled=!trail.length;
    $('picker').value=run;
    for(const b of $('choices').children)b.setAttribute('aria-current',Number(b.dataset.run)===run);
    const r=items.indexOf(currentItem);
    if(r>=0)top=Math.floor(r/pageSize)*pageSize;
    left=Math.floor(batches.indexOf(active)/colSize)*colSize;
    set('sub','Run '+run+' · '+active.revision+' · '+active.target+' · Requested features '+list(active.requested));
    matrix();
    set('nodeName',owner?title(owner.query):n?n.kind:'No owner');
    set('result',!n?'':owner?captions[codeFor(n)]:n.loaded?'Disk load':n.color);
    set('context',n?'Node '+id+' · '+n.kind+' · Cache '+active.lane:'No item was selected for this build.');
    $('switch').replaceChildren();
    $('parent').replaceChildren();
    $('users').replaceChildren();
    set('body','');
    set('reason','');
    $('graph').hidden=!n;
    outcomes(owner,n);
    if(!n)return;
    if(owner) {
      for(const [name,index] of [['Type check',owner.typeck],['Borrow check',owner.borrowck]]) {
        const btn=button(name,()=>open(run,index));
        btn.setAttribute('aria-pressed',index===id);
        $('switch').append(btn);
      }
      set('body',queries.get(owner.query).body);
      const calls=id===owner.typeck?owner.typeck_calls:owner.borrowck_calls;
      set('reason',n.loaded?'rustc loaded this result from disk. The provider did not run.':
        'The provider ran '+(calls===1?'once':count(calls)+' times')+'.'+(n.color==='green'?' The result stayed green after recomputation.':''));
      const previous=active.previous;
      const match=previous?.matches.find(m=>m.typeck===id);
      if(match) {
        $('parent').append(button('Run '+previous.run+' · Node '+match.previous_typeck,()=>open(previous.run,match.previous_typeck)));
        const detail=previous.changed_resolution?
          'Resolved features changed from '+list(previous.resolved)+' to '+list(active.resolved)+'.':
          'Same item and key on '+previous.revision+'. Resolved features stayed the same.';
        $('parent').append(el('span', detail));
      } else if(n.loaded) {
        set('parent','No adjacent matching owner is available to identify a previous build.');
      }
    } else {
      set('reason','No provider counter is installed for this dependency. Follow a caller to the item that used it.');
    }
    for(const user of active.groups[n.group]) {
      const row=el('div');
      row.append(el('strong',user.client),el('span',count(user.count)+(user.count===1?' assignment':' assignments')),el('code',user.when));
      $('users').append(row);
    }
    const callers=[];
    active.nodes.forEach((x,i)=>{if(x.dependencies.includes(id))callers.push(i);});
    set('graphSub','Run '+run+' · '+count(active.nodes.length)+' nodes · '+count(active.summary.edges)+' edges. Select either side to follow a recorded dependency.');
    set('left','Used by ('+count(callers.length)+')');
    set('right','Reads ('+count(n.dependencies.length)+')');
    $('neighbors').classList.toggle('no-left',callers.length===0);
    $('neighbors').classList.toggle('no-right',!n.dependencies.length);
    neighbors('callers',callers);
    neighbors('deps',n.dependencies);
    set('nodeIndex','Node '+id);
    set('kind',n.kind);
    set('key',n.key);
    set('color',n.color+' · '+(n.loaded?'disk load':'no disk load recorded'));
    $('filter').value='';
    search();
  }
  function outcomes(owner,node) {
    const row=owner&&node&&data.values?.items.find(t=>t.query===owner.query&&t.target===active.target);
    $('outcomes').hidden=!row;
    $('buckets').replaceChildren();
    $('gaps').replaceChildren();
    if(!row)return;
    const kind=node.kind;
    const groups=row[kind];
    const word=kind==='typeck'?'Type-check':'Borrow-check';
    const tally=groups.length===1?'1 fingerprint':count(groups.length)+' fingerprints';
    set('outcomesTitle',word+' results for '+title(owner.query));
    set('outcomesSub',tally+' · '+count(row.observed)+' of '+count(row.requested)+' requested builds observed on '+row.target+'. Select a run to see its input.');
    const current=kind==='typeck'?owner.typeck_result:owner.borrowck_result;
    for(const group of groups) {
      const box=el('div',undefined,'bucket');
      const selected=group.result===current&&group.key===node.key;
      if(selected)box.classList.add('current');
      const key=el('div',undefined,'result-key');
      key.append(el('strong',count(group.count)+(group.count===1?' build':' builds')),el('code',group.result));
      if(selected)key.append(el('span','Selected result'));
      const conditions=el('div');
      for(const member of group.members) {
        const line=el('div',undefined,'member');
        const desc=el('div');
        desc.append(el('strong',member.revision+' / '+member.client),el('code',member.condition.when));
        const jump=el('div',undefined,'jumps');
        for(const read of member.reads) {
          const change=button('Run '+read.run,()=>open(read.run,read.node));
          change.setAttribute('aria-pressed',read.run===active.run&&active.nodes[read.node]===node);
          change.title='Node '+read.node+' · Guard '+read.guard;
          jump.append(change);
        }
        line.append(desc,el('span',count(member.condition.count),'label'),jump);
        conditions.append(line);
      }
      box.append(key,conditions);
      $('buckets').append(box);
    }
    if(row.without_result){
      $('gaps').append(el('strong',count(row.without_result)+' without a recorded result'));
      for(const gap of row.unobserved){
        $('gaps').append(el('span',gap.client+' / '+gap.revisions.join(', ')+' · '+gap.condition.when));
      }
    }
  }
  function link(j) {
    const b=button(undefined,()=>open(active.run,j));
    b.append(el('span',active.nodes[j].kind,'mono'),el('span','№ '+j));
    return b;
  }
  function neighbors(name,ids) {
    const box=$(name);
    box.replaceChildren();
    if(!ids.length)box.append(el('p','None recorded'));
    const append=start=>{
      for(const j of ids.slice(start,start+100))box.append(link(j));
      if(ids.length>start+100) {
        const more=button('Show more',()=>{more.remove();append(start+100);});
        box.append(more);
      }
    };
    append(0);
    box.scrollTop=0;
  }
  function search() {
    const term=$('filter').value.toLowerCase().trim().replace(/^#/,'');
    const box=$('matches');
    box.hidden=!term;
    box.replaceChildren();
    if(!term)return;
    const ids=[];
    active.nodes.forEach((n,j)=>{
      if(String(j)===term||n.kind.toLowerCase().includes(term)||n.key===term)ids.push(j);
    });
    box.append(el('p',ids.length?(ids.length>100?'First 100 of '+count(ids.length)+' matching nodes':count(ids.length)+' matching nodes'):'No matching nodes'));
    for(const j of ids.slice(0,100))box.append(link(j));
  }
  function matrix() {
    const table=$('matrix');
    const refocus=table.contains(document.activeElement);
    table.replaceChildren();
    const shown=batches.slice(left,left+colSize);
    table.style.minWidth=(108+shown.length*44)+'px';
    const head=table.createTHead().insertRow();
    head.append(el('th','Item / run'));
    for(const b of shown) {
      const th=el('th',b.run,b===active?'selected':'');
      th.title=b.revision+' · Requested '+list(b.requested);
      th.scope='col';
      head.append(th);
    }
    const tbody=table.createTBody();
    for(const q of items.slice(top,top+pageSize)) {
      const row=tbody.insertRow();
      const name=title(q);
      const th=el('th',name,currentItem===q?'selected':'');
      th.scope='row';
      row.append(th);
      for(const b of shown) {
        const td=row.insertCell();
        const root=typechecks(b).get(q);
        if(!root) {
          const gap=el('span','—','absent');
          gap.setAttribute('aria-label','No owner');
          td.append(gap);
          continue;
        }
        const j=root.typeck, n=b.nodes[j], kind=codeFor(n);
        const chosen=active===b&&currentItem===q;
        const cell=button(j,()=>open(b.run,j),kind);
        cell.title=name+' · Run '+b.run+' · '+b.revision+' · Node '+j+' · '+captions[kind];
        cell.setAttribute('aria-label',cell.title);
        cell.setAttribute('aria-pressed',String(chosen&&node===j));
        Object.assign(cell.dataset,{run:b.run,item:q,node:j});
        td.append(cell);
      }
    }
    if(refocus)table.querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
    $('pages').hidden=items.length<=pageSize;
    $('columns').hidden=batches.length<=colSize;
    set('range','Items '+(top+1)+'–'+Math.min(top+pageSize,items.length)+' of '+items.length);
    set('which','Batches '+(left+1)+'–'+Math.min(left+colSize,batches.length)+' of '+batches.length);
    $('prev').disabled=top===0;
    $('more').disabled=top+pageSize>=items.length;
    $('earlier').disabled=left===0;
    $('later').disabled=left+colSize>=batches.length;
    $('prev').onclick=()=>{top-=pageSize;matrix();};
    $('more').onclick=()=>{top+=pageSize;matrix();};
    $('earlier').onclick=()=>{left-=colSize;matrix();};
    $('later').onclick=()=>{left+=colSize;matrix();};
  }
  init();
})();
