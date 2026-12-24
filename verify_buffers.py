"""Independently calculate reference texels and compare the real ReShade readbacks."""
from channels import *
from collections import Counter
from test_buffers import PACKAGE, SAVE, hashfile
import csv
def main():
    m=json.loads((OUT/'manifest.json').read_text('utf8'))
    session=json.loads((SAVE/'session.json').read_text('utf8'))
    assert session['code']==0 and session['originals_unchanged']
    for f,h in session['artifacts'].items():
        assert hashfile((PACKAGE if f!='dxgi.dll' else ROOT/'lab')/f)==h
    log=(SAVE/'ReShade.log').read_text(encoding='utf8',errors='replace')
    issues=[s for s in log.splitlines() if re.search(r'\|\s*(WARN|ERROR)\s*\|',s)]
    assert 'Successfully compiled' in log and 'Microsoft Basic Render Driver' in log
    records=list(csv.DictReader(open(SAVE/'frames.csv')))
    assert [int(r['channel']) for r in records]==list(range(25))+[0]
    assert len({r['frame'] for r in records})==26
    def shot(n):
        return np.fromfile(SAVE/f'{n}.rgba','u1').reshape(H,W,4)[...,:3]
    def compare(a,b):
        diff=abs(a.astype('i2')-b.astype('i2'))
        return dict(maxError=int(diff.max()),meanError=float(diff.mean()),outsideTolerance=int((diff>1).any(axis=2).sum()))
    overview=None
    results=[]
    png={}
    for n in range(26):
        v=shot(n)
        Image.fromarray(v).save(SAVE/f'{n}.png')
        if n in (0,25):continue
        png[n]=np.asarray(Image.open(OUT/f'{n:02}.png'))
        diff=compare(v[:498],png[n][:498])
        row=m['entries'][n-1]
        results.append(dict(id=row['id'],state=row['status'],pixels=498*W,**diff))
    overview=png[11].copy()
    for j,n in enumerate(m['grid']):
        if not n:continue
        y,x=divmod(j,4)
        overview[y*136:(y+1)*136,x*240:(x+1)*240]=np.rint(
            png[n].reshape(136,4,240,4,3).mean(axis=(1,3)))
    ink=np.asarray(Image.open(PACKAGE/'grid.png')).astype('f')
    a=ink[...,3:]/255
    grid=np.rint(overview*(1-a)+ink[...,:3]*a).astype('u1')
    Image.fromarray(grid).save(OUT/'00.png')
    delta=compare(shot(0),grid)
    restored=np.array_equal(shot(0),shot(25))
    # Structured sanity checks, independent of the shader input atlas.
    normal=get('6228-57116');depth=get('6228-57117');mask=depth>0
    assert np.array_equal(mask,get('6228-57115')!=0)
    # Check raw samples against independent scalar unpacking at stable interior pixels.
    rows=[]
    for x,y in [(480,136),(450,230),(576,190),(0,0),(657,367)]:
        s={'pixel':[x,y]}
        packed=int(normal[y,x]);a=(packed%256)*2/255-1;b=(packed//256)*2/255-1;c=1-abs(a)-abs(b)
        if c<0:a,b=np.copysign(1-abs(b),a),np.copysign(1-abs(a),b)
        n=np.array([a,b,c]);n=n/np.linalg.norm(n) if mask[y,x] else np.zeros(3)
        s.update(deviceDepth=float(depth[y,x]),normal=n.tolist(),packedNormal=packed)
        if mask[y,x]:
            assert max(abs(np.rint((n*.5+.5)*255)-shot(17)[y,x]))<=1
        for key,label in [('12060-21812','swap'),('11323-57440','hdr')]:
            sx,sy=int((x+.5)*3840/W),int((y+.5)*2160/H)
            raw=struct.unpack_from('<I',zlib.decompress((R/(key+'.z')).read_bytes()),(sy*3840+sx)*4)[0]
            if label=='swap':
                v=[((raw>>shift)&1023)/1023 for shift in [0,10,20]]
                assert max(abs(np.rint(np.array(v)*255)-shot(4)[y,x]))<=1
            else:
                v=[]
                for shift,w in [(0,6),(11,6),(22,5)]:
                    code=(raw>>shift)&((1<<(5+w))-1)
                    e=code>>w
                    v.append((int(e>0)+(code%(1<<w))/(1<<w))*2**(max(1,e)-15))
                expect=(np.array(v)/(1+np.array(v)))**(1/2.2)
                assert max(abs(np.rint(expect*255)-shot(23)[y,x]))<=1
            s[label]=v
        rows.append(s)
    report=dict(frame=m['frame'],hash=m['capture'],statusCounts=Counter(r['state'] for r in results),
                confirmedCOD=['SceneDepth (device-space only)','FinalImage (10-bit swapchain)'],
                strictUEVerified=0,unresolvedUE=24,overview=delta,
                nativeChannels=results,restored=restored,unique=len({hashfile(SAVE/f'{n}.rgba') for n in range(25)}),
                channelsChanged=int(np.count_nonzero(np.any(shot(0)!=shot(17),axis=2))),
                depthPixels=int(mask.sum()),depthDifferentAfterLaterPass=int((depth!=get('8159-57117')).sum()),
                scalarSamples=rows,issues=issues,session=session['path'],protectedFilesUnchanged=session['originals_unchanged'])
    (OUT/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print({k:v for k,v in report.items() if k not in ['nativeChannels','scalarSamples']})
    assert restored and report['unique']==25 and report['channelsChanged']>0 and not issues
    assert not delta['outsideTolerance'] and not any(r['outsideTolerance'] for r in results)
if __name__=='__main__':main()
