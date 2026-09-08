# cando2 Library Test Harness Guide

This guide explains how to author and configure the test harness in `runner/src/main.rs` and JSON test vectors in `test_vectors/`.

---

## 1. Anatomy of `runner/src/main.rs`

The test harness uses the `harness!` macro from `cando2`:

```rust
#![cfg_attr(fuzzing, no_main)]

use cando2::{utils::util, *};
use std::ffi::c_void;

// 1. Declare auxiliary library functions with lib_fn!
type InitFn = unsafe extern "C" fn(u32) -> *mut c_void;
lib_fn! {
    name: candidate_init,
    library: LIBRARY,
    symbol: b"candidate_init",
    signature: InitFn,
}

// 2. Define the primary harness
harness! {
    // State fields deserialized from test_vectors/*.json ("lib_state_in" & "lib_state_out")
    state: {
        size: u32,
        returns: i32,
    },

    // Candidate library and symbol configuration:
    library: "sample_lib",      // crate name from Cargo.toml (often "driver" in C2Rust translations)
    symbol: "candidate_run",    // exported symbol to bind to (*SYMBOL)

    // FFI signature of the primary candidate symbol:
    signature: unsafe extern "C" fn(u32) -> i32,

    // Execution entry point called per test vector:
    fn run(&mut self) {
        // Invoke primary function via (*SYMBOL):
        self.returns = unsafe { (*SYMBOL)(self.size) };

        // Invoke auxiliary functions declared with lib_fn! (note the ()() call syntax):
        let ptr = unsafe { candidate_init()(self.size) };
    }
}
```

---

## 2. Library & Symbol Resolution Rules

By default, `cando2` assumes:
- `library`: matches the directory name (e.g. `foo` for `foo_lib`).
- `symbol`: matches `library` (e.g. `foo`).

### When you MUST specify `library` and `symbol`:
1. **Crate Name Mismatch**: If `Cargo.toml` defines `[package] name = "driver"` or `[lib] name = "driver"` (standard convention in C2Rust translated projects), but the workspace directory is named `my_package_lib`, you **MUST** specify `library: "driver"` (matching the crate name in `Cargo.toml`, without the `lib` prefix or `.so` extension).
2. **Multi-Function Libraries**: If the library does not have a single function sharing the crate name (e.g. it exports `init_engine`, `process_buffer`, `free_engine`), you **MUST**:
   - Choose one function as the primary entry point: `symbol: "process_buffer"`.
   - Specify its signature in `signature: ...`.
   - Bind any other functions you wish to test using `lib_fn!`.

---

## 3. Auxiliary Functions via `lib_fn!`

To test multiple APIs in a single harness, declare each additional function with `lib_fn!`:

```rust
type ProcessFn = unsafe extern "C" fn(*mut c_void, usize) -> i32;
lib_fn! {
    name: process_data,
    library: LIBRARY,                   // Reuse the shared LIBRARY handle
    symbol: b"process_data",            // Must be a byte literal: b"..."
    signature: ProcessFn,
}
```

> **IMPORTANT**: `lib_fn!` generates a zero-argument function that retrieves and returns the function pointer (`unsafe fn $name() -> $sig`).
> Therefore, you invoke it with **double parentheses**: `my_fn()(arg1, arg2)`:

```rust
// Invoke auxiliary function inside fn run(&mut self):
unsafe { process_data()(data_ptr, length) };
```

---

## 4. Helper Utilities (`cando2::utils::util`)

`cando2` provides pointer conversion utilities designed specifically for FFI:

| Helper | Signature | Description |
| :--- | :--- | :--- |
| `util::vec_as_ptr(&vec)` | `&Vec<T> -> *const T` | Returns const raw pointer; returns `null()` if `vec` is empty (unlike `as_ptr()`). |
| `util::vec_as_mut_ptr(&mut vec)` | `&mut Vec<T> -> *mut T` | Returns mutable raw pointer; returns `null_mut()` if empty. |
| `util::cstr_as_ptr(&opt_cstr)` | `&Option<CString> -> *const c_char` | Returns const char pointer or `null()` if `None`. |
| `util::cstr_as_mut_ptr(opt_cstr)` | `Option<CString> -> *mut c_char` | Returns mutable char pointer or `null_mut()` if `None`. |
| `util::ptr_to_cstr(ptr)` | `*mut c_char -> Option<CString>` | Reconstructs `Option<CString>` from a raw C string. |

---

## 5. Structs & Callbacks

- **Composite Structs**: Declare C-compatible structures with `#[repr(C)]`:
  ```rust
  #[repr(C)]
  pub struct ContextRecord {
      pub items: *mut *mut c_void,
      pub count: u32,
      pub capacity: u32,
  }
  ```
- **Callbacks**: Pass function pointers to C functions expecting comparator or equality callbacks:
  ```rust
  unsafe extern "C" fn compare_items(a: *mut c_void, b: *mut c_void) -> i32 {
      let val_a = *(a as *const i32);
      let val_b = *(b as *const i32);
      if val_a < val_b { -1 } else if val_a > val_b { 1 } else { 0 }
  }
  ```

---

## 6. Test Vectors (`test_vectors/*.json`)

Each test vector JSON in `test_vectors/` defines inputs and expected outputs for `state`:

```json
{
  "lib_state_in": {
    "size": 10,
    "returns": 0
  },
  "lib_state_out": {
    "returns": 10
  }
}
```

> **CRITICAL**: Do NOT leave test vectors as empty `{}` or default `{"lib_state_in": {}, "lib_state_out": {}}` placeholders while embedding hardcoded tests inside `fn run()`. Test generation convergence requires non-empty parameterized test vectors in `test_vectors/*.json`.
>
> `lib_state_out` compares fields after `run()` completes. If you perform custom assertions directly inside `run()` (or if state contains non-deterministic pointers), `lib_state_in` must still specify the input parameters, while `lib_state_out` can be empty (`{}`) to skip automated post-execution state equality checks.

---

## 7. Execution & Verification

Always verify your harness using the authoritative runner script:
```bash
.scripts/run_tests.sh
```

To collect and check code coverage:
```bash
.scripts/run_tests.sh --coverage
```
