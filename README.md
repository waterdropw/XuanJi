<div align="center">

# 璇玑 XuanJi

**众屏之枢，以齐万端**

一个为 Web 渲染与音视频播放专门合成的轻终端平台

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

璇玑（XuanJi）是一个**轻终端平台**：用 Buildroot 从零合成一个只包含"渲染 + 音视频 + 网络"的单用途最小操作系统（璇玑OS），配合边缘枢纽（璇玑枢）与云端服务（璇玑宸），让一块屏 + 一个云端下发的 Web 应用，就是一个完整的产品。

**核心命题：没有桌面，Web 页面就是桌面。**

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

> M1 骨架已就绪（BR2_EXTERNAL 外部树 + defconfig + QEMU 启动脚本），尚未完成首次构建验证。

```bash
# 克隆仓库
git clone https://github.com/<org>/xuanji.git && cd xuanji

# 生成 QEMU 目标配置（自动克隆 Buildroot 2025.02 LTS）
make xuanji_qemu_aarch64_defconfig

# 构建镜像
make build

# 在 QEMU 中启动（virtio-gpu 提供 DRM/KMS，WPE/Cog 按真机同一代码路径运行）
make run        # 等价于 ./scripts/run-qemu.sh
```

构建完成后，宿主机浏览器打开 `http://localhost:9222` 即可调试端上页面（远程 inspector 已通过 hostfwd 映射）。

**开发调试三层策略**：

| 层 | 环境 | 覆盖内容 |
|---|---|---|
| 1. 页面开发 | 桌面浏览器 + WebKitGTK | UI 协议、交互、动画 |
| 2. 全链路联调 | QEMU + virtio-gpu | 镜像合成、启动、端边云协议、OTA |
| 3. 真机验收 | RK3568 开发板 | VPU 硬解/DMABuf、性能预算、触控、功耗 |

端上页面支持远程 DevTools 调试：`WPE_WEBKIT_REMOTE_INSPECTOR_SERVER=0.0.0.0:9222`

## 📊 量化预期

> ⚠️ 以下均为**推演值**，以 M1 首次构建与 M3 真机实测为准（详见[架构文档量化预期](docs/architecture.md#-量化预期)）。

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
| QEMU virt (aarch64) | 🚧 规划中 | 开发调试主力，virtio-gpu 提供 DRM/KMS |
| Rockchip RK3568 | 🚧 规划中 | 主力真机目标，Mali GPU + MPP VPU 硬解 |
| 其他 Cortex-A SoC | 📋 评估中 | 需 DRM/KMS 显示驱动 + VPU 解码支持 |

## 📚 文档

- [命名与定位](docs/naming.md) —— "璇玑"的出处、平台定位与命名分层
- [架构与实现方案](docs/architecture.md) —— 四层栈裁剪策略、量化预期、实时性保障、端侧闭环、端侧安全与生命周期基线
- [产品形态与场景](docs/product-scenarios.md) —— 产品形态适配、端边云协同、智能家居多终端落地场景
- [开发调试指南](docs/development.md) —— QEMU 全链路模拟器调试、三层开发策略
- [阶段路线图](docs/roadmap.md) —— M1–M4 里程碑、验收标准、待拍板决策

## 🗺️ Roadmap

详见[阶段路线图](docs/roadmap.md)（M1 QEMU 点亮 → M2 端边云闭环 → M3 真机移植 → M4 多屏 Demo）。

- [ ] M1：Buildroot defconfig（QEMU）+ WPE/Cog 全屏点亮
- [ ] M2：端边云最小闭环（壳页面 + WebSocket + 乐观 UI）
- [ ] M3：RK3568 真机移植（硬解/DMABuf、触控、性能验收）
- [ ] M4：璇玑枢 MVP + 多屏一态 Demo + OTA

## 🤝 贡献

欢迎 Issue 与 Pull Request。提交前请阅读[架构与实现方案](docs/architecture.md)了解设计哲学——本项目的核心纪律是**极简**：任何新增依赖都必须证明它不可或缺。

## 📄 License

[Apache License 2.0](LICENSE)

---

<div align="center">

**璇玑 · 以齐七政** —— 操作系统不再是一个通用平台，而是一个为渲染与播放专门合成的最小运行时。

</div>
