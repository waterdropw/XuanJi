"""Idle power policy: blank surfaces that stayed inactive too long.

``IdlePowerPolicy`` only remembers the most recent activity timestamp per
surface — no clocks of its own, no sleeps, no store writes. ``expire_idle``
is a pure function of an explicit ``now``: it blanks every surface whose
last activity is older than the idle timeout and that is not already blank,
which keeps the policy trivially testable with fabricated timestamps and
lets the app schedule it however it wants.

Blanking keeps the device's control connection untouched and preserves the
``network`` wake source, so the cloud can always push a new snapshot through
``present`` to light the screen back up.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .surfaces import SurfaceManager

DEFAULT_IDLE_SECONDS = 300
IDLE_WAKE_MASK = ["network"]
IDLE_REASON = "idle"


class IdlePowerPolicy:
    """Per-surface last-activity timestamps plus an explicit-time expirer."""

    def __init__(
        self, surfaces: SurfaceManager, *, idle_seconds: int = DEFAULT_IDLE_SECONDS
    ) -> None:
        self._surfaces = surfaces
        self._idle_seconds = idle_seconds
        self._last_activity: dict[tuple[str, str], datetime] = {}

    @property
    def idle_seconds(self) -> int:
        return self._idle_seconds

    def mark_activity(
        self, device_id: str, surface_id: str, now: datetime | None = None
    ) -> None:
        """Record that something just used the surface, restarting its timer.

        Device input, an explicit ``present`` and device registration all
        count as activity; a blank does not (it is the absence of it).
        """
        stamp = now if now is not None else datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        self._last_activity[(device_id, surface_id)] = stamp

    def register_surfaces(self, device_id: str, surface_ids: list[str]) -> None:
        """Drop timers for capabilities withdrawn by this device's hello."""
        supported = set(surface_ids)
        for target in list(self._last_activity):
            if target[0] == device_id and target[1] not in supported:
                del self._last_activity[target]

    def last_activity(self, device_id: str, surface_id: str) -> datetime | None:
        """The most recent activity stamp, or ``None`` if never active."""
        return self._last_activity.get((device_id, surface_id))

    def expire_idle(self, now: datetime) -> list[dict]:
        """Blank every timed-out surface that is not already blank.

        A surface registered but never displayed is blankable too (its
        display defaults to on), so a device is idle-blankable from the
        moment it registers. Already-blanked surfaces are skipped — the
        idempotent ``blank`` would change nothing, and repeated blank
        messages would only churn the wire. Returns the blank messages in
        the order the surfaces were marked active.
        """
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        blanks: list[dict] = []
        for (device_id, surface_id), last in self._last_activity.items():
            if (now - last).total_seconds() < self._idle_seconds:
                continue
            if self._surfaces.is_blank(device_id, surface_id):
                continue
            blanks.append(
                {"device_id": device_id, **self._surfaces.blank(
                    device_id, surface_id,
                    wake_mask=IDLE_WAKE_MASK,
                    reason=IDLE_REASON,
                )}
            )
        return blanks
