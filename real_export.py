# RenderDoc embedded Python (loaded through ReplayLocal custom mode).
# Read-only replay: export raw engine render-target samples for real channels.
import json
import os
import zlib

OUT = os.environ.get('COD_REAL_CAPTURE_DIR') or 'output/cod_hq_live/real_capture'
RAW = OUT + '/raw'
os.makedirs(RAW, exist_ok=True)

WANTED = {
    'R11G11B10_FLOAT', 'R10G10B10A2_UNORM', 'R32_UINT', 'R16_UINT',
    'R16G16_FLOAT', 'D32S8', 'R8G8B8A8_SNORM', 'R8G8B8A8_UNORM',
}
SIZES = {(960, 544), (3840, 2160)}


def walk(actions):
    for a in actions:
        yield a
        for c in walk(a.children):
            yield c


textures = list(ctrl.GetTextures())
by_id = {str(t.resourceId): t.resourceId for t in textures}
res_names = {str(r.resourceId): r.name for r in ctrl.GetResources()}
index = []

for t in textures:
    if (t.width, t.height) not in SIZES:
        continue
    fmt = t.format.Name()
    if fmt not in WANTED:
        continue
    if t.width == 3840 and fmt not in ('R11G11B10_FLOAT', 'R10G10B10A2_UNORM'):
        continue
    rid = str(t.resourceId)
    try:
        usage = [[u.eventId, str(u.usage).split('.')[-1]] for u in ctrl.GetUsage(t.resourceId)]
    except Exception:
        usage = []
    if not usage:
        continue
    last = max(u[0] for u in usage)
    targets = [u[0] for u in usage if u[1] in ('ColorTarget', 'DepthStencilTarget')]
    storage = [u[0] for u in usage if u[1] == 'CS_RWResource']
    write = max(targets) if targets else (max(storage) if storage else last)
    raw = None
    try:
        ctrl.SetFrameEvent(write, True)
        raw = ctrl.GetTextureData(by_id[rid], rd.Subresource())
    except Exception as exc:
        print('dump failed', rid, str(exc))
    if not raw:
        continue
    fn = rid.replace('::', '-') + '.z'
    with open(os.path.join(RAW, fn), 'wb') as f:
        f.write(zlib.compress(raw, 1))
    index.append({
        'id': rid,
        'n': int(rid.split('::')[-1]),
        'w': t.width,
        'h': t.height,
        'format': fmt,
        'name': res_names.get(rid, ''),
        'last': last,
        'write': write,
        'usage': usage[-40:],
        'bytes': len(raw),
        'file': fn,
    })
    print('export', rid, t.width, t.height, fmt, 'write', write, 'last', last, len(raw))

with open(OUT + '/index.json', 'w', encoding='utf8') as f:
    json.dump(index, f, ensure_ascii=False, indent=1)
print('real export candidates', len(index))
