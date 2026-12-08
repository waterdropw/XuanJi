"""Isolated agent worker: a FastAPI app with exactly two endpoints.

The worker is deliberately capability-free — it offers no hardware, no
file system and no shell tools. All it can do is turn an ``AgentRequest``
into an ``AgentDecision`` (deterministically when no provider is
configured) and report that it is alive. Documentation routes are disabled
so the exposed surface is exactly ``GET /health`` and
``POST /v1/agent/decide``.

The app owns the runtime's provider lifecycle: its lifespan releases the
provider on shutdown — on the same event loop that served the requests,
so a live ``httpx`` connection pool is never closed from a foreign loop.
Both a clean stop and an in-app failure during serving run the same
cleanup path.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .agent_runtime import AgentRuntime, AgentUnavailable
from .contracts import AgentDecision, AgentRequest

logger = logging.getLogger(__name__)


def create_app(runtime: AgentRuntime | None = None) -> FastAPI:
    """Build the worker app around an ``AgentRuntime``.

    ``runtime=None`` installs the offline deterministic runtime so the
    worker is useful out of the box for local development and tests.
    """
    active_runtime = runtime if runtime is not None else AgentRuntime(provider=None)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            # normal stop and in-app failure share this path: the provider
            # is released on the serving loop, never a later one. A failed
            # release is logged by class name only (provider exceptions may
            # embed URLs or credentials) and never masks the original error.
            try:
                await active_runtime.aclose()
            except Exception as exc:
                logger.error(
                    "provider close failed with %s during shutdown",
                    type(exc).__name__,
                )

    app = FastAPI(
        title="xuanji-agent",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(AgentUnavailable)
    async def agent_unavailable(
        request: Request, exc: AgentUnavailable
    ) -> JSONResponse:
        # A configured provider that fails is reported as an explicit
        # service-unavailable answer, never disguised as a decision. The
        # structured ``agent_error`` code lets callers classify the
        # degradation without parsing ``detail``.
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc), "agent_error": exc.code},
        )

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/agent/decide", response_model=AgentDecision)
    async def decide(request: AgentRequest) -> AgentDecision:
        return await active_runtime.decide(request)

    return app


app = create_app()
