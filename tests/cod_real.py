"""Real-capture channel selection and renderer integration (no game required)."""
import json
import os
import shutil
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio_preview import live_channels  # noqa: E402
import studio_web  # noqa: E402
import cod_f8  # noqa: E402
from studio_preview import f8_channels  # noqa: E402

OUT = ROOT / 'output' / 'cod_synthetic' / 'real_channels_test'


def main():
    shutil.rmtree(str(OUT), ignore_errors=True)
    OUT.mkdir(parents=True)
    color = (200, 40, 20)
    Image.new('RGB', (960, 544), color).save(OUT / '01.png')
    state = {
        'source': 'TEST', 'capture': 'test.rdc', 'capture_frame': 1759,
        'width': 960, 'height': 544,
        'channels': {
            '1': {'file': '01.png', 'status': '真实捕获', 'title': '基础颜色 · 真实捕获',
                  'note': 'test real channel', 'resource': 53075, 'event': 8140,
                  'format': 'R11G11B10_FLOAT', 'kind': 'raw'},
        },
    }
    (OUT / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf8')
    old_real = os.environ.get('COD_REAL_CHANNEL_DIR')
    old_live = os.environ.get('COD_LIVE_CHANNEL_DIR')
    os.environ['COD_REAL_CHANNEL_DIR'] = str(OUT)
    os.environ['COD_LIVE_CHANNEL_DIR'] = str(OUT / 'live_channels')
    try:
        info = live_channels.channel_info(1)
        assert info['real'] and not info['derived'] and info['status'] == '真实捕获', info
        assert info['resource'] == 53075 and info['event'] == 8140, info
        meta = live_channels.meta()
        assert meta['real'][1] and meta['has'][1] and meta['real_frame'] == 1759, meta
        assert not meta['real'][4] and not live_channels.channel_info(4).get('real')
        assert not live_channels.channel_info(2).get('real')
        img = live_channels.load_image(1)
        assert img is not None and img.getpixel((10, 10)) == color
        status = {'live': True, 'pixel_fresh': True, 'client_fresh': True,
                  'client_frame': 1759, 'ever_pixel': True}
        raw = studio_web.render_cod(None, 1, status, frame=1759)
        rendered = Image.frombytes('RGBA', (960, 544), raw).convert('RGB')
        assert rendered.getpixel((480, 200)) == color, rendered.getpixel((480, 200))
        frame = bytes(480 * 272 * 4)
        # The F8 live panel must not borrow the historical RDC still for a
        # live tile; it stays 未输出 until a current-session frame exists.
        img, label, _, _ = f8_channels.load(5, frame=1759, pixels=None, fresh=True)
        assert img is None and label == '未输出', (label, img)
        panel, hits = cod_f8.compose(cod_f8.F8State(mode='grid'), 1280, 720, frame, status, 1759)
        assert panel.size == (1280, 720)
        assert panel.getpixel((640, 360))[3] == 0
        assert any(h.kind == 'tile' and h.value == 4 for h in hits)
        print('PASS real channel state / meta / image / web / F8 live-only panel')
    finally:
        for key, old in (('COD_REAL_CHANNEL_DIR', old_real), ('COD_LIVE_CHANNEL_DIR', old_live)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(str(OUT), ignore_errors=True)


if __name__ == '__main__':
    main()
