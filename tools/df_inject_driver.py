#!/usr/bin/env python3
"""Delta Force 双阶段注入驱动器（bootstrap hook 链路，实机验证）。

阶段:
  deploy    - 部署 stage1 目录(DfBootstrapHook64.dll+ReShade64.dll) 与 Win64(ReShade.ini+DfLive.*)
  services  - 拉起 F8 三件套 (worker/host/overlay)
  launch    - 启动 WeGame -> 模板匹配点击「启动」-> 监控进程注入 stage-1 钩子 -> 等待 stage-2
  verify    - 校验 ReShade.log / df_live_addon.log / manifest.json / state.json
  f8        - 游戏内 F8 交互验收(布局/分组/暂停/F10 报告)
用法: py -3 tools/df_inject_driver.py [deploy|services|launch|verify|f8]  (缺省全部按序执行)
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from ctypes import wintypes
from pathlib import Path

import numpy as np
from PIL import Image, ImageGrab

ROOT = Path(r"C:\Program Files\DF_Reshade")
sys.path.insert(0, str(ROOT))
EV = ROOT / "output" / "evidence"
WIN64 = Path(r"F:\WeGameApps\rail_apps\DeltaForce(2001918)\DeltaForce\Binaries\Win64")
STAGE1 = ROOT / "build" / "df_reshade" / "stage1"
HOOK_DLL = STAGE1 / "DfBootstrapHook64.dll"
RESHADE_STAGE1 = STAGE1 / "ReShade64.dll"
ZIP = ROOT / "build" / "F8_ReShade.zip"
CAP_DIR = Path(r"C:\Users\Administrator\Desktop\df_live_capture")
STATE_JSON = ROOT / "output" / "cod_hq_live" / "live_buffers" / "state.json"
WEGAME_EXE = r"F:\WeGame\wegame.exe"
WEGAME_DIR = r"F:\WeGame"
BUTTON_TMPL = EV / "wegame_crop.png"
BTN_FALLBACK = (3218, 1340)  # OCR 实测「启动」按钮坐标(WeGame 最大化 -8,-8,3448,1400)

SHIPPING = "deltaforceclient-win64-shipping.exe"

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u = ctypes.WinDLL("user32", use_last_error=True)

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]

k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32FirstW.restype = wintypes.BOOL
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.restype = wintypes.BOOL
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
k32.VirtualAllocEx.restype = ctypes.c_void_p
k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.WriteProcessMemory.restype = wintypes.BOOL
k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
k32.GetModuleHandleW.restype = wintypes.HMODULE
k32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
k32.GetProcAddress.restype = ctypes.c_void_p
k32.CreateRemoteThread.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
k32.CreateRemoteThread.restype = wintypes.HANDLE
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.GetExitCodeThread.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetExitCodeThread.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

def snap_procs():
    h = k32.CreateToolhelp32Snapshot(0x2, 0)
    res = {}
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    if h and h != wintypes.HANDLE(-1).value and k32.Process32FirstW(h, ctypes.byref(pe)):
        while True:
            res[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.szExeFile)
            if not k32.Process32NextW(h, ctypes.byref(pe)):
                break
    if h:
        k32.CloseHandle(h)
    return res

def try_inject(pid, dll_path, timeout_ms=15000):
    mask = 0x0002 | 0x0008 | 0x0010 | 0x0020 | 0x0400 | 0x0100 | 0x0200  # THREAD|VM*|QUERY|READ|WRITE
    hp = k32.OpenProcess(mask, False, pid)
    e1 = ctypes.get_last_error()
    if not hp:
        return f"OpenProcess FAIL err={e1}"
    data = (str(dll_path) + "\0").encode("utf-16le")
    mem = k32.VirtualAllocEx(hp, None, len(data), 0x3000, 0x04)
    e2 = ctypes.get_last_error()
    if not mem:
        k32.CloseHandle(hp)
        return f"VirtualAllocEx FAIL err={e2}"
    written = ctypes.c_size_t(0)
    ok = k32.WriteProcessMemory(hp, mem, data, len(data), ctypes.byref(written))
    e3 = ctypes.get_last_error()
    if not ok:
        k32.CloseHandle(hp)
        return f"WriteProcessMemory FAIL err={e3}"
    loadlib = k32.GetProcAddress(k32.GetModuleHandleW("kernel32.dll"), b"LoadLibraryW")
    tid = wintypes.DWORD(0)
    ht = k32.CreateRemoteThread(hp, None, 0, loadlib, mem, 0, ctypes.byref(tid))
    e4 = ctypes.get_last_error()
    if not ht:
        k32.CloseHandle(hp)
        return f"CreateRemoteThread FAIL err={e4}"
    wr = k32.WaitForSingleObject(ht, timeout_ms)
    ec = wintypes.DWORD(0)
    k32.GetExitCodeThread(ht, ctypes.byref(ec))
    k32.CloseHandle(ht)
    k32.CloseHandle(hp)
    return f"OK tid={tid.value} wait={wr} hmod_low32={hex(ec.value)}"

def find_wegame():
    res = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lparam):
        if not u.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        if "wegame" in buf.value.lower() or cls.value == "CefTopWindow":
            r = wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            res.append((int(hwnd), buf.value, cls.value,
                        (r.left, r.top, r.right, r.bottom)))
        return True
    u.EnumWindows(cb, 0)
    for hwnd, title, cls, rect in res:
        if cls == "CefTopWindow" and "wegame" in title.lower():
            return (hwnd, title, cls, rect)
    return res[0] if res else None

def click(x, y):
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.12)
    u.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.06)
    u.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    time.sleep(0.15)

def shot(name):
    p = EV / name
    img = ImageGrab.grab(all_screens=True)
    img.save(p)
    log(f"shot -> {p.name} ({p.stat().st_size // 1024} KB)")
    return p

def send_key(vk):
    u.keybd_event(vk, 0, 0, 0)
    time.sleep(0.06)
    u.keybd_event(vk, 0, 0x0002, 0)
    time.sleep(0.15)

def ncc_match(screen_rgb, tmpl_rgb):
    """FFT 归一化互相关定位模板; 返回 (x, y, score) 或 None."""
    from scipy import fft
    s = np.asarray(screen_rgb.convert("L"), dtype=np.float32)
    t = np.asarray(tmpl_rgb.convert("L"), dtype=np.float32)
    h, w = t.shape
    H, W = s.shape
    if h > H or w > W:
        return None
    t = t - t.mean()
    tnorm = float(np.linalg.norm(t))
    if tnorm == 0:
        return None
    S = fft.fft2(s)
    T = np.zeros_like(S)
    T[:h, :w] = t
    corr = fft.ifft2(S * np.conj(T)).real
    # 局部能量归一化
    s2 = s * s
    cums = np.zeros((H + 1, W + 1), dtype=np.float64)
    cums[1:, 1:] = np.cumsum(np.cumsum(s2, axis=0), axis=1)
    e = (cums[h:, w:] - cums[:H - h + 1, w:] - cums[h:, :W - w + 1] + cums[:H - h + 1, :W - w + 1])
    ncc = corr[:H - h + 1, :W - w + 1] / (np.sqrt(np.maximum(e, 0)) * tnorm + 1e-9)
    yi, xi = np.unravel_index(np.argmax(ncc), ncc.shape)
    return int(xi), int(yi), float(ncc[yi, xi])

def find_button():
    if not BUTTON_TMPL.is_file():
        return None
    img = ImageGrab.grab(all_screens=True)
    tmpl = Image.open(BUTTON_TMPL)
    r = ncc_match(img, tmpl)
    if r:
        x, y, sc = r
        log(f"template match: ({x},{y}) score={sc:.3f} (tmpl {tmpl.size})")
        if sc > 0.60:
            return (x + tmpl.width // 2, y + tmpl.height // 2)
    return None

# ---------- 阶段实现 ----------

def phase_deploy():
    STAGE1.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "build" / "df_reshade" / "DfBootstrapHook64.dll", HOOK_DLL)
    with zipfile.ZipFile(ZIP) as z:
        (STAGE1 / "ReShade64.dll").write_bytes(z.read("ReShade64.dll"))
    log(f"stage1: {HOOK_DLL.name} {HOOK_DLL.stat().st_size}B, {RESHADE_STAGE1.name} {RESHADE_STAGE1.stat().st_size}B")
    # Win64 部署: 清理代理 DLL, 部署 ReShade.ini + DfLive 件
    for f in ("dxgi.dll", "d3d12.dll", "d3d11.dll"):
        p = WIN64 / f
        if p.is_file():
            p.unlink()
            log(f"removed proxy {f}")
    ini = WIN64 / "ReShade.ini"
    ini.write_text("[GENERAL]\nEffectSearchPaths=.\\\nTextureSearchPaths=.\\\nPerformanceMode=1\n\n[ADDON]\nAddonPath=.\n\n[INPUT]\nKeyOverlay=0,0,0,0\n\n[OVERLAY]\nTutorialProgress=4\n", encoding="utf-8")
    shutil.copy2(ROOT / "build" / "df_reshade" / "DfLive.addon64", WIN64 / "DfLive.addon64")
    shutil.copy2(ROOT / "src" / "DfLive.fx", WIN64 / "DfLive.fx")
    for old in (WIN64 / "ReShade.log", WIN64 / "df_live_addon.log"):
        if old.is_file():
            old.replace(old.with_suffix(old.suffix + ".old"))
    (STAGE1 / "df_bootstrap_hook.log").unlink(missing_ok=True)
    log(f"win64 deployed: ReShade.ini + DfLive.addon64 + DfLive.fx (old logs rotated)")

def phase_services():
    import process_singleton
    killed = process_singleton.kill_matching_scripts(
        ["live_buffers_worker.py", "cod_live_host.py", "cod_overlay.py"])
    if killed:
        log(f"killed stale services PID={killed}")
    py = sys.executable
    env = dict(os.environ,
               F8_PROFILE="df_ue4",
               DF_LIVE_CAPTURE_DIR=str(CAP_DIR),
               COD_LIVE_CAPTURE_DIR=str(CAP_DIR))
    CAP_DIR.mkdir(parents=True, exist_ok=True)
    procs = [
        ("WORKER", [py, "-u", "live_buffers_worker.py"]),
        ("HOST", [py, "-u", "cod_live_host.py", "--light", "--fps", "2"]),
        ("OVERLAY", [py, "-u", "cod_overlay.py", "--check-key", "alt", "--hidden"]),
    ]
    for name, cmd in procs:
        p = subprocess.Popen(cmd, cwd=str(ROOT), env=env,
                             stdout=open(os.devnull, "w"), stderr=subprocess.STDOUT)
        log(f"{name} pid={p.pid}")
    time.sleep(3)
    live = [n for n, _ in procs]
    log(f"services started: {live}")

def phase_launch():
    # 1. WeGame
    wg = find_wegame()
    if not wg:
        env = dict(os.environ, DF_LIVE_CAPTURE_DIR=str(CAP_DIR), COD_LIVE_CAPTURE_DIR=str(CAP_DIR))
        subprocess.Popen([WEGAME_EXE], cwd=WEGAME_DIR, env=env)
        log("wegame.exe started")
        t0 = time.time()
        while time.time() - t0 < 60 and not wg:
            time.sleep(1)
            wg = find_wegame()
        if not wg:
            log("WeGame window not found in 60s")
            return
    log(f"wegame window: {wg}")
    hwnd, title, cls, rect = wg
    # 2. maximize + foreground
    u.ShowWindow(hwnd, 9)
    time.sleep(0.4)
    u.ShowWindow(hwnd, 3)
    time.sleep(0.6)
    fg_h = u.GetForegroundWindow()
    cur_tid = k32.GetCurrentThreadId()
    fg_tid = u.GetWindowThreadProcessId(fg_h, None)
    u.AttachThreadInput(cur_tid, fg_tid, True)
    u.BringWindowToTop(hwnd)
    u.SetForegroundWindow(hwnd)
    u.AttachThreadInput(cur_tid, fg_tid, False)
    time.sleep(2.0)
    shot("wg_launch_state.png")
    # 3. 定位并点击「启动」
    pt = find_button()
    if not pt:
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        log(f"template not matched; window rect=({r.left},{r.top},{r.right},{r.bottom})")
        if abs(r.left - (-8)) <= 20 and abs(r.right - 3448) <= 20 and abs(r.bottom - 1400) <= 20:
            pt = BTN_FALLBACK
            log(f"fallback to known coords {pt}")
        else:
            log("FAIL: cannot locate launch button")
            return
    # 4. monitor + inject stage-1
    events = []
    stop_ev = threading.Event()
    t_start = time.perf_counter()
    baseline = snap_procs()
    hook_dll = str(HOOK_DLL)

    def monitor():
        seen = set(baseline.keys())
        injected = set()
        while not stop_ev.is_set():
            cur = snap_procs()
            dt = round((time.perf_counter() - t_start) * 1000, 1)
            for pid, (ppid, name) in cur.items():
                if pid in seen:
                    continue
                seen.add(pid)
                lname = name.lower()
                if any(k in lname for k in ("deltaforce", "ace", "sguard", "launcher", "rail")):
                    events.append(f"+{dt}ms NEW pid={pid} ppid={ppid} name={name}")
                if lname == SHIPPING and pid not in injected:
                    injected.add(pid)
                    res = try_inject(pid, hook_dll)
                    events.append(f"+{round((time.perf_counter()-t_start)*1000,1)}ms INJECT({pid}) hook -> {res}")
            time.sleep(0.005)

    th = threading.Thread(target=monitor, daemon=True)
    th.start()
    click(*pt)
    time.sleep(1.0)
    shot("wg_after_click_state2.png")
    # 双击保险: 若 12s 内无新进程, 再点一次
    time.sleep(12)
    if not any("NEW pid" in e and SHIPPING in e for e in events):
        click(*pt)
        log("re-clicked launch button (no new game process yet)")
    # 5. 等待 stage-2 与游戏窗口
    t0 = time.time()
    while time.time() - t0 < 150:
        cur = snap_procs()
        pids = {pid for pid, (ppid, name) in cur.items() if name.lower() == SHIPPING}
        if len(pids) >= 2:
            log(f"two shipping processes: {sorted(pids)}")
            break
        time.sleep(1)
    time.sleep(45)
    stop_ev.set()
    th.join(timeout=3)
    log("=== PROCESS EVENTS ===")
    for e in events:
        log("  " + e)
    hlog = STAGE1 / "df_bootstrap_hook.log"
    log(f"=== HOOK LOG ({hlog}) ===")
    if hlog.is_file():
        print(hlog.read_text(errors="ignore"))
    else:
        log("hook log MISSING")
    shot("game_after_inject.png")

def phase_verify():
    rlog = WIN64 / "ReShade.log"
    alog = WIN64 / "df_live_addon.log"
    log(f"ReShade.log: {rlog.is_file()} ({rlog.stat().st_size}B if exists)")
    if rlog.is_file():
        txt = rlog.read_text(errors="ignore")
        for line in txt.splitlines():
            if "Initializing" in line or "add-on" in line.lower() or "DfLive" in line or "Installing" in line:
                log("  " + line[:200])
    log(f"df_live_addon.log: {alog.is_file()} ({alog.stat().st_size if alog.is_file() else 0}B)")
    if alog.is_file():
        print(alog.read_text(errors="ignore")[:3000])
    log(f"capture dir: {CAP_DIR}")
    if CAP_DIR.is_dir():
        files = sorted(p.name for p in CAP_DIR.iterdir())
        log(f"  files({len(files)}): {files[:40]}")
        for n in ("manifest.json", "perf.json"):
            p = CAP_DIR / n
            if p.is_file():
                log(f"  {n}: {p.stat().st_size}B")
    if STATE_JSON.is_file():
        st = json.loads(STATE_JSON.read_text(encoding="utf-8"))
        items = st.get("items", {})
        have = [k for k, v in items.items() if v and v.get("updated")]
        log(f"state.json items: {len(items)} total, {len(have)} updated: {sorted(have, key=lambda x: int(x) if str(x).isdigit() else 0)}")
        log(f"  updated sample: {json.dumps(items.get('1', {}), ensure_ascii=False)[:400]}")
    else:
        log("state.json MISSING")

OV_LOG = ROOT / "output" / "overlay.log"

def overlay_delta():
    if not OV_LOG.is_file():
        return ""
    txt = OV_LOG.read_text(errors="ignore")
    lines = txt.splitlines()
    return lines[-8:]

def phase_f8():
    log("F8 交互验收开始")
    # 游戏窗口置前
    game_hwnd = None
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, l):
        nonlocal game_hwnd
        if not u.IsWindowVisible(h):
            return True
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, cls, 128)
        if "UnrealWindow" in cls.value:
            game_hwnd = int(h)
            return False
        return True
    u.EnumWindows(cb, 0)
    if game_hwnd:
        u.ShowWindow(game_hwnd, 9)
        u.SetForegroundWindow(game_hwnd)
        time.sleep(0.8)
        log(f"game foreground hwnd={game_hwnd}")
    seq = [
        ("F8", 0x77, "f8_open_after_inject.png", 2.0),
        ("2", 0x32, "f8_layout_2.png", 1.0),
        ("3", 0x33, "f8_layout_3.png", 1.0),
        ("1", 0x31, "f8_back_1.png", 1.0),
        ("G", 0x47, "f8_group_g.png", 0.6),
        ("B", 0x42, "f8_group_b.png", 0.6),
        ("L", 0x4C, "f8_group_l.png", 0.6),
        ("4", 0x34, "f8_group_4.png", 0.6),
        ("Right", 0x27, "f8_step_right.png", 0.6),
        ("M", 0x4D, "f8_menu_m.png", 0.6),
        ("Esc", 0x1B, "f8_after_esc2.png", 0.6),
        ("1", 0x31, "f8_overview.png", 0.6),
    ]
    for label, vk, fname, wait in seq:
        send_key(vk)
        time.sleep(wait)
        shot(fname)
        for line in overlay_delta():
            log(f"  [ov] {line.strip()}")
        log(f"key {label} -> {fname}")
    # P 暂停/恢复 (两张间隔 3s)
    send_key(0x50)
    time.sleep(1)
    shot("f8_paused_a2.png")
    time.sleep(3)
    shot("f8_paused_b2.png")
    send_key(0x50)
    log("P pause/resume pair captured")
    for line in overlay_delta():
        log(f"  [ov] {line.strip()}")
    # F10 导出
    send_key(0x79)
    time.sleep(4)
    reports = sorted(Path(r"C:\Users\Administrator\Desktop").glob("DF_UE_F8_Report_*.html"),
                     key=lambda p: p.stat().st_mtime)
    if reports:
        log(f"F10 report: {reports[-1].name} ({reports[-1].stat().st_size}B)")
    else:
        log("F10 report MISSING on Desktop")
    shot("f8_after_f10_2.png")
    # Esc 关面板(可能弹游戏退出框) -> 再 Esc 关框 -> F8 重开
    send_key(0x1B)
    time.sleep(1)
    shot("f8_closed.png")
    send_key(0x1B)
    time.sleep(0.6)
    send_key(0x77)
    time.sleep(2)
    shot("f8_final_overview2.png")
    log("F8 acceptance done")

def main():
    phases = sys.argv[1:] or ["deploy", "services", "launch", "verify", "f8"]
    for p in phases:
        log(f"===== phase {p} =====")
        {"deploy": phase_deploy, "services": phase_services, "launch": phase_launch,
         "verify": phase_verify, "f8": phase_f8}[p]()
    log("ALL DONE")

if __name__ == "__main__":
    main()
