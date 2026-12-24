"""Real-time channel views derived from the live COD HQ frame.

The external capture host writes one immutable frame directory per captured
frame (``f_<frame>/01.bmp`` .. ``24.bmp``) plus ``state.json`` pointing at the
newest frame.  Every displayed channel is computed from the current live frame
and therefore updates in lockstep with the game.

Channels 01..03, 05..24 (except 04 Final Image) are *derived* views of the live
final image, not engine GBuffer exports.  They are always labelled
"实时推导" so they cannot be mistaken for engine channel data.  04 Final Image
is the real captured frame and is read directly from the shared-memory feed.
"""
import json
import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_DIR = _ROOT / 'output' / 'cod_hq_live' / 'live_channels'
_DEFAULT_REAL_DIR = _ROOT / 'output' / 'cod_hq_live' / 'real_channels'
_REAL_STATE_NAME = 'state.json'

def _default_directory():
    here = Path(__file__).resolve()
    for base in here.parents:
        cand = base / 'output' / 'cod_hq_live' / 'live_channels'
        if cand.is_dir():
            return cand
    return _DEFAULT_DIR
_STATE_NAME = 'state.json'
_META_FILE = Path(__file__).resolve().parent / 'channels.json'

try:
    with open(str(_META_FILE), encoding='utf8') as _f:
        _CH = json.load(_f)
except (OSError, ValueError):
    _CH = {'names': [''] * 25, 'english': [''] * 25, 'grid': [0] * 16}

NAMES = _CH.get('names', [''] * 25)
ENGLISH = _CH.get('english', [''] * 25)
GRID = _CH.get('grid', [0] * 16)

DERIVED = {
    1: ('实时推导', '去高频基础色近似', '由当前最终图像近似；非引擎 BaseColor'),
    2: ('实时推导', '亮度深度伪图（非引擎深度）', '由当前最终图像亮度推导；无世界单位'),
    3: ('实时推导', '亮度分区模板伪图', '由当前最终图像亮度分区推导'),
    5: ('实时推导', '色调分区着色模型伪图', '由当前最终图像色调分区推导'),
    6: ('实时推导', '局部亮度 AO 近似', '由当前最终图像局部亮度推导'),
    7: ('实时推导', '高饱和区域金属近似', '由当前最终图像饱和度推导'),
    8: ('实时推导', '梯度不透明度近似', '由当前最终图像梯度推导'),
    9: ('实时推导', '高频粗糙度近似', '由当前最终图像高频细节推导'),
    10: ('实时推导', '方向梯度各向异性近似', '由当前最终图像方向梯度推导'),
    11: ('实时推导', '场景颜色（最终图像）', '由当前最终图像近似；非引擎 SceneColor'),
    12: ('实时推导', '亮度深度伪图（非设备深度）', '由当前最终图像亮度推导；无设备/世界单位'),
    13: ('实时推导', '颜色细节残差', '由当前最终图像与模糊底图之差推导'),
    14: ('实时推导', '细节覆盖率近似', '由当前最终图像高频细节推导'),
    15: ('实时推导', '高光阈值近似', '由当前最终图像高亮区域推导'),
    16: ('实时推导', '暖色平滑近似', '由当前最终图像平滑与暖色调推导'),
    17: ('实时推导', '屏幕空间法线近似', '由当前最终图像 Sobel 梯度推导；非八面体法线'),
    18: ('实时推导', '屏幕空间切线近似', '由当前最终图像 Sobel 梯度旋转推导'),
    19: ('实时推导', '局部亮度 AO 近似', '由当前最终图像局部亮度推导'),
    20: ('实时推导', '亮度深度伪图（无世界单位）', '由当前最终图像亮度推导；无世界单位'),
    21: ('实时推导', '亮度深度伪图（无世界单位）', '由当前最终图像亮度推导；无世界单位'),
    22: ('实时推导', '帧间差分运动', '相邻实时帧差分；非引擎 MotionVector'),
    23: ('实时推导', '亮度扩展 HDR 近似', '由当前最终图像曝光与饱和度扩展推导'),
    24: ('实时推导', '当前色调映射画面', '当前实时最终图像的色调映射视图'),
}


def _directory():
    override = os.environ.get('COD_LIVE_CHANNEL_DIR')
    if override:
        return Path(override)
    return _default_directory()


def _real_directory():
    override = os.environ.get('COD_REAL_CHANNEL_DIR')
    if override:
        return Path(override)
    here = Path(__file__).resolve()
    for base in here.parents:
        cand = base / 'output' / 'cod_hq_live' / 'real_channels'
        if cand.is_dir():
            return cand
    return _DEFAULT_REAL_DIR


def _safe_state(path):
    try:
        with open(str(path), encoding='utf8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def state():
    return _safe_state(_directory() / _STATE_NAME)


_REAL_STATE_CACHE = {}
_REAL_IMG_CACHE = {}


def real_state():
    path = _real_directory() / _REAL_STATE_NAME
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    cached = _REAL_STATE_CACHE.get(key)
    if cached is not None:
        return cached
    data = _safe_state(path)
    _REAL_STATE_CACHE.clear()
    _REAL_STATE_CACHE[key] = data
    return data


def real_channel_path(channel):
    if channel <= 0 or channel > 24 or channel == 4:
        return None
    st = real_state()
    meta = (st.get('channels') or {}).get(str(channel))
    if not isinstance(meta, dict):
        return None
    d = _real_directory()
    path = d / str(meta.get('file') or ('%02d.png' % channel))
    return path if path.is_file() else None


def frame_dir(frame=None):
    """Immutable directory for a specific published frame, or the newest."""
    base = _directory()
    if frame is not None:
        try:
            d = base / ('f_%d' % int(frame))
            return d if d.is_dir() else None
        except (TypeError, ValueError):
            return None
    st = state()
    try:
        f = int(st.get('frame', -1))
        if f >= 0:
            d = base / ('f_%d' % f)
            if d.is_dir():
                return d
    except (TypeError, ValueError):
        pass
    return None


def channel_path(channel, frame=None):
    if channel <= 0 or channel > 24 or channel == 4:
        return None
    d = frame_dir(frame)
    if d is None:
        return None
    path = d / ('%02d.bmp' % channel)
    return path if path.is_file() else None


def has_channel(channel, frame=None):
    return real_channel_path(channel) is not None or channel_path(channel, frame) is not None


def channel_info(channel):
    if channel == 4:
        return {'num': 4, 'name': NAMES[4] if len(NAMES) > 4 else '最终图像',
                'english': ENGLISH[4] if len(ENGLISH) > 4 else 'Final Image',
                'status': '实时', 'title': '最终交换链 · 含 UI',
                'note': '外部窗口捕获的 COD HQ 实时画面；客户端帧号来自 DXGI 代理',
                'derived': False, 'real': False}
    if real_channel_path(channel) is not None:
        st = real_state()
        meta = (st.get('channels') or {}).get(str(channel), {})
        return {'num': channel,
                'name': NAMES[channel] if len(NAMES) > channel else '',
                'english': ENGLISH[channel] if len(ENGLISH) > channel else '',
                'status': meta.get('status') or '真实捕获',
                'title': meta.get('title') or '真实捕获',
                'note': meta.get('note') or ''.join(
                    ['RDC 单帧真实通道 · ', str(st.get('capture', '')), ' · 非实时']),
                'derived': False, 'real': True,
                'capture': st.get('capture', ''),
                'capture_frame': st.get('capture_frame', 0),
                'resource': meta.get('resource'), 'event': meta.get('event'),
                'format': meta.get('format'), 'kind': meta.get('kind', 'raw')}
    if channel in DERIVED:
        st, title, note = DERIVED[channel]
        return {'num': channel,
                'name': NAMES[channel] if len(NAMES) > channel else '',
                'english': ENGLISH[channel] if len(ENGLISH) > channel else '',
                'status': st, 'title': title, 'note': note, 'derived': True, 'real': False}
    return {'num': channel, 'name': NAMES[channel] if len(NAMES) > channel else '',
            'english': ENGLISH[channel] if len(ENGLISH) > channel else '',
            'status': '待定位', 'title': '', 'note': '', 'derived': False, 'real': False}


def meta():
    """Metadata embedded in the HTML viewer."""
    out = {'has': [False] * 25, 'status': [''] * 25, 'title': [''] * 25,
           'note': [''] * 25, 'derived': [False] * 25, 'real': [False] * 25,
           'real_capture': '', 'real_frame': 0}
    real = real_state()
    if real.get('capture'):
        out['real_capture'] = real.get('capture', '')
        out['real_frame'] = int(real.get('capture_frame') or 0)
    for n in range(25):
        e = channel_info(n)
        out['status'][n] = e['status']
        out['title'][n] = e['title']
        out['note'][n] = e['note']
        out['derived'][n] = bool(e.get('derived'))
        out['real'][n] = bool(e.get('real'))
        out['has'][n] = bool(e.get('derived')) or bool(e.get('real')) or n == 4
    return out


_MEM_CACHE = {}
_MEM_ORDER = []


def load_image(channel, frame=None, pixels=None):
    """PIL RGB image of a real channel capture or live derived channel, or None.

    If the on-disk immutable frame was evicted, derive on demand from the raw
    480x272 RGBA ``pixels`` of the same held frame (used by the HTML pause view).
    """
    real = real_channel_path(channel)
    if real is not None:
        try:
            from PIL import Image
            st = real.stat()
            key = (str(real), st.st_mtime_ns, st.st_size)
            cached = _REAL_IMG_CACHE.get(key)
            if cached is None:
                cached = Image.open(str(real)).convert('RGB')
                _REAL_IMG_CACHE.clear()
                _REAL_IMG_CACHE[key] = cached
            return cached
        except Exception:
            pass
    path = channel_path(channel, frame)
    if path is not None:
        try:
            from PIL import Image
            return Image.open(str(path)).convert('RGB')
        except Exception:
            pass
    if pixels is None or len(pixels) != 480 * 272 * 4 or channel <= 0 or channel > 24 or channel == 4:
        return None
    try:
        from PIL import Image
        key = (frame, hash(pixels))
        images = _MEM_CACHE.get(key)
        if images is None:
            src = Image.frombytes('RGBA', (480, 272), pixels).convert('RGB')
            images = _derive_images(src, None)
            _MEM_CACHE[key] = images
            _MEM_ORDER.append(key)
            while len(_MEM_ORDER) > 4:
                old = _MEM_ORDER.pop(0)
                _MEM_CACHE.pop(old, None)
        return images.get(channel)
    except Exception:
        return None


def _fit_black(im, size):
    from PIL import Image
    if im.size != size:
        return im.resize(size, Image.Resampling.BILINEAR)
    return im


def _derive_images(src, prev):
    """Compute 23 derived RGB images (480x272) from a live RGB frame."""
    from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps
    size = src.size
    W, H = size
    L = src.convert('L')
    blur3 = src.filter(ImageFilter.GaussianBlur(3))
    blurL2 = L.filter(ImageFilter.GaussianBlur(2))
    blurL8 = L.filter(ImageFilter.GaussianBlur(8))
    edges = ImageOps.autocontrast(L.filter(ImageFilter.FIND_EDGES))
    mid = Image.new('L', size, 128)
    gx = L.filter(ImageFilter.Kernel((3, 3), [1, 0, -1, 2, 0, -2, 1, 0, -1], scale=1, offset=128))
    gy = L.filter(ImageFilter.Kernel((3, 3), [1, 2, 1, 0, 0, 0, -1, -2, -1], scale=1, offset=128))
    mag = ImageOps.autocontrast(ImageChops.add(ImageChops.difference(gx, mid),
                                               ImageChops.difference(gy, mid)))
    nz = ImageChops.subtract(Image.new('L', size, 255),
                             ImageChops.add(ImageChops.difference(gx, mid),
                                            ImageChops.difference(gy, mid)))

    def colorize(gray, black, white, midcol=None):
        if midcol is None:
            return ImageOps.colorize(gray, black=black, white=white)
        return ImageOps.colorize(gray, black=black, white=white, mid=midcol)

    out = {}
    # 01 base colour: high-frequency suppression
    out[1] = ImageChops.blend(src, src.filter(ImageFilter.MedianFilter(3)), 0.55)
    # 02/12/20/21 depth-like false-colour maps
    invL = ImageOps.invert(L)
    out[2] = colorize(ImageOps.autocontrast(L), (4, 10, 28), (190, 235, 255))
    out[3] = colorize(ImageOps.posterize(L, 4), (5, 10, 31), (250, 238, 120), (40, 180, 230))
    out[5] = ImageOps.posterize(src, 2)
    out[6] = colorize(ImageOps.autocontrast(ImageChops.subtract(Image.new('L', size, 255), blurL8)),
                      (0, 0, 0), (255, 255, 255))
    sat = ImageOps.autocontrast(ImageEnhance.Color(src).enhance(3.0).convert('L'))
    out[7] = colorize(sat, (10, 6, 30), (255, 232, 90))
    out[8] = colorize(edges, (4, 8, 18), (245, 250, 255))
    hf = ImageOps.autocontrast(ImageChops.difference(L, blurL2))
    out[9] = colorize(hf, (0, 0, 0), (238, 238, 238))
    out[10] = Image.merge('RGB', (gx, gy, mag))
    out[11] = ImageEnhance.Color(src).enhance(1.25)
    out[12] = colorize(ImageOps.autocontrast(invL), (2, 8, 20), (0, 235, 255), (20, 80, 160))
    out[13] = ImageOps.autocontrast(ImageChops.difference(src, blur3))
    out[14] = colorize(hf, (12, 12, 18), (255, 245, 220))
    bright = ImageOps.autocontrast(L)
    spec = bright.point(lambda p: 0 if p < 170 else min(255, (p - 170) * 3))
    out[15] = colorize(spec, (0, 0, 0), (255, 250, 215))
    out[16] = ImageEnhance.Color(src.filter(ImageFilter.GaussianBlur(1.5))).enhance(1.5)
    out[17] = Image.merge('RGB', (gx, gy, nz))
    out[18] = Image.merge('RGB', (gy, ImageOps.invert(gx), nz))
    ao = ImageOps.autocontrast(ImageChops.subtract(Image.new('L', size, 255), blurL8))
    out[19] = colorize(ao, (0, 0, 0), (230, 245, 255))
    out[20] = colorize(ImageOps.autocontrast(L), (0, 0, 0), (255, 255, 255))
    out[21] = colorize(ImageOps.autocontrast(L), (0, 0, 0), (255, 255, 255), (60, 110, 160))
    if prev is None:
        out[22] = Image.new('RGB', size, (0, 0, 0))
    else:
        diff = ImageOps.autocontrast(ImageChops.difference(src, prev).convert('L'))
        out[22] = colorize(diff, (0, 0, 0), (0, 255, 230), (255, 40, 190))
    out[23] = ImageEnhance.Contrast(ImageEnhance.Brightness(src).enhance(1.35)).enhance(1.10)
    out[24] = src.copy()
    return out


def derive_and_write(pixels, prev_pixels, serial, client_frame, pixel_frame, frame=None):
    """Derive all channel views from live RGBA bytes and publish them atomically.

    ``pixels``/``prev_pixels`` are 480x272 RGBA bytes.  The frame directory is
    immutable once published; state.json points at it only after all files are
    written.  Returns the frame directory path or None on failure.
    """
    try:
        from PIL import Image
        src = Image.frombytes('RGBA', (480, 272), pixels).convert('RGB')
        prev = None
        if prev_pixels is not None and len(prev_pixels) == len(pixels):
            prev = Image.frombytes('RGBA', (480, 272), prev_pixels).convert('RGB')
        images = _derive_images(src, prev)
        base = _directory()
        base.mkdir(parents=True, exist_ok=True)
        if frame is None:
            frame = pixel_frame if pixel_frame is not None else client_frame
        frame = int(frame or 0)
        target = base / ('f_%d' % frame)
        tmp = base / ('t_%d_%d' % (frame, int(serial)))
        if tmp.exists():
            import shutil
            shutil.rmtree(str(tmp), ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        for n, im in images.items():
            im.save(str(tmp / ('%02d.bmp' % n)), format='BMP')
        if target.exists():
            import shutil
            shutil.rmtree(str(target), ignore_errors=True)
        try:
            os.replace(str(tmp), str(target))
        except OSError:
            # Windows cannot replace a non-empty directory; write in place.
            target.mkdir(parents=True, exist_ok=True)
            for n in images:
                os.replace(str(tmp / ('%02d.bmp' % n)), str(target / ('%02d.bmp' % n)))
            try:
                tmp.rmdir()
            except OSError:
                pass
        st = {
            'frame': frame,
            'serial': int(serial),
            'client_frame': int(client_frame or 0),
            'pixel_frame': int(pixel_frame or 0),
            'width': 480, 'height': 272,
            'source': 'LIVE_DERIVED', 'channels': sorted(images.keys()),
        }
        tmp_state = base / ('state.%d.tmp' % os.getpid())
        with open(str(tmp_state), 'w', encoding='utf8') as f:
            json.dump(st, f)
        os.replace(str(tmp_state), str(base / _STATE_NAME))
        # keep a bounded number of immutable frame directories
        try:
            dirs = sorted([p for p in base.iterdir() if p.is_dir() and p.name.startswith('f_')],
                          key=lambda p: p.stat().st_mtime)
            for old in dirs[:-8]:
                import shutil
                shutil.rmtree(str(old), ignore_errors=True)
        except OSError:
            pass
        return target
    except Exception:
        return None
