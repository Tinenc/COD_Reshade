"""Repeatable offline validation. Runs only this directory's test host."""
import argparse
import csv
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import watchdog as g

LAB = g.LAB.parent
OUT = g.OUT
DLL_HASH = 'df86e94e6ed75c8cc19866a33064ca6467e6122f8bcdb595f8d234241540852b'

def fingerprint():
    h=hashlib.sha256()
    for file in [g.LAB,LAB/'Mesh.addon64',LAB/'effects'/'MeshLab.fx',LAB/'capture.bin',g.ROOT/'src'/'ReShade.ini']:
        h.update(file.read_bytes())
    return h.hexdigest()

def validate(mode):
    with (OUT/(mode+'.csv')).open() as f:
        frames = [{k:int(v) for k,v in row.items()} for row in csv.DictReader(f)]
    if len(frames)!=55:
        raise ValueError('Incomplete run')
    regions = json.loads((OUT/'regions.json').read_text())
    n = regions['groups']
    want={'observe':0,'one':1,'aba':n}[mode]
    shots=[]
    for name in ['A','B','A2']:
        pixels=(OUT/f'{mode}_{name}.rgba').read_bytes()
        if len(pixels)!=960*544*4:
            raise ValueError('Incomplete readback')
        shots.append(pixels)
    a,b,a2=shots
    diff=sum(x!=y for x,y in zip(memoryview(a).cast('I'),memoryview(b).cast('I')))
    log=(OUT/(mode+'.log')).read_text(encoding='utf8',errors='replace')
    issues=[line for line in log.splitlines() if re.search(r'\|\s*(WARN(?:ING)?|ERROR)\s*\|',line)]
    owners=memoryview((OUT/'owners.u32').read_bytes()).cast('I')
    changed_ids={owners[i] for i,(x,y) in enumerate(zip(memoryview(a).cast('I'),memoryview(b).cast('I'))) if x!=y}
    report=dict(mode=mode,A_equals_A2=a==a2,changed=diff,frame46=frames[45],fingerprint=fingerprint(),
                changed_regions=len(changed_ids),issues=issues)
    print(report)
    if not (a==a2 and bool(diff)==bool(want) and not issues
            and len(changed_ids)==want and 0 not in changed_ids
            and all(row['registered'] and row['draws']==n and row['failed']==0 for row in frames)
            and frames[45]['unique']==n and frames[45]['made']==want and frames[45]['swaps']==want
            and frames[9]['swaps']==frames[53]['swaps']==0):
        raise ValueError('Unexpected event counts or pixels. See output CSV and ReShade log.')
    (OUT/(mode+'.json')).write_text(json.dumps(report,indent=2))

def run(mode):
    with g.exclusive():
        g.check_locks()
        if g.target('lab')!=g.LAB or g.find({g.LAB}):
            raise RuntimeError('Lab path changed or lab already running')
        if hashlib.sha256((LAB/'dxgi.dll').read_bytes()).hexdigest()!=DLL_HASH:
            raise RuntimeError('ReShade version mismatch')
        previous={'one':'observe','aba':'one','view':'aba'}.get(mode)
        if previous:
            record=OUT/(previous+'.json')
            if not record.exists() or json.loads(record.read_text()).get('fingerprint')!=fingerprint():
                raise RuntimeError(f'First validate this build with python labtest.py {previous}')
        armed=OUT/'armed.flag'
        switch=LAB/'mesh.on'
        armed.unlink(missing_ok=True)
        (OUT/'complete.flag').unlink(missing_ok=True)
        (OUT/(mode+'.json')).unlink(missing_ok=True)
        shutil.copyfile(g.ROOT/'src'/'ReShade.ini',LAB/'ReShade.ini')
        (LAB/'Local.ini').write_text('Techniques=\n')
        switch.unlink(missing_ok=True)
        if mode!='observe':
            switch.touch()
        try:
            with (OUT/(mode+'.stderr.txt')).open('wb') as log:
                p=subprocess.Popen([g.LAB,mode],cwd=LAB,stderr=log)
                code=g.monitor('lab',p.pid,360 if mode=='view' else 60,True,p,armed.touch)
            if code:
                print((OUT/(mode+'.stderr.txt')).read_text(errors='replace'))
                return code
        finally:
            armed.unlink(missing_ok=True)
            switch.unlink(missing_ok=True)
            if (LAB/'ReShade.log').exists():
                shutil.copyfile(LAB/'ReShade.log',OUT/(mode+'.log'))
        if mode!='view':
            validate(mode)
        return 0

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['observe','one','aba','view'],default='observe',nargs='?')
    try:
        sys.exit(run(parser.parse_args().mode))
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
