# Embedded RenderDoc Python 3.6. No game launch or live attachment.
import sys, os, json, time
import renderdoc as rd
from collections import Counter
path, mode = sys.argv[2:4]
print(rd.GetVersionString(), path, mode)
rd.InitialiseReplay(rd.GlobalEnvironment(), [])
cap = rd.OpenCaptureFile()
ctrl = None
def save(name, obj):
    with open("output/"+name+".json","w",encoding="utf8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
def read():
    global ctrl
    result = cap.OpenFile(path, "", None)
    print("OpenFile", str(result))
    if result != rd.ResultCode.Succeeded:
        raise RuntimeError(str(result))
    print(cap.DriverName(),cap.LocalReplaySupport())
    if mode == 'info':
        return
    result, ctrl = cap.OpenCapture(rd.ReplayOptions(), None)
    print("OpenCapture", str(result))
    if result != rd.ResultCode.Succeeded:
        ctrl = None
        raise RuntimeError(str(result))
    def walk(actions):
        for a in actions:
            yield a
            for c in walk(a.children):
                yield c
    data = []
    ids = {str(t.resourceId):t.resourceId for t in ctrl.GetTextures()}
    textures = {str(t.resourceId):[t.width,t.height,t.format.Name()] for t in ctrl.GetTextures()}
    print("textures", len(textures))
    for a in walk(ctrl.GetRootActions()):
        if a.flags & rd.ActionFlags.Drawcall:
            data.append([a.eventId,a.numIndices,a.numInstances,a.indexOffset,a.baseVertex,
                        [str(r) for r in a.outputs if r!=rd.ResourceId.Null()],str(a.depthOut),
                        bool(a.flags & rd.ActionFlags.Indexed),bool(a.flags & rd.ActionFlags.Indirect)])
    print('draws', len(data))
    if mode=='custom':
        exec(compile(open(os.environ['COD_REPLAY_SCRIPT'],'rb').read(),os.environ['COD_REPLAY_SCRIPT'],'exec'),globals())
        return
    if mode=='probe':
        exec(compile(open('probe.py','rb').read(),'probe.py','exec'),globals())
        return
    if mode=='buffers':
        exec(compile(open('buffer_export.py','rb').read(),'buffer_export.py','exec'),globals(),
             globals())
        export_channels(ctrl, ids, textures, list(walk(ctrl.GetRootActions())))
        return
    save('draws',dict(textures=textures,draws=data))
    print(Counter((tuple(d[5]),d[6]) for d in data).most_common(12))
    if mode == 'analyze':
        analyze(data, ids, textures)

def analyze(data, ids, textures):
    import zlib
    if os.path.basename(path) != 'COD_RDC_cod_frame2094.rdc':
        raise ValueError('Only validated against COD_RDC_cod_frame2094.rdc')
    out='output/samples/'
    os.makedirs(out, exist_ok=True)
    entries=[]
    def buf(b):
        return [str(b.resourceId),b.byteOffset,b.byteStride]
    def snap(tex,eid):
        raw=ctrl.GetTextureData(ids[tex],rd.Subresource())
        with open(out+str(eid)+'-'+tex.split('::')[-1]+'.z','wb') as f:
            f.write(zlib.compress(raw,1))
        return len(raw)
    for d in data:
        eid,count,instances,offset,base,targets,depth,indexed,indirect=d
        if not (5413<=eid<=6228 or 7883<=eid<=8143) or not count or not instances:
            continue
        expected = ['ResourceId::57115','ResourceId::57116'] if eid<7000 else ['ResourceId::57293','ResourceId::57295']
        if targets != expected or depth!='ResourceId::57117' or textures[targets[0]][:2]!=[960,544]:
            raise ValueError('Unexpected layout')
        ctrl.SetFrameEvent(eid-1,True)
        snap(targets[0],eid-1)
        ctrl.SetFrameEvent(eid,True)
        size=snap(targets[0],eid)
        if eid==6228: snap(targets[1],eid)
        if size!=960*544*4: raise ValueError(size)
        pipe=ctrl.GetPipelineState()
        if not entries:
            print('pipeline', [n for n in dir(pipe) if 'Buffer' in n or 'Pipeline' in n])
        row=dict(eid=eid, count=count, instances=instances, first=offset, base=base, target=targets[0],
                 indexed=indexed,indirect=indirect,ib=buf(pipe.GetIBuffer()),
                 vb=[buf(v) for v in pipe.GetVBuffers() if v.resourceId!=rd.ResourceId.Null()],
                 pso=str(pipe.GetGraphicsPipelineObject()), ps=str(pipe.GetShader(rd.ShaderStage.Pixel)))
        entries.append(row)
        print(eid, row['pso'],row['ib'],row['vb'][:1])
    save('bindings', entries)
try:
    read()
finally:
    if ctrl is not None:
        ctrl.Shutdown()
    cap.Shutdown()
    rd.ShutdownReplay()
