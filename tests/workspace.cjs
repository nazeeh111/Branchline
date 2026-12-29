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
   assert.deepEqual(errors,[]);
   console.log('Workspace version changes, quoted replay commands and incomplete rows verified at three widths.');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
