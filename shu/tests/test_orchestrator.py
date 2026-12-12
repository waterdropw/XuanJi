"""Input orchestration: routing, ordering, ownership and degradation."""

from __future__ import annotations

import pytest

from xuanji_shu.agent_runtime import AgentUnavailable
from xuanji_shu.contracts import AgentDecision, AgentRequest, DeviceHello, InputEvent
from xuanji_shu.orchestrator import (
    AGENT_ERROR_UI_TEXT,
    FALLBACK_DATA_KEY,
    UNSUPPORTED_ACTION_UI_TEXT,
    Orchestrator,
)
from xuanji_shu.store import Store

from .helpers import panel_surface, surface_components

HELLO = DeviceHello(device_id="panel-1", boot_id="b1", role="control", surfaces=["main"])


class StubAgentClient:
    """AgentClient double with one failure knob per concern."""

    def __init__(self, *, action_request: dict | None = None, error=None):
        self.action_request = action_request
        self.error = error
        self.requests: list[AgentRequest] = []

    async def decide(self, request: AgentRequest) -> AgentDecision:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message="来自模型",
            surface=panel_surface("来自模型"),
            action_request=self.action_request,
        )


def make_orchestrator(client) -> Orchestrator:
    return Orchestrator(Store(":memory:"), client)


def event(
    *,
    seq: int = 1,
    event_id: str = "e1",
    device_id: str = "panel-1",
    boot_id: str = "b1",
    surface_id: str = "main",
    session_id: str | None = None,
    text: str = "你好",
) -> InputEvent:
    return InputEvent(
        event_id=event_id,
        input_seq=seq,
        device_id=device_id,
        boot_id=boot_id,
        surface_id=surface_id,
        session_id=session_id,
        text=text,
    )


# -- happy path ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_input_routes_decision_into_versioned_switch():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    messages = await orch.handle_input(event(), connection_id="c1")
    assert [m["type"] for m in messages] == ["surface.switch"]
    switch = messages[0]
    assert switch["surface_id"] == "main"
    assert switch["view_rev"] == 1
    assert switch["input_seq"] == 1
    assert switch["event_id"] == "e1"
    assert surface_components(switch["ui"])["notice"]["text"] == "来自模型"
    assert FALLBACK_DATA_KEY not in switch["ui"]["dataModel"]
    assert switch["session_id"]


@pytest.mark.asyncio
async def test_handle_input_asks_the_agent_once_with_a_fresh_run():
    stub = StubAgentClient()
    orch = make_orchestrator(stub)
    orch.register(HELLO, "c1")
    await orch.handle_input(event(), connection_id="c1")
    await orch.handle_input(event(seq=2, event_id="e2"), connection_id="c1")
    assert [r.text for r in stub.requests] == ["你好", "你好"]
    assert stub.requests[0].device_id == "panel-1"
    assert stub.requests[0].allowed_tools == ["page.render"]
    assert stub.requests[0].run_id != stub.requests[1].run_id


# -- ownership and ordering ---------------------------------------------------


@pytest.mark.asyncio
async def test_handle_input_rejects_event_from_foreign_device():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    messages = await orch.handle_input(
        event(device_id="panel-2"), connection_id="c1"
    )
    assert messages == [
        {"type": "input.rejected", "event_id": "e1", "reason": "device_mismatch"}
    ]
    # no surface state was written for the rejected input
    assert orch.snapshot("panel-1", "main") is None


@pytest.mark.asyncio
async def test_handle_input_rejects_event_from_foreign_boot():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    messages = await orch.handle_input(event(boot_id="b2"), connection_id="c1")
    assert messages[0]["reason"] == "device_mismatch"
    assert orch.snapshot("panel-1", "main") is None


@pytest.mark.asyncio
async def test_handle_input_rejects_unknown_connection():
    orch = make_orchestrator(StubAgentClient())
    messages = await orch.handle_input(event(), connection_id="c-nope")
    assert messages[0]["reason"] == "unregistered_connection"
    assert orch.snapshot("panel-1", "main") is None


@pytest.mark.asyncio
async def test_old_input_seq_never_overrides_newer_surface():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    fresh = (await orch.handle_input(event(seq=2, event_id="e2"), connection_id="c1"))[0]
    assert fresh["view_rev"] == 1

    stale = await orch.handle_input(
        event(seq=1, event_id="e-old"), connection_id="c1"
    )
    assert stale[0]["type"] == "input.rejected"
    assert stale[0]["reason"] == "stale_input_seq"
    assert stale[0]["event_id"] == "e-old"

    replayed = await orch.handle_input(
        event(seq=2, event_id="e-dup"), connection_id="c1"
    )
    assert replayed[0]["reason"] == "stale_input_seq"

    # the surface still holds the newer view, untouched
    assert orch.snapshot("panel-1", "main")["view_rev"] == 1
    assert surface_components(orch.snapshot("panel-1", "main")["ui"])["notice"]["text"] == "来自模型"


@pytest.mark.asyncio
async def test_watermark_is_per_boot():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    await orch.handle_input(event(seq=2, event_id="e2"), connection_id="c1")
    reboot = DeviceHello(device_id="panel-1", boot_id="b2", role="control", surfaces=["main"])
    orch.register(reboot, "c2")
    messages = await orch.handle_input(
        event(seq=1, event_id="e-reboot", boot_id="b2"), connection_id="c2"
    )
    assert messages[0]["type"] == "surface.switch"


# -- degradation paths --------------------------------------------------------


class FallbackAgentClient(StubAgentClient):
    """AgentClient double returning an offline-fallback decision."""

    async def decide(self, request: AgentRequest) -> AgentDecision:
        self.requests.append(request)
        return AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message="离线兜底",
            surface=panel_surface("离线兜底"),
            fallback="offline",
            fallback_reason="model_quota",
        )


@pytest.mark.asyncio
async def test_offline_fallback_decision_marks_the_surface():
    stub = FallbackAgentClient()
    orch = make_orchestrator(stub)
    orch.register(HELLO, "c1")
    messages = await orch.handle_input(event(), connection_id="c1")
    ui = messages[0]["ui"]
    marker = ui["dataModel"][FALLBACK_DATA_KEY]
    assert marker["mode"] == "offline"
    assert marker["reason"] == "model_quota"
    assert marker["run_id"] == stub.requests[0].run_id
    # 页面本身不被改写，标记只是附加元数据
    assert surface_components(ui)["notice"]["text"] == "离线兜底"


@pytest.mark.asyncio
async def test_agent_failure_returns_deterministic_error_ui():
    orch = make_orchestrator(
        StubAgentClient(error=AgentUnavailable("agent worker returned HTTP 503"))
    )
    orch.register(HELLO, "c1")
    first = (await orch.handle_input(event(text="一"), connection_id="c1"))[0]
    second = (
        await orch.handle_input(event(seq=2, event_id="e2", text="二"), connection_id="c1")
    )[0]
    assert first["type"] == "surface.switch"
    notice = surface_components(first["ui"])["notice"]
    assert notice["type"] == "TextPanel"
    assert notice["text"] == AGENT_ERROR_UI_TEXT
    # deterministic: the error UI never varies with the failing request
    assert first["ui"] == second["ui"]
    # the error text carries no transport detail from the exception
    assert "503" not in notice["text"]


@pytest.mark.asyncio
async def test_unrenderable_decision_degrades_to_error_ui():
    class BadUiClient(StubAgentClient):
        async def decide(self, request):
            self.requests.append(request)
            return AgentDecision(
                session_id=request.session_id,
                run_id=request.run_id,
                message="bad",
                surface={
                    "surfaceId": "main",
                    "catalogId": "xuanji/display@1",
                    "components": [{"id": "x", "component": {"type": "WebView"}}],
                },
            )

    orch = make_orchestrator(BadUiClient())
    orch.register(HELLO, "c1")
    messages = await orch.handle_input(event(), connection_id="c1")
    assert messages[0]["type"] == "surface.switch"
    assert surface_components(messages[0]["ui"])["notice"]["text"] == AGENT_ERROR_UI_TEXT


@pytest.mark.asyncio
async def test_action_request_shows_notice_without_side_effects():
    stub = StubAgentClient(action_request={"action": "light.on", "idempotency_key": "k"})
    orch = make_orchestrator(stub)
    orch.register(HELLO, "c1")
    messages = await orch.handle_input(event(), connection_id="c1")
    assert [m["type"] for m in messages] == ["surface.switch"]
    switch = messages[0]
    assert surface_components(switch["ui"])["notice"]["text"] == UNSUPPORTED_ACTION_UI_TEXT
    # the only persisted effect is the notice itself; nothing was executed
    snapshot = orch.snapshot("panel-1", "main")
    assert surface_components(snapshot["ui"])["notice"]["text"] == UNSUPPORTED_ACTION_UI_TEXT


# -- sessions and connection lifecycle ---------------------------------------


@pytest.mark.asyncio
async def test_provided_session_id_is_reused():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    orch.present("panel-1", "main", session_id="s-keep", ui=panel_surface("你好"))
    first = (await orch.handle_input(event(session_id="s-keep"), connection_id="c1"))[0]
    second = (
        await orch.handle_input(
            event(seq=2, event_id="e2", session_id="s-keep"), connection_id="c1"
        )
    )[0]
    assert first["session_id"] == second["session_id"] == "s-keep"
    assert second["view_rev"] == 3


@pytest.mark.asyncio
async def test_repeated_inputs_without_session_id_reuse_one_session():
    """No explicit session_id must not mean a new session per input.

    Regression guard: every sessionless input used to mint a fresh session,
    growing the table without bound and splitting one device's consecutive
    inputs across unrelated conversations.
    """
    stub = StubAgentClient()
    orch = make_orchestrator(stub)
    orch.register(HELLO, "c1")
    first = (await orch.handle_input(event(), connection_id="c1"))[0]
    second = (
        await orch.handle_input(event(seq=2, event_id="e2"), connection_id="c1")
    )[0]
    third = (
        await orch.handle_input(event(seq=3, event_id="e3"), connection_id="c1")
    )[0]
    assert first["session_id"]
    assert first["session_id"] == second["session_id"] == third["session_id"]
    # the agent saw one continuous conversation, not three
    assert len({r.session_id for r in stub.requests}) == 1


@pytest.mark.asyncio
async def test_active_session_reuse_is_per_device():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    other = DeviceHello(
        device_id="panel-2", boot_id="b1", role="control", surfaces=["aux"]
    )
    orch.register(other, "c2")
    first = (await orch.handle_input(event(), connection_id="c1"))[0]
    foreign = (
        await orch.handle_input(
            event(device_id="panel-2", surface_id="aux"), connection_id="c2"
        )
    )[0]
    assert first["session_id"] != foreign["session_id"]


@pytest.mark.asyncio
async def test_explicit_session_id_cannot_replace_the_current_one():
    """Device input may name only the current session, not create another."""
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    implicit = (await orch.handle_input(event(), connection_id="c1"))[0]
    explicit = (
        await orch.handle_input(
            event(seq=2, event_id="e2", session_id="s-named"), connection_id="c1"
        )
    )[0]
    assert explicit["reason"] == "session_mismatch"
    assert orch.snapshot("panel-1", "main")["session_id"] == implicit["session_id"]
    assert orch._store.get_session("s-named") is None
    assert orch._store.input_watermark("panel-1", "b1") == 1


@pytest.mark.asyncio
async def test_active_session_survives_a_restart(tmp_path):
    """A restarted server continues the device's stored active session."""
    db = tmp_path / "shu.db"
    store = Store(db)
    orch = Orchestrator(store, StubAgentClient())
    orch.register(HELLO, "c1")
    before = (await orch.handle_input(event(), connection_id="c1"))[0]
    assert before["session_id"]
    store.close()

    # fresh process state: new store connection, new orchestrator, same disk
    reopened = Store(db)
    restarted = Orchestrator(reopened, StubAgentClient())
    restarted.register(HELLO, "c3")
    after = (
        await restarted.handle_input(event(seq=2, event_id="e2"), connection_id="c3")
    )[0]
    assert after["session_id"] == before["session_id"]
    reopened.close()


def test_register_rebinds_and_unbind_stops_input():
    orch = make_orchestrator(StubAgentClient())
    ready = orch.register(HELLO, "c1")
    assert ready["type"] == "device.ready"
    assert ready["device_id"] == "panel-1"
    assert ready["connection_id"] == "c1"
    orch.unbind("c1")


@pytest.mark.asyncio
async def test_unbound_connection_rejects_input():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    orch.unbind("c1")
    messages = await orch.handle_input(event(), connection_id="c1")
    assert messages[0]["reason"] == "unregistered_connection"


# -- fix round 1: a superseded connection must not write surfaces ------------


@pytest.mark.asyncio
async def test_zombie_connection_is_rejected_after_rebind():
    orch = make_orchestrator(StubAgentClient())
    orch.register(HELLO, "c1")
    first = (await orch.handle_input(event(), connection_id="c1"))[0]
    assert first["view_rev"] == 1

    # the same device/boot reconnects: c1 becomes a zombie
    orch.register(HELLO, "c2")
    rejected = await orch.handle_input(
        event(seq=2, event_id="e2"), connection_id="c1"
    )
    assert rejected == [
        {"type": "input.rejected", "event_id": "e2", "reason": "superseded_connection"}
    ]
    # zero surface writes: the view still holds the first input only
    snapshot = orch.snapshot("panel-1", "main")
    assert snapshot["view_rev"] == 1
    assert surface_components(snapshot["ui"])["notice"]["text"] == "来自模型"

    # the live connection keeps working and its input wins
    fresh = await orch.handle_input(
        event(seq=3, event_id="e3"), connection_id="c2"
    )
    assert fresh[0]["type"] == "surface.switch"
    assert fresh[0]["view_rev"] == 2
    assert fresh[0]["input_seq"] == 3
