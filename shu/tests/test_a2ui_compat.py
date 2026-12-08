"""A2UI 官方载荷兼容层：官方消息序列 → 璇玑内联 surface。

vendored 官方 eval 载荷（订餐卡片/列表，Apache-2.0）必须保持原文不动
（provenance 锁定完整性哈希）；本测试验证 a2ui_compat 的转换语义、
枢侧 catalog 裁决通过，以及不可转换结构的显式失败。
"""

from __future__ import annotations

import hashlib
import json

import pytest

from xuanji_shu.a2ui_compat import (
    ConversionError,
    official_to_inline,
    load_fixture,
)
from xuanji_shu.ui import validate_surface

# 设备 catalog 目前只声明了这一个事件；官方 payload 的订餐事件映射到它，
# e2e 里 Book Now 按钮的触控即走同一条 action 通道。
EVENT_MAP = {"book_restaurant": "counter.increment"}

FIXTURES = [
    "restaurant_single_column_list_v1_0.json",
    "restaurant_two_column_list_v1_0.json",
]


# -- vendored 原文完整性 -------------------------------------------------------

def test_vendored_fixtures_match_provenance():
    """官方载荷必须逐字保存：完整性哈希与 provenance.json 一致。"""
    provenance = json.loads(
        load_provenance_bytes().decode("utf-8"))
    for name, meta in provenance["files"].items():
        raw = fixture_bytes(name)
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"]
        # 每个文件都是官方消息序列：version 1.0 + createSurface 开头
        messages = json.loads(raw)
        assert messages[0]["createSurface"]["surfaceId"]
        assert all(m.get("version") == "1.0" for m in messages)


def load_provenance_bytes() -> bytes:
    from importlib.resources import files
    return (files("xuanji_shu") / "fixtures" / "a2ui" / "provenance.json").read_bytes()


def fixture_bytes(name: str) -> bytes:
    from importlib.resources import files
    return (files("xuanji_shu") / "fixtures" / "a2ui" / name).read_bytes()


# -- 转换 + 裁决 ---------------------------------------------------------------

def test_single_column_list_converts_and_passes_adjudication():
    result = official_to_inline(load_fixture(FIXTURES[0]), event_map=EVENT_MAP)
    surface = result.validated()  # ui.validate_surface：枢侧裁决通过
    assert surface["catalogId"] == "xuanji/display@1"

    entries = {entry["id"]: entry["component"] for entry in surface["components"]}
    # 标题是绝对绑定；官方 basic catalog 的 List 按数据项展开为具体子树
    assert entries["title_heading"]["text"] == {"path": "$.dataModel.title"}
    assert entries["item_list"]["type"] == "Column"
    assert len(entries["item_list"]["children"]) == 2
    first_card = entries["item_list"]["children"][0]
    assert entries[first_card]["type"] == "Column"  # Card → Column
    # 相对绑定按 item 指针重写；数字型 rating 在渲染侧字符串化
    assert entries[f"item_list-template_name-0"]["text"] == {
        "path": "$.dataModel.items.0.name"}
    assert entries[f"item_list-template_rating-1"]["text"] == {
        "path": "$.dataModel.items.1.rating"}
    # Button：官方 child Text 变 text prop，事件经映射进 catalog 事件表
    button_id = f"item_list-template_book_button-0"
    assert entries[button_id]["type"] == "Button"
    assert entries[button_id]["action"] == "counter.increment"
    assert entries[button_id]["text"] == "Book Now"
    # 降级记录是显式的：Image 丢弃、Card/Row 映射、List 展开
    joined = "\n".join(result.notes)
    assert "Image dropped" in joined
    assert "Card → Column" in joined
    assert "Row → Column" in joined
    assert "List expanded to 2 item(s)" in joined


def test_two_column_list_expands_pair_rows():
    result = official_to_inline(load_fixture(FIXTURES[1]), event_map=EVENT_MAP)
    surface = result.validated()
    entries = {entry["id"]: entry["component"] for entry in surface["components"]}
    # items 是成对数组：一行的左右卡片绑定到 items.0.{0,1}
    assert entries["restaurant_list"]["children"] == ["restaurant_list-row_template-0"]
    row = entries["restaurant_list-row_template-0"]
    assert row["children"] == [
        "restaurant_list-card_template_left-0",
        "restaurant_list-card_template_right-0",
    ]
    assert entries["restaurant_list-template_name_left-0"]["text"] == {
        "path": "$.dataModel.items.0.0.name"}
    assert entries["restaurant_list-template_name_right-0"]["text"] == {
        "path": "$.dataModel.items.0.1.name"}


def test_conversion_surface_shares_the_runtime_snapshot_path():
    """转换产物可与枢侧 build_snapshot（同 ui.validate_surface）协同。"""
    from xuanji_shu.ui import build_snapshot

    result = official_to_inline(load_fixture(FIXTURES[0]), event_map=EVENT_MAP)
    snapshot = build_snapshot(result.surface, "官方订餐列表已上屏")
    assert snapshot["catalogId"] == "xuanji/display@1"
    ids = {entry["id"] for entry in snapshot["components"]}
    # 根 Column 有可见文本（标题绑定可解析），不需要补 notice
    assert "root" in ids and "notice" not in ids


# -- 显式失败路径 ---------------------------------------------------------------

def test_unknown_event_fails_loudly():
    messages = load_fixture(FIXTURES[0])
    with pytest.raises(ConversionError, match="not covered by event_map"):
        official_to_inline(messages, event_map={})


def test_unmappable_component_fails_loudly():
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "main", "catalogId": "x"}},
        {"version": "1.0", "updateComponents": {"surfaceId": "main", "components": [
            {"id": "root", "component": "Chart", "series": []},
        ]}},
    ]
    with pytest.raises(ConversionError, match="Chart"):
        official_to_inline(messages, event_map=EVENT_MAP)


def test_template_path_must_resolve_to_a_list():
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "main", "catalogId": "x"}},
        {"version": "1.0", "updateComponents": {"surfaceId": "main", "components": [
            {"id": "root", "component": "List",
             "children": {"componentId": "item", "path": "/missing"}},
            {"id": "item", "component": "Text", "text": "x"},
        ]}},
        {"version": "1.0", "updateDataModel": {"surfaceId": "main", "path": "/",
                                               "value": {}}},
    ]
    with pytest.raises(ConversionError, match="does not resolve to a list"):
        official_to_inline(messages, event_map=EVENT_MAP)


def test_relative_binding_outside_template_fails():
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "main", "catalogId": "x"}},
        {"version": "1.0", "updateComponents": {"surfaceId": "main", "components": [
            {"id": "root", "component": "Text", "text": {"@path": "title"}},
        ]}},
        {"version": "1.0", "updateDataModel": {"surfaceId": "main", "path": "/",
                                               "value": {"title": "t"}}},
    ]
    with pytest.raises(ConversionError, match="no data scope"):
        official_to_inline(messages, event_map=EVENT_MAP)


def test_binding_must_resolve_in_data_model():
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "main", "catalogId": "x"}},
        {"version": "1.0", "updateComponents": {"surfaceId": "main", "components": [
            {"id": "root", "component": "Text", "text": {"@path": "/absent"}},
        ]}},
        {"version": "1.0", "updateDataModel": {"surfaceId": "main", "path": "/",
                                               "value": {"title": "t"}}},
    ]
    with pytest.raises(ConversionError, match="does not resolve in dataModel"):
        official_to_inline(messages, event_map=EVENT_MAP)
