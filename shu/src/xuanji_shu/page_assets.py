"""Shared page-asset publishing helpers (engine ref + page artifact ids).

Both the model provider and the offline runtime publish the same locked
Three.js engine artifact and derive the same per-run page artifact id, so the
device sees one content-addressed engine and one deterministic page namespace.
"""

from __future__ import annotations

import re
from typing import Any

from .artifact_publisher import ArtifactPublishError, ArtifactPublisher
from .web_runtime import a2ui, threejs
from .web_runtime.a2ui import theme as a2ui_theme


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


async def publish_renderer_ref(publisher: ArtifactPublisher) -> dict[str, Any] | None:
    """Publish the vendored A2UI renderer and return its import reference.

    3D 场景页（Slice C 协议统一路线）在页面内动态 ``import()`` 锁定的官方
    渲染器制品（与 three.js 引擎制品同模式：独立版本化制品 + 相对版本
    URL）。``None`` 表示发布失败；调用方与引擎不可用同语义降级。
    """
    try:
        ref = await publisher.publish(
            a2ui.RENDERER_ARTIFACT_ID,
            a2ui.renderer_bytes().decode("utf-8"),
            content_type=a2ui.RENDERER_CONTENT_TYPE,
        )
    except ArtifactPublishError:
        return None
    return {
        "name": "a2ui-renderer",
        "import": f"../{ref['artifact_id']}/v{ref['version']}",
    }


async def publish_theme_ref(
    publisher: ArtifactPublisher, theme_id: str,
) -> dict[str, Any] | None:
    """Publish a vendored A2UI Design Token theme artifact and return its href."""
    try:
        ref = await publisher.publish(
            a2ui_theme.theme_artifact_id(theme_id),
            a2ui_theme.theme_bytes(theme_id).decode("utf-8"),
            content_type=a2ui_theme.THEME_CONTENT_TYPE,
        )
    except (ArtifactPublishError, ValueError):
        return None
    return {
        "name": theme_id,
        "href": a2ui_theme.theme_artifact_ref(theme_id, ref["version"]),
    }


def page_artifact_id(run_id: str) -> str:
    """Deterministic, publishable page artifact id for one model run."""
    safe = re.sub(r"[^a-z0-9-]", "", run_id.lower())[:32]
    return f"page-{safe or 'run'}"
