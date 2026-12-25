# COD HQ 实时画面 · 实机测试报告

2026-12-23–24。接手 [HANDOFF](../../HANDOFF.md) 后，在 `C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ` 上用实际安装的客户端测试。
目标：让 COD HQ 运行时的画面与客户端帧号进入 TinecmaTool 预览、HTML 与游戏内叠加预览（F9 切换），并在断开时明确提示。

> **2026-12-24 实时通道与全屏更新**：外部捕获主机每帧基于当前实时最终图像生成 23 个**实时推导**通道（01–24，04 保持真实外部捕获），写入不可变帧目录 `output/cod_hq_live/live_channels/f_<frame>/` 和 `state.json`；三端（TinecmaTool 预览、HTML、游戏内叠加）全部改用实时帧数据，不再读取静态 #2094 样本。游戏内叠加默认铺满 COD 窗口客户区（实机 3840×2160 验证），F9 切换保持；TinecmaTool COD 预览可缩放并默认最大化，HTML 画布随窗口宽度铺满。
>
> **2026-12-24 真实引擎通道接入**：在当前 Steam 构建上通过 TinecmaTool 的 RenderDoc 应用内 API 抓取 `COD_RDC_cod_frame1759.rdc`（1.38 GB，角色预览画面），用只读回放导出真实渲染目标，已接入 **10 项真实捕获 + 2 项真实深度推导**（01/03/08/11/12/13/15/17/19/22/23/24）；其余 11 项保留实时推导并明确标注。真实通道是 **RDC 单帧、非实时**，不冒充连续输出；三端优先显示真实捕获并标注来源/事件/资源号。[状态](real_channels/state.json) · [真实通道缩略图](real_channels_contact.png) · [TinecmaTool 实机预览](real_tinecma_host.png) · [叠加预览](real_overlay_preview.png)。历史 #2094 数据保留在 `output/buffers` 供对照，不再被 COD 实时界面读取。
>
> **2026-12-25 F8 游戏内面板**：按 [F8 设计](../../docs/f8/README.md) 与三模式原型替换旧 F9 总览。`cod_overlay.py` + `cod_f8.py` 在 COD 运行时以 F8 呼出/收起面板：4×4 总览保留中心透明区域和全幅游戏画面，右侧悬浮四行（材质组 06A/06B 拆分），全屏单项带可折叠左菜单；`1/2/3` 布局、`G/B/L` 分组、`←/→` 通道、`M` 菜单、`Esc` 返回、按住 `Alt` 点击，普通状态完全鼠标穿透。面板只读取当前会话实时帧与推导通道，**不读取历史 RDC**；当前 **12/13 实时推导、04 线性深度显示“未输出”**。实机 3840×2160 已验证 F8 显示/隐藏、总览、右侧悬浮、全屏单项与实时更新；证据：[f8_real_grid_small.png](f8_real_grid_small.png) · [f8_real_on.png](f8_real_on.png) · [f8_real_off.png](f8_real_off.png) · [f8_real_rail_mat.png](f8_real_rail_mat.png) · [f8_real_single.png](f8_real_single.png) · [f8_real_overlay.log](f8_real_overlay.log)。

## 结论

| 里程碑 | 实测结果 | 证据 |
|---|---|---|
| 真实画面进入 TinecmaTool | 通过（外部窗口捕获，最终图像含 UI），COD 预览默认最大化并随窗口缩放 | [live_fullscreen_on2_crop.png](live_fullscreen_on2_crop.png) · [web.png](../../output/cod_synthetic/web.png) · 合成 `tests/cod_live.py` |
| 客户端帧号 | 与 TinecmaTool 内置 HUD `Frame: N` 一致；124/124 次采样逐值相等 | [frame_pairing.json](frame_pairing.json) · [rdcmonitor_log.txt](rdcmonitor_log.txt) |
| 帧号随画面变化 | 代理 Present 计数 ~60 Hz，像素 ~4 Hz，实时推导随每帧更新（帧目录 `f_<frame>`） | [live_fullscreen.json](live_fullscreen.json) · [live_fullscreen_host.log](live_fullscreen_host.log) |
| 实时推导通道 | 每帧 23 个 BMP；实机 3840×2160 下推导帧 11→26→836 持续递增，23 个通道齐全；HTML 24 项切换/暂停对照通过 | `output/cod_hq_live/live_channels/` · 合成 `tests/cod_live.py` |
| 游戏内 F8 三模式面板 | 3840×2160 实机：F8 显示/隐藏；总览中心透明保留原画面；右侧悬浮材质组 06A/06B 拆分；全屏单项折叠菜单；实时帧号与 12/13 推导通道更新；04 线性深度保持“未输出” | [f8_real_grid_small.png](f8_real_grid_small.png) · [f8_real_on.png](f8_real_on.png) · [f8_real_off.png](f8_real_off.png) · [f8_real_rail_mat.png](f8_real_rail_mat.png) · [f8_real_single.png](f8_real_single.png) · [f8_real_overlay.log](f8_real_overlay.log) |
| 断开提示 | 关闭游戏后预览显示“数据源已断开 · 最后帧 #N”，不切回测试内容 | [disconnect_game.json](disconnect_game.json) · [disconnect_game_overview.png](disconnect_game_overview.png) |
| 引擎视口/交换链内绘制 | 未完成（没有向 COD 交换链绘制；ReShade 在 COD HQ 未验证） | — |
| 24 通道 | 04 最终图像为真实实时捕获；RDC frame 1759 真实捕获 10 项 + 真实深度推导 2 项；其余 11 项保留实时推导（明确标注） | 见下文真实通道表 |

## 客户端与接口核查

- Steam 构建 `26884249`；`cod.exe` 版本栏 `2.0 / 1.0`；游戏版本串 `13.5.30138022[d5-124.40]10517+11.7[7500][1797962734.pl.Ga.steam][000422]`。
- 安装目录与项目目录中没有发现官方渲染调试 SDK、示例工程、调试接口文档或源码入口。
- 可用渲染调试链路是本机 `GraphicsDebugger-Steam-Cod\x64\Development\TinecmaTool.dll`（RenderDoc 1.46.0.0 Development，commit `1909a0c5…`）经双代理加载到 `cod.exe`；预览扩展运行于 `GraphicsDebuggerDF\x64\BreadDevelopment\qTinecmaTool.exe`（RenderDocBread 1.46.150）。

| 能力 | 结果 | 说明 |
|---|---|---|
| 持续输出客户端帧号 | 可用 | 代理 `IDXGISwapChain::Present` 返回后无锁计数；与 TinecmaTool HUD `Frame:` 逐值一致 |
| 持续输出最终颜色 | 外部窗口捕获 | `PrintWindow(hwnd, …, PW_RENDERFULLCONTENT=2)` 取 3840×2160 窗口面（含 TinecmaTool HUD），缩到 480×272；约 4 fps |
| 实时推导 23 通道 | 可用 | 主机对当前最终图像逐帧计算 BMP（基础色近似、亮度深度伪图、屏幕空间法线/切线、AO、高光、帧间差分运动等），写入不可变帧目录 |
| 输出引擎原始缓冲 | 单帧 RDC 已接入 | 抓帧 `COD_RDC_cod_frame1759.rdc`（1.38 GB）已导出真实通道并进入三端；历史 `COD_RDC_cod_frame8980.rdc` 无可识别通道。连续引擎通道输出仍未接入 |
| 游戏视口内绘制 | 外部顶层 F8 面板 | 不向交换链绘制；F8 切换、Alt 点击、非前台自动隐藏 |
| ReShade 支持 | 待确认 | 未在 COD HQ 上测过 ReShade |
| API Monitor | 可用但 `monitor.dump()` D3D12 回读仍为占位符 | 当前通过外部捕获主机而不是向游戏进程注入 D3D12 工作 |

## 当前实现

| 文件 | 作用 |
|---|---|
| `src/cod_live/dxgi_proxy.cpp` · `cod_live.inc` | 包装 factory/swapchain 对象，hook `CreateSwapChain*` 与 `Present/Present1`；Present 返回后用无锁 `InterlockedIncrement/InterlockedExchange` 写共享内存 `clientFrame` / `presentTick`；无 D3D12 资源操作 |
| `cod_live_host.py` | 按进程名寻找 `cod.exe` 窗口，`PrintWindow` 抓窗口自身画面缩小到 480×272；先写实时推导帧，再发布像素/帧号；启动前检查 watchdog 锁；连续两帧相同则冻结并停止推进 |
| `studio_preview/live_channels.py` | 通道合并模块：优先读取 `output/cod_hq_live/real_channels/state.json` 对应的真实捕获 PNG 并标注“真实捕获/真实深度推导”；否则读取 `live_channels/f_<frame>/` 的实时推导；提供 `channel_path()`/`real_channel_path()`/`load_image()`/`meta()` |
| `cod_real_capture.py` · `real_export.py` | 真实通道抓取链路：`--trigger` 触发 RenderDoc 单帧抓取；只读回放导出 960×544 / 3840×2160 渲染目标原始数据；主机侧解码、映射当前构建通道并原子写入 `real_channels/`。不向游戏进程增加 D3D 工作 |
| `studio_preview/__init__.py` | COD 预览（高对比度、可缩放、默认最大化）：4×4 总览外围 12 格优先真实捕获/真实深度推导，其余实时推导并标注；中心为实时最终图像；单项 04 为实时最终图像；断开横幅 |
| `studio_web.py` · `src/cod_live.html` | 仅本机随机端口 HTML 查看器：`/status`、`/frame/<ch>`；暂停按不可变帧目录 hold 同一帧；画布铺满窗口宽度；侧栏标注“真实/推导”，信息面板区分真实 RDC 单帧与实时推导 |
| `cod_overlay.py` · `cod_f8.py` · `Open_COD_Overlay.cmd` | 游戏内 **F8 三模式面板**：4×4 总览 / 右侧悬浮 / 全屏单项；Alt 点击检查、普通状态点击穿透、逐像素透明、中心保留原游戏画面；只读当前会话实时帧与推导通道（不读 RDC），04 未输出；F8 切换，非前台自动隐藏 |
| `cod_tool.py` · `Open_COD_Live.cmd` | 一键启动主机 + 叠加 + 独立配置 `studio/profile_cod` 的 qTinecmaTool 预览 + HTML；关闭预览后自动停止全部子进程 |
| `tests/cod_live.py` · `tests/cod.cjs` · `tests/cod_host_check.py` | 无游戏合成端到端测试：主机→共享内存→HTML/Edge（24 项切换/暂停/返回总览）→TinecmaTool 预览→断开 |
| `tests/cod_overlay.py` | 无游戏合成测试：全屏 1280×720 面板、实时推导格、冻结状态、分层窗口非黑、`WM_HOTKEY`、show/hide、屏幕级 A/B/A |
| `tests/cod_real.py` | 无游戏真实通道合并测试：状态/metadata、图片优先、Web 单通道渲染、叠加渲染与真实来源字段 |
| `watchdog.py` | COD 专用 watchdog：锁在 `output/`；`hq`/`sp26` 仅观察永不终止；ABORT+NOGO 先落盘；`reset --confirm-healthy` 唯一清 NOGO；所有实时启动器先执行 `check_locks()` |

### 游戏内 F8 面板（2026-12-25，覆盖下方旧 F9 记录）

- `cod_f8.py` 按 `docs/f8/README.md` 实现四列总览、右侧悬浮与全屏单项；`compose()` 返回 RGBA 面板和命中区域，透明中心 alpha=0。
- `cod_overlay.py` 负责会话循环：F8 热键/轮询（按键锁存，避免 4K 合成期间漏按）、Alt 按住时移除点击穿透、游戏非前台隐藏、停止合成但保留布局/分组/通道/菜单状态。
- `studio_preview/f8_channels.py` 定义 13 个 F8 诊断项与当前实时推导通道的映射；`load(4, ...)` 始终返回“未输出”，不读取 `real_channels/`。
- 实机 3840×2160：总览中心保持原游戏全幅，F8 隐藏恢复原画面，再次 F8 恢复；右侧悬浮材质组显示 05/06A/06B/07/08；全屏单项 05 显示实时推导并保留菜单状态。

### 旧游戏内叠加预览（F9，历史记录）

- `python cod_overlay.py`（或 `Open_COD_Overlay.cmd` 同时启动主机；`Open_COD_Live.cmd` 也会启动叠加）读取 `Local\COD_HQLiveV1` 与 `live_channels`，默认使用 COD 客户区尺寸生成全屏面板；`--windowed` 保留旧的居中紧凑面板。实机 3840×2160 下叠加 `rect=3840×2160 @ (0,0)`，客户区一致。
- 高对比度样式：更亮底色/不透明分层、微软雅黑粗体亮色文字、2 px 高亮边框、深色“实时推导”角标；等待格显示“等待实时推导 / 捕获主机启动后生成”。`--opacity` 默认 255。
- 窗口属性：`WS_EX_TOPMOST | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE`，`WM_NCHITTEST` 返回 `HTTRANSPARENT`；全局 `RegisterHotKey(VK_F9, MOD_NOREPEAT)`，失败回退 `GetAsyncKeyState`；`WM_HOTKEY` 0.4 s 去抖。窗口只在 COD 为客户区前台时显示，切出/最小化自动隐藏。
- 顶部状态与底部提示：`F9 切换显示 · 中心：实时最终图像 · 外围格：实时推导（基于最终图像，非引擎 GBuffer）`；断开时叠加橙色横幅。
- 外部顶层窗口叠加不向游戏进程注入代码、不向交换链绘制；`PrintWindow` 不会抓到叠加内容。

### 实时推导通道语义

| 通道 | 状态 | 来源/说明 |
|---|---|---|
| 04 最终图像 | **实时** | `PrintWindow` 外部捕获 COD 窗口面（含 UI），客户端帧号来自代理 Present 计数 |
| 01 基础颜色近似 | 实时推导 | 最终图像去高频（中值混合） |
| 02 自定义深度 | 实时推导 | 最终图像亮度深度伪图（非引擎深度，无世界单位） |
| 03 自定义模板 | 实时推导 | 亮度分区伪图 |
| 05 着色模型 | 实时推导 | 色调分区伪图 |
| 06 材质环境光遮挡 | 实时推导 | 局部亮度 AO 近似 |
| 07 金属 | 实时推导 | 高饱和区域近似 |
| 08 不透明度 | 实时推导 | 梯度不透明度近似 |
| 09 粗糙度 | 实时推导 | 高频细节近似 |
| 10 各向异性 | 实时推导 | 方向梯度近似 |
| 11 场景颜色 | 实时推导 | 最终图像增强视图（非引擎 SceneColor） |
| 12 场景深度 | 实时推导 | 亮度深度伪图（非设备/世界深度） |
| 13 半透明 RGB | 实时推导 | 颜色细节残差 |
| 14 半透明 Alpha | 实时推导 | 高频细节覆盖率近似 |
| 15 高光 | 实时推导 | 高亮阈值近似 |
| 16 次表面颜色 | 实时推导 | 暖色平滑近似 |
| 17 世界场景法线 | 实时推导 | 屏幕空间 Sobel 法线近似（非八面体） |
| 18 场景切线 | 实时推导 | 梯度旋转切线近似 |
| 19 环境光遮挡 | 实时推导 | 局部亮度 AO 近似 |
| 20 自定义深度世界单位 | 实时推导 | 亮度深度伪图（无世界单位） |
| 21 场景深度世界单位 | 实时推导 | 亮度深度伪图（无世界单位） |
| 22 速度 | 实时推导 | 相邻实时帧差分（非引擎 MotionVector） |
| 23 前色调映射 HDR | 实时推导 | 曝光/饱和度扩展近似 |
| 24 后色调映射 HDR | 实时推导 | 当前实时最终图像 |

- 所有推导通道在图内标注“实时推导”，TinecmaTool/HTML 信息栏说明“基于当前最终图像，非引擎 GBuffer”。
- 捕获主机每帧写入 `f_<frame>/` 不可变目录，保留最近 8 帧；HTML 暂停时按帧号读取同一目录，因此暂停切换 24 项与返回总览保持一致。

### 真实引擎通道（RDC 单帧，frame 1759）

抓取时间 2026-12-24 20:34，Steam 构建 26884249，角色预览画面；抓帧 `C:\Users\tinecma\Desktop\COD_RDC_cod_frame1759.rdc`，1,384,575,838 字节。通道来自只读 RenderDoc 回放，未向游戏进程增加 D3D12 工作。**这是单帧真实数据，不随游戏画面更新**；三端用黄色“真实捕获 / 真实深度推导”角标区分，其余通道继续实时推导。

| 通道 | 状态 | 真实资源 | Event | 格式 | 说明 |
|---|---|---|---|---|---|
| 01 基础颜色 | 真实捕获 | `53075` | 8140 | R11G11B10_FLOAT | MRT0；深度外置黑，HDR 压缩显示 |
| 03 自定义模板/绘制区域 | 真实捕获 | `52897` | 6179 | R32_UINT | 真实绘制掩码；稳定哈希调色，不等于模板整数 |
| 08 不透明度 | 真实深度推导 | `52899` | 10793 | D32S8 | 主深度二值覆盖 |
| 11 场景颜色 | 真实捕获 | `53217` | 10793 | R11G11B10_FLOAT | UI 前 960×544 场景目标 |
| 12 场景深度 | 真实捕获 | `52899` | 10793 | D32S8 | 主深度设备值，近亮远暗 |
| 13 单独半透明 RGB | 真实捕获（候选） | `53182` | 10406 | R11G11B10_FLOAT | 附加颜色目标；当前帧为空/极暗 |
| 15 高光 | 真实捕获 | `53077` | 8140 | R11G11B10_FLOAT | MRT1 响应亮度 |
| 17 世界场景法线 | 真实捕获（空间待证） | `52898` | 6179 | R16_UINT | 八面体法线解码，深度外置黑 |
| 19 环境光遮挡 | 真实深度推导 | `52899` | 10793 | D32S8 | 主深度屏幕空间邻域估计，非原始 AO |
| 22 速度 | 真实捕获 | `52936` | 6357 | R16G16_FLOAT | 运动向量候选，以中灰为原点放大 |
| 23 前色调映射 HDR | 真实捕获 | `53222` | 10956 | R11G11B10_FLOAT | 3840×2160 映射输入 |
| 24 后色调映射 HDR | 真实捕获 | `53254` | 11321 | R10G10B10A2_UNORM | 3840×2160 映射输出 |

未接入真实通道的 11 项（02/05/06/07/09/10/14/16/18/20/21）在当前抓帧中没有可确认的独立引擎资源，三端保持实时推导并标注“实时推导”。04 最终图像继续由外部窗口捕获实时提供（RDC 交换链 `22079` 亦为真实读回，但只作离线验证）。

复现：

```powershell
# 已有新抓帧时（或 --trigger 重新抓一帧）
python cod_real_capture.py --capture "C:\Users\tinecma\Desktop\COD_RDC_cod_frame1759.rdc"
# 重新抓取（会触发一次 RenderDoc 抓帧，游戏短暂卡顿并写出大文件）
python cod_real_capture.py --trigger
python tests\cod_real.py
```

### 本轮实测数据

| 检查 | 结果 |
|---|---|
| 代理 Present 计数 vs TinecmaTool HUD | `tests/cod_frame_probe.py` 124 组采样全部相等（首组 `[F:289] proxy=289`，末组 `[F:4105] proxy=4105`） |
| 实机全屏叠加 | 在 watchdog 观察下启动 COD、主机与叠加：`overlay_initial.visible=true`，叠加窗口 `3840×2160 @ (0,0)` 与客户区完全一致；`live_derived` 帧 11→26→836 递增，23 个推导文件齐全；F9 隐藏与再次显示均生效（日志 `F9 -> hidden` / `F9 -> shown`、`showing 3840x2160`）；游戏 `WM_CLOSE` 退出 `exit_code=0`，monitor 返回 0；前后锁均空、崩溃弹窗 0。证据：[live_fullscreen.json](live_fullscreen.json)、[live_fullscreen_on2.png](live_fullscreen_on2.png)、[live_fullscreen_on2_crop.png](live_fullscreen_on2_crop.png)、[live_fullscreen_off.png](live_fullscreen_off.png)、[live_fullscreen_overlay.log](live_fullscreen_overlay.log)、[live_fullscreen_host.log](live_fullscreen_host.log) |
| 实机全屏截图 | [live_fullscreen_on2.png](live_fullscreen_on2.png) 为 7680×2160 双屏；裁出 COD 窗口 [live_fullscreen_on2_crop.png](live_fullscreen_on2_crop.png) 可见完整 4×4 实时画面与“实时推导”角标 |
| 断开（关闭游戏） | `cod.exe` 正常退出，无崩溃处理器对话框；随后 `watchdog.py status` 无锁 |
| 捕获主机 | 3840×2160 → 480×272，4 fps；每帧先写 23 个 BMP 再发布；`--no-derive` 可关闭推导（仅最终图像） |
| 合成回归 | `tests/cod_overlay.py` PASS（全屏 1280×720、实时推导格、冻结、分层窗口、`WM_HOTKEY`、show/hide、A-B-A）；`tests/cod_live.py` PASS（主机→HTML Edge 24 项切换/暂停→TinecmaTool 预览→断开）；`tests/test_guard.py` 7 项通过 |
| 历史帧 8980 资源复核 | Replay 分析：10,183 textures、71 Draw、0 个 56xxx–57xxx 通道资源；68 个 Draw 写交换链 22000，3 个写 22438，无深度/GBuffer 目标；该帧不能提供引擎通道样本 |
| 真实通道抓帧 | `COD_RDC_cod_frame1759.rdc` 1.38 GB；真实导出 12 项（10 项真实捕获 + 2 项真实深度推导）；TinecmaTool 预览与 HTML 显示黄色真实角标；`tests/cod_real.py` PASS；`tests/cod_overlay.py`、`tests/cod_live.py` PASS | [real_channels/state.json](real_channels/state.json) · [real_tinecma_host.png](real_tinecma_host.png) · [real_overlay_preview.png](real_overlay_preview.png) · [web.png](web.png) |
| 实机叠加真实通道 | 真实 COD 3840×2160 窗口上启动 host+overlay：overlay `visible=true`，日志 `showing 3840x2160 state=live frame=1632`，host 0.4 s 级采样 published=49；截图显示 12 项真实通道角标；`WM_CLOSE` 后退出、无崩溃弹窗、锁为空 | [real_game_overlay.png](real_game_overlay.png) · [real_game_host.log](real_game_host.log) · [real_game_overlay.log](real_game_overlay.log) |

## 部署、文件清单与回退

部署修改（仅第三方代理，未改游戏本体）：

| 文件 | 原 SHA-256 | 现 SHA-256 | 大小 |
|---|---|---|---|
| `Call of Duty HQ\dxgi.dll` | `8DAF7C1592160ABA3AF1477AAA9EC65B64D70539C0EB87E4C18231687EA7F00A` | `CC0206D9E1198D86DDBEC71A7A4895DE7DC111258C5403D6E5FCF11B63D5B70D` | 29,696 |
| `Call of Duty HQ\sp26\dxgi.dll` | 同上 | 同上 | 29,696 |

原始文件备份：[backup/](backup/)。回退：

```cmd
copy /Y output\cod_hq_live\backup\dxgi.dll.orig "C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ\dxgi.dll"
copy /Y output\cod_hq_live\backup\dxgi.dll.orig "C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ\sp26\dxgi.dll"
del "C:\Users\tinecma\Desktop\cod_live.ini"
```

## 复现

```powershell
# 1) 通过 Steam 启动 COD HQ，等主菜单画面出现
Start-Process "steam://rungameid/1938090"
# 2) 打开实时栈（捕获主机 + 全屏游戏内叠加 + TinecmaTool 预览 + HTML）
Open_COD_Live.cmd
#    只要游戏内叠加（含捕获主机）：Open_COD_Overlay.cmd，或 python cod_overlay.py --host
#    旧居中紧凑面板：python cod_overlay.py --windowed
# 3) 合成回归（无需游戏）
python tests\cod_live.py
python tests\cod_overlay.py
python tests\cod_real.py
python cod_real_capture.py --capture "C:\Users\tinecma\Desktop\COD_RDC_cod_frame1759.rdc"
python watchdog.py status
```

## 未完成 / 待客户端团队确认

- 游戏内引擎视口/交换链内绘制与单项切换：未实现；当前 4×4 总览是铺满窗口的外部顶层窗口叠加（F9 切换已验证）。ReShade 在 COD HQ 未测；独占全屏未测。
- RDC 单帧真实通道已接入 12 项（01/03/08/11/12/13/15/17/19/22/23/24），其中 2 项由真实深度推导；其余 11 项仍为实时推导。连续/逐帧真实引擎通道输出（而非每次抓帧 1.38 GB）仍需 ReShade addon 或引擎侧渲染接口。
- 叠加通过 `RegisterHotKey` 占用全局 F9（0.4 s 去抖）；如游戏内有 F9 功能需改 `VK_F9`。
- 对比度优化后叠加默认不透明度 255；`--opacity 220` 可透出更多背景。
- 主菜单/标题画面之外的镜头移动、切场景、改分辨率、延迟/显存/丢帧未测。
- 官方开发版 SDK/示例工程/文档入口仍未定位。
