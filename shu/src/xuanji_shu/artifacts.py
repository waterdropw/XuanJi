"""Versioned, integrity-checked page artifact storage (G1 展示链路地基).

枢只消费**版本化页面制品**，不与具体生成实现耦合（docs/roadmap.md 生成式
Web 路线）。本存储是枢侧制品托管的最小实现：

* ``publish`` 追加不可变版本：同一制品的已发布版本**不可原地覆盖**，内容
  变更产生新版本；与最新版本内容一致时幂等返回（重复发布不产生垃圾版本）。
* ``resolve`` 读出内容并**重算 sha256** 验证完整性；调用方（编排器）还可
  携带决策中声明的期望完整性双重校验，拒绝陈旧或外来引用。
* ``artifact_id`` 限定为安全的文件名 slug，尺寸上限约束单制品内存占用。
* 配额管理：``enforce_quota`` 按 LRU 清理最久未访问的版本，防止边缘网关
  磁盘被无限增长的制品写满；``protected_ids``（如被页面引用的锁定引擎）
  永不驱逐，但其字节仍计入配额。

存储布局::

    <root>/<artifact_id>/v<version>          内容
    <root>/<artifact_id>/v<version>.meta.json  {version, integrity, size,
                                                content_type, published_at,
                                                last_accessed}
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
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
            "last_accessed": datetime.now(timezone.utc).isoformat(),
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
        # Update last-accessed timestamp for LRU tracking; best-effort only.
        try:
            self._touch_meta(artifact_id, meta["version"])
        except OSError:
            pass
        return {**meta, "content": content}

    def total_size_bytes(self) -> int:
        """Return the total size of all artifact versions in bytes."""
        total = 0
        if not self._root.is_dir():
            return 0
        for meta_path in self._root.glob(f"*/*{_META_SUFFIX}"):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                total += int(meta.get("size", 0))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
        return total

    def artifact_count(self) -> int:
        """Return the number of distinct artifact IDs."""
        if not self._root.is_dir():
            return 0
        return sum(1 for p in self._root.iterdir() if p.is_dir())

    def enforce_quota(
        self, max_total_bytes: int, protected_ids: Iterable[str] = (),
    ) -> dict:
        """Evict least-recently-accessed versions until under quota.

        ``protected_ids`` names artifacts that must never be evicted — for
        example the locked engine referenced by published scene pages. Their
        bytes still count toward the quota; if protected artifacts alone
        exceed it, eviction stops early and the caller observes the store
        over quota.

        Returns ``versions``/``bytes`` for evicted entries plus
        ``protected_versions``/``protected_bytes``.
        """
        protected = frozenset(protected_ids)
        if not self._root.is_dir():
            return {"versions": 0, "bytes": 0,
                    "protected_versions": 0, "protected_bytes": 0}

        # Collect all versions with metadata
        entries = []
        for artifact_dir in self._root.iterdir():
            if not artifact_dir.is_dir():
                continue
            artifact_id = artifact_dir.name
            for meta_path in artifact_dir.glob(f"v*{_META_SUFFIX}"):
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    version = int(meta_path.name[1:-len(_META_SUFFIX)])
                    entries.append({
                        "artifact_id": artifact_id,
                        "version": version,
                        "size": int(meta.get("size", 0)),
                        "last_accessed": meta.get("last_accessed", meta.get("published_at", "")),
                        "protected": artifact_id in protected,
                        "meta_path": meta_path,
                        "content_path": artifact_dir / f"v{version}",
                    })
                except (OSError, ValueError, json.JSONDecodeError):
                    continue

        total = sum(e["size"] for e in entries)
        protected_entries = [e for e in entries if e["protected"]]
        protected_versions = len(protected_entries)
        protected_bytes = sum(e["size"] for e in protected_entries)
        if total <= max_total_bytes:
            return {"versions": 0, "bytes": 0,
                    "protected_versions": protected_versions,
                    "protected_bytes": protected_bytes}

        # Sort by last_accessed ascending (oldest first)
        entries.sort(key=lambda e: e["last_accessed"])

        evicted_versions = 0
        freed_bytes = 0
        # Keep track of how many versions each artifact has left
        remaining: dict[str, int] = {}
        for e in entries:
            remaining[e["artifact_id"]] = remaining.get(e["artifact_id"], 0) + 1

        for entry in entries:
            if total - freed_bytes <= max_total_bytes:
                break
            if entry["protected"]:
                continue
            artifact_id = entry["artifact_id"]
            # Always keep at least the latest version of each artifact unless
            # we have no other choice (i.e., this is the only version left).
            is_latest = entry["version"] == self._latest_version(artifact_id)
            if is_latest and remaining[artifact_id] > 1:
                continue
            try:
                entry["content_path"].unlink(missing_ok=True)
                entry["meta_path"].unlink(missing_ok=True)
                freed_bytes += entry["size"]
                evicted_versions += 1
                remaining[artifact_id] -= 1
            except OSError:
                continue

        # Remove empty artifact directories
        for artifact_dir in self._root.iterdir():
            if artifact_dir.is_dir() and not any(artifact_dir.iterdir()):
                try:
                    artifact_dir.rmdir()
                except OSError:
                    pass

        return {"versions": evicted_versions, "bytes": freed_bytes,
                "protected_versions": protected_versions,
                "protected_bytes": protected_bytes}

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

    def _touch_meta(self, artifact_id: str, version: int) -> None:
        """Update the last_accessed timestamp in the metadata file."""
        artifact_dir = self._artifact_dir(artifact_id)
        meta_path = artifact_dir / f"v{version}{_META_SUFFIX}"
        if not meta_path.is_file():
            return
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["last_accessed"] = datetime.now(timezone.utc).isoformat()
        meta_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _latest_version(self, artifact_id: str) -> int:
        """Return the latest version number for an artifact, or 0."""
        artifact_dir = self._root / artifact_id
        if not artifact_dir.is_dir():
            return 0
        versions = sorted(
            int(p.name[1:-len(_META_SUFFIX)])
            for p in artifact_dir.glob(f"v*{_META_SUFFIX}")
        )
        return versions[-1] if versions else 0


def artifact_ref(meta: dict) -> dict[str, Any]:
    """Contract-shaped reference (``ArtifactRef`` payload) from store metadata."""
    return {
        "artifact_id": meta["artifact_id"],
        "version": meta["version"],
        "integrity": meta["integrity"],
    }
