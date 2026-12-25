"""COD HQ F8 render-buffer overlay.

Runs alongside the live capture host.  F8 opens/closes the three-mode panel
described in docs/f8/README.md.  The panel projects live session channels over
the game client area; the centre of the overview and the area behind the rail
stay transparent, so the running game keeps its real resolution, size and
position.
"""
import argparse
import ctypes
import subprocess
import sys
import time
from pathlib import Path

import cod_f8
import cod_live_host
import watchdog as guard
from studio_preview.cod import CodFeed

ROOT = Path(__file__).resolve().parent
user32 = ctypes.windll.user32

VK_F8 = 0x77
VK_1, VK_2, VK_3 = 0x31, 0x32, 0x33
VK_G, VK_B, VK_L, VK_M = 0x47, 0x42, 0x4C, 0x4D
VK_LEFT, VK_RIGHT, VK_ESCAPE = 0x25, 0x27, 0x1B
VK_CHECK = {'alt': 0x12, 'ctrl': 0x11, 'shift': 0x10}


def _log(msg):
    print('[F8] %s %s' % (time.strftime('%H:%M:%S'), msg), flush=True)


def _down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _key_state(vk):
    """Return (currently held, pressed since the previous call)."""
    state = user32.GetAsyncKeyState(vk)
    return bool(state & 0x8000), bool(state & 0x0001)


def main():
    ap = argparse.ArgumentParser(description='COD HQ F8 render-buffer panel (F8 toggles).')
    ap.add_argument('--host', action='store_true', help='also run the external capture host')
    ap.add_argument('--fps', type=float, default=4.0, help='capture host fps with --host')
    ap.add_argument('--hidden', action='store_true', help='start hidden; F8 opens the overview')
    ap.add_argument('--check-key', choices=('alt', 'ctrl', 'shift'), default='alt')
    args = ap.parse_args()

    guard.check_locks()
    host = None
    if args.host:
        host = subprocess.Popen([sys.executable, str(ROOT / 'cod_live_host.py'),
                                 '--fps', str(args.fps)])
    feed = CodFeed()
    controller = cod_f8.Controller(cod_f8.F8State(visible=not args.hidden),
                                   check_key=args.check_key)
    try:
        overlay = cod_f8.Overlay(controller, visible=False)
    except Exception as exc:
        _log('window creation failed: %s' % exc)
        if host:
            host.terminate()
        feed.close()
        return 1
    overlay.set_click_handler(lambda x, y: _click(controller, overlay, x, y))
    _log('ready; F8 toggles; hotkey=%s; check=%s' %
         ('registered' if overlay.hotkey_registered else 'polling', args.check_key))

    pixels = None
    number = 0
    state_key = None
    last_geometry = None
    last_log_key = None
    last_visible = False
    reassert_at = 0.0
    last_game = 0.0
    dirty = True
    cache = {}
    last_keys = {}
    keys = {
        '1': VK_1, '2': VK_2, '3': VK_3,
        'g': VK_G, 'b': VK_B, 'l': VK_L, 'm': VK_M,
        'left': VK_LEFT, 'right': VK_RIGHT,
        'escape': VK_ESCAPE,
    }
    key_order = list(keys.items())

    def handle_key(name):
        nonlocal dirty, state_key
        if controller.handle_key(name):
            dirty = True
            state_key = None
            _log('key %s -> visible=%s mode=%s channel=%s group=%s expanded=%s' %
                 (name, controller.state.visible, controller.state.mode,
                  controller.state.channel, controller.state.group, controller.state.expanded))

    def _click(ctrl, ov, x, y):
        nonlocal dirty, state_key
        kind = ctrl.handle_click(x, y)
        if kind:
            dirty = True
            state_key = None
            _log('click %s at %d,%d -> visible=%s mode=%s channel=%s group=%s expanded=%s' %
                 (kind, x, y, ctrl.state.visible, ctrl.state.mode,
                  ctrl.state.channel, ctrl.state.group, ctrl.state.expanded))

    try:
        while True:
            overlay.pump()
            if overlay.consume_hotkeys():
                handle_key('f8')

            win = cod_live_host.find_cod_window()
            if win is None:
                overlay.hide()
                last_visible = False
                if time.time() - last_game > 1.0:
                    _log('waiting for COD HQ window')
                last_game = time.time()
                time.sleep(0.05)
                continue

            last_game = time.time()
            game_hwnd = win[0]
            area = cod_f8.client_area(game_hwnd)
            if area is None:
                overlay.hide()
                last_visible = False
                time.sleep(0.05)
                continue
            cx, cy, cw, ch = area
            foreground = user32.GetForegroundWindow() == game_hwnd

            if foreground:
                if not overlay.hotkey_registered:
                    for name, vk in (('f8', VK_F8),) + tuple(key_order):
                        held, latched = _key_state(vk)
                        if (latched or (held and not last_keys.get(name))) and name != 'f8':
                            handle_key(name)
                        elif latched or (held and not last_keys.get(name)):
                            handle_key('f8')
                        last_keys[name] = held
                elif controller.state.visible:
                    for name, vk in key_order:
                        held, latched = _key_state(vk)
                        if latched or (held and not last_keys.get(name)):
                            handle_key(name)
                        last_keys[name] = held
            else:
                # consume pending press latches so keys pressed outside the
                # game do not fire when focus returns
                for _, vk in (('f8', VK_F8),) + tuple(key_order):
                    _key_state(vk)
                last_keys = {}

            # check key enables mouse interaction only while the panel is up
            check_down = _down(VK_CHECK[args.check_key]) if foreground else False
            overlay.set_interactive(bool(controller.state.visible and foreground and check_down))

            row = feed.read()
            if row:
                number, pixels, _ = row
                dirty = True
            status = feed.status_only()
            if status.get('pixel_fresh') and status.get('client_fresh'):
                number = status.get('client_frame', number)

            fresh = cod_f8._fresh(status)
            wanted = bool(controller.state.visible and foreground)
            geometry = (cx, cy, cw, ch)
            if geometry != last_geometry:
                last_geometry = geometry
                dirty = True
            st = (status.get('pixel_fresh'), status.get('client_fresh'), status.get('frozen'),
                  status.get('client_frame'), status.get('age_ms'))
            if st != state_key:
                state_key = st
                dirty = True

            if wanted and dirty:
                image, hits = cod_f8.compose(
                    controller.state, cw, ch,
                    pixels if (fresh and pixels is not None) else None,
                    status, number, cache=cache)
                controller.hits = hits
                overlay.set_image(image, cx, cy)
                overlay.show()
            elif wanted and not overlay.visible:
                overlay.show()

            if wanted and overlay.visible and time.time() >= reassert_at:
                overlay.reassert_topmost()
                reassert_at = time.time() + 1.0

            if wanted:
                if dirty:
                    dirty = False
                if not last_visible or last_log_key != (geometry, controller.state.mode,
                                                        controller.state.channel, number):
                    last_log_key = (geometry, controller.state.mode, controller.state.channel, number)
                    last_visible = True
                    _log('showing %dx%d at %d,%d mode=%s channel=%s group=%s frame=%d fresh=%s' %
                         (cw, ch, cx, cy, controller.state.mode, controller.state.channel,
                          controller.state.group, number, fresh))
            else:
                if overlay.visible:
                    overlay.hide()
                if last_visible:
                    _log('hidden (%s)' %
                         ('disabled' if not controller.state.visible else 'game not foreground'))
                last_visible = False
                dirty = True  # compose fresh content before the next show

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
