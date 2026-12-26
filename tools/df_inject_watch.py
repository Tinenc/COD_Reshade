#!/usr/bin/env python3
"""Delta Force stage-1 注入守望进程（常驻）。

轮询进程快照(5ms)，当新的 DeltaForceClient-Win64-Shipping.exe 出现且其父进程
不是同类 shipping 进程(即 stage-1 引导进程)时，立即远程线程注入
DfBootstrapHook64.dll。钩子随后在 stage-1 内拦截 CreateProcessInternalW，
以 CREATE_SUSPENDED 挂起 stage-2 并用创建者原生句柄注入 ReShade64.dll。

由 f8_launcher_gui.py Step 6 自动拉起，随 stop_stack 清理。
"""
import sys
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from df_inject_driver import (HOOK_DLL, RESHADE_STAGE1, SHIPPING, snap_procs,
                              try_inject, log)

POLL_S = 0.005


def creation_time(pid):
    """进程创建时间; 失败返回 -1 (PID 复用防护: 同 PID 不同时间 = 新进程)."""
    try:
        return float(psutil.Process(pid).create_time())
    except Exception:
        return -1.0


def main():
    if not HOOK_DLL.is_file() or not RESHADE_STAGE1.is_file():
        log(f"stage1 部署缺失: hook={HOOK_DLL.is_file()} reshade={RESHADE_STAGE1.is_file()}")
        log(f"请先运行: py -3 tools/df_inject_driver.py deploy")
        return 2
    log(f"df_inject_watch 启动 hook={HOOK_DLL.name} ({HOOK_DLL.stat().st_size}B)")
    baseline = snap_procs()
    # seen: pid -> (creation_time, exe) 快照标记. 死亡 PID 会从 seen 剔除,
    # PID 被复用后 creation_time 变化 -> 视为全新进程重新注入.
    seen = {}
    for pid, (_ppid, name) in baseline.items():
        seen[pid] = (creation_time(pid), name.lower())
    injected = set()
    while True:
        cur = snap_procs()
        live = set(cur.keys())
        for pid in list(seen.keys()):
            if pid not in live:
                del seen[pid]
        for pid, (ppid, name) in cur.items():
            stamp = seen.get(pid)
            if stamp is not None and stamp[1] == name.lower():
                continue  # 已知存活进程
            ctime = creation_time(pid)
            seen[pid] = (ctime, name.lower())
            if name.lower() != SHIPPING:
                continue
            parent_is_shipping = False
            if ppid in cur:
                parent_is_shipping = cur[ppid][1].lower() == SHIPPING
            if parent_is_shipping:
                log(f"stage-2 pid={pid} ppid={ppid} ctime={ctime} (保护进程, 跳过外部注入; 等待钩子原生句柄路径)")
                continue
            if pid in injected:
                continue
            injected.add(pid)
            res = try_inject(pid, str(HOOK_DLL))
            log(f"INJECT({pid}) ctime={ctime} hook -> {res}")
        time.sleep(POLL_S)


if __name__ == "__main__":
    sys.exit(main())
