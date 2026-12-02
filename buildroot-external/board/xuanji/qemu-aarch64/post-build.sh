#!/bin/sh
# 璇玑OS post-build：只读镜像的最后修整
set -e

TARGET_DIR="$1"
XUANJI_COMMON_DIR="$(dirname "$0")/../common"

# 根文件系统只读：修正 fstab（根 ro，易变目录 tmpfs）
# 注：/var 不需要整挂 tmpfs——Buildroot 骨架已将 /var/cache、/var/log
# 软链到 /tmp、/var/run 软链到 /run（均为 tmpfs）；实测挂 /var 会报
# EINVAL 且遮住 /var/lib。Web 进程的 HOME/XDG 可写目录由 cog-supervisor
# 重定向到 /tmp 下（WebKit 往只读的 /root 写数据会直接崩溃）。
# data 用 UUID= 挂载（busybox mount 不解析 PARTUUID= 语法；该 UUID 在
# post-image.sh mkfs.ext4 -U 固定）
cat > "$TARGET_DIR/etc/fstab" <<'EOF'
/dev/root	/		ext4	ro,noatime	0 0
UUID=7F1A3B88-2D5C-4E6F-8A9B-0C1D2E3F4A5B	/data	ext4	rw,noatime	0 1
tmpfs		/tmp		tmpfs	mode=1777	0 0
tmpfs		/run		tmpfs	mode=0755	0 0
proc		/proc		proc	defaults	0 0
sysfs		/sys		sysfs	defaults	0 0
devpts		/dev/pts	devpts	defaults,gid=5,mode=620	0 0
EOF

# data 分区挂载点（A/B 升级重启后保留的持久数据：壳页面状态等）
mkdir -p "$TARGET_DIR/data"

# RAUC keyring（bundle 签名验签；开发期放自签开发证书，量产换正式 CA
# 证书后覆盖同路径即可，system.conf [keyring] path 不变。
# 注：RAUC 的 keyring path 指向单个 PEM 文件（目录形式在 1.15 报
# "failed to load CA file"，历史坑））
install -D -m 0644 "$XUANJI_COMMON_DIR/rauc-dev.crt" "$TARGET_DIR/etc/rauc/keyring.pem"

# QEMU 调试镜像：串口直出 root shell（无 login）——供 e2e/演练脚本自动注入
# 命令（rauc-drill.sh 等）；量产镜像（真机）不带此改动，串口走 getty login。
sed -i 's|^ttyAMA0::respawn:/sbin/getty.*|ttyAMA0::respawn:-/bin/sh|' \
    "$TARGET_DIR/etc/inittab"

# Cog 运行需要的运行时目录（tmpfs 上，启动脚本负责创建）
mkdir -p "$TARGET_DIR/usr/share/xuanji"

# 共享的 Cog 启动脚本：rpi4 真机目标安装自启；QEMU 演练镜像【不装】——
# M3 A/B OTA 演练不需要浏览器，且 Cog/WPE 会持续往串口刷 DEBUG 日志
# （libsoup/Cog-DRM），直接干扰演练脚本的串口命令解析（历史坑：
# scripts/rauc-drill.sh 阶段 1 反复失败）。恢复 M2 QEMU 冒烟
# （scripts/smoke.sh）时重新启用下面两行。
# install -D -m 0755 "$XUANJI_COMMON_DIR/S50cog"          "$TARGET_DIR/etc/init.d/S50cog"
# install -D -m 0755 "$XUANJI_COMMON_DIR/cog-supervisor"  "$TARGET_DIR/usr/lib/xuanji/cog-supervisor"
rm -f "$TARGET_DIR/etc/init.d/S50cog"   # 清理旧构建残留（post-build 不删已存在文件）
