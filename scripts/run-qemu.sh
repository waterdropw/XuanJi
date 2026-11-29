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
fi

exec qemu-system-aarch64 \
    -machine virt -cpu cortex-a57 -smp 4 -m 1024 \
    "${GPU_ARGS[@]}" \
    "${DISPLAY_ARGS[@]}" \
    -kernel "$KERNEL" \
    -append "root=/dev/vda ro console=ttyAMA0" \
    -drive file="$ROOTFS",format=raw,if=virtio \
    -netdev user,id=n0,hostfwd=tcp::9222-:9222 \
    -device virtio-net-pci,netdev=n0
# hostfwd: 宿主机浏览器打开 http://localhost:9222 即端上页面的 DevTools
