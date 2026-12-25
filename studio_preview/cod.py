"""COD HQ live feed: shared section between the DXGI proxy, the capture host
and the TinecmaTool/HTML viewers. Python 3.6 compatible (embedded TinecmaTool)."""
import mmap
import struct
import time
import ctypes

TAG = r'Local\COD_HQLiveV1'
MAGIC = 0x56494C43  # 'CLIV'
VERSION = 2
HEADER = 128
W = 480
H = 272
FLAG_FROZEN = 1
FRAME_BYTES = W * H * 4
SECTION_BYTES = HEADER + 2 * FRAME_BYTES
STALE_MS = 1500
FMT = '<12IQQQ24s16s16s'
KEYS = ('magic', 'version', 'serial', 'width', 'height', 'clientFrame',
        'srcWidth', 'srcHeight', 'format', 'pid', 'flags', 'pixelFrame',
        'publishTick', 'presentTick', 'hostTick', 'source', 'host', 'padding')
_SIZES = (4,) * 12 + (8, 8, 8, 24, 16, 16)
OFFSETS = {}
_off = 0
for _k, _s in zip(KEYS, _SIZES):
    OFFSETS[_k] = _off
    _off += _s
assert _off == HEADER


def uptime_ms():
    return ctypes.windll.kernel32.GetTickCount64()


def _decode(b):
    return bytes(b).split(b'\0', 1)[0].decode('utf8', 'replace')


def parse_header(raw):
    v = struct.unpack(FMT, bytes(raw[:HEADER]))
    h = dict(zip(KEYS, v))
    h['source'] = _decode(h['source'])
    h['host'] = _decode(h['host'])
    return h


class CodFeed:
    """Read-only view of the COD HQ live section."""

    def __init__(self):
        self.mem = None
        self.last_serial = 0
        self.seen = False
        self.ever_pixel = False
        self.last_client = 0
        self.status = {
            'connected': False, 'pixel_fresh': False, 'client_fresh': False,
            'host_fresh': False, 'ever_pixel': False, 'frozen': False,
            'client_frame': 0, 'pid': 0,
            'serial': 0, 'src': '', 'age_ms': None,
        }

    def close(self):
        if self.mem is not None:
            try:
                self.mem.close()
            except (ValueError, BufferError):
                pass
        self.mem = None

    def _map(self):
        if self.mem is not None:
            return True
        try:
            self.mem = mmap.mmap(-1, SECTION_BYTES, tagname=TAG, access=mmap.ACCESS_READ)
        except OSError:
            return False
        return True

    def _read_header(self):
        return parse_header(self.mem[:HEADER])

    def _refresh_status(self, h, now):
        s = self.status
        valid = h['magic'] == MAGIC
        self.seen = self.seen or (valid and h['clientFrame'] > 0)
        age = None
        if valid and h['publishTick']:
            age = now - h['publishTick']
        s.update(
            connected=bool(valid),
            pixel_fresh=bool(valid and h['serial'] and h['serial'] % 2 == 0
                             and now - h['publishTick'] <= STALE_MS),
            client_fresh=bool(valid and h['clientFrame'] > 0
                              and now - h['presentTick'] <= STALE_MS),
            host_fresh=bool(valid and h['hostTick'] and now - h['hostTick'] <= STALE_MS),
            ever_pixel=bool(self.ever_pixel or (valid and h['serial'] and now - h['publishTick'] <= STALE_MS)),
            frozen=bool(valid and (int(h['flags']) & FLAG_FROZEN)),
            client_frame=int(h['clientFrame']) if valid else 0,
            pid=int(h['pid']) if valid else 0,
            serial=int(h['serial']) if valid else 0,
            src=h['source'] if valid else '',
            age_ms=age,
        )
        if valid and h['clientFrame']:
            self.last_client = int(h['clientFrame'])
        return s

    def status_only(self):
        if not self._map():
            return dict(self.status)
        h = self._read_header()
        self._refresh_status(h, uptime_ms())
        return dict(self.status)

    def read(self, force=False):
        """Return (client_frame, rgba_pixels, serial) when a fresh pixel frame
        is available (or force re-reads the latest), else None."""
        if not self._map():
            return None
        now = uptime_ms()
        h = self._read_header()
        self._refresh_status(h, now)
        serial = h['serial']
        if h['magic'] != MAGIC or not serial or serial % 2:
            return None
        if now - h['publishTick'] > STALE_MS:
            return None
        if serial == self.last_serial and not force:
            return None
        if now - h['publishTick'] <= STALE_MS:
            self.ever_pixel = True
        for _ in range(3):
            slot = (serial // 2) & 1
            off = HEADER + slot * FRAME_BYTES
            pixels = bytes(self.mem[off:off + FRAME_BYTES])
            again = parse_header(self.mem[:HEADER])
            if again['serial'] == serial:
                self.last_serial = serial
                self._refresh_status(again, uptime_ms())
                paired = int(again['pixelFrame']) or int(again['clientFrame'])
                return paired, pixels, int(serial)
            h = again
            serial = h['serial']
            if not serial or serial % 2:
                return None
        return None


class CodPublisher:
    """Writable view used by the external capture host."""

    def __init__(self):
        self.mem = None

    def open(self):
        if self.mem is not None:
            return True
        self.mem = mmap.mmap(-1, SECTION_BYTES, tagname=TAG, access=mmap.ACCESS_WRITE)
        h = self._header()
        if h['magic'] != MAGIC:
            self.mem[:HEADER] = b'\0' * HEADER
            self._set('magic', MAGIC)
            self._set('version', VERSION)
            self._set('width', W)
            self._set('height', H)
            self._set('source', b'COD HQ')
            self._set('host', b'CODHOST')
        return True

    def close(self):
        if self.mem is not None:
            try:
                self.mem.close()
            except (ValueError, BufferError):
                pass
        self.mem = None

    def _header(self):
        return parse_header(self.mem[:HEADER])

    def _set(self, key, value):
        off = OFFSETS[key]
        if key in ('source', 'host'):
            size = _SIZES[KEYS.index(key)]
            raw = value if isinstance(value, bytes) else value.encode('utf8')
            self.mem[off:off + size] = raw[:size].ljust(size, b'\0')
        elif key in ('publishTick', 'presentTick', 'hostTick'):
            self.mem[off:off + 8] = struct.pack('<Q', int(value))
        else:
            self.mem[off:off + 4] = struct.pack('<I', int(value) & 0xffffffff)

    def heartbeat(self):
        if not self.open():
            return False
        self._set('hostTick', uptime_ms())
        return True

    def set_flags(self, flags):
        if not self.open():
            return False
        self._set('flags', int(flags))
        return True

    def publish(self, pixels, src_w, src_h, fmt=0, client_frame=None, pixel_frame=None, flags=0):
        """pixels: raw RGBA bytes of W*H (480x272)."""
        if len(pixels) != FRAME_BYTES:
            raise ValueError('pixel buffer must be %d bytes' % FRAME_BYTES)
        if not self.open():
            return False
        h = self._header()
        serial = int(h['serial'])
        # seqlock: bump to odd, write slot, write metadata, bump to even.
        # Reader picks slot from the *new* even serial: (serial_new // 2) & 1.
        self._set('serial', serial + 1)
        slot = (((serial // 2) + 1) & 1)
        off = HEADER + slot * FRAME_BYTES
        self.mem[off:off + FRAME_BYTES] = pixels
        now = uptime_ms()
        self._set('width', W)
        self._set('height', H)
        self._set('srcWidth', int(src_w))
        self._set('srcHeight', int(src_h))
        self._set('format', int(fmt))
        self._set('publishTick', now)
        self._set('hostTick', now)
        self._set('host', b'CODHOST')
        self._set('flags', int(flags))
        if h['magic'] != MAGIC:
            self._set('magic', MAGIC)
            self._set('version', VERSION)
            self._set('source', b'COD HQ')
        if client_frame is None and pixel_frame is not None and h['clientFrame'] == 0:
            client_frame = pixel_frame
        if client_frame is not None:
            self._set('presentTick', now)
            self._set('clientFrame', int(client_frame))
        if pixel_frame is not None:
            self._set('pixelFrame', int(pixel_frame))
        self._set('serial', serial + 2)
        return True
