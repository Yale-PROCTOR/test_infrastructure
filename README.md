# Proctor Testing Infrastructure

The **Testing Infrastructure** platform for the Proctor C-to-Rust translation pipeline. It provides harness scaffolding, test execution, code coverage profiling, and autonomous test oracle synthesis for translated Rust projects prior to or alongside subsequent pipeline stages.

The platform operates around a **generic, pluggable multi-strategy architecture** with two primary modes:
- **Deterministic Evaluation & Scaffolding**: Prepares test harnesses, executes test suites, and evaluates outcomes and code coverage without invoking LLMs.
- **Autonomous Synthesis Loop**: Drives an external coding agent CLI (e.g. OpenCode, Claude Code) through a transactional git loop until tests converge, coverage criteria are satisfied, or the attempt budget is exhausted.

---

## Contract & Interface

- **Inputs**: Input Rust project (**read-only**), optional initial test vectors / package, and stage configuration.
- **Outputs**:
  - **`outputs.rust_project`**: A Cargo-buildable, test-passing Rust project with scaffolded harnesses and test vectors.
  - **`outputs.artifacts_dir`**: Evidence hierarchy containing attempt logs, prompts, patches, and coverage reports.
  - **`stage_output.json`**: Proctor stage envelope containing execution status (`success`, `failure`, `skipped`), metrics, and error diagnostics.

The platform operates on **one project per invocation**. Benchmark orchestration is handled by the upstream pipeline driver.

---

## Execution Lifecycle

The core engine executes a standardized lifecycle across all testing strategies:

1. **Workspace Staging**: Copies the input project into an isolated workspace with git tracking. The source project is never modified directly.
2. **Harness Scaffolding**: Configures strategy-specific harnesses, starter test vectors, and dev-dependencies.
3. **Baseline Evaluation**: Runs initial test suites and coverage analysis. If tests already pass and satisfy criteria, the run completes immediately at **Iteration 0**.
4. **Iterative Refinement Loop**: For each attempt up to the budget:
   - **Prompt Construction**: Synthesizes a prompt containing compiler diagnostics, failing test feedback, and target specifications.
   - **Agent Invocation**: Executes the coding agent CLI to implement or repair tests and vectors.
   - **Evaluation**: Re-runs tests and collects structured results and LLVM coverage.
   - **Evidence Recording**: Captures attempt logs, prompts, patches, and test evaluations.
   - **Convergence Check**: If all tests pass and coverage thresholds are met, commits the solution and terminates successfully. Otherwise, records a checkpoint and continues.
5. **Delivery**: Emits the final passing Rust project, run summaries, and the Proctor stage envelope (`stage_output.json`).

---

## Testing Strategies

Strategies implement a pluggable lifecycle protocol to support different testing paradigms:

### `rstest` (Parameterized Integration Tests)
- **Target Support**: Automatically adapts to executable (`bin`) or library (`lib`) targets.
- **Data-Driven Tests**: Parameterized integration tests driven by standalone JSON test vector files (`tests/test_vectors/*.json`).
- **Runner & Coverage**: Executes suites via `cargo nextest` with JUnit XML outcome parsing and collects source-level coverage via `cargo llvm-cov`.
- **Overrides**: Supports overriding binary drivers (`--bin-override`) or linking against pre-compiled library crates (`--lib-override`).

#### Test Vector JSON Schemas

**Executable (`bin`) Target:**
```json
{
  "argv": ["--flag", "value"],
  "stdin": "input data\n",
  "rc": 0,
  "stdout": { "pattern": "expected output\n", "is_regex": false },
  "stderr": { "pattern": "", "is_regex": false },
  "has_ub": "optional reason to skip test"
}
```

**Library (`lib`) Target:**
```json
{
  "lib_state_in": { "foo": 1, "bar": 2 },
  "lib_state_out": { "foo": 3, "bar": 4 },
  "stdout": { "pattern": "ok\n", "is_regex": false },
  "stderr": { "pattern": "", "is_regex": false },
  "has_ub": null
}
```

---

## CLI & Entry Points

### 1. `testinfra` -- Development CLI

```bash
# 1. Run tests with nextest (auto-scaffolds harness if missing, optional coverage)
uv run testinfra run --project-dir path/to/project --coverage

# 2. Explicitly scaffold test harness and dev-dependencies
uv run testinfra setup --project-dir path/to/project

# 3. Autonomous iterative test generation loop with a coding agent
uv run testinfra generate \
  --project-dir path/to/project \
  --run-dir path/to/run_dir \
  --agent opencode \
  --attempts 3 \
  --min-coverage 80.0

# 4. Teardown test harness and purge scaffolding artifacts
uv run testinfra teardown --project-dir path/to/project
```

#### Key Subcommands:
- `run`: Runs tests in-place via `cargo nextest` (auto-scaffolding harness if missing) and outputs formatted results and optional coverage.
- `setup`: Scaffolds harnesses, dev-dependencies, and starter test vectors (`--overwrite` to force-reset).
- `generate`: Runs the autonomous synthesis loop with an external coding agent.
- `teardown`: Restores `Cargo.toml` and cleans up scaffolded test files.
- `stage`: Executes test generation under the Proctor orchestrator contract.

#### Key Flags:
- `--coverage`: Enables LLVM source code coverage collection.
- `--min-coverage <float>`: Minimum line coverage percentage required for convergence (e.g. `80.0`).
- `--run-dir <path>`: (`generate` only) Base run directory mapping to the canonical Proctor stage layout (`out/rust`, `out/artifacts`, `work`).
- `--bin-override <path>`: Path to a custom binary executable to test against.
- `--lib-override <path>`: Path to a custom `.rlib` library artifact to link against.
- `--vectors <path>`: Path to initial test vector directory.

### 2. `testinfra-stage` -- Proctor Stage Contract

```bash
uv run testinfra-stage --input stage_input.json --output stage_output.json
```

Emits `stage_output.json` conforming to the Proctor stage envelope contract with execution status, structured metrics, and output artifact paths.

---

## Evidence & Artifacts Hierarchy

Structured evidence is automatically persisted in the specified artifacts directory (`<run_dir>/out/artifacts/` or `outputs.artifacts_dir`):

```text
artifacts_dir/
├── summary.json                    # Overall testinfra run metrics & status
├── coverage.json                   # LLVM code coverage breakdown (if enabled)
└── attempts/
    ├── attempt_1/
    │   ├── prompt.md               # Prompt provided to the agent
    │   ├── agent.jsonl             # Raw agent JSON event stream
    │   ├── agent.log               # Rendered human-readable agent trajectory
    │   ├── evaluation.txt          # Test suite runner feedback
    │   └── patch.diff              # Git patch of agent edits
    └── attempt_2/
        └── ...
```

---

## Setup & Requirements

Python >= 3.13, managed with `uv`.

```bash
uv sync
uv run pre-commit install --hook-type pre-commit --hook-type pre-push
```

### Requirements:
- **Rust Toolchain**: `cargo`, `rustc`
- **Coding Agent CLI**: Coding agent binary on `PATH` (e.g. `opencode`, `claude`)
- **Strategy Tools** (`rstest`): `cargo-nextest`, `cargo-llvm-cov`
