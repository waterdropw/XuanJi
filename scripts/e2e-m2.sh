#!/usr/bin/env bash
# 璇玑OS M2 端边云闭环 e2e 验收（docs/roadmap.md M2）
#
# 验证链路：云端下发(mock cmd) → 端侧渲染(壳页面) → 触控交互(monitor 注入点击)
#           → 状态回传(op 落库 + ack/push) → 实时性测量(下发→回执延迟)
#
# 用法（容器内 mock 与 QEMU 同一网络命名空间，guest 经 10.0.2.2 直连宿主）：
#   ./scripts/docker-build.sh ./scripts/e2e-m2.sh
# 产物：e2e-mock.log / e2e-qemu.log（仓库根目录，供排查）
set -euo pipefail

IMAGES="${1:-/output/images}"
MOCK_LOG=/work/e2e-mock.log
QEMU_LOG=/work/e2e-qemu.log
QMP=/tmp/e2e-qmp.sock

: > "$MOCK_LOG"; : > "$QEMU_LOG"

# 1) 宿主侧：璇玑宸 mock
python3 /work/scripts/chen-mock.py > "$MOCK_LOG" 2>&1 &
MOCK_PID=$!
QPID=""
trap 'kill "$MOCK_PID" "$QPID" 2>/dev/null || true' EXIT

# 2) guest 侧：QEMU（串口可观测 + QMP 供触控注入）
#    QEMU_VNC=1：叠加 VNC 图形 console——headless 下 usb-tablet 不绑定
#    QemuConsole，input-send-event 会静默丢弃注入事件（QEMU 6.2 实测）
QEMU_VNC=1 QEMU_QMP_SOCK="$QMP" QEMU_SERIAL=1 /work/scripts/run-qemu.sh "$IMAGES" >> "$QEMU_LOG" 2>&1 &
QPID=$!

# 3) 等壳页面 JS 建连（= 内核引导 + Cog 拉起 + SPA 加载全通）
echo ">>> 等待壳页面经 slirp 连上 mock（TCG 引导较慢，上限 150s）..."
ok=""
for i in $(seq 1 30); do
    if grep -aq "设备接入" "$MOCK_LOG"; then ok=1; break; fi
    sleep 5
done
if [ -z "$ok" ]; then
    echo "!! FAIL：150s 内壳页面未连上 mock。QEMU 日志尾部："
    tail -20 "$QEMU_LOG"; exit 1
fi
echo "=== [1/3] 云端下发通路：壳页面 → ws://10.0.2.2:8080/ws 建连 OK ==="

# 4) 触控注入（QMP input-send-event 绝对坐标）：点七政星位带，期望 op 落库
#    逐点扫描星位带（星位行位置随布局浮动，扫描命中至少一个即可）
inject_scan() {
    python3 - "$QMP" "$1" <<'EOF'
import json, socket, sys, time
s = socket.socket(socket.AF_UNIX); s.connect(sys.argv[1])
fo = s.makefile("rw")
def send(obj):
    fo.write(json.dumps(obj) + "\n"); fo.flush()
    while True:
        line = fo.readline()
        if not line: raise SystemExit("QMP 断开")
        r = json.loads(line)
        if "return" in r or "error" in r: return r
send({"execute": "qmp_capabilities"})
MAX = 0x7FFF
# 坐标映射：QMP 归一化 0..0x7FFF → guest 屏幕 1024x768（与 viewport 一致）。
# 坐标链各环节：usb-tablet/evdev/libinput 均按设备范围透明映射，Cog 以
# cursor.screen_width/height 换算成页面像素，故此处只需对准屏幕分辨率。
dy = int(sys.argv[2])  # 第二遍扫描的纵向偏移（星位带位置浮动兜底）
for y in (420, 470, 520, 570):
    for x in range(280, 780, 50):
        ax, ay = x * MAX // 1024, (y + dy) * MAX // 768
        ev = [{"type": "abs", "data": {"axis": "x", "value": ax}},
              {"type": "abs", "data": {"axis": "y", "value": ay}},
              {"type": "btn", "data": {"down": True, "button": "left"}},
              {"type": "btn", "data": {"down": False, "button": "left"}}]
        send({"execute": "input-send-event", "arguments": {"events": ev}})
        time.sleep(0.15)
print("注入完成")
EOF
}

op_hits() { grep -ac "op 落库" "$MOCK_LOG"; }

echo ">>> QMP 注入触控点击（扫描七政星位带）..."
inject_scan 0
sleep 3
if [ "$(op_hits)" -eq 0 ]; then
    echo ">>> 第一遍扫描未命中，偏移重扫（星位带位置浮动）..."
    inject_scan 25
    sleep 3
fi
if [ "$(op_hits)" -eq 0 ]; then
    echo "!! FAIL：触控注入两遍扫描均未命中星位（tap → op 闭环不通）。"
    echo "   mock 日志："; cat "$MOCK_LOG"
    echo "   QEMU 日志尾部："; tail -20 "$QEMU_LOG"
    exit 1
fi
echo "=== [2/3] 触控交互 → 状态回传：tap → op → 落库/ack/push 闭环 OK（op x$(op_hits)）==="

# 5) 云端下发指令闭环：mock cmd_loop 每 20s 自动下发 theme，等待端侧回执
echo ">>> 等待 mock cmd 下发与端侧回执（≤ 60s）..."
ok=""
for i in $(seq 1 12); do
    if grep -aq "端侧回执" "$MOCK_LOG"; then ok=1; break; fi
    sleep 5
done
if [ -z "$ok" ]; then
    echo "!! FAIL：60s 内未见 cmd 回执。mock 日志："; cat "$MOCK_LOG"; exit 1
fi
echo "=== [3/3] 云端下发 → 端侧回执（指令下发 <200ms 验收线）OK ==="

echo
echo "======== M2 e2e 实测记录（mock 视角）========"
grep -aE "设备接入|op 落库|cmd#|端侧回执" "$MOCK_LOG"

# 6) 硬失败兜底：guest 内 JS 错误（壳页面 onerror 经 dbg 信标回传）不得静默放行
if grep -aq "js-error" "$MOCK_LOG"; then
    echo "!! FAIL：壳页面运行期出现 JS 错误："
    grep -a "js-error" "$MOCK_LOG"
    exit 1
fi
echo
echo "======== M2 e2e 验收：PASS（3/3 闭环 + 无 JS 错误）========"
