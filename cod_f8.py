"""F8 render-buffer panel for COD HQ.

Interaction follows docs/f8/README.md and F8-Three-Modes.html:
  * F8 toggles the panel; 1 / 2 / 3 switch 4x4 overview / right rail / single.
  * G / B / L switch rail groups; arrows cycle; M folds the single menu;
    Esc returns from single or closes the panel.
  * Alt + click checks a tile/button; otherwise the overlay is click-through.
  * The centre of the overview and the area behind the rail stay transparent
    so the running game stays visible at its original size and position.

Only live session data is rendered.  Channels without a live source stay
labelled as 未输出; historical RDC exports are not read here.
"""
import ctypes
import time
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

import cod_live_host
from studio_preview import f8_channels

ROOT = Path(__file__).resolve().parent
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
HWND_TOPMOST = ctypes.c_void_p(-1 & ((1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1))

WS_POPUP = 0x80000000
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
HTTRANSPARENT = -1
HTCLIENT = 1
MA_NOACTIVATE = 3
VK_F8 = 0x77
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 1
ULW_ALPHA = 2
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
CLASS_NAME = 'CodF8Panel'
WINDOW_TITLE = 'COD HQ 渲染缓冲'

# F8 palette (straight from the prototype).
INK = (237, 245, 250, 255)
DIM = (169, 189, 203, 255)
SIGNAL = (140, 241, 209, 255)
GOLD = (255, 223, 142, 255)
LINE = (53, 74, 91, 255)
BAR = (11, 21, 31, 255)
TILE = (9, 19, 29, 255)
MISSING = (14, 27, 39, 255)
DARK = (5, 14, 22, 255)

HEADER_BASE = 54
FOOTER_BASE = 38
GAP_BASE = 6


@dataclass
class Hit:
    kind: str
    rect: tuple
    value: object = None


@dataclass
class F8State:
    visible: bool = True
    mode: str = 'grid'
    origin: str = 'grid'
    channel: int = 4
    group: int = 0
    expanded: bool = True
    paused: bool = False
    toast_text: str = ''
    toast_until: float = 0.0


# ---------------------------------------------------------------------------
# Fonts / drawing helpers
# ---------------------------------------------------------------------------
_FONTS = {}


def _font(size, bold=False):
    size = max(8, int(round(size)))
    key = (size, bold)
    if key not in _FONTS:
        path = r'C:\Windows\Fonts\msyhbd.ttc' if bold else r'C:\Windows\Fonts\msyh.ttc'
        try:
            _FONTS[key] = ImageFont.truetype(path, size)
        except OSError:
            try:
                _FONTS[key] = ImageFont.truetype(r'C:\Windows\Fonts\simhei.ttf', size)
            except OSError:
                _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def _tbox(draw, text, font):
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    return l, t, r - l, b - t


def _text(draw, x, y, text, font, fill, anchor='la'):
    """Anchor: l/m/r for horizontal and a/m for vertical."""
    l, t, w, h = _tbox(draw, text, font)
    if anchor[0] == 'm':
        x -= w // 2
    elif anchor[0] == 'r':
        x -= w
    if anchor[1] == 'm':
        y -= h // 2
    elif anchor[1] == 'b':
        y -= h
    draw.text((int(x) - l, int(y) - t), text, font=font, fill=fill)
    return w, h


def _rect(draw, rect, fill=None, outline=None, width=1):
    x0, y0, x1, y1 = [int(v) for v in rect]
    draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=fill, outline=outline, width=width)


def _button_rect(draw, x, y, label, font, active=False, pad_x=14, pad_y=8):
    _, _, w, h = _tbox(draw, label, font)
    bw, bh = w + 2 * pad_x, h + 2 * pad_y
    rect = (int(x), int(y), int(x + bw), int(y + bh))
    _rect(draw, rect, fill=(19, 54, 50, 255) if active else (22, 37, 50, 255),
          outline=(68, 141, 128, 255) if active else LINE, width=2 if active else 1)
    _text(draw, rect[0] + pad_x, (rect[1] + rect[3]) // 2, label, font,
          SIGNAL if active else INK, anchor='lm')
    return rect


def _scale(cw, ch):
    s = max(0.65, min(2.2, min(cw / 1920.0, ch / 1080.0)))
    header = int(max(32, min(ch * 0.09, HEADER_BASE * s)))
    footer = int(max(24, min(ch * 0.06, FOOTER_BASE * s)))
    gap = int(max(3, min(18, GAP_BASE * s)))
    return s, header, footer, gap


def status_text(status, number):
    real_ok, real_present = f8_channels.real_session_info()
    label = f8_channels.active_profile().DISPLAY_NAME
    if real_ok:
        return '%s / ReShade 实时诊断 · 帧 #%d' % (label, real_present or number), 'live'
    if status.get('frozen'):
        return '%s / 画面冻结 · 最后帧 #%d' % (label, number), 'frozen'
    fresh = bool(status.get('pixel_fresh'))
    age = status.get('age_ms')
    if fresh and age is not None and age > 750:
        fresh = False
    if fresh:
        return '%s / 实时 · 客户端帧号 #%d' % (label, number), 'live'
    if status.get('client_fresh') and not status.get('ever_pixel'):
        return '%s / 已连接，等待画面' % label, 'waiting'
    if status.get('ever_pixel'):
        return '%s / 数据源已断开 · 最后帧 #%d' % (label, number), 'offline'
    return '等待 %s 数据源' % label, 'idle'


def _fresh(status):
    real_ok, _ = f8_channels.real_session_info()
    if real_ok:
        return True
    if status.get('frozen'):
        return False
    if not status.get('pixel_fresh'):
        return False
    age = status.get('age_ms')
    if age is not None and age > 750:
        return False
    return True


# ---------------------------------------------------------------------------
# Tiles
# ---------------------------------------------------------------------------

def _fit(img, w, h):
    if img is None or w <= 0 or h <= 0:
        return None
    return ImageOps.contain(img.convert('RGB'), (int(w), int(h)), Image.Resampling.BILINEAR)


def _draw_tile(canvas, draw, rect, item_id, image, status, note, s, *, split=False, compact=False):
    x0, y0, x1, y1 = [int(v) for v in rect]
    w, h = x1 - x0, y1 - y0
    if w < 8 or h < 8:
        return
    info = f8_channels.item(item_id)
    _rect(draw, rect, fill=TILE, outline=(75, 102, 116, 255), width=max(1, int(round(1.5 * s))))
    label_h = max(20, int(round((22 if not split else 18) * s)))
    if image is not None:
        thumb = _fit(image, w - 2, h - label_h - 2)
        if thumb is not None:
            canvas.paste(thumb, (x0 + (w - thumb.width) // 2, y0 + (h - label_h - thumb.height) // 2))
    else:
        cx, cy = x0 + w // 2, y0 + max(12, (h - label_h) // 2 - int(8 * s))
        f1 = _font(max(10, (14 if not split else 10) * s), bold=True)
        f2 = _font(max(8, (10 if not split else 8) * s))
        _text(draw, cx, cy - int(10 * s), '%s  %s' % (info['num'], info['name']), f1, INK if compact else GOLD, 'mm')
        _text(draw, cx, cy + int(11 * s), status, f2, DIM, 'mm')
    # top-right status chip
    chip_font = _font(max(8, (9 if not split else 8) * s), bold=True)
    cw_, ch_ = _tbox(draw, status, chip_font)[2:]
    bw, bh = cw_ + int(10 * s), max(16, int(round(20 * s)))
    bx, by = x1 - bw - max(3, int(3 * s)), y0 + max(3, int(3 * s))
    if bx > x0 + 12:
        _rect(draw, (bx, by, bx + bw, by + bh), fill=BAR, outline=None)
        _text(draw, bx + bw // 2, by + bh // 2, status, chip_font,
              (120, 255, 170, 255) if status == '真实捕获' else (
                  (255, 210, 110, 255) if status.startswith('真实捕获') else (
                      SIGNAL if status == '实时推导' else (GOLD if status == '未输出' else DIM))), 'mm')
    # bottom label strip
    _rect(draw, (x0, y1 - label_h, x1, y1), fill=BAR)
    lf = _font(max(9, (13 if not split else 11) * s), bold=True)
    nf = _font(max(8, (11 if not split else 9) * s), bold=True)
    _text(draw, x0 + int(8 * s), y1 - label_h // 2, info['name'], lf, INK, 'lm')
    _text(draw, x1 - int(8 * s), y1 - label_h // 2, info['num'], nf, GOLD, 'rm')


def _load_item(item_id, frame, pixels, fresh, cache, paused=False):
    if paused and '_stamp' in cache:
        stamp = cache['_stamp']
    else:
        stamp = f8_channels.real_state_stamp()
        if cache.get('_stamp') != stamp or len(cache) > 40:
            cache.clear()
            cache['_stamp'] = stamp
    if stamp != 0:
        key = (int(item_id), bool(fresh), stamp)
    else:
        key = (int(item_id), int(frame) if frame is not None else None, bool(fresh), stamp)
    if key in cache:
        return cache[key]
    res = f8_channels.load(item_id, frame=frame, pixels=pixels, fresh=fresh)
    cache[key] = res
    return res


# ---------------------------------------------------------------------------
# Compose
# ---------------------------------------------------------------------------

def compose(state, cw, ch, pixels, status, number, cache=None):
    """Return (RGBA PIL image, [Hit]).  Alpha 0 areas leave the game visible."""
    cw, ch = int(cw), int(ch)
    s, header, footer, gap = _scale(cw, ch)
    canvas = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    hits = []
    if cache is None:
        cache = {}
    fresh = _fresh(status)
    src_txt, src_state = status_text(status, number)
    src_col = {'live': SIGNAL, 'frozen': (255, 150, 150, 255), 'offline': (255, 162, 118, 255),
               'waiting': (255, 226, 132, 255), 'idle': DIM}[src_state]

    # Single mode covers the game; overview and rail leave the scene visible.
    if state.mode == 'single':
        canvas.paste(DARK, (0, 0, cw, ch))
        draw = ImageDraw.Draw(canvas)

    content_top = header
    content_bottom = ch - footer

    # ---------------------------------------------------------------- header
    _rect(draw, (0, 0, cw, header), fill=BAR)
    draw.line([0, header - 1, cw, header - 1], fill=LINE, width=max(1, int(round(s))))
    title_f = _font(max(13, 18 * s), bold=True)
    btn_f = _font(max(10, 13 * s), bold=True)
    small_f = _font(max(9, 11 * s))
    x = int(14 * s)
    f8_rect = _button_rect(draw, x, (header - max(26, int(30 * s))) // 2, 'F8', btn_f,
                           active=True, pad_x=int(10 * s), pad_y=int(7 * s))
    hits.append(Hit('toggle', f8_rect))
    x = f8_rect[2] + int(12 * s)
    _text(draw, x, header // 2, '性能诊断', title_f, INK, 'lm')
    x += _tbox(draw, '性能诊断', title_f)[2] + int(14 * s)
    _text(draw, x, header // 2, src_txt, small_f, src_col, 'lm')
    x += _tbox(draw, src_txt, small_f)[2] + int(14 * s)
    if state.paused:
        ptxt = '[P 已锁定当前帧]'
        _text(draw, x, header // 2, ptxt, small_f, GOLD, 'lm')
        x += _tbox(draw, ptxt, small_f)[2] + int(14 * s)
    if state.toast_text and time.time() < state.toast_until:
        ttxt = '✓ ' + state.toast_text
        _text(draw, x, header // 2, ttxt, small_f, (120, 255, 170, 255), 'lm')
        x += _tbox(draw, ttxt, small_f)[2] + int(14 * s)
    perf = f8_channels.load_perf() if fresh else {}
    if perf:
        iw, ih = perf.get('full_w', 0), perf.get('full_h', 0)
        up = perf.get('upscale_pct', 0.0)
        draws = perf.get('draws', 0) + perf.get('draws_indexed', 0) + perf.get('indirect', 0)
        vram = perf.get('rt_vram_mb', 0.0)
        mt = perf.get('micro_tri_pct', None)
        hud_parts = []
        if iw and ih:
            hud_parts.append(f'{iw}x{ih}({up:.0f}%)')
        if draws:
            hud_parts.append(f'Draw:{draws}')
        if vram > 0:
            hud_parts.append(f'RT:{vram:.0f}MB')
        if f8_channels.PROFILE_NAME == 'df_ue4':
            pbr_v = perf.get('pbr_violation_pct', None)
            lr_v = perf.get('low_rough_pct', None)
            if pbr_v is not None:
                hud_parts.append(f'PBR违规:{pbr_v:.1f}%')
            if lr_v is not None:
                hud_parts.append(f'低粗糙:{lr_v:.1f}%')
        else:
            if mt is not None:
                hud_parts.append(f'微三角:{mt:.1f}%')
            cz = perf.get('center_z_m', 0.0)
            if cz > 0:
                hud_parts.append(f'Z:{cz:.1f}m')
        if hud_parts and cw >= 960:
            _text(draw, x, header // 2, '  ·  '.join(hud_parts), small_f, GOLD, 'lm')

    # right-side mode buttons
    mode_f = _font(max(10, 12 * s), bold=True)
    labels = [('grid', '1 总览'), ('rail', '2 右侧'), ('single', '3 单项')]
    bx = cw - int(16 * s)
    back_txt = 'Esc 返回' if state.mode == 'single' else 'Esc 关闭'
    bw_ = _tbox(draw, back_txt, mode_f)[2] + int(22 * s)
    back_rect = (int(bx - bw_), (header - int(30 * s)) // 2, int(bx), (header + int(30 * s)) // 2)
    _rect(draw, back_rect, fill=(22, 37, 50, 255), outline=LINE)
    _text(draw, (back_rect[0] + back_rect[2]) // 2, header // 2, back_txt, mode_f, INK, 'mm')
    hits.append(Hit('back', back_rect))
    bx = back_rect[0] - int(10 * s)
    for mode, label in reversed(labels):
        _, _, tw, th = _tbox(draw, label, mode_f)
        bw = tw + int(22 * s)
        r = (int(bx - bw), (header - int(30 * s)) // 2, int(bx), (header + int(30 * s)) // 2)
        _rect(draw, r, fill=(19, 54, 50, 255) if state.mode == mode else (22, 37, 50, 255),
              outline=(68, 141, 128, 255) if state.mode == mode else LINE,
              width=2 if state.mode == mode else 1)
        _text(draw, (r[0] + r[2]) // 2, header // 2, label, mode_f,
              SIGNAL if state.mode == mode else INK, 'mm')
        hits.append(Hit('mode', r, mode))
        bx = r[0] - int(6 * s)

    # -------------------------------------------------------------- content
    if state.mode == 'grid':
        _compose_grid(canvas, draw, state, hits, pixels, status, number, fresh, s,
                      header, footer, gap, cache)
    elif state.mode == 'rail':
        _compose_rail(canvas, draw, state, hits, pixels, status, number, fresh, s,
                      header, footer, gap, cache)
    else:
        _compose_single(canvas, draw, state, hits, pixels, status, number, fresh, s,
                        header, footer, gap, cache)

    # ---------------------------------------------------------------- footer
    _rect(draw, (0, ch - footer, cw, ch), fill=BAR)
    draw.line([0, ch - footer, cw, ch - footer], fill=LINE, width=max(1, int(round(s))))
    if state.mode == 'single':
        hint = 'M 菜单   ← → 通道   P 锁定/继续   F9 快照   F10 导出HTML到桌面   Esc 返回'
    elif state.mode == 'rail':
        hint = 'G B L 4 分组   ← → 通道   P 锁定/继续   F9 快照   F10 导出HTML到桌面   Esc 关闭'
    else:
        hint = '1 2 3 布局   G B L 4 分组   P 锁定/继续   F9 快照   F10 导出HTML到桌面   Alt+点击'
    _text(draw, int(14 * s), ch - footer // 2, hint, small_f, DIM, 'lm')
    # count visible
    available = 0
    for item_id in f8_channels.ORDER:
        img, st, _, _ = _load_item(item_id, number, pixels, fresh, cache, paused=state.paused)
        if img is not None:
            available += 1
    _text(draw, cw - int(14 * s), ch - footer // 2,
          '诊断视图 %d / %d' % (available, len(f8_channels.ORDER)), small_f, SIGNAL, 'rm')

    return canvas, hits


def _cell_rect(x0, y0, x1, y1, row, col):
    cw, chh = x1 - x0, y1 - y0
    return (x0 + cw * col // 4, y0 + chh * row // 4,
            x0 + cw * (col + 1) // 4, y0 + chh * (row + 1) // 4)


def _compose_grid(canvas, draw, state, hits, pixels, status, number, fresh, s,
                  header, footer, gap, cache):
    cw, ch = canvas.size
    x0, y0, x1, y1 = gap, header + gap, cw - gap, ch - footer - gap
    # Outer ring = 12 cells holding 16 perf views (center 2x2 stays 100% transparent).
    # Top row: G1 G2 G3 G4; Bottom row: T1 T2 T3 T4
    positions = {
        1: (0, 0), 2: (0, 1), 3: (0, 2), 4: (0, 3),
        13: (3, 0), 14: (3, 1), 15: (3, 2), 16: (3, 3),
    }
    for item_id, (row, col) in positions.items():
        rect = _cell_rect(x0, y0, x1, y1, row, col)
        img, st, note, _ = _load_item(item_id, number, pixels, fresh, cache, paused=state.paused)
        _draw_tile(canvas, draw, rect, item_id, img, st, note, s)
        hits.append(Hit('tile', rect, item_id))
    # 4 middle side cells each split top/bottom: (B1/B2), (B3/B4), (L1/L2), (L3/L4)
    split_gap = max(2, int(2 * s))
    splits = (
        ((1, 0), 5, 6),
        ((1, 3), 7, 8),
        ((2, 0), 9, 10),
        ((2, 3), 11, 12),
    )
    for (row, col), top_id, bot_id in splits:
        full = _cell_rect(x0, y0, x1, y1, row, col)
        mid = (full[1] + full[3]) // 2
        for item_id, rect in (
            (top_id, (full[0], full[1], full[2], mid - split_gap // 2)),
            (bot_id, (full[0], mid + split_gap // 2, full[2], full[3])),
        ):
            img, st, note, _ = _load_item(item_id, number, pixels, fresh, cache, paused=state.paused)
            _draw_tile(canvas, draw, rect, item_id, img, st, note, s, split=True)
            hits.append(Hit('tile', rect, item_id))


def _compose_rail(canvas, draw, state, hits, pixels, status, number, fresh, s,
                  header, footer, gap, cache):
    cw, ch = canvas.size
    content_h = ch - footer - header
    rail_w = int(min(cw * 0.25, max(220, (content_h - 2 * gap) / 2)))
    rail_x0 = cw - rail_w
    rail_y0, rail_y1 = header + gap, ch - footer - gap
    _rect(draw, (rail_x0, rail_y0, cw, rail_y1), fill=(7, 18, 27, 255))
    row_h = (rail_y1 - rail_y0) / max(1, len(f8_channels.RAIL_ROWS[state.group]))
    group_buttons = []
    for i, name in enumerate(f8_channels.GROUP_NAMES):
        label = '%s %s' % (f8_channels.GROUP_KEYS[i], name)
        group_buttons.append((i, label))
    # group buttons sit just left of the rail
    gx = rail_x0 - gap
    for i, label in reversed(group_buttons):
        f = _font(max(9, 12 * s), bold=True)
        _, _, tw, th = _tbox(draw, label, f)
        bw = tw + int(18 * s)
        r = (int(gx - bw), rail_y0, int(gx), rail_y0 + max(28, int(34 * s)))
        _rect(draw, r, fill=(19, 54, 50, 255) if state.group == i else (22, 37, 50, 255),
              outline=(68, 141, 128, 255) if state.group == i else LINE,
              width=2 if state.group == i else 1)
        _text(draw, (r[0] + r[2]) // 2, (r[1] + r[3]) // 2, label, f,
              SIGNAL if state.group == i else INK, 'mm')
        hits.append(Hit('group', r, i))
        gx = r[0] - int(5 * s)
    for row_idx, choices in enumerate(f8_channels.RAIL_ROWS[state.group]):
        ry0 = int(rail_y0 + row_idx * row_h)
        ry1 = int(rail_y0 + (row_idx + 1) * row_h)
        if len(choices) == 2:
            mid = (ry0 + ry1) // 2
            sgap = max(2, int(2 * s))
            for item_id, rect in ((choices[0], (rail_x0, ry0, cw, mid - sgap // 2)),
                                  (choices[1], (rail_x0, mid + sgap // 2, cw, ry1))):
                img, st, note, _ = _load_item(item_id, number, pixels, fresh, cache, paused=state.paused)
                _draw_tile(canvas, draw, rect, item_id, img, st, note, s, split=True)
                hits.append(Hit('tile', rect, item_id))
        else:
            item_id = choices[0]
            rect = (rail_x0, ry0, cw, ry1)
            img, st, note, _ = _load_item(item_id, number, pixels, fresh, cache, paused=state.paused)
            _draw_tile(canvas, draw, rect, item_id, img, st, note, s)
            hits.append(Hit('tile', rect, item_id))


def _compose_single(canvas, draw, state, hits, pixels, status, number, fresh, s,
                    header, footer, gap, cache):
    cw, ch = canvas.size
    chooser_w = int(min(cw * 0.30, max(170, 340 * s))) if state.expanded else int(max(74, 88 * s))
    top, bottom = header + gap, ch - footer - gap
    # chooser
    _rect(draw, (gap, top, gap + chooser_w, bottom), fill=(8, 20, 31, 255), outline=LINE)
    f_fold = _font(max(9, 12 * s), bold=True)
    fold_rect = (gap, top, gap + chooser_w, top + max(30, int(38 * s)))
    _text(draw, gap + int(12 * s), (fold_rect[1] + fold_rect[3]) // 2,
          '缓冲列表  ‹ 收起 M' if state.expanded else '展开 M ›', f_fold, INK, 'lm')
    hits.append(Hit('fold', fold_rect))
    if state.expanded:
        y0_list = fold_rect[3] + max(2, int(4 * s))
        avail_h = max(120, bottom - y0_list - 2)
        n_grp = len(f8_channels.GROUPS)
        n_items = sum(len(g) for g in f8_channels.GROUPS)
        # Base proportions that scale down uniformly so all 16 items always fit on 1 page
        grp_h = max(16, int(24 * s))
        grp_gap = max(1, int(3 * s))
        row_h = max(16, int(28 * s))
        row_gap = max(1, int(2 * s))
        total_need = n_grp * (grp_h + grp_gap) + n_items * (row_h + row_gap)
        if total_need > avail_h:
            fit_scale = avail_h / float(total_need)
            grp_h = max(11, int(grp_h * fit_scale))
            grp_gap = max(0, int(grp_gap * fit_scale))
            row_h = max(12, int(row_h * fit_scale))
            row_gap = max(0, int(row_gap * fit_scale))
            while (n_grp * (grp_h + grp_gap) + n_items * (row_h + row_gap)) > avail_h and row_h > 10:
                if row_gap > 0:
                    row_gap -= 1
                elif grp_gap > 0:
                    grp_gap -= 1
                elif grp_h > 10:
                    grp_h -= 1
                else:
                    row_h -= 1
        opt_f = _font(max(8, min(12 * s, row_h * 0.68)))
        grp_f = _font(max(8, min(10 * s, grp_h * 0.66)), bold=True)
        y = y0_list
        for gi, items in enumerate(f8_channels.GROUPS):
            _text(draw, gap + int(12 * s), y + grp_h // 2,
                  '%s · %s' % (f8_channels.GROUP_KEYS[gi], f8_channels.GROUP_NAMES[gi]), grp_f, DIM, 'lm')
            y += grp_h
            for item_id in items:
                info = f8_channels.item(item_id)
                r = (gap + int(4 * s), y, gap + chooser_w - int(4 * s), min(bottom, y + row_h))
                _rect(draw, r, fill=(19, 54, 50, 255) if item_id == state.channel else (8, 20, 31, 255),
                      outline=(68, 141, 128, 255) if item_id == state.channel else None)
                _text(draw, r[0] + int(9 * s), (r[1] + r[3]) // 2,
                      '%s  %s' % (info['num'], info['name']), opt_f,
                      SIGNAL if item_id == state.channel else INK, 'lm')
                hits.append(Hit('channel', r, item_id))
                y += row_h + row_gap
            y += grp_gap
    # selected image
    ax0 = gap + chooser_w + gap
    ax1 = cw - gap
    ay0, ay1 = top, bottom
    item_id = state.channel
    img, st, note, _ = _load_item(item_id, number, pixels, fresh, cache, paused=state.paused)
    info = f8_channels.item(item_id)
    draw_rect = (ax0, ay0, ax1, ay1)
    _rect(draw, draw_rect, fill=DARK)
    meta_h = max(78, int(98 * s))
    area_h = ay1 - ay0 - meta_h
    if img is not None:
        th = _fit(img, ax1 - ax0 - int(2 * gap), area_h - int(2 * gap))
        if th is not None:
            canvas.paste(th, (ax0 + (ax1 - ax0 - th.width) // 2,
                              ay0 + (area_h - th.height) // 2))
    else:
        f1 = _font(max(14, 18 * s), bold=True)
        _text(draw, (ax0 + ax1) // 2, ay0 + area_h // 2 - int(12 * s),
              '%s  %s' % (info['num'], info['name']), f1, GOLD, 'mm')
        _text(draw, (ax0 + ax1) // 2, ay0 + area_h // 2 + int(18 * s),
              '%s · %s' % (st, note), _font(max(10, 12 * s)), DIM, 'mm')
    # metadata strip with performance question + fixed color legend
    my0 = ay1 - meta_h
    _rect(draw, (ax0, my0, ax1, ay1), fill=BAR)
    draw.line([ax0, my0, ax1, my0], fill=LINE)
    _text(draw, ax0 + int(12 * s), my0 + int(16 * s),
          '%s  %s  /  %s   —   %s' % (info['num'], info['name'], info['english'], info.get('question', '')),
          _font(max(10, 13 * s), bold=True), INK, 'lm')
    _text(draw, ax0 + int(12 * s), my0 + int(40 * s),
          '%s · [%s] · %s' % (st, info['units'], note),
          _font(max(9, 11 * s)), GOLD if st == '未输出' else SIGNAL, 'lm')
    if info.get('legend'):
        _text(draw, ax0 + int(12 * s), my0 + int(62 * s),
              '色标: %s' % info['legend'],
              _font(max(9, 10 * s)), DIM, 'lm')
    hits.append(Hit('tile', draw_rect, item_id))


# ---------------------------------------------------------------------------
# State machine / input
# ---------------------------------------------------------------------------

class Controller:
    def __init__(self, state=None, check_key='alt'):
        self.state = state or F8State()
        self.check_key = check_key
        self.hits = []
        self._last_number = None

    def toggle(self):
        self.state.visible = not self.state.visible
        return self.state.visible

    def layout(self, mode):
        if mode in ('grid', 'rail'):
            self.state.mode = self.state.origin = mode
        elif mode == 'single':
            self.open_channel(self.state.channel)

    def open_channel(self, item_id):
        if item_id not in f8_channels.ITEMS:
            return
        if self.state.mode != 'single':
            self.state.origin = self.state.mode
            self.state.expanded = True
        self.state.mode = 'single'
        self.state.channel = int(item_id)

    def change_group(self, group):
        if 0 <= int(group) < len(f8_channels.GROUPS):
            self.state.group = int(group)
            self.state.origin = 'rail'
            self.state.mode = 'rail'

    def step(self, direction):
        if self.state.mode == 'single':
            items = f8_channels.SINGLE_ORDER
            try:
                i = items.index(self.state.channel)
            except ValueError:
                i = 0
            self.open_channel(items[(i + (1 if direction >= 0 else -1)) % len(items)])
        elif self.state.mode == 'rail':
            items = f8_channels.GROUPS[self.state.group]
            self.open_channel(items[0] if direction >= 0 else items[-1])
        else:
            self.open_channel(f8_channels.ORDER[0] if direction >= 0 else f8_channels.ORDER[-1])

    def fold_menu(self):
        if self.state.mode == 'single':
            self.state.expanded = not self.state.expanded

    def back(self):
        if self.state.mode == 'single':
            self.state.mode = self.state.origin
        else:
            self.state.visible = False

    def handle_key(self, key):
        key = str(key).lower()
        if key == 'f8':
            self.toggle()
            return True
        if not self.state.visible:
            return False
        if key == '1':
            self.layout('grid'); return True
        if key == '2':
            self.layout('rail'); return True
        if key == '3':
            self.layout('single'); return True
        if key == 'g':
            self.change_group(0); return True
        if key == 'b':
            self.change_group(1); return True
        if key == 'l':
            self.change_group(2); return True
        if key == '4':
            self.change_group(3); return True
        if key == 'left':
            self.step(-1); return True
        if key == 'right':
            self.step(1); return True
        if key == 'm':
            self.fold_menu(); return True
        if key == 'p':
            self.state.paused = not self.state.paused; return True
        if key == 'escape':
            self.back(); return True
        return False

    def handle_click(self, x, y):
        for hit in reversed(self.hits):
            x0, y0, x1, y1 = hit.rect
            if x0 <= x < x1 and y0 <= y < y1:
                if hit.kind == 'toggle':
                    self.toggle()
                elif hit.kind == 'mode':
                    self.layout(hit.value)
                elif hit.kind == 'back':
                    self.back()
                elif hit.kind == 'group':
                    self.change_group(hit.value)
                elif hit.kind == 'fold':
                    self.fold_menu()
                elif hit.kind in ('tile', 'channel'):
                    self.open_channel(hit.value)
                return hit.kind
        return None


# ---------------------------------------------------------------------------
# Layered window with per-pixel alpha
# ---------------------------------------------------------------------------
class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wt.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON),
                ('hCursor', wt.HANDLE), ('hbrBackground', wt.HBRUSH), ('lpszMenuName', wt.LPCWSTR),
                ('lpszClassName', wt.LPCWSTR)]


class MSG(ctypes.Structure):
    _fields_ = [('hwnd', wt.HWND), ('message', wt.UINT), ('wParam', wt.WPARAM), ('lParam', wt.LPARAM),
                ('time', wt.DWORD), ('pt', wt.POINT)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [('BlendOp', ctypes.c_ubyte), ('BlendFlags', ctypes.c_ubyte),
                ('SourceConstantAlpha', ctypes.c_ubyte), ('AlphaFormat', ctypes.c_ubyte)]


class SIZE(ctypes.Structure):
    _fields_ = [('cx', wt.LONG), ('cy', wt.LONG)]


user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.RegisterClassW.restype = wt.ATOM
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.LoadCursorW.restype = wt.HANDLE
user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
k32.GetModuleHandleW.restype = wt.HINSTANCE
k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wt.UINT]
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(cod_live_host.RECT)]
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.PeekMessageW.restype = wt.BOOL
user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetForegroundWindow.restype = wt.HWND
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.UpdateLayeredWindow.restype = wt.BOOL
user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(SIZE),
                                       wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF,
                                       ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.SetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.SendMessageW.restype = LRESULT
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateDIBSection.restype = wt.HANDLE
gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wt.HANDLE, wt.DWORD]
gdi32.SelectObject.restype = wt.HANDLE
gdi32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
gdi32.DeleteObject.argtypes = [wt.HANDLE]
gdi32.DeleteDC.argtypes = [wt.HDC]

_ACTIVE = None


class Overlay:
    """Topmost, per-pixel-alpha layered window.  Click-through unless Alt is held."""

    def __init__(self, controller, visible=False, interactive=False):
        global _ACTIVE
        self.controller = controller
        self.visible = False
        self._interactive = bool(interactive)
        self._proc = WNDPROC(self._wndproc)
        self._cursor = user32.LoadCursorW(None, 32512)
        self._memdc = None
        self._dib = None
        self._dib_bits = None
        self._sel = None
        self._w = self._h = 0
        self._geom = None
        self._hotkeys = 0
        self._last_hotkey = 0.0
        self._on_click = None
        hinst = k32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.hCursor = self._cursor
        wc.lpszClassName = CLASS_NAME
        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom and ctypes.get_last_error() not in (1410,):
            # class may already exist from a previous instance in tests
            pass
        ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE
        if not self._interactive:
            ex |= WS_EX_TRANSPARENT
        self.hwnd = user32.CreateWindowExW(ex, CLASS_NAME, WINDOW_TITLE, WS_POPUP,
                                           0, 0, 8, 8, None, None, hinst, None)
        if not self.hwnd:
            raise OSError('CreateWindowExW failed: %lu' % ctypes.get_last_error())
        _ACTIVE = self
        self.hotkey_registered = bool(user32.RegisterHotKey(self.hwnd, HOTKEY_ID, MOD_NOREPEAT, VK_F8))
        if visible:
            self.show()

    def set_click_handler(self, fn):
        self._on_click = fn

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_HOTKEY and wparam == HOTKEY_ID:
            now = time.time()
            if now - self._last_hotkey >= 0.4:
                self._last_hotkey = now
                self._hotkeys += 1
            return 0
        if msg == WM_NCHITTEST:
            return HTCLIENT if self._interactive else HTTRANSPARENT
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg in (WM_LBUTTONDOWN, WM_LBUTTONUP):
            x = ctypes.c_short(lparam & 0xffff).value
            y = ctypes.c_short((lparam >> 16) & 0xffff).value
            if msg == WM_LBUTTONUP and self._on_click:
                self._on_click(x, y)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def consume_hotkeys(self):
        count, self._hotkeys = self._hotkeys, 0
        return count

    def set_interactive(self, on):
        on = bool(on)
        if on == self._interactive:
            return
        self._interactive = on
        ex = user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
        if on:
            ex &= ~WS_EX_TRANSPARENT
        else:
            ex |= WS_EX_TRANSPARENT
        user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, ex)
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)

    def _ensure_dib(self, w, h):
        if self._dib is not None and (self._w, self._h) == (w, h):
            return True
        dc = user32.GetDC(None)
        try:
            self._memdc = gdi32.CreateCompatibleDC(dc)
            bmi = cod_live_host.BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(cod_live_host.BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bits = ctypes.c_void_p()
            self._dib = gdi32.CreateDIBSection(self._memdc, ctypes.byref(bmi), 0,
                                                ctypes.byref(bits), None, 0)
            if not self._dib:
                return False
            self._sel = gdi32.SelectObject(self._memdc, self._dib)
            self._dib_bits = bits
            self._w, self._h = w, h
        finally:
            user32.ReleaseDC(None, dc)
        return True

    def set_image(self, image, x, y):
        if image.mode != 'RGBA':
            image = image.convert('RGBA')
        w, h = image.size
        if not self._ensure_dib(w, h):
            return
        # F8 composition only uses alpha 0 or 255, so straight BGRA is already
        # valid premultiplied data for UpdateLayeredWindow.
        payload = image.tobytes('raw', 'BGRA')
        ctypes.memmove(self._dib_bits, payload, min(len(payload), w * h * 4))
        hdc = user32.GetDC(None)
        try:
            pt_src = wt.POINT(0, 0)
            pt_dst = wt.POINT(int(x), int(y))
            sz = SIZE(w, h)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            ok = user32.UpdateLayeredWindow(self.hwnd, hdc, ctypes.byref(pt_dst), ctypes.byref(sz),
                                            self._memdc, ctypes.byref(pt_src), 0,
                                            ctypes.byref(blend), ULW_ALPHA)
            if not ok and not self.visible:
                # UpdateLayeredWindow can still position a hidden window; log is done by caller.
                pass
        finally:
            user32.ReleaseDC(None, hdc)
        self._geom = (int(x), int(y), w, h)
        if self.visible:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)

    def show(self):
        if self.visible:
            return
        self.visible = True
        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        if self._geom:
            x, y, w, h = self._geom
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, w, h,
                                SWP_NOACTIVATE | SWP_SHOWWINDOW)

    def hide(self):
        if not self.visible:
            return
        self.visible = False
        user32.ShowWindow(self.hwnd, SW_HIDE)

    def reassert_topmost(self):
        if self.visible and self._geom:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def pump(self):
        msg = MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def close(self):
        global _ACTIVE
        if self.hwnd:
            if self.hotkey_registered:
                user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self._memdc:
            if self._sel:
                gdi32.SelectObject(self._memdc, self._sel)
            gdi32.DeleteDC(self._memdc)
            self._memdc = None
        if self._dib:
            gdi32.DeleteObject(self._dib)
            self._dib = None
        if _ACTIVE is self:
            _ACTIVE = None


def client_area(game_hwnd):
    rc = cod_live_host.RECT()
    if not user32.GetClientRect(game_hwnd, ctypes.byref(rc)):
        return None
    pt = wt.POINT(0, 0)
    if not user32.ClientToScreen(game_hwnd, ctypes.byref(pt)):
        return None
    return pt.x, pt.y, rc.right - rc.left, rc.bottom - rc.top
