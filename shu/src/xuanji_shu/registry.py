"""Device registration on top of the SQLite store."""

from __future__ import annotations

from xuanji_shu.contracts import DEVICE_CAPABILITIES, DeviceHello
from xuanji_shu.store import Store

UNASSIGNED_LOCATION = "unassigned"


class DeviceRegistry:
    """Registers devices from ``DeviceHello`` messages into the ``Store``.

    The registration is an UPSERT (session-surface-protocol §12.1):
    an existing device keeps its identity across boots, and the current
    connection supersedes the previous one. ``device.ready`` returns the
    trusted role, the (possibly still unassigned) location and the
    initial display policy so the device knows whether to expect a
    business session or the system page.
    """

    def __init__(self, store: Store) -> None:
        self._store = store

    def register(self, hello: DeviceHello, connection_id: str | None) -> dict:
        # 能力协商：未知词汇清洗丢弃（前向兼容）；未上报/空列表视为全能力
        # （旧设备不降级，session-surface-protocol §12.5 兼容规则）。
        if hello.capabilities:
            capabilities = [
                item for item in dict.fromkeys(hello.capabilities)
                if item in DEVICE_CAPABILITIES
            ]
        else:
            capabilities = list(DEVICE_CAPABILITIES)
        self._store.upsert_device(
            device_id=hello.device_id,
            boot_id=hello.boot_id,
            role=hello.role,
            connection_id=connection_id,
            location_ref=hello.location_ref,
            location_rev=hello.location_rev,
            surfaces=hello.surfaces,
            capabilities=capabilities,
        )
        ready = {
            "type": "device.ready",
            "device_id": hello.device_id,
            "boot_id": hello.boot_id,
            "connection_id": connection_id,
            # 授信上下文回执：角色按注册确认，位置缺失时显式标记
            # unassigned（设备仍可注册与显示系统页，但位置敏感动作
            # 由 Shu 拒绝——端侧不得猜测 "这里的灯"）
            "role": hello.role,
            "location_ref": hello.location_ref or UNASSIGNED_LOCATION,
            "protocol_ver": hello.protocol_ver,
        }
        policy = self._initial_display_policy(hello.device_id, hello.surfaces)
        if policy is not None:
            ready["display_policy"] = policy
        return ready

    def _initial_display_policy(self, device_id: str, surfaces: list[str]) -> str | None:
        """Current display state of the device's primary surface.

        ``None`` when the surface was never displayed: the device shows
        its preinstalled system page until the cloud decides otherwise.
        """
        for surface_id in surfaces:
            view = self._store.get_surface_view(device_id, surface_id)
            if view is not None:
                return view["display"]
        return None
