#!/usr/bin/env python3
"""demo 虚拟设备 shim（stdlib-only）：无 Docker/QEMU 时扮演端侧角色。

与枢建立真实 /ws/v1 WebSocket（hello → device.ready → 收 surface.switch
即 ack → 5s 应用层心跳），使 demo 触发端点（/v1/demo/input）与 viewer
镜像在纯浏览器形态下走完整管线。仅在 SHU_DEMO 本地体验中使用。

用法：python3 scripts/demo_device.py [--url ws://127.0.0.1:8000/ws/v1]
                                    [--device-id demo-browser] [--boot-id B1]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import struct
import time


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:8000/ws/v1")
    parser.add_argument("--device-id", default=os.environ.get("DEMO_DEVICE_ID", "demo-browser"))
    parser.add_argument("--boot-id", default=os.environ.get("DEMO_BOOT_ID", "demo-boot-1"))
    return parser.parse_args()


class WsClient:
    """极简 WebSocket 客户端：文本帧 + 控制帧，够 demo shim 使用。"""

    def __init__(self, host: str, port: int, path: str) -> None:
        self.sock = socket.create_connection((host, port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("handshake closed")
            response += chunk
        header, _, self.buf = response.partition(b"\r\n\r\n")
        status = header.split(b"\r\n")[0].decode(errors="replace")
        if "101" not in status:
            raise OSError(f"handshake failed: {status}")

    def _recv(self, n: int) -> bytes:
        data = self.sock.recv(n)
        if not data:
            raise OSError("connection closed")
        return data

    def send_json(self, obj: dict) -> None:
        payload = json.dumps(obj).encode()
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        n = len(payload)
        if n < 126:
            header = struct.pack("!BB", 0x81, 0x80 | n)
        elif n < 65536:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
        self.sock.sendall(header + mask + masked)

    def send_pong(self, payload: bytes) -> None:
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + mask + masked)

    def recv_json(self, timeout: float = 6.0) -> dict:
        self.sock.settimeout(timeout)
        while True:
            while len(self.buf) < 2:
                self.buf += self._recv(4096)
            opcode = self.buf[0] & 0x0F
            n = self.buf[1] & 0x7F
            idx = 2
            if n == 126:
                while len(self.buf) < idx + 2:
                    self.buf += self._recv(4096)
                n = struct.unpack("!H", self.buf[idx:idx + 2])[0]
                idx += 2
            elif n == 127:
                while len(self.buf) < idx + 8:
                    self.buf += self._recv(4096)
                n = struct.unpack("!Q", self.buf[idx:idx + 8])[0]
                idx += 8
            while len(self.buf) < idx + n:
                self.buf += self._recv(4096)
            payload, self.buf = self.buf[idx:idx + n], self.buf[idx + n:]
            if opcode == 9:  # 服务端协议层 PING → PONG
                self.send_pong(payload)
                continue
            if opcode == 10:  # PONG
                continue
            if opcode == 8:  # CLOSE
                raise OSError(f"server close: {payload[:64]!r}")
            return json.loads(payload.decode())


def run_once(url: str, device_id: str, boot_id: str) -> None:
    rest = url.split("://", 1)[1]
    host, _, port_path = rest.partition(":")
    port_s, _, path = port_path.partition("/")
    client = WsClient(host, int(port_s or 80), "/" + path)
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] connected; hello {device_id}/{boot_id}", flush=True)
    client.send_json({
        "type": "device.hello",
        "device_id": device_id,
        "boot_id": boot_id,
        "role": "control",
        "surfaces": ["main"],
        # 能力协商（§12.5）：虚拟设备与真机壳页同能力集（制品页镜像渲染
        # 与 SDK 直渲链路均可用）。
        "capabilities": ["touch", "page.view", "page.a2ui", "webgl"],
    })
    ping_seq = 0
    last_ping = time.monotonic()
    while True:
        timeout = max(0.0, 5.0 - (time.monotonic() - last_ping))
        try:
            message = client.recv_json(timeout=timeout if timeout > 0.1 else 0.2)
        except socket.timeout:
            message = None
        now = time.monotonic()
        if now - last_ping >= 5.0:
            ping_seq += 1
            client.send_json({"type": "ping", "seq": ping_seq})
            last_ping = now
        if message is None:
            continue
        kind = message.get("type")
        if kind == "device.ready":
            print(f"[{stamp}] device.ready", flush=True)
        elif kind == "surface.switch":
            client.send_json({
                "type": "surface.ack",
                "surface_id": message["surface_id"],
                "view_rev": message["view_rev"],
            })
            rev = message["view_rev"]
            ui = message.get("ui") or {}
            page = next((
                c["component"].get("src") for c in ui.get("components", [])
                if isinstance(c, dict) and c.get("component", {}).get("type") == "PageView"
            ), None)
            detail = f" (PageView {page})" if page else ""
            stamp = time.strftime("%H:%M:%S")
            print(f"[{stamp}] ack view_rev={rev}{detail}", flush=True)


def main() -> None:
    args = parse_args()
    delay = 1.0
    while True:
        try:
            run_once(args.url, args.device_id, args.boot_id)
        except KeyboardInterrupt:
            raise
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            stamp = time.strftime("%H:%M:%S")
            print(f"[{stamp}] reconnect in {delay:.0f}s ({type(exc).__name__}: {exc})",
                  flush=True)
        time.sleep(delay)
        delay = min(delay * 2, 15.0)
        # 连接成功后 run_once 正常返回不会发生（死循环）；异常才到这里。


if __name__ == "__main__":
    main()
