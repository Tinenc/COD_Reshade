# COD HQ F8 渲染 Buffer 接入交接文档

日期：2026-12-25  
工作区：`G:\COD_Reshade`  
游戏：`C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ\cod.exe`

## 0. 先纠正上一版文档的两个错误

1. **上一版漏掉了完整的 buffer 解析链路。**  
   真正的链路不是“addon 直接给 F8 图”，而是分两条：

   - 运行时真实引擎资源：
     `CodLive.addon64 -> raw .bin + cod_live_addon.log -> live_buffers_worker.py -> live_buffers/state.json -> studio_preview/f8_channels._load_real() -> cod_f8.compose() -> cod_overlay.py`
   - 实时最终图像推导通道：
     `cod_live_host.py -> Local\COD_HQLiveV1 -> CodFeed.read() -> live_channels.derive_and_write() -> live_channels/f_<frame>/01..24.bmp -> f8_channels.load() -> cod_f8.compose()`

2. **上一版把 F8 项编号和 24 通道编号混在了一起。**  
   这是两套编号：
   - F8 项：`f8_channels.ITEMS`，其中 `6` 是 06A，`13` 是 06B。
   - 24 通道：`studio_preview/channels.json`，其中 `01` 才是基础颜色，`17` 是世界法线，`15` 是高光，`12` 是场景深度。

   两套编号必须经 `f8_channels.LIVE_MAP` 转换。旧 worker 里 `ITEM_MAP` 的键 `'5','6','7','10','13'` 是 **F8 项编号**，不是 24 通道号。旧 RDC 资源映射里的 `53075`、`52898` 等资源号只属于 `COD_RDC_cod_frame1759.rdc` 这一帧，不能直接套到运行时 addon 槽位。

因此上一版“把槽位下标/格式直接当语义”的结论只说明了旧 worker 的实现缺陷，不足以证明当前 G-buffer 的真实语义。**语义映射仍未验证，必须先按下面的解析链路逐层核对。**

---

## 1. 目标

在 COD HQ 运行中按 `F8` 呼出面板，显示真实运行时引擎 buffer：

- 04 线性深度
- 05 基础色
- 06A 几何法线
- 06B 着色法线
- 07 粗糙度
- 10 反射贡献
- 其余诊断项按可用真实数据和语义状态标注

要求：游戏内可用、不崩溃、不把 RDC 单帧或推导图冒充实时真实 G-buffer。

---

## 2. 完整 Buffer 解析链路

### 2.1 链路 A：外部最终图像 + 实时推导通道（已有，非 G-buffer）

```text
cod.exe 窗口 (3840x2160)
  │  PrintWindow(PW_RENDERFULLCONTENT)
  ▼
cod_live_host.py
  │  CodPublisher.publish(): 写入 480x272 RGBA
  ▼
Windows 共享内存 Local\COD_HQLiveV1
  │  结构定义：studio_preview/cod.py (HEADER=128, 双缓冲, seqlock)
  ▼
cod_overlay.py / CodFeed.read()
  │  返回 (client_frame, rgba_pixels, serial)
  ▼
studio_preview/live_channels.derive_and_write()
  │  _derive_images(src, prev): 生成 23 张推导图
  │  （01..03, 05..24；04 不使用该目录）
  ▼
output/cod_hq_live/live_channels/f_<frame>/01.bmp..24.bmp
output/cod_hq_live/live_channels/state.json
  │
  ▼
studio_preview/f8_channels.load(item, frame, pixels)
  │  真实捕获不存在时：LIVE_MAP[item] -> channel_path(ch, frame)
  │  或无磁盘帧时：_derive_from_pixels(ch, pixels)
  │  状态固定写 “实时推导”
  ▼
cod_f8.compose() -> cod_overlay.py 顶层透明窗口
```

注意：

- `live_channels._derive_images()` 的 23 张图是**基于最终图像亮度/边缘/饱和度的推导图**，不是引擎 G-buffer。
- `f8_channels.LIVE_MAP` 把 F8 项映射到 24 通道号；更换语义时要同时核对这张表。
- `cod_overlay.py` 的 F8 检测只在 COD 为前台时有效；`cod_f8._load_item` 的缓存在同一 frame 内不会重新读取 `state.json`。

### 2.2 链路 B：ReShade 运行时真实引擎 buffer（当前主攻）

```text
ReShade 6.9.1 (游戏目录 dxgi.dll)
  │ 加载 addon：CodLive.addon64
  ▼
src/cod_live_addon.cpp
  ├─ AddonInit()
  │    register: init_resource / destroy_resource / barrier
  │              bind_render_targets_and_depth_stencil / begin_render_pass
  │              present / reshade_present / reshade_reloaded_effects
  │              reshade_render_technique
  │
  ├─ on_init_resource(dev, desc, ..., res)
  │    记录 960x544 资源日志：res960 res=... fmt=... samples=... mips=...
  │    对 wanted(desc) 调 ensure_capture()
  │
  ├─ ensure_capture(dev, res, desc)
  │    创建同格式 readback texture
  │    若 samples==4：再创建单采样 resolve texture
  │    分配 slot = g_nextSlot++
  │    写日志：capture slot=... res=... 960x544 fmt=... samples=... msaa=...
  │
  ├─ inspect_view() / on_bind_rt() / on_render_pass()
  │    从 RTV/DSV 反查资源，建立状态跟踪和 capture
  │
  ├─ copy_capture(cl, c, frame)
  │    samples==4：仅当 can_resolve(fmt) 为真时执行
  │        barrier(res: old -> resolve_source)
  │        resolve_texture_region(res -> resolve)
  │        barrier(res: resolve_source -> old)
  │        copy_texture_region(resolve -> readback)
  │    samples==1：直接 barrier -> copy_texture_region -> 恢复
  │
  ├─ on_render_technique()
  │    每 30 帧（约 2fps）取 24 个槽位轮转复制
  │    上限 96 个 capture
  │
  └─ on_reshade_present()
       首次：find_technique("CodLive.fx", "CodLiveNoop") 并启用
       每 30 次 present：map readback，写文件
         C:\Users\tinecma\Desktop\cod_live_capture\slot_XX_960x544_f960.bin
```

配套文件：

```text
src/CodLive.fx
  technique CodLiveNoop { pass { VertexShader=Fullscreen; PixelShader=NoopPS; } }
  空 pass，不写颜色；只用于让 ReShade 每帧触发 reshade_render_technique 回调。
```

二进制原始文件到 F8 的解析层：

```text
live_buffers_worker.py
  ├─ _slots_from_log()
  │    正则：capture slot=(\d+) res=\d+ (\d+)x(\d+) fmt=(\d+) samples=(\d+)
  │    从 cod_live_addon.log 建 slot -> {w,h,fmt,samples}
  │
  ├─ _active(meta, age=6.0)
  │    扫描 Desktop/cod_live_capture/slot_*_960x544_*.bin
  │    选 mtime 在 6 秒内的文件
  │
  ├─ _rows(raw, bpp)
  │    pitch = len(raw) / 544（动态求，避免写死 2048/3840）
  │    丢弃每行尾部 padding，得到 544x960 数据
  │
  ├─ _decode(path, fmt)
  │    支持：10,26,28,31,34,41,42,49,54,57,61,62
  │    R11G11B10 / R32_UINT / R32_FLOAT / R16_UINT / R16G16_FLOAT
  │    R8G8B8A8_SNORM / R8G8B8A8_UNORM / RGBA16F / R16F / R8G8 / R8
  │
  └─ update_once()
       写 output/cod_hq_live/live_buffers/real_XX.png
       写 output/cod_hq_live/live_buffers/state.json
       结构：source/updated/active_slots/slots/items
```

F8 读取真实 buffer 的入口：

```text
studio_preview/f8_channels._load_real(item_id)
  ├─ 若设置 COD_REAL_CHANNEL_DIR：直接返回 None（避免读旧 RDC 目录）
  ├─ 读 output/cod_hq_live/live_buffers/state.json
  ├─ updated 超过 3.0 秒 -> 返回 None
  ├─ items[str(item_id)] -> {file,slot,format,samples,title,note}
  ├─ 打开 live_buffers/<file>
  └─ 返回 (img, '真实捕获', 'note · slot XX · title')

f8_channels.load(item_id, frame, pixels, fresh)
  ├─ fresh=False -> '已断开'
  ├─ item 4 -> '未输出'（当前硬编码，无 real 路径）
  ├─ _load_real() 有值 -> 返回真实图
  └─ 否则 LIVE_MAP[item] -> 24 通道推导路径
```

当前 worker 的 `items` 为 `{}`，因此 F8 **目前不会取到任何真实 buffer**；恢复映射前只能看到推导/未输出。这是刻意停用旧错误映射，不要误判为捕获失败。

### 2.3 链路 C：旧 RDC 单帧真实通道（非实时，仅作语义参考）

这条链路与 F8 运行时 addon 并行存在，但 F8 的 `_load_real()` 不读它。

```text
cod_real_capture.py
  ├─ trigger_capture()：写 Desktop/trigger_capture，等 .rdc 文件
  ├─ run_export()
  │    启动 TinecmaTool ReplayLocal 跑 real_export.py
  │    环境变量 COD_REPLAY_SCRIPT / COD_REAL_CAPTURE_DIR
  ├─ real_export.py（RenderDoc 内）
  │    ctrl.GetTextures() -> 过滤尺寸 {960x544, 3840x2160} 和格式
  │    ctrl.GetUsage() -> 取 write event（ColorTarget / DepthStencilTarget / CS_RWResource）
  │    ctrl.SetFrameEvent(write) -> ctrl.GetTextureData()
  │    写 real_capture/raw/<resource>.z (zlib)
  │    写 real_capture/index.json
  └─ build()
       _decode() / _octdecode() / _palette() / _hdr()
       用 hardcoded resource map（仅适用于 COD_RDC_cod_frame1759.rdc）：
         1  <- 53075 R11G11B10  基础色
         3  <- 52897 R32_UINT   绘制区域辅助
         11 <- 53217 R11G11B10  场景色
         12 <- 52899 D32S8      场景深度
         13 <- 53182 R11G11B10  半透明候选
         15 <- 53077 R11G11B10  高光响应
         17 <- 52898 R16_UINT   世界法线（八面体）
         22 <- 52936 R16G16_FLOAT 速度
         23 <- 53222 R11G11B10  前色调映射
         24 <- 53254 R10G10B10A2 后色调映射
       写 output/cod_hq_live/real_channels/01..24.png + state.json
```

TinecmaTool/HTML 消费链路：

```text
studio_preview/live_channels.py
  real_channel_path(channel) -> real_channels/state.json.channels[str(channel)]
  channel_info(channel) -> 状态/标题/note/format/resource
  load_image(channel, frame, pixels)
    ├─ real_channel_path(channel) 有文件 -> 真实 RDC 图（标“真实捕获 · 非实时”）
    ├─ channel_path(channel, frame) -> live_channels 推导图（标“实时推导”）
    └─ 否则用 pixels 现场 _derive_images()
```

### 2.4 链路 D：离线第 2094 帧数据（历史样本，不参与 F8）

```text
run.py / buffer_export.py（RenderDoc Python 3.6）
  -> output/rdc/*.z, output/rdc/index.json, output/rdc/stages.json
buffer_data.py / channels.py
  -> output/buffers/01..24.png, manifest.json, verification.json
  -> COD_2094.html / COD_Buffers_2094.html
```

---

## 3. 当前可验证的运行时证据

日志：`...\Call of Duty HQ\cod_live_addon*.log`（历史已归档为 `cod_live_addon_old.log`、`cod_live_addon_prev.log`、`cod_live_addon_prev2.log`）。

一次进入场景时程序创建的资源（`res960`）：

```text
960x544 4x MSAA:
fmt 42 R32_UINT
fmt 57 R16_UINT
fmt 20 D32S8 (深度)
fmt 34 R16G16_FLOAT
fmt 31 R8G8B8A8_SNORM
fmt 26 R11G11B10_FLOAT x10
```

另有 1-sample 资源（`samples=1`）：

```text
fmt 42 R32_UINT x2
fmt 41 R32_FLOAT x2
fmt 62 R8_UINT x4
fmt 26 R11G11B10_FLOAT (含 mips=5 链，已跳过)
fmt 28 R8G8B8A8_UNORM x3
fmt 49 R8G8_UNORM x1
fmt 54 R16_FLOAT x4
fmt 10 R16G16B16A16_FLOAT x2
fmt 61 R8_UNORM x1
```

已观察到的格式创建顺序变化（说明下标映射不可靠）：

```text
set 0–11 : 42,57,26,26,34,26,26,31,26,26,26,26
set 12–23: 42,57,34,31,26,26,26,26,26,26,26,26
set 24–35: 42,57,34,26,26,26,26,26,31,26,26,26
set 36–47: 42,57,34,26,26,26,26,31,26,26,26,26
```

已观察到的现象：

- 对 `fmt 26` 的 4x MSAA 目标做 Resolve，输出是连续画面。
- 对 `fmt 42/57/34/31` 的 4x MSAA 目标做 Resolve，输出出现噪声/横条，不能当作有效 G-buffer。
- 深度 `fmt 20` 只有 4x，当前 `wanted()` 排除，未接入。
- 用户验收反馈：F8 里只有 **10 反射贡献**看着正确；其他通道不对。该反馈是当前最重要的语义校准依据，暂不能证明 10 对应目标的语义就是反射，只能记为“当前视觉上匹配”。

---

## 4. 当前代码状态与文件职责

| 文件 | 当前职责 | 状态 |
|---|---|---|
| `src/cod_live_addon.cpp` | ReShade addon，资源发现/捕获/回读/落盘 | 已改：记录 `res960`；接受 samples=4 和 samples=1(levels<=1)；`can_resolve` 仅允许 fmt26；每 30 帧轮转 24 个槽位；上限 96；仍排除深度 |
| `src/CodLive.fx` | 空技术触发每帧命令列表 | 可用 |
| `build_cod_live_addon.cmd` | 构建 `CodLive.addon64` | 可用 |
| `live_buffers_worker.py` | 解码 raw `.bin` + 日志 -> PNG + `state.json` | 已重写为动态格式；当前 `items={}`（映射待重建） |
| `studio_preview/f8_channels.py` | F8 项目录、`_load_real`、`LIVE_MAP`、右侧栏分组 | 读 `live_buffers/state.json`；item 4 硬编码未输出 |
| `cod_f8.py` | F8 三模式 UI 绘制 | 可用 |
| `cod_overlay.py` | F8 热键、前台检测、窗口叠加 | 可用 |
| `cod_live_host.py` | PrintWindow 外部最终画面 -> 共享内存 | 可用（与真实 G-buffer 无关） |
| `studio_preview/cod.py` | 共享内存 `CodFeed`/`CodPublisher` | 可用 |
| `studio_preview/live_channels.py` | 23 推导通道 + 旧 RDC 真实通道读取 | 可用 |
| `cod_real_capture.py` / `real_export.py` | 旧 RDC 单帧导出链路 | 历史参考；资源号不适用于运行时槽位 |
| `buffer_data.py` / `buffer_export.py` | 2094 离线样本链路 | 历史参考 |

当前 `CodLive.addon64` 已构建并复制到游戏目录（2026-12-25 21:13）。  
当前游戏进程：交接时未运行；需要重新启动验证最新 addon。  
机器上还留有旧 `live_buffers_worker.py` 进程（PID 120616、130692）和 F8/主机进程；接手时先清理旧 worker 再启动一个。

F8 相关进程通常包括：

```text
python cod_live_host.py --fps 4
python cod_overlay.py --hidden
python live_buffers_worker.py
```

---

## 5. 当前未完成的核心工作

### 阶段 1：恢复稳定的语义映射（不要用下标）

- 在 worker 中记录 `res` 句柄、`fmt`、`samples`、创建组、绑定的 RTV/DSV 角色。
- 不再用 `active[idx]`；用格式 + 创建组 + 画面特征 + 绑定时序建立映射。
- 先对照 1-sample 的 `fmt 26/28/41/42/49/54/10/61` 目标，确认哪些是引擎已解析的 G-buffer / 场景色 / 反射 / 法线 / 粗糙度。
- 恢复 `state.json.items`，然后在 F8 逐项核对。

### 阶段 2：验证 1-sample 捕获

- 当前 addon 在 `on_init_resource` 调用 `ensure_capture` 后，尚未完成一轮完整实机确认。
- 必须抓到 `capture slot=... samples=1`，并生成对应 `real_XX.png`。
- 确认 1-sample 画面与 4x 目标同一场景、同一帧。

### 阶段 3：处理 4x MSAA 非法格式

- `R32_UINT(42)`、`R16_UINT(57)`、`R16G16_FLOAT(34)`、`R8G8B8A8_SNORM(31)` 不再 Resolve。
- 若引擎已有 1-sample 解析结果：直接读它。
- 若没有（例如深度只有 4x D32S8）：在 addon 中用 compute/pixel shader 读取 `Texture2DMS` 样本，写入自建单采样目标，再回读。
- 在 shader resolve 完成前，这些通道保持“未输出/待定位”，不能用噪声图冒充。

### 阶段 4：04 线性深度与标定

- `D32S8 (fmt=20)` 以 4x 存在；先解决采样：
  - 4x 深度取样（取最近/最小或均值需按语义定）
  - 输出单采样深度
- 读取/推导投影参数，转换为线性深度；未标定前只能显示设备深度。
- 接入 F8 04；验收镜头移动、遮挡关系和地面/角色层次。

### 阶段 5：显示变换与状态规则

- 05 基础色：sRGB
- 06A/06B 法线：n*0.5+0.5
- 07 粗糙度/08 着色模型/12 阴影/04 深度：线性灰度或 ID 色带
- 10 反射/场景色：HDR tonemap
- 真实数据超过新鲜窗口即回退为“等待真实捕获”；不要静默退回推导图并标真实
- F8 状态栏需要同时显示：`真实捕获 / 候选 / 实时推导 / 未输出` 与来源 slot/format。

---

## 6. 下一步操作建议

1. 清理旧 worker：

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -match 'live_buffers_worker.py' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

2. 启动最新 worker（必须带 `build\py` 提供 numpy）：

```powershell
cd G:\COD_Reshade
$env:PYTHONPATH = 'G:\COD_Reshade\build\py'
python live_buffers_worker.py
```

3. 启动 COD 并进入 main menu（合成鼠标受 DPI/置顶窗口影响，键盘 `Enter` 已验证有效）：

```powershell
Start-Process 'steam://rungameid/1938090'
```

4. 查看 addon 日志：

```powershell
Get-Content 'C:\Program Files (x86)\Steam\steamapps\common\Call of Duty HQ\cod_live_addon.log' -Tail 300
```

重点确认：

- `res960 ... fmt=20 samples=4`（深度）
- `capture slot=... samples=1`（1-sample 目标）
- `capture slot=... fmt=26 samples=4`（4x 颜色目标）

5. 从 `Desktop\cod_live_capture` 生成原始解码联系表，逐项标注，不要先写死语义；标注完成后再恢复 `state.json.items` 和 `f8_channels`。

6. 在游戏前台按 F8，检查总览/右栏/单项/06A/06B 切换与 Esc 返回。

---

## 7. 验收清单

- [ ] 05 基础色：真实目标，语义核对通过
- [ ] 06A 几何法线：连续曲面法线
- [ ] 06B 着色法线：独立目标
- [ ] 07 粗糙度：正确单通道/线性显示
- [ ] 10 反射贡献：保持视觉匹配，身份稳定
- [ ] 04 线性深度：真实深度接入，镜头移动遮挡正确
- [ ] 未取得真实源的项明确标“未输出”或“实时推导”
- [ ] 连续 3 次重启，映射不漂移
- [ ] 连续运行 10 分钟无 DirectX 错误/崩溃
- [ ] F8 三模式与所有快捷键回归通过

---

## 8. 风险与回退

- 原始代理备份：`output/reshade_probe/backup/`
  - `d3d12.dll.orig`
  - `dxgi.dll.orig`
  - `dxgi_proxy.ini.orig`
  - `sp26.d3d12.dll.orig` / `sp26.dxgi.dll.orig`
- 游戏目录当前 `dxgi.dll` 为 ReShade 6.9.1；按备份回滚。
- 不要捕获 3840×2160 引擎目标：此前触发过 `DXGI_ERROR_DEVICE_REMOVED (0x887A0005 / 0x887A0001)`。
- 4x MSAA 仅 `fmt 26` 允许 Resolve；其他格式已证明产生噪声。
- addon 当前上限 96 capture；1-sample 增加后需观察显存/帧时间与落盘量。

---

## 9. 参考文件

```text
G:\COD_Reshade\src\cod_live_addon.cpp
G:\COD_Reshade\src\CodLive.fx
G:\COD_Reshade\build_cod_live_addon.cmd
G:\COD_Reshade\live_buffers_worker.py
G:\COD_Reshade\studio_preview\f8_channels.py
G:\COD_Reshade\studio_preview\live_channels.py
G:\COD_Reshade\studio_preview\channels.json
G:\COD_Reshade\studio_preview\cod.py
G:\COD_Reshade\cod_f8.py
G:\COD_Reshade\cod_overlay.py
G:\COD_Reshade\cod_live_host.py
G:\COD_Reshade\cod_real_capture.py
G:\COD_Reshade\real_export.py
G:\COD_Reshade\buffer_data.py
G:\COD_Reshade\docs\f8\README.md
G:\COD_Reshade\output\cod_hq_live\live_buffers\state.json
G:\COD_Reshade\output\cod_hq_live\real_channels\state.json
G:\COD_Reshade\output\cod_hq_live\live_channels\state.json
G:\COD_Reshade\HANDOFF.md
```
