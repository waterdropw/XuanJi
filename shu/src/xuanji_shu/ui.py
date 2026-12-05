"""Whitelisted declarative UI snapshots.

The device renders only pre-installed shell components and never executes
model-generated markup. ``build_snapshot`` turns a validated ``UiIntent``
tree into the complete snapshot carried by ``surface.switch`` and
``surface.resync``, and guarantees the agent message is always visible.
"""

from __future__ import annotations

import json
from typing import Any

from .contracts import UiIntent

ALLOWED_COMPONENTS = frozenset({"TextPanel", "Column", "Text", "Button", "PageView"})
_TEXT_BEARING = frozenset({"TextPanel", "Text", "Button"})


def _coerce(ui_intent: Any) -> UiIntent:
    if isinstance(ui_intent, UiIntent):
        return ui_intent
    if isinstance(ui_intent, dict):
        return UiIntent(**ui_intent)
    raise ValueError(
        f"ui intent must be a dict or UiIntent, got {type(ui_intent).__name__}"
    )


def validate_ui_tree(ui_intent: Any) -> dict:
    """Normalize an intent into a plain tree, rejecting unknown components.

    Raises ``ValueError`` for any component outside the whitelist, at any
    depth of the tree.
    """
    intent = _coerce(ui_intent)
    if intent.component not in ALLOWED_COMPONENTS:
        raise ValueError(f"component {intent.component!r} is not allowed")
    return {
        "component": intent.component,
        "props": dict(intent.props),
        "children": [validate_ui_tree(child) for child in intent.children],
    }


def validate_device_ui_tree(ui_intent: Any) -> dict:
    """Match the preinstalled shell's property and size limits for model UI.

    Reject unsupported props instead of stripping them or leaving a device
    stuck resyncing a snapshot it can never render. Generic UiIntent DTOs stay
    extensible; this boundary is explicitly the current device vocabulary.
    """
    tree = validate_ui_tree(ui_intent)
    if len(json.dumps(tree, ensure_ascii=False, separators=(",", ":")).encode()) > 65536:
        raise ValueError("device UI tree exceeds byte limit")
    pending = [(tree, 1)]
    count = text_bytes = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if count > 512 or depth > 32:
            raise ValueError("device UI exceeds node/depth limit")
        if node["component"] == "PageView" and node["children"]:
            raise ValueError("PageView must be childless")
        if node["component"] == "PageView" and not isinstance(node["props"].get("src"), str):
            raise ValueError("PageView requires an http(s) src")
        for key, value in node["props"].items():
            if key == "src":
                if node["component"] != "PageView":
                    raise ValueError("unsupported device UI property")
                if not (isinstance(value, str)
                        and (value.startswith("http://") or value.startswith("https://"))):
                    raise ValueError("PageView src must be an http(s) URL")
            elif key != "text" and not (key == "action" and node["component"] == "Button"):
                raise ValueError("unsupported device UI property")
            if not isinstance(value, str) or len(value.encode("utf-16-le")) // 2 > 8192:
                raise ValueError("invalid device UI property value")
            text_bytes += len(value.encode())
            if text_bytes > 32768:
                raise ValueError("device UI text exceeds byte limit")
            if key == "action" and value != "counter.increment":
                raise ValueError("unsupported device UI action")
        pending.extend((child, depth + 1) for child in node["children"])
    return tree


def build_snapshot(ui_intent: Any, message: str) -> dict:
    """Build the complete UI snapshot for a ``surface.switch``.

    The agent ``message`` is always rendered somewhere: text-bearing roots
    (``TextPanel``/``Text``/``Button``) default their ``text`` prop to it,
    and a ``Column`` root gets a leading ``Text`` child unless the tree
    already declares some text.
    """
    return _ensure_message(validate_ui_tree(ui_intent), message)


def _ensure_message(tree: dict, message: str) -> dict:
    component = tree["component"]
    if component in _TEXT_BEARING:
        props = dict(tree["props"])
        if not str(props.get("text", "")).strip():
            props["text"] = message
        return {**tree, "props": props}
    if component == "Column" and not _has_text(tree):
        notice = {"component": "Text", "props": {"text": message}, "children": []}
        return {**tree, "children": [notice, *tree["children"]]}
    return tree


def _has_text(tree: dict) -> bool:
    if str(tree["props"].get("text", "")).strip():
        return True
    return any(_has_text(child) for child in tree["children"])
