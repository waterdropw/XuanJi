#!/usr/bin/env bash
# 璇玑OS：在 QEMU 中启动（对应 docs/development.md）
#
# 用法：
#   ./scripts/run-qemu.sh [镜像目录]     # 默认 buildroot/output/images
#
# 宿主为 Linux 且支持 virgl 时，可加 GL 加速（GPU 渲染路径近似真机）：
#   QEMU_GL=1 ./scripts/run-qemu.sh
# macOS 宿主 virgl 支持很弱，默认走 llvmpipe 软件渲染——
# 页面逻辑可信，性能数字不可信（docs/development.md "只能近似验证的部分"）。
set -euo pipefail

IMAGES="${1:-$(dirname "$0")/../buildroot/output/images}"
KERNEL="$IMAGES/Image"
# Buildroot 对 ext4 仍输出文件名 rootfs.ext2（历史命名），实际内容为 ext4
ROOTFS="$IMAGES/rootfs.ext2"

for f in "$KERNEL" "$ROOTFS"; do
    [ -f "$f" ] || { echo "缺少镜像：$f（先运行 make build）" >&2; exit 1; }
done

GPU_ARGS=(-device virtio-gpu-pci)
DISPLAY_ARGS=()
if [ "${QEMU_GL:-0}" = "1" ]; then
    GPU_ARGS=(-device virtio-gpu-gl-pci -display gtk,gl=on)
elif [ "${QEMU_VNC:-0}" = "1" ]; then
    # 无头环境（Docker 容器）：画面经 VNC 输出，客户端连 :5900
    DISPLAY_ARGS=(-vnc :0)
elif [ "${QEMU_SERIAL:-0}" = "1" ]; then
    # 无显示输出，串口控制台打到 stdout——CI 冒烟/无头验证用
    # （启动日志、S50cog 输出均可直接 grep；退出用 Ctrl-A X）
    DISPLAY_ARGS=(-display none -serial stdio)
fi

# 可选 QEMU monitor：QEMU_MONITOR_SOCK=/tmp/mon.sock 启用（冒烟脚本经
# monitor 发 screendump 截取 guest 画面，验证壳页面实际渲染）
MONITOR_ARGS=()
if [ -n "${QEMU_MONITOR_SOCK:-}" ]; then
    MONITOR_ARGS=(-monitor "unix:${QEMU_MONITOR_SOCK},server,nowait")
fi

exec qemu-system-aarch64 \
    -machine virt -cpu cortex-a57 -smp 4 -m 1024 \
    "${GPU_ARGS[@]}" \
    ${DISPLAY_ARGS[@]+"${DISPLAY_ARGS[@]}"} \
    ${MONITOR_ARGS[@]+"${MONITOR_ARGS[@]}"} \
    -kernel "$KERNEL" \
    -append "root=/dev/vda ro console=ttyAMA0" \
    -drive file="$ROOTFS",format=raw,if=virtio \
    -netdev user,id=n0,hostfwd=tcp::9222-:9222 \
    -device virtio-net-pci,netdev=n0,romfile=
# hostfwd: 宿主机浏览器打开 http://localhost:9222 即端上页面的 DevTools。
# 注意：inspector 需在目标内先 touch /tmp/xuanji-debug 启用（仅调试镜像，
# 量产镜像必须关闭，见 docs/architecture.md 安全基线）
