from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from test_infrastructure.cando2.models import Cando2ProjectKind

logger = logging.getLogger(__name__)


def get_local_cando2_path() -> Path:
    return Path(__file__).resolve().parent / "resources" / "cando2"


@dataclass(frozen=True)
class Cando2Layout:
    """Centralized path resolver for cando2 harness files and artifacts."""

    project_dir: Path

    @property
    def cargo_toml(self) -> Path:
        return self.project_dir / "Cargo.toml"

    @property
    def staged_runner_dir(self) -> Path:
        return self.project_dir / "target" / "staged_runner"

    def report_path(self, subcommand: str) -> Path:
        return self.project_dir / f".cando2_{subcommand}_report.json"

    def find_runner_dir(self) -> Path | None:
        candidates = [
            self.project_dir / "runner",
            self.project_dir / "tests" / "runner",
            self.project_dir.parent / "runner",
        ]
        for candidate in candidates:
            if candidate.exists() and (candidate / "Cargo.toml").exists():
                return candidate
        return None

    def find_test_vectors_dir(self) -> Path | None:
        candidates = [
            self.project_dir / "test_vectors",
            self.project_dir / "tests" / "test_vectors",
            self.project_dir.parent / "test_vectors",
        ]
        for candidate in candidates:
            if candidate.exists() and candidate.is_dir():
                return candidate
        return None


def detect_project_kind(project_dir: Path) -> Cando2ProjectKind:
    cargo_toml = project_dir / "Cargo.toml"
    if not cargo_toml.exists():
        raise FileNotFoundError(f"Cargo.toml not found at {cargo_toml}")

    with cargo_toml.open("rb") as fp:
        cargo_config = tomllib.load(fp)

    layout = Cando2Layout(project_dir)
    if layout.find_runner_dir() is not None:
        return "lib"

    has_explicit_bin = bool(cargo_config.get("bin"))
    package_config = cargo_config.get("package", {})
    autobins = package_config.get("autobins", True)
    has_implicit_bin = bool(autobins and (project_dir / "src/main.rs").exists())

    if has_explicit_bin or has_implicit_bin:
        return "bin"

    if (
        "lib" in cargo_config
        or (project_dir / "src/lib.rs").exists()
        or (project_dir / "lib.rs").exists()
    ):
        return "lib"

    return "bin"


def ensure_crate_types(cargo_toml: Path) -> bool:
    """Ensure that `crate-type` in `[lib]` includes `"rlib"` and `"cdylib"`.

    Returns True if modified.
    """
    if not cargo_toml.exists():
        return False

    content = cargo_toml.read_text(encoding="utf-8")
    doc = tomlkit.parse(content)

    if "lib" not in doc:
        doc["lib"] = tomlkit.table()

    lib = doc["lib"]
    if not isinstance(lib, dict):
        return False

    required = ["rlib", "cdylib"]
    if "crate-type" not in lib:
        lib["crate-type"] = required
        cargo_toml.write_text(tomlkit.dumps(doc), encoding="utf-8")
        logger.info("Added crate-type = %s to %s", required, cargo_toml)
        return True

    crate_types = lib["crate-type"]
    if isinstance(crate_types, str):
        existing = [crate_types]
    elif isinstance(crate_types, list):
        existing = list(crate_types)
    else:
        existing = []

    modified = False
    for req in required:
        if req not in existing:
            existing.append(req)
            modified = True

    if modified:
        lib["crate-type"] = existing
        cargo_toml.write_text(tomlkit.dumps(doc), encoding="utf-8")
        logger.info("Updated crate-type to include %s in %s", required, cargo_toml)
        return True

    return False


class Cando2Preparer:
    """Prepares target project workspace for execution with cando2."""

    def __init__(
        self,
        project_dir: Path,
        cando2_path: Path | None = None,
    ) -> None:
        self.project_dir = project_dir.resolve()
        self.layout = Cando2Layout(self.project_dir)
        self.cando2_path = (
            cando2_path.resolve() if cando2_path else get_local_cando2_path()
        )

    def setup(
        self,
        timeout_s: float,
        initial_test_vectors: Path | None = None,
        initial_runner: Path | None = None,
        overwrite: bool = False,
    ) -> None:
        kind = detect_project_kind(self.project_dir)

        if kind == "lib":
            ensure_crate_types(self.layout.cargo_toml)

        if initial_runner is not None and initial_runner.exists():
            target_runner = self.project_dir / "runner"
            if overwrite or not target_runner.exists():
                if target_runner.exists():
                    shutil.rmtree(target_runner)
                shutil.copytree(initial_runner, target_runner)

        if initial_test_vectors is not None and initial_test_vectors.exists():
            self._sync_initial_assets(initial_test_vectors, overwrite=overwrite)

        source_runner = self.layout.find_runner_dir()
        if source_runner is None and kind == "lib":
            source_runner = self.scaffold_runner(overwrite=overwrite)

        vectors_dir = self.layout.find_test_vectors_dir()
        if vectors_dir is None or not any(vectors_dir.glob("*.json")):
            self.scaffold_test_vectors(kind=kind, overwrite=overwrite)

        if (
            not (self.project_dir.parent / "translated_rust").exists()
            and not (self.project_dir / "translated_rust").exists()
        ):
            with contextlib.suppress(OSError):
                (self.project_dir / "translated_rust").symlink_to(".")

        source_runner = self.layout.find_runner_dir()
        if source_runner is not None:
            self.stage_runner(source_runner)

    def scaffold_runner(self, overwrite: bool = False) -> Path:
        """Scaffolds a clean starter runner/ directory from templates."""
        runner_dir = self.project_dir / "runner"
        src_dir = runner_dir / "src"
        src_dir.mkdir(parents=True, exist_ok=True)

        templates_dir = Path(__file__).resolve().parent / "resources" / "templates"
        cargo_template = (templates_dir / "runner_Cargo.toml.txt").read_text(
            encoding="utf-8"
        )
        main_template = (templates_dir / "runner_main.rs.txt").read_text(
            encoding="utf-8"
        )

        cargo_dest = runner_dir / "Cargo.toml"
        main_dest = src_dir / "main.rs"

        if overwrite or not cargo_dest.exists():
            cargo_dest.write_text(cargo_template, encoding="utf-8")

        if overwrite or not main_dest.exists():
            main_dest.write_text(main_template, encoding="utf-8")

        return runner_dir

    def scaffold_test_vectors(
        self, kind: Cando2ProjectKind, overwrite: bool = False
    ) -> Path:
        """Scaffolds starter test_vectors/ directory and template 1.json."""
        vectors_dir = self.project_dir / "test_vectors"
        vectors_dir.mkdir(parents=True, exist_ok=True)

        templates_dir = Path(__file__).resolve().parent / "resources" / "templates"
        template_file = (
            templates_dir / "vector_lib_template.json"
            if kind == "lib"
            else templates_dir / "vector_bin_template.json"
        )
        template_content = template_file.read_text(encoding="utf-8")
        vector_dest = vectors_dir / "1.json"

        if overwrite or not vector_dest.exists():
            vector_dest.write_text(template_content, encoding="utf-8")

        return vectors_dir

    def stage_runner(self, source_runner_dir: Path) -> Path:
        staged_dir = self.layout.staged_runner_dir
        if not self.cando2_path.exists():
            raise RuntimeError(f"Local cando2 not found at {self.cando2_path}")

        (self.project_dir / "target").mkdir(parents=True, exist_ok=True)
        if staged_dir.exists():
            shutil.rmtree(staged_dir)
        shutil.copytree(source_runner_dir, staged_dir)

        self._patch_runner_dependencies(staged_dir)
        return staged_dir

    def _sync_initial_assets(self, assets_path: Path, overwrite: bool = False) -> None:
        target_vectors = self.project_dir / "test_vectors"

        if assets_path.is_dir():
            # Check if assets_path is directly a directory of JSON vectors
            json_files = list(assets_path.glob("*.json"))
            if json_files:
                target_vectors.mkdir(parents=True, exist_ok=True)
                for jf in json_files:
                    dest = target_vectors / jf.name
                    if overwrite or not dest.exists():
                        shutil.copy2(jf, dest)

            # Check if assets_path contains a subfolder test_vectors
            sub_vectors = assets_path / "test_vectors"
            if sub_vectors.exists() and sub_vectors.is_dir():
                target_vectors.mkdir(parents=True, exist_ok=True)
                for jf in sub_vectors.glob("*.json"):
                    dest = target_vectors / jf.name
                    if overwrite or not dest.exists():
                        shutil.copy2(jf, dest)

            # Check if assets_path contains runner/
            sub_runner = assets_path / "runner"
            target_runner = self.project_dir / "runner"
            if sub_runner.exists() and (overwrite or not target_runner.exists()):
                if target_runner.exists():
                    shutil.rmtree(target_runner)
                shutil.copytree(sub_runner, target_runner)

    def _patch_runner_dependencies(self, staged_runner_dir: Path) -> None:
        for cargo_toml in staged_runner_dir.rglob("Cargo.toml"):
            original_content = cargo_toml.read_text(encoding="utf-8")
            doc = tomlkit.parse(original_content)
            changed = False

            if "workspace" not in doc:
                doc["workspace"] = tomlkit.table()
                changed = True

            if "package" in doc and "name" in doc["package"]:
                pkg_name = str(doc["package"]["name"])
                hash_suffix = hashlib.md5(
                    self.project_dir.as_posix().encode()
                ).hexdigest()[:8]
                expected_suffix = f"_hash_{hash_suffix}"

                if not pkg_name.endswith(expected_suffix):
                    new_name = (
                        re.sub(r"_hash_[a-f0-9]{8}$", "", pkg_name) + expected_suffix
                    )
                    if new_name != pkg_name:
                        doc["package"]["name"] = new_name
                        changed = True

            expected_path = str(self.cando2_path.resolve())
            for section in ["dependencies", "dev-dependencies"]:
                if section in doc and "cando2" in doc[section]:
                    dep = doc[section]["cando2"]
                    if isinstance(dep, dict) and dep.get("path") != expected_path:
                        dep["path"] = expected_path
                        changed = True

            if changed:
                new_content = tomlkit.dumps(doc)
                if new_content != original_content:
                    cargo_toml.write_text(new_content, encoding="utf-8")

    def teardown(self) -> None:
        staged_dir = self.layout.staged_runner_dir
        if staged_dir.exists():
            shutil.rmtree(staged_dir)

        sym = self.project_dir / "translated_rust"
        if sym.is_symlink():
            sym.unlink()

        for sub in ["lib", "bin"]:
            rep = self.layout.report_path(sub)
            if rep.exists():
                rep.unlink()
