# Scene Templates and the scene_spec Contract

> Language: English translation of the [Chinese original](../scene-templates.md) — the Chinese docs under `docs/` are primary for local development.

> 2026-12-05 planning update: the 3D workbench and later scenario production paths use
> **trusted scene templates + data-only scene_spec**; arbitrary model HTML is retained as a
> controlled R&D capability, not the production default.
> Related: [Roadmap](roadmap.md) · [Development & Debugging Guide](development.md) · [Architecture](architecture.md)

## 1. Why Templates Instead of Arbitrary Generated HTML

| | Arbitrary generated HTML | Scene template + scene_spec |
|---|---|---|
| Interaction/diagnostics | Relies on the model implementing the contract page by page; a missed item fails silently | Trusted template code guarantees picking/linking/exploding and markers |
| Verifiability | Only whole-screen pixel diffs | Runtime markers + on-screen pixel double evidence, offline regression possible |
| Security boundary | Device executes arbitrary model code; behavior and content hard to constrain | Device executes trusted code + data; spec strictly validated |
| Scenario extension | Regenerate the whole page each time | New scenario = new template + new spec |

Templates only solve **scenario-class** expression: 3D devices, parts, linked panels,
telemetry/timelines, and exploded layouts. Non-scenario rich pages such as charts and
documents continue via `page_draft.html`.

## 2. Runtime Chain

```
model decision ── scene_spec ──> validate_scene_spec() ──> build_scene_page_html()
                                                        │ trusted runtime JS + spec(JSON)
                                                        ▼
                                            page-<run_id> artifact (single-file HTML)
                                                        │
PageView src ◄── /artifacts/page-<run>/v<N> ────────────┘
        │
        └─ in-page `await import('../threejs-engine/v<N>')` (locked engine, the only external dependency)
```

- The template runtime and the spec are inlined into the same page artifact: the artifact hash
  covers both, and modification rounds naturally produce new content; the engine remains an
  independent, versioned, locked artifact.
- The spec is embedded as JSON with `<` / U+2028 / U+2029 escaped before script embedding; the
  engine import accepts only http(s) or artifact-relative URLs and rejects quotes/whitespace/control characters.
- Page artifacts are capped at 512 KiB and the spec at 256 KiB.

## 3. scene_spec (Data-Only)

Implementation: `shu/src/xuanji_shu/web_runtime/threejs/scene_template.py`.

The templates' pure data assets ship with the package and are separated from code:
`template.json` (identity, schema/default/example file names, logical-engine declaration),
`scene_spec.schema.json` (the schema injected into the envelope), `default_spec.json`
(reference instance), and `examples/industrial-ops.json` (the industrial-ops (data-center
operations) example, read via `load_example()`, not injected into the envelope automatically).
The schema constrains only model output; the local
`validate_scene_spec()` remains the security boundary. The engine declaration contains only
id/artifact_id/revision/features, no import URL — import specifiers are resolved at runtime from
published-artifact references.

Top-level fields:

| Field | Description |
|---|---|
| `title` / `style` | Title; `console` (cyan holographic) or `schematic` (amber blueprint) |
| `selected` / `initiallyExploded` | Initially selected part; whether exploded initially |
| `parts[]` | Pickable parts: `id`, `label`, `geometry`, `position`, `color`, optional `rotation`, `emissive`, `metalness`, `roughness`, `opacity`, `wireframe`, `unlit`, `additive`, `fixed`, `explode`, `labelOffset` |
| `panels.parts` | Per-part `status` + `metrics[{label,value,unit}]` + optional `telemetrySeed` |
| `panels.timeline` | Event timeline `[{tag,text}]` |
| `explode.factor` | Exploded-displacement factor |
| `decorations` | Optional grid/particles/ground rings/wireframe shells |

Geometry primitives: `box / cylinder / cone / sphere / icosahedron / torus / tube`.
Validation strictly rejects unknown fields, duplicate ids, invalid colors, non-finite numbers,
control characters, over-limit counts (≤48 parts, ≤12 timeline events, ≤8 ground rings), and any
`html/script/url`-like code fields. **The spec allows only data and is never executed.**

Exploded displacement: when `explode` is not provided, parts move radially outward relative to
the scene center; `fixed` parts and ground-anchored parts (`position.y < 0.01`) stay put.

## 4. Page Runtime Contract

- Drag to rotate, wheel/two-finger zoom, click to pick and highlight, linked panels, explode
  toggle (driven by `pointerup`; the synthesized `click` is unreliable under Cog kiosk), and no
  timer-driven animation when idle.
- Capture parameters: `?style=`, `?sel=`, `?explode=`, `?debug=1` (the status bar echoes the most
  recent pointer/key events).
- Machine-readable markers: the page both `console.log`s and `postMessage`s to the shell; the
  shell accepts only short markers matching a fixed whitelist syntax sent by the current PageView
  iframe, written into `page_markers` in `/run/xuanji/diagnostics.json` (with a monotonic
  `marker_seq`). Under Cog/WPE the iframe console does not land in `/tmp/cog.log`, so the shell
  relay is authoritative.

| Marker | Semantics |
|---|---|
| `XUANJI_PAGE_READY` | First frame rendered |
| `XUANJI_PICK:<id>` | Pointer click picked a part (before PANEL) |
| `XUANJI_PANEL:<id>` | That part's linked panel finished rendering |
| `XUANJI_PART:<id>:<x>,<y>` | The part's projected coordinates within the page viewport (reported on first frame, for stable e2e click targeting) |
| `XUANJI_EXPLODE:0\|1` | State on first frame and after each explode toggle |
| `XUANJI_CONTROL:explode:<x>,<y>,<w>,<h>` | Rectangle of the explode control within the iframe viewport |

e2e injects clicks after mapping page coordinates to screen coordinates using
`page_view_bounds` from shell diagnostics (the PageView iframe content box), and uses markers in
`page_markers` with `marker_seq` greater than this round's cursor as runtime evidence. When
PageView is the business-tree root, the shell enters fullscreen page mode (no shell chrome
borders/margins); the template click-targets parts using the projected coordinates reported via
`XUANJI_PART`, hitting reliably regardless of initial explosion or layout.

- Panel values and curves currently come from **local simulation** of static spec values and
  `telemetrySeed`, not live capture. Wiring captured values into page subscription, host relay,
  and `scene_spec` data binding is a planned design; see
  [Page Real-Time Data Feed (Draft)](page-data-feed.md).

## 5. Generation Channel

- Only when `allowed_tools` contains `page.render` and the engine artifact can be published does
  the envelope inject `page_template` (`name/version/spec_schema/example_spec`) and
  `page_engine`.
- `example_spec` is a reference instance (the existing energy core workbench), **not a fixed
  template**: for similar requests the model stays close to its part structure, labels, relative
  positions, color scheme, and panel layout; for different devices/layouts in the same scenario
  category the model rewrites part counts, geometry, positions, colors, panels, and the
  timeline. The template runtime contains no device-specific logic and executes only data.
- The model outputs `scene_spec` first; on local validation failure it falls back to
  `page_draft.html`, then to plain text. The model evidence log records
  `page_kind: scene|html|none` (no content).
- Offline mode: when workbench command keywords are hit, a template page built from the default
  spec is published (modification requests use the `initiallyExploded + anomalous part`
  variant), enabling regression of the whole interaction chain without a model.

## 6. Template Extension Points and Deployment Boundaries

- Templates plug in via the `TEMPLATES` registry/configuration: identity and pure data assets are
  declared by `template.json` (name/version/schema/default_spec/logical engine); adding a scene
  template = manifest + schema + reference spec + runtime build function, with no changes to
  shu core; later they can migrate to independent versioned artifacts.
- **Cross-scenario example (same template)**: `web_runtime/threejs/examples/industrial-ops.json`
  is read via `scene_template.load_example("industrial-ops")` and describes an
  industrial-ops (data-center operations) diagnosis (two rows of racks, UPS units, precision air
  conditioning, cable trays, cooling piping, a red anomalous rack, load/temperature/power/alarm
  panels, and an alarm timeline). Verified: the same `assembly-workbench` template renders it
  directly and passes device-side picking/linking/explode acceptance.
- **Auto-framing**: the template automatically adjusts camera distance by part bounding spheres
  (the reference energy-core scene keeps its original distance), so wide assemblies such as data
  centers are not cropped.
- The device executes only trusted template code + data-only specs. Arbitrary model HTML is
  retained solely as a controlled R&D capability, not the production default.
- Generation prompts, scene templates, and evaluation assets are maintained as independent data
  assets, not mixed into the shu core code path (see the [Roadmap](roadmap.md)).
- For the lifecycle boundaries of generation configurations (Profiles), generation contracts, and
  page artifacts — including provenance sidecar records, Profiles being non-editable in place,
  and engine versions referenced by pages being exempt from quota reclamation — see
  [Shu Reference Architecture §3.4.2](shu-deployment-reference.md#342-generation-config-generation-contract-and-page-artifact-lifecycle).
- For the layering and boundaries of A2UI, `Scene3D` host components, and video/overlay, see
  [Display Composition Architecture (Draft)](display-composition.md).

## 7. Non-Goals (Current Phase)

- A generic scene editor/DSL, automatic multi-template selection, template licensing/billing.
- Replacing all rich-page generation with templates; non-scenario pages still go via
  `page_draft.html`.
- Arbitrary third-party scripts or external resources inside templates.
