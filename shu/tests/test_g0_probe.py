"""G0 探针收集器：报告校验、落盘与 HTTP 行为。"""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from xuanji_shu.web_runtime.g0webgl.collector import (
    make_server,
    save_report,
    validate_report,
)

VALID_REPORT = {
    "probe_ver": 1,
    "generated_at": "2026-12-05T00:00:00Z",
    "webgl2": {"available": True},
    "benchmark": {"p95_frame_ms": 16.7, "fps": 59.9},
}


def start_server(tmp_path: Path):
    """绑定临时端口的收集器实例，返回 (server, base_url)。"""
    server = make_server("127.0.0.1", 0, tmp_path)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def get(base: str, path: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(base + path) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def post(base: str, path: str, body: bytes) -> tuple[int, dict]:
    req = urllib.request.Request(
        base + path, data=body, method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_validate_report_accepts_minimal_payload():
    assert validate_report(VALID_REPORT) is None


def test_validate_report_rejects_non_object():
    assert validate_report([1, 2]) is not None
    assert validate_report("nope") is not None


def test_validate_report_rejects_missing_or_mistyped_keys():
    assert validate_report({"generated_at": "x"}) is not None
    assert validate_report({"probe_ver": "1", "generated_at": "x"}) is not None


def test_save_report_writes_timestamped_file_and_latest(tmp_path):
    target = save_report(tmp_path, VALID_REPORT)
    assert target.parent == tmp_path
    assert target.name.startswith("g0-probe-")
    assert json.loads(target.read_text(encoding="utf-8")) == VALID_REPORT
    assert json.loads((tmp_path / "latest.json").read_text(encoding="utf-8")) == VALID_REPORT


def test_server_health_and_probe_page(tmp_path):
    server, base = start_server(tmp_path)
    try:
        status, body = get(base, "/health")
        assert status == 200
        assert json.loads(body) == {"status": "ok"}

        status, html = get(base, "/probe.html")
        assert status == 200
        # 探针页关键出口标记齐备，自动化 harness 依赖这些锚点
        assert b"G0_PROBE_DONE" in html
        assert b"G0_PROBE_RESULT:" in html
        assert b"webgl2" in html
        # 交互证据：inputwait 延迟上报 + document 级指针监听
        assert b"inputwait" in html
        assert b"G0_PROBE_INPUT_WAIT" in html
        assert b"document.addEventListener(\"pointerdown\"" in html

        status, _ = get(base, "/nope")
        assert status == 404
    finally:
        server.shutdown()


def test_server_hosts_three_sample_and_engine(tmp_path):
    sample = b"<!DOCTYPE html><html><body>THREE SAMPLE</body></html>"
    server = make_server("127.0.0.1", 0, tmp_path, sample)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        status, body = get(base, "/three.html")
        assert status == 200 and body == sample
        status, engine = get(base, "/three-engine.js")
        assert status == 200
        assert len(engine) > 600_000
        assert b"SPDX-License-Identifier: MIT" in engine[:200]
    finally:
        server.shutdown()


def test_three_page_is_404_without_sample(tmp_path):
    server, base = start_server(tmp_path)
    try:
        status, _ = get(base, "/three.html")
        assert status == 404
    finally:
        server.shutdown()


def test_server_accepts_valid_report(tmp_path):
    server, base = start_server(tmp_path)
    try:
        status, payload = post(base, "/report",
                               json.dumps(VALID_REPORT).encode())
        assert status == 200
        assert payload["saved"].startswith("g0-probe-")
        saved = json.loads((tmp_path / payload["saved"]).read_text(encoding="utf-8"))
        assert saved["probe_ver"] == 1
        assert json.loads((tmp_path / "latest.json").read_text())["probe_ver"] == 1
    finally:
        server.shutdown()


def test_server_rejects_invalid_bodies(tmp_path):
    server, base = start_server(tmp_path)
    try:
        # 非 JSON
        status, _ = post(base, "/report", b"not-json")
        assert status == 400
        # JSON 数组
        status, payload = post(base, "/report", b"[1,2]")
        assert status == 400
        assert "object" in payload["error"]
        # 缺字段
        status, payload = post(base, "/report", b'{"generated_at": "x"}')
        assert status == 400
        assert "probe_ver" in payload["error"]
        # 未知路径
        status, _ = post(base, "/other", b"{}")
        assert status == 404
        assert list(tmp_path.iterdir()) == []  # 拒绝的报告不落盘
    finally:
        server.shutdown()
