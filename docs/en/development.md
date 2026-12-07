# XuanJi OS Development and Debugging Guide

> Language: English translation of the [Chinese original](../development.md) — the Chinese docs under `docs/` are primary for local development.

Related docs: [Naming and Positioning](naming.md) · [Architecture and Implementation Plan](architecture.md) · [Product Form and Scenarios](product-scenarios.md)

## 🖥️ Full-Chain Debugging on an Emulator (QEMU)

Debugging the full chain on an emulator on your computer is feasible and should be the **primary development mode**: roughly 90% of the software chain can be closed-looped in QEMU; the hardware paths (VPU hardware decoding, DMABuf, touch) must be verified on real devices.

### QEMU Approach

Run QEMU to virtualize an aarch64 machine that boots the image produced by **the same Buildroot build flow**:

```
Buildroot (based on qemu_aarch64_virt_defconfig, adapted)
├── Kernel: virt machine + virtio-gpu driver (provides the DRM/KMS device /dev/dri)
├── WPE WebKit + wpebackend-fdo: windowless direct output handled by Cog's DRM platform (same as real device)
├── Cog, GStreamer plugin set (same as real device)
└── Read-only rootfs + tmpfs (same as real device)
```

```bash
qemu-system-aarch64 \
  -machine virt -cpu cortex-a57 -smp 4 -m 1024 \
  -device virtio-gpu-pci \
  -kernel Image -append "root=/dev/vda console=ttyAMA0" \
  -drive file=rootfs.ext4,format=raw \
  -netdev user,id=n0 -device virtio-net-pci,netdev=n0
```

**Key point: virtio-gpu is a DRM/KMS device inside the kernel**, so Cog's DRM platform (via wpebackend-fdo) direct-output backend, Cog's fullscreen behavior, the read-only image, the boot scripts and the network protocol stack — all run through the same code path as the real device, not "another simulated environment".

### Chains That Can Be Fully Debugged on the Emulator

| Chain | Fidelity | Notes |
|---|---|---|
| Buildroot image synthesis | ⭐⭐⭐⭐⭐ | Same defconfig logic; package selection, trimming and read-only mounting all verifiable |
| Boot flow (kernel → init → Cog fullscreen) | ⭐⭐⭐⭐⭐ | init scripts, boot sequencing and fallback paths fully real |
| Page rendering / JS / CSS animation / touch interaction | ⭐⭐⭐⭐⭐ | WebKit engine behavior identical to the real device (scrolling, zooming, composited-layer logic all present) |
| Device–edge–cloud protocol (WebSocket, incremental delivery, OTA, optimistic UI) | ⭐⭐⭐⭐⭐ | Network stack fully real; QEMU user-mode networking can reach edge services on the host directly |
| GStreamer pipeline topology, MP4/HLS playback logic | ⭐⭐⭐⭐ | Runs with software decoding (libav); pipeline and state machine behavior real |
| Web remote debugging | ⭐⭐⭐⭐⭐ | Cog enables the remote inspector; the host browser inspects on-device pages directly |

Remote-debugging dividend: once started with `WPE_WEBKIT_REMOTE_INSPECTOR_SERVER=0.0.0.0:9222`, a desktop browser gets the full DevTools (DOM, network, performance timeline) — identical experience on emulator and real device.

### Parts Only "Approximately" Verified

1. **GPU rendering path**: QEMU's virtio-gpu needs virgl for GL hardware acceleration; **virgl support is very weak on macOS hosts**, typically falling back to llvmpipe software rendering — pages render and logic is correct, but frame rate and GPU behavior do not represent the real device (Mali).
2. **No performance number is trustworthy**: rendering timings and memory curves in the emulator can only show trends and **must not be used as acceptance evidence for the latency budget** (the 16–33ms budget in the architecture doc must be measured on real devices).
3. **DMABuf zero-copy path**: virtio-gpu's buffer sharing and Mali + Rockchip MPP are entirely different things; this path **cannot be verified** on the emulator.

### Parts That Must Go Back to Real Devices

- **VPU hardware decoding + DMABuf zero-copy** (`gstreamer-gl` → MPP → GPU textures) — the lifeline of the audio/video chain
- DRM/KMS and the specific display driver (panel timing, atomic commit behavior)
- Touch IC report rate and finger-following feel
- Power, temperature, memory watermark over long runs
- Wi-Fi driver and weak-network behavior

### Dual-QEMU Full-Chain Acceptance (virgl by default)

`make e2e-shu` runs two real QEMU instances: registration / Session-Surface / shared counters / random routing / blank / wake / replay / grid checks, plus the Three.js engine artifact → PageView → drag interaction. **virgl is the default** because Three.js r170 only supports WebGL2 while pure software-rendered QEMU only has WebGL1.

- Devices: `virtio-gpu-gl-pci` (`edid=off`, `xres/yres` fixed to the baseline resolution), kernel parameter `xuanji.gl=virgl`;
- Display: each device gets an exclusive Xvfb (desktop-less hosts) or `egl-headless` (Linux with a DRM render node); the gtk backend paired with `matchbox-window-manager` goes fullscreen — without a WM, the GTK fullscreen request does not take effect and the guest picks 640×505;
- Screenshots: with a GL display, QEMU `screendump` has no surface; use `xwd → xwdtopnm → pnmdepth` to produce 8-bit PPM, then the existing grid comparison; pointer drag pulses still go through QMP `input-send-event`;
- Software rendering is still available: `SHU_QEMU_GL=0` (`virtio-gpu-pci` + `-display none -vnc` + QMP screenshots), for pure protocol regressions or low-spec CI, but it cannot validate WebGL2 pages.

| Env var | Default | Purpose |
|---|---|---|
| `SHU_QEMU_GL` | `1` | `1`=virgl (3D/WebGL2); `0`=software rendering (protocol regression only) |
| `SHU_GL_DISPLAY` | `auto` | `gtk,gl=on` / `egl-headless`; auto selects by host |
| `SHU_XVFB_SCREEN` | baseline resolution+24 | Self-managed Xvfb screen size; must match `e2e-baseline.json` |
| `SHU_QEMU_ACCEL` | `tcg` | Linux CI can set `kvm` (auto passthrough when the host has `/dev/kvm`) |
| `SHU_QEMU_SMP` | `4` | Under TCG, 2 vCPUs per instance is often faster than 4 (less contention) |
| `SHU_QEMU_MEMORY_MIB` | `1024` | Memory per instance |
| `SHU_THREE_ONLY` | `0` | `1`=single QEMU, runs only the Three.js prototype chain and takes screenshots |
| `SHU_PAGE_GEN_ONLY` | `0` | `1`=single QEMU, real-model page generation → artifact → PageView; offline demo needs `SHU_AGENT_REQUIRED=0` |
| `SHU_WORKBENCH_GEN` | `0` | `1`=single QEMU, scene-template workbench two rounds (generate → expand/anomaly edit) + pick/link/explode acceptance; `SHU_AGENT_REQUIRED=0` uses the deterministic offline spec |
| `SHU_AGENT_REQUIRED` | `1` | `0`=offline deterministic agent (page/workbench fixtures), no model calls |
| `SHU_SOAK_SECONDS` | `15` | Stability soak duration; set 0 for fast iteration |

The grid baseline is versioned tolerance (`scripts/e2e-baseline.json`), not a golden image: besides exact/sparse/low-amplitude AA, GL/Xvfb screenshots additionally allow **±1 LSB compositor jitter** (≤8192 px, Δ=1) and **glyph AA differences** (≤1024 px, Δ≤64, total ≤8192); larger-area or higher-amplitude differences are still rejected as content changes. The build image must include `xvfb`, `matchbox-window-manager`, `xwd`/`netpbm` and the QEMU GL modules.

Quick single-machine look (bypassing the dual-device protocol chain):

```bash
# Built-in Three.js holographic prototype
G0_PAGE=three G0_XVFB_SCREEN=1280x800x24 make g0-probe-qemu
# Artifacts: output/g0-probe/<timestamp>/screen.png, three-dragged.png

# Any external page (typical use: the model-generated page hosted after Shu Core POST /v1/artifacts)
G0_PAGE_URL=http://10.0.2.2:8000/artifacts/<id>/v<version> \
  G0_XVFB_SCREEN=1280x800x24 make g0-probe-qemu
# Artifacts: screen.png, dragged.png (the guest must be able to reach this URL)
```

G2 workbench reference page (single QEMU; `style=console|schematic`, `sel=<part>`, `explode=1`):

```bash
G0_PAGE=workbench G0_WORKBENCH_QUERY='style=schematic&sel=pylon-a&explode=1' \
  G0_XVFB_SCREEN=1280x800x24 make g0-probe-qemu
# Artifacts: screen.png, workbench-exploded.png, workbench-selected.png, workbench-dragged.png
# (With explode=1 in the query string it starts exploded, the button reads "collapse", and the artifact becomes workbench-collapsed.png)
```

The page implementation lives in `shu/src/xuanji_shu/web_runtime/threejs/scene_template.py` (trusted runtime + `scene_spec` validation) and `workbench.py` (reference page with a built-in default spec): central assembly, part picking/highlighting, exploded view, spatial annotations, particles, plus property/curve/timeline panels linked to selection; two visual organizations (holographic console / blueprint schematic); the page itself handles drag rotation and wheel/pinch zoom, and stays idle when at rest. Automation contract: keys `1-6` select parts, `E` toggles explode, `R` resets; g0 capture prefers QMP `send-key` (virtio-keyboard), falling back to the pointer when the keyboard is unavailable (click the bottom-right button to explode, click the canvas to pick).

G2 workbench closed loop (trusted scene template + data-driven `scene_spec`, see [Scene Template Contract](scene-templates.md)):

```bash
# Offline reproducible (no model needed; default spec + expand/anomaly variants)
SHU_WORKBENCH_GEN=1 SHU_AGENT_REQUIRED=0 make e2e-shu
# Real model (two rounds: generate workbench → expand/anomaly-edited version)
SHU_WORKBENCH_GEN=1 make e2e-shu
# Flow: request → scene_spec (default spec offline) → trusted template wrapper artifact → PageView
#       → pick/panel-link/explode toggle (page_markers diagnostic relay + pixel evidence) → drag
# Artifacts: two rounds of page artifacts (different hashes), selected/exploded/dragged screenshots,
#       qemu-1-wbgen-*/markers.txt (raw XUANJI_* markers)
```

`page_template.example_spec` provides a reference instance (the existing energy-core workbench); under similar requests the model will approximate its structure; different assemblies/layouts of the same scene class are rewritten by the model in the spec (part counts, geometry, positions, colors, panels, timeline), while the template runtime stays scene-agnostic.

Cross-scene regression of the same template (data-center ops diagnostics, deterministic fixture):

```bash
SHU_WORKBENCH_GEN=1 SHU_AGENT_REQUIRED=0 \
  SHU_WORKBENCH_SPEC_FILE="$PWD/shu/src/xuanji_shu/web_runtime/threejs/examples/industrial-ops.json" \
  SHU_WORKBENCH_REQUEST='生成一个机房运维诊断工作台页面…' make e2e-shu
# The fixture includes racks/UPS/precision cooling/cable trays/coolant lines/anomaly alerts; e2e verifies fullscreen rendering,
# part-projection picking, linked panels and explode toggling.
```

G1 real-generation closed loop (single QEMU, real model required by default; `SHU_AGENT_REQUIRED=0` for the offline demo):

```bash
SHU_PAGE_GEN_ONLY=1 make e2e-shu
# Flow: Button text request → input.event → model page_draft → POST /v1/artifacts
#       → Shu switches to PageView → guest loads and renders → drag screenshot
```

Note that `SHU_ARTIFACT_BASE_URL` must be an address reachable by the guest (e2e default `http://10.0.2.2:8000`); using `127.0.0.1` points PageView at the guest's own loopback.

### Generation Lab (No QEMU)

The full workbench lives in [Generation Lab](generation-lab.md): profile browsing, prompt lint, sandbox preview, run history and QEMU tasks; the "Spec Editor" allows visual `scene_spec` editing of default/example/draft specs with direct page output. By default it binds only to loopback, all `/api/*` requests require the Lab token embedded in the page, and generated pages render inside a sandboxed iframe without same-origin.

```bash
# Recommended entry point
uv run --project shu python scripts/prompt_lab.py --port 8080
# Or the console script after installation
uv run --project shu xuanji-lab --port 8080
```

`scripts/generate-page.py` is a lighter-weight one-shot generation entry point that goes through **the same generation chain as production** (same system prompt, engine artifact injection, `ArtifactPublisher`, real `/v1/artifacts` routing), but both the Shu artifact service and page rendering run locally on the host:

```bash
# Generate pages with a real model and open them in the default browser (host GPU rendering, second-level iteration)
uv run --project shu python scripts/generate-page.py \
    --request "生成一个三维能量核心分析工作台" --open

# prompt A/B: override the system prompt with a file, no code changes
uv run --project shu python scripts/generate-page.py \
    --request "..." --prompt-file /tmp/prompt-a.txt --open
```

The output JSON includes model latency, artifact references/integrity, HTML size, whether the locked engine is referenced, and the page file paths; the page URL looks like `http://127.0.0.1:8100/artifacts/page-.../v1`, and the `../threejs-engine/v1` inside the page is resolved by the same local Shu instance. Good for quickly iterating prompts during agent development; the WPE/PageView/touch chain is still accepted via `SHU_PAGE_GEN_ONLY` / `SHU_WORKBENCH_GEN`.

> The default prompt and manifest ship with the package in `shu/src/xuanji_shu/profiles/default/v1/` (`profile.json` + `system.md`); rendering uses literal placeholder substitution. Generation Lab already integrates a read-only `ProfileRegistry`, run history and provenance; `--prompt-file` is still implemented by overriding module constants. Externalizing templates/examples/constraints and multi-versioning remain to be implemented; see [Shu Reference Architecture §3.4.2](shu-deployment-reference.md#342-generation-config-generation-contract-and-page-artifact-lifecycle) for lifecycle boundaries.

Note: Docker Desktop has no GPU passthrough; virgl's host GL is llvmpipe — **protocol and visual correctness are trustworthy, performance numbers still do not represent the real device**.

### Dev Servers (Hot Reload + Debugging)

```bash
# Shu dev server (auto reload, DEBUG logging)
make shu-dev

# Agent Worker dev server
make agent-dev

# Or use uv directly
uv run --project shu xuanji-shu-dev
uv run --project shu xuanji-agent-dev
```

Dev-mode features:
- **Hot reload**: watches `shu/src` for file changes and restarts automatically
- **DEBUG logging**: `SHU_LOG_LEVEL=DEBUG` on by default
- **Runtime introspection**: `curl http://127.0.0.1:8000/debug/state` to view connection/device/artifact state
- **Metrics**: `curl http://127.0.0.1:8000/metrics` for Prometheus-format metrics

### VS Code Debugging

The repo ships with `.vscode/launch.json`, supporting the following debug configurations:

| Configuration | Description |
|------|------|
| **Shu: Dev Server (Reload)** | Start the Shu dev server with breakpoints and hot reload |
| **Shu: Production Mode** | Start in production mode to reproduce live issues |
| **Agent: Dev Worker** | Start the Agent Worker dev server |
| **Agent: Attach (debugpy)** | Attach to a running Agent process (requires `SHU_DEBUGPY=5678`) |
| **pytest: Current File** | Debug the currently open test file |
| **pytest: All Tests** | Run all tests (excluding real_model) |
| **Generation Lab** | Generation Lab: profile/lint/sandbox preview/run history/QEMU |

Remote debugging (Python process running inside Docker/QEMU):
```bash
# Set when starting the target process
SHU_DEBUGPY=5678 SHU_DEBUGPY_WAIT=1 uv run --project shu xuanji-agent

# In VS Code, select the "Agent: Attach (debugpy)" configuration to start debugging
```

### Environment Variable Quick Reference

| Variable | Default | Description |
|------|--------|------|
| `SHU_LOG_LEVEL` | `INFO` | Log level (DEBUG/INFO/WARNING/ERROR) |
| `SHU_LOG_FILE` | - | Log file path; enables rotation (10MB × 5) when set |
| `SHU_DEBUGPY` | - | debugpy listen port (e.g. `5678`) |
| `SHU_DEBUGPY_WAIT` | - | Set to `1` to wait for the debugger to attach before starting |
| `SHU_DB_VACUUM_INTERVAL_S` | `3600` | SQLite WAL checkpoint + VACUUM interval |
| `SHU_ARTIFACT_MAX_BYTES` | `524288000` | Artifact storage quota (500MB) |
| `SHU_ARTIFACT_CLEANUP_INTERVAL_S` | `600` | Artifact LRU cleanup interval |
| `SHU_ARTIFACT_PROTECTED_IDS` | `threejs-engine` | Artifact ids excluded from quota eviction (comma-separated); a locked engine referenced by a page must be retained |
| `XUANJI_GEN_PROFILE` | `default` (latest version) | Generation profile selection: `<id>` or `<id>:<version>`; missing or invalid fails worker startup |
| `XUANJI_PROVENANCE_LOG` | `xuanji-provenance.jsonl` | Generation provenance JSONL path (model and offline runs); explicitly disable with an empty string |

## 🧭 Three-Layer Debugging Strategy

```
Layer 1: Page/application development
  → Desktop browser + WebKitGTK MiniBrowser, fastest iteration
  → UI protocol, interactions and animations are all done at this layer

Layer 2: Full-chain system integration (QEMU)
  → Buildroot image + Cog + edge/cloud services (running on the host or LAN)
  → Verify boot, protocol, OTA, fallback and read-only image behavior

Layer 3: Real-device acceptance (RK3568 dev board)
  → Hardware decoding/DMABuf, performance budgets, touch, power, long-run stability
```

**Division of labor: exhaust logic correctness on the emulator, accept physical reality on real devices.** The frontend team and the system team can develop fully in parallel at layers 1 and 2 without fighting over the dev board — a side dividend of the "web page as desktop" architecture: iterating the UI protocol depends on no hardware.

### Emulator Debugging Conclusion

**Buildroot + QEMU + virtio-gpu lets the DRM/KMS direct-output WPE/Cog stack run on a computer through the same code path as the real device**; image synthesis, boot, rendering, interaction and network protocols can all be closed-loop debugged; but GPU acceleration, hardware-decoding zero-copy and all performance numbers are untrustworthy on the emulator — reserve a dedicated real-device acceptance phase to cover those three items.
