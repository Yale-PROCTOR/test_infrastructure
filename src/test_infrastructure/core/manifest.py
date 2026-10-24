from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

import tomlkit
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

MANIFEST_FILENAME = "testinfra.toml"
PROCTOR_FILENAME = "proctor.toml"


class TestinfraManifest(BaseModel):
    """Schema for testinfra.toml metadata stored in the project root."""

    model_config = ConfigDict(frozen=True)

    strategy: str
    target_kind: Literal["lib", "bin"] | None = None
    version: str = "0.1.0"
    metadata: dict[str, Any] = Field(default_factory=dict)


def write_manifest(
    project_dir: Path,
    strategy: str,
    target_kind: str | None = None,
    version: str = "0.1.0",
    metadata: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Path:
    """Writes testinfra.toml manifest into project_dir."""
    doc = tomlkit.document()
    doc["strategy"] = strategy
    if target_kind:
        doc["target_kind"] = target_kind
    doc["version"] = version

    meta = dict(metadata or {})
    meta.update(kwargs)
    for k, v in meta.items():
        doc[k] = v

    manifest_path = project_dir / MANIFEST_FILENAME
    manifest_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return manifest_path


def read_manifest(project_dir: Path) -> TestinfraManifest | None:
    """Reads testinfra.toml manifest from project_dir.

    Returns None if not found or invalid.
    """
    manifest_path = project_dir / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    try:
        data = tomlkit.parse(manifest_path.read_text(encoding="utf-8"))
        strategy = str(data.get("strategy", "")).strip()
        if not strategy:
            logger.warning("Manifest %s missing 'strategy' field", manifest_path)
            return None
        version = str(data.get("version", "0.1.0")).strip()
        raw_kind = data.get("target_kind")
        target_kind = str(raw_kind).strip() if raw_kind else None
        extra_meta = {
            k: v.unwrap() if hasattr(v, "unwrap") else v
            for k, v in data.items()
            if k not in ("strategy", "version", "target_kind")
        }
        return TestinfraManifest(
            strategy=strategy,
            target_kind=target_kind if target_kind in ("lib", "bin") else None,  # type: ignore[arg-type]
            version=version,
            metadata=extra_meta,
        )
    except Exception as e:
        logger.warning("Failed to parse manifest %s: %s", manifest_path, e)
        return None


def read_project_strategy(project_dir: Path) -> str | None:
    """Reads the test strategy declared in testinfra.toml.

    Returns None if missing or invalid.
    """
    manifest = read_manifest(project_dir)
    return manifest.strategy if manifest else None


def read_testinfra_target_kind(project_dir: Path) -> str | None:
    """Reads the target_kind declared in testinfra.toml.

    Returns None if missing or invalid.
    """
    manifest = read_manifest(project_dir)
    return manifest.target_kind if manifest else None


def read_proctor_target_kind(project_dir: Path) -> str | None:
    """Reads the target kind declared in proctor.toml under project_dir.

    Returns 'bin' or 'lib', or None if missing or unrecognized.
    """
    path = project_dir / PROCTOR_FILENAME
    if not path.is_file():
        return None
    try:
        data = tomlkit.parse(path.read_text(encoding="utf-8"))
        raw = data.get("target_kind") or data.get("project_kind")
        if not raw:
            return None
        mapping: dict[str, str] = {
            "executable": "bin",
            "bin": "bin",
            "library": "lib",
            "lib": "lib",
        }
        return mapping.get(str(raw).strip().lower())
    except Exception as e:
        logger.warning("Failed to parse proctor manifest %s: %s", path, e)
        return None


_reported_kind_disagreements: set[tuple[str, str, str, str]] = set()


def resolve_declared_target_kind(
    project_dir: Path,
    requested: str | None = None,
    structural: str | None = None,
) -> str | None:
    """The kind decided for a project, or None if nothing declares one.

    The kind is decided once and stored in `testinfra.toml`, so every later step
    (prompt, evaluator, `run`) reads the same answer. Order: an explicit request
    (`--target-kind`), the stored `testinfra.toml` decision, then `proctor.toml`.
    A disagreement with `proctor.toml` or with the crate layout (`structural`, None
    when ambiguous) is logged once per project; it never changes the result.
    """
    manifest_kind = read_testinfra_target_kind(project_dir)
    proctor_kind = read_proctor_target_kind(project_dir)
    if requested in ("lib", "bin"):
        used, used_source = requested, "--target-kind"
    elif manifest_kind in ("lib", "bin"):
        used, used_source = manifest_kind, "testinfra.toml"
    else:
        used, used_source = proctor_kind, "proctor.toml"
    _warn_on_disagreement(project_dir, used, used_source, proctor_kind, structural)
    return used


def _warn_on_disagreement(
    project_dir: Path,
    used: str | None,
    used_source: str,
    proctor_kind: str | None,
    structural: str | None,
) -> None:
    if proctor_kind is None or used is None:
        return
    for source, kind in ((used_source, used), ("Cargo.toml structure", structural)):
        if kind not in ("lib", "bin") or kind == proctor_kind:
            continue
        key = (str(project_dir.resolve()), source, kind, used)
        if key in _reported_kind_disagreements:
            continue
        _reported_kind_disagreements.add(key)
        logger.warning(
            "proctor.toml declares target kind '%s' but %s says '%s' (%s); using '%s'.",
            proctor_kind,
            source,
            kind,
            project_dir,
            used,
        )


def read_project_runner(project_dir: Path) -> Path | None:
    """Reads the test runner directory declared in testinfra.toml metadata.

    Returns None if missing or not declared.
    """
    manifest = read_manifest(project_dir)
    if manifest:
        runner_val = manifest.metadata.get("runner") or (
            manifest.metadata.get("cando2", {}).get("runner")
            if isinstance(manifest.metadata.get("cando2"), dict)
            else None
        )
        if runner_val:
            candidate = project_dir / str(runner_val)
            return candidate.resolve()
    return None


def remove_manifest(project_dir: Path) -> None:
    """Removes testinfra.toml manifest from project_dir if it exists."""
    manifest_path = project_dir / MANIFEST_FILENAME
    manifest_path.unlink(missing_ok=True)
