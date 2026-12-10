"""SHU_DEMO 门控路由：/demo viewer 页与 /v1/demo/input 合成输入管线。

demo 端点只在 ``SHU_DEMO=1`` 时注册（生产环境不存在）。合成输入与端侧
真实触控走同一条 ``orchestrator.handle_input`` 管线：水位推进、Agent
decide、快照 switch、回复推回设备连接。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from xuanji_shu.app import create_app
from xuanji_shu.contracts import AgentDecision, AgentRequest


HELLO = {
    "type": "device.hello",
    "device_id": "demo-1",
    "boot_id": "b1",
    "role": "control",
    "surfaces": ["main"],
}


class EchoAgentClient:
    """纯文本 echo 决策（离线）：与 test_integration 的 FakeAgentClient 同语义。"""

    def __init__(self) -> None:
        self.requests: list[AgentRequest] = []

    async def decide(self, request: AgentRequest) -> AgentDecision:
        self.requests.append(request)
        return AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message=request.text,
            surface=None,
        )

    async def aclose(self) -> None:
        return None


@pytest.fixture
def demo_app(monkeypatch):
    monkeypatch.setenv("SHU_DEMO", "1")
    return create_app(database_path=":memory:", agent_client=EchoAgentClient())


def test_demo_routes_absent_without_env(monkeypatch):
    monkeypatch.delenv("SHU_DEMO", raising=False)
    client = TestClient(create_app(database_path=":memory:", agent_client=EchoAgentClient()))
    assert client.get("/demo").status_code == 404
    assert client.post("/v1/demo/input", json={"text": "hi"}).status_code == 404


def test_demo_viewer_served_when_enabled(demo_app):
    client = TestClient(demo_app)
    response = client.get("/demo")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "璇玑 Demo" in response.text
    assert "/v1/demo/input" in response.text


def test_demo_input_routes_through_pipeline(demo_app):
    client = TestClient(demo_app)
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(HELLO)
        assert ws.receive_json()["type"] == "device.ready"
        first = client.post("/v1/demo/input", json={"text": "生成咖啡订单页"})
        assert first.status_code == 200
        assert first.json() == {
            "device_id": "demo-1",
            "surface_id": "main",
            "input_seq": 1,
            "replies": ["surface.switch"],
        }
        switched = ws.receive_json()
        assert switched["type"] == "surface.switch"
        assert switched["view_rev"] == 1
        # 第二次请求水位 +1：合成事件与端侧事件共享同一去重/重放语义。
        second = client.post("/v1/demo/input", json={"text": "再来一张"})
        assert second.status_code == 200
        assert second.json()["input_seq"] == 2
        assert ws.receive_json()["view_rev"] == 2


def test_demo_input_requires_online_device(monkeypatch):
    monkeypatch.setenv("SHU_DEMO", "1")
    client = TestClient(create_app(database_path=":memory:", agent_client=EchoAgentClient()))
    assert client.post("/v1/demo/input", json={"text": "hi"}).status_code == 503
    assert client.post(
        "/v1/demo/input", json={"text": "hi", "device_id": "ghost"}
    ).status_code == 404


def test_demo_input_rejects_unknown_surface(demo_app):
    client = TestClient(demo_app)
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(HELLO)
        assert ws.receive_json()["type"] == "device.ready"
        response = client.post(
            "/v1/demo/input", json={"text": "hi", "surface_id": "side"}
        )
        assert response.status_code == 404
