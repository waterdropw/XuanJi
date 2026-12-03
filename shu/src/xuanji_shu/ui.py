"""Whitelisted declarative UI snapshots.

The device renders only pre-installed shell components and never executes
model-generated markup. ``build_snapshot`` turns a validated ``UiIntent``
tree into the complete snapshot carried by ``surface.switch`` and
``surface.resync``, and guarantees the agent message is always visible.
"""

from __future__ import annotations

from typing import Any

from .contracts import UiIntent

ALLOWED_COMPONENTS = frozenset({"TextPanel", "Column", "Text", "Button"})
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
