const { chromium } = require('../build/node_modules/playwright-core');
const { pathToFileURL }=require('node:url');
const assert=require('node:assert/strict');
(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-gpu']});
  try {
    const p=await browser.newPage({viewport:{width:1390,height:840}});
    const errors=[];p.on('pageerror',e=>errors.push(e.toString()));
    await p.goto(pathToFileURL('COD_2094.html').href);
    await p.waitForSelector('#rows .event',{timeout:5000});
    assert.equal(await p.locator('.event').count(),52);
    const aba=await p.evaluate(()=>{
      const snap=k=>{
        buttons[k].click();
        return new Uint32Array(ctx.getImageData(0,0,960,544).data.buffer);
      };
      const hasLab=Boolean(buttons.B);
      const a=snap(hasLab?'A':'color'),b=snap(hasLab?'B':'edges'),c=snap(hasLab?'A2':'color');
      let changed=0,restore=0;
      for(let i=0;i<a.length;i++){changed+=Number(a[i]!==b[i]); restore+=Number(a[i]!==c[i]);}
      buttons[hasLab?'B':'edges'].click();
      return {changed,restore};
    });
    assert.equal(aba.restore,0);
    assert(aba.changed>110000);
    console.log('Browser A/B/A',aba);
    await p.screenshot({path:'output/inspector.png'});
    const r=await p.locator('canvas').boundingBox();
    await p.mouse.click(r.x+r.width*.501,r.y+r.height*.24);
    assert.match(await p.innerText('#detail'),/EID \d+/);
    console.log(await p.innerText('#detail'));
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('.sel').count(),0);
    await p.locator('.event').first().click();
    assert.match(await p.innerText('#detail'),/EID 7896/);
    await p.getByText('抓帧预览',{exact:true}).click();
    await p.getByText('分区',{exact:true}).click();
    await p.getByText('中间色',{exact:true}).click();
    await p.setViewportSize({width:420,height:900});
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    console.log('UI PASS');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
