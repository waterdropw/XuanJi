"""Tests for the SQLite device registry and session store."""

from xuanji_shu.contracts import DeviceHello
from xuanji_shu.registry import DeviceRegistry
from xuanji_shu.store import Store


def make_hello(**overrides) -> DeviceHello:
    payload = {
        "device_id": "panel-1",
        "boot_id": "b1",
        "role": "control",
        "surfaces": ["main"],
    }
    payload.update(overrides)
    return DeviceHello(**payload)


def test_register_is_idempotent_and_boot_is_tracked(tmp_path):
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    hello = DeviceHello(device_id="panel-1", boot_id="b1", role="control", surfaces=["main"])
    first = registry.register(hello, "c1")
    second = registry.register(hello, "c2")
    assert first["type"] == second["type"] == "device.ready"
    assert store.get_device("panel-1")["connection_id"] == "c2"
    assert store.count_devices() == 1


def test_session_is_persisted(tmp_path):
    store = Store(tmp_path / "shu.db")
    session_id = store.create_session("panel-1", "session-1")
    assert store.get_session(session_id)["status"] == "active"


def test_memory_database_shares_one_connection():
    """Store must reuse a single connection so ``:memory:`` data survives calls.

    A store that opened a fresh connection per operation would lose all
    ``:memory:`` state between calls; this test fails for that pattern.
    """
    store = Store()
    registry = DeviceRegistry(store)
    registry.register(make_hello(), "c1")
    session_id = store.create_session("panel-1")
    assert store.get_session(session_id)["device_id"] == "panel-1"
    assert store.get_device("panel-1")["connection_id"] == "c1"


def test_file_store_enables_wal(tmp_path):
    store = Store(tmp_path / "shu.db")
    assert store.journal_mode == "wal"


def test_state_survives_store_reopen(tmp_path):
    db_path = tmp_path / "shu.db"
    store = Store(db_path)
    DeviceRegistry(store).register(make_hello(), "c1")
    session_id = store.create_session("panel-1", "session-1")
    store.close()

    reopened = Store(db_path)
    device = reopened.get_device("panel-1")
    assert device["connection_id"] == "c1"
    assert device["boot_id"] == "b1"
    assert reopened.get_session(session_id)["status"] == "active"
    reopened.close()


def test_upsert_replaces_connection_and_tracks_reboots(tmp_path):
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    registry.register(make_hello(), "c1")
    registry.register(make_hello(boot_id="b2"), "c2")

    device = store.get_device("panel-1")
    assert store.count_devices() == 1
    assert device["connection_id"] == "c2"
    assert device["boot_id"] == "b2"
    assert device["boots_seen"] == 2

    registry.register(make_hello(boot_id="b2"), "c3")
    assert store.get_device("panel-1")["boots_seen"] == 2


def test_register_syncs_surfaces(tmp_path):
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    registry.register(make_hello(surfaces=["main"]), "c1")
    assert store.list_surfaces("panel-1") == ["main"]

    registry.register(make_hello(surfaces=["main", "side"]), "c1")
    assert sorted(store.list_surfaces("panel-1")) == ["main", "side"]

    registry.register(make_hello(surfaces=["side"]), "c1")
    assert store.list_surfaces("panel-1") == ["side"]


def test_create_session_defaults_id_and_reactivates(tmp_path):
    store = Store(tmp_path / "shu.db")
    session_id = store.create_session("panel-1")
    assert store.get_session(session_id)["session_id"] == session_id

    store.close_session(session_id)
    assert store.get_session(session_id)["status"] == "closed"

    assert store.create_session("panel-1", session_id) == session_id
    assert store.get_session(session_id)["status"] == "active"


def test_get_missing_device_and_session_returns_none(tmp_path):
    store = Store(tmp_path / "shu.db")
    assert store.get_device("nobody") is None
    assert store.get_session("no-session") is None


# -- ready 握手回执（session-surface-protocol §12.1 前置条件 5） ------------


def test_ready_returns_trusted_role_and_unassigned_location(tmp_path):
    """位置缺失的设备显式注册为 unassigned，不得暗示可执行位置敏感动作。"""
    store = Store(tmp_path / "shu.db")
    ready = DeviceRegistry(store).register(make_hello(), "c1")
    assert ready["role"] == "control"
    assert ready["location_ref"] == "unassigned"
    assert ready["protocol_ver"] == 1
    assert "display_policy" not in ready  # 从未显示过 → 无初始显示策略


def test_ready_honours_preassigned_location(tmp_path):
    store = Store(tmp_path / "shu.db")
    hello = make_hello(location_ref="living-room", location_rev=3)
    ready = DeviceRegistry(store).register(hello, "c1")
    assert ready["location_ref"] == "living-room"


def test_ready_display_policy_reflects_stored_view(tmp_path):
    """初始显示策略 = 首个已注册 Surface 的当前显示状态（灭屏重连）。"""
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    store.save_surface_view(
        device_id="panel-1", surface_id="main", session_id="s1", display="off", ui=None
    )
    ready = registry.register(make_hello(), "c1")
    assert ready["display_policy"] == "off"

    store.save_surface_view(
        device_id="panel-1", surface_id="main", session_id="s1", display="on",
        ui={"component": "TextPanel", "props": {"text": "x"}, "children": []},
    )
    ready = registry.register(make_hello(boot_id="b2"), "c2")
    assert ready["display_policy"] == "on"
