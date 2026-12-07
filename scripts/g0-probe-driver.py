#!/usr/bin/env python3
"""G0 WebGL 能力实测驱动（在 QEMU 所在环境执行：Docker 容器或 Linux 宿主）。

流程：
  1. 在本机 127.0.0.1 启动 G0 收集器（随机端口，报告落 G0_OUTPUT）
  2. 以 QEMU_GL=1（或 G0_GL=0 做软渲染对照）启动 run-qemu.sh
  3. 经串口控制台停掉 discovery 循环，把 Cog 入口指向探针页并重启
  4. 等待端侧探针 POST 报告，落盘报告 + 元数据 + 串口/QEMU 日志

环境变量：
  G0_OUTPUT     报告目录（容器内默认 /work/output/g0-probe）
  G0_IMAGES     镜像目录（容器内默认 /output/images）
  G0_GL         1=virgl（默认），0=软渲染对照
  G0_GL_DISPLAY 透传给 run-qemu.sh 的 QEMU_GL_DISPLAY（可选）
  G0_TIMEOUT    等待报告秒数（默认 240）
  G0_HOST_PLATFORM / G0_HOST_UNAME  宿主信息，写入 meta.json
  G0_INPUT      1=经 QMP input-send-event 注入指针拖动（默认），0=关闭
  G0_INPUTWAIT  探针页基准完成后等待交互的毫秒数（默认 8000，随 ?inputwait= 下发）
  G0_INPUT_ATTEMPTS / G0_INPUT_INTERVAL  注入拖动次数上限与间隔秒数（默认 12 / 1.5）
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("G0_OUTPUT", str(ROOT / "output" / "g0-probe")))
IMAGES = os.environ.get("G0_IMAGES", "/output/images")
GL = os.environ.get("G0_GL", "1") == "1"
GL_DISPLAY = os.environ.get("G0_GL_DISPLAY", "")
TIMEOUT = int(os.environ.get("G0_TIMEOUT", "240"))
DEADLINE = int(os.environ.get("G0_DEADLINE", "25000"))
HOST_PLATFORM = os.environ.get("G0_HOST_PLATFORM", "unknown")
HOST_UNAME = os.environ.get("G0_HOST_UNAME", "unknown")
# Docker 默认以 root 写 bind mount；交还宿主 UID 以免 Linux 上产出 root 文件
OWNER_UID = int(os.environ.get("G0_UID", "0") or 0)
OWNER_GID = int(os.environ.get("G0_GID", "0") or 0)
COLLECTOR = ROOT / "shu/src/xuanji_shu/web_runtime/g0webgl/collector.py"
# G0_PAGE=three：同一 GL/QEMU 链路只加载 three.js 实验样机并截图，
# 不等待探针报告（样机页不上报）。用于“简化为单 QEMU 看效果”的验证。
# G0_PAGE_URL=<http url>：加载任意外部页面（典型用途：枢托管/模型生成的
# 页面制品）并截图 + 注入拖动，同样不等待探针报告。
PAGE = os.environ.get("G0_PAGE", "probe")
PAGE_URL = os.environ.get("G0_PAGE_URL", "").strip()
THREE_PAGE = PAGE == "three"
WORKBENCH_PAGE = PAGE == "workbench"
VISUAL_PAGE = THREE_PAGE or WORKBENCH_PAGE or bool(PAGE_URL)
THREE_SETTLE = float(os.environ.get("G0_THREE_SETTLE", "25"))
# G2 工作台采集参数（style=console|schematic、sel、explode）
WORKBENCH_QUERY = os.environ.get(
    "G0_WORKBENCH_QUERY", "style=console&sel=core")


def workbench_starts_exploded() -> bool:
    """查询串里的 explode=1：页面初始即爆炸，按钮点击的方向是“收起”。"""
    from urllib.parse import parse_qs
    return parse_qs(WORKBENCH_QUERY).get("explode", ["0"])[0] == "1"

STATE = {"serial": None, "qmp": None, "server": None, "thread": None,
         "qemu": None, "qemu_log": None, "xvfb": None}
DRM_DEBUG = os.environ.get("G0_DRM_DEBUG", "0") == "1"
XVFB_SCREEN = os.environ.get("G0_XVFB_SCREEN", "640x480x24")
# 交互证据：Cog 重启后经 QMP 向 virtio-tablet 注入指针拖动（与 e2e-shu-driver
# 同一条已实测链路），探针页 ?inputwait= 保证事件落在报告生成之前。
INPUT = os.environ.get("G0_INPUT", "1") == "1"
INPUTWAIT = int(os.environ.get("G0_INPUTWAIT", "8000"))
INPUT_ATTEMPTS = int(os.environ.get("G0_INPUT_ATTEMPTS", "12"))
INPUT_INTERVAL = float(os.environ.get("G0_INPUT_INTERVAL", "1.5"))


def log(msg: str) -> None:
    print(msg, flush=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def wait_for(label: str, fn, pred=lambda value: bool(value), timeout: float = 120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if pred(value):
            return value
        time.sleep(0.2)
    raise TimeoutError(label)


class Qmp:
    """最小 QMP 客户端：截屏（screendump）、指针注入（input-send-event）。"""

    def __init__(self, path: Path):
        self.s = wait_for(f"qmp socket {path}",
                          lambda: Serial._connect(path), timeout=60)
        self.s.settimeout(120)
        self.file = self.s.makefile("rw")
        try:
            greeting = json.loads(self.file.readline())
            if "QMP" not in greeting:
                raise RuntimeError(f"invalid QMP greeting: {greeting}")
            self.cmd("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def cmd(self, execute: str, arguments=None):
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
            if not line:
                raise RuntimeError("QMP disconnected")
            response = json.loads(line)
            if response.get("id") == token:
                if "error" in response:
                    raise RuntimeError(f"QMP {execute}: {response['error']}")
                return response.get("return")
        raise TimeoutError(f"QMP {execute} timeout")

    def screendump(self, path: Path) -> None:
        self.cmd("screendump", {"filename": str(path)})

    def send_key(self, qcode: str) -> None:
        """注入一次按键（工作台采集契约：数字选部件、E 爆炸）。"""
        self.cmd("send-key", {"keys": [{"type": "qcode", "data": qcode}]})

    def tap(self, x: float, y: float, width: int, height: int) -> None:
        """一次 down/up 点击（abs 坐标归一化到 0..32767）。

        移动、按下、抬起、回位分帧下发，避免合成器把 down/up 与紧随其后的
        指针回位合到同一帧，改变 pointerup 的实际落点。
        """
        def move(px: float, py: float):
            return [
                {"type": "abs",
                 "data": {"axis": "x", "value": int(px * 32767 / width)}},
                {"type": "abs",
                 "data": {"axis": "y", "value": int(py * 32767 / height)}}]
        self.cmd("input-send-event", {"events": move(x, y)})
        time.sleep(0.12)
        self.cmd("input-send-event", {"events": [
            {"type": "btn", "data": {"down": True, "button": "left"}}]})
        time.sleep(0.12)
        self.cmd("input-send-event", {"events": [
            {"type": "btn", "data": {"down": False, "button": "left"}}]})
        time.sleep(0.3)
        self.cmd("input-send-event", {"events": move(0, 0)})

    def screen_size(self, path: Path) -> tuple[int, int]:
        """经 screendump PPM 头取 guest 实际分辨率（abs 坐标按它归一化）。"""
        self.screendump(path)
        with open(path, "rb") as fh:
            header = fh.read(64)
        m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", header)
        if not m:
            raise RuntimeError(f"unexpected screendump format: {header[:20]!r}")
        return int(m[1]), int(m[2])

    def drag(self, x0: int, y0: int, x1: int, y1: int,
             width: int, height: int, steps: int = 8, pause: float = 0.06) -> None:
        """按下-分段移动-抬起的一次拖动（0..32767 绝对坐标，virtio-tablet）。"""
        def ax(x: float) -> int:
            return int(x * 32767 / width)

        def ay(y: float) -> int:
            return int(y * 32767 / height)

        self.cmd("input-send-event", {"events": [
            {"type": "abs", "data": {"axis": "x", "value": ax(x0)}},
            {"type": "abs", "data": {"axis": "y", "value": ay(y0)}},
            {"type": "btn", "data": {"down": True, "button": "left"}}]})
        for i in range(1, steps + 1):
            self.cmd("input-send-event", {"events": [
                {"type": "abs",
                 "data": {"axis": "x", "value": ax(x0 + (x1 - x0) * i / steps)}},
                {"type": "abs",
                 "data": {"axis": "y", "value": ay(y0 + (y1 - y0) * i / steps)}}]})
            time.sleep(pause)
        self.cmd("input-send-event", {"events": [
            {"type": "btn", "data": {"down": False, "button": "left"}}]})

    def close(self) -> None:
        try:
            self.file.close()
        except OSError:
            pass
        try:
            self.s.close()
        except OSError:
            pass


class Serial:
    """串口控制台：持续排空，命令用行首标记包住，避免匹配到回显。"""

    def __init__(self, path: Path, logfile: Path):
        self.buf = b""
        self.lock = threading.Lock()
        self.dead = False
        self.log = open(logfile, "wb", buffering=0)
        self.s = wait_for(f"serial socket {path}",
                          lambda: self._connect(path), timeout=60)
        self.s.settimeout(0.5)
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    @staticmethod
    def _connect(path: Path):
        conn = socket.socket(socket.AF_UNIX)
        try:
            conn.connect(str(path))
            return conn
        except OSError:
            conn.close()
            return None

    def _pump(self) -> None:
        while not self.dead:
            try:
                data = self.s.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            self.log.write(data)
            with self.lock:
                self.buf = (self.buf + data)[-(1 << 20):]
        self.dead = True

    def scan(self) -> str:
        with self.lock:
            return self.buf.decode("utf-8", "replace")

    def send(self, text: str) -> None:
        self.s.sendall((text + "\n").encode())

    def expect(self, pattern: str, timeout: float = 120) -> str:
        regex = re.compile(pattern)
        wait_for(f"console {pattern}", self.scan, regex.search, timeout)
        with self.lock:
            self.buf = b""
        return ""

    def run(self, command: str, timeout: float = 60) -> tuple[int, str]:
        token = uuid.uuid4().hex
        self.send(f"( {command} ) > /tmp/g0-out 2>&1; rc=$?; "
                  f"printf '\\nBEGIN-{token}\\n'; cat /tmp/g0-out; "
                  f"printf '\\nEND-{token}:%s\\n' \"$rc\"")
        pattern = re.compile(rf"(?m)^BEGIN-{token}\r?\n(.*?)^END-{token}:(\d+)\r?$", re.S)

        def found(text):
            return pattern.search(text)

        text = wait_for(f"guest command {command[:40]}", self.scan, found, timeout)
        match = pattern.search(text)
        with self.lock:
            self.buf = b""
        return int(match[2]), match[1].strip()

    def close(self) -> None:
        self.dead = True
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()
        self.thread.join(timeout=2)
        self.log.close()


def load_threejs():
    """Standalone load (the container has no shu package dependencies)."""
    spec = importlib.util.spec_from_file_location(
        "g0_threejs",
        ROOT / "shu/src/xuanji_shu/web_runtime/threejs/__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_workbench():
    """Standalone load of the G2 workbench template (no package deps)."""
    spec = importlib.util.spec_from_file_location(
        "g0_workbench",
        ROOT / "shu/src/xuanji_shu/web_runtime/threejs/workbench.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def start_collector():
    spec = importlib.util.spec_from_file_location("g0_collector", COLLECTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    server = module.make_server("127.0.0.1", 0, OUT)
    port = server.server_address[1]
    if THREE_PAGE:
        # 绑定后再生成（引擎 URL 需要实际端口）；guest 经 10.0.2.2 访问。
        server.RequestHandlerClass.three_html = load_threejs().sample_page_html(
            f"http://10.0.2.2:{port}/three-engine.js").encode("utf-8")
    if WORKBENCH_PAGE:
        server.RequestHandlerClass.workbench_html = load_workbench().workbench_page_html(
            f"http://10.0.2.2:{port}/three-engine.js").encode("utf-8")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    STATE.update(server=server, thread=thread)
    return port


def start_xvfb():
    """无 DISPLAY 时自管 Xvfb：ghost 启动 QEMU GTK 并用于整屏截图。"""
    if os.environ.get("DISPLAY") or not shutil.which("Xvfb"):
        return None, None
    for number in range(99, 105):
        display = f":{number}"
        socket_path = Path("/tmp/.X11-unix") / f"X{number}"
        if socket_path.exists():
            continue
        proc = subprocess.Popen(
            ["Xvfb", display, "-screen", "0", XVFB_SCREEN, "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        try:
            wait_for(f"Xvfb {display}", lambda: socket_path.exists() or proc.poll() is not None,
                     bool, timeout=10)
        except TimeoutError:
            proc.terminate()
            continue
        if proc.poll() is not None:
            continue
        os.environ["DISPLAY"] = display
        os.environ["QEMU_GL_FULLSCREEN"] = "1"
        STATE["xvfb"] = proc
        # 无 WM 时 GTK 的 full-screen 不生效，QEMU 窗口停在 640x520，
        # guest 会选 640x505。matchbox 让窗口铺满 Xvfb 屏，截图即全分辨率。
        wm = shutil.which("matchbox-window-manager")
        if wm:
            state_wm = subprocess.Popen(
                [wm, "-use_titlebar", "no"],
                env={**os.environ, "DISPLAY": display},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            STATE["wm"] = state_wm
            time.sleep(0.5)
        log(f">>> Xvfb {display}（{XVFB_SCREEN}）")
        return proc, display
    log("!! 无法启动 Xvfb，GL 显示与截图将不可用")
    return None, None


def capture_screen(display: str | None, out_png: Path) -> bool:
    if not display or not (shutil.which("xwd") and shutil.which("xwdtopnm")
                           and shutil.which("pnmtopng")):
        return False
    xwd = Path("/tmp/g0-screen.xwd")
    try:
        subprocess.run(["xwd", "-root", "-display", display, "-silent",
                        "-out", str(xwd)], check=True, timeout=20,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pnm = subprocess.Popen(["xwdtopnm", str(xwd)], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
        with open(out_png, "wb") as out:
            subprocess.run(["pnmtopng"], stdin=pnm.stdout, stdout=out,
                           check=True, timeout=20, stderr=subprocess.DEVNULL)
        pnm.wait(timeout=5)
        ok = out_png.is_file() and out_png.stat().st_size > 0
        log(f">>> 截图 {out_png.name}: {'ok' if ok else 'empty'}")
        return ok
    except Exception as exc:
        log(f"!! 截图失败：{type(exc).__name__}: {exc}")
        return False


def start_qemu(serial_sock: Path, qmp_sock: Path):
    env = os.environ.copy()
    env["QEMU_GL"] = "1" if GL else "0"
    env["QEMU_SERIAL_SOCK"] = str(serial_sock)
    env["QEMU_QMP_SOCK"] = str(qmp_sock)
    if GL_DISPLAY:
        env["QEMU_GL_DISPLAY"] = GL_DISPLAY
    if DRM_DEBUG:
        env["QEMU_KERNEL_EXTRA"] = "drm.debug=0x1e"
    logfile = open(OUT / "qemu.log", "wb")
    STATE["qemu_log"] = logfile
    proc = subprocess.Popen(
        [str(ROOT / "scripts/run-qemu.sh"), str(IMAGES)],
        cwd=str(ROOT), env=env, stdout=logfile, stderr=subprocess.STDOUT,
        start_new_session=True)
    STATE["qemu"] = proc
    return proc


def qemu_version() -> str:
    try:
        return subprocess.check_output(
            ["qemu-system-aarch64", "--version"], text=True,
            stderr=subprocess.DEVNULL).splitlines()[0]
    except Exception:
        return "unknown"


def probe_summary(report: dict, guest_virgl: bool = False) -> dict:
    webgl2 = report.get("webgl2") or {}
    webgl1 = report.get("webgl1") or {}
    best = webgl2 if webgl2.get("available") else webgl1
    renderer = best.get("unmasked_renderer") or best.get("renderer") or ""
    bench = report.get("benchmark") or {}
    shaders = best.get("shaders") or {}
    pointer = report.get("input") or {}
    # virgl 的 GL_RENDERER 是宿主 GPU 名（如 "Apple GPU"），不含 "virgl"；
    # 以 guest 内核 virtio_gpu 的 +virgl 特性为准，renderer 仅作补充。
    return {
        "webgl2": bool(webgl2.get("available")),
        "webgl1": bool(webgl1.get("available")),
        "renderer": best.get("renderer"),
        "unmasked_renderer": best.get("unmasked_renderer"),
        "vendor": best.get("vendor"),
        "shader_ok": any(v == "ok" for v in shaders.values()),
        "bench_fps": bench.get("fps"),
        "bench_p95_frame_ms": bench.get("p95_frame_ms"),
        "bench_raf_fallback": bench.get("raf_fallback"),
        "first_frame_ms": (report.get("timing") or {}).get("first_frame_ms"),
        "input_observed": bool(pointer.get("observed")),
        "pointer_events": pointer.get("pointer_events", 0),
        "virgl_active": guest_virgl or "virgl" in renderer.lower(),
    }


def probe_resolution(qmp: Qmp | None, serial: Serial) -> tuple[int, int] | None:
    """guest 实际分辨率：优先 screendump，GL 显示下回退 sysfs。"""
    if qmp is not None:
        try:
            return qmp.screen_size(OUT / "input-screen.ppm")
        except Exception as exc:
            # gtk,gl=on 显示下 guest 表面不经 QEMU 帧缓冲，screendump 报
            # "no surface"；改从 guest sysfs 读分辨率（abs 坐标按其归一化）
            log(f"!! screendump 取分辨率不可用（{exc}），改读 guest sysfs")
    for cmd, pattern in [
        ("cat /sys/class/graphics/fb0/virtual_size 2>/dev/null", r"(\d+),(\d+)"),
        ("cat /sys/class/drm/card*-*/modes 2>/dev/null | head -1", r"(\d+)x(\d+)"),
    ]:
        try:
            _, out = serial.run(cmd, timeout=30)
        except Exception:
            continue
        m = re.search(pattern, out)
        if m:
            return int(m[1]), int(m[2])
    return None


def inject_interaction(qmp: Qmp | None, serial: Serial) -> dict:
    """Cog 重启后经 QMP 注入指针拖动，为报告的 input.observed 提供交互证据。

    页面加载完成时刻不确定，故循环注入：探针页 ?inputwait= 会推迟上报直到
    首个指针事件，页面加载后的第一次拖动即被观测；报告落盘即停止。
    """
    if qmp is None:
        return {"attempted": False, "reason": "qmp_unavailable"}
    size = probe_resolution(qmp, serial)
    if size is None:
        return {"attempted": False, "reason": "resolution_unknown"}
    width, height = size
    x0, x1, y = int(width * 0.25), int(width * 0.75), int(height * 0.5)
    info = {"attempted": True, "resolution": [width, height],
            "path": [[x0, y], [x1, y]], "attempts": 0}
    for _ in range(INPUT_ATTEMPTS):
        if sorted(OUT.glob("g0-probe-*.json")):
            break
        try:
            qmp.drag(x0, y, x1, y, width, height)
            info["attempts"] += 1
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
            log(f"!! 交互注入失败：{info['error']}")
            break
        time.sleep(INPUT_INTERVAL)
    log(f">>> 交互注入：{info['attempts']} 次拖动（{width}x{height}）")
    return info


def collect_diagnostics(serial: Serial, port: int) -> str:
    """报告未到达时抓取 guest 侧状态，落盘供排查。"""
    checks = {
        "wget_health": f"wget -q -T 5 -O- http://10.0.2.2:{port}/health",
        "wget_probe_head": (f"wget -q -T 5 -O- "
                            f"'http://10.0.2.2:{port}/probe.html?report=x' | head -c 200"),
        "cog_pid": "pidof cog; cat /run/cog.pid 2>/dev/null",
        "degraded": "ls -l /run/cog.degraded 2>/dev/null; true",
        "cog_status": "p=$(pidof cog | cut -d' ' -f1); "
                      "[ -n \"$p\" ] && cat /proc/$p/status | head -20; true",
        "console_logs": "grep -aE 'G0_PROBE|CONSOLE' /tmp/cog.log 2>/dev/null "
                        "| tail -40; true",
        "cog_log_tail": "tail -120 /tmp/cog.log 2>/dev/null; true",
        "dmesg_tail": "dmesg | tail -20",
    }
    sections = []
    for name, cmd in checks.items():
        try:
            rc, out = serial.run(cmd, timeout=45)
        except Exception as exc:  # 诊断本身不应掩盖原始失败
            rc, out = -1, f"<{type(exc).__name__}: {exc}>"
        sections.append(f"### {name} (rc={rc})\n{out}")
    text = "\n\n".join(sections)
    (OUT / "diagnostics.txt").write_text(text, encoding="utf-8")
    return text


def write_archive(report: dict, meta: dict) -> None:
    summary = report.get("_summary") or probe_summary(report)
    lines = [
        "# G0 WebGL 探测报告",
        "",
        f"- 时间：{meta['generated_at']}",
        f"- 宿主：{meta['host_platform']} / {meta['host_uname']}",
        f"- QEMU：{meta['qemu_version']}（QEMU_GL={meta['qemu_gl']}，display={meta['gl_display']}）",
        f"- guest cmdline：`{meta['guest']['cmdline']}`",
        f"- DRM 驱动：`{meta['guest']['render_driver']}`",
        f"- supervisor：`{meta['guest']['supervisor_render']}`",
        "",
        "| 项 | 值 |",
        "|---|---|",
        f"| WebGL2 上下文 | {'可用' if summary['webgl2'] else '不可用'} |",
        f"| WebGL1 上下文 | {'可用' if summary['webgl1'] else '不可用'} |",
        f"| 着色器编译 | {'通过' if summary['shader_ok'] else '失败'} |",
        f"| renderer | `{summary['renderer']}` |",
        f"| unmasked renderer | `{summary['unmasked_renderer']}` |",
        f"| virgl 生效 | {'是' if summary['virgl_active'] else '否（软渲染）'} |",
        f"| 基准驱动 | {'定时器兜底（rAF 停摆）' if summary['bench_raf_fallback'] else 'requestAnimationFrame'} |",
        f"| fps / p95 | {summary['bench_fps']} / {summary['bench_p95_frame_ms']} ms |",
        f"| 首帧 | {summary['first_frame_ms']} ms |",
        f"| 指针交互 | {'已观测（' + str(summary['pointer_events']) + ' 个事件）' if summary['input_observed'] else '未观测'} |",
        f"| page flip 失败 | {meta['guest'].get('page_flip_failures', 0)} |",
        "",
    ]
    injection = meta.get("input_injection") or {}
    if injection.get("attempted"):
        lines += [f"- 交互注入：QMP input-send-event 拖动 {injection.get('attempts', 0)} 次"
                  f"（分辨率 {injection.get('resolution')}，路径 {injection.get('path')}）", ""]
    shots = [name for name in ("0-baseline.png", "screen.png") if (OUT / name).is_file()]
    if shots:
        lines += [f"- 截图：{', '.join(shots)}", ""]
    renderer_text = (summary.get("unmasked_renderer") or summary.get("renderer") or "")
    if not summary.get("virgl_active"):
        lines += ["> 本次为 QEMU_GL=0 软渲染对照：guest 内核无 +virgl，",
                  "> WebGL 能力仍可测，但渲染路径与性能不代表 GPU/真机。", ""]
    elif any(name in renderer_text.lower() for name in ("llvmpipe", "softpipe", "swrast")):
        lines += ["> 宿主 GL 为软件渲染（llvmpipe/softpipe）：virgl 协议路径真实，",
                  "> 性能与驱动行为不代表真机 GPU（Mali）。", ""]
    else:
        # WebKit 硬编码伪装：WPE 2.50 的 WebGLRenderingContextBase 对
        # UNMASKED_RENDERER/VENDOR 恒定返回 "Apple GPU"/"Apple Inc."
        # （伪装串与宿主 GPU 无关，macOS/Linux 宿主上显示相同）。
        lines += ["> unmasked_renderer 是 WebKit 硬编码伪装串，不代表宿主 GPU；",
                  "> 宿主 GPU 身份以 qemu.log 的 gl_version 与宿主侧 eglinfo 为准。",
                  "> 仍经容器/QEMU 虚拟化，性能数字不代表目标板卡（Mali）表现。", ""]
    if summary.get("bench_raf_fallback"):
        lines += ["> 本次基准在 rAF 停摆后切换为定时器推进，帧率未与 vsync 对齐。", ""]
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    meta["summary"] = summary
    (OUT / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def chown_tree(path: Path) -> None:
    """容器以 root 运行时把归档文件交还宿主用户（macOS 上为无害 no-op）。"""
    if os.geteuid() != 0 or (OWNER_UID, OWNER_GID) == (0, 0):
        return
    for item in [path, *path.rglob("*")]:
        try:
            os.chown(item, OWNER_UID, OWNER_GID)
        except OSError:
            pass


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    xvfb_proc, xvfb_display = start_xvfb()
    port = start_collector()
    if THREE_PAGE:
        url = f"http://10.0.2.2:{port}/three.html?spin=0"
    elif WORKBENCH_PAGE:
        url = f"http://10.0.2.2:{port}/workbench.html?{WORKBENCH_QUERY}"
    elif PAGE_URL:
        if not PAGE_URL.startswith(("http://", "https://")):
            raise ValueError("G0_PAGE_URL must be an http(s) URL")
        url = PAGE_URL
    else:
        url = (f"http://10.0.2.2:{port}/probe.html"
               f"?report=http://10.0.2.2:{port}/report&deadline={DEADLINE}")
        if INPUT:
            # 探针页基准完成后等待交互再上报，保证注入的拖动落在报告窗口内
            url += f"&inputwait={INPUTWAIT}"
    log(f">>> G0 收集器：127.0.0.1:{port}（guest 经 10.0.2.2 访问）")
    log(f">>> 启动 QEMU（QEMU_GL={1 if GL else 0}，镜像 {IMAGES}）")
    serial_sock = OUT / "serial.sock"
    qmp_sock = OUT / "qmp.sock"
    for path in (serial_sock, qmp_sock):
        path.unlink(missing_ok=True)
    proc = start_qemu(serial_sock, qmp_sock)

    STATE["serial"] = Serial(serial_sock, OUT / "serial.log")
    serial = STATE["serial"]
    serial.send("")
    serial.expect(r"(?m)^# [ \t]*\r?$", timeout=300)
    log(">>> guest shell 就绪")
    serial.run("stty columns 1000")
    # QMP 始终连接：截图之外，交互注入（input-send-event）也走这条通道
    qmp = None
    try:
        qmp = Qmp(qmp_sock)
        STATE["qmp"] = qmp
    except Exception as exc:
        log(f"!! QMP 不可用：{type(exc).__name__}: {exc}（截图与交互注入将跳过）")
    if xvfb_display:
        capture_screen(xvfb_display, OUT / "0-baseline.png")
    elif qmp is not None:
        try:
            qmp.screendump(OUT / "0-baseline.ppm")
        except Exception as exc:
            log(f"!! QMP 截图不可用：{type(exc).__name__}: {exc}")
    if DRM_DEBUG:
        # 打开 DRM 内核日志，捕获 atomic commit 的拒绝原因（dmesg）
        serial.run("echo 0x1e > /sys/module/drm/parameters/debug 2>/dev/null; true")

    # 停掉 discovery：它会按璇玑枢地址重写 /tmp/xuanji-url 并重启 Cog
    serial.run('kill "$(cat /run/xuanji-discovery.pid 2>/dev/null)" 2>/dev/null; '
               'rm -f /run/xuanji-discovery.pid; true')
    guest = {}
    for key, cmd in {
        "cmdline": "cat /proc/cmdline",
        "render_driver": 'for d in /sys/class/drm/renderD*/device/driver; do '
                         'readlink -f "$d"; done',
        "uevent": 'cat /sys/class/drm/renderD*/device/uevent 2>/dev/null',
        "dmesg": "dmesg | grep -iE 'virtio_gpu|virgl' | tail -20",
    }.items():
        _, guest[key] = serial.run(cmd, timeout=45)

    log(f">>> 端侧加载{'页面' if VISUAL_PAGE else '探针'}：{url}")
    serial.run(f"printf '%s\\n' '{url}' > /tmp/xuanji-url")
    # 调试日志（Cog/WPE GL 错误落 /tmp/cog.log），同时启用 inspector
    serial.run("touch /tmp/xuanji-debug")
    rc, out = serial.run("/etc/init.d/S50cog restart", timeout=90)
    if rc != 0:
        raise RuntimeError(f"Cog 重启失败：{out}")

    rc, out = serial.run(f"wget -q -T 5 -O- http://10.0.2.2:{port}/health", timeout=30)
    log(f">>> guest→收集器连通性：rc={rc} body={out[:60]!r}")

    if VISUAL_PAGE:
        # 只验证页面视觉效果：等待首帧上屏 → 截图 → 注入拖动 → 再截图。
        log(f">>> 页面已加载，等待渲染 {THREE_SETTLE:.0f}s…")
        time.sleep(THREE_SETTLE)

        def capture(name):
            if xvfb_display:
                return capture_screen(xvfb_display, OUT / name)
            if qmp is not None:
                try:
                    qmp.screendump(OUT / name.replace(".png", ".ppm"))
                    return True
                except Exception as exc:
                    log(f"!! 截图失败：{type(exc).__name__}: {exc}")
            return False

        dragged_name = ("three-dragged.png" if THREE_PAGE else
                        "workbench-dragged.png" if WORKBENCH_PAGE else "dragged.png")
        shots = []
        if capture("screen.png"):
            shots.append("screen.png")
        if WORKBENCH_PAGE and qmp is not None:
            # 工作台采集契约：键盘 1-6 选部件、E 爆炸（?sel= 预选、?explode=
            # 初始爆炸）。virtio-keyboard 已由 run-qemu.sh 声明，但实测 Cog
            # DRM/kiosk 下按键不达视图，故键盘只作探测，命中不了就退回指针：
            # 点右下角按钮爆炸（页面用 pointerup 驱动，绕过失效的 click 合成）、
            # 点画布拾取部件。
            size = probe_resolution(qmp, serial) or (1280, 800)
            w, h = size
            last_frame = (OUT / "screen.png").read_bytes() if shots else b""

            def taken(name):
                """截图并与上一张认可画面比较；有变化才记账，避免无效帧。"""
                nonlocal last_frame
                if not capture(name):
                    return False
                path = OUT / name
                if not path.is_file():
                    path = path.with_suffix(".ppm")   # screendump 路径
                frame = path.read_bytes()
                if not frame or frame == last_frame:
                    return False
                last_frame = frame
                shots.append(name)
                return True

            # 初始已爆炸时按钮方向相反，产物名随之改为“收起后”的画面。
            toggled_name = ("workbench-collapsed.png" if workbench_starts_exploded()
                            else "workbench-exploded.png")
            qmp.send_key("e")
            time.sleep(1.2)
            if taken(toggled_name):
                log(f">>> 爆炸切换命中（键盘 E → {toggled_name}）")
            else:
                for bx, by in ((w - 76, h - 107), (w - 66, h - 100),
                               (w - 90, h - 100)):
                    qmp.tap(bx, by, w, h)
                    time.sleep(1)
                    if taken(toggled_name):
                        log(f">>> 爆炸切换命中（按钮点击 → {toggled_name}）")
                        break

            qmp.send_key("2")   # 基座：预选 core 时拾取结果必现高亮 + 面板联动
            time.sleep(1.2)
            if taken("workbench-selected.png"):
                log(">>> 部件拾取命中（键盘 2：基座）")
            else:
                for fx, fy in ((0.5, 0.72), (0.5, 0.66), (0.45, 0.70),
                               (0.55, 0.70)):
                    qmp.tap(int(w * fx), int(h * fy), w, h)
                    time.sleep(1)
                    if taken("workbench-selected.png"):
                        log(">>> 部件拾取命中（基座）")
                        break
        size = probe_resolution(qmp, serial)
        if qmp is not None and INPUT and size:
            width, height = size
            x0, x1, y = int(width * 0.3), int(width * 0.7), int(height * 0.55)
            qmp.drag(x0, y, x1, y, width, height)
            log(f">>> 注入拖动 ({x0},{y}) -> ({x1},{y})，分辨率 {width}x{height}")
            time.sleep(5)
            if capture(dragged_name):
                shots.append(dragged_name)
        serial_text = (OUT / "serial.log").read_text(
            encoding="utf-8", errors="replace")
        render = re.search(r"cog-supervisor: 渲染模式=[^\r\n]*", serial_text)
        meta = {
            "schema": 1, "generated_at": started, "finished_at": utc_now(),
            "page": ("three" if THREE_PAGE else
                     "workbench" if WORKBENCH_PAGE else "url"),
            "url": url, "qemu_gl": GL,
            "gl_display": GL_DISPLAY or "auto", "qemu_version": qemu_version(),
            "xvfb_display": xvfb_display,
            "screenshots": shots,
            "guest": {**guest, "supervisor_render":
                      render.group(0) if render else "未捕获"},
        }
        if THREE_PAGE:
            meta["engine_revision"] = load_threejs().ENGINE_REVISION
        (OUT / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        chown_tree(OUT)
        log(f"=== 页面截图完成：{', '.join(shots) or '无截图'} ===")
        return 0 if shots else 1

    log(">>> Cog 已重启，等待探针上报…")
    injection = (inject_interaction(qmp, serial) if INPUT
                 else {"attempted": False, "reason": "disabled"})

    try:
        report_path = wait_for(
            "G0 report", lambda: sorted(OUT.glob("g0-probe-*.json")), bool,
            timeout=TIMEOUT)
    except TimeoutError:
        log("!! 探针未上报，抓取 guest 诊断…")
        diag = collect_diagnostics(serial, port)
        print(diag[-4000:], file=sys.stderr, flush=True)
        raise
    report_file = report_path[-1]
    report = json.loads(report_file.read_text(encoding="utf-8"))

    if xvfb_display:
        # 等合成器呈现最终状态（renderSummary 已在 POST 前执行）
        time.sleep(2)
        capture_screen(xvfb_display, OUT / "screen.png")
    elif qmp is not None:
        try:
            qmp.screendump(OUT / "screen.ppm")
        except Exception as exc:
            log(f"!! 截图失败：{type(exc).__name__}: {exc}")
    # 成功也抓一小段 Cog 日志：page flip 失败会解释 rAF/基准行为
    try:
        _, cog_tail = serial.run("tail -60 /tmp/cog.log 2>/dev/null; true", timeout=45)
    except Exception:
        cog_tail = ""
    page_flip_failures = cog_tail.count("failed to schedule a page flip")
    drm_dmesg = ""
    if DRM_DEBUG:
        _, drm_dmesg = serial.run("dmesg", timeout=60)
        (OUT / "dmesg.log").write_text(drm_dmesg, encoding="utf-8")
    serial_text = (OUT / "serial.log").read_text(encoding="utf-8", errors="replace")
    m = re.search(r"cog-supervisor: 渲染模式=[^\r\n]*", serial_text)
    meta = {
        "schema": 1,
        "generated_at": started,
        "finished_at": utc_now(),
        "host_platform": HOST_PLATFORM,
        "host_uname": HOST_UNAME,
        "container_uname": " ".join(platform.uname()),
        "qemu_gl": GL,
        "gl_display": GL_DISPLAY or "auto",
        "qemu_version": qemu_version(),
        "xvfb_display": xvfb_display,
        "probe_url": url,
        "report_file": report_file.name,
        "input_injection": injection,
        "guest": {**guest, "supervisor_render": m.group(0) if m else "未捕获",
                  "page_flip_failures": page_flip_failures,
                  "cog_log_tail": cog_tail[-4000:],
                  "drm_debug_dmesg": drm_dmesg[-8000:]},
        "screenshots": [name for name in
                        ("0-baseline.png", "screen.png", "0-baseline.ppm", "screen.ppm")
                        if (OUT / name).is_file()],
    }
    guest_virgl = "+virgl" in (guest.get("dmesg") or "")
    meta["guest"]["virtio_gpu_virgl"] = guest_virgl
    summary = probe_summary(report, guest_virgl)
    report["_summary"] = summary
    write_archive(report, meta)
    chown_tree(OUT)

    log("")
    log(f"=== G0 探测完成：{report_file.name} ===")
    log(f"    WebGL2={summary['webgl2']} WebGL1={summary['webgl1']} "
        f"shader={'ok' if summary['shader_ok'] else 'fail'} "
        f"virgl={'YES' if summary['virgl_active'] else 'NO'} "
        f"fps={summary['bench_fps']} p95={summary['bench_p95_frame_ms']}ms")
    log(f"    input={'OBSERVED' if summary['input_observed'] else 'none'}"
        f"（{summary['pointer_events']} 个指针事件）")
    log(f"    renderer={summary['unmasked_renderer'] or summary['renderer']}")
    log(f"    归档：{OUT}")
    if GL and not summary["virgl_active"]:
        log("!! 警告：QEMU_GL=1 但端侧 renderer 未显示 virgl（可能回退软渲染）")
        return 2
    if INPUT and not summary["input_observed"]:
        log("!! 警告：已注入交互但探针页未观测到指针事件（input.observed=false）")
        return 3
    return 0


def cleanup() -> None:
    qemu = STATE.get("qemu")
    if qemu is not None and qemu.poll() is None:
        try:
            os.killpg(os.getpgid(qemu.pid), signal.SIGTERM)
        except OSError:
            pass
        try:
            qemu.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(qemu.pid), signal.SIGKILL)
            except OSError:
                pass
    serial = STATE.get("serial")
    if serial is not None:
        serial.close()
    qmp = STATE.get("qmp")
    if qmp is not None:
        qmp.close()
    wm = STATE.get("wm")
    if wm is not None and wm.poll() is None:
        try:
            os.killpg(os.getpgid(wm.pid), signal.SIGTERM)
        except OSError:
            pass
    xvfb = STATE.get("xvfb")
    if xvfb is not None and xvfb.poll() is None:
        try:
            os.killpg(os.getpgid(xvfb.pid), signal.SIGTERM)
        except OSError:
            pass
    server = STATE.get("server")
    if server is not None:
        server.shutdown()
        server.server_close()
    for key in ("serial.sock", "qmp.sock"):
        try:
            (OUT / key).unlink()
        except OSError:
            pass
    logfile = STATE.get("qemu_log")
    if logfile is not None:
        logfile.close()


if __name__ == "__main__":
    try:
        exit_code = main()
    except SystemExit:
        raise
    except BaseException as exc:
        print(f"!! G0 FAIL: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        qemu_log = OUT / "qemu.log"
        if qemu_log.is_file():
            tail = qemu_log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            print("--- qemu.log tail ---", file=sys.stderr)
            print("\n".join(tail), file=sys.stderr)
        exit_code = 1
    finally:
        cleanup()
    sys.exit(exit_code)
