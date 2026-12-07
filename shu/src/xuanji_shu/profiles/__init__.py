"""Versioned generation-profile assets and a read-only registry.

A profile is a **data asset**, not code: it lives under
``profiles/<profile_id>/v<version>/`` as a manifest plus a system prompt.
The registry is read-only and caches loaded versions for its lifetime —
there is no file watching, so a pinned version cannot change under a
running worker.

Integrity covers the canonical manifest JSON and the raw prompt bytes,
which makes ``GenerationProfile.integrity`` the reproducible pin recorded
in provenance.

Rendering is literal placeholder replacement, never ``str.format``: a
prompt or future few-shot example that contains ``{`` / ``}`` must not
raise or be silently rewritten.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

COMPONENTS_PLACEHOLDER = "{components}"
DEFAULT_PROFILE_ID = "default"
DEFAULT_PROFILE_VERSION = 1
MANIFEST_NAME = "profile.json"

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_VERSION_DIR_PATTERN = re.compile(r"^v([0-9]+)$")


@dataclass(frozen=True)
class GenerationProfile:
    """One immutable profile version: manifest metadata + prompt asset."""

    id: str
    version: int
    name: str
    description: str
    integrity: str
    system_prompt: str


class ProfileRegistry:
    """Read-only loader for profile assets under ``root``.

    ``root`` defaults to this package (installed with the wheel); an
    external directory may be passed for deployment-side overrides. A
    missing or malformed profile fails loudly — silent fallback would
    make a wrong prompt look like a valid one.
    """

    def __init__(self, root: str | Path | Traversable | None = None) -> None:
        self._root = files(__package__) if root is None else root
        self._cache: dict[tuple[str, int], GenerationProfile] = {}

    def list_profiles(self) -> list[GenerationProfile]:
        """Every valid profile, newest version per id, sorted by id."""
        result: list[GenerationProfile] = []
        try:
            entries = sorted(self._root.iterdir(), key=lambda entry: entry.name)
        except OSError:
            return result
        for entry in entries:
            if not entry.is_dir() or not _ID_PATTERN.match(entry.name):
                continue
            version = self._latest_version(entry.name)
            if version is not None:
                result.append(self.get(entry.name, version))
        return result

    def get(
        self, profile_id: str = DEFAULT_PROFILE_ID,
        version: int | None = None,
    ) -> GenerationProfile:
        """Load one version (default: newest) and cache it."""
        if not _ID_PATTERN.match(profile_id):
            raise ValueError("invalid profile id")
        if version is None:
            version = self._latest_version(profile_id)
            if version is None:
                raise ValueError("profile not found")
        if type(version) is not int or version < 1:
            raise ValueError("invalid profile version")
        key = (profile_id, version)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        loaded = self._load(profile_id, version)
        self._cache[key] = loaded
        return loaded

    # -- internals ------------------------------------------------------------

    def _version_dir(self, profile_id: str, version: int) -> Traversable:
        return self._root / profile_id / f"v{version}"

    def _latest_version(self, profile_id: str) -> int | None:
        try:
            entries = list((self._root / profile_id).iterdir())
        except (FileNotFoundError, NotADirectoryError, OSError):
            return None
        versions = [
            int(match.group(1))
            for entry in entries
            if entry.is_dir() and (match := _VERSION_DIR_PATTERN.match(entry.name))
        ]
        return max(versions) if versions else None

    def _load(self, profile_id: str, version: int) -> GenerationProfile:
        directory = self._version_dir(profile_id, version)
        try:
            manifest_bytes = (directory / MANIFEST_NAME).read_bytes()
            manifest = json.loads(manifest_bytes)
        except (FileNotFoundError, NotADirectoryError, OSError, ValueError) as exc:
            raise ValueError("profile manifest unreadable") from exc
        if not isinstance(manifest, dict):
            raise ValueError("profile manifest must be an object")
        if manifest.get("id") != profile_id or manifest.get("version") != version:
            raise ValueError("profile manifest identity mismatch")
        prompt_name = manifest.get("system_prompt", "system.md")
        if (not isinstance(prompt_name, str) or not prompt_name
                or prompt_name != Path(prompt_name).name):
            raise ValueError("profile system_prompt must be a file name")
        try:
            prompt_bytes = (directory / prompt_name).read_bytes()
        except (FileNotFoundError, OSError) as exc:
            raise ValueError("profile system prompt unreadable") from exc
        try:
            prompt = prompt_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("profile system prompt is not UTF-8") from exc
        if COMPONENTS_PLACEHOLDER not in prompt:
            raise ValueError(
                f"profile {profile_id}:v{version} lacks {COMPONENTS_PLACEHOLDER}"
            )
        name = manifest.get("name", profile_id)
        description = manifest.get("description", "")
        if not isinstance(name, str) or not isinstance(description, str):
            raise ValueError("profile name/description must be strings")
        return GenerationProfile(
            id=profile_id,
            version=version,
            name=name,
            description=description,
            integrity=_integrity(manifest, prompt_bytes),
            system_prompt=prompt,
        )


def _integrity(manifest: dict, prompt_bytes: bytes) -> str:
    """Content hash over the canonical manifest and raw prompt bytes."""
    canonical = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256()
    digest.update(b"xuanji-profile\0")
    digest.update(canonical)
    digest.update(b"\0")
    digest.update(prompt_bytes)
    return digest.hexdigest()


_DEFAULT_REGISTRY = ProfileRegistry()


def load_system_prompt(
    profile_id: str = DEFAULT_PROFILE_ID,
    version: int | None = DEFAULT_PROFILE_VERSION,
) -> str:
    """Return the prompt template for one profile version."""
    return _DEFAULT_REGISTRY.get(profile_id, version).system_prompt


def render_system_prompt(
    components: list[str], template: str | None = None,
) -> str:
    """Fill the UI component list into a prompt template.

    ``template=None`` loads the shipped default profile. An explicit
    template (prompt-lab / A-B overrides) is used as-is and may omit the
    placeholder; replacement is literal so braces stay safe.
    """
    text = load_system_prompt() if template is None else template
    return text.replace(COMPONENTS_PLACEHOLDER, ", ".join(components))


def parse_profile_ref(ref: str) -> tuple[str, int | None]:
    """Parse ``"workbench"`` or ``"workbench:v2"`` into (id, version)."""
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("empty profile reference")
    profile_id, separator, raw_version = ref.strip().partition(":")
    if not _ID_PATTERN.match(profile_id):
        raise ValueError("invalid profile reference")
    if not separator:
        return profile_id, None
    if not raw_version.isdigit() or int(raw_version) < 1:
        raise ValueError("invalid profile version")
    return profile_id, int(raw_version)


def resolve_profile(
    ref: str | None, registry: ProfileRegistry | None = None,
) -> GenerationProfile:
    """Resolve a profile reference; ``None``/empty means the default."""
    registry = _DEFAULT_REGISTRY if registry is None else registry
    if ref is None or not str(ref).strip():
        return registry.get()
    profile_id, version = parse_profile_ref(ref)
    return registry.get(profile_id, version)
