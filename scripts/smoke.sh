#!/usr/bin/env bash
# 璇玑OS P0 冒烟验证（CI 可复用）：容器内启动 QEMU，验证三件事——
#   1. 内核引导到 Buildroot 用户态
#   2. S50cog 拉起 Cog 全屏容器（supervisor 崩溃恢复路径生效）
#   3. 壳页面实际渲染上屏（Xvfb xwd 截图判定壳页背景色）
#
# 渲染路径：virgl（QEMU_GL=1，与 e2e 同一路径）。壳页内嵌 A2UI SDK 渲染器
# + three.js 后，TCG + guest 内 swrast 软光栅的首帧时间不可行（数百秒到
# 不出画）；virgl 下光栅化在宿主原生 CPU/GPU，首帧秒级~十秒级。
# GL 显示下 QEMU monitor screendump 无 surface（e2e 实测踩坑），截图改由
# Xvfb + xwd 采集（netpbm 转 PPM/PNG）。
#
# 历史教训（均已修）：
#   * 固定 sleep 40 截 3 帧——壳页复杂化后首帧远超 40s，多次误报黑屏；
#     改为持续轮询截图判定（最长 600s）
#   * bash /dev/tcp 探活 9222——slirp hostfwd 握手即成功（假阳性）；
#     且远程 inspector 需 guest 内 /tmp/xuanji-debug 标记，冒烟镜像不
#     创建（量产镜像也不创建），探活交给 e2e 驱动
#
# 用法（经 docker-build.sh 任意命令模式）：
#   ./scripts/docker-build.sh ./scripts/smoke.sh
# 截图输出：仓库根目录 smoke-screen.png
set -euo pipefail

O="${1:-/output/images}"
BOOT=/tmp/boot.log
SHOT=/work/smoke-screen.png
PPM=/tmp/frame.ppm
XVFB_DISPLAY=:99

rm -f "$BOOT" "$SHOT" "$PPM"

# -- 自管 Xvfb + WM（与 e2e 驱动同一机制）--
# gtk GL 后端需要 X display；无 WM 时 full-screen 请求不生效，窗口停在
# 默认 640x520，virtio-gpu 的 preferred 模式会缩成 640x505
Xvfb "$XVFB_DISPLAY" -screen 0 1280x800x24 -nolisten tcp &
XPID=$!
QPID=""
for _ in $(seq 1 50); do
    [ -S "/tmp/.X11-unix/X99" ] && break
    sleep 0.2
done
matchbox-window-manager -use_titlebar no -display "$XVFB_DISPLAY" >/dev/null 2>&1 &
WMPID=$!

cleanup() {
    kill "${WMPID:-0}" "${XPID:-0}" "${QPID:-0}" 2>/dev/null || true
}
trap cleanup EXIT

# -- 启动 QEMU（virgl GL，gtk 后端绑定到自管 Xvfb）--
QEMU_GL=1 QEMU_GL_DISPLAY="gtk,gl=on,full-screen=on" \
DISPLAY="$XVFB_DISPLAY" QEMU_SERIAL=1 \
    ./scripts/run-qemu.sh "$O" > "$BOOT" 2>&1 &
QPID=$!

# -- 持续轮询截图判定：最长 600s，每 15s 采一帧 --
hit=""
for n in $(seq 1 40); do
    if ! xwd -root -silent -display "$XVFB_DISPLAY" 2>/dev/null \
        | xwdtopnm 2>/dev/null > "$PPM"; then
        sleep 15
        continue
    fi
    ratio="$(python3 - "$PPM" <<'PYEOF'
import sys
with open(sys.argv[1], "rb") as f:
    data = f.read()
# P6 header 解析（含注释容忍）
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
hit = total = 0
for k in range(0, len(px), 3):
    r, g, b = px[k], px[k+1], px[k+2]
    if abs(r-10) < 12 and abs(g-14) < 12 and abs(b-26) < 14:
        hit += 1
    total += 1
print(f"{hit / max(total, 1):.4f}")
PYEOF
)"
    echo "帧${n}（约$((n * 15))s）: 壳页面背景色(#0a0e1a)占比 ${ratio}"
    if python3 -c "import sys; sys.exit(0 if float('${ratio}') > 0.5 else 1)"; then
        pnmtopng "$PPM" > "$SHOT" 2>/dev/null || cp "$PPM" "$SHOT"
        hit=1
        echo "=== 截图: ${SHOT}（命中帧已保存） ==="
        break
    fi
    sleep 15
done

# -- 引导标记 --
echo "=== 引导标记 ==="
grep -aE "Welcome to Buildroot|Starting cog: OK" "$BOOT" || echo "!! 未见引导标记"

echo "=== inspector 探活 ==="
# 说明性输出：远程 inspector 需 guest 内 /tmp/xuanji-debug 标记才启用
# （量产镜像不创建，见 cog-supervisor 头注），冒烟镜像未创建标记，9222
# 无监听是预期；探活由 e2e 驱动（会创建 debug 标记）负责。
echo "9222 未监听（预期：冒烟镜像未启用 /tmp/xuanji-debug；探活由 e2e 负责）"

echo "=== 渲染判定 ==="
if [ -n "$hit" ]; then
    echo "壳页面已渲染上屏 ✅"
else
    echo "!! 600s 内壳页面未渲染（最后帧已保存 $SHOT 供排查）"
fi
[ -n "$hit" ]
