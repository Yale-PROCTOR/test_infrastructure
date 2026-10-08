from __future__ import annotations

import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class VectorSanitizer:
    """Strategy-agnostic sanitizer that converts hardcoded workspace paths

    in test vector outputs into deterministic, relocatable regex patterns.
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

    @classmethod
    def sanitize_output_pattern(
        cls,
        pattern: str,
        dynamic_paths: list[str],
    ) -> tuple[str, bool]:
        """Convert a pattern containing dynamic paths into an anchored regex.

        Returns (new_pattern, was_modified).
        """
        if not pattern or not dynamic_paths:
            return pattern, False

        # Match any dynamic root ensuring a path boundary (/ or end/delimiter),
        # followed by non-whitespace/non-delimiter characters.
        # Stop at quotes, brackets, parens, commas, colons, or semicolons.
        escaped_roots = [re.escape(p) for p in dynamic_paths]
        path_pattern = (
            rf"(?:{'|'.join(escaped_roots)})"
            r"(?:(?=[/\\\\\s\"\'\`;<>(),\[\]:]|$)[^\s\"\'\`;<>(),\[\]:]*)"
        )

        matches = list(re.finditer(path_pattern, pattern))
        if not matches:
            return pattern, False

        # Build anchored regex: (?s)^...$
        # Escape literal chunks between path occurrences, replace paths with
        # appropriate wildcards (quote-bounded if enclosed in quotes, \S+ otherwise).
        parts: list[str] = ["(?s)^"]
        last_idx = 0
        for match in matches:
            literal_chunk = pattern[last_idx : match.start()]
            parts.append(cls.escape_regex_literal(literal_chunk))

            preceding = pattern[match.start() - 1] if match.start() > 0 else ""
            succeeding = pattern[match.end()] if match.end() < len(pattern) else ""

            if preceding == '"' and succeeding == '"':
                wildcard = r'[^"\r\n]+'
            elif preceding == "'" and succeeding == "'":
                wildcard = r"[^'\r\n]+"
            elif preceding == "`" and succeeding == "`":
                wildcard = r"[^`\r\n]+"
            else:
                wildcard = r"\S+"

            parts.append(wildcard)
            last_idx = match.end()

        trailing_chunk = pattern[last_idx:]
        parts.append(cls.escape_regex_literal(trailing_chunk))
        parts.append("$")

        return "".join(parts), True

    @classmethod
    def sanitize_vector_data(
        cls,
        data: dict[str, Any],
        dynamic_paths: list[str],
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
                    new_pat, changed = cls.sanitize_output_pattern(pat, dynamic_paths)
                    if changed:
                        val["pattern"] = new_pat
                        val["is_regex"] = True
                        modified = True
            elif isinstance(val, str):
                new_pat, changed = cls.sanitize_output_pattern(val, dynamic_paths)
                if changed:
                    data[channel] = {"pattern": new_pat, "is_regex": True}
                    modified = True

        return modified

    @classmethod
    def sanitize_vector_file(
        cls,
        vector_path: Path,
        dynamic_paths: list[str],
    ) -> bool:
        """Sanitizes a single test vector JSON file on disk."""
        if not vector_path.is_file() or vector_path.suffix.lower() != ".json":
            return False

        try:
            content = vector_path.read_text(encoding="utf-8")
            data = json.loads(content)
            if not isinstance(data, dict):
                return False

            if cls.sanitize_vector_data(data, dynamic_paths):
                vector_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                logger.info(
                    "Sanitized dynamic paths in test vector %s to regex", vector_path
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
                if cls.sanitize_vector_file(vec_file, dynamic_paths):
                    sanitized_count += 1

        return sanitized_count
