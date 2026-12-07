# Page Real-Time Data Feed (Draft)

> Language: English translation of the [Chinese original](../page-data-feed.md) — the Chinese docs under `docs/` are primary for local development.

> Draft as of 2026-12-06: pages generated today are **one-shot static artifacts**; once a page is loaded it receives no live telemetry data. This document defines the proposed pipeline, contracts, lifecycle, and implementation slices, which are **not yet implemented** and do not represent existing protocols or device-side support. Related: [Scene templates and scene_spec](scene-templates.md) ·
> [Shu reference architecture §3.4](shu-deployment-reference.md#34-generative-web-presentation-pipeline-next-step-plan) ·
> [Session/Surface protocol §16](session-surface-protocol.md#generative-web-display-ceiling-verification-new-priority-direction-2026-12-04) ·
> [Roadmap](roadmap.md).

## 1. Current State and Gaps

The current pipeline is **snapshot-based**:

```
scene_spec / page_draft → validate/build → POST /v1/artifacts
→ surface.switch{PageView.src} → iframe loads → afterwards responds only to local pointer interactions
```

There is no data entry point after the page loads. The specific gaps:

| Stage | Current state | Gap |
|---|---|---|
| Telemetry source → Shu | No data ingestion path | Need ingest and data source adapters |
| Shu → device | Device WS only accepts `surface.switch/patch/blank`, pong, device.ready | Need data messages subscribed per current view |
| Device shell → page | Only one-way page → shell diagnostic marker `xuanji-page-marker` | Need a shell → page data channel |
| Page data binding | `scene_spec` only has static values; `telemetrySeed` is an in-template sine simulation (`scene_template.py`) | Need declarative bindings and runtime updates |
| Lifecycle | No subscription concept | Need cancel/drop semantics for view switch, screen off, reconnect, and stale views |

The two existing mechanisms that "look live" are not real telemetry:

- `telemetrySeed` + a local sine curve: pure frontend simulation, not preserved across reloads.
- Shared counters / `surface.patch`: they update declarative UI **outside** the PageView; when the PageView is the root node it is full-screen page mode with no sibling panels.

## 2. Goals and Non-Goals

**Goals**

- Telemetry values update the state, metrics, and charts of an already generated page **without reloading the page**.
- Data only flows into **declarative bindings** of trusted templates; no out-of-page code execution and no arbitrary network access.
- Tied to `session_id` / `view_rev` / `run_id`: stale views, stale pages, and late-arriving data after disconnects are dropped, without affecting the control channel.
- When no data is available the page stays static or locally simulated, and never becomes unusable because of a data source failure.

**Non-goals (explicitly out of scope in v1)**

- Pages connecting to telemetry sources or arbitrary URLs by themselves; pages still only allow the import-locked engine.
- Using live data to change geometry, part counts, layout, or colors (those belong to regeneration / new artifact versions).
- Video streams, per-frame model inference, multi-user collaborative editing, and persistence/replay of historical data.
- Exposing credentials, business actions, or admin interfaces to pages.

## 3. Overall Pipeline (Host Relay)

```
Telemetry source ──ingest──> Shu (data source adapters + subscription registry + rate limiting/merging)
                     │  subscribes per (device, surface, session, view_rev)
                     ▼
Device WS  page.data {session_id, view_rev, run_id, feed, seq, values}
                     │
                     ▼
Device shell (host of the current PageView iframe)
  - validates source / current view / size / type / seq
  - forwards only to the current iframe
                     │  postMessage xuanji-page-data
                     ▼
Trusted scene template (data bindings)
  - updates status / metrics / charts
  - drops stale seq; does not change the idle-motion policy
```

Reasons for choosing a host relay instead of a direct page connection:

1. The PageView iframe is a sandboxed opaque origin, and the generation policy forbids external resources; the host relay is the only path consistent with the existing security boundary.
2. Shu already owns the Session/Surface/version semantics, so it can authorize, rate-limit, and clean up per current view.
3. Pages never touch credentials; data source addresses and authentication stay on the Shu side.

## 4. Contract Draft

### 4.1 Shu → Device: `page.data`

```json
{
  "type": "page.data",
  "device_id": "panel-1",
  "boot_id": "boot-a",
  "surface_id": "main",
  "session_id": "sess-...",
  "view_rev": 42,
  "run_id": "a1b2c3...",
  "feed": "energy.core",
  "seq": 17,
  "ts": "2026-12-06T10:30:12.345Z",
  "values": {"output": 96.4, "temperature": 41.2, "status": "steady"}
}
```

| Field | Constraints |
|---|---|
| `session_id` / `view_rev` | Must match the device's current view; drop on mismatch |
| `run_id` | The run that generated the page; used for debugging and provenance association |
| `feed` | `^[a-z0-9][a-z0-9-]{0,31}\.[a-z0-9][a-z0-9-]{0,31}$`, within the page's subscribed whitelist |
| `seq` | Monotonically increasing per `(session_id, view_rev, feed)`; used only for ordering, gaps are allowed |
| `values` | Flat object, ≤32 keys; values are finite numbers/booleans/strings ≤128 chars; nested objects, code, and URLs are forbidden |
| Entire message | ≤8 KiB UTF-8; the server merges per feed into the latest values, ≤10 Hz |

The server merge policy is **latest-wins**: within a flush cycle only the latest set of values is kept per feed, nothing is queued; when the send buffer is congested, values are dropped rather than blocking surface messages.

### 4.2 Device → Shu: `page.subscribe` / `page.unsubscribe`

After the page finishes loading, the template derives the required data sources and forwards them through the shell:

```
Page → shell   {type:"xuanji-page-subscribe", feeds:["energy.core"]}
Shell → Shu    {type:"page.subscribe", device_id, boot_id, surface_id,
                session_id, view_rev, feeds:["energy.core"]}
Shu → shell    {type:"page.subscribe.rejected", reason:"stale_view|unknown_feed|too_many_feeds"}
```

- `feeds` ≤8 entries; the shell validates that the source is the current `pageFrame`, otherwise it ignores the message.
- Shu authorizes per the current `session_id/view_rev` and the feed whitelist; if the view has changed, the subscription is rejected.
- `page.unsubscribe` is an optional optimization; the shell best-effort sends it on iframe replacement, screen off, and disconnect, and Shu must also cancel automatically when the view changes or the connection drops.
- v1 does not define per-message data ACKs; data has idempotent latest-value semantics.

### 4.3 Shell → Page: `xuanji-page-data`

```json
{
  "type": "xuanji-page-data",
  "feed": "energy.core",
  "seq": 17,
  "ts": "2026-12-06T10:30:12.345Z",
  "values": {"output": 96.4, "temperature": 41.2, "status": "steady"}
}
```

- The shell only sends to the current `pageFrame.contentWindow`, and validates the payload against the constraints in 4.1 first.
- The target origin can only be `*` (the iframe has an opaque origin), so the page side must check `ev.source === window.parent` and re-validate `type/feed/seq/values`; never trust the origin string.
- The page records the last `seq` per `(feed)` and drops any `seq <= last` directly.

### 4.4 scene_spec Data Bindings (v1 Scope)

At generation time the model only declares **bindings**, not live values:

```json
{
  "panels": {
    "parts": {
      "core": {
        "status": "Core reaction chamber running",
        "statusSource": "energy.core.status",
        "metrics": [
          {"label": "Output energy", "value": 96.4, "unit": "%",
           "source": "energy.core.output"},
          {"label": "Temperature", "value": 41.2, "unit": "°C",
           "source": "energy.core.temperature"}
        ]
      }
    }
  }
}
```

Constraints and semantics:

- `source` / `statusSource` have the format `<feed>.<field>`; feed names are derived automatically from the bindings, and the page subscribes accordingly.
- `value` is kept as the **first-frame fallback value**; the static value or local simulation is shown until data arrives.
- v1 only allows updating `status` and `metrics[].value`; chart bindings and part visibility/color changes are left to later versions (the latter require regeneration and never go through the live channel).
- `validate_scene_spec()` adds format, duplicate, count, and "data-only" validation; unknown fields are still rejected.

### 4.5 Relevance, Staleness, and Errors

| Event | Behavior |
|---|---|
| `view_rev` does not match the current view | Shell drops it; no fallback, no retry |
| `session_id` mismatch | Drop |
| `seq <= last` (same feed) | Page drops it |
| `seq` gap | Accept the latest values; no backfill/replay |
| Feed not subscribed / unknown | Shu rejects the subscription or stops pushing |
| Data source down | Shu stops pushing; the page keeps the last values and displays statically |
| Shell/page crash | The control channel and Surface recovery flow are unaffected; after reload the page re-subscribes |

## 5. Subscription Lifecycle

```
PageView displayed / ACK
  → after the page sends READY, it sends subscriptions
  → the shell validates and forwards to Shu with the current session/view_rev
  → Shu authorizes, registers, and pushes on each tick
  → surface.switch / patch / blank / iframe replacement / WS disconnect → cancel
```

- **Creation**: the page must wait for `XUANJI_PAGE_READY` before subscribing, to avoid coupling first-frame rendering with the data channel.
- **Update**: within the same view, subscribing once is enough; internal selection changes on the page do not change the subscription set.
- **Cancellation**: view change, screen off, page replacement, disconnect, subscription timeout; the Shu side is authoritative, and shell-side unsubscription is only a best-effort optimization.
- **Reconnect**: the shell re-subscribes after `surface.resync`/re-ready; Shu sends the current latest values on the next tick without backfilling history.
- **Backpressure**: rate-limit merging per feed; the total budget follows device constraints; surface control messages have higher priority than data messages.

## 6. Security Boundary

- **Data-typed**: `values` only allows numbers/booleans/short strings; HTML/JS/URLs/nested objects are forbidden; validated twice by shell and template.
- **Host relay**: pages never connect directly to telemetry sources and never touch credentials; Shu handles source authentication and the whitelist.
- **Source validation**: the shell only accepts subscription messages from the current `pageFrame` and forwards data only to the current iframe; pages only accept messages from `window.parent`.
- **View binding**: `session_id + view_rev` provides stale-view prevention for old pages/old callbacks; late-arriving data is dropped.
- **Failure isolation**: any error in the data channel must not affect the control channel, screen on/off, reconnection, or Surface receipts; on data source failure the page degrades to static/simulated.
- **Artifact immutability**: live values are never written back into the page artifact; artifacts remain immutable, content-addressed, and reproducible.
- **Capability negotiation**: the device declares `page.data` in `device.hello.capabilities`; old shells or devices without the declared capability do not enable push, and the page runs in no-data mode.

## 7. Generation and Provenance

- Prompt additions: prefer declaring bindings with `source`/`statusSource`; keep static fallback values when no real data source exists; hard-coding telemetry values as "live" is forbidden.
- `validate_scene_spec()` validates binding expressions and referenced parts, keeping the "data-only" rule.
- Provenance records the **feed contract version and feed names**, not live values; the page artifact remains reproducible per profile/template/engine, and live data only belongs to the session at that time.

## 8. Implementation Slices and Acceptance

| Slice | Content | Acceptance |
|---|---|---|
| **A: End-to-end skeleton** | Contract doc + shell subscription/forwarding + template listeners + shared counters as the first real feed (offline deterministic source) | After the counter increments, panel values/curves update without reloading the page; stale data is dropped after `view_rev` changes; updates stop after screen off/switch; no regression in the control path |
| **B: Shu-side ingestion** | Ingest adapters, subscription registry, whitelist, rate limiting and merging, disconnect cleanup | Multiple concurrent feeds, rate limiting effective, automatic cancellation on disconnect, control messages unaffected by data bursts |
| **C: Generation bindings** | `source/statusSource` validation, prompts, provenance feed records | Model-generated pages declare bindings and fall back to static values without data; illegal bindings are rejected |
| **D: Lifecycle and performance** | Reconnect/stale-view/backpressure/resource-reclaim e2e; hardware performance | Late data does not cause stale views; reconnect restores the latest values; no continuous drawing after data stops; panel update latency meets the target |

Initial budget (to be calibrated by real measurements, not a commitment): per feed ≤10 Hz, per message ≤8 KiB, per page ≤8 feeds, p95 ≤100 ms from Shu dispatch to page draw per update (excluding telemetry source latency).

## 9. Open Questions

- Ownership of feed naming and the whitelist: per template, per profile, or a global registry on the Shu side?
- Scope of telemetry source adapters: first batch limited to shared counters/test sources, or straight to HTTP/MQTT/Modbus?
- Whether data may drive a limited set of animation parameters (e.g. highlight intensity), or whether status/metrics are strictly enforced?
- Whether e2e tests should record a short data segment for replay, and the privacy/retention policy.
- Fan-out and budget allocation when multiple screens/devices subscribe to the same feed.
- Grayscale rollout for old shells: should the capability switch live in shell config, device hello, or Shu-side policy?

## 10. Relationship to Existing Documents

- Protocol semantics: the new messages are an **added display payload**; they do not change the existing fields of `surface.switch/patch/blank` and `PageView`; before landing, they must be confirmed separately in the
  [Session/Surface protocol](session-surface-protocol.md).
- Template contract: the binding fields of `scene_spec` require synchronized updates to
  [Scene templates and scene_spec](scene-templates.md) and `validate_scene_spec`.
- Generation assets: the feed contract and binding versions are part of the generation contract and are versioned together with
  [§3.4.2 Lifecycle](shu-deployment-reference.md#342-generation-config-generation-contract-and-page-artifact-lifecycle); the page artifact itself contains no live data.
- Display composition: host components for A2UI, `Scene3D`, `VideoWall`/overlay and the display-level composition boundary are described in
  [Display composition architecture (draft)](display-composition.md).
