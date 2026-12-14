import httpx
from xuanji_shu.contracts import AgentRequest
from xuanji_shu.ui import CATALOG_ID


def make_request(text: str) -> AgentRequest:
    return AgentRequest(session_id="s1", run_id="r1", device_id="panel-1", text=text)


def panel_surface(text: str, *, surface_id: str = "main") -> dict:
    """Minimal valid A2UI v1.0 surface: one TextPanel notice component."""
    return {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "components": [
            {"id": "notice", "component": {"type": "TextPanel", "text": text}},
        ],
        "dataModel": {},
    }


def text_surface(text: str, *, surface_id: str = "main") -> dict:
    """A2UI surface whose rendered text lives in a patchable dataModel."""
    return {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "components": [
            {"id": "notice", "component": {
                "type": "TextPanel", "text": {"path": "$.dataModel.notice.text"}}},
        ],
        "dataModel": {"notice": {"text": text}},
    }


def surface_components(ui: dict) -> dict:
    """Map component id → component object for a surface ``ui`` payload."""
    return {entry["id"]: entry["component"] for entry in ui["components"]}


def failing_transport() -> httpx.MockTransport:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("forced test failure", request=request)
    return httpx.MockTransport(fail)
