use assert_cmd::Command;
use predicates::prelude::predicate;
use rstest::rstest;
use std::path::PathBuf;

#[derive(serde::Deserialize)]
struct TestVector {
    #[serde(default)]
    argv: Vec<String>,
    #[serde(default)]
    stdin: String,
    #[serde(default)]
    rc: i32,
    #[serde(default)]
    stdout: Option<OutputConfig>,
    #[serde(default)]
    stderr: Option<OutputConfig>,
    #[serde(default)]
    has_ub: Option<serde_json::Value>,
}

#[derive(serde::Deserialize)]
struct OutputConfig {
    #[serde(default)]
    pattern: String,
    #[serde(default)]
    is_regex: bool,
}

#[rstest]
fn test_from_json(#[files("tests/test_vectors/**/*.json")] path: PathBuf) {
    let json_content = std::fs::read_to_string(&path).expect("Failed to read file");
    let test_case: TestVector = serde_json::from_str(&json_content).expect("Invalid JSON format");

    if let Some(ref ub) = test_case.has_ub {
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

    let (mut cmd, target_desc) = if let Ok(bin_path) = std::env::var("TEST_DRIVER_BIN") {
        (Command::new(&bin_path), bin_path)
    } else {
        let cmd_name = env!("CARGO_PKG_NAME");
        let c = Command::cargo_bin(cmd_name).unwrap();
        let p = format!("{:?}", c.get_program());
        (c, p)
    };
    if let Ok(prof) = std::env::var("LLVM_PROFILE_FILE") {
        cmd.env("LLVM_PROFILE_FILE", prof);
    }
    eprintln!("Running test {:?} with binary: {}", path, target_desc);

    let vector_dir = path.parent().unwrap();
    let setup_script = vector_dir.join("setup");
    let working_dir = if setup_script.exists() {
        let temp_dir = std::env::temp_dir();
        let unique_name = format!(
            "wdf_{}_{}",
            std::process::id(),
            path.file_stem().unwrap().to_string_lossy()
        );
        let wdf_path = temp_dir.join(unique_name);
        let status = std::process::Command::new("sh")
            .arg(&setup_script)
            .env("WORKING_DIR_FILE", &wdf_path)
            .status()
            .expect("Failed to execute setup script");
        assert!(status.success(), "Setup script failed for {:?}", path);
        let target_dir = std::fs::read_to_string(&wdf_path)
            .expect("Failed to read WORKING_DIR_FILE")
            .trim()
            .to_string();
        let _ = std::fs::remove_file(&wdf_path);
        std::path::PathBuf::from(target_dir)
    } else {
        vector_dir.to_path_buf()
    };
    cmd.current_dir(&working_dir);

    cmd.args(&test_case.argv).write_stdin(test_case.stdin);

    let mut assert = cmd.assert();

    if test_case.rc == 0 {
        assert = assert.success();
    } else {
        assert = assert.code(test_case.rc);
    }

    if let Some(stdout) = test_case.stdout {
        assert = if stdout.is_regex {
            assert.stdout(predicate::str::is_match(stdout.pattern).unwrap())
        } else {
            assert.stdout(predicate::str::diff(stdout.pattern))
        };
    }

    if let Some(stderr) = test_case.stderr {
        if stderr.is_regex {
            assert.stderr(predicate::str::is_match(stderr.pattern).unwrap())
        } else {
            assert.stderr(predicate::str::diff(stderr.pattern))
        };
    }
}
