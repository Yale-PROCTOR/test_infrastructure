# Testing Patterns for Code Generators, Compilers & Transpilers

This guide outlines testing patterns and best practices for authoring declarative JSON test vectors under the `cando2` framework for code generators, compilers, transpilers, and assemblers.

Emitted low-level code (assembly listings, bytecode, object code, or machine binary files) is an **intermediate artifact**, NOT a stable output text contract. **DO NOT** author tests that dump raw assembly or bytecode to `stdout` (`-o -`) with `_auto_complete: true`. Snapshotting raw emitted code creates brittle tests that overfit to internal register allocations, stack frame offsets, and instruction selection.

Instead, use the following patterns to validate semantics, diagnostic error handling, and CLI driver behavior.

---

## Pattern 1: Direct Compilation to Output Files (Fastest to Scale)
Validate that valid source programs compile to completion without crashing:
- Direct output to a temporary file (`-o output.s`) or discard device (`-o /dev/null`).
- Pass the input source program via `stdin` or CLI arguments.
- Assert that compilation exits cleanly (`"rc": 0`) with empty standard output.
- **Why this works**: This exercises the complete frontend lexer, parser, symbol table, type checker, and backend code generator without locking tests into brittle character-by-character assembly snapshots.

### Example: Compiling via Stdin
```json
{
  "argv": [
    "-x",
    "c",
    "/dev/stdin",
    "-o",
    "/dev/null"
  ],
  "stdin": "int main() { int a = 10; int b = 32; return a + b; }\n",
  "rc": 0,
  "stdout": {
    "pattern": ""
  },
  "stderr": {
    "pattern": ""
  }
}
```

### Example: Language Features Coverage
Scale tests rapidly across diverse language constructs using flat JSON vectors:
- Data types: integers, floating-point numbers, pointers, arrays, structs, unions, enums.
- Control flow: `if`/`else`, `for`, `while`, `do`-`while`, `switch`/`case`, `goto`.
- Expressions: arithmetic, bitwise, logical, ternary, cast expressions, compound literals.
- Declarations: function prototypes, variable scopes, static/extern storage classes.

---

## Pattern 2: Diagnostic & Error Path Testing
Robust compiler testing requires verifying that invalid source code or unsupported syntax is rejected with informative diagnostics rather than panics or segmentation faults.

### Example: Syntax & Type Error Detection
- Assert non-zero return code (`"rc": 1`).
- Match key error substrings on `stderr` using regex:
```json
{
  "argv": [
    "-x",
    "c",
    "/dev/stdin",
    "-o",
    "/dev/null"
  ],
  "stdin": "int main() { return undefined_variable; }\n",
  "rc": 1,
  "stdout": {
    "pattern": ""
  },
  "stderr": {
    "pattern": "(?s).*undefined.*",
    "is_regex": true
  }
}
```

---

## Pattern 3: Multi-File Input Staging (Automatic Staging or Custom `setup`)
When testing multi-file compilation, local header inclusion (`#include "..."`), include search path resolution (`-I`), or dependency side files, place test assets in a vector subdirectory.

### Option A: Automatic Resource Staging (Recommended, Zero Boilerplate)
If your test only needs static input files, auxiliary headers, or subdirectories, simply place them under a `resources/` folder. **Do not create a `setup` script.**

```text
test_vectors/
└── test_feature_headers/
    ├── cando_vector.json
    └── resources/
        ├── shared.h
        └── main.c
```

**How Automatic Staging Works:**
When a test vector directory contains `resources/` and **no** `setup` script, the test harness automatically:
1. Allocates a unique, isolated temporary working directory.
2. Recursively copies the entire contents of `resources/` into that directory.
3. Executes the candidate binary inside that temporary directory.
4. Cleans up the temporary directory when the test completes.

---

### Option B: Custom `setup` Script (Optional - for dynamic initialization)
A `setup` script is **optional** and only needed if your test requires dynamic pre-execution steps, such as invoking external commands, building auxiliary archives, generating files at runtime, or setting custom environment variables.

```text
test_vectors/
└── test_dynamic_feature/
    ├── cando_vector.json
    ├── resources/
    │   └── template.c
    └── setup
```

#### Harness Environment Variables Available to `setup`
When a `setup` script exists, the test harness exports key environment variables before executing it:
- **`$DEFAULT_RUN_DIR`**: A unique, clean temporary staging directory (e.g. `/tmp/cando_wdf_xyz123`) created for this test.
- **`$TEST_RESOURCES`**: Absolute path to the vector's local `resources/` directory (if present).
- **`${WORKING_DIR_FILE}`**: Path to a hand-off text file where `setup` must write the absolute path of the directory in which the candidate binary will execute.
- **`$CANDO_CANDIDATE_BIN`**: Absolute path to the compiled candidate binary under test (if available).
- **`$PROJECT_DIR`**: Absolute path to the project root directory.

#### Canonical `setup` Script
If you do write a custom `setup` script, follow this canonical pattern:

```sh
#!/bin/sh
set -eu

# 1. Use the harness-provided staging directory (with fallback)
WORK="${DEFAULT_RUN_DIR:-/tmp/test_workspace_${RANDOM:-$$}}"
mkdir -p "$WORK"

# 2. Copy test resources into the workspace if present
if [ -n "${TEST_RESOURCES:-}" ] && [ -d "$TEST_RESOURCES" ]; then
    cp -R "$TEST_RESOURCES"/. "$WORK"/
fi

# 3. Perform any custom commands here (e.g. build tools, generate headers)
# ...

# 4. Direct runner to the working directory (MANDATORY when setup is used)
echo "$WORK" > "${WORKING_DIR_FILE}"
```

### Anatomy of `cando_vector.json`
The candidate binary executes inside the staged directory (whether automatically staged from `resources/` or specified via `${WORKING_DIR_FILE}`):
```json
{
  "argv": [
    "-I.",
    "-o",
    "main.s",
    "main.c"
  ],
  "stdout": {
    "pattern": ""
  },
  "rc": 0
}
```

---

## Pattern 4: CLI Flags & Options Matrix
Test all supported command-line arguments and configuration modes:
- Preprocessor inspection flags (e.g. `-E`), asserting expanded tokens on stdout:
  ```json
  {
    "argv": ["-E", "-o", "-", "/dev/stdin"],
    "stdin": "#define FOO 42\nint x = FOO;\n",
    "rc": 0,
    "stdout": {
      "pattern": "(?s).*int x = 42;.*",
      "is_regex": true
    }
  }
  ```
- Macro definition flags: `-D<MACRO>`, `-D<MACRO>=<VAL>`, `-U<MACRO>`.
- Include path flags: `-I <dir>`.
- Help and usage flags: `--help` asserting usage information on `stderr` or `stdout`.
