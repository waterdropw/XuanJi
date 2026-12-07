"""Append-only generation provenance log.

One JSON line per generation event records **how** a page artifact was
produced: profile pin, contract identity, model, prompt hash and the
resulting artifact reference. It never stores the user text or page
content — only hashes and artifact references.

Writing is best-effort: a provenance failure must never fail a decision.
The first write failure logs a warning; later failures stay silent so a
read-only deployment does not flood the log on every request.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def contract_record(
    template: dict[str, Any] | None, engine: dict[str, Any] | None,
) -> dict[str, Any]:
    """Content-free template/engine identity for a generation record."""
    schema = template.get("spec_schema") if template else None
    return {
        "template": (
            f"{template['name']}:{template['version']}"
            if template and "name" in template and "version" in template
            else None
        ),
        "template_schema_sha256": (
            hashlib.sha256(json.dumps(
                schema, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"),
            ).encode()).hexdigest()
            if schema is not None else None
        ),
        "engine": (
            {key: engine.get(key) for key in ("name", "revision", "import")}
            if engine else None
        ),
    }


class ProvenanceLog:
    """Append JSON-line records to ``path``; never raises on write."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._warned = False

    @property
    def path(self) -> Path:
        return self._path

    def record(self, event: dict[str, Any]) -> bool:
        """Append one record; return ``False`` when the write was dropped."""
        entry = {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            **event,
        }
        try:
            line = json.dumps(
                entry, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
            return True
        except (OSError, TypeError, ValueError) as exc:
            if not self._warned:
                logger.warning(
                    "provenance write failed (%s); generation continues",
                    type(exc).__name__,
                )
                self._warned = True
            return False
