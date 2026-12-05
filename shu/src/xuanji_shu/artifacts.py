"""Versioned, integrity-checked page artifact storage (G1 展示链路地基).

枢只消费**版本化页面制品**，不与具体生成实现耦合（docs/roadmap.md 生成式
Web 路线）。本存储是枢侧制品托管的最小实现：

* ``publish`` 追加不可变版本：同一制品的已发布版本**不可原地覆盖**，内容
  变更产生新版本；与最新版本内容一致时幂等返回（重复发布不产生垃圾版本）。
* ``resolve`` 读出内容并**重算 sha256** 验证完整性；调用方（编排器）还可
  携带决策中声明的期望完整性双重校验，拒绝陈旧或外来引用。
* ``artifact_id`` 限定为安全的文件名 slug，尺寸上限约束单制品内存占用。

存储布局::

    <root>/<artifact_id>/v<version>          内容
    <root>/<artifact_id>/v<version>.meta.json  {version, integrity, size,
                                                content_type, published_at}
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_META_SUFFIX = ".meta.json"
_MAX_CONTENT_BYTES = 2 * 1024 * 1024


class ArtifactStore:
    """Filesystem-backed, append-only artifact store rooted at ``root``."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)

    def publish(
        self, artifact_id: str, content: str | bytes,
        content_type: str = "text/html; charset=utf-8",
    ) -> dict:
        """Publish one artifact version; returns its reference metadata."""
        if not _ID_PATTERN.match(artifact_id):
            raise ValueError("invalid artifact_id")
        if not isinstance(content_type, str) or not content_type.strip():
            raise ValueError("invalid content_type")
        data = content.encode("utf-8") if isinstance(content, str) else content
        if len(data) > _MAX_CONTENT_BYTES:
            raise ValueError("artifact content exceeds size limit")
        integrity = hashlib.sha256(data).hexdigest()

        latest = self.latest(artifact_id)
        if latest is not None and latest["integrity"] == integrity:
            # 幂等发布：与最新版本完全一致时不追加版本
            return latest

        version = 1 if latest is None else latest["version"] + 1
        artifact_dir = self._root / artifact_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "artifact_id": artifact_id,
            "version": version,
            "integrity": integrity,
            "size": len(data),
            "content_type": content_type,
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
        (artifact_dir / f"v{version}").write_bytes(data)
        (artifact_dir / f"v{version}{_META_SUFFIX}").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return meta

    def latest(self, artifact_id: str) -> dict | None:
        """Reference metadata of the newest version, or ``None``."""
        if not _ID_PATTERN.match(artifact_id):
            raise ValueError("invalid artifact_id")
        artifact_dir = self._root / artifact_id
        if not artifact_dir.is_dir():
            return None
        versions = sorted(
            int(p.name[1:-len(_META_SUFFIX)])
            for p in artifact_dir.glob(f"v*{_META_SUFFIX}")
        )
        return self._read_meta(artifact_dir, versions[-1]) if versions else None

    def resolve(
        self, artifact_id: str, version: int | None = None,
        *, expected_integrity: str | None = None,
    ) -> dict:
        """Load one version (default: latest), verify integrity, return content."""
        if version is None:
            meta = self.latest(artifact_id)
        else:
            meta = self._read_meta(self._artifact_dir(artifact_id), version)
        if meta is None:
            raise ValueError("artifact version not found")
        content = (self._artifact_dir(artifact_id) / f"v{meta['version']}").read_bytes()
        integrity = hashlib.sha256(content).hexdigest()
        if integrity != meta["integrity"]:
            raise ValueError("artifact integrity mismatch (stored)")
        if expected_integrity is not None and integrity != expected_integrity:
            raise ValueError("artifact integrity mismatch (requested)")
        return {**meta, "content": content}

    def url_path(self, artifact_id: str, version: int) -> str:
        """Device-reachable URL path for one version."""
        if not _ID_PATTERN.match(artifact_id) or version < 1:
            raise ValueError("invalid artifact reference")
        return f"/artifacts/{artifact_id}/v{version}"

    # -- internals ------------------------------------------------------------

    def _artifact_dir(self, artifact_id: str) -> Path:
        if not _ID_PATTERN.match(artifact_id):
            raise ValueError("invalid artifact_id")
        return self._root / artifact_id

    def _read_meta(self, artifact_dir: Path, version: int) -> dict:
        meta_path = artifact_dir / f"v{version}{_META_SUFFIX}"
        if version < 1 or not meta_path.is_file():
            raise ValueError("artifact version not found")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("version") != version:
            raise ValueError("artifact metadata mismatch")
        return meta


def artifact_ref(meta: dict) -> dict[str, Any]:
    """Contract-shaped reference (``ArtifactRef`` payload) from store metadata."""
    return {
        "artifact_id": meta["artifact_id"],
        "version": meta["version"],
        "integrity": meta["integrity"],
    }
