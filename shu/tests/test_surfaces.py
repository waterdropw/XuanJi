"""Tests for whitelisted UI snapshots and versioned surface display state."""

from datetime import datetime, timezone

import pytest

from xuanji_shu.store import Store
from xuanji_shu.surfaces import SurfaceManager
from xuanji_shu.ui import build_snapshot


def test_store_journal_mode_is_configurable_and_persists(tmp_path):
    """e2e 需要 DELETE：WAL 的 -shm 在宿主/容器绑定挂载间不一致。"""
    path = tmp_path / "shu.db"
    store = Store(path, journal_mode="delete")
    try:
        assert store.journal_mode == "delete"
        store.create_session("panel-1", "s-journal")
    finally:
        store.close()
    reopened = Store(path)
    try:
        assert reopened.journal_mode == "wal"
        assert reopened.get_session("s-journal") is not None
    finally:
        reopened.close()


def test_store_rejects_unknown_journal_mode(tmp_path):
    with pytest.raises(ValueError, match="journal_mode"):
        Store(tmp_path / "shu.db", journal_mode="OFF")


def test_resync_replays_before_expiry_and_blanks_after(tmp_path):
    """An expired snapshot is never replayed (protocol §12.4 过期放弃).

    A device that reconnects after the presentation expired must not have
    its screen lit by stale content: resync blanks the surface instead.
    """
    surfaces = SurfaceManager(Store(tmp_path / "shu.db"))
    surfaces.switch(
        "panel-1", "main",
        "s1",
        ui={"component": "TextPanel", "props": {"text": "hello"}},
        expires_at="2099-01-01T00:00:00+00:00",
    )

    before = surfaces.resync("panel-1", "main", now=datetime(2098, 1, 1, tzinfo=timezone.utc))
    assert before["type"] == "surface.switch"

    after = surfaces.resync("panel-1", "main", now=datetime(2099, 1, 1, 1, 0, tzinfo=timezone.utc))
    assert after["type"] == "surface.blank"
    assert after["reason"] == "expired"
    assert surfaces.is_blank("panel-1", "main")


@pytest.mark.parametrize("display", [None, "on", "off"])
def test_patch_preserves_expiry_for_reconnect_and_store_reopen(tmp_path, display):
    path = tmp_path / "shu.db"
    store = Store(path)
    manager = SurfaceManager(store)
    expiry = "2099-01-01T00:00:00+00:00"
    first = manager.switch(
        "panel-1", "main", "s1",
        ui={"component": "TextPanel", "props": {"text": "v1"}},
        expires_at=expiry,
    )
    patch = manager.patch(
        "panel-1", "main", "s1", base_view_rev=first["view_rev"], display=display,
        ops=[{"path": [], "ui": {"component": "TextPanel", "props": {"text": "v2"}}}],
    )
    assert store.get_surface_view("panel-1", "main")["expires_at"] == expiry
    store.close()

    reopened = Store(path)
    try:
        manager = SurfaceManager(reopened)
        before = manager.resync(
            "panel-1", "main", now=datetime(2098, 1, 1, tzinfo=timezone.utc),
        )
        assert before["type"] == "surface.switch"
        assert before["view_rev"] == patch["view_rev"]
        assert before["ui"]["props"]["text"] == "v2"
        assert before["expires_at"] == expiry
        assert before["display"] == (display or "on")
        after = manager.resync(
            "panel-1", "main", now=datetime(2099, 1, 1, tzinfo=timezone.utc),
        )
        assert after["type"] == "surface.blank"
        assert after["reason"] == "expired"
        assert after["view_rev"] == patch["view_rev"] + 1
    finally:
        reopened.close()


def test_resync_without_expiry_never_blanks(tmp_path):
    surfaces = SurfaceManager(Store(tmp_path / "shu.db"))
    surfaces.switch("panel-1", "main", "s1", ui={"component": "TextPanel"})
    far_future = datetime(2999, 1, 1, tzinfo=timezone.utc)
    message = surfaces.resync("panel-1", "main", now=far_future)
    assert message["type"] == "surface.switch"


def test_naive_expires_at_is_read_as_utc(tmp_path):
    surfaces = SurfaceManager(Store(tmp_path / "shu.db"))
    surfaces.switch(
        "panel-1", "main",
        "s1",
        ui={"component": "TextPanel"},
        expires_at="2099-01-01T00:00:00",  # naive → UTC
    )
    message = surfaces.resync("panel-1", "main", now=datetime(2099, 1, 1, 1, 0, tzinfo=timezone.utc))
    assert message["type"] == "surface.blank"


def test_blank_clears_a_stored_expiry(tmp_path):
    surfaces = SurfaceManager(Store(tmp_path / "shu.db"))
    surfaces.switch(
        "panel-1", "main",
        "s1",
        ui={"component": "TextPanel"},
        expires_at="2099-01-01T00:00:00+00:00",
    )
    surfaces.blank("panel-1", "main", wake_mask=["network"])
    view = surfaces._store.get_surface_view("panel-1", "main")
    assert view["expires_at"] is None


def test_legacy_database_without_expires_at_column_is_migrated(tmp_path):
    """An existing pre-expires_at DB keeps working: the column is ALTERed in."""
    import sqlite3

    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(path)
    legacy.execute(
        """
        CREATE TABLE surface_views (
            surface_id  TEXT PRIMARY KEY,
            session_id  TEXT NOT NULL,
            view_rev    INTEGER NOT NULL,
            display     TEXT NOT NULL,
            ui          TEXT,
            wake_mask   TEXT,
            reason      TEXT,
            updated_at  TEXT NOT NULL
        )
        """
    )
    legacy.execute(
        "INSERT INTO surface_views VALUES ('main', 's1', 7, 'on', NULL, '[]', NULL, 'now')"
    )
    legacy.commit()
    legacy.close()

    surfaces = SurfaceManager(Store(path))
    assert surfaces.resync("panel-1", "main") is None
    row = surfaces._store._conn.execute("SELECT * FROM legacy_surface_views").fetchone()
    assert row["view_rev"] == 7  # unknown owner is retained, never guessed


# -- brief Step 1: versioning and server-initiated wake ---------------------


def test_switch_blank_and_server_wake_are_ordered(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    first = manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"}, display="on")
    blank = manager.blank("panel-1", "main", wake_mask=["network"])
    wake = manager.switch("panel-1", "main", "s2", ui={"component": "TextPanel"}, display="on")
    assert (first["view_rev"], blank["view_rev"], wake["view_rev"]) == (1, 2, 3)
    assert wake["type"] == "surface.switch" and wake["display"] == "on"
    assert manager.ack("panel-1", "main", 2) is False
    assert manager.ack("panel-1", "main", 3) is True


def test_resync_returns_full_current_snapshot(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"})
    assert manager.resync("panel-1", "main")["type"] == "surface.switch"


# -- whitelist UI builder ---------------------------------------------------


def test_build_snapshot_rejects_unknown_component():
    with pytest.raises(ValueError):
        build_snapshot({"component": "WebView"}, "hello")
    with pytest.raises(ValueError):
        build_snapshot(
            {"component": "Column", "children": [{"component": "Iframe"}]}, "hello"
        )


def test_build_snapshot_renders_message_and_normalizes_tree():
    snapshot = build_snapshot({"component": "TextPanel"}, "你好")
    assert snapshot == {
        "component": "TextPanel",
        "props": {"text": "你好"},
        "children": [],
    }

    nested = build_snapshot(
        {
            "component": "Column",
            "props": {"gap": 8},
            "children": [{"component": "Text", "props": {"text": "kept"}}],
        },
        "fallback",
    )
    assert nested["children"][0]["props"]["text"] == "kept"
    assert "fallback" not in nested["children"][0]["props"]


def test_build_snapshot_prepends_message_when_tree_has_no_text():
    snapshot = build_snapshot(
        {"component": "Column", "children": [{"component": "Button"}]}, "notice"
    )
    assert snapshot["children"][0] == {
        "component": "Text",
        "props": {"text": "notice"},
        "children": [],
    }


def test_switch_rejects_non_whitelisted_ui_without_versioning(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    with pytest.raises(ValueError):
        manager.switch("panel-1", "main", "s1", ui={"component": "WebView"})
    assert manager.resync("panel-1", "main") is None
    assert manager.ack("panel-1", "main", 1) is False


# -- patch -------------------------------------------------------------------


def test_patch_applies_ops_and_increments_view_rev(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel", "props": {"text": "v1"}})
    patch = manager.patch(
        "panel-1", "main",
        "s1",
        base_view_rev=1,
        ops=[{"path": [], "ui": {"component": "TextPanel", "props": {"text": "v2"}}}],
    )
    assert patch["type"] == "surface.patch"
    assert (patch["base_view_rev"], patch["view_rev"]) == (1, 2)
    assert manager.resync("panel-1", "main")["ui"]["props"]["text"] == "v2"


def test_patch_rejects_stale_base_view_rev(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"})
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"})
    with pytest.raises(ValueError):
        manager.patch(
            "panel-1", "main",
            "s1",
            base_view_rev=1,
            ops=[{"path": [], "ui": {"component": "Text"}}],
        )


def test_resync_returns_full_snapshot_not_patch_history(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel", "props": {"text": "v1"}})
    manager.patch(
        "panel-1", "main",
        "s1",
        base_view_rev=1,
        ops=[{"path": [], "ui": {"component": "TextPanel", "props": {"text": "v2"}}}],
    )
    resync = manager.resync("panel-1", "main")
    assert resync["type"] == "surface.switch"
    assert resync["view_rev"] == 2
    assert resync["ui"]["props"]["text"] == "v2"
    assert "ops" not in resync


# -- blank, persistence ------------------------------------------------------


def test_blank_clears_ui_and_resync_reports_blank(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"})
    blank = manager.blank("panel-1", "main", wake_mask=["network"], reason="idle")
    assert blank["type"] == "surface.blank"
    assert blank["display"] == "off"
    assert blank["wake_mask"] == ["network"]
    assert blank["reason"] == "idle"

    resync = manager.resync("panel-1", "main")
    assert resync["type"] == "surface.blank"
    assert resync["view_rev"] == blank["view_rev"]


def test_surface_view_survives_store_reopen(tmp_path):
    db_path = tmp_path / "shu.db"
    manager = SurfaceManager(Store(db_path))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"}, display="on")

    reopened = SurfaceManager(Store(db_path))
    resync = reopened.resync("panel-1", "main")
    assert resync["type"] == "surface.switch"
    assert resync["view_rev"] == 1
    assert resync["display"] == "on"
    assert reopened.ack("panel-1", "main", 1) is True


# -- fix round 1: validate before write, resync keeps explicit-off snapshots --


def test_switch_rejects_invalid_display_without_side_effects(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    with pytest.raises(ValueError):
        manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"}, display="blink")
    assert manager.resync("panel-1", "main") is None
    assert manager.ack("panel-1", "main", 1) is False
    # the surface was never written, so the next real switch starts at rev 1
    assert manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel"})["view_rev"] == 1


def test_switch_rejects_invalid_input_seq_without_side_effects(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    with pytest.raises(ValueError):
        manager.switch(
            "panel-1", "main",
            "s1",
            ui={"component": "TextPanel"},
            input_seq=0,
        )
    assert manager.resync("panel-1", "main") is None
    assert manager.ack("panel-1", "main", 1) is False


def test_patch_rejects_invalid_display_without_side_effects(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui={"component": "TextPanel", "props": {"text": "v1"}})
    with pytest.raises(ValueError):
        manager.patch(
            "panel-1", "main",
            "s1",
            base_view_rev=1,
            display="blink",
            ops=[
                {
                    "path": [],
                    "ui": {"component": "TextPanel", "props": {"text": "v2"}},
                }
            ],
        )
    # neither the revision nor the snapshot changed
    resync = manager.resync("panel-1", "main")
    assert resync["view_rev"] == 1
    assert resync["ui"]["props"]["text"] == "v1"
    assert manager.ack("panel-1", "main", 1) is True


def test_resync_after_display_off_switch_returns_full_snapshot(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    off = manager.switch(
        "panel-1", "main", "s1", ui={"component": "TextPanel", "props": {"text": "kept"}}, display="off"
    )
    assert off["display"] == "off"
    resync = manager.resync("panel-1", "main")
    assert resync["type"] == "surface.switch"
    assert resync["display"] == "off"
    assert resync["view_rev"] == off["view_rev"]
    assert resync["ui"]["props"]["text"] == "kept"
    assert manager.ack("panel-1", "main", off["view_rev"]) is True
