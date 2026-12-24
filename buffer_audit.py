"""Check both replays, local test results and the installation baseline."""
import json, shutil, zlib
from channels import INDEX, OUT, ROOT, R, np
from test_buffers import SITE, check_destination, hashfile

def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def main():
    check_destination()
    m = read(OUT/'manifest.json')
    v = read(OUT/'verification.json')
    web = read(OUT/'browser.json')
    session = read(OUT/'native/session.json')
    start, end = [read(OUT.parent/f'baseline-{s}.json') for s in ('start','end')]
    def hashes(b):
        return {x['name']:x['sha256'] for p in b['profiles'] for x in p['files']}
    assert hashes(start) and hashes(start)==hashes(end) and start['steam_build']==end['steam_build']
    assert session['code']==0 and session['originals_unchanged'] and v['protectedFilesUnchanged']
    assert not v['issues'] and v['restored'] and v['overview']['outsideTolerance']==0
    assert len(v['nativeChannels'])==24 and not any(a['outsideTolerance'] for a in v['nativeChannels'])
    assert len(web['record'])==24 and web['restored'] and web['cells']==12 and not web['errors']
    assert all(x['readback'] for x in web['record'])
    assert not list(SITE.glob('run-*')) and not list(SITE.rglob('*.dll'))
    for p in [ROOT/'COD_Buffers_2094.html', OUT/'manifest.json', OUT/'verification.json', OUT/'UE59.md']:
        assert hashfile(p)==hashfile(SITE/p.name)
    results = {}
    for k in sorted({a['source'] for a in m['entries'] if a['source']}):
        w,h,fmt=INDEX[k.split('-')[1]]['desc']
        a,b=[zlib.decompress((r/(k+'.z')).read_bytes()) for r in (R,R.parent/'rdc_repeat')]
        assert len(a)==len(b) and len(a)%(w*h)==0
        diff=(np.frombuffer(a,'u1')!=np.frombuffer(b,'u1')).reshape(w*h,-1)
        results[k]=dict(format=fmt,texels=w*h,changed=int(diff.any(axis=1).sum()),bytesChanged=int(diff.sum()))
    (OUT/'repeat.json').write_text(json.dumps(results,indent=2),encoding='utf8')
    same=sum(x['changed']==0 for x in results.values())
    lines=['# COD 第 2094 帧 · 游戏目录离线测试报告','',
           f"Steam 构建 {end['steam_build']}，基线复核时间 {end['time']}。测试目录为 `{SITE}`。",
           f"独立 D3D12 WARP 测试进程为 `{v['session']}`，退出后已清理。未启动或接入正式客户端。抓帧 SHA-256 为 `{v['hash']}`。没有证据表明该抓帧来自当前 Steam 构建。",'',
           '## 五阶段验收','',
           '1. 复核 UE 5.9 本机配置、菜单及渲染代码。24 个材质入口和默认 4×4 总览顺序见 [源码索引](UE59.md)。',
           f'2. 检查 COD 原始输入。两次回放中 {same}/{len(results)} 份所用纹理逐字节一致。通道来源见下表。',
           f"3. 通过 ReShade 接口轮换 24 个单项。与本地 CPU 参考图比较，单项内容区最大差 {max(a['maxError'] for a in v['nativeChannels'])}/255，排除底部 46 行说明。总览最大差 {v['overview']['maxError']}/255，返回总览后逐字节恢复。未手动验证 Home 面板。",
           '4. 从游戏目录打开 HTML，自动测试 12 个总览格、24 个菜单项、像素信息、读回图哈希、返回、检索及窄屏布局。均通过。',
           f'5. 对比测试前后 HQ 与 SP26 的 {len(hashes(start))} 个基线文件，SHA-256 一致。测试子目录未残留运行时 DLL 或临时会话。','',
           '## 通道对应情况','',
           '16 项有读回、候选或辅助画面，8 项缺少可靠输入。场景深度是设备值，法线空间未证实。两端图像一致只验证本地实现，未与 UE 运行时逐项验证等价性。','',
           '|通道|状态|依据|事件号与资源号|','|---|---|---|---|']
    lines += [f"|{a['name']}|{a['status']}|{a['title']}|{a['source'] or '—'}|" for a in m['entries']]
    lines += ['', '## 两次回放原始数据对比','',
              '逐像素对比两次导出的原始字节。任意分量发生变化即计入。着色器误差另用固定的第一次输入衡量。回放差异的原因尚未确定。','',
              '|事件号与资源号|格式|变化像素|总像素|变化比例|','|---|---|---:|---:|---:|']
    lines += [f"|{k}|{r['format']}|{r['changed']}|{r['texels']}|{r['changed']/r['texels']:.6%}|" for k,r in results.items()]
    lines += ['', '[通道清单](manifest.json) · [读回验收](verification.json)','']
    (OUT/'REPORT.md').write_text('\n'.join(lines),encoding='utf8')
    shutil.copyfile(OUT/'REPORT.md',SITE/'REPORT.md')
    print(same,len(results),len(hashes(start)), {k:r for k,r in results.items() if r['changed']})

if __name__=='__main__':
    main()
