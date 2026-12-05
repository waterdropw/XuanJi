"""Agent decision runtime with an offline deterministic fallback.

``AgentRuntime`` runs inside the isolated agent worker process. With no
provider configured (``provider=None``) it answers every ``AgentRequest``
locally and deterministically — the same request always yields the same
``TextPanel`` decision, so the vertical slice is verifiable with no
network, no API key and no model.

When a provider *is* configured its decision is used as-is; if it fails,
the runtime does **not** disguise the failure as a deterministic answer —
it logs a safe diagnostic line and raises ``AgentUnavailable`` so the
caller (the Shu orchestrator) can show an error UI. Only the offline
configuration serves the deterministic fallback.

离线模式额外支持一个确定性的页面命令（G1 页面上屏验证）：输入命中
``demo_page.PAGE_COMMAND_KEYWORDS`` 时，运行时把内置 WebGL 演示页发布到
枢侧制品托管并在决策中回引 ``artifact_request`` —— 全链路（输入 → 决策
→ 制品 → PageView）无需任何模型凭据即可验证。发布失败降级为纯文本
决策：页面生成失败不是服务故障。
"""

from __future__ import annotations

import logging
from typing import Protocol

from .artifact_publisher import ArtifactPublishError, ArtifactPublisher
from .contracts import AgentDecision, AgentRequest, ArtifactRef, ArtifactRequest
from .demo_page import (
    DEMO_PAGE_ARTIFACT_ID,
    DEMO_PAGE_HTML,
    is_page_command,
)
from .ui import validate_ui_tree

logger = logging.getLogger(__name__)


class AgentUnavailable(Exception):
    """No usable agent decision could be obtained from the worker."""


class DecisionProvider(Protocol):
    """What Task 5 providers implement to plug into ``AgentRuntime``."""

    async def decide(self, request: AgentRequest) -> AgentDecision: ...


class AgentRuntime:
    """Turns an ``AgentRequest`` into an ``AgentDecision``.

    ``provider=None`` keeps the runtime fully offline and deterministic.
    """

    def __init__(
        self,
        provider: DecisionProvider | None = None,
        publisher: ArtifactPublisher | None = None,
    ) -> None:
        self._provider = provider
        # 制品发布通道（G1）：离线模式的页面命令用它把演示页发布到枢；
        # 配置了 provider 时模型草稿的发布由 provider 自己的通道负责
        self._publisher = publisher

    async def aclose(self) -> None:
        """Release the provider's resources on the loop that used them.

        Providers own a live ``httpx.AsyncClient`` whose connection pool is
        bound to the event loop it served requests on; closing must happen
        on that same loop (the app lifespan's shutdown), never from a
        freshly spun-up loop afterwards. Offline runtimes have nothing to
        release. A provider without ``aclose`` (test doubles) is fine.
        """
        aclose = getattr(self._provider, "aclose", None)
        if aclose is not None:
            await aclose()
        if self._publisher is not None:
            await self._publisher.aclose()

    async def decide(self, request: AgentRequest) -> AgentDecision:
        if self._provider is None:
            return await self._offline_decision(request)
        try:
            return await self._provider.decide(request)
        except Exception as exc:
            # Log only the provider class and exception class names:
            # provider exceptions and request bodies may embed API keys
            # or user text that must not reach the logs.
            logger.error(
                "agent provider %s failed with %s; refusing to answer "
                "with a deterministic fallback",
                type(self._provider).__name__,
                type(exc).__name__,
            )
            raise AgentUnavailable(
                "agent provider failed; no decision is available"
            ) from exc

    async def _offline_decision(self, request: AgentRequest) -> AgentDecision:
        """Deterministic offline answers; page commands publish an artifact."""
        if is_page_command(request.text):
            return await self._demo_page_decision(request)
        return fallback_decision(request)

    async def _demo_page_decision(self, request: AgentRequest) -> AgentDecision:
        """发布内置 WebGL 演示页并回引制品引用（确定性，无模型）。"""
        notice = fallback_decision(request)
        if self._publisher is None:
            logger.info("demo page dropped: no artifact publisher configured")
            return notice
        try:
            ref = await self._publisher.publish(DEMO_PAGE_ARTIFACT_ID, DEMO_PAGE_HTML)
        except ArtifactPublishError as exc:
            logger.error(
                "demo page publish failed (%s); answering with text",
                str(exc),
            )
            return notice
        return AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message="演示页面上屏成功（拖动旋转）",
            ui_intent=validate_ui_tree(
                {
                    "component": "TextPanel",
                    "props": {"text": "演示页面已生成"},
                    "children": [],
                }
            ),
            artifact_request=ArtifactRequest(artifact=ArtifactRef(**ref)),
        )


def fallback_decision(request: AgentRequest) -> AgentDecision:
    """Deterministic offline decision: echo the text into a ``TextPanel``."""
    ui_intent = validate_ui_tree(
        {
            "component": "TextPanel",
            "props": {"text": request.text},
            "children": [],
        }
    )
    return AgentDecision(
        session_id=request.session_id,
        run_id=request.run_id,
        message=request.text,
        ui_intent=ui_intent,
    )
