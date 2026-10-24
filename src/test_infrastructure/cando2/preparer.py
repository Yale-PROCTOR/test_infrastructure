from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import tomlkit

from test_infrastructure.cando2.models import (
    DEFAULT_RUNNER_TOOLCHAIN,
    Cando2ProjectKind,
)
from test_infrastructure.core.workspace import WorkspaceManager

if TYPE_CHECKING:
    from test_infrastructure.core.skeleton import ProjectSkeleton, RustTypeAlias

logger = logging.getLogger(__name__)


RUNNER_DIRNAME = "runner"
TEST_VECTORS_DIRNAME = "test_vectors"

RESOURCES_DIR = Path(__file__).resolve().parent / "resources"
LOCAL_CANDO2_PATH = RESOURCES_DIR / "cando2"
TEMPLATES_DIR = RESOURCES_DIR / "templates"
RUNNER_CARGO_TOML_TEMPLATE = TEMPLATES_DIR / "runner_Cargo.toml.txt"
RUNNER_MAIN_RS_TEMPLATE = TEMPLATES_DIR / "runner_main.rs.txt"
RUNNER_README_TEMPLATE = TEMPLATES_DIR / "runner_README.md"
VECTOR_LIB_TEMPLATE = TEMPLATES_DIR / "vector_lib_template.json"
VECTOR_BIN_TEMPLATE = TEMPLATES_DIR / "vector_bin_template.json"
TESTING_PATTERNS_FILENAME = "TESTING_PATTERNS.md"
TESTING_PATTERNS_TEMPLATE = TEMPLATES_DIR / TESTING_PATTERNS_FILENAME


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

    def report_path(self, subcommand: str) -> Path:
        return self.project_dir / f".cando2_{subcommand}_report.json"

    def find_runner_dir(self) -> Path | None:
        candidates = [
            self.runner_dir,
            self.project_dir / "tests" / RUNNER_DIRNAME,
        ]
        for candidate in candidates:
            if candidate.exists() and (candidate / "Cargo.toml").exists():
                return candidate
        return None

    def find_test_vectors_dir(self) -> Path | None:
        candidates = [
            self.test_vectors_dir,
            self.project_dir / "tests" / TEST_VECTORS_DIRNAME,
        ]
        for candidate in candidates:
            if candidate.exists() and candidate.is_dir():
                return candidate
        return None


def detect_project_kind(
    project_dir: Path,
    target_kind: str | None = None,
) -> Cando2ProjectKind:
    """Detect whether a project should use library or binary test harness.

    Resolution order:
    1. Explicit `target_kind` argument ('lib' or 'bin').
    2. Explicit target kind declared in `proctor.toml`
       ('target_kind' or 'project_kind').
    3. Explicit `target_kind` declared in `testinfra.toml`.
    4. Existing test harness: if `runner/` exists -> 'lib'.
    5. Existing test vectors: inspect JSON structure for
       'lib_state_in'/'lib_state_out' ('lib') or 'stdin'/'argv'/'stdout' ('bin').
    6. Pure Cargo manifest structure if unambiguous:
       - Only [lib] and no binary -> 'lib'
       - Only [[bin]] and no library -> 'bin'
    7. If unresolved, raises ValueError requiring explicit --target-kind.
    """
    from test_infrastructure.core.manifest import (
        read_proctor_target_kind,
        read_testinfra_target_kind,
        warn_on_target_kind_disagreement,
    )

    warn_on_target_kind_disagreement(
        project_dir, target_kind, structural=structural_target_kind(project_dir)
    )

    if target_kind in ("lib", "bin"):
        return target_kind  # type: ignore[return-value]

    proctor_kind = read_proctor_target_kind(project_dir)
    if proctor_kind in ("lib", "bin"):
        return proctor_kind  # type: ignore[return-value]

    manifest_kind = read_testinfra_target_kind(project_dir)
    if manifest_kind in ("lib", "bin"):
        return manifest_kind  # type: ignore[return-value]

    layout = Cando2Layout(project_dir)
    if layout.find_runner_dir() is not None:
        return "lib"

    vectors_dir = layout.find_test_vectors_dir()
    if vectors_dir is not None and vectors_dir.exists():
        for vec_file in sorted(vectors_dir.glob("*.json")):
            try:
                data = json.loads(vec_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if (
                        "lib_state_in" in data
                        or "lib_state_out" in data
                        or "fn_name" in data
                    ):
                        return "lib"
                    if "stdin" in data or "argv" in data or "stdout" in data:
                        return "bin"
            except Exception:
                continue

    structural = structural_target_kind(project_dir)
    if structural is not None:
        return structural

    cargo_toml = project_dir / "Cargo.toml"
    if not cargo_toml.exists():
        raise FileNotFoundError(f"Cargo.toml not found at {cargo_toml}")

    raise ValueError(
        f"Could not determine target kind ('lib' or 'bin') for {project_dir}. "
        "Please specify --target-kind {lib,bin} or declare 'target_kind' "
        "in testinfra.toml."
    )


@functools.cache
def _structural_target_kind(project_dir: Path) -> Cando2ProjectKind | None:
    cargo_toml = project_dir / "Cargo.toml"
    if not cargo_toml.exists():
        return None

    with cargo_toml.open("rb") as fp:
        cargo_config = tomllib.load(fp)

    has_explicit_bin = bool(cargo_config.get("bin"))
    package_config = cargo_config.get("package", {})
    autobins = package_config.get("autobins", True)
    has_implicit_bin = bool(autobins and (project_dir / "src/main.rs").exists())
    has_bin = has_explicit_bin or has_implicit_bin

    has_lib = bool(
        "lib" in cargo_config
        or (project_dir / "src/lib.rs").exists()
        or (project_dir / "lib.rs").exists()
    )

    if has_lib and not has_bin:
        return "lib"
    if has_bin and not has_lib:
        return "bin"
    return None


def structural_target_kind(project_dir: Path) -> Cando2ProjectKind | None:
    """Kind implied by the crate layout alone; None if missing or ambiguous.

    Translated crates that expose both a library and a binary are ambiguous.
    The result is cached per project, so it is computed once per run.
    """
    return _structural_target_kind(project_dir.resolve())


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


def _clean_params_str(params_str: str) -> str:
    """Clean parameter string, stripping parameter-level `mut` bindings."""
    return re.sub(r"\bmut\s+([a-zA-Z_][a-zA-Z0-9_]*\s*:)", r"\1", params_str).strip()


def _clean_fn_pointer_sig(raw_sig: str) -> str:
    """Convert an exported signature into a Rust function pointer signature."""
    sig = re.sub(r"\s+", " ", raw_sig.strip())
    sig = re.sub(r"^pub(\s*\([^)]*\))?\s+", "", sig)
    match = re.search(r"\bfn\s+[a-zA-Z0-9_]+\s*\(", sig)
    if not match:
        return 'unsafe extern "C" fn() -> ()'

    prefix = sig[: match.start()].strip()
    if not prefix:
        prefix = 'unsafe extern "C"'
    elif "extern" not in prefix:
        prefix = f'{prefix} extern "C"'
    if "unsafe" not in prefix:
        prefix = f"unsafe {prefix}"

    rest = sig[match.end() - 1 :]
    paren_count = 0
    split_idx = -1
    for i, ch in enumerate(rest):
        if ch == "(":
            paren_count += 1
        elif ch == ")":
            paren_count -= 1
            if paren_count == 0:
                split_idx = i
                break

    if split_idx != -1:
        params_str = rest[1:split_idx]
        clean_params = _clean_params_str(params_str)
        return_part = rest[split_idx + 1 :].strip()
        return f"{prefix} fn({clean_params}) {return_part}".strip()
    return f"{prefix} fn() -> ()"


_PRIMITIVE_TYPES: frozenset[str] = frozenset(
    {
        "bool",
        "char",
        "str",
        "u8",
        "u16",
        "u32",
        "u64",
        "u128",
        "usize",
        "i8",
        "i16",
        "i32",
        "i64",
        "i128",
        "isize",
        "f32",
        "f64",
    }
)

_STD_TYPES_AND_KEYWORDS: frozenset[str] = frozenset(
    {
        "c_void",
        "Option",
        "Result",
        "Some",
        "None",
        "Ok",
        "Err",
        "mut",
        "const",
        "unsafe",
        "extern",
        "fn",
        "self",
        "Self",
    }
)


def _is_resolvable_type(
    type_expr: str,
    known_types: set[str],
    known_constants: set[str],
) -> bool:
    """Check if identifier tokens in a type expr resolve to known types/primitives."""
    tokens = set(re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", type_expr))
    allowed = _PRIMITIVE_TYPES | _STD_TYPES_AND_KEYWORDS | known_types | known_constants
    return tokens.issubset(allowed)


_DIVIDER = "// " + "=" * 70


class Cando2Preparer:
    """Prepares target project workspace for execution with cando2."""

    def __init__(
        self,
        project_dir: Path,
        cando2_path: Path | None = None,
        runner_toolchain: str = DEFAULT_RUNNER_TOOLCHAIN,
    ) -> None:
        self.project_dir = project_dir.resolve()
        self.layout = Cando2Layout(self.project_dir)
        self.cando2_path = (
            cando2_path.resolve() if cando2_path else get_local_cando2_path()
        )
        self.runner_toolchain = runner_toolchain

    def setup(
        self,
        timeout_s: float,
        initial_test_vectors: Path | None = None,
        initial_runner: Path | None = None,
        overwrite: bool = False,
        target_kind: str | None = None,
        seed_agent_assets: bool = True,
    ) -> None:
        kind = detect_project_kind(self.project_dir, target_kind=target_kind)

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
        if seed_agent_assets and (
            vectors_dir is None or not any(vectors_dir.rglob("*.json"))
        ):
            self.scaffold_test_vectors(kind=kind, overwrite=overwrite)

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

        if not (self.project_dir / ".scripts" / "run_tests.sh").exists() or overwrite:
            WorkspaceManager.write_runner_script(self.project_dir)
        if seed_agent_assets:
            self.scaffold_templates(overwrite=overwrite)
        WorkspaceManager.ensure_gitignore(self.project_dir)

    def generate_runner_main_rs(
        self,
        skeleton: ProjectSkeleton | None = None,
    ) -> str:
        """Synthesize compiling runner/src/main.rs using symbolic AST analysis."""
        from test_infrastructure.core.skeleton import (
            SkeletonExtractor,
        )

        if skeleton is None:
            try:
                skeleton = SkeletonExtractor().extract_skeleton(
                    self.project_dir,
                    target_kind="lib",
                    include_callees=False,
                )
            except Exception as e:
                logger.warning(
                    "Failed to extract skeleton for runner scaffolding: %s", e
                )
                return RUNNER_MAIN_RS_TEMPLATE.read_text(encoding="utf-8")

        crate_name = skeleton.metadata.name
        ffi_funcs = [f for f in skeleton.functions if f.is_c_ffi]
        if not ffi_funcs:
            ffi_funcs = [
                f for f in skeleton.functions if f.is_public and f.name != "main"
            ]

        if not ffi_funcs:
            return RUNNER_MAIN_RS_TEMPLATE.read_text(encoding="utf-8")

        primary_fn = next((f for f in ffi_funcs if f.name == crate_name), None)
        if not primary_fn:
            primary_fn = next(
                (
                    f
                    for f in ffi_funcs
                    if any(f.name.endswith(s) for s in ("_new", "_init", "_create"))
                ),
                ffi_funcs[0],
            )

        aux_funcs = [f for f in ffi_funcs if f.name != primary_fn.name]
        primary_sig = _clean_fn_pointer_sig(primary_fn.signature)

        lines: list[str] = [
            """#![cfg_attr(fuzzing, no_main)]
#![allow(unused_imports, dead_code)]

// Automatically synthesized test harness for candidate library.
// See runner/README.md for cando2 reference, macro usage, and utilities.
use cando2::{utils::util, *};
use std::ffi::c_void;""",
            "",
        ]

        # Compute transitive type reachability from scaffolded functions
        available_structs = {st.name: st for st in skeleton.structs}
        available_enums = {en.name: en for en in skeleton.enums}
        available_aliases = {ta.name: ta for ta in skeleton.type_aliases}
        all_custom_names = (
            set(available_structs) | set(available_enums) | set(available_aliases)
        )

        scaffolded_funcs = [primary_fn] + aux_funcs
        seed_types: set[str] = set()
        for fn in scaffolded_funcs:
            seed_types.update(re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", fn.signature))
        seed_types &= all_custom_names

        reachable_types = set(seed_types)
        worklist = list(seed_types)
        while worklist:
            current = worklist.pop()
            deps: set[str] = set()
            if current in available_structs:
                for f in available_structs[current].fields:
                    deps.update(
                        re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", f.type_annotation)
                    )
            elif current in available_aliases:
                deps.update(
                    re.findall(
                        r"\b[a-zA-Z_][a-zA-Z0-9_]*\b",
                        available_aliases[current].alias_type,
                    )
                )
            new_deps = (deps & all_custom_names) - reachable_types
            reachable_types.update(new_deps)
            worklist.extend(new_deps)

        # Collect referenced tokens to determine constant reachability
        referenced_tokens: set[str] = set()
        for fn in scaffolded_funcs:
            referenced_tokens.update(
                re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", fn.signature)
            )
        for name in reachable_types:
            if name in available_structs:
                for f in available_structs[name].fields:
                    referenced_tokens.update(
                        re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", f.type_annotation)
                    )
            elif name in available_aliases:
                referenced_tokens.update(
                    re.findall(
                        r"\b[a-zA-Z_][a-zA-Z0-9_]*\b",
                        available_aliases[name].alias_type,
                    )
                )

        reachable_const_names: set[str] = set()
        for cn in skeleton.constants:
            if cn.name in referenced_tokens or cn.const_type in _PRIMITIVE_TYPES:
                reachable_const_names.add(cn.name)

        # 1. Type Aliases (only transitively reachable & resolvable)
        resolvable_aliases: list[RustTypeAlias] = []
        seen_aliases: set[str] = set()
        for ta in skeleton.type_aliases:
            if ta.name in reachable_types and ta.name not in seen_aliases:
                if _is_resolvable_type(
                    ta.alias_type, reachable_types, reachable_const_names
                ):
                    seen_aliases.add(ta.name)
                    resolvable_aliases.append(ta)
                else:
                    logger.debug(
                        "Omitting unresolvable type alias: %s = %s",
                        ta.name,
                        ta.alias_type,
                    )

        if resolvable_aliases:
            lines.append(_DIVIDER)
            lines.append("// Type Aliases")
            lines.append(_DIVIDER)
            for ta in resolvable_aliases:
                lines.append(f"pub type {ta.name} = {ta.alias_type};")
            lines.append("")

        # 2. Enums (only transitively reachable)
        reachable_enums = [en for en in skeleton.enums if en.name in reachable_types]
        seen_enums: set[str] = set()
        if reachable_enums:
            lines.append(_DIVIDER)
            lines.append("// Enums")
            lines.append(_DIVIDER)
            for en in reachable_enums:
                if en.name not in seen_enums:
                    seen_enums.add(en.name)
                    for attr in en.attributes:
                        lines.append(attr)
                    if not en.attributes:
                        lines.append("#[repr(C)]")
                        lines.append("#[derive(Copy, Clone, Debug, PartialEq, Eq)]")
                    lines.append(f"pub enum {en.name} {{")
                    for v in en.variants:
                        val_str = f" = {v.value}" if v.value is not None else ""
                        lines.append(f"    {v.name}{val_str},")
                    lines.append("}")
            lines.append("")

        # 3. Constants
        reachable_consts = [
            cn for cn in skeleton.constants if cn.name in reachable_const_names
        ]
        seen_consts: set[str] = set()
        if reachable_consts:
            lines.append(_DIVIDER)
            lines.append("// Public Constants")
            lines.append(_DIVIDER)
            for cn in reachable_consts:
                if cn.name not in seen_consts:
                    seen_consts.add(cn.name)
                    val_str = f" = {cn.value}" if cn.value else ""
                    lines.append(f"pub const {cn.name}: {cn.const_type}{val_str};")
            lines.append("")

        # 4. Structs (only transitively reachable)
        reachable_structs = [
            st for st in skeleton.structs if st.name in reachable_types
        ]
        seen_structs: set[str] = set()
        if reachable_structs:
            lines.append(_DIVIDER)
            lines.append("// Data Structures")
            lines.append(_DIVIDER)
            for st in reachable_structs:
                if st.name not in seen_structs:
                    seen_structs.add(st.name)
                    for attr in st.attributes:
                        lines.append(attr)
                    if not st.attributes:
                        lines.append("#[repr(C)]")
                        lines.append("#[derive(Copy, Clone)]")
                    if st.fields:
                        lines.append(f"pub struct {st.name} {{")
                        for f in st.fields:
                            vis = "pub " if f.is_public else ""
                            lines.append(f"    {vis}{f.name}: {f.type_annotation},")
                        lines.append("}")
                    else:
                        lines.append(f"pub struct {st.name};")
            lines.append("")

        # 5. Auxiliary lib_fn! Blocks
        seen_aux: set[str] = set()
        if aux_funcs:
            lines.append(_DIVIDER)
            lines.append("// Auxiliary Functions via lib_fn!")
            lines.append(_DIVIDER)
            for fn_info in aux_funcs:
                if fn_info.name in seen_aux:
                    continue
                seen_aux.add(fn_info.name)
                alias_name = (
                    "".join(part.capitalize() for part in fn_info.name.split("_"))
                    + "Fn"
                )
                clean_sig = _clean_fn_pointer_sig(fn_info.signature)
                lines.append(f"""\
type {alias_name} = {clean_sig};
lib_fn! {{
    name: {fn_info.name}_fn,
    library: LIBRARY,
    symbol: b"{fn_info.name}",
    signature: {alias_name},
}}""")
                lines.append("")

        # 6. Primary Candidate in harness!
        aux_call = (
            f"        // Auxiliary call: {aux_funcs[0].name}_fn()(...);\n"
            if aux_funcs
            else ""
        )
        lines.append(f"""\
{_DIVIDER}
// Primary Candidate Harness
{_DIVIDER}
harness! {{
    state: {{
        // State fields for test_vectors/*.json
    }},

    library: "{crate_name}",
    symbol: "{primary_fn.name}",

    signature: {primary_sig},

    fn run(&mut self) {{
        // Execute candidate function via (*SYMBOL)(...):
        // Example: unsafe {{ (*SYMBOL)(...) }};
{aux_call}        todo!("Harness run() not yet implemented");
    }}
}}""")
        lines.append("")

        return "\n".join(lines)

    def scaffold_runner(
        self,
        overwrite: bool = False,
        skeleton: ProjectSkeleton | None = None,
    ) -> Path:
        """Scaffolds a clean starter runner/ directory from templates."""
        runner_dir = self.layout.runner_dir
        src_dir = runner_dir / "src"
        src_dir.mkdir(parents=True, exist_ok=True)

        cargo_dest = runner_dir / "Cargo.toml"
        main_dest = src_dir / "main.rs"
        readme_dest = runner_dir / "README.md"
        toolchain_dest = runner_dir / "rust-toolchain.toml"

        if overwrite or not cargo_dest.exists():
            cargo_dest.write_text(
                RUNNER_CARGO_TOML_TEMPLATE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )

        if overwrite or not main_dest.exists():
            main_dest.write_text(
                self.generate_runner_main_rs(skeleton=skeleton), encoding="utf-8"
            )

        if (overwrite or not readme_dest.exists()) and RUNNER_README_TEMPLATE.exists():
            readme_dest.write_text(
                RUNNER_README_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
            )

        if overwrite or not toolchain_dest.exists():
            toolchain_dest.write_text(
                f'[toolchain]\nchannel = "{self.runner_toolchain}"\n',
                encoding="utf-8",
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

    def scaffold_templates(self, overwrite: bool = False) -> Path | None:
        """Scaffold reference testing patterns guide in .scripts/."""
        if not TESTING_PATTERNS_TEMPLATE.exists():
            return None
        scripts_dir = self.project_dir / ".scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        target_path = scripts_dir / TESTING_PATTERNS_FILENAME
        if overwrite or not target_path.exists():
            target_path.write_text(
                TESTING_PATTERNS_TEMPLATE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            logger.debug("Scaffolded %s", target_path)
        return target_path

    @staticmethod
    def remove_templates(project_dir: Path) -> None:
        """Removes .scripts/TESTING_PATTERNS.md if present, preserving other scripts."""
        guide_path = project_dir / ".scripts" / TESTING_PATTERNS_FILENAME
        if guide_path.exists():
            guide_path.unlink()
            logger.debug("Removed %s", guide_path)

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
        """Patches Cargo.toml and ensures pinned toolchain in runner_dir."""
        toolchain_dest = runner_dir / "rust-toolchain.toml"
        if not toolchain_dest.exists():
            toolchain_dest.write_text(
                f'[toolchain]\nchannel = "{self.runner_toolchain}"\n',
                encoding="utf-8",
            )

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
        for sub in ["lib", "bin"]:
            rep = self.layout.report_path(sub)
            if rep.exists():
                rep.unlink()

        self.remove_templates(self.project_dir)
        WorkspaceManager.remove_runner_script(self.project_dir)
