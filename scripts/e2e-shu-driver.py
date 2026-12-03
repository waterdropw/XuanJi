#!/usr/bin/env python3
"""璇玑枢全链路 e2e 容器内驱动（scripts/e2e-shu.sh 从宿主调起）。

网络拓扑：guest(QEMU slirp) → 10.0.2.2:8000 → 容器内 TCP 中继 →
host.docker.internal:8000 → 宿主璇玑枢。中继是唯一跨边界依赖，
驱动自身的 HTTP 探测/管理调用也走同一条中继。

启动与发现走镜像内原生链路（session-surface-protocol §12.1）：
  S45xuanji-bootstrap（等网/持久身份/loopback httpd）
  → xuanji-discovery（shu.conf 静态回退：QEMU slirp 无多播）
  → 写 /tmp/xuanji-url（http://127.0.0.1:8088/?ws=...）
  → 重启 S50cog → Cog 加载入口 URL → device.hello → device.ready

验证项（stdout 打 === [n/5] === 进度标记）：
  1. 原生 bootstrap 断言（持久身份/httpd :8088/入口 URL 下发）+ hello 注册
  2. 云端 present 下发 → 端侧渲染（QMP screendump 像素变化）
  3. 触控注入 → input.event → Agent → surface.switch 渲染
  4. 离线 present → Cog 重启 → 重连重放渲染（boot_id/device_id 不变）
  5. 空闲灭屏（SHU_IDLE_SECONDS 到期 → surface.blank → 回本地兜底画面）
"""
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request

HOST_TARGET = os.environ.get("SHU_HOST_TARGET", "host.docker.internal:8000")
SERIAL_SOCK = "/tmp/xj-shu-serial.sock"
QMP_SOCK = "/tmp/xj-shu-qmp.sock"
IMAGES = "/output/images"
SHOTS = "/work/e2e-shu-shots"
IDLE_SECONDS = int(os.environ.get("SHU_IDLE_SECONDS", "90"))
RESTART_CHECKS = int(os.environ.get("SHU_RESTART_CHECKS", "0"))

PASS, FAIL = 0, 0


def ok(msg):
    global PASS
    PASS += 1
    print(f"  [PASS] {msg}", flush=True)


def fail(msg):
    global FAIL
    FAIL += 1
    print(f"  [FAIL] {msg}", flush=True)


def step(n, title):
    print(f"=== [{n}/5] {title} ===", flush=True)


def http(method, path, body=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:8000{path}", data=data, method=method,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


# -- TCP 中继：127.0.0.1:8000 → 宿主璇玑枢 ------------------------------------

def _pump(src, dst):
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def relay_loop(listen_port=8000, target=None):
    host, port = (target or HOST_TARGET).rsplit(":", 1)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", listen_port))
    srv.listen(64)
    while True:
        conn, _ = srv.accept()
        try:
            remote = socket.create_connection((host, int(port)), timeout=10)
        except OSError as exc:
            print(f"relay:{listen_port} 回连宿主失败 {exc}", flush=True)
            conn.close()
            continue
        threading.Thread(target=_pump, args=(conn, remote), daemon=True).start()
        threading.Thread(target=_pump, args=(remote, conn), daemon=True).start()


# -- QEMU / 串口 / QMP --------------------------------------------------------

def qemu_start():
    return subprocess.Popen(
        ["qemu-system-aarch64",
         "-machine", "virt", "-cpu", "cortex-a57", "-smp", "4", "-m", "1024",
         "-device", "virtio-gpu-pci", "-device", "virtio-tablet-pci",
         # -display none 下 input-send-event 会静默丢弃（QEMU 6.2，e2e-m2 实测）：
         # 叠加 VNC console 提供可绑定/可截屏的图形 console，无需客户端连接
         "-display", "none", "-vnc", ":0",
         "-serial", f"unix:{SERIAL_SOCK},server,nowait",
         "-qmp", f"unix:{QMP_SOCK},server,nowait",
         "-kernel", f"{IMAGES}/Image",
         "-append", "root=/dev/vda ro console=ttyAMA0",
         "-drive", f"file={IMAGES}/rootfs.ext2,format=raw,if=virtio",
         "-netdev", "user,id=n0", "-device", "virtio-net-pci,netdev=n0,romfile="],
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


class Serial:
    """串口 unix socket 驱动：常驻后台线程无条件持续排空 socket。

    console（serial unix socket）缓冲写满会阻塞 guest 内一切写 console
    的进程（dev 镜像 Cog 调试日志直写 console 时，等待期无人读串口 →
    渲染进程被自己的日志卡死）。因此排空是本对象的常驻行为（pump 线程），
    调用方任意 sleep 都安全，不存在"记得排一下"的人肉约定。
    expect/run 只消费 pump 累积的 buf，自身不做 recv。
    """

    BUF_KEEP = 1 << 18  # buf 只留尾部 256KB，防长跑下内核日志无限增长

    def __init__(self):
        self.buf = b""
        self._lock = threading.Lock()
        self.dead = False
        for _ in range(30):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(SERIAL_SOCK)
                self.s.settimeout(0.5)
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("串口 socket 连接失败")
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        while True:
            try:
                data = self.s.recv(65536)
            except socket.timeout:
                continue  # 空闲期正常超时；OSError 是其父类，必须先拦
            except OSError:
                return
            if not data:
                self.dead = True  # QEMU 已退出
                return
            with self._lock:
                self.buf += data
                if len(self.buf) > self.BUF_KEEP:
                    self.buf = self.buf[-self.BUF_KEEP:]

    def _scan(self):
        with self._lock:
            return self.buf

    def _consume(self):
        with self._lock:
            self.buf = b""

    def send(self, text):
        self.s.sendall((text + "\n").encode())

    def expect(self, pattern, timeout=300):
        end = time.time() + timeout
        while time.time() < end:
            raw = self._scan()
            if re.search(pattern, raw.decode("utf-8", "replace")):
                self._consume()
                return True
            time.sleep(0.1)
        tail = raw.decode("utf-8", "replace")[-2000:]
        raise TimeoutError(f"等待 {pattern!r} 超时；串口尾部：\n{tail}")

    def run(self, cmdline, sec=30):
        n = f"x{threading.get_ident() % 10000}"
        self.send(f"{cmdline} > /tmp/drv-out.txt 2>&1")
        self.send(f"echo ==D{n}S==; cat /tmp/drv-out.txt; echo ==D{n}E==")
        pat = re.compile(rf"(?s)(?m)^==D{n}S==\s*\n(.*?)==D{n}E==")
        end = time.time() + sec
        while time.time() < end:
            m = pat.search(self._scan().decode("utf-8", "replace"))
            if m:
                self._consume()
                return m.group(1)
            time.sleep(0.1)
        raise TimeoutError(f"命令超时：{cmdline}")


class Qmp:
    def __init__(self):
        for _ in range(30):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(QMP_SOCK)
                self.s.settimeout(120)
                self.fo = self.s.makefile("rw")
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("QMP socket 连接失败")
        self._drain_greeting()
        self.cmd({"execute": "qmp_capabilities"})

    def _drain_greeting(self):
        while True:
            line = self.fo.readline()
            if not line:
                raise SystemExit("QMP 断开")
            # 问候语只含 "QMP" 字段（无 return/error），必须按它判定，
            # 否则会在 qmp_capabilities 发出前阻塞 readline（死锁，e2e 踩坑）
            if '"QMP"' in line:
                return

    def cmd(self, obj, timeout=120):
        deadline = time.monotonic() + timeout
        self.s.settimeout(timeout)
        self.fo.write(json.dumps(obj) + "\n")
        self.fo.flush()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("QMP 命令超时")
            self.s.settimeout(remaining)
            line = self.fo.readline()
            if not line:
                raise SystemExit("QMP 断开")
            r = json.loads(line)
            if "return" in r or "error" in r:
                return r

    MAX = 0x7FFF

    def inject_tap(self, x, y):
        ax, ay = x * self.MAX // 1024, y * self.MAX // 768
        events = [{"type": "abs", "data": {"axis": "x", "value": ax}},
                  {"type": "abs", "data": {"axis": "y", "value": ay}},
                  {"type": "btn", "data": {"down": True, "button": "left"}},
                  {"type": "btn", "data": {"down": False, "button": "left"}}]
        self.cmd({"execute": "input-send-event",
                  "arguments": {"events": events}})

    def screendump(self, name, timeout=120):
        # QEMU 6.2 writes P6 PPM regardless of the filename extension.
        path = f"{SHOTS}/{name}.ppm"
        r = self.cmd({"execute": "screendump", "arguments": {"filename": path}}, timeout)
        if "error" in r:
            raise RuntimeError(f"screendump 失败：{r}")
        with open(path, "rb") as f:
            raw = f.read()
        match = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", raw)
        if not match:
            raise RuntimeError("截屏不是预期的 8-bit P6 PPM")
        width, height = map(int, match.groups())
        pixels = raw[match.end():]
        if len(pixels) != width * height * 3:
            raise RuntimeError("截屏像素数据不完整")
        samples = [(pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3
                   for i in range(0, len(pixels), 3 * 97)]
        luma = sum(samples) / len(samples)
        # All expected e2e views contain visible, nonuniform content.
        # Black/white startup frames must never pass a hash-change assertion.
        if luma < 8 or luma > 247 or max(samples) - min(samples) < 8:
            raise RuntimeError(f"截屏没有有效内容（亮度={luma:.1f}）")
        return hashlib.md5(raw).hexdigest()


def wait_visible(qmp, name, timeout=60, different_from=None):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            digest = qmp.screendump(name, timeout=deadline - time.monotonic())
            if digest == different_from:
                raise RuntimeError("仍是重启前的画面")
            return digest
        except RuntimeError as exc:
            last = exc
            time.sleep(2)
    raise TimeoutError(f"等待有效画面 {name} 超时：{last}")


def check_restart_ownership(ser, qmp):
    """Hold the old WebProcess alive to expose primary DRM fd inheritance."""
    if RESTART_CHECKS:
        ser.run("mount -t debugfs debugfs /sys/kernel/debug", 15)
    for index in range(RESTART_CHECKS):
        cog = ser.run("pidof cog", 15).strip()
        children = []
        for pid in ser.run("pidof WPEWebProcess", 15).split():
            stat = ser.run(f"cat /proc/{pid}/stat", 15).split()
            if len(stat) > 21 and stat[3] == cog and stat[2] != "Z":
                children.append((pid, stat[21]))
        if len(children) != 1:
            raise RuntimeError(f"预期 Cog {cog} 的一个 WebProcess，实际={children}")
        child, identity = children[0]
        before = wait_visible(qmp, f"restart-{index + 1}-before")
        try:
            ser.run(f"kill -STOP {child}", 15)
            stat = ser.run(f"cat /proc/{child}/stat", 15).split()
            if stat[2] != "T" or stat[21] != identity:
                raise RuntimeError("旧 WebProcess 未成功冻结")
            ser.run("/etc/init.d/S50cog restart", 40)
            http("POST", "/v1/surfaces/main/present", {
                "event_id": f"e2e-restart-{index}", "session_id": "s-e2e",
                "display": "on",
                "ui": {"component": "TextPanel",
                       "props": {"text": f"DRM restart ownership {index + 1}"},
                       "children": []},
            })
            wait_visible(qmp, f"restart-{index + 1}", different_from=before)
            stat = ser.run(f"cat /proc/{child}/stat", 15).split()
            if stat[2] != "T" or stat[21] != identity:
                raise RuntimeError("回归前提失效：旧 WebProcess 已退出或恢复")
            cog = ser.run("pidof cog", 15).strip()
            clients = ser.run("cat /sys/kernel/debug/dri/0/clients", 15)
            if not re.search(rf"(?m)^\s*cog\s+{re.escape(cog)}\s+\d+\s+y\s", clients):
                raise RuntimeError(f"新 Cog 没有 DRM master：{clients}")
            ok(f"restart#{index + 1}：旧 WebProcess 冻结，新 Cog 获得 master 并渲染新画面")
        finally:
            ser.run(f"kill -CONT {child}", 15)


def wait_health(what, predicate, timeout):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = http("GET", "/health")
            if predicate(last):
                return last
        except OSError as exc:
            last = str(exc)
        time.sleep(2)
    raise TimeoutError(f"等待 {what} 超时；最后状态：{last}")


def wait_native_entry(ser):
    """断言原生 bootstrap 链路产物（session-surface-protocol §12.1）。

    轮询等待发现循环写出入口 URL（S45 后台 spawn，时序与 shell 提示符
    无关），并校验持久身份、boot_id、loopback httpd 与 URL 内容：
    file:// 兜底页仍会先跑（v1 协议、连不上即重试），URL 写出后
    发现循环重启 Cog 切到 http 入口——因此此处只认非空 URL。
    返回 (device_id, boot_id, url)。
    """
    # 注意：run() 追加的重定向只绑定最后一条简单命令，读取命令必须保持
    # 纯命令（不能以 '; true' 收尾），否则输出直接落串口、抓不到（历史坑）
    dev = ser.run("cat /run/xuanji/device_id", 15).strip()
    boot = ser.run("cat /run/xuanji/boot_id", 15).strip()
    if not dev or not boot:
        raise SystemExit(f"FAIL：S45 身份缺失 device={dev!r} boot={boot!r}")

    url = ""
    for _ in range(30):  # 发现循环首轮即解析（shu.conf 静态回退），≤60s
        url = ser.run("cat /tmp/xuanji-url", 15).strip()
        if url.startswith("http://127.0.0.1:8088/?ws="):
            break
        time.sleep(2)
    if not url.startswith("http://127.0.0.1:8088/?ws="):
        raise SystemExit(f"FAIL：发现循环未下发入口 URL，实际 {url!r}")
    m = re.search(r"device=([^&]*)&boot=([^&\s]*)", url)
    if not m or m.group(1) != dev or m.group(2) != boot:
        raise SystemExit(f"FAIL：URL 身份参数与 S45 不符 url={url!r} dev={dev!r} boot={boot!r}")

    persistent = ser.run("cat /data/identity/device_id", 15).strip()
    if persistent.startswith("cat:"):
        print("  [WARN] /data 未挂载，设备身份退回 tmpfs（仅限开发镜像）", flush=True)
    elif persistent != dev:
        raise SystemExit(f"FAIL：/data/identity/device_id={persistent!r} 与 /run 不一致 {dev!r}")

    # grep 判定而非 head 取前缀：串口 console 上 Cog 的异步调试日志会
    # 混进命令输出（G_MESSAGES_DEBUG 直写 console），按前缀比较会误判
    probe = ser.run(
        "wget -q -O- http://127.0.0.1:8088/ | "
        "grep -m1 '<!DOCTYPE html>' | head -c 15", 20).strip()
    if probe != "<!DOCTYPE html>":
        raise SystemExit(f"FAIL：loopback httpd 壳页面不可达，实际 {probe!r}")
    return dev, boot, url


def dump_device_state(ser):
    """注册超时时转储端侧现场（降级标记/Cog 实况/连接表）。"""
    for label, cmd in (
        ("降级标记", "ls /run/cog.degraded 2>&1"),
        ("cog 进程数", "pidof cog | wc -w"),
        ("cog cmdline", "for p in $(pidof cog); do "
         "cat /proc/$p/cmdline | tr '\\0' ' '; echo; done"),
        ("TCP 连接", "netstat -tn 2>/dev/null | head -8"),
    ):
        try:
            print(f"  [{label}] {ser.run(cmd, 10)[:300]}".rstrip(), flush=True)
        except TimeoutError as exc:
            print(f"  [{label}] 串口超时：{exc}"[:200], flush=True)


def main():
    os.makedirs(SHOTS, exist_ok=True)
    subprocess.run(["pkill", "-f", "qemu-system-aarch64"], capture_output=True)
    time.sleep(1)

    threading.Thread(target=relay_loop, args=(8000,), daemon=True).start()
    step(0, "宿主璇玑枢经中继可达")
    health = wait_health("宿主璇玑枢 /health", lambda h: h.get("status") == "ok", 30)
    ok(f"/health ok（devices={health.get('devices')}）")

    print(">>> 启动 QEMU（TCG 引导较慢，串口 shell 上限 300s）...", flush=True)
    qemu = qemu_start()
    ser = Serial()
    ser.expect(r"(?m)^# ", timeout=300)
    ser.send("echo DRV-SHELL-READY")
    ser.expect(r"DRV-SHELL-READY", timeout=30)
    ser.send("stty columns 500")
    ser.run("true", 10)

    # 原生链路：S45 已在镜像内完成等网/身份/httpd，发现循环（shu.conf
    # 静态回退 10.0.2.2:8000 → 中继 → 宿主璇玑枢）应已下发入口 URL 并
    # 重启 Cog——这里只断言产物，不再手工注入 URL/重启 Cog
    device_id, boot_id, url = wait_native_entry(ser)
    t_boot = time.time()
    ok(f"S45 bootstrap：device={device_id[:8]}… boot={boot_id[:12]}…")
    ok(f"发现循环已下发入口 URL：{url}")
    print(">>> 等待原生链路 device.hello 注册（上限 360s；TCG 下 WPE 初始化+页面加载较慢）...",
          flush=True)
    registered = None
    while time.time() - t_boot < 360:
        time.sleep(20)
        try:
            h = http("GET", "/health")
        except OSError as exc:
            print(f"  [wait t+{int(time.time()-t_boot)}s] health 探测失败 {exc}",
                  flush=True)
            continue
        print(f"  [wait t+{int(time.time()-t_boot)}s] devices={h.get('devices')}",
              flush=True)
        if h.get("devices", 0) >= 1:
            registered = h
            break
    if registered is None:
        print(">>> 注册超时，端侧现场转储：", flush=True)
        dump_device_state(ser)
        raise SystemExit("FAIL：注册超时（现场见上方转储）")
    step(1, "原生 bootstrap → device.hello → device.ready 注册闭环")
    ok(f"面板 {device_id[:8]}… 已注册（devices>=1，身份来自持久 device_id）")

    qmp = Qmp()
    check_restart_ownership(ser, qmp)
    base = wait_visible(qmp, "1-idle")
    ok(f"基线截屏（md5={base[:8]}）")

    # [2] 云端 present → 端侧渲染
    step(2, "云端 present → 端侧渲染（全量快照下发通路）")
    reply = http("POST", "/v1/surfaces/main/present", {
        "event_id": "e2e-present-1", "session_id": "s-e2e",
        "display": "on",
        "ui": {"component": "TextPanel",
               "props": {"text": "璇玑枢云端下发验证"}, "children": []},
    })
    ok(f"present 返回 view_rev={reply['view_rev']}")
    time.sleep(5)
    after_present = wait_visible(qmp, "2-present", different_from=base)
    (ok if after_present != base else fail)("端侧画面已变化（云端下发渲染上屏）")
    if after_present == base:
        raise SystemExit("FAIL：present 后画面无变化")

    # [3] 触控 → input.event → Agent → surface.switch
    step(3, "触控注入 → input.event → Agent 决策 → surface.switch 渲染")
    for y in (300, 400, 500):
        for x in (200, 350, 500, 650, 800):
            qmp.inject_tap(x, y)
            time.sleep(0.25)
    print(">>> 等待触控输入经 Agent 闭环回显（≤ 30s）...", flush=True)
    time.sleep(20)
    after_touch = wait_visible(qmp, "3-touch", different_from=after_present)
    (ok if after_touch != after_present else fail)("触控回显画面已变化（Agent 回复上屏）")
    if after_touch == after_present:
        raise SystemExit("FAIL：触控后画面无变化（input.event → Agent → switch 不通）")

    # [4] 离线 present → Cog 重启 → hello 快照重放
    # 注：devices 表行不随连接断开删除（count_devices 含历史设备），
    # 离线/重连以固定间隔等待 + 截屏差异判定
    step(4, "离线 present → Cog 重启 → 重连后全量快照重放（boot_id 不变）")
    ser.run("/etc/init.d/S50cog stop", 20)
    time.sleep(5)
    ok("设备已离线（Cog 停止，WebSocket 已断）")
    reply = http("POST", "/v1/surfaces/main/present", {
        "event_id": "e2e-present-offline", "session_id": "s-e2e",
        "display": "on",
        "ui": {"component": "TextPanel",
               "props": {"text": "离线快照重连重放"}, "children": []},
    })
    ok(f"离线 present 落库 view_rev={reply['view_rev']}（无连接零下发）")
    ser.run("/etc/init.d/S50cog start", 20)
    boot_after = ser.run("cat /run/xuanji/boot_id", 15).strip()
    dev_after = ser.run("cat /run/xuanji/device_id", 15).strip()
    if boot_after != boot_id or dev_after != device_id:
        raise SystemExit(
            f"FAIL：Cog 重启后身份漂移 boot {boot_id!r}->{boot_after!r} "
            f"dev {device_id!r}->{dev_after!r}")
    ok("Cog 重启后 boot_id/device_id 不变（boot 级身份稳定）")
    print(">>> 等待重连 + 快照重放渲染（≤ 60s）...", flush=True)
    time.sleep(60)
    after_replay = wait_visible(qmp, "4-replay", different_from=after_touch)
    (ok if after_replay != after_touch else fail)("重连后快照重放渲染上屏")
    if after_replay == after_touch:
        raise SystemExit("FAIL：重连后未渲染重放快照")

    # [5] 空闲灭屏（SHU_IDLE_SECONDS 到期 → surface.blank）
    step(5, f"空闲 {IDLE_SECONDS}s → surface.blank → 回本地兜底画面")
    print(f">>> 等待空闲灭屏（≤ {IDLE_SECONDS + 60}s，期间不得有任何输入）...",
          flush=True)
    deadline = time.time() + IDLE_SECONDS + 60
    after_blank = after_replay
    while time.time() < deadline:
        time.sleep(10)
        after_blank = wait_visible(qmp, "5-blank", timeout=20)
        if after_blank != after_replay:
            break
    (ok if after_blank != after_replay else fail)("空闲灭屏画面变化（面板层已移除）")
    if after_blank == after_replay:
        raise SystemExit("FAIL：空闲超时未灭屏")

    print(flush=True)
    print(f"======== 容器内驱动：{PASS} PASS / {FAIL} FAIL ========", flush=True)
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"!! FAIL：{type(exc).__name__}: {exc}", flush=True)
        raise SystemExit(1)
