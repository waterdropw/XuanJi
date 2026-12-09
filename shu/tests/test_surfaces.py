"""Tests for A2UI v1.0 surface snapshots and versioned surface display state."""

import re

from datetime import datetime, timezone

import pytest

from xuanji_shu.store import Store
from xuanji_shu.surfaces import SurfaceManager
from xuanji_shu.ui import CATALOG_ID, build_snapshot


def notice_surface(text: str, *, surface_id: str = "main") -> dict:
    """Minimal valid A2UI surface: one TextPanel notice component."""
    return {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "components": [
            {"id": "notice", "component": {"type": "TextPanel", "text": text}},
        ],
        "dataModel": {},
    }


def empty_panel_surface(*, surface_id: str = "main") -> dict:
    """Valid surface whose TextPanel carries no literal text."""
    return {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "components": [
            {"id": "notice", "component": {"type": "TextPanel"}},
        ],
        "dataModel": {},
    }


def binding_surface(text: str, *, surface_id: str = "main") -> dict:
    """Surface whose rendered text lives in a patchable dataModel."""
    return {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "components": [
            {"id": "notice", "component": {
                "type": "Text", "text": {"path": "$.dataModel.notice.text"}}},
        ],
        "dataModel": {"notice": {"text": text}},
    }


def update_op(pointer: str, value) -> dict:
    return {"type": "updateDataModel", "values": {pointer: value}}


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
        ui=notice_surface("hello"),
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
        ui=binding_surface("v1"),
        expires_at=expiry,
    )
    patch = manager.patch(
        "panel-1", "main", "s1", base_view_rev=first["view_rev"], display=display,
        ops=[update_op("/notice/text", "v2")],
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
        assert before["ui"]["dataModel"]["notice"]["text"] == "v2"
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
    surfaces.switch("panel-1", "main", "s1", ui=empty_panel_surface())
    far_future = datetime(2999, 1, 1, tzinfo=timezone.utc)
    message = surfaces.resync("panel-1", "main", now=far_future)
    assert message["type"] == "surface.switch"


def test_naive_expires_at_is_read_as_utc(tmp_path):
    surfaces = SurfaceManager(Store(tmp_path / "shu.db"))
    surfaces.switch(
        "panel-1", "main",
        "s1",
        ui=empty_panel_surface(),
        expires_at="2099-01-01T00:00:00",  # naive → UTC
    )
    message = surfaces.resync("panel-1", "main", now=datetime(2099, 1, 1, 1, 0, tzinfo=timezone.utc))
    assert message["type"] == "surface.blank"


def test_blank_clears_a_stored_expiry(tmp_path):
    surfaces = SurfaceManager(Store(tmp_path / "shu.db"))
    surfaces.switch(
        "panel-1", "main",
        "s1",
        ui=empty_panel_surface(),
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
    first = manager.switch("panel-1", "main", "s1", ui=empty_panel_surface(), display="on")
    blank = manager.blank("panel-1", "main", wake_mask=["network"])
    wake = manager.switch("panel-1", "main", "s2", ui=empty_panel_surface(), display="on")
    assert (first["view_rev"], blank["view_rev"], wake["view_rev"]) == (1, 2, 3)
    assert wake["type"] == "surface.switch" and wake["display"] == "on"
    assert manager.ack("panel-1", "main", 2) is False
    assert manager.ack("panel-1", "main", 3) is True


def test_resync_returns_full_current_snapshot(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=empty_panel_surface())
    assert manager.resync("panel-1", "main")["type"] == "surface.switch"


# -- catalog surface builder -------------------------------------------------


def unknown_component_surface(type_name: str) -> dict:
    return {
        "surfaceId": "main",
        "catalogId": CATALOG_ID,
        "components": [{"id": "x", "component": {"type": type_name}}],
        "dataModel": {},
    }


def test_build_snapshot_rejects_unknown_component():
    with pytest.raises(ValueError):
        build_snapshot(unknown_component_surface("WebView"), "hello")
    with pytest.raises(ValueError):
        build_snapshot(unknown_component_surface("Iframe"), "hello")


def test_scene3d_host_component_accepts_trusted_artifact_url():
    """Scene3D 宿主组件（display-composition.md §3.2）：受信制品路由通过。"""
    snapshot = build_snapshot(
        {
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [
                {"id": "root", "component": {"type": "Scene3D",
                    "src": "http://hub:8000/artifacts/scene-workbench/v3",
                    "mode": "composed"}},
            ],
            "dataModel": {},
        },
        "工作台",
    )
    assert snapshot["components"][0]["component"]["type"] == "Scene3D"
    assert snapshot["components"][0]["component"]["src"].endswith(
        "/artifacts/scene-workbench/v3")


def test_scene3d_rejects_non_artifact_and_non_composed_props():
    """特权校验（§6）：src 必须是本枢制品路由；mode 只接受 composed。"""
    def scene3d(**props):
        base = {"src": "http://hub:8000/artifacts/scene-x/v1", "mode": "composed"}
        base.update(props)
        return {
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [{"id": "root", "component": {"type": "Scene3D", **base}}],
            "dataModel": {},
        }

    # 任意 URL / 非制品路径 / 模型生成页都拒绝——特权资源只走受信模板制品
    with pytest.raises(ValueError):
        build_snapshot(scene3d(src="http://evil.example.com/page.html"), "hi")
    with pytest.raises(ValueError):
        build_snapshot(scene3d(src="http://hub:8000/static/pool.html"), "hi")
    with pytest.raises(ValueError):
        build_snapshot(scene3d(src="http://hub:8000/artifacts/../secret"), "hi")
    # mode 是组合预设钉死的：其它预设（如 video-wall）走 display composition
    with pytest.raises(ValueError):
        build_snapshot(scene3d(mode="fullscreen"), "hi")
    # childless：3D 视口内不放 2D 组件
    with pytest.raises(ValueError):
        build_snapshot({
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [
                {"id": "root", "component": {"type": "Scene3D",
                    "src": "http://hub:8000/artifacts/scene-x/v1", "mode": "composed",
                    "children": ["t"]}},
                {"id": "t", "component": {"type": "Text", "text": "in"}},
            ],
            "dataModel": {},
        }, "hi")


def test_build_snapshot_renders_message_and_normalizes_surface():
    snapshot = build_snapshot(empty_panel_surface(), "你好")
    assert snapshot["components"] == [
        {"id": "notice", "component": {"type": "TextPanel", "text": "你好"}},
    ]

    nested = build_snapshot(
        {
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [
                {"id": "root", "component": {"type": "Column", "children": ["kept"]}},
                {"id": "kept", "component": {"type": "Text", "text": "kept"}},
            ],
            "dataModel": {},
        },
        "fallback",
    )
    by_id = {entry["id"]: entry["component"] for entry in nested["components"]}
    assert by_id["kept"]["text"] == "kept"
    assert "fallback" not in by_id["kept"]


def test_build_snapshot_prepends_message_when_surface_has_no_text():
    snapshot = build_snapshot(
        {
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [
                {"id": "root", "component": {"type": "Column", "children": ["go"]}},
                {"id": "go", "component": {"type": "Button"}},
            ],
            "dataModel": {},
        },
        "notice",
    )
    assert snapshot["components"][0] == {
        "id": "notice",
        "component": {"type": "Text", "text": "notice"},
    }


def test_switch_rejects_non_catalog_surface_without_versioning(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    with pytest.raises(ValueError):
        manager.switch("panel-1", "main", "s1", ui=unknown_component_surface("WebView"))
    assert manager.resync("panel-1", "main") is None
    assert manager.ack("panel-1", "main", 1) is False


# -- patch -------------------------------------------------------------------


def test_patch_applies_ops_and_increments_view_rev(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=binding_surface("v1"))
    patch = manager.patch(
        "panel-1", "main",
        "s1",
        base_view_rev=1,
        ops=[update_op("/notice/text", "v2")],
    )
    assert patch["type"] == "surface.patch"
    assert (patch["base_view_rev"], patch["view_rev"]) == (1, 2)
    resync = manager.resync("panel-1", "main")
    assert resync["ui"]["dataModel"]["notice"]["text"] == "v2"


def test_patch_rejects_stale_base_view_rev(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=binding_surface("v1"))
    manager.switch("panel-1", "main", "s1", ui=binding_surface("v1"))
    with pytest.raises(ValueError):
        manager.patch(
            "panel-1", "main",
            "s1",
            base_view_rev=1,
            ops=[update_op("/notice/text", "v2")],
        )


def test_resync_returns_full_snapshot_not_patch_history(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=binding_surface("v1"))
    manager.patch(
        "panel-1", "main",
        "s1",
        base_view_rev=1,
        ops=[update_op("/notice/text", "v2")],
    )
    resync = manager.resync("panel-1", "main")
    assert resync["type"] == "surface.switch"
    assert resync["view_rev"] == 2
    assert resync["ui"]["dataModel"]["notice"]["text"] == "v2"
    assert "ops" not in resync


# -- blank, persistence ------------------------------------------------------


def test_blank_clears_ui_and_resync_reports_blank(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=empty_panel_surface())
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
    manager.switch("panel-1", "main", "s1", ui=empty_panel_surface(), display="on")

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
        manager.switch("panel-1", "main", "s1", ui=empty_panel_surface(), display="blink")
    assert manager.resync("panel-1", "main") is None
    assert manager.ack("panel-1", "main", 1) is False
    # the surface was never written, so the next real switch starts at rev 1
    assert manager.switch("panel-1", "main", "s1", ui=empty_panel_surface())["view_rev"] == 1


def test_switch_rejects_invalid_input_seq_without_side_effects(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    with pytest.raises(ValueError):
        manager.switch(
            "panel-1", "main",
            "s1",
            ui=empty_panel_surface(),
            input_seq=0,
        )
    assert manager.resync("panel-1", "main") is None
    assert manager.ack("panel-1", "main", 1) is False


def test_patch_rejects_invalid_display_without_side_effects(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    manager.switch("panel-1", "main", "s1", ui=binding_surface("v1"))
    with pytest.raises(ValueError):
        manager.patch(
            "panel-1", "main",
            "s1",
            base_view_rev=1,
            display="blink",
            ops=[update_op("/notice/text", "v2")],
        )
    # neither the revision nor the snapshot changed
    resync = manager.resync("panel-1", "main")
    assert resync["view_rev"] == 1
    assert resync["ui"]["dataModel"]["notice"]["text"] == "v1"
    assert manager.ack("panel-1", "main", 1) is True


def test_resync_after_display_off_switch_returns_full_snapshot(tmp_path):
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    off = manager.switch(
        "panel-1", "main", "s1", ui=notice_surface("kept"), display="off"
    )
    assert off["display"] == "off"
    resync = manager.resync("panel-1", "main")
    assert resync["type"] == "surface.switch"
    assert resync["display"] == "off"
    assert resync["view_rev"] == off["view_rev"]
    assert resync["ui"]["components"][0]["component"]["text"] == "kept"
    assert manager.ack("panel-1", "main", off["view_rev"]) is True


def _host_page_device(
    manager: SurfaceManager,
    device_id: str = "panel-1",
    session_id: str = "s1",
    data_model: dict | None = None,
) -> dict:
    """Present a full-screen PageView page (SDK direct-render path)."""
    return manager.switch(
        device_id, "main", session_id,
        ui={
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [
                {"id": "page", "component": {"type": "PageView",
                                              "src": "http://10.0.2.2:8000/artifacts/a2ui-host/v1"}},
            ],
            "dataModel": data_model if data_model is not None else {},
        },
    )


def test_push_a2ui_relays_wire_messages_without_bumping_view_rev(tmp_path):
    """SDK 直渲下行（P1）：官方 wire 消息推送不改版本、不落库。"""
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    switch = _host_page_device(manager)
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "main"}},
        {"version": "1.0", "updateComponents": {"components": []}},
    ]
    wire = manager.push_a2ui("panel-1", "main", "s1", switch["view_rev"], messages)
    assert wire["type"] == "page.a2ui"
    assert wire["session_id"] == "s1"
    assert wire["view_rev"] == switch["view_rev"]
    assert wire["messages"] == messages
    assert wire["renderer"]["protocol"] == "1.0"
    # 推送不产生新 revision，快照不变；resync 不重放 A2UI 消息。
    replay = manager.resync("panel-1", "main")
    assert replay["type"] == "surface.switch"
    assert replay["view_rev"] == switch["view_rev"]


def test_push_a2ui_rejects_stale_or_invalid_state(tmp_path):
    """过期 rev / 异 session / 灭屏 / 空载荷 / 超限载荷：全部拒绝。"""
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    switch = _host_page_device(manager)
    rev, messages = switch["view_rev"], [{"version": "1.0"}]
    with pytest.raises(ValueError, match="no live PageView"):
        manager.push_a2ui("panel-2", "main", "s1", 1, messages)
    with pytest.raises(ValueError, match="does not match"):
        manager.push_a2ui("panel-1", "main", "s1", rev + 1, messages)
    with pytest.raises(ValueError, match="does not match"):
        manager.push_a2ui("panel-1", "main", "s9", rev, messages)
    with pytest.raises(ValueError, match="messages must be"):
        manager.push_a2ui("panel-1", "main", "s1", rev, [])
    with pytest.raises(ValueError, match="messages must be"):
        manager.push_a2ui("panel-1", "main", "s1", rev, [{"version": 1}, "x"])
    with pytest.raises(ValueError, match="exceed"):
        manager.push_a2ui("panel-1", "main", "s1", rev,
                          [{"blob": "B" * 20000}] * 8)
    # 灭屏后拒绝推送（ui 已释放，iframe 已清空，推了也白发）。
    manager.blank("panel-1", "main")
    with pytest.raises(ValueError, match="no live PageView"):
        manager.push_a2ui("panel-1", "main", "s1", rev, messages)


def test_page_a2ui_sync_replays_only_matching_live_view(tmp_path):
    """页面重载重放：同会话同 rev 才回放；新视图/patch/灭屏/他机一律拒绝。"""
    manager = SurfaceManager(Store(tmp_path / "shu.db"))
    switch = _host_page_device(manager)
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "main"}},
        {"version": "1.0", "updateComponents": {"components": []}},
    ]
    # 未推送过任何批次：重放请求返回 None（首载 PAGE_READY 的空同步）。
    assert manager.page_a2ui_sync("panel-1", "main") is None
    wire = manager.push_a2ui("panel-1", "main", "s1", switch["view_rev"], messages)
    # 页面重载（Cog 崩溃重启）后的同步：返回与推送完全一致的批次。
    replay = manager.page_a2ui_sync("panel-1", "main")
    assert replay == wire
    # 重新 present（新视图，带可 patch 的 dataModel）：旧批次失效。
    fresh = _host_page_device(manager, data_model={"n": 1})
    assert manager.page_a2ui_sync("panel-1", "main") is None
    wire2 = manager.push_a2ui("panel-1", "main", "s1", fresh["view_rev"], messages)
    assert manager.page_a2ui_sync("panel-1", "main") == wire2
    # patch 使 view_rev 前进：旧批次不再匹配当前视图；patch 后重新推送
    # 即恢复重放（增量更新内容本就该由调用方重推）。
    manager.patch(
        "panel-1", "main", "s1",
        ops=[{"type": "updateDataModel", "values": {"/n": 2}}],
        base_view_rev=fresh["view_rev"],
    )
    assert manager.page_a2ui_sync("panel-1", "main") is None
    # 设备隔离：他机即使同 rev 也拿不到别人的批次。
    other = _host_page_device(manager, device_id="panel-2", session_id="s2")
    wire3 = manager.push_a2ui("panel-2", "main", "s2", other["view_rev"], messages)
    assert manager.page_a2ui_sync("panel-1", "main") is None
    assert manager.page_a2ui_sync("panel-2", "main") == wire3
    # 灭屏：页面已释放，重放请求返回 None。
    manager.blank("panel-2", "main")
    assert manager.page_a2ui_sync("panel-2", "main") is None


def test_host_page_html_locks_renderer_import_and_diag_channel():
    """A2UI host 页面模板：锁定制品 import + 诊断 marker + 双向通道 + 探针。"""
    from xuanji_shu.a2ui_host import host_page_html, renderer_import_url
    from xuanji_shu.web_runtime.a2ui import RENDERER_ARTIFACT_ID

    html = host_page_html(renderer_import_url(3))
    assert f"../{RENDERER_ARTIFACT_ID}/v3" in html
    for token in ("XUANJI_PAGE_READY", "xuanji-page-a2ui", "xuanji-page-action",
                  "xuanji-page-marker", "processMessagesWithErrors"):
        assert token in html
    # Scene3D 嵌套链路（宿主组件见 renderer bundle）：壳下发的灭屏/亮屏经
    # CustomEvent 转入元素，元素再转发给嵌套 scene iframe。
    for token in ("xuanji-page-visibility", "xuanji-scene-visibility"):
        assert token in html
    # 交互探针：label 经 JSON 字面量烧进页面；非法 label/URL 拒绝。
    probed = host_page_html(renderer_import_url(1), probe_label="Book Now")
    assert '"Book Now"' in probed
    assert "XUANJI_A2UI_ERRORS:" in probed
    assert "XUANJI_A2UI_PICK:" in probed and "XUANJI_A2UI_PICK_MISS" in probed
    assert host_page_html(renderer_import_url(1)).count("__PROBE_LABEL__") == 0
    # 模板是 Python 字符串：JS 正则里的 \r\n 必须写成 \\r\\n，否则 Python
    # 会把转义解析成真实 CR/LF 写进页面——正则字面量跨行 = 整个 module
    # 脚本语法错误 = 无 marker、无 renderer 请求的静默黑屏（曾踩坑）。
    script = html.split('<script type="module">')[1].split('</script>')[0]
    assert "\r" not in script, "页面脚本含裸 CR（Python 模板吞了 JS 转义）"
    assert re.search(r"/\[[^/\]]*[\r\n]", script) is None, \
        "JS 正则字面量内不得出现真实换行"
    with pytest.raises(ValueError):
        host_page_html("https://evil.example.com/renderer.mjs")
    with pytest.raises(ValueError):
        host_page_html("../a2ui-renderer/v0")
    with pytest.raises(ValueError):
        host_page_html(renderer_import_url(1), probe_label="bad label\u0000")
    with pytest.raises(ValueError):
        host_page_html(renderer_import_url(1), probe_label="x" * 65)
