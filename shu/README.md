# XuanJi Shu

English | [简体中文](README.zh-CN.md)

Device-side core vertical slice: device registration (`/ws/v2`), versioned Surface presentation, Agent ticket closed loop, automatic screen-off, and edge-cloud proactive delivery. This package is managed with [uv](https://docs.astral.sh/uv/) and is independent of the Buildroot build system — it runs and tests fully on the host machine.

## Quick Start on Linux

```bash
uv run --project shu xuanji-agent    # Agent worker process (default 127.0.0.1:8001)
uv run --project shu xuanji-shu      # Shu service (default 127.0.0.1:8000)
uv run --project shu pytest -q       # Full test suite
curl -fsS http://127.0.0.1:8000/health   # Replace with the actual SHU_PORT for the liveness probe
```

Note: the default Shu port is **8000** (`SHU_PORT`, see the table below). In the repository root Makefile, `make mock` (`MOCK_PORT`, default 8080) runs the legacy M2-phase chen-mock probe service; 8080 is **not** the Shu port.

Alternatively, use the equivalent targets in the repository root Makefile: `make shu-run`, `make agent-run`, `make shu-test`.

## Configuration (Environment Variables)

| Variable | Default | Description |
| --- | --- | --- |
| `SHU_DB_PATH` | `xuanji-shu.db` | SQLite path (`:memory:` for an in-memory database) |
| `SHU_AGENT_URL` | `http://127.0.0.1:8001` | Address of the Agent worker process called by Shu |
| `SHU_AGENT_TIMEOUT_S` | `25` | Timeout in seconds for Shu→Agent worker calls; must be greater than the Agent-internal LLM provider budget (20s), otherwise slow responses from real models will be misjudged as service unavailability |
| `SHU_HOST` | `127.0.0.1` | Listen address |
| `SHU_PORT` | `8000` | Shu service port |
| `SHU_AGENT_PORT` | `8001` | Agent worker process port |
| `SHU_IDLE_SECONDS` | `300` | Timeout in seconds before a Surface is automatically blanked (screen off) after inactivity |

## Agent Model Provider

The Agent worker process selects the external model via environment variables (`XUANJI_` prefix takes precedence over the native `ANTHROPIC_*` / `OPENAI_*`): `XUANJI_ANTHROPIC_AUTH_TOKEN` (Bearer gateway) or `XUANJI_ANTHROPIC_API_KEY` (official API, choose one of the two), `XUANJI_ANTHROPIC_MODEL`, `XUANJI_ANTHROPIC_BASE_URL`, plus `XUANJI_OPENAI_API_KEY` / `XUANJI_OPENAI_MODEL` / `XUANJI_OPENAI_BASE_URL`. If none are configured, an offline deterministic fallback is used.

Note: `XUANJI_ANTHROPIC_DISABLE_THINKING=true` is **only for compatibility gateways that reject a forced `tool_choice` in thinking mode** (a few gateways need thinking disabled to take the tool-call path). Do not set it by default for the official Anthropic API — the official behavior does not need it.

## Channels

- `GET /health`: liveness probe; returns the device count.
- `WS /ws/v2`: the only device-side channel. The device registers via `device.hello` and receives `surface.switch / surface.patch / surface.blank / surface.ack` receipts; after a reconnect, `device.hello` replays the current full Snapshot (patch history is not replayed).
- Device capability negotiation: `device.hello.capabilities` declares the device's consumable-behavior whitelist (`page.view` / `page.a2ui` / `webgl` / `touch`). The Shu side announces to the agent only the product set intersected with the device's capabilities; page artifacts produced for devices without `page.view` are downgraded to a dedicated notice instead of a generic error. Unreported or empty capabilities mean the full set (legacy devices never degrade). See protocol §12.5.
- `POST /v1/surfaces/{surface_id}/blank`: administrative endpoint, screen off. Body:
  `{"wake_mask": ["network"], "reason": "idle"}`. Returns/pushes `surface.blank`.
- `POST /v1/surfaces/{surface_id}/present`: administrative endpoint, edge-cloud proactive delivery. Body:
  `{"event_id", "session_id", "ui", "display", "expires_at", "priority"}`.
  Reuses the full Snapshot path of `SurfaceManager` and delivers one `surface.switch`
  through the existing `/ws/v2` push channel; when `expires_at` has already passed, it
  returns 410 with zero delivery (no DB write, no push). If the device is offline, the
  snapshot stays in the Store and is replayed on reconnect; if, at reconnect time,
  `expires_at` has already passed, no snapshot is delivered — instead a `surface.blank`
  is delivered (expired content must not light up the screen again; protocol §12.4
  "expiry abandonment").

## Screen-Off and Wake Semantics

- Devices are eligible for idle screen-off upon registration: a Surface that has never displayed a UI can still get its first blank version.
- A `surface.switch` triggered by device input always carries `display: "on"` — local input after screen-off must light up the screen and never inherits the `off` from the blank state.
- Repeated blanks are idempotent: when a Surface is already blanked, `view_rev` is not incremented and no meaningless visual jump is produced; the next real change (present / input wake) continues incrementing per the existing rules.
- `IdlePowerPolicy` only records each Surface's latest activity time (registration, input, and proactive presentation all refresh it); the FastAPI lifespan schedules `expire_idle(now)` once per second and delivers `surface.blank` to Surfaces that have timed out and are not already blanked (keeping the `network` wake source). After screen-off, the control connection stays alive, and the edge/cloud can `present` to wake the device at any time.

## Security

The administrative endpoints (`blank` / `present`) and `/ws/v2` listen on `127.0.0.1` by default. Production deployments must sit behind an authenticated reverse proxy — never expose them directly to the public internet.

## Code Layout

- `src/xuanji_shu/app.py`: FastAPI application, the `/ws/v2` loop, administrative endpoints, and the push channel.
- `src/xuanji_shu/orchestrator.py`: input orchestration and degradation strategy (the single decision point).
- `src/xuanji_shu/surfaces.py`: `view_rev` versioning and the Snapshot/blank state machine.
- `src/xuanji_shu/power.py`: `IdlePowerPolicy` (explicit time; tests do not depend on real waiting).
- `src/xuanji_shu/agent_client.py` / `agent_app.py` / `agent_runtime.py`: the Agent side.
- `src/xuanji_shu/cli.py`: `xuanji-shu` / `xuanji-agent` entry points.
- `tests/`: protocol, registration, Surface, Agent, orchestration, and end-to-end integration tests.
