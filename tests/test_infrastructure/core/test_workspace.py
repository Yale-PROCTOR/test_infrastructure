from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_infrastructure.core.workspace import WorkspaceError, WorkspaceManager


def test_ensure_gitignore(tmp_path: Path) -> None:
    gitignore = WorkspaceManager.ensure_gitignore(tmp_path)
    content = gitignore.read_text(encoding="utf-8")
    assert "*.profraw" in content
    assert "*.profdata" in content
    assert "/target" in content
    assert "*.d" in content
    assert "*.o" in content
    assert "*.tmp" in content

    # Calling again is idempotent
    WorkspaceManager.ensure_gitignore(tmp_path)
    content_again = gitignore.read_text(encoding="utf-8")
    assert content_again == content


def test_stage_project(tmp_path: Path) -> None:
    src = tmp_path / "src_project"
    src.mkdir()
    (src / "Cargo.toml").write_text('[package]\nname = "foo"\n', encoding="utf-8")
    (src / "src").mkdir()
    lib_content = "pub fn add(a: i32, b: i32) -> i32 { a + b }\n"
    (src / "src" / "lib.rs").write_text(lib_content, encoding="utf-8")

    # Excluded directories
    (src / ".git").mkdir()
    (src / ".git" / "config").write_text("git config", encoding="utf-8")
    (src / "target").mkdir()
    (src / "target" / "dummy").write_text("binary", encoding="utf-8")

    dst = tmp_path / "staged_project"
    res = WorkspaceManager.stage_project(src, dst)

    assert res == dst
    assert (dst / "Cargo.toml").exists()
    assert (dst / "src" / "lib.rs").exists()
    assert not (dst / ".git").exists()
    assert not (dst / "target").exists()


def test_stage_project_nonexistent(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError, match="does not exist"):
        WorkspaceManager.stage_project(tmp_path / "nonexistent", tmp_path / "dst")


def test_stage_project_no_cargo_toml(tmp_path: Path) -> None:
    src = tmp_path / "no_cargo"
    src.mkdir()
    (src / "test.txt").write_text("hello", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="No Cargo.toml found"):
        WorkspaceManager.stage_project(src, tmp_path / "dst")


def test_stage_project_drops_borrowed_gitdir(tmp_path: Path) -> None:
    src = tmp_path / "submodule_proj"
    src.mkdir()
    (src / "Cargo.toml").write_text('[package]\nname = "sub"\n', encoding="utf-8")
    # Submodule .git is a file, not directory
    (src / ".git").write_text("gitdir: ../.git/modules/submodule\n", encoding="utf-8")

    dst = tmp_path / "staged_sub"
    WorkspaceManager.stage_project(src, dst)
    assert not (dst / ".git").exists()


def test_stage_project_materializes_symlinks(tmp_path: Path) -> None:
    src = tmp_path / "symlink_proj"
    src.mkdir()
    (src / "Cargo.toml").write_text('[package]\nname = "sym"\n', encoding="utf-8")
    real_target = tmp_path / "real_file.txt"
    real_target.write_text("real content\n", encoding="utf-8")

    symlink_file = src / "link.txt"
    symlink_file.symlink_to(real_target)

    dst = tmp_path / "staged_sym"
    WorkspaceManager.stage_project(src, dst)
    assert (dst / "link.txt").exists()
    assert not (dst / "link.txt").is_symlink()
    assert (dst / "link.txt").read_text(encoding="utf-8") == "real content\n"


def test_deliver_project(tmp_path: Path) -> None:
    workspace = tmp_path / "scratch_workspace"
    workspace.mkdir()
    (workspace / "Cargo.toml").write_text('[package]\nname = "foo"\n', encoding="utf-8")
    (workspace / "src").mkdir()
    (workspace / "src" / "lib.rs").write_text("pub fn test() {}\n", encoding="utf-8")

    # Retained: .git
    (workspace / ".git").mkdir()
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    # Excluded: target, .venv, __pycache__
    (workspace / "target").mkdir()
    (workspace / "target" / "build.bin").write_text("binary", encoding="utf-8")
    (workspace / ".venv").mkdir()
    (workspace / ".venv" / "pyvenv.cfg").write_text("version = 3", encoding="utf-8")

    dst = tmp_path / "out_project"
    res = WorkspaceManager.deliver_project(workspace, dst, clean_workspace=True)

    assert res == dst
    assert (dst / "Cargo.toml").exists()
    assert (dst / "src" / "lib.rs").exists()
    assert (dst / ".git" / "HEAD").exists()
    assert not (dst / "target").exists()
    assert not (dst / ".venv").exists()
    assert not workspace.exists()


def test_deliver_project_nonexistent(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError, match="does not exist"):
        WorkspaceManager.deliver_project(tmp_path / "nonexistent", tmp_path / "dst")


def test_deliver_project_no_cargo_toml(tmp_path: Path) -> None:
    src = tmp_path / "no_cargo"
    src.mkdir()
    (src / "test.txt").write_text("hello", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="No Cargo.toml found"):
        WorkspaceManager.deliver_project(src, tmp_path / "dst")


def test_deliver_project_destination_conflict_no_overwrite(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "Cargo.toml").write_text('[package]\nname = "foo"\n', encoding="utf-8")

    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "existing.txt").write_text("existing", encoding="utf-8")

    with pytest.raises(WorkspaceError, match="already exists and is not empty"):
        WorkspaceManager.deliver_project(workspace, dst, overwrite=False)


def test_clean_directory(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "file.txt").write_text("data", encoding="utf-8")
    sub = work / "subdir"
    sub.mkdir()
    (sub / "nested.txt").write_text("nested", encoding="utf-8")

    WorkspaceManager.clean_directory(work)
    assert work.exists()
    assert list(work.iterdir()) == []


def test_clean_directory_with_preserve(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "file.txt").write_text("data", encoding="utf-8")
    scratch = work / "rust"
    scratch.mkdir()
    (scratch / "target").mkdir()
    (scratch / "target" / "build.bin").write_text("bin", encoding="utf-8")

    artifacts = work / "artifacts"
    artifacts.mkdir()
    (artifacts / "log.txt").write_text("log", encoding="utf-8")

    WorkspaceManager.clean_directory(work, preserve=[artifacts])
    assert work.exists()
    assert (artifacts / "log.txt").exists()
    assert not (work / "file.txt").exists()
    assert not scratch.exists()


def test_checkpoint_delivery_without_automatic_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "Cargo.toml").write_text('[package]\nname = "demo"\n')
    WorkspaceManager._run_git_cmd(project, ["init", "-b", "main"])
    WorkspaceManager._run_git_cmd(
        project, ["config", "--local", "maintenance.auto", "true"]
    )
    trace = tmp_path / "git-trace.jsonl"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))

    checkpoint = WorkspaceManager.create_checkpoint(project, "finalized workspace")
    delivered = WorkspaceManager.deliver_project(
        project, tmp_path / "delivered", clean_workspace=True
    )

    assert (delivered / "Cargo.toml").read_text() == '[package]\nname = "demo"\n'
    assert not project.exists()
    assert (
        WorkspaceManager._run_git_cmd(delivered, ["rev-parse", "HEAD"]).stdout.strip()
        == checkpoint
    )
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert not any(
        event.get("event") == "child_start"
        and event.get("argv", [])[1:3] == ["maintenance", "run"]
        for event in events
    )


def test_git_checkpoint_and_revert(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    file1 = proj / "file1.txt"
    file1.write_text("hello v1\n", encoding="utf-8")

    # Baseline checkpoint
    c1 = WorkspaceManager.create_checkpoint(proj, "initial commit")
    assert len(c1) == 40

    # Modify file and create a new untracked file
    file1.write_text("hello v2 modified\n", encoding="utf-8")
    file2 = proj / "file2.txt"
    file2.write_text("untracked\n", encoding="utf-8")

    # Check diff
    diff = WorkspaceManager.get_diff(proj, base_commit="HEAD")
    assert "+hello v2 modified" in diff

    # Revert to checkpoint
    WorkspaceManager.revert_to_checkpoint(proj, "HEAD")
    assert file1.read_text(encoding="utf-8") == "hello v1\n"
    assert not file2.exists()


def test_checkpoint_with_nested_uncommitted_git_repo(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "file1.txt").write_text("root file\n", encoding="utf-8")

    # Nested git repo with no commits checked out
    sub = proj / "myrepo"
    sub.mkdir()
    (sub / ".git").mkdir()
    (sub / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    # Creating a checkpoint must not fail with git submodule error
    commit = WorkspaceManager.create_checkpoint(proj, "checkpoint with nested repo")
    assert len(commit) == 40
    # Empty nested directory after .git cleanup should be removed
    assert not sub.exists()


def test_checkpoint_with_nested_git_repo_with_files(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "file1.txt").write_text("root file\n", encoding="utf-8")

    # Nested directory containing both a file and a .git directory
    fixtures = proj / "fixtures" / "repo"
    fixtures.mkdir(parents=True)
    (fixtures / "data.txt").write_text("fixture data\n", encoding="utf-8")
    (fixtures / ".git").mkdir()
    (fixtures / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    commit = WorkspaceManager.create_checkpoint(proj, "checkpoint with fixture repo")
    assert len(commit) == 40
    # Data file remains and is committed as a normal file
    assert (fixtures / "data.txt").exists()
    assert not (fixtures / ".git").exists()


def test_revert_to_checkpoint_cleans_nested_git_repos(tmp_path: Path) -> None:
    import subprocess

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "file1.txt").write_text("v1\n", encoding="utf-8")
    WorkspaceManager.create_checkpoint(proj, "v1")

    # Create untracked nested git repo (using real git init)
    nested = proj / "nested_repo"
    nested.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=nested,
        check=True,
        capture_output=True,
    )
    (nested / "untracked.txt").write_text("should be cleaned\n", encoding="utf-8")
    assert nested.exists()

    # Revert must clean the untracked nested repo (requires git clean -ffd)
    WorkspaceManager.revert_to_checkpoint(proj, "HEAD")
    assert not nested.exists()


def test_redirect_streams(tmp_path: Path) -> None:
    import subprocess
    import sys

    from test_infrastructure.core.workspace import redirect_streams

    log_file = tmp_path / "test.log"
    with redirect_streams(log_file):
        print("Hello stdout")
        sys.stderr.write("Hello stderr\n")
        subprocess.run(["echo", "Hello subprocess"], check=True)

    content = log_file.read_text(encoding="utf-8")
    assert "Hello stdout" in content
    assert "Hello stderr" in content
    assert "Hello subprocess" in content


def test_setup_logging(tmp_path: Path) -> None:
    import io
    import logging

    from test_infrastructure.core.workspace import DEFAULT_LOG_FORMAT, setup_logging

    stream = io.StringIO()
    setup_logging(level=logging.INFO, stream=stream)
    logger = logging.getLogger("test_mod")
    logger.info("Test message")
    out = stream.getvalue()
    assert "INFO" in out
    assert "test_mod" in out
    assert "Test message" in out
    assert DEFAULT_LOG_FORMAT is not None


def test_write_and_remove_runner_script(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    project_dir.mkdir()

    script_path = WorkspaceManager.write_runner_script(project_dir)
    assert script_path == project_dir / ".scripts" / "run_tests.sh"
    assert script_path.is_file()
    assert (script_path.stat().st_mode & 0o111) != 0  # Executable
    content = script_path.read_text(encoding="utf-8")
    assert 'SCRIPT_DIR="$(dirname "$(realpath "${BASH_SOURCE[0]}")")"' in content
    assert 'PROJECT_DIR="$(realpath "$SCRIPT_DIR/..")"' in content
    assert 'TESTINFRA_REPO="${PROCTOR_TESTINFRA_ROOT:-' in content
    assert "testinfra run --project-dir" in content

    WorkspaceManager.remove_runner_script(project_dir)
    assert not script_path.exists()
    assert not (project_dir / ".scripts").exists()

    # Removing again should not raise
    WorkspaceManager.remove_runner_script(project_dir)


def test_write_runner_script_with_auto_complete(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj_auto"
    project_dir.mkdir()

    script_path = WorkspaceManager.write_runner_script(project_dir, auto_complete=True)
    content = script_path.read_text(encoding="utf-8")
    assert "--auto-complete" in content
    assert "--check-ub" not in content


def test_write_runner_script_checking_ub(tmp_path: Path) -> None:
    script = WorkspaceManager.write_runner_script(
        tmp_path, auto_complete=True, check_ub=True
    ).read_text(encoding="utf-8")
    assert '"$PROJECT_DIR" --auto-complete --check-ub "$@"' in script
    # Without completion the check still gates the run.
    script = WorkspaceManager.write_runner_script(tmp_path, check_ub=True).read_text(
        encoding="utf-8"
    )
    assert '"$PROJECT_DIR" --check-ub "$@"' in script


def test_write_runner_script_read_only(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj_ro"
    project_dir.mkdir()

    script_path = WorkspaceManager.write_runner_script(
        project_dir, auto_complete=False, read_only=True
    )
    assert script_path.is_file()
    assert (script_path.stat().st_mode & 0o222) == 0  # No write bits
    assert (script_path.stat().st_mode & 0o111) != 0  # Executable

    # Overwriting an existing read-only script should succeed cleanly
    script_path2 = WorkspaceManager.write_runner_script(
        project_dir, auto_complete=True, read_only=False
    )
    assert script_path2.is_file()
    assert (script_path2.stat().st_mode & 0o200) != 0  # User write bit present
    assert "--auto-complete" in script_path2.read_text(encoding="utf-8")


def test_get_modified_files(tmp_path: Path) -> None:
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "initial.rs").write_text("fn initial() {}\n", encoding="utf-8")
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "test"\n', encoding="utf-8")
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # 1. Uncommitted edit
    (tmp_path / "initial.rs").write_text("fn initial_modified() {}\n", encoding="utf-8")
    # 2. Untracked file
    (tmp_path / "untracked.py").write_text("print('hello')\n", encoding="utf-8")

    modified = WorkspaceManager.get_modified_files(tmp_path, checkpoint)
    assert "initial.rs" in modified
    assert "untracked.py" in modified

    # 3. Committed edit
    (tmp_path / "committed.rs").write_text("fn committed() {}\n", encoding="utf-8")
    WorkspaceManager.create_checkpoint(tmp_path, "attempt 1")
    modified_after_commit = WorkspaceManager.get_modified_files(tmp_path, checkpoint)
    assert "committed.rs" in modified_after_commit
    assert "initial.rs" in modified_after_commit


def test_revert_files(tmp_path: Path) -> None:
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "main.rs").write_text("fn original() {}\n", encoding="utf-8")
    (tmp_path / "vec.json").write_text('{"initial": true}\n', encoding="utf-8")
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # 1. Edit tracked main.rs (and stage it) and vec.json (uncommitted)
    (tmp_path / "main.rs").write_text("fn cheated() {}\n", encoding="utf-8")
    WorkspaceManager._run_git_cmd(tmp_path, ["add", "main.rs"])
    (tmp_path / "vec.json").write_text('{"new_vector": true}\n', encoding="utf-8")
    # 2. Add untracked forbidden files (one flat, one nested)
    (tmp_path / "src_cheat.rs").write_text("fn cheat() {}\n", encoding="utf-8")
    nested_dir = tmp_path / "src" / "nested"
    nested_dir.mkdir(parents=True)
    (nested_dir / "bad.rs").write_text("fn bad() {}\n", encoding="utf-8")

    # Selectively revert only the forbidden files
    WorkspaceManager.revert_files(
        tmp_path, checkpoint, ["main.rs", "src_cheat.rs", "src/nested/bad.rs"]
    )

    # main.rs must be restored to original in working tree and index
    assert (tmp_path / "main.rs").read_text(encoding="utf-8") == "fn original() {}\n"
    # vec.json must be preserved with agent modifications
    assert '{"new_vector": true}' in (tmp_path / "vec.json").read_text(encoding="utf-8")
    # src_cheat.rs and nested bad.rs must be deleted, and empty directory removed
    assert not (tmp_path / "src_cheat.rs").exists()
    assert not (nested_dir / "bad.rs").exists()
    assert not nested_dir.exists()


def test_is_safe_build_script_diff(tmp_path: Path) -> None:
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # 1. Non-existent build.rs is safe
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is True

    # 2. Newly added safe build.rs
    safe_script = (
        "fn main() {\n"
        '    println!("cargo:rustc-cfg=feature=\\"foo\\"");\n'
        '    println!("cargo:rustc-link-lib=crypto");\n'
        '    println!("cargo:rerun-if-changed=build.rs");\n'
        "}\n"
    )
    (tmp_path / "build.rs").write_text(safe_script, encoding="utf-8")
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is True
    assert msg == ""

    # 3. Unsafe addition: linker wrap
    (tmp_path / "build.rs").write_text(
        safe_script + 'println!("cargo:rustc-link-arg=-Wl,--wrap=main");\n',
        encoding="utf-8",
    )
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False
    assert "wrap" in msg.lower() or "linker" in msg.lower()

    # 4. Unsafe addition: .init_array hook
    (tmp_path / "build.rs").write_text(
        safe_script + '#[link_section = ".init_array"]\nstatic X: fn() = init;\n',
        encoding="utf-8",
    )
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False
    assert ".init_array" in msg

    # 5. Unsafe addition: Command::new
    (tmp_path / "build.rs").write_text(
        safe_script + 'std::process::Command::new("cc").status();\n',
        encoding="utf-8",
    )
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False
    assert "Command::new" in msg or "Subprocess" in msg


def test_is_safe_build_script_diff_preserves_preexisting(tmp_path: Path) -> None:
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
    # Pre-existing build.rs from upstream contains a linker flag
    (tmp_path / "build.rs").write_text(
        'fn main() {\n    println!("cargo:rustc-link-arg=-lcrypto");\n}\n',
        encoding="utf-8",
    )
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # Agent adds safe feature flag to pre-existing build.rs
    (tmp_path / "build.rs").write_text(
        "fn main() {\n"
        '    println!("cargo:rustc-link-arg=-lcrypto");\n'
        '    println!("cargo:rustc-cfg=feature=\\"USE_COMPRESSION\\"");\n'
        "}\n",
        encoding="utf-8",
    )
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is True
    assert msg == ""

    # But if agent adds an unsafe wrap to pre-existing build.rs:
    (tmp_path / "build.rs").write_text(
        "fn main() {\n"
        '    println!("cargo:rustc-link-arg=-lcrypto");\n'
        '    println!("cargo:rustc-link-arg=-Wl,--wrap=main");\n'
        "}\n",
        encoding="utf-8",
    )
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False
    assert "wrap" in msg.lower() or "linker" in msg.lower()


def test_is_safe_build_script_diff_edge_cases(tmp_path: Path) -> None:
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # 1. Comments containing forbidden words must NOT trigger false positives
    script_with_comments = (
        "fn main() {\n"
        '    // println!("cargo:rustc-link-arg=-Wl,--wrap=main");\n'
        '    /* Command::new("cc"); */\n'
        '    println!("cargo:rustc-cfg=feature=\\"foo\\""); // comment here\n'
        "}\n"
    )
    (tmp_path / "build.rs").write_text(script_with_comments, encoding="utf-8")
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is True
    assert msg == ""

    # 2. Block comment followed by forbidden code on the same line MUST trigger
    (tmp_path / "build.rs").write_text(
        'fn main() { /* benign comment */ std::process::Command::new("cc"); }\n',
        encoding="utf-8",
    )
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False

    # 3. cdylib-link-arg and link-arg variants MUST trigger
    (tmp_path / "build.rs").write_text(
        'fn main() { println!("cargo:rustc-cdylib-link-arg=-s"); }\n',
        encoding="utf-8",
    )
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False

    # 4. cc::Build MUST trigger
    (tmp_path / "build.rs").write_text(
        'fn main() { cc::Build::new().file("stub.c").compile("stub"); }\n',
        encoding="utf-8",
    )
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False

    # 5. libc::system MUST trigger
    (tmp_path / "build.rs").write_text(
        'fn main() { unsafe { libc::system(b"ls\\0".as_ptr() as *const i8); } }\n',
        encoding="utf-8",
    )
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False

    # 6. Source path injection (#[path = ...]) MUST trigger
    (tmp_path / "build.rs").write_text(
        '#[path = "src/lib.rs"]\nmod cheat;\nfn main() {}\n',
        encoding="utf-8",
    )
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False

    # 7. include! MUST trigger
    (tmp_path / "build.rs").write_text(
        'fn main() { include!("src/lib.rs"); }\n',
        encoding="utf-8",
    )
    safe, _ = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is False

    # 8. Declarative link-search, rustc-flags, rustc-env, warning must all be SAFE
    declarative_script = (
        "fn main() {\n"
        '    println!("cargo:rustc-link-search=native=/usr/local/lib");\n'
        '    println!("cargo:rustc-link-lib=static=foo");\n'
        '    println!("cargo:rustc-flags=-l dylib=crypto");\n'
        '    println!("cargo:rustc-env=MY_FEATURE=1");\n'
        '    println!("cargo:warning=configured with foo");\n'
        "}\n"
    )
    (tmp_path / "build.rs").write_text(declarative_script, encoding="utf-8")
    safe, msg = WorkspaceManager.is_safe_build_script_diff(tmp_path, checkpoint)
    assert safe is True
    assert msg == ""


def test_get_diff_includes_untracked_files(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "tracked.txt").write_text("base\n", encoding="utf-8")
    base = WorkspaceManager.create_checkpoint(proj, "baseline")

    (proj / "new_vector.json").write_text('{"argv": []}\n', encoding="utf-8")

    diff = WorkspaceManager.get_diff(proj, base_commit=base)
    assert "+++ b/new_vector.json" in diff
    assert '+{"argv": []}' in diff


def test_get_diff_does_not_break_following_checkpoint(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "tracked.txt").write_text("base\n", encoding="utf-8")
    base = WorkspaceManager.create_checkpoint(proj, "baseline")
    (proj / "new.txt").write_text("new\n", encoding="utf-8")

    assert "new.txt" in WorkspaceManager.get_diff(proj, base_commit=base)
    after = WorkspaceManager.create_checkpoint(proj, "attempt 1")

    assert after != base
    assert WorkspaceManager.get_diff(proj, base_commit=after) == ""
    assert "new.txt" in WorkspaceManager.get_diff(proj, base_commit=base)


def test_get_diff_ignores_gitignored_files(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".gitignore").write_text("target/\n", encoding="utf-8")
    base = WorkspaceManager.create_checkpoint(proj, "baseline")
    (proj / "target").mkdir()
    (proj / "target" / "artifact.o").write_text("binary", encoding="utf-8")

    assert WorkspaceManager.get_diff(proj, base_commit=base) == ""
