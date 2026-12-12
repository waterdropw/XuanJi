#!/usr/bin/env bash
# A2UI 官方渲染器制品的可复现构建（璇玑枢固化的更新部署流程）。
#
# 设计决策（升级部署策略）：
# - 版本由 build/package-lock.json 锁定（npm ci 拒绝漂移），不自动跟随
#   上游 npm——0.x SDK 上游迭代快，自动同步会让端侧渲染行为漂移，而端侧
#   发布受 RAUC OTA 约束，节奏必然错位。
# - 渲染器不进 rootfs：作为版本化制品（a2ui-renderer）经枢 ArtifactStore
#   下发，host 页面相对 import ../a2ui-renderer/v<N> 自动跟版本——SDK 升级
#   不需要重新刷机。
# - 组件版本兼容性三重锚：协议版本（>=1.0）× catalog 指纹（模型侧
#   emit_decision 的 ui_catalog 必须与渲染端 basicCatalog v1 同源）×
#   vendored sha256（运行时完整性校验，见 web_runtime/a2ui/__init__.py）。
#
# 升级步骤：改 build/package.json 版本 → npm install 重生成 lock → 跑本
# 脚本（自动锁入 lockfile sha256 + npm tarball resolved/SRI + 工具链版本；
# upstream commit 需人工核对后更新 provenance.json）→【门禁】make e2e-shu
# （官方 fixture 渲染 + Book Now 交互闭环）。
# 构建位置：优先 docker（sha256 可复现性——esbuild/npm 版本变化会改变
# minify 输出，宿主机 node 版本人人不同会让 provenance 锚漂移）；docker
# 不可用时 fallback 宿主机并显式警告。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/shu/src/xuanji_shu/web_runtime/a2ui"
BUILD="$SRC/build"
IMAGE="${XUANJI_BUILD_IMAGE:-xuanji-build}"

if [ "${1:-}" != "--in-container" ]; then
  if command -v docker >/dev/null 2>&1 \
      && docker image inspect "$IMAGE" >/dev/null 2>&1 \
      && docker run --rm "$IMAGE" node --version >/dev/null 2>&1; then
    echo ">>> A2UI 渲染器制品在 docker（${IMAGE}）内构建（可复现 sha256）"
    exec docker run --rm -v "$ROOT":/repo -w /repo "$IMAGE" \
         bash /repo/scripts/build-a2ui-renderer.sh --in-container
  elif command -v docker >/dev/null 2>&1; then
    echo "!! 未找到含 node 的 $IMAGE 镜像；宿主机构建 fallback，sha256 可能与 CI 不一致。建议先 make docker 构建镜像。" >&2
  else
    echo "!! 无 docker；宿主机构建 fallback，sha256 可能与 CI 不一致。" >&2
  fi
fi

# --- 构建主体（宿主机直跑，或 docker 容器内 --in-container 调用）---
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# 1. 锁定版本安装：npm ci 以 lock 为准，package.json 与 lock 不一致直接失败。
#    entry 也拷进 WORK：esbuild 从入口文件位置解析 node_modules。
cp "$BUILD/package.json" "$BUILD/package-lock.json" \
   "$BUILD/entry.js" "$BUILD/info-entry.js" "$WORK/"
cd "$WORK"
npm ci --silent

# 2. 渲染器 bundle（浏览器 ESM 单文件）+ catalog 指纹提取 bundle（node）。
npx esbuild entry.js --bundle --format=esm --minify \
  --log-level=warning --outfile="$WORK/renderer.esm.min.js"
npx esbuild info-entry.js --bundle --platform=node --format=esm \
  --log-level=warning --outfile="$WORK/a2ui-info.mjs"
INFO="$(node "$WORK/a2ui-info.mjs")"
SHA="$(sha256sum "$WORK/renderer.esm.min.js" | cut -d' ' -f1)"
SIZE="$(wc -c < "$WORK/renderer.esm.min.js")"

# 3. 协议版本门禁：catalog 必须是 1.x（0.x 拒绝；主版本升级需重新评估）。
COMPONENTS="$(python3 -c "
import json, sys
info = json.loads('''$INFO''')
ver = str(info.get('protocol_version') or '')
if not ver.startswith('1.'):
    raise SystemExit(f'catalog protocol_version={ver!r}：要求 1.x；主版本升级需重新评估端侧兼容性')
comps = info.get('components') or []
print(','.join(sorted(comps)))
")"
if [ -z "$COMPONENTS" ]; then
  echo "FAIL: catalog 组件指纹提取为空" >&2
  exit 1
fi

# 4. 落库 + provenance 更新（幂等：其他字段保留）。
#    制品源码版本固化：lockfile sha256、npm tarball（resolved + SRI integrity）、
#    工具链版本与 upstream commit 一并锁入 provenance.json。
NODE_VER="$(node --version)"; NPM_VER="$(npm --version)"; ESBUILD_VER="$(npx esbuild --version)"
cp "$WORK/renderer.esm.min.js" "$SRC/renderer.esm.min.js"
INFO="$INFO" SHA="$SHA" SIZE="$SIZE" COMPONENTS="$COMPONENTS" SRC_DIR="$SRC" BUILD_DIR="$BUILD" \
NODE_VER="$NODE_VER" NPM_VER="$NPM_VER" ESBUILD_VER="$ESBUILD_VER" python3 - <<'PY'
import hashlib
import json
import os
import re
from pathlib import Path

src = Path(os.environ["SRC_DIR"])
build = Path(os.environ["BUILD_DIR"])
prov_path = src / "provenance.json"
prov = json.loads(prov_path.read_text())
info = json.loads(os.environ["INFO"])
sha = os.environ["SHA"]
size = int(os.environ["SIZE"])
components = sorted(os.environ["COMPONENTS"].split(","))

# 落库后重算一次，确保 sha 描述的就是最终文件。
actual = hashlib.sha256((src / "renderer.esm.min.js").read_bytes()).hexdigest()
if actual != sha:
    raise SystemExit(f"sha256 mismatch after copy: {actual} != {sha}")

# lockfile 是依赖树单一事实源：提取 @a2ui/* 的 registry tarball 与 SRI。
lock_path = build / "package-lock.json"
lock_bytes = lock_path.read_bytes()
lock_sha = hashlib.sha256(lock_bytes).hexdigest()
lock = json.loads(lock_bytes)
detail = {}
for name, version in sorted(prov["packages"].items()):
    entry = lock.get("packages", {}).get(f"node_modules/{name}") or {}
    if entry.get("version") != version:
        raise SystemExit(
            f"lockfile {name}={entry.get('version')!r} != provenance packages "
            f"{version!r}：升级请先改 package.json 并重新生成 lock"
        )
    resolved = entry.get("resolved") or ""
    integrity = entry.get("integrity") or ""
    if not resolved.startswith("https://registry.npmjs.org/") or not integrity.startswith("sha512-"):
        raise SystemExit(f"lockfile {name} 缺少 registry tarball / SRI integrity：拒绝无溯源构建")
    detail[name] = {"version": version, "resolved": resolved, "integrity": integrity}

upstream = prov.get("upstream") or {}
commit = str(upstream.get("commit", ""))
if not (7 <= len(commit) <= 40 and re.fullmatch(r"[0-9a-f]+", commit)):
    raise SystemExit("provenance upstream.commit 缺失或不是 git hash：制品必须可追溯到上游源码")

prov["upstream"] = upstream
prov["lockfile"] = {
    "path": "shu/src/xuanji_shu/web_runtime/a2ui/build/package-lock.json",
    "sha256": lock_sha,
}
prov["packages_detail"] = detail
prov["build"]["toolchain"] = {
    "node": os.environ["NODE_VER"],
    "npm": os.environ["NPM_VER"],
    "esbuild": os.environ["ESBUILD_VER"],
    "note": "docker（xuanji-build 镜像）内构建时与 CI 一致；宿主机构建（fallback）下 minify 字节可能不同——以 sha256 锚为准",
}
prov["build"]["catalog_fingerprint"] = {
    "catalog_id": info.get("catalog_id"),
    "protocol_version": info.get("protocol_version"),
    "components": components,
}
prov["files"]["renderer.esm.min.js"] = {
    "sha256": actual,
    "size_bytes": size,
}
prov_path.write_text(json.dumps(prov, indent=2, ensure_ascii=False) + "\n")
print(f"catalog fingerprint: protocol={info.get('protocol_version')} "
      f"components={len(components)}")
print(f"source anchors: lockfile={lock_sha[:12]} upstream={commit} "
      f"toolchain=node/{os.environ['NODE_VER']} esbuild/{os.environ['ESBUILD_VER']}")
PY

echo "OK sha256=$SHA size=$SIZE"
echo "升级门禁：本次变更必须过 make e2e-shu（官方 fixture 渲染 + 交互闭环）"
