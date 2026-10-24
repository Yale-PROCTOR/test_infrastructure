from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.core.manifest import (
    MANIFEST_FILENAME,
    read_manifest,
    read_project_strategy,
    remove_manifest,
    write_manifest,
)


def test_write_and_read_manifest_basic(tmp_path: Path) -> None:
    manifest_path = write_manifest(tmp_path, strategy="rstest")
    assert manifest_path == tmp_path / MANIFEST_FILENAME
    assert manifest_path.is_file()

    manifest = read_manifest(tmp_path)
    assert manifest is not None
    assert manifest.strategy == "rstest"
    assert manifest.version == "0.1.0"
    assert manifest.metadata == {}

    assert read_project_strategy(tmp_path) == "rstest"


def test_write_and_read_manifest_with_metadata(tmp_path: Path) -> None:
    write_manifest(
        tmp_path,
        strategy="cando2",
        version="0.2.0",
        metadata={"runner": "custom_runner"},
        extra_key="extra_val",
    )

    manifest = read_manifest(tmp_path)
    assert manifest is not None
    assert manifest.strategy == "cando2"
    assert manifest.version == "0.2.0"
    assert manifest.metadata["runner"] == "custom_runner"
    assert manifest.metadata["extra_key"] == "extra_val"
    assert read_project_strategy(tmp_path) == "cando2"


def test_read_manifest_non_existent(tmp_path: Path) -> None:
    assert read_manifest(tmp_path) is None
    assert read_project_strategy(tmp_path) is None


def test_read_manifest_missing_strategy(tmp_path: Path) -> None:
    (tmp_path / MANIFEST_FILENAME).write_text(
        'version = "0.1.0"\n',
        encoding="utf-8",
    )
    assert read_manifest(tmp_path) is None
    assert read_project_strategy(tmp_path) is None


def test_read_manifest_invalid_toml(tmp_path: Path) -> None:
    (tmp_path / MANIFEST_FILENAME).write_text(
        "invalid = [unclosed\n",
        encoding="utf-8",
    )
    assert read_manifest(tmp_path) is None
    assert read_project_strategy(tmp_path) is None


def test_remove_manifest(tmp_path: Path) -> None:
    write_manifest(tmp_path, strategy="rstest")
    assert (tmp_path / MANIFEST_FILENAME).is_file()

    remove_manifest(tmp_path)
    assert not (tmp_path / MANIFEST_FILENAME).exists()

    # Removing again should not raise
    remove_manifest(tmp_path)


def test_write_and_read_manifest_with_target_kind(tmp_path: Path) -> None:
    from test_infrastructure.core.manifest import read_testinfra_target_kind

    write_manifest(tmp_path, strategy="cando2", target_kind="lib")
    manifest = read_manifest(tmp_path)
    assert manifest is not None
    assert manifest.strategy == "cando2"
    assert manifest.target_kind == "lib"
    assert read_testinfra_target_kind(tmp_path) == "lib"

    # Bin kind
    write_manifest(tmp_path, strategy="rstest", target_kind="bin")
    manifest_bin = read_manifest(tmp_path)
    assert manifest_bin is not None
    assert manifest_bin.strategy == "rstest"
    assert manifest_bin.target_kind == "bin"
    assert read_testinfra_target_kind(tmp_path) == "bin"


def test_read_proctor_target_kind(tmp_path: Path) -> None:
    from test_infrastructure.core.manifest import (
        PROCTOR_FILENAME,
        read_proctor_target_kind,
    )

    proj = tmp_path / "proj"
    proj.mkdir()

    # None when missing
    assert read_proctor_target_kind(proj) is None

    # target_kind = "executable" -> "bin"
    (proj / PROCTOR_FILENAME).write_text(
        'target_kind = "executable"\n', encoding="utf-8"
    )
    assert read_proctor_target_kind(proj) == "bin"

    # target_kind = "library" -> "lib"
    (proj / PROCTOR_FILENAME).write_text('target_kind = "library"\n', encoding="utf-8")
    assert read_proctor_target_kind(proj) == "lib"

    # target_kind = "bin" -> "bin"
    (proj / PROCTOR_FILENAME).write_text('target_kind = "bin"\n', encoding="utf-8")
    assert read_proctor_target_kind(proj) == "bin"

    # project_kind = "lib" -> "lib"
    (proj / PROCTOR_FILENAME).write_text('project_kind = "lib"\n', encoding="utf-8")
    assert read_proctor_target_kind(proj) == "lib"

    # Invalid toml handled gracefully
    (proj / PROCTOR_FILENAME).write_text("invalid toml ][[\n", encoding="utf-8")
    assert read_proctor_target_kind(proj) is None


def _kinds(project: Path, *, proctor: str | None, manifest: str | None) -> None:
    project.mkdir(parents=True, exist_ok=True)
    if proctor:
        (project / "proctor.toml").write_text(
            f'target_kind = "{proctor}"\n', encoding="utf-8"
        )
    if manifest:
        (project / "testinfra.toml").write_text(
            f'strategy = "cando2"\ntarget_kind = "{manifest}"\n', encoding="utf-8"
        )


def test_kind_disagreement_with_proctor_toml_is_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from test_infrastructure.cando2.preparer import detect_project_kind

    _kinds(tmp_path, proctor="executable", manifest="lib")
    with caplog.at_level("WARNING"):
        assert detect_project_kind(tmp_path) == "lib"
        assert detect_project_kind(tmp_path) == "lib"

    messages = [r.getMessage() for r in caplog.records if "proctor.toml" in r.message]
    assert len(messages) == 1
    assert "'bin'" in messages[0]
    assert "testinfra.toml" in messages[0]
    assert "'lib'" in messages[0]
    assert "using 'lib'" in messages[0]


def test_explicit_kind_that_differs_from_proctor_toml_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from test_infrastructure.cando2.preparer import detect_project_kind

    _kinds(tmp_path, proctor="executable", manifest=None)
    with caplog.at_level("WARNING"):
        assert detect_project_kind(tmp_path, target_kind="lib") == "lib"

    assert any(
        "--target-kind" in r.getMessage() and "using 'lib'" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize(
    ("proctor", "manifest"),
    [("executable", "bin"), ("library", "lib"), (None, "lib"), ("library", None)],
)
def test_no_warning_when_the_kinds_agree_or_are_missing(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    proctor: str | None,
    manifest: str | None,
) -> None:
    from test_infrastructure.cando2.preparer import detect_project_kind

    _kinds(tmp_path, proctor=proctor, manifest=manifest)
    with caplog.at_level("WARNING"):
        detect_project_kind(tmp_path)
    assert not [r for r in caplog.records if "proctor.toml" in r.getMessage()]


_LIB_ONLY = '[package]\nname = "c"\nversion = "0.1.0"\n\n[lib]\npath = "lib.rs"\n'
_LIB_AND_BIN = _LIB_ONLY + '\n[[bin]]\nname = "c"\npath = "main.rs"\n'


def test_crate_structure_that_contradicts_proctor_toml_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from test_infrastructure.cando2.preparer import detect_project_kind

    _kinds(tmp_path, proctor="executable", manifest=None)
    (tmp_path / "Cargo.toml").write_text(_LIB_ONLY, encoding="utf-8")
    with caplog.at_level("WARNING"):
        assert detect_project_kind(tmp_path) == "bin"

    messages = [r.getMessage() for r in caplog.records if "proctor.toml" in r.message]
    assert len(messages) == 1
    assert "Cargo.toml structure" in messages[0]
    assert "says 'lib'" in messages[0]
    assert "using 'bin'" in messages[0]


def test_ambiguous_or_agreeing_crate_structure_is_silent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from test_infrastructure.cando2.preparer import detect_project_kind

    both = tmp_path / "both"
    _kinds(both, proctor="executable", manifest=None)
    (both / "Cargo.toml").write_text(_LIB_AND_BIN, encoding="utf-8")
    agree = tmp_path / "agree"
    _kinds(agree, proctor="library", manifest=None)
    (agree / "Cargo.toml").write_text(_LIB_ONLY, encoding="utf-8")

    with caplog.at_level("WARNING"):
        assert detect_project_kind(both) == "bin"
        assert detect_project_kind(agree) == "lib"
    assert not [r for r in caplog.records if "proctor.toml" in r.getMessage()]


def test_structural_kind_is_none_when_ambiguous_or_missing(tmp_path: Path) -> None:
    from test_infrastructure.cando2.preparer import structural_target_kind

    missing, both, lib_only = (tmp_path / n for n in ("missing", "both", "lib"))
    for d in (missing, both, lib_only):
        d.mkdir()
    (both / "Cargo.toml").write_text(_LIB_AND_BIN, encoding="utf-8")
    (lib_only / "Cargo.toml").write_text(_LIB_ONLY, encoding="utf-8")

    assert structural_target_kind(missing) is None
    assert structural_target_kind(both) is None
    assert structural_target_kind(lib_only) == "lib"


def test_structural_kind_is_computed_once_per_project(tmp_path: Path) -> None:
    from test_infrastructure.cando2.preparer import structural_target_kind

    (tmp_path / "Cargo.toml").write_text(_LIB_ONLY, encoding="utf-8")
    assert structural_target_kind(tmp_path) == "lib"
    (tmp_path / "Cargo.toml").write_text(_LIB_AND_BIN, encoding="utf-8")
    assert structural_target_kind(tmp_path) == "lib"


# --- the kind is decided once and stored: flag > testinfra.toml > proctor.toml ---


def test_declared_kind_precedence(tmp_path: Path) -> None:
    from test_infrastructure.core.manifest import resolve_declared_target_kind

    _kinds(tmp_path, proctor="executable", manifest="lib")
    assert resolve_declared_target_kind(tmp_path, "bin") == "bin"
    assert resolve_declared_target_kind(tmp_path) == "lib"

    only_proctor = tmp_path / "p"
    _kinds(only_proctor, proctor="library", manifest=None)
    assert resolve_declared_target_kind(only_proctor) == "lib"

    nothing = tmp_path / "n"
    nothing.mkdir()
    assert resolve_declared_target_kind(nothing) is None


def test_stored_decision_survives_a_later_resolution_without_the_flag(
    tmp_path: Path,
) -> None:
    """setup(flag=lib) stores `lib`; the prompt, evaluator and `run` ask without it."""
    from test_infrastructure.cando2.preparer import detect_project_kind
    from test_infrastructure.cando2.prompts import build_cando2_prompt
    from test_infrastructure.core.manifest import write_manifest
    from test_infrastructure.core.models import EvaluationResult

    _kinds(tmp_path, proctor="executable", manifest=None)
    (tmp_path / "Cargo.toml").write_text(_LIB_AND_BIN, encoding="utf-8")
    write_manifest(tmp_path, strategy="cando2", target_kind="lib")

    assert detect_project_kind(tmp_path) == "lib"
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), attempt=1)
    assert "Project Kind: `lib`" in prompt


def test_cli_and_stage_use_the_same_precedence(tmp_path: Path) -> None:
    from test_infrastructure.main import resolve_target_kind

    _kinds(tmp_path, proctor="executable", manifest="lib")
    assert resolve_target_kind(tmp_path, None) == "lib"
    assert resolve_target_kind(tmp_path, "bin") == "bin"


def test_rstest_detection_honours_the_stored_decision(tmp_path: Path) -> None:
    from test_infrastructure.rstest.preparer import detect_project_kind

    _kinds(tmp_path, proctor="executable", manifest="lib")
    (tmp_path / "Cargo.toml").write_text(_LIB_AND_BIN, encoding="utf-8")
    assert detect_project_kind(tmp_path / "Cargo.toml", tmp_path) == "lib"
