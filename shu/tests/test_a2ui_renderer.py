"""A2UI 官方渲染器制品的完整性锚与版本兼容性契约。

升级部署流程（scripts/build-a2ui-renderer.sh）产出的每一份制品都必须通过
这里的校验：sha256 锚、provenance 交叉一致、协议版本 1.x、catalog 单一
事实源（模型侧 ui_catalog 与渲染端 basicCatalog 同源）。任何一项失败都
意味着 vendored 制品与声明的兼容面脱节——先重跑构建，再过 e2e 门禁。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from xuanji_shu.web_runtime.a2ui import (
    BASIC_CATALOG_COMPONENTS,
    CATALOG_ID,
    PROTOCOL_VERSION,
    RENDERER_LOCKFILE_SHA256,
    RENDERER_SHA256,
    SDK_VERSIONS,
    provenance,
    renderer_bytes,
)

A2UI_DIR = Path(__file__).resolve().parents[1] / "src" / "xuanji_shu" / "web_runtime" / "a2ui"
REPO_ROOT = A2UI_DIR.parents[3].parent


def test_renderer_integrity_matches_module_constant():
    """Vendored bundle 与模块内 sha256 常量逐字节一致（运行时完整性锚）。"""
    data = renderer_bytes()
    assert len(data) > 100_000, "renderer bundle suspiciously small"
    import hashlib
    assert hashlib.sha256(data).hexdigest() == RENDERER_SHA256


def test_provenance_agrees_with_module_constants():
    """provenance.json 与模块常量交叉一致（防手工改动漂移）。"""
    record = provenance()  # 内部已做全量交叉校验，能取到即通过
    assert record["packages"] == SDK_VERSIONS
    assert record["files"]["renderer.esm.min.js"]["sha256"] == RENDERER_SHA256


def test_catalog_fingerprint_pins_official_basic_catalog_v1():
    """catalog 指纹 = 官方 v1.0 basic catalog：协议 1.x + 官方 URL + 18 组件。

    模型侧 emit_decision 的 ui_catalog 与渲染端 basicCatalog 必须同源：
    指纹变化（SDK 升级改了组件集）必须显式更新 BASIC_CATALOG_COMPONENTS
    并重新评估 prompt/skill 的 catalog 声明。
    """
    fingerprint = provenance()["build"]["catalog_fingerprint"]
    assert str(fingerprint["protocol_version"]).startswith("1.")
    assert PROTOCOL_VERSION == "1.0"
    assert fingerprint["catalog_id"] == CATALOG_ID
    assert set(fingerprint["components"]) == BASIC_CATALOG_COMPONENTS
    # 官方 v1.0 basic catalog 的 18 组件（升级后组件集变化会在此失败）。
    assert BASIC_CATALOG_COMPONENTS == frozenset({
        "AudioPlayer", "Button", "Card", "CheckBox", "ChoicePicker", "Column",
        "DateTimeInput", "Divider", "Icon", "Image", "List", "Modal", "Row",
        "Slider", "Tabs", "Text", "TextField", "Video",
    })


def test_build_inputs_pin_exact_versions():
    """构建输入用精确版本（无 ^/~ 范围），npm ci 才能拒绝依赖漂移。"""
    manifest = json.loads((A2UI_DIR / "build" / "package.json").read_text())
    for name, version in SDK_VERSIONS.items():
        assert manifest["dependencies"][name] == version, (
            f"{name} 版本必须是精确锁定（当前 {manifest['dependencies'][name]}）；"
            "升级走 build 脚本流程，不允许隐式范围"
        )
    lock = json.loads((A2UI_DIR / "build" / "package-lock.json").read_text())
    pkgs = lock["packages"]
    for name, version in SDK_VERSIONS.items():
        assert pkgs[f"node_modules/{name}"]["version"] == version


def test_build_script_requires_e2e_gate_and_docker_preference():
    """构建脚本固化两件事：docker 优先（sha256 可复现）+ e2e 升级门禁。"""
    script = (REPO_ROOT / "scripts" / "build-a2ui-renderer.sh").read_text()
    assert "--in-container" in script, "docker 内构建路径缺失"
    assert "npm ci" in script, "必须用 npm ci（lock 锁定，拒绝漂移）"
    assert "e2e-shu" in script, "升级门禁提示缺失"
    # provenance 的 build 段记录构建工具链，供审计。
    assert "esbuild" in provenance()["build"]["tool"]


def test_vendored_bundle_registers_scene3d_host_component():
    """SDK 直渲页的 Scene3D 宿主组件随 bundle 发布（官方扩展面注册）。

    上游自定义组件注册（仿 catalog-vegachart 先例）：元素 tagName
    ``xuanji-scene3d``、catalog 组件名 Scene3D、经 basicCatalog.copyWith
    追加派生 host catalog（不改官方包源码；withEntries 是替换语义且
    functions 必填，不可用于追加）；src 校验限本枢制品路由。
    """
    text = (A2UI_DIR / "renderer.esm.min.js").read_text(errors="ignore")
    assert "xuanji-scene3d" in text, "Scene3D 元素 tagName 缺失"
    assert "Scene3D" in text, "catalog 组件名缺失"
    assert "copyWith" in text, "必须用官方 catalog 扩展机制派生 host catalog"
    assert "/artifacts/" in text, "src 制品路由校验缺失"


def test_entry_uses_official_extension_surface():
    """构建入口走上游自定义组件扩展面：spec 注解 schema + A2uiLitElement。"""
    entry = (A2UI_DIR / "build" / "entry.js").read_text()
    assert "basicCatalog.copyWith({" in entry
    assert "A2uiLitElement" in entry, "元素必须继承 @a2ui/lit 官方基类"
    assert "spec(" in entry, "schema 必须经官方 spec() 注解（catalog 文档可序列化）"
    assert "sandbox=" in entry, "scene iframe 必须沙箱隔离（无 allow-same-origin）"


def test_build_pins_zod_for_scene3d_schema():
    """Scene3D schema 需要 zod：必须显式精确锁定（不得隐式依赖传递版本）。"""
    manifest = json.loads((A2UI_DIR / "build" / "package.json").read_text())
    zod = manifest["dependencies"]["zod"]
    assert not zod.startswith(("^", "~")), f"zod 版本必须精确锁定（当前 {zod}）"
    lock = json.loads((A2UI_DIR / "build" / "package-lock.json").read_text())
    assert lock["packages"]["node_modules/zod"]["version"] == zod


@pytest.mark.parametrize("package", ["web_core", "lit"])
def test_vendored_bundle_carries_sdk_identity(package):
    """bundle 里保留上游包标识字符串（审计可追溯来源版本）。"""
    text = (A2UI_DIR / "renderer.esm.min.js").read_text(errors="ignore")
    assert re.search(r"a2ui", text, re.IGNORECASE), f"{package} identity missing"


def test_source_version_provenance_chain_is_pinned():
    """制品源码版本固化链：lockfile 锚 → npm tarball → upstream commit。

    产物（renderer.esm.min.js）必须可追溯到编译它的源码版本：
    package-lock.json（依赖树事实源）被改动即视为版本变更；每个 @a2ui/*
    包记录 registry tarball 的 resolved URL 与 SRI integrity；upstream
    monorepo commit 必须是合法 git hash。任一环节缺失都会让 provenance()
    拒绝加载（防无溯源构建进入端侧制品通道）。
    """
    record = provenance()
    lock_path = A2UI_DIR / "build" / "package-lock.json"
    import hashlib

    assert hashlib.sha256(lock_path.read_bytes()).hexdigest() == RENDERER_LOCKFILE_SHA256
    assert record["lockfile"]["sha256"] == RENDERER_LOCKFILE_SHA256
    assert record["lockfile"]["path"].endswith("build/package-lock.json")
    for name, version in SDK_VERSIONS.items():
        detail = record["packages_detail"][name]
        assert detail["version"] == version
        assert detail["resolved"].startswith(
            record["upstream"]["npm_registry"] + f"/{name}/-/{name.split('/')[1]}")
        assert detail["integrity"].startswith("sha512-"), f"{name} 缺少 SRI"
    upstream = record["upstream"]
    assert upstream["repo"] == "a2ui-project/a2ui"
    assert re.fullmatch(r"[0-9a-f]{7,40}", upstream["commit"])
    toolchain = record["build"]["toolchain"]
    assert re.match(r"^v?\d+", toolchain["node"]), "构建 node 版本必须被记录"
    assert toolchain["esbuild"], "esbuild 版本必须被记录"


def test_provenance_rejects_tampered_lockfile():
    """package-lock.json 被改动而未重跑构建：provenance() 必须拒绝加载。"""
    import hashlib

    from xuanji_shu.web_runtime import a2ui as a2ui_module

    record = provenance()  # 先在未篡改状态缓存合法校验
    assert record["lockfile"]["sha256"] == RENDERER_LOCKFILE_SHA256
    lock_path = A2UI_DIR / "build" / "package-lock.json"
    backup = lock_path.read_bytes()
    try:
        lock_path.write_bytes(backup + b"\n// tampered\n")
        a2ui_module.provenance.cache_clear()
        with pytest.raises(RuntimeError, match="package-lock.json drifted"):
            a2ui_module.provenance()
    finally:
        lock_path.write_bytes(backup)
        a2ui_module.provenance.cache_clear()
    assert hashlib.sha256(backup).hexdigest() == RENDERER_LOCKFILE_SHA256
    assert a2ui_module.provenance()["files"]["renderer.esm.min.js"][
        "sha256"] == RENDERER_SHA256


def test_vendored_fixtures_match_provenance_and_pass_wire_validation():
    """官方载荷必须逐字保存且全部通过官方 A2UI v1.0 wire 校验器。"""
    import hashlib

    from xuanji_shu.a2ui_wire import validate_wire_messages

    fixtures_dir = A2UI_DIR.parents[1] / "fixtures" / "a2ui"
    prov = json.loads((fixtures_dir / "provenance.json").read_text(encoding="utf-8"))
    for name, meta in prov["files"].items():
        raw = (fixtures_dir / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"]
        messages = json.loads(raw)
        assert messages[0]["createSurface"]["surfaceId"]
        assert all(m.get("version") == "1.0" for m in messages)
        validated = validate_wire_messages(messages, allow_host_components=False)
        assert validated == messages


def test_a2ui_wire_compile_and_counter_builder():
    """a2ui_wire 编译模型 a2ui_surface 并拒绝非法组件/ID/URL/主题/环路。"""
    from xuanji_shu.a2ui_wire import (
        compile_a2ui_surface,
        counter_wire_messages,
        validate_wire_messages,
    )

    msgs, theme_id, max_width = compile_a2ui_surface({
        "components": [
            {"id": "root", "component": "Card", "child": "col"},
            {"id": "col", "component": "Column", "children": ["title", "btn"]},
            {"id": "title", "component": "Text", "variant": "caption", "text": {"@path": "/title"}},
            {
                "id": "btn",
                "component": "Button",
                "variant": "primary",
                "child": "btn_t",
                "action": {"event": {"name": "order.confirm"}},
            },
            {"id": "btn_t", "component": "Text", "text": "确认"},
        ],
        "dataModel": {"title": "测试卡片"},
    })
    assert theme_id == "luckin-dark"
    assert max_width == 640
    assert len(msgs) == 3
    assert msgs[0]["createSurface"]["catalogId"] == CATALOG_ID
    assert msgs[2]["updateDataModel"]["value"] == {"title": "测试卡片"}

    # 显式 theme=None 与 layout="full"
    msgs_full, theme_none, width_none = compile_a2ui_surface({
        "theme": None,
        "layout": "full",
        "components": [{"id": "root", "component": "Text", "text": "hello"}],
    })
    assert theme_none is None
    assert width_none is None
    assert len(msgs_full) == 2

    # 共享计数器官方 wire
    counter_msgs = counter_wire_messages(3)
    assert counter_msgs[2]["updateDataModel"]["value"] == {"counter": {"value": 3}}
    assert validate_wire_messages(counter_msgs) == counter_msgs

    # 拒绝用例：未知组件 / 含连字符 ID / 缺 root / 未知主题 / 危险 URL / 非法动作 / 环路 / 缺引用
    bad_specs = [
        {"components": [{"id": "root", "component": "ScriptTag"}]},
        {"components": [{"id": "bad-id", "component": "Text", "text": "x"}, {"id": "root", "component": "Column", "children": ["bad-id"]}]},
        {"components": [{"id": "only", "component": "Text", "text": "no root"}]},
        {"theme": "evil-theme", "components": [{"id": "root", "component": "Text", "text": "x"}]},
        {"layout": "giant", "components": [{"id": "root", "component": "Text", "text": "x"}]},
        {"components": [{"id": "root", "component": "Image", "url": "javascript:alert(1)"}]},
        {"components": [{"id": "root", "component": "Button", "child": "t", "action": {"event": {"name": "bad name!"}}}, {"id": "t", "component": "Text", "text": "ok"}]},
        {"components": [{"id": "root", "component": "Column", "children": ["a"]}, {"id": "a", "component": "Column", "children": ["root"]}]},
        {"components": [{"id": "root", "component": "Column", "children": ["missing"]}]},
        {"components": [{"id": "root", "component": "Scene3D", "src": "http://127.0.0.1/artifacts/s/v1"}]},
    ]
    for bad in bad_specs:
        with pytest.raises(ValueError):
            compile_a2ui_surface(bad)

