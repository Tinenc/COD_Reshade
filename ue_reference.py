"""Regenerate the reference from the local UE source, config and asset name tables."""
from channels import *
UE=Path(r'E:\UnrealEngine-5.9.0-preview-2\Engine')
names='基础颜色 自定义深度 自定义模板 最终图像 着色模型 材质环境光遮挡 金属 不透明度 粗糙度 各向异性 场景颜色 场景深度 单独的半透明RGB 单独的半透明Alpha 高光 次表面颜色 世界场景法线 场景切线 环境光遮挡 自定义深度世界单位 场景深度世界单位 速度 前色调映射HDR颜色 后色调映射HDR颜色'.split()
def reference():
    def read(f):return (UE/f).read_text(encoding='utf-8-sig')
    source='Source/Runtime/Engine/Private/BufferVisualizationData.cpp'
    config='Config/BaseEngine.ini'
    cpp=read(source)
    default=re.search(r'TEXT\("r.BufferVisualizationOverviewTargets"\),\s+TEXT\("([^"]+)"',cpp)[1].split(',')
    version=json.loads(read('Build/Build.version'))
    entries=[]
    for line,row in enumerate(read(config).splitlines(),1):
        m=re.match(r'(\w+)=\(Material="/Engine/BufferVisualization/(\w+)\.\w+", Name=LOCTEXT\("[^"]+", "([^"]+)"\)',row)
        if not m:continue
        key,asset,label=m.groups()
        asset_path='Content/BufferVisualization/'+asset+'.uasset'
        raw=(UE/asset_path).read_bytes()
        tokens=sorted(set(s.decode() for s in re.findall(rb'(?:PPI_|BL_)[a-zA-Z0-9_]+',raw)))
        entries.append(dict(id=key,num=len(entries)+1,name=names[len(entries)],en=label,line=line,material=asset_path,
                            auto='ApplyAutoExposure=true' in row,inputs=tokens,sha256=hashlib.sha256(raw).hexdigest()))
    assert len(entries)==24 and len({e['id'] for e in entries})==24
    lookup={e['id']:e['num'] for e in entries}
    assert len(default)>=16 and all(k in lookup for k in default if k)
    grid=[lookup[k] if k else 0 for k in default[:16]]
    assert grid==[1,15,16,17,13,0,0,18,14,0,0,8,12,9,7,5]
    refs=[
      ('Source/Editor/CommonMenuExtensions/Private/BufferVisualizationMenuCommands.cpp',69,'BuildCommandMap','总览入口使用 NAME_None，与独立材质命令分别创建。'),
      ('Source/Editor/UnrealEd/Private/EditorViewportClient.cpp',3280,'ChangeBufferVisualizationMode','切换 VMI_VisualizeBuffer 并记录当前通道。'),
      (source,126,'r.BufferVisualizationOverviewTargets','默认序列有 21 项，含空位。'),
      ('Source/Runtime/Engine/Private/SceneView.cpp',2521,'r.BufferVisualizationOverviewTargets','逐项解析，保留空材质的位置。'),
      ('Source/Runtime/Renderer/Private/PostProcess/PostProcessing.cpp',1753,'AddVisualizeBufferMaterialPass','按材质混合位置在各阶段准备可视化输出。'),
      ('Source/Runtime/Renderer/Private/PostProcess/PostProcessVisualizeBuffer.cpp',386,'AddVisualizeBufferMaterialPass','按位置匹配单项或总览。'),
      ('Source/Runtime/Renderer/Private/PostProcess/PostProcessVisualizeBuffer.cpp',466,'AddVisualizeGBufferPass','无效格保留索引。574–613 行两次缩小、决定伽马及选中态。'),
      ('Source/Runtime/Renderer/Private/PostProcess/PostProcessVisualizeBuffer.cpp',41,'AddVisualizeBufferPass','4×4 固定格。无效格保留场景底图。左下黄色标签，选中描黄。'),
      ('Shaders/Private/PostProcessVisualizeBuffer.usf',15,'MainPS','采样、伽马、边缘透明度和选中边框。')]
    for path,line,word,_ in refs:
        assert word in '\n'.join(read(path).splitlines()[line-2:line+2]),(path,line)
    doc=['# UE 5.9 缓冲显示依据','',f'源码根目录为 {UE}。版本来自 Build/Build.version。本次未修改 UE 文件。','',
         '## 编辑器与渲染路径','']
    for path,line,word,desc in refs:
        doc.append(f'- [{word} · L{line}]({(UE/path).as_uri()}#L{line})　{desc}')
    doc+=['','## 默认可见格位','', '第四行之后的配置仍保留为可选通道。按源码中的格高与索引推导，后续纵坐标超出标准视口。中间四格透出连续场景。','',
          '|一|二|三|四|','|---|---|---|---|']
    for y in range(4):doc.append('|'+ '|'.join(entries[i-1]['name'] if i else '场景底图' for i in grid[4*y:4*y+4])+'|')
    doc+=['','## 独立材质依据','', '输入和混合时机来自本机 uasset 中的名称表，表明引用关系，无法单凭名称证明完整材质节点公式。自动曝光以 BaseEngine.ini 标志为准。','',
          '|配置行|通道|材质|引用|自动曝光|','|---|---|---|---|---|']
    for e in entries:
        doc.append('|{}|{}|[{}]({})|{}|{}|'.format(e['line'],e['name'],e['id'],(UE/e['material']).as_uri(),', '.join(e['inputs']),'是' if e['auto'] else '否'))
    (OUT/'UE59.md').write_text('\n'.join(doc),encoding='utf8')
    result=dict(ue=version,grid=grid,default=default,entries=entries,sources=refs)
    (OUT/'ue59.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    return result
if __name__=='__main__': print(reference()['grid'])
