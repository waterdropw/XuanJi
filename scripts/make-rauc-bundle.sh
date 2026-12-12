#!/bin/bash
# 璇玑OS：生成 RAUC 更新包（签名 bundle，开发期自签证书）
#
# 签名策略：docs/roadmap.md 定稿决策为"量产前无正式 CA/密钥管理"。开发期
# 用固定的自签开发证书（buildroot-external/board/xuanji/common/rauc-dev.*，
# 入库复现，有效期 10 年），guest keyring 放同一证书完成端到端验签；
# 量产时换正式 CA 签发的证书，本脚本与 system.conf 的 keyring 路径不变。
# 注：RAUC 1.15 的 bundle 命令强制要求 --cert/--key（手工 tar / 无签名
# plain bundle 已不再支持，历史坑 "Invalid bundle format: Signature size is 0"）。
#
# 用法：./scripts/make-rauc-bundle.sh [镜像目录] [版本号] [输出文件]
#   镜像目录默认 buildroot/output/images（取 rootfs.ext4 作为 slot 镜像）
set -euo pipefail

IMAGES="${1:-$(dirname "$0")/../buildroot/output/images}"
VERSION="${2:-2026.12.01-drill1}"
OUT="${3:-$IMAGES/update.raucb}"
ROOTFS="$IMAGES/rootfs.ext4"
COMMON="$(dirname "$0")/../buildroot-external/board/xuanji/common"

[ -f "$ROOTFS" ] || { echo "缺少镜像：${ROOTFS}（先运行 make build）" >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# plain bundle 必须由 rauc bundle 工具生成：RAUC >= 1.15 校验 bundle 结构
# （手工 tar 会报 "Invalid bundle format: Signature size is 0"，历史坑）。
# 宿主 rauc 由 BR2_PACKAGE_HOST_RAUC 提供。
HOST_DIR="$(dirname "$IMAGES")/host"
RAUC="$HOST_DIR/bin/rauc"
[ -x "$RAUC" ] || { echo "缺少宿主 rauc：${RAUC}（defconfig 加 BR2_PACKAGE_HOST_RAUC=y 后重建）" >&2; exit 1; }

# 注：不手写 sha256 —— RAUC 生成 bundle 时自动计算 digest（手写 hex 会报
# "Unexpected digest for image rootfs.ext4 in input manifest"，历史坑）
cat > "$WORK/manifest.raucm" <<EOF
[update]
compatible=xuanji
version=$VERSION
description=XuanJi rootfs update (drill)

[image.rootfs]
filename=rootfs.ext4
EOF

cp "$ROOTFS" "$WORK/rootfs.ext4"

# 签名 bundle（verity squashfs，开发证书签名；guest keyring 同证书验签）
# 注：rauc bundle 拒绝覆盖已存在的输出文件（历史坑），先删旧包；
# rauc 子进程需能在 PATH 找到 host 的 mksquashfs
rm -f "$OUT"
PATH="$HOST_DIR/bin:$PATH" "$RAUC" bundle \
    --cert "$COMMON/rauc-dev.crt" --key "$COMMON/rauc-dev.key" \
    "$WORK" "$OUT"

echo "bundle 生成完毕：$OUT ($(du -h "$OUT" | cut -f1), version=$VERSION)"
