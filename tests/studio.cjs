const {chromium}=require('../build/node_modules/playwright-core');
const assert=require('node:assert/strict'),fs=require('fs');
(async()=>{
 const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-gpu']});
 try{
 const p=await browser.newPage({viewport:{width:1440,height:880}}),errors=[];
 p.on('pageerror',e=>errors.push(String(e)));
 await p.goto(process.argv[2]);
 const wait=i=>p.waitForFunction(i=>document.querySelector('canvas').dataset.channel===String(i),i,{timeout:16000});
 const id=async()=>Number(await p.locator('canvas').getAttribute('data-frame'));
 await wait(0);let first=await id();
 await p.waitForFunction(n=>Number(document.querySelector('canvas').dataset.frame)>n,first);
 await p.locator('#pause').click();
 const paused=await id();
 await p.screenshot({path:'output/live/web.png'});
 const bytes=()=>p.evaluate(()=>document.querySelector('canvas').toDataURL());
 const snapshot=await bytes();
 for(let i=1;i<=24;i++){
    await p.locator('.choice').nth(i).click({timeout:2000});await wait(i);
    assert.equal(await id(),paused)
 }
 await p.keyboard.press('0');await wait(0);
 assert.equal(await bytes(),snapshot);
 let r=await p.locator('canvas').boundingBox();
 await p.mouse.click(r.x+r.width*.875,r.y+r.height*.125);await wait(17);
 await p.locator('#pause').click();
 await p.waitForFunction(n=>Number(document.querySelector('canvas').dataset.frame)>n,paused);
 assert.deepEqual(errors,[]);
 fs.writeFileSync('output/live/web.json',JSON.stringify({first,paused,last:await id(),channels:24,errors}));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
