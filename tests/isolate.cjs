'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright-core');

async function main() {
  const [folder,out]=process.argv.slice(2).map(p=>path.resolve(p));
  const file = name => pathToFileURL(path.join(folder,name,'index.html')).href;
  fs.mkdirSync(out,{recursive:true});
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const errors=[];
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(12000);
    page.on('pageerror', e=>errors.push(e.message));
    page.on('request', r=>{if(!/^(file|data):/.test(r.url()))errors.push('external request');});
    await page.addInitScript(()=>{
      Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
        writeText:async text=>{if(window.deny)throw new Error('clipboard disabled');window.copied=text;}
      }});
    });
    const verdict=()=>page.locator('#verdict').textContent();
    const checkLayout=async name=>{
      await page.evaluate(()=>document.fonts.ready);
      const size=await page.evaluate(()=>({
        extent:document.documentElement.scrollWidth,view:window.innerWidth,
        clipped:Array.from(document.querySelectorAll('button,main,section,.file,.chip,.summary,pre,h1')).filter(
          el=>el.scrollWidth>el.clientWidth+2 && el.getBoundingClientRect().height>0
        ).map(el=>el.id || el.className || el.tagName)
      }));
      assert.ok(size.extent<=size.view, name+' horizontal overflow '+JSON.stringify(size));
      assert.deepEqual(size.clipped,[],name+' clipped '+size.clipped.join(','));
    };
    for(const width of [1440,768,390,320]) {
      await page.setViewportSize({width,height:1000});
      await page.goto(file('dispatch'));
      assert.equal(await verdict(),'Failed');
      assert.match(await page.locator('#overview').textContent(),/baseline and full proposal both pass/);
      assert.equal(await page.locator('#files input:checked').count(),2);
      assert.equal(await page.locator('#worlds .line').count(),4);
      assert.equal(await page.locator('#profile').inputValue(),'3');
      assert.ok(await page.locator('#project').isVisible());
      await checkLayout('dispatch '+width);
      await page.screenshot({path:path.join(out,'dispatch-'+width+'.png'),fullPage:true});
      await page.locator('#copy').click();
      await page.waitForFunction(()=>Boolean(window.copied));
      assert.equal(await page.evaluate(()=>window.copied),await page.locator('#command').textContent());
      await page.evaluate(()=>{window.deny=true;});
      await page.locator('#copy').click();
      await page.waitForFunction(()=>document.getElementById('feedback').textContent.includes('selected'));
      await page.locator('#all').click();
      assert.equal(await verdict(),'Passed');
      assert.ok(!await page.locator('#project').isVisible());
      await page.locator('#neighbors button').first().click();
      assert.equal(await verdict(),'Failed');
      await page.getByRole('checkbox',{name:'src/rescue.rs'}).check();
      assert.equal(await verdict(),'Passed');
      await page.locator('#worlds button').nth(1).click();
      assert.equal(await verdict(),'Failed');
      assert.equal(await page.locator('#sets .choice').count(),3);
      for(const i of [1,2]) {
        await page.locator('#sets .choice').nth(i).click();
        assert.equal(await verdict(),'Passed');
        assert.equal(await page.locator('#files input:checked').count(),2);
      }
      await page.locator('#base').click();
      assert.equal(await page.locator('#files input:checked').count(),0);
      await page.locator('#cause').click();
      assert.equal(await verdict(),'Failed');
      await page.locator('#proof summary').click();
      assert.match(await page.locator('#coverageNote').textContent(),/Every selection/);
      await checkLayout('controls '+width);
      await page.goto(file('budget'));
      assert.ok(await page.locator('#problem').isVisible());
      await page.locator('#base').click();
      await page.locator('#files input').first().check();
      assert.equal(await verdict(),'Unresolved');
      await checkLayout('unresolved '+width);
      await page.goto(file('lookup'));
      await page.locator('#all').click();
      assert.equal(await verdict(),'Unresolved');
      await page.locator('#cause').click();
      assert.equal(await verdict(),'Failed');
      assert.match(await page.locator('#reading').textContent(),/E0308/);
      await checkLayout('binary '+width);
      await page.goto(file('joint'));
      assert.equal(await page.locator('#rollbacks a').count(),1);
      await page.locator('#rollbacks button').first().click();
      assert.equal(await verdict(),'Passed');
      assert.deepEqual(await page.locator('#worlds button span:nth-child(3)').allTextContents(),['Passed','Passed']);
      await checkLayout('joint '+width);
      await page.goto(file('hunks'));
      assert.equal(await page.locator('#toggles article').count(),1);
      assert.equal(await verdict(),'Failed');
      assert.ok(await page.locator('#project').isVisible());
      assert.match(await page.locator('#toggles').textContent(),/16 selections/);
      await page.locator('#toggles button').first().click();
      assert.equal(await verdict(),'Passed');
      await page.locator('#toggles button').last().click();
      assert.equal(await verdict(),'Failed');
      const href=await page.locator('#rollbacks a').getAttribute('href');
      assert.equal(decodeURIComponent(href.split(',')[1]),fs.readFileSync(path.join(folder,'hunks','rollback-1.patch'),'utf8'));
      await page.locator('#rollbacks summary').click();
      await checkLayout('historical '+width);
      await page.screenshot({path:path.join(out,'arrayvec-'+width+'.png'),fullPage:true});
      await page.locator('#rollbacks button').first().click();
      assert.equal(await verdict(),'Passed');
      await page.goto(file('items'));
      assert.match(await page.locator('#decision').textContent(),/impl AsRef<Path>/);
      assert.equal(await verdict(),'Failed');
      await page.locator('#decision button').first().click();
      assert.equal(await verdict(),'Passed');
      await page.locator('#decision button').last().click();
      assert.equal(await verdict(),'Failed');
      await page.locator('#decision a').click();
      assert.ok(page.url().endsWith('#release'));
      assert.equal(await page.locator('#rollbacks a').count(),1);
      assert.ok(await page.locator('#project').isVisible());
      await checkLayout('declaration '+width);
      await page.screenshot({path:path.join(out,'items-'+width+'.png'),fullPage:true});
      await page.goto(file('scripted'));
      assert.match(await page.locator('#problem').textContent(),/Build scripts allowed/);
      assert.equal(await verdict(),'Failed');
      await page.locator('#all').click();
      assert.equal(await verdict(),'Passed');
      await checkLayout('build script '+width);
      await page.goto(file('wide'));
      await checkLayout('wide '+width);
      assert.equal(await page.locator('#files input').count(),145);
      assert.equal(await page.locator('#summary .big').getAttribute('title'),(1n<<145n).toLocaleString('en-US'));
      await page.locator('#find').fill('unused-141');
      assert.equal(await page.locator('#files label:visible').count(),1);
      await page.locator('#files input:visible').check();
      assert.equal(await verdict(),'Failed');
      assert.match(await page.locator('#reading').textContent(),/Inferred/);
      await page.locator('#neighbors button').first().click();
      assert.equal(await verdict(),'Passed');
      await page.locator('#proof summary').click();
      await checkLayout('wide evidence '+width);
      if(width===390) await page.screenshot({path:path.join(out,'wide-mobile.png'),fullPage:true});
      console.log(width,'px · dispatch, missing module, budget and 145 files verified');
    }
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
