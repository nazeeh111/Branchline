'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require('playwright-core');

async function test() {
  const [file,dir]=process.argv.slice(2);
  const html=fs.readFileSync(file,'utf8');
  const marker='<script type="application/json" id="data">';
  const data=JSON.parse(html.split(marker)[1].split('</script>')[0]);
  assert.equal(data.schema,'branchline-owners/1');
  assert(data.summary.loaded>0&&data.functions.length>12);
  const server=http.createServer((req,res)=>{
    if(req.url!=='/view')return res.writeHead(404).end();
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(html);
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base='http://127.0.0.1:'+server.address().port;
  const issues=[];
  fs.mkdirSync(dir,{recursive:true});
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage();
    page.setDefaultTimeout(6000);
    page.on('pageerror',err=>issues.push(err.message));
    page.on('request',r=>{
      if(!r.url().startsWith(base+'/')&&!r.url().startsWith('data:'))issues.push('external request');
    });
    const text=id=>page.locator('#'+id).textContent();
    for(const width of [1440,768,390]){
      await page.setViewportSize({width,height:930});
      await page.goto(base+'/view');
      await page.evaluate(()=>document.fonts.ready);
      assert.equal(await page.locator('#rows tbody tr').count(),12);
      assert.equal(await page.locator('[aria-pressed=true]').count(),1);
      assert.match(await text('overview'),/recorded type checks/);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
      const before=await text('range');
      await page.screenshot({path:path.join(dir,width+'.png'),fullPage:true});
      await page.click('#more');
      assert.notEqual(await text('range'),before);
      await page.click('#prev');
      assert.equal(await text('range'),before);
      await page.selectOption('#scope','loaded');
      const row=data.functions.find(g=>g.reads.some(r=>r.previous!=null));
      await page.fill('#search',row.key);
      assert.equal(await page.locator('#rows tbody tr').count(),1);
      assert.equal(await text('key'),row.key);
      const r=row.reads.find(r=>r.previous!=null);
      assert.equal(await text('typeck'),r.typeck);
      assert.equal(await text('state'),'Loaded from disk');
      assert.equal(await text('guard'),data.units[r.run].guard.when);
      assert((await text('jump')).includes(String(r.previous)));
      await page.click('#jump');
      assert((await text('run')).endsWith('Run '+r.previous));
      assert.equal(await text('typeck'),r.typeck);
      await page.keyboard.press('ArrowRight');
      assert.equal(await page.locator('[aria-pressed=true]').count(),1);
      await page.fill('#search','zz-unknown-zz');
      assert.equal(await page.isVisible('#empty'),true);
      assert.equal(await page.isVisible('#detail'),false);
      await page.click('#clear');
      await page.selectOption('#scope','absent');
      const hasGap=data.functions.some(g=>g.unobserved.length);
      if(hasGap){
        await page.locator('#rows button.gap').first().click();
        assert.equal(await text('state'),'Unobserved');
        assert.equal(await page.isVisible('#fingerprints'),false);
        assert.match(await text('missing'),/No result/);
      }else{
        assert.equal(await page.isVisible('#empty'),true);
      }
      await page.selectOption('#scope','changed');
      const changed=data.functions.filter(g=>new Set(g.reads.map(r=>r.typeck)).size>1).length;
      if(changed)assert.equal(await page.locator('#rows tbody tr').count(),Math.min(changed,12));
      else assert.equal(await page.isVisible('#empty'),true);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
      if(width===1440){
        const downloaded=page.waitForEvent('download');
        await page.click('#download');
        const file=await downloaded;
        assert.equal(file.suggestedFilename(),'branchline-owners.json');
        assert.deepEqual(JSON.parse(fs.readFileSync(await file.path(),'utf8')),data);
      }
    }
    assert.deepEqual(issues,[]);
    console.log('Verified a real library trace at desktop, tablet and phone widths.');
  }finally{
    if(browser)await browser.close();
    server.close();
  }
}
test().catch(e=>{console.error(e);process.exitCode=1});
