"""Shu FastAPI application: ``GET /health``, ``WS /ws/v1`` and management.

The application owns exactly one ``Store``, one ``Orchestrator``, one agent
client and one ``IdlePowerPolicy``. The WebSocket loop is deliberately dumb:
it parses, delegates to the orchestrator, and writes back whatever the
orchestrator decided, so every policy (ownership, ordering, degradation)
lives in one testable place.

Server-initiated messages — idle blanks from the power policy and cloud
``present`` deliveries — travel through the very same ``/ws/v1`` connections
the devices already hold: ``SurfacePusher`` remembers which live connection
last registered each surface and writes the full snapshot to it. The HTTP
management endpoints (``blank``/``present``) listen on the server's own host
binding, which defaults to loopback and must sit behind an authenticated
reverse proxy in production.

On shutdown the app stops the idle scheduler, releases the agent client
(which owns the singleton ``httpx.AsyncClient`` and any injected transport)
and closes the store.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, WebSocket
from pydantic import BaseModel, ValidationError
from starlette.websockets import WebSocketDisconnect

from .agent_client import DEFAULT_TIMEOUT_SECONDS, AgentClient
from .contracts import DeviceHello, Heartbeat, InputEvent, SurfaceAck
from .mdns_publish import ShuMdnsPublisher
from .orchestrator import Orchestrator
from .power import DEFAULT_IDLE_SECONDS, IdlePowerPolicy
from .store import Store
from .surfaces import SurfaceManager

DEFAULT_AGENT_URL = "http://127.0.0.1:8001"
IDLE_TICK_SECONDS = 1
SWEEP_TICK_SECONDS = 10
DEFAULT_HEARTBEAT_TIMEOUT_SECONDS = 75  # ≈ 3 × 20s 设备心跳周期

logger = logging.getLogger(__name__)


class SurfacePusher:
    """Routes server-initiated messages to the live ``/ws/v1`` connection.

    The last connection that registered a surface owns its push target —
    re-registration moves the target with it, mirroring how the registry
    supersedes zombie connections. Nothing is queued: with no live
    connection the message is simply not delivered, and the device picks
    the current full snapshot up again on its next ``device.hello``.
    """

    def __init__(self) -> None:
        self._targets: dict[str, WebSocket] = {}

    def bind(self, surface_ids: list[str], websocket: WebSocket) -> None:
        for surface_id in surface_ids:
            self._targets[surface_id] = websocket

    def unbind(self, websocket: WebSocket) -> None:
        stale = [
            surface_id
            for surface_id, target in self._targets.items()
            if target is websocket
        ]
        for surface_id in stale:
            del self._targets[surface_id]

    async def push(self, surface_id: str, message: dict) -> bool:
        """Write one message to the surface's connection; False if offline."""
        websocket = self._targets.get(surface_id)
        if websocket is None:
            return False
        try:
            await websocket.send_json(message)
        except Exception as exc:
            # any send failure means the connection is unusable: log the
            # exception class name only (messages may embed data) and drop
            # the dead target so the next registration rebinds it
            logger.error(
                "surface push failed with %s; dropping target",
                type(exc).__name__,
            )
            self._targets.pop(surface_id, None)
            return False
        return True


class BlankRequest(BaseModel):
    wake_mask: list[str] = []
    reason: str | None = None


class PresentRequest(BaseModel):
    event_id: str
    session_id: str
    ui: dict[str, Any]
    display: Literal["on", "off"] | None = "on"
    priority: str | None = None
    expires_at: str | None = None


def create_app(
    database_path: str = ":memory:",
    agent_client: Any | None = None,
    idle_seconds: int | None = None,
    heartbeat_timeout: float | None = None,
    sweep_interval: float | None = None,
    mdns_publisher: ShuMdnsPublisher | None = None,
) -> FastAPI:
    """Build the Shu app.

    ``agent_client=None`` builds a real ``AgentClient`` from
    ``SHU_AGENT_URL`` (default ``http://127.0.0.1:8001``); tests inject
    their own double instead. ``idle_seconds=None`` reads
    ``SHU_IDLE_SECONDS`` (default 300). ``heartbeat_timeout=None`` reads
    ``SHU_HEARTBEAT_TIMEOUT_S`` (default 75s): connections silent longer
    than that are swept as half-open, so ``display_off`` devices whose
    keepalive stops get their registration and push target released.
    ``mdns_publisher`` publishes ``_xuanji-shu._tcp`` while the app runs
    (built by ``run_shu`` from environment; tests inject as needed).
    """
    if agent_client is None:
        agent_client = AgentClient(
            os.environ.get("SHU_AGENT_URL", DEFAULT_AGENT_URL),
            timeout=float(
                os.environ.get(
                    "SHU_AGENT_TIMEOUT_S", str(DEFAULT_TIMEOUT_SECONDS)
                )
            ),
        )
    if idle_seconds is None:
        idle_seconds = int(
            os.environ.get("SHU_IDLE_SECONDS", str(DEFAULT_IDLE_SECONDS))
        )
    if heartbeat_timeout is None:
        heartbeat_timeout = float(
            os.environ.get(
                "SHU_HEARTBEAT_TIMEOUT_S",
                str(DEFAULT_HEARTBEAT_TIMEOUT_SECONDS),
            )
        )
    store = Store(database_path)
    surfaces = SurfaceManager(store)
    orchestrator = Orchestrator(store, agent_client, surfaces=surfaces)
    policy = IdlePowerPolicy(surfaces, idle_seconds=idle_seconds)
    pusher = SurfacePusher()
    # 连接活性表：connection_id -> (websocket, 最近一次入站单调时刻)。
    # 心跳/任何入站消息都会刷新；清扫任务只关闭静默超限的半开连接。
    connections: dict[str, tuple[WebSocket, float]] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        idle_task = asyncio.create_task(
            _run_idle_policy(policy, pusher)
        )
        sweep_task = asyncio.create_task(
            _run_heartbeat_sweep(
                connections,
                heartbeat_timeout,
                sweep_interval if sweep_interval is not None else SWEEP_TICK_SECONDS,
            )
        )
        published = False
        if mdns_publisher is not None:
            try:
                published = mdns_publisher.start()
            except Exception as exc:
                logger.error("mDNS publication failed with %s", type(exc).__name__)
        try:
            yield
        finally:
            if published:
                try:
                    mdns_publisher.close()
                except Exception as exc:
                    logger.error(
                        "mDNS withdrawal failed with %s", type(exc).__name__
                    )
            # consume the schedulers' fate first: a crashed scheduler must
            # neither skip the cleanup below nor escape shutdown
            idle_task.cancel()
            sweep_task.cancel()
            for task in (idle_task, sweep_task):
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.error(
                        "background scheduler exited with %s",
                        type(exc).__name__,
                    )
            try:
                aclose = getattr(agent_client, "aclose", None)
                if aclose is not None:
                    await aclose()
            finally:
                store.close()

    app = FastAPI(
        title="xuanji-shu",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.store = store
    app.state.orchestrator = orchestrator
    app.state.agent_client = agent_client
    app.state.idle_policy = policy
    app.state.pusher = pusher

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "devices": store.count_devices()}

    @app.post("/v1/surfaces/{surface_id}/blank")
    async def blank_surface(surface_id: str, body: BlankRequest) -> dict:
        """Turn a surface off; a repeated blank changes nothing.

        The stored message is pushed over ``/ws/v1`` only when the blank
        actually transitioned the surface, so repeats never churn the wire.
        """
        previous = store.get_surface_view(surface_id)
        message = orchestrator.blank(
            surface_id, wake_mask=body.wake_mask, reason=body.reason
        )
        if previous is None or previous["ui"] is not None:
            await pusher.push(surface_id, message)
        return message

    @app.post("/v1/surfaces/{surface_id}/present")
    async def present_surface(
        surface_id: str, body: PresentRequest
    ) -> dict:
        """Deliver a full snapshot to a surface over its live connection.

        Expired presentations are refused with 410 before anything is
        written or pushed — an old event must never light a screen. A
        surface with no live connection still gets its stored snapshot; it
        is replayed by the next ``device.hello``.
        """
        if body.expires_at is not None:
            expires = _parse_expiry(body.expires_at)
            if expires <= datetime.now(timezone.utc):
                raise HTTPException(status_code=410, detail="presentation expired")
        policy.mark_activity(surface_id)
        try:
            message = orchestrator.present(
                surface_id,
                session_id=body.session_id,
                ui=body.ui,
                display=body.display,
                event_id=body.event_id,
                priority=body.priority,
                expires_at=body.expires_at,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await pusher.push(surface_id, message)
        return message

    @app.websocket("/ws/v1")
    async def ws_v2(websocket: WebSocket) -> None:
        await websocket.accept()
        connection_id = uuid4().hex
        connections[connection_id] = (websocket, time.monotonic())
        try:
            while True:
                try:
                    message = await websocket.receive_json()
                    connections[connection_id] = (
                        websocket,
                        time.monotonic(),
                    )
                    replies = await _handle_message(
                        message,
                        orchestrator,
                        connection_id,
                        policy=policy,
                        pusher=pusher,
                        websocket=websocket,
                    )
                except (ValidationError, ValueError) as exc:
                    logger.warning(
                        "discarding invalid /ws/v1 message (%s)",
                        type(exc).__name__,
                    )
                    replies = [_error("invalid_message")]
                for reply in replies:
                    await websocket.send_json(reply)
        except WebSocketDisconnect:
            pass
        finally:
            connections.pop(connection_id, None)
            orchestrator.unbind(connection_id)
            pusher.unbind(websocket)

    return app


async def _run_idle_policy(
    policy: IdlePowerPolicy, pusher: SurfacePusher
) -> None:
    """Blank idle surfaces every second; cancelled by lifespan shutdown.

    One failed tick — a store write or a push that raises — must never kill
    the scheduler: the exception class name is logged (never the message,
    which may embed data) and the next tick retries from scratch. Any
    exception type counts, not just ``RuntimeError``.
    """
    while True:
        try:
            for message in policy.expire_idle(datetime.now(timezone.utc)):
                await pusher.push(message["surface_id"], message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "idle policy tick failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(IDLE_TICK_SECONDS)


async def _run_heartbeat_sweep(
    connections: dict[str, tuple[WebSocket, float]],
    heartbeat_timeout: float,
    sweep_interval: float = SWEEP_TICK_SECONDS,
) -> None:
    """Close half-open connections whose keepalive went silent.

    Devices keep pinging while blanked (灭屏不 disconnect），so a silent
    connection means the peer is gone: close it to release the device's
    registration binding and push target — otherwise Shu cannot tell
    ``display_off + ready`` from a dead socket. One failed tick never
    kills the scheduler (same discipline as the idle policy sweep).
    """
    while True:
        try:
            now = time.monotonic()
            for connection_id, (websocket, last_seen) in list(
                connections.items()
            ):
                if now - last_seen > heartbeat_timeout:
                    connections.pop(connection_id, None)
                    logger.warning(
                        "connection %s silent beyond heartbeat timeout; closing",
                        connection_id,
                    )
                    await websocket.close(code=4000)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "heartbeat sweep failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(sweep_interval)


async def _handle_message(
    message: Any,
    orchestrator: Orchestrator,
    connection_id: str,
    *,
    policy: IdlePowerPolicy,
    pusher: SurfacePusher,
    websocket: WebSocket,
) -> list[dict]:
    """Dispatch one inbound message to the orchestrator."""
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        return [_error("invalid_message")]
    kind = message["type"]
    if kind == "device.hello":
        hello = DeviceHello.model_validate(message)
        ready = orchestrator.register(hello, connection_id)
        # registration makes the device idle-blankable: its surfaces start
        # their idle timers now and become push targets for server wakes
        pusher.bind(hello.surfaces, websocket)
        for surface_id in hello.surfaces:
            policy.mark_activity(surface_id)
        replies = [ready]
        for surface_id in hello.surfaces:
            snapshot = orchestrator.snapshot(surface_id)
            # a surface that was never displayed has nothing to replay
            if snapshot is not None:
                replies.append(snapshot)
        return replies
    if kind == "input.event":
        event = InputEvent.model_validate(message)
        # any genuine device touch keeps the screen alive, even when the
        # event itself is then rejected as stale or foreign
        policy.mark_activity(event.surface_id)
        return await orchestrator.handle_input(event, connection_id=connection_id)
    if kind == "surface.ack":
        ack = SurfaceAck.model_validate(message)
        return [orchestrator.handle_ack(ack.surface_id, ack.view_rev)]
    if kind == "ping":
        # v1 keepalive：seq 回显，不带时间戳（跨钟域 RTT 禁止，
        # docs/ui-protocol.md 传输章）。心跳不计入空闲灭屏活动：
        # 灭屏设备必须能一直心跳而不被当作活跃用户
        heartbeat = Heartbeat.model_validate(message)
        return [{"type": "pong", "seq": heartbeat.seq}]
    if kind == "surface.resync":
        surface_id = message.get("surface_id")
        if not isinstance(surface_id, str) or not surface_id:
            raise ValueError("surface.resync requires a surface_id")
        snapshot = orchestrator.snapshot(surface_id)
        return [snapshot] if snapshot is not None else []
    logger.warning("unknown message type %r", kind)
    return [_error("unknown_type")]


def _parse_expiry(value: str) -> datetime:
    """Parse an ISO-8601 instant; naive timestamps are read as UTC."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid expires_at") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _error(code: str) -> dict:
    return {"type": "error", "code": code}
