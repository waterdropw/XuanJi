"""A2UI v1.0 surface payloads and the shared device catalog.

The device renders only components declared in the preinstalled, versioned
catalog and never executes model-generated markup. Per the 2026-12-07
adjudication (docs/display-composition.md §8) the former nested
``{component, props, children}`` tree is retired: the decision payload is an
A2UI v1.0 inline surface — a flat ``components`` adjacency list plus a
``dataModel`` — and the trust anchor is the catalog itself. Hand-written
per-property whitelists are replaced by catalog-driven JSON Schema
(subset) validation; the security properties survive intact:

* whitelist rejection — only catalog components/props/events render,
* size/depth/host limits — bytes, component count, depth, text budget,
* ``PageView``/``Scene3D`` stay childless with a hub-resolved ``src``
  (the shell only loads URLs on this hub's artifact route — Scene3D is a
  privileged host component per display-composition.md §6, never an
  arbitrary URL).

A2UI does not define host resource limits or the session envelope; those
remain explicit host constraints here (see §8 of the adjudication).
"""

from __future__ import annotations

import json
import re
from typing import Any

CATALOG_ID = "xuanji/display@1"

# Host limits (A2UI leaves these to the host; mirrored by the preinstalled
# shell and enforced by the hub before anything reaches a device).
MAX_COMPONENTS = 512
MAX_DEPTH = 32
MAX_SURFACE_BYTES = 65536
MAX_TEXT_BYTES = 32768
MAX_PROP_CHARS = 8192
MAX_DATA_MODEL_BYTES = 16384
MAX_COMPONENT_ID_CHARS = 64

_COMPONENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# A2UI v1.0 binding paths are dot paths rooted at the dataModel
# (``$.dataModel.counter.value``); internally they map onto RFC 6901
# JSON Pointers, which is what ``surface.patch`` updateDataModel uses.
_BINDING_RE = re.compile(r"^\$\.dataModel((?:\.[A-Za-z0-9_-]+)+)$")
_TEXT_BEARING = frozenset({"TextPanel", "Text", "Button"})

# Scene3D is a privileged host component (display-composition.md §6): the
# shell must never load an arbitrary URL into it, only this hub's trusted
# artifact route (``/artifacts/<id>/v<n>``) pointing at a validated scene
# page. The pattern below carries that rule inside the catalog itself.
_SCENE_ARTIFACT_URL_PATTERN = (
    r"^https?://[^/]+/artifacts/[A-Za-z0-9_-]{1,64}/v[0-9]{1,6}$")

# The device catalog: preinstalled, versioned, shared by hub and shell.
# ``schema`` is a JSON Schema subset the minimal validator below supports;
# ``childless`` / ``events`` carry the host safety properties the adjudication
# requires to survive the migration.
CATALOG: dict[str, Any] = {
    "catalogId": CATALOG_ID,
    "components": {
        "TextPanel": {
            "schema": {
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": MAX_PROP_CHARS}},
                "additionalProperties": False,
            },
        },
        "Text": {
            "schema": {
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": MAX_PROP_CHARS}},
                "additionalProperties": False,
            },
        },
        "Column": {
            "schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        "Button": {
            "schema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "maxLength": MAX_PROP_CHARS},
                    "action": {"type": "string", "maxLength": MAX_PROP_CHARS},
                },
                "additionalProperties": False,
            },
        },
        "PageView": {
            "schema": {
                "type": "object",
                "properties": {
                    "src": {
                        "type": "string",
                        "maxLength": MAX_PROP_CHARS,
                        "pattern": "^https?://",
                    },
                },
                "required": ["src"],
                "additionalProperties": False,
            },
            "childless": True,
        },
        # Host component (display-composition.md §3.2/§8): a rectangular 3D
        # viewport inside the 2D layout, backed by a trusted scene artifact
        # (scene_spec template), never model-authored code. ``mode`` is fixed
        # to "composed" (the only composition preset currently wired); the
        # schema subset has no enum support, so a pattern carries it.
        "Scene3D": {
            "schema": {
                "type": "object",
                "properties": {
                    "src": {
                        "type": "string",
                        "maxLength": MAX_PROP_CHARS,
                        "pattern": _SCENE_ARTIFACT_URL_PATTERN,
                    },
                    "mode": {
                        "type": "string",
                        "maxLength": 16,
                        "pattern": "^composed$",
                    },
                },
                "required": ["src"],
                "additionalProperties": False,
            },
            "childless": True,
        },
    },
    "events": {"counter.increment": True},
}

COMPONENT_NAMES = frozenset(CATALOG["components"])
DECLARED_EVENTS = frozenset(CATALOG["events"])


def _fail(message: str) -> None:
    raise ValueError(message)


def _encoded_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _resolve_pointer(document: Any, pointer: str) -> Any:
    """RFC 6901 JSON Pointer resolution (``/counter/value``); ``None`` if absent."""
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        return None
    current = document
    for token in pointer[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return current


def _binding_value(value: Any, data_model: Any) -> tuple[bool, Any]:
    """Resolve a dynamic prop binding ``{"path": "$.dataModel.<pointer>"}``.

    Returns ``(is_binding, resolved)``; literals come back as
    ``(False, value)``.
    """
    if isinstance(value, dict) and set(value) == {"path"} and isinstance(value["path"], str):
        match = _BINDING_RE.match(value["path"])
        if match is None:
            _fail(
                f"dynamic binding path {value['path']!r} must look like "
                "'$.dataModel.<key>.<subkey>'"
            )
        pointer = match.group(1).replace(".", "/")
        resolved = _resolve_pointer(data_model, pointer)
        if resolved is None:
            _fail(f"binding path {value['path']!r} does not resolve in dataModel")
        return True, resolved
    return False, value


def _check_schema(value: Any, schema: dict[str, Any], label: str) -> None:
    """Validate ``value`` against the JSON Schema subset used by the catalog.

    Supports: ``type`` (string/number/object), ``maxLength``, ``pattern``,
    ``required``, ``properties`` and ``additionalProperties``. Anything the
    catalog cannot express must not appear in a component schema.
    """
    expected = schema.get("type")
    if expected == "string" and not isinstance(value, str):
        _fail(f"{label} must be a string")
    if expected == "object" and not isinstance(value, dict):
        _fail(f"{label} must be an object")
    if isinstance(value, str):
        max_length = schema.get("maxLength")
        if max_length is not None and len(value) > max_length:
            _fail(f"{label} exceeds maxLength {max_length}")
        pattern = schema.get("pattern")
        if pattern is not None and re.search(pattern, value) is None:
            _fail(f"{label} does not match the catalog pattern")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                _fail(f"{label} is missing required property {key!r}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    _fail(f"{label} has property {key!r} outside the catalog")


def _children_refs(entry: dict[str, Any]) -> list[str]:
    component = entry["component"]
    refs: list[str] = []
    child = component.get("child")
    if isinstance(child, str):
        refs.append(child)
    children = component.get("children")
    if isinstance(children, list):
        refs.extend(ref for ref in children if isinstance(ref, str))
    return refs


def _check_depth(root_id: str, entries: dict[str, dict[str, Any]]) -> None:
    """Adjacency DFS: reject cycles, unreachable components and deep trees."""
    state: dict[str, int] = {}

    def visit(component_id: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            _fail(f"surface exceeds depth limit {MAX_DEPTH}")
        mark = state.get(component_id, 0)
        if mark == 1:
            _fail(f"component cycle at {component_id!r}")
        if mark == 2:
            return
        state[component_id] = 1
        for ref in _children_refs(entries[component_id]):
            visit(ref, depth + 1)
        state[component_id] = 2

    visit(root_id, 1)
    if len(state) != len(entries):
        unreachable = sorted(set(entries) - set(state))
        _fail(f"components unreachable from the root: {unreachable}")


def validate_surface(payload: Any) -> dict:
    """Normalize an A2UI v1.0 surface payload against the device catalog.

    Accepts the inline payload the decision carries — ``{surfaceId,
    catalogId, components, dataModel}`` with a flat components adjacency
    list — and returns it normalized. Raises ``ValueError`` for anything
    the preinstalled shell could not render.
    """
    if not isinstance(payload, dict):
        _fail(f"surface payload must be a dict, got {type(payload).__name__}")
    if set(payload) - {"surfaceId", "catalogId", "components", "dataModel"}:
        _fail("surface payload has unknown top-level fields")
    if payload.get("catalogId") != CATALOG_ID:
        _fail(f"surface catalogId must be {CATALOG_ID!r}")
    surface_id = payload.get("surfaceId")
    if not isinstance(surface_id, str) or not surface_id or len(surface_id) > 256:
        _fail("surfaceId must be a non-empty string of at most 256 chars")
    components = payload.get("components")
    if not isinstance(components, list) or not components:
        _fail("components must be a non-empty array")
    if len(components) > MAX_COMPONENTS:
        _fail(f"surface exceeds component limit {MAX_COMPONENTS}")
    if _encoded_size(payload) > MAX_SURFACE_BYTES:
        _fail("surface payload exceeds byte limit")

    data_model = payload.get("dataModel", {})
    if data_model is None:
        data_model = {}
    if not isinstance(data_model, dict):
        _fail("dataModel must be an object")
    if _encoded_size(data_model) > MAX_DATA_MODEL_BYTES:
        _fail(f"dataModel exceeds byte limit {MAX_DATA_MODEL_BYTES}")

    entries: dict[str, dict[str, Any]] = {}
    text_bytes = 0
    for entry in components:
        if not isinstance(entry, dict) or set(entry) - {"id", "component"}:
            _fail("component entry must have exactly id and component fields")
        component_id = entry.get("id")
        if not isinstance(component_id, str) or not _COMPONENT_ID_RE.match(component_id):
            _fail(f"component id {component_id!r} is invalid")
        if component_id in entries:
            _fail(f"component id {component_id!r} is duplicated")
        component = entry.get("component")
        if not isinstance(component, dict) or not isinstance(component.get("type"), str):
            _fail(f"component {component_id!r} needs a component.type")
        type_name = component["type"]
        definition = CATALOG["components"].get(type_name)
        if definition is None:
            _fail(f"component type {type_name!r} is not in the device catalog")

        reserved = {"type", "child", "children"}
        props = {key: value for key, value in component.items() if key not in reserved}
        _check_schema(props, definition["schema"], f"component {component_id!r} props")
        prop_schemas = definition["schema"].get("properties", {})
        checked_props: dict[str, Any] = {}
        for key, value in props.items():
            is_binding, resolved = _binding_value(value, data_model)
            if is_binding:
                # a binding renders as text: strings pass through, numbers
                # stringify (like the shell does); anything else is a
                # data-shape mismatch the device could not display
                if isinstance(resolved, str):
                    rendered = resolved
                elif isinstance(resolved, (int, float)) and not isinstance(resolved, bool):
                    rendered = str(resolved)
                else:
                    _fail(f"component {component_id!r} binding for {key!r} must resolve to text")
            else:
                _check_schema(value, prop_schemas.get(key, {}),
                              f"component {component_id!r} props.{key}")
                rendered = value if isinstance(value, str) else None
            if isinstance(rendered, str):
                if len(rendered) > MAX_PROP_CHARS:
                    _fail(f"component {component_id!r} property {key!r} exceeds {MAX_PROP_CHARS} chars")
                text_bytes += len(rendered.encode())
                if text_bytes > MAX_TEXT_BYTES:
                    _fail(f"surface text exceeds byte limit {MAX_TEXT_BYTES}")
            if key == "action":
                if type_name != "Button":
                    _fail("action is only valid on Button")
                if is_binding or not isinstance(resolved, str) or resolved not in DECLARED_EVENTS:
                    _fail(f"action {resolved!r} is not declared in the device catalog")
            checked_props[key] = value  # bindings stay intact on the wire

        child = component.get("child")
        children = component.get("children")
        if child is not None and not isinstance(child, str):
            _fail(f"component {component_id!r} child must be a component id")
        if children is not None:
            if not isinstance(children, list) or not all(isinstance(ref, str) for ref in children):
                _fail(f"component {component_id!r} children must be component ids")
        refs = _children_refs({"component": {"child": child, "children": children}})
        if definition.get("childless") and refs:
            _fail(f"component type {type_name!r} must be childless")
        if child is not None and children is not None:
            _fail(f"component {component_id!r} must use either child or children, not both")

        entry_component: dict[str, Any] = {"type": type_name, **checked_props}
        if child is not None:
            entry_component["child"] = child
        if children is not None:
            entry_component["children"] = list(children)
        entries[component_id] = {"id": component_id, "component": entry_component}

    referenced = {ref for entry in entries.values() for ref in _children_refs(entry)}
    for entry in entries.values():
        for ref in _children_refs(entry):
            if ref not in entries:
                _fail(f"component {entry['id']!r} references missing component {ref!r}")
    roots = set(entries) - referenced
    if len(roots) != 1:
        _fail(f"surface must have exactly one root component, found {len(roots)}")
    root_id = roots.pop()
    _check_depth(root_id, entries)

    return {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "components": [entries[entry_id] for entry_id in entries],
        "dataModel": data_model,
    }


def _entry_text(entry: dict[str, Any], data_model: Any) -> str | None:
    """The rendered text of a text-bearing component, literal or bound."""
    if entry["component"]["type"] not in _TEXT_BEARING:
        return None
    value = entry["component"].get("text")
    if value is None:
        return None
    _, resolved = _binding_value(value, data_model)
    if isinstance(resolved, str) and resolved.strip():
        return resolved
    if isinstance(resolved, (int, float)) and not isinstance(resolved, bool):
        return str(resolved)
    return None


def build_snapshot(surface: Any, message: str) -> dict:
    """Build the complete A2UI surface for a ``surface.switch``.

    ``surface=None`` (a pure-text answer) renders the deterministic message
    panel. A validated surface guarantees the agent ``message`` is visible:
    a text-bearing root defaults its ``text`` to the message, and a silent
    ``Column`` root gets a leading ``Text`` notice.
    """
    if surface is None:
        return {
            "surfaceId": "main",
            "catalogId": CATALOG_ID,
            "components": [
                {"id": "notice", "component": {"type": "TextPanel", "text": message}},
            ],
            "dataModel": {},
        }
    payload = validate_surface(surface)
    data_model = payload["dataModel"]
    entries = {entry["id"]: entry for entry in payload["components"]}
    if any(_entry_text(entry, data_model) for entry in entries.values()):
        return payload
    referenced = {ref for entry in entries.values() for ref in _children_refs(entry)}
    root_id = next(iter(set(entries) - referenced))
    root = entries[root_id]
    root_type = root["component"]["type"]
    if root_type in _TEXT_BEARING:
        if root["component"].get("text") is None:
            root["component"]["text"] = message
        return payload
    if root_type == "Column":
        notice = {"id": "notice", "component": {"type": "Text", "text": message}}
        children = root["component"].get("children", [])
        root["component"]["children"] = ["notice", *children]
        return {
            **payload,
            "components": [notice, *payload["components"]],
        }
    return payload
