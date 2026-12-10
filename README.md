<div align="center">

# XuanJi

English | [简体中文](README.zh-CN.md)

**The pivot of many screens, aligning all devices**（原文：**众屏之枢，以齐万端**）

A multi-screen terminal system platform driven by agent-generated interfaces, spanning device–edge–cloud with trusted on-device rendering

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Buildroot](https://img.shields.io/badge/base-Buildroot-orange.svg)](https://buildroot.org/)
[![WPE WebKit](https://img.shields.io/badge/engine-WPE%20WebKit-green.svg)](https://wpewebkit.org/)
[![Platform](https://img.shields.io/badge/arch-aarch64-lightgrey.svg)](#hardware-support)

</div>

---

> From the *Book of Documents* ("Shun Dian"): "With the xuanji-yuheng in hand, the seven governors are brought into alignment."（原文：**"在璇玑玉衡，以齐七政。"**——《尚书·舜典》）
>
> XuanJi was the pivotal instrument of antiquity for observing the heavens and aligning the stars. The many screens are like stars; XuanJi is their pivot.

## ✨ What Is XuanJi

![Trusted shell boot idle screen](docs/images/boot-screen.jpg)

XuanJi's shape is a **multi-screen presentation system platform spanning device, edge, and cloud** — XuanJi OS on the device, XuanJi Shu at the edge, XuanJi Chen in the cloud, plus a generative-Web toolchain (Chen and the toolchain are still iterating; maturity noted per item):

- **XuanJi OS** — a single-purpose minimal operating system composed from scratch with Buildroot (rendering + audio/video + networking); WPE WebKit runs directly on DRM/KMS (smoke-tested in QEMU; the rpi4 image is produced, on-device acceptance pending)
- **XuanJi Shu** — the edge hub: session/surface state bus, versioned page-artifact hosting and delivery, action-permission brokering, offline fallback (dual-device e2e 5/5 connected)
- **XuanJi Chen** — cloud services: content and UI delivery, fleet management, AI inference access, OTA (currently a mock; production services to be built)
- **Generative Web toolchain** — model-generated pages/scenes land through a trusted pipeline: A2UI v1.0 declarative composition, data-only scene_spec + trusted Three.js scene templates, versioned artifact routing, and the Generation Lab (prompt tuning / lint / run archives); verified through G2 (real-model generation/modification closed loop), multi-screen and continuous runtime pending

**Core proposition: no desktop — the Web page is the desktop.** One screen plus a cloud-delivered Web application or a model-generated workbench is a complete product.

## 🎨 Showcase

Real captures from the **full QEMU pipeline** (rendered on-device by WPE WebKit), grouped by payload origin:

**① Official A2UI cases · rendered by the official renderer** — official v1.0 wire payloads are pushed verbatim into the vendored a2ui-project SDK renderer (full schema validation, zero degradation), without modifying official components:

| Official booking card (official eval payload) | Official gallery · coffee order | Official gallery · flight status |
|---|---|---|
| ![A2UI official booking card](docs/images/a2ui-sdk-booking.jpg) | ![A2UI gallery · coffee order card](docs/images/a2ui-sdk-coffee-order.jpg) | ![A2UI gallery · flight status card](docs/images/a2ui-sdk-flight-status.jpg) |

*The booking card is the official eval payload (Book Now completes an action uplink closed loop via a real touch); the coffee-order and flight-status cards are typical cases from the official homepage gallery (pure local Card/Row/Column/Divider/Button composition, no external image dependencies).*

**② Custom Scene3D · trusted template rendering** — the model emits scene_spec data only; rendering and interaction are entirely handled by trusted Three.js scene-template code (real-time WebGL on-device, not pixel streaming):

| 3D energy-core analysis workbench · assembled | 3D energy-core analysis workbench · exploded |
|---|---|
| ![3D energy-core analysis workbench · assembled](docs/images/energy-core-1.jpg) | ![3D energy-core analysis workbench · exploded](docs/images/energy-core-2.jpg) |

*Drag to rotate · wheel to zoom · part picking · exploded view: pointer events pass through the PageView sandbox and drive real WebGL re-rendering, with panels linked to 3D parts.*

**What it is not** (minimalism is a discipline, not a slogan):

- Not a general-purpose desktop or browser distribution — a single-purpose system; every layer unrelated to "presentation + playback" is cut
- Not an Agent framework — no long-term memory or multi-agent orchestration; generation implementations are replaceable and the hub consumes versioned artifacts only
- Not a video-streaming approach — 3D and interaction render locally via WebGL, not simulated with pixel streams
- Not unlimited hardware compatibility — only boards with a mainline kernel and Mesa GPU drivers

### Relationship with agents

**Today**: agents (models) do not run on the device — they are a replaceable generation implementation behind the hub. They produce three kinds of trusted payloads — `message` + A2UI surface, `page_draft` rich pages, and `scene_spec` scene data — which the hub validates against the catalog JSON Schema, hosts as versioned artifacts, and delivers. The device renders them in tiers: 2D A2UI content is rendered natively by the shell from preinstalled whitelisted catalog components — the model emits no on-device code at all; a `page_draft` rich page is model-generated HTML/JS that loads as a versioned artifact and executes inside the PageView sandbox (opaque origin); a `scene_spec` scene contains model-generated data only, with rendering and interaction handled by trusted Three.js scene-template code that likewise loads inside PageView. Business actions on every path go through the Action Broker permission gate. **The agent proposes, the platform disposes**: failing validation is rejected outright; the device always keeps a trusted shell fallback, and the screen stays usable even when the agent is unreachable.

**Near future (device–agent collaboration)**:

- **The device is the agent's eyes**: screen/surface state, touch intent, and the device real-time data feed serve as the agent's input context, from which it generates or updates the current presentation;
- **One session orchestrates many screens**: Session/Surface + `view_rev` keep multi-screen delivery, late arrivals, and reconnects from crossing streams;
- **The device is the agent's hands**: business actions are not executed directly — they go through the Action Broker's permission/confirmation/audit path, and the result returns to the agent for the next decision;
- **Collaboration is a generate–present–feedback loop, not moving the agent onto the device**: the device side stays a stateless minimal runtime; the agent's memory and tool ecosystem live in the cloud/edge.

- 🪶 **Minimal** —— No X11, no Wayland compositor, no desktop environment. WPE WebKit runs directly on top of DRM/KMS: WPE + Cog + a minimal set of GStreamer plugins, with a root filesystem image of only ~100 MB scale
- ⚡ **Pass-through** —— The rendering process directly holds the GPU and the display controller; frames go from rasterization to scanout with zero compositor forwarding; video is hard-decoded by the VPU and zero-copied via DMABuf straight into GPU textures
- 🔒 **Immutable** —— Read-only root filesystem + tmpfs; state resets to zero on every boot. Image changes (including engine security rolling updates) switch invisibly via A/B partitions, transparent to operations — ops cost decoupled from device count
- 🌐 **Cloud-native** —— UI as protocol: the interface is defined by Web pages delivered from cloud/edge; OTA canary rollout is just swapping the page version, and routine iteration never touches the terminal image
- 🧩 **Replicable** —— One image flashed onto every screen; the only difference between a living-room screen and a bedside screen is a single URL delivered from the cloud

## 🏛️ Architecture

```
XuanJi Platform
├── XuanJi OS    Device-side minimal system —— Buildroot + WPE WebKit + Cog
├── XuanJi Shu   Edge hub —— content caching, state bus, protocol conversion, offline fallback
└── XuanJi Chen  Cloud services —— UI delivery, fleet management, AI inference, OTA
```

The device-side software stack has four layers, from hardware up to protocol:

```
┌──────────────────────────────────────────────────────┐
│ Layer 3  Cog launcher (fullscreen Web container)     │  ← The Web page is the desktop
├──────────────────────────────────────────────────────┤
│ Layer 2  WPE WebKit (rendering + audio/video)        │  ← Skia → EGL/GLES, GStreamer media
├──────────────────────────────────────────────────────┤
│ Layer 1  DRM/KMS + EGL/GLES graphics foundation      │  ← No windowing system; rendering goes straight to the display controller
├──────────────────────────────────────────────────────┤
│ Layer 0  Buildroot kernel and minimal root filesystem │  ← Immutable read-only image; state resets on reboot
└──────────────────────────────────────────────────────┘
```

## 🎯 Use Cases

**Natural fit**: smart-home control panels · ad machines / digital signage · ordering / self-service kiosks · meeting-room booking screens / desk displays · in-vehicle entertainment screens

**Collaborative extensions**: multi-screen single-state (whole-home state sync) · scene linkage · door-access calls · cross-screen playback resume · thin clients for cloud desktops · AI conversation terminals · privacy-sensitive edge intelligence (healthcare / eldercare / factories)

**Not suitable for**: general-purpose tablets/phones · video-calling devices · heavy 3D gaming · data-intensive local devices (see [Product Form Factors & Scenarios](docs/en/product-scenarios.md#-product-form-fit-analysis))

## 🚀 Quick Start

> Current status: **M1–M2 device-edge-cloud closed loop connected; generative Web verified through G2** — full Buildroot 2026.08.2 build passes (WPE 2.50.5 / Cog 0.18.5 / Mesa 26.1.8 / wpebackend-fdo 1.16.1); QEMU smoke-test display verified (`make smoke`); the Raspberry Pi 4B target image can be produced (`make build-rpi4` → `sdcard.img`), on-device acceptance in progress; the full XuanJi Shu end-to-end pipeline (native discovery/boot → registration → cloud delivery / touch closed loop / replay / screen-off, 5/5) is connected (`make e2e-shu`, see docs/session-surface-protocol.md for the protocol); the generative Web route is verified through G2 (WebGL probe on virgl, real-model page generation and on-screen rendering, 3D workbench generation/modification closed loop, A2UI v1.0 2D composition; see docs/roadmap.md).

```bash
# Clone the repository
git clone https://github.com/<org>/xuanji.git && cd xuanji

# Generate the QEMU target configuration (clones the Buildroot 2026.08 series automatically)
make xuanji_qemu_aarch64_defconfig

# Build the image
make build

# Boot in QEMU (virtio-gpu provides DRM/KMS; WPE/Cog run through the same code path as on real hardware)
make run        # equivalent to ./scripts/run-qemu.sh
```

After the build completes, open `http://localhost:9222` in a host browser to debug on-device pages (the remote inspector is forwarded via hostfwd).

### One-Command Demo (browser experience)

The fastest way to see the full pipeline — type a request in the browser, watch the LLM generate an A2UI page and mirror it live. No Docker or QEMU required for the default form:

```bash
uv sync --locked --project shu
make demo          # browser-only form: Shu hub + agent + a stdlib virtual-device shim
```

Open `http://127.0.0.1:8000/demo`, type a request (e.g. "generate a coffee order card"), and the generated page artifact is served by the hub — rendered simultaneously by the viewer's iframe and (in device form) by the on-device PageView, both loading the exact same bytes.

![Coffee order card generated in the one-command demo](docs/images/xuanji-demo-coffee.jpg)

To run the real device form (starts a containerized QEMU device on the acceptance-validated GL/virgl path; requires Docker and, on first run, a full Buildroot build):

```bash
make demo-device   # = SHU_WITH_DEVICE=1 make demo
```

Notes:
- Generation requires real model credentials: put them in a root `.env` file (KEY=VALUE lines) or export them; without credentials the browse path works and generation shows the error page.
- The demo hub routes are gated behind `SHU_DEMO=1` and are never registered in production.
- `SHU_DB=<path>` keeps the demo database persistent across runs (default `output/demo/shu.db`); Ctrl-C tears everything down.

**Three-layer development & debugging strategy**:

| Layer | Environment | Coverage |
|---|---|---|
| 1. Page development | Desktop browser + WebKitGTK | UI protocol, interactions, animations |
| 2. Full-pipeline integration | QEMU + virtio-gpu | Image composition, boot, device-edge-cloud protocol, OTA |
| 3. On-device acceptance | Raspberry Pi 4B (later extended to RK3566/RK3588) | v3d hardware acceleration, performance budget, touch, power |

On-device pages support remote DevTools debugging: `WPE_WEBKIT_REMOTE_INSPECTOR_SERVER=0.0.0.0:9222`

## 📊 Quantitative Expectations

> ⚠️ All values below are **projected estimates**. The M1 build and QEMU smoke test have verified the image-size/memory magnitudes; everything else is subject to real-device measurement in M3 (see [Quantitative Expectations in the architecture doc](docs/en/architecture.md#-quantified-expectations)).

On a Cortex-A-class SoC (e.g. RK3568):

| Metric | Magnitude (projected) |
|---|---|
| Root filesystem image | ~100 MB scale |
| WPE code size | ~22 MB |
| Idle system RAM | 10–20 MB |
| Runtime resident memory (WPE + Cog) | ~100 MB scale (depends on page complexity) |
| Local interaction latency | 16–33 ms (1–2 frames) |
| Cloud command delivery | < 200 ms (persistent WebSocket + edge nodes) |
| Video first frame (edge cache) | < 1 s |

## 🖥️ Hardware Support

| Platform | Status | Notes |
|---|---|---|
| QEMU virt (aarch64) | ✅ Verified | Primary development/debugging target, virtio-gpu + virgl GPU path (WebGL2 verified; software rendering kept as protocol regression via `SHU_QEMU_GL=0`) |
| Raspberry Pi 4B (BCM2711 / v3d) | 🚧 Image produced | `xuanji_rpi4_defconfig` → `sdcard.img` (FAT32 boot + read-only ext4), v3d hardware acceleration, awaiting on-device flash acceptance |

**Top 5 candidates** (full 30-board evaluation in [Hardware Selection & Compatibility Assessment](docs/en/hardware-compat.md)):

| Rank | Board | Positioning | Status |
|---|---|---|---|
| 1 | Raspberry Pi 4B (4G) | The cheapest Raspberry Pi, verified baseline board | ✅ Image produced |
| 2 | Orange Pi Zero 3 2G (H618 / lima) | Cost floor, software-rendered deployment | 📋 Under evaluation |
| 3 | Orange Pi 3B (RK3566 / panfrost) | The ¥300 sweet spot, DSI direct-drive feasible | 📋 Under evaluation |
| 4 | Le Potato (S905X3 / panfrost) | Ultra-low-cost backup option | 📋 Under evaluation |
| 5 | ODROID-N2+ (S922X / panfrost) | Passive cooling for industrial scenarios | 📋 Under evaluation |

> Ranking principles: keep only the cheapest Pi 4B among Raspberry Pis (the Pi 5 is excluded for now due to the memory-price premium); Orange Pi 5 (RK3588S) is the first alternate as the best performance/performance-per-yuan option.

> Hard prerequisites for selection: mainline kernel + Mesa GPU drivers (v3d/panfrost/panthor/lima). Cross-platform soft/hard rendering adaptation is handled by `cog-supervisor` based on the `renderD*` driver. Screen hookup: off-the-shelf HDMI + USB touchscreens are plug-and-play on all boards; embedded DSI laminated panels are only feasible on the Pi series / RK3566 — the Orange Pi Zero 3 has no DSI interface (see [Hardware Selection](docs/en/hardware-compat.md#screen-access-assessment)).

## 📚 Documentation

- [Naming & Positioning](docs/en/naming.md) —— origin of the name "XuanJi", platform positioning, and naming hierarchy
- [Architecture & Implementation Plan](docs/en/architecture.md) —— four-layer stack tailoring strategy, quantitative expectations, real-time guarantees, device-side closed loop, device-side security and lifecycle baseline
- [Product Form Factors & Scenarios](docs/en/product-scenarios.md) —— product form-factor fit, device-edge-cloud collaboration, smart-home multi-terminal scenarios
- [Development & Debugging Guide](docs/en/development.md) —— QEMU full-pipeline emulator debugging, three-layer development strategy
- [Session Surface Protocol](docs/en/session-surface-protocol.md) —— data contract between the device-side panel and XuanJi Shu (v1, the sole protocol before the official release)
- [Milestone Roadmap](docs/en/roadmap.md) —— M1–M4 milestones and acceptance criteria
- [Hardware Selection & Compatibility Assessment](docs/en/hardware-compat.md) —— full candidate hardware comparison (30 boards, sorted by price), vendor conclusions, porting-effort estimates

## 🗺️ Roadmap

See the [Milestone Roadmap](docs/en/roadmap.md) (M1 QEMU display → M2 device-edge-cloud closed loop → M3 real-hardware porting → M4 multi-screen demo).

- [x] M1: Buildroot defconfig (QEMU) + WPE/Cog fullscreen display (2026.08.2 build passed, smoke test OK)
- [x] M2: Minimal device-edge-cloud closed loop (shell-page SPA + WebSocket + optimistic UI; dual-QEMU e2e 5/5; on-device measurement deferred to M3)
- [x] Generative Web G0–G2 (WebGL probe on virgl, real-model page generation closed loop, 3D workbench generation/modification, A2UI v1.0 2D composition — see docs/roadmap.md; G3 multi-screen/runtime hardening pending)
- [ ] M3: Real-hardware porting (Raspberry Pi 4B image produced, awaiting flash acceptance; later extended to RK3566/RK3588)
- [ ] M4: XuanJi Shu MVP + multi-screen single-state demo + OTA

## 🤝 Contributing

Issues and Pull Requests are welcome. Before submitting, please read the [Architecture & Implementation Plan](docs/en/architecture.md) to understand the design philosophy — the core discipline of this project is **minimalism**: every new dependency must prove itself indispensable.

## 📄 License

[Apache License 2.0](LICENSE)

---

<div align="center">

**XuanJi · Aligning the seven governors**（原文：**璇玑 · 以齐七政**） —— The operating system is no longer a general-purpose platform, but a minimal runtime purpose-built for rendering and playback.

</div>
