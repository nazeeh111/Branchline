'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {chromium}=require('playwright-core');

async function test() {
  const [file,dir]=process.argv.slice(2);
  const html=fs.readFileSync(file,'utf8');
  const cases=JSON.parse(html.split('id="data">')[1].split('</script>')[0]);
  const expected=JSON.parse(fs.readFileSync('src/cases.json','utf8')).cases;
  for(const c of expected) for(const p of c.projects) delete p.lock;
  assert.deepEqual(cases,expected);
  assert.equal(cases.length,14);
  const server=http.createServer((req,res)=>{
    if(req.url!=='/cases')return res.writeHead(404).end();
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(html);
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base='http://127.0.0.1:'+server.address().port;
  const errors=[];
  fs.mkdirSync(dir,{recursive:true});
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage();
    page.setDefaultTimeout(4500);
    page.on('pageerror',err=>errors.push(err.message));
    page.on('request',r=>{
      if(!r.url().startsWith(base+'/')&&!r.url().startsWith('data:'))errors.push('external request');
    });
    const text=id=>page.locator('#'+id).textContent();
    for(const width of [1440,768,390]){
      await page.setViewportSize({width,height:920});
      await page.goto(base+'/cases');
      await page.evaluate(()=>document.fonts.ready);
      assert.equal(await page.inputValue('#cases'),'bombay-grid');
      assert.equal(await page.locator('.cell').count(),4);
      assert.match(await text('cmd'),/bombay-grid\/after-after/);
      assert.match(await text('outcome'),/E0277/);
      await page.screenshot({path:path.join(dir,'grid-'+width+'.png'),fullPage:true});
      await page.focus('[data-project="after-after"]');
      await page.keyboard.press('ArrowLeft');
      assert.match(await text('source'),/url 2.5.7Requested/);
      assert.match(await text('outcome'),/Compiles/);
      await page.click('#copy');
      await page.waitForFunction(()=>/copied|selected/.test(document.getElementById('feedback').textContent));
      if((await text('feedback')).includes('selected')){
        assert.equal(await page.evaluate(()=>String(window.getSelection())),await text('cmd'));
      }
      // Exercise a clipboard-disabled local file independently of browser policy.
      await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:undefined}));
      await page.click('[data-project="before-before"]');
      assert.equal(await text('feedback'),'');
      await page.click('#copy');
      assert.match(await text('feedback'),/selected/);
      assert.equal(await page.evaluate(()=>String(window.getSelection())),await text('cmd'));
      let count=0;
      for(const entry of cases){
        await page.selectOption('#cases',entry.id);
        for(const p of entry.projects){
          count++;
          await page.click('[data-project="'+p.name+'"]');
          assert.equal(await page.locator('[aria-pressed=true]').count(),1);
          assert.equal(await text('manifest'),p.manifest.split('[dependencies]')[1].trim());
          const target=entry.target==='host'?'':' --target '+entry.target;
          assert.equal(await text('cmd'),'cargo +'+entry.compiler+' check --locked --lib --manifest-path '+entry.id+'/'+p.name+'/Cargo.toml'+target);
          const d=p.diagnostic;
          assert((await text('outcome')).includes(d?d.code:'Compiles'));
          if(d)assert((await text('outcome')).includes(d.file+' · line '+d.line+', column '+d.column));
          assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow '+entry.id+' '+width);
          if(p.name==='restored' && entry.id==='wayland-client'){
            await page.screenshot({path:path.join(dir,'restored-'+width+'.png'),fullPage:true});
          }
        }
      }
      assert.equal(count,46);
    }
    assert.deepEqual(errors,[]);
    console.log('Verified every date, version and command for 46 selected projects at three widths.');
  } finally {
    if(browser)await browser.close();
    server.close();
  }
}
test().catch(e=>{console.error(e);process.exitCode=1});
