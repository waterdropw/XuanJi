#!/bin/bash
# 璇玑OS：A/B 分区布局 + RAUC OTA 演练（M3 前置，docs/roadmap.md "镜像分区布局已定稿"）
#
# 全自动演练（QEMU aarch64 + uboot pflash 启动 + env 持久化 + 串口 socket 注入命令）：
#   1. slot A 首启验证（cmdline root=PARTUUID=A、data 分区挂载、fw env 通路）
#   2. 宿主生成 plain bundle → HTTP 下发 → guest rauc install → 切换 env
#   3. 重启进入 slot B（cmdline PARTUUID=B）→ rauc mark-good 固化
#   4. 掉电回滚演练：BOOT_B_LEFT=1 模拟未确认升级 → 强杀 QEMU（断电）
#      → 重启后 uboot LEFT 归零语义自动回 slot A
#
# 前置：make build 已产出 xuanji-ab.img / u-boot-pflash.img / uboot-env.img
# 用法（容器内）：./scripts/rauc-drill.sh /output/images
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
IMAGES="${1:-$REPO/buildroot/output/images}"

for f in "$IMAGES/xuanji-ab.img" "$IMAGES/u-boot-pflash.img" \
         "$IMAGES/uboot-env.img"; do
    [ -f "$f" ] || { echo "缺少产物 ${f}（先运行 make build）" >&2; exit 1; }
done

# 清理残留 QEMU（上次异常中断可能占用串口 socket，导致新实例启动失败无输出）
pkill -f "qemu-system-aarch6[4]" 2>/dev/null; sleep 1

# 演练从全零 env 开始（env 初始化在阶段 1 内由 guest fw_setenv 完成）——
# 不能用 mkenvimage 预写部分变量：uboot env 是全量替换语义，flash env
# 一旦有效会完全覆盖 default env（含 bootcmd/bootdelay），预写不完整的
# env 会导致 autoboot 无事可做卡在 => 提示符（历史坑）。guest 内首次
# fw_setenv 在 Bad CRC 时以 uboot default env 为基底写回，env 完整。
# env 约定（RAUC 1.15 U-Boot 后端，src/bootloaders/uboot.c）：
#   BOOT_ORDER = bootname 列表（"A B"→安装后 "B A"，首项 primary）
#   BOOT_A_LEFT/BOOT_B_LEFT = 十六进制启动尝试计数（安装/mark-good 后 3）
#   没有 BOOT_ATTEMPT——那是自造变量名，RAUC 根本不写（历史坑）
# 注意必须真清零（truncate 对已达尺寸的文件是无操作，不擦内容——残留的
# 上轮 generic env 会 CRC 有效被 uboot 加载，走 bootp 卡死，历史坑）
dd if=/dev/zero of="$IMAGES/uboot-env.img" bs=1M count=64 status=none

# bundle：重新生成当前构建的 rootfs 更新包
"$REPO/scripts/make-rauc-bundle.sh" "$IMAGES" "2026.12.01-drill1" || exit 1

python3 - "$REPO" "$IMAGES" <<'PYEOF'
import re, socket, subprocess, sys, time

IMAGES = sys.argv[2]
SERIAL_SOCK = "/tmp/xj-drill-serial.sock"
HTTP_PORT = 8422
PARTUUID_A = "3a7c1e44-9b2f-4d18-8e5a-c6f1d2b3a4e5"
PARTUUID_B = "5d9e2f66-1c4a-4b3d-9e7f-a8b5c6d7e8f9"

PASS, FAIL = 0, 0
def ok(msg):   global PASS; PASS += 1; print(f"  [PASS] {msg}")
def fail(msg): global FAIL; FAIL += 1; print(f"  [FAIL] {msg}")

class Serial:
    _n = 0
    def __init__(self):
        self.buf = b""
        for _ in range(30):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(SERIAL_SOCK); self.s.settimeout(0.5)
                return
            except OSError:
                time.sleep(1)
        raise RuntimeError("串口 socket 连接失败")

    def send(self, text):
        self.s.sendall((text + "\n").encode())

    def expect(self, pattern, timeout=120, dump_on_timeout=True, echo_ctx=False):
        end = time.time() + timeout
        while time.time() < end:
            try:
                data = self.s.recv(65536)
                if data: self.buf += data
            except socket.timeout:
                pass
            m = re.search(pattern, self.buf.decode("utf-8", "replace"))
            if m:
                if echo_ctx:
                    text = self.buf.decode("utf-8", "replace")
                    print(f"\n[expect 命中 {pattern!r}] 上下文：…{text[max(0, m.start()-120):m.start()]}<<HERE>>{text[m.start():m.end()+80]}…")
                self.buf = b""
                return m
        if dump_on_timeout:
            tail = self.buf.decode("utf-8", "replace")[-2500:]
            print(f"\n!! 串口尾部（等待 {pattern!r} 超时）:\n{tail}")
        raise TimeoutError(f"等待 {pattern!r} 超时")

    def login(self):
        # QEMU 调试镜像串口直出 root shell（post-build 改了 inittab，无 login）
        # busybox ash（respawn）提示符为 "# "；日志行可能接在提示符后同行
        self.expect(r"(?m)^# ", timeout=300)
        self.send("echo DRILL-SHELL-READY")
        self.expect(r"DRILL-SHELL-READY", timeout=30)
        self.send("PS1='DRILL# '")
        self.expect(r"DRILL# ", timeout=30)
        # 拓宽终端宽度：防止长命令回显在 80 列折行，导致 marker 被折到行首误匹配
        self.send("stty columns 500")
        # 演练不需要浏览器：停掉 Cog（串口日志双保险——marker 提取本身已
        # 对噪声免疫，见 qemu-aarch64/post-build.sh 注释）
        self.send("/etc/init.d/S50cog stop > /dev/null 2>&1")
        time.sleep(2)

    def run(self, cmdline, sec=30):
        """执行命令，单次 expect 抓取 marker 间的完整输出（免疫日志噪声与回显）。
        命令与 marker 分两条发送：命令本身很长（会折行），marker 行短（不折行）"""
        Serial._n += 1
        n = Serial._n
        self.send(f"{cmdline} > /tmp/drill-out.txt 2>&1")
        self.send(f"echo ==D{n}S==; cat /tmp/drill-out.txt; echo ==D{n}E==")
        # 注意结尾不能要求 \n：命令无输出时 ==D1S==\n==D1E== 只有一个换行，
        # 已被开头的 \s*\n 消耗（历史坑：空输出导致 expect 永远超时）
        m = self.expect(rf"(?s)(?m)^==D{n}S==\s*\n(.*?)==D{n}E==", sec, dump_on_timeout=True)
        return m.group(1)

def qemu_start():
    return subprocess.Popen(
        ["qemu-system-aarch64",
         "-machine", "virt", "-cpu", "cortex-a57", "-smp", "4", "-m", "1024",
         "-device", "virtio-gpu-pci", "-device", "virtio-tablet-pci",
         "-display", "none",
         "-serial", f"unix:{SERIAL_SOCK},server,nowait",
         "-drive", f"if=pflash,format=raw,file={IMAGES}/u-boot-pflash.img",
         "-drive", f"file={IMAGES}/xuanji-ab.img,format=raw,if=virtio",
         "-drive", f"if=pflash,format=raw,file={IMAGES}/uboot-env.img",
          "-netdev", f"user,id=n0,hostfwd=tcp::{HTTP_PORT + 1}-:{HTTP_PORT + 1}",
         "-device", "virtio-net-pci,netdev=n0,romfile=",
         # 9p 直挂宿主镜像目录：bundle 1.6G 超 /tmp tmpfs 容量，免下载直接安装
         "-virtfs", f"local,path={IMAGES},mount_tag=hostout,security_model=none,id=h0"],
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

def main():
    http = subprocess.Popen(
        ["python3", "-m", "http.server", str(HTTP_PORT), "--bind", "127.0.0.1"],
        cwd=IMAGES, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # ---------------- 阶段 1：slot A 首启 ----------------
        print("=== [1] slot A 首启验证 ===")
        qemu = qemu_start()
        ser = Serial()
        ser.login()
        out = ser.run("cat /proc/cmdline", 20)
        m = re.search(r"root=PARTUUID=([0-9a-fA-F-]+)", out)
        slot = m.group(1) if m else ""
        (ok if slot == PARTUUID_A else fail)(f"slot A cmdline root=PARTUUID={slot[:8]}…")
        out = ser.run("mount | grep /data", 15)
        (ok if "/data" in out and "ext4" in out else fail)(f"data 分区挂载：{out.strip()[:60]}")
        # env 已由 uboot bootcmd 的 envinit 哨兵在首启时写入（全零 env →
        # Bad CRC 加载 default env → envinit 固化 BOOT_ORDER/LEFT 并 saveenv）
        out = ser.run("fw_printenv BOOT_ORDER BOOT_A_LEFT BOOT_B_LEFT", 15)
        good = "BOOT_ORDER=A B" in out and "BOOT_A_LEFT" in out and "BOOT_B_LEFT" in out
        (ok if good else fail)(f"RAUC env 约定变量已初始化：{out.strip()[:60]}")

        # ---------------- 阶段 2：bundle 安装 ----------------
        print("=== [2] RAUC bundle 安装（slot A → slot B）===")
        out = ser.run("mkdir -p /mnt/host && mount -t 9p -o trans=virtio hostout /mnt/host && ls /mnt/host/update.raucb", 30)
        (ok if "update.raucb" in out else fail)(f"9p 挂载宿主镜像目录：{out.strip()[:50]}")
        print("  （rauc install 写 slot B，约 1-3 分钟…）")
        # bundle 须拷到本地：RAUC 挂载 bundle squashfs 需要 loop 设备，
        # 9p 上的文件不能 loop mount（历史坑 "unable to find mounted
        # device for bundle"）。bundle 为 squashfs 压缩包（~117M），/tmp 可容
        out = ser.run("cp /mnt/host/update.raucb /tmp/ && rauc install /tmp/update.raucb", 900)
        m = re.search(r"Installing .*succeeded|exit code 0", out)
        (ok if m else fail)(f"rauc install：{(m.group(0) if m else out[-300:]).strip()[:60]}")
        out = ser.run("rauc status", 30)
        (ok if "rootfs.1" in out or "inactive" in out else fail)("rauc status 显示 slot 状态")
        out = ser.run("fw_printenv BOOT_ORDER BOOT_B_LEFT", 15)
        (ok if "BOOT_ORDER=B A" in out else fail)(f"RAUC 切换 BOOT_ORDER（期望 B A）：{out.strip()[:50]}")
        (ok if re.search(r"BOOT_B_LEFT=[0-9a-f]+", out) else fail)("BOOT_B_LEFT 尝试计数已写入")

        # ---------------- 阶段 3：重启进入 slot B ----------------
        print("=== [3] 重启进入 slot B + mark-good ===")
        ser.send("reboot")
        time.sleep(2)
        ser.s.close()
        time.sleep(3)
        ser = Serial()
        ser.login()
        out = ser.run("cat /proc/cmdline", 20)
        m = re.search(r"root=PARTUUID=([0-9a-fA-F-]+)", out)
        slot = m.group(1) if m else ""
        (ok if slot == PARTUUID_B else fail)(f"slot B cmdline root=PARTUUID={slot[:8]}…")
        out = ser.run("rauc status", 30)
        (ok if "booted" in out else fail)("rauc status：booted 确认")
        # 花括号包裹：run() 只在末尾追加重定向，不包裹的话 rauc 的报错
        # 会直接打到串口、不进捕获文件
        # RAUC 1.15 CLI：mark 并入 status 子命令（rauc mark-good 是无效命令）
        out = ser.run("{ rauc status mark-good; echo mgrc=$?; }", 30)
        (ok if "mgrc=0" in out else fail)(f"rauc mark-good：{out.strip()[:80]}")
        out = ser.run("fw_printenv BOOT_ORDER BOOT_B_LEFT", 15)
        # uboot 本次启动已把 B_LEFT 3→2，mark-good 将其重置回 3
        m = re.search(r"BOOT_B_LEFT=([0-9a-f]+)", out)
        (ok if m and m.group(1) == "3" else fail)(f"mark-good 固化 BOOT_B_LEFT=3：{out.strip().splitlines()}")

        # ---------------- 阶段 4：掉电回滚 ----------------
        print("=== [4] 掉电回滚演练（未确认升级 + 断电）===")
        # mark-good 后 B_LEFT=3；改成 1 模拟“仅剩 1 次启动尝试但未确认”
        out = ser.run("fw_setenv BOOT_B_LEFT 1", 15)
        qemu.kill()          # 模拟断电（非优雅关机）
        qemu.wait()
        print("  （QEMU 强杀 = 断电，重新上电）")
        qemu = qemu_start()
        ser = Serial()
        ser.login()
        out = ser.run("cat /proc/cmdline", 20)
        m = re.search(r"root=PARTUUID=([0-9a-fA-F-]+)", out)
        slot = m.group(1) if m else ""
        (ok if slot == PARTUUID_A else fail)(f"回滚后 cmdline root=PARTUUID={slot[:8]}…（期望 slot A）")
        out = ser.run("fw_printenv BOOT_ORDER BOOT_B_LEFT", 15)
        (ok if "BOOT_ORDER=B A" in out else fail)(f"回滚后 BOOT_ORDER 仍为列表：{out.strip()[:50]}")
        m = re.search(r"BOOT_B_LEFT=([0-9a-f]+)", out)
        (ok if m and m.group(1) == "0" else fail)(f"回滚后 BOOT_B_LEFT={m.group(1) if m else '?'}（期望 0）")

        ser.send("poweroff -f")
        time.sleep(2)
        qemu.kill()
        print(f"\n=== 演练结果：PASS={PASS} FAIL={FAIL} ===")
        sys.exit(0 if FAIL == 0 else 1)
    finally:
        http.terminate()

try:
    main()
except (TimeoutError, RuntimeError, OSError) as e:
    print(f"\n演练异常中断：{e}")
    sys.exit(2)
PYEOF
rc=$?
exit $rc
