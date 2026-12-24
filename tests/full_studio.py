from pathlib import Path
import sys,json,shutil,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from studio_tool import launch,OUT
from studio_live import run,prepare
from verify_studio import verify
from concurrent.futures import ThreadPoolExecutor
from test_studio import browser_test
if __name__=='__main__':
    prepare()
    import studio_web
    web=studio_web.start()
    pool=ThreadPoolExecutor(1)
    child,d=launch(True)
    try:
        browser=pool.submit(browser_test,'http://'+web.host+'/')
        rc=run('verify')
        if rc:raise RuntimeError(rc)
        verify()
        browser.result()
        child.wait(timeout=16)
        res=json.loads((d/'result.json').read_text())
        print(res)
        assert len(res['frames'])==26 and 'studio_preview' in res['loaded'] and res['pid']==child.pid
        for name in ('result.json','host.png'):shutil.copyfile(d/name,OUT/('host.json' if name=='result.json' else name))
        print('PASS D3D12 WARP / ReShade / TinecmaTool / Edge')
    finally:
        if child.poll() is None:child.terminate();child.wait(6)
        pool.shutdown()
        studio_web.stop(web)
