import pytest

from xuanji_shu.contracts import (
    AgentDecision,
    DeviceHello,
    InputEvent,
    SurfaceAck,
    SurfaceSwitch,
)


def test_device_hello_rejects_empty_device_id():
    try:
        DeviceHello(device_id="", boot_id="b1", role="control", surfaces=["main"])
        assert False, "empty device_id must fail"
    except ValueError:
        pass


def test_agent_decision_is_structured():
    decision = AgentDecision(
        session_id="s1", run_id="r1", message="ok",
        surface={
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [
                {"id": "notice", "component": {"type": "TextPanel", "text": "ok"}},
            ],
            "dataModel": {},
        },
    )
    assert decision.surface["components"][0]["component"]["type"] == "TextPanel"


def test_agent_decision_surface_defaults_to_text_only():
    # A pure-text answer carries no surface at all; the orchestrator
    # renders the deterministic message panel for it.
    decision = AgentDecision(session_id="s1", run_id="r1", message="ok")
    assert decision.surface is None


def test_surface_supports_data_model_binding():
    decision = AgentDecision(
        session_id="s1", run_id="r1", message="hello",
        surface={
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [
                {"id": "notice", "component": {
                    "type": "TextPanel", "text": {"path": "$.dataModel.notice.text"}}},
            ],
            "dataModel": {"notice": {"text": "hello"}},
        },
    )
    assert decision.surface["components"][0]["component"]["text"] == {
        "path": "$.dataModel.notice.text"
    }
    assert decision.surface["dataModel"]["notice"]["text"] == "hello"


def test_surface_switch_is_valid_and_optional_fields_default():
    message = SurfaceSwitch(
        surface_id="main",
        session_id="s1",
        view_rev=1,
        display="on",
        ui={
            "surfaceId": "main",
            "catalogId": "xuanji/display@1",
            "components": [
                {"id": "notice", "component": {"type": "TextPanel", "text": "ok"}},
            ],
            "dataModel": {},
        },
    )
    assert message.surface_id == "main"
    assert message.view_rev == 1
    assert message.display == "on"
    assert message.ui["catalogId"] == "xuanji/display@1"
    assert message.input_seq is None
    assert message.event_id is None
    assert message.priority is None
    assert message.expires_at is None


def test_surface_switch_rejects_view_rev_below_one():
    with pytest.raises(ValueError):
        SurfaceSwitch(surface_id="main", session_id="s1", view_rev=0)


def test_surface_switch_display_is_limited_to_on_off():
    with pytest.raises(ValueError):
        SurfaceSwitch(surface_id="main", session_id="s1", view_rev=1, display="blink")
    assert SurfaceSwitch(surface_id="main", session_id="s1", view_rev=1, display="off").display == "off"
    assert SurfaceSwitch(surface_id="main", session_id="s1", view_rev=1).display is None


def test_surface_ack_requires_view_rev_at_least_one():
    ack = SurfaceAck(surface_id="main", view_rev=2)
    assert ack.surface_id == "main"
    assert ack.view_rev == 2
    assert ack.applied_at is None
    with pytest.raises(ValueError):
        SurfaceAck(surface_id="main", view_rev=0)
