#!/bin/sh
# 璇玑OS rpi4 post-build：只读镜像的最后修整（与 QEMU 目标同策略）
set -e

TARGET_DIR="$1"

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
