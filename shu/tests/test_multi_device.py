"""Device-scoped views, conservative migration and persistent shared state."""

import asyncio
import sqlite3
import time
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from xuanji_shu.app import MAX_PENDING_INPUTS, SurfacePusher, create_app
from xuanji_shu.contracts import DeviceHello
from xuanji_shu.orchestrator import Orchestrator
from xuanji_shu.store import Store
from xuanji_shu.ui import validate_surface
from tests.test_integration import FakeAgentClient, PANEL_HELLO, panel_input
from tests.test_orchestrator import event

from .helpers import panel_surface, surface_components, text_surface


def connect(client, stack, device_id):
    ws = stack.enter_context(client.websocket_connect("/ws/v1"))
    ws.send_json({**PANEL_HELLO, "device_id": device_id})
    assert ws.receive_json()["type"] == "device.ready"
    return ws


def present(client, device_id, text="hello"):
    return client.post(f"/v1/devices/{device_id}/surfaces/main/present", json={
        "event_id": f"present-{device_id}", "session_id": "shared-session",
        "ui": text_surface(text),
    })


def subscribe(client, device_id, key="demo"):
    return client.post(f"/v1/shared/counters/{key}/subscribe", json={
        "device_id": device_id, "surface_id": "main", "session_id": "shared-session",
    })


def test_same_surface_names_are_isolated_and_legacy_api_refuses_ambiguity():
    app = create_app(agent_client=FakeAgentClient())
    with TestClient(app) as client, ExitStack() as stack:
        a = connect(client, stack, "panel-1")
        b = connect(client, stack, "panel-2")
        for action, body in (
            ("blank", {}),
            ("present", {"event_id": "e", "session_id": "s", "ui": panel_surface("e")}),
            ("patch", {"session_id": "s", "base_view_rev": 1, "ops": []}),
        ):
            assert client.post(f"/v1/surfaces/main/{action}", json=body).status_code == 409
        assert present(client, "panel-1", "A").status_code == 200
        assert a.receive_json()["ui"]["dataModel"]["notice"]["text"] == "A"
        assert present(client, "panel-2", "B").status_code == 200
        assert b.receive_json()["view_rev"] == 1
        client.post("/v1/devices/panel-1/surfaces/main/blank", json={})
        assert a.receive_json()["type"] == "surface.blank"
        b.send_json({"type": "surface.resync", "surface_id": "main", "device_id": "panel-1"})
        assert b.receive_json()["ui"]["dataModel"]["notice"]["text"] == "B"
        assert app.state.store.get_surface_view("panel-2", "main")["view_rev"] == 1
        assert client.post("/v1/devices/missing/surfaces/main/blank", json={}).status_code == 404


def test_patch_conflict_resync_same_revision_and_authorization():
    with TestClient(create_app(agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        present(client, "panel-1")
        ws.receive_json()
        path = "/v1/devices/panel-1/surfaces/main/patch"
        body = {"session_id": "shared-session", "base_view_rev": 1,
                "ops": [{"type": "updateDataModel",
                         "values": {"/notice/text": "patched"}}]}
        assert client.post(path, json=body).status_code == 200
        assert ws.receive_json()["type"] == "surface.patch"
        assert client.post(path, json=body).status_code == 409
        for _ in range(2):
            ws.send_json({"type": "surface.resync", "surface_id": "main"})
            snapshot = ws.receive_json()
            assert snapshot["view_rev"] == 2
            assert snapshot["ui"]["dataModel"]["notice"]["text"] == "patched"
        for message in (
            {"type": "surface.resync", "surface_id": "foreign"},
            {"type": "surface.ack", "surface_id": "foreign", "view_rev": 2},
            {"type": "surface.resync"},
        ):
            ws.send_json(message)
            assert ws.receive_json()["type"] == "error"
        unregistered = stack.enter_context(client.websocket_connect("/ws/v1"))
        for kind in ("surface.ack", "surface.resync"):
            unregistered.send_json({"type": kind, "surface_id": "main", "view_rev": 2})
            assert unregistered.receive_json()["type"] == "error"
        newer = connect(client, stack, "panel-1")
        newer.receive_json()
        for kind in ("surface.ack", "surface.resync"):
            ws.send_json({"type": kind, "surface_id": "main", "view_rev": 2})
            assert ws.receive_json()["type"] == "error"


def test_shared_counter_broadcast_independent_revisions_and_offline_restart(tmp_path):
    path = str(tmp_path / "shu.db")
    fake = FakeAgentClient()
    app = create_app(database_path=path, agent_client=fake)
    with TestClient(app) as client, ExitStack() as stack:
        a = connect(client, stack, "panel-1")
        b = connect(client, stack, "panel-2")
        assert client.get("/v1/shared/counters/demo").status_code == 404
        assert subscribe(client, "panel-1").status_code == 404
        assert client.post("/v1/shared/counters/demo").json()["value"] == 0
        present(client, "panel-1")
        a.receive_json()
        assert subscribe(client, "panel-1").status_code == 200
        a.receive_json()
        assert subscribe(client, "panel-2").status_code == 200
        # Subscription currently refreshes every subscriber.
        a.receive_json()
        b.receive_json()
        a.send_json(panel_input(text="counter.increment"))
        first, second = a.receive_json(), b.receive_json()
        # updateDataModel patches fan out to every subscriber
        assert first["type"] == second["type"] == "surface.patch"
        update = [{"type": "updateDataModel", "values": {"/counter/value": 1}}]
        assert first["ops"] == second["ops"] == update
        assert first["view_rev"] != second["view_rev"]
        assert first["session_id"] == second["session_id"] == "shared-session"
        assert first["input_seq"] == 1 and first["event_id"] == "e1"
        assert "input_seq" not in second and "event_id" not in second
        view = app.state.store.get_surface_view("panel-1", "main")["ui"]
        counter_components = surface_components(view)
        assert counter_components["value"]["type"] == "TextPanel"
        assert counter_components["value"]["text"] == {"path": "$.dataModel.counter.value"}
        assert view["dataModel"]["counter"]["value"] == 1
        assert not fake.requests
        # Same sequence, and same event id at a higher sequence, both no-ops.
        a.send_json(panel_input(text="counter.increment"))
        assert a.receive_json()["reason"] == "stale_input_seq"
        a.send_json(panel_input(seq=2, text="counter.increment"))
        assert a.receive_json()["reason"] == "duplicate_event_id"
        assert client.get("/v1/shared/counters/demo").json()["state_rev"] == 1
        b.send_json(panel_input(device_id="panel-2", text="counter.increment"))
        patch = b.receive_json()
        assert patch["ops"][0]["values"]["/counter/value"] == 2
        a.receive_json()
        stack.close()  # both offline; subscriptions survive
        with client.websocket_connect("/ws/v1") as online:
            online.send_json(PANEL_HELLO)
            online.receive_json()
            online.receive_json()
            online.send_json(panel_input(seq=3, event_id="e3", text="counter.increment"))
            third = online.receive_json()
            if "ui" in third:
                assert third["ui"]["dataModel"]["counter"]["value"] == 3
            else:
                assert third["ops"][0]["values"]["/counter/value"] == 3
        view = app.state.store.get_surface_view("panel-2", "main")["ui"]
        assert view["dataModel"]["counter"]["value"] == 3
        assert app.state.store.session_attached("shared-session", "panel-2", "main")
    restarted = create_app(database_path=path, agent_client=FakeAgentClient())
    with TestClient(restarted) as client, ExitStack() as stack:
        b = connect(client, stack, "panel-2")
        recovered = b.receive_json()
        assert recovered["ui"]["dataModel"]["counter"]["value"] == 3
        assert client.post("/v1/shared/counters/demo").json()["value"] == 3
        b.send_json(panel_input(seq=2, device_id="panel-2", text="counter.increment"))
        assert b.receive_json()["reason"] == "duplicate_event_id"
        b.send_json(panel_input(seq=2, event_id="b2", device_id="panel-2", text="counter.increment"))
        patch = b.receive_json()
        assert patch["ops"][0]["values"]["/counter/value"] == 4
        assert client.get("/v1/shared/counters/demo").json() == {"key": "demo", "value": 4, "state_rev": 4}


@pytest.mark.asyncio
@pytest.mark.parametrize("rebind", [False, True])
async def test_late_agent_result_cannot_replace_new_input(rebind):
    started, release = asyncio.Event(), asyncio.Event()

    class Delayed(FakeAgentClient):
        async def decide(self, request):
            if request.text == "old":
                started.set()
                await release.wait()
            return await super().decide(request)

    store = Store()
    orch = Orchestrator(store, Delayed())
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "old")
    pending = asyncio.create_task(orch.handle_input(event(text="old"), connection_id="old"))
    await started.wait()
    if rebind:
        orch.register(hello, "new")
    await orch.handle_input(event(seq=2, event_id="e2", text="new"), connection_id="new" if rebind else "old")
    release.set()
    assert (await pending)[0]["reason"] == "superseded_result"
    snapshot = orch.snapshot("panel-1", "main")
    assert surface_components(snapshot["ui"])["notice"]["text"] == "new"
    assert snapshot["view_rev"] == 1
    store.close()


@pytest.mark.asyncio
async def test_input_surface_session_spoof_and_connection_identity_are_rejected():
    store = Store()
    orch = Orchestrator(store, FakeAgentClient())
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "a")
    orch.register(hello.model_copy(update={"device_id": "panel-2"}), "b")
    orch.present("panel-2", "main", session_id="private", ui=panel_surface("私有"))
    await orch.handle_input(event(device_id="panel-2", session_id="private"), connection_id="b")
    assert (await orch.handle_input(event(surface_id="other"), connection_id="a"))[0]["reason"] == "surface_mismatch"
    assert (await orch.handle_input(event(session_id="private"), connection_id="a"))[0]["reason"] == "session_mismatch"
    with pytest.raises(ValueError):
        orch.register(hello.model_copy(update={"device_id": "panel-2"}), "a")
    assert store.get_session("private")["device_id"] == "panel-2"
    store.close()


@pytest.mark.parametrize("owners,session_owner,migrated", [
    (["a"], "a", True), (["a", "b"], "a", False), (["a"], "b", False), ([], "a", False),
])
def test_legacy_migration_only_materializes_corroborated_unique_owner(tmp_path, owners, session_owner, migrated):
    path = tmp_path / "legacy.db"
    store = Store(path)
    for device_id in set(owners + [session_owner]):
        store.upsert_device(device_id=device_id, boot_id="boot", role="control",
                            surfaces=["main"] if device_id in owners else [])
    store.create_session(session_owner, "session")
    store.close()
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE surface_views")
        conn.execute("CREATE TABLE surface_views (surface_id TEXT PRIMARY KEY, session_id TEXT, view_rev INTEGER, display TEXT, ui TEXT, wake_mask TEXT, reason TEXT, updated_at TEXT)")
        conn.execute("INSERT INTO surface_views VALUES ('main','session',42,'off','{\"component\":\"Text\"}','[\"network\"]','kept','now')")
    store = Store(path)
    original = dict(store._conn.execute("SELECT * FROM legacy_surface_views").fetchone())
    assert original["view_rev"] == 42 and original["reason"] == "kept"
    for owner in owners:
        view = store.get_surface_view(owner, "main")
        assert (view is not None) == migrated
        if migrated:
            assert view["view_rev"] == 42 and view["display"] == "off"
            assert view["ui"] == {"component": "Text"}
    store.close()
    reopened = Store(path)
    assert dict(reopened._conn.execute("SELECT * FROM legacy_surface_views").fetchone()) == original
    reopened.close()


@pytest.mark.asyncio
async def test_pusher_serializes_replies_and_concurrent_pushes():
    class Socket:
        def __init__(self):
            self.active = 0
            self.sent = []

        async def send_json(self, message):
            assert self.active == 0
            self.active += 1
            await asyncio.sleep(0)
            self.sent.append(message)
            self.active -= 1

    socket = Socket()
    pusher = SurfacePusher()
    pusher.bind("a", ["main"], socket)
    await asyncio.gather(pusher.push("a", "main", {"type": "push"}),
                         pusher.send(socket, {"type": "reply"}),
                         pusher.push("a", "main", {"type": "push2"}))
    assert len(socket.sent) == 3
    assert not await pusher.push("b", "main", {})
    await pusher.send(socket, {"type": "surface.switch", "surface_id": "main", "view_rev": 3})
    await pusher.send(socket, {"type": "surface.switch", "surface_id": "main", "view_rev": 2})
    await pusher.send(socket, {"type": "surface.switch", "surface_id": "main", "view_rev": 3})
    assert [m["view_rev"] for m in socket.sent if "view_rev" in m] == [3, 3]


def test_same_connection_new_input_and_ping_do_not_wait_for_old_agent():
    class Delayed(FakeAgentClient):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def decide(self, request):
            if request.text == "old":
                self.started.set()
                await self.release.wait()
            return await super().decide(request)

    fake = Delayed()
    with TestClient(create_app(agent_client=fake)) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        ws.send_json(panel_input(text="old"))
        client.portal.call(fake.started.wait)
        ws.send_json({"type": "ping", "seq": 9})
        assert ws.receive_json() == {"type": "pong", "seq": 9}
        ws.send_json(panel_input(seq=2, event_id="new", text="new"))
        message = ws.receive_json()
        assert surface_components(message["ui"])["notice"]["text"] == "new"
        client.portal.call(fake.release.set)
        assert ws.receive_json()["reason"] == "superseded_result"
        assert client.app.state.store.get_surface_view("panel-1", "main")["view_rev"] == 1


@pytest.mark.asyncio
async def test_shared_increment_snapshot_failure_rolls_back_domain_and_dedup(monkeypatch):
    store = Store()
    orch = Orchestrator(store, FakeAgentClient())
    orch.register(DeviceHello.model_validate(PANEL_HELLO), "c")
    store.create_counter("demo")
    await orch.subscribe_counter("demo", "panel-1", "main", "session")
    original = orch._surfaces.switch
    original_patch = orch._surfaces.patch

    def failing(*args, **kwargs):
        raise ValueError("render failure")

    # the update path is patch-first; the switch fallback must fail too so
    # the whole snapshot write fails inside the domain transaction
    monkeypatch.setattr(orch._surfaces, "patch", failing)
    monkeypatch.setattr(orch._surfaces, "switch", failing)
    with pytest.raises(ValueError):
        await orch.handle_input(event(text="counter.increment"), connection_id="c")
    assert store.get_counter("demo")["value"] == 0
    assert store.input_watermark("panel-1", "b1") == 0
    assert store.get_surface_view("panel-1", "main")["view_rev"] == 1
    monkeypatch.setattr(orch._surfaces, "patch", original_patch)
    monkeypatch.setattr(orch._surfaces, "switch", original)
    await orch.handle_input(event(text="counter.increment"), connection_id="c")
    assert store.get_counter("demo")["value"] == 1
    store.close()


@pytest.mark.asyncio
async def test_concurrent_shared_inputs_are_atomic_and_reconnect_seed_never_regresses():
    store = Store()
    orch = Orchestrator(store, FakeAgentClient())
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "a")
    orch.register(hello.model_copy(update={"device_id": "panel-2"}), "b")
    store.create_counter("demo")
    await orch.subscribe_counter("demo", "panel-1", "main", "session")
    await orch.subscribe_counter("demo", "panel-2", "main", "session")
    await asyncio.gather(
        orch.handle_input(event(seq=5, event_id="a5", text="counter.increment"), connection_id="a"),
        orch.handle_input(event(seq=5, event_id="b5", device_id="panel-2", text="counter.increment"), connection_id="b"),
    )
    assert store.get_counter("demo")["value"] == 2
    for device_id in ("panel-1", "panel-2"):
        view = store.get_surface_view(device_id, "main")["ui"]
        assert view["dataModel"]["counter"]["value"] == 2
    orch.register(hello.model_copy(update={"last_input_seq": 1}), "new")
    assert store.input_watermark("panel-1", "b1") == 5
    assert (await orch.handle_input(event(seq=2, text="counter.increment"), connection_id="new"))[0]["reason"] == "stale_input_seq"
    store.close()


@pytest.mark.asyncio
async def test_ingest_counter_server_side_source_uses_existing_domain_path():
    """离线确定性源 / ingest（page-data-feed Slice A+B）：枢侧推进计数，
    复用 counter.increment 的同一域事务与 updateDataModel 下发路径。
    无订阅者时只写库不推送（latest-wins 状态保留）。"""
    store = Store()
    orch = Orchestrator(store, FakeAgentClient())
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "a")
    orch.register(hello.model_copy(update={"device_id": "panel-2"}), "b")
    store.create_counter("demo")
    # 无订阅者：只写库，无推送
    state = await orch.ingest_counter("demo")
    assert state["value"] == 1
    await orch.subscribe_counter("demo", "panel-1", "main", "session")
    await orch.subscribe_counter("demo", "panel-2", "main", "session")
    state = await orch.ingest_counter("demo")
    assert state["value"] == 2
    for device_id in ("panel-1", "panel-2"):
        view = store.get_surface_view(device_id, "main")["ui"]
        assert view["dataModel"]["counter"]["value"] == 2
    # 未知 key：静默返回 None（端点负责 404）
    assert await orch.ingest_counter("missing") is None
    store.close()


@pytest.mark.asyncio
async def test_counter_subscription_survives_reconnect_and_offline_restart():
    """订阅生命周期（page-data-feed §5 复用路线注记）：订阅绑定活跃
    session 而非连接，断线重连直接恢复（offline restart 语义）；推送
    侧由 _counter_views 视图校验兼住不串场。断开取消由 session 生命周期
    承担（session 关闭/重 present 时清除）。"""
    store = Store()
    orch = Orchestrator(store, FakeAgentClient())
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "a")
    store.create_counter("demo")
    await orch.subscribe_counter("demo", "panel-1", "main", "session")
    # 重连：新连接注册后订阅仍在，input 增量继续生效
    orch.register(hello, "new")
    orch.unbind("a")
    await orch.handle_input(event(seq=1, event_id="e1", text="counter.increment"), connection_id="new")
    assert store.get_counter("demo")["value"] == 1
    view = store.get_surface_view("panel-1", "main")["ui"]
    assert view["dataModel"]["counter"]["value"] == 1
    store.close()


def test_counter_ingest_endpoint_rate_limited():
    """ingest 端点（page-data-feed Slice B）：推进计数、404 未知 key、
    per-key ≤10 Hz 限频（429，不排队）。"""
    with TestClient(create_app(agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        connect(client, stack, "panel-1")
        client.post("/v1/shared/counters/demo")
        r1 = client.post("/v1/shared/counters/demo/increment")
        assert r1.status_code == 200 and r1.json()["value"] == 1
        # 同一 key 立即重推：限频 429
        assert client.post("/v1/shared/counters/demo/increment").status_code == 429
        time.sleep(0.12)
        assert client.post("/v1/shared/counters/demo/increment").json()["value"] == 2
        # 未知 key：404
        assert client.post("/v1/shared/counters/missing/increment").status_code == 404
        # 限频状态按 key 独立：missing 404 不影响其它 key
        client.post("/v1/shared/counters/other")
        time.sleep(0.12)
        assert client.post("/v1/shared/counters/other/increment").status_code == 200


@pytest.mark.asyncio
async def test_other_subscribers_increment_invalidates_inflight_agent_result():
    started, release = asyncio.Event(), asyncio.Event()

    class Delayed(FakeAgentClient):
        async def decide(self, request):
            started.set()
            await release.wait()
            return await super().decide(request)

    store = Store()
    orch = Orchestrator(store, Delayed())
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "a")
    orch.register(hello.model_copy(update={"device_id": "panel-2"}), "b")
    store.create_counter("demo")
    await orch.subscribe_counter("demo", "panel-1", "main", "session")
    await orch.subscribe_counter("demo", "panel-2", "main", "session")
    pending = asyncio.create_task(orch.handle_input(event(text="old"), connection_id="a"))
    await started.wait()
    await orch.handle_input(event(device_id="panel-2", text="counter.increment"), connection_id="b")
    release.set()
    assert (await pending)[0]["reason"] == "superseded_result"
    snapshot = orch.snapshot("panel-1", "main")
    assert snapshot["ui"]["dataModel"]["counter"]["value"] == 1
    store.close()


def test_invalid_json_keeps_socket_alive_and_present_session_is_reused():
    with TestClient(create_app(agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        ws.send_text("not json")
        assert ws.receive_json()["code"] == "invalid_message"
        present(client, "panel-1")
        ws.receive_json()
        ws.send_json(panel_input())
        assert ws.receive_json()["session_id"] == "shared-session"


def test_legacy_single_device_api_resolves_unique_owner():
    with TestClient(create_app(agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        response = client.post("/v1/surfaces/main/present", json={
            "event_id": "e", "session_id": "s", "ui": panel_surface("e"),
        })
        assert response.status_code == 200
        ws.receive_json()
        assert client.post("/v1/surfaces/main/patch", json={
            "session_id": "s", "base_view_rev": 1, "ops": [],
        }).status_code == 200
        ws.receive_json()
        assert client.post("/v1/surfaces/main/blank", json={}).status_code == 200
        assert ws.receive_json()["type"] == "surface.blank"


@pytest.mark.asyncio
async def test_push_failure_cannot_unbind_newer_connection():
    pusher = SurfacePusher()
    started, release = asyncio.Event(), asyncio.Event()

    class Broken:
        async def send_json(self, message):
            started.set()
            await release.wait()
            raise RuntimeError("closed")

    class Healthy:
        async def send_json(self, message):
            pass

    old, new = Broken(), Healthy()
    pusher.bind("a", ["main"], old, connection_id="old")
    pusher.record_ack("a", "main", old, 1)
    pending = asyncio.create_task(pusher.push("a", "main", {}))
    await started.wait()
    pusher.bind("a", ["main"], new, connection_id="new")
    pusher.record_ack("a", "main", new, 2)
    targets = dict(pusher._targets)
    release.set()
    assert not await pending
    pusher.unbind(old)
    assert pusher._targets == targets
    assert pusher.current_socket("a", "new") is new
    assert pusher.current_socket("a", "old") is None
    assert pusher.acked_view_rev("a", "main", new) == 2
    assert await pusher.push("a", "main", {})


def test_idle_power_is_device_scoped():
    from datetime import datetime, timedelta, timezone
    from xuanji_shu.power import IdlePowerPolicy
    from xuanji_shu.surfaces import SurfaceManager

    store = Store()
    surfaces = SurfaceManager(store)
    policy = IdlePowerPolicy(surfaces, idle_seconds=10)
    now = datetime.now(timezone.utc)
    for device_id in ("a", "b"):
        surfaces.switch(device_id, "main", "s", ui=panel_surface("在线"))
    policy.mark_activity("a", "main", now)
    policy.mark_activity("b", "main", now + timedelta(seconds=5))
    assert [m["device_id"] for m in policy.expire_idle(now + timedelta(seconds=11))] == ["a"]
    assert surfaces.is_blank("a", "main")
    assert not surfaces.is_blank("b", "main")
    store.close()


def test_shell_catalog_rejects_retired_button_and_action():
    """壳层不再持有 Button/action：通用 2D 按钮经官方 A2UI SDK PageView 上行。"""
    surface = {
        "surfaceId": "main",
        "catalogId": "xuanji/display@1",
        "components": [
            {"id": "inc", "component": {
                "type": "Button", "text": "+1", "action": "counter.increment"}},
        ],
        "dataModel": {},
    }
    with pytest.raises(ValueError):
        validate_surface(surface)


def test_shared_counter_uses_official_a2ui_sdk_pageview_and_replays_on_sync(tmp_path):
    """配置 ArtifactStore 时，共享计数器走官方 A2UI SDK host PageView + a2ui:counter.increment。"""
    from xuanji_shu.artifacts import ArtifactStore

    db_path = str(tmp_path / "shu.db")
    artifacts = ArtifactStore(tmp_path / "artifacts")
    app = create_app(
        database_path=db_path,
        agent_client=FakeAgentClient(),
        artifact_store=artifacts,
        artifact_base_url="http://10.0.2.2:8000",
    )
    with TestClient(app) as client, ExitStack() as stack:
        a = connect(client, stack, "panel-1")
        b = connect(client, stack, "panel-2")
        client.post("/v1/shared/counters/demo")
        assert client.post("/v1/shared/counters/demo/subscribe", json={
            "device_id": "panel-1", "surface_id": "main", "session_id": "shared-session",
        }).status_code == 200
        sub_a = a.receive_json()
        assert sub_a["type"] == "surface.switch"
        comp = sub_a["ui"]["components"][0]["component"]
        assert comp["type"] == "PageView"
        assert "/artifacts/shared-counter-host/v" in comp["src"]
        assert sub_a["ui"]["dataModel"] == {"counter": {"value": 0}}
        # 校验发布的 host 页含官方渲染器、主题与初始 wire
        page_html = client.get(comp["src"].replace("http://10.0.2.2:8000", "")).text
        assert "<!-- xuanji-a2ui-host:v1 -->" in page_html
        assert "counter.increment" in page_html
        assert "../a2ui-theme-luckin-dark/v" in page_html

        assert client.post("/v1/shared/counters/demo/subscribe", json={
            "device_id": "panel-2", "surface_id": "main", "session_id": "shared-session",
        }).status_code == 200
        a.receive_json()
        b.receive_json()

        # 官方 SDK Button 经壳上行 "a2ui:counter.increment" → 同一共享计数事务 + surface.patch
        a.send_json(panel_input(text="a2ui:counter.increment"))
        pa, pb = a.receive_json(), b.receive_json()
        assert pa["type"] == pb["type"] == "surface.patch"
        assert pa["ops"] == pb["ops"] == [{"type": "updateDataModel", "values": {"/counter/value": 1}}]

        # 页面重载触发 page.a2ui.sync → 从 DB 合成最新 updateDataModel（即使进程重启）
        a.send_json({"type": "page.a2ui.sync", "surface_id": "main"})
        synced = a.receive_json()
        assert synced["type"] == "page.a2ui"
        assert synced["messages"] == [{
            "version": "1.0",
            "updateDataModel": {"surfaceId": "main", "path": "/counter/value", "value": 1},
        }]

    # 枢进程重启后，page.a2ui.sync 依然从 SQLite 恢复最新计数 1
    restarted = create_app(
        database_path=db_path,
        agent_client=FakeAgentClient(),
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
        artifact_base_url="http://10.0.2.2:8000",
    )
    with TestClient(restarted) as client, ExitStack() as stack:
        b = connect(client, stack, "panel-2")
        replayed = b.receive_json()
        assert replayed["type"] == "surface.switch"
        assert replayed["ui"]["components"][0]["component"]["type"] == "PageView"
        b.send_json({"type": "page.a2ui.sync", "surface_id": "main"})
        synced = b.receive_json()
        assert synced["type"] == "page.a2ui"
        assert synced["messages"][0]["updateDataModel"]["value"] == 1


def test_management_surface_input_endpoint_delivers_to_online_device():
    """POST /v1/devices/{id}/surfaces/{sid}/input 注入输入并推送给在线设备。"""
    fake = FakeAgentClient()
    app = create_app(agent_client=fake)
    with TestClient(app) as client, ExitStack() as stack:
        assert client.post(
            "/v1/devices/missing/surfaces/main/input", json={"text": "hi"}
        ).status_code == 404
        ws = connect(client, stack, "panel-1")
        resp = client.post(
            "/v1/devices/panel-1/surfaces/main/input",
            json={"text": "生成一个面板"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["device_id"] == "panel-1"
        assert body["input_seq"] == 1
        assert body["replies"] == ["surface.switch"]
        pushed = ws.receive_json()
        assert pushed["type"] == "surface.switch"
        assert fake.requests[-1].text == "生成一个面板"
        stack.close()
        assert client.post(
            "/v1/devices/panel-1/surfaces/main/input", json={"text": "offline"}
        ).status_code == 503


def selected_body(**kwargs):
    return {"event_id": "selected", "session_id": "selection-session",
            "ui": panel_surface("selected"), **kwargs}


def test_selector_no_candidates_history_unregistered_and_unsupported():
    calls = []

    def selector(candidates):
        calls.append(candidates)
        return candidates[0]

    app = create_app(agent_client=FakeAgentClient(), selector=selector)
    with TestClient(app) as client, ExitStack() as stack:
        assert client.get("/v1/devices").json() == {"devices": []}
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        app.state.store.upsert_device(device_id="history", boot_id="b", role="control",
                                      connection_id="old", surfaces=["main"])
        stack.enter_context(client.websocket_connect("/ws/v1"))  # not registered
        ws = stack.enter_context(client.websocket_connect("/ws/v1"))
        ws.send_json({**PANEL_HELLO, "device_id": "side-only", "surfaces": ["side"]})
        ws.receive_json()
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        assert not calls
        assert client.get("/v1/devices").json() == {"devices": [
            {"device_id": "history", "boot_id": "b", "online": False, "surfaces": ["main"]},
            {"device_id": "side-only", "boot_id": "b1", "online": True, "surfaces": ["side"]},
        ]}
        before = dict(app.state.pusher._targets)
        result = client.post("/v1/present", json=selected_body(surface_id="side"))
        assert result.status_code == 200
        assert calls == [("side-only",)]
        wire = ws.receive_json()
        assert result.json() == {"device_id": "side-only", "surface_id": "side", "message": wire}
        assert app.state.pusher._targets == before
        assert app.state.store.get_surface_view("history", "main") is None
        # Explicit delivery retains its offline persistence semantics.
        assert present(client, "history").status_code == 200
        assert app.state.store.get_surface_view("history", "main")["view_rev"] == 1
        for extra in ({"device_id": "history"}, {"location_ref": "room"}, {"space": "room"}):
            assert client.post("/v1/present", json=selected_body(**extra)).status_code == 422


def test_injected_selector_selects_only_online_and_stopping_a_leaves_b():
    calls = []

    def selector(candidates):
        calls.append(candidates)
        return candidates[-1]

    app = create_app(agent_client=FakeAgentClient(), selector=selector)
    with TestClient(app) as client, ExitStack() as a_stack, ExitStack() as b_stack:
        connect(client, a_stack, "A")
        b = connect(client, b_stack, "B")
        targets = dict(app.state.pusher._targets)
        result = client.post("/v1/present", json=selected_body()).json()
        assert calls == [("A", "B")]
        assert result["device_id"] == "B"
        assert b.receive_json() == result["message"]
        assert app.state.pusher._targets == targets
        assert app.state.store.get_surface_view("A", "main") is None
        a_stack.close()
        assert client.get("/v1/devices").json()["devices"][0]["online"] is False
        result = client.post("/v1/present", json=selected_body()).json()
        assert calls[-1] == ("B",)
        assert b.receive_json() == result["message"]
        b_stack.close()
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        assert all(not d["online"] for d in client.get("/v1/devices").json()["devices"])


def test_random_selector_uses_random_choice(monkeypatch):
    from xuanji_shu import app as app_module

    seen = []

    def choice(candidates):
        seen.append(candidates)
        return candidates[0]

    monkeypatch.setattr(app_module.random, "choice", choice)
    with TestClient(create_app(agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        assert client.post("/v1/present", json=selected_body()).json()["device_id"] == "panel-1"
        ws.receive_json()
        assert seen == [("panel-1",)]


def test_invalid_injected_selector_never_writes_offline_target():
    app = create_app(agent_client=FakeAgentClient(), selector=lambda _: "offline")
    with TestClient(app) as client, ExitStack() as stack:
        connect(client, stack, "panel-1")
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        assert app.state.store.get_surface_view("offline", "main") is None
        assert app.state.store.get_surface_view("panel-1", "main") is None


def test_surface_query_tracks_genuine_ack_revisions_and_resets_on_reconnect():
    app = create_app(agent_client=FakeAgentClient())
    path = "/v1/devices/panel-1/surfaces/main"
    with TestClient(app) as client, ExitStack() as old_stack, ExitStack() as new_stack:
        old = connect(client, old_stack, "panel-1")
        assert client.get(path).json() == {
            "device_id": "panel-1", "surface_id": "main", "session_id": None,
            "view_rev": 0, "display": None, "ui": None, "wake_mask": [],
            "reason": None, "expires_at": None, "updated_at": None, "acked_view_rev": None,
        }
        assert client.get("/v1/devices/missing/surfaces/main").status_code == 404
        assert client.get("/v1/devices/panel-1/surfaces/unsupported").status_code == 404
        present(client, "panel-1")
        old.receive_json()
        assert client.get(path).json()["acked_view_rev"] is None
        old.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        assert old.receive_json()["type"] == "surface.ack.ok"
        assert client.get(path).json()["acked_view_rev"] == 1
        present(client, "panel-1", "new")
        old.receive_json()
        query = client.get(path).json()
        assert (query["view_rev"], query["acked_view_rev"]) == (2, 1)
        for rev in (1, 3):
            old.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": rev})
            assert old.receive_json()["type"] == "surface.ack.rejected"
            assert client.get(path).json()["acked_view_rev"] == 1
        new = connect(client, new_stack, "panel-1")
        new.receive_json()
        assert client.get(path).json()["acked_view_rev"] is None
        old.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 2})
        assert old.receive_json()["type"] == "error"
        old.send_json(PANEL_HELLO)  # zombie hello cannot reclaim latest binding
        assert old.receive_json()["type"] == "error"
        new.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 2})
        assert new.receive_json()["type"] == "surface.ack.ok"
        old_stack.close()
        assert client.get(path).json()["acked_view_rev"] == 2
        assert client.get("/v1/devices").json()["devices"][0]["online"]
        new_stack.close()
        assert client.get(path).json()["acked_view_rev"] is None
        assert client.get(path).json()["view_rev"] == 2
        assert not client.get("/v1/devices").json()["devices"][0]["online"]


def test_ack_cannot_be_written_by_unregistered_foreign_surface_or_failed_target():
    app = create_app(agent_client=FakeAgentClient())
    path = "/v1/devices/panel-1/surfaces/main"
    with TestClient(app) as client, ExitStack() as stack:
        a = connect(client, stack, "panel-1")
        b = stack.enter_context(client.websocket_connect("/ws/v1"))
        present(client, "panel-1")
        a.receive_json()
        b.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        assert b.receive_json()["type"] == "error"
        assert client.get(path).json()["acked_view_rev"] is None
        a.send_json({"type": "surface.ack", "surface_id": "foreign", "view_rev": 1})
        assert a.receive_json()["type"] == "error"
        assert client.get(path).json()["acked_view_rev"] is None
        a.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        a.receive_json()
        socket = app.state.pusher._targets[("panel-1", "main")]
        client.portal.call(app.state.pusher.unbind, socket)
        assert client.get(path).json()["acked_view_rev"] is None
        assert not client.get("/v1/devices").json()["devices"][0]["online"]
        assert client.post("/v1/present", json=selected_body()).status_code == 503


def test_online_queries_exclude_expired_heartbeat_before_sweep():
    import time

    app = create_app(agent_client=FakeAgentClient(), heartbeat_timeout=0.1, sweep_interval=60)
    with TestClient(app) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        present(client, "panel-1")
        ws.receive_json()
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        ws.receive_json()
        time.sleep(0.15)
        assert not client.get("/v1/devices").json()["devices"][0]["online"]
        assert client.get("/v1/devices/panel-1/surfaces/main").json()["acked_view_rev"] is None
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        # A still-open, current socket can prove liveness with a genuine ping.
        ws.send_json({"type": "ping", "seq": 1})
        assert ws.receive_json()["type"] == "pong"
        assert client.get("/v1/devices").json()["devices"][0]["online"]


def test_restart_keeps_views_but_not_online_or_previous_connection_ack(tmp_path):
    path = str(tmp_path / "query.db")
    endpoint = "/v1/devices/panel-1/surfaces/main"
    with TestClient(create_app(database_path=path, agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        present(client, "panel-1")
        ws.receive_json()
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        ws.receive_json()
        assert client.get(endpoint).json()["acked_view_rev"] == 1
    with TestClient(create_app(database_path=path, agent_client=FakeAgentClient())) as client, ExitStack() as stack:
        assert client.get("/v1/devices").json()["devices"] == [
            {"device_id": "panel-1", "boot_id": "b1", "online": False, "surfaces": ["main"]},
        ]
        query = client.get(endpoint).json()
        assert query["view_rev"] == 1 and query["acked_view_rev"] is None
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        ws = connect(client, stack, "panel-1")
        snapshot = ws.receive_json()
        assert snapshot["view_rev"] == 1
        assert client.get(endpoint).json()["acked_view_rev"] is None
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        ws.receive_json()
        assert client.get(endpoint).json()["acked_view_rev"] == 1


def test_latest_binding_removes_unsupported_surface_from_candidates():
    app = create_app(agent_client=FakeAgentClient())
    with TestClient(app) as client, ExitStack() as stack:
        old = connect(client, stack, "panel-1")
        new = stack.enter_context(client.websocket_connect("/ws/v1"))
        new.send_json({**PANEL_HELLO, "surfaces": ["side"]})
        assert new.receive_json()["type"] == "device.ready"
        assert client.get("/v1/devices").json()["devices"][0]["surfaces"] == ["side"]
        assert client.post("/v1/present", json=selected_body()).status_code == 503
        old.send_json(PANEL_HELLO)
        assert old.receive_json()["type"] == "error"
        assert client.post("/v1/present", json=selected_body(surface_id="side")).status_code == 200
        assert new.receive_json()["surface_id"] == "side"
        assert ("panel-1", "main") not in app.state.pusher._targets


def test_status_tracks_received_ping_snapshot_and_blank_ack():
    app = create_app(agent_client=FakeAgentClient())
    endpoint = "/v1/devices/panel-1/status"
    surface = "/v1/devices/panel-1/surfaces/main"
    with TestClient(app) as client, ExitStack() as stack:
        assert client.get(endpoint).status_code == 404
        ws = stack.enter_context(client.websocket_connect("/ws/v1"))
        ws.send_json({"type": "ping", "seq": 99})
        ws.receive_json()  # pre-registration ping must not survive Hello
        ws.send_json(PANEL_HELLO)
        ready = ws.receive_json()
        cid = ready["connection_id"]
        assert client.get(endpoint).json() == {
            "connected": True, "connection_id": cid, "boot_id": "b1",
            "ping_seq": None, "ack": {},
        }
        for seq in (0, 8, 3):
            ws.send_json({"type": "ping", "seq": seq})
            assert ws.receive_json() == {"type": "pong", "seq": seq}
            assert client.get(endpoint).json()["ping_seq"] == seq
        ws.send_json({"type": "ping", "seq": -1})
        assert ws.receive_json()["code"] == "invalid_message"
        assert client.get(endpoint).json()["ping_seq"] == 3
        present(client, "panel-1")
        snapshot = ws.receive_json()
        assert client.get(endpoint).json()["ack"] == {}
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": snapshot["view_rev"]})
        assert ws.receive_json()["type"] == "surface.ack.ok"
        assert client.get(endpoint).json()["ack"] == {"main": {"view_rev": 1, "connection_id": cid}}
        blank = client.post(surface + "/blank", json={"reason": "test"}).json()
        assert ws.receive_json()["type"] == "surface.blank"
        assert client.get(endpoint).json()["ack"]["main"]["view_rev"] == 1
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": blank["view_rev"]})
        assert ws.receive_json()["type"] == "surface.ack.ok"
        assert client.get(endpoint).json()["ack"] == {"main": {"view_rev": 2, "connection_id": cid}}
        assert client.get(surface).json()["acked_view_rev"] == 2
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        assert ws.receive_json()["type"] == "surface.ack.rejected"
        assert client.get(endpoint).json()["ack"]["main"]["view_rev"] == 2
        stack.close()
        assert client.get(endpoint).json() == {
            "connected": False, "connection_id": None, "boot_id": "b1",
            "ping_seq": None, "ack": {},
        }


def test_status_new_hello_resets_ping_and_ack_and_zombie_cannot_change_it():
    app = create_app(agent_client=FakeAgentClient())
    endpoint = "/v1/devices/panel-1/status"
    with TestClient(app) as client, ExitStack() as old_stack, ExitStack() as new_stack:
        old = connect(client, old_stack, "panel-1")
        present(client, "panel-1")
        old.receive_json()
        old.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        old.receive_json()
        old.send_json({"type": "ping", "seq": 7})
        old.receive_json()
        assert client.get(endpoint).json()["ping_seq"] == 7
        new = new_stack.enter_context(client.websocket_connect("/ws/v1"))
        new.send_json({**PANEL_HELLO, "boot_id": "b2"})
        ready = new.receive_json()
        new.receive_json()
        cid = ready["connection_id"]
        assert client.get(endpoint).json() == {
            "connected": True, "connection_id": cid, "boot_id": "b2",
            "ping_seq": None, "ack": {},
        }
        old.send_json({"type": "ping", "seq": 999})
        assert old.receive_json()["type"] == "pong"
        old.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        assert old.receive_json()["type"] == "error"
        assert client.get(endpoint).json()["ping_seq"] is None
        assert client.get(endpoint).json()["ack"] == {}
        new.send_json({"type": "ping", "seq": 0})
        new.receive_json()
        new.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": 1})
        new.receive_json()
        old_stack.close()
        assert client.get(endpoint).json()["ping_seq"] == 0
        assert client.get(endpoint).json()["ack"]["main"]["connection_id"] == cid
        # Even a repeated Hello on the same socket starts a new reporting baseline.
        new.send_json({**PANEL_HELLO, "boot_id": "b2"})
        new.receive_json()
        new.receive_json()
        assert client.get(endpoint).json()["ping_seq"] is None
        assert client.get(endpoint).json()["ack"] == {}


def test_status_half_open_and_historical_device_are_not_connected():
    import time

    app = create_app(agent_client=FakeAgentClient(), heartbeat_timeout=0.1, sweep_interval=60)
    with TestClient(app) as client, ExitStack() as stack:
        app.state.store.upsert_device(device_id="historical", boot_id="historic-boot", role="control",
                                      connection_id="stored-only", surfaces=["main"])
        assert client.get("/v1/devices/historical/status").json() == {
            "connected": False, "connection_id": None, "boot_id": "historic-boot",
            "ping_seq": None, "ack": {},
        }
        ws = connect(client, stack, "panel-1")
        ws.send_json({"type": "ping", "seq": 4})
        ws.receive_json()
        time.sleep(0.15)
        assert client.get("/v1/devices/panel-1/status").json() == {
            "connected": False, "connection_id": None, "boot_id": "b1",
            "ping_seq": None, "ack": {},
        }


@pytest.mark.parametrize("display", ["on", "off", None])
def test_patch_power_instruction_matches_persisted_view(display):
    app = create_app(agent_client=FakeAgentClient())
    endpoint = "/v1/devices/panel-1/surfaces/main"
    with TestClient(app) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        present(client, "panel-1")
        ws.receive_json()
        body = {"session_id": "shared-session", "base_view_rev": 1, "ops": [], "display": display}
        response = client.post(endpoint + "/patch", json=body)
        assert response.status_code == 200
        message = ws.receive_json()
        assert message == response.json()
        if display is None:
            assert "display" not in message
            assert client.get(endpoint).json()["display"] == "on"
        else:
            assert message["display"] == display
            assert client.get(endpoint).json()["display"] == display


@pytest.mark.parametrize("agent_failure", [False, True])
def test_blank_ack_then_genuine_input_explicitly_wakes_screen(agent_failure):
    from xuanji_shu.agent_runtime import AgentUnavailable

    app = create_app(agent_client=FakeAgentClient(error=AgentUnavailable("down") if agent_failure else None))
    endpoint = "/v1/devices/panel-1/surfaces/main"
    with TestClient(app) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        client.post(endpoint + "/blank", json={})
        blank = ws.receive_json()
        ws.send_json({"type": "surface.ack", "surface_id": "main", "view_rev": blank["view_rev"]})
        assert ws.receive_json()["type"] == "surface.ack.ok"
        ws.send_json(panel_input())
        wake = ws.receive_json()
        assert wake["type"] == "surface.switch" and wake["display"] == "on"
        assert wake["ui"] is not None
        assert client.get(endpoint).json()["display"] == "on"
        assert client.get(endpoint).json()["acked_view_rev"] == blank["view_rev"]


def test_shared_broadcast_refreshes_activity_for_all_targets():
    from datetime import datetime, timedelta, timezone

    app = create_app(agent_client=FakeAgentClient(), idle_seconds=30)
    with TestClient(app) as client, ExitStack() as stack:
        a = connect(client, stack, "panel-1")
        b = connect(client, stack, "panel-2")
        client.post("/v1/shared/counters/demo")
        subscribe(client, "panel-1")
        a.receive_json()
        subscribe(client, "panel-2")
        a.receive_json()
        b.receive_json()
        policy = app.state.idle_policy
        old = datetime.now(timezone.utc) - timedelta(seconds=60)
        policy.mark_activity("panel-1", "main", old)
        policy.mark_activity("panel-2", "main", old)
        a.send_json(panel_input(text="counter.increment"))
        a.receive_json()
        b.receive_json()
        assert policy.last_activity("panel-2", "main") > old + timedelta(seconds=30)
        assert policy.expire_idle(datetime.now(timezone.utc)) == []
        # Subscribing also broadcasts current state; all affected timers refresh.
        policy.mark_activity("panel-1", "main", old)
        policy.mark_activity("panel-2", "main", old)
        subscribe(client, "panel-1")
        a.receive_json()
        b.receive_json()
        assert policy.expire_idle(datetime.now(timezone.utc)) == []


def test_websocket_input_flood_is_bounded_retryable_and_cancelled():
    import threading

    class SlowAgent(FakeAgentClient):
        def __init__(self):
            super().__init__()
            self.release = asyncio.Event()
            self.full = threading.Event()
            self.cancelled = threading.Event()
            self.tasks = set()
            self.calls = 0
            self.peak = 0

        async def decide(self, request):
            task = asyncio.current_task()
            self.tasks.add(task)
            self.calls += 1
            self.peak = max(self.peak, len(self.tasks))
            if len(self.tasks) == MAX_PENDING_INPUTS:
                self.full.set()
            try:
                await self.release.wait()
                return await super().decide(request)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            finally:
                self.tasks.remove(task)

    agent = SlowAgent()
    app = create_app(agent_client=agent)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/v1") as ws:
            ws.send_json(PANEL_HELLO)
            ws.receive_json()
            present(client, "panel-1")
            snapshot = ws.receive_json()
            for seq in range(1, MAX_PENDING_INPUTS + 1):
                ws.send_json(panel_input(seq=seq, event_id=f"f{seq}"))
            assert agent.full.wait(5)
            for seq in range(MAX_PENDING_INPUTS + 1, MAX_PENDING_INPUTS * 4 + 1):
                ws.send_json(panel_input(seq=seq, event_id=f"f{seq}"))
                assert ws.receive_json() == {
                    "type": "input.rejected", "event_id": f"f{seq}", "reason": "busy",
                }
            assert agent.calls == agent.peak == MAX_PENDING_INPUTS
            assert len(agent.tasks) == MAX_PENDING_INPUTS
            assert app.state.store.input_watermark("panel-1", "b1") == MAX_PENDING_INPUTS
            ws.send_json({"type": "ping", "seq": 77})
            assert ws.receive_json() == {"type": "pong", "seq": 77}
            ws.send_json({"type": "surface.resync", "surface_id": "main"})
            assert ws.receive_json()["view_rev"] == snapshot["view_rev"]
            client.portal.call(agent.release.set)
            replies = [ws.receive_json() for _ in range(MAX_PENDING_INPUTS)]
            assert sum(reply["type"] == "surface.switch" for reply in replies) == 1
            retry_seq = MAX_PENDING_INPUTS + 1
            ws.send_json(panel_input(seq=retry_seq, event_id=f"f{retry_seq}"))
            assert ws.receive_json()["type"] == "surface.switch"
            assert agent.calls == MAX_PENDING_INPUTS + 1
            client.portal.call(agent.release.clear)
            agent.full.clear()
            for seq in range(retry_seq + 1, retry_seq + MAX_PENDING_INPUTS + 1):
                ws.send_json(panel_input(seq=seq, event_id=f"cancel-{seq}"))
            assert agent.full.wait(5)
            ws.send_json({"type": "ping", "seq": 78})
            assert ws.receive_json()["type"] == "pong"
        assert agent.cancelled.wait(5)
        assert not agent.tasks


@pytest.mark.asyncio
async def test_shared_session_switch_replacement_close_and_reopen(tmp_path):
    path = tmp_path / "sessions.db"
    store = Store(path)
    agent = FakeAgentClient()
    orch = Orchestrator(store, agent)
    hello = DeviceHello.model_validate(PANEL_HELLO)
    orch.register(hello, "a")
    orch.register(hello.model_copy(update={"device_id": "panel-2"}), "b")
    store.create_counter("demo")
    await orch.subscribe_counter("demo", "panel-1", "main", "shared")
    await orch.subscribe_counter("demo", "panel-2", "main", "shared")
    assert len(store.counter_subscribers("demo")) == 2
    orch.present("panel-1", "main", session_id="private", ui=panel_surface("私有"))
    fresh = orch.snapshot("panel-1", "main")
    assert store.counter_subscription("panel-1", "main") is None
    assert not store.session_attached("shared", "panel-1", "main")
    await orch.handle_input(event(device_id="panel-2", text="counter.increment"), connection_id="b")
    assert orch.snapshot("panel-1", "main") == fresh
    rejected = await orch.handle_input(event(session_id="shared"), connection_id="a")
    assert rejected[0]["reason"] == "session_mismatch"
    assert store.input_watermark("panel-1", "b1") == 0
    assert not agent.requests
    store.close()

    store = Store(path)
    orch = Orchestrator(store, agent)
    orch.register(hello, "a2")
    orch.register(hello.model_copy(update={"device_id": "panel-2"}), "b2")
    assert not store.session_attached("shared", "panel-1", "main")
    assert store.counter_subscription("panel-1", "main") is None
    await orch.handle_input(event(seq=2, event_id="b2", device_id="panel-2", text="counter.increment"), connection_id="b2")
    assert orch.snapshot("panel-1", "main") == fresh
    result = await orch.handle_input(event(session_id="private"), connection_id="a2")
    assert result[0]["session_id"] == "private"
    # A new subscription replaces both the key and the current session.
    store.create_counter("other")
    await orch.subscribe_counter("other", "panel-1", "main", "new-shared")
    assert not store.session_attached("private", "panel-1", "main")
    assert store.counter_subscription("panel-1", "main")["key"] == "other"
    await orch.subscribe_counter("other", "panel-2", "main", "new-shared")
    assert len(store.counter_subscribers("other")) == 2
    assert not store.counter_subscribers("demo")
    store.close_session("new-shared")
    assert not store.counter_subscribers("other")
    assert not store.session_attached("new-shared", "panel-1", "main")
    assert (await orch.handle_input(event(seq=2, event_id="a2", session_id="new-shared"), connection_id="a2"))[0]["reason"] == "session_mismatch"
    assert (await orch.handle_input(event(seq=2, event_id="a2", text="counter.increment"), connection_id="a2"))[0]["reason"] == "not_subscribed"
    with pytest.raises(ValueError, match="not active"):
        await orch.subscribe_counter("other", "panel-1", "main", "new-shared")
    assert store.get_counter("demo")["value"] == 2
    store.close()
    reopened = Store(path)
    assert reopened.current_session("panel-1", "main") is None
    assert not reopened.counter_subscribers("other")
    assert reopened.get_counter("other")["value"] == 0
    reopened.close()


def test_reopen_cleans_append_only_attachments_against_current_view(tmp_path):
    path = tmp_path / "old-attachments.db"
    store = Store(path)
    orch = Orchestrator(store, FakeAgentClient())
    orch.register(DeviceHello.model_validate(PANEL_HELLO), "a")
    store.create_session("panel-1", "old")
    store.create_counter("demo")
    orch.present("panel-1", "main", session_id="current", ui=panel_surface("当前"))
    store.close()
    with sqlite3.connect(path) as conn:
        conn.execute("DROP INDEX current_session_surface")
        conn.execute("INSERT INTO session_surfaces VALUES ('old', 'panel-1', 'main')")
        conn.execute("INSERT INTO counter_subscriptions VALUES ('demo', 'panel-1', 'main', 'old')")
    reopened = Store(path)
    assert reopened.session_attached("current", "panel-1", "main")
    assert not reopened.session_attached("old", "panel-1", "main")
    assert reopened.counter_subscription("panel-1", "main") is None
    assert reopened.get_counter("demo")["value"] == 0
    reopened.close()


def test_hello_withdrawn_surface_purges_only_its_idle_timer():
    from datetime import datetime, timedelta, timezone

    app = create_app(agent_client=FakeAgentClient(), idle_seconds=30)
    with TestClient(app) as client, ExitStack() as stack:
        ws = connect(client, stack, "panel-1")
        connect(client, stack, "panel-2")
        policy = app.state.idle_policy
        old = datetime.now(timezone.utc) - timedelta(seconds=60)
        policy.mark_activity("panel-1", "main", old)
        policy.mark_activity("panel-2", "main", old)
        ws.send_json({**PANEL_HELLO, "surfaces": ["aux"]})
        assert ws.receive_json()["type"] == "device.ready"
        assert policy.last_activity("panel-1", "main") is None
        assert policy.last_activity("panel-1", "aux") is not None
        assert policy.last_activity("panel-2", "main") == old
        blanks = policy.expire_idle(datetime.now(timezone.utc))
        assert [(b["device_id"], b["surface_id"]) for b in blanks] == [("panel-2", "main")]
        assert app.state.store.get_surface_view("panel-1", "main") is None


@pytest.fixture
def e2e_driver(monkeypatch, tmp_path):
    """Load the real acceptance gate without sockets, images or wall-clock sleeps."""
    import importlib.util
    import itertools
    from pathlib import Path
    from types import SimpleNamespace

    monkeypatch.setenv("SHU_E2E_TIMEOUT", "2")
    path = Path(__file__).resolve().parents[2] / "scripts" / "e2e-shu-driver.py"
    spec = importlib.util.spec_from_file_location("e2e_shu_driver", path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    driver.ARTIFACTS = tmp_path
    clock = itertools.count()
    driver.time = SimpleNamespace(monotonic=lambda: next(clock) / 10, sleep=lambda _: None)
    return driver


@pytest.mark.parametrize("fault", [None, "offline", "old", "ui", "session", "status", "duplicate"])
def test_e2e_real_model_gate_requires_fresh_matching_http_evidence(e2e_driver, fault):
    import hashlib
    import json

    state = {"session_id": "real-session", "ui": {
        "surfaceId": "main", "catalogId": "xuanji/display@1",
        "components": [
            {"id": "notice", "component": {"type": "TextPanel", "text": "真实模型答复"}},
        ],
        "dataModel": {},
    }}
    e2e_driver.REPORT["provenance"] = {"model_provider": {
        "name": "AnthropicProvider", "model": "deepseek-v4.1-flash",
    }}
    proof = {"name": "AnthropicProvider", "model": "deepseek-v4.1-flash",
             "session_id": state["session_id"], "run_id": "real-run", "http_status": 200,
             "ui_sha256": hashlib.sha256(json.dumps(
                 state["ui"], ensure_ascii=False, sort_keys=True,
                 separators=(",", ":"),
             ).encode()).hexdigest()}
    if fault == "ui":
        proof["ui_sha256"] = "wrong-ui"
    if fault == "session":
        proof["session_id"] = "foreign-session"
    record = "model decision verified " + json.dumps(proof) + "\n"
    if fault == "offline":
        record = ""
    if fault == "duplicate":
        record *= 2
    record += 'INFO: 127.0.0.1 - "POST /v1/agent/decide HTTP/1.1" ' + (
        "503" if fault == "status" else "200") + " OK\n"
    path = e2e_driver.ARTIFACTS / "agent.log"
    path.write_text(record)
    offsets = {"agent.log": path.stat().st_size if fault == "old" else 0, "shu.log": 0}
    evidence = e2e_driver.agent_success_evidence(state, offsets)
    if fault is None:
        assert evidence["result"] == "available"
        assert evidence["ui_sha256"] == proof["ui_sha256"]
    else:
        assert evidence is None


def test_e2e_font_charset_parses_complete_chinese_ranges(e2e_driver):
    points = e2e_driver.font_codepoints("20-7e 3000-303f 4e00-9fff ff00-ffef\n")
    assert set(map(ord, "服务暂时不可用，请稍后重试")) <= points
    assert ord("A") in points


@pytest.mark.parametrize("charset", ["not-hex", "4e00-3fff", "110000", "4e00-4e01-4e02"])
def test_e2e_font_charset_rejects_malformed_coverage(e2e_driver, charset):
    with pytest.raises(AssertionError):
        e2e_driver.font_codepoints(charset)


@pytest.fixture
def e2e_crop(tmp_path):
    import hashlib

    def make(changes=(), width=1000, height=200):
        crop = bytearray(bytes([10, 14, 26]) * width * height)
        for index, color in changes:
            crop[index * 3:index * 3 + 3] = bytes(color)
        crop = bytes(crop)
        digest = hashlib.sha256(crop).hexdigest()
        path = tmp_path / f"{digest}.ppm"
        path.write_bytes(crop)
        return {"sha256": digest, "width": width, "height": height, "crop": crop,
                "crop_bounds": [0, 0, width, height], "path": path.name}
    return make


def test_e2e_crop_requires_three_consecutive_fresh_expected_frames(e2e_driver, e2e_crop):
    from unittest.mock import Mock

    old = e2e_crop()
    new = e2e_crop([(index, [120, 120, 120]) for index in range(30)])
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(side_effect=[old, old, old, new, new, old, new, new, new])
    assert qmp.stable_shot("shared-zero", same=new, different=old) == new
    assert qmp.shot.call_count == 9


@pytest.mark.parametrize("gate", ["same", "different"])
def test_e2e_stable_old_crop_times_out_with_observed_hash(e2e_driver, e2e_crop, gate):
    from unittest.mock import Mock

    old = e2e_crop()
    new = e2e_crop([(index, [120, 120, 120]) for index in range(30)])
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(return_value=old)
    with pytest.raises(TimeoutError, match=f"last_crop_sha256={old['sha256']}"):
        qmp.stable_shot("stale", **{gate: new if gate == "same" else old})
    assert qmp.shot.call_count >= 3


def test_e2e_two_antialiased_pixels_pass_with_evidence(e2e_driver, e2e_crop):
    from unittest.mock import Mock

    before = e2e_crop()
    after = e2e_crop([(0, [108, 108, 109]), (1000, [21, 25, 36])])
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(return_value=after)
    assert qmp.stable_shot("shu-replay", same=before) == after
    assert qmp.shot.call_count == 3
    evidence = e2e_driver.REPORT["raster_checks"][-1]["comparisons"]["same"]
    assert evidence["equivalent"] is True
    assert evidence["changed_pixels"] == 2
    assert evidence["max_channel_delta"] == 98
    assert evidence["sample_positions"] == [[0, 0], [0, 1]]


def test_e2e_low_delta_edge_noise_passes_with_separate_budget(e2e_driver, e2e_crop):
    before = e2e_crop()
    after = e2e_crop([(index, [13, 17, 29]) for index in range(60)])
    result = e2e_driver.compare_crops(after, before)
    assert result["equivalent"] is True
    assert result["matched_tolerance"] == "low_delta_aa"
    assert result["changed_pixels"] == 60


def test_e2e_antialiased_old_page_cannot_satisfy_freshness(e2e_driver, e2e_crop):
    from unittest.mock import Mock

    old = e2e_crop()
    noisy_old = e2e_crop([(0, [108, 108, 109]), (1000, [21, 25, 36])])
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(return_value=noisy_old)
    with pytest.raises(TimeoutError):
        qmp.stable_shot("new-page", different=old)
    assert e2e_driver.REPORT["raster_checks"][-1]["comparisons"]["different"]["equivalent"] is True


@pytest.mark.parametrize("changes,width,height", [
    # Pixel/ratio budget: ±1 LSB 噪声档上限 0.8%（此裁切下 2049 已超比例）
    ([(index, [11, 14, 26]) for index in range(2049)], 1000, 200),
    ([(0, [11, 14, 26])], 10, 10),  # Ratio budget.
    ([(0, [139, 14, 26])], 1000, 200),  # Single-channel contrast.
    # Total delta: 超出字形 AA 总量预算（200*120 > 8192）必须判为内容变化
    ([(index, [50, 54, 66]) for index in range(200)], 1000, 200),
    ([(index, [120, 120, 120]) for index in range(30)], 1000, 200),  # Wrong glyph/value.
    ([(index, [20, 24, 36]) for index in range(200000)], 1000, 200),  # Fallback/page.
])
def test_e2e_visible_content_changes_fail(e2e_driver, e2e_crop, changes, width, height):
    from unittest.mock import Mock

    before = e2e_crop(width=width, height=height)
    after = e2e_crop(changes, width=width, height=height)
    assert e2e_driver.compare_crops(after, before)["equivalent"] is False
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(return_value=after)
    with pytest.raises(TimeoutError):
        qmp.stable_shot("wrong-content", same=before)


def test_e2e_layout_dimensions_must_match(e2e_driver, e2e_crop):
    before = e2e_crop()
    after = e2e_crop(width=200, height=1000)
    assert before["sha256"] == after["sha256"]
    comparison = e2e_driver.compare_crops(after, before)
    assert comparison["dimensions_match"] is False
    assert comparison["equivalent"] is False


@pytest.mark.parametrize("gate", ["same", "different"])
def test_e2e_dimensions_cannot_pass_either_gate(e2e_driver, e2e_crop, gate):
    from unittest.mock import Mock

    expected = e2e_crop()
    wrong = e2e_crop(width=200, height=1000)
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(return_value=wrong)
    with pytest.raises(TimeoutError):
        qmp.stable_shot("wrong-layout", **{gate: expected})


def test_e2e_failed_sample_breaks_consecutive_frames(e2e_driver, e2e_crop):
    from unittest.mock import Mock

    expected = e2e_crop()
    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    qmp.shot = Mock(side_effect=[expected, RuntimeError("not visible"),
                                 expected, expected, expected])
    qmp.stable_shot("interrupted", same=expected)
    assert qmp.shot.call_count == 5


def test_e2e_comparison_includes_screen_edges(e2e_driver):
    from unittest.mock import Mock

    qmp = object.__new__(e2e_driver.Qmp)
    qmp.name = "unit"
    width, height = 1280, 800
    pixels = bytes([10, 14, 26]) * width * height
    header = f"P6\n{width} {height}\n255\n".encode()

    def dump(_, arguments):
        from pathlib import Path
        Path(arguments["filename"]).write_bytes(header + pixels)
    qmp.cmd = Mock(side_effect=dump)
    shot = qmp.shot("edge-before")
    assert shot["crop_bounds"] == [0, 0, width, height]
    pixels = bytes([120, 120, 120]) * 30 + pixels[90:]
    changed = qmp.shot("edge-after")
    assert e2e_driver.compare_crops(changed, shot)["equivalent"] is False
