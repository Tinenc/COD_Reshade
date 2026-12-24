# Embedded Python 3.6 and bundled Qt exercise. No capture or target required.
import sys,os,time,json
from pathlib import Path
root=Path.cwd().parents[2]
sys.path.insert(0,str(root))
from PySide2 import QtCore,QtWidgets
import studio_preview as ext
app=QtWidgets.QApplication([])
panel=ext.make_view()
panel.refresh()
start=time.monotonic()
ids=[]
for i in [0]+list(range(1,25))+[0]:
    panel.menu.setCurrentIndex(i)
    prev=panel.number
    while panel.number<=prev:
        if time.monotonic()-start>25:raise RuntimeError('No new studio frame')
        panel.refresh()
        app.processEvents()
        time.sleep(.012)
    pm=panel.image.pixmap()
    assert pm and not pm.isNull() and pm.width()==960
    if i==0 and not ids:assert pm.save('../qt.png')
    if i==17:assert pm.save('../qt-normal.png')
    ids.append(panel.number)
panel.close()
print(ids)
with open('../qt.json','w') as f:json.dump(dict(frames=ids,qt=QtCore.qVersion(),python=sys.version),f)
