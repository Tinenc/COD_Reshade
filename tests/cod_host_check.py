# Executed by --ui-python in the test-only application profile (COD source).
# COD_HOST_EXPECT_OFFLINE=1 (default): after ~17s the host has stopped and the
# preview must report 已断开. Set 0 to finish as soon as 12 live frames arrived.
import os, sys, json, traceback, time
from PySide2 import QtCore, QtWidgets


def check_studio():
    try:
        dest = os.environ['STUDIO_VERIFY_PATH']
        expect_offline = os.environ.get('COD_HOST_EXPECT_OFFLINE', '1') != '0'

        def save(data):
            with open(dest, 'w', encoding='utf8') as f:
                json.dump(data, f)

        save({'phase': 'start', 'loaded': list(pyrenderdoc.Extensions().GetLoadedExtensions()),
              'source': os.environ.get('MATERIAL_STUDIO_SOURCE')})
        import studio_preview
        samples = []
        timer = QtCore.QTimer(QtWidgets.QApplication.instance())
        start = time.time()

        def finish():
            timer.stop()
            w = studio_preview.window
            if w is not None:
                w.close()
            QtCore.QCoreApplication.quit()
            QtWidgets.QApplication.exit(0)

        def poll():
            try:
                w = studio_preview.window
                if w is not None and w.number and (not samples or w.number > samples[-1]):
                    samples.append(w.number)
                    if len(samples) == 1:
                        w.grab().save(os.path.join(os.path.dirname(dest), 'host.png'))
                    w.menu.setCurrentIndex(len(samples) % 25)
                    save({'frames': samples,
                          'loaded': list(pyrenderdoc.Extensions().GetLoadedExtensions()),
                          'pid': os.getpid(),
                          'source': os.environ.get('MATERIAL_STUDIO_SOURCE'),
                          'label': w.label.text()})
                done = (len(samples) >= 12 or (expect_offline and len(samples) >= 1)) and \
                       (not expect_offline or time.time() - start > 22)
                if w is not None and done:
                    text = w.label.text()
                    if expect_offline:
                        w.grab().save(os.path.join(os.path.dirname(dest), 'host_offline.png'))
                    w.menu.setCurrentIndex(0)
                    w.refresh()
                    w.grab().save(os.path.join(os.path.dirname(dest), 'host_overview.png'))
                    save({'frames': samples,
                          'loaded': list(pyrenderdoc.Extensions().GetLoadedExtensions()),
                          'pid': os.getpid(),
                          'source': os.environ.get('MATERIAL_STUDIO_SOURCE'),
                          'label': text, 'offline': bool(expect_offline)})
                    finish()
            except Exception:
                save({'error': traceback.format_exc()})
                finish()

        timer.timeout.connect(poll)
        timer.start(110)
        studio_preview.test_timer = timer
        QtCore.QTimer.singleShot(27000, finish)
    except Exception:
        with open(os.environ['STUDIO_VERIFY_PATH'], 'w') as f:
            json.dump({'error': traceback.format_exc()}, f)
        QtWidgets.QApplication.closeAllWindows()


pyrenderdoc.Extensions().GetMiniQtHelper().InvokeOntoUIThread(check_studio)
