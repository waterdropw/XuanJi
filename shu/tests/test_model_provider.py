"""External model providers: Anthropic tool-use and OpenAI-compatible JSON.

All HTTP is served by ``httpx.MockTransport`` doubles defined in this file;
no test touches the network. The two tests named in the task brief come
first, the rest pin down the contract the brief requires: forced tool /
JSON-schema request shapes, DTO validation, request ownership, timeouts,
connection reuse, environment-only key discovery and log hygiene.
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from .helpers import make_request

from xuanji_shu.agent_runtime import AgentRuntime, AgentUnavailable
from xuanji_shu.model_provider import (
    AnthropicProvider,
    OpenAICompatibleProvider,
    provider_from_env,
)

DECISION_INPUT = {
    "session_id": "s1",
    "run_id": "r1",
    "message": "ok",
    "ui_intent": {"component": "TextPanel", "props": {"text": "ok"}},
}


def _decision_for(request: httpx.Request) -> dict:
    """A well-behaved model: echoes the envelope IDs of the request."""
    payload = json.loads(request.content)
    user_message = [m for m in payload["messages"] if m["role"] == "user"][-1]
    envelope = json.loads(user_message["content"])
    return {
        **DECISION_INPUT,
        "session_id": envelope["session_id"],
        "run_id": envelope["run_id"],
    }


def anthropic_mock(captured: list | None = None) -> httpx.MockTransport:
    """Serves one valid ``emit_decision`` tool_use block."""

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "emit_decision",
                        "input": _decision_for(request),
                    }
                ]
            },
        )

    return httpx.MockTransport(handler)


def bad_json_mock() -> httpx.MockTransport:
    """HTTP 200, OpenAI-shaped, but the message content is not JSON."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "not-json"}}]}
        )

    return httpx.MockTransport(handler)


def openai_mock(captured: list | None = None) -> httpx.MockTransport:
    """Serves one valid JSON decision string."""

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(_decision_for(request))}}
                ]
            },
        )

    return httpx.MockTransport(handler)


# --- Task brief Step 1 tests -------------------------------------------------


@pytest.mark.asyncio
async def test_anthropic_tool_use_becomes_decision():
    provider = AnthropicProvider(
        api_key="test", model="test-model", transport=anthropic_mock()
    )
    decision = await provider.decide(make_request("显示能耗"))
    assert decision.session_id == "s1"
    assert decision.action_request is None
    assert decision.run_id == "r1"
    assert decision.message == "ok"
    assert decision.ui_intent["component"] == "TextPanel"
    await provider.aclose()


@pytest.mark.asyncio
async def test_openai_compatible_rejects_invalid_json():
    provider = OpenAICompatibleProvider(
        api_key="test", model="test", transport=bad_json_mock()
    )
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


# --- Request shape: forced tool / JSON schema --------------------------------


@pytest.mark.asyncio
async def test_anthropic_forces_emit_decision_tool():
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test", model="test-model", transport=anthropic_mock(captured)
    )
    await provider.decide(make_request("显示能耗"))
    (request,) = captured
    assert request.url.path == "/v1/messages"
    assert request.method == "POST"
    assert request.headers["x-api-key"] == "test"
    # Official key path sends x-api-key only — never a dual auth header.
    assert "authorization" not in request.headers
    payload = json.loads(request.content)
    tools = payload["tools"]
    assert [tool["name"] for tool in tools] == ["emit_decision"]
    assert payload["tool_choice"] == {"type": "tool", "name": "emit_decision"}
    assert payload["model"] == "test-model"
    (user_message,) = payload["messages"]
    assert user_message["role"] == "user"
    assert json.loads(user_message["content"])["text"] == "显示能耗"
    await provider.aclose()


@pytest.mark.asyncio
async def test_openai_uses_json_schema_response_format():
    captured: list[httpx.Request] = []
    provider = OpenAICompatibleProvider(
        api_key="test",
        model="test",
        base_url="http://openai.test/v1",
        transport=openai_mock(captured),
    )
    await provider.decide(make_request("test"))
    (request,) = captured
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer test"
    payload = json.loads(request.content)
    assert payload["response_format"]["type"] == "json_schema"
    schema = payload["response_format"]["json_schema"]
    assert schema["name"] == "agent_decision"
    # Compatibility: strict mode requires recursively closed schemas
    # (additionalProperties: false on every nested object), which the
    # free-form ui_intent props tree the protocol mandates can never
    # satisfy — a strict request risks a real endpoint 400ing. So the
    # request is strict=False (schema only guides the model) and the
    # hard validation stays local: AgentDecision DTO + validate_ui_tree.
    assert schema["strict"] is False
    assert schema["schema"]["required"] == [
        "session_id",
        "run_id",
        "message",
        "ui_intent",
    ]
    assert schema["schema"]["additionalProperties"] is False
    assert payload["model"] == "test"
    await provider.aclose()


# --- Anthropic auth_token (gateway / Claude Code style) ----------------------


@pytest.mark.asyncio
async def test_anthropic_auth_token_sends_bearer_only():
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="test-token", model="test-model", transport=anthropic_mock(captured)
    )
    decision = await provider.decide(make_request("显示能耗"))
    assert decision.session_id == "s1"
    (request,) = captured
    assert request.headers["authorization"] == "Bearer test-token"
    # Bearer path must not also send x-api-key: dual auth headers are
    # how gateways reject requests.
    assert "x-api-key" not in request.headers
    await provider.aclose()


def test_anthropic_rejects_dual_and_missing_credentials():
    with pytest.raises(ValueError):
        AnthropicProvider(api_key="k", auth_token="t", model="m")
    with pytest.raises(ValueError):
        AnthropicProvider(model="m")


# --- Request body: thinking flag, ID envelope, pinned ui_intent schema ------


@pytest.mark.asyncio
async def test_anthropic_thinking_disabled_adds_flag():
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test",
        model="m",
        transport=anthropic_mock(captured),
        thinking_disabled=True,
    )
    await provider.decide(make_request("test"))
    payload = json.loads(captured[0].content)
    assert payload["thinking"] == {"type": "disabled"}
    await provider.aclose()


@pytest.mark.asyncio
async def test_anthropic_default_omits_thinking():
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(api_key="test", model="m", transport=anthropic_mock(captured))
    await provider.decide(make_request("test"))
    payload = json.loads(captured[0].content)
    assert "thinking" not in payload
    await provider.aclose()


def test_provider_from_env_parses_disable_thinking_flag(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "gw-token")
    monkeypatch.setenv("XUANJI_ANTHROPIC_DISABLE_THINKING", "true")
    provider = provider_from_env()
    assert isinstance(provider, AnthropicProvider)
    assert provider.thinking_disabled is True


def test_provider_from_env_disable_thinking_defaults_off(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "gw-token")
    monkeypatch.delenv("XUANJI_ANTHROPIC_DISABLE_THINKING", raising=False)
    provider = provider_from_env()
    assert isinstance(provider, AnthropicProvider)
    assert provider.thinking_disabled is False


def test_provider_from_env_rejects_bad_disable_thinking_value(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "gw-token")
    monkeypatch.setenv("XUANJI_ANTHROPIC_DISABLE_THINKING", "banana")
    with pytest.raises(ValueError):
        provider_from_env()


def _full_request() -> "AgentRequest":
    from xuanji_shu.contracts import AgentRequest

    return AgentRequest(
        session_id="sess-42",
        run_id="run-42",
        device_id="panel-1",
        text="显示能耗",
        allowed_tools=["calculator"],
        ui_catalog=["TextPanel", "Button"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda captured: AnthropicProvider(
            api_key="test", model="m", transport=anthropic_mock(captured)
        ),
        lambda captured: OpenAICompatibleProvider(
            api_key="test", model="m", transport=openai_mock(captured)
        ),
    ],
)
async def test_requests_carry_ids_the_model_can_see(provider_factory):
    # Real smoke found the model echoing session_1/run_1: the user
    # content must carry the actual IDs, not just the raw text.
    captured: list[httpx.Request] = []
    provider = provider_factory(captured)
    await provider.decide(_full_request())
    payload = json.loads(captured[0].content)
    user_message = [m for m in payload["messages"] if m["role"] == "user"][-1]
    envelope = json.loads(user_message["content"])
    assert envelope == {
        "session_id": "sess-42",
        "run_id": "run-42",
        "text": "显示能耗",
        "allowed_tools": ["calculator"],
        "ui_catalog": ["TextPanel", "Button"],
    }
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda captured: AnthropicProvider(
            api_key="test", model="m", transport=anthropic_mock(captured)
        ),
        lambda captured: OpenAICompatibleProvider(
            api_key="test", model="m", transport=openai_mock(captured)
        ),
    ],
)
async def test_requests_omit_empty_optionals(provider_factory):
    captured: list[httpx.Request] = []
    provider = provider_factory(captured)
    await provider.decide(make_request("你好"))
    payload = json.loads(captured[0].content)
    user_message = [m for m in payload["messages"] if m["role"] == "user"][-1]
    envelope = json.loads(user_message["content"])
    assert envelope == {
        "session_id": "s1",
        "run_id": "r1",
        "text": "你好",
        "ui_catalog": ["TextPanel", "Column", "Text", "Button"],
    }
    await provider.aclose()


@pytest.mark.asyncio
async def test_anthropic_ui_intent_schema_pins_structure():
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test", model="m", transport=anthropic_mock(captured)
    )
    await provider.decide(_full_request())
    payload = json.loads(captured[0].content)
    # The system prompt names the three required ui_intent fields and
    # the required field name is component, not a type alias.
    system = payload["system"]
    for word in ("component", "props", "children"):
        assert word in system
    schema = payload["tools"][0]["input_schema"]
    assert schema["properties"]["ui_intent"] == {"$ref": "#/$defs/ui_node"}
    node = schema["$defs"]["ui_node"]
    assert node["required"] == ["component", "props", "children"]
    assert node["properties"]["component"]["enum"] == ["TextPanel", "Button"]
    assert node["properties"]["children"]["items"] == {"$ref": "#/$defs/ui_node"}
    await provider.aclose()


# --- DTO validation and request ownership ------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda body: AnthropicProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "emit_decision",
                                "input": body,
                            }
                        ]
                    },
                )
            ),
        ),
        lambda body: OpenAICompatibleProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": json.dumps(body)}}]},
                )
            ),
        ),
    ],
)
async def test_providers_reject_foreign_decision(provider_factory):
    foreign = {**DECISION_INPUT, "session_id": "someone-else"}
    provider = provider_factory(foreign)
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda body: AnthropicProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "emit_decision",
                                "input": body,
                            }
                        ]
                    },
                )
            ),
        ),
        lambda body: OpenAICompatibleProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": json.dumps(body)}}]},
                )
            ),
        ),
    ],
)
async def test_providers_reject_invalid_dto(provider_factory):
    provider = provider_factory({"message": "missing required fields"})
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda body: AnthropicProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "emit_decision",
                                "input": body,
                            }
                        ]
                    },
                )
            ),
        ),
        lambda body: OpenAICompatibleProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": json.dumps(body)}}]},
                )
            ),
        ),
    ],
)
async def test_providers_reject_disallowed_component(provider_factory):
    malicious = {
        **DECISION_INPUT,
        "ui_intent": {"component": "RawHtml", "props": {"html": "<script>"}},
    }
    provider = provider_factory(malicious)
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda body: AnthropicProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={
                        "content": [
                            {
                                "type": "tool_use",
                                "name": "emit_decision",
                                "input": body,
                            }
                        ]
                    },
                )
            ),
        ),
        lambda body: OpenAICompatibleProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, body=body: httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": json.dumps(body)}}]},
                )
            ),
        ),
    ],
)
async def test_providers_reject_type_alias_for_component(provider_factory):
    # Real smoke: Kimi emitted {"type": "TextPanel", ...}. The protocol
    # field is component; a type alias is not accepted anywhere.
    aliased = {
        **DECISION_INPUT,
        "ui_intent": {"type": "TextPanel", "props": {"text": "ok"}},
    }
    provider = provider_factory(aliased)
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


@pytest.mark.asyncio
async def test_anthropic_rejects_response_without_tool_use():
    provider = AnthropicProvider(
        api_key="test",
        model="m",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"content": [{"type": "text", "text": "no tool call"}]}
            )
        ),
    )
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 429, 500, 503])
async def test_providers_reject_http_error_status(status):
    for provider in (
        AnthropicProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, status=status: httpx.Response(
                    status, json={"error": "boom"}
                )
            ),
        ),
        OpenAICompatibleProvider(
            api_key="test",
            model="m",
            transport=httpx.MockTransport(
                lambda request, status=status: httpx.Response(
                    status, json={"error": "boom"}
                )
            ),
        ),
    ):
        with pytest.raises(AgentUnavailable):
            await provider.decide(make_request("test"))
        await provider.aclose()


# --- Timeouts ----------------------------------------------------------------


class SlowTransport(httpx.AsyncBaseTransport):
    """Never answers within a short client timeout."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.5)
        return httpx.Response(200, json={})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda: AnthropicProvider(
            api_key="test", model="m", transport=SlowTransport(), timeout=0.05
        ),
        lambda: OpenAICompatibleProvider(
            api_key="test", model="m", transport=SlowTransport(), timeout=0.05
        ),
    ],
)
async def test_providers_apply_timeout(provider_factory):
    provider = provider_factory()
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("test"))
    await provider.aclose()


def test_default_timeout_is_20_seconds():
    assert AnthropicProvider.DEFAULT_TIMEOUT_SECONDS == 20.0
    assert OpenAICompatibleProvider.DEFAULT_TIMEOUT_SECONDS == 20.0


# --- Client lifecycle: reuse, explicit aclose -------------------------------


class CountingTransport(httpx.AsyncBaseTransport):
    """Serves valid decisions and tracks closes to prove reuse."""

    def __init__(self, openai: bool):
        self.openai = openai
        self.requests = 0
        self.closed = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.openai:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(DECISION_INPUT)}}]},
            )
        return httpx.Response(
            200, json={"content": [{"type": "tool_use", "name": "emit_decision", "input": DECISION_INPUT}]}
        )

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("openai", [False, True])
async def test_provider_reuses_transport_across_decides(openai):
    transport = CountingTransport(openai=openai)
    provider = (
        OpenAICompatibleProvider(api_key="test", model="m", transport=transport)
        if openai
        else AnthropicProvider(api_key="test", model="m", transport=transport)
    )
    first = await provider.decide(make_request("一"))
    second = await provider.decide(make_request("二"))
    assert (first.message, second.message) == ("ok", "ok")
    assert transport.requests == 2
    assert transport.closed is False
    await provider.aclose()
    assert transport.closed is True


@pytest.mark.asyncio
async def test_provider_aclose_is_idempotent():
    provider = AnthropicProvider(
        api_key="test", model="m", transport=anthropic_mock()
    )
    await provider.aclose()
    await provider.aclose()


# --- provider_from_env: keys come from the environment only -------------------


# Every credential variable the factory reads; cleared by the tests
# below so a developer's real Claude Code gateway configuration (e.g. a
# live ANTHROPIC_AUTH_TOKEN) can never leak into a test outcome.
_ALL_CREDENTIAL_VARS = (
    "XUANJI_ANTHROPIC_API_KEY",
    "ANTHROPIC_API_KEY",
    "XUANJI_ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_AUTH_TOKEN",
    "XUANJI_OPENAI_API_KEY",
    "OPENAI_API_KEY",
)


def test_provider_from_env_returns_none_without_keys(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    assert provider_from_env() is None


def test_provider_from_env_builds_anthropic_provider(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_API_KEY", "sk-ant-test")
    provider = provider_from_env()
    assert isinstance(provider, AnthropicProvider)
    assert provider.model == "claude-sonnet-4-5"
    assert provider.base_url == "https://api.anthropic.com"


def test_provider_from_env_builds_openai_provider(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XUANJI_OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("XUANJI_OPENAI_BASE_URL", "http://llama.local/v1")
    monkeypatch.setenv("XUANJI_OPENAI_MODEL", "qwen-test")
    provider = provider_from_env()
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.base_url == "http://llama.local/v1"
    assert provider.model == "qwen-test"


def test_provider_from_env_prefers_anthropic(monkeypatch):
    monkeypatch.setenv("XUANJI_ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("XUANJI_OPENAI_API_KEY", "sk-openai-test")
    assert isinstance(provider_from_env(), AnthropicProvider)


def test_provider_from_env_reads_standard_fallback_names(monkeypatch):
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-standard")
    assert isinstance(provider_from_env(), AnthropicProvider)


def test_provider_from_env_builds_anthropic_from_auth_token(monkeypatch):
    # Claude Code style gateway configuration: ANTHROPIC_AUTH_TOKEN with
    # no API key at all.
    for var in (
        "XUANJI_ANTHROPIC_API_KEY",
        "ANTHROPIC_API_KEY",
        "XUANJI_OPENAI_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "gw-token")
    monkeypatch.setenv("XUANJI_ANTHROPIC_MODEL", "gateway-model")
    monkeypatch.setenv("XUANJI_ANTHROPIC_BASE_URL", "http://gateway.local")
    provider = provider_from_env(transport=anthropic_mock())
    assert isinstance(provider, AnthropicProvider)
    assert provider.model == "gateway-model"
    assert provider.base_url == "http://gateway.local"


def test_provider_from_env_reads_standard_auth_token_name(monkeypatch):
    for var in (
        "XUANJI_ANTHROPIC_API_KEY",
        "XUANJI_ANTHROPIC_AUTH_TOKEN",
        "XUANJI_OPENAI_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "standard-gw-token")
    assert isinstance(provider_from_env(), AnthropicProvider)


@pytest.mark.asyncio
async def test_provider_from_env_auth_token_takes_precedence(monkeypatch):
    # Fake marker values only; nothing real is printed or asserted
    # against actual configuration. Proves the built provider actually
    # authenticates with the token, not the key.
    captured: list[httpx.Request] = []
    monkeypatch.setenv("XUANJI_ANTHROPIC_API_KEY", "marker-key")
    monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "marker-token")
    provider = provider_from_env(transport=anthropic_mock(captured))
    assert isinstance(provider, AnthropicProvider)
    await provider.decide(make_request("test"))
    (request,) = captured
    assert request.headers["authorization"] == "Bearer marker-token"
    assert "x-api-key" not in request.headers
    await provider.aclose()


# --- Log hygiene: no keys, no request text -----------------------------------


@pytest.mark.asyncio
async def test_provider_failure_logs_no_secrets(caplog):
    from .helpers import failing_transport

    secret_key = "sk-secret-123"
    secret_text = "秘密内容"
    provider = AnthropicProvider(
        api_key=secret_key, model="m", transport=failing_transport()
    )
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(AgentUnavailable):
            await provider.decide(make_request(secret_text))
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert secret_key not in joined
    assert secret_text not in joined


# --- Integration with the Task 4 runtime -------------------------------------


@pytest.mark.asyncio
async def test_runtime_returns_anthropic_provider_decision():
    runtime = AgentRuntime(
        provider=AnthropicProvider(
            api_key="test", model="test-model", transport=anthropic_mock()
        )
    )
    decision = await runtime.decide(make_request("显示能耗"))
    assert decision.message == "ok"
    assert decision.ui_intent["component"] == "TextPanel"
    assert decision.action_request is None
