"""Launch the COD HQ live stack: external capture host, TinecmaTool preview
(COD source, independent profile) and loopback HTML viewer."""
import os, sys, time, subprocess, webbrowser
from pathlib import Path
import studio_web, studio_tool
from studio_live import ROOT, OUT
import watchdog as guard


def main():
    guard.check_locks()
    os.environ['MATERIAL_STUDIO_SOURCE'] = 'cod'
    OUT.mkdir(exist_ok=True)
    host = subprocess.Popen([sys.executable, str(ROOT / 'cod_live_host.py')])
    overlay = subprocess.Popen([sys.executable, str(ROOT / 'cod_overlay.py')])
    process, profile = studio_tool.launch(source='cod')
    server = studio_web.start()
    try:
        url = 'http://' + server.host + '/'
        print(url, flush=True)
        webbrowser.open(url)
        while process.poll() is None:
            time.sleep(0.4)
        return process.returncode or 0
    except KeyboardInterrupt:
        return 0
    finally:
        studio_web.stop(server)
        if host.poll() is None:
            host.terminate()
            try: host.wait(timeout=5)
            except subprocess.TimeoutExpired: host.kill()
        if overlay.poll() is None:
            overlay.terminate()
            try: overlay.wait(timeout=5)
            except subprocess.TimeoutExpired: overlay.kill()
        if process.poll() is None:
            process.terminate()
            try: process.wait(timeout=6)
            except subprocess.TimeoutExpired: process.kill()


if __name__ == '__main__':
    sys.exit(main())
