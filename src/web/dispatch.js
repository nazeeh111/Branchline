"use strict";
const byId = id => document.getElementById(id);
const data = JSON.parse(byId("data").textContent);
const {plan, suite, changes, cells, patches, runs} = data;
const revision = i => plan.revisions[i].id;
const client = i => plan.consumers[i].project.package;
const flags = names => names.join(" + ") || "no extra features";
const site = s => s.file + ":" + s.line + ":" + s.column;
const build = (i, r) => cells[r * plan.consumers.length + i];
const describe = i => [client(i), flags(cells[i].flags)].join(" · ");
const names = {
  shadow:"Local trait shadowed",
  destination:"Method destination changed",
  receiver:"Receiver type changed",
  instance:"Implementation or arguments changed",
  result:"Result type changed"
};
const count = (n, word) => n + " " + word + (n===1?"":"s");
function add(parent, tag, text, style) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (style) el.className = style;
  parent.append(el);
  return el;
}
function compare(parent, a, b, left, right) {
  const block = add(parent,"div",undefined,"compare");
  for (const [release, call] of [[a,left],[b,right]]) {
    const side = add(block,"div");
    add(side,"small",revision(release));
    add(side,"code",call.path);
    if (call.arguments) add(side,"span","Generic arguments  " + call.arguments);
    if (!call.instance) add(side,"span","Item unresolved");
    else if (call.instance !== call.path) add(side,"span","Implementation  " + call.instance);
    if (call.receiver) add(side,"span","Receiver  " + call.receiver + (call.receiver===call.adjusted?"":" → "+call.adjusted));
    add(side,"span","Returns  " + call.output);
    if (call.declaration) add(side,"span","Declared at "+call.declaration.join(":"));
    if (call.implementation) add(side,"span","Implemented at "+call.implementation.join(":"));
  }
}
byId("version").textContent="v"+data.version;
byId("scope").textContent = plan.package+"   /   "+count(plan.revisions.length,"revision")+"   /   "+plan.targets[0];
const captures=changes.filter(x=>x.kind==="shadow").length;
byId("headline").textContent=captures?
  (captures===1?"A call switched to an inherent method":captures+" local trait selections changed"):
  changes.length?count(changes.length,"method change"):
  data.exit===3?"Method coverage is incomplete":"No change in the observed calls";
const passed=cells.filter(c=>runs[c.stock]?.status==="pass").length;
byId("overview").textContent=passed+" of "+cells.length+" original builds passed Cargo. Branchline compared "+count(data.paired,"method or function site")+" against the baseline.";
if (data.incomplete || data.unpaired || !data.paired) {
  byId("alert").hidden=false;
  byId("alert").textContent=count(data.incomplete,"incomplete build")+" · "+count(data.unpaired,"unpaired call")+". Missing observations cannot establish that a method stayed the same.";
}
const filter=byId("release");
add(filter,"option","All candidates").value="";
plan.revisions.slice(1).forEach((r,i)=>{add(filter,"option",r.id).value=i+1});
filter.parentElement.hidden=plan.revisions.length===2;
let pos=0;
function show(){
  const visible=changes.filter(c=>!filter.value || +filter.value===c.release);
  const box=byId("findings");
  box.replaceChildren();
  byId("pager").hidden=visible.length<2;
  if(!visible.length){
    add(box,"p","No differences recorded for this selection. Check build coverage below.");
    return;
  }
  const c=visible[pos];
  const row=add(box,"div",undefined,"row");
  add(row,"h3",names[c.kind],"bad");
  add(row,"span",client(c.clients[0])+" · "+site(c.site));
  add(box,"pre",c.code);
  compare(box,0,c.release,c.before,c.after);
  const guard=add(box,"p");
  add(guard,"strong","Observed when  ");
  add(guard,"code",c.guard);
  add(box,"p","Smallest request · "+flags(c.minimum)+" · "+count(c.clients.length,"affected setting"));
  const contexts=add(box,"details");
  add(contexts,"summary","See affected builds");
  for(const i of c.clients) add(contexts,"p",plan.consumers[i].id+" · "+flags(cells[i].flags));
  byId("counter").textContent=(pos+1)+" of "+visible.length;
  byId("prev").disabled=pos===0;
  byId("next").disabled=pos===visible.length-1;
}
filter.onchange=()=>{pos=0;show()};
byId("next").onclick=()=>{pos++;show()};
byId("prev").onclick=()=>{pos--;show()};
show();
for (const p of patches) {
  const el=add(byId("repairs"),"section",undefined,"repair");
  add(el,"small",data.projects[p.package].package+" · Client patch");
  if (!p.file) {
    add(el,"h2","Qualification withheld");
    add(el,"p",p.reason,"gap");
    continue;
  }
  const row=add(el,"div",undefined,"row");
  add(row,"h2","Keep the original trait");
  if (/^qualify-[0-9]{3}\.patch$/.test(p.file)) {
    const a=add(row,"a","Download patch ↓");
    a.href=p.file;
    a.download=p.file;
  }
  add(el,"p","Branchline applied and reversed this patch on copies of all "+p.trials.length/2+" requested builds of this client. Cargo and rustc confirmed the builds and the recorded method selections.");
  const diff=add(el,"details");
  add(diff,"summary","Review "+count(p.edits.length,"edit"));
  add(diff,"pre",p.diff);
}
const found=suite.pairs.filter(p=>p.witness).length;
byId("suite").textContent=found?(suite.minimum?"Minimum":"Selected")+" test set":"Revision comparison";
byId("optimal").textContent=found?
  count(suite.selected.length,"client setting")+" can distinguish "+found+" of "+suite.pairs.length+" revision pairs by method observations. "+
  (suite.minimum?"No smaller set covers those pairs.":"Search stopped early. Proven lower bound "+suite.lower+"."):
  "No revision pair had a distinguishing call in complete builds.";
for (const i of suite.selected) {
  const row=add(byId("picks"),"div");
  add(row,"b",describe(i));
  add(row,"code",plan.consumers[i].id);
}
for (const p of suite.pairs) {
  const d=add(byId("matrix"),"details");
  const labels={distinguished:"Different",unresolved:"Unresolved","no-observed-change":"No observed change"};
  add(d,"summary",revision(p.left)+" → "+revision(p.right)+" · "+labels[p.state]);
  add(d,"p",count(p.paired,"paired call")+" · "+count(p.gaps.length,"setting")+" with gaps");
  if (!p.witness) continue;
  const w=p.witness;
  add(d,"p",describe(w.client)+" · "+site(w.site));
  const lookup=r=>build(w.client,r).methods.calls.find(([s])=>site(s)===site(w.site)&&s.method===w.site.method)[1];
  compare(d,p.left,p.right,lookup(p.left),lookup(p.right));
}
byId("coverage").textContent=count(runs.length,"Cargo check")+" including compiler observations and patch trials. Conditions refer to requested features within the support policy. The compiler records source-level selection. Runtime behavior requires a separate test.";
let selected=cells,offset=0;
function page(){
  const box=byId("ledger");
  for (const c of selected.slice(offset,offset+20)) {
    const d=add(box,"details");
    const header=add(d,"summary",revision(c.release)+" · "+describe(c.client)+" · "+(c.reason?"Incomplete":"Observed"));
    if(c.reason) header.className="gap";
    if(c.reason) add(d,"p",c.reason);
    if(c.stock!==null) add(d,"p","Cargo #"+c.stock+" · "+runs[c.stock].status+" · "+(runs[c.stock].dependency_edge||"No verified dependency"));
    if (!c.methods) continue;
    if (Number.isSafeInteger(c.traced)) add(d,"a","Native receipt #"+c.traced).href="receipts/"+c.traced+".tsv";
    d.ontoggle=()=>{
      if (!d.open || d.dataset.shown) return;
      d.dataset.shown="y";
      for(const [s,m] of c.methods.calls) add(d,"code",site(s)+" · "+(m.instance||m.path)+" → "+m.output);
    };
  }
  offset+=20;
  byId("more").hidden=offset>=selected.length;
}
for(const [label,keep] of [["All",()=>true],["Incomplete",c=>c.reason],["Test set",c=>suite.selected.includes(c.client)]]) {
  const rows=cells.filter(keep);
  const b=add(byId("filters"),"button",label+" · "+rows.length);
  b.disabled=!rows.length;
  b.setAttribute("aria-pressed",label==="All");
  b.onclick=()=>{
    for (const child of byId("filters").children) child.setAttribute("aria-pressed",b===child);
    byId("ledger").replaceChildren();
    selected=rows;offset=0;page();
  };
}
byId("more").onclick=page;
page();
