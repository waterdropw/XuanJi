#!/usr/bin/env bash
# G0 WebGL 能力实测入口：在 QEMU 中以 virgl（QEMU_GL=1）加载探针页并归档报告。
#
# 宿主兼容：
#   * macOS / 任意有 Docker 的宿主 → 容器内运行（QEMU 只在容器里）
#   * Linux 且本机有 qemu-system-aarch64 → 直接本机运行（原生 GL/DRM）
# 可用环境变量：
#   G0_GL=0            软渲染对照（默认 1 = virgl）
#   G0_TIMEOUT=240     等待端侧报告的秒数
#   G0_INPUT=0         关闭 QMP 交互注入（默认 1：注入指针拖动，验收 input.observed）
#   G0_PAGE=probe|three|workbench  页面选择：three = Three.js 实验样机；
#                                  workbench = G2 三维分析工作台参考页
#   G0_WORKBENCH_QUERY=style=console&sel=core&explode=0  工作台采集参数
#   G0_PAGE_URL=http(s)://… 直接加载任意页面（如枢托管的模型生成制品）并截图/拖动
#   G0_THREE_SETTLE=25 视觉模式等待渲染的秒数
#   G0_OUTPUT=DIR      归档目录（默认 output/g0-probe/<UTC 时间戳>）
#   QEMU_GL_DISPLAY    透传显示后端（gtk,gl=on / egl-headless）
#   G0_REBUILD_IMAGE=1 强制重建 Docker 构建镜像（Dockerfile 变更后）
#   G0_IMAGES=DIR      本机模式镜像目录（默认 buildroot/output/images）
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd -P)"

GL="${G0_GL:-1}"
TIMEOUT="${G0_TIMEOUT:-240}"
STAMP="${G0_STAMP:-$(date -u +%Y%m%d-%H%M%S)}"
OUT_REL="${G0_OUTPUT:-output/g0-probe/$STAMP}"
HOST_PLATFORM="$(uname -s)"
HOST_UNAME="$(uname -sr)"
GL_DISPLAY="${QEMU_GL_DISPLAY:-}"

case "$OUT_REL" in
    /*) OUT_ABS="$OUT_REL" ;;
    *)  OUT_ABS="$ROOT/$OUT_REL" ;;
esac
mkdir -p "$OUT_ABS"

echo ">>> G0 探测：宿主=${HOST_PLATFORM}（${HOST_UNAME}），QEMU_GL=${GL}，归档=${OUT_REL}"

run_docker() {
    docker info >/dev/null 2>&1 || {
        echo "!! docker daemon 不可用；请启动 Docker Desktop 或改用原生 Linux 路径" >&2
        exit 1
    }
    if [ "${G0_REBUILD_IMAGE:-0}" = "1" ]; then
        echo ">>> 重建构建镜像 xuanji-build"
        docker build --build-arg \
            APT_MIRROR="${APT_MIRROR:-http://mirrors.tuna.tsinghua.edu.cn}" \
            -t xuanji-build docker/
    fi
    local container_out="/work/$OUT_REL"
    local -a env_args=(
        env
        "G0_OUTPUT=$container_out"
        "G0_IMAGES=/output/images"
        "G0_GL=$GL"
        "G0_TIMEOUT=$TIMEOUT"
        "G0_DEADLINE=${G0_DEADLINE:-25000}"
        "G0_DRM_DEBUG=${G0_DRM_DEBUG:-0}"
        "G0_XVFB_SCREEN=${G0_XVFB_SCREEN:-640x480x24}"
        "G0_INPUT=${G0_INPUT:-1}"
        "G0_INPUTWAIT=${G0_INPUTWAIT:-8000}"
        "G0_INPUT_ATTEMPTS=${G0_INPUT_ATTEMPTS:-12}"
        "G0_INPUT_INTERVAL=${G0_INPUT_INTERVAL:-1.5}"
        "G0_PAGE=${G0_PAGE:-probe}"
        "G0_PAGE_URL=${G0_PAGE_URL:-}"
        "G0_WORKBENCH_QUERY=${G0_WORKBENCH_QUERY:-style=console&sel=core}"
        "G0_THREE_SETTLE=${G0_THREE_SETTLE:-25}"
        "G0_HOST_PLATFORM=$HOST_PLATFORM"
        "G0_HOST_UNAME=$HOST_UNAME"
        "G0_UID=$(id -u)"
        "G0_GID=$(id -g)"
    )
    [ -n "$GL_DISPLAY" ] && env_args+=("G0_GL_DISPLAY=$GL_DISPLAY")
    local cmd
    printf -v cmd '%q ' "${env_args[@]}"
    cmd+="python3 /work/scripts/g0-probe-driver.py"
    # docker-build.sh 会在镜像缺失时构建，并负责卷/挂载/初始化进程
    ./scripts/docker-build.sh "$cmd"
}

run_native() {
    command -v qemu-system-aarch64 >/dev/null 2>&1 || {
        echo "!! 本机无 qemu-system-aarch64，且不可用 Docker" >&2
        exit 1
    }
    local images="${G0_IMAGES:-}"
    if [ -z "$images" ]; then
        # 在构建容器内直接运行时，镜像在卷挂载点 /output
        if [ -f /output/images/Image ]; then
            images=/output/images
        else
            images="$ROOT/buildroot/output/images"
        fi
    fi
    [ -f "$images/Image" ] && [ -f "$images/rootfs.ext2" ] || {
        echo "!! 缺少镜像：${images}（先 make build，或设置 G0_IMAGES）" >&2
        exit 1
    }
    local -a env_args=(
        env
        "G0_OUTPUT=$OUT_ABS"
        "G0_IMAGES=$images"
        "G0_GL=$GL"
        "G0_TIMEOUT=$TIMEOUT"
        "G0_DEADLINE=${G0_DEADLINE:-25000}"
        "G0_DRM_DEBUG=${G0_DRM_DEBUG:-0}"
        "G0_XVFB_SCREEN=${G0_XVFB_SCREEN:-640x480x24}"
        "G0_INPUT=${G0_INPUT:-1}"
        "G0_INPUTWAIT=${G0_INPUTWAIT:-8000}"
        "G0_INPUT_ATTEMPTS=${G0_INPUT_ATTEMPTS:-12}"
        "G0_INPUT_INTERVAL=${G0_INPUT_INTERVAL:-1.5}"
        "G0_PAGE=${G0_PAGE:-probe}"
        "G0_PAGE_URL=${G0_PAGE_URL:-}"
        "G0_WORKBENCH_QUERY=${G0_WORKBENCH_QUERY:-style=console&sel=core}"
        "G0_THREE_SETTLE=${G0_THREE_SETTLE:-25}"
        "G0_HOST_PLATFORM=$HOST_PLATFORM"
        "G0_HOST_UNAME=$HOST_UNAME"
    )
    [ -n "$GL_DISPLAY" ] && env_args+=("G0_GL_DISPLAY=$GL_DISPLAY")
    "${env_args[@]}" python3 scripts/g0-probe-driver.py
}

rc=0
if docker info >/dev/null 2>&1; then
    run_docker || rc=$?
elif command -v qemu-system-aarch64 >/dev/null 2>&1; then
    run_native || rc=$?
else
    echo "!! 需要 Docker 或本机 QEMU 之一" >&2
    exit 1
fi

echo ">>> G0 报告归档：$OUT_ABS"
ls -la "$OUT_ABS"
exit "$rc"
