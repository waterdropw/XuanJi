#!/usr/bin/env bash
# 璇玑OS：在 QEMU 中启动（对应 docs/development.md）
#
# 用法：
#   ./scripts/run-qemu.sh [镜像目录]     # 默认 buildroot/output/images
#
# GL（virgl）路径：QEMU_GL=1 ./scripts/run-qemu.sh
#   显示后端自动选择：桌面 → gtk,gl=on；有 render node 的无头 Linux →
#   egl-headless；其余（含 macOS Docker）→ Xvfb + gtk,gl=on（llvmpipe）。
#   可用 QEMU_GL_DISPLAY 显式覆盖（如 "gtk,gl=on" / "egl-headless"）。
# macOS/Docker 没有 GPU 直通：virgl 协议路径真实，但宿主 GL 是 llvmpipe，
# 页面逻辑可信、性能数字不可信（docs/development.md "只能近似验证的部分"）。
#
# 自动化挂串口控制台：QEMU_SERIAL_SOCK=/tmp/serial.sock（G0/e2e 驱动使用）。
set -euo pipefail

IMAGES="${1:-$(dirname "$0")/../buildroot/output/images}"
KERNEL="$IMAGES/Image"
# Buildroot 对 ext4 仍输出文件名 rootfs.ext2（历史命名），实际内容为 ext4
ROOTFS="$IMAGES/rootfs.ext2"

# AB 模式不依赖直启产物（其自身的产物在下方检查）
if [ "${XUANJI_AB:-0}" != "1" ]; then
    for f in "$KERNEL" "$ROOTFS"; do
        [ -f "$f" ] || { echo "缺少镜像：${f}（先运行 make build）" >&2; exit 1; }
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
# 键盘：工作台键盘契约（1-6 选部件、E 爆炸）所需的 virtio 设备。
# 注：实测 Cog DRM/kiosk 下按键不达视图，g0 采集以指针兜底；保留设备供
# e2e/桌面调试与后续修复键盘焦点链路时使用。
INPUT_ARGS=(-device virtio-tablet-pci -device virtio-keyboard-pci)
DISPLAY_ARGS=()
SERIAL_ARGS=()
QEMU_BIN=(qemu-system-aarch64)
KERNEL_APPEND_EXTRA=""

# 串口：显式 UNIX socket（自动化驱动挂控制台）优先，其次 QEMU_SERIAL=1 打 stdio。
# 不在这里追加 display——显示后端由下方分支统一决定。
if [ -n "${QEMU_SERIAL_SOCK:-}" ]; then
    SERIAL_ARGS=(-serial "unix:${QEMU_SERIAL_SOCK},server=on,wait=off")
elif [ "${QEMU_SERIAL:-0}" = "1" ]; then
    SERIAL_ARGS=(-serial stdio)
fi

if [ "${QEMU_GL:-0}" = "1" ]; then
    # virgl 路径：guest Mesa virgl → QEMU virglrenderer → 宿主 GL。
    # QEMU 要求 GL 设备绑定一个 GL 显示后端：
    #   * Linux 桌面（有 DISPLAY/WAYLAND_DISPLAY）→ gtk,gl=on
    #   * 有 DRM render node 的无头 Linux → egl-headless
    #   * 其余（macOS Docker、无 GPU 容器）→ Xvfb + gtk,gl=on（llvmpipe）
    # 注意 macOS Docker 的 Docker VM 无 GPU 直通：virgl 协议路径真实，
    # 但宿主 GL 是 llvmpipe，性能/驱动行为不代表真机（docs/development.md）。
    GL_DISPLAY="${QEMU_GL_DISPLAY:-auto}"
    if [ "$GL_DISPLAY" = "auto" ]; then
        if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
            GL_DISPLAY="gtk,gl=on"
        elif ls /dev/dri/renderD[0-9]* >/dev/null 2>&1; then
            GL_DISPLAY="egl-headless"
        else
            GL_DISPLAY="gtk,gl=on"
        fi
    fi
    case "$GL_DISPLAY" in
        gtk*)
            if [ -z "${DISPLAY:-}" ]; then
                command -v xvfb-run >/dev/null 2>&1 || {
                    echo "QEMU_GL=1 需要 GL 显示：无 DISPLAY 且未找到 xvfb-run" >&2
                    exit 1
                }
                QEMU_BIN=(xvfb-run -a qemu-system-aarch64)
            fi
            # 驱动自管 Xvfb 时让窗口铺满虚拟屏，便于整屏截图
            if [ "${QEMU_GL_FULLSCREEN:-0}" = "1" ]; then
                case ",$GL_DISPLAY," in
                    *",full-screen="*) ;;
                    *) GL_DISPLAY="$GL_DISPLAY,full-screen=on" ;;
                esac
            fi
            ;;
    esac
    # Xvfb + GTK 时 QEMU 默认设备的 option ROM（efi-virtio.rom）在 Ubuntu
    # 包里不存在，会直接启动失败；-nodefaults 后所有设备均由下方显式给出。
    GPU_ARGS=(-nodefaults -device virtio-gpu-gl-pci,romfile=)
    DISPLAY_ARGS=(-display "$GL_DISPLAY")
    # guest 侧信号：cog-supervisor 据此保留 virgl，不强制 swrast
    KERNEL_APPEND_EXTRA=" xuanji.gl=virgl"
    # QEMU_KERNEL_EXTRA 追加任意内核参数（如 drm.debug=0x1e 诊断 atomic）
    if [ -n "${QEMU_KERNEL_EXTRA:-}" ]; then
        KERNEL_APPEND_EXTRA="${KERNEL_APPEND_EXTRA} ${QEMU_KERNEL_EXTRA}"
    fi
elif [ "${QEMU_VNC:-0}" = "1" ]; then
    # 无头环境（Docker 容器）：画面经 VNC 输出，客户端连 :5900
    DISPLAY_ARGS=(-vnc :0)
elif [ "${QEMU_SERIAL:-0}" = "1" ] || [ -n "${QEMU_SERIAL_SOCK:-}" ]; then
    # 无显示输出：CI 冒烟/无头验证用（退出用 Ctrl-A X）
    # 注意：headless（-display none）下 usb-tablet 不绑定任何 QemuConsole，
    # QEMU 6.2 的 input-send-event 会静默丢弃注入事件（e2e 触控注入失败）。
    DISPLAY_ARGS=(-display none)
fi

# 可选 QEMU monitor：QEMU_MONITOR_SOCK=/tmp/mon.sock 启用（冒烟脚本经
# monitor 发 screendump 截取 guest 画面，验证壳页面实际渲染）
MONITOR_ARGS=()
if [ -n "${QEMU_MONITOR_SOCK:-}" ]; then
    MONITOR_ARGS+=(-monitor "unix:${QEMU_MONITOR_SOCK},server,nowait")
fi
# 可选 QMP：QEMU_QMP_SOCK=/tmp/qmp.sock 启用（e2e-shu.sh 经 input-send-event
# 注入绝对坐标触控，驱动会话闭环验收）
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
        [ -f "$f" ] || { echo "缺少 AB 模式产物：${f}（先运行 make build）" >&2; exit 1; }
    done
    AB_ARGS=(
        -drive if=pflash,format=raw,file="$UBOOT_BIN"
        -drive file="$AB_DISK",format=raw,if=virtio
        -drive if=pflash,format=raw,file="$ENV1"
    )
else
    AB_ARGS=(
        -kernel "$KERNEL"
        -append "root=/dev/vda ro console=ttyAMA0${KERNEL_APPEND_EXTRA}"
        # snapshot=on：guest 写入落到临时快照、退出即弃——交互/冒烟运行常
        # 以 SIGKILL 收场，直接写会让共享 backing 带上未回放日志，之后
        # e2e 的 readonly=on 只读挂载无法回放日志而 VFS panic。
        -drive file="$ROOTFS",format=raw,if=virtio,snapshot=on
    )
fi

exec "${QEMU_BIN[@]}" \
    -machine virt -cpu cortex-a57 -smp 4 -m 1024 \
    "${GPU_ARGS[@]}" \
    "${INPUT_ARGS[@]}" \
    ${SERIAL_ARGS[@]+"${SERIAL_ARGS[@]}"} \
    ${DISPLAY_ARGS[@]+"${DISPLAY_ARGS[@]}"} \
    ${MONITOR_ARGS[@]+"${MONITOR_ARGS[@]}"} \
    ${AB_ARGS[@]+"${AB_ARGS[@]}"} \
    -netdev user,id=n0,hostfwd=tcp::9222-:9222 \
    -device virtio-net-pci,netdev=n0,romfile=
# hostfwd: 宿主机浏览器打开 http://localhost:9222 即端上页面的 DevTools。
# 注意：inspector 需在目标内先 touch /tmp/xuanji-debug 启用（仅调试镜像，
# 量产镜像必须关闭，见 docs/architecture.md 安全基线）
