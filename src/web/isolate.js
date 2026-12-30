'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const d = JSON.parse($('data').textContent);
  const el = (tag,text,cls) => {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (cls) item.className = cls;
    return item;
  };
  const labels = {pass:'Passed',fail:'Failed',unknown:'Unresolved'};
  const button = (text,action) => {
    const b = el('button',text);
    b.type = 'button';
    b.addEventListener('click',action);
    return b;
  };
  const chip = s => el('span',labels[s] || labels.unknown,'chip '+s);
  const format = n => BigInt(n).toLocaleString('en-US');
  const large = n => {
    const s = String(n);
    if(s.length < 12) return el('span',format(s));
    const v = BigInt(s);
    const bits = v.toString(2);
    const label = (v & (v - 1n)) === 0n ? '2^'+(bits.length-1) :
      s[0]+'.'+s.slice(1,4)+'… × 10^'+(s.length-1);
    const exact = el('span',label,'big');
    exact.title = format(v);
    exact.setAttribute('aria-label',format(v));
    exact.tabIndex = 0;
    return exact;
  };
  if(d.schema !== 'branchline-isolate/1' || !d.profiles?.length || !d.edits?.length) {
    $('problem').hidden=false;
    $('problem').textContent='No file comparison is available.';
    return;
  }
  const files = d.edits.map(e=>e.path);
  const all = files.map((_,i)=>i);
  const paths = indices => indices.map(i=>files[i]).join(' + ');
  const masked = p => !p.disagreement && p.baseline==='pass' && p.candidate==='pass' && p.minimal_failures.length;
  const initial = Math.max(0, [d.profiles.findIndex(masked),
    d.profiles.findIndex(p=>!p.disagreement && p.minimal_failures.length),
    d.profiles.findIndex(p=>p.candidate==='fail')].find(i=>i>=0) ?? 0);
  let index = initial;
  let selected = new Set(d.profiles[index].minimal_failures[0]?.paths || all);
  const same = indices => indices.length===selected.size && indices.every(i=>selected.has(i));
  const applies = guard => guard.length===files.length && Array.from(guard).every(
    (c,i)=>c==='*' || (c==='1' && selected.has(i)) || (c==='0' && !selected.has(i)));
  const cellAt = p => p.disagreement ? null : p.cells.find(c=>applies(c.guard));
  const config = p => p.target+' · '+(p.features.join(' + ') || (d.defaults?'default features':'no features'));
  const mode = d.source_mode || (d.driver?'file-loader':'direct');
  const modes = {'file-loader':'rustc file reads','dep-info':'rustc dependency records',direct:'individual Cargo checks'};
  document.title='Branchline · '+d.package+' edits';
  $('compiler').textContent=d.rustc.split('\n')[0].split(' (')[0];
  $('title').textContent=d.package;
  $('probe').textContent=d.probe;
  $('toolchain').textContent=d.rustc.trim()+'\n'+d.cargo.split('\n')[0];
  $('filter').hidden=files.length<=9;
  d.profiles.forEach((p,i)=> {
    const option=el('option',config(p));
    option.value=i;
    $('profile').append(option);
  });
  $('profile').value=index;
  $('profile').onchange=()=>{index=Number($('profile').value);render();};
  $('find').oninput=filter;
  function filter() {
    const term=$('find').value.toLowerCase().trim();
    rows.forEach(({row},i)=>row.hidden=!files[i].toLowerCase().includes(term));
  }
  function choose(indices) {
    selected=new Set(indices);
    $('find').value='';
    filter();
    render();
  }
  $('base').onclick=()=>choose([]);
  $('all').onclick=()=>choose(all);
  $('cause').onclick=()=>choose(d.profiles[index].minimal_failures[0].paths);
  const rows=files.map((path,i)=>{
    const row=el('label',undefined,'file');
    const input=el('input');
    input.type='checkbox';
    input.setAttribute('aria-label',path);
    input.onchange=()=>{
      if(input.checked) selected.add(i); else selected.delete(i);
      render();
    };
    const description=el('small');
    row.append(input,el('strong',path),description);
    $('files').append(row);
    return {row,input,description};
  });
  const nearest=(p,status)=>{
    if(p.disagreement) return;
    let best;
    for(const c of p.cells) {
      if(c.status!==status) continue;
      const changed=[];
      for(let i=0;i<c.guard.length;i++) {
        const bit=c.guard[i];
        if(bit!=='*' && (bit==='1')!==selected.has(i)) changed.push(i);
      }
      if(!best || changed.length<best.changed.length) best={changed,cell:c};
    }
    return best;
  };
  function overview(p) {
    $('overview').textContent=p.disagreement ? 'Compiler evidence conflicted. This configuration is unresolved.' :
      masked(p) ? 'The baseline and full proposal both pass. A partial change breaks the client.' :
      p.baseline!=='pass' ? 'The baseline did not compile cleanly. No regression is attributed to these edits.' :
      p.candidate==='fail' ? 'The full proposal breaks the client. Explore the responsible files and tested rollbacks.' :
      p.unresolved!=='0' ? 'Some combinations remain unresolved. Only supported results are shown.' :
      p.failed!=='0' ? 'Some partial changes break the client. The full proposal passes.' :
      'All file combinations pass for this downstream example and build configuration.';
    const summary=el('strong');
    summary.append(large(d.selections),' possible selections');
    const note=el('span',files.length+' changed files · '+p.controls.length+' Cargo controls');
    $('summary').replaceChildren(summary,note);
    $('counts').replaceChildren();
    const counted=[['pass',p.passed,'passing'],['fail',p.failed,'failing'],['unknown',p.unresolved,'unresolved']];
    counted.forEach(([kind,n,text],i)=>{
      const item=el('span',undefined,'token');
      item.append(el('i',undefined,'dot '+kind),large(n),text);
      $('counts').append(item);
      const bar=$('bar').children[i];
      bar.style.width=Number(BigInt(n)*1000000n/BigInt(d.selections))/10000+'%';
      bar.style.minWidth=n==='0'?'0':'2px';
    });
    const warning=[p.disagreement,p.stopped,p.controls_missing? p.controls_missing+' combinations still need independent control builds':null,
      d.audit && !p.ordinary_complete ? 'Ordinary Cargo replay did not cover every selection' : null].filter(Boolean);
    $('problem').hidden=warning.length===0;
    $('problem').textContent=warning.join(' · ');
  }
  function neighbors(p,status) {
    const panel=$('neighbors');
    panel.replaceChildren();
    if(!p.disagreement) for(const s of ['pass','fail']) {
      if(s===status) continue;
      const best=nearest(p,s);
      if(!best || !best.changed.length) continue;
      const {changed}=best;
      const next=new Set(selected);
      for(const i of changed) { if(next.has(i)) next.delete(i); else next.add(i); }
      const n=changed.length;
      const b=button('Nearest known '+(s==='pass'?'pass':'failure')+' · '+n+' '+(n===1?'edit':'edits'),()=>choose(next));
      const detail=changed.map(i=>(selected.has(i)?'Revert ':'Apply ')+files[i]);
      b.append(el('span',detail.join(', ')));
      panel.append(b);
    }
    panel.hidden=!panel.children.length;
  }
  function project(p) {
    const fi=p.minimal_failures.findIndex(a=>same(a.paths));
    const item=d.projects.find(a=>a.confirmed && a.profile===index && a.failure===fi);
    $('project').hidden=true;
    if(!item || fi<0 || p.disagreement || item.directory!=='cases/p'+(index+1)+'-'+(fi+1) ||
       !/^[A-Za-z0-9][A-Za-z0-9_+.-]*$/.test(p.target)) return;
    $('project').hidden=false;
    const triple=p.actual_target || p.target;
    if(!/^[A-Za-z0-9][A-Za-z0-9_+.-]*$/.test(triple)){ $('project').hidden=true;return; }
    const target=triple==='host'?'':' --target '+triple;
    $('command').textContent=['before','break'].map(side=>
      'cargo check --locked --manifest-path '+item.directory+'/'+side+'/client/Cargo.toml'+target).join('\n');
    $('feedback').textContent='Run from the original report directory. The first command passes. The second reproduces the error.';
  }
  $('copy').onclick=async()=>{
    try {
      await navigator.clipboard.writeText($('command').textContent);
      $('feedback').textContent='Commands copied.';
    } catch {
      const range=document.createRange();
      range.selectNodeContents($('command'));
      const selection=window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      $('feedback').textContent='Commands selected. Copy using the keyboard or system menu.';
    }
  };
  function findings(p) {
    const board=$('sets');
    board.replaceChildren();
    $('proven').textContent='Whole files · Every smaller subset considered';
    for(const rollback of [false,true]) {
      const cases=rollback?p.minimal_rollbacks:p.minimal_failures;
      const panel=el('div');
      panel.append(el('h3',rollback?'Revert from the full change':'Apply to the baseline'));
      if(!cases.length) panel.append(el('p',rollback && p.candidate==='pass' ? 'The full proposal already passes.' :
        (rollback?'No minimal rollback confirmed.':'No minimal failure confirmed.')));
      for(const a of cases) {
        const point=rollback ? all.filter(i=>!a.paths.includes(i)) : a.paths;
        const b=button(rollback?'Restore the build':'Reproduce the failure',()=>choose(point));
        b.className='choice';
        b.setAttribute('aria-pressed',same(point));
        b.append(el('span',paths(a.paths)));
        panel.append(b);
      }
      board.append(panel);
    }
    $('minimality').textContent='Each listed combination was checked with Cargo. Removing any number of its edits loses that effect. Minimality applies to these files and this configuration.';
  }
  const worldRows=d.profiles.map((p,i)=>{
    const b=button('',()=>{index=i;$('profile').value=i;render();});
    b.className='line';
    b.append(el('span',config(p)),chip(p.baseline),chip('unknown'),chip(p.candidate));
    $('worlds').append(b);
    return b;
  });
  function evidence(p,c,control) {
    $('coverageNote').textContent='This run used '+(modes[mode]||'individual checks')+
      '. '+p.cells.length+' observed regions. '+p.controls.length+' distinct ordinary Cargo selections.'+
      (p.ordinary_complete?' Every selection received an ordinary check.':'');
    $('origin').textContent=c ? 'Representative build #'+c.run+(control?' · Ordinary check #'+control.run:'')+
      ' · '+c.guard.split('').filter(b=>b==='*').length+' edits may vary in this region.' : 'No usable region for this selection.';
    $('inputs').replaceChildren();
    const names={text:'Rust sources',binary:'Embedded inputs',present:'Present files',missing:'Missing paths',missing_library:'Missing compiler sources',dependencies:'Recorded dependencies'};
    if(c?.inputs) for(const [k,name] of Object.entries(names)) {
      const values=c.inputs[k];
      if(!values?.length)continue;
      const list=el('ul'), section=el('div');
      for(const v of values)list.append(el('li',v));
      section.append(el('h3',name+' · '+values.length),list);
      $('inputs').append(section);
    }
    $('limits').textContent='Only this probe, target, environment and feature selection were checked. Source sharing requires deterministic compiler inputs and a fixed package boundary. '+
      (d.defaults?'Default dependency features enabled.':'Default dependency features disabled.')+
      (d.git_base?' Baseline commit '+d.git_base+'.':'')+' Each configuration covers '+format(d.selections)+' possible selections.';
  }
  function render(){
    const p=d.profiles[index];
    const c=cellAt(p);
    const control=p.controls.find(a=>same(a.selected));
    const status=c?.status || 'unknown';
    const run=c && d.runs[control?.run ?? c.run];
    const diag=run?.diagnostics.find(x=>x.query===0);
    overview(p);
    $('count').textContent=selected.size+' of '+files.length+' applied';
    $('cause').hidden=p.disagreement || !p.minimal_failures.length;
    $('base').setAttribute('aria-pressed',selected.size===0);
    $('all').setAttribute('aria-pressed',selected.size===files.length);
    rows.forEach(({input,description},i)=>{
      input.checked=selected.has(i);
      const item=d.edits[i];
      description.textContent=!c?'Unresolved':c.guard[i]==='*'?'Can vary':
        item.before_bytes===null?'Added file':item.after_bytes===null?'Removed file':
        c.inputs?'Read':'Checked';
    });
    $('verdict').className=status;
    $('verdict').textContent=labels[status];
    const title=status==='fail' && diag?diag.code+' · '+diag.message:
      status==='pass'?'The client compiles with these edits.':
      status==='fail'?'The compiler rejected this client.':'This selection has no confirmed verdict.';
    $('reading').replaceChildren(el('h3',title));
    if(diag?.label && status==='fail') $('reading').append(el('p',diag.label));
    const origin=status==='unknown'?(p.disagreement||run?.detail||p.stopped||'The compiler did not establish an outcome.'):
      control?'Ordinary Cargo checked this exact selection.':
      'Inferred from a compiler observation. All recorded inputs match.';
    $('reading').append(el('p',origin));
    neighbors(p,status);
    project(p);
    findings(p);
    $('impact').hidden=worldRows.length===1;
    worldRows.forEach((b,i)=>{
      b.setAttribute('aria-current',i===index);
      b.children[2].replaceWith(chip(cellAt(d.profiles[i])?.status || 'unknown'));
    });
    evidence(p,c,control);
  }
  render();
})();
