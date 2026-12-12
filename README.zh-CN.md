<div align="center">

# 璇玑 XuanJi

> [English](README.md) | 简体中文

**众屏之枢，以齐万端**

一个由 AI 生成界面、云端协同下发、大屏直接呈现的多屏终端系统平台

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Buildroot](https://img.shields.io/badge/base-Buildroot-orange.svg)](https://buildroot.org/)
[![WPE WebKit](https://img.shields.io/badge/engine-WPE%20WebKit-green.svg)](https://wpewebkit.org/)
[![Platform](https://img.shields.io/badge/arch-aarch64-lightgrey.svg)](#硬件支持)

</div>

---

> 《尚书·舜典》："在璇玑玉衡，以齐七政。"
>
> 璇玑是上古观测天象、统齐众星的枢轴之器。众屏如群星，璇玑为之枢。

## ✨ 这是什么

![开机待机界面](docs/images/boot-screen.jpg)

璇玑（XuanJi）是**端边云协同的多屏展示系统平台**，由端、边、云三部分与一条 AI 生成工具链组成：

- **璇玑OS** —— 面向大屏的专用最小操作系统：只保留渲染、音视频与网络所需的层，开机即全屏 Web 容器（QEMU 已验证，树莓派 4B 镜像已产出）
- **璇玑枢** —— 边缘枢纽：页面托管与下发、多屏状态同步、动作权限管控、离线兜底（双机自动化验收通过）
- **璇玑宸** —— 云端服务：内容与界面下发、设备管理、AI 接入、OTA（端侧 A/B 升级已打通，云端灰度下发建设中）
- **AI 生成工具链** —— AI 生成的页面与场景直达大屏：声明式卡片、三维场景、品牌主题与定制模板，配套提示词调优与检查工具（已验证真实模型生成与修改闭环，多屏协同进行中）

**核心命题：没有桌面，Web 页面就是桌面。** 一块屏 + 云端下发的 Web 应用或模型生成的工作台，就是一个完整产品。

## 🎨 效果展示

以下均为 **QEMU 全链路实拍**（端侧真实渲染上屏）：

**① 标准界面 · 开源引擎直出** —— 采用 A2UI v1.0 开源标准格式，官方开源渲染器原样呈现，不改动任何标准组件：

| 官方订餐卡 | 官方示例 · 咖啡点单卡 | 官方示例 · 航班状态卡 |
|---|---|---|
| ![A2UI 官方订餐卡](docs/images/a2ui-sdk-booking.jpg) | ![A2UI 官方画廊 · 咖啡点单卡](docs/images/a2ui-sdk-coffee-order.jpg) | ![A2UI 官方画廊 · 航班状态卡](docs/images/a2ui-sdk-flight-status.jpg) |

*订餐卡、点单卡、航班卡均来自 A2UI 官方示例（订餐卡的按钮经真实触控完成交互）。*

**同一份数据，三种观感** —— 从开源默认样式，到品牌暗色一键换肤，再到精修定制卡片：

| 开源默认样式 | 璇玑暗色主题 · 全局换肤 | 品牌精修卡片 · 定制模板 |
|---|---|---|
| ![开源默认样式](docs/images/a2ui-sdk-coffee-order.jpg) | ![璇玑暗色主题咖啡点单卡](docs/images/a2ui-theme-xuanji-dark-coffee-order.jpg) | ![品牌精修咖啡订单卡](docs/images/coffee-card-template.jpg) |

*主题换肤对标准页面即刻生效：品牌色、暗色基底、圆角与投影统一下发，页面内容零改动；重点页面可套用定制模板，呈现专属版式与视觉层次。*

**② 三维场景 · 端侧实时渲染** —— AI 只描述场景内容，三维呈现与交互由内置场景引擎完成（端侧 WebGL 实时渲染，非视频流）：

| 三维能量核心分析工作台 · 装配视图 | 三维能量核心分析工作台 · 爆炸视图 |
|---|---|
| ![三维能量核心分析工作台 · 装配视图](docs/images/energy-core-1.jpg) | ![三维能量核心分析工作台 · 爆炸视图](docs/images/energy-core-2.jpg) |

*拖动旋转 · 滚轮缩放 · 部件拾取 · 爆炸视图，信息面板与三维部件实时联动。*

**不做什么**（极简是纪律，不是口号）：

- 不是通用桌面或浏览器发行版——单用途系统，砍掉一切与“展示 + 播放”无关的层
- 不是 Agent 框架——不引入长期记忆、多 Agent 编排，生成引擎可替换
- 不是视频流方案——三维与交互在端侧 WebGL 实时渲染，不用像素流模拟
- 不追求无限硬件兼容——只支持主线内核 + Mesa GPU 驱动的板卡

### 与 AI 的协同

**当前**：AI 不在屏幕端运行——它是平台侧可替换的生成引擎，产出的界面经平台校验后下发呈现，业务动作统一经平台权限管控执行。**AI 提议，平台裁决**：内容不过校验直接拒绝；屏幕永远保留可信兜底页，AI 不可达时照常可用。

<details>
<summary>实现机制（面向开发者）</summary>

Agent（模型）作为枢侧的一个可替换生成实现，产出三类受信载荷——`message` + A2UI surface、`page_draft` 富页面、`scene_spec` 场景数据——枢做 catalog JSON Schema 校验、版本化托管后下发。端侧按载荷分级渲染：2D 的 A2UI 由壳页以预装白名单目录组件原生渲染，模型不产出任何端侧代码；`page_draft` 富页面是模型生成的完整 HTML/JS，经版本化制品加载后在 PageView 沙箱（opaque origin）内执行；`scene_spec` 场景中模型只产出数据，渲染/交互由受信 Three.js 场景模板代码完成，同样经制品在 PageView 内加载。所有路径的业务动作统一经 Action Broker 权限收口。

</details>

**不久的将来（终端设备与 AI 的协同）**：

- **设备是 AI 的感知端**：屏幕状态、触控意图、设备实时数据作为 AI 的输入上下文，AI 据此生成或更新当前画面；
- **一场会话编排多块屏**：一次会话驱动多屏同步，切换与重连互不串场；
- **设备是 AI 的手**：业务动作不直接执行，经平台权限/确认/审计后落地，结果回传 AI 继续决策；
- **协同是“生成—展示—反馈”闭环，不是把 AI 搬进设备**：端侧保持轻量无状态，AI 的记忆与工具生态留在云/边。

- 🪶 **极简** —— 无 X11、无 Wayland 合成器、无桌面环境。WPE WebKit 直接运行在 DRM/KMS 之上，WPE + Cog + 最小 GStreamer 插件集，根文件系统镜像仅百 MB 量级
- ⚡ **直通** —— 渲染进程直接持有 GPU 与显示控制器，帧从光栅化到上屏零合成器转发；视频经 VPU 硬解 + DMABuf 零拷贝直送 GPU 纹理
- 🔒 **不可变** —— 只读根文件系统 + tmpfs，每次启动状态归零；镜像变更（含引擎安全滚动更新）经 A/B 分区无感切换，对运维透明，运维成本与设备数量解耦
- 🌐 **云原生** —— UI 即协议：界面由云/边下发的 Web 页面定义，OTA 灰度即换页面版本，日常迭代不碰终端镜像
- 🧩 **可复制** —— 一个镜像烧所有屏，客厅屏与床头屏的差异只是云端下发的一个 URL

## 🏛️ 架构

```
璇玑平台（XuanJi Platform）
├── 璇玑OS    端侧最小系统 —— Buildroot + WPE WebKit + Cog
├── 璇玑枢    边缘枢纽 —— 内容缓存、状态总线、协议转换、离线兜底
└── 璇玑宸    云端服务 —— UI 下发、fleet 管理、AI 推理、OTA
```

端侧软件栈四层，从硬件到协议：

```
┌─────────────────────────────────────┐
│ 第3层  Cog 启动器（全屏 Web 容器）      │  ← Web 页面就是桌面
├─────────────────────────────────────┤
│ 第2层  WPE WebKit（渲染 + 音视频）     │  ← Skia → EGL/GLES，GStreamer 媒体
├─────────────────────────────────────┤
│ 第1层  DRM/KMS + EGL/GLES 图形底座    │  ← 无窗口系统，渲染直通显示控制器
├─────────────────────────────────────┤
│ 第0层  Buildroot 内核与最小根文件系统   │  ← 不可变只读镜像，重启归零
└─────────────────────────────────────┘
```

## 🎯 适用场景

**天然契合**：智能家居中控面板 · 广告机/数字标牌 · 点餐/自助终端 · 会议预约屏/工位牌 · 车载娱乐屏

**协同扩展**：多屏一态（全屋状态同步）· 场景联动 · 门禁呼叫 · 跨屏续播 · 云桌面瘦客户端 · AI 对话终端 · 隐私敏感的边缘智能（医疗/养老/工厂）

**不适合**：通用平板/手机 · 视频通话设备 · 重 3D 游戏 · 本地数据密集型设备（详见[产品形态与场景](docs/product-scenarios.md#-产品形态适配分析)）

## 🚀 快速开始

> 当前状态：端边云闭环已打通，AI 生成界面已验证至真实模型生成/修改闭环；树莓派 4B 镜像已产出，真机验收进行中。详见[阶段路线图](docs/roadmap.md)。

```bash
# 克隆仓库
git clone https://github.com/<org>/xuanji.git && cd xuanji

# 生成 QEMU 目标配置（自动克隆 Buildroot 2026.08 系列）
make xuanji_qemu_aarch64_defconfig

# 构建镜像
make build

# 在 QEMU 中启动（virtio-gpu 提供 DRM/KMS，WPE/Cog 按真机同一代码路径运行）
make run        # 等价于 ./scripts/run-qemu.sh
```

构建完成后，宿主机浏览器打开 `http://localhost:9222` 即可调试端上页面（远程 inspector 已通过 hostfwd 映射）。

### 一键 Demo（浏览器体验）

体验完整链路最快的方式——在浏览器中输入需求，观察 LLM 生成 A2UI 页面并实时镜像上屏。默认模式无需 Docker 或 QEMU：

```bash
uv sync --locked --project shu
make demo          # 纯浏览器模式：璇玑枢 + Agent + 标准库虚拟设备 shim
```

打开 `http://127.0.0.1:8000/demo`，输入需求（例如“生成一张咖啡点单卡”），生成的页面由璇玑枢托管——浏览器预览与端侧大屏呈现完全一致的效果。

![一键 Demo 生成的咖啡点单卡](docs/images/xuanji-demo-coffee.jpg)

如需运行真实设备模式（启动基于容器的 QEMU 设备，使用已验收的 GL/virgl 路径；需要 Docker，首次运行需完成 Buildroot 全量构建）：

```bash
make demo-device   # 等价于 SHU_WITH_DEVICE=1 make demo
```

注意事项：
- 生成默认使用真实模型：把凭据写入根目录 `.env`（每行一个 KEY=VALUE，如 `XUANJI_ANTHROPIC_AUTH_TOKEN=...`，可选 `XUANJI_ANTHROPIC_BASE_URL` / `XUANJI_ANTHROPIC_MODEL`）或导出为环境变量。未配置凭据时自动使用离线确定性生成（内置卡片/页面/工作台模板），启动时会打印配置指引；模型服务不可用（429/超时/不可达）时同样自动回退离线生成，浏览器请求日志会明确提示。
- Demo 枢纽路由仅在 `SHU_DEMO=1` 时启用，生产环境永不注册。
- `SHU_DB=<path>` 可持久化 Demo 数据库（默认 `output/demo/shu.db`）；按 Ctrl-C 会停止并清理全部组件。

**开发调试三层策略**：

| 层 | 环境 | 覆盖内容 |
|---|---|---|
| 1. 页面开发 | 桌面浏览器 + WebKitGTK | UI 协议、交互、动画 |
| 2. 全链路联调 | QEMU + virtio-gpu | 镜像合成、启动、端边云协议、OTA |
| 3. 真机验收 | 树莓派 4B（后续扩展 RK3566/RK3588） | v3d 硬件加速、性能预算、触控、功耗 |

端上页面支持远程 DevTools 调试：`WPE_WEBKIT_REMOTE_INSPECTOR_SERVER=0.0.0.0:9222`

## 📊 量化预期

> ⚠️ 镜像体积与端侧 A/B 升级为当前构建/演练实测值；其余为推演值——QEMU 只能验证链路与量级，性能数字以 M3 真机实测为准（详见[架构文档量化预期](docs/architecture.md#-量化预期)）。

在 Cortex-A 级 SoC（如 RK3568）上：

| 指标 | 当前值 | 状态 |
|---|---|---|
| 根文件系统镜像 | ≈300 MB（WPE + Cog + 最小 GStreamer 插件集） | ✅ 当前构建 |
| 端侧 A/B 升级（RAUC） | bundle 生成/安装/切换/掉电回滚，15/15 演练通过 | ✅ QEMU 演练 |
| WPE 代码体积 | ~22 MB | 推演 |
| 系统空闲 RAM | 十几 MB | 冒烟验证量级 |
| 运行时驻留内存（WPE + Cog） | 百 MB 级（取决于页面复杂度） | 冒烟验证量级 |
| 本地交互响应 | 16–33 ms（1–2 帧） | 推演，待真机 |
| 云端指令下发 | < 200 ms（WebSocket 长连 + 边缘节点） | 推演，待真机 |
| 视频首帧（边缘缓存） | < 1 s | 推演，待真机 |

## 🖥️ 硬件支持

| 平台 | 状态 | 说明 |
|---|---|---|
| QEMU virt (aarch64) | ✅ 已验证 | 开发调试主力，virtio-gpu + virgl GPU 路径（WebGL2 已验证；通过 `SHU_QEMU_GL=0` 保留软渲染协议回归） |
| Raspberry Pi 4B（BCM2711 / v3d） | 🚧 镜像已产出 | `xuanji_rpi4_defconfig` → `sdcard.img`（FAT32 boot + 只读 ext4），v3d 硬加速，待真机烧录验收 |

**最优候选 Top 5**（完整 30 款评估见[硬件选型与适配评估](docs/hardware-compat.md)）：

| 排名 | 板卡 | 定位 | 状态 |
|---|---|---|---|
| 1 | Raspberry Pi 4B（4G） | 成本最低的树莓派，已验证基准机型 | ✅ 镜像产出 |
| 2 | Orange Pi Zero 3 2G（H618 / lima） | 成本地板，软渲染部署 | 📋 评估中 |
| 3 | Orange Pi 3B（RK3566 / panfrost） | ¥300 甜点档，DSI 直驱可行 | 📋 评估中 |
| 4 | Le Potato（S905X3 / panfrost） | 超低成本备用项 | 📋 评估中 |
| 5 | ODROID-N2+（S922X / panfrost） | 被动散热工业场景 | 📋 评估中 |

> 排名原则：树莓派仅保留成本最低的 Pi 4B（Pi 5 受内存涨价溢价暂不入榜）；Orange Pi 5（RK3588S）为性能/性价比最优的顺位递补项。

> 选型硬性前提：主线内核 + Mesa GPU 驱动（v3d/panfrost/panthor/lima）。跨平台由 `cog-supervisor` 依 `renderD*` 驱动自适应软/硬渲染。屏幕接入：成品 HDMI+USB 触摸屏各板即插即用；嵌入式 DSI 贴合屏仅 Pi 系/RK3566 可行，Orange Pi Zero 3 无 DSI 接口（详见[硬件选型](docs/hardware-compat.md#屏幕接入评估)）。

## 📚 文档

- [命名与定位](docs/naming.md) —— "璇玑"的出处、平台定位与命名分层
- [架构与实现方案](docs/architecture.md) —— 四层栈裁剪策略、量化预期、实时性保障、端侧闭环、端侧安全与生命周期基线
- [产品形态与场景](docs/product-scenarios.md) —— 产品形态适配、端边云协同、智能家居多终端落地场景
- [开发调试指南](docs/development.md) —— QEMU 全链路模拟器调试、三层开发策略
- [会话面协议](docs/session-surface-protocol.md) —— 端侧面板与璇玑枢的数据契约（v1，正式版前唯一协议）
- [阶段路线图](docs/roadmap.md) —— M1–M4 里程碑与验收标准
- [硬件选型与适配评估](docs/hardware-compat.md) —— 全量候选硬件对比（30 款，按售价排序）、厂商结论、移植工作量预估

## 🗺️ Roadmap

详见[阶段路线图](docs/roadmap.md)（M1 QEMU 点亮 → M2 端边云闭环 → M3 真机移植 → M4 多屏 Demo）。

- [x] M1：Buildroot defconfig（QEMU）+ WPE/Cog 全屏点亮（2026.08.2 构建通过，冒烟验证 OK）
- [x] M2：端边云最小闭环（壳页面 SPA + WebSocket + 乐观 UI；双 QEMU e2e 5/5；真机测量推迟至 M3）
- [x] AI 生成界面 G0–G2（真实模型页面生成闭环、三维工作台生成/修改、标准卡片组合——详见 docs/roadmap.md；G3 多屏/运行时加固待做）
- [ ] M3：真机移植（树莓派 4B 镜像已产出，待烧录验收；后续扩展 RK3566/RK3588）
- [ ] M4：璇玑枢 MVP + 多屏一态 Demo + OTA

## 🤝 贡献

欢迎 Issue 与 Pull Request。提交前请阅读[架构与实现方案](docs/architecture.md)了解设计哲学——本项目的核心纪律是**极简**：任何新增依赖都必须证明它不可或缺。

## 📄 License

[Apache License 2.0](LICENSE)

---

<div align="center">

**璇玑 · 以齐七政** —— 操作系统不再是一个通用平台，而是一个为渲染与播放专门合成的最小运行时。

</div>
