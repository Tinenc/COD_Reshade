"""System-wide single-instance takeover and orphan cleanup for COD HQ F8 stack."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parent
LOCK_DIR = Path(os.environ.get('COD_F8_LOCK_DIR') or (ROOT / 'output' / 'cod_hq_live' / 'locks'))

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001

_k32 = ctypes.windll.kernel32


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wintypes.DWORD),
        ('cntUsage', wintypes.DWORD),
        ('th32ProcessID', wintypes.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),
        ('th32ModuleID', wintypes.DWORD),
        ('cntThreads', wintypes.DWORD),
        ('th32ParentProcessID', wintypes.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', wintypes.DWORD),
        ('szExeFile', wintypes.WCHAR * 260),
    ]


def get_parent_pid(pid=None):
    """Return parent PID via Win32 Toolhelp snapshot (0 if unknown)."""
    if pid is None:
        pid = os.getpid()
    snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value or not snap:
        return 0
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            if pe.th32ProcessID == pid:
                return int(pe.th32ParentProcessID)
            ok = _k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        _k32.CloseHandle(snap)
    return 0


def _terminate_pid(pid):
    h = _k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not h:
        return False
    try:
        return bool(_k32.TerminateProcess(h, 1))
    finally:
        _k32.CloseHandle(h)


def kill_matching_scripts(script_names, extra_exclude_pids=()):
    """Terminate all running Python processes whose CommandLine contains any script name."""
    names = [str(s).lower() for s in script_names if s]
    if not names:
        return []
    exclude = {os.getpid(), get_parent_pid(os.getpid())}
    for p in extra_exclude_pids:
        if p:
            exclude.add(int(p))

    killed = []
    # 1. Query python/pythonw processes once via PowerShell CIM
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -match '^pythonw?\\.exe$' } | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    creation = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    try:
        raw = subprocess.check_output(
            ['powershell', '-NoProfile', '-Command', ps_cmd],
            text=True, encoding='utf-8', errors='replace',
            creationflags=creation, timeout=8,
        ).strip()
        if raw:
            rows = json.loads(raw)
            if isinstance(rows, dict):
                rows = [rows]
            for row in rows:
                pid = int(row.get('ProcessId') or 0)
                if pid <= 0 or pid in exclude:
                    continue
                cmd = (row.get('CommandLine') or '').lower()
                if any(name in cmd for name in names):
                    if _terminate_pid(pid):
                        killed.append(pid)
    except Exception:
        pass

    # 2. Check lock files for any role PID matching requested scripts
    role_map = {
        'live_buffers_worker.py': 'worker',
        'cod_live_host.py': 'host',
        'cod_overlay.py': 'overlay',
        'f8_launcher_gui.py': 'launcher',
    }
    if LOCK_DIR.is_dir():
        for name in names:
            role = role_map.get(name)
            if not role:
                continue
            lf = LOCK_DIR / f'{role}.pid'
            if not lf.is_file():
                continue
            try:
                txt = lf.read_text(encoding='utf-8').strip()
                pid = int(txt.split(':', 1)[0])
                if pid > 0 and pid not in exclude and pid not in killed:
                    _terminate_pid(pid)
                    killed.append(pid)
            except Exception:
                pass
    return killed


def claim_singleton(role, script_name):
    """Kill existing instances for script_name and claim the role lock file."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    kill_matching_scripts([script_name])
    token = f'{os.getpid()}:{time.time_ns()}'
    lf = LOCK_DIR / f'{role}.pid'
    tmp = lf.with_suffix('.tmp')
    tmp.write_text(token, encoding='utf-8')
    tmp.replace(lf)
    return token


def still_singleton(role, token):
    """Return True if this process still owns the role lock file."""
    lf = LOCK_DIR / f'{role}.pid'
    if not lf.is_file():
        return True
    try:
        return lf.read_text(encoding='utf-8').strip() == token
    except Exception:
        return True
