"""TinecmaTool UI: Material Studio test feed or the COD HQ live feed.

Source is chosen with MATERIAL_STUDIO_SOURCE=studio|cod (default studio).
The COD feed reads Local\\COD_HQLiveV1; the client frame number comes from the
DXGI proxy Present counter and pixels come from the external capture host.
Disconnected state is explicit: the preview never falls back to the studio feed.
"""
import os
from .stream import Feed, meta

window = None

COD_PLACEHOLDER = '待定位 · 尚无 COD HQ 输入'
COD_BANNER = 'COD HQ 数据源已断开'


def _source():
    return 'cod' if os.environ.get('MATERIAL_STUDIO_SOURCE', 'studio').lower() == 'cod' else 'studio'


def make_view():
    from PySide2 import QtCore, QtGui, QtWidgets
    if _source() == 'cod':
        return _make_cod_view(QtCore, QtGui, QtWidgets)
    return _make_studio_view(QtCore, QtGui, QtWidgets)


def _make_studio_view(QtCore, QtGui, QtWidgets):
    class Canvas(QtWidgets.QLabel):
        def mousePressEvent(self, e):
            if not menu.currentIndex():
                x = e.x() * 4 // 960
                y = e.y() * 4 // 544
                if 0 <= x < 4 and 0 <= y < 4:
                    menu.setCurrentIndex(meta['grid'][y * 4 + x])
            else:
                menu.setCurrentIndex(0)

    class Panel(QtWidgets.QWidget):
        def __init__(self):
            super(Panel, self).__init__()
            self.setWindowTitle('Material Studio  /  D3D12 WARP')
            self.setStyleSheet(
                'QWidget{background:#121920;color:#e9eff1;font-size:14px} '
                'QComboBox,QPushButton{background:#25333f;padding:6px;border-radius:3px}')
            self.feed = Feed()
            self.number = 0
            self.timer = QtCore.QTimer(self)
            self.timer.timeout.connect(self.refresh)

        def refresh(self):
            row = self.feed.read()
            if not row:
                if not self.feed.online:
                    self.number = 0
                    view.setText('等待本地测试程序    ·    Open_Live.cmd')
                    label.setText('等待数据')
                return
            self.number, data = row
            atlas = QtGui.QImage(data, 2880, 1088, 2880 * 4, QtGui.QImage.Format_RGBA8888)

            def source(k):
                return QtCore.QRect((k - 1) % 6 * 480, (k - 1) // 6 * 272, 480, 272)

            pix = QtGui.QPixmap(960, 544)
            painter = QtGui.QPainter(pix)
            try:
                channel = menu.currentIndex()
                painter.drawImage(pix.rect(), atlas, source(channel or 11))
                if channel == 0:
                    painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 10))
                    for j, c in enumerate(meta['grid']):
                        if not c:
                            continue
                        x, y = j % 4 * 240, j // 4 * 136
                        rect = QtCore.QRect(x, y, 240, 136)
                        painter.drawImage(rect, atlas, source(c))
                        painter.fillRect(x, y + 110, 240, 26, QtGui.QColor(5, 12, 18, 215))
                        painter.setPen(QtGui.QColor('#10151b'))
                        painter.drawRect(rect.adjusted(0, 0, -1, -1))
                        painter.setPen(QtGui.QColor('#ffef52'))
                        painter.drawText(x + 9, y + 128, meta['names'][c])
            finally:
                painter.end()
            view.setPixmap(pix)
            label.setText('D3D12 WARP    /    本地测试    ·    #%d' % self.number)

        def showEvent(self, event):
            self.timer.start(66)
            super(Panel, self).showEvent(event)

        def closeEvent(self, event):
            self.timer.stop()
            self.feed.close()
            super(Panel, self).closeEvent(event)

    panel = Panel()
    column = QtWidgets.QVBoxLayout(panel)
    bar = QtWidgets.QHBoxLayout()
    menu = QtWidgets.QComboBox()
    menu.addItems([n + '   /   ' + meta['english'][i] for i, n in enumerate(meta['names'])])
    label = QtWidgets.QLabel('等待数据')
    back = QtWidgets.QPushButton('返回总览')
    back.clicked.connect(lambda: menu.setCurrentIndex(0))
    bar.addWidget(menu)
    bar.addStretch()
    bar.addWidget(label)
    bar.addWidget(back)
    column.addLayout(bar)
    view = Canvas()
    view.setAlignment(QtCore.Qt.AlignCenter)
    view.setFixedSize(960, 544)
    column.addWidget(view)
    panel.setFixedSize(panel.sizeHint())
    panel.menu = menu
    panel.image = view
    panel.label = label
    return panel


def _make_cod_view(QtCore, QtGui, QtWidgets):
    from .cod import CodFeed
    from . import live_channels

    class Canvas(QtWidgets.QWidget):
        def __init__(self):
            super(Canvas, self).__init__()
            self._pix = None
            self.setMinimumSize(640, 360)
            self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

        def setPixmap(self, pix):
            self._pix = pix
            self.update()

        def _image_rect(self):
            if self._pix is None:
                return QtCore.QRect(0, 0, self.width(), self.height())
            sz = self._pix.size().scaled(self.size(), QtCore.Qt.KeepAspectRatio)
            return QtCore.QRect((self.width() - sz.width()) // 2,
                                (self.height() - sz.height()) // 2,
                                sz.width(), sz.height())

        def paintEvent(self, event):
            painter = QtGui.QPainter(self)
            try:
                painter.fillRect(self.rect(), QtGui.QColor('#0d141c'))
                if self._pix is not None:
                    painter.drawPixmap(self._image_rect(), self._pix)
            finally:
                painter.end()

        def mousePressEvent(self, e):
            r = self._image_rect()
            if not menu.currentIndex():
                if not r.contains(e.pos()):
                    return
                x = max(0, min(3, (e.x() - r.x()) * 4 // max(1, r.width())))
                y = max(0, min(3, (e.y() - r.y()) * 4 // max(1, r.height())))
                menu.setCurrentIndex(meta['grid'][y * 4 + x])
            else:
                menu.setCurrentIndex(0)

    class Panel(QtWidgets.QWidget):
        def __init__(self):
            super(Panel, self).__init__()
            self.setWindowTitle('COD HQ Live  /  TinecmaTool  /  外部窗口捕获')
            self.setStyleSheet(
                'QWidget{background:#121920;color:#e9eff1;font-size:14px} '
                'QComboBox,QPushButton{background:#25333f;padding:6px;border-radius:3px}')
            self.feed = CodFeed()
            self.number = 0          # displayed client frame
            self.pixels = None       # latest 480x272 RGBA bytes
            self.painted_serial = -1
            self.channel_cache = {}
            self.cache_key = None
            self.timer = QtCore.QTimer(self)
            self.timer.timeout.connect(self.refresh)

        def _channel_pixmap(self, channel, frame):
            real = live_channels.real_channel_path(channel) if channel not in (0, 4) else None
            if real is not None:
                try:
                    key = ('real', channel, real.stat().st_mtime_ns, real.stat().st_size)
                except OSError:
                    key = ('real', channel, 0, 0)
            else:
                key = ('derived', channel, frame)
            if key in self.channel_cache:
                return self.channel_cache[key]
            pix = None
            try:
                path = real or live_channels.channel_path(channel, frame)
                if path is not None:
                    loaded = QtGui.QPixmap(str(path))
                    if not loaded.isNull():
                        pix = loaded
            except Exception:
                pix = None
            # keep derived entries bounded to the current frame; real captures stay cached
            if self.cache_key != frame:
                self.channel_cache = {k: v for k, v in self.channel_cache.items() if k[0] == 'real'}
                self.cache_key = frame
            self.channel_cache[key] = pix
            return pix

        def _paint_placeholder(self, painter, text, sub=''):
            pix_rect = QtCore.QRect(0, 0, 960, 544)
            painter.fillRect(pix_rect, QtGui.QColor('#111b26'))
            painter.setPen(QtGui.QColor('#f0f6fb'))
            painter.setFont(QtGui.QFont('Microsoft YaHei UI', 14, QtGui.QFont.Bold))
            painter.drawText(pix_rect.adjusted(0, -18, 0, -18), QtCore.Qt.AlignCenter, text)
            if sub:
                painter.setPen(QtGui.QColor('#bfd1de'))
                painter.setFont(QtGui.QFont('Microsoft YaHei UI', 11))
                painter.drawText(pix_rect.adjusted(0, 34, 0, 34), QtCore.Qt.AlignCenter, sub)

        def _paint_banner(self, painter, text, color):
            painter.fillRect(0, 0, 960, 36, QtGui.QColor(8, 14, 22, 240))
            painter.fillRect(0, 34, 960, 2, QtGui.QColor('#4f6b84'))
            painter.setPen(QtGui.QColor(color))
            painter.setFont(QtGui.QFont('Microsoft YaHei UI', 12, QtGui.QFont.Bold))
            painter.drawText(14, 24, text)

        def refresh(self):
            row = self.feed.read()
            if row:
                self.number, self.pixels, self.painted_serial = row
            status = self.feed.status_only()
            live = bool(status['pixel_fresh'])
            frozen = bool(status.get('frozen'))
            client_only = bool(status['client_fresh'] and not status['pixel_fresh'])
            if live and status['client_fresh']:
                self.number = status['client_frame']
            elif self.pixels is None and status['client_fresh']:
                self.number = status['client_frame']
            # labels
            if frozen:
                label.setText('COD HQ    /    画面冻结    ·    最后帧 #%d' % self.number)
                label.setStyleSheet('color:#ff9696')
            elif live:
                label.setText('COD HQ    /    实时    ·    客户端帧号 #%d' % self.number)
                label.setStyleSheet('color:#9fe0a8')
            elif self.pixels is not None or status.get('ever_pixel'):
                label.setText('COD HQ    /    数据源已断开    ·    最后帧 #%d' % self.number)
                label.setStyleSheet('color:#ff9b6a')
            elif client_only:
                label.setText('COD HQ    /    已连接，等待画面    ·    客户端帧号 #%d' % status['client_frame'])
                label.setStyleSheet('color:#ffdd82')
            else:
                label.setText('等待 COD HQ 数据源')
                label.setStyleSheet('color:#9aa8b0')

            img = None
            if self.pixels is not None:
                img = QtGui.QImage(self.pixels, 480, 272, 480 * 4, QtGui.QImage.Format_RGBA8888)
            pix = QtGui.QPixmap(960, 544)
            painter = QtGui.QPainter(pix)
            try:
                channel = menu.currentIndex()
                entry = live_channels.channel_info(channel)
                live_state = live_channels.state()
                frame = live_state.get('frame')
                channel_pix = self._channel_pixmap(channel, frame) if channel not in (4, 0) else None
                if channel == 4 and img is None:
                    self._paint_placeholder(painter, '等待 COD HQ 实时画面', '（先运行游戏，再启动 Open_COD_Live.cmd）')
                elif channel not in (0, 4) and channel_pix is None:
                    self._paint_placeholder(painter, '等待 COD HQ 实时画面', '（先运行游戏，再启动 Open_COD_Live.cmd）')
                elif channel == 4:
                    painter.drawImage(QtCore.QRect(0, 0, 960, 544), img)
                    painter.fillRect(0, 496, 960, 48, QtGui.QColor(10, 20, 31, 240))
                    painter.fillRect(0, 496, 960, 2, QtGui.QColor('#4f6b84'))
                    painter.setPen(QtGui.QColor('#ffe26a'))
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 12, QtGui.QFont.Bold))
                    painter.drawText(14, 527, '最终图像    /    Final Image  ·  实时')
                    painter.setPen(QtGui.QColor('#e8f1f7'))
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 11))
                    painter.drawText(610, 527, 'COD HQ 实时最终画面 · 0 返回')
                elif channel == 0:
                    # live final image as the scene base when available; real/derived cells still show offline
                    if img is not None:
                        painter.drawImage(QtCore.QRect(0, 0, 960, 544), img)
                    else:
                        painter.fillRect(QtCore.QRect(0, 0, 960, 544), QtGui.QColor('#111b26'))
                    for j, c in enumerate(meta['grid']):
                        if not c:
                            continue  # centre hole keeps the live scene base
                        x, y = j % 4 * 240, j // 4 * 136
                        rect = QtCore.QRect(x, y, 240, 136)
                        cp = self._channel_pixmap(c, frame)
                        if cp is not None:
                            ci = live_channels.channel_info(c)
                            badge = (ci.get('status') or '真实捕获') if ci.get('real') else '实时推导'
                            painter.drawPixmap(rect, cp)
                            painter.fillRect(x + 164, y + 5, 68, 20, QtGui.QColor(8, 14, 22, 232))
                            painter.setPen(QtGui.QColor('#ffe26a') if ci.get('real') else QtGui.QColor('#96ffac'))
                            painter.setFont(QtGui.QFont('Microsoft YaHei UI', 9, QtGui.QFont.Bold))
                            painter.drawText(x + 170, y + 20, badge)
                        else:
                            painter.fillRect(rect, QtGui.QColor('#1a2736'))
                            painter.setPen(QtGui.QColor('#e4eef7'))
                            painter.setFont(QtGui.QFont('Microsoft YaHei UI', 12, QtGui.QFont.Bold))
                            painter.drawText(rect.adjusted(0, 0, 0, -26), QtCore.Qt.AlignCenter, '等待实时推导')
                            painter.setPen(QtGui.QColor('#a9bfd1'))
                            painter.setFont(QtGui.QFont('Microsoft YaHei UI', 9))
                            painter.drawText(rect.adjusted(0, 26, 0, -26), QtCore.Qt.AlignCenter, '捕获主机启动后生成')
                        painter.setPen(QtGui.QPen(QtGui.QColor('#5c7a92'), 2))
                        painter.drawRect(rect.adjusted(1, 1, -1, -1))
                        painter.fillRect(x + 1, y + 108, 238, 27, QtGui.QColor(8, 15, 24, 240))
                        painter.setPen(QtGui.QColor('#f2f8fc'))
                        painter.setFont(QtGui.QFont('Microsoft YaHei UI', 10, QtGui.QFont.Bold))
                        painter.drawText(x + 9, y + 127, meta['names'][c])
                        painter.setPen(QtGui.QColor('#ffe26a'))
                        painter.setFont(QtGui.QFont('Microsoft YaHei UI', 9))
                        painter.drawText(x + 206, y + 126, '%02d' % c)
                elif channel_pix is not None:
                    is_real = bool(entry.get('real'))
                    real_tag = entry.get('status') or '真实捕获'
                    painter.drawPixmap(QtCore.QRect(0, 0, 960, 544), channel_pix)
                    painter.fillRect(0, 0, 960, 36, QtGui.QColor(8, 14, 22, 238))
                    painter.fillRect(0, 34, 960, 2, QtGui.QColor('#4f6b84'))
                    painter.setPen(QtGui.QColor('#ffe26a') if is_real else QtGui.QColor('#96ffac'))
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 12, QtGui.QFont.Bold))
                    painter.drawText(14, 24, real_tag if is_real else '实时推导')
                    painter.setPen(QtGui.QColor('#e8f1f7'))
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 11))
                    painter.drawText(100, 24, '%s    /    %s' % (meta['names'][channel], meta['english'][channel]))
                    painter.fillRect(0, 496, 960, 48, QtGui.QColor(10, 20, 31, 240))
                    painter.fillRect(0, 496, 960, 2, QtGui.QColor('#4f6b84'))
                    painter.setPen(QtGui.QColor('#ffe26a'))
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 11, QtGui.QFont.Bold))
                    painter.drawText(14, 513, ('真实捕获 · ' if is_real else '基于当前最终图像 · ') + entry.get('title', ''))
                    painter.setPen(QtGui.QColor('#bfd1de'))
                    painter.setFont(QtGui.QFont('Microsoft YaHei UI', 10))
                    painter.drawText(14, 532, entry.get('note', ''))
                    painter.drawText(720, 527, ((real_tag + ' · 非实时') if is_real else '实时推导') + ' · 0 返回')
                else:
                    title = '%s    /    %s' % (meta['names'][channel], meta['english'][channel])
                    sub = '等待实时推导 · 捕获主机启动后生成'
                    if entry.get('title'):
                        sub += '    ·    ' + entry['title']
                    self._paint_placeholder(painter, title, sub)
                if frozen or not live:
                    if frozen:
                        self._paint_banner(painter,
                                           'COD HQ 画面冻结 · 连续两帧像素相同 · 最后帧 #%d' % self.number,
                                           '#ff9696')
                    elif self.pixels is not None or status.get('ever_pixel'):
                        self._paint_banner(painter,
                                           '%s · 最后显示客户端帧号 #%d' % (COD_BANNER, self.number), '#ffa276')
                    elif client_only:
                        self._paint_banner(painter, 'COD HQ 已连接 · 等待外部捕获画面帧', '#ffe284')
                    else:
                        self._paint_banner(painter, '等待 COD HQ 数据源', '#d6e2ec')
            finally:
                painter.end()
            view.setPixmap(pix)

        def showEvent(self, event):
            self.timer.start(66)
            super(Panel, self).showEvent(event)

        def closeEvent(self, event):
            self.timer.stop()
            self.feed.close()
            super(Panel, self).closeEvent(event)

    panel = Panel()
    column = QtWidgets.QVBoxLayout(panel)
    bar = QtWidgets.QHBoxLayout()
    menu = QtWidgets.QComboBox()
    menu.addItems([n + '   /   ' + meta['english'][i] for i, n in enumerate(meta['names'])])
    label = QtWidgets.QLabel('等待 COD HQ 数据源')
    back = QtWidgets.QPushButton('返回总览')
    back.clicked.connect(lambda: menu.setCurrentIndex(0))
    bar.addWidget(menu)
    bar.addStretch()
    bar.addWidget(label)
    bar.addWidget(back)
    column.addLayout(bar)
    view = Canvas()
    column.addWidget(view, 1)
    panel.resize(1600, 940)
    panel.setMinimumSize(1024, 640)
    panel.menu = menu
    panel.image = view
    panel.label = label
    return panel


def show(ctx, data):
    global window
    if window is None:
        window = make_view()
    window.show()
    if _source() == 'cod':
        window.showMaximized()
    window.raise_()


def register(version, ctx):
    import qrenderdoc as qrd
    import os as _os
    label = 'COD HQ Live Preview' if _source() == 'cod' else 'Material Studio Preview'
    ctx.Extensions().RegisterWindowMenu(qrd.WindowMenu.Tools, [label], show)
    if _os.environ.get('MATERIAL_STUDIO_PREVIEW') == 'open':
        from PySide2 import QtCore
        QtCore.QTimer.singleShot(200, lambda: show(ctx, None))


def unregister():
    global window
    if window is not None:
        window.close()
        window.deleteLater()
        window = None
