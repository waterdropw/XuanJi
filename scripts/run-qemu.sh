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

# AB 模式不依赖直启产物（其自身的产物在下方检查）
if [ "${XUANJI_AB:-0}" != "1" ]; then
    for f in "$KERNEL" "$ROOTFS"; do
        [ -f "$f" ] || { echo "缺少镜像：$f（先运行 make build）" >&2; exit 1; }
    done
fi

GPU_ARGS=(-device virtio-gpu-pci)
# 触控输入（M2 交互闭环/e2e 触控注入需要）：virtio-tablet 为绝对指针设备。
# QEMU 6.2 输入路由规则（ui/input.c: qemu_input_find_handler，读源码+实测）：
#  * 注入源按"handler 绑定的 QemuConsole"匹配：QMP input-send-event
#    （不指定 device，con=NULL）与 HMP mouse_* 只路由给**未绑定 console**
#    的输入设备；VNC 前端只路由给**显式 display= 绑定**了 console 的设备。
#  * usb-tablet / virtio-tablet 默认都不绑定 console（bind 仅在设置
#    display= 属性时发生），故两者 QMP 默认注入均可达；但 usb-tablet 走
#    pull 模式 HID 报告（等 guest IN urb 轮询），virtio-tablet 为 push
#    直通 virtqueue——选后者，路径最短、无 USB 栈不确定性。
#  * 已实测闭环：QMP 注入 → virtio-tablet → 内核中断计数精确对应 →
#    evdev/libinput → Cog DRM（030 补丁解耦 cursor plane）→ 页面 tap 闭环。
INPUT_ARGS=(-device virtio-tablet-pci)
DISPLAY_ARGS=()
if [ "${QEMU_GL:-0}" = "1" ]; then
    GPU_ARGS=(-device virtio-gpu-gl-pci -display gtk,gl=on)
elif [ "${QEMU_SERIAL:-0}" = "1" ]; then
    # 无显示输出，串口控制台打到 stdout——CI 冒烟/无头验证用
    # （启动日志、S50cog 输出均可直接 grep；退出用 Ctrl-A X）
    # 注意：headless（-display none）下 usb-tablet 不绑定任何 QemuConsole，
    # QEMU 6.2 的 input-send-event 会静默丢弃注入事件（e2e 触控注入失败）。
    # QEMU_VNC=1 时叠加一个 VNC 图形 console（无需客户端连接），输入设备
    # 绑定到它后注入通路即可工作——e2e-m2.sh 默认启用。
    DISPLAY_ARGS=(-serial stdio)
    if [ "${QEMU_VNC:-0}" = "1" ]; then
        # 叠加 VNC 图形 console：headless（-display none）下 usb-tablet 不绑定
        # 任何 QemuConsole，QEMU 6.2 的 input-send-event 会静默丢弃注入事件
        # （e2e 触控注入失败）。VNC 无需客户端连接，e2e-m2.sh 默认启用。
        DISPLAY_ARGS+=(-vnc :0)
    else
        DISPLAY_ARGS+=(-display none)
    fi
elif [ "${QEMU_VNC:-0}" = "1" ]; then
    # 无头环境（Docker 容器）：画面经 VNC 输出，客户端连 :5900
    DISPLAY_ARGS=(-vnc :0)
fi

# 可选 QEMU monitor：QEMU_MONITOR_SOCK=/tmp/mon.sock 启用（冒烟脚本经
# monitor 发 screendump 截取 guest 画面，验证壳页面实际渲染）
MONITOR_ARGS=()
if [ -n "${QEMU_MONITOR_SOCK:-}" ]; then
    MONITOR_ARGS+=(-monitor "unix:${QEMU_MONITOR_SOCK},server,nowait")
fi
# 可选 QMP：QEMU_QMP_SOCK=/tmp/qmp.sock 启用（e2e-m2.sh 经 input-send-event
# 注入绝对坐标触控，驱动乐观 UI 闭环验收）
if [ -n "${QEMU_QMP_SOCK:-}" ]; then
    MONITOR_ARGS+=(-qmp "unix:${QEMU_QMP_SOCK},server,nowait")
fi

# ---------------------------------------------------------------------------
# A/B 分区布局模式（M3 前置演练，docs/roadmap.md "镜像分区布局已定稿"）：
#   XUANJI_AB=1 时改用 uboot 启动 + xuanji-ab.img（GPT 多分区盘）+ pflash
#   env 持久化——RAUC 演练（scripts/rauc-drill.sh）用此模式。
#   默认关闭：保留 M1 的 -kernel 直启流程（冒烟/e2e 不受影响）。
AB_ARGS=()
if [ "${XUANJI_AB:-0}" = "1" ]; then
    UBOOT_BIN="$IMAGES/u-boot-pflash.img"
    AB_DISK="$IMAGES/xuanji-ab.img"
    ENV1="$IMAGES/uboot-env.img"
    for f in "$UBOOT_BIN" "$AB_DISK" "$ENV1"; do
        [ -f "$f" ] || { echo "缺少 AB 模式产物：$f（先运行 make build）" >&2; exit 1; }
    done
    AB_ARGS=(
        -drive if=pflash,format=raw,file="$UBOOT_BIN"
        -drive file="$AB_DISK",format=raw,if=virtio
        -drive if=pflash,format=raw,file="$ENV1"
    )
else
    AB_ARGS=(
        -kernel "$KERNEL"
        -append "root=/dev/vda ro console=ttyAMA0"
        -drive file="$ROOTFS",format=raw,if=virtio
    )
fi

exec qemu-system-aarch64 \
    -machine virt -cpu cortex-a57 -smp 4 -m 1024 \
    "${GPU_ARGS[@]}" \
    "${INPUT_ARGS[@]}" \
    ${DISPLAY_ARGS[@]+"${DISPLAY_ARGS[@]}"} \
    ${MONITOR_ARGS[@]+"${MONITOR_ARGS[@]}"} \
    ${AB_ARGS[@]+"${AB_ARGS[@]}"} \
    -netdev user,id=n0,hostfwd=tcp::9222-:9222 \
    -device virtio-net-pci,netdev=n0,romfile=
# hostfwd: 宿主机浏览器打开 http://localhost:9222 即端上页面的 DevTools。
# 注意：inspector 需在目标内先 touch /tmp/xuanji-debug 启用（仅调试镜像，
# 量产镜像必须关闭，见 docs/architecture.md 安全基线）
