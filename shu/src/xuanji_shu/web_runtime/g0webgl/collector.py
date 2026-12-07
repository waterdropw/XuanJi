"""G0 WebGL 能力探测收集器（宿主侧 harness）。

托管 ``probe.html`` 并接收端侧探针 POST 的 JSON 结果，落盘到输出目录。
标准库实现（http.server），不引入额外依赖。

用法：

    uv run --project shu python -m xuanji_shu.web_runtime.g0webgl \
        --port 8899 --out output/g0-probe

加载探针：

* 宿主机浏览器： ``http://127.0.0.1:8899/probe.html?report=http://127.0.0.1:8899/report``
* QEMU 端侧（user 网络，``10.0.2.2`` 即宿主 loopback）：
  设备浏览器打开 ``http://10.0.2.2:8899/probe.html?report=http://10.0.2.2:8899/report``。
  收集器默认只绑定 ``127.0.0.1``：guest 经 slirp 访问 ``10.0.2.2`` 命中宿主
  loopback，无需监听 ``0.0.0.0``。

结果文件： ``<out>/g0-probe-<时间戳>.json`` 与覆盖写的 ``<out>/latest.json``。
报告通过校验才落盘：必须是 JSON 对象且包含整数 ``probe_ver`` 与字符串
``generated_at``，防止端侧任意脚本把收集器当无鉴权写入口。
"""

from __future__ import annotations

import argparse
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

_PROBE_HTML = Path(__file__).resolve().parent / "probe.html"
# G0_PAGE=three：收集器同时托管可操作 three.js 样机与 vendored 引擎
_ENGINE_FILE = Path(__file__).resolve().parents[1] / "threejs" / "three.module.min.js"

_REQUIRED_KEYS = {"probe_ver": int, "generated_at": str}


def validate_report(payload: Any) -> str | None:
    """返回拒绝原因；合法报告返回 None。"""
    if not isinstance(payload, dict):
        return "report must be a JSON object"
    for key, typ in _REQUIRED_KEYS.items():
        if key not in payload:
            return f"missing required key: {key}"
        if not isinstance(payload[key], typ):
            return f"key {key} must be {typ.__name__}"
    return None


def save_report(outdir: Path, payload: dict[str, Any]) -> Path:
    """按时间戳落盘并覆盖写 latest.json，返回主文件路径。"""
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]
    target = outdir / f"g0-probe-{stamp}.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    (outdir / "latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


class _Handler(BaseHTTPRequestHandler):
    # 每实例注入：outdir 由 make_server 闭包写入；three 样机 HTML 可选
    outdir: Path
    three_html: bytes = b""
    workbench_html: bytes = b""

    def log_message(self, fmt: str, *args: object) -> None:  # 静默访问日志
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # 同机宿主页面 / 不同端口加载均可能跨源；harness 场景放开即可
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(status,
                   json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, b"", "text/plain")

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/probe.html", "/index.html"):
            body = _PROBE_HTML.read_bytes()
            self._send(200, body, "text/html; charset=utf-8")
        elif path in ("/three", "/three.html") and self.three_html:
            self._send(200, self.three_html, "text/html; charset=utf-8")
        elif path in ("/workbench", "/workbench.html") and self.workbench_html:
            self._send(200, self.workbench_html, "text/html; charset=utf-8")
        elif path == "/three-engine.js":
            self._send(200, _ENGINE_FILE.read_bytes(),
                       "text/javascript; charset=utf-8")
        elif path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path.split("?", 1)[0] != "/report":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"null")
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": "body is not valid JSON"})
            return
        reason = validate_report(payload)
        if reason is not None:
            self._json(400, {"error": reason})
            return
        target = save_report(self.outdir, payload)
        self._json(200, {"saved": target.name})


def make_server(host: str, port: int, outdir: Path,
                three_html: bytes = b"",
                workbench_html: bytes = b"") -> ThreadingHTTPServer:
    """构造收集器实例（测试与 CLI 共用）。"""
    handler = type("_BoundHandler", (_Handler,),
                   {"outdir": outdir, "three_html": three_html,
                    "workbench_html": workbench_html})
    return ThreadingHTTPServer((host, port), handler)


def run(host: str, port: int, outdir: Path) -> None:
    server = make_server(host, port, outdir)
    bound_host, bound_port = server.server_address[:2]
    print("G0 探针收集器已启动：")
    print(f"  宿主机: http://{bound_host}:{bound_port}/probe.html"
          f"?report=http://{bound_host}:{bound_port}/report")
    print(f"  QEMU端: http://10.0.2.2:{bound_port}/probe.html"
          f"?report=http://10.0.2.2:{bound_port}/report")
    print(f"  报告目录: {outdir}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
