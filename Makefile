# 璇玑OS 顶层构建入口
# Buildroot 作为外部依赖克隆到 buildroot/，璇玑定制全部在 buildroot-external/（BR2_EXTERNAL）。

.DEFAULT_GOAL := build

BUILDROOT_VERSION ?= 2026.08.2  # 2026.08 系列（WPE 2.50.5 / Cog 0.18.5 / wpebackend-fdo 1.16.1；构建前可到 buildroot.org 核对最新点版本）
BUILDROOT_DIR     := buildroot
BR2_EXTERNAL      := $(abspath buildroot-external)
JOBS              := $(shell nproc 2>/dev/null || sysctl -n hw.ncpu)

.PHONY: buildroot xuanji_qemu_aarch64_defconfig xuanji_rpi4_defconfig build build-rpi4 run smoke menuconfig linux-menuconfig clean distclean docker docker-run docker-shell shu-test shu-run shu-dev agent-run agent-dev test-offline model-contract-test e2e-shu e2e-single e2e-dual e2e-regression a2ui-renderer-build g0-probe g0-probe-qemu prompt-lab demo demo-device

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
# 注意：defconfig 与 all 必须两步——卷内无 .config 时 make 一次解析
# "defconfig all" 会因 all 先于配置生成而报 "Please configure Buildroot first"
build-rpi4:
	OUTPUT_VOLUME=xuanji-output-rpi4 ./scripts/docker-build.sh \
	  'make -C buildroot O=/output BR2_EXTERNAL=/work/buildroot-external BR2_DL_DIR=/work/buildroot/dl BR2_JLEVEL=16 xuanji_rpi4_defconfig && \
	   make -C buildroot O=/output BR2_EXTERNAL=/work/buildroot-external BR2_DL_DIR=/work/buildroot/dl BR2_JLEVEL=16 -j16 all > /work/build-rpi4.log 2>&1; \
	   echo "exit=$$?"; tail -3 /work/build-rpi4.log; ls -la /output/images/'

run: build
	./scripts/run-qemu.sh

# 开箱 demo：默认纯浏览器（虚拟设备 shim，无需 Docker/QEMU）；
# SHU_WITH_DEVICE=1 make demo 走真机形态（容器内 GL/virgl QEMU）。
demo:
	./scripts/demo.sh

demo-device:
	SHU_WITH_DEVICE=1 ./scripts/demo.sh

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

# 璇玑枢全链路 e2e：宿主璇玑枢+Agent ↔ QEMU 端侧（注册/下发/触控闭环/重放/灭屏）
e2e-shu:
	./scripts/e2e-shu.sh

e2e-single:
	SHU_SINGLE_ONLY=1 ./scripts/e2e-shu.sh

e2e-dual: e2e-shu

# 每日定时回归：离线单测（含模型网关契约）+ 单 QEMU 完整链路。
# cron 示例：0 3 * * * cd /path/to/XuanJi && make e2e-regression >> output/e2e-regression.log 2>&1
e2e-regression: test-offline e2e-single

# A2UI 官方渲染器制品可复现构建（优先 docker 内，sha256 可复现）。
# 升级：改 shu/src/xuanji_shu/web_runtime/a2ui/build/package.json 版本 +
# npm install 重生成 lock → make a2ui-renderer-build → make e2e-shu 门禁。
a2ui-renderer-build:
	./scripts/build-a2ui-renderer.sh

# G0 WebGL 能力探测：托管探针页并收集端侧报告（roadmap "生成式 Web 展示上限验证" G0）
# 宿主机浏览器： http://127.0.0.1:8899/probe.html?report=http://127.0.0.1:8899/report
# QEMU 端侧：   设备浏览器打开 http://10.0.2.2:8899/probe.html?report=http://10.0.2.2:8899/report
# QEMU_GL=1 走 virgl GL 加速（近似真机 GPU 路径）；默认 llvmpipe 软件渲染验逻辑
G0_PROBE_OUTPUT ?= output/g0-probe
g0-probe:
	mkdir -p "$(G0_PROBE_OUTPUT)"
	uv run --locked --project shu python -m xuanji_shu.web_runtime.g0webgl --out "$(G0_PROBE_OUTPUT)"

# G0 端侧自动实测：QEMU 内以 virgl（QEMU_GL=1）加载探针并归档报告。
# 兼容 macOS Docker（Xvfb + GTK GL）与 Linux（原生 GL/DRM）；G0_GL=0 做软渲染对照。
g0-probe-qemu:
	./scripts/g0-probe-qemu.sh

menuconfig: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) menuconfig

linux-menuconfig: $(BUILDROOT_DIR)/.config
	$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) linux-menuconfig

# Prompt Lab: 单页面 Web 工具，用于 prompt 调试和页面生成验证
# 生成页面后可一键发送到 QEMU 进行端侧验证
prompt-lab:
	uv run --project shu python scripts/prompt_lab.py --port 8080

# Shu 垂直切片（宿主机 Python 服务，uv 管理，独立于 Buildroot 目标）
shu-test:
	uv run --locked --project shu pytest -q -m 'not real_model' shu/tests

test-offline: shu-test
	node --test scripts/test-shell.js

MODEL_CONTRACT_OUTPUT ?= $(if $(SHU_MODEL_CONTRACT_OUTPUT),$(SHU_MODEL_CONTRACT_OUTPUT),output/model-contract)
model-contract-test:
	mkdir -p "$(MODEL_CONTRACT_OUTPUT)"
	SHU_MODEL_CONTRACT_OUTPUT="$(MODEL_CONTRACT_OUTPUT)" uv run --locked --project shu pytest -q -m real_model shu/tests/test_real_model_contract.py

shu-run:
	uv run --locked --project shu xuanji-shu

shu-dev:
	uv run --locked --project shu xuanji-shu-dev

agent-run:
	uv run --locked --project shu xuanji-agent

agent-dev:
	uv run --locked --project shu xuanji-agent-dev

clean:
	-$(MAKE) -C $(BUILDROOT_DIR) BR2_EXTERNAL=$(BR2_EXTERNAL) clean

distclean:
	rm -rf $(BUILDROOT_DIR)
