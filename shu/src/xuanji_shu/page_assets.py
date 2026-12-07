"""Shared page-asset publishing helpers (engine ref + page artifact ids).

Both the model provider and the offline runtime publish the same locked
Three.js engine artifact and derive the same per-run page artifact id, so the
device sees one content-addressed engine and one deterministic page namespace.
"""

from __future__ import annotations

import re
from typing import Any

from .artifact_publisher import ArtifactPublishError, ArtifactPublisher
from .web_runtime import threejs


async def publish_engine_ref(publisher: ArtifactPublisher) -> dict[str, Any] | None:
    """Publish the vendored engine and return its generation-side reference.

    ``None`` means the engine artifact could not be published; callers degrade
    to text/free-form generation without raising ``AgentUnavailable``.
    """
    try:
        ref = await publisher.publish(
            threejs.ENGINE_ARTIFACT_ID,
            threejs.engine_bytes().decode("utf-8"),
            content_type=threejs.ENGINE_CONTENT_TYPE,
        )
    except ArtifactPublishError:
        return None
    return {
        "name": "three.js",
        "revision": threejs.ENGINE_REVISION,
        "import": f"../{ref['artifact_id']}/v{ref['version']}",
    }


def page_artifact_id(run_id: str) -> str:
    """Deterministic, publishable page artifact id for one model run."""
    safe = re.sub(r"[^a-z0-9-]", "", run_id.lower())[:32]
    return f"page-{safe or 'run'}"
