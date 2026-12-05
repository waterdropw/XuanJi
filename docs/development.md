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

注意：Docker Desktop 无 GPU 直通，virgl 的宿主 GL 是 llvmpipe——**协议与视觉正确性可信，性能数字仍不代表真机**。

## 🧭 三层调试策略

```
第 1 层：页面/应用开发
  → 桌面浏览器 + WebKitGTK MiniBrowser，迭代速度最快
  → UI 协议、交互、动画全部在这层完成

第 2 层：全链路系统联调（QEMU）
  → Buildroot 镜像 + Cog + 边缘/云服务（跑在宿主机或局域网）
  → 验证启动、协议、OTA、降级、只读镜像行为

第 3 层：真机验收（RK3568 开发板）
  → 硬解/DMABuf、性能预算、触控、功耗、长跑稳定性
```

**分工原则：逻辑正确性在模拟器上穷尽，物理真实性在真机上验收。** 前端团队和系统团队可以在第 1、2 层完全并行开发，不用抢开发板——这是"Web 页面即桌面"架构的附带红利：UI 协议的迭代不依赖任何硬件。

### 模拟器调试结论

**Buildroot + QEMU + virtio-gpu 能让 DRM/KMS 直出的 WPE/Cog 栈在电脑上按真机同一代码路径运行**，镜像合成、启动、渲染、交互、网络协议都能闭环调试；但 GPU 加速、硬解零拷贝和一切性能数字在模拟器上不可信，需留出真机验收阶段专门覆盖这三项。
