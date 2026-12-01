# 璇玑OS 顶层构建入口
# Buildroot 作为外部依赖克隆到 buildroot/，璇玑定制全部在 buildroot-external/（BR2_EXTERNAL）。

.DEFAULT_GOAL := build

BUILDROOT_VERSION ?= 2026.08.2  # 2026.08 系列（WPE 2.50.5 / Cog 0.18.5 / wpebackend-fdo 1.16.1；构建前可到 buildroot.org 核对最新点版本）
BUILDROOT_DIR     := buildroot
BR2_EXTERNAL      := $(abspath buildroot-external)
JOBS              := $(shell nproc 2>/dev/null || sysctl -n hw.ncpu)

.PHONY: buildroot xuanji_qemu_aarch64_defconfig xuanji_rpi4_defconfig build build-rpi4 run smoke mock menuconfig linux-menuconfig clean distclean docker docker-run docker-shell

buildroot:
	@[ -d $(BUILDROOT_DIR)/.git ] || git clone --depth 1 --branch $(BUILDROOT_VERSION) \
	    https://gitlab.com/buildroot.org/buildroot.git $(BUILDROOT_DIR)

xuanji_qemu_aarch64_defconfig: $(BUILDROOT_DIR)
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) $@

build: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) -j$(JOBS)

$(BUILDROOT_DIR)/.config: | buildroot
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) xuanji_qemu_aarch64_defconfig

# 树莓派 4B 目标（M2：真机点亮）——Docker 构建，独立 output 卷（与 QEMU 产物隔离）
# 产物：镜像输出卷内 /output/images/sdcard.img（FAT32 boot + ext4 只读 rootfs，dd 到 SD 卡即用）
# 说明：QEMU 与 rpi4 各自独立构建目录/卷，切换目标不会互相冲掉已编产物
build-rpi4:
	OUTPUT_VOLUME=xuanji-output-rpi4 ./scripts/docker-build.sh \
	  'make -C buildroot O=/output BR2_EXTERNAL=/work/buildroot-external BR2_DL_DIR=/work/buildroot/dl BR2_JLEVEL=16 -j16 xuanji_rpi4_defconfig all > /work/build-rpi4.log 2>&1; echo "exit=$$?"; tail -3 /work/build-rpi4.log; ls -la /output/images/'

run: build
	./scripts/run-qemu.sh

# Docker 全量构建（macOS/Linux 双平台通用；Linux 本机可不用，见上方 build/run）
docker:
	./scripts/docker-build.sh

docker-run:
	./scripts/docker-build.sh run

docker-shell:
	./scripts/docker-build.sh shell

# P0 冒烟验证：引导标记 + inspector 探活 + monitor 截屏渲染判定（输出 smoke-screen.png）
smoke:
	./scripts/docker-build.sh ./scripts/smoke.sh

# M2：璇玑宸 mock（宿主机起 HTTP+WebSocket，guest 经 10.0.2.2 直连；
# 终端会打印建连/op 落库/cmd 回执延迟，即“指令下发 <200ms”验收实测）
MOCK_PORT ?= 8080
mock:
	PORT=$(MOCK_PORT) python3 scripts/chen-mock.py

menuconfig: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) menuconfig

linux-menuconfig: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) linux-menuconfig

clean:
	-$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) clean

distclean:
	rm -rf $(BUILDROOT_DIR)
