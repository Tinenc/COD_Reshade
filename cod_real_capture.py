"""Capture one real COD HQ frame through TinecmaTool's RenderDoc API and map
the real engine render targets into the 24-channel display directory.

The replay worker is read-only; no D3D work is added to the game process.
Channels that are not present in the current build's capture remain on the
live-derived views and are not relabelled as real engine data.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'build' / 'py'))
import numpy as np
from PIL import Image

CAP_DIR = ROOT / 'output' / 'cod_hq_live' / 'real_capture'
REAL_DIR = ROOT / 'output' / 'cod_hq_live' / 'real_channels'
DESKTOP = Path(os.environ.get('USERPROFILE', str(Path.home()))) / 'Desktop'
RD = Path(os.environ.get('COD_REPLAY_DIR', r'C:\Program Files\GraphicsDebugger-Steam-Cod\x64\BreadDevelopment'))


def latest_capture():
    caps = sorted(DESKTOP.glob('COD_RDC_cod_frame*.rdc'), key=lambda p: p.stat().st_mtime)
    if not caps:
        raise RuntimeError('no COD_RDC_cod_frame*.rdc on Desktop')
    return caps[-1]


def trigger_capture(timeout=120.0):
    before = {p.name: p.stat().st_mtime_ns for p in DESKTOP.glob('COD_RDC_cod_frame*.rdc')}
    (DESKTOP / 'trigger_capture').write_text(str(time.time()), encoding='ascii')
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(1.0)
        for p in DESKTOP.glob('COD_RDC_cod_frame*.rdc'):
            if p.stat().st_mtime_ns > before.get(p.name, 0) and p.stat().st_size > 1024 * 1024:
                time.sleep(1.5)
                return p
    raise RuntimeError('capture trigger timed out; check dxgi_proxy.log and rdoc_debug_cod.log')


def run_export(capture):
    """Run real_export.py inside the local RenderDoc replay worker."""
    import watchdog as g
    if not capture.is_file():
        raise RuntimeError('missing capture: %s' % capture)
    if not (RD / 'python36.dll').exists() or not (RD / 'renderdoc.pyd').exists():
        raise RuntimeError('missing replay runtime: %s' % RD)
    shutil.rmtree(str(CAP_DIR), ignore_errors=True)
    CAP_DIR.mkdir(parents=True, exist_ok=True)
    (g.OUT / 'complete.flag').unlink(missing_ok=True)
    ready = g.OUT / 'replay_armed.flag'
    ready.unlink(missing_ok=True)
    env = dict(os.environ,
               COD_REPLAY_SCRIPT=str(ROOT / 'real_export.py'),
               COD_REAL_CAPTURE_DIR=str(CAP_DIR))
    with g.exclusive():
        g.check_locks()
        proc = subprocess.Popen([str(g.target('replay')), str(RD), str(capture), 'custom'],
                                cwd=str(ROOT), env=env)
        try:
            code = g.monitor('replay', proc.pid, 240, True, proc, ready.touch)
        finally:
            ready.unlink(missing_ok=True)
    log = (g.OUT / 'replay.log').read_text(encoding='utf8', errors='replace') if (g.OUT / 'replay.log').exists() else ''
    print(log[-1800:])
    if code:
        raise RuntimeError('real export replay failed code=%s' % code)
    index = CAP_DIR / 'index.json'
    if not index.is_file():
        raise RuntimeError('replay produced no index.json')
    return json.loads(index.read_text(encoding='utf8'))


def _decode(entry):
    path = CAP_DIR / 'raw' / entry['file']
    raw = zlib.decompress(path.read_bytes())
    w, h, fmt = entry['w'], entry['h'], entry['format']
    if fmt == 'R11G11B10_FLOAT':
        a = np.frombuffer(raw, '<u4')
        out = np.stack([(((a >> s) & ((1 << bits) - 1)) << (15 - bits)).astype('<u2').view('<f2')
                        for s, bits in ((0, 11), (11, 11), (22, 10))], -1)
        return out.reshape(h, w, 3).astype('f')
    if fmt == 'R10G10B10A2_UNORM':
        a = np.frombuffer(raw, '<u4')
        return np.stack([((a >> s) & 1023).astype('f') / 1023.0 for s in (0, 10, 20)],
                        -1).reshape(h, w, 3)
    if fmt == 'D32S8':
        return np.frombuffer(raw, '<f4').reshape(h, w, 2)[..., 0].astype('f')
    if fmt == 'R16G16_FLOAT':
        return np.frombuffer(raw, '<f2').reshape(h, w, 2).astype('f')
    if fmt == 'R8G8B8A8_SNORM':
        return np.frombuffer(raw, 'i1').reshape(h, w, 4)[..., :3].astype('f') / 127.0
    if fmt == 'R8G8B8A8_UNORM':
        return np.frombuffer(raw, 'u1').reshape(h, w, 4)[..., :3].astype('f') / 255.0
    if fmt == 'R32_UINT':
        return np.frombuffer(raw, '<u4').reshape(h, w).astype('f')
    if fmt == 'R16_UINT':
        return np.frombuffer(raw, '<u2').reshape(h, w).astype('f')
    raise ValueError('unsupported format %s' % fmt)


def _u8(a):
    return np.rint(np.nan_to_num(np.asarray(a, dtype='f'), nan=0.0, posinf=1.0, neginf=0.0).clip(0, 1) * 255).astype('u1')


def _rgb(a):
    a = np.asarray(a, dtype='f')
    if a.ndim == 2:
        a = np.repeat(a[..., None], 3, axis=2)
    return a[..., :3]


def _hdr(a):
    a = np.nan_to_num(np.asarray(a, dtype='f'), nan=0.0, posinf=8.0, neginf=0.0)
    a = np.clip(a, 0.0, None)
    return np.power(a / (1.0 + a), 1.0 / 2.2)


def _octdecode(packed):
    x = (packed.astype('i4') & 255).astype('f') / 127.5 - 1.0
    y = ((packed.astype('i4') >> 8) & 255).astype('f') / 127.5 - 1.0
    z = 1.0 - np.abs(x) - np.abs(y)
    n = np.stack([x - np.sign(x) * np.maximum(-z, 0.0),
                  y - np.sign(y) * np.maximum(-z, 0.0), z], axis=-1)
    return n / np.maximum(np.linalg.norm(n, axis=2, keepdims=True), 1e-8)


def _palette(v):
    """Stable colour palette for the R32_UINT draw-region auxiliary buffer."""
    v = np.nan_to_num(np.asarray(v, dtype='f'), nan=0.0, posinf=0.0, neginf=0.0)
    h = (v * 0.6180339887498949) % 1.0
    s, val = 0.75, 0.95
    i = np.floor(h * 6.0).astype('i4') % 6
    f = h * 6.0 - np.floor(h * 6.0)
    p = val * (1.0 - s)
    q = val * (1.0 - f * s)
    t = val * (1.0 - (1.0 - f) * s)
    r = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [val, q, p, p, t, val])
    g = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [t, val, val, q, p, p])
    b = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [p, p, t, val, val, q])
    return np.stack([r, g, b], -1) * (v != 0)[..., None]


def _find(pool, rid, fmt=None, w=None, h=None):
    if rid is not None:
        e = pool.get(rid)
        if e and (fmt is None or e['format'] == fmt) and (w is None or e['w'] == w) and (h is None or e['h'] == h):
            return e
    cand = [e for e in pool.values()
            if (fmt is None or e['format'] == fmt)
            and (w is None or e['w'] == w) and (h is None or e['h'] == h)]
    return cand[0] if cand else None


def build(capture, index):
    pool = {e['n']: e for e in index}
    got = {}

    # Current Steam build 26884249 resource map. Resource ids are stable for
    # this capture layout; fallbacks below use format/size/usage when possible.
    chosen = {
        1: _find(pool, 53075, 'R11G11B10_FLOAT', 960, 544),
        3: _find(pool, 52897, 'R32_UINT', 960, 544),
        11: _find(pool, 53217, 'R11G11B10_FLOAT', 960, 544) or _find(pool, 53076, 'R11G11B10_FLOAT', 960, 544),
        12: _find(pool, 52899, 'D32S8', 960, 544),
        13: _find(pool, 53182, 'R11G11B10_FLOAT', 960, 544) or _find(pool, 53183, 'R11G11B10_FLOAT', 960, 544),
        15: _find(pool, 53077, 'R11G11B10_FLOAT', 960, 544),
        17: _find(pool, 52898, 'R16_UINT', 960, 544),
        22: _find(pool, 52936, 'R16G16_FLOAT', 960, 544),
        23: _find(pool, 53222, 'R11G11B10_FLOAT', 3840, 2160),
        24: _find(pool, 53254, 'R10G10B10A2_UNORM', 3840, 2160),
    }
    values = {n: _decode(e) for n, e in chosen.items() if e is not None}
    depth = values.get(12)
    valid = (depth > 0) if depth is not None else None

    def img(arr):
        a = _u8(_rgb(arr))
        if a.shape[:2] != (544, 960):
            a = np.asarray(Image.fromarray(a).resize((960, 544), Image.Resampling.BILINEAR))
        return Image.fromarray(a)

    def ev(e):
        return e.get('write', e['last'])

    def add(num, e, title, note, kind='raw', status='真实捕获', image=None):
        if e is None:
            print('skip channel %02d: resource not found' % num)
            return
        if image is None:
            image = img(values.get(num))
        fn = '%02d.png' % num
        image.save(str(REAL_DIR / fn))
        got[str(num)] = {
            'file': fn, 'status': status, 'title': title,
            'note': '%s · Event %d · ResourceId::%s · %s · 非实时' % (
                capture.name, ev(e), e['n'], e['format']),
            'resource': e['n'], 'event': ev(e), 'format': e['format'], 'kind': kind,
        }
        print('real channel %02d <- ResourceId::%s event %d %s' % (num, e['n'], ev(e), e['format']))

    def add_derived(num, e, title, note, image):
        fn = '%02d.png' % num
        image.save(str(REAL_DIR / fn))
        got[str(num)] = {
            'file': fn, 'status': '真实深度推导', 'title': title,
            'note': '%s · 基于真实深度 ResourceId::%s Event %d · 非实时' % (
                capture.name, e['n'], ev(e)),
            'resource': e['n'], 'event': ev(e), 'format': e['format'],
            'kind': 'real_depth_derived',
        }
        print('real-depth channel %02d <- ResourceId::%s' % (num, e['n']))

    if 1 in values:
        a = _hdr(values[1])
        if valid is not None:
            a = a * valid[..., None]
        add(1, chosen[1], '基础颜色 · 真实捕获',
            'RDC 单帧真实 R11G11B10 目标；深度外区域置黑，HDR 显示压缩', 'raw', image=img(a))
    if 3 in values:
        add(3, chosen[3], '绘制区域辅助 · 真实捕获',
            'RDC 单帧真实 R32_UINT 目标；按稳定哈希调色显示，不代表模板整数', 'raw',
            image=img(_palette(values[3])))
    if 11 in values:
        add(11, chosen[11], '场景颜色 · 真实捕获',
            'RDC 单帧真实 R11G11B10 场景目标；HDR 压缩显示', 'raw', image=img(_hdr(values[11])))
    if 12 in values and depth is not None:
        v = depth
        zmin, zmax = float(v[valid].min()), float(v.max())
        disp = np.where(valid, 0.08 + 0.92 * (v - zmin) / max(zmax - zmin, 1e-8), 0.0)
        add(12, chosen[12], '场景深度 · 真实捕获',
            'RDC 单帧真实 D32S8 设备深度；近端亮、远端暗', 'raw', image=img(disp))
        if valid is not None:
            add_derived(8, chosen[12], '不透明度 · 真实深度推导',
                        '由真实主深度二值覆盖推导，不是独立透明度通道',
                        img(valid.astype('f')))
            occl = np.zeros_like(depth)
            neigh = np.zeros_like(depth)
            for radius in (2, 5, 11):
                for dy, dx in ((radius, 0), (-radius, 0), (0, radius), (0, -radius)):
                    d = np.roll(depth, (dy, dx), (0, 1))
                    inc = (d > 0) & (np.abs(d - depth) < 0.003)
                    if dy > 0:
                        inc[:dy] = False
                    if dy < 0:
                        inc[dy:] = False
                    if dx > 0:
                        inc[:, :dx] = False
                    if dx < 0:
                        inc[:, dx:] = False
                    occl += np.clip((d - depth - 0.00008) / 0.0009, 0, 1) * inc
                    neigh += inc
            ao = np.where(valid, np.clip(1.0 - 1.65 * occl / np.maximum(neigh, 1), 0, 1), 1.0)
            add_derived(19, chosen[12], '环境光遮挡 · 真实深度推导',
                        '由真实主深度屏幕空间邻域估计，非游戏原始 AO 通道', img(ao))
    if 13 in values:
        add(13, chosen[13], '单独半透明颜色 · 真实捕获（候选）',
            'RDC 单帧真实附加颜色目标；放大 4 倍显示，当前帧可能为空', 'raw',
            image=img(_hdr(values[13] * 4.0)))
    if 15 in values:
        lum = values[15] @ np.array([0.2126, 0.7152, 0.0722], dtype='f')
        add(15, chosen[15], '高光响应 · 真实捕获',
            'RDC 单帧真实第二颜色目标亮度；含照明响应', 'raw', image=img(_hdr(lum)))
    if 17 in values:
        normals = _octdecode(values[17])
        if valid is not None:
            normals = normals * valid[..., None]
        nd = normals * 0.5 + 0.5
        if valid is not None:
            nd = np.where(valid[..., None], nd, 0.0)
        add(17, chosen[17], '世界法线 · 真实捕获（坐标空间待证）',
            'RDC 单帧真实 R16_UINT 八面体法线解码；零背景用真实深度排除', 'decoded',
            image=img(nd))
    if 22 in values:
        vel = values[22]
        mag = np.linalg.norm(vel, axis=2)
        disp = np.dstack([0.5 + vel[..., 0] * 180.0, 0.5 + vel[..., 1] * 180.0, mag * 330.0])
        add(22, chosen[22], '速度 · 真实捕获',
            'RDC 单帧真实 R16G16_FLOAT 运动向量；以中灰为原点放大', 'decoded', image=img(disp))
    if 23 in values:
        add(23, chosen[23], '前色调映射 HDR · 真实捕获',
            'RDC 单帧真实 R11G11B10 映射输入；HDR 压缩显示', 'raw', image=img(_hdr(values[23])))
    if 24 in values:
        add(24, chosen[24], '后色调映射 HDR · 真实捕获',
            'RDC 单帧真实 R10G10B10A2 映射输出；10 位归一化显示', 'raw',
            image=img(np.clip(values[24], 0, 1)))
    if not got:
        raise RuntimeError('no recognized real channels in capture')

    # Remove stale PNGs from an older capture mapping.
    for p in REAL_DIR.glob('[0-2][0-9].png'):
        if p.name not in {v['file'] for v in got.values()}:
            p.unlink()

    frame = 0
    m = re.search(r'frame(\d+)', capture.name)
    if m:
        frame = int(m.group(1))
    state = {
        'source': 'REAL_RDC',
        'capture': capture.name,
        'capture_frame': frame,
        'capture_size': capture.stat().st_size,
        'capture_mtime': int(capture.stat().st_mtime),
        'captured_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'width': 960, 'height': 544,
        'channels': got,
    }
    tmp = REAL_DIR / 'state.tmp'
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf8')
    os.replace(str(tmp), str(REAL_DIR / 'state.json'))
    print('real channels written:', len(got), '->', REAL_DIR)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--capture', type=Path, default=None)
    ap.add_argument('--trigger', action='store_true', help='trigger a new RenderDoc frame capture first')
    ap.add_argument('--export-only', action='store_true', help='skip capture trigger/lookup')
    args = ap.parse_args()
    if args.capture is None:
        if args.trigger:
            capture = trigger_capture()
        else:
            capture = latest_capture()
    else:
        capture = args.capture
    print('capture:', capture, 'bytes:', capture.stat().st_size)
    REAL_DIR.mkdir(parents=True, exist_ok=True)
    index = run_export(capture)
    build(capture, index)
    print('state:', REAL_DIR / 'state.json')


if __name__ == '__main__':
    main()
