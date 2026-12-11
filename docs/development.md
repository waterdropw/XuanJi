# 璇玑OS 开发调试指南

相关文档：[命名与定位](naming.md) · [架构与实现方案](architecture.md) · [产品形态与场景](product-scenarios.md)

## 🖥️ 基于模拟器的全链路调试（QEMU）

电脑上基于模拟器调试全链路是可行的，且应该是**主力开发方式**：软件链路约 90% 可以在 QEMU 里闭环，硬件路径（VPU 硬解、DMABuf、触控）必须回真机验证。

### QEMU 方案

用 QEMU 虚拟一个 aarch64 机器，跑**同一份 Buildroot 构建流程**产出的镜像：

```
Buildroot（qemu_aarch64_virt_defconfig 基础上改）
├── 内核：virt 机器 + virtio-gpu 驱动（提供 DRM/KMS 设备 /dev/dri）
├── WPE WebKit + wpebackend-fdo：无窗口直出由 Cog 的 DRM 平台承担（同真机配置）
├── Cog、GStreamer 插件集（同真机配置）
└── 只读 rootfs + tmpfs（同真机配置）
```

```bash
qemu-system-aarch64 \
  -machine virt -cpu cortex-a57 -smp 4 -m 1024 \
  -device virtio-gpu-pci \
  -kernel Image -append "root=/dev/vda console=ttyAMA0" \
  -drive file=rootfs.ext4,format=raw \
  -netdev user,id=n0 -device virtio-net-pci,netdev=n0
```

**关键点：virtio-gpu 在内核里就是一个 DRM/KMS 设备**，所以 Cog 的 DRM 平台（经 wpebackend-fdo）直出后端、Cog 的全屏行为、只读镜像、启动脚本、网络协议栈——全部按真机同一代码路径运行，不是"另一个模拟环境"。

### 模拟器上能完整调试的链路

| 链路 | 保真度 | 说明 |
|---|---|---|
| Buildroot 镜像合成 | ⭐⭐⭐⭐⭐ | 同一份 defconfig 逻辑，包选择、裁剪、只读挂载全部可验证 |
| 启动流程（内核 → init → Cog 全屏） | ⭐⭐⭐⭐⭐ | init 脚本、启动时序、失败降级路径完全真实 |
| 页面渲染 / JS / CSS 动画 / 触控交互 | ⭐⭐⭐⭐⭐ | WebKit 内核行为与真机一致（滚动、缩放、合成层逻辑都在） |
| 端边云协议（WebSocket、增量下发、OTA、乐观 UI） | ⭐⭐⭐⭐⭐ | 网络栈完全真实，QEMU 用户态网络可直连宿主机上的边缘服务 |
| GStreamer 管线拓扑、MP4/HLS 播放逻辑 | ⭐⭐⭐⭐ | 用软件解码（libav）跑，管线和状态机行为真实 |
| Web 远程调试 | ⭐⭐⭐⭐⭐ | Cog 开 remote inspector，宿主机浏览器直接审查端上页面 |

远程调试红利：`WPE_WEBKIT_REMOTE_INSPECTOR_SERVER=0.0.0.0:9222` 启动后，在电脑浏览器里就能拿到完整的 DevTools（DOM、网络、性能时间线），模拟器和真机体验一致。

### 只能"近似"验证的部分

1. **GPU 渲染路径**：QEMU 的 virtio-gpu 配合 virgl 才能做 GL 硬件加速；**macOS 宿主上 virgl 支持很弱**，通常退回 llvmpipe 软件渲染——页面能渲染、逻辑正确，但帧率和 GPU 行为不代表真机（Mali）表现。
2. **性能数字全部不可信**：模拟器里的渲染耗时、内存占用曲线只能看趋势，**不能作为延迟预算的验收依据**（架构文档中的 16–33ms 预算必须真机实测）。
3. **DMABuf 零拷贝链路**：virtio-gpu 的缓冲共享机制和 Mali + Rockchip MPP 完全是两回事，这条路径在模拟器上**验证不了**。

### 必须回真机的部分

- **VPU 硬解 + DMABuf 零拷贝**（`gstreamer-gl` → MPP → GPU 纹理）——音视频链路的命门
- DRM/KMS 与具体显示驱动（panel timing、atomic commit 行为）
- 触控 IC 报点率与跟手性
- 功耗、温度、长时间运行的内存水位
- Wi-Fi 驱动与弱网行为

### 双 QEMU 全链路验收（virgl 默认）

`make e2e-shu` 跑两台真实 QEMU：注册/Session-Surface/共享计数/随机路由/blank/唤醒/重放/栅格检查，以及 Three.js 引擎制品 → PageView → 拖动交互。**默认走 virgl**，因为 Three.js r170 只支持 WebGL2，而纯软件渲染的 QEMU 只有 WebGL1。

- 设备：`virtio-gpu-gl-pci`（`edid=off,xres/yres` 固定为基线分辨率），内核参数 `xuanji.gl=virgl`；
- 显示：每台设备独占一个 Xvfb（无桌面宿主）或 `egl-headless`（有 DRM render node 的 Linux），gtk 后端配合 `matchbox-window-manager` 全屏——无 WM 时 GTK 全屏请求不生效，guest 会选到 640×505；
- 截图：GL 显示下 QEMU `screendump` 无 surface，改用 `xwd → xwdtopnm → pnmdepth` 输出 8-bit PPM，再走原有栅格比较；指针拖动脉冲仍走 QMP `input-send-event`；
- 软件渲染仍保留：`SHU_QEMU_GL=0`（`virtio-gpu-pci` + `-display none -vnc` + QMP 截图），用于纯协议回归或 CI 低配环境，但不能验证 WebGL2 页面。

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `SHU_QEMU_GL` | `1` | `1`=virgl（3D/WebGL2）；`0`=软件渲染（仅协议回归） |
| `SHU_GL_DISPLAY` | `auto` | `gtk,gl=on` / `egl-headless`；auto 按宿主选择 |
| `SHU_XVFB_SCREEN` | 基线分辨率+24 | 自管 Xvfb 屏幕尺寸，须与 `e2e-baseline.json` 一致 |
| `SHU_QEMU_ACCEL` | `tcg` | Linux CI 可设 `kvm`（宿主有 `/dev/kvm` 时自动透传） |
| `SHU_QEMU_SMP` | `4` | TCG 下两台各 2 vCPU 常比 4 更快（减少争抢） |
| `SHU_QEMU_MEMORY_MIB` | `1024` | 每台内存 |
| `SHU_THREE_ONLY` | `0` | `1`=单 QEMU，仅跑 Three.js 样机链路并出截图 |
| `SHU_PAGE_GEN_ONLY` | `0` | `1`=单 QEMU，真实模型页面生成 → 制品 → PageView；离线 demo 需 `SHU_AGENT_REQUIRED=0` |
| `SHU_WORKBENCH_GEN` | `0` | `1`=单 QEMU，场景模板工作台两轮（生成 → 展开/异常修改）+ 拾取/联动/爆炸验收；`SHU_AGENT_REQUIRED=0` 走确定性离线 spec |
| `SHU_AGENT_REQUIRED` | `1` | `0`=离线确定性 agent（页面/工作台 fixture），不调用模型 |
| `SHU_SOAK_SECONDS` | `15` | 稳定性 soak 时长，快速迭代可设 0 |

栅格基线是版本化容差（`scripts/e2e-baseline.json`），不是 golden 图：除精确/稀疏/低幅 AA 外，GL/Xvfb 截图额外允许 **±1 LSB 合成器抖动**（≤8192 px、Δ=1）和 **字形 AA 差异**（≤1024 px、Δ≤64、总量≤8192）；更大面积或更高幅度的差异仍按内容变化拒绝。构建镜像需包含 `xvfb`、`matchbox-window-manager`、`xwd`/`netpbm` 与 QEMU GL 模块。

单机快速看效果（不经双机协议链路）：

```bash
# 内置 Three.js 全息样机
G0_PAGE=three G0_XVFB_SCREEN=1280x800x24 make g0-probe-qemu
# 产物：output/g0-probe/<时间戳>/screen.png、three-dragged.png

# 任意外部页面（典型用途：枢 POST /v1/artifacts 托管后的模型生成页）
G0_PAGE_URL=http://10.0.2.2:8000/artifacts/<id>/v<version> \
  G0_XVFB_SCREEN=1280x800x24 make g0-probe-qemu
# 产物：screen.png、dragged.png（guest 侧需能访问该 URL）
```

G2 工作台参考页（单 QEMU；`style=console|schematic`、`sel=<part>`、`explode=1`）：

```bash
G0_PAGE=workbench G0_WORKBENCH_QUERY='style=schematic&sel=pylon-a&explode=1' \
  G0_XVFB_SCREEN=1280x800x24 make g0-probe-qemu
# 产物：screen.png、workbench-exploded.png、workbench-selected.png、workbench-dragged.png
# （查询串带 explode=1 时初始即爆炸，按钮方向为“收起”，产物改为 workbench-collapsed.png）
```

页面实现位于 `shu/src/xuanji_shu/web_runtime/threejs/scene_template.py`（受信运行时 + `scene_spec` 校验）与 `workbench.py`（内置默认 spec 的参考页）：中心装置、部件拾取/高亮、爆炸视图、空间标注、粒子，以及与选择联动的属性/曲线/时间线面板；两种视觉组织（全息控制台 / 蓝图示意）；页面自身完成拖动旋转与滚轮/双指缩放，空闲静止。自动化契约：键盘 `1-6` 选部件、`E` 切换爆炸、`R` 复位；g0 采集优先经 QMP `send-key`（virtio-keyboard）驱动，键盘不通时退回指针（点右下角按钮爆炸、点画布拾取）。

G2 工作台闭环（受信场景模板 + 数据型 `scene_spec`，详见 场景模板契约）：

```bash
# 离线可复现（无需模型；默认 spec + 展开/异常变体）
SHU_WORKBENCH_GEN=1 SHU_AGENT_REQUIRED=0 make e2e-shu
# 真实模型（两轮：生成工作台 → 展开/异常修改版）
SHU_WORKBENCH_GEN=1 make e2e-shu
# 流程：请求 → scene_spec（离线为默认 spec）→ 受信模板 wrapper 制品 → PageView
#       → 拾取/面板联动/爆炸切换（page_markers 诊断中继 + 像素证据）→ 拖动
# 产物：两轮 page 制品（哈希不同）、selected/exploded/dragged 截图、
#       qemu-1-wbgen-*/markers.txt（XUANJI_* 标记原文）
```

`page_template.example_spec` 提供参考实例（既有能量核心工作台），模型在
同类请求下会贴近其结构；同一场景类别的不同装配体/布局则由模型改写 spec
（部件数量、几何、位置、配色、面板、时间线），模板运行时保持场景无关。

同一模板的跨场景回归（机房运维诊断，确定性 fixture）：

```bash
SHU_WORKBENCH_GEN=1 SHU_AGENT_REQUIRED=0 \
  SHU_WORKBENCH_SPEC_FILE="$PWD/shu/src/xuanji_shu/web_runtime/threejs/examples/industrial-ops.json" \
  SHU_WORKBENCH_REQUEST='生成一个机房运维诊断工作台页面…' make e2e-shu
# fixture 含机柜/UPS/精密空调/桥架/冷却管路/异常告警；e2e 验证全屏渲染、
# 部件投影点选、联动面板与爆炸切换。
```

G1 真实生成闭环（单 QEMU，默认需要真实模型；`SHU_AGENT_REQUIRED=0` 走离线 demo）：

```bash
SHU_PAGE_GEN_ONLY=1 make e2e-shu
# 流程：Button 文本请求 → input.event → 模型 page_draft → POST /v1/artifacts
#       → 枢切换为 PageView → guest 加载并渲染 → 拖动截图
```

注意 `SHU_ARTIFACT_BASE_URL` 必须是 guest 可达地址（e2e 默认 `http://10.0.2.2:8000`）；用 `127.0.0.1` 会让 PageView 指向 guest 自己的 loopback。

### 生成工作台（Generation Lab，不跑 QEMU）

完整工作台见 Generation Lab：Profile 浏览、prompt lint、
沙箱预览、运行历史与 QEMU 任务；「Spec 编辑器」可对 default/示例/草稿做
`scene_spec` 可视化编辑并直出页面。默认只绑定 loopback，所有 `/api/*` 请求
需要页面内嵌的 Lab token；生成页在无 same-origin 的 sandbox iframe 中渲染。

```bash
# 推荐入口
uv run --project shu python scripts/prompt_lab.py --port 8080
# 或安装后的 console script
uv run --project shu xuanji-lab --port 8080
```

`scripts/generate-page.py` 是更轻量的单次生成入口，同样走**生产同一条生成
链路**（同一系统提示词、engine 制品注入、`ArtifactPublisher`、真实
`/v1/artifacts` 路由），但枢制品服务与页面渲染都在宿主机本地：

```bash
# 真实模型生成页面，并在默认浏览器打开（宿主 GPU 渲染，秒级迭代）
uv run --project shu python scripts/generate-page.py \
    --request "生成一个三维能量核心分析工作台" --open

# prompt A/B：用文件覆盖系统提示词，不改代码
uv run --project shu python scripts/generate-page.py \
    --request "..." --prompt-file /tmp/prompt-a.txt --open
```

输出 JSON 含模型延迟、制品引用/完整性、HTML 大小、是否引用锁定引擎与页面文件路径；页面 URL 形如 `http://127.0.0.1:8100/artifacts/page-.../v1`，页面里的 `../threejs-engine/v1` 由同一本地枢解析。适合在 agent 开发时快速调 prompt；WPE/PageView/触控链路仍由 `SHU_PAGE_GEN_ONLY` / `SHU_WORKBENCH_GEN` 验收。

> 默认提示词与 manifest 随包发布在 `shu/src/xuanji_shu/profiles/default/v1/`（`profile.json` + `system.md`）；渲染使用字面占位符替换。Generation Lab 已接入只读 `ProfileRegistry`、运行历史与 provenance；`--prompt-file` 仍通过覆盖模块常量实现。模板/示例/约束外置与多版本仍待实现，生命周期边界见[枢参考架构 §3.4.2](shu-deployment-reference.md#342-生成配置生成契约与页面制品的生命周期)。

注意：Docker Desktop 无 GPU 直通，virgl 的宿主 GL 是 llvmpipe——**协议与视觉正确性可信，性能数字仍不代表真机**。

### 开发服务器（热重载 + 调试）

```bash
# 枢开发服务器（自动重载、DEBUG 日志）
make shu-dev

# Agent Worker 开发服务器
make agent-dev

# 或直接用 uv
uv run --project shu xuanji-shu-dev
uv run --project shu xuanji-agent-dev
```

开发模式特性：
- **热重载**：监听 `shu/src` 文件变更自动重启
- **DEBUG 日志**：`SHU_LOG_LEVEL=DEBUG` 默认开启
- **运行时内省**：`curl http://127.0.0.1:8000/debug/state` 查看连接/设备/制品状态
- **Metrics**：`curl http://127.0.0.1:8000/metrics` 获取 Prometheus 格式指标

### VS Code 调试

仓库已包含 `.vscode/launch.json`，支持以下调试配置：

| 配置 | 说明 |
|------|------|
| **Shu: Dev Server (Reload)** | 启动枢开发服务器，支持断点和热重载 |
| **Shu: Production Mode** | 生产模式启动，用于复现线上问题 |
| **Agent: Dev Worker** | 启动 Agent Worker 开发服务器 |
| **Agent: Attach (debugpy)** | 附加到已运行的 Agent 进程（需 `SHU_DEBUGPY=5678`） |
| **pytest: Current File** | 调试当前打开的测试文件 |
| **pytest: All Tests** | 运行全部测试（排除 real_model） |
| **Generation Lab** | 生成工作台：profile/lint/沙箱预览/运行历史/QEMU |

远程调试（Python 进程在 Docker/QEMU 中运行）：
```bash
# 目标进程启动时设置
SHU_DEBUGPY=5678 SHU_DEBUGPY_WAIT=1 uv run --project shu xuanji-agent

# VS Code 中选择 "Agent: Attach (debugpy)" 配置启动调试
```

### 环境变量速查

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `SHU_LOG_LEVEL` | `INFO` | 日志级别（DEBUG/INFO/WARNING/ERROR） |
| `SHU_LOG_FILE` | - | 日志文件路径，设置后启用轮转（10MB × 5） |
| `SHU_DEBUGPY` | - | debugpy 监听端口（如 `5678`） |
| `SHU_DEBUGPY_WAIT` | - | 设为 `1` 时等待调试器附加后再启动 |
| `SHU_DB_VACUUM_INTERVAL_S` | `3600` | SQLite WAL checkpoint + VACUUM 间隔 |
| `SHU_ARTIFACT_MAX_BYTES` | `524288000` | 制品存储配额（500MB） |
| `SHU_ARTIFACT_CLEANUP_INTERVAL_S` | `600` | 制品 LRU 清理间隔 |
| `SHU_ARTIFACT_PROTECTED_IDS` | `threejs-engine` | 不参与配额驱逐的制品 id（逗号分隔）；被页面引用的锁定引擎必须保留 |
| `XUANJI_GEN_PROFILE` | `default`（最新版） | 生成 profile 选择：`<id>` 或 `<id>:<version>`；缺失或非法时 worker 启动失败 |
| `XUANJI_PROVENANCE_LOG` | `xuanji-provenance.jsonl` | 生成 provenance JSONL 路径（模型与离线运行时）；空字符串显式禁用 |

## 🧭 三层调试策略

```
第 0 层：浏览器本地 e2e（无需 QEMU/显示器）
  → scripts/browser-e2e.mjs：headless Chrome/Firefox（WebDriver BiDi，
    零依赖）驱动受信 3D 页整条链路
  → 内嵌编译 wire → 官方 MessageProcessor 校验 → three.js 同步层投影
    → 拾取/爆炸 → updateDataModel 实时投影，全靠 console 标记断言
  → 设备侧 e2e（make e2e-shu）之前的第一道门禁，避免把迭代时间
    浪费在 QEMU 排障上

第 1 层：页面/应用开发
  → 桌面浏览器 + WebKitGTK MiniBrowser，迭代速度最快
  → UI 协议、交互、动画全部在这层完成

第 2 层：全链路系统联调（QEMU）
  → Buildroot 镜像 + Cog + 边缘/云服务（跑在宿主机或局域网）
  → 验证启动、协议、OTA、降级、只读镜像行为

第 3 层：真机验收（RK3568 开发板）
  → 硬解/DMABuf、性能预算、触控、功耗、长跑稳定性
```

**浏览器本地 e2e 用法**（第 0 层，无显示器环境可用）：

```bash
# 默认 Firefox（snap 版，需本机 mesa 软件 GL）；
# 推荐 chrome-headless-shell（自带 SwiftShader 软件 WebGL，无显示器可用）：
#   npx @puppeteer/browsers install chrome-headless-shell@stable --path ~/.cache/xuanji-browser-e2e/browsers
BROWSER_E2E_CHROME=<chrome-headless-shell 路径> node scripts/browser-e2e.mjs
```

脚本自动：构建 DEFAULT_SPEC 页面制品 + vendored engine/renderer →
`127.0.0.1` 静态服务 → BiDi 会话断言（`XUANJI_PAGE_READY` /
`XUANJI_A2UI_ERRORS:0` / `XUANJI_PART` 投影 / 合成 pointer 拾取 /
爆炸切换 / `updateDataModel` 注入后面板文本投影），失败时打印全部
页面 console 便于排障。Snap Firefox 注意事项：不认 `--profile <路径>`
（DBus remote 误判秒退），必须 `-P <命名 profile>`；看不到 `/tmp`，
工作目录固定在 `$HOME/.cache`。

**分工原则：逻辑正确性在模拟器上穷尽，物理真实性在真机上验收。** 前端团队和系统团队可以在第 1、2 层完全并行开发，不用抢开发板——这是"Web 页面即桌面"架构的附带红利：UI 协议的迭代不依赖任何硬件。

### 模拟器调试结论

**Buildroot + QEMU + virtio-gpu 能让 DRM/KMS 直出的 WPE/Cog 栈在电脑上按真机同一代码路径运行**，镜像合成、启动、渲染、交互、网络协议都能闭环调试；但 GPU 加速、硬解零拷贝和一切性能数字在模拟器上不可信，需留出真机验收阶段专门覆盖这三项。
