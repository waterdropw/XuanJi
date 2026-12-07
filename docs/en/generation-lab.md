# Generation Lab (Generation-Side Development & Debugging Workbench)

> Language: English translation of the [Chinese original](../generation-lab.md) — the Chinese docs under `docs/` are primary for local development.

> 2026-12-06: the former single-file `scripts/prompt_lab.py` tool has been refactored into
> the `shu/src/xuanji_shu/lab/` package. **Its positioning is a local development/debugging
> workbench, not a production control plane.**
> Publishing, canary rollout, and rollback of production profiles should go through a separate
> release pipeline
> (see [Shu Reference Architecture §3.4.2](shu-deployment-reference.md#342-generation-config-generation-contract-and-page-artifact-lifecycle)).

## 1. Positioning and Boundaries

| | Generation Lab | Production control plane (not built) |
|---|---|---|
| Users | Generation-side developers/debuggers | Release and operations |
| Where it runs | Local loopback | Controlled service |
| Artifact store | Independent `xuanji-artifacts-lab/` | Shu production artifact store |
| Permissions | Local token; holds no production credentials | RBAC/audit/approval |
| Outputs | Drafts, run records, QEMU logs | Profile publishing, canary, rollback |

The Lab does not write production profiles or write to the production artifact store directly;
its outputs are drafts and evidence, and publishing is a separate step.

## 2. Startup

```bash
# Script entry (development repo)
uv run --project shu python scripts/prompt_lab.py --port 8080

# Or the console script after installation
uv run --project shu xuanji-lab --port 8080
```

Parameters:

| Parameter | Default | Description |
|---|---|---|
| `--host` | `127.0.0.1` | Non-loopback requires `XUANJI_LAB_ALLOW_REMOTE=1` + `XUANJI_LAB_TOKEN` |
| `--port` | `8080` | Also used as the provider's publish loopback address |
| `--artifact-dir` | `xuanji-artifacts-lab` | Development artifact store, run history, and provenance |
| `--qemu-base-url` | `http://10.0.2.2:<port>` | Artifact address reachable from the QEMU guest |

## 3. Capabilities

- **Profile browsing**: list packaged profiles, view name/description/content hash, and load
  `system.md` into the editor with one click; when unedited, the selected profile pin is used
  directly.
- **Prompt lint**: checks `{components}` placeholders and protocol keywords such as
  `component`, `page_draft`, `page_engine`, `page_template`, and `scene_spec`, and estimates
  tokens. It is advisory only, not a substitute for runtime validation.
- **Production-isomorphic generation**: provider → `POST /v1/artifacts` → `/artifacts/<id>/v<N>`;
  the in-page `../threejs-engine/vN` resolves identically to production.
- **Sandbox preview**: generated pages render in an iframe with
  `sandbox="allow-scripts allow-pointer-lock"`, without `allow-same-origin`, and cannot read
  the Lab's token or secret inputs.
- **Run history**: SQLite records the prompt, system prompt, profile pin, model, latency,
  outcome/page_kind/degradation reason, artifact references, and provenance summary; clicking an
  entry restores it.
- **Provenance**: the provider writes `<artifact-dir>/provenance.jsonl`, and the Lab merges it
  into run records by `run_id`.
- **QEMU validation**: sends the current artifacts to `make e2e-shu` and returns a job id, log
  path, and status; only one job is allowed at a time.
- **Spec editor**: visual inspection and draft editing of `scene_spec` (see next section).

## 4. Spec Editor (scene_spec Visualization)

Switch to the "Spec Editor" at the top of the UI:

```
┌──────────────────┬────────────────────────────┬──────────────────────┐
│ Sources/parts    │ Sandboxed 3D preview       │ Property inspector   │
│ default          │ Click a part to select it  │ Geometry/position/   │
│ examples         │ Drag to rotate / zoom      │ color                │
│ drafts           │ Rebuild the page artifact  │ Materials/markers    │
│ Timeline         │ after applying             │ Panel status/metrics │
│                  │                            │ Full JSON (advanced) │
└──────────────────┴────────────────────────────┴──────────────────────┘
```

- Sources: the packaged `default`, template examples (e.g. `industrial-ops`), and Lab drafts.
- Editing: part add/remove/duplicate, geometry types and common parameters,
  position/color/material/markers, `status`/`metrics`, timeline; full JSON as an advanced
  fallback.
- Preview: draft JSON → `validate_scene_spec` → `build_scene_page_html` → publish the
  `spec-<name>` artifact → sandboxed iframe; clicking a part is reported back via the page's
  `XUANJI_PICK:<id>` marker and selects it.
- Saving: drafts are written to `<artifact-dir>/specs/<name>.json`, separate from the packaged
  examples; JSON export is supported. Draft names are limited to lowercase letters/digits/
  hyphens and cannot occupy `default` or example names.
- Boundary: this is a **spec inspector/draft editor** for the existing
  `assembly-workbench` template, not a generic scene DSL/editor; the template runtime is trusted
  code and is not visually editable in the browser.

## 5. Security Model

- All `/api/*` requests require `X-Lab-Token` (generated at each startup and embedded in the page).
- Non-loopback binding is denied by default; even when explicitly enabled, a fixed
  `XUANJI_LAB_TOKEN` is required.
- The generated-page iframe has no same-origin; API keys/auth tokens exist only in the Lab page,
  never enter the preview origin, are never written to run history, and never enter logs.
- `/v1/artifacts` is the provider's publishing contract: browser requests carrying `Origin` are
  rejected, only server-side publishing is accepted; artifact content is public within the Lab
  origin with CORS, so sandboxed pages can import the locked engine.
- Generation failures return only the exception class name; prompts, URLs, or secrets are never
  echoed back to the client.
- Preview is for development: artifact content is visible to the same machine; do not expose
  the Lab to untrusted networks.

## 6. Relationship to Production Release

```
Lab draft (profile prompt/template/spec tuning)
   → run history + provenance + QEMU evidence
   → review/CI
   → publish a new profile version (manifest + content hash)
   → Shu runs a pinned version via XUANJI_GEN_PROFILE
```

The Lab offers no publish button; multi-version/A-B/hot-update are built only after a second
real profile appears.

## 7. Not Yet Implemented

- Batch evaluation sets, deterministic replay/recording, side-by-side multi-model comparison,
  and token/cost statistics.
- Capturing model-generated `scene_spec` directly into the editor (the provider currently does
  not expose the raw spec; needs a debug hook or parsing of the JSON embedded in artifacts).
- Template manifest forms, artifact version diffs, and screenshot ↔ `page_markers` linking.
- Users/permissions/review/approval (belonging to the production control plane, not the Lab).
- The page real-time data feed (see the [draft](page-data-feed.md)).

## 8. Related Documents

- [Scene Templates and the scene_spec Contract](scene-templates.md)
- [Shu Reference Architecture §3.4.2](shu-deployment-reference.md#342-generation-config-generation-contract-and-page-artifact-lifecycle)
- [Development & Debugging Guide](development.md)
- [Page Real-Time Data Feed (Draft)](page-data-feed.md)
- [Display Composition Architecture (Draft)](display-composition.md)
