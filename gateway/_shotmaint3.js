const { chromium } = require('playwright');
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 const p=await b.newPage({viewport:{width:390,height:844},deviceScaleFactor:2});
 await p.goto('http://127.0.0.1:8098/',{waitUntil:'networkidle'});
 await p.click('nav button[data-tab="maint"]');await p.waitForTimeout(700);
 await p.locator('#maintList .dsf-card').first().click();await p.waitForTimeout(400);
 console.log((await p.$eval('#modalBody',e=>e.innerText)).slice(0,300));
 await p.screenshot({path:'<home>/bin/qwen4api/shot_maint_modal2.png'});
 await b.close();
})().catch(e=>{console.error(e);process.exit(1)});
