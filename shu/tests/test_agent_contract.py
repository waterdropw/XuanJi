"""Agent 契约语义测试：能力协商与结构化降级错误码。

能力协商：agent 只能使用请求里枢宣告过的决策产物（
``AgentRequest.agent_capabilities``），声明的 ``decision_profile`` 必须
落在协商集合内且覆盖实际产物；降级错误带可分类的 ``code``，消费侧按
code 记录指标与展示降级 UI，不从异常文本猜原因。
"""

import pytest

from xuanji_shu.agent_client import AgentClient
from xuanji_shu.agent_runtime import AgentRuntime, AgentUnavailable, validate_negotiation
from xuanji_shu.contracts import (
    DEFAULT_AGENT_CAPABILITIES,
    AgentDecision,
    AgentRequest,
)


def _request(**overrides) -> AgentRequest:
    fields = {
        "session_id": "s1",
        "run_id": "r1",
        "device_id": "dev-1",
        "text": "你好",
        "agent_capabilities": list(DEFAULT_AGENT_CAPABILITIES),
    }
    fields.update(overrides)
    return AgentRequest(**fields)


def _decision(**overrides) -> AgentDecision:
    fields = {
        "session_id": "s1",
        "run_id": "r1",
        "message": "ok",
    }
    fields.update(overrides)
    return AgentDecision(**fields)


class _ScriptedProvider:
    """Returns one canned decision, or raises the given exception."""

    def __init__(self, outcome: AgentDecision | Exception) -> None:
        self._outcome = outcome

    async def decide(self, request: AgentRequest) -> AgentDecision:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


# ---------------------------------------------------------------- ① 能力协商


class TestNegotiation:
    def test_baseline_decision_passes_default_capabilities(self):
        validate_negotiation(_decision(), _request())

    def test_artifact_request_passes_when_negotiated(self):
        decision = _decision(
            artifact_request={"artifact": {
                "artifact_id": "demo-page", "version": 1,
                "integrity": "a" * 64,
            }},
        )
        validate_negotiation(decision, _request())

    def test_product_outside_capabilities_is_rejected(self):
        decision = _decision(presentation_request={"kind": "overlay"})
        with pytest.raises(AgentUnavailable) as excinfo:
            validate_negotiation(decision, _request())
        assert excinfo.value.code == "capability_unavailable"

    def test_contract_ver_mismatch_is_rejected(self):
        decision = _decision(contract_ver=2)
        with pytest.raises(AgentUnavailable) as excinfo:
            validate_negotiation(decision, _request())
        assert excinfo.value.code == "contract_mismatch"

    def test_profile_overreach_is_rejected(self):
        decision = _decision(
            presentation_request={"kind": "overlay"},
            decision_profile=["ui_intent", "presentation_request"],
        )
        with pytest.raises(AgentUnavailable) as excinfo:
            validate_negotiation(decision, _request())
        assert excinfo.value.code == "capability_unavailable"

    def test_profile_must_cover_products_present(self):
        decision = _decision(decision_profile=["ui_intent"])
        # profile 声明了 ui_intent，实际也只含 ui_intent → 通过
        validate_negotiation(decision, _request())
        # action_request 出现但 profile 未声明 → 无效决策
        decision = _decision(
            action_request={"op": "reset"},
            decision_profile=["ui_intent"],
        )
        with pytest.raises(AgentUnavailable) as excinfo:
            validate_negotiation(decision, _request())
        assert excinfo.value.code == "invalid_response"

    @pytest.mark.asyncio
    async def test_runtime_rejects_overreaching_provider_decision(self):
        runtime = AgentRuntime(provider=_ScriptedProvider(
            _decision(presentation_request={"kind": "overlay"})))
        with pytest.raises(AgentUnavailable) as excinfo:
            await runtime.decide(_request())
        assert excinfo.value.code == "capability_unavailable"

    @pytest.mark.asyncio
    async def test_offline_artifact_decision_fits_default_capabilities(self):
        # 离线 demo 页路径回引 artifact_request；基线能力集必须覆盖它，
        # 否则自有链路会被自己的协商规则拒绝。
        runtime = AgentRuntime()
        decision = await runtime.decide(_request(text="显示演示页面"))
        if decision.artifact_request is not None:
            validate_negotiation(decision, _request())


# ---------------------------------------------------------------- ⑥ 错误码


class TestErrorCodes:
    @pytest.mark.parametrize("code", [
        "timeout", "model_quota", "unreachable", "invalid_response",
        "contract_mismatch", "capability_unavailable",
    ])
    def test_code_vocabulary(self, code):
        exc = AgentUnavailable("boom", code=code)
        assert exc.code == code

    def test_default_code_is_invalid_response(self):
        assert AgentUnavailable("boom").code == "invalid_response"

    def test_unknown_code_is_rejected(self):
        with pytest.raises(ValueError):
            AgentUnavailable("boom", code="whatever")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", [
        "invalid_response", "contract_mismatch", "capability_unavailable",
    ])
    async def test_runtime_preserves_provider_code(self, code):
        # 环境性故障（timeout/model_quota/unreachable）由 runtime 回退离线；
        # 其余 provider 缺陷必须原样抛给调用方，不用确定性素材掩盖。
        runtime = AgentRuntime(provider=_ScriptedProvider(
            AgentUnavailable("provider defect", code=code)))
        with pytest.raises(AgentUnavailable) as excinfo:
            await runtime.decide(_request())
        assert excinfo.value.code == code

    @pytest.mark.asyncio
    async def test_runtime_maps_bare_exception_to_unreachable(self):
        runtime = AgentRuntime(provider=_ScriptedProvider(
            RuntimeError("connection reset")))
        with pytest.raises(AgentUnavailable) as excinfo:
            await runtime.decide(_request())
        assert excinfo.value.code == "unreachable"


class TestClientCodeAttribution:
    """Worker client 的传输/响应失败必须带结构化 code。"""

    def _client(self, handler) -> AgentClient:
        import httpx
        return AgentClient(
            base_url="http://agent.test",
            transport=httpx.MockTransport(handler),
            timeout=2.0,
        )

    @pytest.mark.asyncio
    async def test_http_429_maps_to_model_quota(self):
        import httpx
        client = self._client(
            lambda request: httpx.Response(429, json={"detail": "quota"}))
        try:
            with pytest.raises(AgentUnavailable) as excinfo:
                await client.decide(_request())
            assert excinfo.value.code == "model_quota"
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_http_503_maps_to_unreachable(self):
        import httpx
        client = self._client(lambda request: httpx.Response(503))
        try:
            with pytest.raises(AgentUnavailable) as excinfo:
                await client.decide(_request())
            assert excinfo.value.code == "unreachable"
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_http_503_passthrough_agent_error_code(self):
        # worker 的 AgentUnavailable.code 经 503 body 的 agent_error 原样
        # 透传：枢侧按真实原因（如 capability_unavailable）分类降级，而
        # 不是统统归为 unreachable。
        import httpx
        body = {"detail": "decision uses products outside the negotiated "
                         "capabilities: artifact_request",
                "agent_error": "capability_unavailable"}
        client = self._client(lambda request: httpx.Response(503, json=body))
        try:
            with pytest.raises(AgentUnavailable) as excinfo:
                await client.decide(_request())
            assert excinfo.value.code == "capability_unavailable"
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_http_503_unknown_agent_error_falls_back(self):
        # body 里带未知码（前向兼容）或非 dict body：仍然归为 unreachable。
        import httpx
        for body in ({"agent_error": "future_code"}, ["not-a-dict"]):
            client = self._client(
                lambda request, body=body: httpx.Response(503, json=body))
            try:
                with pytest.raises(AgentUnavailable) as excinfo:
                    await client.decide(_request())
                assert excinfo.value.code == "unreachable"
            finally:
                await client.aclose()

    @pytest.mark.asyncio
    async def test_session_mismatch_maps_to_contract_mismatch(self):
        import httpx
        payload = _decision(session_id="other").model_dump()
        client = self._client(lambda request: httpx.Response(200, json=payload))
        try:
            with pytest.raises(AgentUnavailable) as excinfo:
                await client.decide(_request())
            assert excinfo.value.code == "contract_mismatch"
        finally:
            await client.aclose()
