#!/usr/bin/env bash
# 璇玑OS：在 Docker 容器中执行构建（macOS 宿主的标准路径）
#
# 用法：
#   ./scripts/docker-build.sh              # 首次：构建容器镜像 + defconfig + 全量构建
#   ./scripts/docker-build.sh shell        # 进入容器交互调试
#   ./scripts/docker-build.sh run          # 构建后在容器内启动 QEMU（VNC 显示）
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
# apt 镜像加速（默认清华 TUNA，用 http——基础镜像尚无 ca-certificates；
# APT_MIRROR=none 可禁用）
APT_MIRROR="${APT_MIRROR:-http://mirrors.tuna.tsinghua.edu.cn}"
[ "$APT_MIRROR" = "none" ] && APT_MIRROR=""

# out-of-tree 构建目录（命名卷）、外部树与下载缓存（bind mount 上的路径）
O_DIR="/output"
BR_ARGS="O=$O_DIR BR2_EXTERNAL=/work/buildroot-external BR2_DL_DIR=/work/buildroot/dl"
# 并行任务数。注意：顶层的 `-j` 到不了 WebKit 的 ninja/cmake——那由 Buildroot 的
# BR2_JLEVEL 控制（默认 0=自动=nproc+1=9，把 12GB 的 Docker VM 打爆 OOM）。
# 所以这里用 BR2_JLEVEL 传给 per-package 并行度。FTLLowerDFGToB3.cpp 等单文件
# cc1plus 可占 3-4GB；-j4 更快但 12GB VM 下有 OOM 风险，内存不足应换工作站。
JOBS="${JOBS:-4}"

docker image inspect "$IMAGE" >/dev/null 2>&1 || {
    echo ">>> 构建容器镜像 $IMAGE（APT_MIRROR=${APT_MIRROR:-官方源}）"
    docker build --build-arg APT_MIRROR="$APT_MIRROR" -t "$IMAGE" docker/
}

run_in_container() {
    # --init：tini 作 PID 1 收割孤儿进程。否则 bash -c 会 exec make 成为 PID 1，
    # 构建脚本 daemonize 的孤儿子进程被 PID 1 make 错误收割、jobserver 令牌丢失，
    # make 表现为无子进程空转 100% CPU 的假死（wpewebkit 链接完成后实际触发过）。
    # -it 仅在有终端时加（后台/CI 场景 stdin 非 tty，加了会直接报错退出）。
    local it=""
    [ -t 0 ] && it="-it"
    # shellcheck disable=SC2086
    docker run --rm $it --init \
        -v "$PWD":/work \
        -v xuanji-output:"$O_DIR" \
        -w /work \
        -p 9222:9222 -p 5900:5900 \
        "$IMAGE" "$@"
}

case "$CMD" in
    shell)
        run_in_container bash
        ;;
    run)
        # QEMU 在容器内以 VNC 输出显示；macOS 上用任意 VNC 客户端连 localhost:5900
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
