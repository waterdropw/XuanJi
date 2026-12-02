# 璇玑平台：阶段路线图

相关文档：[命名与定位](naming.md) · [架构与实现方案](architecture.md) · [产品形态与场景](product-scenarios.md) · [开发调试指南](development.md)

> 总原则：**先做"会走路的骨架"（walking skeleton）——用最小的完整链路穿透所有层，而不是先把某一层做厚。**

## 🎯 M1：QEMU 点亮（2–4 周）—— 最高优先级

**目标：QEMU 里启动 Buildroot 镜像，Cog 全屏渲染出一个页面。**

这是整个项目风险最高的环节（WPE 的 DRM 后端在 Buildroot 里能否顺利编出、virtio-gpu 上能否运行），必须最先验证。

- [ ] 选定 Buildroot LTS 版本，创建 `xuanji_qemu_aarch64_defconfig`
- [ ] 集成 WPE WebKit + Cog 的 DRM 直出（逐项落实[架构文档](architecture.md)里的裁剪开关）
- [ ] 集成 Cog + 最小 GStreamer 插件集（gst-plugins-base + libav + isomp4 + gl）
- [ ] 只读 rootfs + tmpfs 挂载、init 脚本拉起 Cog 全屏
- [x] Cog 崩溃恢复：supervisor 循环 + 连续失败降级本地壳页面（已实现于 `rootfs-overlay`，对应架构文档"运行时韧性"）
- [ ] CI：镜像自动构建 + QEMU 冒烟（启动到壳页面、inspector 可达）——"本阶段产出是可复现构建脚本 + CI"的落地项
- [ ] **验收标准**：QEMU 启动后 10 秒内全屏显示壳页面；`WPE_WEBKIT_REMOTE_INSPECTOR_SERVER`（仅 `/tmp/xuanji-debug` 存在时）可从宿主机浏览器打开 DevTools

本阶段的产出就是可复现的构建脚本 + CI，哪怕页面只是静态 "Hello 璇玑"。

## 🎯 M2：端边云最小闭环（3–4 周）

**目标：跑通一次完整的"云端下发 → 端侧渲染 → 触控交互 → 状态回传"。**

- [ ] 写一个最小的璇玑宸 mock（几十行代码的 HTTP + WebSocket 服务，跑在宿主机）
- [ ] 壳页面 SPA：常驻、WebSocket 长连、数据增量局部更新 DOM
- [ ] 实现一次乐观 UI 交互闭环（点击 → 本地立即反馈 → 异步回传 → 服务端确认）
- [ ] QEMU 用户态网络直连宿主机 mock 服务
- [ ] **验收标准**：对照[实时性结论](architecture.md#实时性结论)逐项测量——交互反馈 < 50ms、指令下发 < 200ms（模拟器里只验证逻辑和数量级，数字留待真机）

这个里程碑同时是"UI 协议"的第一次定义——壳页面与云端之间的数据格式，是平台最重要的接口资产，值得单独写一份协议文档。

## 🎯 M3：RK3568 真机移植（4–6 周）

**目标：同一份 defconfig 逻辑落到真机，验掉所有"模拟器不可信"项。**

- [ ] RK3568 内核/uboot 接入（**关键决策点**：主线内核 + 主线 DRM 驱动 vs Rockchip BSP 内核——硬解 MPP 目前基本绑定 BSP，建议 BSP 起步）
- [x] **镜像分区布局已定稿**（M3 开工前完成，M4 OTA 的地基）：

  ```
  GPT（含备份 GPT）
  ├── p1  boot      FAT32   128MiB   固件层：树莓派 BCM2711 firmware + uboot；
  │                                  RK3568 为 uboot/idbloader（GPT 前保留扇区）+ env
  ├── p2  rootfs-A  ext4-ro 1.5GiB   slot A（内核/DTB 放 slot 内 /boot，与 rootfs 同 bundle）
  ├── p3  rootfs-B  ext4-ro 1.5GiB   slot B（与 A 等大）
  └── p4  data      ext4-rw 余量       持久数据（壳页面状态、WebView 缓存、凭证）
  ```

  - **内核归属 slot**：内核与 rootfs 作为一个 bundle 整体升级（原子性关键）；boot 分区只放固件层（树莓派 firmware 升级频率极低，uboot 原生支持 ext4 load 从 active slot 取内核）
  - **RAUC + uboot env**：slot 切换 = 一条 env 变量；`boot_attempt` 计数超限自动回滚；不做独立 recovery 分区（A/B 回滚已覆盖，少维护一套镜像）
  - **slot 文件系统 ext4-ro 起步**：与分区布局解耦，M4 稳定后可切 squashfs（进而可叠加 dm-verity），不动分区表
  - **已拍板**：data 分区不加密（凭证存储加密留待后续按需评估）；bundle 密钥管理不作为阶段任务——开发期本地一次性自签证书（RAUC bundle 格式强制签名，属实现细节），量产密钥体系 M4 前再定
  - **QEMU 先行演练**（M3 开工前，✅ 已完成，`scripts/rauc-drill.sh` 全自动验收 15/15 PASS）：genimage 按此布局产镜像 → RAUC bundle 生成/安装/切换 → 重启进 slot B + mark-good 确认 → 掉电回滚演练 → data 分区挂载与 supervisor 持久化迁移。注意：RAUC uboot 后端 env 约定为 `BOOT_ORDER`（bootname 列表，如 "B A"）+ `BOOT_<bootname>_LEFT`（十六进制尝试计数），uboot BOOTCOMMAND 需按此实现切换/回滚（见 `buildroot-external/patches/uboot/`）
  - 尺寸依据：rootfs 内容 ~300MB，slot 1.5GiB = 5 倍余量；SD 卡 16GB / eMMC 8GB 均可容纳；slot 尺寸在 genimage 中集中为共享变量
- [ ] VPU 硬解 + `gstreamer-gl` + DMABuf 零拷贝链路调通（**本项目音视频命门**）
- [ ] 触控 IC 接入与报点率验证
- [ ] 硬件看门狗接入（无人值守形态的准入条件，对应架构文档"运行时韧性"）
- [ ] NTP/RTC 时间同步验证（TLS 证书校验与 fleet 管理的前提）
- [ ] **验收标准**：对照架构文档的量化表逐项实测——本地交互 16–33ms、视频首帧 < 1s、播放中交互不掉帧、驻留内存水位、7×24 长跑无泄漏性增长

## 🎯 M4：璇玑枢 MVP + 多屏 Demo（4–6 周）

**目标：两块屏（或屏 + QEMU）演示"多屏一态"，验证平台故事。**

- [ ] 璇玑枢 MVP：边缘状态总线（WebSocket 广播）+ 内容缓存
- [ ] 同一镜像双屏部署，URL 差异化路由（`/room/living` / `/room/bedroom`）
- [ ] 一屏操作、另一屏 < 100ms 同步的"多屏一态"演示
- [ ] OTA 通道（RAUC 或 swupdate）首次打通
- [ ] **验收标准**：这个 Demo 就是对外讲"璇玑 = 众屏之枢"的可演示证据

## ⚠️ 需要先拍板的三个决策

1. **Buildroot vs Rockchip SDK 的关系**：纯 Buildroot 主线对 RK3568 的 VPU/GPU 支持不完整，大概率要"Buildroot 为主干 + 吸收 BSP 内核/固件包"。这决定 M3 的工作量。
2. **WPE 版本策略**：跟 Buildroot 包里的版本，还是锁定上游最新 LTS 自己做包？前者省事，后者可控。**第一判据是"谁负责 WebKit CVE 安全响应"**——引擎直接解析远端内容，镜像低频安全滚动更新（A/B）是刚需而非选项（详见[架构文档安全基线](architecture.md#-端侧安全与生命周期基线)）。
3. **团队分工界面**：M2 之后前端（壳页面/UI 协议）与系统（镜像/驱动）可以完全并行——尽早确定接口人。

## 📌 如果只做一件事

**立即启动 M1。** 它周期最短、风险最高、且其产出（可构建的 defconfig）是后续一切的地基。M1 完成之前，所有场景讨论都还是纸面推演；M1 完成那天，项目就从"方案"变成了"系统"。
