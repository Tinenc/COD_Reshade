# COD HQ F8 性能诊断系统：实现架构与 16 分量设计总结

> **适用版本**：`CodLive.addon64 v3.3` + `live_buffers_worker.py v4.1` + `f8_launcher_gui.py v2.3` + `perf_snapshot.py`  
> **实证基准**：`COD_RDC_cod_frame5081.rdc`（3440×1440 输出 / 2288×960 DLSS Quality 内部渲染 / 1144×480 半分辨率 4x MSAA），经 RenderDocBread + BreadMCP DXIL 反汇编与无损 DDS 校验。  
> **相关文档**：[IW9 DXIL 性能缓冲实证规范](COD_Perf_Buffer_Spec.md) · [界面交互与原型说明](README.md)

---

## 1. 系统定位与核心问题

这套系统将《使命召唤 HQ》（IW 9.0 引擎）运行时的 D3D12 渲染管线转化为一套**零卡顿、固定物理标尺、可与自研 / UE5 横向对标的 16 视图 TA/引擎实时诊断工作台**。

它解决的核心问题不是“复刻一份 Deferred G-Buffer 预览”，而是直接回答 TA 与引擎程序员在跑图时最关心的四个性能因果问题：
1. **几何与 LOD (`G`)**：模型减面距离合理吗？远景代理何时接管？有没有 `<1~4 px/tri` 的微三角形浪费 2×2 quad？
2. **着色负载 (`B`)**：IW9 如何用 VBR + Software VRS 省算力？4x MSAA 哪些植被/镂空边缘爆成 4 样本？半透明覆盖多大面积？
3. **光照、阴影与 Probe (`L`)**：漫射辐照度过渡连续吗？3D Lightgrid Probe 与 CSM 级联阴影占了多少预算？
4. **时序、上采样与带宽 (`4`)**：动态物体有没有漏写运动矢量（DLSS 鬼影根因）？体积雾降分辨率网格多大？全帧 RT 显存总账是多少？

---

## 2. 四层解耦工程架构

```text
[cod.exe / sp26-cod.exe 进程内]
  CodLive.addon64 (v3.3, ReShade 6.9 D3D12 Addon)
    ├─ on_init_resource / tag_mrt_signature : 动态识别全/半/1/4 分辨率 RT 与多 MRT 阶段
    ├─ on_barrier (std::shared_mutex 读锁)   : 在 RT/UAV → SRV 屏障点按 10 角色轮询瞬态拦截
    ├─ on_render_technique                  : 独立命令列表执行 g_csVis (4x MSAA 位打包) / Resolve / GPU Timestamp
    └─ on_reshade_present + _beginthreadex  : 2× 步进降采样 + 剥离对齐填充 → 后台写盘 manifest.json / perf.json / *.bin
            │
            ▼ (进程外异步消费，零阻塞游戏渲染线程)
  live_buffers_worker.py (v4.1)
    ├─ NumPy 向量化解码 + 零拷贝 _view_2d + 256 色 _CLUSTER_LUT + _SLOT_CACHE 增量缓存 (~2.2 ms 热路径)
    ├─ _ROLE_LOCK 句柄粘性锁 (600 帧容忍 + >25% 健康度自动升级) + EMA 时间平滑 (α = 0.25)
    └─ 输出固定物理色标 PNG + live_buffers/state.json (source = RESHADE_LIVE_V4_PERF)
            │
            ├─► cod_overlay.py + cod_f8.py   : Win32 UpdateLayeredWindow 逐像素透明置顶面板 (中心 2×2 alpha=0)
            ├─► perf_snapshot.py             : F10 单文件 Base64 HTML 报告直存桌面 / F9 完整快照目录
            └─► f8_launcher_gui.py + process_singleton.py : 7 步自动检测补齐启动器 + 全局单实例接管锁
```

### 核心模块职责表

| 层级 | 文件 | 核心职责与关键实现 |
| :--- | :--- | :--- |
| **进程内采集** | [`src/cod_live_addon.cpp`](../../src/cod_live_addon.cpp) | v3.3 零卡顿采集：定长槽位数组 `kMaxCaps=96`、`std::shared_mutex` 读锁快路径跳过 99.9% 无关屏障；**10 角色轮询**（每 4 帧仅拷 1 个目标角色最多 2 张图）；8 帧采样 1 帧计 Draw/Dispatch（原子流量降 **87.5%**）；4× 载荷压缩（半分辨率 4 切片只导出切片 0，`FLOATZ`/`VELOCITY` 2× 步进降采样并剥离 256B row pitch）；`_beginthreadex` 后台写盘线程（队列合并去重，上限 32）；GPU Timestamp 实测开销 **`0.003~0.007 ms`**。 |
| **向量化解码** | [`live_buffers_worker.py`](../../live_buffers_worker.py) | v4.1 解码器：纯 NumPy 向量化 8×8 tile 唯一三角形计数（替代 8,580 次 Python 循环，与逐 tile `np.unique` 100% 一致）；零拷贝 `_view_2d`、分支无关 `_hsv_to_rgb`、`256` 色 Knuth 哈希 `_CLUSTER_LUT`、先降采样再转 float、跳过被丢弃的 3 个切片、`MAT_RT1` 1/4 分辨率模糊；`_SLOT_CACHE` 与 `_CARD_CACHE`；固定对数深度曝光 `0.15m..200m`；`_ROLE_LOCK` 粘性锁与 `_smooth_kpis` EMA 平滑。 |
| **数据读取桥** | [`studio_preview/f8_channels.py`](../../studio_preview/f8_channels.py) | 定义 4 组 × 4 项 = 16 个性能诊断视图元数据；强制校验 `source == "RESHADE_LIVE_V4_PERF"`（拒绝旧版 v3 覆写）；`_STATE_CACHE` / `_IMG_CACHE` 与 `12s` 新鲜度窗口，彻底与 `PrintWindow` 解耦。 |
| **透明叠加层** | [`cod_f8.py`](../../cod_f8.py) / [`cod_overlay.py`](../../cod_overlay.py) | `UpdateLayeredWindow` 逐像素透明置顶面板（中心 2×2 `alpha = 0` 保留原游戏准星）；区分即时 `ui_dirty` 与节流 `data_dirty`（`~1.1 Hz / 0.90s`）；单项模式左侧列表按 `avail_h` 等比自适应，保证 `1280×720`~`3440×1440` **一页放满 16 项零裁剪**；支持 **`P` 键锁定/继续当前帧**（冻结 `_stamp`）与顶部 4 秒 Toast 提示。 |
| **轻量宿主** | [`cod_live_host.py`](../../cod_live_host.py) | 支持 `--light` 模式：仅保持窗口探测与共享内存心跳，彻底跳过 `PrintWindow(PW_RENDERFULLCONTENT)`、`GetDIBits` 与旧 23 路 `.bmp` 磁盘派生。 |
| **单实例与启动** | [`process_singleton.py`](../../process_singleton.py) / [`f8_launcher_gui.py`](../../f8_launcher_gui.py) / [`Open_F8_Launcher.cmd`](../../Open_F8_Launcher.cmd) | 全局单实例锁 + 启动时清理旧残留 `pythonw` 进程（根治多代叠加层抢置顶、互相覆盖 `state.json`）；7 步自动检测与缺项补齐流水线（检查游戏目录与 Watchdog → 自动编译 Addon → 补齐 ReShade → 同步 Addon/FX → 准备捕获目录并清旧进程 → 拉起三件套 `--light` → `explorer.exe steam://rungameid/1938090` 跨权限启动游戏）；支持 `--autostart-services`。 |
| **报告导出** | [`perf_snapshot.py`](../../perf_snapshot.py) | **`F10` 默认直存桌面**单文件离线可分享 HTML 报告（`COD_HQ_F8_Report_<stamp>.html`），17 张压缩 PNG 去重 Base64 内嵌（实测 **`3.29 MB`**），零外部依赖/CDN；内置 6 KPI 卡、分组筛选、2/4 列切换、`Nearest` 锐化、全屏放大 + **本地拖入自研/UE 截图并排 A/B 对比**（`FileReader` 不上传）、RT 显存条形榜、39 项可搜索指标表，以及前端一键导出 CSV / JSON / Markdown / 打印 PDF。**`F9`** 保留导出完整快照目录（`output/perf_snapshots/<stamp>/`，同步生成 `report.html` 与 `latest_report.html`）。 |

---

## 3. 16 个诊断分量完整拆解（4 组 × 4 项）

### 3.1 `G` 组 · 几何与 LOD（快捷键 `G`）

| 项 | 源缓冲与格式 | DXIL 实证公式 / 位段 | 固定色标 / 判据 | 解决的性能问题 | 自研 / UE5 对标 |
| :-: | :--- | :--- | :--- | :--- | :--- |
| **G1 Mesh Cluster LOD** | `VIS_ID_X4` (`1/2 res R32_UINT x4`) + `FLOATZ_1920` (`R16F`) | `valid = (v & 1) == 1`；`cluster_id = v >> 12`（20-bit 实例索引），结合米制深度划 5 档并描黑边界，准星读出 `Z / Cluster / px·tri⁻¹` | `LOD0 <8m` 蓝 / `8–20m` 绿 / `20–45m` 黄 / `45–90m` 橙 / `>90m` 红 | IW9 无传统 Actor LOD 编号，用米制距离带 + Meshlet 轮廓检查近远景减面节奏 | `Nanite Clusters` / `LOD Coloration` |
| **G2 远景代理 / 管线池** | `VIS_ID_X4` + `FLOATZ_1920` | `pool_flag = (v >> 4) & 1` 叠加 `Z >= 35m` 远景带，输出 `proxy_pct` 与 `p10` 接管距离 | 池 0 蓝 / 池 1 青 / `>=35m` 金 | 核查远景代理 / 静态管线池接管距离是否过早或过晚 | `HLOD Coloration` |
| **G3 三角形密度 (8×8)** | `VIS_ID_X4` | `tri_uid = v >> 6`，8×8 tile 向量化排序统计唯一三角形数 `utris`，换算全分辨率等效 `px/tri = (valid_px * 4) / utris` | `<1` 红 / `1–4` 橙 / `4–16` 黄 / `16–64` 绿 / `>64` 蓝 | 客观定位 `<1~4 px/tri` 微三角形导致的 2×2 quad helper lane 浪费 | `Quad Overdraw` |
| **G4 线性深度 FloatZ** | `FLOATZ_1920` (`full-res R16F mip>=10`) | `F < -1 ? 66193.5/(681.333-F) : (F+1)/0.0138`（英寸 × `0.0254` → **米**） | 固定对数灰度 `0.15m..200m`（近亮远暗） | 检查纵深精度利用；动态锚定当前内部分辨率；固定曝光防止转视角亮度抽动 | `SceneDepth` |

### 3.2 `B` 组 · 着色负载（快捷键 `B`）

| 项 | 源缓冲与格式 | DXIL 实证公式 / 位段 | 固定色标 / 判据 | 解决的性能问题 | 自研 / UE5 对标 |
| :-: | :--- | :--- | :--- | :--- | :--- |
| **B1 VBR 着色队列** | `VBR_QUEUE_ARR3` (`1/2 res R8_UINT arr=3`) | 全部 3 个 `cs_vrs_with_vbr_batching` 队列切片，混合活跃占空比与字节均值 | 热力图：蓝（低）→ 绿 → 黄 → 红（高） | 揭示 IW9 如何用 **VBR 分箱工作队列** 替代传统距离 HLSL Shader LOD | `Shading Binning` / `Shader Complexity` |
| **B2 VRS 着色率** | `VRS_RATE` (`1/2 res R8_UINT`) | `code = v & 7`；`mask = (code==7)?0xF:(((code<<1)&0xE)\|1)`；`samples = popcount(mask)` | `1x` 蓝（省 75%）/ `2x` 绿（省 50%）/ `3x` 黄 / `4x` 红全率 | 检验 Software VRS 实际降率覆盖面与省算力比例 | `r.VRS.Visualize` |
| **B3 MSAA 边缘复杂度** | `VIS_ID_X4` + `g_csVis` | 利用 `VIS_ID_X4` 恒为 `000` 的 `bits [3:1]` 在 GPU 无损打包 `(unique_msaa_samples - 1)` | 深灰蓝=`1` / 青=`2` / 琥珀=`3` / 紫红=`4` | 零额外回读带宽定位植被/铁丝网 Alpha Test 导致的 4 样本逐样本着色爆点 | `MSAA Sample Mask` |
| **B4 前向 / 半透明覆盖** | `FORWARD_X4` (`1/2 res R11G11B10 x4` 第二组 MRT) | `tag_mrt_signature` 识别不透明双 MRT 之后的第二组 MRT，统计 `trans_cov_pct` 与 `trans_draws` | 深底=0；热力图反映半透明亮度与覆盖 | 量化粒子烟雾、玻璃、特效的屏幕覆盖率与 Draw 开销 | `Translucency Overdraw` |

### 3.3 `L` 组 · 光照、阴影与 Probe（快捷键 `L`）

| 项 | 源缓冲与格式 | DXIL 实证公式 / 位段 | 固定色标 / 判据 | 解决的性能问题 | 自研 / UE5 对标 |
| :-: | :--- | :--- | :--- | :--- | :--- |
| **L1 Probe 与漫射辐照度** | `MAT_RT1` (`1/2 res R11G11B10 x4`) + `perf.json` 3D 统计 | 对 `MAT_RT1` 做 1/4 分辨率高斯低通包络 + 青绿**等照度带**，并汇总全部 `Texture3D` 数量/MB | 漫射包络 + 等照度带 + 3D 体积规格 | IW9 内联采样 `Texture3D` Lightgrid 与 6-lobe SG 探针（无独立 Probe ID RT）；核查照度过渡与体积显存 | `Volumetric Lightmap` |
| **L2 CSM 阴影预算** | 实机：`perf.json` DSV + `SUNVIS_ARR4`；离线：`SHADOW_CSM` (`D16 arr=3`) | 离线并排渲染 `C0/C1/C2`；实机叠加 `SunVis` 半影导数与 `csm_w×csm_h×cascades` MB / `shadow_draws` | 规格卡 + 接触半影导数 | **D3D12 实机防崩溃**：严禁在线直拷 `D16` 深度面（避免 `DXGI_ERROR_DEVICE_REMOVED`） | `CSM / VSM Atlas` |
| **L3 太阳阴影可见度** | `SUNVIS_ARR4` (`1/2 res R11G11B10 arr=4`) | 按最早 `barrier_order` 锁定 `cs_sunvis`（排除后段体积雾上采样）；支持 4 层 2×2 反交错 | 线性灰度：白=受光 / 黑=遮蔽 | 检查 CSM + 屏幕空间接触阴影合成后的最终受光质量 | `Screen-Space Shadow` |
| **L4 GTAO 遮蔽** | `GTAO_BENT_ARR4` (`1/2 res R32_UINT arr=4`) | 低 8 位 `(v & 0xFF) / 255.0` 为 AO（高 16 位八面体 Bent Normal 输出至参考视图 `17/06B`） | 线性灰度：白=无遮蔽 / 黑=强遮蔽 | 评估半分辨率 2×2 交错 AO 策略的强度、噪声与边缘稳定性 | `r.GTAO` |

### 3.4 `4` 组 · 时序、上采样与带宽（快捷键 `4`）

| 项 | 源缓冲与格式 | DXIL 实证公式 / 位段 | 固定色标 / 判据 | 解决的性能问题 | 自研 / UE5 对标 |
| :-: | :--- | :--- | :--- | :--- | :--- |
| **T1 运动矢量** | `VELOCITY_1920` (`full-res R16G16F`) | 单位**直接为屏幕像素 `px`**（不可乘分辨率）；`<0.05px` 标暗蓝静态区 | HSV：色相=方向，亮度=`clip(mag/8px, 0, 1)` | 秒查动态蒙皮/植被/特效漏写 MV 导致的 DLSS/TAA 鬼影 | `Visualize Motion Blur` |
| **T2 体积雾 1/4 分辨率** | `FOG_QUARTER` (`1/4 res R11G11B10`) | HDR 色调映射后**故意使用 `NEAREST` 最近邻放大** | 保留 4×4 像素块边界（6.25% 像素量） | 直观检验降分辨率体积雾网格尺度与边缘上采样难度 | `Volumetric Fog` |
| **T3 Cluster 合批粒度** | `VIS_ID_X4` | 对 `cluster_id = v >> 12` 做 Knuth 整数黄金角哈希查 256 色表，统计 `visible_clusters` 与 `avg_px_per_cluster` | 高区分度哈希色（越碎颜色越密） | 检查资产切分与 GPU Culling 合批是否过碎 | `Primitive ID / Draw Calls` |
| **T4 RT 显存与分辨率账本** | `perf.json` 全量 Default Heap 非 BC 盘点 | 汇总内部分辨率缩放比、帧耗时、分阶段 Draw/Dispatch、2D RT 与 3D Volume 显存 Top 12 | 橙=MSAA / 蓝=Depth / 绿=Color 条形账本 | 看清商业大作把多少 MB 显存花在 MSAA RT、阴影图集与 3D Probe 体积 | `RenderResourceViewer` |

> **参考视图（`17 / 06B`）**：`cs_gtao` 高 16 位八面体 Bent Normal 同步解码并内嵌到 HTML 报告末尾，便于核对几何法线与环境遮蔽方向。

---

## 3A. 底层物理源 Buffer 位级解剖（硬件资源全解）

本节按 **IW 9.0 实际 D3D12 资源** 逐一拆解位布局、数值变换、瞬态生命周期与 Addon v3.3 采样压缩策略。全部证据锚定 `COD_RDC_cod_frame5081.rdc`（输出 `3440×1440`，内部 DLSS Quality `2288×960`，半分辨率 `1144×480`，1/4 分辨率 `572×240`）。

| # | 角色名 | DXGI 格式 | 相对分辨率 / 维度 | `frame5081` 实证 (`EID` / `Res`) | 生命周期与拦截点 | 活体压缩策略 (v3.3) | 驱动视图 |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `VIS_ID_X4` | `R32_UINT` | `1/2 res`, `4x MSAA` | `EID 11065` / `Res 169573` | 瞬态 heap，`on_barrier` | CS `g_csVis` 解包 sample 0 + MSAA 边缘位打包（1 张图喂 5 个视图） | `G1/G2/G3/B3/T3` |
| 2 | `FLOATZ_1920` | `R16_FLOAT` | `full-res`, `1x`, `mip>=10` | `Res 169514` (`mip=12`) | 帧尾持久，`on_render_technique` | 宽度 ≥1600 时 2× 步进降采样 + 剥离 pitch | `G4` + `G1/G2` 深度锚点 |
| 3 | `VRS_RATE` | `R8_UINT` | `1/2 res`, `1x`, `arr=1` | `EID 13930` / `Res 169692` | 瞬态 heap，`on_barrier` | 剥离 pitch 原样导出（1 byte/px） | `B2` |
| 4 | `VBR_QUEUE_ARR3` | `R8_UINT` | `1/2 res`, `1x`, `arr=3` | `EID 13930` / `Res 169696` | 瞬态 heap，`on_barrier` | 拷贝全部 3 层剥离 pitch | `B1` |
| 5 | `GTAO_BENT_ARR4` | `R32_UINT` | `1/2 res`, `1x`, `arr=4` | `Res 169753` | 瞬态 heap，`on_barrier` | `w>=800` 仅导出 slice 0（**4× 压缩**） | `L4` / 参考 `06B` |
| 6 | `SUNVIS_ARR4` | `R11G11B10_FLOAT` | `1/2 res`, `1x`, `arr=4` | `Res 169779` | 瞬态 heap，`on_barrier` | 最早 `barrier_order` 锁定 + `w>=800` 仅 slice 0 | `L3` / `L2` 背景 |
| 7 | `MAT_RT0` | `R11G11B10_FLOAT` | `1/2 res`, `4x MSAA` | `Res 169802` | 双 MRT 主不透明 RT0 | v3.3 仅记句柄用于判别 `FORWARD_X4`，**不回读** | 阶段标签锚点 |
| 8 | `MAT_RT1` | `R11G11B10_FLOAT` | `1/2 res`, `4x MSAA` | `Res 169804` | 瞬态 heap，`on_barrier` + Resolve | Resolve 1x 后回读 | `L1` |
| 9 | `FORWARD_X4` | `R11G11B10_FLOAT` | `1/2 res`, `4x MSAA` | `EID 24049..27792` / `Res 169943` | 瞬态 heap，`on_barrier` + Resolve | 第二组 MRT 晋升后 Resolve 1x 回读 | `B4` |
| 10 | `FOG_QUARTER` | `R11G11B10_FLOAT` | `1/4 res`, `1x`, `arr=1` | `EID 20711` / `Res 169834` | 瞬态 heap，`on_barrier` | 原生 `6.25%` 像素量直出 | `T2` |
| 11 | `VELOCITY_1920` | `R16G16_FLOAT` | `full-res`, `1x`, `arr=1` | `EID 13286` / `Res 169629` | 优先 `on_barrier`（0 命中回退帧尾） | 宽度 ≥1600 时 2× 步进降采样 + 剥离 pitch | `T1` |
| 12 | `SHADOW_CSM` | `D16_UNORM` | `2048×2048`, `arr>=3` | `EID 7875..` / `Res 169356` | **实机严禁直拷 D16** | 仅 `perf.json` 记录规格与 `shadow_draws` | `L2`（离线 GT） |
| 13 | `GEOM_NORMAL_X4` | `R16_UINT` | `1/2 res`, `4x MSAA` | `EID 11065` / `Res 169574` | 离线 `.rdc` 校验保留 | v3.3 实机跳过以节省回读带宽 | 离线基准校验 |

> **关键发现（Transient Heap Aliasing）**：`frame5081` 在帧尾 `Present`（`EID 29491`）直接 `save_texture` 时，`169573`（`VIS_ID_X4`）和 `169753`（`GTAO_BENT_ARR4`）的物理显存已被后处理 Pass 覆盖为清屏标记值 `0xc2709c24`。这从根本上决定了瞬态缓冲**必须在 `on_barrier` 的 `RT/UAV → SRV` 转换瞬间拦截**。

### 3A.1 `VIS_ID_X4`（Visibility PrePass RT0 · 32-bit 位级布局）

`EID 11065`（VS `18390` + PS `18392`）写入的 `1/2 res R32_UINT x4` 缓冲是整套诊断的“几何枢纽”。单次回读（`1144×480×4 ≈ 2.1 MB`；`1720×720×4 ≈ 4.95 MB`）同时喂给 `G1 / G2 / G3 / B3 / T3` 五个视图：

```text
31                        12 11         6   5   4   3     1   0
┌───────────────────────────┬────────────┬───┬───┬─────────┬───┐
│        cluster_id         │  prim_id   │ R │ P │ msaa_e  │ V │
│         (20 bits)         │  (6 bits)  │ 1 │ 1 │ (3 bits)│ 1 │
└───────────────────────────┴────────────┴───┴───┴─────────┴───┘
 └──────────── tri_uid = v >> 6 (26 bits) ────┘
```

- **`bit [0]`（`V` / valid）**：`1` 表示命中有效几何；清屏或被瞬态复写的值（如 `0xc2709c24`）最低位为 `0`。
- **`bits [3:1]`（`msaa_e` / 无损 MSAA 边缘槽）**：引擎原生 DXIL 恒写入 `000`。Addon v3.3 在独立 Compute Shader `g_csVis` 中加载全部 4 个 MSAA 子样本 `(v0, v1, v2, v3)`，计算去重数量 `uniq ∈ [1, 4]`，无损打包写入 `((min(uniq, 4) - 1) << 1)`（即 `0→1`, `1→2`, `2→3`, `3→4` 个唯一三角形样本），**不丢失任何原始位且零额外带宽**。
- **`bit [4]`（`P` / `pool_flag`）**：`0` = 主/动态管线池，`1` = 备选/静态代理管线池。
- **`bit [5]`（`R` / reserved）**：保留位（`0`）。
- **`bits [11:6]`（`prim_id`）**：Cluster 内部三角形索引（`0..63`）。
- **`bits [31:12]`（`cluster_id`）**：20-bit `GPCulledSubMesh` / Meshlet 实例索引（单帧最多表达 1,048,576 个可见 Cluster）。
- **`tri_uid = v >> 6`**：拼接 `cluster_id` + `prim_id` 得到屏幕级 26-bit 全局唯一三角形 ID（在 8×8 tile 内部精确统计唯一可见三角形数）。

### 3A.2 `FLOATZ_1920`（原生米制线性深度金字塔锚点）

- 格式为 `full-res R16_FLOAT mip>=10`（如 `2288×960 mip=12` 或 `3440×1440 mip=12`）。Addon 以它作为**全局分辨率动态锚点**：一旦发现符合条件的 FloatZ 资源，即刷新 `g_fullW / g_fullH` 并动态推导 `half = full/2`、`quarter = full/4`。
- **分段逆解公式**（单位：英寸 → 米）：
  ```text
  valid = isfinite(F) && (-65000.0 < F < 60000.0)
  z_in  = (F < -1.0) ? 66193.5 / max(681.333 - F, 1e-3)
                     : max((F + 1.0) / 0.0138, 1e-3)
  z_m   = z_in * 0.0254
  ```
- **固定物理对数显示曲线**（消除转视角自动曝光闪烁）：
  ```text
  z_near = 0.15m, z_far = 200.0m, mid_scale = 0.35
  norm   = log1p(max(z_m - z_near, 0) * mid_scale) / log1p((z_far - z_near) * mid_scale)
  disp   = valid ? (1.0 - clip(norm, 0, 1) * 0.92) : 0.0
  ```

### 3A.3 `VRS_RATE` 与 `VBR_QUEUE_ARR3`（Software VRS + VBR 分箱队列）

`EID 13930`（`cs_vrs_with_vbr_batching`, Shader `23436`）一次生成两张 `1/2 res R8_UINT` 纹理：

1. **`VRS_RATE`（`arr=1`）3-bit 编码真值表**：`code = v & 7`，`mask = (code == 7) ? 0xF : (((code << 1) & 0xE) | 1)`，`samples = popcount(mask)`：

| `code` | `mask`（二进制 4 位） | 着色样本数 (`2×2` quad) | 相对 `1×1` 全率节省 | F8 `B2` 固定色标 |
| :-: | :-: | :-: | :-: | :--- |
| `0` | `0001` | `1`（2×2 粗率） | **-75%** | 蓝 `[59, 130, 246]` |
| `1` | `0011` | `2`（半率） | **-50%** | 绿 `[34, 197, 94]` |
| `2` | `0101` | `2`（半率） | **-50%** | 绿 `[34, 197, 94]` |
| `3` | `0111` | `3`（3/4 率） | **-25%** | 黄 `[234, 179, 8]` |
| `4` | `1001` | `2`（半率） | **-50%** | 绿 `[34, 197, 94]` |
| `5` | `1011` | `3`（3/4 率） | **-25%** | 黄 `[234, 179, 8]` |
| `6` | `1101` | `3`（3/4 率） | **-25%** | 黄 `[234, 179, 8]` |
| `7` | `1111` | `4`（1×1 全率） | `0%`（无降率） | 红 `[239, 68, 68]` |

2. **`VBR_QUEUE_ARR3`（`arr=3`）**：3 个切片存放分箱后的着色工作项队列数据。`frame5081` 实测非零活跃占空比为 **`[99.87%, 99.89%, 99.94%]`**。IW9 正是通过 **VBR 工作队列分箱 + Software VRS** 替代传统基于距离切换 HLSL `Shader LOD`。

### 3A.4 `GTAO_BENT_ARR4` 与 `SUNVIS_ARR4`（4 切片 2×2 棋盘交错数组）

IW9 将许多全分辨率屏幕空间 Pass 拆成 `4` 个半分辨率纹理数组切片，按像素奇偶坐标写入：

```text
slice = (x & 1) | ((y & 1) << 1)

(x=0,y=0) → slice 0    (x=1,y=0) → slice 1
(x=0,y=1) → slice 2    (x=1,y=1) → slice 3
```

由于 `deinterleave_2x2(arr4)[0::2, 0::2]` 在数学上**严格等于 `arr4[0]`**，当半分辨率宽度 `>= 800` 时，Addon v3.3 **只回读 slice 0**，直接将 GPU 回读带宽与 `.bin` 磁盘体积砍掉 **75%（4× 压缩）**；离线 `.rdc` 校验则保持完整 4 切片反交错还原。

- **`GTAO_BENT_ARR4` (`R32_UINT arr=4`)**：
  - `bits [7:0]`：线性 GTAO 可见度（`gtao = (v & 0xFF) / 255.0`，`1.0` = 完全无遮蔽，`0.0` = 全遮蔽）。
  - `bits [15:8]`：保留/辅助打包位。
  - `bits [31:16]`：16-bit 八面体编码 Bent Normal（`u16 = (v >> 16) & 0xFFFF`）：
    ```text
    x = (u16 & 255) / 127.5 - 1.0
    y = ((u16 >> 8) & 255) / 127.5 - 1.0
    z = 1.0 - |x| - |y|
    if (z < 0): nx = x - sign(x)*(-z), ny = y - sign(y)*(-z)
    rgb = normalize(nx, ny, z) * 0.5 + 0.5
    ```
- **`SUNVIS_ARR4` (`R11G11B10_FLOAT arr=4`)**：`R` 通道为屏幕空间太阳阴影可见度 `[0, 1]`。因帧后段存在同规格的体积雾上采样缓冲（如 `Res 169859`），Worker 通过 **最早 `barrier_order` + 粘性锁** 准确锁定 `cs_sunvis`（`Res 169779`）。

### 3A.5 `MAT_RT0`、`MAT_RT1`、`FORWARD_X4`（`R11G11B10_FLOAT` 打包与 MRT 区分）

`R11G11B10_FLOAT` 是 32-bit 无符号高动态 HDR 浮点打包格式（无符号位，每通道 5-bit 指数）：

```text
31         22 21           11 10            0
┌────────────┬───────────────┬───────────────┐
│  B (10 b)  │   G (11 b)    │   R (11 b)    │
│ exp5 man5  │  exp5 man6    │  exp5 man6    │
└────────────┴───────────────┴───────────────┘
R_f16 = ((v        & 0x7FF) << 4)   // 转 IEEE-754 fp16
G_f16 = (((v>>11)  & 0x7FF) << 4)
B_f16 = (((v>>22)  & 0x3FF) << 5)
```

- **`tag_mrt_signature` Pass 区分机制**：
  - 第一组绑定的双 MRT（`1/2 res R11G11B10 x4`）被标记为不透明主材质输出：**`MAT_RT0`**（直接光/高光，v3.3 仅记句柄不回读）与 **`MAT_RT1`**（漫射/SSS 辐照度，回读供 `L1` 提取低通包络）。
  - 后续出现的另一组不同 `RT0` 句柄的多 MRT 绑定（`frame5081 EID 24049..27792`，417 draws）被自动晋升为 **`FORWARD_X4`**（前向/半透明覆盖 Pass）。
- 4x MSAA 的 `R11G11B10_FLOAT` 目标在 `on_barrier` 中 `copy_resource` 到 Addon 私有 MSAA 副本后，于 ReShade 独立命令列表执行硬件 `resolve_texture_region` 再回读。

### 3A.6 `FOG_QUARTER`（1/4 分辨率体积雾）

`EID 20711`（`cs_fog_raymarching`, `Res 169834`），格式 `R11G11B10_FLOAT`，精确 `1/4 × 1/4 = 6.25%` 内部分辨率像素量（如 `572×240` 或 `860×360`），储存体积散射 HDR 辐射度。

### 3A.7 `VELOCITY_1920`（屏幕像素运动矢量）

`EID 13286`（`cs_resolve_floatz_full_velocity`, `Res 169629`），格式 `full-res R16G16_FLOAT`。
- **最关键避坑**：IW9 的运动矢量**单位直接是屏幕像素 `(vx_px, vy_px)`**，而非 UE 常见的 `[-1, 1]` 或 `[0, 1]` NDC/UV。若错误乘以分辨率会被放大 `2288×`。
- `frame5081` 实测 `100%` finite，`p1 = 0.121 px`，`p50 = 0.956 px`，`p99 = 5.219 px`。

### 3A.8 `SHADOW_CSM`、`GEOM_NORMAL_X4` 与 `Texture3D` Lightgrid Probes

- **`SHADOW_CSM`（`D16_UNORM arr>=3`）**：`frame5081` 为 `2048×2048×3`（183 shadow draws）。由于在活跃 D3D12 游戏命令列表里直接拷贝 `D16` 深度平面极易导致驱动重置（`DXGI_ERROR_DEVICE_REMOVED`），**实机绝不拷贝 `D16`**，改为 `on_init_resource` 被动盘点尺寸/级联数写入 `perf.json`；离线 `.rdc` 则直接解码 `csm_d16_r169356.dds`。
- **`GEOM_NORMAL_X4`（`1/2 res R16_UINT x4`）**：Visibility PrePass RT1（16-bit 八面体几何法线），离线校验保留，v3.3 实机默认跳过以节省 MSAA CS 回读预算。
- **`Texture3D` Lightgrid Probes**：`EID 16450` PS `33382` 反汇编证实引擎内联读取 `StructuredBuffer<GfxReflectionProbeInstanceDescriptor>`（6-lobe SG）和 `Texture3D<float4>` Lightgrid，无独立屏幕 Probe ID RT。Addon 通过 `record_rt_inventory_locked` 统计所有 Default Heap 非 BC 压缩 `Texture3D` 规格与 MB 汇总到 `perf.json` 的 `vol_3d_top`。

### 3A.9 硬件 Buffer 内部子通道（RGBA / 位段 / 切片 / Mip）语义与管线作用总表

| 物理 Buffer | 子通道 / 位段 / 切片 / Mip | 存储内容（物理含义） | 下游消费者与管线作用 |
| :--- | :--- | :--- | :--- |
| **`VIS_ID_X4`** (`R32_UINT`, `4x MSAA`) | `bit [0]` (`valid`) | 像素是否命中有效不透明几何（`1`=有效，`0`=天空/清屏/复写） | 所有后续 VBR 材质着色与筛选 Pass 用来跳过空像素 |
| | `bits [3:1]` (`msaa_e`) | 引擎原生恒 `000`；**Addon `g_csVis` 写入 `(unique_msaa_samples - 1)`** | 零额外回读带宽暴露 4x MSAA 子样本分裂（供 `B3` 统计植被/边缘开销） |
| | `bit [4]` (`pool_flag`) | 管线池归属（`0`=主/动态池，`1`=备选/静态代理池） | 引擎区分材质/几何池调度（供 `G2` 评估代理管线接管比例） |
| | `bits [11:6]` (`prim_id`) | Cluster 内部三角形局部索引 `0..63` | 材质求值阶段按顶点索引读取三角形三顶点并插值 UV/法线 |
| | `bits [31:12]` (`cluster_id`) | 20-bit `GPCulledSubMesh` / Meshlet 全局实例索引 | GPU Culling 与材质求值定位实例变换、材质 ID、顶点缓冲（供 `G1/G3/T3`） |
| | `MSAA Sample 0..3` | 每个半分辨率像素对应的 4 个独立子样本 Visibility ID | 替代全分辨率几何轮廓抗锯齿；平坦内部 4 样本相同只着色 1 次，边缘则分裂至最多 4 次 |
| **`GEOM_NORMAL_X4`** (`R16_UINT`, `4x MSAA`) | `bits [7:0]` / `bits [15:8]` | 16-bit 八面体压缩几何法线 `(OctX, OctY)`（每分量 8-bit 映射 `[-1, 1]`） | Visibility PrePass 副输出，供法线无关的屏幕空间滤波/AO/去噪快速获取几何朝向 |
| **`FLOATZ_1920`** (`R16_FLOAT`, `mip>=10`) | `R` 通道 `Mip 0` | 全分辨率原生非线性打包深度（分段公式还原米制 `z_m`） | 深度测试、屏幕空间 AO/阴影/雾重建世界坐标、DLSS/TAA 深度校验（供 `G4/G1/G2`） |
| | `R` 通道 `Mip 1..11` | Hi-Z（Hierarchical-Z）分层深度金字塔 | GPU 遮挡剔除（Occlusion Culling）、SSR 光线步进加速 |
| **`VRS_RATE`** (`R8_UINT`, `arr=1`) | `bits [2:0]` (`code 0..7`) | 每个 `2×2` quad 的 3-bit 软件 VRS 掩码编码（`popcount ∈ {1,2,3,4}`） | 驱动后续 VBR 着色合并执行粗粒度着色，降低暗部/低频/高速区像素算力（供 `B2`） |
| **`VBR_QUEUE_ARR3`** (`R8_UINT`, `arr=3`) | `Slice 0 / 1 / 2` | `cs_vrs_with_vbr_batching` 输出的三层着色工作队列/分箱索引与密度数据 | 将不同材质、不同 MSAA/VRS 复杂度的像素分组批处理，减少 Wave 分化（供 `B1`） |
| **`GTAO_BENT_ARR4`** (`R32_UINT`, `arr=4`) | `bits [7:0]` (`AO`) | 线性 GTAO 环境光可见度 `0..255`（`0`=全遮蔽，`255`=完全开阔） | 延迟/前向环境光与间接漫反射压暗，提供接触暗角（供 `L4`） |
| | `bits [15:8]` | 辅助/保留打包位（时间滤波或内部标志） | 供引擎自身 `cs_gtao` 时序稳定与滤波内部消费 |
| | `bits [31:16]` (`Bent Normal`) | 16-bit 八面体编码弯曲法线（指向最开阔未遮蔽方向） | 引导 IBL/SkyLight/Probe 采样避开被墙壁/地面挡住的方向，减少漏光（供参考 `06B`） |
| | `Slice 0..3` | `2×2` 棋盘交错 4 个半分辨率子切片 `(x&1)\|((y&1)<<1)` | 降低单次计算分辨率并配合重建/去噪还原全分辨率；`slice 0` 等价 `[0::2,0::2]` |
| **`SUNVIS_ARR4`** (`R11G11B10F`, `arr=4`) | `R` 通道 | 屏幕空间太阳直射可见度 `[0, 1]`（融合 CSM 与接触阴影） | 太阳主方向光着色掩码，决定像素是受直射光还是处于阴影/半影（供 `L3/L2`） |
| | `G / B` 通道 | 辅助半影/散射/透射相关通道 | 供后续光照合成与半影软化消费 |
| | `Slice 0..3` | `2×2` 棋盘交错 4 个半分辨率子切片 | 与 GTAO 同构，均衡阴影射线追踪开销与空间覆盖 |
| **`MAT_RT0`** (`R11G11B10F`, `4x MSAA`) | `R / G / B`（11/11/10-bit 浮点） | 不透明主材质 Pass 的直接光照与高光镜面辐射度（HDR 线性） | 最终 Resolve 合成与后处理 Bloom/Tonemap 的直接/高光主支路（v3.3 仅作 MRT 标签锚点不回读） |
| **`MAT_RT1`** (`R11G11B10F`, `4x MSAA`) | `R / G / B`（11/11/10-bit 浮点） | 不透明主材质 Pass 的漫射光照与次表面（SSS）辐照度（HDR 线性） | 供后续屏幕空间 SSS 模糊与间接光照合成使用（供 `L1` 提取低通包络与等照度带） |
| **`FORWARD_X4`** (`R11G11B10F`, `4x MSAA`) | `R / G / B`（11/11/10-bit 浮点） | 第二组 MRT 前向/半透明物体（烟雾、玻璃、粒子、特效）叠加辐射度 | 在不透明照明完成后叠加上层透明与特效（供 `B4` 统计覆盖率与 Overdraw） |
| **`FOG_QUARTER`** (`R11G11B10F`, `1/4 res`) | `R / G / B`（11/11/10-bit 浮点） | `1/4` 分辨率体积雾 Raymarching 内散射 HDR 颜色 | 仅用 `6.25%` 像素量计算大气雾散射，再经双边上采样叠加回主场景（供 `T2`） |
| **`VELOCITY_1920`** (`R16G16F`, `full-res`) | `R` 通道 (`vx_px`) | 当前像素相对上一帧在 **X 方向移动的屏幕像素数** | DLSS / FSR / TAA 重投影采样历史帧、动态模糊方向（供 `T1`） |
| | `G` 通道 (`vy_px`) | 当前像素相对上一帧在 **Y 方向移动的屏幕像素数** | 同上（注意单位直接是 `px`，**不是**归一化 UV/NDC） |
| **`SHADOW_CSM`** (`D16_UNORM`, `arr>=3`) | `Slice 0 / 1 / 2`（及局部图集池） | 太阳主光近/中/远级联阴影深度图（16-bit 无符号归一化深度） | 供 `cs_sunvis` 与光照着色器做 PCF/PCSS 阴影比较（实机禁直拷，仅盘点规格至 `L2`） |
| **`Texture3D` Lightgrid** (`RGBA*`, 3D) | `R / G / B / A`（3D 体素网格） | 按世界/视锥体素分布的局部光探针球谐/辐照度与雾散射密度 | 光照着色器内联采样提供动态物体与环境间接光/局部体积雾（规格汇总至 `L1` 与 `T4`） |

---

## 3B. 16+1 诊断视图逐项全解与实战判读手册

### 3B.1 `G1` Mesh Cluster LOD（网格簇层级与距离带）
- **这个通道是什么**：把屏幕上的可见几何体按 **米制深度距离带（5 档颜色）** 着色，同时把每个 `Meshlet / Cluster` 实例的轮廓线描黑，并在画面准星处读出精确深度、Cluster ID 与每三角形像素数。
- **核心作用**：由于 IW9 采用 GPU Culled Meshlet 而不是传统的“模型 LOD0/1/2/3”，这个通道的作用是**替代传统 `LOD Coloration` 视图**——让你一边跑图一边直观判断不同距离的物体到底被切成了多少个网格簇、远景减面节奏合不合理、有没有近处过碎或远处不降级的问题。
- **数据源与公式**：`VIS_ID_X4` (`valid = v&1`, `cluster_id = v>>12`) + `FLOATZ_1920` (`z_m`)；相邻像素 `cluster_id` 不同处亮度 × `0.45` 描黑轮廓。当无 FloatZ 时回退按 Cluster 屏幕像素覆盖面积分档（`>=4000 / >=1000 / >=250 / >=64 / <64 px`）。
- **固定色标**：`LOD0 <8m` 蓝 / `LOD1 8–20m` 绿 / `LOD2 20–45m` 黄 / `LOD3 45–90m` 橙 / `LOD4 >90m` 红；黑底=天空或无效。
- **健康 vs 病灶**：健康场景呈自然由蓝→绿→黄→橙→红的纵深过渡，且远处单个物体轮廓粗大（合理减面）。若远景橙/红区里轮廓密密麻麻发黑，说明 Meshlet / LOD 未有效简化。准星读数实时给出 `center_z_m`、`center_cluster_id`、`center_px_per_tri`。
- **UE5 对标**：`viewmode lodcoloration` / `Nanite Overview (Clusters)`。

### 3B.2 `G2` 远景代理 / 管线池（Far Proxy & Pipeline Pool）
- **这个通道是什么**：区分像素属于主/动态几何池还是备选/静态代理池（读取 `VIS_ID_X4` 的 `pool_flag` 位），并在 `35m` 以上叠标远景代理接管区。
- **核心作用**：**检查 HLOD / 远景静态代理何时接管渲染**——验证远山、远建筑是否成功切入低开销代理管线（避免继续跑高成本动态蒙皮/近景材质管线），同时防止切换距离太近导致玩家肉眼看出“突然变糊跳模”。
- **数据源与公式**：`VIS_ID_X4` `pool_flag = (v >> 4) & 1` 叠加 `z_m >= 35.0m` 远景带；统计 `proxy_pct`（池 1 或远景占比）与 `proxy_takeover_p10_m`（接管距离 10 分位）。
- **固定色标**：蓝=池 0（近景/默认/动态）/ 青=池 1（静态/备池）/ 金=远景 `>=35m`。
- **健康 vs 病灶**：远景建筑/地形应稳定过渡为青色或金色；若中远景大片仍滞留近景池，存在管线开销浪费；若近景（`<15m`）频繁出现金色/代理突跳，则是 HLOD 切换过激。
- **UE5 对标**：`viewmode hlodcoloration` / `r.HLOD.ForceDisableCastDynamicShadow`。

### 3B.3 `G3` 三角形密度（8×8 Tile Triangle Density）
- **这个通道是什么**：按 `8×8` 像素块统计屏幕里有多少个互不相同的可见三角形，并换算出“平均每个三角形占多少个全分辨率像素（`px/tri`）”的热力分级图。
- **核心作用**：**客观判定 LOD 距离与模型面数是否浪费 GPU**。现代 GPU 以 `2×2` quad 为最小着色单元，一旦三角形小于 `1~4 px`，大量相邻 helper lane 会空跑但照样算像素着色；该通道能直接揪出“把高模塞太远”或“微三角扎堆”的罪魁资产。
- **数据源与公式**：`VIS_ID_X4` `tri_uid = v >> 6`，在 8×8 tile 内向量化排序计数唯一三角形 `utris`，换算全分辨率等效 `px/tri = (vcount * 4.0) / max(utris, 1)`。
- **固定色标**：红 `<1 px/tri`（严重亚像素微三角）/ 橙 `1–4 px/tri` / 黄 `4–16 px/tri` / 绿 `16–64 px/tri` / 蓝 `>64 px/tri`（高效粗三角）。
- **健康 vs 病灶**：`frame5081` 离线混合测试基线为 `micro_tri_pct` 显式区分左粗右细；实机健康街道应以绿/黄为主，红橙微三角占比建议控制在 **`<10~15%`**。若某把枪械/远树/雕像整块发红橙，说明 LOD 减面不足或存在过度细分（Tessellation / 高模直塞）。
- **UE5 对标**：`viewmode quadoverdraw` / `Nanite Triangle Density`。

### 3B.4 `G4` 线性深度（Metric Linear Depth FloatZ）
- **这个通道是什么**：引擎原生的全分辨率线性深度图，经逆解转换成真实的**米制距离（m）**，再按固定对数曲线（`0.15m..200m`）映射为近亮远暗的灰度图。
- **核心作用**：一方面**检查近远裁剪面与深度精度分布是否合理**（武器近处有没有浪费太多 bit、远处有没有 Z-Fighting 风险）；另一方面作为**整套工具的几何锚点**（实时推导当前内部分辨率，并给 `G1/G2` 提供准确米制深度）。
- **数据源与公式**：`FLOATZ_1920`（`R16_FLOAT`）按分段公式转米制，使用固定物理对数曲线 `0.15m..200m` 映射灰度，同步统计 `z_p1_m / z_p50_m / z_p99_m`。
- **固定色标**：纯白≈`0.15m`（近平面/第一人称武器），逐级过渡到深灰/近黑≈`200m`；纯黑=无效/无穷远。
- **健康 vs 病灶**：`frame5081` 实测 `z_p1_m ≈ 0.125m`、`z_p99_m ≈ 33.102m`（室内/街巷）；实机转视角时画面亮度必须保持恒定不抽动。若近处大面积过曝纯白或中景断层阶梯明显，说明近远平面精度分配不当。
- **UE5 对标**：`SceneDepth`（`Material` / `Buffer Visualization -> Scene Depth`）。

### 3B.5 `B1` VBR 着色队列（Visibility Buffer Shading Work Queue）
- **这个通道是什么**：IW9 计算着色器 `cs_vrs_with_vbr_batching` 生成的 **3 层着色分箱工作队列密度热力图**（把“哪些像素属于哪类着色任务”打包成队列切片）。
- **核心作用**：**揭示 IW9 替代传统距离 `Shader LOD` 的核心机制**——它不是按距离换简化 HLSL，而是按像素实际需要的材质和复杂度分箱批处理（VBR）来提高 GPU Wave 利用率；此通道用于确认屏幕是否正常进入 VBR 队列、以及哪里出现了高密度着色堆积。
- **数据源与公式**：`VBR_QUEUE_ARR3` 全部 3 个 `R8_UINT` 切片；`active = (arr3 > 0).mean(axis=0)`，`inten = arr3.mean(axis=0) / 255`，`heat = clip(0.55*active + 0.45*inten, 0, 1)` 映射蓝→青→绿→黄→红热力。
- **固定色标**：深蓝=空队列/低密；绿/黄=正常分箱；红=极高队列活跃/密度。
- **健康 vs 病灶**：`frame5081` 实测 3 切片均达 `99.8%+` 活跃（全屏进入 VBR 分箱）。若局部呈现异常暗洞或空切片，需检查该材质是否退化回传统前向路径。
- **UE5 对标**：`Shading Binning` / `viewmode shadercomplexity`（概念上 IW9 以 VBR+VRS 替代距离 Shader LOD）。

### 3B.6 `B2` Software VRS 着色率
- **这个通道是什么**：软件可变速率着色（Software VRS）的**实际着色样本数分布图**，每个 `2×2` 像素块会被标明真正运行了几次像素着色（`1x / 2x / 3x / 4x`）。
- **核心作用**：**直接衡量“画质无损省算力”到底省了多少**——对比自己游戏的 VRS 策略，检查暗部、天空、运动模糊区等低频区域有没有正确降到 `1x/2x`（省 50%~75% 着色开销），同时防止前景准星锐利区被误降率变糊。
- **数据源与公式**：`VRS_RATE` 按 `EID 13930` 位掩码逆解 `samples ∈ {1,2,3,4}`，统计 `vrs_coarse_pct`（`<4x` 占比）及 `1x/2x/3x/4x` 分布。
- **固定色标**：蓝=`1x`（省 75%）/ 绿=`2x`（省 50%）/ 黄=`3x`（省 25%）/ 红=`4x`（全率）。
- **健康 vs 病灶**：`frame5081` 静止/质量档实测 **`100% 4x 全率`**；动态高速旋转或性能档下，天空、暗角、高速模糊边缘应成片出现绿/蓝降率区。若性能档全屏死红且帧率紧张，说明 VRS 启发式阈值过保守。
- **UE5 对标**：`r.VRS.Visualize 1` / `r.VRS.Enable 1`。

### 3B.7 `B3` 4x MSAA 边缘复杂度
- **这个通道是什么**：由 Addon 内嵌 Compute Shader 无损解包出来的**每个像素 4 个 MSAA 子样本中“互不相同的三角形样本数量（1~4）”热力图**。
- **核心作用**：**专门抓半分辨率 4x MSAA 下的“隐形帧率杀手”**。正常物体内部 4 样本相同只算 1 次着色，但树叶、草地、铁丝网等 Alpha Test 镂空边缘会让大量像素退化成 3~4 次逐样本着色（开销直接翻 3~4 倍）；该通道一眼定位这类高代价边缘。
- **数据源与公式**：`VIS_ID_X4` 中由 `g_csVis` 写入 `bits [3:1]` 的真实去重子样本数 `1..4`（离线 raw DDS 回退为 4 邻域差分近似），统计 `msaa_edge_pct`（`>1` 样本像素占比）。
- **固定色标**：深灰蓝=`1`（平坦内部）/ 青=`2`（普通几何边）/ 琥珀=`3`（角点/细枝）/ 紫红=`4`（最差情况逐样本着色）。
- **健康 vs 病灶**：实机健康硬表面场景应大面积深灰蓝，仅物体轮廓带青线；若树冠、草丛、铁丝网附近出现大片紫红块，说明镂空 Alpha Test 正在把半分辨率 4x MSAA 的着色量拉满 `4×`。
- **UE5 对标**：`MSAA Sample Frequency` / 自定义 `SV_Coverage` 调试视图。

### 3B.8 `B4` 前向 / 半透明覆盖
- **这个通道是什么**：在不透明材质 Pass 之后运行的**前向与半透明 Pass（粒子、烟雾、玻璃、水花、特效）的屏幕覆盖面积与亮度热力图**，附带该阶段 Draw 次数 `trans_draws`。
- **核心作用**：**量化半透明 Overdraw 与特效带宽成本**。烟雾爆炸近距离贴脸时极易盖满全屏造成 GPU 瞬时掉帧；通过同时看覆盖百分比和 Draw 数，就能快速判断是否需要缩小粒子面积或限制层数。
- **数据源与公式**：`FORWARD_X4`（第二组半分辨率多 MRT `R11G11B10 x4`），`cov_mask = max(R,G,B) > 1e-5`；亮度 `clip(log1p(lum*3)/2.2, 0.15, 1)` 映射热力，结合 `perf.json` 的 `trans_draws`。
- **固定色标**：深海军蓝=无覆盖；蓝→绿→黄→红=前向/半透明亮度递增。
- **健康 vs 病灶**：`frame5081` 实测非零覆盖率高达 **`79.48%~84.11%`**（`417` draws）。如果低视角战斗时烟雾/爆炸叠加导致全屏发红且 `trans_draws > 500`，应重点排查粒子 Overdraw 与全屏后处理雾片。
- **UE5 对标**：`viewmode shadercomplexity`（半透明叠加视图）。

### 3B.9 `L1` Probe 与漫射辐照度
- **这个通道是什么**：基于 `MAT_RT1`（漫射/SSS 辐照度缓冲）提取的低频光照包络 + **青绿色等照度带（等高线）**，并叠合引擎显存中全部 `Texture3D` Lightgrid / 体积探针的张数与 MB 规格。
- **核心作用**：IW9 没有独立的“屏幕空间 Probe ID 缓冲”，而是直接在着色器内联采样 `Texture3D` Lightgrid 和 6-lobe SG 反射探针。该通道用于**检查室内外间接光过渡是否平滑、是否存在漏光/断层，同时给出 3D 光照探针网格的真实显存预算**。
- **数据源与公式**：`MAT_RT1` 经 HDR 色调映射后在 1/4 分辨率高斯模糊提取低通漫射照度包络，再叠加青绿等照度带（`abs(lum*8 - round(lum*8)) < 0.07`）；同时展示 `perf.json` 盘点到的全部 `Texture3D` 张数与 MB。
- **固定色标**：柔和模糊色调=漫射照度；青绿等高线=照度等值梯度带。
- **健康 vs 病灶**：等照度带应在墙面、走廊平滑弯曲过渡；若在房间门口或物件接缝处出现明显突变折断或色块跳变，说明 Lightgrid / Irradiance Probe 分辨率不足或漏光（Leak）。
- **UE5 对标**：`r.VolumetricLightmap` / `ShowFlag.VolumetricLightmap`。

### 3B.10 `L2` CSM 阴影预算与接触半影
- **这个通道是什么**：主方向光（太阳）级联阴影图集（CSM）的**分辨率 / 级联层数 / 显存估算 / Shadow Pass Draw 次数规格卡**（实机背景叠加 `SunVis` 半影边缘导数，离线 `.rdc` 则直接并排显示 3 级 `D16` 阴影深度图）。
- **核心作用**：**在不直拷 `D16`（避免 D3D12 驱动崩溃）的前提下监控阴影系统的带宽与 Draw 预算**——核查游戏用了多大阴影图集、多少层级联、每帧为阴影多画了多少次 Draw Call，以及接触阴影边缘是否锐利稳定。
- **数据源与公式**：离线模式解码 `SHADOW_CSM`（`D16 arr=3`）三张 `320×320` 并排图与非空占比；实机模式严禁直拷 `D16`，改为渲染 `SUNVIS_ARR4` 接触半影梯度边缘导数（`abs(dx) + abs(dy)`）叠加 `csm_w×csm_h×cascades` 显存估算与 `shadow_draws` 规格卡。
- **固定色标**：离线=深度灰度；实机=金黄色半影锐利轮廓 + 顶栏 `D16 MB` 规格。
- **健康 vs 病灶**：`frame5081` 离线实测 `2048×2048×3 D16 = 24 MB`、`183` shadow draws；实机 `3440×1440` `perf.json` 实测还存在 `1536×1536×40` 局部阴影图集池（`180 MB`）。若 `shadow_draws` 过高或图集池爆炸，优先收紧远级联投射列表与静态缓存策略。
- **UE5 对标**：`r.Shadow.CSM.VisualizeCascades` / `VSM Overview`。

### 3B.11 `L3` 太阳阴影可见度（`cs_sunvis`）
- **这个通道是什么**：合成了级联阴影（CSM）与屏幕空间接触阴影之后的**最终太阳直射光可见度灰度图**（纯白=阳光直晒，纯黑=完全在阴影里，灰=半影）。
- **核心作用**：**单独把“太阳阴影到底画得干不干净”剥离出来**，排除材质反照率和间接光干扰，快速排查阴影漏光（Peter-Panning）、接触阴影缺失、远处阴影条纹或 2×2 交错重建伪影。
- **数据源与公式**：`SUNVIS_ARR4` 的 `R` 通道（`[0, 1]`），支持 4 层 `2×2` 反交错还原；统计 `mean_vis`。
- **固定色标**：纯白=`1.0`（阳光直射）/ 灰=半影 / 纯黑=`0.0`（阴影遮蔽）。
- **健康 vs 病灶**：角色脚下、墙根、武器边缘应有清晰稳定的接触阴影且无条纹棋盘格残留；若室内出现大面积异常漏白，排查 `bias` 与 `SUNVIS` / `FOG` 槽位是否误选。
- **UE5 对标**：`Buffer Visualization -> WorldNormal/ShadowMask` / `r.ContactShadows`。

### 3B.12 `L4` GTAO 环境光遮蔽
- **这个通道是什么**：半分辨率 `2×2` 棋盘交错计算的 **GTAO（Ground-Truth Ambient Occlusion）环境光遮蔽灰度图**，取自 `GTAO_BENT_ARR4` 的低 8 位。
- **核心作用**：**评估环境光接触暗角的强度、半径与降采样稳定性**——检查墙根、家具底、武器折痕是否有扎实的立体感，以及交错滤波后有没有出现黑边过重（光晕 Halos）或棋盘格噪点。
- **数据源与公式**：`GTAO_BENT_ARR4` 低 8 位 `(v & 0xFF) / 255.0`，统计 `gtao_mean`。
- **固定色标**：纯白=`1.0`（无遮蔽）/ 纯黑=`0.0`（强角落遮蔽）。
- **健康 vs 病灶**：墙角、桌底、武器折痕应有自然柔和暗角，开阔天空/亮面接近纯白（实机 `slot 86` `gtao_mean ≈ 0.97`）。若整幅图偏死黑或出现明显 2×2 闪烁条纹，说明交错滤波或深度阈值失配。
- **UE5 对标**：`Buffer Visualization -> Ambient Occlusion`（`r.GTAO`）。

### 3B.13 `T1` 运动矢量（像素单位）
- **这个通道是什么**：全分辨率**每像素帧间屏幕运动矢量图（单位直接是屏幕像素 `px`）**，用颜色色相表示运动方向、亮度表示速度大小、暗蓝色标记几乎静止的像素。
- **核心作用**：**定位 DLSS / FSR / TAA 鬼影与拖影的头号排障工具**。只要动态角色、车轮、摆动草木或粒子漏写了 Motion Vector，它们移动时在这个通道里就会呈现静止暗蓝色，从而导致时序重投影拉出残影。
- **数据源与公式**：`VELOCITY_1920`（`R16G16_FLOAT`，单位直接为 `px`），`mag = hypot(vx, vy)`、`angle = atan2(vy, vx)/(2π) + 0.5`、`val = clip(mag / 8.0, 0, 1)`；`mag < 0.05px` 涂暗蓝 `[0.06, 0.09, 0.16]`；统计 `zero_mv_pct`、`vel_p50_px`、`vel_p99_px`。
- **固定色标**：色相=屏幕运动方向；亮度=速度大小（`>=8px` 饱和）；暗蓝=静止区（`<0.05px`）。
- **健康 vs 病灶**：`frame5081` 实测 **`p50 = 0.956 px`，`p99 = 5.219 px`**。当角色/车辆/摆动草木移动时，**若某个动态物体仍呈暗蓝色，即抓到漏写 Motion Vector（DLSS/TAA 鬼影与拖影的头号元凶）**。
- **UE5 对标**：`viewmode visualizevelocity` / `r.BasePassOutputsVelocity`。

### 3B.14 `T2` 体积雾 1/4 分辨率
- **这个通道是什么**：引擎仅用 **`1/4 × 1/4 = 6.25%` 像素量** 做 Raymarching 算出来的体积雾内散射缓冲，并**故意用 `NEAREST` 最近邻放大**以保留原始 `4×4` 块状像素。
- **核心作用**：**直观对标“体积雾到底能降分辨率省到什么程度”**——看清商业大作采用的网格粒度，以及在人物/建筑硬边缘附近有没有因为低分辨率产生光晕渗漏或锯齿。
- **数据源与公式**：`FOG_QUARTER`（`1/4 res R11G11B10`）HDR 色调映射后，**故意使用 `Image.Resampling.NEAREST` 放大**。
- **固定色标**：HDR 体积散射颜色（强行暴露 `4×4` 块状像素）。
- **健康 vs 病灶**：对比 `1/4` 像素网格尺寸（仅 `6.25%` 像素量）与前景硬边缘遮挡；若雾边缘光晕渗漏严重，应提高双边上采样深度权重或适当加密 raymarch 切片。
- **UE5 对标**：`r.VolumetricFog.GridPixelSize` / `r.VolumetricFog.GridSizeZ`。

### 3B.15 `T3` Cluster 合批粒度
- **这个通道是什么**：把每个 `cluster_id`（Meshlet 实例索引）通过整数黄金角哈希映射成相邻高区分度伪彩块，同时统计全屏唯一 Cluster 总数和平均覆盖像素数。
- **核心作用**：**检查资产切分粒度与 GPU Culling 合批效率**——如果大墙面均匀一整块说明合批健康；如果远处小物件内部碎成大片彩色雪花点，说明网格切分过碎，会抬高剔除队列、PrePass 与顶点调度带宽。
- **数据源与公式**：`VIS_ID_X4` `cluster_id = v >> 12`，经 Knuth 乘法哈希 `((id * 2654435761) >> 24) & 0xFF` 查 256 色 `_CLUSTER_LUT`；统计 `visible_clusters` 与 `avg_px_per_cluster = (valid_px * 4) / n_clusters`。
- **固定色标**：相邻 Cluster 高区分度伪彩，深灰=`invalid`。
- **健康 vs 病灶**：大墙面/路面应呈现大片均匀同色块；若中远景小道具内部破碎成海量彩色雪花点，说明网格切分过碎或 GPU Culling 合批失效，会抬高列表开销与 PrePass 带宽。
- **UE5 对标**：`Nanite Overview -> Clusters` / `stat PrimitiveStats`。

### 3B.16 `T4` RT 显存与分辨率账本
- **这个通道是什么**：实时盘点游戏 Default Heap 上全部**非贴图压缩的 2D RenderTarget / Depth / UAV 与 3D 体积纹理**，并绘出内部分辨率缩放比、帧耗时、分阶段 Draw/Dispatch 与显存 Top 12 条形排行榜。
- **核心作用**：**算清整条渲染管线的显存与分辨率总账**——回答引擎架构师最关心的“画质好究竟把多少 MB 显存花在了 4x MSAA RT、阴影图集池和 3D 光照/体积雾纹理上”，便于给自研项目定显存预算红线。
- **数据源与公式**：`perf.json` 全量 Default Heap 非 BC 压缩 2D RT/DSV/UAV 与 3D Texture 盘点（含 mip 链 `× 4/3` 系数与 `samples` 乘数），按占用字节降序渲染 Top 12 2D RT 条形图 + Top 8 3D 体积摘要。
- **固定色标**：橙条=`MSAA RT` / 蓝条=`Depth/DSV` / 绿条=`Color/UAV RT`。
- **健康 vs 病灶**：`3440×1440` 原生实机实测：`216` 张屏幕/UAV RT 合计 **`1976.56 MB`**（含 `1536×1536×40` 阴影池 `180 MB`、`1024×1024×64` `128 MB`），`85` 张 `Texture3D` 合计 **`539.93 MB`**（多张 `320×144×256` 体积雾/Lightgrid）。若与自研项目对比某项 RT 占比畸高，可立即定位到具体分辨率、数组层数或未开 MSAA/压缩格式的问题。
- **UE5 对标**：`r.DumpRenderTargets` / `RenderResourceViewer` / `stat RHI`。

### 3B.17 参考视图 `06B`：GTAO 弯曲法线（Octahedral Bent Normal）
- **这个通道是什么**：`GTAO_BENT_ARR4` 高 16 位八面体压缩的**弯曲法线（Bent Normal）**可视化图（颜色代表“该像素周围最开阔、未被遮挡的平均方向”）。
- **核心作用**：**校验 AO 计算朝向与间接光采样偏置是否正确**——在墙角或凹槽内，弯曲法线应自然偏向开阔空气一侧，用于让 SkyLight / 反射探针避免采到墙体内部产生漏光。它作为参考视图随 HTML 报告导出，不占用 4×4 核心诊断格。
- **数据源与公式**：`GTAO_BENT_ARR4` 高 16 位 `(v >> 16) & 0xFFFF` 经 `oct16` 反解并归一化至 `[0, 1]` RGB（导出至 `state.json["items"]["17"]` 与 HTML 报告末尾）。
- **固定色标**：法线分量 `X→R, Y→G, Z→B`。
- **健康 vs 病灶**：平坦开阔地面应接近稳定中性方向，墙角与凹陷处法线向量应明显偏向开阔天空侧（Bent）；若出现整片随机噪点或上下颠倒翻转，说明八面体打包位序或手性约定有误。
- **UE5 对标**：`Buffer Visualization -> World Normal`（近似对比） / 材质 `Bent Normal` 自定义输出。

---

## 4. 六大核心设计决策

1. **按“性能因果问题”设计，不照搬传统 Deferred G-Buffer**：IW9 走半分辨率 4x MSAA Visibility Buffer + VBR/VRS + 双 MRT 光照，照搬 UE 的 BaseColor/Roughness/Metallic 清单会产生大量误导空项；改为 `G → B → L → 4` 后每一格都直接对应一个可优化的性能旋钮。
2. **帧内 `on_barrier` 瞬态拦截，而非帧末抓图**：`frame5081` 实测在 `Present`（`EID 29491`）时，`VIS_ID_X4` 与 `GTAO_BENT_ARR4` 因 Transient Heap Aliasing 已被后处理覆写为 `0xc2709c24`。必须在 `RT/UAV → SRV` 屏障瞬间拷贝，且零污染游戏 Root Signature / PSO。
3. **中心 2×2 全透明（`alpha = 0`）+ 外圈 16 格环绕**：保证实时跑图时原游戏准星、分辨率和窗口位置完全不受挤压遮挡，同时 16 路诊断一览无余。
4. **所有色标与曝光曲线物理固定**：绝不按单帧 `min/max` 或 `p1/p99` 自动拉伸，保证同一颜色在不同镜头、不同引擎间可横向比较，且转动视角时不抽动。
5. **零卡顿 + 零闪烁全链路治理**：游戏侧采用 `shared_mutex` + 10 角色轮询 + 8 帧采样 + 4× 压缩 + 后台异步写盘（Addon GPU 开销仅 `0.003~0.007 ms`）；宿主侧 `--light` 关掉 `PrintWindow`；解码侧向量化 + `_SLOT_CACHE`（热路径 `2.2 ms`）+ `_ROLE_LOCK` + EMA；守护侧 `process_singleton.py` 杜绝多代进程抢置顶与互相覆盖 `state.json`。
6. **`F10` 单文件 Base64 HTML 报告**：发给同事评审只需一个 `~3.3 MB` `.html` 文件，零断链、离线可用、内置本地截图并排对比与 CSV/JSON/Markdown 二次导出。

---

## 5. 快捷键速查与验证基准

### 快捷键

| 快捷键 | 作用 |
| :--- | :--- |
| **`F8`** | 显示 / 隐藏 F8 面板（记忆布局、分组、通道、折叠与锁定状态） |
| **`1` / `2` / `3`** | 切换 `4×4 外圈总览` / `右侧分组悬浮栏` / `全屏单项（左侧 16 项一页自适应）` |
| **`G` / `B` / `L` / `4`** | 直接切至 `几何与LOD` / `着色负载` / `光照与Probe` / `时序与带宽` 组 |
| **`←` / `→`** | 手动切换上一个 / 下一个通道（无任何自动翻页） |
| **`M`** | 单项模式下展开 / 收起左侧缓冲列表 |
| **`P`** | 锁定 / 继续当前帧（冻结缓存 `_stamp`，方便慢节奏逐项对比同一帧） |
| **`F10`** | **导出单文件 HTML 报告到桌面**（`COD_HQ_F8_Report_<stamp>.html`，不抢焦点，顶栏 Toast 提示） |
| **`F9`** | 导出完整快照目录（`output/perf_snapshots/<stamp>/`，含原始 PNG + `metrics.json` + `metrics.csv` + `report.html`） |
| **`Alt + 左键`** | 临时解除鼠标穿透以点击面板按钮或缩略图；松开恢复穿透 |
| **`Esc`** | 单项返回原布局，总览 / 侧栏隐藏面板 |

### 自动化验证与实测基准

```powershell
cmd /c build_cod_live_addon.cmd
"C:\Program Files\GraphicsDebugger-DF研究\replaylab\output\build-inputs\environment\Scripts\python.exe" tests\verify_f8_against_rdc.py
py -3 tests\test_perf_buffers.py
py -3 tests\cod_overlay.py
py -3 tests\test_f8_launcher_gui.py
py -3 -m unittest tests\test_guard.py
py -3 f8_launcher_gui.py --smoke
```

- **单文件 HTML 报告**：`17` 张去重内嵌 Base64 PNG，体积 **`3.29 MB`**（`output/perf_snapshots/latest_report.html`）。
- **Worker 解码基准**（`frame5081` 65 MB 全分辨率离线 DDS 集）：`cold_13 = 542.0 ms` | `staggered_2 = 86.9 ms` | `warm_cached = 2.2 ms`。
- **实机 Addon GPU 开销**（`3440×1440`）：`0.003 ~ 0.007 ms`（`perf.json` 实测）。
