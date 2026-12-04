#!/bin/sh
# 璇玑OS rpi4 post-build：只读镜像的最后修整（与 QEMU 目标同策略）
set -e

TARGET_DIR="$1"

# 增量构建不会自动删除已移除的 overlay 文件；清理同名旧字体子集。
rm -f "$TARGET_DIR/usr/share/fonts/xuanji/xuanji-subset.ttf"
test -s "$TARGET_DIR/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc"

# 根文件系统只读：修正 fstab（根 ro，易变目录 tmpfs）
# 注：/var 不需要整挂 tmpfs——Buildroot 骨架已将 /var/cache、/var/log
# 软链到 /tmp、/var/run 软链到 /run（均为 tmpfs）；实测挂 /var 会报
# EINVAL 且遮住 /var/lib。Web 进程的 HOME/XDG 可写目录由 cog-supervisor
# 重定向到 /tmp 下（WebKit 往只读的 /root 写数据会直接崩溃）。
cat > "$TARGET_DIR/etc/fstab" <<'EOF'
/dev/root	/		ext4	ro,noatime	0 0
tmpfs		/tmp		tmpfs	mode=1777	0 0
tmpfs		/run		tmpfs	mode=0755	0 0
proc		/proc		proc	defaults	0 0
sysfs		/sys		sysfs	defaults	0 0
devpts		/dev/pts	devpts	defaults,gid=5,mode=620	0 0
EOF

# Cog 运行需要的运行时目录（tmpfs 上，启动脚本负责创建）
mkdir -p "$TARGET_DIR/usr/share/xuanji"

# 共享的 Cog 启动脚本（S50cog / cog-supervisor，QEMU 与 rpi4 目标共用，
# 渲染模式自适应——见 common/cog-supervisor 头注）
XUANJI_COMMON_DIR="$(dirname "$0")/../common"
install -D -m 0755 "$XUANJI_COMMON_DIR/S50cog"          "$TARGET_DIR/etc/init.d/S50cog"
install -D -m 0755 "$XUANJI_COMMON_DIR/cog-supervisor"  "$TARGET_DIR/usr/lib/xuanji/cog-supervisor"

# 端侧启动发现/身份/入口 URL 下发（session-surface-protocol §12.1）：
# S45 先于 S50cog 执行——等网、持久身份、loopback httpd、后台发现循环。
# 真机不写 shu.conf：地址解析走 mDNS/DNS-SD 主路径，不预置 Shu IP
install -D -m 0755 "$XUANJI_COMMON_DIR/S45xuanji-bootstrap" "$TARGET_DIR/etc/init.d/S45xuanji-bootstrap"
install -D -m 0755 "$XUANJI_COMMON_DIR/xuanji-discovery"    "$TARGET_DIR/usr/lib/xuanji/xuanji-discovery"

# 板载 WiFi（CYW43455, SDIO）固件路径修正：brcmfmac 在 brcm/ 下搜索
# brcmfmac43455-sdio.{bin,clm_blob}，而 linux-firmware 的 43455 主体装在
# cypress/ 目录（NVRAM txt 已由 BCM43XXX 提供于 brcm/ 下）——补符号链接
FIRMWARE_DIR="$TARGET_DIR/lib/firmware"
if [ -f "$FIRMWARE_DIR/cypress/cyfmac43455-sdio.bin" ]; then
    ln -sf ../cypress/cyfmac43455-sdio.bin       "$FIRMWARE_DIR/brcm/brcmfmac43455-sdio.bin"
    ln -sf ../cypress/cyfmac43455-sdio.clm_blob  "$FIRMWARE_DIR/brcm/brcmfmac43455-sdio.clm_blob"
fi
# TODO(M2 真机)：蓝牙固件 BCM4345C0.hcd（Buildroot 无对应包，需从
# raspberrypi/firmware 仓库引入，放 brcm/BCM4345C0.hcd）+ bluez5_utils
