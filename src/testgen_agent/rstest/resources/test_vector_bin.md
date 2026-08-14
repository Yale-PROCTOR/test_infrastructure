## Test Vector Schema (JSON)

### Executable Tests

```json
{
  "argv": ["--flag", "value"],                         // optional; appended after the driver path
  "stdin": "input string\n",                           // optional
  "rc": 0,                                             // optional; default 0
  "stdout": { "pattern": "ok\n", "is_regex": false },  // exact by default
  "stderr": { "pattern": "", "is_regex": false },      // exact by default
  "has_ub": "overflow"                                 // optional; if present, test is skipped
}
```

### Examples

Define a test vector which provides a single argument (`"10"`), no stdin, and expects a return code of 0, an _exact_ stdout of `42\n`, and no stderr.
```json
{
  "argv": ["10"],
  "stdout": { "pattern": "42\n" },
  "stderr": { "pattern": "" }
}
```

Define a test vector which provides no arguments, no stdin, and expects a return code of 0, any stdout of matching the regex `^result: [0-9]+\\n`, and no stderr.
```json
{
  "stdout": { "pattern": "^result: [0-9]+\\n$", "is_regex": true },
  "stderr": { "pattern": "" }
}
```

Define a test vector which will be skipped during automated testing. Additionally provide a note explaining why the test vector is being skipped.
```json
{
  "stdin": "input string causing a buffer overflow\n",
  "has_ub": "Buffer Overflow"
}
```
