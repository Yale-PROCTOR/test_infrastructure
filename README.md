# Test Generation Agent (`testgen_agent`)

The **Test Generation** component of the Proctor C-to-Rust translation pipeline.
It is an upstream stage responsible for synthesizing, scaffolding, and executing
test oracles and harnesses for translated Rust projects prior to or alongside
subsequent pipeline stages (such as Abstraction Recovery and Discipline Repair).

Because different C-to-Rust benchmarks and projects benefit from different
testing paradigms, the architecture is organized around a **generic,
pluggable multi-strategy harness**. A strategy-agnostic core engine
(`testgen_agent.core`) manages project staging, git transactionality, coding agent
invocation, and the convergence loop, while pluggable strategy adapters
implement the `TestGenStrategy` protocol to scaffold and evaluate specific test
paradigms.

The core orchestration loop drives an existing coding agent binary (e.g. OpenCode,
Claude Code) non-interactively in a deterministic, transactional loop until tests
converge or the attempt budget is exhausted.

## Contract

- **Inputs**: The input Rust project (read-only), optional initial test vectors /
  package, and stage configuration.
- **Output**: A Cargo-buildable, test-passing Rust project with scaffolded test
  harnesses and test vectors at the destination, along with a Proctor stage output
  envelope (`stage_output.json`).

It operates on **one project per invocation**. Applying it across a benchmark
corpus belongs to the orchestrator or pipeline driver.

## Generic Execution Lifecycle (`testgen_agent.core`)

The generic engine (`core.loop.ConvergenceLoop`) executes the following lifecycle
independently of the chosen testing strategy:

1. **Workspace Staging**: Copies the input project into an isolated staging directory.
   The original project is never modified.
2. **Git Baseline**: Initializes git in the workspace and creates a baseline commit.
3. **Strategy Setup**: Invokes `strategy.setup_workspace()` to scaffold harness files,
   configurations, and dev-dependencies.
4. **Baseline Evaluation**: Runs `strategy.evaluate()` to determine initial test outcomes.
   If tests already pass and criteria are satisfied (`strategy.is_converged()`), the run
   completes immediately.
5. **Iterative Refinement Loop**: Across $1 \dots N$ attempts:
   - **Prompt Synthesis**: `strategy.build_prompt()` generates instructions containing
     target specifications, schemas, compiler errors, and failing test feedback.
   - **Agent Execution**: `agent.run()` drives the external coding agent CLI to make
     modifications in the workspace.
   - **Evaluation & Gate**: `strategy.evaluate()` re-executes tests and inspects results.
   - **Convergence Check**: If `strategy.is_converged()` passes, commits checkpoint and
     terminates successfully.
   - **Checkpoint / Rollback**: If tests fail, logs failure, records a commit checkpoint
     (or resets workspace), and proceeds to the next attempt.
6. **Delivery**: Emits the final passing Rust project and writes `stage_output.json`.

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
- **Library Crate Configuration**: Automatically ensures `crate-type = ["rlib", ...]` in
  `Cargo.toml` so integration tests in `tests/` can link directly against the library.
- **Dev-Dependencies**: Installs `rstest`, `serde`, `serde_json`, `regex`, and `gag` (for
  stdout/stderr capture).
- **Harness Templates**: Generates `tests/int_tests.rs` and `.config/nextest.toml`.

### 2. Execution & Evaluation Oracle
- Drives test execution via `cargo nextest run --message-format libtest-json`.
- Parses JUnit XML reports using `BeautifulSoup` to extract structured counts for total
  tests, passed, failed, skipped, and compilation errors.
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
- **Iterative Feedback Injection**: Automatically injects compiler error traces (`rustc`)
  and specific testcase assertion failures into subsequent iteration prompts.

### 5. Requirements
In addition to the base requirements, the `rstest` strategy requires:
- `cargo-nextest` (`cargo install cargo-nextest`)

---

## Entry Points

### 1. `testgen` -- CLI for Development

```bash
# Scaffold test harness and dev dependencies
uv run testgen setup --project-dir path/to/project

# Run existing tests and parse nextest results
uv run testgen run --project-dir path/to/project

# Setup harness and immediately run tests
uv run testgen auto --project-dir path/to/project

# Run full autonomous convergence loop with a coding agent
uv run testgen generate --project-dir path/to/project --agent opencode --attempts 3

# Teardown test harness and purge scaffolding artifacts
uv run testgen teardown --project-dir path/to/project
```

### 2. `testgen-stage` -- Proctor Stage Contract

```bash
uv run testgen-stage --input stage_input.json --output stage_output.json
```

- Writes `status: "success"` on convergence with metrics and deliverable references.
- Writes `status: "failure"` with `error` description on unrecoverable failure or attempt exhaustion.

---

## Setup & Requirements

Python >= 3.13, managed with `uv`.

```bash
uv sync
uv run pre-commit install --hook-type pre-commit --hook-type pre-push
```

A full run additionally requires:
- Rust toolchain (`cargo`, `rustc`)
- Coding agent CLI binary on `PATH` (e.g., `opencode` or `claude`)
- Strategy-specific requirements (e.g., `cargo-nextest` for `rstest`)

---

## Artifacts & Evidence

- **`outputs.rust_project`**: The Cargo-buildable, test-passing Rust project with scaffolded
  tests and passing test vectors.
- **`stage_output.json`**: Envelope containing `status`, `metrics` (iterations, test counts),
  and optional `error`.
- **Git Checkpoints**: Delivered projects retain their commit history, allowing subsequent
  stages to inspect or roll back generated changes.
