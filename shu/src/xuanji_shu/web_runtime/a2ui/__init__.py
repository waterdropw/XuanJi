"""锁定的 A2UI v1.0 官方渲染器制品（完全兼容路线 P0 收口）。

制品选型结论（docs/display-composition.md A2UI SDK 集成路线）：

* **形态**：``@a2ui/web_core``（协议消息/状态/表达式求值）+ ``@a2ui/lit``
  （web components 渲染器）+ 官方 basic catalog v1（18 组件 + formatString
  等函数），esbuild 打包为自包含单 ESM（``renderer.esm.min.js``，sha256 见
  ``RENDERER_SHA256``）。v1.0 协议语义由 web_core message-processor 原生
  支持（``compareSemVer >= 1.0``）。
* **Scene3D 宿主组件（SDK 直渲页扩展）**：构建入口在官方 basic catalog 之上
  经 ``basicCatalog.withEntries()`` 派生 host catalog（catalogId/函数集不变），
  注册 Scene3D 自定义组件（仿官方 Video 组件形态：``spec()`` 注解 zod schema、
  元素继承 ``@a2ui/lit`` 的 ``A2uiLitElement``，tagName ``xuanji-scene3d``）。
  这是对上游自定义组件扩展面的正式使用，不改官方包源码；catalog 指纹仍
  锚定上游 basic catalog 18 组件（Scene3D 是页级扩展，不进指纹）。
* **更新部署流程（已固化为枢的一部分）**：``scripts/build-a2ui-renderer.sh``
  ——版本由 ``build/package-lock.json`` 锁定（npm ci 拒绝漂移），构建位置
  优先 docker（``xuanji-build`` 镜像，可复现 sha256；宿主机构建会显式警告），
  产物 sha256 + catalog 指纹自动写入 ``provenance.json``。**升级 = 改版本号
  + 重跑构建 + 过 ``make e2e-shu`` 门禁**；不自动跟随上游 0.x npm。
* **加载方式**：渲染器作为**独立版本化制品**（``a2ui-renderer``）经枢
  ``POST /v1/artifacts`` 发布，host 页面制品以精确版本 URL 动态 ``import()``
  （与 three.js r170 同模式）。PageView iframe 是 sandbox opaque origin，
  跨源导入依赖枢制品路由的 ``Access-Control-Allow-Origin: *``。渲染器不进
  rootfs——SDK 升级走制品通道，不需要重新刷机。
* **组件版本兼容性锚**：模型侧 ``emit_decision`` 下发的 ``ui_catalog`` 必须
  与渲染端 basicCatalog v1 同源（``BASIC_CATALOG_COMPONENTS`` 是单一事实源
  指纹）；协议版本必须 1.x。两端不一致时枢侧受信适配（a2ui_compat）仍是
  低配壳页 fallback，SDK 渲染器用于完全兼容路径。

许可证：Apache-2.0（上游 a2ui-project/a2ui，见 provenance.json）。
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

RENDERER_ARTIFACT_ID = "a2ui-renderer"
RENDERER_CONTENT_TYPE = "text/javascript; charset=utf-8"

# SDK 版本与协议兼容面（升级时由 build 脚本与 provenance.json 同步更新）。
SDK_VERSIONS = {"@a2ui/web_core": "0.17.0", "@a2ui/lit": "0.17.0"}
PROTOCOL_VERSION = "1.0"
CATALOG_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"

# 官方 basic catalog v1 组件集单一事实源（模型侧 ui_catalog 校验基准）。
BASIC_CATALOG_COMPONENTS = frozenset({
    "AudioPlayer", "Button", "Card", "CheckBox", "ChoicePicker", "Column",
    "DateTimeInput", "Divider", "Icon", "Image", "List", "Modal", "Row",
    "Slider", "Tabs", "Text", "TextField", "Video",
})

RENDERER_SHA256 = "23ec740d2af0b6402a327ac253416164589852b051448714c182b1dc122cd2cb"

# 制品源码版本锚（升级 = 改 lockfile 版本 + 重跑构建 + e2e 门禁）：
# package-lock.json 是依赖树的单一事实源，哈希被修改即视为版本变更。
RENDERER_LOCKFILE_SHA256 = (
    "a771bcdf64e82b0ff22d255d9f338c3fc8bb1f708ee16a37a854a87412ad53cc"
)

_RENDERER_PATH = Path(__file__).resolve().parent / "renderer.esm.min.js"
_LOCKFILE_PATH = Path(__file__).resolve().parent / "build" / "package-lock.json"
_PROVENANCE_PATH = Path(__file__).resolve().parent / "provenance.json"


@lru_cache(maxsize=1)
def renderer_bytes() -> bytes:
    """Vendored renderer bundle; integrity is asserted against RENDERER_SHA256."""
    data = _RENDERER_PATH.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != RENDERER_SHA256:
        raise RuntimeError(
            f"vendored A2UI renderer integrity mismatch: {digest} != {RENDERER_SHA256}"
        )
    return data


@lru_cache(maxsize=1)
def provenance() -> dict:
    """构建溯源记录；与模块常量、lockfile 实文交叉校验（防漂移）。

    制品源码版本固化链（任一环节不一致即拒绝）：

    1. ``RENDERER_LOCKFILE_SHA256`` ↔ vendored ``build/package-lock.json``
       实文哈希（依赖树未被改动）↔ ``provenance.json`` 的 ``lockfile`` 记录；
    2. ``SDK_VERSIONS`` ↔ lockfile 内 ``@a2ui/*`` 包版本 ↔ ``packages_detail``
       （npm registry tarball ``resolved`` URL + ``integrity`` 子资源哈希）；
    3. ``upstream``（monorepo commit）与 ``build.toolchain`` 存在且形态合法；
    4. ``RENDERER_SHA256`` ↔ vendored bundle 实文 ↔ provenance ``files``。
    """
    record = json.loads(_PROVENANCE_PATH.read_text())
    files = record["files"]["renderer.esm.min.js"]
    if files["sha256"] != RENDERER_SHA256:
        raise RuntimeError(
            "provenance sha256 disagrees with module constant: "
            f"{files['sha256']} != {RENDERER_SHA256} — rerun "
            "scripts/build-a2ui-renderer.sh after bumping versions"
        )
    lockfile = record.get("lockfile") or {}
    if lockfile.get("sha256") != RENDERER_LOCKFILE_SHA256:
        raise RuntimeError(
            "provenance lockfile sha256 disagrees with module constant — "
            "package-lock.json changed without a renderer rebuild"
        )
    actual_lock = hashlib.sha256(_LOCKFILE_PATH.read_bytes()).hexdigest()
    if actual_lock != RENDERER_LOCKFILE_SHA256:
        raise RuntimeError(
            "vendored package-lock.json drifted from RENDERER_LOCKFILE_SHA256: "
            f"{actual_lock} != {RENDERER_LOCKFILE_SHA256} — bump SDK_VERSIONS, "
            "rebuild and pass the e2e gate"
        )
    if record["packages"] != SDK_VERSIONS:
        raise RuntimeError(
            f"provenance packages disagree with module constant: "
            f"{record['packages']} != {SDK_VERSIONS}"
        )
    detail = record.get("packages_detail") or {}
    for name, version in SDK_VERSIONS.items():
        entry = detail.get(name) or {}
        if entry.get("version") != version:
            raise RuntimeError(
                f"packages_detail[{name!r}] version {entry.get('version')!r} "
                f"!= {version!r} — the lockfile is the source of truth"
            )
        if not str(entry.get("resolved", "")).startswith(
                (record.get("upstream", {}).get("npm_registry", "https://"))):
            raise RuntimeError(
                f"packages_detail[{name!r}] resolved must point at the npm "
                f"registry tarball, got {entry.get('resolved')!r}"
            )
        if not str(entry.get("integrity", "")).startswith("sha512-"):
            raise RuntimeError(
                f"packages_detail[{name!r}] integrity must be an SRI sha512"
            )
    upstream = record.get("upstream") or {}
    commit = str(upstream.get("commit", ""))
    if not (7 <= len(commit) <= 40 and all(c in "0123456789abcdef" for c in commit)):
        raise RuntimeError(
            f"upstream commit {commit!r} is not a git hash — the renderer "
            "artifact must stay traceable to upstream source"
        )
    if not (record.get("build", {}).get("toolchain") or {}).get("node"):
        raise RuntimeError(
            "provenance build.toolchain missing — build-a2ui-renderer.sh "
            "records the node/npm versions the bundle was produced with"
        )
    fingerprint = record["build"]["catalog_fingerprint"]
    if not str(fingerprint["protocol_version"]).startswith("1."):
        raise RuntimeError(
            f"catalog protocol_version {fingerprint['protocol_version']!r} "
            "is outside the supported 1.x range"
        )
    if set(fingerprint["components"]) != BASIC_CATALOG_COMPONENTS:
        raise RuntimeError(
            "catalog fingerprint components disagree with "
            "BASIC_CATALOG_COMPONENTS — the model-facing ui_catalog and the "
            "renderer must come from the same catalog"
        )
    return record
