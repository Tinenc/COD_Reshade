# Executed by --ui-python in the test-only application profile.
import os,sys,json,traceback
from PySide2 import QtCore,QtWidgets
def check_studio():
    try:
        dest=os.environ['STUDIO_VERIFY_PATH']
        def save(data):
            with open(dest,'w',encoding='utf8') as f:json.dump(data,f)
        save({'phase':'start','loaded':list(pyrenderdoc.Extensions().GetLoadedExtensions())})
        import studio_preview
        samples=[]
        timer=QtCore.QTimer(QtWidgets.QApplication.instance())
        def poll():
            try:
                w=studio_preview.window
                if w is not None and w.number and (not samples or w.number>samples[-1]):
                    samples.append(w.number)
                    if len(samples)==1:w.grab().save(os.path.join(os.path.dirname(dest),'host.png'))
                    w.menu.setCurrentIndex(len(samples)%25)
                    save({'frames':samples,'loaded':list(pyrenderdoc.Extensions().GetLoadedExtensions()),'pid':os.getpid()})
                if len(samples)>=26:
                    timer.stop()
                    QtWidgets.QApplication.closeAllWindows()
            except Exception:
                save({'error':traceback.format_exc()})
                timer.stop()
                QtWidgets.QApplication.closeAllWindows()
        timer.timeout.connect(poll)
        timer.start(110)
        studio_preview.test_timer=timer
        QtCore.QTimer.singleShot(17000,QtWidgets.QApplication.closeAllWindows)
    except Exception:
        with open(os.environ['STUDIO_VERIFY_PATH'],'w') as f:json.dump({'error':traceback.format_exc()},f)
        QtWidgets.QApplication.closeAllWindows()
pyrenderdoc.Extensions().GetMiniQtHelper().InvokeOntoUIThread(check_studio)
