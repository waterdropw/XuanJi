# 璇玑OS 构建容器：为 Buildroot 提供 Linux 构建环境（macOS 宿主必需）
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

# 可选 apt 镜像（网络不佳时显著提速），如：
#   --build-arg APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
# arm64 容器使用 ubuntu-ports 源，x86_64 使用 ubuntu 源，替换时两者都处理。
ARG APT_MIRROR=""

# Buildroot 官方依赖 + QEMU（aarch64 运行验证）+ VNC（无头显示输出）
RUN set -e; \
    if [ -n "$APT_MIRROR" ]; then \
        sed -i \
            -e "s|http://ports.ubuntu.com/ubuntu-ports|$APT_MIRROR/ubuntu-ports|g" \
            -e "s|http://archive.ubuntu.com/ubuntu|$APT_MIRROR/ubuntu|g" \
            -e "s|http://security.ubuntu.com/ubuntu|$APT_MIRROR/ubuntu|g" \
            /etc/apt/sources.list.d/ubuntu.sources; \
    fi; \
    echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/80-retries; \
    apt-get update && apt-get install -y --no-install-recommends \
        build-essential git wget curl ca-certificates \
        cpio unzip rsync bc file patch \
        libncurses-dev libssl-dev \
        python3 perl texinfo \
        qemu-system-arm qemu-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /work

# 用法见 scripts/docker-build.sh；交互调试：
#   docker run -it --rm -v "$PWD":/work xuanji-build bash
CMD ["make", "build"]
