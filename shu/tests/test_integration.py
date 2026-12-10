"""End-to-end /ws/v1 vertical loop: register, input, switch, ack, reconnect."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from xuanji_shu.agent_runtime import AgentUnavailable
from xuanji_shu.app import create_app
from xuanji_shu.contracts import AgentDecision, AgentRequest
from xuanji_shu.orchestrator import AGENT_ERROR_UI_TEXT, PAGE_UNAVAILABLE_UI_TEXT
from xuanji_shu.store import Store
from xuanji_shu.surfaces import SurfaceManager

from .helpers import panel_surface, surface_components

PANEL_HELLO = {
    "type": "device.hello",
    "device_id": "panel-1",
    "boot_id": "b1",
    "role": "control",
    "surfaces": ["main"],
}


def panel_input(seq=1, event_id="e1", device_id="panel-1", text="你好"):
    return {
        "type": "input.event",
        "event_id": event_id,
        "input_seq": seq,
        "device_id": device_id,
        "boot_id": "b1",
        "text": text,
    }


class FakeAgentClient:
    """Offline AgentClient double: a pure-text echo decision (no surface)."""

    def __init__(self, base_url: str = "", *, error=None, timeout=None):
        self.base_url = base_url
        self.error = error
        self.timeout = timeout
        self.requests: list[AgentRequest] = []
        self.closed = False

    async def decide(self, request: AgentRequest) -> AgentDecision:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message=request.text,
            surface=None,
        )

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def panel():
    """A connected, ready panel as ``(client, ws)``; the socket stays open."""
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        assert ws.receive_json()["type"] == "device.ready"
        yield client, ws


# -- brief Step 1: the vertical loop ------------------------------------------


def test_register_input_switch_and_ack():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json(panel_input())
        message = ws.receive_json()
        assert message["type"] == "surface.switch"
        assert message["view_rev"] == 1
        assert message["ui"]
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        assert ws.receive_json()["type"] == "surface.ack.ok"


def test_health_reports_ok():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_panel_fixture_is_ready_for_input(panel):
    client, ws = panel
    ws.send_json(panel_input())
    message = ws.receive_json()
    assert message["type"] == "surface.switch"
    assert message["input_seq"] == 1
    assert surface_components(message["ui"])["notice"]["text"] == "你好"


# -- reconnect: full snapshot, never patch history ----------------------------


def test_reconnect_replays_device_ready_and_full_snapshot():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        first_ready = ws.receive_json()
        ws.send_json(panel_input())
        switch = ws.receive_json()
        assert switch["type"] == "surface.switch"
        assert switch["view_rev"] == 1

    # same device, same boot, brand-new physical connection
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        ready = ws.receive_json()
        assert ready["type"] == "device.ready"
        assert ready["device_id"] == "panel-1"
        assert ready["boot_id"] == "b1"
        assert ready["connection_id"]
        assert ready["connection_id"] != first_ready["connection_id"]
        snapshot = ws.receive_json()
        assert snapshot["type"] == "surface.switch"
        assert snapshot["view_rev"] == 1  # the current revision, not bumped
        assert snapshot["ui"] == switch["ui"]
        assert "ops" not in snapshot  # a full snapshot, not patch history


def test_first_hello_has_no_snapshot_to_replay():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        ready = ws.receive_json()
        assert ready["type"] == "device.ready"
        # never-displayed surface: nothing follows the ready message,
        # so the next reply belongs to the next input
        ws.send_json(panel_input())
        assert ws.receive_json()["type"] == "surface.switch"


# -- input guards over the wire ----------------------------------------------


def test_input_before_hello_is_rejected():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(panel_input())
        message = ws.receive_json()
        assert message["type"] == "input.rejected"
        assert message["reason"] == "unregistered_connection"
        assert message["event_id"] == "e1"


def test_input_from_foreign_device_is_rejected(panel):
    client, ws = panel
    ws.send_json(panel_input(device_id="panel-2"))
    message = ws.receive_json()
    assert message["type"] == "input.rejected"
    assert message["reason"] == "device_mismatch"


def test_old_input_seq_is_rejected_over_the_wire(panel):
    client, ws = panel
    ws.send_json(panel_input(seq=2, event_id="e2"))
    fresh = ws.receive_json()
    assert fresh["input_seq"] == 2
    ws.send_json(panel_input(seq=1, event_id="e-old"))
    message = ws.receive_json()
    assert message["type"] == "input.rejected"
    assert message["reason"] == "stale_input_seq"


def test_agent_failure_shows_error_ui_over_the_wire():
    client = TestClient(
        create_app(
            database_path=":memory:",
            agent_client=FakeAgentClient(error=AgentUnavailable("down")),
        )
    )
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        ws.receive_json()
        # even an error notice must wake a blanked screen: the notice path
        # switches with display="on", never inheriting the blank's "off"
        response = client.post("/v1/devices/panel-1/surfaces/main/blank", json={"reason": "idle"})
        assert response.status_code == 200
        assert ws.receive_json()["type"] == "surface.blank"
        ws.send_json(panel_input())
        message = ws.receive_json()
        assert message["type"] == "surface.switch"
        notice = surface_components(message["ui"])["notice"]
        assert notice["type"] == "TextPanel"
        assert "服务暂时不可用" in notice["text"]
        assert message["display"] == "on"


# -- ack and resync ------------------------------------------------------------


def test_surface_ack_rejected_for_stale_view_rev(panel):
    client, ws = panel
    ws.send_json(panel_input())
    switch = ws.receive_json()
    ws.send_json(
        {"type": "surface.ack", "surface_id": "main", "view_rev": switch["view_rev"] + 5}
    )
    message = ws.receive_json()
    assert message["type"] == "surface.ack.rejected"
    assert message["current_view_rev"] == switch["view_rev"]


def test_surface_resync_returns_full_snapshot_without_bumping_rev(panel):
    client, ws = panel
    ws.send_json(panel_input())
    switch = ws.receive_json()
    ws.send_json({"type": "surface.resync", "surface_id": "main"})
    snapshot = ws.receive_json()
    assert snapshot["type"] == "surface.switch"
    assert snapshot["view_rev"] == switch["view_rev"]
    assert snapshot["ui"] == switch["ui"]
    assert "ops" not in snapshot


def test_unknown_message_type_keeps_the_connection_open(panel):
    client, ws = panel
    ws.send_json({"type": "mystery"})
    message = ws.receive_json()
    assert message["type"] == "error"
    assert message["code"] == "unknown_type"
    # the channel survives unknown traffic and still answers input
    ws.send_json(panel_input())
    assert ws.receive_json()["type"] == "surface.switch"


def test_malformed_input_event_reports_invalid_message():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json({"type": "input.event", "event_id": "e1"})  # missing fields
        message = ws.receive_json()
        assert message["type"] == "error"
        assert message["code"] == "invalid_message"
        ws.send_json(PANEL_HELLO)
        assert ws.receive_json()["type"] == "device.ready"


def test_second_connection_takes_over_the_same_device():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as old_ws:
        old_ws.send_json(PANEL_HELLO)
        old_ws.receive_json()
        with client.websocket_connect("/ws/v1") as new_ws:
            new_ws.send_json(PANEL_HELLO)
            new_ready = new_ws.receive_json()
            assert new_ready["type"] == "device.ready"

            # the zombie connection is refused, not trusted by its binding
            old_ws.send_json(panel_input())
            message = old_ws.receive_json()
            assert message["type"] == "input.rejected"
            assert message["reason"] == "superseded_connection"

            # the live connection answers normally
            new_ws.send_json(panel_input())
            switch = new_ws.receive_json()
            assert switch["type"] == "surface.switch"
            assert switch["view_rev"] == 1
            assert switch["input_seq"] == 1


# -- app lifecycle -------------------------------------------------------------


def test_app_shutdown_closes_agent_client():
    fake = FakeAgentClient()
    with TestClient(create_app(database_path=":memory:", agent_client=fake)) as client:
        assert client.get("/health").status_code == 200
    assert fake.closed is True


# -- CLI ------------------------------------------------------------------------


def test_shu_settings_default_to_loopback_and_honour_env(monkeypatch):
    from xuanji_shu.cli import shu_settings

    assert shu_settings({}) == {
        "database_path": "xuanji-shu.db",
        "db_journal_mode": "WAL",
        "agent_url": "http://127.0.0.1:8001",
        "agent_timeout": 25.0,
        "host": "127.0.0.1",
        "port": 8000,
        "artifact_dir": "xuanji-artifacts",
        "artifact_base_url": "",
    }
    settings = shu_settings(
        {
            "SHU_DB_PATH": "/var/lib/xuanji/shu.db",
            "SHU_DB_JOURNAL_MODE": "DELETE",
            "SHU_AGENT_URL": "http://10.0.0.2:9001",
            "XUANJI_MODEL_TIMEOUT_S": "3.5",
            "SHU_AGENT_TIMEOUT_S": "8.5",
            "SHU_HOST": "0.0.0.0",
            "SHU_PORT": "9101",
            "SHU_ARTIFACT_DIR": "/var/lib/xuanji/artifacts",
            "SHU_ARTIFACT_BASE_URL": "http://10.0.2.2:9101",
        }
    )
    assert settings == {
        "database_path": "/var/lib/xuanji/shu.db",
        "db_journal_mode": "DELETE",
        "agent_url": "http://10.0.0.2:9001",
        "agent_timeout": 8.5,
        "host": "0.0.0.0",
        "port": 9101,
        "artifact_dir": "/var/lib/xuanji/artifacts",
        "artifact_base_url": "http://10.0.2.2:9101",
    }


def test_run_shu_serves_the_app_on_configured_host_and_port(monkeypatch):
    from xuanji_shu import cli

    captured = {}

    class FakeUvicorn:
        def run(self, app, host=None, port=None):
            captured["app"], captured["host"], captured["port"] = app, host, port

    monkeypatch.setattr(cli, "uvicorn", FakeUvicorn())
    monkeypatch.setattr(cli, "AgentClient", FakeAgentClient)
    monkeypatch.delenv("XUANJI_MODEL_TIMEOUT_S", raising=False)
    monkeypatch.delenv("SHU_AGENT_TIMEOUT_S", raising=False)
    monkeypatch.setenv("SHU_DB_PATH", ":memory:")
    monkeypatch.setenv("SHU_PORT", "9101")
    cli.run_shu()
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 9101
    app = captured["app"]
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        with client.websocket_connect("/ws/v1") as ws:
            ws.send_json(PANEL_HELLO)
            assert ws.receive_json()["type"] == "device.ready"
    assert app.state.agent_client.closed is True
    # the double must mirror the real AgentClient's constructor: run_shu
    # now passes the configured timeout, defaulting to the real-model
    # budget (25s > the worker's 20s provider budget)
    assert app.state.agent_client.timeout == 25.0


def test_create_app_builds_agent_client_from_env_timeout(monkeypatch, tmp_path):
    """``SHU_AGENT_TIMEOUT_S`` wires through the non-CLI app factory too.

    Deployment entry points that build the app directly (systemd, tests,
    embeddings) must get the same real-model timeout as ``run_shu``.
    """
    from xuanji_shu import app as app_module

    captured = {}

    class RecordingClient:
        def __init__(self, base_url="", *, timeout=None):
            captured["base_url"] = base_url
            captured["timeout"] = timeout

        async def aclose(self):
            pass

    monkeypatch.setattr(app_module, "AgentClient", RecordingClient)
    monkeypatch.setenv("SHU_AGENT_URL", "http://10.1.2.3:7002")
    monkeypatch.setenv("XUANJI_MODEL_TIMEOUT_S", "7.5")
    monkeypatch.setenv("SHU_AGENT_TIMEOUT_S", "12.5")
    application = app_module.create_app(database_path=str(tmp_path / "shu.db"))
    assert captured == {"base_url": "http://10.1.2.3:7002", "timeout": 12.5}
    application.state.store.close()


@pytest.mark.parametrize("model_timeout, explicit, expected", [
    (None, None, 25.0), ("60", None, 65.0), ("60", "70", 70.0),
])
def test_default_app_client_uses_shared_deadline(monkeypatch, model_timeout, explicit, expected):
    from xuanji_shu import app as app_module
    from xuanji_shu.cli import shu_settings

    for name, value in (("XUANJI_MODEL_TIMEOUT_S", model_timeout), ("SHU_AGENT_TIMEOUT_S", explicit)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(app_module, "AgentClient", FakeAgentClient)
    application = app_module.create_app()
    try:
        assert application.state.agent_client.timeout == expected
        assert shu_settings()["agent_timeout"] == expected
    finally:
        application.state.store.close()


@pytest.mark.parametrize("env, error_name", [
    ({"XUANJI_MODEL_TIMEOUT_S": "60", "SHU_AGENT_TIMEOUT_S": "60"}, "SHU_AGENT_TIMEOUT_S"),
    ({"XUANJI_MODEL_TIMEOUT_S": "60", "SHU_AGENT_TIMEOUT_S": "25"}, "SHU_AGENT_TIMEOUT_S"),
    ({"XUANJI_MODEL_TIMEOUT_S": "nan"}, "XUANJI_MODEL_TIMEOUT_S"),
    ({"XUANJI_MODEL_TIMEOUT_S": "inf"}, "XUANJI_MODEL_TIMEOUT_S"),
    ({"SHU_AGENT_TIMEOUT_S": "nan"}, "SHU_AGENT_TIMEOUT_S"),
    ({"SHU_AGENT_TIMEOUT_S": "inf"}, "SHU_AGENT_TIMEOUT_S"),
])
def test_default_app_client_budget_fails_before_resource_creation(monkeypatch, env, error_name):
    from xuanji_shu import app as app_module

    for name in ("XUANJI_MODEL_TIMEOUT_S", "SHU_AGENT_TIMEOUT_S"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    def forbidden(*args, **kwargs):
        pytest.fail("invalid deadline must fail before constructing resources")

    monkeypatch.setattr(app_module, "AgentClient", forbidden)
    monkeypatch.setattr(app_module, "Store", forbidden)
    with pytest.raises(ValueError, match=error_name):
        app_module.create_app()


@pytest.mark.asyncio
async def test_injected_custom_client_does_not_validate_environment_budget(monkeypatch):
    import httpx
    from xuanji_shu.agent_client import AgentClient

    monkeypatch.setenv("XUANJI_MODEL_TIMEOUT_S", "60")
    monkeypatch.setenv("SHU_AGENT_TIMEOUT_S", "nan")
    client = AgentClient("http://agent", timeout=0.1, transport=httpx.MockTransport(
        lambda request: httpx.Response(503)))
    application = create_app(agent_client=client)
    try:
        assert application.state.agent_client is client
        assert client._timeout == 0.1
    finally:
        await client.aclose()
        application.state.store.close()


def test_run_agent_defaults_and_closes_provider(monkeypatch):
    from xuanji_shu import cli

    captured = {}

    class FakeUvicorn:
        def run(self, app, host=None, port=None):
            captured["app"], captured["host"], captured["port"] = app, host, port

    class FakeProvider:
        base_url = "https://example.invalid/v1"
        model = "fake-model"
        max_tokens = 131072
        timeout = 20.0
        max_concurrency = 4

        def __init__(self):
            self.closed = False
            # guards that aclose ran on the same loop that served requests,
            # never on a loop spun up after the server stopped
            self.closed_by_running_loop = None

        async def decide(self, request):
            raise AssertionError("not used in this test")

        async def aclose(self):
            self.closed = True
            self.closed_by_running_loop = asyncio.get_running_loop()

    fake_provider = FakeProvider()
    monkeypatch.setattr(cli, "uvicorn", FakeUvicorn())
    monkeypatch.setattr(cli, "provider_from_env", lambda: fake_provider)
    cli.run_agent()
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8001
    # uvicorn never really ran: the provider must still be open here, and
    # its release is owned by the app lifespan, not by run_agent
    assert fake_provider.closed is False
    with TestClient(captured["app"]) as client:
        assert client.get("/health").json()["status"] == "ok"
        serving_loop = client.portal.call(asyncio.get_running_loop)
        assert fake_provider.closed is False
    # the lifespan closed the provider, on the serving loop itself
    assert fake_provider.closed is True
    assert fake_provider.closed_by_running_loop is serving_loop


# -- brief Task 7: blank, server wake delivery, idle power ---------------------


def test_blank_then_server_present_wakes_surface(panel):
    client, ws = panel
    blank = client.post("/v1/devices/panel-1/surfaces/main/blank", json={"wake_mask": ["network"]}).json()
    assert blank["type"] == "surface.blank"
    assert ws.receive_json()["view_rev"] == blank["view_rev"]
    response = client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "evt-2", "session_id": "s2",
        "ui": panel_surface("告警"), "display": "on"
    })
    pushed = ws.receive_json()
    assert response.status_code == 200
    assert pushed["type"] == "surface.switch" and pushed["display"] == "on"
    assert pushed["view_rev"] > blank["view_rev"]


def test_expired_present_is_rejected(panel):
    client, _ = panel
    response = client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "old", "session_id": "s2", "expires_at": "2000-01-01T00:00:00Z",
        "ui": panel_surface("限时"), "display": "on"
    })
    assert response.status_code == 410
    # zero delivery: an expired present writes no view and pushes nothing
    assert client.app.state.store.get_surface_view("panel-1", "main") is None


def test_idle_policy_blanks_only_after_timeout(tmp_path):
    from xuanji_shu.power import IdlePowerPolicy

    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=panel_surface("在线"), display="on")
    policy = IdlePowerPolicy(manager, idle_seconds=30)
    t0 = datetime.now(timezone.utc)
    policy.mark_activity("panel-1", "main", t0)
    assert policy.expire_idle(t0 + timedelta(seconds=29)) == []
    blanks = policy.expire_idle(t0 + timedelta(seconds=31))
    assert [m["type"] for m in blanks] == ["surface.blank"]


# -- blank semantics: first blank without history, idempotent repeats ---------


def test_blank_without_prior_view_creates_first_blank_version(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    blank = manager.blank("panel-1", "main", wake_mask=["network"], reason="idle")
    assert blank["type"] == "surface.blank"
    assert blank["view_rev"] == 1
    assert blank["wake_mask"] == ["network"]
    assert manager.resync("panel-1", "main")["view_rev"] == 1
    # a registered surface can be blanked before any UI existed, and the
    # repeat is idempotent: no new revision, no screen transition
    again = manager.blank("panel-1", "main", wake_mask=["network"])
    assert again["view_rev"] == 1
    # the next real change still advances past the blank revision
    wake = manager.switch("panel-1", "main", "s1", ui=panel_surface("唤醒"), display="on")
    assert wake["view_rev"] == 2


def test_repeated_blank_is_idempotent_on_the_wire(panel):
    client, ws = panel
    first = client.post("/v1/devices/panel-1/surfaces/main/blank", json={"wake_mask": ["network"]}).json()
    assert first["type"] == "surface.blank"
    assert ws.receive_json()["view_rev"] == first["view_rev"]
    second = client.post("/v1/devices/panel-1/surfaces/main/blank", json={"wake_mask": ["network"]}).json()
    assert second["view_rev"] == first["view_rev"]
    # no duplicate blank was interleaved on the wire: the next message is the wake
    response = client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "evt-3", "session_id": "s3",
        "ui": panel_surface("唤醒"), "display": "on",
    })
    pushed = ws.receive_json()
    assert response.status_code == 200
    assert pushed["type"] == "surface.switch"
    assert pushed["view_rev"] == first["view_rev"] + 1


def test_idle_policy_does_not_reblank_and_respects_new_activity(tmp_path):
    from xuanji_shu.power import IdlePowerPolicy

    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=panel_surface("在线"), display="on")
    policy = IdlePowerPolicy(manager, idle_seconds=30)
    t0 = datetime.now(timezone.utc)
    policy.mark_activity("panel-1", "main", t0)
    assert [m["type"] for m in policy.expire_idle(t0 + timedelta(seconds=31))] == [
        "surface.blank"
    ]
    # already blank: staying idle far past the timeout blanks nothing again
    assert policy.expire_idle(t0 + timedelta(seconds=1000)) == []
    # a wake plus fresh activity postpones the next blank by the full timeout
    manager.switch("panel-1", "main", "s2", ui=panel_surface("再次唤醒"), display="on")
    policy.mark_activity("panel-1", "main", t0 + timedelta(seconds=1000))
    assert policy.expire_idle(t0 + timedelta(seconds=1029)) == []
    assert [m["type"] for m in policy.expire_idle(t0 + timedelta(seconds=1031))] == [
        "surface.blank"
    ]


# -- present guards -------------------------------------------------------------


def test_input_after_blank_wakes_the_surface(panel):
    """A device input must light the screen back up after an idle blank.

    Regression guard: the switch used to inherit the blanked view's
    display="off", leaving stored state reading "UI present but off" and
    giving the device no wake signal at all.
    """
    client, ws = panel
    ws.send_json(panel_input(seq=1, event_id="e1"))
    assert ws.receive_json()["type"] == "surface.switch"

    response = client.post("/v1/devices/panel-1/surfaces/main/blank", json={"reason": "test"})
    assert response.status_code == 200
    assert ws.receive_json()["type"] == "surface.blank"

    ws.send_json(panel_input(seq=2, event_id="e2"))
    switch = ws.receive_json()
    assert switch["type"] == "surface.switch"
    assert switch["display"] == "on"
    view = client.app.state.store.get_surface_view("panel-1", "main")
    assert view["display"] == "on"


def test_reconnect_after_expiry_replays_blank_not_stale_content(panel):
    """A reconnecting device never receives an expired snapshot (§12.4).

    The wire switch carries the same ``expires_at`` that lands in the
    store; once the stored deadline has passed, the ``device.hello``
    snapshot replay answers with ``surface.blank`` (reason "expired")
    instead of lighting the screen with stale content.
    """
    client, ws = panel
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    response = client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "evt-exp", "session_id": "s-exp",
        "ui": panel_surface("限时提醒"),
        "expires_at": future,
    })
    assert response.status_code == 200
    switch = ws.receive_json()  # live push mirrors what the store keeps
    assert switch["type"] == "surface.switch"
    assert switch["expires_at"] == future
    assert client.app.state.store.get_surface_view("panel-1", "main")["expires_at"] == future

    # time moves past the deadline: rewrite the stored view as one whose
    # expires_at already passed (the only clock the replay path reads)
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    view = client.app.state.store.get_surface_view("panel-1", "main")
    client.app.state.store.save_surface_view(
        device_id="panel-1", surface_id="main", session_id="s-exp", display="on",
        ui=view["ui"], expires_at=past,
    )

    with client.websocket_connect("/ws/v1") as ws2:
        ws2.send_json(PANEL_HELLO)
        assert ws2.receive_json()["type"] == "device.ready"
        message = ws2.receive_json()
        assert message["type"] == "surface.blank"
        assert message["reason"] == "expired"
        assert "ui" not in message


def test_present_rejects_unknown_component_without_delivery(panel):
    client, ws = panel
    response = client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "e", "session_id": "s",
        "ui": {
            "surfaceId": "main", "catalogId": "xuanji/display@1",
            "components": [{"id": "x", "component": {"type": "WebView"}}],
        },
        "display": "on",
    })
    assert response.status_code == 422
    assert client.app.state.store.get_surface_view("panel-1", "main") is None


def test_present_without_a_connected_device_still_switches():
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        ws.receive_json()
    response = client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "evt-off", "session_id": "s-off",
        "ui": panel_surface("离线投递"), "display": "on",
    })
    assert response.status_code == 200
    message = response.json()
    assert message["type"] == "surface.switch"
    assert message["view_rev"] == 1
    # the snapshot waits in the store; a reconnecting device replays it
    snapshot = client.app.state.orchestrator.snapshot("panel-1", "main")
    assert surface_components(snapshot["ui"])["notice"]["text"] == "离线投递"


# -- idle wiring inside the app --------------------------------------------------


def test_input_and_present_refresh_idle_activity(panel):
    client, ws = panel
    policy = client.app.state.idle_policy
    registered = policy.last_activity("panel-1", "main")
    assert registered is not None  # registration starts the idle timer
    ws.send_json(panel_input())
    ws.receive_json()
    after_input = policy.last_activity("panel-1", "main")
    assert after_input > registered
    client.post("/v1/devices/panel-1/surfaces/main/present", json={
        "event_id": "evt-4", "session_id": "s4",
        "ui": panel_surface("主动显示"), "display": "on",
    })
    ws.receive_json()  # consume the pushed switch
    assert policy.last_activity("panel-1", "main") > after_input


def test_lifespan_idle_blank_reaches_the_websocket():
    # idle_seconds=0: the very first scheduler tick blanks the registered
    # surface, so the test never waits on wall-clock time
    client = TestClient(
        create_app(
            database_path=":memory:",
            agent_client=FakeAgentClient(),
            idle_seconds=0,
        )
    )
    with client:
        with client.websocket_connect("/ws/v1") as ws:
            ws.send_json(PANEL_HELLO)
            assert ws.receive_json()["type"] == "device.ready"
            message = ws.receive_json()
            assert message["type"] == "surface.blank"
            assert message["wake_mask"] == ["network"]
            # the control connection survives the blank: resync still answers
            ws.send_json({"type": "surface.resync", "surface_id": "main"})
            snapshot = ws.receive_json()
            assert snapshot["type"] == "surface.blank"
            assert snapshot["view_rev"] == message["view_rev"]


def test_idle_seconds_default_comes_from_environment(monkeypatch):
    monkeypatch.setenv("SHU_IDLE_SECONDS", "12")
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    assert client.app.state.idle_policy.idle_seconds == 12
    monkeypatch.delenv("SHU_IDLE_SECONDS")
    client = TestClient(create_app(database_path=":memory:", agent_client=FakeAgentClient()))
    assert client.app.state.idle_policy.idle_seconds == 300


# -- fix round 1: idle scheduler resilience -------------------------------------


class _Boom(Exception):
    """Any non-RuntimeError failure: a store write, a push, anything."""


def test_idle_loop_survives_a_failing_tick(monkeypatch, caplog):
    import logging
    import time

    from xuanji_shu import app as app_module

    ticks = []

    class FlakyPolicy(app_module.IdlePowerPolicy):
        def expire_idle(self, now):
            ticks.append(1)
            if len(ticks) == 1:
                raise _Boom("store exploded")
            return super().expire_idle(now)

    monkeypatch.setattr(app_module, "IdlePowerPolicy", FlakyPolicy)
    client = TestClient(
        create_app(
            database_path=":memory:",
            agent_client=FakeAgentClient(),
            idle_seconds=0,
        )
    )
    with caplog.at_level(logging.ERROR, logger="xuanji_shu.app"):
        with client:
            with client.websocket_connect("/ws/v1") as ws:
                ws.send_json(PANEL_HELLO)
                assert ws.receive_json()["type"] == "device.ready"
                # the first tick raised; a later tick must still blank —
                # poll the store so a dead scheduler fails fast instead of
                # blocking on the websocket forever
                deadline = time.monotonic() + 10
                view = None
                while time.monotonic() < deadline:
                    view = client.app.state.store.get_surface_view("panel-1", "main")
                    if view is not None and view["ui"] is None:
                        break
                    time.sleep(0.05)
                assert view is not None and view["ui"] is None
                # the blank the recovered tick pushed is already queued
                assert ws.receive_json()["type"] == "surface.blank"
    assert len(ticks) >= 2  # the scheduler lived on past the failed tick
    # the failure was logged by safe class name, not silence
    assert any("_Boom" in record.message for record in caplog.records)


def test_shutdown_releases_resources_even_if_idle_scheduler_crashed(monkeypatch):
    from xuanji_shu import app as app_module

    async def crashing_loop(policy, pusher):
        raise _Boom("scheduler bug")

    monkeypatch.setattr(app_module, "_run_idle_policy", crashing_loop)
    fake = FakeAgentClient()
    with TestClient(create_app(database_path=":memory:", agent_client=fake)) as client:
        assert client.get("/health").json()["status"] == "ok"
    # the crashed scheduler neither skipped cleanup nor escaped shutdown
    assert fake.closed is True
    with pytest.raises(Exception):
        client.app.state.store.count_devices()


# -- 心跳保活与输入水位基线（session-surface-protocol §12.1） ----------------


def test_ping_pong_echoes_seq_without_timestamp(panel):
    """v2 心跳：seq 原样回显；不带时间戳（跨钟域 RTT 禁止）。"""
    client, ws = panel
    ws.send_json({"type": "ping", "seq": 42})
    assert ws.receive_json() == {"type": "pong", "seq": 42}
    ws.send_json({"type": "ping", "seq": 43})
    assert ws.receive_json() == {"type": "pong", "seq": 43}


def test_ready_returns_trusted_context(panel):
    client, ws = panel
    ws.send_json({**PANEL_HELLO, "protocol_ver": 1, "capabilities": ["touch"],
                  "location_ref": None})
    ready = ws.receive_json()
    assert ready["type"] == "device.ready"
    assert ready["role"] == "control"
    assert ready["location_ref"] == "unassigned"
    assert ready["protocol_ver"] == 1


def test_hello_last_input_seq_seeds_watermark():
    """重连时上报的 last_input_seq 播种水位：≤ 基线的输入判 stale。

    设备重启后 input_seq 从持久基线继续；不播种的话所有新输入都会被
    误判为落后（协议 §8.3/§12.1）。
    """
    client = TestClient(
        create_app(database_path=":memory:", agent_client=FakeAgentClient())
    )
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json({**PANEL_HELLO, "last_input_seq": 7})
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json(panel_input(seq=7, event_id="stale"))
        rejected = ws.receive_json()
        assert rejected["type"] == "input.rejected"
        assert rejected["reason"] == "stale_input_seq"
        ws.send_json(panel_input(seq=8, event_id="fresh"))
        assert ws.receive_json()["type"] == "surface.switch"


def test_silent_connection_is_swept_as_half_open():
    """心跳停止超过阈值的连接被清扫关闭，释放注册与推送目标。

    灭屏设备持续心跳则不受影响——只有真正的半开连接才会被判定。
    """
    import time as _time

    app = create_app(
        database_path=":memory:",
        agent_client=FakeAgentClient(),
        heartbeat_timeout=0.2,
        sweep_interval=0.05,
    )
    client = TestClient(app)
    with client:  # 进入 lifespan 上下文，心跳清扫任务才启动
        # 手动进出连接：服务端清扫关闭后，上下文退出再发 close 帧会
        # 抛 WebSocketDisconnected，属预期噪声，容错处理
        ws_cm = client.websocket_connect("/ws/v1")
        ws = ws_cm.__enter__()
        try:
            ws.send_json(PANEL_HELLO)
            assert ws.receive_json()["type"] == "device.ready"
            # 持续心跳的连接存活
            ws.send_json({"type": "ping", "seq": 1})
            assert ws.receive_json()["type"] == "pong"
            _time.sleep(0.5)
            with pytest.raises(Exception):
                ws.send_json({"type": "ping", "seq": 2})
                ws.receive_json()
        finally:
            with suppress(Exception):
                ws_cm.__exit__(None, None, None)


# -- device capability negotiation (§12.5) -------------------------------------


def test_negotiation_prunes_artifact_product_without_page_view():
    """无 page.view 的设备：请求侧剔除 artifact_request，agent 超集产物
    被拒为 capability_unavailable 时降级为页面能力专用提示。"""
    agent = FakeAgentClient(error=AgentUnavailable(
        "decision used artifact_request", code="capability_unavailable"))
    client = TestClient(create_app(database_path=":memory:", agent_client=agent))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json({**PANEL_HELLO, "capabilities": ["touch"]})
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json(panel_input())
        message = ws.receive_json()
    assert agent.requests[0].agent_capabilities == ["ui_intent", "action_request"]
    assert agent.requests[0].device_capabilities == ["touch"]
    notice = surface_components(message["ui"])["notice"]
    assert notice["text"] == PAGE_UNAVAILABLE_UI_TEXT


def test_negotiation_keeps_artifact_product_with_page_view():
    """有 page.view 的设备：完整产物集照常宣告，能力错误仍是通用服务提示。"""
    agent = FakeAgentClient(error=AgentUnavailable(
        "model gateway down", code="unreachable"))
    client = TestClient(create_app(database_path=":memory:", agent_client=agent))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json({**PANEL_HELLO,
                      "capabilities": ["touch", "page.view", "webgl"]})
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json(panel_input())
        message = ws.receive_json()
    assert agent.requests[0].agent_capabilities == [
        "ui_intent", "action_request", "artifact_request"]
    assert agent.requests[0].device_capabilities == sorted(
        ["touch", "page.view", "webgl"])
    notice = surface_components(message["ui"])["notice"]
    assert notice["text"] == AGENT_ERROR_UI_TEXT


def test_negotiation_defaults_to_full_products_for_legacy_hello():
    """旧设备 hello 未带 capabilities：按全能力语义，生成链路不降级。"""
    agent = FakeAgentClient()
    client = TestClient(create_app(database_path=":memory:", agent_client=agent))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json(PANEL_HELLO)
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json(panel_input())
        assert ws.receive_json()["type"] == "surface.switch"
    assert agent.requests[0].agent_capabilities == [
        "ui_intent", "action_request", "artifact_request"]
    # hello 未上报：存储侧补为全能力（§12.5 兼容规则）
    assert agent.requests[0].device_capabilities == [
        "page.a2ui", "page.view", "touch", "webgl"]


def test_negotiation_cleans_unknown_capabilities():
    """未知能力词汇清洗丢弃：不透传给生成侧；清洗后仍缺 page.view 时
    artifact_request 同步被剔除。"""
    agent = FakeAgentClient()
    client = TestClient(create_app(database_path=":memory:", agent_client=agent))
    with client.websocket_connect("/ws/v1") as ws:
        ws.send_json({**PANEL_HELLO, "capabilities": ["touch", "warp.drive"]})
        assert ws.receive_json()["type"] == "device.ready"
        ws.send_json(panel_input())
        assert ws.receive_json()["type"] == "surface.switch"
    assert agent.requests[0].device_capabilities == ["touch"]
    assert agent.requests[0].agent_capabilities == ["ui_intent", "action_request"]
