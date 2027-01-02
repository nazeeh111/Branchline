"use strict";
const {chromium}=require("playwright-core");
const path=require("node:path");
const fs=require("node:fs");
const {pathToFileURL}=require("node:url");
const assert=require("node:assert/strict");

async function test(){
    const out=path.resolve(process.argv[2]);
    fs.mkdirSync(out,{recursive:true});
    const browser=await chromium.launch({channel:"chrome",headless:true});
    try {
        const page=await browser.newPage({viewport:{width:1320,height:940}});
        const errors=[];
        page.on("pageerror",e=>errors.push(e.message));
        page.on("request",r=>{if(!r.url().startsWith("file:"))errors.push(r.url())});
        await page.goto(pathToFileURL(path.resolve(__dirname,"../evaluation/isolate/ordering.html")).href);
        assert.equal(await page.locator("#matrix button").count(),25);
        assert.equal(await page.innerText("#pair"),"1.0.0+a vs 1.0.0+b");
        assert.equal(await page.innerText("#old b"),"Less");
        assert.equal(await page.innerText("#new b"),"Equal");
        await page.focus("#matrix [aria-pressed=true]");
        await page.keyboard.press("ArrowRight");
        assert.equal(await page.innerText("#pair"),"1.0.0+a vs 1.0.0-rc.1");
        await page.keyboard.press("ArrowLeft");
        await page.evaluate(()=>document.activeElement.blur());
        for(const width of [1320,900,390,320]){
            await page.setViewportSize({width,height:940});
            const overflow=await page.evaluate(()=>Array.from(document.querySelectorAll("body,.wrap,section,.grid,button,div,code,.pair,h2"))
                .filter(b=>b.clientWidth && b.scrollWidth>b.clientWidth+1).map(b=>b.id||b.className||b.tagName));
            assert.deepEqual(overflow,[],"overflow at "+width+": "+overflow.join());
            if(width===1320||width===390)await page.screenshot({path:path.join(out,"ordering-"+width+".png"),fullPage:true});
        }
        const points=await page.evaluate(()=>{
            const hits=[];
            for(let flag=1;flag>=0;flag--){
                if(!flag)document.querySelector("#feature").click();
                for(const button of document.querySelectorAll("[data-step]")){
                    button.click();
                    const cells=[...document.querySelectorAll("#matrix button")];
                    const count=cells.filter(c=>c.className==="hot").length;
                    const changed=flag&&["original","reversed","restored"].includes(button.dataset.step);
                    if(count!==(changed?6:0))throw Error("bad intervention");
                    for(const cell of cells){
                        cell.click();
                        const old=document.querySelector("#old b").textContent;
                        const after=document.querySelector("#new b").textContent;
                        if((old!==after)!==cell.classList.contains("hot"))throw Error("wrong pair");
                        if(document.querySelector("#new code").textContent.startsWith("semver")!==Boolean(changed))throw Error("wrong item");
                        hits.push(old+" "+after);
                    }
                    if(count){
                        document.querySelector("#jump").click();
                        if(!document.querySelector("#matrix button.hot[aria-pressed=true]"))throw Error("jump");
                    }
                }
            }
            return hits.length;
        });
        assert.equal(points,250);
        assert.deepEqual(errors,[]);
        console.log("Verified keyboard selection, 250 cell states, both feature requests, five interventions and four viewport widths.");
    } finally { await browser.close(); }
}
test().catch(e=>{console.error(e);process.exitCode=1});
