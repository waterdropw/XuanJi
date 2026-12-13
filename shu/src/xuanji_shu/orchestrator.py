"""Input orchestration: the bridge between device input and surface output.

``Orchestrator`` is the Shu-side decision loop. It validates that an input
event really comes from the connection that claims it, enforces the
per-``boot_id`` ``input_seq`` watermark so old input can never override a
newer surface, calls the agent worker through ``AgentClient``, and turns the
resulting ``AgentDecision`` into a full ``surface.switch`` via the
whitelisted UI builder. Every degradation path — agent down, a decision the
device cannot render, an unsupported action, stale input, a foreign device —
collapses into an explicit, deterministic reply: never silence, never a
half-applied switch.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Protocol
from collections.abc import Awaitable, Callable

from . import a2ui_host, a2ui_wire
from .agent_runtime import AgentUnavailable
from .artifacts import ArtifactStore
from .contracts import (
    DEFAULT_AGENT_CAPABILITIES,
    PRODUCT_DEVICE_REQUIREMENTS,
    AgentDecision,
    AgentRequest,
    DeviceHello,
    InputEvent,
)
from .metrics import metrics
from .registry import DeviceRegistry
from .store import Store
from .surfaces import SurfaceManager
from .ui import CATALOG_ID, build_snapshot
from .web_runtime import a2ui
from .web_runtime.a2ui import theme as a2ui_theme

logger = logging.getLogger(__name__)

AGENT_ERROR_UI_TEXT = "服务暂时不可用，请稍后重试"
UNSUPPORTED_ACTION_UI_TEXT = "当前版本不支持该动作"
PAGE_UNAVAILABLE_UI_TEXT = "页面资源暂不可用"
# 离线兜底标记写入 surface.dataModel 的键名：镜像端（demo viewer）据此
# 提示“模型不可用，已自动切换离线生成”。设备壳不绑定该键，渲染不受影响。
FALLBACK_DATA_KEY = "xuanjiFallback"


class DecisionClient(Protocol):
    """What ``AgentClient`` (or a test double) must provide."""

    async def decide(self, request: AgentRequest) -> AgentDecision: ...


class Orchestrator:
    """Routes validated device input to versioned surface snapshots."""

    def __init__(
        self,
        store: Store,
        agent_client: DecisionClient,
        *,
        registry: DeviceRegistry | None = None,
        surfaces: SurfaceManager | None = None,
        artifacts: ArtifactStore | None = None,
        artifact_base_url: str | None = None,
    ) -> None:
        self._store = store
        self._agent_client = agent_client
        self._registry = registry if registry is not None else DeviceRegistry(store)
        self._surfaces = surfaces if surfaces is not None else SurfaceManager(store)
        # 制品托管（G1）：枢只消费版本化页面制品；未启用时 artifact_request
        # 决策降级为固定提示页，而不是静默忽略或暴露内部错误
        self._artifacts = artifacts
        self._artifact_base_url = (
            artifact_base_url.rstrip("/") if artifact_base_url else None
        )
        # 共享计数器官方 SDK 宿主页制品 URL（惰性发布、内容寻址幂等）。
        self._counter_host_src: str | None = None
        # connection_id -> the DeviceHello that connection presented
        self._bindings: dict[str, DeviceHello] = {}
        # (device_id, boot_id) -> highest input_seq accepted from that boot
        self._push: Callable[[str, str, dict], Awaitable[bool]] | None = None
        self._delivery_activity: Callable[[str, str], None] | None = None

    # -- registration and snapshots ------------------------------------------

    def register(self, hello: DeviceHello, connection_id: str) -> dict:
        """Persist the device, bind the connection, return ``device.ready``."""
        existing = self._bindings.get(connection_id)
        if existing is not None and (existing.device_id != hello.device_id or existing.boot_id != hello.boot_id):
            raise ValueError("connection identity cannot change")
        if existing is not None:
            device = self._store.get_device(existing.device_id)
            if device is None or device["connection_id"] != connection_id:
                raise ValueError("superseded_connection")
        ready = self._registry.register(hello, connection_id)
        self._bindings[connection_id] = hello
        # 重连基线播种（session-surface-protocol §12.1）：设备上报重启前
        # 的 last_input_seq，Shu 重置该 (device_id, boot_id) 的水位，使
        # 重连后的输入从正确序号继续，而不是被误判 stale
        if hello.last_input_seq > 0:
            self._store.seed_input(hello.device_id, hello.boot_id, hello.last_input_seq)
        return ready

    def unbind(self, connection_id: str) -> None:
        """Forget a closed connection; its inputs are no longer trusted."""
        self._bindings.pop(connection_id, None)

    def snapshot(self, device_id: str, surface_id: str) -> dict | None:
        """Current complete view, or ``None`` when never displayed."""
        return self._surfaces.resync(device_id, surface_id)

    def page_a2ui_sync(self, device_id: str, surface_id: str) -> dict | None:
        """Last pushed page.a2ui batch if it still matches the live view.

        壳页页面（重）加载完成（PAGE_READY）后请求重放：
        1. 优先返回 SurfaceManager 缓存的同会话同 rev ``page.a2ui`` 批次；
        2. 若无显式推送缓存但当前活跃视图匹配共享计数器订阅，则直接从
           SQLite 读取最新计数值合成 ``updateDataModel``——确保离线重连、
           Cog 崩溃重启或枢进程重启后均能精确恢复最新值。
        """
        stored = self._surfaces.page_a2ui_sync(device_id, surface_id)
        if stored is not None:
            return stored
        sub = self._store.counter_subscription(device_id, surface_id)
        if sub is None:
            return None
        view = self._store.get_surface_view(device_id, surface_id)
        if (
            view is None
            or view["ui"] is None
            or view["display"] == "off"
            or view["session_id"] != sub["session_id"]
        ):
            return None
        state = self._store.get_counter(sub["key"])
        if state is None:
            return None
        return {
            "type": "page.a2ui",
            "surface_id": surface_id,
            "session_id": view["session_id"],
            "view_rev": view["view_rev"],
            "messages": [
                {
                    "version": a2ui.PROTOCOL_VERSION,
                    "updateDataModel": {
                        "surfaceId": "main",
                        "path": "/counter/value",
                        "value": state["value"],
                    },
                },
            ],
            "renderer": {"sdk": a2ui.SDK_VERSIONS, "protocol": a2ui.PROTOCOL_VERSION},
        }

    def handle_ack(self, device_id: str, surface_id: str, view_rev: int) -> dict:
        """Answer ``surface.ack`` with ok or the revision mismatch."""
        if self._surfaces.ack(device_id, surface_id, view_rev):
            return {
                "type": "surface.ack.ok",
                "surface_id": surface_id,
                "view_rev": view_rev,
            }
        message: dict[str, Any] = {
            "type": "surface.ack.rejected",
            "surface_id": surface_id,
            "view_rev": view_rev,
        }
        view = self._store.get_surface_view(device_id, surface_id)
        if view is not None:
            message["current_view_rev"] = view["view_rev"]
        return message

    # -- server-initiated power and delivery ---------------------------------

    def blank(
        self,
        device_id: str,
        surface_id: str,
        *,
        wake_mask: list[str] | None = None,
        reason: str | None = None,
    ) -> dict:
        """Server-side blank: power the surface down via ``SurfaceManager``."""
        return self._surfaces.blank(
            device_id, surface_id, wake_mask=wake_mask, reason=reason
        )

    def present(
        self,
        device_id: str,
        surface_id: str,
        *,
        session_id: str,
        ui: dict[str, Any],
        display: str | None = None,
        event_id: str | None = None,
        priority: str | None = None,
        expires_at: str | None = None,
    ) -> dict:
        """Deliver a fresh full snapshot from the cloud side.

        This reuses the same ``switch`` path device input takes, so the
        wake lands as one validated, versioned ``surface.switch`` — never
        a patch on top of a possibly-blanked view.
        """
        with self._store.transaction():
            session = self._store.get_session(session_id)
            if session is None:
                self._store.create_session(device_id, session_id)
            elif session["status"] != "active":
                raise ValueError("session is not active")
            message = self._surfaces.switch(
                device_id, surface_id, session_id, ui=ui, display=display,
                event_id=event_id, priority=priority, expires_at=expires_at,
            )
            self._store.attach_session(session_id, device_id, surface_id)
        return message

    # -- the input loop -------------------------------------------------------

    async def handle_input(
        self, event: InputEvent, *, connection_id: str
    ) -> list[dict]:
        """Turn one input event into surface messages, or one rejection."""
        rejection = self._validate_source(event, connection_id)
        if rejection is not None:
            return [rejection]
        binding = self._bindings[connection_id]
        event = event.model_copy(update={"device_id": binding.device_id, "boot_id": binding.boot_id})
        # the watermark advances as soon as the event is accepted for
        # processing, so a retry or a slow duplicate can never re-run it
        if event.text in ("counter.increment", "a2ui:counter.increment"):
            with self._store.transaction():
                subscription = self._store.counter_subscription(event.device_id, event.surface_id)
                if subscription is None:
                    return [self._rejection(event, "not_subscribed")]
                if event.session_id is not None and event.session_id != subscription["session_id"]:
                    return [self._rejection(event, "session_mismatch")]
                reason = self._store.accept_input(event.device_id, event.boot_id, event.event_id, event.input_seq)
                if reason:
                    return [self._rejection(event, reason)]
                state = self._store.increment_counter(subscription["key"])
                deliveries = self._counter_views(state)
                for device_id, surface_id, message in deliveries:
                    if (device_id, surface_id) == (event.device_id, event.surface_id):
                        message.update(input_seq=event.input_seq, event_id=event.event_id)
            await self._deliver(deliveries)
            # App's pusher already delivered the source snapshot as well.
            return [] if self._push is not None else [m for d, s, m in deliveries if (d, s) == (event.device_id, event.surface_id)]
        reason = self._store.accept_input(event.device_id, event.boot_id, event.event_id, event.input_seq)
        if reason:
            return [self._rejection(event, reason)]
        session_id = self._session_for(event)
        initial_view = self._store.get_surface_view(event.device_id, event.surface_id)
        initial_rev = initial_view["view_rev"] if initial_view else 0
        # 能力协商（§12.5）：枢只宣告「枢可消费 ∩ 设备可消费」的产物集。
        # 设备无 page.view 时 artifact_request 被剔除，agent 返回超集产物
        # 将被 agent 侧拒为 capability_unavailable，枢降级为专用提示页；
        # 消费侧 _artifact_switch 仍保留双保险校验（防旧 agent 直发）。
        device = self._store.get_device(event.device_id)
        device_capabilities = (
            device["capabilities"] if device is not None else []
        )
        agent_capabilities = [
            product for product in DEFAULT_AGENT_CAPABILITIES
            if product not in PRODUCT_DEVICE_REQUIREMENTS
            or PRODUCT_DEVICE_REQUIREMENTS[product] in device_capabilities
        ]
        request = AgentRequest(
            session_id=session_id,
            run_id=uuid.uuid4().hex,
            device_id=event.device_id,
            text=event.text,
            # G1：向 agent 声明页面生成能力，模型可返回 artifact_request；
            # 是否真正生成页面由 agent 侧模型决定，枢只消费版本化制品引用
            allowed_tools=["page.render"],
            # 能力协商：枢宣告可消费的决策产物集合；决策超出该集合时被
            # agent 侧拒为 capability_unavailable
            agent_capabilities=agent_capabilities,
            # 设备能力白名单：生成侧据此选择页面形态（如无 webgl 不生成 3D）
            device_capabilities=device_capabilities,
        )
        start = time.monotonic()
        try:
            decision = await self._agent_client.decide(request)
            duration = time.monotonic() - start
            metrics.observe("xuanji_agent_decision_duration_seconds", duration)
            metrics.inc("xuanji_agent_decisions_total", status="success")
        except AgentUnavailable as exc:
            duration = time.monotonic() - start
            metrics.observe("xuanji_agent_decision_duration_seconds", duration)
            metrics.inc("xuanji_agent_decisions_total", status="error")
            # 结构化错误码：按 code 分类记录，降级 UI 与运维告警不再从
            # 异常文本猜原因。
            metrics.inc("xuanji_agent_error_total", reason=exc.code)
            if not self._result_current(event, connection_id, initial_rev):
                return [self._rejection(event, "superseded_result")]
            # Only the exception class name is logged: AgentUnavailable
            # messages may embed URLs or request fragments.
            logger.error(
                "agent decision failed with %s (code=%s); showing the error UI",
                type(exc).__name__, exc.code,
            )
            if (exc.code == "capability_unavailable"
                    and "artifact_request" not in agent_capabilities):
                # 设备不支持 PageView 制品页：模型生成了页面也上不了屏，
                # 降级为页面能力专用提示而不是笼统的服务错误。
                return [self._notice(event, session_id, PAGE_UNAVAILABLE_UI_TEXT)]
            return [self._notice(event, session_id, AGENT_ERROR_UI_TEXT)]
        if not self._result_current(event, connection_id, initial_rev):
            return [self._rejection(event, "superseded_result")]
        try:
            if decision.action_request is not None:
                # Display the refusal; never execute the requested action
                # and never touch anything beyond this surface switch.
                return [
                    self._notice(event, session_id, UNSUPPORTED_ACTION_UI_TEXT)
                ]
            if decision.artifact_request is not None:
                if "artifact_request" not in agent_capabilities:
                    # 消费侧双保险：未经协商的旧 agent 直接返回页面制品
                    # （本次请求未宣告 artifact_request）也降级为页面
                    # 能力提示，不上屏一个设备渲染不出来的制品页。
                    logger.warning(
                        "decision returned artifact_request without "
                        "negotiated capability; showing the page notice"
                    )
                    return [self._notice(event, session_id,
                                         PAGE_UNAVAILABLE_UI_TEXT)]
                return [
                    self._artifact_switch(event, session_id, decision)
                ]
            ui = self._with_fallback_marker(
                build_snapshot(decision.surface, decision.message), decision)
        except ValueError:
            logger.error(
                "agent decision produced an unrenderable UI with %s",
                type(decision.surface).__name__,
            )
            return [self._notice(event, session_id, AGENT_ERROR_UI_TEXT)]
        switch = self._surfaces.switch(
            event.device_id, event.surface_id,
            session_id,
            ui=ui,
            # input wake lights the screen: a switch triggered by device input
            # must not silently preserve a blanked surface's display="off"
            display="on",
            input_seq=event.input_seq,
            event_id=event.event_id,
        )
        return [switch]

    def _with_fallback_marker(
        self, ui: dict, decision: AgentDecision
    ) -> dict:
        """Tag a snapshot produced by an offline fallback.

        The marker lives in ``dataModel`` (plain data, no catalog impact) so
        mirror clients such as the demo viewer can tell the user the model
        was unavailable. Normal decisions pass through untouched.
        """
        if decision.fallback is None:
            return ui
        marker: dict[str, Any] = {"mode": decision.fallback, "run_id": decision.run_id}
        if decision.fallback_reason:
            marker["reason"] = decision.fallback_reason
        data_model = dict(ui.get("dataModel") or {})
        data_model[FALLBACK_DATA_KEY] = marker
        return {**ui, "dataModel": data_model}

    def _artifact_switch(
        self, event: InputEvent, session_id: str, decision: AgentDecision
    ) -> dict:
        """Resolve a versioned artifact and switch to the PageView page.

        制品完整性双重校验（存储重算 + 决策声明）；任一失败或未启用托管时
        返回固定提示页，不暴露内部细节。页面 URL 只携带引用语义，代码
        内容不经 Agent 契约传输。生成页自身承载标题与内容，模型的一句话
        摘要只保留在快照元数据里，不再叠加一条壳层 Text。
        """
        request = decision.artifact_request
        assert request is not None
        artifact = request.artifact
        if self._artifacts is None or self._artifact_base_url is None:
            return self._notice(event, session_id, PAGE_UNAVAILABLE_UI_TEXT)
        try:
            resolved = self._artifacts.resolve(
                artifact.artifact_id, artifact.version,
                expected_integrity=artifact.integrity,
            )
        except ValueError:
            logger.error(
                "artifact %s v%s could not be resolved",
                artifact.artifact_id, artifact.version,
            )
            return self._notice(event, session_id, PAGE_UNAVAILABLE_UI_TEXT)
        src = (
            f"{self._artifact_base_url}"
            f"{self._artifacts.url_path(resolved['artifact_id'], resolved['version'])}"
        )
        ui = self._with_fallback_marker(
            build_snapshot(
                {
                    "surfaceId": "main",
                    "catalogId": CATALOG_ID,
                    "components": [
                        {"id": "page", "component": {"type": "PageView", "src": src}},
                    ],
                    "dataModel": {},
                },
                decision.message,
            ),
            decision,
        )
        return self._surfaces.switch(
            event.device_id, event.surface_id,
            session_id,
            ui=ui,
            display="on",
            input_seq=event.input_seq,
            event_id=event.event_id,
        )

    def authorize_surface(self, connection_id: str, surface_id: str) -> str:
        binding = self._bindings.get(connection_id)
        if binding is None:
            raise ValueError("unregistered_connection")
        device = self._store.get_device(binding.device_id)
        if device is None or device["connection_id"] != connection_id:
            raise ValueError("superseded_connection")
        if surface_id not in self._store.list_surfaces(binding.device_id):
            raise ValueError("surface_mismatch")
        return binding.device_id

    def _result_current(self, event: InputEvent, connection_id: str, initial_rev: int) -> bool:
        try:
            self.authorize_surface(connection_id, event.surface_id)
        except ValueError:
            return False
        view = self._store.get_surface_view(event.device_id, event.surface_id)
        return (
            self._store.input_watermark(event.device_id, event.boot_id) == event.input_seq
            and (view["view_rev"] if view else 0) == initial_rev
            and self._store.current_session(event.device_id, event.surface_id) is not None
        )

    def set_pusher(
        self,
        push: Callable[[str, str, dict], Awaitable[bool]],
        *,
        on_activity: Callable[[str, str], None] | None = None,
    ) -> None:
        self._push = push
        self._delivery_activity = on_activity

    def _ensure_counter_host_src(self) -> str | None:
        """Publish (idempotently) the official A2UI SDK shared-counter host page."""
        if self._artifacts is None or self._artifact_base_url is None:
            return None
        if self._counter_host_src is not None:
            return self._counter_host_src
        renderer = self._artifacts.publish(
            a2ui.RENDERER_ARTIFACT_ID,
            a2ui.renderer_bytes().decode("utf-8"),
            content_type=a2ui.RENDERER_CONTENT_TYPE,
        )
        theme_id = a2ui_wire.DEFAULT_THEME_ID
        theme_ref = self._artifacts.publish(
            a2ui_theme.theme_artifact_id(theme_id),
            a2ui_theme.theme_bytes(theme_id).decode("utf-8"),
            content_type=a2ui_theme.THEME_CONTENT_TYPE,
        )
        html = a2ui_host.host_page_html(
            a2ui_host.renderer_import_url(renderer["version"]),
            probe_label="+1",
            card_max_width=480,
            theme_href=a2ui_theme.theme_artifact_ref(theme_id, theme_ref["version"]),
            initial_messages=a2ui_wire.counter_wire_messages(0),
        )
        page = self._artifacts.publish("shared-counter-host", html)
        self._counter_host_src = (
            f"{self._artifact_base_url}"
            f"{self._artifacts.url_path(page['artifact_id'], page['version'])}"
        )
        return self._counter_host_src

    def _counter_surface(self, value: int) -> dict:
        """Shared-counter surface: official A2UI SDK PageView when artifacts are enabled.

        Falls back to a bound ``TextPanel`` only in lightweight unit tests
        that instantiate ``Orchestrator`` without an ``ArtifactStore``.
        """
        src = self._ensure_counter_host_src()
        if src is not None:
            return build_snapshot(
                {
                    "surfaceId": "main",
                    "catalogId": CATALOG_ID,
                    "components": [
                        {"id": "page", "component": {"type": "PageView", "src": src}},
                    ],
                    "dataModel": {"counter": {"value": value}},
                },
                message=str(value),
            )
        return build_snapshot(
            {
                "surfaceId": "main",
                "catalogId": CATALOG_ID,
                "components": [
                    {
                        "id": "value",
                        "component": {
                            "type": "TextPanel",
                            "text": {"path": "$.dataModel.counter.value"},
                        },
                    },
                ],
                "dataModel": {"counter": {"value": value}},
            },
            message=str(value),
        )

    def _counter_views(self, state: dict) -> list[tuple[str, str, dict]]:
        """updateDataModel patches for every subscriber of this counter.

        A subscriber whose current view is not the counter surface (stale
        base revision or a foreign view) falls back to a full switch so a
        failed patch can never leave a device stuck on stale data.
        """
        deliveries = []
        for sub in self._store.counter_subscribers(state["key"]):
            view = self._store.get_surface_view(sub["device_id"], sub["surface_id"])
            patchable = (
                view is not None and view["ui"] is not None
                and isinstance(view["ui"].get("dataModel"), dict)
                and isinstance(view["ui"].get("dataModel").get("counter"), dict)
                and "value" in view["ui"]["dataModel"]["counter"]
            )
            try:
                if not patchable:
                    raise ValueError("view is not the counter surface")
                message = self._surfaces.patch(
                    sub["device_id"], sub["surface_id"], sub["session_id"],
                    ops=[{"type": "updateDataModel",
                          "values": {"/counter/value": state["value"]}}],
                    base_view_rev=view["view_rev"], display="on",
                )
            except ValueError:
                message = self._surfaces.switch(
                    sub["device_id"], sub["surface_id"], sub["session_id"],
                    ui=self._counter_surface(state["value"]), display="on",
                )
            deliveries.append((sub["device_id"], sub["surface_id"], message))
        return deliveries

    async def _deliver(self, deliveries: list[tuple[str, str, dict]]) -> None:
        # Domain and snapshots are already committed. Refresh every target
        # before awaiting sends so a slow peer cannot leave another one idle.
        if self._delivery_activity is not None:
            for device_id, surface_id, _ in deliveries:
                self._delivery_activity(device_id, surface_id)
        if self._push is not None:
            for device_id, surface_id, message in deliveries:
                await self._push(device_id, surface_id, message)

    async def ingest_counter(self, key: str) -> dict | None:
        """Ingest source tick: increment and deliver to live subscribers.

        page-data-feed Slice B ingest 的最小域路径：采集/模拟源经同一
        事务递增计数；有活跃订阅者时经既有 updateDataModel 路径下发，
        无订阅者只写库不推送（latest-wins 状态保留）。计数不存在时
        返回 ``None``（端点负责 404）。
        """
        with self._store.transaction():
            state = self._store.increment_counter(key)
            if state is None:
                return None
            deliveries = self._counter_views(state)
        await self._deliver(deliveries)
        return state

    async def subscribe_counter(self, key: str, device_id: str, surface_id: str, session_id: str) -> dict:
        with self._store.transaction():
            state = self._store.get_counter(key)
            if state is None:
                raise ValueError("counter not found")
            session = self._store.get_session(session_id)
            if session is None:
                self._store.create_session(device_id, session_id)
            elif session["status"] != "active":
                raise ValueError("session is not active")
            self._store.subscribe_counter(key, device_id, surface_id, session_id)
            deliveries = [
                (sub["device_id"], sub["surface_id"], self._surfaces.switch(
                    sub["device_id"], sub["surface_id"], sub["session_id"],
                    ui=self._counter_surface(state["value"]), display="on",
                ))
                for sub in self._store.counter_subscribers(state["key"])
            ]
        await self._deliver(deliveries)
        return {**state, "device_id": device_id, "surface_id": surface_id, "session_id": session_id}

    # -- internals -------------------------------------------------------------

    def _validate_source(
        self, event: InputEvent, connection_id: str
    ) -> dict | None:
        """Check connection ownership and input ordering before anything runs.

        A binding alone is not trust: when the same device re-registers on a
        newer connection, the Store's ``connection_id`` moves with it and any
        still-open older connection is superseded — its inputs are rejected
        so they can never overwrite the surface the live connection sees.
        """
        binding = self._bindings.get(connection_id)
        if binding is None:
            return self._rejection(event, "unregistered_connection")
        if binding.device_id != event.device_id or binding.boot_id != event.boot_id:
            return self._rejection(event, "device_mismatch")
        device = self._store.get_device(event.device_id)
        if device is None or device["boot_id"] != event.boot_id:
            return self._rejection(event, "device_mismatch")
        if device["connection_id"] != connection_id:
            return self._rejection(event, "superseded_connection")
        if event.surface_id not in self._store.list_surfaces(event.device_id):
            return self._rejection(event, "surface_mismatch")
        if event.session_id is not None:
            session = self._store.current_session(event.device_id, event.surface_id)
            if session is None or session["session_id"] != event.session_id:
                return self._rejection(event, "session_mismatch")
        watermark = self._store.input_watermark(event.device_id, event.boot_id)
        if event.input_seq <= watermark:
            return self._rejection(event, "stale_input_seq")
        return None

    @staticmethod
    def _rejection(event: InputEvent, reason: str) -> dict:
        return {
            "type": "input.rejected",
            "event_id": event.event_id,
            "reason": reason,
        }

    def _session_for(self, event: InputEvent) -> str:
        """Continue this surface's active session, never historical sessions."""
        current = self._store.current_session(event.device_id, event.surface_id)
        session_id = current["session_id"] if current else self._store.create_session(event.device_id)
        self._store.attach_session(session_id, event.device_id, event.surface_id)
        return session_id

    def _notice(self, event: InputEvent, session_id: str, text: str) -> dict:
        """Switch to a fixed deterministic notice UI (error / refusal)."""
        ui = build_snapshot(
            {
                "surfaceId": event.surface_id,
                "catalogId": CATALOG_ID,
                "components": [
                    {"id": "notice", "component": {"type": "TextPanel"}},
                ],
                "dataModel": {},
            },
            text,
        )
        return self._surfaces.switch(
            event.device_id, event.surface_id,
            session_id,
            ui=ui,
            display="on",
            input_seq=event.input_seq,
            event_id=event.event_id,
        )
