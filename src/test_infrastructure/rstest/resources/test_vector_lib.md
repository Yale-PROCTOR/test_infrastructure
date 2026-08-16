## Test Vector Schema (JSON)

### Library Tests

```json
{
  "stdin": "input string\n",                           // optional
  "lib_state_in": {                                    // defines initial state before running test
    "foo": 1,
    "bar": 2
  },
  "lib_state_out": {                                   // defines terminal state after running test
    "foo": 3,
    "bar": 4
  },
  "stdout": { "pattern": "ok\n", "is_regex": false },  // exact by default
  "stderr": { "pattern": "", "is_regex": false },      // exact by default
  "has_ub": "overflow"                                 // optional; if present, test is skipped
}
```

#### Examples
Define a test vector which provides no stdin, an initial state of `foo = 11`, and expects a return code of 0, an _exact_ stdout of `42\n`, no stderr, and a terminal state of `foo = 9`.
```json
{
  "stdout": {
    "pattern": "42\n"
  },
  "lib_state_in": {
    "foo": 11
  },
  "lib_state_out": {
    "foo": 9
  }
}
```

Define a test vector which will be skipped during automated testing. Additionally provide a note explaining why the test vector is being skipped.
```json
{
  "lib_state_in": {
    "foo": "Input string causing a buffer overflow\n"
  },
  "has_ub": "Buffer Overflow"
}
```
