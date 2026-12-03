"""HTTP client for the agent worker.

``AgentClient`` is what the Shu orchestrator calls instead of talking to a
model directly. Every way the worker can be unusable — transport failure,
timeout, non-200 status, a body that is not JSON, a body that fails
``AgentDecision`` validation, or a decision that belongs to a different
request — collapses into one exception type: ``AgentUnavailable``. Callers
therefore only ever need one degradation path.

The client owns a single ``httpx.AsyncClient`` for its whole lifetime so
connections are reused across ``decide`` calls. When a transport is
injected through the constructor, ownership transfers to the client: the
transport is not closed between calls and is released only by an explicit
``aclose()``.
"""

from __future__ import annotations

import httpx
from pydantic import ValidationError

from .agent_runtime import AgentUnavailable
from .contracts import AgentDecision, AgentRequest

# Must exceed the agent worker's provider budget (20s): the worker may
# legitimately spend up to the provider timeout waiting for the LLM, so a
# tighter client timeout would turn every real-model decision into a
# spurious "agent unavailable" while the worker is still working.
DEFAULT_TIMEOUT_SECONDS = 25.0


class AgentClient:
    """Calls ``POST /v1/agent/decide`` on the agent worker."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def decide(self, request: AgentRequest) -> AgentDecision:
        try:
            response = await self._client.post(
                f"{self._base_url}/v1/agent/decide",
                json=request.model_dump(),
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # ``InvalidURL`` is not an ``HTTPError`` subclass, but a
            # misconfigured base URL is the same degradation for the
            # caller: one explicit AgentUnavailable, never a raw httpx
            # exception escaping the boundary.
            raise AgentUnavailable(f"agent worker unreachable: {exc}") from exc
        if response.status_code != 200:
            raise AgentUnavailable(
                f"agent worker returned HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AgentUnavailable("agent worker returned invalid JSON") from exc
        try:
            decision = AgentDecision.model_validate(payload)
        except ValidationError as exc:
            raise AgentUnavailable(
                "agent decision failed AgentDecision validation"
            ) from exc
        if (
            decision.session_id != request.session_id
            or decision.run_id != request.run_id
        ):
            raise AgentUnavailable(
                "agent decision does not belong to the originating request"
            )
        return decision

    async def aclose(self) -> None:
        """Release the underlying connection pool and injected transport.

        This is the only place the transport is closed; ``decide`` never
        closes it, so one client can serve many requests.
        """
        await self._client.aclose()
