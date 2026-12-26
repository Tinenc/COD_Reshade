"""Delta Force (UE4 Deferred Rendering) GBuffer & Performance Diagnostic Profile.

Empirically verified via Bread AI + DXIL disassembly on:
  - wegame_2026.12.23_20.31.44_frame27288.rdc (in-game 2296x964 DLSS -> 3440x1440 output)
  - DF-Wen4.rdc (lobby 3440x1440 native)

BasePass 7-MRT + DSV signature (EID 5511..7770 in frame27288; EID 3370..4097 in DF-Wen4):
  RT0 (R16G16B16A16_FLOAT)  : SCENE_COLOR      (BasePass -> DeferredLighting -> SSR)
  RT1 (R10G10B10A2_UNORM)   : GBUFFER_A        (RG=10+10-bit Octahedral WorldNormal, B=packed flag+val, A=2b)
  RT2 (R8G8B8A8_TYPELESS)   : GBUFFER_B        (R=Metallic, G=Specular, B=Roughness, A[3:0]=ShadingModelID)
  RT3 (R8G8B8A8_TYPELESS)   : GBUFFER_C        (RGB=sRGB BaseColor, A=MaterialAO / IndirectIrradiance)
  RT4 (R16G16B16A16_UNORM)  : VELOCITY_BASE    (RG=signed sqrt-NDC velocity, BA=32-bit float dZ hi/lo16)
  RT5 (B8G8R8A8_TYPELESS)   : GBUFFER_D        (Model-dependent CustomData: SSS/Hair/ClearCoat/Model7)
  RT6 (B8G8R8A8_TYPELESS)   : GBUFFER_E        (Precomputed Shadow / 3D Sparse Volume GI factor in R)
  DSV (D32S8_TYPELESS)      : SceneDepth       (NEVER direct-copied live; HZB R16F used safely instead)

Post-BasePass Screen-Space targets:
  HZB_DEPTH     (R16_FLOAT, mip>=9, 2048x512 or 2048x1024) : Safe non-depth Reversed-Z pyramid
  SSAO          (R8_UNORM, internal res, UAV->SRV)          : SplitBentNormalAOCS
  SHADOW_MASK   (B8G8R8A8_TYPELESS, internal res, 1-RTV+DSV): ScreenSpaceShadowMask
  SSR           (R16G16B16A16_FLOAT, internal res)          : ScreenSpaceReflectionsPS (RGB + A confidence)
  SEP_TRANS     (R16G16B16A16_FLOAT, internal res, 1-RTV+DSV): SeparateTranslucency
  VELOCITY_COMB (R16G16_FLOAT, output res, UAV->SRV)        : VelocityCombineMain (full camera+object MV)
"""
import math
import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

NAME = 'df_ue4'
DISPLAY_NAME = 'Delta Force · UE4 GBuffer'
SOURCE_TAG = 'RESHADE_LIVE_DF_UE4_GBUFFER'
REPORT_PREFIX = 'DF_UE_F8_Report'
DEFAULT_CAPTURE_SUBDIR = 'df_live_capture'
DEFAULT_OUTPUT_SUBDIR = 'cod_hq_live'
ADDON_NAME = 'DfLive.addon64'
FX_NAME = 'DfLive.fx'
PROCESS_NAMES = ('deltaforceclient-win64-shipping.exe', 'bhdclient-win64-shipping.exe')

CORE_ROLES = {
    'HZB_DEPTH',
    'SCENE_COLOR',
    'GBUFFER_A',
    'GBUFFER_B',
    'GBUFFER_C',
    'VELOCITY_BASE',
    'GBUFFER_D',
    'GBUFFER_E',
    'SSAO',
    'SHADOW_MASK',
    'SSR',
    'SEP_TRANS',
    'VELOCITY_COMB',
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
    34: 4,   # R16G16_FLOAT
    35: 4,   # R16G16_UNORM
    41: 4,   # R32_FLOAT
    54: 2,   # R16_FLOAT
    60: 1,   # R8_TYPELESS
    61: 1,   # R8_UNORM
    87: 4,   # B8G8R8A8_UNORM
    90: 4,   # B8G8R8A8_TYPELESS
    91: 4,   # B8G8R8A8_UNORM_SRGB
}

GROUPS = (
    (1, 2, 3, 4),      # G: GBuffer Geometry & Surface
    (5, 6, 7, 8),      # B: PBR Parameters & Compliance
    (9, 10, 11, 12),   # L: Lighting, Shadows & Screen-Space
    (13, 14, 15, 16),  # 4: Temporal, Translucency & GPU Budget
)
ORDER = tuple(item for group in GROUPS for item in group)
GROUP_NAMES = ('GBuffer基础', 'PBR规范', '光照与阴影', '时序与性能')
GROUP_KEYS = ('G', 'B', 'L', '4')

ITEMS = {
    # --- Group G: GBuffer Geometry & Surface ---
    1: dict(num='G1', name='线性深度 (HZB)', english='SceneDepth (HZB R16F)', units='m / logZ',
            title='线性深度',
            question='纵深分布、近远裁剪面精度与 HZB 遮挡剔除结构是否合理？',
            legend='固定对数 Reversed-Z 灰度（近亮远暗 · 0.15m..300m）',
            note='等待 HZB_DEPTH (R16_FLOAT mip>=9)'),
    2: dict(num='G2', name='世界法线 (GBufferA)', english='WorldNormal (Oct10)', units='XYZ',
            title='世界法线',
            question='法线贴图朝向、平滑组接缝与 LOD 减面法线跳变是否正常？',
            legend='DF 10+10-bit 八面体反解 → RGB (n*0.5+0.5)',
            note='等待 BasePass RT1 GBUFFER_A (R10G10B10A2)'),
    3: dict(num='G3', name='基础色 (GBufferC)', english='BaseColor (sRGB)', units='sRGB',
            title='基础色',
            question='去除光照后的固有色与贴图流送 Mip 清晰度是否准确？',
            legend='sRGB BaseColor 直出（无光照干扰）',
            note='等待 BasePass RT3 GBUFFER_C (RGBA8)'),
    4: dict(num='G4', name='着色模型', english='ShadingModelID', units='ID / %',
            title='着色模型',
            question='SSS / 头发 / 清漆 / 双面植被等高成本着色模型屏幕占比是否过高？',
            legend='黑=Unlit · 绿=DefaultLit · 红=SSS · 青=Model4 · 粉=SSSProf · 浅绿=Foliage · 紫=Model7',
            note='等待 BasePass RT2 GBUFFER_B.A (& 0xF)'),

    # --- Group B: PBR Parameters & Compliance ---
    5: dict(num='B1', name='粗糙度', english='Roughness', units='0-1',
            title='粗糙度',
            question='材质微表面粗糙度是否合理？低粗糙区（<0.25）是否导致高额 SSR 开销？',
            legend='线性灰度：黑=0.0 镜面光滑 · 白=1.0 完全粗糙',
            note='等待 BasePass RT2 GBUFFER_B.B'),
    6: dict(num='B2', name='金属度与高光', english='Metallic & Specular', units='0-1',
            title='金属度',
            question='金属度是否严格二值（非 0 即 1）？是否存在非物理半金属灰区？',
            legend='黑=非金属 · 白=金属 · 洋红告警=0.1~0.9 非二值灰区',
            note='等待 BasePass RT2 GBUFFER_B.R/G'),
    7: dict(num='B3', name='PBR 能量合规', english='PBR Albedo Validator', units='Warn%',
            title='PBR 合规',
            question='哪些资产基础色过暗/过亮或金属反照率偏低，违背 PBR 能量守恒？',
            legend='蓝=非金属<sRGB30 · 红=非金属>240 · 橙=金属<180 · 灰底=合规',
            note='等待 GBUFFER_C + GBUFFER_B'),
    8: dict(num='B4', name='材质数据D / AO', english='GBufferD & MaterialAO', units='Custom',
            title='材质D/AO',
            question='SSS 透射/次法线自定义通道与烘焙材质 AO 是否生效？',
            legend='彩色=GBufferD 非零自定义通道 · 灰度=GBufferC.A 材质 AO',
            note='等待 BasePass RT5 GBUFFER_D + RT3.A'),

    # --- Group L: Lighting, Shadows & Screen-Space ---
    9: dict(num='L1', name='场景曝光 (EV)', english='SceneColor Luminance EV', units='EV',
            title='场景曝光',
            question='延迟光照后的布光对比度、自发光 HDR 爆点与自动曝光是否健康？',
            legend='蓝<-2EV · 绿=0~+2EV 正常 · 黄=+2~+4EV · 橙/红>+6EV 过曝',
            note='等待 BasePass/Lighting RT0 SCENE_COLOR (RGBA16F)'),
    10: dict(num='L2', name='屏幕阴影与图集', english='ScreenShadowMask & Pool', units='0-1/MB',
             title='屏幕阴影',
             question='阴影遮罩是否漏光/断层？4K 阴影图集池显存与 Shadow Draw 是否过高？',
             legend='灰度=受光可见度 · 顶栏=阴影池 MB & shadow_draws',
             note='等待 SHADOW_MASK (BGRA8) + perf.json'),
    11: dict(num='L3', name='环境光遮蔽 SSAO', english='SSAO / SSRTAO', units='0-1',
             title='SSAO',
             question='屏幕空间遮蔽强度、半径与接触暗角是否自然无噪点？',
             legend='线性灰度：白=无遮蔽 · 黑=强遮蔽',
             note='等待 SSAO (R8_UNORM UAV->SRV)'),
    12: dict(num='L4', name='屏幕空间反射 SSR', english='Screen Space Reflections', units='HDR/Cov%',
             title='SSR 反射',
             question='SSR 覆盖面积、地面/水面反射质量与边缘置信淡出是否合理？',
             legend='HDR 色调映射反射 + 青边=置信权重边界',
             note='等待 SSR (RGBA16F)'),

    # --- Group 4: Temporal, Translucency & GPU Budget ---
    13: dict(num='T1', name='运动矢量', english='Motion Vectors', units='px',
             title='运动矢量',
             question='动态角色/武器/植被是否漏写运动矢量导致 DLSS/TAA 鬼影？',
             legend='色相=方向 · 亮度=幅度(px/8) · 暗蓝=静态区',
             note='等待 VELOCITY_COMB (R16G16F) / VELOCITY_BASE (RT4)'),
    14: dict(num='T2', name='独立半透明覆盖', english='Separate Translucency', units='Cov%',
             title='半透明覆盖',
             question='烟雾、粒子、玻璃等半透明 Pass 的屏幕覆盖率与 Draw 次数是否过高？',
             legend='深底=0 · 蓝→绿→黄→红=半透明亮度热力',
             note='等待 SEP_TRANS (RGBA16F)'),
    15: dict(num='T3', name='缩放与 Pass 预算', english='Resolution & Pass Budget', units='ms/Draw',
             title='Pass 预算',
             question='DLSS 内部分辨率缩放收益与各阶段 Draw/Dispatch 预算花在哪？',
             legend='内部分辨率缩放% + Shadow/PrePass/BasePass/Light/Trans 柱状图',
             note='等待 perf.json 阶段统计'),
    16: dict(num='T4', name='RT 与 3D 显存账本', english='RT & 3D Volume VRAM', units='MB',
             title='RT 显存账本',
             question='GBuffer、4K 阴影池、DLSS 历史与 3D Volume GI 共占多少 MB 显存？',
             legend='蓝=阴影/深度 · 青=GBuffer · 绿=HDR RT · 紫=3D 体积',
             note='等待 perf.json 显存盘点'),
}

UE_COUNTERPARTS = {
    1: 'UE Buffer Visualization -> SceneDepth / HZB',
    2: 'UE Buffer Visualization -> WorldNormal (DF 10+10-bit Octahedral)',
    3: 'UE Buffer Visualization -> BaseColor (sRGB)',
    4: 'UE Buffer Visualization -> ShadingModel (GBufferB.A & 0xF)',
    5: 'UE Buffer Visualization -> Roughness (GBufferB.B)',
    6: 'UE Buffer Visualization -> Metallic / Specular (GBufferB.R/G)',
    7: 'TA PBR Albedo & Metalness Energy Compliance Validator',
    8: 'UE Buffer Visualization -> CustomData (GBufferD) & MaterialAO (GBufferC.A)',
    9: 'UE Show -> Visualize -> HDR (Eye Adaptation / EV False Color)',
    10: 'UE ScreenSpaceShadowMask + CSM/Shadow Atlas Pool Budget',
    11: 'UE Buffer Visualization -> AmbientOcclusion (SSAO / SSRTAO)',
    12: 'UE ScreenSpaceReflections (RGB + Alpha Confidence)',
    13: 'UE Buffer Visualization -> Velocity (DLSS Combined + BasePass Dynamic)',
    14: 'UE SeparateTranslucency Coverage & Overdraw Budget',
    15: 'UE Stat GPU / Stat SceneRendering / ScreenPercentage Scaling',
    16: 'UE r.DumpRenderTargets / RenderResourceViewer VRAM Ledger',
    17: 'UE Buffer Visualization -> PrecomputedShadowFactors (GBufferE / Volume GI)',
}

REF_ITEM_17 = dict(
    num='REF',
    name='预计算阴影 / Volume GI (GBufferE)',
    english='GBufferE Precomputed Shadow / GI',
    units='0-1',
    question='3D Sparse Volume GI / 预计算阴影因子在场景中的覆盖是否连续？',
    legend='线性灰度：GBufferE.R 通道（0=全遮蔽，1=无遮蔽）',
)

LAUNCHER_CHANNELS = [
    ('1',  'G1 线性深度',     'HZB R16F'),
    ('2',  'G2 世界法线',     'GBufA Oct10'),
    ('3',  'G3 基础色',       'GBufC sRGB'),
    ('4',  'G4 着色模型',     'SM ID'),
    ('5',  'B1 粗糙度',       'Roughness'),
    ('6',  'B2 金属度',       'Metal/Spec'),
    ('7',  'B3 PBR 合规',     'Albedo Warn'),
    ('8',  'B4 材质D / AO',   'GBufD+AO'),
    ('9',  'L1 场景曝光 EV',  'HDR EV'),
    ('10', 'L2 屏幕阴影',     'ShadowMask'),
    ('11', 'L3 SSAO 遮蔽',    'SSAO R8'),
    ('12', 'L4 SSR 反射',     'SSR RGBA16F'),
    ('13', 'T1 运动矢量',     'Velocity'),
    ('14', 'T2 独立半透明',   'SepTrans'),
    ('15', 'T3 Pass 预算卡',  'Scale/Draws'),
    ('16', 'T4 RT 显存账本',  'VRAM MB'),
]

METRIC_META = [
    ('full_w', 'px', 'Internal render width (GBuffer/BasePass)'),
    ('full_h', 'px', 'Internal render height (GBuffer/BasePass)'),
    ('out_w', 'px', 'Output swapchain width'),
    ('out_h', 'px', 'Output swapchain height'),
    ('upscale_pct', '%', 'Internal / Output linear resolution ratio'),
    ('pixel_ratio_pct', '%', 'Internal / Output pixel area ratio'),
    ('frame_ms', 'ms', 'Present-to-present frame time'),
    ('fps', 'fps', 'Instant frames per second'),
    ('addon_gpu_ms', 'ms', 'DfLive addon GPU overhead'),
    ('draws', 'count', 'Direct Draw calls'),
    ('draws_indexed', 'count', 'Direct DrawIndexed calls'),
    ('indirect', 'count', 'ExecuteIndirect calls'),
    ('dispatches', 'count', 'Compute Dispatch calls'),
    ('shadow_draws', 'count', 'Shadow pass draw calls'),
    ('prepass_draws', 'count', 'Depth PrePass draw calls'),
    ('basepass_draws', 'count', 'BasePass 7-MRT draw calls'),
    ('lighting_draws', 'count', 'Deferred Lighting draw calls'),
    ('trans_draws', 'count', 'Separate Translucency draw calls'),
    ('rt_count', 'count', 'Non-BC screen/UAV RT count'),
    ('rt_vram_mb', 'MB', 'Estimated RT VRAM footprint'),
    ('shadow_pool_mb', 'MB', 'Estimated Shadow Depth Pool VRAM'),
    ('probe_3d_count', 'count', 'Texture3D Volume GI / Fog count'),
    ('probe_3d_vram_mb', 'MB', 'Estimated 3D volume VRAM'),
    ('non_default_lit_pct', '%', 'Non-DefaultLit ShadingModel coverage (SSS/Hair/Foliage/ClearCoat)'),
    ('low_rough_pct', '%', 'Lit pixels with Roughness < 0.25 (SSR workload driver)'),
    ('metal_pct', '%', 'Metallic >= 0.9 pixel coverage'),
    ('mid_metal_warn_pct', '%', 'Non-binary Metallic (0.1..0.9) warning pixels'),
    ('pbr_violation_pct', '%', 'PBR BaseColor/Metalness energy violation ratio'),
    ('mat_ao_mean', '0-1', 'Mean Material AO (GBufferC.A)'),
    ('ssao_mean', '0-1', 'Mean SSAO visibility'),
    ('ssr_cov_pct', '%', 'SSR active screen coverage'),
    ('overexposed_pct', '%', 'SceneColor HDR > 8.0 overexposed ratio'),
    ('lum_p50', 'nit', 'SceneColor median linear luminance'),
    ('lum_p99', 'nit', 'SceneColor p99 linear luminance'),
    ('dyn_mv_pct', '%', 'BasePass RT4 dynamic velocity coverage'),
    ('vel_p50_px', 'px', 'Motion vector p50 magnitude'),
    ('vel_p99_px', 'px', 'Motion vector p99 magnitude'),
    ('trans_cov_pct', '%', 'Separate Translucency coverage'),
    ('z_p1_m', 'm', 'Depth p1 (near percentile)'),
    ('z_p50_m', 'm', 'Depth p50 (median)'),
    ('z_p99_m', 'm', 'Depth p99 (far percentile)'),
]

# Fixed UE4 ShadingModelID palette (RGB 0..255)
SHADING_MODEL_NAMES = {
    0: 'Unlit',
    1: 'DefaultLit',
    2: 'Subsurface',
    3: 'PreintSkin',
    4: 'ClearCoat/M4',
    5: 'SSSProfile',
    6: 'TwoSidedFoliage',
    7: 'Hair/M7',
    8: 'Cloth',
    9: 'Eye',
    10: 'SingleLayerWater',
    11: 'ThinTranslucent',
    12: 'DFCustom12',
}

SHADING_MODEL_PALETTE = np.array([
    [18, 22, 30],     # 0: Unlit / Sky
    [46, 204, 113],   # 1: DefaultLit (green)
    [231, 76, 60],    # 2: Subsurface (red)
    [230, 126, 34],   # 3: PreintegratedSkin (orange)
    [26, 188, 156],   # 4: ClearCoat / DF Model4 (cyan)
    [244, 114, 182],  # 5: SubsurfaceProfile (pink)
    [132, 204, 22],   # 6: TwoSidedFoliage (lime)
    [168, 85, 247],   # 7: Hair / DF Model7 (purple)
    [56, 189, 248],   # 8: Cloth (sky blue)
    [250, 204, 21],   # 9: Eye (yellow)
    [59, 130, 246],   # 10: SingleLayerWater (blue)
    [251, 146, 60],   # 11: ThinTranslucent (amber)
    [148, 163, 184],  # 12..15: Custom/Other
    [203, 213, 225],
    [248, 113, 113],
    [253, 224, 71],
], dtype=np.uint8)

_FONTS = {}


def _font(size, bold=False):
    key = (int(size), bool(bold))
    if key not in _FONTS:
        p = r'C:\Windows\Fonts\msyhbd.ttc' if bold else r'C:\Windows\Fonts\msyh.ttc'
        try:
            _FONTS[key] = ImageFont.truetype(p, int(size))
        except OSError:
            _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def _view_2d(rows, dtype, h, w, channels=0):
    arr = np.frombuffer(np.ascontiguousarray(rows), dtype=dtype)
    return arr.reshape(h, w, channels) if channels else arr.reshape(h, w)


def _hsv_to_rgb(h, s, v):
    h6 = (h % 1.0) * 6.0
    i = np.floor(h6).astype(np.int32)
    f = h6 - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    r = np.select([i == 0, i == 1, i == 2, i == 3, i == 4], [v, q, p, p, t], default=v)
    g = np.select([i == 0, i == 1, i == 2, i == 3, i == 4], [t, v, v, q, p], default=p)
    b = np.select([i == 0, i == 1, i == 2, i == 3, i == 4], [p, p, t, v, v], default=q)
    return np.stack([r, g, b], axis=-1)


def _thermal_rgb(t):
    t = np.clip(t, 0.0, 1.0)
    r = np.clip(1.5 - np.abs(4.0 * t - 3.0), 0.0, 1.0)
    g = np.clip(1.5 - np.abs(4.0 * t - 2.0), 0.0, 1.0)
    b = np.clip(1.5 - np.abs(4.0 * t - 1.0), 0.0, 1.0)
    return np.stack([r, g, b], axis=-1)


def _hdr_tonemap(a):
    a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
    a = np.maximum(a, 0.0)
    return np.power(a / (1.0 + a), 1.0 / 2.2)


def _decode_r11g11b10(rows, w, h):
    u = _view_2d(rows, '<u4', h, w)
    r = ((u & 0x7FF) << 4).astype('<u2').view('<f2').astype(np.float32)
    g = (((u >> 11) & 0x7FF) << 4).astype('<u2').view('<f2').astype(np.float32)
    b = (((u >> 22) & 0x3FF) << 5).astype('<u2').view('<f2').astype(np.float32)
    return np.stack([r, g, b], axis=-1)


# ---------------------------------------------------------------------------
# Exact DF UE4 DXIL-Verified Decoders
# ---------------------------------------------------------------------------

def encode_oct10_world_normal(n_xyz: np.ndarray) -> np.ndarray:
    """Reference forward encoder matching frame27288 EID 7770 PS L896-924 (for unit tests)."""
    nx, ny, nz = n_xyz[..., 0], n_xyz[..., 1], n_xyz[..., 2]
    l1 = np.maximum(np.abs(nx) + np.abs(ny) + np.abs(nz), 1e-8)
    px = nx / l1
    py = ny / l1
    neg = nz <= 0.0
    fx = np.where(neg, (1.0 - np.abs(py)) * np.where(px >= 0.0, 1.0, -1.0), px)
    fy = np.where(neg, (1.0 - np.abs(px)) * np.where(py >= 0.0, 1.0, -1.0), py)
    r10 = np.clip(np.round((fx * 0.5 + 0.5) * 1023.0), 0, 1023).astype(np.uint32)
    g10 = np.clip(np.round((fy * 0.5 + 0.5) * 1023.0), 0, 1023).astype(np.uint32)
    return r10 | (g10 << 10)


def decode_oct10_world_normal(u32: np.ndarray) -> np.ndarray:
    """Exact inverse of DF BasePass RT1 (R10G10B10A2_UNORM) RG octahedral world normal."""
    ox = ((u32 & 0x3FF).astype(np.float32) / 1023.0) * 2.0 - 1.0
    oy = (((u32 >> 10) & 0x3FF).astype(np.float32) / 1023.0) * 2.0 - 1.0
    oz = 1.0 - np.abs(ox) - np.abs(oy)
    neg = oz < 0.0
    nx = np.where(neg, (1.0 - np.abs(oy)) * np.where(ox >= 0.0, 1.0, -1.0), ox)
    ny = np.where(neg, (1.0 - np.abs(ox)) * np.where(oy >= 0.0, 1.0, -1.0), oy)
    nz = oz
    inv_len = 1.0 / np.maximum(np.sqrt(nx * nx + ny * ny + nz * nz), 1e-6)
    return np.stack([nx * inv_len, ny * inv_len, nz * inv_len], axis=-1)


def encode_df_velocity_rg(vx_ndc: np.ndarray, vy_ndc: np.ndarray) -> tuple:
    """Reference forward encoder matching frame27288 EID 7770 PS L848-857 (for unit tests)."""
    ex = np.clip(np.sign(vx_ndc) * np.sqrt(np.abs(vx_ndc)) * 0.352846 + 0.499992, 0.0, 1.0)
    ey = np.clip(np.sign(vy_ndc) * np.sqrt(np.abs(vy_ndc)) * 0.352846 + 0.499992, 0.0, 1.0)
    return (np.round(ex * 65535.0).astype(np.uint16), np.round(ey * 65535.0).astype(np.uint16))


def decode_df_velocity_rg(u16_r: np.ndarray, u16_g: np.ndarray):
    """Exact inverse of DF BasePass RT4 (R16G16B16A16_UNORM) RG signed-sqrt NDC velocity."""
    active = (u16_r != 0) | (u16_g != 0)
    dx = (u16_r.astype(np.float32) / 65535.0 - 0.499992) / 0.352846
    dy = (u16_g.astype(np.float32) / 65535.0 - 0.499992) / 0.352846
    vx_ndc = np.where(active, np.sign(dx) * (dx * dx), 0.0)
    vy_ndc = np.where(active, np.sign(dy) * (dy * dy), 0.0)
    return vx_ndc, vy_ndc, active


def decode_hzb_depth(rows, w, h):
    """Decode UE4 Reversed-Z HZB R16_FLOAT with fixed physical log exposure (0.15m..300m)."""
    d = _view_2d(rows, '<f2', h, w).astype(np.float32)
    if w >= 1600 and h >= 800:
        d = d[0::2, 0::2]
    valid = np.isfinite(d) & (d > 1e-6) & (d <= 1.0001)
    near_m = float(os.environ.get('DF_NEAR_M', '0.01'))
    z_m = np.where(valid, near_m / np.maximum(d, 1e-6), 0.0)
    z_near, z_far, mid_scale = 0.15, 300.0, 0.25
    norm = np.log1p(np.maximum(z_m - z_near, 0.0) * mid_scale) / math.log1p((z_far - z_near) * mid_scale)
    disp = np.where(valid, 1.0 - np.clip(norm, 0.0, 1.0) * 0.92, 0.0)
    g = np.uint8(np.clip(disp, 0.0, 1.0) * 255)
    im = Image.fromarray(np.dstack([g, g, g]))
    zv = z_m[valid]
    if zv.size > 0:
        p1, p50, p99 = [round(float(x), 3) for x in np.percentile(zv, [1, 50, 99])]
    else:
        p1 = p50 = p99 = 0.0
    stats = {
        'valid_pct': round(float(valid.mean() * 100.0), 2),
        'z_p1_m': p1, 'z_p50_m': p50, 'z_p99_m': p99,
        'near_m': near_m,
    }
    return {'main': im}, stats, {}


def decode_gbuffer_a(rows, w, h):
    """Decode BasePass RT1 GBufferA (R10G10B10A2_UNORM) -> Oct10 WorldNormal."""
    u = _view_2d(rows, '<u4', h, w)
    if w >= 1600 and h >= 800:
        u = u[0::2, 0::2]
    valid = u != 0
    n_xyz = decode_oct10_world_normal(u)
    rgb = np.clip(n_xyz * 0.5 + 0.5, 0.0, 1.0)
    rgb_u8 = np.uint8(rgb * 255)
    rgb_u8[~valid] = (12, 16, 22)
    b10 = (u >> 20) & 0x3FF
    flag_pct = float((((b10 >> 9) & 1) & valid).sum() * 100.0 / max(int(valid.sum()), 1))
    stats = {
        'nz_pct': round(float(valid.mean() * 100.0), 2),
        'packed_b_flag_pct': round(flag_pct, 2),
        'oct': '10+10b',
    }
    return {'main': Image.fromarray(rgb_u8)}, stats, {}


def decode_gbuffer_b(rows, w, h):
    """Decode BasePass RT2 GBufferB (R8G8B8A8_TYPELESS/UNORM) -> ShadingModel, Roughness, Metallic."""
    rgba = _view_2d(rows, np.uint8, h, w, 4)
    if w >= 1600 and h >= 800:
        rgba = rgba[0::2, 0::2]
    met = rgba[..., 0].astype(np.float32) * (1.0 / 255.0)
    spec = rgba[..., 1].astype(np.float32) * (1.0 / 255.0)
    rough = rgba[..., 2].astype(np.float32) * (1.0 / 255.0)
    sm_id = rgba[..., 3] & 0x0F
    lit = sm_id > 0
    lit_cnt = max(int(lit.sum()), 1)

    # G4: ShadingModelID fixed palette
    sm_rgb = SHADING_MODEL_PALETTE[sm_id]
    im_sm = Image.fromarray(sm_rgb)

    counts = np.bincount(sm_id.ravel(), minlength=16)
    total_px = max(int(sm_id.size), 1)
    top_models = {}
    for mid in np.argsort(-counts):
        if counts[mid] == 0:
            continue
        pct = round(100.0 * float(counts[mid]) / total_px, 1)
        if pct >= 0.2:
            top_models[SHADING_MODEL_NAMES.get(int(mid), f'M{int(mid)}')] = pct
        if len(top_models) >= 4:
            break
    non_default_lit = float(((sm_id > 1)).sum() * 100.0 / lit_cnt)

    # B1: Roughness linear grayscale
    r_u8 = np.where(lit, rgba[..., 2], 14).astype(np.uint8)
    im_rough = Image.fromarray(np.dstack([r_u8, r_u8, r_u8]))
    low_rough_pct = float(((rough < 0.25) & lit).sum() * 100.0 / lit_cnt)
    rough_mean = float(rough[lit].mean()) if lit.any() else 0.0

    # B2: Metallic linear grayscale + magenta warning on non-binary [0.10, 0.90]
    m_u8 = np.where(lit, rgba[..., 0], 14).astype(np.uint8)
    m_rgb = np.dstack([m_u8, m_u8, m_u8])
    mid_warn = lit & (met > 0.10) & (met < 0.90)
    m_rgb[mid_warn] = (236, 72, 153)
    im_metal = Image.fromarray(m_rgb)

    metal_pct = float(((met >= 0.90) & lit).sum() * 100.0 / lit_cnt)
    mid_warn_pct = float(mid_warn.sum() * 100.0 / lit_cnt)
    spec_non05_pct = float(((np.abs(spec - 0.5) > 0.08) & lit).sum() * 100.0 / lit_cnt)

    stats = {
        'nz_pct': round(float(lit.mean() * 100.0), 2),
        'non_default_lit_pct': round(non_default_lit, 2),
        'top_models': top_models,
        'rough_mean': round(rough_mean, 3),
        'low_rough_pct': round(low_rough_pct, 2),
        'metal_pct': round(metal_pct, 2),
        'mid_metal_warn_pct': round(mid_warn_pct, 2),
        'spec_non05_pct': round(spec_non05_pct, 2),
    }
    extra = {
        'metallic': met,
        'roughness': rough,
        'sm_id': sm_id,
    }
    return {
        'g4_shading': im_sm,
        'b1_roughness': im_rough,
        'b2_metallic': im_metal,
        'main': im_sm,
    }, stats, extra


def decode_gbuffer_c(rows, w, h, gb_ctx=None):
    """Decode BasePass RT3 GBufferC (R8G8B8A8_TYPELESS/SRGB) -> BaseColor + B3 PBR Validator."""
    rgba = _view_2d(rows, np.uint8, h, w, 4)
    if w >= 1600 and h >= 800:
        rgba = rgba[0::2, 0::2]
    rgb_u8 = rgba[..., :3]
    ao_u8 = rgba[..., 3]
    im_bc = Image.fromarray(rgb_u8)

    # Compute PBR energy compliance using sRGB luminance (standard UE4/PBR reference thresholds)
    luma = (0.2126 * rgb_u8[..., 0].astype(np.float32) +
            0.7152 * rgb_u8[..., 1].astype(np.float32) +
            0.0722 * rgb_u8[..., 2].astype(np.float32))

    if gb_ctx is not None and gb_ctx['sm_id'].shape == luma.shape:
        lit = gb_ctx['sm_id'] > 0
        is_metal = gb_ctx['metallic'] >= 0.5
    else:
        lit = rgb_u8.max(axis=2) > 0
        is_metal = np.zeros_like(lit)

    lit_cnt = max(int(lit.sum()), 1)
    too_dark = lit & (~is_metal) & (luma < 30.0)
    too_bright = lit & (~is_metal) & (luma > 240.0)
    dark_metal = lit & is_metal & (luma < 180.0)
    viol = too_dark | too_bright | dark_metal

    # Neutral desaturated backdrop for compliant pixels so violations pop cleanly
    gray = np.clip(luma * 0.35 + 16.0, 12.0, 120.0).astype(np.uint8)
    val_rgb = np.dstack([gray, gray, gray])
    val_rgb[~lit] = (14, 18, 26)
    val_rgb[too_dark] = (59, 130, 246)     # Blue: dielectric < sRGB 30
    val_rgb[too_bright] = (239, 68, 68)    # Red:  dielectric > sRGB 240
    val_rgb[dark_metal] = (249, 115, 22)   # Orange: metal < sRGB 180
    im_pbr = Image.fromarray(val_rgb)

    stats = {
        'nz_pct': round(float(lit.mean() * 100.0), 2),
        'pbr_violation_pct': round(float(viol.sum() * 100.0 / lit_cnt), 2),
        'too_dark_pct': round(float(too_dark.sum() * 100.0 / lit_cnt), 2),
        'too_bright_pct': round(float(too_bright.sum() * 100.0 / lit_cnt), 2),
        'dark_metal_pct': round(float(dark_metal.sum() * 100.0 / lit_cnt), 2),
        'mat_ao_mean': round(float(ao_u8[lit].mean() / 255.0) if lit.any() else 0.0, 3),
    }
    extra = {'mat_ao': ao_u8}
    return {'main': im_bc, 'b3_pbr': im_pbr}, stats, extra


def decode_gbuffer_d(rows, w, h, fmt, ao_ctx=None):
    """Decode BasePass RT5 GBufferD (BGRA8/RGBA8) + optional GBufferC.A Material AO backdrop."""
    raw = _view_2d(rows, np.uint8, h, w, 4)
    if w >= 1600 and h >= 800:
        raw = raw[0::2, 0::2]
    if fmt in (87, 90, 91):
        rgba = raw[..., [2, 1, 0, 3]]
    else:
        rgba = raw
    custom_nz = (rgba[..., :3].max(axis=2) > 2) | (rgba[..., 3] > 2)
    nz_pct = float(custom_nz.mean() * 100.0)
    if ao_ctx is not None and ao_ctx.shape == custom_nz.shape:
        base = np.dstack([ao_ctx, ao_ctx, ao_ctx]).astype(np.float32) * 0.72
        vis = np.where(custom_nz[..., None], np.clip(rgba[..., :3].astype(np.float32) * 1.15 + 24.0, 0, 255), base)
        out_u8 = vis.astype(np.uint8)
        mat_ao_mean = round(float(ao_ctx.mean() / 255.0), 3)
    else:
        out_u8 = rgba[..., :3]
        mat_ao_mean = 0.0
    stats = {'nz_pct': round(nz_pct, 2), 'mat_ao_mean': mat_ao_mean}
    return {'main': Image.fromarray(out_u8)}, stats, {}


def decode_gbuffer_e(rows, w, h, fmt):
    """Decode BasePass RT6 GBufferE (BGRA8/RGBA8) -> Precomputed Shadow / 3D Volume GI factor."""
    raw = _view_2d(rows, np.uint8, h, w, 4)
    if w >= 1600 and h >= 800:
        raw = raw[0::2, 0::2]
    r = raw[..., 2] if fmt in (87, 90, 91) else raw[..., 0]
    im = Image.fromarray(np.dstack([r, r, r]))
    stats = {
        'nz_pct': round(float((r > 0).mean() * 100.0), 2),
        'gi_factor_mean': round(float(r.mean() / 255.0), 3),
    }
    return {'main': im}, stats, {}


def decode_scene_color_ev(rows, w, h, fmt):
    """Decode SceneColor (RGBA16F or R11G11B10F) -> Fixed EV false-color luminance exposure map."""
    if fmt == 10:
        a = _view_2d(rows, '<f2', h, w, 4)
        if w >= 1600 and h >= 800:
            a = a[0::2, 0::2]
        rgb = a[..., :3].astype(np.float32)
    else:
        rgb = _decode_r11g11b10(rows, w, h)
        if w >= 1600 and h >= 800:
            rgb = rgb[0::2, 0::2]
    rgb = np.nan_to_num(rgb, nan=0.0, posinf=0.0, neginf=0.0)
    rgb = np.maximum(rgb, 0.0)
    lum = 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]
    nz = lum > 1e-5
    ev = np.log2(np.maximum(lum, 1e-5))
    # Map EV [-6 .. +8] to fixed thermal bands: <-2 blue, 0..2 green, 2..4 yellow, >6 magenta-red
    t = np.clip((ev + 6.0) / 14.0, 0.0, 1.0)
    fc = _thermal_rgb(t)
    over = lum > 8.0
    fc[over] = (1.0, 0.12, 0.45)
    fc[~nz] = (0.04, 0.06, 0.10)
    im = Image.fromarray(np.uint8(np.clip(fc, 0.0, 1.0) * 255))

    lv = lum[nz]
    p50, p99 = (round(float(np.percentile(lv, 50)), 4), round(float(np.percentile(lv, 99)), 3)) if lv.size else (0.0, 0.0)
    stats = {
        'nz_pct': round(float(nz.mean() * 100.0), 2),
        'lum_p50': p50, 'lum_p99': p99,
        'overexposed_pct': round(float(over.mean() * 100.0), 2),
    }
    return {'main': im}, stats, {}


def decode_shadow_mask(rows, w, h, fmt):
    """Decode ScreenSpaceShadowMask (BGRA8 / RGBA8)."""
    raw = _view_2d(rows, np.uint8, h, w, 4)
    if w >= 1600 and h >= 800:
        raw = raw[0::2, 0::2]
    rgba = raw[..., [2, 1, 0, 3]] if fmt in (87, 90, 91) else raw
    # Combine directional/point shadow channels (frame27288 EID 8386 writes BGRA8; Wen4 EID 4501 squares B/A)
    f = rgba.astype(np.float32) * (1.0 / 255.0)
    vis = np.minimum(f[..., 0], np.minimum(f[..., 2], f[..., 3]))
    if float(vis.std()) < 1e-3:
        vis = f[..., 0]
    g = np.uint8(np.clip(vis, 0.0, 1.0) * 255)
    im = Image.fromarray(np.dstack([g, g, g]))
    stats = {
        'nz_pct': round(float((g > 0).mean() * 100.0), 2),
        'shadow_mean': round(float(vis.mean()), 3),
    }
    return {'main': im}, stats, {}


def decode_ssao(rows, w, h):
    """Decode SplitBentNormalAOCS SSAO (R8_UNORM)."""
    a = _view_2d(rows, np.uint8, h, w)
    if w >= 1600 and h >= 800:
        a = a[0::2, 0::2]
    im = Image.fromarray(np.dstack([a, a, a]))
    stats = {
        'nz_pct': round(float((a > 0).mean() * 100.0), 2),
        'ssao_mean': round(float(a.mean() / 255.0), 3),
        'dark_pct': round(float((a < 128).mean() * 100.0), 2),
    }
    return {'main': im}, stats, {}


def decode_ssr(rows, w, h):
    """Decode ScreenSpaceReflectionsPS (RGBA16F: RGB reflection + A confidence)."""
    a = _view_2d(rows, '<f2', h, w, 4)
    if w >= 1600 and h >= 800:
        a = a[0::2, 0::2]
    af = np.nan_to_num(a.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    rgb = _hdr_tonemap(af[..., :3])
    alpha = np.clip(af[..., 3], 0.0, 1.0)
    cov = (alpha > 0.02) | (af[..., :3].max(axis=2) > 1e-3)
    # Subtle cyan rim on SSR confidence transition
    edge = np.abs(np.diff(alpha, axis=1, prepend=alpha[:, :1])) + np.abs(np.diff(alpha, axis=0, prepend=alpha[:1, :]))
    rgb = np.clip(rgb + np.clip(edge * 2.5, 0.0, 0.6)[..., None] * np.array([0.1, 0.8, 0.9], dtype=np.float32), 0.0, 1.0)
    im = Image.fromarray(np.uint8(rgb * 255))
    stats = {
        'nz_pct': round(float(cov.mean() * 100.0), 2),
        'ssr_cov_pct': round(float(cov.mean() * 100.0), 2),
        'ssr_mean_alpha': round(float(alpha[cov].mean()) if cov.any() else 0.0, 3),
    }
    return {'main': im}, stats, {}


def decode_velocity_basepass(rows, w, h):
    """Decode BasePass RT4 Dynamic Velocity (R16G16B16A16_UNORM, exact DF sqrt-NDC inverse)."""
    u16 = _view_2d(rows, '<u2', h, w, 4)
    if w >= 1600 and h >= 800:
        u16 = u16[0::2, 0::2]
    dh, dw = u16.shape[:2]
    vx_ndc, vy_ndc, active = decode_df_velocity_rg(u16[..., 0], u16[..., 1])
    vx_px = vx_ndc * (w * 0.5)
    vy_px = vy_ndc * (h * 0.5)
    mag = np.sqrt(vx_px * vx_px + vy_px * vy_px)
    ang = (np.arctan2(vy_px, vx_px) / (2.0 * math.pi)) + 0.5
    val = np.clip(mag / 8.0, 0.0, 1.0)
    rgb = _hsv_to_rgb(ang, np.full_like(ang, 0.92), np.where(active, np.maximum(val, 0.22), 0.0))
    rgb[~active] = (0.05, 0.08, 0.14)
    im = Image.fromarray(np.uint8(np.clip(rgb, 0.0, 1.0) * 255))
    mv = mag[active]
    p50, p99 = (round(float(np.percentile(mv, 50)), 3), round(float(np.percentile(mv, 99)), 3)) if mv.size else (0.0, 0.0)
    dyn_pct = round(float(active.mean() * 100.0), 2)
    stats = {
        'nz_pct': dyn_pct,
        'dyn_mv_pct': dyn_pct,
        'vel_p50_px': p50, 'vel_p99_px': p99,
        'unit': 'px (BasePass RT4)',
    }
    return {'main': im}, stats, {}


def decode_velocity_combined(rows, w, h):
    """Decode VelocityCombineMain output-res R16G16_FLOAT motion vectors."""
    vel = _view_2d(rows, '<f2', h, w, 2)
    if w >= 1600 and h >= 800:
        vel = vel[0::2, 0::2]
    vel = vel.astype(np.float32)
    fin = np.isfinite(vel).all(axis=-1)
    vx = np.where(fin, vel[..., 0], 0.0)
    vy = np.where(fin, vel[..., 1], 0.0)
    # VelocityCombineMain (DLSS input, frame27288 EID 11268 R40597) outputs pixel units directly
    vx_px, vy_px = vx, vy
    unit = 'px'
    mag = np.sqrt(vx_px * vx_px + vy_px * vy_px)
    ang = (np.arctan2(vy_px, vx_px) / (2.0 * math.pi)) + 0.5
    val = np.clip(mag / 8.0, 0.0, 1.0)
    rgb = _hsv_to_rgb(ang, np.full_like(ang, 0.90), val)
    zero_mask = (mag < 0.05) & fin
    rgb[zero_mask] = (0.06, 0.09, 0.16)
    im = Image.fromarray(np.uint8(np.clip(rgb, 0.0, 1.0) * 255))
    mv = mag[fin]
    p50, p99 = (round(float(np.percentile(mv, 50)), 3), round(float(np.percentile(mv, 99)), 3)) if mv.size else (0.0, 0.0)
    stats = {
        'finite_pct': round(float(fin.mean() * 100.0), 2),
        'nz_pct': round(float((~zero_mask).mean() * 100.0), 2),
        'zero_mv_pct': round(float(zero_mask.mean() * 100.0), 2),
        'vel_p50_px': p50, 'vel_p99_px': p99,
        'unit': unit,
    }
    return {'main': im}, stats, {}


def decode_sep_translucency(rows, w, h):
    """Decode SeparateTranslucency (RGBA16F) coverage & luminance thermal map."""
    a = _view_2d(rows, '<f2', h, w, 4)
    if w >= 1600 and h >= 800:
        a = a[0::2, 0::2]
    af = np.nan_to_num(a[..., :3].astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    lum = np.maximum(af, 0.0).max(axis=2)
    cov = lum > 1e-4
    cov_pct = float(cov.mean() * 100.0)
    heat = np.where(cov, np.clip(np.log1p(lum * 3.0) / 2.2, 0.15, 1.0), 0.0)
    rgb = np.where(cov[..., None], _thermal_rgb(heat), np.array([0.05, 0.07, 0.11], dtype=np.float32))
    im = Image.fromarray(np.uint8(np.clip(rgb, 0.0, 1.0) * 255))
    stats = {'trans_cov_pct': round(cov_pct, 2), 'nz_pct': round(cov_pct, 2)}
    return {'main': im}, stats, {}


def render_shadow_pool_card(shadow_img, perf):
    """Overlay Shadow Depth Pool VRAM + shadow_draws budget onto L2 ShadowMask."""
    base = shadow_img.resize((960, 404), Image.Resampling.BILINEAR) if shadow_img is not None else Image.new('RGB', (960, 404), (14, 18, 26))
    im = Image.new('RGB', (960, 480), (12, 16, 24))
    im.paste(base, (0, 76))
    dr = ImageDraw.Draw(im)
    f_h = _font(19, bold=True)
    f_b = _font(14)
    sh_mb = float(perf.get('shadow_pool_mb', 0.0) or 0.0)
    sd = int(perf.get('shadow_draws', 0) or 0)
    csm_w = int(perf.get('csm_w', 4096) or 4096)
    csm_cnt = int(perf.get('csm_cascades', 0) or 0)
    dr.rectangle([16, 10, 944, 68], fill=(16, 24, 36), outline=(59, 130, 246), width=2)
    dr.text((28, 16), f'L2  屏幕阴影遮罩 + 阴影深度图池 ({sh_mb:.1f} MB · 最大 {csm_w}² × {max(csm_cnt,1)})', fill=(250, 204, 21), font=f_h)
    dr.text((28, 44), f'Shadow Pass Draws: {sd}   ·   安全策略: 实机禁直拷 D32S8/R16 深度面，只采 ShadowMask 彩色输出', fill=(180, 210, 240), font=f_b)
    return im


def render_pass_budget_card(perf, full_w, full_h):
    """Render T3 Resolution Scaling & Per-Stage Pass Budget card."""
    w, h = 960, 480
    im = Image.new('RGB', (w, h), (11, 16, 24))
    dr = ImageDraw.Draw(im)
    f_h = _font(22, bold=True)
    f_m = _font(15, bold=True)
    f_s = _font(14)

    ow, oh = int(perf.get('out_w', 0) or 0), int(perf.get('out_h', 0) or 0)
    iw, ih = int(perf.get('full_w', 0) or full_w or 0), int(perf.get('full_h', 0) or full_h or 0)
    up = float(perf.get('upscale_pct', round(100.0 * iw / ow, 1) if (ow and iw) else 0.0))
    px_pct = float(perf.get('pixel_ratio_pct', round(100.0 * (iw * ih) / max(ow * oh, 1), 1) if (ow and oh and iw and ih) else 0.0))
    fms = float(perf.get('frame_ms', 0.0) or 0.0)
    fps = float(perf.get('fps', (1000.0 / fms) if fms > 0.01 else 0.0) or 0.0)
    agpu = float(perf.get('addon_gpu_ms', 0.0) or 0.0)

    dr.text((20, 14), 'T3  渲染缩放与分阶段 Pass 预算', fill=(52, 211, 153), font=f_h)
    dr.text((20, 48), f'内部分辨率 {iw}×{ih} → 输出 {ow}×{oh}  (缩放 {up:.1f}% · 像素量 {px_pct:.1f}%)   |   {fms:.1f}ms ({fps:.0f} FPS)   |   Addon GPU: {agpu:.3f}ms',
            fill=(224, 236, 250), font=f_m)
    dr.line([20, 78, w - 20, 78], fill=(42, 62, 86), width=2)

    stages = [
        ('Shadow Pass (阴影深度)', int(perf.get('shadow_draws', 0) or 0), (96, 165, 250)),
        ('PrePass (早期深度)', int(perf.get('prepass_draws', 0) or 0), (56, 189, 248)),
        ('BasePass (7-MRT GBuffer)', int(perf.get('basepass_draws', perf.get('opaque_draws', 0)) or 0), (52, 211, 153)),
        ('Deferred Lighting (光照)', int(perf.get('lighting_draws', 0) or 0), (250, 204, 21)),
        ('Translucency (独立半透明)', int(perf.get('trans_draws', 0) or 0), (249, 115, 22)),
        ('Compute Dispatches (全帧)', int(perf.get('dispatches', 0) or 0), (168, 85, 247)),
    ]
    max_v = max([v for _, v, _ in stages] + [1])
    y = 96
    for label, val, col in stages:
        bw = int((w - 380) * (val / float(max_v)))
        dr.text((20, y), label, fill=(200, 215, 234), font=f_s)
        dr.rectangle([280, y + 2, 280 + max(6, bw), y + 22], fill=col)
        dr.text((292 + max(6, bw), y), f'{val}', fill=(240, 246, 255), font=f_m)
        y += 38

    dr.line([20, 340, w - 20, 340], fill=(42, 62, 86), width=1)
    kpis = [
        f"非DefaultLit模型: {perf.get('non_default_lit_pct', 0):.1f}%",
        f"低粗糙(<0.25): {perf.get('low_rough_pct', 0):.1f}%",
        f"PBR违规: {perf.get('pbr_violation_pct', 0):.1f}%",
        f"SSR覆盖: {perf.get('ssr_cov_pct', 0):.1f}%",
        f"半透明覆盖: {perf.get('trans_cov_pct', 0):.1f}%",
        f"阴影池: {perf.get('shadow_pool_mb', 0):.1f}MB",
    ]
    dr.text((20, 356), '核心渲染/性能健康 KPI：', fill=(251, 191, 36), font=f_m)
    dr.text((20, 386), '   ·   '.join(kpis[:3]), fill=(224, 236, 250), font=f_s)
    dr.text((20, 416), '   ·   '.join(kpis[3:]), fill=(224, 236, 250), font=f_s)
    return im


def render_rt_ledger_ue(perf, full_w, full_h):
    """Render T4 RT & 3D Volume VRAM Ledger card tailored for UE4 Deferred."""
    w, h = 960, 480
    im = Image.new('RGB', (w, h), (11, 16, 24))
    dr = ImageDraw.Draw(im)
    f_h = _font(22, bold=True)
    f_m = _font(15, bold=True)
    f_s = _font(13)

    ow, oh = int(perf.get('out_w', 0) or 0), int(perf.get('out_h', 0) or 0)
    iw, ih = int(perf.get('full_w', 0) or full_w or 0), int(perf.get('full_h', 0) or full_h or 0)
    up = float(perf.get('upscale_pct', round(100.0 * iw / ow, 1) if (ow and iw) else 0.0))
    rt_mb = float(perf.get('rt_vram_mb', 0.0) or 0.0)
    rt_cnt = int(perf.get('rt_count', 0) or 0)
    sh_mb = float(perf.get('shadow_pool_mb', 0.0) or 0.0)
    p3d_mb = float(perf.get('probe_3d_vram_mb', 0.0) or 0.0)
    p3d_cnt = int(perf.get('probe_3d_count', 0) or 0)

    dr.text((20, 14), 'T4  UE4 RT 与 3D 体积显存账本', fill=(52, 211, 153), font=f_h)
    dr.text((20, 48), f'内部 {iw}×{ih} → 输出 {ow}×{oh} ({up:.1f}%)   |   2D RT 总计: {rt_cnt} 张 ({rt_mb:.1f} MB)   |   阴影深度池: {sh_mb:.1f} MB',
            fill=(220, 232, 248), font=f_m)
    dr.text((20, 74), f'3D Volume GI / 体积雾: {p3d_cnt} 张 ({p3d_mb:.1f} MB)   ·   蓝=深度/阴影  青=GBuffer  绿=HDR RT  紫=3D体积',
            fill=(251, 191, 36), font=f_s)
    dr.line([20, 100, w - 20, 100], fill=(42, 62, 86), width=2)

    rts = perf.get('rt_top') or []
    max_mb = max([float(x.get('mb', 1.0)) for x in rts] + [1.0])
    y = 114
    for r in rts[:9]:
        mb = float(r.get('mb', 0.0))
        bw = int((w - 380) * (mb / max_mb))
        is_d = bool(r.get('depth'))
        fmt = int(r.get('fmt', 0) or 0)
        is_gbuf = (not is_d) and (fmt in (23, 24, 27, 28, 29, 87, 90, 91)) and (r.get('w') == iw)
        tag = 'D' if is_d else ('GB' if is_gbuf else 'C')
        lbl = f"{r.get('w',0):4d}x{r.get('h',0):<4d} a{r.get('arr',1)} m{r.get('mips',1)} f{fmt:<2d} [{tag}]"
        dr.text((20, y), lbl, fill=(195, 210, 228), font=f_s)
        col = (96, 165, 250) if is_d else ((34, 211, 238) if is_gbuf else (52, 211, 153))
        dr.rectangle([280, y + 2, 280 + max(4, bw), y + 18], fill=col)
        dr.text((290 + max(4, bw), y), f'{mb:.1f} MB', fill=(235, 242, 250), font=f_s)
        y += 28

    vols = perf.get('vol_3d_top') or []
    if vols:
        y = max(y + 8, 382)
        dr.line([20, y - 4, w - 20, y - 4], fill=(42, 62, 86), width=1)
        summary = '  |  '.join(f"{v.get('w',0)}x{v.get('h',0)}x{v.get('d',1)} ({v.get('mb',0):.1f}MB)" for v in vols[:4])
        dr.text((20, y + 4), f'3D Volume GI / Fog: {summary}', fill=(192, 132, 252), font=f_s)
    elif not rts:
        dr.text((20, 140), '暂无 rt_top 明细（待运行时 perf.json 写入）', fill=(148, 163, 184), font=f_m)
    return im
