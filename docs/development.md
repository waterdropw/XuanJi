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
