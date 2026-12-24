"""Run the test renderer plus its read-only Qt and browser clients concurrently."""
from studio_live import ROOT,OUT,run,prepare
from concurrent.futures import ThreadPoolExecutor
import subprocess,os,shutil,json
from pathlib import Path

def qt_test():
    qt=Path(r'C:\Program Files\GraphicsDebuggerDF\x64\BreadDevelopment')
    if not (qt/'PySide2/QtGui.pyd').is_file():
        qt=Path(r'C:\Program Files\GraphicsDebugger-Steam-Cod\x64\BreadDevelopment')
    d=OUT/'qtcheck'
    (d/'output').mkdir(exist_ok=True,parents=True)
    (d/'output/replay_armed.flag').touch()
    shutil.copyfile(ROOT/'tests/studio_qt.py',d/'replay.py')
    env=dict(os.environ,QT_QPA_PLATFORM_PLUGIN_PATH=str(qt/'qtplugins/platforms'))
    code=subprocess.run([ROOT/'build/ReplayLocal.exe',qt,'none','qt'],cwd=d,env=env,timeout=32).returncode
    print((d/'output/replay.log').read_text('utf8'))
    if code:raise RuntimeError('Qt preview test failed')
def browser_test(url):
    subprocess.run(['node','tests/studio.cjs',url],cwd=ROOT,check=True,timeout=38)
if __name__=='__main__':
    prepare()
    import studio_web as web
    from verify_studio import verify
    for fn in ('qt.json','web.json','native.json'):(OUT/fn).unlink(missing_ok=True)
    server=web.start()
    try:
        with ThreadPoolExecutor(2) as pool:
            q=pool.submit(qt_test)
            b=pool.submit(browser_test,'http://'+server.host+'/')
            code=run('verify')
            if code:raise RuntimeError('studio test failed')
            verify()
            q.result()
            b.result()
            print((OUT/'web.json').read_text())
    finally:web.stop(server)
