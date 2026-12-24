import csv,json,struct
from studio_live import APP,OUT,META,ROOT
from PIL import Image,ImageChops,ImageStat

def verify():
    trace=list(csv.DictReader((OUT/'verify-timing.csv').open()))
    frames=list(csv.DictReader((OUT/'verify-frames.csv').open()))
    assert len(frames)==26 and len(trace)>78
    assert [int(t['serial']) for t in trace]==list(range(1,len(trace)+1))
    def read(i):
        path=APP/'reads'/str(i)
        raw=path.with_suffix('.ref').read_bytes()
        im=Image.frombytes('RGBA',(960,544),path.with_suffix('.rgba').read_bytes()).convert('RGB')
        return struct.unpack('<I',raw[:4])[0],raw[4:],im
    results=[]
    for i in range(26):
        serial,data,actual=read(i)
        assert int(frames[i]['channel'])==i%25 and int(frames[i]['sample'])==i
        actual.save(OUT/f'{i}.png')
        if i in (0,25):
            atlas=Image.frombytes('RGBA',(2880,1088),data)
            def tile(k):
                x=((k-1)%6)*480;y=((k-1)//6)*272
                return atlas.crop((x,y,x+480,y+272))
            ref=tile(11).resize((960,544),Image.Resampling.NEAREST)
            for j,k in enumerate(META['grid']):
                if k:ref.paste(tile(k).resize((240,136),Image.Resampling.BOX),(240*(j%4),136*(j//4)))
            ref=Image.alpha_composite(ref,Image.open(APP/'grid.png')).convert('RGB')
        else:
            ref=Image.frombytes('RGBA',(480,272),data).convert('RGB').resize((960,544),Image.Resampling.NEAREST)
            ref=ref.crop((0,0,960,498));actual=actual.crop((0,0,960,498))
        diff=ImageChops.difference(actual,ref)
        results.append(dict(channel=i%25,serial=serial,maxError=max(x[1] for x in diff.getextrema()),
            meanError=round(sum(ImageStat.Stat(diff).mean)/3,6)))
    change=ImageChops.difference(read(0)[2],read(25)[2]).convert('L')
    changed=960*544-change.histogram()[0]
    duration=(int(trace[-1]['ms'])-int(trace[0]['ms']))/1000
    doc=dict(frames=len(trace),seconds=duration,fps=round((len(trace)-1)/duration,2),changed=changed,checks=results)
    print(doc)
    (OUT/'native.json').write_text(json.dumps(doc,indent=2))
    assert all(b['serial']>a['serial'] for a,b in zip(results,results[1:]))
    assert changed>10000 and max(r['maxError'] for r in results)<=2
    assert ' | ERROR ' not in (OUT/'verify-ReShade.log').read_text(errors='replace')
if __name__=='__main__':verify()
