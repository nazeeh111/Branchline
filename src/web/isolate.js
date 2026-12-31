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
  const files = d.edits.map(e=>{
    if(!e.hunk) return e.path;
    const {line,count}=e.hunk.after;
    const label=e.declaration?e.declaration+' · ':'';
    return label+e.path+(count?' · L'+line+'–'+(line+count-1):' · deletion before L'+line);
  });
  const hasHunks=d.edits.some(e=>e.hunk);
  const all = files.map((_,i)=>i);
  const paths = indices => indices.map(i=>files[i]).join(' + ');
  const masked = p => !p.disagreement && p.baseline==='pass' && p.candidate==='pass' && p.failed!=='0';
  const initial = Math.max(0, [d.profiles.findIndex(masked),
    d.profiles.findIndex(p=>!p.disagreement && p.minimal_failures.length),
    d.profiles.findIndex(p=>!p.disagreement && p.baseline==='pass' && p.failed!=='0'),
    d.profiles.findIndex(p=>p.candidate==='fail')].find(i=>i>=0) ?? 0);
  let index = initial;
  const first=d.profiles[index];
  const pair = p => p.switches?.[d.projects.find(a=>a.profile===index && a.confirmed && a.switch!=null)?.switch]
    || p.switches?.find(e=>e.breaks) || p.switches?.[0];
  let selected = new Set(first.minimal_failures[0]?.paths || pair(first)?.failing ||
    first.cells.find(c=>c.status==='fail')?.selected || all);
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
      p.candidate==='fail' ? (d.source_only?'The proposed source breaks this client with the baseline manifest.':'The full proposal breaks the client. Explore the responsible edits and tested rollbacks.') :
      p.unresolved!=='0' ? 'Some combinations remain unresolved. Only supported results are shown.' :
      p.failed!=='0' ? 'Some partial changes break the client. The full proposal passes.' :
      'All file combinations pass for this downstream example and build configuration.';
    const summary=el('strong');
    summary.append(large(d.selections),' possible selections');
    const note=el('span',files.length+' edits · '+p.controls.length+' Cargo controls');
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
    const misses=p.cells.filter(c=>c.status==='unknown').length;
    const incomplete=!p.disagreement && p.unresolved!=='0';
    const warning=[p.disagreement,p.stopped,
      incomplete && misses ? misses+' checked '+(misses===1?'selection was':'selections were')+' inconclusive' : null,
      incomplete && p.pending.length ? 'Untested combinations without evidence remain unresolved' : null,
      d.caller_barrier?'Individual checks required by caller ('+d.caller_barrier+')':null,
      d.allow_build_script?'Build scripts allowed. Only replay code you trust':null,
      d.source_only?'Baseline manifest and non-library files held fixed. '+d.frozen.length+' differing inputs excluded from the edit set':null,
      d.witness && p.candidate!=='fail'?'The full source change did not reproduce '+d.witness.diagnostic.code:null,
      p.controls_missing? p.controls_missing+' combinations still need independent control builds':null,
      d.audit && !p.ordinary_complete ? 'Ordinary Cargo replay did not cover every selection' : null].filter(Boolean);
    $('problem').hidden=warning.length===0;
    $('problem').textContent=warning.join(' · ');
  }
  function decision(p) {
    const panel=$('decision'), edge=pair(p);
    panel.hidden=!!p.disagreement || !edge || d.units!=='items' || p.baseline!=='pass';
    panel.replaceChildren();
    if(panel.hidden)return;
    const head=el('div');
    head.append(el('strong',edge.breaks?'This edit breaks the client':'This edit restores the build'));
    head.append(el('code',files[edge.edit]));
    const proof=edge.pass_check!=null && edge.fail_check!=null?
      'Cargo checked both selections.':'At least one result uses matching compiler inputs.';
    head.append(el('p',proof+' All other edits stay the same in this pair.'));
    const actions=el('div',undefined,'actions');
    for(const [title,choice] of [['Show pass',edge.passing],['Show failure',edge.failing]]) {
      const b=button(title,()=>choose(choice));
      b.setAttribute('aria-pressed',same(choice));
      actions.append(b);
    }
    if(d.patches?.some(a=>a.file && a.diff && !a.reason)) {
      const link=el('a','Inspect rollback');
      link.href='#release';
      actions.append(link);
    }
    panel.append(head,actions);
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
    const item=d.projects.find(a=>a.confirmed && a.profile===index &&
      (a.failure===fi || (a.failure===null && p.switches?.[a.switch] && same(p.switches[a.switch].failing))));
    $('project').hidden=true;
    if(!item || p.disagreement || item.directory!=='cases/p'+(index+1)+'-'+(item.failure===null?1:fi+1) ||
       !/^[A-Za-z0-9][A-Za-z0-9_+.-]*$/.test(p.target)) return;
    $('project').hidden=false;
    const triple=p.actual_target || p.target;
    if(!/^[A-Za-z0-9][A-Za-z0-9_+.-]*$/.test(triple)){ $('project').hidden=true;return; }
    const flags=p.local || [];
    if(!flags.every(f=>/^[A-Za-z0-9][A-Za-z0-9_+.-]*$/.test(f)))return;
    const target=(triple==='host'?'':' --target '+triple)+(flags.length?' --features '+flags.join(','):'');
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
  function switches(p) {
    const section=$('transitions'), board=$('toggles');
    section.hidden=!p.switches?.length || !!p.disagreement;
    board.replaceChildren();
    if(section.hidden)return;
    $('edges').textContent=config(p);
    const condition=guard=>{
      const on=[],off=[];
      Array.from(guard).forEach((c,i)=>{if(c==='1')on.push(i);if(c==='0')off.push(i);});
      if(guard.length>9 && on.length===guard.length-1)return 'All other edits are applied.';
      if(guard.length>9 && off.length===guard.length-1)return 'All other edits are at baseline.';
      const parts=[];
      if(on.length)parts.push('Applied · '+paths(on));
      if(off.length)parts.push('Kept at baseline · '+paths(off));
      return parts.join(' / ') || 'Any selection of other edits';
    };
    let limit=6;
    const paint=()=>{
      board.replaceChildren();
      p.switches.slice(0,limit).forEach(edge=>{
        const block=el('article');
        const head=el('div',undefined,'heading');
        head.append(el('strong',files[edge.edit],'code'),
          el('b',edge.breaks?'Introduces failure':'Restores build','chip '+(edge.breaks?'fail':'pass')));
        const line=el('p');
        line.append('Changes the result in ',large(edge.contexts),edge.contexts==='1'?' selection of the other edits.':' selections of the other edits.');
        line.append(edge.pass_check==null || edge.fail_check==null ?
          ' At least one result in the example pair is inferred.' : ' Cargo checked both sides of the example pair.');
        block.append(head,line);
        if(edge.when.length===1 && (condition(edge.when[0]).length<340))block.append(el('p',condition(edge.when[0])));
        else {
          const details=el('details'),list=el('ol');
          edge.when.forEach(g=>list.append(el('li',condition(g))));
          details.append(el('summary','Show '+edge.when.length+' conditions'),list);
          block.append(details);
        }
        const actions=el('div',undefined,'actions');
        for(const [label,point] of [['Passing example',edge.passing],['Failing example',edge.failing]]) {
          const b=button(label,()=>choose(point));
          b.setAttribute('aria-pressed',same(point));
          actions.append(b);
        }
        block.append(actions);
        board.append(block);
      });
      if(limit<p.switches.length) {
        const b=button('Show more transitions',()=>{limit+=12;paint();});
        b.className='truncate';
        board.append(b);
      }
    };
    paint();
  }
  function release() {
    if(!d.joint)return;
    const section=$('release'),board=$('rollbacks');
    const joint=d.joint;
    const confirmed=(d.patches||[]).filter(p=>p.file && p.diff && !p.reason);
    section.hidden=d.profiles.length===1 && !d.patch_requested && !confirmed.length;
    if(section.hidden)return;
    section.className=confirmed.length?'panel release verified':'panel release';
    $('across').textContent=confirmed.length?'Verified rollback'+(confirmed.length===1?'':'s'):'All configurations';
    $('scope').textContent=d.profiles.length+(d.profiles.length===1?' configuration':' configurations');
    if(joint.stopped) {
      $('combined').textContent='Combined comparison unavailable · '+joint.stopped;
      return;
    }
    $('combined').replaceChildren(large(joint.passed),' selections pass everywhere. ',large(joint.failed),
       ' fail in at least one configuration. ',large(joint.unresolved),' remain unresolved.');
    if(confirmed.length) {
      $('combined').append(' Each exported patch passed on a private copy with the candidate manifest. Reversing it restored the original results. A rollback can remove a new API.');
    } else if(d.patch_requested) {
      $('combined').append(' No rollback patch was verified.');
    }
    let limit=8;
    const paint=()=>{
      board.replaceChildren();
      joint.minimal_rollbacks.slice(0,limit).forEach((edits,i)=>{
        const block=el('div',undefined,'patch');
        const fixed=all.filter(j=>!edits.includes(j));
        block.append(el('h3','Revert '+paths(edits),'code'));
        const controlled=d.profiles.every(p=>p.controls.some(a=>
          a.selected.length===fixed.length && a.selected.every((v,k)=>v===fixed[k])));
        block.append(el('p',controlled?'Cargo checked this selection in each configuration.':
          'Inferred selection. At least one configuration relies on matching compiler inputs.'));
        const actions=el('div',undefined,'actions');
        const b=button('Select rollback',()=>choose(fixed));
        b.setAttribute('aria-pressed',same(fixed));
        actions.append(b);
        const patch=d.patches?.[i];
        block.append(actions);
        if(patch?.file==='rollback-'+(i+1)+'.patch' && patch.diff && !patch.reason) {
          const a=el('a','Download '+patch.file);
          a.href='data:text/plain;charset=utf-8,'+encodeURIComponent(patch.diff);
          a.download=patch.file;
          actions.append(a);
          const review=el('details');
          review.append(el('summary','Review diff and checks'),el('pre',patch.diff));
          d.profiles.forEach((p,k)=>{
            const status=[0,1,2].map(j=>{
              const id=patch.trials[j*d.profiles.length+k];
              return labels[d.runs[id].status]+' #'+id;
            });
            review.append(el('p',config(p)+' · '+status.join(' → ')));
          });
          block.append(review);
        } else if(patch?.reason)block.append(el('p',patch.reason));
        else block.append(el('p','Minimal for the analyzed selections. No verified diff for the full candidate.'));
        board.append(block);
      });
      if(joint.minimal_rollbacks.length>limit){
        const more=button('Show more rollbacks',()=>{limit+=12;paint();});
        more.className='truncate';
        board.append(more);
      }
    };
    paint();
  }
  function findings(p) {
    const board=$('sets');
    board.replaceChildren();
    $('proven').textContent=(hasHunks?'Source edits':'Whole files')+' · Every smaller subset considered';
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
    $('minimality').textContent='Each listed combination was checked with Cargo. Ruling out smaller subsets can use matching compiler inputs. Unresolved smaller subsets prevent a minimality claim.';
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
    if(d.frozen?.length){const s=el('div'),list=el('ul');d.frozen.forEach(v=>list.append(el('li',v)));s.append(el('h3','Fixed package inputs · '+d.frozen.length),list);$('inputs').append(s);}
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
    const diag=run?.diagnostics.find(x=>x.query===0 && (!d.witness || x.code===d.witness.diagnostic.code));
    overview(p);
    decision(p);
    if(hasHunks) $('hint').textContent='Choose a source edit or a whole file. Line numbers refer to the proposed source. Unchecked edits use baseline bytes.';
    if(d.units==='items') $('hint').textContent='Select proposed declarations or surrounding source. Unchecked edits use the baseline. Each number refers to a proposed line.';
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
    switches(p);
    release();
    $('impact').hidden=worldRows.length===1;
    worldRows.forEach((b,i)=>{
      b.setAttribute('aria-current',i===index);
      b.children[2].replaceWith(chip(cellAt(d.profiles[i])?.status || 'unknown'));
    });
    evidence(p,c,control);
  }
  render();
})();
