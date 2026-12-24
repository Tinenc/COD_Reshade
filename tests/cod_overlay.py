"""Synthetic test for the COD in-game overlay (no game window required).

Exercises the composed 4x4 panel, frozen state, layered window painting,
WM_HOTKEY delivery, show/hide and a screen-level A/B/A comparison.
"""
import ctypes
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab, ImageStat

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cod_overlay as co  # noqa: E402
import cod_live_host  # noqa: E402
from studio_preview.cod import CodPublisher, CodFeed, W, H  # noqa: E402
from studio_preview import live_channels  # noqa: E402

OUT = ROOT / 'output' / 'cod_synthetic'


def synthetic_frame():
    im = Image.new('RGBA', (W, H))
    px = im.load()
    for y in range(H):
        for x in range(W):
            px[x, y] = (x * 255 // W, y * 255 // H, 120, 255)
    return im


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    import os
    old_real = os.environ.get('COD_REAL_CHANNEL_DIR')
    os.environ['COD_REAL_CHANNEL_DIR'] = str(OUT / 'real_channels')
    live = {'pixel_fresh': True, 'client_fresh': True, 'client_frame': 321, 'ever_pixel': True}
    frozen = dict(live, frozen=True)
    offline = {'pixel_fresh': False, 'client_fresh': False, 'client_frame': 0, 'ever_pixel': True}
    waiting = {'pixel_fresh': False, 'client_fresh': True, 'client_frame': 12, 'ever_pixel': False}
    assert co.status_line(live, 321)[0] == 'live'
    assert co.status_line(frozen, 321)[0] == 'frozen'
    assert co.status_line(offline, 321)[0] == 'offline' and '#321' in co.status_line(offline, 321)[1]
    assert co.status_line(waiting, 0)[0] == 'waiting'
    assert co.status_line({}, 0)[0] == 'idle'
    assert not live_channels.channel_info(4).get('derived')
    assert all(live_channels.channel_info(n).get('derived') for n in range(1, 25) if n != 4)

    frame = synthetic_frame()
    prev = synthetic_frame().transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    live_dir = OUT / 'live_channels'
    old_dir = os.environ.get('COD_LIVE_CHANNEL_DIR')
    os.environ['COD_LIVE_CHANNEL_DIR'] = str(live_dir)
    try:
        assert live_channels.derive_and_write(frame.tobytes(), prev.tobytes(), 1, 321, 321, frame=321)
        assert live_channels.has_channel(17, 321)
        assert live_channels.load_image(17, 321) is not None
        panel = co.compose_panel(frame.tobytes(), live, 321, 1.0, size=(1280, 720))
        assert panel.size == (1280, 720), panel.size
        assert panel.getpixel((640, 360)) != (11, 17, 23)
        # outer cell 01 (top-left) now comes from live derived channels, not frame 2094
        sample_cell = panel.crop((4, 60, 300, 180))
        assert max(sample_cell.getextrema()[0]) > 60, sample_cell.getextrema()
        panel.save(OUT / 'overlay_panel.png')
        legacy = co.compose_panel(frame.tobytes(), live, 321, 1.0)
        w, h, header, footer = co.panel_size(1.0)
        assert legacy.size == (w, h) == (960, 616), legacy.size
    finally:
        if old_dir is None:
            os.environ.pop('COD_LIVE_CHANNEL_DIR', None)
        else:
            os.environ['COD_LIVE_CHANNEL_DIR'] = old_dir
        if old_real is None:
            os.environ.pop('COD_REAL_CHANNEL_DIR', None)
        else:
            os.environ['COD_REAL_CHANNEL_DIR'] = old_real
    panel = legacy
    empty = co.compose_panel(None, live, 0, 1.0)
    assert empty.size == panel.size
    banner = co.compose_panel(frame.tobytes(), offline, 321, 1.0)
    assert banner.getpixel((30, header + 5))[0] > 5  # banner strip drawn
    frozen_panel = co.compose_panel(frame.tobytes(), frozen, 321, 1.0)
    assert frozen_panel.getpixel((30, header + 5))[0] > 5

    det = cod_live_host.FreezeDetector()
    assert not det.update(b'frame-a')
    assert det.update(b'frame-a') and det.frozen
    assert not det.update(b'frame-b') and not det.frozen

    pub = CodPublisher()
    pub.open()
    pub.publish(frame.tobytes(), 1920, 1080, 0, client_frame=321)
    feed = CodFeed()
    snap1 = feed.status_only()
    snap2 = feed.status_only()
    assert snap1 is not snap2 and set(snap1) == set(snap2)
    assert not snap1['frozen']
    pub.set_flags(1)
    assert feed.status_only()['frozen']
    pub.set_flags(0)
    assert not feed.status_only()['frozen']
    feed.close()
    overlay = co.Overlay(opacity=236, visible=False)
    bg = None
    try:
        import tkinter as tk
        bg = tk.Tk()
        bg.overrideredirect(True)
        bg.geometry('960x616+100+100')
        bg.configure(bg='#203040')
        bg.attributes('-topmost', True)
        bg.update()

        assert overlay.hwnd and overlay.hotkey_registered
        overlay.set_image(panel, 100, 100)
        overlay.show()
        overlay.reassert_topmost()
        overlay.pump()
        assert co.user32.IsWindowVisible(overlay.hwnd)
        time.sleep(0.2)
        overlay.pump()
        hdc = co.user32.GetWindowDC(overlay.hwnd)
        mdc = co.gdi32.CreateCompatibleDC(hdc)
        bmp = co.gdi32.CreateCompatibleBitmap(hdc, overlay._w, overlay._h)
        old = co.gdi32.SelectObject(mdc, bmp)
        ok = co.user32.PrintWindow(overlay.hwnd, mdc, 2)
        bmi = co.cod_live_host.BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(co.cod_live_host.BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = overlay._w
        bmi.bmiHeader.biHeight = -overlay._h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        buf = ctypes.create_string_buffer(overlay._w * overlay._h * 4)
        co.gdi32.GetDIBits(mdc, bmp, 0, overlay._h, buf, ctypes.byref(bmi), 0)
        co.gdi32.SelectObject(mdc, old)
        co.gdi32.DeleteObject(bmp)
        co.gdi32.DeleteDC(mdc)
        co.user32.ReleaseDC(overlay.hwnd, hdc)
        assert ok
        img = Image.frombuffer('RGBA', (overlay._w, overlay._h), buf, 'raw', 'BGRA', 0, 1).convert('RGB')
        ext = img.getextrema()
        assert max(e[1] - e[0] for e in ext) > 50, ext
        img.save(OUT / 'overlay_window.png')

        # Screen-level A/B/A on a static background window.
        bbox = (100, 100, 1060, 716)
        A = ImageGrab.grab(bbox=bbox).convert('RGB')
        overlay.hide()
        time.sleep(0.2)
        B = ImageGrab.grab(bbox=bbox).convert('RGB')
        overlay.show()
        overlay.reassert_topmost()
        time.sleep(0.2)
        overlay.pump()
        A2 = ImageGrab.grab(bbox=bbox).convert('RGB')
        assert A.tobytes() == A2.tobytes(), 'A/B/A screen mismatch'
        diff = ImageStat.Stat(ImageChops.difference(A, B)).mean
        assert sum(diff) / 3.0 > 5.0, diff
        A.save(OUT / 'aba_A.png')
        B.save(OUT / 'aba_B.png')
        A2.save(OUT / 'aba_A2.png')

        co.user32.PostMessageW(overlay.hwnd, co.WM_HOTKEY, co.HOTKEY_ID, 0)
        time.sleep(0.1)
        overlay.pump()
        assert overlay.consume_hotkeys() == 1
        overlay.hide()
        assert not co.user32.IsWindowVisible(overlay.hwnd)
        overlay.show()
        assert co.user32.IsWindowVisible(overlay.hwnd)
    finally:
        if bg is not None:
            bg.destroy()
        overlay.close()
        pub.close()
    print('PASS overlay panel / frozen / layered window / WM_HOTKEY / show-hide / A-B-A')


if __name__ == '__main__':
    main()
