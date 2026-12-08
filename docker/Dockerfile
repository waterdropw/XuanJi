# 璇玑OS 构建容器：为 Buildroot 提供 Linux 构建环境（macOS 宿主必需）
# 基础镜像可参数化（外网拉取受限时可用本地已有镜像，如 ubuntu:22.04）：
#   docker build --build-arg BASE_IMAGE=ubuntu:22.04 -t xuanji-build docker/
ARG BASE_IMAGE="ubuntu:24.04"
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive
# Buildroot 的 host-tar 等包拒绝以 root 运行 configure，容器内构建需显式绕过
ENV FORCE_UNSAFE_CONFIGURE=1

# 可选 apt 镜像（网络不佳时显著提速），如：
#   --build-arg APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
# arm64 容器使用 ubuntu-ports 源，x86_64 使用 ubuntu 源，替换时两者都处理。
ARG APT_MIRROR=""

# Buildroot 官方依赖 + QEMU（aarch64 运行验证）+ VNC（无头显示输出）
# + virgl/GL：qemu-system-modules-opengl 提供 virtio-gpu-gl-* 与 egl-headless，
#   qemu-system-gui 提供 GTK GL 后端；无 GPU 的 Docker VM 用 Xvfb + Mesa
#   llvmpipe 承载 gtk,gl=on（virgl 协议路径可跑，性能不代表真机）。
# 兼容两种 apt 源文件格式：24.04（noble）用 deb822 的 ubuntu.sources，
# 22.04（jammy）用传统 /etc/apt/sources.list。包名同样分版本处理：
# qemu-system-modules-opengl 仅 noble+ 提供（jammy 的 OpenGL 支持内置在
# qemu-system-gui），libvirglrenderer1 是 virtio-gpu-gl 的宿主侧依赖，
# 两个版本都有。
RUN set -e; \
    if [ -n "$APT_MIRROR" ]; then \
        for f in /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list; do \
            [ -f "$f" ] && sed -i \
                -e "s|http://ports.ubuntu.com/ubuntu-ports|$APT_MIRROR/ubuntu-ports|g" \
                -e "s|http://archive.ubuntu.com/ubuntu|$APT_MIRROR/ubuntu|g" \
                -e "s|http://security.ubuntu.com/ubuntu|$APT_MIRROR/ubuntu|g" \
                -e "s|http://cn.archive.ubuntu.com/ubuntu|$APT_MIRROR/ubuntu|g" \
                "$f"; \
        done; \
    fi; \
    echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/80-retries; \
    apt-get update && apt-get install -y --no-install-recommends \
        build-essential git wget curl ca-certificates \
        cpio unzip rsync bc file patch \
        # nodejs/npm：A2UI 官方渲染器制品可复现构建（esbuild bundle），
        # sha256 锚要求构建环境锁定（宿主机 node 版本人人不同会漂移）。
        nodejs npm \
        libncurses-dev libssl-dev \
        python3 perl texinfo \
        qemu-system-arm qemu-utils \
        ipxe-qemu \
        qemu-system-gui \
        libvirglrenderer1 \
        xvfb libegl1 libegl-mesa0 libgl1 libglx-mesa0 libgl1-mesa-dri \
        libgbm1 libgles2 x11-apps netpbm \
        matchbox-window-manager \
    && (apt-get install -y --no-install-recommends qemu-system-modules-opengl \
        || echo 'qemu-system-modules-opengl unavailable in this release; OpenGL support built into qemu-system-gui, skipped') \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /work

# 用法见 scripts/docker-build.sh；交互调试：
#   docker run -it --rm -v "$PWD":/work xuanji-build bash
CMD ["make", "build"]
