// CI uses a fresh, anonymous Chromium process on a GitHub-hosted runner.
// Only the public example and the checked-in Linux controls are served.
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const assert = require('node:assert/strict');
const { chromium } = require('playwright-core');

async function test() {
  const root = process.argv[2];
  const artifacts = process.argv[3];
  fs.mkdirSync(artifacts,{recursive:true});
  const files = new Map(['report','arrayvec','unknown','migration','repair','queries'].filter(n=>fs.existsSync(path.join(root,n+'.html')))
      .map(n=>['/'+n,fs.readFileSync(path.join(root,n+'.html'))]));
  const server=http.createServer((req,res)=>{
    if (!files.has(req.url)) return res.writeHead(404).end();
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(files.get(req.url));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const url='http://127.0.0.1:'+server.address().port;
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage();
    const issues=[];
    page.on('pageerror',err=>issues.push(err.message));
    page.on('request',req=>{if(!req.url().startsWith(url+'/')&&!req.url().startsWith('data:'))issues.push('external request');});
    for(const width of [1440,768,390]) {
      await page.setViewportSize({width,height:900});
      await page.goto(url+'/arrayvec');
      const label=id=>page.locator('#'+id).textContent();
      assert.equal(await label('status'),'Regressed');
      assert.equal(await page.locator('#across').isVisible(),false);
      assert.equal(await page.locator('#grid [data-state=regressed]').count(),64);
      assert.equal(await page.locator('#grid button').count(),256);
      assert.match(await label('details'),/E0282/);
      await page.evaluate(()=>document.fonts.ready);
      const metrics=await page.evaluate(()=>({
        width:document.documentElement.scrollWidth,
        viewport:innerWidth,
        loaded:[...document.fonts].some(f=>f.family.includes('DM Sans') && f.status==='loaded'),
        overflow:Array.from(document.querySelectorAll('main section, main .panel, header, .count, .title')).filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.id||e.className)
      }));
      console.log('Report layout',metrics);
      assert.equal(metrics.loaded,true);
      assert.equal(metrics.width,metrics.viewport);
      assert.deepEqual(metrics.overflow,[]);
      await page.screenshot({path:path.join(artifacts,'arrayvec-'+width+'.png'),fullPage:true});
      await page.getByRole('button',{name:'Nearest pass'}).click();
      assert.equal(await label('status'),'Retained');
      assert.equal(await page.locator('#features input:checked').count(),1);
      await page.getByRole('button',{name:'Smallest break'}).click();
      await page.getByRole('checkbox',{name:'std',exact:true}).uncheck();
      assert.equal(await label('status'),'Retained');
      await page.getByRole('checkbox',{name:'std',exact:true}).check();
      assert.equal(await label('status'),'Regressed');
      await page.locator('#grid button').first().click();
      assert.equal(await label('status'),'Retained');
      await page.keyboard.press('ArrowRight');
      assert.equal(await page.locator('#grid button[aria-pressed=true]').count(),1);
      await page.goto(url+'/report');
      assert.equal(await page.locator('#grid [data-state=outside]').count(),8);
      assert.equal(await page.locator('#grid [data-state=regressed]').count(),3);
      assert.equal(await page.locator('#alternatives button').count(),2);
      assert.match(await label('acrossSummary'),/1 of 2/);
      const checked=async()=>page.locator('#features label:has(input:checked)').allTextContents();
      const features=await checked();
      assert.deepEqual(features,['compact','metrics']);
      await page.locator('#alternatives button').last().click();
      assert.equal(await label('status'),'Retained');
      assert.deepEqual(await checked(),features);
      await page.locator('#alternatives button').first().click();
      assert.equal(await label('status'),'Regressed');
      assert.deepEqual(await checked(),features);
      if(width===1440) {
        await page.getByRole('button',{name:/preserve.*recorder/}).click();
      } else {
        await page.locator('#picker').selectOption('2');
      }
      assert.equal(await label('status'),'Retained');
      assert.equal(await page.locator('#grid [data-state=regressed]').count(),0);
      if(files.has('/repair')) {
        await page.goto(url+'/repair');
        assert.equal(await label('status'),'Regressed');
        assert.match(await label('details'),/DisplayLevel::level\(&sensor\)/);
        assert.match(await label('details'),/repair\.patch/);
        assert.match(await label('details'),/Internal calls/);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        await page.getByRole('checkbox',{name:'panel',exact:true}).uncheck();
        assert.equal(await label('status'),'Retained');
        assert.doesNotMatch(await label('details'),/repair\.patch/);
      }
      await page.goto(url+'/queries');
      await page.evaluate(()=>document.fonts.ready);
      assert.equal(await page.locator('#matrix td button').count(),29);
      assert.equal(await page.locator('#matrix .loaded').count(),3);
      assert.equal(await page.locator('#matrix .again').count(),12);
      assert.equal(await label('nodeIndex'),'Node 296');
      assert.equal(await label('nodeName'),'receive');
      assert.equal(await label('result'),'Disk load');
      assert.equal(await page.locator('#users code').count(),2);
      assert.deepEqual(await page.locator('#users code').allTextContents(),['(!compact && live)','(!compact && live)']);
      assert.equal(await page.locator('#deps button').count(),28);
      assert.equal(await page.locator('#callers button').count(),3);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      const overflow=await page.evaluate(()=>Array.from(document.querySelectorAll(
        'header, main, section, .title, .head, .body, #neighbors, #users, .node-rail, #focus, #result'
      )).filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.id||e.className));
      assert.deepEqual(overflow,[], "Offending elements at "+width+"px "+JSON.stringify(overflow));
      await page.screenshot({path:path.join(artifacts,'queries-'+width+'.png'),fullPage:true});
      await page.locator('#parent button').click();
      assert.match(await label('sub'),/^Run 0 /);
      assert.equal(await label('result'),'Computed');
      await page.getByRole('button',{name:'Back',exact:true}).click();
      assert.match(await label('sub'),/^Run 2 /);
      await page.getByRole('button',{name:'Borrow check',exact:true}).click();
      assert.equal(await label('kind'),'mir_borrowck');
      assert.match(await label('reason'),/ran once/);
      await page.locator('#filter').fill('#296');
      await page.locator('#matches button').click();
      assert.equal(await label('kind'),'typeck');
      await page.locator('#deps button').first().click();
      assert.equal(await label('nodeIndex'),'Node 3');
      assert.match(await label('reason'),/No provider counter/);
      await page.locator('#back').click();
      assert.equal(await label('nodeIndex'),'Node 296');
      await page.locator('#matrix [data-run="1"][data-item="0"]').click();
      assert.equal(await label('nodeName'),'read-slot');
      assert.match(await label('sub'),/compact/);
      await page.locator('#reset').click();
      assert.equal(await label('result'),'Disk load');
      await page.goto(url+'/unknown');
      assert.equal(await label('status'),'Unresolved');
      assert.match(await label('details'),/budget/);
    }
    assert.deepEqual(issues,[]);
  } finally {
    if(browser)await browser.close();
    server.close();
  }
}

test().catch(error=>{
  console.error(error);
  if(process.env.GITHUB_ACTIONS==='true')console.error('::error title=Report test::'+String(error.stack).slice(0,1400).replace(/\n/g,' '));
  process.exitCode=1;
});
