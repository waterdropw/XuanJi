# Display Composition Architecture: A2UI, 3D, and Video Renderers (Draft)

> Language: English translation of the [Chinese original](../display-composition.md) — the Chinese docs under `docs/` are primary for local development.

> 2026-12-06 draft, **not yet implemented**. Defines, under the premise that A2UI is the 2D
> composition model, the boundaries between `Scene3D`, `VideoWall`, host components, and
> display-level composition.
> 2026-12-07 update: A2UI v1.0 is frozen and released; XuanJi's decision is to **adopt v1.0
> as the 2D composition language**;
> the adjudication principle is that trusted-anchor/boundary/contract conflicts prioritize
> A2UI semantics, and only what it cannot cover is built in-house.
> Item-by-item adjudication in [§8](#8-a2ui-v10-adoption-decision-and-conflict-adjudication-2026-12-07).
> Related: [Shu Reference Architecture §3.4](shu-deployment-reference.md#34-generative-web-presentation-pipeline-next-step-plan) ·
> [Scene Templates](scene-templates.md) · [Page Real-Time Data Feed](page-data-feed.md) ·
> [Generation Lab](generation-lab.md)

## 1. Conclusions

- **A2UI is the UI composition language, not the only execution engine.**
- `Scene3D` is a **host component** in the A2UI catalog: it occupies one rectangular region, and its content is rendered by a 3D renderer.
- `VideoWall`, hardware overlays, multi-plane, picture-in-picture, and fullscreen layers are **peer display composition layers**, not stuffed into A2UI's 2D layout.
- A single renderer fullscreen (pure 3D or pure video) may skip the outer 2D surface.
- Privileged renderers (video overlay/DRM planes) are authorized and allocated resources only by the display host; pages/A2UI components cannot bring them up directly.

Decision rule:

> **Participates in 2D layout → A2UI host component; participates in display-level composition → display composition layer.**

## 2. Terminology Alignment (Following A2UI)

| Name | Meaning |
|---|---|
| Catalog / `catalogId` | Component capability catalog: which components can be drawn, props/events/schema |
| Component | A component in a Surface; a 2D component or a host component |
| Props / Children | Component parameters and child references (flat adjacency list) |
| DataModel | State of each Surface, addressed via JSON Pointer |
| Surface / `surfaceId` | An instance managed by one renderer (components + dataModel) |
| Renderer | Trusted code implementing a catalog |
| Action | A semantic event produced by user interaction |
| **Host component** | Still a Component; its renderer only occupies a region and manages the lifecycle, handing content to another renderer/surface (like iframe/portal/SurfaceView) |

## 3. Three Modes

### 3.1 Single Renderer Fullscreen

The top-level surface belongs directly to the scene or video catalog, with no outer 2D:

```json
{
  "type": "surface.switch",
  "surface_id": "main",
  "view_rev": 7,
  "surface": {
    "surfaceId": "scene-main",
    "catalogId": "xuanji/scene/assembly-workbench@1",
    "components": [ ... ],
    "dataModel": { ... }
  }
}
```

Suits pure 3D kiosks and pure video walls. The display host still owns `view_rev`, input, and
action routing, but it is not a 2D UI renderer.

### 3.2 A2UI Composition + Host Component

The 3D viewport as one rectangle in the A2UI layout:

```json
{
  "surfaceId": "main",
  "catalogId": "xuanji/display@1",
  "components": [
    {"id": "root", "component": "Row", "children": ["panel", "scene"]},
    {"id": "panel", "component": "Card", "props": {"title": "Part Details"}},
    {"id": "scene", "component": "Scene3D", "props": {
      "surfaceId": "scene-main",
      "catalogId": "xuanji/scene/assembly-workbench@1",
      "artifact": {"artifact_id": "page-a1b2", "version": 3},
      "mode": "composed"
    }}
  ],
  "dataModel": { ... }
}
```

`Scene3D`'s props carry only mounting info, not parts/materials/cameras.

### 3.3 Display Composition

Display-level composition only describes layers, regions, z-order, and input mapping; A2UI is just one of its layers:

```json
{
  "compositionId": "surveillance@1",
  "layers": [
    {"id": "ui", "type": "a2ui", "surfaceId": "main", "z": 20},
    {"id": "scene", "type": "scene3d", "surfaceId": "scene-main", "z": 10},
    {"id": "video", "type": "videowall", "surfaceId": "video-main", "z": 0,
     "region": {"x": 0, "y": 0, "w": 1, "h": 1}}
  ],
  "planeBudget": {"overlay": 2, "gpuFallback": true}
}
```

Composition layers **do not build a second 2D layout engine**; they only manage renderer
regions/layers/planes and privileged resources.

## 4. Why Split This Way

| Dimension | In the A2UI catalog (host component) | Peer display composition |
|---|---|---|
| 2D layout | ✅ Follows Row/Column/Card | Not suitable |
| 3D viewport embedded in a rectangle | ✅ Natural | Over-engineering |
| z-order / plane / overlay | ❌ 2D layout cannot express it | ✅ Native |
| Picture-in-picture / fullscreen layer switching | ❌ Awkward | ✅ Native |
| Privileged renderer authorization | Risky | ✅ Unified management by the display host |
| Agent generation | ✅ One component tree | One extra schema layer |
| Isolation and replacement | ✅ Embedded in a sandbox | ✅ Independent per layer |
| Implementation complexity | Medium | Medium-high, but boundaries are clear |

- `Scene3D` is a viewport embedded in a rectangle; placing it in A2UI is the most natural.
- `VideoWall` needs DRM overlay planes, hardware-decoded DMABuf, z-order, and input coordinate
  mapping; these are not A2UI's responsibility and must be handled uniformly by the display host.

## 5. Agent-Generated Compositions

**Do not let agents freely generate multi-layer surfaces + multiple catalogs + cross-surface wiring.**

Recommended two-stage approach:

1. **Agent picks a composition preset**: `single-scene`, `scene-with-panel`, `video-wall`,
   `split-view`; only slots and data are filled in.
2. **Agent generates content**: `scene_spec`, 2D dataModel, feed/stream references.
3. **Shu expands the preset**: fills in `surfaceId`, `catalogId`, renderer, artifact, and plane
   budgets; validates catalog/schema/limits, and returns structured errors for the model to fix
   when necessary.

Composition roots and host-component wiring belong to trusted server-side code, not to freeform
model output.

## 6. Security and Lifecycle

- Catalog whitelist; host components accept only Shu-resolved catalog/renderer/artifact/stream references and reject arbitrary URLs/code.
- 3D pages still live in sandbox iframes; video/overlay is authorized by the display host's allowlist and
  plane manager.
- Input mapping: overlay/video planes do not receive touch; the display host maps coordinates to regions and produces actions.
- `view_rev` gives unified atomicity; renderers, surfaces, planes, and streams are released on layer switch/screen-off/reconnect.
- Actions carry `surfaceId` and are routed by the display host to Shu/agents; high-frequency interaction stays local to the renderer.
- Version pinning: display catalog, scene catalog, renderer, backend, and composition schema
  are all recorded in provenance.

## 7. Non-Goals

- A generic 3D DSL or a generic scene editor.
- Letting agents write host-component wiring or arbitrarily nested surfaces directly.
- Letting pages/A2UI components directly control privileged renderers, DRM planes, or video stream addresses.
- Rebuilding a generic 2D/3D layout engine at the composition layer.

## 8. A2UI v1.0 Adoption Decision and Conflict Adjudication (2026-12-07)

> Adjudication principle (decided 2026-12-07): **when trusted anchors, boundaries, or contracts
> conflict with A2UI v1.0, A2UI semantics win; only what A2UI genuinely cannot cover is built
> in-house.** In-house parts must state the "A2UI does not cover this" rationale; no second,
> parallel set of semantics alongside A2UI is introduced.

A2UI has frozen v1.0 (moved to the a2ui-project organization, Apache-2.0, with a formal spec, JSON
Schema, an Evolution Guide, and vendor renderers/endorsements), lifting the earlier reservation of
"ecosystem evolving fast; not adopting for now". Item-by-item adjudication:

| Conflict point | A2UI v1.0 position | Original XuanJi approach | Adjudication |
|---|---|---|---|
| 2D composition format | `updateComponents` flat adjacency list + catalog JSON Schema | In-house nested tree + hand-written prop whitelist | **Adopt A2UI**: the 2D composition format is unified as the A2UI surface payload (see contract changes below) |
| Trusted anchor | The catalog is declared and pre-installed by the host; anything in the catalog is trusted | Whitelist + hand-written validation rules per component | **Adopt A2UI**: the trusted anchor is unified to the catalog (pre-installed, versioned, shared by Shu/shell), and device vocabulary = catalog content |
| Client actions | `action {event, context}` sent back to the agent side | `op` → Shu Action Broker permission/confirmation/audit | **Adopt the A2UI message shape, routing consolidated to Shu**: events must be declared in the catalog; device/business events are mapped by the host onto the Action Broker allowlist, with catalog declarations serving as the carrier of permission expression (host-side metadata, not a protocol fork) |
| Sandboxed generated code | Official spectrum tier 3: generated HTML/JS runs in `<iframe sandbox>` (MCP Apps embedding) | PageView sandbox + one-way marker relay | **Adopt the A2UI sandbox model**: iframe sandbox flags and postMessage validation align with official semantics; PageView is the host implementation of that tier |
| Device real-time data | Not covered (page data feed / subscription lifecycle undefined) | `page.data`/`page.subscribe` host relay ([page-data-feed.md](page-data-feed.md)) | **Keep in-house**: neither A2UI nor MCP Apps covers device data feeds; when implemented, message validation rules reuse A2UI sandbox-bridge semantics where possible |
| Session/orchestration semantics | Only `surfaceId`; no session/`view_rev`/priority/expiry/screen-off | Session/Surface + `view_rev` stale-view prevention | **No conflict; keep in-house**: A2UI is the surface payload format; the XuanJi orchestration envelope wraps it on the outside and does not enter A2UI semantics |
| First-frame determinism | Supports static payloads (server-driven UI mode) | First frame references only pre-installed components, no remote JS | **Adopt A2UI**: the first frame is a static A2UI surface with the catalog pre-installed in the shell; when the catalog is missing or capabilities are unnegotiated, fall back to a deterministic shell page |
| Size/depth limits | Unspecified in the spec; hosts decide | Hand-written limits of 64KiB/512 nodes/depth 32 | **Retained as host constraints**: written into device capability declarations and Shu-side validation parameters; not protocol semantics |

Contract-layer changes:

- `AgentDecision` exposes an optional `surface` field (the
  A2UI v1.0 inline payload: components + dataModel) — plain-text answers
  do not produce a UI tree; when only `message` is present, the shell renders a deterministic
  message panel.
- Surface validation is JSON Schema validation against the shared catalog; security
  properties such as whitelist rejection, size/depth limits, and PageView having no children move
  into catalog validation semantics with nothing dropped.
- The current `surface.patch`/shared-counter 2D-side updates are unified into A2UI
  `updateDataModel` (JSON Pointer bindings), merging with the 2D data
  path of the [page real-time data feed](page-data-feed.md).
- Renderer selection (**updated 2026-12-08: the official SDK route has landed**): `@a2ui/web_core
  0.17.0` + `@a2ui/lit 0.17.0` + basic catalog v1 are pre-built into a dependency-free
  single-file ESM (529KB, `web_runtime/a2ui/renderer.esm.min.js`), following the same
  vendored + sha256-pinned + versioned-artifact pattern as `threejs-engine` (triple
  provenance anchors: lockfile sha256 / npm tarball SRI / upstream commit); the shell's
  hand-written renderer and state management are retired.
- **Official SDK integration route (updated 2026-12-08)**: the device-side official renderer
  chain P0–P3 has landed — P0 artifact-ization (reproducible docker build + triple provenance
  anchors + contract tests), P1 shell→page `page.a2ui` downstream (session/`view_rev`
  validation + size cap), P2 page→Shu `xuanji-page-action` upstream (action-name lexing +
  Action Broker allow-list), P3 e2e `a2ui_sdk_case` (official eval fixtures rendered by the
  vendored SDK, schema validation zero-error / zero-degradation; the Book Now touch loop has
  one remaining break: QEMU mouse injection does not synthesize click — the real-device
  touchscreen touch path is unaffected; pending QEMU 9.1+ virtio-multitouch or guest uinput
  touch injection). Adopting the official Python SDK on the Shu side (catalog negotiation,
  skill generation, compiling model output into wire-stable messages) remains the evolution
  path.
- **One chain for 2D+3D (added 2026-12-07)**: register `Scene3D` as a custom A2UI catalog host
  component, following the official `catalog-vegachart` precedent (a catalog component that
  renders a complex spec: payload = scene_spec / trusted-template artifact reference, rendering
  = trusted 3D scene-template code). 2D and 3D then share the same session/surface/`view_rev`
  chain, and multi-turn edits unify into A2UI incremental messages (2D `updateDataModel`, 3D
  scene patch); worth proposing upstream.
- The three-tier presentation spectrum holds: A2UI catalog composition (this section) →
  `scene_spec` trusted templates ([scene-templates.md](scene-templates.md)) → sandboxed generated
  pages (PageView). `artifact_request` and `surface` each govern their own tier.

## 9. Open Questions

- Minimal fields and region model of the composition schema (normalized coordinates/pixels/constraints).
- Minimal set of host-component props; `preset` expansion rules.
- Host-side metadata format for catalog event → Action Broker permission scopes.
- Overlay plane budgets and the trigger conditions for GPU texture fallback.
- Authorization, privacy, and recording policies for video feeds.
- The set of Agent composition presets and evaluation criteria (success rate/repair rounds/tokens/latency).

## 10. Related

- [Shu Reference Architecture §3.4.2: Lifecycle of Generation Profiles, Generation Contracts, and Page Artifacts](shu-deployment-reference.md#342-generation-config-generation-contract-and-page-artifact-lifecycle)
- [Scene Templates and scene_spec](scene-templates.md)
- [Page Real-Time Data Feed (Draft)](page-data-feed.md)
- [Generation Lab](generation-lab.md)
- [Roadmap](roadmap.md)
