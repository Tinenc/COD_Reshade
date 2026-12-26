#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""COD HQ D3D crash watchdog -- MANDATORY around injected-DLL / GPU work.

Rebuilt for COD HQ (Steam build 26884249) after the previous file was replaced
by an unrelated FH6 watchdog.  The contract is the one in
11_ReShade逆向工作流与Watchdog搭建_对外参考.md:

  * Locks live in output/: D3D_EXPERIMENT_NOGO.lock, WATCHDOG_ABORT.flag,
    WATCHDOG_STOP.flag.
  * On a death signal (unexpected exit, crash dialog, hung window x3,
    unresponsive pump x5, timeout) write ABORT + NOGO synchronously BEFORE
    touching the process.
  * Managed offline hosts may be terminated after path check; COD game
    targets (hq / sp26) are observe-only and are NEVER terminated.
  * No auto-relaunch.  NOGO is cleared only by `reset --confirm-healthy`.
  * check_locks() is the brake used by every live launcher.
"""
import ctypes
import json
import msvcrt
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'output'
ABORT = 'WATCHDOG_ABORT.flag'
STOP = 'WATCHDOG_STOP.flag'
NOGO = 'D3D_EXPERIMENT_NOGO.lock'
LOG = OUT / 'watchdog.log'

LAB = ROOT / 'lab' / 'MeshLabLocal.exe'
REPLAY = ROOT / 'build' / 'ReplayLocal.exe'
HQ_DIR = Path(r'C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ')
DF_DIR = Path(r'F:\WeGameApps\rail_apps\DeltaForce(2001918)\DeltaForce\Binaries\Win64')
BHD_DIR = Path(r'F:\WeGameApps\rail_apps\DeltaForce(2001918)\BlackHawkDown\BHD\Binaries\Win64')

GAME_LABELS = {'hq', 'sp26', 'df', 'bhd'}

TARGETS = {
    'replay': dict(exe=REPLAY, title='', reporters=[], errors=[], **{'class': 'ReplayLocal'}),
    'lab': dict(exe=LAB, title='Mesh Lab', reporters=[], errors=['mesh lab failure'],
                **{'class': 'LocalMeshWindow'}),
    'df': dict(exe=DF_DIR / 'DeltaForceClient-Win64-Shipping.exe', title='', class_='',
               reporters=['CrashReportClient.exe', 'bugreport.exe'],
               errors=['fatal error', 'unreal engine crash', 'ue4-deltaforce', 'directx error',
                       '0x887a0005', 'device_removed', 'dxgi_error_device_hung', 'gpu crashed']),
    'bhd': dict(exe=BHD_DIR / 'BHDClient-Win64-Shipping.exe', title='', class_='',
                reporters=['CrashReportClient.exe'],
                errors=['fatal error', 'unreal engine crash', 'directx error',
                        '0x887a0005', 'device_removed', 'dxgi_error_device_hung', 'gpu crashed']),
    'hq': dict(exe=HQ_DIR / 'cod.exe', title='', class_='', reporters=[
        'codCrashHandler.exe', 'bootstrapperCrashHandler.exe'],
        errors=['call of duty crash', '使命召唤错误', 'directx 错误', 'directx error',
                '0x887a0005', 'device_removed', 'unexpected error']),
    'sp26': dict(exe=HQ_DIR / 'sp26' / 'sp26-cod.exe', title='', reporters=['codCrashHandler.exe'],
                 errors=['call of duty crash', '使命召唤错误', 'directx 错误', 'directx error',
                         '0x887a0005', 'device_removed', 'unexpected error']),
    # TARGETS['hq'/'sp26'] use 'class' as a dict key for compatibility with old call sites.
    'studio': dict(exe=ROOT / 'studio' / 'Studio.exe', title='Material Studio', reporters=[],
                   errors=['fatal error'], **{'class': 'LocalBufferWindow'}),
}

MANAGED = {'lab': LAB, 'replay': REPLAY}

# ---------------------------------------------------------------------------
# Win32
# ---------------------------------------------------------------------------
u32 = ctypes.WinDLL('user32', use_last_error=True)
k32 = ctypes.WinDLL('kernel32', use_last_error=True)

EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
u32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
u32.EnumWindows.restype = wintypes.BOOL
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.IsWindowVisible.argtypes = [wintypes.HWND]
u32.IsWindowVisible.restype = wintypes.BOOL
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u32.IsHungAppWindow.argtypes = [wintypes.HWND]
u32.IsHungAppWindow.restype = wintypes.BOOL
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.PostMessageW.restype = wintypes.BOOL
u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                    wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                    ctypes.POINTER(ctypes.c_size_t)]
u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateProcess.restype = wintypes.BOOL
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                           wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
k32.GetTickCount64.restype = ctypes.c_ulonglong

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
WAIT_TIMEOUT = 258
WAIT_OBJECT_0 = 0
WM_NULL = 0x0000
WM_CLOSE = 0x0010
SMTO_ABORTIFHUNG = 0x0002
SAFE_PROCS = {'explorer.exe', 'dwm.exe', 'winlogon.exe', 'csrss.exe', 'services.exe',
              'lsass.exe', 'sihost.exe', 'shellhost.exe', 'applicationframehost.exe',
              'textinputhost.exe'}

_EXCLUSIVE_HELD = False
_EXCLUSIVE_FILE = None


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _write(path, payload):
    """Synchronous JSON write: locks must be on disk before any kill attempt."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save(path, payload):
    _write(path, payload)


def note(msg):
    line = '%s  %s\n' % (time.strftime('%Y-%m-%dT%H:%M:%S'), msg)
    try:
        log = Path(OUT) / 'watchdog.log'
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, 'a', encoding='utf8') as f:
            f.write(line)
    except OSError:
        pass
    print(line.rstrip(), flush=True)


def target(label):
    return Path(TARGETS[label]['exe'])


def path_of(label):
    if label in MANAGED:
        return Path(MANAGED[label])
    return target(label)


# ---------------------------------------------------------------------------
# Process / window inspection
# ---------------------------------------------------------------------------
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', wintypes.LONG),
                ('dwFlags', wintypes.DWORD), ('szExeFile', wintypes.WCHAR * 260)]


k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
k32.Process32FirstW.restype = wintypes.BOOL
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
k32.Process32NextW.restype = wintypes.BOOL
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _process_path_handle(h):
    buf = ctypes.create_unicode_buffer(1024)
    size = wintypes.DWORD(1024)
    if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
        return ''
    return buf.value


def process_path(pid):
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ''
    try:
        return _process_path_handle(h)
    finally:
        k32.CloseHandle(h)


def proc_name(path):
    return str(path).replace('/', '\\').rsplit('\\', 1)[-1].lower()


def _pid_paths():
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == INVALID_HANDLE_VALUE:
        return {}
    out = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            p = process_path(entry.th32ProcessID)
            if p:
                out[int(entry.th32ProcessID)] = p
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def find(paths):
    """Return the set of given paths that are currently running."""
    wanted = {_norm(p): Path(p) for p in paths}
    hits = set()
    for pid, path in _pid_paths().items():
        key = _norm(path)
        if key in wanted:
            hits.add(wanted[key])
    return hits


def wait(h, timeout=0):
    """WaitForSingleObject result: 0 = exited, 258 = still running."""
    if not h:
        return WAIT_OBJECT_0
    return int(k32.WaitForSingleObject(h, int(timeout)))


def terminate(h, code=1):
    if not h:
        return False
    return bool(k32.TerminateProcess(h, int(code)))


def _exit_code(h):
    code = wintypes.DWORD(0)
    if h and k32.GetExitCodeProcess(h, ctypes.byref(code)):
        return int(code.value)
    return None


def _hwnd_int(hwnd):
    if isinstance(hwnd, int):
        return hwnd
    try:
        return int(ctypes.cast(hwnd, ctypes.c_void_p).value or 0)
    except Exception:
        return 0


def windows():
    out = []

    def cb(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        t = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, t, 512)
        c = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, c, 256)
        out.append({'hwnd': _hwnd_int(hwnd), 'pid': int(pid.value),
                    'title': t.value, 'class': c.value})
        return True

    u32.EnumWindows(EnumProc(cb), 0)
    return out


def windows_for_pid(pid):
    return [w for w in windows() if w['pid'] == int(pid)]


_ERROR_WORDS = ('crash', 'error', 'fatal', 'directx', 'device_removed', '0x887a0005',
                '使命召唤错误', '崩溃', '错误', '意外错误')


def _is_dialog(w):
    title = w.get('title', '').lower()
    return any(k in title for k in _ERROR_WORDS)


def target_dialogs(label, pid=None):
    """Visible error dialogs owned by the target or its crash reporter."""
    info = TARGETS.get(label, {})
    errors = [e.lower() for e in info.get('errors', [])]
    reporters = {r.lower() for r in info.get('reporters', [])}
    paths = _pid_paths()
    hits = []
    for w in windows():
        own = (pid is not None and w['pid'] == int(pid))
        pname = proc_name(paths.get(w['pid'], ''))
        rep = pname in reporters
        if not (own or rep):
            continue
        low = w.get('title', '').lower()
        if (rep and w.get('class') == '#32770') or any(e in low for e in errors):
            hits.append(w.get('title') or '%s dialog' % (pname or 'error'))
    return hits


def all_crash_dialogs():
    paths = _pid_paths()
    hits = []
    for w in windows():
        pname = proc_name(paths.get(w['pid'], ''))
        if pname in SAFE_PROCS:
            continue
        if _is_dialog(w):
            hits.append((w['hwnd'], w['pid'], w.get('class', ''), w.get('title', '')))
    return hits


def cleanup_dialogs(tag='cleanup'):
    """Close experiment-host error boxes; never touch COD or its crash reporters."""
    game_procs = {'cod.exe', 'sp26-cod.exe', 'codcrashhandler.exe', 'bootstrappercrashhandler.exe'}
    paths = _pid_paths()
    boxes = []
    for w in windows():
        pname = proc_name(paths.get(w['pid'], ''))
        if pname in SAFE_PROCS or pname in game_procs:
            continue
        if _is_dialog(w):
            boxes.append(w)
    if not boxes:
        note('%s: no experiment-host error dialogs present' % tag)
        return []
    note('%s: closing %d experiment-host dialog(s)' % (tag, len(boxes)))
    for w in boxes:
        u32.PostMessageW(wintypes.HWND(w['hwnd']), WM_CLOSE, 0, 0)
    left = []
    for _ in range(3):
        time.sleep(0.5)
        left = [w for w in windows() if _is_dialog(w) and
                proc_name(paths.get(w['pid'], '')) not in SAFE_PROCS | game_procs]
        if not left:
            note('%s: all experiment-host dialogs gone' % tag)
            return []
    note('%s WARNING: %d dialog(s) still present' % (tag, len(left)))
    return left


def hung(hwnd):
    return bool(u32.IsHungAppWindow(wintypes.HWND(int(hwnd))))


def send(hwnd):
    res = ctypes.c_size_t(0)
    ok = u32.SendMessageTimeoutW(wintypes.HWND(int(hwnd)), WM_NULL, 0, 0,
                                 SMTO_ABORTIFHUNG, 300, ctypes.byref(res))
    return bool(ok)


class Health:
    """Exact thresholds from the reference doc: hung x3, pump x5, dialog x1."""

    def __init__(self):
        self.hung_count = 0
        self.pump_count = 0

    def poll(self, windows, dialogs):
        if dialogs:
            return 'crash dialog %r' % (dialogs[0],)
        if not windows:
            self.hung_count = 0
            self.pump_count = 0
            return None
        any_hung = False
        for w in windows:
            hwnd = w.get('hwnd', 0)
            if hwnd and hung(hwnd):
                any_hung = True
        if any_hung:
            self.hung_count += 1
            if self.hung_count >= 3:
                return 'hung window x3'
        else:
            self.hung_count = 0
        no_pump = False
        for w in windows:
            hwnd = w.get('hwnd', 0)
            if hwnd and not send(hwnd):
                no_pump = True
        if no_pump:
            self.pump_count += 1
            if self.pump_count >= 5:
                return 'unresponsive message pump x5'
        else:
            self.pump_count = 0
        return None


# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------
def check_locks():
    bad = []
    for name in (NOGO, ABORT, STOP):
        p = Path(OUT) / name
        if p.exists():
            try:
                body = p.read_text(encoding='utf8').strip()
            except OSError:
                body = ''
            bad.append('%s %s' % (name, body[:300]))
    if bad:
        raise RuntimeError('lock present: ' + ' | '.join(bad))


@contextmanager
def exclusive():
    """One live experiment at a time, across processes (output/guard.mutex)."""
    global _EXCLUSIVE_HELD, _EXCLUSIVE_FILE
    if _EXCLUSIVE_HELD:
        raise RuntimeError('guard mutex already held by this process')
    out = Path(OUT)
    out.mkdir(parents=True, exist_ok=True)
    lock = out / 'guard.mutex'
    f = None
    try:
        f = open(lock, 'r+b') if lock.exists() else open(lock, 'w+b')
        f.seek(0, os.SEEK_END)
        if f.tell() == 0:
            f.write(b'\0')
            f.flush()
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('another guarded experiment is already running (%s)' % lock)
        _EXCLUSIVE_HELD = True
        _EXCLUSIVE_FILE = f
        yield
    finally:
        if _EXCLUSIVE_HELD and f is not None:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            try:
                f.close()
            except OSError:
                pass
        _EXCLUSIVE_HELD = False
        _EXCLUSIVE_FILE = None


def reset(confirm_healthy=False):
    if _EXCLUSIVE_HELD:
        raise RuntimeError('reset refused while the guard mutex is held')
    with exclusive():
        out = Path(OUT)
        for name in (ABORT, STOP):
            (out / name).unlink(missing_ok=True)
        if confirm_healthy:
            (out / NOGO).unlink(missing_ok=True)
        note('manual reset, NOGO present=%s' % (out / NOGO).exists())


# ---------------------------------------------------------------------------
# Trip / monitor
# ---------------------------------------------------------------------------
def trip(label, pid, reason, dialogs_left=0):
    """Persist locks FIRST, then terminate only a path-verified managed host."""
    payload = {
        'label': label,
        'pid': int(pid) if pid else None,
        'reason': reason,
        'dialogs_left': int(dialogs_left),
        'time': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'path': str(path_of(label)) if label in TARGETS or label in MANAGED else '',
        'note': 'Watchdog stop; GPU/driver status is unverified. Check the System event '
                'log for a matching display driver incident. A process exit alone is not '
                'evidence of TDR. Do NOT relaunch until a human verifies desktop health '
                'and runs reset --confirm-healthy.',
    }
    save(Path(OUT) / NOGO, payload)
    save(Path(OUT) / ABORT, payload)
    note('ABORT + NOGO %s pid=%s: %s' % (label, pid, reason))

    if label in GAME_LABELS:
        note('game target %s is observe-only; not terminating' % label)
        return True

    try:
        target_path = path_of(label)
    except KeyError:
        target_path = None

    h = None
    allowed = False
    if pid:
        h = k32.OpenProcess(SYNCHRONIZE | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION,
                            False, int(pid))
    if h:
        actual = _process_path_handle(h)
        if target_path and actual and _norm(actual) != _norm(target_path):
            note('refuse terminate %s pid=%s: path %s != %s' % (label, pid, actual, target_path))
            k32.CloseHandle(h)
            return False
        allowed = True
    else:
        # Process may already be gone (or unit-test fixture). Only call terminate
        # for a managed target; a null handle makes the real call a no-op.
        allowed = label in MANAGED or (target_path is not None and _norm(target_path).startswith(_norm(ROOT)))

    if allowed:
        terminate(h, 1)
        for _ in range(50):
            if wait(h, 0) != WAIT_TIMEOUT:
                break
            time.sleep(0.1)
        if h:
            k32.CloseHandle(h)
    return allowed


def monitor(label, pid, max_seconds, managed, proc=None, ready=None):
    """Watch one target. Managed hosts can be terminated after path check; COD
    game targets are observe-only."""
    if label in GAME_LABELS and managed:
        raise RuntimeError('%s is observe-only; managed termination is refused' % label)
    if label not in TARGETS and label not in MANAGED:
        raise RuntimeError('unknown target %s' % label)
    target_path = path_of(label)
    actual = process_path(pid)
    if not actual or _norm(actual) != _norm(target_path):
        raise RuntimeError('pid %s is %r, expected %s' % (pid, actual, target_path))

    h = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION |
                        (PROCESS_TERMINATE if managed and label not in GAME_LABELS else 0),
                        False, int(pid))
    if not h:
        raise RuntimeError('cannot open target pid %s' % pid)

    note('armed %s pid=%s limit=%ss terminate=%s' % (label, pid, max_seconds,
                                                     managed and label not in GAME_LABELS))
    if ready is not None:
        try:
            ready()
        except Exception:
            pass

    health = Health()
    t0 = time.time()
    try:
        while True:
            if (Path(OUT) / STOP).exists():
                note('STOP requested; watchdog exiting cleanly')
                if managed and label not in GAME_LABELS:
                    terminate(h, 1)
                    for _ in range(50):
                        if wait(h, 0) != WAIT_TIMEOUT:
                            break
                        time.sleep(0.1)
                return 0
            if wait(h, 0) == WAIT_OBJECT_0:
                code = _exit_code(h)
                if code == 0:
                    note('%s finished, result=0' % label)
                    return 0
                trip(label, pid, 'unexpected exit code %s' % code, 0)
                return 1
            wins = windows_for_pid(pid)
            dialogs = target_dialogs(label, pid)
            reason = health.poll(wins, dialogs)
            if reason:
                trip(label, pid, reason, len(dialogs))
                return 1
            if time.time() - t0 > max_seconds:
                trip(label, pid, 'wall-clock cap %ss reached' % max_seconds, len(dialogs))
                return 1
            time.sleep(1.0)
    finally:
        k32.CloseHandle(h)


# Fix the class key name for HQ/SP26 (dict literal above uses class_ to avoid keyword).
for _label in ('hq', 'sp26'):
    TARGETS[_label]['class'] = TARGETS[_label].pop('class_', '')


def main():
    a = sys.argv[1:]
    cmd = a[0] if a else 'status'
    if cmd == 'stop':
        save(Path(OUT) / STOP, {'time': time.strftime('%Y-%m-%dT%H:%M:%S'), 'reason': 'manual stop'})
        print('stop flag written')
        return 0
    if cmd == 'reset':
        reset('--confirm-healthy' in a)
        print('reset done; NOGO=%s' % (Path(OUT) / NOGO).exists())
        return 0
    if cmd == 'cleanup':
        left = cleanup_dialogs('manual cleanup')
        print(json.dumps({'dialogs_left': len(left)}))
        return 1 if left else 0
    if cmd == 'status':
        out = Path(OUT)
        print(json.dumps({
            'abort': (out / ABORT).exists(),
            'abort_reason': (out / ABORT).read_text(encoding='utf8') if (out / ABORT).exists() else None,
            'nogo': (out / NOGO).exists(),
            'nogo_reason': (out / NOGO).read_text(encoding='utf8') if (out / NOGO).exists() else None,
            'stop_pending': (out / STOP).exists(),
            'crash_dialogs': len(all_crash_dialogs()),
        }, ensure_ascii=False))
        return 0
    print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
