"""Comprehensive unit, decoder, benchmark & DF launcher E2E tests for DF UE4 GBuffer F8."""
import csv
import json
import os
import shutil
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cod_f8  # noqa: E402
import f8_launcher_gui as gui  # noqa: E402
import live_buffers_worker as worker  # noqa: E402
import perf_snapshot  # noqa: E402
from profiles import df_ue4  # noqa: E402
from studio_preview import f8_channels  # noqa: E402


def test_oct10_world_normal_roundtrip():
    """Verify exact DF BasePass RT1 10+10-bit octahedral WorldNormal encode/decode (EID 7770)."""
    rng = np.random.default_rng(123)
    v = rng.normal(size=(64, 64, 3)).astype(np.float32)
    v /= np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-6)
    # Include poles and negative-Z hemisphere explicitly
    v[0, 0] = [0.0, 0.0, 1.0]
    v[0, 1] = [0.0, 0.0, -1.0]
    v[0, 2] = [1.0, 0.0, 0.0]
    v[0, 3] = [0.0, -1.0, 0.0]

    enc = df_ue4.encode_oct10_world_normal(v)
    dec = df_ue4.decode_oct10_world_normal(enc)
    err = np.linalg.norm(v - dec, axis=-1)
    max_err = float(err.max())
    mean_err = float(err.mean())
    assert max_err < 0.01 and mean_err < 0.002, f'Oct10 err too high: mean={mean_err}, max={max_err}'
    print(f'[PASS] DF Oct10 WorldNormal round-trip exact (mean_err={mean_err:.5f}, max_err={max_err:.5f})')


def test_df_velocity_sqrt_roundtrip():
    """Verify exact DF BasePass RT4 signed-sqrt NDC velocity encode/decode (EID 7770 L848-868)."""
    vx = np.array([[-0.5, -0.05, 0.0, 0.02, 0.4]], dtype=np.float32)
    vy = np.array([[0.3, -0.12, 0.0, -0.01, -0.25]], dtype=np.float32)
    r16, g16 = df_ue4.encode_df_velocity_rg(vx, vy)
    # Zero out static pixel (0, 2) just like BasePass PS flag==0 branch
    r16[0, 2] = 0
    g16[0, 2] = 0
    dx, dy, active = df_ue4.decode_df_velocity_rg(r16, g16)
    assert not active[0, 2] and active[0, 0] and active[0, 4]
    err_x = float(np.abs(dx - vx).max())
    err_y = float(np.abs(dy - vy).max())
    assert err_x < 1e-4 and err_y < 1e-4, f'Velocity round-trip err: {err_x}, {err_y}'
    print(f'[PASS] DF Velocity sqrt-NDC round-trip exact (err_x={err_x:.6f}, err_y={err_y:.6f})')


def test_pbr_validator_and_shading_models():
    """Verify GBufferB ShadingModel palette, non-binary metallic magenta, and B3 PBR compliance."""
    h, w = 32, 64
    # GBufferB: left half DefaultLit dielectric, right half metal (with strip of 0.5 non-binary metal)
    gbb = np.zeros((h, w, 4), dtype=np.uint8)
    gbb[:, :32, 0] = 0     # dielectric
    gbb[:, :32, 1] = 128   # Specular 0.5
    gbb[:, :32, 2] = 40    # low roughness (<0.25)
    gbb[:, :32, 3] = 1     # ShadingModelID 1 = DefaultLit
    gbb[:, 32:48, 0] = 128 # non-binary metallic warning (0.5)
    gbb[:, 32:48, 2] = 180
    gbb[:, 32:48, 3] = 5   # ShadingModelID 5 = SSSProfile
    gbb[:, 48:, 0] = 255   # pure metal
    gbb[:, 48:, 2] = 90
    gbb[:, 48:, 3] = 7     # ShadingModelID 7 = Hair/M7

    imgs_b, st_b, extra_b = df_ue4.decode_gbuffer_b(gbb.tobytes(), w, h)
    assert imgs_b['g4_shading'].getpixel((4, 4)) == (46, 204, 113)    # DefaultLit green
    assert imgs_b['g4_shading'].getpixel((36, 4)) == (244, 114, 182)  # SSSProfile pink
    assert imgs_b['g4_shading'].getpixel((56, 4)) == (168, 85, 247)   # Model7 purple
    assert imgs_b['b2_metallic'].getpixel((36, 4)) == (236, 72, 153)  # magenta warning
    assert st_b['low_rough_pct'] == 50.0
    assert st_b['mid_metal_warn_pct'] == 25.0

    # GBufferC: [0:16]=too dark (<30), [16:32]=too bright (>240), [32:48]=compliant metal (200), [48:64]=dark metal (<180)
    gbc = np.full((h, w, 4), 200, dtype=np.uint8)
    gbc[:, :16, :3] = 10
    gbc[:, 16:32, :3] = 250
    gbc[:, 48:, :3] = 100
    imgs_c, st_c, _ = df_ue4.decode_gbuffer_c(gbc.tobytes(), w, h, gb_ctx=extra_b)
    assert imgs_c['b3_pbr'].getpixel((4, 4)) == (59, 130, 246)     # blue too-dark
    assert imgs_c['b3_pbr'].getpixel((20, 4)) == (239, 68, 68)     # red too-bright
    assert imgs_c['b3_pbr'].getpixel((56, 4)) == (249, 115, 22)    # orange dark-metal
    assert st_c['too_dark_pct'] == 25.0 and st_c['too_bright_pct'] == 25.0 and st_c['dark_metal_pct'] == 25.0
    print('[PASS] ShadingModel palette, non-binary metallic warning & PBR energy validator exact')


def build_synthetic_df_ue4_capture(cap_dir: Path, w=574, h=241):
    """Build a compact synthetic 13-role DF UE4 capture matching frame27288.rdc layout."""
    cap_dir = Path(cap_dir)
    cap_dir.mkdir(parents=True, exist_ok=True)
    now_ms = int(time.time() * 1000)
    slots = []

    def add_bin(slot, role, rid, sw, sh, fmt, raw_bytes, sig='synthetic_df'):
        fn = f'slot_{slot:02d}_{role}_{sw}x{sh}_fmt{fmt}.bin'
        (cap_dir / fn).write_bytes(raw_bytes)
        bpp = df_ue4.BPP[fmt]
        slots.append({
            'slot': slot, 'role': role, 'res': rid, 'w': sw, 'h': sh,
            'src_w': sw * 2, 'src_h': sh * 2, 'fmt': fmt, 'samples': 1,
            'levels': 11 if role == 'HZB_DEPTH' else 1,
            'layers': 1, 'layers_dumped': 1, 'pitch': sw * bpp,
            'in_frame': True, 'frame': 27288, 'present': 27288,
            'epoch_ms': now_ms, 'barrier_hits': 1, 'barrier_order': slot + 1,
            'rtv_sig': sig, 'file': fn,
        })

    yy, xx = np.mgrid[0:h, 0:w]
    # 0. HZB_DEPTH (R16F reversed-Z 0.0005..0.5)
    devz = (0.001 + 0.45 * (yy.astype(np.float32) / max(h - 1, 1))).astype('<f2')
    add_bin(0, 'HZB_DEPTH', 40552, w, h, 54, devz.tobytes())

    # 1. GBUFFER_A (R10G10B10A2_UNORM Oct10 normal)
    ang = (xx.astype(np.float32) / max(w, 1)) * 6.28318
    nxyz = np.stack([np.cos(ang) * 0.6, np.sin(ang) * 0.6, np.full_like(ang, 0.529)], axis=-1)
    nxyz /= np.linalg.norm(nxyz, axis=-1, keepdims=True)
    gba_u32 = df_ue4.encode_oct10_world_normal(nxyz) | (np.uint32(512 + 128) << 20)
    add_bin(1, 'GBUFFER_A', 40547, w, h, 24, gba_u32.astype('<u4').tobytes(), 'bp_rt1_gbufa')

    # 2. GBUFFER_B (R8G8B8A8_UNORM)
    gbb = np.zeros((h, w, 4), dtype=np.uint8)
    gbb[..., 0] = np.where(xx > (3 * w // 4), 255, 0)
    gbb[..., 1] = 128
    gbb[..., 2] = np.uint8(np.clip((yy * 255) // max(h, 1), 10, 245))
    gbb[..., 3] = np.where(xx < w // 2, 1, np.where(xx < 3 * w // 4, 5, 7))
    add_bin(2, 'GBUFFER_B', 40548, w, h, 28, gbb.tobytes(), 'bp_rt2_gbufb')

    # 3. GBUFFER_C (R8G8B8A8_UNORM sRGB BaseColor + MaterialAO)
    gbc = np.zeros((h, w, 4), dtype=np.uint8)
    gbc[..., 0] = np.uint8((xx * 220) // max(w, 1) + 20)
    gbc[..., 1] = np.uint8((yy * 200) // max(h, 1) + 30)
    gbc[..., 2] = 110
    gbc[..., 3] = 220
    add_bin(3, 'GBUFFER_C', 40549, w, h, 28, gbc.tobytes(), 'bp_rt3_gbufc')

    # 4. VELOCITY_BASE (R16G16B16A16_UNORM)
    vx = np.where(xx < w // 3, 0.02, 0.0).astype(np.float32)
    vy = np.where(xx < w // 3, -0.01, 0.0).astype(np.float32)
    vr, vg = df_ue4.encode_df_velocity_rg(vx, vy)
    vr = np.where(xx < w // 3, vr, 0).astype('<u2')
    vg = np.where(xx < w // 3, vg, 0).astype('<u2')
    vbase = np.stack([vr, vg, np.zeros_like(vr), np.zeros_like(vr)], axis=-1)
    add_bin(4, 'VELOCITY_BASE', 40540, w, h, 11, vbase.tobytes(), 'bp_rt4_vel')

    # 5. GBUFFER_D & 6. GBUFFER_E (B8G8R8A8_UNORM)
    gbd = np.zeros((h, w, 4), dtype=np.uint8)
    gbd[:, w // 2:, 2] = 180
    gbd[:, w // 2:, 3] = 120
    add_bin(5, 'GBUFFER_D', 40550, w, h, 87, gbd.tobytes(), 'bp_rt5_gbufd')
    gbe = np.full((h, w, 4), 210, dtype=np.uint8)
    add_bin(6, 'GBUFFER_E', 40551, w, h, 87, gbe.tobytes(), 'bp_rt6_gbufe')

    # 7. SCENE_COLOR (RGBA16F)
    sc = np.zeros((h, w, 4), dtype='<f2')
    sc[..., 0] = np.float16(0.4)
    sc[..., 1] = np.float16(0.8)
    sc[..., 2] = np.float16(0.5)
    sc[:h // 8, :w // 8, :3] = np.float16(12.0)  # HDR spike
    add_bin(7, 'SCENE_COLOR', 78622, w, h, 10, sc.tobytes(), 'bp_rt0_scenecolor')

    # 8. SHADOW_MASK (B8G8R8A8_UNORM)
    sm = np.full((h, w, 4), 240, dtype=np.uint8)
    sm[:, :w // 3, :] = 40
    add_bin(8, 'SHADOW_MASK', 76075, w, h, 87, sm.tobytes(), 'post_bp_shadowmask')

    # 9. SSAO (R8_UNORM)
    ssao = np.uint8(np.clip(80 + (yy * 170) // max(h, 1), 0, 255))
    add_bin(9, 'SSAO', 29354, w, h, 61, ssao.tobytes(), 'internal_r8_uav')

    # 10. SSR (RGBA16F)
    ssr = np.zeros((h, w, 4), dtype='<f2')
    ssr[h // 2:, :, 0] = np.float16(0.6)
    ssr[h // 2:, :, 1] = np.float16(0.9)
    ssr[h // 2:, :, 2] = np.float16(1.2)
    ssr[h // 2:, :, 3] = np.float16(0.8)
    add_bin(10, 'SSR', 40581, w, h, 10, ssr.tobytes(), 'post_bp_ssr')

    # 11. SEP_TRANS (RGBA16F)
    st = np.zeros((h, w, 4), dtype='<f2')
    st[h // 4:3 * h // 4, w // 4:3 * w // 4, :3] = np.float16(0.7)
    add_bin(11, 'SEP_TRANS', 40557, w, h, 10, st.tobytes(), 'post_bp_septrans')

    # 12. VELOCITY_COMB (R16G16_FLOAT)
    vc = np.zeros((h, w, 2), dtype='<f2')
    vc[..., 0] = np.float16(2.5)
    vc[..., 1] = np.float16(-1.0)
    add_bin(12, 'VELOCITY_COMB', 40597, w, h, 34, vc.tobytes(), 'vel_combine_f16')

    man = {
        'version': 4, 'profile': 'df_ue4', 'present': 27288, 'frame': 27288,
        'full_w': 2296, 'full_h': 964, 'out_w': 3440, 'out_h': 1440,
        'updated_ms': now_ms, 'slots': slots,
    }
    (cap_dir / 'manifest.json').write_text(json.dumps(man, indent=2), encoding='utf-8')
    perf = {
        'version': 4, 'profile': 'df_ue4', 'present': 27288, 'updated_ms': now_ms,
        'full_w': 2296, 'full_h': 964, 'out_w': 3440, 'out_h': 1440,
        'upscale_pct': 66.7, 'pixel_ratio_pct': 44.5, 'frame_ms': 11.4, 'fps': 87.7,
        'gpu_timing_enabled': True, 'addon_gpu_ms': 0.008,
        'draws': 300, 'draws_indexed': 950, 'dispatches': 92, 'indirect': 120,
        'shadow_draws': 210, 'prepass_draws': 280, 'basepass_draws': 362, 'opaque_draws': 362,
        'lighting_draws': 63, 'trans_draws': 26,
        'csm_w': 4096, 'csm_h': 4096, 'csm_cascades': 7,
        'rt_count': 68, 'rt_vram_mb': 512.0, 'shadow_pool_mb': 248.0,
        'probe_3d_count': 6, 'probe_3d_vram_mb': 24.0,
        'rt_top': [
            {'w': 4096, 'h': 4096, 'arr': 1, 'mips': 1, 'samples': 1, 'fmt': 53, 'depth': True, 'mb': 32.0},
            {'w': 2296, 'h': 964, 'arr': 1, 'mips': 1, 'samples': 1, 'fmt': 10, 'depth': False, 'mb': 16.9},
            {'w': 2296, 'h': 964, 'arr': 1, 'mips': 1, 'samples': 1, 'fmt': 24, 'depth': False, 'mb': 8.4},
        ],
        'vol_3d_top': [{'w': 160, 'h': 90, 'd': 64, 'fmt': 10, 'mb': 7.0}],
    }
    (cap_dir / 'perf.json').write_text(json.dumps(perf, indent=2), encoding='utf-8')


def test_df_ue4_worker_overlay_and_report():
    with tempfile.TemporaryDirectory(prefix='df_ue4_e2e_') as td:
        cap = Path(td) / 'cap'
        out = Path(td) / 'out'
        build_synthetic_df_ue4_capture(cap)

        worker.reset_caches()
        t0 = time.perf_counter()
        assert worker.update_once(max_age=None, cap_dir=cap, out_dir=out)
        cold_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        assert worker.update_once(max_age=None, cap_dir=cap, out_dir=out)
        warm_ms = (time.perf_counter() - t1) * 1000.0

        st_path = out / 'state.json'
        st = json.loads(st_path.read_text(encoding='utf-8'))
        assert st['profile'] == 'df_ue4'
        assert st['source'] == 'RESHADE_LIVE_DF_UE4_GBUFFER'
        for iid in range(1, 18):
            assert str(iid) in st['items'], f'Missing UE view {iid}'
            assert (out / st['items'][str(iid)]['file']).is_file()
        assert warm_ms < 15.0, f'Warm tick too slow: {warm_ms:.1f}ms'
        print(f'[BENCH] DF UE4 worker cold_13={cold_ms:.1f}ms | warm={warm_ms:.1f}ms (16+1 views OK)')

        # Overlay composition in DF UE4 profile
        f8_channels.set_profile('df_ue4')
        live = {'pixel_fresh': True, 'client_fresh': True, 'client_frame': 27288, 'ever_pixel': True, 'age_ms': 0, 'frozen': False}
        grid, hits = cod_f8.compose(cod_f8.F8State(visible=True, mode='grid'), 1920, 1080, None, live, 27288)
        assert grid.getpixel((960, 540))[3] == 0
        assert {h.value for h in hits if h.kind == 'tile'} == set(range(1, 17))

        # Standalone HTML report
        html_path = perf_snapshot.export_html_report(state_path=st_path, out_dir=Path(td), tag='df_unit')
        assert html_path.name == 'DF_UE_F8_Report_df_unit.html'
        txt = html_path.read_text(encoding='utf-8')
        assert txt.count('data:image/png;base64,') >= 17
        assert 'Delta Force · UE4 GBuffer' in txt
        assert 'GBuffer基础' in txt and 'PBR规范' in txt

        # Full snapshot folder CSV check
        snap = perf_snapshot.export_snapshot(state_path=st_path, out_root=Path(td) / 'snaps', tag='df_snap')
        with open(snap / 'metrics.csv', encoding='utf-8-sig') as f:
            cols = {r['metric'] for r in csv.DictReader(f)}
        for k in ('upscale_pct', 'pixel_ratio_pct', 'basepass_draws', 'shadow_pool_mb', 'pbr_violation_pct', 'low_rough_pct', 'ssr_cov_pct'):
            assert k in cols, f'Missing DF CSV metric: {k}'
        print(f'[PASS] DF UE4 overlay + HTML report ({html_path.name}, 17 inline PNGs) + CSV verified')


def test_df_launcher_autoheal_e2e():
    """Verify 7-step auto-heal deploys DfLive.addon64 + DfLive.fx for a DeltaForce mock dir."""
    tmp_cap = Path(tempfile.mkdtemp(prefix='df_cap_'))
    build_synthetic_df_ue4_capture(tmp_cap)
    tmp_game = Path(tempfile.mkdtemp(prefix='df_game_mock_'))
    (tmp_game / 'DeltaForceClient-Win64-Shipping.exe').write_bytes(b'MZ')

    root = tk.Tk()
    app = gui.F8LauncherApp(root)
    try:
        app.game_dir_var.set(str(tmp_game))
        app.cap_dir_var.set(str(tmp_cap))
        app.refresh_step_preview()
        root.update()
        app.one_click_launch(launch_game_override=False)
        deadline = time.monotonic() + 20.0
        while app.busy_task and time.monotonic() < deadline:
            root.update()
            time.sleep(0.08)
        assert not app.busy_task, 'DF one_click_launch timed out'
        # 新契约: DF 走双阶段注入, 不部署 dxgi 代理; Win64 只需 ReShade.ini[ADDON] + DfLive 件
        assert not (tmp_game / 'dxgi.dll').exists(), 'DF flow must not deploy dxgi proxy'
        assert not (tmp_game / 'd3d12.dll').exists(), 'DF flow must not deploy d3d12 proxy'
        for fn in ('ReShade.ini', 'DfLive.addon64', 'DfLive.fx'):
            assert (tmp_game / fn).is_file(), f'Missing deployed DF file: {fn}'
        assert '[ADDON]' in (tmp_game / 'ReShade.ini').read_text(encoding='utf-8')
        assert 'AddonPath=.' in (tmp_game / 'ReShade.ini').read_text(encoding='utf-8')
        assert gui.STAGE1_HOOK_DLL.is_file() and gui.STAGE1_HOOK_DLL.stat().st_size > 0
        assert gui.STAGE1_RESHADE_DLL.is_file() and gui.STAGE1_RESHADE_DLL.stat().st_size > 0
        assert gui.sha256_file(tmp_game / 'DfLive.addon64') == gui.sha256_file(gui.BUILD_DF_ADDON)
        assert gui.sha256_file(tmp_game / 'DfLive.fx') == gui.sha256_file(gui.SRC_DF_FX)
        time.sleep(1.4)
        root.update()
        assert app.running and set(app.procs.keys()) == {'WORKER', 'HOST', 'OVERLAY', 'WATCHER'}
        deadline = time.monotonic() + 20.0
        not_live = []
        while time.monotonic() < deadline:
            app._update_channel_cards()
            root.update()
            not_live = [f'{cid} {cname}={app.ch_cards[cid][0].cget("text")}'
                        for cid, cname, _ in gui.CORE_CHANNELS
                        if '真实' not in app.ch_cards[cid][0].cget('text')]
            if not not_live:
                break
            time.sleep(0.4)
        assert not not_live, f'DF Cards not live after 20s: {not_live}'
        app.stop_stack()
        assert app.restore_game_dir(silent=True)
        for fn in ('ReShade.ini', 'DfLive.addon64', 'DfLive.fx'):
            assert not (tmp_game / fn).exists(), f'Restore left {fn}'
        print('[PASS] DF Launcher 7-step auto-heal (双阶段注入部署 + 4 服务 + 16 cards + restore) OK')
    finally:
        app.stop_stack()
        try:
            root.destroy()
        except Exception:
            pass
        shutil.rmtree(tmp_game, ignore_errors=True)
        shutil.rmtree(tmp_cap, ignore_errors=True)


if __name__ == '__main__':
    test_oct10_world_normal_roundtrip()
    test_df_velocity_sqrt_roundtrip()
    test_pbr_validator_and_shading_models()
    test_df_ue4_worker_overlay_and_report()
    test_df_launcher_autoheal_e2e()
    print('TEST_UE_GBUFFER_PASS')
