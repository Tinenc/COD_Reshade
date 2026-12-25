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
