from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from test_infrastructure.cando2.strategy import Cando2Strategy
from test_infrastructure.core.agents import FakeAgentBinary
from test_infrastructure.core.models import EvaluationResult, TestGenConfig
from test_infrastructure.core.registry import build_strategy
from test_infrastructure.envelope import (
    InputArtifacts,
    OutputDestinations,
    StageInput,
    StageOutput,
)
from test_infrastructure.rstest.strategy import RstestStrategy
from test_infrastructure.stage import build_stage_config, run_stage


@pytest.mark.parametrize(
    ("project_kind", "target_kind"), [("library", "lib"), ("executable", "bin")]
)
@pytest.mark.parametrize("command", ["generate", "run"])
@pytest.mark.parametrize("configured_kind", [None, "lib", "bin"])
def test_stage_config_uses_proctor_target_kind(
    tmp_path: Path,
    project_kind: str,
    target_kind: str,
    command: str,
    configured_kind,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "proctor.toml").write_text(f'target_kind = "{project_kind}"\n')
    stale_kind = "bin" if target_kind == "lib" else "lib"
    (tmp_path / "testinfra.toml").write_text(
        f'strategy = "cando2"\ntarget_kind = "{stale_kind}"\n'
    )
    config = {"command": command, "agent": "fake"}
    if configured_kind is not None:
        config["target_kind"] = configured_kind
    stage_in = StageInput(
        run_id="run-target-kind",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=tmp_path),
        config=config,
    )

    assert build_stage_config(stage_in).target_kind == target_kind
    assert f"using '{stale_kind}'" not in caplog.text


@pytest.mark.parametrize(
    "manifest", ['target_kind = "lib"\n', 'target_name = "demo"\n', "target_kind ="]
)
def test_stage_config_rejects_invalid_proctor_target_kind(
    tmp_path: Path, manifest: str
) -> None:
    (tmp_path / "proctor.toml").write_text(manifest)
    stage_in = StageInput(
        run_id="run-invalid-target-kind",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=tmp_path),
        config={"target_kind": "bin"},
    )

    with pytest.raises(ValueError):
        build_stage_config(stage_in)


@pytest.mark.parametrize("configured_kind", [None, "bin"])
def test_stage_config_without_proctor_retains_target_kind_resolution(
    tmp_path: Path, configured_kind
) -> None:
    (tmp_path / "testinfra.toml").write_text(
        'strategy = "cando2"\ntarget_kind = "lib"\n'
    )
    config = {} if configured_kind is None else {"target_kind": configured_kind}
    stage_in = StageInput(
        run_id="run-standalone-target-kind",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=tmp_path),
        config=config,
    )

    assert build_stage_config(stage_in).target_kind == (configured_kind or "lib")


@pytest.mark.parametrize(
    ("project_kind", "target_kind"), [("library", "lib"), ("executable", "bin")]
)
def test_stage_setup_persists_proctor_target_kind(
    tmp_path: Path, project_kind: str, target_kind: str
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n'
        '[lib]\npath = "lib.rs"\n'
        '[[bin]]\nname = "driver"\npath = "main.rs"\n'
    )
    (source / "lib.rs").write_text('pub extern "C" fn api() -> i32 { 1 }\n')
    (source / "main.rs").write_text("fn main() {}\n")
    (source / "proctor.toml").write_text(f'target_kind = "{project_kind}"\n')
    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    output_project = tmp_path / "output"
    StageInput(
        run_id="run-proctor-setup",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=source),
        outputs=OutputDestinations(rust_project=output_project),
        config={
            "command": "setup",
            "target_kind": "bin" if target_kind == "lib" else "lib",
        },
    ).write(input_file)

    assert run_stage(input_file, output_file) == 0
    manifest = tomllib.loads((output_project / "testinfra.toml").read_text())
    assert manifest["target_kind"] == target_kind
    assert (output_project / "runner/src/main.rs").is_file() == (target_kind == "lib")
    assert StageOutput.read(output_file).config_used["target_kind"] == target_kind
    assert not (source / "testinfra.toml").exists()


def test_run_stage_missing_rust_project(tmp_path: Path) -> None:
    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"

    stage_in = StageInput(
        run_id="run-1",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=tmp_path / "missing_proj"),
        outputs=OutputDestinations(rust_project=tmp_path / "out_proj"),
    )
    stage_in.write(input_file)

    code = run_stage(input_file, output_file)
    assert code == 1
    assert output_file.exists()

    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert stage_out.error is not None
    assert "does not exist" in stage_out.error


def test_run_stage_success(tmp_path: Path, monkeypatch) -> None:
    # Setup dummy source project
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    cargo_content = (
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "demo"\npath = "src/main.rs"\n'
    )
    (src_proj / "Cargo.toml").write_text(cargo_content, encoding="utf-8")
    (src_proj / "src").mkdir()
    (src_proj / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-2",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "rstest",
            "agent": "fake",
            "attempts": 2,
        },
    )
    stage_in.write(input_file)

    # Monkeypatch RstestStrategy methods so tests don't invoke cargo
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=3
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 0
    assert output_file.exists()
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.metrics.get("tests_count") == 3
    assert stage_out.metrics.get("passed") is True
    assert "efficiency" in stage_out.metrics
    assert stage_out.usage is not None
    assert (out_proj / "Cargo.toml").exists()


def test_run_stage_unknown_strategy(tmp_path: Path) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-3",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"strategy": "non_existent_strategy"},
    )
    stage_in.write(input_file)

    code = run_stage(input_file, output_file)
    assert code == 1
    assert output_file.exists()
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert stage_out.error is not None
    assert "Invalid" in stage_out.error and "strategy" in stage_out.error.lower()


def test_run_stage_coverage_threshold_metrics(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-cov",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "rstest",
            "agent": "fake",
            "min_coverage": 80.0,
            "collect_coverage": True,
        },
    )
    stage_in.write(input_file)

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=2,
            coverage_percent=60.0,
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 0
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.metrics["coverage_percent"] == 60.0
    assert stage_out.metrics["coverage_threshold_met"] is False


def test_run_stage_failure_error_summary(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-fail",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "rstest",
            "agent": "fake",
            "attempts": 1,
        },
    )
    stage_in.write(input_file)

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            failures_count=2,
            errors_count=1,
            compiler_errors=["error[E0425]: cannot find value `foo`"],
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 1
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert stage_out.error is not None
    assert "2 failure(s)" in stage_out.error
    assert "1 compiler error(s)" in stage_out.error


def test_run_stage_populates_models_and_usage(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-usage",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "rstest",
            "agent": "opencode",
            "model": "opencode/x-preview-f-free",
        },
    )
    stage_in.write(input_file)

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1,
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 0
    stage_out = StageOutput.read(output_file)
    assert len(stage_out.models) == 1
    assert stage_out.models[0].provider == "opencode"
    assert stage_out.models[0].model == "opencode/x-preview-f-free"
    assert stage_out.usage is not None


def test_run_stage_cando2_strategy(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (src_proj / "src").mkdir()
    (src_proj / "src" / "lib.rs").write_text(
        "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
        encoding="utf-8",
    )

    runner_dir = tmp_path / "custom_runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    vectors_dir = tmp_path / "vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text("{}", encoding="utf-8")

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-cando2",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "cando2",
            "agent": "fake",
            "attempts": 2,
            "runner": str(runner_dir),
            "vectors": str(vectors_dir),
        },
    )
    stage_in.write(input_file)

    from test_infrastructure.cando2.strategy import Cando2Strategy

    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=5,
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 0
    assert output_file.exists()
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.metrics.get("tests_count") == 5
    assert stage_out.metrics.get("passed") is True


def test_run_stage_cando2_coverage_and_metrics(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (src_proj / "src").mkdir()
    (src_proj / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-cando2-cov",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "cando2",
            "agent": "fake",
            "min_coverage": 75.0,
            "collect_coverage": True,
        },
    )
    stage_in.write(input_file)

    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.coverage import CoverageItem, CoverageSummary

    cov_summary = CoverageSummary(lines=CoverageItem(count=10, covered=8, percent=80.0))

    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=2,
            coverage_percent=80.0,
            coverage_summary=cov_summary.model_dump(),
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 0
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.metrics["coverage_percent"] == 80.0
    assert stage_out.metrics["coverage_threshold_met"] is True
    assert stage_out.metrics["coverage_summary"] is not None


def test_run_stage_cando2_failure(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (src_proj / "src").mkdir()
    (src_proj / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-cando2-fail",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={
            "command": "generate",
            "strategy": "cando2",
            "agent": "fake",
            "attempts": 1,
        },
    )
    stage_in.write(input_file)

    from test_infrastructure.cando2.strategy import Cando2Strategy

    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            failures_count=1,
            errors_count=1,
            execution_error="Custom runner panic",
        ),
    )

    fake_agent = FakeAgentBinary()
    code = run_stage(input_file, output_file, agent_override=fake_agent)

    assert code == 1
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert stage_out.error == "Custom runner panic"
    assert stage_out.metrics["failures_count"] == 1
    assert stage_out.metrics["errors_count"] == 1


def test_run_stage_skeleton_format_config(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo_skel"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    (src_proj / "src").mkdir()
    (src_proj / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, p, timeout_s, initial_assets=None: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1
        ),
    )

    # 1. Default config: only SKELETON.json
    in_default = tmp_path / "stage_in_default.json"
    out_default = tmp_path / "stage_out_default.json"
    out_proj_default = tmp_path / "out_proj_default"

    StageInput(
        run_id="run-skel-def",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj_default),
        config={"command": "generate", "strategy": "rstest", "agent": "fake"},
    ).write(in_default)

    code = run_stage(in_default, out_default, agent_override=FakeAgentBinary())
    assert code == 0
    assert (out_proj_default / "SKELETON.json").exists()
    assert not (out_proj_default / "SKELETON.md").exists()

    # 2. Config skeleton_format="all": both JSON and Markdown
    in_all = tmp_path / "stage_in_all.json"
    out_all = tmp_path / "stage_out_all.json"
    out_proj_all = tmp_path / "out_proj_all"

    StageInput(
        run_id="run-skel-all",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj_all),
        config={
            "command": "generate",
            "strategy": "rstest",
            "agent": "fake",
            "skeleton_format": "all",
        },
    ).write(in_all)

    code = run_stage(in_all, out_all, agent_override=FakeAgentBinary())
    assert code == 0
    assert (out_proj_all / "SKELETON.json").exists()
    assert (out_proj_all / "SKELETON.md").exists()


def test_run_stage_default_command_is_run(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    (src_proj / "src").mkdir()
    (src_proj / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    # No "command" in config -> defaults to "run"
    stage_in = StageInput(
        run_id="run-default-cmd",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"strategy": "rstest"},
    )
    stage_in.write(input_file)

    setup_called = False

    def mock_setup(self, p, **kwargs):
        nonlocal setup_called
        setup_called = True

    monkeypatch.setattr(RstestStrategy, "setup_workspace", mock_setup)
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=4
        ),
    )

    code = run_stage(input_file, output_file)
    assert code == 0
    assert setup_called is True
    assert output_file.exists()

    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.error is None
    assert stage_out.metrics.get("tests_count") == 4
    assert stage_out.metrics.get("passed") is True
    assert stage_out.metrics.get("converged") is True
    assert stage_out.models == ()
    assert stage_out.usage is None


def test_run_stage_explicit_run_command_failure(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-explicit-fail",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"command": "run", "strategy": "rstest"},
    )
    stage_in.write(input_file)

    monkeypatch.setattr(RstestStrategy, "setup_workspace", lambda self, p, **kw: None)
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: EvaluationResult(
            failures_count=2, errors_count=1
        ),
    )

    code = run_stage(input_file, output_file)
    assert code == 1
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert stage_out.error is not None
    assert "2 failure(s)" in stage_out.error


def test_run_stage_setup_command(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-setup-cmd",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"command": "setup", "strategy": "rstest", "overwrite": True},
    )
    stage_in.write(input_file)

    captured_overwrite = None

    def mock_setup(self, p, **kwargs):
        nonlocal captured_overwrite
        captured_overwrite = kwargs.get("overwrite")

    monkeypatch.setattr(RstestStrategy, "setup_workspace", mock_setup)

    code = run_stage(input_file, output_file)
    assert code == 0
    assert captured_overwrite is True
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.error is None
    assert stage_out.metrics.get("command") == "setup"


def test_run_stage_teardown_command(tmp_path: Path, monkeypatch) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-teardown-cmd",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"command": "teardown", "strategy": "rstest"},
    )
    stage_in.write(input_file)

    teardown_called = False

    def mock_teardown(self, p):
        nonlocal teardown_called
        teardown_called = True

    monkeypatch.setattr(RstestStrategy, "teardown", mock_teardown)

    code = run_stage(input_file, output_file)
    assert code == 0
    assert teardown_called is True
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.error is None
    assert stage_out.metrics.get("command") == "teardown"


def test_run_stage_generate_missing_model_fails(tmp_path: Path) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    out_proj = tmp_path / "out_proj"

    stage_in = StageInput(
        run_id="run-missing-model",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"command": "generate", "strategy": "cando2", "agent": "opencode"},
    )
    stage_in.write(input_file)

    code = run_stage(input_file, output_file)
    assert code == 1
    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert "`model` is required when `command` is 'generate'" in str(stage_out.error)


def test_build_stage_config_ignores_test_package(tmp_path: Path) -> None:
    """A proctor test_package (run_test.sh + test_data/) is not a cando2 runner."""
    package = tmp_path / "pkg"
    package.mkdir()
    stage_in = StageInput(
        run_id="r",
        stage_id="test_generation",
        inputs=InputArtifacts(test_package=package),
        config={"command": "run", "strategy": "cando2"},
    )

    config = build_stage_config(stage_in)

    assert config.runner is None
    assert config.vectors is None


def test_build_stage_config_ignores_framework_timeout(tmp_path: Path) -> None:
    """The orchestrator's budget must not change any per-step limit."""
    from test_infrastructure.envelope import FrameworkSettings

    # 1. Unspecified in config: the defaults, despite framework.timeout_s
    stage_in = StageInput(
        run_id="r",
        stage_id="test_generation",
        config={"command": "run", "strategy": "cando2"},
        framework=FrameworkSettings(timeout_s=2800),
    )
    config = build_stage_config(stage_in)
    assert config.build_timeout_s == 900.0
    assert config.agent_timeout_s == 900.0
    assert config.vector_timeout_s == 60.0

    # 2. Explicitly specified in config: the config's values
    stage_in_custom = StageInput(
        run_id="r",
        stage_id="test_generation",
        config={
            "command": "run",
            "strategy": "cando2",
            "build_timeout_s": 450.0,
            "agent_timeout": 1200.0,
        },
        framework=FrameworkSettings(timeout_s=2800),
    )
    config_custom = build_stage_config(stage_in_custom)
    assert config_custom.build_timeout_s == 450.0
    assert config_custom.agent_timeout_s == 1200.0


def test_build_stage_config_run_does_not_complete_vectors_by_default(
    tmp_path: Path,
) -> None:
    """`run` must not rewrite the evaluated project unless asked to."""
    stage_in = StageInput(
        run_id="r",
        stage_id="test_generation",
        inputs=InputArtifacts(),
        config={"command": "run", "strategy": "cando2"},
    )
    assert build_stage_config(stage_in).complete_vectors is False

    opted_in = StageInput(
        run_id="r",
        stage_id="test_generation",
        inputs=InputArtifacts(),
        config={"command": "run", "strategy": "cando2", "complete_vectors": True},
    )
    assert build_stage_config(opted_in).complete_vectors is True


def _stage_config(**config: object) -> TestGenConfig:
    return build_stage_config(
        StageInput(
            run_id="r",
            stage_id="test_generation",
            inputs=InputArtifacts(),
            config={"strategy": "cando2", **config},
        )
    )


def test_build_stage_config_check_ub(tmp_path: Path) -> None:
    """The stage takes the same UB-check option as the CLI."""
    generate = _stage_config(command="generate", agent="fake")
    assert generate.check_ub is True
    assert generate.get_strategy_kwargs()["check_ub"] is True

    off = _stage_config(command="generate", agent="fake", check_ub=False)
    assert off.check_ub is False
    assert "check_ub" not in off.get_strategy_kwargs()

    run = _stage_config(command="run")
    assert run.check_ub is False
    run = _stage_config(command="run", check_ub=True)
    strategy = build_strategy(run)
    assert isinstance(strategy, Cando2Strategy)
    assert strategy._check_ub is True


def test_build_stage_config_runner_and_vectors_come_from_config(
    tmp_path: Path,
) -> None:
    runner_dir = tmp_path / "runner"
    vectors_dir = tmp_path / "vectors"
    stage_in = StageInput(
        run_id="r",
        stage_id="test_generation",
        inputs=InputArtifacts(),
        config={
            "command": "run",
            "strategy": "cando2",
            "runner": str(runner_dir),
            "vectors": str(vectors_dir),
        },
    )

    config = build_stage_config(stage_in)

    assert config.runner == runner_dir
    assert config.vectors == vectors_dir


def test_input_artifacts_has_no_test_vectors_field() -> None:
    """`test_vectors` is not part of the proctor contract; extras are ignored."""
    assert "test_vectors" not in InputArtifacts.model_fields
    parsed = InputArtifacts.model_validate({"test_vectors": "/some/dir"})
    assert not hasattr(parsed, "test_vectors")


def test_stage_toml_declares_test_package_unused() -> None:
    stage_toml = Path(__file__).resolve().parents[2] / "stage.toml"
    manifest = tomllib.loads(stage_toml.read_text(encoding="utf-8"))
    assert manifest["requires"]["test_package"] == "unused"
    assert "vectors" in manifest["config"]


@pytest.mark.parametrize("converged", [True, False])
def test_generate_stage_reports_whether_the_run_converged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, converged: bool
) -> None:
    from test_infrastructure.core.models import TestGenRunResult

    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n', encoding="utf-8"
    )
    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"
    StageInput(
        run_id="run-converged",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=tmp_path / "out_proj"),
        config={
            "command": "generate",
            "strategy": "cando2",
            "agent": "fake",
            "model": "m",
        },
    ).write(input_file)

    run = TestGenRunResult(
        success=True,
        converged=converged,
        strategy_name="cando2",
        iterations=3,
        final_evaluation=EvaluationResult(successes_count=1),
    )
    monkeypatch.setattr(
        "test_infrastructure.stage.execute_command", lambda **kwargs: (run, True)
    )

    assert run_stage(input_file, output_file) == 0
    metrics = StageOutput.read(output_file).metrics
    assert metrics.get("converged") is converged
    assert metrics.get("iterations") == 3


def test_run_stage_workdir_isolation_and_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_infrastructure.envelope import FrameworkSettings

    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n', encoding="utf-8"
    )
    (src_proj / "src").mkdir()
    (src_proj / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")

    custom_workdir = tmp_path / "custom_scratch_workdir"
    out_proj = tmp_path / "final_out_proj"
    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"

    StageInput(
        run_id="run-workdir-test",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        framework=FrameworkSettings(workdir=custom_workdir),
        config={"command": "run", "strategy": "rstest"},
    ).write(input_file)

    observed_workspace: Path | None = None

    def mock_execute_command(**kwargs):
        nonlocal observed_workspace
        observed_workspace = kwargs["workspace_dir"]
        # Simulate building an ephemeral target directory in scratch workspace
        (observed_workspace / "target").mkdir(exist_ok=True)
        (observed_workspace / "target" / "transient.o").write_text(
            "bin", encoding="utf-8"
        )
        return EvaluationResult(successes_count=2), True

    monkeypatch.setattr(
        "test_infrastructure.stage.execute_command", mock_execute_command
    )

    code = run_stage(input_file, output_file)
    assert code == 0
    # Workspace where execution happened was inside workdir/rust
    assert observed_workspace == custom_workdir / "rust"
    # Scratch workspace in workdir was cleaned up after successful delivery
    assert not (custom_workdir / "rust").exists()

    # Deliverable project was published to out_proj
    assert out_proj.exists()
    assert (out_proj / "Cargo.toml").exists()
    assert (out_proj / "src" / "lib.rs").exists()
    # Ephemeral build artifacts from workdir were excluded from out_proj
    assert not (out_proj / "target").exists()

    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "success"
    assert stage_out.outputs.rust_project == out_proj


def test_run_stage_failure_does_not_deliver_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_infrastructure.envelope import FrameworkSettings

    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n', encoding="utf-8"
    )

    custom_workdir = tmp_path / "scratch_workdir"
    out_proj = tmp_path / "undelivered_out_proj"
    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"

    StageInput(
        run_id="run-fail-test",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        framework=FrameworkSettings(workdir=custom_workdir),
        config={"command": "run", "strategy": "rstest"},
    ).write(input_file)

    monkeypatch.setattr(
        "test_infrastructure.stage.execute_command",
        lambda **kwargs: (EvaluationResult(failures_count=1), False),
    )

    code = run_stage(input_file, output_file)
    assert code == 1

    # out_proj must NOT be created on failure
    assert not out_proj.exists()
    # Scratch workspace in workdir must also be cleaned up on failure
    assert not (custom_workdir / "rust").exists()

    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert stage_out.outputs.rust_project is None


def test_run_stage_destination_conflict_no_overwrite(tmp_path: Path) -> None:
    src_proj = tmp_path / "src_proj"
    src_proj.mkdir()
    (src_proj / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\n', encoding="utf-8"
    )

    out_proj = tmp_path / "conflict_out"
    out_proj.mkdir()
    (out_proj / "preexisting.txt").write_text("do not overwrite", encoding="utf-8")

    input_file = tmp_path / "stage_input.json"
    output_file = tmp_path / "stage_output.json"

    StageInput(
        run_id="run-conflict-test",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=src_proj),
        outputs=OutputDestinations(rust_project=out_proj),
        config={"command": "run", "strategy": "rstest", "overwrite": False},
    ).write(input_file)

    code = run_stage(input_file, output_file)
    assert code == 1

    stage_out = StageOutput.read(output_file)
    assert stage_out.status == "failure"
    assert "Destination directory already exists and is not empty" in str(
        stage_out.error
    )
    assert stage_out.outputs.rust_project is None
    # Preexisting content is untouched
    assert (out_proj / "preexisting.txt").read_text(
        encoding="utf-8"
    ) == "do not overwrite"
