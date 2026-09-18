# Proctor Testing Infrastructure

The **Testing Infrastructure** platform for the Proctor C-to-Rust translation pipeline. It provides harness scaffolding, test execution, code coverage profiling, and autonomous test oracle synthesis for translated Rust projects prior to or alongside subsequent pipeline stages.

The platform operates around a **generic, pluggable multi-strategy architecture** with two primary modes:
- **Deterministic Evaluation & Scaffolding**: Prepares test harnesses, executes test suites, and evaluates outcomes and code coverage without invoking LLMs.
- **Autonomous Synthesis Loop**: Drives an external coding agent CLI (e.g. OpenCode, Claude Code) through a transactional git loop until tests converge, coverage criteria are satisfied, or the attempt budget is exhausted.

---

## Contract & Interface

- **Inputs**: Input Rust project (**read-only**), optional initial test vectors / package, and stage configuration.
- **Outputs**:
  - **`outputs.rust_project`**: A Cargo-buildable, test-passing Rust project with scaffolded harnesses, test vectors, and a symbolic AST interface summary (`SKELETON.md`).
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
   - **Prompt Construction**: Synthesizes a prompt containing compiler diagnostics, failing test feedback, and target specifications. Prompts are passed to coding agents via dedicated prompt-file attachments (`-f`) to prevent OS kernel argument limits (`ARG_MAX`).
   - **Agent Invocation**: Executes the coding agent CLI to implement or repair tests, harness runners, and vectors.
   - **Evaluation**: Re-runs tests and collects structured results and LLVM coverage.
   - **Evidence Recording**: Captures attempt logs, prompts, trajectories, patches, and test evaluations.
   - **Convergence Check**: If all tests pass and coverage thresholds are met, commits the solution and terminates successfully. Otherwise, records a checkpoint and continues.
5. **Delivery**: Emits the final passing Rust project, run summaries, and the Proctor stage envelope (`stage_output.json`).

---

## Testing Strategies

Strategies implement the `TestGenStrategy` protocol to support diverse testing paradigms:

### 1. `rstest` (Parameterized Integration Tests)
- **Target Support**: Automatically adapts to executable (`bin`) or library (`lib`) targets.
- **Data-Driven Tests**: Parameterized integration tests driven by standalone JSON test vector files (`tests/test_vectors/*.json`).
- **Runner & Coverage**: Executes suites via `cargo nextest` with JUnit XML outcome parsing and collects source-level coverage via `cargo llvm-cov`.
- **Overrides**: Supports overriding binary drivers (`--bin-override`) or linking against pre-compiled library crates (`--lib-override`).

#### Test Vector JSON Schemas (`rstest`)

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

### 2. `cando2` (Dynamic Multi-Variant Harness & Binary Driver)
- **Binary Targets (`bin`)**:
  - Automatically executed via the built-in generic `cando_binrunner`.
  - Driven by JSON vectors located in `test_vectors/*.json`.
- **Library Targets (`lib`)**:
  - Compiles the target as a dynamic C ABI library (`cdylib` / `rlib`).
  - Scaffolds a standalone `runner/` crate implementing the `cando2::harness!` and `lib_fn!` macros.
  - Dynamically loads and tests candidate functions with process isolation (`procspawn`).
- **Overrides & Bootstrapping**:
  - Accepts existing runner directories (`--runner <path>`) and external vector suites (`--vectors <path>`).
  - Automatically generates starter harness templates (`runner/src/main.rs`) and initial vectors during autonomous greenfield synthesis.

#### Test Vector JSON Schemas (`cando2`)

**Binary Target (`1.json`):**
```json
{
  "argv": ["arg1", "arg2"],
  "stdin": "input string",
  "stdout": "expected output",
  "stderr": "",
  "rc": 0
}
```

**Library Target (`1.json`):**
```json
{
  "lib_state_in": {
    "arg1": 42,
    "input_slice": [1, 2, 3]
  },
  "lib_state_out": {
    "returns": 0,
    "input_slice": [1, 2, 3]
  }
}
```

#### Automatic Output Completion (Characterization Testing)

`cando2` supports automated expected-output completion for draft test vectors. Agents and engineers can explore test inputs without manually computing or formatting expected stdout, exit codes, or complex Rust FFI state layouts:

- **Explicit Directive**: Add `"_auto_complete": true` to any test vector JSON.
- **Implicit Draft**: Provide inputs only (`argv`/`stdin` for binaries; `lib_state_in` for libraries) and omit expected output fields (`rc`, `stdout`, `lib_state_out`).

```json
// Draft binary vector (test_vectors/2.json)
{
  "_auto_complete": true,
  "argv": ["--help"],
  "stdin": ""
}
```

```json
// Draft library vector (test_vectors/2.json)
{
  "_auto_complete": true,
  "lib_state_in": {
    "arg1": 42,
    "input_slice": [1, 2, 3]
  }
}
```

When tests run (either explicitly via `testinfra run --auto-complete` or automatically during agent attempts in `testinfra generate`), the harness executes the target, captures ground-truth outputs into the vector, and seals it by stripping the `_auto_complete` directive. Upon loop convergence, the delivered project's `.scripts/run_tests.sh` is finalized as a read-only executable (`chmod 0o555`) without `--auto-complete` to guarantee an immutable test oracle for downstream stages.

---

## CLI & Entry Points

### 1. `testinfra` -- Development CLI

The CLI provides action commands with automatic strategy resolution: `testinfra <action> [strategy] [options]`.

```bash
# 1. Run tests (auto-resolves strategy from testinfra.toml; auto-scaffolds harness if missing)
uv run testinfra run --project-dir path/to/project --coverage
uv run testinfra run --project-dir path/to/project --auto-complete
uv run testinfra run rstest --project-dir path/to/project --coverage
uv run testinfra run cando2 --project-dir path/to/project --runner path/to/runner

# 2. Explicitly scaffold test harness in a project
uv run testinfra setup rstest --project-dir path/to/project
uv run testinfra setup cando2 --project-dir path/to/project

# 3. Autonomous test generation loop with an agent
uv run testinfra generate rstest \
  --project-dir path/to/project \
  --run-dir path/to/run_dir \
  --agent opencode \
  --attempts 3 \
  --min-coverage 80.0

uv run testinfra generate cando2 \
  --project-dir path/to/project \
  --run-dir path/to/run_dir \
  --agent opencode \
  --attempts 3 \
  --min-coverage 80.0

# 4. Teardown test harness and purge scaffolding artifacts (auto-resolves strategy if omitted)
uv run testinfra teardown --project-dir path/to/project
uv run testinfra teardown cando2 --project-dir path/to/project

# 5. Extract symbolic project skeleton and interface summary (default: SKELETON.json)
uv run testinfra skeleton --project-dir path/to/project
uv run testinfra skeleton --project-dir path/to/project --format markdown
uv run testinfra skeleton --project-dir path/to/project --format all
uv run testinfra skeleton --project-dir path/to/project --output path/to/custom.json
```

#### Self-Describing Deliverables (`testinfra.toml`, `SKELETON.json`, `SKELETON.md`)

Whenever `testinfra setup`, `stage`, or `generate` configures a project, it writes:
- `testinfra.toml`: Manifest recording the chosen strategy and version.
- `SKELETON.json` / `SKELETON.md`: Detailed symbolic AST interface summary (exported FFI functions, signatures, callees, structs, enums, constants, type aliases, and CLI patterns) preserved for downstream pipeline stages and machine querying.

```toml
# testinfra.toml
strategy = "rstest"
version = "0.1.0"
```

Downstream consumers (such as `discipline_repair` or verification scripts) can run `testinfra run --project-dir <path>` without needing out-of-band strategy flags.

#### Core Actions:
- `run`: Runs tests (auto-resolving strategy from `testinfra.toml` if omitted; auto-scaffolding harness if missing) and outputs formatted results and optional coverage.
- `setup`: Scaffolds harnesses, dev-dependencies, runner crates, starter test vectors, and writes `testinfra.toml` (`--overwrite` to force-reset).
- `generate`: Runs the autonomous synthesis loop with an external coding agent.
- `teardown`: Restores `Cargo.toml` and cleans up scaffolded test files and `testinfra.toml` (auto-resolving strategy from `testinfra.toml` if omitted).
- `skeleton`: Extracts a symbolic AST summary of exported FFI functions, structs, types, callees, and CLI entry points to `SKELETON.md`.
- `stage`: Executes test generation under the Proctor orchestrator contract.

#### Common Flags:
- `--coverage`: Enables LLVM source code coverage collection.
- `--min-coverage <float>`: Minimum line coverage percentage required for convergence (e.g. `80.0`).
- `--auto-complete`: Automatically completes expected outputs for qualifying test vectors during test execution (opt-in for `run`, enabled by default for `generate`).
- `--no-auto-complete`: Disables automatic test vector completion.
- `--run-dir <path>`: (`generate` only) Base run directory mapping to the canonical Proctor stage layout (`out/rust`, `out/artifacts`, `work`).
- `--bin-override <path>`: Path to a custom binary executable to test against.
- `--lib-override <path>`: Path to a custom `.rlib` / `.so` library artifact to link against.
- `--vectors <path>`: Path to initial test vector directory.
- `--runner <path>`: (`cando2` only) Path to a custom runner crate.

---

### 2. `testinfra-stage` -- Proctor Stage Contract

```bash
uv run testinfra-stage --input stage_input.json --output stage_output.json
```

#### Sample `stage_input.json` configuration:
```json
{
  "run_id": "eval-run-001",
  "stage_id": "test_generation",
  "inputs": {
    "rust_project": "path/to/translated_rust"
  },
  "outputs": {
    "rust_project": "path/to/output_rust",
    "artifacts_dir": "path/to/artifacts"
  },
  "config": {
    "strategy": "cando2",
    "agent": "opencode",
    "attempts": 3,
    "collect_coverage": true,
    "min_coverage": 80.0
  }
}
```

Emits `stage_output.json` conforming to the Proctor stage envelope contract with execution status, structured metrics, and output artifact paths.

---

## Evidence & Artifacts Hierarchy

Structured evidence is automatically persisted in the specified artifacts directory (`<run_dir>/out/artifacts/` or `outputs.artifacts_dir`):

```text
artifacts_dir/
├── summary.json                    # Overall testinfra run metrics, status & telemetry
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
- **Coverage & Nextest Tools**: `cargo-nextest`, `cargo-llvm-cov`
