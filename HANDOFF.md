# COD HQ 实时缓冲显示任务交接计划

**F8 面板交接**　以[界面与交互设计](docs/f8/README.md)和[三模式原型](docs/f8/F8-Three-Modes.html)为准。总览和右栏保留原有视野。单项可从 06A 切到 06B，Esc 回到原布局及分组。原型展示 13 个诊断项，使用模拟数据。

> **2026-12-25 晚 v2.2 根因治理与 6 路核心真实运行时缓冲闭环**：通过同构建 `COD_RDC_cod_frame1759.rdc` 193-Pass 全量 DXIL 反汇编，查明 IW9 采用 **Visibility Buffer PrePass + Forward+/SSS 混合管线** 及 **D3D12 Transient Heap Aliasing**（核心 G-buffer 在帧末被显存别名覆写，导致此前帧尾回读全部错位/脏数据）。已重构 [src/cod_live_addon.cpp](src/cod_live_addon.cpp) 为 v2.2：在 `on_barrier`（写→读切换瞬间）执行纯只读拷贝暂存（4x MSAA 暂存加 `render_target` 标志），在帧末安全的 `on_render_technique` 用动态编译的 Compute Shader (`Texture2DMS<uint>.Load(xy,0)`) 无损解包 4x `R16_UINT` 几何法线、Resolve 双 MRT 材质目标、并直接拷贝帧末存活的 `1920×1088 R16_FLOAT` 原生线性深度 `FloatZ`，输出原子 `manifest.json`（彻底淘汰数组下标）。[live_buffers_worker.py](live_buffers_worker.py) 按硬件指纹+RTV 签名映射并优化至冷解码 496 ms / 增量 1.9 ms，[studio_preview/f8_channels.py](studio_preview/f8_channels.py) 已解锁 `04 线性深度` 真实源。实机 3840×2160 多人 3D 特战兵大厅两次独立重启验证零崩溃、零漂移，实时接入 **6 路真实引擎缓冲**：**`04 线性深度` (`FLOATZ_1920`)、`05 基础色/漫射基底` (`MAT_RT1`)、`06A 几何法线` (`GEOM_NORMAL_X4` CS解包)、`06B 弯曲/着色法线` (`GTAO_BENT_ARR4` hi16)、`09 环境光遮蔽` (`GTAO_BENT_ARR4` lo8)、`10 反射/高光分离` (`MAT_RT0`)**；`07 粗糙度` 经 193-Pass 反汇编实证 IW9 Forward+ 无独立粗糙度 RT，诚实标注“未输出”。证据归档于 `output/cod_hq_live/live_buffers/verified_v2/`。

> **2026-12-25 真实运行时 G-buffer 接入（旧版 v1 记录）**：ReShade 6.9.1 通过 `dxgi.dll` 载入 COD HQ（原 TinecmaTool `d3d12.dll` 已备份到 `output/reshade_probe/backup/`）；`CodLive.addon64` 使用空 ReShade pass 取得命令列表回调，在 960×544 MSAA 场景资源上执行 `resolve_texture_region` + 只读回读并恢复原状态。当前 F8 的 **05 基础色、06A 几何法线、06B 着色法线、07 粗糙度、10 反射贡献**已接入真实捕获（部分语义为候选，UI 标注“真实捕获”）；`04 线性深度`仍为“未输出”。原始 slot 在桌面 `cod_live_capture`，`live_buffers_worker.py` 解码到 `output/cod_hq_live/live_buffers/state.json`；F8 只在该状态 3 秒内有效时使用真实图。F8 面板进程为 `f8overlay3`、主机 `f8host6`、解码 worker `livebuffers2`（o2ctl 服务）。F8 只在 COD 为前台时响应；Edge 等其它窗口在前台时隐藏。

首轮实机验收只看 04 线性深度。在实际游戏场景中横移后返回，核对源帧递增和近远遮挡关系。断开后清除旧图，保留原有通道选择。

> **2026-12-25 F8 实机面板**：`cod_overlay.py` 已按 [F8 设计](docs/f8/README.md) 改为 **F8 呼出/收起**的三模式面板（`cod_f8.py`、`studio_preview/f8_channels.py`）。实机 3840×2160 已验证：F8 显示/隐藏、总览中心透明且保留游戏全幅、右侧悬浮四行及 06A/06B 拆分、全屏单项与左侧折叠菜单、实时帧号/通道随游戏更新。面板只读取当前会话的实时图像与推导通道，不读取历史 RDC 抓帧；04 线性深度当前显示“未输出”。12 项实时推导在实机确认，04 真实引擎深度尚未接入；后续接入实时深度源时只需替换 `f8_channels.load()` 的 04 分支。

## 早期版本记录

以下保留旧版 F9 和历史实验的记录。旧编号与 F8 的诊断项分别统计。

**当前卡点是开发版提供什么接口。** 项目方已说明目标为授权开发版。工作区记录的目标是 `C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ\cod.exe`。本机已检查的安装目录和项目目录里尚未定位到配套渲染 SDK、调试接口文档或源码入口。安装位置和版本字段无法单独判定授权类型。

> **2026-12-23–24 进展**：已在真实 COD HQ（Steam 构建 26884249）完成实机测试，详见 [COD HQ 实机报告](output/cod_hq_live/REPORT.md)。最终图像（外部窗口捕获）与客户端帧号（DXGI 代理 Present 计数，与 TinecmaTool HUD `Frame:` 124/124 一致）已实时进入 TinecmaTool 预览和 HTML，断开有显式提示。**游戏内预览叠加已实机验证**：高对比度外部顶层点击穿透窗口（默认不透明度 255，亮色粗体、清晰边框）把 4×4 总览显示在 COD 全屏窗口上，中心为实时最终图像，外围 8 格为历史参考 #2094（非实时，当前构建未验证）、4 格为亮色待定位；**F9 切换显示/隐藏**（0.4 s 去抖），游戏自动正常退出、无崩溃；该实现不写入游戏交换链。**通道**：实时仍仅 04 最终图像；16 项显示 COD 抓帧 #2094 的离线样本（均标注“离线样本 #2094 · 非实时”），8 项待定位（02/06/07/09/10/14/18/20）；当前构建实机抓帧 8980 无 GBuffer 资源，不能补充实时通道。**引擎视口/交换链内绘制与 ReShade 未完成**。

> **2026-12-24 最新状态（覆盖下方旧的“离线样本”描述）**：捕获主机每帧基于当前最终图像生成 23 个实时推导通道（01–24，04 为真实外部捕获），写入 `output/cod_hq_live/live_channels/f_<frame>/`；TinecmaTool、HTML、游戏内叠加已全部改用实时帧数据并标注“实时推导（基于最终图像，非引擎 GBuffer）”。游戏内叠加默认铺满 COD 客户区（实机 3840×2160 验证，`--windowed` 可恢复居中）；F9 切换保留；TinecmaTool COD 预览默认最大化并可缩放；HTML 画布铺满窗口宽度。
>
> **2026-12-24 真实引擎通道接入**：通过 TinecmaTool RenderDoc 应用内 API 抓取当前 Steam 构建的 `COD_RDC_cod_frame1759.rdc`（1.38 GB，角色预览画面），用 [cod_real_capture.py](cod_real_capture.py) + [real_export.py](real_export.py) 只读回放导出真实渲染目标，已接入 **10 项真实捕获 + 2 项真实深度推导**（01/03/08/11/12/13/15/17/19/22/23/24），写入 `output/cod_hq_live/real_channels/` 和 `state.json`；三端优先显示真实通道并标注“真实捕获/真实深度推导 · 非实时”。其余 11 项继续实时推导。**这是 RDC 单帧真实数据，连续真实通道（逐帧）仍未接入**；仍需 ReShade addon 或引擎侧渲染调试接口；详见 [实机报告](output/cod_hq_live/REPORT.md)。

## 交接基线

| 工作项 | 已有证据 | 仍需验证 |
|---|---|---|
| UE 5.9 参考 | [源码和材质索引](output/buffers/UE59.md)列出了菜单、默认顺序、中心留空和渲染路径 | COD 通道的物理含义、单位和显示变换 |
| COD 抓帧 | [第 2094 帧报告](output/buffers/REPORT.md)记录了 2 项原始读回、1 项推导、6 项候选、7 项近似和 8 项待定位 | 当前开发版的实时数据。旧帧事件号、资源号及通道判定仅适用于该样本 |
| 本地实时测试 | [三端报告](output/live/REPORT.md)记录了自有 WARP 场景的 238 帧，平均 23.81 帧/秒。24 项单通道内容区与测试参考图一致，总览最大误差 1/255 | COD 实机帧率、实际渲染通道和客户端内显示 |
| TinecmaTool | [只读预览扩展](studio_preview/__init__.py)已在独立配置的 qTinecmaTool 中加载 | 原有 API Monitor 的 D3D12 通用回读仍未完成。当前读回由 [Studio.exe 的测试代码](src/studio.hpp)完成 |
| COD HQ 实时 | [实机报告](output/cod_hq_live/REPORT.md)：真实主菜单画面与客户端帧号进入预览/HTML，断开提示；代理帧号与 HUD 124/124 一致；RDC frame 1759 真实通道 12 项（10 真实捕获 + 2 真实深度推导）进入三端；游戏内叠加高对比度 4×4 总览与 F9 切换实机验证 | 连续/逐帧真实引擎通道（ReShade addon 或引擎侧接口）、其余 11 项真实通道、对局内镜头移动、官方 SDK 入口 |

## 五阶段任务

以下按职责分工，接手团队可自行指定人员。阶段一、二可并行。阶段三依赖开发版数据源，阶段四核对通道，阶段五完成客户端联合验收。

### 1. 确认客户端接口与测试范围 · 客户端负责人

- [x] 对照 [目标配置](targets.json)，记录实际开发构建标识、启动入口、支持的测试场景和配套 SDK 或源码位置。
  - 已记录：Steam 构建 26884249；`cod.exe` 版本栏 2.0/1.0，游戏版本串 `13.5.30138022[d5-124.40]10517+11.7[7500][1797962734.pl.Ga.steam][000422]`；入口 `steam://rungameid/1938090`（Steam 库 `1938090`）；实测场景为主菜单 3D 背景（未进入对局）；安装目录/项目目录未定位到官方 SDK、示例或源码入口。
- [ ] 让客户端团队分别确认能否持续输出帧号和最终颜色、输出原始缓冲、在游戏视口绘制调试画面，以及是否支持 ReShade。分别附上文档、示例或负责人确认记录。
  - 本轮实测能力表已写入 [实机报告](output/cod_hq_live/REPORT.md)：帧号可持续（代理 Present 计数，与 HUD 一致）；最终颜色仅外部窗口捕获（约 4 fps）；原始缓冲仅单帧 RDC（frame 8980，475 MB）；交换链内视口绘制未完成，游戏内叠加以外部顶层窗口实现（F9 切换已实机验证）；ReShade 未测。官方确认/文档仍待客户端团队提供。
- [x] 确认希望修改的工具分支。现有预览运行于 `GraphicsDebuggerDF` 的 BreadDevelopment 版，先前检查的 API Monitor 源码位于 `GraphicsDebugger-Steam-Cod`，两者需要分别记录版本。
  - 已记录：预览用 `GraphicsDebuggerDF\x64\BreadDevelopment\qTinecmaTool.exe`（RenderDocBread 1.46.150，独立配置 `studio/profile_cod`）；代理加载 `GraphicsDebugger-Steam-Cod\x64\Development\TinecmaTool.dll`（1.46.0.0，commit `1909a0c5…`，内含 API Monitor 与 pending 脚本加载）。

**验收**　交付一张接口能力表，逐项标明支持、缺失或待确认。若只能向外部窗口输出，明确保留“游戏内显示未完成”。若只提供抓帧文件，登记连续输出能力缺口。

### 2. 复现并保存基线 · 工具与测试负责人

- [x] 从 `G:\COD_Reshade` 打开 [三端启动器](Open_Tinecma_Live.cmd)，检查活动帧号、通道切换、浏览器暂停与恢复。保留已有工具会话和独立配置。
  - 本轮以 `python tests/full_studio.py` 回归三端：PASS（228 帧，19.93 fps；总览最大误差 1/255；TinecmaTool 26 个递增帧号；既有 qTinecmaTool 会话未动）。
- [x] 复测前另存 [历史实时报告](output/live/REPORT.md)及同目录的 JSON、PNG 和日志。自动复测会更新同名证据。重建及复测命令见 [README](README.md)。
  - 已另存到 `output/live_pre_cod_backup/`，随后自动复测更新了 `output/live/` 同名证据。
- [x] 记录 [Watchdog](watchdog.py) 状态。若存在新锁，保留日志，待人工检查后处理。既往清锁授权仅对应当次故障。
  - 2026-12-24：`watchdog.py` 被替换为无关 FH6 版本后已按 COD 重建；`tests/test_guard.py` 7 项通过；实机 COD 在 `watchdog.monitor('hq', …, False)` 下运行并正常退出（exit_code=0），前后 `status` 均无锁。

**验收**　自有场景的三个窗口均能收到动态画面。暂停后轮换 24 项再回到总览，图像保持一致。报告明确标记数据源为 Material Studio。

### 3. 验证开发版实时数据 · 客户端与工具负责人

- [ ] 通过开发版提供的渲染调试接口，先验证一项最终颜色输出和客户端帧号。记录构建、场景、分辨率、采样时间和颜色空间。
  - 已通过本机 TinecmaTool 双代理完成（非官方 SDK）：构建 26884249 / 版本串同上；场景为主菜单 3D 背景；3840×2160 窗口面 → 480×272；捕获约 4 Hz；颜色为 8-bit 窗口合成 RGB（颜色空间未标定）；客户端帧号 = 代理 Present 计数，与 HUD `Frame:` 的 124 组 API Monitor 采样逐值一致。官方渲染调试接口仍缺失。
- [x] 在 TinecmaTool 预览中显示来源、帧号和连接状态。记录原生 API Monitor 可直接支持的能力，以及仍需客户端团队提供的能力。
  - 预览标题栏显示 `COD HQ / 实时 · 客户端帧号 #N`，断开显示“数据源已断开 · 最后帧 #N”；API Monitor 可经 `%TEMP%\rdcmonitor_pending.py` 加载脚本并 hook D3D12 CreateResource/Draw/Copy/Barrier（已实测 `[F:n]` 帧号对照与心跳）；D3D12 `monitor.dump()` 回读仍为占位符，需客户端/渲染接口提供原始缓冲。
- [ ] 在同一次测试中依次执行静止、移动镜头、暂停、恢复和断开。保存客户端与预览窗口的对应画面。
  - 已完成：静态画面、动态画面变化（主菜单背景动画/菜单切换）、HTML 暂停与恢复、主机停止与关闭游戏两种断开，并保存截图/[JSON](output/cod_hq_live/)。未做对局内“移动镜头”测试。

**验收**　有可核对的客户端帧号和运动画面。断开后不再标记实时，不自动切到测试球或第 2094 帧。客户端帧号与预览刷新次数分别记录。

### 4. 核对 UE 通道与三端显示 · 渲染与界面负责人

- [ ] 沿用 [24 项菜单与总览布局](studio_preview/channels.json)。在开发版提供的数据中优先核对最终图像、场景深度、基础颜色、世界法线和粗糙度。
  - 布局已沿用（外围 12 格 + 中心留空底图）。实时仅“最终图像”取得输入（外部捕获）；其余 15 项接入历史参考 #2094（非实时，当前构建未验证）并在三端显式标注；金属、粗糙度、切线、半透明 Alpha 等 8 项仍待定位。
- [x] 对每项记录来源、格式、单位或坐标空间、显示变换、证据与状态。优先展示真实数据，近似结果显式标注。未取得输入时显示“待定位”。
  - COD 状态下：04 最终图像 = 实时外部窗口捕获（含 UI）；15 项 = 历史参考 #2094（保留原始读回/推导/候选/近似状态，均标注非实时且当前构建未验证）；8 项 = 待定位。详见 [实机报告](output/cod_hq_live/REPORT.md)。
- [ ] 逐项复核旧样本缺少的自定义深度、材质环境光遮挡、金属、粗糙度、各向异性、单独的半透明 Alpha、场景切线和自定义深度世界单位。
  - 当前三端以实时推导视图展示这些通道（明确标注非引擎 GBuffer）；真实引擎数据仍未取得，未沿用旧样本近似判定。
- [ ] 在开发版支持的视口展示方式下验证游戏内总览。另测 ReShade、TinecmaTool 和 HTML 的通道选择、返回总览与同帧比对。保留 4×4 外围 12 格和中心场景底图。
  - TinecmaTool 预览与 HTML 的通道选择、返回总览、暂停同帧比对已验证（含样本单项，如 channel 17）；游戏内高对比度 4×4 总览以外部顶层窗口叠加在 COD 窗口上（F9 切换、点击穿透、非前台自动隐藏）已实机验证；引擎视口/交换链内总览**未完成**；ReShade 在 COD 未测。

**验收**　24 项均有状态和证据。分别报告入口可用数、真实数据数、近似数、缺失数和已验证 UE 等价数。对同一帧、同一通道、同一显示变换作比较。未标定的设备深度不能标成世界单位。

### 5. 客户端联合验收与回退 · 测试负责人

- [ ] 在同一开发构建、场景和分辨率下，分别测关闭显示、打开总览和显示单项。记录客户端帧时间、预览帧率、延迟、丢帧和显存变化。性能预算由项目方确定。
  - 仅记录：游戏 HUD 60 FPS / 16 ms；捕获主机 3840×2160 PrintWindow 约 100 ms/帧、约 4 fps；预览刷新 66 ms；未测延迟、丢帧、显存；性能预算待项目方确定。
- [ ] 覆盖切场景、改变分辨率、切出再返回、数据源中断和正常退出。保留异常时间点、日志及 Watchdog 状态。
  - 已覆盖：数据源中断（主机停止 / 关闭游戏）、正常退出（无崩溃对话框，代理 Unloading）；未测：切场景、改分辨率、切出再返回。
  - 异常记录：进程内 D3D12 读回实验曾导致 `DXGI_ERROR_DEVICE_REMOVED (0x887A0005/0x887A0001)` 崩溃弹窗；已从代理删除该路径，最终版本无崩溃。
- [x] 关闭预览和开发版调试输出，复核原配置及测试前后的文件清单。交付运行步骤、版本清单、通道对照表、实测录像或截图、性能记录和未解决问题。
  - 交付：[实机报告](output/cod_hq_live/REPORT.md)（运行步骤、版本、24 项状态、截图、性能记录、未解决问题）；[baseline-start](output/baseline-start.json)/[baseline-end](output/baseline-end.json) 对比仅 HQ/SP26 的 `dxgi.dll` 变化；原件备份与回退命令见报告；API Monitor pending 脚本已消费、无残留进程。

**验收**　报告必须分别说明游戏内显示、工具窗口、ReShade 和 HTML 的实测结果。只有客户端运行时证据能验收 COD 实时接入。存在未验证通道时，按实际覆盖率交接。

## 接手人首次同步

| 需要回填 | 当前记录 |
|---|---|
| 客户端负责人及开发构建 | Steam 构建 26884249；版本串 13.5.30138022[d5-124.40]10517+11.7[7500][1797962734.pl.Ga.steam][000422]；未发现官方开发版 SDK，授权类型待客户端负责人确认 |
| SDK、示例工程或源码入口 | 未定位到官方 SDK/示例；当前接口为 TinecmaTool 双代理（Steam-Cod Development 1.46.0.0，commit 1909a0c5…）+ API Monitor pending 脚本 |
| 工具目标分支及版本 | 预览：GraphicsDebuggerDF BreadDevelopment qTinecmaTool 1.46.150（profile_cod）；代理加载：GraphicsDebugger-Steam-Cod Development TinecmaTool.dll 1.46.0.0 |
| 首项可演示成果 | 已完成：最终图像与客户端帧号实时进入预览/HTML；**F8 游戏内三模式面板**按 docs/f8 交互实机验证（总览/右侧悬浮/全屏单项、F8 切换、Alt 点击、实时推导 12/13，04 未输出）；断开显式提示（见 output/cod_hq_live/REPORT.md） |
| 最终验收依据 | 现有：工具窗口/HTML/外部捕获/游戏内叠加实机记录、24 项状态表、断线与退出记录；仍缺：引擎交换链内视口实测、ReShade、其余 23 通道与性能预算 |
