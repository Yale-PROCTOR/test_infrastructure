from __future__ import annotations

import contextlib
import json
import logging
import shlex
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from test_infrastructure.core.workspace import WorkspaceManager
from test_infrastructure.rstest.models import ProjectKind

logger = logging.getLogger(__name__)
RESOURCE_DIR = Path(__file__).resolve().parent / "resources"


def resource_path(filename: str) -> Path:
    return RESOURCE_DIR / filename


@dataclass(frozen=True)
class RstestLayout:
    """Centralized path resolver for rstest harness files and artifacts."""

    project_dir: Path

    @property
    def cargo_toml(self) -> Path:
        return self.project_dir / "Cargo.toml"

    @property
    def tests_dir(self) -> Path:
        return self.project_dir / "tests"

    @property
    def int_tests_rs(self) -> Path:
        return self.tests_dir / "int_tests.rs"

    @property
    def test_vectors_dir(self) -> Path:
        return self.tests_dir / "test_vectors"

    @property
    def nextest_config(self) -> Path:
        return self.project_dir / ".config" / "nextest.toml"

    @property
    def nextest_target_dir(self) -> Path:
        return self.project_dir / "target" / "nextest"

    @property
    def scripts_dir(self) -> Path:
        return self.project_dir / ".scripts"

    @property
    def runner_script(self) -> Path:
        return self.scripts_dir / "run_tests.sh"


def get_crate_name(cargo_toml: Path) -> str:
    """Extract crate name from Cargo.toml (preferring lib.name if present)."""
    if not cargo_toml.exists():
        return "unknown"
    with cargo_toml.open("rb") as fp:
        config = tomllib.load(fp)
    crate_name = config.get("package", {}).get("name", "unknown")
    if "lib" in config and isinstance(config["lib"], dict):
        crate_name = config["lib"].get("name", crate_name)
    return str(crate_name)


def get_scaffolded_dev_deps(kind: ProjectKind) -> list[str]:
    """Dynamically extract package names from dev_deps resource file for kind."""
    file_path = resource_path(f"dev_deps_{kind}.txt")
    if not file_path.exists():
        return []
    deps: set[str] = set()
    for raw_line in file_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            deps.add(shlex.split(line)[0])
    return sorted(deps)


def detect_project_kind(
    cargo_toml: Path,
    project_dir: Path | None = None,
    target_kind: str | None = None,
) -> ProjectKind:
    root = project_dir or cargo_toml.parent
    if target_kind in ("lib", "bin"):
        return target_kind  # type: ignore[return-value]

    from test_infrastructure.core.manifest import (
        read_proctor_target_kind,
        read_testinfra_target_kind,
    )

    proctor_kind = read_proctor_target_kind(root)
    if proctor_kind in ("lib", "bin"):
        return proctor_kind  # type: ignore[return-value]

    manifest_kind = read_testinfra_target_kind(root)
    if manifest_kind in ("lib", "bin"):
        return manifest_kind  # type: ignore[return-value]

    # Existing test harness check
    int_tests = root / "tests" / "int_tests.rs"
    if int_tests.exists():
        try:
            content = int_tests.read_text(encoding="utf-8")
            if "cargo_bin" in content or "Command::cargo_bin" in content:
                return "bin"
            if "use " in content:
                return "lib"
        except Exception:
            pass

    # Existing test vectors check
    for v_dir in (root / "tests" / "test_vectors", root / "test_vectors"):
        if v_dir.exists():
            for vec_file in sorted(v_dir.glob("*.json")):
                try:
                    data = json.loads(vec_file.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        if "stdin" in data or "argv" in data or "stdout" in data:
                            return "bin"
                        if (
                            "inputs" in data
                            or "expected" in data
                            or "lib_state_in" in data
                        ):
                            return "lib"
                except Exception:
                    continue

    if not cargo_toml.exists():
        raise FileNotFoundError(f"Cargo.toml not found at {cargo_toml}")

    with cargo_toml.open("rb") as fp:
        cargo_config = tomllib.load(fp)

    has_explicit_bin = bool(cargo_config.get("bin"))
    package_config = cargo_config.get("package", {})
    autobins = package_config.get("autobins", True)
    has_implicit_bin = bool(autobins and (root / "src/main.rs").exists())
    has_bin = has_explicit_bin or has_implicit_bin

    has_lib = bool(
        "lib" in cargo_config
        or (root / "src/lib.rs").exists()
        or (root / "lib.rs").exists()
    )

    if has_lib and not has_bin:
        return "lib"
    if has_bin and not has_lib:
        return "bin"

    raise ValueError(
        f"Could not determine target kind ('lib' or 'bin') for {root}. "
        "Please specify --target-kind {lib,bin} or declare 'target_kind' "
        "in testinfra.toml."
    )


def ensure_rlib(cargo_toml: Path) -> bool:
    """Ensure that `crate-type` in `[lib]` includes `"rlib"` and `"cdylib"`.

    Returns True if modified.
    """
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


def ensure_nextest_config(project_dir: Path) -> None:
    layout = RstestLayout(project_dir)
    if layout.nextest_config.exists():
        return

    config = '[profile.default.junit]\npath = "junit.xml"\n'
    layout.nextest_config.parent.mkdir(parents=True, exist_ok=True)
    layout.nextest_config.write_text(config, encoding="utf-8")


def add_dev_dependencies(
    project_dir: Path,
    kind: ProjectKind,
    *,
    timeout_s: float,
) -> None:
    deps_file = resource_path(f"dev_deps_{kind}.txt")
    if not deps_file.exists():
        raise FileNotFoundError(f"Dependency list not found: {deps_file}")

    cargo_toml = project_dir / "Cargo.toml"
    existing_dev_deps: set[str] = set()
    if cargo_toml.exists():
        with cargo_toml.open("rb") as fp:
            data = tomllib.load(fp)
            existing_dev_deps = set(data.get("dev-dependencies", {}).keys())

    for raw_line in deps_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        pkg_name = line.split()[0]
        if pkg_name in existing_dev_deps:
            logger.debug(
                "dev-dependency '%s' already present in %s", pkg_name, cargo_toml
            )
            continue

        args = ["cargo", "add", "--dev", *shlex.split(line)]
        logger.debug("Running: %s in %s", " ".join(args), project_dir)
        subprocess.run(
            args,
            timeout=timeout_s,
            check=True,
            capture_output=True,
            text=True,
            cwd=project_dir,
        )


def prepare_test_assets(
    project_dir: Path,
    kind: ProjectKind,
    initial_test_vectors: Path | None = None,
    overwrite: bool = False,
) -> None:
    layout = RstestLayout(project_dir)
    layout.tests_dir.mkdir(parents=True, exist_ok=True)
    layout.test_vectors_dir.mkdir(parents=True, exist_ok=True)

    if initial_test_vectors and initial_test_vectors.exists():
        if initial_test_vectors.is_dir():
            logger.debug(
                "Copying initial test vectors from %s to %s",
                initial_test_vectors,
                layout.test_vectors_dir,
            )
            shutil.copytree(
                initial_test_vectors,
                layout.test_vectors_dir,
                dirs_exist_ok=True,
            )
        elif initial_test_vectors.is_file():
            shutil.copy2(
                initial_test_vectors,
                layout.test_vectors_dir / initial_test_vectors.name,
            )

    if not layout.int_tests_rs.exists() or overwrite:
        template_path = resource_path(f"int_tests_{kind}.rs")
        template_content = template_path.read_text(encoding="utf-8")

        if kind == "lib":
            crate_name = get_crate_name(layout.cargo_toml)
            template_content = template_content.replace("{{crate_name}}", crate_name)

        layout.int_tests_rs.write_text(template_content, encoding="utf-8")
        logger.debug("Scaffolded %s", layout.int_tests_rs)
    else:
        logger.debug(
            "Test harness %s already exists, keeping existing", layout.int_tests_rs
        )

    ensure_nextest_config(project_dir)
    WorkspaceManager.write_runner_script(project_dir)


def write_testinfra_runner_script(project_dir: Path) -> Path:
    """Generate an executable .scripts/run_tests.sh script for the workspace."""
    return WorkspaceManager.write_runner_script(project_dir)


def teardown_test_assets(project_dir: Path) -> None:
    layout = RstestLayout(project_dir)

    if layout.int_tests_rs.exists():
        layout.int_tests_rs.unlink()
        logger.info("Removed %s", layout.int_tests_rs)

    if layout.test_vectors_dir.exists():
        shutil.rmtree(layout.test_vectors_dir)
        logger.info("Removed %s", layout.test_vectors_dir)

    if layout.tests_dir.exists():
        with contextlib.suppress(OSError):
            layout.tests_dir.rmdir()

    if layout.nextest_config.exists():
        layout.nextest_config.unlink()
        logger.info("Removed %s", layout.nextest_config)
        config_dir = layout.nextest_config.parent
        if config_dir.exists():
            with contextlib.suppress(OSError):
                config_dir.rmdir()

    if layout.nextest_target_dir.exists():
        shutil.rmtree(layout.nextest_target_dir)
        logger.info("Removed %s", layout.nextest_target_dir)

    WorkspaceManager.remove_runner_script(project_dir)

    for p in project_dir.glob("*.profraw"):
        with contextlib.suppress(OSError):
            p.unlink()
            logger.info("Removed %s", p)

    llvm_cov_target = project_dir / "target" / "llvm-cov-target"
    if llvm_cov_target.exists():
        shutil.rmtree(llvm_cov_target, ignore_errors=True)
        logger.info("Removed %s", llvm_cov_target)


def remove_dev_dependencies(
    cargo_toml: Path,
    kind: ProjectKind,
    dep_names: list[str] | None = None,
) -> bool:
    if not cargo_toml.exists():
        return False

    targets = dep_names or get_scaffolded_dev_deps(kind)

    content = cargo_toml.read_text(encoding="utf-8")
    doc = tomlkit.parse(content)
    if "dev-dependencies" not in doc:
        return False

    dev_deps = doc["dev-dependencies"]
    if not isinstance(dev_deps, dict):
        return False

    modified = False
    for name in targets:
        if name in dev_deps:
            del dev_deps[name]
            modified = True

    if len(dev_deps) == 0:
        del doc["dev-dependencies"]
        modified = True

    if modified:
        cargo_toml.write_text(tomlkit.dumps(doc), encoding="utf-8")
        logger.info("Cleaned up dev-dependencies in %s", cargo_toml)
        return True

    return False


class ProjectPreparer:
    """Prepares a Rust project workspace for test generation and test driving."""

    def __init__(self, project_dir: Path):
        self.project_dir = project_dir.resolve()
        self.layout = RstestLayout(self.project_dir)
        self.cargo_toml = self.layout.cargo_toml

    def setup(
        self,
        timeout_s: float,
        kind: ProjectKind | None = None,
        initial_test_vectors: Path | None = None,
        overwrite: bool = False,
    ) -> ProjectKind:
        detected_kind = detect_project_kind(
            self.cargo_toml, self.project_dir, target_kind=kind
        )
        if detected_kind == "lib":
            ensure_rlib(self.cargo_toml)

        add_dev_dependencies(self.project_dir, detected_kind, timeout_s=timeout_s)
        prepare_test_assets(
            self.project_dir,
            detected_kind,
            initial_test_vectors,
            overwrite=overwrite,
        )
        return detected_kind

    def teardown(self, kind: ProjectKind | None = None) -> None:
        """Purge scaffolded test harnesses, vectors, configs, and dev deps."""
        detected_kind = detect_project_kind(
            self.cargo_toml, self.project_dir, target_kind=kind
        )
        teardown_test_assets(self.project_dir)
        remove_dev_dependencies(self.cargo_toml, detected_kind)
