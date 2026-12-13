"""G1 页面生成闭环：模型 page_draft → worker 发布制品 → 决策回引引用。

全部 HTTP 由 ``httpx.MockTransport`` 模拟（模型端点 + 枢制品端点共用同一
注入 transport，与生产装配一致），不触网。核心断言：草稿原文不进入
AgentDecision；发布失败降级为纯文本决策而不是服务故障。
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from pathlib import Path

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
from xuanji_shu.web_runtime import card_template, threejs
from xuanji_shu.web_runtime.threejs import scene_template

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
        "surface": {
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [
                {"id": "notice", "component": {"type": "TextPanel", "text": "页面已生成"}},
            ],
            "dataModel": {},
        },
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
        assert payload["artifact_id"].startswith(
            ("page-", "threejs-engine", "a2ui-renderer"))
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


# -- 场景模板：数据型 scene_spec → 受信运行时页面 ----------------------------

def scene_spec_mock(published: list | None = None,
                    envelopes: list | None = None,
                    scene=None, page_draft=None,
                    fail_page_status: int | None = None) -> httpx.MockTransport:
    publish = publish_handler(published)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            payload = json.loads(request.content)
            if (fail_page_status is not None
                    and payload["artifact_id"].startswith("page-")):
                return httpx.Response(fail_page_status, text="down")
            return publish(request)
        envelope = user_envelope(request)
        if envelopes is not None:
            envelopes.append(envelope)
        extra = {}
        if scene is not None:
            extra["scene_spec"] = scene
        if page_draft is not None:
            extra["page_draft"] = page_draft
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, **extra),
        }]})
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_scene_spec_is_published_as_trusted_template_page(caplog):
    published: list[httpx.Request] = []
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=scene_spec_mock(
            published, envelopes, copy.deepcopy(scene_template.DEFAULT_SPEC)),
        publish_base_url="http://127.0.0.1:8000",
    )
    with caplog.at_level(logging.INFO, logger="xuanji_shu.model_provider"):
        decision = await provider.decide(
            make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    # envelope 同时携带锁定引擎与受信模板 schema
    assert envelopes[0]["page_engine"]["import"] == "../threejs-engine/v1"
    template = envelopes[0]["page_template"]
    assert template["name"] == "assembly-workbench"
    assert set(template["spec_schema"]["required"]) == {
        "title", "style", "parts", "panels"}
    assert {part["id"] for part in template["example_spec"]["parts"]} >= {
        "base", "cap", "core", "pylon-a", "ring-1", "pipe-1"}
    # 页面制品由受信运行时 + spec 组成，引用相对引擎路径并带诊断标记
    (page,) = artifact_requests(published, "page-")
    assert page["artifact_id"] == "page-r1"
    assert "xuanji-scene-template:assembly-workbench:2" in page["content"]
    assert "await import('../threejs-engine/v1')" in page["content"]
    assert "XUANJI_PAGE_READY" in page["content"]
    assert "XUANJI_PICK:" in page["content"]
    assert decision.artifact_request is not None
    assert decision.artifact_request.artifact.artifact_id == "page-r1"
    assert "page_draft" not in decision.model_dump()
    assert '"page_kind": "scene"' in "".join(
        record.getMessage() for record in caplog.records)
    await provider.aclose()


@pytest.mark.asyncio
async def test_invalid_scene_spec_falls_back_to_page_draft(caplog):
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=scene_spec_mock(
            published, scene={"parts": []},
            page_draft={"title": "回退", "html": PAGE_HTML}),
        publish_base_url="http://127.0.0.1:8000",
    )
    with caplog.at_level(logging.INFO, logger="xuanji_shu.model_provider"):
        decision = await provider.decide(
            make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    (page,) = artifact_requests(published, "page-")
    assert page["content"] == PAGE_HTML
    assert decision.artifact_request is not None
    assert '"page_kind": "html"' in "".join(
        record.getMessage() for record in caplog.records)
    await provider.aclose()


@pytest.mark.asyncio
async def test_scene_spec_publish_failure_degrades_to_text():
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=scene_spec_mock(
            published, scene=copy.deepcopy(scene_template.DEFAULT_SPEC),
            fail_page_status=500),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is None
    assert decision.message == "页面已生成"
    await provider.aclose()


@pytest.mark.asyncio
async def test_scene_spec_without_publisher_stays_text():
    provider = AnthropicProvider(
        auth_token="t",
        transport=scene_spec_mock(
            [], scene=copy.deepcopy(scene_template.DEFAULT_SPEC)),
    )
    decision = await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert decision.artifact_request is None
    await provider.aclose()


# -- 2D 卡片模板：数据型 card_spec → 受信卡片页面 ------------------------------

def card_spec_mock(published: list | None = None,
                   envelopes: list | None = None,
                   card=None, page_draft=None,
                   engine_status: int = 200) -> httpx.MockTransport:
    """卡片路由 double：引擎发布可失败，卡片不依赖引擎。"""
    publish = publish_handler(published)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            payload = json.loads(request.content)
            if (payload["artifact_id"] == threejs.ENGINE_ARTIFACT_ID
                    and engine_status != 200):
                return httpx.Response(engine_status, text="engine down")
            return publish(request)
        envelope = user_envelope(request)
        if envelopes is not None:
            envelopes.append(envelope)
        extra = {}
        if card is not None:
            extra["card_spec"] = card
        if page_draft is not None:
            extra["page_draft"] = page_draft
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, **extra),
        }]})
    return httpx.MockTransport(handler)


def flight_card_spec() -> dict:
    template = card_template.get_template("flight-boarding-card")
    return {"template": template.name,
            "data": copy.deepcopy(template.example_spec)}


@pytest.mark.asyncio
async def test_card_spec_is_published_as_trusted_card_page(caplog):
    published: list[httpx.Request] = []
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=card_spec_mock(published, envelopes, flight_card_spec()),
        publish_base_url="http://127.0.0.1:8000",
    )
    with caplog.at_level(logging.INFO, logger="xuanji_shu.model_provider"):
        decision = await provider.decide(
            make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    # envelope 携带 2D 卡片模板目录（与 3D 场景模板同场下发）
    catalog = envelopes[0]["card_template"]["templates"]
    assert [entry["name"] for entry in catalog] == [
        "coffee-order-card", "flight-boarding-card",
        "package-tracking-card", "hotel-booking-card"]
    assert all("spec_schema" in entry and "example_spec" in entry
               for entry in catalog)
    # 页面制品由受信卡片模板静态渲染：模板标识 + 诊断 marker + 数据烤入
    (page,) = artifact_requests(published, "page-")
    assert page["artifact_id"] == "page-r1"
    assert "flight-boarding-card:v1" in page["content"]
    assert "XUANJI_PAGE_READY" in page["content"]
    assert "MU5101" in page["content"]
    assert "await import(" not in page["content"]
    assert decision.artifact_request is not None
    assert decision.artifact_request.artifact.artifact_id == "page-r1"
    assert "card_spec" not in decision.model_dump()
    assert '"page_kind": "card"' in "".join(
        record.getMessage() for record in caplog.records)
    await provider.aclose()


@pytest.mark.asyncio
async def test_card_spec_publishes_even_when_engine_is_down():
    """卡片零 JS、不依赖引擎制品：引擎发布失败不阻断卡片路由。"""
    published: list[httpx.Request] = []
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=card_spec_mock(published, envelopes, flight_card_spec(),
                                 engine_status=500),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(
        make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    assert artifact_requests(published, "threejs-engine") == []
    assert "page_template" not in envelopes[0]
    assert "card_template" in envelopes[0]
    (page,) = artifact_requests(published, "page-")
    assert "flight-boarding-card:v1" in page["content"]
    assert decision.artifact_request is not None
    await provider.aclose()


@pytest.mark.asyncio
async def test_unknown_card_template_falls_back_to_page_draft(caplog):
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=card_spec_mock(
            published, card={"template": "hacker-card", "data": {}},
            page_draft={"title": "回退", "html": PAGE_HTML}),
        publish_base_url="http://127.0.0.1:8000",
    )
    with caplog.at_level(logging.INFO, logger="xuanji_shu.model_provider"):
        decision = await provider.decide(
            make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    (page,) = artifact_requests(published, "page-")
    assert page["content"] == PAGE_HTML
    assert decision.artifact_request is not None
    assert '"page_kind": "html"' in "".join(
        record.getMessage() for record in caplog.records)
    await provider.aclose()


@pytest.mark.asyncio
async def test_invalid_card_data_falls_back_to_page_draft():
    published: list[httpx.Request] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=card_spec_mock(
            published, card={"template": "flight-boarding-card",
                             "data": {"route": {}}},
            page_draft={"title": "回退", "html": PAGE_HTML}),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(
        make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    (page,) = artifact_requests(published, "page-")
    assert page["content"] == PAGE_HTML
    await provider.aclose()


@pytest.mark.asyncio
async def test_card_template_envelope_absent_without_render_tool():
    """未授权 page.render：不下发模板目录，card_spec 直接丢弃。"""
    published: list[httpx.Request] = []
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=card_spec_mock(published, envelopes, flight_card_spec()),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(make_request())
    assert "card_template" not in envelopes[0]
    assert decision.artifact_request is None
    await provider.aclose()


@pytest.mark.asyncio
async def test_openai_card_spec_is_published_as_trusted_card_page():
    """OpenAI 兼容端点走同一卡片路由。"""
    published: list[httpx.Request] = []
    publish = publish_handler(published)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            return publish(request)
        envelope = user_envelope(request)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(decision_payload(
                envelope, card_spec=flight_card_spec()))}}]})

    provider = OpenAICompatibleProvider(
        api_key="k", transport=httpx.MockTransport(handler),
        publish_base_url="http://127.0.0.1:8000",
    )
    decision = await provider.decide(
        make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    (page,) = artifact_requests(published, "page-")
    assert "flight-boarding-card:v1" in page["content"]
    assert decision.artifact_request is not None
    assert "card_spec" not in decision.model_dump()
    await provider.aclose()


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
async def test_offline_card_command_publishes_trusted_card(tmp_path):
    """离线卡片命令发布受信卡片模板 + 参考数据；零引擎依赖、幂等发布。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver"
    )
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app)
    )
    runtime = AgentRuntime(provider=None, publisher=publisher)
    decision = await runtime.decide(make_request("帮我生成一张登机牌"))
    assert decision.artifact_request is not None
    ref = decision.artifact_request.artifact
    assert ref.artifact_id == "flight-boarding-card"
    resolved = store.resolve(ref.artifact_id, ref.version,
                             expected_integrity=ref.integrity)
    content = resolved["content"].decode("utf-8")
    assert "flight-boarding-card:v1" in content
    assert "MU5101" in content
    assert "XUANJI_PAGE_READY" in content
    assert "import(" not in content
    # 卡片零 JS：不需要引擎/渲染器制品（与模型 card_spec 路径同语义）
    assert store.latest("threejs-engine") is None
    # 内容固定 → 幂等发布：同一构建版本稳定
    again = await runtime.decide(make_request("再来一张登机牌"))
    assert again.artifact_request.artifact.version == ref.version
    await runtime.aclose()


@pytest.mark.parametrize("text,artifact_id", [
    ("来一杯咖啡订单卡", "coffee-order-card"),
    ("我的快递跟踪", "package-tracking-card"),
    ("订一个酒店预订卡", "hotel-booking-card"),
])
@pytest.mark.asyncio
async def test_offline_card_command_selects_template_by_domain(
        text, artifact_id, tmp_path):
    """按请求域选择对应模板：与 agent 的 card_spec.template 同一注册表。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver")
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app))
    runtime = AgentRuntime(provider=None, publisher=publisher)
    decision = await runtime.decide(make_request(text))
    assert decision.artifact_request is not None
    assert decision.artifact_request.artifact.artifact_id == artifact_id
    assert decision.message == "领域卡片上屏成功（受信模板）"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_card_command_without_publisher_stays_text():
    runtime = AgentRuntime(provider=None)
    decision = await runtime.decide(make_request("生成一张登机牌"))
    assert decision.artifact_request is None
    assert decision.message == "生成一张登机牌"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_card_command_provenance_records_card(tmp_path):
    """离线卡片发布的 provenance：generator=offline、契约指向卡片模板。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver")
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app))
    prov_path = tmp_path / "provenance.jsonl"
    runtime = AgentRuntime(provider=None, publisher=publisher,
                           provenance_log=prov_path)
    await runtime.decide(make_request("来一张咖啡订单卡"))
    records = [json.loads(line)
               for line in prov_path.read_text(encoding="utf-8").splitlines()]
    cards = [r for r in records if r.get("page_kind") == "card"]
    assert len(cards) == 1
    record = cards[0]
    assert record["outcome"] == "published"
    assert record["generator"] == "offline"
    assert record["model"] is None
    assert record["contract"]["template"] == "coffee-order-card:1"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_workbench_command_publishes_scene_template(tmp_path):
    """离线工作台发布受信模板 + 默认 spec；修改请求生成新版本。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver"
    )
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app)
    )
    runtime = AgentRuntime(provider=None, publisher=publisher)
    decision = await runtime.decide(make_request("生成一个三维分析工作台页面"))
    assert decision.artifact_request is not None
    ref = decision.artifact_request.artifact
    assert ref.artifact_id == "page-r1"
    resolved = store.resolve(ref.artifact_id, ref.version,
                             expected_integrity=ref.integrity)
    content = resolved["content"].decode("utf-8")
    assert "xuanji-scene-template:assembly-workbench:2" in content
    assert "../threejs-engine/v1" in content
    assert "XUANJI_PICK:" in content and "XUANJI_CONTROL:explode:" in content
    assert store.latest("threejs-engine") is not None
    modified = await runtime.decide(
        make_request("生成同一能量核心分析工作台的展开视图"))
    ref2 = modified.artifact_request.artifact
    assert ref2.artifact_id == ref.artifact_id
    assert ref2.version == ref.version + 1
    resolved2 = store.resolve(ref2.artifact_id, ref2.version,
                              expected_integrity=ref2.integrity)
    assert resolved2["content"] != resolved["content"]
    assert "#ff5a4e" in resolved2["content"].decode("utf-8")
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_workbench_spec_file_publishes_custom_scene(tmp_path, monkeypatch):
    """SHU_WORKBENCH_SPEC_FILE：同一模板加载机房运维诊断 fixture。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver")
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app))
    spec_path = tmp_path / "industrial-ops.json"
    spec_path.write_text(
        json.dumps(scene_template.load_example("industrial-ops"),
                   ensure_ascii=False),
        encoding="utf-8")
    monkeypatch.setenv("SHU_WORKBENCH_SPEC_FILE", str(spec_path))
    runtime = AgentRuntime(provider=None, publisher=publisher)
    decision = await runtime.decide(
        make_request("生成一个机房运维诊断工作台页面"))
    ref = decision.artifact_request.artifact
    resolved = store.resolve(ref.artifact_id, ref.version,
                             expected_integrity=ref.integrity)
    content = resolved["content"].decode("utf-8")
    assert "机房运维诊断工作台" in content
    assert "rack-a1" in content and "crac-1" in content
    assert "xuanji-scene-template:assembly-workbench:2" in content
    modified = await runtime.decide(
        make_request("生成同一机房运维诊断工作台的故障告警展开视图：异常部件红色标注"))
    ref2 = modified.artifact_request.artifact
    assert ref2.artifact_id == ref.artifact_id
    assert ref2.version == ref.version + 1
    resolved2 = store.resolve(ref2.artifact_id, ref2.version,
                              expected_integrity=ref2.integrity)
    content2 = resolved2["content"].decode("utf-8")
    assert "展开视图" in content2
    assert "#ff5a4e" in content2
    assert resolved2["content"] != resolved["content"]
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_workbench_without_publisher_stays_text():
    runtime = AgentRuntime(provider=None)
    decision = await runtime.decide(make_request("生成一个三维分析工作台页面"))
    assert decision.artifact_request is None
    assert decision.message == "生成一个三维分析工作台页面"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_non_page_text_keeps_plain_echo():
    runtime = AgentRuntime(provider=None)
    for text in ["你好", "触控", "日"]:
        decision = await runtime.decide(make_request(text))
        assert decision.artifact_request is None
        assert decision.message == text
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_provenance_records_scene_and_demo(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://testserver")
    publisher = ArtifactPublisher(
        "http://testserver", transport=httpx.ASGITransport(app=shu_app))
    log = tmp_path / "provenance.jsonl"
    runtime = AgentRuntime(
        provider=None, publisher=publisher, provenance_log=log)

    await runtime.decide(make_request("生成一个三维分析工作台页面"))
    entries = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
    ]
    scene = entries[-1]
    assert scene["event"] == "generation"
    assert scene["generator"] == "offline"
    assert scene["page_kind"] == "scene"
    assert scene["outcome"] == "published"
    assert scene["degrade_reason"] is None
    assert scene["artifact"]["artifact_id"].startswith("page-")
    assert scene["profile"] is None and scene["model"] is None
    assert scene["contract"]["template"] == "assembly-workbench:2"
    assert scene["contract"]["engine"]["name"] == "three.js"

    await runtime.decide(make_request("演示一个立方体"))
    demo = json.loads(
        log.read_text(encoding="utf-8").splitlines()[-1])
    assert demo["page_kind"] == "html"
    assert demo["artifact"]["artifact_id"] == "demo-page"
    assert demo["contract"] == {
        "template": None, "template_schema_sha256": None, "engine": None,
    }

    # 纯文本回答不占用 provenance。
    before = len(log.read_text(encoding="utf-8").splitlines())
    await runtime.decide(make_request("你好"))
    assert len(log.read_text(encoding="utf-8").splitlines()) == before
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offline_provenance_records_degradation(tmp_path):
    log = tmp_path / "provenance.jsonl"
    runtime = AgentRuntime(provider=None, provenance_log=log)
    await runtime.decide(make_request("生成一个三维分析工作台页面"))
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["generator"] == "offline"
    assert entry["outcome"] == "text_only"
    assert entry["page_kind"] == "none"
    assert entry["artifact"] is None
    assert entry["degrade_reason"] == "no_publisher"
    assert entry["contract"]["template"] == "assembly-workbench:2"
    await runtime.aclose()


# -- Phase 1: generation provenance（内容无关的出处记录） --------------------


@pytest.mark.asyncio
async def test_provenance_records_published_page_without_content(tmp_path):
    from xuanji_shu import profiles

    log = tmp_path / "provenance.jsonl"
    provider = AnthropicProvider(
        api_key="test", model="panel-model",
        transport=anthropic_page_mock(),
        publish_base_url="http://shu.invalid",
        provenance_log=log,
    )
    request = make_request(allowed_tools=[PAGE_RENDER_TOOL])
    await provider.decide(request)
    raw = log.read_text(encoding="utf-8")
    entry = json.loads(raw.splitlines()[-1])
    assert entry["event"] == "generation"
    assert entry["outcome"] == "published"
    assert entry["page_kind"] == "html"
    assert entry["degrade_reason"] is None
    assert entry["artifact"]["artifact_id"] == "page-r1"
    assert entry["profile"] == {
        "id": "default", "version": 1,
        "integrity": profiles.resolve_profile(None).integrity,
    }
    assert entry["prompt_override"] is False
    assert entry["model"] == {
        "provider": "AnthropicProvider", "name": "panel-model",
    }
    assert entry["prompt_sha256"] == hashlib.sha256(
        profiles.render_system_prompt(request.ui_catalog).encode("utf-8")
    ).hexdigest()
    assert entry["input_sha256"] == hashlib.sha256(
        request.text.encode("utf-8")).hexdigest()
    assert entry["contract"]["template"] == "assembly-workbench:2"
    assert entry["contract"]["engine"]["name"] == "three.js"
    assert entry["duration_ms"] >= 0
    # 内容无关：用户文本与页面 HTML 都不落日志。
    assert request.text not in raw
    assert PAGE_HTML not in raw
    await provider.aclose()


@pytest.mark.asyncio
async def test_provenance_marks_prompt_override(tmp_path):
    log = tmp_path / "provenance.jsonl"
    provider = AnthropicProvider(
        api_key="test", model="m", transport=anthropic_page_mock(),
        publish_base_url="http://shu.invalid", provenance_log=log,
        system_prompt="CUSTOM {components}",
    )
    await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["prompt_override"] is True
    await provider.aclose()


@pytest.mark.asyncio
async def test_provenance_records_graceful_degradation(tmp_path):
    log = tmp_path / "provenance.jsonl"
    provider = AnthropicProvider(
        api_key="test", model="m", transport=anthropic_page_mock(),
        publish_base_url="http://shu.invalid", provenance_log=log,
    )
    decision = await provider.decide(make_request(allowed_tools=[]))
    assert decision.artifact_request is None
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["outcome"] == "text_only"
    assert entry["page_kind"] == "none"
    assert entry["artifact"] is None
    assert entry["degrade_reason"] == "not_granted"
    assert entry["contract"] == {
        "template": None, "template_schema_sha256": None, "engine": None,
    }
    await provider.aclose()


@pytest.mark.asyncio
async def test_provenance_records_scene_contract(tmp_path):
    log = tmp_path / "provenance.jsonl"
    provider = AnthropicProvider(
        auth_token="t",
        transport=scene_spec_mock(scene=copy.deepcopy(scene_template.DEFAULT_SPEC)),
        publish_base_url="http://shu.invalid", provenance_log=log,
    )
    await provider.decide(make_request(allowed_tools=[PAGE_RENDER_TOOL]))
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["page_kind"] == "scene"
    assert entry["artifact"]["artifact_id"] == "page-r1"
    assert entry["contract"]["template"] == "assembly-workbench:2"
    assert entry["contract"]["template_schema_sha256"]
    await provider.aclose()


# -- 多轮场景编辑轻路线：上一轮 scene_spec 注入生成 envelope -------------------

def multi_round_scene_mock(envelopes: list, specs: list) -> httpx.MockTransport:
    """按轮次返回不同的 scene_spec，捕获每轮 envelope。"""
    publish = publish_handler()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/artifacts":
            return publish(request)
        envelope = user_envelope(request)
        envelopes.append(envelope)
        index = min(calls["n"], len(specs) - 1)
        calls["n"] += 1
        extra = {"scene_spec": specs[index]} if specs[index] is not None else {}
        return httpx.Response(200, json={"content": [{
            "type": "tool_use", "id": "t1", "name": "emit_decision",
            "input": decision_payload(envelope, **extra),
        }]})
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_explicit_scene_spec_previous_is_injected_next_to_page_template():
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=multi_round_scene_mock(envelopes, [None]),
        publish_base_url="http://127.0.0.1:8000",
    )
    baseline = copy.deepcopy(scene_template.DEFAULT_SPEC)
    request = make_request(allowed_tools=[PAGE_RENDER_TOOL])
    request.scene_spec_previous = baseline
    await provider.decide(request)
    envelope = envelopes[0]
    # 基线与 page_template 同场下发，且是本地校验后的 normalized spec
    assert envelope["scene_spec_previous"] == (
        scene_template.validate_scene_spec(baseline))
    assert "page_template" in envelope
    await provider.aclose()


@pytest.mark.asyncio
async def test_provider_remembers_published_spec_for_same_session():
    envelopes: list[dict] = []
    first_spec = copy.deepcopy(scene_template.load_example("industrial-ops"))
    provider = AnthropicProvider(
        auth_token="t",
        transport=multi_round_scene_mock(envelopes, [first_spec, None]),
        publish_base_url="http://127.0.0.1:8000",
    )
    tools = [PAGE_RENDER_TOOL]
    await provider.decide(make_request(allowed_tools=tools))
    # 首轮无基线；本轮发布的 normalized spec 成为下一轮 envelope 字段
    assert "scene_spec_previous" not in envelopes[0]
    modified = make_request("同一工作台增加告警展开视图",
                            allowed_tools=tools)
    await provider.decide(modified)
    assert envelopes[1]["scene_spec_previous"] == (
        scene_template.validate_scene_spec(first_spec))
    await provider.aclose()


@pytest.mark.asyncio
async def test_scene_spec_memory_is_not_shared_across_sessions():
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=multi_round_scene_mock(
            envelopes, [copy.deepcopy(scene_template.DEFAULT_SPEC), None]),
        publish_base_url="http://127.0.0.1:8000",
    )
    tools = [PAGE_RENDER_TOOL]
    await provider.decide(make_request(allowed_tools=tools))
    other = AgentRequest(
        session_id="s2", run_id="r2", device_id="panel-1",
        text="同一个工作台的展开视图", allowed_tools=tools,
    )
    await provider.decide(other)
    assert "scene_spec_previous" not in envelopes[1]
    await provider.aclose()


@pytest.mark.asyncio
async def test_invalid_explicit_scene_spec_previous_is_dropped():
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=multi_round_scene_mock(envelopes, [None]),
        publish_base_url="http://127.0.0.1:8000",
    )
    request = make_request(allowed_tools=[PAGE_RENDER_TOOL])
    request.scene_spec_previous = {"parts": []}  # 缺 title/style/panels
    await provider.decide(request)
    assert "scene_spec_previous" not in envelopes[0]
    await provider.aclose()


@pytest.mark.asyncio
async def test_explicit_scene_spec_previous_wins_over_session_memory():
    envelopes: list[dict] = []
    published_spec = copy.deepcopy(scene_template.DEFAULT_SPEC)
    explicit_spec = copy.deepcopy(scene_template.load_example("industrial-ops"))
    provider = AnthropicProvider(
        auth_token="t",
        transport=multi_round_scene_mock(envelopes, [published_spec, None]),
        publish_base_url="http://127.0.0.1:8000",
    )
    tools = [PAGE_RENDER_TOOL]
    await provider.decide(make_request(allowed_tools=tools))
    request = make_request(allowed_tools=tools)
    request.scene_spec_previous = explicit_spec
    await provider.decide(request)
    assert envelopes[1]["scene_spec_previous"] == (
        scene_template.validate_scene_spec(explicit_spec))
    await provider.aclose()


@pytest.mark.asyncio
async def test_scene_spec_memory_is_bounded_per_provider():
    envelopes: list[dict] = []
    provider = AnthropicProvider(
        auth_token="t",
        transport=multi_round_scene_mock(
            envelopes, [copy.deepcopy(scene_template.DEFAULT_SPEC)]),
        publish_base_url="http://127.0.0.1:8000",
    )
    tools = [PAGE_RENDER_TOOL]
    await provider.decide(make_request(allowed_tools=tools))
    for index in range(64):
        session = AgentRequest(
            session_id=f"session-{index}", run_id=f"r{index}",
            device_id="panel-1", text="生成工作台", allowed_tools=tools,
        )
        await provider.decide(session)
    from xuanji_shu.model_provider import MAX_TRACKED_SCENE_SESSIONS
    assert len(provider._scene_specs) == MAX_TRACKED_SCENE_SESSIONS
    # 最旧 session 已淘汰，新 session 在记忆中
    assert "s1" not in provider._scene_specs
    assert "session-63" in provider._scene_specs
    await provider.aclose()


SAMPLE_A2UI_SURFACE = {
    "components": [
        {"id": "root", "component": "Card", "child": "col"},
        {"id": "col", "component": "Column", "children": ["title", "confirm_btn"]},
        {"id": "title", "component": "Text", "variant": "caption", "text": {"@path": "/title"}},
        {
            "id": "confirm_btn",
            "component": "Button",
            "variant": "primary",
            "child": "confirm_txt",
            "action": {"event": {"name": "panel.confirm"}},
        },
        {"id": "confirm_txt", "component": "Text", "text": "确认"},
    ],
    "dataModel": {"title": "系统状态面板"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["anthropic", "openai"])
async def test_online_a2ui_surface_publishes_themed_host_page_and_provenance(
        kind, tmp_path):
    """在线模型产出官方 18 组件 a2ui_surface → 发布渲染器+主题+内嵌 wire 的 host 页。"""
    from xuanji_shu.web_runtime import a2ui as a2ui_mod

    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://10.0.2.2:8000"
    )
    asgi = httpx.ASGITransport(app=shu_app)
    seen_envelopes: list[dict] = []

    async def router(request: httpx.Request) -> httpx.Response:
        if request.url.host == "testserver":
            return await asgi.handle_async_request(request)
        body = json.loads(request.content)
        user_msg = [m for m in body["messages"] if m["role"] == "user"][-1]
        env = json.loads(user_msg["content"])
        seen_envelopes.append(env)
        decision = decision_payload(env, surface=None, a2ui_surface=SAMPLE_A2UI_SURFACE)
        if kind == "anthropic":
            return httpx.Response(200, json={
                "content": [{"type": "tool_use", "name": "emit_decision", "input": decision}],
            })
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(decision)}}],
        })

    prov_path = tmp_path / "prov.jsonl"
    transport = httpx.MockTransport(router)
    if kind == "anthropic":
        provider = AnthropicProvider(
            api_key="k", model="m", transport=transport,
            publish_base_url="http://testserver", provenance_log=prov_path,
        )
    else:
        provider = OpenAICompatibleProvider(
            api_key="k", model="m", transport=transport,
            publish_base_url="http://testserver", provenance_log=prov_path,
        )
    try:
        decision = await provider.decide(
            make_request("生成一个状态面板", allowed_tools=[PAGE_RENDER_TOOL])
        )
    finally:
        await provider.aclose()

    assert seen_envelopes[0]["a2ui_catalog"]["catalog_id"] == a2ui_mod.CATALOG_ID
    assert set(seen_envelopes[0]["a2ui_catalog"]["components"]) == a2ui_mod.BASIC_CATALOG_COMPONENTS
    assert seen_envelopes[0]["a2ui_catalog"]["default_theme"] == "luckin-dark"
    assert decision.artifact_request is not None
    ref = decision.artifact_request.artifact
    resolved = store.resolve(ref.artifact_id, ref.version, expected_integrity=ref.integrity)
    page_html = resolved["content"].decode("utf-8")
    assert "<!-- xuanji-a2ui-host:v1 -->" in page_html
    assert "../a2ui-renderer/v1" in page_html
    assert "../a2ui-theme-luckin-dark/v1" in page_html
    assert "系统状态面板" in page_html
    assert "panel.confirm" in page_html
    records = [json.loads(line) for line in prov_path.read_text().splitlines() if line]
    assert records[-1]["page_kind"] == "a2ui"
    assert records[-1]["outcome"] == "published"


@pytest.mark.asyncio
async def test_invalid_a2ui_surface_degrades_to_page_draft_or_text(tmp_path):
    """非法 a2ui_surface 不抛服务故障，自动回退到 page_draft 或纯文本。"""
    store = ArtifactStore(tmp_path / "artifacts")
    shu_app = create_shu_app(
        artifact_store=store, artifact_base_url="http://10.0.2.2:8000"
    )
    asgi = httpx.ASGITransport(app=shu_app)

    async def router(request: httpx.Request) -> httpx.Response:
        if request.url.host == "testserver":
            return await asgi.handle_async_request(request)
        body = json.loads(request.content)
        env = json.loads([m for m in body["messages"] if m["role"] == "user"][-1]["content"])
        bad_a2ui = {"components": [{"id": "root", "component": "NotAComponent"}]}
        decision = decision_payload(env, surface=None, a2ui_surface=bad_a2ui)
        return httpx.Response(200, json={
            "content": [{"type": "tool_use", "name": "emit_decision", "input": decision}],
        })

    prov_path = tmp_path / "prov.jsonl"
    provider = AnthropicProvider(
        api_key="k", model="m", transport=httpx.MockTransport(router),
        publish_base_url="http://testserver", provenance_log=prov_path,
    )
    try:
        decision = await provider.decide(
            make_request("做一个表单", allowed_tools=[PAGE_RENDER_TOOL])
        )
    finally:
        await provider.aclose()

    assert decision.artifact_request is None
    records = [json.loads(line) for line in prov_path.read_text().splitlines() if line]
    assert records[-1]["outcome"] == "text_only"
    assert records[-1]["degrade_reason"] == "invalid_spec"
