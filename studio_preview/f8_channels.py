"""F8 TA / Engine performance & UE4 GBuffer diagnostic channel catalog (4x4 = 16 views).

Profile-aware: defaults to 'df_ue4' (Delta Force UE4 Deferred GBuffer & Perf,
verified via Bread AI + DXIL on wegame_2026.12.23_20.31.44_frame27288.rdc & DF-Wen4.rdc),
while preserving 'cod_iw9' for cross-engine use and full backward compatibility.
"""
import json
import os
import time
from pathlib import Path

import profiles
from . import live_channels

_ROOT = Path(__file__).resolve().parents[1]
_REAL_STATE = _ROOT / 'output' / 'cod_hq_live' / 'live_buffers' / 'state.json'
_REAL_DIR = _REAL_STATE.parent
_STATE_MAX_AGE = 12.0
_STATE_CACHE = {'mtime_ns': -1, 'data': None}
_IMG_CACHE = {}
_VALID_SOURCES = ('RESHADE_LIVE_DF_UE4_GBUFFER', 'RESHADE_LIVE_V4_PERF')

PROFILE_NAME = profiles.active_profile_name()
_PROF = profiles.get_profile(PROFILE_NAME)

GROUPS = _PROF.GROUPS
ORDER = _PROF.ORDER
GROUP_NAMES = _PROF.GROUP_NAMES
GROUP_KEYS = _PROF.GROUP_KEYS
ITEMS = dict(_PROF.ITEMS)


def set_profile(name):
    """Switch active channel metadata catalog ('df_ue4' or 'cod_iw9')."""
    global PROFILE_NAME, _PROF, GROUPS, ORDER, GROUP_NAMES, GROUP_KEYS, ITEMS
    canon = profiles.active_profile_name(name)
    if canon == PROFILE_NAME and ITEMS:
        return PROFILE_NAME
    PROFILE_NAME = canon
    _PROF = profiles.get_profile(canon)
    GROUPS = _PROF.GROUPS
    ORDER = _PROF.ORDER
    GROUP_NAMES = _PROF.GROUP_NAMES
    GROUP_KEYS = _PROF.GROUP_KEYS
    ITEMS.clear()
    ITEMS.update(_PROF.ITEMS)
    return PROFILE_NAME


def active_profile():
    return _PROF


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
    if not st or st.get('source') not in _VALID_SOURCES:
        return None
    if time.time() - float(st.get('updated', 0)) > _STATE_MAX_AGE:
        return None
    st_prof = st.get('profile')
    if not st_prof:
        st_prof = 'df_ue4' if st.get('source') == 'RESHADE_LIVE_DF_UE4_GBUFFER' else 'cod_iw9'
    if st_prof != PROFILE_NAME:
        set_profile(st_prof)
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
