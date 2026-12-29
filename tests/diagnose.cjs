'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require('playwright-core');

async function run() {
  const [dir, output]=process.argv.slice(2);
  const names=JSON.parse(fs.readFileSync(path.join(dir,'names.json'),'utf8'));
  const routes=new Map([...names,'hostile'].map(id=>['/'+id,fs.readFileSync(path.join(dir,id+'.html'),'utf8')]));
  const server=http.createServer((req,res)=>{
    if(!routes.has(req.url))return res.writeHead(404).end();
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(routes.get(req.url));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  const issues=[];
  let browser;
  fs.mkdirSync(output,{recursive:true});
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage();
    page.setDefaultTimeout(7000);
    page.on('pageerror',err=>issues.push(err.message));
    page.on('request',r=>{
      if(!r.url().startsWith(origin+'/')&&!r.url().startsWith('data:'))issues.push('external request');
    });
    page.on('dialog',async dialog=>{issues.push('unexpected dialog');await dialog.dismiss();});
    await page.addInitScript(()=>{
      Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
        writeText:async text=>{if(window.blocked)throw new Error('unavailable');window.copied=text;}
      }});
    });
    for(const width of [1440,768,390]){
      await page.setViewportSize({width,height:1000});
      let count=0;
      for(const name of names){
        await page.goto(origin+'/'+name);
        await page.evaluate(()=>document.fonts.ready);
        const data=await page.evaluate(()=>JSON.parse(document.getElementById('data').textContent));
        const size=2**data.groups.length;
        const before=await page.locator('#status').textContent();
        assert.equal(before,data.trials.find(t=>t.mask===size-1).status==='fail'?'Failed':'Passed');
        assert.equal(await page.locator('#trials button').count(),size);
        if(name==='bombay-grid'||name==='wayland-client'){
          await page.screenshot({path:path.join(output,name+'-'+width+'.png'),fullPage:true});
        }
        for(let n=0;n<size;n++){
          for(let i=0;i<data.groups.length;i++){
            await page.locator('[data-axis="'+i+'"][data-side="'+(n>>i&1)+'"]').click();
          }
          const row=data.trials.find(t=>t.mask===n);
          assert.equal(await page.textContent('#status'),row.status==='pass'?'Passed':'Failed');
          assert((await page.textContent('#command')).endsWith(row.project+'/Cargo.toml'));
          await page.click('#copy');
          await page.waitForFunction(()=>window.copied===document.getElementById('command').textContent);
          count++;
        }
        await page.click('#reset');
        await page.selectOption('#filter','fail');
        assert.equal(await page.locator('#trials button').count(),data.coverage.failed.count);
        const proof=data.investigation?.repair;
        if(proof){
          await page.getByRole('button',{name:'With request',exact:true}).click();
          assert.equal(await page.textContent('#status'),'Passed');
          assert((await page.textContent('#command')).includes('repair/updated/Cargo.toml'));
          for(const feature of proof.request.features){
            assert((await page.textContent('#request')).includes(feature));
          }
          for(const [i,o] of proof.omissions.entries()){
            await page.getByRole('button',{name:'Without '+proof.request.features[i],exact:true}).click();
            assert.equal(await page.textContent('#status'),'Failed');
            assert((await page.textContent('#command')).endsWith(o.project+'/Cargo.toml'));
          }
          await page.getByRole('button',{name:'Withdraw request',exact:true}).click();
          assert.equal(await page.textContent('#status'),'Failed');
        }else assert(await page.isHidden('#repair'));
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow '+name+' '+width);
      }
      assert.equal(count,40);
      await page.goto(origin+'/bombay-grid');
      await page.getByRole('button',{name:'Revert url',exact:true}).click();
      assert.equal(await page.textContent('#status'),'Passed');
      await page.evaluate(()=>{window.blocked=true;});
      await page.click('#copy');
      await page.waitForFunction(()=>window.getSelection().toString()===document.getElementById('command').textContent);
    }
    await page.goto(origin+'/hostile');
    assert.equal(await page.locator('img').count(),0);
    assert(await page.isHidden('#project'));
    assert((await page.textContent('#reading')).includes('<img'));
    assert.deepEqual(issues,[]);
    console.log('Validated 19 reports, 120 version selections, feature checks, rollbacks, clipboard fallback and hostile input.');
  } finally {
    if(browser)await browser.close();
    server.close();
  }
}
run().catch(err=>{console.error(err);process.exitCode=1;});
