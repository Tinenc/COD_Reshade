"""Synthetic F8 overlay test (no game window required).

Covers the three layout modes, F8 state memory, Alt-click hit testing,
per-pixel transparency / layered-window painting and F8 hotkey delivery.
"""
import ctypes
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab, ImageStat

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cod_f8  # noqa: E402
from studio_preview import live_channels  # noqa: E402
from studio_preview.cod import W, H, CodPublisher, CodFeed  # noqa: E402

OUT = Path(tempfile.mkdtemp(prefix='cod_f8_syn_'))


def synthetic_frame():
    im = Image.new('RGBA', (W, H))
    px = im.load()
    for y in range(H):
        for x in range(W):
            px[x, y] = (x * 255 // W, y * 255 // H, 120, 255)
    return im


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    live_dir = OUT / 'f8_live'
    real_dir = OUT / 'f8_real'
    shutil.rmtree(str(live_dir), ignore_errors=True)
    shutil.rmtree(str(real_dir), ignore_errors=True)
    old_live = os.environ.get('COD_LIVE_CHANNEL_DIR')
    old_real = os.environ.get('COD_REAL_CHANNEL_DIR')
    os.environ['COD_LIVE_CHANNEL_DIR'] = str(live_dir)
    os.environ['COD_REAL_CHANNEL_DIR'] = str(real_dir)
    try:
        frame = synthetic_frame()
        prev = synthetic_frame().transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        assert live_channels.derive_and_write(frame.tobytes(), prev.tobytes(), 1, 321, 321, frame=321)
        live = {'pixel_fresh': True, 'client_fresh': True, 'client_frame': 321,
                'ever_pixel': True, 'age_ms': 0, 'frozen': False}
        assert cod_f8.status_text(live, 321)[1] == 'live'
        assert cod_f8.status_text(dict(live, frozen=True), 321)[1] == 'frozen'
        assert cod_f8.status_text(dict(live, pixel_fresh=False, ever_pixel=True), 321)[1] == 'offline'

        # 4x4 overview: opaque tiles, transparent centre, all 16 hit targets.
        state = cod_f8.F8State(visible=True, mode='grid')
        grid, hits = cod_f8.compose(state, 1280, 720, frame.tobytes(), live, 321)
        assert grid.size == (1280, 720)
        assert grid.getpixel((640, 360))[3] == 0, 'overview centre must be transparent'
        assert grid.getpixel((80, 120))[3] == 255, 'outer tile must be opaque'
        tile_hits = [h for h in hits if h.kind == 'tile']
        assert len(tile_hits) == 16 and all(h.value in cod_f8.f8_channels.ITEMS for h in tile_hits)
        assert any(h.kind == 'mode' and h.value == 'grid' for h in hits)
        grid.save(OUT / 'f8_overview.png')

        # Rail: four rows for group 1 (B: shading cost); centre stays clear.
        state = cod_f8.F8State(mode='rail', group=1)
        rail, hits = cod_f8.compose(state, 1280, 720, frame.tobytes(), live, 321)
        assert rail.getpixel((300, 360))[3] == 0
        rail_tiles = [h for h in hits if h.kind == 'tile']
        assert {h.value for h in rail_tiles} == {5, 6, 7, 8}, {h.value for h in rail_tiles}
        rail.save(OUT / 'f8_rail.png')

        # Single: full overlay, menu fold, missing 04 stays explicit.
        state = cod_f8.F8State(mode='single', channel=13)
        single, hits = cod_f8.compose(state, 1280, 720, frame.tobytes(), live, 321)
        assert single.getpixel((640, 360))[3] == 255
        assert any(h.kind == 'channel' and h.value == 13 for h in hits)
        single.save(OUT / 'f8_single.png')
        state = cod_f8.F8State(mode='single', channel=4, expanded=False)
        missing, _ = cod_f8.compose(state, 1280, 720, frame.tobytes(), live, 321)
        assert missing.size == (1280, 720)
        missing.save(OUT / 'f8_single_missing.png')

        # State machine: grouping, 06A -> 06B, fold, Esc origin and F8 memory.
        ctrl = cod_f8.Controller(cod_f8.F8State(visible=True))
        assert ctrl.handle_key('b') and (ctrl.state.mode, ctrl.state.group) == ('rail', 1)
        _, rail_hits = cod_f8.compose(ctrl.state, 1280, 720, frame.tobytes(), live, 321)
        ctrl.hits = rail_hits
        hit6 = next(h for h in rail_hits if h.kind == 'tile' and h.value == 6)
        assert ctrl.handle_click((hit6.rect[0] + hit6.rect[2]) // 2,
                                 (hit6.rect[1] + hit6.rect[3]) // 2) == 'tile'
        assert (ctrl.state.mode, ctrl.state.channel, ctrl.state.origin) == ('single', 6, 'rail')
        ctrl2 = cod_f8.Controller(cod_f8.F8State(visible=True))
        ctrl2.change_group(1)
        ctrl2.open_channel(6)
        assert (ctrl2.state.mode, ctrl2.state.channel, ctrl2.state.origin) == ('single', 6, 'rail')
        assert ctrl2.handle_key('right') and ctrl2.state.channel == 7
        assert ctrl2.handle_key('m') and not ctrl2.state.expanded
        assert ctrl2.handle_key('f8') and not ctrl2.state.visible
        assert ctrl2.handle_key('f8') and ctrl2.state.visible
        assert ctrl2.state.channel == 7 and not ctrl2.state.expanded
        assert ctrl2.handle_key('escape') and ctrl2.state.mode == 'rail'
        assert ctrl2.handle_key('4') and ctrl2.state.group == 3
        assert ctrl2.handle_key('escape') and not ctrl2.state.visible

        # Click hit testing on the overview.
        ctrl3 = cod_f8.Controller(cod_f8.F8State(visible=True))
        grid, hits = cod_f8.compose(ctrl3.state, 1280, 720, frame.tobytes(), live, 321)
        ctrl3.hits = hits
        hit5 = next(h for h in hits if h.kind == 'tile' and h.value == 5)
        assert ctrl3.handle_click((hit5.rect[0] + hit5.rect[2]) // 2,
                                  (hit5.rect[1] + hit5.rect[3]) // 2) == 'tile'
        assert (ctrl3.state.mode, ctrl3.state.channel) == ('single', 5)

        # Layered window: transparent vs opaque, click-through toggle, hotkey.
        import tkinter as tk
        bg = tk.Tk()
        bg.overrideredirect(True)
        bg.geometry('400x300+100+100')
        bg.configure(bg='#203040')
        bg.attributes('-topmost', True)
        bg.update()
        ov = cod_f8.Overlay(ctrl3, visible=False)
        try:
            patch = Image.new('RGBA', (400, 300), (0, 0, 0, 0))
            patch.paste((200, 30, 30, 255), (0, 0, 200, 300))
            ov.set_image(patch, 100, 100)
            ov.show()
            ov.pump()
            time.sleep(0.25)
            ov.pump()
            shot = ImageGrab.grab(bbox=(100, 100, 500, 400))
            assert shot.getpixel((50, 150)) == (200, 30, 30), shot.getpixel((50, 150))
            assert shot.getpixel((300, 150)) == (32, 48, 64), shot.getpixel((300, 150))
            ov.set_interactive(True)
            ov.pump()
            assert cod_f8.user32.SendMessageW(ov.hwnd, cod_f8.WM_NCHITTEST, 0, 0) == cod_f8.HTCLIENT
            ov.set_interactive(False)
            ov.pump()
            assert cod_f8.user32.SendMessageW(ov.hwnd, cod_f8.WM_NCHITTEST, 0, 0) == cod_f8.HTTRANSPARENT
            cod_f8.user32.PostMessageW(ov.hwnd, cod_f8.WM_HOTKEY, cod_f8.HOTKEY_ID, 0)
            time.sleep(0.1)
            ov.pump()
            assert ov.consume_hotkeys() == 1
        finally:
            ov.close()
            bg.destroy()

        # Shared feed smoke: still published for the live host/viewers.
        pub = CodPublisher()
        pub.open()
        pub.publish(frame.tobytes(), 1920, 1080, 0, client_frame=321)
        feed = CodFeed()
        snap = feed.status_only()
        assert snap['client_frame'] == 321
        feed.close()
        pub.close()
        print('PASS F8 modes / state memory / click / layered window / transparency / hotkey')
    finally:
        if old_live is None:
            os.environ.pop('COD_LIVE_CHANNEL_DIR', None)
        else:
            os.environ['COD_LIVE_CHANNEL_DIR'] = old_live
        if old_real is None:
            os.environ.pop('COD_REAL_CHANNEL_DIR', None)
        else:
            os.environ['COD_REAL_CHANNEL_DIR'] = old_real
        shutil.rmtree(str(OUT), ignore_errors=True)


if __name__ == '__main__':
    main()
