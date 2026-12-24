"""Synthetic end-to-end test of the COD HQ live stack (no game required).

1. cod_live_host --synthetic publishes frames; studio_web (COD source) is
   exercised by tests/cod.cjs through Edge/Playwright (pause, 24 channels,
   overview return, resume).
2. A second synthetic host runs while a test TinecmaTool profile loads
   studio_preview in COD mode; when the host stops the preview must report
   数据源已断开 (tests/cod_host_check.py).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'output' / 'cod_hq_live'


def wait_result(directory, timeout):
    f = directory / 'result.json'
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            res = json.loads(f.read_text())
            if 'offline' in res or 'error' in res:
                return res
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError('no result.json in %s' % directory)


def main():
    os.environ['MATERIAL_STUDIO_SOURCE'] = 'cod'
    os.environ['COD_OUT'] = 'output/cod_synthetic'
    channel_dir = ROOT / 'output' / 'cod_synthetic' / 'live_channels'
    import shutil
    shutil.rmtree(str(channel_dir), ignore_errors=True)
    os.environ['COD_LIVE_CHANNEL_DIR'] = str(channel_dir)
    real_dir = ROOT / 'output' / 'cod_synthetic' / 'real_channels'
    shutil.rmtree(str(real_dir), ignore_errors=True)
    os.environ['COD_REAL_CHANNEL_DIR'] = str(real_dir)
    OUT.mkdir(parents=True, exist_ok=True)
    import studio_web
    import studio_tool

    # 1) browser on synthetic feed
    host = subprocess.Popen([sys.executable, str(ROOT / 'cod_live_host.py'),
                             '--synthetic', '--duration', '45', '--fps', '10'],
                            stdout=subprocess.DEVNULL)
    time.sleep(1.0)
    http = studio_web.start()
    try:
        rc = subprocess.run(['node', 'tests/cod.cjs', 'http://' + http.host + '/'],
                            cwd=str(ROOT), timeout=45).returncode
        if rc:
            raise RuntimeError('browser test failed rc=%d' % rc)
    finally:
        studio_web.stop(http)
        host.terminate()
        try:
            host.wait(timeout=4)
        except subprocess.TimeoutExpired:
            host.kill()

    # 2) TinecmaTool preview synthetic -> host stops -> disconnected
    host = subprocess.Popen([sys.executable, str(ROOT / 'cod_live_host.py'),
                             '--synthetic', '--duration', '20', '--fps', '10'],
                            stdout=subprocess.DEVNULL)
    time.sleep(1.0)
    os.environ['COD_HOST_EXPECT_OFFLINE'] = '1'
    child, d = studio_tool.launch(True, source='cod')
    try:
        res = wait_result(d, 32)
        assert res.get('error') is None, res
        assert res.get('source') == 'cod' and 'studio_preview' in res.get('loaded', [])
        assert res.get('pid') == child.pid
        frames = res.get('frames', [])
        assert len(frames) >= 2 and frames[-1] > frames[0], frames
        assert res.get('offline') and '已断开' in res.get('label', ''), res.get('label')
        print('PASS COD synthetic host / HTML browser / TinecmaTool preview / disconnect')
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(5)
        host.terminate()
        try:
            host.wait(timeout=4)
        except subprocess.TimeoutExpired:
            host.kill()


if __name__ == '__main__':
    main()
