"""Run the standalone viewer inside the selected install directory. Never start the game."""
from pathlib import Path
import argparse,hashlib,shutil,tempfile,subprocess,sys,json,os
import watchdog as g
from labtest import DLL_HASH
GAME=Path(r'C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ')
SITE=GAME/'COD_BufferLab_2094'
PACKAGE=g.ROOT/'bufferlab'
SAVE=g.OUT/'buffers'/'native'
def hashfile(f):
    with f.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def snapshot():
    return {str(p.relative_to(GAME)):hashfile(p) for root in [GAME,GAME/'sp26']
            for p in root.iterdir() if p.is_file() and p.name.lower() in {
                'dxgi.dll','d3d12.dll','cod.exe','sp26-cod.exe','dxgi_proxy.ini'}}
def check_destination():
    if not (GAME/'cod.exe').exists() or not (GAME/'sp26'/'sp26-cod.exe').exists():
        raise RuntimeError('Installation not found')
    if SITE.exists():
        if SITE.resolve()!=SITE or not (SITE/'BufferLab.owner').is_file():
            raise RuntimeError('Unexpected destination')
    else:
        SITE.mkdir()
        (SITE/'BufferLab.owner').write_text('Standalone Frame 2094 inspector')
def run(mode):
    with g.exclusive():
        g.check_locks()
        if g.find({g.target('hq'),g.target('sp26')}):raise RuntimeError('COD is running')
        if hashfile(g.ROOT/'lab/dxgi.dll')!=DLL_HASH:raise RuntimeError('Unexpected runtime')
        start=snapshot()
        check_destination()
        dest=Path(tempfile.mkdtemp(dir=SITE,prefix='run-'))
        exe=dest/'BufferLab.exe'
        if dest.resolve().parent!=SITE: raise RuntimeError('Invalid test directory')
        files=['BufferLab.exe','LocalBuffer.addon64','grid.png','legend.png','planes.png','effects/Overview.fx']
        (dest/'effects').mkdir()
        (dest/'reads').mkdir()
        for file in files:shutil.copyfile(PACKAGE/file,dest/file)
        shutil.copyfile(g.ROOT/'lab/dxgi.dll',dest/'dxgi.dll')
        (dest/'ReShade.ini').write_text((g.ROOT/'src/ReShade.ini').read_text().replace('NoDebugInfo=0',
            'NoDebugInfo=0\nTextureSearchPaths=.\\\\\nPresetTransitionDuration=0\nNoEffectCache=1'))
        (dest/'Local.ini').write_text('Techniques=BufferOverview@Overview.fx\n[Overview.fx]\nChannel=0\nLabels=1\n')
        g.TARGETS['bufferlab']=dict(exe=str(exe),title='COD Buffer Lab',reporters=[],errors=['fatal error'],**{'class':'LocalBufferWindow'})
        g.MANAGED['bufferlab']=exe
        ready=g.OUT/'buffer.ready'
        ready.unlink(missing_ok=True)
        (g.OUT/'complete.flag').unlink(missing_ok=True)
        folder=SAVE if mode=='verify' else SAVE/'interactive'
        folder.mkdir(parents=True,exist_ok=True)
        meta=dict(mode=mode,path=str(exe),cwd=str(dest),before=start,artifacts={f:hashfile(dest/f) for f in files+['dxgi.dll']})
        code=1
        print('Working directory',dest,flush=True)
        try:
            with (folder/'stderr.txt').open('wb') as f:
                child=subprocess.Popen([exe,mode,str(g.OUT)],cwd=dest,stderr=f)
                code=g.monitor('bufferlab',child.pid,115 if mode=='verify' else 620,True,child,ready.touch)
        finally:
            ready.unlink(missing_ok=True)
            for file in ['ReShade.log','frames.csv','Local.ini']:
                if (dest/file).is_file():shutil.copyfile(dest/file,folder/file)
            if mode=='verify':
                for f in (dest/'reads').glob('*.rgba'):shutil.copyfile(f,folder/f.name)
            meta.update(code=code,after=snapshot(),time=g.stamp())
            meta['originals_unchanged']=start==meta['after']
            g.save(folder/'session.json',meta)
            # Only remove our own temporary files within the verified, unique session.
            if dest.resolve().parent==SITE and dest.name.startswith('run-') and not g.find({exe}):
                for file in files+['ReShade.log','frames.csv','Local.ini','ReShade.ini','dxgi.dll','ReShade2.ini']:
                    (dest/file).unlink(missing_ok=True)
                for i in range(26):(dest/'reads'/f'{i}.rgba').unlink(missing_ok=True)
                for empty in [dest/'reads',dest/'effects',dest]:
                    if not any(empty.iterdir()):empty.rmdir()
            print((folder/'stderr.txt').read_text(errors='replace'))
            print('Original files unchanged:',meta['originals_unchanged'])
        return code if meta['originals_unchanged'] else 3
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['verify','view'])
    sys.exit(run(p.parse_args().mode))
