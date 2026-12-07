# XuanJi OS Memory Model and Baseline Optimization

> Purpose: unify the criteria for hardware memory tiers, software trimming, and on-device acceptance, providing a reference for future 1G/2G/4G configuration decisions.
>
> Status: compiled 2026-12-02. This document is a selection and optimization guide, not a measurement report. Except for build results explicitly cited, all memory magnitudes and optimization gains must be validated on the target board, with the production pages and real media loads.

Related docs: [Architecture and implementation plan](architecture.md) · [Hardware selection and compatibility assessment](hardware-compat.md) · [Development and debugging guide](development.md) · [Phase roadmap](roadmap.md)

## 1. Summary of Conclusions

1. **2G can be a candidate for the production standard tier; 4G is not a uniform admission gate.** Whether 2G suffices depends on worst-case concurrent load, peak headroom, and long-term memory behavior — not on rootfs size or the "WPE is a browser" label.
2. **4G is a high-headroom configuration.** It has clear value only for complex pages, multi-screen, high resolution, more media buffers, or larger headroom for cloud content upgrades.
3. **1G can explore a light-content SKU, but does not yet commit to a full WebGL2 + video experience.** It should be treated as a separate product tier, not the default configuration of the full system.
4. **Memory cannot compensate for GPU/driver capability gaps.** Selection should first satisfy mainline Mesa, DRM/KMS, WebGL2, and display interface requirements, and only then compare 2G/4G cost on qualified platforms.
5. **The current optimization order: measure and attribute first, then converge the static baseline, then govern runtime load, and finally fix the tier with long-run acceptance.** Do not start by swapping libc, applying global `-Os`, or simply adding memory.

## 2. Unified Memory Attribution Model

Peak memory can be roughly expressed as:

```text
Peak RAM =
  framework baseline residency
+ page and JS dynamic allocations
+ graphics/video buffers
+ tmpfs and caches
+ kernel and driver usage
+ safety margin
```

Four layers must be distinguished at the same time:

| Layer | Determinants | Typical contents | Main optimization directions |
|---|---|---|---|
| Static framework baseline | Fixed costs present before a blank page starts | Kernel, base services, WPE/Cog, Mesa, fonts, driver initialization | Board kernel, single GPU driver, resident-service convergence, build configuration |
| Runtime load | Current page and media content | DOM, JS heap, decoded images, Canvas, WebGL textures, video frames | Page budgets, resource lifecycle, resolution and buffer counts |
| Runtime policy | How the framework allocates and reclaims resources | WebKit caches, GStreamer queues, DMABuf, tmpfs, memory-pressure handling | Cache limits, zero-copy, cgroups, degradation and recovery |
| Time dimension | Whether memory keeps climbing over runtime | JS/DOM leaks, unreleased textures, unbounded caches, heap fragmentation | Route loops, long runs, post-peak fall-back checks |

Core judgment:

> **The static framework determines the memory floor and the allocation mechanisms; page/media load determines the runtime increment; cache and lifecycle management determine whether the peak can fall back.**

## 3. Flash, RAM, and Graphics Memory Must Not Be Conflated

| Item | Mainly occupies | Judgment criterion |
|---|---|---|
| rootfs / SquashFS | Flash | A 300MB image does not mean 300MB RAM after boot; compressed filesystems mainly save storage |
| Non-running GDB, CLI tools | Flash | Removing them reduces image size and attack surface, usually not runtime RAM |
| Unloaded kernel modules, media plugins | Flash | They form an explicit runtime cost only once loaded and initialized |
| WPE/Mesa dynamic libraries | Flash + file pages resident on demand | Demand-paged; unexecuted code is not necessarily resident; file pages are usually reclaimable under pressure |
| JS heap, anonymous memory, private dirty pages | RAM | Usually not directly reclaimable like file pages; the focus of baseline and peak optimization |
| Compressed images | Flash/network + RAM after decode | A 200KB image decodes to about 8.3MB at 1920×1080 RGBA |
| WebKit caches and logs in `/tmp` | RAM (tmpfs) | "Writing a disk cache" that targets tmpfs actually consumes memory |
| WebGL, DRM/GEM, VPU buffers | System RAM/CMA/driver accounting | Not necessarily fully reflected in the WPE process RSS |

Most target ARM SoCs use a unified memory architecture; the GPU/VPU has no separate large dedicated VRAM. Therefore memory attribution must not look only at the Cog/WPE process; it must also cover the kernel, CMA, and graphics driver accounting.

A read-only rootfs also does not automatically solve memory problems: it mainly provides immutability and recoverability; it does not bound JS heap, tmpfs, or GPU buffer growth.

## 4. Correct Positioning of Memory Tiers

| Tier | Positioning | Preconditions for use |
|---|---|---|
| 1G | Light-content SKU exploration tier | Explicitly limited pages, WebGL, resolution, and media capabilities; separate acceptance; never a full-system commitment |
| 2G | Standard production candidate tier | Production pages controlled, video/graphics buffers controlled, passes worst-case concurrency and 7×24-hour acceptance |
| 4G | High-headroom configuration tier | Complex pages, multi-screen, high resolution, more media buffers, or larger headroom for content upgrades |

Configuration decisions should not look only at free memory at boot; they should answer three questions:

1. Under the worst agreed load, does OOM, allocation failure, or noticeable interaction degradation occur?
2. After long runtime, does memory settle into a stable plateau instead of climbing continuously?
3. After the peak, is the headroom defined by the product still preserved to absorb future cloud UI iterations?

Headroom thresholds should be frozen only after real measurement data exists; do not invent a fixed MB number when target-board data is unavailable.

## 5. Measurement Method: Segment First, Then Attribute

### 5.1 Four-Segment Baseline

On the same target board, same kernel, and same build configuration, measure in sequence:

| Stage | Load | Attribution purpose |
|---|---|---|
| A | Kernel and base services, Cog not started | Base OS, resident services, and driver costs |
| B | Cog + blank page | WPE/Cog, Mesa, fonts, and base graphics allocations |
| C | Local XuanJi shell page | The fixed increment of the shell page |
| D | Cloud production entry page | Business page, images, JS/DOM, and network content increments |

The deltas A→B, B→C, and C→D guide optimization better than a single total RSS.

### 5.2 Metrics to Watch

- System: `MemAvailable`, anonymous memory, Slab/`SUnreclaim`, page tables, CMA, tmpfs.
- Process: PSS, `Anonymous`, `Private_Dirty` from `/proc/<pid>/smaps_rollup`, avoiding double-counting shared libraries.
- Graphics/media: count buffers via DRM/GEM, VPU, and driver interfaces in the debug image; do not treat process RSS as total usage.
- Time series: record separately at cold start, warm-up, heaviest load, load end, after route loops, and at the end of long runs.

Debug tools enter debug images only; production images keep a separate configuration so measurement tools themselves do not change the baseline.

## 6. Static Framework Baseline Optimization

### 6.1 P0: Separate Debug and Production Configurations

The current rpi4 configuration still includes GDB (`buildroot-external/configs/xuanji_rpi4_defconfig`), and the supervisor keeps the inspector debug entry (`buildroot-external/board/xuanji/common/cog-supervisor`). The production configuration should:

- Remove GDB, debuggers, test tools, and unused command-line tools.
- Not enable remote inspector, WebDriver, or other non-production entries; anything trimmable at build time should not rely on runtime switches alone.
- Strip target binaries; clean up symbols, docs, and unused locales.
- Keep only the resident services the product actually needs.

Benefit boundary: removing non-running tools mainly saves Flash; reducing resident processes and initialization components is what directly lowers the RAM baseline.

### 6.2 P1: Converge from the Generic arm64 Kernel to a Board Kernel

The rpi4 currently uses the mainline arm64 default configuration plus board fragments — fine for bring-up, but it should keep converging:

- Keep only the buses, storage, network, DRM/KMS, GPU, VPU, audio, input, and watchdog actually present on this board.
- Remove unused filesystems, network protocols, virtualization, debug tracing, and development drivers.
- Modularize non-essential drivers on demand; avoid unused drivers being resident.
- Keep the namespace, seccomp, cgroup, and related capabilities required by the WPE sandbox; do not break the security boundary to save memory.

Engineering-wise, adopt "common fragments + board fragments" to avoid every target maintaining a full config that drifts easily. The benefits include a smaller kernel image, plus less non-swappable kernel residency and driver-private allocations.

### 6.3 P1: Mesa Single Production Render Path and CMA Calibration

The current rpi4 includes both v3d and softpipe. For production, evaluate:

- Keep only the target GPU driver: Pi uses v3d, RK3566 uses Panfrost, RK3588 uses Panthor.
- Keep EGL/GLES; avoid introducing unneeded Vulkan, desktop OpenGL, or other Gallium drivers.
- Limit the location and size of the shader cache.
- Calibrate CMA/VRAM reservations against real resolution, WebGL, and video loads; avoid over-reserving for nonexistent 4K multi-channel scenarios.

If softpipe is removed, the supervisor's fallback logic must be updated in sync. SKUs that require the GPU should enter a clear failure-degradation page when the driver misbehaves, instead of trying to run a software rendering driver that does not exist.

### 6.4 P2: Audit WPE's Fixed Runtime Costs

The architecture already disables WebRTC, EME, WebXR, Gamepad, MiniBrowser, tests, and docs. The next step is to check against the actually generated build configuration:

- Whether subsystems the product does not use are still initialized.
- Whether only the WebView/WebProcess the current product needs are kept, and whether background pages linger.
- Whether fonts, caches, network, and media services are initialized on demand.
- Whether unused protocols, codecs, and auxiliary services can still be trimmed.
- Whether JSC's JIT/FTL is worth limiting.

JIT is a trade of memory for CPU: limiting JIT may reduce executable memory and compilation threads, but increases JS execution time and may break interaction targets. Decide only after measuring memory and latency together on the same production page.

Merging WebKit processes for a small memory win is not recommended: it loses crash isolation and the security boundary, and may not be supported upstream anyway.

### 6.5 P2: GStreamer with a Capability Whitelist

When the media path lands, start from a minimal whitelist rather than the full plugin set:

```text
MP4 container → H.264 video → AAC audio → hardware decode → DMABuf/GL output
```

Also limit:

- Register only the demuxers, decoders, sinks, and necessary conversion elements the product needs.
- Set product-level caps on codec, resolution, frame rate, and concurrent playback channels.
- Unsupported formats fail directly; avoid automatic fallback to memory-hungry software decoding.
- Pre-generate the plugin registry cache; avoid scanning unrelated plugins at runtime.

Unloaded plugins mainly occupy Flash; components that get auto-loaded, initialized, and stay resident are what directly affect the baseline.

### 6.6 P3: Defer High-Cost, Uncertain-Payoff Measures

| Measure | Reason for deferral |
|---|---|
| Replacing glibc globally with musl | High compatibility validation cost for WPE/GStreamer/Mesa |
| Global `-Os`, aggressive LTO | May shrink code pages but may also hurt browser/graphics performance and add build risk |
| Compressing SquashFS harder | Mainly saves Flash; does not equal reducing runtime RAM |
| Merging WebKit processes | Loses isolation and stability; gains uncertain |
| Disabling JIT by default | May trade interaction jank for memory |
| Blindly shrinking CMA | Easily causes video or WebGL peak allocation failures |

## 7. Runtime Governance Paired with Baseline Optimization

After the static baseline drops, the following work is still required; otherwise the 2G production conclusion does not hold:

1. **Page lifecycle**: release images, Canvas, WebGL textures, and video objects when routing away; use pagination or virtual lists for long lists.
2. **Content budgets**: decode images at display size; cap high-resolution Canvas, concurrent playback channels, and DOM scale.
3. **Zero-copy**: get `gstreamer-gl + DMABuf` working; avoid duplicate copies between CPU/VPU/GPU; reduce unnecessary `readPixels`.
4. **Cache caps**: limit WebKit caches, logs, and `/tmp` usage; persistent caches go into `/data`, volatile caches must be bounded.
5. **Pressure degradation**: reclaim caches and stop non-critical loads first; if still out of control, the supervisor restarts Cog and enters the local degradation page.
6. **Isolation and backstop**: use cgroups to keep the browser from dragging down the whole system; zram can only absorb part of the burst; it cannot replace real RAM or mask leaks.

## 8. 2G Production Acceptance Matrix

First freeze a clear product profile, e.g.: **single screen 1080p, one controlled SPA, one 1080p H.264 channel, an agreed-scale WebGL2 scene, A/B OTA**. When the product profile changes, the baseline must be re-established.

| Test | Must cover | Main criteria |
|---|---|---|
| Cold start | Base services, Cog, local shell, production entry page | Repeatable baseline, no unexpected driver fallback |
| Heaviest page | Largest agreed DOM, images, animations, and WebGL2 scene | No OOM; interaction meets product targets |
| Media concurrency | Video playback + WebGL + touch + network | No allocation failures, dropped frames, or abnormal memory climbs |
| OTA concurrency | Download, verify, write backup slot while interaction continues | RAUC does not keep the whole package resident in RAM; foreground experience stays controlled |
| Route loops | Repeatedly entering/leaving heavy pages and media pages | After warm-up, settles into a stable plateau; falls back reasonably after load ends |
| Weak network and recovery | Offline, reconnect, cache hits, and local degradation | No infinite retries, unbounded caches, or process pile-ups |
| 7×24-hour long run | Production pages, scheduled media, and interaction mixes | No leak-like growth, no OOM, no watchdog-triggered abnormal resets |

Pass principles:

- No OOM, GPU/VPU allocation failures, or unacceptable interaction degradation under worst-case agreed load.
- No sustained, unexplained memory growth after long runs.
- The frozen product headroom is preserved after both peaks and long-term running.
- Failures enter controlled degradation and recovery paths instead of the whole machine becoming unresponsive.

Only after all pass can 2G be formally recorded as the production configuration for this product. If it fails, first optimize pages, buffers, and caches based on attribution; only when the product profile still cannot be met should 4G be chosen — not using 4G to mask a leak.

## 9. Recommended Rollout Order

1. Establish the four-segment baseline and time-series records.
2. Separate debug/production configurations; converge resident services.
3. Complete the board kernel, Mesa single driver, and CMA calibration.
4. Land GStreamer with the whitelist; get DMABuf zero-copy working.
5. Freeze page memory budgets, cache caps, and pressure-degradation policies.
6. Run the 2G acceptance matrix, then decide the final memory tier.
7. Only evaluate aggressive optimizations such as JIT, musl, and LTO when data proves a benefit.

Final discipline: **measure first, attribute next, trim last; guarantee correctness and stability before chasing image and memory numbers.**
