"""Wire-protocol and agent DTOs for the Shu vertical slice.

All later tasks pass data through these Pydantic models only. Field shapes
follow ``docs/session-surface-protocol.md``; the v0.1 messages in
``docs/ui-protocol.md`` are unchanged.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class DeviceHello(BaseModel):
    device_id: str = Field(min_length=1)
    boot_id: str = Field(min_length=1)
    role: Literal["control", "status", "media", "kiosk"]
    protocol_ver: int = Field(default=1, ge=1)
    location_ref: str | None = None
    location_rev: int = Field(default=0, ge=0)
    surfaces: list[str] = Field(min_length=1)
    input_sources: list[str] = []
    wake_sources: list[str] = []
    capabilities: list[str] = []
    # 设备侧重启后经重连上报的输入序号基线（session-surface-protocol
    # §12.1）：Shu 据此重置该 (device_id, boot_id) 的水位，避免重连后
    # 所有新输入都被误判为 stale
    last_input_seq: int = Field(default=0, ge=0)


class InputEvent(BaseModel):
    event_id: str
    input_seq: int = Field(ge=1)
    device_id: str
    boot_id: str
    surface_id: str = "main"
    session_id: str | None = None
    text: str = Field(min_length=1)


class AgentRequest(BaseModel):
    session_id: str
    run_id: str
    device_id: str
    text: str
    allowed_tools: list[str] = []
    ui_catalog: list[str] = ["TextPanel", "Column", "Text", "Button"]


class AgentDecision(BaseModel):
    session_id: str
    run_id: str
    message: str
    ui_intent: dict[str, Any]
    presentation_request: dict[str, Any] | None = None
    action_request: dict[str, Any] | None = None


class UiIntent(BaseModel):
    """Declarative UI description carried inside ``AgentDecision.ui_intent``."""

    component: str = Field(min_length=1)
    props: dict[str, Any] = {}
    children: list["UiIntent"] = []


class SurfaceSwitch(BaseModel):
    """Full-snapshot switch for the current surface of a device."""

    surface_id: str
    session_id: str
    view_rev: int = Field(ge=1)
    input_seq: int | None = Field(default=None, ge=1)
    event_id: str | None = None
    display: Literal["on", "off"] | None = None
    priority: str | None = None
    expires_at: str | None = None
    ui: dict[str, Any] | None = None


class SurfaceAck(BaseModel):
    """Device confirmation that a view_rev was actually rendered."""

    surface_id: str
    view_rev: int = Field(ge=1)
    applied_at: str | None = None


class Heartbeat(BaseModel):
    """v1 keepalive: seq echo only, never a timestamp (clock-domain rule).

    Devices ping while blanked so Shu can tell ``display_off + ready``
    from a half-open connection (session-surface-protocol §12.1 item 7).
    The reply echoes ``seq`` verbatim; no RTT is computed from it.
    """

    seq: int = Field(ge=0)
