"""Frame 2094 numerical texture readers. Input stays in its native format."""
import json, zlib, sys, hashlib, re, struct
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'build'/'py'))
import numpy as np
from PIL import Image,ImageDraw,ImageFont
R=ROOT/'output'/'rdc'
OUT=ROOT/'output'/'buffers'
OUT.mkdir(exist_ok=True)
W,H=960,544
INDEX=json.loads((R/'index.json').read_text())
def get(key):
    width,height,fmt=INDEX[key.split('-')[1]]['desc']
    raw=zlib.decompress((R/(key+'.z')).read_bytes())
    if fmt in ['R11G11B10_FLOAT','R10G10B10A2_UNORM']:
        a=np.frombuffer(raw,'<u4').reshape(height,width)
        if fmt=='R10G10B10A2_UNORM':
            return np.stack([((a>>s)&1023).astype('f')/1023 for s in [0,10,20]],-1)
        return np.stack([(((a>>s)&((1<<b)-1))<<(15-b)).astype('<u2').view('<f2').astype('f') for s,b in [(0,11),(11,11),(22,10)]],-1)
    if fmt=='D32S8':
        return np.frombuffer(raw,'<f4').reshape(height,width,2)[...,0]
    dtype='u1' if 'R8' in fmt else '<u2' if 'R16' in fmt else '<u4'
    if 'FLOAT' in fmt:dtype='<f2' if '16' in fmt else '<f4'
    if 'SNORM' in fmt:dtype='i1'
    a=np.frombuffer(raw,dtype).reshape(height,width,-1).squeeze()
    if 'SNORM' in fmt:return np.maximum(-1,a.astype('f')/127)
    if 'UNORM' in fmt:return a.astype('f')/255
    return a.astype('f') if 'FLOAT' in fmt else a
def sample(a,w=W,h=H):
    y=((np.arange(h)+.5)*a.shape[0]/h).astype(int)
    x=((np.arange(w)+.5)*a.shape[1]/w).astype(int)
    return a[y[:,None],x]
def u8(a):
    return np.rint(np.nan_to_num(a).clip(0,1)*255).astype('uint8')
def gallery():
    files=[p.stem for p in sorted(R.glob('*.z')) if not p.stem.startswith('7652-57265')]
    atlas=Image.new('RGB',(4*288,((len(files)+3)//4)*184))
    draw=ImageDraw.Draw(atlas)
    for i,k in enumerate(files):
        a=sample(get(k),288,162).astype('f')
        if a.ndim==2:a=np.repeat(a[...,None],3,2)
        if a.shape[-1]==2:a=np.dstack((a,np.zeros_like(a[...,0])))
        a=a[...,:3]
        m=np.nanpercentile(np.abs(a),99.95)
        a=a/max(m,1e-8)
        if np.nanmin(a)<-.001:a=a*.5+.5
        elif '11G' in INDEX[k.split('-')[1]]['desc'][2]:a=np.sqrt(a.clip(0,1))
        x=i%4*288;y=i//4*184
        atlas.paste(Image.fromarray(u8(a)),(x,y))
        draw.text((x,y+162),k+'   %.4g'%m,fill='white')
    atlas.save(OUT/'gallery.png')
if __name__=='__main__':gallery()
