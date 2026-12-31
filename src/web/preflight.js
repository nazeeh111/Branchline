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
  $('overview').textContent=count(rows.length,'caller configuration')+' · '+count(d.traces.length,'source investigation')+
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
        head.append(make('h3',r.origin?.symbol||r.client),make('span',state(r),r.regressed?'bad':r.unresolved||r.still_failing?'gap':'ok'));
        entry.append(head,make('small',(r.origin?.rule||r.client)+' · '+flags(r.features)));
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
  const method=d.method==='syntax'?'Unexpanded Rust declarations supplied the hypotheses. Macros, re-exports and generic cases can be missed.':d.automatic?'Nightly rustdoc supplied expanded API hypotheses.':'The caller set was supplied explicitly.';
  $('checks').textContent=method+' '+d.checks+' Cargo checks for comparison and witnesses, '+
    d.traces.reduce((sum,t)=>sum+t.checks,0)+' for source investigations and '+(combined?.runs?.length||0)+
    ' for the combined patch. Discovery costs are separate.';
  if(!d.automatic)$('contexts').append(make('p','Only the supplied callers were checked. Automatic discovery was off.'));
  for(const c of d.discovery.contexts){
    $('contexts').append(make('p',flags(c.features)+' · '+(c.unresolved||count(c.proposed,'proposal'))));
  }
})();
