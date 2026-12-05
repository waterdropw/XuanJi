"""G1 页面生成闭环：模型 page_draft → worker 发布制品 → 决策回引引用。

全部 HTTP 由 ``httpx.MockTransport`` 模拟（模型端点 + 枢制品端点共用同一
注入 transport，与生产装配一致），不触网。核心断言：草稿原文不进入
AgentDecision；发布失败降级为纯文本决策而不是服务故障。
"""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from xuanji_shu.agent_runtime import AgentRuntime
from xuanji_shu.app import create_app as create_shu_app
from xuanji_shu.artifact_publisher import ArtifactPublishError, ArtifactPublisher
from xuanji_shu.artifacts import ArtifactStore
from xuanji_shu.contracts import AgentRequest
from xuanji_shu.model_provider import (
    PAGE_RENDER_TOOL,
    AnthropicProvider,
    OpenAICompatibleProvider,
)
from xuanji_shu.web_runtime import threejs

PAGE_HTML = (
    "<!DOCTYPE html><html><head><style>body{margin:0}</style></head>"
    "<body><canvas id=\"c\"></canvas><script>const g=c.getContext('webgl');"
    "</script></body></html>"
)
PUBLISHED_REF = {
    "artifact_id": "page-r1",
    "version": 1,
    "integrity": hashlib.sha256(PAGE_HTML.encode()).hexdigest(),
}


def make_request(text="画一个 3D 页面", allowed_tools=None) -> AgentRequest:
    return AgentRequest(
        session_id="s1", run_id="r1", device_id="panel-1", text=text,
        allowed_tools=[] if allowed_tools is None else allowed_tools,
    )


def decision_payload(envelope: dict, **extra) -> dict:
    return {
        "session_id": envelope["session_id"],
        "run_id": envelope["run_id"],
        "message": "页面已生成",
        "ui_intent": {"component": "TextPanel", "props": {"text": "页面已生成"}},
        **extra,
    }


def publish_handler(captured: list | None = None, status: int = 200,
                    body: dict | None = None):
    """枢制品端点 double：校验载荷并返回引用（页面与锁定引擎共用端点）。"""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/artifacts"
        if captured is not None:
            captured.append(request)
        if status != 200:
            return httpx.Response(status, text="boom")
        payload = json.loads(request.content)
        assert payload["artifact_id"].startswith(("page-", "threejs-engine"))
        return httpx.Response(200, json={
            "artifact_id": payload["artifact_id"], "version": 1,
            "integrity": hashlib.sha256(payload["content"].encode()).hexdigest(),
        } if body is None else body)
    return handler


def artifact_requests(published: list[httpx.Request], prefix: str) -> list[dict]:
    """按 artifact_id 前缀筛出发布载荷（锁定的引擎制品也会占用发布通道）。"""
    return [json.loads(request.content) for request in published
            if json.loads(request.content)["artifact_id"].startswith(prefix)]


def user_envelope(request: httpx.Request) -> dict:
    return json.loads(
        [m for m in json.loads(request.content)["messages"] if m["role"] == "user"][-1]["content"]
    )


def anthropic_page_mock(published: list | None = None, **draft_extra) -> httpx.MockTransport:
    publish = publish_handler(published)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            return publish(request)
        envelope = json.loads(
            [m for m in json.loads(request.content)["messages"] if m["role"] == "user"][-1]["content"]
        )
        draft = {"title": "3D 页面", "html": PAGE_HTML, **draft_extra}
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, page_draft=draft),
        }]})
    return httpx.MockTransport(handler)


def openai_page_mock(published: list | None = None) -> httpx.MockTransport:
    publish = publish_handler(published)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            return publish(request)
        envelope = json.loads(
            [m for m in json.loads(request.content)["messages"] if m["role"] == "user"][-1]["content"]
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            decision_payload(envelope, page_draft={"title": "3D", "html": PAGE_HTML})
        )}}]})
    return httpx.MockTransport(handler)


# -- 闭环成功路径 -------------------------------------------------------------

@pytest.mark.asyncio
async def test_anthropic_page_draft_is_published_and_referenced():
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t", transport=anthropic_page_mock(published),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    # 授权 page.render 时先发布锁定引擎，再发布页面草稿（同一制品端点）
    assert len(artifact_requests(published, "threejs-engine")) == 1
    assert len(artifact_requests(published, "page-")) == 1
    assert decision.artifact_request is not None
    ref = decision.artifact_request.artifact
    assert ref.artifact_id == "page-r1"
    assert ref.version == 1
    assert ref.integrity == PUBLISHED_REF["integrity"]
    # 草稿原文绝不出现在决策里（枢契约只传引用）
    assert "page_draft" not in decision.model_dump()
    await provider.aclose()


@pytest.mark.asyncio
async def test_openai_page_draft_is_published_and_referenced():
    published: list[httpx.Request] = []
    provider = OpenAICompatibleProvider(
        api_key="k", transport=openai_page_mock(published),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is not None
    assert decision.artifact_request.artifact.integrity == PUBLISHED_REF["integrity"]
    assert "page_draft" not in decision.model_dump()
    await provider.aclose()


# -- 锁定三维引擎：发布为版本化制品，生成侧拿到相对 import 说明符 -------------

def engine_capturing_mock(published: list | None = None,
                          envelopes: list | None = None,
                          engine_status: int = 200) -> httpx.MockTransport:
    """捕获模型 envelope；引擎发布可按 ``engine_status`` 失败。"""
    publish = publish_handler(published)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            payload = json.loads(request.content)
            if (payload["artifact_id"] == threejs.ENGINE_ARTIFACT_ID
                    and engine_status != 200):
                return httpx.Response(engine_status, text="engine down")
            return publish(request)
        envelope = user_envelope(request)
        envelopes.append(envelope)
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, page_draft={"html": PAGE_HTML}),
        }]})
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_locked_engine_is_published_and_referenced_in_envelope():
    published: list[httpx.Request] = []
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t", transport=engine_capturing_mock(published, envelopes),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    # 发布的是 vendored 引擎原文（完整性由 threejs 模块自身校验），类型为 JS
    (engine,) = artifact_requests(published, "threejs-engine")
    assert engine["content_type"] == threejs.ENGINE_CONTENT_TYPE
    assert engine["content"].encode() == threejs.engine_bytes()
    assert hashlib.sha256(engine["content"].encode()).hexdigest() == threejs.ENGINE_SHA256
    # envelope 以相对说明符引用引擎：与页面制品同源于 /artifacts/，不含地址
    assert envelopes[0]["page_engine"] == {
        "name": "three.js",
        "revision": threejs.ENGINE_REVISION,
        "import": "../threejs-engine/v1",
    }
    assert decision.artifact_request is not None
    await provider.aclose()


@pytest.mark.asyncio
async def test_engine_is_published_once_across_decisions():
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t", transport=engine_capturing_mock(published, []),
        publish_base_url="http://127.0.0.1:8000",
    )
    await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert len(artifact_requests(published, "threejs-engine")) == 1
    assert len(artifact_requests(published, "page-")) == 2
    await provider.aclose()


@pytest.mark.asyncio
async def test_engine_publish_failure_keeps_inline_page_generation():
    published: list[httpx.Request] = []
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=engine_capturing_mock(published, envelopes, engine_status=503),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    # 引擎不可用只是关闭 3D import；页面发布与决策不受影响
    assert "page_engine" not in envelopes[0]
    assert artifact_requests(published, "threejs-engine") == []
    assert len(artifact_requests(published, "page-")) == 1
    assert decision.artifact_request is not None
    await provider.aclose()


# -- 降级路径：任何失败都是纯文本决策，不是 AgentUnavailable -------------------

@pytest.mark.asyncio
async def test_capability_not_granted_drops_draft_without_publishing():
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t", transport=anthropic_page_mock(published),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[]))
    assert decision.artifact_request is None
    assert published == []  # 未授权的能力根本不触达发布通道
    await provider.aclose()


@pytest.mark.asyncio
async def test_publish_http_failure_degrades_to_text_decision():
    published: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            return publish_handler(published, status=500)(request)
        envelope = {"session_id": "s1", "run_id": "r1"}
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, page_draft={"html": PAGE_HTML}),
        }]})

    provider = AnthropicProvider(
        auth_token="t", transport=httpx.MockTransport(handler),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is None
    assert decision.message == "页面已生成"
    await provider.aclose()


@pytest.mark.asyncio
async def test_invalid_publish_reference_degrades_to_text_decision():
    def bad_ref_publish(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/artifacts"
        return httpx.Response(200, json={"unexpected": True})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            return bad_ref_publish(request)
        envelope = {"session_id": "s1", "run_id": "r1"}
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, page_draft={"html": PAGE_HTML}),
        }]})

    provider = AnthropicProvider(
        auth_token="t", transport=httpx.MockTransport(handler),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is None
    await provider.aclose()


@pytest.mark.asyncio
async def test_oversized_draft_is_never_published():
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=anthropic_page_mock(published, html="x" * (2 * 1024 * 1024 + 1)),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is None
    # 超限草稿不上传；锁定引擎的发布属于通道初始化，与草稿无关
    assert artifact_requests(published, "page-") == []
    await provider.aclose()


@pytest.mark.asyncio
async def test_missing_publisher_config_degrades():
    provider = AnthropicProvider(auth_token="t", transport=anthropic_page_mock())
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is None
    await provider.aclose()


# -- ArtifactPublisher 单元 ----------------------------------------------------

@pytest.mark.asyncio
async def test_publisher_accepts_valid_reference():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=PUBLISHED_REF)

    publisher = ArtifactPublisher(
        "http://shu.test/", transport=httpx.MockTransport(handler)
    )
    ref = await publisher.publish("page-r1", PAGE_HTML)
    await publisher.aclose()
    assert ref == PUBLISHED_REF
    assert seen == [{"artifact_id": "page-r1", "content": PAGE_HTML,
                     "content_type": "text/html; charset=utf-8"}]


@pytest.mark.asyncio
async def test_publisher_wraps_transport_and_protocol_failures():
    for transport in (
        httpx.MockTransport(
            lambda r: (_ for _ in ()).throw(httpx.ConnectError("x", request=r))
        ),
        httpx.MockTransport(lambda r: httpx.Response(502, text="bad")),
        httpx.MockTransport(lambda r: httpx.Response(200, json={"oops": 1})),
    ):
        publisher = ArtifactPublisher("http://shu.test", transport=transport)
        try:
            await publisher.publish("page-r1", PAGE_HTML)
        except ArtifactPublishError:
            pass
        else:
            raise AssertionError("expected ArtifactPublishError")
        finally:
            await publisher.aclose()


# -- 运行时集成：provider 产出 artifact_request 时 AgentRuntime 原样放行 -------

@pytest.mark.asyncio
async def test_runtime_passes_page_decision_through():
    provider = AnthropicProvider(
        auth_token="t", transport=anthropic_page_mock(),
        publish_base_url="http://127.0.0.1:8000",
    )
    runtime = AgentRuntime(provider)
    decision = await runtime.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is not None
    await runtime.aclose()


# -- 离线页面命令：无模型全链路验证素材 ---------------------------------------

@pytest.mark.asyncio
async def test_offline_page_command_publishes_demo_page(tmp_path):
    """离线运行时走真实 shu 制品端点（ASGI）发布演示页并回引引用。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver"
    )
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app)
    )
    runtime = AgentRuntime(provider=None, publisher=publisher)
    decision = await runtime.decide(make_request("画一个 3D 演示页面"))
    assert decision.artifact_request is not None
    ref = decision.artifact_request.artifact
    assert ref.artifact_id == "demo-page"
    resolved = store.resolve("demo-page", ref.version,
                             expected_integrity=ref.integrity)
    assert b"webgl" in resolved["content"].lower()
    # 内容固定 → 幂等发布：再次请求不产生新版本
    again = await runtime.decide(make_request("再来一次 demo"))
    assert again.artifact_request.artifact.version == ref.version
    assert store.latest("demo-page")["version"] == ref.version
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_page_command_without_publisher_stays_text():
    runtime = AgentRuntime(provider=None)
    decision = await runtime.decide(make_request("画一个 3D 演示页面"))
    assert decision.artifact_request is None
    assert decision.message == "画一个 3D 演示页面"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_page_command_publish_failure_degrades(tmp_path):
    publisher = ArtifactPublisher(
        "http://shu.test",
        transport=httpx.MockTransport(lambda r: httpx.Response(503, text="down")),
    )
    runtime = AgentRuntime(provider=None, publisher=publisher)
    decision = await runtime.decide(make_request("来一个三维演示"))
    assert decision.artifact_request is None
    assert decision.message == "来一个三维演示"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_non_page_text_keeps_plain_echo():
    runtime = AgentRuntime(provider=None)
    for text in ["你好", "触控", "日"]:
        decision = await runtime.decide(make_request(text))
        assert decision.artifact_request is None
        assert decision.message == text
    await runtime.aclose()
