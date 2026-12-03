"""Constrained external model providers for the agent worker.

Both providers turn an ``AgentRequest`` into a validated ``AgentDecision``
and satisfy the ``DecisionProvider`` protocol of ``AgentRuntime``:

- ``AnthropicProvider`` calls ``POST /v1/messages`` and forces the
  ``emit_decision`` tool, so the model can only answer through a
  JSON-structured tool call whose ``input`` must validate as an
  ``AgentDecision``.
- ``OpenAICompatibleProvider`` calls ``POST /chat/completions`` with a
  JSON Schema ``response_format`` and parses the message content as the
  decision object.

Every way a model call can be unusable — transport failure, timeout,
non-200 status, a body that is not JSON, a decision that fails DTO
validation, a decision whose UI is not whitelisted, or a decision that
belongs to a different request — collapses into ``AgentUnavailable`` so
the runtime never mistakes a model failure for an offline fallback.

The providers own a single ``httpx.AsyncClient`` for their whole
lifetime; the transport (injected or built-in) is reused across
``decide`` calls and released only by an explicit ``aclose()``. Logs
never contain API keys, request bodies or response headers — failure
records carry class names only.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx
from pydantic import ValidationError

from .agent_runtime import AgentUnavailable
from .contracts import AgentDecision, AgentRequest
from .ui import validate_ui_tree

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 20.0

DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"

ANTHROPIC_VERSION = "2023-06-01"

_SYSTEM_PROMPT = (
    "You are the agent of an embedded device. Answer the user by emitting "
    "exactly one agent decision. The user message is a JSON envelope; echo "
    "its session_id and run_id back unchanged in your decision. "
    "ui_intent is a UI tree node with exactly three required fields: "
    "component (a string, one of: {components}), props (a free-form "
    "object for that component) and children (an array of nested UI "
    "tree nodes, each with the same three fields). The field is named "
    "component — never type, name or kind. Never emit markup, scripts "
    "or component names outside this list."
)

# The shared shape both providers constrain the model with: the
# ``AgentDecision`` DTO from Task 1.
_DECISION_SCHEMA_PROPERTIES: dict[str, Any] = {
    "session_id": {"type": "string"},
    "run_id": {"type": "string"},
    "message": {"type": "string"},
    "ui_intent": {
        "type": "object",
        "description": (
            "UI tree node with required component/props/children; "
            "component must be one of the allowed components."
        ),
    },
    "presentation_request": {"type": ["object", "null"]},
    "action_request": {"type": ["object", "null"]},
}
_REQUIRED_FIELDS = ["session_id", "run_id", "message", "ui_intent"]

EMIT_DECISION_TOOL_NAME = "emit_decision"


def _user_content(request: AgentRequest) -> str:
    """The JSON envelope the model actually reads the IDs from.

    Real-model smoke showed that sending only the raw text leaves the
    model inventing placeholder IDs (session_1/run_1); the envelope puts
    the authoritative session_id/run_id (plus text and, when present,
    allowed_tools and ui_catalog) where the model can quote them.
    """
    envelope: dict[str, Any] = {
        "session_id": request.session_id,
        "run_id": request.run_id,
        "text": request.text,
    }
    if request.allowed_tools:
        envelope["allowed_tools"] = list(request.allowed_tools)
    if request.ui_catalog:
        envelope["ui_catalog"] = list(request.ui_catalog)
    return json.dumps(envelope, ensure_ascii=False)


def _emit_decision_tool(ui_catalog: list[str]) -> dict[str, Any]:
    """Anthropic tool definition: ``tool_choice`` in ``decide`` forces the
    model to answer through this tool and nothing else.

    ``ui_intent`` is pinned to a recursive ``ui_node`` definition with
    required component/props/children and a component enum drawn from
    the request's catalog — the structure is explicit so the model has
    no reason to invent a ``type`` alias. ``props`` stays free-form:
    the local whitelist is the security boundary, not the schema.
    """
    return {
        "name": EMIT_DECISION_TOOL_NAME,
        "description": "Emit the agent decision for the current request.",
        "input_schema": {
            "type": "object",
            "properties": {
                **_DECISION_SCHEMA_PROPERTIES,
                "ui_intent": {"$ref": "#/$defs/ui_node"},
            },
            "required": _REQUIRED_FIELDS,
            "$defs": {
                "ui_node": {
                    "type": "object",
                    "description": "One node of the device UI tree.",
                    "properties": {
                        "component": {
                            "type": "string",
                            "enum": list(ui_catalog),
                            "description": (
                                "Exactly one of the allowed components."
                            ),
                        },
                        "props": {
                            "type": "object",
                            "description": "Free-form props for the component.",
                        },
                        "children": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/ui_node"},
                            "description": "Nested UI tree nodes.",
                        },
                    },
                    "required": ["component", "props", "children"],
                },
            },
        },
    }

# OpenAI-compatible structured output: the message content must be JSON
# conforming to the AgentDecision schema. ``strict`` is deliberately
# False: strict mode requires every nested object to enumerate its
# properties with ``additionalProperties: false``, which is impossible
# for the free-form ``ui_intent`` props tree the protocol mandates (the
# device UI vocabulary must stay open-ended, not schema-frozen). The
# schema therefore only *guides* the model; the hard security boundary
# stays local — ``AgentDecision`` validation plus ``validate_ui_tree``
# whitelist enforcement in ``_validated_decision`` reject anything the
# device cannot render.
DECISION_RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "agent_decision",
        "strict": False,
        "schema": {
            "type": "object",
            "properties": _DECISION_SCHEMA_PROPERTIES,
            "required": _REQUIRED_FIELDS,
            "additionalProperties": False,
        },
    },
}


def _validated_decision(payload: Any, request: AgentRequest) -> AgentDecision:
    """Validate a raw model payload as the decision for this request."""
    try:
        decision = AgentDecision.model_validate(payload)
    except ValidationError as exc:
        raise AgentUnavailable(
            "model decision failed AgentDecision validation"
        ) from exc
    if (
        decision.session_id != request.session_id
        or decision.run_id != request.run_id
    ):
        raise AgentUnavailable(
            "model decision does not belong to the originating request"
        )
    try:
        decision.ui_intent = validate_ui_tree(decision.ui_intent)
    except ValueError as exc:
        raise AgentUnavailable(
            "model decision ui_intent is not whitelisted"
        ) from exc
    return decision


class _ModelProvider:
    """Shared HTTP lifecycle for both providers.

    One ``httpx.AsyncClient`` lives for the provider's whole lifetime;
    ``decide`` never closes the transport and ``aclose`` is the only
    place it is released.
    """

    DEFAULT_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def _post_json(
        self, url: str, headers: dict[str, str], payload: dict[str, Any]
    ) -> Any:
        try:
            response = await self._client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            # Class names only: transport exceptions can embed URLs and
            # request bodies must never reach the logs.
            logger.error(
                "model provider %s request failed with %s",
                type(self).__name__,
                type(exc).__name__,
            )
            raise AgentUnavailable("model provider unreachable") from exc
        if response.status_code != 200:
            raise AgentUnavailable(
                f"model provider returned HTTP {response.status_code}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise AgentUnavailable("model provider returned invalid JSON") from exc

    async def aclose(self) -> None:
        """Release the connection pool and the injected transport."""
        await self._client.aclose()


class AnthropicProvider(_ModelProvider):
    """Answers through the Anthropic Messages API with a forced tool.

    Authentication is exactly one header: ``auth_token`` sends
    ``Authorization: Bearer`` (custom gateways, Claude Code style
    ``ANTHROPIC_AUTH_TOKEN`` setups); ``api_key`` sends ``x-api-key``
    (official API). Supplying both — or neither — is rejected so the
    provider never sends dual auth headers.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        auth_token: str | None = None,
        model: str = DEFAULT_ANTHROPIC_MODEL,
        base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        thinking_disabled: bool = False,
    ) -> None:
        if (api_key is None) == (auth_token is None):
            raise ValueError(
                "exactly one of api_key or auth_token is required"
            )
        super().__init__(timeout=timeout, transport=transport)
        self._api_key = api_key
        self._auth_token = auth_token
        self.model = model
        self.base_url = base_url.rstrip("/")
        # Some gateways reject tool_choice 'specified' when their models
        # run with thinking enabled; opting out keeps the forced tool
        # call path usable. Default False preserves official behavior.
        self.thinking_disabled = thinking_disabled

    async def decide(self, request: AgentRequest) -> AgentDecision:
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 1024,
            "system": _SYSTEM_PROMPT.format(
                components=", ".join(request.ui_catalog)
            ),
            "messages": [
                {"role": "user", "content": _user_content(request)}
            ],
            "tools": [_emit_decision_tool(request.ui_catalog)],
            "tool_choice": {
                "type": "tool",
                "name": EMIT_DECISION_TOOL_NAME,
            },
        }
        if self.thinking_disabled:
            payload["thinking"] = {"type": "disabled"}
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if self._auth_token is not None:
            headers["authorization"] = f"Bearer {self._auth_token}"
        else:
            headers["x-api-key"] = self._api_key
        body = await self._post_json(
            f"{self.base_url}/v1/messages", headers, payload
        )
        content = body.get("content") if isinstance(body, dict) else None
        if not isinstance(content, list):
            raise AgentUnavailable("anthropic response has no content list")
        for block in content:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and block.get("name") == EMIT_DECISION_TOOL_NAME
            ):
                return _validated_decision(block.get("input"), request)
        raise AgentUnavailable(
            "anthropic response contains no emit_decision tool_use block"
        )


class OpenAICompatibleProvider(_ModelProvider):
    """Answers through an OpenAI-compatible chat completions API."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_OPENAI_MODEL,
        base_url: str = DEFAULT_OPENAI_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(timeout=timeout, transport=transport)
        self._api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    async def decide(self, request: AgentRequest) -> AgentDecision:
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": _SYSTEM_PROMPT.format(
                        components=", ".join(request.ui_catalog)
                    ),
                },
                {"role": "user", "content": _user_content(request)},
            ],
            "response_format": DECISION_RESPONSE_FORMAT,
        }
        headers = {"authorization": f"Bearer {self._api_key}"}
        body = await self._post_json(
            f"{self.base_url}/chat/completions", headers, payload
        )
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise AgentUnavailable("openai-compatible response has no choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise AgentUnavailable("openai-compatible response has no content")
        try:
            decision_payload = json.loads(content)
        except ValueError as exc:
            raise AgentUnavailable(
                "openai-compatible response content is not valid JSON"
            ) from exc
        return _validated_decision(decision_payload, request)


_TRUE_FLAGS = {"1", "true", "yes", "on"}
_FALSE_FLAGS = {"0", "false", "no", "off"}


def _parse_env_flag(name: str) -> bool | None:
    """Parse an explicit boolean environment flag.

    ``None`` means unset (caller keeps the default). An unrecognized
    value raises ``ValueError`` naming the variable — silent
    misconfiguration is worse than a loud startup failure. The flag
    value itself never reaches the error message.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    lowered = raw.strip().lower()
    if lowered in _TRUE_FLAGS:
        return True
    if lowered in _FALSE_FLAGS:
        return False
    raise ValueError(f"{name} must be a boolean value")


def provider_from_env(
    transport: httpx.AsyncBaseTransport | None = None,
) -> _ModelProvider | None:
    """Build the configured provider from environment variables only.

    Returns ``None`` when no credential is configured — the caller keeps
    the runtime offline and ``AgentRuntime`` serves its deterministic
    fallback. Credentials are never read from anywhere but the
    environment, and their values never reach the logs.

    Anthropic gateways configured the Claude Code way publish
    ``ANTHROPIC_AUTH_TOKEN`` (Bearer auth) instead of an API key; the
    token takes precedence when both are present, matching the Anthropic
    SDK's own ordering. ``transport`` is an injection point for tests.
    """
    anthropic_token = os.environ.get(
        "XUANJI_ANTHROPIC_AUTH_TOKEN"
    ) or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    anthropic_key = os.environ.get(
        "XUANJI_ANTHROPIC_API_KEY"
    ) or os.environ.get("ANTHROPIC_API_KEY")
    if anthropic_token or anthropic_key:
        model = os.environ.get("XUANJI_ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL)
        base_url = os.environ.get(
            "XUANJI_ANTHROPIC_BASE_URL", DEFAULT_ANTHROPIC_BASE_URL
        )
        thinking_disabled = bool(
            _parse_env_flag("XUANJI_ANTHROPIC_DISABLE_THINKING")
        )
        if anthropic_token:
            return AnthropicProvider(
                auth_token=anthropic_token,
                model=model,
                base_url=base_url,
                transport=transport,
                thinking_disabled=thinking_disabled,
            )
        return AnthropicProvider(
            api_key=anthropic_key,
            model=model,
            base_url=base_url,
            transport=transport,
            thinking_disabled=thinking_disabled,
        )
    openai_key = os.environ.get(
        "XUANJI_OPENAI_API_KEY"
    ) or os.environ.get("OPENAI_API_KEY")
    if openai_key:
        return OpenAICompatibleProvider(
            api_key=openai_key,
            model=os.environ.get("XUANJI_OPENAI_MODEL", DEFAULT_OPENAI_MODEL),
            base_url=os.environ.get(
                "XUANJI_OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL
            ),
            transport=transport,
        )
    return None
