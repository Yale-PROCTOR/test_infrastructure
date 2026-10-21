from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_infrastructure.core.sanitizer import VectorSanitizer


def test_discover_dynamic_paths(tmp_path: Path) -> None:
    proj_dir = tmp_path / "my_project"
    proj_dir.mkdir()
    target_dir = proj_dir / "target"
    target_dir.mkdir()

    paths = VectorSanitizer.discover_dynamic_paths(proj_dir)
    assert str(proj_dir.resolve()) in paths
    assert str(target_dir.resolve()) in paths
    # Verify sorted descending by length
    for i in range(len(paths) - 1):
        assert len(paths[i]) >= len(paths[i + 1])


def test_sanitize_output_pattern_no_match() -> None:
    pattern = "Hello world!\nAll tests passed.\n"
    dynamic_paths = ["/home/user/project", "/tmp/build"]
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert not changed
    assert new_pat == pattern


def test_sanitize_output_pattern_single_path() -> None:
    pattern = "Working directory: /home/user/project\n"
    dynamic_paths = ["/home/user/project"]
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Working directory: \\S+\n$"


def test_sanitize_output_pattern_with_subpath() -> None:
    pattern = "Usage: /home/user/project/target/release/driver [options]\n"
    dynamic_paths = ["/home/user/project"]
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    # Path with subpath is consumed into single \S+
    assert new_pat == "(?s)^Usage: \\S+ \\[options\\]\n$"


def test_sanitize_output_pattern_multiple_occurrences() -> None:
    pattern = "From /home/user/project to /home/user/project/out\n"
    dynamic_paths = ["/home/user/project"]
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^From \\S+ to \\S+\n$"


def test_sanitize_vector_data_preserves_existing_regex() -> None:
    data = {
        "stdout": {
            "pattern": "^Usage: .*$",
            "is_regex": True,
        },
        "stderr": {
            "pattern": "/home/user/project error occurred",
            "is_regex": False,
        },
    }
    dynamic_paths = ["/home/user/project"]
    changed = VectorSanitizer.sanitize_vector_data(data, dynamic_paths)
    assert changed
    # stdout untouched
    assert data["stdout"]["pattern"] == "^Usage: .*$"
    assert data["stdout"]["is_regex"] is True
    # stderr sanitized
    assert data["stderr"]["pattern"] == "(?s)^\\S+ error occurred$"
    assert data["stderr"]["is_regex"] is True


def test_sanitize_vector_data_raw_string_channel() -> None:
    data = {
        "stdout": "Loaded /home/user/project/file.txt",
    }
    dynamic_paths = ["/home/user/project"]
    changed = VectorSanitizer.sanitize_vector_data(data, dynamic_paths)
    assert changed
    assert data["stdout"] == {
        "pattern": "(?s)^Loaded \\S+$",
        "is_regex": True,
    }


def test_sanitize_workspace(tmp_path: Path) -> None:
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    vec_dir = proj_dir / "test_vectors"
    vec_dir.mkdir()

    v1 = vec_dir / "1.json"
    v1.write_text(
        json.dumps(
            {
                "argv": ["--help"],
                "stdout": {"pattern": f"Usage: {proj_dir}/bin [flags]"},
                "stderr": {"pattern": ""},
            }
        ),
        encoding="utf-8",
    )

    v2 = vec_dir / "2.json"
    v2.write_text(
        json.dumps(
            {
                "argv": [],
                "stdout": {"pattern": "Clean output\n"},
            }
        ),
        encoding="utf-8",
    )

    count = VectorSanitizer.sanitize_workspace(proj_dir)
    assert count == 1

    # Verify v1 was modified
    v1_data = json.loads(v1.read_text(encoding="utf-8"))
    assert v1_data["stdout"]["is_regex"] is True
    assert r"\S+" in v1_data["stdout"]["pattern"]

    # Verify v2 was not modified
    v2_data = json.loads(v2.read_text(encoding="utf-8"))
    assert v2_data["stdout"]["pattern"] == "Clean output\n"
    assert "is_regex" not in v2_data["stdout"]


def test_sanitize_output_pattern_partial_name_boundary() -> None:
    dynamic_paths = ["/app"]

    # False positive: /apple is not inside /app
    pat_false = "Using /apple fruit\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pat_false, dynamic_paths)
    assert not changed
    assert new_pat == pat_false

    # True positive: /app/sub is inside /app
    pat_true = "Using /app/sub directory\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pat_true, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Using \\S+ directory\n$"


def test_sanitize_output_pattern_quoted_and_delimited() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = "Error in file '/home/user/project/src/main.rs': not found\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Error in file '[^'\\r\\n]+': not found\n$"


def test_sanitize_output_pattern_with_regex_metacharacters() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = "[INFO] (code *.*) processed /home/user/project/file.rs [100%]\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    # Verify metacharacters [, ], (, ), *, . are escaped
    assert r"\[INFO\]" in new_pat
    assert r"\(code \*\.\*\)" in new_pat
    assert r"\[100%\]" in new_pat

    # Verify that regex compilation succeeds and matches relocated output
    import re

    compiled = re.compile(new_pat)
    relocated_output = "[INFO] (code *.*) processed /tmp/other/file.rs [100%]\n"
    assert compiled.match(relocated_output) is not None

    # Verify that a mismatch in fixed text fails
    bad_output = "[ERROR] (code *.*) processed /tmp/other/file.rs [100%]\n"
    assert compiled.match(bad_output) is None


def test_sanitize_output_pattern_multiline() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = (
        "Starting job...\n"
        "Loading /home/user/project/target/release/driver\n"
        "Job completed.\n"
    )
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Starting job\\.\\.\\.\nLoading \\S+\nJob completed\\.\n$"

    import re

    compiled = re.compile(new_pat)
    relocated = (
        "Starting job...\n"
        "Loading /opt/relocated/workspace/target/release/driver\n"
        "Job completed.\n"
    )
    assert compiled.match(relocated) is not None


def test_sanitize_output_pattern_empty() -> None:
    new_pat, changed = VectorSanitizer.sanitize_output_pattern("", ["/home/user"])
    assert not changed
    assert new_pat == ""

    new_pat, changed = VectorSanitizer.sanitize_output_pattern("text", [])
    assert not changed
    assert new_pat == "text"


def test_sanitize_vector_data_null_or_missing_channels() -> None:
    data = {
        "argv": ["--help"],
        "stdout": None,
        "stderr": {"pattern": ""},
        "rc": 0,
    }
    changed = VectorSanitizer.sanitize_vector_data(data, ["/home/user"])
    assert not changed


def test_sanitize_vector_file_corrupted(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("not a { json", encoding="utf-8")
    assert not VectorSanitizer.sanitize_vector_file(bad_file, ["/home/user"])


def test_sanitize_output_pattern_comma_separated_paths() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = "Files: /home/user/project/a, /home/user/project/b\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Files: \\S+, \\S+\n$"


def test_sanitize_output_pattern_compiler_colon_line_col() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = "error at /home/user/project/src/lib.rs:10:5: undefined variable\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^error at \\S+:10:5: undefined variable\n$"


def test_sanitize_output_pattern_json_payload() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = '{"status": "ok", "path": "/home/user/project/out.json"}\n'
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == '(?s)^\\{"status": "ok", "path": "[^"\\r\\n]+"\\}\n$'

    import re

    compiled = re.compile(new_pat)
    assert (
        compiled.match('{"status": "ok", "path": "/tmp/relocated/out.json"}\n')
        is not None
    )


def test_sanitize_output_pattern_url_scheme() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = "Report available at file:///home/user/project/docs/index.html\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Report available at file://\\S+\n$"


def test_sanitize_output_pattern_special_chars_in_directory() -> None:
    dynamic_paths = ["/home/user/c++_build.v2/[test]/project"]
    pattern = "Executable: /home/user/c++_build.v2/[test]/project/bin/app ready\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed
    assert new_pat == "(?s)^Executable: \\S+ ready\n$"


def test_sanitize_workspace_nested_hierarchical(tmp_path: Path) -> None:
    proj_dir = tmp_path / "my_proj"
    proj_dir.mkdir()
    vec_sub = proj_dir / "test_vectors" / "subgroup"
    vec_sub.mkdir(parents=True)

    vec_file = vec_sub / "nested.json"
    vec_file.write_text(
        json.dumps(
            {
                "argv": [],
                "stdout": {"pattern": f"Loaded {proj_dir}/config.yaml"},
            }
        ),
        encoding="utf-8",
    )

    count = VectorSanitizer.sanitize_workspace(proj_dir)
    assert count == 1
    data = json.loads(vec_file.read_text(encoding="utf-8"))
    assert data["stdout"]["is_regex"] is True
    assert r"\S+" in data["stdout"]["pattern"]


def test_discover_dynamic_paths_short_roots_filtered(tmp_path: Path) -> None:
    # Verify root / and short dummy paths are not in dynamic paths
    paths = VectorSanitizer.discover_dynamic_paths(tmp_path)
    for p in paths:
        assert len(p) > 3
        assert p not in ("/", "\\", ".")


def test_sanitize_output_pattern_quoted_path_with_spaces_in_relocation() -> None:
    dynamic_paths = ["/home/user/project"]
    pattern = 'Error: configuration file "/home/user/project/config.yaml" not found\n'
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern, dynamic_paths)
    assert changed

    import re

    compiled = re.compile(new_pat)
    # The relocated directory contains spaces inside quotes
    relocated_output = (
        'Error: configuration file "/opt/my workspace/project/config.yaml" not found\n'
    )
    assert compiled.match(relocated_output) is not None


@pytest.mark.parametrize(
    ("template", "is_quoted"),
    [
        ("Executable {} ready\n", False),
        ("Usage: {} [options]\n", False),
        ("At {}:42:10: error\n", False),
        ("Items: {0}/file1, {0}/file2\n", False),
        ("Config '{}' loaded\n", True),
        ('Loaded "{}" ok\n', True),
        ("Path `{}` valid\n", True),
        ('{{"file": "{}"}}\n', True),
    ],
)
@pytest.mark.parametrize(
    "dynamic_root",
    [
        "/home/user/project",
        "/opt/c++_build.v2/[test]/project",
        "C:/Users/user/project",
    ],
)
def test_systematic_relocation_matrix(
    template: str, is_quoted: bool, dynamic_root: str
) -> None:
    original = template.format(dynamic_root)
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(original, [dynamic_root])
    assert changed

    import re

    compiled = re.compile(new_pat)

    # Invariant 1: Standard relocation must match
    relocated_simple = template.format("/tmp/relocated_workspace")
    assert compiled.match(relocated_simple) is not None

    # Invariant 2: Relocation with spaces must match if quoted
    if is_quoted:
        relocated_spaces = template.format("/opt/my workspace/project")
        assert compiled.match(relocated_spaces) is not None

    # Invariant 3: Oracle strictness (corrupted non-path text must fail)
    corrupted = original.replace("a", "x").replace("e", "x")
    if corrupted != original:
        assert compiled.match(corrupted) is None


def test_sanitize_workspace_ignores_parent_vectors(tmp_path: Path) -> None:
    parent_vec = tmp_path / "test_vectors"
    parent_vec.mkdir()
    parent_file = parent_vec / "parent.json"
    parent_file.write_text(
        json.dumps(
            {
                "argv": [],
                "stdout": {"pattern": f"Loaded {tmp_path}/something"},
            }
        ),
        encoding="utf-8",
    )

    proj_dir = tmp_path / "subproject"
    proj_dir.mkdir()
    proj_vec = proj_dir / "test_vectors"
    proj_vec.mkdir()
    proj_file = proj_vec / "child.json"
    proj_file.write_text(
        json.dumps(
            {
                "argv": [],
                "stdout": {"pattern": f"Loaded {proj_dir}/something"},
            }
        ),
        encoding="utf-8",
    )

    count = VectorSanitizer.sanitize_workspace(proj_dir)
    assert count == 1

    # Child vector was sanitized
    child_data = json.loads(proj_file.read_text(encoding="utf-8"))
    assert child_data["stdout"]["is_regex"] is True

    # Parent vector was completely untouched
    parent_data = json.loads(parent_file.read_text(encoding="utf-8"))
    assert "is_regex" not in parent_data["stdout"]


def test_sanitize_output_pattern_git_commit_sha() -> None:
    # 40-char SHA-1 hash induction
    pattern = "commit ce013625030ba8dba906f756967f9e9ca394464a\nAuthor: test\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern)
    assert changed
    assert new_pat == "(?s)^commit [0-9a-fA-F]{40}\nAuthor: test\n$"

    import re

    compiled = re.compile(new_pat)
    different_sha = "commit 1111222233334444555566667777888899990000\nAuthor: test\n"
    assert compiled.match(different_sha) is not None

    # 64-char SHA-256 hash induction
    sha256_pat = (
        "hash: e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855\n"
    )
    new_sha256, changed256 = VectorSanitizer.sanitize_output_pattern(sha256_pat)
    assert changed256
    assert new_sha256 == "(?s)^hash: [0-9a-fA-F]{64}\n$"


def test_sanitize_output_pattern_ephemeral_setup_dir() -> None:
    pattern = "Initialized fixture in /tmp/cando_setup_54321/my_repo\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern)
    assert changed
    assert new_pat == "(?s)^Initialized fixture in \\S+\n$"

    # Quoted ephemeral dir
    quoted_pattern = 'Fixture path: "/var/tmp/cando_setup_99/data"\n'
    new_quoted, changed_quoted = VectorSanitizer.sanitize_output_pattern(quoted_pattern)
    assert changed_quoted
    assert new_quoted == '(?s)^Fixture path: "[^"\\r\\n]+"\n$'


def test_sanitize_output_pattern_iso_timestamp() -> None:
    pattern = "Build completed at 2026-10-19T20:00:23Z successfully\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern)
    assert changed

    import re

    compiled = re.compile(new_pat)
    different_time = "Build completed at 2027-01-01T12:30:00Z successfully\n"
    assert compiled.match(different_time) is not None


def test_sanitize_output_pattern_preserves_anchored_regex() -> None:
    already_anchored = "(?s)^commit [0-9a-f]{40} created successfully$"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(already_anchored)
    assert not changed
    assert new_pat == already_anchored


def test_sanitize_output_combined_tokens_and_paths() -> None:
    dynamic_paths = ["/home/user/workspace"]
    pattern = (
        "Commit 4a3e2f1b0c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f created at "
        "2026-10-19 20:00:23 +0000 in /home/user/workspace/target\n"
    )
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(
        pattern, dynamic_paths=dynamic_paths
    )
    assert changed

    import re

    compiled = re.compile(new_pat)
    different_run = (
        "Commit ffffffffffffffffffffffffffffffffffffffff created at "
        "2028-12-31 23:59:59 +0000 in /other/path/target\n"
    )
    assert compiled.match(different_run) is not None


def test_sanitize_output_pattern_dev_inode() -> None:
    pattern = "File Mode: 0100644\nDev/Inode: 0/1228817\nUID/GID: 1000/1000\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern)
    assert changed

    import re

    compiled = re.compile(new_pat)
    different_run = "File Mode: 0100644\nDev/Inode: 0/1340486\nUID/GID: 1000/1000\n"
    assert compiled.match(different_run) is not None


def test_sanitize_output_pattern_epoch_time_fields() -> None:
    pattern = "path: a.txt\nctime: 1792601605\nmtime: 1792601605\n"
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern)
    assert changed

    import re

    compiled = re.compile(new_pat)
    different_run = "path: a.txt\nctime: 1792601752\nmtime: 1792601752\n"
    assert compiled.match(different_run) is not None


def test_sanitize_output_pattern_show_index_composite() -> None:
    pattern = (
        "File Path: base.txt\n"
        "    Stage: 0\n"
        " Blob SHA: df967b96a579e45a18b8251732d16804b2e56a55\n"
        "File Mode: 0100644\n"
        "File Size: 5 bytes\n"
        "Dev/Inode: 0/1228817\n"
        "  UID/GID: 1000/1000\n"
        "    ctime: 1792601605\n"
        "    mtime: 1792601605\n"
    )
    new_pat, changed = VectorSanitizer.sanitize_output_pattern(pattern)
    assert changed

    import re

    compiled = re.compile(new_pat)
    different_run = (
        "File Path: base.txt\n"
        "    Stage: 0\n"
        " Blob SHA: ba2906d0666cf726c7eaadd2cd3db615dedfdf3a\n"
        "File Mode: 0100644\n"
        "File Size: 5 bytes\n"
        "Dev/Inode: 0/1340486\n"
        "  UID/GID: 1000/1000\n"
        "    ctime: 1792601752\n"
        "    mtime: 1792601752\n"
    )
    assert compiled.match(different_run) is not None
