"""Export Delta Force / UE4 GBuffer & screen-space targets from an .rdc capture via Bread IPC v2.

Writes the exact same manifest.json + perf.json + *.bin layout produced by DfLive.addon64,
enabling pixel-accurate ground-truth regression and offline F8 overlay / HTML report verification
without injecting into a running game.

Usage:
  py -3 tools/rdc_gbuffer_export.py --capture "C:\\Users\\Administrator\\Desktop\\DF_Capture\\wegame_2026.12.23_20.31.44_frame27288.rdc" --out-dir output/df_rdc_gt --run-worker --export-html
"""
import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BREAD_APP = Path(r'C:\Program Files\GraphicsDebugger-DF研究\x64\BreadDevelopment')
BREAD_MCP_HOST = Path(r'C:\Program Files\GraphicsDebugger-DF研究\replaylab\mcp_host')

DXGI_NAME_TO_CODE = {
    'R16G16B16A16_FLOAT': 10,
    'R16G16B16A16_UNORM': 11,
    'R10G10B10A2_TYPELESS': 23,
    'R10G10B10A2_UNORM': 24,
    'R11G11B10_FLOAT': 26,
    'R8G8B8A8_TYPELESS': 27,
    'R8G8B8A8_UNORM': 28,
    'R8G8B8A8_UNORM_SRGB': 29,
    'R16G16_FLOAT': 34,
    'R16G16_UNORM': 35,
    'R32_FLOAT': 41,
    'R16_FLOAT': 54,
    'R8_TYPELESS': 60,
    'R8_UNORM': 61,
    'B8G8R8A8_UNORM': 87,
    'B8G8R8A8_TYPELESS': 90,
    'B8G8R8A8_UNORM_SRGB': 91,
}

FMT_BPP = {10: 8, 11: 8, 23: 4, 24: 4, 26: 4, 27: 4, 28: 4, 29: 4, 34: 4, 35: 4, 41: 4, 54: 2, 60: 1, 61: 1, 87: 4, 90: 4, 91: 4}


def parse_dds_mip0(dds_bytes: bytes):
    """Parse a DX9/DX10 DDS file and return (w, h, dxgi_fmt_or_0, raw_mip0_bytes)."""
    if len(dds_bytes) < 128 or dds_bytes[:4] != b'DDS ':
        raise ValueError('Not a valid DDS file')
    h, w = struct.unpack_from('<II', dds_bytes, 12)
    fourcc = dds_bytes[84:88]
    if fourcc == b'DX10':
        dxgi_fmt = struct.unpack_from('<I', dds_bytes, 128)[0]
        off = 148
    else:
        dxgi_fmt = 0
        off = 128
    return w, h, dxgi_fmt, dds_bytes[off:]


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def find_or_launch_bread(capture_path: str, instance_id: str = ''):
    """Return (instance_id, launched_popen_or_None)."""
    if instance_id:
        return instance_id, None
    cap_norm = os.path.normcase(os.path.abspath(capture_path))
    inst_root = Path(os.environ['LOCALAPPDATA']) / 'ReplayLab' / 'ipc-v2' / 'instances'

    def _scan(pid_filter=None):
        if not inst_root.is_dir():
            return None
        for p in inst_root.glob('*/instance.json'):
            try:
                j = json.loads(p.read_text(encoding='utf-8'))
            except Exception:
                continue
            if j.get('stopped') or not j.get('captureLoaded'):
                continue
            jpid = int(j.get('pid', 0) or 0)
            if pid_filter is not None and jpid != pid_filter:
                continue
            if not _pid_alive(jpid):
                continue
            cp = j.get('capturePath') or ''
            if cp and os.path.normcase(os.path.abspath(cp)) == cap_norm:
                return j['instanceId']
        return None

    existing = _scan()
    if existing:
        return existing, None

    exe = BREAD_APP / 'qTinecmaTool.exe'
    if not exe.is_file():
        raise FileNotFoundError(f'Missing Bread executable: {exe}')
    proc = subprocess.Popen([str(exe), os.path.abspath(capture_path)], cwd=str(BREAD_APP))
    for _ in range(60):
        time.sleep(2.0)
        if proc.poll() is not None:
            raise RuntimeError(f'qTinecmaTool exited early with code {proc.returncode}')
        found = _scan(pid_filter=proc.pid)
        if found:
            return found, proc
    proc.terminate()
    raise TimeoutError('Timed out waiting for Bread IPC v2 capture load')


def export_from_bread(instance_id: str, out_dir: Path):
    sys.path.insert(0, str(BREAD_MCP_HOST))
    from src.ipc_client import IPCClient

    client = IPCClient(timeout=120, instance_id=instance_id)
    st = client.call('get_capture_status', {})
    texs = client.call('get_textures', {})
    tlist = texs.get('textures', texs) if isinstance(texs, dict) else texs
    tmap = {int(t['id']): t for t in tlist}

    dc = client.call('get_draw_calls', {'max_count': 20000})
    items = dc.get('draw_calls', dc.get('draws', dc.get('actions', [])))

    # 1. Discover BasePass 7-MRT (highest draw count with >=5 outputs)
    bp_sigs = {}
    for a in items:
        outs = tuple(a.get('outputs') or [])
        if len(outs) >= 5:
            rec = bp_sigs.setdefault(outs, [a['eventId'], a['eventId'], 0])
            rec[1] = a['eventId']
            rec[2] += 1
    if not bp_sigs:
        raise RuntimeError('No BasePass >=5-MRT pass found in capture')
    bp_outs, (bp_first, bp_last, bp_count) = max(bp_sigs.items(), key=lambda kv: kv[1][2])
    t0 = tmap[int(bp_outs[0])]
    full_w, full_h = int(t0['w']), int(t0['h'])

    # Discover swapchain output size
    out_w, out_h = full_w, full_h
    for t in tlist:
        if 'Swapchain' in str(t.get('name', '')):
            out_w, out_h = int(t['w']), int(t['h'])
            break

    # 2. Map roles to (role, rid, eid)
    targets = [
        ('GBUFFER_A', int(bp_outs[1]), bp_last),
        ('GBUFFER_B', int(bp_outs[2]), bp_last),
        ('GBUFFER_C', int(bp_outs[3]), bp_last),
    ]
    if len(bp_outs) >= 5:
        targets.append(('VELOCITY_BASE', int(bp_outs[4]), bp_last))
    if len(bp_outs) >= 6:
        targets.append(('GBUFFER_D', int(bp_outs[5]), bp_last))
    if len(bp_outs) >= 7:
        targets.append(('GBUFFER_E', int(bp_outs[6]), bp_last))

    # Post-lighting SceneColor (last draw writing bp_outs[0])
    sc_eids = [a['eventId'] for a in items if int(bp_outs[0]) in (a.get('outputs') or [])]
    targets.append(('SCENE_COLOR', int(bp_outs[0]), sc_eids[-1] if sc_eids else bp_last))

    # HZB (R16_FLOAT mips>=9)
    hzb_cands = [t for t in tlist if str(t.get('fmt', '')) == 'R16_FLOAT' and int(t.get('mips', 1)) >= 9 and int(t.get('w', 0)) >= 512]
    if hzb_cands:
        targets.append(('HZB_DEPTH', int(hzb_cands[-1]['id']), bp_last))

    # SSAO (R8_UNORM at internal res)
    ssao_cands = [t for t in tlist if str(t.get('fmt', '')) == 'R8_UNORM' and int(t.get('w', 0)) == full_w and int(t.get('h', 0)) == full_h]
    if ssao_cands:
        targets.append(('SSAO', int(ssao_cands[0]['id']), sc_eids[-1] if sc_eids else bp_last))

    # Post-BasePass single-RT passes: ShadowMask (BGRA8), SSR (RGBA16F), SepTrans (RGBA16F)
    post_single = {}
    for a in items:
        eid = int(a['eventId'])
        outs = a.get('outputs') or []
        if eid > bp_last and len(outs) == 1 and int(outs[0]) != int(bp_outs[0]):
            rid = int(outs[0])
            rec = post_single.setdefault(rid, [eid, eid, 0])
            rec[1] = eid
            rec[2] += 1
    shadow_cand = sorted(
        [(rid, info) for rid, info in post_single.items()
         if int(tmap.get(rid, {}).get('w', 0)) == full_w and 'B8G8R8A8' in str(tmap.get(rid, {}).get('fmt', ''))],
        key=lambda x: -x[1][2]
    )
    if shadow_cand:
        targets.append(('SHADOW_MASK', shadow_cand[0][0], shadow_cand[0][1][1]))

    # Exclude any RT0 that belongs to a secondary >=5-MRT pass (e.g. water EID 9996 RT0=R77109)
    mrt_rt0s = {int(outs[0]) for outs in bp_sigs.keys() if outs}
    hdr_post = [
        (rid, info) for rid, info in post_single.items()
        if int(tmap.get(rid, {}).get('w', 0)) == full_w
        and str(tmap.get(rid, {}).get('fmt', '')) == 'R16G16B16A16_FLOAT'
        and rid not in mrt_rt0s
    ]
    ssr_picked = None
    trans_picked = None
    for rid, info in sorted(hdr_post, key=lambda x: x[1][1]):
        if info[2] == 1 and ssr_picked is None:
            ssr_picked = (rid, info[1])
        elif info[2] >= 5:
            trans_picked = (rid, info[1])  # prefer later SeparateTranslucency over earlier SSS copy
    if ssr_picked:
        targets.append(('SSR', ssr_picked[0], ssr_picked[1]))
    if trans_picked:
        targets.append(('SEP_TRANS', trans_picked[0], trans_picked[1]))

    # Output-res combined velocity (R16G16_FLOAT at out_w x out_h)
    mv_cands = [t for t in tlist if str(t.get('fmt', '')) == 'R16G16_FLOAT' and int(t.get('w', 0)) == out_w and int(t.get('h', 0)) == out_h and 'Prior' not in str(t.get('name', ''))]
    if mv_cands:
        targets.append(('VELOCITY_COMB', int(mv_cands[0]['id']), int(items[-1]['eventId'])))

    out_dir.mkdir(parents=True, exist_ok=True)
    now_ms = int(time.time() * 1000)
    frame_num = int(st.get('frameNumber', 1) or 1)
    slots = []

    with tempfile.TemporaryDirectory(prefix='df_dds_') as dds_tmp:
        for slot_idx, (role, rid, eid) in enumerate(targets):
            tinfo = tmap.get(rid, {})
            fmt_name = str(tinfo.get('fmt', ''))
            fmt_code = DXGI_NAME_TO_CODE.get(fmt_name, 0)
            dds_path = Path(dds_tmp) / f'{role}_{rid}.dds'
            try:
                client.call('save_texture', {
                    'resource_id': rid,
                    'event_id': eid,
                    'output_path': str(dds_path),
                    'file_type': 'DDS',
                })
            except Exception as exc:
                print(f'[WARN] save_texture failed for {role} R{rid}@{eid}: {exc}')
                continue
            if not dds_path.is_file():
                continue
            w, h, dds_fmt, raw = parse_dds_mip0(dds_path.read_bytes())
            if dds_fmt:
                fmt_code = dds_fmt
            bpp = FMT_BPP.get(fmt_code, 4)
            need = w * h * bpp
            if len(raw) < need:
                print(f'[WARN] short DDS payload for {role}: {len(raw)} < {need}')
                continue
            raw_mip0 = raw[:need]
            bin_fn = f'slot_{slot_idx:02d}_{role}_{w}x{h}_fmt{fmt_code}.bin'
            (out_dir / bin_fn).write_bytes(raw_mip0)
            slots.append({
                'slot': slot_idx, 'role': role, 'res': rid,
                'w': w, 'h': h, 'src_w': w, 'src_h': h,
                'fmt': fmt_code, 'samples': 1, 'levels': int(tinfo.get('mips', 1)),
                'layers': 1, 'layers_dumped': 1, 'pitch': w * bpp,
                'in_frame': True, 'frame': frame_num, 'present': frame_num,
                'epoch_ms': now_ms, 'barrier_hits': 1, 'barrier_order': slot_idx + 1,
                'rtv_sig': f'rdc_eid_{eid}', 'file': bin_fn,
            })
            print(f'[OK] {role:<14s} R{rid:<7d} @EID {eid:<5d} -> {w}x{h} fmt={fmt_code} ({fmt_name})')

    man = {
        'version': 4, 'profile': 'df_ue4',
        'present': frame_num, 'frame': frame_num,
        'full_w': full_w, 'full_h': full_h, 'out_w': out_w, 'out_h': out_h,
        'updated_ms': now_ms, 'slots': slots,
    }
    (out_dir / 'manifest.json').write_text(json.dumps(man, indent=2), encoding='utf-8')

    # Build perf.json inventory from real capture textures & draw counts
    rt_top = []
    shadow_pool_mb = 0.0
    rt_vram_mb = 0.0
    for t in tlist:
        fmt = str(t.get('fmt', ''))
        if 'BC' in fmt or 'ASTC' in fmt:
            continue
        tw, th = int(t.get('w', 0)), int(t.get('h', 0))
        if tw < 256 and th < 256:
            continue
        is_d = ('Depth' in str(t.get('name', ''))) or fmt.startswith('D') or fmt == 'R16_TYPELESS'
        mb = float(t.get('size', 0)) / (1024.0 * 1024.0)
        if mb <= 0:
            mb = (tw * th * max(1, int(t.get('array', 1))) * 4.0) / (1024.0 * 1024.0)
        rt_vram_mb += mb
        if is_d and tw >= 512 and tw == th:
            shadow_pool_mb += mb
        rt_top.append({
            'w': tw, 'h': th, 'arr': int(t.get('array', 1)), 'mips': int(t.get('mips', 1)),
            'samples': 1, 'fmt': DXGI_NAME_TO_CODE.get(fmt, 0), 'depth': is_d, 'mb': round(mb, 2),
        })
    rt_top.sort(key=lambda r: -r['mb'])
    perf = {
        'version': 4, 'profile': 'df_ue4', 'present': frame_num, 'updated_ms': now_ms,
        'full_w': full_w, 'full_h': full_h, 'out_w': out_w, 'out_h': out_h,
        'upscale_pct': round(100.0 * full_w / max(out_w, 1), 1),
        'pixel_ratio_pct': round(100.0 * (full_w * full_h) / max(out_w * out_h, 1), 1),
        'frame_ms': 16.6, 'fps': 60.2, 'gpu_timing_enabled': False, 'addon_gpu_ms': 0.0,
        'draws': len(items), 'draws_indexed': 0, 'dispatches': sum(1 for a in items if 'Dispatch' in str(a.get('name', ''))),
        'indirect': 0, 'shadow_draws': 0, 'prepass_draws': 0,
        'basepass_draws': bp_count, 'opaque_draws': bp_count,
        'lighting_draws': max(0, len(sc_eids) - bp_count),
        'trans_draws': post_single[trans_picked[0]][2] if trans_picked else 0,
        'csm_w': 4096, 'csm_h': 4096, 'csm_cascades': sum(1 for r in rt_top if r['depth'] and r['w'] == 4096),
        'rt_count': len(rt_top), 'rt_vram_mb': round(rt_vram_mb, 2),
        'shadow_pool_mb': round(shadow_pool_mb, 2),
        'probe_3d_count': 0, 'probe_3d_vram_mb': 0.0,
        'rt_top': rt_top[:12], 'vol_3d_top': [],
    }
    (out_dir / 'perf.json').write_text(json.dumps(perf, indent=2), encoding='utf-8')
    return len(slots)


def main():
    ap = argparse.ArgumentParser(description='Export DF UE4 GBuffer ground truth from .rdc via Bread IPC v2.')
    ap.add_argument('--capture', required=True, help='Path to .rdc file')
    ap.add_argument('--instance-id', default='', help='Existing Bread IPC v2 instanceId (optional)')
    ap.add_argument('--out-dir', default=str(ROOT / 'output' / 'df_rdc_gt'), help='Output capture dir')
    ap.add_argument('--run-worker', action='store_true', help='Also run live_buffers_worker.update_once()')
    ap.add_argument('--export-html', action='store_true', help='Also export standalone HTML report')
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    inst_id, proc = find_or_launch_bread(args.capture, args.instance_id)
    try:
        n = export_from_bread(inst_id, out_dir)
        print(f'EXPORTED {n} roles -> {out_dir}')
        if args.run_worker:
            import live_buffers_worker as worker
            worker_out = out_dir / 'live_buffers'
            worker.reset_caches()
            ok = worker.update_once(max_age=None, cap_dir=out_dir, out_dir=worker_out, profile='df_ue4')
            print(f'WORKER_OK={ok} -> {worker_out / "state.json"}')
            if args.export_html and ok:
                import perf_snapshot
                html_path = perf_snapshot.export_html_report(
                    state_path=worker_out / 'state.json',
                    out_dir=out_dir,
                    tag='rdc_gt',
                )
                print(f'HTML_REPORT={html_path}')
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == '__main__':
    sys.exit(main())
