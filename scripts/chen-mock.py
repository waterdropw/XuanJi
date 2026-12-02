#!/usr/bin/env python3
# 璇玑宸 mock（M2：端边云最小闭环）——云端服务璇玑宸的最小模拟。
#
# 职责（docs/roadmap.md M2）：
#   * WebSocket 长连（/ws）：状态快照下发、op 确认（乐观 UI 闭环）、
#     cmd 云端指令下发（push→cmd-ack 测"指令下发 <200ms"）
#   * HTTP 健康探针（/health）：脚本/QEMU 冒烟探活用
#
# 设计纪律：Python 标准库零依赖（RFC 6455 基本帧：文本帧、掩码、close/ping/pong），
# 不引入任何 pip 包——云端服务形态未定（语言/框架待拍板），mock 只承诺协议，
# 不承诺实现栈。协议定义见 docs/ui-protocol.md。
#
# 用法：
#   python3 scripts/chen-mock.py               # 监听 0.0.0.0:8080
#   PORT=8080 python3 scripts/chen-mock.py
#
# 端侧接法：QEMU slirp 用户态网络里 guest 经网关 10.0.2.2 直达宿主机，
# 壳页面默认连接 ws://10.0.2.2:8080/ws（可用 ?ws= 参数覆盖，见壳页面 JS）。

import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CMD_INTERVAL_S = 20  # 云端下发指令的演示周期

# ── 平台状态（单一真源；端侧只是它的投影）──────────────────────────────
# 七政：日、月 + 五星。端侧壳页面渲染为七个星位，点击翻转 = 乐观 UI 闭环。
STATE = {"qizheng": {
    "sun": True, "moon": True,
    "mars": True, "mercury": False, "jupiter": True,
    "venus": False, "saturn": True,
}}
STATE_LOCK = threading.Lock()
CLIENTS = set()          # {(conn, addr)}，发送经各自 socket，读端各自线程
CLIENTS_LOCK = threading.Lock()
START = time.time()
CMD_SEQ = 0
CMD_SEQ_LOCK = threading.Lock()

NAMES = {"sun": "日", "moon": "月", "mars": "火", "mercury": "水",
         "jupiter": "木", "venus": "金", "saturn": "土"}


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def snapshot():
    with STATE_LOCK:
        return json.loads(json.dumps(STATE))


def broadcast(msg, exclude=None):
    """向所有在线客户端推送一条文本帧；发送失败的连接顺带摘除。"""
    data = json.dumps(msg, ensure_ascii=False).encode()
    dead = []
    with CLIENTS_LOCK:
        targets = [c for c in CLIENTS if c is not exclude]
    for conn in targets:
        try:
            send_frame(conn, 0x1, data)
        except OSError:
            dead.append(conn)
    for conn in dead:
        drop(conn)


def drop(conn):
    with CLIENTS_LOCK:
        CLIENTS.discard(conn)
    try:
        conn.close()
    except OSError:
        pass
    log(f"连接断开（在线 {len(CLIENTS)}）")


# ── WebSocket 基本帧（RFC 6455 文本帧子集）─────────────────────────────
def send_frame(conn, opcode, payload):
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    conn.sendall(head + payload)


def recv_exact(rfile, n):
    data = rfile.read(n)
    if data is None or len(data) < n:
        raise ConnectionError("对端关闭")
    return data


def read_frame(rfile):
    """返回 (opcode, payload)。客户端帧必带掩码（RFC 6455 §5.3）。"""
    b1, b2 = recv_exact(rfile, 2)
    opcode = b1 & 0x0F
    masked = b2 & 0x80
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", recv_exact(rfile, 2))
    elif length == 127:
        (length,) = struct.unpack("!Q", recv_exact(rfile, 8))
    if length > 1 << 20:
        raise ConnectionError("帧过大")
    mask = recv_exact(rfile, 4) if masked else b"\x00\x00\x00\x00"
    payload = recv_exact(rfile, length) if length else b""
    if masked:
        payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
    return opcode, payload


def handshake(handler):
    """完成 101 升级握手；成功返回 True。"""
    key = handler.headers.get("Sec-WebSocket-Key")
    if not key or "websocket" not in (handler.headers.get("Upgrade") or "").lower():
        return False
    accept = base64.b64encode(
        hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
    handler.connection.sendall(
        ("HTTP/1.1 101 Switching Protocols\r\n"
         "Upgrade: websocket\r\n"
         "Connection: Upgrade\r\n"
         f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
    return True


# ── 协议处理（docs/ui-protocol.md v0.1）───────────────────────────────
def handle_message(handler, conn, addr, raw):
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return
    t = msg.get("type")
    if t == "hello":
        log(f"设备接入 {addr[0]}：device={msg.get('device')} "
            f"viewport={msg.get('viewport')} ua={msg.get('ua', '')[:60]}")
        # 仅回给请求方：建连时已推过 welcome，hello 相当于端侧请求状态重同步
        send_frame(conn, 0x1, json.dumps(
            {"type": "welcome", "ver": 1, "state": snapshot(),
             "ts": time.time()}, ensure_ascii=False).encode())
    elif t == "op":
        # 乐观 UI 闭环：端侧已先行翻转，这里落库 + 回执 + 广播最终态
        key, value = msg.get("key"), msg.get("value")
        applied = False
        with STATE_LOCK:
            if key in STATE["qizheng"]:
                STATE["qizheng"][key] = bool(value)
                applied = True
        now_ms = int(time.time() * 1000)
        broadcast({"type": "ack", "id": msg.get("id"), "ok": applied,
                   "t": msg.get("t"), "svr": now_ms}, exclude=None)
        if applied:
            broadcast({"type": "push",
                       "patch": {"qizheng": {key: bool(value)}},
                       "state": snapshot(), "ts": time.time()})
        # 端侧 t 与服务器分属不同时钟域（guest/宿主未同步，偏差实测可达数百
        # ms），跨钟差值无 RTT 意义——RTT 一律由发起方同钟测量（ui-protocol
        # 传输章「RTT 测量时钟域规范」）；cmd-ack 的 t 为本端时钟回显，同钟可用
        log(f"op 落库：{NAMES.get(key, key)} → {value}")
    elif t == "ping":
        # 单播：只回给发起方。广播会让多端场景下其它设备的 pong 污染本端 RTT 测量
        send_frame(conn, 0x1, json.dumps(
            {"type": "pong", "id": msg.get("id"), "t": msg.get("t")}).encode())
    elif t == "cmd-ack":
        now_ms = int(time.time() * 1000)
        rtt = now_ms - (msg.get("t") or now_ms)
        log(f"cmd#{msg.get('seq')} 端侧回执：下发→确认 {rtt}ms"
            f"（验收线 <200ms）")
    elif t == "dbg":
        log(f"[DBG] {msg.get('ev')} {msg.get('extra', '')}")


def serve_ws(handler, addr):
    conn = handler.connection
    with CLIENTS_LOCK:
        CLIENTS.add(conn)
    log(f"WebSocket 建连 {addr[0]}（在线 {len(CLIENTS)}）")
    # welcome 只推给新连接者（协议：“建连即推”）；已有连接状态未变，无需重同步
    send_frame(conn, 0x1, json.dumps(
        {"type": "welcome", "ver": 1, "state": snapshot(), "ts": time.time()},
        ensure_ascii=False).encode())
    try:
        while True:
            opcode, payload = read_frame(handler.rfile)
            if opcode == 0x8:            # close
                break
            if opcode == 0x9:            # ping → pong（RFC 6455 控制帧）
                send_frame(conn, 0xA, payload)
                continue
            if opcode == 0xA:            # pong
                continue
            if opcode == 0x1:
                handle_message(handler, conn, addr, payload)
            # 0x2 二进制 / 0x0 分片继续帧：协议不使用，忽略
    except (ConnectionError, OSError, ValueError):
        pass
    finally:
        drop(conn)


# ── 云端指令下发演示线程 ────────────────────────────────────────────────
def cmd_loop():
    global CMD_SEQ
    themes = ["dim", "bright"]
    i = 0
    while True:
        time.sleep(CMD_INTERVAL_S)
        with CLIENTS_LOCK:
            online = len(CLIENTS)
        if not online:
            continue
        with CMD_SEQ_LOCK:
            CMD_SEQ += 1
            seq = CMD_SEQ
        theme = themes[i % len(themes)]
        i += 1
        t = int(time.time() * 1000)
        broadcast({"type": "cmd", "seq": seq, "kind": "theme",
                   "value": theme, "t": t})
        log(f"cmd#{seq} 下发：theme={theme}（等待端侧回执）")


# ── HTTP 入口 ──────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass  # 静默默认访问日志（关键事件已自行 log）

    def do_GET(self):
        if self.path == "/ws":
            if not handshake(self):
                self.send_error(400, "websocket upgrade required")
                return
            self.close_connection = True
            serve_ws(self, self.client_address)
        elif self.path == "/health":
            with CLIENTS_LOCK:
                n = len(CLIENTS)
            body = json.dumps({
                "ok": True, "service": "xuanji-chen-mock",
                "clients": n, "uptime_s": round(time.time() - START, 1),
                "state": snapshot(),
            }, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)


def main():
    threading.Thread(target=cmd_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    log(f"璇玑宸 mock 监听 0.0.0.0:{PORT} —— ws://10.0.2.2:{PORT}/ws（QEMU guest 视角）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("退出")


if __name__ == "__main__":
    main()
