# COD HQ (IW9) 性能诊断 Buffer 规范（TA / 引擎视角）

本文档基于 `COD_RDC_cod_frame5081.rdc`（3440×1440 输出 / **2288×960** DLSS Quality 内部渲染 / **1144×480** 半分辨率 4x MSAA）经 **RenderDocBread + BreadMCP** DXIL 反汇编与无损 DDS 数值校验产出，将 F8 面板从“UE 式 G-Buffer 清单”重构为 **4 组 × 4 项 = 16 项性能诊断视图**，服务于实时对比“我的游戏做得合不合理、画面性能花在哪”。

> **延伸阅读**：完整实现架构、16 分量设计理由、零卡顿/防闪烁工程及快捷键见 [COD_F8_Architecture_and_Design.md](COD_F8_Architecture_and_Design.md)。

## 1. Phase 1 DXIL 实证关键公式

| 数据源 | `frame5081` 证据 | DXIL 位段 / 单位 / 实测结论 | 捕获策略 |
| :--- | :--- | :--- | :--- |
| **`VIS_ID_X4`** (`R32_UINT x4`) | `EID 11065` VS `18390` + PS `18392`, Res `169573` (`1144×480 x4`) | `bit 0`: `(v & 1)==1` 为有效几何（清屏值 `0xc2709c24` 位 0 为 0）；`bits [31:12]`: `cluster_id = v >> 12`（20-bit `GPCulledSubMesh` 实例/meshlet 索引）；`bits [31:6]`: `tri_uid = v >> 6`（全局唯一可见三角形 ID）；`bit 4`: `pool_flag = (v >> 4) & 1`（管线池标记）；`bits [3:1]`: 引擎恒为 `000`，CS 解包时无损写入 `(msaa_unique_samples - 1) << 1`（`0..3` → `1..4` 唯一 MSAA 样本数） | `on_barrier` 瞬态拷贝 + CS `g_csVis` 解包 4 样本 |
| **`VRS_RATE`** (`R8_UINT x1`) | `EID 13930` `cs_vrs_with_vbr_batching` (`23436`), Res `169692` (`1144×480`) | `code = v & 7`；2×2 quad 活动样本掩码 `mask = (code == 7) ? 0xF : (((code << 1) & 0xE) | 1)`；着色样本数 `popcount(mask) ∈ {1,2,3,4}`（`0`→2×2 省 75%，`1/2`→半率省 50%，`3..6`→3/4，`7`→1×1 全率）。`frame5081` 实测 `100%` 为 `7`（全率） | `on_barrier` 瞬态拷贝 |
| **`VBR_QUEUE_ARR3`** (`R8_UINT arr=3`) | `EID 13930` `23436`, Res `169696` (`1144×480 arr=3`) | 打包的 VBR 子块工作队列；3 个切片非零率实测 `[99.87%, 99.89%, 99.94%]`。IW9 用 **Software VRS + VBR 分箱队列** 替代传统基于距离的 HLSL Shader LOD | `on_barrier` 拷贝全部 3 层 |
| **`VELOCITY_FULL`** (`R16G16_FLOAT`) | `EID 13286` `cs_resolve_floatz_full_velocity`, Res `169629` (`2288×960`) | **单位直接为屏幕像素**（非 `[0,1]` UV，**不可**再乘分辨率）；`frame5081` 实测 100% finite，`p1=0.121px`, `p50=0.956px`, `p99=5.219px` | 帧尾持久拷贝（`on_render_technique`） |
| **`SHADOW_CSM`** (`D16 arr=3`) | `EID 7875..`, Res `169356` (`2048×2048×3 D16`, 183 draws) | 3 级联非空率 `[100%, 100%, 99.97%]`，中位深度 `[21010, 20729, 18901]` | 实机 D12 严禁直拷 `D16` 深度面，仅在 `perf.json` 记录 CSM 规格与 `shadow_draws`；离线 `.rdc` GT 解码 `csm_d16_r169356.dds` |
| **`FOG_QUARTER`** (`R11G11B10_FLOAT`) | `EID 20711` `cs_fog_raymarching`, Res `169834` (`572×240`) | 精确 **1/4 内部分辨率**（`6.25%` 像素量）体积雾 raymarch | `on_barrier` 瞬态拷贝 |
| **`FORWARD_X4`** (`R11G11B10_FLOAT x4`) | `EID 24049..27792`（417 draws）, Res `169943`（PS `34788` `QUAD_POSITION`/`QUAD_SCATTERING`） | 不透明 `MAT_RT0/RT1` 之后的第二组半分辨率多 MRT 前向/半透明 Pass；`frame5081` 实测非零覆盖率 `84.11%` | `tag_mrt_signature` 识别第二组 MRT，`on_barrier` 拷贝 + Resolve |
| **Lighting Probes** | `EID 16450` PS `33382` | 内联求值 `StructuredBuffer<GfxReflectionProbeInstanceDescriptor>`（6-lobe SG）与 `Texture3D<float4>` Lightgrid，无独立屏幕空间 Probe ID RT | `perf.json` 记录全部 `Texture3D` 规格与显存；L1 显示 `MAT_RT1` 低通漫射辐照度包络 + 等照度带 + 3D 网格规格 |

---

## 2. 16 项性能诊断视图总表（4 组 × 4 项）

### G 组 · 几何与 LOD（快捷键 `G`）

| 项 | 名称 | 回答的性能问题 | 色标 / 判据 | 对标 UE |
| :-: | :--- | :--- | :--- | :--- |
| **01** | **G1 Mesh Cluster LOD** | 当前屏幕各物体的有效 Cluster LOD 与距离带分布是否合理？ | 固定 5 档：`LOD0 <8m` 蓝 / `LOD1 8–20m` 绿 / `LOD2 20–45m` 黄 / `LOD3 45–90m` 橙 / `LOD4 >90m` 红 + 边界轮廓；准星读出 `Z / Cluster / px / px·tri⁻¹` | `LOD Coloration` |
| **02** | **G2 远景代理 / 管线池** | 远景静态代理 / 管线池从多远接管？是否存在过早或过晚切换？ | `pool_flag=0` 蓝 / `pool_flag=1` 青 / `pool+远景>=35m` 金；给出 `proxy_pct` 与 `proxy_takeover_p10_m` | `HLOD Coloration` |
| **03** | **G3 三角形密度** | 是否存在 `<1 px/tri` 微三角形浪费 2×2 quad 着色？客观校验 LOD 切换距离 | 固定 5 档（按全分辨率等效像素/三角形）：`<1` 红 / `1–4` 橙 / `4–16` 黄 / `16–64` 绿 / `>64` 蓝；报告 `micro_tri_red_orange_pct` | `Quad Overdraw` / `Triangle Density` |
| **04** | **G4 线性深度** | 场景纵深分布与近远平面利用率是否合理？ | 对数灰度（近亮远暗）；报告 `z_p1_m / z_p50_m / z_p99_m` | `SceneDepth` |

### B 组 · 着色负载（快捷键 `B`）

| 项 | 名称 | 回答的性能问题 | 色标 / 判据 | 对标 UE |
| :-: | :--- | :--- | :--- | :--- |
| **05** | **B1 VBR 着色队列** | 引擎如何按 VBR 工作队列分箱组织像素着色？（IW9 替代距离 Shader LOD） | 3 切片活跃度 + 8×8 局部密度固定热力图（蓝→绿→黄→红） | `Shader Complexity` |
| **06** | **B2 VRS 着色率** | 软件 VRS 在哪些区域降率？降率占比是否合理？ | 固定 4 档：`1x` 蓝（省 75%）/ `2x` 绿（省 50%）/ `3x` 黄 / `4x 全率` 红；报告 `vrs_coarse_pct` | `VRS Debug View` |
| **07** | **B3 MSAA 边缘复杂度** | 4x MSAA 哪些像素（植被/栅栏）触发多样本着色？ | 固定 4 档唯一子样本数：`1` 深灰蓝 / `2` 青 / `3` 琥珀 / `4` 紫红；报告 `msaa_edge_pct` | `MSAA Sample Mask` |
| **08** | **B4 前向/半透明覆盖** | 前向半透明 Pass 覆盖了多少屏幕？Draw 次数是多少？ | 覆盖热力图 + 非零覆盖率 `trans_cov_pct` + `trans_draws` | `Shader Complexity (Translucency)` |

### L 组 · 光照、阴影与 Probe（快捷键 `L`）

| 项 | 名称 | 回答的性能问题 | 色标 / 判据 | 对标 UE |
| :-: | :--- | :--- | :--- | :--- |
| **09** | **L1 漫射辐照度与 Probe** | 间接/漫射照度过渡与 3D Lightgrid Probe 体积预算是否合理？ | `MAT_RT1` 低通辐照度包络 + 等照度带 + `perf.json` 3D Volume 数量/MB（明确标`真实捕获(辐照度+3D网格规格)`） | `Volumetric Lightmap` |
| **10** | **L2 CSM 阴影图集与预算** | 级联阴影分辨率/数量与 Draw 预算是否合理？ | 离线/可采时 3 级并排（`C0/C1/C2`）+ 非空占比；实机 `D16` 时展示 `SUNVIS` 半影导数 + CSM 规格/Draw 卡（标`真实统计+SunVis`） | `Shadow Cascades` |
| **11** | **L3 太阳阴影可见度** | 屏幕空间太阳阴影覆盖与接触阴影质量如何？ | `cs_sunvis` 4 层 2×2 反交错全分辨率线性灰度 | `Screen Space Shadow` |
| **12** | **L4 环境光遮蔽 GTAO** | AO 半分辨率 2×2 交错策略与强度如何？ | `cs_gtao` 低 8 位 4 层 2×2 反交错线性灰度 | `Ambient Occlusion` |

### T 组 · 时序、上采样与带宽（快捷键 `4`）

| 项 | 名称 | 回答的性能问题 | 色标 / 判据 | 对标 UE |
| :-: | :--- | :--- | :--- | :--- |
| **13** | **T1 运动矢量** | 运动矢量单位/方向是否准确？是否存在漏写 MV 的区域导致 DLSS 鬼影？ | HSV（色相=方向，亮度=`clip(mag_px/8,0,1)`），极小值 `<0.05px` 高亮为暗蓝静态区；报告 `vel_p50_px / vel_p99_px` | `Motion Vectors` |
| **14** | **T2 体积雾 1/4 分辨率** | 体积雾 raymarch 降分辨率策略与边缘质量如何？ | **`NEAREST` 最近邻放大**暴露 4×4 块状像素；标`1/4 分辨率 (6.25% 像素量)` | `Volumetric Fog` |
| **15** | **T3 Cluster 合批粒度** | 屏幕上可见 Cluster 数量与平均像素覆盖是否过碎？ | 黄金角哈希着色 `cluster_id = v >> 12`；报告 `visible_clusters` 与 `avg_px_per_cluster` | `Primitive ID / Draw Calls` |
| **16** | **T4 RT 显存与分辨率账本** | 各屏幕级 RT / 3D 体积的格式、样本数与显存占比是否合理？ | 渲染自 `perf.json` 的分辨率缩放% + 总显存 MB + Top RT 条形账本 | `r.DumpRenderTargets` / `Stat GPU` |

> **参考视图（`17`）**：`06B` `GTAO 弯曲法线`（`cs_gtao` hi16）与 `GEOM_NORMAL_X4` 仍由 worker 同步解码输出至 `live_buffers/state.json`，可通过 `items['17']` 与单项调试查阅，不占用 4×4 总览核心诊断格。

---

## 3. F8 总览布局（4×4 外圈保留中心全透明）

- **顶行（4 格）**：`01 G1` | `02 G2` | `03 G3` | `04 G4`
- **第 2 行左（上下分屏）**：`05 B1` / `06 B2`；**中央 2×2 全透明（`alpha = 0`）**；**第 2 行右（上下分屏）**：`07 B3` / `08 B4`
- **第 3 行左（上下分屏）**：`09 L1` / `10 L2`；**中央 2×2 全透明（`alpha = 0`）**；**第 3 行右（上下分屏）**：`11 L3` / `12 L4`
- **底行（4 格）**：`13 T1` | `14 T2` | `15 T3` | `16 T4`
- **性能快照与报告导出**：
  - 游戏内按 **`P`**：锁定 / 继续当前帧，方便慢节奏手动逐项对比同一帧。
  - 游戏内按 **`F10`**（默认）或启动器点击「导出 HTML 到桌面(F10)」：保存**单文件离线可分享 HTML 报告**至桌面 `COD_HQ_F8_Report_<timestamp>.html`（Base64 内嵌全部 16+1 张图，支持本地截图并排 A/B 对比与 CSV/JSON/Markdown 导出）。
  - 游戏内按 **`F9`**：导出完整快照目录至 `output/perf_snapshots/<timestamp>/`（全部原始 PNG + `metrics.json` + `metrics.csv` + `report.html`，并更新 `latest_report.html`）。
