# Loaded into cod.exe through TinecmaTool API Monitor (%TEMP%\rdcmonitor_pending.py).
# monitor.log prefixes [F:frame] using RenderDoc's overlay frame counter; this
# script logs the proxy header's clientFrame next to it to verify both counters
# agree. Python 3.6 (embedded TinecmaTool).
import _rdcmonitor as monitor
try:
    import mmap, struct
    SIZE = 128 + 2 * 480 * 272 * 4
    mem = mmap.mmap(-1, SIZE, tagname=r'Local\COD_HQLiveV1', access=mmap.ACCESS_READ)
    def header_frame():
        return struct.unpack_from('<I', mem, 20)[0]
    state = {'n': 0}
    def on_draw(call):
        state['n'] += 1
        if state['n'] % 2000 == 0:
            monitor.log('frame probe proxy=%d draws=%d' % (header_frame(), state['n']))
    monitor.on('ID3D12GraphicsCommandList::DrawIndexedInstanced', on_draw)
    monitor.log('frame probe loaded')
except Exception as exc:
    monitor.log('frame probe error %s' % exc)
