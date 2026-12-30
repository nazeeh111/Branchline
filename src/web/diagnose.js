'use strict';
(()=>{
 const $=id=>document.getElementById(id);
 const doc=JSON.parse($('data').textContent);
 function node(tag,text,cls){
   const el=document.createElement(tag);
   if (text!=null) el.textContent=text;
   if (cls) el.className=cls;
   return el;
 }
 function button(label,action){
   const b=node('button',label);
   b.type='button';
   b.addEventListener('click',action);
   return b;
 }
 const {client,coverage:cov,groups,trials}=doc;
 const workspace=!!doc.workspace;
 const replayEnv=__REPLAY_ENV__;
 const name=workspace?client.name+' · workspace':client.name+' '+client.version;
 // Reconstruct a safe local command instead of evaluating saved command text.
 function workspaceCommand(row){
   if(!/^(cases|patched)\/[0-9a-f]{4,16}$/.test(row?.project??''))return '';
   if(edited!==row.project.startsWith('patched/')||(edited&&!accepted))return '';
   const args=doc.workspace.args;
   if(!Array.isArray(args)||!Array.isArray(doc.features))return '';
   const check=['check','--workspace','--locked','--message-format=json','--keep-going'];
   if(args.includes('--all-targets'))check.push('--all-targets');
   if(args.includes('--all-features'))check.push('--all-features');
   if(!doc.defaults)check.push('--no-default-features');
   if(doc.features.length){
     if(!doc.features.every(x=>/^[a-zA-Z0-9][a-zA-Z0-9._+-]*$/.test(x)))return '';
     check.push('--features',doc.features.join(','));
   }
   if(doc.target)check.push('--target',doc.target);
   if(JSON.stringify(check)!==JSON.stringify(args))return '';
   const dir=doc.workspace.output;
   if(typeof dir!=='string'||!dir.startsWith('/')||/[\x00-\x1f\x7f]/.test(dir))return '';
   const config='resolver.lockfile-path='+JSON.stringify(dir+'/'+row.project+'/Cargo.lock');
   const target=(dir+'/'+row.project+'/target').replaceAll("'","'\\''");
   const offline=doc.workspace.offline!==false;
   return replayEnv+" CARGO_NET_OFFLINE="+offline+" CARGO_TARGET_DIR='"+target+"' CARGO_BUILD_BUILD_DIR='"+target+"' cargo --config '"+config.replaceAll("'","'\\''")+"' "+check.filter(v=>v!=='--message-format=json').join(' ');
 }
 const compiler=doc.toolchain.rustc.split('\n')[0].split(' (')[0];
 $('client').textContent=name;
 $('compiler').textContent=compiler;
 document.title=name+' · Branchline';
 if (!cov || !groups?.length) {
   $('overview').textContent='The recorded lockfiles could not be compared.';
   $('unavailable').hidden=false;
   $('cause').textContent=doc.unresolved||'Missing build data.';
   return;
 }
 const labels={pass:'Passed',fail:'Failed',unknown:'Unresolved'};
 const full=(1n<<BigInt(groups.length))-1n;
 const flag=i=>1n<<BigInt(i);
 const includes=(m,i)=>(m&flag(i))!==0n;
 const names=mask=>groups.filter((g,i)=>includes(mask,i)).map(g=>g.name);
 const join=mask=>names(mask).join(' + ')||'Baseline';
 const all=new Map(trials.map(row=>[BigInt(row.mask),row]));
 const repair=doc.investigation?.repair;
 const original=all.get(0n),last=all.get(full);
 const broken=original?.status==='pass'&&last?.status==='fail';
 const minimal=cov.minimal_failures.map(BigInt);
 const rollbacks=cov.minimal_rollbacks.map(BigInt);
 const many=(value,singular,plural)=>value+' '+(value===1?singular:plural);
 let current=full,control=null,offset=0,version=0;
 $('dashboard').hidden=false;
 let intro;
 if(original?.status!=='pass') intro='The baseline did not pass. No regression or rollback is certified.';
 else if(last?.status==='pass') intro=BigInt(cov.failed.count)>0n?'The full update passes, but some smaller combinations fail.':'The full update passes for this client.';
 else if(!broken) intro='The outcome of the full update is unresolved.';
 else if(minimal.includes(full)&&groups.length>1) intro=groups.length===2?'Either update works alone. Applying both breaks this client.':'Only applying all '+groups.length+' groups together breaks this client.';
 else if(!minimal.length) intro='The update breaks this client. Smaller changes still need verification.';
 else intro='The full update fails. '+many(minimal.length,'minimal failing set is','minimal failing sets are')+' verified.';
 $('overview').textContent=intro;
 for(const [key,v] of [['pass',cov.passed],['fail',cov.failed],['unknown',cov.unresolved]]){
   const tile=node('div',null,'stat '+key);
   tile.append(node('strong',BigInt(v.count).toLocaleString('en-US')),node('span',labels[key]));
   $('coverage').append(tile);
 }
 $('scope').textContent='Select a version to inspect its recorded result. '+many(doc.fixed.length,'package stays','packages stay')+' fixed.';
 const switches=[],shortcuts=[];
 function choose(mask,intervention=null){
   current=mask; control=intervention; render();
 }
 function shortcut(parent,text,mask,intervention=null){
   const b=button(text,()=>choose(mask,intervention));
   shortcuts.push({b,mask,intervention});
   parent.append(b);
 }
 groups.forEach((group,i)=>{
   const line=node('div',null,'switch');
   const pair=node('div',null,'segments');
   pair.setAttribute('role','group');
   pair.setAttribute('aria-label',group.name);
   const releases=[group.before,group.after];
   const head=group.heads.length===1?group.heads[0]:null;
   line.append(node('h3',group.name==='all_updates'?'All changes':group.name),pair);
   releases.forEach((list,n)=>{
     const ver=head&&list.find(r=>r.name===head)?.version;
     const text=ver||(n?'After':'Before');
     const b=button(text,()=>choose(n?current|flag(i):current&~flag(i)));
     b.setAttribute('aria-label',group.name+' '+text);
     b.dataset.axis=String(i); b.dataset.side=String(n);
     switches.push({b,i,n}); pair.append(b);
   });
   if(!head||group.before.length>1||group.after.length>1){
     const details=node('details');
     details.append(node('summary','Packages moving together'));
     releases.forEach((list,n)=>{
       details.append(node('p',(n?'After · ':'Before · ')+(list.map(p=>p.name+' '+p.version).join(', ')||'none')));
     });
     line.append(details);
   }
   $('switches').append(line);
 });
 function groupLinks(title,entries,action){
   if(!entries.length)return;
   const box=node('div',null,'choices');
   $('paths').append(node('h3',title),box);
   for(const mask of entries)shortcut(box,action(mask),mask);
 }
 groupLinks('Minimal failing changes',minimal,m=>'Update '+join(m));
 groupLinks('Minimal rollbacks',rollbacks,m=>'Revert '+join(full^m));
 groupLinks('Passing rollback · minimality unresolved',cov.possible_rollbacks.map(BigInt),m=>'Revert '+join(full^m));
 $('reset').onclick=()=>choose(full);
 if(repair){
   $('repair').hidden=false;
   const {request:r}=repair;
   $('scopeTag').textContent=repair.baseline?'Both releases checked':'Update only';
   $('why').textContent='Request '+r.features.join(' and ')+' on '+r.package+' '+r.version+'. Withdrawing the request reproduced the failure.';
   $('request').textContent='branchline_restore = { package = '+JSON.stringify(r.package)+', version = '+JSON.stringify('='+r.version)+', default-features = false, features = '+JSON.stringify(r.features)+' }';
   const origins=repair.hints.filter(h=>h.basis==='source').map(h=>h.evidence);
   $('basis').textContent=(origins.length?'Matching source gates · '+[...new Set(origins)].join(', ')+'. ':'The earlier build had the requested features. ')+
     'Tested in the empty reproduction project. Review the right dependency edge before adopting it.';
   shortcut($('controls'),'With request',full,repair.updated);
   shortcut($('controls'),'Withdraw request',full);
   if(repair.baseline) shortcut($('controls'),'Baseline with request',0n,repair.baseline);
   repair.omissions.forEach((o,i)=>shortcut($('controls'),'Without '+r.features[i],full,o));
 }
 $('machine').textContent=compiler+' · '+(doc.target||doc.toolchain.rustc.match(/host: ([^\n]+)/)?.[1]||'host');
 $('clientFlags').textContent='Default client features '+(doc.defaults?'on':'off')+'. Additional requests · '+(doc.features.join(', ')||'none')+'.';
 $('bound').textContent='The diagnosis covers compilation of the selected library. It excludes application code, test targets, linking and runtime behavior. A passing request need not be the only fix.';
 const untried=full+1n-BigInt(trials.length);
 $('missing').textContent=untried>0n?untried.toLocaleString('en-US')+' combinations were not run. Increase the budget to investigate them.':'Every combination was attempted. Unresolved results are excluded from minimality proofs.';
 if(workspace){
   $('clientFlags').textContent='Baseline · '+doc.workspace.base+'. Both selections use the current sources and manifests.';
   $('inputs').querySelector('p:nth-of-type(3)').textContent='Checks cover the recorded workspace targets and feature requests. Only the lockfile changes. Minimality is relative to the release groups displayed above.';
   $('bound').textContent='Commands need Cargo 1.97 or later. Run in the original workspace. Check selectors point to the original output folder. Replays use Cargo and can execute build scripts.';
   if(doc.workspace.archived){
     $('clientFlags').textContent='Archived build · '+doc.toolchain.rustc.split('\n')[0].split(' (')[0]+'. The original checkout and working directory are external to this report.';
     $('bound').textContent='Review the patch in the context of the recorded sources and versions. The archived paths are unavailable on your machine, so local commands are hidden.';
   }else if(doc.isolated?.matched){
     const section=node('section');
     section.append(node('h2','Reduced to one registry client'));
     section.append(node('p','The same diagnostic occurred with '+doc.isolated.client+' in an empty library. The isolated report checks possible fixes on that library separately.'));
     const link=node('a','Open the reduced reproduction →');
     link.href='isolated/index.html';
     section.append(link);
     $('records').before(section);
   }
 }
 // In patch mode all original decisions remain available. Rejected edits
 // can be inspected, but never yield a command or a downloadable patch.
 const proof=workspace?doc.patch:null;
 const accepted=proof?.verified===true;
 const validation=accepted?proof.validation:proof?.rejected?.find(p=>p.validation?.regressed?.length)?.validation;
 const modified=validation?new Map(validation.trials.map(r=>[BigInt(r.mask),r])):null;
 let edited=false;
 if(proof){
   $('proposal').hidden=false;
   $('proposal').className=accepted?'accepted':'withheld';
   $('proposalTitle').textContent=accepted?'Keep the full update':validation?'Patch withheld':'No verified patch';
   $('proposalStatus').textContent=accepted?'Verified on full update':validation?'New failure':'Review needed';
   $('proposalStatus').className='badge '+(accepted?'pass':validation?'fail':'unknown');
   const edits=accepted?proof.edits:validation?.rejected_edits||[];
   for(const edit of edits){
     const row=node('li');
     row.append(node('strong',edit.member),node('span',edit.manifest),node('code',edit.package.name+' / '+edit.features.join(' + ')));
     $('declarations').append(row);
   }
   if(validation){
     const v=validation.coverage;
     $('impact').textContent=validation.fixed.length+' fixed · '+validation.retained.length+' still passing · '+validation.regressed.length+' newly failing · '+v.unresolved.count+' unresolved';
     if(BigInt(v.failed.count)>0n&&accepted)$('impact').textContent+=' · '+v.failed.count+' still failing';
     $('viewMode').hidden=false;
     $('beforeEdit').onclick=()=>{edited=false;render();};
     $('afterEdit').onclick=()=>{edited=true;render();};
     $('afterEdit').textContent=accepted?'With patch':'Rejected edit';
     $('impact').hidden=false;
     $('missing').textContent+=' Each pair below compares the original build with the edited manifests. A missing result remains unresolved.';
   }
   if(accepted){
     $('proposalText').textContent='Applying this patch in a private copy restored the full update. Reversing it reproduced the failure. '+proof.registry_packages+' registry packages kept their versions and checksums.';
     $('review').hidden=false;
     const omissions=proof.omissions.length;
     $('evidence').textContent=(omissions?many(omissions,'single omission failed.','single omissions failed. '):'')+
       ' Other release combinations use the edited manifests with their own locked dependency versions. Review the diff before applying it.';
     for(const line of (proof.diff||'').trimEnd().split('\n')){
       const cls=line.startsWith('+')?'addition':line.startsWith('-')?'deletion':line.startsWith('@@')?'hunk':'';
       $('diff').append(node('span',line+'\n',cls));
     }
   }else{
     $('proposalText').textContent=validation?'The edit fixed the full update but broke a selection that used to pass. No patch was exported.':proof.reason;
     for(const m of validation?.regressed||[]){
       const b=button('Inspect '+join(BigInt(m)),()=>{edited=true;choose(BigInt(m));$('outcome').scrollIntoView({block:'nearest'});});
       $('exceptions').append(b);
     }
     if(!validation&&proof.attempts?.length){
       const details=node('details');
       details.append(node('summary','Inspect '+many(proof.attempts.length,'attempt','attempts')));
       for(const attempt of proof.attempts){
         const changes=attempt.edits.map(e=>e.package.name+'/'+e.features.join('+')).join(', ');
         const d=attempt.errors?.[0];
         details.append(node('p',changes+' · '+(d?d.package+' · '+d.code+' at '+d.file+':'+d.line:attempt.reason||labels[attempt.status])));
       }
       $('proposal').append(details);
     }
   }
 }
 const size=10;
 const goPage=n=>{offset=Math.max(0,n); table();};
 $('filter').onchange=()=>goPage(0);
 $('back').onclick=()=>goPage(offset-size);
 $('more').onclick=()=>goPage(offset+size);
 function table(){
   const visible=t=>edited?(modified.get(BigInt(t.mask))?.status||'unknown'):t.status;
   const list=trials.filter(t=>$('filter').value==='all'||$('filter').value===visible(t));
   $('trials').replaceChildren();
   if(!list.length)$('trials').append(node('p','No recorded builds in this view.'));
   for(const row of list.slice(offset,offset+size)){
     const mask=BigInt(row.mask);
     const b=button('',()=>{choose(mask); $('outcome').scrollIntoView({block:'nearest'});});
     b.className='row';
     b.setAttribute('aria-current',String(mask===current&&!control));
     b.append(node('span',mask===full?'Full update · '+join(mask):join(mask)));
     const before=node('span',labels[row.status],'badge '+row.status);
     if(modified){
       const pair=node('span',null,'verdictPair');
       const state=modified.get(mask)?.status||'unknown';
       const after=node('span',labels[state],'badge '+state);
       before.title='Current files';after.title=accepted?'With patch':'Rejected edit';
       pair.append(before,node('span','→'),after);b.append(pair);
     }else b.append(before);
     $('trials').append(b);
   }
   $('pager').hidden=list.length<=size;
   $('back').disabled=offset===0;
   $('more').disabled=offset+size>=list.length;
   $('count').textContent=(offset+1)+'–'+Math.min(list.length,offset+size)+' of '+list.length;
 }
 function render(){
   version++;
   switches.forEach(({b,i,n})=>b.setAttribute('aria-pressed',String(includes(current,i)===!!n)));
   shortcuts.forEach(({b,mask,intervention})=>b.setAttribute('aria-pressed',String(current===mask&&control===intervention)));
   if(modified){
     $('beforeEdit').setAttribute('aria-pressed',String(!edited));
     $('afterEdit').setAttribute('aria-pressed',String(edited));
   }
   const row=edited?modified.get(current):control||all.get(current);
   const state=row?.status||'unknown';
   $('status').className=state;
   $('status').textContent=labels[state];
   const output=$('reading');
   output.replaceChildren(node('h3',control?(control===repair.baseline?'Baseline with request':control===repair.updated?'Full update with request':'Omission check'):(current===full?'Full update':join(current))));
   if(edited){
     const previous=all.get(current)?.status||'unknown';
     const message=state==='unknown'?row?.reason||'This combination has no recorded check with the edited manifests.':
       previous==='pass'&&state==='fail'?'This change breaks a previously passing build.':
       previous==='fail'&&state==='pass'?'The edit restores this build.':
       state==='pass'?'This build still passes.':'This build still fails.';
     output.append(node('p',message));
   }else if(control){
     output.append(node('p','Active '+repair.request.package+' features · '+(control.enabled.join(', ')||'none')));
   } else if(state==='unknown'){
     output.append(node('p',row?.reason||'This exact combination was not checked. No result is inferred from its neighbors.'));
   } else if(state==='pass'){
     output.append(node('p',current===0n?'The original versions compiled.':rollbacks.includes(current)?'This rollback works. No smaller subset of these reversions restored the build.':'This combination compiled.'));
   } else if(minimal.includes(current)){
     output.append(node('p','Every proper subset of these changes passed.'));
   } else if(current===full&&original?.status==='pass'){
     output.append(node('p','The baseline passed and the complete update failed.'));
   }
   if(!control&&repair&&Array.isArray(doc.providers)){
     for(const entry of doc.providers.filter(t=>BigInt(t.mask)===current)){
       const subject=repair.request.package+'/'+entry.feature;
       const text=entry.active===true?'Requested by '+entry.requesters.join(', '):entry.active===false?'No active request':'Source unresolved for this version';
       output.append(node('p',subject+' · '+text,'requesters'));
     }
   }
   if(row?.errors?.length){
     const location=d=>(workspace?d.package+' '+d.version+' · ':'')+d.code+' · '+d.file+':'+d.line+':'+d.column;
     const [first,...rest]=row.errors;
     output.append(node('p',location(first),'location'),node('p',first.message));
     if(rest.length){
       const d=node('details');
       d.append(node('summary',many(rest.length,'more diagnostic','more diagnostics')));
       for(const e of rest)d.append(node('p',location(e)+' — '+e.message));
       output.append(d);
     }
   }
   const safeProject=/^(cases\/[0-9a-f]{4,16}|repair\/(?:baseline|updated|without-\d+))$/.test(row?.project??'');
   const safeTarget=!doc.target||/^[a-zA-Z0-9][a-zA-Z0-9._+-]*$/.test(doc.target);
   $('project').hidden=!safeProject||!safeTarget;
   $('command').textContent=$('project').hidden?'':replayEnv+' CARGO_TARGET_DIR='+row.project+'/target CARGO_BUILD_BUILD_DIR='+row.project+"/target cargo --config 'resolver.lockfile-path="+JSON.stringify(row.project+'/Cargo.lock')+"' check --locked --lib"+(doc.target?' --target '+doc.target:'')+' --manifest-path '+row.project+'/Cargo.toml';
   if(workspace){
     const command=safeTarget?workspaceCommand(row):'';
     $('command').textContent=command;
     $('project').hidden=!command||!!doc.workspace.archived;
     if(doc.workspace.archived&&/^(cases|patched)\/[0-9a-f]{4,16}$/.test(row?.project??'')){
       const link=node('a','View selected Cargo.lock');
       link.href=row.project+'/Cargo.lock';
       const wrap=node('p');wrap.append(link);output.append(wrap);
     }
   }
   $('feedback').textContent=edited?'Use the edited manifests from the reviewed patch. Run from the workspace root.':workspace?'Run from the original workspace root. This uses the saved lockfile without replacing your own.':'Run from the diagnosis directory with the indicated Rust version.';
   $('copy').textContent='Copy command';
   table();
 }
 $('copy').onclick=async()=>{
   const turn=version;
   const text=$('command').textContent;
   if(!text)return;
   try{
     await navigator.clipboard.writeText(text);
     if(version===turn){$('copy').textContent='Copied';$('feedback').textContent='Copied the command for this build.';}
   }catch{
     if(version!==turn)return;
     const range=document.createRange();
     range.selectNodeContents($('command'));
     window.getSelection().removeAllRanges();window.getSelection().addRange(range);
     $('feedback').textContent='Command selected. Use your keyboard to copy it.';
   }
 };
 render();
})();
