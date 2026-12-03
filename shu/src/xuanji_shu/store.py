"""SQLite state store: the source of truth for devices and sessions.

A single ``sqlite3.Connection`` (``check_same_thread=False``) guarded by an
``RLock`` serves every call, so ``:memory:`` databases and FastAPI request
handlers running on the event loop's thread pool all observe the same state.
File-backed databases run in WAL mode with foreign keys enforced.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id     TEXT PRIMARY KEY,
    boot_id       TEXT NOT NULL,
    role          TEXT NOT NULL,
    location_ref  TEXT,
    location_rev  INTEGER NOT NULL DEFAULT 0,
    connection_id TEXT,
    boots_seen    INTEGER NOT NULL DEFAULT 1,
    last_seen     TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    device_id  TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS surfaces (
    device_id  TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    surface_id TEXT NOT NULL,
    PRIMARY KEY (device_id, surface_id)
);

CREATE TABLE IF NOT EXISTS events (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    kind    TEXT NOT NULL,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS surface_views (
    surface_id  TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    view_rev    INTEGER NOT NULL,
    display     TEXT NOT NULL,
    ui          TEXT,
    wake_mask   TEXT,
    reason      TEXT,
    expires_at  TEXT,
    updated_at  TEXT NOT NULL
);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    """Thread-safe, single-connection SQLite store."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            # WAL is a no-op for :memory: databases; it matters for files.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            # pre-expires_at databases: ALTER the column in (CREATE IF NOT
            # EXISTS alone never upgrades an existing table)
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(surface_views)")
            }
            if "expires_at" not in columns:
                self._conn.execute(
                    "ALTER TABLE surface_views ADD COLUMN expires_at TEXT"
                )
            self._conn.commit()

    @property
    def path(self) -> str:
        return self._path

    @property
    def journal_mode(self) -> str:
        with self._lock:
            return self._conn.execute("PRAGMA journal_mode").fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- devices ---------------------------------------------------------

    def upsert_device(
        self,
        *,
        device_id: str,
        boot_id: str,
        role: str,
        connection_id: str | None = None,
        location_ref: str | None = None,
        location_rev: int = 0,
        surfaces: Iterable[str] = (),
    ) -> None:
        """Insert or refresh a device; a repeated ``device_id`` never duplicates a row."""
        now = _utcnow()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (device_id, boot_id, role, location_ref,
                                     location_rev, connection_id, boots_seen,
                                     last_seen, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    boot_id       = excluded.boot_id,
                    role          = excluded.role,
                    location_ref  = excluded.location_ref,
                    location_rev  = excluded.location_rev,
                    connection_id = excluded.connection_id,
                    boots_seen    = devices.boots_seen
                                   + (excluded.boot_id != devices.boot_id),
                    last_seen     = excluded.last_seen
                """,
                (device_id, boot_id, role, location_ref, location_rev,
                 connection_id, now, now),
            )
            self._sync_surfaces(device_id, surfaces)
            self._record_event(
                "device.ready",
                {"device_id": device_id, "boot_id": boot_id,
                 "connection_id": connection_id},
            )
            self._conn.commit()

    def get_device(self, device_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
        return dict(row) if row else None

    def count_devices(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]

    def list_surfaces(self, device_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT surface_id FROM surfaces WHERE device_id = ? ORDER BY surface_id",
                (device_id,),
            ).fetchall()
        return [row["surface_id"] for row in rows]

    # -- sessions --------------------------------------------------------

    def create_session(self, device_id: str, session_id: str | None = None) -> str:
        """Create (or reactivate) a session and return its id.

        Sessions intentionally have no foreign key to ``devices``: a session
        outlives connections and may be created before the device registers.
        """
        session_id = session_id if session_id is not None else uuid.uuid4().hex
        now = _utcnow()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (session_id, device_id, status, created_at, updated_at)
                VALUES (?, ?, 'active', ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    device_id  = excluded.device_id,
                    status     = 'active',
                    updated_at = excluded.updated_at
                """,
                (session_id, device_id, now, now),
            )
            self._record_event(
                "session.created", {"session_id": session_id, "device_id": device_id}
            )
            self._conn.commit()
        return session_id

    def get_session(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_active_session(self, device_id: str) -> dict | None:
        """The device's most recently touched session that is still active.

        Ties on the ISO-8601 ``updated_at`` text are broken by ``rowid`` so
        the pick stays deterministic. With no active session the caller
        creates one.
        """
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM sessions
                WHERE device_id = ? AND status = 'active'
                ORDER BY updated_at DESC, rowid DESC
                LIMIT 1
                """,
                (device_id,),
            ).fetchone()
        return dict(row) if row else None

    def close_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET status = 'closed', updated_at = ? WHERE session_id = ?",
                (_utcnow(), session_id),
            )
            self._conn.commit()

    # -- surface views ---------------------------------------------------

    def save_surface_view(
        self,
        *,
        surface_id: str,
        session_id: str,
        display: str | None = None,
        ui: dict | None = None,
        wake_mask: Iterable[str] | None = None,
        reason: str | None = None,
        expires_at: str | None = None,
        base_view_rev: int | None = None,
        event_kind: str = "surface.view",
    ) -> dict:
        """Atomically bump ``view_rev`` and store the current full snapshot.

        The read-modify-write runs under the store lock and commits once, so a
        surface can never end up with a new snapshot stamped with a stale
        revision. ``base_view_rev`` provides optimistic concurrency for
        patches: when it no longer matches the stored revision the call
        raises ``ValueError`` instead of overwriting a newer view. ``display``
        left as ``None`` keeps the previous power state (default ``on``).

        ``surface_views`` is display state, keyed by ``surface_id`` alone for
        this single-device slice; it is deliberately separate from the
        device-capability ``surfaces`` table used by the registry.
        """
        now = _utcnow()
        mask = list(wake_mask) if wake_mask is not None else []
        with self._lock:
            row = self._conn.execute(
                "SELECT view_rev, display FROM surface_views WHERE surface_id = ?",
                (surface_id,),
            ).fetchone()
            current_rev = row["view_rev"] if row else 0
            if base_view_rev is not None and base_view_rev != current_rev:
                raise ValueError(
                    f"base_view_rev {base_view_rev} does not match current"
                    f" view_rev {current_rev} for surface {surface_id!r}"
                )
            effective_display = display if display is not None else (row["display"] if row else "on")
            self._conn.execute(
                """
                INSERT INTO surface_views (surface_id, session_id, view_rev,
                                           display, ui, wake_mask, reason,
                                           expires_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(surface_id) DO UPDATE SET
                    session_id = excluded.session_id,
                    view_rev   = excluded.view_rev,
                    display    = excluded.display,
                    ui         = excluded.ui,
                    wake_mask  = excluded.wake_mask,
                    reason     = excluded.reason,
                    expires_at = excluded.expires_at,
                    updated_at = excluded.updated_at
                """,
                (
                    surface_id,
                    session_id,
                    current_rev + 1,
                    effective_display,
                    json.dumps(ui) if ui is not None else None,
                    json.dumps(mask),
                    reason,
                    expires_at,
                    now,
                ),
            )
            self._record_event(
                event_kind,
                {
                    "surface_id": surface_id,
                    "session_id": session_id,
                    "view_rev": current_rev + 1,
                    "display": effective_display,
                },
            )
            self._conn.commit()
        view = self.get_surface_view(surface_id)
        assert view is not None  # just written under the same lock
        return view

    def get_surface_view(self, surface_id: str) -> dict | None:
        """Return the current view row with ``ui``/``wake_mask`` decoded."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM surface_views WHERE surface_id = ?", (surface_id,)
            ).fetchone()
        if row is None:
            return None
        view = dict(row)
        view["ui"] = json.loads(view["ui"]) if view["ui"] is not None else None
        view["wake_mask"] = json.loads(view["wake_mask"]) if view["wake_mask"] is not None else []
        return view

    # -- events ----------------------------------------------------------

    def _record_event(self, kind: str, payload: dict) -> None:
        self._conn.execute(
            "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
            (_utcnow(), kind, json.dumps(payload, sort_keys=True)),
        )

    def _sync_surfaces(self, device_id: str, surfaces: Iterable[str]) -> None:
        wanted = sorted(set(surfaces))
        current = self.list_surfaces(device_id)
        if current == wanted:
            return
        for stale in set(current) - set(wanted):
            self._conn.execute(
                "DELETE FROM surfaces WHERE device_id = ? AND surface_id = ?",
                (device_id, stale),
            )
        self._conn.executemany(
            "INSERT OR IGNORE INTO surfaces (device_id, surface_id) VALUES (?, ?)",
            [(device_id, surface_id) for surface_id in wanted],
        )
