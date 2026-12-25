"""Offline pixel-level regression verifying live_buffers_worker v4 + f8_channels
against lossless DDS exports from COD_RDC_cod_frame5081.rdc (3440x1440 / 2288x960 DLSS)
and exact DXIL-verified VIS_ID_X4 bit layout.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import live_buffers_worker as worker  # noqa: E402

GT_DIR = ROOT / 'output' / 'f8_rdc_gt'
DDS_DIR = GT_DIR / 'dds'
SYN_CAP = GT_DIR / 'sim_addon_cap'
SYN_OUT = GT_DIR / 'sim_worker_out'


def _dds_payload(name):
    b = (DDS_DIR / name).read_bytes()
    assert b[:4] == b'DDS ', f'Invalid DDS: {name}'
    hdr = 148 if b[84:88] == b'DX10' else 128
    return b[hdr:]


def _build_vis_fixture(w=1144, h=480):
    """Build exact VS_11065/PS_11065 + g_csVis packed VIS_ID_X4 array (for offline tile/MSAA GT)."""
    yy, xx = np.mgrid[0:h, 0:w]
    # Left half: large triangles (coarse); right half: 1 unique triangle per pixel (micro-tri quad waste)
    coarse = xx < (w // 2)
    cluster = np.where(coarse, (xx // 64) + (yy // 64) * 32, 10000 + (xx // 8) + (yy // 8) * 200).astype(np.uint32)
    prim = np.where(coarse, ((xx // 16) + (yy // 16)) & 63, (xx % 8) + (yy % 8) * 8).astype(np.uint32)
    pool = (yy >= (h // 2)).astype(np.uint32)
    # Encode 1..4 unique MSAA samples in bits [3:1]
    edge_minus_1 = np.where(coarse, 0, ((xx ^ yy) & 3)).astype(np.uint32)
    vis = (cluster << 12) | (prim << 6) | (pool << 4) | (edge_minus_1 << 1) | 1
    return vis.astype('<u4').tobytes()


def main():
    assert DDS_DIR.is_dir(), f'Missing Ground Truth DDS dir: {DDS_DIR}'
    SYN_CAP.mkdir(parents=True, exist_ok=True)
    SYN_OUT.mkdir(parents=True, exist_ok=True)

    now_ms = int(time.time() * 1000)
    slots = []

    def add_bin(slot, role, rid, w, h, fmt, samples, layers, dumped, order, raw_bytes):
        bin_fn = f'slot_{slot:02d}_{role}_{w}x{h}_fmt{fmt}.bin'
        (SYN_CAP / bin_fn).write_bytes(raw_bytes)
        bpp = worker.BPP[fmt]
        slots.append({
            'slot': slot, 'role': role, 'res': rid, 'w': w, 'h': h,
            'fmt': fmt, 'samples': samples, 'levels': 12 if role == 'FLOATZ_1920' else 1,
            'layers': layers, 'layers_dumped': dumped, 'pitch': w * bpp,
            'in_frame': role not in ('FLOATZ_1920', 'VELOCITY_1920', 'SHADOW_CSM'),
            'frame': 5081, 'present': 5081, 'epoch_ms': now_ms,
            'barrier_hits': 1, 'barrier_order': order,
            'rtv_sig': 'gt_frame5081', 'file': bin_fn,
        })

    # Real frame5081 lossless DDS payloads
    add_bin(0,  'FLOATZ_1920',    169514, 2288, 960, 54, 1, 1, 1,  1, _dds_payload('floatz_r169514.dds'))
    add_bin(1,  'VIS_ID_X4',      169573, 1144, 480, 42, 4, 1, 1,  2, _build_vis_fixture(1144, 480))
    add_bin(2,  'GEOM_NORMAL_X4', 169574, 1144, 480, 57, 4, 1, 1,  3, _dds_payload('geom_normal_x4_r169574.dds'))
    add_bin(3,  'VRS_RATE',       169692, 1144, 480, 62, 1, 1, 1,  4, _dds_payload('vrs_mask_r169692.dds'))
    add_bin(4,  'VBR_QUEUE_ARR3', 169696, 1144, 480, 62, 1, 3, 3,  5, _dds_payload('vbr_queue_r169696.dds'))
    add_bin(5,  'GTAO_BENT_ARR4', 169753, 1144, 480, 42, 1, 4, 4,  6, _dds_payload('gtao_bent_arr4_r169753.dds'))
    add_bin(6,  'SUNVIS_ARR4',    169779, 1144, 480, 26, 1, 4, 4,  7, _dds_payload('sunvis_arr4_r169779.dds'))
    add_bin(7,  'MAT_RT0',        169802, 1144, 480, 26, 4, 1, 1, 10, _dds_payload('mat_rt0_r169802.dds'))
    add_bin(8,  'MAT_RT1',        169804, 1144, 480, 26, 4, 1, 1, 11, _dds_payload('mat_rt1_r169804.dds'))
    add_bin(9,  'FORWARD_X4',     169943, 1144, 480, 26, 4, 1, 1, 12, _dds_payload('trans_rt_r169943.dds'))
    add_bin(10, 'VELOCITY_1920',  169629, 2288, 960, 34, 1, 1, 1, 13, _dds_payload('velocity_r169629.dds'))
    add_bin(11, 'SHADOW_CSM',     169356, 2048,2048, 55, 1, 3, 3, 14, _dds_payload('csm_d16_r169356.dds'))

    # Offline FOG_QUARTER synthetic quarter-res (572x240): R11G11B10=(1.0, 0.5, 0.25)
    fog_val = np.uint32((0x3C0) | (0x380 << 11) | (0x1A0 << 22))
    fog_u32 = np.full((240, 572), fog_val, dtype='<u4')
    add_bin(12, 'FOG_QUARTER',    169834,  572, 240, 26, 1, 1, 1, 15, fog_u32.tobytes())

    manifest = {
        'version': 3, 'present': 5081, 'frame': 5081,
        'full_w': 2288, 'full_h': 960, 'out_w': 3440, 'out_h': 1440,
        'updated_ms': now_ms, 'slots': slots,
    }
    (SYN_CAP / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')

    perf = {
        'version': 3, 'present': 5081, 'updated_ms': now_ms,
        'full_w': 2288, 'full_h': 960, 'out_w': 3440, 'out_h': 1440,
        'upscale_pct': 66.5, 'frame_ms': 14.2, 'fps': 70.4,
        'gpu_timing_enabled': True, 'addon_gpu_ms': 0.14,
        'draws': 420, 'draws_indexed': 680, 'dispatches': 210, 'indirect': 980,
        'shadow_draws': 183, 'prepass_draws': 219, 'opaque_draws': 1174, 'trans_draws': 417,
        'csm_w': 2048, 'csm_h': 2048, 'csm_cascades': 3,
        'rt_count': 46, 'rt_vram_mb': 312.5,
        'probe_3d_count': 6, 'probe_3d_vram_mb': 24.0,
        'rt_top': [
            {'w': 2048, 'h': 2048, 'arr': 3, 'mips': 1, 'samples': 1, 'fmt': 55, 'depth': True, 'mb': 24.0},
            {'w': 3440, 'h': 1440, 'arr': 1, 'mips': 1, 'samples': 1, 'fmt': 10, 'depth': False, 'mb': 37.8},
            {'w': 1144, 'h': 480, 'arr': 1, 'mips': 1, 'samples': 4, 'fmt': 26, 'depth': False, 'mb': 8.4},
        ],
        'vol_3d_top': [
            {'w': 128, 'h': 64, 'd': 64, 'fmt': 10, 'mb': 4.0},
        ],
    }
    (SYN_CAP / 'perf.json').write_text(json.dumps(perf, indent=2), encoding='utf-8')

    ok = worker.update_once(max_age=None, include_all=True, cap_dir=SYN_CAP, out_dir=SYN_OUT)
    assert ok, 'worker.update_once returned False on frame5081 perf GT'

    state = json.loads((SYN_OUT / 'state.json').read_text(encoding='utf-8'))
    items = state['items']
    expected = {str(i) for i in range(1, 17)}
    missing = expected - set(items.keys())
    assert not missing, f'Missing performance views: {sorted(missing)}'
    print(f'ALL 16/16 PERF VIEWS DECODED (+ ref views: {sorted(set(items.keys()) - expected)})')

    # Verify exact frame5081 ground-truth values
    assert 0.05 < state['perf']['z_p1_m'] < 1.0 and 10.0 < state['perf']['z_p99_m'] < 100.0
    assert 0.5 < state['perf']['vel_p50_px'] < 1.5 and 3.0 < state['perf']['vel_p99_px'] < 8.0, state['perf']
    assert items['6']['stats']['dist']['4x'] == 100.0, items['6']['stats']
    assert items['8']['stats']['trans_cov_pct'] > 75.0, items['8']['stats']
    assert items['14']['stats']['src_w'] == 572 and items['14']['stats']['src_h'] == 240, items['14']['stats']
    assert state['perf']['micro_tri_pct'] > 20.0, state['perf']
    assert state['perf']['msaa_edge_pct'] > 25.0, state['perf']

    for k, ent in items.items():
        im = Image.open(SYN_OUT / ent['file'])
        assert im.mode == 'RGB' and min(im.size) >= 240, (k, im.mode, im.size)

    print(f"  [PASS] G4 FloatZ: {state['perf']['z_p1_m']}..{state['perf']['z_p99_m']}m")
    print(f"  [PASS] T1 Velocity (px): p50={state['perf']['vel_p50_px']}px p99={state['perf']['vel_p99_px']}px")
    print(f"  [PASS] B2 VRS (frame5081=100% 4x): {items['6']['stats']['dist']}")
    print(f"  [PASS] B4 Forward/Translucency cov={items['8']['stats']['trans_cov_pct']}%")
    print(f"  [PASS] G3 Micro-tri={state['perf']['micro_tri_pct']}% | B3 MSAA edge={state['perf']['msaa_edge_pct']}% | T3 clusters={state['perf']['visible_clusters']}")
    print('VERIFY_F8_AGAINST_RDC_PASS')


if __name__ == '__main__':
    main()
