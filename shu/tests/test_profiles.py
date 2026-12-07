"""Phase 1: versioned profile manifest, registry and reference selector."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from xuanji_shu import profiles


def _write_profile(
    root: Path, profile_id: str = "workbench", version: int = 1,
    *, description: str = "d", prompt: str = "p {components}",
) -> Path:
    directory = root / profile_id / f"v{version}"
    directory.mkdir(parents=True)
    (directory / profiles.MANIFEST_NAME).write_text(json.dumps({
        "id": profile_id,
        "version": version,
        "name": "Workbench",
        "description": description,
        "system_prompt": "system.md",
    }), encoding="utf-8")
    (directory / "system.md").write_text(prompt, encoding="utf-8")
    return directory


def test_default_profile_is_shipped_with_manifest_and_prompt():
    profile = profiles.ProfileRegistry().get()
    assert (profile.id, profile.version) == ("default", 1)
    assert len(profile.integrity) == 64
    assert int(profile.integrity, 16) >= 0
    assert profiles.COMPONENTS_PLACEHOLDER in profile.system_prompt
    # Phase 0 API stays equivalent.
    assert profile.system_prompt == profiles.load_system_prompt()
    assert profiles.resolve_profile(None).integrity == profile.integrity


def test_registry_lists_newest_version_per_id(tmp_path):
    root = tmp_path / "profiles"
    _write_profile(root, version=1, prompt="v1 {components}")
    _write_profile(root, version=3, prompt="v3 {components}")
    registry = profiles.ProfileRegistry(root=root)
    assert [(p.id, p.version) for p in registry.list_profiles()] == [
        ("workbench", 3)
    ]
    assert registry.get("workbench", 1).system_prompt == "v1 {components}"
    assert registry.get("workbench").version == 3
    # Loads are cached per registry instance.
    assert registry.get("workbench", 3) is registry.get("workbench", 3)


def test_integrity_covers_manifest_and_prompt(tmp_path):
    manifest_a = tmp_path / "a"
    manifest_b = tmp_path / "b"
    prompt_c = tmp_path / "c"
    _write_profile(manifest_a, description="one")
    _write_profile(manifest_b, description="two")
    _write_profile(prompt_c, prompt="different {components}")
    digests = {
        profiles.ProfileRegistry(root=root).get("workbench").integrity
        for root in (manifest_a, manifest_b, prompt_c)
    }
    assert len(digests) == 3


def test_parse_and_resolve_profile_refs():
    assert profiles.parse_profile_ref("workbench") == ("workbench", None)
    assert profiles.parse_profile_ref("workbench:2") == ("workbench", 2)
    assert profiles.parse_profile_ref("default:1") == ("default", 1)
    for bad in ("", " ", ":1", "Workbench", "workbench:0",
                "workbench:x", "../evil", "workbench:"):
        with pytest.raises(ValueError):
            profiles.parse_profile_ref(bad)


def test_missing_or_malformed_profile_fails_loudly(tmp_path):
    with pytest.raises(ValueError):
        profiles.ProfileRegistry(root=tmp_path).get("missing")

    broken = tmp_path / "broken" / "v1"
    broken.mkdir(parents=True)
    (broken / profiles.MANIFEST_NAME).write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        profiles.ProfileRegistry(root=tmp_path).get("broken", 1)

    # Manifest identity must match the directory it was loaded from.
    mismatch = _write_profile(tmp_path, profile_id="mismatch")
    (mismatch / profiles.MANIFEST_NAME).write_text(json.dumps({
        "id": "other", "version": 1, "system_prompt": "system.md",
    }), encoding="utf-8")
    with pytest.raises(ValueError):
        profiles.ProfileRegistry(root=tmp_path).get("mismatch", 1)


def test_prompt_asset_must_keep_components_placeholder(tmp_path):
    root = tmp_path / "profiles"
    _write_profile(root, prompt="no placeholder")
    with pytest.raises(ValueError):
        profiles.ProfileRegistry(root=root).get("workbench", 1)
