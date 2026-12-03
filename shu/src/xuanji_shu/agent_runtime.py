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
"""

from __future__ import annotations

import logging
from typing import Protocol

from .contracts import AgentDecision, AgentRequest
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

    def __init__(self, provider: DecisionProvider | None = None) -> None:
        self._provider = provider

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

    async def decide(self, request: AgentRequest) -> AgentDecision:
        if self._provider is None:
            return fallback_decision(request)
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
