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
import uuid
from typing import Any, Protocol

from .agent_runtime import AgentUnavailable
from .contracts import AgentDecision, AgentRequest, DeviceHello, InputEvent
from .registry import DeviceRegistry
from .store import Store
from .surfaces import SurfaceManager
from .ui import build_snapshot

logger = logging.getLogger(__name__)

AGENT_ERROR_UI_TEXT = "服务暂时不可用，请稍后重试"
UNSUPPORTED_ACTION_UI_TEXT = "当前版本不支持该动作"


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
    ) -> None:
        self._store = store
        self._agent_client = agent_client
        self._registry = registry if registry is not None else DeviceRegistry(store)
        self._surfaces = surfaces if surfaces is not None else SurfaceManager(store)
        # connection_id -> the DeviceHello that connection presented
        self._bindings: dict[str, DeviceHello] = {}
        # (device_id, boot_id) -> highest input_seq accepted from that boot
        self._input_watermark: dict[tuple[str, str], int] = {}

    # -- registration and snapshots ------------------------------------------

    def register(self, hello: DeviceHello, connection_id: str) -> dict:
        """Persist the device, bind the connection, return ``device.ready``."""
        ready = self._registry.register(hello, connection_id)
        self._bindings[connection_id] = hello
        # 重连基线播种（session-surface-protocol §12.1）：设备上报重启前
        # 的 last_input_seq，Shu 重置该 (device_id, boot_id) 的水位，使
        # 重连后的输入从正确序号继续，而不是被误判 stale
        if hello.last_input_seq > 0:
            self._input_watermark[(hello.device_id, hello.boot_id)] = (
                hello.last_input_seq
            )
        return ready

    def unbind(self, connection_id: str) -> None:
        """Forget a closed connection; its inputs are no longer trusted."""
        self._bindings.pop(connection_id, None)

    def snapshot(self, surface_id: str) -> dict | None:
        """Current complete view, or ``None`` when never displayed."""
        return self._surfaces.resync(surface_id)

    def handle_ack(self, surface_id: str, view_rev: int) -> dict:
        """Answer ``surface.ack`` with ok or the revision mismatch."""
        if self._surfaces.ack(surface_id, view_rev):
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
        view = self._store.get_surface_view(surface_id)
        if view is not None:
            message["current_view_rev"] = view["view_rev"]
        return message

    # -- server-initiated power and delivery ---------------------------------

    def blank(
        self,
        surface_id: str,
        *,
        wake_mask: list[str] | None = None,
        reason: str | None = None,
    ) -> dict:
        """Server-side blank: power the surface down via ``SurfaceManager``."""
        return self._surfaces.blank(
            surface_id, wake_mask=wake_mask, reason=reason
        )

    def present(
        self,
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
        return self._surfaces.switch(
            surface_id,
            session_id,
            ui=ui,
            display=display,
            event_id=event_id,
            priority=priority,
            expires_at=expires_at,
        )

    # -- the input loop -------------------------------------------------------

    async def handle_input(
        self, event: InputEvent, *, connection_id: str | None = None
    ) -> list[dict]:
        """Turn one input event into surface messages, or one rejection."""
        rejection = self._validate_source(event, connection_id)
        if rejection is not None:
            return [rejection]
        # the watermark advances as soon as the event is accepted for
        # processing, so a retry or a slow duplicate can never re-run it
        self._input_watermark[(event.device_id, event.boot_id)] = event.input_seq

        session_id = self._session_for(event)
        request = AgentRequest(
            session_id=session_id,
            run_id=uuid.uuid4().hex,
            device_id=event.device_id,
            text=event.text,
        )
        try:
            decision = await self._agent_client.decide(request)
        except AgentUnavailable as exc:
            # Only the exception class name is logged: AgentUnavailable
            # messages may embed URLs or request fragments.
            logger.error(
                "agent decision failed with %s; showing the error UI",
                type(exc).__name__,
            )
            return [self._notice(event, session_id, AGENT_ERROR_UI_TEXT)]
        try:
            if decision.action_request is not None:
                # Display the refusal; never execute the requested action
                # and never touch anything beyond this surface switch.
                return [
                    self._notice(event, session_id, UNSUPPORTED_ACTION_UI_TEXT)
                ]
            ui = build_snapshot(decision.ui_intent, decision.message)
        except ValueError:
            logger.error(
                "agent decision produced an unrenderable UI with %s",
                type(decision.ui_intent).__name__,
            )
            return [self._notice(event, session_id, AGENT_ERROR_UI_TEXT)]
        switch = self._surfaces.switch(
            event.surface_id,
            session_id,
            ui=ui,
            # input wake lights the screen: a switch triggered by device input
            # must not silently preserve a blanked surface's display="off"
            display="on",
            input_seq=event.input_seq,
            event_id=event.event_id,
        )
        return [switch]

    # -- internals -------------------------------------------------------------

    def _validate_source(
        self, event: InputEvent, connection_id: str | None
    ) -> dict | None:
        """Check connection ownership and input ordering before anything runs.

        A binding alone is not trust: when the same device re-registers on a
        newer connection, the Store's ``connection_id`` moves with it and any
        still-open older connection is superseded — its inputs are rejected
        so they can never overwrite the surface the live connection sees.
        """
        if connection_id is not None:
            binding = self._bindings.get(connection_id)
            if binding is None:
                return self._rejection(event, "unregistered_connection")
            if (
                binding.device_id != event.device_id
                or binding.boot_id != event.boot_id
            ):
                return self._rejection(event, "device_mismatch")
        device = self._store.get_device(event.device_id)
        if device is None or device["boot_id"] != event.boot_id:
            return self._rejection(event, "device_mismatch")
        if connection_id is not None and device["connection_id"] != connection_id:
            return self._rejection(event, "superseded_connection")
        watermark = self._input_watermark.get(
            (event.device_id, event.boot_id), 0
        )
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
        """Reuse the session the device names, else the device's active one.

        An input without an explicit ``session_id`` continues the device's
        current session when one exists (creating it only on the first
        input), so consecutive inputs stay in one conversation and a
        restart picks the same session back up from the store instead of
        minting an unbounded stream of new sessions.
        """
        if event.session_id is not None:
            return self._store.create_session(event.device_id, event.session_id)
        active = self._store.get_active_session(event.device_id)
        if active is not None:
            return active["session_id"]
        return self._store.create_session(event.device_id)

    def _notice(self, event: InputEvent, session_id: str, text: str) -> dict:
        """Switch to a fixed deterministic notice UI (error / refusal)."""
        ui = build_snapshot({"component": "TextPanel"}, text)
        return self._surfaces.switch(
            event.surface_id,
            session_id,
            ui=ui,
            display="on",
            input_seq=event.input_seq,
            event_id=event.event_id,
        )
