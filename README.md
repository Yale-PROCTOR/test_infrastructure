# Test Generation Agent (`testgen_agent`)

The **Test Generation** component of the Proctor C-to-Rust translation pipeline.
It is an upstream stage responsible for synthesizing, scaffolding, and executing
test oracles and harnesses for translated Rust projects prior to or alongside
subsequent pipeline stages (such as Abstraction Recovery and Discipline Repair).

Because different C-to-Rust benchmarks and projects benefit from different
testing paradigms, the architecture is organized around a **generic,
pluggable multi-strategy harness**. A strategy-agnostic core engine
(`testgen_agent.core`) manages project staging, git transactionality, coding agent
invocation, coverage gating, artifact collection, and the convergence loop, while
pluggable strategy adapters implement the `TestGenStrategy` protocol to scaffold
and evaluate specific test paradigms.

The core orchestration loop drives an existing coding agent binary (e.g. OpenCode,
Claude Code) non-interactively in a deterministic, transactional loop until tests
converge, coverage criteria are satisfied, or the attempt budget is exhausted.

## Contract

- **Inputs**: The input Rust project (read-only), optional initial test vectors /
  package, and stage configuration.
- **Output**: A Cargo-buildable, test-passing Rust project with scaffolded test
  harnesses and test vectors at the destination, along with a Proctor stage output
  envelope (`stage_output.json`) and evidence artifacts in `outputs.artifacts_dir`.

It operates on **one project per invocation**. Applying it across a benchmark
corpus belongs to the orchestrator or pipeline driver.

## Generic Execution Lifecycle (`testgen_agent.core`)

The generic engine (`core.loop.ConvergenceLoop`) executes the following lifecycle
independently of the chosen testing strategy:

1. **Workspace Staging**: Copies the input project into an isolated staging directory.
   The original project is never modified.
2. **Git Baseline**: Initializes git in the workspace, sets up `.gitignore` for build
   artifacts, and creates a baseline commit.
3. **Strategy Setup**: Invokes `strategy.setup_workspace()` to scaffold harness files,
   configurations, initial test vectors, and dev-dependencies.
4. **Baseline Evaluation**: Runs `strategy.evaluate()` to determine initial test outcomes
   and code coverage. If tests already pass and criteria are satisfied
   (`strategy.is_converged()`), the run completes immediately at Iteration 0.
5. **Iterative Refinement Loop**: Across $1 \dots N$ attempts:
   - **Prompt Synthesis**: `strategy.build_prompt()` generates instructions containing
     target specifications, schemas, compiler errors, failing test feedback, and
     coverage status.
   - **Agent Execution**: `agent.run()` drives the external coding agent CLI to make
     modifications in the workspace, capturing a merged chronological `agent.log`.
   - **Evaluation & Gate**: `strategy.evaluate()` re-executes tests and inspects results
     and coverage metrics.
   - **Artifact Recording**: Persists `prompt.txt`, `agent.log`, `evaluation.txt`, and
     `patch.diff` for each attempt.
   - **Convergence Check**: If `strategy.is_converged()` passes (tests pass and
     `min_coverage` threshold is met), commits checkpoint and terminates successfully.
   - **Checkpoint / Rollback**: If tests fail or coverage is insufficient, records a
     commit checkpoint (or resets workspace), and proceeds to the next attempt.
6. **Delivery**: Emits the final passing Rust project, writes `summary.json` and
   `coverage.json`, and emits `stage_output.json`.

---

## Strategies

The pluggable architecture allows different strategies implementing `TestGenStrategy`:

- Parameterized Integration Tests (`rstest`)

---

## Strategy: Parameterized Integration Tests (`rstest`)

The `rstest` strategy (`testgen_agent.rstest`) synthesizes parameterized Rust integration
tests driven by standalone JSON test vector files.

### 1. Harness Scaffolding & Target Adaptation
- **Project Kind Detection**: Inspects `Cargo.toml` and source structure to classify the
  target as an executable (`bin`) or library (`lib`).
- **Direct Library Linkage (`.rlib`)**: Automatically ensures `crate-type = ["rlib", ...]`
  in `Cargo.toml` so integration tests in `tests/` can link directly against the library crate
  (`extern crate {{crate_name}};`), preserving complete source-level LLVM coverage tracking.
- **External Overrides**: Supports overriding binary drivers (`--bin-override`) or library
  crates (`--lib-override` pointing to `.rlib` or `.so`).
- **Dev-Dependencies**: Installs `rstest`, `serde`, `serde_json`, `regex`, and `gag` (for
  stdout/stderr capture).
- **Harness Templates**: Generates `tests/int_tests.rs` and `.config/nextest.toml`.

### 2. Execution, Coverage & Evaluation Oracle
- Drives test execution via `cargo nextest run --message-format libtest-json`.
- Parses JUnit XML reports using `BeautifulSoup` to extract structured counts for total
  tests, passed, failed, skipped, and compilation errors.
- Collects exact line, function, and region code coverage using `cargo llvm-cov`.
- Formulates human-readable failure snippets and extracts compiler error diagnostics.

### 3. Test Vector JSON Schema

Test cases are declared in individual JSON files under `tests/test_vectors/*.json`.

#### Executable (`bin`) Vector Schema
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

#### Library (`lib`) Vector Schema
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

### 4. Dynamic Prompt Doctrine
- **Target Instructions**: Tailors instructions for `bin` (CLI execution vectors) vs `lib`
  (defining `LibState` struct, invoking FFI / public API in `tests/int_tests.rs`).
- **Iterative Feedback Injection**: Automatically injects compiler error traces (`rustc`),
  specific testcase assertion failures, and line/function coverage statistics into
  subsequent iteration prompts.

---

## CLI & Entry Points

### 1. `testgen` -- Development CLI

```bash
# 1. Scaffold test harness and dev dependencies
uv run testgen setup --project-dir path/to/project

# 2. Run existing tests with nextest (and optional coverage)
uv run testgen run --project-dir path/to/project --coverage

# 3. Setup harness and immediately run tests
uv run testgen auto --project-dir path/to/project

# 4. Run full autonomous convergence loop with a coding agent
uv run testgen generate \
  --project-dir path/to/project \
  --agent opencode \
  --attempts 3 \
  --coverage \
  --min-coverage 80.0 \
  --artifacts-dir path/to/artifacts

# 5. Teardown test harness and purge scaffolding artifacts
uv run testgen teardown --project-dir path/to/project
```

#### Key CLI Flags:
- `--coverage`: Enables LLVM source code coverage collection via `cargo-llvm-cov`.
- `--min-coverage <float>`: Enforces a minimum line coverage percentage threshold required for convergence (e.g. `80.0`).
- `--artifacts-dir <path>`: Directory to persist attempt logs, prompts, diffs, and summaries.
- `--bin-override <path>`: Path to a custom binary executable to test against.
- `--lib-override <path>`: Path to a custom `.rlib` or `.so` library artifact to link against.
- `--vectors <path>`: Path to initial test vector directory to bootstrap the test suite.

### 2. `testgen-stage` -- Proctor Stage Contract

```bash
uv run testgen-stage --input stage_input.json --output stage_output.json
```

- Writes `status: "success"` on convergence with metrics and deliverable references.
- Writes `status: "failure"` with `error` description on unrecoverable failure or attempt exhaustion.

---

## Artifacts & Evidence Hierarchy

When `--artifacts-dir` is provided (or via `outputs.artifacts_dir` in `stage_input.json`),
structured evidence is preserved across all iteration attempts:

```text
artifacts_dir/
├── summary.json                    # Overall testgen run metrics & status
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
```

### Base Requirements
- **Rust Toolchain**: `cargo`, `rustc`
- **Coding Agent CLI**: A coding agent binary available on `PATH` (e.g., `opencode` or `claude`)

### Strategy-Specific Requirements

#### `rstest` (Parameterized Integration Tests)
- **`cargo-nextest`**: Next-generation test runner for Cargo
- **`cargo-llvm-cov`**: Source-based code coverage data collection

