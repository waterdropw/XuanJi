"""A2UI host 直渲页的 Design Token 主题制品（三层主题化第 1 层）。

设计裁决（docs-local/page-architecture-mechanisms.md §8.4.1，2026-12-11）：
surface 观感差的根因是没人覆盖官方默认 token 表，不是协议能力缺失——
vendored SDK 0.17.0 的默认主题即一组 CSS 自定义属性，以 ``:where()`` 零
特异性注入，官方注释明说允许页面样式按需覆盖。主题化是官方一等公民
扩展点，不需要动安全模型。

本模块注册 hub-only 的主题 CSS 制品：

* 主题源是枢源码内的受信 CSS 文件（纯 CSS variables，无选择器逻辑之外的
  任何内容），sha256 锚定——与 vendored 渲染器同一完整性纪律。
* 经枢 ArtifactStore 发布为 ``a2ui-theme-<name>/v<n>``；a2ui_host 页面
  （``a2ui_host.host_page_html``）按精确版本 URL fetch 后注入 ``<style>``。
* 模型侧永远只引用主题 id（``THEME_IDS`` 白名单枚举），永不产出 CSS；
  CSS/HTML/JS 全部来自 hub 署名的版本化制品，与三轨安全锚一致。
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

# 主题 id 白名单（模型可引用的全部枚举；hub 侧映射到制品）。
THEME_IDS = frozenset({"luckin-dark"})

THEME_ARTIFACT_PREFIX = "a2ui-theme-"
THEME_CONTENT_TYPE = "text/css; charset=utf-8"

# sha256 锚（与 vendored renderer 的 RENDERER_SHA256 同纪律）：主题源文件
# 被改动即视为新主题版本，必须先重算锚再发布。
_THEME_SHA256 = {
    "luckin-dark": "8dcb04300232bf8ee438dc28f76a9732ccd71819254b8b25092944ca86b6d058",
}

_THEME_DIR = Path(__file__).resolve().parent


def theme_artifact_id(name: str) -> str:
    """主题 id → 枢 ArtifactStore 制品 id（安全 slug，含主题名）。"""
    if name not in THEME_IDS:
        raise ValueError(f"unknown theme id: {name!r}")
    return f"{THEME_ARTIFACT_PREFIX}{name}"


def theme_artifact_ref(name: str, version: int) -> str:
    """主题制品的相对版本 URL（host 页 fetch 用，与 renderer import 同模式）。"""
    if version < 1:
        raise ValueError("version")
    return f"../{theme_artifact_id(name)}/v{version}"


@lru_cache(maxsize=None)
def theme_bytes(name: str) -> bytes:
    """主题 CSS 字节；完整性锚校验失败即拒绝发布。"""
    if name not in THEME_IDS:
        raise ValueError(f"unknown theme id: {name!r}")
    data = (_THEME_DIR / f"theme-{name}.css").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    expected = _THEME_SHA256[name]
    if digest != expected:
        raise RuntimeError(
            f"theme {name!r} integrity mismatch: {digest} != {expected}"
        )
    return data
