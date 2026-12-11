#!/usr/bin/env python3
"""Real dual-QEMU Shu acceptance; no inspector/CDP or synthetic device traffic.

SQLite is read-only server truth. Business screenshots cover the full screen;
fallback animation is not a valid business frame. Diagnostics come from the real
WS/render paths; missing instrumentation is an error, not a skipped PASS.
"""
import glob
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import traceback
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HOST_TARGET = os.environ.get("SHU_HOST_TARGET", "host.docker.internal:8000")
IMAGES = Path(os.environ.get("SHU_IMAGES", "/output/images"))
ARTIFACTS = Path(os.environ.get("SHU_ARTIFACTS", "/artifacts"))
DB_PATH = os.environ.get("SHU_DB_PATH", "/state/shu.db")
# Host-side consistent reader (scripts/e2e-shu-db-read.py). Bind-mount DB
# reads race in-place commits; the host reader shares the writer's locking
# domain. Absent in unit tests, where the direct file read is used.
DB_READ_URL = os.environ.get("SHU_DB_READ_URL", "").strip()
DB_READ_TOKEN = os.environ.get("SHU_DB_READ_TOKEN", "")
IDLE_SECONDS = int(os.environ.get("SHU_IDLE_SECONDS", "3600"))
SOAK_SECONDS = float(os.environ.get("SHU_SOAK_SECONDS", "15"))
TIMEOUT = float(os.environ.get("SHU_E2E_TIMEOUT", "180"))
RESTART_CHECKS = int(os.environ.get("SHU_RESTART_CHECKS", "0"))
AGENT_REQUIRED = os.environ.get("SHU_AGENT_REQUIRED", "1")
# Slim visual verification: one QEMU, only the three.js engine/sample chain.
THREE_ONLY = os.environ.get("SHU_THREE_ONLY", "0") == "1"
# G1 acceptance: one QEMU, real-model page draft -> artifact -> PageView.
PAGE_GEN_ONLY = os.environ.get("SHU_PAGE_GEN_ONLY", "0") == "1"
A2UI_SDK_ONLY = os.environ.get("SHU_A2UI_SDK_ONLY", "0") == "1"
# G2 acceptance: one QEMU, generate a workbench page and then modify it.
WORKBENCH_GEN = os.environ.get("SHU_WORKBENCH_GEN", "0") == "1"
# 单 QEMU 完整链路：一台设备跑尽链路主干（独立链路/resync/baseline/soak/
# 页面上屏/A2UI 官方载荷/three），跳过天然需要双屏的用例（共享计数器、
# 随机路由双机分支、服务重启）。peer 为 None 时跨设备隔离断言自动省略。
SINGLE_ONLY = os.environ.get("SHU_SINGLE_ONLY", "0") == "1"
PAGE_REQUEST = os.environ.get("SHU_PAGE_REQUEST", (
    "生成一个三维能量核心展示页：深色实验室风格，发光核心与全息面板，"
    "支持拖动旋转和滚轮缩放"))
WORKBENCH_REQUEST = os.environ.get("SHU_WORKBENCH_REQUEST", (
    "生成一个三维分析工作台页面：中央能量装置由基座、三根立柱、能量核心、"
    "顶盖、三个环绕光环和四路冷却管路组成；点击部件时高亮，并在联动面板"
    "显示该部件的属性、遥测曲线与事件时间线；支持拖动旋转、滚轮/双指缩放；"
    "深色科幻风格，空闲时画面静止"))
WORKBENCH_MODIFY_REQUEST = os.environ.get("SHU_WORKBENCH_MODIFY_REQUEST", (
    "生成同一能量核心分析工作台的展开视图：部件按爆炸布局分离，异常部件"
    "用醒目红色标注；保留部件点击高亮、联动面板（属性/曲线/时间线）、"
    "拖动旋转与滚轮/双指缩放；空闲时画面静止"))
# G3 acceptance: one QEMU, request a domain card -> trusted 2D card template
# page (zero JS, no engine) -> PageView.
CARD_GEN = os.environ.get("SHU_PAGE_CARD_GEN", "0") == "1"
CARD_REQUEST = os.environ.get("SHU_PAGE_CARD_REQUEST", (
    # 文案含"订单卡"：离线运行（SHU_AGENT_REQUIRED=0）按域关键词命中
    # 咖啡订单卡命令；真实模型模式下 agent 依此选择 coffee-order-card。
    "帮我生成一张咖啡订单卡：Sunrise Coffee，燕麦拿铁和可颂两个品项，"
    "含小计/税/总计，购买与加入购物车两个动作"))
GUEST_DIAGNOSTICS = os.environ.get(
    "SHU_GUEST_DIAGNOSTICS_PATH", "/run/xuanji/diagnostics.json")
# 受信场景模板的标记经壳中继写入诊断文件（Cog/WPE 下 iframe console
# 不落 /tmp/cog.log）。标记文本有小上限，避免诊断载荷膨胀。
MARKER_LIMIT = 65536
PICK_CANDIDATES = (
    (0.5, 0.5), (0.5, 0.42), (0.42, 0.5), (0.58, 0.5),
    (0.5, 0.58), (0.35, 0.45), (0.65, 0.45), (0.5, 0.35),
)
INTERACTION_MARKER_RE = re.compile(
    r"XUANJI_(PAGE_READY"
    r"|PICK:(?P<pick>[a-z0-9][a-z0-9-]{0,31})"
    r"|PANEL:(?P<panel>[a-z0-9][a-z0-9-]{0,31})"
    r"|PART:(?P<part>[a-z0-9][a-z0-9-]{0,31}):"
    r"(?P<px>-?\d+),(?P<py>-?\d+)"
    r"|EXPLODE:(?P<explode>[01])"
    r"|CONTROL:explode:(?P<cx>-?\d+),(?P<cy>-?\d+),"
    r"(?P<cw>-?\d+),(?P<ch>-?\d+))")
ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "scripts/e2e-baseline.json"


def load_baseline_spec(path=SPEC_PATH):
    spec = json.loads(Path(path).read_text())
    keys = {"max_changed_pixels", "max_changed_ratio", "max_channel_delta",
            "max_total_channel_delta", "low_delta_max_changed_pixels",
            "low_delta_max_changed_ratio", "low_delta_max_channel_delta",
            "low_delta_max_total_channel_delta",
            "lsb_max_changed_pixels", "lsb_max_changed_ratio",
            "lsb_max_total_channel_delta",
            "glyph_aa_max_changed_pixels", "glyph_aa_max_changed_ratio",
            "glyph_aa_max_channel_delta", "glyph_aa_max_total_channel_delta"}
    if not isinstance(spec, dict):
        raise ValueError("invalid e2e baseline specification")
    tolerance = spec.get("raster_tolerance")
    if (spec.get("schema_version") != 1 or
            spec.get("scope") != "session_surface_dual_qemu" or
            spec.get("resolution") != [1280, 800] or
            not isinstance(tolerance, dict) or set(tolerance) != keys or
            any(type(value) not in (int, float) or not 0 <= value < float("inf")
                for value in tolerance.values())):
        raise ValueError("invalid e2e baseline specification")
    return spec


SPEC = load_baseline_spec()
# Both the driver and shell report gate consume the versioned specification.
RASTER_TOLERANCE = SPEC["raster_tolerance"]
REPORT = {"schema_version": 1, "scope": SPEC["scope"],
          "resolution": SPEC["resolution"],
          "accelerator": "tcg", "result": "running", "agent_required": AGENT_REQUIRED == "1",
          "external_dependencies": {},
          "devices": [], "checks": [], "latencies": [],
          "raster_tolerance": RASTER_TOLERANCE, "raster_checks": [],
          "not_covered": ["malformed WS messages: real shell unit tests required",
                          "hardware latency target <100ms: not asserted on TCG",
                          "7x24 endurance: not asserted by a finite soak",
                          "real hardware DPMS/display power: virtio reports unsupported; bridge ACK only"]}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def file_identity(path, optional=False):
    """Streaming hash of consumed bytes; no contents or absolute paths recorded."""
    path = Path(path)
    if optional and not path.exists():
        return {"present": False}
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    return {"present": True, "sha256": digest.hexdigest(), "size": size}


def git_identity(path):
    path = Path(path).resolve()

    def git(*args):
        # Command-scoped ownership opt-in for this checkout only. This is a
        # read-only invocation, not `git config` or a persistent config update.
        try:
            return subprocess.run(
                ["git", "-c", f"safe.directory={path}", "-C", str(path), *args],
                check=True, capture_output=True, text=True).stdout.strip()
        except subprocess.CalledProcessError as exc:
            # stderr is captured, but never copied into logs/report: it may
            # contain local configuration details. Keep a safe exit-code error.
            raise RuntimeError(f"Git identity read failed (exit {exc.returncode})") from None
    return {"commit": git("rev-parse", "HEAD"),
            "tags": git("tag", "--points-at", "HEAD").splitlines(),
            "dirty": bool(git("status", "--porcelain", "--untracked-files=normal"))}


def source_paths(root):
    """Enumerate only known code directories/types; never follow symlinks."""
    root = Path(root)
    common = "buildroot-external/board/xuanji/common"
    shell = f"{common}/rootfs-overlay/usr/share/xuanji/shell"
    paths = {
        "buildroot-external/configs/xuanji_qemu_aarch64_defconfig",
        "buildroot-external/configs/xuanji_rpi4_defconfig",
        f"{shell}/index.html", f"{shell}/cgi-bin/diagnostics",
        f"{common}/rootfs-overlay/usr/share/fonts/xuanji/xuanji-subset.ttf",
        "buildroot/package/wqy-zenhei/wqy-zenhei.mk",
        "buildroot/package/wqy-zenhei/wqy-zenhei.hash",
        "scripts/e2e-baseline.json", "shu/pyproject.toml", "Makefile", "scripts/test-shell.js",
    }
    paths.update(f"{common}/{name}" for name in (
        "S45xuanji-bootstrap", "S50cog", "cog-supervisor", "xuanji-discovery",
        "busybox.config.fragment"))
    # Recursive traversal is limited to these code trees and suffixes. Hidden
    # directories and directory/file symlinks are not read or traversed.
    for directory, suffixes in (("shu/src", {".py"}),
                                ("buildroot-external/patches/cog", {".patch"})):
        for parent, directories, files in os.walk(root / directory, followlinks=False):
            directories[:] = sorted(name for name in directories
                                     if not name.startswith(".") and name != "__pycache__"
                                     and not (Path(parent) / name).is_symlink())
            for name in files:
                path = Path(parent) / name
                if not name.startswith(".") and path.suffix in suffixes and not path.is_symlink():
                    paths.add(path.relative_to(root).as_posix())
    for directory, patterns in (("scripts", ("e2e-shu*.py", "e2e-shu*.sh")),
                                (shell, ("*.html", "*.js", "*.css"))):
        for pattern in patterns:
            paths.update(path.relative_to(root).as_posix()
                         for path in (root / directory).glob(pattern)
                         if path.is_file() and not path.is_symlink())
    return sorted(paths)


def source_identities(root):
    root = Path(root).resolve()
    result = {}
    for name in source_paths(root):
        path = root / name
        require(not path.is_symlink() and path.resolve().is_relative_to(root),
                f"source identity refuses symlink or outside-root file: {name}")
        result[name] = file_identity(path, optional=True)
    return result


def validate_service_sources(sources):
    roles = {}
    for role in ("shu", "agent"):
        path = ARTIFACTS / f"{role}.log"
        require(path.is_file() and path.stat().st_size <= 2 << 20, "missing or oversized service source log")
        events = []
        for line in path.read_text(errors="replace").splitlines():
            if "service source identity " not in line:
                continue
            try:
                event = json.loads(line.split("service source identity ", 1)[1])
            except ValueError:
                raise AssertionError("invalid service source identity JSON") from None
            require(isinstance(event, dict) and set(event) == {"role", "files"}
                    and event["role"] == role and isinstance(event["files"], dict)
                    and event["files"], "invalid service source identity event")
            for name, digest in event["files"].items():
                require(isinstance(name, str) and not name.startswith("/")
                        and ".." not in Path(name).parts and name.endswith(".py")
                        and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
                        "invalid service source file identity")
                identity = sources.get(f"shu/src/xuanji_shu/{name}", {})
                require(identity.get("present") is True and identity.get("sha256") == digest,
                        "service source differs from baseline source bytes")
            events.append(event)
        require(events, f"missing {role} service source identity")
        require(all(event == events[0] for event in events), "service restart source identity changed")
        roles[role] = events[0]
    return roles


def validate_source_start(sources):
    snapshot = json.loads((ARTIFACTS / "source-start.json").read_text())
    require(snapshot == sources, "source bytes changed between host startup and baseline collection")
    return validate_service_sources(sources)


def validate_source_end(sources, root=ROOT):
    require(source_identities(root) == sources, "source bytes changed during acceptance")
    validate_service_sources(sources)
    return {"result": "passed"}


def _env_bound(name, default, minimum, maximum):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} out of range")
    return value


def qemu_runtime_from_env(env):
    """Launch identity, overridable for CI (KVM) or slower/faster TCG setups.

    Defaults are the acceptance baseline; overrides are recorded verbatim in
    the report provenance so an accelerated run is never mistaken for the
    emulated baseline.
    """
    accelerator = str(env.get("SHU_QEMU_ACCEL", "tcg")).strip().lower()
    if accelerator not in {"tcg", "kvm", "hvf"}:
        raise ValueError("SHU_QEMU_ACCEL must be tcg, kvm or hvf")
    smp_raw = str(env.get("SHU_QEMU_SMP", "4")).strip() or "4"
    mem_raw = str(env.get("SHU_QEMU_MEMORY_MIB", "1024")).strip() or "1024"
    try:
        smp = int(smp_raw)
        memory_mib = int(mem_raw)
    except ValueError:
        raise ValueError("SHU_QEMU_SMP/SHU_QEMU_MEMORY_MIB must be integers") from None
    if not 1 <= smp <= 32:
        raise ValueError("SHU_QEMU_SMP out of range")
    if not 256 <= memory_mib <= 8192:
        raise ValueError("SHU_QEMU_MEMORY_MIB out of range")
    return {"accelerator": accelerator, "machine": "virt", "cpu": "cortex-a57",
            "smp": smp, "memory_mib": memory_mib}


QEMU_RUNTIME = qemu_runtime_from_env(os.environ)

# 统一到 virgl：GLES 合成路径提供 WebGL2（Three r170 的硬要求）。软件渲染
# 路径（SHU_QEMU_GL=0）保留给纯协议回归或 CI 低配环境。GL 显示下 QEMU
# screendump 无 surface，截图改由 Xvfb + xwd 获取（仍输出 P6 PPM）。
QEMU_GL = os.environ.get("SHU_QEMU_GL", "1") == "1"
XVFB_SCREEN = os.environ.get(
    "SHU_XVFB_SCREEN", f"{SPEC['resolution'][0]}x{SPEC['resolution'][1]}x24")
GL_DISPLAY = ""


def gl_display_mode(env, has_render_node=None):
    """Choose the GL display backend, mirroring scripts/run-qemu.sh."""
    mode = env.get("SHU_GL_DISPLAY", "auto")
    if mode != "auto":
        return mode
    if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return "gtk,gl=on"
    if has_render_node is None:
        has_render_node = bool(glob.glob("/dev/dri/renderD*"))
    return "egl-headless" if has_render_node else "gtk,gl=on"


def resolve_gl_display():
    """Resolve the backend and validate per-device display prerequisites."""
    global GL_DISPLAY
    if not QEMU_GL:
        return
    GL_DISPLAY = gl_display_mode(os.environ)
    if not GL_DISPLAY.startswith("gtk"):
        return
    # 每台设备独占一个 Xvfb + WM：共用一个显示时两个 QEMU 窗口会互相遮挡，
    # 无法按设备截图。无 WM 时 GTK 的 full-screen 请求不生效，窗口停在默认
    # 640x520，virtio-gpu 的 preferred 模式会变成 640x505。
    require(shutil.which("Xvfb"), "QEMU_GL gtk backend requires Xvfb")
    require(shutil.which("matchbox-window-manager"),
            "QEMU_GL gtk fullscreen requires matchbox-window-manager")
    if ",full-screen=" not in GL_DISPLAY:
        GL_DISPLAY += ",full-screen=on"


def start_device_display():
    """Own one Xvfb+WM for a gtk GL device; returns (mode, DISPLAY, procs)."""
    mode = GL_DISPLAY or gl_display_mode(os.environ)
    if not mode.startswith("gtk"):
        return mode, None, None, None
    display = xvfb = None
    for number in range(99, 140):
        candidate = f":{number}"
        socket_path = Path("/tmp/.X11-unix") / f"X{number}"
        if socket_path.exists():
            continue
        proc = subprocess.Popen(
            ["Xvfb", candidate, "-screen", "0", XVFB_SCREEN, "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if socket_path.exists() or proc.poll() is not None:
                break
            time.sleep(0.1)
        if socket_path.exists():
            display, xvfb = candidate, proc
            break
        proc.terminate()
    require(display is not None, "could not start Xvfb for QEMU_GL")
    wm = subprocess.Popen(
        [shutil.which("matchbox-window-manager"), "-use_titlebar", "no"],
        env={**os.environ, "DISPLAY": display},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    time.sleep(0.5)
    if ",full-screen=" not in mode:
        mode += ",full-screen=on"
    print(f">>> GL display={mode!r} xvfb={display} "
          f"screen={XVFB_SCREEN} wm=matchbox", flush=True)
    return mode, display, xvfb, wm


def stop_device_display(wm, xvfb):
    for proc in (wm, xvfb):
        if proc is None:
            continue
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def qemu_runtime_args():
    """Single source for actual launch flags and recorded hardware identity."""
    return ["-accel", QEMU_RUNTIME["accelerator"], "-machine", QEMU_RUNTIME["machine"],
            "-cpu", QEMU_RUNTIME["cpu"], "-smp", str(QEMU_RUNTIME["smp"]),
            "-m", str(QEMU_RUNTIME["memory_mib"])]


def configured_model_provider():
    """Read only this run's bounded startup log; return allowlisted metadata."""
    path = ARTIFACTS / "agent.log"
    if not path.is_file():
        require(AGENT_REQUIRED == "0", "required model provider configuration missing")
        return None
    require(path.stat().st_size <= 2 << 20, "model provider startup log exceeds limit")
    events = []
    offline = False
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if "model provider configured " in line:
                try:
                    events.append(json.loads(line.split("model provider configured ", 1)[1]))
                except ValueError:
                    raise AssertionError("invalid model provider configuration JSON") from None
            if line.strip() == "model provider offline":
                offline = True
    require(len(events) <= 1 and not (events and offline),
            "ambiguous model provider startup configuration")
    if not events:
        require(AGENT_REQUIRED == "0", "required model provider configuration missing or offline")
        return None
    config = events[0]
    keys = {"name", "model", "max_tokens", "timeout_seconds", "max_concurrency",
            "thinking_disabled", "endpoint_sha256"}
    require(isinstance(config, dict) and set(config) == keys,
            "invalid model provider configuration keys")
    require(isinstance(config["name"], str) and
            config["name"] in {"AnthropicProvider", "OpenAICompatibleProvider"},
            "invalid model provider type")
    require(isinstance(config["model"], str) and 0 < len(config["model"]) <= 256
            and config["model"].strip() == config["model"]
            and not any(ord(char) < 32 for char in config["model"]), "invalid configured model")
    for key, upper in (("max_tokens", 131072), ("max_concurrency", 32)):
        require(type(config[key]) is int and 0 < config[key] <= upper,
                f"invalid model provider {key}")
    timeout = config["timeout_seconds"]
    require(type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0,
            "invalid model provider timeout_seconds")
    require(type(config["thinking_disabled"]) is bool, "invalid model thinking flag")
    require(isinstance(config["endpoint_sha256"], str) and
            re.fullmatch(r"[0-9a-f]{64}", config["endpoint_sha256"]), "invalid model endpoint identity")
    return config


def collect_provenance(root=ROOT, images=IMAGES, output_config=Path("/output/.config"),
                       docker_image_id=None):
    model_provider = configured_model_provider()
    root, images = Path(root), Path(images)
    sources = source_identities(root)
    image_id = docker_image_id or os.environ.get("SHU_DOCKER_IMAGE_ID", "")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id), "missing actual Docker image ID")
    return {"schema_version": 1, "docker_image_id": image_id,
            "model_provider": model_provider,
            "images": {name: file_identity(images / name)
                       for name in ("Image", "rootfs.ext2", "data.ext4")},
            "output_config": file_identity(output_config, optional=True),
            "source_files": sources,
            "built_font": file_identity(
                images.parent / "target/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
                optional=True),
            "buildroot": git_identity(root / "buildroot"),
            "repository": git_identity(root),
            "spec": file_identity(root / "scripts/e2e-baseline.json"),
            "uv_lock": file_identity(root / "shu/uv.lock"),
            # Deliberate allowlist: never dump env, endpoints, profiles or secrets.
            "runtime": {**QEMU_RUNTIME, "resolution": SPEC["resolution"],
                        "gl": QEMU_GL, "gl_display": GL_DISPLAY or "none",
                        "idle_seconds": IDLE_SECONDS, "soak_seconds": SOAK_SECONDS,
                        "timeout_seconds": TIMEOUT, "restart_checks": RESTART_CHECKS,
                        "restart_service": os.environ.get("SHU_RESTART_SERVICE", "0") == "1",
                        "agent_required": AGENT_REQUIRED == "1", "mdns": False}}


def validate_manifest(provenance, manifest_path):
    """Require a passed report's code/lock/image bytes; ignore Git metadata."""
    manifest = json.loads(Path(manifest_path).read_text())
    require(isinstance(manifest, dict), "baseline manifest must be a report object")
    require(manifest.get("result") == "passed", "baseline manifest report was not passed")
    expected = manifest.get("provenance")
    require(isinstance(expected, dict), "baseline manifest missing provenance")
    keys = ("spec", "docker_image_id", "images", "source_files", "uv_lock", "model_provider")
    for key in keys:
        require(key in expected and expected[key] == provenance[key],
                f"baseline manifest mismatch: {key}")
    return {"result": "passed", "manifest": file_identity(manifest_path),
            "validated": list(keys)}


def font_codepoints(charset):
    """Parse the real fontconfig charset, not a family-name/load-success claim."""
    points = set()
    for line in charset.splitlines():
        stripped = line.strip()
        # Kernel/console logs interleave with serial command output; a kmsg
        # line can even glue onto the tail of a charset line
        # ("...2fa1d[   10.857533] ReceiveQueue[306]: ..."). Cut everything
        # from a kernel timestamp onwards, then skip what is left empty.
        stripped = re.sub(r"\[\s*\d+\.\d+\].*$", "", stripped).strip()
        if not stripped:
            continue
        for token in stripped.split():
            bounds = token.split("-")
            require(1 <= len(bounds) <= 2 and all(re.fullmatch(r"[0-9a-fA-F]+", value)
                                               for value in bounds), "invalid font charset")
            start, end = int(bounds[0], 16), int(bounds[-1], 16)
            require(0 <= start <= end <= 0x10ffff, "invalid font codepoint range")
            points.update(range(start, end + 1))
    return points


def compare_crops(actual, expected):
    """Bounded pixel noise only; no resizing, blur, masking or perceptual score."""
    result = {"actual_crop_sha256": actual["sha256"],
              "expected_crop_sha256": expected["sha256"],
              "dimensions_match": (actual["width"], actual["height"], actual["crop_bounds"]) ==
                                  (expected["width"], expected["height"], expected["crop_bounds"]),
              "equivalent": False}
    if not result["dimensions_match"]:
        return result
    a, b = actual["crop"], expected["crop"]
    require(len(a) == len(b) and len(a) > 0 and len(a) % 3 == 0, "invalid crop pixels")
    changed = set()
    total_delta = max_delta = 0
    if a != b:
        for index, (left, right) in enumerate(zip(a, b)):
            delta = abs(left - right)
            if delta:
                changed.add(index // 3)
                total_delta += delta
                max_delta = max(max_delta, delta)
    left, top, right, _ = actual["crop_bounds"]
    crop_width = right - left
    ratio = len(changed) / (len(a) // 3)
    sparse = (len(changed) <= RASTER_TOLERANCE["max_changed_pixels"] and
              ratio <= RASTER_TOLERANCE["max_changed_ratio"] and
              max_delta <= RASTER_TOLERANCE["max_channel_delta"] and
              total_delta <= RASTER_TOLERANCE["max_total_channel_delta"])
    low_delta = (len(changed) <= RASTER_TOLERANCE["low_delta_max_changed_pixels"] and
                 ratio <= RASTER_TOLERANCE["low_delta_max_changed_ratio"] and
                 max_delta <= RASTER_TOLERANCE["low_delta_max_channel_delta"] and
                 total_delta <= RASTER_TOLERANCE["low_delta_max_total_channel_delta"])
    # ±1 LSB compositor jitter (llvmpipe/GTK GL screenshots) is renderer
    # noise, not content: allow a larger pixel count only at delta <= 1.
    lsb_noise = (max_delta <= 1 and
                 len(changed) <= RASTER_TOLERANCE["lsb_max_changed_pixels"] and
                 ratio <= RASTER_TOLERANCE["lsb_max_changed_ratio"] and
                 total_delta <= RASTER_TOLERANCE["lsb_max_total_channel_delta"])
    # 两次全新绘制（如 QEMU 重启前后）的字形抗锯齿可能在不同 subpixel/
    # grayscale 模式间切换：只允许有界面积内 ≤64 的边缘差异，布局/内容
    # 变化仍会超出像素或总量预算。
    glyph_aa = (max_delta <= RASTER_TOLERANCE["glyph_aa_max_channel_delta"] and
                len(changed) <= RASTER_TOLERANCE["glyph_aa_max_changed_pixels"] and
                ratio <= RASTER_TOLERANCE["glyph_aa_max_changed_ratio"] and
                total_delta <= RASTER_TOLERANCE["glyph_aa_max_total_channel_delta"])
    result.update({"changed_pixels": len(changed), "changed_ratio": ratio,
                   "max_channel_delta": max_delta, "total_channel_delta": total_delta,
                   "sample_positions": [[left + index % crop_width, top + index // crop_width]
                                        for index in sorted(changed)[:16]],
                   "matched_tolerance": "exact" if not changed else (
                       "sparse_aa" if sparse else "low_delta_aa" if low_delta else
                       "lsb_noise" if lsb_noise else
                       "glyph_aa" if glyph_aa else None),
                   "equivalent": sparse or low_delta or lsb_noise or glyph_aa})
    return result


def source_module(relative_path, name):
    """Load a dependency-free shu module by file path.

    The driver runs in the build container, which has no Python dependencies;
    importing through the ``xuanji_shu`` package would execute its ``__init__``
    (contracts -> pydantic). These two modules are deliberately dependency-free.
    """
    path = ROOT / relative_path
    require(path.is_file(), f"missing source module: {relative_path}")
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None,
            f"cannot load source module: {relative_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_scene_template_module():
    """Load the trusted scene template (dependency-free) with package assets.

    scene_template.py 经 ``importlib.resources.files(__package__)`` 读取同目录
    的 template.json/spec 资产：合成包 spec 必须以真实 ``__init__.py`` 为
    origin（见下），``__package__`` 才能像安装态一样解析到资产。
    """
    template_pkg = "e2e_xuanji_shu.web_runtime.threejs"
    threejs_dir = (ROOT / "shu" / "src" / "xuanji_shu"
                   / "web_runtime" / "threejs")
    if template_pkg not in sys.modules:
        # scene_template.py 经 importlib.resources.files(__package__) 读同目录
        # 资产（template.json/spec）：wrap_spec 要求 __spec__ 有 file origin
        # 且 submodule_search_locations 非 None。纯 types.ModuleType 会
        # AttributeError；spec_from_loader(None) 无 origin 则 read_text
        # ValueError。用真实 __init__.py（仅 stdlib，无依赖）构造 file-origin
        # 包 spec，资源解析语义与安装态完全一致。
        spec = importlib.util.spec_from_file_location(
            template_pkg, str(threejs_dir / "__init__.py"),
            submodule_search_locations=[str(threejs_dir)])
        require(spec is not None and spec.loader is not None,
                "cannot build synthetic package: threejs")
        pkg = importlib.util.module_from_spec(spec)
        pkg.__path__ = [str(threejs_dir)]
        sys.modules[template_pkg] = pkg
        spec.loader.exec_module(pkg)
    path = threejs_dir / "scene_template.py"
    require(path.is_file(), "missing source module: scene_template.py")
    spec = importlib.util.spec_from_file_location(
        f"{template_pkg}.scene_template", path)
    require(spec is not None and spec.loader is not None,
            "cannot load source module: scene_template.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{template_pkg}.scene_template"] = module
    spec.loader.exec_module(module)
    return module


def source_package_module(relative_path, name, package="e2e_xuanji_shu"):
    """Load a shu package module (relative imports allowed) without installing shu.

    Same constraint as ``source_module``: the container has a bare python3.
    A synthetic package whose ``__path__`` points at the checkout satisfies
    relative imports (``from .ui import ...``); the loaded submodules must
    stay dependency-free (ui.py, a2ui_compat.py are).
    """
    package_dir = ROOT / "shu" / "src" / "xuanji_shu"
    path = package_dir / relative_path
    require(path.is_file(),
            f"missing source module: shu/src/xuanji_shu/{relative_path}")
    if package not in sys.modules:
        package_module = types.ModuleType(package)
        package_module.__path__ = [str(package_dir)]
        sys.modules[package] = package_module
    spec = importlib.util.spec_from_file_location(f"{package}.{name}", path)
    require(spec is not None and spec.loader is not None,
            f"cannot load source module: {relative_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{package}.{name}"] = module
    spec.loader.exec_module(module)
    return module


def colorful_ratio(shot):
    pixels = shot["crop"]
    colorful = 0
    for i in range(0, len(pixels), 3):
        r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
        if max(r, g, b) - min(r, g, b) > 60 and max(r, g, b) > 90:
            colorful += 1
    return colorful / (shot["width"] * shot["height"])


A2UI_CATALOG_ID = "xuanji/display@1"
# 官方 eval 载荷（订餐卡片/列表，Apache-2.0，vendored 原文）：
# shu/src/xuanji_shu/fixtures/a2ui/，provenance.json 锁定上游 commit 与哈希。
A2UI_EVENT_MAP = {"book_restaurant": "counter.increment"}
A2UI_FIXTURES = [
    "restaurant_single_column_list_v1_0.json",
    "restaurant_two_column_list_v1_0.json",
]
# A2UI 官方首页画廊（docs/assets/a2ui_gallery_examples.png）的典型组合：
# Coffee Order 点单卡 / Flight Status 航班卡 + 官方 eval 标准载荷（订餐
# 单列/双列列表，覆盖 List/Divider/Icon/Image 等更多组件形态）。全部在
# 主题化 card 页直渲：验证 Design Token 主题模板对任意官方示例的广适
# 性；无外链图片依赖；SDK 直渲截图作为 Showcase 实拍。
A2UI_GALLERY_FIXTURES = [
    "coffee_order_v1_0",
    "flight_status_v1_0",
    "restaurant_single_column_list_v1_0",
    "restaurant_two_column_list_v1_0",
]


def a2ui(components, data_model=None):
    """An A2UI v1.0 inline surface payload (adjudication §8)."""
    return {"surfaceId": "main", "catalogId": A2UI_CATALOG_ID,
            "components": components, "dataModel": data_model or {}}


def text_panel_surface(text):
    return a2ui([{"id": "notice", "component": {"type": "TextPanel", "text": text}}])


def counter_surface(value=0):
    return a2ui([
        {"id": "root", "component": {"type": "Column", "children": ["value", "inc"]}},
        {"id": "value", "component": {"type": "Text",
                                       "text": {"path": "$.dataModel.counter.value"}}},
        {"id": "inc", "component": {"type": "Button", "text": "+1",
                                    "action": "counter.increment"}}],
        {"counter": {"value": value}})


def dm_op(pointer, value):
    return {"type": "updateDataModel", "values": {pointer: value}}


def page_view_src(ui):
    """The PageView src anywhere in a persisted A2UI surface, or None."""
    if not isinstance(ui, dict):
        return None
    for entry in ui.get("components") or []:
        component = entry.get("component") if isinstance(entry, dict) else None
        if isinstance(component, dict) and component.get("type") == "PageView":
            src = component.get("src")
            return src if isinstance(src, str) and src else None
    return None


def fresh_model_page_evidence(offsets):
    """A fresh 'model decision verified' line that published a page artifact."""
    with (ARTIFACTS / "agent.log").open("rb") as stream:
        stream.seek(offsets["agent.log"])
        text = stream.read(65536).decode("utf-8", "replace")
    for line in text.splitlines():
        if "model decision verified " not in line:
            continue
        try:
            item = json.loads(line.split("model decision verified ", 1)[1])
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("artifact_published") is True:
            return item
    return None


def wait_for_log_text(path, needle, label, timeout=TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if needle in text:
            return True
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{label}: {needle!r} not in {path.name}")
        time.sleep(1)


def parse_interaction_markers(text):
    """Parse the fixed XUANJI marker grammar out of console output."""
    markers = []
    for match in INTERACTION_MARKER_RE.finditer(text):
        token = match.group(1)
        if token == "PAGE_READY":
            markers.append({"type": "ready"})
        elif match.group("pick") is not None:
            markers.append({"type": "pick", "part_id": match.group("pick")})
        elif match.group("panel") is not None:
            markers.append({"type": "panel", "part_id": match.group("panel")})
        elif match.group("part") is not None:
            markers.append({"type": "part", "part_id": match.group("part"),
                            "x": int(match.group("px")),
                            "y": int(match.group("py"))})
        elif match.group("explode") is not None:
            markers.append({"type": "explode",
                            "value": int(match.group("explode"))})
        else:
            markers.append({
                "type": "control",
                "name": "explode",
                "rect": {"x": int(match.group("cx")),
                         "y": int(match.group("cy")),
                         "width": int(match.group("cw")),
                         "height": int(match.group("ch"))},
            })
    return markers


def control_screen_point(rect, bounds):
    """Map an iframe-viewport control rectangle to a screen tap point."""
    for key in ("x", "y", "width", "height"):
        value = bounds.get(key)
        require(isinstance(value, (int, float)) and math.isfinite(value),
                f"invalid page view bounds: {bounds!r}")
    require(rect.get("width", 0) > 0 and rect.get("height", 0) > 0,
            f"invalid control rectangle: {rect!r}")
    require(bounds["width"] > 0 and bounds["height"] > 0,
            f"invalid page view bounds: {bounds!r}")
    return (int(round(bounds["x"] + rect["x"] + rect["width"] / 2)),
            int(round(bounds["y"] + rect["y"] + rect["height"] / 2)))


def drag_until_changed(device, expected, width, height, label, stable=True):
    """Drag at several canvas candidates until the frame changes.

    Generated pages decide their own overlay layout; a fixed 30% start can
    land on a side panel and never reach the WebGL canvas. Try center-biased
    starts, verify a changed frame after each, and only then take the stable
    evidence shot. Full-code model pages (``stable=False``) keep the changed
    frame itself as drag evidence: their pixels are not assumed to settle.
    """
    for fx, fy, dx in ((0.5, 0.5, 0.16), (0.5, 0.42, 0.16),
                       (0.42, 0.5, 0.16), (0.58, 0.5, 0.16),
                       (0.5, 0.58, 0.14), (0.35, 0.45, 0.2)):
        x0, y0 = int(width * fx), int(height * fy)
        x1 = max(1, min(width - 2, x0 + int(width * dx)))
        device.qmp.drag(x0, y0, x1, y0, width, height)
        time.sleep(0.6)
        probe = device.qmp.shot(f"{label}-probe")
        if not compare_crops(probe, expected)["equivalent"]:
            if stable:
                evidence = device.qmp.stable_shot(
                    f"{label}-dragged", different=expected)
            else:
                evidence = probe
            return evidence, [x0, y0], [x1, y0]
    raise AssertionError(
        f"{label}: drag did not change the generated page at any candidate point")


def wait_for_colorful_frame(device, minimum, label="settle", timeout=TIMEOUT,
                            interval=2.0):
    """Wait until the compositor actually shows the scene, not the idle shell.

    WPE's first paint after a PageView switch can lag several seconds on TCG;
    the idle page's slow breathing animation can otherwise satisfy
    ``stable_shot`` before the surface frame reaches the framebuffer.
    """
    deadline = time.monotonic() + timeout
    last = 0.0
    while True:
        last = colorful_ratio(device.qmp.shot(label))
        if last > minimum:
            return last
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"{label}: colorful surface never painted; last={last:.4f}")
        time.sleep(interval)


def verify_page_interactions(device, cursor, page_shot, label, width, height):
    """Runtime evidence for the trusted scene template's interaction contract.

    The generated page is a scene template (trusted code + data-only spec) that
    logs exact XUANJI_* markers to /tmp/cog.log. Only bytes after ``cursor`` are
    read, so markers from a previous round cannot satisfy the current one.
    Returns ``(evidence, current_stable_shot)``.
    """
    require(cursor is not None, f"{label}: missing console log cursor")

    def raw():
        return "\n".join(item["marker"]
                         for item in device.page_markers_since(cursor))

    def parsed():
        return parse_interaction_markers(raw())

    def archive():
        try:
            (ARTIFACTS / f"{device.name}-{label}-markers.txt").write_text(
                raw()[-MARKER_LIMIT:], encoding="utf-8", errors="replace")
        except (OSError, RuntimeError):
            pass

    def base_state():
        markers = parsed()
        if not any(item["type"] == "ready" for item in markers):
            return None
        explodes = [item["value"] for item in markers
                    if item["type"] == "explode"]
        controls = [item for item in markers if item["type"] == "control"]
        if not explodes or not controls:
            return None
        panels = [item for item in markers if item["type"] == "panel"]
        return {"markers": markers, "initial": explodes[-1],
                "control": controls[-1]["rect"],
                "initial_selected": panels[-1]["part_id"] if panels else None}

    def bounds_probe():
        bounds = device.guest().get("page_view_bounds")
        if (isinstance(bounds, dict) and bounds.get("width", 0) > 0
                and bounds.get("height", 0) > 0):
            return bounds
        return None

    def poll(name, probe, timeout):
        """Serial-backed polling at 1 Hz (each probe is a serial round-trip)."""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = probe()
            except (OSError, ValueError, RuntimeError) as exc:
                last = str(exc)
            else:
                # 0 is a valid explode-state result; only None means "not yet".
                if last is not None:
                    return last
            time.sleep(1.0)
        raise TimeoutError(f"{label}: {name} timeout; last={last!r}")

    try:
        started = time.monotonic()
        state = poll("page ready markers", base_state, timeout=20)
        initial_explode = state["initial"]
        initial_selected = state["initial_selected"]
        bounds = poll("page view bounds", bounds_probe, timeout=20)

        idle = device.qmp.stable_shot(f"{label}-idle", same=page_shot,
                                      timeout=30)

        # 优先按模板上报的部件投影坐标点选：初始爆炸/任意布局都能稳定命中。
        part_targets = []
        seen_parts = set()
        for item in parsed():
            if item["type"] != "part" or item["part_id"] in seen_parts:
                continue
            if item["part_id"] == initial_selected:
                continue
            if not (0 <= item["x"] < bounds["width"]
                    and 0 <= item["y"] < bounds["height"]):
                continue
            seen_parts.add(item["part_id"])
            part_targets.append((int(round(bounds["x"] + item["x"])),
                                 int(round(bounds["y"] + item["y"])),
                                 item["part_id"]))
        if not part_targets:
            part_targets = [
                (int(bounds["x"] + bounds["width"] * fx),
                 int(bounds["y"] + bounds["height"] * fy), None)
                for fx, fy in PICK_CANDIDATES]
        picked = None
        tap = None
        for x, y, _target_id in part_targets:
            before = len([item for item in parsed() if item["type"] == "pick"])
            device.qmp.tap(x, y, width, height)

            def pick_probe():
                markers = parsed()
                picks = [(index, item) for index, item in enumerate(markers)
                         if item["type"] == "pick"]
                for index, item in picks[before:]:
                    if item["part_id"] == initial_selected:
                        continue
                    for later in markers[index + 1:]:
                        if (later["type"] == "panel"
                                and later["part_id"] == item["part_id"]):
                            return {"pick": item, "panel": later}
                return None

            try:
                picked = poll("pick marker", pick_probe, timeout=4)
            except TimeoutError:
                continue
            tap = [x, y]
            break
        require(picked is not None,
                f"{label}: no pick of a new part at any part target")
        part_id = picked["pick"]["part_id"]
        selected = device.qmp.stable_shot(f"{label}-picked",
                                          different=page_shot, timeout=30)

        controls = [item for item in parsed() if item["type"] == "control"]
        control_rect = controls[-1]["rect"] if controls else state["control"]
        sx, sy = control_screen_point(control_rect, bounds)
        require(0 <= sx < width and 0 <= sy < height,
                f"{label}: explode control maps outside screen: {(sx, sy)}")
        device.qmp.tap(sx, sy, width, height)

        def explode_probe():
            values = [item["value"] for item in parsed()
                      if item["type"] == "explode"]
            if values and values[-1] != initial_explode:
                return values[-1]
            return None

        final_explode = poll("explode toggle", explode_probe, timeout=10)
        exploded = device.qmp.stable_shot(f"{label}-exploded",
                                          different=selected, timeout=30)
        evidence = {
            "required": True, "verified": True, "channel": "cog.log",
            "cursor": cursor, "marker_count": len(parsed()),
            "markers": parsed()[-40:],
            "page_ready": True,
            "idle_static": {"screenshot": idle["path"], "equivalent": True},
            "pick": {"part_id": part_id, "tap": tap,
                     "targets": [item[2] for item in part_targets]},
            "panel": {"part_id": picked["panel"]["part_id"],
                      "screenshot": selected["path"]},
            "explode": {"initial": initial_explode, "final": final_explode,
                        "control": control_rect, "tap": [sx, sy],
                        "screenshot": exploded["path"]},
            "page_view_bounds": bounds,
            "seconds": round(time.monotonic() - started, 3),
        }
        return evidence, exploded
    except (TimeoutError, AssertionError):
        archive()
        raise


def ok(message):
    REPORT["checks"].append(message)
    print(f"  [PASS] {message}", flush=True)


def wait_for(label, probe, predicate=bool, timeout=TIMEOUT):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = probe()
            if predicate(last):
                return last
        except (OSError, ValueError, RuntimeError) as exc:
            last = str(exc)
        time.sleep(1)
    raise TimeoutError(f"{label} timeout; last={last!r}")


def http(method, path, body=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:8000{path}", data=data, method=method,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


DB_READ_RETRY_SECONDS = 5.0


def _read_rows(uri, sql, args):
    with sqlite3.connect(uri, uri=True, timeout=10) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(sql, args)]


def _read_rows_http(sql, args):
    body = json.dumps({"sql": sql, "args": list(args)}).encode("utf-8")
    request = urllib.request.Request(
        DB_READ_URL.rstrip("/") + "/query", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "X-E2E-Token": DB_READ_TOKEN})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def rows(sql, args=()):
    # Open a new read-only connection for each probe so no stale transaction or
    # checkpoint assumptions survive a server restart. In the e2e the read goes
    # through the host-side reader, because a container-side read of the
    # bind-mounted DB races in-place commits. Transient failures are retried
    # briefly; persistent damage still surfaces after the deadline.
    uri = Path(DB_PATH).resolve().as_uri() + "?mode=ro"
    deadline = time.monotonic() + DB_READ_RETRY_SECONDS
    while True:
        try:
            if DB_READ_URL:
                return _read_rows_http(sql, args)
            return _read_rows(uri, sql, args)
        except urllib.error.HTTPError as exc:
            if exc.code != 503 or time.monotonic() >= deadline:
                raise
        except (sqlite3.DatabaseError, urllib.error.URLError, OSError):
            if time.monotonic() >= deadline:
                raise
        time.sleep(0.05)


def view(device):
    result = rows("SELECT * FROM surface_views WHERE device_id=? AND surface_id='main'",
                  (device.device_id,))
    require(len(result) == 1, f"missing composite view for {device.name}")
    state = result[0]
    state["ui"] = json.loads(state["ui"]) if state["ui"] else None
    return state


class Relay:
    """One owned listener; close its connections and threads on all exit paths."""
    def __init__(self):
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.connections = set()
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 8000))
        self.server.listen(64)
        self.server.settimeout(0.5)
        self.thread = threading.Thread(target=self.accept, daemon=True)
        self.thread.start()

    def accept(self):
        host, port = HOST_TARGET.rsplit(":", 1)
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                remote = socket.create_connection((host, int(port)), timeout=5)
            except OSError:
                conn.close()
                continue
            remote.settimeout(None)
            with self.lock:
                if self.stop.is_set():
                    conn.close()
                    remote.close()
                    return
                self.connections.update((conn, remote))
            threading.Thread(target=self.forward, args=(conn, remote), daemon=True).start()
            threading.Thread(target=self.forward, args=(remote, conn), daemon=True).start()

    def forward(self, src, dst):
        try:
            while not self.stop.is_set():
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            with self.lock:
                self.connections.discard(src)
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            src.close()

    def close(self):
        self.stop.set()
        self.server.close()
        with self.lock:
            for conn in self.connections:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                conn.close()
            self.connections.clear()
        self.thread.join(timeout=6)


class Serial:
    """Always drain the console, including during long TCG rendering waits."""
    def __init__(self, path, logfile):
        self.buf = b""
        self.lock = threading.Lock()
        self.dead = False
        self.log = open(logfile, "ab", buffering=0)
        self.log_remaining = max(0, (2 << 20) - self.log.tell())
        try:
            self.s = wait_for("serial socket", lambda: self.connect(path), timeout=40)
        except BaseException:
            self.log.close()
            raise
        self.s.settimeout(0.5)
        self.thread = threading.Thread(target=self.pump, daemon=True)
        self.thread.start()

    @staticmethod
    def connect(path):
        conn = socket.socket(socket.AF_UNIX)
        try:
            conn.connect(str(path))
            return conn
        except OSError:
            conn.close()
            raise

    def pump(self):
        while not self.dead:
            try:
                data = self.s.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            if self.log_remaining:
                retained = data[:self.log_remaining]
                self.log.write(retained)
                self.log_remaining -= len(retained)
            with self.lock:
                self.buf = (self.buf + data)[-(1 << 19):]
        self.dead = True

    def scan(self):
        with self.lock:
            return self.buf.decode("utf-8", "replace")

    def send(self, text):
        self.s.sendall((text + "\n").encode())

    def expect(self, pattern, timeout=300):
        wait_for(f"console {pattern}", self.scan,
                 lambda text: re.search(pattern, text), timeout)
        with self.lock:
            self.buf = b""

    def run(self, command, timeout=30):
        # Group redirection captures every command; unique markers avoid echoed
        # console commands and previous output. Preserve guest exit status.
        token = uuid.uuid4().hex
        self.send(f"( {command} ) > /tmp/e2e-out 2>&1; rc=$?; "
                  f"printf '\\nBEGIN-{token}\\n'; cat /tmp/e2e-out; "
                  f"printf '\\nEND-{token}:%s\\n' \"$rc\"")
        pattern = re.compile(rf"(?m)^BEGIN-{token}\r?\n(.*?)^END-{token}:(\d+)\r?$", re.S)
        text = wait_for(f"guest command {command}", self.scan,
                        lambda output: pattern.search(output), timeout)
        match = pattern.search(text)
        with self.lock:
            self.buf = b""
        if int(match[2]):
            raise RuntimeError(f"guest exit={match[2]}: {command}: {match[1]}")
        return match[1].strip()

    def close(self):
        self.dead = True
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()
        self.thread.join(timeout=2)
        self.log.close()


class Qmp:
    display = None  # Xvfb display for GL screenshots (xwd); class default for tests

    def __init__(self, path, name):
        self.name = name
        self.s = wait_for("QMP socket", lambda: Serial.connect(path), timeout=40)
        self.s.settimeout(120)
        self.file = self.s.makefile("rw")
        try:
            require("QMP" in json.loads(self.file.readline()), "invalid QMP greeting")
            self.cmd("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def cmd(self, execute, arguments=None):
        token = uuid.uuid4().hex
        request = {"execute": execute, "id": token}
        if arguments is not None:
            request["arguments"] = arguments
        self.file.write(json.dumps(request) + "\n")
        self.file.flush()
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            self.s.settimeout(max(0.01, deadline - time.monotonic()))
            line = self.file.readline()
            require(line, "QMP disconnected")
            response = json.loads(line)
            if response.get("id") == token:
                if "error" in response:
                    raise RuntimeError(f"QMP {execute}: {response['error']}")
                return response["return"]
        raise TimeoutError(f"QMP {execute} timeout")

    def tap(self, x, y, width, height):
        # Exactly one down/up pair, never a grid of taps that may increment twice.
        require(0 <= x < width and 0 <= y < height, "tap outside screenshot")
        # down/up 拆批 + 足够间隔：WebKit 的 click 合成需要 down/up 之间完成
        # 完整事件循环（TCG 模拟下 guest 很慢，80ms 不够）；移动到目标、
        # down、up 各自独立批次，间隔给足。up 后不立即移开指针（park 由
        # 调用方在等完 click 证据后另行处理），避免 move 打断 click 合成。
        pos = [("abs", "x", int(x * 32767 / width)), ("abs", "y", int(y * 32767 / height))]
        self.cmd("input-send-event", {"events": [
            {"type": t, "data": {"axis": a, "value": v}} for t, a, v in pos]})
        time.sleep(0.1)
        self.cmd("input-send-event", {"events": [
            {"type": "btn", "data": {"down": True, "button": "left"}}]})
        time.sleep(0.3)
        self.cmd("input-send-event", {"events": [
            {"type": "btn", "data": {"down": False, "button": "left"}}]})
        time.sleep(0.2)
        # 点击完成后 park 指针到屏幕外角（blank 检查要求光标不可见）。
        self.cmd("input-send-event", {"events": [
            {"type": "abs", "data": {"axis": "x", "value": 0}},
            {"type": "abs", "data": {"axis": "y", "value": 0}}]})

    def drag(self, x0, y0, x1, y1, width, height, steps=8, pause=0.06):
        # Press-move-release drag over the same virtio-tablet abs path as tap:
        # pointerdown at (x0,y0), stepped pointermove, pointerup at (x1,y1).
        for x, y in ((x0, y0), (x1, y1)):
            require(0 <= x < width and 0 <= y < height, "drag endpoint outside screenshot")

        def move_events(x, y):
            return [
                {"type": "abs", "data": {"axis": "x", "value": int(x * 32767 / width)}},
                {"type": "abs", "data": {"axis": "y", "value": int(y * 32767 / height)}}]

        self.cmd("input-send-event", {"events": move_events(x0, y0) + [
            {"type": "btn", "data": {"down": True, "button": "left"}}]})
        for i in range(1, steps + 1):
            self.cmd("input-send-event", {"events": move_events(
                x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)})
            time.sleep(pause)
        self.cmd("input-send-event", {"events": [
            {"type": "btn", "data": {"down": False, "button": "left"}}]})
        # Park the pointer like tap does, so it cannot hover-shift later shots.
        self.cmd("input-send-event", {"events": [
            {"type": "abs", "data": {"axis": "x", "value": 0}},
            {"type": "abs", "data": {"axis": "y", "value": 0}}]})

    def shot(self, label, blank=False):
        path = ARTIFACTS / f"{self.name}-{label}.ppm"
        if self.display:
            # GL 显示下 guest 表面不经 QEMU 帧缓冲（screendump: no surface）；
            # 从本设备自管 Xvfb 整屏抓取，仍是 P6 PPM，栅格比较逻辑不变。
            xwd = path.with_suffix(".xwd")
            subprocess.run(
                ["xwd", "-root", "-display", self.display, "-silent",
                 "-out", str(xwd)],
                check=True, timeout=30,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            # xwdtopnm 可能输出 16-bit PPM；归一化为 8-bit 供解析/比较。
            with open(path, "wb") as out:
                pnm = subprocess.Popen(
                    ["xwdtopnm", str(xwd)], stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL)
                subprocess.run(["pnmdepth", "255"], stdin=pnm.stdout,
                               stdout=out, check=True, timeout=30,
                               stderr=subprocess.DEVNULL)
                pnm.wait(timeout=5)
            xwd.unlink(missing_ok=True)
        else:
            self.cmd("screendump", {"filename": str(path)})
        raw = path.read_bytes()
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", raw)
        require(header is not None, "expected 8-bit P6 PPM")
        width, height = map(int, header.groups())
        require([width, height] == SPEC["resolution"], "screenshot resolution differs from baseline")
        pixels = raw[header.end():]
        require(len(pixels) == width * height * 3, "incomplete screenshot")
        # The opaque business layer covers the entire screen. Compare all
        # pixels: never crop away wrong layout, fallback content or old glyphs.
        left, top, right, bottom = 0, 0, width, height
        crop = pixels
        if blank:
            # Blank means a black overlay, not a different fallback screenshot.
            if not (sum(pixels) / len(pixels) < 3 and max(pixels) <= 12):
                raise RuntimeError("blank is not yet a black overlay")
        else:
            if not (sum(crop) / len(crop) > 8 and max(crop) - min(crop) > 8):
                raise RuntimeError("non-blank step has no visible nonuniform panel content")
        return {"sha256": hashlib.sha256(crop).hexdigest(),
                "width": width, "height": height, "crop": crop,
                "crop_bounds": [left, top, right, bottom], "path": path.name}

    def stable_shot(self, label, blank=False, different=None, same=None,
                    timeout=TIMEOUT):
        previous, count, comparisons = None, 0, {}

        def probe():
            nonlocal previous, count, comparisons
            try:
                shot = self.shot(label, blank=blank)
            except (OSError, ValueError, RuntimeError):
                previous, count, comparisons = None, 0, {}
                raise
            digest = shot["sha256"]
            comparisons = {}
            count = count + 1 if digest == previous else 1
            previous = digest
            if count < 3:
                return None
            comparisons = {}
            if different is not None:
                comparisons["different"] = compare_crops(shot, different)
            if same is not None:
                comparisons["same"] = compare_crops(shot, same)
            # A noisy old frame is still old. Do not weaken the freshness gate.
            if (different is not None and (
                    not comparisons["different"]["dimensions_match"] or
                    comparisons["different"]["equivalent"])) or (
                    same is not None and not comparisons["same"]["equivalent"]):
                return None
            return shot

        evidence = {"instance": self.name, "operation": label, "blank": blank,
                    "expected_screenshot": same["path"] if same is not None else None,
                    "rejected_screenshot": different["path"] if different is not None else None}
        try:
            shot = wait_for(f"stable screenshot {self.name}/{label}", probe,
                            timeout=timeout)
            source = ARTIFACTS / shot["path"]
            retained = source.with_name(f"{source.stem}-{shot['sha256'][:12]}.ppm")
            retained.write_bytes(source.read_bytes())
            shot["path"] = retained.name
            REPORT["raster_checks"].append({**evidence, "screenshot": shot["path"],
                                           "crop_sha256": shot["sha256"],
                                           "consecutive_frames": count,
                                           "comparisons": comparisons, "result": "passed"})
            return shot
        except TimeoutError as exc:
            REPORT["raster_checks"].append({**evidence, "crop_sha256": previous,
                                           "consecutive_frames": count,
                                           "comparisons": comparisons, "result": "failed"})
            raise TimeoutError(
                f"{exc}; last_crop_sha256={previous}; consecutive_frames={count}; "
                f"crop_comparisons={comparisons}"
            ) from exc

    def close(self):
        self.file.close()
        self.s.close()


class Device:
    def __init__(self, index, directory):
        self.name = f"qemu-{index + 1}"
        self.index = index
        self.directory = Path(directory) / self.name
        self.directory.mkdir()
        self.serial_path = Path(os.environ.get(
            f"SHU_QEMU_{index + 1}_SERIAL", str(self.directory / "serial.sock")))
        self.qmp_path = Path(os.environ.get(
            f"SHU_QEMU_{index + 1}_QMP", str(self.directory / "qmp.sock")))
        self.vnc = os.environ.get(f"SHU_QEMU_{index + 1}_VNC", f"127.0.0.1:{index}")
        self.process = self.serial = self.qmp = self.log = None
        self.display_mode = self.display = self.xvfb = self.wm = None
        self.owns_sockets = False
        self.device_id = self.boot_id = None
        self.last_diagnostic = None
        self.record = {"instance": self.name, "vnc": self.vnc, "samples": []}
        REPORT["devices"].append(self.record)

    def start(self):
        for base in ("rootfs.ext2", "data.ext4"):
            backing = (IMAGES / base).resolve()
            require(backing.is_file(), f"required existing image missing: {backing}")
            # The shared backing is left journal-dirty whenever a smoke/G0 run
            # boots it writable and QEMU dies without shutdown; a readonly=on
            # block device then cannot replay the journal and the guest VFS
            # panics. Repair is idempotent and near-instant on clean images.
            subprocess.run(["e2fsck", "-p", str(backing)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            overlay = self.directory / f"{base}.qcow2"
            if not overlay.exists():
                subprocess.run(["qemu-img", "create", "-f", "qcow2", "-F", "raw",
                                "-b", str(backing), str(overlay)],
                               check=True, stdout=subprocess.DEVNULL)
        for path in (self.serial_path, self.qmp_path):
            require(not path.exists(), f"refusing to replace existing socket: {path}")
            path.parent.mkdir(parents=True, exist_ok=True)
        self.log = open(ARTIFACTS / f"{self.name}-qemu.log", "ab")
        self.started = time.monotonic()
        env = os.environ.copy()
        if QEMU_GL:
            # virgl：GLES 合成路径提供 WebGL2；-nodefaults 规避 Ubuntu
            # QEMU 缺失的 efi-virtio.rom（与 run-qemu.sh 同因）。xres/yres
            # 固定设备首选模式——窗口尺寸会覆盖它，故还必须配合 WM 全屏。
            width, height = SPEC["resolution"]
            self.display_mode, self.display, self.xvfb, self.wm = \
                start_device_display()
            if self.display:
                env["DISPLAY"] = self.display
            gpu_args = ["-nodefaults", "-device",
                        f"virtio-gpu-gl-pci,romfile=,edid=off,"
                        f"xres={width},yres={height}"]
            display_args = ["-display", self.display_mode]
            append = "root=/dev/vda ro console=ttyAMA0 xuanji.gl=virgl"
        else:
            gpu_args = ["-device", "virtio-gpu-pci"]
            display_args = ["-display", "none", "-vnc", self.vnc]
            append = "root=/dev/vda ro console=ttyAMA0"
        self.process = subprocess.Popen([
            "qemu-system-aarch64", *qemu_runtime_args(),
            *gpu_args, "-device", "virtio-tablet-pci",
            "-device", "virtio-keyboard-pci",
            *display_args,
            "-serial", f"unix:{self.serial_path},server,nowait",
            "-qmp", f"unix:{self.qmp_path},server,nowait",
            "-kernel", str(IMAGES / "Image"),
            "-append", append,
            # readonly=on is the root-ro enforcement (guest init attempts a
            # remount,rw which must fail; bootstrap asserts ro mount options
            # and superblock). Requires a journal-clean backing — repaired
            # by the e2fsck preflight in start().
            "-drive", f"file={self.directory}/rootfs.ext2.qcow2,format=qcow2,if=virtio,readonly=on",
            # The data image keeps its built UUID for fstab; different qcow2
            # overlays are the only writable media. It is the second disk, vdb.
            "-drive", f"file={self.directory}/data.ext4.qcow2,format=qcow2,if=virtio",
            "-netdev", "user,id=n0", "-device",
            f"virtio-net-pci,netdev=n0,romfile=,mac=52:54:00:12:34:{self.index + 1:02x}"],
            stdout=self.log, stderr=subprocess.STDOUT, env=env)
        self.owns_sockets = True
        # Attach before starting/bootstraping the next instance: nowait serial
        # drops early output with no client, including the one-time shell prompt.
        # The pump keeps draining both consoles throughout serial bootstrap.
        self.serial = Serial(self.serial_path, ARTIFACTS / f"{self.name}-serial.log")

    def bootstrap(self):
        self.qmp = Qmp(self.qmp_path, self.name)
        self.qmp.display = self.display
        # An already-booted shell prints a fresh prompt; during early boot the
        # eventual getty prompt is still captured by the attached serial pump.
        self.serial.send("")
        self.serial.expect(r"(?m)^# [ \t]*\r?$", timeout=300)
        self.serial.run("stty columns 1000")
        font = "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc"
        self.serial.run(f"test -s {font} && test ! -e /usr/share/fonts/xuanji/xuanji-subset.ttf")
        charset = self.serial.run(f"fc-query --format '%{{charset}}\\n' {font}")
        points = font_codepoints(charset)
        required_text = "服务暂时不可用，请稍后重试"
        missing = sorted(set(required_text) - {chr(point) for point in points})
        require(not missing, f"full CJK font missing UI characters: {missing}")
        self.record["font_coverage"] = {"font": font, "codepoint_count": len(points),
                                         "required_text": required_text, "missing": missing,
                                         "subset_absent": True}
        mounts = self.serial.run("cat /proc/mounts")
        require(re.search(r"(?m)^/dev/vdb /data ext4 rw[, ]", mounts),
                f"{self.name}: /data must be real rw vdb ext4; got {mounts}")
        # Linux may expose the root source as /dev/root (or rootfs). Verify
        # the mounted filesystem's actual major:minor, not its display name.
        mountinfo = self.serial.run("cat /proc/self/mountinfo")
        root_mounts = [line.split() for line in mountinfo.splitlines()
                       if len(line.split()) >= 10 and line.split()[4] == "/"]
        require(len(root_mounts) == 1, f"expected one root mount: {mountinfo}")
        root_mount = root_mounts[0]
        vda_dev_raw = self.serial.run("cat /sys/class/block/vda/dev")
        # 串口输出可能混入内核日志行（如 memfd_create 告警），只取纯 major:minor 行。
        vda_dev_lines = [ln.strip() for ln in vda_dev_raw.splitlines()
                         if re.fullmatch(r"\d+:\d+", ln.strip())]
        require(len(vda_dev_lines) == 1, f"unreadable vda dev: {vda_dev_raw!r}")
        vda_dev = vda_dev_lines[0]
        require(root_mount[2] == vda_dev and "ro" in root_mount[5].split(","),
                f"root must be read-only vda ({vda_dev}): {root_mount}")
        separator = root_mount.index("-")
        require("ro" in root_mount[separator + 3].split(","),
                "root filesystem superblock is not read-only")
        self.record["root_mount"] = {"source": root_mount[separator + 2],
                                     "major_minor": vda_dev, "options": root_mount[5]}
        self.device_id = self.serial.run("cat /run/xuanji/device_id")
        self.boot_id = self.serial.run("cat /run/xuanji/boot_id")
        require(re.fullmatch(r"[a-zA-Z0-9_-]+", self.device_id), "invalid device identity")
        require(self.boot_id and self.serial.run("cat /data/identity/device_id") == self.device_id,
                "bootstrap persistent identity differs from runtime identity")
        marker = self.record.get("owner_marker")
        if marker is None:
            marker = uuid.uuid4().hex
            self.serial.run(f"printf '%s' '{marker}' > /data/e2e-owner; sync")
            self.record["bootstrap_seconds"] = time.monotonic() - self.started
        else:
            require(self.serial.run("cat /data/e2e-owner") == marker,
                    "QEMU reboot lost its persistent /data marker")
        self.record.update(device_id=self.device_id, boot_id=self.boot_id,
                           data_mount="/dev/vdb", owner_marker=marker)
        url = wait_for("native discovery URL", lambda: self.serial.run("cat /tmp/xuanji-url"),
                       lambda text: text.startswith("http://127.0.0.1:8088/?ws="), 90)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        require(query.get("device") == [self.device_id] and query.get("boot") == [self.boot_id],
                f"native entry identity mismatch: {url}")
        self.serial.run("wget -q -O- http://127.0.0.1:8088/ | grep -q '<!DOCTYPE html>'")
        device = wait_for("identity-specific registration", lambda: rows(
            "SELECT * FROM devices WHERE device_id=? AND boot_id=? AND connection_id IS NOT NULL",
            (self.device_id, self.boot_id)), timeout=360)
        require(rows("SELECT * FROM surfaces WHERE device_id=? AND surface_id='main'",
                     (self.device_id,)), "main capability not registered")
        self.record.setdefault("native_ready_seconds", time.monotonic() - self.started)
        self.record["native_connection_id"] = device[0]["connection_id"]
        # Explicit opt-in diagnostics on the real page, not JS evaluation/mock.
        # One initial instrumentation restart is excluded from native boot time.
        # Native discovery owns the URL. Opt in through its product marker;
        # never assemble or overwrite /tmp/xuanji-url from the driver.
        self.serial.run("touch /tmp/xuanji-debug /tmp/xuanji-diagnostics")
        self.serial.run("/usr/lib/xuanji/xuanji-discovery once", timeout=45)

        def native_diagnostics_url(text):
            parsed = urllib.parse.urlsplit(text)
            params = urllib.parse.parse_qs(parsed.query)
            return (parsed.scheme == "http" and parsed.netloc == "127.0.0.1:8088" and
                    params.get("diagnostics") == ["1"] and
                    params.get("device") == [self.device_id] and
                    params.get("boot") == [self.boot_id] and bool(params.get("ws")))

        wait_for("native diagnostics URL", lambda: self.serial.run("cat /tmp/xuanji-url"),
                 native_diagnostics_url, timeout=45)
        self.serial.run("/etc/init.d/S50cog restart", timeout=45)
        wait_for("native diagnostics URL after restart", lambda: self.serial.run("cat /tmp/xuanji-url"),
                 native_diagnostics_url, timeout=45)
        wait_for(f"{self.name} instrumented WS ready", self.status,
                 lambda item: item["connected"])
        wait_for(f"{self.name} real-page diagnostics ready", self.guest,
                 lambda item: item["connected"])
        # Discovery may perform one additional serialized restart. Capture the
        # final browser identity only after a short stable, live-page interval.
        previous, stable_since = None, time.monotonic()

        def settled():
            nonlocal previous, stable_since
            identity = self.cog_identity()
            live = self.guest()
            if identity != previous or not live["connected"]:
                previous, stable_since = identity, time.monotonic()
            return identity if live["connected"] and time.monotonic() - stable_since >= 5 else None

        identity = wait_for("final diagnostic Cog identity", settled, timeout=60)
        require(self.serial.run("cat /run/xuanji/device_id") == self.device_id and
                self.serial.run("cat /run/xuanji/boot_id") == self.boot_id,
                "discovery changed native runtime identity")
        self.record["diagnostics_cog_identity"] = identity
        self.record["diagnostics_ready_seconds"] = time.monotonic() - self.started
        ok(f"{self.name}: native bootstrap, rw /data, persistent identity, actual registration")

    @property
    def prefix(self):
        return f"/v1/devices/{self.device_id}"

    def status(self):
        # Required main-agent contract: status is derived from actual live WS,
        # ACK and ping paths, not devices.last_seen (only updated at hello).
        try:
            state = http("GET", self.prefix + "/status")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise AssertionError("missing real-WS observability: GET /v1/devices/{dev}/status; "
                                     "need connected, connection_id, boot_id, ping_seq, ack.main") from exc
            raise
        require({"connected", "connection_id", "boot_id", "ping_seq", "ack"} <= state.keys(),
                f"incomplete real-WS diagnostics: {state}")
        require(state["boot_id"] == self.boot_id, "status boot identity mismatch")
        return state

    def guest(self):
        # No cross-clock timestamp subtraction: prove liveness by observing a
        # new snapshot within ten host seconds. A new document must advance too.
        deadline = time.monotonic() + 10
        previous = self.last_diagnostic
        last = None
        while time.monotonic() < deadline:
            try:
                state = json.loads(self.serial.run(
                    f"cat {GUEST_DIAGNOSTICS}", timeout=max(0.01, deadline - time.monotonic())))
                require({"connected", "business_visible", "session_id", "view_rev", "display",
                         "diag_seq", "page_id", "sent_at",
                         "page_markers", "marker_seq"} <= state.keys(),
                        f"incomplete guest diagnostics: {state}")
                require(type(state["diag_seq"]) is int and state["diag_seq"] >= 0 and
                        isinstance(state["page_id"], str) and bool(state["page_id"]) and
                        state["sent_at"] is not None, "invalid diagnostic freshness metadata")
                if previous is not None and state["page_id"] == previous["page_id"]:
                    require(state["diag_seq"] >= previous["diag_seq"], "diagnostic sequence regressed")
                    if (state["diag_seq"] > previous["diag_seq"] and
                            state["sent_at"] != previous["sent_at"]):
                        self.last_diagnostic = state
                        return state
                else:
                    previous = state  # Never trust the first file/new page alone.
                last = state
            except (OSError, ValueError, RuntimeError) as exc:
                last = str(exc)
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        raise RuntimeError(f"fresh real-page diagnostics unavailable within 10s: {last!r}")

    def ack(self, revision, session=None, connection=None):
        def probe():
            state = self.status()
            ack = state["ack"].get("main", {})
            polled = http("GET", self.prefix + "/surfaces/main")
            require({"view_rev", "acked_view_rev", "session_id", "ui"} <= polled.keys(),
                    f"incomplete surface poll API: {polled}")
            return state if polled["view_rev"] == revision and polled["acked_view_rev"] == revision and (
                state["connected"] and ack.get("view_rev") == revision) and (
                ack.get("connection_id") == state["connection_id"] and
                (connection is None or state["connection_id"] != connection)) else None
        state = wait_for(f"{self.name} actual render ACK rev={revision}", probe)
        diagnostic = wait_for(f"{self.name} actual DOM rev={revision}", self.guest,
                              lambda item: item["connected"] and item["view_rev"] == revision and (
                                  session is None or item["session_id"] == session))
        return state, diagnostic

    def page_markers_since(self, cursor):
        """Diagnostics-relayed XUANJI_* markers newer than ``cursor``.

        The generated page runs in a sandboxed iframe whose console does not
        reach /tmp/cog.log; the shell relays whitelisted markers into
        /run/xuanji/diagnostics.json with a monotonic sequence.
        """
        state = self.guest()
        items = state.get("page_markers")
        require(isinstance(items, list),
                "guest diagnostics missing page_markers")
        return [item for item in items
                if isinstance(item, dict)
                and isinstance(item.get("seq"), int)
                and item["seq"] > cursor
                and isinstance(item.get("marker"), str)]

    def present(self, text, session=None, ui=None):
        session = session or f"s-{self.name}"
        return http("POST", self.prefix + "/surfaces/main/present", {
            "event_id": uuid.uuid4().hex, "session_id": session, "display": "on",
            "ui": ui or text_panel_surface(text)})

    def rendered(self, message, label, different=None, same=None, settle=None,
                 stable=True):
        identity = self.cog_identity()
        start = time.monotonic()
        state = view(self)
        require(state["view_rev"] == message["view_rev"], "unexpected persisted revision")
        require(state["session_id"] == message["session_id"], "unexpected persisted session")
        if "ui" in message:
            require(state["ui"] == message["ui"], "unexpected persisted UI")
        if "display" in message:
            require(state["display"] == message["display"], "unexpected persisted display")
        _, diagnostic = self.ack(message["view_rev"], message["session_id"])
        require(state["display"] == "on" and diagnostic["business_visible"],
                f"{label}: fallback/blank is not a business frame")
        acknowledged = time.monotonic()
        if settle is not None:
            settle()
        # Pages that declared continuous animation skip the stable-frame
        # gate: one fresh frame plus the colorful/colorful-ratio checks
        # carried by the caller is the render evidence.
        shot = (self.qmp.stable_shot(label, different=different, same=same)
                if stable else self.qmp.shot(label))
        REPORT["raster_checks"][-1]["expected_view"] = {
            "device_id": self.device_id, "session_id": message["session_id"],
            "view_rev": message["view_rev"], "display": state["display"], "ui": state["ui"]}
        require(self.cog_identity() == identity, f"Cog restarted while rendering {label}")
        REPORT["latencies"].append({"instance": self.name, "operation": label,
                                    "view_rev": state["view_rev"],
                                    "post_response_ack_poll_seconds": acknowledged - start,
                                    "ack_and_stable_crop_seconds": time.monotonic() - start})
        return shot

    def cog_identity(self):
        pid = self.serial.run("pidof cog")
        require(re.fullmatch(r"\d+", pid), f"expected exactly one Cog: {pid}")
        stat = self.serial.run(f"cat /proc/{pid}/stat")
        return pid, stat[stat.rfind(")") + 2:].split()[19]

    def link(self, up):
        self.qmp.cmd("set_link", {"name": "n0", "up": up})

    def offline(self):
        wait_for(f"{self.name} server disconnected", self.status,
                 lambda item: not item["connected"], timeout=TIMEOUT)
        wait_for(f"{self.name} stale business DOM removed", self.guest,
                 lambda item: not item["connected"] and not item["business_visible"])

    def sample(self, label):
        raw = self.serial.run(
            "printf 'MEM\\n'; cat /proc/meminfo; printf 'CPU\\n'; cat /proc/stat; "
            "printf 'UPTIME\\n'; cat /proc/uptime; "
            "for p in $(pidof cog WPEWebProcess WPENetworkProcess); do "
            "printf 'PROC:%s\\n' \"$p\"; cat /proc/$p/stat; "
            "cat /proc/$p/status; done")
        require("MemAvailable:" in raw and re.search(r"(?m)^cpu \s*\d+", raw),
                "invalid /proc resource sample")
        (ARTIFACTS / f"{self.name}-{label}-proc.txt").write_text(raw)
        mem = {key: int(value) for key, value in re.findall(r"(?m)^(\w+):\s+(\d+) kB", raw)}
        cpu = [int(value) for value in re.search(r"(?m)^cpu\s+(.+)$", raw)[1].split()]
        processes = []
        for block in raw.split("PROC:")[1:]:
            lines = block.splitlines()
            stat = lines[1]
            fields = stat[stat.rfind(")") + 2:].split()
            rss = re.search(r"(?m)^VmRSS:\s+(\d+) kB", block)
            require(rss is not None, f"missing live process RSS: {lines[0]}")
            processes.append({"pid": int(lines[0]), "start_ticks": int(fields[19]),
                              "cpu_ticks": int(fields[11]) + int(fields[12]),
                              "rss_kib": int(rss[1])})
        require(processes, "no guest browser processes sampled")
        host_stat = Path(f"/proc/{self.process.pid}/stat").read_text()
        host_fields = host_stat[host_stat.rfind(")") + 2:].split()
        host_status = Path(f"/proc/{self.process.pid}/status").read_text()
        host_rss = re.search(r"(?m)^VmRSS:\s+(\d+) kB", host_status)
        require(host_rss is not None, "missing owned QEMU RSS")
        self.record["samples"].append({"label": label, "host_monotonic": time.monotonic(),
                                       "memory_kib": mem, "cpu_ticks": cpu,
                                       "processes": processes, "rss_kib": sum(p["rss_kib"] for p in processes),
                                       "qemu_host": {"pid": self.process.pid,
                                                     "rss_kib": int(host_rss[1]),
                                                     "cpu_ticks": int(host_fields[11]) + int(host_fields[12])}})

    def dump_failure(self):
        """Bounded best-effort guest evidence, never replace the original error."""
        if self.serial is None or self.serial.dead:
            return
        probes = {
            "cog": "tail -c 65536 /tmp/cog.log; "
                   "printf '\\nCOGLOG-WC\\n'; wc -c /tmp/cog.log; "
                   "printf '\\nCOGLOG-CRASH-HITS\\n'; "
                   "grep -a -n -i -E 'crash|gpu|terminat|abort|out of memory|oom|"
                   "killed|segfault|lost|failed to|cannot|error' /tmp/cog.log "
                   "| tail -40; true",
            "proc-state": "pidof cog WPEWebProcess WPENetworkProcess; "
                         "for p in $(pidof cog WPEWebProcess WPENetworkProcess); do "
                         "printf 'PROC:%s ' \"$p\"; "
                         "awk '{print \"start_ticks=\"$22, \"state=\"$3}' /proc/$p/stat 2>/dev/null; "
                         "grep -E 'VmRSS|Threads' /proc/$p/status 2>/dev/null; done; "
                         "head -3 /proc/meminfo; printf '\nDMESG-TAIL\\n'; dmesg | tail -25; true",
            "page-markers": f"grep -a 'XUANJI_' {GUEST_DIAGNOSTICS} 2>/dev/null "
                            "| tail -c 8192; true",
            "native-url": "cat /tmp/xuanji-url; cat /run/xuanji/device_id; cat /run/xuanji/boot_id",
            "httpd": "pidof httpd; ps; wget -T 3 -S -O /dev/null http://127.0.0.1:8088/; "
                     "ls -l /tmp/xuanji-debug /tmp/xuanji-diagnostics; "
                     "ls -l /usr/share/xuanji/shell /usr/share/xuanji/shell/cgi-bin",
            "diagnostics": f"ls -l {GUEST_DIAGNOSTICS}; tail -c 65536 {GUEST_DIAGNOSTICS}",
            "httpd-config": "for f in /etc/httpd.conf /etc/busybox/httpd.conf "
                            "/usr/share/xuanji/shell/httpd.conf /tmp/httpd.conf; do "
                            "if test -f \"$f\"; then printf '\\nCONFIG:%s\\n' \"$f\"; "
                            "tail -c 8192 \"$f\"; fi; done; "
                            "tail -c 32768 /etc/init.d/S45xuanji-bootstrap; true",
        }
        for label, command in probes.items():
            try:
                # Cap the serial frame as well as the artifact. Preserve stderr
                # while allowing absent files/404 to remain useful evidence.
                output = self.serial.run(
                    f"{{ {command}; }} 2>&1 | tail -c 65536; true", timeout=8)
                (ARTIFACTS / f"{self.name}-failure-{label}.txt").write_text(output[-65536:])
            except BaseException as exc:
                REPORT.setdefault("failure_diagnostic_errors", []).append(
                    {"instance": self.name, "probe": label, "error": f"{type(exc).__name__}: {exc}"})

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        errors = []
        for resource in (self.qmp, self.serial, self.log):
            if resource is not None:
                try:
                    resource.close()
                except Exception as exc:
                    errors.append(str(exc))
        self.process = self.serial = self.qmp = self.log = None
        stop_device_display(self.wm, self.xvfb)
        self.display_mode = self.display = self.xvfb = self.wm = None
        if self.owns_sockets:
            for path in (self.serial_path, self.qmp_path):
                if path.exists() and path.is_socket():
                    path.unlink()
            self.owns_sockets = False
        require(not errors, f"{self.name} resource cleanup: {errors}")

    def reboot(self):
        old_device, old_boot = self.device_id, self.boot_id
        self.serial.run("sync")
        self.close()
        self.start()
        self.bootstrap()
        require(self.device_id == old_device and self.boot_id != old_boot,
                "full QEMU reboot must preserve device_id and change boot_id")
        self.record.setdefault("reboots", []).append({
            "previous_boot_id": old_boot, "boot_id": self.boot_id,
            "ready_seconds": time.monotonic() - self.started})


def unchanged(device, baseline, shot):
    if device is None:  # 单机模式没有 peer，跨设备隔离断言不适用
        return
    require(view(device) == baseline, f"cross-device DB mutation: {device.name}")
    device.ack(baseline["view_rev"], baseline["session_id"])
    device.qmp.stable_shot("isolation", same=shot)


def resync_check(device, peer):
    """A real debug-button tap must recover an unchanged-version snapshot."""
    before = view(device)
    raster = device.rendered(before, "resync-before")
    cog = device.cog_identity()
    connection = device.status()["connection_id"]
    if peer is not None:
        peer_view = view(peer)
        peer_raster = peer.rendered(peer_view, "resync-peer-before")
        peer_cog = peer.cog_identity()
        peer_connection = peer.status()["connection_id"]
    watermarks = rows("SELECT * FROM input_watermarks ORDER BY device_id, boot_id")
    diagnostic = device.guest()
    count = diagnostic.get("resync_count")
    require(type(count) is int and count >= 0, "real shell resync_count required")

    def pending(item):
        # Both names describe the real shell's reported resync state; no
        # default false, which could turn missing instrumentation into PASS.
        value = item.get("resync_pending", item.get("pending"))
        require(type(value) is bool, "real shell boolean resync pending required")
        return value

    require(not pending(diagnostic), "resync already pending before test")
    bounds = diagnostic.get("button_bounds", {}).get("surface.resync")
    require(bounds and all(key in bounds for key in ("x", "y", "width", "height")),
            "real DOM surface.resync button bounds required")
    require(bounds["width"] > 0 and bounds["height"] > 0, "empty resync button")
    start = time.monotonic()
    device.qmp.tap(bounds["x"] + bounds["width"] / 2,
                   bounds["y"] + bounds["height"] / 2, raster["width"], raster["height"])

    def completed(item):
        current = item.get("resync_count")
        require(type(current) is int and count <= current <= count + 1,
                f"resync counter reset or duplicate request: {item}")
        return (current == count + 1 and not pending(item) and item["connected"] and
                item["view_rev"] == before["view_rev"] and
                item["session_id"] == before["session_id"] and item["business_visible"])

    # Pending may begin and end between CGI polls. Count + completion, actual
    # same-revision ACK and stable pixels are required; observing pending=true
    # is not required and would be a race on a fast server.
    wait_for(f"{device.name} same-version resync complete", device.guest, completed)
    device.ack(before["view_rev"], before["session_id"])
    device.qmp.stable_shot("resync-same-version", same=raster)
    require(view(device) == before, "resync changed persisted view, revision or timestamp")
    require(device.cog_identity() == cog and device.status()["connection_id"] == connection,
            "resync restarted Cog or reconnected WS")
    require(completed(device.guest()), "late resync duplication or pending state")
    require(rows("SELECT * FROM input_watermarks ORDER BY device_id, boot_id") == watermarks,
            "debug resync tap leaked into business input")
    if peer is not None:
        unchanged(peer, peer_view, peer_raster)
        require(peer.cog_identity() == peer_cog and peer.status()["connection_id"] == peer_connection,
                "resync disturbed peer Cog or WS")
    REPORT.setdefault("resync", []).append({
        "device_id": device.device_id, "view_rev": before["view_rev"],
        "resync_count_before": count, "resync_count_after": count + 1,
        "same_crop_sha256": raster["sha256"],
        "tap_to_ack_and_stable_crop_seconds": time.monotonic() - start})
    ok(f"{device.name}: real resync button, same revision ACK/crop, unchanged DB view/Cog/WS/peer")


def agent_log_offsets():
    # Each interaction must have its own new evidence, never reuse a previous
    # request's 503 or provider failure. Host logs are real bind-mounted files.
    return {name: (ARTIFACTS / name).stat().st_size
            for name in ("agent.log", "shu.log")}


def agent_failure_evidence(offsets):
    logs = {}
    for name, offset in offsets.items():
        with (ARTIFACTS / name).open("rb") as stream:
            require(os.fstat(stream.fileno()).st_size >= offset, "Agent evidence log truncated")
            stream.seek(offset)
            logs[name] = stream.read(65536).decode("utf-8", "replace")
    # 兼容两代日志格式：agent 服务的 "agent provider X failed with Y"（agent_runtime）
    # 与枢侧 model_provider 的 "model provider X request failed with Y"。
    provider = re.search(r"(?:agent|model) provider (\w+) (?:request )?failed with (\w+)",
                         logs["agent.log"])
    response = re.search(r'POST /v1/agent/decide HTTP/1\.[01]" 503(?:\s|$)', logs["agent.log"])
    refused = "failed with AgentUnavailable; refusing to answer" in logs["agent.log"]
    controlled = "agent decision failed with AgentUnavailable; showing the error UI" in logs["shu.log"]
    if not (provider and response and refused and controlled):
        return None
    return {"name": provider[1], "result": "unavailable",
            "reason": f"provider request failed with {provider[2]}; real Agent HTTP 503; Shu AgentUnavailable controlled UI",
            "http_status": 503, "log_offsets": offsets,
            "evidence": [line for text in logs.values() for line in text.splitlines()
                         if "request failed with" in line or "AgentUnavailable" in line or
                         'POST /v1/agent/decide HTTP/' in line]}


def agent_success_evidence(state, offsets):
    with (ARTIFACTS / "agent.log").open("rb") as stream:
        require(os.fstat(stream.fileno()).st_size >= offsets["agent.log"],
                "Agent evidence log truncated")
        stream.seek(offsets["agent.log"])
        text = stream.read(65536).decode("utf-8", "replace")
    ui_hash = hashlib.sha256(json.dumps(
        state["ui"], ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    ).encode()).hexdigest()
    decisions = []
    for line in text.splitlines():
        if "model decision verified " in line:
            try:
                decisions.append(json.loads(line.split("model decision verified ", 1)[1]))
            except ValueError:
                continue
    valid = [item for item in decisions if isinstance(item, dict)
             and item.get("name") in {"AnthropicProvider", "OpenAICompatibleProvider"}
             and item.get("session_id") == state["session_id"]
             and item.get("ui_sha256") == ui_hash and item.get("http_status") == 200
             and isinstance(item.get("model"), str) and item["model"]
             and isinstance(item.get("run_id"), str) and item["run_id"]]
    if len(valid) != 1 or not re.search(
            r'POST /v1/agent/decide HTTP/1\.[01]" 200(?:\s|$)', text):
        return None
    config = REPORT.get("provenance", {}).get("model_provider")
    require(config is not None, "real Agent success requires configured model provenance")
    require(valid[0]["name"] == config["name"] and valid[0]["model"] == config["model"],
            "real Agent response differs from configured provider/model")
    return {**valid[0], "result": "available", "log_offsets": offsets}


def classify_agent_response(device, state, operation, offsets):
    fallback = "服务暂时不可用" in json.dumps(state["ui"], ensure_ascii=False)

    def probe():
        # Business text is not an error classification. Fresh session/UI-hash
        # verified HTTP 200 evidence wins, even if the model quotes the notice.
        success = agent_success_evidence(state, offsets)
        failure = agent_failure_evidence(offsets)
        require(not (success and failure), "ambiguous Agent response: fresh success and failure evidence")
        if success:
            return "success", success
        if fallback and failure:
            return "failure", failure
        return None

    outcome, evidence = wait_for(
        "fresh verified Agent HTTP 200 or controlled HTTP 503 evidence", probe, timeout=10)
    if outcome == "success":
        REPORT["external_dependencies"]["agent"] = evidence
        REPORT.setdefault("agent_interactions", []).append({
            "device_id": device.device_id, "operation": operation,
            "view_rev": state["view_rev"], "result": "real_agent_response",
            "ai_answer_verified": True, "dependency_evidence": evidence})
        return False
    # Record the blocked dependency even when strict mode then fails. Absence
    # of actual 503/provider evidence is a failure in both modes.
    REPORT["external_dependencies"]["agent"] = evidence
    REPORT["external_dependency_status"] = "blocked"
    missing = "real Agent/model answer: external dependency unavailable (actual provider failure and HTTP 503)"
    if missing not in REPORT["not_covered"]:
        REPORT["not_covered"].append(missing)
    REPORT.setdefault("agent_interactions", []).append({
        "device_id": device.device_id, "operation": operation, "view_rev": state["view_rev"],
        "result": "wake_controlled_degradation" if operation == "wake" else "controlled_degradation",
        "ai_answer_verified": False, "dependency_evidence": evidence})
    require(AGENT_REQUIRED == "0", "required real Agent answer unavailable (verified provider failure / HTTP 503)")
    return True


def independent_checks(device, peer):
    print(f"=== independent present/patch/touch/replay/blank: {device.name} ===", flush=True)
    peer_view = view(peer) if peer is not None else None
    peer_shot = peer.rendered(peer_view, "peer-baseline") if peer is not None else None
    before_present = device.rendered(view(device), "present-before")
    message = device.present("", ui=counter_surface(
        f"{device.name} PRESENT 1111111111111111"))
    present = device.rendered(message, "present", different=before_present)
    unchanged(peer, peer_view, peer_shot)
    patch_value = f"{device.name} PATCH WWWWWWWWWWWWWWWW"
    patch_body = {"session_id": message["session_id"],
                  "base_view_rev": message["view_rev"],
                  "ops": [dm_op("/counter/value", patch_value)], "display": "on"}
    patch = http("POST", device.prefix + "/surfaces/main/patch", patch_body)
    require(patch["view_rev"] == message["view_rev"] + 1
            and view(device)["ui"]["dataModel"]["counter"]["value"] == patch_value,
            "patch did not persist the updateDataModel value at next revision")
    patched = device.rendered(patch, "patch", different=present)
    # Stale patch must be rejected, with no mutation on either device.
    before = view(device)
    try:
        http("POST", device.prefix + "/surfaces/main/patch", patch_body)
    except urllib.error.HTTPError as exc:
        require(exc.code == 409, f"stale patch status={exc.code}")
    else:
        raise AssertionError("stale patch accepted")
    require(view(device) == before, "rejected patch mutated DB")
    unchanged(peer, peer_view, peer_shot)
    seq = rows("SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
               (device.device_id, device.boot_id))
    old_seq = seq[0]["input_seq"] if seq else 0
    ui_before_touch = view(device)["ui"]
    agent_offsets = agent_log_offsets()
    device.qmp.tap(patched["width"] // 2, patched["height"] // 2,
                   patched["width"], patched["height"])
    agent_view = wait_for("touch through real Agent", lambda: view(device),
                          lambda state: state["view_rev"] > patch["view_rev"] and
                          state["ui"] != ui_before_touch)
    seq = rows("SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
               (device.device_id, device.boot_id))
    require(seq and seq[0]["input_seq"] == old_seq + 1, "one touch did not produce exactly one input")
    require(agent_view["view_rev"] == patch["view_rev"] + 1,
            "single touch must advance surface revision exactly once")
    degraded = classify_agent_response(device, agent_view, "touch", agent_offsets)
    touched = device.rendered(agent_view, "agent-controlled-degradation" if degraded else "agent",
                              different=patched)
    unchanged(peer, peer_view, peer_shot)
    if degraded:
        ok(f"{device.name}: 触控→枢→真实Agent503→受控降级（非AI答复；单输入/版本/DOM/peer验收）")
    else:
        ok(f"{device.name}: touch through real Agent answer, exact input/revision and isolated DOM")

    # Stop the real browser (not QEMU) and stage the next snapshot offline.
    old_connection = device.status()["connection_id"]
    device.serial.run("/etc/init.d/S50cog stop", timeout=45)
    wait_for("Cog stopped/disconnected", device.status, lambda state: not state["connected"])
    replay = device.present(f"{device.name} OFFLINE REPLAY 888888888888")
    require(view(device)["view_rev"] == replay["view_rev"], "offline snapshot not committed")
    unchanged(peer, peer_view, peer_shot)
    device.serial.run("/etc/init.d/S50cog start", timeout=45)
    device.ack(replay["view_rev"], replay["session_id"], connection=old_connection)
    replay_shot = device.rendered(replay, "replay", different=touched)
    require(device.serial.run("cat /run/xuanji/device_id") == device.device_id and
            device.serial.run("cat /run/xuanji/boot_id") == device.boot_id and
            device.serial.run("cat /data/e2e-owner") == device.record["owner_marker"],
            "Cog restart changed persistent/boot identity")
    unchanged(peer, peer_view, peer_shot)

    cog = device.cog_identity()
    device.link(False)
    try:
        device.offline()
        fallback = device.qmp.shot("network-fallback")
        require(not compare_crops(fallback, replay_shot)["equivalent"], "stale business screenshot offline")
        latest = device.present(f"{device.name} NETWORK LATEST MMMMMMMMMMMMMMMM")
        unchanged(peer, peer_view, peer_shot)
    finally:
        device.link(True)
    latest_shot = device.rendered(latest, "network-latest", different=replay_shot)
    require(device.cog_identity() == cog, "network reconnect restarted Cog")

    blank_cog = device.cog_identity()
    power_before = device.guest()
    power_count = power_before.get("power_ack_count")
    require(type(power_count) is int and power_count >= 0,
            "real native power_ack_count required before blank")
    blank = http("POST", device.prefix + "/surfaces/main/blank", {"reason": "e2e", "wake_mask": ["touch"]})
    require(view(device)["ui"] is None and view(device)["display"] == "off", "blank not committed")
    device.ack(blank["view_rev"])

    def native_blank_ack(item):
        count = item.get("power_ack_count")
        require(item["page_id"] == power_before["page_id"],
                "blank unexpectedly replaced the page instead of native bridge ACK")
        require(type(count) is int and count >= power_count,
                "missing/regressed real native power ACK counter")
        return (count > power_count and item.get("power_mode") == "unsupported" and
                item["view_rev"] == blank["view_rev"] and item["display"] == "off")

    power_after = wait_for("blank real postMessage/native/JS ACK", device.guest, native_blank_ack)
    REPORT.setdefault("power_bridge", []).append({
        "device_id": device.device_id, "view_rev": blank["view_rev"],
        "power_ack_count_before": power_count,
        "power_ack_count_after": power_after["power_ack_count"],
        "power_mode": power_after["power_mode"], "hardware_dpms_verified": False})
    device.qmp.stable_shot("blank", blank=True)
    unchanged(peer, peer_view, peer_shot)
    # Stay blank across multiple heartbeat periods, beyond the server's 75s sweep.
    keepalive(device, duration=85)
    require(view(device)["view_rev"] == blank["view_rev"], "heartbeat churned blank revision")
    device.qmp.stable_shot("blank-kept", blank=True)
    require(device.cog_identity() == blank_cog, "blank/keepalive restarted Cog")
    wake_offsets = agent_log_offsets()
    wake_seq = rows("SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
                    (device.device_id, device.boot_id))
    wake_old_seq = wake_seq[0]["input_seq"] if wake_seq else 0
    device.qmp.tap(latest_shot["width"] // 2, latest_shot["height"] // 2,
                   latest_shot["width"], latest_shot["height"])
    woke = wait_for("blank touch wakes visible content", lambda: view(device),
                    lambda item: item["view_rev"] > blank["view_rev"] and
                    item["display"] == "on" and item["ui"] is not None)
    require(woke["view_rev"] == blank["view_rev"] + 1, "single wake must advance revision once")
    wake_seq = rows("SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
                    (device.device_id, device.boot_id))
    require(wake_seq and wake_seq[0]["input_seq"] == wake_old_seq + 1, "wake must produce one real input")
    wake_degraded = classify_agent_response(device, woke, "wake", wake_offsets)
    woke_shot = device.rendered(woke, "wake-controlled-degradation" if wake_degraded else "touch-wake")
    require(device.guest()["business_visible"], "touch wake did not restore content")
    if wake_degraded:
        ok(f"{device.name}: wake_controlled_degradation，真实Agent503后受控错误UI可见（非AI答复）")
    unchanged(peer, peer_view, peer_shot)
    restored = device.present(f"{device.name} RESTORED CONTENT 222222222222")
    device.rendered(restored, "restore-on", different=woke_shot)
    require(device.guest()["business_visible"] and view(device)["display"] == "on", "restore-on empty")
    unchanged(peer, peer_view, peer_shot)
    saved, saved_shot = view(device), device.rendered(view(device), "pre-reboot")
    device.reboot()
    require(view(device) == saved, "QEMU reboot mutated persisted snapshot")
    device.rendered(saved, "boot-replay", same=saved_shot)
    unchanged(peer, peer_view, peer_shot)
    ok(f"{device.name}: isolated present/patch/touch routing/Cog replay/WS fallback/blank/wake/QEMU boot replay; "
       f"Agent answer={'externaldependencyblocked' if degraded or wake_degraded else 'verified'}")


def keepalive(device, duration):
    initial = device.status()
    require(initial["connected"], "keepalive starts disconnected")
    require(isinstance(initial["ping_seq"], int), "real ping sequence must be observable")
    deadline = time.monotonic() + duration
    last = initial
    while time.monotonic() < deadline:
        time.sleep(5)
        last = device.status()
        require(last["connected"] and last["connection_id"] == initial["connection_id"],
                "heartbeat failed: connection expired or reconnected")
    require(last["ping_seq"] > initial["ping_seq"], "no real heartbeat progression")
    ok(f"{device.name}: heartbeat held same WS for {duration}s (including display off)")


def tap_counter(device):
    diagnostic = device.guest()
    bounds = diagnostic.get("button_bounds", {}).get("counter.increment")
    require(bounds and all(key in bounds for key in ("x", "y", "width", "height")),
            "real DOM counter.increment button bounds required; refusing blind multi-tap")
    shot = device.qmp.stable_shot("counter-before-tap")
    require(bounds["width"] > 0 and bounds["height"] > 0, "empty button bounds")
    start = time.monotonic()
    device.qmp.tap(bounds["x"] + bounds["width"] / 2,
                   bounds["y"] + bounds["height"] / 2, shot["width"], shot["height"])
    return start


def shared_checks(devices):
    print("=== two screens, one shared counter ===", flush=True)
    initial = http("POST", "/v1/shared/counters/demo")
    require(initial == {"key": "demo", "value": 0, "state_rev": 0}, "counter DB is not fresh")
    before = [device.rendered(view(device), "shared-before") for device in devices]
    for device in devices:
        http("POST", "/v1/shared/counters/demo/subscribe", {
            "device_id": device.device_id, "surface_id": "main", "session_id": "s-shared"})
        subscribed = view(device)
        require(subscribed["session_id"] == "s-shared" and
                subscribed["ui"]["dataModel"]["counter"]["value"] == 0,
                "shared initial session/counter incorrect")
    # A render ACK describes DOM submission, not the current DRM framebuffer.
    # Exclude each old private view and require both fresh static crops to match.
    shots = [devices[0].rendered(
        view(devices[0]), "shared-zero", different=before[0])]
    shots.append(devices[1].rendered(
        view(devices[1]), "shared-zero", different=before[1], same=shots[0]))
    REPORT["shared_initial"] = {
        "previous_crop_sha256": [shot["sha256"] for shot in before],
        "shared_crop_sha256": [shot["sha256"] for shot in shots], "raster_verified": True}
    REPORT["shared_initial"]["comparison"] = compare_crops(shots[1], shots[0])
    require(REPORT["shared_initial"]["comparison"]["equivalent"], "shared zero panels differ")
    for device in devices:
        ui = view(device)["ui"]
        by_id = {entry["id"]: entry["component"] for entry in ui["components"]}
        require(by_id["value"]["type"] == "Text" and
                by_id["inc"]["type"] == "Button" and
                by_id["inc"]["action"] == "counter.increment",
                "shared counter requires Column/Text/Button action contract")
    cogs = [device.cog_identity() for device in devices]
    revisions = [view(device)["view_rev"] for device in devices]
    subscribers = list(devices)
    detached_views = {}

    def increment(source, value, online):
        before = http("GET", "/v1/shared/counters/demo")
        require(before["value"] == value - 1, "unexpected pre-tap value")
        seq = rows("SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
                   (source.device_id, source.boot_id))
        old_seq = seq[0]["input_seq"] if seq else 0
        start = tap_counter(source)
        # 对照实验证据：tap 壳页原生按钮后，顶层文档是否收到合成的 click。
        shell_clicks = wait_for("shell click synthesis evidence",
                                lambda: [item["marker"] for item in source.page_markers_since(0)],
                                lambda ms: any(m.startswith("XUANJI_SHELL_CLICK:") for m in ms),
                                timeout=8)
        REPORT["shell_click"] = [m for m in shell_clicks
                                 if m.startswith("XUANJI_SHELL_CLICK:")][-1]
        state = wait_for("exact shared +1", lambda: http("GET", "/v1/shared/counters/demo"),
                         lambda item: item["value"] >= value)
        require(state["value"] == value and state["state_rev"] == before["state_rev"] + 1,
                "single tap did not increment value/state_rev exactly once")
        # Preserve measured server truth even if a subsequent raster assertion
        # fails; this field is not a claim that shared visual acceptance passed.
        REPORT["shared_counter"] = state
        expected_crop = None
        for index, device in enumerate(devices):
            persisted = view(device)
            if device not in subscribers:
                require(persisted == detached_views[device.device_id],
                        "shared increment pulled detached device back into shared Session")
                continue
            require(persisted["view_rev"] == revisions[index] + 1, "per-device view revision must advance once")
            require(persisted["session_id"] == "s-shared" and
                    persisted["ui"]["dataModel"]["counter"]["value"] == value,
                    "shared latest snapshot/session incorrect")
            revisions[index] = persisted["view_rev"]
            if device in online:
                shots[index] = device.rendered(
                    persisted, f"shared-{value}", different=shots[index], same=expected_crop)
                expected_crop = shots[index]
        synchronized = time.monotonic()
        time.sleep(5)  # Detect delayed duplicate input instead of stopping at first +1.
        require(http("GET", "/v1/shared/counters/demo") == state, "delayed double increment")
        seq = rows("SELECT input_seq FROM input_watermarks WHERE device_id=? AND boot_id=?",
                   (source.device_id, source.boot_id))
        require(seq and seq[0]["input_seq"] == old_seq + 1,
                "counter tap must produce exactly one real input")
        require([view(device)["view_rev"] for device in devices] == revisions,
                "delayed duplicate surface version")
        REPORT["latencies"].append({"operation": "shared-counter", "value": value,
                                    "source": source.device_id,
                                    "view_revs": list(revisions),
                                    "tap_to_all_online_ack_and_stable_crop_seconds": synchronized - start})
        return state

    increment(devices[0], 1, devices)
    require(compare_crops(shots[1], shots[0])["equivalent"], "shared value=1 panels differ")
    # Exercise both input sources, not only broadcast reception.
    increment(devices[1], 2, devices)
    require(compare_crops(shots[1], shots[0])["equivalent"], "shared value=2 panels differ")
    offline = devices[1]
    old_connection = offline.status()["connection_id"]
    offline.link(False)
    try:
        offline.offline()
        fallback = offline.qmp.shot("shared-offline")
        require(not compare_crops(fallback, shots[1])["equivalent"], "shared offline retained business pixels")
        increment(devices[0], 3, [devices[0]])
        final = increment(devices[0], 4, [devices[0]])
        require(not offline.guest()["business_visible"], "offline shared business page reappeared")
    finally:
        offline.link(True)
    offline.ack(revisions[1], "s-shared", connection=old_connection)
    observed = offline.qmp.shot("shared-reconnect-observed")
    REPORT["shared_reconnect"] = {
        "expected_counter": final, "views": [view(device) for device in devices],
        "guest_diagnostics": [device.guest() for device in devices],
        "expected_crop_sha256": shots[0]["sha256"],
        "first_observed_crop_sha256": observed["sha256"], "raster_verified": False}
    # ACK/DOM and three stable frames alone can describe a stale framebuffer.
    # Demand source crop equivalence with only bounded pixel noise; no input,
    # CSS masking, cropped-out business pixels, blur or Cog restart.
    shots[1] = offline.rendered(view(offline), "shared-reconnect-latest", same=shots[0])
    REPORT["shared_reconnect"]["raster_verified"] = True
    REPORT["shared_reconnect"]["comparison"] = compare_crops(shots[1], shots[0])
    require(REPORT["shared_reconnect"]["comparison"]["equivalent"],
            "reconnected panel did not show latest shared value")
    require(http("GET", "/v1/shared/counters/demo") == final, "reconnect incremented counter")
    for device, identity in zip(devices, cogs):
        require(device.cog_identity() == identity, "shared updates/reconnect restarted Cog")
    REPORT["shared_counter"] = final
    ok("shared counter: both sources exact +1, both ACK/crops, offline progress, reconnect latest")

    # Switch sessions without replacing Cog; counter state and the peer remain intact.
    for device, peer in ((devices[0], devices[1]), (devices[1], devices[0])):
        peer_view = view(peer)
        peer_shot = peer.rendered(peer_view, "session-peer")
        identity = device.cog_identity()
        message = device.present(f"{device.name} NEW SESSION XXXXXXXXXXXX", f"s-final-{device.name}")
        shots[device.index] = device.rendered(
            message, "session-switch", different=shots[device.index])
        require(device.cog_identity() == identity, "session switch restarted Cog")
        unchanged(peer, peer_view, peer_shot)
        require(http("GET", "/v1/shared/counters/demo") == final, "session switch mutated shared counter")
        if device is devices[0]:
            subscribers.remove(device)
            detached_views[device.device_id] = view(device)
            revisions[device.index] = detached_views[device.device_id]["view_rev"]
            final = increment(peer, 5, devices)
            unchanged(device, detached_views[device.device_id], shots[device.index])
            for live, original in zip(devices, cogs):
                require(live.cog_identity() == original, "detached counter increment restarted Cog")
            ok("A detached Session remains intact while B single tap advances shared counter to 5")
    require(http("GET", "/v1/shared/counters/demo") == final, "session switch mutated shared counter")
    REPORT["shared_counter"] = final
    ok("independent session switches: Cog PID/starttime preserved, peer not affected")


def restart_ownership(device, peer):
    """Optional real DRM regression: a frozen old WebProcess cannot own master."""
    if not RESTART_CHECKS:
        return
    device.serial.run("mount -t debugfs debugfs /sys/kernel/debug || test -d /sys/kernel/debug/dri/0")
    for index in range(RESTART_CHECKS):
        cog, _ = device.cog_identity()
        children = []
        for pid in device.serial.run("pidof WPEWebProcess").split():
            stat = device.serial.run(f"cat /proc/{pid}/stat")
            fields = stat[stat.rfind(")") + 2:].split()
            if fields[1] == cog and fields[0] != "Z":
                children.append((pid, fields[19]))
        require(len(children) == 1, f"expected one live child of Cog {cog}: {children}")
        child, start = children[0]
        if peer is not None:
            peer_view = view(peer)
            peer_shot = peer.rendered(peer_view, "drm-peer")
        else:
            peer_view = peer_shot = None
        previous = device.rendered(view(device), "drm-before")
        try:
            device.serial.run(f"kill -STOP {child}")
            device.serial.run("/etc/init.d/S50cog restart", timeout=45)
            message = device.present(f"DRM OWNERSHIP {device.name} {index} WWWWWWWWWWWWW")
            device.rendered(message, f"drm-{index}", different=previous)
            stat = device.serial.run(f"cat /proc/{child}/stat")
            fields = stat[stat.rfind(")") + 2:].split()
            require(fields[0] == "T" and fields[19] == start, "frozen old WebProcess premise lost")
            cog, _ = device.cog_identity()
            clients = device.serial.run("cat /sys/kernel/debug/dri/0/clients")
            require(re.search(rf"(?m)^\s*cog\s+{cog}\s+\d+\s+y\s", clients), "new Cog lacks DRM master")
            unchanged(peer, peer_view, peer_shot)
            ok(f"{device.name}: DRM restart ownership #{index + 1}")
        finally:
            device.serial.run(f"kill -CONT {child}")


def service_restart(devices):
    if os.environ.get("SHU_RESTART_SERVICE", "0") != "1":
        REPORT["not_covered"].append("actual Shu service restart (enable SHU_RESTART_SERVICE=1)")
        return
    previous = [(view(device), device.rendered(view(device), "shu-before"),
                 device.status()["connection_id"], device.cog_identity()) for device in devices]
    token = uuid.uuid4().hex
    (ARTIFACTS / "restart.request").write_text(token)
    wait_for("supervisor Shu restart", lambda: (ARTIFACTS / "restart.done").read_text(),
             lambda result: result == token, timeout=60)
    for device, (state, shot, connection, identity) in zip(devices, previous):
        device.ack(state["view_rev"], state["session_id"], connection=connection)
        require(view(device) == state, "Shu restart changed persisted snapshot")
        device.rendered(state, "shu-replay", same=shot)
        require(device.cog_identity() == identity, "Shu restart replaced Cog")
    ok("real Shu process restart: same SQLite, both fresh connections replay unchanged full snapshots")


def fleet(devices):
    response = http("GET", "/v1/devices")
    require(isinstance(response.get("devices"), list), "devices API must return devices list")
    result = {item["device_id"]: item for item in response["devices"]}
    require(set(result) == {device.device_id for device in devices}, "unexpected fleet identities")
    for device in devices:
        item = result[device.device_id]
        require({"device_id", "online", "boot_id", "surfaces"} <= item.keys(), "incomplete fleet API")
        require(type(item["online"]) is bool and item["boot_id"] == device.boot_id and
                "main" in item["surfaces"], f"invalid fleet capability/identity: {item}")
    return result


def routing_checks(devices):
    print("=== random online target (no location or statistical assumptions) ===", flush=True)

    def route(label, candidates):
        before = [view(device) for device in devices]
        screenshots = [device.rendered(state, f"route-{label}-before")
                       if device.device_id in candidates else None
                       for device, state in zip(devices, before)]
        ui = text_panel_surface(f"RANDOM {label} WWWWWWWWWWW")
        response = http("POST", "/v1/present", {
            "event_id": uuid.uuid4().hex, "session_id": f"s-route-{label}",
            "surface_id": "main", "display": "on",
            "ui": ui})
        require({"device_id", "surface_id", "message"} <= response.keys(), "incomplete random present response")
        require(response["device_id"] in candidates and response["surface_id"] == "main",
                f"random target not eligible: {response}")
        for index, device in enumerate(devices):
            if device.device_id == response["device_id"]:
                state = view(device)
                require(state["ui"] == ui and state["view_rev"] == before[index]["view_rev"] + 1,
                        "random present target snapshot/revision mismatch")
                device.rendered(response["message"], f"route-{label}",
                                different=screenshots[index])
            else:
                require(view(device) == before[index], "random present mutated non-target")
                if screenshots[index] is not None:
                    unchanged(device, before[index], screenshots[index])
        REPORT.setdefault("random_routes", []).append({
            "phase": label, "eligible": sorted(candidates), "target": response["device_id"]})

    current = wait_for("both random candidates online", lambda: fleet(devices),
                       lambda items: all(item["online"] for item in items.values()))
    route("both", set(current))
    a, b = devices
    old_connection = a.status()["connection_id"]
    a.serial.run("/etc/init.d/S50cog stop", timeout=45)
    try:
        wait_for("stopped A removed from candidates", lambda: fleet(devices),
                 lambda items: not items[a.device_id]["online"] and items[b.device_id]["online"])
        route("only-b", {b.device_id})
    finally:
        a.serial.run("/etc/init.d/S50cog start", timeout=45)
    state = view(a)
    a.ack(state["view_rev"], state["session_id"], connection=old_connection)
    wait_for("A restored to candidate set", lambda: fleet(devices),
             lambda items: all(item["online"] for item in items.values()))
    route("restored", {a.device_id, b.device_id})
    ok("random routing: online supported target, stopped A only B, restored A eligible (no frequency assertion)")


def page_case(devices):
    """G1 页面上屏：真实 WPE 从枢加载版本化制品并在 PageView iframe 中渲染。

    制品经真实 ``POST /v1/artifacts`` 发布（内容来自 xuanji_shu.demo_page，
    与离线 Agent 页面命令发布的是同一个确定性演示页），设备侧 iframe 走
    slirp 网关（10.0.2.2）加载。截图断言：业务帧稳定 + 立方体彩色像素
    确实出现在画面里（WebGL 真渲染，不是空白 iframe）。
    """
    print("=== generated page on real WPE: artifact hosting + PageView iframe ===",
          flush=True)
    device = devices[0]
    peer = devices[1] if len(devices) > 1 else None
    peer_view = peer_shot = None
    if peer is not None:
        peer_view = view(peer)
        peer_shot = peer.rendered(peer_view, "page-peer")
    demo_page = source_module("shu/src/xuanji_shu/demo_page.py", "e2e_demo_page")
    DEMO_PAGE_ARTIFACT_ID = demo_page.DEMO_PAGE_ARTIFACT_ID
    DEMO_PAGE_HTML = demo_page.DEMO_PAGE_HTML
    meta = http("POST", "/v1/artifacts", {
        "artifact_id": DEMO_PAGE_ARTIFACT_ID, "content": DEMO_PAGE_HTML})
    require({"artifact_id", "version", "integrity"} <= meta.keys(),
            f"artifact publish returned no usable reference: {meta}")
    src = (f"http://10.0.2.2:8000/artifacts/{meta['artifact_id']}"
           f"/v{meta['version']}?spin=0")
    before = device.qmp.shot("page-before")
    message = http("POST", device.prefix + "/surfaces/main/present", {
        "event_id": uuid.uuid4().hex,
        "session_id": f"s-page-{device.name}", "display": "on",
        "ui": a2ui([
            {"id": "root", "component": {"type": "Column", "children": ["label", "page"]}},
            {"id": "label", "component": {"type": "Text", "text": "璇玑 G1 页面上屏"}},
            {"id": "page", "component": {"type": "PageView", "src": src}}])})
    by_id = {entry["id"]: entry["component"] for entry in message["ui"]["components"]}
    require(by_id["page"]["type"] == "PageView",
            "present did not persist PageView ui")
    shot = device.rendered(message, "page", different=before)
    require(device.guest()["business_visible"], "page case lost business frame")
    # WebGL 立方体顶点色是高饱和彩色；壳背景 #0a0e1a 与文本是低饱和灰蓝。
    # 彩色像素占比过低说明 iframe 没有渲染出 WebGL 内容（加载失败/引擎问题）。
    pixels = shot["crop"]
    colorful = 0
    for i in range(0, len(pixels), 3):
        r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
        if max(r, g, b) - min(r, g, b) > 60 and max(r, g, b) > 90:
            colorful += 1
    ratio = colorful / (shot["width"] * shot["height"])
    require(ratio > 0.01,
            f"WebGL cube not visible in PageView screenshot (colorful={ratio:.4f})")
    unchanged(peer, peer_view, peer_shot)
    REPORT["page_surface"] = {"artifact": meta, "src": src,
                              "screenshot": shot["path"],
                              "colorful_pixel_ratio": round(ratio, 4)}
    ok(f"artifact served to real WPE PageView iframe; WebGL cube rendered "
       f"({shot['path']}, colorful={ratio:.3f})")


def a2ui_official_case(devices):
    """A2UI 官方载荷兼容性验收：vendored eval 实例走完整上屏链路。

    官方订餐卡片/列表消息序列（createSurface/updateComponents/
    updateDataModel）经 a2ui_compat 转换为 xuanji/display@1 内联 surface，
    先过枢侧 catalog 裁决（与模型决策同一条 validate_surface 路径），
    再经 present 下发到真实 WPE 壳页原生渲染。官方 book_restaurant
    事件映射为 catalog 已声明的 counter.increment：Book Now 按钮必须以
    真实 DOM bounds 出现，并且 QMP 真实触控后壳的 input_seq 前进
    （按钮 action 通道上行证据）。截图与逐条降级记录进 REPORT。
    """
    print("=== official A2UI v1.0 payloads: vendored eval fixtures end-to-end ===",
          flush=True)
    compat = source_package_module("a2ui_compat.py", "e2e_a2ui_compat")
    device = devices[0]
    peer = devices[1] if len(devices) > 1 else None
    peer_view = peer_shot = None
    if peer is not None:
        peer_view = view(peer)
        peer_shot = peer.rendered(peer_view, "a2ui-peer")
    fixture_dir = ROOT / "shu" / "src" / "xuanji_shu" / "fixtures" / "a2ui"
    records = []
    for name in A2UI_FIXTURES:
        raw = (fixture_dir / name).read_text(encoding="utf-8")
        messages = json.loads(raw)
        result = compat.official_to_inline(messages, event_map=A2UI_EVENT_MAP)
        surface = result.validated()  # 与模型决策同一条枢侧裁决
        require(surface["catalogId"] == A2UI_CATALOG_ID,
                f"{name}: converted surface lost the device catalog id")
        label = name[:-len(".json")]
        before = device.qmp.shot(f"a2ui-before-{label}")
        message = device.present("官方 A2UI 载荷", session=f"s-a2ui-{label}",
                                 ui=surface)
        shot = device.rendered(message, f"a2ui-{label}", different=before)
        diagnostic = device.guest()
        require(diagnostic["business_visible"], f"{label}: lost business frame")
        # 官方 Book Now 按钮（事件映射后）必须是真实 DOM 且带 bounds
        bounds = diagnostic.get("button_bounds", {}).get("counter.increment")
        require(bounds and bounds["width"] > 0 and bounds["height"] > 0,
                f"{label}: Book Now button has no real DOM bounds")
        records.append({
            "fixture": name,
            "components": len(surface["components"]),
            "degradation_notes": result.notes,
            "screenshot": shot["path"],
            "button_bounds": bounds,
        })
        ok(f"official payload rendered on real WPE: {name} "
           f"({len(surface['components'])} components, {shot['path']})")
    # 真实触控 Book Now：action 通道上行证据（壳 input_seq 前进）。
    # 此时在屏的是最后一个 fixture，必须用它的实时 bounds。
    bounds = records[-1]["button_bounds"]
    seq_before = device.guest()["input_seq"]
    shot = device.qmp.stable_shot("a2ui-tap")
    device.qmp.tap(bounds["x"] + bounds["width"] / 2,
                   bounds["y"] + bounds["height"] / 2,
                   shot["width"], shot["height"])
    wait_for("official Book Now tap reached the shell input channel",
             device.guest, lambda item: item["input_seq"] > seq_before)
    records.append({"tap": "book_restaurant→counter.increment",
                    "input_seq_before": seq_before,
                    "input_seq_after": device.guest()["input_seq"]})
    REPORT["a2ui_official"] = {
        "fixtures": A2UI_FIXTURES,
        "event_map": A2UI_EVENT_MAP,
        "records": records,
    }
    unchanged(peer, peer_view, peer_shot)
    ok("official A2UI eval payloads adjudicated, rendered and interactive" +
       (f"; peer isolated ({peer.name})" if peer is not None else ""))


def a2ui_sdk_case(devices):
    """A2UI SDK 直渲验收（完全兼容路线 P0→P3）：官方渲染器制品零降级全链路。

    渲染器制品（vendored @a2ui/web_core+lit bundle，sha256 锁定）与 host
    页面制品（动态 import 渲染器）先后发布；PageView 全屏加载后壳页经
    ``page.a2ui`` 把官方订餐卡片原始 wire 消息推入 sandbox iframe，官方
    MessageProcessor 全量 schema 校验（不经枢侧 compat 转换）。渲染错误
    经白名单 marker ``XUANJI_A2UI_ERRORS`` 上报，Book Now 按钮位置经
    ``XUANJI_A2UI_PICK`` 上报后 QMP 真实触控，action 以 ``a2ui:`` 前缀
    经既有 input.event 上行（壳 input_seq 前进证据）。最后一步把根组件
    替换为 Scene3D 宿主组件（bundle 经上游扩展面注册的自定义组件）：受信
    scene_spec 模板制品经元素内嵌沙箱 iframe 渲染，嵌套 marker 中继回壳、
    指针拖动旋转视角、像素变化与稳定帧全链路验收。
    """
    print("=== official A2UI payloads rendered by the vendored SDK renderer ===",
          flush=True)
    device = devices[0]
    peer = devices[1] if len(devices) > 1 else None
    peer_view = peer_shot = None
    if peer is not None:
        peer_view = view(peer)
        peer_shot = peer.rendered(peer_view, "a2ui-sdk-peer")
    a2ui_mod = source_package_module("web_runtime/a2ui/__init__.py", "e2e_a2ui_mod")
    theme_mod = source_package_module("web_runtime/a2ui/theme.py", "e2e_a2ui_theme")
    host_mod = source_package_module("a2ui_host.py", "e2e_a2ui_host")
    renderer_path = (ROOT / "shu" / "src" / "xuanji_shu" / "web_runtime" / "a2ui"
                     / "renderer.esm.min.js")
    renderer_bytes = renderer_path.read_bytes()
    digest = hashlib.sha256(renderer_bytes).hexdigest()
    require(digest == a2ui_mod.RENDERER_SHA256,
            f"renderer digest {digest[:16]} != locked {a2ui_mod.RENDERER_SHA256[:16]}")
    renderer = http("POST", "/v1/artifacts", {
        "artifact_id": a2ui_mod.RENDERER_ARTIFACT_ID,
        "content": renderer_bytes.decode("utf-8"),
        "content_type": a2ui_mod.RENDERER_CONTENT_TYPE})
    require({"artifact_id", "version"} <= renderer.keys(),
            f"renderer artifact publish returned no usable reference: {renderer}")
    # Design Token 主题制品（§8.4.1 第 1 层）：hub-only，sha256 锚定，发布
    # 后画廊 card 页按精确版本 URL fetch 注入；booking/Scene3D 全屏页不挂
    # 主题（官方默认观感是交互闭环的基线，不受本次变更影响）。
    theme_name = "luckin-dark"
    theme_bytes_ = theme_mod.theme_bytes(theme_name)
    theme = http("POST", "/v1/artifacts", {
        "artifact_id": theme_mod.theme_artifact_id(theme_name),
        "content": theme_bytes_.decode("utf-8"),
        "content_type": theme_mod.THEME_CONTENT_TYPE})
    require({"artifact_id", "version"} <= theme.keys(),
            f"theme artifact publish returned no usable reference: {theme}")
    page = http("POST", "/v1/artifacts", {
        "artifact_id": "page-a2ui-host",
        "content": host_mod.host_page_html(
            f"../{a2ui_mod.RENDERER_ARTIFACT_ID}/v{renderer['version']}",
            probe_label="Book Now")})
    # 画廊阶段专用页面：a2ui-surface 限宽居中（官方画廊是紧凑卡片，单卡
    # 载荷被拉伸到全屏不好看）；booking/Scene3D 等全屏页面仍用全宽页。
    card_page = http("POST", "/v1/artifacts", {
        "artifact_id": "page-a2ui-host-card",
        "content": host_mod.host_page_html(
            f"../{a2ui_mod.RENDERER_ARTIFACT_ID}/v{renderer['version']}",
            probe_label="Book Now", card_max_width=640,
            theme_href=theme_mod.theme_artifact_ref(
                theme_name, theme["version"]))})
    card_src = (f"http://10.0.2.2:8000/artifacts/{card_page['artifact_id']}"
                f"/v{card_page['version']}")
    src = (f"http://10.0.2.2:8000/artifacts/{page['artifact_id']}"
           f"/v{page['version']}")
    cursor = device.guest().get("marker_seq", 0)
    before = device.qmp.shot("a2ui-sdk-before")
    # PageView 作根：全屏 page-mode（与 three/wbgen 同路径）。
    message = device.present("A2UI SDK 直渲", session=f"s-a2ui-sdk-{device.name}",
                             ui=a2ui([{"id": "page",
                                       "component": {"type": "PageView", "src": src}}]))
    # 页面加载后是白屏（渲染器就绪但未推消息），像素判定无意义：先等
    # 渲染器制品动态 import + host 实例化完成的 marker 证据，推官方消息
    # 让页面出现真实内容后再截图。
    wait_for("SDK renderer page ready",
             lambda: [item["marker"] for item in device.page_markers_since(cursor)],
             lambda ms: "XUANJI_PAGE_READY" in ms)
    # 零降级：官方 fixture 原始消息不枢侧 compat，直接推入官方渲染器。
    official = json.loads((ROOT / "shu" / "src" / "xuanji_shu" / "fixtures" / "a2ui"
                           / A2UI_FIXTURES[0]).read_text(encoding="utf-8"))
    push = http("POST", device.prefix + "/surfaces/main/a2ui", {
        "session_id": message["session_id"], "view_rev": message["view_rev"],
        "messages": official})
    require(push["type"] == "page.a2ui" and push["view_rev"] == message["view_rev"],
            "page.a2ui push did not relay official messages verbatim")
    markers = wait_for("SDK render evidence markers",
                       lambda: [item["marker"] for item in device.page_markers_since(cursor)],
                       lambda ms: any(m.startswith("XUANJI_A2UI_ERRORS:") for m in ms)
                       and any(m.startswith("XUANJI_A2UI_PICK:") for m in ms))
    require(device.guest()["business_visible"], "SDK case lost business frame")
    shot = device.rendered(message, "a2ui-sdk", different=before)
    err = [m for m in markers if m.startswith("XUANJI_A2UI_ERRORS:")][-1]
    require(err == "XUANJI_A2UI_ERRORS:0",
            f"official messages failed the SDK schema validation: {err}")
    pick = [m for m in markers if m.startswith("XUANJI_A2UI_PICK:")][-1]
    px, py, pw, ph = (int(v) for v in pick.split(":", 1)[1].split(","))
    frame_bounds = device.guest().get("page_view_bounds")
    require(frame_bounds and frame_bounds.get("width", 0) > 0,
            "SDK case missing page_view_bounds for tap mapping")
    tap_x = frame_bounds["x"] + px + pw / 2
    tap_y = frame_bounds["y"] + py + ph / 2
    # 真实触控 Book Now：action 经页面 onAction → 壳中继 → input 上行。
    # ACTION marker 是动作名直接证据；input_seq 是壳上行业务证据。
    seq_before = device.guest()["input_seq"]
    tap_shot = device.qmp.stable_shot("a2ui-sdk-tap")
    device.qmp.tap(tap_x, tap_y, tap_shot["width"], tap_shot["height"])
    markers = wait_for("SDK Book Now action evidence",
                       lambda: [item["marker"] for item in device.page_markers_since(cursor)],
                       lambda ms: any(m.startswith("XUANJI_A2UI_ACTION:") for m in ms))
    action_name = [m.split(":", 1)[1] for m in markers
                   if m.startswith("XUANJI_A2UI_ACTION:")][-1]
    require(action_name == "book_restaurant",
            f"SDK tap produced unexpected action {action_name!r}")
    wait_for("SDK Book Now tap reached the shell input channel",
             device.guest, lambda item: item["input_seq"] > seq_before)
    # 动作上行必触发枢侧 agent decide：模型 provider 不可用时枢侧确定性
    # 下发降级 notice（surface.switch，view_rev+1），落地时刻不定——与
    # scene 截图天然竞态（曾致 rendered 的 view_rev 断言失败）。等 notice
    # 落地成同步点，再重新 present SDK 直渲页收集 Scene3D 证据：此后无
    # input、无 decide，view_rev 稳定可断言。
    wait_for("SDK tap agent notice landed",
             device.guest,
             lambda item: item["view_rev"] > message["view_rev"], timeout=60)
    # --- 官方画廊案例直渲（Showcase 实拍）：Coffee Order / Flight Status ---
    # A2UI 官方首页画廊的典型组合，纯本地组件无外链依赖。notice 落地后
    # 重新 present 直渲页（全新 MessageProcessor 实例，fixture 首条
    # createSurface 重建 surface），逐个推入并截图；无 input、无 decide，
    # view_rev 稳定可断言。
    gallery_before = device.qmp.shot("a2ui-sdk-gallery-before")
    gallery_message = device.present(
        "A2UI SDK 画廊", session=f"s-a2ui-sdk-gallery-{device.name}",
        ui=a2ui([{"id": "page",
                  "component": {"type": "PageView", "src": card_src}}]))
    # 第 2 次宿主页加载（booking 之后）；以此后的 marker 序列为画廊游标。
    wait_for("SDK gallery-phase page ready",
             lambda: [item["marker"] for item in device.page_markers_since(cursor)],
             lambda ms: ms.count("XUANJI_PAGE_READY") >= 2)
    gallery_cursor = device.guest()["marker_seq"]

    def gallery_markers():
        return [item["marker"] for item in device.page_markers_since(gallery_cursor)]

    gallery_report = {}
    gallery_prev = gallery_before
    for index, label in enumerate(A2UI_GALLERY_FIXTURES):
        messages = json.loads((ROOT / "shu" / "src" / "xuanji_shu" / "fixtures" / "a2ui"
                               / f"{label}.json").read_text(encoding="utf-8"))
        if index:
            # 同一 host 实例内 surface main 已由首个 fixture 的 createSurface
            # 建立；后续 fixture 再推 createSurface 会撞 INTEGRITY_ERROR。
            messages = [m for m in messages if "createSurface" not in m]
        errors_seen = len([m for m in gallery_markers()
                           if m.startswith("XUANJI_A2UI_ERRORS:")])
        push = http("POST", device.prefix + "/surfaces/main/a2ui", {
            "session_id": gallery_message["session_id"],
            "view_rev": gallery_message["view_rev"],
            "messages": messages})
        require(push["type"] == "page.a2ui",
                f"{label}: gallery push was not relayed verbatim")
        wait_for(f"SDK gallery {label} render evidence",
                 lambda: [item["marker"] for item in device.page_markers_since(gallery_cursor)],
                 lambda ms: len([m for m in ms if m.startswith("XUANJI_A2UI_ERRORS:")])
                 > errors_seen)
        err = [m for m in gallery_markers()
               if m.startswith("XUANJI_A2UI_ERRORS:")][-1]
        require(err == "XUANJI_A2UI_ERRORS:0",
                f"{label} failed the SDK schema validation: {err}")
        shot = device.rendered(gallery_message, f"a2ui-sdk-{label}",
                               different=gallery_prev)
        gallery_prev = shot
        gallery_report[label] = shot["path"]
        ok(f"official gallery payload rendered: {label} ({shot['path']})")
    # scene 阶段像素基线：必须在 re-present 之前截——此时屏上是画廊
    # 航班卡（非均匀，合法基线）；re-present 后的 host 页在推消息前是白屏
    # 加载态，会被 shot 的非均匀像素判定拒绝。
    scene_before = device.qmp.shot("a2ui-sdk-scene3d-before")
    scene_message = device.present(
        "A2UI SDK Scene3D", session=f"s-a2ui-sdk-scene-{device.name}",
        ui=a2ui([{"id": "page",
                  "component": {"type": "PageView", "src": src}}]))
    # 重新加载的 host 页再次上报 PAGE_READY（第 3 次：booking/画廊/scene）；
    # 以此后的 marker 序列为 scene 阶段游标，避免把宿主页自己的 ready 误判
    # 为中继证据。
    wait_for("SDK scene-phase page ready",
             lambda: [item["marker"] for item in device.page_markers_since(cursor)],
             lambda ms: ms.count("XUANJI_PAGE_READY") >= 3)
    scene_cursor = device.guest()["marker_seq"]
    # --- Scene3D 宿主组件（官方扩展面注册，嵌套三层 iframe）---
    # 新直渲页内推送 updateComponents 把根替换为 Scene3D（官方 wire 语义：
    # 字符串组件名 + 内联 props）。元素内嵌沙箱 iframe 加载受信 scene_spec
    # 模板制品（默认 spec），scene 页 marker 经元素中继回壳（本阶段窗口内
    # 出现 PAGE_READY 即「scene → host 页元素中继 → 壳」链路证据），指针
    # 拖动旋转三维视角（嵌套 iframe 指针路径证据）。
    scene = load_scene_template_module()
    threejs = source_module(
        "shu/src/xuanji_shu/web_runtime/threejs/__init__.py", "e2e_threejs_sdk")
    engine3d = http("POST", "/v1/artifacts", {
        "artifact_id": threejs.ENGINE_ARTIFACT_ID,
        "content": threejs.engine_bytes().decode("utf-8"),
        "content_type": threejs.ENGINE_CONTENT_TYPE})
    scene_artifact = http("POST", "/v1/artifacts", {
        "artifact_id": "scene-template-sdk",
        "content": scene.build_scene_page_html(
            f"../{threejs.ENGINE_ARTIFACT_ID}/v{engine3d['version']}",
            # Slice C 协议统一：scene 页内嵌编译 wire，经官方渲染器制品
            # MessageProcessor 投影——renderer_import 必传（与 agent_runtime
            # 同语义），本用例上文已发布 a2ui-renderer，直接引用版本。
            f"../{a2ui_mod.RENDERER_ARTIFACT_ID}/v{renderer['version']}",
            None)})
    scene_src = (f"http://10.0.2.2:8000/artifacts/{scene_artifact['artifact_id']}"
                 f"/v{scene_artifact['version']}")
    # 新加载的 host 页是全新官方 MessageProcessor 实例：必须先推
    # createSurface 建立 surface（fixture 首条即官方 createSurface），
    # 否则 updateComponents 引用不存在的 surfaceId → ERRORS:1 静默失败。
    create_surface = [m for m in official if "createSurface" in m]
    require(create_surface, "official fixture lacks a createSurface message")
    http("POST", device.prefix + "/surfaces/main/a2ui", {
        "session_id": scene_message["session_id"],
        "view_rev": scene_message["view_rev"],
        "messages": create_surface})
    wait_for("SDK scene-phase surface created",
             lambda: [item["marker"] for item in device.page_markers_since(scene_cursor)],
             lambda ms: "XUANJI_A2UI_ERRORS:0" in ms)
    scene_push = http("POST", device.prefix + "/surfaces/main/a2ui", {
        "session_id": scene_message["session_id"],
        "view_rev": scene_message["view_rev"],
        "messages": [{"version": "1.0", "updateComponents": {
            "surfaceId": "main",
            "components": [{"id": "root", "component": "Scene3D",
                            "src": scene_src}]}}]})
    require(scene_push["type"] == "page.a2ui",
            "Scene3D updateComponents was not relayed verbatim")
    # scene 页就绪：嵌套 scene iframe 的 PAGE_READY 经元素中继回壳——host 页
    # 自身已发过一次，二次出现即「scene → host 页元素中继 → 壳」链路证据。
    markers = wait_for(
        "SDK Scene3D scene page ready (relayed marker)",
        lambda: [item["marker"] for item in device.page_markers_since(scene_cursor)],
        lambda ms: "XUANJI_PAGE_READY" in ms)
    scene_err = [m for m in markers if m.startswith("XUANJI_A2UI_ERRORS:")][-1]
    require(scene_err == "XUANJI_A2UI_ERRORS:0",
            f"Scene3D updateComponents failed the SDK schema validation: {scene_err}")
    scene_shot = device.rendered(scene_message, "a2ui-sdk-scene3d",
                                 different=scene_before)
    width, height = scene_shot["width"], scene_shot["height"]
    dragged, drag_from, drag_to = drag_until_changed(
        device, scene_shot, width, height, "a2ui-sdk-scene3d")
    scene3d_evidence = {
        "scene_artifact": scene_artifact, "src": scene_src,
        "screenshot": scene_shot["path"], "dragged_screenshot": dragged["path"],
        "drag": {"from": drag_from, "to": drag_to}}
    ok("SDK Scene3D host component rendered the trusted scene template "
       f"(marker relayed, drag rotated rig, {dragged['path']})")
    REPORT["a2ui_sdk"] = {
        "renderer": {"artifact": renderer, "sha256": digest,
                     "bytes": len(renderer_bytes),
                     "lockfile_sha256": a2ui_mod.RENDERER_LOCKFILE_SHA256,
                     "upstream": a2ui_mod.provenance()["upstream"],
                     "toolchain": a2ui_mod.provenance()["build"]["toolchain"]},
        "page_artifact": page, "src": src,
        "push": {"session_id": message["session_id"],
                 "view_rev": message["view_rev"],
                 "messages": len(official)},
        "render_errors": err.split(":", 1)[1],
        "action": action_name,
        "pick": {"page": [px, py, pw, ph], "frame_bounds": frame_bounds,
                 "tap": [tap_x, tap_y]},
        "input_seq_before": seq_before,
        "input_seq_after": device.guest()["input_seq"],
        "screenshot": shot["path"],
        "gallery": gallery_report,
        "scene3d": scene3d_evidence,
    }
    unchanged(peer, peer_view, peer_shot)
    ok("official A2UI payload rendered by the vendored SDK renderer "
       f"(errors=0, Book Now tapped, {shot['path']})" +
       (f"; peer isolated ({peer.name})" if peer is not None else ""))


def coffee_card_case(devices):
    """受信 2D 领域模板样板间（§8.4.1 第 3 层）：data-only spec → 品牌级页面。

    与 SDK 直渲画廊同一数据（官方 coffee_order）：模型侧只产 spec，
    hub 校验后静态渲染进受信模板制品——布局/装饰/版式全部由模板保证，
    观感确定性 100%。与第 1 层 token 主题版的对比即本用例截图的定位。
    """
    print("=== trusted 2D card template: data-only spec → branded page ===",
          flush=True)
    device = devices[0]
    card_mod = source_module(
        "shu/src/xuanji_shu/web_runtime/card_template.py", "e2e_card_template")
    page = http("POST", "/v1/artifacts", {
        "artifact_id": "page-coffee-card-template",
        "content": card_mod.build_card_page_html(card_mod.DEFAULT_SPEC)})
    require({"artifact_id", "version"} <= page.keys(),
            f"card page artifact publish returned no usable reference: {page}")
    src = (f"http://10.0.2.2:8000/artifacts/{page['artifact_id']}"
           f"/v{page['version']}")
    before = device.qmp.shot("coffee-card-before")
    cursor = device.guest()["marker_seq"]
    message = device.present(
        "咖啡订单卡 · 受信模板", session=f"s-coffee-card-{device.name}",
        ui=a2ui([{"id": "page",
                  "component": {"type": "PageView", "src": src}}]))
    wait_for("coffee card page ready",
             lambda: [item["marker"] for item in device.page_markers_since(cursor)],
             lambda ms: "XUANJI_PAGE_READY" in ms)
    shot = device.rendered(message, "coffee-card-template", different=before)
    REPORT["coffee_card"] = {"page_artifact": page, "src": src,
                             "screenshot": shot["path"]}
    ok(f"trusted coffee order card rendered from data-only spec ({shot['path']})")


def three_case(devices):
    """G0 引擎锁定验收：Three.js 样机走「引擎制品 + 页面制品 + PageView」全链路。

    引擎（vendored three.module.min.js，版本/完整性锁定在
    xuanji_shu.web_runtime.threejs）作为独立制品发布；样机页制品以精确版本
    URL 动态 import() 引擎——PageView 是 sandbox opaque origin，跨源模块
    加载依赖制品路由的 CORS 头，本步骤即该加载方式的实测证据。

    交互证据：``?spin=0`` 静止样机 → QMP 注入一次拖动 → 画面稳定在新视角
    （与拖动前稳定帧不同），证明指针链路驱动了真实 WebGL 重绘。
    """
    print("=== three.js sample: engine artifact + PageView + drag interaction ===",
          flush=True)
    device = devices[0]
    peer = devices[1] if len(devices) > 1 else None
    peer_view = peer_shot = None
    if peer is not None:
        peer_view = view(peer)
        peer_shot = peer.rendered(peer_view, "three-peer")
    threejs = source_module(
        "shu/src/xuanji_shu/web_runtime/threejs/__init__.py", "e2e_threejs")
    engine = http("POST", "/v1/artifacts", {
        "artifact_id": threejs.ENGINE_ARTIFACT_ID,
        "content": threejs.engine_bytes().decode("utf-8"),
        "content_type": threejs.ENGINE_CONTENT_TYPE})
    require({"artifact_id", "version", "integrity"} <= engine.keys(),
            f"engine artifact publish returned no usable reference: {engine}")
    engine_url = (f"http://10.0.2.2:8000/artifacts/{engine['artifact_id']}"
                  f"/v{engine['version']}")
    sample = http("POST", "/v1/artifacts", {
        "artifact_id": "three-sample",
        "content": threejs.sample_page_html(engine_url)})
    src = (f"http://10.0.2.2:8000/artifacts/{sample['artifact_id']}"
           f"/v{sample['version']}?spin=0")
    before = device.qmp.shot("three-before")
    # PageView 作根：page-mode 直接铺满 display 尺寸（与 wbgen 同路径）。
    # 非根 PageView 的 .ui-page 固定尺寸在壳内不可靠，且 G0 验收只需
    # 引擎/页面/交互证据，无需壳层标签。
    message = http("POST", device.prefix + "/surfaces/main/present", {
        "event_id": uuid.uuid4().hex,
        "session_id": f"s-three-{device.name}", "display": "on",
        "ui": a2ui([
            {"id": "page", "component": {"type": "PageView", "src": src}}])})
    by_id = {entry["id"]: entry["component"] for entry in message["ui"]["components"]}
    require(by_id["page"]["type"] == "PageView",
            "present did not persist three PageView ui")
    shot = device.rendered(
        message, "three", different=before,
        settle=lambda: wait_for_colorful_frame(device, 0.005, "three-settle"))
    require(device.guest()["business_visible"], "three case lost business frame")
    # 全息场景为高饱和发光色（青/琥珀/紫）与 HUD 面板；背景低饱和。
    ratio = colorful_ratio(shot)
    require(ratio > 0.005,
            f"three.js scene not visible in PageView screenshot (colorful={ratio:.4f})")
    # 交互：spin=0 静止画面，注入拖动后必须稳定在与拖动前不同的新视角
    width, height = shot["width"], shot["height"]
    drag_from = [int(width * 0.3), int(height * 0.55)]
    drag_to = [int(width * 0.7), int(height * 0.55)]
    device.qmp.drag(*drag_from, *drag_to, width, height)
    dragged = device.qmp.stable_shot("three-dragged", different=shot)
    if peer is not None:
        unchanged(peer, peer_view, peer_shot)
    REPORT["three_surface"] = {
        "engine": {"artifact": engine, "url": engine_url,
                   "version": threejs.ENGINE_VERSION,
                   "revision": threejs.ENGINE_REVISION,
                   "sha256": threejs.ENGINE_SHA256},
        "sample_artifact": sample, "src": src,
        "screenshot": shot["path"], "dragged_screenshot": dragged["path"],
        "colorful_pixel_ratio": round(ratio, 4),
        "drag": {"from": drag_from, "to": drag_to}}
    ok(f"three.js r{threejs.ENGINE_REVISION} sample rendered via engine artifact; "
       f"drag rotated rig ({shot['path']} -> {dragged['path']}, "
       f"colorful={ratio:.3f})")


def page_generation_round(device, request, label, interactions=False):
    """One request -> page artifact -> PageView round.

    Returns evidence including the published page's content hash so callers
    can prove a follow-up request produced a *new* page. When ``interactions``
    is set (G2 workbench), the page must be the trusted scene template and is
    driven through pick/panel/explode with console-marker evidence.
    """
    message = http("POST", device.prefix + "/surfaces/main/present", {
        "event_id": uuid.uuid4().hex,
        "session_id": f"s-pagegen-{device.name}", "display": "on",
        "ui": a2ui([
            {"id": "go", "component": {"type": "Button", "text": request}}])})
    require(message["ui"]["components"][0]["component"]["text"] == request,
            f"{label}: request button not persisted")
    before = device.qmp.shot(f"{label}-before")
    button = device.rendered(message, f"{label}-button", different=before)
    offsets = agent_log_offsets()
    # Marker cursor is taken after the request Button replaced the old page
    # (old PageView destroyed) and before the tap that triggers generation.
    # Always taken: the page-declared animation evidence
    # (XUANJI_PAGE_ANIMATED) also reads markers after this cursor.
    cursor = device.guest().get("marker_seq", 0)
    width, height = button["width"], button["height"]
    started = time.monotonic()
    device.qmp.tap(width // 2, height // 2, width, height)
    state = wait_for(
        f"{label}: page generation switched to PageView",
        lambda: view(device),
        lambda item: item["view_rev"] > message["view_rev"]
        and page_view_src(item["ui"]) is not None)
    generation_seconds = time.monotonic() - started
    src = page_view_src(state["ui"])
    require(isinstance(src, str) and src.startswith(("http://", "https://")),
            f"{label}: generated PageView src invalid: {src!r}")
    page_path = urllib.parse.urlsplit(src).path or "/"
    wait_for_log_text(ARTIFACTS / "shu.log", f"GET {page_path} HTTP/",
                      f"{label}: guest fetched generated page")
    # 制品契约：3D 页面必须引用锁定引擎；2D 卡片零 JS、不允许引擎引用
    # （校验制品原文，而不是依赖访问日志的时序——引擎 import 发生在页面
    # 解析之后，且可能命中 WebKit 缓存而不产生新的 GET）。
    with urllib.request.urlopen(f"http://127.0.0.1:8000{page_path}",
                                timeout=10) as response:
        require(response.status == 200,
                f"{label}: generated page artifact is not served")
        page_html = response.read(2 << 20)
    card_template_referenced = b"-card:v" in page_html
    engine_referenced = (b"../threejs-engine/v" in page_html
                         or b"/threejs-engine/v" in page_html)
    if AGENT_REQUIRED == "1":
        require(engine_referenced or card_template_referenced,
                f"{label}: generated page is neither engine-backed nor a "
                f"trusted card-template artifact")
    engine_fetched = False
    if not card_template_referenced:
        try:
            wait_for_log_text(ARTIFACTS / "shu.log", "/artifacts/threejs-engine/v",
                              f"{label}: guest fetched locked engine", timeout=10)
            engine_fetched = True
        except TimeoutError:
            # 命中端侧 WebKit 缓存也视为已加载（版本化 URL、内容寻址）。
            engine_fetched = False
    # 证据分级：受信场景模板是确定性页面（空闲像素稳定），维持稳定帧
    # 门槛；任意模型全代码页不假设像素稳定——colorful + 拖动变化帧证据。
    # console 标记（XUANJI_PAGE_ANIMATED/PAGE_READY）仅归档诊断，不承载
    # 证据语义。
    scene_template_referenced = b"xuanji-scene-template:" in page_html
    # 卡片零 JS、像素稳定：与受信场景模板同一稳定帧门槛。
    animated = not (scene_template_referenced or card_template_referenced)
    # 归档本轮 console 标记，便于排查页面自报行为。
    try:
        (ARTIFACTS / f"{device.name}-{label}-markers.txt").write_text(
            "\n".join(item["marker"]
                      for item in device.page_markers_since(cursor))[
                -MARKER_LIMIT:],
            encoding="utf-8", errors="replace")
    except (OSError, RuntimeError):
        pass
    shot = device.rendered(
        state, label, different=button,
        settle=lambda: wait_for_colorful_frame(device, 0.002, f"{label}-settle"),
        stable=scene_template_referenced)
    require(device.guest()["business_visible"],
            f"{label}: page generation lost business frame")
    ratio = colorful_ratio(shot)
    require(ratio > 0.002,
            f"{label}: generated page not visible in PageView (colorful={ratio:.4f})")
    if interactions:
        require(scene_template_referenced,
                f"{label}: page is not a trusted scene-template artifact")
        interaction_evidence, current = verify_page_interactions(
            device, cursor, shot, label, width, height)
    else:
        interaction_evidence = {"required": False, "verified": False,
                                "reason": "not_requested"}
        current = shot
    # 卡片没有指针契约（零 JS）：拖动不改变画面是预期，跳过拖动证据。
    if card_template_referenced:
        dragged, drag_from, drag_to = current, None, None
    else:
        dragged, drag_from, drag_to = drag_until_changed(
            device, current, width, height, label, stable=not animated)
    evidence = fresh_model_page_evidence(offsets)
    if AGENT_REQUIRED == "1":
        require(evidence is not None,
                f"{label}: no fresh model decision with a published page artifact")
    return {
        "request": request, "src": src, "view_rev": state["view_rev"],
        "page_html_sha256": hashlib.sha256(page_html).hexdigest(),
        "artifact_fetched": True, "engine_referenced": engine_referenced,
        "engine_fetched": engine_fetched,
        "scene_template_referenced": scene_template_referenced,
        "card_template_referenced": card_template_referenced,
        "animated": animated,
        "page_kind": (evidence or {}).get("page_kind"),
        "generation_seconds": round(generation_seconds, 3),
        "screenshot": shot["path"], "dragged_screenshot": dragged["path"],
        "colorful_pixel_ratio": round(ratio, 4),
        "drag": {"from": drag_from, "to": drag_to},
        "interactions": interaction_evidence,
        "selected_screenshot": (interaction_evidence.get("panel") or {}).get(
            "screenshot"),
        "exploded_screenshot": (interaction_evidence.get("explode") or {}).get(
            "screenshot"),
        "model_evidence": evidence,
        "model_label": (evidence or {}).get("model") or "offline-demo",
    }


def page_generation_case(device):
    """G1 真实生成闭环：文本请求 → 模型 page_draft → 制品 → PageView 上屏。

    请求通过壳的普通 Button 文本上报（不带 action，壳发送按钮文本作为
    input.event.text），走过真实 WPE 指针链路。模型的 page_draft 由 worker
    发布为版本化制品，枢校验完整性后切换为 PageView，设备
    经 slirp 网关加载。
    """
    print("=== page generation: request -> page_draft -> artifact -> PageView ===",
          flush=True)
    result = page_generation_round(device, PAGE_REQUEST, "pagegen")
    REPORT["page_gen"] = result
    ok(f"generated page rendered via artifact+PageView; drag changed frame "
       f"({result['screenshot']} -> {result['dragged_screenshot']}, "
       f"colorful={result['colorful_pixel_ratio']}, "
       f"generation={result['generation_seconds']}s, "
       f"model={result['model_label']})")


def workbench_generation_case(device):
    """G2 门槛：模型生成工作台，再对同一场景生成展开/异常标注版本。

    两轮请求都走受信场景模板（数据型 scene_spec）+ 真实 WPE 指针与制品
    链路；每轮验证拾取/面板联动/爆炸切换与拖动，第二轮必须产生**新的
    页面制品**（原文哈希不同）。
    """
    print("=== G2 workbench generation + model modification ===", flush=True)
    first = page_generation_round(device, WORKBENCH_REQUEST, "wbgen-1",
                                  interactions=True)
    second = page_generation_round(device, WORKBENCH_MODIFY_REQUEST, "wbgen-2",
                                   interactions=True)
    require(first["page_html_sha256"] != second["page_html_sha256"],
            "modification request did not produce a new page artifact")
    for name, round_item in (("wbgen-1", first), ("wbgen-2", second)):
        evidence = round_item["interactions"]
        require(evidence["verified"],
                f"{name}: template interaction evidence missing")
        if AGENT_REQUIRED == "1":
            require(round_item["page_kind"] == "scene",
                    f"{name}: model did not generate through the scene template")
    REPORT["workbench_gen"] = {"rounds": [first, second],
                               "modification_new_artifact": True}
    first_interaction = first["interactions"]
    second_interaction = second["interactions"]
    ok(f"workbench generated then modified: two scene-template artifacts "
       f"({first['generation_seconds']}s / {second['generation_seconds']}s), "
       f"picked {first_interaction['pick']['part_id']}/"
       f"{second_interaction['pick']['part_id']}, "
       f"explode {first_interaction['explode']['initial']}->"
       f"{first_interaction['explode']['final']} / "
       f"{second_interaction['explode']['initial']}->"
       f"{second_interaction['explode']['final']}, drag responsive")


def soak(devices):
    require(SOAK_SECONDS >= 0, "SHU_SOAK_SECONDS must be nonnegative")
    start = time.monotonic()
    states = [view(device) for device in devices]
    shots = [device.rendered(state, "soak-before") for device, state in zip(devices, states)]
    identities = [device.cog_identity() for device in devices]
    connections = [device.status()["connection_id"] for device in devices]
    deadline = time.monotonic() + SOAK_SECONDS
    while time.monotonic() < deadline:
        time.sleep(min(5, max(0, deadline - time.monotonic())))
        for device, state, shot, identity, connection in zip(devices, states, shots, identities, connections):
            require(device.process.poll() is None, "owned QEMU exited during soak")
            unchanged(device, state, shot)
            require(device.cog_identity() == identity and
                    device.status()["connection_id"] == connection, "soak browser/WS churn")
    REPORT["soak"] = {"requested_seconds": SOAK_SECONDS,
                      "observed_seconds": time.monotonic() - start, "claim": "finite stability only"}
    ok(f"finite stability soak {SOAK_SECONDS}s; not a 7x24 endurance claim")


def baseline(devices):
    print("=== /proc baseline (TCG observations, no hardware latency threshold) ===", flush=True)
    for device in devices:
        device.sample("baseline-a")
    time.sleep(5)
    for device in devices:
        device.sample("baseline-b")
        first, last = device.record["samples"][-2:]
        delta = [b - a for a, b in zip(first["cpu_ticks"], last["cpu_ticks"])]
        # Linux guest/guest_nice are already included in user/nice.
        total = sum(delta[:8])
        require(total > 0, "CPU sampling did not advance")
        idle = delta[3] + delta[4]
        device.record["cpu_busy_percent"] = 100 * (total - idle) / total
        interval = last["host_monotonic"] - first["host_monotonic"]
        device.record["sampling_host_seconds"] = interval
        device.record["qemu_host_cpu_one_core_percent"] = 100 * (
            last["qemu_host"]["cpu_ticks"] - first["qemu_host"]["cpu_ticks"]) / (
                os.sysconf("SC_CLK_TCK") * interval)
        first_processes = {(p["pid"], p["start_ticks"]): p for p in first["processes"]}
        require(set(first_processes) == {(p["pid"], p["start_ticks"]) for p in last["processes"]},
                "browser processes changed during CPU baseline")
        browser_delta = sum(p["cpu_ticks"] - first_processes[(p["pid"], p["start_ticks"])]["cpu_ticks"]
                            for p in last["processes"])
        device.record["browser_guest_cpu_capacity_percent"] = 100 * browser_delta / total
        device.record["final_view"] = view(device)
    ok("baseline JSON: native boot timing, guest RSS, /proc CPU ticks/busy%, memory, TCG operation timings")


def card_generation_case(device):
    """G3 门槛：请求域卡片 → 受信 2D 卡片模板页面（零引擎）→ PageView 上屏。

    卡片页零 JS、观感确定性：不上屏拖动证据，但要求页面制品是卡片模板
    原文（``<name>:v<version>`` 标识）且稳定帧门槛成立；真实模型模式下
    额外要求 provenance ``page_kind == "card"``。
    """
    print("=== G3 card generation: request -> card_spec -> trusted card page ===",
          flush=True)
    result = page_generation_round(device, CARD_REQUEST, "cardgen")
    require(result["card_template_referenced"],
            "cardgen: generated page is not a trusted card-template artifact")
    require(not result["engine_referenced"],
            "cardgen: card page must not import the locked engine")
    if AGENT_REQUIRED == "1":
        require(result["page_kind"] == "card",
                "cardgen: model did not generate through a card template")
    REPORT["card_gen"] = result
    ok(f"trusted card template rendered via artifact+PageView "
       f"({result['screenshot']}, colorful={result['colorful_pixel_ratio']}, "
       f"generation={result['generation_seconds']}s, "
       f"model={result['model_label']})")


def main():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    relay = None
    devices = []
    try:
        resolve_gl_display()
        REPORT["provenance"] = collect_provenance()
        REPORT["service_sources"] = validate_source_start(REPORT["provenance"]["source_files"])
        manifest = os.environ.get("SHU_BASELINE_MANIFEST")
        REPORT["manifest_validation"] = (
            validate_manifest(REPORT["provenance"], manifest) if manifest
            else {"result": "not_requested"})
        with tempfile.TemporaryDirectory(prefix="xj-dual-") as directory:
            try:
                relay = Relay()
                wait_for("Shu health", lambda: http("GET", "/health"),
                         lambda state: state.get("status") == "ok", timeout=30)
                require(not rows("SELECT device_id FROM devices"), "e2e requires its own fresh host DB")
                single = (THREE_ONLY or PAGE_GEN_ONLY or WORKBENCH_GEN
                          or CARD_GEN or SINGLE_ONLY or A2UI_SDK_ONLY)
                devices = [Device(index, directory)
                           for index in range(1 if single else 2)]
                require(AGENT_REQUIRED in {"0", "1"}, "SHU_AGENT_REQUIRED must be 0 or 1")
                require(IDLE_SECONDS > 2 * TIMEOUT + 300 + SOAK_SECONDS,
                        "idle timeout too short for isolation/soak; increase SHU_IDLE_SECONDS")
                if not single:
                    require(devices[0].vnc != devices[1].vnc, "duplicate VNC address")
                paths = [path.resolve() for device in devices for path in (device.serial_path, device.qmp_path)]
                require(len(set(paths)) == len(paths), "serial/QMP sockets must be distinct")
                for device in devices:
                    device.start()
                for device in devices:
                    device.bootstrap()
                if THREE_ONLY:
                    # One screen, one purpose: engine artifact -> sample page ->
                    # PageView -> drag interaction, with screenshots as evidence.
                    three_case(devices)
                elif PAGE_GEN_ONLY:
                    # G1 gate: real model request -> published page -> WPE.
                    page_generation_case(devices[0])
                elif A2UI_SDK_ONLY:
                    # 单 QEMU：仅 A2UI SDK 直渲 + Scene3D 宿主组件链路。
                    a2ui_sdk_case(devices)
                    # 受信 2D 卡片模板样板间（§8.4.1 第 3 层首个模板）。
                    coffee_card_case(devices)
                elif WORKBENCH_GEN:
                    # G2 gate: generate a workbench, then modify it.
                    workbench_generation_case(devices[0])
                elif CARD_GEN:
                    # G3 gate: request a domain card -> trusted card template page.
                    card_generation_case(devices[0])
                elif SINGLE_ONLY:
                    # 单 QEMU 完整链路：一台设备跑尽链路主干，含 A2UI 官方载荷。
                    for device in devices:
                        before = device.qmp.shot("initial-fallback")
                        message = device.present(f"{device.name} ISOLATED BASELINE 000000000000")
                        device.rendered(message, "initial", different=before)
                    for device in devices:
                        restart_ownership(device, None)
                        independent_checks(device, None)
                        resync_check(device, None)
                    baseline(devices)
                    soak(devices)
                    page_case(devices)
                    a2ui_official_case(devices)
                    a2ui_sdk_case(devices)
                    three_case(devices)
                else:
                    require(devices[0].device_id != devices[1].device_id,
                            "data images contain the same identity; fresh overlays must yield distinct devices")
                    for device in devices:
                        require(device.serial.run("cat /data/e2e-owner") == device.record["owner_marker"],
                                "data disks share writes")
                    require(len(rows("SELECT device_id FROM devices")) == 2,
                            "expected exactly our two registered identities")
                    try:
                        http("POST", "/v1/surfaces/main/present", {
                            "event_id": "ambiguous", "session_id": "s-ambiguous", "ui": {"component": "TextPanel"}})
                    except urllib.error.HTTPError as exc:
                        require(exc.code == 409, "legacy multi-device main must return 409")
                    else:
                        raise AssertionError("ambiguous legacy present accepted")
                    for device in devices:
                        before = device.qmp.shot("initial-fallback")
                        message = device.present(f"{device.name} ISOLATED BASELINE 000000000000")
                        device.rendered(message, "initial", different=before)
                    for device, peer in ((devices[0], devices[1]), (devices[1], devices[0])):
                        restart_ownership(device, peer)
                        independent_checks(device, peer)
                        resync_check(device, peer)
                    baseline(devices)
                    shared_checks(devices)
                    routing_checks(devices)
                    service_restart(devices)
                    soak(devices)
                    page_case(devices)
                    a2ui_official_case(devices)
                    a2ui_sdk_case(devices)
                    three_case(devices)
                for device in devices:
                    device.record["final_view"] = view(device)
                REPORT["source_stability"] = validate_source_end(REPORT["provenance"]["source_files"])
                REPORT["result"] = "passed"
            finally:
                if sys.exc_info()[0] is not None:
                    for device in devices:
                        try:
                            device.dump_failure()
                        except BaseException as exc:
                            REPORT.setdefault("failure_diagnostic_errors", []).append(str(exc))
                # Only Popen instances created above are terminated. Never pkill
                # or kill(0); keep sockets/logs alive until each QEMU has exited.
                for device in reversed(devices):
                    try:
                        device.close()
                    except Exception as exc:
                        REPORT.setdefault("cleanup_errors", []).append(str(exc))
                if relay is not None:
                    try:
                        relay.close()
                    except Exception as exc:
                        REPORT.setdefault("cleanup_errors", []).append(str(exc))
        require(not REPORT.get("cleanup_errors"), "owned resource cleanup failed")
    except BaseException as exc:
        REPORT["result"] = "failed"
        REPORT["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        original_error = sys.exc_info()[0] is not None
        try:
            (ARTIFACTS / "baseline.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n")
        except Exception as exc:
            if not original_error:
                raise
            print(f"!! Unable to save failure report: {exc}", file=sys.stderr, flush=True)
    blocked = REPORT.get("external_dependency_status") == "blocked"
    print(f"======== session_surface_dual_qemu: {len(REPORT['checks'])} protocol checks passed; "
          f"{'externaldependencyblocked: real Agent/model answer NOT verified; not full-stack PASS' if blocked else 'Agent dependency not blocked'} ========",
          flush=True)


if __name__ == "__main__":
    def interrupted(signum, _frame):
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        main()
    except BaseException as exc:
        print(f"!! FAIL: {type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc()
        sys.exit(1)
