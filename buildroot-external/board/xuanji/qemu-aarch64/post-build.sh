#!/bin/sh
# 璇玑OS post-build：只读镜像的最后修整
set -e

TARGET_DIR="$1"
XUANJI_COMMON_DIR="$(dirname "$0")/../common"

# 增量构建不会自动删除已移除的 overlay 文件；清理同名旧字体子集。
rm -f "$TARGET_DIR/usr/share/fonts/xuanji/xuanji-subset.ttf"
test -s "$TARGET_DIR/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc"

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

# 共享的 Cog 启动脚本：QEMU 与 rpi4 真机目标都安装（e2e-m2.sh / smoke.sh
# 都需要壳页面）。RAUC 演练（scripts/rauc-drill.sh）的串口解析用 marker
# 提取（==DnS==…==DnE==），对 Cog 日志噪声免疫；另在演练 login 后主动
# S50cog stop 双保险——两个场景不再互斥（历史坑：曾为此整个移除 Cog）。
install -D -m 0755 "$XUANJI_COMMON_DIR/S50cog"          "$TARGET_DIR/etc/init.d/S50cog"
install -D -m 0755 "$XUANJI_COMMON_DIR/cog-supervisor"  "$TARGET_DIR/usr/lib/xuanji/cog-supervisor"

# 端侧启动发现/身份/入口 URL 下发（session-surface-protocol §12.1）：
# S45 先于 S50cog 执行——等网、持久身份、loopback httpd、后台发现循环
install -D -m 0755 "$XUANJI_COMMON_DIR/S45xuanji-bootstrap" "$TARGET_DIR/etc/init.d/S45xuanji-bootstrap"
install -D -m 0755 "$XUANJI_COMMON_DIR/xuanji-discovery"    "$TARGET_DIR/usr/lib/xuanji/xuanji-discovery"

# QEMU 开发目标：slirp 不支持 mDNS 多播，写死开发回退地址（10.0.2.2 =
# 宿主侧中继/璇玑枢）。真机（rpi4）不写此文件，走 mDNS 主路径
mkdir -p "$TARGET_DIR/etc/xuanji"
echo "SHU_ADDR=10.0.2.2:8000" > "$TARGET_DIR/etc/xuanji/shu.conf"
