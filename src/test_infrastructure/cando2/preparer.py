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
from test_infrastructure.core.workspace import WorkspaceManager

logger = logging.getLogger(__name__)


RUNNER_DIRNAME = "runner"
TEST_VECTORS_DIRNAME = "test_vectors"
TRANSLATED_RUST_DIRNAME = "translated_rust"

RESOURCES_DIR = Path(__file__).resolve().parent / "resources"
LOCAL_CANDO2_PATH = RESOURCES_DIR / "cando2"
TEMPLATES_DIR = RESOURCES_DIR / "templates"
RUNNER_CARGO_TOML_TEMPLATE = TEMPLATES_DIR / "runner_Cargo.toml.txt"
RUNNER_MAIN_RS_TEMPLATE = TEMPLATES_DIR / "runner_main.rs.txt"
RUNNER_README_TEMPLATE = TEMPLATES_DIR / "runner_README.md"
VECTOR_LIB_TEMPLATE = TEMPLATES_DIR / "vector_lib_template.json"
VECTOR_BIN_TEMPLATE = TEMPLATES_DIR / "vector_bin_template.json"


def get_local_cando2_path() -> Path:
    return LOCAL_CANDO2_PATH


@dataclass(frozen=True)
class Cando2Layout:
    """Centralized path resolver for cando2 harness files and artifacts."""

    project_dir: Path

    @property
    def cargo_toml(self) -> Path:
        return self.project_dir / "Cargo.toml"

    @property
    def runner_dir(self) -> Path:
        return self.project_dir / RUNNER_DIRNAME

    @property
    def test_vectors_dir(self) -> Path:
        return self.project_dir / TEST_VECTORS_DIRNAME

    @property
    def translated_rust_link(self) -> Path:
        return self.project_dir / TRANSLATED_RUST_DIRNAME

    def report_path(self, subcommand: str) -> Path:
        return self.project_dir / f".cando2_{subcommand}_report.json"

    def find_runner_dir(self) -> Path | None:
        candidates = [
            self.runner_dir,
            self.project_dir / "tests" / RUNNER_DIRNAME,
            self.project_dir.parent / RUNNER_DIRNAME,
        ]
        for candidate in candidates:
            if candidate.exists() and (candidate / "Cargo.toml").exists():
                return candidate
        return None

    def find_test_vectors_dir(self) -> Path | None:
        candidates = [
            self.test_vectors_dir,
            self.project_dir / "tests" / TEST_VECTORS_DIRNAME,
            self.project_dir.parent / TEST_VECTORS_DIRNAME,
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
            target_runner = self.layout.runner_dir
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
        if vectors_dir is None or not any(vectors_dir.rglob("*.json")):
            self.scaffold_test_vectors(kind=kind, overwrite=overwrite)

        if (
            not (self.project_dir.parent / TRANSLATED_RUST_DIRNAME).exists()
            and not self.layout.translated_rust_link.exists()
        ):
            with contextlib.suppress(OSError):
                self.layout.translated_rust_link.symlink_to(".")

        source_runner = self.layout.find_runner_dir()
        if source_runner is not None:
            self.patch_runner_dependencies(source_runner)
            readme_path = source_runner / "README.md"
            if (
                overwrite or not readme_path.exists()
            ) and RUNNER_README_TEMPLATE.exists():
                readme_path.write_text(
                    RUNNER_README_TEMPLATE.read_text(encoding="utf-8"),
                    encoding="utf-8",
                )

        WorkspaceManager.write_runner_script(self.project_dir)

    def scaffold_runner(self, overwrite: bool = False) -> Path:
        """Scaffolds a clean starter runner/ directory from templates."""
        runner_dir = self.layout.runner_dir
        src_dir = runner_dir / "src"
        src_dir.mkdir(parents=True, exist_ok=True)

        cargo_dest = runner_dir / "Cargo.toml"
        main_dest = src_dir / "main.rs"
        readme_dest = runner_dir / "README.md"

        if overwrite or not cargo_dest.exists():
            cargo_dest.write_text(
                RUNNER_CARGO_TOML_TEMPLATE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )

        if overwrite or not main_dest.exists():
            main_dest.write_text(
                RUNNER_MAIN_RS_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
            )

        if (overwrite or not readme_dest.exists()) and RUNNER_README_TEMPLATE.exists():
            readme_dest.write_text(
                RUNNER_README_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
            )

        return runner_dir

    def scaffold_test_vectors(
        self, kind: Cando2ProjectKind, overwrite: bool = False
    ) -> Path:
        """Scaffolds starter test_vectors/ directory and template 1.json."""
        vectors_dir = self.layout.test_vectors_dir
        vectors_dir.mkdir(parents=True, exist_ok=True)

        template_file = VECTOR_LIB_TEMPLATE if kind == "lib" else VECTOR_BIN_TEMPLATE
        template_content = template_file.read_text(encoding="utf-8")
        vector_dest = vectors_dir / "1.json"

        if overwrite or not vector_dest.exists():
            vector_dest.write_text(template_content, encoding="utf-8")

        return vectors_dir

    def _sync_initial_assets(self, assets_path: Path, overwrite: bool = False) -> None:
        target_vectors = self.layout.test_vectors_dir

        if assets_path.is_dir():
            if assets_path.name == TEST_VECTORS_DIRNAME or any(
                assets_path.rglob("*.json")
            ):
                target_vectors.mkdir(parents=True, exist_ok=True)
                shutil.copytree(assets_path, target_vectors, dirs_exist_ok=True)

            sub_vectors = assets_path / TEST_VECTORS_DIRNAME
            if sub_vectors.exists() and sub_vectors.is_dir():
                target_vectors.mkdir(parents=True, exist_ok=True)
                shutil.copytree(sub_vectors, target_vectors, dirs_exist_ok=True)

            sub_runner = assets_path / RUNNER_DIRNAME
            target_runner = self.layout.runner_dir
            if sub_runner.exists() and (overwrite or not target_runner.exists()):
                if target_runner.exists():
                    shutil.rmtree(target_runner)
                shutil.copytree(sub_runner, target_runner)
        elif assets_path.is_file():
            target_vectors.mkdir(parents=True, exist_ok=True)
            shutil.copy2(assets_path, target_vectors / assets_path.name)

    def patch_runner_dependencies(self, runner_dir: Path) -> None:
        """Patches Cargo.toml in runner_dir to ensure proper cando2 path."""
        for cargo_toml in runner_dir.rglob("Cargo.toml"):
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
        sym = self.layout.translated_rust_link
        if sym.is_symlink():
            sym.unlink()

        for sub in ["lib", "bin"]:
            rep = self.layout.report_path(sub)
            if rep.exists():
                rep.unlink()

        WorkspaceManager.remove_runner_script(self.project_dir)
