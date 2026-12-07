#!/usr/bin/env bash
# G1 无模型全链路冒烟：离线 Agent 页面命令 → 枢侧制品发布 → PageView 切换。
#
# 不需要任何模型凭据：agent 以离线确定性运行时启动，输入命中页面命令
# （3d/页面/demo/演示/立方体）时发布内置 WebGL 演示页并回引 artifact_request。
# 本脚本验证：设备注册 → 输入 → 决策 → 制品内容服务 → surface.switch(PageView)，
# 以及普通文本输入不受页面命令影响。真机（WPE/QEMU）iframe 渲染验证见
# scripts/e2e-shu.sh 的 page_case。
#
# 浏览器上屏（可选，人工确认渲染效果）：
#   壳页面: http://127.0.0.1:8088/?ws=ws://127.0.0.1:8000/ws/v1&device=smoke-page
#   制品直开: http://127.0.0.1:8000/artifacts/demo-page/v1
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd -P)"
STATE="$(mktemp -d "$ROOT/output/smoke-page.XXXXXX")"
mkdir -p "$STATE/artifacts"
AGENT_PID=""; SHU_PID=""
stop_pid() {
    local pid="${1:-}" i
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 0
    kill -TERM "$pid" 2>/dev/null || true
    for ((i=0; i<50; i++)); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
    done
    kill -KILL "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
}
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    stop_pid "$SHU_PID"; stop_pid "$AGENT_PID"
    if (( rc == 0 )); then rm -rf "$STATE"; else printf '产物：%s\n' "$STATE"; fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for port in 8000 8001; do
    if ss -ltn "( sport = :$port )" | grep -q LISTEN; then
        printf '!! FAIL: 端口 %s 已被占用\n' "$port" >&2; exit 1
    fi
done
uv sync --locked --project shu

# 强制离线模式：冒烟验证的是无模型凭据下的页面命令全链路；宿主 shell
# 可能残留 OPENAI/ANTHROPIC 凭据（未充值或端点不通时只会超时 503）。
# 不清凭据则 provider_from_env 会配置真实模型而非离线 fallback。
unset XUANJI_GENESIS_CONFIG XUANJI_ANTHROPIC_AUTH_TOKEN ANTHROPIC_AUTH_TOKEN \
      XUANJI_ANTHROPIC_API_KEY ANTHROPIC_API_KEY \
      XUANJI_OPENAI_API_KEY OPENAI_API_KEY

PYTHONPYCACHEPREFIX="$STATE/pycache" PYTHONDONTWRITEBYTECODE=1 SHU_HOST=127.0.0.1 SHU_AGENT_PORT=8001 \
    "$ROOT/shu/.venv/bin/xuanji-agent" > "$STATE/agent.log" 2>&1 &
AGENT_PID=$!
PYTHONPYCACHEPREFIX="$STATE/pycache" PYTHONDONTWRITEBYTECODE=1 SHU_HOST=127.0.0.1 SHU_PORT=8000 \
    SHU_AGENT_URL=http://127.0.0.1:8001 SHU_DB_PATH="$STATE/shu.db" SHU_IDLE_SECONDS=3600 \
    SHU_MDNS=0 SHU_ARTIFACT_DIR="$STATE/artifacts" SHU_ARTIFACT_BASE_URL=http://127.0.0.1:8000 \
    "$ROOT/shu/.venv/bin/xuanji-shu" > "$STATE/shu.log" 2>&1 &
SHU_PID=$!

ready() {
    for ((i=0; i<60; i++)); do
        kill -0 "$AGENT_PID" 2>/dev/null && kill -0 "$SHU_PID" 2>/dev/null || return 1
        curl --max-time 2 -sf http://127.0.0.1:8001/health >/dev/null 2>&1 \
            && curl --max-time 2 -sf http://127.0.0.1:8000/health >/dev/null 2>&1 && return 0
        sleep 1
    done
    return 1
}
ready || { printf '!! FAIL: 宿主服务未就绪\n  agent: %s\n  shu: %s\n' \
    "$(tail -5 "$STATE/agent.log")" "$(tail -5 "$STATE/shu.log")" >&2; exit 1; }

"$ROOT/shu/.venv/bin/python" - <<'PY'
import json
import urllib.request
import urllib.error

import websockets.sync.client

DEVICE = {"device_id": "smoke-page", "boot_id": "smoke-boot"}
URI = "ws://127.0.0.1:8000/ws/v1"


def get(url):
    request = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def require(condition, message):
    if not condition:
        raise AssertionError(message)


ws = websockets.sync.client.connect(URI, open_timeout=10)
ws.send(json.dumps({"type": "device.hello", **DEVICE, "role": "kiosk",
                    "protocol_ver": 1, "surfaces": ["main"],
                    "input_sources": ["touch"], "capabilities": ["touch"]}))
ready = json.loads(ws.recv(timeout=10))
require(ready["type"] == "device.ready", f"expected device.ready: {ready}")

# 1) 页面命令 → 离线 Agent 决策 → 制品发布 → PageView 切换
ws.send(json.dumps({"type": "input.event", "event_id": "e1", "input_seq": 1,
                    **DEVICE, "surface_id": "main", "text": "画一个 3D 演示页面"}))
switch = json.loads(ws.recv(timeout=30))
require(switch["type"] == "surface.switch", f"expected surface.switch: {switch}")
column = switch["ui"]
require(column["component"] == "Column" and len(column["children"]) == 2,
        f"unexpected page switch ui: {column}")
page_node = column["children"][1]
require(page_node["component"] == "PageView", f"expected PageView: {page_node}")
src = page_node["props"]["src"]
require("/artifacts/demo-page/v" in src, f"unexpected artifact src: {src}")

status, body = get(src)
require(status == 200 and b"webgl" in body.lower(),
        f"artifact content unavailable: HTTP {status}")

# 2) 幂等：同内容固定制品版本，重复请求不产生新版本
version = int(src.rsplit("/v", 1)[1])
ws.send(json.dumps({"type": "input.event", "event_id": "e2", "input_seq": 2,
                    **DEVICE, "surface_id": "main", "text": "再来一个 demo"}))
switch2 = json.loads(ws.recv(timeout=30))
require(switch2["ui"]["children"][1]["props"]["src"].endswith(f"/v{version}"),
        f"repeated command must reuse artifact version: {switch2}")

# 3) 普通文本不受页面命令影响，仍是确定性回显
ws.send(json.dumps({"type": "input.event", "event_id": "e3", "input_seq": 3,
                    **DEVICE, "surface_id": "main", "text": "你好"}))
echo = json.loads(ws.recv(timeout=30))
require(echo["type"] == "surface.switch"
        and echo["ui"]["component"] == "TextPanel"
        and echo["ui"]["props"]["text"] == "你好",
        f"plain text must stay echo: {echo}")

ws.close()
print("smoke-page PASS：输入→离线决策→制品发布→PageView 切换→内容服务 全链路通过")
print(f"  制品: {src}（HTTP 200，WebGL 演示页）")
print("  浏览器上屏: http://127.0.0.1:8088/?ws=ws://127.0.0.1:8000/ws/v1&device=smoke-page"
      " （需本地 httpd；或直接打开制品 URL）")
PY
printf 'smoke-page 完成\n'
