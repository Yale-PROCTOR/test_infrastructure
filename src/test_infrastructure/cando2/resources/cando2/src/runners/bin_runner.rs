// © 2026 Massachusetts Institute of Technology
// MIT License

use crate::{
    bench::{BenchError, BenchInfo},
    cli::{self, BinOptions},
    log,
    runner::RunAllTestResult,
    runners::runner::{self, parse_exit_status, CommonOutput, Runner, TestOutcome},
    test_vector::Output,
    CandoError, CatastrophicError, HarnessContext, LogLevel, RunnableState, TestVector,
};
use serde::{de::DeserializeOwned, Serialize};
use std::{
    collections::HashMap,
    fmt::Debug,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, ExitStatus, Stdio},
    time::Duration,
};
use wait_timeout::ChildExt;

/// Main entrypoint for running a binary test
///
/// We return all of the results to make testing easier
pub fn conduct_bin(raw_args: &[&str]) -> Result<RunAllTestResult<(), ()>, CandoError> {
    let opts = cli::parse_args(&raw_args)?;
    let context = HarnessContext::from_opts(&opts)?;
    log::set_log_level(opts.log_level);
    log!(LogLevel::VERBOSE, "Using context: {:?}", context);

    match opts.subcommand {
        cli::TopLevelSubcommand::Lib(_) => Err(CandoError::usage_err(
            "Running cando like this should only be used for binary tests",
        )),
        cli::TopLevelSubcommand::Bin(bopts) => {
            let bin_runner = BinRunner::new(bopts, context.clone(), opts.rust)?;
            let res = runner::run_all_tests::<(), ()>(
                &context.test_vector_dir,
                opts.vectors,
                bin_runner,
                opts.write_json,
                false,
                opts.timeout,
                opts.bench,
                opts.complete_vectors,
                opts.output.as_deref(),
            )?;
            res.output_report(opts.output)?;
            Ok(res)
        }
    }
}

pub struct BinRunner {
    bin_path: PathBuf,
}

impl BinRunner {
    /// Creates instance of `BinRunner`
    ///
    /// Fails if the given binary path doesn't exist
    pub fn new(
        bin_opts: BinOptions,
        context: HarnessContext,
        run_rust: bool,
    ) -> Result<Self, CandoError> {
        let bin_path = get_bin_path(&bin_opts.name, run_rust, &context)?;
        Ok(Self { bin_path })
    }
}

/// Parses the exit status from the binary runner to determine if a failure occurred
fn check_rc<
    S: RunnableState<E> + Clone + PartialEq + PartialEq<E>,
    E: DeserializeOwned + Serialize + Clone + Debug,
>(
    exit_status: ExitStatus,
    expected_rc: Option<i32>,
    common_out: CommonOutput,
) -> Result<TestOutcome<S, E>, CatastrophicError> {
    // If we get an error from parsing the exit status turn it into an Ok variable and
    // propgate because checking the return code doesn't make sense
    let got_rc = match parse_exit_status::<S, E>(exit_status, common_out.clone()) {
        Ok(code) => code,
        Err(res) => return Ok(res),
    };

    // Now just check if rc is correct then pass stdout/err to caller
    // We just need to check if the rc is right then pass stdout/err to the caller
    let expected_rc = expected_rc.unwrap_or(0);

    if got_rc != expected_rc {
        let diff = String::from(format!(
            "Return code mismatch. Expected: {}, Got: {}",
            expected_rc, got_rc,
        ));
        Ok(TestOutcome::VectorComparisonFailed {
            diff,
            common_out: common_out,
        })
    } else {
        Ok(TestOutcome::Pass(common_out))
    }
}

impl<
        S: RunnableState<E> + Clone + PartialEq + PartialEq<E>,
        E: DeserializeOwned + Serialize + Clone + Debug,
    > Runner<S, E> for BinRunner
{
    fn run(
        &self,
        test_vector: Option<&TestVector<S, E>>,
        timeout: Option<u64>,
        bench_info: BenchInfo,
    ) -> Result<TestOutcome<S, E>, CatastrophicError> {
        match test_vector {
            None => Err(CatastrophicError::str_to_err(
                "Binary tests currently don't support generating test vectors similar to library tests",
            )),
            Some(vector) => {
                let output = fork_and_run(
                    &self.bin_path,
                    &vector.argv,
                    &vector.stdin,
                    &vector.env,
                    timeout,
                    &bench_info,
                )?;

                if output.timed_out {
                    return Ok(TestOutcome::Timeout(output.common_out));
                }
                let bench_info_json = match bench_info.to_json() {
                    Ok(bench_info_json) => bench_info_json,
                    Err(BenchError::BenchFail(message)) => {
                        return Ok(TestOutcome::BenchFail(message));
                    }
                    Err(BenchError::Internal(err)) => return Err(err),
                };
                if let Some(bench_info_json) = bench_info_json {
                    return Ok(TestOutcome::Benchmark(bench_info_json));
                }

                if vector.should_complete() {
                    let got_rc = match parse_exit_status::<S, E>(output.exit_status, output.common_out.clone()) {
                        Ok(code) => code,
                        Err(res) => return Ok(res),
                    };

                    let mut completed_vec = (*vector).clone();
                    completed_vec.rc = Some(got_rc);
                    if !completed_vec.stdout.as_ref().is_some_and(|o| o.is_regex == Some(true)) {
                        completed_vec.stdout = Some(Output {
                            pattern: output.common_out.stdout.clone(),
                            is_regex: None,
                        });
                    }
                    if !completed_vec.stderr.as_ref().is_some_and(|o| o.is_regex == Some(true)) {
                        completed_vec.stderr = Some(Output {
                            pattern: output.common_out.stderr.clone(),
                            is_regex: None,
                        });
                    }
                    completed_vec.auto_complete = None;

                    Ok(TestOutcome::Completed(Box::new(completed_vec), output.common_out))
                } else {
                    check_rc(output.exit_status, vector.rc, output.common_out)
                }
            }
        }
    }
}

#[derive(Debug)]
struct BinRunOutput {
    exit_status: ExitStatus,
    common_out: CommonOutput,
    timed_out: bool,
}

/// Run `bin` in a subprocess
fn fork_and_run(
    bin: &Path,
    argv: &Option<Vec<String>>,
    stdin: &Option<String>,
    env: &Option<HashMap<String, String>>,
    timeout: Option<u64>,
    bench_info: &BenchInfo,
) -> Result<BinRunOutput, CatastrophicError> {
    let mut cmd = match bench_info.get_bench_wrapper() {
        Some(mut c) => {
            c.arg(bin);
            c
        }
        None => Command::new(bin),
    };

    if let Some(args) = argv {
        cmd.args(args);
    }
    log!(LogLevel::VERBOSE, "Running subprocess: {:?}", cmd);

    let cmd = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(env) = env {
        cmd.envs(env);
    }

    let mut child = match cmd.spawn() {
        Ok(child) => child,
        Err(err) => match bench_info.map_spawn_io_error(&err) {
            Some(BenchError::Internal(err)) => return Err(err),
            Some(BenchError::BenchFail(message)) => {
                return Err(CatastrophicError::str_to_err(&message));
            }
            None => return Err(err.into()),
        },
    };

    // Write to stdin
    if let Some(s) = stdin {
        let mut stdin_handle = child.stdin.take().ok_or_else(|| {
            CatastrophicError::str_to_err("Couldn't get stdin handle for child process")
        })?;
        stdin_handle.write_all(s.as_bytes())?;
    }

    // Kill the child after the set timeout if it isn't done yet
    let timed_out = if let Some(timeout) = timeout {
        match child.wait_timeout(Duration::from_secs(timeout))? {
            Some(_) => false,
            None => {
                child.kill()?;
                true
            }
        }
    } else {
        false
    };

    let output = child.wait_with_output()?;
    let stdout = String::from_utf8(output.stdout)?;
    let stderr = String::from_utf8(output.stderr)?;

    Ok(BinRunOutput {
        exit_status: output.status,
        common_out: CommonOutput { stdout, stderr },
        timed_out,
    })
}

/// Check whether a file is a candidate executable (filtering out shared libs,
/// intermediate build artifacts, debug metadata, etc.)
fn is_candidate_executable(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    let fname = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
    if fname.ends_with(".so")
        || fname.ends_with(".dylib")
        || fname.ends_with(".d")
        || fname.ends_with(".rlib")
        || fname.ends_with(".a")
        || fname.ends_with(".json")
        || fname.ends_with(".tag")
        || fname.starts_with('.')
    {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Ok(metadata) = path.metadata() {
            return metadata.permissions().mode() & 0o111 != 0;
        }
        false
    }
    #[cfg(not(unix))]
    {
        true
    }
}

/// Discover candidate binary from Cargo.toml manifest entries ([[bin]] or [package])
fn find_bin_from_cargo_manifest(context: &HarnessContext, build_dir: &Path) -> Option<PathBuf> {
    let root = context.rust_root_dir.as_ref()?;
    let cargo_path = root.join("Cargo.toml");

    let content = std::fs::read_to_string(&cargo_path).ok()?;
    let value = content.parse::<toml::Value>().ok()?;

    // Check [[bin]] name entries
    if let Some(bins) = value.get("bin").and_then(|b| b.as_array()) {
        for bin in bins {
            if let Some(bin_name) = bin.get("name").and_then(|n| n.as_str()) {
                let candidate = build_dir.join(bin_name);
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }

    // Check [package] name
    if let Some(pkg_name) =
        value.get("package").and_then(|p| p.get("name")).and_then(|n| n.as_str())
    {
        let candidate = build_dir.join(pkg_name);
        if candidate.is_file() {
            return Some(candidate);
        }
        let candidate_underscore = build_dir.join(pkg_name.replace('-', "_"));
        if candidate_underscore.is_file() {
            return Some(candidate_underscore);
        }
    }

    None
}

/// Scan build_dir for regular executable files, resolving if exactly one candidate exists
fn find_single_executable_in_dir(build_dir: &Path) -> Option<PathBuf> {
    if !build_dir.is_dir() {
        return None;
    }
    let entries = std::fs::read_dir(build_dir).ok()?;
    let mut exec_candidates = Vec::new();
    for entry in entries.flatten() {
        let p = entry.path();
        if is_candidate_executable(&p) {
            exec_candidates.push(p);
        }
    }
    if exec_candidates.len() == 1 {
        Some(exec_candidates.remove(0))
    } else {
        None
    }
}

/// Get's the full path to the binary to be run
///
/// # Args
///
/// `name`: name of the binary to test. If absolute then just returns that, otherwise return path
/// of `name` relative to appropriate build directory
/// `run_rust`: if we're looking for the Rust or C build directory
/// `context`: path context
///
/// # Returns
///
/// The full path, or `Err(CandoError::ArtifactNotFound)` if the full path doesn't exit
fn get_bin_path(
    name: &str,
    run_rust: bool,
    context: &HarnessContext,
) -> Result<PathBuf, CandoError> {
    let path = Path::new(name);
    let build_dir = context.get_build_dir(run_rust);
    let new_path = if path.is_absolute() {
        path.to_path_buf()
    } else {
        build_dir.join(path)
    };

    if new_path.exists() {
        return Ok(new_path);
    }

    if run_rust {
        if let Some(candidate) = find_bin_from_cargo_manifest(context, &build_dir) {
            return Ok(candidate);
        }
    }

    if let Some(candidate) = find_single_executable_in_dir(&build_dir) {
        return Ok(candidate);
    }

    let path_str = new_path
        .to_str()
        .ok_or_else(|| CandoError::str_to_err("Couldn't convert binary PathBuf to str"))?;
    Err(CandoError::ArtifactNotFound(path_str.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::File;
    #[cfg(unix)]
    use std::os::unix::fs::PermissionsExt;
    use tempfile::tempdir;

    #[test]
    fn test_get_bin_path_exact_match() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let release_dir = root.join("target").join("release");
        std::fs::create_dir_all(&release_dir).unwrap();

        let driver_path = release_dir.join("driver");
        File::create(&driver_path).unwrap();

        let ctx = HarnessContext {
            test_vector_dir: root.join("test_vectors"),
            rust_root_dir: Some(root.to_path_buf()),
            rust_build_dir: None,
            c_root_dir: None,
            runner_root_dir: None,
        };

        let resolved = get_bin_path("driver", true, &ctx).unwrap();
        assert_eq!(resolved, driver_path);
    }

    #[test]
    fn test_get_bin_path_from_cargo_toml_bin() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let release_dir = root.join("target").join("release");
        std::fs::create_dir_all(&release_dir).unwrap();

        let bin_path = release_dir.join("my_cli");
        File::create(&bin_path).unwrap();

        let cargo_toml = root.join("Cargo.toml");
        std::fs::write(
            &cargo_toml,
            r#"
            [package]
            name = "my_pkg"
            version = "0.1.0"
            [[bin]]
            name = "my_cli"
            "#,
        )
        .unwrap();

        let ctx = HarnessContext {
            test_vector_dir: root.join("test_vectors"),
            rust_root_dir: Some(root.to_path_buf()),
            rust_build_dir: None,
            c_root_dir: None,
            runner_root_dir: None,
        };

        // Looking for default "driver", but Cargo.toml specifies [[bin]] name = "my_cli"
        let resolved = get_bin_path("driver", true, &ctx).unwrap();
        assert_eq!(resolved, bin_path);
    }

    #[test]
    fn test_get_bin_path_from_cargo_toml_package() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let release_dir = root.join("target").join("release");
        std::fs::create_dir_all(&release_dir).unwrap();

        let bin_path = release_dir.join("git2_cli");
        File::create(&bin_path).unwrap();

        let cargo_toml = root.join("Cargo.toml");
        std::fs::write(
            &cargo_toml,
            r#"
            [package]
            name = "git2-cli"
            version = "0.1.0"
            "#,
        )
        .unwrap();

        let ctx = HarnessContext {
            test_vector_dir: root.join("test_vectors"),
            rust_root_dir: Some(root.to_path_buf()),
            rust_build_dir: None,
            c_root_dir: None,
            runner_root_dir: None,
        };

        let resolved = get_bin_path("driver", true, &ctx).unwrap();
        assert_eq!(resolved, bin_path);
    }

    #[test]
    fn test_get_bin_path_from_single_executable_scan() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let release_dir = root.join("target").join("release");
        std::fs::create_dir_all(&release_dir).unwrap();

        let custom_bin = release_dir.join("custom_app");
        let f = File::create(&custom_bin).unwrap();
        #[cfg(unix)]
        {
            let mut perms = f.metadata().unwrap().permissions();
            perms.set_mode(0o755);
            f.set_permissions(perms).unwrap();
        }

        // Also add non-executable / ignore files
        File::create(release_dir.join("custom_app.d")).unwrap();
        File::create(release_dir.join("libcustom.so")).unwrap();

        let ctx = HarnessContext {
            test_vector_dir: root.join("test_vectors"),
            rust_root_dir: Some(root.to_path_buf()),
            rust_build_dir: None,
            c_root_dir: None,
            runner_root_dir: None,
        };

        let resolved = get_bin_path("driver", true, &ctx).unwrap();
        assert_eq!(resolved, custom_bin);
    }

    #[test]
    fn test_get_bin_path_not_found() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let release_dir = root.join("target").join("release");
        std::fs::create_dir_all(&release_dir).unwrap();

        let ctx = HarnessContext {
            test_vector_dir: root.join("test_vectors"),
            rust_root_dir: Some(root.to_path_buf()),
            rust_build_dir: None,
            c_root_dir: None,
            runner_root_dir: None,
        };

        let err = get_bin_path("driver", true, &ctx).unwrap_err();
        match err {
            CandoError::ArtifactNotFound(_) => {}
            other => panic!("Expected ArtifactNotFound, got: {:?}", other),
        }
    }
}
