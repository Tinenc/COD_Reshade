"""Use a separate qTinecmaTool profile. No changes to the installed binaries or existing profiles."""
from studio_live import ROOT,OUT,EXT
import os,subprocess,json,shutil
from pathlib import Path
import tempfile
import watchdog as guard
TOOL=Path(r'C:\Program Files\GraphicsDebuggerDF\x64\BreadDevelopment\qTinecmaTool.exe')
def launch(test=False,source='studio',check=None):
    guard.check_locks()
    OUT.mkdir(exist_ok=True)
    if test:
        profile=Path(tempfile.mkdtemp(prefix='ui-',dir=OUT))
    else:
        profile=ROOT/'studio'/('profile' if source=='studio' else 'profile_'+source)
    target=profile/'extensions'/'studio_preview'
    target.mkdir(parents=True,exist_ok=True)
    for name in ('stream.py','cod.py','live_channels.py','__init__.py','extension.json','channels.json'):
        src=EXT/name
        dst=target/name
        if not dst.exists() or dst.read_bytes()!=src.read_bytes():shutil.copyfile(src,dst)
    cfg=profile/'UI.config'
    if not cfg.exists():
        cfg.write_text(json.dumps(dict(rdocConfigData=1,Analytics_TotalOptOut=True,CheckUpdate_AllowChecks=False,
                       AlwaysLoad_Extensions=['studio_preview'],Tips_HasSeenFirst=True)),encoding='utf8')
    live_dir = os.environ.get('COD_LIVE_CHANNEL_DIR') or str(ROOT/'output'/'cod_hq_live'/'live_channels')
    real_dir = (os.environ.get('COD_REAL_CHANNEL_DIR') or
                (str(Path(live_dir).parent / 'real_channels')
                 if os.environ.get('COD_LIVE_CHANNEL_DIR') else
                 str(ROOT/'output'/'cod_hq_live'/'real_channels')))
    env=dict(os.environ,RENDERDOC_CONFIG_DIR=str(profile),MATERIAL_STUDIO_PREVIEW='open',
             MATERIAL_STUDIO_SOURCE=source,
             COD_LIVE_CHANNEL_DIR=live_dir,
             COD_REAL_CHANNEL_DIR=real_dir)
    args=[TOOL]
    if test:
        args.extend(['--ui-python',ROOT/('tests/cod_host_check.py' if check=='cod' or (check is None and source=='cod') else 'tests/studio_host_check.py')])
        env['STUDIO_VERIFY_PATH']=str(profile/'result.json')
    print(profile,flush=True)
    return subprocess.Popen(args,cwd=TOOL.parent,env=env),profile

if __name__=='__main__':
    import studio_web
    from studio_live import run
    import webbrowser
    process,profile=launch()
    server=studio_web.start()
    try:
        url='http://'+server.host+'/'
        print(url,flush=True)
        webbrowser.open(url)
        raise SystemExit(run('view'))
    finally:studio_web.stop(server)
