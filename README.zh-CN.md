<div align="center">

# 璇玑 XuanJi

> [English](README.md) | 简体中文

**众屏之枢，以齐万端**

一个由智能体（Agent）生成界面驱动、端边云协同、端侧可信渲染的多屏终端系统平台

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

![可信壳页开机待机界面](docs/images/boot-screen.jpg)

璇玑（XuanJi）的形态是**端边云协同的多屏展示系统平台**（宸与生成工具链仍在迭代，成熟度见下方各条）：

- **璇玑OS** —— Buildroot 从零合成的单用途最小操作系统（渲染 + 音视频 + 网络），WPE WebKit 直跑 DRM/KMS（QEMU 冒烟点亮，rpi4 镜像已产出待真机验收）
- **璇玑枢** —— 边缘枢纽：Session/Surface 状态总线、版本化页面制品托管与下发、动作权限收口、离线兜底（双机 e2e 5/5 打通）
- **璇玑宸** —— 云端服务：内容与 UI 下发、设备管理、AI 推理接入、OTA（当前为 mock，生产服务待建）
- **生成式 Web 工具链** —— 模型生成的页面/场景经受信管道上屏：A2UI v1.0 声明式组合、数据型 scene_spec + 受信 Three.js 场景模板、版本化制品路由，Generation Lab（提示词调优 / lint / 运行档案）；验证至 G2（真实模型生成/修改闭环），多屏与持续运行待做

**核心命题：没有桌面，Web 页面就是桌面。** 一块屏 + 云端下发的 Web 应用或模型生成的工作台，就是一个完整产品。

## 🎨 效果展示

以下均为 **QEMU 全链路实拍**（端侧 WPE WebKit 渲染上屏），按载荷来源分组：

**① A2UI 官方案例 · 官方渲染器直渲** —— 官方 v1.0 wire 载荷逐字推入 vendored 的 a2ui-project 官方 SDK 渲染器（schema 全量校验、零降级），不改编官方组件：

| 官方订餐卡（官方 eval 载荷） | 官方画廊 · 咖啡点单卡 | 官方画廊 · 航班状态卡 |
|---|---|---|
| ![A2UI 官方订餐卡](docs/images/a2ui-sdk-booking.jpg) | ![A2UI 官方画廊 · 咖啡点单卡](docs/images/a2ui-sdk-coffee-order.jpg) | ![A2UI 官方画廊 · 航班状态卡](docs/images/a2ui-sdk-flight-status.jpg) |

*订餐卡来自官方 eval 标准载荷（Book Now 经真实触控完成动作上行闭环）；点单卡/航班卡取自官方首页画廊典型案例（Card/Row/Column/Divider/Button 纯本地组合，无外链图片依赖）。*

**② 项目自定义 Scene3D · 受信模板渲染** —— 模型只产出 scene_spec 数据，渲染与交互全部由受信 Three.js 场景模板代码完成（端侧 WebGL 实时渲染，非像素流）：

| 三维能量核心分析工作台 · 装配视图 | 三维能量核心分析工作台 · 爆炸视图 |
|---|---|
| ![三维能量核心分析工作台 · 装配视图](docs/images/energy-core-1.jpg) | ![三维能量核心分析工作台 · 爆炸视图](docs/images/energy-core-2.jpg) |

*拖动旋转 · 滚轮缩放 · 部件拾取 · 爆炸视图：指针事件穿透 PageView 沙箱驱动真实 WebGL 重绘，面板与三维部件联动。*

**不做什么**（极简是纪律，不是口号）：

- 不是通用桌面或浏览器发行版——单用途系统，砍掉一切与“展示 + 播放”无关的层
- 不是 Agent 框架——不引入长期记忆、多 Agent 编排；生成实现可替换，枢只消费版本化制品
- 不是视频流方案——三维与交互在端侧 WebGL 实时渲染，不用像素流模拟
- 不追求无限硬件兼容——只支持主线内核 + Mesa GPU 驱动的板卡

### 与 Agent 的关系

**当前**：Agent（模型）不在端侧运行，而是枢侧的一个可替换生成实现。它产出三类受信载荷——`message` + A2UI surface、`page_draft` 富页面、`scene_spec` 场景数据——枢做 catalog JSON Schema 校验、版本化托管后下发。端侧按载荷分级渲染：2D 的 A2UI 由壳页以预装白名单目录组件原生渲染，模型不产出任何端侧代码；`page_draft` 富页面是模型生成的完整 HTML/JS，经版本化制品加载后在 PageView 沙箱（opaque origin）内执行；`scene_spec` 场景中模型只产出数据，渲染/交互由受信 Three.js 场景模板代码完成，同样经制品在 PageView 内加载。所有路径的业务动作统一经 Action Broker 权限收口。**Agent 提议，平台裁决**：校验不过直接拒绝；端侧永远保留可信壳页兜底，Agent 不可达时屏幕照常可用。

**不久的将来（终端设备与 Agent 的协同）**：

- **设备是 Agent 的感知端**：屏幕/Surface 状态、触控意图、设备实时数据 feed 作为 Agent 的输入上下文，Agent 据此生成或更新当前画面；
- **一场会话编排多块屏**：Session/Surface + `view_rev` 保证多屏投递的切换、迟到与重连不串场；
- **设备是 Agent 的手**：业务动作不直接执行，经 Action Broker 的权限/确认/审计链路，结果回传 Agent 继续决策；
- **协同是“生成—展示—反馈”闭环，不是把 Agent 搬进设备**：端侧保持无状态最小运行时，Agent 的记忆与工具生态留在云/边。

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

> 当前状态：**M1–M2 端边云闭环已打通，生成式 Web 已验证至 G2**——Buildroot 2026.08.2 全量构建通过（WPE 2.50.5 / Cog 0.18.5 / Mesa 26.1.8 / wpebackend-fdo 1.16.1），QEMU 冒烟验证点亮（`make smoke`）；树莓派 4B 目标镜像可产出（`make build-rpi4` → `sdcard.img`），真机验收进行中；璇玑枢全链路 e2e（原生发现/启动 → 注册 → 云端下发/触控闭环/重放/灭屏，5/5）已打通（`make e2e-shu`，协议见 docs/session-surface-protocol.md）；生成式 Web 链路已验证至 G2（virgl 上的 WebGL 探测、真实模型页面生成与上屏、3D 工作台生成/修改闭环、A2UI v1.0 2D 组合；详见 docs/roadmap.md）。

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

打开 `http://127.0.0.1:8000/demo`，输入需求（例如“生成一张咖啡点单卡”），生成的页面制品由璇玑枢托管——浏览器 viewer 的 iframe 与（设备模式下的）端侧 PageView 同时渲染，加载完全相同的字节。

![一键 Demo 生成的咖啡点单卡](docs/images/xuanji-demo-coffee.jpg)

如需运行真实设备模式（启动基于容器的 QEMU 设备，使用已验收的 GL/virgl 路径；需要 Docker，首次运行需完成 Buildroot 全量构建）：

```bash
make demo-device   # 等价于 SHU_WITH_DEVICE=1 make demo
```

注意事项：
- 生成功能需要真实模型凭据：将其写入根目录 `.env` 文件（每行一个 KEY=VALUE）或导出为环境变量；未配置凭据时仍可浏览，生成时会显示错误页。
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

> ⚠️ 以下均为**推演值**，M1 构建与 QEMU 冒烟已验证镜像体积/内存量级，其余以 M3 真机实测为准（详见[架构文档量化预期](docs/architecture.md#-量化预期)）。

在 Cortex-A 级 SoC（如 RK3568）上：

| 指标 | 量级（推演） |
|---|---|
| 根文件系统镜像 | 百 MB 级 |
| WPE 代码体积 | ~22 MB |
| 系统空闲 RAM | 十几 MB |
| 运行时驻留内存（WPE + Cog） | 百 MB 级（取决于页面复杂度） |
| 本地交互响应 | 16–33 ms（1–2 帧） |
| 云端指令下发 | < 200 ms（WebSocket 长连 + 边缘节点） |
| 视频首帧（边缘缓存） | < 1 s |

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
- [x] 生成式 Web G0–G2（virgl 上的 WebGL 探测、真实模型页面生成闭环、3D 工作台生成/修改、A2UI v1.0 2D 组合——详见 docs/roadmap.md；G3 多屏/运行时加固待做）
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
