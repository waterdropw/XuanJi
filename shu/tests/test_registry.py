"""Tests for the SQLite device registry and session store."""

import sqlite3

from xuanji_shu.contracts import DEVICE_CAPABILITIES, DeviceHello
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


# -- capabilities: device.hello 上报的设备能力协商（§12.5） -------------------


def test_hello_capabilities_are_cleaned_and_persisted(tmp_path):
    """未知词汇清洗丢弃、重复去重后按上报值整体覆盖存储。"""
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    registry.register(
        make_hello(capabilities=["touch", "bogus.cap", "page.view", "touch"]), "c1"
    )
    assert store.get_device("panel-1")["capabilities"] == ["page.view", "touch"]


def test_hello_without_capabilities_defaults_to_full_set(tmp_path):
    """未上报/空列表 = 全能力：旧设备升级枢侧不发生能力降级。"""
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    registry.register(make_hello(), "c1")
    assert store.get_device("panel-1")["capabilities"] == sorted(DEVICE_CAPABILITIES)


def test_capabilities_survive_reboot_and_re_registration(tmp_path):
    """重启重连（新 boot_id）携带新能力：以最新 hello 为准覆盖。"""
    store = Store(tmp_path / "shu.db")
    registry = DeviceRegistry(store)
    registry.register(make_hello(capabilities=["touch", "page.view"]), "c1")
    registry.register(make_hello(boot_id="b2", capabilities=["touch"]), "c2")
    device = store.get_device("panel-1")
    assert device["capabilities"] == ["touch"]
    assert device["boot_id"] == "b2"


def test_pre_capabilities_database_is_migrated(tmp_path):
    """旧库（无 capabilities 列）自动迁移：存量设备按未上报语义可用。"""
    db_path = tmp_path / "shu.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE devices (
            device_id     TEXT PRIMARY KEY,
            boot_id       TEXT NOT NULL,
            role          TEXT NOT NULL,
            location_ref  TEXT,
            location_rev  INTEGER NOT NULL DEFAULT 0,
            connection_id TEXT,
            boots_seen    INTEGER NOT NULL DEFAULT 1,
            last_seen     TEXT NOT NULL,
            created_at    TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO devices VALUES ('panel-1', 'b0', 'control', NULL, 0, NULL,"
        " 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    store = Store(db_path)
    device = store.get_device("panel-1")
    assert device is not None
    assert device["capabilities"] == []
    DeviceRegistry(store).register(make_hello(capabilities=["touch"]), "c1")
    assert store.get_device("panel-1")["capabilities"] == ["touch"]
