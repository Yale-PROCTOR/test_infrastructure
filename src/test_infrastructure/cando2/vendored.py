from __future__ import annotations

from pathlib import Path

_IGNORED_DIRS = frozenset({"target", ".git"})
_MARKER = "<cando2 crate>"


class VendoredCrateGuard:
    """Detects and undoes edits to the cando2 crate shared by every runner.

    The crate lives outside the staged workspace (the runner depends on it by
    absolute path), so the workspace's git-based integrity check cannot see it.
    The source is a few hundred KB, so the snapshot is kept in memory.
    """

    def __init__(self, crate_dir: Path) -> None:
        self._root = crate_dir.resolve()
        self._snapshot = self._read()

    def _read(self) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        for path in sorted(self._root.rglob("*")):
            rel = path.relative_to(self._root)
            if not path.is_file() or _IGNORED_DIRS.intersection(rel.parts):
                continue
            files[rel.as_posix()] = path.read_bytes()
        return files

    def restore_changes(self) -> list[str]:
        """Undo changes since the snapshot; return what changed as marker paths."""
        current = self._read()
        changed = sorted(
            name
            for name in current.keys() | self._snapshot.keys()
            if current.get(name) != self._snapshot.get(name)
        )
        for name in changed:
            target = self._root / name
            if name in self._snapshot:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self._snapshot[name])
            else:
                target.unlink(missing_ok=True)
        return [f"{_MARKER}/{name}" for name in changed]
