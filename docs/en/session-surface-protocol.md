# XuanJi Session and Surface Protocol Evolution Design

> Language: English translation of the [Chinese original](../session-surface-protocol.md) — the Chinese docs under `docs/` are primary for local development.

> Status: design confirmation draft dated 2026-12-02. This document describes the evolution direction after v0.1; it does not change the message definitions of the existing "XuanJi UI Protocol v0.1", nor does it imply that the features are already implemented.
>
> Core constraint: **v0.1 stays minimal and frozen; the device side is only responsible for display, input, and power execution, and does not store Session/UI/business caches; Sessions, routing, state, and actions are managed centrally by the edge/cloud.**

Related documents: [UI Protocol v0.1 and Industry References](ui-protocol.md) · [Architecture and Implementation Plan](architecture.md) · [Edge/Cloud Node Planning](edge-cloud-planning.md) · [Memory Model and Baseline Optimization](memory-optimization.md) · [XuanJi Shu Typical Deployment Reference Architecture](shu-deployment-reference.md)

## 1. Goals

The follow-up protocol needs to support:

1. Automatic device registration and entry into the ready state after boot.
2. Real-time switching between events, applications, and Agent Sessions on the device side.
3. Display-target decisions made by the edge/cloud based on input content, input source device, Session needs, device role, and logical location.
4. The same Session can be presented on multiple devices/Surfaces, with each Surface displaying independently.
5. Screen-off into low power when idle, while keeping the control channel and wake-up capability.
6. Both local input and edge/cloud proactive events can wake the device and deliver a display.
7. During fast switching, late-arriving messages, weak-network reconnects, and concurrent actions, there must be no stale-view, duplicate execution, or state loss.
8. Legacy v0.1 devices continue to work as a minimal compatibility special case.

## 2. Core Design Decisions

Adopted:

> **A single WebSocket/WSS + multi-Session orchestration in XuanJi Shu + full-switch of the current Surface + `view_rev` out-of-order prevention.**

Not adopted:

- One device-side WebSocket per Session.
- Storing multiple background Sessions or UI Snapshots on the device side.
- Device-side switching first with edge/cloud correction afterwards.
- Restarting Cog or reloading the entire SPA on switching.
- The cloud directly manipulating individual screens across layers.
- Switching to video pixel streaming for ordinary display switching.

"Multiplexing" mainly happens in XuanJi Shu: multiple Sessions, backend processing, and device routing share the device-side control channel. By default, the device side only receives the updates needed by the current Surface, not all background Session traffic.

## 3. Objects and Identifiers

| Name | Meaning |
|---|---|
| `connection_id` | One instance of a physical connection; changes after reconnecting |
| `device_id` | Stable logical device identity, issued by the production line/fleet system; not equal to MAC, hardware serial number, or connection ID |
| `boot_id` | Identifier of one boot of the device; used to distinguish connections and state before and after a reboot |
| `Surface` | A logical UI container at the protocol and application layer; can independently bind a Session and own an independent display version |
| `surface_id` | Identifier of a Surface, e.g. `main`, `status`, `media`, `secondary` |
| `session_id` | A user task, application context, or persistent event context; decoupled from devices and connections |
| `run_id` | One Agent execution within a Session; a Session can contain multiple Runs |
| `app_id` | An application/service that provides components, actions, and business capabilities; one App can have multiple Sessions |
| `event_id` | Identifier for event deduplication, tracking, and delivery correlation |
| `action_id` | Identifier of one action execution |
| `idempotency_key` | Idempotency key that prevents duplicate execution on action retries |
| `input_seq` | Monotonic sequence number of device-side inputs within the same `boot_id`; used to prevent old inputs from being routed over newer inputs |
| `view_rev` | Monotonic display version assigned by XuanJi Shu for each Surface within the current control flow; uniformly orders switches, increments, and screen-off; after a reconnect, a new version baseline is established via a complete Snapshot |

A Surface does not correspond to a DRM/GBM Surface, an independent Cog process, or a desktop Window, and does not imply title bars, stacking, scaling, or a window manager. By default, the same WPE shell still manages the current Surface.

Ordinary events do not automatically create Sessions. Only events that need continuous tracking, confirmation, or a processing flow are promoted into event Sessions.

### 3.1 Sequence and Version Assignment Rules

- **`input_seq` baseline**: on a new connection (including reconnects), the device side reports `last_input_seq` in the registration message, and XuanJi Shu resets the baseline for that `boot_id` accordingly; late-arriving inputs from the old connection (old `connection_id`) are dropped directly and do not participate in routing — otherwise Shu cannot distinguish "recounting after reconnect" from "late-arriving input on the old connection", and all new inputs would be misjudged as stale.
- **`view_rev` assignment**: each Surface increments monotonically and independently; `surface.blank` consumes one version, and a `surface.switch` after wake-up must be greater than the `view_rev` of the most recent blank; the complete Snapshot returned by `surface.resync` likewise carries a new `view_rev` (consuming one version).
- **Anti-regression across Shu restarts**: the starting point of `view_rev` takes the "persisted latest value" or carries a boot epoch prefix, ensuring that after Shu restarts, newly assigned versions are not smaller than the versions already issued before the restart.

## 4. Device Identity, Role, and Logical Location

### 4.1 Device Records and Runtime Context

XuanJi Shu maintains:

```text
DeviceRecord (relatively stable, managed by fleet/production line)
  device_id
  role
  location_ref
  capabilities
  surfaces[]
  credentials / trust_level

DeviceContext (changes at runtime)
  connection_id / boot_id
  online / last_seen
  location_rev
  capabilities_rev
  current_surfaces
```

`device_id` is a logical identity; device credentials are used to prove that the device is entitled to claim that identity. Providing an ID alone does not mean authentication is complete.

### 4.2 Logical Location

The base protocol primarily expresses:

```text
site / building / floor / room / zone
location_ref / location_rev
source = provisioning / fleet / user
updated_at
```

Example device roles:

```text
control   operation and confirmation
status    status display
media     media display
kiosk     self-service terminal
```

Boundaries:

- Device location is not the current location of a person.
- The device originating an input is not necessarily the device that finally displays or executes the action.
- GPS and real-time people positioning are not part of the base protocol.
- High-risk actions must use device configurations trusted by fleet/production line; the device-side self-reported location alone cannot be trusted.

Location or role changes are updated through versioned `device.context.update`. New inputs use the new context; existing Sessions and actions continue by default, without automatic global migration or closure.

## 5. Responsibilities of Device, Edge, and Cloud

```text
XuanJi Chen
  Complex reasoning, task planning, model routing, UI/tool version releases
  Proposes Session and presentation needs based on tasks and Agent requirements
        │
        ▼
XuanJi Shu
  Device registration, warm sessions, input routing, source of truth for state
  Surface scheduling, permission policies, Action Broker, action auditing
  UI Snapshot construction, offline delivery, multi-screen broadcast, power scheduling
        │ Snapshot/Patch/Power commands for the current Surface
        ▼
XuanJi OS
  Automatic registration, input capture, rendering of the current UI
  Screen on/off execution, wake-source retention, version checks and acks
```

The cloud proposes presentation needs; XuanJi Shu makes the final device/Surface scheduling decision combined with real-time device state. The device side does not decide applications, Sessions, presentation targets, or action resources.

Internally, XuanJi Shu adopts a **deterministic Shu Core + pluggable Agent Runtime**: Shu Core is responsible for devices, state, permissions, Actions, Surfaces, and delivery; the Agent Runtime only outputs constrained Session/UI/Action requests and does not operate hardware directly or bypass the source of truth for state. See the [XuanJi Shu reference deployment architecture](shu-deployment-reference.md) for the modular monolith, model adaptation, and typical deployment approaches.

## 6. Device-Side No-Business-Cache Model

The device side only keeps:

```text
device_id / boot_id / connection_id
surface_id
session_id currently displayed
current view_rev
latest input_seq
current UI tree and transient rendering resources
```

The device side does not store:

- Session lists, background Session state, or historical Snapshots.
- UI/business caches or offline business pages.
- Agent routing policies or cross-device target selection.
- Background Action/Run state.
- Sets of Session versions for offline recovery.

The local shell and whitelist components are pre-installed programs and do not count as business caches. Temporary DOM/framebuffers used to build the new picture at the moment of switching are also not Session caches and are released immediately after completion.

When XuanJi Shu is unreachable, the device side only displays the pre-installed system-level connection/wake-up/error pages; it does not promise to display cached business pages or restore old Sessions.

The `state` projection of the v0.1 shell page (a snapshot of the last received `welcome/push`) is a legacy special case of the pre-installed system shell: it continues to work under the v0.1 freeze (corresponding to the ⚠️ note in design principle 4 of ui-protocol.md); from v0.2 onward, the device side no longer accumulates such projection caches, and offline behavior converges to the "pre-installed system status page" semantics of this section.

## 7. Connection Negotiation and v0.1 Compatibility

Later versions negotiate at connection setup:

```text
protocol_ver
session_mux
surface
device_context
power_management
ui_catalog_ver
```

Legacy devices that do not announce the new capabilities continue to work under the frozen v0.1. The existing local shell pages and degraded behavior of v0.1 remain unchanged; "no business cache" only constrains the follow-up Session/Surface model, and does not mean deleting the device-side pre-installed system shell.

v0.1 can be viewed as a compatibility special case:

```text
device_id  = legacy-device
session_id = default
surface_id = main
run_id     = none
```

Mapping of v0.1 messages to later versions (frozen when the next phase is implemented; the mapping only covers message semantics; the v0.1 mechanism where the initiator generates `id/seq` correlation is replaced in the evolved version by XuanJi Shu's unified `seq` + `view_rev` ordering, and the old mechanism is not retained):

| v0.1 Message | Destination in the Evolved Version | Notes |
|---|---|---|
| `hello` | `device.hello` | Adds `device_id/boot_id`, capability/location declarations, and the `last_input_seq` baseline |
| `welcome` | `device.ready` + a first-frame `surface.switch` at connection setup | Full-Snapshot semantics unchanged |
| `op` | `input.event` | Adds `origin_device_id`, `input_seq` |
| `ack` | `input.ack` / action ack | Still broadcast to the related devices |
| `push` | `surface.patch` | Adds `base_view_rev`/`view_rev` |
| `cmd` | `action.request` + `surface.switch/patch` | Split into the two semantics of action and presentation |
| `ping`/`pong` | Unchanged | For the clock-domain measurement specification, see the transport chapter of ui-protocol.md |

Pong unicast, e2e hard failures, and exception tests are v0.1 implementation bugfixes, handled separately from new protocol capabilities, and do not change the v0.1 minimal message model.

## 8. Message Ownership and State Model

### 8.1 Message Scopes

Follow-up messages follow:

```text
type / ver
session_id       used by Session-level messages
surface_id       used by Surface display messages
run_id           used as needed by Agent Run messages
event_id         event deduplication and tracking
seq              ordered centrally by XuanJi Shu when needed
payload
```

Ordinary upstream messages inherit the `device_id` of the connection by default. Only for cross-device presentation, Session migration, or action routing is the target device/Surface expressed explicitly.

Inputs and actions may carry `context_rev`, so that XuanJi Shu can determine which version of the device context they were based on.

### 8.2 Session State Is Not Shared Device State

```text
Session-private state
  Current task, drafts, steps, Agent context, subscriptions

Shared domain state
  Lights, rooms, devices, media playback state, alarms
```

A Session holds task state and subscriptions to shared state, but does not own shared domain state. When two Sessions operate the same light, the Action updates the unified domain state in XuanJi Shu, which is then broadcast to the related Sessions/Surfaces.

State versions are independent per state scope, avoiding a single global `state_rev` that makes unrelated Sessions trigger full resynchronizations of each other. Under the device-side no-cache model, these internal state versions are mainly maintained by XuanJi Shu; the device side only cares about the `view_rev` of the current Surface.

## 9. Real-Time Switching Protocol

### 9.1 Atomic Full Switch

Because the device side has no Session/UI cache, switching cannot depend on the device side re-querying Sessions, UI, and state. XuanJi Shu must provide, in one step, a complete Snapshot that can be rendered immediately:

```text
surface.switch
  surface_id
  session_id
  view_rev
  input_seq          used when triggered by input
  event_id           used for events/proactive delivery
  display: on        used when the screen needs to turn on
  priority           optional
  expires_at         optional
  ui                 complete UI Snapshot
```

The device side:

1. Checks `input_seq/view_rev`.
2. Builds the complete new UI while invisible.
3. Atomically replaces the current UI, turning on the display output if necessary.
4. Releases the old DOM, images, videos, and textures.
5. Returns an ack of actual presentation on screen.

The first screen only references whitelist components already present in the local shell, and does not depend on a second remote-JavaScript request before rendering.

### 9.2 Incremental Updates for the Current Surface

```text
surface.patch
  surface_id
  session_id
  base_view_rev
  view_rev
  ops

surface.ack
  surface_id
  view_rev
  applied_at
```

When `base_view_rev` does not match, the device side sends `surface.resync`, and XuanJi Shu directly returns the current complete Snapshot. There is no need to reconnect the entire device, nor for the device side to restore background Sessions.

### 9.3 Preventing Stale-View from Rapid A/B Inputs

Automatic switching triggered by input checks both:

- `input_seq`: routing produced by an old input must not override a newer input.
- `view_rev`: an older Snapshot/Patch/Blank must not override a newer picture.

Edge/cloud proactive delivery does not depend on the local `input_seq`; it uses `event_id + view_rev + priority/expires_at`.

Actions and Agent Runs continue to be stored in XuanJi Shu. Whether background results are displayed is decided by the edge/cloud; the device side does not receive all background results, nor lose action-execution semantics because of a display switch.

## 10. Input Routing and Multi-Device Orchestration

### 10.1 Separation of Three Target Types

```text
Origin
  Input source: origin_device_id / origin_surface_id

Presentation Target
  Which device and Surface the result is displayed on

Resource Target
  Which light, room, media player, or other resource the action ultimately operates
```

For example, a living-room voice entry point asks to play a movie: the input comes from the voice device, the result is displayed on the living-room TV `media` Surface, and the action target is the living-room media player.

### 10.2 Routing Flow

XuanJi Shu:

1. Obtains the trusted device record based on the connection and `origin_device_id`.
2. Resolves semantics such as "here" and "this room" into logical locations.
3. Decides whether to reuse, restore, or create a new Session.
4. Selects the presentation target based on role, capabilities, and Session needs.
5. Computes action resources and permissions separately.
6. Decides whether to update the originating device, wake other devices, coordinate multiple devices, or only execute the action.

An explicitly user-specified target takes precedence over default routing, but still requires a permission check.

### 10.3 Multi-Screen Relationships

The same Session can attach to multiple Surfaces, and each Surface independently owns:

```text
session_id binding
view_rev
display policy and component capabilities
```

One Surface switching Sessions does not change the foreground of other Surfaces. Shared state is broadcast per subscription, and the UI is diffed independently per Surface. Session migration is an attach on the target Surface with an optional detach on the source Surface, not closing and recreating the Session.

## 11. Session, Run, and Action Lifecycles

Session lifecycles are managed by XuanJi Shu:

| State | Meaning |
|---|---|
| `active` | At least one Surface is currently presenting the Session |
| `background` | No foreground Surface, but still waiting for tasks, state, or action results |
| `suspended` | Retains a restorable Snapshot and pauses non-essential processing |
| `closed` | Lifecycle ended; resources released |

A hybrid lifecycle is adopted:

- Application/task Sessions can enter `background` after losing the foreground, and then move to `suspended` per policy.
- Transient events automatically become `closed` after being presented, confirmed, or timed out; only those needing continuous processing become event Sessions.
- An Agent Run declares `background_policy=continue/pause/cancel` at creation and is not implicitly controlled by Surface switching.
- Actions currently executing are not affected by Session suspension; their results must be retained and auditable.

An Action is associated with at least:

```text
action_id / idempotency_key
session_id (optional)
origin_device_id
resource_target
context_rev
run_id (may be filled for Agent actions)
```

Action results update domain state and are written back to the associated Session. Even if the original device is offline or its screen is off, the results can be queried from other authorized Surfaces. Retries must use the idempotency key to prevent duplicate execution.

## 12. Automatic Registration, Low Power, and Proactive Wake-Up

### 12.1 Service Discovery, Automatic Registration, and Readiness

Within the same LAN, XuanJi Shu publishes the `_xuanji-shu._tcp` service via **mDNS/DNS-SD**, so the device side does not need a pre-configured Shu IP. See the [typical deployment reference](shu-deployment-reference.md) for the service port and TXT metadata format.

```text
XuanJi Shu startup
  → start xuanji-shu
  → publish _xuanji-shu._tcp

Device startup
  → obtain network via DHCP
  → load or create the persistent device_id
  → start the local shell, input, and wake-up capabilities
  → discover XuanJi Shu via mDNS and resolve the current address
  → establish WebSocket /ws/v1
  → automatic registration via device.hello
  → XuanJi Shu authenticates and confirms the device context
  → device.ready
  → wait for the edge/cloud to schedule a display or screen-off
```

Service discovery is placed in the native boot chain such as `device-bootstrap/cog-supervisor`, not in web page JavaScript. The device side serves the pre-installed shell pages via a BusyBox httpd bound only to loopback, and Cog loads them via `http://127.0.0.1:<port>/?ws=...`; the discovery result continues to reuse the existing `?ws=` parameter. **Relying on `file://...?ws=` is not allowed: WPE testing shows the query of that path is unreliable.** The shell page itself is not responsible for DNS-SD.

Device identity priority: a production line/fleet pre-provisioned ID → otherwise a UUID is generated on first boot and written to `/data/identity/device_id`. **Identity persistence is not business cache**; the absence of device-side Session/UI caches must not result in a new device identity on every boot. `boot_id` changes on every boot, and `connection_id` changes on every connection.

Registration information includes:

```text
device_id / boot_id
protocol_ver / ui_catalog_ver
device_role / location_ref / location_rev
surfaces[] / input_sources[] / wake_sources[]
power_capabilities[] / last_input_seq
```

A new device can register with `location_ref=unassigned` and a default role, and Shu/fleet then assigns site/room/zone and the control/status/media/kiosk role. When location is missing, location-sensitive actions such as "the lights here" must not be guessed and executed.

On duplicate connections, XuanJi Shu cleans up the old connections via `device_id/boot_id/connection_id` and re-confirms the state. A long connection is kept during operation; screen-off does not trigger rediscovery. On disconnect-reconnect, the DNS-SD address is re-resolved to avoid depending on historical IPs.

Exception handling for discovery:

- Shu not found: display the pre-installed system status page, retry with exponential backoff while retaining wake-up capability; do not display the old business UI.
- Multiple Shu instances found: filter by `cluster/site` and select using a stable priority; do not flip-flop during operation just because a new instance appears — only switch and obtain a complete Snapshot after the current instance fails.
- In the single-Shu phase, no multi-instance state sharing is promised; multi-instance high availability requires additional Session/State sharing mechanisms and cannot rely on service discovery alone.
- Static Shu addresses and QEMU `10.0.2.2 + socat` are only fallback paths for development or when mDNS is unavailable.

#### Implementation Prerequisites for Discovery and Interconnection

Implementation at this phase must include all of the following capabilities; completing only WebSocket message handling is not enough:

1. **Shu service publication**: publish `_xuanji-shu._tcp` at startup and withdraw it at shutdown; the protocol, path, and cluster/site in TXT must match the actual service.
2. **Native discovery chain**: wait for DHCP, query and resolve the service, validate metadata, back off when not found, and re-resolve the address after connection failure.
3. **Shell page entry**: host the shell pages via the loopback httpd and pass `?ws=`; depending on the file URL query is forbidden.
4. **Stable identity and contract**: persistent `device_id`, natively generated `boot_id`, and registration carrying `last_input_seq`; Shu's DeviceHello DTO must support these fields in sync.
5. **Ready handshake**: Shu UPSERTs the DeviceRecord, replaces old connections, and returns trusted role/location and the initial display policy; the device side only accepts business Sessions after receiving `device.ready`.
6. **Disconnect recovery**: exponential backoff, reconnection after Shu restart or address change, takeover by the new connection, rejection of messages on invalidated connections, and a complete Snapshot after switching.
7. **Keep-alive with screen off**: the v1 heartbeat ping/pong does not stop when the screen is off; Shu can distinguish display_off from a half-open connection, and the edge/cloud can still proactively wake and deliver.

Phase one keeps a single Shu; multi-Shu discovery does not constitute high availability. WSS, real backlight/DPMS, Surface Patch, Action Broker, multiple Agents, and full multi-screen orchestration are not prerequisites of this discovery and interconnection phase.

### 12.2 Separation of Online, Ready, and Screen-On

The default low-power state is:

```text
online + ready + display_off + push_reachable
```

When the screen is off:

- Turn off the backlight or the DSI/HDMI output.
- Release the **business UI resources of the current Surface** (DOM, images, videos, textures) without keeping Session caches; the shell process itself stays alive — it is the host of the control channel.
- Keep the control channel and heartbeat; the device must not be misjudged as offline.
- Keep the agreed wake sources; network wake-up is available by default.

Deeper device-side power policies such as WebProcess freeze/degradation are implementation details; the protocol only constrains the control-channel semantics above.

Deeper SoC/network sleep is a separate follow-up capability, and its wake channel, reconnection, and delivery latency must be validated separately.

### 12.3 Edge/Cloud-Controlled Screen-Off

```text
surface.blank
  surface_id
  view_rev
  reason
  wake_mask
```

The device side turns the screen off, releases the UI, and returns `surface.power_ack`. The device side does not restore the last business page on its own.

### 12.4 Two Wake-Up Paths

| Path | Trigger Source | Follow-Up Decision |
|---|---|---|
| Local input wake-up | Touch, buttons, voice, proximity sensor, GPIO, etc. | Report the input; the edge/cloud decides whether the display goes to the originating device, another device, multiple devices, or no display |
| Edge/cloud proactive wake-up | Session updates, alarms, task results, media delivery, remote control | Directly send the complete UI with `display:on`; the device side builds it, turns the screen on, and acks |

After a local wake-up, the device side may at most display the pre-installed neutral system page; it cannot select an application, Session, historical page, or routing target on its own.

Edge/cloud proactive delivery may carry `priority/expires_at`. When the device is temporarily unreachable, XuanJi Shu decides whether to wait, replace old increments with the latest Snapshot, abandon the expired delivery, or redirect it to other devices.

## 13. Offline, Exceptions, and Recovery

| Situation | Behavior |
|---|---|
| Cloud unreachable, XuanJi Shu available | Local sessions, device control, and edge Agents continue; cloud Sessions are marked degraded |
| XuanJi Shu unreachable | The device side only displays the pre-installed system status page; no business caches are restored |
| Target Session does not exist | Return a clear error; do not speculatively switch to a similar Session |
| Target Surface does not exist | XuanJi Shu selects a fallback Surface and records the reason |
| `input_seq` stale | Do not execute the automatic switch corresponding to the old input |
| `view_rev/base_view_rev` mismatch | Reject the old picture or request a full resync of the current Surface |
| Session permission change | XuanJi Shu updates the displayable content and revokes disallowed action entries |
| Action state unknown | Query the action state; do not blindly retry execution |

After reconnection, XuanJi Shu directly sends the complete Snapshot of the current Surface; the device side does not rely on business caches for recovery.

Background message governance is done by XuanJi Shu: foreground display has priority, and background state may be merged and throttled, but `ack/action.result` must not be lost due to rate limiting. Whether high-priority events proactively wake the device is decided by edge/cloud policy.

## 14. Security and Permission Boundaries

> Planning note of 2026-12-04: item 1 is the current presentation boundary, not a capability limit of WPE, and not a permanent platform exclusion of generated pages. The next step is to accept model-generated HTML/CSS/necessary JavaScript in a controlled development environment to verify the presentation ceiling; that route requires a separate design of page payload, resource loading, container lifecycle, and acks, and does not change surface validation or let the device execute arbitrary pages through this planning. See the [phased roadmap](roadmap.md#next-product-focus-generative-web-presentation-ceiling-validation) and [Shu reference architecture §3.4](shu-deployment-reference.md#34-generative-web-presentation-pipeline-next-step-plan). Opening up presentation expressiveness does not mean opening up device, business-action, or credential access permissions.

1. In the current component-tree path, the device side does not execute model-generated arbitrary HTML/JavaScript, and only renders whitelist components.
2. Agents do not access hardware directly; all actions go through the XuanJi Shu Action Broker.
3. Device IDs, locations, and roles must be supported by a trusted registration and credential system.
4. High-risk actions are executed based on trusted device records, resource scopes, and user confirmation.
5. Confirmation must be bound to the original Action, the permission scope, the current display version, and the idempotency ID.
6. The absence of device-side caches does not affect auditing: Sessions, Actions, and delivery results are persistently recorded by XuanJi Shu.
7. Proactive wake-up and cross-device presentation must have explicit permission, priority, expiration, and audit policies.

## 15. Acceptance Requirements

| Scenario | Acceptance Focus |
|---|---|
| mDNS service discovery | `/ws/v1` can be discovered without a pre-configured Shu IP; reconnection can re-resolve after an address change |
| Not found / multi-instance discovery | System page and backoff retries behave correctly; selection follows cluster/site and a stable priority without flip-flopping due to instance churn |
| Automatic registration at boot | Enters `ready` without manual configuration; device, role, location, and Surfaces are correct |
| Duplicate connections / device reboot | Old connections are cleaned up correctly; no duplicate device identity is generated |
| Screen-off when idle | UI resources released; control channel and heartbeat kept |
| Local input wake-up | Source device correctly identified; presentation target decided by the edge/cloud |
| Edge/cloud proactive wake-up | Even without local input, the complete UI can be delivered, the screen turns on, and an ack is received |
| Rapid A/B inputs | Old `input_seq/view_rev` does not override the new picture |
| Proactive delivery expiration | No wake-up display after `expires_at` is exceeded |
| Action completed while screen off | Result kept in the edge/cloud; wake-up decided by policy |
| Multi-device coordination | Source, presentation target, and action resource can be on different devices |
| Multi-screen independent display | Session and `view_rev` are independent per Surface |
| Weak network and reconnection | After reconnection, the current complete Snapshot is obtained directly |
| Memory reclamation | Old UI resources released after switching and screen-off |

P95/P99 must be measured and recorded separately for:

```text
device boot → device.ready
local input → first frame of the target UI on screen
edge/cloud proactive delivery → target device screen-on and first frame on screen
surface.blank → actual screen-off
screen-off → proactive delivery → wake-up completed
```

The current design only requires the protocol to have complete measurement points; no unverified fixed latency commitments are set.

## 16. Phased Evolution

### v0.1: Keep Frozen

- Keep the current minimal protocol; do not add Session, Surface, device location, or power fields.
- Pong unicast and test hardening are handled separately as implementation bugfixes.
- Legacy devices are later accommodated via `default Session + main Surface`.

### Next Phase: Device and Surface Baseline

- Version and capability negotiation.
- Automatic registration and `device.ready`.
- Single connection, current Surface, complete Snapshot.
- `view_rev/input_seq` out-of-order prevention.
- `surface.switch/patch/blank/ack`.
- Screen-off low power and edge/cloud proactive wake-up.

### Phase After Next: Session and Multi-Device Orchestration

- Warm sessions and lifecycles in XuanJi Shu.
- Separation of input source, presentation target, and action resource.
- Multiple Surfaces and multi-screen task views.
- Agent Runs, Actions, permissions, and auditing.
- Session pre-building and switching latency optimization.

### Generative Web Display Ceiling Verification (New Priority Direction, 2026-12-04)

- With a sci-fi-style real-time interactive workspace as the experience goal, and on top of the existing device–Shu closed loop, prioritize getting model-generated pages/scenes, Shu hosting and scheduling, and WPE + WebGL real-time rendering working end to end; do not make item-by-item completion of custom components or adoption of complex Agent frameworks a prerequisite, and do not replace 3D display and interaction with video.
- The new presentation payload and resource acquisition are designed separately, while retaining Session/Surface ownership, version-based stale-view prevention, screen on/off, expiration, reconnection, and presentation ack; existing component-tree fields and patch semantics are not overridden. Artifact sources are not bound to a single generation implementation; the protocol only constrains artifact, version, and ack semantics, and does not express the generation process.
- The controlled prototype environment first accepts generated-page expressiveness, using a model-driven 3D analysis workbench to verify view control, part picking, panel linkage, and follow-up modifications; camera/animation run on the device side, with the model not participating frame by frame. QEMU validates the pipeline and compatibility, and hardware-accelerated WPE validates visual and performance ceilings; device and business actions still go through Shu's permission and execution chains.
- Before implementation, confirm the page artifact, presentation packaging, bridging source/current-instance validation, first-frame/failure acks, container failure recovery, WebGL resource reclamation, and the device-side no-business-cache semantics; adopt the G0–G4 implementation order, and converge productization concerns of source isolation, code release, capability negotiation, and degradation based on verification results. See the [phased roadmap](roadmap.md) and [Shu reference architecture §3.4.1](shu-deployment-reference.md#341-first-round-design-decisions-and-implementation-targets).

- Real-time page data (collected values entering a loaded page) is not yet implemented; the proposed `page.subscribe` /
  `page.data`, host relay, and `scene_spec` data binding are drafts, see
  [Real-Time Page Data Pipeline (Draft)](page-data-feed.md). The draft does not change existing protocol semantics.

### Follow-Up Ecosystem Adaptation

- A2UI declarative UI (decision of 2026-12-07: **adopt A2UI v1.0 as the 2D composition language**; the adjudication principle is that in conflicts of trust/boundary/contract, A2UI takes precedence and in-house development happens only where A2UI cannot cover the need; see [Display Composition Architecture §8](display-composition.md). This section is follow-up ecosystem adaptation planning and does not change current protocol semantics.)
- AG-UI style Agent Run events.
- MCP tools and MCP Apps adaptation.
- Deeper hardware sleep and other wake channels.

## 17. Final Boundary

> **The device side is an online, wake-up-capable display and input terminal with no business cache; XuanJi Shu uniformly manages Sessions, state, actions, devices, and Surfaces. At any moment, whether a screen turns on, which screen lights up, and which Session is entered are decided by the edge/cloud based on task needs and input sources.**
