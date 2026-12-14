#!/usr/bin/env bash
# 宿主 Shu + Agent ↔ 两个真实 QEMU：1v1、基线、双屏一态、随机在线路由。
# 仅消费已有镜像；不运行 Buildroot/rootfs 构建。产物保留，临时 DB/盘回收。
# 可选加速/资源档位（默认验收基线 tcg/4vCPU/1024MiB）：
#   SHU_QEMU_ACCEL=kvm|tcg|hvf   Linux CI 用 kvm（宿主 /dev/kvm 自动透传）
#   SHU_QEMU_SMP=N               每台 vCPU 数（TCG 下 2 常比 4 快）
#   SHU_QEMU_MEMORY_MIB=N        每台内存
#   SHU_SOAK_SECONDS=0           缩短 soak 迭代
#   SHU_THREE_ONLY=1             单 QEMU：仅 three.js 引擎/样机链路
#   SHU_PAGE_GEN_ONLY=1          单 QEMU：真实模型页面生成 → 制品 → PageView
#                                （默认要求真实模型；离线 demo 需 SHU_AGENT_REQUIRED=0）
#   SHU_WORKBENCH_GEN=1          单 QEMU：模型生成三维工作台，再生成修改版
#                                （两轮都要求新制品 + 引擎引用 + 上屏/拖动）
#   SHU_PAGE_CARD_GEN=1          单 QEMU：请求域卡片 → 受信卡片模板页面
#                                （零引擎；真实模型要求 page_kind=card，
#                                离线需 SHU_AGENT_REQUIRED=0）
#   SHU_SINGLE_ONLY=1            单 QEMU 完整链路：独立链路/resync/baseline/
#                                soak/页面上屏/A2UI 官方载荷/three（无双屏用例）
#   SHU_QEMU_GL=1|0              默认 1：virgl/GLES（WebGL2，3D 验收）；
#                                0 = 软件渲染（保留给纯协议回归/CI 低配）
#   SHU_GL_DISPLAY=auto|gtk,gl=on|egl-headless  GL 显示后端（默认自动）
#   SHU_XVFB_SCREEN=1280x800x24  自管 Xvfb 的屏幕尺寸（须与基线分辨率一致）
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd -P)"
THREE_ONLY="${SHU_THREE_ONLY:-0}"
PAGE_GEN_ONLY="${SHU_PAGE_GEN_ONLY:-0}"
WORKBENCH_GEN="${SHU_WORKBENCH_GEN:-0}"
CARD_GEN="${SHU_PAGE_CARD_GEN:-0}"
SINGLE_ONLY="${SHU_SINGLE_ONLY:-0}"
A2UI_SDK_ONLY="${SHU_A2UI_SDK_ONLY:-0}"
# three 视觉验证不经过模型；未显式要求时允许离线 Agent。
# pagegen 默认需要真实模型（离线时走确定性 demo 页，需显式 SHU_AGENT_REQUIRED=0）。
if { [ "$THREE_ONLY" = "1" ] || [ "$A2UI_SDK_ONLY" = "1" ]; } && [ -z "${SHU_AGENT_REQUIRED+x}" ]; then
    SHU_AGENT_REQUIRED=0
fi
# 本地模型凭据（不入库）：根目录 .env（KEY=VALUE 每行一条，# 为注释）。
# 仅注入当前 shell 未设置的变量——显式环境变量优先；离线运行
# （SHU_AGENT_REQUIRED=0）不注入，保持确定性离线路径。
ENV_FILE="$ROOT/.env"
if [ "${SHU_AGENT_REQUIRED:-1}" != "0" ] && [ -f "$ENV_FILE" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|\#*) continue ;; esac
        key="${line%%=*}"
        if [ -n "$key" ] && [ -z "${!key:-}" ]; then
            export "$key=${line#*=}"
        fi
    done < "$ENV_FILE"
fi
if [ "${SHU_AGENT_REQUIRED:-1}" = "0" ]; then
    # 确定性离线路径：外壳继承的凭据变量同样必须清空——.env 不注入
    # 并不够（交互 shell 可能自带 OPENAI_API_KEY 等），否则"离线"运行
    # 会静默装配真实 provider，请求超时后以错误页失败而不是确定性
    # demo 素材。XUANJI_* 与标准名一并清理。
    unset XUANJI_GENESIS_CONFIG \
          XUANJI_ANTHROPIC_AUTH_TOKEN XUANJI_ANTHROPIC_API_KEY \
          XUANJI_ANTHROPIC_MODEL ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY \
          ANTHROPIC_MODEL ANTHROPIC_BASE_URL \
          XUANJI_OPENAI_API_KEY XUANJI_OPENAI_BASE_URL \
          OPENAI_API_KEY OPENAI_BASE_URL
fi
case "${SHU_AGENT_REQUIRED:-1}" in
    0) ;;
    1)
        # Presence only: no profile/credential discovery or secret logging.
        if [[ -z "${XUANJI_GENESIS_CONFIG:-}" &&
              -z "${XUANJI_ANTHROPIC_AUTH_TOKEN:-}" && -z "${ANTHROPIC_AUTH_TOKEN:-}" &&
              -z "${XUANJI_ANTHROPIC_API_KEY:-}" && -z "${ANTHROPIC_API_KEY:-}" &&
              -z "${XUANJI_OPENAI_API_KEY:-}" && -z "${OPENAI_API_KEY:-}" ]]; then
            printf '!! FAIL: SHU_AGENT_REQUIRED=1 需要显式模型凭据环境变量、XUANJI_GENESIS_CONFIG 或根目录 .env；禁止 provider fallback\n' >&2
            exit 1
        fi
        ;;
    *) printf '!! FAIL: SHU_AGENT_REQUIRED 必须为 0 或 1\n' >&2; exit 1 ;;
esac
mkdir -p "$ROOT/output/e2e"
if [ "$THREE_ONLY" = "1" ]; then E2E_PREFIX=three
elif [ "$PAGE_GEN_ONLY" = "1" ]; then E2E_PREFIX=pagegen
elif [ "$WORKBENCH_GEN" = "1" ]; then E2E_PREFIX=wbgen
elif [ "$SINGLE_ONLY" = "1" ]; then E2E_PREFIX=single
elif [ "$A2UI_SDK_ONLY" = "1" ]; then E2E_PREFIX=a2uisdk
else E2E_PREFIX=dual; fi
ARTIFACTS="${SHU_ARTIFACTS:-$(mktemp -d "$ROOT/output/e2e/${E2E_PREFIX}.XXXXXX")}"
mkdir -p "$ARTIFACTS"
ARTIFACTS="$(cd "$ARTIFACTS" && pwd -P)"
case "$ARTIFACTS" in
    "$ROOT"/*) CONTAINER_ARTIFACTS="/work/${ARTIFACTS#"$ROOT"/}" ;;
    *) printf '!! FAIL: SHU_ARTIFACTS 必须位于工作区内（现有 /work bind mount）\n' >&2; exit 1 ;;
esac
STATE_DIR="$(mktemp -d "$ARTIFACTS/.state.XXXXXXXXXX")"
AGENT_PID=""; SHU_PID=""; DB_READ_PID=""; DRIVER_PID=""; CONTAINER_STARTED=0
CONTAINER_NAME="xuanji-e2e-$(basename "$STATE_DIR" | tr -cd 'a-zA-Z0-9')-$$"
AGENT_LOG="$ARTIFACTS/agent.log"
SHU_LOG="$ARTIFACTS/shu.log"
IDLE="${SHU_IDLE_SECONDS:-3600}"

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
        docker stop --time 30 "$CONTAINER_NAME" >/dev/null 2>&1 || true
        docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    fi
    stop_pid "$DRIVER_PID"
    stop_pid "$DB_READ_PID"
    stop_pid "$SHU_PID"
    stop_pid "$AGENT_PID"
    # 保存服务真源作为产物；服务关闭后再复制，WAL 同时保存以便失败排查。
    local file
    for file in "$STATE_DIR"/shu.db*; do
        if [[ -f "$file" ]]; then
            cp "$file" "$ARTIFACTS/$(basename "$file")" || true
        fi
    done
    rm -rf -- "$STATE_DIR"
    printf '\n产物：%s\n' "$ARTIFACTS"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
SHU_DB="$(mktemp "$STATE_DIR/shu.db.XXXXXXXXXX")"
# 使用固定 basename 便于保存诊断，mktemp 已原子占有父目录内文件。
mv "$SHU_DB" "$STATE_DIR/shu.db"
SHU_DB="$STATE_DIR/shu.db"

# 宿主侧只读 DB 读端：容器直读绑定挂载上的 DB 会与提交竞争（WAL -shm 不
# 一致 / DELETE 原地改写导致撕裂页）。宿主读端与写端同锁域，读取一致；
# 容器经 host.docker.internal 访问，端口随机、token 每次生成。
DB_READ_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
DB_READ_PORT_FILE="$STATE_DIR/db-read.port"
SHU_DB_PATH="$SHU_DB" SHU_DB_READ_TOKEN="$DB_READ_TOKEN" \
    "$ROOT/shu/.venv/bin/python" "$ROOT/scripts/e2e-shu-db-read.py" \
    > "$DB_READ_PORT_FILE" 2> "$ARTIFACTS/db-read.log" &
DB_READ_PID=$!
for _ in $(seq 1 100); do
    [ -s "$DB_READ_PORT_FILE" ] && break
    kill -0 "$DB_READ_PID" 2>/dev/null || break
    sleep 0.1
done
DB_READ_PORT="$(head -n 1 "$DB_READ_PORT_FILE" 2>/dev/null || true)"
case "$DB_READ_PORT" in
    ''|*[!0-9]*) printf '!! FAIL: DB 只读服务未启动（见 %s/db-read.log）\n' "$ARTIFACTS" >&2; exit 1 ;;
esac

for command in uv curl docker python3; do
    command -v "$command" >/dev/null || { printf '!! FAIL: missing %s\n' "$command" >&2; exit 1; }
done
# 端口占用预检：Linux 用 ss，macOS 无 ss 时回退 lsof（同一判定语义）
if command -v ss >/dev/null; then
    port_listening() { ss -ltn "( sport = :$1 )" | grep -q LISTEN; }
elif command -v lsof >/dev/null; then
    port_listening() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
else
    printf '!! FAIL: missing ss（或 lsof）\n' >&2; exit 1
fi
for port in 8000 8001; do
    if port_listening "$port"; then
        printf '!! FAIL: 端口 %s 已被占用\n' "$port" >&2; exit 1
    fi
done
# docker-build.sh 会在镜像缺失时构建容器镜像；验收拒绝走该隐式构建路径。
DOCKER_IMAGE_ID="$(docker image inspect --format '{{.Id}}' xuanji-build)"
[[ "$DOCKER_IMAGE_ID" =~ ^sha256:[0-9a-f]{64}$ ]] || {
    printf '!! FAIL: 无法确定实际 Docker image ID\n' >&2; exit 1;
}
printf '%s\n' "$DOCKER_IMAGE_ID" > "$ARTIFACTS/docker-image-id.txt"
# 容器→宿主的 db-read 端口可达性探测：部分宿主防火墙只放行固定端口，
# host.docker.internal（host-gateway）到随机高位端口会被拦截，driver 的
# urlopen 只能等超时。不可达时不传 SHU_DB_READ_URL，driver 回退为容器内
# 直读——本脚本强制 Shu 使用 DELETE journal 模式，绑定挂载上的只读直读
# 在该模式下与宿主写端共享同内核文件锁，不会观察到撕裂页（WAL 才会）。
DB_READ_PROBE_LOG="$ARTIFACTS/db-read-probe.log"
DB_READ_PROBE="$(docker run --pull=never --rm \
    --add-host=host.docker.internal:host-gateway "$DOCKER_IMAGE_ID" \
    bash -c "timeout 4 bash -c 'cat < /dev/tcp/host.docker.internal/$DB_READ_PORT' \
    && echo REACHABLE" 2>"$DB_READ_PROBE_LOG" | tail -n 1 || true)"
if [ "$DB_READ_PROBE" != "REACHABLE" ]; then
    printf '>> 宿主 db-read 端口容器侧不可达（见 %s），回退容器内直读 DELETE 模式 DB\n' "$DB_READ_PROBE_LOG"
    DB_READ_URL_ARG=()
    DB_READ_TOKEN_ARG=()
else
    DB_READ_URL_ARG=("SHU_DB_READ_URL=http://host.docker.internal:$DB_READ_PORT")
    DB_READ_TOKEN_ARG=("SHU_DB_READ_TOKEN=$DB_READ_TOKEN")
fi
CONTAINER_MANIFEST=""
if [[ -n "${SHU_BASELINE_MANIFEST:-}" ]]; then
    # Copy explicitly selected reports into the existing bind mount (also
    # supports a clean checkout with a manifest kept outside the repository).
    cp -- "$SHU_BASELINE_MANIFEST" "$ARTIFACTS/baseline-manifest.input.json"
    CONTAINER_MANIFEST="$CONTAINER_ARTIFACTS/baseline-manifest.input.json"
fi
[[ -d buildroot/.git ]] || { printf '!! FAIL: 需要已有 Buildroot checkout\n' >&2; exit 1; }
if docker container inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    printf '!! FAIL: 自有容器名冲突\n' >&2; exit 1
fi
uv sync --locked --project shu
# Snapshot source bytes before either host service starts; import only, no main.
"$ROOT/shu/.venv/bin/python" - "$ROOT" "$ARTIFACTS" <<'PY'
import importlib.util
import json
from pathlib import Path
import sys
root, artifacts = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("e2e_source_snapshot", root / "scripts/e2e-shu-driver.py")
driver = importlib.util.module_from_spec(spec)
# Python 3.12 的 @dataclass KW_ONLY 检查按 __module__ 回查 sys.modules。
sys.modules[spec.name] = driver
spec.loader.exec_module(driver)
(artifacts / "source-start.json").write_text(json.dumps(driver.source_identities(root), sort_keys=True) + "\n")
PY
# 宿主日志逐行“追加并关闭”写入共享目录：Docker Desktop 绑定挂载在写端长期
# 持有文件句柄时，容器读端看不到追加内容（实测直到 close 才可见），而驱动
# 在容器内以 10s 轮询 agent.log/shu.log 作为 Agent 证据；逐行 open/append/
# close 则立即可见（已实测）。
relay_log() {
    local target="$1" line
    while IFS= read -r line; do
        printf '%s\n' "$line" >> "$target"
    done
}
# 直接启动 venv entrypoint，$! 就是服务 PID，不遗留 uv 的子进程。
# A fresh cache prefix also prevents reading stale timestamp/size .pyc files.
PYTHONPYCACHEPREFIX="$STATE_DIR/pycache" PYTHONDONTWRITEBYTECODE=1 SHU_HOST=127.0.0.1 SHU_AGENT_PORT=8001 \
    "$ROOT/shu/.venv/bin/xuanji-agent" > >(relay_log "$AGENT_LOG") 2>&1 &
AGENT_PID=$!
start_shu() {
    # DELETE 日志而非 WAL：驱动在容器内以只读连接直读宿主写入的 DB 文件，
    # WAL 的 -shm 共享内存索引在 Docker Desktop 绑定挂载上跨宿主/容器不
    # 一致——提交后容器侧可能长期读到上一次 checkpoint 的旧快照（实测：
    # 提交 B 后 12 秒仍只看到 A），导致 present 后立即校验持久化时误判。
    # 制品 URL 必须用 guest 可达的 slirp 网关地址；默认 127.0.0.1 会让
    # PageView 指向 guest 自己的 loopback，模型生成页永远加载不到。
    PYTHONPYCACHEPREFIX="$STATE_DIR/pycache" PYTHONDONTWRITEBYTECODE=1 SHU_HOST=0.0.0.0 SHU_PORT=8000 SHU_AGENT_URL=http://127.0.0.1:8001 \
    SHU_DB_PATH="$SHU_DB" SHU_DB_JOURNAL_MODE=DELETE SHU_ARTIFACT_BASE_URL=http://10.0.2.2:8000 SHU_IDLE_SECONDS="$IDLE" SHU_MDNS=0 \
        "$ROOT/shu/.venv/bin/xuanji-shu" > >(relay_log "$SHU_LOG") 2>&1 &
    SHU_PID=$!
}
ready() {
    local i
    for ((i=0; i<60; i++)); do
        kill -0 "$AGENT_PID" 2>/dev/null && kill -0 "$SHU_PID" 2>/dev/null || return 1
        if curl --max-time 2 -sf http://127.0.0.1:8001/health >/dev/null \
            && curl --max-time 2 -sf http://127.0.0.1:8000/health >/dev/null; then return 0; fi
        sleep 1
    done
    return 1
}
start_shu
ready || { printf '!! FAIL: 宿主服务未就绪，见产物日志\n' >&2; exit 1; }

# 显式传入参数，printf %q 保持路径/环境值的 shell quoting。
DRIVER_COMMAND=""
printf -v DRIVER_COMMAND '%q ' env \
    "SHU_DOCKER_IMAGE_ID=$DOCKER_IMAGE_ID" \
    "SHU_BASELINE_MANIFEST=$CONTAINER_MANIFEST" \
    "SHU_DB_PATH=/work/${SHU_DB#"$ROOT"/}" \
    ${DB_READ_URL_ARG[@]+"${DB_READ_URL_ARG[@]}"} \
    ${DB_READ_TOKEN_ARG[@]+"${DB_READ_TOKEN_ARG[@]}"} \
    "SHU_ARTIFACTS=$CONTAINER_ARTIFACTS" \
    "SHU_HOST_TARGET=${SHU_HOST_TARGET:-host.docker.internal:8000}" \
    "SHU_IMAGES=${SHU_IMAGES:-/output/images}" \
    "SHU_IDLE_SECONDS=$IDLE" \
    "SHU_SOAK_SECONDS=${SHU_SOAK_SECONDS:-15}" \
    "SHU_E2E_TIMEOUT=${SHU_E2E_TIMEOUT:-180}" \
    "SHU_AGENT_REQUIRED=${SHU_AGENT_REQUIRED:-1}" \
    "SHU_THREE_ONLY=$THREE_ONLY" \
    "SHU_PAGE_GEN_ONLY=$PAGE_GEN_ONLY" \
    "SHU_WORKBENCH_GEN=$WORKBENCH_GEN" \
    "SHU_PAGE_CARD_GEN=$CARD_GEN" \
    "SHU_SINGLE_ONLY=$SINGLE_ONLY" \
    "SHU_A2UI_SDK_ONLY=$A2UI_SDK_ONLY" \
    "SHU_QEMU_GL=${SHU_QEMU_GL:-1}" \
    "SHU_GL_DISPLAY=${SHU_GL_DISPLAY:-auto}" \
    "SHU_XVFB_SCREEN=${SHU_XVFB_SCREEN:-1280x800x24}" \
    "SHU_RESTART_CHECKS=${SHU_RESTART_CHECKS:-0}" \
    "SHU_RESTART_SERVICE=${SHU_RESTART_SERVICE:-0}" \
    "SHU_GUEST_DIAGNOSTICS_PATH=${SHU_GUEST_DIAGNOSTICS_PATH:-/run/xuanji/diagnostics.json}"
for instance in 1 2; do
    for option in SERIAL QMP VNC; do
        variable="SHU_QEMU_${instance}_${option}"
        # bash 3.2 兼容（macOS 系统 bash 无 [[ -v ]]）：间接展开判 set
        if [ -n "${!variable+x}" ]; then
            printf -v argument '%q ' "$variable=${!variable}"
            DRIVER_COMMAND+="$argument"
        fi
    done
done
# 加速/资源档位（可选）：Linux CI 用 SHU_QEMU_ACCEL=kvm；TCG 下可降 smp
# 减少多 VM 争抢。仅在显式设置时透传，默认仍为验收基线 tcg/4/1024。
for variable in SHU_QEMU_ACCEL SHU_QEMU_SMP SHU_QEMU_MEMORY_MIB \
                SHU_PAGE_CARD_REQUEST \
                SHU_WORKBENCH_REQUEST SHU_WORKBENCH_MODIFY_REQUEST \
                SHU_WORKBENCH_SPEC_FILE; do
    if [ -n "${!variable+x}" ]; then
        printf -v argument '%q ' "$variable=${!variable}"
        DRIVER_COMMAND+="$argument"
    fi
done
# 兜底：宿主上其余所有 SHU_* 变量自动透传进容器。driver 约定只读 SHU_
# 前缀配置（契约由 shu/tests/test_e2e_env_contract.py 锁定），多传无害；
# 显式白名单先行（含 /work、/output 路径翻译的内部变量），此处跳过命令行
# 中已出现的键，避免宿主原值覆盖翻译后的容器内路径。新增 driver 参数
# 不再需要两处同步维护白名单——漏转发的静默回退默认值曾让模型照默认
# 请求生成了错误场景（SHU_WORKBENCH_REQUEST 未透传，2026-12-07）。
for key in $(env | sed -n 's/^\(SHU_[A-Za-z0-9_]*\)=.*/\1/p' | sort -u); do
    if [[ "$DRIVER_COMMAND" != *" $key="* ]]; then
        printf -v argument '%q ' "$key=${!key}"
        DRIVER_COMMAND+="$argument"
    fi
done
DRIVER_COMMAND+='python3 /work/scripts/e2e-shu-driver.py'
printf '>>> 双 QEMU 验收启动；日志：%s/driver.log\n' "$ARTIFACTS"
CONTAINER_STARTED=1
# Linux 宿主存在 /dev/kvm 时透传，配合 SHU_QEMU_ACCEL=kvm 才能生效；
# macOS 无嵌套 KVM，保持空数组（bash 3.2 下用 + 展开规避 set -u）。
KVM_ARGS=()
[ -e /dev/kvm ] && KVM_ARGS=(--device /dev/kvm)
# Run the inspected immutable ID, not a mutable tag or implicit build path.
docker run --pull=never --rm --init --name "$CONTAINER_NAME" \
    --add-host=host.docker.internal:host-gateway \
    ${KVM_ARGS[@]+"${KVM_ARGS[@]}"} \
    -e FORCE_UNSAFE_CONFIGURE=1 -v "$ROOT":/work \
    -v "${OUTPUT_VOLUME:-xuanji-output}":/output -w /work \
    "$DOCKER_IMAGE_ID" bash -c "$DRIVER_COMMAND" \
    </dev/null > "$ARTIFACTS/driver.log" 2>&1 &
DRIVER_PID=$!
# 可选真实 Shu 重启握手；只终止/重启本脚本持有的服务 PID，DB 不变。
while kill -0 "$DRIVER_PID" 2>/dev/null; do
    if [[ "${SHU_RESTART_SERVICE:-0}" == 1 && -f "$ARTIFACTS/restart.request" ]]; then
        token="$(<"$ARTIFACTS/restart.request")"
        rm -- "$ARTIFACTS/restart.request"
        stop_pid "$SHU_PID"
        SHU_PID=""
        start_shu
        ready || { printf '!! FAIL: Shu 重启失败\n' >&2; exit 1; }
        printf '%s' "$token" > "$ARTIFACTS/restart.done"
    fi
    sleep 1
done
rc=0
wait "$DRIVER_PID" || rc=$?
DRIVER_PID=""
if (( rc != 0 )); then
    printf '!! FAIL: 双 QEMU 验收退出 %s；见 %s/driver.log 和 baseline.json\n' "$rc" "$ARTIFACTS" >&2
    exit "$rc"
fi
# 不再沿用单设备 display=off 终态断言；以驱动完整结构化报告为准。
python3 - "$ARTIFACTS/baseline.json" "$ROOT/scripts/e2e-baseline.json" "$THREE_ONLY" "$PAGE_GEN_ONLY" "$WORKBENCH_GEN" "$SINGLE_ONLY" "$A2UI_SDK_ONLY" "$CARD_GEN" <<'PY'
import hashlib
import json
import sys
from pathlib import Path
report = json.loads(Path(sys.argv[1]).read_text())
assert report["result"] == "passed", report
spec = json.loads(Path(sys.argv[2]).read_text())
assert report["scope"] == spec["scope"]
assert report["resolution"] == spec["resolution"]
assert report["provenance"]["spec"]["sha256"] == hashlib.sha256(
    Path(sys.argv[2]).read_bytes()).hexdigest()
assert report["manifest_validation"]["result"] in {"passed", "not_requested"}
mode = sys.argv[3] if len(sys.argv) > 3 else "0"
if mode == "1":
    # 单 QEMU、单一目的：three.js 引擎/样机/PageView/拖动 的视觉验证。
    assert len(report["devices"]) == 1
    three = report["three_surface"]
    assert three["engine"]["revision"] == "170"
    assert len(three["engine"]["sha256"]) == 64
    assert three["colorful_pixel_ratio"] > 0.005
    for key in ("screenshot", "dragged_screenshot"):
        assert (Path(sys.argv[1]).parent / three[key]).is_file(), key
    assert report["raster_checks"]
    for item in report["raster_checks"]:
        assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    print(f"three-only PASS：全息样机 {three['screenshot']} -> {three['dragged_screenshot']}"
          f"（colorful={three['colorful_pixel_ratio']}）")
    raise SystemExit(0)
pagegen_mode = sys.argv[4] if len(sys.argv) > 4 else "0"
if pagegen_mode == "1":
    # 单 QEMU：真实模型（或离线 demo）页面生成 -> 制品 -> PageView -> 拖动。
    assert len(report["devices"]) == 1
    pg = report["page_gen"]
    assert pg["src"].startswith(("http://", "https://"))
    assert pg["generation_seconds"] > 0
    assert pg["colorful_pixel_ratio"] > 0.002
    for key in ("screenshot", "dragged_screenshot"):
        assert (Path(sys.argv[1]).parent / pg[key]).is_file(), key
    if report["agent_required"]:
        evidence = pg["model_evidence"]
        assert isinstance(evidence, dict) and evidence.get("artifact_published") is True
        assert pg["engine_referenced"] is True
    assert report["raster_checks"]
    for item in report["raster_checks"]:
        assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    print(f"pagegen PASS：{pg['model_label']} 生成页 {pg['screenshot']} -> "
          f"{pg['dragged_screenshot']}（{pg['generation_seconds']:.1f}s，"
          f"colorful={pg['colorful_pixel_ratio']}，engine_fetched={pg['engine_fetched']}）")
    raise SystemExit(0)
wbgen_mode = sys.argv[5] if len(sys.argv) > 5 else "0"
if wbgen_mode == "1":
    # 单 QEMU：模型生成工作台，再生成展开/异常标注版本（两轮各自上屏+拖动）。
    assert len(report["devices"]) == 1
    wb = report["workbench_gen"]
    rounds = wb["rounds"]
    assert len(rounds) == 2
    for round_item in rounds:
        assert round_item["src"].startswith(("http://", "https://"))
        assert round_item["generation_seconds"] > 0
        assert round_item["colorful_pixel_ratio"] > 0.002
        for key in ("screenshot", "dragged_screenshot"):
            assert (Path(sys.argv[1]).parent / round_item[key]).is_file(), key
        # G2 生成页交互证据：受信场景模板的拾取/联动/爆炸 + 空闲静止。
        interaction = round_item["interactions"]
        assert interaction["required"] is True and interaction["verified"] is True
        assert interaction["page_ready"] is True
        assert interaction["pick"]["part_id"] == interaction["panel"]["part_id"]
        assert interaction["explode"]["initial"] in (0, 1)
        assert interaction["explode"]["final"] != interaction["explode"]["initial"]
        assert interaction["idle_static"]["equivalent"] is True
        bounds = interaction["page_view_bounds"]
        assert bounds["width"] > 0 and bounds["height"] > 0
        for key in ("panel", "explode"):
            shot = interaction[key]["screenshot"]
            assert (Path(sys.argv[1]).parent / shot).is_file(), shot
        assert round_item["scene_template_referenced"] is True
        if report["agent_required"]:
            evidence = round_item["model_evidence"]
            assert isinstance(evidence, dict) and evidence.get("artifact_published") is True
            assert round_item["engine_referenced"] is True
            assert round_item["page_kind"] == "scene"
    assert rounds[0]["page_html_sha256"] != rounds[1]["page_html_sha256"]
    assert report["raster_checks"]
    for item in report["raster_checks"]:
        assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    print(f"wbgen PASS：工作台生成 {rounds[0]['screenshot']}（{rounds[0]['generation_seconds']:.1f}s）"
          f" -> 修改版 {rounds[1]['screenshot']}（{rounds[1]['generation_seconds']:.1f}s），"
          f"两份新制品，colorful={rounds[0]['colorful_pixel_ratio']}/{rounds[1]['colorful_pixel_ratio']}")
    raise SystemExit(0)
cardgen_mode = sys.argv[8] if len(sys.argv) > 8 else "0"
if cardgen_mode == "1":
    # 单 QEMU：请求域卡片 -> 受信卡片模板页面（零引擎，静态观感确定性）。
    assert len(report["devices"]) == 1
    card = report["card_gen"]
    assert card["src"].startswith(("http://", "https://"))
    assert card["generation_seconds"] > 0
    assert card["card_template_referenced"] is True
    assert card["engine_referenced"] is False
    assert card["colorful_pixel_ratio"] > 0.002
    assert (Path(sys.argv[1]).parent / card["screenshot"]).is_file()
    if report["agent_required"]:
        evidence = card["model_evidence"]
        assert isinstance(evidence, dict) and evidence.get("artifact_published") is True
        assert card["page_kind"] == "card"
    assert report["raster_checks"]
    for item in report["raster_checks"]:
        assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    print(f"cardgen PASS：{card['model_label']} 卡片页 {card['screenshot']}"
          f"（{card['generation_seconds']:.1f}s，colorful={card['colorful_pixel_ratio']}，"
          f"零引擎受信模板）")
    raise SystemExit(0)
single_full_mode = sys.argv[6] if len(sys.argv) > 6 else "0"
if single_full_mode == "1":
    # 单 QEMU 完整链路：一台设备跑尽主干，A2UI 官方载荷必须有交互记录。
    assert len(report["devices"]) == 1
    official = [rec for rec in report["a2ui_official"]["records"]
                if "fixture" in rec]
    assert official and all(rec["button_bounds"]["width"] > 0 for rec in official)
    assert report["raster_checks"]
    for item in report["raster_checks"]:
        assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    print(f"single-full PASS：单 QEMU 完整链路，A2UI 官方载荷 "
          f"{len(official)} 个全部可交互（末个 fixture：{official[-1]['fixture']}）")
    raise SystemExit(0)
a2uisdk_mode = sys.argv[7] if len(sys.argv) > 7 else "0"
if a2uisdk_mode == "1":
    # 单 QEMU：仅 A2UI SDK 直渲 + Scene3D 宿主组件链路。
    assert len(report["devices"]) == 1
    sdk = report["a2ui_sdk"]
    assert sdk["render_errors"] == "0"
    assert sdk["action"]
    assert sdk["scene3d"]["dragged_screenshot"]
    assert (Path(sys.argv[1]).parent / sdk["screenshot"]).is_file()
    assert (Path(sys.argv[1]).parent / sdk["scene3d"]["dragged_screenshot"]).is_file()
    assert report["raster_checks"]
    for item in report["raster_checks"]:
        assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    print(f"a2uisdk PASS：SDK 直渲 errors=0、Book Now 可交互、"
          f"Scene3D 拖动 {sdk['scene3d']['screenshot']} -> "
          f"{sdk['scene3d']['dragged_screenshot']}")
    raise SystemExit(0)
assert len(report["devices"]) == 2
assert len({device["device_id"] for device in report["devices"]}) == 2
assert all(device["font_coverage"]["subset_absent"] is True
           and device["font_coverage"]["missing"] == []
           and device["font_coverage"]["codepoint_count"] >= 20000 for device in report["devices"])
assert report["shared_counter"]["value"] == 5
initial = report["shared_initial"]
assert initial["raster_verified"] is True
assert len(initial["shared_crop_sha256"]) == 2
assert initial["comparison"]["equivalent"] is True
assert all(old != new for old, new in zip(
    initial["previous_crop_sha256"], initial["shared_crop_sha256"]))
assert report["shared_reconnect"]["raster_verified"] is True
assert report["shared_reconnect"]["comparison"]["equivalent"] is True
assert report["raster_tolerance"] == spec["raster_tolerance"]
assert report["raster_checks"]
for item in report["raster_checks"]:
    assert item["result"] == "passed" and item["consecutive_frames"] >= 3
    assert (Path(sys.argv[1]).parent / item["screenshot"]).is_file()
    for gate, path_key in (("same", "expected_screenshot"), ("different", "rejected_screenshot")):
        if item[path_key] is not None:
            comparison = item["comparisons"][gate]
            assert comparison["dimensions_match"] is True
            assert comparison["equivalent"] is (gate == "same")
assert len(report["power_bridge"]) == 2
assert all(item["power_ack_count_after"] > item["power_ack_count_before"]
           and item["power_mode"] == "unsupported"
           and item["hardware_dpms_verified"] is False for item in report["power_bridge"])
assert {item["device_id"] for item in report["resync"]} == {
    device["device_id"] for device in report["devices"]}
assert len(report["resync"]) == 2
assert all(item["resync_count_after"] == item["resync_count_before"] + 1
           for item in report["resync"])
assert report["random_routes"][1]["eligible"] == [report["random_routes"][1]["target"]]
assert "soak" in report
agent = report.get("external_dependencies", {}).get("agent", {})
if agent.get("result") == "unavailable":
    assert report["agent_required"] is False
    print(f"双 QEMU Session/Surface 协议验收 PASS：{len(report['checks'])} 项；"
          f"externaldependencyblocked：真实 Agent/模型答复未验收，不代表全栈 PASS。原因：{agent['reason']}")
else:
    assert agent.get("result") == "available"
    interactions = report["agent_interactions"]
    assert len(interactions) == 4
    assert all(item["ai_answer_verified"] is True
               and item["dependency_evidence"]["http_status"] == 200 for item in interactions)
    assert len({item["dependency_evidence"]["run_id"] for item in interactions}) == 4
    print(f"双 QEMU + 真实模型链路验收 PASS：{len(report['checks'])} 项；"
          f"模型 {agent['model']}，4 次触控/唤醒真实答复；真机与耐久未覆盖项见 baseline.json")
PY
