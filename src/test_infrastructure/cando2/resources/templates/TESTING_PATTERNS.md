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

## Pattern 3: Multi-File Input Staging with `setup` Scripts
When testing multi-file compilation, local header inclusion (`#include "..."`), or search path resolution (`-I`), use a vector subdirectory containing a `setup` script alongside `cando_vector.json`.

### Directory Structure
```text
test_vectors/
└── test_feature_headers/
    ├── setup
    └── cando_vector.json
```

### Anatomy of `setup`
The `setup` script is executed by the test harness before the candidate binary runs. It must stage files into an isolated directory and write that directory's absolute path to `${WORKING_DIR_FILE}`:

```sh
#!/bin/sh
set -eu

WORK="/tmp/test_workspace_${RANDOM:-$$}"
rm -rf "$WORK"
mkdir -p "$WORK"

# 1. Stage shared header
cat > "$WORK/shared.h" << 'EOF'
#ifndef SHARED_H
#define SHARED_H
int calculate(int x, int y);
#endif
EOF

# 2. Stage primary source file
cat > "$WORK/main.c" << 'EOF'
#include "shared.h"
int calculate(int x, int y) {
  return x * 2 + y;
}
int main() {
  return calculate(3, 4);
}
EOF

# 3. Direct runner to the working directory (MANDATORY)
echo "$WORK" > "${WORKING_DIR_FILE}"
```

### Anatomy of `cando_vector.json`
The candidate binary executes inside the directory written to `${WORKING_DIR_FILE}`:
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
