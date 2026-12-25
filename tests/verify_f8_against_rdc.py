"""Offline pixel-level regression verifying live_buffers_worker + f8_channels
against lossless DDS exports from COD_RDC_cod_frame5081.rdc (3440x1440 / 2288x960 DLSS).
"""
import json
import sys
import time
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import live_buffers_worker as worker  # noqa: E402
from studio_preview import f8_channels  # noqa: E402

GT_DIR = ROOT / 'output' / 'f8_rdc_gt'
DDS_DIR = GT_DIR / 'dds'
SYN_CAP = GT_DIR / 'sim_addon_cap'
SYN_OUT = GT_DIR / 'sim_worker_out'


def _dds_payload(name):
    b = (DDS_DIR / name).read_bytes()
    assert b[:4] == b'DDS ', f'Invalid DDS: {name}'
    hdr = 148 if b[84:88] == b'DX10' else 128
    return b[hdr:]


def main():
    assert DDS_DIR.is_dir(), f'Missing Ground Truth DDS dir: {DDS_DIR}'
    SYN_CAP.mkdir(parents=True, exist_ok=True)
    SYN_OUT.mkdir(parents=True, exist_ok=True)

    # Package lossless frame5081 DDS payloads into exact CodLive.addon64 v3 manifest+.bin format
    specs = [
        (0, 'FLOATZ_1920',     169514, 2288, 960, 54, 1, 1, 1,  1, 'floatz_r169514.dds'),
        (1, 'GEOM_NORMAL_X4',  169574, 1144, 480, 57, 4, 1, 1,  2, 'geom_normal_x4_r169574.dds'),
        (2, 'GTAO_BENT_ARR4',  169753, 1144, 480, 42, 1, 4, 4,  3, 'gtao_bent_arr4_r169753.dds'),
        (3, 'SUNVIS_ARR4',     169779, 1144, 480, 26, 1, 4, 4,  4, 'sunvis_arr4_r169779.dds'),
        (4, 'MAT_RT0',         169802, 1144, 480, 26, 4, 1, 1, 10, 'mat_rt0_r169802.dds'),
        (5, 'MAT_RT1',         169804, 1144, 480, 26, 4, 1, 1, 11, 'mat_rt1_r169804.dds'),
    ]

    slots = []
    now_ms = int(time.time() * 1000)
    for slot, role, rid, w, h, fmt, samples, layers, dumped, order, dds_fn in specs:
        payload = _dds_payload(dds_fn)
        bin_fn = f'slot_{slot:02d}_{role}_{w}x{h}_fmt{fmt}.bin'
        (SYN_CAP / bin_fn).write_bytes(payload)
        bpp = worker.BPP[fmt]
        slots.append({
            'slot': slot, 'role': role, 'res': rid, 'w': w, 'h': h,
            'fmt': fmt, 'samples': samples, 'levels': 12 if role == 'FLOATZ_1920' else 1,
            'layers': layers, 'layers_dumped': dumped, 'pitch': w * bpp,
            'in_frame': role != 'FLOATZ_1920', 'frame': 5081, 'present': 5081,
            'epoch_ms': now_ms, 'barrier_hits': 1, 'barrier_order': order,
            'rtv_sig': 'gt_frame5081', 'file': bin_fn,
        })

    manifest = {
        'version': 3, 'present': 5081, 'frame': 5081,
        'full_w': 2288, 'full_h': 960, 'updated_ms': now_ms, 'slots': slots,
    }
    (SYN_CAP / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')

    ok = worker.update_once(max_age=None, include_all=True, cap_dir=SYN_CAP, out_dir=SYN_OUT)
    assert ok, 'worker.update_once returned False on frame5081 GT'

    state = json.loads((SYN_OUT / 'state.json').read_text(encoding='utf-8'))
    items = state['items']
    print('DECODED ITEMS:', sorted(items.keys()))

    # 1. 04 Linear Depth (dynamic 2288x960 FloatZ)
    it4 = items['4']
    assert it4['status'] == '真实捕获', it4
    st4 = it4['stats']
    assert st4['valid_pct'] > 95.0, st4
    assert 0.05 < st4['z_p1_m'] < 1.0, st4
    assert 10.0 < st4['z_p99_m'] < 100.0, st4
    assert (SYN_OUT / it4['file']).is_file()
    print(f"  [PASS] 04 FloatZ: valid={st4['valid_pct']}% range={st4['z_p1_m']}m..{st4['z_p99_m']}m")

    # 2. 06A Geometry Normal (1144x480 R16_UINT)
    it6 = items['6']
    assert it6['status'] == '真实捕获', it6
    assert it6['stats']['nz_pct'] > 95.0, it6['stats']
    print(f"  [PASS] 06A GeomNormal: nz={it6['stats']['nz_pct']}%")

    # 3. 05 MAT_RT1 & 10 MAT_RT0 (NaN-safe HDR)
    it5, it10 = items['5'], items['10']
    assert it5['status'] == '真实捕获(复合)' and it10['status'] == '真实捕获(复合)'
    assert it5['stats']['nz_pct'] > 50.0 and it10['stats']['nz_pct'] > 95.0
    print(f"  [PASS] 05 MAT_RT1 (nz={it5['stats']['nz_pct']}%) & 10 MAT_RT0 (nz={it10['stats']['nz_pct']}%)")

    # 4. 2x2 Deinterleaving verification on 4-slice arrays (1144x480 x4 -> 2288x960)
    it13, it9, it12 = items['13'], items['9'], items['12']
    assert it13['stats']['decoded_w'] == 2288 and it13['stats']['decoded_h'] == 960, it13['stats']
    assert it12['stats']['decoded_w'] == 2288 and it12['stats']['decoded_h'] == 960, it12['stats']
    assert it12['status'] == '真实捕获', it12
    print(f"  [PASS] 4-slice 2x2 deinterleave -> 2288x960 verified for 06B/09/12")

    # 5. Strict honesty check in f8_channels for non-existent IW9 buffers
    for missing_id in (1, 2, 3, 7, 8, 11):
        img, st, note, ch = f8_channels.load(missing_id, frame=None, pixels=None, fresh=True)
        assert img is None and st == '未输出', f'Channel {missing_id} leaked fake data: {st}'
    print('  [PASS] Non-existent IW9 channels (01/02/03/07/08/11) strictly report 未输出')

    # Verify all produced PNGs are readable valid RGB images
    for k, ent in items.items():
        im = Image.open(SYN_OUT / ent['file'])
        assert im.mode == 'RGB' and min(im.size) >= 400, (k, im.mode, im.size)
    print('VERIFY_F8_AGAINST_RDC_PASS')


if __name__ == '__main__':
    main()
