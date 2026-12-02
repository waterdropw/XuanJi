#!/bin/sh
# 璇玑OS post-image：按定稿 A/B 布局产磁盘镜像（M3 前置演练，docs/roadmap.md M3）
#
# 输入：rootfs.ext4（Buildroot 常规产物，单分区 ext4）+ u-boot.bin（uboot 编出）
# 输出：xuanji-ab.img（GPT 多分区盘）、rootfs-b.ext4、data.ext4、uboot-env0/1.img
#
# 布局与 UUID 见 genimage.cfg（与 uboot BOOTCOMMAND / RAUC system.conf / fstab
# 三处硬编码一致，改动需同步）。
set -e

GENIMAGE_CFG="$(dirname "$0")/genimage.cfg"
GENIMAGE_TMP="${BUILD_DIR}/genimage.tmp"

SLOT_SIZE="1536M"
DATA_SIZE="512M"

# slot 等大：把 Buildroot 产出的 rootfs.ext4 文件系统真正扩展到 slot 尺寸
# （truncate 到位后 resize2fs 扩展 fs 元数据；仅 truncate 会造成 fs 与分区不匹配）
truncate -s "$SLOT_SIZE" "$BINARIES_DIR/rootfs.ext4"
e2fsck -f -p "$BINARIES_DIR/rootfs.ext4" || resize2fs "$BINARIES_DIR/rootfs.ext4"
resize2fs "$BINARIES_DIR/rootfs.ext4"

# rootfs-B：空 ext4（RAUC 安装时写入）；data：空 ext4（首启挂载持久数据）
# 不用 genimage 的 ext4 handler——它会把整个 rootpath 装进镜像
# 注：data 的 ext4 UUID 固定（与 genimage.cfg data 分区 GPT PARTUUID 同值，两体系独立）；
# fstab 用 UUID= 挂载（busybox mount 不解析 PARTUUID= 语法）
truncate -s "$SLOT_SIZE" "$BINARIES_DIR/rootfs-b.ext4"
mkfs.ext4 -F -q -L rootfs-b "$BINARIES_DIR/rootfs-b.ext4"
truncate -s "$DATA_SIZE" "$BINARIES_DIR/data.ext4"
mkfs.ext4 -F -q -L data -U 7F1A3B88-2D5C-4E6F-8A9B-0C1D2E3F4A5B "$BINARIES_DIR/data.ext4"

genimage \
	--rootpath "$TARGET_DIR" \
	--tmppath "$GENIMAGE_TMP" \
	--inputpath "$BINARIES_DIR" \
	--outputpath "$BINARIES_DIR" \
	--config "$GENIMAGE_CFG"

# uboot env 持久化介质：QEMU virt 的两个 pflash（各 64MiB，硬件定长）：
#   pflash0 = uboot 固件（u-boot.bin pad 到 64MiB）；pflash1 = env
#   （ENV_ADDR=0x4000000，256KiB）。guest 内对应 mtd0/mtd1。
rm -f "$BINARIES_DIR/uboot-env0.img"
cp "$BINARIES_DIR/u-boot.bin" "$BINARIES_DIR/u-boot-pflash.img"
truncate -s 64M "$BINARIES_DIR/u-boot-pflash.img"
truncate -s 64M "$BINARIES_DIR/uboot-env.img"

exit 0
