"""COD HQ · F8 全自动一键启动器 (参考 Steam-Cod 向导模式).

一键点击「▶ 一键检测、自动补齐并启动游戏」后，按 7 步流水线自动执行：
  Step 1. 检测游戏目录 (cod.exe) 与 Watchdog 监护状态
  Step 2. 检测本地 CodLive.addon64（缺失或源码更新时自动编译）
  Step 3. 检测游戏目录 ReShade dxgi.dll + ReShade.ini（缺失时自动从 build/f8 补齐）
  Step 4. 检测游戏目录 CodLive.addon64 + CodLive.fx（缺失或版本不一致时自动同步）
  Step 5. 准备捕获目录并清理旧残留 F8 进程
  Step 6. 启动 F8 三件套（live_buffers_worker + cod_live_host + cod_overlay）
  Step 7. 通过 explorer.exe steam://rungameid/1938090 跨权限拉起 Steam COD HQ 并追踪进程
"""
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import zipfile
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

import process_singleton

ROOT = Path(__file__).resolve().parent
SRC_ADDON_CPP = ROOT / 'src' / 'cod_live_addon.cpp'
BUILD_ADDON = ROOT / 'build' / 'cod_reshade' / 'CodLive.addon64'
SRC_FX = ROOT / 'src' / 'CodLive.fx'
RESHADE_DLL_LOCAL = ROOT / 'build' / 'f8' / 'dxgi.dll'
RESHADE_ZIP_LOCAL = ROOT / 'build' / 'F8_ReShade.zip'
STATE_JSON = ROOT / 'output' / 'cod_hq_live' / 'live_buffers' / 'state.json'

DEFAULT_GAME_DIRS = [
    Path(r'F:\SteamLibrary\steamapps\common\Call of Duty HQ'),
    Path(r'C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ'),
    Path(r'D:\SteamLibrary\steamapps\common\Call of Duty HQ'),
    Path(r'E:\SteamLibrary\steamapps\common\Call of Duty HQ'),
]

RESHADE_INI_TEMPLATE = """[GENERAL]
EffectSearchPaths=.\\
TextureSearchPaths=.\\
NoDebugInfo=0
NoEffectCache=1
PerformanceMode=0

[INPUT]
KeyOverlay=0,0,0,0

[OVERLAY]
TutorialProgress=4
ShowFPS=0
ShowClock=0
"""

PIPELINE_STEPS = [
    ('env',     '1. 游戏目录 & Watchdog'),
    ('build',   '2. 编译 CodLive.addon64'),
    ('reshade', '3. ReShade dxgi.dll'),
    ('addon',   '4. 同步 Addon & FX'),
    ('prep',    '5. 捕获目录准备'),
    ('stack',   '6. 启动 F8 预览三件套'),
    ('game',    '7. 拉起 Steam COD HQ'),
]

CORE_CHANNELS = [
    ('1',  'G1 Cluster LOD',  'VIS_ID+Z'),
    ('2',  'G2 远景代理/池',  'POOL/FAR'),
    ('3',  'G3 三角形密度',   '8x8 px/tri'),
    ('4',  'G4 线性深度',     'FLOATZ m'),
    ('5',  'B1 VBR 着色队列', 'VBR arr3'),
    ('6',  'B2 VRS 着色率',   'VRS 1-4x'),
    ('7',  'B3 MSAA 边缘',    '4x Edge'),
    ('8',  'B4 前向/半透明',  'FWD MRT2'),
    ('9',  'L1 Probe/辐照度', 'RT1+3D'),
    ('10', 'L2 CSM 阴影预算', 'D16/SunVis'),
    ('11', 'L3 太阳阴影',     'SUNVIS'),
    ('12', 'L4 GTAO 遮蔽',    'GTAO lo8'),
    ('13', 'T1 运动矢量',     'MV px'),
    ('14', 'T2 体积雾 1/4',   'FOG 1/4'),
    ('15', 'T3 Cluster 粒度', 'Cluster ID'),
    ('16', 'T4 RT 显存账本',  'VRAM MB'),
]

BG = '#0F1218'
CARD = '#171C26'
CARD_ALT = '#1E2533'
BORDER = '#2A3346'
FG = '#E6EDF7'
MUTED = '#8B98B1'
MINT = '#34D399'
GOLD = '#FBBF24'
RED = '#F87171'
BLUE = '#60A5FA'


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def detect_game_dir() -> str:
    for d in DEFAULT_GAME_DIRS:
        if d.is_dir() and (d / 'cod.exe').is_file():
            return str(d)
    for d in DEFAULT_GAME_DIRS:
        if d.is_dir():
            return str(d)
    return str(DEFAULT_GAME_DIRS[0])


def default_capture_dir() -> str:
    env = os.environ.get('COD_LIVE_CAPTURE_DIR')
    if env:
        return env
    return str(Path.home() / 'Desktop' / 'cod_live_capture')


def find_python() -> str:
    return sys.executable or 'python'


def find_running_cod_pids() -> dict:
    """Return {'cod.exe': pid_or_None, 'sp26-cod.exe': pid_or_None} via tasklist."""
    found = {'cod.exe': None, 'sp26-cod.exe': None}
    try:
        creation = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        out = subprocess.check_output(
            ['tasklist', '/FO', 'CSV', '/NH'],
            text=True, encoding='utf-8', errors='replace',
            creationflags=creation, timeout=4,
        )
        for line in out.splitlines():
            parts = [p.strip().strip('"') for p in line.split(',')]
            if len(parts) >= 2:
                name = parts[0].lower()
                if name in found and found[name] is None and parts[1].isdigit():
                    found[name] = int(parts[1])
    except Exception:
        pass
    return found


def load_reshade_bytes() -> bytes:
    if RESHADE_DLL_LOCAL.is_file():
        return RESHADE_DLL_LOCAL.read_bytes()
    if RESHADE_ZIP_LOCAL.is_file():
        with zipfile.ZipFile(RESHADE_ZIP_LOCAL) as zf:
            return zf.read('ReShade64.dll')
    raise FileNotFoundError(
        f'未找到本地 ReShade 运行库：{RESHADE_DLL_LOCAL} 或 {RESHADE_ZIP_LOCAL}'
    )


class F8LauncherApp:
    def __init__(self, root):
        self.root = root
        self.root.title('COD HQ · F8 全自动一键启动器 (v2.3)')
        self.root.geometry('1020x780')
        self.root.minsize(920, 680)
        self.root.configure(bg=BG)
        if '--smoke' not in sys.argv:
            process_singleton.kill_matching_scripts(['f8_launcher_gui.py'])

        self.procs = {}       # name -> Popen
        self.log_q = queue.Queue()
        self.ui_q = queue.Queue()
        self.running = False
        self.busy_task = False
        self._last_proc_poll = 0.0

        self.game_dir_var = tk.StringVar(value=detect_game_dir())
        self.cap_dir_var = tk.StringVar(value=default_capture_dir())
        self.fps_var = tk.StringVar(value='2')
        self.check_key_var = tk.StringVar(value='alt')
        self.start_hidden_var = tk.BooleanVar(value=True)
        self.auto_launch_game_var = tk.BooleanVar(value=True)

        self._setup_style()
        self._build_ui()
        self.root.protocol('WM_DELETE_WINDOW', self.on_close)

        self._log('SYSTEM', f'工作区：{ROOT}')
        self.refresh_step_preview()
        self._poll_loop()

    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use('clam')
        except Exception:
            pass
        style.configure('TCheckbutton', background=CARD, foreground=FG, font=('Microsoft YaHei UI', 9))
        style.map('TCheckbutton', background=[('active', CARD)])
        style.configure('TCombobox', fieldbackground=CARD_ALT, background=CARD_ALT, foreground=FG)

    def _btn(self, parent, text, cmd, bg=CARD_ALT, fg=FG, bold=False, pad_x=14, pad_y=8, font_size=9):
        font = ('Microsoft YaHei UI', font_size, 'bold' if bold else 'normal')
        return tk.Button(
            parent, text=text, command=cmd, bg=bg, fg=fg,
            activebackground=BORDER, activeforeground=FG,
            relief='flat', bd=0, padx=pad_x, pady=pad_y, cursor='hand2', font=font,
        )

    def _build_ui(self):
        outer = tk.Frame(self.root, bg=BG, padx=16, pady=12)
        outer.pack(fill='both', expand=True)

        # Header
        hdr = tk.Frame(outer, bg=BG)
        hdr.pack(fill='x', pady=(0, 10))
        tk.Label(hdr, text='COD HQ · F8 全自动一键启动器', bg=BG, fg=FG,
                 font=('Microsoft YaHei UI', 15, 'bold')).pack(side='left')
        self.game_badge = tk.Label(
            hdr, text='● 游戏未运行', bg=CARD_ALT, fg=MUTED,
            font=('Microsoft YaHei UI', 9), padx=10, pady=4,
        )
        self.game_badge.pack(side='right', padx=(6, 0))
        self.svc_badge = tk.Label(
            hdr, text='● 服务未启动', bg=CARD_ALT, fg=MUTED,
            font=('Microsoft YaHei UI', 9, 'bold'), padx=10, pady=4,
        )
        self.svc_badge.pack(side='right')

        # Section 1: Big One-Click Launch Bar + Options
        hero = tk.Frame(outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        hero.pack(fill='x', pady=(0, 10))

        top_btns = tk.Frame(hero, bg=CARD)
        top_btns.pack(fill='x', pady=(0, 10))
        self.auto_btn = self._btn(
            top_btns, '▶  一键检测、自动补齐并启动游戏', self.one_click_launch,
            bg='#10B981', fg='#06130E', bold=True, pad_x=20, pad_y=10, font_size=11,
        )
        self.auto_btn.pack(side='left', padx=(0, 10))

        self.stop_btn = self._btn(
            top_btns, '■ 停止 F8 服务', self.stop_stack,
            bg='#7F1D1D', fg=FG, bold=True, pad_x=14, pad_y=10, font_size=10,
        )
        self.stop_btn.pack(side='left', padx=(0, 10))

        self._btn(top_btns, '🧪 离线回归测试', self.run_verification, bg=CARD_ALT, fg=BLUE, pad_y=10).pack(side='left', padx=(0, 6))
        self._btn(top_btns, '📄 导出 HTML 到桌面(F10)', self.export_html_desktop_ui, bg=CARD_ALT, fg=MINT, pad_y=10).pack(side='left', padx=(0, 6))
        self._btn(top_btns, '↺ 还原游戏目录', self.restore_game_dir, bg=CARD_ALT, fg=GOLD, pad_y=10).pack(side='left', padx=(0, 6))
        self._btn(top_btns, '🔄 重新检测', self.refresh_step_preview, bg=CARD_ALT, fg=FG, pad_y=10).pack(side='right')

        # Path & option rows
        path_row = tk.Frame(hero, bg=CARD)
        path_row.pack(fill='x', pady=(0, 6))
        tk.Label(path_row, text='游戏目录:', bg=CARD, fg=MUTED, width=9, anchor='w',
                 font=('Microsoft YaHei UI', 9)).pack(side='left')
        tk.Entry(path_row, textvariable=self.game_dir_var, bg=CARD_ALT, fg=FG,
                 insertbackground=FG, relief='flat', font=('Consolas', 9)).pack(side='left', fill='x', expand=True, ipady=4, padx=(0, 6))
        self._btn(path_row, '浏览...', self._browse_game_dir, pad_x=10, pad_y=4).pack(side='left', padx=(0, 8))

        tk.Label(path_row, text='捕获目录:', bg=CARD, fg=MUTED, font=('Microsoft YaHei UI', 9)).pack(side='left', padx=(4, 4))
        tk.Entry(path_row, textvariable=self.cap_dir_var, bg=CARD_ALT, fg=FG, width=32,
                 insertbackground=FG, relief='flat', font=('Consolas', 9)).pack(side='left', ipady=4, padx=(0, 6))
        self._btn(path_row, '打开', self._open_cap_dir, pad_x=8, pad_y=4).pack(side='left')

        opt_row = tk.Frame(hero, bg=CARD)
        opt_row.pack(fill='x')
        tk.Label(opt_row, text='主机 FPS:', bg=CARD, fg=MUTED, font=('Microsoft YaHei UI', 9)).pack(side='left')
        ttk.Combobox(opt_row, textvariable=self.fps_var, values=('2', '4', '6', '8'),
                     width=4, state='readonly').pack(side='left', padx=(4, 14))
        tk.Label(opt_row, text='点击检查键:', bg=CARD, fg=MUTED, font=('Microsoft YaHei UI', 9)).pack(side='left')
        ttk.Combobox(opt_row, textvariable=self.check_key_var, values=('alt', 'ctrl', 'shift'),
                     width=6, state='readonly').pack(side='left', padx=(4, 14))
        ttk.Checkbutton(opt_row, text='启动后自动拉起 Steam COD HQ',
                        variable=self.auto_launch_game_var).pack(side='left', padx=(0, 14))
        ttk.Checkbutton(opt_row, text='叠加层启动时隐藏（游戏内按 F8 呼出）',
                        variable=self.start_hidden_var).pack(side='left')

        # Section 2: 7-Step Auto-Check & Auto-Heal Stepper
        step_card = tk.Frame(outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        step_card.pack(fill='x', pady=(0, 10))
        tk.Label(step_card, text='自动检测与缺项补齐流水线（点击一键启动后自动逐项补齐）',
                 bg=CARD, fg=FG, font=('Microsoft YaHei UI', 9, 'bold')).pack(anchor='w', pady=(0, 6))

        step_grid = tk.Frame(step_card, bg=CARD)
        step_grid.pack(fill='x')
        self.step_widgets = {}
        for idx, (key, title) in enumerate(PIPELINE_STEPS):
            box = tk.Frame(step_grid, bg=CARD_ALT, highlightbackground=BORDER, highlightthickness=1, padx=7, pady=6)
            box.grid(row=0, column=idx, sticky='nsew', padx=(0 if idx == 0 else 4, 0))
            step_grid.columnconfigure(idx, weight=1)
            t_lbl = tk.Label(box, text=title, bg=CARD_ALT, fg=FG, font=('Microsoft YaHei UI', 8, 'bold'), anchor='w')
            t_lbl.pack(fill='x')
            s_lbl = tk.Label(box, text='待检测', bg=CARD_ALT, fg=MUTED, font=('Microsoft YaHei UI', 8), anchor='w')
            s_lbl.pack(fill='x', pady=(3, 0))
            self.step_widgets[key] = (box, s_lbl)

        # Section 3: Live 16-View Performance Diagnostic Matrix (4x4)
        mon_card = tk.Frame(outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        mon_card.pack(fill='x', pady=(0, 10))
        mon_hdr = tk.Frame(mon_card, bg=CARD)
        mon_hdr.pack(fill='x', pady=(0, 6))
        tk.Label(mon_hdr, text='性能诊断矩阵（4 组 × 4 项 = 16 视图 · 键 G/B/L/4 切换）', bg=CARD, fg=FG,
                 font=('Microsoft YaHei UI', 9, 'bold')).pack(side='left')
        self.mon_meta = tk.Label(mon_hdr, text='等待游戏捕获 live_buffers/state.json ...', bg=CARD, fg=MUTED,
                                 font=('Consolas', 8))
        self.mon_meta.pack(side='right')

        ch_grid = tk.Frame(mon_card, bg=CARD)
        ch_grid.pack(fill='x')
        self.ch_cards = {}
        for idx, (cid, cname, role_tag) in enumerate(CORE_CHANNELS):
            r, col = divmod(idx, 4)
            c = tk.Frame(ch_grid, bg=CARD_ALT, highlightbackground=BORDER, highlightthickness=1, padx=7, pady=4)
            c.grid(row=r, column=col, sticky='nsew', padx=(0 if col == 0 else 4, 0), pady=(0 if r == 0 else 4, 0))
            ch_grid.columnconfigure(col, weight=1)
            top_line = tk.Frame(c, bg=CARD_ALT)
            top_line.pack(fill='x')
            tk.Label(top_line, text=cname, bg=CARD_ALT, fg=FG, font=('Microsoft YaHei UI', 8, 'bold'), anchor='w').pack(side='left')
            s_lbl = tk.Label(top_line, text='未输出', bg=CARD_ALT, fg=MUTED, font=('Microsoft YaHei UI', 7), anchor='e')
            s_lbl.pack(side='right')
            d_lbl = tk.Label(c, text=role_tag, bg=CARD_ALT, fg=MUTED, font=('Consolas', 7), anchor='w')
            d_lbl.pack(fill='x')
            self.ch_cards[cid] = (s_lbl, d_lbl)

        # Section 4: Console Log
        log_card = tk.Frame(outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=8)
        log_card.pack(fill='both', expand=True)
        log_hdr = tk.Frame(log_card, bg=CARD)
        log_hdr.pack(fill='x', pady=(0, 4))
        tk.Label(log_hdr, text='运行日志（进游戏按 F8 呼出 · 1/2/3 切布局 · G/B/L/4 切分组 · P 锁定当前帧 · F10 导出HTML到桌面 · F9 导出快照）',
                 bg=CARD, fg=MUTED, font=('Microsoft YaHei UI', 8)).pack(side='left')
        self._btn(log_hdr, '清空日志', self._clear_log, pad_x=8, pad_y=2, font_size=8).pack(side='right')
        self.log_box = scrolledtext.ScrolledText(
            log_card, bg='#0A0D12', fg='#D1D9E6', insertbackground=FG,
            relief='flat', font=('Consolas', 9), state='disabled', wrap='word',
        )
        self.log_box.pack(fill='both', expand=True)

    def _post_ui(self, fn):
        if threading.current_thread() is threading.main_thread():
            fn()
        else:
            self.ui_q.put(fn)

    def _set_step(self, key, text, state='muted'):
        color_map = {'ok': MINT, 'warn': GOLD, 'err': RED, 'run': BLUE, 'muted': MUTED}
        border_map = {'ok': '#1F513F', 'warn': '#5C4417', 'err': '#6B2222', 'run': '#244B7A', 'muted': BORDER}
        c = color_map.get(state, MUTED)
        bc = border_map.get(state, BORDER)

        def _apply():
            box, s_lbl = self.step_widgets[key]
            box.configure(highlightbackground=bc)
            s_lbl.configure(text=text, fg=c)

        self._post_ui(_apply)

    def _log(self, tag, msg):
        ts = time.strftime('%H:%M:%S')
        self.log_q.put(f'[{ts}] [{tag}] {msg}\n')

    def _clear_log(self):
        self.log_box.configure(state='normal')
        self.log_box.delete('1.0', 'end')
        self.log_box.configure(state='disabled')

    def _browse_game_dir(self):
        d = filedialog.askdirectory(initialdir=self.game_dir_var.get() or str(ROOT))
        if d:
            self.game_dir_var.set(d)
            self.refresh_step_preview()

    def _open_cap_dir(self):
        p = Path(self.cap_dir_var.get())
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(str(p))

    def refresh_step_preview(self):
        """Read-only preflight inspection of all 7 steps (shows what will be auto-healed)."""
        gdir = Path(self.game_dir_var.get())
        # 1. Game dir & Watchdog
        g_ok = gdir.is_dir() and (gdir / 'cod.exe').is_file()
        w_ok = True
        try:
            import watchdog as guard
            guard.check_locks()
        except BaseException:
            w_ok = False
        if g_ok and w_ok:
            self._set_step('env', '✓ 已就绪', 'ok')
        elif not g_ok:
            self._set_step('env', '✗ 未找到 cod.exe', 'err')
        else:
            self._set_step('env', '⚠ Watchdog 锁定', 'warn')

        # 2. Build check
        need_build = (not BUILD_ADDON.is_file()) or (
            SRC_ADDON_CPP.is_file() and BUILD_ADDON.stat().st_mtime < SRC_ADDON_CPP.stat().st_mtime
        )
        self._set_step('build', '⚠ 将自动编译' if need_build else '✓ 已是最新', 'warn' if need_build else 'ok')

        # 3. ReShade dxgi.dll + ReShade.ini
        dxgi_ok = gdir.is_dir() and (gdir / 'dxgi.dll').is_file()
        ini_ok = gdir.is_dir() and (gdir / 'ReShade.ini').is_file()
        if dxgi_ok and ini_ok:
            self._set_step('reshade', '✓ 已安装', 'ok')
        else:
            self._set_step('reshade', '⚠ 缺失(将自动补齐)', 'warn')

        # 4. CodLive.addon64 + CodLive.fx
        dep_a = gdir / 'CodLive.addon64'
        dep_f = gdir / 'CodLive.fx'
        addon_synced = (
            dep_a.is_file() and dep_f.is_file() and BUILD_ADDON.is_file()
            and sha256_file(dep_a) == sha256_file(BUILD_ADDON)
            and sha256_file(dep_f) == sha256_file(SRC_FX)
        )
        self._set_step('addon', '✓ 已同步' if addon_synced else '⚠ 将自动同步', 'ok' if addon_synced else 'warn')

        # 5. Capture dir
        cap_ok = Path(self.cap_dir_var.get()).is_dir()
        self._set_step('prep', '✓ 已就绪' if cap_ok else '⚠ 将自动创建', 'ok' if cap_ok else 'warn')

        # 6. Stack
        self._set_step('stack', '✓ 运行中' if self.running else '待启动', 'ok' if self.running else 'muted')

        # 7. Game
        pids = find_running_cod_pids()
        if pids['sp26-cod.exe']:
            self._set_step('game', f"✓ 渲染器 PID {pids['sp26-cod.exe']}", 'ok')
        elif pids['cod.exe']:
            self._set_step('game', f"✓ HQ PID {pids['cod.exe']}", 'ok')
        else:
            self._set_step('game', '待拉起 Steam', 'muted')

    def _spawn(self, name, args, env=None):
        full_env = os.environ.copy()
        if env:
            full_env.update(env)
        creation = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        p = subprocess.Popen(
            args, cwd=str(ROOT), env=full_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace',
            creationflags=creation,
        )
        self.procs[name] = p

        def _reader():
            assert p.stdout is not None
            for line in p.stdout:
                line = line.rstrip()
                if line:
                    self._log(name, line)
            rc = p.wait()
            self._log(name, f'进程已退出 (code={rc})')

        threading.Thread(target=_reader, daemon=True).start()
        return p

    def _run_sync_cmd(self, tag, cmd):
        creation = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        p = subprocess.Popen(
            cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace', creationflags=creation,
        )
        assert p.stdout is not None
        for line in p.stdout:
            line = line.rstrip()
            if line:
                self._log(tag, line)
        return p.wait()

    def one_click_launch(self, *, launch_game_override=None):
        """Run full 7-step auto-check -> auto-heal -> start stack -> launch Steam COD HQ."""
        if self.busy_task:
            self._log('AUTO', '自动流水线正在执行中，请稍候...')
            return
        self.busy_task = True
        self.auto_btn.configure(state='disabled', text='⏳ 正在自动检测与补齐...')
        do_launch = self.auto_launch_game_var.get() if launch_game_override is None else bool(launch_game_override)
        # Capture all Tk variables on the main thread before spawning worker thread
        gdir = Path(self.game_dir_var.get().strip())
        cap_dir = Path(self.cap_dir_var.get().strip())
        fps_val = self.fps_var.get()
        check_key_val = self.check_key_var.get()
        start_hidden_val = self.start_hidden_var.get()

        def _pipeline():
            try:
                # Step 1: Game dir & Watchdog
                self._set_step('env', '检测中...', 'run')
                if not (gdir.is_dir() and (gdir / 'cod.exe').is_file()):
                    self._set_step('env', '✗ 未找到 cod.exe', 'err')
                    self._log('AUTO', f'终止：游戏目录无效或未找到 cod.exe：{gdir}')
                    return
                try:
                    import watchdog as guard
                    guard.check_locks()
                except BaseException as exc:
                    self._set_step('env', '✗ Watchdog 拦截', 'err')
                    self._log('AUTO', f'终止：Watchdog 锁触发：{exc}')
                    return
                self._set_step('env', '✓ 通过', 'ok')
                self._log('AUTO', f'Step 1 通过：游戏目录 {gdir}')

                # Step 2: Build CodLive.addon64 if missing or outdated
                self._set_step('build', '检测中...', 'run')
                need_build = (not BUILD_ADDON.is_file()) or (
                    SRC_ADDON_CPP.is_file() and BUILD_ADDON.stat().st_mtime < SRC_ADDON_CPP.stat().st_mtime
                )
                if need_build:
                    self._set_step('build', '正在自动编译...', 'run')
                    self._log('AUTO', 'Step 2：检测到 CodLive.addon64 缺失或源码已更新，开始自动编译...')
                    rc = self._run_sync_cmd('BUILD', ['cmd', '/c', 'build_cod_live_addon.cmd'])
                    if rc != 0 or not BUILD_ADDON.is_file():
                        self._set_step('build', '✗ 编译失败', 'err')
                        self._log('AUTO', f'终止：编译失败 (rc={rc})')
                        return
                    self._set_step('build', '✓ 已自动编译', 'ok')
                else:
                    self._set_step('build', '✓ 已是最新', 'ok')
                    self._log('AUTO', 'Step 2 通过：CodLive.addon64 已是最新')

                # Check if game is already running before touching DLLs
                running_pids = find_running_cod_pids()
                game_is_up = bool(running_pids['cod.exe'] or running_pids['sp26-cod.exe'])

                # Step 3: Auto-install ReShade dxgi.dll + ReShade.ini if missing
                self._set_step('reshade', '检测中...', 'run')
                dxgi_dst = gdir / 'dxgi.dll'
                ini_dst = gdir / 'ReShade.ini'
                installed_rs = False
                if not dxgi_dst.is_file():
                    if game_is_up:
                        self._set_step('reshade', '✗ 需先关闭游戏', 'err')
                        self._log('AUTO', '终止：游戏正在运行且缺失 dxgi.dll，请先关闭游戏再补齐安装')
                        return
                    data = load_reshade_bytes()
                    dxgi_dst.write_bytes(data)
                    installed_rs = True
                    self._log('AUTO', f'Step 3：已自动补齐 ReShade 6.9.1 -> {dxgi_dst} ({len(data)//1024} KB)')
                if not ini_dst.is_file():
                    ini_dst.write_text(RESHADE_INI_TEMPLATE, encoding='utf-8')
                    installed_rs = True
                    self._log('AUTO', f'Step 3：已自动生成 ReShade.ini -> {ini_dst}')
                self._set_step('reshade', '✓ 已自动补齐' if installed_rs else '✓ 已安装', 'ok')

                # Step 4: Auto-sync CodLive.addon64 + CodLive.fx
                self._set_step('addon', '检测中...', 'run')
                addon_dst = gdir / 'CodLive.addon64'
                fx_dst = gdir / 'CodLive.fx'
                synced = False
                if (not addon_dst.is_file()) or (sha256_file(addon_dst) != sha256_file(BUILD_ADDON)):
                    if game_is_up:
                        self._log('AUTO', '提示：游戏正在运行，跳过覆盖占用中的 CodLive.addon64')
                    else:
                        shutil.copy2(BUILD_ADDON, addon_dst)
                        synced = True
                        self._log('AUTO', f'Step 4：已自动同步 CodLive.addon64 -> {addon_dst}')
                if (not fx_dst.is_file()) or (sha256_file(fx_dst) != sha256_file(SRC_FX)):
                    shutil.copy2(SRC_FX, fx_dst)
                    synced = True
                    self._log('AUTO', f'Step 4：已自动同步 CodLive.fx -> {fx_dst}')
                self._set_step('addon', '✓ 已自动同步' if synced else '✓ 已同步', 'ok')

                # Step 5: Prepare capture dir & clean stale services
                self._set_step('prep', '准备中...', 'run')
                cap_dir.mkdir(parents=True, exist_ok=True)
                if self.running:
                    self.stop_stack()
                killed = process_singleton.kill_matching_scripts(
                    ['live_buffers_worker.py', 'cod_live_host.py', 'cod_overlay.py']
                )
                if killed:
                    self._log('AUTO', f'Step 5：已清理旧残留 F8 进程 PID={killed}')
                self._set_step('prep', '✓ 已就绪', 'ok')
                self._log('AUTO', f'Step 5 通过：捕获目录 {cap_dir}')

                # Step 6: Start F8 3-process preview stack
                self._set_step('stack', '启动中...', 'run')
                py = find_python()
                env = {'COD_LIVE_CAPTURE_DIR': str(cap_dir)}
                self._spawn('WORKER', [py, '-u', 'live_buffers_worker.py'], env=env)
                self._spawn('HOST', [py, '-u', 'cod_live_host.py', '--light', '--fps', fps_val], env=env)
                ov_args = [py, '-u', 'cod_overlay.py', '--check-key', check_key_val]
                if start_hidden_val:
                    ov_args.append('--hidden')
                self._spawn('OVERLAY', ov_args, env=env)
                time.sleep(1.0)
                dead = [k for k, p in self.procs.items() if p.poll() is not None]
                if dead:
                    self._set_step('stack', f'✗ {dead[0]} 退出', 'err')
                    self._log('AUTO', f'终止：子进程异常退出：{dead}')
                    self.stop_stack()
                    return
                self.running = True
                self._post_ui(lambda: self.svc_badge.configure(text='● F8 三件套运行中', fg=MINT))
                self._set_step('stack', '✓ 三件套已启动', 'ok')
                self._log('AUTO', 'Step 6 通过：WORKER + HOST + OVERLAY 全部健康运行')

                # Step 7: Launch Steam COD HQ (Steam-Cod explorer URI pattern)
                self._set_step('game', '检测游戏...', 'run')
                if not do_launch:
                    self._set_step('game', '✓ 已跳过拉起', 'ok')
                    self._log('AUTO', 'Step 7：未勾选自动拉起游戏，全部准备就绪！')
                    return

                running_pids = find_running_cod_pids()
                if running_pids['sp26-cod.exe'] or running_pids['cod.exe']:
                    pid = running_pids['sp26-cod.exe'] or running_pids['cod.exe']
                    self._set_step('game', f'✓ 已运行 PID {pid}', 'ok')
                    self._log('AUTO', f'Step 7：检测到游戏已在运行 (PID={pid})，切回游戏按 F8 即可呼出面板！')
                else:
                    self._log('AUTO', 'Step 7：正在通过 explorer.exe 唤起 Steam 启动 COD HQ (AppID 1938090)...')
                    # Same elevation-safe pattern as GraphicsDebugger-Steam-Cod/tools/run-steam-cod.bat
                    subprocess.Popen(['explorer.exe', 'steam://rungameid/1938090'])
                    self._set_step('game', '✓ 已唤起 Steam', 'ok')
                    self._log('AUTO', '全部步骤完成！等待游戏进入场景后按 F8 呼出 7 路真实渲染缓冲面板。')
            except Exception as exc:
                self._log('AUTO', f'流水线异常：{exc}')
            finally:
                self.busy_task = False
                self._post_ui(lambda: self.auto_btn.configure(
                    state='normal', text='▶  一键检测、自动补齐并启动游戏'
                ))

        threading.Thread(target=_pipeline, daemon=True).start()

    def stop_stack(self):
        if not self.procs:
            self.running = False
            self._post_ui(lambda: self.svc_badge.configure(text='● 服务未启动', fg=MUTED))
            return
        self._log('SYSTEM', '正在停止全部 F8 后台服务...')
        for name, p in list(self.procs.items()):
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        p.kill()
            except Exception as exc:
                self._log(name, f'停止异常: {exc}')
        self.procs.clear()
        process_singleton.kill_matching_scripts(
            ['live_buffers_worker.py', 'cod_live_host.py', 'cod_overlay.py']
        )
        self.running = False
        self._post_ui(lambda: self.svc_badge.configure(text='● 服务已停止', fg=MUTED))
        self._set_step('stack', '已停止', 'muted')
        self._log('SYSTEM', '全部 F8 后台服务已清理。')

    def restore_game_dir(self, *, silent=False):
        """Safely remove ReShade/Addon files deployed by this launcher."""
        gdir = Path(self.game_dir_var.get().strip())
        if not gdir.is_dir():
            return False
        if not silent:
            pids = find_running_cod_pids()
            if pids['cod.exe'] or pids['sp26-cod.exe']:
                messagebox.showwarning('无法还原', '检测到游戏正在运行，请先关闭游戏后再还原目录。')
                return False
            if not messagebox.askyesno('确认还原', f'将从以下目录移除 dxgi.dll、ReShade.ini、CodLive.addon64、CodLive.fx：\n{gdir}\n\n确认继续？'):
                return False
        removed = []
        for fn in ('dxgi.dll', 'ReShade.ini', 'CodLive.addon64', 'CodLive.fx', 'ReShade.log', 'cod_live_addon.log'):
            p = gdir / fn
            if p.is_file():
                try:
                    p.unlink()
                    removed.append(fn)
                except OSError as exc:
                    self._log('RESTORE', f'移除 {fn} 失败：{exc}')
        self._log('RESTORE', f'已还原游戏目录，移除：{removed or "无"}')
        self.refresh_step_preview()
        return True

    def export_html_desktop_ui(self, open_browser=True):
        try:
            import perf_snapshot
            html_path = perf_snapshot.export_html_report()
            self._log('HTML', f'已导出单文件 HTML 报告至桌面 -> {html_path}')
            if open_browser and '--smoke' not in sys.argv and os.name == 'nt':
                os.startfile(str(html_path))
        except Exception as exc:
            self._log('HTML', f'导出 HTML 报告失败：{exc}')

    def export_snapshot_ui(self):
        try:
            import perf_snapshot
            dst = perf_snapshot.export_snapshot()
            self._log('SNAP', f'已导出性能快照目录 -> {dst} (含 report.html)')
        except Exception as exc:
            self._log('SNAP', f'导出快照失败：{exc}')

    def run_verification(self):
        if self.busy_task:
            self._log('SYSTEM', '已有任务在执行，请稍候...')
            return
        self.busy_task = True
        py = find_python()
        self._log('TEST', '运行自包含性能缓冲、F8 叠加层与 Watchdog 回归测试...')

        def _worker():
            try:
                rc = self._run_sync_cmd('TEST', ['cmd', '/c', f'"{py}" tests\\test_perf_buffers.py && "{py}" tests\\cod_overlay.py && "{py}" -m unittest tests\\test_guard.py'])
                self._log('TEST', f'离线校验结束 (exit={rc})')
            finally:
                self.busy_task = False

        threading.Thread(target=_worker, daemon=True).start()

    def _update_channel_cards(self):
        try:
            st = json.loads(STATE_JSON.read_text(encoding='utf-8'))
            age = time.time() - float(st.get('updated', 0))
            fresh = age <= 4.0
            items = st.get('items') or {}
            perf = st.get('perf') or {}
            fw, fh = st.get('full_w', 0), st.get('full_h', 0)
            res_txt = f'{fw}x{fh}' if fw and fh else '动态'
            draws = perf.get('draws', 0) + perf.get('draws_indexed', 0) + perf.get('indirect', 0)
            vram = perf.get('rt_vram_mb', 0.0)
            mt = perf.get('micro_tri_pct', 0.0)
            self.mon_meta.configure(
                text=f"res={res_txt} · Draw={draws} · RT={vram:.1f}MB · 微三角={mt:.1f}% · age={age:.1f}s",
                fg=MINT if fresh else GOLD,
            )
            for cid, _cname, role_tag in CORE_CHANNELS:
                s_lbl, d_lbl = self.ch_cards[cid]
                ent = items.get(cid)
                if ent and fresh:
                    status = ent.get('status', '真实捕获')
                    color = MINT if status == '真实捕获' else GOLD
                    s_lbl.configure(text=status, fg=color)
                    d_lbl.configure(text=(ent.get('note') or role_tag)[:30], fg=FG)
                else:
                    s_lbl.configure(text='等待捕获' if self.running else '未输出', fg=MUTED)
                    d_lbl.configure(text=role_tag, fg=MUTED)
        except Exception:
            self.mon_meta.configure(text='暂无 live_buffers/state.json（等待游戏捕获）', fg=MUTED)

    def _poll_loop(self):
        # Drain UI callbacks safely on main thread (Python 3.14 Tk thread-safety)
        while True:
            try:
                fn = self.ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass

        batch = []
        while True:
            try:
                batch.append(self.log_q.get_nowait())
            except queue.Empty:
                break
        if batch:
            self.log_box.configure(state='normal')
            self.log_box.insert('end', ''.join(batch))
            self.log_box.see('end')
            self.log_box.configure(state='disabled')

        if self.running and self.procs and all(p.poll() is not None for p in self.procs.values()):
            self.running = False
            self.svc_badge.configure(text='● 服务已退出', fg=GOLD)

        # Periodically track cod.exe / sp26-cod.exe heartbeat (every 2.5s)
        now = time.monotonic()
        if now - self._last_proc_poll >= 2.5:
            self._last_proc_poll = now
            pids = find_running_cod_pids()
            if pids['sp26-cod.exe']:
                self.game_badge.configure(text=f"● sp26-cod.exe (PID {pids['sp26-cod.exe']})", fg=MINT)
            elif pids['cod.exe']:
                self.game_badge.configure(text=f"● cod.exe (PID {pids['cod.exe']})", fg=GOLD)
            else:
                self.game_badge.configure(text='● 游戏未运行', fg=MUTED)

        self._update_channel_cards()
        self.root.after(400, self._poll_loop)

    def on_close(self):
        self.stop_stack()
        self.root.destroy()


def main():
    root = tk.Tk()
    app = F8LauncherApp(root)
    if '--smoke' in sys.argv:
        root.update()
        app.refresh_step_preview()
        app._update_channel_cards()
        print('F8_LAUNCHER_GUI_SMOKE_OK', flush=True)
        root.after(200, app.on_close)
    elif '--autostart-services' in sys.argv:
        root.after(250, lambda: app.one_click_launch(launch_game_override=False))
    root.mainloop()


if __name__ == '__main__':
    main()
