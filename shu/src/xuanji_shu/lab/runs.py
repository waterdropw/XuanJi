"""SQLite run history for the generation lab (local developer tool).

Stores what was asked, which profile/model produced it, the observed
outcome and artifact reference. API keys are never stored.

One connection guarded by a lock serves the FastAPI thread pool; the
database lives next to the lab artifact store and is a dev-only asset.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id                 TEXT PRIMARY KEY,
    created_at         TEXT NOT NULL,
    provider           TEXT NOT NULL,
    model              TEXT NOT NULL,
    prompt             TEXT NOT NULL,
    system_prompt      TEXT NOT NULL DEFAULT '',
    profile_ref        TEXT NOT NULL DEFAULT '',
    profile_id         TEXT,
    profile_version    INTEGER,
    profile_integrity  TEXT,
    prompt_override    INTEGER NOT NULL DEFAULT 0,
    outcome            TEXT NOT NULL DEFAULT 'unknown',
    page_kind          TEXT NOT NULL DEFAULT 'none',
    degrade_reason     TEXT,
    artifact_id        TEXT,
    artifact_version   INTEGER,
    artifact_integrity TEXT,
    latency_ms         INTEGER,
    message            TEXT,
    surface            TEXT,
    provenance         TEXT,
    error              TEXT
);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunStore:
    """Append-only lab run history backed by SQLite."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    @property
    def path(self) -> Path:
        return self._path

    def record(
        self,
        *,
        run_id: str | None = None,
        provider: str,
        model: str,
        prompt: str,
        system_prompt: str = "",
        profile_ref: str = "",
        profile_id: str | None = None,
        profile_version: int | None = None,
        profile_integrity: str | None = None,
        prompt_override: bool = False,
        outcome: str = "unknown",
        page_kind: str = "none",
        degrade_reason: str | None = None,
        artifact_id: str | None = None,
        artifact_version: int | None = None,
        artifact_integrity: str | None = None,
        latency_ms: int | None = None,
        message: str | None = None,
        surface: dict[str, Any] | None = None,
        provenance: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        run_id = run_id or uuid.uuid4().hex
        row = {
            "id": run_id,
            "created_at": _utcnow(),
            "provider": provider,
            "model": model,
            "prompt": prompt,
            "system_prompt": system_prompt,
            "profile_ref": profile_ref,
            "profile_id": profile_id,
            "profile_version": profile_version,
            "profile_integrity": profile_integrity,
            "prompt_override": 1 if prompt_override else 0,
            "outcome": outcome,
            "page_kind": page_kind,
            "degrade_reason": degrade_reason,
            "artifact_id": artifact_id,
            "artifact_version": artifact_version,
            "artifact_integrity": artifact_integrity,
            "latency_ms": latency_ms,
            "message": message,
            "surface": json.dumps(surface, ensure_ascii=False)
            if surface is not None else None,
            "provenance": json.dumps(provenance, ensure_ascii=False)
            if provenance is not None else None,
            "error": error,
        }
        columns = ", ".join(row)
        placeholders = ", ".join("?" for _ in row)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO runs ({columns}) VALUES ({placeholders})",
                tuple(row.values()),
            )
            self._conn.commit()
        return self.get(run_id)  # type: ignore[return-value]

    def list(self, limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_decode(row) for row in rows]

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _decode(row) if row is not None else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["prompt_override"] = bool(data["prompt_override"])
    for key in ("surface", "provenance"):
        if data.get(key) is not None:
            try:
                data[key] = json.loads(data[key])
            except ValueError:
                pass
    return data
