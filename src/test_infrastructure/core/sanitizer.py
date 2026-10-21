from __future__ import annotations

import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# Domain-aware dynamic token patterns
SHA256_REGEX = re.compile(r"\b[0-9a-fA-F]{64}\b")
SHA1_REGEX = re.compile(r"\b[0-9a-fA-F]{40}\b")
EPHEMERAL_SETUP_DIR_REGEX = re.compile(
    r"(?:/tmp|/var/tmp)/[a-zA-Z0-9_\-\.]*cando_setup_[^\s\"\'\`;<>(),\[\]:]*"
)
TIMESTAMP_REGEX = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
TIMESTAMP_REPLACEMENT = (
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)
DEV_INODE_REGEX = re.compile(r"\b(Dev/Inode|inode|Inode):\s*\d+(?:/\d+)?\b")
EPOCH_TIME_FIELD_REGEX = re.compile(r"\b(ctime|mtime|atime):\s*\d+\b")
EPOCH_TIMESTAMP_REGEX = re.compile(r"\b1\d{9}\b")


class VectorSanitizer:
    """Strategy-agnostic sanitizer that converts hardcoded workspace paths

    and volatile domain tokens in test vector outputs into deterministic,
    relocatable regex patterns.
    """

    @staticmethod
    def discover_dynamic_paths(project_dir: Path) -> list[str]:
        """Collect potential dynamic path prefixes associated with the project."""
        paths: set[str] = set()

        resolved = project_dir.resolve()
        paths.add(str(resolved))
        paths.add(str(project_dir))

        target_dir = resolved / "target"
        paths.add(str(target_dir))

        # Check for symlinks or aliases in the parent directory
        parent = resolved.parent
        if parent.exists():
            for sibling in parent.iterdir():
                if sibling.is_symlink():
                    try:
                        if sibling.resolve() == resolved:
                            paths.add(str(sibling.resolve()))
                            paths.add(str(sibling))
                    except OSError:
                        pass

        # Include standard temp directories if temporary setups were used
        temp_dir = Path(tempfile.gettempdir()).resolve()
        paths.add(str(temp_dir))

        # Filter out root/drive paths (e.g. /, C:\, .) and sort descending
        # by length so longer/more specific paths are matched first.
        valid_paths: set[str] = set()
        for p in paths:
            if not p or len(p) <= 3 or p in ("/", "\\", "."):
                continue
            valid_paths.add(p)
            valid_paths.add(p.replace("\\", "/"))

        return sorted(valid_paths, key=len, reverse=True)

    @staticmethod
    def escape_regex_literal(text: str) -> str:
        """Escape standard regex metacharacters without escaping whitespace."""
        return re.sub(r"([\\^$.*+?()[\]{}|])", r"\\\1", text)

    @staticmethod
    def _resolve_path_wildcard(pattern: str, start: int, end: int) -> str:
        preceding = pattern[start - 1] if start > 0 else ""
        succeeding = pattern[end] if end < len(pattern) else ""

        if preceding == '"' and succeeding == '"':
            return r'[^"\r\n]+'
        if preceding == "'" and succeeding == "'":
            return r"[^'\r\n]+"
        if preceding == "`" and succeeding == "`":
            return r"[^`\r\n]+"
        return r"\S+"

    @classmethod
    def sanitize_output_pattern(
        cls,
        pattern: str,
        dynamic_paths: list[str] | None = None,
        enable_domain_tokens: bool = True,
    ) -> tuple[str, bool]:
        """Convert a pattern containing dynamic paths or domain tokens into an anchored
        regex.

        Returns (new_pattern, was_modified).
        """

        if not pattern:
            return pattern, False

        # If already an anchored regex, preserve as-is without double-wrapping
        if pattern.startswith("(?s)^") and pattern.endswith("$"):
            return pattern, False

        paths = dynamic_paths or []
        escaped_roots = [re.escape(p) for p in paths if p]
        path_pattern = (
            rf"(?:{'|'.join(escaped_roots)})"
            r"(?:(?=[/\\\\\s\"\'\`;<>(),\[\]:]|$)[^\s\"\'\`;<>(),\[\]:]*)"
            if escaped_roots
            else None
        )

        spans: list[tuple[int, int, str]] = []

        if path_pattern:
            for m in re.finditer(path_pattern, pattern):
                spans.append(
                    (
                        m.start(),
                        m.end(),
                        cls._resolve_path_wildcard(pattern, m.start(), m.end()),
                    )
                )

        if enable_domain_tokens:
            for m in EPHEMERAL_SETUP_DIR_REGEX.finditer(pattern):
                spans.append(
                    (
                        m.start(),
                        m.end(),
                        cls._resolve_path_wildcard(pattern, m.start(), m.end()),
                    )
                )

            for m in SHA256_REGEX.finditer(pattern):
                spans.append((m.start(), m.end(), r"[0-9a-fA-F]{64}"))

            for m in SHA1_REGEX.finditer(pattern):
                spans.append((m.start(), m.end(), r"[0-9a-fA-F]{40}"))

            for m in TIMESTAMP_REGEX.finditer(pattern):
                spans.append((m.start(), m.end(), TIMESTAMP_REPLACEMENT))

            for m in DEV_INODE_REGEX.finditer(pattern):
                spans.append((m.start(), m.end(), rf"{m.group(1)}:\s*\d+(?:/\d+)?"))

            for m in EPOCH_TIME_FIELD_REGEX.finditer(pattern):
                spans.append((m.start(), m.end(), rf"{m.group(1)}:\s*\d+"))

            for m in EPOCH_TIMESTAMP_REGEX.finditer(pattern):
                spans.append((m.start(), m.end(), r"\d{9,10}"))

        if not spans:
            return pattern, False

        # Sort by start ascending, then length descending
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))

        non_overlapping: list[tuple[int, int, str]] = []
        current_end = -1
        for start, end, replacement in spans:
            if start >= current_end:
                non_overlapping.append((start, end, replacement))
                current_end = end

        if not non_overlapping:
            return pattern, False

        parts: list[str] = ["(?s)^"]
        last_idx = 0
        for start, end, replacement in non_overlapping:
            literal_chunk = pattern[last_idx:start]
            parts.append(cls.escape_regex_literal(literal_chunk))
            parts.append(replacement)
            last_idx = end

        trailing_chunk = pattern[last_idx:]
        parts.append(cls.escape_regex_literal(trailing_chunk))
        parts.append("$")

        return "".join(parts), True

    @classmethod
    def sanitize_vector_data(
        cls,
        data: dict[str, Any],
        dynamic_paths: list[str] | None = None,
        enable_domain_tokens: bool = True,
    ) -> bool:
        """Sanitizes an in-memory test vector dict. Returns True if modified."""
        modified = False

        for channel in ("stdout", "stderr"):
            val = data.get(channel)
            if val is None:
                continue

            if isinstance(val, dict):
                # If already an explicit regex, do not modify
                if val.get("is_regex") is True:
                    continue
                pat = val.get("pattern", "")
                if isinstance(pat, str):
                    new_pat, changed = cls.sanitize_output_pattern(
                        pat, dynamic_paths, enable_domain_tokens=enable_domain_tokens
                    )
                    if changed:
                        val["pattern"] = new_pat
                        val["is_regex"] = True
                        modified = True
            elif isinstance(val, str):
                new_pat, changed = cls.sanitize_output_pattern(
                    val, dynamic_paths, enable_domain_tokens=enable_domain_tokens
                )
                if changed:
                    data[channel] = {"pattern": new_pat, "is_regex": True}
                    modified = True

        return modified

    @classmethod
    def sanitize_vector_file(
        cls,
        vector_path: Path,
        dynamic_paths: list[str] | None = None,
        enable_domain_tokens: bool = True,
    ) -> bool:
        """Sanitizes a single test vector JSON file on disk."""
        if not vector_path.is_file() or vector_path.suffix.lower() != ".json":
            return False

        try:
            content = vector_path.read_text(encoding="utf-8")
            data = json.loads(content)
            if not isinstance(data, dict):
                return False

            if cls.sanitize_vector_data(
                data, dynamic_paths, enable_domain_tokens=enable_domain_tokens
            ):
                vector_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                logger.info(
                    "Sanitized dynamic paths and tokens in test vector %s to regex",
                    vector_path,
                )
                return True
        except Exception as e:
            logger.warning("Failed to sanitize vector %s: %s", vector_path, e)

        return False

    @classmethod
    def sanitize_workspace(
        cls,
        project_dir: Path,
        extra_paths: list[str] | None = None,
        enable_domain_tokens: bool = True,
    ) -> int:
        """Find and sanitize all test vector JSON files in a workspace directory."""
        dynamic_paths = cls.discover_dynamic_paths(project_dir)
        if extra_paths:
            dynamic_paths = sorted(
                set(dynamic_paths + extra_paths), key=len, reverse=True
            )

        vector_dirs = [
            project_dir / "test_vectors",
            project_dir / "tests" / "test_vectors",
        ]

        sanitized_count = 0
        seen_files: set[Path] = set()

        for v_dir in vector_dirs:
            if not v_dir.exists() or not v_dir.is_dir():
                continue
            for vec_file in v_dir.rglob("*.json"):
                resolved_vec = vec_file.resolve()
                if resolved_vec in seen_files:
                    continue
                seen_files.add(resolved_vec)
                if cls.sanitize_vector_file(
                    vec_file,
                    dynamic_paths,
                    enable_domain_tokens=enable_domain_tokens,
                ):
                    sanitized_count += 1

        return sanitized_count
