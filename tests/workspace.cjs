'use strict';
const {chromium}=require('playwright-core');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
   const page=await browser.newPage();
   const errors=[];
   page.on('pageerror',e=>errors.push(e.message));
   for(const width of [1320,768,390]){
     await page.setViewportSize({width,height:920});
     for(const name of ['full','partial','unresolved']){
       await page.goto(pathToFileURL(path.resolve(process.argv[2],name+'.html')).href);
       await page.evaluate(()=>document.fonts.ready);
       const data=await page.evaluate(()=>JSON.parse(document.getElementById('data').textContent));
       if(name==='unresolved'){
         assert(await page.isVisible('#unavailable'));
         assert(await page.isHidden('#dashboard'));
       }else{
         assert.equal(await page.textContent('#status'),'Failed');
         assert.equal(await page.textContent('#command'),data.trials[1].command);
         await page.locator('[data-axis="0"][data-side="0"]').click();
         if(name==='partial'){
           assert.equal(await page.textContent('#status'),'Unresolved');
           assert(await page.isHidden('#project'));
         }else{
           await page.getByRole('button',{name:'Revert omega',exact:true}).click();
           assert.equal(await page.textContent('#status'),'Passed');
           assert.equal(await page.textContent('#command'),data.trials.find(r=>r.mask===7).command);
           assert.equal(await page.locator('a[href="isolated/index.html"]').count(),1);
         }
       }
       assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
     }
   }
   for(const width of [1320,768,390]){
     await page.setViewportSize({width,height:920});
     for(const mode of ['local','registry','conflict','interior']){
       const root=path.resolve(process.argv[2],mode);
       await page.goto(pathToFileURL(path.join(root,'index.html')).href);
       await page.evaluate(()=>document.fonts.ready);
       const proof=await page.evaluate(()=>JSON.parse(document.getElementById('data').textContent).patch);
       assert(await page.isVisible('#proposal'));
       if(mode==='local'||mode==='registry'){
         assert.equal(await page.textContent('#status'),'Failed');
         assert.equal(await page.textContent('#proposalStatus'),'Verified on full update');
         await page.locator('#review summary').click();
         assert.equal(await page.textContent('#diff'),require('node:fs').readFileSync(path.join(root,'workspace.patch'),'utf8'));
         assert.equal(await page.locator('#review a').getAttribute('href'),'workspace.patch');
         assert.equal(await page.locator('#declarations li').count(),mode==='local'?2:1);
         await page.locator('#afterEdit').click();
         assert.equal(await page.textContent('#status'),'Passed');
         assert.equal(await page.textContent('#command'),proof.validation.trials.find(r=>r.mask===1).command);
         await page.locator('#filter').selectOption('fail');
         assert.equal(await page.locator('.verdictPair').count(),0);
         await page.locator('#beforeEdit').click();
         assert.equal(await page.locator('.verdictPair').count(),1);
         assert.equal(await page.textContent('#status'),'Failed');
       }else if(mode==='interior'){
         assert.equal(await page.textContent('#proposalTitle'),'Patch withheld');
         await page.locator('#exceptions button').first().click();
         assert.equal(await page.textContent('#status'),'Failed');
         assert(await page.isHidden('#project'));
         assert(await page.isHidden('#review'));
         assert((await page.textContent('#reading')).includes('previously passing'));
         await page.locator('#beforeEdit').click();
         assert.equal(await page.textContent('#status'),'Passed');
       }else{
         assert(await page.isHidden('#viewMode'));
         await page.locator('#proposal > details > summary').click();
         assert((await page.textContent('#proposal')).includes('assistant'));
       }
       assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
     }
   }
   await page.goto(pathToFileURL(path.resolve(process.argv[2],'high.html')).href);
   assert.equal(await page.textContent('#status'),'Failed');
   const high=(1n<<54n)-1n;
   assert((await page.textContent('#command')).includes('cases/'+high.toString(16)+'/Cargo.lock'));
   await page.locator('#exceptions button').first().click();
   assert.equal(await page.textContent('#status'),'Failed');
   assert(await page.isHidden('#project'));
   assert.equal(await page.locator('[data-axis="0"][data-side="0"]').getAttribute('aria-pressed'),'true');
   await page.locator('#beforeEdit').click();
   assert.equal(await page.textContent('#status'),'Passed');
   assert((await page.textContent('#command')).includes('cases/'+(high-1n).toString(16)+'/Cargo.lock'));
   assert.deepEqual(errors,[]);
   console.log('Version changes, quoted commands, partial rows, verified diffs and withheld edits checked at three widths.');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
