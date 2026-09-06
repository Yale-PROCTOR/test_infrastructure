"""Tree-sitter based symbolic code analyzer and skeleton generator.

Extracts crate metadata, exported FFI symbols, structs, type aliases, callees,
and CLI entry points to synthesize a comprehensive `SKELETON.md`.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Literal

import tomlkit
import tree_sitter_rust
from pydantic import BaseModel, ConfigDict, Field
from tree_sitter import Language, Node, Parser

logger = logging.getLogger(__name__)

DEFAULT_SKELETON_JSON = "SKELETON.json"
DEFAULT_SKELETON_MD = "SKELETON.md"

# Initialize tree-sitter Rust parser singleton
_RUST_LANGUAGE = Language(tree_sitter_rust.language())


def _get_parser() -> Parser:
    return Parser(_RUST_LANGUAGE)


def _node_text(node: Node, content: bytes) -> str:
    """Extract text for a node directly from source bytes without calling node.text."""
    return content[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


class StructField(BaseModel):
    """Field in a Rust struct."""

    model_config = ConfigDict(frozen=True)

    name: str
    type_annotation: str
    is_public: bool = True


class RustStruct(BaseModel):
    """Extracted Rust struct definition."""

    model_config = ConfigDict(frozen=True)

    name: str
    file_path: str
    start_line: int
    end_line: int
    fields: list[StructField] = Field(default_factory=list)
    attributes: list[str] = Field(default_factory=list)
    definition: str = ""


class RustTypeAlias(BaseModel):
    """Extracted Rust type alias."""

    model_config = ConfigDict(frozen=True)

    name: str
    alias_type: str
    file_path: str
    start_line: int
    end_line: int


class ExportedFunction(BaseModel):
    """Extracted public or FFI function."""

    model_config = ConfigDict(frozen=True)

    name: str
    signature: str
    file_path: str
    start_line: int
    end_line: int
    callees: list[str] = Field(default_factory=list)
    is_c_ffi: bool = False
    is_public: bool = True


class CrateMetadata(BaseModel):
    """Crate and package metadata extracted from Cargo.toml."""

    model_config = ConfigDict(frozen=True)

    name: str
    version: str = "0.0.0"
    target_type: str = "lib"  # "lib", "bin", or "both"
    crate_types: list[str] = Field(default_factory=list)
    bin_names: list[str] = Field(default_factory=list)
    toolchain: str | None = None
    source_files: list[str] = Field(default_factory=list)


class RustConstant(BaseModel):
    """Extracted Rust public constant."""

    model_config = ConfigDict(frozen=True)

    name: str
    const_type: str
    value: str
    file_path: str
    start_line: int


class RustEnumVariant(BaseModel):
    """Variant in a Rust enum."""

    model_config = ConfigDict(frozen=True)

    name: str
    value: str | None = None


class RustEnum(BaseModel):
    """Extracted Rust enum definition."""

    model_config = ConfigDict(frozen=True)

    name: str
    file_path: str
    start_line: int
    end_line: int
    variants: list[RustEnumVariant] = Field(default_factory=list)
    attributes: list[str] = Field(default_factory=list)


class ProjectSkeleton(BaseModel):
    """Comprehensive symbolic AST model of a project."""

    model_config = ConfigDict(frozen=True)

    metadata: CrateMetadata
    functions: list[ExportedFunction] = Field(default_factory=list)
    structs: list[RustStruct] = Field(default_factory=list)
    enums: list[RustEnum] = Field(default_factory=list)
    constants: list[RustConstant] = Field(default_factory=list)
    type_aliases: list[RustTypeAlias] = Field(default_factory=list)
    cli_patterns: list[str] = Field(default_factory=list)


_RESERVED_C_IDENTIFIER_RE = re.compile(r"^(_[A-Z]|__)")
_RESERVED_C_TOKEN_RE = re.compile(r"\b(_[A-Z][a-zA-Z0-9_]*|__[a-zA-Z0-9_]*)\b")


def is_reserved_c_identifier(name: str) -> bool:
    """Check if an identifier is reserved under ISO C standard (ISO/IEC 9899 §7.1.3).

    Reserved identifiers include:
    - Any identifier starting with two underscores ('__').
    - Any identifier starting with '_' followed by uppercase letter ('_[A-Z]').
    """
    return bool(_RESERVED_C_IDENTIFIER_RE.match(name))


def references_reserved_c_identifier(text: str) -> bool:
    """Check if a type expression references any ISO C reserved identifier."""
    return bool(_RESERVED_C_TOKEN_RE.search(text))


class SkeletonExtractor:
    """Extracts symbolic project information and formats SKELETON files."""

    def __init__(self) -> None:
        self.parser = _get_parser()

    def extract_metadata(
        self,
        project_dir: Path,
        target_kind: Literal["lib", "bin", "both"] = "both",
    ) -> CrateMetadata:
        """Parse Cargo.toml and directory structure to extract crate metadata."""
        project_dir = project_dir.resolve()
        cargo_toml = project_dir / "Cargo.toml"

        name = project_dir.name
        version = "0.0.0"
        crate_types: list[str] = []
        bin_names: list[str] = []

        if cargo_toml.exists():
            try:
                doc = tomlkit.parse(cargo_toml.read_text(encoding="utf-8"))
                pkg = doc.get("package", {})
                if isinstance(pkg, dict):
                    name = str(pkg.get("name", name))
                    version = str(pkg.get("version", version))

                lib_sec = doc.get("lib", {})
                if isinstance(lib_sec, dict):
                    raw_ct = lib_sec.get("crate-type", [])
                    if isinstance(raw_ct, list):
                        crate_types = [str(x) for x in raw_ct]

                bins = doc.get("bin", [])
                if isinstance(bins, list):
                    for b in bins:
                        if isinstance(b, dict) and "name" in b:
                            bin_names.append(str(b["name"]))
            except Exception as e:
                logger.warning("Failed to parse Cargo.toml in %s: %s", project_dir, e)

        # Infer binaries if not explicitly declared in Cargo.toml
        if not bin_names and (
            (project_dir / "src_main_main.rs").exists()
            or (project_dir / "src" / "main.rs").exists()
            or (project_dir / "main.rs").exists()
        ):
            bin_names.append(name)

        has_lib = (
            bool(crate_types)
            or (project_dir / "lib.rs").exists()
            or (project_dir / "src" / "lib.rs").exists()
        )
        has_bin = bool(bin_names)

        if has_lib and has_bin:
            target_type = "both"
        elif has_bin:
            target_type = "bin"
        else:
            target_type = "lib"

        toolchain = None
        toolchain_file = project_dir / "rust-toolchain"
        if toolchain_file.exists():
            toolchain = toolchain_file.read_text(encoding="utf-8").strip()

        # Find all .rs source files matching target scope
        excluded_dirs = {
            ".git",
            "target",
            "runner",
            ".testinfra",
            "tests",
            "benches",
            "examples",
        }
        source_files: list[str] = []
        for p in sorted(project_dir.rglob("*.rs")):
            rel = p.relative_to(project_dir)
            parts = rel.parts
            if any(part in excluded_dirs for part in parts):
                continue
            # Ignore root build scripts
            if len(parts) == 1 and parts[0] == "build.rs":
                continue
            # Target-specific filtering
            if target_kind == "lib":
                # Exclude dedicated binary entry points
                if parts == ("main.rs",) or parts == ("src", "main.rs"):
                    continue
                if parts == ("src_main_main.rs",) or (
                    len(parts) > 1 and parts[1] == "bin"
                ):
                    continue
            source_files.append(str(rel))

        return CrateMetadata(
            name=name,
            version=version,
            target_type=target_type,
            crate_types=crate_types,
            bin_names=bin_names,
            toolchain=toolchain,
            source_files=source_files,
        )

    def extract_skeleton(
        self,
        project_dir: Path,
        target_kind: Literal["lib", "bin", "both"] = "both",
        include_callees: bool = True,
    ) -> ProjectSkeleton:
        """Parse all Rust source files with tree-sitter to build ProjectSkeleton."""
        project_dir = project_dir.resolve()
        metadata = self.extract_metadata(project_dir, target_kind=target_kind)

        functions: list[ExportedFunction] = []
        structs: list[RustStruct] = []
        enums: list[RustEnum] = []
        constants: list[RustConstant] = []
        type_aliases: list[RustTypeAlias] = []
        cli_patterns: list[str] = []

        for rel_path_str in metadata.source_files:
            file_path = project_dir / rel_path_str
            try:
                content = file_path.read_bytes()
            except OSError as e:
                logger.warning("Failed to read %s: %s", file_path, e)
                continue

            tree = self.parser.parse(content)
            root = tree.root_node

            (
                file_funcs,
                file_structs,
                file_enums,
                file_consts,
                file_types,
            ) = self._extract_file_items(
                root, rel_path_str, content, include_callees=include_callees
            )
            functions.extend(file_funcs)
            structs.extend(file_structs)
            enums.extend(file_enums)
            constants.extend(file_consts)
            type_aliases.extend(file_types)

            # Check CLI entry points in main files only when targeting binaries
            if target_kind in {"bin", "both"} and (
                "main" in rel_path_str or metadata.target_type in {"bin", "both"}
            ):
                detected = self._extract_cli_patterns(
                    content.decode("utf-8", errors="replace")
                )
                for pat in detected:
                    if pat not in cli_patterns:
                        cli_patterns.append(pat)

        return ProjectSkeleton(
            metadata=metadata,
            functions=functions,
            structs=structs,
            enums=enums,
            constants=constants,
            type_aliases=type_aliases,
            cli_patterns=cli_patterns,
        )

    def _extract_file_items(
        self,
        root: Node,
        rel_path: str,
        content: bytes,
        include_callees: bool = True,
    ) -> tuple[
        list[ExportedFunction],
        list[RustStruct],
        list[RustEnum],
        list[RustConstant],
        list[RustTypeAlias],
    ]:
        """Walk a file's AST root to extract items (funcs, structs, enums, consts)."""
        functions: list[ExportedFunction] = []
        structs: list[RustStruct] = []
        enums: list[RustEnum] = []
        constants: list[RustConstant] = []
        type_aliases: list[RustTypeAlias] = []

        pending_attributes: list[str] = []

        for child in root.named_children:
            if child.type == "attribute_item":
                attr_text = _node_text(child, content).strip()
                pending_attributes.append(attr_text)
                continue

            if child.type == "function_item":
                func = self._parse_function_item(
                    child, rel_path, content, include_callees=include_callees
                )
                if func and (func.is_public or func.is_c_ffi or "main" in rel_path):
                    functions.append(func)
                pending_attributes = []
                continue

            if child.type == "struct_item":
                st = self._parse_struct_item(
                    child, rel_path, pending_attributes, content
                )
                if st:
                    structs.append(st)
                pending_attributes = []
                continue

            if child.type == "enum_item":
                en = self._parse_enum_item(child, rel_path, pending_attributes, content)
                if en:
                    enums.append(en)
                pending_attributes = []
                continue

            if child.type == "const_item":
                cn = self._parse_const_item(child, rel_path, content)
                if cn:
                    constants.append(cn)
                pending_attributes = []
                continue

            if child.type == "type_item":
                alias = self._parse_type_item(child, rel_path, content)
                if alias:
                    type_aliases.append(alias)
                pending_attributes = []
                continue

            # Clear pending attributes if unrelated node
            pending_attributes = []

        return functions, structs, enums, constants, type_aliases

    def _parse_function_item(
        self,
        node: Node,
        rel_path: str,
        content: bytes,
        include_callees: bool = True,
    ) -> ExportedFunction | None:
        """Parse a function_item node into ExportedFunction."""
        name_node = node.child_by_field_name("name")
        if not name_node:
            return None
        fn_name = _node_text(name_node, content)

        body_node = node.child_by_field_name("body")
        if body_node:
            signature = (
                content[node.start_byte : body_node.start_byte]
                .decode("utf-8", errors="replace")
                .strip()
            )
        else:
            full_text = _node_text(node, content)
            signature = full_text.split("{")[0].strip()

        # Clean multiple whitespaces in signature
        signature = re.sub(r"\s+", " ", signature)

        is_public = any(c.type == "visibility_modifier" for c in node.children)
        is_c_ffi = 'extern "C"' in signature or "extern 'C'" in signature

        # Find internal callees inside body only if requested
        callees: list[str] = []
        if include_callees and body_node:
            self._find_callees(body_node, callees, content)

        # Deduplicate callees while preserving order
        unique_callees: list[str] = []
        for c in callees:
            if c != fn_name and c not in unique_callees:
                unique_callees.append(c)

        return ExportedFunction(
            name=fn_name,
            signature=signature,
            file_path=rel_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            callees=unique_callees,
            is_c_ffi=is_c_ffi,
            is_public=is_public,
        )

    def _find_callees(
        self, body_node: Node, callees: list[str], content: bytes
    ) -> None:
        """Collect function names from call_expression nodes using TreeCursor."""
        cursor = body_node.walk()
        visited_children = False
        while True:
            if not visited_children and cursor.goto_first_child():
                node = cursor.node
                if node is not None and node.type == "call_expression":
                    fn_node = node.child_by_field_name("function")
                    if fn_node:
                        fn_text = _node_text(fn_node, content)
                        call_name = fn_text.split("::")[-1].split(".")[-1].strip("()")
                        if call_name.isidentifier():
                            callees.append(call_name)
                visited_children = False
                continue
            if cursor.goto_next_sibling():
                node = cursor.node
                if node is not None and node.type == "call_expression":
                    fn_node = node.child_by_field_name("function")
                    if fn_node:
                        fn_text = _node_text(fn_node, content)
                        call_name = fn_text.split("::")[-1].split(".")[-1].strip("()")
                        if call_name.isidentifier():
                            callees.append(call_name)
                visited_children = False
                continue
            if cursor.goto_parent():
                visited_children = True
                continue
            break

    def _parse_struct_item(
        self, node: Node, rel_path: str, attributes: list[str], content: bytes
    ) -> RustStruct | None:
        """Parse a struct_item node into RustStruct."""
        name_node = node.child_by_field_name("name")
        if not name_node:
            return None
        name = _node_text(name_node, content)
        if is_reserved_c_identifier(name):
            return None

        fields: list[StructField] = []
        body_node = node.child_by_field_name("body")
        if body_node:
            for field in body_node.named_children:
                if field.type == "field_declaration":
                    fname_node = field.child_by_field_name("name")
                    ftype_node = field.child_by_field_name("type")
                    if fname_node and ftype_node:
                        fname = _node_text(fname_node, content)
                        ftype = _node_text(ftype_node, content)
                        is_pub = any(
                            c.type == "visibility_modifier" for c in field.children
                        )
                        fields.append(
                            StructField(
                                name=fname,
                                type_annotation=ftype,
                                is_public=is_pub,
                            )
                        )

        def_text = _node_text(node, content).strip()

        return RustStruct(
            name=name,
            file_path=rel_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            fields=fields,
            attributes=list(attributes),
            definition=def_text,
        )

    def _parse_enum_item(
        self, node: Node, rel_path: str, attributes: list[str], content: bytes
    ) -> RustEnum | None:
        """Parse an enum_item node into RustEnum."""
        is_pub = any(c.type == "visibility_modifier" for c in node.children)
        name_node = node.child_by_field_name("name")
        if not is_pub or not name_node:
            return None
        name = _node_text(name_node, content)
        if is_reserved_c_identifier(name):
            return None

        variants: list[RustEnumVariant] = []
        body_node = node.child_by_field_name("variants")
        if not body_node:
            for c in node.named_children:
                if c.type == "enum_variant_list":
                    body_node = c
                    break

        if body_node:
            for child in body_node.named_children:
                if child.type == "enum_variant":
                    vname_node = child.child_by_field_name("name")
                    vval_node = child.child_by_field_name("value")
                    if vname_node:
                        vname = _node_text(vname_node, content)
                        vval = _node_text(vval_node, content) if vval_node else None
                        variants.append(RustEnumVariant(name=vname, value=vval))

        return RustEnum(
            name=name,
            file_path=rel_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            variants=variants,
            attributes=list(attributes),
        )

    def _parse_const_item(
        self, node: Node, rel_path: str, content: bytes
    ) -> RustConstant | None:
        """Parse a const_item node into RustConstant."""
        is_pub = any(c.type == "visibility_modifier" for c in node.children)
        if not is_pub:
            return None
        name_node = node.child_by_field_name("name")
        type_node = node.child_by_field_name("type")
        val_node = node.child_by_field_name("value")
        if not name_node or not type_node:
            return None

        name = _node_text(name_node, content)
        if is_reserved_c_identifier(name):
            return None

        return RustConstant(
            name=name,
            const_type=_node_text(type_node, content),
            value=_node_text(val_node, content) if val_node else "",
            file_path=rel_path,
            start_line=node.start_point.row + 1,
        )

    def _parse_type_item(
        self, node: Node, rel_path: str, content: bytes
    ) -> RustTypeAlias | None:
        """Parse a type_item node into RustTypeAlias."""
        name_node = node.child_by_field_name("name")
        type_node = node.child_by_field_name("type")
        if not name_node or not type_node:
            return None

        name = _node_text(name_node, content)
        alias_type = _node_text(type_node, content)
        if is_reserved_c_identifier(name) or references_reserved_c_identifier(
            alias_type
        ):
            return None

        return RustTypeAlias(
            name=name,
            alias_type=alias_type,
            file_path=rel_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
        )

    def _extract_cli_patterns(self, text: str) -> list[str]:
        """Scan main file text for CLI subcommands, usage strings, or flags."""
        patterns: list[str] = []

        # Find usage strings
        usage_matches = re.findall(r'(Usage:[^"]+)', text, re.IGNORECASE)
        for u in usage_matches:
            lines = [ln.strip() for ln in u.split("\\n") if ln.strip()]
            for ln in lines:
                if ln and ln not in patterns:
                    patterns.append(ln)

        # Find match arms with string commands (e.g. "demo" | "summary" => ...)
        cmd_matches = re.findall(r'"([a-zA-Z0-9_\-]+)"\s*=>', text)
        for cmd in cmd_matches:
            if cmd not in {"help", "version", "error", ""}:
                entry = f"Subcommand / argument: '{cmd}'"
                if entry not in patterns:
                    patterns.append(entry)

        return patterns

    def generate_skeleton_markdown(self, skeleton: ProjectSkeleton) -> str:
        """Format the ProjectSkeleton into a clean, comprehensive markdown document."""
        md: list[str] = []
        meta = skeleton.metadata

        md.append("# Project Skeleton & Interface Summary")
        md.append("")
        md.append("## 1. Package Metadata")
        md.append(f"- **Crate Name**: `{meta.name}`")
        md.append(f"- **Version**: `{meta.version}`")
        md.append(f"- **Target Type**: `{meta.target_type}`")
        if meta.crate_types:
            md.append(
                f"- **Crate Types**: {', '.join(f'`{ct}`' for ct in meta.crate_types)}"
            )
        if meta.bin_names:
            md.append(
                f"- **Binary Targets**: {', '.join(f'`{b}`' for b in meta.bin_names)}"
            )
        if meta.toolchain:
            md.append(f"- **Rust Toolchain**: `{meta.toolchain}`")
        md.append(
            f"- **Source Files**: {', '.join(f'`{sf}`' for sf in meta.source_files)}"
        )
        md.append("")

        # Exported FFI Functions
        ffi_funcs = [f for f in skeleton.functions if f.is_c_ffi]
        other_pub_funcs = [
            f for f in skeleton.functions if not f.is_c_ffi and f.is_public
        ]

        if ffi_funcs:
            md.append('## 2. Exported FFI Functions (`extern "C"`)')
            md.append("")
            for fn in ffi_funcs:
                loc = f"{fn.file_path}:{fn.start_line}-{fn.end_line}"
                md.append(f"### `{fn.name}`")
                md.append(f"- **Location**: `{loc}`")
                md.append("```rust")
                md.append(fn.signature)
                md.append("```")
                if fn.callees:
                    callees_str = ", ".join(f"`{c}`" for c in fn.callees[:8])
                    if len(fn.callees) > 8:
                        callees_str += f" (+{len(fn.callees) - 8} more)"
                    md.append(f"- **Callees**: {callees_str}")
                md.append("")

        if other_pub_funcs:
            md.append("## 3. Other Public Functions")
            md.append("")
            for fn in other_pub_funcs:
                loc = f"{fn.file_path}:{fn.start_line}-{fn.end_line}"
                md.append(f"### `{fn.name}`")
                md.append(f"- **Location**: `{loc}`")
                md.append("```rust")
                md.append(fn.signature)
                md.append("```")
                if fn.callees:
                    callees_str = ", ".join(f"`{c}`" for c in fn.callees[:5])
                    md.append(f"- **Callees**: {callees_str}")
                md.append("")

        # Structs
        if skeleton.structs:
            md.append("## 4. Key Struct Definitions")
            md.append("")
            for st in skeleton.structs:
                loc = f"{st.file_path}:{st.start_line}-{st.end_line}"
                md.append(f"### `{st.name}`")
                md.append(f"- **Location**: `{loc}`")
                md.append("")
                md.append("```rust")
                for attr in st.attributes:
                    md.append(attr)
                if st.fields:
                    md.append(f"pub struct {st.name} {{")
                    for f in st.fields:
                        vis = "pub " if f.is_public else ""
                        md.append(f"    {vis}{f.name}: {f.type_annotation},")
                    md.append("}")
                else:
                    md.append(f"pub struct {st.name};")
                md.append("```")
                md.append("")

        # Enums
        if skeleton.enums:
            md.append("## 5. Key Enum Definitions")
            md.append("")
            for en in skeleton.enums:
                loc = f"{en.file_path}:{en.start_line}-{en.end_line}"
                md.append(f"### `{en.name}`")
                md.append(f"- **Location**: `{loc}`")
                md.append("")
                md.append("```rust")
                for attr in en.attributes:
                    md.append(attr)
                md.append(f"pub enum {en.name} {{")
                for v in en.variants:
                    val_str = f" = {v.value}" if v.value is not None else ""
                    md.append(f"    {v.name}{val_str},")
                md.append("}")
                md.append("```")
                md.append("")

        # Constants
        if skeleton.constants:
            md.append("## 6. Public Constants")
            md.append("")
            for cn in skeleton.constants:
                loc = f"{cn.file_path}:{cn.start_line}"
                val_str = f" = {cn.value}" if cn.value else ""
                md.append(
                    f"- `pub const {cn.name}: {cn.const_type}{val_str};` (`{loc}`)"
                )
            md.append("")

        # Type Aliases
        if skeleton.type_aliases:
            md.append("## 7. Type Aliases")
            md.append("")
            for ta in skeleton.type_aliases:
                loc = f"{ta.file_path}:{ta.start_line}"
                md.append(f"- `pub type {ta.name} = {ta.alias_type};` (`{loc}`)")
            md.append("")

        # CLI Patterns (for Binaries)
        if skeleton.cli_patterns:
            md.append("## 8. CLI Entry Points & Subcommands")
            md.append("")
            cleaned_patterns = [
                p.strip()
                for p in skeleton.cli_patterns
                if p.strip() and p.strip() not in {r"\0"}
            ]
            if cleaned_patterns:
                md.append("```text")
                for pat in cleaned_patterns:
                    md.append(pat)
                md.append("```")
                md.append("")

        return "\n".join(md)

    def generate_skeleton_json(self, skeleton: ProjectSkeleton) -> str:
        """Serialize ProjectSkeleton to a clean, indented JSON string."""
        return skeleton.model_dump_json(indent=2)

    def write_skeleton(
        self,
        project_dir: Path,
        output_file: Path | None = None,
        format: str = "json",
        target_kind: Literal["lib", "bin", "both"] = "both",
        include_callees: bool = True,
    ) -> Path | list[Path]:
        """Extract and write skeleton representation for a project.

        Args:
            project_dir: Path to Rust project.
            output_file: Optional output path.
            format: "json", "markdown", or "all". Default is "json".
            target_kind: Target crate type filter ("lib", "bin", or "both").
            include_callees: Whether to explore function bodies for callee call graphs.

        Returns:
            Path if a single format is generated, or list[Path] if "all" is specified.
        """
        project_dir = project_dir.resolve()
        skeleton = self.extract_skeleton(
            project_dir,
            target_kind=target_kind,
            include_callees=include_callees,
        )

        if format == "json":
            dest = (
                output_file.resolve()
                if output_file
                else (project_dir / DEFAULT_SKELETON_JSON)
            )
            dest.write_text(self.generate_skeleton_json(skeleton), encoding="utf-8")
            logger.info(
                "Generated %s (%d functions, %d structs)",
                dest,
                len(skeleton.functions),
                len(skeleton.structs),
            )
            return dest

        if format == "markdown":
            dest = (
                output_file.resolve()
                if output_file
                else (project_dir / DEFAULT_SKELETON_MD)
            )
            dest.write_text(self.generate_skeleton_markdown(skeleton), encoding="utf-8")
            logger.info(
                "Generated %s (%d functions, %d structs)",
                dest,
                len(skeleton.functions),
                len(skeleton.structs),
            )
            return dest

        if format == "all":
            if output_file:
                out = output_file.resolve()
                if out.is_dir() or output_file.suffix == "":
                    json_dest = out / DEFAULT_SKELETON_JSON
                    md_dest = out / DEFAULT_SKELETON_MD
                else:
                    json_dest = out.with_suffix(".json")
                    md_dest = out.with_suffix(".md")
            else:
                json_dest = project_dir / DEFAULT_SKELETON_JSON
                md_dest = project_dir / DEFAULT_SKELETON_MD

            json_dest.parent.mkdir(parents=True, exist_ok=True)
            md_dest.parent.mkdir(parents=True, exist_ok=True)
            json_dest.write_text(
                self.generate_skeleton_json(skeleton), encoding="utf-8"
            )
            md_dest.write_text(
                self.generate_skeleton_markdown(skeleton), encoding="utf-8"
            )
            logger.info(
                "Generated %s and %s (%d functions, %d structs)",
                json_dest,
                md_dest,
                len(skeleton.functions),
                len(skeleton.structs),
            )
            return [json_dest, md_dest]

        msg = (
            f"Unsupported skeleton format: '{format}'."
            " Must be 'json', 'markdown', or 'all'."
        )
        raise ValueError(msg)
