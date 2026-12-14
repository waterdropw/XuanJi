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
from xuanji_shu.contracts import AgentRequest
from xuanji_shu.model_provider import (
    AnthropicProvider,
    OpenAICompatibleProvider,
    provider_from_env,
)

@pytest.fixture(autouse=True)
def isolated_model_environment(monkeypatch):
    # Only synthetic credentials/Genesis files set by individual tests are used.
    for name in (
        *_ALL_CREDENTIAL_VARS, "XUANJI_MODEL_TIMEOUT_S",
        "XUANJI_MODEL_MAX_TOKENS", "XUANJI_MODEL_MAX_CONCURRENCY",
        "XUANJI_ANTHROPIC_DISABLE_THINKING", "XUANJI_ANTHROPIC_MODEL",
        "XUANJI_ANTHROPIC_BASE_URL", "XUANJI_OPENAI_MODEL",
        "XUANJI_OPENAI_BASE_URL", "XUANJI_GENESIS_PROFILE",
        "XUANJI_GEN_PROFILE",
    ):
        monkeypatch.delenv(name, raising=False)
    # 测试默认不落盘 provenance；需要验证日志的用例显式传入路径。
    monkeypatch.setenv("XUANJI_PROVENANCE_LOG", "")


def _surface_payload() -> dict:
    """A minimal, catalog-valid A2UI v1.0 surface for decision fixtures."""
    return {
        "surfaceId": "main",
        "catalogId": "xuanji/display@1",
        "components": [
            {"id": "notice", "component": {"type": "TextPanel", "text": "ok"}},
        ],
        "dataModel": {},
    }


DECISION_INPUT = {
    "session_id": "s1",
    "run_id": "r1",
    "message": "ok",
    "surface": _surface_payload(),
}


def _decision_for(request: httpx.Request) -> dict:
    """A well-behaved model: echoes the envelope IDs of the request."""
    payload = json.loads(request.content)
    # 纠正重试后最后一条 user 消息是纯文本纠正指令；envelope 取最近一条
    # 能解析出 session_id 的 user 消息（模拟真实模型读上下文取任务）。
    for message in reversed([m for m in payload["messages"] if m["role"] == "user"]):
        try:
            envelope = json.loads(message["content"])
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(envelope, dict) and "session_id" in envelope:
            return {
                **DECISION_INPUT,
                "session_id": envelope["session_id"],
                "run_id": envelope["run_id"],
            }
    raise AssertionError("no decision envelope in request")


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
    assert decision.surface["components"][0]["component"]["type"] == "TextPanel"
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


def _text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def _tool_use_block(request: httpx.Request) -> dict:
    return {
        "type": "tool_use",
        "id": "toolu_retry",
        "name": "emit_decision",
        "input": _decision_for(request),
    }


def sequential_anthropic_mock(captured, responses) -> httpx.MockTransport:
    """Serves canned responses in order; blocks may be request callables."""

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        blocks = [block(request) if callable(block) else block
                  for block in responses.pop(0)]
        return httpx.Response(200, json={"content": blocks})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_anthropic_forced_tool_uses_deterministic_temperature():
    """Compatibility gateways ignore tool_choice under default sampling.

    Deterministic sampling (temperature=0) is part of the forced-tool
    contract: the request must pin it so plain-text answers stay rare.
    """
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test", model="test-model", transport=anthropic_mock(captured)
    )
    await provider.decide(make_request("显示能耗"))
    (request,) = captured
    payload = json.loads(request.content)
    assert payload["tool_choice"] == {"type": "tool", "name": "emit_decision"}
    assert payload["temperature"] == 0
    await provider.aclose()


@pytest.mark.asyncio
async def test_anthropic_text_only_response_retries_once_then_succeeds():
    """A text-only reply despite tool_choice is retried exactly once."""
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test", model="test-model",
        transport=sequential_anthropic_mock(captured, [
            [_text_block("好的，我来帮您。")],
            [_tool_use_block],
        ]),
    )
    decision = await provider.decide(make_request("显示能耗"))
    assert decision.message == "ok"
    assert len(captured) == 2, "text-only reply must trigger exactly one retry"
    # 重试不是盲发同一 payload：第二次请求必须回传纯文本回复并附加纠正
    # 指令（temperature=0 只能消除采样随机性，不能强制 tool_choice 遵循；
    # 且实测网关未透传采样参数——同一 payload 两次回复文本不同）。
    second = json.loads(captured[1].content)
    assert second["messages"][0] == json.loads(captured[0].content)["messages"][0]
    assert len(second["messages"]) == 3
    assert second["messages"][1]["role"] == "assistant"
    assert any(block.get("type") == "text" and "帮您" in block.get("text", "")
               for block in second["messages"][1]["content"])
    assert second["messages"][2]["role"] == "user"
    assert "emit_decision" in second["messages"][2]["content"]
    await provider.aclose()


@pytest.mark.asyncio
async def test_anthropic_text_only_twice_is_controlled_unavailable(caplog):
    """Persistent text-only answers degrade controllably with a diagnosable log.

    The log must carry the tool_use count and a text preview so e2e can
    distinguish gateway quirks from request errors — never a bare failure.
    """
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test", model="test-model",
        transport=sequential_anthropic_mock(captured, [
            [_text_block("无法调用工具。")],
            [_text_block("仍然无法调用工具。")],
        ]),
    )
    with caplog.at_level(logging.ERROR, logger="xuanji_shu.model_provider"):
        with pytest.raises(AgentUnavailable):
            await provider.decide(make_request("显示能耗"))
    assert len(captured) == 2, "must stop after the single retry"
    previews = [r.getMessage() for r in caplog.records
                if "tool_use count=0" in r.getMessage()]
    assert previews, "text-only rejections must be logged with tool_use count"
    assert "text_preview=" in previews[-1]
    assert "无法调用工具" in previews[-1]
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
    # open-ended dataModel the A2UI surface payload carries can never
    # satisfy — a strict request risks a real endpoint 400ing. So the
    # request is strict=False (schema only guides the model) and the
    # hard validation stays local: AgentDecision DTO + validate_surface.
    assert schema["strict"] is False
    assert schema["schema"]["required"] == [
        "session_id",
        "run_id",
        "message",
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


# --- Request body: thinking flag, ID envelope, pinned surface schema -------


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
@pytest.mark.parametrize("source", ["constructor", "environment", "genesis"])
async def test_glm_default_thinking_is_never_overridden(monkeypatch, tmp_path, source):
    captured = []
    for name in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("XUANJI_ANTHROPIC_DISABLE_THINKING", raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_MODEL", "glm-5.3")
    if source == "constructor":
        provider = AnthropicProvider(api_key="test", model="glm-5.3", transport=anthropic_mock(captured))
    else:
        if source == "genesis":
            config, _ = genesis_config(tmp_path)
            monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
        else:
            monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "test")
        provider = provider_from_env(transport=anthropic_mock(captured))
    await provider.decide(make_request("test"))
    assert provider.thinking_disabled is False
    assert "thinking" not in json.loads(captured[0].content)
    await provider.aclose()


@pytest.mark.parametrize("source", ["constructor", "environment", "genesis"])
def test_glm_rejects_disabled_thinking_before_network(monkeypatch, tmp_path, source):
    if source == "constructor":
        with pytest.raises(ValueError, match="glm-5.3 always thinks"):
            AnthropicProvider(api_key="test", model="glm-5.3", thinking_disabled=True)
        return
    for name in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XUANJI_ANTHROPIC_MODEL", "glm-5.3")
    monkeypatch.setenv("XUANJI_ANTHROPIC_DISABLE_THINKING", "1")
    if source == "genesis":
        config, _ = genesis_config(tmp_path)
        monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
    else:
        monkeypatch.setenv("XUANJI_ANTHROPIC_AUTH_TOKEN", "test")
    with pytest.raises(ValueError, match="glm-5.3 always thinks"):
        provider_from_env()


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


def _full_request() -> AgentRequest:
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
    from xuanji_shu.web_runtime.a2ui import BASIC_CATALOG_COMPONENTS

    assert envelope == {
        "session_id": "s1",
        "run_id": "r1",
        "text": "你好",
        "ui_catalog": sorted(BASIC_CATALOG_COMPONENTS),
    }
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [AnthropicProvider, OpenAICompatibleProvider])
@pytest.mark.parametrize("text", ["", " \t\n"])
async def test_empty_intent_guidance_keeps_original_input_and_forbids_invented_actions(kind, text):
    captured = []
    provider = kind(api_key="test", transport=(
        anthropic_mock(captured) if kind is AnthropicProvider else openai_mock(captured)
    ))
    try:
        await provider.decide(make_request(text))
        payload = json.loads(captured[0].content)
        system = (payload["system"] if kind is AnthropicProvider else
                  next(message["content"] for message in payload["messages"] if message["role"] == "system"))
        assert "An absent or empty allowed_tools list grants no actions" in system
        assert "If text is empty or whitespace-only" in system
        assert "do not invent a task, Button, action, presentation_request or action_request" in system
        envelope = json.loads(payload["messages"][-1]["content"])
        assert envelope["text"] == text
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_anthropic_surface_schema_pins_structure():
    captured: list[httpx.Request] = []
    provider = AnthropicProvider(
        api_key="test", model="m", transport=anthropic_mock(captured)
    )
    await provider.decide(_full_request())
    payload = json.loads(captured[0].content)
    # The system prompt names the four surface fields and the component
    # discriminator is type, not a component alias.
    system = payload["system"]
    for word in ("surfaceId", "catalogId", "components", "dataModel"):
        assert word in system
    schema = payload["tools"][0]["input_schema"]
    surface = schema["properties"]["surface"]
    assert surface["type"] == ["object", "null"]
    assert surface["required"] == ["surfaceId", "catalogId", "components"]
    entry = surface["properties"]["components"]["items"]
    assert entry["required"] == ["id", "component"]
    component = entry["properties"]["component"]
    assert component["properties"]["type"]["enum"] == ["TextPanel"]
    assert "action" not in component["properties"]
    a2ui_schema = schema["properties"]["a2ui_surface"]
    assert a2ui_schema["required"] == ["components"]
    assert a2ui_schema["properties"]["layout"]["enum"] == ["card", "full"]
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
        "surface": {
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [
                {"id": "x", "component": {"type": "RawHtml", "html": "<script>"}},
            ],
            "dataModel": {},
        },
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
async def test_providers_reject_component_entry_without_component(provider_factory):
    # Real smoke: models emitted nested trees and malformed entries. Each
    # A2UI components entry must carry exactly id and component; anything
    # else is rejected before it can reach a device.
    broken = {
        **DECISION_INPUT,
        "surface": {
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [{"id": "x", "type": "TextPanel", "text": "ok"}],
            "dataModel": {},
        },
    }
    provider = provider_factory(broken)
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
    "XUANJI_GENESIS_CONFIG",
    # Endpoint/model selectors are cleared too: developer shells inherit
    # Claude Code's ANTHROPIC_* environment (e.g. a DeepSeek gateway).
    "ANTHROPIC_BASE_URL", "XUANJI_ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL", "XUANJI_ANTHROPIC_MODEL",
)


def test_system_prompt_requires_locked_engine_and_local_interaction():
    from xuanji_shu import model_provider as provider_module

    prompt = provider_module._SYSTEM_PROMPT
    # 锁定引擎的唯一外部引用
    assert "page_engine" in prompt
    # 本地交互：拖动/缩放；环境动画允许（端侧证据不依赖像素稳定）
    assert "pointer drag" in prompt and "zoom" in prompt
    # 场景模板：数据型 scene_spec 优先于 page_draft，且禁止代码/URL
    for token in ("page_template", "scene_spec", "spec_schema", "data-only",
                  "HTML", "JavaScript", "example_spec"):
        assert token in prompt
    # 示例是参考实例而非固定模板：同场景的不同装置/布局需要泛化。
    assert "not a fixed template" in prompt
    assert "adapt or replace" in prompt or "adapting or replacing" in prompt
    # 修改类请求不得混入参考实例部件（多轮场景保真，2026-12-07 强化）
    assert "never borrow the reference example's parts" in prompt
    assert "Never put HTML" in prompt
    # 决策 schema 暴露 scene_spec（详细约束走 envelope + 本地校验）
    assert "scene_spec" in provider_module._DECISION_SCHEMA_PROPERTIES


def test_system_prompt_is_a_versioned_profile_asset():
    from xuanji_shu import model_provider as provider_module, profiles

    text = profiles.load_system_prompt()
    # 生产提示词字节来自数据资产，模块级别名与资产一致。
    assert text == provider_module._SYSTEM_PROMPT
    assert profiles.COMPONENTS_PLACEHOLDER in text
    rendered = profiles.render_system_prompt(["TextPanel", "Button"])
    assert rendered == text.replace("{components}", "TextPanel, Button")


def test_render_system_prompt_does_not_interpret_extra_braces():
    from xuanji_shu import profiles

    # 字面替换而非 str.format：未来 few-shot 示例里的 JSON 花括号不会被解释。
    template = "components: {components}; example: {not_a_field}"
    assert profiles.render_system_prompt(
        ["TextPanel"], template) == "components: TextPanel; example: {not_a_field}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_factory",
    [
        lambda captured: AnthropicProvider(
            api_key="test", model="m", transport=anthropic_mock(captured),
            system_prompt="CUSTOM {components} PROMPT {braces}",
        ),
        lambda captured: OpenAICompatibleProvider(
            api_key="test", model="m", transport=openai_mock(captured),
            system_prompt="CUSTOM {components} PROMPT {braces}",
        ),
    ],
)
async def test_provider_system_prompt_override_reaches_payload(provider_factory):
    captured: list[httpx.Request] = []
    provider = provider_factory(captured)
    await provider.decide(make_request("你好"))
    payload = json.loads(captured[0].content)
    if "system" in payload:
        system = payload["system"]
    else:
        system = next(
            m["content"] for m in payload["messages"] if m["role"] == "system"
        )
    from xuanji_shu.web_runtime.a2ui import BASIC_CATALOG_COMPONENTS

    assert system == f"CUSTOM {', '.join(sorted(BASIC_CATALOG_COMPONENTS))} PROMPT {{braces}}"
    await provider.aclose()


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


def test_provider_from_env_reads_claude_code_endpoint_and_model(monkeypatch):
    """复用 Claude Code 的 ANTHROPIC_BASE_URL/ANTHROPIC_MODEL（如 DeepSeek）。"""
    for var in _ALL_CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    monkeypatch.setenv("ANTHROPIC_MODEL", "deepseek-flash")
    provider = provider_from_env()
    assert isinstance(provider, AnthropicProvider)
    assert provider.base_url == "https://api.deepseek.com/anthropic"
    assert provider.model == "deepseek-flash"
    # XUANJI_* 显式配置优先于标准名
    monkeypatch.setenv("XUANJI_ANTHROPIC_MODEL", "deepseek-v4-pro")
    assert provider_from_env().model == "deepseek-v4-pro"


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


def genesis_config(tmp_path):
    oauth = tmp_path / "oauth.json"
    oauth.write_text(json.dumps({"anthropic": {"type": "oauth", "access": "marker-token"}}))
    config = tmp_path / "config.toml"
    config.write_text('''[llm]
default_provider_profile = "gateway"
[[llm.providers]]
id = "gateway"
provider = "anthropic"
auth_mode = "oauth"
oauth_file = "oauth.json"
base_url = "https://gateway.test/v1/anthropic/"
default_model = "deepseek-v4.1-flash"
''')
    return config, oauth


@pytest.mark.asyncio
async def test_genesis_explicit_profile_overrides_inherited_openai(monkeypatch, tmp_path):
    config, _ = genesis_config(tmp_path)
    monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
    monkeypatch.setenv("OPENAI_API_KEY", "irrelevant-inherited-key")
    monkeypatch.delenv("XUANJI_ANTHROPIC_MODEL", raising=False)
    captured = []
    provider = provider_from_env(transport=anthropic_mock(captured))
    assert isinstance(provider, AnthropicProvider)
    assert provider.model == "deepseek-v4.1-flash"
    await provider.decide(make_request("hello"))
    request, = captured
    assert str(request.url) == "https://gateway.test/v1/anthropic/v1/messages"
    assert request.headers["authorization"] == "Bearer marker-token"
    assert "x-api-key" not in request.headers
    await provider.aclose()


@pytest.mark.asyncio
async def test_genesis_explicit_model_and_thinking_override(monkeypatch, tmp_path):
    config, _ = genesis_config(tmp_path)
    monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
    monkeypatch.setenv("XUANJI_GENESIS_PROFILE", "gateway")
    monkeypatch.setenv("XUANJI_ANTHROPIC_MODEL", "glm-5.3")
    monkeypatch.setenv("XUANJI_ANTHROPIC_DISABLE_THINKING", "0")
    provider = provider_from_env(transport=anthropic_mock())
    assert provider.model == "glm-5.3"
    assert provider.thinking_disabled is False
    await provider.aclose()


@pytest.mark.parametrize("fault", ["config", "credential", "empty", "profile", "protocol"])
def test_genesis_misconfiguration_fails_closed_without_credential_leak(monkeypatch, tmp_path, fault):
    config, oauth = genesis_config(tmp_path)
    monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-fallback")
    if fault == "config":
        config.write_text("marker-secret-invalid-toml")
    elif fault == "credential":
        oauth.write_text("marker-secret-invalid-json")
    elif fault == "empty":
        oauth.write_text(json.dumps({"anthropic": {"type": "oauth", "access": ""}}))
    elif fault == "profile":
        monkeypatch.setenv("XUANJI_GENESIS_PROFILE", "nonexistent")
    elif fault == "protocol":
        config.write_text(config.read_text().replace('provider = "anthropic"', 'provider = "openai"'))
    with pytest.raises(ValueError, match="XUANJI_GENESIS_CONFIG") as exc:
        provider_from_env()
    assert "marker-secret" not in str(exc.value)
    assert "must-not-fallback" not in str(exc.value)


@pytest.mark.asyncio
async def test_verified_model_evidence_correlates_built_ui_without_content_leak(caplog):
    import hashlib
    from xuanji_shu.ui import build_snapshot

    provider = AnthropicProvider(api_key="marker-secret", transport=anthropic_mock())
    with caplog.at_level(logging.INFO):
        decision = await provider.decide(make_request("private-user-text"))
    evidence, = [json.loads(record.getMessage().split("model decision verified ", 1)[1])
                 for record in caplog.records if record.getMessage().startswith("model decision verified ")]
    expected = hashlib.sha256(json.dumps(
        build_snapshot(decision.surface, decision.message),
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    assert evidence["ui_sha256"] == expected
    assert evidence["session_id"] == decision.session_id
    assert evidence["run_id"] == decision.run_id
    assert evidence["http_status"] == 200
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "marker-secret" not in logs
    assert "private-user-text" not in logs
    assert "ui_intent" not in logs  # the retired field must never return
    assert "dataModel" not in logs
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("component", [
    {"type": "WebView"},
    {"type": "TextPanel", "title": "bad", "text": "ok"},
    {"type": "Button", "label": "bad"},
    {"type": "Button", "action": "touch_on"},
    {"type": "Text", "action": "counter.increment"},
    {"type": "Text", "text": 42},
    {"type": "Text", "text": "x" * 8193},
])
async def test_provider_rejects_ui_the_actual_device_cannot_render(component):
    payload = {
        **DECISION_INPUT,
        "surface": {
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [{"id": "x", "component": component}],
            "dataModel": {},
        },
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={
        "content": [{"type": "tool_use", "name": "emit_decision", "input": payload}],
    }))
    provider = AnthropicProvider(api_key="test", transport=transport)
    try:
        with pytest.raises(AgentUnavailable, match="not catalog-conformant"):
            await provider.decide(make_request("test"))
    finally:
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


# --- Total deadlines, admission and output budgets ---------------------------


def _model_response(kind, request):
    decision = _decision_for(request)
    if kind is AnthropicProvider:
        return {"content": [{"type": "tool_use", "name": "emit_decision", "input": decision}]}
    return {"choices": [{"message": {"content": json.dumps(decision)}}]}


_PROVIDER_KINDS = [AnthropicProvider, OpenAICompatibleProvider]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
async def test_total_deadline_covers_response_body_and_closes_stream(kind):
    entered, cancelled, closed, release = (asyncio.Event() for _ in range(4))

    class BlockedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            yield b"{}"

        async def aclose(self):
            closed.set()

    provider = kind(api_key="test", timeout=0.05, transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=BlockedBody())))
    task = asyncio.create_task(provider.decide(make_request("test")))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            with pytest.raises(AgentUnavailable):
                await task
        assert cancelled.is_set()
        assert closed.is_set()
        assert provider._in_flight == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
@pytest.mark.parametrize("external_cancel", [False, True])
async def test_total_deadline_and_cancel_reach_transport_and_release_slot(kind, external_cancel, caplog):
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return httpx.Response(200, json=_model_response(kind, request))

    provider = kind(
        api_key="marker-secret", transport=httpx.MockTransport(handler),
        timeout=10 if external_cancel else 0.05, max_concurrency=1,
    )
    task = asyncio.create_task(provider.decide(make_request("private-user-text")))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            if external_cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if external_cancel else AgentUnavailable):
                await task
            assert cancelled.is_set()
            assert provider._in_flight == 0
            assert (await provider.decide(make_request("recovered"))).message == "ok"
        assert calls == 2
        assert provider._in_flight == 0
        logs = "\n".join(record.getMessage() for record in caplog.records)
        assert "marker-secret" not in logs and "private-user-text" not in logs
        if not external_cancel:
            assert f"model provider {kind.__name__} request failed with TimeoutError" in logs
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
async def test_non_200_logs_status_only_provider_failure(kind, caplog):
    """e2e 以该行认定“真实 provider 失败”，只记状态码、不泄漏内容。"""
    provider = kind(
        api_key="marker-secret",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(403, text="private-provider-body")),
    )
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("private-user-text"))
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert f"model provider {kind.__name__} request failed with HTTP403" in logs
    assert "marker-secret" not in logs and "private-user-text" not in logs
    assert "private-provider-body" not in logs
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
async def test_concurrency_is_fail_fast_instance_local_and_recovers(kind):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
        await release.wait()
        return httpx.Response(200, json=_model_response(kind, request))

    provider = kind(api_key="test", transport=httpx.MockTransport(handler), max_concurrency=2)
    other = kind(api_key="test", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=_model_response(kind, request))), max_concurrency=2)
    tasks = [asyncio.create_task(provider.decide(make_request("test"))) for _ in range(2)]
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            for _ in range(3):
                with pytest.raises(AgentUnavailable, match="concurrency limit"):
                    await provider.decide(make_request("rejected"))
            assert calls == 2
            assert (await other.decide(make_request("independent"))).message == "ok"
            release.set()
            await asyncio.gather(*tasks)
            assert provider._in_flight == 0
            await provider.decide(make_request("recovered"))
            assert calls == 3
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await provider.aclose()
        await other.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
@pytest.mark.parametrize("failure", ["429", "transport", "json", "dto", "truncated"])
async def test_failed_request_releases_admission_without_retry(kind, failure):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            return httpx.Response(200, json=_model_response(kind, request))
        if failure == "429":
            return httpx.Response(429, headers={"retry-after": "999"}, json={"error": "secret"})
        if failure == "transport":
            raise httpx.ReadTimeout("marker-secret", request=request)
        if failure == "json":
            return httpx.Response(200, text="not-json")
        body = _model_response(kind, request)
        if failure == "dto":
            if kind is AnthropicProvider:
                body["content"][0]["input"] = {"message": "incomplete"}
            else:
                body["choices"][0]["message"]["content"] = "{}"
        elif kind is AnthropicProvider:
            body["stop_reason"] = "max_tokens"
        else:
            body["choices"][0]["finish_reason"] = "length"
        return httpx.Response(200, json=body)

    provider = kind(api_key="test", transport=httpx.MockTransport(handler), max_concurrency=1)
    try:
        with pytest.raises(AgentUnavailable):
            await provider.decide(make_request("test"))
        assert calls == 1
        assert provider._in_flight == 0
        assert (await provider.decide(make_request("recovered"))).message == "ok"
        assert calls == 2
    finally:
        await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["duplicate", "missing_input", "bad_block"])
async def test_anthropic_rejects_ambiguous_or_malformed_tool_response(fault):
    def handler(request):
        body = _model_response(AnthropicProvider, request)
        if fault == "duplicate":
            body["content"].append(dict(body["content"][0]))
        elif fault == "missing_input":
            del body["content"][0]["input"]
        else:
            body["content"].append(None)
        return httpx.Response(200, json=body)

    provider = AnthropicProvider(api_key="test", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(AgentUnavailable):
            await provider.decide(make_request("test"))
    finally:
        await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["anthropic_key", "anthropic_token", "openai", "genesis"])
@pytest.mark.parametrize("configured", [False, True])
async def test_provider_env_budget_reaches_payload_including_genesis(monkeypatch, tmp_path, source, configured):
    if source == "genesis":
        config, _ = genesis_config(tmp_path)
        monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
    else:
        name = {"anthropic_key": "XUANJI_ANTHROPIC_API_KEY",
                "anthropic_token": "XUANJI_ANTHROPIC_AUTH_TOKEN",
                "openai": "XUANJI_OPENAI_API_KEY"}[source]
        monkeypatch.setenv(name, "marker-test")
    if configured:
        monkeypatch.setenv("XUANJI_MODEL_TIMEOUT_S", "3.5")
        monkeypatch.setenv("XUANJI_MODEL_MAX_TOKENS", "2048")
        monkeypatch.setenv("XUANJI_MODEL_MAX_CONCURRENCY", "2")
    captured = []
    provider = provider_from_env(transport=(openai_mock if source == "openai" else anthropic_mock)(captured))
    try:
        assert provider.timeout == (3.5 if configured else 20)
        assert provider.max_concurrency == (2 if configured else 4)
        await provider.decide(make_request("test"))
        payload = json.loads(captured[0].content)
        key = "max_completion_tokens" if source == "openai" else "max_tokens"
        assert payload[key] == (2048 if configured else 131072)
    finally:
        await provider.aclose()


@pytest.mark.parametrize("source", ["offline", "anthropic", "openai", "genesis"])
@pytest.mark.parametrize("name, value", [
    ("XUANJI_MODEL_TIMEOUT_S", value) for value in ["", "0", "-1", "nan", "inf", "-inf", "marker-secret"]
] + [
    ("XUANJI_MODEL_MAX_TOKENS", value) for value in ["", "0", "-1", "131073", "1.5", "nan", "marker-secret"]
] + [
    ("XUANJI_MODEL_MAX_CONCURRENCY", value) for value in ["", "0", "-1", "33", "1.5", "inf", "marker-secret"]
])
def test_invalid_limits_fail_closed_before_any_genesis_read(monkeypatch, tmp_path, source, name, value):
    if source == "genesis":
        # This nonexistent file must not be accessed before limit validation.
        monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(tmp_path / "never-read.toml"))
    elif source != "offline":
        monkeypatch.setenv(f"XUANJI_{source.upper()}_API_KEY", "marker-test")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name) as exc:
        provider_from_env()
    assert "marker-secret" not in str(exc.value)


@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
@pytest.mark.parametrize("kwargs", [
    {"timeout": 0}, {"timeout": float("nan")}, {"timeout": float("inf")}, {"timeout": True},
    {"max_tokens": 0}, {"max_tokens": 131073}, {"max_tokens": 1.5}, {"max_tokens": True},
    {"max_concurrency": 0}, {"max_concurrency": 33}, {"max_concurrency": True},
])
def test_constructor_limits_are_validated_before_client_creation(kind, kwargs):
    with pytest.raises(ValueError):
        kind(api_key="test", **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _PROVIDER_KINDS)
@pytest.mark.parametrize("max_tokens", [1, 8192, 8193, 131071, 131072])
async def test_output_budget_accepts_full_128k_without_changing_ui_limits(kind, max_tokens):
    captured = []
    provider = kind(api_key="test", max_tokens=max_tokens, transport=(
        anthropic_mock(captured) if kind is AnthropicProvider else openai_mock(captured)
    ))
    try:
        await provider.decide(make_request("test"))
        payload = json.loads(captured[0].content)
        key = "max_tokens" if kind is AnthropicProvider else "max_completion_tokens"
        assert payload[key] == max_tokens
        assert provider.max_tokens == max_tokens
        if kind is AnthropicProvider:
            component = (payload["tools"][0]["input_schema"]
                         ["properties"]["surface"]
                         ["properties"]["components"]["items"]
                         ["properties"]["component"])
            assert component["properties"]["text"]["maxLength"] == 8192
    finally:
        await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["anthropic", "openai", "genesis"])
async def test_explicit_128k_env_budget_is_not_clamped(monkeypatch, tmp_path, source):
    if source == "genesis":
        config, _ = genesis_config(tmp_path)
        monkeypatch.setenv("XUANJI_GENESIS_CONFIG", str(config))
    else:
        monkeypatch.setenv(f"XUANJI_{source.upper()}_API_KEY", "marker-test")
    monkeypatch.setenv("XUANJI_MODEL_MAX_TOKENS", "131072")
    captured = []
    provider = provider_from_env(transport=(
        openai_mock(captured) if source == "openai" else anthropic_mock(captured)
    ))
    try:
        await provider.decide(make_request("test"))
        key = "max_completion_tokens" if source == "openai" else "max_tokens"
        assert json.loads(captured[0].content)[key] == 131072
    finally:
        await provider.aclose()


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
    assert decision.surface["components"][0]["component"]["type"] == "TextPanel"
    assert decision.action_request is None


# --- Phase 1: profile selection and provenance wiring -----------------------


@pytest.mark.asyncio
async def test_provider_from_env_selects_pinned_profile_and_provenance(
    monkeypatch, tmp_path,
):
    from xuanji_shu import profiles

    monkeypatch.setenv("XUANJI_ANTHROPIC_API_KEY", "marker")
    monkeypatch.setenv("XUANJI_GEN_PROFILE", "default:1")
    log_path = tmp_path / "provenance.jsonl"
    monkeypatch.setenv("XUANJI_PROVENANCE_LOG", str(log_path))
    provider = provider_from_env(transport=anthropic_mock())
    try:
        assert provider._profile.integrity == profiles.resolve_profile(None).integrity
        assert provider._provenance.path == log_path
    finally:
        await provider.aclose()


def test_provider_from_env_rejects_invalid_profile_ref(monkeypatch):
    monkeypatch.setenv("XUANJI_ANTHROPIC_API_KEY", "marker")
    monkeypatch.setenv("XUANJI_GEN_PROFILE", "default:not-a-version")
    with pytest.raises(ValueError):
        provider_from_env()


@pytest.mark.asyncio
async def test_provider_from_env_empty_provenance_disables_log(monkeypatch):
    monkeypatch.setenv("XUANJI_ANTHROPIC_API_KEY", "marker")
    monkeypatch.setenv("XUANJI_PROVENANCE_LOG", "")
    provider = provider_from_env(transport=anthropic_mock())
    try:
        assert provider._provenance is None
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_provenance_skips_plain_text_decisions(tmp_path):
    log = tmp_path / "provenance.jsonl"
    provider = AnthropicProvider(
        api_key="test", model="m", transport=anthropic_mock(),
        provenance_log=log)
    await provider.decide(make_request("你好"))
    assert not log.exists()
    await provider.aclose()


@pytest.mark.asyncio
async def test_provenance_records_provider_failure(tmp_path):
    log = tmp_path / "provenance.jsonl"
    transport = httpx.MockTransport(
        lambda request: httpx.Response(503, text="down"))
    provider = AnthropicProvider(
        api_key="test", model="m", transport=transport, provenance_log=log)
    with pytest.raises(AgentUnavailable):
        await provider.decide(make_request("你好"))
    entries = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
    ]
    assert len(entries) == 1
    assert entries[0]["outcome"] == "error"
    assert entries[0]["degrade_reason"] == "provider_unavailable"
    assert entries[0]["artifact"] is None
    assert entries[0]["page_kind"] == "none"
    await provider.aclose()
