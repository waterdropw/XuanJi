"""Agent decision runtime with an offline deterministic fallback.

``AgentRuntime`` runs inside the isolated agent worker process. With no
provider configured (``provider=None``) it answers every ``AgentRequest``
locally and deterministically — the same request always yields the same
message-only decision, so the vertical slice is verifiable with no
network, no API key and no model.

When a provider *is* configured its decision is used as-is. If the
provider is *unavailable* (timeout / quota / unreachable) the runtime
falls back to the same offline deterministic pipeline and marks the
decision (``fallback="offline"``) so the caller can surface the
degradation instead of an error UI. Non-availability failures (invalid
response, contract mismatch) still raise ``AgentUnavailable``: a broken
provider must not be hidden behind canned content.

Offline decisions are message-only (``surface=None``): the shell renders
deterministic message panels for pure-text answers, so no UI tree is
fabricated here (A2UI adjudication, docs/display-composition.md §8).

离线模式额外支持确定性的页面命令：输入命中
``demo_page.WORKBENCH_COMMAND_KEYWORDS`` 时发布受信场景模板 + 默认
scene spec 的三维工作台页（与模型 scene_spec 路径同一运行时），命中
``demo_page.PAGE_COMMAND_KEYWORDS`` 时发布内置 WebGL 立方体演示页。
两者都经枢侧制品托管并在决策中回引 ``artifact_request`` —— 全链路
（输入 → 决策 → 制品 → PageView → 交互）无需模型凭据即可验证。
发布失败降级为纯文本决策：页面生成失败不是服务故障。
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
from pathlib import Path
import time
from typing import Protocol

from .artifact_publisher import ArtifactPublishError, ArtifactPublisher
from .contracts import (
    AGENT_ERROR_CODES,
    AgentDecision,
    AgentRequest,
    ArtifactRef,
    ArtifactRequest,
    DECISION_PRODUCTS,
)
from .demo_page import (
    DEMO_PAGE_ARTIFACT_ID,
    DEMO_PAGE_HTML,
    card_demo_template,
    is_card_command,
    is_page_command,
    is_workbench_command,
    is_workbench_modify_command,
)
from .page_assets import page_artifact_id, publish_engine_ref, publish_renderer_ref
from .provenance import ProvenanceLog, contract_record
from .web_runtime import card_template
from .web_runtime.threejs import scene_template

logger = logging.getLogger(__name__)


# 模型服务不可用（环境性故障：超时/配额/不可达）→ 自动回退离线确定性
# 生成，并在决策上标记来源。其余 provider 失败（响应非法/契约不符）是
# 缺陷，仍抛 AgentUnavailable，不用确定性素材掩盖。
OFFLINE_FALLBACK_CODES = frozenset({"timeout", "model_quota", "unreachable"})


class AgentUnavailable(Exception):
    """No usable agent decision could be obtained from the worker.

    ``code`` is the structured degradation reason (timeout / model_quota /
    unreachable / invalid_response / contract_mismatch /
    / capability_unavailable). The Shu side uses it to classify the fallback
    UI and metrics instead of guessing from the message text. Callers that
    raise without a code get ``invalid_response`` as the safe default.
    """

    def __init__(self, message: str, *, code: str = "invalid_response") -> None:
        super().__init__(message)
        if code not in AGENT_ERROR_CODES:
            raise ValueError(f"unknown agent error code: {code!r}")
        self.code = code


class DecisionProvider(Protocol):
    """What Task 5 providers implement to plug into ``AgentRuntime``."""

    async def decide(self, request: AgentRequest) -> AgentDecision: ...


class AgentRuntime:
    """Turns an ``AgentRequest`` into an ``AgentDecision``.

    ``provider=None`` keeps the runtime fully offline and deterministic.
    """

    def __init__(
        self,
        provider: DecisionProvider | None = None,
        publisher: ArtifactPublisher | None = None,
        provenance_log: str | Path | None = None,
    ) -> None:
        self._provider = provider
        # 制品发布通道（G1）：离线模式的页面命令用它把演示页发布到枢；
        # 配置了 provider 时模型草稿的发布由 provider 自己的通道负责
        self._publisher = publisher
        # 离线生成同样记录出处（generator=offline、profile=null），
        # 写入失败不影响决策。
        self._provenance = (
            ProvenanceLog(provenance_log)
            if provenance_log is not None and str(provenance_log).strip()
            else None
        )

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
        if self._publisher is not None:
            await self._publisher.aclose()

    async def decide(self, request: AgentRequest) -> AgentDecision:
        if self._provider is None:
            started = time.monotonic()
            decision = await self._offline_decision(request, started)
            validate_negotiation(decision, request)
            return decision
        try:
            decision = await self._provider.decide(request)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code not in OFFLINE_FALLBACK_CODES:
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
                    "agent provider failed; no decision is available",
                    code=code if code in AGENT_ERROR_CODES else "unreachable",
                ) from exc
            # 环境性故障：模型不可用不改写成错误页，回退到与离线模式相同
            # 的确定性生成；决策带 fallback 标记，枢据此上屏降级提示。
            # 日志只含错误码，不含请求或凭据。
            logger.warning(
                "model provider unavailable (code=%s); falling back to "
                "offline deterministic generation", code,
            )
            decision = await self._offline_decision(request, time.monotonic())
            decision = decision.model_copy(update={
                "fallback": "offline",
                "fallback_reason": code,
            })
        validate_negotiation(decision, request)
        return decision

    async def _offline_decision(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        """Deterministic offline answers; page commands publish an artifact."""
        if is_workbench_command(request.text):
            return await self._workbench_scene_decision(request, started)
        if is_card_command(request.text):
            return await self._card_demo_decision(request, started)
        if is_page_command(request.text):
            return await self._demo_page_decision(request, started)
        return fallback_decision(request)

    async def _workbench_scene_decision(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        """发布受信场景模板 + spec 的工作台页（确定性，无模型）。

        默认使用内置能量核心场景；``SHU_WORKBENCH_SPEC_FILE`` 可指向一个
        数据型场景 fixture（如机房运维诊断），用于同模板的跨场景回归。
        修改类请求使用 ``initiallyExploded + 异常部件`` 的确定性变体，
        保证两轮页面哈希不同。
        """
        notice = fallback_decision(request)
        template = {
            "name": scene_template.TEMPLATE_NAME,
            "version": scene_template.TEMPLATE_VERSION,
            "spec_schema": scene_template.SPEC_SCHEMA,
        }
        if self._publisher is None:
            logger.info("workbench scene dropped: no artifact publisher")
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="no_publisher", template=template)
            return notice
        engine = await publish_engine_ref(self._publisher)
        if engine is None:
            logger.error("workbench scene dropped: engine publish failed")
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="engine_unavailable", template=template)
            return notice
        renderer = await publish_renderer_ref(self._publisher)
        if renderer is None:
            logger.error("workbench scene dropped: renderer publish failed")
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="renderer_unavailable", template=template)
            return notice
        spec_file = os.environ.get("SHU_WORKBENCH_SPEC_FILE", "").strip()
        if spec_file:
            try:
                spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.error(
                    "workbench spec fixture unreadable (%s); using default",
                    type(exc).__name__,
                )
                spec = copy.deepcopy(scene_template.DEFAULT_SPEC)
        else:
            spec = copy.deepcopy(scene_template.DEFAULT_SPEC)
        modified = is_workbench_modify_command(request.text)
        if modified:
            spec = copy.deepcopy(spec)
            title = str(spec.get("title") or "工作台")
            spec["title"] = title[:70] + " · 展开视图"
            spec["initiallyExploded"] = True
            parts = spec.get("parts") or []
            anomaly = next((part for part in parts
                            if isinstance(part, dict)
                            and part.get("id") == "core"), None)
            if anomaly is None:
                anomaly = next((part for part in parts
                                if isinstance(part, dict)
                                and not part.get("fixed")), None)
            if anomaly is not None:
                anomaly["color"] = "#ff5a4e"
                anomaly["emissive"] = "#ff5a4e"
                anomaly.setdefault("emissiveIntensity", 1.2)
        try:
            html = scene_template.build_scene_page_html(
                engine["import"], renderer["import"], spec)
            ref = await self._publisher.publish(
                page_artifact_id(request.run_id), html)
        except ValueError as exc:
            logger.error(
                "workbench scene publish failed (%s); answering with text",
                type(exc).__name__,
            )
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="invalid_spec", template=template)
            return notice
        except ArtifactPublishError as exc:
            logger.error(
                "workbench scene publish failed (%s); answering with text",
                type(exc).__name__,
            )
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="publish_failed", template=template,
                engine=engine)
            return notice
        decision = AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message=("三维工作台展开视图上屏成功（拾取/联动/爆炸）"
                     if modified else "三维工作台上屏成功（拾取/联动/爆炸）"),
            artifact_request=ArtifactRequest(artifact=ArtifactRef(**ref)),
        )
        self._record_provenance(
            request, started, outcome="published", page_kind="scene",
            degrade_reason=None, decision=decision, template=template,
            engine=engine)
        return decision

    async def _card_demo_decision(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        """按请求域发布受信 2D 卡片模板 + 参考数据（确定性，无模型）。

        与模型 card_spec 路径同一模板代码：验证「输入 → 模板校验 →
        制品发布 → PageView 上屏」全链路无需真实模型。制品按模板名
        内容寻址，同一构建的版本稳定（幂等发布）。
        """
        notice = fallback_decision(request)
        template = card_template.get_template(card_demo_template(request.text))
        # demo.coffee feed 绑定：离线 demo 的订单卡是活卡片（枢侧自动源
        # SHU_DEMO_PAGE_FEED=1 推进状态机）；其余模板静态渲染不变。
        spec = copy.deepcopy(template.example_spec)
        if template.name == "coffee-order-card":
            spec["bindings"] = {"demo.coffee.status": "eta"}
        contract = {
            "name": template.name,
            "version": template.version,
            "spec_schema": template.schema,
        }
        if self._publisher is None:
            logger.info("card demo dropped: no artifact publisher configured")
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="no_publisher", template=contract)
            return notice
        try:
            html = template.build_page_html(spec)
        except ValueError as exc:
            logger.error(
                "card demo spec invalid (%s); answering with text",
                str(exc)[:120],
            )
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="invalid_spec", template=contract)
            return notice
        try:
            ref = await self._publisher.publish(template.name, html)
        except ArtifactPublishError as exc:
            logger.error(
                "card demo publish failed (%s); answering with text", str(exc))
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="publish_failed", template=contract)
            return notice
        decision = AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message="领域卡片上屏成功（受信模板）",
            artifact_request=ArtifactRequest(artifact=ArtifactRef(**ref)),
        )
        self._record_provenance(
            request, started, outcome="published", page_kind="card",
            degrade_reason=None, decision=decision, template=contract)
        return decision

    async def _demo_page_decision(
        self, request: AgentRequest, started: float,
    ) -> AgentDecision:
        """发布内置 WebGL 演示页并回引制品引用（确定性，无模型）。"""
        notice = fallback_decision(request)
        if self._publisher is None:
            logger.info("demo page dropped: no artifact publisher configured")
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="no_publisher")
            return notice
        try:
            ref = await self._publisher.publish(DEMO_PAGE_ARTIFACT_ID, DEMO_PAGE_HTML)
        except ArtifactPublishError as exc:
            logger.error(
                "demo page publish failed (%s); answering with text",
                str(exc),
            )
            self._record_provenance(
                request, started, outcome="text_only", page_kind="none",
                degrade_reason="publish_failed")
            return notice
        decision = AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message="演示页面上屏成功（拖动旋转）",
            artifact_request=ArtifactRequest(artifact=ArtifactRef(**ref)),
        )
        self._record_provenance(
            request, started, outcome="published", page_kind="html",
            degrade_reason=None, decision=decision)
        return decision

    def _record_provenance(
        self, request: AgentRequest, started: float, *,
        outcome: str, page_kind: str, degrade_reason: str | None,
        decision: AgentDecision | None = None,
        template: dict | None = None,
        engine: dict | None = None,
    ) -> None:
        """Best-effort, content-free provenance for an offline generation."""
        if self._provenance is None:
            return
        try:
            artifact = None
            if decision is not None and decision.artifact_request is not None:
                artifact = decision.artifact_request.artifact.model_dump()
            self._provenance.record({
                "event": "generation",
                "generator": "offline",
                "run_id": request.run_id,
                "session_id": request.session_id,
                "device_id": request.device_id,
                "outcome": outcome,
                "degrade_reason": degrade_reason,
                "page_kind": page_kind,
                "artifact": artifact,
                "profile": None,
                "contract": contract_record(template, engine),
                "model": None,
                "prompt_sha256": None,
                "input_sha256": hashlib.sha256(
                    request.text.encode("utf-8")).hexdigest(),
                "prompt_override": False,
                "duration_ms": round((time.monotonic() - started) * 1000),
            })
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            logger.warning(
                "provenance record dropped (%s)", type(exc).__name__)


def fallback_decision(request: AgentRequest) -> AgentDecision:
    """Deterministic offline decision: a message-only answer.

    The orchestrator turns ``surface=None`` into the deterministic message
    panel surface, so the fallback carries no UI tree at all.
    """
    return AgentDecision(
        session_id=request.session_id,
        run_id=request.run_id,
        message=request.text,
        surface=None,
    )


def products_of(decision: AgentDecision) -> set[str]:
    """The decision products actually present in the decision payload."""
    products = {"ui_intent"}  # 基线层：message 总在（纯文本也是产物）
    for name in ("action_request", "artifact_request", "presentation_request"):
        if getattr(decision, name) is not None:
            products.add(name)
    return products


def validate_negotiation(decision: AgentDecision, request: AgentRequest) -> None:
    """Capability negotiation check.

    A decision may only use product types the Shu side declared on the
    request; a declared ``decision_profile`` must itself stay inside the
    negotiated set and cover the products actually present. Violations are
    contract breaches — one explicit ``AgentUnavailable`` with the
    ``capability_unavailable`` / ``contract_mismatch`` code, never a
    partially-consumed decision.
    """
    if decision.contract_ver != request.contract_ver:
        raise AgentUnavailable(
            f"decision contract_ver {decision.contract_ver} != requested "
            f"{request.contract_ver}",
            code="contract_mismatch",
        )
    capabilities = set(request.agent_capabilities)
    present = products_of(decision)
    undeclared = present - capabilities
    if undeclared:
        raise AgentUnavailable(
            "decision uses products outside the negotiated capabilities: "
            + ", ".join(sorted(undeclared)),
            code="capability_unavailable",
        )
    if decision.decision_profile is not None:
        profile = set(decision.decision_profile)
        overreach = profile - capabilities
        if overreach:
            raise AgentUnavailable(
                "decision_profile declares products outside the negotiated "
                "capabilities: " + ", ".join(sorted(overreach)),
                code="capability_unavailable",
            )
        unaccounted = present - profile
        if unaccounted:
            raise AgentUnavailable(
                "decision_profile does not cover products present in the "
                "decision: " + ", ".join(sorted(unaccounted)),
                code="invalid_response",
            )
