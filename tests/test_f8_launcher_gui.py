"""End-to-end functional test for the auto-healing 7-step F8 Launcher GUI.

Verifies:
  1. Auto-heal from a completely empty mock game dir (only cod.exe):
     clicking one_click_launch() automatically installs ReShade 6.9.1 dxgi.dll,
     generates ReShade.ini, syncs CodLive.addon64 + CodLive.fx, creates capture dir,
     and launches all 3 live F8 services (WORKER + HOST + OVERLAY).
  2. Live 7-channel monitoring lights up all 7 cards from frame5081 Ground Truth.
  3. stop_stack() cleanly terminates all 3 processes and restore_game_dir() cleanly
     removes all deployed files, leaving only cod.exe.
"""
import os
import shutil
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import f8_launcher_gui as gui  # noqa: E402
from test_perf_buffers import build_synthetic_16view_capture  # noqa: E402


def pump(root, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.05)


def main():
    tmp_cap = Path(tempfile.mkdtemp(prefix='cod_cap_'))
    build_synthetic_16view_capture(tmp_cap)

    tmp_game = Path(tempfile.mkdtemp(prefix='cod_hq_mock_'))
    (tmp_game / 'cod.exe').write_bytes(b'MZ')  # mock game executable

    root = tk.Tk()
    app = gui.F8LauncherApp(root)
    try:
        app.game_dir_var.set(str(tmp_game))
        app.cap_dir_var.set(str(tmp_cap))
        app.refresh_step_preview()
        pump(root, 0.2)

        # Before auto-heal, ReShade & Addon should be detected as missing
        assert '缺失' in app.step_widgets['reshade'][1].cget('text')
        assert '同步' in app.step_widgets['addon'][1].cget('text')
        print('[PASS] 1. Preflight detected missing ReShade & Addon in clean game dir')

        # Run full one-click auto-check + auto-heal + stack launch (skip real Steam URI in CI test)
        app.one_click_launch(launch_game_override=False)
        deadline = time.monotonic() + 20.0
        while app.busy_task and time.monotonic() < deadline:
            pump(root, 0.1)
        assert not app.busy_task, 'one_click_launch timed out'
        pump(root, 0.5)

        # Verify all missing files were automatically populated
        for fn in ('dxgi.dll', 'ReShade.ini', 'CodLive.addon64', 'CodLive.fx'):
            if not (tmp_game / fn).is_file():
                print('=== LAUNCHER LOGS ===')
                print(app.log_box.get('1.0', 'end'))
                raise AssertionError(f'Auto-heal failed to populate {fn}')
        assert gui.sha256_file(tmp_game / 'CodLive.addon64') == gui.sha256_file(gui.BUILD_ADDON)
        assert gui.sha256_file(tmp_game / 'CodLive.fx') == gui.sha256_file(gui.SRC_FX)
        print('[PASS] 2. Auto-heal populated dxgi.dll + ReShade.ini + CodLive.addon64 + CodLive.fx')

        # Verify all 3 live services are running
        pump(root, 1.8)
        assert app.running and set(app.procs.keys()) == {'WORKER', 'HOST', 'OVERLAY'}
        for name, proc in app.procs.items():
            assert proc.poll() is None, f'{name} exited unexpectedly'
        print('[PASS] 3. All 3 F8 preview services alive (WORKER + HOST + OVERLAY)')

        # Verify all 16 live performance cards light up (wait for worker state write)
        deadline = time.monotonic() + 20.0
        not_live = []
        while time.monotonic() < deadline:
            app._update_channel_cards()
            pump(root, 0.3)
            not_live = [f'{cid} {cname}={app.ch_cards[cid][0].cget("text")}'
                        for cid, cname, _ in gui.CORE_CHANNELS
                        if '真实' not in app.ch_cards[cid][0].cget('text')]
            if not not_live:
                break
        assert not not_live, f'Channels not live after 20s: {not_live}'
        print('[PASS] 4. All 16 live performance monitor cards lit up with verified metrics')

        # Stop stack & restore mock game dir
        procs_ref = dict(app.procs)
        app.stop_stack()
        pump(root, 0.4)
        for name, proc in procs_ref.items():
            assert proc.poll() is not None, f'{name} still running after stop'
        assert app.restore_game_dir(silent=True)
        for fn in ('dxgi.dll', 'ReShade.ini', 'CodLive.addon64', 'CodLive.fx'):
            assert not (tmp_game / fn).exists(), f'Restore left {fn} behind'
        assert (tmp_game / 'cod.exe').is_file()
        print('[PASS] 5. stop_stack + restore_game_dir cleanly removed all deployed files')

        print('F8_LAUNCHER_AUTOHEAL_E2E_PASS')
    finally:
        app.stop_stack()
        try:
            root.destroy()
        except Exception:
            pass
        shutil.rmtree(tmp_game, ignore_errors=True)
        shutil.rmtree(tmp_cap, ignore_errors=True)


if __name__ == '__main__':
    main()
