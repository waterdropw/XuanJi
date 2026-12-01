# 硬件选型与适配评估

> 本表汇总璇玑OS 候选硬件的完整评估。璇玑软件栈的硬性前提：**主线 Linux 内核 + Buildroot、Mesa 开源 GPU 驱动（v3d / panfrost / panthor / lima）、WPE WebKit + Cog 运行于 DRM/KMS 直出**。依赖 GPU 私有驱动或无通用 GPU 的平台一律降级/排除。
>
> 价格调研时间：**2026-12-01**。标注「实查」的为 AmeriDroid / Adafruit / Milk-V 官网等渠道实时查询价；标注「参考」的为国内渠道（官方店/京东/淘宝）行情价，未实时核验。**2025 年底起的 DRAM 涨价周期使 SBC 全线溢价，USD→CNY 按 ≈7.2 折算**。

## 全量芯片/板卡对比表（按售价升序）

| # | 板卡（厂商） | SoC / GPU / 主线驱动 | RAM | 售价（2026-12） | 价格来源 | 璇玑适配判定 |
|---|---|---|---|---|---|---|
| 1 | Milk-V Duo（算能/CVITEK） | CV1800B / **无 GPU** / 软渲染 | 64M | **$5 ≈ ¥36** | 官网实查 | ❌ 内存与算力无法承载 WPE |
| 2 | Luckfox Pico（瑞芯微） | RV1103 / **无 GPU** | 64-256M | ~¥50 | 参考 | ❌ 同上，仅 ULP 传感节点 |
| 3 | Milk-V Duo 256M（算能） | CV1800B / **无 GPU** | 256M | $9 ≈ ¥65 | 官网实查 | ❌ 同上 |
| 4 | Milk-V Duo S（算能） | SG2002（A53+C906）/ **无 GPU** | 512M | $10-15 ≈ ¥72-108 | 官网实查 | ❌ 无 GPU，RISC-V WPE 仅玩具级 |
| 5 | TV 盒子 X96/HK1 等（Amlogic 方案） | S905X3 / Mali-G31 / panfrost | 2-4G | ¥100-200 | 参考 | ❌ eMMC 启动靠 hack、无稳定供电/串口，不能产品化 |
| 6 | Orange Pi Zero 2W（全志） | H618 / Mali-G31 / lima | 1G | ~¥129 | 参考 | ⚠️ 内存过小，仅多屏部署副屏候选 |
| 7 | **Orange Pi Zero 3 2G（全志）** | H618 / Mali-G31 / lima | 2G | ~¥149 | 参考 | ✅ **成本地板**：需配 USB WiFi（AIC8800 无主线驱动）+ 散热 |
| 8 | Milk-V Mars（算能） | SG2002 / **无 GPU** | 512M-1G | ~$30 ≈ ¥216 | 参考 | ❌ 同 CVITEK 系 |
| 9 | **Orange Pi 3B（瑞芯微）** | RK3566 / Mali-G52 / panfrost | 4G | ¥249-399 | 参考 | ✅ **¥300 甜点档**：GPU 为 G31 的 ~3 倍，主线支持一等 |
| 10 | Luckfox Omni3566（瑞芯微） | RK3566 / Mali-G52 / panfrost | 4G | ~¥300 | 参考 | ✅ 与 Orange Pi 3B 同源 |
| 11 | Orange Pi Zero 3 4G（全志） | H618 / Mali-G31 / lima | 4G | ~¥329（涨价前 ¥239） | 参考 | ✅ 内存充裕版，但涨价后触及 Orange Pi 3B 价位 |
| 12 | Le Potato（Amlogic/ Libre Computers） | S905X3 / Mali-G31 / panfrost | 2-4G | $55-65 ≈ ¥400-470 | 渠道参考 | ⚠️ 可用但无 WiFi/蓝牙 |
| 13 | Orange Pi 4 Pro（全志） | T527 / Mali-G57 / panfrost(Valhall) | 4-8G | ¥499+ | 参考 | ✅ 全志高端新秀，8×A55 |
| 14 | Banana Pi BPI-M5（Amlogic） | S905X3 / Mali-G31 / panfrost | 4G | ¥499-599 | 参考 | ⚠️ 价格高于同级瑞芯微 |
| 15 | Radxa ROCK 4SE（瑞芯微） | RK3399 / Mali-T860 / panfrost | 4G | **$73.95 ≈ ¥530** | AmeriDroid 实查 | ⚠️ 老平台，性价比一般 |
| 16 | ODROID-N2+ 2G（Hardkernel） | S922X / Mali-G52 / panfrost | 2G | **$94.95 ≈ ¥680** | AmeriDroid 实查 | ⚠️ 被动散热零噪音，国内采购难 |
| 17 | **Orange Pi 5（瑞芯微）** | RK3588S / Mali-G610 / panthor | 8G | ¥749 起 | 参考 | ✅ **国内旗舰性价比之王**：GPU 为 Pi5 的 ~5 倍 |
| 18 | **Raspberry Pi 4B 4G（树莓派）** | BCM2711 / VideoCore Ⅵ / v3d | 4G | 市价 $110-130 ≈ ¥790-940（MSRP $55） | Adafruit 等实查 | ✅ **已验证支持**（`xuanji_rpi4_defconfig`，v3d 硬加速 + sdcard.img） |
| 19 | Radxa ROCK 3B（瑞芯微） | RK3568 / Mali-G52 / panfrost | 4G | **$111.95 ≈ ¥800** | AmeriDroid 实查 | ✅ 工业 SKU，量产稳定性好 |
| 20 | Orange Pi 5 Plus（瑞芯微） | RK3588 / Mali-G610 / panthor | 8G | ~¥899 | 参考 | ✅ 双 2.5G 网口版旗舰 |
| 21 | Radxa ROCK 5B+（瑞芯微） | RK3588 / Mali-G610 / panthor | 8G | $129-160 ≈ ¥930-1150（MSRP $129） | 渠道参考 | ✅ 性价比之王（国际渠道） |
| 22 | Raspberry Pi 5 8G（树莓派） | BCM2712 / VideoCore Ⅶ / v3d | 8G | $130-184 ≈ ¥940-1330（MSRP $80） | Adafruit / AmeriDroid 实查 | ✅ WPE 生态标杆，2-3× Pi4 性能 |
| 23 | **Raspberry Pi 5 4G（树莓派）** | BCM2712 / VideoCore Ⅶ / v3d | 4G | **$134.95 ≈ ¥970**（MSRP $60） | AmeriDroid 实查 | ✅ **性能甜点**：与 Pi4 同 v3d 驱动，defconfig 近乎平移 |
| 24 | Radxa ROCK 4D 6G（瑞芯微） | RK3588S / Mali-G610 / panthor | 6G | **$138.95 ≈ ¥1000** | AmeriDroid 实查 | ✅ ROCK 5 系小内存档 |
| 25 | ODROID-N2+ 4G（Hardkernel） | S922X / Mali-G52 / panfrost | 4G | **$167.95 ≈ ¥1210** | AmeriDroid 实查 | ⚠️ 同 #16 |
| 26 | ODROID-M1S Kit（Hardkernel） | RK3568 / Mali-G52 / panfrost | 4G | **$179.95 ≈ ¥1300**（含壳/电源/eMMC） | AmeriDroid 实查 | ✅ 开箱即用工业套件，裸板性价比不如 ROCK 3B |
| 27 | Raspberry Pi 4B 8G（树莓派） | BCM2711 / VideoCore Ⅵ / v3d | 8G | **$190 ≈ ¥1370** | Adafruit 实查 | ✅ 同 #18，当前溢价严重 |
| 28 | NVIDIA Jetson Orin Nano Super | Orin / Ampere / 私有+开源 KMS | 8G | **$249 ≈ ¥1790** | NVIDIA 官方 MSRP | ⚠️ 性能天花板但私有栈与 Buildroot/Mesa 策略相悖 |
| 29 | SE5-16 算能 AI 盒子（BM1684X） | BM1684X / 无通用 GPU | 16G | ¥3,000+ | 参考 | ❌ TPU 盒子，无主线 DRM |
| 30 | Milk-V Pioneer（算能） | SG2042 RISC-V 服务器 | 128G | ¥8,000+ | 参考 | ❌ 定位不符 |

## 厂商结论速览

- **算能 Sophgo/CVITEK**：全线缺通用 GPU（强项是 TPU 视觉盒子），璇玑场景无合适选项。
- **Amlogic**：国内以 TV 盒子残片市场为主，产品化不推荐；仅 Le Potato / ODROID 系可评估。
- **全志 Allwinner**：性价比突出；注意 H618 的 WiFi（AIC8800 无主线驱动）与发热问题。
- **瑞芯微 Rockchip**：主线适配之王（panfrost/panthor、MPP VPU 硬解），¥300-¥900 档全都有最优解。
- **树莓派**：软件栈一等公民、璇玑已完成移植验证；当前受 DRAM 涨价溢价 60-150%，批量采购建议等价格回落或转向瑞芯微。

## 最优 Top 5（综合成本/延迟/性能/体验）

> 原则：树莓派系仅保留成本最低的 Pi 4B（Pi 5/8G/16G 受 DRAM 涨价溢价严重，暂不入榜）；国产占两席；其余席位给国际低成本/工业档，保持供应链多样性。

| 排名 | 板卡 | 阵营 | 定位 | 状态 |
|---|---|---|---|---|
| 1 | Raspberry Pi 4B（4G） | 国际 | 成本最低的树莓派（MSRP $55），已验证基准机型，零迁移成本 | ✅ 璇玑已支持（镜像产出，待真机验收） |
| 2 | Orange Pi Zero 3（2G） | 国产（全志 H618） | 成本地板（~¥149），软渲染多点位部署；无 DSI，仅 HDMI+USB 触摸屏形态 | 📋 评估中（cog-supervisor 自适应 swrast 天然支持） |
| 3 | Orange Pi 3B（RK3566） | 国产（瑞芯微） | ¥300 甜点档，G52 性能 3× G31，DSI 直驱可行 | 📋 评估中 |
| 4 | Le Potato（S905X3） | 国际（Libre Computers） | $55-65 超低成本备用项，panfrost 成熟 | 📋 评估中 |
| 5 | ODROID-N2+（4G） | 国际（Hardkernel） | 被动散热零噪音，工业 embedding 场景 | 📋 评估中 |

> 备注：Orange Pi 5（RK3588S）性能与性价比仍最优，但按「国产两席」原则暂列榜外；需要 4K 硬解/多屏一态时优先顺位递补。

## 屏幕接入评估

璇玑为 DRM/KMS 直出，屏幕接入分两路：

- **HDMI**：EDID 自动协商，下表所有板卡主线内核即插即用，零工作量。
- **MIPI-DSI / eDP 直驱面板**：需 per-panel 主线驱动 + DTB + PWM 背光 + 触摸 I2C 节点，是移植工作量大头。
- **触控**：USB 触摸屏（`libinput`/evdev）即插即用；I2C 触摸（Goodix/FT5x06）需主线驱动 + DTB。

| 板卡 | HDMI | MIPI-DSI | 触控路径 | 判定 |
|---|---|---|---|---|
| Raspberry Pi 4B | 2× | ✅ 官方 7″ 屏主线驱动现成 | USB / DSI 触摸 | 嵌入式面板最省力 |
| Raspberry Pi 5 | 2× | ✅ 双 DSI + 官方触摸屏 | USB / DSI 触摸 | 同上，双屏能力更强 |
| Orange Pi 5（RK3588S） | ✅ | ⚠️ 主线 DSI 面板 bring-up 需自做 | USB 触摸为主 | HDMI 成品屏最优；多路显示最强（多屏一态加分） |
| Orange Pi 3B（RK3566） | ✅ | ✅ dw-mipi-dsi 主线较成熟 | USB + I2C 触摸 | ¥300 档 DSI 直驱可行性最好 |
| Orange Pi Zero 3（H618） | ✅ | ❌ 无 DSI 接口 | 仅 USB 触摸 | 唯一降分项：不能直驱嵌入式触控面板 |

**对选型的影响**：
- 用**成品 HDMI 电容屏（带 USB 触摸）**——商用标牌/中控主流形态——Top 5 排名不变。
- 做**嵌入式贴合屏（DSI 直驱）**：Orange Pi Zero 3 出局，Orange Pi 3B（RK3566）升为该档最优，树莓派系（官方屏）零 bring-up。
- 单板带**多屏**场景：RK3588 显著加分。

## WebGL / WebGPU 能力

- **WebGL**：WPE 2.50.5 默认启用（经 ANGLE 转译到 GLES），defconfig 已含 EGL + GLES 前提，未显式关闭。**M1 冒烟未覆盖，属待验证项**（M2 验收：探测页纳入 `make smoke` 截屏判定）。
- **WebGPU**：**不支持且短期不引入**——WPE 2.50 的 `ENABLE_WEBGPU` 默认关闭（Buildroot 无对应 Kconfig），Dawn 后端依赖 Vulkan（需引入 Mesa Vulkan 栈），与「极简裁剪」纪律冲突，且上游 Linux 平台未稳定。

| 板卡 | WebGL1 | WebGL2 | 备注 |
|---|---|---|---|
| Raspberry Pi 4B（v3d） | ✅ | ✅ 硬件 | 真 GPU 路径 |
| Orange Pi Zero 3（lima G31） | ⚠️ | ❌ 勉强 | **业务含 WebGL 时按「轻内容专用」标注**，此限制比无 DSI 更硬 |
| Orange Pi 3B（panfrost G52） | ✅ | ✅ 硬件 | 该档位 WebGL 能力最好 |
| Le Potato / ODROID-N2+（G31/G52） | ✅ | ✅/⚠️ | panfrost 能力随 GPU 递增 |
| QEMU（softpipe） | ⚠️ 软件 | ⚠️ 视 ES3 支持 | 演示可用，非交互流畅 |

## 移植工作量预估（相对已验证的 RPi4 路径）

- **树莓派 5**：v3d 驱动相同，换内核/DTB 即可，约 0.5-1 天。
- **RK3566/RK3588 系（Orange Pi 3B / 5）**：sunxi→rockchip defconfig + mainline u-boot + genimage 结构复用，约 1-2 天；RK3588 需确认 panthor 在 Buildroot 2026.08 内核版本下的固件/微码包。
- **Orange Pi Zero 3**：H618 defconfig + lima + AIC8800 out-of-tree WiFi package（或 USB WiFi 方案，半天），约 1-2 天。
- 通用：`cog-supervisor` 依据 `renderD*` 驱动自适应软/硬渲染，跨平台零改动。
