'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {pathToFileURL,fileURLToPath}=require('node:url');
const {chromium}=require('playwright-core');

async function main(){
  const [root,out,migrations]=process.argv.slice(2).map(a=>path.resolve(a));
  fs.mkdirSync(out,{recursive:true});
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const errors=[];
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(90000);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{if(!/^(file|data):/.test(r.url()))errors.push('unexpected network request');});
    const show=async(name,width,base=root)=>{
      const dir=path.join(base,name);
      await page.setViewportSize({width,height:1060});
      await page.goto(pathToFileURL(path.join(dir,'index.html')).href);
      await page.evaluate(()=>document.fonts.ready);
      for(const link of await page.locator('a:visible').evaluateAll(a=>a.map(v=>v.href))){
        const dest=fileURLToPath(link);
        assert.ok(dest.startsWith(dir+path.sep)&&fs.existsSync(dest),dest);
      }
    };
    const check=async width=>{
      assert.deepEqual(await page.evaluate(()=>Array.from(
        document.querySelectorAll('body,header,main,section,h1,h2,article,button,pre,code,.row')
      ).filter(e=>e.clientWidth>0&&e.scrollWidth>e.clientWidth+2)
        .map(e=>e.id||e.className||e.tagName)),[],'overflow at '+width);
    };
    for(const width of [1440,768,390,320]){
      await show('joint',width);
      assert.match(await page.locator('#minimality').innerText(),/Every strict subset/);
      assert.equal(await page.locator('#results article').count(),5);
      assert.ok(await page.locator('#download').isVisible());
      await page.getByRole('button',{name:'Regressions · 3'}).click();
      assert.equal(await page.locator('#results article').count(),3);
      await page.locator('article details summary').first().click();
      assert.match(await page.locator('article details pre').first().innerText(),/telemetry::/);
      await check(width);
      await page.screenshot({path:path.join(out,'preflight-'+width+'.png'),fullPage:true});
      await page.locator('#explore summary').click();
      await page.locator('#attempts article').first().waitFor();
      assert.equal(await page.locator('#attempts article').count(),3);
      await page.locator('#diff summary').click();
      assert.match(await page.locator('#diff pre').innerText(),/channel/);
      await check(width);
      await show('veto',width);
      assert.equal(await page.locator('#alternatives article').count(),2);
      assert.match(await page.locator('#tradeoffTitle').innerText(),/Minimal group/);
      assert.ok(!await page.locator('#download').isVisible());
      await check(width);
      await page.screenshot({path:path.join(out,'conflict-'+width+'.png'),fullPage:true});
    }
    await show('absent',390);
    assert.match(await page.locator('#title').innerText(),/incomplete/);
    assert.ok(!await page.locator('#proposal').isVisible());
    await check(390);
    await show('limited',390);
    assert.match(await page.locator('#minimality').innerText(),/unresolved/);
    await show('preserved',390);
    assert.match(await page.locator('#title').innerText(),/No regression/);
    if(migrations){
      for(const width of [1440,390,320]){
        await show('clients',width,migrations);
        assert.equal(await page.locator('#clientPatches a').count(),1);
        await page.locator('#clientPatches summary').click();
        assert.match(await page.locator('#clientPatches pre').innerText(),/wire::Entry/);
        await check(width);
        await page.screenshot({path:path.join(out,'migration-'+width+'.png'),fullPage:true});
      }
      await show('blocked',390,migrations);
      assert.equal(await page.locator('#clientPatches a').count(),0);
    }
    assert.deepEqual(errors,[]);
    console.log('Verified rollback, retained, unresolved and incompatible project reports at four widths');
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
