"""官方 A2UI v1.0 wire 消息校验与编译器（面向 18 组件 basic catalog）。

作为官方 A2UI SDK 直渲页（``a2ui_host.host_page_html``）与在线模型生成
（``model_provider`` ``a2ui_surface``）之间的单一安全校验边界：

* 仅依赖标准库 + 包内白名单常量（``BASIC_CATALOG_COMPONENTS`` /
  ``THEME_IDS``），不执行任何载荷内容；
* 校验组件类型、UAX #31 组件 ID（杜绝连字符导致端侧 ``@a2ui/web_core``
  校验失败）、引用闭包/无环/深度、动作名词法、危险 URL scheme、载荷
  字节预算；
* 把模型产出的结构化 ``a2ui_surface``（``{theme?, layout?, components,
  dataModel?}``）确定性编译为标准官方 A2UI v1.0 三段 wire 批次
  （``createSurface`` / ``updateComponents`` / 可选 ``updateDataModel``），
  供 ``a2ui_host.host_page_html(..., initial_messages=...)`` 内嵌首屏渲染。
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from .web_runtime import a2ui
from .web_runtime.a2ui import theme as a2ui_theme

# 与 surfaces.MAX_A2UI_PUSH_BYTES / shell MAX_A2UI_PUSH_BYTES 同值。
MAX_WIRE_BYTES = 131072
MAX_WIRE_COMPONENTS = 256
MAX_WIRE_DEPTH = 32
MAX_WIRE_DATA_BYTES = 65536

# @a2ui/web_core 按 UAX #31 校验组件 ID（不允许连字符 `-`）。
_COMPONENT_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
# 与 a2ui_host.ACTION_NAME_RE / shell A2UI_ACTION_RE 同词法。
_ACTION_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,47}$")
_UNSAFE_URL_RE = re.compile(r"^\s*(?:javascript:|vbscript:|data\s*:\s*text/html)", re.IGNORECASE)

_ALLOWED_MESSAGE_OPS = frozenset({
    "createSurface",
    "updateComponents",
    "updateDataModel",
    "deleteSurface",
})
_HOST_EXTENSION_COMPONENTS = frozenset({
    "Scene3D",
    "SceneMeta3D",
    "Part3D",
    "Panel3D",
})
_LAYOUT_MAX_WIDTH: dict[str, int | None] = {
    "card": 640,
    "full": None,
}
DEFAULT_THEME_ID = "luckin-dark"


def _encoded_bytes(value: Any) -> int:
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"wire payload is not JSON-serializable: {exc}") from None
    return len(encoded.encode("utf-8"))


def _child_refs(node: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    child = node.get("child")
    if isinstance(child, str):
        refs.append(child)
    elif child is not None:
        raise ValueError(f"component {node.get('id')!r} child must be a string")

    children = node.get("children")
    if isinstance(children, list):
        for ref in children:
            if not isinstance(ref, str):
                raise ValueError(f"component {node.get('id')!r} children entries must be strings")
            refs.append(ref)
    elif isinstance(children, dict):
        # 官方 List 模板语法：{"componentId": "<id>", "path": "<pointer>"}
        comp_id = children.get("componentId")
        path = children.get("path")
        if not isinstance(comp_id, str) or not comp_id or not isinstance(path, str) or not path:
            raise ValueError(
                f"component {node.get('id')!r} template children requires componentId and path"
            )
        refs.append(comp_id)
    elif children is not None:
        raise ValueError(f"component {node.get('id')!r} children must be an array or template")

    # Modal 引用字段
    for key in ("entryPointChild", "contentChild", "trigger", "content"):
        val = node.get(key)
        if val is None:
            continue
        if not isinstance(val, str):
            raise ValueError(f"component {node.get('id')!r} {key} must be a string")
        refs.append(val)

    # Tabs 引用字段（官方 v1.0 用 tabs / tabItems）
    for key in ("tabs", "tabItems"):
        items = node.get(key)
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError(f"component {node.get('id')!r} {key} must be a list")
        for item in items:
            if isinstance(item, dict) and "child" in item:
                tab_child = item["child"]
                if not isinstance(tab_child, str):
                    raise ValueError(f"component {node.get('id')!r} {key}.child must be a string")
                refs.append(tab_child)
    return refs


def _validate_component_safety(node: dict[str, Any]) -> None:
    node_id = node["id"]
    url = node.get("url")
    if isinstance(url, str) and _UNSAFE_URL_RE.match(url):
        raise ValueError(f"component {node_id!r} url scheme is not allowed")

    action = node.get("action")
    if action is not None:
        if not isinstance(action, dict):
            raise ValueError(f"component {node_id!r} action must be an object")
        event = action.get("event")
        if event is not None:
            if not isinstance(event, dict):
                raise ValueError(f"component {node_id!r} action.event must be an object")
            name = event.get("name")
            if not isinstance(name, str) or not _ACTION_NAME_RE.match(name):
                raise ValueError(f"component {node_id!r} action.event.name is invalid")


def _validate_components_list(
    components: Any, *, allowed_components: frozenset[str],
) -> None:
    if not isinstance(components, list) or not components:
        raise ValueError("updateComponents.components must be a non-empty list")
    if len(components) > MAX_WIRE_COMPONENTS:
        raise ValueError(f"updateComponents exceeds {MAX_WIRE_COMPONENTS} components")

    by_id: dict[str, dict[str, Any]] = {}
    refs_map: dict[str, list[str]] = {}
    for entry in components:
        if not isinstance(entry, dict):
            raise ValueError("component entry must be an object")
        comp_id = entry.get("id")
        if not isinstance(comp_id, str) or not _COMPONENT_ID_RE.match(comp_id):
            raise ValueError(f"component id {comp_id!r} is invalid")
        if comp_id in by_id:
            raise ValueError(f"duplicate component id {comp_id!r}")
        comp_type = entry.get("component")
        if not isinstance(comp_type, str) or comp_type not in allowed_components:
            raise ValueError(f"component type {comp_type!r} is not in allowed catalog")
        _validate_component_safety(entry)
        by_id[comp_id] = entry
        refs_map[comp_id] = _child_refs(entry)

    # 校验引用闭包（允许仅在同批次内自包含的树；增量单节点更新若引用不存在则拒绝）
    for comp_id, refs in refs_map.items():
        for ref in refs:
            if ref not in by_id:
                raise ValueError(f"component {comp_id!r} references missing component {ref!r}")

    # 环路与深度检查
    state: dict[str, int] = {}

    def visit(cid: str, depth: int) -> None:
        if depth > MAX_WIRE_DEPTH:
            raise ValueError(f"component tree exceeds depth limit {MAX_WIRE_DEPTH}")
        mark = state.get(cid, 0)
        if mark == 1:
            raise ValueError(f"component cycle at {cid!r}")
        if mark == 2:
            return
        state[cid] = 1
        for ref in refs_map[cid]:
            visit(ref, depth + 1)
        state[cid] = 2

    for cid in by_id:
        if state.get(cid, 0) == 0:
            visit(cid, 1)


def validate_wire_messages(
    messages: Any, *, allow_host_components: bool = False,
) -> list[dict[str, Any]]:
    """校验官方 A2UI v1.0 wire 消息批次，返回规范化深拷贝。"""
    if not isinstance(messages, list) or not messages:
        raise ValueError("wire messages must be a non-empty list")
    if _encoded_bytes(messages) > MAX_WIRE_BYTES:
        raise ValueError(f"wire messages exceed {MAX_WIRE_BYTES} bytes")

    allowed_components = (
        a2ui.BASIC_CATALOG_COMPONENTS | _HOST_EXTENSION_COMPONENTS
        if allow_host_components
        else a2ui.BASIC_CATALOG_COMPONENTS
    )
    created_surfaces: set[str] = set()

    for index, msg in enumerate(messages):
        if not isinstance(msg, dict):
            raise ValueError(f"wire message[{index}] must be an object")
        if msg.get("version") != a2ui.PROTOCOL_VERSION:
            raise ValueError(
                f"wire message[{index}] version must be {a2ui.PROTOCOL_VERSION!r}"
            )
        unknown = set(msg) - {"version"} - _ALLOWED_MESSAGE_OPS
        if unknown:
            raise ValueError(f"wire message[{index}] has unknown keys {sorted(unknown)}")
        ops = [k for k in _ALLOWED_MESSAGE_OPS if k in msg]
        if len(ops) != 1:
            raise ValueError(
                f"wire message[{index}] must contain exactly one operation"
            )
        op = ops[0]
        body = msg[op]
        if not isinstance(body, dict):
            raise ValueError(f"wire message[{index}].{op} must be an object")

        surface_id = body.get("surfaceId")
        if not isinstance(surface_id, str) or not surface_id or len(surface_id) > 64:
            raise ValueError(f"wire message[{index}].{op}.surfaceId is invalid")

        if op == "createSurface":
            if body.get("catalogId") != a2ui.CATALOG_ID:
                raise ValueError(
                    f"wire message[{index}].createSurface.catalogId must be {a2ui.CATALOG_ID!r}"
                )
            if surface_id in created_surfaces:
                raise ValueError(
                    f"duplicate createSurface for surfaceId {surface_id!r}"
                )
            created_surfaces.add(surface_id)
        elif op == "updateComponents":
            _validate_components_list(
                body.get("components"), allowed_components=allowed_components
            )
        elif op == "updateDataModel":
            path = body.get("path")
            if path is not None and (not isinstance(path, str) or not path.startswith("/")):
                raise ValueError(
                    f"wire message[{index}].updateDataModel.path must start with '/'"
                )
            if "value" in body and _encoded_bytes(body["value"]) > MAX_WIRE_DATA_BYTES:
                raise ValueError(
                    f"wire message[{index}].updateDataModel.value exceeds {MAX_WIRE_DATA_BYTES} bytes"
                )
        elif op == "deleteSurface":
            pass

    return copy.deepcopy(messages)


def compile_a2ui_surface(
    spec: Any,
) -> tuple[list[dict[str, Any]], str | None, int | None]:
    """把模型产出的 ``a2ui_surface`` 规范编译为官方 A2UI v1.0 wire 批次。

    返回 ``(messages, theme_id, card_max_width)``：
    - ``theme_id``：缺省 ``"luckin-dark"``，显式 ``None`` 走官方默认主题，
      其余必须属于 ``theme.THEME_IDS`` 白名单；
    - ``card_max_width``：``layout="card"``（默认）→ ``640``，``"full"`` → ``None``。
    """
    if not isinstance(spec, dict):
        raise ValueError("a2ui_surface must be an object")
    unknown = set(spec) - {"theme", "layout", "components", "dataModel"}
    if unknown:
        raise ValueError(f"a2ui_surface has unknown keys {sorted(unknown)}")

    if "theme" not in spec:
        theme_id: str | None = DEFAULT_THEME_ID
    else:
        raw_theme = spec["theme"]
        if raw_theme is None:
            theme_id = None
        elif isinstance(raw_theme, str) and raw_theme in a2ui_theme.THEME_IDS:
            theme_id = raw_theme
        else:
            raise ValueError(f"a2ui_surface theme {raw_theme!r} is not in THEME_IDS")

    layout = spec.get("layout", "card")
    if not isinstance(layout, str) or layout not in _LAYOUT_MAX_WIDTH:
        raise ValueError(f"a2ui_surface layout must be one of {sorted(_LAYOUT_MAX_WIDTH)}")
    card_max_width = _LAYOUT_MAX_WIDTH[layout]

    components = spec.get("components")
    if not isinstance(components, list) or not components:
        raise ValueError("a2ui_surface.components must be a non-empty list")
    if not any(isinstance(c, dict) and c.get("id") == "root" for c in components):
        raise ValueError("a2ui_surface.components must include a component with id='root'")

    data_model = spec.get("dataModel")
    if data_model is not None and not isinstance(data_model, dict):
        raise ValueError("a2ui_surface.dataModel must be an object or null")

    messages: list[dict[str, Any]] = [
        {
            "version": a2ui.PROTOCOL_VERSION,
            "createSurface": {
                "surfaceId": "main",
                "catalogId": a2ui.CATALOG_ID,
            },
        },
        {
            "version": a2ui.PROTOCOL_VERSION,
            "updateComponents": {
                "surfaceId": "main",
                "components": components,
            },
        },
    ]
    if data_model:
        messages.append({
            "version": a2ui.PROTOCOL_VERSION,
            "updateDataModel": {
                "surfaceId": "main",
                "path": "/",
                "value": data_model,
            },
        })

    validated = validate_wire_messages(messages, allow_host_components=False)
    return validated, theme_id, card_max_width


def counter_wire_messages(value: int = 0) -> list[dict[str, Any]]:
    """共享计数器的官方 A2UI v1.0 wire 批次（用于 ``shared-counter-host``）。"""
    messages: list[dict[str, Any]] = [
        {
            "version": a2ui.PROTOCOL_VERSION,
            "createSurface": {
                "surfaceId": "main",
                "catalogId": a2ui.CATALOG_ID,
            },
        },
        {
            "version": a2ui.PROTOCOL_VERSION,
            "updateComponents": {
                "surfaceId": "main",
                "components": [
                    {"id": "root", "component": "Card", "child": "counter_col"},
                    {
                        "id": "counter_col",
                        "component": "Column",
                        "children": ["counter_title", "counter_value", "counter_inc"],
                    },
                    {
                        "id": "counter_title",
                        "component": "Text",
                        "variant": "caption",
                        "text": "共享计数",
                    },
                    {
                        "id": "counter_value",
                        "component": "Text",
                        "variant": "body",
                        "text": {"@path": "/counter/value"},
                    },
                    {
                        "id": "counter_inc",
                        "component": "Button",
                        "variant": "primary",
                        "child": "counter_inc_label",
                        "action": {"event": {"name": "counter.increment"}},
                    },
                    {
                        "id": "counter_inc_label",
                        "component": "Text",
                        "text": "+1",
                    },
                ],
            },
        },
        {
            "version": a2ui.PROTOCOL_VERSION,
            "updateDataModel": {
                "surfaceId": "main",
                "path": "/",
                "value": {"counter": {"value": value}},
            },
        },
    ]
    return validate_wire_messages(messages, allow_host_components=False)
