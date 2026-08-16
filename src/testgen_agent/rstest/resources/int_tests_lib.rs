use gag::BufferRedirect;
use libloading::Library;
use regex::Regex;
use rstest::rstest;
use serde::Deserialize;
use std::fs;
use std::io::Read;
use std::path::PathBuf;

#[derive(Deserialize, Debug, PartialEq)]
struct TestVector {
    #[serde(default)]
    stdin: String,
    #[serde(default)]
    lib_state_in: Option<LibState>,
    #[serde(default)]
    lib_state_out: Option<LibState>,
    #[serde(default)]
    stdout: Option<OutputConfig>,
    #[serde(default)]
    stderr: Option<OutputConfig>,
    #[serde(default)]
    has_ub: Option<serde_json::Value>,
}

#[derive(Deserialize, Debug, PartialEq)]
struct LibState {
    //TODO: Define fields according to your library's state (e.g., returns: i32)
}

#[derive(Deserialize, Debug, PartialEq)]
struct OutputConfig {
    #[serde(default)]
    pattern: String,
    #[serde(default)]
    is_regex: bool,
}

fn get_library_path() -> PathBuf {
    if let Ok(override_path) = std::env::var("TEST_DRIVER_LIB") {
        PathBuf::from(override_path)
    } else {
        PathBuf::from("target/debug/lib{{crate_name}}.so")
    }
}

#[rstest]
fn test_lib_interface(#[files("tests/test_vectors/*.json")] path: PathBuf) {
    let json_content =
        fs::read_to_string(&path).unwrap_or_else(|_| panic!("Could not read file {:?}", path));
    let vector: TestVector = serde_json::from_str(&json_content)
        .unwrap_or_else(|_| panic!("Could not parse JSON in {:?}", path));

    if let Some(ref ub) = vector.has_ub {
        let is_ub = match ub {
            serde_json::Value::Bool(b) => *b,
            serde_json::Value::Number(n) => n.as_i64() != Some(0),
            serde_json::Value::String(s) => !s.is_empty(),
            serde_json::Value::Null => false,
            _ => true,
        };
        if is_ub {
            eprintln!("Skipping test due to UB: {:?}", ub);
            return;
        }
    }

    let lib_path = get_library_path();
    eprintln!("Running test {:?} with library: {:?}", path, lib_path);
    let lib = unsafe {
        Library::new(&lib_path)
            .unwrap_or_else(|e| panic!("Failed to load library {:?}: {}", lib_path, e))
    };

    // 1. Prepare IO capture
    let stdout_buf = vector
        .stdout
        .as_ref()
        .map(|_| BufferRedirect::stdout().unwrap());
    let stderr_buf = vector
        .stderr
        .as_ref()
        .map(|_| BufferRedirect::stderr().unwrap());

    // 2. Prepare the necessary lib state: expected, and under-process
    // let expected = vector.lib_state_out;

    // 3. Execute the unsafe FFI library call from the dynamically loaded library
    unsafe {
        // let func: libloading::Symbol<unsafe extern "C" fn(...) -> ...> =
        //     lib.get(b"some_function\0").expect("Symbol not found");
        // let _ret = func(...);
        todo!("Implement library FFI call in tests/int_tests.rs");
    }

    // 4. Verify standard output if specified
    if let (Some(mut buf), Some(config)) = (stdout_buf, vector.stdout) {
        let mut output = String::new();
        buf.read_to_string(&mut output).unwrap();
        drop(buf); // Release stdout
        if config.is_regex {
            let re = Regex::new(&config.pattern).unwrap();
            assert!(
                re.is_match(&output),
                "stdout regex mismatch in {:?}\nExpected match for: {}\nActual: {}",
                path,
                config.pattern,
                output
            );
        } else {
            assert_eq!(output, config.pattern, "stdout mismatch in {:?}", path);
        }
    }

    // 5. Verify standard error if specified
    if let (Some(mut buf), Some(config)) = (stderr_buf, vector.stderr) {
        let mut output = String::new();
        buf.read_to_string(&mut output).unwrap();
        drop(buf); // Release stderr
        if config.is_regex {
            let re = Regex::new(&config.pattern).unwrap();
            assert!(
                re.is_match(&output),
                "stderr regex mismatch in {:?}\nExpected match for: {}\nActual: {}",
                path,
                config.pattern,
                output
            );
        } else {
            assert_eq!(output, config.pattern, "stderr mismatch in {:?}", path);
        }
    }

    // 6. Verify the expected lib state with the found lib state
    // if let Some(expected_state) = expected {
    //     assert_eq!(
    //         actual,
    //         Some(expected_state),
    //         "\nTest Failed in file: {:?}\nReason: mismatch",
    //         path
    //     );
    // }
}
