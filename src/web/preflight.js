'use strict';
(()=>{
  const $=id=>document.getElementById(id);
  const d=JSON.parse($('data').textContent);
  if(d.schema!=='branchline-preflight/1')return;
  const make=(tag,text,cls)=>{
    const node=document.createElement(tag);
    if(text!==undefined)node.textContent=text;
    if(cls)node.className=cls;
    return node;
  };
  const count=(n,one,many=one+'s')=>n+' '+(n===1?one:many);
  const flags=a=>a?.length?a.join(' + '):'No explicit features';
  const rows=d.comparisons, combined=d.combined;
  $('version').textContent=d.version;
  $('scope').textContent=d.package+' · '+d.seed.targets[0]+(d.revision?' · from '+d.revision.slice(0,10):' · two snapshots');
  document.title='Branchline · '+d.package+' preflight';
  $('title').textContent=d.exit===4?'Conflicting compiler evidence':d.exit===3?'Comparison incomplete':
    d.regressions?count(d.regressions,'caller configuration')+' regressed':'No regression in the checked callers';
  $('overview').textContent=count(rows.length,'caller configuration')+' · '+
    (d.method==='projects'?count(d.discovery.projects.length,'downstream library','downstream libraries'):count(d.traces.length,'source investigation'))+
    ' · '+d.unresolved+' unresolved comparisons';
  if(d.reason||d.discovery.partial){
    $('alert').hidden=false;
    $('alert').textContent=[d.reason,d.discovery.partial?'Discovery did not cover every request. See the discovery record for details.':''].filter(Boolean).join(' ');
  }
  if(combined){
    const verified=combined.file==='combined.patch' && combined.diff && !combined.reason;
    $('proposal').hidden=false;
    $('result').textContent=verified?'Combined rollback verified':'No verified combined rollback';
    if(verified){
      $('proposal').classList.add('verified');
      $('download').hidden=false;
      $('reason').textContent=count(combined.edits.length,'edit')+' restored the failing builds. All '+
        combined.goals.length+' protected caller configurations passed. Reversal restored their previous outcomes. '+
        (combined.excluded?combined.excluded+' callers failed on both releases and were excluded. ':'')+
        'Review the diff for APIs you still need.';
      $('diff').hidden=false;
      $('diff').querySelector('pre').textContent=combined.diff;
    } else $('reason').textContent=combined.reason||'The candidate is still unverified.';
  }
  const migrations=d.migrations||[];
  for(const migration of migrations){
    $('migrations').hidden=false;
    const entry=make('article');
    const client=d.discovery.projects[migration.index];
    const verified=/^migration-[0-9]{3}\.patch$/.test(migration.file)&&migration.diff&&!migration.reason;
    const head=make('div',undefined,'row');
    head.append(make('h3',client.package));
    entry.append(head);
    if(verified){
      const a=make('a','Download client patch');
      a.href=migration.file;a.download=migration.file;
      head.append(a);
      const sites=migration.changes.filter(e=>e.kind!=='adapter').length;
      entry.append(make('p',count(sites,'call site')+' changed. All '+migration.goals.length+
        ' release builds passed. Reversal restored their previous outcomes.','ok'));
      if(migration.adapters.length){
        entry.append(make('p',count(migration.adapters.length,'local adapter')+' copied from the baseline. Check attribution and license terms.','gap'));
        for(const item of migration.adapters)entry.append(make('code',item.donor+' · '+item.name+' → '+item.file));
      }
      const box=make('details');
      box.append(make('summary','Review the downstream diff'),make('pre',migration.diff));
      entry.append(box);
    }else entry.append(make('p',migration.reason||'No migration verified.','gap'));
    $('clientPatches').append(entry);
  }
  const search=d.search;
  const projectName=r=>r.project?r.project.package+' · '+flags(r.features):r.client;
  const label=e=>(e.declaration?e.declaration+' · ':'')+e.path+(e.hunk?.after.line?' · L'+e.hunk.after.line:'');
  const editNames=ids=>ids.length?ids.map(i=>label(search.basis[i])).join('\n'):'Original candidate';
  const diagnostic=e=>e.code+' · '+(e.source_path||e.file)+':'+e.line+':'+e.column+' · '+e.message+
    (e.label&&e.label!==e.message?' ('+e.label+')':'');
  if(search){
    $('ledger').hidden=false;
    const unknown=search.attempts.filter(t=>t.status==='unknown').length;
    $('effort').textContent=count(search.basis.length,'source edit')+' · '+count(search.attempts.length,'rollback tried','rollbacks tried')+
      ' · '+count(unknown,'inconclusive choice')+' · '+search.runs.length+' of '+d.trace_budget+' search checks used';
    const conflict=search.conflict;
    if(conflict){
      $('tradeoff').hidden=false;
      $('tradeoffTitle').textContent=conflict.minimal?'Minimal group of incompatible builds':'Incompatible builds';
      $('tradeoffScope').textContent='Every combination of the listed edits fails on at least one build below. A different source change could still satisfy them.';
      for(const id of conflict.clients){
        const a=make('article');
        a.append(make('h3',projectName(rows[id])));
        const witness=conflict.relaxations.find(r=>r.without===id);
        if(witness){
          a.append(make('p',witness.edits.length?'With this build left out, the rest of the group passes after reverting':'With this build left out, the rest of the group passes on the unchanged candidate.'));
          if(witness.edits.length)a.append(make('code',editNames(witness.edits)));
        }else a.append(make('p','The effect of leaving out this build remains unresolved.'));
        $('alternatives').append(a);
      }
    }
    if(combined?.file==='combined.patch'){
      $('minimality').textContent=combined.minimal?'Every strict subset failed on a protected build. Other solutions can exist.':
        'This patch passed. Some smaller choices remain unresolved.';
      $('selected').textContent=editNames(combined.edits);
      $('selected').hidden=false;
    }
    const names={pass:'Passed',unknown:'Inconclusive',fail:'Blocked'};
    const styles={pass:'ok',unknown:'gap',fail:'bad'};
    // Keep even a very large search cheap until the reader opens it.
    let shown=0;
    const page=()=>{
      for(const item of search.attempts.slice(shown,shown+30)){
        const a=make('article');
        const line=make('div',undefined,'row');
        const trial=search.runs[item.blocker]||item.trials.map(i=>search.runs[i]).find(r=>r.status==='unknown');
        const name=trial?projectName(rows[trial.client]):item.status==='pass'?'All protected builds':'Budget reached';
        line.append(make('h3',name),make('span',names[item.status],styles[item.status]));
        a.append(line,make('code',editNames(item.edits)));
        if(trial)for(const e of trial.diagnostics)a.append(make('p',diagnostic(e)));
        if(trial?.detail)a.append(make('p',trial.detail));
        $('attempts').append(a);
        shown++;
      }
      $('more').hidden=shown>=search.attempts.length;
    };
    $('more').onclick=page;
    $('explore').ontoggle=()=>{if(!shown&&$('explore').open)page();};
  }
  const state=r=>r.regressed?'Regression':r.unresolved?'Unresolved':r.still_failing?'Fails in both':r.repaired?'Now passes':'Still passes';
  const group=r=>r.regressed?'Regressions':r.unresolved?'Unresolved':'Other';
  if(rows.length){
    $('clients').hidden=false;
    const order=['Regressions','Unresolved','Other'];
    const controls=[];
    function show(filter){
      $('results').replaceChildren();
      for(const [name,b] of controls)b.setAttribute('aria-pressed',filter===name);
      for(const r of [...rows].sort((a,b)=>order.indexOf(group(a))-order.indexOf(group(b)))){
        if(filter!=='All'&&filter!==group(r))continue;
        const entry=make('article');
        const head=make('div',undefined,'row');
        head.append(make('h3',r.project?.package||r.origin?.symbol||r.client),make('span',state(r),r.regressed?'bad':r.unresolved||r.still_failing?'gap':'ok'));
        entry.append(head,make('small',(r.project?'':(r.origin?.rule||r.client)+' · ')+flags(r.features)));

        if(r.project){
          entry.append(make('small',r.project.default_features?' · defaults enabled':' · defaults disabled'));
          const observation=r.observation;
          if(observation){
            if(observation.dependency)entry.append(make('code',observation.dependency));
            for(const e of observation.errors)entry.append(make('p',diagnostic(e)));
            if(observation.reason)entry.append(make('p',observation.reason));
            if(observation.reduced){
              const box=make('details');
              box.append(make('summary','Reduced Rust caller'),make('pre',observation.reduced));
              entry.append(box);
            }
            if(/^witnesses\/[0-9]{4}$/.test(observation.witness)){
              const a=make('a','Replay with Cargo');
              a.href='check/'+observation.witness+'/README.md';
              entry.append(a);
            }
          }
        }
        if(r.caller)entry.append(make('pre',r.caller));
        for(const t of d.traces.filter(t=>t.client===r.client)){
          entry.append(make('p',t.diagnostic.code+' · '+t.diagnostic.message));
          for(const edit of t.changes||[]){
            const line=edit.hunk?.after.line;
            entry.append(make('code',(edit.declaration?edit.declaration+' · ':'')+edit.path+(line?' · L'+line:'')));
          }
          if(t.reason)entry.append(make('p',t.reason));
          if(/^traces\/[0-9]{4}$/.test(t.report)){
            const a=make('a','Inspect source investigation');
            a.href=t.report+'/index.html';
            entry.append(a);
          }
          if(/^witnesses\/[0-9]{4}$/.test(t.witness)){
            const a=make('a','Replay with Cargo');
            a.href='check/'+t.witness+'/README.md';
            entry.append(a);
          }
        }
        $('results').append(entry);
      }
    }
    for(const name of ['All',...order]){
      const n=name==='All'?rows.length:rows.filter(r=>group(r)===name).length;
      if(!n)continue;
      const b=make('button',name+' · '+n); b.type='button';
      b.onclick=()=>show(name);controls.push([name,b]);$('filters').append(b);
    }
    show('All');
  }
  const method=d.method==='projects'?'Checked whole downstream Cargo libraries. Feature requests apply to the client.':d.method==='syntax'?'Unexpanded Rust declarations supplied the hypotheses. Macros, re-exports and generic cases can be missed.':d.automatic?'Nightly rustdoc supplied expanded API hypotheses.':'The caller set was supplied explicitly.';
  $('checks').textContent=method+' '+d.checks+' Cargo checks for comparison and witnesses, '+
    ((search?.runs?.length||0)+d.traces.reduce((sum,t)=>sum+t.checks,0))+' for source investigations and '+(combined?.runs?.length||0)+
    ' for the combined patch. '+(migrations.length?migrations.reduce((sum,m)=>sum+m.runs.length,0)+
      ' additional client migration checks. ':'')+'Discovery costs are separate.';
  if(d.method==='projects'){
    $('discoveryTitle').textContent='Downstream packages';
    for(const c of d.discovery.projects)$('contexts').append(make('p',c.package+' · '+count(c.requests,'requested build')));
  }else if(!d.automatic)$('contexts').append(make('p','Only the supplied callers were checked. Automatic discovery was off.'));
  for(const c of d.discovery.contexts){
    $('contexts').append(make('p',flags(c.features)+' · '+(c.unresolved||count(c.proposed,'proposal'))));
  }
})();
