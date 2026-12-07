# XuanJi Shu Typical Deployment Reference Architecture

> Language: English translation of the [Chinese original](../shu-deployment-reference.md) — the Chinese docs under `docs/` are primary for local development.

> Status: architecture confirmation draft of 2026-12-02; the core implementation has been verified on Linux. The target is a typical single-host edge node; the reference resource tier is 16GB memory and 256GB local storage, supporting Linux and macOS.
>
> Core decision: **Adopt a modular-monolithic Shu Core + a replaceable Agent Runtime + an optional device integration layer. Do not depend on OpenClaw by default, and do not make multi-agent frameworks the system control core.**
>
> 2026-12-04 presentation roadmap addendum: **Take the sci-fi style real-time interactive workspace as the ultimate experience goal; next, prioritize validating the upper bounds of model-generated Web scenes, Shu hosting and scheduling, and WPE + WebGL rendering**, rather than incrementally adding custom components as the main line, and without simulating 3D interaction with video. The current UI loop and default deployment remain unchanged; the new roadmap is pending planning; see §3.4 and the [Phase Roadmap](roadmap.md) for details.

Related documents: [Session and Surface Protocol Evolution Design](session-surface-protocol.md) · [UI Protocol and Agent Interaction Reference](ui-protocol.md) · [Edge-Cloud Node Planning](edge-cloud-planning.md) · [Memory Model and Baseline Optimization](memory-optimization.md)

## 1. Goals and Boundaries

The goal is to run a complete XuanJi Shu on a typical single-host edge node, connect QEMU or real device-side hardware, and call external or local LLM APIs, achieving:

- Automatic device registration, input source and device context management.
- Hot sessions, shared state, action permissions, and audit.
- Real-time surface switching, full snapshots, and version-based stale-view prevention.
- Multi-device routing, idle screen-off, and edge-cloud proactive wake-up.
- Constrained single-agent/multi-agent decision-making.
- When the LLM or agent fails, the deterministic control and display pipelines still work.

Default boundaries:

- XuanJi Chen is simplified into a standalone LLM API service.
- Complex reasoning calls the latest available Claude model by default; it can also be replaced with other OpenAI-compatible or local inference services.
- The device side keeps no session/UI/business caches.
- The deployment host does not run device-side WPE rendering, nor serve as the default large local model inference node.
- The first version does not introduce Kubernetes, PostgreSQL, Redis, Kafka, vector databases, or multiple agent frameworks.

## 2. Overall Architecture

```text
                        External LLM API (XuanJi Chen)
                                ▲
                                │ ModelAdapter
                                │
┌───────────────────────────────┴─────────────────────────┐
│ Single-host edge node: XuanJi Shu                       │
│                                                         │
│ ① Access Gateway                                        │
│   WSS, device registration, authentication, heartbeat,  │
│   input receiving, surface acknowledgments              │
│                                                         │
│ ② Context & State                                       │
│   Device/Location/Session/State/Subscription            │
│   state_rev, session lifecycle, shared domain state     │
│                                                         │
│ ③ Experience Orchestrator                               │
│   Surface selection, view_rev, full snapshot            │
│   Screen on/off, proactive wake-up, offline delivery,   │
│   multi-screen orchestration                            │
│                                                         │
│ ④ Action & Integration                                  │
│   Action Broker, permissions, confirmation,             │
│   idempotency, audit                                    │
│   Home Assistant / MQTT / MCP / custom device adapters  │
│                                                         │
│ ⑤ Agent Runtime (separate process, replaceable)         │
│   Router, RunManager, ModelAdapter                      │
│   Simple state machine / LangGraph / OpenClaw Adapter   │
└───────────────▲───────────────────────────────┬─────────┘
                │ input.event / ack             │ switch/patch/blank
          ┌─────┴───────────────────────────────▼─────┐
          │ XuanJi OS: display and input terminal     │
          │ with no business caches                   │
          └───────────────────────────────────────────┘
```

Shu Core's ①②③④ use a **modular monolith** in the first version, not split into multiple microservices. The Agent Runtime runs as a separate process, making it easy to isolate failures, limit permissions, and replace implementations.

## 3. Three Processing Pipelines

### 3.1 Real-Time Control Pipeline

```text
Input → Context/Router → Action Broker → State → Surface.patch
```

Clear, simple device operations do not call the LLM. State versioning, permissions, idempotency, and surface updates are all handled by deterministic code.

### 3.2 Agent Decision Pipeline

```text
Input → Agent Runtime → LLM API
     → AgentDecision → Schema/permission validation
     → Action/UI/Session orchestration → Surface.switch/patch
```

Agents may time out, be cancelled, restarted, or replaced, but they must not directly write device state, execute hardware actions, or bypass surface version control.

### 3.3 Event and Proactive Delivery Pipeline

```text
Device/task/external events
  → State/Session update
  → Experience Orchestrator
  → Select target surface
  → Proactive wake-up and display
```

When the LLM or agent is unavailable, device alerts, ordinary state updates, registration, heartbeat, and direct control can still continue.

### 3.4 Generative Web Presentation Pipeline (Next-Step Plan)

First validate the effect upper bound, then converge on production constraints. The ultimate experience references the studio presentation where Tony Stark and Dr. Banner collaborate on analysis in *Iron Man*: three-dimensional objects, spatial panels, real-time data, and operable analysis processes. During the controlled development phase, model-generated HTML/CSS/JavaScript and scene code are temporarily accepted; **WebGL real-time rendering takes priority, HTML/CSS assists in carrying text and controls, and video is used only for original media content**. WPE's compatibility range and resource upper bounds are verified on the real device side; physical holograms, mid-air gestures, and unlimited scene complexity are not default commitments of the existing screens and hardware.

Planned pipeline: user input → agent/model generates page and scene code → Shu hosts the pages and dependent resources, binds session/surface and presentation versions → device-side presentation container loads → WPE/WebGL real-time drawing and presentation acknowledgment. Camera operations, 3D picking, animation, and panel feedback are completed on the device side; the model participates only when the task or content changes, and does not generate pixels per frame, control rendering, or trigger inference for ordinary rotation/zoom. Business state commits and device actions still return to Shu's deterministic pipelines.

- **Separation of outer control and inner presentation**: Shu continues to own `run_id/input_seq/view_rev`, target surfaces, screen on/off, expiry, and reconnection recovery. Page loads and callbacks are bound to the original presentation context; late-arriving pages and destroyed pages must not affect the current session.
- **Acceptable presentation code does not mean trusted permissions**: generated pages do not gain access to model keys, device credentials, databases, or admin interfaces; device and business actions cannot bypass the Action Broker. Prototypes use only test data or authorized data, and do not claim demo interactions as real execution.
- **Container approach to be validated**: iframe, standalone pages, or other WPE/Cog hosting approaches are not forcibly chosen during the planning stage; control channel persistence, script failure recovery, resource reclamation, and re-delivery must be validated. An iframe must not be treated directly as process isolation, nor can one assume that a same-thread timeout can always interrupt an infinite loop.
- **Resources managed by Shu**: generated pages and dependency versions are hosted on the Shu side; the device side keeps only the transient resources needed for the current presentation; no additional background session/UI/business caches. The loading/acknowledgment semantics for switching, screen-off, and reconnection are designed separately; do not assume that "URL delivered" equals successfully displayed.
- **Do not rewrite current protocol semantics**: A2UI surfaces, whitelist snapshots, and `surface.patch` are the current 2D chain; generated pages require new presentation payloads or separate adaptation, and HTML must not be delivered as if it were a surface component tree. Specific fields and compatibility mechanisms are to be confirmed before implementation.

The first deliverable is a **model-driven sci-fi style 3D analysis workbench**: centered on a simulated engineering object, it demonstrates rotation/zoom, part picking, structure explosion, spatial annotation, real-time curves, and linked panels, with the ability to modify analysis focus or presentation style via text requirements. At least two clearly different scene organizations or visual styles must be validated; the platform must not be bound to a fixed workbench template; later work extends along the same runtime path to personal assistant, scientific/engineering analysis, and multi-screen collaboration. Complex multi-agent, long-term memory, voice/gesture, or mature declarative protocols are not prerequisites.

### 3.4.1 First-Round Design Decisions and Implementation Targets

| Decision | First-round plan | Validation focus |
|---|---|---|
| WebGL engine | Prioritize evaluating Three.js; compare Babylon.js if necessary; choose one locked version hosted by Shu | Real WPE context, shader, and dependency compatibility; do not assume new versions still support WebGL1; do not take WebGPU as a prerequisite |
| Page artifacts | Page entry, code/resources, and explicit versions as Shu-side artifacts; shared engine dependencies can be reused | Model-generated code must not be rewritten into a limited set of business components; published pages/resources must not be overwritten in place; no reliance on temporary CDNs |
| Presentation encapsulation | Page references delivered together with Session/Surface, the generating Run, input association, and presentation versions | Page content separated from the control context; clear semantics for resource readiness, load failure, first frame, and old-version rejection; fields confirmed before implementation |
| Page bridging | Page readiness, errors, and task interactions forwarded via the host; camera and animation handled locally by the page | Validate origin and the current presentation instance; do not trust page self-reported identity; pages must not obtain admin credentials; old instance events must be discarded |
| Follow-up modifications | First hand the current task, selection, and necessary parameters to the model as context; publish a new artifact version; pure local interactions are not regenerated | Clarify that task state is kept by Shu and how transient presentation state such as viewpoint is preserved; consecutive modifications must not cause stale views; do not invent a generic scene DSL first |
| Presentation container and recovery | Short-term comparison of feasible hosting approaches in actual WPE/Cog, then determine the load, destroy, and failure recovery paths | Control channel persistence, script failures, context loss, screen-off stops drawing; do not assume the iframe comes with full process isolation |
| Generation pipeline boundary | Generation implementations decoupled from Shu; Shu only consumes versioned page artifacts; prompts, scene templates, and evaluation assets maintained independently of Shu Core code | Replacing or adding generation implementations does not touch Shu Core or the device side; artifact contract stable; the generation process stays out of protocol semantics |
| Validation environment | QEMU validates the pipelines and compatibility; hardware-accelerated WPE validates image quality, frame time, and interaction upper bounds | Record real GPU/software paths; adjust the platform when drivers or hardware are insufficient; do not substitute video, nor treat software rendering performance as the upper bound |

Implementation mainly lands in the existing agent output/model adaptation, Shu's artifact hosting and surface persistence, device-side presentation containers and bridging, existing contracts, and WPE end-to-end acceptance; no separate rendering backend microservices are built, and Shu does not push 3D transforms frame by frame. The resource lifecycle must cover textures, geometries, materials, render targets, animation loops, and event listeners; release the current presentation after switching/screen-off, and artifacts still valid can be re-fetched after reconnection and Shu restart.

Proceed along the path **G0 capability probing and visual mockup → G1 real model-generated page delivery → G2 complete workbench and continuous modification → G3 continuous operation and cross-screen delivery → G4 retrospective and productization choices**. The visual mockup and hosting design can proceed in parallel; hand-written mockups are for capability probing only and cannot substitute real generation acceptance. The first work batch confirms 3D objects and data, probes WebGL, selects the engine, and confirms the minimal artifact/presentation/bridging contracts, then directly connects generation to on-screen display.

The division of labor for reusable scene modules, generated pages, capability negotiation, and degradation is decided after the experience holds; complete the corresponding code releases, provenance/permission isolation, and resource governance before external or production deployment. Detailed tasks and performance targets follow the [Phase Roadmap: "Generative Web presentation upper-bound validation"](roadmap.md#next-product-focus-generative-web-presentation-ceiling-validation); this section is a pending plan and does not mean that the current DTO, device side, or WebGL validation is complete.

### 3.4.2 Generation Config, Generation Contract, and Page Artifact Lifecycle

Generation-side assets (prompts, templates, examples, constraints) and session-side page artifacts are not the same class of object:
the former are **evolvable generation inputs**, the latter are **immutable consumption outputs**. Between the two there is only one
unidirectional provenance record edge, not a runtime dependency. The three are defined separately:

| | Generation Config Profile | Generation Contract (seam) | Page Artifact |
|---|---|---|---|
| Ownership | Generation-side authors (prompts/templates) | Frozen jointly by the generation side and Shu | Shu hosting layer |
| Form | Versioned config/code assets (prompt, template references, examples, constraints) | `scene_spec` schema, template `name:version`, engine revision, decision tool schema | Content-addressed immutable versions (`<artifact_id>/v<N>`) |
| Change | Publish a new version; old pins retained | Jointly versioned; a new version needs simultaneous support from the generation side and Shu | Never modified in place; append-only |
| Old objects | Old pins remain reproducible | Old combinations remain renderable | Old pages continue to be consumed by devices |
| Retention | Read-only; excluded from quota reclamation | Compatibility matrix | Quota LRU, except referenced engine versions |

**Association ≠ dependency.** At generation time, provenance is recorded (`profile` id/version/content hash, model and
prompt hashes, target template and engine), placed in an artifact side-car log or metadata, and used only for traceability and
reproduction; **page rendering never looks back at the Profile**. Therefore a Profile change only affects future generations and does not alter
any published artifact; artifact reclamation likewise does not affect the Profile.

**Premises for independent iteration** (three anti-patterns must be avoided):

1. Do not write Profile versions/hashes into page content — otherwise every Profile change produces new bytes,
   breaking content-addressing idempotency and artifact version semantics.
2. Do not look back at the Profile or template at consumption time — artifacts must be self-contained (except engine dependencies, see below).
3. Profile versions must not be edited in place, and must not be placed under the quota-managed root — otherwise both reproducibility
   is broken and they could be reclaimed by `enforce_quota`.

**The part that cannot iterate independently** is the generation contract: the `scene_spec` schema, template identity, engine
revision/import ABI, and decision tool schema need joint versioning. A Profile version should declare
the contract combination it targets (pinned via manifest content hash), and the generation side and Shu perform compatibility
validation before publishing; old Profile pins and old template versions must remain renderable.

**The only runtime coupling between artifacts**: scene pages reference the engine artifact by exact version URL
(`../threejs-engine/v<N>`). Therefore engine versions referenced by pages must not be reclaimed by quota, otherwise old
pages go blank; engine upgrades do not delete old versions, which are pinned by page references. Free pages (`page_draft`) are fully
self-contained and not subject to this constraint. `enforce_quota` implements this constraint via `protected_ids`;
`SHU_ARTIFACT_PROTECTED_IDS` protects `threejs-engine` by default; protected bytes still count toward quota,
and if they alone exceed the limit, eviction stops and an alert is raised.

Division of roles: generation-side authors maintain Profiles and templates, but do not cross the local whitelist and contract validation; Shu-side
operations are responsible for artifact hosting, quota, and provenance auditing; devices/end users only read-consume artifacts and are not
aware of the Profile.

**Phase 1 implementation (2026-12-06, single version)**:

- `default:v1` ships with the package: `profiles/default/v1/profile.json` + `system.md`.
  Profile integrity is the sha256 of the normalized manifest and prompt bytes, written into provenance as a reproducible pin.
- `ProfileRegistry` is read-only, cached by `(id, version)`, with no file watching;
  `XUANJI_GEN_PROFILE=<id>[:<version>]` is resolved at worker startup; missing or invalid values
  fail immediately.
- The model generation channel writes every generation attempt to `XUANJI_PROVENANCE_LOG` (default
  `xuanji-provenance.jsonl`; empty string disables): profile pin, template/engine identity,
  model, prompt/input hashes, artifact references, outcome/degradation reason, and duration. Records contain no user
  text or page content; writes are best-effort, and failures do not affect decisions. Plain-text answers and ordinary requests that produce no page
  are not logged; model call failures are recorded with `outcome=error`. When a prompt is overridden by tuning,
  it is marked with `prompt_override=true` to avoid attributing override results to the profile pin. Offline runs
  (no model) with deterministic pages are recorded as well, marked with `generator=offline`, `profile=null`,
  `model=null`.
- Not yet implemented: multi-version parallelism, A/B routing, hot updates, and profile-level constraint externalization.

**Phase 2 implementation (2026-12-06, template data assets externalized)**:

- Scene template identity, schema, reference spec, and logic engine declarations are externalized as pure data:
  `web_runtime/threejs/template.json`, `scene_spec.schema.json`,
  `default_spec.json`, shipped with the package and validated at import time.
- The template runtime and the hand-written `validate_scene_spec()` remain trusted code, and the security boundary is unchanged;
  the manifest only declares the logic engine (id/artifact_id/revision/features) and does not write import URLs.
- Externalization is only data relocation: pages generated from the same spec produce bytes identical to before the change.
- A second scenario (data-center operations) ships with the templates as `examples/industrial-ops.json`, fed to the
  offline/experimental paths via `load_example("industrial-ops")`; it does not automatically enter the generation envelope.

**Real-time data (to be implemented, G3)**: generated pages are currently one-shot static artifacts; the pipeline for real-time collected data entering
pages is not yet implemented. The proposed host relay, `page.subscribe` / `page.data` contracts,
subscription lifecycle, and security boundary are described in [Page Real-Time Data Feed (Draft)](page-data-feed.md).

**Display composition (draft)**: the layering, decision rules, and agent-composition generation boundaries of A2UI 2D, `Scene3D` host components, and `VideoWall`/overlay display-level
composition are described in
[Display Composition Architecture (Draft)](display-composition.md).

## 4. Shu Core Module Responsibilities

### Access Gateway

- WebSocket/WSS connections, protocol version negotiation, and device authentication.
- `device.hello/device.ready`, heartbeat, and duplicate connection cleanup.
- `input.event`, `surface.ack`, `surface.power_ack` reception.
- Mapping of connections to `device_id/boot_id/connection_id`.

### Context & State

- DeviceRecord, DeviceContext, roles, location, and capabilities.
- Session lifecycle and hot sessions.
- Separation of session-private state and shared domain state.
- State versioning, subscriptions, and persistence.
- Agent Runtime checkpoints must not replace the system state source of truth here.

### Experience Orchestrator

- Selects presentation targets based on session, input source, role, and location.
- The current baseline generates full whitelist UI snapshots and the current surface patch; the next-step generative Web roadmap extends this to page/resource hosting and presentation version binding, without Shu constraining the in-page layout.
- Assigns `view_rev` to prevent stale frames from overwriting new ones.
- Owns `surface.switch/patch/blank`, screen on/off, and proactive wake-up.
- Manages offline delivery, expiry, priority, and independent multi-screen display.

### Action & Integration

- Unified ActionRequest, permissions, confirmation, idempotency, and audit.
- Local operations and agent tool calls share the same Action Broker.
- Integrates real resources via DeviceAdapter.
- Agents do not directly hold device credentials or bypass the Action Broker.

### Agent Runtime

- Receives standardized AgentRequest, returns constrained AgentDecision.
- Manages the mapping of `session_id/run_id` to framework-internal sessions.
- Calls different LLM APIs through ModelAdapter.
- Supports timeout, cancellation, backpressure, and structured output validation.
- The first version uses a simple explicit state machine; LangGraph is introduced when complex tasks appear; OpenClaw is only an optional alternative implementation.

## 5. Agent Input/Output Contract

### AgentRequest

```text
session_id / run_id
origin_device_id / device_role / location_ref
Current task and necessary state snapshot
allowed_tools
ui_catalog / component_capabilities
action_permissions
deadline / background_policy
```

Only provide the context needed for the current task. Device credentials, irrelevant private data, and full history are not handed to the agent.

### AgentDecision

```text
message               Text for the user
session_request       Suggestion to create, resume, switch, or close a session
presentation_request  Request to present on a device/surface class
surface               A2UI v1.0 inline payload (components + dataModel, optional)
action_request        Requested business action and parameters
run_status            Completed, awaiting confirmation, failed, or needs continuation
```

`presentation_request` and `action_request` are requests, not executed commands. Shu Core owns the final target selection and permission checks; the UI trusted anchor is JSON Schema validation against the pre-installed catalog (item-by-item rulings in [Display Composition Architecture §8](display-composition.md)). The generative Web roadmap in §3.4 adds page presentation contracts; it does not equate the surface component tree with arbitrary HTML/JavaScript, nor relax action permissions.

### AgentRuntime Interface Semantics

```text
start_run / resume_run / cancel_run / get_events
```

The interface expresses run control only, and does not expose Shu Core internal databases or device permissions to frameworks. OpenClaw, LangGraph, and the simple state machine should all adapt through the same contract.

## 6. Where to Reuse Off-the-Shelf Frameworks

| Framework | Good for reuse | Should not own | Default decision |
|---|---|---|---|
| LangGraph | Controlled agent state graphs, tool calls, long tasks, pause/resume, and human intervention | Device/Surface/State/Action system source of truth | Preferred for the complex agent phase |
| OpenClaw | Multi-agent routing, model access, session context, tools and sandbox, personal assistant ecosystem | Shu control core, real-time device control, and deterministic surface scheduling | Optional sidecar, not the foundation |
| Home Assistant | Home device integration, entity states, and action ecosystem | XuanJi sessions, UI snapshots, and cross-surface orchestration | Deploy on demand for home scenarios |
| Node-RED | Simple deterministic event flows and protocol bridging | Complex session/agent/permission models | Reuse when flows already exist |
| Dify | Cloud LLM apps, RAG, and knowledge-base workflows | Low-latency edge device control | Not as Shu Core |
| n8n | Async business integration and notification workflows | Per-device long connections and real-time display control | Peripheral automation only |
| A2UI / AG-UI | UI/agent protocol reference | Full runtime and device control core | Reuse protocols and adapters only |

### The Proper Way to Integrate OpenClaw

```text
Shu Core → AgentRequest → OpenClaw Sidecar → LLM API
Shu Core ← AgentDecision ← OpenClaw Sidecar
```

OpenClaw session/transcripts are not the source of truth for XuanJi sessions; OpenClaw tools do not directly hold hardware permissions. Before adoption, validate the external API/RPC, run cancellation and resume, structured output, sandbox, concurrent backpressure, failure reconstruction, resource usage, and licensing.

### LangGraph Boundaries

LangGraph suits the explicit expression of routers, domain agents, tools, and summarization nodes, and can assist run persistence and recovery. Its checkpoints represent agent execution state only, and do not replace Shu Core's Session, State, and Action.

When the first-version flow is simple, do not introduce a framework just for the framework's sake; keep the same AgentRequest/AgentDecision contract first.

### Home Assistant Boundaries

In smart home scenarios, Home Assistant can serve as a ResourceAdapter, reusing device integration and entity states. Shu Core maps `resource_target` to HA entities and handles permissions and audit uniformly; agents do not bypass Shu Core to operate HA directly.

## 7. Typical Deployment Technology Stack

| Component | Default choice | Reason |
|---|---|---|
| Runtime style | Native processes + systemd (Linux) / launchd (macOS) | Avoid always-on heavy container/VM control planes |
| Shu Core | Python + FastAPI + Pydantic | Close to the existing mock; suits strict schemas and WebSocket |
| Concurrency | asyncio + in-process event bus | A single edge node needs no separate message middleware; multi-node productization switches to NATS per edge-cloud-planning |
| Database | SQLite WAL | Single host, zero standalone services, easy backup |
| Agent Runtime | Separate Python process; state machine first, LangGraph later | Easy to isolate, replace, and constrain resources |
| ModelAdapter | Direct Provider/OpenAI-compatible adapters | No model gateway service added in the first version |
| UI snapshot (current baseline) | Built deterministically by Shu Core | The current protocol only accepts whitelist components; generative Web pages are a new presentation path pending implementation in §3.4 |
| Service discovery | mDNS/DNS-SD `_xuanji-shu._tcp` | The device side needs no pre-provisioned Shu address; supports address changes and reconnection |
| Real-device entry | Shu serves WS directly over the LAN; add Caddy/WSS across untrusted networks | Discovery and registration first; TLS introduced per deployment boundary |
| Logging | JSON structured logs + rotation | Controls SSD usage and eases audit |
| Startup recovery | systemd/launchd auto-start + auto-reconnect | Suits long-running edge nodes |

Default processes:

```text
xuanji-shu
  FastAPI + WebSocket + SQLite
  Device/Session/Surface/State/Action/UI/Delivery

xuanji-agent
  AgentRequest/AgentDecision + ModelAdapter
  Can be independently restarted, replaced, and stopped
```

Only when Home Assistant, OpenClaw, or a Linux/QEMU environment is truly needed are containers/VMs started additionally.

The in-process event bus does not conflict with the NATS primary choice in edge-cloud-planning: the typical reference deployment is a **single edge, single node** shape, where the in-process bus saves one always-on service; when multiple edge nodes appear, or leaf-node disconnect buffering/cross-domain interconnection is needed, switch to NATS per the trigger conditions in the edge-cloud-planning "State Bus / Message Layer" section — the two share the same subject naming convention, the switch happens inside XuanJi Shu, and the device-side protocol is unaffected.

### 7.1 LAN Service Discovery and Listening

A typical LAN deployment does not rely on a pre-provisioned Shu IP. Shu publishes an mDNS/DNS-SD service at startup and withdraws it on shutdown:

```text
Service: _xuanji-shu._tcp
Port:    8000
TXT:
  protocol=1
  path=/ws/v1
  site=<site>
  cluster=<edge domain>
  instance=<shu instance>
```

On the device side, the native startup chain executes DHCP → DNS-SD discovery → `/ws/v1` registration. The device side uses a loopback-only BusyBox httpd to host the pre-installed shell page; Cog loads via `http://127.0.0.1:<port>/?ws=...` and reuses the existing query parameter passing; **the `file://...?ws=` path, already verified unreliable under WPE, is not used**. Discovery logic does not enter Web page JavaScript. Device-side identity persistence, multi-instance selection, and exception recovery are described in [Session/Surface Protocol §12.1](session-surface-protocol.md#121-service-discovery-automatic-registration-and-readiness).

Listening boundaries:

| Component | Default scope |
|---|---|
| `xuanji-shu` | Listens on `0.0.0.0:8000` for LAN device access; can fall back to localhost for local-only/reverse-proxy scenarios |
| `xuanji-agent` | Always `127.0.0.1:8001` |
| mDNS/DNS-SD | Advertises the Shu service only to the target LAN |
| Caddy/TLS | Introduced when crossing untrusted networks or when unified certificates are needed; not a prerequisite for LAN discovery |
| QEMU static address + socat | Development/CI only; real devices default to mDNS/DNS-SD |

When the Shu address changes, the device side reconnects and re-resolves, so a fixed DHCP address is an operational convenience, not a protocol prerequisite. The first stage uses a single Shu; multiple instances would need to share session/state, and the discovery mechanism itself does not constitute high availability.

Implementation order for the discovery and interconnection stage:

```text
Shu service publishing
  → Device-side native discovery/bootstrap
  → Loopback httpd and shell page parameter passing
  → device_id/boot_id/last_input_seq identity baseline
  → device.hello/device.ready handshake
  → Reconnection, connection takeover, and heartbeat keep-alive
```

Acceptance for this stage must cover at least:

| Use case | Pass criteria |
|---|---|
| Cold start without a pre-provisioned Shu IP | Auto-discovers, registers, and reaches ready |
| Device restart | device_id unchanged; no duplicate device created |
| Cog restart alone | boot_id unchanged; connection recoverable |
| Shu restart/address change | Auto-reconnect or re-resolve, and receive a full snapshot |
| Two connections from the same device | New connection takes over; old connection messages invalidated |
| Shu not discovered | System status page and backoff retries; no stale business UI shown |
| Multiple Shu instances | No cross-cluster/site behavior; no random jumping across instances |
| Keep-alive during screen-off | v1 heartbeat normal; edge-cloud can proactively wake and deliver |
| QEMU fallback | Static address + socat development pipeline remains usable |

## 8. Data and Storage

Suggested SQLite logical tables:

```text
devices / surfaces / device_context
sessions / runs
actions / events
state_snapshots / ui_snapshots
delivery_queue / audit_log
```

Principles:

- UI resources and large files go on the filesystem; the database stores metadata, versions, and paths.
- Session transcripts are periodically compressed, trimmed, and expired/cleaned.
- Agent checkpoints are not the only backup of system state.
- Logs have explicit size/time rotation limits.
- Buildroot `dl/`, `output/`, and multiple QEMU images go on an external SSD or another build machine.
- Do not keep multiple large local models on the system disk long term.
- SQLite, device configuration, and permission policies are backed up regularly.

## 9. Resource Planning

The following are planning figures only, not measured commitments:

| Load | Recommendation |
|---|---|
| Shu Core + SQLite + Agent Worker | Target around 1–2GB; observe the actual high watermark during long runs |
| One QEMU device side | About 1–2GB; started on demand, not always-on by default |
| External LLM API | Takes no local model memory; default in the first version |
| Local small models | Only evaluate 3B–8B quantized models on demand; turn off unnecessary heavy loads meanwhile |
| Host OS and daily processes | Keep enough system and interaction headroom; do not treat the full 16GB as allocatable budget |

16GB can run some quantized small models, but running models, the KV cache, the host OS, Shu, and QEMU simultaneously will noticeably squeeze headroom. 14B and above are not a default guaranteed capability for a typical single-host node.

The deployment host should use wired networking, a fixed DHCP address, and be prevented from entering system sleep that would interrupt WebSockets; the display may sleep independently.

## 10. Security and Failure Handling

- The LLM API key never enters the repository, logs, the device side, or any tool environment the agent can access.
- Device, location, and user data sent to external models are minimized and de-identified.
- Admin interfaces, SQLite, and agent internal interfaces listen on localhost only.
- Within a trusted LAN, WS may be used; across untrusted networks, the control channel must use authentication and WSS.
- Unstructured or validation-failed model output must not trigger actions.
- Agent timeouts, cancellations, or late results are guarded against stale views via `run_id/input_seq/view_rev`.
- When the LLM/agent is unavailable, Shu Core continues to provide direct control, state queries, system UI, screen-off, and basic event delivery.
- Home Assistant, MCP, and other integrations all go through the Action Broker, and never become a permission bypass.

## 11. Phased Implementation

**2026-12-04 priority addendum**: on top of the existing device-Shu loop, advance the generative Web presentation upper-bound validation in §3.4 first, ahead of incrementally expanding components and complex intelligence frameworks. The phases below preserve system correctness and expansion responsibilities; they are not automatically marked complete because of presentation planning. Pipelines already running continue to be reused; unimplemented action/multi-agent capabilities must not be presented externally as already-available features.

### Phase 1: Single-Device Vertical Loop

One QEMU device side + single-host Shu Core + one external LLM API + one Agent Runtime:

1. Automatic registration and `device.ready`.
2. Input reporting and constrained AgentDecision.
3. Shu builds the full UI snapshot.
4. `surface.switch` and `surface.ack`.
5. Idle screen-off, edge-cloud proactive wake-up, and re-delivery.
6. When the LLM is disconnected, direct control and the system degradation page remain usable.

### Phase 2: Session and Action Correctness

- Hot sessions, suspend, and resume.
- `view_rev/input_seq` stale-view prevention.
- Action idempotency, confirmation, and audit.
- Offline delivery and `expires_at`.
- Rapid A/B input and disconnect/reconnect tests.

### Phase 3: Multi-Device

- One real device + QEMU.
- Separation of input sources, presentation targets, and action resources.
- Independent `view_rev` per surface.
- Cross-device proactive wake-up.

### Phase 4: On-Demand Intelligence Extension

- Introduce LangGraph multi-agent graphs.
- Session/UI pre-building.
- Optional local small models for simple tasks.
- Evaluate the OpenClaw sidecar when needed; it is not a default dependency alongside LangGraph.

## 12. Final Recommendations

> **The system foundation is a thin, deterministic Shu Core; agents are replaceable decision plugins; page generation is a replaceable artifact supplier; models are standalone inference services; device integration frameworks only handle resource adaptation.**

The default combination for a typical single-host deployment is: **FastAPI modular monolith + SQLite + a separate single agent worker + external LLM API**. LangGraph is introduced when complex tasks appear; OpenClaw is validated as a sidecar only through the same agent contract. The generative page pipeline likewise connects to Shu through the artifact contract, and can be replaced and evolved independently.

## Appendix A: Framework Reference Sources

- [LangGraph Official Overview](https://docs.langchain.com/oss/python/langgraph/overview)
- [LangGraph GitHub](https://github.com/langchain-ai/langgraph)
- [OpenClaw Official Documentation](https://docs.openclaw.ai/)
- [OpenClaw Multi-agent Routing](https://docs.openclaw.ai/concepts/multi-agent)
- [OpenClaw Session Management](https://docs.openclaw.ai/concepts/session)
- [Home Assistant Developer Documentation](https://developers.home-assistant.io/)
