"""G1 页面制品链路：ArtifactStore、契约引用语义与编排展示路径。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xuanji_shu.app import create_app
from xuanji_shu.artifacts import ArtifactStore
from xuanji_shu.contracts import AgentDecision, AgentRequest, ArtifactRequest
from xuanji_shu.ui import validate_surface

PAGE_HTML = "<!DOCTYPE html><html><body><h1>璇玑 G1 页面</h1></body></html>"


def ref_of(meta: dict) -> dict:
    return {
        "artifact_id": meta["artifact_id"],
        "version": meta["version"],
        "integrity": meta["integrity"],
    }


# -- ArtifactStore ------------------------------------------------------------

def test_publish_creates_version_one_with_integrity(tmp_path: Path):
    store = ArtifactStore(tmp_path)
    meta = store.publish("demo-page", PAGE_HTML)
    assert meta["artifact_id"] == "demo-page"
    assert meta["version"] == 1
    assert meta["integrity"] == hashlib.sha256(PAGE_HTML.encode()).hexdigest()
    assert meta["size"] == len(PAGE_HTML.encode())


def test_publish_is_idempotent_for_identical_content(tmp_path: Path):
    store = ArtifactStore(tmp_path)
    first = store.publish("demo-page", PAGE_HTML)
    second = store.publish("demo-page", PAGE_HTML)
    assert second["version"] == first["version"] == 1


def test_publish_appends_new_version_and_old_version_stays_readable(tmp_path: Path):
    store = ArtifactStore(tmp_path)
    store.publish("demo-page", PAGE_HTML)
    meta = store.publish("demo-page", PAGE_HTML + "<p>v2</p>")
    assert meta["version"] == 2
    old = store.resolve("demo-page", 1)
    assert old["content"] == PAGE_HTML.encode()
    new = store.resolve("demo-page", 2)
    assert new["content"].endswith(b"<p>v2</p>")
    assert store.resolve("demo-page")["version"] == 2


def test_resolve_verifies_stored_and_expected_integrity(tmp_path: Path):
    store = ArtifactStore(tmp_path)
    meta = store.publish("demo-page", PAGE_HTML)
    assert store.resolve(
        "demo-page", 1, expected_integrity=meta["integrity"]
    )["content"] == PAGE_HTML.encode()
    with pytest.raises(ValueError):
        store.resolve("demo-page", 1, expected_integrity="0" * 64)


def test_resolve_rejects_unknown_artifact_or_version(tmp_path: Path):
    store = ArtifactStore(tmp_path)
    store.publish("demo-page", PAGE_HTML)
    with pytest.raises(ValueError):
        store.resolve("nope")
    with pytest.raises(ValueError):
        store.resolve("demo-page", 9)


def test_publish_rejects_invalid_id_oversized_content(tmp_path: Path):
    store = ArtifactStore(tmp_path)
    for bad_id in ["Demo", "../evil", "a" * 65, "", "x_y"]:
        with pytest.raises(ValueError):
            store.publish(bad_id, PAGE_HTML)
    with pytest.raises(ValueError):
        store.publish("demo-page", "x" * (2 * 1024 * 1024 + 1))


# -- 契约与设备校验 ------------------------------------------------------------

def test_decision_accepts_artifact_request_reference():
    decision = AgentDecision(
        session_id="s1", run_id="r1", message="看这个",
        artifact_request=ArtifactRequest.model_validate({
            "artifact": {"artifact_id": "demo-page", "version": 1,
                         "integrity": "a" * 64},
        }),
    )
    assert decision.artifact_request.artifact.artifact_id == "demo-page"
    assert decision.contract_ver == 1


def test_artifact_ref_rejects_non_sha_integrity_and_bad_slugs():
    from pydantic import ValidationError

    def make(artifact_id="demo", integrity="a" * 64):
        return {"artifact": {"artifact_id": artifact_id, "version": 1,
                             "integrity": integrity}}

    with pytest.raises(ValidationError):
        ArtifactRequest.model_validate(make(integrity="xyz"))
    with pytest.raises(ValidationError):
        ArtifactRequest.model_validate(make(artifact_id="../evil"))


def test_device_surface_accepts_pageview_and_rejects_bad_src():
    good = {
        "surfaceId": "main",
        "catalogId": "xuanji/display@1",
        "components": [
            {"id": "p", "component": {
                "type": "PageView", "src": "http://10.0.2.2:8000/artifacts/demo/v1"}},
        ],
    }
    components = {entry["id"]: entry["component"]
                  for entry in validate_surface(good)["components"]}
    assert components["p"]["src"].startswith("http://")

    def surface_with(component: dict) -> dict:
        return {
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [{"id": "x", "component": component}],
            "dataModel": {},
        }

    for bad in [
        {"type": "PageView", "src": "javascript:alert(1)"},
        {"type": "PageView", "src": "data:text/html,<b>x</b>"},
        {"type": "PageView"},
        {"type": "TextPanel", "src": "https://evil"},
    ]:
        with pytest.raises(ValueError):
            validate_surface(surface_with(bad))


def test_device_surface_rejects_childless_pageview_with_children():
    bad = {
        "surfaceId": "main",
        "catalogId": "xuanji/display@1",
        "components": [
            {"id": "p", "component": {"type": "PageView", "src": "https://x",
                                      "children": ["t"]}},
            {"id": "t", "component": {"type": "TextPanel", "text": "in"}},
        ],
    }
    with pytest.raises(ValueError):
        validate_surface(bad)


# -- 端到端编排链路 ------------------------------------------------------------

PANEL_HELLO = {
    "type": "device.hello", "device_id": "panel-1", "boot_id": "b1",
    "role": "control", "surfaces": ["main"],
}


def panel_input(seq=1):
    return {
        "type": "input.event", "event_id": f"e{seq}", "input_seq": seq,
        "device_id": "panel-1", "boot_id": "b1", "text": "看页面",
    }


class ArtifactAgent:
    """Double：返回指向指定制品的 artifact_request 决策。"""

    def __init__(self, artifact: dict | None, *, artifact_id: str | None = None,
                 version: int | None = None):
        self._artifact = artifact
        self._artifact_id = artifact_id
        self._version = version

    async def decide(self, request: AgentRequest) -> AgentDecision:
        if self._artifact is None:
            artifact = {"artifact_id": self._artifact_id,
                        "version": self._version, "integrity": "b" * 64}
        else:
            artifact = self._artifact
        return AgentDecision(
            session_id=request.session_id, run_id=request.run_id,
            message="生成完成", surface=None,
            artifact_request={"artifact": artifact},
        )


def build_app(tmp_path: Path, agent):
    return create_app(
        agent_client=agent,
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
        artifact_base_url="http://testserver",
    )


def test_artifact_decision_switches_to_pageview_with_url(tmp_path: Path):
    store = ArtifactStore(tmp_path / "artifacts")
    meta = store.publish("demo-page", PAGE_HTML)
    agent = ArtifactAgent(ref_of(meta))
    app = create_app(
        agent_client=agent,
        artifact_store=store,
        artifact_base_url="http://testserver",
    )
    with TestClient(app) as client:
        with client.websocket_connect("/ws/v1") as ws:
            ws.send_json(PANEL_HELLO)
            ws.receive_json()  # device.ready
            ws.send_json(panel_input())
            reply = ws.receive_json()
    assert reply["type"] == "surface.switch"
    assert reply["display"] == "on"
    # 生成页自身承载内容：不再叠加壳层文本摘要。
    components = {entry["id"]: entry["component"] for entry in reply["ui"]["components"]}
    page = components["page"]
    assert page["type"] == "PageView"
    assert page["src"] == "http://testserver/artifacts/demo-page/v1"


def test_artifact_content_endpoint_serves_page_with_integrity_header(tmp_path: Path):
    app = build_app(tmp_path, agent=None)
    with TestClient(app) as client:
        meta = client.post("/v1/artifacts", json={
            "artifact_id": "demo-page", "content": PAGE_HTML,
        }).json()
        response = client.get("/artifacts/demo-page/v1")
        assert response.status_code == 200
        assert response.text == PAGE_HTML
        assert response.headers["x-artifact-integrity"] == meta["integrity"]
        assert response.headers["x-artifact-version"] == "1"
        assert response.headers["content-type"].startswith("text/html")
        # PageView 是 sandbox opaque origin：页面制品跨源 import() 引擎制品
        # 依赖该 CORS 头（e2e three 步骤实测此加载方式）
        assert response.headers["access-control-allow-origin"] == "*"
        # 外链资源 CSP：提示词纪律之外的第二道校验（§8.3 缝隙收口）。
        # opaque origin iframe 里 'self' 不匹配任何 URL：CSP 必须显式列出
        # 枢自身 origin（按请求 Host 动态生成）才能放行模块 import()/fetch。
        csp = response.headers["content-security-policy"]
        assert csp.startswith("default-src 'none'")
        assert "script-src 'self' http://testserver 'unsafe-inline'" in csp
        assert "connect-src 'self' http://testserver" in csp
        assert "object-src 'none'" in csp
        # 未知版本 404；重复发布同内容不追加版本
        assert client.get("/artifacts/demo-page/v9").status_code == 404
        again = client.post("/v1/artifacts", json={
            "artifact_id": "demo-page", "content": PAGE_HTML,
        }).json()
        assert again["version"] == 1


def test_artifact_content_endpoint_serves_javascript_engine(tmp_path: Path):
    """锁定的 Three.js 引擎按发布时的 content_type 以 ES module 提供。"""
    app = build_app(tmp_path, agent=None)
    with TestClient(app) as client:
        meta = client.post("/v1/artifacts", json={
            "artifact_id": "threejs-engine",
            "content": "export const REVISION = '170';",
            "content_type": "text/javascript; charset=utf-8",
        }).json()
        response = client.get("/artifacts/threejs-engine/v1")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/javascript")
        assert response.text == "export const REVISION = '170';"
        assert response.headers["x-artifact-integrity"] == meta["integrity"]
        assert response.headers["access-control-allow-origin"] == "*"


def test_unresolvable_artifact_degrades_to_notice_page(tmp_path: Path):
    agent = ArtifactAgent(None, artifact_id="ghost-page", version=1)
    app = build_app(tmp_path, agent)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/v1") as ws:
            ws.send_json(PANEL_HELLO)
            ws.receive_json()
            ws.send_json(panel_input())
            reply = ws.receive_json()
    assert reply["type"] == "surface.switch"
    notice = {entry["id"]: entry["component"] for entry in reply["ui"]["components"]}["notice"]
    assert notice["type"] == "TextPanel"
    assert "页面资源暂不可用" in notice["text"]


def test_artifact_disabled_store_degrades_to_notice_page(tmp_path: Path):
    agent = ArtifactAgent(None, artifact_id="demo-page", version=1)
    app = create_app(agent_client=agent)  # 未启用制品托管
    with TestClient(app) as client:
        with client.websocket_connect("/ws/v1") as ws:
            ws.send_json(PANEL_HELLO)
            ws.receive_json()
            ws.send_json(panel_input())
            reply = ws.receive_json()
    notice = {entry["id"]: entry["component"] for entry in reply["ui"]["components"]}["notice"]
    assert notice["type"] == "TextPanel"
    assert "页面资源暂不可用" in notice["text"]


def test_enforce_quota_never_evicts_protected_artifacts(tmp_path: Path):
    import time

    store = ArtifactStore(tmp_path / "artifacts")
    store.publish("threejs-engine", "e")
    time.sleep(0.002)
    store.publish("page-a", "a" * 100)
    time.sleep(0.002)
    store.publish("page-a", "b" * 100)

    result = store.enforce_quota(150, protected_ids=["threejs-engine"])
    # Protected engine survives; the oldest unprotected version is evicted.
    assert store.resolve("threejs-engine", 1)["content"] == b"e"
    assert store.resolve("page-a", 2)["content"] == b"b" * 100
    with pytest.raises(ValueError):
        store.resolve("page-a", 1)
    assert result["versions"] == 1
    assert result["protected_versions"] == 1
    assert result["protected_bytes"] == 1


def test_protected_artifacts_can_leave_the_store_over_quota(tmp_path: Path):
    store = ArtifactStore(tmp_path / "artifacts")
    store.publish("threejs-engine", "x" * 100)
    store.publish("page-a", "y" * 100)

    result = store.enforce_quota(50, protected_ids=("threejs-engine",))
    # The engine alone exceeds the quota and is still retained.
    assert store.latest("threejs-engine") is not None
    assert store.total_size_bytes() >= 100
    assert result["protected_bytes"] == 100


def test_enforce_quota_without_protection_can_evict_the_engine(tmp_path: Path):
    store = ArtifactStore(tmp_path / "artifacts")
    store.publish("threejs-engine", "x" * 100)
    result = store.enforce_quota(10)
    assert store.latest("threejs-engine") is None
    assert result["versions"] == 1


def test_publish_endpoint_validates_payload(tmp_path: Path):
    app = build_app(tmp_path, agent=None)
    with TestClient(app) as client:
        assert client.post("/v1/artifacts", json={
            "artifact_id": "Bad_ID", "content": PAGE_HTML,
        }).status_code == 422
        assert client.post("/v1/artifacts", json={
            "artifact_id": "demo-page", "content": "",
        }).status_code == 422
        assert client.get("/v1/artifacts/missing").status_code == 404
        # 未启用托管的实例返回 503
        disabled = create_app(agent_client=None)
        with TestClient(disabled) as c2:
            assert c2.post("/v1/artifacts", json={
                "artifact_id": "demo-page", "content": PAGE_HTML,
            }).status_code == 503
