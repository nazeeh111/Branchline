'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL, fileURLToPath} = require('node:url');
const {chromium} = require('playwright-core');

async function main() {
  const [root,out]=process.argv.slice(2).map(a=>path.resolve(a));
  fs.mkdirSync(out,{recursive:true});
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const errors=[];
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(25000);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{if(!/^(file|data):/.test(r.url())) errors.push('unexpected network request');});
    const index=pathToFileURL(path.join(root,'index.html')).href;
    const layout=async title=>{
      await page.evaluate(()=>document.fonts.ready);
      const failures=await page.evaluate(()=>Array.from(
        document.querySelectorAll('html,body,section,h1,h2,.entry,button,pre,.file,.chip,.result')
      ).filter(e=>e.getBoundingClientRect().height>0 && e.scrollWidth>e.clientWidth+2)
        .map(el=>el.id||el.className||el.tagName));
      assert.deepEqual(failures,[],title);
    };
    for(const width of [1440,768,390,320]) {
      await page.setViewportSize({width,height:1050});
      await page.goto(index);
      assert.equal(await page.locator('.entry').count(),9);
      assert.ok(await page.locator('.error').isVisible());
      assert.ok(!await page.locator('.ok').isVisible());
      await page.locator('label[for=without]').click();
      assert.ok(await page.locator('.ok').isVisible());
      await page.locator('label[for=with]').click();
      await layout('index '+width);
      await page.screenshot({path:path.join(out,'gallery-'+width+'.png'),fullPage:true});
      for(const href of await page.locator('.entry').evaluateAll(es=>es.map(e=>e.href))) {
        const base=path.dirname(fileURLToPath(href));
        assert.equal(path.dirname(path.dirname(base)),root);
        const d=JSON.parse(fs.readFileSync(path.join(base,'report.json'),'utf8'));
        await page.goto(href);
        assert.equal(await page.locator('#title').textContent(),d.package);
        assert.equal(await page.locator('#verdict').textContent(),'Failed');
        assert.ok(await page.locator('#project').isVisible(),href);
        for(const side of ['before','break']) {
          const file=d.projects[0].directory+'/'+side+'/client/Cargo.toml';
          assert.ok((await page.locator('#command').textContent()).includes(file));
          assert.ok(fs.statSync(path.join(base,file)).isFile());
        }
        if(d.units==='items') {
          assert.ok(await page.locator('#decision').isVisible());
          await page.locator('#decision button').first().click();
          assert.equal(await page.locator('#verdict').textContent(),'Passed');
          await page.locator('#decision button').last().click();
          assert.equal(await page.locator('#verdict').textContent(),'Failed');
        }
        const patches=page.locator('#rollbacks a');
        assert.equal(await patches.count(),d.patches.length);
        if(d.patches.length) {
          const url=await patches.first().getAttribute('href');
          assert.equal(decodeURIComponent(url.slice(url.indexOf(',')+1)),fs.readFileSync(path.join(base,'rollback-1.patch'),'utf8'));
          await page.locator('#rollbacks summary').first().click();
        }
        if(href.includes('/bounded/bytes/')) {
          await page.locator('#find').fill('MaybeUninit');
          assert.ok(await page.locator('#files label:visible').count()>0);
          await page.screenshot({path:path.join(out,'guided-bytes-'+width+'.png'),fullPage:true});
        }
        await layout(href+' '+width);
      }
      console.log(width,'px · all 9 examples and links verified');
    }
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
