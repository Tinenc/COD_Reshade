"""Build one local channel package. Display encodings never replace native samples."""
from channels import *
from ue_reference import reference
from run import CAP_HASH
import base64
DATA=ROOT/'bufferlab'
DATA.mkdir(exist_ok=True)
def font(n,bold=False):
    return ImageFont.truetype('C:/Windows/Fonts/msyh'+('bd' if bold else '')+'.ttc',n)
def octdecode(packed):
    x=(packed&255).astype('f')/127.5-1
    y=(packed>>8).astype('f')/127.5-1
    z=1-abs(x)-abs(y)
    n=np.stack([x-np.sign(x)*np.maximum(-z,0),y-np.sign(y)*np.maximum(-z,0),z],axis=-1)
    return n/np.linalg.norm(n,axis=2,keepdims=True)
def rgb(a):return np.repeat(a[...,None],3,axis=2) if a.ndim==2 else a[...,:3]
def hdr(a):return np.power(a/(1+a),1/2.2)
def blank(e):
    im=Image.new('RGB',(W,H),'#121921')
    d=ImageDraw.Draw(im)
    for i in range(-H,W,24):d.line((i,0,i+H,H),fill='#161e27',width=1)
    d.text((W//2,225),e['name'],fill='#b6c5cd',anchor='mm',font=font(31,True))
    d.text((W//2,282),'待验证   /   当前帧缺少可确认的数据',fill='#93a1b4',anchor='mm',font=font(17))
    d.text((W//2,325),e['note'],fill='#8999aa',anchor='mm',font=font(15))
    return np.array(im)
def main():
    u=reference()
    atlas=np.zeros((4*H,6*W,4),dtype='u1')
    samples={}; layers={}; rows=u['entries']
    depth=get('6228-57117'); valid=depth>0
    packed=get('6228-57116')
    normals=octdecode(packed)
    tags=get('6228-57115')
    owner=np.fromfile(ROOT/'output/owners.u32','<u4').reshape(H,W)
    drawmeta=json.loads((ROOT/'output/regions.json').read_text())['events']
    pso=np.zeros_like(owner)
    for e in drawmeta:pso[owner==e['eid']]=int(e['pso'].split('::')[-1])
    def toneid(a):
        c=(a*2654435761)&0xffffff
        return np.stack([(c>>s)&255 for s in [0,8,16]],axis=-1)/255
    zmin,zmax=float(depth[valid].min()),float(depth.max())
    relative=np.where(valid,(zmax/np.maximum(depth,1e-7)-1)/(zmax/zmin-1),0)
    # Relative occlusion proxy, no claimed conversion to calibrated distance.
    occl=np.zeros_like(depth);neighbours=np.zeros_like(depth)
    for radius in (2,5,11):
        for dy,dx in [(radius,0),(-radius,0),(0,radius),(0,-radius)]:
            d=np.roll(depth,(dy,dx),(0,1))
            include=(d>0)&(abs(d-depth)<.003)
            if dy>0:include[:dy]=False
            if dy<0:include[dy:]=False
            if dx>0:include[:,:dx]=False
            if dx<0:include[:,dx:]=False
            occl+=np.clip((d-depth-.00008)/.0009,0,1)*include
            neighbours+=include
    ao=np.where(valid,np.clip(1-1.65*occl/np.maximum(neighbours,1),0,1),1)
    lighting=get('8159-57293')
    scatter=get('8159-57296')[...,:3]
    velocity=get('6421-57154')
    labels=Image.new('RGBA',(W,25*46),(0,0,0,0))
    ink=ImageDraw.Draw(labels)
    def add(i,status,title,note,src=None,numeric=None,display=None,mode=0,unit='',values=''):
        row=rows[i-1]
        row.update(status=status,title=title,note=note,source=src,mode=mode,unit=unit,values=values,
                   strict='待验证',sample=None)
        if src:
            key=src.split('-')[1];meta=INDEX[key]
            row.update(format=meta['desc'][2],size=meta['desc'][:2],slice=int(src.split('-')[2]) if src.count('-')==2 else 0)
            events=meta['uses']
            row['events']=[e for e in events if e[1] not in ('Barrier','Discard')][:4]+[e for e in events if e[1] not in ('Barrier','Discard')][-3:]
        if numeric is not None:
            if numeric.ndim==2:numeric=numeric[:,:,None]
            assert numeric.shape[:2]==(H,W) and np.isfinite(numeric).all()
            raw=np.ascontiguousarray(numeric,dtype='<f4').tobytes()
            h=hashlib.sha256(raw).hexdigest()[:20]
            if h not in samples:samples[h]=base64.b64encode(zlib.compress(raw,6)).decode()
            row.update(sample=h,dims=numeric.shape[2],ranges=[[float(a.min()),float(a.max())] for a in np.moveaxis(numeric,2,0)])
        if display is None:
            tex=blank(row)
            result=tex
        elif mode==1: # losslessly transfer packed R11G11B10 through four byte lanes
            assert row['format']=='R11G11B10_FLOAT'
            sw,sh=row['size']
            tex=sample(np.frombuffer(zlib.decompress((R/(src+'.z')).read_bytes()),'u1').reshape(sh,sw,4))
            result=u8(hdr(rgb(display)))
        elif mode==2:
            tex=np.stack([packed&255,packed>>8,valid*255],axis=2).astype('u1')
            result=u8((normals*.5+.5)*valid[...,None])
        elif mode==3:
            tex=u8(rgb(display));result=u8((tex.astype('f')/255)**(1/2.2))
        else:
            tex=result=u8(rgb(display))
        x=(i-1)%6*W;y=(i-1)//6*H
        atlas[y:y+H,x:x+W,3]=255
        atlas[y:y+H,x:x+W,:tex.shape[2]]=tex
        layers[i]=result
        Image.fromarray(result).save(OUT/f'{i:02}.png')
        y=i*46
        ink.rectangle((0,y,W-1,y+45),fill=(8,13,20,239))
        ink.text((12,y+21),f"{i:02d}   {row['name']}   /   {status}    ·    {title}",font=font(16),fill='#ffe571',anchor='lm')
        ink.text((W-14,y+21),'← →  切换     0  总览',font=font(14),fill='white',anchor='rm')
    # Real resources are identified by event-resource[-slice]. Derived diagnostics
    # explicitly disclose differences in semantics and units.
    def missing(i,msg):add(i,'待定位','缺少可靠输入',msg)
    # Reduce illumination variation without claiming material inversion.
    albedo=np.where(valid[...,None],lighting/np.maximum(lighting.max(2,keepdims=True),.20)*.45,0)
    add(1,'近似','局部颜色归一化','取角色光照色，按像素最大分量归一化。仍含光照与反射，不能视为原始反照率。','8159-57293',lighting,albedo,3,values='输入 RGB · 线性候选')
    missing(2,'没有确认独立的对象深度写入，主深度单列展示。')
    add(3,'近似','绘制区间辅助图','按 RT 57293 相邻区间差分与 RT 57115 掩码显示 EID。没有证据证明它是模板整数。','6228-57115',owner,toneid(owner),values='绘制区间 EID · 0 为未归属')
    final=sample(get('12060-21812'))
    add(4,'原始读回','最终交换链 · 含 UI','最后一次绘制后的 10 位交换链，Present 12123 对应同一资源。按归一化坐标点采样，未重做 UE 曝光。','12060-21812',final,final,values='交换链 RGB · 10 bit UNORM')
    add(5,'近似','PSO 分类','按源管线编号分色，0 为未归属。一个 PSO 可以包含多个着色分支，颜色不代表 UE 着色模型。','8159-57293',pso,toneid(pso),values='PSO 资源编号')
    missing(6,'没有分离出光照前的材质 AO。请勿与场景 AO 混用。')
    missing(7,'尚未定位金属度分量，不能按武器或材质外观赋值。')
    add(8,'近似','主深度覆盖率','主深度非清屏区域显示白色，其他区域显示黑色。只表示二值覆盖，不能测量透明度。','6228-57117',valid,valid,values='二值覆盖')
    missing(9,'未确认粗糙度分量、平方或反转规则。高光宽度不能直接换算。')
    missing(10,'未定位独立的各向异性强度与方向。')
    scene=get('10795-57434')
    add(11,'候选','场景合成 · UI 前','RT 57434 在 10733 写入，在 10795 被读取。按 c/(1+c) 与显示伽马预览，尚未证明等同于 UE 的取样位置。','10795-57434',scene,scene,1,values='场景 RGB · 浮点')
    add(12,'原始读回','主深度 · 设备值','D32S8 的深度分量。按有效范围拉伸，近端亮、远端暗。未套用 UE 线性距离的循环显示公式。','6228-57117',depth,np.where(valid,.08+.92*(depth-zmin)/(zmax-zmin),0),values='设备深度 · 0 为清屏')
    eye=get('9603-57399')
    add(13,'候选','局部附加颜色层','仅见眼部附近的局部写入。放大 4 倍显示以便检查，未证实是单独半透明合成层。','9603-57399',eye,eye*4,1,values='局部 RGB · 放大前')
    missing(14,'局部颜色目标没有 Alpha，尚未确认独立混合权重。')
    extra=get('8159-57295')
    add(15,'近似','第二颜色目标 · 响应强度','显示第二颜色目标的亮度。包含照明响应，不能反推材质高光参数。','8159-57295',extra,extra@np.array([.2126,.7152,.0722],dtype='f'),1,values='RT1 RGB · 浮点')
    add(16,'候选','局部材质颜色 · 切片 0','颜色数组与 RG 权重数组同区域写入，之后由计算着色器访问。尚未确认散射参数的物理含义。','8159-57296',scatter,scatter,3,values='数组 RGB · UNORM')
    add(17,'推导','八面体法线 · 空间待证','低字节 X、高字节 Y，反折并单位化。输入为 NORMAL，未验证与 UE 世界轴及法线贴图的对应关系。零背景用主深度排除。','6228-57116',np.where(valid[...,None],normals,0),normals,2,values='法线 XYZ · 未变换坐标系')
    missing(18,'切线基未验证。仅凭法线无法确定原始切线方向。')
    add(19,'近似','屏幕空间邻域遮挡','用主深度 2、5、11 像素邻域的遮挡差异估计。非游戏 AO 输出，边缘和离屏部分不可靠。','6228-57117',ao,ao,values='遮挡估计 · 1 为无遮挡')
    missing(20,'缺少独立自定义深度及对应尺度，不能显示绝对距离。')
    add(21,'近似','相对深度 · 无单位','使用反深度的有效范围归一化。投影及比例未标定，不能读作米或厘米。0 也可能是背景。','6228-57117',relative,relative,values='相对深度 · 无单位')
    velcolor=np.dstack([.5+velocity*180,np.linalg.norm(velocity,axis=2)*330])
    add(22,'候选','双分量运动候选','6376–6421 写入，6486 与深度一起读取。以中灰为原点放大 RG。未验证抖动、方向、时间尺度。','6421-57154',velocity,velcolor,values='向量 RG · 原始半精度')
    pre=sample(get('11323-57440'))
    add(23,'候选','映射输入 · R11G11B10','11323 读取 57440 并输出至 57472。保留浮点样本，预览采用压缩曲线。尚未确认预曝光约定。','11323-57440',pre,pre,1,values='输入 RGB · 浮点')
    post=sample(get('11323-57472'))
    add(24,'候选','映射输出 · 10 bit','11323 输出，11361 读取。显示 10 位归一化值，后续仍有颜色处理。不能证明与 UE 的 HDR 映射输出完全等价。','11323-57472',post,post,values='输出 RGB · UNORM')
    Image.fromarray(atlas).save(DATA/'planes.png',compress_level=2)
    Image.fromarray(np.array(labels)).save(DATA/'legend.png')
    grid=u['grid']
    overlay=Image.new('RGBA',(W,H),(0,0,0,0))
    d=ImageDraw.Draw(overlay)
    for j,i in enumerate(grid):
        if not i:continue
        x=j%4*240;y=j//4*136;e=rows[i-1]
        d.rectangle((x,y,x+239,y+135),outline='#070a0e',width=2)
        d.rectangle((x+2,y+111,x+237,y+133),fill=(6,10,14,217))
        d.text((x+8,y+115),e['name'],font=font(13,True),fill='#ffef42')
        d.text((x+230,y+122),e['status'],font=font(11),fill='#e5e9f0',anchor='rm')
    overlay.save(DATA/'grid.png')
    u.update(frame=2094,capture=CAP_HASH,width=W,height=H,depthRange=[zmin,zmax],validPixels=int(valid.sum()))
    (OUT/'manifest.json').write_text(json.dumps(u,indent=1,ensure_ascii=False),encoding='utf8')
    (OUT/'samples.json').write_text(json.dumps(samples),encoding='ascii')
    (DATA/'effects').mkdir(exist_ok=True)
    text=(ROOT/'src'/'Overview.fx.in').read_text(encoding='utf8')
    repl={'ITEMS':'\\0'.join(['Overview']+[e['en'] for e in rows])+'\\0','GRID':','.join(map(str,grid)),'MODE':','.join(str(e['mode']) for e in rows)}
    for k,v in repl.items():text=text.replace('@'+k+'@',v)
    (DATA/'effects'/'Overview.fx').write_text(text,encoding='utf8')
    print('24 channels;',len(samples),'unique numerical planes;',int(valid.sum()),'valid depth samples')
if __name__=='__main__':main()
