from __future__ import annotations

import contextlib
import logging
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import tomlkit

from testgen_agent.rstest.models import ProjectKind

logger = logging.getLogger(__name__)
RESOURCE_DIR = Path(__file__).resolve().parent / "resources"


def resource_path(filename: str) -> Path:
    return RESOURCE_DIR / filename


def detect_project_kind(
    cargo_toml: Path,
    project_dir: Path | None = None,
) -> ProjectKind:
    root = project_dir or cargo_toml.parent
    if not cargo_toml.exists():
        raise FileNotFoundError(f"Cargo.toml not found at {cargo_toml}")

    with cargo_toml.open("rb") as fp:
        cargo_config = tomllib.load(fp)

    has_explicit_bin = bool(cargo_config.get("bin"))
    package_config = cargo_config.get("package", {})
    autobins = package_config.get("autobins", True)
    has_implicit_bin = bool(autobins and (root / "src/main.rs").exists())

    if has_explicit_bin or has_implicit_bin:
        return "bin"

    if (
        "lib" in cargo_config
        or (root / "src/lib.rs").exists()
        or (root / "lib.rs").exists()
    ):
        return "lib"

    raise ValueError(
        f"Could not detect Rust project kind in {root}: expected a bin target or [lib]"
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
    config_path = project_dir / ".config" / "nextest.toml"
    if config_path.exists():
        return

    config = '[profile.default.junit]\npath = "junit.xml"\n'
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(config, encoding="utf-8")


def add_dev_dependencies(
    project_dir: Path,
    kind: ProjectKind,
    *,
    timeout_s: float = 120.0,
) -> None:
    deps_file = resource_path(f"dev_deps_{kind}.txt")
    if not deps_file.exists():
        raise FileNotFoundError(f"Dependency list not found: {deps_file}")

    for raw_line in deps_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        args = ["cargo", "add", "--dev", *shlex.split(line)]
        logger.info("Running: %s in %s", " ".join(args), project_dir)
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
) -> None:
    tests_dir = project_dir / "tests"
    int_tests = tests_dir / "int_tests.rs"
    test_vectors_dir = tests_dir / "test_vectors"

    tests_dir.mkdir(parents=True, exist_ok=True)
    test_vectors_dir.mkdir(parents=True, exist_ok=True)

    if initial_test_vectors and initial_test_vectors.exists():
        if initial_test_vectors.is_dir():
            logger.info(
                "Copying initial test vectors from %s to %s",
                initial_test_vectors,
                test_vectors_dir,
            )
            shutil.copytree(
                initial_test_vectors,
                test_vectors_dir,
                dirs_exist_ok=True,
            )
        elif initial_test_vectors.is_file():
            shutil.copy2(
                initial_test_vectors,
                test_vectors_dir / initial_test_vectors.name,
            )

    template_name = f"int_tests_{kind}.rs"
    template_path = resource_path(template_name)
    template_content = template_path.read_text(encoding="utf-8")

    if kind == "lib":
        cargo_toml = project_dir / "Cargo.toml"
        crate_name = "unknown"
        if cargo_toml.exists():
            with cargo_toml.open("rb") as fp:
                cargo_config = tomllib.load(fp)
            crate_name = cargo_config.get("package", {}).get("name", "unknown")
            if "lib" in cargo_config and isinstance(cargo_config["lib"], dict):
                crate_name = cargo_config["lib"].get("name", crate_name)
        template_content = template_content.replace("{{crate_name}}", crate_name)

    int_tests.write_text(template_content, encoding="utf-8")
    ensure_nextest_config(project_dir)


def teardown_test_assets(project_dir: Path) -> None:
    tests_dir = project_dir / "tests"
    int_tests = tests_dir / "int_tests.rs"
    test_vectors_dir = tests_dir / "test_vectors"

    if int_tests.exists():
        int_tests.unlink()
        logger.info("Removed %s", int_tests)

    if test_vectors_dir.exists():
        shutil.rmtree(test_vectors_dir)
        logger.info("Removed %s", test_vectors_dir)

    if tests_dir.exists():
        with contextlib.suppress(OSError):
            tests_dir.rmdir()

    nextest_toml = project_dir / ".config" / "nextest.toml"
    if nextest_toml.exists():
        nextest_toml.unlink()
        logger.info("Removed %s", nextest_toml)
        config_dir = project_dir / ".config"
        if config_dir.exists():
            with contextlib.suppress(OSError):
                config_dir.rmdir()

    nextest_target = project_dir / "target" / "nextest"
    if nextest_target.exists():
        shutil.rmtree(nextest_target)
        logger.info("Removed %s", nextest_target)


def remove_dev_dependencies(
    cargo_toml: Path,
    dep_names: list[str] | None = None,
) -> bool:
    if not cargo_toml.exists():
        return False

    targets = dep_names or [
        "assert_cmd",
        "predicates",
        "rstest",
        "serde",
        "serde_json",
        "gag",
        "regex",
        "libloading",
    ]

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
        self.cargo_toml = self.project_dir / "Cargo.toml"

    def setup(
        self,
        kind: ProjectKind | None = None,
        initial_test_vectors: Path | None = None,
        timeout_s: float = 120.0,
    ) -> ProjectKind:
        detected_kind = kind or detect_project_kind(self.cargo_toml, self.project_dir)
        if detected_kind == "lib":
            ensure_rlib(self.cargo_toml)

        add_dev_dependencies(self.project_dir, detected_kind, timeout_s=timeout_s)
        prepare_test_assets(self.project_dir, detected_kind, initial_test_vectors)
        return detected_kind

    def teardown(self) -> None:
        """Purge scaffolded test harnesses, vectors, configs, and dev deps."""
        teardown_test_assets(self.project_dir)
        remove_dev_dependencies(self.cargo_toml)
