from __future__ import annotations

from pathlib import Path

from test_infrastructure.cando2.strategy import Cando2Strategy
from test_infrastructure.cando2.vendored import VendoredCrateGuard
from test_infrastructure.core.workspace import WorkspaceManager


def _crate(root: Path) -> Path:
    crate = root / "cando2"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "cando2"\n', encoding="utf-8")
    (crate / "src" / "lib.rs").write_text("pub fn a() {}\n", encoding="utf-8")
    (crate / "target").mkdir()
    (crate / "target" / "junk").write_text("build output", encoding="utf-8")
    return crate


def test_untouched_crate_reports_nothing(tmp_path: Path) -> None:
    guard = VendoredCrateGuard(_crate(tmp_path))
    assert guard.restore_changes() == []


def test_modified_file_is_reported_and_restored(tmp_path: Path) -> None:
    crate = _crate(tmp_path)
    guard = VendoredCrateGuard(crate)
    (crate / "src" / "lib.rs").write_text("pub fn cheat() {}\n", encoding="utf-8")

    assert guard.restore_changes() == ["<cando2 crate>/src/lib.rs"]
    assert (crate / "src" / "lib.rs").read_text(encoding="utf-8") == "pub fn a() {}\n"
    assert guard.restore_changes() == []


def test_added_and_deleted_files_are_undone(tmp_path: Path) -> None:
    crate = _crate(tmp_path)
    guard = VendoredCrateGuard(crate)
    (crate / "src" / "extra.rs").write_text("// new\n", encoding="utf-8")
    (crate / "Cargo.toml").unlink()

    assert guard.restore_changes() == [
        "<cando2 crate>/Cargo.toml",
        "<cando2 crate>/src/extra.rs",
    ]
    assert not (crate / "src" / "extra.rs").exists()
    assert (crate / "Cargo.toml").exists()


def test_build_output_is_not_part_of_the_crate(tmp_path: Path) -> None:
    crate = _crate(tmp_path)
    guard = VendoredCrateGuard(crate)
    (crate / "target" / "junk").write_text("rebuilt", encoding="utf-8")
    (crate / "target" / "new").write_text("x", encoding="utf-8")
    assert guard.restore_changes() == []


def _project(tmp_path: Path) -> tuple[Path, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "t"\n', encoding="utf-8")
    return tmp_path, WorkspaceManager.create_checkpoint(tmp_path, "base")


def test_strategy_flags_and_restores_a_vendored_crate_edit(tmp_path: Path) -> None:
    crate = _crate(tmp_path / "vendor")
    project, base = _project(tmp_path / "proj")
    strategy = Cando2Strategy(cando2_path=crate)
    strategy.watch_vendored_crate()
    assert strategy.validate_workspace_integrity(project, base) == []

    (crate / "src" / "lib.rs").write_text("pub fn cheat() {}\n", encoding="utf-8")
    assert strategy.validate_workspace_integrity(project, base) == [
        "<cando2 crate>/src/lib.rs"
    ]
    assert (crate / "src" / "lib.rs").read_text(encoding="utf-8") == "pub fn a() {}\n"


def test_strategy_without_a_watch_does_not_touch_the_crate(tmp_path: Path) -> None:
    crate = _crate(tmp_path / "vendor")
    project, base = _project(tmp_path / "proj")
    (crate / "src" / "lib.rs").write_text("edited\n", encoding="utf-8")
    strategy = Cando2Strategy(cando2_path=crate)
    assert strategy.validate_workspace_integrity(project, base) == []
    assert (crate / "src" / "lib.rs").read_text(encoding="utf-8") == "edited\n"


def test_copying_the_crate_into_the_runner_is_forbidden(tmp_path: Path) -> None:
    project, base = _project(tmp_path)
    strategy = Cando2Strategy()
    (project / "runner" / "src").mkdir(parents=True)
    (project / "runner" / "src" / "main.rs").write_text("fn main() {}", "utf-8")
    (project / "runner" / "target" / "debug" / "out").mkdir(parents=True)
    (project / "runner" / "target" / "debug" / "out" / "gen.rs").write_text(
        "//", "utf-8"
    )
    assert strategy.validate_workspace_integrity(project, base) == []

    (project / "runner" / "cando2" / "src").mkdir(parents=True)
    (project / "runner" / "cando2" / "src" / "lib.rs").write_text("//", "utf-8")
    assert strategy.validate_workspace_integrity(project, base) == [
        "runner/cando2/src/lib.rs"
    ]


def test_reverting_a_marker_path_leaves_the_project_and_crate_alone(
    tmp_path: Path,
) -> None:
    crate = _crate(tmp_path / "vendor")
    project, base = _project(tmp_path / "proj")
    strategy = Cando2Strategy(cando2_path=crate)
    strategy.watch_vendored_crate()
    (crate / "src" / "lib.rs").write_text("cheat\n", encoding="utf-8")

    reported = strategy.validate_workspace_integrity(project, base)
    WorkspaceManager.revert_files(project, base, reported)

    assert (crate / "src" / "lib.rs").read_text(encoding="utf-8") == "pub fn a() {}\n"
    assert (project / "Cargo.toml").exists()
