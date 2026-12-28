# DF UE4 / COD HQ · F8 实时 GBuffer 与性能诊断工作台

> **主干架构（`main`）**：基于 `wegame_2026.12.23_20.31.44_frame27288.rdc` 与 `DF-Wen4.rdc` 的 Bread AI + DXIL 实证，默认面向 **《三角洲行动》虚幻引擎 4 定制延迟渲染管线**，提供 **4 组 × 4 项 = 16+1 项实时 GBuffer 与渲染/性能诊断视图**（`DfLive.addon64 v1.0`），同时通过 `profiles/` 完整保留 COD HQ（IW 9.0）兼容模式。

- **DF UE4 GBuffer 实证规范**：[docs/f8/DF_UE_GBuffer_Spec.md](docs/f8/DF_UE_GBuffer_Spec.md)
- **DF 双阶段注入运行手册**：[docs/f8/DF_UE_Injection_Runbook.md](docs/f8/DF_UE_Injection_Runbook.md)
- **F8 架构与零卡顿工程说明**：[docs/f8/COD_F8_Architecture_and_Design.md](docs/f8/COD_F8_Architecture_and_Design.md)
- **界面交互原型说明**：[docs/f8/README.md](docs/f8/README.md)

---

## DF 与 COD 区分方式（分支 / Tag / 代码分层）

- **纯 COD 封版快照**：远端分支 **`cod-iw9`** 与附注标签 **`v4-cod-only`** 均固定指向纯 COD HQ（IW 9.0）F8 v4 基线提交 `17dfd2f`；随时可用 `git diff v4-cod-only..main --stat` 查看 DF 相对纯 COD 的全部增量。
- **`main` 单主干双引擎解耦**（共用 `cod_f8.py` / `cod_overlay.py` / `perf_snapshot.py` / `f8_launcher_gui.py` 骨架，按引擎独立隔离）：

| 维度 | COD HQ（IW 9.0） | 三角洲行动（UE4 定制延迟渲染） |
| :--- | :--- | :--- |
| **Profile 与解码** | `profiles/cod_iw9.py`（`F8_PROFILE=cod_iw9`） | `profiles/df_ue4.py`（默认 `F8_PROFILE=df_ue4`） |
| **C++ Addon & FX** | `src/cod_live_addon.cpp` + `src/CodLive.fx` | `src/df_live_addon.cpp` + `src/DfLive.fx` |
| **规范文档** | `docs/f8/COD_Perf_Buffer_Spec.md` | `docs/f8/DF_UE_GBuffer_Spec.md` |
| **专属测试** | `tests/test_perf_buffers.py`、`tests/test_f8_launcher_gui.py` | `tests/test_ue_gbuffer.py` |
| **运行切换** | 启动器选中含 `cod.exe` 目录或设 `F8_PROFILE=cod_iw9`；`worker` 按 `manifest.json` 自动识别 | 启动器选中含 `DeltaForceClient-Win64-Shipping.exe` 目录或默认 `df_ue4` |

---

## 快速启动

双击根目录 **[Open_F8_Launcher.cmd](Open_F8_Launcher.cmd)** 打开图形化一键启动器，点击 **「▶ 一键检测、自动补齐并启动游戏」**，自动完成 7 步流水线：

1. 检查游戏目录（`cod.exe`）与 `watchdog.py` 锁状态
2. 检查并按需编译 `build\cod_reshade\CodLive.addon64`（v3.3）
3. 自动从 `build\F8_ReShade.zip` 补齐 `dxgi.dll` 与 `ReShade.ini`
4. 自动同步 `CodLive.addon64` + `CodLive.fx`
5. 准备捕获目录并清理所有残留旧 F8 进程（单实例守护）
6. 拉起三件套：`live_buffers_worker.py` + `cod_live_host.py --light --fps 2` + `cod_overlay.py`
7. 通过 `explorer.exe steam://rungameid/1938090` 启动 Steam COD HQ

---

## 快捷键（游戏前台）

| 按键 | 功能 |
| :--- | :--- |
| **`F8`** | 显示 / 隐藏面板（中心 2×2 全透明，保留原游戏准星与分辨率） |
| **`1` / `2` / `3`** | 切换 `4×4 外圈总览` / `右侧分组栏` / `全屏单项（左侧 16 项一页自适应）` |
| **`G` / `B` / `L` / `4`** | 切至 `几何与LOD` / `着色负载` / `光照与Probe` / `时序与带宽` 组 |
| **`←` / `→`** | 手动切换上一个 / 下一个诊断视图 |
| **`M`** | 单项模式展开 / 收起左侧列表 |
| **`P`** | 锁定 / 继续当前帧（冻结缓存，方便慢节奏对比同一帧全部 16 项） |
| **`F10`** | **导出单文件离线 HTML 报告至桌面**（`COD_HQ_F8_Report_<stamp>.html`，Base64 内嵌图 + 本地 UE 截图并排对比 + CSV/JSON/Markdown 二次导出） |
| **`F9`** | 导出完整快照目录（`output/perf_snapshots/<stamp>/`） |
| **`Alt + 左键`** | 临时解除鼠标穿透以点击面板按钮或缩略图 |
| **`Esc`** | 单项返回原布局，总览 / 侧栏隐藏面板 |

---

## 仓库目录结构

```text
COD_Reshade/
├── Open_F8_Launcher.cmd        # 图形化一键启动入口
├── build_cod_live_addon.cmd    # MSVC 编译 CodLive.addon64 (v3.3)
├── f8_launcher_gui.py          # 7 步自动检测补齐启动器 GUI
├── cod_overlay.py              # 游戏内 F8 置顶透明叠加层主进程
├── cod_f8.py                   # 3 种布局渲染、状态机与 Win32 分层窗口
├── cod_live_host.py            # 轻量心跳宿主 (--light 模式零 PrintWindow 开销)
├── live_buffers_worker.py      # 向量化解码器 + 粘性锁 + EMA 平滑 (v4.1)
├── perf_snapshot.py            # F10 单文件 HTML 报告 / F9 快照目录导出器
├── process_singleton.py        # 全局单实例接管与残留进程清理
├── watchdog.py                 # D3D 崩溃与挂起监护锁
├── studio_preview/             # 通道元数据、状态读取桥与共享内存协议
├── src/                        # CodLive.addon64 C++ 源码、CodLive.fx、ReShade.ini
├── vendor/                     # ReShade 6.9 Addon SDK 头文件
├── docs/f8/                    # 架构设计、Buffer 全解与 DXIL 规范文档
└── tests/                      # 4 套零外部依赖自包含测试
    ├── test_perf_buffers.py    # 向量化一致性、固定曝光、粘性锁/EMA、HTML 导出、性能基准
    ├── test_f8_launcher_gui.py # 启动器自动补齐与三件套端到端测试
    ├── cod_overlay.py          # F8 三布局、热键、透明分层窗口与点击穿透测试
    └── test_guard.py           # Watchdog 监护锁单元测试
```

---

## 编译与测试

```powershell
# 编译 C++ D3D12 Addon（自动清理 .obj/.lib/.exp 中间产物）
cmd /c build_cod_live_addon.cmd

# 运行全部 4 套自包含测试（不依赖历史 .rdc / .dds，退出自动清理临时目录）
py -3 tests\test_perf_buffers.py
py -3 tests\cod_overlay.py
py -3 -m unittest tests\test_guard.py
py -3 tests\test_f8_launcher_gui.py

# 启动器 GUI 冒烟检查
py -3 f8_launcher_gui.py --smoke
```

> **本地运行依赖**：`build\F8_ReShade.zip`（ReShade 6.9.1 安装包，不入 Git）用于启动器自动向游戏目录补齐 `dxgi.dll`。
