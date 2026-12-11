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
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id     TEXT PRIMARY KEY,
    boot_id       TEXT NOT NULL,
    role          TEXT NOT NULL,
    location_ref  TEXT,
    location_rev  INTEGER NOT NULL DEFAULT 0,
    connection_id TEXT,
    capabilities  TEXT NOT NULL DEFAULT '[]',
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
    device_id   TEXT NOT NULL,
    surface_id  TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    view_rev    INTEGER NOT NULL,
    display     TEXT NOT NULL,
    ui          TEXT,
    wake_mask   TEXT,
    reason      TEXT,
    expires_at  TEXT,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (device_id, surface_id)
);

CREATE TABLE IF NOT EXISTS session_surfaces (
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    device_id TEXT NOT NULL,
    surface_id TEXT NOT NULL,
    PRIMARY KEY (session_id, device_id, surface_id)
);
CREATE TABLE IF NOT EXISTS shared_counters (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0,
    state_rev INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS page_feeds (
    feed TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY (feed, field)
);
CREATE TABLE IF NOT EXISTS page_feed_seq (
    feed TEXT PRIMARY KEY,
    seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS counter_subscriptions (
    key TEXT NOT NULL REFERENCES shared_counters(key),
    device_id TEXT NOT NULL,
    surface_id TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    PRIMARY KEY (device_id, surface_id)
);
CREATE TABLE IF NOT EXISTS input_watermarks (
    device_id TEXT NOT NULL,
    boot_id TEXT NOT NULL,
    input_seq INTEGER NOT NULL,
    PRIMARY KEY (device_id, boot_id)
);
CREATE TABLE IF NOT EXISTS input_events (
    device_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    PRIMARY KEY (device_id, event_id)
);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


_JOURNAL_MODES = {"WAL", "DELETE", "TRUNCATE", "PERSIST"}


class Store:
    """Thread-safe, single-connection SQLite store."""

    def __init__(
        self, path: str | Path = ":memory:", *, journal_mode: str = "WAL",
    ) -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        self._transaction_depth = 0
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        mode = journal_mode.upper()
        if mode not in _JOURNAL_MODES:
            raise ValueError(f"unsupported journal_mode: {journal_mode!r}")
        with self._lock:
            # WAL is the production default (a no-op for :memory:). Harnesses
            # that read the file from a separate host/container boundary (the
            # dual-QEMU e2e driver) set DELETE: WAL's shared-memory index is
            # not coherent across Docker Desktop bind mounts, so readers could
            # keep seeing the last checkpointed snapshot after a commit.
            self._conn.execute(f"PRAGMA journal_mode={mode}")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            # pre-expires_at databases: ALTER the column in (CREATE IF NOT
            # EXISTS alone never upgrades an existing table)
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(surface_views)")
            }
            device_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(devices)")
            }
            with self.transaction():
                if "expires_at" not in columns:
                    self._conn.execute(
                        "ALTER TABLE surface_views ADD COLUMN expires_at TEXT"
                    )
                if "capabilities" not in device_columns:
                    # pre-capabilities databases: v1 设备能力协商新增列，
                    # 旧库存量设备按「未上报 = 全能力」兼容语义处理。
                    self._conn.execute(
                        "ALTER TABLE devices ADD COLUMN capabilities TEXT "
                        "NOT NULL DEFAULT '[]'"
                    )
                if "device_id" not in columns:
                    self._migrate_surface_views()
                # Old attachments were append-only. A persisted view is the
                # authority; ambiguous view-less histories are not guessed.
                self._conn.execute(
                    "DELETE FROM session_surfaces WHERE session_id NOT IN "
                    "(SELECT session_id FROM sessions WHERE status='active') "
                    "OR EXISTS (SELECT 1 FROM surface_views v WHERE "
                    "v.device_id=session_surfaces.device_id AND "
                    "v.surface_id=session_surfaces.surface_id AND "
                    "v.session_id<>session_surfaces.session_id)"
                )
                self._conn.execute(
                    "DELETE FROM session_surfaces WHERE (device_id, surface_id) IN "
                    "(SELECT device_id, surface_id FROM session_surfaces "
                    "GROUP BY device_id, surface_id HAVING COUNT(*)>1)"
                )
                self._conn.execute(
                    "INSERT OR IGNORE INTO session_surfaces "
                    "SELECT session_id, device_id, surface_id FROM surface_views "
                    "WHERE session_id IN (SELECT session_id FROM sessions WHERE status='active')"
                )
                self._conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS current_session_surface "
                    "ON session_surfaces(device_id, surface_id)"
                )
                self._conn.execute(
                    "DELETE FROM counter_subscriptions WHERE NOT EXISTS "
                    "(SELECT 1 FROM session_surfaces a WHERE "
                    "a.device_id=counter_subscriptions.device_id AND "
                    "a.surface_id=counter_subscriptions.surface_id AND "
                    "a.session_id=counter_subscriptions.session_id)"
                )

    def _migrate_surface_views(self) -> None:
        # Keep every legacy row verbatim in quarantine. Only a unique capability
        # owner corroborated by the session owner is safe to materialize.
        self._conn.execute("ALTER TABLE surface_views RENAME TO legacy_surface_views")
        self._conn.execute(
            "CREATE TABLE surface_views (device_id TEXT NOT NULL, "
            "surface_id TEXT NOT NULL, session_id TEXT NOT NULL, "
            "view_rev INTEGER NOT NULL, display TEXT NOT NULL, ui TEXT, "
            "wake_mask TEXT, reason TEXT, expires_at TEXT, updated_at TEXT NOT NULL, "
            "PRIMARY KEY (device_id, surface_id))"
        )
        self._conn.execute(
            "INSERT INTO surface_views "
            "SELECT s.device_id, v.surface_id, v.session_id, v.view_rev, "
            "v.display, v.ui, v.wake_mask, v.reason, v.expires_at, v.updated_at "
            "FROM legacy_surface_views v JOIN surfaces s USING(surface_id) "
            "JOIN sessions se ON se.session_id=v.session_id AND se.device_id=s.device_id "
            "WHERE (SELECT COUNT(*) FROM surfaces x WHERE x.surface_id=v.surface_id)=1"
        )

    @property
    def path(self) -> str:
        return self._path

    @property
    def journal_mode(self) -> str:
        with self._lock:
            return self._conn.execute("PRAGMA journal_mode").fetchone()[0]

    def wal_checkpoint(self, mode: str = "TRUNCATE") -> dict:
        """Run a WAL checkpoint and return statistics.

        ``mode`` is one of ``PASSIVE``, ``FULL``, ``RESTART`` or ``TRUNCATE``.
        Returns the checkpoint result row as a dict with keys ``busy``,
        ``log`` and ``checkpointed``.
        """
        valid = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
        mode = mode.upper()
        if mode not in valid:
            raise ValueError(f"invalid checkpoint mode: {mode!r}")
        with self._lock:
            row = self._conn.execute(
                f"PRAGMA wal_checkpoint({mode})"
            ).fetchone()
            return {
                "busy": row[0],
                "log": row[1],
                "checkpointed": row[2],
            }

    def vacuum(self) -> None:
        """Rebuild the database file to reclaim unused space.

        WAL mode allows VACUUM to run concurrently with readers, but it
        still requires an exclusive lock at the end. Callers should run
        this during low-activity periods.
        """
        with self._lock:
            self._conn.execute("VACUUM")

    def db_size_bytes(self) -> int:
        """Return the current database file size in bytes.

        For ``:memory:`` databases this returns 0.
        """
        if self._path == ":memory:":
            return 0
        try:
            return Path(self._path).stat().st_size
        except OSError:
            return 0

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
        capabilities: Iterable[str] | None = None,
    ) -> None:
        """Insert or refresh a device; a repeated ``device_id`` never duplicates a row.

        ``capabilities=None``（旧调用方/未上报）保持既有值不动；显式传列表
        （可为空列表）则整体覆盖——hello 是能力的唯一真源。
        """
        now = _utcnow()
        caps_json = (
            None if capabilities is None
            else json.dumps(sorted(set(capabilities)), separators=(",", ":"))
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (device_id, boot_id, role, location_ref,
                                     location_rev, connection_id, capabilities,
                                     boots_seen, last_seen, created_at)
                VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, '[]'), 1, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    boot_id       = excluded.boot_id,
                    role          = excluded.role,
                    location_ref  = excluded.location_ref,
                    location_rev  = excluded.location_rev,
                    connection_id = excluded.connection_id,
                    capabilities  = COALESCE(excluded.capabilities,
                                             devices.capabilities),
                    boots_seen    = devices.boots_seen
                                   + (excluded.boot_id != devices.boot_id),
                    last_seen     = excluded.last_seen
                """,
                (device_id, boot_id, role, location_ref, location_rev,
                 connection_id, caps_json, now, now),
            )
            self._sync_surfaces(device_id, surfaces)
            self._record_event(
                "device.ready",
                {"device_id": device_id, "boot_id": boot_id,
                 "connection_id": connection_id},
            )
            self._commit()

    def get_device(self, device_id: str) -> dict | None:
        device = self._get_device_row(device_id)
        if device is not None:
            device["capabilities"] = self._parse_capabilities(device["capabilities"])
        return device

    def list_devices(self) -> list[dict]:
        with self._lock:
            rows = [dict(row) for row in self._conn.execute(
                "SELECT * FROM devices ORDER BY device_id"
            )]
        for device in rows:
            device["capabilities"] = self._parse_capabilities(device["capabilities"])
        return rows

    @staticmethod
    def _parse_capabilities(raw: str | None) -> list[str]:
        """解析 capabilities JSON；损坏/缺失按未上报（空）处理。"""
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except ValueError:
            return []
        return value if isinstance(value, list) else []

    def _get_device_row(self, device_id: str) -> dict | None:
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
                    status     = 'active',
                    updated_at = excluded.updated_at
                """,
                (session_id, device_id, now, now),
            )
            self._record_event(
                "session.created", {"session_id": session_id, "device_id": device_id}
            )
            self._commit()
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
            self._conn.execute("DELETE FROM counter_subscriptions WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM session_surfaces WHERE session_id=?", (session_id,))
            self._commit()

    # -- surface views ---------------------------------------------------

    def save_surface_view(
        self,
        *,
        device_id: str,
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

        Display state is keyed by the explicit device/surface pair, separate
        from both capability registration and shared domain state.
        """
        now = _utcnow()
        mask = list(wake_mask) if wake_mask is not None else []
        with self._lock:
            row = self._conn.execute(
                "SELECT view_rev, display FROM surface_views WHERE device_id = ? AND surface_id = ?",
                (device_id, surface_id),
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
                INSERT INTO surface_views (device_id, surface_id, session_id, view_rev,
                                           display, ui, wake_mask, reason,
                                           expires_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, surface_id) DO UPDATE SET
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
                    device_id,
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
            if event_kind in {"surface.switch", "surface.patch"}:
                session = self.get_session(session_id)
                if session is not None and session["status"] == "active":
                    self.attach_session(session_id, device_id, surface_id, commit=False)
            self._record_event(
                event_kind,
                {
                    "device_id": device_id,
                    "surface_id": surface_id,
                    "session_id": session_id,
                    "view_rev": current_rev + 1,
                    "display": effective_display,
                },
            )
            self._commit()
            view = self.get_surface_view(device_id, surface_id)
        assert view is not None  # just written under the same lock
        return view

    def get_surface_view(self, device_id: str, surface_id: str) -> dict | None:
        """Return the current view row with ``ui``/``wake_mask`` decoded."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM surface_views WHERE device_id = ? AND surface_id = ?", (device_id, surface_id)
            ).fetchone()
        if row is None:
            return None
        view = dict(row)
        view["ui"] = json.loads(view["ui"]) if view["ui"] is not None else None
        view["wake_mask"] = json.loads(view["wake_mask"]) if view["wake_mask"] is not None else []
        return view

    def _commit(self) -> None:
        if self._transaction_depth == 0:
            self._conn.commit()

    @contextmanager
    def transaction(self):
        """Serialize domain changes and all derived snapshots in one commit."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            self._transaction_depth += 1
            try:
                yield
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._transaction_depth -= 1

    def surface_owners(self, surface_id: str) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute(
                "SELECT device_id FROM surfaces WHERE surface_id=?", (surface_id,)
            )]

    def attach_session(
        self, session_id: str, device_id: str, surface_id: str, *, commit: bool = True
    ) -> None:
        with self._lock:
            session = self.get_session(session_id)
            if session is None or session["status"] != "active":
                raise ValueError("session is not active")
            self._conn.execute(
                "DELETE FROM session_surfaces WHERE device_id=? AND surface_id=? AND session_id<>?",
                (device_id, surface_id, session_id),
            )
            self._conn.execute(
                "DELETE FROM counter_subscriptions WHERE device_id=? AND surface_id=? AND session_id<>?",
                (device_id, surface_id, session_id),
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO session_surfaces VALUES (?, ?, ?)",
                (session_id, device_id, surface_id),
            )
            if commit:
                self._commit()

    def session_attached(self, session_id: str, device_id: str, surface_id: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM session_surfaces WHERE session_id=? AND device_id=? AND surface_id=?",
                (session_id, device_id, surface_id),
            ).fetchone() is not None

    def current_session(self, device_id: str, surface_id: str) -> dict | None:
        """Resolve only this surface's active view or current attachment."""
        with self._lock:
            view = self.get_surface_view(device_id, surface_id)
            if view is not None:
                session = self.get_session(view["session_id"])
                if session is not None and session["status"] == "active":
                    return session
            row = self._conn.execute(
                "SELECT s.* FROM session_surfaces a JOIN sessions s USING(session_id) "
                "WHERE a.device_id=? AND a.surface_id=? AND s.status='active'",
                (device_id, surface_id),
            ).fetchone()
            return dict(row) if row else None

    def input_watermark(self, device_id: str, boot_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
                (device_id, boot_id),
            ).fetchone()
            return row[0] if row else 0

    def seed_input(self, device_id: str, boot_id: str, seq: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO input_watermarks VALUES (?, ?, ?) "
                "ON CONFLICT(device_id, boot_id) DO UPDATE SET input_seq=MAX(input_seq, excluded.input_seq)",
                (device_id, boot_id, seq),
            )
            self._commit()

    def accept_input(self, device_id: str, boot_id: str, event_id: str, seq: int) -> str | None:
        with self._lock:
            if seq <= self.input_watermark(device_id, boot_id):
                return "stale_input_seq"
            if self._conn.execute(
                "SELECT 1 FROM input_events WHERE device_id=? AND event_id=?",
                (device_id, event_id),
            ).fetchone():
                return "duplicate_event_id"
            self._conn.execute("INSERT INTO input_events VALUES (?, ?)", (device_id, event_id))
            self.seed_input(device_id, boot_id, seq)
            self._commit()
            return None

    def create_counter(self, key: str) -> dict:
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO shared_counters(key) VALUES (?)", (key,))
            self._commit()
            return self.get_counter(key)

    def get_counter(self, key: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM shared_counters WHERE key=?", (key,)).fetchone()
            return dict(row) if row else None

    def subscribe_counter(self, key: str, device_id: str, surface_id: str, session_id: str) -> None:
        with self._lock:
            self.attach_session(session_id, device_id, surface_id, commit=False)
            self._conn.execute(
                "INSERT INTO counter_subscriptions VALUES (?, ?, ?, ?) "
                "ON CONFLICT(device_id, surface_id) DO UPDATE SET key=excluded.key, session_id=excluded.session_id",
                (key, device_id, surface_id, session_id),
            )
            self._commit()

    def counter_subscription(self, device_id: str, surface_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT c.* FROM counter_subscriptions c "
                "JOIN session_surfaces a USING(session_id, device_id, surface_id) "
                "JOIN sessions s USING(session_id) "
                "WHERE c.device_id=? AND c.surface_id=? AND s.status='active'",
                (device_id, surface_id),
            ).fetchone()
            return dict(row) if row else None

    def counter_subscribers(self, key: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT c.* FROM counter_subscriptions c "
                "JOIN session_surfaces a USING(session_id, device_id, surface_id) "
                "JOIN sessions s USING(session_id) "
                "WHERE c.key=? AND s.status='active' ORDER BY c.device_id, c.surface_id", (key,)
            )]

    def increment_counter(self, key: str) -> dict:
        with self._lock:
            self._conn.execute(
                "UPDATE shared_counters SET value=value+1, state_rev=state_rev+1 WHERE key=?", (key,)
            )
            self._commit()
            return self.get_counter(key)

    # -- page feeds（page-data-feed v1：卡片绑定同源轮询）-----------------

    def ingest_page_feed(self, feed: str, values: dict[str, Any]) -> dict:
        """写入/刷新页数据 feed 的字段值，返回 {feed, seq, ts, values}。

        seq 是 feed 级单调递增号（页面据此去重）；值已 JSON 编码标量。
        同事务内批量字段共享同一 seq（latest-wins，无历史）。
        """
        ts = _utcnow()
        with self._lock:
            self._conn.execute(
                "INSERT INTO page_feed_seq(feed, seq) VALUES (?, 1) "
                "ON CONFLICT(feed) DO UPDATE SET seq = seq + 1", (feed,))
            seq = self._conn.execute(
                "SELECT seq FROM page_feed_seq WHERE feed=?", (feed,)
            ).fetchone()["seq"]
            for field, value in values.items():
                self._conn.execute(
                    "INSERT INTO page_feeds(feed, field, value, seq, ts) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(feed, field) DO UPDATE SET "
                    "value=excluded.value, seq=excluded.seq, ts=excluded.ts",
                    (feed, field, json.dumps(value, ensure_ascii=False), seq, ts))
            self._commit()
        return {"feed": feed, "seq": seq, "ts": ts, "values": dict(values)}

    def page_feed_known(self, feed: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM page_feed_seq WHERE feed=?", (feed,)).fetchone()
            return row is not None

    def page_feed_count(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) AS n FROM page_feed_seq").fetchone()["n"]

    def page_feed_latest(self, feeds: list[str]) -> dict[str, dict]:
        """按 feed 名聚合最新值：{feed: {seq, ts, values}}；未知名直接缺席。"""
        out: dict[str, dict] = {}
        with self._lock:
            for feed in feeds:
                rows = self._conn.execute(
                    "SELECT field, value, seq, ts FROM page_feeds WHERE feed=?", (feed,)
                ).fetchall()
                if not rows:
                    continue
                out[feed] = {
                    "seq": rows[0]["seq"], "ts": rows[0]["ts"],
                    "values": {r["field"]: json.loads(r["value"]) for r in rows},
                }
        return out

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
