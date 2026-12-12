#!/usr/bin/env bash
# 璇玑 Demo：一键开箱体验（浏览器为主视角）。
#
# 两种形态（默认纯浏览器，无需 Docker/QEMU）：
#   * 默认（浏览器体验）：宿主 Shu(枢)+Agent ↔ demo 虚拟设备 shim
#     （scripts/demo_device.py，纯 stdlib WS 客户端，hello/ack/心跳与真实
#     设备同协议）。浏览器 http://127.0.0.1:8000/demo 输入需求 → 枢 →
#     Agent(LLM) → 页面制品 → viewer iframe 镜像（同一字节渲染器）。
#   * SHU_WITH_DEVICE=1（真机形态）：额外在容器内启动真实 QEMU 设备
#     （GL/virgl，与 e2e 验收同路径），设备壳经 slirp 网关直连
#     ws://10.0.2.2:8000/ws/v1；设备屏可选 VNC（SHU_QEMU_VNC=1，
#     vnc://127.0.0.1:5900，与 GL 互斥）。
#
# 生成默认使用真实模型：凭据放根目录 .env（KEY=VALUE）或显式环境变量；
# 未配置时自动走离线确定性生成（内置卡片/页面/工作台模板），启动时会
# 打印配置指引。模型不可用（429/超时/不可达）时自动回退离线生成，并在
# 浏览器请求日志中提示。
#
# 可选环境变量：
#   SHU_WITH_DEVICE=1  启动容器内真实 QEMU 设备（默认关闭，无需 Docker）
#   SHU_QEMU_GL=0      设备侧关闭 virgl/GL（默认开启，与验收同路径）
#   SHU_QEMU_VNC=1     设备屏 VNC（仅非 GL 模式，vnc://127.0.0.1:5900）
#   SHU_DB=路径        demo 数据库位置（默认 output/demo/shu.db，跨次运行持久）
#   SHU_DEMO_HUB_PORT=N    枢端口（默认 8000；与 e2e 冲突时可用 8088 等）
#   SHU_DEMO_AGENT_PORT=N  agent 端口（默认 8001）。真机形态下 guest 固定连
#                          ws://10.0.2.2:8000，容器内转发器始终 bind 8000，
#                          仅宿主侧端口随 HUB_PORT 变化，端侧零配置。
#   SHU_DEMO_OFFLINE=1 强制离线：跳过 .env 凭据注入并清空外壳继承的凭据，
#                      生成请求走确定性离线路由（页面/卡片/工作台命令）
#   JOBS=N             首次全量构建并行度（透传 docker-build.sh）
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd -P)"
DEMO_DIR="$ROOT/output/demo"
DB_PATH="${SHU_DB:-$DEMO_DIR/shu.db}"
WITH_DEVICE="${SHU_WITH_DEVICE:-0}"
HUB_PORT="${SHU_DEMO_HUB_PORT:-8000}"
AGENT_PORT="${SHU_DEMO_AGENT_PORT:-8001}"
# 制品 URL 主机：真机形态必须用 guest 可达的 slirp 网关（10.0.2.2，
# 端口固定 8000——guest 根文件系统的连接契约）；浏览器形态同源直用
# 127.0.0.1:$HUB_PORT。必须在启动 Shu 之前定值。
ARTIFACT_BASE_URL="http://127.0.0.1:$HUB_PORT"
if [ "$WITH_DEVICE" = "1" ]; then
    ARTIFACT_BASE_URL="http://10.0.2.2:8000"
fi
mkdir -p "$DEMO_DIR" "$ROOT/output/e2e"

# 本地模型凭据（不入库）：仅注入当前 shell 未设置的变量；显式环境变量优先。
# SHU_DEMO_OFFLINE=1 时反其道而行：不注入 .env，并清空外壳继承的凭据——
# 否则交互 shell 自带的 OPENAI_API_KEY 等会让"离线 demo"静默装配真实
# provider，请求超时后以错误页失败而不是确定性素材。
CREDENTIAL_VARS=(XUANJI_GENESIS_CONFIG XUANJI_ANTHROPIC_AUTH_TOKEN
    XUANJI_ANTHROPIC_API_KEY XUANJI_ANTHROPIC_MODEL
    ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY ANTHROPIC_MODEL ANTHROPIC_BASE_URL
    XUANJI_OPENAI_API_KEY XUANJI_OPENAI_BASE_URL
    OPENAI_API_KEY OPENAI_BASE_URL)
if [ "${SHU_DEMO_OFFLINE:-0}" = "1" ]; then
    for variable in "${CREDENTIAL_VARS[@]}"; do unset "$variable"; done
elif [ -f "$ROOT/.env" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|\#*) continue ;; esac
        key="${line%%=*}"
        if [ -n "$key" ] && [ -z "${!key:-}" ]; then
            export "$key=${line#*=}"
        fi
    done < "$ROOT/.env"
fi

for command in uv curl python3; do
    command -v "$command" >/dev/null || { echo "!! FAIL: missing $command" >&2; exit 1; }
done
if command -v ss >/dev/null; then
    port_listening() { ss -ltn "( sport = :$1 )" | grep -q LISTEN; }
elif command -v lsof >/dev/null; then
    port_listening() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
else
    echo "!! FAIL: missing ss（或 lsof）" >&2; exit 1
fi
if [ "$WITH_DEVICE" = "1" ]; then
    command -v docker >/dev/null || { echo "!! FAIL: missing docker（或去掉 SHU_WITH_DEVICE=1 走纯浏览器 demo）" >&2; exit 1; }
    PORTS="$HUB_PORT $AGENT_PORT 5900 9222"
else
    PORTS="$HUB_PORT $AGENT_PORT"
fi
for port in $PORTS; do
    if port_listening "$port"; then
        echo "!! FAIL: 端口 $port 已被占用（demo 需要 ${PORTS}）" >&2
        exit 1
    fi
done

CONTAINER_NAME="xuanji-demo-$$"
AGENT_PID=""; SHU_PID=""; SHIM_PID=""; CONTAINER_STARTED=0
stop_pid() {
    local pid="${1:-}" i
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 0
    kill -TERM "$pid" 2>/dev/null || true
    for ((i=0; i<100; i++)); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
    done
    if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null || true; fi
    wait "$pid" 2>/dev/null || true
}
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    if (( CONTAINER_STARTED )); then
        docker stop --time 20 "$CONTAINER_NAME" >/dev/null 2>&1 || true
        docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    fi
    stop_pid "$SHIM_PID"
    stop_pid "$SHU_PID"
    stop_pid "$AGENT_PID"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# 真机形态：首次运行缺镜像/产物时走 docker-build.sh 全量构建（耗时长，提示一次）。
if [ "$WITH_DEVICE" = "1" ]; then
    if ! docker image inspect xuanji-build >/dev/null 2>&1 \
        || ! docker run --pull=never --rm -v xuanji-output:/output xuanji-build \
            bash -c '[ -f /output/images/Image ] && [ -f /output/images/rootfs.ext2 ]' >/dev/null 2>&1; then
        echo ">>> 缺少容器镜像或 QEMU 产物，执行全量构建（首次可能需要数小时）…"
        ./scripts/docker-build.sh
    fi
fi

uv sync --locked --project shu

relay_log() {
    local target="$1" line
    while IFS= read -r line; do
        printf '%s\n' "$line" >> "$target"
    done
}

PYTHONPYCACHEPREFIX="$DEMO_DIR/pycache" PYTHONDONTWRITEBYTECODE=1 SHU_HOST=127.0.0.1 SHU_AGENT_PORT=$AGENT_PORT \
    SHU_ARTIFACT_API_URL=http://127.0.0.1:$HUB_PORT \
    "$ROOT/shu/.venv/bin/xuanji-agent" > >(relay_log "$DEMO_DIR/agent.log") 2>&1 &
AGENT_PID=$!
PYTHONPYCACHEPREFIX="$DEMO_DIR/pycache" PYTHONDONTWRITEBYTECODE=1 \
    SHU_DEMO=1 SHU_HOST=0.0.0.0 SHU_PORT=$HUB_PORT \
    SHU_AGENT_URL=http://127.0.0.1:$AGENT_PORT \
    SHU_DB_PATH="$DB_PATH" \
    SHU_ARTIFACT_BASE_URL="$ARTIFACT_BASE_URL" \
    SHU_IDLE_SECONDS=86400 SHU_MDNS=0 \
    SHU_DEMO_PAGE_FEED=1 \
    "$ROOT/shu/.venv/bin/xuanji-shu" > >(relay_log "$DEMO_DIR/shu.log") 2>&1 &
SHU_PID=$!

ready() {
    local i
    for ((i=0; i<60; i++)); do
        kill -0 "$AGENT_PID" 2>/dev/null && kill -0 "$SHU_PID" 2>/dev/null || return 1
        if curl --max-time 2 -sf http://127.0.0.1:$AGENT_PORT/health >/dev/null \
            && curl --max-time 2 -sf http://127.0.0.1:$HUB_PORT/health >/dev/null; then return 0; fi
        sleep 1
    done
    return 1
}
ready || { echo "!! FAIL: 宿主服务未就绪，见 $DEMO_DIR/{shu,agent}.log" >&2; exit 1; }

WAIT_SECONDS=60
if [ "$WITH_DEVICE" = "1" ]; then
    # 真机形态：容器内 GL/virgl QEMU（与 e2e 27/27 验收同一路径）。实测非 GL
    # 软渲染路径（renderer=gles + plain virtio-gpu）在当前镜像上 Cog 每 ~20s
    # 崩溃重启循环（屏幕停内核 logo、壳页 WS 反复重连），故默认 GL；
    # SHU_QEMU_GL=0 可显式降级（配合 SHU_QEMU_VNC=1 做设备屏观察）。
    WAIT_SECONDS=300
    QEMU_ENV="QEMU_QMP_SOCK=/tmp/xuanji-demo-qmp.sock QEMU_MONITOR_SOCK=/tmp/xuanji-demo-mon.sock QEMU_SERIAL_SOCK=/tmp/xuanji-demo-serial.sock"
    if [ "${SHU_QEMU_GL:-1}" != "0" ]; then
        QEMU_ENV="$QEMU_ENV QEMU_GL=1"
        echo ">>> 设备侧 virgl/GL 已开启（默认，与 e2e 验收同路径）"
        if [ "${SHU_QEMU_VNC:-0}" = "1" ]; then
            echo "!! 提示：GL 与 VNC 显示互斥（run-qemu.sh GL 分支优先），忽略 SHU_QEMU_VNC" >&2
        fi
    else
        if [ "${SHU_QEMU_VNC:-0}" = "1" ]; then
            QEMU_ENV="$QEMU_ENV QEMU_VNC=1"
            echo ">>> 设备屏 VNC 已开启：vnc://127.0.0.1:5900"
        fi
    fi
    KVM_ARGS=()
    if [ -e /dev/kvm ] && [ "${SHU_QEMU_ACCEL:-}" = "kvm" ]; then
        KVM_ARGS=(--device /dev/kvm)
    fi
    # 设备侧 slirp 网关 10.0.2.2 映射到容器 loopback（与 e2e 驱动的 Relay
    # 同一机制）：容器内 127.0.0.1:8000 起轻量 TCP 转发器 →
    # host.docker.internal（宿主网关）→ 宿主 Shu。WS 与制品 URL 同路径，
    # 无需端侧配置。
    INNER_COMMAND="python3 -c '
import socket, threading

def pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass

server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind((\"127.0.0.1\", 8000))
server.listen(64)
while True:
    client, _ = server.accept()
    try:
        remote = socket.create_connection((\"host.docker.internal\", 8000), timeout=5)
    except OSError:
        client.close()
        continue
    threading.Thread(target=pipe, args=(client, remote), daemon=True).start()
    threading.Thread(target=pipe, args=(remote, client), daemon=True).start()
' & $QEMU_ENV ./scripts/run-qemu.sh /output/images"
    CONTAINER_STARTED=1
    docker run --pull=never --rm --init --name "$CONTAINER_NAME" \
        ${KVM_ARGS[@]+"${KVM_ARGS[@]}"} \
        --add-host=host.docker.internal:host-gateway \
        -e FORCE_UNSAFE_CONFIGURE=1 \
        -v "$ROOT":/work -v xuanji-output:/output -w /work \
        -p 5900:5900 -p 9222:9222 \
        xuanji-build bash -c "$INNER_COMMAND" \
        > "$DEMO_DIR/qemu.log" 2>&1 &
    CONTAINER_PID=$!
    KEEPALIVE_PID="$CONTAINER_PID"
    echo ">>> 真机形态：等待 QEMU 设备注册…（TCG 冷启动约 1-3 分钟）"
else
    # 浏览器形态：demo 虚拟设备 shim（纯 stdlib，hello/ack/心跳与真实设备
    # 同协议），生成管线与 viewer 镜像原样可用。
    python3 "$ROOT/scripts/demo_device.py" \
        --url ws://127.0.0.1:$HUB_PORT/ws/v1 --device-id demo-browser \
        > >(relay_log "$DEMO_DIR/demo-device.log") 2>&1 &
    SHIM_PID=$!
    KEEPALIVE_PID="$SHIM_PID"
    echo ">>> 浏览器形态：demo 虚拟设备 shim 启动中…"
fi

# 等设备注册上线。
DEVICE_ID=""
for _ in $(seq 1 "$WAIT_SECONDS"); do
    if [ "$WITH_DEVICE" = "1" ] && ! kill -0 "$CONTAINER_PID" 2>/dev/null; then
        echo "!! FAIL: QEMU 容器已退出，见 $DEMO_DIR/qemu.log" >&2
        exit 1
    fi
    if [ -n "$SHIM_PID" ] && ! kill -0 "$SHIM_PID" 2>/dev/null; then
        echo "!! FAIL: demo 进程已退出，见 $DEMO_DIR/ 日志" >&2
        exit 1
    fi
    DEVICE_ID="$(curl --max-time 2 -sf http://127.0.0.1:$HUB_PORT/v1/devices 2>/dev/null \
        | python3 -c 'import json,sys
devices = json.load(sys.stdin)["devices"]
online = [d["device_id"] for d in devices if d["online"]]
print(online[0] if online else "")' 2>/dev/null || true)"
    [ -n "$DEVICE_ID" ] && break
    sleep 1
done
if [ -z "$DEVICE_ID" ]; then
    echo "!! FAIL: 设备 ${WAIT_SECONDS}s 内未上线，见 $DEMO_DIR/ 日志" >&2
    exit 1
fi
echo ">>> 设备已上线：$DEVICE_ID"

# 欢迎页（壳层快照；PageView 生成页由浏览器请求触发）。
EVENT_ID="$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
curl --max-time 5 -sf -o /dev/null -X POST \
    "http://127.0.0.1:$HUB_PORT/v1/devices/$DEVICE_ID/surfaces/main/present" \
    -H 'Content-Type: application/json' \
    -d "{
      \"event_id\": \"$EVENT_ID\",
      \"session_id\": \"demo-welcome\",
      \"display\": \"on\",
      \"ui\": {
        \"surfaceId\": \"main\",
        \"catalogId\": \"xuanji/display@1\",
        \"components\": [
          {\"id\": \"notice\", \"component\": {\"type\": \"TextPanel\",
           \"text\": \"璇玑 Demo 就绪：在浏览器 http://127.0.0.1:$HUB_PORT/demo 输入需求生成页面\"}}
        ],
        \"dataModel\": {}
      }
    }" || echo ">> 欢迎页下发失败（不阻断 demo）" >&2

# 模型配置检查：首次运行通常没有 .env。未配置时明确告知将走离线确定性
# 生成，并给出最短配置路径，避免“发了请求却不知道为何没调用模型”。
MODEL_MODE="已配置（不可用时自动回退离线）"
MODEL_MISSING=0
if [ "${SHU_DEMO_OFFLINE:-0}" = "1" ]; then
    MODEL_MODE="强制离线（SHU_DEMO_OFFLINE=1）：确定性模板生成"
elif [ -z "${XUANJI_GENESIS_CONFIG:-}" ] \
    && [ -z "${XUANJI_ANTHROPIC_AUTH_TOKEN:-}${ANTHROPIC_AUTH_TOKEN:-}" ] \
    && [ -z "${XUANJI_ANTHROPIC_API_KEY:-}${ANTHROPIC_API_KEY:-}" ] \
    && [ -z "${XUANJI_OPENAI_API_KEY:-}${OPENAI_API_KEY:-}" ]; then
    MODEL_MODE="未配置：离线确定性生成（内置卡片/页面模板）"
    MODEL_MISSING=1
fi
if [ "$MODEL_MISSING" = "1" ]; then
    echo "--------------------------------------------------------------"
    echo "  未检测到模型凭据，demo 将以离线确定性模式运行。"
    echo "  订餐卡/订单卡/页面/三维工作台等请求仍会上屏，内容来自内置模板。"
    echo "  启用真实模型生成：在仓库根目录创建 .env（每行一个 KEY=VALUE）："
    echo "    XUANJI_ANTHROPIC_AUTH_TOKEN=<token>   # 或 ANTHROPIC_AUTH_TOKEN"
    echo "    XUANJI_ANTHROPIC_API_KEY=<key>       # 或 ANTHROPIC_API_KEY"
    echo "    XUANJI_ANTHROPIC_BASE_URL=<网关地址>  # 可选，Anthropic 兼容网关"
    echo "    XUANJI_ANTHROPIC_MODEL=<模型名>       # 可选"
    echo "  也可设置 XUANJI_GENESIS_CONFIG=<本地 Genesis 配置路径>。"
    echo "  保存后 Ctrl-C 结束当前 demo，重新 make demo 即可生效。"
    echo "--------------------------------------------------------------"
fi

echo
echo "=============================================================="
echo "  璇玑 Demo 已就绪"
if [ "$WITH_DEVICE" = "1" ]; then
    echo "  形态：        真实 QEMU 设备（容器内 GL/virgl）"
else
    echo "  形态：        纯浏览器（虚拟设备 shim，无需 Docker/QEMU）"
fi
echo "  浏览器体验：  http://127.0.0.1:$HUB_PORT/demo"
echo "  模型：        ${MODEL_MODE}"
if [ "$WITH_DEVICE" = "1" ] && [ "${SHU_QEMU_GL:-1}" = "0" ] && [ "${SHU_QEMU_VNC:-0}" = "1" ]; then
    echo "  设备屏(VNC)： vnc://127.0.0.1:5900"
fi
echo "  数据库：      ${DB_PATH}（跨次运行持久）"
echo "  退出：        Ctrl-C（自动清理设备/宿主服务）"
echo "=============================================================="
echo

# 前台常驻：设备（QEMU 容器或 shim）退出或被杀时结束。
wait "$KEEPALIVE_PID" || rc=$?
if [ "${rc:-0}" -ne 0 ]; then
    echo ">> demo 设备退出（rc=${rc:-0}），demo 结束" >&2
fi
exit "${rc:-0}"
