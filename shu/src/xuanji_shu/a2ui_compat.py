"""Official A2UI v1.0 payload compatibility layer.

The A2UI official eval/example payloads are **message sequences**
(``createSurface`` / ``updateComponents`` / ``updateDataModel``) written
against the official basic catalog (``List`` / ``Card`` / ``Row`` /
``Image`` / template-children lists). The XuanJi device consumes a single
inline surface — a flat components adjacency list plus a ``dataModel`` —
constrained to the preinstalled ``xuanji/display@1`` catalog
(docs/display-composition.md §8).

``official_to_inline`` converts the former into the latter so the official
payloads can run through the exact same adjudication and rendering path as
model-generated surfaces. The conversion is explicit about every
degradation: each simplification is recorded as a note on the result, and
anything the device catalog cannot express (unknown component, unknown
event, non-list template path) fails loudly instead of silently.

Mapping rules:

- ``Text`` → ``Text``; ``Column``/``Row``/``Card`` → ``Column`` (Row loses
  the horizontal axis, Card loses the card chrome);
- ``List`` with template children (``{componentId, path}``) is **expanded**
  into one concrete subtree per data item, rewriting relative ``@path``
  bindings against each item's pointer;
- ``Image`` is dropped (no image component in the device catalog);
- ``Button``: an official ``child`` Text node becomes the ``text`` prop,
  and the event object is flattened to the event name via the caller's
  ``event_map`` — the device only accepts events declared in its catalog.

This module never executes payload content; it is a pure data transform
over JSON, and its output still goes through ``ui.validate_surface`` —
the security boundary is unchanged.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .ui import CATALOG_ID, MAX_COMPONENT_ID_CHARS, validate_surface

# 官方目录组件 → 设备 catalog 组件。List 单独处理（模板展开）；
# Image 无对应组件，丢弃并记录。
_COMPONENT_MAP = {
    "Text": "Text",
    "Column": "Column",
    "Row": "Column",
    "Card": "Column",
    "Button": "Button",
}

_BINDING_SEGMENT = r"[A-Za-z0-9_-]+"


class ConversionError(ValueError):
    """The official payload uses something the device catalog cannot express."""


@dataclass
class ConversionResult:
    """Converted inline surface plus the explicit degradation notes."""

    surface: dict[str, Any]
    notes: list[str] = field(default_factory=list)

    def validated(self) -> dict[str, Any]:
        """The surface after hub-side catalog adjudication (same as runtime)."""
        return validate_surface(self.surface)


def load_fixture(name: str) -> list[dict[str, Any]]:
    """Load a vendored official payload by file name (verbatim bytes)."""
    from importlib.resources import files

    text = (files(__package__) / "fixtures" / "a2ui" / name).read_text(
        encoding="utf-8")
    messages = json.loads(text)
    if not isinstance(messages, list) or not messages:
        raise ConversionError(f"fixture {name!r} is not a non-empty message list")
    return messages


def official_to_inline(
    messages: list[dict[str, Any]], *, event_map: dict[str, str],
) -> ConversionResult:
    """Convert official message sequences into the inline surface payload."""
    conv = _Converter(event_map)
    for index, message in enumerate(messages):
        conv.apply_message(index, message)
    surface = conv.build()
    return ConversionResult(surface=surface, notes=conv.notes)


class _Converter:
    def __init__(self, event_map: dict[str, str]) -> None:
        self._event_map = event_map
        self.notes: list[str] = []
        self._surface_id: str | None = None
        self._source_catalog: str | None = None
        # component id -> official node (raw)
        self._nodes: dict[str, dict[str, Any]] = {}
        self._model: dict[str, Any] = {}

    # -- message application --------------------------------------------------

    def apply_message(self, index: int, message: Any) -> None:
        if not isinstance(message, dict):
            raise ConversionError(f"message {index} must be an object")
        version = message.get("version")
        if version is not None and version != "1.0":
            raise ConversionError(
                f"message {index} targets A2UI {version!r}; only 1.0 is supported")
        kinds = [k for k in ("createSurface", "updateComponents", "updateDataModel")
                 if k in message]
        if len(kinds) != 1:
            raise ConversionError(
                f"message {index} must carry exactly one of createSurface/"
                "updateComponents/updateDataModel")
        kind = kinds[0]
        body = message[kind]
        if not isinstance(body, dict):
            raise ConversionError(f"message {index} {kind} must be an object")
        if kind == "createSurface":
            self._create_surface(index, body)
        elif kind == "updateComponents":
            self._update_components(index, body)
        else:
            self._update_data_model(index, body)

    def _create_surface(self, index: int, body: dict[str, Any]) -> None:
        surface_id = body.get("surfaceId")
        if not isinstance(surface_id, str) or not surface_id:
            raise ConversionError(f"message {index} createSurface has no surfaceId")
        self._surface_id = surface_id
        catalog = body.get("catalogId")
        if isinstance(catalog, str) and catalog != CATALOG_ID:
            self._source_catalog = catalog
            self.notes.append(f"source catalog: {catalog}")

    def _update_components(self, index: int, body: dict[str, Any]) -> None:
        components = body.get("components")
        if not isinstance(components, list) or not components:
            raise ConversionError(f"message {index} updateComponents has no components")
        for node in components:
            if not isinstance(node, dict):
                raise ConversionError(f"message {index} has a non-object component")
            node_id = node.get("id")
            component = node.get("component")
            if (not isinstance(node_id, str) or not node_id
                    or not isinstance(component, str) or not component):
                raise ConversionError(
                    f"message {index} component needs string id and component name")
            if node_id in self._nodes:
                raise ConversionError(f"component id {node_id!r} defined twice")
            self._nodes[node_id] = node

    def _update_data_model(self, index: int, body: dict[str, Any]) -> None:
        if "value" not in body:
            raise ConversionError(f"message {index} updateDataModel has no value")
        pointer = body.get("path", "/")
        if not isinstance(pointer, str) or not pointer.startswith("/"):
            raise ConversionError(f"message {index} updateDataModel path must be a JSON pointer")
        value = body["value"]
        if pointer == "/":
            if not isinstance(value, dict):
                raise ConversionError(f"message {index} root dataModel must be an object")
            self._model = value
            return
        parent = self._resolve_pointer(self._model, pointer.rsplit("/", 1)[0] or "/")
        token = pointer.rsplit("/", 1)[1]
        if isinstance(parent, dict):
            parent[token] = value
        elif isinstance(parent, list):
            try:
                parent[int(token)] = value
            except (ValueError, IndexError):
                raise ConversionError(
                    f"message {index} updateDataModel path {pointer!r} is out of range") from None
        else:
            raise ConversionError(
                f"message {index} updateDataModel path {pointer!r} does not resolve")

    # -- pointer / binding helpers --------------------------------------------

    @staticmethod
    def _resolve_pointer(document: Any, pointer: str) -> Any:
        if pointer in ("", "/"):
            return document
        current = document
        for token in pointer.lstrip("/").split("/"):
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

    @staticmethod
    def _pointer_to_dotted(pointer: str) -> str:
        """``/items/0/name`` → ``items.0.name`` (the inline binding dialect)."""
        segments = [t.replace("~1", "/").replace("~0", "~")
                    for t in pointer.lstrip("/").split("/") if t != ""]
        if not segments or any(not _is_binding_segment(s) for s in segments):
            raise ConversionError(
                f"binding pointer {pointer!r} has segments outside the device "
                "binding vocabulary ([A-Za-z0-9_-])")
        return ".".join(segments)

    def _convert_binding(self, official_path: Any, context: str | None) -> dict[str, str]:
        """``{"@path": "name"}`` → ``{"path": "$.dataModel.items.0.name"}``.

        Absolute paths (``/title``) root at the dataModel; relative paths
        are only meaningful inside a template instance and resolve against
        the item pointer.
        """
        if not isinstance(official_path, str) or not official_path:
            raise ConversionError("binding @path must be a non-empty string")
        if official_path.startswith("/"):
            pointer = official_path
        elif context is not None:
            pointer = context.rstrip("/") + "/" + official_path
        else:
            raise ConversionError(
                f"relative binding {official_path!r} outside a template has no data scope")
        if self._resolve_pointer(self._model, pointer) is None:
            raise ConversionError(
                f"binding {official_path!r} (→ {pointer!r}) does not resolve in dataModel")
        return {"path": "$.dataModel." + self._pointer_to_dotted(pointer)}

    # -- structural build ------------------------------------------------------

    def _template_lists(self) -> dict[str, dict[str, Any]]:
        """Nodes whose children select a template (``{componentId, path}``)."""
        lists: dict[str, dict[str, Any]] = {}
        for node_id, node in self._nodes.items():
            children = node.get("children")
            if isinstance(children, dict):
                if node.get("component") != "List":
                    raise ConversionError(
                        f"component {node_id!r} uses template children but is not a List")
                template_id = children.get("componentId")
                path = children.get("path")
                if (not isinstance(template_id, str) or template_id not in self._nodes
                        or not isinstance(path, str) or not path.startswith("/")):
                    raise ConversionError(
                        f"List {node_id!r} template children need componentId and a /path")
                lists[node_id] = {"template": template_id, "path": path}
        return lists

    def _closure(self, root_id: str) -> list[str]:
        """Nodes reachable from ``root_id`` via concrete child/children refs."""
        seen: list[str] = []
        visiting: set[str] = set()

        def visit(node_id: str) -> None:
            if node_id in visiting:
                raise ConversionError(f"component cycle at {node_id!r}")
            if node_id in seen:
                return
            visiting.add(node_id)
            seen.append(node_id)
            node = self._nodes[node_id]
            child = node.get("child")
            children = node.get("children")
            refs = []
            if isinstance(child, str):
                refs.append(child)
            if isinstance(children, list):
                refs.extend(r for r in children if isinstance(r, str))
            for ref in refs:
                if ref not in self._nodes:
                    raise ConversionError(
                        f"component {node_id!r} references missing component {ref!r}")
                visit(ref)
            visiting.discard(node_id)

        visit(root_id)
        return seen

    def build(self) -> dict[str, Any]:
        if self._surface_id is None:
            raise ConversionError("payload has no createSurface message")
        if not self._nodes:
            raise ConversionError("payload has no updateComponents message")
        lists = self._template_lists()
        referenced: set[str] = set()
        for node in self._nodes.values():
            child = node.get("child")
            children = node.get("children")
            if isinstance(child, str):
                referenced.add(child)
            if isinstance(children, list):
                referenced.update(r for r in children if isinstance(r, str))
            for spec in lists.values():
                referenced.add(spec["template"])
        roots = [node_id for node_id in self._nodes if node_id not in referenced]
        if len(roots) != 1:
            raise ConversionError(
                f"payload must have exactly one root component, found {len(roots)}")

        emitted: dict[str, dict[str, Any]] = {}
        components: list[dict[str, Any]] = []

        def register(entry: dict[str, Any]) -> str:
            if entry["id"] in emitted:
                raise ConversionError(f"component id {entry['id']!r} generated twice")
            emitted[entry["id"]] = entry
            components.append(entry)
            return entry["id"]

        def emit(node_id: str, context: str | None, rename: dict[str, str] | None) -> str:
            """Emit one official node as a catalog entry; returns the new id."""
            node = self._nodes[node_id]
            new_id = node_id if rename is None else rename[node_id]
            if len(new_id) > MAX_COMPONENT_ID_CHARS:
                raise ConversionError(f"component id {new_id!r} exceeds 64 chars")
            component = node["component"]

            if component == "List":
                return self._emit_list(node_id, node, context, rename,
                                       register, emit)
            if component == "Image":
                self.notes.append(f"Image dropped: {node_id}")
                return ""
            entry: dict[str, Any] = {"id": new_id, "component": {}}
            target = _COMPONENT_MAP.get(component)
            if target is None:
                raise ConversionError(
                    f"component type {component!r} is not convertible to the "
                    "device catalog (xuanji/display@1)")
            if target != component:
                self.notes.append(f"{component} → {target}: {node_id}")
            entry["component"]["type"] = target

            text = node.get("text")
            if text is not None:
                entry["component"]["text"] = self._convert_text(text, context)
            dropped = [k for k in node
                       if k not in {"id", "component", "text", "child",
                                    "children", "action"}]
            if dropped:
                self.notes.append(
                    f"{component} props dropped ({', '.join(sorted(dropped))}): {node_id}")

            child = node.get("child")
            children = node.get("children")
            if component == "Button":
                self._emit_button_body(entry, node_id, node, context, rename,
                                       register, emit)
            else:
                if child is not None and children is not None:
                    raise ConversionError(
                        f"component {node_id!r} uses both child and children")
                refs = []
                if isinstance(child, str):
                    refs.append(child)
                if isinstance(children, list):
                    refs.extend(children)
                mapped = []
                for ref in refs:
                    emitted_id = emit(ref, context, rename)
                    if emitted_id:  # dropped Image leaves no child behind
                        mapped.append(emitted_id)
                if len(mapped) == 1 and child is not None:
                    entry["component"]["child"] = mapped[0]
                elif mapped:
                    entry["component"]["children"] = mapped
            register(entry)
            return new_id

        root_id = roots[0]
        emit(root_id, None, None)
        if not components:
            raise ConversionError("conversion produced no components")
        roots_out = [entry for entry in components
                     if not any(entry["id"] in (e["component"].get("child"),
                                                *(e["component"].get("children") or []))
                                for e in components)]
        if len(roots_out) != 1:
            raise ConversionError(
                f"converted surface must have exactly one root, found {len(roots_out)}")
        return {
            "surfaceId": self._surface_id,
            "catalogId": CATALOG_ID,
            "components": components,
            "dataModel": self._model,
        }

    def _convert_text(self, text: Any, context: str | None) -> Any:
        if isinstance(text, str):
            return text
        if isinstance(text, dict) and set(text) == {"@path"}:
            return self._convert_binding(text["@path"], context)
        raise ConversionError(
            f"text must be a literal string or an @path binding, got {type(text).__name__}")

    def _emit_button_body(self, entry: dict[str, Any], node_id: str,
                          node: dict[str, Any], context: str | None,
                          rename: dict[str, str] | None, register, emit) -> None:
        """Button: official child-Text becomes text; event object flattens."""
        action = node.get("action")
        if action is not None:
            if not isinstance(action, dict) or not isinstance(action.get("event"), dict):
                raise ConversionError(f"Button {node_id!r} action must be an event object")
            event = action["event"]
            name = event.get("name")
            if not isinstance(name, str):
                raise ConversionError(f"Button {node_id!r} event has no name")
            mapped = self._event_map.get(name)
            if mapped is None:
                raise ConversionError(
                    f"event {name!r} is not covered by event_map; the device only "
                    "accepts events declared in its catalog")
            if isinstance(event.get("context"), dict):
                self.notes.append(
                    f"Button event context dropped ({name}): {node_id}")
            entry["component"]["action"] = mapped
        child = node.get("child")
        children = node.get("children")
        if child is None and children is None:
            return
        if child is not None and children is not None:
            raise ConversionError(f"Button {node_id!r} uses both child and children")
        if "text" not in entry["component"]:
            refs = [child] if isinstance(child, str) else (children or [])
            texts = []
            for ref in refs:
                node_ref = self._nodes.get(ref)
                if (node_ref is not None and node_ref.get("component") == "Text"
                        and "text" in node_ref):
                    texts.append(self._convert_text(node_ref["text"], context))
            if len(texts) == 1:
                entry["component"]["text"] = texts[0]
        if isinstance(child, str):
            emitted_id = emit(child, context, rename)
            if emitted_id:
                entry["component"]["child"] = emitted_id
        elif isinstance(children, list):
            mapped = [emit(ref, context, rename) for ref in children]
            mapped = [m for m in mapped if m]
            if mapped:
                entry["component"]["children"] = mapped

    def _emit_list(self, node_id: str, node: dict[str, Any], context: str | None,
                   rename: dict[str, str] | None, register, emit) -> str:
        """Expand a template List into one concrete subtree per data item."""
        spec = self._template_lists()[node_id]
        if "direction" in node:
            self.notes.append(f"List direction dropped: {node_id}")
        items = self._resolve_pointer(self._model, spec["path"])
        if not isinstance(items, list):
            raise ConversionError(
                f"List {node_id!r} template path {spec['path']!r} does not resolve "
                "to a list in dataModel")
        template_id = spec["template"]
        closure = self._closure(template_id)
        instance_ids: list[str] = []
        for index in range(len(items)):
            item_pointer = spec["path"].rstrip("/") + f"/{index}"
            rename_map: dict[str, str] = {}
            for original in closure:
                new_id = f"{node_id}-{original}-{index}"
                if new_id in self._nodes:
                    raise ConversionError(
                        f"expanded id {new_id!r} collides with a payload component")
                rename_map[original] = new_id
            instance_ids.append(emit(template_id, item_pointer, rename_map))
        entry = {
            "id": node_id if rename is None else rename[node_id],
            "component": {"type": "Column"},
        }
        self.notes.append(
            f"List expanded to {len(items)} item(s): {node_id}")
        register(entry)
        entry["component"]["children"] = instance_ids
        return entry["id"]


def _is_binding_segment(segment: str) -> bool:
    return re.fullmatch(_BINDING_SEGMENT, segment) is not None
