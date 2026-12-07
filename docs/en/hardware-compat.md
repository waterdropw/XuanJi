# Hardware Selection and Compatibility Assessment

> Language: English translation of the [Chinese original](../hardware-compat.md) — the Chinese docs under `docs/` are primary for local development.

> This table consolidates the full evaluation of candidate hardware for XuanJi OS. Hard prerequisites of the XuanJi software stack: **mainline Linux kernel + Buildroot, Mesa open-source GPU drivers (v3d / panfrost / panthor / lima), and WPE WebKit + Cog running with DRM/KMS direct output**. Platforms depending on proprietary GPU drivers or lacking a general-purpose GPU are downgraded/excluded outright.
>
> Price research date: **2026-12-01**. Items marked "live-checked" are real-time prices queried from AmeriDroid / Adafruit / Milk-V official sites and similar channels; items marked "reference" are market prices from domestic (CN) channels (official stores / JD / Taobao), not verified in real time. **The DRAM price-up cycle since late 2025 has put the entire SBC market at a premium; USD→CNY converted at ≈7.2**.

## Full Chip/Board Comparison Table (ascending by price)

| # | Board (vendor) | SoC / GPU / mainline driver | RAM | Price (2026-12) | Price source | XuanJi fit verdict |
|---|---|---|---|---|---|---|
| 1 | Milk-V Duo (Sophgo/CVITEK) | CV1800B / **no GPU** / software rendering | 64M | **$5 ≈ ¥36** | Official site, live-checked | ❌ Memory and compute cannot carry WPE |
| 2 | Luckfox Pico (Rockchip) | RV1103 / **no GPU** | 64-256M | ~¥50 | Reference | ❌ Same as above; sensor node (ULP) only |
| 3 | Milk-V Duo 256M (Sophgo) | CV1800B / **no GPU** | 256M | $9 ≈ ¥65 | Official site, live-checked | ❌ Same as above |
| 4 | Milk-V Duo S (Sophgo) | SG2002 (A53+C906) / **no GPU** | 512M | $10-15 ≈ ¥72-108 | Official site, live-checked | ❌ No GPU; RISC-V WPE is toy-grade only |
| 5 | TV boxes X96/HK1 etc. (Amlogic solutions) | S905X3 / Mali-G31 / panfrost | 2-4G | ¥100-200 | Reference | ❌ eMMC boot relies on hacks, no stable power/serial; cannot be productized |
| 6 | Orange Pi Zero 2W (Allwinner) | H618 / Mali-G31 / lima | 1G | ~¥129 | Reference | ⚠️ Too little memory; secondary-screen candidate for multi-screen deployments only |
| 7 | **Orange Pi Zero 3 2G (Allwinner)** | H618 / Mali-G31 / lima | 2G | ~¥149 | Reference | ✅ **Cost floor**: needs USB WiFi (AIC8800 has no mainline driver) + cooling |
| 8 | Milk-V Mars (Sophgo) | SG2002 / **no GPU** | 512M-1G | ~$30 ≈ ¥216 | Reference | ❌ Same as the CVITEK series |
| 9 | **Orange Pi 3B (Rockchip)** | RK3566 / Mali-G52 / panfrost | 4G | ¥249-399 | Reference | ✅ **¥300 sweet spot**: GPU ~3× the G31, first-class mainline support |
| 10 | Luckfox Omni3566 (Rockchip) | RK3566 / Mali-G52 / panfrost | 4G | ~¥300 | Reference | ✅ Same platform as Orange Pi 3B |
| 11 | Orange Pi Zero 3 4G (Allwinner) | H618 / Mali-G31 / lima | 4G | ~¥329 (¥239 before the price hike) | Reference | ✅ Roomier-memory variant, but after the price hike it reaches Orange Pi 3B territory |
| 12 | Le Potato (Amlogic / Libre Computers) | S905X3 / Mali-G31 / panfrost | 2-4G | $55-65 ≈ ¥400-470 | Channel reference | ⚠️ Usable but no WiFi/Bluetooth |
| 13 | Orange Pi 4 Pro (Allwinner) | T527 / Mali-G57 / panfrost (Valhall) | 4-8G | ¥499+ | Reference | ✅ Allwinner's new high-end contender, 8×A55 |
| 14 | Banana Pi BPI-M5 (Amlogic) | S905X3 / Mali-G31 / panfrost | 4G | ¥499-599 | Reference | ⚠️ Priced above comparable Rockchip boards |
| 15 | Radxa ROCK 4SE (Rockchip) | RK3399 / Mali-T860 / panfrost | 4G | **$73.95 ≈ ¥530** | AmeriDroid, live-checked | ⚠️ Older platform, mediocre value |
| 16 | ODROID-N2+ 2G (Hardkernel) | S922X / Mali-G52 / panfrost | 2G | **$94.95 ≈ ¥680** | AmeriDroid, live-checked | ⚠️ Fanless silent cooling, hard to source domestically |
| 17 | **Orange Pi 5 (Rockchip)** | RK3588S / Mali-G610 / panthor | 8G | From ¥749 | Reference | ✅ **Best performance-per-yuan flagship domestically**: GPU ~5× the Pi 5 |
| 18 | **Raspberry Pi 4B 4G (Raspberry Pi)** | BCM2711 / VideoCore Ⅵ / v3d | 4G | Market $110-130 ≈ ¥790-940 (MSRP $55) | Adafruit et al., live-checked | ✅ **Verified support** (`xuanji_rpi4_defconfig`, v3d hardware acceleration + sdcard.img) |
| 19 | Radxa ROCK 3B (Rockchip) | RK3568 / Mali-G52 / panfrost | 4G | **$111.95 ≈ ¥800** | AmeriDroid, live-checked | ✅ Industrial SKU, good mass-production stability |
| 20 | Orange Pi 5 Plus (Rockchip) | RK3588 / Mali-G610 / panthor | 8G | ~¥899 | Reference | ✅ Flagship with dual 2.5G NICs |
| 21 | Radxa ROCK 5B+ (Rockchip) | RK3588 / Mali-G610 / panthor | 8G | $129-160 ≈ ¥930-1150 (MSRP $129) | Channel reference | ✅ Best value (international channels) |
| 22 | Raspberry Pi 5 8G (Raspberry Pi) | BCM2712 / VideoCore Ⅶ / v3d | 8G | $130-184 ≈ ¥940-1330 (MSRP $80) | Adafruit / AmeriDroid, live-checked | ✅ Benchmark of the WPE ecosystem, 2-3× Pi 4 performance |
| 23 | **Raspberry Pi 5 4G (Raspberry Pi)** | BCM2712 / VideoCore Ⅶ / v3d | 4G | **$134.95 ≈ ¥970** (MSRP $60) | AmeriDroid, live-checked | ✅ **Performance sweet spot**: same v3d driver as the Pi 4, defconfig nearly a straight port |
| 24 | Radxa ROCK 4D 6G (Rockchip) | RK3588S / Mali-G610 / panthor | 6G | **$138.95 ≈ ¥1000** | AmeriDroid, live-checked | ✅ Lower-memory tier of the ROCK 5 series |
| 25 | ODROID-N2+ 4G (Hardkernel) | S922X / Mali-G52 / panfrost | 4G | **$167.95 ≈ ¥1210** | AmeriDroid, live-checked | ⚠️ Same as #16 |
| 26 | ODROID-M1S Kit (Hardkernel) | RK3568 / Mali-G52 / panfrost | 4G | **$179.95 ≈ ¥1300** (incl. case/power/eMMC) | AmeriDroid, live-checked | ✅ Out-of-the-box industrial kit; bare-board value is worse than ROCK 3B |
| 27 | Raspberry Pi 4B 8G (Raspberry Pi) | BCM2711 / VideoCore Ⅵ / v3d | 8G | **$190 ≈ ¥1370** | Adafruit, live-checked | ✅ Same as #18, currently heavily overpriced |
| 28 | NVIDIA Jetson Orin Nano Super | Orin / Ampere / proprietary + open-source KMS | 8G | **$249 ≈ ¥1790** | NVIDIA official MSRP | ⚠️ Performance ceiling, but the proprietary stack conflicts with the Buildroot/Mesa strategy |
| 29 | SE5-16 Sophgo AI box (BM1684X) | BM1684X / no general-purpose GPU | 16G | ¥3,000+ | Reference | ❌ TPU box, no mainline DRM |
| 30 | Milk-V Pioneer (Sophgo) | SG2042 RISC-V server | 128G | ¥8,000+ | Reference | ❌ Positioning mismatch |

## Vendor Conclusions at a Glance

- **Sophgo/CVITEK**: the whole lineup lacks a general-purpose GPU (their strength is TPU vision boxes); no suitable option for XuanJi scenarios.
- **Amlogic**: domestically dominated by the leftover TV-box market; not recommended for productization; only the Le Potato / ODROID series are worth evaluating.
- **Allwinner**: outstanding value; watch out for the H618's WiFi (AIC8800 has no mainline driver) and heat issues.
- **Rockchip**: the king of mainline adaptation (panfrost/panthor, MPP VPU hard decoding); the ¥300-¥900 tiers all have optimal solutions.
- **Raspberry Pi**: first-class citizen of the software stack, XuanJi has completed the porting verification; currently at a 60-150% premium due to the DRAM price hike — for bulk purchases, wait for prices to fall back or switch to Rockchip.

## Optimal Top 5 (cost / latency / performance / experience combined)

> Principles: keep only the cheapest Pi 4B among Raspberry Pis (the Pi 5 / 8G / 16G are heavily overpriced by the DRAM price hike and excluded for now).

| Rank | Board | Positioning | Status |
|---|---|---|---|
| 1 | Raspberry Pi 4B (4G) | The cheapest Raspberry Pi (MSRP $55), verified baseline board, zero migration cost | ✅ Supported by XuanJi (image produced, awaiting on-device acceptance) |
| 2 | Orange Pi Zero 3 (2G, Allwinner H618) | Cost floor (~¥149), multi-point deployment with software rendering; no DSI, HDMI + USB touchscreen form factor only | 📋 Under evaluation (natively supported by cog-supervisor's adaptive swrast) |
| 3 | Orange Pi 3B (RK3566, Rockchip) | ¥300 sweet spot, G52 is 3× the G31, DSI direct drive feasible | 📋 Under evaluation |
| 4 | Le Potato (S905X3, Libre Computers) | $55-65 ultra-low-cost backup option, mature panfrost | 📋 Under evaluation |
| 5 | ODROID-N2+ (4G, Hardkernel) | Fanless silent cooling, industrial embedding scenarios | 📋 Under evaluation |

> Note: the Orange Pi 5 (RK3588S) still has the best performance and value, but is left off the list for now; it is the first alternate when 4K hardware decoding / multi-screen single-state is needed.

## Screen Access Assessment

XuanJi uses DRM/KMS direct output; screen access comes in two routes:

- **HDMI**: EDID auto-negotiation; every board below is plug-and-play with the mainline kernel, zero effort.
- **MIPI-DSI / eDP direct-drive panels**: requires per-panel mainline driver + DTB + PWM backlight + touch I2C node — the bulk of the porting work.
- **Touch**: USB touchscreens (`libinput`/evdev) are plug-and-play; I2C touch (Goodix/FT5x06) needs a mainline driver + DTB.

| Board | HDMI | MIPI-DSI | Touch path | Verdict |
|---|---|---|---|---|
| Raspberry Pi 4B | 2× | ✅ Official 7″ panel mainline driver ready-made | USB / DSI touch | Least effort for embedded panels |
| Raspberry Pi 5 | 2× | ✅ Dual DSI + official touchscreen | USB / DSI touch | Same as above, stronger dual-screen capability |
| Orange Pi 5 (RK3588S) | ✅ | ⚠️ Mainline DSI panel bring-up is DIY | Mainly USB touch | Best for off-the-shelf HDMI screens; strongest multi-display (a plus for multi-screen single-state) |
| Orange Pi 3B (RK3566) | ✅ | ✅ dw-mipi-dsi mainline fairly mature | USB + I2C touch | Best DSI direct-drive feasibility in the ¥300 tier |
| Orange Pi Zero 3 (H618) | ✅ | ❌ No DSI interface | USB touch only | The only demerit: cannot direct-drive embedded touch panels |

**Impact on selection**:
- With **off-the-shelf HDMI capacitive touchscreens (with USB touch)** — the mainstream form factor for commercial signage/control panels — the Top 5 ranking is unchanged.
- For **embedded laminated panels (DSI direct drive)**: the Orange Pi Zero 3 is out, the Orange Pi 3B (RK3566) becomes the best in that tier, and the Raspberry Pi series (official panel) needs zero bring-up.
- For **multi-screen on a single board**: RK3588 is a significant plus.

## WebGL / WebGPU Capability

- **WebGL**: enabled by default in WPE 2.50.5 (translated to GLES via ANGLE); the defconfig already includes the EGL + GLES prerequisites and does not disable it explicitly. **Not covered by the M1 smoke test — pending verification** (M2 acceptance: probe page added to the `make smoke` screenshot check).
- **WebGPU**: **not supported and not planned short-term** — WPE 2.50's `ENABLE_WEBGPU` is off by default (no corresponding Kconfig in Buildroot); the Dawn backend depends on Vulkan (which would require pulling in the Mesa Vulkan stack), conflicting with the "minimal tailoring" discipline, and the upstream Linux platform is not yet stable.

| Board | WebGL1 | WebGL2 | Notes |
|---|---|---|---|
| Raspberry Pi 4B (v3d) | ✅ | ✅ Hardware | Real GPU path |
| Orange Pi Zero 3 (lima G31) | ⚠️ | ❌ Barely | **If the business includes WebGL, label it as "light-content only"** — this constraint is harder than the missing DSI |
| Orange Pi 3B (panfrost G52) | ✅ | ✅ Hardware | Best WebGL capability in its tier |
| Le Potato / ODROID-N2+ (G31/G52) | ✅ | ✅/⚠️ | panfrost capability scales with the GPU |
| QEMU (softpipe) | ⚠️ Software | ⚠️ Depends on ES3 support | Usable for demos, not interactively smooth |

## Porting Effort Estimate (relative to the verified RPi4 path)

- **Raspberry Pi 5**: same v3d driver; only the kernel/DTB need swapping, about 0.5-1 day.
- **RK3566/RK3588 series (Orange Pi 3B / 5)**: sunxi→rockchip defconfig + mainline u-boot + reused genimage layout, about 1-2 days; RK3588 requires confirming the firmware/microcode packages for panthor under the Buildroot 2026.08 kernel version.
- **Orange Pi Zero 3**: H618 defconfig + lima + AIC8800 out-of-tree WiFi package (or a USB WiFi solution, half a day), about 1-2 days.
- General: `cog-supervisor` adapts soft/hard rendering based on the `renderD*` driver — zero changes across platforms.
