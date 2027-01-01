// Exercise the actual embedded report script offline without browser dependencies.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

class Element {
  constructor(tag, text='') {
    this.tag=tag;
    this.textContent=text;
    this.children=[];
    this.attrs={};
    this.hidden=false;
    this.classList={add:word=>{this.className=word;}};
  }
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this.children=nodes;}
  setAttribute(key,value){this.attrs[key]=String(value);}
  querySelector(sel){return this.children.find(e=>e.tag===sel);}
  all(){return [this,...this.children.flatMap(e=>e.all())];}
  text(){return this.all().map(e=>e.textContent).join('\n');}
}

function open(file){
  const html=fs.readFileSync(file,'utf8');
  const els={};
  for(const m of html.matchAll(/<([a-z0-9]+) [^>]*?id="(\w+)"([^>]*)>/g)){
    assert.equal(els[m[2]],undefined);
    els[m[2]]=new Element(m[1]);
    els[m[2]].hidden=m[3].includes('hidden');
  }
  els.diff.append(new Element('pre'));
  els.data.textContent=html.match(/<script type="application\/json" id="data">([^]*?)<\/script>/)[1];
  const script=html.match(/<script>([^]*?)<\/script>/)[1];
  const document={getElementById:id=>els[id],createElement:t=>new Element(t)};
  vm.runInNewContext(script,{document},{timeout:15000,codeGeneration:{strings:false,wasm:false}});
  const dir=path.dirname(file);
  for(const e of [...els.results.all(),...(els.clientPatches?.all()||[])].filter(e=>e.href)){
    const p=path.resolve(dir,e.href);
    assert.ok(p.startsWith(dir+path.sep)&&fs.existsSync(p),e.href);
  }
  return els;
}

const folder=path.resolve(process.argv[2]);
const view=name=>open(path.join(folder,name,'index.html'));
const j=view('joint');
assert.match(j.title.text(),/3 caller configurations regressed/);
assert.equal(j.results.children.length,5);
assert.match(j.minimality.text(),/Every strict subset/);
assert.equal(j.download.hidden,false);
const regression=j.filters.children.find(e=>e.textContent.startsWith('Regressions'));
regression.onclick();
assert.equal(regression.attrs['aria-pressed'],'true');
assert.equal(j.results.children.length,3);
assert.match(j.results.text(),/telemetry::channel\(\)/);
assert.match(j.results.text(),/src\/metrics.rs/);
assert.match(j.diff.text(),/channel/);
j.explore.open=true;j.explore.ontoggle();
assert.equal(j.attempts.children.length,3);
assert.match(j.attempts.text(),/Blocked/);
const veto=view('veto');
assert.equal(veto.download.hidden,true);
assert.equal(veto.tradeoff.hidden,false);
assert.match(veto.tradeoffTitle.text(),/Minimal group/);
assert.equal(veto.alternatives.children.length,2);
assert.match(veto.alternatives.text(),/unchanged candidate/);
assert.match(veto.alternatives.text(),/new-screen/);
assert.match(view('absent').title.text(),/incomplete/);
assert.match(view('limited').minimality.text(),/unresolved/);
assert.match(view('preserved').title.text(),/No regression/);
if(process.argv[3]){
  const migrate=name=>open(path.join(path.resolve(process.argv[3]),name,'index.html'));
  const q=migrate('qualify');
  assert.equal(q.migrations.hidden,false);
  assert.match(q.clientPatches.text(),/DisplayLevel::level\(&sensor\)/);
  const c=migrate('clients');
  assert.match(c.clientPatches.text(),/2 local adapters/);
  assert.match(c.clientPatches.text(),/attribution and license/);
  assert.equal(c.clientPatches.all().filter(e=>e.download).length,1);
  assert.equal(migrate('blocked').clientPatches.all().filter(e=>e.href).length,0);
}
console.log('Checked offline preflight filtering, source controls, links, conflicts and limitations');
