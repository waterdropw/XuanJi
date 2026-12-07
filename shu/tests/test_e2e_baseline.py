"""Offline baseline regressions: import the driver without running its main."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
MODEL_CONFIG = {"name": "AnthropicProvider", "model": "test-model", "max_tokens": 131072,
                "timeout_seconds": 60.0, "max_concurrency": 2,
                "thinking_disabled": False, "endpoint_sha256": "c" * 64}


@pytest.fixture
def driver(monkeypatch):
    # Tests never consume inherited real-model settings or start any process.
    for name in ("SHU_IDLE_SECONDS", "SHU_SOAK_SECONDS", "SHU_E2E_TIMEOUT",
                 "SHU_RESTART_CHECKS", "SHU_AGENT_REQUIRED"):
        monkeypatch.delenv(name, raising=False)
    spec = importlib.util.spec_from_file_location(
        "e2e_baseline_driver", ROOT / "scripts/e2e-shu-driver.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_versioned_spec_preserves_all_thresholds(driver):
    assert driver.SPEC["schema_version"] == 1
    assert driver.SPEC["scope"] == "session_surface_dual_qemu"
    assert driver.SPEC["resolution"] == [1280, 800]
    assert driver.RASTER_TOLERANCE == {
        "max_changed_pixels": 8, "max_changed_ratio": 0.00005,
        "max_channel_delta": 128, "max_total_channel_delta": 768,
        "low_delta_max_changed_pixels": 384,
        "low_delta_max_changed_ratio": 0.00075,
        "low_delta_max_channel_delta": 32,
        "low_delta_max_total_channel_delta": 6144,
        "lsb_max_changed_pixels": 8192,
        "lsb_max_changed_ratio": 0.008,
        "lsb_max_total_channel_delta": 16384,
        "glyph_aa_max_changed_pixels": 4096,
        "glyph_aa_max_changed_ratio": 0.004,
        "glyph_aa_max_channel_delta": 64,
        "glyph_aa_max_total_channel_delta": 16384,
    }
    assert driver.REPORT["raster_tolerance"] is driver.SPEC["raster_tolerance"]
    assert "golden" not in driver.SPEC and "device_id" not in driver.SPEC
    shell = (ROOT / "scripts/e2e-shu.sh").read_text()
    assert 'assert report["raster_tolerance"] == spec["raster_tolerance"]' in shell


def test_streaming_identity_and_missing_file(driver, tmp_path):
    path = tmp_path / "image"
    content = b"baseline\x00" * (1 << 18)
    path.write_bytes(content)
    assert driver.file_identity(path) == {
        "present": True, "sha256": hashlib.sha256(content).hexdigest(),
        "size": len(content),
    }
    assert driver.file_identity(tmp_path / "missing", optional=True) == {"present": False}
    with pytest.raises(FileNotFoundError):
        driver.file_identity(tmp_path / "missing")


@pytest.fixture
def provenance(driver, tmp_path, monkeypatch):
    for name in ("Image", "rootfs.ext2", "data.ext4"):
        path = tmp_path / "images" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(name.encode())
    for name in ("scripts/e2e-baseline.json", "shu/uv.lock"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    config = tmp_path / ".config"
    config.write_bytes(b"BR2_aarch64=y\n")
    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    (tmp_path / "agent.log").write_text("model provider configured " + json.dumps(MODEL_CONFIG) + "\n")
    monkeypatch.setattr(driver, "git_identity", lambda path: {
        "commit": "a" * 40, "tags": ["test-tag"], "dirty": path == tmp_path,
    })
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-secret-do-not-record")
    monkeypatch.setenv("SHU_HOST_TARGET", "synthetic-private-endpoint")
    return driver.collect_provenance(
        root=tmp_path, images=tmp_path / "images", output_config=config,
        docker_image_id="sha256:" + "b" * 64)


def test_provenance_hashes_and_safe_allowlist(driver, provenance):
    assert set(provenance["images"]) == {"Image", "rootfs.ext2", "data.ext4"}
    for name, identity in provenance["images"].items():
        assert identity["sha256"] == hashlib.sha256(name.encode()).hexdigest()
        assert identity["size"] == len(name)
    assert provenance["spec"] == driver.file_identity(ROOT / "scripts/e2e-baseline.json")
    assert provenance["uv_lock"] == driver.file_identity(ROOT / "shu/uv.lock")
    assert provenance["output_config"]["sha256"] == hashlib.sha256(b"BR2_aarch64=y\n").hexdigest()
    assert provenance["repository"]["dirty"] is True
    assert provenance["buildroot"]["tags"] == ["test-tag"]
    assert provenance["runtime"]["resolution"] == [1280, 800]
    assert any(name.endswith("index.html") for name in provenance["source_files"])
    assert any(name.endswith("wqy-zenhei.hash") for name in provenance["source_files"])
    serialized = json.dumps(provenance)
    assert "synthetic-secret" not in serialized
    assert "synthetic-private-endpoint" not in serialized
    assert "OPENAI_API_KEY" not in serialized


def test_rows_retries_transient_cross_container_database_errors(driver, monkeypatch):
    """DELETE 日志在提交窗口内可能被跨容器读端看成中间态，应短重试而非失败。"""
    calls = []

    def flaky(uri, sql, args):
        calls.append(sql)
        if len(calls) < 3:
            raise driver.sqlite3.DatabaseError("database disk image is malformed")
        return ["ok"]

    monkeypatch.setattr(driver, "_read_rows", flaky)
    assert driver.rows("SELECT 1") == ["ok"]
    assert len(calls) == 3


def test_page_view_src_extracts_nested_src(driver):
    ui = {"surfaceId": "main", "catalogId": "xuanji/display@1", "components": [
        {"id": "root", "component": {"type": "Column", "children": ["t1", "pv1"]}},
        {"id": "t1", "component": {"type": "Text", "text": "summary"}},
        {"id": "pv1", "component": {"type": "PageView",
                                    "src": "http://10.0.2.2:8000/a/v1"}}]}
    assert driver.page_view_src(ui) == "http://10.0.2.2:8000/a/v1"
    assert driver.page_view_src({"surfaceId": "main", "catalogId": "xuanji/display@1",
                                 "components": [
                                     {"id": "t", "component":
                                      {"type": "Text", "text": "x"}}]}) is None
    assert driver.page_view_src(None) is None


def test_rows_uses_host_reader_when_configured(driver, monkeypatch):
    """e2e 经宿主读端取 DB 真值（跨容器直读会撞提交窗口）。"""
    monkeypatch.setattr(driver, "DB_READ_URL", "http://host.docker.internal:9")
    seen = []
    monkeypatch.setattr(driver, "_read_rows_http",
                        lambda sql, args: seen.append((sql, args)) or ["ok"])
    assert driver.rows("SELECT 1", (7,)) == ["ok"]
    assert seen == [("SELECT 1", (7,))]


def test_db_reader_accepts_only_read_only_queries():
    spec = importlib.util.spec_from_file_location(
        "e2e_db_reader", ROOT / "scripts/e2e-shu-db-read.py")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    assert reader.read_only_sql("SELECT * FROM surface_views")
    assert reader.read_only_sql("  with a as (select 1) select * from a")
    for bad in ("DELETE FROM surface_views", "PRAGMA journal_mode=DELETE",
                "SELECT 1; DELETE FROM surface_views", "", None, 42):
        assert not reader.read_only_sql(bad)


def test_rows_surfaces_persistent_database_damage(driver, monkeypatch):
    monkeypatch.setattr(driver, "DB_READ_RETRY_SECONDS", 0.0)

    def broken(uri, sql, args):
        raise driver.sqlite3.DatabaseError("malformed")

    monkeypatch.setattr(driver, "_read_rows", broken)
    with pytest.raises(driver.sqlite3.DatabaseError):
        driver.rows("SELECT 1")


def test_gl_display_mode_selection(driver):
    # macOS Docker：无 DISPLAY、无 render node → gtk,gl=on（驱动自管 Xvfb）
    assert driver.gl_display_mode({}, has_render_node=False) == "gtk,gl=on"
    # 无头 Linux 有 render node → egl-headless
    assert driver.gl_display_mode({}, has_render_node=True) == "egl-headless"
    # 有桌面会话优先 gtk
    assert driver.gl_display_mode(
        {"DISPLAY": ":0"}, has_render_node=True) == "gtk,gl=on"
    # 显式覆盖优先于自动选择
    assert driver.gl_display_mode(
        {"SHU_GL_DISPLAY": "egl-headless"}, has_render_node=False) == "egl-headless"


def test_qemu_runtime_env_overrides_are_validated(driver):
    assert driver.qemu_runtime_from_env({}) == {
        "accelerator": "tcg", "machine": "virt", "cpu": "cortex-a57",
        "smp": 4, "memory_mib": 1024}
    runtime = driver.qemu_runtime_from_env({
        "SHU_QEMU_ACCEL": "KVM", "SHU_QEMU_SMP": "2",
        "SHU_QEMU_MEMORY_MIB": "2048"})
    assert (runtime["accelerator"], runtime["smp"],
            runtime["memory_mib"]) == ("kvm", 2, 2048)
    for env in ({"SHU_QEMU_ACCEL": "hax"}, {"SHU_QEMU_SMP": "0"},
                {"SHU_QEMU_SMP": "33"}, {"SHU_QEMU_SMP": "two"},
                {"SHU_QEMU_MEMORY_MIB": "128"},
                {"SHU_QEMU_MEMORY_MIB": "8193"}):
        with pytest.raises(ValueError):
            driver.qemu_runtime_from_env(env)


def test_manifest_matches(driver, provenance, tmp_path):
    path = tmp_path / "previous.json"
    previous = copy.deepcopy(provenance)
    previous["repository"] = {"commit": "different", "dirty": False, "tags": []}
    previous["buildroot"] = {"commit": "different", "dirty": True, "tags": []}
    path.write_text(json.dumps({"result": "passed", "provenance": previous,
                                "devices": [{"device_id": "dynamic"}]}))
    result = driver.validate_manifest(provenance, path)
    assert result["result"] == "passed"
    assert result["manifest"] == driver.file_identity(path)
    assert set(result["validated"]) == {"spec", "docker_image_id", "images", "source_files", "uv_lock", "model_provider"}


@pytest.mark.parametrize("key", ["Image", "rootfs.ext2", "data.ext4", "spec",
                                 "docker_image_id", "source_files", "uv_lock", "model_provider"])
def test_manifest_mismatch_fails(driver, provenance, tmp_path, key):
    previous = copy.deepcopy(provenance)
    if key in previous["images"]:
        previous["images"][key]["sha256"] = "0" * 64
    elif key in {"spec", "uv_lock"}:
        previous[key]["sha256"] = "0" * 64
    elif key == "model_provider":
        previous[key]["max_tokens"] = 8192
    elif key == "source_files":
        previous[key]["shu/src/xuanji_shu/app.py"] = {
            "present": True, "sha256": "0" * 64, "size": 1}
    else:
        previous[key] = "sha256:" + "0" * 64
    path = tmp_path / "previous.json"
    path.write_text(json.dumps({"result": "passed", "provenance": previous}))
    with pytest.raises(AssertionError, match="baseline manifest mismatch"):
        driver.validate_manifest(provenance, path)


@pytest.mark.parametrize("payload", [{"result": "passed"},
                                     {"result": "passed", "provenance": {}},
                                     {"result": "passed", "provenance": None}])
def test_manifest_missing_provenance_fails(driver, provenance, tmp_path, payload):
    path = tmp_path / "previous.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(AssertionError):
        driver.validate_manifest(provenance, path)


@pytest.mark.parametrize("result", [None, "running", "failed", "captured"])
def test_manifest_report_must_have_passed(driver, provenance, tmp_path, result):
    path = tmp_path / "previous.json"
    path.write_text(json.dumps({"result": result, "provenance": provenance}))
    with pytest.raises(AssertionError, match="report was not passed"):
        driver.validate_manifest(provenance, path)


def test_missing_or_invalid_manifest_never_falls_back(driver, provenance, tmp_path):
    path = tmp_path / "previous.json"
    with pytest.raises(FileNotFoundError):
        driver.validate_manifest(provenance, path)
    path.write_text("not JSON")
    with pytest.raises(json.JSONDecodeError):
        driver.validate_manifest(provenance, path)


def test_wrong_resolution_rejected_before_pixels(driver, tmp_path, monkeypatch):
    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    qmp = object.__new__(driver.Qmp)
    qmp.name = "test"
    monkeypatch.setattr(driver.Qmp, "cmd", lambda *args: None)
    (tmp_path / "test-frame.ppm").write_bytes(b"P6\n800 600\n255\n")
    with pytest.raises(AssertionError, match="resolution differs"):
        qmp.shot("frame")


def test_manifest_validation_precedes_any_qemu():
    # Do not invoke main: assert startup ordering without creating a runtime.
    source = (ROOT / "scripts/e2e-shu-driver.py").read_text().split("def main():", 1)[1]
    assert source.index("collect_provenance()") < source.index("validate_manifest(")
    assert source.index("validate_manifest(") < source.index("relay = Relay()")
    assert source.index("validate_manifest(") < source.index("device.start()")


def test_source_identity_covers_code_and_excludes_other_files(driver, provenance, tmp_path):
    common = "buildroot-external/board/xuanji/common"
    shell = f"{common}/rootfs-overlay/usr/share/xuanji/shell"
    included = [
        "shu/src/xuanji_shu/app.py", "shu/src/xuanji_shu/agent_runtime.py",
        "shu/src/xuanji_shu/nested/module.py", "scripts/e2e-shu-driver.py",
        "scripts/e2e-shu.sh", "scripts/e2e-shu-extra.py",
        "scripts/e2e-baseline.json", f"{common}/S45xuanji-bootstrap",
        f"{common}/S50cog", f"{common}/cog-supervisor", f"{common}/xuanji-discovery",
        f"{shell}/index.html", f"{shell}/app.js", f"{shell}/style.css",
        f"{shell}/cgi-bin/diagnostics",
        "buildroot-external/patches/cog/0.18.5/050-restricted-display-power-bridge.patch",
    ]
    excluded = [
        "shu/src/xuanji_shu/credentials.json", "shu/src/xuanji_shu/.private/hidden.py",
        "shu/src/xuanji_shu/__pycache__/cached.py", "shu/tests/other.py",
        "scripts/e2e-shu-secret.json", "scripts/unrelated.py",
        f"{common}/rauc-dev.key", f"{shell}/credentials.json",
        f"{shell}/cgi-bin/credentials", "buildroot-external/patches/cog/secret.key",
        "private/credentials.py",
    ]
    for name in included + excluded:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name != "scripts/e2e-baseline.json":
            path.write_text("synthetic-private-content-not-in-report")
    # Symlink files and directories must not escape even the allowed trees.
    (tmp_path / "shu/src/xuanji_shu/link.py").symlink_to(tmp_path / "private/credentials.py")
    (tmp_path / "shu/src/xuanji_shu/linked").symlink_to(tmp_path / "private", target_is_directory=True)
    before = driver.collect_provenance(
        tmp_path, tmp_path / "images", tmp_path / ".config", provenance["docker_image_id"])
    identities = before["source_files"]
    assert set(included) <= identities.keys()
    assert not set(excluded) & identities.keys()
    assert not any("/link" in name for name in identities)
    for name in included:
        assert identities[name] == driver.file_identity(tmp_path / name)
    assert "synthetic-private-content" not in json.dumps(before)
    assert list(identities) == sorted(identities)
    source = tmp_path / "shu/src/xuanji_shu/app.py"
    source.write_text("changed server code")
    after = driver.collect_provenance(
        tmp_path, tmp_path / "images", tmp_path / ".config", provenance["docker_image_id"])
    assert before["repository"]["dirty"] == after["repository"]["dirty"] is True
    assert identities["shu/src/xuanji_shu/app.py"] != after["source_files"]["shu/src/xuanji_shu/app.py"]


def full_screen(pixels, width=1024, height=768, bounds=None):
    pixels = bytes(pixels)
    assert len(pixels) == width * height * 3
    return {"width": width, "height": height, "crop": pixels,
            "crop_bounds": bounds if bounds is not None else [0, 0, width, height],
            "sha256": hashlib.sha256(pixels).hexdigest()}


def draw_chinese_glyph(pixels, character, x=100, y=100):
    # Deterministic 24x24 stroke raster for 中 / 田: no font/network dependency.
    # The box, vertical stem and horizontal bar give a complete glyph change,
    # rather than relying on a single differing pixel or a golden screenshot.
    for row in range(24):
        for column in range(24):
            box = (4 <= row < 20 and column in (3, 4, 19, 20)) or (
                3 <= column <= 20 and row in (4, 5, 18, 19))
            vertical = column in (11, 12) and (
                character == "中" or 4 <= row < 20)
            horizontal = character == "田" and row in (11, 12) and 3 <= column <= 20
            if box or vertical or horizontal:
                index = ((y + row) * 1024 + x + column) * 3
                pixels[index:index + 3] = bytes((16, 16, 16))


@pytest.mark.parametrize("count,delta,matched", [
    (0, 0, "exact"), (4, 64, "sparse_aa"), (128, 8, "low_delta_aa"),
    # ±1 LSB 合成器抖动（GL/Xvfb 截图）：像素数可大，但幅度必须为 1
    (1000, 1, "lsb_noise"),
    # 两次全新绘制的字形 AA 差异（有界面积内 ≤64）
    (100, 40, "glyph_aa"),
])
def test_full_screen_comparator_accepts_bounded_micro_noise(driver, count, delta, matched):
    expected = bytearray((128, 128, 128)) * (1024 * 768)
    draw_chinese_glyph(expected, "中")
    actual = bytearray(expected)
    for index in range(count):
        actual[(600 * 1024 + 100 + index) * 3] += delta
    result = driver.compare_crops(full_screen(actual), full_screen(expected))
    assert result["dimensions_match"] is True
    assert result["equivalent"] is True
    assert result["matched_tolerance"] == matched
    assert result["changed_pixels"] == count
    assert result["total_channel_delta"] == count * delta


@pytest.mark.parametrize("change", ["chinese_glyph", "large_region", "one_pixel_shift"])
def test_full_screen_comparator_rejects_business_changes(driver, change):
    expected = bytearray((128, 128, 128)) * (1024 * 768)
    draw_chinese_glyph(expected, "中")
    if change == "chinese_glyph":
        actual = bytearray((128, 128, 128)) * (1024 * 768)
        draw_chinese_glyph(actual, "田")
    elif change == "one_pixel_shift":
        actual = bytearray((128, 128, 128)) * (1024 * 768)
        draw_chinese_glyph(actual, "中", x=101)
    else:
        actual = bytearray(expected)
        for row in range(300, 400):
            start = (row * 1024 + 200) * 3
            # Even a low-amplitude change over a large area is not AA noise.
            actual[start:start + 200 * 3] = bytes((129, 129, 129)) * 200
    result = driver.compare_crops(full_screen(actual), full_screen(expected))
    assert result["dimensions_match"] is True
    assert result["equivalent"] is False
    assert result["matched_tolerance"] is None
    assert result["changed_pixels"] > 8


@pytest.mark.parametrize("width,height,bounds", [
    (800, 600, None), (768, 1024, None),
    (1024, 768, [1, 0, 1025, 768]), (1024, 768, [0, 1, 1024, 769]),
])
def test_full_screen_comparator_rejects_resolution_or_crop_position(driver, width, height, bounds):
    expected = full_screen(bytes((128, 128, 128)) * (1024 * 768))
    actual = full_screen(bytes((128, 128, 128)) * (width * height), width, height, bounds)
    result = driver.compare_crops(actual, expected)
    assert result["dimensions_match"] is False
    assert result["equivalent"] is False


@pytest.mark.parametrize("count,delta", [
    (9, 65), (8193, 1), (5000, 2), (1, 129), (8, 100), (300, 60)])
def test_full_screen_comparator_rejects_noise_over_budget(driver, count, delta):
    expected = bytes((0, 0, 0)) * (1024 * 768)
    actual = bytearray(expected)
    for index in range(count):
        actual[index * 3] = delta
    result = driver.compare_crops(full_screen(actual), full_screen(expected))
    assert result["equivalent"] is False
    assert result["matched_tolerance"] is None


@pytest.fixture
def agent_case(driver, tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    monkeypatch.setattr(driver, "AGENT_REQUIRED", "0")
    driver.REPORT["provenance"] = {"model_provider": dict(MODEL_CONFIG)}
    state = {"session_id": "test-session", "view_rev": 3,
             "ui": {"component": "TextPanel", "props": {
                 "text": "模型解释：服务暂时不可用是提示语，而非本次请求失败。"}, "children": []}}
    decision = {"name": "AnthropicProvider", "model": "test-model", "run_id": "test-run",
                "session_id": state["session_id"], "http_status": 200,
                "ui_sha256": hashlib.sha256(json.dumps(
                    state["ui"], ensure_ascii=False, sort_keys=True,
                    separators=(",", ":")).encode()).hexdigest()}
    for name in ("agent.log", "shu.log"):
        (tmp_path / name).write_text("")
    offsets = driver.agent_log_offsets()

    def success(item=None):
        with (tmp_path / "agent.log").open("a") as stream:
            stream.write("model decision verified " + json.dumps(item or decision) + "\n")
            stream.write('POST /v1/agent/decide HTTP/1.1" 200 OK\n')

    def failure():
        with (tmp_path / "agent.log").open("a") as stream:
            stream.write('model provider AnthropicProvider request failed with TimeoutError\n'
                         'POST /v1/agent/decide HTTP/1.1" 503 Service Unavailable\n'
                         'failed with AgentUnavailable; refusing to answer\n')
        (tmp_path / "shu.log").write_text(
            "agent decision failed with AgentUnavailable; showing the error UI\n")

    def immediate_wait(label, probe, predicate=bool, timeout=None):
        assert timeout == 10
        result = probe()
        if not predicate(result):
            raise TimeoutError(label)
        return result

    monkeypatch.setattr(driver, "wait_for", immediate_wait)
    return SimpleNamespace(driver=driver, state=state, decision=decision, offsets=offsets,
                           device=SimpleNamespace(device_id="test-device"),
                           success=success, failure=failure)


def test_real_agent_answer_containing_notice_is_success(agent_case):
    case = agent_case
    case.success()
    assert case.driver.classify_agent_response(case.device, case.state, "touch", case.offsets) is False
    item = case.driver.REPORT["agent_interactions"][0]
    assert item["result"] == "real_agent_response"
    assert item["ai_answer_verified"] is True
    assert item["dependency_evidence"]["http_status"] == 200
    assert "external_dependency_status" not in case.driver.REPORT


@pytest.mark.parametrize("invalid", ["missing", "stale", "session", "ui_hash", "status", "no_http200"])
def test_agent_missing_or_unmatched_success_evidence_cannot_pass(agent_case, invalid):
    case = agent_case
    if invalid == "stale":
        case.success()
        case.offsets = case.driver.agent_log_offsets()
    elif invalid in {"session", "ui_hash", "status"}:
        decision = copy.deepcopy(case.decision)
        decision[{"session": "session_id", "ui_hash": "ui_sha256", "status": "http_status"}[invalid]] = (
            503 if invalid == "status" else "incorrect")
        case.success(decision)
    elif invalid == "no_http200":
        case.success()
        path = case.driver.ARTIFACTS / "agent.log"
        path.write_text(path.read_text().split('POST /v1/agent/decide', 1)[0])
    with pytest.raises(TimeoutError):
        case.driver.classify_agent_response(case.device, case.state, "touch", case.offsets)
    assert not case.driver.REPORT.get("agent_interactions")


def test_agent_dual_fresh_evidence_fails_ambiguous(agent_case):
    case = agent_case
    case.success()
    case.failure()
    with pytest.raises(AssertionError, match="ambiguous Agent response"):
        case.driver.classify_agent_response(case.device, case.state, "touch", case.offsets)
    assert not case.driver.REPORT.get("agent_interactions")


def test_agent_fresh_503_notice_is_controlled_degradation(agent_case):
    case = agent_case
    case.failure()
    assert case.driver.classify_agent_response(case.device, case.state, "wake", case.offsets) is True
    item = case.driver.REPORT["agent_interactions"][0]
    assert item["result"] == "wake_controlled_degradation"
    assert item["ai_answer_verified"] is False
    assert item["dependency_evidence"]["http_status"] == 503


def test_agent_503_without_error_ui_cannot_pass(agent_case):
    case = agent_case
    case.state["ui"]["props"]["text"] = "普通答复"
    case.failure()
    with pytest.raises(TimeoutError):
        case.driver.classify_agent_response(case.device, case.state, "touch", case.offsets)
    assert not case.driver.REPORT.get("agent_interactions")


@pytest.fixture
def source_guard(driver, tmp_path, monkeypatch):
    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    path = tmp_path / "shu/src/xuanji_shu/cli.py"
    path.parent.mkdir(parents=True)
    path.write_text("# synthetic service code\n")
    sources = driver.source_identities(tmp_path)
    (tmp_path / "source-start.json").write_text(json.dumps(sources))
    for role in ("shu", "agent"):
        event = {"role": role, "files": {"cli.py": sources["shu/src/xuanji_shu/cli.py"]["sha256"]}}
        (tmp_path / f"{role}.log").write_text("service source identity " + json.dumps(event) + "\n")
    return sources


def test_source_start_and_end_match_loaded_service_hashes(driver, source_guard, tmp_path):
    assert set(driver.validate_source_start(source_guard)) == {"shu", "agent"}
    assert driver.validate_source_end(source_guard, tmp_path) == {"result": "passed"}
    assert {"shu/pyproject.toml", "Makefile", "scripts/test-shell.js"} <= source_guard.keys()


@pytest.mark.parametrize("change", ["modify", "add", "delete"])
def test_end_source_changes_fail(driver, source_guard, tmp_path, change):
    path = tmp_path / "shu/src/xuanji_shu/cli.py"
    if change == "modify":
        path.write_text("# changed\n")
    elif change == "add":
        path.with_name("new_module.py").write_text("# added\n")
    else:
        path.unlink()
    with pytest.raises(AssertionError, match="source bytes changed during acceptance"):
        driver.validate_source_end(source_guard, tmp_path)


def test_start_snapshot_change_fails(driver, source_guard, tmp_path):
    (tmp_path / "source-start.json").write_text("{}")
    with pytest.raises(AssertionError, match="between host startup"):
        driver.validate_source_start(source_guard)


@pytest.mark.parametrize("failure", ["missing", "hash", "role", "traversal", "invalid_json", "restart"])
def test_invalid_loaded_service_sources_fail(driver, source_guard, tmp_path, failure):
    path = tmp_path / "agent.log"
    if failure == "missing":
        path.write_text("")
    elif failure == "invalid_json":
        path.write_text("service source identity synthetic-secret\n")
    else:
        event = json.loads(path.read_text().split("service source identity ", 1)[1])
        original = path.read_text()
        if failure in {"hash", "restart"}:
            event["files"]["cli.py"] = "0" * 64
        elif failure == "role":
            event["role"] = "shu"
        else:
            event["files"] = {"../cli.py": "0" * 64}
        path.write_text((original if failure == "restart" else "") +
                        "service source identity " + json.dumps(event) + "\n")
    with pytest.raises(AssertionError) as error:
        driver.validate_source_start(source_guard)
    assert "synthetic-secret" not in str(error.value)


def test_source_guards_wrap_acceptance_pass():
    text = (ROOT / "scripts/e2e-shu-driver.py").read_text().split("def main():", 1)[1]
    assert text.index("validate_source_start(") < text.index("device.start()")
    assert text.index("validate_source_end(") < text.index('REPORT["result"] = "passed"')
    shell = (ROOT / "scripts/e2e-shu.sh").read_text()
    assert shell.index('source-start.json') < shell.index('"$ROOT/shu/.venv/bin/xuanji-agent"')


def test_model_configuration_preserves_actual_128k_budget(provenance):
    assert provenance["model_provider"] == MODEL_CONFIG
    assert provenance["model_provider"]["max_tokens"] == 131072


@pytest.mark.parametrize("field,value", [
    ("name", "OfflineProvider"), ("name", []), ("model", ""),
    ("max_tokens", 0), ("max_tokens", 131073), ("max_tokens", True),
    ("max_concurrency", 33), ("max_concurrency", 0),
    ("timeout_seconds", 0), ("timeout_seconds", float("nan")),
    ("timeout_seconds", float("inf")), ("timeout_seconds", "60"),
    ("thinking_disabled", "false"), ("endpoint_sha256", "raw-private-endpoint"),
    ("api_key", "synthetic-secret"),
])
def test_model_configuration_rejects_invalid_fields(driver, tmp_path, monkeypatch, field, value):
    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    config = {**MODEL_CONFIG, field: value}
    (tmp_path / "agent.log").write_text("model provider configured " + json.dumps(config) + "\n")
    with pytest.raises(AssertionError) as error:
        driver.configured_model_provider()
    assert "synthetic-secret" not in str(error.value)
    assert "raw-private-endpoint" not in str(error.value)


@pytest.mark.parametrize("mode", ["missing", "offline", "duplicate", "mixed", "invalid_json"])
def test_model_configuration_missing_or_ambiguous_fails_strict(driver, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    event = "model provider configured " + json.dumps(MODEL_CONFIG) + "\n"
    if mode != "missing":
        text = {"offline": "model provider offline\n", "duplicate": event * 2,
                "mixed": event + "model provider offline\n",
                "invalid_json": "model provider configured synthetic-secret\n"}[mode]
        (tmp_path / "agent.log").write_text(text)
    with pytest.raises(AssertionError) as error:
        driver.configured_model_provider()
    assert "synthetic-secret" not in str(error.value)


@pytest.mark.parametrize("missing", [True, False])
def test_optional_offline_model_is_null(driver, tmp_path, monkeypatch, missing):
    monkeypatch.setattr(driver, "ARTIFACTS", tmp_path)
    monkeypatch.setattr(driver, "AGENT_REQUIRED", "0")
    if not missing:
        (tmp_path / "agent.log").write_text("model provider offline\n")
    assert driver.configured_model_provider() is None


@pytest.mark.parametrize("field,value", [("max_tokens", 8192), ("timeout_seconds", 20.0),
                                         ("max_concurrency", 1), ("thinking_disabled", True),
                                         ("endpoint_sha256", "d" * 64)])
def test_manifest_rejects_model_budget_or_identity_change(driver, provenance, tmp_path, field, value):
    previous = copy.deepcopy(provenance)
    previous["model_provider"][field] = value
    path = tmp_path / "previous.json"
    path.write_text(json.dumps({"result": "passed", "provenance": previous}))
    with pytest.raises(AssertionError, match="manifest mismatch: model_provider"):
        driver.validate_manifest(provenance, path)


@pytest.mark.parametrize("change", ["model", "name", "offline"])
def test_success_requires_same_configured_provider_model(agent_case, change):
    case = agent_case
    case.success()
    config = case.driver.REPORT["provenance"]["model_provider"]
    if change == "offline":
        case.driver.REPORT["provenance"]["model_provider"] = None
    else:
        config[change] = "different-model" if change == "model" else "OpenAICompatibleProvider"
    with pytest.raises(AssertionError, match="configured"):
        case.driver.classify_agent_response(case.device, case.state, "touch", case.offsets)
    assert not case.driver.REPORT.get("agent_interactions")


def test_git_commit_tag_and_dirty_identity(driver, tmp_path, monkeypatch):
    from types import SimpleNamespace

    def run(command, **kwargs):
        assert kwargs == {"check": True, "capture_output": True, "text": True}
        assert command[:5] == ["git", "-c", f"safe.directory={tmp_path.resolve()}",
                               "-C", str(tmp_path.resolve())]
        assert "config" not in command and "*" not in command
        if "rev-parse" in command:
            value = "a" * 40 + "\n"
        elif "tag" in command:
            value = "2026.08.2\n"
        else:
            assert "--porcelain" in command
            value = " M Makefile\n"
        return SimpleNamespace(stdout=value)

    monkeypatch.setattr(driver.subprocess, "run", run)
    assert driver.git_identity(tmp_path) == {
        "commit": "a" * 40, "tags": ["2026.08.2"], "dirty": True,
    }


def test_git_failure_never_exposes_stderr(driver, tmp_path, monkeypatch, capsys):
    def run(command, **kwargs):
        assert kwargs["capture_output"] is True
        raise driver.subprocess.CalledProcessError(
            128, command, stderr="synthetic-private-configuration-secret")

    monkeypatch.setattr(driver.subprocess, "run", run)
    with pytest.raises(RuntimeError, match=r"Git identity read failed \(exit 128\)") as error:
        driver.git_identity(tmp_path)
    assert "synthetic-private" not in str(error.value)
    assert error.value.__suppress_context__ is True
    output = capsys.readouterr()
    assert output.out == output.err == ""


@pytest.mark.parametrize("runtime", [
    {"accelerator": "tcg", "machine": "virt", "cpu": "cortex-a57", "smp": 4, "memory_mib": 1024},
    {"accelerator": "tcg", "machine": "virt", "cpu": "test-cpu", "smp": 2, "memory_mib": 512},
])
def test_provenance_and_launch_flags_share_runtime(driver, provenance, tmp_path, monkeypatch, runtime):
    monkeypatch.setattr(driver, "QEMU_RUNTIME", runtime)
    report = driver.collect_provenance(
        tmp_path, tmp_path / "images", tmp_path / ".config", provenance["docker_image_id"])
    args = driver.qemu_runtime_args()
    for key, flag in (("accelerator", "-accel"), ("machine", "-machine"),
                      ("cpu", "-cpu"), ("smp", "-smp"), ("memory_mib", "-m")):
        assert report["runtime"][key] == runtime[key]
        assert args[args.index(flag) + 1] == str(report["runtime"][key])
    # Assert actual launch consumes the shared arguments; do not start QEMU.
    import inspect
    assert "*qemu_runtime_args()" in inspect.getsource(driver.Device.start)


def test_interaction_markers_parse_from_console_output(driver):
    text = (
        "CONSOLE: XUANJI_PAGE_READY\n"
        "CONSOLE: XUANJI_EXPLODE:0\n"
        "CONSOLE: XUANJI_CONTROL:explode:10,20,30,40\n"
        "CONSOLE: XUANJI_PICK:core\n"
        "CONSOLE: XUANJI_PANEL:core\n"
        "CONSOLE: XUANJI_PART:cap:320,180\n"
    )
    assert driver.parse_interaction_markers(text) == [
        {"type": "ready"},
        {"type": "explode", "value": 0},
        {"type": "control", "name": "explode",
         "rect": {"x": 10, "y": 20, "width": 30, "height": 40}},
        {"type": "pick", "part_id": "core"},
        {"type": "panel", "part_id": "core"},
        {"type": "part", "part_id": "cap", "x": 320, "y": 180},
    ]


def test_malformed_interaction_markers_are_ignored(driver):
    text = (
        "XUANJI_EXPLODE:2\n"
        "XUANJI_PICK:\n"
        "XUANJI_PANEL:BAD_ID\n"
        "XUANJI_PART:cap:1\n"
        "XUANJI_CONTROL:explode:1,2\n"
        "XUANJI_UNKNOWN\n"
        "unrelated console output\n"
    )
    assert driver.parse_interaction_markers(text) == []


def test_control_screen_point_maps_iframe_content_box(driver):
    bounds = {"x": 304, "y": 200, "width": 672, "height": 448}
    rect = {"x": 10, "y": 20, "width": 100, "height": 40}
    assert driver.control_screen_point(rect, bounds) == (364, 240)


@pytest.mark.parametrize("rect,bounds", [
    ({"x": 0, "y": 0, "width": 0, "height": 10}, {"x": 0, "y": 0, "width": 100, "height": 100}),
    ({"x": 0, "y": 0, "width": 10, "height": 10}, {"x": 0, "y": 0, "width": 0, "height": 100}),
    ({"x": 0, "y": 0, "width": 10, "height": 10}, {"x": "0", "y": 0, "width": 10, "height": 10}),
])
def test_control_screen_point_rejects_invalid_rectangles(driver, rect, bounds):
    with pytest.raises(AssertionError):
        driver.control_screen_point(rect, bounds)


def test_font_codepoints_ignores_interleaved_serial_console_noise(driver):
    text = (
        "[    7.792083] ReceiveQueue[291]: memfd_create() called without MFD_EXEC\n"
        "20-7f a1-ff 4e00-9fff\n"
    )
    points = driver.font_codepoints(text)
    assert 0x20 in points and 0x7F in points
    assert 0x4E00 in points and 0x9FFF in points
