# XuanJi Platform: Product Forms and Application Scenarios

Related docs: [Naming and positioning](naming.md) · [Architecture and implementation plan](architecture.md) · [Development and debugging guide](development.md) · [Edge–cloud node planning](edge-cloud-planning.md)

## 🎯 Product Form Fit Analysis

The essence of XuanJi OS means the product forms it fits share one common trait: **the device has exactly one interface (a web page), the UI iterates from the cloud, almost no data is stored locally, and interaction is mainly "look + listen + simple touch/keys"**.

### Naturally Fitting Forms (Directly Match the Stack's Design Assumptions)

| Form | Why it matches |
|---|---|
| Smart home control panel (wall-mounted/desktop) | Single full-screen UI, always-on display, always-connected Wi-Fi, UI iterating frequently with the cloud service — all four core assumptions hit; RK3568-class SoCs happen to be the mainstream solution |
| Ad machines / digital signage / elevator screens | Unattended, content pushed from the cloud, read-only image is maintenance-free, VPU hardware-decoded video with zero copy (key for power and stability during long playback) |
| Ordering machines / self-service kiosks (restaurants, government, hospital check-in) | Touch single-page apps, no local data, a crash-and-restart returns to a clean state (the value point of an immutable image) |
| Meeting room booking screens / desk signs / door-access visitor screens | Display-first, minimal interaction, batch deployment requires a unified reproducible image |
| In-car rear entertainment screens / RV control screens | Mostly video playback; H.264/AAC MP4 streams are exactly the target formats of the trimmed GStreamer set |

### Forms Coverable with Small Extensions

- **Smart speaker with screen (smart display)**: needs ALSA output from `gst-plugins-good` plus a little audio path configuration; video calling is out of scope (WebRTC is trimmed).
- **IPC preview screen / doorbell indoor unit**: can play network video streams, but only via MP4/HLS pulling; real-time intercom would require re-enabling the WebRTC option and would break the minimal configuration.
- **Industrial HMI / instrument panels**: fits if the UI is pushed from cloud or LAN services; industrial sites often require offline operation, so the "locally cached shell page" path must be enabled.

### Structurally Unsuitable Forms

- **Generic tablets / phones**: need multi-window, app installation, a Wayland compositor, input method frameworks, a notification system — the whole layer 1 would have to be rebuilt.
- **Products needing video calling**: WebRTC and encrypted media are trimmed; and the DRM decryption chain (Widevine etc.) is missing, so Netflix/iQIYI-class DRM content cannot play.
- **Gaming / heavy 3D interaction devices**: WebXR and Gamepad are trimmed; the Skia single-render-process path is not suited to high-frame-rate complex scenes.
- **Locally data-intensive devices** (local photo albums, offline documents): conflict with the design assumption that "system state resets to zero on every restart".

### Best Landing Points

**Smart home control panels and ad/self-service terminals** are the two forms with the highest return on investment — deployment scale amortizes the engineering cost of Buildroot customization, and they happen to turn every trimming decision into an advantage rather than a limitation.

---

## 🔄 Device–Edge–Cloud Collaborative Extension

After introducing the "device–edge–cloud" three layers, the terminal becomes the outermost "rendering and execution unit" of a three-layer collaborative system — heavy compute moves up to the edge and cloud, and the terminal stays minimal. The original scheme's value is actually reinforced: **precisely because the terminal is only "rendering + audio/video + network", it is best suited to be the thinnest, cheapest, infinitely replicable device within the three-layer architecture**.

### Division of Roles After Collaboration

| Layer | Responsibilities | Correspondence in the original scheme |
|---|---|---|
| Device (XuanJi OS) | Pixel output, audio output, touch/key capture, light local caching | WPE + Cog + DRM/KMS all kept, zero changes |
| Edge (XuanJi Shu) | Content caching and distribution, protocol conversion, local real-time decisions, privacy data pre-processing, offline fallback | The amplified version of the "locally cached shell page" |
| Cloud (XuanJi Chen) | UI/app distribution, device fleet management, large-model AI inference, data aggregation, OTA | The amplified version of the "cloud-pushed entry page" |

Key architectural dividend: **UI as protocol**. The terminal interface is a web page pushed by the cloud/edge; between "device" and "edge/cloud" there is naturally only an HTTP/WebSocket channel, with no need for any new device-side framework for collaboration.

### Unlocked Application Scenarios

**1. Edge-cached content networks (edge-led, cloud-assisted)**
- Chain-store screen networks: content pushed uniformly from the cloud, edge nodes handle caching and offline playback resume, terminal images identical everywhere.
- Campus/park information screens: edge servers host timetables, announcements, and live stream transcoding; when the external network is down, the LAN keeps running normally.

**2. Cloud rendering / lightweight compute offload (cloud-led, ultra-thin device)**
- Cloud desktop thin clients: complex apps run in the cloud; the terminal only does H.264 stream decoding + input relay — direct reuse of the trimmed GStreamer set.
- Cloud gaming display screens / showroom interactive walls: rendering completes in the cloud/edge; the device only handles display and touch relay, with latency backstopped by the LAN edge node.
- AI conversation terminals: voice/text goes up to a cloud large model; answers stream back to the terminal as rendered web pages; the terminal needs no local AI compute.

**3. Privacy-Sensitive Local Intelligence (edge-led, cloud only manages)**
- Smart hospital wards / elder-care terminals: audio/video transcoding and AI detection run on floor-level edge servers; data never leaves the hospital campus; the cloud only does device management and UI updates.
- Factory line HMI + edge inspection: visual inspection models infer on workshop edge servers; results are pushed over WebSocket and presented instantly.
- Hotel room smart screens: voice commands are recognized locally at the edge gateway (privacy); only complex requests go to the cloud.

**4. Cloud Operations for Massive Device Fleets (cloud-led, disposable devices)**
- Government/bank branch terminal fleets: the cloud rolls out new UIs in grayscale; the read-only image guarantees every terminal behaves identically after restart; ops cost decouples from device count.
- Shared devices / rental terminals: devices are stateless, user data lives entirely in the cloud, and returns require no data wiping.

### Three Forced Changes to the Original Stack from Collaborative Extension

1. **Offline fallback capability**: when the edge is unreachable, the terminal must at least play locally cached content, which requires a small writable cache partition (independently mounted, not conflicting with the read-only image).
2. **Device identity and remote management**: fleet scenarios need a minimal agent (device certificates, heartbeat, OTA client such as RAUC/swupdate) — a layer 5 the original scheme lacked, controllable within a few MB.
3. **Real-time bidirectional channel**: collaborative scenarios need WebSocket long-connection keepalive; video intercom should be digested on the edge via edge transcoding (WebRTC ↔ HLS/MP4), keeping the device side closed.

---

## 🏠 Smart Home Multi-Terminal Collaboration Landing Scenarios

The smart home is the scenario where the value of XuanJi's multi-terminal collaboration is easiest to articulate — smart homes are naturally "one home = one edge domain = N screens", and the "UI as protocol + edge hub" architecture meshes exactly with this form. Grouped below into three tiers by landing maturity.

### Tier 1: Can Land Today (Simple Collaboration Logic, Clear Value)

**1. Whole-home state sync: multi-screen single-state**
- Scenario: living-room control screen, bedroom bedside screen, entryway screen all display the same home's state (lights, temperature, security, curtains). Operating on any screen syncs a refresh to the others within 100ms.
- Collaboration mechanism: the edge gateway (home hub) holds the whole-home state and broadcasts deltas over WebSocket; every screen is just the same set of shell pages with different routes (`/room/living`, `/room/bedroom`).
- Why it fits: terminals are stateless (read-only image), all state lives on the edge — swapping, adding, or breaking a screen does not affect the system, and a new screen joins the network on power-up. Traditional schemes (one app per screen + local state) cannot do this.

**2. Scene automation executor: one-tap whole-home**
- Scenario: tap "sleep mode" on the bedside screen → lights out everywhere, curtains closed, AC switched to night mode, security armed.
- Collaboration mechanism: scene orchestration logic lives on the edge gateway (not on any screen); the screen sends only an intent (`POST /scene/sleep`). **The screen is the trigger, not the executor** — the correct "thin device, thick edge" division of labor.
- Landing key: local closed loop; works normally even when the external network is down. The cloud only handles remote control and UI updates.

**3. Door unit ↔ indoor screen intercom prelude**
- Scenario: the door-access screen triggers a visitor call → every indoor screen pops up the answer UI (whoever is nearby answers) → the video stream is pushed over the LAN from the door unit to the answering screen.
- Collaboration mechanism: the edge does SIP/WebRTC signaling exchange and media forwarding; indoor screens reuse the same image with only a different URL.
- Boundary reminder: recommend **edge transcoding to HLS/MP4 downstream** (answering is view-only + key-to-open; the two-way talk requirement is weak), keeping the device side free of WebRTC; if two-way talk is mandatory, do the protocol conversion on the edge.

### Tier 2: Landable in 1–2 Years (Needs Some Product-Definition Skill)

**4. Following media and cross-screen playback resume**
- Scenario: a video you did not finish on the living-room screen — walk to the bedroom and tap "resume playing" on the bedside screen, and the position continues seamlessly; music "flows" from the living room speakers to the bedroom.
- Collaboration mechanism: playback state (content ID + position) is stored on the edge; terminal switching is just reporting "I'm taking over" to the edge. Video streams are distributed from edge caches, with first frame < 500ms so "seamless" is perceptible.
- Why it fits: H.264/MP4 + edge caching is exactly the design bullseye of the trimmed GStreamer set + the edge layer.

**5. Distributed voice entry points + nearest response**
- Scenario: every room's screen is a voice entry point. Say "open the curtains" in the bedroom, and the bedroom screen responds (visual feedback + confirmation tone) while the curtain motor executes — capture nearby, feedback nearby, execute globally.
- Collaboration mechanism: wake-word recognition on the device side (tiny model) or edge; intent recognition completes locally on the edge (privacy); only complex semantics go to the cloud.
- Note: requires screens with mic arrays, which exceeds "pure display terminal" in hardware, but the software stack is unchanged.

**6. "Time/space awareness" of the family information wall**
- Scenario: in the morning the entryway screen shows today's schedule + weather + commute; at night it automatically switches to the security panel; the kitchen screen shows recipes during cooking hours and the family album the rest of the time.
- Collaboration mechanism: content orchestration policy lives in the cloud/edge (time of day, location, presence of family members); the screen passively receives "what to display now". **One image, a thousand screens a thousand faces, all determined by the pushed URL/data** — the ultimate expression of the UI-as-protocol dividend.

### Tier 3: Imaginative but Proceed with Caution (Don't Drag the Stack Down)

**7. Cross-screen collaborative games / multi-screen interaction (TV + screen as gamepad)**
- Technically feasible with WebSocket + local rendering, but not this stack's sweet spot — game frame rates and gamepad latency would push the device side toward complexity; recommend restraint.

**8. Screen-to-screen video calling (elderly room ↔ children's phones)**
- Two-way real-time audio/video requires enabling WebRTC, breaking the minimal configuration. The right posture is to place calling capability on an edge box or the TV, with the screen only doing incoming-call alerts and answer-jump; or accept enabling WebRTC separately for this one feature and bearing a heavier image — a product trade-off, not a technical barrier.

### Three Architectural Keys for Landing Collaboration

1. **State always lives on the edge; screens are always stateless**. The essence of multi-screen collaboration is "shared state + multiple views"; this stack's terminals happen to be pure views. Any temptation to "store something on this screen" is the enemy of collaborative consistency.
2. **The edge hub uses WebSocket broadcast as the state bus**; do not use screen-to-screen direct connections (mesh state sync is a complexity black hole). Star topology: N screens ↔ 1 edge gateway.
3. **There is only one image; all differences live in the URL/data**. The living-room screen and bedside screen are flashed with the same image; after power-up, the edge pushes different entry pages based on device registration info. Fleet management cost therefore decouples from the number of screens.

### Multi-Terminal Collaboration Conclusion

**The three Tier-1 scenarios (multi-screen single-state, scene automation, door-access calls) can land today and are already validated in production by the whole-home smart market; Tier 2 (cross-screen playback resume, distributed voice, spatiotemporal-aware information walls) is the best showcase window for the XuanJi architecture's dividends.** There is only one landing principle: put all collaboration complexity into XuanJi Shu, and keep the screens "stateless rendering terminals" — the natural extension of the original scheme's trimming philosophy into the multi-device era, and the contemporary fulfillment of "以齐七政" (governing the seven affairs in unison).
