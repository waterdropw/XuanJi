import pytest

from xuanji_shu.contracts import (
    AgentDecision,
    DeviceHello,
    InputEvent,
    SurfaceAck,
    SurfaceSwitch,
    UiIntent,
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
        ui_intent={"component": "TextPanel", "props": {"text": "ok"}},
    )
    assert decision.ui_intent["component"] == "TextPanel"


def test_ui_intent_supports_recursive_children():
    intent = UiIntent(
        component="Column",
        props={"gap": 8},
        children=[UiIntent(component="Text", props={"text": "hello"})],
    )
    assert intent.component == "Column"
    assert intent.props == {"gap": 8}
    assert intent.children[0].component == "Text"
    assert intent.children[0].children == []


def test_ui_intent_defaults_are_independent():
    first = UiIntent(component="TextPanel")
    second = UiIntent(component="Text")
    first.props["tainted"] = True
    first.children.append(UiIntent(component="Text"))
    assert second.props == {}
    assert second.children == []


def test_ui_intent_rejects_empty_component():
    with pytest.raises(ValueError):
        UiIntent(component="")


def test_surface_switch_is_valid_and_optional_fields_default():
    message = SurfaceSwitch(
        surface_id="main",
        session_id="s1",
        view_rev=1,
        display="on",
        ui={"component": "TextPanel", "props": {"text": "ok"}},
    )
    assert message.surface_id == "main"
    assert message.view_rev == 1
    assert message.display == "on"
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
