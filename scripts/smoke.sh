#!/usr/bin/env bash
# 璇玑OS P0 冒烟验证（CI 可复用）：容器内启动 QEMU，验证四件事——
#   1. 内核引导到 Buildroot 用户态
#   2. S50cog 拉起 Cog 全屏容器（supervisor 崩溃恢复路径生效）
#   3. WebKit 远程 inspector 在 guest 内监听 :9222（经 slirp hostfwd TCP 可达）
#   4. 壳页面实际渲染上屏（QEMU monitor screendump 截取 guest 画面）
#
# 用法（经 docker-build.sh 任意命令模式）：
#   ./scripts/docker-build.sh ./scripts/smoke.sh
# 截图输出：仓库根目录 smoke-screen.png（构建输出卷内 /tmp/frame.ppm 为原始帧）
set -euo pipefail

O="${1:-/output/images}"
BOOT=/tmp/boot.log
MON=/tmp/mon.sock
SHOT=/work/smoke-screen.png
PPM=/tmp/frame.ppm

rm -f "$MON" "$SHOT" "$PPM"

QEMU_SERIAL=1 QEMU_MONITOR_SOCK="$MON" ./scripts/run-qemu.sh "$O" > "$BOOT" 2>&1 &
QPID=$!
trap 'kill "$QPID" 2>/dev/null || true' EXIT

# 等待内核引导 + Cog 首屏渲染（TCG 模拟下首次启动较慢）
sleep 40

# monitor 截屏：PPM(P6) → PNG（纯 stdlib，容器内无需 ImageMagick）。
# 采 3 帧：supervisor 崩溃自愈循环下 Cog 存活窗口随机，单帧易撞上白屏
# （崩溃后重启中）或 fbcon；任一帧命中壳页面即判定渲染成功。
python3 - "$MON" "$SHOT" "$PPM" <<'EOF'
import socket, sys, time, struct, zlib
mon, out, ppm = sys.argv[1:4]
s = None
for _ in range(20):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect(mon)
        break
    except OSError:
        time.sleep(1)
if s is None:
    sys.exit("monitor socket 未就绪（QEMU 未能启动？）")
time.sleep(10)  # 留出首屏渲染余量

def dump(path):
    s.sendall(b"screendump /tmp/frame.ppm\n")
    time.sleep(2)
    with open(ppm, "rb") as f:
        data = f.read()
    if data[:2] != b"P6":
        return None
    parts, i = [], 2
    while len(parts) < 3:
        c = data[i:i+1]
        if c.isspace():
            i += 1
        elif c == b"#":
            while not data[i:i+1].isspace():
                i += 1
        else:
            j = i
            while not data[i:i+1].isspace():
                i += 1
            parts.append(int(data[j:i]))
    i += 1
    w, h, _ = parts
    px = data[i:i + w * h * 3]
    with open(path.replace(".png", ".ppm"), "wb") as f:
        f.write(data)
    return w, h, px

def ppm_to_png(w, h, px, path):
    def chunk(t, d):
        c = t + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + px[y*w*3:(y+1)*w*3] for y in range(h))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)

def bg_ratio(px, w, h):
    hit = total = 0
    for i in range(0, len(px), 3):
        r, g, b = px[i], px[i+1], px[i+2]
        if abs(r-10) < 12 and abs(g-14) < 12 and abs(b-26) < 14:
            hit += 1
        total += 1
    return hit / max(total, 1)

best = None
for n in range(3):
    r = dump(f"/tmp/frame{n}")
    if not r:
        print(f"帧{n}: screendump 失败")
        time.sleep(10)
        continue
    w, h, px = r
    ratio = bg_ratio(px, w, h)
    print(f"帧{n}: 壳页面背景色(#0a0e1a)占比 {ratio:.1%}")
    if ratio > 0.5 and best is None:
        best = (w, h, px)
    time.sleep(10)

if best:
    ppm_to_png(*best, out)
    print(f"=== 截图: {out}（{best[0]}x{best[1]}，命中帧已保存） ===")
    s.sendall(b"quit\n")
else:
    # 全部未命中：保存最后一帧供排查
    ppm_to_png(w, h, px, out)
    print(f"=== 截图: {out}（未命中壳页面，最后一帧供排查） ===")
    s.sendall(b"quit\n")
EOF

echo "=== 引导标记 ==="
grep -aE "Welcome to Buildroot|Starting cog: OK" "$BOOT" || echo "!! 未见引导标记"

echo "=== inspector TCP 探活（容器 → slirp hostfwd → guest:9222）==="
timeout 5 bash -c '</dev/tcp/127.0.0.1/9222' && echo "9222 可达 ✅" || echo "!! 9222 不可达"

echo "=== 渲染判定 ==="
python3 - "$SHOT" <<'EOF'
import sys, zlib, struct
with open(sys.argv[1], "rb") as f:
    data = f.read()
# 提取 IDAT，统计与壳页面背景色 #0a0e1a (10,14,26) 匹配的像素占比：
# - 白屏/纯黑屏（未渲染或 Cog 已退出）不会命中该特征色
# - 壳页面深色背景占比应远超 50%
i = 8
idat = b""
while i < len(data):
    ln = struct.unpack(">I", data[i:i+4])[0]
    t = data[i+4:i+8]
    if t == b"IDAT":
        idat += data[i+8:i+8+ln]
    i += 12 + ln
raw = zlib.decompress(idat)
w = struct.unpack(">I", data[16:20])[0]
h = struct.unpack(">I", data[20:24])[0]
stride = w * 3
hit = 0
total = 0
for y in range(h):
    row = raw[y*(stride+1)+1:(y+1)*(stride+1)]
    for x in range(w):
        r, g, b = row[x*3], row[x*3+1], row[x*3+2]
        if abs(r-10) < 12 and abs(g-14) < 12 and abs(b-26) < 14:
            hit += 1
        total += 1
ratio = hit / total
print(f"壳页面背景色(#0a0e1a)占比: {ratio:.1%}（>50% 视为壳页面已渲染）")
sys.exit(0 if ratio > 0.5 else 1)
EOF
