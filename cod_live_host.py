"""External COD HQ live capture host.

Reads the game window through the desktop compositor (GDI grab) and publishes
480x272 RGBA frames into Local\\COD_HQLiveV1. No hooks or D3D calls are made in
the game process by this host; the game proxy publishes the client Present
counter into the same section.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import os
import sys
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from studio_preview.cod import (CodFeed, CodPublisher, W, H, FRAME_BYTES, FLAG_FROZEN)
from studio_preview import live_channels
import watchdog as guard

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'output' / 'cod_hq_live'

user32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()
_PROC_NAMES = {}
gdi32.CreateCompatibleDC.restype = wintypes.HANDLE
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleBitmap.restype = wintypes.HANDLE
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = wintypes.HANDLE
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HANDLE, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
user32.GetWindowDC.restype = wintypes.HDC
user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
GWL_TEXT = 0


class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


def virtual_origin():
    return user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)


def _proc_name(pid):
    if pid in _PROC_NAMES:
        return _PROC_NAMES[pid]
    name = ''
    h = k32.OpenProcess(0x1000, False, pid)
    if h:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            name = buf.value.replace('/', '\\').rsplit('\\', 1)[-1].lower()
        k32.CloseHandle(h)
    _PROC_NAMES[pid] = name
    return name


TARGET_PROCS = (
    'deltaforceclient-win64-shipping.exe',
    'bhdclient-win64-shipping.exe',
    'cod.exe',
    'sp26-cod.exe',
)


def _allowed_procs():
    env = os.environ.get('F8_TARGET_EXES', '').strip()
    if env:
        return tuple(p.strip().lower() for p in env.split(',') if p.strip())
    return TARGET_PROCS


def find_cod_window():
    """Largest visible top-level window owned by target game (Delta Force / BHD / COD HQ)."""
    found = []
    allowed = _allowed_procs()
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        r = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return True
        w = r.right - r.left
        h = r.bottom - r.top
        if w < 640 or h < 360:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if _proc_name(pid.value) not in allowed:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        found.append((w * h, hwnd, buf.value.replace('\u200b', ''), (r.left, r.top, r.right, r.bottom)))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    if not found:
        return None
    found.sort(reverse=True)
    return found[0][1:]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG), ('biHeight', wintypes.LONG),
                ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
                ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD), ('biClrImportant', wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', wintypes.DWORD * 3)]


def grab_window(hwnd, rect):
    """Capture the window's own surface (PW_RENDERFULLCONTENT, flag 2) so
    overlapping windows and the taskbar are not included. Returns
    (480x272 RGBA, (w,h), full PIL image)."""
    l, t, r, b = rect
    w, h = r - l, b - t
    if w < 64 or h < 64:
        return None, (0, 0), None
    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(mdc, bmp)
    ok = user32.PrintWindow(hwnd, mdc, 2)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
    gdi32.SelectObject(mdc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, hdc)
    if ok:
        im = Image.frombuffer('RGBA', (w, h), buf, 'raw', 'BGRA', 0, 1)
        # a failed capture can come back black for flip-model D3D12 windows
        if im.convert('L').resize((32, 18)).getextrema()[1] > 0:
            return im.convert('RGB').resize((W, H), Image.Resampling.BOX).convert('RGBA'), (w, h), im
    return None, (0, 0), None


class ChannelWorker:
    """Derive the 23 live channels off the capture thread (latest frame wins)."""

    def __init__(self):
        self._cond = threading.Condition()
        self._latest = None
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def submit(self, data, prev, serial, client_frame, pixel_frame):
        with self._cond:
            self._latest = (data, prev, serial, client_frame, pixel_frame)
            self._cond.notify()

    def stop(self):
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self._thread.join(timeout=3)

    def _run(self):
        while True:
            with self._cond:
                while self._latest is None and not self._stop:
                    self._cond.wait(0.5)
                if self._stop:
                    return
                job = self._latest
                self._latest = None
            data, prev, serial, client_frame, pixel_frame = job
            live_channels.derive_and_write(data, prev, serial, client_frame, pixel_frame, frame=pixel_frame)


class FreezeDetector:
    """Two consecutive identical captured frames = frozen experiment.

    The host stops publishing new pixels and sets the frozen flag in the shared
    header; a later changed frame clears it. This catches a process that keeps
    presenting while its window surface never changes.
    """

    def __init__(self):
        self.prev = None
        self.streak = 0
        self.frozen = False

    def update(self, data):
        digest = hashlib.blake2b(data, digest_size=16).digest()
        if self.prev is not None and digest == self.prev:
            self.streak += 1
        else:
            self.streak = 0
        self.prev = digest
        self.frozen = self.streak >= 1
        return self.frozen


def synthetic_frame(n):
    im = Image.new('RGBA', (W, H))
    px = im.load()
    for y in range(H):
        for x in range(W):
            px[x, y] = ((x * 255 // W + n * 7) & 255, (y * 255 // H + n * 3) & 255, (n * 11) & 255, 255)
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype('C:/Windows/Fonts/msyhbd.ttc', 28)
    except OSError:
        font = None
    d.rectangle((20, 20, 340, 90), fill=(8, 16, 22, 235))
    d.text((32, 34), 'COD HOST SYNTH #%d' % n, font=font, fill=(255, 240, 90, 255))
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fps', type=float, default=5.0)
    ap.add_argument('--duration', type=float, default=0.0, help='seconds; 0 = until interrupted')
    ap.add_argument('--frames', type=int, default=0, help='stop after N published frames')
    ap.add_argument('--synthetic', action='store_true', help='publish generated frames (UI tests)')
    ap.add_argument('--dump', default='', help='write the last captured frame here')
    ap.add_argument('--dump-full', default='', help='write one full-resolution PrintWindow capture here')
    ap.add_argument('--no-derive', action='store_true', help='publish final image only (no live derived channels)')
    ap.add_argument('--light', action='store_true', help='lightweight window heartbeat only (no PrintWindow DWM grab or 23-BMP derivation)')
    a = ap.parse_args()
    if a.light:
        a.no_derive = True

    guard.check_locks()
    singleton_tok = None
    if not a.synthetic and not a.frames and not a.duration:
        import process_singleton
        singleton_tok = process_singleton.claim_singleton('host', 'cod_live_host.py')
    last_singleton_chk = 0.0
    OUT.mkdir(parents=True, exist_ok=True)
    pub = CodPublisher()
    for attempt in range(300):
        try:
            pub.open()
            break
        except OSError as exc:
            if attempt == 299:
                raise
            if attempt in (0, 150):
                print('host waiting for shared section: %s' % exc, flush=True)
            time.sleep(0.2)
    feed = CodFeed()
    start = time.time()
    interval = 1.0 / max(0.5, a.fps)
    published = 0
    n = 0
    last_log = 0.0
    dump_every = 0
    full_saved = False
    win = None
    detector = FreezeDetector()
    frozen = False
    prev_data = None
    publish_seq = 0
    last_fnum = 0
    worker = None
    if not a.no_derive:
        worker = ChannelWorker()
        worker.start()
    while True:
        now = time.time()
        if singleton_tok and now - last_singleton_chk >= 1.0:
            last_singleton_chk = now
            import process_singleton
            if not process_singleton.still_singleton('host', singleton_tok):
                print('host superseded by newer instance; exiting', flush=True)
                break
        if a.duration and now - start >= a.duration:
            break
        pub.heartbeat()
        if a.synthetic:
            n += 1
            frame = synthetic_frame(n)
            data = frame.tobytes()
            publish_seq += 1
            pub.publish(data, W, H, fmt=0, client_frame=n, pixel_frame=n)
            published += 1
            if worker is not None:
                worker.submit(data, prev_data, publish_seq, n, n)
                prev_data = data
            if a.dump and published % 5 == 0:
                frame.save(a.dump)
        else:
            win = find_cod_window()
            if win:
                hwnd, title, rect = win
                if a.light:
                    pub.set_flags(0)
                else:
                    frame, src, full = grab_window(hwnd, rect)
                    if frame is not None:
                        cap_st = feed.status_only()
                        cap_frame = cap_st['client_frame'] if cap_st.get('client_fresh') else 0
                        data = frame.tobytes()
                        if detector.update(data):
                            if not frozen:
                                frozen = True
                                pub.set_flags(FLAG_FROZEN)
                                print('host frozen: two consecutive identical frames at client_frame=%s' % cap_frame,
                                      flush=True)
                        else:
                            if frozen:
                                frozen = False
                                pub.set_flags(0)
                                print('host recovered: frame changed at client_frame=%s' % cap_frame, flush=True)
                            publish_seq += 1
                            fnum = cap_frame if cap_frame > last_fnum else last_fnum + 1
                            last_fnum = fnum
                            pub.publish(data, src[0], src[1], fmt=0,
                                        client_frame=fnum, pixel_frame=fnum, flags=0)
                            published += 1
                            if worker is not None:
                                worker.submit(data, prev_data, publish_seq, fnum, fnum)
                                prev_data = data
                            dump_every += 1
                            if a.dump and dump_every >= max(1, int(a.fps)):
                                dump_every = 0
                                frame.save(a.dump)
                            if a.dump_full and not full_saved and full is not None:
                                full_saved = True
                                full.convert('RGB').save(a.dump_full)
                                print('host saved full capture %s %dx%d' % (a.dump_full, src[0], src[1]), flush=True)
        s = feed.status_only()
        if now - last_log >= 2.0 and (a.synthetic or win is not None or published):
            last_log = now
            win_txt = '-' if a.synthetic else ('found' if win else 'none')
            print('host window=%s published=%d frozen=%s client_frame=%s pixel_fresh=%s client_fresh=%s age=%s' % (
                win_txt, published, s.get('frozen', False), s['client_frame'], s['pixel_fresh'],
                s['client_fresh'], s['age_ms']), flush=True)
        if a.frames and published >= a.frames:
            break
        time.sleep(max(0.0, interval - (time.time() - now)))
    if worker is not None:
        worker.stop()
    feed.close()
    pub.close()
    print('host stopped frames=%d' % published, flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
