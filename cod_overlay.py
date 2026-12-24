"""In-game 4x4 buffer overview for COD HQ, toggled with F9.

A topmost, click-through, no-activate layered window aligned to the COD HQ
window (no injection, no game-process D3D12 work). It renders the same COD
overview as the TinecmaTool/HTML preview from Local\\COD_HQLiveV1: the live
final image in the centre and 12 "待定位" periphery cells.

F9 toggles the overlay on/off while the game is focused. The window only
shows when the COD HQ window is the foreground window; alt-tab or F9 hides it
without changing the source data.
"""
import argparse
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes as wt
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

import cod_live_host
import watchdog as guard
from studio_preview.cod import CodFeed
from studio_preview.stream import meta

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
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 2
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_NCHITTEST = 0x0084
WM_HOTKEY = 0x0312
WM_DESTROY = 0x0002
PM_REMOVE = 0x0001
HTTRANSPARENT = -1
VK_F9 = 0x78
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 1
SRCCOPY = 0x00CC0020
CLASS_NAME = 'CodLiveOverlay'
WINDOW_TITLE = 'COD HQ 游戏内预览'

PANEL_W_BASE = 960
PANEL_H_BASE = 544
HEADER_BASE = 44
FOOTER_BASE = 28

# ---------------------------------------------------------------------------
# Win32 structures / prototypes
# ---------------------------------------------------------------------------


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wt.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON),
                ('hCursor', wt.HANDLE), ('hbrBackground', wt.HBRUSH), ('lpszMenuName', wt.LPCWSTR),
                ('lpszClassName', wt.LPCWSTR)]


class MSG(ctypes.Structure):
    _fields_ = [('hwnd', wt.HWND), ('message', wt.UINT), ('wParam', wt.WPARAM), ('lParam', wt.LPARAM),
                ('time', wt.DWORD), ('pt', wt.POINT)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [('hdc', wt.HDC), ('fErase', wt.BOOL), ('rcPaint', cod_live_host.RECT),
                ('fRestore', wt.BOOL), ('fIncUpdate', wt.BOOL), ('rgbReserved', ctypes.c_byte * 32)]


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
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD]
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wt.UINT]
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(cod_live_host.RECT)]
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.BeginPaint.restype = wt.HDC
user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.c_void_p, wt.BOOL]
user32.UpdateWindow.argtypes = [wt.HWND]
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
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(cod_live_host.RECT), wt.HBRUSH]
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(cod_live_host.RECT)]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleBitmap.restype = wt.HANDLE
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = wt.HANDLE
gdi32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.GetDIBits.argtypes = [wt.HDC, wt.HANDLE, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
gdi32.StretchDIBits.restype = ctypes.c_int
gdi32.StretchDIBits.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.DWORD]

_RESAMPLE = getattr(Image, 'Resampling', Image).BILINEAR
_FONTS = {}


def _font(size, bold=False):
    key = (int(size), bold)
    if key not in _FONTS:
        path = r'C:\Windows\Fonts\msyhbd.ttc' if bold else r'C:\Windows\Fonts\msyh.ttc'
        try:
            _FONTS[key] = ImageFont.truetype(path, int(size))
        except OSError:
            try:
                _FONTS[key] = ImageFont.truetype(r'C:\Windows\Fonts\simhei.ttf', int(size))
            except OSError:
                _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def _text_box(draw, text, font):
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    return l, t, r - l, b - t


def _draw_left(draw, xy, text, font, fill):
    l, t, w, h = _text_box(draw, text, font)
    draw.text((xy[0] - l, xy[1] - t), text, font=font, fill=fill)


def _draw_right(draw, right, y, text, font, fill):
    l, t, w, h = _text_box(draw, text, font)
    draw.text((right - w - l, y - t), text, font=font, fill=fill)


def _draw_center(draw, box, text, font, fill):
    l, t, w, h = _text_box(draw, text, font)
    x = box[0] + (box[2] - box[0] - w) // 2
    y = box[1] + (box[3] - box[1] - h) // 2
    draw.text((x - l, y - t), text, font=font, fill=fill)


def panel_scale(client_w, client_h):
    return max(0.6, min(1.5, min(client_w / 1920.0, client_h / 1080.0)))


def panel_size(scale):
    cw = int(round(PANEL_W_BASE * scale))
    ch = int(round(PANEL_H_BASE * scale))
    header = max(30, int(round(HEADER_BASE * scale)))
    footer = max(20, int(round(FOOTER_BASE * scale)))
    return cw, header + ch + footer, header, footer


def status_line(status, number):
    """Return (state, text) matching the TinecmaTool/HTML COD preview."""
    if status.get('frozen'):
        return 'frozen', 'COD HQ    /    画面冻结    ·    最后帧 #%d' % number
    if status.get('pixel_fresh'):
        return 'live', 'COD HQ    /    实时    ·    客户端帧号 #%d' % number
    if status.get('client_fresh') and not status.get('ever_pixel'):
        return 'waiting', 'COD HQ    /    已连接，等待画面    ·    客户端帧号 #%d' % status.get('client_frame', number)
    if status.get('ever_pixel'):
        return 'offline', 'COD HQ    /    数据源已断开    ·    最后帧 #%d' % number
    return 'idle', '等待 COD HQ 数据源'


def compose_panel(frame, status, number, scale, size=None):
    """Compose the in-game overview panel. frame is 480x272 RGBA bytes or None.

    size=(w, h) fills the whole game client area (default overlay mode);
    without size the legacy compact 960px-style panel is used.
    """
    from studio_preview import live_channels

    if size is not None:
        cw, height = int(size[0]), int(size[1])
        scale = max(0.65, min(2.2, min(cw / 1920.0, height / 1080.0)))
        header = max(30, int(round(HEADER_BASE * scale)))
        footer = max(20, int(round(FOOTER_BASE * scale)))
        if header + footer + 80 > height:
            header = max(24, height // 14)
            footer = max(18, height // 22)
    else:
        cw, height, header, footer = panel_size(scale)
    ch = height - header - footer
    canvas = Image.new('RGB', (cw, height), (17, 26, 37))
    draw = ImageDraw.Draw(canvas, 'RGBA')
    state, status_text = status_line(status, number)

    # header / footer: opaque dark bars with bright text for readability over any scene
    draw.rectangle([0, 0, cw - 1, header - 1], fill=(20, 31, 44))
    draw.line([0, header - 1, cw - 1, header - 1], fill=(78, 108, 132), width=2)
    title_font = _font(max(14, int(round(18 * scale))), bold=True)
    status_font = _font(max(12, int(round(15 * scale))), bold=True)
    footer_font = _font(max(10, int(round(12 * scale))))
    colors = {'live': (150, 255, 172), 'frozen': (255, 150, 150),
              'offline': (255, 162, 118), 'waiting': (255, 226, 132),
              'idle': (214, 226, 236)}
    _draw_left(draw, (int(16 * scale), (header - _text_box(draw, 'COD HQ', title_font)[3]) // 2),
               'COD HQ    /    游戏内预览', title_font, (242, 248, 252))
    _draw_right(draw, cw - int(16 * scale),
                (header - _text_box(draw, status_text, status_font)[3]) // 2,
                status_text, status_font, colors[state])
    draw.rectangle([0, height - footer, cw - 1, height - 1], fill=(14, 23, 34))
    draw.line([0, height - footer, cw - 1, height - footer], fill=(62, 88, 110))
    real_nums = [c for c in range(1, 25) if live_channels.channel_info(c).get('real')]
    foot_text = ('F9 切换显示    ·    中心：实时最终图像    ·    外围：真实捕获/深度推导 %d 项 + 实时推导'
                 % len(real_nums)) if real_nums else \
                'F9 切换显示    ·    中心：实时最终图像    ·    外围格：实时推导（基于最终图像，非引擎 GBuffer）'
    _draw_left(draw, (int(16 * scale), height - footer + (footer - _text_box(draw, foot_text, footer_font)[3]) // 2),
               foot_text, footer_font, (214, 226, 236))

    content = (0, header, cw - 1, header + ch - 1)
    if frame is None:
        draw.rectangle(content, fill=(17, 26, 37))
        wait_font = _font(max(15, int(round(21 * scale))), bold=True)
        _draw_center(draw, content, '等待 COD HQ 实时画面', wait_font, (238, 245, 250))
        small_font = _font(max(11, int(round(13 * scale))))
        if state == 'idle':
            hint = '（先运行游戏，再启动 Open_COD_Live.cmd，F9 切换显示）'
        else:
            hint = '（外部捕获主机尚未发布画面）'
        _draw_center(draw, (content[0], content[1] + ch // 2 + int(30 * scale), content[2], content[3]),
                     hint, small_font, (186, 205, 219))
    else:
        img = Image.frombuffer('RGBA', (480, 272), frame, 'raw', 'RGBA', 0, 1).convert('RGB')
        canvas.paste(ImageOps.fit(img, (cw, ch), method=Image.Resampling.BILINEAR), (0, header))
        draw = ImageDraw.Draw(canvas, 'RGBA')
        wait_font = _font(max(14, int(round(22 * scale))), bold=True)
        small_font = _font(max(9, int(round(11 * scale))))
        label_font = _font(max(10, int(round(14 * scale))), bold=True)
        strip = max(20, int(round(30 * scale)))
        badge_font = _font(max(9, int(round(12 * scale))), bold=True)
        for j, c in enumerate(meta['grid']):
            if not c:
                continue
            col, row = j % 4, j // 4
            x = (cw * col) // 4
            x1 = (cw * (col + 1)) // 4
            y = header + (ch * row) // 4
            y1 = header + (ch * (row + 1)) // 4
            cell_w, cell_h = x1 - x, y1 - y
            w_cell, h_cell = cell_w - 1, cell_h - 1
            rect = (x, y, x + w_cell, y + h_cell)
            sample = live_channels.load_image(c)
            if sample is not None:
                thumb = ImageOps.fit(sample, (cell_w, cell_h), method=Image.Resampling.BILINEAR)
                canvas.paste(thumb, (x, y))
                draw = ImageDraw.Draw(canvas, 'RGBA')
                ci = live_channels.channel_info(c)
                badge_text = (ci.get('status') or '真实捕获') if ci.get('real') else '实时推导'
                _bw = _text_box(draw, badge_text, badge_font)[2]
                bw, bh = _bw + int(14 * scale), max(18, int(round(22 * scale)))
                bx, by = x + cell_w - bw - int(6 * scale), y + int(6 * scale)
                draw.rectangle([bx, by, bx + bw, by + bh], fill=(8, 14, 22, 232))
                draw.text((bx + int(7 * scale), by + (bh - _text_box(draw, badge_text, badge_font)[3]) // 2),
                          badge_text, font=badge_font, fill=(255, 226, 106) if ci.get('real') else (150, 255, 172))
            else:
                draw.rectangle(rect, fill=(25, 37, 51))
                _draw_center(draw, (x, y, x + cell_w, y + cell_h - strip), '等待实时推导', wait_font, (226, 236, 244))
                _draw_center(draw, (x, y + cell_h // 2 + int(10 * scale),
                                    x + cell_w, y + cell_h - strip), '捕获主机启动后生成', small_font, (170, 190, 206))
            draw.rectangle(rect, outline=(92, 122, 146), width=2)
            draw.rectangle([x + 1, y + cell_h - strip, x + cell_w - 2, y + cell_h - 2], fill=(8, 15, 24, 242))
            label = meta['names'][c]
            l, t, w, h = _text_box(draw, label, label_font)
            draw.text((x + int(10 * scale) - l, y + cell_h - strip + (strip - h) // 2 - t), label,
                      font=label_font, fill=(242, 248, 252))
            num_font = _font(max(9, int(round(12 * scale))))
            num_txt = '%02d' % c
            l2, t2, w2, h2 = _text_box(draw, num_txt, num_font)
            draw.text((x + cell_w - int(9 * scale) - w2 - l2,
                       y + cell_h - strip + (strip - h2) // 2 - t2),
                      num_txt, font=num_font, fill=(255, 226, 132))
        if state != 'live':
            banner_h = max(26, int(round(36 * scale)))
            draw.rectangle([0, header, cw - 1, header + banner_h - 1], fill=(10, 16, 24, 238))
            if state == 'frozen':
                text = 'COD HQ 画面冻结 · 连续两帧像素相同 · 最后帧 #%d' % number
                color = (255, 150, 150)
            elif state == 'offline':
                text = 'COD HQ 数据源已断开 · 最后显示客户端帧号 #%d' % number
                color = (255, 162, 118)
            elif state == 'waiting':
                text = 'COD HQ 已连接 · 等待外部捕获画面帧'
                color = (255, 226, 132)
            else:
                text = '等待 COD HQ 数据源'
                color = (214, 226, 236)
            _draw_left(draw, (int(14 * scale), header + (banner_h - _text_box(draw, text, status_font)[3]) // 2),
                       text, status_font, color)
    return canvas


class Overlay:
    """Topmost click-through layered window. Caller pumps messages."""

    def __init__(self, opacity=236, visible=True):
        self.hwnd = None
        self._proc = WNDPROC(self._wndproc)
        self._inclass = user32.LoadCursorW(None, 32512)
        self._bg_brush = gdi32.CreateSolidBrush(0x00251A11)
        self._fill_brush = gdi32.CreateSolidBrush(0x00251A11)
        self._bits = None
        self._w = 0
        self._h = 0
        self._geom = None
        self.visible = False
        self._hotkeys = 0
        self._last_hotkey = 0.0
        hinst = k32.GetModuleHandleW(None)
        self._hinst = hinst
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.hCursor = self._inclass
        wc.hbrBackground = self._bg_brush
        wc.lpszClassName = CLASS_NAME
        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            raise OSError('RegisterClassW failed: %lu' % ctypes.get_last_error())
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE,
            CLASS_NAME, WINDOW_TITLE, WS_POPUP, 0, 0, 8, 8, None, None, hinst, None)
        if not self.hwnd:
            raise OSError('CreateWindowExW failed: %lu' % ctypes.get_last_error())
        user32.SetLayeredWindowAttributes(self.hwnd, 0, opacity, LWA_ALPHA)
        self.hotkey_registered = bool(user32.RegisterHotKey(self.hwnd, HOTKEY_ID, MOD_NOREPEAT, VK_F9))
        if visible:
            self.show()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_HOTKEY and wparam == HOTKEY_ID:
            now = time.time()
            if now - self._last_hotkey >= 0.4:
                self._last_hotkey = now
                self._hotkeys += 1
            return 0
        if msg == WM_NCHITTEST:
            return HTTRANSPARENT
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            if self._bits is not None and self._w and self._h:
                bmi = cod_live_host.BITMAPINFO()
                bmi.bmiHeader.biSize = ctypes.sizeof(cod_live_host.BITMAPINFOHEADER)
                bmi.bmiHeader.biWidth = self._w
                bmi.bmiHeader.biHeight = -self._h
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                gdi32.StretchDIBits(hdc, 0, 0, self._w, self._h, 0, 0, self._w, self._h,
                                    self._bits, ctypes.byref(bmi), 0, SRCCOPY)
            else:
                rc = cod_live_host.RECT(0, 0, self._w or 8, self._h or 8)
                user32.FillRect(hdc, ctypes.byref(rc), self._fill_brush)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def consume_hotkeys(self):
        count, self._hotkeys = self._hotkeys, 0
        return count

    def set_image(self, image, x, y):
        payload = image.tobytes('raw', 'BGRX')
        self._bits = ctypes.create_string_buffer(payload, len(payload))
        self._w, self._h = image.size
        geom = (int(x), int(y), self._w, self._h)
        if geom != self._geom:
            self._geom = geom
            flags = SWP_NOACTIVATE | (SWP_SHOWWINDOW if self.visible else 0)
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, geom[0], geom[1], geom[2], geom[3], flags)
        user32.InvalidateRect(self.hwnd, None, False)

    def show(self):
        if self.visible:
            return
        self.visible = True
        if self._geom:
            x, y, w, h = self._geom
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        else:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        user32.InvalidateRect(self.hwnd, None, True)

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
        if self.hwnd:
            if self.hotkey_registered:
                user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
        for brush in (self._bg_brush, self._fill_brush):
            if brush:
                gdi32.DeleteObject(brush)


def client_area(game_hwnd):
    rc = cod_live_host.RECT()
    if not user32.GetClientRect(game_hwnd, ctypes.byref(rc)):
        return None
    pt = wt.POINT(0, 0)
    if not user32.ClientToScreen(game_hwnd, ctypes.byref(pt)):
        return None
    return pt.x, pt.y, rc.right - rc.left, rc.bottom - rc.top


def _log(msg):
    print('[overlay] %s %s' % (time.strftime('%H:%M:%S'), msg), flush=True)


def main():
    ap = argparse.ArgumentParser(description='COD HQ in-game 4x4 preview overlay (F9 toggles).')
    ap.add_argument('--host', action='store_true', help='also run the capture host')
    ap.add_argument('--fps', type=float, default=4.0, help='capture host fps with --host')
    ap.add_argument('--hidden', action='store_true', help='start toggled off; F9 shows')
    ap.add_argument('--opacity', type=int, default=255)
    ap.add_argument('--windowed', action='store_true', help='keep the old centered compact panel instead of filling the game window')
    args = ap.parse_args()

    guard.check_locks()
    host = None
    if args.host:
        host = subprocess.Popen([sys.executable, str(ROOT / 'cod_live_host.py'), '--fps', str(args.fps)])
    feed = CodFeed()
    try:
        overlay = Overlay(opacity=max(80, min(255, args.opacity)), visible=False)
    except Exception as exc:
        _log('window creation failed: %s' % exc)
        if host:
            host.terminate()
        return 1
    _log('ready; F9 toggles; hotkey=%s' % ('registered' if overlay.hotkey_registered else 'polling fallback'))
    enabled = not args.hidden
    pixels = None
    number = 0
    last_key_state = bool(user32.GetAsyncKeyState(VK_F9) & 0x8000)
    last_state = None
    last_number = None
    last_geometry = None
    last_log_key = None
    dirty = True
    reassert_at = 0.0
    last_game = 0.0
    try:
        while True:
            overlay.pump()
            if overlay.consume_hotkeys():
                enabled = not enabled
                _log('F9 -> %s' % ('shown' if enabled else 'hidden'))
            if not overlay.hotkey_registered:
                down = bool(user32.GetAsyncKeyState(VK_F9) & 0x8000)
                if down and not last_key_state:
                    enabled = not enabled
                    _log('F9 -> %s' % ('shown' if enabled else 'hidden'))
                last_key_state = down

            row = feed.read()
            if row:
                number, pixels, _ = row
                dirty = True
            status = feed.status_only()
            if (status.get('pixel_fresh') and status.get('client_fresh')) or (pixels is None and status.get('client_fresh')):
                number = status.get('client_frame', number)
            state, status_text = status_line(status, number)
            if (state, number) != (last_state, last_number):
                last_state, last_number = state, number
                dirty = True

            win = cod_live_host.find_cod_window()
            if win is None:
                overlay.hide()
                if enabled and time.time() - last_game > 1.0:
                    _log('waiting for COD HQ window')
                last_game = time.time()
                time.sleep(0.05)
                continue
            last_game = time.time()
            game_hwnd = win[0]
            area = client_area(game_hwnd)
            if area is None:
                overlay.hide()
                time.sleep(0.05)
                continue
            cx, cy, cw, ch = area
            if args.windowed:
                scale = panel_scale(cw, ch)
                pw, ph, _, _ = panel_size(scale)
                x = cx + max(0, (cw - pw) // 2)
                y = cy + max(0, (ch - ph) // 2)
            else:
                scale = max(0.65, min(2.2, min(cw / 1920.0, ch / 1080.0)))
                pw, ph = cw, ch
                x, y = cx, cy
            geometry = (x, y, pw, ph, round(scale, 3))
            if geometry != last_geometry:
                last_geometry = geometry
                dirty = True
            foreground = user32.GetForegroundWindow() == game_hwnd
            want_visible = enabled and foreground
            if want_visible and dirty:
                was_visible = overlay.visible
                img = compose_panel(pixels, status, number, scale,
                                    size=None if args.windowed else (pw, ph))
                overlay.set_image(img, x, y)
                dirty = False
                overlay.show()
                overlay.reassert_topmost()
                key = (geometry, state)
                if not was_visible or key != last_log_key:
                    last_log_key = key
                    _log('showing %dx%d at %d,%d scale=%.3f state=%s frame=%d'
                         % (pw, ph, x, y, scale, state, number))
            if want_visible and overlay.visible and time.time() >= reassert_at:
                overlay.reassert_topmost()
                reassert_at = time.time() + 1.0
            if not want_visible and overlay.visible:
                overlay.hide()
                _log('hidden (%s)' % ('disabled' if not enabled else 'game not foreground'))
            if not want_visible:
                dirty = True          # compose fresh content before next show
            time.sleep(0.04)
    except KeyboardInterrupt:
        pass
    finally:
        overlay.close()
        feed.close()
        if host is not None:
            if host.poll() is None:
                host.terminate()
                try:
                    host.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    host.kill()
    return 0


if __name__ == '__main__':
    sys.exit(main())
