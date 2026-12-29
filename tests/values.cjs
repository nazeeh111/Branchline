// GitHub-hosted, local-only checks using fresh instrumented workspaces.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const http=require('node:http');
const path=require('node:path');
const {chromium}=require('playwright-core');

async function check() {
  const folder=process.argv[2];
  const inputs=new Map(['typed-pulse','typed-once_cell','pulse/family'].map(dir=>
    ['/'+dir,fs.readFileSync(path.join(folder,dir,'queries.html'))]));
  const server=http.createServer((req,res)=>{
    if(!inputs.has(req.url))return res.writeHead(404).end();
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(inputs.get(req.url));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base='http://127.0.0.1:'+server.address().port;
  const issues=[];
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage();
    const text=id=>page.locator('#'+id).textContent();
    page.on('pageerror',e=>issues.push(e.message));
    page.on('request',r=>{if(!r.url().startsWith(base+'/')&&!r.url().startsWith('data:'))issues.push('external request');});
    for(const width of [1440,768,390]) {
      await page.setViewportSize({width,height:900});
      await page.goto(base+'/typed-pulse');
      assert.equal(await page.locator('#outcomes').isVisible(),true);
      assert.match(await text('outcomesSub'),/2 fingerprints .*24 of 24/);
      assert.deepEqual((await page.locator('.result-key strong').allTextContents()).sort(),['20 builds','4 builds']);
      await page.locator('.bucket').filter({hasText:/^4 builds/}).locator('.jumps button').first().click();
      assert.match(await text('sub'),/narrow.*compact/);
      assert.equal(await page.locator('.current .result-key strong').textContent(),'4 builds');
      assert.equal(await page.locator('.current .member').count(),2);
      assert.equal(await page.locator('.current .jumps [aria-pressed=true]').count(),2);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      const overflow=await page.evaluate(()=>[...document.querySelectorAll('#outcomes,.bucket,.member,.result-key,.jumps')]
        .filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>n.className||n.id));
      assert.deepEqual(overflow,[]);
      await page.getByRole('button',{name:'Borrow check',exact:true}).click();
      assert.match(await text('outcomesTitle'),/^Borrow-check/);
      assert.match(await text('outcomesSub'),/1 fingerprint .*24 of 24/);
      await page.locator('#deps button').first().click();
      assert.equal(await page.locator('#outcomes').isVisible(),false);
      await page.goto(base+'/typed-once_cell');
      assert.match(await text('outcomesSub'),/2 fingerprints .*4 of 4/);
      await page.goto(base+'/pulse/family');
      assert.match(await text('gaps'),/3 without a recorded result/);
      assert.match(await text('gaps'),/recorder.*narrow/);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      console.log('Checked result classes, missing guards and provider selection at',width);
    }
    assert.deepEqual(issues,[]);
  } finally {
    if(browser) await browser.close();
    server.close();
  }
}
check().catch(error=>{
  console.error(error);
  if(process.env.GITHUB_ACTIONS==='true')console.error('::error title=Query result test::'+String(error.stack).slice(0,1600).replace(/\n/g,' '));
  process.exitCode=1;
});
