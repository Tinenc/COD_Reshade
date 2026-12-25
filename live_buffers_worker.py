"""Decode CodLive.addon64 v2 runtime buffers into PNGs and state.json for F8.

Reads Desktop/cod_live_capture/manifest.json emitted by CodLive.addon64 v2
(role-tagged via hardware dimensions/format/layers + RTV MRT binding signatures,
zero slot-index guessing) and decodes each verified IW9 engine buffer using the
exact shader math verified against COD_RDC_cod_frame1759.rdc.
"""
import json
import math
import os
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent


def _cap_dir():
    env = os.environ.get('COD_LIVE_CAPTURE_DIR')
    if env:
        return Path(env)
    return Path.home() / 'Desktop' / 'cod_live_capture'


CAP = _cap_dir()
MANIFEST = CAP / 'manifest.json'
OUT = ROOT / 'output' / 'cod_hq_live' / 'live_buffers'
STATE = OUT / 'state.json'

# Core roles decoded every frame for low-latency F8 real-time display (<150ms/tick)
CORE_ROLES = {
    'FLOATZ_1920',
    'GEOM_NORMAL_X4',
    'GTAO_BENT_ARR4',
    'SUNVIS_ARR4',
    'MAT_RT0',
    'MAT_RT1',
}

BPP = {
    10: 8,   # R16G16B16A16_FLOAT
    26: 4,   # R11G11B10_FLOAT
    28: 4,   # R8G8B8A8_UNORM
    31: 4,   # R8G8B8A8_SNORM
    34: 4,   # R16G16_FLOAT
    41: 4,   # R32_FLOAT
    42: 4,   # R32_UINT
    49: 2,   # R8G8_UNORM
    51: 2,   # R8G8_SNORM
    54: 2,   # R16_FLOAT
    57: 2,   # R16_UINT
    61: 1,   # R8_UNORM
    62: 1,   # R8_UINT
}

_SLOT_CACHE = {}  # (slot, mtime_ns) -> rec
_TICK = 0


def _rows_layers(raw, w, h, bpp, pitch=0, layers=1):
    layers = max(1, int(layers))
    if pitch <= 0:
        pitch = len(raw) // (h * layers)
    slice_bytes = pitch * h
    if pitch < w * bpp or len(raw) < slice_bytes * layers:
        return None
    buf = np.frombuffer(raw, dtype=np.uint8, count=slice_bytes * layers)
    return buf.reshape(layers, h, pitch)[:, :, :w * bpp]


def _deinterleave_2x2(arr4):
    """Reconstruct full-res (2H, 2W, ...) from 4-slice 2x2 interleaved array (x&1)|((y&1)<<1)."""
    h, w = arr4.shape[1], arr4.shape[2]
    rest = arr4.shape[3:]
    out = np.empty((h * 2, w * 2) + rest, dtype=arr4.dtype)
    out[0::2, 0::2] = arr4[0]
    out[0::2, 1::2] = arr4[1]
    out[1::2, 0::2] = arr4[2]
    out[1::2, 1::2] = arr4[3]
    return out


def _hdr(a):
    a = np.nan_to_num(np.asarray(a, dtype='f'), nan=0.0, posinf=8.0, neginf=0.0)
    a = np.clip(a, 0.0, None)
    return np.power(a / (1.0 + a), 1.0 / 2.2)


def _oct16(u16):
    """Exact inverse of IW9 5377_geom_ps & 7653 cs_gtao 16-bit octahedral packing."""
    v = np.asarray(u16, dtype=np.int32)
    x = (v & 255).astype('f') / 127.5 - 1.0
    y = ((v >> 8) & 255).astype('f') / 127.5 - 1.0
    z = 1.0 - np.abs(x) - np.abs(y)
    nx = x - np.where(x >= 0.0, 1.0, -1.0) * np.maximum(-z, 0.0)
    ny = y - np.where(y >= 0.0, 1.0, -1.0) * np.maximum(-z, 0.0)
    n = np.stack([nx, ny, z], axis=-1)
    n /= np.maximum(np.linalg.norm(n, axis=2, keepdims=True), 1e-8)
    rgb = np.clip(n * 0.5 + 0.5, 0.0, 1.0)
    rgb *= (v != 0)[..., None]
    return rgb


def _decode_r11g11b10(rows, w, h):
    v = np.frombuffer(rows.tobytes(), dtype='<u4').reshape(h, w)
    r = ((v & 0x7FF) << 4).astype('<u2').view('<f2').astype('f')
    g = (((v >> 11) & 0x7FF) << 4).astype('<u2').view('<f2').astype('f')
    b = (((v >> 22) & 0x3FF) << 5).astype('<u2').view('<f2').astype('f')
    return np.stack([r, g, b], axis=-1)


def _decode_floatz_linear(rows, w, h):
    """Decode IW9 1920x1088 R16_FLOAT FloatZ into exact metric linear Z (meters).

    Verified by Bread AI (frame1759 EID 6422 cs_resolve_floatz_full_velocity + CBuffer 871,
    112,125-pixel check against D32S8 yields std=0.00024 in):
      - d <= 0.984375 (F >= -1.0): z_in = (F + 1.0) / 0.0138
      - d >  0.984375 (F <  -1.0): z_in = 66193.5 / max(681.333 - F, 1e-3)
      - z_m = z_in * 0.0254  (1 inch = 0.0254 m; near plane ~0.100 m)
    Note: objects closer than 1.84m (72.46 in, e.g. FPS viewmodel weapons/walls) have
    F in [-1.0, 0.0], which MUST be treated as valid near depth, NOT discarded!
    """
    f = np.frombuffer(rows.tobytes(), dtype='<f2').reshape(h, w).astype('f')
    if w >= 1600 and h >= 800:
        f = f[0::2, 0::2]
        w, h = f.shape[1], f.shape[0]
    finite = np.isfinite(f)
    valid = finite & (f < 60000.0) & (f > -65000.0)
    valid_pct = float(valid.mean() * 100.0)
    if valid_pct < 0.05:
        return None, {'valid_pct': valid_pct}

    f_safe = np.where(valid, f, 0.0)
    near_branch = f_safe < -1.0
    z_in = np.where(near_branch,
                    66193.5 / np.maximum(681.333 - f_safe, 1e-3),
                    np.maximum((f_safe + 1.0) / 0.0138, 1e-3))
    z_m = z_in * 0.0254  # meters

    zv = z_m[valid]
    p1, p50, p99 = [float(x) for x in np.percentile(zv, [1, 50, 99])]

    # Physically grounded log-distance display (near bright, far dark, sky black):
    # preserves close viewmodel/character detail AND mid/far building silhouettes.
    z_near = max(0.05, p1 * 0.85)
    z_far = max(p99 * 1.15, z_near + 0.5)
    if z_far - z_near <= 2.5:
        disp = np.where(valid, 1.0 - np.clip((z_m - z_near) / max(z_far - z_near, 1e-4), 0.0, 1.0) * 0.90, 0.0)
    else:
        scale = 2.0 / max(p50 - z_near, 0.35)
        denom = math.log1p(max(z_far - z_near, 1.0) * scale)
        norm = np.log1p(np.maximum(z_m - z_near, 0.0) * scale) / max(denom, 1e-5)
        disp = np.where(valid, 1.0 - np.clip(norm, 0.0, 1.0) * 0.92, 0.0)
    rgb = np.dstack([disp, disp, disp])
    im = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
    stats = {
        'valid_pct': round(valid_pct, 2),
        'z_min_m': round(float(zv.min()), 3),
        'z_p1_m': round(p1, 3),
        'z_p50_m': round(p50, 3),
        'z_p99_m': round(p99, 3),
        'unit': 'm',
    }
    return im, stats


def _decode_slot(ent, cap_dir=None):
    """Decode a manifest slot entry -> dict of {subkey: PIL.Image}, stats."""
    w, h, fmt = int(ent['w']), int(ent['h']), int(ent['fmt'])
    pitch = int(ent.get('pitch', 0))
    layers_dumped = int(ent.get('layers_dumped', 1))
    role = ent.get('role', 'UNKNOWN')
    bpp = BPP.get(fmt)
    if bpp is None:
        return {}, {}
    base_dir = Path(cap_dir) if cap_dir is not None else CAP
    p = base_dir / ent['file']
    if not p.is_file():
        return {}, {}
    raw = p.read_bytes()
    layer_rows = _rows_layers(raw, w, h, bpp, pitch, layers=layers_dumped)
    if layer_rows is None:
        return {}, {}
    rows = layer_rows[0]

    out = {}
    stats = {'layers_dumped': layers_dumped}

    if role == 'FLOATZ_1920' and fmt == 54:
        im, st = _decode_floatz_linear(rows, w, h)
        if im is not None:
            out['main'] = im
        return out, st

    if role == 'GEOM_NORMAL_X4' and fmt == 57:
        v = np.frombuffer(rows.tobytes(), dtype='<u2').reshape(h, w)
        nz = float((v != 0).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        if nz < 0.05:
            return {}, stats
        rgb = _oct16(v)
        out['main'] = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        return out, stats

    if role == 'GTAO_BENT_ARR4' and fmt == 42:
        # 7653 / 15187 cs_gtao: 4-slice 2x2 interleaved, hi16 = octahedral Bent Normal, lo8 = GTAO
        if layers_dumped == 4:
            arr4 = np.stack([np.frombuffer(layer_rows[i].tobytes(), dtype='<u4').reshape(h, w) for i in range(4)], axis=0)
            v = _deinterleave_2x2(arr4)
        else:
            v = np.frombuffer(rows.tobytes(), dtype='<u4').reshape(h, w)
        nz = float((v != 0).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        stats['decoded_w'] = int(v.shape[1])
        stats['decoded_h'] = int(v.shape[0])
        if nz < 0.05:
            return {}, stats
        hi16 = (v >> 16) & 0xFFFF
        gtao = (v & 0xFF).astype('f') / 255.0
        bent_rgb = _oct16(hi16)
        if bent_rgb.shape[1] >= 1600:
            bent_rgb = bent_rgb[0::2, 0::2]
            gtao = gtao[0::2, 0::2]
        out['main'] = Image.fromarray(np.uint8(np.clip(bent_rgb, 0, 1) * 255))
        out['gtao'] = Image.fromarray(np.uint8(np.clip(np.dstack([gtao, gtao, gtao]), 0, 1) * 255))
        stats['gtao_mean'] = round(float(gtao.mean()), 4)
        return out, stats

    if role == 'SUNVIS_ARR4' and fmt == 26:
        # EID 16068/16072 cs_sunvis: 4-slice 2x2 interleaved R11G11B10_FLOAT sun visibility
        if layers_dumped == 4:
            arr4 = np.stack([_decode_r11g11b10(layer_rows[i], w, h) for i in range(4)], axis=0)
            a = _deinterleave_2x2(arr4)
        else:
            a = _decode_r11g11b10(rows, w, h)
        a = np.nan_to_num(a, nan=0.0, posinf=1.0, neginf=0.0)
        nz = float((a.max(axis=2) > 1e-5).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        stats['mean_vis'] = round(float(np.clip(a[..., 0], 0.0, 1.0).mean()), 4)
        stats['decoded_w'] = int(a.shape[1])
        stats['decoded_h'] = int(a.shape[0])
        if nz < 0.05:
            return {}, stats
        vis = np.clip(a[..., 0], 0.0, 1.0)
        if vis.shape[1] >= 1600:
            vis = vis[0::2, 0::2]
        out['main'] = Image.fromarray(np.uint8(np.dstack([vis, vis, vis]) * 255))
        return out, stats

    if fmt == 26:  # R11G11B10_FLOAT (MAT_RT0, MAT_RT1, SCENE_X4, SCENE_1920)
        a = _decode_r11g11b10(rows, w, h)
        if w >= 1600 and h >= 800:
            a = a[0::2, 0::2]
        a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
        nz = float((a.max(axis=2) > 1e-5).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        stats['mean_lum'] = round(float(a.mean()), 5)
        if nz < 0.05:
            return {}, stats
        rgb = _hdr(a)
        out['main'] = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        return out, stats

    if fmt == 28:  # R8G8B8A8_UNORM (SSS_ALBEDO_ARR4)
        if layers_dumped == 4:
            arr4 = np.stack([np.frombuffer(layer_rows[i].tobytes(), dtype=np.uint8).reshape(h, w, 4) for i in range(4)], axis=0)
            v = _deinterleave_2x2(arr4)
        else:
            v = np.frombuffer(rows.tobytes(), dtype=np.uint8).reshape(h, w, 4)
        nz = float((v[..., :3].max(axis=2) > 0).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        if nz < 0.05:
            return {}, stats
        lin = (v[..., :3].astype('f') / 255.0) ** 2.0
        rgb = np.power(np.clip(lin, 0, 1), 1.0 / 2.2)
        out['main'] = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        return out, stats

    return {}, {}


def _save_png(im, fn):
    tmp = OUT / (fn + '.tmp')
    im.save(tmp, format='PNG', compress_level=1)
    tmp.replace(OUT / fn)


def _pick_best(candidates, role, key_fn=None):
    cands = [c for c in candidates if c['role'] == role]
    if not cands:
        return None
    if key_fn is None:
        key_fn = lambda c: (c.get('stats', {}).get('nz_pct', 0) >= 45.0,
                            c.get('stats', {}).get('mean_lum', 0.0),
                            c.get('stats', {}).get('nz_pct', 0.0),
                            c.get('present', 0))
    cands.sort(key=key_fn, reverse=True)
    return cands[0]


def _build_contact_sheet(decoded_slots):
    if not decoded_slots:
        return
    tiles = []
    for c in decoded_slots:
        try:
            im = Image.open(str(OUT / c['file'])).convert('RGB').resize((320, 181), Image.Resampling.BILINEAR)
        except Exception:
            continue
        dr = ImageDraw.Draw(im)
        dr.rectangle([0, 0, 320, 22], fill=(0, 0, 0))
        lbl = f"s{c['slot']:02d} {c['role']} {c['w']}x{c['h']} f{c['format']}"
        dr.text((4, 4), lbl[:44], fill=(255, 240, 140))
        tiles.append(im)
    if not tiles:
        return
    cols = min(4, len(tiles))
    rows = math.ceil(len(tiles) / cols)
    sheet = Image.new('RGB', (cols * 320, rows * 181), (10, 10, 14))
    for i, im in enumerate(tiles):
        sheet.paste(im, ((i % cols) * 320, (i // cols) * 181))
    tmp = OUT / 'v2_contact.png.tmp'
    sheet.save(tmp, format='PNG', compress_level=1)
    tmp.replace(OUT / 'v2_contact.png')


def update_once(max_age=6.0, include_all=False, cap_dir=None, out_dir=None):
    global _TICK
    _TICK += 1
    cap_base = Path(cap_dir) if cap_dir is not None else CAP
    out_base = Path(out_dir) if out_dir is not None else OUT
    out_base.mkdir(parents=True, exist_ok=True)
    manifest_path = cap_base / 'manifest.json'
    state_path = out_base / 'state.json'
    if not manifest_path.is_file():
        return False
    now0 = time.time()
    try:
        m_age = now0 - manifest_path.stat().st_mtime
        if max_age is not None and m_age > max_age:
            return False
        man = json.loads(manifest_path.read_text(encoding='utf8'))
    except Exception:
        return False

    raw_slots = man.get('slots') or []
    decoded_list = []
    slots_map = {}

    for ent in raw_slots:
        role = ent.get('role', 'UNKNOWN')
        if not include_all and role not in CORE_ROLES:
            continue
        fn_bin = ent.get('file', '')
        p = cap_base / fn_bin
        try:
            st_stat = p.stat()
            if max_age is not None and (now0 - st_stat.st_mtime) > max_age:
                continue
        except OSError:
            continue

        s = int(ent['slot'])
        cache_key = (str(cap_base), s, st_stat.st_mtime_ns)
        cached = _SLOT_CACHE.get(cache_key)
        if cached is not None and (out_base / cached['file']).is_file():
            decoded_list.append(cached)
            slots_map[str(s)] = cached
            continue

        try:
            imgs, stats = _decode_slot(ent, cap_dir=cap_base)
        except (PermissionError, OSError):
            continue
        if not imgs:
            continue

        main_fn = f'live_{role.lower()}_s{s:02d}.png'
        tmp_img = out_base / (main_fn + '.tmp')
        imgs['main'].save(tmp_img, format='PNG', compress_level=1)
        tmp_img.replace(out_base / main_fn)

        rec = {
            'file': main_fn,
            'slot': s,
            'role': role,
            'res': ent.get('res', 0),
            'format': int(ent['fmt']),
            'samples': int(ent['samples']),
            'layers_dumped': int(ent.get('layers_dumped', 1)),
            'w': int(ent['w']),
            'h': int(ent['h']),
            'present': int(ent.get('present', 0)),
            'frame': int(ent.get('frame', 0)),
            'barrier_hits': int(ent.get('barrier_hits', 0)),
            'barrier_order': int(ent.get('barrier_order', 0)),
            'rtv_sig': ent.get('rtv_sig', ''),
            'mtime': int(st_stat.st_mtime),
            'stats': stats,
        }
        if 'gtao' in imgs:
            gtao_fn = f'live_gtao_ao_s{s:02d}.png'
            tmp_g = out_base / (gtao_fn + '.tmp')
            imgs['gtao'].save(tmp_g, format='PNG', compress_level=1)
            tmp_g.replace(out_base / gtao_fn)
            rec['gtao_file'] = gtao_fn

        # Prune older cache entries for the same slot
        for k in [k for k in _SLOT_CACHE if k[0] == str(cap_base) and k[1] == s]:
            del _SLOT_CACHE[k]
        _SLOT_CACHE[cache_key] = rec
        decoded_list.append(rec)
        slots_map[str(s)] = rec

    if not decoded_list:
        return False

    # Build verified semantic F8 item mapping strictly by hardware role signature (NO index guessing!)
    items = {}

    # 04 Linear Depth <- FLOATZ_1920 (exact metric Z verified by Bread AI across 1080p & 3440x1440 DLSS)
    fz = _pick_best(decoded_list, 'FLOATZ_1920',
                    key_fn=lambda c: (c.get('stats', {}).get('valid_pct', 0) > 1.0,
                                      c.get('present', 0),
                                      c.get('stats', {}).get('valid_pct', 0)))
    if fz:
        st = fz.get('stats', {})
        items['4'] = {
            **fz,
            'title': '线性深度 · 真实捕获（FloatZ 米制）',
            'note': f"原生 R16F FloatZ · valid={st.get('valid_pct',0)}% · {st.get('z_p1_m',0)}m~{st.get('z_p99_m',0)}m",
            'status': '真实捕获',
        }

    # 05 Base Color / Diffuse SSS Input <- full-scene opaque MAT_RT1 (D = L_d * sqrt(A); not pure unlit albedo)
    rt1 = _pick_best(decoded_list, 'MAT_RT1')
    if rt1:
        items['5'] = {
            **rt1,
            'title': '漫射基底（非纯反照率） · 真实捕获（RT1）',
            'note': 'IW9 Forward+ RT1=L_d*sqrt(A)（含漫射光照，无独立全屏Albedo）',
            'status': '真实捕获(复合)',
        }

    # 06A Geometry Normal <- GEOM_NORMAL_X4 (4x MSAA R16_UINT CS-unpacked)
    gn = _pick_best(decoded_list, 'GEOM_NORMAL_X4')
    if gn:
        items['6'] = {
            **gn,
            'title': '几何法线 · 真实捕获（八面体解码）',
            'note': 'Visibility PrePass RT1 · R16_UINT 4x CS解包',
            'status': '真实捕获',
        }

    # 06B Bent Normal <- GTAO_BENT_ARR4 hi16 (cs_gtao 2x2 deinterleaved) + 09 GTAO (lo8)
    gb = _pick_best(decoded_list, 'GTAO_BENT_ARR4')
    if gb:
        tag_2x2 = '4层2x2反交错' if gb.get('layers_dumped', 1) == 4 else '单层'
        items['13'] = {
            **gb,
            'title': 'GTAO 弯曲法线（非独立着色法线） · 真实捕获',
            'note': f'cs_gtao R32_UINT(arr=4,{tag_2x2}) 高16位八面体 Bent Normal',
            'status': '真实捕获(近似)',
        }
        if gb.get('gtao_file'):
            items['9'] = {
                **gb,
                'file': gb['gtao_file'],
                'title': '环境光遮蔽（GTAO 代理） · 真实捕获',
                'note': f'cs_gtao R32_UINT(arr=4,{tag_2x2}) 低8位真实可见度',
                'status': '真实捕获(AO代理)',
            }

    # 10 Reflection / Specular Split <- full-scene opaque MAT_RT0 (H on SSS; H+D*S on non-SSS)
    rt0 = _pick_best(decoded_list, 'MAT_RT0')
    if rt0:
        items['10'] = {
            **rt0,
            'title': '高光/主光分离（非纯反射） · 真实捕获（RT0）',
            'note': 'IW9 Forward+ RT0（SSS区为纯高光H，非SSS区含H+D*S）',
            'status': '真实捕获(复合)',
        }

    # 12 Shadow <- SUNVIS_ARR4 (earliest barrier_order before MAT_RT0/RT1 = cs_sunvis, not fog upsample)
    sv_cands = [c for c in decoded_list if c['role'] == 'SUNVIS_ARR4']
    if sv_cands:
        # Prefer the earliest in-frame R11G11B10 arr=4 (cs_sunvis runs before Material Pass; fog runs after)
        sv_cands.sort(key=lambda c: (c.get('barrier_order', 999999) if c.get('barrier_order', 0) > 0 else 999999,
                                     -c.get('present', 0)))
        sv = sv_cands[0]
        tag_2x2 = '4层2x2反交错' if sv.get('layers_dumped', 1) == 4 else '单层'
        items['12'] = {
            **sv,
            'title': '太阳阴影可见度 · 真实捕获（cs_sunvis）',
            'note': f"cs_sunvis R11G11B10(arr=4,{tag_2x2}) · mean={sv.get('stats',{}).get('mean_vis',0)}",
            'status': '真实捕获',
        }

    if (out_base == OUT) and (include_all or (_TICK % 12 == 1)):
        _build_contact_sheet(decoded_list)

    # Timestamp at completion (so fast F8 freshness check sees exact finish time)
    done_ts = time.time()
    state = {
        'source': 'RESHADE_LIVE_V3',
        'updated': done_ts,
        'manifest_mtime': manifest_path.stat().st_mtime if manifest_path.is_file() else done_ts,
        'addon_present': int(man.get('present', 0)),
        'addon_frame': int(man.get('frame', 0)),
        'full_w': int(man.get('full_w', 0)),
        'full_h': int(man.get('full_h', 0)),
        'active_slots': [c['slot'] for c in decoded_list],
        'roles': sorted({c['role'] for c in decoded_list}),
        'slots': slots_map,
        'items': items,
    }
    tmp = state_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf8')
    tmp.replace(state_path)
    return True


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            update_once()
        except Exception as exc:
            print('worker error:', exc, flush=True)
        time.sleep(0.25)


if __name__ == '__main__':
    main()
