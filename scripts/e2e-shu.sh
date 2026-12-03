#!/usr/bin/env bash
# 璇玑枢全链路 e2e：宿主璇玑枢+Agent ↔ QEMU 镜像端侧（Docker 容器）
#
# 本脚本验证真实璇玑枢与镜像端侧的 v1 协议闭环：
#   宿主：xuanji-agent(8001) + xuanji-shu(8000)（uv，shu/ 垂直切片）
#   容器：QEMU 镜像端侧（卷 xuanji-output 的 Buildroot 产物）+ TCP 中继
#   链路：壳页面 /ws/v1 → 中继 → 宿主璇玑枢 → Agent → surface.switch
#
# 验证项（scripts/e2e-shu-driver.py）：注册 / 云端下发渲染 / 触控 Agent 闭环 /
# 离线快照重连重放 / 空闲灭屏，外加宿主侧 SQLite 落库断言。
#
# 前置：卷 xuanji-output 内已构建镜像（make docker / docker-build.sh）；
#        宿主 8000/8001 端口空闲；curl、uv 可用。
# 用法：./scripts/e2e-shu.sh
set -euo pipefail
cd "$(dirname "$0")/.."

SHU_DB="$(mktemp -u /tmp/e2e-shu-db.XXXXXX).db"
IDLE="${SHU_IDLE_SECONDS:-90}"
RESTART_CHECKS="${SHU_RESTART_CHECKS:-0}"

for port in 8000 8001; do
    if ss -ltn "( sport = :$port )" 2>/dev/null | grep -q LISTEN; then
        echo "!! FAIL：端口 $port 被占用（宿主璇玑枢/Agent 需独占）" >&2
        exit 1
    fi
done

AGENT_LOG=/tmp/e2e-shu-agent.log
SHU_LOG=/tmp/e2e-shu-server.log
: > "$AGENT_LOG"; : > "$SHU_LOG"

cleanup() {
    kill "${AGENT_PID:-0}" "${SHU_PID:-0}" 2>/dev/null || true
    pkill -f "qemu-system-aarch6[4]" 2>/dev/null || true
}
trap cleanup EXIT

echo ">>> 宿主侧：xuanji-agent（8001；无凭据 → 确定性回声，无需 LLM）..."
uv run --project shu xuanji-agent > "$AGENT_LOG" 2>&1 &
AGENT_PID=$!

echo ">>> 宿主侧：xuanji-shu（8000，bind 0.0.0.0 供容器中继回连）..."
# QEMU 验收走 §7.1 的静态回退路径（slirp 无多播，镜像 shu.conf 指
# 10.0.2.2:8000），mDNS 发布留在真机验收，这里关闭避免局域网噪声
SHU_HOST=0.0.0.0 SHU_DB_PATH="$SHU_DB" SHU_IDLE_SECONDS="$IDLE" SHU_MDNS=0 \
    uv run --project shu xuanji-shu > "$SHU_LOG" 2>&1 &
SHU_PID=$!

ready=""
for _ in $(seq 1 30); do
    if curl -sf http://127.0.0.1:8001/health >/dev/null 2>&1 \
       && curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
        ready=1; break
    fi
    sleep 1
done
if [ -z "$ready" ]; then
    echo "!! FAIL：宿主服务 30s 未就绪。日志："
    tail -10 "$AGENT_LOG" "$SHU_LOG"
    exit 1
fi
echo "=== [0/5] 宿主璇玑枢 + Agent 就绪（壳页面由镜像内 S45 httpd 下发） ==="
echo

# 容器内驱动：中继 + QEMU + 串口 + QMP 触控/截屏（进度与 PASS/FAIL 全打 stdout）
./scripts/docker-build.sh "SHU_RESTART_CHECKS=$RESTART_CHECKS SHU_IDLE_SECONDS=$IDLE python3 /work/scripts/e2e-shu-driver.py"

# 宿主侧落库断言（链路的服务端真源；Shu 进程已被 trap 结束，WAL 已合流）
python3 - "$SHU_DB" <<'EOF'
import json, sqlite3, sys

db = sqlite3.connect(sys.argv[1]); db.row_factory = sqlite3.Row
view = db.execute(
    "SELECT * FROM surface_views WHERE surface_id='main'").fetchone()
assert view, "main 面板无落库视图"
assert view["view_rev"] >= 4, \
    f"view_rev={view['view_rev']}，present+触控+重放+灭屏应至少 4 版"
# 流程以"空闲灭屏"收尾（驱动步骤 5）：终态 display=off、快照已释放；
# present/触控/重放的画面正确性由驱动截屏差异断言覆盖
assert view["display"] == "off", f"display={view['display']}（灭屏终态应为 off）"
assert view["ui"] is None, "灭屏后快照未释放"
assert view["expires_at"] is None, "present 未带 expires_at，落库不应有时效"
devices = db.execute("SELECT COUNT(*) c FROM devices").fetchone()["c"]
assert devices >= 1, "device.hello 未注册设备"
switches = db.execute(
    "SELECT COUNT(*) c FROM events WHERE kind LIKE 'surface%'").fetchone()["c"]
assert switches >= 3, f"surface 事件仅 {switches} 条，链路不完整"
print(f"  [PASS] 落库断言：view_rev={view['view_rev']} 设备={devices} "
      f"surface事件={switches} 终态 display={view['display']}（快照已释放）")
EOF

echo
echo "======== 璇玑枢全链路 e2e 验收：PASS（注册/下发/触控闭环/重放/灭屏 5/5）========"
