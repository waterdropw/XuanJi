import httpx
from xuanji_shu.contracts import AgentRequest


def make_request(text: str) -> AgentRequest:
    return AgentRequest(session_id="s1", run_id="r1", device_id="panel-1", text=text)


def failing_transport() -> httpx.MockTransport:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("forced test failure", request=request)
    return httpx.MockTransport(fail)
