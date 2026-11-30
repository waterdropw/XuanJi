# 璇玑OS 顶层构建入口
# Buildroot 作为外部依赖克隆到 buildroot/，璇玑定制全部在 buildroot-external/（BR2_EXTERNAL）。

.DEFAULT_GOAL := build

BUILDROOT_VERSION ?= 2026.08.2  # 2026.08 系列（WPE 2.50.5 / Cog 0.18.5 / wpebackend-fdo 1.16.1；构建前可到 buildroot.org 核对最新点版本）
BUILDROOT_DIR     := buildroot
BR2_EXTERNAL      := $(abspath buildroot-external)
JOBS              := $(shell nproc 2>/dev/null || sysctl -n hw.ncpu)

.PHONY: buildroot xuanji_qemu_aarch64_defconfig build run smoke menuconfig linux-menuconfig clean distclean docker docker-run docker-shell

buildroot:
	@[ -d $(BUILDROOT_DIR)/.git ] || git clone --depth 1 --branch $(BUILDROOT_VERSION) \
	    https://gitlab.com/buildroot.org/buildroot.git $(BUILDROOT_DIR)

xuanji_qemu_aarch64_defconfig: $(BUILDROOT_DIR)
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) $@

build: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) -j$(JOBS)

$(BUILDROOT_DIR)/.config: | buildroot
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) xuanji_qemu_aarch64_defconfig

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

menuconfig: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) menuconfig

linux-menuconfig: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) linux-menuconfig

clean:
	-$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) clean

distclean:
	rm -rf $(BUILDROOT_DIR)
