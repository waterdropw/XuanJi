"""受信场景模板：scene_spec 校验、wrapper 构建与诊断标记契约。"""

from __future__ import annotations

import copy
import json
from importlib.resources import files

import pytest

from xuanji_shu.web_runtime.threejs import scene_template


def spec():
    return copy.deepcopy(scene_template.DEFAULT_SPEC)


def test_default_spec_is_valid_and_builds_the_reference_page():
    normalized = scene_template.validate_scene_spec(scene_template.DEFAULT_SPEC)
    assert normalized["selected"] == "core"
    assert normalized["explode"]["factor"] == 1.35
    html = scene_template.build_scene_page_html(
        "http://10.0.2.2:8000/threejs-engine.js", normalized)
    assert "await import('http://10.0.2.2:8000/threejs-engine.js')" in html
    assert "<!-- xuanji-scene-template:assembly-workbench:1 -->" in html
    assert "璇玑 · 三维分析工作台" in html
    # 交互与机器可读标记由模板代码保证，不依赖模型输出。
    for marker in ("XUANJI_PAGE_READY", "XUANJI_PICK:", "XUANJI_PANEL:",
                   "XUANJI_PART:", "XUANJI_EXPLODE:",
                   "XUANJI_CONTROL:explode:"):
        assert marker in html
    assert "pointerup" in html and "toggleExplode" in html
    assert len(html.encode("utf-8")) <= scene_template.MAX_PAGE_BYTES


def test_artifact_relative_engine_import_is_allowed():
    html = scene_template.build_scene_page_html(
        "../threejs-engine/v1", scene_template.DEFAULT_SPEC)
    assert "await import('../threejs-engine/v1')" in html


@pytest.mark.parametrize("engine", [
    "javascript:alert(1)", "file:///etc/passwd", "", "http://x/\");evil()",
])
def test_unsafe_engine_import_is_rejected(engine):
    with pytest.raises(ValueError):
        scene_template.build_scene_page_html(engine, scene_template.DEFAULT_SPEC)


def test_wrapper_escapes_script_breakout_in_data():
    data = spec()
    data["parts"][0]["label"] = "</script><script>alert(1)</script>"
    html = scene_template.build_scene_page_html(
        "http://x/threejs-engine.js", data)
    assert "</script><script>alert(1)" not in html
    assert "\\u003c/script" in html


def test_template_envelope_carries_name_version_schema_and_example():
    envelope = scene_template.template_envelope()
    assert envelope["name"] == "assembly-workbench"
    assert envelope["version"] == 1
    schema = envelope["spec_schema"]
    assert set(schema["required"]) == {"title", "style", "parts", "panels"}
    assert schema["properties"]["parts"]["maxItems"] == 48
    example = envelope["example_spec"]
    assert {part["id"] for part in example["parts"]} >= {
        "base", "cap", "core", "pylon-a", "ring-1", "pipe-1"}
    # envelope 中的示例是副本，调用方修改不会污染模板默认场景。
    example["parts"][0]["color"] = "#000000"
    assert scene_template.DEFAULT_SPEC["parts"][0]["color"] != "#000000"


def test_template_identity_and_assets_come_from_the_manifest():
    manifest = json.loads(
        (files("xuanji_shu.web_runtime.threejs") / "template.json")
        .read_text(encoding="utf-8"))
    assert scene_template.TEMPLATE_NAME == manifest["name"]
    assert scene_template.TEMPLATE_VERSION == manifest["version"]
    assert scene_template.TEMPLATE_ENGINE == manifest["engine"]
    # 注册表与 manifest 身份一致。
    entry = scene_template.TEMPLATES[scene_template.TEMPLATE_NAME]
    assert entry["version"] == scene_template.TEMPLATE_VERSION
    assert entry["engine"] == manifest["engine"]
    assert entry["examples"] == tuple(manifest["examples"])


def test_shipped_scene_examples_are_listed_and_copied():
    assert "industrial-ops" in scene_template.example_names()
    first = scene_template.load_example("industrial-ops")
    first["title"] = "changed"
    assert scene_template.load_example("industrial-ops")["title"] != "changed"
    with pytest.raises(ValueError):
        scene_template.load_example("missing")


def test_template_engine_declaration_matches_vendored_engine():
    from xuanji_shu.web_runtime import threejs

    engine = scene_template.TEMPLATE_ENGINE
    assert engine["id"] == "threejs"
    assert engine["artifact_id"] == threejs.ENGINE_ARTIFACT_ID
    assert engine["revision"] == threejs.ENGINE_REVISION
    assert set(engine["required_features"]) == {"webgl2", "es-modules"}
    # 引擎 import 说明符由已发布制品引用在运行时解析，manifest 不写死 URL。
    assert "import" not in engine
    assert "import_specifier" not in engine


def test_tube_accepts_three_js_tubular_segments_alias():
    data = spec()
    pipe = next(part for part in data["parts"] if part["id"] == "pipe-1")
    pipe["geometry"].pop("segments", None)
    pipe["geometry"]["tubularSegments"] = 96
    normalized = scene_template.validate_scene_spec(data)
    clean_pipe = next(part for part in normalized["parts"]
                      if part["id"] == "pipe-1")
    assert clean_pipe["geometry"]["segments"] == 96


def test_validation_defaults_optional_fields():
    data = spec()
    data["parts"].append({
        "id": "beacon", "label": "信标",
        "geometry": {"type": "sphere", "radius": 0.2},
        "position": [1, 2, 0], "color": "#ff0000",
    })
    normalized = scene_template.validate_scene_spec(data)
    beacon = next(part for part in normalized["parts"]
                  if part["id"] == "beacon")
    assert beacon["geometry"]["widthSegments"] == 24
    assert beacon["geometry"]["heightSegments"] == 16


@pytest.mark.parametrize("mutate", [
    lambda data: data.update({"html": "<script>alert(1)</script>"}),
    lambda data: data.update({"script": "alert(1)"}),
    lambda data: data["parts"][0].update({"texture": "https://evil/x.png"}),
    lambda data: data["parts"][0].update({"id": "../evil"}),
    lambda data: data["parts"].append(dict(data["parts"][0])),
    lambda data: data["parts"][0].update({"color": "red"}),
    lambda data: data["parts"][0].update({"label": "line\nbreak"}),
    lambda data: data["parts"][0].update({"position": [float("nan"), 0, 0]}),
    lambda data: data["parts"][0].update({"position": [True, 0, 0]}),
    lambda data: data["parts"][0].update({"geometry": {"type": "cone"}}),
    lambda data: data["parts"][0].update({"geometry": {"type": "torus"}}),
    lambda data: data.update({"selected": "ghost"}),
    lambda data: data["panels"]["parts"].update({"ghost": {
        "status": "x", "metrics": []}}),
    lambda data: data["panels"]["timeline"].append({"tag": "T-1"}),
    lambda data: data["decorations"]["shell"].update({"radius": 0}),
    lambda data: data["explode"].update({"factor": 9}),
    lambda data: data.update({"parts": []}),
    lambda data: data.update({"style": "neon"}),
])
def test_scene_spec_rejects_unsafe_or_malformed_data(mutate):
    data = spec()
    mutate(data)
    with pytest.raises(ValueError):
        scene_template.validate_scene_spec(data)


def test_scene_spec_rejects_too_many_parts():
    data = spec()
    data["parts"] = [
        {"id": f"p{i}", "label": "部件", "geometry": {"type": "box",
         "width": 1, "height": 1, "depth": 1},
         "position": [0, 0, 0], "color": "#ffffff"}
        for i in range(49)
    ]
    with pytest.raises(ValueError):
        scene_template.validate_scene_spec(data)


def test_non_object_spec_is_rejected():
    for value in (None, [], "scene", 3):
        with pytest.raises(ValueError):
            scene_template.validate_scene_spec(value)


def test_template_renders_a_structurally_different_same_category_scene():
    """模板不绑定能量核心装置：同场景类别的不同装配体也应可渲染。"""
    data = {
        "title": "冷却泵站",
        "style": "schematic",
        "selected": "pump-1",
        "parts": [
            {"id": "pump-1", "label": "主泵",
             "geometry": {"type": "box", "width": 1.0, "height": 1.0,
                          "depth": 2.0},
             "position": [0, 0.5, 0], "color": "#ffb454",
             "emissive": "#ff5a4e", "emissiveIntensity": 1.2,
             "explode": [0, 0.5, 0]},
            {"id": "valve-1", "label": "阀组",
             "geometry": {"type": "sphere", "radius": 0.3},
             "position": [1, 1, 0], "color": "#8fd6ff"},
            {"id": "pipe-1", "label": "主管路",
             "geometry": {"type": "tube",
                          "points": [[0, 0.5, 0], [1, 1, 0], [2, 0.5, 0]],
                          "radius": 0.05, "tubularSegments": 32},
             "position": [0, 0, 0], "color": "#ff6d5a"},
        ],
        "panels": {
            "parts": {"pump-1": {"status": "运行",
                                 "metrics": [{"label": "流量", "value": 12.5,
                                              "unit": "L/s"}]}},
            "timeline": [{"tag": "T-01", "text": "启动"}],
        },
        "decorations": {"grid": True,
                        "particles": {"count": 100, "color": "#8fd6ff"}},
    }
    normalized = scene_template.validate_scene_spec(data)
    assert normalized["style"] == "schematic"
    assert normalized["selected"] == "pump-1"
    html = scene_template.build_scene_page_html("http://x/engine.js", normalized)
    assert "冷却泵站" in html
    assert "XUANJI_PICK:" in html


def test_industrial_ops_example_validates_and_builds():
    """同一模板的跨场景示例：机房运维诊断（机柜/UPS/空调/桥架/管路）。"""
    spec = scene_template.load_example("industrial-ops")
    normalized = scene_template.validate_scene_spec(spec)
    ids = {part["id"] for part in normalized["parts"]}
    assert {"rack-a1", "rack-a2", "ups-1", "crac-1", "pipe-1"} <= ids
    html = scene_template.build_scene_page_html("http://x/engine.js", normalized)
    assert "机房运维诊断工作台" in html
    assert "XUANJI_PART:" in html
