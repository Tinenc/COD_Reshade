"""Loopback-only viewer of the studio test feed or the COD HQ live feed.

MATERIAL_STUDIO_SOURCE=studio (default) serves the procedural studio atlas.
MATERIAL_STUDIO_SOURCE=cod serves Local\\COD_HQLiveV1 frames: the final image
(pixels from the external capture host, client frame number from the proxy).
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from pathlib import Path
import re, json, webbrowser, sys, os
from PIL import Image, ImageDraw, ImageFont
from studio_preview.stream import Feed, meta
from studio_preview.cod import CodFeed, W as COD_W, H as COD_H
from studio_preview import live_channels
from studio_live import APP, ROOT, OUT


def _source():
    return 'cod' if os.environ.get('MATERIAL_STUDIO_SOURCE', 'studio').lower() == 'cod' else 'studio'


def render(data, channel, grid):
    img = Image.frombuffer('RGBA', (2880, 1088), data, 'raw', 'RGBA', 0, 1)

    def plane(k):
        x = (k - 1) % 6 * 480
        y = (k - 1) // 6 * 272
        return img.crop((x, y, x + 480, y + 272))

    view = plane(channel or 11).resize((960, 544), Image.Resampling.NEAREST)
    if not channel:
        for j, k in enumerate(meta['grid']):
            if k:
                view.paste(plane(k).resize((240, 136), Image.Resampling.BOX), (240 * (j % 4), 136 * (j // 4)))
        view = Image.alpha_composite(view, grid)
    return view.tobytes()


_FONTS = {}


def _font(n, bold=False):
    key = (n, bold)
    if key not in _FONTS:
        _FONTS[key] = ImageFont.truetype('C:/Windows/Fonts/msyh' + ('bd' if bold else '') + '.ttc', n)
    return _FONTS[key]


def _cod_banner(out, status, derived=False):
    d = ImageDraw.Draw(out)
    if status.get('frozen'):
        d.rectangle((0, 0, 959, 35), fill=(8, 14, 22, 240))
        d.rectangle((0, 35, 959, 36), fill='#4f6b84')
        d.text((14, 9), 'COD HQ 画面冻结 · 连续两帧像素相同 · 最后帧 #%s'
               % status.get('shown_frame', status.get('last_frame', 0)),
               font=_font(15, True), fill='#ff9696')
        return
    if status.get('live'):
        return
    if derived:
        txt, col = 'COD HQ 无实时画面 · 显示最后一帧实时推导（非引擎 GBuffer）', '#ffe26a'
    elif status.get('ever_pixel') or status.get('pixels_seen'):
        txt, col = 'COD HQ 数据源已断开 · 最后帧 #%s' % status.get('shown_frame', 0), '#ffa276'
    elif status.get('client_fresh'):
        txt, col = 'COD HQ 已连接 · 等待外部捕获画面帧', '#ffe284'
    else:
        txt, col = '等待 COD HQ 数据源', '#d6e2ec'
    d.rectangle((0, 0, 959, 35), fill=(8, 14, 22, 240))
    d.rectangle((0, 35, 959, 36), fill='#4f6b84')
    d.text((14, 9), txt, font=_font(15, True), fill=col)


def render_cod(pixels, channel, status, frame=None):
    """480x272 RGBA final frame + live derived channels -> 960x544 RGBA bytes."""
    out = Image.new('RGBA', (960, 544), (17, 26, 37, 255))
    d = ImageDraw.Draw(out)
    base = None
    if pixels is not None:
        base = (Image.frombytes('RGBA', (COD_W, COD_H), pixels).convert('RGB')
                .resize((960, 544), Image.Resampling.NEAREST).convert('RGBA'))
    entry = live_channels.channel_info(channel)
    if channel == 4 and base is not None:
        out.paste(base, (0, 0))
        d.rectangle((0, 496, 959, 543), fill=(10, 20, 31, 240))
        d.rectangle((0, 496, 959, 497), fill='#4f6b84')
        d.text((14, 512), '最终图像    /    Final Image  ·  实时', font=_font(16, True), fill='#ffe26a')
        d.text((944, 525), 'COD HQ 实时最终画面 · 0 返回', font=_font(13), fill='#e8f1f7', anchor='rm')
    elif channel == 0:
        if base is not None:
            out.paste(base, (0, 0))
        else:
            out.paste(Image.new('RGB', (960, 544), (17, 26, 37)).convert('RGBA'), (0, 0))
        for j, c in enumerate(meta['grid']):
            if not c:
                continue
            x, y = j % 4 * 240, j // 4 * 136
            rect = (x, y, x + 239, y + 135)
            sample = live_channels.load_image(c, frame, pixels=pixels)
            if sample is not None:
                ci = live_channels.channel_info(c)
                out.paste(sample.resize((240, 136), Image.Resampling.BILINEAR), (x, y))
                d.rectangle((x + 150, y + 5, x + 232, y + 25), fill=(8, 14, 22, 232))
                d.text((x + 191, y + 15), (ci.get('status') or '真实捕获') if ci.get('real') else '实时推导',
                       font=_font(10, True), fill='#ffe26a' if ci.get('real') else '#96ffac', anchor='mm')
            else:
                d.rectangle(rect, fill=(26, 39, 53, 255))
                d.text((x + 120, y + 52), '等待实时推导', font=_font(15, True), fill='#e4eef7', anchor='mm')
                d.text((x + 120, y + 76), '捕获主机启动后生成', font=_font(10), fill='#a9bfd1', anchor='mm')
            d.rectangle(rect, outline='#5c7a92', width=2)
            d.rectangle((x + 2, y + 108, x + 237, y + 133), fill=(8, 15, 24, 242))
            d.text((x + 8, y + 111), meta['names'][c], font=_font(14, True), fill='#f2f8fc')
            d.text((x + 231, y + 120), '%02d' % c, font=_font(11, True), fill='#ffe26a', anchor='rm')
    elif channel in (0, 4):
        d.text((480, 248), '等待 COD HQ 实时画面', font=_font(22, True), fill='#eef5fa', anchor='mm')
        d.text((480, 292), '（先运行游戏，再启动 Open_COD_Live.cmd）', font=_font(16), fill='#bfd1de', anchor='mm')
    else:
        sample = live_channels.load_image(channel, frame, pixels=pixels)
        if sample is not None:
            out.paste(sample.convert('RGBA').resize((960, 544), Image.Resampling.BILINEAR), (0, 0))
            d.rectangle((0, 0, 959, 36), fill=(8, 14, 22, 232))
            d.rectangle((0, 35, 959, 36), fill='#4f6b84')
            is_real = bool(entry.get('real'))
            real_tag = entry.get('status') or '真实捕获'
            d.text((14, 10), real_tag if is_real else '实时推导',
                   font=_font(14, True), fill='#ffe26a' if is_real else '#96ffac')
            name = '%s / %s' % (meta['names'][channel], meta['english'][channel])
            d.text((104, 10), name, font=_font(14, True), fill='#e8f1f7')
            d.rectangle((0, 496, 959, 543), fill=(10, 20, 31, 240))
            d.rectangle((0, 496, 959, 497), fill='#4f6b84')
            d.text((14, 510), ('真实捕获 · ' if is_real else '基于当前最终图像 · ') + entry.get('title', ''),
                   font=_font(12, True), fill='#ffe26a')
            d.text((14, 528), entry.get('note', ''), font=_font(11), fill='#bfd1de')
            d.text((944, 522), ((real_tag + ' · 非实时') if is_real else '实时推导') + ' · 0 返回',
                   font=_font(12, True), fill='#bfd1de', anchor='rm')
        else:
            d.rectangle((0, 0, 959, 495), fill=(17, 27, 38, 255))
            d.text((480, 228), '%s    /    %s' % (meta['names'][channel], meta['english'][channel]),
                   font=_font(24, True), fill='#f0f6fb', anchor='mm')
            d.text((480, 278), '等待实时推导 · 捕获主机启动后生成', font=_font(18, True), fill='#dbe7f0', anchor='mm')
            d.rectangle((0, 496, 959, 543), fill=(10, 20, 31, 240))
            d.text((14, 513), '等待实时推导 · 0 返回', font=_font(13), fill='#bfd1de')
    if status.get('frozen'):
        _cod_banner(out, status)
    elif channel not in (0, 4):
        _cod_banner(out, status, derived=bool(entry.get('derived')))
    elif not status.get('live'):
        _cod_banner(out, status)
    return out.tobytes()


def start():
    style = (ROOT / 'src/buffers.html').read_text('utf8').split('<style>')[1].split('</style>')[0]
    source = _source()
    if source == 'cod':
        page = (ROOT / 'src/cod_live.html').read_text('utf8').replace(
            '/*STYLE*/', style).replace('/*META*/', json.dumps(meta)).replace(
            '/*LIVEMETA*/', json.dumps(live_channels.meta())).encode()
        feed = CodFeed()
        grid = None
    else:
        page = (ROOT / 'src/live.html').read_text('utf8').replace(
            '/*STYLE*/', style).replace('/*META*/', json.dumps(meta)).encode()
        grid = Image.open(APP / 'grid.png').convert('RGBA')
        feed = Feed()

    class Viewer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, typ, payload, extra=None):
            self.send_response(200)
            self.send_header('Content-Type', typ)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, str(v))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _status(self):
            if source == 'cod':
                st = dict(feed.status_only())
            else:
                st = {'pixel_fresh': bool(feed.online), 'client_fresh': bool(feed.online),
                      'client_frame': self.server.last[0] if self.server.last else 0,
                      'age_ms': None}
            frame = self.server.last[0] if self.server.last else 0
            st['live'] = bool(st.get('pixel_fresh'))
            st['client_frame'] = st.get('client_frame') or frame
            st['last_frame'] = frame
            st['source'] = source
            return st

        def do_GET(self):
            if self.headers.get('Host') != self.server.host or self.headers.get('Sec-Fetch-Site', 'none') not in ('same-origin', 'none'):
                return self.send_error(403)
            if self.path == '/':
                return self._send('text/html; charset=utf-8', page)
            if self.path == '/status':
                return self._send('application/json; charset=utf-8',
                                  json.dumps(self._status()).encode())
            m = re.fullmatch(r'/frame/([0-9]{1,2})(?:\?hold=(\d{1,10}))?', self.path)
            if not m or int(m[1]) > 24:
                return self.send_error(404)
            channel = int(m[1])
            if m[2] and int(m[2]):
                row = self.server.recent.get(int(m[2]))
                if not row:
                    return self.send_error(409)
            else:
                row = feed.read(True)
                if row:
                    self.server.last = row
                    self.server.recent[row[0]] = row
                    while len(self.server.recent) > 3:
                        self.server.recent.pop(next(iter(self.server.recent)))
                elif source == 'cod':
                    st = feed.status_only()
                    if st['pixel_fresh'] and self.server.last:
                        row = self.server.last
                    elif channel != 4 and (channel == 0 or live_channels.has_channel(channel)):
                        if channel == 0 and not any(live_channels.has_channel(c) for c in range(1, 25)):
                            row = None
                        else:
                            f = (live_channels.state().get('frame') or
                                 live_channels.real_state().get('capture_frame') or
                                 st.get('client_frame') or 0)
                            row = (int(f), None)
                elif feed.online:
                    row = self.server.last
                if not row:
                    return self.send_error(503)
            frame, data = row[0], row[1]
            if source == 'cod':
                st = self._status()
                st['shown_frame'] = self.server.last[0] if self.server.last else frame
                # Use the immutable derived frame directory matching this row.
                payload = render_cod(data, channel, st, frame=frame)
            else:
                payload = render(data, channel, grid)
            return self._send('application/octet-stream', payload, {'X-Frame': frame})

    http = HTTPServer(('127.0.0.1', 0), Viewer)
    http.host = '127.0.0.1:%d' % http.server_port
    http.last = None
    http.recent = {}
    http.feed = feed
    http.source = source
    Thread(target=http.serve_forever, daemon=True).start()
    return http


def stop(http):
    http.shutdown()
    http.server_close()
    http.feed.close()


if __name__ == '__main__':
    from studio_live import run
    http = start()
    try:
        url = 'http://' + http.host + '/'
        print(url, flush=True)
        webbrowser.open(url)
        if _source() == 'cod':
            import time
            while True:
                time.sleep(1)
        sys.exit(run('view'))
    finally:
        stop(http)
