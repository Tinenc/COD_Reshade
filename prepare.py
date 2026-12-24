"""Frame-specific offline attribution. No vertex/index data from the game."""
from array import array
from collections import Counter
import hashlib, json, struct, zlib
from pathlib import Path
from watchdog import ROOT, OUT

W,H = 960,544

def read(eid, tex):
    f = OUT / 'samples' / f'{eid}-{tex}.z'
    a = array('I', zlib.decompress(f.read_bytes()))
    if len(a) != W*H:
        raise ValueError(f'Bad texture {f}')
    return a

def identity(row):
    fields = ['vb','ib','first','base','count']
    raw = json.dumps([row[k] for k in fields],separators=(',',':')).encode()
    return hashlib.sha256(raw).hexdigest()[:16]

def prepare():
    bindings = json.loads((OUT/'bindings.json').read_text())
    draws = [d for d in bindings if d['target']=='ResourceId::57293']
    if len(draws)!=52 or draws[0]['eid']!=7883 or draws[-1]['eid']!=8143:
        raise ValueError('Unrecognised draw layout')
    tags = read(6228,57115)
    owners = array('I',[0])*len(tags)
    previous = read(7882,57293)
    conflicts = set()
    for i,d in enumerate(draws):
        # Indirect commands may resolve at a later event. Bracket by the
        # beginning of the next nonempty draw, rather than the action EID alone.
        end = draws[i+1]['eid']-1 if i+1<len(draws) else d['eid']
        current = read(end,57293)
        d.update(start=d['eid']-1, end=end, key=identity(d))
        for j,(a,b) in enumerate(zip(previous,current)):
            if a!=b and tags[j]:
                if owners[j]:
                    conflicts.add(j)
                owners[j]=d['eid']
        previous=current
    for j in conflicts:
        owners[j]=0
    counts=Counter(owners)
    mapping={d['eid']:d for d in draws}
    groups={k:array('I') for k in counts if k}
    for j,k in enumerate(owners):
        if k: groups[k].append(j)
    with (ROOT/'lab'/'capture.bin').open('wb') as f:
        f.write(struct.pack('<III',W,H,len(groups)))
        previous.tofile(f)
        tags.tofile(f)
        for eid,indices in sorted(groups.items(),key=lambda item:-len(item[1])):
            f.write(struct.pack('<IIQ',eid,len(indices),int(mapping[eid]['key'],16)))
            indices.tofile(f)
    for d in draws:
        d['pixels']=counts[d['eid']]
        key=int(d['key'],16)
        d['palette']=((key^(key>>32))%1536)
    (OUT/'owners.u32').write_bytes(owners.tobytes())
    report=dict(width=W,height=H,draws=len(json.loads((OUT/'draws.json').read_text())['draws']),
                samples=len(bindings), nonzero=sum(map(bool,tags)), assigned=sum(map(bool,owners)),
                conflicts=len(conflicts), groups=len(groups), colors=len({d['palette'] for d in draws if d['pixels']}),
                events=draws)
    (OUT/'regions.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print({k:v for k,v in report.items() if k!='events'})

if __name__=='__main__':
    prepare()
