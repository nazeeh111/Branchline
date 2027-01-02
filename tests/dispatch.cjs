'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {pathToFileURL,fileURLToPath}=require('node:url');
const {chromium}=require('playwright-core');

async function main(){
  const [root,out]=process.argv.slice(2).map(a=>path.resolve(a));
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
        document.querySelectorAll('body,header,main,section,h1,h2,article,button,pre,code,.row,.compare,.compare div,select')
      ).filter(e=>e.clientWidth>0&&e.scrollWidth>e.clientWidth+2)
        .map(e=>e.id||e.className||e.tagName)),[],'overflow at '+width);
    };
    const widths=process.env.TEST_WIDTH ? [Number(process.env.TEST_WIDTH)] : [1440,768,390,320];
    for (const width of widths){
      await show('semver',width);
      await check(width);
      assert.match(await page.locator('#findings').innerText(), /metadata/);
      assert.match(await page.locator('#findings').innerText(), /Priority::cmp_precedence/);
      await page.locator('#repairs summary').click();
      assert.match(await page.locator('#repairs pre').innerText(), /Priority::cmp_precedence\(&a/);
      await page.locator('#filters button').last().click();
      assert.equal(await page.locator('#ledger details').count(),2);
      await page.locator('#ledger summary').first().click();
      await check(width);
      if (width===1440 || width===390) {
        await page.evaluate(()=>window.scrollTo(0,0));
        await page.screenshot({path:path.join(out,'semver-'+width+'.png')});
      }
      await show('multi',width);
      assert.match(await page.locator('#optimal').innerText(), /2 client settings.*6 of 6/);
      await page.locator('#next').click();
      assert.equal(await page.locator('#counter').innerText(),'2 of 4');
      await page.locator('#prev').click();
      await page.selectOption('#release','3');
      assert.equal(await page.locator('#counter').innerText(),'1 of 2');
      await page.locator('#lookup > summary').click();
      await page.locator('#matrix summary').last().click();
      assert.equal(await page.locator('#matrix .compare:visible').count(),1);
      await check(width);
      if (width===390) {
        await page.evaluate(()=>window.scrollTo(0,0));
        await page.screenshot({path:path.join(out,'multi-'+width+'.png')});
      }
    }
    assert.deepEqual(errors,[]);
    console.log('Verified offline reports, pair comparisons, patches and filters at widths',widths);
  } finally { await browser.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
