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
import copy
import hashlib
import math
import json
import logging
import os
from collections import OrderedDict
from pathlib import Path
import time
import tomllib
from typing import Any

import httpx
from pydantic import ValidationError

from . import a2ui_host, a2ui_wire, profiles
from .agent_runtime import AgentUnavailable
from .artifact_publisher import ArtifactPublishError, ArtifactPublisher
from .contracts import AgentDecision, AgentRequest, ArtifactRef, ArtifactRequest
from .page_assets import (
    page_artifact_id,
    publish_engine_ref,
    publish_renderer_ref,
    publish_theme_ref,
)
from .provenance import ProvenanceLog, contract_record
from .ui import CATALOG_ID, MAX_PROP_CHARS, build_snapshot, validate_surface
from .web_runtime import a2ui, card_template
from .web_runtime.a2ui import theme as a2ui_theme
from .web_runtime.threejs import scene_template

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 20.0
# Generation ceiling, including native reasoning where the gateway counts it.
# The device UI byte/node/text limits are independent and remain unchanged.
MAX_OUTPUT_TOKENS = 128 * 1024
DEFAULT_MAX_TOKENS = MAX_OUTPUT_TOKENS
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_PUBLISH_BASE_URL = "http://127.0.0.1:8000"
# 生成 provenance：每行一条 JSON 的 append-only 日志；空字符串显式禁用。
DEFAULT_PROVENANCE_LOG = "xuanji-provenance.jsonl"
# 页面生成能力开关（G1）：仅当请求的 allowed_tools 携带 page.render 时，
# 模型的 page_draft 才会被发布为版本化制品；未授权时草稿被直接丢弃
PAGE_RENDER_TOOL = "page.render"
MAX_PAGE_DRAFT_BYTES = 2 * 1024 * 1024
# 多轮场景编辑：provider 按 session 记住的上一轮 scene_spec 基线上限。
# 每个 session 只存一份最新 spec，超过容量的最旧 session 被淘汰。
MAX_TRACKED_SCENE_SESSIONS = 32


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

# 默认 profile 在导入时解析一次（含 manifest + system.md 的内容哈希）。
# 模块级别名保留给测试与工具（generate-page --prompt-file）覆盖。
_DEFAULT_PROFILE = profiles.resolve_profile(None)
_SYSTEM_PROMPT = _DEFAULT_PROFILE.system_prompt


# The shared shape both providers constrain the model with: the
# ``AgentDecision`` DTO from Task 1.
_DECISION_SCHEMA_PROPERTIES: dict[str, Any] = {
    "session_id": {"type": "string"},
    "run_id": {"type": "string"},
    "message": {"type": "string"},
    "surface": {
        "type": ["object", "null"],
        "description": (
            "Optional A2UI v1.0 inline surface payload: a flat components "
            "adjacency list plus a dataModel, constrained to the device "
            "catalog (xuanji/display@1). Omit for pure-text answers; the "
            "shell renders a deterministic message panel."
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
    "scene_spec": {
        "type": ["object", "null"],
        "description": (
            "Data-only 3D scene spec for the trusted page template; only "
            "when the envelope contains page_template. Conform to "
            "page_template.spec_schema. Never contain HTML, JavaScript, "
            "CSS, URLs or code. When the envelope contains "
            "scene_spec_previous, modify that baseline incrementally and "
            "emit the complete updated spec."
        ),
    },
    "card_spec": {
        "type": ["object", "null"],
        "description": (
            "Data-only 2D card spec for the trusted card templates; only "
            "when the envelope contains card_template. Exactly two fields: "
            "template (one of card_template.templates[].name) and data (an "
            "object conforming to that template's spec_schema). Never "
            "contain HTML, JavaScript, CSS, URLs or code."
        ),
        "properties": {
            "template": {"type": "string"},
            "data": {"type": "object"},
        },
        "required": ["template", "data"],
        "additionalProperties": False,
    },
    "a2ui_surface": {
        "type": ["object", "null"],
        "description": (
            "Official A2UI v1.0 2D UI rendered by the vendored A2UI SDK "
            "renderer; only when the envelope contains a2ui_catalog. "
            "Fields: theme (optional theme id from a2ui_catalog.themes, "
            "default 'luckin-dark', or null for official default theme), "
            "layout ('card' or 'full', default 'card'), components (non-empty "
            "flat array of official A2UI v1.0 components with an id='root' "
            "entry using only components in a2ui_catalog.components), and "
            "optional dataModel (JSON object)."
        ),
        "properties": {
            "theme": {"type": ["string", "null"]},
            "layout": {"type": "string", "enum": ["card", "full"]},
            "components": {"type": "array"},
            "dataModel": {"type": ["object", "null"]},
        },
        "required": ["components"],
        "additionalProperties": False,
    },
}
_REQUIRED_FIELDS = ["session_id", "run_id", "message"]


def _surface_tool_schema(_ui_catalog: list[str] | None = None) -> dict[str, Any]:
    """The minimal shell fallback surface schema (``TextPanel`` only).

    Rich 2D UI uses ``a2ui_surface`` (official A2UI v1.0 18-component basic
    catalog). Shell ``surface`` only retains ``TextPanel`` for system
    notices / pure-text fallback.
    """
    return {
        "type": ["object", "null"],
        "description": (
            "Optional minimal shell notice surface (TextPanel only). Omit "
            "(null) for pure-text answers or when emitting a2ui_surface / "
            "card_spec / scene_spec / page_draft."
        ),
        "properties": {
            "surfaceId": {"type": "string"},
            "catalogId": {"type": "string", "const": CATALOG_ID},
            "components": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "component": {
                            "type": "object",
                            "properties": {
                                "type": {
                                    "type": "string",
                                    "enum": ["TextPanel"],
                                    "description": "Minimal shell notice panel.",
                                },
                                "text": {"type": "string", "maxLength": MAX_PROP_CHARS},
                            },
                            "additionalProperties": False,
                        },
                    },
                    "required": ["id", "component"],
                    "additionalProperties": False,
                },
            },
            "dataModel": {"type": ["object", "null"]},
        },
        "required": ["surfaceId", "catalogId", "components"],
        "additionalProperties": False,
    }

EMIT_DECISION_TOOL_NAME = "emit_decision"


def _user_content(
    request: AgentRequest, engine: dict[str, Any] | None = None,
    template: dict[str, Any] | None = None,
    previous_spec: dict[str, Any] | None = None,
    card_templates: list[dict[str, Any]] | None = None,
    a2ui_catalog: dict[str, Any] | None = None,
) -> str:
    """The JSON envelope the model actually reads the IDs from.

    Real-model smoke showed that sending only the raw text leaves the
    model inventing placeholder IDs (session_1/run_1); the envelope puts
    the authoritative session_id/run_id (plus text and, when present,
    allowed_tools and ui_catalog) where the model can quote them.

    ``engine``（page_engine 字段）是锁定三维引擎的生成侧引用：相对
    import 说明符 + 版本，供 3D 页面草稿使用（见 _engine_envelope）。
    ``template``（page_template 字段）是受信场景模板的名称/版本与
    scene_spec schema，仅在页面能力与引擎可用时下发。
    ``card_templates``（card_template.templates 字段）是受信 2D 卡片模板
    目录：每个条目含 name/version/spec_schema/example_spec，零 JS、不依
    赖引擎制品，只要页面能力与制品通道可用就下发；模型按请求域选择
    card_spec.template。
    ``a2ui_catalog``（a2ui_catalog 字段）是官方 A2UI v1.0 18 组件目录与
    白名单主题 ID（供模型产出 ``a2ui_surface``）。
    ``previous_spec``（scene_spec_previous 字段）是同一 session 上一轮
    已上屏的 scene_spec 基线：修改类请求以它为部件清单做增量修改，
    只在 page_template 同场下发（没有模板就没有 scene_spec 语义）。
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
    if template is not None:
        envelope["page_template"] = template
    if card_templates:
        envelope["card_template"] = {"templates": card_templates}
    if a2ui_catalog is not None:
        envelope["a2ui_catalog"] = a2ui_catalog
    if template is not None and previous_spec is not None:
        envelope["scene_spec_previous"] = previous_spec
    return json.dumps(envelope, ensure_ascii=False)


def _emit_decision_tool(ui_catalog: list[str]) -> dict[str, Any]:
    """Anthropic tool definition: ``tool_choice`` in ``decide`` forces the
    model to answer through this tool and nothing else.

    ``surface`` is pinned to the A2UI v1.0 inline payload shape with a
    component ``type`` enum drawn from the request's catalog — the
    structure is explicit so the model has no reason to invent an alias.
    Local catalog validation remains the security boundary, not the
    schema.
    """
    tool = {
        "name": EMIT_DECISION_TOOL_NAME,
        "description": "Emit the agent decision for the current request.",
        "input_schema": {
            "type": "object",
            "properties": {
                **_DECISION_SCHEMA_PROPERTIES,
                "surface": _surface_tool_schema(ui_catalog),
            },
            "required": _REQUIRED_FIELDS,
        },
    }
    return tool

# OpenAI-compatible structured output: the message content must be JSON
# conforming to the AgentDecision schema. ``strict`` is deliberately
# False: strict mode requires every nested object to enumerate its
# properties with ``additionalProperties: false``, which is impossible
# for the open-ended dataModel the A2UI surface payload carries. The
# schema therefore only *guides* the model; the hard security boundary
# stays local — ``AgentDecision`` validation plus catalog-based
# ``validate_surface`` enforcement in ``_validated_decision`` reject
# anything the device cannot render.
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
        # 仅记原因摘要（不含 payload 内容），受控降级时 e2e 可定位。
        logger.error("model decision rejected by AgentDecision schema: %s",
                     str(exc).replace("\n", " ")[:200])
        raise AgentUnavailable(
            "model decision failed AgentDecision validation",
            code="invalid_response",
        ) from exc
    if (
        decision.session_id != request.session_id
        or decision.run_id != request.run_id
    ):
        logger.error("model decision belongs to session=%r run=%r, expected "
                     "session=%r run=%r", decision.session_id, decision.run_id,
                     request.session_id, request.run_id)
        raise AgentUnavailable(
            "model decision does not belong to the originating request",
            code="contract_mismatch",
        )
    try:
        if decision.surface is not None:
            decision.surface = validate_surface(decision.surface)
    except ValueError as exc:
        logger.error("model decision surface not catalog-conformant: %s",
                     str(exc)[:200])
        raise AgentUnavailable(
            "model decision surface is not catalog-conformant",
            code="invalid_response",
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
        system_prompt: str | None = None,
        profile: profiles.GenerationProfile | None = None,
        provenance_log: str | Path | None = None,
    ) -> None:
        if system_prompt is not None and not isinstance(system_prompt, str):
            raise ValueError("system_prompt must be a string")
        if profile is not None and not isinstance(profile, profiles.GenerationProfile):
            raise ValueError("profile must be a GenerationProfile")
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
        self._renderer_ref: dict[str, Any] | None = None
        self._theme_refs: dict[str, dict[str, Any]] = {}
        self._engine_failed = False
        self._renderer_failed = False
        # 多轮场景编辑轻路线：同一 session 上一轮成功发布的 scene_spec
        # （normalize 后的）。worker 常驻，同 session 下一轮请求注入
        # envelope，模型基于上一轮部件清单做增量修改。容量有界：超限
        # 淘汰最旧 session，worker 重启丢失后回到无基线的首轮行为。
        self._scene_specs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # 生成侧覆盖（prompt-lab / A-B 调优）；None 用默认 profile。
        self._system_prompt_override = system_prompt
        self._profile = profile
        self._provenance = (
            ProvenanceLog(provenance_log)
            if provenance_log is not None and str(provenance_log).strip()
            else None
        )

    def _system_prompt(self, request: AgentRequest) -> str:
        if self._system_prompt_override is not None:
            template = self._system_prompt_override
        elif self._profile is not None:
            template = self._profile.system_prompt
        else:
            # 默认：模块常量（保持 generate-page --prompt-file 覆盖可用）。
            template = _SYSTEM_PROMPT
        return profiles.render_system_prompt(request.ui_catalog, template)

    def _profile_meta(self) -> profiles.GenerationProfile:
        return self._profile or _DEFAULT_PROFILE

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
            ref = await publish_engine_ref(self._publisher)
            if ref is None:
                logger.error(
                    "engine artifact publish failed; 3D import disabled")
                self._engine_failed = True
                return None
            self._engine_ref = ref
        return self._engine_ref

    async def _renderer_import(self) -> dict[str, Any] | None:
        """发布锁定的 A2UI 渲染器制品并返回页面 import 引用（2D/3D 共用）。

        与引擎制品独立缓存失败状态：即使无 3D 引擎或引擎发布失败，官方
        A2UI v1.0 2D 页面仍可正常发布。
        """
        if self._publisher is None or self._renderer_failed:
            return None
        if self._renderer_ref is None:
            ref = await publish_renderer_ref(self._publisher)
            if ref is None:
                logger.error(
                    "renderer artifact publish failed; A2UI host import disabled")
                self._renderer_failed = True
                return None
            self._renderer_ref = ref
        return self._renderer_ref

    async def _theme_ref(self, theme_id: str) -> dict[str, Any] | None:
        if self._publisher is None:
            return None
        cached = self._theme_refs.get(theme_id)
        if cached is not None:
            return cached
        ref = await publish_theme_ref(self._publisher, theme_id)
        if ref is not None:
            self._theme_refs[theme_id] = ref
        return ref

    async def _a2ui_envelope(self, request: AgentRequest) -> dict[str, Any] | None:
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            return None
        if self._publisher is None:
            return None
        renderer = await self._renderer_import()
        if renderer is None:
            return None
        return {
            "protocol_version": a2ui.PROTOCOL_VERSION,
            "catalog_id": a2ui.CATALOG_ID,
            "components": sorted(a2ui.BASIC_CATALOG_COMPONENTS),
            "themes": sorted(a2ui_theme.THEME_IDS),
            "default_theme": a2ui_wire.DEFAULT_THEME_ID,
        }

    async def _page_envelope(
        self, request: AgentRequest,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None,
               list[dict[str, Any]] | None, dict[str, Any] | None]:
        """引擎引用 + 受信场景模板 + 2D 卡片模板目录 + 官方 A2UI 目录。"""
        engine = await self._engine_envelope(request)
        scene = scene_template.template_envelope() if engine is not None else None
        a2ui_env = await self._a2ui_envelope(request)
        return engine, scene, self._card_envelope(request), a2ui_env

    def _card_envelope(self, request: AgentRequest) -> list[dict[str, Any]] | None:
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            return None
        if self._publisher is None:
            return None
        return card_template.template_catalog()

    def _previous_spec(self, request: AgentRequest) -> dict[str, Any] | None:
        """上一轮 scene_spec 基线：显式字段优先，其次 session 记忆。

        显式传入的基线先做本地校验——无效 spec 不注入（宁可回到无
        基线的首轮行为，也不能把非法数据当部件清单喂给模型）。
        """
        explicit = request.scene_spec_previous
        if explicit is not None:
            try:
                return scene_template.validate_scene_spec(explicit)
            except ValueError as exc:
                logger.info(
                    "explicit scene_spec_previous dropped: %s", str(exc)[:160]
                )
        remembered = self._scene_specs.get(request.session_id)
        if remembered is not None:
            self._scene_specs.move_to_end(request.session_id)
            return copy.deepcopy(remembered)
        return None

    def _remember_spec(self, session_id: str, spec: dict[str, Any]) -> None:
        """记录本轮成功发布的 normalized spec，供同 session 下一轮注入。"""
        self._scene_specs[session_id] = copy.deepcopy(spec)
        self._scene_specs.move_to_end(session_id)
        while len(self._scene_specs) > MAX_TRACKED_SCENE_SESSIONS:
            self._scene_specs.popitem(last=False)

    async def decide(self, request: AgentRequest) -> AgentDecision:
        # Atomic on the serving loop: no await between admission and increment.
        # No semaphore waiters, retries, or unbounded admission queue.
        if self._in_flight >= self.max_concurrency:
            raise AgentUnavailable(
                "model provider concurrency limit reached", code="model_quota"
            )
        self._in_flight += 1
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.timeout):
                return await self._decide(request, started)
        except TimeoutError as exc:
            self._record_provenance(
                request, started, outcome="error",
                degrade_reason="timeout", page_kind="none")
            logger.error(
                "model provider %s request failed with %s",
                type(self).__name__, type(exc).__name__,
            )
            raise AgentUnavailable(
                "model provider unreachable", code="unreachable"
            ) from exc
        except AgentUnavailable:
            self._record_provenance(
                request, started, outcome="error",
                degrade_reason="provider_unavailable", page_kind="none")
            raise
        finally:
            # CancelledError propagates unchanged, also releasing admission.
            self._in_flight -= 1

    async def _decide(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        raise NotImplementedError

    async def _post_json(
        self, url: str, headers: dict[str, str], payload: dict[str, Any]
    ) -> Any:
        try:
            response = await self._client.post(url, json=payload, headers=headers)
        except TimeoutError as exc:
            logger.error("model provider %s request timed out", type(self).__name__)
            raise AgentUnavailable(
                "model provider request timed out", code="timeout"
            ) from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # Class names only: transport exceptions can embed URLs and
            # request bodies must never reach the logs.
            logger.error(
                "model provider %s request failed with %s",
                type(self).__name__,
                type(exc).__name__,
            )
            raise AgentUnavailable(
                "model provider unreachable", code="unreachable"
            ) from exc
        if response.status_code != 200:
            # Status-only evidence: the dual-QEMU acceptance verifies a real
            # provider failure from this line. Never log the endpoint,
            # headers or response body.
            logger.error(
                "model provider %s request failed with HTTP%s",
                type(self).__name__, response.status_code,
            )
            if response.status_code in (429, 403):
                raise AgentUnavailable(
                    f"model provider returned HTTP {response.status_code}",
                    code="model_quota",
                )
            raise AgentUnavailable(
                f"model provider returned HTTP {response.status_code}",
                code="unreachable",
            )
        try:
            return response.json()
        except ValueError as exc:
            logger.error("model provider response is not valid JSON: %s",
                         str(exc)[:200])
            raise AgentUnavailable(
                "model provider returned invalid JSON", code="invalid_response"
            ) from exc

    def _truncated(self, request: AgentRequest) -> None:
        # Distinguish a real HTTP 200 token-limit stop from unreachable/429
        # failures without recording content. Live contracts require this
        # evidence; an arbitrary AgentUnavailable is never a truncation PASS.
        logger.info("model response rejected %s", json.dumps({
            "name": type(self).__name__, "model": self.model,
            "session_id": request.session_id, "run_id": request.run_id,
            "http_status": 200, "reason": "output_truncated",
        }, sort_keys=True))
        raise AgentUnavailable(
            "model provider response was truncated", code="invalid_response"
        )

    async def _decision(
        self, payload: Any, request: AgentRequest, started: float, *,
        template: dict[str, Any] | None = None,
        engine: dict[str, Any] | None = None,
        prompt_sha256: str | None = None,
    ) -> AgentDecision:
        decision = _validated_decision(payload, request)
        scene = payload.get("scene_spec") if isinstance(payload, dict) else None
        draft = None
        card = None
        a2ui_spec = None
        page_kind = "none"
        degrade_reason: str | None = None
        if scene is not None:
            decision, reason = await self._attach_scene_artifact(
                scene, decision, request)
            if reason is None:
                page_kind = "scene"
            else:
                degrade_reason = reason
        if page_kind == "none":
            card = (payload.get("card_spec")
                    if isinstance(payload, dict) else None)
            if card is not None:
                decision, reason = await self._attach_card_artifact(
                    card, decision, request)
                if reason is None:
                    page_kind = "card"
                elif degrade_reason is None:
                    degrade_reason = reason
        if page_kind == "none":
            a2ui_spec = (payload.get("a2ui_surface")
                         if isinstance(payload, dict) else None)
            if a2ui_spec is not None:
                decision, reason = await self._attach_a2ui_artifact(
                    a2ui_spec, decision, request)
                if reason is None:
                    page_kind = "a2ui"
                elif degrade_reason is None:
                    degrade_reason = reason
        if page_kind == "none":
            draft = (payload.get("page_draft")
                     if isinstance(payload, dict) else None)
            if draft is not None:
                decision, reason = await self._attach_page_artifact(
                    draft, decision, request)
                if reason is None:
                    page_kind = "html"
                elif degrade_reason is None:
                    degrade_reason = reason
        # A validated real HTTP response, not an offline runtime echo. Hash the
        # UI for acceptance correlation without logging user/response content.
        ui_hash = hashlib.sha256(json.dumps(
            build_snapshot(decision.surface, decision.message), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        ).encode()).hexdigest()
        logger.info("model decision verified %s", json.dumps({
            "name": type(self).__name__, "model": self.model,
            "session_id": decision.session_id, "run_id": decision.run_id,
            "artifact_published": decision.artifact_request is not None,
            "page_kind": page_kind,
            "ui_sha256": ui_hash, "http_status": 200,
        }, sort_keys=True))
        # 只记录生成尝试：已发布、模型给出 scene_spec/card_spec/a2ui_surface/page_draft 但被降级。
        # 纯文本回答不占用 provenance 日志（模型失败另由 decide 记录）。
        if (page_kind != "none" or scene is not None
                or card is not None or a2ui_spec is not None
                or draft is not None):
            self._record_provenance(
                request, started,
                outcome="published" if page_kind != "none" else "text_only",
                degrade_reason=degrade_reason, page_kind=page_kind,
                decision=decision, template=template, engine=engine,
                prompt_sha256=prompt_sha256,
            )
        return decision

    def _record_provenance(
        self, request: AgentRequest, started: float, *,
        outcome: str, degrade_reason: str | None, page_kind: str,
        decision: AgentDecision | None = None,
        template: dict[str, Any] | None = None,
        engine: dict[str, Any] | None = None,
        prompt_sha256: str | None = None,
    ) -> None:
        """Write one content-free generation record (best-effort)."""
        if self._provenance is None:
            return
        try:
            profile = self._profile_meta()
            artifact = None
            if (decision is not None and page_kind != "none"
                    and decision.artifact_request is not None):
                artifact = decision.artifact_request.artifact.model_dump()
            contract = contract_record(template, engine)
            prompt_hash = prompt_sha256 or hashlib.sha256(
                self._system_prompt(request).encode("utf-8")).hexdigest()
            self._provenance.record({
                "event": "generation",
                "run_id": request.run_id,
                "session_id": request.session_id,
                "device_id": request.device_id,
                "outcome": outcome,
                "degrade_reason": degrade_reason,
                "page_kind": page_kind,
                "artifact": artifact,
                "profile": {
                    "id": profile.id,
                    "version": profile.version,
                    "integrity": profile.integrity,
                },
                # 调优覆盖（prompt-lab / --prompt-file）时提示词已不是 profile
                # 原文；如实标记，避免 provenance 把覆盖结果归到 profile pin。
                "prompt_override": (
                    self._system_prompt_override is not None
                    or _SYSTEM_PROMPT != _DEFAULT_PROFILE.system_prompt
                ),
                "contract": contract,
                "model": {
                    "provider": type(self).__name__, "name": self.model,
                },
                "prompt_sha256": prompt_hash,
                "input_sha256": hashlib.sha256(
                    request.text.encode("utf-8")).hexdigest(),
                "duration_ms": round((time.monotonic() - started) * 1000),
            })
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            # Record building must never fail a decision; ProvenanceLog
            # already swallows write errors.
            logger.warning(
                "provenance record dropped (%s)", type(exc).__name__)

    async def _attach_scene_artifact(
        self, spec: Any, decision: AgentDecision, request: AgentRequest,
    ) -> tuple[AgentDecision, str | None]:
        """把数据型 scene_spec 交给受信模板构建并发布页面制品。

        模板运行时与 spec 一起打进页面制品；成功返回 ``(decision, None)``，
        失败（未授权、spec 无效、引擎不可用、发布失败）返回降级原因字符串，
        由调用方回退到 ``page_draft`` 或纯文本。spec 原文不进入决策、日志、
        provenance 或异常文本。
        """
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            logger.info("scene spec dropped: %s not granted", PAGE_RENDER_TOOL)
            return decision, "not_granted"
        if self._publisher is None:
            logger.info("scene spec dropped: no artifact publisher configured")
            return decision, "no_publisher"
        if self._engine_ref is None:
            logger.info("scene spec dropped: locked engine unavailable")
            return decision, "engine_unavailable"
        renderer = await self._renderer_import()
        if renderer is None:
            logger.info("scene spec dropped: renderer unavailable")
            return decision, "renderer_unavailable"
        try:
            normalized = scene_template.validate_scene_spec(spec)
            html = scene_template.build_scene_page_html(
                self._engine_ref["import"], renderer["import"], normalized)
        except ValueError as exc:
            logger.info("scene spec dropped: %s", str(exc)[:160])
            return decision, "invalid_spec"
        # 本轮成功发布的 normalized spec 成为同 session 下一轮的增量基线
        self._remember_spec(request.session_id, normalized)
        artifact_id = page_artifact_id(request.run_id)
        try:
            ref = await self._publisher.publish(artifact_id, html)
        except ArtifactPublishError as exc:
            logger.error(
                "scene artifact publish failed (%s); degrading",
                str(exc),
            )
            return decision, "publish_failed"
        decision.artifact_request = ArtifactRequest(artifact=ArtifactRef(**ref))
        return decision, None

    async def _attach_card_artifact(
        self, card: Any, decision: AgentDecision, request: AgentRequest,
    ) -> tuple[AgentDecision, str | None]:
        """把数据型 card_spec 交给受信 2D 卡片模板构建并发布页面制品。

        与 _attach_scene_artifact 同语义但更轻：卡片零 JS，不需要引擎
        或渲染器制品。成功返回 ``(decision, None)``，失败（未授权、
        未知模板、spec 无效、发布失败）返回降级原因字符串，由调用方
        回退到 ``page_draft`` 或纯文本。spec 原文不进入决策、日志、
        provenance 或异常文本。
        """
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            logger.info("card spec dropped: %s not granted", PAGE_RENDER_TOOL)
            return decision, "not_granted"
        if self._publisher is None:
            logger.info("card spec dropped: no artifact publisher configured")
            return decision, "no_publisher"
        try:
            template = card_template.get_template(
                card.get("template") if isinstance(card, dict) else None)
            html = template.build_page_html(
                card.get("data") if isinstance(card, dict) else None)
        except ValueError as exc:
            logger.info("card spec dropped: %s", str(exc)[:160])
            return decision, "invalid_spec"
        artifact_id = page_artifact_id(request.run_id)
        try:
            ref = await self._publisher.publish(artifact_id, html)
        except ArtifactPublishError as exc:
            logger.error(
                "card artifact publish failed (%s); degrading",
                str(exc),
            )
            return decision, "publish_failed"
        decision.artifact_request = ArtifactRequest(artifact=ArtifactRef(**ref))
        return decision, None

    async def _attach_a2ui_artifact(
        self, spec: Any, decision: AgentDecision, request: AgentRequest,
    ) -> tuple[AgentDecision, str | None]:
        """把官方 A2UI v1.0 18 组件 ``a2ui_surface`` 编译并发布为 host 页制品。"""
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            logger.info("a2ui surface dropped: %s not granted", PAGE_RENDER_TOOL)
            return decision, "not_granted"
        if self._publisher is None:
            logger.info("a2ui surface dropped: no artifact publisher configured")
            return decision, "no_publisher"
        renderer = await self._renderer_import()
        if renderer is None:
            logger.info("a2ui surface dropped: renderer unavailable")
            return decision, "renderer_unavailable"
        try:
            messages, theme_id, card_max_width = a2ui_wire.compile_a2ui_surface(spec)
        except ValueError as exc:
            logger.info("a2ui surface dropped: %s", str(exc)[:160])
            return decision, "invalid_spec"
        theme_href = None
        if theme_id is not None:
            tref = await self._theme_ref(theme_id)
            if tref is not None:
                theme_href = tref["href"]
        try:
            html = a2ui_host.host_page_html(
                renderer["import"],
                card_max_width=card_max_width,
                theme_href=theme_href,
                initial_messages=messages,
            )
        except ValueError as exc:
            logger.info("a2ui surface host build failed: %s", str(exc)[:160])
            return decision, "invalid_spec"
        artifact_id = page_artifact_id(request.run_id)
        try:
            ref = await self._publisher.publish(artifact_id, html)
        except ArtifactPublishError as exc:
            logger.error(
                "a2ui artifact publish failed (%s); degrading",
                str(exc),
            )
            return decision, "publish_failed"
        decision.artifact_request = ArtifactRequest(artifact=ArtifactRef(**ref))
        return decision, None

    async def _attach_page_artifact(
        self, draft: Any, decision: AgentDecision, request: AgentRequest,
    ) -> tuple[AgentDecision, str | None]:
        """把模型页面草稿发布为枢侧版本化制品，并在决策中回引引用。

        任何失败（能力未授权、草稿无效、超尺寸、发布失败）都降级为纯文本
        决策：页面生成失败不是服务故障，绝不抛 AgentUnavailable。草稿
        原文只存在于本方法内，不进入 AgentDecision、provenance 或日志。
        """
        if PAGE_RENDER_TOOL not in request.allowed_tools:
            logger.info("page draft dropped: %s not granted", PAGE_RENDER_TOOL)
            return decision, "not_granted"
        html = draft.get("html") if isinstance(draft, dict) else None
        if not isinstance(html, str) or not html.strip():
            logger.info("page draft dropped: empty or invalid html")
            return decision, "empty_html"
        if len(html.encode("utf-8")) > MAX_PAGE_DRAFT_BYTES:
            logger.info("page draft dropped: exceeds size limit")
            return decision, "too_large"
        if self._publisher is None:
            logger.info("page draft dropped: no artifact publisher configured")
            return decision, "no_publisher"
        artifact_id = page_artifact_id(request.run_id)
        try:
            ref = await self._publisher.publish(artifact_id, html)
        except ArtifactPublishError as exc:
            logger.error(
                "artifact publish failed (%s); degrading to text-only decision",
                str(exc),
            )
            return decision, "publish_failed"
        decision.artifact_request = ArtifactRequest(artifact=ArtifactRef(**ref))
        return decision, None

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
        system_prompt: str | None = None,
        profile: profiles.GenerationProfile | None = None,
        provenance_log: str | Path | None = None,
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
            publish_base_url=publish_base_url, system_prompt=system_prompt,
            profile=profile, provenance_log=provenance_log,
        )
        self._api_key = api_key
        self._auth_token = auth_token
        self.model = model
        self.base_url = base_url.rstrip("/")
        # Some gateways reject tool_choice 'specified' when their models
        # run with thinking enabled; opting out keeps the forced tool
        # call path usable. Default False preserves official behavior.
        self.thinking_disabled = thinking_disabled

    async def _decide(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        engine, template, card_templates, a2ui_catalog = await self._page_envelope(request)
        previous_spec = self._previous_spec(request)
        system_prompt = self._system_prompt(request)
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system_prompt,
            "messages": [
                {"role": "user",
                 "content": _user_content(request, engine, template,
                                          previous_spec,
                                          card_templates=card_templates,
                                          a2ui_catalog=a2ui_catalog)}
            ],
            "tools": [_emit_decision_tool(request.ui_catalog)],
            "tool_choice": {
                "type": "tool",
                "name": EMIT_DECISION_TOOL_NAME,
            },
            # 默认 temperature=1 随机性大；强制工具调用下用确定性采样。
            "temperature": 0,
        }
        if self.thinking_disabled:
            payload["thinking"] = {"type": "disabled"}
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if self._auth_token is not None:
            headers["authorization"] = f"Bearer {self._auth_token}"
        else:
            headers["x-api-key"] = self._api_key
        # 部分兼容网关不完全执行 tool_choice，偶发返回纯文本而不调用
        # emit_decision；这是网关对 forced tool 的兼容缺口（temperature=0
        # 只能消除采样随机性，不能强制指令遵循，且实测网关未透传采样参
        # 数——同一 payload 两次回复文本不同）。重试时把纯文本回复回传并
        # 附加明确纠正指令，比盲发同一 payload 成功率高。
        decisions: list[dict[str, Any]] = []
        content: list[Any] | None = None
        for attempt in range(2):
            body = await self._post_json(
                f"{self.base_url}/v1/messages", headers, payload
            )
            if isinstance(body, dict) and body.get("stop_reason") == "max_tokens":
                self._truncated(request)
            content = body.get("content") if isinstance(body, dict) else None
            if not isinstance(content, list):
                logger.error("anthropic response has no content list; keys=%s",
                             sorted(body.keys()) if isinstance(body, dict) else type(body).__name__)
                raise AgentUnavailable(
                    "anthropic response has no content list", code="invalid_response"
                )
            if any(not isinstance(block, dict) for block in content):
                logger.error("anthropic response has malformed content blocks")
                raise AgentUnavailable(
                    "anthropic response has malformed content",
                    code="invalid_response",
                )
            decisions = [
                block for block in content
                if block.get("type") == "tool_use"
                and block.get("name") == EMIT_DECISION_TOOL_NAME
            ]
            if len(decisions) == 1:
                break
            text_preview = next((block.get("text", "")[:120]
                                 for block in content
                                 if isinstance(block, dict)
                                 and block.get("type") == "text"), "")
            logger.error("anthropic response tool_use count=%d; block types=%s; "
                         "attempt=%d; text_preview=%r", len(decisions),
                         sorted({block.get("type") for block in content
                                 if isinstance(block, dict)}), attempt + 1,
                         text_preview)
            if attempt == 0:
                logger.warning("anthropic response lacked emit_decision tool_use "
                               "despite tool_choice; retrying with corrective turn")
                payload = dict(payload)
                payload["messages"] = list(payload["messages"]) + [
                    {"role": "assistant",
                     "content": [block for block in content if isinstance(block, dict)]},
                    {"role": "user",
                     "content": "Your previous reply was plain text. That is not "
                                "acceptable: you must answer by calling the "
                                "emit_decision tool exactly once with the decision "
                                "as its input. Respond now with that tool call."},
                ]
                continue
            raise AgentUnavailable(
                "anthropic response must contain exactly one "
                "emit_decision tool_use block after a corrective retry",
                code="invalid_response",
            )
        return await self._decision(
            decisions[0].get("input"), request, started,
            template=template, engine=engine,
            prompt_sha256=hashlib.sha256(
                system_prompt.encode("utf-8")).hexdigest())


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
        system_prompt: str | None = None,
        profile: profiles.GenerationProfile | None = None,
        provenance_log: str | Path | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout, transport=transport,
            max_tokens=max_tokens, max_concurrency=max_concurrency,
            publish_base_url=publish_base_url, system_prompt=system_prompt,
            profile=profile, provenance_log=provenance_log,
        )
        self._api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    async def _decide(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        engine, template, card_templates, a2ui_catalog = await self._page_envelope(request)
        previous_spec = self._previous_spec(request)
        system_prompt = self._system_prompt(request)
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt,
                },
                {"role": "user",
                 "content": _user_content(request, engine, template,
                                          previous_spec,
                                          card_templates=card_templates,
                                          a2ui_catalog=a2ui_catalog)},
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
            raise AgentUnavailable(
                "openai-compatible response has no choices",
                code="invalid_response",
            )
        if len(choices) != 1 or not isinstance(choices[0], dict):
            raise AgentUnavailable(
                "openai-compatible response has ambiguous choices",
                code="invalid_response",
            )
        if choices[0].get("finish_reason") == "length":
            self._truncated(request)
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise AgentUnavailable(
                "openai-compatible response has no content",
                code="invalid_response",
            )
        try:
            decision_payload = json.loads(content)
        except ValueError as exc:
            raise AgentUnavailable(
                "openai-compatible response content is not valid JSON",
                code="invalid_response",
            ) from exc
        return await self._decision(
            decision_payload, request, started,
            template=template, engine=engine,
            prompt_sha256=hashlib.sha256(
                system_prompt.encode("utf-8")).hexdigest())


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


def _profile_from_env() -> profiles.GenerationProfile:
    """Resolve ``XUANJI_GEN_PROFILE`` (``"workbench"`` / ``"workbench:v2"``)."""
    ref = os.environ.get("XUANJI_GEN_PROFILE", "").strip() or None
    try:
        return profiles.resolve_profile(ref)
    except (ValueError, RuntimeError):
        raise ValueError("XUANJI_GEN_PROFILE is invalid") from None


def _provenance_path_from_env() -> str | None:
    """Provenance log path; empty string explicitly disables the log."""
    raw = os.environ.get("XUANJI_PROVENANCE_LOG", DEFAULT_PROVENANCE_LOG)
    return raw.strip() or None


def _provider_from_genesis(
    config_path: str, transport: httpx.AsyncBaseTransport | None,
    limits: dict[str, Any], publish_base_url: str | None,
    generation_profile: profiles.GenerationProfile,
    provenance_log: str | None,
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
        thinking_disabled=bool(flag), publish_base_url=publish_base_url,
        profile=generation_profile, provenance_log=provenance_log, **limits,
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
    profile = _profile_from_env()
    provenance_log = _provenance_path_from_env()
    genesis_config = os.environ.get("XUANJI_GENESIS_CONFIG")
    if genesis_config:
        return _provider_from_genesis(
            genesis_config, transport, limits, publish_base_url,
            generation_profile=profile, provenance_log=provenance_log,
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
                publish_base_url=publish_base_url,
                profile=profile, provenance_log=provenance_log, **limits,
            )
        return AnthropicProvider(
            api_key=anthropic_key,
            model=model,
            base_url=base_url,
            transport=transport,
            thinking_disabled=thinking_disabled,
            publish_base_url=publish_base_url,
            profile=profile, provenance_log=provenance_log, **limits,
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
            publish_base_url=publish_base_url,
            profile=profile, provenance_log=provenance_log, **limits,
        )
    return None
