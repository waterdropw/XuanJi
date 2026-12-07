"""Generation Lab: token guard, sandbox, profile browsing, runs and lint."""

from __future__ import annotations

from fastapi.testclient import TestClient

from xuanji_shu.contracts import AgentDecision
from xuanji_shu.lab import (
    PromptLabServer,
    RunStore,
    lint_system_prompt,
)

TOKEN = "test-lab-token"
HEADERS = {"X-Lab-Token": TOKEN}


class _FakeProvider:
    def __init__(self, decide):
        self._decide = decide
        self.closed = False

    async def decide(self, request):
        return await self._decide(request)

    async def aclose(self):
        self.closed = True


def _text_factory(body, profile):
    async def decide(request):
        return AgentDecision(
            session_id=request.session_id,
            run_id=request.run_id,
            message="ok",
            surface=None,
        )

    return _FakeProvider(decide)


def _failing_factory(body, profile):
    async def decide(request):
        raise RuntimeError("secret-prompt")

    return _FakeProvider(decide)


def make_lab(tmp_path, factory=_text_factory):
    server = PromptLabServer(
        tmp_path / "artifacts",
        token=TOKEN,
        base_url="http://testserver",
        run_db=tmp_path / "runs.db",
        provider_factory=factory,
    )
    return server, TestClient(server.app)


def test_index_is_sandboxed_and_carries_the_lab_token(tmp_path):
    _, client = make_lab(tmp_path)
    response = client.get("/")
    assert response.status_code == 200
    assert 'sandbox="allow-scripts allow-pointer-lock"' in response.text
    assert TOKEN in response.text
    assert "__LAB_TOKEN_JSON__" not in response.text
    assert response.headers["x-frame-options"] == "DENY"


def test_post_and_api_reads_require_the_lab_token(tmp_path):
    _, client = make_lab(tmp_path)
    body = {"prompt": "hi", "provider": "anthropic", "model": "m"}
    assert client.post("/api/generate", json=body).status_code == 403
    assert client.post(
        "/api/generate", json=body, headers={"X-Lab-Token": "wrong"},
    ).status_code == 403
    assert client.post("/api/lint", json={"system_prompt": "x"}).status_code == 403
    assert client.get("/api/profiles").status_code == 403
    assert client.get("/api/runs").status_code == 403


def test_profile_browsing_returns_shipped_assets(tmp_path):
    _, client = make_lab(tmp_path)
    profiles = client.get("/api/profiles", headers=HEADERS).json()["profiles"]
    assert [(p["id"], p["version"]) for p in profiles] == [
        ("default", 1), ("pagedraft", 1)]
    detail = client.get("/api/profiles/default/1", headers=HEADERS).json()
    assert "{components}" in detail["system_prompt"]
    assert len(detail["integrity"]) == 64
    assert client.get("/api/profiles/missing/1", headers=HEADERS).status_code == 404


def test_generate_records_a_text_only_run(tmp_path):
    _, client = make_lab(tmp_path)
    response = client.post("/api/generate", headers=HEADERS, json={
        "prompt": "你好", "provider": "anthropic", "model": "m",
        "profile_ref": "default:1",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["outcome"] == "text_only"
    assert data["page_kind"] == "none"
    assert data["profile"]["id"] == "default"
    assert isinstance(data["lint"], list)

    runs = client.get("/api/runs", headers=HEADERS).json()["runs"]
    assert len(runs) == 1
    assert runs[0]["id"] == data["run_id"]
    assert runs[0]["prompt"] == "你好"
    detail = client.get(f"/api/runs/{data['run_id']}", headers=HEADERS).json()
    assert detail["outcome"] == "text_only"


def test_generation_errors_do_not_echo_prompts(tmp_path):
    _, client = make_lab(tmp_path, factory=_failing_factory)
    response = client.post("/api/generate", headers=HEADERS, json={
        "prompt": "secret-prompt", "provider": "anthropic", "model": "m",
    })
    assert response.status_code == 500
    assert "secret-prompt" not in response.text
    assert "RuntimeError" in response.json()["detail"]
    run = client.get("/api/runs", headers=HEADERS).json()["runs"][0]
    assert run["outcome"] == "error"
    assert run["error"] == "RuntimeError"


def test_artifact_publish_contract_and_sandbox_cors(tmp_path):
    _, client = make_lab(tmp_path)
    published = client.post("/v1/artifacts", json={
        "artifact_id": "page-test",
        "content": "<!DOCTYPE html><html><body>ok</body></html>",
    })
    assert published.status_code == 200
    ref = published.json()
    assert ref["artifact_id"] == "page-test" and ref["version"] == 1

    served = client.get("/artifacts/page-test/v1")
    assert served.status_code == 200
    assert "ok" in served.text
    assert served.headers["access-control-allow-origin"] == "*"
    assert "text/html" in served.headers["content-type"]
    legacy = client.get("/api/artifact/page-test/1")
    assert legacy.status_code == 200 and "ok" in legacy.text

    # Browser cross-origin publishes are rejected; server publishers carry no
    # Origin header.
    assert client.post("/v1/artifacts", headers={"Origin": "http://evil"}, json={
        "artifact_id": "page-evil", "content": "x",
    }).status_code == 403


def test_qemu_endpoint_requires_token_and_existing_artifact(tmp_path):
    _, client = make_lab(tmp_path)
    body = {"artifact_id": "page-missing", "version": 1}
    assert client.post("/api/qemu/verify", json=body).status_code == 403
    assert client.post(
        "/api/qemu/verify", json=body, headers=HEADERS,
    ).status_code == 404


def test_lint_flags_missing_protocol_tokens():
    issues = lint_system_prompt("hello")
    messages = " ".join(issue["message"] for issue in issues)
    assert "{components}" in messages
    assert "scene_spec" in messages
    assert lint_system_prompt("")[0]["level"] == "error"


def test_spec_sources_list_and_load(tmp_path):
    _, client = make_lab(tmp_path)
    specs = client.get("/api/specs", headers=HEADERS).json()["specs"]
    assert ("default", "default") in {(s["name"], s["source"]) for s in specs}
    assert ("industrial-ops", "example") in {(s["name"], s["source"]) for s in specs}

    default = client.get("/api/specs/default", headers=HEADERS).json()
    assert default["source"] == "default" and default["spec"]["parts"]
    example = client.get("/api/specs/industrial-ops", headers=HEADERS).json()
    assert "rack-a1" in {part["id"] for part in example["spec"]["parts"]}
    assert client.get("/api/specs/missing", headers=HEADERS).status_code == 404


def test_spec_render_publishes_a_scene_page(tmp_path):
    _, client = make_lab(tmp_path)
    spec = client.get("/api/specs/default", headers=HEADERS).json()["spec"]
    spec["title"] = "Spec Editor Preview"
    response = client.post("/api/specs/render", headers=HEADERS, json={
        "spec": spec, "name": "preview-test",
    })
    assert response.status_code == 200
    data = response.json()
    artifact = data["artifact"]
    assert artifact["artifact_id"] == "spec-preview-test"
    page = client.get(
        f"/artifacts/{artifact['artifact_id']}/v{artifact['version']}")
    assert page.status_code == 200
    assert "Spec Editor Preview" in page.text
    assert "xuanji-scene-template:assembly-workbench:1" in page.text
    assert page.headers["access-control-allow-origin"] == "*"
    engine = client.get("/artifacts/threejs-engine/v1")
    assert engine.status_code == 200
    assert "javascript" in engine.headers["content-type"]


def test_spec_render_rejects_invalid_spec(tmp_path):
    _, client = make_lab(tmp_path)
    response = client.post("/api/specs/render", headers=HEADERS, json={
        "spec": {"title": "x", "style": "console", "parts": [],
                 "panels": {"parts": {}}},
    })
    assert response.status_code == 400
    assert "spec invalid" in response.json()["detail"]


def test_spec_draft_roundtrip_and_reserved_names(tmp_path):
    _, client = make_lab(tmp_path)
    spec = client.get("/api/specs/industrial-ops", headers=HEADERS).json()["spec"]
    spec["title"] = "Draft Workbench"
    saved = client.post(
        "/api/specs/drafts/my-draft", headers=HEADERS, json={"spec": spec})
    assert saved.status_code == 200

    specs = client.get("/api/specs", headers=HEADERS).json()["specs"]
    assert ("my-draft", "draft") in {(s["name"], s["source"]) for s in specs}
    draft = client.get("/api/specs/my-draft", headers=HEADERS).json()
    assert draft["source"] == "draft"
    assert draft["spec"]["title"] == "Draft Workbench"

    assert client.post(
        "/api/specs/drafts/default", headers=HEADERS, json={"spec": spec},
    ).status_code == 409
    assert client.post(
        "/api/specs/drafts/INVALID", headers=HEADERS, json={"spec": spec},
    ).status_code == 400
    assert client.delete(
        "/api/specs/drafts/my-draft", headers=HEADERS).status_code == 200
    assert client.get("/api/specs/my-draft", headers=HEADERS).status_code == 404


def test_template_info_endpoint(tmp_path):
    _, client = make_lab(tmp_path)
    data = client.get("/api/template", headers=HEADERS).json()
    assert data["name"] == "assembly-workbench"
    assert "industrial-ops" in data["examples"]
    assert "parts" in data["schema"]["properties"]


def test_spec_endpoints_require_token(tmp_path):
    _, client = make_lab(tmp_path)
    assert client.get("/api/specs").status_code == 403
    assert client.post("/api/specs/render", json={"spec": {}}).status_code == 403


def test_run_store_roundtrip(tmp_path):
    store = RunStore(tmp_path / "runs.db")
    try:
        row = store.record(provider="p", model="m", prompt="hi")
        assert store.get(row["id"])["prompt"] == "hi"
        assert store.list()[0]["id"] == row["id"]
    finally:
        store.close()
