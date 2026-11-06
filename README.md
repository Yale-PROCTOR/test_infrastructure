# Proctor Testing Infrastructure

The **Testing Infrastructure** platform for the Proctor C-to-Rust translation pipeline. It synthesizes, scaffolds, and validates test oracles and harnesses for translated Rust projects prior to or alongside subsequent pipeline stages.

The platform operates around a **generic, pluggable multi-strategy architecture** supporting two primary modes:
- **Deterministic Evaluation & Scaffolding**: Prepares test harnesses, executes test suites, and evaluates outcomes and code coverage deterministically without invoking LLMs.
- **Autonomous Synthesis Loop**: Drives an external coding agent CLI through a transactional git loop until tests converge, coverage criteria are satisfied, or the attempt budget is exhausted.

---

## Prerequisites & Installation

### Requirements
- **Python**: `>= 3.13`, managed with [`uv`](https://github.com/astral-sh/uv)
- **Rust Toolchain**: `cargo`, `rustc`
- **Testing & Coverage Tools**:
  - `cargo-nextest` (required for `rstest` strategy)
  - `cargo-llvm-cov` (required for code coverage collection)
- **Coding Agent CLI** (for autonomous generation mode):
  - Agent binary installed on `PATH` (e.g., `opencode`, `claude`)

### Setup
```bash
# Clone and install dependencies
uv sync

# (Optional) Install development pre-commit hooks
uv run pre-commit install --hook-type pre-commit --hook-type pre-push
```

---

## CLI Usage (`testinfra`)

The developer CLI provides action commands with automatic strategy resolution:
```bash
testinfra <command> [strategy] [options]
```

### Core Subcommands

#### 1. `run`
Executes tests, auto-resolving strategy and target kind from `testinfra.toml` if omitted. `run` applies `--runner` / `--test-vectors` and the idempotent harness setup first, but it never writes a placeholder test vector: a project without vectors reports `harness_error` (missing `test_vectors/`) or `no_tests` (empty). Starter vectors come from `setup` and `generate`. Besides `target/` and `Cargo.lock` files created by building, `run` changes nothing in a set-up project at its current location. This holds wherever the project sits: `runner/` is only read, also after the project was copied or moved (see "Runner build" below). With `--auto-complete` it also fills expected outputs of qualifying vectors.
```bash
# Run tests using manifest-defined strategy
uv run testinfra run --project-dir path/to/project

# Run tests with code coverage collection
uv run testinfra run --project-dir path/to/project --coverage

# Run tests and auto-complete expected outputs for draft test vectors
uv run testinfra run --project-dir path/to/project --auto-complete

# Explicitly specify strategy and runner
uv run testinfra run cando2 --project-dir path/to/project --runner path/to/runner
uv run testinfra run rstest --project-dir path/to/project

# Slow vectors: give each up to 30 min
uv run testinfra run --project-dir path/to/project --vector-timeout 1800
```

#### Time limits
Each limit applies to one thing, and none caps another (`run`, `setup` and `generate` accept them; `--agent-timeout` is for `generate`). There is no limit for the whole command: every step is bounded, so the command is too; a caller with a wall-clock budget enforces it itself.

| Option | Limits | Default |
| :-- | :-- | :-- |
| `--build-timeout` | each build step (project build, runner build, `cargo add`, coverage report) | 900 s |
| `--vector-timeout` | each test vector; a vector run's own limit is derived from it (`n × (vector + 15 s) + 60 s`), so it is never cut short by another option | 60 s |
| `--agent-timeout` | each coding-agent attempt | 900 s |

A vector over its limit is a `Timeout` failure. If a run is stopped anyway (a runner that hangs past the run's limit), the vectors that finished keep their results and the rest are failures with outcome `NotRun` and the reason (`status: "failed"`, not `harness_error`). The config keys are `build_timeout_s`, `vector_timeout_s` and `agent_timeout_s`; the orchestrator's `framework.timeout_s` does not change them.

#### 2. `generate`
Runs the autonomous synthesis loop with an external coding agent to iteratively implement and repair tests until convergence.
```bash
# Isolated staged execution (recommended)
uv run testinfra generate cando2 \
  --project-dir path/to/project \
  --run-dir path/to/run_dir \
  --target-kind lib \
  --agent opencode \
  --model <model-name> \
  --attempts 3 \
  --min-coverage 80.0

# In-place execution directly modifying project directory
uv run testinfra generate cando2 \
  --project-dir path/to/project \
  --in-place \
  --target-kind lib \
  --agent opencode \
  --model <model-name> \
  --attempts 3
```

#### 3. `setup`
Scaffolds harnesses, dev-dependencies, runner crates, starter test vectors, and writes the `testinfra.toml` manifest.
```bash
uv run testinfra setup cando2 --project-dir path/to/project
uv run testinfra setup rstest --project-dir path/to/project

# Force overwrite existing harness files
uv run testinfra setup cando2 --project-dir path/to/project --overwrite
```

#### 4. `teardown`
Restores `Cargo.toml` and cleans up scaffolded test files, runner crates, test vectors, and `testinfra.toml`. Auto-resolves the strategy from `testinfra.toml` if omitted.
```bash
uv run testinfra teardown --project-dir path/to/project
uv run testinfra teardown cando2 --project-dir path/to/project
```

#### 5. `skeleton`
Extracts a symbolic AST summary of exported FFI functions, signatures, structs, enums, type aliases, constants, and CLI patterns.
```bash
# Extract default JSON skeleton to <project-dir>/SKELETON.json
uv run testinfra skeleton --project-dir path/to/project

# Extract Markdown summary to <project-dir>/SKELETON.md
uv run testinfra skeleton --project-dir path/to/project --format markdown

# Extract both JSON and Markdown
uv run testinfra skeleton --project-dir path/to/project --format all

# Custom output destination
uv run testinfra skeleton --project-dir path/to/project --output path/to/custom.json
```

## Proctor Stage Contract (`testinfra-stage`)

`testinfra-stage` is the dedicated entrypoint for executing test infrastructure tasks under the Proctor pipeline orchestrator contract (declared in `stage.toml` with `exec = ["testinfra-stage"]`).

```bash
uv run testinfra-stage --input stage_input.json --output stage_output.json [--debug]
```

### Stage Contract & Lifecycle
- **Inputs**:
  - `inputs.rust_project`: Input Rust project (**read-only**). The source project is never modified directly.
  - `inputs.c_project` *(optional)*: Reference C codebase.
  - `inputs.test_package` is **unused**: it is proctor's own test interface (`run_test.sh` + `test_data/`), not testinfra's vectors or runner. Point at a cando2 runner with the `runner` config key and at external vectors with the `vectors` config key; the project's own `test_vectors/` and `testinfra.toml` are picked up automatically.
- **Outputs**:
  - `outputs.rust_project`: Staged, Cargo-buildable Rust project with scaffolded harness, test vectors, standalone runner script (`.scripts/run_tests.sh`), and AST skeleton.
  - `outputs.artifacts_dir`: Persistent directory containing attempt logs, trajectories, coverage, and summaries.
  - `stage_output.json`: Standardized Proctor stage envelope containing execution status (`success`, `failure`, `skipped`), structured metrics, and error diagnostics.

### Supported Commands in Stage Configuration

The stage configuration (`stage_input.json::config.command`) supports 4 unified actions:
- **`"run"`** *(default)*: Runs test suites and evaluates convergence/coverage without invoking coding agents. Applies the `runner` / `vectors` config and the idempotent harness setup, but never seeds a placeholder vector (no vectors reports `harness_error` / `no_tests`).
- **`"generate"`**: Runs the iterative autonomous synthesis loop with a coding agent.
- **`"setup"`**: Scaffolds test harness and starter vectors, then delivers the staged project.
- **`"teardown"`**: Cleans up scaffolded harness and test artifacts.

### Sample `stage_input.json`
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
    "command": "generate",
    "strategy": "cando2",
    "agent": "opencode",
    "model": "<model-name>",
    "attempts": 3,
    "agent_timeout_s": 1200,
    "collect_coverage": true,
    "min_coverage": 80.0
  }
}
```

---

## Testing Strategies & Test Vector Formats

Strategies implement the `TestGenStrategy` abstract base class to support diverse testing paradigms:

### 1. `cando2` (Primary / Default Strategy)

`cando2` provides a dynamic multi-variant harness for testing C-to-Rust translated code:

- **Binary Targets (`bin`)**:
  - Executed via the built-in generic `cando_binrunner`.
  - Driven by JSON vectors located in `test_vectors/*.json`.
- **Library Targets (`lib`)**:
  - Compiles the target crate with dynamic C ABI linkage (`cdylib` / `rlib`).
  - Scaffolds an isolated `runner/` crate implementing the `cando2::harness!` and `lib_fn!` macros.
  - Dynamically loads and tests candidate functions with process isolation (`procspawn`).
  - **Runner build**: `runner/` is never built in place. testinfra generates a manifest under `<cando2>/target/runners/<path-hash>/Cargo.toml` that points `[[bin]]` at the project's `runner/src/main.rs`, makes path dependencies absolute (`cando2` at the vendored crate) and names the package `<name>_hash_<path-hash>`. All runners share `<cando2>/target`, so cando2's dependencies are compiled once, and each project path (e.g. each parallel worktree) gets its own executable. The build runs outside the project, so the project's `.cargo/config.toml` (meant for the candidate) does not apply to it. `setup` / `generate` still point `runner/Cargo.toml` at the vendored `cando2` crate (absolute path, `[workspace]`, `rust-toolchain.toml`) for the agent, without renaming the package.
  - **Vector timeouts**: a vector that exceeds `--vector-timeout` is reported as `Timeout` and its process is killed (lib vectors: the vendored procspawn's `join_timeout` kills the child). Every command testinfra runs (runner, cargo, agent) starts in its own process group, and whatever is still running in that group when the command returns is killed, so no vector, forked child or build helper outlives `run`. A process that leaves the group itself (`setsid`) is not reached. The vendored cando2 runs vectors in name order and rewrites its report after each one, so a run stopped part-way keeps what finished.
- **Starter Scaffolding**:
  - Automatically synthesizes a compiling initial runner template (`runner/src/main.rs`) and starter vectors using symbolic AST analysis.

#### Test Vector JSON Schemas & Output Completion (`cando2`)

`cando2` test vectors define inputs and expected outputs. During test exploration or synthesis, outputs can be automatically captured from ground-truth executions via characterization testing:
- **Explicit Auto-Complete**: Include `"_auto_complete": true` in the vector JSON.
- **Implicit Draft**: Provide inputs only and omit expected output fields (`rc`, `stdout`, `lib_state_out`).

When executed with `--auto-complete` (enabled by default during `generate`), the runner executes the target, captures ground-truth outputs into the vector, and strips `"_auto_complete"` to seal the oracle. Upon convergence, `.scripts/run_tests.sh` is finalized as a read-only executable (`chmod 0o555`) without `--auto-complete` to guarantee an immutable test oracle.

**Binary Target (`test_vectors/*.json`):**
```json
{
  "_auto_complete": false,
  "argv": ["arg1", "arg2"],
  "stdin": "input string\n",
  "stdout": "expected output\n",
  "stderr": "",
  "rc": 0
}
```

**Library Target (`test_vectors/*.json`):**
```json
{
  "_auto_complete": false,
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

**Undefined behaviour (`has_ub`):** as in the corpus, `has_ub` holds the reason a vector exhibits UB
(e.g. `"has_ub": "Buffer Overflow"`). If the field is present the vector is skipped, whatever its value
(`false`, `0` and `null` included); only an absent field means "run it". The `rstest` harness follows the
same rule, except that serde reads `"has_ub": null` there as absent.

---

### 2. `rstest` (Parameterized Integration Tests)

`rstest` provides parameterized integration tests driven by `cargo nextest`:
- **Target Support**: Automatically detects and adapts to executable (`bin`) or library (`lib`) targets.
- **Harness Layout**: Integration test suites located in `tests/int_tests.rs` driven by JSON vectors in `tests/test_vectors/*.json`.
- **Outcome Parsing**: Executes suites via `cargo nextest` with JUnit XML parsing.
- **Vector timeouts**: each test (one per vector) is stopped by nextest at `--vector-timeout`, set through a tool config file under `target/testinfra/`; the project's own `.config/nextest.toml` is not changed.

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
  "has_ub": "optional reason to skip test"
}
```

---

## Deliverables & Project Metadata

Scaffolded and delivered Rust projects (`outputs.rust_project`) are self-contained and self-describing through three standardized deliverables:

### 1. `testinfra.toml` (Strategy Manifest)
Whenever a test harness is configured (via `run`, `generate`, `setup`, or `testinfra-stage`), a `testinfra.toml` manifest is written to the project root:
```toml
# testinfra.toml
strategy = "cando2"
target_kind = "lib"
version = "0.1.0"
runner = "runner"
```

### 2. `SKELETON.json` / `SKELETON.md` (Symbolic AST Summary)
Whenever a project workspace is staged (`testinfra-stage` or `testinfra generate --run-dir`), or when explicitly running `testinfra skeleton`, the tree-sitter analyzer extracts:
- **`SKELETON.json`** *(default)*: Structured machine-queryable AST summary of exported FFI functions, signatures, parameters, callees, structs, enums, constants, type aliases, and CLI patterns.
- **`SKELETON.md`**: Human- and LLM-readable Markdown interface summary.

Coding agents and downstream stages use the skeleton to query available functions, signatures, and types without needing to manually inspect entire source trees.

### 3. `.scripts/run_tests.sh` (Immutable Test Oracle Executable)
Every configured project contains a standardized, executable test runner script at `.scripts/run_tests.sh`:
- **Seamless Downstream Integration**: Subsequent Proctor pipeline stages can run the test suite directly without needing out-of-band flags or strategy knowledge:
  ```bash
  # Execute tests and check outcomes
  ./.scripts/run_tests.sh

  # Execute tests with LLVM code coverage collection
  ./.scripts/run_tests.sh --coverage
  ```
  The script automatically invokes `testinfra run` with the project directory and pre-configured strategy.
- **Oracle Immutability**: During autonomous test generation, upon loop convergence, `.scripts/run_tests.sh` is finalized as a read-only executable (`chmod 0o555`) and auto-completion directives are stripped, freezing the test suite as an immutable oracle that downstream repair agents cannot modify.

---

## Autonomous Loop & Evidence Hierarchy

### Transactional Workspace Management
To guarantee clean rollbacks and prevent destructive edits:
1. The input project is copied to an isolated workspace directory with git tracking initialized.
2. At the start of each iteration attempt, a git checkpoint is recorded.
3. If an agent attempt fails to compile, breaks tests, or regresses coverage, the workspace can be reverted cleanly to the last checkpoint.
4. Only when all tests pass and coverage criteria are met is the final solution committed and delivered.

### Evidence Directory Hierarchy
Detailed execution evidence is recorded in `outputs.artifacts_dir` (or `<run_dir>/out/artifacts/`):
```text
artifacts_dir/
├── summary.json                    # Overall run metrics, status, iterations & telemetry
├── coverage.json                   # LLVM source code coverage breakdown (if enabled)
├── patch.diff                      # Cumulative deliverable patch: baseline -> final workspace
└── attempts/
    ├── attempt_1/
    │   ├── prompt.md               # Context-aware prompt provided to the agent
    │   ├── agent.jsonl             # Raw agent JSON event stream
    │   ├── agent.log               # Human-readable agent trajectory log
    │   ├── evaluation.txt          # Test runner feedback and compiler diagnostics
    │   └── patch.diff              # Git diff of edits made during this attempt only (incl. new files)
    └── attempt_2/
        └── ...
```

---

## Development & Testing

Python dependencies and tools are managed via `uv`.

```bash
# Format code
uv run ruff format src/test_infrastructure tests/test_infrastructure

# Lint code and apply autofixes
uv run ruff check --fix src/test_infrastructure tests/test_infrastructure

# Static type checking
uv run ty check src/test_infrastructure tests/test_infrastructure

# Run unit tests
uv run pytest tests/test_infrastructure -q

# Run slow integration tests
uv run pytest tests/test_infrastructure -m slow
```
