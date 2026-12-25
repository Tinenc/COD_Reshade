"""Unit tests for the 16-view TA/Engine performance diagnostic suite."""
import csv
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cod_f8  # noqa: E402
import live_buffers_worker as worker  # noqa: E402
import perf_snapshot  # noqa: E402
from studio_preview import f8_channels  # noqa: E402


def test_vrs_formula():
    # Exact IW9 cs_vrs_with_vbr_batching (EID 13930) popcount mapping
    codes = np.arange(8, dtype=np.uint8)
    samples = worker.vrs_code_to_samples(codes)
    # 0->1, 1->2, 2->2, 3->3, 4->2, 5->3, 6->3, 7->4
    expected = np.array([1, 2, 2, 3, 2, 3, 3, 4], dtype=np.uint8)
    assert np.array_equal(samples, expected), f'VRS mismatch: {samples} vs {expected}'
    print('[PASS] VRS 3-bit code -> 2x2 shaded samples matches DXIL EID 13930')


def test_fixed_palettes_deterministic():
    vis = np.zeros((16, 16), dtype=np.uint32)
    vis[:, :] = (10 << 12) | (1 << 6) | 1
    imgs1, st1 = worker.compute_vis_metrics(vis)
    imgs2, st2 = worker.compute_vis_metrics(vis)
    assert st1['micro_tri_pct'] == 0.0 and st2['micro_tri_pct'] == 0.0
    assert np.array_equal(np.asarray(imgs1['g3_tri']), np.asarray(imgs2['g3_tri']))
    # Verify coarse single-triangle tile maps to fixed BLUE [59,130,246]
    px = imgs1['g3_tri'].getpixel((4, 4))
    assert px == (59, 130, 246), f'Expected fixed blue palette, got {px}'
    print('[PASS] Fixed PERF_PALETTES deterministic (never auto-stretched)')


def test_key_4_and_16_view_layout():
    assert len(f8_channels.GROUPS) == 4
    assert len(f8_channels.ORDER) == 16
    assert f8_channels.GROUP_KEYS == ('G', 'B', 'L', '4')

    ctrl = cod_f8.Controller(cod_f8.F8State(visible=True))
    assert ctrl.handle_key('4') and ctrl.state.mode == 'rail' and ctrl.state.group == 3
    assert ctrl.handle_key('g') and ctrl.state.group == 0
    assert ctrl.handle_key('b') and ctrl.state.group == 1
    assert ctrl.handle_key('l') and ctrl.state.group == 2
    assert ctrl.handle_key('4') and ctrl.state.group == 3

    # Overview keeps center transparent and exposes all 16 outer tiles
    live = {'pixel_fresh': True, 'client_fresh': True, 'client_frame': 1, 'ever_pixel': True, 'age_ms': 0, 'frozen': False}
    grid, hits = cod_f8.compose(cod_f8.F8State(visible=True, mode='grid'), 1280, 720, None, live, 1)
    assert grid.getpixel((640, 360))[3] == 0
    tile_ids = {h.value for h in hits if h.kind == 'tile'}
    assert tile_ids == set(range(1, 17)), f'Missing grid tiles: {set(range(1, 17)) - tile_ids}'
    print('[PASS] Key 4 switches to Temporal group 3 & overview exposes all 16 tiles with transparent center')


def test_vectorized_tile_exact_match():
    """Verify vectorized 8x8 tile unique-triangle count matches np.unique reference 100%."""
    rng = np.random.default_rng(42)
    h, w = 64, 96
    # Mix coarse, micro-triangle, invalid (sky), and partial tiles
    tri_id = rng.integers(0, 12, size=(h, w), dtype=np.uint32)
    # Force left strip coarse (single tri)
    tri_id[:, :32] = 7
    # Force middle strip dense (unique tri per pixel)
    yy, xx = np.mgrid[0:h, 0:32]
    tri_id[:, 32:64] = (yy * 32 + xx).astype(np.uint32) + 100
    valid = np.ones((h, w), dtype=bool)
    valid[0:16, 0:16] = False           # empty tile
    valid[16:24, 64:72] = (rng.random((8, 8)) > 0.5)  # partial tile

    vis = np.where(valid, (tri_id << 6) | 1, 0).astype(np.uint32)
    imgs, st = worker.compute_vis_metrics(vis)

    # Reference per-tile np.unique calculation
    tile = 8
    th, tw = h // tile, w // tile
    ref_bins = np.zeros((th, tw), dtype=np.uint8)
    valid_tiles = 0
    micro_tiles = 0
    for ty in range(th):
        for tx in range(tw):
            y0, y1 = ty * tile, (ty + 1) * tile
            x0, x1 = tx * tile, (tx + 1) * tile
            vm = valid[y0:y1, x0:x1]
            vc = int(vm.sum())
            if vc == 0:
                continue
            valid_tiles += 1
            ut = int(np.unique(tri_id[y0:y1, x0:x1][vm]).size)
            ppt = (vc * 4.0) / max(ut, 1)
            if ppt < 1.0:
                ref_bins[ty, tx] = 1
                micro_tiles += 1
            elif ppt <= 4.0:
                ref_bins[ty, tx] = 2
                micro_tiles += 1
            elif ppt < 16.0:
                ref_bins[ty, tx] = 3
            elif ppt < 64.0:
                ref_bins[ty, tx] = 4
            else:
                ref_bins[ty, tx] = 5
    ref_micro_pct = round(100.0 * micro_tiles / max(valid_tiles, 1), 2)
    ref_rgb = worker.PERF_PALETTES['tri_density'][np.repeat(np.repeat(ref_bins, 8, axis=0), 8, axis=1)]
    got_rgb = np.asarray(imgs['g3_tri'])
    assert np.array_equal(got_rgb, ref_rgb), 'Vectorized G3 tile map differs from np.unique reference!'
    assert st['micro_tri_pct'] == ref_micro_pct, f"{st['micro_tri_pct']} != {ref_micro_pct}"
    print('[PASS] Vectorized 8x8 tile unique-triangle count matches np.unique reference 100%')


def test_floatz_fixed_exposure():
    """Changing far-plane pixels from 25m to 180m must leave near-object (5m) brightness identical."""
    def meters_to_floatz_f16(z_m):
        z_in = z_m / 0.0254
        # Inverse of F < -1 ? 66193.5/(681.333-F) : (F+1)/0.0138
        f = np.where(z_in < 96.98, z_in * 0.0138 - 1.0, 681.333 - 66193.5 / np.maximum(z_in, 1e-3))
        return f.astype('<f2')

    z_a = np.full((64, 64), 25.0, dtype=np.float32)
    z_a[:, :32] = 5.0
    z_b = np.full((64, 64), 180.0, dtype=np.float32)
    z_b[:, :32] = 5.0

    im_a, _, _, _ = worker._decode_floatz_linear(meters_to_floatz_f16(z_a), 64, 64)
    im_b, _, _, _ = worker._decode_floatz_linear(meters_to_floatz_f16(z_b), 64, 64)
    px_a = im_a.getpixel((10, 32))[0]
    px_b = im_b.getpixel((10, 32))[0]
    assert px_a == px_b, f'FloatZ pumped on far-plane change: {px_a} vs {px_b}'
    print(f'[PASS] Fixed FloatZ exposure stable (5m pixel={px_a} unchanged across far 25m->180m)')


def test_sticky_handle_and_ema():
    worker.reset_caches()
    cands1 = [
        {'role': 'FLOATZ_1920', 'res': 1001, 'present': 100, 'stats': {'valid_pct': 95.0}},
        {'role': 'FLOATZ_1920', 'res': 1002, 'present': 102, 'stats': {'valid_pct': 96.0}},
    ]
    pick1 = worker._pick_best_sticky('unit_cap', cands1, 'FLOATZ_1920', key_fn=lambda c: (c['stats']['valid_pct'], c['present']))
    assert pick1['res'] == 1002
    # Next staggered tick: 1001 looks slightly newer, but 1002 is still healthy and <=96 presents behind
    cands2 = [
        {'role': 'FLOATZ_1920', 'res': 1001, 'present': 124, 'stats': {'valid_pct': 99.0}},
        {'role': 'FLOATZ_1920', 'res': 1002, 'present': 110, 'stats': {'valid_pct': 95.0}},
    ]
    pick2 = worker._pick_best_sticky('unit_cap', cands2, 'FLOATZ_1920', key_fn=lambda c: (c['stats']['valid_pct'], c['present']))
    assert pick2['res'] == 1002, f'Expected sticky lock on 1002, got {pick2["res"]}'

    # EMA smoothing: first tick exact, advancing tick smooths 2x spike by alpha=0.25
    raw0 = {'frame_ms': 10.0, 'draws': 1000, 'micro_tri_pct': 20.0}
    s0 = worker._smooth_kpis('unit_cap', 100, raw0, alpha=0.25)
    assert s0['frame_ms'] == 10.0 and s0['draws'] == 1000
    raw1 = {'frame_ms': 20.0, 'draws': 2000, 'micro_tri_pct': 40.0}
    s1 = worker._smooth_kpis('unit_cap', 124, raw1, alpha=0.25)
    assert s1['frame_ms'] == 12.5 and s1['draws'] == 1250 and s1['micro_tri_pct'] == 25.0, s1
    print('[PASS] Sticky handle lock prevents ping-pong & EMA smooths advancing frame spikes')


def build_synthetic_16view_capture(cap_dir, w=640, h=360):
    """Create a compact, valid synthetic 10-role live capture covering all 16+1 views."""
    cap_dir = Path(cap_dir)
    cap_dir.mkdir(parents=True, exist_ok=True)
    now_ms = int(time.time() * 1000)
    slots = []

    def add_bin(slot, role, rid, sw, sh, fmt, samples, layers, dumped, order, raw_bytes):
        fn = f'slot_{slot:02d}_{role}_{sw}x{sh}_fmt{fmt}.bin'
        (cap_dir / fn).write_bytes(raw_bytes)
        bpp = worker.BPP[fmt]
        slots.append({
            'slot': slot, 'role': role, 'res': rid, 'w': sw, 'h': sh,
            'src_w': sw, 'src_h': sh, 'fmt': fmt, 'samples': samples,
            'levels': 11 if role == 'FLOATZ_1920' else 1,
            'layers': layers, 'layers_dumped': dumped, 'pitch': sw * bpp,
            'in_frame': role != 'FLOATZ_1920', 'frame': 100, 'present': 100,
            'epoch_ms': now_ms, 'barrier_hits': 1, 'barrier_order': order,
            'rtv_sig': 'synthetic_unit', 'file': fn,
        })

    yy, xx = np.mgrid[0:h, 0:w]
    # FLOATZ_1920 (metric ramp 1m..120m)
    z_m = (1.0 + 119.0 * (yy.astype(np.float32) / max(h - 1, 1)))
    z_in = z_m / 0.0254
    fz_f16 = np.where(z_in < 96.98, z_in * 0.0138 - 1.0, 681.333 - 66193.5 / np.maximum(z_in, 1e-3)).astype('<f2')
    add_bin(0, 'FLOATZ_1920', 1001, w, h, 54, 1, 1, 1, 1, fz_f16.tobytes())

    # VIS_ID_X4 (left coarse / right micro-triangles + pool_flag + MSAA unique bits [3:1])
    coarse = xx < (w // 2)
    cluster = np.where(coarse, (xx // 64) + (yy // 64) * 16, 5000 + (xx // 8) + (yy // 8) * 100).astype(np.uint32)
    prim = np.where(coarse, ((xx // 16) + (yy // 16)) & 63, (xx % 8) + (yy % 8) * 8).astype(np.uint32)
    pool = (yy >= (h // 2)).astype(np.uint32)
    edge = np.where(coarse, 0, (xx ^ yy) & 3).astype(np.uint32)
    vis = (cluster << 12) | (prim << 6) | (pool << 4) | (edge << 1) | 1
    add_bin(1, 'VIS_ID_X4', 1002, w, h, 42, 4, 1, 1, 2, vis.astype('<u4').tobytes())

    # VRS_RATE (codes 0, 1, 3, 7)
    vrs = np.where(xx < w // 4, 0, np.where(xx < w // 2, 1, np.where(xx < 3 * w // 4, 3, 7))).astype(np.uint8)
    add_bin(2, 'VRS_RATE', 1003, w, h, 62, 1, 1, 1, 3, vrs.tobytes())

    # VBR_QUEUE_ARR3 (3 slices)
    vbr = np.full((3, h, w), 120, dtype=np.uint8)
    vbr[:, :, :w // 2] = 200
    add_bin(3, 'VBR_QUEUE_ARR3', 1004, w, h, 62, 1, 3, 3, 4, vbr.tobytes())

    # GTAO_BENT_ARR4 (1 slice, hi16 octahedral normal + lo8 GTAO)
    gtao = np.full((h, w), (0x8080 << 16) | 210, dtype='<u4')
    add_bin(4, 'GTAO_BENT_ARR4', 1005, w, h, 42, 1, 4, 1, 5, gtao.tobytes())

    # R11G11B10_FLOAT=(1.0, 0.5, 0.25)
    r11_val = np.uint32((0x3C0) | (0x380 << 11) | (0x1A0 << 22))
    r11_full = np.full((h, w), r11_val, dtype='<u4')
    add_bin(5, 'SUNVIS_ARR4', 1006, w, h, 26, 1, 4, 1, 6, r11_full.tobytes())
    add_bin(6, 'MAT_RT1', 1007, w, h, 26, 4, 1, 1, 7, r11_full.tobytes())
    add_bin(7, 'FORWARD_X4', 1008, w, h, 26, 4, 1, 1, 8, r11_full.tobytes())

    # VELOCITY_1920 (screen-pixel motion vectors)
    vel = np.empty((h, w, 2), dtype='<f2')
    vel[..., 0] = 1.5
    vel[..., 1] = 0.5
    add_bin(8, 'VELOCITY_1920', 1009, w, h, 34, 1, 1, 1, 9, vel.tobytes())

    # FOG_QUARTER (half of synthetic w/h)
    fog = np.full((h // 2, w // 2), r11_val, dtype='<u4')
    add_bin(9, 'FOG_QUARTER', 1010, w // 2, h // 2, 26, 1, 1, 1, 10, fog.tobytes())

    man = {
        'version': 3, 'present': 100, 'frame': 100,
        'full_w': w * 2, 'full_h': h * 2, 'out_w': w * 2, 'out_h': h * 2,
        'updated_ms': now_ms, 'slots': slots,
    }
    (cap_dir / 'manifest.json').write_text(json.dumps(man, indent=2), encoding='utf-8')
    perf = {
        'version': 3, 'present': 100, 'updated_ms': now_ms,
        'full_w': w * 2, 'full_h': h * 2, 'out_w': w * 2, 'out_h': h * 2,
        'upscale_pct': 100.0, 'frame_ms': 14.0, 'fps': 71.4,
        'gpu_timing_enabled': True, 'addon_gpu_ms': 0.005,
        'draws': 100, 'draws_indexed': 200, 'dispatches': 80, 'indirect': 300,
        'shadow_draws': 60, 'prepass_draws': 90, 'opaque_draws': 300, 'trans_draws': 80,
        'csm_w': 2048, 'csm_h': 2048, 'csm_cascades': 3,
        'rt_count': 42, 'rt_vram_mb': 256.0,
        'probe_3d_count': 4, 'probe_3d_vram_mb': 16.0,
        'rt_top': [
            {'w': 2048, 'h': 2048, 'arr': 3, 'mips': 1, 'samples': 1, 'fmt': 55, 'depth': True, 'mb': 24.0},
            {'w': w, 'h': h, 'arr': 1, 'mips': 1, 'samples': 4, 'fmt': 26, 'depth': False, 'mb': 8.0},
        ],
        'vol_3d_top': [
            {'w': 128, 'h': 64, 'd': 64, 'fmt': 10, 'mb': 4.0},
        ],
    }
    (cap_dir / 'perf.json').write_text(json.dumps(perf, indent=2), encoding='utf-8')


def test_worker_latency_benchmark():
    import os
    with tempfile.TemporaryDirectory(prefix='f8_bench_') as td:
        syn_cap = Path(td) / 'cap'
        syn_out = Path(td) / 'out'
        build_synthetic_16view_capture(syn_cap)

        # 1. Cold full decode of all 10 live active roles -> 16+1 views
        worker.reset_caches()
        t0 = time.perf_counter()
        assert worker.update_once(max_age=None, cap_dir=syn_cap, out_dir=syn_out)
        cold_ms = (time.perf_counter() - t0) * 1000.0
        state = json.loads((syn_out / 'state.json').read_text(encoding='utf-8'))
        assert set(str(i) for i in range(1, 17)).issubset(state['items'].keys())

        # 2. Staggered live 2-slot update (VIS_ID_X4 + VRS_RATE changed)
        man = json.loads((syn_cap / 'manifest.json').read_text(encoding='utf-8'))
        for ent in man['slots']:
            if ent['role'] in ('VIS_ID_X4', 'VRS_RATE'):
                p = syn_cap / ent['file']
                st = p.stat()
                os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        t1 = time.perf_counter()
        assert worker.update_once(max_age=None, cap_dir=syn_cap, out_dir=syn_out)
        staggered_ms = (time.perf_counter() - t1) * 1000.0

        # 3. Warm cached tick (0 slots changed)
        t2 = time.perf_counter()
        assert worker.update_once(max_age=None, cap_dir=syn_cap, out_dir=syn_out)
        warm_ms = (time.perf_counter() - t2) * 1000.0

    print(f'[BENCH] worker.update_once() cold_10={cold_ms:.1f}ms | staggered_2={staggered_ms:.1f}ms | warm_cached={warm_ms:.1f}ms')
    assert cold_ms < 600.0, f'Cold 10-role decode too slow: {cold_ms:.1f}ms'
    assert staggered_ms < 160.0, f'Staggered 2-slot tick too slow: {staggered_ms:.1f}ms'
    assert warm_ms < 12.0, f'Warm cached tick too slow: {warm_ms:.1f}ms'


def test_single_page_sidebar_fit_and_pause_key():
    live = {'pixel_fresh': True, 'client_fresh': True, 'client_frame': 1, 'ever_pixel': True, 'age_ms': 0, 'frozen': False}
    for cw, ch in ((1280, 720), (1920, 1080), (3440, 1440)):
        _s, _header, footer, gap = cod_f8._scale(cw, ch)
        _, hits = cod_f8.compose(cod_f8.F8State(visible=True, mode='single', channel=16, expanded=True), cw, ch, None, live, 1)
        ch_hits = [h for h in hits if h.kind == 'channel']
        assert len(ch_hits) == 16, f'{cw}x{ch}: expected 16 channel hits, got {len(ch_hits)}'
        assert {h.value for h in ch_hits} == set(range(1, 17))
        max_y1 = max(h.rect[3] for h in ch_hits)
        limit_y = ch - footer - gap
        assert max_y1 <= limit_y, f'{cw}x{ch}: sidebar overflow {max_y1} > {limit_y}'
    print('[PASS] Single-mode sidebar fits all 16 items on 1 page at 1280x720, 1920x1080 & 3440x1440')

    # Test P pause key toggles state.paused and freezes _stamp in _load_item
    ctrl = cod_f8.Controller(cod_f8.F8State(visible=True, mode='single', channel=4))
    assert not ctrl.state.paused
    assert ctrl.handle_key('p') and ctrl.state.paused
    cache = {'_stamp': 123456789}
    old_stamp_fn = f8_channels.real_state_stamp
    try:
        f8_channels.real_state_stamp = lambda: 999999999
        cod_f8._load_item(4, 1, None, True, cache, paused=True)
        assert cache['_stamp'] == 123456789, f'Expected frozen stamp while paused, got {cache["_stamp"]}'
        cod_f8._load_item(4, 1, None, True, cache, paused=False)
        assert cache['_stamp'] == 999999999, f'Expected stamp refresh when unpaused, got {cache["_stamp"]}'
    finally:
        f8_channels.real_state_stamp = old_stamp_fn
    assert ctrl.handle_key('p') and not ctrl.state.paused
    print('[PASS] P key toggles pause & freezes cache stamp cleanly')


def test_snapshot_export():
    tmp_out = Path(tempfile.mkdtemp(prefix='f8_snap_'))
    try:
        syn_cap = tmp_out / 'cap'
        syn_worker_out = tmp_out / 'worker_out'
        build_synthetic_16view_capture(syn_cap)
        worker.reset_caches()
        assert worker.update_once(max_age=None, cap_dir=syn_cap, out_dir=syn_worker_out)
        src_state = syn_worker_out / 'state.json'

        # 1. Full snapshot directory (PNGs + metrics.json + metrics.csv + report.html + latest_report.html)
        snap_root = tmp_out / 'snaps'
        dst = perf_snapshot.export_snapshot(state_path=src_state, out_root=snap_root, tag='unit_snap')
        assert (dst / 'metrics.json').is_file()
        assert (dst / 'metrics.csv').is_file()
        assert (dst / 'report.html').is_file()
        assert (snap_root / 'latest_report.html').is_file()
        meta = json.loads((dst / 'metrics.json').read_text(encoding='utf-8'))
        assert meta['png_count'] >= 16, meta['png_count']
        assert meta.get('html_report') == 'report.html'
        with open(dst / 'metrics.csv', encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
        names = {r['metric'] for r in rows}
        for k in ('upscale_pct', 'draws', 'rt_vram_mb', 'micro_tri_pct', 'msaa_edge_pct', 'vrs_coarse_pct', 'vel_p50_px'):
            assert k in names, f'Missing CSV metric: {k}'

        # 2. Standalone F10 Desktop-mode single-file HTML report (redirected to tmp_out)
        desk_html = perf_snapshot.export_html_report(state_path=src_state, out_dir=tmp_out, tag='unit_desk')
        assert desk_html == (tmp_out / 'COD_HQ_F8_Report_unit_desk.html')
        assert desk_html.is_file()
        size_mb = desk_html.stat().st_size / (1024.0 * 1024.0)
        assert size_mb < 15.0, f'HTML report unexpectedly large: {size_mb:.2f} MB'
        html_txt = desk_html.read_text(encoding='utf-8')
        b64_cnt = html_txt.count('data:image/png;base64,')
        assert b64_cnt >= 16, f'Expected >=16 inline Base64 PNGs, got {b64_cnt}'
        for code in ('G1', 'G2', 'G3', 'G4', 'B1', 'B2', 'B3', 'B4', 'L1', 'L2', 'L3', 'L4', 'T1', 'T2', 'T3', 'T4'):
            assert f'>{code}<' in html_txt, f'Missing view badge {code} in HTML report'
        for marker in ('REPORT_DATA', 'downloadCsv()', 'downloadJson()', 'copyMarkdown()', 'loadCompareFile(this)'):
            assert marker in html_txt, f'Missing HTML feature marker: {marker}'
        # Ensure embedded REPORT_DATA JSON contains zero unescaped </script>
        j_start = html_txt.index('const REPORT_DATA = ')
        j_end = html_txt.index('\nlet lbIdx = ', j_start)
        assert '</script' not in html_txt[j_start:j_end].lower()

        # 3. Verify F8 toast rendering does not error
        live = {'pixel_fresh': True, 'client_fresh': True, 'client_frame': 1, 'ever_pixel': True, 'age_ms': 0, 'frozen': False}
        toast_im, _ = cod_f8.compose(
            cod_f8.F8State(visible=True, mode='grid', toast_text='已保存至桌面: test.html', toast_until=time.time() + 5.0),
            1280, 720, None, live, 1,
        )
        assert toast_im.size == (1280, 720)
        print(f"[PASS] HTML report exported ({b64_cnt} inline PNGs, {size_mb:.2f} MB) + CSV/JSON ({len(rows)} rows) + toast OK")
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


if __name__ == '__main__':
    test_vrs_formula()
    test_fixed_palettes_deterministic()
    test_vectorized_tile_exact_match()
    test_floatz_fixed_exposure()
    test_sticky_handle_and_ema()
    test_key_4_and_16_view_layout()
    test_single_page_sidebar_fit_and_pause_key()
    test_snapshot_export()
    test_worker_latency_benchmark()
    print('TEST_PERF_BUFFERS_PASS')
