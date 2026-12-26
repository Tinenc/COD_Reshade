# 三角洲行动（WeGame 版）双阶段注入链路 · 修改路径与 Buffer 说明

> 分支 `feat/df-ue-gbuffer-f8`；实机验证日期 2026-12-27（3440×1440，RTX 4090，ACE 反作弊保护环境）。
> 状态：**全部打通** —— ReShade 6.9.1 在 ACE 保护的 stage-2 进程内初始化，DfLive.addon64 实时捕获 17 项 GBuffer/统计，F8 面板像素级验证真实缩略图，F10 HTML 报告导出正常。

---

## 1. 问题与解法

三角洲行动 WeGame 版由 ACE 反作弊保护，分两阶段启动：

```
WeGame → stage-1 (DeltaForceClient-Win64-Shipping.exe, 不受保护, ppid=WeGame)
       → ACE-Helper/ACE-Setup64
       → stage-2 (同名进程, 受 ACE 内核驱动保护, 外部注入 err=5)
```

- 应用目录代理 DLL（`dxgi.dll`/`d3d12.dll`/`d3d11.dll`）被 ACE 拒绝加载。
- stage-2 受 ACE 内核保护：外部 `VirtualAllocEx` 失败。
- **解法**：注入不受保护的 stage-1，钩挂 `kernelbase!CreateProcessInternalW`；stage-1 孵化 stage-2 时强制 `CREATE_SUSPENDED`，用**创建者原生句柄**（`pi.hProcess`，ACE 尚未初始化）注入 `ReShade64.dll`，再 `ResumeThread`。

实测链路（`build/df_reshade/stage1/df_bootstrap_hook.log`）：

```
[01:50:28.316 pid=61952] Hook installed on kernelbase!CreateProcessInternalW target=00007FFE8284B770 patchLen=17 tramp=00000000039C0000
[01:50:31.480 pid=61952] CreateProcessInternalW target=1 cmd='...\DeltaForceClient-Win64-Shipping.exe' --cpu_virtual_shm_name=2001918_cpu_virt_check
[01:50:31.493 pid=61952] Spawned target child pid=67132 tid=67136 hProc=0x5A0 hThr=0x6F4
[01:50:32.170 pid=61952] [native-handle] CreateRemoteThread(pid=67132) OK tid=67140 hmod_low32=0xC5D00000
[01:50:32.170 pid=61952] ResumeThread(pid=67132) prevCount=1
[01:50:32:095] ReShade 6.9.1 initializing into DeltaForceClient-Win64-Shipping.exe ✓
```

---

## 2. 修改路径（完整清单）

### 2.1 新增

| 文件 | 角色 |
| :--- | :--- |
| `src/df_bootstrap_hook.cpp` | **DF stage-1 引导钩子**。注入 stage-1 后内联钩挂 `kernelbase!CreateProcessInternalW`（17B prologue 绝对跳转 + 蹦床）。目标 child（Shipping）强制 `CREATE_SUSPENDED`，经 `pi.hProcess` 注入 `stage1/ReShade64.dll`，`ResumeThread`。日志落 `stage1/df_bootstrap_hook.log` |
| `build_df_bootstrap_hook.cmd` | 钩子单独编译脚本（`cl /O2 /MT /LD` → `build/df_reshade/DfBootstrapHook64.dll`）。GUI Step 2b 自动调用 |
| `tools/df_inject_driver.py` | 双阶段注入驱动器（`deploy/services/launch/verify/f8` 五阶段 + FFT 模板匹配 + 进程监控注入 + OCR/截图取证辅助） |
| `tools/df_inject_watch.py` | **常驻 stage-1 注入守望**（5ms 轮询快照）。GUI Step 6 拉起。**PID 复用防护**：`seen` 以 `pid→(creation_time, exe)` 标记，死亡剔除——修复了"PID 被系统复用后新 stage-1 被误跳过"的实机 bug |
| `tools/ocr_shot.ps1` | Windows 内置 OCR（Windows.Media.Ocr）取证脚本，输出词条+坐标 |
| `profiles/df_ue4.py`（及 `profiles/__init__.py`） | DF UE4 档案：7-MRT 槽位签名、通道解码（八面体法线/√NDC 速度等）、16+1 通道面板定义 |
| `src/DfLive.fx` | DF UE4 专用 ReShade 效果源（叠加叠加/伪彩） |
| `src/df_live_addon.cpp` | DfLive.addon64 源：on_bind_rt/on_render_pass 锁定 7-MRT，readback + 落盘 manifest/perf/state |
| `docs/f8/DF_UE_GBuffer_Spec.md` | RenderDoc/DXIL 实证 buffer 解码规范（理论基准） |
| `tests/test_ue_gbuffer.py` | DF 全链路回归（解码公式/面板/报告/launcher auto-heal 7 步，含 stage1 部署契约与 WATCHER 存活断言） |

### 2.2 修改

| 文件 | 改动 |
| :--- | :--- |
| `f8_launcher_gui.py` | ① `RESHADE_INI_DF_TEMPLATE`：DF 走 `[ADDON] AddonPath=.` + `[OVERLAY] TutorialProgress=4`（消提示条）；② Step 2b 钩子自动编译；③ Step 3 DF 分支：写 ReShade.ini、**移除失效代理** dxgi/d3d12/d3d11（COD 分支不变）；④ Step 5 部署 `build/df_reshade/stage1/`（钩子+ReShade64）；⑤ Step 6 追加 WATCHER 服务；⑥ `running_from_dir()`：游戏运行守卫改为按**进程映像路径**限定目录（ACE 隐藏路径时保守拦截）；⑦ `stop_stack`/`restore_game_dir` 同步清理钩子/代理/ReShade64 |
| `build_cod_live_addon.cmd` | 一键产出三件 DLL：CodLive.addon64 + DfLive.addon64 + **DfBootstrapHook64.dll** |
| `live_buffers_worker.py` / `perf_snapshot.py` | DF UE4 7-MRT 解码/统计链路（Oct 法线、√NDC 速度、PBR 能量校验、RT 账本） |
| `cod_f8.py` / `studio_preview/f8_channels.py` / `cod_live_host.py` / `watchdog.py` | F8 面板三模式（总览/2 右栏/3 单项）、DF 通道加载、host 状态中继、服务看门狗 |
| `tests/test_f8_launcher_gui.py` | 移除破坏性 `rmtree(output/)` teardown（曾误删实机取证）；卡片断言改 20s 轮询等待 |
| `README.md` | DF 双阶段注入使用说明 |

---

## 3. Buffer 说明（实机 17 项，state.json 全「真实捕获/统计」）

所有 GBuffer 底层为 `TYPELESS` 资源，addon 统一映射同族定型格式 readback，`CopyTextureRegion+Map` 合法稳定。内部 DLSS 渲染 `2296×964`（67%，输出 3440×1440）。

| # | role | 面板通道 | 底层格式/尺寸 | 内容与解码 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | `HZB_DEPTH` | G1 线性深度 | `R16_FLOAT` 2048×512, 11 mip | Reversed-Z 对数映射 `z=near/max(d,1e-6)`，固定曝光 0.15–300m；**严禁直拷 `D32S8_TYPELESS`**（防 TDR） |
| 2 | `GBUFFER_A` | G2 世界法线 | `R10G10B10A2_UNORM` 2296×964 | 非标准 UE4：`RG` 10+10bit **八面体编码**世界法线（OctDecode→`n*0.5+0.5`），`B`=flag*512+sat(val)*255 |
| 3 | `GBUFFER_C` | G3 基础色 | `R8G8B8A8_TYPELESS` | `RGB`=sRGB BaseColor、`A`=MaterialAO |
| 4 | `GBUFFER_B` | G4 着色模型 | 同上 | `A&0xF`=ShadingModelID（默认/次表面/预积分皮肤等） |
| 5 | `GBUFFER_B` | B1 粗糙度 | 同上 | `B`=Roughness |
| 6 | `GBUFFER_B` | B2 金属度与高光 | 同上 | `R`=Metallic、`G`=Specular |
| 7 | `GBUFFER_C` | B3 PBR 能量合规 | 同上 | 联立 GBufferB：`diffuse+specular≤1` 校验，超标高亮 |
| 8 | `GBUFFER_D` | B4 材质 D/AO | `B8G8R8A8_TYPELESS` | BGRA→RGBA 模型自定义通道叠加 `GBufferC.A` 材质 AO |
| 10 | `SHADOW_MASK` | L2 阴影图集 | `B8G8R8A8` 池 7×4096²+2×2048²+11×1024² | 屏幕阴影预算盘点（统计） |
| 11 | `SSAO` | L3 环境光遮蔽 | 2296×964 | 屏幕空间 AO 强度 |
| 12 | `SSR` | L4 屏幕空间反射 | 2296×964 | SSR 反射信号 |
| 13 | `VELOCITY_COMB` | T1 运动矢量 | `R16G16_FLOAT` 1720×720（合并输出） | `RG`=**带符号 √ 压缩 NDC** `enc=sign(d)·√|d|·0.352846+0.499992`（动态对象），`BA`=ΔZ float 高低 16 位；`VELOCITY_BASE`(RT4) 为 7-MRT 源头 |
| 14 | `SEP_TRANS` | T2 独立半透明覆盖 | 2296×964 | 独立半透明通道覆盖 |
| 15 | `PASS_BUDGET` | T3 渲染缩放/Pass 预算 | 统计 | 内部分辨率/输出比（本例 66.7%）与 pass 耗时预算 |
| 16 | `RT_LEDGER` | T4 RT 与 3D 显存账本 | 统计 | RT/纹理资源占用盘点（perf.json） |
| 17 | `GBUFFER_E` | GBufferE 参考 | `B8G8R8A8_TYPELESS` | `.r` 预计算阴影 / 3D Sparse Volume GI 因子 |

**捕获点**：7-MRT BasePass 锁定（`bp_rt1_gbufa`…`bp_rt6_gbufe` + 深度），`RT→SRV` 屏障后 readback；HZB 走 `UAV→SRV`/帧尾回退；场景颜色 `RT0` 光照后（L1，本分支面板当前未占槽位）。

---

## 4. 部署/运行契约

- **DF 目录部署物**：仅 `ReShade.ini`（`[ADDON] AddonPath=.`、`TutorialProgress=4`）+ `DfLive.addon64` + `DfLive.fx`。**不部署任何代理 DLL**（`restore_game_dir` 会把三者移除）。
- **stage1 目录**：`build/df_reshade/stage1/{DfBootstrapHook64.dll, ReShade64.dll}`（GUI Step 5 自动同步）。
- **运行**：GUI 一键 → WORKER/HOST/OVERLAY/**WATCHER** 四服务；守望自动注入 stage-1；游戏从 WeGame 启动或直接跑 `DeltaForceClient.exe` 均可（后者约 1 分钟后 ACE/rail 会令其自退，仅供链路自测）。
- **F8 面板**：`1` 总览 / `2` 右栏 / `3` 单项 / `G B L 4` 分组 / `P` 暂停 / `F10` HTML 报告（16 张内嵌图）/ `Esc` 返回 / `F8` 开关。
- **回归**：`py -3 tests/test_ue_gbuffer.py`（DF 链路）与 `py -3 tests/test_f8_launcher_gui.py`（COD 链路不受影响）。
