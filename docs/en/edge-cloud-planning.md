# XuanJi Platform: Edge–Cloud Node Hardware/Software Architecture and Model Deployment Planning

Related docs: [Architecture and implementation plan](architecture.md) · [Product forms and scenarios](product-scenarios.md) · [Roadmap](roadmap.md) · [XuanJi Shu typical deployment reference architecture](shu-deployment-reference.md)

> Goal: before M2, coordinate the compute planning, model deployment boundaries, and benchmark system for edge–cloud nodes, and establish the three-layer intelligence architecture of "device (reflex arc) → edge (cerebellum) → cloud (super brain)".

> 📌 **Scope note (commitments vs contingency plans)**: in this document, W1 (state bus/cache), keeping the perception layer on the edge, and flash API as the cerebellum are **M2–M3+ roadmap commitments**; W8 cloud rendering, L2/L3 hardware tiers, digital humans, and multi-channel visual inspection are **architecture contingency plans**, not delivery commitments — hardware procurement all has trigger conditions (privacy orders / cost inflection points / concurrency bottlenecks) and does not enter the default roadmap; see "Pacing suggestions" for details.

## 🧠 Overall Positioning: Reflex Arc — Cerebellum — Super Brain

| Layer | Role | Models/capabilities | Responsibilities |
|---|---|---|---|
| Device (XuanJi OS) | Reflex arc | Wake-word KWS (tiny model) | Pixel/audio output, touch capture, zero thinking, zero network dependency |
| Edge (XuanJi Shu) | Cerebellum | ≤10B family pack: LLM 7B/8B quantized + ASR + TTS + intent + vision | Everything with a local closed loop: offline availability, private data, <300ms-class response, high-frequency requests |
| Cloud (XuanJi Chen) | Super brain | Flagship LLM (self-hosted 72B+ or API) + VLM review + complex orchestration | Complex reasoning, long context, content generation, model distillation and distribution |

The boundary is drawn by **depth of thinking**, not model size:

- **What the cerebellum can answer stays off the cloud** — 80% of high-frequency requests (home control, status queries, routine Q&A) close the loop at the edge; when the external network is down, the system degrades into "dumb", not into a brick.
- **Only what the cerebellum cannot answer goes to the cloud** — the cerebellum itself makes the routing decision (see "Cloud–edge routing strategy").
- **The brain also teaches the cerebellum** — the cloud uses flagship models to distill/generate training data and periodically delivers domain fine-tuning to the small edge models. This is the true compounding value of the brain–cerebellum architecture.

Three boundary disciplines:

1. **Device side defaults to zero general-purpose AI compute** (the sole exception: the wake-word KWS reflex-arc tiny model, see the perception layer deployment matrix) — keep the "rendering + audio/video + network" trimming philosophy intact; this is the cost foundation of the whole architecture.
2. **Raw private data never leaves the edge domain** (audio streams, camera streams); only sanitized text/structured results go to the cloud.
3. **Edge and cloud models are the same family at different tiers** — edge 1.5B/3B/7B and cloud 72B use the same model family (e.g. the Qwen series), so prompts and toolchains are reused.

## 📊 Load Profile: 8 Classes of Compute Demand for Edge and Cloud

| # | Load | Compute type | Latency budget | Concurrency profile |
|---|------|---------|---------|---------|
| W1 | State bus + content cache distribution (multi-screen single-state, offline playback resume) | Pure CPU/IO | <100ms broadcast convergence | 50–500 screens with long connections per edge site |
| W2 | Media transcoding/protocol conversion (WebRTC↔LL-HLS, live stream transcoding) | CPU or VPU/hardware codec | Transcoding adds <500ms | 2–16 channels of 1080p per edge site |
| W3 | Streaming ASR | NPU/GPU inference | First word <300ms, RTF <0.3 | 2–8 simultaneous audio channels per edge site |
| W4 | TTS synthesis | CPU (lightweight)/GPU (high quality) | First audio packet <300ms | Same order of magnitude as concurrent dialogues |
| W5 | Intent recognition / small NLU model | NPU/GPU inference | <200ms | Local closed loop on the edge |
| W6 | Visual inference (inspection, security detection) | NPU/GPU inference | Live streams 25–30fps per channel | 1–16 cameras per edge site |
| W7 | LLM conversation main inference | Large-VRAM GPU | TTFT <500ms, >20 tok/s | Elastic cloud concurrency |
| W8 | Cloud rendering (cloud desktop/digital human visuals) | GPU rendering + hardware encode | End-to-end 60–100ms | Dedicated vGPU slice per session |

**W1–W6 are edge loads (latency/privacy driven); W7–W8 are cloud loads (VRAM/elasticity driven).** This dividing line is the main axis of all selection decisions.

## 🔌 Is the Edge Necessary: Logically Necessary, Physically Optional

**The necessity of the "edge" comes from the LAN and privacy, not from compute** — compute only determines the edge's tier, not whether an edge exists. Substitutability of each edge responsibility:

| Edge responsibility | Can the cloud replace it | Can the device side replace it | Cost of removing the edge |
|---|---|---|---|
| Perception layer (ASR/TTS/AEC) | ✅ Cloud vertical APIs | ⚠️ Only a voice-flagship device | Breaks the privacy foundation; offline voice goes to zero |
| Cognitive routing (flash API mode) | ✅ Cloud does it directly | ❌ | Small |
| Content cache / offline playback resume | ❌ CDN cannot save LAN distribution under a weak network | ⚠️ A single screen can cache shell pages; multi-screen distribution cannot | Weak-network experience collapses |
| Multi-screen state bus (W1) | ⚠️ Possible, but every operation pays an RTT | ❌ Screen-to-screen mesh is a complexity black hole | Multi-screen single-state 100ms → 300ms+; everything dies offline |
| Privacy gateway (sanitize before leaving the domain) | ❌ No gatekeeper | ❌ Per-device implementations are unreliable | Privacy-sensitive industries are out immediately |
| Offline autonomy | ❌ No solution | ❌ | No network = brick |
| Protocol conversion (media) | ⚠️ Possible but traffic takes a detour | ❌ | Loses on both latency and bandwidth |

**Three screening questions** (the first architecture question when green-lighting each product line):

1. Is there **multi-screen/multi-device LAN collaboration**? (state bus, content distribution)
2. Is there a **works-offline** requirement?
3. Is there a **data never leaves the domain** requirement?

- **All three answered no** (single screen, strong connectivity, non-private — pure cloud AI conversation terminals, pure cloud ad displays): the physical edge node can be zero; the device connects straight to the cloud, the perception layer uses cloud vertical APIs, and "XuanJi Shu" survives only as a logical-layer routing policy (running on the cloud side).
- **Any answer yes**: the edge is necessary; the tier follows compute demand — if only the first question applies and the load is light, an L0 compute-less box suffices; L1/L2 is needed only when AI perception is involved.

## 🖥️ Edge Node Hardware Tiers

| Tier | Positioning | Reference hardware | Compute | Covered loads | Per-node support |
|---|---|---|---|---|---|
| **Edge·L0 gateway class** | Cache + state bus + signaling | RK3568 box / RPi5, 4GB | Pure CPU | W1 + lightweight W2 | 100–200 screens long-connected, offline playback resume |
| **Edge·L1 media class** | + transcoding + light AI (no cerebellum LLM) | RK3588, 16GB (6TOPS NPU + MPP hardware codec) | 6 TOPS INT8 | W1–W5 | 4–8 channels of 1080p transcoding, 2–4 ASR channels, 1–2 YOLO channels |
| **Edge·L2 cerebellum workhorse** | + local 7B–9B LLM + multi-channel vision | x86 + discrete/large iGPU **≥12GB VRAM** (RTX 4060 class / Arc A750 / Jetson Orin NX 16GB) | 30–100 TOPS | Full W1–W6 | 7B–9B Q4 @ 20–40 tok/s, in parallel with ASR/vision |
| **Edge·L3 flagship edge (optional)** | 14B class + local digital human rendering | x86 + 24GB VRAM (4090 / L4) | — | All | Procured per scenario |

Key conclusions:

- **"Edge-side cerebellum ≤10B" means an NPU edge box cannot carry the cerebellum** — 7B Q4 needs 5–6GB VRAM + a sustained 15+ tok/s; the RK3588 NPU delivers only 3–5 tok/s, which falls short. The cerebellum node must be x86+GPU or Jetson class; RK3588 falls back to L1 as a "media/state edge without LLM".
- **L2 VRAM budget (full parallel set)**: 7B Q4 weights ~4.5GB + KV cache ~1.5GB + ASR ~0.5GB + TTS ~0.3GB + YOLO ~0.5GB ≈ **8GB minimum, 12GB comfortable, 16GB headroom** — the tier line is drawn at 12GB.
- **Synergy bonus with the terminals**: L0/L1 share the same SoC family (RK3566/3568/3588) with XuanJi OS terminals, so the Buildroot toolchain, kernel, and MPP media stack are fully reused — the edge firmware can be the same Buildroot project with one more defconfig.

## 🧭 Cloud–Edge Routing Strategy: The Cerebellum Is a Tiered Reflex System

The cerebellum is not a passive forwarder. Intent tiering always happens locally:

```
User request → edge intent classification (small model, <100ms)
  ├─ L1 local skill (control/query/scene) → cerebellum executes directly      ~200ms
  ├─ L2 local knowledge Q&A → 7B generates directly                    ~1–2s first word
  ├─ L3 complex reasoning/open-ended generation → cloud flagship brain              ~2–5s, streamed down
  └─ Fallback path: cloud unreachable → cerebellum answers best-effort + explicitly signals capability degradation
```

Engineering points:

- **Routing itself is one classification call of a small model** (Qwen-0.5B/1.5B class); the overhead is negligible; do not use a rule engine (scene enumeration never completes).
- **Session stickiness**: a conversation does not jump between cerebellum/brain mid-stream (context break); tier by the session's first request, and upgrading requires an explicit restatement of context.
- **Brain output flows back into the cerebellum**: domain knowledge generated in the cloud is accumulated as edge RAG corpora/fine-tuning data — the cloud-call rate decreases over time; this is the cost-curve advantage.
- **Fully transparent to the device side**: the screen only sees one streaming WebSocket reply and does not know whether the cerebellum or the brain answered.

### Device–Edge I/O Processing Chain: Device Does "Signal-Level", Edge Does "Semantic-Level"

There is a whole I/O processing chain around a cloud LLM call. Division of labor principle: **the device only does signal-level processing (capture, encoding, rendering, playback); all semantic-level processing (understanding, context, retrieval, moderation) lives on the edge**.

```
Input direction (uplink):
  Microphone capture (device, hardware/driver layer)
  → Wake-word KWS (device, reflex arc, the only resident AI)
  → Audio encoding Opus compression uplink (device, signal level, negligible CPU)
  → VAD segmentation + AEC echo cancellation (edge, the heavier part of signal level)
  → Streaming ASR (edge, perception layer)
  → Intent tiering + session context assembly + RAG retrieval + prompt assembly (edge, semantic level)
  → Send to cloud LLM (direct, or relayed via the edge)

Output direction (downlink):
  Cloud streaming tokens (SSE/WebSocket)
  → Edge intercepts: content moderation, sensitive words, formatting, routing records (edge)
  → Incrementally pushed to the device (WebSocket)
  → Device: morphdom partial DOM updates for streaming rendering (device)
  → When voice is needed: text back to edge TTS → audio stream downlink → device plays (edge synthesizes, device plays)
  → Interruption (barge-in): device KWS/VAD triggers → notify the edge to stop ASR, stop TTS, stop streaming (device–edge cooperation)
```

Key points:

- **The device side only gains three things**: Opus encoding (an existing GStreamer element), interruption event reporting, and streaming rendering (morphdom, which M2 needs anyway) — none of them breaks the "rendering + audio/video + network" boundary; the **zero-AI-in-image red line is intact**.
- **Session state (context, multi-turn history, RAG) lives entirely on the edge** — the device is always stateless, which is what makes screen-switching conversation resume and multi-screen shared sessions possible.
- **AEC branch**: if the mic array hardware has built-in AEC, the edge segment can be skipped; otherwise edge-side software AEC (extracting just the WebRTC AEC library suffices, without importing the whole WebRTC).

## ⚖️ Trade-offs of Using a Cloud Flash-Class API as the Cerebellum

Flash-class fast APIs (DeepSeek/Gemini Flash class) are good enough in both capability and latency on a smooth network to be the cerebellum, but they fail four edge-side requirements: offline autonomy, raw data never leaves the domain, version pinning, and weak-network P99. The breakthrough is to **split the cerebellum into a perception layer and a cognition layer**:

- **The perception layer always stays on the edge**: ASR, TTS, wake word, visual detection — small models (<1GB) that process raw private data (audio/video streams); L1-class hardware suffices. This is the foundation of the privacy architecture; retrofitting it later means redoing it.
- **The cognition layer may go to the cloud**: text from ASR (sanitized) is sent to a flash API for understanding and generation, and the reply text returns to edge-local TTS. The privacy constraint is downgraded from "no data leaves the domain" to "**raw audio/video never leaves the domain; text may**" — good enough for home/hotel/digital signage; only industries like hospitals/elder care/government-enterprise, where even text cannot leave the domain, need a true local 7B.

Trade-off matrix:

| Dimension | Local 7B cerebellum | Cloud flash-class API |
|---|---|---|
| Capability/intelligence | 7B level | Clearly stronger ✅ |
| Latency (good network) | TTFT ~300ms | TTFT 300–600ms + RTT, a tie |
| Latency (weak-network P99) | Constant ✅ | Home Wi-Fi jitter passes straight through; P99 out of control |
| Offline autonomy | ✅ | ❌ Brain-dead when offline |
| Raw data never leaves the domain | ✅ | ❌ (text leaves the domain; the perception-layer scheme mitigates) |
| Version pinning (fleet consistency) | ✅ Weights locked | ❌ Vendor silently upgrades; behavior drifts |
| Cost structure | One-time hardware + electricity ✅ (at high frequency) | Pay per token; grows linearly with fleet × frequency |
| Ops burden / ramp-up speed | GPU ops, load testing | Zero ops, can plug in today ✅ |

Conclusion — **the cerebellum is a logical layer, not a machine**; the routing layer stays unchanged, and backends switch by policy:

1. **In the M2–M3 phase, use the flash API directly as the cerebellum and buy no L2 hardware**; ramp-up speed and the zero-ops value far outweigh the theoretical latency difference. The benchmark system tests it as the cerebellum: TTFT P50/P99, availability, cost per 1,000 requests (cost and latency are both SLOs).
2. **The perception layer (ASR/TTS) is deployed at the edge from day one** — the foundation of the privacy architecture; it cannot be retrofitted.
3. **Local 7B changes from the default to on-demand**, with three trigger conditions: privacy-industry orders, offline autonomy becoming a selling point, or the API bill exceeding L2 hardware amortization (rough estimate: local becomes economical above ~50–100k daily calls per node; decide with real data).
4. **Version drift is caught by contract tests**: build a regression evaluation over a fixed prompt set against the flash API, so vendor silent upgrades are discovered immediately.
5. **Weak-network simulation must be tested** (`tc netem` injecting 100ms jitter/1% packet loss) with end-to-end comparisons — the only item in this trade-off that must be measured.

## 🎙️ Perception Layer Deployment Boundary: Device / Edge / Cloud Vertical Trade-offs

The four perception capabilities (ASR, TTS, wake word, visual detection) differ greatly in their constraints on "where to run". Conclusions per capability:

| Capability | Device | Edge | Cloud vertical model | Conclusion |
|---|---|---|---|---|
| Wake-word KWS | ✅ **Already on device** | Fallback | Meaningless | Keep as is |
| ASR | ⚠️ Feasible but costly | ✅ Default | ⚠️ Feasible but breaks the privacy foundation | Default stays on edge, two exception paths |
| TTS | ⚠️ Feasible (lightweight voices) | ✅ Default | ⚠️ Same as ASR | Same as above |
| Visual detection | ⚠️ Only camera-equipped form factors | ✅ Default | ❌ Bandwidth infeasible | Stays on edge |

### Wake Word: The Only Uncontroversial Item

A KWS tiny model (sherpa-onnx KWS / openWakeWord, a few hundred KB) takes 5–10% of one CPU core; always-on listening must be on the device — otherwise "cannot wake the screen when the edge is unreachable" is unacceptable. The real barrier is the hardware: mic arrays and an always-powered audio path, not compute.

### Pushing ASR/TTS Down to the Device: Compute Suffices, but It Shatters Three Foundations

Small models really can run (streaming Zipformer int8 ~100–300MB, RTF about 0.3–0.5 on RK3568 A55; Piper is faster than real time). The obstacle is not compute:

1. **Contends with rendering for resources and violates the "five device-side disciplines"** — the WPE resident set already takes hundreds of MB; ASR would add another 100–300MB plus a sustained 1–2 cores during capture; video playback + UI animation + ASR running concurrently makes dropped frames the norm.
2. **AEC (echo cancellation) drags down the minimal image** — if the device speaker plays while the mic captures, AEC is mandatory, and AEC lives inside the trimmed-out WebRTC; reintroducing it amounts to adding back the audio processing stack for one feature. Relying on hardware mic arrays with built-in AEC raises the BOM of every device.
3. **Image uniformity dilutes** — only screens with mics need ASR; adding image size and resident memory for them makes all the mic-less devices pay along, breaking "one image flashed onto every screen".

**Default: do not push down.** The sole exception: when a product line has a "voice flagship" (every screen is a voice entry point) and its volume makes edge ASR concurrency the bottleneck — carve out a **separate defconfig** for it (same Buildroot project, different image) with ASR/TTS/AEC as model-specific capabilities. That is a product decision, not the default architecture.

### Visual Detection: An Even Narrower Special Case

- The RK3568 NPU's 1 TOPS can run person/motion detection (10–15fps), but only if the screen has a camera (door-access screens, IPC indoor units); most form factors have no camera, so there is nothing to push down.
- **Data volume keeps vision wherever it is**: streaming raw multi-camera feeds to the cloud is bandwidth-infeasible; the options were always "local to the camera" or "on the edge". Lightweight local detection on door screens (person-approach wake) is reasonable; centralized multi-channel analysis (inspection, security) is always on the edge.

### Cloud Vertical ASR/TTS APIs: Feasible, but Be Clear Which Line They Break

- **They break the "raw audio never leaves the domain" privacy foundation** — the cognition layer's flash API premise is "only sanitized text leaves the domain"; ASR in the cloud means raw speech leaves the domain; hospitals/elder care/government-enterprise are out immediately.
- **Offline voice goes to zero** — offline, the screen cannot even say "OK"; TTS in the cloud is an especially bad deal since Piper costs nearly zero at the edge.
- **Interruption/full-duplex experience suffers** — streaming ASR adds an RTT hop, making "talk while it plays" barge-in feel worse.
- **Cost grows linearly with fleet × frequency** — ASR call frequency is far higher than LLM's.

Vision is outside the discussion: bandwidth is a death sentence.

**The legitimate place for cloud verticals**: the transition scheme for non-privacy industries + L0-class edge (no GPU) + strong-connectivity scenarios (e.g. chain stores that defer GPU boxes early on) — same pattern as the flash API: **the logical layer stays unchanged; backends switch by policy**.

### Final Perception Layer Deployment Matrix

```
Default architecture (unchanged):
  Device: KWS
  Edge: ASR + TTS + vision (perception layer = privacy foundation)
  Cloud: vertical large models only for review/refinement (VLM review, high-quality TTS pre-generation)

Two controlled exceptions:
  ① Voice-flagship terminal → separate defconfig, ASR/TTS/AEC pushed down (triggered by a product decision)
  ② Non-privacy + L0 edge + strong connectivity → cloud vertical ASR/TTS API (same policy switch as the flash API)

Red lines (unchanged):
  Raw visual streams never go to the cloud (bandwidth); privacy-industry perception never leaves the domain;
  device-side default image contains zero AI.
```

## 🧰 Framework Selection

Principle: **one primary and one backup per layer, and never a third unless absolutely necessary** — edge ops cost grows exponentially with the number of dependencies.

### State Bus / Messaging Layer (W1)

- **Primary: NATS** (edge single process + cloud Cluster, Leaf Node interconnect) — a single binary <20MB; natively supports edge disconnect autonomy and reconnect sync; the WebSocket client ecosystem is mature.
- Backup: EMQX (MQTT) — switch when device count exceeds 100k or the sensor ecosystem is needed.
- The M2 mock uses a bare WebSocket, but **the message format is designed in NATS subject style from day one** (`home.living.light.set`), so switching later requires zero device-side changes.

### Media Framework (W2/W8)

| Role | Selection | Reason |
|---|---|---|
| Edge media server | **MediaMTX** | Single binary; RTSP/SRT/WebRTC/LL-HLS conversion out of the box |
| Transcoding pipeline | **GStreamer** | Same plugin system as the device side; complete MPP/VA-API/NVENC hardware codecs |
| Cloud SFU (if WebRTC is enabled) | **LiveKit** | The best-engineered open-source SFU; the Pixel Streaming signaling layer is a reference, not a dependency |
| Device-side playback | LL-HLS with **hls.js** (MSE) | WebRTC waits until hardware decode on real devices is ready |

### Inference Runtime (W3–W6)

| Layer | Selection |
|---|---|
| Model interchange format | **ONNX** as the only intermediate format — train once, export to many targets |
| Edge inference engines | **ONNX Runtime** (generic x86) + **RKNN** (RK3588) + **TensorRT** (Jetson/cloud GPU) |
| ASR | **sherpa-onnx** (Paraformer/Zipformer streaming) — designed for edge streaming, well optimized for ARM |
| TTS (edge) | **Piper**; high-quality emotional TTS in the cloud (GPT-SoVITS / CosyVoice) |
| Edge small LLM (L2) | **llama.cpp** (GGUF) |
| Cloud LLM | **vLLM** (continuous batching + PagedAttention; the OpenAI-compatible interface keeps switching to SGLang possible) |
| Vision | YOLOv8/v11 → ONNX → per hardware backend; train with ultralytics, deploy without it |

Red line: **all model services expose only an OpenAI-compatible API or a custom gRPC; business code never imports an inference engine directly** — swap engines later without touching business code.

### Business Framework and Orchestration

| Layer | Selection |
|---|---|
| Edge agent | **Go** monolith — static binary, zero-cost ARM cross-compilation, same stack as MediaMTX/NATS |
| AI orchestration/model glue | **Python + FastAPI** — containerized isolation, never inside the edge main binary |
| Device-side shell page | Bare WebSocket + **morphdom** (M2) → thin self-built protocol layer |
| Orchestration (M2–M3) | **Docker Compose + Ansible** — do not adopt K8s early |
| Orchestration (>50 edge nodes) | **K3s** (edge) + cloud K8s, or KubeEdge/OpenYurt |
| Terminal OTA | **RAUC** (A/B partitions, well supported natively by Buildroot) |
| Config/model distribution | Object storage (MinIO/S3) + scheduled edge sync + signed version manifests |

### Observability

| Item | Selection |
|---|---|
| Metrics | **Prometheus + VictoriaMetrics** (edge VM agent single binary, caches and retransmits across disconnects) |
| Logs | Loki (edge journald → cloud Loki; no ELK on the edge) |
| End-to-end SLO instrumentation | Shell-page events + WebSocket timestamp reporting into Prometheus — **instrumentation to be planted in M2** |

### Selection Overview

```
Device:  WPE + Cog (unchanged) · hls.js · morphdom
Edge:    Go agent · NATS · MediaMTX · GStreamer · sherpa-onnx · Piper
         · ONNX Runtime/RKNN · llama.cpp(≤10B) · Docker Compose → K3s
Cloud:   K8s · vLLM(flagship) · flash API (default cognition-layer backend) · LiveKit · MinIO
Cross-cutting: NATS (messaging) · OpenAI-compatible API (model plane) · Prometheus (observability)
         · RAUC (OTA) · ONNX (model format)
```

Selection philosophy: **the device side gains nothing, the edge is all single binaries, only the cloud allows heavy frameworks; all layers couple through protocols (NATS subjects / OpenAI API / HLS), not SDKs.**

## 📏 Benchmark System: Benchmarks First, Data-Driven Selection

Built in three layers; scripts go into `scripts/bench/`, with a unified Makefile entry; the framework is stood up during M2.

### ① Hardware Selection Benchmarks (Must Run Before Procurement)

| Benchmark | Tool | Pass bar |
|---|---|---|
| LLM (cerebellum) | llama-bench + vLLM benchmark_serving | 7B–9B Q4: TTFT <300ms, ≥25 tok/s |
| LLM (brain) | Same as above | TTFT <500ms, ≥50 tok/s single concurrency, 50+ concurrent per machine |
| ASR | sherpa-onnx benchmark | RTF <0.3, first word <300ms |
| Vision | RKNN/TensorRT benchmark | YOLOv8s INT8 ≥30fps per channel |
| Transcoding | ffmpeg/GStreamer stress test | N channels of 1080p hardware encode with no dropped frames, CPU <50% |
| Long connections | k6 WebSocket scenario | L0 single node, 500 long connections, broadcast converges <100ms |
| **Mixed load (mandatory before L2 procurement)** | Combined script | 7B generation + 2 ASR channels + 1 video detection in parallel; judge by P99, not solo runs — the cerebellum is an around-the-clock multitasking organ; P99 under resource contention is the true watermark |

### ② End-to-End SLO Benchmarks (Aligned with Architecture Doc Commitments)

> The following are **design targets (not yet measured)**: none becomes an acceptance commitment before real measurements pass, aligned with the measurement philosophy of session-surface-protocol.md §15 — plant measurement points first, then set commitments. The "tap response / command dispatch" rows below are already instrumented and measured in the M2 e2e loop; the rest are verified item by item at the benchmark system's pace.

| Metric | Pass bar |
|---|---|
| Tap response | <50ms |
| Command dispatch | <200ms |
| AI local closed-loop full response | <1s |
| AI cloud request first word | <2s |
| Video first frame | <1s |
| Cloud rendering end-to-end | 60–100ms |
| Intent routing accuracy | ≥95% (a wrong route = irrelevant answer or wasted cloud calls) |
| **Cloud-call rate** | **<20%** — a long-term architecture health indicator; exceeding it means the cerebellum's capabilities were not built right |

The M2 mock loop must plant the instrumentation (page events + WebSocket timestamp reporting); otherwise there is no way to prove compliance later.

### ③ Regression Benchmarks (CI-ized)

On every image/model/edge-service change, automatically run a reduced version of ① plus a smoke version of ②, to prevent silent degradation like "one transcoding parameter change halves ASR concurrency". Separately build contract tests over a fixed prompt set for the flash API to catch vendor silent upgrades.

## 🗓️ Pacing Suggestions (Aligned with the Roadmap)

- **M2 (now)**: do not touch real edge hardware. Host-machine mock services + benchmark instrumentation stubs (stand up the SLO measurement framework); plug the cognition layer directly into the flash API as the cerebellum; finalize the perception layer design.
- **M3**: bring in one RK3588 board for an L1 prototype (simultaneously an edge-node candidate and a validation of the high-spec terminal — one investment, two validations); get the ASR/transcoding/long-connection benchmarks passing; replace the bare WebSocket with NATS.
- **M3+**: deploy the cloud flagship brain (vLLM self-hosted 72B or API) + the routing policy online, verifying the cerebellum/brain boundary; account for API cost vs L2 hardware amortization with real data to decide whether to procure a local 7B cerebellum; procure L2/L3 only when privacy-industry orders or cost inflection points become clear.
