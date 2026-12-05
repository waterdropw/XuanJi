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

import asyncio
import hashlib
import math
import json
import logging
import os
from pathlib import Path
import re
import tomllib
from typing import Any

import httpx
from pydantic import ValidationError

from .agent_runtime import AgentUnavailable
from .artifact_publisher import ArtifactPublishError, ArtifactPublisher
from .contracts import AgentDecision, AgentRequest, ArtifactRef, ArtifactRequest
from .ui import build_snapshot, validate_device_ui_tree
from .web_runtime import threejs

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 20.0
# Generation ceiling, including native reasoning where the gateway counts it.
# The device UI byte/node/text limits are independent and remain unchanged.
MAX_OUTPUT_TOKENS = 128 * 1024
DEFAULT_MAX_TOKENS = MAX_OUTPUT_TOKENS
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_PUBLISH_BASE_URL = "http://127.0.0.1:8000"
# 页面生成能力开关（G1）：仅当请求的 allowed_tools 携带 page.render 时，
# 模型的 page_draft 才会被发布为版本化制品；未授权时草稿被直接丢弃
PAGE_RENDER_TOOL = "page.render"
MAX_PAGE_DRAFT_BYTES = 2 * 1024 * 1024


def _validate_timeout(value: float) -> float:
    if (
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) or value <= 0
    ):
        raise ValueError("model timeout must be finite and positive")
    return float(value)


def _validate_bound(value: int, maximum: int, name: str) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer in 1..{maximum}")
    return value


def _provider_limits_from_env() -> dict[str, Any]:
    limits: dict[str, Any] = {}
    for name, key, default, maximum in (
        ("XUANJI_MODEL_TIMEOUT_S", "timeout", DEFAULT_TIMEOUT_SECONDS, None),
        ("XUANJI_MODEL_MAX_TOKENS", "max_tokens", DEFAULT_MAX_TOKENS, MAX_OUTPUT_TOKENS),
        ("XUANJI_MODEL_MAX_CONCURRENCY", "max_concurrency", DEFAULT_MAX_CONCURRENCY, 32),
    ):
        raw = os.environ.get(name)
        try:
            value = default if raw is None else (float(raw) if maximum is None else int(raw))
            limits[key] = (
                _validate_timeout(value) if maximum is None
                else _validate_bound(value, maximum, name)
            )
        except (ValueError, OverflowError):
            raise ValueError(f"{name} has an invalid limit") from None
    return limits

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
    "component (a string, one of: {components}), props (an "
    "object containing only text (a string), and optionally action on a "
    "Button with the sole supported value counter.increment) and children (an array of nested UI "
    "tree nodes, each with the same three fields). The field is named "
    "component — never type, name or kind. Never emit markup, scripts "
    "or component names outside this list. ui_intent must be an actual JSON "
    "object, never a JSON-encoded string. Always include presentation_request "
    "and action_request as null unless the user explicitly requests a "
    "supported capability in allowed_tools. An absent or empty allowed_tools "
    "list grants no actions. If text is empty or whitespace-only, ask the "
    "user what they want to do in a TextPanel: do not invent a task, Button, "
    "props.action, presentation_request or action_request. For touch or wake "
    "input, display a short helpful message in a TextPanel, without inventing an action. "
    "No gap, padding, title, label, style or other props are supported. "
    "Use props.text for all displayed text. "
    "Page generation: when allowed_tools contains page.render and the user "
    "asks for a visual, interactive or richly formatted result (charts, "
    "3D, animations, dashboards, documents), set page_draft to an object "
    "with a short title and an html field holding one complete standalone "
    "HTML document (<!DOCTYPE html>, all CSS and JS inline, no external "
    "network resources), keep message a one-sentence summary, and keep "
    "ui_intent a simple TextPanel carrying that summary. Otherwise omit "
    "page_draft entirely. When allowed_tools lacks page.render you must "
    "never emit page_draft. When the envelope contains page_engine, any "
    "3D or WebGL page draft must render with that locked engine: import "
    "it as an ES module using the exact specifier in page_engine.import "
    "(a relative URL resolved against the page URL, e.g. write "
    "await import(<the page_engine.import string>)); that engine module "
    "is the only permitted external import — every other CSS/JS resource "
    "stays inline."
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
    "page_draft": {
        "type": ["object", "null"],
        "description": (
            "Generated page draft; only when allowed_tools contains "
            "page.render. Fields: title (string) and html (complete "
            "standalone HTML document, inline CSS/JS)."
        ),
        "properties": {
            "title": {"type": "string", "maxLength": 200},
            "html": {"type": "string"},
        },
        "additionalProperties": False,
    },
}
_REQUIRED_FIELDS = ["session_id", "run_id", "message", "ui_intent"]

EMIT_DECISION_TOOL_NAME = "emit_decision"


def _user_content(
    request: AgentRequest, engine: dict[str, Any] | None = None,
) -> str:
    """The JSON envelope the model actually reads the IDs from.

    Real-model smoke showed that sending only the raw text leaves the
    model inventing placeholder IDs (session_1/run_1); the envelope puts
    the authoritative session_id/run_id (plus text and, when present,
    allowed_tools and ui_catalog) where the model can quote them.

    ``engine``（page_engine 字段）是锁定三维引擎的生成侧引用：相对
    import 说明符 + 版本，供 3D 页面草稿使用（见 _engine_envelope）。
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
    if engine is not None:
        envelope["page_engine"] = engine
    return json.dumps(envelope, ensure_ascii=False)


def _emit_decision_tool(ui_catalog: list[str]) -> dict[str, Any]:
    """Anthropic tool definition: ``tool_choice`` in ``decide`` forces the
    model to answer through this tool and nothing else.

    ``ui_intent`` is pinned to a recursive ``ui_node`` definition with
    required component/props/children and a component enum drawn from
    the request's catalog — the structure is explicit so the model has
    no reason to invent a ``type`` alias. ``props`` describes the current
    shell's text/action vocabulary; local validation remains the security
    boundary, not the schema.
    """
    tool = {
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
                            "properties": {
                                "text": {"type": "string", "maxLength": 8192},
                                "action": {"type": "string", "enum": ["counter.increment"]},
                            },
                            "additionalProperties": False,
                            "description": "Only text; action only for Button. No layout props.",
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
    # Inline the root node type: gateways translating tools for GLM can treat
    # a ref-only parameter as a string. Keep recursive refs for child nodes,
    # and retain exactly the same local DTO/UI whitelist validation.
    schema = tool["input_schema"]
    schema["properties"]["ui_intent"] = dict(schema["$defs"]["ui_node"])
    return tool

# OpenAI-compatible structured output: the message content must be JSON
# conforming to the AgentDecision schema. ``strict`` is deliberately
# False: strict mode requires every nested object to enumerate its
# properties with ``additionalProperties: false``, which is impossible
# for the free-form ``ui_intent`` props tree the protocol mandates (the
# device UI vocabulary must stay open-ended, not schema-frozen). The
# schema therefore only *guides* the model; the hard security boundary
# stays local — ``AgentDecision`` validation plus ``validate_device_ui_tree``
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
        decision.ui_intent = validate_device_ui_tree(
            build_snapshot(decision.ui_intent, decision.message)
        )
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
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        transport: httpx.AsyncBaseTransport | None = None,
        publish_base_url: str | None = None,
    ) -> None:
        self.timeout = _validate_timeout(timeout)
        self.max_tokens = _validate_bound(max_tokens, MAX_OUTPUT_TOKENS, "max_tokens")
        self.max_concurrency = _validate_bound(max_concurrency, 32, "max_concurrency")
        self._in_flight = 0
        self._client = httpx.AsyncClient(timeout=self.timeout, transport=transport)
        # 页面制品发布通道：与模型共用注入的 transport（测试注入一致性），
        # 生命周期随 provider：aclose 一并释放
        self._publisher = (
            ArtifactPublisher(publish_base_url, timeout=self.timeout, transport=transport)
            if publish_base_url else None
        )
        self._engine_ref: dict[str, Any] | None = None
        self._engine_failed = False

    async def _engine_envelope(self, request: AgentRequest) -> dict[str, Any] | None:
        """锁定三维引擎的生成侧引用（G0 引擎锁定接入生成通道）。

        page.render 授权时把 vendored Three.js 发布为版本化制品（内容寻址
        幂等，版本稳定），返回注入 envelope 的相对 import 说明符——页面
        制品与引擎制品同源于枢 ``/artifacts/``，相对路径与设备可达地址
        （10.0.2.2 / 局域网 IP）无关。发布失败仅关闭本次引擎能力并降级
        为纯内联页面，不影响文本决策。
        """
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            return None
        if self._publisher is None or self._engine_failed:
            return None
        if self._engine_ref is None:
            try:
                ref = await self._publisher.publish(
                    threejs.ENGINE_ARTIFACT_ID,
                    threejs.engine_bytes().decode("utf-8"),
                    content_type=threejs.ENGINE_CONTENT_TYPE,
                )
            except ArtifactPublishError as exc:
                logger.error(
                    "engine artifact publish failed (%s); 3D import disabled",
                    str(exc),
                )
                self._engine_failed = True
                return None
            self._engine_ref = {
                "name": "three.js",
                "revision": threejs.ENGINE_REVISION,
                "import": f"../{ref['artifact_id']}/v{ref['version']}",
            }
        return self._engine_ref

    async def decide(self, request: AgentRequest) -> AgentDecision:
        # Atomic on the serving loop: no await between admission and increment.
        # No semaphore waiters, retries, or unbounded admission queue.
        if self._in_flight >= self.max_concurrency:
            raise AgentUnavailable("model provider concurrency limit reached")
        self._in_flight += 1
        try:
            async with asyncio.timeout(self.timeout):
                return await self._decide(request)
        except TimeoutError as exc:
            logger.error(
                "model provider %s request failed with %s",
                type(self).__name__, type(exc).__name__,
            )
            raise AgentUnavailable("model provider unreachable") from exc
        finally:
            # CancelledError propagates unchanged, also releasing admission.
            self._in_flight -= 1

    async def _decide(self, request: AgentRequest) -> AgentDecision:
        raise NotImplementedError

    async def _post_json(
        self, url: str, headers: dict[str, str], payload: dict[str, Any]
    ) -> Any:
        try:
            response = await self._client.post(url, json=payload, headers=headers)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # Class names only: transport exceptions can embed URLs and
            # request bodies must never reach the logs.
            logger.error(
                "model provider %s request failed with %s",
                type(self).__name__,
                type(exc).__name__,
            )
            raise AgentUnavailable("model provider unreachable") from exc
        if response.status_code != 200:
            # Status-only evidence: the dual-QEMU acceptance verifies a real
            # provider failure from this line. Never log the endpoint,
            # headers or response body.
            logger.error(
                "model provider %s request failed with HTTP%s",
                type(self).__name__, response.status_code,
            )
            raise AgentUnavailable(
                f"model provider returned HTTP {response.status_code}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise AgentUnavailable("model provider returned invalid JSON") from exc

    def _truncated(self, request: AgentRequest) -> None:
        # Distinguish a real HTTP 200 token-limit stop from unreachable/429
        # failures without recording content. Live contracts require this
        # evidence; an arbitrary AgentUnavailable is never a truncation PASS.
        logger.info("model response rejected %s", json.dumps({
            "name": type(self).__name__, "model": self.model,
            "session_id": request.session_id, "run_id": request.run_id,
            "http_status": 200, "reason": "output_truncated",
        }, sort_keys=True))
        raise AgentUnavailable("model provider response was truncated")

    async def _decision(self, payload: Any, request: AgentRequest) -> AgentDecision:
        decision = _validated_decision(payload, request)
        draft = payload.get("page_draft") if isinstance(payload, dict) else None
        if draft is not None:
            decision = await self._attach_page_artifact(draft, decision, request)
        # A validated real HTTP response, not an offline runtime echo. Hash the
        # UI for acceptance correlation without logging user/response content.
        ui_hash = hashlib.sha256(json.dumps(
            build_snapshot(decision.ui_intent, decision.message), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        ).encode()).hexdigest()
        logger.info("model decision verified %s", json.dumps({
            "name": type(self).__name__, "model": self.model,
            "session_id": decision.session_id, "run_id": decision.run_id,
            "artifact_published": decision.artifact_request is not None,
            "ui_sha256": ui_hash, "http_status": 200,
        }, sort_keys=True))
        return decision

    async def _attach_page_artifact(
        self, draft: Any, decision: AgentDecision, request: AgentRequest,
    ) -> AgentDecision:
        """把模型页面草稿发布为枢侧版本化制品，并在决策中回引引用。

        任何失败（能力未授权、草稿无效、超尺寸、发布失败）都降级为纯文本
        决策：页面生成失败不是服务故障，绝不抛 AgentUnavailable。草稿
        原文只存在于本方法内，不进入 AgentDecision，也不进入日志。
        """
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            logger.info("page draft dropped: %s not granted", PAGE_RENDER_TOOL)
            return decision
        html = draft.get("html") if isinstance(draft, dict) else None
        if not isinstance(html, str) or not html.strip():
            logger.info("page draft dropped: empty or invalid html")
            return decision
        if len(html.encode("utf-8")) > MAX_PAGE_DRAFT_BYTES:
            logger.info("page draft dropped: exceeds size limit")
            return decision
        if self._publisher is None:
            logger.info("page draft dropped: no artifact publisher configured")
            return decision
        safe_run = re.sub(r"[^a-z0-9-]", "", request.run_id.lower())[:32]
        artifact_id = f"page-{safe_run or 'run'}"
        try:
            ref = await self._publisher.publish(artifact_id, html)
        except ArtifactPublishError as exc:
            logger.error(
                "artifact publish failed (%s); degrading to text-only decision",
                str(exc),
            )
            return decision
        decision.artifact_request = ArtifactRequest(artifact=ArtifactRef(**ref))
        return decision

    async def aclose(self) -> None:
        """Release the connection pool and the injected transport."""
        await self._client.aclose()
        if self._publisher is not None:
            await self._publisher.aclose()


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
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        thinking_disabled: bool = False,
        publish_base_url: str | None = None,
    ) -> None:
        if (api_key is None) == (auth_token is None):
            raise ValueError(
                "exactly one of api_key or auth_token is required"
            )
        if model == "glm-5.3" and thinking_disabled:
            raise ValueError("glm-5.3 always thinks; disabling thinking is unsupported")
        super().__init__(
            timeout=timeout, transport=transport,
            max_tokens=max_tokens, max_concurrency=max_concurrency,
            publish_base_url=publish_base_url,
        )
        self._api_key = api_key
        self._auth_token = auth_token
        self.model = model
        self.base_url = base_url.rstrip("/")
        # Some gateways reject tool_choice 'specified' when their models
        # run with thinking enabled; opting out keeps the forced tool
        # call path usable. Default False preserves official behavior.
        self.thinking_disabled = thinking_disabled

    async def _decide(self, request: AgentRequest) -> AgentDecision:
        engine = await self._engine_envelope(request)
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": _SYSTEM_PROMPT.format(
                components=", ".join(request.ui_catalog)
            ),
            "messages": [
                {"role": "user", "content": _user_content(request, engine)}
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
        if isinstance(body, dict) and body.get("stop_reason") == "max_tokens":
            self._truncated(request)
        content = body.get("content") if isinstance(body, dict) else None
        if not isinstance(content, list):
            raise AgentUnavailable("anthropic response has no content list")
        if any(not isinstance(block, dict) for block in content):
            raise AgentUnavailable("anthropic response has malformed content")
        decisions = [
            block for block in content
            if block.get("type") == "tool_use"
            and block.get("name") == EMIT_DECISION_TOOL_NAME
        ]
        if len(decisions) != 1:
            raise AgentUnavailable(
                "anthropic response must contain exactly one emit_decision tool_use block"
            )
        return await self._decision(decisions[0].get("input"), request)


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
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        publish_base_url: str | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout, transport=transport,
            max_tokens=max_tokens, max_concurrency=max_concurrency,
            publish_base_url=publish_base_url,
        )
        self._api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    async def _decide(self, request: AgentRequest) -> AgentDecision:
        engine = await self._engine_envelope(request)
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": _SYSTEM_PROMPT.format(
                        components=", ".join(request.ui_catalog)
                    ),
                },
                {"role": "user", "content": _user_content(request, engine)},
            ],
            "response_format": DECISION_RESPONSE_FORMAT,
            "max_completion_tokens": self.max_tokens,
        }
        headers = {"authorization": f"Bearer {self._api_key}"}
        body = await self._post_json(
            f"{self.base_url}/chat/completions", headers, payload
        )
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise AgentUnavailable("openai-compatible response has no choices")
        if len(choices) != 1 or not isinstance(choices[0], dict):
            raise AgentUnavailable("openai-compatible response has ambiguous choices")
        if choices[0].get("finish_reason") == "length":
            self._truncated(request)
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise AgentUnavailable("openai-compatible response has no content")
        try:
            decision_payload = json.loads(content)
        except ValueError as exc:
            raise AgentUnavailable(
                "openai-compatible response content is not valid JSON"
            ) from exc
        return await self._decision(decision_payload, request)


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


def _provider_from_genesis(
    config_path: str, transport: httpx.AsyncBaseTransport | None,
    limits: dict[str, Any], publish_base_url: str | None,
) -> AnthropicProvider:
    """Explicit opt-in to a local Genesis profile; never discover secrets.

    An explicit profile wins over inherited generic OPENAI_API_KEY settings.
    Credentials stay in the existing local OAuth file, not the repository.
    Errors name the configuration source but never include its contents.
    """
    try:
        config = tomllib.loads(Path(config_path).expanduser().read_text())
        llm = config["llm"]
        profile_id = os.environ.get("XUANJI_GENESIS_PROFILE") or llm["default_provider_profile"]
        profile = next(p for p in llm["providers"] if p["id"] == profile_id)
        if profile["provider"] != "anthropic" or profile["auth_mode"] != "oauth":
            raise ValueError("unsupported Genesis provider authentication")
        oauth_path = Path(profile["oauth_file"]).expanduser()
        if not oauth_path.is_absolute():
            oauth_path = Path(config_path).expanduser().parent / oauth_path
        credential = json.loads(oauth_path.read_text())["anthropic"]
        token = credential["access"]
        if credential["type"] != "oauth" or not isinstance(token, str) or not token.strip():
            raise ValueError("invalid Genesis OAuth credential")
        model = os.environ.get("XUANJI_ANTHROPIC_MODEL") or profile["default_model"]
        base_url = profile["base_url"]
        if not isinstance(model, str) or not model.strip():
            raise ValueError("invalid Genesis model")
        url = httpx.URL(base_url)
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
            raise ValueError("invalid Genesis endpoint")
    except (OSError, ValueError, KeyError, TypeError, StopIteration, httpx.InvalidURL):
        raise ValueError("XUANJI_GENESIS_CONFIG has no usable Anthropic OAuth profile") from None
    # Preserve the selected model's native thinking behavior. In particular,
    # GLM-5.3 always thinks and rejects a disabled-thinking request. Models
    # that require opt-out for forced tool use can configure it explicitly.
    flag = _parse_env_flag("XUANJI_ANTHROPIC_DISABLE_THINKING")
    return AnthropicProvider(
        auth_token=token, model=model, base_url=base_url, transport=transport,
        thinking_disabled=bool(flag), publish_base_url=publish_base_url, **limits,
    )


def provider_from_env(
    transport: httpx.AsyncBaseTransport | None = None,
) -> _ModelProvider | None:
    """Build a provider from explicit environment configuration.

    Returns ``None`` when no credential is configured — the caller keeps
    the runtime offline and ``AgentRuntime`` serves its deterministic
    fallback. By default credentials come only from the environment.
    XUANJI_GENESIS_CONFIG explicitly opts into an existing local Genesis
    Anthropic OAuth profile, taking precedence over inherited credentials.
    No configuration or credential file is ever auto-discovered; credential
    values never reach the logs.

    Anthropic gateways configured the Claude Code way publish
    ``ANTHROPIC_AUTH_TOKEN`` (Bearer auth) instead of an API key; the
    token takes precedence when both are present, matching the Anthropic
    SDK's own ordering. ``transport`` is an injection point for tests.
    """
    limits = _provider_limits_from_env()
    # 页面制品发布通道（G1）：默认指向本机枢的制品端点；设为空字符串可
    # 显式禁用（降级为纯文本决策）。发布失败不会影响文本回答。
    publish_raw = os.environ.get("SHU_ARTIFACT_API_URL", DEFAULT_PUBLISH_BASE_URL)
    publish_base_url = publish_raw.strip() or None
    genesis_config = os.environ.get("XUANJI_GENESIS_CONFIG")
    if genesis_config:
        return _provider_from_genesis(
            genesis_config, transport, limits, publish_base_url
        )
    anthropic_token = os.environ.get(
        "XUANJI_ANTHROPIC_AUTH_TOKEN"
    ) or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    anthropic_key = os.environ.get(
        "XUANJI_ANTHROPIC_API_KEY"
    ) or os.environ.get("ANTHROPIC_API_KEY")
    if anthropic_token or anthropic_key:
        # Claude Code style configuration sets ANTHROPIC_BASE_URL /
        # ANTHROPIC_MODEL in the environment (e.g. a DeepSeek gateway);
        # honour those standard names so the harness reuses the same
        # provider the developer already runs. XUANJI_* wins when present.
        model = (
            os.environ.get("XUANJI_ANTHROPIC_MODEL")
            or os.environ.get("ANTHROPIC_MODEL")
            or DEFAULT_ANTHROPIC_MODEL
        )
        base_url = (
            os.environ.get("XUANJI_ANTHROPIC_BASE_URL")
            or os.environ.get("ANTHROPIC_BASE_URL")
            or DEFAULT_ANTHROPIC_BASE_URL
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
                publish_base_url=publish_base_url, **limits,
            )
        return AnthropicProvider(
            api_key=anthropic_key,
            model=model,
            base_url=base_url,
            transport=transport,
            thinking_disabled=thinking_disabled,
            publish_base_url=publish_base_url, **limits,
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
            publish_base_url=publish_base_url, **limits,
        )
    return None
