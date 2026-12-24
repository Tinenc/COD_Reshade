# RenderDoc Python 3.6, read-only replay worker for frame 2094.
def export_channels(ctrl,ids,textures,actions):
    import zlib, os, json
    out=os.environ.get('COD_RDC_OUT') or ('output/rdc_repeat/' if os.environ.get('COD_REPEAT')=='1' else 'output/rdc/')
    os.makedirs(out,exist_ok=True)
    def key(n): return 'ResourceId::'+str(n)
    def save(name, data):
        with open(out+name+'.json','w',encoding='utf8') as f:
            json.dump(data,f,ensure_ascii=False,indent=1)
    names={str(r.resourceId):r.name for r in ctrl.GetResources() if str(r.resourceId) in ids}
    arrays={str(t.resourceId):t.arraysize for t in ctrl.GetTextures()}
    info={}
    for k,r in ids.items():
        n=int(k.split('::')[1])
        if n!=21812 and not (56900<=n<=57550):continue
        uses=[[u.eventId,str(u.usage).split('.')[-1]] for u in ctrl.GetUsage(r)]
        info[n]=dict(name=names.get(k),desc=textures[k],uses=uses,slices=arrays[k])
    save('index',info)
    print('resources',len(info))
    markers=[[a.eventId,a.customName] for a in actions if a.customName]
    save('markers',markers)
    print('markers',len(markers))
    stages=[
        (6228,[57115,57116,57117]),
        (6421,[57154]),
        (7652,[57117,57154,57167,57168,57222,57223,57224,57226,57261]),
        (7896,[]),
        (8159,[57117,57293,57294,57295,57296,57297,57298,57299,57303,57304,57313,57314]),
        (8965,[57293,57294,57295,57296,57297,57342,57343]),
        (9551,[57398,57399,57400,57401]),
        (9603,[57398,57399,57400,57401]),
        (10795,[57402,57434,57435,57437]),
        (10982,[57439,57440,57441,57443]),
        (11323,[57440,57472]),
        (11517,[57481,21812]),
        (12060,[21812])]
    records=[]
    for eid,resources in stages:
        ctrl.SetFrameEvent(eid,True)
        pipe=ctrl.GetPipelineState()
        v=pipe.GetViewport(0)
        record=dict(eid=eid,pso=str(pipe.GetGraphicsPipelineObject()),ps=str(pipe.GetShader(rd.ShaderStage.Pixel)),
                    viewport=[v.x,v.y,v.width,v.height,v.minDepth,v.maxDepth],textures={})
        if eid in [6421,7896,8159,9551,10795,11323,11517]:
            try:
                refl=pipe.GetShaderReflection(rd.ShaderStage.Pixel)
                if refl:
                    record['bindings']=[[b.name,b.fixedBindNumber] for b in refl.readOnlyResources]
                    dis=ctrl.DisassembleShader(pipe.GetGraphicsPipelineObject(),refl,'')
                    # Retain diagnostic lines only, no shader binaries.
                    record['evidence']=[l[:220] for l in dis.splitlines() if any(w in l.lower() for w in
                        ['roughness','metallic','albedo','velocity','normal','tonemap','diffuse','specular','motion'])][:20]
            except Exception as ex: print('reflection',str(ex))
        for n in resources:
            if not info[n]['uses'] or min(u[0] for u in info[n]['uses'])>eid:continue
            raw=ctrl.GetTextureData(ids[key(n)],rd.Subresource())
            rid='%d-%d'%(eid,n)
            if raw:
                with open(out+rid+'.z','wb') as f:f.write(zlib.compress(raw,1))
                record['textures'][n]=len(raw)
            for layer in range(1,min(arrays[key(n)],6)):
                data=ctrl.GetTextureData(ids[key(n)],rd.Subresource(0,layer,0))
                with open(out+rid+'-'+str(layer)+'.z','wb') as f:f.write(zlib.compress(data,1))
        print(eid,record['viewport'],record['textures'])
        records.append(record)
        save('stages',records)
