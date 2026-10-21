# Testing Patterns for Binary Targets & Stateful CLIs

This guide outlines testing patterns and best practices for authoring declarative JSON test vectors under the `cando2` framework across different binary project archetypes.

---

## 1. Project Archetypes & Guardrails

Before authoring vectors, classify the project's contract:

1. **Stream / Data Transformation Tools** (e.g. text filters, data encoders, line processors):
   - Standard output and exit status are the public user contract.
   - Use **Pattern 1** (`_auto_complete: true`) to record ground-truth outputs automatically.

2. **Stateful CLI & Filesystem Tools** (e.g. version control `git`, archivers `tar`, database tools `sqlite3`):
   - Commands mutate or inspect state in the filesystem (e.g. creating repos, writing commits, staging files).
   - Tests must run in isolated directories to prevent mutating the project root and to ensure clean relocatability.
   - Use **Pattern 2** (Custom `setup` scripts with `$DEFAULT_RUN_DIR` and `${WORKING_DIR_FILE}`).

3. **Code Generators, Compilers, Assemblers & Transpilers**:
   - Emitted low-level code (assembly, bytecode, machine binary) is an **intermediate artifact**, NOT an exact output text contract.
   - **DO NOT** use `_auto_complete: true` to snapshot raw generated assembly to `stdout` (`-o -`). Snapshotting raw emitted code creates brittle tests that overfit to internal register allocations and stack layout.
   - Use **Pattern 3** (Direct compilation to `/dev/null` with `rc: 0`, and diagnostic error tests with `rc: 1`).

---

## Pattern 1: Stream & Transformation Tools (Draft & Auto-Complete)
For tools where stdout/stderr represents the public contract:
- Draft parameterized test vectors providing only inputs:
  ```json
  {
    "argv": ["--format", "json", "sample.txt"],
    "stdin": "",
    "_auto_complete": true
  }
  ```
- Running `.scripts/run_tests.sh` executes the candidate binary, records the ground truth `rc`, `stdout`, and `stderr`, sanitizes dynamic paths, and seals the vector on disk.

---

## Pattern 2: Stateful CLI & Filesystem Tools (Isolated Workspaces via `setup`)
When a test requires a clean, dedicated directory (such as initializing a repository, creating fixture files, or running multi-step state mutations), organize the test into a vector directory with a `setup` script:

```text
test_vectors/
└── test_repo_status/
    ├── cando_vector.json
    └── setup
```

### Harness Environment Variables Available to `setup`:
- **`$DEFAULT_RUN_DIR`**: A clean, isolated temporary directory (e.g. `/tmp/cando_wdf_xyz123`) allocated specifically for this test.
- **`${WORKING_DIR_FILE}`**: Path to a hand-off file where `setup` **must write** the absolute path of the directory in which `cando_vector.json` will execute.
- **`$CANDO_CANDIDATE_BIN`**: Absolute path to the compiled candidate binary under test.
- **`$PROJECT_DIR`**: Absolute path to the project root directory.

### Canonical `setup` Script:
```sh
#!/bin/sh
set -eu

# 1. Use the harness-provided staging directory
WORK="${DEFAULT_RUN_DIR:-/tmp/test_workspace_$$}"
mkdir -p "$WORK"
cd "$WORK"

BIN="${CANDO_CANDIDATE_BIN:-$PROJECT_DIR/target/release/driver}"

# 2. Run state initialization commands
"$BIN" init repo >/dev/null 2>&1
cd repo
printf 'hello\n' > file.txt
"$BIN" add file.txt >/dev/null 2>&1

# 3. Direct the runner to execute the vector in this directory (MANDATORY)
echo "$WORK/repo" > "${WORKING_DIR_FILE}"
```

### Corresponding `cando_vector.json`:
The candidate binary will execute directly inside the directory specified by `${WORKING_DIR_FILE}`:
```json
{
  "argv": ["status"],
  "stdin": "",
  "rc": 0,
  "stdout": {
    "pattern": "(?s).*new file:\\s+file\\.txt.*",
    "is_regex": true
  }
}
```

---

## Pattern 3: Compilers & Transpilers (Non-Brittle Contracts)

### Sub-Pattern 3A: Direct Compilation to Discard Devices (`rc: 0`)
Validate that valid source programs compile to completion without crashing:
- Direct output to a discard device (`-o /dev/null`) or temporary file.
- Pass the input source program via `stdin` or CLI arguments.
- Assert that compilation exits cleanly (`"rc": 0`) with empty standard output.

```json
{
  "argv": ["-x", "c", "/dev/stdin", "-o", "/dev/null"],
  "stdin": "int main() { int a = 10; int b = 32; return a + b; }\n",
  "rc": 0,
  "stdout": { "pattern": "" },
  "stderr": { "pattern": "" }
}
```

### Sub-Pattern 3B: Diagnostic & Error Path Testing (`rc: 1`)
Verify that invalid source code or unsupported syntax is rejected with informative diagnostics rather than panics or segmentation faults:
- Assert non-zero return code (`"rc": 1`).
- Match key error substrings on `stderr` using regex:

```json
{
  "argv": ["-x", "c", "/dev/stdin", "-o", "/dev/null"],
  "stdin": "int main() { return undefined_variable; }\n",
  "rc": 1,
  "stdout": { "pattern": "" },
  "stderr": {
    "pattern": "(?s).*undefined.*",
    "is_regex": true
  }
}
```

---

## Pattern 4: Multi-File Staging with `resources/` (Zero Boilerplate)
When a test only needs static input files, auxiliary headers, or side fixtures without running dynamic commands:
- Place files in a `resources/` directory alongside `cando_vector.json`.
- **Do not create a `setup` script.**

```text
test_vectors/
└── test_feature_headers/
    ├── cando_vector.json
    └── resources/
        ├── shared.h
        └── main.c
```

The harness automatically copies `resources/` into an isolated temporary directory and executes the vector there.

---

## Pattern 5: CLI Options & Flags Matrix
Test all supported command-line arguments and flags:
- Help and version flags: `--help`, `--version`, `-V`, `-h`.
- Preprocessor inspection flags: `-E`.
- Optimization and debug flags: `-O0`, `-O2`, `-g`.
- Subcommand exploration matrices.

---

## Pattern 6: Programmatic Bulk Drafting via Scripting
You do **not** have to author dozens of JSON files manually one by one. You are strongly encouraged to write a concise Python script directly in the repository to generate parameterized draft vectors in bulk with `"_auto_complete": true`, then execute `.scripts/run_tests.sh` to seal them in seconds.

### Example Generator Script (`gen_vectors.py`):
```python
import json
from pathlib import Path

vectors_dir = Path("test_vectors")
vectors_dir.mkdir(exist_ok=True)

# Define CLI scenarios (subcommands, flags, inputs)
scenarios = [
    ("01_help", ["--help"], ""),
    ("02_version", ["version"], ""),
    ("03_status_help", ["status", "--help"], ""),
    ("04_log_help", ["log", "--help"], ""),
    ("05_branch_list", ["branch", "--list"], ""),
    ("06_hash_object", ["hash-object", "--stdin"], "test content\n"),
]

for name, argv, stdin_data in scenarios:
    vec_path = vectors_dir / f"{name}.json"
    vec_path.write_text(
        json.dumps(
            {
                "argv": argv,
                "stdin": stdin_data,
                "_auto_complete": True,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
print(
    f"Generated {len(scenarios)} draft vectors. Run .scripts/run_tests.sh to seal them!"
)
```
Running `.scripts/run_tests.sh` immediately executes each draft vector against the candidate binary, records the ground-truth outputs, and seals them on disk without manual guesswork.
