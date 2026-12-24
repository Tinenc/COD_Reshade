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
 await p.waitForFunction(n=>Number(document.querySelector('canvas').dataset.frame)>n,first,{timeout:16000});
 await p.locator('#pause').click();
 const paused=await id();
 const bytes=()=>p.evaluate(()=>document.querySelector('canvas').toDataURL());
 const snapshot=await bytes();
 for(let i=1;i<=24;i++){
    await p.locator('.choice').nth(i).click({timeout:2000});await wait(i);
    assert.equal(await id(),paused)
 }
 await p.keyboard.press('0');await wait(0);
 const returned=await bytes();
 if(returned!==snapshot){
   const dbg=process.env.COD_OUT||'output/cod_hq_live';fs.mkdirSync(dbg,{recursive:true});
   fs.writeFileSync(dbg+'/web_paused.png',Buffer.from(snapshot.split(',')[1],'base64'));
   fs.writeFileSync(dbg+'/web_return.png',Buffer.from(returned.split(',')[1],'base64'));
   console.log('PAUSE MISMATCH paused',paused,'now',await id(),'channel',await p.locator('canvas').getAttribute('data-channel'));
 }
 assert.equal(returned,snapshot);
 // overview cell click: top-right -> channel 17
 let r=await p.locator('canvas').boundingBox();
 await p.mouse.click(r.x+r.width*.875,r.y+r.height*.125);await wait(17);
 await p.keyboard.press('0');await wait(0);
 await p.screenshot({path:(process.env.COD_OUT||'output/cod_hq_live')+'/web.png'});
 await p.locator('#pause').click();
 await p.waitForFunction(n=>Number(document.querySelector('canvas').dataset.frame)>n,paused,{timeout:16000});
 const st=await p.textContent('#state');
 assert.match(st,/实时|暂停/);
 assert.deepEqual(errors,[]);
 const out=process.env.COD_OUT||'output/cod_hq_live';fs.mkdirSync(out,{recursive:true});fs.writeFileSync(out+'/web.json',JSON.stringify({first,paused,last:await id(),channels:24,state:st,errors}));
 console.log('COD WEB TEST PASS',first,paused,await id(),st);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
