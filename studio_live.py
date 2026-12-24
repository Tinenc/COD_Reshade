"""Local self-rendered material studio. No target selection or capture interface."""
import argparse, json, subprocess, shutil, sys, os, time, struct, hashlib
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
ROOT=Path(__file__).resolve().parent
APP=ROOT/'studio'
OUT=ROOT/'output'/'live'
EXT=ROOT/'studio_preview'
DLL_HASH = 'df86e94e6ed75c8cc19866a33064ca6467e6122f8bcdb595f8d234241540852b'
M=json.loads((ROOT/'output'/'buffers/manifest.json').read_text('utf8'))
META={'grid':M['grid'],'names':['总览']+[e['name'] for e in M['entries']],
      'english':['Overview']+[e['en'] for e in M['entries']]}
def prepare():
    if hashlib.sha256((ROOT/'lab/dxgi.dll').read_bytes()).hexdigest()!=DLL_HASH:
        raise RuntimeError('ReShade runtime changed')
    OUT.mkdir(exist_ok=True)
    (APP/'effects').mkdir(exist_ok=True)
    (APP/'reads').mkdir(exist_ok=True)
    EXT.mkdir(exist_ok=True)
    channel_file=EXT/'channels.json'
    encoded=json.dumps(META,ensure_ascii=False)
    if not channel_file.exists() or channel_file.read_text('utf8')!=encoded:
        channel_file.write_text(encoded,encoding='utf8')
    shutil.copyfile(ROOT/'lab/dxgi.dll',APP/'dxgi.dll')
    ini=(ROOT/'src/ReShade.ini').read_text().replace('NoDebugInfo=0','NoDebugInfo=0\nTextureSearchPaths=.\\\nPresetTransitionDuration=0\nNoEffectCache=1')
    (APP/'ReShade.ini').write_text(ini)
    (APP/'Local.ini').write_text('Techniques=BufferOverview@Overview.fx\n[Overview.fx]\nChannel=0\nLabels=1\n')
    fx=(ROOT/'src/Overview.fx.in').read_text('utf8')
    fx=fx.replace(' < source="planes.png"; >','').replace('5760','2880').replace('2176','1088')
    fx=fx[:fx.index('static const int Decode')]+fx[fx.index('void Fullscreen'):fx.index('float unsignedFloat')]+'''
float3 displayAt(int id,float2 pos)
{
    int k=clamp(id-1,0,23);
    int row=int(floor(float(k)*0.16666667+0.001));
    float2 cell=float2(k-row*6,row);
    return tex2Dlod(S,float4((cell+pos)/float2(6,4),0,0)).rgb;
}
'''+fx[fx.index('float4 BufferPS'):]
    fx=fx.replace('@GRID@',','.join(map(str,META['grid']))).replace('@ITEMS@','\\0'.join(META['english'])+'\\0')
    fx=fx.replace('COD 2094','Material Studio')
    (APP/'effects/Overview.fx').write_text(fx,encoding='utf8')
    def font(n,b=False):
        return ImageFont.truetype('C:/Windows/Fonts/msyh'+('bd' if b else '')+'.ttc',n)
    grid=Image.new('RGBA',(960,544));d=ImageDraw.Draw(grid)
    for j,c in enumerate(META['grid']):
        if not c:continue
        x=j%4*240;y=j//4*136
        d.rectangle((x,y,x+239,y+135),outline='#0a0f15',width=2)
        d.rectangle((x+2,y+110,x+237,y+133),fill=(6,12,17,215))
        d.text((x+8,y+113),META['names'][c],font=font(14,True),fill='#ffec54')
        d.text((x+231,y+121),'%02d'%c,font=font(11),fill='#a6d5cc',anchor='rm')
    grid.save(APP/'grid.png')
    legend=Image.new('RGBA',(960,46*25)); d=ImageDraw.Draw(legend)
    for i in range(25):
        y=i*46
        d.rectangle((0,y,959,y+45),fill=(8,16,22,239))
        d.text((14,y+10),META['names'][i]+'   /   '+META['english'][i],font=font(17,True),fill='#fff385')
        d.text((944,y+23),'本地材质测试    ·    D3D12 WARP     /     0 返回总览',font=font(14),fill='#b5dbdd',anchor='rm')
    legend.save(APP/'legend.png')
def run(mode):
    import watchdog as g
    with g.exclusive():
        g.check_locks()
        exe=APP/'Studio.exe'
        if not exe.is_file() or g.find({exe}):raise RuntimeError('Missing or busy Studio.exe')
        prepare()
        g.TARGETS['studio']=dict(exe=str(exe),title='Material Studio',reporters=[],errors=['fatal error'],**{'class':'LocalBufferWindow'})
        g.MANAGED['studio']=exe
        ready=g.OUT/'buffer.ready'
        ready.unlink(missing_ok=True)
        (g.OUT/'complete.flag').unlink(missing_ok=True)
        if mode=='verify':
            for i in range(26):
                for suffix in ('ref','rgba'):(APP/'reads'/('%s.%s'%(i,suffix))).unlink(missing_ok=True)
        with (OUT/'stderr.txt').open('wb') as err:
            proc=subprocess.Popen([exe,mode,str(g.OUT)],cwd=APP,stderr=err)
            try:
                code=g.monitor('studio',proc.pid,95 if mode=='verify' else 620,True,proc,ready.touch)
            finally:
                ready.unlink(missing_ok=True)
        print((OUT/'stderr.txt').read_text(errors='replace'))
        for fn in ('timing.csv','frames.csv','ReShade.log'):
            if (APP/fn).exists():shutil.copyfile(APP/fn,OUT/(mode+'-'+fn))
        return code
if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['view','verify','prepare'])
    a=parser.parse_args()
    if a.mode=='prepare':prepare()
    else:sys.exit(run(a.mode))
