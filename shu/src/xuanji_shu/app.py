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
import json
import logging
import logging.handlers
import os
import random
import time
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.websockets import WebSocketDisconnect, WebSocketState

from .agent_client import AgentClient, resolved_agent_timeout
from .artifacts import ArtifactStore
from .contracts import DeviceHello, Heartbeat, InputEvent, SurfaceAck
from .mdns_publish import ShuMdnsPublisher
from .metrics import metrics
from .orchestrator import Orchestrator
from .power import DEFAULT_IDLE_SECONDS, IdlePowerPolicy
from .store import Store
from .surfaces import SurfaceManager

DEFAULT_AGENT_URL = "http://127.0.0.1:8001"
IDLE_TICK_SECONDS = 1
SWEEP_TICK_SECONDS = 10
COUNTER_TICK_SECONDS = 1
COUNTER_INGEST_MIN_INTERVAL_S = 0.1  # per-key ≤10 Hz（page-data-feed 预算）
MAX_PENDING_INPUTS = 8
DEFAULT_HEARTBEAT_TIMEOUT_SECONDS = 75  # ≈ 3 × 20s 设备心跳周期
DEFAULT_DB_VACUUM_INTERVAL_SECONDS = 3600  # 1 hour
DEFAULT_ARTIFACT_CLEANUP_INTERVAL_SECONDS = 600  # 10 minutes
DEFAULT_ARTIFACT_MAX_BYTES = 500 * 1024 * 1024  # 500 MB
# 页面引用的锁定引擎/A2UI 渲染器/主题版本不参与配额驱逐；逗号分隔可覆盖。
DEFAULT_ARTIFACT_PROTECTED_IDS = "threejs-engine,a2ui-renderer,a2ui-theme-luckin-dark"
# 制品页外链资源 CSP（§8.3 已知缝隙收口）：提示词的 "no external
# network resources" 是纪律，这里是校验。default-src 'none' 显式白名单；
# 'unsafe-inline' 承载 page_draft/卡片模板的单文件内联代码；data:/blob:
# 承载程序化纹理与内联资产。不设 frame-ancestors——设备壳是跨源 iframe
# 合法加载方。
# 注意：PageView iframe 是 sandbox opaque origin——按 CSP 规范，'self' 在
# 无同源概念的文档里不匹配任何 URL（设备端实测 WPE WebKit 2.50 会预网络
# 拦截），因此 PageView 内的模块 import()/fetch 必须显式列出枢自身 origin
# 才能放行；每次响应按请求 Host 动态生成，白名单语义不变（枢以外源全部
# 被拒）。
_ARTIFACT_CSP_TEMPLATE = (
    "default-src 'none'; "
    "script-src 'self' {origin} 'unsafe-inline'; "
    "style-src 'self' {origin} 'unsafe-inline' data:; "
    "img-src 'self' {origin} data: blob:; "
    "media-src 'self' {origin} data: blob:; "
    "font-src 'self' {origin} data:; "
    "connect-src 'self' {origin}; "
    "worker-src 'self' {origin} blob:; "
    # Scene3D 宿主组件在 A2UI 页内创建嵌套场景 iframe（同枢制品路由）。
    "frame-src 'self' {origin}; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'none'"
)


def artifact_content_security_policy(origin: str) -> str:
    """Build the artifact-page CSP; ``origin`` is the hub's scheme://authority."""
    # 防御：origin 仅接受 http(s) authority 形态，避免策略注入。
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-_~:\[\]]+", origin):
        raise ValueError(f"invalid csp origin {origin!r}")
    return _ARTIFACT_CSP_TEMPLATE.format(origin=origin)

# 页数据 feed（page-data-feed v1：卡片绑定同源轮询）。feed 名 2–3 段小写；
# 值只允许标量（§6 数据型：数字/布尔/短字符串），文案同源展示不入库 HTML。
_PAGE_FEED_RE = re.compile(
    r"^[a-z0-9][a-z0-9-]{0,31}(\.[a-z0-9][a-z0-9-]{0,31}){1,2}$")
_PAGE_FEED_FIELD_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
MAX_PAGE_FEED_FIELDS = 16
MAX_PAGE_FEED_VALUE_BYTES = 64
MAX_PAGE_FEEDS = 64
MAX_PAGE_FEEDS_PER_QUERY = 8
PAGE_FEED_DEMO_TICK_SECONDS = 3.0
# demo.coffee 状态机：阶段（展示文本 + 持续 tick 数）循环推进，离线 demo
# 的绑定卡片无采集源也能演示活数据。
PAGE_FEED_DEMO_NAME = "demo.coffee"
PAGE_FEED_DEMO_PHASES: tuple[tuple[str, str, int], ...] = (
    ("制作中 · 约 8 分钟", "brewing", 4),
    ("可取餐 · 请到柜台", "ready", 3),
    ("已完成 · 欢迎再来", "done", 3),
)

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    """Configure application logging with optional rotation.

    When ``SHU_LOG_FILE`` is set, logs are written to that file with
    rotation (10 MB per file, 5 backups). Console output is always kept
    so systemd/journald can capture it. ``SHU_LOG_LEVEL`` controls the
    root logger level (default ``INFO``).
    """
    log_file = os.environ.get("SHU_LOG_FILE", "").strip()
    level_name = os.environ.get("SHU_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    # Avoid duplicate handlers if called multiple times (e.g., in tests)
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        root.setLevel(level)
        return
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    if log_file:
        handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        handler.setFormatter(formatter)
        root.addHandler(handler)
        logger.info("file logging enabled: %s", log_file)
    root.setLevel(level)
    # Also set level on console handler if it exists (uvicorn adds one)
    for handler in root.handlers:
        if isinstance(handler, logging.StreamHandler) and not isinstance(
            handler, logging.handlers.RotatingFileHandler
        ):
            handler.setLevel(level)


def select_random_device(candidates: Sequence[str]) -> str:
    """Choose among eligible online device IDs; no spatial policy at this stage."""
    return random.choice(candidates)


class SurfacePusher:
    """Routes server-initiated messages to the live ``/ws/v1`` connection.

    The last connection that registered a surface owns its push target —
    re-registration moves the target with it, mirroring how the registry
    supersedes zombie connections. Nothing is queued: with no live
    connection the message is simply not delivered, and the device picks
    the current full snapshot up again on its next ``device.hello``.
    """

    def __init__(self) -> None:
        self._targets: dict[tuple[str, str], WebSocket] = {}
        self._send_locks: dict[WebSocket, asyncio.Lock] = {}
        self._sent_revs: dict[tuple[WebSocket, str], int] = {}
        self._bindings: dict[str, tuple[str | None, WebSocket]] = {}
        self._last_applied: dict[tuple[str, str], tuple[WebSocket, int]] = {}
        self._ping_seq: dict[WebSocket, int] = {}

    def bind(
        self, device_id: str, surface_ids: list[str], websocket: WebSocket,
        *, connection_id: str | None = None,
    ) -> None:
        self._bindings[device_id] = (connection_id, websocket)
        self._ping_seq.pop(websocket, None)
        for key in list(self._last_applied):
            if key[0] == device_id:
                del self._last_applied[key]
        for key in list(self._targets):
            if key[0] == device_id:
                del self._targets[key]
        for surface_id in surface_ids:
            self._targets[(device_id, surface_id)] = websocket

    def current_socket(self, device_id: str, connection_id: str) -> WebSocket | None:
        binding = self._bindings.get(device_id)
        return binding[1] if binding and binding[0] == connection_id else None

    def targets_socket(self, device_id: str, surface_id: str, websocket: WebSocket) -> bool:
        return self._targets.get((device_id, surface_id)) is websocket

    def record_ack(self, device_id: str, surface_id: str, websocket: WebSocket, view_rev: int) -> None:
        if self.targets_socket(device_id, surface_id, websocket):
            self._last_applied[(device_id, surface_id)] = (websocket, view_rev)

    def acked_view_rev(self, device_id: str, surface_id: str, websocket: WebSocket) -> int | None:
        applied = self._last_applied.get((device_id, surface_id))
        return applied[1] if applied and applied[0] is websocket else None

    def record_ping(self, websocket: WebSocket, seq: int) -> None:
        """Only the parsed receive path records a ping for its own socket."""
        if any(binding[1] is websocket for binding in self._bindings.values()):
            self._ping_seq[websocket] = seq

    def ping_seq(self, websocket: WebSocket) -> int | None:
        return self._ping_seq.get(websocket)

    def unbind(self, websocket: WebSocket) -> None:
        self._ping_seq.pop(websocket, None)
        for device_id, binding in list(self._bindings.items()):
            if binding[1] is websocket:
                del self._bindings[device_id]
        for key, applied in list(self._last_applied.items()):
            if applied[0] is websocket:
                del self._last_applied[key]
        stale = [
            surface_id
            for surface_id, target in self._targets.items()
            if target is websocket
        ]
        for surface_id in stale:
            del self._targets[surface_id]
        self._send_locks.pop(websocket, None)
        for key in list(self._sent_revs):
            if key[0] is websocket:
                del self._sent_revs[key]

    async def send(self, websocket: WebSocket, message: dict) -> None:
        async with self._send_locks.setdefault(websocket, asyncio.Lock()):
            surface_id = message.get("surface_id")
            rev = message.get("view_rev")
            if message.get("type") in {"surface.switch", "surface.patch", "surface.blank"} and isinstance(rev, int):
                key = (websocket, surface_id)
                if rev < self._sent_revs.get(key, 0):
                    return
                self._sent_revs[key] = rev
            await websocket.send_json(message)

    async def push(self, device_id: str, surface_id: str, message: dict) -> bool:
        """Write one message to the surface's connection; False if offline."""
        websocket = self._targets.get((device_id, surface_id))
        if websocket is None:
            return False
        try:
            await self.send(websocket, message)
        except Exception as exc:
            # any send failure means the connection is unusable: log the
            # exception class name only (messages may embed data) and drop
            # the dead target so the next registration rebinds it
            logger.error(
                "surface push failed with %s; dropping target",
                type(exc).__name__,
            )
            # Identity-based cleanup removes only this failed socket, never
            # a target/ACK belonging to a newer registration.
            self.unbind(websocket)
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


class SelectedPresentRequest(PresentRequest):
    model_config = ConfigDict(extra="forbid")
    surface_id: str = Field(default="main", min_length=1)


class PatchRequest(BaseModel):
    session_id: str = Field(min_length=1)
    base_view_rev: int = Field(ge=1)
    ops: list[dict[str, Any]]
    display: Literal["on", "off"] | None = None


class A2uiPushRequest(BaseModel):
    """SDK 直渲下行：官方 A2UI wire 消息推给当前 PageView 页面（P1）。"""

    session_id: str = Field(min_length=1)
    view_rev: int = Field(ge=1)
    messages: list[dict[str, Any]]


class CounterSubscribeRequest(BaseModel):
    device_id: str = Field(min_length=1)
    surface_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)


class ArtifactPublishRequest(BaseModel):
    """发布页面制品：生成侧上传内容，枢返回版本化引用（G1）。"""

    artifact_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    content: str = Field(min_length=1)
    content_type: str = Field(default="text/html; charset=utf-8", max_length=128)


class SurfaceInputRequest(BaseModel):
    """管理面输入注入：代替无键盘设备提交一次自然语言/动作输入。"""

    text: str = Field(min_length=1)


class DemoInputRequest(BaseModel):
    """demo 触发输入（SHU_DEMO=1）：从浏览器代替端侧触控发起一次 input。"""

    device_id: str | None = Field(default=None, min_length=1)
    surface_id: str = Field(default="main", min_length=1)
    text: str = Field(min_length=1)


class PageFeedIngestRequest(BaseModel):
    """页数据 feed 下发（page-data-feed v1）：标量值字典，禁止嵌套。"""

    values: dict[str, int | float | bool | str]


# demo viewer 页面（同源静态资源；SHU_DEMO=1 时经 /demo 提供）。
_DEMO_VIEWER_PATH = Path(__file__).with_name("demo_viewer.html")


def create_app(
    database_path: str = ":memory:",
    agent_client: Any | None = None,
    idle_seconds: int | None = None,
    heartbeat_timeout: float | None = None,
    sweep_interval: float | None = None,
    mdns_publisher: ShuMdnsPublisher | None = None,
    selector: Callable[[Sequence[str]], str] | None = None,
    artifact_store: ArtifactStore | None = None,
    artifact_base_url: str | None = None,
    db_journal_mode: str | None = None,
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
    ``db_journal_mode=None`` reads ``SHU_DB_JOURNAL_MODE`` (default WAL);
    the dual-QEMU harness selects DELETE because it reads the DB file from
    the container side of a bind mount, where WAL's shared-memory index does
    not propagate commits reliably.

    ``SHU_DB_VACUUM_INTERVAL_S`` (default 3600) controls how often the store
    runs a WAL checkpoint and, when the database exceeds 100 MB, a VACUUM.
    Set to 0 to disable.

    ``SHU_ARTIFACT_MAX_BYTES`` (default 500 MB) sets the artifact store quota;
    ``SHU_ARTIFACT_CLEANUP_INTERVAL_S`` (default 600) controls how often LRU
    eviction runs when the quota is exceeded. Set interval to 0 to disable.
    """
    if agent_client is None:
        agent_client = AgentClient(
            os.environ.get("SHU_AGENT_URL", DEFAULT_AGENT_URL),
            timeout=resolved_agent_timeout(os.environ),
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
    if db_journal_mode is None:
        db_journal_mode = os.environ.get("SHU_DB_JOURNAL_MODE", "WAL")
    store = Store(database_path, journal_mode=db_journal_mode)
    surfaces = SurfaceManager(store)
    orchestrator = Orchestrator(
        store, agent_client, surfaces=surfaces,
        artifacts=artifact_store, artifact_base_url=artifact_base_url,
    )
    policy = IdlePowerPolicy(surfaces, idle_seconds=idle_seconds)
    pusher = SurfacePusher()
    _counter_ingest_seen: dict[str, float] = {}
    orchestrator.set_pusher(pusher.push, on_activity=policy.mark_activity)
    choose_device = selector if selector is not None else select_random_device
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
        vacuum_interval = float(
            os.environ.get(
                "SHU_DB_VACUUM_INTERVAL_S",
                str(DEFAULT_DB_VACUUM_INTERVAL_SECONDS),
            )
        )
        maintenance_task = None
        if vacuum_interval > 0:
            maintenance_task = asyncio.create_task(
                _run_store_maintenance(store, vacuum_interval)
            )
        artifact_cleanup_interval = float(
            os.environ.get(
                "SHU_ARTIFACT_CLEANUP_INTERVAL_S",
                str(DEFAULT_ARTIFACT_CLEANUP_INTERVAL_SECONDS),
            )
        )
        artifact_max_bytes = int(
            os.environ.get(
                "SHU_ARTIFACT_MAX_BYTES",
                str(DEFAULT_ARTIFACT_MAX_BYTES),
            )
        )
        artifact_protected_ids = tuple(
            item.strip()
            for item in os.environ.get(
                "SHU_ARTIFACT_PROTECTED_IDS",
                DEFAULT_ARTIFACT_PROTECTED_IDS,
            ).split(",")
            if item.strip()
        )
        artifact_task = None
        if artifact_store is not None and artifact_cleanup_interval > 0:
            artifact_task = asyncio.create_task(
                _run_artifact_maintenance(
                    artifact_store, artifact_max_bytes,
                    artifact_cleanup_interval, artifact_protected_ids,
                )
            )
        published = False
        if mdns_publisher is not None:
            try:
                published = mdns_publisher.start()
            except Exception as exc:
                logger.error("mDNS publication failed with %s", type(exc).__name__)
        # 离线确定性数据源（page-data-feed Slice A）：枢侧定时推进共享
        # 计数并经既有 updateDataModel 路径推给订阅者；仅在显式启用时
        # 运行（demo/验收用），生产环境无此源。无订阅者不写库。
        test_feed_task = None
        if os.environ.get("SHU_TEST_FEED", "").strip() == "1":
            test_feed_task = asyncio.create_task(
                _run_counter_ticks(store, orchestrator, "demo", COUNTER_TICK_SECONDS)
            )
        # demo 页数据自动源（SHU_DEMO_PAGE_FEED=1）：定时推进 demo.coffee
        # feed（订单状态机），离线 demo 的绑定卡片无采集源也能演示活数据。
        # 复用 counter tick 调度纪律：单次失败不杀调度器。
        demo_feed_task = None
        if os.environ.get("SHU_DEMO_PAGE_FEED", "").strip() == "1":
            demo_feed_task = asyncio.create_task(
                _run_demo_page_feed(store, PAGE_FEED_DEMO_TICK_SECONDS)
            )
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
            tasks_to_cancel = [idle_task, sweep_task]
            if maintenance_task is not None:
                tasks_to_cancel.append(maintenance_task)
            if artifact_task is not None:
                tasks_to_cancel.append(artifact_task)
            if test_feed_task is not None:
                tasks_to_cancel.append(test_feed_task)
            if demo_feed_task is not None:
                tasks_to_cancel.append(demo_feed_task)
            for task in tasks_to_cancel:
                task.cancel()
            for task in tasks_to_cancel:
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
    app.state.artifact_store = artifact_store

    @app.get("/metrics")
    async def get_metrics() -> PlainTextResponse:
        """Prometheus-format metrics for local monitoring."""
        # Refresh gauges before rendering
        metrics.set_gauge("xuanji_db_size_bytes", store.db_size_bytes())
        metrics.set_gauge("xuanji_devices_registered", store.count_devices())
        metrics.set_gauge(
            "xuanji_websocket_connections_active", len(connections)
        )
        if artifact_store is not None:
            metrics.set_gauge(
                "xuanji_artifact_total_bytes", artifact_store.total_size_bytes()
            )
            metrics.set_gauge(
                "xuanji_artifact_count", artifact_store.artifact_count()
            )
        return PlainTextResponse(
            metrics.render(), media_type="text/plain; version=0.0.4"
        )

    @app.get("/debug/state")
    async def debug_state() -> dict:
        """Runtime state introspection for development and diagnostics.

        Exposes internal connection and surface state; intended for local
        development only. In production this endpoint should be blocked
        by the reverse proxy or bound to localhost only.
        """
        device_list = []
        for device in store.list_devices():
            device_id = device["device_id"]
            device_list.append({
                "device_id": device_id,
                "boot_id": device["boot_id"],
                "role": device["role"],
                "connection_id": device["connection_id"],
                "online": online_socket(device) is not None,
                "surfaces": [
                    {
                        "surface_id": sid,
                        "view": store.get_surface_view(device_id, sid),
                    }
                    for sid in store.list_surfaces(device_id)
                ],
            })
        return {
            "connections": {
                "active": len(connections),
                "ids": list(connections.keys()),
            },
            "devices": device_list,
            "agent": {
                "url": getattr(agent_client, "_base_url", None),
                "type": type(agent_client).__name__,
            },
            "artifacts": {
                "enabled": artifact_store is not None,
                "count": artifact_store.artifact_count() if artifact_store else 0,
                "total_bytes": artifact_store.total_size_bytes() if artifact_store else 0,
            },
            "database": {
                "path": store.path,
                "journal_mode": store.journal_mode,
                "size_bytes": store.db_size_bytes(),
            },
        }

    @app.post("/v1/artifacts")
    async def publish_artifact(body: ArtifactPublishRequest) -> dict:
        """发布页面制品版本，返回 {artifact_id, version, integrity} 引用。"""
        if artifact_store is None:
            raise HTTPException(status_code=503, detail="artifact store disabled")
        try:
            return artifact_store.publish(
                body.artifact_id, body.content, body.content_type
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/artifacts/{artifact_id}")
    async def artifact_meta(artifact_id: str) -> dict:
        if artifact_store is None:
            raise HTTPException(status_code=503, detail="artifact store disabled")
        meta = artifact_store.latest(artifact_id)
        if meta is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return meta

    @app.get("/artifacts/{artifact_id}/v{version}")
    async def artifact_content(
        artifact_id: str, version: int, request: Request,
    ) -> Response:
        """端侧展示容器加载的制品内容（重算完整性后原样返回）。"""
        if artifact_store is None:
            raise HTTPException(status_code=503, detail="artifact store disabled")
        try:
            resolved = artifact_store.resolve(artifact_id, version)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(
            content=resolved["content"],
            media_type=resolved["content_type"],
            headers={
                "X-Artifact-Integrity": resolved["integrity"],
                "X-Artifact-Version": str(resolved["version"]),
                # 外链资源 CSP：阻断制品页访问枢以外的任何网络源（§8.3）。
                # origin 按请求 Host 动态生成：opaque origin iframe 里
                # 'self' 不匹配任何 URL，模块 import()/fetch 需显式枢源。
                "Content-Security-Policy": artifact_content_security_policy(
                    f"{request.url.scheme}://{request.url.netloc}"),
                # PageView 是 sandbox opaque origin 的 iframe：页面制品动态
                # import() 引擎制品属于跨源模块加载，需要放行（制品是公开
                # 页面内容，无凭据语义）
                "Access-Control-Allow-Origin": "*",
            },
        )

    @app.post("/v1/page-feeds/{feed}")
    async def ingest_page_feed(feed: str, body: PageFeedIngestRequest) -> dict:
        """页数据 feed 下发（采集/演示源调用）：标量值 latest-wins 存储。"""
        if not _PAGE_FEED_RE.fullmatch(feed) or len(feed) > 64:
            raise HTTPException(status_code=422, detail="invalid feed name")
        if not body.values or len(body.values) > MAX_PAGE_FEED_FIELDS:
            raise HTTPException(
                status_code=422,
                detail=f"values must contain 1..{MAX_PAGE_FEED_FIELDS} fields")
        for field, value in body.values.items():
            if not _PAGE_FEED_FIELD_RE.fullmatch(field):
                raise HTTPException(status_code=422, detail="invalid field name")
            if isinstance(value, str) and len(value.encode("utf-8")) > MAX_PAGE_FEED_VALUE_BYTES:
                raise HTTPException(status_code=422, detail="string value too long")
        if not store.page_feed_known(feed) and store.page_feed_count() >= MAX_PAGE_FEEDS:
            raise HTTPException(status_code=429, detail="too many page feeds")
        return store.ingest_page_feed(feed, dict(body.values))

    @app.get("/v1/page-feeds/latest")
    async def page_feeds_latest(feeds: str) -> Response:
        """页数据快照：制品页同源轮询（opaque origin，需 ACAO:*）。

        未知 feed 名直接缺席（页面保留首帧静态回退值），不报错不补发。
        """
        names = [name for name in feeds.split(",") if name]
        if not names or len(names) > MAX_PAGE_FEEDS_PER_QUERY or any(
                not _PAGE_FEED_RE.fullmatch(name) for name in names):
            raise HTTPException(status_code=422, detail="invalid feeds query")
        return Response(
            content=json.dumps(
                {"feeds": store.page_feed_latest(names)},
                ensure_ascii=False, separators=(",", ":")),
            media_type="application/json",
            headers={"Access-Control-Allow-Origin": "*",
                     "Cache-Control": "no-store"},
        )

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "devices": store.count_devices()}

    def require_surface(device_id: str, surface_id: str) -> None:
        if surface_id not in store.list_surfaces(device_id):
            raise HTTPException(status_code=404, detail="device surface not found")

    def resolve_surface(surface_id: str) -> str:
        owners = store.surface_owners(surface_id)
        if len(owners) > 1:
            raise HTTPException(status_code=409, detail="ambiguous surface; specify device_id")
        if not owners:
            raise HTTPException(status_code=404, detail="surface not found")
        return owners[0]

    def online_socket(device: dict) -> WebSocket | None:
        connection_id = device["connection_id"]
        live = connections.get(connection_id)
        websocket = pusher.current_socket(device["device_id"], connection_id)
        if live is None or websocket is None or live[0] is not websocket:
            return None
        if (websocket.client_state != WebSocketState.CONNECTED
                or websocket.application_state != WebSocketState.CONNECTED
                or time.monotonic() - live[1] > heartbeat_timeout):
            return None
        # Store history alone is never an online registration.
        for surface_id in store.list_surfaces(device["device_id"]):
            try:
                orchestrator.authorize_surface(connection_id, surface_id)
            except ValueError:
                return None
        return websocket

    @app.get("/v1/devices")
    async def list_devices() -> dict:
        return {"devices": [{
            "device_id": device["device_id"], "boot_id": device["boot_id"],
            "online": online_socket(device) is not None,
            "surfaces": store.list_surfaces(device["device_id"]),
        } for device in store.list_devices()]}

    @app.get("/v1/devices/{device_id}/status")
    async def device_status(device_id: str) -> dict:
        device = store.get_device(device_id)
        if device is None:
            raise HTTPException(status_code=404, detail="device not found")
        websocket = online_socket(device)
        connection_id = device["connection_id"] if websocket is not None else None
        ack = {}
        if websocket is not None:
            for surface_id in store.list_surfaces(device_id):
                rev = pusher.acked_view_rev(device_id, surface_id, websocket)
                if rev is not None:
                    ack[surface_id] = {"view_rev": rev, "connection_id": connection_id}
        return {
            "connected": websocket is not None,
            "connection_id": connection_id,
            "boot_id": device["boot_id"],
            "ping_seq": pusher.ping_seq(websocket) if websocket is not None else None,
            "ack": ack,
        }

    @app.get("/v1/devices/{device_id}/surfaces/{surface_id}")
    async def get_surface(device_id: str, surface_id: str) -> dict:
        require_surface(device_id, surface_id)
        view = store.get_surface_view(device_id, surface_id)
        device = store.get_device(device_id)
        websocket = online_socket(device)
        return {**(view if view is not None else {
            "device_id": device_id, "surface_id": surface_id,
            "session_id": None, "view_rev": 0, "display": None,
            "ui": None, "wake_mask": [], "reason": None,
            "expires_at": None, "updated_at": None,
        }), "acked_view_rev": pusher.acked_view_rev(device_id, surface_id, websocket)
            if websocket is not None else None}

    @app.post("/v1/present")
    async def selected_present(body: SelectedPresentRequest) -> dict:
        candidates = []
        for device in store.list_devices():
            websocket = online_socket(device)
            if (websocket is not None and body.surface_id in store.list_surfaces(device["device_id"])
                    and pusher.targets_socket(device["device_id"], body.surface_id, websocket)):
                candidates.append(device["device_id"])
        if not candidates:
            raise HTTPException(status_code=503, detail="no online device supports requested surface")
        device_id = choose_device(tuple(candidates))
        if device_id not in candidates:
            raise HTTPException(status_code=503, detail="selector returned an ineligible device")
        message = await present_surface(device_id, body.surface_id, body)
        return {"device_id": device_id, "surface_id": body.surface_id, "message": message}

    @app.post("/v1/surfaces/{surface_id}/blank")
    async def legacy_blank(surface_id: str, body: BlankRequest) -> dict:
        return await blank_surface(resolve_surface(surface_id), surface_id, body)

    @app.post("/v1/surfaces/{surface_id}/present")
    async def legacy_present(surface_id: str, body: PresentRequest) -> dict:
        return await present_surface(resolve_surface(surface_id), surface_id, body)

    @app.post("/v1/surfaces/{surface_id}/patch")
    async def legacy_patch(surface_id: str, body: PatchRequest) -> dict:
        return await patch_surface(resolve_surface(surface_id), surface_id, body)

    @app.post("/v1/devices/{device_id}/surfaces/{surface_id}/blank")
    async def blank_surface(device_id: str, surface_id: str, body: BlankRequest) -> dict:
        """Turn a surface off; a repeated blank changes nothing.

        The stored message is pushed over ``/ws/v1`` only when the blank
        actually transitioned the surface, so repeats never churn the wire.
        """
        require_surface(device_id, surface_id)
        previous = store.get_surface_view(device_id, surface_id)
        message = orchestrator.blank(
            device_id, surface_id, wake_mask=body.wake_mask, reason=body.reason
        )
        if previous is None or previous["ui"] is not None:
            await pusher.push(device_id, surface_id, message)
        return message

    @app.post("/v1/devices/{device_id}/surfaces/{surface_id}/present")
    async def present_surface(
        device_id: str, surface_id: str, body: PresentRequest
    ) -> dict:
        """Deliver a full snapshot to a surface over its live connection.

        Expired presentations are refused with 410 before anything is
        written or pushed — an old event must never light a screen. A
        surface with no live connection still gets its stored snapshot; it
        is replayed by the next ``device.hello``.
        """
        require_surface(device_id, surface_id)
        if body.expires_at is not None:
            expires = _parse_expiry(body.expires_at)
            if expires <= datetime.now(timezone.utc):
                raise HTTPException(status_code=410, detail="presentation expired")
        policy.mark_activity(device_id, surface_id)
        try:
            message = orchestrator.present(
                device_id, surface_id,
                session_id=body.session_id,
                ui=body.ui,
                display=body.display,
                event_id=body.event_id,
                priority=body.priority,
                expires_at=body.expires_at,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await pusher.push(device_id, surface_id, message)
        return message

    @app.post("/v1/devices/{device_id}/surfaces/{surface_id}/patch")
    async def patch_surface(device_id: str, surface_id: str, body: PatchRequest) -> dict:
        require_surface(device_id, surface_id)
        current = store.get_surface_view(device_id, surface_id)
        if current is None or current["view_rev"] != body.base_view_rev or current["ui"] is None:
            raise HTTPException(status_code=409, detail="view revision conflict; resync")
        if current["session_id"] != body.session_id:
            raise HTTPException(status_code=409, detail="session conflict")
        try:
            message = surfaces.patch(device_id, surface_id, body.session_id,
                                     ops=body.ops, base_view_rev=body.base_view_rev, display=body.display)
        except ValueError as exc:
            latest = store.get_surface_view(device_id, surface_id)
            status = 409 if latest and latest["view_rev"] != body.base_view_rev else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        policy.mark_activity(device_id, surface_id)
        await pusher.push(device_id, surface_id, message)
        return message

    @app.post("/v1/devices/{device_id}/surfaces/{surface_id}/a2ui")
    async def a2ui_push_surface(
        device_id: str, surface_id: str, body: A2uiPushRequest
    ) -> dict:
        """Relay official A2UI wire messages to the live PageView page.

        SDK 直渲路径（完全兼容路线 P1）：不 bump ``view_rev``、不落库，
        视图/会话/灭屏/体积校验全部前置；失败时页面保持当前渲染状态，
        由调用方修正后重推。
        """
        require_surface(device_id, surface_id)
        try:
            message = surfaces.push_a2ui(
                device_id, surface_id,
                session_id=body.session_id, view_rev=body.view_rev,
                messages=body.messages,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        sent = await pusher.push(device_id, surface_id, message)
        if not sent:
            raise HTTPException(status_code=503, detail="device offline")
        return message

    @app.post("/v1/surfaces/{surface_id}/a2ui")
    async def legacy_a2ui_push(surface_id: str, body: A2uiPushRequest) -> dict:
        return await a2ui_push_surface(resolve_surface(surface_id), surface_id, body)

    async def _inject_surface_input(
        device: dict, surface_id: str, text: str,
    ) -> dict:
        websocket = online_socket(device)
        if websocket is None:
            raise HTTPException(status_code=503, detail="device not online")
        if surface_id not in store.list_surfaces(device["device_id"]):
            raise HTTPException(status_code=404, detail="device surface not found")
        # 水位之上取下一个序号：与端侧重放/去重语义共存，注入事件
        # 不会被 accept_input 判为 stale_input_seq。
        seq = store.input_watermark(device["device_id"], device["boot_id"]) + 1
        event = InputEvent(
            event_id=uuid4().hex,
            input_seq=seq,
            device_id=device["device_id"],
            boot_id=device["boot_id"],
            surface_id=surface_id,
            text=text,
        )
        policy.mark_activity(device["device_id"], surface_id)
        replies = await orchestrator.handle_input(
            event, connection_id=device["connection_id"]
        )
        for reply in replies:
            await pusher.send(websocket, reply)
        return {
            "device_id": device["device_id"],
            "surface_id": surface_id,
            "input_seq": seq,
            "replies": [reply.get("type") for reply in replies],
        }

    @app.post("/v1/devices/{device_id}/surfaces/{surface_id}/input")
    async def surface_input(
        device_id: str, surface_id: str, body: SurfaceInputRequest,
    ) -> dict:
        require_surface(device_id, surface_id)
        device = store.get_device(device_id)
        if device is None:
            raise HTTPException(status_code=404, detail="device not found")
        return await _inject_surface_input(device, surface_id, body.text)

    @app.post("/v1/shared/counters/{key}")
    async def create_counter(key: str) -> dict:
        return store.create_counter(key)

    @app.get("/v1/shared/counters/{key}")
    async def get_counter(key: str) -> dict:
        state = store.get_counter(key)
        if state is None:
            raise HTTPException(status_code=404, detail="counter not found")
        return state

    @app.post("/v1/shared/counters/{key}/increment")
    async def ingest_counter(key: str) -> dict:
        """External ingest source tick (page-data-feed Slice B).

        采集/模拟源推进计数：复用 ``ingest_counter`` 同一域事务与
        updateDataModel 下发路径；per-key 限频 ≤10 Hz（草案预算），
        超频 429 而不排队——latest-wins 语义下丢源 tick 优于积压。
        """
        if store.get_counter(key) is None:
            raise HTTPException(status_code=404, detail="counter not found")
        now = time.monotonic()
        last = _counter_ingest_seen.get(key)
        if last is not None and now - last < COUNTER_INGEST_MIN_INTERVAL_S:
            raise HTTPException(status_code=429, detail="ingest rate limit")
        _counter_ingest_seen[key] = now
        state = await orchestrator.ingest_counter(key)
        if state is None:
            raise HTTPException(status_code=404, detail="counter not found")
        return state

    @app.post("/v1/shared/counters/{key}/subscribe")
    async def subscribe_counter(key: str, body: CounterSubscribeRequest) -> dict:
        require_surface(body.device_id, body.surface_id)
        if store.get_counter(key) is None:
            raise HTTPException(status_code=404, detail="counter not found")
        try:
            result = await orchestrator.subscribe_counter(key, body.device_id, body.surface_id, body.session_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        policy.mark_activity(body.device_id, body.surface_id)
        return result

    # ------------------------------------------------------------------
    # demo（SHU_DEMO=1 门控）：浏览器体验链路。/demo 提供 viewer 页（与枢
    # 同源，可直接轮询管理端点）；/v1/demo/input 合成一次端侧输入事件，
    # 复用与真实触控完全相同的 decide→制品→switch 管线，并把回复推回
    # 设备连接。仅限本地体验，生产环境不注册这两个路由。
    # ------------------------------------------------------------------
    demo_enabled = os.environ.get("SHU_DEMO", "0") == "1"
    if demo_enabled:
        @app.get("/demo", response_class=HTMLResponse)
        async def demo_viewer() -> HTMLResponse:
            try:
                html = _DEMO_VIEWER_PATH.read_text(encoding="utf-8")
            except OSError:
                raise HTTPException(status_code=500, detail="demo viewer asset missing")
            return HTMLResponse(html)

        @app.post("/v1/demo/input")
        async def demo_input(body: DemoInputRequest) -> dict:
            if body.device_id is not None:
                device = store.get_device(body.device_id)
                if device is None:
                    raise HTTPException(status_code=404, detail="device not found")
            else:
                online = [d for d in store.list_devices() if online_socket(d) is not None]
                if not online:
                    raise HTTPException(status_code=503, detail="no online device")
                device = store.get_device(choose_device([d["device_id"] for d in online]))
            return await _inject_surface_input(device, body.surface_id, body.text)

    @app.websocket("/ws/v1")
    async def ws_v1(websocket: WebSocket) -> None:
        await websocket.accept()
        connection_id = uuid4().hex
        connections[connection_id] = (websocket, time.monotonic())
        metrics.inc("xuanji_ws_connections_total")
        input_tasks: set[asyncio.Task] = set()

        async def process(message: Any) -> None:
            try:
                replies = await _handle_message(
                    message, orchestrator, connection_id, policy=policy,
                    pusher=pusher, websocket=websocket,
                )
            except (ValidationError, ValueError) as exc:
                logger.warning("discarding invalid /ws/v1 message (%s)", type(exc).__name__)
                replies = [_error("invalid_message")]
            for reply in replies:
                await pusher.send(websocket, reply)

        def input_done(task: asyncio.Task) -> None:
            input_tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.error("input task failed with %s", type(task.exception()).__name__)

        try:
            while True:
                try:
                    message = await websocket.receive_json()
                except ValueError:
                    await pusher.send(websocket, _error("invalid_message"))
                    continue
                connections[connection_id] = (websocket, time.monotonic())
                if isinstance(message, dict) and message.get("type") == "input.event":
                    # Done callbacks may not have run yet; count only live work.
                    input_tasks.difference_update(task for task in tuple(input_tasks) if task.done())
                    if len(input_tasks) >= MAX_PENDING_INPUTS:
                        await pusher.send(websocket, {
                            "type": "input.rejected", "event_id": message.get("event_id"),
                            "reason": "busy",
                        })
                        metrics.inc("xuanji_input_events_total", status="rejected", reason="busy")
                        continue
                    task = asyncio.create_task(process(message))
                    input_tasks.add(task)
                    task.add_done_callback(input_done)
                else:
                    await process(message)
        except WebSocketDisconnect:
            pass
        finally:
            for task in list(input_tasks):
                task.cancel()
            await asyncio.gather(*input_tasks, return_exceptions=True)
            connections.pop(connection_id, None)
            orchestrator.unbind(connection_id)
            pusher.unbind(websocket)
            metrics.inc("xuanji_ws_connections_closed_total")

    return app


async def _run_demo_page_feed(store: Store, interval_seconds: float) -> None:
    """Advance the demo.coffee order state machine as the offline page feed.

    同 counter tick 的调度纪律：单次失败记日志后继续下一个 tick；
    取消时静默退出。
    """
    total_ticks = sum(duration for _, _, duration in PAGE_FEED_DEMO_PHASES)
    tick = 0
    while True:
        try:
            position = tick % total_ticks
            for status, phase, duration in PAGE_FEED_DEMO_PHASES:
                if position < duration:
                    progress = round(100 * (position + 1) / total_ticks)
                    store.ingest_page_feed(PAGE_FEED_DEMO_NAME, {
                        "status": status, "phase": phase, "progress": progress,
                    })
                    break
                position -= duration
            tick += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "demo page feed tick failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(interval_seconds)


async def _run_counter_ticks(
    store: Store, orchestrator: Orchestrator, key: str, interval_seconds: float
) -> None:
    """Advance the shared counter every tick as the offline deterministic feed.

    同 idle policy 的调度纪律：单次失败不杀调度器；无订阅者时跳过
    （不空转写库、不推送）。
    """
    while True:
        try:
            if store.counter_subscribers(key):
                await orchestrator.ingest_counter(key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "counter tick failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(interval_seconds)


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
                await pusher.push(message["device_id"], message["surface_id"], {k: v for k, v in message.items() if k != "device_id"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "idle policy tick failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(IDLE_TICK_SECONDS)


async def _run_store_maintenance(store: Store, interval_seconds: float) -> None:
    """Periodically checkpoint WAL and VACUUM the SQLite database.

    Checkpoints run every interval; VACUUM runs only when the database file
    exceeds a threshold (100 MB) to avoid unnecessary I/O on small databases.
    One failed tick never kills the scheduler.
    """
    vacuum_threshold_bytes = 100 * 1024 * 1024  # 100 MB
    while True:
        try:
            result = store.wal_checkpoint("TRUNCATE")
            logger.info(
                "WAL checkpoint: busy=%s log=%s checkpointed=%s",
                result["busy"], result["log"], result["checkpointed"],
            )
            if store.db_size_bytes() > vacuum_threshold_bytes:
                logger.info("database exceeds %d bytes; running VACUUM", vacuum_threshold_bytes)
                store.vacuum()
                logger.info("VACUUM completed; new size=%d bytes", store.db_size_bytes())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "store maintenance failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(interval_seconds)


async def _run_artifact_maintenance(
    artifact_store: ArtifactStore,
    max_total_bytes: int,
    interval_seconds: float,
    protected_ids: tuple[str, ...] = (),
) -> None:
    """Periodically enforce artifact store quota via LRU eviction.

    Protected artifact versions (for example the locked engine referenced by
    pages) are retained even under quota pressure. One failed tick never kills
    the scheduler.
    """
    while True:
        try:
            evicted = artifact_store.enforce_quota(
                max_total_bytes, protected_ids=protected_ids)
            if evicted["versions"]:
                logger.info(
                    "artifact quota enforced: evicted %d version(s), %d bytes freed",
                    evicted["versions"], evicted["bytes"],
                )
            if (evicted["protected_versions"]
                    and artifact_store.total_size_bytes() > max_total_bytes):
                logger.warning(
                    "protected artifacts exceed quota (%d > %d bytes)",
                    artifact_store.total_size_bytes(), max_total_bytes,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "artifact maintenance failed with %s; retrying next tick",
                type(exc).__name__,
            )
        await asyncio.sleep(interval_seconds)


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
        pusher.bind(hello.device_id, hello.surfaces, websocket, connection_id=connection_id)
        policy.register_surfaces(hello.device_id, hello.surfaces)
        for surface_id in hello.surfaces:
            policy.mark_activity(hello.device_id, surface_id)
        replies = [ready]
        for surface_id in hello.surfaces:
            snapshot = orchestrator.snapshot(hello.device_id, surface_id)
            # a surface that was never displayed has nothing to replay
            if snapshot is not None:
                replies.append(snapshot)
        return replies
    if kind == "input.event":
        event = InputEvent.model_validate(message)
        # Only accepted input refreshes idle activity; stale, duplicate or
        # foreign input must not keep a device awake.
        start = time.monotonic()
        replies = await orchestrator.handle_input(event, connection_id=connection_id)
        duration = time.monotonic() - start
        metrics.observe("xuanji_input_event_duration_seconds", duration)
        if not replies or replies[0].get("type") != "input.rejected":
            device_id = orchestrator.authorize_surface(connection_id, event.surface_id)
            policy.mark_activity(device_id, event.surface_id)
            metrics.inc("xuanji_input_events_total", status="accepted")
        else:
            reason = replies[0].get("reason", "unknown") if replies else "unknown"
            metrics.inc("xuanji_input_events_total", status="rejected", reason=reason)
        return replies
    if kind == "surface.ack":
        ack = SurfaceAck.model_validate(message)
        device_id = orchestrator.authorize_surface(connection_id, ack.surface_id)
        reply = orchestrator.handle_ack(device_id, ack.surface_id, ack.view_rev)
        if reply["type"] == "surface.ack.ok":
            pusher.record_ack(device_id, ack.surface_id, websocket, ack.view_rev)
        return [reply]
    if kind == "ping":
        # v1 keepalive：seq 回显，不带时间戳（跨钟域 RTT 禁止，
        # docs/ui-protocol.md 传输章）。心跳不计入空闲灭屏活动：
        # 灭屏设备必须能一直心跳而不被当作活跃用户
        heartbeat = Heartbeat.model_validate(message)
        pusher.record_ping(websocket, heartbeat.seq)
        return [{"type": "pong", "seq": heartbeat.seq}]
    if kind == "surface.resync":
        surface_id = message.get("surface_id")
        if not isinstance(surface_id, str) or not surface_id:
            raise ValueError("surface.resync requires a surface_id")
        device_id = orchestrator.authorize_surface(connection_id, surface_id)
        snapshot = orchestrator.snapshot(device_id, surface_id)
        return [snapshot] if snapshot is not None else []
    if kind == "page.a2ui.sync":
        # 页面（重）加载完成后的重放请求：壳页 PageView 每次报
        # PAGE_READY 时发送。枢只在最近一批推送仍与当前视图同会话同
        # rev 且未灭屏时回放 page.a2ui，否则不回消息——重放永远不会
        # 把旧会话的内容投到新视图上。
        surface_id = message.get("surface_id")
        if not isinstance(surface_id, str) or not surface_id:
            raise ValueError("page.a2ui.sync requires a surface_id")
        device_id = orchestrator.authorize_surface(connection_id, surface_id)
        replay = orchestrator.page_a2ui_sync(device_id, surface_id)
        if replay is not None:
            # 标记为重放：壳页收到时若本页实例已收到过推送（sync 响应与
            # 推送在下行队列中竞速），丢弃以防重复 createSurface。
            replay["replayed"] = True
        return [replay] if replay is not None else []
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
