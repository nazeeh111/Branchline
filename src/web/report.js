'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const el = (tag, value, className) => {
    const e = document.createElement(tag);
    if (value !== undefined) e.textContent = value;
    if (className) e.className = className;
    return e;
  };
  const numeric = n => n.toLocaleString('en-US');
  const set = (id, text) => { $(id).textContent = text; };
  const keys = ['regressed','retained','repaired','still_failing','unresolved'];
  const label = {retained:'Retained',regressed:'Regressed',still_failing:'Failing on both',
    repaired:'Repaired',unresolved:'Unresolved',outside:'Outside support'};
  const bit = (m, i) => Math.floor(m / 2 ** i) % 2;
  const flip = (m, i) => m + (bit(m,i) ? -1 : 1) * 2 ** i;
  const key = (node, mask) => bit(mask, node.var) ? 'on' : 'off';
  const report = JSON.parse($('data').textContent);
  const {family,study,comparisons,runs} = report;
  const {plan,decision_nodes:nodes} = family;
  const names = plan.features;
  const enabled = mask => names.filter((_,i) => bit(mask,i));
  const maskOf = list => names.reduce((mask, name, i) => mask + (list.includes(name) ? 2**i : 0),0);
  const holds = (root, mask) => {
    let i = root;
    while (i >= 2) {
      const node = nodes[i-2];
      if (!node || node.on>=i || node.off>=i) throw Error('Invalid decision table');
      i = node[key(node, mask)];
    }
    return i === 1;
  };
  // Minimize the Hamming distance to the requested verdict. Unread bits
  // stay fixed. Arithmetic on individual digits works up to all 48 flags.
  function nearest(root, mask) {
    const memo = new Map([[0,null],[1,{mask,distance:0,delta:0}]]);
    function search(i) {
      if (memo.has(i)) return memo.get(i);
      const node=nodes[i-2];
      const branch=key(node,mask);
      const keep=search(node[branch]);
      const alt=search(node[branch==='on'?'off':'on']);
      const change=alt && {mask:flip(alt.mask,node.var),distance:alt.distance+1,delta:alt.delta+2**node.var};
      const best=keep && (!change || keep.distance<change.distance || (keep.distance===change.distance && keep.delta<change.delta)) ? keep : change;
      memo.set(i,best);
      return best;
    }
    return search(root);
  }
  let row,mask,index,other;
  const outcome = value => keys.find(k=>holds(row[k].root,value)) || 'outside';
  const swatch = state => {
    const marker=el('i',undefined,'swatch');
    marker.dataset.state=state;
    return marker;
  };
  const describe = val => (enabled(val).join(', ')||'No features')+' · '+label[outcome(val)];
  const factRows = () => {
    const ci=family.clients.findIndex(c=>c.id===row.client);
    const ti=plan.targets.indexOf(row.target);
    const ri=plan.revisions.findIndex(r=>r.id===row.candidate);
    const lines=[];
    for(const w of study.worlds) {
      if (w.client!==ci || w.target!==ti || (w.revision!==0 && w.revision!==ri)) continue;
      for (const fact of w.facts) {
        if (!holds(fact.guard,mask)) continue;
        const name=fact.query==null ? (fact.kind==='empty'?'Empty carrier':'Whole consumer') :
          family.queries[fact.query].aliases.join(' / ');
        const read=runs[fact.run]?.compiler_reads?.find(r=>r.query===fact.query && r.client===ci && r.guard===fact.guard);
        const mode=fact.kind==='features'?' · Cargo features':fact.kind==='source'?' · Source predicates':
          read?(read.shared?' · Shared rustc result':' · rustc result'):'';
        const trace=fact.run==null ? 'No check' : 'Check '+fact.run+mode;
        const revision=plan.revisions[w.revision].id;
        lines.push({revision,name,trace,run:fact.run,status:fact.status,reason:fact.reason});
      }
    }
    return lines;
  };
  function commands(w) {
    const suffix=(w.features.length?' --features '+w.features.join(','):'')+
      (row.target==='host'?'':' --target '+row.target);
    const stem=w.slice?.path || w.path;
    return ['before','after'].map(s=>'cargo check --manifest-path '+stem+'/'+s+
      '/Cargo.toml --offline --locked --lib --no-default-features'+suffix).join('\n');
  }
  function showWitness(w) {
    const item=el('article',undefined,'item');
    const line=el('div',undefined,'pair');
    const title=el('h3');
    title.append(el('span',w.diagnostic.code,'code mono'),document.createTextNode(w.diagnostic.message));
    line.append(title,el('span',w.diagnostic.file+' · line '+w.diagnostic.line,'label'));
    item.append(line);
    if(w.diagnostic.label) item.append(el('p',w.diagnostic.label));
    if(w.query!=null) item.append(el('pre',family.queries[w.query].body));
    if(w.slice) item.append(el('pre',(w.slice.call.startsWith('use ')?'':'let _ = ')+w.slice.call+';'));
    for(const cause of w.causes||[]) {
      if (cause.verified) {
        const scope=cause.scope==='project'?'on the full project':cause.scope==='witness'?'on the witness':'';
        item.append(el('p','Verified '+(scope?scope+' ':'')+'by changing '+cause.file+' lines '+cause.first+'–'+cause.last+' ('+cause.edit+')'));
        if(cause.impl_set) {
          for(const site of cause.impl_set.sites) {
            item.append(el('p','Lines '+site.first+'–'+site.last+' · '+site.key+
              (site.retained!=null?' · Restoring just this impl reproduced the client error.':' · Included in the joint edit.')));
          }
        }
        if(cause.rename) item.append(el('p','Internal calls updated in '+cause.rename.calls.map(site=>site.file+' line '+site.line).join(', ')+'.'));
      }
    }
    if(w.repair) {
      item.append(el('p','Candidate downstream edit for this witness. Both releases compiled. Review behavior before applying.'));
      item.append(el('pre',w.repair.original+' → '+w.repair.replacement));
      item.append(el('p',w.repair.patch,'label'));
    }
    if(w.feature_repair) {
      const r=w.feature_repair.request;
      item.append(el('h4','Verified feature request'));
      const flags=r.features||[r.feature];
      item.append(el('pre',flags.map(f=>r.package+'/'+f).join(', ')+' · '+r.version));
      item.append(el('p','The explicit request passed on both releases for this witness. Removing it reproduced the error.'));
      if(flags.length>1) item.append(el('p','Removing any one requested feature also caused compilation to fail.'));
      const restored=w.feature_repair.reactivated||[];
      if(restored.length) item.append(el('p','Returned to the build from the earlier lockfile: '+restored.join(', ')));
      item.append(el('p',w.path+'/README.md','label'));
    }
    const caption='Replay from the report directory with '+(w.features.length?'features '+w.features.join(', '):'no local features');
    item.append(el('p',caption));
    const block=el('div',undefined,'cmd');
    const code=el('pre',commands(w));
    const copy=el('button','Copy commands');
    copy.type='button';
    copy.addEventListener('click',async()=>{
      try {
        await navigator.clipboard.writeText(code.textContent);
        copy.textContent='Copied';
      } catch {
        const range=document.createRange();
        range.selectNodeContents(code);
        const selection=window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        copy.textContent='Text selected';
      }
    });
    block.append(code,copy);
    item.append(block);
    return item;
  }

  function updateDetails(state) {
    const facts=factRows();
    const matches=row.witnesses.filter(w=>holds(w.condition.root,mask));
    const trace=$('trace');
    trace.replaceChildren();
    for(const fact of facts){
      const line=el('div',undefined,'trace');
      line.append(el('strong',fact.revision),el('span',fact.name),el('span',fact.trace+' · '+fact.status));
      trace.append(line);
    }
    if(!trace.childElementCount) trace.append(el('p','No compiler checks for this assignment'));
    const details=$('details');
    details.replaceChildren();
    set('scopeNote',row.target+' · '+row.client);
    if(matches.length) {
      set('detailTitle', matches.length===1?'Regression witness':'Regression witnesses');
      set('detailSub','The original client compiled on '+plan.revisions[0].id+' and failed on '+row.candidate);
      for(const w of matches)details.append(showWitness(w));
      return;
    }
    const changes=(row.observation?.differences||[]).filter(d=>holds(d.condition.root,mask));
    if(state==='retained' && changes.length) {
      set('detailTitle','Method result changed');
      set('detailSub','Both original builds passed. Generated examples add a stricter type requirement.');
      const describe={ref:'reference','mut-ref':'mutable reference',adt:'struct, enum or union'};
      for(const change of changes) {
        const item=el('article',undefined,'item');
        item.append(el('h3',change.site.name+'() · '+(describe[change.site.shape]||change.site.shape)+' → '+(describe[change.now]||change.now)));
        if(change.example) {
          item.append(el('pre',change.example.body));
          item.append(el('p','Generated example failed with E0308. Replay in '+change.example.path+'.'));
        } else item.append(el('p',change.note));
        details.append(item);
      }
      return;
    }
    const descriptions={
      outside:'This combination is excluded by the support policy',
      retained:'Both revisions passed the selected obligations',
      repaired:'Only the candidate passed these obligations',
      still_failing:'The baseline already failed for this assignment',
      unresolved:'There is insufficient evidence for this assignment'
    };
    set('detailTitle','Compiler evidence');
    set('detailSub',descriptions[state]);
    const causes=[...new Set(facts.filter(f=>f.reason).map(f=>f.reason))];
    if(state==='unresolved' && holds(row.unconfirmed.root,mask)) causes.push('The paired replay was unavailable or did not reproduce the original diagnostic.');
    const issueIds=new Set();
    if(state==='still_failing'||state==='repaired') {
      for(const f of facts.filter(f=>f.status==='fail')){
        const run=runs[f.run];
        for(const diagnostic of run?.diagnostics||[]) issueIds.add(diagnostic.code+' · '+diagnostic.message);
      }
    }
    let notes=causes.concat([...issueIds]);
    if(notes.length===0)notes=[state==='outside'?'Choose a supported assignment on the map.':
      'Scope is cargo check --lib. Linking and runtime behavior are outside this result.'];
    const item=el('div',undefined,'item');
    for(const note of notes)item.append(el('p',note));
    details.append(item);
  }
  function drawGrid(focusCell=false) {
    const varied=Math.min(8,names.length);
    const n=2**varied;
    const cols=2**Math.ceil(varied/2);
    const top=mask-mask%n;
    const grid=$('grid');
    grid.style.setProperty('--cols',cols);
    grid.classList.toggle('few',varied<5);
    grid.replaceChildren();
    let active;
    const seen=new Set();
    const labelFor=val=>set('hint',describe(val));
    const positions=Array.from({length:n},(_,i)=>{
      let x=0;
      for(let b=0;b<varied;b++) x=x*2+bit(i,b);
      return top+x;
    });
    positions.forEach((val,id)=>{
      const cell=el('button');
      const state=outcome(val);
      seen.add(state);
      cell.type='button';
      cell.dataset.state=state;
      cell.title=describe(val);
      cell.setAttribute('aria-label',cell.title);
      cell.setAttribute('aria-pressed',String(val===mask));
      cell.tabIndex=val===mask?0:-1;
      if(val===mask) active=cell;
      cell.addEventListener('pointerenter',()=>labelFor(val));
      cell.addEventListener('click',()=>select(val,true));
      cell.addEventListener('keydown',e=>{
        const diff={ArrowUp:-cols,ArrowRight:1,ArrowDown:cols,ArrowLeft:-1}[e.key];
        if(diff===undefined)return;
        e.preventDefault();
        if(positions[id+diff]!=null)select(positions[id+diff],true);
      });
      grid.append(cell);
    });
    grid.onpointerleave=()=>labelFor(mask);
    const caption=names.length>varied ? numeric(n)+' combinations · first '+varied+' flags vary, others fixed':
      numeric(n)+(n===1?' assignment':' assignments')+' · '+numeric(row.support.count)+' supported';
    set('slice',caption);
    $('legend').replaceChildren();
    for(const state of [...keys,'outside'].filter(s=>seen.has(s))){
      const a=el('span');a.append(swatch(state),document.createTextNode(label[state]));$('legend').append(a);
    }
    labelFor(mask);
    if(focusCell)active.focus({preventScroll:true});
  }
  function compareSelectedBuild() {
    const root=$('alternatives');
    root.replaceChildren();
    const peers=comparisons.map((r,i)=>({r,i})).filter(({r})=>r.client===row.client && r.target===row.target);
    $('across').hidden=peers.length<2;
    if(peers.length<2)return;
    const results=peers.map(({r})=>keys.find(k=>holds(r[k].root,mask))||'outside');
    const breaks=results.filter(k=>k==='regressed').length;
    const unknown=results.filter(k=>k==='unresolved').length;
    set('acrossSummary',results.every(k=>k==='outside')?'This build is outside the support policy':
      numeric(breaks)+' of '+numeric(peers.length)+' revisions break this build'+(unknown?' · '+numeric(unknown)+' unresolved':''));
    for(const [j,{r,i}] of peers.entries()){
      const button=el('button');
      button.type='button';
      button.setAttribute('aria-pressed',String(i===index));
      button.append(swatch(results[j]),el('strong',r.candidate),el('span',label[results[j]],'label'));
      button.addEventListener('click',()=>{
        choose(i,mask);
        root.children[j].focus({preventScroll:true});
      });
      root.append(button);
    }
  }
  function select(value,focusCell=false) {
    mask=value;
    const state=outcome(mask);
    const now=enabled(mask);
    set('current',now.length+' of '+names.length+' local features enabled');
    set('status',label[state]);
    $('status').dataset.state=state;
    for(const [i,box] of [...$('features').querySelectorAll('input')].entries())box.checked=!!bit(value,i);
    drawGrid(focusCell);
    const destination=state==='retained' ? 'regressed' : 'retained';
    other=nearest(row[destination].root,mask);
    $('repair').hidden=!other;
    $('repair').textContent=destination==='retained'?'Nearest pass':'Nearest break';
    const flips=names.flatMap((f,i)=>other && bit(other.mask,i)!==bit(value,i) ? [(bit(value,i)?'−':'+')+f]:[]);
    set('near',other ? flips.join('  ') : destination==='retained'?'No retained assignment':'No regression in this comparison');
    compareSelectedBuild();
    updateDetails(state);
  }
  function choose(n,preservedMask) {
    index=n;
    row=comparisons[n];
    $('picker').value=String(n);
    for(const [i,item] of [...$('choices').children].entries())item.setAttribute('aria-current',String(i===n));
    set('name',plan.revisions[0].id+' → '+row.candidate);
    const scope=row.regressed.count===0 ?
      (row.unresolved.count?'Some configurations are unresolved':'No new break in the supported configurations') :
      row.regressed.count===row.support.count ? 'Every supported configuration regressed' :
      'Breaks when '+(row.within_support || row.regressed.when);
    set('sub',row.client+' · '+scope);
    $('reset').hidden=!row.regressed.count;
    $('counts').replaceChildren();
    for(const k of keys) {
      const unit=el('div',undefined,'count'+(k==='regressed'&&row[k].count?' bad':''));
      unit.append(el('div',label[k],'line'),el('strong',numeric(row[k].count)));
      $('counts').append(unit);
    }
    const initial=row.regressed.minimum || row.unresolved.minimum || row.observation?.changed.minimum || row.support.minimum;
    select(preservedMask ?? maskOf(initial));
  }
  function load() {
    set('crate',plan.package);
    set('base',plan.revisions[0].id);
    set('compiler',report.toolchain.rustc.split('\n')[0]+' · '+report.toolchain.cargo.split('\n')[0]);
    document.title='Branchline · '+plan.package;
    for(const [name,n] of [['Cargo checks',report.counts.cargo_checks],['Refinements',report.counts.rustc_refinements||0],
      ['Audit checks',study.audit.length],['Disagreements',study.disagreements],['Skipped audits',study.skipped_audits]]){
      $('run').append(el('dt',name),el('dd',numeric(n)));
    }
    for (const [i,r] of comparisons.entries()){
      const btn=el('button');
      btn.type='button';
      btn.append(el('strong',r.candidate),el('small',r.client+' · '+r.target));
      btn.addEventListener('click',()=>choose(i));
      $('choices').append(btn);
      const option=el('option',r.candidate+' · '+r.client+' · '+r.target);
      option.value=String(i);
      $('picker').append(option);
    }
    $('picker').addEventListener('change',e=>choose(Number(e.target.value)));
    for(const [i,name] of names.entries()){
      const box=el('input');
      box.type='checkbox';
      box.addEventListener('change',()=>select(flip(mask,i)));
      const lab=el('label');
      lab.append(box,document.createTextNode(name));
      $('features').append(lab);
    }
    if(!names.length)$('features').append(el('p','This policy has no local feature flags.'));
    $('download').addEventListener('click',()=>{
      const link=el('a');
      const url=URL.createObjectURL(new Blob([$('data').textContent],{type:'application/json'}));
      link.href=url;
      link.download='branchline-report.json';
      link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    });
    $('repair').addEventListener('click',()=>{if(other)select(other.mask);});
    $('reset').addEventListener('click',()=>choose(index));
    choose(Math.max(0,comparisons.findIndex(r=>r.regressed.count)));
  }
  try{load();}
  catch(error){
    $('invalid').hidden=false;
    set('invalid','Unable to display this report. Open summary.md for the recorded result.');
    console.error(error);
  }
})();
