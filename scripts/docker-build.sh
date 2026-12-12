#!/usr/bin/env bash
# 璇玑OS：在 Docker 容器中执行构建（macOS / Linux 双平台通用入口）
#
# 用法：
#   ./scripts/docker-build.sh              # 首次：构建容器镜像 + defconfig + 全量构建
#   ./scripts/docker-build.sh shell        # 进入容器交互调试
#   ./scripts/docker-build.sh run          # 构建后在容器内启动 QEMU（VNC 显示）
#   ./scripts/docker-build.sh '<任意命令>'  # 在容器内执行任意命令
#
# 可调环境变量：
#   JOBS=N                并行度（默认 auto：按 Docker VM 可用内存推导，见 detect_jobs）
#   BASE_IMAGE=xxx        基础镜像（外网拉取受限时可用本地已有镜像，如 ubuntu:22.04）
#   APT_MIRROR=none       禁用 apt 镜像加速（默认清华 TUNA）
#   BR_REPO=<git url>     Buildroot 克隆源（默认 gitlab，失败自动回退 TUNA git 镜像）
#
# 构建采用 out-of-tree（O=/output，命名卷 xuanji-output，Linux 原生 ext4），
# 避开 macOS Docker bind-mount (virtiofs) 的两个坑：
#   1. tar 解包竞态（报错 "Directory renamed before its status could be extracted"）
#   2. 跨文件系统 rename——in-tree 模式下 .config 在 bind mount、autoconf 在卷上，
#      conf 的 rename() 会 EXDEV 失败
# 下载缓存 dl/ 仍走 bind mount（宿主机保留、跨次运行复用）。
# 产物在容器内 /output/images/；如需在宿主机检查，用 docker cp 或 ./scripts/docker-build.sh run 看 VNC。
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE="xuanji-build"
CMD="${1:-all}"
BUILDROOT_VERSION="${BUILDROOT_VERSION:-2026.08.2}"
# 构建输出卷：QEMU 与 rpi4 各自独立卷（产物隔离，互不冲掉）
#   QEMU：xuanji-output（默认）；rpi4：xuanji-output-rpi4（Makefile build-rpi4 设置）
OUTPUT_VOLUME="${OUTPUT_VOLUME:-xuanji-output}"
# apt 镜像加速（默认清华 TUNA，用 http——基础镜像尚无 ca-certificates；
# APT_MIRROR=none 可禁用）
APT_MIRROR="${APT_MIRROR:-http://mirrors.tuna.tsinghua.edu.cn}"
[ "$APT_MIRROR" = "none" ] && APT_MIRROR=""
# 基础镜像（外网拉取受限时可用本地已有镜像：BASE_IMAGE=ubuntu:22.04 ./scripts/docker-build.sh）
BASE_IMAGE="${BASE_IMAGE:-ubuntu:24.04}"

# out-of-tree 构建目录（命名卷）、外部树与下载缓存（bind mount 上的路径）
O_DIR="/output"
BR_ARGS="O=$O_DIR BR2_EXTERNAL=/work/buildroot-external BR2_DL_DIR=/work/buildroot/dl"
# 并行任务数（默认 auto）。注意：顶层的 `-j` 到不了 WebKit 的 ninja/cmake——
# 那由 Buildroot 的 BR2_JLEVEL 控制。FTLLowerDFGToB3.cpp 等单文件 cc1plus
# 可占 3-4GB；macOS 的 Docker VM 内存有限（默认 8-12GB），-j4 都可能 OOM，
# 因此 auto 模式按 docker info 报告的 VM 内存推导（macOS/Linux 都适用），
# 而不是按宿主机核数。
detect_jobs() {
    local mem_gb ncpu j
    mem_gb=$(docker info --format '{{.MemTotal}}' 2>/dev/null | awk '{print int($1 / 1073741824)}')
    [ -n "$mem_gb" ] && [ "$mem_gb" -gt 0 ] || mem_gb=8
    if command -v nproc >/dev/null 2>&1; then
        ncpu=$(nproc)
    else
        ncpu=$(sysctl -n hw.ncpu 2>/dev/null || echo 4)
    fi
    # jobs ≈ 可用内存 GB / 5（WebKit 链接峰值的保守估计），受核数封顶，全局上限 16
    j=$(( mem_gb / 5 ))
    [ "$j" -lt 1 ] && j=1
    [ "$j" -gt "$ncpu" ] && j=$ncpu
    [ "$j" -gt 16 ] && j=16
    echo "$j"
}
JOBS="${JOBS:-$(detect_jobs)}"

echo ">>> 平台：$(uname -s) · Docker VM 内存：$(docker info --format '{{.MemTotal}}' 2>/dev/null | awk '{print int($1 / 1073741824) "GB"}' || echo '?') · 并行度 JOBS=$JOBS"

command -v docker >/dev/null 2>&1 || {
    echo "错误：未找到 docker。macOS 请先启动 Docker Desktop，Linux 请确认 daemon 运行中。" >&2
    exit 1
}
docker info >/dev/null 2>&1 || {
    echo "错误：docker daemon 不可用。macOS 请确认 Docker Desktop 已启动。" >&2
    exit 1
}

# 前置：确保 Buildroot 源码就绪（与顶层 Makefile 的 buildroot 目标同一逻辑）。
# gitlab 失败时回退 TUNA git 镜像（国内外网络都可用）。
if [ ! -d buildroot/.git ]; then
    echo ">>> 克隆 Buildroot $BUILDROOT_VERSION"
    git clone --depth 1 --branch "$BUILDROOT_VERSION" \
        "${BR_REPO:-https://gitlab.com/buildroot.org/buildroot.git}" buildroot \
    || git clone --depth 1 --branch "$BUILDROOT_VERSION" \
        https://mirrors.tuna.tsinghua.edu.cn/git/buildroot.git buildroot
fi

docker image inspect "$IMAGE" >/dev/null 2>&1 || {
    echo ">>> 构建容器镜像 ${IMAGE}（BASE_IMAGE=${BASE_IMAGE}，APT_MIRROR=${APT_MIRROR:-官方源}）"
    docker build --build-arg BASE_IMAGE="$BASE_IMAGE" --build-arg APT_MIRROR="$APT_MIRROR" -t "$IMAGE" docker/
}

run_in_container() {
    # --init：tini 作 PID 1 收割孤儿进程。否则 bash -c 会 exec make 成为 PID 1，
    # 构建脚本 daemonize 的孤儿子进程被 PID 1 make 错误收割、jobserver 令牌丢失，
    # make 表现为无子进程空转 100% CPU 的假死（wpewebkit 链接完成后实际触发过）。
    # -it 仅在有终端时加（后台/CI 场景 stdin 非 tty，加了会直接报错退出）。
    local it=""
    [ -t 0 ] && it="-it"
    # 端口映射仅交互场景需要（run=VNC:5900、shell 里用浏览器连 inspector:9222）。
    # smoke 探活在容器内直达 QEMU hostfwd（容器内 127.0.0.1:9222），无需 -p；
    # 纯构建容器也不映射——两个构建容器（如 QEMU+rpi4 并行）会因端口冲突起不来
    local ports=""
    case "$CMD" in
        shell|run) ports="-p 9222:9222 -p 5900:5900" ;;
    esac
    local name_args=()
    [ -n "${CONTAINER_NAME:-}" ] && name_args=(--name "$CONTAINER_NAME")
    # shellcheck disable=SC2086
    # ${arr[@]+...}：macOS 自带 bash 3.2 在 set -u 下禁止展开空数组
    docker run --rm $it --init ${name_args[@]+"${name_args[@]}"} \
        --add-host=host.docker.internal:host-gateway \
        -e FORCE_UNSAFE_CONFIGURE=1 \
        -e QEMU_GL -e QEMU_GL_DISPLAY -e QEMU_VNC -e QEMU_SERIAL \
        -v "$PWD":/work \
        -v "$OUTPUT_VOLUME":"$O_DIR" \
        -w /work \
        $ports \
        "$IMAGE" "$@"
}

case "$CMD" in
    shell)
        run_in_container bash
        ;;
    run)
        # QEMU 在容器内以 VNC 输出显示；macOS 用任意 VNC 客户端连 localhost:5900。
        # Linux 无头环境可用 QEMU_SERIAL=1 看串口控制台（./scripts/run-qemu.sh 已支持）
        run_in_container bash -c \
            "QEMU_VNC=1 ./scripts/run-qemu.sh $O_DIR/images"
        ;;
    all)
        run_in_container bash -c \
            "make -C buildroot $BR_ARGS xuanji_qemu_aarch64_defconfig && \
             make -C buildroot $BR_ARGS fontconfig && \
             make -C buildroot $BR_ARGS BR2_JLEVEL=$JOBS -j$JOBS"
        echo ">>> 构建完成，启动验证：./scripts/docker-build.sh run"
        ;;
    *)
        run_in_container bash -c "$CMD"
        ;;
esac
