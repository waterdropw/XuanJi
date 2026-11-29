# 璇玑外部树 —— 自定义包（如璇玑枢 agent、壳页面包）的 .mk 在此引入。
# 目前所有定制通过 defconfig + rootfs overlay 完成，暂无自定义包。

# 覆盖：WPE WebKit 自 2.46 起内嵌 Skia 渲染（USE_SKIA=ON），Skia 的 CMake
# 强制 find_package(Fontconfig 2.13.0 REQUIRED)。但上游 Buildroot 的 wpewebkit
# 包未把 fontconfig 声明为依赖，导致并行构建时 wpewebkit 的 configure 先于
# fontconfig 安装而失败（"Could NOT find Fontconfig"）。
#
# 下面这行会让 fontconfig 出现在 `wpewebkit-show-depends` 里（变量确实被追加了），
# 但受 Buildroot 包 eval 时序所限，这条依赖不会真正进入并行构建的拓扑序。
# 因此可靠的兜底在 scripts/docker-build.sh：先显式 `make fontconfig` 再全量构建。
WPEWEBKIT_DEPENDENCIES += fontconfig
