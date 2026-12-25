# 缓冲显示与本地材质测试

**F8 渲染缓冲面板**　[界面、交互和验收标准](docs/f8/README.md) · [三模式交互原型](docs/f8/F8-Three-Modes.html)。总览保留全幅画面，四周 12 个位置提供 13 个诊断项，06A 几何法线和 06B 着色法线可分别查看。下载 HTML 即可用模拟数据试用。

## V4 · COD HQ 实时最终画面（外部捕获 + 代理帧号）

先用 Steam 启动 COD HQ 并进入主菜单，再双击 [Open_COD_Live.cmd](Open_COD_Live.cmd)。它会同时启动外部捕获主机、游戏内叠加预览、独立配置（`studio/profile_cod`）的 qTinecmaTool 预览和本机 HTML 查看器；关闭预览后主机、叠加与本地服务自动停止。只要游戏内叠加和捕获主机可用 [Open_COD_Overlay.cmd](Open_COD_Overlay.cmd)；只用 HTML 时可单独运行 `python studio_web.py`（设 `MATERIAL_STUDIO_SOURCE=cod`）。

- 游戏内 F8 渲染缓冲面板：[cod_overlay.py](cod_overlay.py) + [cod_f8.py](cod_f8.py) 按 [F8 布局与交互](docs/f8/README.md) 将 4×4 总览、右侧悬浮和全屏单项叠加在 COD 客户区上。**F8 显示/收起**，`1/2/3` 切换布局，`G/B/L` 切分组，`←/→` 切通道，`M` 收起单项左菜单，`Esc` 返回/关闭，按住 `Alt` 点击检查；松开 `Alt` 时窗口完全穿透，总览中心和侧栏后方透明，游戏保持原始尺寸和位置。面板只读取当前会话的实时帧和推导通道，不读取历史 RDC 抓帧；无实时源的 04 线性深度明确显示“未输出”。它不注入游戏进程、不向交换链绘制；捕获主机的 `PrintWindow` 不会抓到叠加内容。
- 预览、HTML 与游戏内叠加显示来源 `COD HQ`、实时/断开状态与客户端帧号；04 最终图像是真实外部捕获。当前构建的 RDC 单帧真实通道已接入 **12 项**（01/03/08/11/12/13/15/17/19/22/23/24，其中 2 项为真实深度推导，来自 `COD_RDC_cod_frame1759.rdc`），三端用黄色“真实捕获/真实深度推导”角标与“非实时”说明区分；其余 11 项由当前实时最终图像逐帧推导并标注“实时推导（基于当前最终图像，非引擎 GBuffer）”。每帧推导结果写入 `output/cod_hq_live/live_channels/f_<frame>/`（不可变帧目录 + `state.json`），暂停时仍可对照同一帧。断开后显示“数据源已断开 · 最后帧 #N”，不切回测试内容。真实/推导目录可分别通过 `COD_REAL_CHANNEL_DIR` / `COD_LIVE_CHANNEL_DIR` 重定向。
- 客户端帧号来自 [COD 专用 DXGI 代理](src/cod_live/dxgi_proxy.cpp)（基于本机 GraphicsDebugger-Steam-Cod 双代理改动，只做 Present 无锁计数与共享内存发布），与 TinecmaTool HUD 的 `Frame:` 逐值一致。F8 面板不读取 RDC；TinecmaTool/HTML 仍可按需展示 RDC 单帧真实通道并标注“非实时”。
- 画面来自 [外部捕获主机](cod_live_host.py)：按进程名定位 `cod.exe` 窗口并用 `PrintWindow(PW_RENDERFULLCONTENT)` 取窗口自身画面（3840×2160 缩到 480×272，约 4 fps），随后基于该帧生成 23 个实时推导通道（BMP 写入不可变帧目录）。启动前检查 watchdog 锁；连续两帧像素完全相同即标记 `frozen` 并停止推进像素发布，帧变化后恢复。游戏内叠加已验证；**引擎视口/交换链内绘制与 ReShade 未完成**；没有向游戏进程添加 D3D12 工作（早期进程内读回实验导致设备丢失，已移除，不要再启用）。
- 代理 DLL 部署在 `Call of Duty HQ\dxgi.dll` 与 `sp26\dxgi.dll`；原件、基线差异和回退命令见 [实机报告](output/cod_hq_live/REPORT.md)。关闭计数可写桌面 `cod_live.ini`：`[live] enable=0`。
- 合成回归（无需游戏）：`python tests\cod_live.py`（主机 / Edge / TinecmaTool 预览 / 断开 / 23 项实时推导通道）、`python tests\cod_overlay.py`（F8 三布局 / 状态记忆 / Alt 点击 / 透明分层窗口 / 点击穿透 / F8 热键）、`python tests\cod_real.py`（真实通道 metadata/图片/Web/F8 仅实时源）。实机证据与命令见 [实机报告](output/cod_hq_live/REPORT.md)。
- 真实通道接入口：先抓一帧（`python cod_real_capture.py --trigger`，或指定已有 `COD_RDC_cod_frame*.rdc`），脚本通过 TinecmaTool RenderDoc 应用内 API 写 `.rdc`，只读回放导出真实渲染目标并更新 `output/cod_hq_live/real_channels/state.json`；不向游戏进程添加 D3D 工作。**抓到的是单帧真实通道，非实时**；每次抓帧文件约 0.5–1.4 GB，连续真实通道仍需 ReShade addon 或引擎侧接口。

## V3 · D3D12 实时材质测试

双击 [Open_Tinecma_Live.cmd](Open_Tinecma_Live.cmd) 同时打开独立配置的 TinecmaTool、ReShade 测试窗口和浏览器。只看 ReShade 和浏览器可打开 [Open_Live.cmd](Open_Live.cmd)。两个入口选择一个。使用当前工作区已有的编译产物，无需加载 RDC。

- TinecmaTool 顶部下拉框可选总览或 24 个单项。单击外围格子进入单项，再单击画面返回。预览窗口关闭后，可在这个独立实例的 Tools 菜单里选 Material Studio Preview 重新打开。
- ReShade 测试窗口支持双击总览格、方向键、0 返回和 Home 面板。按 Esc 结束场景。守护程序将单次交互测试限制在约 590 秒。
- 浏览器仅访问本机随机端口。可暂停显示、切换通道、查看屏幕 RGB。请在单个页面中暂停比对。退出场景后本地服务关闭，工具窗口可自行关闭。

数据由 [测试场景](src/studio.hlsl) 逐帧计算，按 UE 5.9 菜单顺序输出 24 份 480×272 的 RGBA8 预览。[读回代码](src/studio.hpp) 只处理测试程序创建的固定输出。TinecmaTool 通过 [只读窗口扩展](studio_preview/__init__.py) 接收测试画面。未改动已安装的程序、现有用户配置或 API Monitor 通用回读模块。详见 [三端测试报告](output/live/REPORT.md)。

开发复测使用 `build_live.cmd`、`python studio_live.py prepare`、`python tests/full_studio.py`。依赖已有的 V2 通道清单、ReShade 运行库、VS C++、Windows SDK、Python 和 Pillow。完整测试还使用本机的 GraphicsDebuggerDF 版 qTinecmaTool、Edge 和 Playwright。

## COD 2094 帧 · 本地离线检查器

## V2 · UE 5.9 缓冲显示

打开 [缓冲总览](COD_Buffers_2094.html) 查看第 2094 帧。HTML 单文件内嵌数据和 ReShade 读回图。点击总览格进入通道，菜单支持中英文搜索。按 0 返回。详见 [实测报告](output/buffers/REPORT.md) 和 [UE 源码位置](output/buffers/UE59.md)。

游戏目录版本位于 `C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ\COD_BufferLab_2094`。双击该目录的 `Open_ReShade.cmd` 后，脚本从 G 盘工作区加载本地组件，在该目录的独立临时子目录中启动 D3D12 WARP 查看器。保留工作区并先退出游戏。测试不启动 COD，也不替换安装目录原有的 DLL。正常退出会清理临时运行文件。

- 按 Home 打开 ReShade，使用 Buffer visualization 下拉菜单选通道。也可双击总览格，按左右方向键切换，按 0 或退格返回，按 Esc 退出。单次浏览约 590 秒后自动结束。
- 24 项里有 2 项原始读回、1 项推导、6 项候选、7 项近似和 8 项待定位。场景深度是设备深度。相对深度没有标定世界单位。通道状态见 [数据清单](output/buffers/manifest.json)。
- 本地 CPU 对照与着色器使用同一份固定输入。两次回放之间的变化单独记录在 [纹理对比](output/buffers/repeat.json)。未验证 UE 运行时逐项等价或正式客户端内的实时渲染。

### 复测

以下命令在本机已配置好的工作区执行。依赖 Python、Pillow、build/py 下的 NumPy、Visual Studio C++、本地 ReShade 文件，以及 Node、Edge 和 build/node_modules 下的 playwright-core。使用现有 output/rdc 和 output/rdc_repeat 数据时可直接运行以下步骤。仅在守护程序无锁且游戏已退出时运行。两个基线文件由测试流程生成，复测前请保留上次报告与基线。

```powershell
.\baseline.ps1 | Set-Content output\baseline-start.json -Encoding utf8
.\build_buffers.cmd
python buffer_data.py
python test_buffers.py verify
python verify_buffers.py
python make_buffers.py
node tests\buffers.cjs
.\baseline.ps1 | Set-Content output\baseline-end.json -Encoding utf8
python buffer_audit.py
```

如需重新导出输入，在生成通道前执行 `python run.py buffers` 和 `python run.py probe`。第二次导出时设置 `$env:COD_REPEAT='1'`，再执行 `python run.py buffers`，随后执行 `Remove-Item Env:\COD_REPEAT`。遇到异常先检查日志和守护状态，保留现场。

## V1 · 绘制区间检查器

双击 [COD_2094.html](COD_2094.html) 即可打开。页面内嵌图像和索引，不访问网络，也不需要启动游戏。点击角色或武器查看候选 Draw、PSO、PS 和索引范围。再次点击或按 Esc 取消选区。顶部可以切换分区、边界、中间色、RDC 预览与 ReShade 的 A / B / A′ 读回。

## 本次结果

样本是桌面的 COD_RDC_cod_frame2094.rdc，SHA-256 为 `b2390ae04b75aff588f7632d89c5b66d46966ecd0adf910507d4c5278dafb897`。本机 RenderDoc 1.46 回放组件成功打开 D3D12 抓帧。全帧记录 314 个 Draw，另采样 64 个非空 Draw 的绑定信息。当前只分析这份角色与武器预览抓帧。

| 阶段 | 结果 |
| --- | --- |
| 像素归属 | 110,341 个非零像素中，110,104 个落入 51 个绘制区间，237 个未归属 |
| 只读 | 每帧 51 次本地绘制，替身和像素变化均为 0 |
| 单替身 | 1 个区间改变，22,162 像素 |
| 全量替身 | 51 个区间改变，110,104 像素，创建失败数为 0 |
| 恢复 | 第 10、54 帧逐字节一致，第 46 帧为 B。三阶段最终 ReShade 日志均无 WARN / ERROR |

[实际 A](output/A.png) · [实际 B](output/B.png) · [恢复 A′](output/A2.png) · [验证结果](output/aba.json) · [逐帧统计](output/aba.csv) · [绘制区间](output/regions.json) · [回放日志](output/replay.log)

[两次回放对比](output/repeat.json) 中，54 份参与分区的纹理样本、像素归属表、分区结果和实验输入完全一致。EID 5413 的索引数从 241,074 变为 240,651，另有 4 份未参与分区的中间样本有差异。整帧的间接绘制和中间状态仍存在不确定性。首次数据在 output/first-pass。

## 怎样解释画面

- 对 EID 6228 的 57115 号 R32_UINT 目标取非零区域。对 EID 7883–8143 的 57293 号 R11G11B10_FLOAT 目标，比较相邻非空间接绘制前的颜色。起点为本次 EID − 1，终点为下次 EID − 1，最后一个止于 8143。区间内可能有其他操作，颜色未变也不能排除发生过绘制。重叠或无变化的像素不分配。237 个未归属像素在分区图中为灰色，在实验程序中留作背景。
- 用捕获的 VB、IB、偏移、步长、首索引、基顶点与数量生成范围键，不把 PSO 写入键。51 个区间映射到 47 种颜色。碰到同色可用点击拾取区分。区间无法直接代表资产、模型或材质 ID。
- 细线取相邻整数值的不连续处，未验证为原始几何三角线框。没读取游戏的顶点和索引内容。RDC 内嵌预览含 UI 和后处理，中间色来自局部的 HDR 目标，二者不适合作逐像素 A/B 对比。
- 实验程序使用 D3D12 WARP，把归属像素按区间分组，每组发一次点列表绘制。ReShade 插件只在导出 GetMeshLabV1 的自建宿主中注册，使用宿主提供的单套模板，深拷贝着色器和输入布局，在帧边界每帧最多创建两个替身。只替换 PS，保留原始 draw。每个区域开始前重新绑定原 PSO。宿主自己读回测试后备缓冲，插件不拷贝引擎纹理。
- 实验验证了离线重绘时的插件注册、事件、替身切换和恢复。没有接入 COD 客户端，没有验证真实游戏 PSO 兼容性、连续帧稳定性或性能。单帧重复绘制采用已知的开关差异、栅栏、设备状态和读回结果检查，不能代替运动场景的冻结检测。

## 复现

在本目录的 PowerShell 中操作。本机使用 Python 3.14、VS 2022 x64 和 Windows SDK。查看现成的 HTML 不需要这些工具。下列命令只运行本项目的离线程序。

```powershell
python watchdog.py status
python -m unittest discover -s tests
.\tests\check_shaders.ps1
# 仅需从源码重新编译时执行
.\build.cmd
# 已有缓存时可跳过下两行
python run.py analyze
python prepare.py
# 各阶段须检查上一条结果，失败时停下
python labtest.py observe
python labtest.py one
python labtest.py aba
python report.py
node tests\inspect.cjs
```

- 回放默认使用本机的 1.46 组件。若移动安装位置，环境变量 COD_REPLAY_DIR 需指向同版本的 renderdoc.pyd、python36.dll 和 python36.zip 所在目录。更换样本需要重做资源和事件定位。仅查看其他文件的头信息可用 python run.py info --capture 路径。
- Python 的回放入口会校验样本哈希。重建 HTML 时，仅在宿主、插件、配置、着色器和采样数据的指纹与测试一致时嵌入 ReShade 图。浏览器检查使用 build/node_modules 下的 playwright-core 和本机 Edge。
- 通过三阶段验证后，可选运行 python labtest.py view，用 Home 打开 ReShade 面板并勾选 Mesh Inspector，Esc 退出。程序每次启动重置本地预设，文件开关仅在本次可视模式或替身测试期间存在。自动化验证走面板技术状态 API，未模拟键鼠。
- baseline.ps1 只读记录 Steam HQ、SP26 的版本、图形依赖和文件哈希，输出到 output/baseline。这里两套入口均依赖 d3d12.dll，现有 dxgi.dll 和 d3d12.dll 均未覆盖。本机 Steam build 26884249 与历史样本的版本关系未核实。

## 守护和恢复

所有实时锁都在 output 根目录。`watchdog.py` 已按 COD HQ 重建（2026-12-24）：目标常量、路径与崩溃对话框关键字按 COD 配置；出现异常退出、崩溃对话框、连续三次窗口挂起、连续五次消息无响应或超时时，先同步写入 D3D_EXPERIMENT_NOGO.lock 和 WATCHDOG_ABORT.flag，再处理受控的离线进程。不会重新启动。完整路径校验和既有句柄限制了结束范围。HQ 和 SP26 只观察、永不终止；cleanup 只关闭实验宿主的错误框。COD 实时启动器在启动前执行 `check_locks()`。

- python watchdog.py status 查看实时状态。python watchdog.py stop 停止等待或监控，托管的测试子进程随之停止。
- python watchdog.py reset 只清临时标记。NOGO 保留。只有人工核实桌面、显卡和系统事件后才可执行 python watchdog.py reset --confirm-healthy。普通进程退出无法证明发生过驱动重置。
- 首两次 WARP 初始化返回 E_INVALIDARG，第二次定位到 CreateGraphicsPipelineState。颜色语义在 VS 输出与 PS 输入使用了不同寄存器。补齐 SV_Position 后，原始 PS 和替身 PS 均通过签名检查。两次均经人工确认后解除当次锁。output/first-observe 与 output/second-observe 仅为历史记录。

## 依赖

ReShade 6.9.1.2251 x64，API 21。[上游头文件](https://github.com/crosire/reshade/tree/v6.9.1/include) 和 [许可证](vendor/LICENSE.md) 保存在 vendor。下载的 [ReShade 官方安装包](https://reshade.me/downloads/ReShade_Setup_6.9.1_Addon.exe) 仅作 ZIP 读取，从中提取 ReShade64.dll 到 lab/dxgi.dll。实验脚本校验 SHA-256。未执行安装程序。原始抓帧留在桌面，缓存与可视化含本地样本数据。
