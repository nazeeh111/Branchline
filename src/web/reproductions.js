'use strict';
(()=>{
 const $=id=>document.getElementById(id);
 const cases=JSON.parse($('data').textContent);
 const select=$('cases');
 const node=(tag,words,style='')=>{
   const e=document.createElement(tag);
   e.className=style;
   if(words!=null)e.textContent=words;
   return e;
 };
 const title={
   'bombay-grid':'Two upgrades, one failure',
   'bombay-2024':'A second dependency kept the build working',
   bombay:'The last derive request disappeared'
 };
 const specific={
   'duo-auth':'In February 2024, serde_with stopped requesting Serde’s derive macros. The same duo-auth release compiles when the root requests derive explicitly.',
   'bombay-grid':'Bombay 0.0.4 compiled with either dependency upgrade on its own. Combining them removed the last request for serde/derive.',
   'bombay-2024':'In February 2024, serde_with 3.6.1 stopped requesting serde/derive. The same manifest still compiled because url 2.5.0 requested it.',
   bombay:'In January 2026, upgrading url from 2.5.7 to 2.5.8 broke Bombay 0.0.4. Both registry snapshots used the same client-only manifest.',
   'wayland-client':'Updating wayland-backend broke the client library. Requesting both nix/fs and nix/poll restored the build.',
   'wayland-server':'Updating wayland-backend broke the server library. An explicit request for nix/fs restored it.',
   'ghapi':'The upgraded ireq re-exported reqwest 0.13.1. Its form method requires an explicit feature on that version.',
   'cairo-lang-casm':'The new utility crate gates implementations on features. Of eight combinations tested, two passed. Both included parity-scale-codec and schemars.',
   'pavex_session_memory_store':'The session_config field changed from Option<Constructor> to Option<ConfigType>. The newer client accepts the changed field.',
   'rasi-mio':'The driver trait moved under fs::syscall. The newer client uses that interface.'
 };
 const format=p=>p.diagnostic?'Fails':'Passes';
 const heading=(state)=>node('span',(state?'×  Fails':'✓  Passes'),'key');
 const names={before:'Before upgrade',after:'After upgrade',restored:'With explicit features',successor:'With newer client'};
 const caption=p=>names[p.name]||('Without '+p.name.replace(/^without-/,''));
 const label=c=>c.id==='bombay-grid'?'Bombay · version grid':c.id==='bombay-2024'?'Bombay · 2024 control':c.client+' '+c.version;
 const ordered=[...cases].sort((a,b)=>Number(b.id==='bombay-grid')-Number(a.id==='bombay-grid'));
 for(const c of ordered) select.add(new Option(label(c),c.id));
 $('total').textContent=cases.length+' cases · '+cases.reduce((n,c)=>n+c.projects.length,0)+' projects';
 const issue=c=>c.projects.find(p=>p.diagnostic);
 let buttons=[];
 function show(c,p){
   const bad=p.diagnostic;
   for(const b of buttons)b.setAttribute('aria-pressed',String(b.dataset.project===p.name));
   const status=$('outcome');
   status.className=bad?'broken':'ok';
   status.replaceChildren(node('div',bad?'Fails with '+bad.code:'Compiles with Cargo','status'));
   const detail=bad?bad.file+' · line '+bad.line+', column '+bad.column:'The library and its empty downstream project both compiled.';
   status.append(node('p',detail));
   $('manifest').textContent=p.manifest.split('[dependencies]')[1].trim();
   $('cmd').textContent='cargo +'+c.compiler+' check --locked --lib --manifest-path '+c.id+'/'+p.name+'/Cargo.toml'+(c.target==='host'?'':' --target '+c.target);
   $('export').textContent='branchline reproduce '+c.id+' --out '+c.id;
   $('feedback').textContent='';
   const details=$('source');
   if(c.kind==='interaction'){
     const [left,right]=p.name.split('-').map(x=>x==='before');
     const count=Number(left)+Number(right);
     details.replaceChildren(node('h3','Who enabled serde/derive?'));
     for(const [name,on]of [['serde_with '+(left?'3.6.0':'3.6.1'),left],['url '+(right?'2.5.7':'2.5.8'),right]]){
       const row=node('div',null,'links');
       row.append(node('span',name,'mono'),node('span',on?'Requested':'No request',on?'active':'muted'));
       details.append(row);
     }
     details.append(node('p',count?'One request is enough for Bombay to use the derive macro.':'Without either request, Playlist lacks a Serialize implementation.'));
     details.append(node('p','The same manifest and 126 other locked packages were held fixed.'));
   }else{
     details.replaceChildren(node('h3','Dependency comparison'),node('p',c.releases.join(' → '),'mono'));
     details.append(node('p',c.kind==='indexed'?'These are historical endpoints with later locked dependencies. They establish compatibility for the selected graph only.':'Resolved using the two consecutive registry snapshots at publication. The original client manifest was held fixed.'));
   }
 }
 function control(c,p,grid){
   const b=node('button',null,(grid?'cell':'step')+(p.diagnostic?' broken':' ok'));
   b.type='button';
   b.dataset.project=p.name;
   if(grid){
     const [i,j]=p.name.split('-').map(k=>k==='before'?0:1);
     b.setAttribute('aria-label',c.releases[i]+', '+c.releases[j+2]+', '+format(p));
     b.append(heading(p.diagnostic),node('small',['Two requests','One request','No requests'][i+j]));
   }else{
     b.append(node('span',caption(p)),heading(p.diagnostic));
   }
   b.addEventListener('click',()=>show(c,p));
   buttons.push(b);
   return b;
 }
 function grid(c){
   const table=node('table');
   table.setAttribute('aria-label','serde_with versions by row and url versions by column');
   const head=table.createTHead().insertRow();
   head.append(node('th',''));
   for(const version of ['2.5.7','2.5.8']){
     const th=node('th','url');
     th.scope='col';
     th.append(node('strong',version));
     head.append(th);
   }
   const body=table.createTBody();
   for(const [key,version]of [['before','3.6.0'],['after','3.6.1']]){
     const row=body.insertRow();
     const th=node('th','serde_with');
     th.scope='row';
     th.append(node('strong',version));
     row.append(th);
     for(const other of ['before','after']){
       const project=c.projects.find(p=>p.name===key+'-'+other);
       row.insertCell().append(control(c,project,true));
     }
   }
   return table;
 }
 function render(){
   const c=cases.find(v=>v.id===select.value);
   const matrix=c.kind==='interaction';
   buttons=[];
   $('title').textContent=title[c.id]||c.client+' '+c.version;
   $('intro').textContent=specific[c.id]||'The upgrade stopped enabling serde/derive. The original client compiles again with a direct request for that feature.';
   $('tool').textContent='Rust '+c.compiler;
   $('results').textContent=matrix?'Version combinations':'Upgrade and controls';
   $('prompt').textContent=matrix?'Select a cell to inspect the two feature requests.':'Select a build to see its dependencies and command.';
   $('choices').replaceChildren(...(matrix?[grid(c)]:c.projects.map(p=>control(c,p,false))));
   show(c,issue(c)||c.projects[1]);
 }
 select.addEventListener('change',render);
 $('choices').addEventListener('keydown',e=>{
   const grid=Boolean($('choices').querySelector('table'));
   const dist={ArrowLeft:-1,ArrowRight:1,ArrowUp:grid?-2:-1,ArrowDown:grid?2:1}[e.key];
   if(!dist)return;
   const target=buttons[buttons.indexOf(e.target)+dist];
   if(target){e.preventDefault();target.focus();target.click();}
 });
 $('copy').addEventListener('click',async()=>{
   const cmd=$('cmd');
   const requested=cmd.textContent;
   try{
     await navigator.clipboard.writeText(requested);
     if(cmd.textContent===requested)$('feedback').textContent='Command copied.';
   }catch{
     if(cmd.textContent!==requested)return;
     const range=document.createRange();
     range.selectNodeContents(cmd);
     const selected=window.getSelection();
     selected.removeAllRanges();selected.addRange(range);
     $('feedback').textContent='Command selected. Use your keyboard to copy it.';
   }
 });
 render();
})();
