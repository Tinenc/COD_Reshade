from pathlib import Path
import argparse, hashlib, subprocess, sys, os
import watchdog as g

RD = Path(os.environ.get('COD_REPLAY_DIR', r'C:\Program Files\GraphicsDebugger-Steam-Cod\x64\BreadDevelopment'))
CAP = Path.home()/'Desktop'/'COD_RDC_cod_frame2094.rdc'
CAP_HASH = 'b2390ae04b75aff588f7632d89c5b66d46966ecd0adf910507d4c5278dafb897'

def run(mode, capture):
    with g.exclusive():
        g.check_locks()
        if not (RD/'renderdoc.pyd').exists() or not capture.is_file():
            raise RuntimeError('Missing replay runtime or RDC')
        if mode!='info':
            with capture.open('rb') as f:
                if hashlib.file_digest(f,'sha256').hexdigest()!=CAP_HASH:
                    raise RuntimeError('Draw ranges are specific to the verified COD capture')
        if g.target('replay') != g.ROOT/'build'/'ReplayLocal.exe' or g.find({g.target('replay')}):
            raise RuntimeError('Unexpected replay path or active worker')
        (g.OUT/'complete.flag').unlink(missing_ok=True)
        ready=g.OUT/'replay_armed.flag'
        ready.unlink(missing_ok=True)
        cmd = [g.target('replay'), RD, capture.resolve(), mode]
        try:
            p = subprocess.Popen(cmd, cwd=g.ROOT)
            code = g.monitor('replay', p.pid, 240, True, p, ready.touch)
        finally:
            ready.unlink(missing_ok=True)
        print((g.OUT/'replay.log').read_text(encoding='utf8'))
        return code

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=['info','draws','analyze','buffers','probe'])
    parser.add_argument('--capture',type=Path,default=CAP)
    a=parser.parse_args()
    try:
        sys.exit(run(a.mode,a.capture))
    except (OSError, RuntimeError) as exc:
        sys.exit(str(exc))
