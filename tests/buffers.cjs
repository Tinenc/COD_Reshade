const {chromium}=require('../build/node_modules/playwright-core');
const assert=require('node:assert/strict'), fs=require('node:fs'),crypto=require('node:crypto');
const {pathToFileURL}=require('node:url');
const dir='C:/Program Files (x86)/Steam/steamapps/common/Call of Duty HQ/COD_BufferLab_2094';
const base='output/buffers/';
const m=JSON.parse(fs.readFileSync(base+'manifest.json'));
(async()=>{
 const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-gpu']});
 try{
  let errors=[],record=[];
  const p=await browser.newPage({viewport:{width:1540,height:982}});
  p.on('pageerror',e=>errors.push(e.message));
  p.setDefaultTimeout(6000);
  await p.goto(pathToFileURL(dir+'/COD_Buffers_2094.html').href);
  const wait=async(f,i)=>p.waitForFunction(k=>document.querySelector('#image').dataset.shown===k,f+'-'+i);
  await wait(0,0);
  await p.screenshot({path:base+'inspector.png'});
  assert.equal(await p.locator('.choice').count(),25);
  const getHash=async()=>p.evaluate(async()=>{
    const v=document.querySelector('canvas').getContext('2d').getImageData(0,0,960,544).data;
    const a=new Uint8Array(v.length*3/4);
    for(let j=0;j<a.length;j++)a[j]=v[j+Math.floor(j/3)];
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',a)),v=>v.toString(16).padStart(2,'0')).join('')
  });
  const hash=await getHash();
  for(let j=0;j<16;j++)if(m.grid[j]){
    const r=await p.locator('canvas').boundingBox();
    await p.mouse.click(r.x+(j%4+.5)*r.width/4,r.y+(Math.floor(j/4)+.5)*r.height/4);
    await wait(0,m.grid[j]);
    await p.keyboard.press('Escape');await wait(0,0);
  }
  for(let i=1;i<=24;i++){
    await p.locator('.choice').nth(i).click();
    await wait(0,i);
    const entry=m.entries[i-1];
    const r=await p.locator('canvas').boundingBox();
    await p.mouse.click(r.x+r.width*480.5/960,r.y+r.height*136.5/544);
    const value=await p.innerText('#value');
    assert(entry.sample?Number.isFinite(Number(value.split('/')[0])):value==='无可用数值');
    assert((await p.innerText('#coords')).includes('锁定'));
    await p.locator('#fx').click();await wait(1,i);
    assert.equal(await p.innerText('#value'),value);
    const src=fs.readFileSync(base+'native/'+i+'.rgba');
    const rgb=Buffer.alloc(960*544*3);
    for(let j=0;j<rgb.length;j++)rgb[j]=src[j+Math.floor(j/3)];
    assert.equal(await getHash(),crypto.createHash('sha256').update(rgb).digest('hex'));
    if(i===17)await p.screenshot({path:base+'normal.png'});
    record.push({name:entry.id,value,readback:true});
    await p.locator('#ref').click();await wait(0,i);
  }
  await p.keyboard.press('0');await wait(0,0);
  assert.equal(await getHash(),hash);
  await p.fill('#search','WorldNormal');
  assert.equal(await p.locator('.choice:visible').count(),1);
  await p.fill('#search','');
  await p.setViewportSize({width:412,height:890});
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  assert.deepEqual(errors,[]);
  fs.writeFileSync(base+'browser.json',JSON.stringify({source:dir,cells:12,record,restored:true,errors},null,2));
  console.log('PASS 12 grid cells / 24 menu items / 24 readbacks / restore / search / mobile');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
