"""Agent worker: deterministic runtime, HTTP client degradation, and endpoints."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from .helpers import failing_transport, make_request

from xuanji_shu.agent_app import create_app
from xuanji_shu.agent_client import AgentClient
from xuanji_shu.agent_client import DEFAULT_TIMEOUT_SECONDS as client_default_timeout
from xuanji_shu.agent_runtime import AgentRuntime, AgentUnavailable, fallback_decision
from xuanji_shu.contracts import AgentDecision, AgentRequest
from xuanji_shu.ui import validate_ui_tree


@pytest.mark.asyncio
async def test_rule_runtime_returns_valid_decision():
    runtime = AgentRuntime(provider=None)
    decision = await runtime.decide(make_request("你好"))
    assert decision.ui_intent["component"] == "TextPanel"
    assert "你好" in decision.message


@pytest.mark.asyncio
async def test_agent_client_rejects_non_200():
    client = AgentClient("http://agent", transport=failing_transport())
    with pytest.raises(AgentUnavailable):
        await client.decide(make_request("test"))


@pytest.mark.asyncio
async def test_fallback_decision_is_deterministic_and_whitelisted():
    runtime = AgentRuntime(provider=None)
    request = make_request("你好")
    first = await runtime.decide(request)
    second = await runtime.decide(make_request("你好"))
    assert first == second
    assert first.session_id == request.session_id
    assert first.run_id == request.run_id
    assert first.message == "你好"
    # The offline decision must survive the same whitelist as any other.
    validate_ui_tree(first.ui_intent)
    assert first.ui_intent["props"]["text"] == "你好"


class StubProvider:
    """Minimal provider double: Task 5 providers implement the same call."""

    def __init__(self, decision=None, error=None):
        self._decision = decision
        self._error = error

    async def decide(self, request):
        if self._error is not None:
            raise self._error
        return self._decision


@pytest.mark.asyncio
async def test_runtime_returns_provider_decision():
    decision = AgentDecision(
        session_id="s1",
        run_id="r1",
        message="来自模型",
        ui_intent={"component": "Text", "props": {"text": "来自模型"}},
    )
    runtime = AgentRuntime(provider=StubProvider(decision=decision))
    assert await runtime.decide(make_request("显示能耗")) == decision


@pytest.mark.asyncio
async def test_runtime_raises_agent_unavailable_when_provider_fails():
    runtime = AgentRuntime(provider=StubProvider(error=AgentUnavailable("upstream down")))
    with pytest.raises(AgentUnavailable):
        await runtime.decide(make_request("你好"))


@pytest.mark.asyncio
async def test_provider_failure_is_logged_safely(caplog):
    # The provider error carries the request text and a fake API key; the
    # runtime log must expose neither.
    secret_text = make_request("秘密内容").text
    provider = StubProvider(
        error=RuntimeError(f"boom sk-secret-123 after reading {secret_text}")
    )
    runtime = AgentRuntime(provider=provider)
    with caplog.at_level(logging.ERROR, logger="xuanji_shu.agent_runtime"):
        with pytest.raises(AgentUnavailable):
            await runtime.decide(make_request("秘密内容"))
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "provider" in joined  # something diagnosable was logged
    assert secret_text not in joined
    assert "sk-secret-123" not in joined


class ReuseTransport(httpx.AsyncBaseTransport):
    """Serves valid decisions and tracks closes to prove reuse."""

    def __init__(self):
        self.requests = 0
        self.closed = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        payload = AgentRequest.model_validate_json(request.content)
        body = fallback_decision(payload).model_dump()
        return httpx.Response(200, json=body)

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_client_reuses_connection_across_decides():
    transport = ReuseTransport()
    client = AgentClient("http://agent", transport=transport)
    first = await client.decide(make_request("一"))
    second = await client.decide(make_request("二"))
    assert (first.message, second.message) == ("一", "二")
    assert transport.requests == 2
    assert transport.closed is False


@pytest.mark.asyncio
async def test_client_aclose_closes_transport_only_when_explicit():
    transport = ReuseTransport()
    client = AgentClient("http://agent", transport=transport)
    await client.decide(make_request("一"))
    assert transport.closed is False
    await client.aclose()
    assert transport.closed is True


def _status_transport(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda request: httpx.Response(status, json={"error": "boom"})
    )


@pytest.mark.asyncio
async def test_agent_client_rejects_http_error_status():
    for status in (500, 503, 404):
        client = AgentClient("http://agent", transport=_status_transport(status))
        with pytest.raises(AgentUnavailable):
            await client.decide(make_request("test"))


@pytest.mark.asyncio
async def test_agent_client_rejects_invalid_dto():
    broken_bodies = [
        "not-json",
        {"message": "missing required fields"},
    ]
    for body in broken_bodies:
        transport = httpx.MockTransport(
            lambda request, body=body: httpx.Response(200, text=body)
            if isinstance(body, str)
            else httpx.Response(200, json=body)
        )
        client = AgentClient("http://agent", transport=transport)
        with pytest.raises(AgentUnavailable):
            await client.decide(make_request("test"))


@pytest.mark.asyncio
async def test_agent_client_rejects_foreign_decision():
    foreign = AgentDecision(
        session_id="someone-else",
        run_id="someone-else",
        message="ok",
        ui_intent={"component": "TextPanel"},
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=foreign.model_dump())
    )
    client = AgentClient("http://agent", transport=transport)
    with pytest.raises(AgentUnavailable):
        await client.decide(make_request("test"))


class SlowTransport(httpx.AsyncBaseTransport):
    """Never answers within the client's internal timeout."""

    async def handle_async_request(self, request):
        await asyncio.sleep(5.0)
        return httpx.Response(200, json={})


@pytest.mark.asyncio
async def test_agent_client_times_out():
    client = AgentClient("http://agent", transport=SlowTransport(), timeout=0.1)
    with pytest.raises(AgentUnavailable):
        await client.decide(make_request("test"))


def test_client_default_timeout_exceeds_provider_budget():
    """The Shu-side client must never time out before the worker's LLM does.

    Regression guard: a 2.0s client default vs the provider's 20s budget
    turned every real-model decision slower than 2s into a spurious
    "agent unavailable" error UI.
    """
    from xuanji_shu.model_provider import DEFAULT_TIMEOUT_SECONDS as provider_s

    assert client_default_timeout > provider_s


def test_worker_exposes_only_health_and_decide():
    worker = create_app()
    api_paths = {
        route.path
        for route in worker.routes
        if getattr(route, "methods", None)
    }
    assert api_paths == {"/health", "/v1/agent/decide"}


def test_worker_health():
    with TestClient(create_app()) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_worker_decide_endpoint():
    request = make_request("你好")
    with TestClient(create_app()) as client:
        response = client.post("/v1/agent/decide", json=request.model_dump())
    assert response.status_code == 200
    decision = AgentDecision.model_validate(response.json())
    assert decision.session_id == request.session_id
    assert decision.run_id == request.run_id
    assert decision.ui_intent["component"] == "TextPanel"
    validate_ui_tree(decision.ui_intent)


@pytest.mark.asyncio
async def test_worker_decide_reports_503_when_provider_fails():
    runtime = AgentRuntime(provider=StubProvider(error=RuntimeError("boom")))
    worker = create_app(runtime=runtime)
    agent_client = AgentClient(
        "http://agent", transport=httpx.ASGITransport(app=worker)
    )
    with pytest.raises(AgentUnavailable):
        await agent_client.decide(make_request("你好"))


@pytest.mark.asyncio
async def test_client_roundtrip_against_worker():
    worker = create_app()
    client = AgentClient("http://agent", transport=httpx.ASGITransport(app=worker))
    decision = await client.decide(make_request("你好"))
    assert decision.ui_intent["component"] == "TextPanel"
    assert "你好" in decision.message


@pytest.mark.asyncio
async def test_agent_client_maps_invalid_url_to_unavailable():
    """A malformed base URL degrades like any other unreachable worker.

    ``httpx.InvalidURL`` is not an ``httpx.HTTPError`` subclass, but it is
    raised while building the very request ``decide`` sends — the caller
    must still see exactly one ``AgentUnavailable``, never a raw httpx
    exception crossing the boundary.
    """
    client = AgentClient("http://example.com:notaport")  # unparseable port
    with pytest.raises(AgentUnavailable):
        await client.decide(make_request("test"))


# -- provider lifecycle lives in the worker app lifespan -----------------------


class ClosableProvider(StubProvider):
    """Provider double that records when its resources were released."""

    def __init__(self):
        super().__init__()
        self.closed = False

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_worker_lifespan_closes_provider_on_shutdown():
    provider = ClosableProvider()
    worker = create_app(runtime=AgentRuntime(provider=provider))
    async with worker.router.lifespan_context(worker):
        assert provider.closed is False
    assert provider.closed is True


@pytest.mark.asyncio
async def test_worker_lifespan_closes_provider_when_serving_fails():
    provider = ClosableProvider()
    worker = create_app(runtime=AgentRuntime(provider=provider))
    with pytest.raises(RuntimeError):
        async with worker.router.lifespan_context(worker):
            # a failure mid-serving must run the same cleanup path before
            # the error escapes the app
            raise RuntimeError("boom while serving")
    assert provider.closed is True


@pytest.mark.asyncio
async def test_worker_lifespan_survives_a_failing_provider_close(caplog):
    async def broken_aclose():
        raise RuntimeError("pool already gone")

    provider = StubProvider()
    provider.aclose = broken_aclose
    worker = create_app(runtime=AgentRuntime(provider=provider))
    with caplog.at_level(logging.ERROR, logger="xuanji_shu.agent_app"):
        async with worker.router.lifespan_context(worker):
            pass
    # the close failure was logged by class name and did not break shutdown
    assert any("RuntimeError" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_offline_runtime_aclose_is_a_noop():
    await AgentRuntime(provider=None).aclose()  # must not raise
