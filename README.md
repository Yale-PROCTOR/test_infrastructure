# Proctor Testing Infrastructure

The **Testing Infrastructure** platform for the Proctor C-to-Rust translation pipeline.
It serves as the authoritative upstream and cross-stage platform responsible for scaffolding
harnesses, driving test runners, profiling code coverage, and autonomously synthesizing test
oracles and vectors for translated Rust projects prior to or alongside subsequent pipeline
stages (such as Abstraction Recovery and Discipline Repair).

Because different C-to-Rust benchmarks and projects benefit from different testing paradigms,
the architecture is organized around a **generic, pluggable multi-strategy harness**.
A strategy-agnostic core engine (`test_infrastructure.core`) manages project staging, git
transactionality, coding agent invocation, coverage gating, artifact persistence, and convergence
orchestration, while pluggable strategy adapters implement the `TestGenStrategy` protocol to scaffold
and evaluate specific test paradigms.

The platform operates in two complementary modes:
- **Deterministic Evaluation & Scaffolding**: Automatically prepares project harnesses, executes
  test suites, and evaluates test outcomes and code coverage without invoking LLMs.
- **Autonomous Synthesis Loop**: Drives an external coding agent CLI (e.g. OpenCode, Claude Code)
  non-interactively through a deterministic, transactional git loop until tests converge, coverage
  criteria are satisfied, or the attempt budget is exhausted.

---

## Contract & Interface

- **Inputs**: Input Rust project (**read-only**), optional initial test vectors / package, and stage configuration.
- **Outputs**:
  - **`outputs.rust_project`**: A Cargo-buildable, test-passing Rust project with scaffolded harnesses and test vectors.
  - **`outputs.artifacts_dir`**: Full evidence hierarchy containing attempt logs, prompts, patches, and coverage reports.
  - **`stage_output.json`**: Proctor stage envelope containing `status` (`success`, `failure`, `skipped`), structured execution `metrics`, and optional `error`.

The platform operates on **one project per invocation**. Applying it across a benchmark corpus belongs to the orchestrator or pipeline driver.

---

## Execution Lifecycle (`test_infrastructure.core`)

The generic engine (`core.loop.ConvergenceLoop`) executes the following lifecycle independently of the chosen testing strategy:

1. **Workspace Staging**: Copies the input project into an isolated staging directory. The original project is never modified.
2. **Git Baseline**: Initializes git in the workspace, sets up `.gitignore` for build artifacts (`/target`), and commits a baseline.
3. **Strategy Setup**: Invokes `strategy.setup_workspace()` to scaffold harness files, configurations, initial test vectors, and dev-dependencies.
4. **Baseline Evaluation**: Runs `strategy.evaluate()` to determine initial test outcomes and code coverage. If tests already pass and criteria are satisfied (`strategy.is_converged()`), the run completes immediately at **Iteration 0**.
5. **Iterative Refinement Loop**: Across $1 \dots N$ attempts:
   - **Prompt Synthesis**: `strategy.build_prompt()` generates instructions containing target specifications, schemas, compiler errors, failing test feedback, and coverage metrics.
   - **Agent Execution**: `agent.run()` executes the coding agent CLI to make modifications in the workspace, recording a unified chronological `agent.log`.
   - **Evaluation & Coverage**: `strategy.evaluate()` re-executes tests and inspects JUnit results and LLVM code coverage.
   - **Artifact Recording**: Persists `prompt.txt`, `agent.log`, `evaluation.txt`, and `patch.diff` in the attempt directory.
   - **Convergence Check**: If `strategy.is_converged()` passes (all tests pass and `min_coverage` threshold is satisfied), commits checkpoint and terminates successfully.
   - **Checkpoint / Rollback**: If tests fail or coverage is insufficient, records a commit checkpoint (or resets workspace), and proceeds to the next attempt.
6. **Delivery**: Emits the final passing Rust project, writes `summary.json` and `coverage.json`, and outputs `stage_output.json`.

---

## Strategy Architecture

All testing paradigms implement the `TestGenStrategy` protocol (`core.protocols`):

```
models  <--  protocols  <--  adapters/strategies (rstest, ...)  <--  loop  <--  CLI & Stage Entry Points
```

### Parameterized Integration Tests (`rstest`)

The `rstest` strategy (`test_infrastructure.rstest`) synthesizes parameterized Rust integration tests driven by standalone JSON test vector files.

#### 1. Target Adaptation & Scaffolding
- **Project Kind Detection**: Inspects `Cargo.toml` and source structure to classify the target as an executable (`bin`) or library (`lib`).
- **Direct Library Linkage (`.rlib`)**: Automatically ensures `crate-type = ["rlib", ...]` in `Cargo.toml` so integration tests in `tests/` can link directly against the library crate (`extern crate {{crate_name}};`), preserving complete source-level LLVM coverage tracking.
- **External Overrides**: Supports overriding binary drivers (`--bin-override`) or linking against pre-compiled/instrumented library crates (`--lib-override` pointing to `.rlib` or `.so`).
- **Dev-Dependencies**: Configures `rstest`, `serde`, `serde_json`, `regex`, and `gag` (for stdout/stderr capture).
- **Harness Templates**: Generates `tests/int_tests.rs` and `.config/nextest.toml`.

#### 2. Execution, Coverage & Evaluation Oracle
- Drives test execution via `cargo nextest run --message-format libtest-json`.
- Parses JUnit XML reports using `BeautifulSoup` to extract structured counts for total tests, passed, failed, skipped, and compilation errors.
- Collects exact line, function, and region code coverage using `cargo llvm-cov`.
- Formulates human-readable failure snippets and extracts compiler error diagnostics.

#### 3. Test Vector JSON Schema

Test cases are declared in individual JSON files under `tests/test_vectors/*.json`.

**Executable (`bin`) Vector Schema**:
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

**Library (`lib`) Vector Schema**:
```json
{
  "stdin": "",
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
# 1. Scaffold test harness and dev dependencies
uv run testinfra setup --project-dir path/to/project

# 2. Run existing tests with nextest (and optional coverage)
uv run testinfra run --project-dir path/to/project --coverage

# 3. Setup harness and immediately run tests
uv run testinfra auto --project-dir path/to/project

# 4. Autonomous iterative test generation loop with a coding agent
uv run testinfra generate \
  --project-dir path/to/project \
  --agent opencode \
  --attempts 3 \
  --coverage \
  --min-coverage 80.0 \
  --artifacts-dir path/to/artifacts

# 5. Teardown test harness and purge scaffolding artifacts
uv run testinfra teardown --project-dir path/to/project
```

#### CLI Subcommands & Options:

| Command | Description |
| :--- | :--- |
| `setup` | Scaffolds `tests/int_tests.rs`, `.config/nextest.toml`, dev-deps, and starter vectors. |
| `run` | Runs tests using `cargo nextest` and outputs formatted results and optional coverage. |
| `auto` | Scaffolds harness if missing and immediately executes tests. |
| `generate` | Runs the full autonomous refinement loop with an external coding agent. |
| `teardown` | Restores `Cargo.toml` and purges generated test files and vector directories. |
| `stage` | Executes test generation under the Proctor orchestrator contract. |

#### Key Flags:
- `--coverage`: Enables LLVM source code coverage collection via `cargo-llvm-cov`.
- `--min-coverage <float>`: Enforces a minimum line coverage percentage threshold required for convergence (e.g. `80.0`).
- `--artifacts-dir <path>`: Directory to persist attempt logs, prompts, diffs, and summaries.
- `--bin-override <path>`: Path to a custom binary executable to test against.
- `--lib-override <path>`: Path to a custom `.rlib` or `.so` library artifact to link against.
- `--vectors <path>`: Path to initial test vector directory to bootstrap the test suite.

### 2. `testinfra-stage` -- Proctor Stage Contract

```bash
uv run testinfra-stage --input stage_input.json --output stage_output.json
```

- Emits `stage_output.json` with `status: "success"` on convergence along with execution metrics (`iterations`, `tests_count`, `coverage_percent`, `coverage_summary`).
- Emits `status: "failure"` with `error` description on unrecoverable failure or attempt budget exhaustion.

---

## Evidence & Artifacts Hierarchy

When `--artifacts-dir` is provided (or via `outputs.artifacts_dir` in `stage_input.json`), structured evidence is recorded across all iteration attempts:

```text
artifacts_dir/
├── summary.json                    # Overall testinfra run metrics & status
├── coverage.json                   # Detailed LLVM code coverage breakdown (if enabled)
└── attempts/
    ├── attempt_1/
    │   ├── prompt.txt              # Task & feedback prompt sent to the agent
    │   ├── agent.log               # Unified chronological agent reasoning + tool trace
    │   ├── evaluation.txt          # Nextest JUnit feedback for the attempt
    │   └── patch.diff              # Git unified diff of modified code & test vectors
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

### Base Environment Requirements
- **Rust Toolchain**: `cargo`, `rustc`
- **Coding Agent CLI**: A coding agent binary available on `PATH` (e.g., `opencode` or `claude`)

### Strategy-Specific Requirements

#### `rstest` (Parameterized Integration Tests)
- **`cargo-nextest`**: Next-generation test runner for Cargo (`cargo install cargo-nextest`)
- **`cargo-llvm-cov`**: Source-based code coverage data collection (`cargo install cargo-llvm-cov`)
