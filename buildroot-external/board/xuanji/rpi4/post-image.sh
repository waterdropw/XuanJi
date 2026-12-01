#!/bin/bash
# 璇玑OS rpi4 post-image：boot.vfat（FAT32 固件/内核/DTB）+ rootfs.ext4 合成 sdcard.img
#
# 布局（dd 到 SD 卡即用）：
#   p1 boot.vfat   FAT32  0xC  bootable —— firmware、Image、DTB、overlays
#   p2 rootfs.ext4 ext4   0x83 —— 只读根文件系统
# 参考 buildroot 官方 board/raspberrypi4-64/post-image.sh 的动态收集方式：
# boot 分区文件按 BINARIES_DIR 实际产出收集（DTB、rpi-firmware、内核）。
# 注意：genimage.cfg 用 echo -e 生成（printf '\\t' 的转义歧义会产出字面
# "\t" 导致 genimage "unexpected token"——实测踩过）。
set -e

BOARD_DIR="$(dirname $0)"
GENIMAGE_TMP="${BUILD_DIR}/genimage.tmp"

# config.txt 的 kernel= 项即内核镜像文件名（Image）
KERNEL=$(sed -n 's/^kernel=//p' "${BINARIES_DIR}/rpi-firmware/config.txt")

{
    echo "image boot.vfat {"
    echo -e "\tvfat {"
    echo -e "\t\tfiles = {"
    for i in "${BINARIES_DIR}"/*.dtb "${BINARIES_DIR}"/rpi-firmware/* "${BINARIES_DIR}/${KERNEL}"; do
        f="${i#${BINARIES_DIR}/}"
        echo -e "\t\t\t\"${f}\","
    done
    echo -e "\t\t}"
    echo -e "\t}"
    echo -e "\tsize = 64M"
    echo "}"
    echo ""
    echo "image sdcard.img {"
    echo -e "\thdimage {"
    echo -e "\t}"
    echo ""
    echo -e "\tpartition boot {"
    echo -e "\t\tpartition-type = 0xC"
    echo -e '\t\tbootable = "true"'
    echo -e '\t\timage = "boot.vfat"'
    echo -e "\t}"
    echo ""
    echo -e "\tpartition rootfs {"
    echo -e "\t\tpartition-type = 0x83"
    echo -e '\t\timage = "rootfs.ext4"'
    echo -e "\t}"
    echo "}"
} > "${BINARIES_DIR}/genimage.cfg"

# rootpath 传空目录：rootfs.ext4 已由 Buildroot 预构建，genimage 只负责拼盘
ROOTPATH_TMP="$(mktemp -d)"
trap 'rm -rf "${ROOTPATH_TMP}"' EXIT

rm -rf "${GENIMAGE_TMP}"
genimage \
	--rootpath "${ROOTPATH_TMP}"   \
	--tmppath "${GENIMAGE_TMP}"    \
	--inputpath "${BINARIES_DIR}"  \
	--outputpath "${BINARIES_DIR}" \
	--config "${BINARIES_DIR}/genimage.cfg"

exit $?
