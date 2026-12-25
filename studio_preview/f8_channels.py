"""F8 diagnostic channel catalog and live source mapping.

The F8 panel uses the diagnostic list from docs/f8/README.md.  COD's current
runtime feed is the live final image plus its derived channel views; the panel
always labels those as 实时推导.  The four engine buffers that have no live
source (notably 04 linear depth) are shown as 未输出 instead of being filled
with guessed data.
"""
import json
import os
import time
from pathlib import Path

from . import live_channels

_ROOT = Path(__file__).resolve().parents[1]
_REAL_STATE = _ROOT / 'output' / 'cod_hq_live' / 'live_buffers' / 'state.json'
_REAL_DIR = _REAL_STATE.parent


def _load_real(item_id):
    """Return a fresh real runtime buffer for an F8 item, if captured."""
    if os.environ.get('COD_REAL_CHANNEL_DIR'):
        return None
    try:
        st = json.loads(_REAL_STATE.read_text(encoding='utf8'))
    except Exception:
        return None
    if time.time() - float(st.get('updated', 0)) > 3.0:
        return None
    ent = (st.get('items') or {}).get(str(item_id))
    if not ent:
        return None
    try:
        from PIL import Image
        img = Image.open(str(_REAL_DIR / ent['file'])).convert('RGB')
    except Exception:
        return None
    status = ent.get('status') or '真实捕获'
    role = ent.get('role') or ''
    note = '%s · %s (s%02d fmt%s)' % (
        ent.get('note', ''), role, int(ent.get('slot', -1)), ent.get('format', '?'))
    return img, status, note


def real_state_stamp():
    """Return mtime_ns of live_buffers/state.json for cache invalidation."""
    try:
        return _REAL_STATE.stat().st_mtime_ns
    except OSError:
        return 0

# Groups follow the F8 prototype (geometry / materials / lighting).
GROUPS = (
    (1, 2, 3, 4),
    (5, 6, 13, 7, 8),
    (9, 10, 11, 12),
)
ORDER = tuple(item for group in GROUPS for item in group)
GROUP_NAMES = ('几何', '材质', '光照')

ITEMS = {
    1: dict(num='01', name='Mesh LOD', english='Mesh LOD', units='LOD',
            title='Mesh LOD', note='IW9 运行时无独立 Mesh LOD 缓冲'),
    2: dict(num='02', name='HLOD 代理', english='HLOD Proxy', units='Proxy',
            title='HLOD 代理', note='IW9 运行时无独立 HLOD 缓冲'),
    3: dict(num='03', name='植被 LOD', english='Vegetation LOD', units='LOD',
            title='植被 LOD', note='IW9 运行时无独立植被 LOD 缓冲'),
    4: dict(num='04', name='线性深度', english='Linear Depth', units='m',
            title='线性深度', note='等待引擎原生 FloatZ 米制深度输入'),
    5: dict(num='05', name='基础色', english='Base Color', units='RGB',
            title='基础色', note='等待 IW9 Forward+ RT1 漫射基底输入'),
    6: dict(num='06A', name='几何法线', english='Geometry Normal', units='XYZ',
            title='几何法线', note='等待 Visibility PrePass RT1 几何法线输入'),
    7: dict(num='07', name='粗糙度', english='Roughness', units='0–1',
            title='粗糙度', note='IW9 Forward+ 管线无独立粗糙度 G-Buffer'),
    8: dict(num='08', name='着色模型', english='Shading Model', units='ID',
            title='着色模型', note='IW9 运行时无独立全屏 ShadingModel ID 缓冲'),
    9: dict(num='09', name='间接漫反射', english='Indirect Diffuse', units='AO/GI',
            title='间接漫反射', note='等待 cs_gtao 真实环境光遮蔽代理输入'),
    10: dict(num='10', name='反射贡献', english='Reflection', units='RGB',
             title='反射贡献', note='等待 IW9 Forward+ RT0 高光/主光分离输入'),
    11: dict(num='11', name='GI 探针', english='GI Probe', units='Probe',
             title='GI 探针', note='IW9 运行时无独立全屏 GI 探针缓冲'),
    12: dict(num='12', name='阴影', english='Shadow', units='Vis',
             title='阴影', note='等待 cs_sunvis 2x2 全分辨率太阳阴影输入'),
    13: dict(num='06B', name='着色法线', english='Shading Normal', units='XYZ',
             title='着色法线', note='等待 cs_gtao 2x2 弯曲法线输入'),
}

# F8 item -> current 24-channel live derived view.
LIVE_MAP = {
    1: 3,
    2: 2,
    3: 5,
    4: None,
    5: 1,
    6: 17,
    7: 9,
    8: 5,
    9: 19,
    10: 15,
    11: 23,
    12: 8,
    13: 18,
}

# Four rows in the right rail.  The material row tuples split one row into
# the two independent normal sub-checks (06A / 06B).
RAIL_ROWS = (
    ((1,), (2,), (3,), (4,)),
    ((5,), (6, 13), (7,), (8,)),
    ((9,), (10,), (11,), (12,)),
)

SINGLE_ORDER = ORDER


def item(item_id):
    return ITEMS[int(item_id)]


def _derive_from_pixels(channel, pixels):
    if pixels is None or len(pixels) != 480 * 272 * 4:
        return None
    from PIL import Image
    src = Image.frombytes('RGBA', (480, 272), pixels).convert('RGB')
    return live_channels._derive_images(src, None).get(channel)


def load(item_id, frame=None, pixels=None, fresh=True):
    """Return (RGB image or None, status, note, mapped_channel).

    Never reads the historical RDC directory.  Only current live frames are
    accepted, so a static capture can not masquerade as the running game.
    """
    item_id = int(item_id)
    info = ITEMS[item_id]
    if not fresh:
        return None, '已断开', '等待当前会话的新帧', LIVE_MAP.get(item_id)
    real = _load_real(item_id)
    if real is not None:
        img, status, note = real
        return img, status, note, None
    # Strict honesty (Bread AI verified on COD_RDC_cod_frame5081.rdc):
    # Channels with no standalone IW9 runtime buffer (1,2,3,7,8,11) and engine-only
    # depth/shadow (4,12) never fabricate fake derived approximations unless explicitly opted in.
    if item_id in (1, 2, 3, 4, 7, 8, 11, 12) and not os.environ.get('COD_F8_ALLOW_DERIVED'):
        return None, '未输出', info['note'], None
    ch = LIVE_MAP.get(item_id)
    if ch is None:
        return None, '未输出', info['note'], None
    path = live_channels.channel_path(ch, frame)
    img = None
    if path is not None:
        try:
            from PIL import Image
            img = Image.open(str(path)).convert('RGB')
        except Exception:
            img = None
    if img is None and pixels is not None:
        img = _derive_from_pixels(ch, pixels)
    if img is None:
        return None, '未输出', '等待实时推导帧', ch
    return img, '实时推导', '实时推导（ch%02d）· %s' % (ch, info['note']), ch
