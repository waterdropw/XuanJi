"""Versioned surface display state: snapshots, patches, blank and acks.

``SurfaceManager`` is the only writer of the ``surface_views`` display state.
Every switch, patch or first blank bumps the surface ``view_rev`` and stores
the resulting complete snapshot inside one Store transaction, so a device can
always resync from the current full view instead of replaying patch history.
A repeated blank is the one idempotent operation: the surface is already off,
so it mints no new revision and triggers no screen transition.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from .contracts import SurfaceSwitch
from .store import Store
from .ui import MAX_PROP_CHARS, validate_surface
from .web_runtime.a2ui import PROTOCOL_VERSION as _A2UI_PROTOCOL_VERSION
from .web_runtime.a2ui import SDK_VERSIONS

# 与设备壳页 MAX_A2UI_PUSH_BYTES 同值：官方 A2UI wire 消息推送上限
# （官方 payload 21 组件 ≈ 15KB，留 8 倍余量）。壳侧独立校验，不信任枢。
MAX_A2UI_PUSH_BYTES = 131072


class SurfaceManager:
    """Owns per-surface ``view_rev`` and the current complete snapshot."""

    def __init__(self, store: Store) -> None:
        self._store = store
        # 最近一批已推送且校验通过的 page.a2ui（按 device+surface 键）。
        # 内存态：Cog 崩溃/页面重载后由壳页 PAGE_READY 触发同步重放；
        # 枢重启意味着会话本身已丢失，由 agent 重新裁决，无需持久化。
        self._page_a2ui: dict[tuple[str, str], dict[str, Any]] = {}

    def switch(
        self,
        device_id: str,
        surface_id: str,
        session_id: str,
        *,
        ui: dict[str, Any],
        display: str | None = None,
        input_seq: int | None = None,
        event_id: str | None = None,
        priority: str | None = None,
        expires_at: str | None = None,
    ) -> dict:
        """Atomically replace the surface with a fresh full snapshot.

        The whole message is validated (display literal, ``input_seq`` bound,
        catalog-conformant surface) *before* any database write, so a
        rejected switch never increments ``view_rev`` or leaves partial
        state behind.
        """
        snapshot = validate_surface(ui)
        candidate = SurfaceSwitch(
            surface_id=surface_id,
            session_id=session_id,
            view_rev=1,
            input_seq=input_seq,
            event_id=event_id,
            display=display,
            priority=priority,
            expires_at=expires_at,
            ui=snapshot,
        )
        view = self._store.save_surface_view(
            device_id=device_id,
            surface_id=surface_id,
            session_id=session_id,
            display=display,
            ui=snapshot,
            expires_at=expires_at,
            event_kind="surface.switch",
        )
        # 新视图/新会话使旧 a2ui 批失效（page_a2ui_sync 的 rev/session
        # 校验本就会拒绝，这里主动清理避免残留）。
        self._page_a2ui.pop((device_id, surface_id), None)
        message = candidate.model_copy(update={"view_rev": view["view_rev"]})
        wire = message.model_dump(exclude_none=True)
        wire["type"] = "surface.switch"
        return wire

    def patch(
        self,
        device_id: str,
        surface_id: str,
        session_id: str,
        *,
        ops: list[dict[str, Any]],
        base_view_rev: int,
        display: str | None = None,
    ) -> dict:
        """Apply incremental ops to the current snapshot and bump ``view_rev``.

        ``base_view_rev`` must match the current revision; otherwise the
        device is out of date and must ``resync`` instead. Per the A2UI
        adjudication the 2D update path is ``updateDataModel``: each op is
        ``{"type": "updateDataModel", "values": {"<json-pointer>": value}}`
        applied to the payload's ``dataModel`` (JSON Pointer, RFC 6901),
        re-rendering ``$.dataModel.*`` bindings on the device. Pointers must
        already exist — patches update, they never grow the model. All
        inputs are validated before any database write; the resulting
        payload is re-validated against the catalog as a whole.
        """
        current = self._store.get_surface_view(device_id, surface_id)
        if current is None:
            raise ValueError(f"surface {surface_id!r} has no current view to patch")
        if current["ui"] is None:
            raise ValueError(f"surface {surface_id!r} is blanked; resync first")
        _checked_display(display)
        new_ui = _apply_ops(current["ui"], ops)
        view = self._store.save_surface_view(
            device_id=device_id,
            surface_id=surface_id,
            session_id=session_id,
            display=display,
            ui=new_ui,
            expires_at=current.get("expires_at"),
            base_view_rev=base_view_rev,
            event_kind="surface.patch",
        )
        message = {
            "type": "surface.patch",
            "surface_id": surface_id,
            "session_id": session_id,
            "base_view_rev": base_view_rev,
            "view_rev": view["view_rev"],
            "ops": [dict(op) for op in ops],
        }
        if display is not None:
            message["display"] = display
        return message

    def blank(
        self,
        device_id: str,
        surface_id: str,
        *,
        wake_mask: list[str] | None = None,
        reason: str | None = None,
    ) -> dict:
        """Turn the display off, release the snapshot and keep wake sources.

        A surface that was never displayed can be blanked too: a device is
        idle-blankable from the moment it registers, so the first blank of an
        unknown surface creates its first (blank) version instead of failing.
        A repeated blank is idempotent — the surface is already off, so no new
        ``view_rev`` is minted and no screen transition is triggered; the
        stored ``wake_mask``/``reason`` of the original blank are returned.
        """
        previous = self._store.get_surface_view(device_id, surface_id)
        if previous is not None and previous["ui"] is None:
            return _blank_message(surface_id, previous)
        view = self._store.save_surface_view(
            device_id=device_id,
            surface_id=surface_id,
            session_id=(
                previous["session_id"] if previous is not None else uuid.uuid4().hex
            ),
            display="off",
            ui=None,
            wake_mask=wake_mask,
            reason=reason,
            event_kind="surface.blank",
        )
        # 灭屏即释放页面：a2ui 批随之失效。
        self._page_a2ui.pop((device_id, surface_id), None)
        return _blank_message(surface_id, view)

    def is_blank(self, device_id: str, surface_id: str) -> bool:
        """True when the surface holds no UI because it was blanked."""
        view = self._store.get_surface_view(device_id, surface_id)
        return view is not None and view["ui"] is None

    def ack(self, device_id: str, surface_id: str, view_rev: int) -> bool:
        """Accept an ack only when it matches the current ``view_rev``."""
        view = self._store.get_surface_view(device_id, surface_id)
        return view is not None and view["view_rev"] == view_rev

    def push_a2ui(
        self,
        device_id: str,
        surface_id: str,
        session_id: str,
        view_rev: int,
        messages: list[Any],
    ) -> dict:
        """Relay official A2UI wire messages to the live PageView page.

        SDK 直渲路径（完全兼容路线 P1）：管理面把官方 payload 的 A2UI
        消息（createSurface/updateComponents/updateDataModel）推给当前
        PageView 页面，经壳页 ``xuanji-page-a2ui`` 通道进官方 Message
        Processor。这是附加推送：不 bump ``view_rev``、不写 ``Store``、
        resync 不重放（页面丢失渲染状态时由调用方重推）。校验全部在
        推送前完成：当前视图必须存在且未灭屏，session/rev 必须匹配，
        载荷必须是非空 dict 列表且体积受限；catalog schema 校验由页面
        侧官方 MessageProcessor 负责，枢不重复实现、不降级适配。
        """
        view = self._store.get_surface_view(device_id, surface_id)
        if view is None or view["ui"] is None:
            raise ValueError(f"surface {surface_id!r} has no live PageView page")
        if view["display"] == "off":
            raise ValueError(f"surface {surface_id!r} is blanked; present first")
        if view["session_id"] != session_id or view["view_rev"] != view_rev:
            raise ValueError("a2ui push does not match the current view")
        if not isinstance(messages, list) or not messages \
                or not all(isinstance(m, dict) for m in messages):
            raise ValueError("messages must be a non-empty list of A2UI objects")
        size = len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode())
        if size > MAX_A2UI_PUSH_BYTES:
            raise ValueError(f"a2ui messages exceed {MAX_A2UI_PUSH_BYTES} bytes")
        message = {
            "type": "page.a2ui",
            "surface_id": surface_id,
            "session_id": session_id,
            "view_rev": view_rev,
            "messages": messages,
            "renderer": {"sdk": SDK_VERSIONS, "protocol": _A2UI_PROTOCOL_VERSION},
        }
        # 记忆最近一批：页面重载（Cog 崩溃重启、WebKit 进程重建）后
        # 壳页 PAGE_READY 触发 page_a2ui_sync 重放，SDK 直渲内容不丢。
        self._page_a2ui[(device_id, surface_id)] = message
        return message

    def page_a2ui_sync(self, device_id: str, surface_id: str) -> dict | None:
        """Return the last pushed page.a2ui if it still matches the live view.

        页面（重）加载后的重放请求入口：仅当存在已推送批次，且其
        session/view_rev 与当前视图完全一致、视图未灭屏时才返回。任何
        不匹配（新 present、patch、blank、过期）都返回 ``None``——重放
        永远不会把旧会话的内容投到新视图上。
        """
        stored = self._page_a2ui.get((device_id, surface_id))
        if stored is None:
            return None
        view = self._store.get_surface_view(device_id, surface_id)
        if view is None or view["ui"] is None or view["display"] == "off":
            return None
        if (view["session_id"] != stored["session_id"]
                or view["view_rev"] != stored["view_rev"]):
            return None
        return stored

    def resync(
        self, device_id: str, surface_id: str, *, now: datetime | None = None
    ) -> dict | None:
        """Return the current complete view; ``None`` if never displayed.

        A resync never bumps ``view_rev`` and never replays patches. As long
        as the surface holds a current UI snapshot, resync returns that full
        ``surface.switch`` — including views switched with ``display='off'``,
        so the snapshot is never lost to a power state. Only a blanked
        surface (UI released by ``blank``) returns ``surface.blank``.

        An expired snapshot is never replayed: the stored view carries the
        ``expires_at`` of the ``surface.switch`` that produced it, and once
        that instant has passed the surface is blanked instead — expired
        content must never light a screen, no matter how late the device
        reconnects (protocol §12.4 “过期放弃”). ``now`` defaults to the
        real clock and is injectable for tests.
        """
        view = self._store.get_surface_view(device_id, surface_id)
        if view is None:
            return None
        if view["ui"] is None:
            return _blank_message(surface_id, view)
        if _expired(view.get("expires_at"), now):
            return self.blank(device_id, surface_id, wake_mask=["network"], reason="expired")
        message = SurfaceSwitch(
            surface_id=surface_id,
            session_id=view["session_id"],
            view_rev=view["view_rev"],
            display=view["display"],
            expires_at=view.get("expires_at"),
            ui=view["ui"],
        )
        wire = message.model_dump(exclude_none=True)
        wire["type"] = "surface.switch"
        return wire


def _blank_message(surface_id: str, view: dict) -> dict:
    """Wire form of a blanked surface view, as stored in the ``Store``."""
    message: dict[str, Any] = {
        "type": "surface.blank",
        "surface_id": surface_id,
        "view_rev": view["view_rev"],
        "display": "off",
        "wake_mask": view["wake_mask"],
    }
    if view["reason"] is not None:
        message["reason"] = view["reason"]
    return message


def _checked_display(display: str | None) -> str | None:
    """Reject display values outside the ``on``/``off`` protocol literal."""
    if display is not None and display not in ("on", "off"):
        raise ValueError(f"display must be 'on' or 'off', got {display!r}")
    return display


def _expired(value: str | None, now: datetime | None) -> bool:
    """True when an ISO-8601 ``expires_at`` instant has passed.

    Naive timestamps are read as UTC (mirroring the management API's
    parser); absent or unparseable values never expire.
    """
    if value is None:
        return False
    try:
        deadline = datetime.fromisoformat(value)
    except ValueError:
        return False
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return deadline <= now


def _pointer_tokens(pointer: str) -> list[str]:
    """RFC 6901 JSON Pointer tokens; rejects the document pointer ``""``."""
    if pointer == "":
        raise ValueError("updateDataModel pointer must address a value inside dataModel")
    if not pointer.startswith("/"):
        raise ValueError(f"patch pointer must be a JSON Pointer: {pointer!r}")
    return [token.replace("~1", "/").replace("~0", "~")
            for token in pointer[1:].split("/")]


def _pointer_exists(document: Any, pointer: str) -> bool:
    current = document
    for token in _pointer_tokens(pointer):
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError):
                return False
        else:
            return False
    return True


def _set_pointer(document: dict, pointer: str, value: Any) -> None:
    tokens = _pointer_tokens(pointer)
    current = document
    for token in tokens[:-1]:
        current = current[token]
    current[tokens[-1]] = value


def _apply_ops(ui: dict, ops: list[dict[str, Any]]) -> dict:
    """Apply ``updateDataModel`` ops to the payload's ``dataModel``."""
    payload = copy.deepcopy(ui)
    model = payload.get("dataModel")
    if model is None:
        model = {}
    if not isinstance(model, dict):
        raise ValueError("current snapshot has no dataModel object to patch")
    for op in ops:
        if (not isinstance(op, dict)
                or op.get("type") != "updateDataModel"
                or set(op) - {"type", "values"}
                or not isinstance(op.get("values"), dict)):
            raise ValueError(f"unsupported patch op: {op!r}")
        for pointer, value in op["values"].items():
            if not isinstance(value, (str, int, float, bool, dict, list)):
                raise ValueError(f"patch value for {pointer!r} is not JSON")
            if isinstance(value, str) and len(value) > MAX_PROP_CHARS:
                raise ValueError(f"patch value for {pointer!r} exceeds the property limit")
            if not _pointer_exists(model, pointer):
                raise ValueError(
                    f"patch pointer {pointer!r} does not exist in the current dataModel"
                )
    # all-or-nothing: every op validated before the first mutation
    for op in ops:
        for pointer, value in op["values"].items():
            _set_pointer(model, pointer, value)
    payload["dataModel"] = model
    return validate_surface(payload)
