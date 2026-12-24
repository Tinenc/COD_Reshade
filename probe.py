# Read-only stage evidence, no shader patching or live process operations.
import re
report={}
for eid in [5413,6220,6376,6421,7896,7922,8069,11323,11517,12060]:
    ctrl.SetFrameEvent(eid,True)
    pipe=ctrl.GetPipelineState()
    stage=rd.ShaderStage.Pixel
    ref=pipe.GetShaderReflection(stage)
    if not ref:continue
    d=report[eid]={'shader':str(pipe.GetShader(stage)),'cb':[],'transforms':{}}
    try:
        dis=ctrl.DisassembleShader(pipe.GetGraphicsPipelineObject(),ref,'')
        lines=dis.splitlines()
        if eid in [5413,6220,6376]:
            d['math']=[l.strip()[:180] for l in lines if re.search(r'_(14[2-9]|15[0-2]|3[4-7][0-9]|6[2-5][0-9]) = |NORMAL|_IN\.(TEXCOORD|POSITION)',l)][-95:]
        d['outputs']=[s.strip()[:160] for s in lines if '_OUT.' in s or 'SV_Target' in s or 'SV_TARGET' in s][-14:]
        d['end']=[s.strip()[:180] for s in lines[-65:] if any(c in s for c in [' << ',' >> ','0x','_OUT.', ' * ', ' / ','abs(', 'dot(', 'saturate(', 'exp2(', 'log2('])][-35:]
        for i,b in enumerate(ref.constantBlocks):
            def visit(seq):
                for var in seq:
                    yield var
                    if hasattr(var.type,'members'):
                        yield from visit(var.type.members)
            keep=[v for v in visit(b.variables) if re.search('(?i)(proj|depth|velocity|zplane|exposure|tanhalf|nearplane|clip|viewmatrix|viewto|zparam|zbuffer)',v.name)]
            d['cb'].append([b.name,b.byteSize,len(b.variables),[v.name for v in keep][:50]])
            if keep and b.bufferBacked and eid in [5413,6376,7896,11323]:
                cb=pipe.GetConstantBlock(stage,i,0)
                res=cb.descriptor
                vals=ctrl.GetCBufferVariableContents(pipe.GetGraphicsPipelineObject(),ref.resourceId,stage,ref.entryPoint,i,res.resource,res.byteOffset,res.byteSize)
                def flatten(seq):
                    for var in seq:
                        yield var
                        if var.members: yield from flatten(var.members)
                for v in flatten(vals):
                    if v.name in [k.name for k in keep]:
                        d['transforms'][v.name]=[float(n) for n in v.value.f32v[:v.rows*v.columns]]
    except Exception as e: d['error']=str(e)
    print(eid,d.get('error','ok'),len(d['transforms']))
    save('rdc/probe',report)
