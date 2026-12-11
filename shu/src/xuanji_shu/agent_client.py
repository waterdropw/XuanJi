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

import asyncio
import logging
import math
from collections.abc import Mapping

import httpx
from pydantic import ValidationError

from .agent_runtime import AgentUnavailable
from .contracts import AGENT_ERROR_CODES, AgentDecision, AgentRequest

# Must exceed the agent worker's provider budget (20s): the worker may
# legitimately spend up to the provider timeout waiting for the LLM, so a
# tighter client timeout would turn every real-model decision into a
# spurious "agent unavailable" while the worker is still working.
DEFAULT_TIMEOUT_SECONDS = 25.0

logger = logging.getLogger(__name__)


def resolved_agent_timeout(env: Mapping[str, str]) -> float:
    """Resolve startup deadlines without reading credentials or provider config.

    Explicit worker deadlines must outlive the model deadline. Directly
    constructed/injected clients retain their independent timeout contract.
    """
    def positive_timeout(name: str, default: float) -> float:
        raw = env.get(name)
        try:
            value = default if raw is None else float(raw)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"{name} must be finite and positive") from None
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
        return value

    model_timeout = positive_timeout("XUANJI_MODEL_TIMEOUT_S", 20.0)
    if "SHU_AGENT_TIMEOUT_S" in env:
        timeout = positive_timeout("SHU_AGENT_TIMEOUT_S", DEFAULT_TIMEOUT_SECONDS)
        if timeout <= model_timeout:
            raise ValueError("SHU_AGENT_TIMEOUT_S must exceed XUANJI_MODEL_TIMEOUT_S")
        return timeout
    return max(DEFAULT_TIMEOUT_SECONDS, model_timeout + 5.0)


class AgentClient:
    """Calls ``POST /v1/agent/decide`` on the agent worker."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if (
            isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0
        ):
            raise ValueError("agent timeout must be finite and positive")
        self._timeout = float(timeout)
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def decide(self, request: AgentRequest) -> AgentDecision:
        try:
            async with asyncio.timeout(self._timeout):
                response = await self._client.post(
                    f"{self._base_url}/v1/agent/decide",
                    json=request.model_dump(),
                )
        except TimeoutError as exc:
            logger.error("agent worker request timed out")
            raise AgentUnavailable(
                "agent worker request timed out", code="timeout"
            ) from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # ``InvalidURL`` is not an ``HTTPError`` subclass, but a
            # misconfigured base URL is the same degradation for the
            # caller: one explicit AgentUnavailable, never a raw httpx
            # exception escaping the boundary.
            logger.error("agent worker request failed with %s", type(exc).__name__)
            raise AgentUnavailable(
                "agent worker unreachable", code="unreachable"
            ) from exc
        if response.status_code != 200:
            if response.status_code in (429, 403):
                raise AgentUnavailable(
                    f"agent worker returned HTTP {response.status_code}",
                    code="model_quota",
                )
            # worker 的 503 body 带 agent_error（AgentUnavailable.code 原样
            # 透传）；未知/缺失码才归为 unreachable——错误码语义不再在
            # 客户端边界被抹平，枢侧按真实原因分类降级。
            code = None
            try:
                body = response.json()
                if isinstance(body, dict):
                    code = body.get("agent_error")
            except ValueError:
                pass
            raise AgentUnavailable(
                f"agent worker returned HTTP {response.status_code}",
                code=code if code in AGENT_ERROR_CODES else "unreachable",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AgentUnavailable(
                "agent worker returned invalid JSON", code="invalid_response"
            ) from exc
        try:
            decision = AgentDecision.model_validate(payload)
        except ValidationError as exc:
            raise AgentUnavailable(
                "agent decision failed AgentDecision validation",
                code="invalid_response",
            ) from exc
        if (
            decision.session_id != request.session_id
            or decision.run_id != request.run_id
        ):
            raise AgentUnavailable(
                "agent decision does not belong to the originating request",
                code="contract_mismatch",
            )
        return decision

    async def aclose(self) -> None:
        """Release the underlying connection pool and injected transport.

        This is the only place the transport is closed; ``decide`` never
        closes it, so one client can serve many requests.
        """
        await self._client.aclose()
