# 三角洲行动（UE4 定制延迟渲染）F8 实时 GBuffer 与性能诊断规范

> **适用版本**：`DfLive.addon64 v1.0` + `profiles/df_ue4.py` + `live_buffers_worker.py` + `f8_launcher_gui.py v3.0`  
> **实证基准**：
> - 局内实机帧：`wegame_2026.12.23_20.31.44_frame27288.rdc`（输出 `3440×1440`，内部 DLSS 渲染 **`2296×964`** / 有效视口 `2295×961`，宽/高 `66.7%`，像素量 `44.5%`）
> - 大厅角色帧：`DF-Wen4.rdc`（原生 `3440×1440`）  
> **证据来源**：RenderDocBread (`qTinecmaTool.exe`) + Bread AI (`replaylab-ai.exe`, 任务 `d8eea2ca8d5d4abf9471d559dc859efb`) + `IPCClient` DXIL 反汇编与常量缓冲校验。

---

## 1. 关键架构实证结论

1. **跨场景统一的 7-MRT + DSV BasePass 签名**：
   - 无论原生分辨率（`DF-Wen4` `3440×1440`）还是 DLSS 动态超分（`frame27288` `2296×964`），BasePass 均绑定 7 个同尺寸单采样颜色目标与 1 个 `D32S8_TYPELESS` 深度目标。
   - `DfLive.addon64` 在 `on_bind_rt` / `on_render_pass` 中直接通过 **7-MRT 槽位格式签名** 锁定全部 GBuffer 句柄，并动态锚定 `(g_fullW, g_fullH)`。
2. **D3D12 `TYPELESS` 资源本体**：
   - `GBufferB`、`GBufferC` 底层资源为 `R8G8B8A8_TYPELESS`，`GBufferD`、`GBufferE`、`ShadowMask` 为 `B8G8R8A8_TYPELESS`。
   - `DfLive.addon64` 在创建 readback 缓冲时统一映射到同族定型格式（`R8G8B8A8_UNORM` / `B8G8R8A8_UNORM` / `R10G10B10A2_UNORM`），确保 `CopyTextureRegion` 与 `Map` 100% 合法稳定。
3. **非标准 UE4 定制编码（DXIL 实证避坑）**：
   - **`GBufferA` (`RT1`, `R10G10B10A2_UNORM`)**：**不是**标准 UE4 的 `XYZ = n*0.5+0.5`，而是 **`RG` 10+10-bit 八面体编码世界法线**（`EID 7770` PS L896–924），`B` 通道打包 `(flag * 512 + sat(val) * 255) / 1023`。
   - **`Velocity` (`RT4`, `R16G16B16A16_UNORM`)**：`RG` 使用**带符号平方根压缩 NDC 位移** `enc = sign(d) * sqrt(|d|) * 0.352846 + 0.499992`（仅动态实例写入，静态物体为 `0`），`BA` 存 32-bit float ΔZ 高低 16 位；后段 `EID 11268 VelocityCombineMain` 另行生成输出分辨率 `R16G16_FLOAT` 全屏合并运动矢量。
   - **`GBufferE` (`RT6`, `B8G8R8A8_TYPELESS`)**：`EID 7770` L771–814 实证在 BasePass 内采样 **3D Sparse Volume GI 砖块寻址与图集纹理** 并写入 `.r`。
4. **水体二次 BasePass 改写与深度安全红线**：
   - `frame27288` `EID 9996` 以 `RT0=R77109` 再次写入同一批 `R40547..40551`（像素 `(287,602)` 历史已证实）。`DfLive.addon64` 锁定主不透明 `RT0`（`g_primarySceneColor0`）并在首次 `RT → SRV` 屏障拦截，防止被后续水体覆写。
   - 实机 **严禁直接拷贝 `D32S8_TYPELESS` / `R16_TYPELESS` 深度资源**（杜绝 `DXGI_ERROR_DEVICE_REMOVED`），深度视图采用安全彩色 `HZB (R16_FLOAT mip>=9)`，阴影图集池（7× `4096²` + 2× `2048²` + 11× `1024²`）通过 `perf.json` 盘点显存预算。

---

## 2. 物理源 Buffer 实证映射表（`frame27288.rdc`）

| Addon Role | `frame27288` 证据 (`EID` / `ResId`) | 底层格式与尺寸 | 捕获点 | 精确解码公式 | 驱动视图 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `HZB_DEPTH` | `EID 4356..4380` / `R40552, 40553` | `R16_FLOAT`, `2048×512 mip=11` | `UAV→SRV` / 帧尾回退 | Reversed-Z 对数映射 `z = near / max(d,1e-6)`，固定曝光 `0.15..300m` | `G1` |
| `GBUFFER_A` | `EID 5511..7770 RT1` / `R40547` | `R10G10B10A2_UNORM`, `2296×964` | 7-MRT 锁定 + `RT→SRV` | 10+10b 八面体逆解 `RG → OctDecode → n*0.5+0.5` | `G2` |
| `GBUFFER_B` | `EID 5511..7770 RT2` / `R40548` | `R8G8B8A8_TYPELESS`, `2296×964` | 7-MRT 锁定 + `RT→SRV` | `R`=Metallic、`G`=Specular、`B`=Roughness、`A&0xF`=ShadingModelID | `G4 / B1 / B2` |
| `GBUFFER_C` | `EID 5511..7770 RT3` / `R40549` | `R8G8B8A8_TYPELESS`, `2296×964` | 7-MRT 锁定 + `RT→SRV` | `RGB`=sRGB BaseColor、`A`=MaterialAO；联立 GBufferB 校验 PBR 能量 | `G3 / B3` |
| `VELOCITY_BASE` | `EID 5511..7770 RT4` / `R40540` | `R16G16B16A16_UNORM`, `2296×964` | 7-MRT 锁定 + `RT→SRV` | `u=(rg-0.499992)/0.352846; v_ndc=sign(u)*u²`（动态对象掩码） | `T1`（回退/KPI） |
| `GBUFFER_D` | `EID 5511..7770 RT5` / `R40550` | `B8G8R8A8_TYPELESS`, `2296×964` | 7-MRT 锁定 + `RT→SRV` | BGRA→RGBA 模型自定义通道叠加 `GBufferC.A` 材质 AO | `B4` |
| `GBUFFER_E` | `EID 5511..7770 RT6` / `R40551` | `B8G8R8A8_TYPELESS`, `2296×964` | 7-MRT 锁定 + `RT→SRV` | `.r` 预计算阴影 / 3D Sparse Volume GI 因子 | `REF (17)` |
| `SCENE_COLOR` | `EID 7980..9126 RT0` / `R78622` | `R16G16B16A16_FLOAT`, `2296×964` | 光照后 `RT→SRV` | 固定 EV 对数伪彩 `ev=log2(lum)` + `>8.0` 过曝洋红告警 | `L1` |
| `SHADOW_MASK` | `EID 8127..9112` / `R76075` | `B8G8R8A8_TYPELESS`, `2296×964` | 单 RTV+DSV + `RT→SRV` | 阴影可见度灰度 + `perf.json` 4K 阴影池 MB 与 `shadow_draws` | `L2` |
| `SSAO` | `EID 7930` / `R29354` | `R8_UNORM`, `2296×964` | `UAV→SRV` | `SplitBentNormalAOCS` 线性遮蔽灰度 | `L3` |
| `SSR` | `EID 9814` / `R40581` | `R16G16B16A16_FLOAT`, `2296×964` | 单 RTV 无 DSV + `RT→SRV` | `RGB` Reinhard HDR + `A` 置信权重边缘高亮 | `L4` |
| `VELOCITY_COMB` | `EID 11268` / `R40597` | `R16G16_FLOAT`, `3440×1440` | `UAV→SRV` | `VelocityCombineMain` 全屏合并速度 HSV（方向=色相，幅度=亮度） | `T1`（优先） |
| `SEP_TRANS` | `EID 10549..10854` / `R40557` | `R16G16B16A16_FLOAT`, `2296×964` | 单 RTV+DSV + `RT→SRV` | 独立半透明覆盖热力图 + `trans_cov_pct` + `trans_draws` | `T2` |

---

## 3. 16+1 诊断视图速查表（`G / B / L / 4`）

- **`G` 组（GBuffer 基础）**：`G1` 线性深度 (HZB) · `G2` 世界法线 (GBufferA Oct10) · `G3` 基础色 (GBufferC sRGB) · `G4` 着色模型 (ShadingModelID 占比)
- **`B` 组（PBR 规范）**：`B1` 粗糙度（低粗糙 `<0.25` 驱动 SSR 负载） · `B2` 金属度与高光（`0.1..0.9` 非二值洋红告警） · `B3` PBR 能量合规检查（非金属 `<30` 蓝 / `>240` 红 / 暗金属 `<180` 橙） · `B4` 材质数据 D / 材质 AO
- **`L` 组（光照与阴影）**：`L1` 场景曝光 EV 伪彩 · `L2` 屏幕阴影遮罩与 4K 阴影池预算 · `L3` 环境光遮蔽 SSAO · `L4` 屏幕空间反射 SSR
- **`4` 组（时序与性能）**：`T1` 运动矢量（DLSS/TAA 鬼影排查） · `T2` 独立半透明覆盖 · `T3` 渲染缩放与分阶段 Pass 预算卡 · `T4` RT 与 3D 体积显存账本
- **参考视图 `17`**：`GBufferE` 预计算阴影 / 3D Sparse Volume GI 因子

---

## 4. 离线真值回放与实机验证命令

```powershell
# 1. 编译 CodLive.addon64 与 DfLive.addon64
cmd /c build_cod_live_addon.cmd

# 2. 运行全部 5 套自动化测试（含 UE GBuffer 编解码、PBR 合规、延迟基准与 DF 启动器自动补齐）
py -3 tests\test_ue_gbuffer.py
py -3 tests\test_perf_buffers.py
py -3 tests\cod_overlay.py
py -3 tests\test_f8_launcher_gui.py
py -3 -m unittest tests\test_guard.py

# 3. 从真实 DF 局内截帧离线导出全部 GBuffer 并生成单文件 HTML 报告
py -3 tools\rdc_gbuffer_export.py --capture "C:\Users\Administrator\Desktop\DF_Capture\wegame_2026.12.23_20.31.44_frame27288.rdc" --out-dir output\df_rdc_gt --run-worker --export-html

# 4. 启动图形化一键启动器（自动识别三角洲目录，支持一键补齐、F8 预览与一键还原）
py -3 f8_launcher_gui.py
```
