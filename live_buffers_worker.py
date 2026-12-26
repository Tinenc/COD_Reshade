"""Decode CodLive.addon64 v3 runtime performance buffers into PNGs + state.json for F8.

Implements all 16 TA / Engine Performance Diagnostic views verified via Bread AI
DXIL disassembly on COD_RDC_cod_frame5081.rdc (2288x960 DLSS internal, 1144x480
half-res 4x MSAA, 3440x1440 output):
  Group G (Geometry & LOD):
    1  G1 Mesh Cluster LOD & distance bands (VIS_ID_X4 + FLOATZ_1920)
    2  G2 Far Proxy / Pipeline Pool (VIS_ID_X4 bit4 + Z>=35m)
    3  G3 Triangle Density / Micro-triangle 8x8 tiles (VIS_ID_X4 bits [31:6])
    4  G4 Linear Depth FloatZ (metric meters)
  Group B (Shading Cost):
    5  B1 VBR Shading Queue density (VBR_QUEUE_ARR3, arr=3)
    6  B2 Software VRS shading rate (VRS_RATE 3-bit popcount)
    7  B3 4x MSAA Edge Complexity (VIS_ID_X4 bits [3:1] lossless edge count)
    8  B4 Forward / Translucency coverage (FORWARD_X4)
  Group L (Lighting, Shadows & Probes):
    9  L1 Diffuse Irradiance Envelope & 3D Lightgrid specs (MAT_RT1 + perf.json)
    10 L2 CSM Shadow Atlas & Budget (SHADOW_CSM or SUNVIS+perf.json card)
    11 L3 Sun Visibility (SUNVIS_ARR4, 2x2 deinterleaved)
    12 L4 GTAO (GTAO_BENT_ARR4 lo8, 2x2 deinterleaved)
  Group 4 (Temporal, Upscaling & Bandwidth):
    13 T1 Motion Vectors in screen pixels (VELOCITY_1920)
    14 T2 Volumetric Fog 1/4-res nearest-neighbor (FOG_QUARTER)
    15 T3 Cluster / Draw batching granularity (VIS_ID_X4 cluster_id hash)
    16 T4 RT VRAM & Resolution Ledger card (perf.json)
  Reference view:
    17 06B GTAO Bent Normal (GTAO_BENT_ARR4 hi16)
"""
import json
import math
import os
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import profiles
from profiles import df_ue4

ROOT = Path(__file__).resolve().parent


def _cap_dir():
    for key in ('DF_LIVE_CAPTURE_DIR', 'COD_LIVE_CAPTURE_DIR'):
        env = os.environ.get(key)
        if env:
            return Path(env)
    sub = profiles.get_profile().DEFAULT_CAPTURE_SUBDIR
    return Path.home() / 'Desktop' / sub


CAP = _cap_dir()
MANIFEST = CAP / 'manifest.json'
OUT = ROOT / 'output' / 'cod_hq_live' / 'live_buffers'
STATE = OUT / 'state.json'

CORE_ROLES = {
    'FLOATZ_1920',
    'VIS_ID_X4',
    'GEOM_NORMAL_X4',
    'GTAO_BENT_ARR4',
    'SUNVIS_ARR4',
    'VRS_RATE',
    'VBR_QUEUE_ARR3',
    'FOG_QUARTER',
    'MAT_RT0',
    'MAT_RT1',
    'FORWARD_X4',
    'VELOCITY_1920',
    'SHADOW_CSM',
}

BPP = {
    10: 8,   # R16G16B16A16_FLOAT
    11: 8,   # R16G16B16A16_UNORM
    23: 4,   # R10G10B10A2_TYPELESS
    24: 4,   # R10G10B10A2_UNORM
    26: 4,   # R11G11B10_FLOAT
    27: 4,   # R8G8B8A8_TYPELESS
    28: 4,   # R8G8B8A8_UNORM
    29: 4,   # R8G8B8A8_UNORM_SRGB
    31: 4,   # R8G8B8A8_SNORM
    34: 4,   # R16G16_FLOAT
    35: 4,   # R16G16_UNORM
    41: 4,   # R32_FLOAT
    42: 4,   # R32_UINT
    49: 2,   # R8G8_UNORM
    51: 2,   # R8G8_SNORM
    54: 2,   # R16_FLOAT
    55: 2,   # D16_UNORM
    56: 2,   # R16_UNORM
    57: 2,   # R16_UINT
    60: 1,   # R8_TYPELESS
    61: 1,   # R8_UNORM
    62: 1,   # R8_UINT
    87: 4,   # B8G8R8A8_UNORM
    90: 4,   # B8G8R8A8_TYPELESS
    91: 4,   # B8G8R8A8_UNORM_SRGB
}

# Fixed, cross-project comparable palettes (RGB 0..255). Never auto-stretched.
PERF_PALETTES = {
    # G1 Mesh Cluster LOD / distance bands: LOD0..LOD4
    'lod_bands': np.array([
        [18, 22, 30],     # 0: sky / invalid
        [59, 130, 246],   # 1: LOD0 (<8m) blue
        [34, 197, 94],    # 2: LOD1 (8-20m) green
        [234, 179, 8],    # 3: LOD2 (20-45m) yellow
        [249, 115, 22],   # 4: LOD3 (45-90m) orange
        [239, 68, 68],    # 5: LOD4 (>90m) red
    ], dtype=np.uint8),
    # G3 Triangle density (full-res equivalent px/tri per 8x8 tile)
    'tri_density': np.array([
        [16, 20, 28],     # 0: empty / sky
        [239, 68, 68],    # 1: <1.0 px/tri RED (severe micro-triangle quad waste)
        [249, 115, 22],   # 2: 1-4 px/tri ORANGE
        [234, 179, 8],    # 3: 4-16 px/tri YELLOW
        [34, 197, 94],    # 4: 16-64 px/tri GREEN
        [59, 130, 246],   # 5: >64 px/tri BLUE (coarse / efficient)
    ], dtype=np.uint8),
    # B2 Software VRS shaded samples per 2x2 quad (1..4)
    'vrs_samples': np.array([
        [16, 20, 28],     # 0: unused
        [59, 130, 246],   # 1: 1 sample (2x2 coarse, saves 75%)
        [34, 197, 94],    # 2: 2 samples (1x2/2x1, saves 50%)
        [234, 179, 8],    # 3: 3 samples (mixed)
        [239, 68, 68],    # 4: 4 samples (1x1 full rate)
    ], dtype=np.uint8),
    # B3 4x MSAA unique sample count (1..4)
    'msaa_edges': np.array([
        [16, 20, 28],     # 0: unused
        [36, 52, 74],     # 1: 1 unique sample (flat interior)
        [34, 211, 238],   # 2: 2 unique samples (simple edge)
        [251, 191, 36],   # 3: 3 unique samples (corner / foliage)
        [244, 63, 94],    # 4: 4 unique samples (worst-case edge)
    ], dtype=np.uint8),
    # G2 Proxy / Pipeline pool
    'proxy_pool': np.array([
        [16, 20, 28],     # 0: sky / invalid
        [59, 130, 246],   # 1: pool 0 (near/dynamic/default)
        [45, 212, 191],   # 2: pool 1 (static/alternate pool)
        [250, 204, 21],   # 3: far-field >=35m proxy band
    ], dtype=np.uint8),
}

_SLOT_CACHE = {}
_CARD_CACHE = {}
_ROLE_LOCK = {}
_EMA_STATE = {}
_TICK = 0

_EMA_FLOAT_KEYS = (
    'frame_ms', 'fps', 'addon_gpu_ms',
    'micro_tri_pct', 'msaa_edge_pct', 'proxy_pct', 'proxy_takeover_p10_m',
    'vrs_coarse_pct', 'trans_cov_pct', 'vel_p50_px', 'vel_p99_px',
    'center_z_m', 'center_px_per_tri', 'z_p1_m', 'z_p50_m', 'z_p99_m',
    'avg_px_per_cluster',
    # DF UE4 GBuffer KPIs
    'non_default_lit_pct', 'low_rough_pct', 'metal_pct', 'mid_metal_warn_pct',
    'pbr_violation_pct', 'mat_ao_mean', 'ssao_mean', 'ssr_cov_pct',
    'overexposed_pct', 'lum_p50', 'lum_p99', 'dyn_mv_pct', 'shadow_pool_mb',
)
_EMA_INT_KEYS = (
    'draws', 'draws_indexed', 'indirect', 'dispatches',
    'shadow_draws', 'prepass_draws', 'opaque_draws', 'trans_draws',
    'basepass_draws', 'lighting_draws',
    'visible_clusters',
)


def reset_caches():
    """Clear decoder, card, sticky-role, and EMA caches."""
    _SLOT_CACHE.clear()
    _CARD_CACHE.clear()
    _ROLE_LOCK.clear()
    _EMA_STATE.clear()


def _font(size, bold=False):
    for name in (['msyhbd.ttc', 'simhei.ttf'] if bold else ['msyh.ttc', 'arial.ttf']):
        p = Path(r'C:\Windows\Fonts') / name
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), int(size))
            except Exception:
                pass
    return ImageFont.load_default()


def _rows_layers(raw, w, h, bpp, pitch=0, layers=1):
    layers = max(1, int(layers))
    if pitch <= 0:
        pitch = len(raw) // (h * layers)
    slice_bytes = pitch * h
    if pitch < w * bpp or len(raw) < slice_bytes * layers:
        return None
    buf = np.frombuffer(raw, dtype=np.uint8, count=slice_bytes * layers)
    arr = buf.reshape(layers, h, pitch)
    if pitch == w * bpp:
        return arr
    return np.ascontiguousarray(arr[:, :, :w * bpp])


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
    """Exact inverse of IW9 PS 18392 & cs_gtao 16-bit octahedral packing."""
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


def _view_2d(rows, dtype, h, w, channels=0):
    """Zero-copy typed view over contiguous rows (avoids .tobytes() allocation)."""
    arr = rows.view(dtype) if rows.flags.c_contiguous else np.ascontiguousarray(rows).view(dtype)
    return arr.reshape((h, w, channels) if channels else (h, w))


def _decode_r11g11b10(rows, w, h):
    v = _view_2d(rows, '<u4', h, w)
    r = ((v & 0x7FF) << 4).astype('<u2').view('<f2').astype('f')
    g = (((v >> 11) & 0x7FF) << 4).astype('<u2').view('<f2').astype('f')
    b = (((v >> 22) & 0x3FF) << 5).astype('<u2').view('<f2').astype('f')
    return np.stack([r, g, b], axis=-1)


def _hsv_to_rgb(h, s, v):
    h6 = (np.asarray(h, dtype='f') % 1.0) * 6.0
    r = np.clip(np.abs(h6 - 3.0) - 1.0, 0.0, 1.0)
    g = np.clip(2.0 - np.abs(h6 - 2.0), 0.0, 1.0)
    b = np.clip(2.0 - np.abs(h6 - 4.0), 0.0, 1.0)
    rgb = np.stack([r, g, b], axis=-1)
    return v[..., None] * (1.0 - s[..., None] * (1.0 - rgb))


_CLUSTER_LUT = np.uint8(
    np.clip(
        _hsv_to_rgb(
            (np.arange(256, dtype=np.float32) * 0.61803398875) % 1.0,
            np.full(256, 0.72, dtype=np.float32),
            np.full(256, 0.90, dtype=np.float32),
        ),
        0.0,
        1.0,
    ) * 255
)


def _thermal_rgb(t):
    """Fixed blue -> cyan -> green -> yellow -> red thermal ramp for t in [0, 1]."""
    t = np.clip(t, 0.0, 1.0)
    r = np.clip(1.5 - np.abs(4.0 * t - 3.0), 0.0, 1.0)
    g = np.clip(1.5 - np.abs(4.0 * t - 2.0), 0.0, 1.0)
    b = np.clip(1.5 - np.abs(4.0 * t - 1.0), 0.0, 1.0)
    return np.stack([r, g, b], axis=-1)


def vrs_code_to_samples(codes):
    """Exact IW9 cs_vrs_with_vbr_batching (EID 13930) 3-bit VRS code -> 2x2 shaded samples (1..4)."""
    c = np.asarray(codes, dtype=np.uint8) & 7
    mask = np.where(c == 7, 15, ((c << 1) & 14) | 1).astype(np.uint8)
    pop = ((mask & 1) + ((mask >> 1) & 1) + ((mask >> 2) & 1) + ((mask >> 3) & 1)).astype(np.uint8)
    return pop


def _compute_floatz_meters(rows, w, h):
    f = _view_2d(rows, '<f2', h, w)
    if w >= 1600 and h >= 800:
        f = f[0::2, 0::2]
    f = f.astype('f')
    valid = np.isfinite(f) & (f < 60000.0) & (f > -65000.0)
    f_safe = np.where(valid, f, 0.0)
    z_in = np.where(f_safe < -1.0,
                    66193.5 / np.maximum(681.333 - f_safe, 1e-3),
                    np.maximum((f_safe + 1.0) / 0.0138, 1e-3))
    z_m = z_in * 0.0254
    return z_m, valid


def _decode_floatz_linear(rows, w, h):
    z_m, valid = _compute_floatz_meters(rows, w, h)
    valid_pct = float(valid.mean() * 100.0)
    if valid_pct < 0.05:
        return None, {}, None, None

    zv = z_m[valid]
    p1, p50, p99 = [float(x) for x in np.percentile(zv, [1, 50, 99])]
    # Fixed physical logarithmic exposure curve (0.15m .. 200m): prevents brightness pumping on camera turn
    z_near = 0.15
    z_far = 200.0
    mid_scale = 0.35
    denom = math.log1p((z_far - z_near) * mid_scale)
    norm = np.log1p(np.maximum(z_m - z_near, 0.0) * mid_scale) / denom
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
    return im, stats, z_m, valid


def compute_vis_metrics(vis_u32, z_m=None, z_valid=None):
    """Pure-NumPy decoder for VIS_ID_X4 (verified on EID 11065 VS 18390 + PS 18392).

    Returns dict of images {'g1_lod', 'g2_proxy', 'g3_tri', 'b3_msaa', 't3_cluster'} and stats.
    """
    h, w = vis_u32.shape
    valid = (vis_u32 & 1) == 1
    valid_pct = float(valid.mean() * 100.0)
    if valid_pct < 0.05:
        return {}, {'valid_pct': round(valid_pct, 2)}

    cluster_id = vis_u32 >> 12
    tri_uid = vis_u32 >> 6
    pool_flag = (vis_u32 >> 4) & 1

    # B3: 4x MSAA unique sample count packed into bits [3:1] by g_csVis
    packed_edges = (vis_u32 >> 1) & 3
    if packed_edges.max() > 0:
        uniq_samples = np.where(valid, packed_edges + 1, 0).astype(np.uint8)
    else:
        # Offline raw DDS fallback (bits [3:1] are 0): approximate edge count via 4-neighbor diff
        diff = np.zeros((h, w), dtype=np.uint8)
        diff[:, :-1] += (tri_uid[:, :-1] != tri_uid[:, 1:])
        diff[:, 1:] += (tri_uid[:, 1:] != tri_uid[:, :-1])
        diff[:-1, :] += (tri_uid[:-1, :] != tri_uid[1:, :])
        diff[1:, :] += (tri_uid[1:, :] != tri_uid[:-1, :])
        uniq_samples = np.where(valid, np.clip(1 + (diff > 0) + (diff >= 2) + (diff >= 3), 1, 4), 0).astype(np.uint8)

    msaa_edge_pct = float((uniq_samples[valid] > 1).mean() * 100.0)
    b3_rgb = PERF_PALETTES['msaa_edges'][np.clip(uniq_samples, 0, 4)]

    # G3: 8x8 tile triangle density (vectorized NumPy unique count, ~90x faster than Python loop)
    tile = 8
    th, tw = h // tile, w // tile
    tri_crop = tri_uid[:th * tile, :tw * tile]
    val_crop = valid[:th * tile, :tw * tile]
    sentinel = np.uint32(0xFFFFFFFF)
    tri_masked = np.where(val_crop, tri_crop, sentinel)
    blocks = tri_masked.reshape(th, tile, tw, tile).transpose(0, 2, 1, 3).reshape(th, tw, tile * tile)
    val_blocks = val_crop.reshape(th, tile, tw, tile).transpose(0, 2, 1, 3).reshape(th, tw, tile * tile)
    vcount = val_blocks.sum(axis=-1, dtype=np.int32)
    s_blocks = np.sort(blocks, axis=-1)
    utris = (s_blocks[..., 0] != sentinel).astype(np.int32) + (
        (s_blocks[..., 1:] != s_blocks[..., :-1]) & (s_blocks[..., 1:] != sentinel)
    ).sum(axis=-1, dtype=np.int32)

    px_per_tri_tile = np.where(vcount > 0, (vcount.astype(np.float32) * 4.0) / np.maximum(utris, 1), 0.0).astype(np.float32)
    tri_bins = np.zeros((th, tw), dtype=np.uint8)
    has_val = vcount > 0
    tri_bins = np.where(~has_val, 0,
                        np.where(px_per_tri_tile < 1.0, 1,
                                 np.where(px_per_tri_tile <= 4.0, 2,
                                          np.where(px_per_tri_tile < 16.0, 3,
                                                   np.where(px_per_tri_tile < 64.0, 4, 5))))).astype(np.uint8)
    valid_tiles = int(has_val.sum())
    red_orange_tiles = int(((tri_bins == 1) | (tri_bins == 2)).sum())

    tri_full = np.repeat(np.repeat(tri_bins, tile, axis=0), tile, axis=1)
    tri_map = np.zeros((h, w), dtype=np.uint8)
    tri_map[:tri_full.shape[0], :tri_full.shape[1]] = tri_full
    g3_rgb = PERF_PALETTES['tri_density'][tri_map]
    micro_tri_pct = float(100.0 * red_orange_tiles / max(valid_tiles, 1))

    # Match depth dimensions if provided
    z_aligned = None
    if z_m is not None:
        if z_m.shape == (h, w):
            z_aligned = z_m
        else:
            yi = np.linspace(0, z_m.shape[0] - 1, h).astype(np.int32)
            xi = np.linspace(0, z_m.shape[1] - 1, w).astype(np.int32)
            z_aligned = z_m[np.ix_(yi, xi)]

    # T3: Cluster / Draw batching granularity (fast integer Knuth hash + 256-entry LUT)
    valid_clusters = cluster_id[valid]
    if z_aligned is None:
        uniq_clusters, inv = np.unique(valid_clusters, return_inverse=True)
    else:
        uniq_clusters = np.unique(valid_clusters)
        inv = None
    n_clusters = int(uniq_clusters.size)
    avg_px_cluster = float((valid.sum() * 4.0) / max(n_clusters, 1))
    lut_idx = (((cluster_id.astype(np.uint64) * np.uint64(2654435761)) >> np.uint64(24)) & np.uint64(0xFF)).astype(np.uint8)
    t3_u8 = np.where(valid[..., None], _CLUSTER_LUT[lut_idx], np.uint8(20))

    # G1: Mesh Cluster LOD / Distance Bands + cluster silhouette borders
    lod_band = np.zeros((h, w), dtype=np.uint8)
    if z_aligned is not None:
        lod_band = np.where(
            ~valid, 0,
            np.where(z_aligned < 8.0, 1,
                     np.where(z_aligned < 20.0, 2,
                              np.where(z_aligned < 45.0, 3,
                                       np.where(z_aligned < 90.0, 4, 5))))
        ).astype(np.uint8)
    else:
        # Fallback when FloatZ absent: bucket by cluster screen pixel coverage
        counts = np.bincount(inv)
        px_per_c = np.zeros(n_clusters, dtype=np.float32)
        px_per_c[:] = counts * 4.0
        cl_map = np.zeros((h, w), dtype=np.float32)
        cl_map[valid] = px_per_c[inv]
        lod_band = np.where(
            ~valid, 0,
            np.where(cl_map >= 4000, 1,
                     np.where(cl_map >= 1000, 2,
                              np.where(cl_map >= 250, 3,
                                       np.where(cl_map >= 64, 4, 5))))
        ).astype(np.uint8)
    g1_rgb = PERF_PALETTES['lod_bands'][lod_band].copy()
    # Darken cluster edges for readability
    c_edge = np.zeros((h, w), dtype=bool)
    c_edge[:, :-1] |= (cluster_id[:, :-1] != cluster_id[:, 1:]) & valid[:, :-1]
    c_edge[:-1, :] |= (cluster_id[:-1, :] != cluster_id[1:, :]) & valid[:-1, :]
    g1_rgb[c_edge] = (g1_rgb[c_edge] * 0.45).astype(np.uint8)

    # G2: Far Proxy / Pipeline Pool (bit 4 + far field >=35m)
    proxy_band = np.where(~valid, 0, np.where(pool_flag == 1, 2, 1)).astype(np.uint8)
    proxy_takeover_p10_m = 0.0
    if z_aligned is not None:
        far_mask = valid & (z_aligned >= 35.0)
        proxy_band = np.where(far_mask, 3, proxy_band).astype(np.uint8)
        pool1_mask = valid & (pool_flag == 1)
        if pool1_mask.any():
            proxy_takeover_p10_m = float(np.percentile(z_aligned[pool1_mask], 10))
        elif far_mask.any():
            proxy_takeover_p10_m = float(np.percentile(z_aligned[far_mask], 10))
    proxy_pct = float(((proxy_band[valid] >= 2).mean()) * 100.0)
    g2_rgb = PERF_PALETTES['proxy_pool'][proxy_band]

    # Crosshair readout at screen center
    cy, cx = h // 2, w // 2
    c_valid = bool(valid[cy, cx])
    c_cluster = int(cluster_id[cy, cx]) if c_valid else -1
    c_z_m = round(float(z_aligned[cy, cx]), 2) if (z_aligned is not None and c_valid) else 0.0
    c_ppt = round(float(px_per_tri_tile[min(cy // tile, th - 1), min(cx // tile, tw - 1)]), 2) if c_valid else 0.0
    c_cluster_px = int((cluster_id == c_cluster).sum() * 4) if c_valid else 0

    imgs = {
        'g1_lod': Image.fromarray(g1_rgb),
        'g2_proxy': Image.fromarray(g2_rgb),
        'g3_tri': Image.fromarray(g3_rgb),
        'b3_msaa': Image.fromarray(b3_rgb),
        't3_cluster': Image.fromarray(t3_u8),
    }
    stats = {
        'valid_pct': round(valid_pct, 2),
        'visible_clusters': n_clusters,
        'avg_px_per_cluster': round(avg_px_cluster, 1),
        'micro_tri_pct': round(micro_tri_pct, 2),
        'msaa_edge_pct': round(msaa_edge_pct, 2),
        'proxy_pct': round(proxy_pct, 2),
        'proxy_takeover_p10_m': round(proxy_takeover_p10_m, 1),
        'center_valid': c_valid,
        'center_cluster_id': c_cluster,
        'center_cluster_px': c_cluster_px,
        'center_px_per_tri': c_ppt,
        'center_z_m': c_z_m,
        'lod_band_pct': {
            f'LOD{i}': round(float((lod_band[valid] == i + 1).mean() * 100.0), 1)
            for i in range(5)
        },
    }
    return imgs, stats


def _render_csm_card(sunvis_img, perf):
    """Render L2 CSM Shadow Budget & Cascade Diagnostic card (safe live fallback for D16)."""
    w, h = 960, 404
    im = Image.new('RGB', (w, h), (12, 18, 28))
    if sunvis_img is not None:
        bg = sunvis_img.resize((w, h), Image.Resampling.BILINEAR).convert('L')
        arr = np.asarray(bg, dtype=np.float32) / 255.0
        gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
        gy = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :]))
        edge = np.clip((gx + gy) * 6.0, 0.0, 1.0)
        base = np.dstack([arr * 0.25 + edge * 0.9, arr * 0.28 + edge * 0.55, arr * 0.35 + edge * 0.15])
        im = Image.fromarray(np.uint8(np.clip(base, 0, 1) * 255))
    dr = ImageDraw.Draw(im)
    dr.rectangle([16, 16, w - 16, 118], fill=(10, 18, 28), outline=(58, 92, 128), width=2)
    f_t = _font(22, bold=True)
    f_b = _font(17)
    cw, ch_ = perf.get('csm_w', 2048), perf.get('csm_h', 2048)
    cas = perf.get('csm_cascades', 3)
    sd = perf.get('shadow_draws', 0)
    mb = round((cw * ch_ * 2 * max(cas, 1)) / (1024.0 * 1024.0), 1)
    dr.text((32, 28), f'CSM 阴影图集规格: {cw}x{ch_} x {cas} 级联 (D16) ≈ {mb} MB', fill=(250, 204, 21), font=f_t)
    dr.text((32, 68), f'Shadow Pass Draws: {sd}  ·  背景叠加: SunVis 接触半影导数 (避免直拷 D16 触发 D12 崩溃)', fill=(180, 210, 240), font=f_b)
    return im


def _render_rt_ledger(perf, full_w, full_h):
    """Render T4 RT VRAM & Resolution Ledger visual card from perf.json."""
    w, h = 960, 480
    im = Image.new('RGB', (w, h), (11, 16, 24))
    dr = ImageDraw.Draw(im)
    f_h = _font(22, bold=True)
    f_m = _font(15, bold=True)
    f_s = _font(13)

    ow, oh = perf.get('out_w', 0) or 3440, perf.get('out_h', 0) or 1440
    iw, ih = perf.get('full_w', 0) or full_w or 0, perf.get('full_h', 0) or full_h or 0
    up = perf.get('upscale_pct', round(100.0 * iw / ow, 1) if (ow and iw) else 0.0)
    rt_mb = perf.get('rt_vram_mb', 0.0)
    rt_cnt = perf.get('rt_count', 0)
    p3d_mb = perf.get('probe_3d_vram_mb', 0.0)
    p3d_cnt = perf.get('probe_3d_count', 0)
    draws = perf.get('draws', 0) + perf.get('draws_indexed', 0) + perf.get('indirect', 0)
    disp = perf.get('dispatches', 0)
    fms = perf.get('frame_ms', 0.0)

    dr.text((20, 14), 'T4  RT 显存与分辨率账本', fill=(52, 211, 153), font=f_h)
    dr.text((20, 48), f'内部分辨率 {iw}x{ih}  ->  输出 {ow}x{oh} ({up:.1f}%)   |   Frame: {fms:.1f}ms   |   Draw/Ind: {draws}  Dispatch: {disp}', fill=(220, 232, 248), font=f_m)
    dr.text((20, 74), f'屏幕级/UAV RT: {rt_cnt} 张 · {rt_mb:.1f} MB    |    3D Probe/体积纹理: {p3d_cnt} 张 · {p3d_mb:.1f} MB', fill=(251, 191, 36), font=f_m)
    dr.line([20, 102, w - 20, 102], fill=(42, 62, 86), width=2)

    rts = perf.get('rt_top') or []
    max_mb = max([float(x.get('mb', 1.0)) for x in rts] + [1.0])
    y = 116
    for idx, r in enumerate(rts[:9]):
        mb = float(r.get('mb', 0.0))
        bw = int((w - 380) * (mb / max_mb))
        tag = 'D' if r.get('depth') else 'C'
        lbl = f"{r.get('w',0):4d}x{r.get('h',0):<4d} a{r.get('arr',1)} s{r.get('samples',1)} f{r.get('fmt',0):<2d} [{tag}]"
        dr.text((20, y), lbl, fill=(195, 210, 228), font=f_s)
        col = (249, 115, 22) if r.get('samples', 1) > 1 else ((96, 165, 250) if r.get('depth') else (52, 211, 153))
        dr.rectangle([280, y + 2, 280 + max(4, bw), y + 18], fill=col)
        dr.text((290 + max(4, bw), y), f'{mb:.1f} MB', fill=(235, 242, 250), font=f_s)
        y += 28

    vols = perf.get('vol_3d_top') or []
    if vols:
        y = max(y + 8, 382)
        dr.line([20, y - 4, w - 20, y - 4], fill=(42, 62, 86), width=1)
        summary = '  |  '.join(f"{v.get('w',0)}x{v.get('h',0)}x{v.get('d',1)} ({v.get('mb',0):.1f}MB)" for v in vols[:4])
        dr.text((20, y + 4), f'3D Probe/体积: {summary}', fill=(147, 197, 253), font=f_s)
    elif not rts:
        dr.text((20, 140), '暂无 rt_top 明细（待运行时 perf.json 写入）', fill=(148, 163, 184), font=f_m)
    return im


def _save_png(im, out_base, fn):
    tmp = out_base / (fn + '.tmp')
    im.save(tmp, format='PNG', compress_level=1)
    tmp.replace(out_base / fn)


def _decode_slot(ent, cap_dir, z_ctx=None):
    """Decode a manifest slot entry -> dict of {subkey: PIL.Image}, stats, extra."""
    w, h, fmt = int(ent['w']), int(ent['h']), int(ent['fmt'])
    pitch = int(ent.get('pitch', 0))
    layers_dumped = int(ent.get('layers_dumped', 1))
    role = ent.get('role', 'UNKNOWN')
    bpp = BPP.get(fmt)
    if bpp is None:
        return {}, {}, {}
    p = Path(cap_dir) / ent['file']
    if not p.is_file():
        return {}, {}, {}
    raw = p.read_bytes()
    layer_rows = _rows_layers(raw, w, h, bpp, pitch, layers=layers_dumped)
    if layer_rows is None:
        return {}, {}, {}
    rows = layer_rows[0]

    out = {}
    stats = {'layers_dumped': layers_dumped}
    extra = {}

    if role == 'FLOATZ_1920' and fmt == 54:
        im, st, z_m, z_valid = _decode_floatz_linear(rows, w, h)
        if im is not None:
            out['main'] = im
            extra['z_m'] = z_m
            extra['z_valid'] = z_valid
        return out, st, extra

    if role == 'VIS_ID_X4' and fmt == 42:
        vis_u32 = _view_2d(rows, '<u4', h, w)
        imgs, st = compute_vis_metrics(vis_u32, *(z_ctx if z_ctx else (None, None)))
        return imgs, st, {}

    if role == 'VRS_RATE' and fmt == 62:
        codes = _view_2d(rows, np.uint8, h, w) & 7
        samples = vrs_code_to_samples(codes)
        rgb = PERF_PALETTES['vrs_samples'][np.clip(samples, 0, 4)]
        out['main'] = Image.fromarray(rgb)
        coarse_pct = float((samples < 4).mean() * 100.0)
        stats.update({
            'vrs_coarse_pct': round(coarse_pct, 2),
            'dist': {f'{k}x': round(float((samples == k).mean() * 100.0), 1) for k in (1, 2, 3, 4)},
        })
        return out, stats, {}

    if role == 'VBR_QUEUE_ARR3' and fmt == 62:
        if layers_dumped >= 3:
            arr3 = np.stack([_view_2d(layer_rows[i], np.uint8, h, w) for i in range(3)], axis=0)
        else:
            arr3 = _view_2d(rows, np.uint8, h, w).reshape(1, h, w)
        active = (arr3 > 0).sum(axis=0).astype('f') / float(arr3.shape[0])
        nz_pct = float((active > 0).mean() * 100.0)
        # Mix active slice occupancy with normalized byte intensity so structure is visible
        inten = arr3.astype('f').mean(axis=0) / 255.0
        heat = np.clip(0.55 * active + 0.45 * inten, 0.0, 1.0)
        rgb = _thermal_rgb(heat)
        out['main'] = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        stats.update({
            'nz_pct': round(nz_pct, 2),
            'slice_nz': [round(float((arr3[i] > 0).mean() * 100.0), 1) for i in range(arr3.shape[0])],
        })
        return out, stats, {}

    if role == 'VELOCITY_1920' and fmt == 34:
        # Verified on COD_RDC_cod_frame5081.rdc: units are directly screen pixels!
        vel = _view_2d(rows, '<f2', h, w, 2)
        if w >= 1600 and h >= 800:
            vel = vel[0::2, 0::2]
        vel = vel.astype('f')
        fin = np.isfinite(vel).all(axis=-1)
        vx = np.where(fin, vel[..., 0], 0.0)
        vy = np.where(fin, vel[..., 1], 0.0)
        mag = np.sqrt(vx * vx + vy * vy)
        ang = (np.arctan2(vy, vx) / (2.0 * math.pi)) + 0.5
        val = np.clip(mag / 8.0, 0.0, 1.0)
        rgb = _hsv_to_rgb(ang, np.full_like(ang, 0.90), val)
        # Highlight static / zero-MV pixels subtly in dark navy
        zero_mask = (mag < 0.05) & fin
        rgb[zero_mask] = [0.06, 0.09, 0.16]
        out['main'] = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        mv = mag[fin]
        p50, p99 = (float(np.percentile(mv, 50)), float(np.percentile(mv, 99))) if mv.size else (0.0, 0.0)
        stats.update({
            'finite_pct': round(float(fin.mean() * 100.0), 2),
            'zero_mv_pct': round(float(zero_mask.mean() * 100.0), 2),
            'vel_p50_px': round(p50, 3),
            'vel_p99_px': round(p99, 3),
            'unit': 'px',
        })
        return out, stats, {}

    if role == 'FOG_QUARTER' and fmt == 26:
        a = _decode_r11g11b10(rows, w, h)
        a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
        nz = float((a.max(axis=2) > 1e-5).mean() * 100.0)
        rgb = _hdr(a)
        # Nearest-neighbor upscale to intentionally expose 1/4-res raymarching blocks
        im_q = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        out['main'] = im_q.resize((w * 2, h * 2), Image.Resampling.NEAREST)
        stats.update({'nz_pct': round(nz, 2), 'src_w': w, 'src_h': h})
        return out, stats, {}

    if role == 'SHADOW_CSM' and fmt in (55, 56):
        n_sl = min(3, layers_dumped)
        panels = []
        nz_list = []
        for i in range(n_sl):
            d16_u = _view_2d(layer_rows[i], '<u2', h, w)
            nz_list.append(round(float((d16_u > 0).mean() * 100.0), 1))
            d16_u8 = (d16_u >> 8).astype(np.uint8)
            im_c = Image.fromarray(d16_u8, mode='L').resize((320, 320), Image.Resampling.BILINEAR).convert('RGB')
            dr = ImageDraw.Draw(im_c)
            dr.rectangle([0, 0, 150, 22], fill=(0, 0, 0))
            dr.text((6, 4), f'CSM C{i} ({nz_list[-1]}%)', fill=(250, 204, 21))
            panels.append(im_c)
        atlas = Image.new('RGB', (320 * len(panels), 320), (10, 12, 16))
        for i, pm in enumerate(panels):
            atlas.paste(pm, (i * 320, 0))
        out['main'] = atlas
        stats.update({'cascades': n_sl, 'non_clear_pct': nz_list})
        return out, stats, {}

    if role == 'GEOM_NORMAL_X4' and fmt == 57:
        v = _view_2d(rows, '<u2', h, w)
        nz = float((v != 0).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        if nz < 0.05:
            return {}, stats, {}
        out['main'] = Image.fromarray(np.uint8(np.clip(_oct16(v), 0, 1) * 255))
        return out, stats, {}

    if role == 'GTAO_BENT_ARR4' and fmt == 42:
        if layers_dumped == 4 and (w * 2) >= 1600:
            # _deinterleave_2x2(arr4)[0::2, 0::2] is identically arr4[0]; skip 3 discarded slices
            v = _view_2d(layer_rows[0], '<u4', h, w)
            stats['decoded_w'] = w * 2
            stats['decoded_h'] = h * 2
        elif layers_dumped == 4:
            arr4 = np.stack([_view_2d(layer_rows[i], '<u4', h, w) for i in range(4)], axis=0)
            v = _deinterleave_2x2(arr4)
            stats['decoded_w'] = int(v.shape[1])
            stats['decoded_h'] = int(v.shape[0])
        else:
            v = _view_2d(rows, '<u4', h, w)
            stats['decoded_w'] = int(v.shape[1])
            stats['decoded_h'] = int(v.shape[0])
        nz = float((v != 0).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        if nz < 0.05:
            return {}, stats, {}
        hi16 = (v >> 16) & 0xFFFF
        gtao = (v & 0xFF).astype('f') / 255.0
        bent_rgb = _oct16(hi16)
        if bent_rgb.shape[1] >= 1600:
            bent_rgb = bent_rgb[0::2, 0::2]
            gtao = gtao[0::2, 0::2]
        out['main'] = Image.fromarray(np.uint8(np.clip(bent_rgb, 0, 1) * 255))
        gtao_u8 = np.uint8(np.clip(gtao, 0, 1) * 255)
        out['gtao'] = Image.fromarray(np.dstack([gtao_u8, gtao_u8, gtao_u8]))
        stats['gtao_mean'] = round(float(gtao.mean()), 4)
        return out, stats, {}

    if role == 'SUNVIS_ARR4' and fmt == 26:
        if layers_dumped == 4 and (w * 2) >= 1600:
            a = _decode_r11g11b10(layer_rows[0], w, h)
            stats['decoded_w'] = w * 2
            stats['decoded_h'] = h * 2
        elif layers_dumped == 4:
            arr4 = np.stack([_decode_r11g11b10(layer_rows[i], w, h) for i in range(4)], axis=0)
            a = _deinterleave_2x2(arr4)
            stats['decoded_w'] = int(a.shape[1])
            stats['decoded_h'] = int(a.shape[0])
        else:
            a = _decode_r11g11b10(rows, w, h)
            stats['decoded_w'] = int(a.shape[1])
            stats['decoded_h'] = int(a.shape[0])
        a = np.nan_to_num(a, nan=0.0, posinf=1.0, neginf=0.0)
        nz = float((a.max(axis=2) > 1e-5).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        stats['mean_vis'] = round(float(np.clip(a[..., 0], 0.0, 1.0).mean()), 4)
        if nz < 0.05:
            return {}, stats, {}
        vis = np.clip(a[..., 0], 0.0, 1.0)
        if vis.shape[1] >= 1600:
            vis = vis[0::2, 0::2]
        vis_u8 = np.uint8(vis * 255)
        out['main'] = Image.fromarray(np.dstack([vis_u8, vis_u8, vis_u8]))
        return out, stats, {}

    if role == 'FORWARD_X4' and fmt == 26:
        a = _decode_r11g11b10(rows, w, h)
        a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
        lum = a.max(axis=2)
        cov_mask = lum > 1e-5
        cov_pct = float(cov_mask.mean() * 100.0)
        heat = np.where(cov_mask, np.clip(np.log1p(lum * 3.0) / 2.2, 0.15, 1.0), 0.0)
        rgb = np.where(cov_mask[..., None], _thermal_rgb(heat), np.array([0.05, 0.07, 0.11]))
        out['main'] = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        stats.update({'trans_cov_pct': round(cov_pct, 2), 'nz_pct': round(cov_pct, 2)})
        return out, stats, {}

    if fmt == 26:  # MAT_RT0, MAT_RT1, SCENE_X4, SCENE_1920
        a = _decode_r11g11b10(rows, w, h)
        if w >= 1600 and h >= 800:
            a = a[0::2, 0::2]
        a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
        nz = float((a.max(axis=2) > 1e-5).mean() * 100.0)
        stats['nz_pct'] = round(nz, 2)
        stats['mean_lum'] = round(float(a.mean()), 5)
        if nz < 0.05:
            return {}, stats, {}
        rgb = _hdr(a)
        im_hdr = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255))
        out['main'] = im_hdr
        if role == 'MAT_RT1':
            # Build L1 diffuse irradiance envelope at 1/4-res for speed + iso-illuminance bands
            im_q = im_hdr.resize((max(1, im_hdr.width // 4), max(1, im_hdr.height // 4)),
                                 Image.Resampling.BILINEAR)
            blur_im = im_q.filter(ImageFilter.GaussianBlur(radius=3)).resize(
                im_hdr.size, Image.Resampling.BILINEAR)
            blur = np.asarray(blur_im, dtype=np.float32) * (1.0 / 255.0)
            lum = 0.2126 * blur[..., 0] + 0.7152 * blur[..., 1] + 0.0722 * blur[..., 2]
            iso = (np.abs((lum * 8.0) - np.round(lum * 8.0)) < 0.07).astype(np.float32)
            env = np.clip(blur * 0.85 + iso[..., None] * np.array([0.11, 0.495, 0.4125], dtype=np.float32), 0.0, 1.0)
            out['probe_env'] = Image.fromarray(np.uint8(env * 255))
        return out, stats, {}

    return {}, {}, {}


def _pick_best(candidates, role, key_fn=None):
    cands = [c for c in candidates if c['role'] == role]
    if not cands:
        return None
    if key_fn is None:
        key_fn = lambda c: (c.get('stats', {}).get('nz_pct', 0) >= 10.0,
                            c.get('stats', {}).get('mean_lum', 0.0),
                            c.get('stats', {}).get('nz_pct', 0.0),
                            c.get('present', 0))
    cands.sort(key=key_fn, reverse=True)
    return cands[0]


def _pick_best_sticky(cap_key, candidates, role, key_fn=None, *, reverse=True):
    """Pick best candidate while sticking to the previously locked res handle if still healthy."""
    cands = [c for c in candidates if c['role'] == role]
    if not cands:
        return None
    if key_fn is None:
        key_fn = lambda c: (c.get('stats', {}).get('nz_pct', 0) >= 10.0,
                            c.get('stats', {}).get('mean_lum', 0.0),
                            c.get('stats', {}).get('nz_pct', 0.0),
                            c.get('present', 0))
    cands.sort(key=key_fn, reverse=reverse)
    best = cands[0]

    def _health(c):
        st = c.get('stats') or {}
        return max(float(st.get('nz_pct', 0.0)), float(st.get('valid_pct', 0.0)),
                   float(st.get('vrs_coarse_pct', 0.0)), float(st.get('finite_pct', 0.0)),
                   float(st.get('trans_cov_pct', 0.0)))

    best_health = _health(best)
    newest_present = max(int(c.get('present', 0)) for c in cands)
    lock_key = (cap_key, role)
    locked_res = _ROLE_LOCK.get(lock_key)
    if locked_res is not None:
        for c in cands:
            if c.get('res') == locked_res:
                c_health = _health(c)
                # Upgrade away from a low-coverage alias if a substantially healthier primary appears
                if best.get('res') != locked_res and best_health > c_health + 25.0:
                    break
                # Keep locked handle if still active and not stale (<=600 presents behind)
                if c_health >= 0.5 and (newest_present - int(c.get('present', 0))) <= 600:
                    return c
                break
    _ROLE_LOCK[lock_key] = best.get('res')
    return best


def _smooth_kpis(cap_key, present, raw_dict, alpha=0.25):
    """Apply temporal EMA smoothing to KPI scalars on advancing live frames.

    First tick for a cap_key (or when present <= prev_present, e.g. offline test
    re-runs) resets strictly to raw_dict so deterministic regressions stay exact.
    """
    prev_entry = _EMA_STATE.get(cap_key)
    if prev_entry is None or present <= prev_entry['present']:
        state = {'present': int(present), 'vals': {}}
        for k in _EMA_FLOAT_KEYS:
            if k in raw_dict and raw_dict[k] is not None:
                state['vals'][k] = float(raw_dict[k])
        for k in _EMA_INT_KEYS:
            if k in raw_dict and raw_dict[k] is not None:
                state['vals'][k] = float(raw_dict[k])
        _EMA_STATE[cap_key] = state
        return dict(raw_dict)

    out = dict(raw_dict)
    vals = prev_entry['vals']
    prev_entry['present'] = int(present)
    for k in _EMA_FLOAT_KEYS:
        if k in raw_dict and raw_dict[k] is not None:
            rv = float(raw_dict[k])
            if k in vals:
                sv = alpha * rv + (1.0 - alpha) * vals[k]
            else:
                sv = rv
            vals[k] = sv
            out[k] = round(sv, 3 if k in ('vel_p50_px', 'vel_p99_px', 'z_p1_m', 'z_p50_m', 'z_p99_m', 'addon_gpu_ms') else 2)
    for k in _EMA_INT_KEYS:
        if k in raw_dict and raw_dict[k] is not None:
            rv = float(raw_dict[k])
            sv = alpha * rv + (1.0 - alpha) * vals[k] if k in vals else rv
            vals[k] = sv
            out[k] = int(round(sv))
    return out


def _dict_digest(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _decode_ue_slot(ent, cap_dir, gb_ctx=None, ao_ctx=None):
    """Decode one DF UE4 manifest slot -> ({subkey: PIL.Image}, stats, extra)."""
    w, h, fmt = int(ent['w']), int(ent['h']), int(ent['fmt'])
    pitch = int(ent.get('pitch', 0))
    layers_dumped = int(ent.get('layers_dumped', 1))
    role = ent.get('role', 'UNKNOWN')
    bpp = BPP.get(fmt)
    if bpp is None:
        return {}, {}, {}
    p = Path(cap_dir) / ent['file']
    if not p.is_file():
        return {}, {}, {}
    raw = p.read_bytes()
    layer_rows = _rows_layers(raw, w, h, bpp, pitch, layers=layers_dumped)
    if layer_rows is None:
        return {}, {}, {}
    rows = layer_rows[0]

    if role == 'HZB_DEPTH' and fmt == 54:
        return df_ue4.decode_hzb_depth(rows, w, h)
    if role == 'GBUFFER_A' and fmt in (23, 24):
        return df_ue4.decode_gbuffer_a(rows, w, h)
    if role == 'GBUFFER_B' and fmt in (27, 28, 29):
        return df_ue4.decode_gbuffer_b(rows, w, h)
    if role == 'GBUFFER_C' and fmt in (27, 28, 29):
        return df_ue4.decode_gbuffer_c(rows, w, h, gb_ctx=gb_ctx)
    if role == 'GBUFFER_D' and fmt in (87, 90, 91, 27, 28, 29):
        return df_ue4.decode_gbuffer_d(rows, w, h, fmt, ao_ctx=ao_ctx)
    if role == 'GBUFFER_E' and fmt in (87, 90, 91, 27, 28, 29):
        return df_ue4.decode_gbuffer_e(rows, w, h, fmt)
    if role == 'SCENE_COLOR' and fmt in (10, 26):
        return df_ue4.decode_scene_color_ev(rows, w, h, fmt)
    if role == 'SHADOW_MASK' and fmt in (87, 90, 91, 27, 28, 29):
        return df_ue4.decode_shadow_mask(rows, w, h, fmt)
    if role == 'SSAO' and fmt in (60, 61):
        return df_ue4.decode_ssao(rows, w, h)
    if role == 'SSR' and fmt == 10:
        return df_ue4.decode_ssr(rows, w, h)
    if role == 'VELOCITY_BASE' and fmt == 11:
        return df_ue4.decode_velocity_basepass(rows, w, h)
    if role == 'VELOCITY_COMB' and fmt == 34:
        return df_ue4.decode_velocity_combined(rows, w, h)
    if role == 'SEP_TRANS' and fmt == 10:
        return df_ue4.decode_sep_translucency(rows, w, h)
    return {}, {}, {}


def _update_once_df_ue4(man, perf_raw, cap_base, out_base, manifest_path, state_path, max_age, include_all):
    cap_key = str(cap_base.resolve())
    now0 = time.time()
    raw_slots = man.get('slots') or []
    active_cache_keys = set()
    gb_ctx = None
    gb_ctx_sig = None
    ao_ctx = None
    ao_ctx_sig = None
    decoded_list = []

    role_order = {'GBUFFER_B': 0, 'GBUFFER_C': 1, 'GBUFFER_D': 2}
    ordered_slots = sorted(raw_slots, key=lambda e: role_order.get(e.get('role', ''), 10))
    for ent in ordered_slots:
        role = ent.get('role', 'UNKNOWN')
        if not include_all and role not in df_ue4.CORE_ROLES:
            continue
        p = cap_base / ent.get('file', '')
        try:
            st_stat = p.stat()
            if max_age is not None and (now0 - st_stat.st_mtime) > max_age:
                continue
        except OSError:
            continue

        s = int(ent['slot'])
        w, h, fmt = int(ent['w']), int(ent['h']), int(ent['fmt'])
        layers_dumped = int(ent.get('layers_dumped', 1))
        ck = (cap_key, 'ue4', s)
        active_cache_keys.add(ck)
        dep_sig = gb_ctx_sig if role == 'GBUFFER_C' else (ao_ctx_sig if role == 'GBUFFER_D' else None)
        sig = (st_stat.st_mtime_ns, st_stat.st_size, w, h, fmt, layers_dumped, dep_sig)

        cached = _SLOT_CACHE.get(ck)
        if cached is not None and cached['sig'] == sig:
            rec = dict(cached['rec'])
            rec['present'] = int(ent.get('present', rec['present']))
            rec['frame'] = int(ent.get('frame', rec['frame']))
            rec['barrier_hits'] = int(ent.get('barrier_hits', rec['barrier_hits']))
            rec['barrier_order'] = int(ent.get('barrier_order', rec['barrier_order']))
            if all((out_base / fn).is_file() for fn in rec['files'].values()):
                if role == 'GBUFFER_B' and 'sm_id' in cached['extra']:
                    gb_ctx = cached['extra']
                    gb_ctx_sig = (s, st_stat.st_mtime_ns)
                elif role == 'GBUFFER_C' and 'mat_ao' in cached['extra']:
                    ao_ctx = cached['extra']['mat_ao']
                    ao_ctx_sig = (s, st_stat.st_mtime_ns)
                decoded_list.append(rec)
                continue

        try:
            imgs, stats, extra = _decode_ue_slot(ent, cap_base, gb_ctx=gb_ctx, ao_ctx=ao_ctx)
        except (PermissionError, OSError):
            continue
        if not imgs:
            continue
        if role == 'GBUFFER_B' and 'sm_id' in extra:
            gb_ctx = extra
            gb_ctx_sig = (s, st_stat.st_mtime_ns)
        elif role == 'GBUFFER_C' and 'mat_ao' in extra:
            ao_ctx = extra['mat_ao']
            ao_ctx_sig = (s, st_stat.st_mtime_ns)

        rec = {
            'slot': s, 'role': role, 'res': ent.get('res', 0),
            'format': fmt, 'samples': int(ent.get('samples', 1)),
            'layers_dumped': layers_dumped, 'w': w, 'h': h,
            'present': int(ent.get('present', 0)), 'frame': int(ent.get('frame', 0)),
            'barrier_hits': int(ent.get('barrier_hits', 0)),
            'barrier_order': int(ent.get('barrier_order', 0)),
            'rtv_sig': ent.get('rtv_sig', ''), 'mtime': int(st_stat.st_mtime),
            'stats': stats, 'files': {},
        }
        for subk, im in imgs.items():
            fn = f'live_ue_{role.lower()}_{subk}_s{s:02d}.png'
            _save_png(im, out_base, fn)
            rec['files'][subk] = fn
        if 'main' in rec['files']:
            rec['file'] = rec['files']['main']
        _SLOT_CACHE[ck] = {'sig': sig, 'rec': rec, 'extra': extra}
        decoded_list.append(rec)

    for k in [k for k in list(_SLOT_CACHE.keys()) if k[0] == cap_key and len(k) == 3 and k not in active_cache_keys]:
        _SLOT_CACHE.pop(k, None)

    if not decoded_list and not perf_raw:
        return False

    hzb = _pick_best_sticky(cap_key, decoded_list, 'HZB_DEPTH',
                            key_fn=lambda c: (c['stats'].get('valid_pct', 0), c['present']))
    gba = _pick_best_sticky(cap_key, decoded_list, 'GBUFFER_A')
    gbb = _pick_best_sticky(cap_key, decoded_list, 'GBUFFER_B')
    gbc = _pick_best_sticky(cap_key, decoded_list, 'GBUFFER_C')
    gbd = _pick_best_sticky(cap_key, decoded_list, 'GBUFFER_D')
    gbe = _pick_best_sticky(cap_key, decoded_list, 'GBUFFER_E')
    sc = _pick_best_sticky(cap_key, decoded_list, 'SCENE_COLOR')
    smask = _pick_best_sticky(cap_key, decoded_list, 'SHADOW_MASK')
    ssao = _pick_best_sticky(cap_key, decoded_list, 'SSAO')
    ssr = _pick_best_sticky(cap_key, decoded_list, 'SSR')
    vcomb = _pick_best_sticky(cap_key, decoded_list, 'VELOCITY_COMB')
    vbase = _pick_best_sticky(cap_key, decoded_list, 'VELOCITY_BASE')
    strans = _pick_best_sticky(cap_key, decoded_list, 'SEP_TRANS',
                               key_fn=lambda c: (c['stats'].get('trans_cov_pct', 0), c['present']))

    fw = int(man.get('full_w', 0) or perf_raw.get('full_w', 0))
    fh = int(man.get('full_h', 0) or perf_raw.get('full_h', 0))
    ow = int(man.get('out_w', 0) or perf_raw.get('out_w', 0))
    oh = int(man.get('out_h', 0) or perf_raw.get('out_h', 0))
    merged_raw = dict(perf_raw)
    merged_raw.setdefault('full_w', fw)
    merged_raw.setdefault('full_h', fh)
    merged_raw.setdefault('out_w', ow)
    merged_raw.setdefault('out_h', oh)
    if ow and fw and not merged_raw.get('upscale_pct'):
        merged_raw['upscale_pct'] = round(100.0 * fw / ow, 1)
    if ow and oh and fw and fh:
        merged_raw['pixel_ratio_pct'] = round(100.0 * (fw * fh) / max(ow * oh, 1), 1)
    if 'shadow_pool_mb' not in merged_raw:
        merged_raw['shadow_pool_mb'] = round(sum(float(r.get('mb', 0.0)) for r in (merged_raw.get('rt_top') or []) if r.get('depth')), 2)

    if hzb:
        st = hzb['stats']
        merged_raw.update({'z_p1_m': st.get('z_p1_m', 0.0), 'z_p50_m': st.get('z_p50_m', 0.0), 'z_p99_m': st.get('z_p99_m', 0.0)})
    if gbb:
        st = gbb['stats']
        merged_raw.update({
            'non_default_lit_pct': st.get('non_default_lit_pct', 0.0),
            'low_rough_pct': st.get('low_rough_pct', 0.0),
            'metal_pct': st.get('metal_pct', 0.0),
            'mid_metal_warn_pct': st.get('mid_metal_warn_pct', 0.0),
        })
    if gbc:
        st = gbc['stats']
        merged_raw.update({
            'pbr_violation_pct': st.get('pbr_violation_pct', 0.0),
            'mat_ao_mean': st.get('mat_ao_mean', 0.0),
        })
    if sc:
        st = sc['stats']
        merged_raw.update({
            'lum_p50': st.get('lum_p50', 0.0),
            'lum_p99': st.get('lum_p99', 0.0),
            'overexposed_pct': st.get('overexposed_pct', 0.0),
        })
    if ssao:
        merged_raw['ssao_mean'] = ssao['stats'].get('ssao_mean', 0.0)
    if ssr:
        merged_raw['ssr_cov_pct'] = ssr['stats'].get('ssr_cov_pct', 0.0)
    if vbase:
        merged_raw['dyn_mv_pct'] = vbase['stats'].get('dyn_mv_pct', 0.0)
    vpick = vcomb or vbase
    if vpick:
        merged_raw.update({
            'vel_p50_px': vpick['stats'].get('vel_p50_px', 0.0),
            'vel_p99_px': vpick['stats'].get('vel_p99_px', 0.0),
        })
    if strans:
        merged_raw['trans_cov_pct'] = strans['stats'].get('trans_cov_pct', 0.0)

    merged_perf = _smooth_kpis(cap_key, int(man.get('present', 0)), merged_raw, alpha=0.25)
    items = {}

    def put_item(item_id, rec, file_key, title, note, status='真实捕获'):
        fn = rec['files'].get(file_key) or rec.get('file')
        if not fn:
            return
        items[str(item_id)] = {
            'file': fn, 'slot': rec['slot'], 'role': rec['role'],
            'format': rec['format'], 'samples': rec['samples'],
            'w': rec['w'], 'h': rec['h'], 'present': rec['present'],
            'frame': rec['frame'], 'stats': rec['stats'],
            'title': title, 'note': note, 'status': status,
        }

    if hzb:
        put_item(1, hzb, 'main', 'G1 线性深度 (HZB)',
                 f"valid={hzb['stats'].get('valid_pct',0)}% · {merged_perf.get('z_p1_m',0)}m~{merged_perf.get('z_p99_m',0)}m (p50={merged_perf.get('z_p50_m',0)}m)")
    if gba:
        put_item(2, gba, 'main', 'G2 世界法线 (GBufferA Oct10)',
                 f"有效={gba['stats'].get('nz_pct',0)}% · 10+10b八面体反解 · B标志={gba['stats'].get('packed_b_flag_pct',0)}%")
    if gbc:
        put_item(3, gbc, 'main', 'G3 基础色 (GBufferC sRGB)',
                 f"有效={gbc['stats'].get('nz_pct',0)}% · 材质AO均值={merged_perf.get('mat_ao_mean',0)}")
        put_item(7, gbc, 'b3_pbr', 'B3 PBR 能量合规检查',
                 f"违规={merged_perf.get('pbr_violation_pct',0)}% (暗{gbc['stats'].get('too_dark_pct',0)}% 亮{gbc['stats'].get('too_bright_pct',0)}% 暗金{gbc['stats'].get('dark_metal_pct',0)}%)",
                 status='真实捕获(分析)')
    if gbb:
        tm = gbb['stats'].get('top_models') or {}
        tm_txt = ' '.join(f'{k}:{v}%' for k, v in list(tm.items())[:3])
        put_item(4, gbb, 'g4_shading', 'G4 着色模型 (ShadingModel)',
                 f"非DefaultLit={merged_perf.get('non_default_lit_pct',0)}% · {tm_txt}")
        put_item(5, gbb, 'b1_roughness', 'B1 粗糙度 (Roughness)',
                 f"均值={gbb['stats'].get('rough_mean',0)} · 低粗糙(<0.25)={merged_perf.get('low_rough_pct',0)}%")
        put_item(6, gbb, 'b2_metallic', 'B2 金属度与高光',
                 f"金属={merged_perf.get('metal_pct',0)}% · 非二值告警={merged_perf.get('mid_metal_warn_pct',0)}% · 非0.5高光={gbb['stats'].get('spec_non05_pct',0)}%")
    if gbd:
        put_item(8, gbd, 'main', 'B4 材质数据 D / 材质 AO',
                 f"CustomData非零={gbd['stats'].get('nz_pct',0)}% · 材质AO均值={gbd['stats'].get('mat_ao_mean', merged_perf.get('mat_ao_mean',0))}")
    if sc:
        put_item(9, sc, 'main', 'L1 场景亮度与曝光 (EV)',
                 f"p50={merged_perf.get('lum_p50',0)} · p99={merged_perf.get('lum_p99',0)} · 过曝(>8)={merged_perf.get('overexposed_pct',0)}%")
    if smask or perf_raw:
        card_fn = 'live_ue_l2_shadow_card.png'
        sm_sig = (smask['file'] if smask else '', smask['present'] if smask else 0,
                  round(float(merged_perf.get('shadow_pool_mb', 0.0)), 1),
                  int(merged_perf.get('shadow_draws', 0)))
        sm_ck = (str(out_base.resolve()), card_fn)
        if _CARD_CACHE.get(sm_ck) != sm_sig or not (out_base / card_fn).is_file():
            sm_im = Image.open(out_base / smask['file']).convert('RGB') if smask else None
            card = df_ue4.render_shadow_pool_card(sm_im, merged_perf)
            _save_png(card, out_base, card_fn)
            _CARD_CACHE[sm_ck] = sm_sig
        items['10'] = {
            'file': card_fn, 'slot': smask['slot'] if smask else -1, 'role': 'SHADOW_MASK',
            'format': smask['format'] if smask else 90, 'samples': 1, 'w': 960, 'h': 480,
            'present': int(man.get('present', 0)), 'frame': int(man.get('frame', 0)),
            'stats': smask['stats'] if smask else {},
            'title': 'L2 屏幕阴影与图集预算',
            'note': f"阴影池={merged_perf.get('shadow_pool_mb',0):.1f}MB · shadow_draws={merged_perf.get('shadow_draws',0)}",
            'status': '真实捕获' if smask else '真实统计',
        }
    if ssao:
        put_item(11, ssao, 'main', 'L3 环境光遮蔽 (SSAO)',
                 f"均值={merged_perf.get('ssao_mean',0)} · 暗区(<0.5)={ssao['stats'].get('dark_pct',0)}%")
    if ssr:
        put_item(12, ssr, 'main', 'L4 屏幕空间反射 (SSR)',
                 f"覆盖率={merged_perf.get('ssr_cov_pct',0)}% · 均值权重={ssr['stats'].get('ssr_mean_alpha',0)}")
    if vpick:
        src_lbl = '合并速度' if vcomb else 'BasePass动态速度'
        put_item(13, vpick, 'main', f'T1 运动矢量 ({src_lbl})',
                 f"p50={merged_perf.get('vel_p50_px',0)}px · p99={merged_perf.get('vel_p99_px',0)}px · 动态占比={merged_perf.get('dyn_mv_pct',0)}%")
    if strans:
        put_item(14, strans, 'main', 'T2 独立半透明覆盖',
                 f"覆盖率={merged_perf.get('trans_cov_pct',0)}% · trans_draws={merged_perf.get('trans_draws',0)}")
    if gbe:
        put_item(17, gbe, 'main', 'GBufferE 预计算阴影 / Volume GI (参考)',
                 f"GI因子均值={gbe['stats'].get('gi_factor_mean',0)} · 非零={gbe['stats'].get('nz_pct',0)}%")

    # T3: Resolution Scaling & Per-Stage Pass Budget card
    t3_fn = 'live_ue_t3_pass_budget.png'
    t3_sig = _dict_digest({
        'fw': fw, 'fh': fh, 'ow': ow, 'oh': oh,
        'fms': round(float(merged_perf.get('frame_ms', 0.0)), 1),
        'sd': merged_perf.get('shadow_draws', 0), 'pd': merged_perf.get('prepass_draws', 0),
        'bd': merged_perf.get('basepass_draws', merged_perf.get('opaque_draws', 0)),
        'ld': merged_perf.get('lighting_draws', 0), 'td': merged_perf.get('trans_draws', 0),
        'dp': merged_perf.get('dispatches', 0),
        'pbr': round(float(merged_perf.get('pbr_violation_pct', 0.0)), 1),
        'lr': round(float(merged_perf.get('low_rough_pct', 0.0)), 1),
    })
    t3_ck = (str(out_base.resolve()), t3_fn)
    if _CARD_CACHE.get(t3_ck) != t3_sig or not (out_base / t3_fn).is_file():
        t3_im = df_ue4.render_pass_budget_card(merged_perf, fw, fh)
        _save_png(t3_im, out_base, t3_fn)
        _CARD_CACHE[t3_ck] = t3_sig
    items['15'] = {
        'file': t3_fn, 'slot': -1, 'role': 'PASS_BUDGET', 'format': 0, 'samples': 1,
        'w': 960, 'h': 480, 'present': int(man.get('present', 0)),
        'frame': int(man.get('frame', 0)), 'stats': {},
        'title': 'T3 渲染缩放与 Pass 预算',
        'note': f"{fw}x{fh}({merged_perf.get('upscale_pct',0):.1f}%) · BasePass={merged_perf.get('basepass_draws', merged_perf.get('opaque_draws',0))} · Light={merged_perf.get('lighting_draws',0)}",
        'status': '真实统计',
    }

    # T4: UE4 RT & 3D Volume VRAM Ledger card
    t4_fn = 'live_ue_t4_rt_ledger.png'
    t4_sig = _dict_digest({
        'fw': fw, 'fh': fh, 'ow': ow, 'oh': oh,
        'rt_mb': merged_perf.get('rt_vram_mb', 0), 'sh_mb': merged_perf.get('shadow_pool_mb', 0),
        'p3d_mb': merged_perf.get('probe_3d_vram_mb', 0),
        'rt_top': merged_perf.get('rt_top', []), 'vol_3d_top': merged_perf.get('vol_3d_top', []),
    })
    t4_ck = (str(out_base.resolve()), t4_fn)
    if _CARD_CACHE.get(t4_ck) != t4_sig or not (out_base / t4_fn).is_file():
        t4_im = df_ue4.render_rt_ledger_ue(merged_perf, fw, fh)
        _save_png(t4_im, out_base, t4_fn)
        _CARD_CACHE[t4_ck] = t4_sig
    items['16'] = {
        'file': t4_fn, 'slot': -1, 'role': 'RT_LEDGER', 'format': 0, 'samples': 1,
        'w': 960, 'h': 480, 'present': int(man.get('present', 0)),
        'frame': int(man.get('frame', 0)), 'stats': {},
        'title': 'T4 RT 与 3D 显存账本',
        'note': f"{merged_perf.get('rt_count',0)}张RT({merged_perf.get('rt_vram_mb',0):.1f}MB) · 阴影池{merged_perf.get('shadow_pool_mb',0):.1f}MB",
        'status': '真实统计',
    }

    done_ts = time.time()
    state = {
        'profile': 'df_ue4',
        'source': df_ue4.SOURCE_TAG,
        'updated': done_ts,
        'manifest_mtime': manifest_path.stat().st_mtime if manifest_path.is_file() else done_ts,
        'addon_present': int(man.get('present', 0)),
        'addon_frame': int(man.get('frame', 0)),
        'full_w': fw, 'full_h': fh, 'out_w': ow, 'out_h': oh,
        'active_slots': [c['slot'] for c in decoded_list],
        'roles': sorted({c['role'] for c in decoded_list}),
        'perf': merged_perf,
        'items': items,
    }
    tmp = state_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf8')
    tmp.replace(state_path)
    return True


def update_once(max_age=10.0, include_all=False, cap_dir=None, out_dir=None, profile=None):
    global _TICK
    _TICK += 1
    cap_base = Path(cap_dir) if cap_dir is not None else CAP
    out_base = Path(out_dir) if out_dir is not None else OUT
    cap_key = str(cap_base.resolve())
    out_base.mkdir(parents=True, exist_ok=True)
    manifest_path = cap_base / 'manifest.json'
    perf_path = cap_base / 'perf.json'
    state_path = out_base / 'state.json'

    if not manifest_path.is_file():
        return False
    now0 = time.time()
    try:
        if max_age is not None and (now0 - manifest_path.stat().st_mtime) > max_age:
            return False
        man = json.loads(manifest_path.read_text(encoding='utf8'))
    except Exception:
        return False

    perf_raw = {}
    if perf_path.is_file():
        try:
            perf_raw = json.loads(perf_path.read_text(encoding='utf8'))
        except Exception:
            perf_raw = {}

    prof_name = profiles.detect_manifest_profile(man, explicit=profile)
    if prof_name == 'df_ue4':
        return _update_once_df_ue4(man, perf_raw, cap_base, out_base, manifest_path, state_path, max_age, include_all)

    raw_slots = man.get('slots') or []
    active_cache_keys = set()
    z_ctx = None
    z_ctx_sig = None
    decoded_list = []
    slots_map = {}

    ordered_slots = sorted(raw_slots, key=lambda e: 0 if e.get('role') == 'FLOATZ_1920' else 1)
    for ent in ordered_slots:
        role = ent.get('role', 'UNKNOWN')
        if not include_all and role not in CORE_ROLES:
            continue
        p = cap_base / ent.get('file', '')
        try:
            st_stat = p.stat()
            if max_age is not None and (now0 - st_stat.st_mtime) > max_age:
                continue
        except OSError:
            continue

        s = int(ent['slot'])
        w, h, fmt = int(ent['w']), int(ent['h']), int(ent['fmt'])
        layers_dumped = int(ent.get('layers_dumped', 1))
        ck = (cap_key, s)
        active_cache_keys.add(ck)
        need_z_sig = z_ctx_sig if role == 'VIS_ID_X4' else None
        sig = (st_stat.st_mtime_ns, st_stat.st_size, w, h, fmt, layers_dumped, need_z_sig)

        cached = _SLOT_CACHE.get(ck)
        if cached is not None and cached['sig'] == sig:
            rec = dict(cached['rec'])
            rec['present'] = int(ent.get('present', rec['present']))
            rec['frame'] = int(ent.get('frame', rec['frame']))
            rec['barrier_hits'] = int(ent.get('barrier_hits', rec['barrier_hits']))
            rec['barrier_order'] = int(ent.get('barrier_order', rec['barrier_order']))
            if all((out_base / fn).is_file() for fn in rec['files'].values()):
                if role == 'FLOATZ_1920' and 'z_m' in cached['extra']:
                    z_ctx = (cached['extra']['z_m'], cached['extra']['z_valid'])
                    z_ctx_sig = (s, st_stat.st_mtime_ns)
                decoded_list.append(rec)
                slots_map[str(s)] = rec
                continue

        try:
            imgs, stats, extra = _decode_slot(ent, cap_base, z_ctx=z_ctx)
        except (PermissionError, OSError):
            continue
        if not imgs:
            continue
        if role == 'FLOATZ_1920' and 'z_m' in extra:
            z_ctx = (extra['z_m'], extra['z_valid'])
            z_ctx_sig = (s, st_stat.st_mtime_ns)

        rec = {
            'slot': s,
            'role': role,
            'res': ent.get('res', 0),
            'format': fmt,
            'samples': int(ent['samples']),
            'layers_dumped': layers_dumped,
            'w': w,
            'h': h,
            'present': int(ent.get('present', 0)),
            'frame': int(ent.get('frame', 0)),
            'barrier_hits': int(ent.get('barrier_hits', 0)),
            'barrier_order': int(ent.get('barrier_order', 0)),
            'rtv_sig': ent.get('rtv_sig', ''),
            'mtime': int(st_stat.st_mtime),
            'stats': stats,
            'files': {},
        }
        for subk, im in imgs.items():
            fn = f'live_{role.lower()}_{subk}_s{s:02d}.png'
            _save_png(im, out_base, fn)
            rec['files'][subk] = fn
        if 'main' in rec['files']:
            rec['file'] = rec['files']['main']

        _SLOT_CACHE[ck] = {'sig': sig, 'rec': rec, 'extra': extra}
        decoded_list.append(rec)
        slots_map[str(s)] = rec

    # Evict stale slot cache entries for this cap_dir
    for k in [k for k in list(_SLOT_CACHE.keys()) if k[0] == cap_key and k not in active_cache_keys]:
        _SLOT_CACHE.pop(k, None)

    if not decoded_list:
        return False

    # Collect raw KPIs first so EMA smoothing runs cleanly before formatting notes
    vis = _pick_best_sticky(cap_key, decoded_list, 'VIS_ID_X4',
                            key_fn=lambda c: (c['stats'].get('valid_pct', 0), c['present']))
    fz = _pick_best_sticky(cap_key, decoded_list, 'FLOATZ_1920',
                           key_fn=lambda c: (c['stats'].get('valid_pct', 0) > 1.0, c['present']))
    vbr = _pick_best_sticky(cap_key, decoded_list, 'VBR_QUEUE_ARR3',
                            key_fn=lambda c: (c['stats'].get('nz_pct', 0), c['present']))
    vrs = _pick_best_sticky(cap_key, decoded_list, 'VRS_RATE',
                            key_fn=lambda c: (c['stats'].get('vrs_coarse_pct', 0), c['present']))
    fwd = _pick_best_sticky(cap_key, decoded_list, 'FORWARD_X4',
                            key_fn=lambda c: (c['stats'].get('trans_cov_pct', 0), c['present']))
    rt1 = _pick_best_sticky(cap_key, decoded_list, 'MAT_RT1')
    sv = _pick_best_sticky(
        cap_key, decoded_list, 'SUNVIS_ARR4',
        key_fn=lambda c: (c.get('barrier_order', 999999) if c.get('barrier_order', 0) > 0 else 999999,
                          -c.get('present', 0)),
        reverse=False,
    )
    csm = _pick_best_sticky(cap_key, decoded_list, 'SHADOW_CSM')
    gb = _pick_best_sticky(cap_key, decoded_list, 'GTAO_BENT_ARR4')
    vel = _pick_best_sticky(cap_key, decoded_list, 'VELOCITY_1920')
    fog = _pick_best_sticky(cap_key, decoded_list, 'FOG_QUARTER')

    fw = int(man.get('full_w', 0) or perf_raw.get('full_w', 0))
    fh = int(man.get('full_h', 0) or perf_raw.get('full_h', 0))
    merged_raw = dict(perf_raw)
    merged_raw.setdefault('full_w', fw)
    merged_raw.setdefault('full_h', fh)
    if vis:
        st = vis['stats']
        merged_raw.update({
            'visible_clusters': st.get('visible_clusters', 0),
            'avg_px_per_cluster': st.get('avg_px_per_cluster', 0.0),
            'micro_tri_pct': st.get('micro_tri_pct', 0.0),
            'msaa_edge_pct': st.get('msaa_edge_pct', 0.0),
            'proxy_pct': st.get('proxy_pct', 0.0),
            'proxy_takeover_p10_m': st.get('proxy_takeover_p10_m', 0.0),
            'center_z_m': st.get('center_z_m', 0.0),
            'center_cluster_id': st.get('center_cluster_id', -1),
            'center_px_per_tri': st.get('center_px_per_tri', 0.0),
        })
    if fz:
        st = fz['stats']
        merged_raw.update({'z_p1_m': st.get('z_p1_m', 0.0), 'z_p50_m': st.get('z_p50_m', 0.0), 'z_p99_m': st.get('z_p99_m', 0.0)})
    if vrs:
        merged_raw['vrs_coarse_pct'] = vrs['stats'].get('vrs_coarse_pct', 0.0)
    if fwd:
        merged_raw['trans_cov_pct'] = fwd['stats'].get('trans_cov_pct', 0.0)
    if vel:
        merged_raw.update({'vel_p50_px': vel['stats'].get('vel_p50_px', 0.0), 'vel_p99_px': vel['stats'].get('vel_p99_px', 0.0)})

    merged_perf = _smooth_kpis(cap_key, int(man.get('present', 0)), merged_raw, alpha=0.25)

    items = {}

    def put_item(item_id, rec, file_key, title, note, status='真实捕获'):
        fn = rec['files'].get(file_key) or rec.get('file')
        if not fn:
            return
        items[str(item_id)] = {
            'file': fn,
            'slot': rec['slot'],
            'role': rec['role'],
            'format': rec['format'],
            'samples': rec['samples'],
            'w': rec['w'],
            'h': rec['h'],
            'present': rec['present'],
            'frame': rec['frame'],
            'stats': rec['stats'],
            'title': title,
            'note': note,
            'status': status,
        }

    if vis:
        put_item(1, vis, 'g1_lod', 'G1 Mesh Cluster LOD',
                 f"Clusters={merged_perf.get('visible_clusters',0)} · 准星Z={merged_perf.get('center_z_m',0)}m · {merged_perf.get('center_px_per_tri',0)}px/tri")
        put_item(2, vis, 'g2_proxy', 'G2 远景代理 / 管线池',
                 f"代理/远景占比={merged_perf.get('proxy_pct',0)}% · p10接管≈{merged_perf.get('proxy_takeover_p10_m',0)}m",
                 status='真实捕获(管线池)')
        put_item(3, vis, 'g3_tri', 'G3 三角形密度 (8x8)',
                 f"红橙微三角占比={merged_perf.get('micro_tri_pct',0)}% (越低越健康)")
        put_item(7, vis, 'b3_msaa', 'B3 4x MSAA 边缘复杂度',
                 f"多样本边缘像素占比={merged_perf.get('msaa_edge_pct',0)}%")
        put_item(15, vis, 't3_cluster', 'T3 Cluster 合批粒度',
                 f"屏幕唯一 Cluster={merged_perf.get('visible_clusters',0)} · 平均 {merged_perf.get('avg_px_per_cluster',0)}px/Cluster")

    if fz:
        put_item(4, fz, 'main', 'G4 线性深度 FloatZ',
                 f"valid={fz['stats'].get('valid_pct',0)}% · {merged_perf.get('z_p1_m',0)}m~{merged_perf.get('z_p99_m',0)}m (p50={merged_perf.get('z_p50_m',0)}m)")

    if vbr:
        put_item(5, vbr, 'main', 'B1 VBR 着色队列',
                 f"3切片活跃率={vbr['stats'].get('slice_nz',[])} (IW9 以 VBR+VRS 替代 Shader LOD)")

    if vrs:
        put_item(6, vrs, 'main', 'B2 Software VRS 着色率',
                 f"降率(<4x)占比={merged_perf.get('vrs_coarse_pct',0)}% · {vrs['stats'].get('dist',{})}")

    if fwd:
        td = merged_perf.get('trans_draws', 0)
        put_item(8, fwd, 'main', 'B4 前向 / 半透明覆盖',
                 f"覆盖率={merged_perf.get('trans_cov_pct',0)}% · trans_draws={td}")

    if rt1:
        p3d_c = merged_perf.get('probe_3d_count', 0)
        p3d_mb = merged_perf.get('probe_3d_vram_mb', 0.0)
        put_item(9, rt1, 'probe_env' if 'probe_env' in rt1['files'] else 'main',
                 'L1 漫射辐照度与 3D Probe 网格',
                 f"MAT_RT1 低通包络+等照度带 · 3D 体积={p3d_c} 张 ({p3d_mb:.1f} MB)",
                 status='真实捕获(辐照度+规格)')

    if sv:
        put_item(11, sv, 'main', 'L3 太阳阴影可见度 (cs_sunvis)',
                 f"2x2反交错 · mean_vis={sv['stats'].get('mean_vis',0)}")

    if csm:
        put_item(10, csm, 'main', 'L2 CSM 级联阴影图集 (离线)',
                 f"3级联非空%={csm['stats'].get('non_clear_pct',[])}")
    elif sv or perf_raw:
        card_fn = 'live_l2_csm_card.png'
        csm_sig = (sv['file'] if sv else '', sv['present'] if sv else 0,
                   merged_perf.get('csm_w', 2048), merged_perf.get('csm_h', 2048),
                   merged_perf.get('csm_cascades', 3), merged_perf.get('shadow_draws', 0))
        csm_ck = (str(out_base.resolve()), card_fn)
        csm_path = out_base / card_fn
        if _CARD_CACHE.get(csm_ck) != csm_sig or not csm_path.is_file():
            sv_im = Image.open(out_base / sv['file']).convert('RGB') if sv else None
            card = _render_csm_card(sv_im, merged_perf)
            _save_png(card, out_base, card_fn)
            _CARD_CACHE[csm_ck] = csm_sig
            cw_, ch_ = card.size
        else:
            cw_, ch_ = 960, 404
        items['10'] = {
            'file': card_fn, 'slot': -1, 'role': 'SHADOW_CSM_CARD', 'format': 55, 'samples': 1,
            'w': cw_, 'h': ch_, 'present': int(man.get('present', 0)),
            'frame': int(man.get('frame', 0)), 'stats': {},
            'title': 'L2 CSM 阴影规格与半影',
            'note': f"{merged_perf.get('csm_w',2048)}x{merged_perf.get('csm_h',2048)}x{merged_perf.get('csm_cascades',3)} D16 · shadow_draws={merged_perf.get('shadow_draws',0)}",
            'status': '真实统计+SunVis',
        }

    if gb:
        if 'gtao' in gb['files']:
            put_item(12, gb, 'gtao', 'L4 环境光遮蔽 GTAO',
                     f"半分辨率 2x2 反交错 · mean={gb['stats'].get('gtao_mean',0)}")
        put_item(17, gb, 'main', '06B GTAO 弯曲法线 (参考)',
                 'cs_gtao 高16位八面体 Bent Normal', status='真实捕获(近似)')

    if vel:
        put_item(13, vel, 'main', 'T1 运动矢量 (像素单位)',
                 f"p50={merged_perf.get('vel_p50_px',0)}px · p99={merged_perf.get('vel_p99_px',0)}px · 静态区={vel['stats'].get('zero_mv_pct',0)}%")

    if fog:
        st = fog['stats']
        put_item(14, fog, 'main', 'T2 体积雾 (1/4 分辨率)',
                 f"源 {st.get('src_w',0)}x{st.get('src_h',0)} (6.25%像素量) · NEAREST 暴露网格")

    # T4: RT VRAM & Resolution Ledger card (cached by digest)
    ledger_fn = 'live_t4_rt_ledger.png'
    ledger_sig = _dict_digest({
        'fw': fw, 'fh': fh,
        'ow': merged_perf.get('out_w', 0), 'oh': merged_perf.get('out_h', 0),
        'up': merged_perf.get('upscale_pct', 0),
        'fms': round(float(merged_perf.get('frame_ms', 0.0)), 1),
        'draws': merged_perf.get('draws', 0) + merged_perf.get('draws_indexed', 0) + merged_perf.get('indirect', 0),
        'disp': merged_perf.get('dispatches', 0),
        'rt_mb': merged_perf.get('rt_vram_mb', 0), 'rt_cnt': merged_perf.get('rt_count', 0),
        'p3d_mb': merged_perf.get('probe_3d_vram_mb', 0), 'p3d_cnt': merged_perf.get('probe_3d_count', 0),
        'rt_top': merged_perf.get('rt_top', []), 'vol_3d_top': merged_perf.get('vol_3d_top', []),
    })
    ledger_ck = (str(out_base.resolve()), ledger_fn)
    ledger_path = out_base / ledger_fn
    if _CARD_CACHE.get(ledger_ck) != ledger_sig or not ledger_path.is_file():
        ledger_im = _render_rt_ledger(merged_perf, fw, fh)
        _save_png(ledger_im, out_base, ledger_fn)
        _CARD_CACHE[ledger_ck] = ledger_sig
        lw_, lh_ = ledger_im.size
    else:
        lw_, lh_ = 960, 480
    items['16'] = {
        'file': ledger_fn, 'slot': -1, 'role': 'RT_LEDGER', 'format': 0, 'samples': 1,
        'w': lw_, 'h': lh_, 'present': int(man.get('present', 0)),
        'frame': int(man.get('frame', 0)), 'stats': {},
        'title': 'T4 RT 显存与分辨率账本',
        'note': f"{merged_perf.get('rt_count',0)} 张RT · {merged_perf.get('rt_vram_mb',0):.1f}MB · 缩放{merged_perf.get('upscale_pct',0):.1f}%",
        'status': '真实统计',
    }

    done_ts = time.time()
    state = {
        'profile': 'cod_iw9',
        'source': 'RESHADE_LIVE_V4_PERF',
        'updated': done_ts,
        'manifest_mtime': manifest_path.stat().st_mtime if manifest_path.is_file() else done_ts,
        'addon_present': int(man.get('present', 0)),
        'addon_frame': int(man.get('frame', 0)),
        'full_w': fw,
        'full_h': fh,
        'active_slots': [c['slot'] for c in decoded_list],
        'roles': sorted({c['role'] for c in decoded_list}),
        'perf': merged_perf,
        'items': items,
    }
    tmp = state_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding='utf8')
    tmp.replace(state_path)
    return True


def main():
    import process_singleton
    tok = process_singleton.claim_singleton('worker', 'live_buffers_worker.py')
    OUT.mkdir(parents=True, exist_ok=True)
    while True:
        if not process_singleton.still_singleton('worker', tok):
            print('worker superseded by newer instance; exiting', flush=True)
            break
        try:
            update_once()
        except Exception as exc:
            print('worker error:', exc, flush=True)
        time.sleep(0.60)


if __name__ == '__main__':
    main()
