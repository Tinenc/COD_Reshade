"""F8 TA / Engine performance diagnostic channel catalog (4 groups x 4 = 16 views).

Redesigned from the UE-style G-buffer checklist to answer real performance
questions directly from runtime IW9 captures verified via Bread AI on
COD_RDC_cod_frame5081.rdc (see docs/f8/COD_Perf_Buffer_Spec.md).
"""
import json
import os
import time
from pathlib import Path

from . import live_channels

_ROOT = Path(__file__).resolve().parents[1]
_REAL_STATE = _ROOT / 'output' / 'cod_hq_live' / 'live_buffers' / 'state.json'
_REAL_DIR = _REAL_STATE.parent
_STATE_MAX_AGE = 12.0
_STATE_CACHE = {'mtime_ns': -1, 'data': None}
_IMG_CACHE = {}


def _read_state():
    if os.environ.get('COD_REAL_CHANNEL_DIR'):
        return None
    try:
        st_mtime = _REAL_STATE.stat().st_mtime_ns
    except OSError:
        return None
    if _STATE_CACHE['mtime_ns'] != st_mtime or _STATE_CACHE['data'] is None:
        try:
            data = json.loads(_REAL_STATE.read_text(encoding='utf8'))
        except Exception:
            return None
        _STATE_CACHE['mtime_ns'] = st_mtime
        _STATE_CACHE['data'] = data
    st = _STATE_CACHE['data']
    if not st or st.get('source') != 'RESHADE_LIVE_V4_PERF':
        return None
    if time.time() - float(st.get('updated', 0)) > _STATE_MAX_AGE:
        return None
    return st


def real_session_info():
    """Return (is_fresh, addon_present) for the live ReShade buffer stream."""
    st = _read_state()
    if not st:
        return False, 0
    return True, int(st.get('addon_present', 0) or 0)


def _load_real(item_id):
    st = _read_state()
    if not st:
        return None
    ent = (st.get('items') or {}).get(str(item_id))
    if not ent:
        return None
    fn = ent['file']
    img_path = _REAL_DIR / fn
    try:
        f_mtime = img_path.stat().st_mtime_ns
    except OSError:
        return None
    ck = (fn, f_mtime)
    img = _IMG_CACHE.get(ck)
    if img is None:
        try:
            from PIL import Image
            img = Image.open(str(img_path)).convert('RGB')
        except Exception:
            return None
        if len(_IMG_CACHE) > 24:
            _IMG_CACHE.clear()
        _IMG_CACHE[ck] = img
    status = ent.get('status') or '真实捕获'
    note = ent.get('note', '')
    slot = int(ent.get('slot', -1))
    if slot >= 0:
        note = '%s (s%02d fmt%s)' % (note, slot, ent.get('format', '?'))
    return img, status, note


def load_perf():
    """Return latest merged perf dict from live_buffers/state.json, or {}."""
    st = _read_state()
    return (st.get('perf') or {}) if st else {}


def real_state_stamp():
    if os.environ.get('COD_REAL_CHANNEL_DIR'):
        return 0
    try:
        return _REAL_STATE.stat().st_mtime_ns
    except OSError:
        return 0


# 4 groups x 4 items = 16 TA/Engine performance diagnostic views
GROUPS = (
    (1, 2, 3, 4),      # G: Geometry & LOD
    (5, 6, 7, 8),      # B: Shading Cost
    (9, 10, 11, 12),   # L: Lighting, Shadows & Probes
    (13, 14, 15, 16),  # 4: Temporal, Upscaling & Bandwidth
)
ORDER = tuple(item for group in GROUPS for item in group)
GROUP_NAMES = ('几何与LOD', '着色负载', '光照与Probe', '时序与带宽')
GROUP_KEYS = ('G', 'B', 'L', '4')

ITEMS = {
    # --- Group G: Geometry & LOD ---
    1: dict(num='G1', name='Mesh Cluster LOD', english='Cluster LOD & Dist', units='LOD/m',
            title='Cluster LOD',
            question='当前物体处于哪一级 Cluster LOD / 距离带？切换距离合不合理？',
            legend='蓝<8m(LOD0) · 绿8-20m · 黄20-45m · 橙45-90m · 红>90m',
            note='等待 VIS_ID_X4 + FloatZ 捕获'),
    2: dict(num='G2', name='远景代理 / 管线池', english='Far Proxy / Pool', units='Pool/m',
            title='远景代理/池',
            question='远景静态代理 / 管线池从多远接管？是否存在过早/过晚切换？',
            legend='蓝=池0(默认/动态) · 青=池1(静态/备池) · 金=远景>=35m',
            note='等待 VIS_ID_X4 bit4 捕获'),
    3: dict(num='G3', name='三角形密度', english='Triangle Density', units='px/tri',
            title='三角形密度',
            question='是否有 <1px 微三角形浪费 2x2 quad？客观校验 LOD 距离',
            legend='红<1px/tri · 橙1-4 · 黄4-16 · 绿16-64 · 蓝>64',
            note='等待 VIS_ID_X4 (8x8 tile)'),
    4: dict(num='G4', name='线性深度', english='Linear Depth', units='m',
            title='线性深度',
            question='纵深分布与近远平面精度利用是否合理？',
            legend='对数灰度（近亮远暗） · 单位: 米',
            note='等待引擎原生 FloatZ 米制深度'),

    # --- Group B: Shading Cost ---
    5: dict(num='B1', name='VBR 着色队列', english='VBR Shader Queue', units='Slice',
            title='VBR 队列',
            question='IW9 如何按 VBR 分箱替代传统 Shader LOD？队列活跃度如何？',
            legend='热力图：蓝(低活跃) → 绿 → 黄 → 红(高密度)',
            note='等待 VBR_QUEUE_ARR3 (arr=3)'),
    6: dict(num='B2', name='VRS 着色率', english='Software VRS Rate', units='Samples',
            title='VRS 着色率',
            question='软件 VRS 在哪些区域降率？降率占比是否合理？',
            legend='蓝=1x(省75%) · 绿=2x(省50%) · 黄=3x · 红=4x全率',
            note='等待 VRS_RATE (cs_vrs)'),
    7: dict(num='B3', name='MSAA 边缘', english='MSAA Edge Mask', units='1-4',
            title='MSAA 边缘',
            question='4x MSAA 哪些像素（植被/栅栏）触发多样本着色？',
            legend='深灰=1 · 青=2 · 琥珀=3 · 紫红=4 个不同样本',
            note='等待 VIS_ID_X4 4样本解包'),
    8: dict(num='B4', name='前向 / 半透明', english='Forward Coverage', units='Cov%',
            title='前向半透明',
            question='前向半透明 Pass 覆盖多大屏幕？Draw 次数是否过高？',
            legend='深底=0 · 蓝→绿→黄→红=半透明亮度热力',
            note='等待 FORWARD_X4 (MRT2)'),

    # --- Group L: Lighting, Shadows & Probes ---
    9: dict(num='L1', name='Probe 与辐照度', english='Lightgrid & Irradiance', units='3D/MB',
            title='Probe/辐照度',
            question='漫射照度过渡与 3D Lightgrid Probe 体积预算是否合理？',
            legend='MAT_RT1 低通包络 + 青绿等照度带 + 3D 体积规格',
            note='等待 MAT_RT1 + perf.json 3D 统计'),
    10: dict(num='L2', name='CSM 阴影预算', english='CSM Shadow Atlas', units='D16/MB',
             title='CSM 阴影',
             question='级联阴影分辨率/数量与 Draw 预算是否合理？',
             legend='离线3级并排；实机叠加 SunVis 半影导数与规格',
             note='等待 SHADOW_CSM / SunVis+perf'),
    11: dict(num='L3', name='太阳阴影可见度', english='Sun Visibility', units='0-1',
             title='太阳阴影',
             question='屏幕空间太阳阴影覆盖与接触阴影质量如何？',
             legend='线性灰度：白=受光 · 黑=遮蔽（2x2 全分辨率）',
             note='等待 cs_sunvis (arr=4)'),
    12: dict(num='L4', name='GTAO 遮蔽', english='GTAO Occlusion', units='0-1',
             title='GTAO',
             question='环境光遮蔽的半分辨率 2x2 交错策略与强度如何？',
             legend='线性灰度：白=无遮蔽 · 黑=强遮蔽',
             note='等待 cs_gtao 低 8 位 (arr=4)'),

    # --- Group 4: Temporal, Upscaling & Bandwidth ---
    13: dict(num='T1', name='运动矢量', english='Motion Vectors', units='px',
             title='运动矢量',
             question='哪些动态物体漏写运动矢量（导致 DLSS 鬼影）？',
             legend='色相=方向 · 亮度=速度(px/8) · 暗蓝=<0.05px',
             note='等待 VELOCITY_1920 (R16G16F)'),
    14: dict(num='T2', name='体积雾 1/4 分辨率', english='Quarter-Res Fog', units='1/4 res',
             title='体积雾1/4',
             question='体积雾降分辨率策略（6.25%像素量）边界质量如何？',
             legend='NEAREST 最近邻放大，故意暴露 4x4 块状像素',
             note='等待 FOG_QUARTER (572x240)'),
    15: dict(num='T3', name='Cluster 合批粒度', english='Cluster Batching', units='ID/px',
             title='Cluster 粒度',
             question='屏幕上可见 Cluster 是否过碎？平均覆盖多少像素？',
             legend='黄金角哈希着色 cluster_id（越碎颜色越密）',
             note='等待 VIS_ID_X4 cluster_id'),
    16: dict(num='T4', name='RT 显存账本', english='RT VRAM Ledger', units='MB/%',
             title='RT 显存账本',
             question='内部分辨率缩放、RT 格式/MSAA 与显存占用是否合理？',
             legend='橙条=MSAA · 蓝条=Depth · 绿条=Color RT',
             note='等待 perf.json 显存汇总'),
}

# Derived fallback disabled by default for strict honesty.
LIVE_MAP = {i: None for i in range(1, 17)}

RAIL_ROWS = (
    ((1,), (2,), (3,), (4,)),
    ((5,), (6,), (7,), (8,)),
    ((9,), (10,), (11,), (12,)),
    ((13,), (14,), (15,), (16,)),
)

SINGLE_ORDER = ORDER


def item(item_id):
    return ITEMS[int(item_id)]


def load(item_id, frame=None, pixels=None, fresh=True):
    """Return (RGB image or None, status, note, mapped_channel)."""
    item_id = int(item_id)
    info = ITEMS[item_id]
    if not fresh:
        return None, '已断开', '等待当前会话的新帧', None
    real = _load_real(item_id)
    if real is not None:
        img, status, note = real
        return img, status, note, None
    return None, '未输出', info['note'], None
