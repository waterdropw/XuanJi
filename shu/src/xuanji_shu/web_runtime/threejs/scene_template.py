"""受信三维场景模板：数据型 scene_spec → 锁定 Three.js 页面。

这是 G2 生产路径的模板运行时。模型只生成 **数据**（部件、面板、时间线、
风格、爆炸参数），渲染/拾取/联动/爆炸/诊断由本模板代码保证；模板与 spec
一起打进页面制品，设备执行的是受信代码 + 数据，而不是任意模型 HTML。

页面契约（与手写参考页一致，另加机器可读标记）：

* ``?style=console|schematic``  视觉风格（覆盖 spec.style）；
* ``?sel=<part-id>``            预选部件；
* ``?explode=1``                初始爆炸（覆盖 spec.initiallyExploded）；
* ``?debug=1``                  状态栏回显最近指针/按键事件；
* console 标记：``XUANJI_PAGE_READY``、``XUANJI_PICK:<id>``、
  ``XUANJI_PANEL:<id>``、``XUANJI_PART:<id>:<x>,<y>``、
  ``XUANJI_EXPLODE:0|1``、
  ``XUANJI_CONTROL:explode:<x>,<y>,<w>,<h>``（iframe 视口坐标）。

模板注册表 ``TEMPLATES`` 是场景模板的扩展点：同一运行时接口
（spec schema + 校验 + 页面构建 + 标记）可以在不改 shu core 的前提下接入。
"""

from __future__ import annotations

import copy
import json
import math
import re
from importlib.resources import files
from pathlib import Path
from typing import Any

from .. import a2ui


def _load_json(name: str) -> Any:
    """Load one data asset shipped next to this module."""
    resource = files(__package__) / name
    try:
        return json.loads(resource.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise RuntimeError(f"scene template asset unreadable: {name}") from exc


def _load_manifest() -> dict[str, Any]:
    """Template identity, schema/example files and logical engine declaration.

    The manifest never carries an import URL: the engine import specifier is
    resolved at runtime from the published artifact reference.
    """
    manifest = _load_json("template.json")
    if not isinstance(manifest, dict):
        raise RuntimeError("scene template manifest must be an object")
    name = manifest.get("name")
    version = manifest.get("version")
    if not isinstance(name, str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9-]{0,63}", name):
        raise RuntimeError("scene template manifest has an invalid name")
    if type(version) is not int or version < 1:
        raise RuntimeError("scene template manifest has an invalid version")
    for key in ("schema", "default_spec"):
        filename = manifest.get(key)
        if (not isinstance(filename, str) or not filename
                or filename != Path(filename).name):
            raise RuntimeError(f"scene template manifest has an invalid {key}")
    examples = manifest.get("examples", {})
    if not isinstance(examples, dict):
        raise RuntimeError("scene template manifest examples must be an object")
    for example_id, filename in examples.items():
        if (not isinstance(example_id, str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", example_id)):
            raise RuntimeError(
                "scene template manifest has an invalid example id")
        if (not isinstance(filename, str) or not filename
                or Path(filename).is_absolute() or ".." in Path(filename).parts):
            raise RuntimeError(
                f"scene template manifest has an invalid example path: {example_id}")
    engine = manifest.get("engine")
    if (not isinstance(engine, dict)
            or not isinstance(engine.get("id"), str)
            or not isinstance(engine.get("artifact_id"), str)
            or not isinstance(engine.get("revision"), str)
            or not isinstance(engine.get("required_features"), list)):
        raise RuntimeError(
            "scene template manifest has an invalid engine declaration")
    return manifest


_MANIFEST = _load_manifest()
TEMPLATE_NAME = _MANIFEST["name"]
TEMPLATE_VERSION = _MANIFEST["version"]
TEMPLATE_ENGINE = _MANIFEST["engine"]
SPEC_SCHEMA = _load_json(_MANIFEST["schema"])
DEFAULT_SPEC = _load_json(_MANIFEST["default_spec"])
_EXAMPLES = _MANIFEST.get("examples", {})
if not isinstance(SPEC_SCHEMA, dict) or not isinstance(DEFAULT_SPEC, dict):
    raise RuntimeError("scene template assets must be JSON objects")
MAX_SPEC_BYTES = 256 * 1024
MAX_PAGE_BYTES = 512 * 1024
# 编译后的 wire 批次上限：与枢/壳的 page.a2ui 载荷上限同值（内嵌首屏
# 批次与运行期推送同纪律）。
MAX_WIRE_BYTES = 131072


def example_names() -> list[str]:
    """Scene examples shipped with this template, sorted by name."""
    return sorted(_EXAMPLES)


def load_example(name: str) -> dict[str, Any]:
    """Load one reference scene example as an independent copy.

    Examples are data assets for offline/lab rendering and prompt A/B; they
    are not automatically injected into the generation envelope.
    """
    try:
        filename = _EXAMPLES[name]
    except KeyError:
        raise ValueError("unknown scene example") from None
    data = _load_json(filename)
    if not isinstance(data, dict):
        raise RuntimeError(f"scene example is not an object: {name}")
    return copy.deepcopy(data)

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_PART_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# 数据绑定（Slice C 协议统一路线）：``<feed>.<field>``，feed 本身是
# ``<ns>.<name>`` 两段（与页面实时数据链路的 feed 命名一致），整体三段点分
# 小写词法。绑定只是 dataModel 键路径的声明，不含代码/URL 语义；本地校验
# 仍是安全边界。``value``/``status`` 在有绑定时保留为首帧回退值。
_BINDING_RE = re.compile(
    r"^[a-z0-9][a-z0-9-]{0,31}\.[a-z0-9][a-z0-9-]{0,31}"
    r"\.[a-z0-9][a-z0-9-]{0,31}$")
MAX_FEEDS = 8
_GEOMETRY_TYPES = (
    "box", "cylinder", "cone", "sphere", "icosahedron", "torus", "tube",
)


# ---------------------------------------------------------------------------
# spec schema（注入生成 envelope，供模型约束；本地校验才是安全边界）
# ---------------------------------------------------------------------------

# spec schema 是纯数据资产（scene_spec.schema.json），随模板 manifest 加载；
# 它只用于约束生成 envelope，本地 validate_scene_spec 才是安全边界。


# ---------------------------------------------------------------------------
# 校验（严格、拒绝未知字段：spec 只允许数据）
# ---------------------------------------------------------------------------

def _fail(message: str) -> None:
    raise ValueError(message)


def _check_keys(value: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        _fail(f"{where}: unknown field(s) {sorted(unknown)}")


def _check_str(value: Any, where: str, max_len: int, required: bool = True) -> str | None:
    if value is None:
        if required:
            _fail(f"{where} must be a string")
        return None
    if not isinstance(value, str):
        _fail(f"{where} must be a string")
    if len(value) > max_len:
        _fail(f"{where} exceeds {max_len} characters")
    if any(ord(char) < 32 for char in value):
        _fail(f"{where} contains control characters")
    return value


def _check_num(value: Any, where: str, low: float, high: float,
               integer: bool = False) -> int | float:
    if type(value) not in (int, float) or not math.isfinite(value):
        _fail(f"{where} must be a finite number")
    if integer and type(value) is not int:
        _fail(f"{where} must be an integer")
    if value < low or value > high:
        _fail(f"{where} must be within [{low}, {high}]")
    return value


def _check_vec3(value: Any, where: str, low: float, high: float) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        _fail(f"{where} must be an array of 3 numbers")
    return [float(_check_num(item, f"{where}[{index}]", low, high))
            for index, item in enumerate(value)]


def _check_binding(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _BINDING_RE.fullmatch(value):
        _fail(f"{where} must be '<feed>.<field>' (e.g. energy.core.output)")
    return value


def _check_hex(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        _fail(f"{where} must be a #RRGGBB color")
    return value.lower()


def _validate_geometry(geom: Any, where: str) -> dict[str, Any]:
    if not isinstance(geom, dict):
        _fail(f"{where} must be an object")
    kind = geom.get("type")
    if kind not in _GEOMETRY_TYPES:
        _fail(f"{where}.type must be one of {list(_GEOMETRY_TYPES)}")
    allowed = {"type"}
    out: dict[str, Any] = {"type": kind}
    if kind == "box":
        allowed |= {"width", "height", "depth"}
        for key in ("width", "height", "depth"):
            out[key] = _check_num(geom.get(key), f"{where}.{key}", 0, 50)
    elif kind == "cylinder":
        allowed |= {"radiusTop", "radiusBottom", "height", "radialSegments"}
        for key in ("radiusTop", "radiusBottom", "height"):
            out[key] = _check_num(geom.get(key), f"{where}.{key}", 0, 50)
        out["radialSegments"] = _check_num(
            geom.get("radialSegments", 32), f"{where}.radialSegments", 3, 256, True)
    elif kind == "cone":
        allowed |= {"radius", "height", "radialSegments"}
        out["radius"] = _check_num(geom.get("radius"), f"{where}.radius", 0, 50)
        out["height"] = _check_num(geom.get("height"), f"{where}.height", 0, 50)
        out["radialSegments"] = _check_num(
            geom.get("radialSegments", 32), f"{where}.radialSegments", 3, 256, True)
    elif kind == "sphere":
        allowed |= {"radius", "widthSegments", "heightSegments"}
        out["radius"] = _check_num(geom.get("radius"), f"{where}.radius", 0, 50)
        out["widthSegments"] = _check_num(
            geom.get("widthSegments", 24), f"{where}.widthSegments", 3, 256, True)
        out["heightSegments"] = _check_num(
            geom.get("heightSegments", 16), f"{where}.heightSegments", 2, 256, True)
    elif kind == "icosahedron":
        allowed |= {"radius", "detail"}
        out["radius"] = _check_num(geom.get("radius"), f"{where}.radius", 0, 50)
        out["detail"] = _check_num(
            geom.get("detail", 1), f"{where}.detail", 0, 4, True)
    elif kind == "torus":
        allowed |= {"radius", "tube", "radialSegments", "tubularSegments"}
        out["radius"] = _check_num(geom.get("radius"), f"{where}.radius", 0, 50)
        out["tube"] = _check_num(geom.get("tube", 0.01), f"{where}.tube", 0.001, 2)
        out["radialSegments"] = _check_num(
            geom.get("radialSegments", 8), f"{where}.radialSegments", 3, 256, True)
        out["tubularSegments"] = _check_num(
            geom.get("tubularSegments", 96), f"{where}.tubularSegments", 3, 512, True)
    else:  # tube
        allowed |= {"points", "radius", "segments", "tubularSegments",
                    "radialSegments"}
        points = geom.get("points")
        if not isinstance(points, list) or not 2 <= len(points) <= 16:
            _fail(f"{where}.points must hold 2-16 points")
        out["points"] = [_check_vec3(item, f"{where}.points[{index}]", -50, 50)
                         for index, item in enumerate(points)]
        out["radius"] = _check_num(geom.get("radius"), f"{where}.radius", 0, 50)
        # Three.js TubeGeometry 使用 tubularSegments；接受它与 segments 两种
        # 写法（模型常按引擎 API 命名），统一归一化为 segments。
        segments = geom.get("segments", geom.get("tubularSegments", 40))
        out["segments"] = _check_num(
            segments, f"{where}.segments", 1, 512, True)
        out["radialSegments"] = _check_num(
            geom.get("radialSegments", 8), f"{where}.radialSegments", 3, 256, True)
    _check_keys(geom, allowed, where)
    return out


def _validate_parts(parts: Any) -> list[dict[str, Any]]:
    if not isinstance(parts, list) or not 1 <= len(parts) <= 48:
        _fail("parts must be an array of 1-48 items")
    allowed = {
        "id", "label", "geometry", "position", "rotation", "color",
        "emissive", "emissiveIntensity", "metalness", "roughness",
        "opacity", "wireframe", "unlit", "additive", "fixed", "explode",
        "labelOffset",
    }
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for index, item in enumerate(parts):
        where = f"parts[{index}]"
        if not isinstance(item, dict):
            _fail(f"{where} must be an object")
        _check_keys(item, allowed, where)
        part_id = item.get("id")
        if not isinstance(part_id, str) or not _PART_ID.fullmatch(part_id):
            _fail(f"{where}.id must match ^[a-z0-9][a-z0-9-]{{0,31}}$")
        if part_id in seen:
            _fail(f"{where}.id duplicates {part_id!r}")
        seen.add(part_id)
        part: dict[str, Any] = {
            "id": part_id,
            "label": _check_str(item.get("label"), f"{where}.label", 40),
            "geometry": _validate_geometry(item.get("geometry"),
                                           f"{where}.geometry"),
            "position": _check_vec3(item.get("position"),
                                    f"{where}.position", -100, 100),
            "color": _check_hex(item.get("color"), f"{where}.color"),
        }
        if item.get("rotation") is not None:
            part["rotation"] = _check_vec3(item["rotation"],
                                           f"{where}.rotation", -7, 7)
        if item.get("emissive") is not None:
            part["emissive"] = _check_hex(item["emissive"],
                                          f"{where}.emissive")
        for key, low, high in (
            ("emissiveIntensity", 0, 10), ("metalness", 0, 1),
            ("roughness", 0, 1), ("opacity", 0, 1),
        ):
            if item.get(key) is not None:
                part[key] = _check_num(item[key], f"{where}.{key}", low, high)
        for key in ("wireframe", "unlit", "additive", "fixed"):
            if item.get(key) is not None:
                if not isinstance(item[key], bool):
                    _fail(f"{where}.{key} must be a boolean")
                part[key] = item[key]
        if item.get("explode") is not None:
            part["explode"] = _check_vec3(item["explode"],
                                          f"{where}.explode", -20, 20)
        if item.get("labelOffset") is not None:
            offset = item["labelOffset"]
            if isinstance(offset, list):
                part["labelOffset"] = _check_vec3(offset, f"{where}.labelOffset",
                                                  -10, 10)
            else:
                part["labelOffset"] = _check_num(
                    offset, f"{where}.labelOffset", 0, 5)
        out.append(part)
    return out


def _validate_panels(panels: Any, part_ids: set[str]) -> dict[str, Any]:
    if not isinstance(panels, dict):
        _fail("panels must be an object")
    _check_keys(panels, {"parts", "timeline"}, "panels")
    raw_parts = panels.get("parts")
    if not isinstance(raw_parts, dict):
        _fail("panels.parts must be an object")
    out_parts: dict[str, Any] = {}
    for part_id, panel in raw_parts.items():
        where = f"panels.parts[{part_id!r}]"
        if part_id not in part_ids:
            _fail(f"{where} does not match any part id")
        if not isinstance(panel, dict):
            _fail(f"{where} must be an object")
        _check_keys(panel, {"status", "metrics", "telemetrySeed",
                            "statusSource"}, where)
        status = _check_str(panel.get("status"), f"{where}.status", 60)
        status_source = None
        if panel.get("statusSource") is not None:
            status_source = _check_binding(panel["statusSource"],
                                           f"{where}.statusSource")
        metrics = panel.get("metrics")
        if not isinstance(metrics, list) or len(metrics) > 6:
            _fail(f"{where}.metrics must be an array of at most 6 items")
        clean_metrics = []
        for index, metric in enumerate(metrics):
            mwhere = f"{where}.metrics[{index}]"
            if not isinstance(metric, dict):
                _fail(f"{mwhere} must be an object")
            _check_keys(metric, {"label", "value", "unit", "source"}, mwhere)
            entry = {
                "label": _check_str(metric.get("label"),
                                    f"{mwhere}.label", 20),
                "value": _check_num(metric.get("value"),
                                    f"{mwhere}.value", -1e9, 1e9),
                "unit": _check_str(metric.get("unit"), f"{mwhere}.unit", 10),
            }
            if metric.get("source") is not None:
                entry["source"] = _check_binding(metric["source"],
                                                 f"{mwhere}.source")
            clean_metrics.append(entry)
        clean = {"status": status, "metrics": clean_metrics}
        if status_source is not None:
            clean["statusSource"] = status_source
        if panel.get("telemetrySeed") is not None:
            clean["telemetrySeed"] = _check_num(
                panel["telemetrySeed"], f"{where}.telemetrySeed", 0, 1e9, True)
        out_parts[part_id] = clean
    timeline_out = []
    timeline = panels.get("timeline", [])
    if not isinstance(timeline, list) or len(timeline) > 12:
        _fail("panels.timeline must be an array of at most 12 items")
    for index, event in enumerate(timeline):
        where = f"panels.timeline[{index}]"
        if not isinstance(event, dict):
            _fail(f"{where} must be an object")
        _check_keys(event, {"tag", "text"}, where)
        timeline_out.append({
            "tag": _check_str(event.get("tag"), f"{where}.tag", 12),
            "text": _check_str(event.get("text"), f"{where}.text", 60),
        })
    return {"parts": out_parts, "timeline": timeline_out}


def _validate_decorations(decorations: Any) -> dict[str, Any]:
    if decorations is None:
        return {}
    if not isinstance(decorations, dict):
        _fail("decorations must be an object")
    _check_keys(decorations, {"grid", "particles", "groundRings", "shell"},
                "decorations")
    out: dict[str, Any] = {}
    if decorations.get("grid") is not None:
        if not isinstance(decorations["grid"], bool):
            _fail("decorations.grid must be a boolean")
        out["grid"] = decorations["grid"]
    particles = decorations.get("particles")
    if particles is not None:
        if not isinstance(particles, dict):
            _fail("decorations.particles must be an object")
        _check_keys(particles, {"count", "color"}, "decorations.particles")
        out["particles"] = {
            "count": _check_num(particles.get("count"),
                                "decorations.particles.count", 0, 2000, True),
            "color": _check_hex(particles.get("color"),
                                "decorations.particles.color"),
        }
    rings = decorations.get("groundRings")
    if rings is not None:
        if not isinstance(rings, list) or len(rings) > 8:
            _fail("decorations.groundRings must hold at most 8 items")
        clean_rings = []
        for index, ring in enumerate(rings):
            where = f"decorations.groundRings[{index}]"
            if not isinstance(ring, dict):
                _fail(f"{where} must be an object")
            _check_keys(ring, {"radius", "tube", "color", "opacity"}, where)
            clean = {"radius": _check_num(ring.get("radius"),
                                          f"{where}.radius", 0.1, 50)}
            if ring.get("tube") is not None:
                clean["tube"] = _check_num(ring["tube"], f"{where}.tube", 0, 2)
            if ring.get("color") is not None:
                clean["color"] = _check_hex(ring["color"], f"{where}.color")
            if ring.get("opacity") is not None:
                clean["opacity"] = _check_num(ring["opacity"],
                                              f"{where}.opacity", 0, 1)
            clean_rings.append(clean)
        out["groundRings"] = clean_rings
    shell = decorations.get("shell")
    if shell is not None:
        if not isinstance(shell, dict):
            _fail("decorations.shell must be an object")
        _check_keys(shell, {"radius", "color", "opacity", "y"},
                    "decorations.shell")
        clean_shell = {"radius": _check_num(shell.get("radius"),
                                            "decorations.shell.radius", 0.1, 20)}
        if shell.get("color") is not None:
            clean_shell["color"] = _check_hex(shell["color"],
                                              "decorations.shell.color")
        if shell.get("opacity") is not None:
            clean_shell["opacity"] = _check_num(shell["opacity"],
                                                "decorations.shell.opacity", 0, 1)
        if shell.get("y") is not None:
            clean_shell["y"] = _check_num(shell["y"],
                                          "decorations.shell.y", -50, 100)
        out["shell"] = clean_shell
    return out


def scene_spec_feeds(spec: dict[str, Any]) -> list[str]:
    """Spec 引用的唯一 feed 列表（绑定去掉末段 field），字典序。"""
    feeds: set[str] = set()
    panels = spec.get("panels") if isinstance(spec, dict) else None
    parts = panels.get("parts") if isinstance(panels, dict) else None
    if not isinstance(parts, dict):
        return []
    for panel in parts.values():
        if not isinstance(panel, dict):
            continue
        source = panel.get("statusSource")
        if isinstance(source, str):
            feeds.add(source.rsplit(".", 1)[0])
        metrics = panel.get("metrics")
        if isinstance(metrics, list):
            for metric in metrics:
                if isinstance(metric, dict):
                    source = metric.get("source")
                    if isinstance(source, str):
                        feeds.add(source.rsplit(".", 1)[0])
    return sorted(feeds)


def validate_scene_spec(spec: Any) -> dict[str, Any]:
    """Return a normalized, data-only spec or raise ``ValueError``."""
    if not isinstance(spec, dict):
        _fail("scene spec must be an object")
    _check_keys(spec, {"title", "style", "selected", "initiallyExploded",
                       "parts", "panels", "explode", "decorations"},
                "scene spec")
    title = _check_str(spec.get("title"), "title", 80)
    style = spec.get("style")
    if style not in ("console", "schematic"):
        _fail("style must be console or schematic")
    parts = _validate_parts(spec.get("parts"))
    part_ids = {part["id"] for part in parts}
    selected = spec.get("selected")
    if selected is not None:
        if not isinstance(selected, str) or selected not in part_ids:
            _fail("selected must reference an existing part id")
    initially_exploded = spec.get("initiallyExploded", False)
    if not isinstance(initially_exploded, bool):
        _fail("initiallyExploded must be a boolean")
    panels = _validate_panels(spec.get("panels"), part_ids)
    explode = spec.get("explode")
    factor = 1.35
    if explode is not None:
        if not isinstance(explode, dict):
            _fail("explode must be an object")
        _check_keys(explode, {"factor"}, "explode")
        factor = _check_num(explode.get("factor", 1.35),
                            "explode.factor", 0, 5)
    clean = {
        "title": title,
        "style": style,
        "selected": selected or parts[0]["id"],
        "initiallyExploded": initially_exploded,
        "parts": parts,
        "panels": panels,
        "explode": {"factor": float(factor)},
        "decorations": _validate_decorations(spec.get("decorations")),
    }
    feeds = scene_spec_feeds(clean)
    if len(feeds) > MAX_FEEDS:
        _fail(f"scene spec references {len(feeds)} feeds; max is {MAX_FEEDS}")
    encoded = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_SPEC_BYTES:
        _fail(f"scene spec exceeds {MAX_SPEC_BYTES} bytes")
    return clean


# ---------------------------------------------------------------------------
# 默认场景（与手写参考页一致）
# ---------------------------------------------------------------------------

# 默认参考场景是纯数据资产（default_spec.json），随模板 manifest 加载。


def template_envelope() -> dict[str, Any]:
    """生成 envelope 里的模板引用（schema 只随页面请求下发，不占常规请求）。

    ``example_spec`` 是参考场景：模型可以据此贴近既有工作台的部件结构、
    标签、相对位置与配色，同时仍按用户请求生成数据。
    """
    return {
        "name": TEMPLATE_NAME,
        "version": TEMPLATE_VERSION,
        "spec_schema": SPEC_SCHEMA,
        "example_spec": copy.deepcopy(DEFAULT_SPEC),
    }


# ---------------------------------------------------------------------------
# 页面构建
# ---------------------------------------------------------------------------

def _safe_engine_import(engine_import: str) -> str:
    if not isinstance(engine_import, str) or not engine_import:
        raise ValueError("engine import must be a non-empty string")
    # Never allow quote/whitespace/control characters: the value is embedded
    # in a JS import() literal, so it must not be able to break out.
    if re.fullmatch(r"https?://[^\s'\"<>\\]+", engine_import):
        return engine_import
    if re.fullmatch(r"\.\./[A-Za-z0-9._/-]+", engine_import):
        return engine_import
    if re.fullmatch(r"/[A-Za-z0-9._/-]+", engine_import):
        return engine_import
    raise ValueError("engine import must be an http(s) or artifact-relative URL")


def _json_for_script(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return (payload.replace("<", "\\u003c")
            .replace(" ", "\\u2028")
            .replace(" ", "\\u2029"))


def scene_wire_messages(spec: Any | None = None) -> list[dict[str, Any]]:
    """编译 scene_spec → A2UI v1.0 wire 消息批次（Slice C 枢侧编译器）。

    协议统一路线：不引入新消息族。场景静态结构编译为官方
    ``createSurface`` + ``updateComponents``（SceneMeta3D/Part3D/Panel3D
    惰性组件），页面侧官方 MessageProcessor 按 host catalog schema 严格
    校验后，由 three.js 同步层查受信绑定表投影。动态状态（feed 值）不进
    本批次——运行期经 ``page.a2ui`` 的 ``updateDataModel`` 增量下发，
    首帧回退值（metrics.value/status）随 Panel3D props 内嵌。

    组件树节点 id 必须是 UAX #31 标识符（官方校验拒绝连字符），而 spec
    部件 id 允许连字符——节点 id 用序号合成（``part0``/``panel0``…），
    部件身份以 ``Part3D.partId`` / ``Panel3D.partId`` props 承载，页面
    同步层只认 props。
    """
    normalized = validate_scene_spec(DEFAULT_SPEC if spec is None else spec)
    meta: dict[str, Any] = {
        "id": "meta",
        "component": "SceneMeta3D",
        "title": normalized["title"],
        "style": normalized["style"],
        "selected": normalized["selected"],
        "initiallyExploded": normalized["initiallyExploded"],
        "explodeFactor": normalized["explode"]["factor"],
    }
    timeline = normalized["panels"]["timeline"]
    if timeline:
        meta["timeline"] = timeline
    if normalized["decorations"]:
        meta["decorations"] = normalized["decorations"]
    components: list[dict[str, Any]] = [meta]
    children = ["meta"]
    for index, part in enumerate(normalized["parts"]):
        node = f"part{index}"
        children.append(node)
        components.append({"id": node, "component": "Part3D",
                           "partId": part["id"],
                           **{key: value for key, value in part.items()
                              if key != "id"}})
    for index, (part_id, panel) in enumerate(
            sorted(normalized["panels"]["parts"].items())):
        node = f"panel{index}"
        children.append(node)
        components.append({"id": node, "component": "Panel3D",
                           "partId": part_id, **panel})
    components.insert(0, {"id": "root", "component": "Column",
                          "children": children})
    messages = [
        {"version": a2ui.PROTOCOL_VERSION,
         "createSurface": {"surfaceId": "main",
                           "catalogId": a2ui.CATALOG_ID}},
        {"version": a2ui.PROTOCOL_VERSION,
         "updateComponents": {"surfaceId": "main",
                              "components": components}},
    ]
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_WIRE_BYTES:
        _fail(f"compiled scene wire exceeds {MAX_WIRE_BYTES} bytes")
    return messages


def build_scene_page_html(engine_import: str, renderer_import: str,
                          spec: Any | None = None) -> str:
    """构建受信 3D 页面制品（协议统一：场景结构以内嵌编译 wire 为唯一源）。

    ``spec`` 经完整校验后由 :func:`scene_wire_messages` 编译为官方 A2UI
    wire 消息批次嵌入页面——页面不再消费 scene_spec，唯一数据源是 wire
    批次（官方 MessageProcessor 按 host catalog schema 校验后投影）。
    运行期状态增量经 ``page.a2ui`` 下行走同一投影路径。``renderer_import``
    是 A2UI 渲染器制品（``a2ui-renderer``）的版本 URL，与引擎制品同模式。
    """
    engine = _safe_engine_import(engine_import)
    renderer = _safe_engine_import(renderer_import)
    wire = scene_wire_messages(spec)
    html = (_PAGE
            .replace("__TEMPLATE_META__",
                     f"{TEMPLATE_NAME}:{TEMPLATE_VERSION}")
            .replace("__ENGINE_URL__", engine)
            .replace("__RENDERER_URL__", renderer)
            .replace("__SCENE_WIRE__", _json_for_script(wire)))
    if len(html.encode("utf-8")) > MAX_PAGE_BYTES:
        raise ValueError(f"scene page exceeds {MAX_PAGE_BYTES} bytes")
    return html


TEMPLATES = {
    TEMPLATE_NAME: {
        "version": TEMPLATE_VERSION,
        "schema": SPEC_SCHEMA,
        "default_spec": DEFAULT_SPEC,
        "examples": tuple(_EXAMPLES),
        "engine": TEMPLATE_ENGINE,
        "validate": validate_scene_spec,
        "build": build_scene_page_html,
    },
}


_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>璇玑 · 三维分析工作台</title>
<!-- xuanji-scene-template:__TEMPLATE_META__ -->
<style>
  :root {
    --a: #4ef0ff; --b: #ffb066; --c: #8f7bff;
    --bg: #04080f; --ink: #d7f4ff; --dim: rgba(170,225,245,.62);
    --panel: rgba(6,18,28,.78); --line: rgba(78,240,255,.45);
  }
  body[data-style="schematic"] {
    --a: #ffb454; --b: #8fd6ff; --c: #ff6d5a;
    --bg: #0a0d12; --ink: #ffe8c4; --dim: rgba(235,205,160,.62);
    --panel: rgba(16,12,8,.82); --line: rgba(255,180,84,.5);
  }
  html, body { margin: 0; height: 100%; background: var(--bg); color: var(--ink);
    overflow: hidden; touch-action: none; user-select: none; -webkit-user-select: none;
    font-family: "WenQuanYi Zen Hei", "Noto Sans CJK SC", sans-serif; }
  canvas#gl { position: fixed; inset: 0; display: block; }
  .hud { position: fixed; z-index: 3; pointer-events: none; }
  #title { top: 2.4vmin; left: 3vmin; font-size: 2.5vmin; letter-spacing: .18em; }
  #title small { display: block; margin-top: .7vmin; font-size: 1.5vmin;
    letter-spacing: .3em; color: var(--dim); }
  #status { top: 2.6vmin; right: 3vmin; font-size: 1.5vmin; color: var(--dim);
    text-align: right; font-family: monospace; white-space: pre-line; }
  .panel { position: fixed; z-index: 3; background: var(--panel);
    border: 1px solid var(--line); backdrop-filter: blur(2px); padding: 1.6vmin 1.8vmin;
    font-size: 1.55vmin; line-height: 1.75; }
  .panel h4 { margin: 0 0 1vmin; font-size: 1.75vmin; font-weight: 600;
    letter-spacing: .12em; color: var(--a); }
  #props { left: 3vmin; top: 14vmin; width: 22vmin; }
  #props .val { color: #fff; float: right; font-family: monospace; }
  #chart { right: 3vmin; top: 14vmin; width: 25vmin; }
  #chart canvas { width: 100%; height: 12vmin; display: block; }
  #timeline { left: 3vmin; right: 3vmin; bottom: 2.4vmin; display: flex;
    gap: 1.2vmin; align-items: center; padding: 1.2vmin 1.6vmin; }
  #timeline .event { flex: 1; border-left: 2px solid var(--line); padding-left: 1vmin;
    color: var(--dim); font-size: 1.3vmin; }
  #timeline .event.on { color: var(--ink); border-left-color: var(--a); }
  #timeline .event b { display: block; color: var(--a); font-size: 1.15vmin;
    letter-spacing: .1em; }
  body[data-style="schematic"] #props { top: auto; bottom: 12vmin; width: 26vmin; }
  body[data-style="schematic"] #chart { top: auto; bottom: 12vmin; width: 30vmin; }
  body[data-style="schematic"] #title { letter-spacing: .34em; }
  #explode { position: fixed; z-index: 4; right: 3vmin; bottom: 11.5vmin;
    pointer-events: auto; cursor: pointer; color: var(--a); background: var(--panel);
    border: 1px solid var(--line); padding: 1.1vmin 2vmin; font-size: 1.5vmin;
    font-family: inherit; letter-spacing: .1em; }
  #hint { position: fixed; left: 3vmin; bottom: 10.2vmin; font-size: 1.35vmin;
    color: var(--dim); z-index: 3; pointer-events: none; }
  #boot { position: fixed; inset: 0; display: flex; align-items: center;
    justify-content: center; z-index: 9; background: var(--bg); color: var(--dim);
    font-size: 2vmin; letter-spacing: .2em; }
  /* A2UI 宿主面（createHost 上树）：3D 页只用其 MessageProcessor 做 schema
    校验，视觉全部由本页同步层承担，宿主面不参与布局。 */
  a2ui-surface { display: none !important; }
</style>
</head>
<body data-style="console">
<div id="boot">加载锁定引擎…</div>
<canvas id="gl"></canvas>
<div class="hud" id="title"><span id="title-text">璇玑 · 三维分析工作台</span><small>XUANJI ANALYSIS CONSOLE</small></div>
<div class="hud" id="status"></div>
<div class="panel" id="props"><h4>部件属性</h4><div id="prop-body"></div></div>
<div class="panel" id="chart"><h4>遥测曲线</h4><canvas id="chart-cv" width="480" height="240"></canvas></div>
<div id="hint">拖动旋转 · 滚轮/双指缩放 · 点击部件选中 · 数字键 1-6 选部件 · E 爆炸视图</div>
<div class="panel" id="timeline"></div>
<button id="explode">展开核心结构</button>
<script type="module">
'use strict';
// 协议统一路线（Slice C）：页面不再消费 scene_spec。唯一数据源是编译后的
// A2UI wire 消息批次（createSurface + updateComponents，SceneMeta3D/
// Part3D/Panel3D 惰性组件由官方 MessageProcessor 按 host catalog schema
// 严格校验——内容对不对在消息边界把关），three.js 同步层从已接受的批次
// 查受信绑定表投影到网格与面板；运行期状态经 page.a2ui 的 updateDataModel
// 增量下发，逐帧脉动/自转仍留在本地模拟（状态走协议、帧率走本地）。
const WIRE = __SCENE_WIRE__;
const params = new URLSearchParams(location.search);
// ?style= 覆盖优先（e2e/对照实验）；否则以 SceneMeta3D.style 为准。
const STYLE_OVERRIDE = params.get('style') === 'schematic' ? 'schematic'
  : (params.get('style') === 'console' ? 'console' : null);
let style = STYLE_OVERRIDE || 'console';
document.body.dataset.style = style;
const boot = document.getElementById('boot');
const statusEl = document.getElementById('status');
const propBody = document.getElementById('prop-body');
const timelineEl = document.getElementById('timeline');
const explodeBtn = document.getElementById('explode');
const result = { engine: null, style: style, selected: null, exploded: false,
                 picks: 0, error: null, template: '__TEMPLATE_META__' };
window.__WORKBENCH = result;
// 诊断标记：console 之外再 postMessage 给壳（Cog/WPE 下 iframe console
// 不落 /tmp/cog.log；壳只接受固定语法的短标记）。顶层参考页无副作用。
function emitMarker(marker) {
  console.log(marker);
  try {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: 'xuanji-page-marker', marker: marker }, '*');
    }
  } catch (e) { /* 诊断通道不可用不影响页面 */ }
}
try {
  const THREE = await import('__ENGINE_URL__');
  const A2UI = await import('__RENDERER_URL__');
  result.engine = 'three.js r' + THREE.REVISION + ' · a2ui '
    + (A2UI.SDK_VERSIONS && A2UI.SDK_VERSIONS['@a2ui/web_core'] || '?');
  // 风格调色板：meta.style 可在场景启动前切换，故为函数而非常量。
  function pal() {
    return style === 'schematic'
      ? { a: 0xffb454, b: 0x8fd6ff, bg: 0x0a0d12 }
      : { a: 0x4ef0ff, b: 0xffb066, bg: 0x04080f };
  }
  // -- 协议同步层状态：结构 = wire 组件树，状态 = wire dataModel -----------
  let META = null;                 // SceneMeta3D props（标题/风格/时间线/装饰）
  const PART_PROPS = new Map();    // partId -> Part3D props
  const PANEL_PROPS = new Map();   // partId -> Panel3D props
  let DATA = {};                   // dataModel 镜像（feeds 绑定值投影）
  let sceneStarted = false;
  let host = null;                 // 官方 MessageProcessor 宿主（尾部创建）

  const canvas = document.getElementById('gl');
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(pal().bg);
  scene.fog = new THREE.FogExp2(pal().bg, 0.028);
  const camera = new THREE.PerspectiveCamera(46, 1, 0.1, 120);
  let distance = 7.4;
  camera.position.set(0, 2.6, distance);
  camera.lookAt(0, 1.5, 0);

  scene.add(new THREE.AmbientLight(0x8899bb, 0.55));
  const key = new THREE.DirectionalLight(0xdff4ff, 1.5);
  key.position.set(5, 7, 6);
  scene.add(key);
  const rim = new THREE.DirectionalLight(pal().b, 0.8);
  rim.position.set(-6, 3, -5);
  scene.add(rim);

  let seed = 20261205 >>> 0;
  const rand = () => (seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296;

  function makeCanvas(w, h, draw) {
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    draw(c.getContext('2d'), w, h);
    const t = new THREE.CanvasTexture(c);
    t.colorSpace = THREE.SRGBColorSpace;
    t.anisotropy = 4;
    return t;
  }

  function labelTexture(text) {
    return makeCanvas(256, 64, (g) => {
      g.clearRect(0, 0, 256, 64);
      g.fillStyle = 'rgba(4,10,16,.72)';
      g.fillRect(0, 0, 256, 64);
      g.strokeStyle = style === 'schematic' ? '#ffb454' : '#4ef0ff';
      g.lineWidth = 2; g.strokeRect(1, 1, 254, 62);
      g.fillStyle = style === 'schematic' ? '#ffe8c4' : '#d7f4ff';
      g.font = '600 26px "WenQuanYi Zen Hei", sans-serif';
      g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillText(text, 128, 33);
    });
  }

  // -- 装置部件（全部来自 scene spec） -------------------------------------
  const holo = new THREE.Group();
  scene.add(holo);
  const parts = new Map();   // id -> {mesh, outline, label, base, dir, ...}
  const pickables = [];

  function makeGeometry(g) {
    if (g.type === 'box') {
      return new THREE.BoxGeometry(g.width, g.height, g.depth);
    }
    if (g.type === 'cylinder') {
      return new THREE.CylinderGeometry(g.radiusTop, g.radiusBottom,
                                        g.height, g.radialSegments);
    }
    if (g.type === 'cone') {
      return new THREE.ConeGeometry(g.radius, g.height, g.radialSegments);
    }
    if (g.type === 'sphere') {
      return new THREE.SphereGeometry(g.radius, g.widthSegments,
                                      g.heightSegments);
    }
    if (g.type === 'icosahedron') {
      return new THREE.IcosahedronGeometry(g.radius, g.detail);
    }
    if (g.type === 'torus') {
      return new THREE.TorusGeometry(g.radius, g.tube, g.radialSegments,
                                     g.tubularSegments);
    }
    const curve = new THREE.CatmullRomCurve3(
      g.points.map((p) => new THREE.Vector3(p[0], p[1], p[2])));
    return new THREE.TubeGeometry(curve, g.segments, g.radius,
                                  g.radialSegments, false);
  }

  function makeMaterial(p) {
    const wireframe = p.wireframe !== undefined
      ? p.wireframe : style === 'schematic';
    if (p.unlit) {
      return new THREE.MeshBasicMaterial({
        color: p.color,
        transparent: p.opacity !== undefined || !!p.additive,
        opacity: p.opacity !== undefined ? p.opacity : 1,
        blending: p.additive ? THREE.AdditiveBlending : THREE.NormalBlending,
        depthWrite: !p.additive,
        side: THREE.DoubleSide,
      });
    }
    const material = new THREE.MeshStandardMaterial({
      color: p.color,
      roughness: p.roughness !== undefined ? p.roughness : 0.42,
      metalness: p.metalness !== undefined ? p.metalness : 0.55,
      wireframe,
      transparent: p.opacity !== undefined && p.opacity < 1,
      opacity: p.opacity !== undefined ? p.opacity : 1,
    });
    if (p.emissive) {
      material.emissive = new THREE.Color(p.emissive);
      material.emissiveIntensity = p.emissiveIntensity !== undefined
        ? p.emissiveIntensity : 1.0;
    }
    return material;
  }

  function addPart(specPart) {
    const mesh = new THREE.Mesh(makeGeometry(specPart.geometry),
                                makeMaterial(specPart));
    mesh.position.set(specPart.position[0], specPart.position[1],
                      specPart.position[2]);
    if (specPart.rotation) {
      mesh.rotation.set(specPart.rotation[0], specPart.rotation[1],
                        specPart.rotation[2]);
    }
    const outline = new THREE.Mesh(mesh.geometry, new THREE.MeshBasicMaterial({
      color: pal().a, wireframe: true, transparent: true, opacity: 0.9,
      blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    outline.scale.setScalar(1.05);
    outline.visible = false;
    mesh.add(outline);
    mesh.userData.part = specPart.partId;
    holo.add(mesh);
    const rawOffset = specPart.labelOffset !== undefined
      ? specPart.labelOffset : 0.55;
    const offset = Array.isArray(rawOffset)
      ? new THREE.Vector3(rawOffset[0], rawOffset[1], rawOffset[2])
      : new THREE.Vector3(0, rawOffset, 0);
    const dir = new THREE.Vector3(mesh.position.x, mesh.position.y - 1.5,
                                  mesh.position.z);
    if (dir.lengthSq() < 1e-6) dir.set(0, 1, 0);
    dir.normalize();
    const explode = specPart.explode
      ? new THREE.Vector3(specPart.explode[0], specPart.explode[1],
                          specPart.explode[2])
      : null;
    const material = mesh.material;
    parts.set(specPart.partId, {
      mesh, outline, label: null, base: mesh.position.clone(), dir, offset,
      explode, fixed: !!specPart.fixed,
      baseEmissive: material.emissive ? material.emissive.clone() : null,
      baseIntensity: material.emissiveIntensity,
    });
    pickables.push(mesh);
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
      map: labelTexture(specPart.label), transparent: true, depthWrite: false,
    }));
    sprite.scale.set(0.98, 0.25, 1);
    sprite.position.copy(mesh.position).add(offset);
    holo.add(sprite);
    parts.get(specPart.partId).label = sprite;
  }

  // 自动取景：按部件包围球适配相机距离（参考能量场景保持原 7.4；机房等
  // 广域装配体自动拉远，避免边缘被裁切）。包围球与旋转无关。由
  // ensureSceneStarted 在首批 wire 投影后调用。
  let homeDistance = distance;
  function fitCameraToParts() {
    if (!pickables.length) return;
    const bounds = new THREE.Box3();
    pickables.forEach((mesh) => bounds.expandByObject(mesh));
    if (bounds.isEmpty()) return;
    const sphere = bounds.getBoundingSphere(new THREE.Sphere());
    const vHalf = (camera.fov * Math.PI / 180) / 2;
    const aspect = Math.max(window.innerWidth / Math.max(window.innerHeight, 1), 0.5);
    const hHalf = Math.atan(Math.tan(vHalf) * aspect);
    const fit = sphere.radius / Math.sin(Math.min(vHalf, hHalf)) + 0.8;
    distance = Math.max(3.4, Math.min(24, Math.max(distance, fit)));
    homeDistance = distance;
  }

  // -- 装饰（可选，数据驱动；由 ensureSceneStarted 在 meta 投影后建） ------
  function buildDecorations() {
    const deco = (META && META.decorations) || {};
  if (deco.grid !== false) {
    const grid = new THREE.GridHelper(9, 18,
      style === 'schematic' ? 0x4a3520 : 0x0e3944,
      style === 'schematic' ? 0x2a1e12 : 0x0a2530);
    grid.material.transparent = true;
    grid.material.opacity = 0.5;
    holo.add(grid);
  }
  if (deco.shell) {
    const shellDeco = deco.shell;
    const shell = new THREE.Mesh(
      new THREE.SphereGeometry(shellDeco.radius, 28, 20),
      new THREE.MeshBasicMaterial({
        color: shellDeco.color !== undefined ? shellDeco.color : pal().a,
        wireframe: true, transparent: true,
        opacity: shellDeco.opacity !== undefined ? shellDeco.opacity : 0.2,
      }));
    shell.position.y = shellDeco.y !== undefined ? shellDeco.y : 1.55;
    holo.add(shell);
  }
  (deco.groundRings || []).forEach((ring) => {
    const mesh = new THREE.Mesh(
      new THREE.RingGeometry(ring.radius, ring.radius
                             + (ring.tube !== undefined ? ring.tube : 0.02), 128),
      new THREE.MeshBasicMaterial({
        color: ring.color !== undefined ? ring.color : pal().a,
        transparent: true,
        opacity: ring.opacity !== undefined ? ring.opacity : 0.2,
        side: THREE.DoubleSide, blending: THREE.AdditiveBlending,
        depthWrite: false,
      }));
    mesh.rotation.x = -Math.PI / 2;
    mesh.position.y = 0.002;
    holo.add(mesh);
  });
  if (deco.particles) {
    const count = deco.particles.count;
    const pos = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      const a = rand() * Math.PI * 2;
      const r = 1.4 + rand() * 2.6;
      pos[i * 3] = Math.cos(a) * r;
      pos[i * 3 + 1] = 0.2 + rand() * 3.1;
      pos[i * 3 + 2] = Math.sin(a) * r;
    }
    const pgeo = new THREE.BufferGeometry();
    pgeo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    holo.add(new THREE.Points(pgeo, new THREE.PointsMaterial({
      color: deco.particles.color !== undefined
        ? deco.particles.color : pal().b,
      size: 0.022, transparent: true, opacity: 0.7,
      blending: THREE.AdditiveBlending, depthWrite: false,
      sizeAttenuation: true,
    })));
  }
  }

  // -- 联动面板（Panel3D props 投影 + 本地逐帧模拟） -------------------------
  const chartCv = document.getElementById('chart-cv');
  const chartCtx = chartCv.getContext('2d');
  let timelineEvents = (META && META.timeline) || [];

  function defaultPanel(partId) {
    let hash = 0;
    for (let i = 0; i < partId.length; i++) hash += partId.charCodeAt(i);
    return {
      status: '部件在线',
      metrics: [
        { label: '完整度', value: 98.0, unit: '%' },
        { label: '振动', value: Number((hash % 13) / 10), unit: 'mm/s' },
        { label: '温度', value: 30 + (hash % 9), unit: '°C' },
      ],
      telemetrySeed: hash,
    };
  }

  function drawChart(partId, colorHex) {
    const info = PANEL_PROPS.get(partId) || defaultPanel(partId);
    const w = chartCv.width, h = chartCv.height;
    chartCtx.clearRect(0, 0, w, h);
    chartCtx.strokeStyle = 'rgba(120,200,220,.18)';
    chartCtx.lineWidth = 1;
    for (let i = 0; i <= 6; i++) {
      chartCtx.beginPath();
      chartCtx.moveTo(0, i * h / 6); chartCtx.lineTo(w, i * h / 6); chartCtx.stroke();
    }
    let s = 0;
    for (let i = 0; i < partId.length; i++) s += partId.charCodeAt(i);
    s += (info.telemetrySeed !== undefined ? info.telemetrySeed : 0) * 0.37;
    chartCtx.strokeStyle = '#' + colorHex.toString(16).padStart(6, '0');
    chartCtx.lineWidth = 2.5;
    chartCtx.beginPath();
    for (let x = 0; x <= w; x += 4) {
      const v = Math.sin(x * 0.04 + s) * 0.5 + Math.sin(x * 0.013 + s * 0.7) * 0.28;
      const y = h / 2 + v * h * 0.36;
      if (x === 0) chartCtx.moveTo(x, y); else chartCtx.lineTo(x, y);
    }
    chartCtx.stroke();
  }

  function renderPanels(partId) {
    const panel = PANEL_PROPS.get(partId);
    const info = panel || defaultPanel(partId);
    propBody.textContent = '';
    function line(label, value, className) {
      const row = document.createElement('div');
      const labelEl = document.createElement('span');
      labelEl.textContent = label;
      row.appendChild(labelEl);
      if (value !== undefined) {
        const valueEl = document.createElement('span');
        valueEl.className = className || 'val';
        valueEl.textContent = String(value);
        row.appendChild(valueEl);
      }
      propBody.appendChild(row);
      return row;
    }
    // 绑定优先、seed 兜底：live 值随 updateDataModel 投影（≤10Hz
    // latest-wins），逐帧脉动/曲线仍由本地模拟生成。
    const liveStatus = panel && panel.statusSource
      ? resolveBinding(panel.statusSource) : undefined;
    line('状态 ', typeof liveStatus === 'string' ? liveStatus : info.status);
    line('部件 ', partId);
    info.metrics.forEach((metric) => {
      const live = metric.source !== undefined
        ? resolveBinding(metric.source) : undefined;
      const value = typeof live === 'number' ? live : metric.value;
      line(metric.label + ' ', value + ' ' + metric.unit);
    });
    drawChart(partId, style === 'schematic' ? 0xFFB454 : 0x4EF0FF);
    timelineEl.textContent = '';
    timelineEvents.forEach((event, index) => {
      const el = document.createElement('div');
      el.className = 'event' + (index === timelineEvents.length - 1 ? ' on' : '');
      const tagEl = document.createElement('b');
      tagEl.textContent = event.tag;
      el.appendChild(tagEl);
      el.appendChild(document.createTextNode(event.text));
      timelineEl.appendChild(el);
    });
    emitMarker('XUANJI_PANEL:' + partId);
  }

  function selectPart(partId) {
    parts.forEach((part, id) => {
      part.outline.visible = id === partId;
      const material = part.mesh.material;
      if (material.emissive) {
        if (id === partId) {
          material.emissive.setHex(pal().a);
          material.emissiveIntensity = 1.6;
        } else if (part.baseEmissive) {
          material.emissive.copy(part.baseEmissive);
          material.emissiveIntensity = part.baseIntensity;
        }
      }
    });
    result.selected = partId;
    renderPanels(partId);
  }

  // -- 爆炸视图 --------------------------------------------------------------
  let exploded = params.has('explode')
    ? params.get('explode') === '1' : false;
  let explodeFactor = 1.35;
  function applyExplode() {
    const factor = exploded ? explodeFactor : 0;
    parts.forEach((part) => {
      if (part.fixed || part.base.y < 0.01) return;
      const delta = part.explode || part.dir;
      part.mesh.position.copy(part.base).addScaledVector(delta, factor);
      if (part.label) {
        part.label.position.copy(part.mesh.position).add(part.offset);
      }
    });
    explodeBtn.textContent = exploded ? '收起爆炸视图' : '展开核心结构';
    result.exploded = exploded;
    emitMarker('XUANJI_EXPLODE:' + (exploded ? 1 : 0));
    reportControl();
  }

  // -- 交互 ------------------------------------------------------------------
  let yaw = 0.55, pitch = 0.12, dragging = false, moved = 0;
  let lastX = 0, lastY = 0;
  const pointers = new Map();
  const state = { pinch: null };
  const raycaster = new THREE.Raycaster();
  const ndc = new THREE.Vector2();

  canvas.addEventListener('pointerdown', (e) => {
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    dragging = pointers.size === 1;
    moved = 0; lastX = e.clientX; lastY = e.clientY;
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener('pointermove', (e) => {
    const prev = pointers.get(e.pointerId);
    if (!prev) return;
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 2) {
      const [p1, p2] = [...pointers.values()];
      const dist = Math.hypot(p1.x - p2.x, p1.y - p2.y);
      if (state.pinch) {
        distance = Math.max(3.4, Math.min(24, distance - (dist - state.pinch) * 0.02));
      }
      state.pinch = dist;
      return;
    }
    if (!dragging) return;
    moved += Math.abs(e.clientX - lastX) + Math.abs(e.clientY - lastY);
    yaw += (e.clientX - lastX) * 0.006;
    pitch = Math.max(-0.9, Math.min(0.9, pitch + (e.clientY - lastY) * 0.005));
    lastX = e.clientX; lastY = e.clientY;
  });
  function endPointer(e) {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) state.pinch = null;
    if (pointers.size === 0) {
      if (moved < 6) pick(e.clientX, e.clientY);
      dragging = false;
    }
  }
  canvas.addEventListener('pointerup', endPointer);
  canvas.addEventListener('pointercancel', endPointer);
  canvas.addEventListener('wheel', (e) => {
    distance = Math.max(3.4, Math.min(24, distance + e.deltaY * 0.0025));
    e.preventDefault();
  }, { passive: false });

  function pick(x, y) {
    const rect = canvas.getBoundingClientRect();
    ndc.set((x - rect.left) / rect.width * 2 - 1,
            -((y - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(ndc, camera);
    const hits = raycaster.intersectObjects(pickables, false);
    if (hits.length) {
      const partId = hits[0].object.userData.part;
      result.picks += 1;
      // 先 PICK 后 PANEL：e2e 用「PICK 之后同 id 的 PANEL」证明联动。
      emitMarker('XUANJI_PICK:' + partId);
      selectPart(partId);
    }
  }

  // 爆炸切换：WPE/Cog kiosk 链路上合成 click 不可靠（画布 pointerdown/up
  // 可达而 DOM click 不触发），故 pointerup 直接驱动，并抑制随后的 click。
  let lastPointerToggle = -Infinity;
  function toggleExplode() {
    exploded = !exploded;
    applyExplode();
  }
  explodeBtn.addEventListener('pointerup', (e) => {
    if (e.button !== 0) return;
    lastPointerToggle = performance.now();
    toggleExplode();
  });
  explodeBtn.addEventListener('click', () => {
    if (performance.now() - lastPointerToggle < 500) return;
    toggleExplode();
  });

  // 键盘采集契约（自动化/桌面调试同用）：1-6 选中部件，E 切换爆炸，R 复位
  // （部件清单由首批 wire 投影后在 ensureSceneStarted 里填充）
  let SELECT_KEYS = [];
  let initialPart = null;
  window.addEventListener('keydown', (e) => {
    if (!sceneStarted) return;
    const index = SELECT_KEYS[parseInt(e.key, 10) - 1];
    if (index && parts.has(index)) {
      selectPart(index);
    } else if (e.key === 'e' || e.key === 'E') {
      exploded = !exploded;
      applyExplode();
    } else if (e.key === 'r' || e.key === 'R') {
      yaw = 0.55; pitch = 0.12; distance = homeDistance;
      exploded = false;
      applyExplode();
      selectPart(initialPart);
    }
  });

  // 采集诊断（?debug=1）：把最近一次指针/按键事件回显到状态栏，截图可读
  if (params.get('debug') === '1') {
    window.addEventListener('pointerdown', (e) => {
      statusEl.textContent = 'pointer ' + Math.round(e.clientX) + ',' +
        Math.round(e.clientY) + ' @' + (e.target.id || e.target.tagName);
    }, true);
    window.addEventListener('keydown', (e) => {
      statusEl.textContent = 'key ' + e.key;
    }, true);
  }

  const titleText = document.getElementById('title-text');

  function resize() {
    renderer.setSize(window.innerWidth, window.innerHeight, false);
    camera.aspect = window.innerWidth / Math.max(window.innerHeight, 1);
    camera.updateProjectionMatrix();
    reportControl();
  }
  window.addEventListener('resize', resize);

  function reportControl() {
    const rect = explodeBtn.getBoundingClientRect();
    emitMarker('XUANJI_CONTROL:explode:' + Math.round(rect.x) + ',' +
               Math.round(rect.y) + ',' + Math.round(rect.width) + ',' +
               Math.round(rect.height));
  }

  // 部件在视口内的投影坐标：e2e 据此点选（初始爆炸/任意布局都能稳定命中），
  // 也作为模板对自动化暴露的可拾取目标清单。首帧渲染后上报一次。
  let partsReported = false;
  function reportParts() {
    const projected = new THREE.Vector3();
    parts.forEach((part, id) => {
      part.mesh.getWorldPosition(projected);
      projected.project(camera);
      if (projected.z > 1) return;
      const x = Math.round((projected.x * 0.5 + 0.5) * window.innerWidth);
      const y = Math.round((-projected.y * 0.5 + 0.5) * window.innerHeight);
      emitMarker('XUANJI_PART:' + id + ':' + x + ',' + y);
    });
  }
  let rafId = 0;
  let pageHidden = false;
  function frame() {
    holo.rotation.set(pitch, yaw, 0);
    camera.position.set(0, 2.6, distance);
    camera.lookAt(0, 1.5, 0);
    renderer.render(scene, camera);
    if (!partsReported) {
      partsReported = true;
      reportParts();
    }
    rafId = requestAnimationFrame(frame);
  }
  // 资源生命周期（壳 index.html 的可见性下行契约）：灭屏/页面即将销毁时
  // 停止渲染循环，亮屏恢复；不可见时 rAF 提交白耗 GPU/功耗，长期驻留
  // 页面必须在灭屏后完全停绘，灭屏中不重建任何 GL 资源。
  addEventListener('message', (ev) => {
    const d = ev.data;
    if (d && d.type === 'xuanji-page-a2ui') {
      // 运行期下行（C-4）：updateDataModel 状态增量，与首屏批次同路径
      // （同一 MessageProcessor 校验、同一同步层投影）。
      if (Array.isArray(d.messages)) applyWire(d.messages);
      return;
    }
    if (!d || d.type !== 'xuanji-page-visibility') return;
    pageHidden = d.visible === false;
    if (pageHidden) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    } else if (sceneStarted && !rafId) {
      frame();
    }
  });
  // GL 上下文丢失（WebGL 驻留页面的预期故障）：立即停 rAF，恢复后重启；
  // preventDefault 让 Three.js 走内建的资源重建路径，不自行清理场景。
  canvas.addEventListener('webglcontextlost', (e) => {
    e.preventDefault();
    cancelAnimationFrame(rafId);
    rafId = 0;
    emitMarker('XUANJI_PAGE_GL_LOST');
  });
  canvas.addEventListener('webglcontextrestored', () => {
    emitMarker('XUANJI_PAGE_GL_RESTORED');
    if (sceneStarted && !pageHidden && !rafId) frame();
  });

  // -- 协议同步层（C-2）：wire 批次 → three.js/DOM 投影 ---------------------
  // 绑定 ``<feed>.<field>`` → dataModel 指针 ``/feeds/<feed>/<field>``：
  // DATA.feeds 即指针树的镜像，逐段下钻取值。
  function resolveBinding(binding) {
    let node = DATA && DATA.feeds;
    for (const seg of String(binding).split('.')) {
      if (!node || typeof node !== 'object') return undefined;
      node = node[seg];
    }
    return typeof node === 'number' || typeof node === 'string'
      ? node : undefined;
  }
  function applyTree(components) {
    if (!Array.isArray(components)) return;
    for (const props of components) {
      if (!props || typeof props !== 'object') continue;
      if (props.component === 'SceneMeta3D') {
        META = props;
      } else if (props.component === 'Part3D'
                 && typeof props.partId === 'string'
                 && !PART_PROPS.has(props.partId)) {
        // 幂等：重放/重复批次不重复建 mesh；部件身份只认 partId props
        // （wire 节点 id 是 UAX #31 序号合成，与部件标识无关）。
        PART_PROPS.set(props.partId, props);
        addPart(props);
      } else if (props.component === 'Panel3D'
                 && typeof props.partId === 'string') {
        PANEL_PROPS.set(props.partId, props);
      }
      // 其余组件（root Column 等）：结构占位，不参与 3D 投影。
    }
  }
  function applyDataModel(path, value) {
    if (!path || path === '/') {
      DATA = (value && typeof value === 'object' && !Array.isArray(value))
        ? value : {};
    } else {
      const segs = String(path).replace(/^\\//, '').split('/')
        .map((seg) => seg.replace(/~1/g, '/').replace(/~0/g, '~'));
      let node = DATA;
      for (let i = 0; i < segs.length - 1; i++) {
        if (!node || typeof node !== 'object') return;
        if (typeof node[segs[i]] !== 'object' || node[segs[i]] === null) {
          node[segs[i]] = {};
        }
        node = node[segs[i]];
      }
      if (node && typeof node === 'object') {
        node[segs[segs.length - 1]] = value;
      }
    }
    // latest-wins：任何 dataModel 更新立即重投影当前选中面板。
    if (sceneStarted && result.selected) renderPanels(result.selected);
  }
  function ensureSceneStarted() {
    if (sceneStarted || !PART_PROPS.size) return;
    sceneStarted = true;
    if (META) {
      if (!STYLE_OVERRIDE && META.style && META.style !== style) {
        style = META.style === 'schematic' ? 'schematic' : 'console';
        document.body.dataset.style = style;
        result.style = style;
        scene.background = new THREE.Color(pal().bg);
        scene.fog.color = new THREE.Color(pal().bg);
      }
      if (META.title && titleText) titleText.textContent = META.title;
      if (Array.isArray(META.timeline) && META.timeline.length) {
        timelineEvents = META.timeline;
      }
      if (META.explodeFactor !== undefined) explodeFactor = META.explodeFactor;
      if (!params.has('explode') && META.initiallyExploded) exploded = true;
    }
    buildDecorations();
    fitCameraToParts();
    SELECT_KEYS = [...PART_PROPS.keys()].slice(0, 6);
    const requested = params.get('sel');
    initialPart = requested && PART_PROPS.has(requested) ? requested
      : (META && META.selected && PART_PROPS.has(META.selected)
         ? META.selected : [...PART_PROPS.keys()][0]);
    selectPart(initialPart);
    applyExplode();
    resize();
    frame();
    boot.style.display = 'none';
    statusEl.textContent = result.engine + '\\n风格 ' + style + ' · 本地交互';
  }
  function applyWire(messages) {
    if (!host) return;
    const errors = host.processMessagesWithErrors(messages);
    // 渲染错误必留痕：A2UI_ERRORS 在壳白名单内，e2e 据此区分「schema
    // 校验拒绝」与「投影异常」。
    emitMarker('XUANJI_A2UI_ERRORS:' + errors.length);
    if (errors.length) return;
    for (const msg of messages) {
      if (!msg || typeof msg !== 'object') continue;
      if (msg.updateComponents) {
        applyTree(msg.updateComponents.components);
      }
      if (msg.updateDataModel) {
        applyDataModel(msg.updateDataModel.path, msg.updateDataModel.value);
      }
    }
    ensureSceneStarted();
  }
  // 官方 MessageProcessor（host catalog 含 3D 数据组件 schema）：内嵌
  // 首屏批次与运行期 page.a2ui 下行走同一校验/投影路径。
  host = A2UI.createHost({ onAction: () => {} });
  applyWire(WIRE);

  resize();
  if (!sceneStarted) {
    statusEl.textContent = result.engine + '\\n等待场景数据…';
  }
  console.log('WORKBENCH_READY');
  emitMarker('XUANJI_PAGE_READY');
  reportControl();
} catch (e) {
  result.error = String(e && e.message || e).slice(0, 300);
  boot.textContent = '工作台失败：' + result.error;
  // 失败必留痕：嵌套 iframe 的 console 不可达，无 marker 时 e2e 只能盲猜
  // 「无 PAGE_READY 超时」。A2UI_PAGE_ERROR 在壳白名单内，元素中继原样
  // 上行（截断 80 字符内以匹配白名单语法）。
  emitMarker('XUANJI_PAGE_ERROR:' + result.error.slice(0, 80).replace(/[\\r\\n,]/g, ' '));
  console.log('WORKBENCH_ERROR:' + result.error);
}
</script>
</body>
</html>
"""


__all__ = [
    "TEMPLATE_NAME", "TEMPLATE_VERSION", "TEMPLATE_ENGINE",
    "SPEC_SCHEMA", "DEFAULT_SPEC", "MAX_FEEDS",
    "TEMPLATES", "validate_scene_spec", "scene_spec_feeds",
    "template_envelope",
    "scene_wire_messages",
    "build_scene_page_html", "example_names", "load_example",
]
