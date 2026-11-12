// © 2026 Massachusetts Institute of Technology
// MIT License

use {
    crate::{cli::TopLevelOptions, CatastrophicError},
    serde::{Deserialize, Serialize},
    std::path::PathBuf,
};

/// Explicit directory paths for testing candidates and test vectors
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HarnessContext {
    /// Directory that holds test vectors named `test_vectors` or specified directly
    pub test_vector_dir: PathBuf,
    /// Direct root directory of the Rust project (if running Rust)
    pub rust_root_dir: Option<PathBuf>,
    /// Overrides `<rust_root_dir>/target/release` as the Rust build directory.
    /// Diverges from upstream; set only by test_infrastructure.
    #[serde(default)]
    pub rust_build_dir: Option<PathBuf>,
    /// Direct root directory of the C project (if running C)
    pub c_root_dir: Option<PathBuf>,
    /// Direct root directory of the runner harness crate (for library tests)
    pub runner_root_dir: Option<PathBuf>,
}

impl HarnessContext {
    /// Resolves explicit paths from parsed `TopLevelOptions`
    pub fn from_opts(opts: &TopLevelOptions) -> Result<Self, CatastrophicError> {
        let test_vector_dir = opts.test_vectors_dir.clone().ok_or_else(|| {
            CatastrophicError::str_to_err(
                "--test-vectors-dir (or --tests-root-dir) must be provided",
            )
        })?;

        Ok(Self {
            test_vector_dir,
            rust_root_dir: opts.rust_root_dir.clone(),
            rust_build_dir: opts.rust_build_dir.clone(),
            c_root_dir: opts.c_root_dir.clone(),
            runner_root_dir: opts.runner_root_dir.clone(),
        })
    }

    /// Returns the build directory.
    ///
    /// # Args
    /// `run_rust`: if we're looking for the Rust build directory or C.
    /// When `run_rust == true`, resolves `rust_build_dir` if set, else
    /// `<rust_root_dir>/target/release`.
    /// When `run_rust == false`, resolves `<c_root_dir>/build-ninja` if present, else `<c_root_dir>`.
    pub fn get_build_dir(&self, run_rust: bool) -> PathBuf {
        if run_rust {
            if let Some(b) = &self.rust_build_dir {
                b.clone()
            } else if let Some(r) = &self.rust_root_dir {
                r.join("target").join("release")
            } else {
                PathBuf::from("target").join("release")
            }
        } else if let Some(c) = &self.c_root_dir {
            if c.join("build-ninja").exists() {
                c.join("build-ninja")
            } else {
                c.clone()
            }
        } else {
            PathBuf::from("build-ninja")
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_from_opts_explicit_dirs() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let vectors = root.join("my_vectors");
        let rust_dir = root.join("my_rust");
        let c_dir = root.join("my_c");
        let runner_dir = root.join("my_runner");

        let args = [
            "--",
            "--test-vectors-dir",
            vectors.to_str().unwrap(),
            "--rust-root-dir",
            rust_dir.to_str().unwrap(),
            "--c-root-dir",
            c_dir.to_str().unwrap(),
            "--runner-root-dir",
            runner_dir.to_str().unwrap(),
            "bin",
        ];
        let opts = crate::cli::parse_args(&args).unwrap();
        let ctx = HarnessContext::from_opts(&opts).unwrap();

        assert_eq!(ctx.test_vector_dir, vectors);
        assert_eq!(ctx.rust_root_dir, Some(rust_dir.clone()));
        assert_eq!(ctx.c_root_dir, Some(c_dir.clone()));
        assert_eq!(ctx.runner_root_dir, Some(runner_dir));

        assert_eq!(ctx.get_build_dir(true), rust_dir.join("target").join("release"));
        assert_eq!(ctx.get_build_dir(false), c_dir);
    }

    #[test]
    fn test_rust_build_dir_overrides_target_release() {
        let temp = tempdir().unwrap();
        let root = temp.path();
        let rust_dir = root.join("my_rust");
        let build_dir = rust_dir.join("target").join("asan").join("release");
        let vectors = root.join("v");

        let args = [
            "--",
            "--test-vectors-dir",
            vectors.to_str().unwrap(),
            "--rust-root-dir",
            rust_dir.to_str().unwrap(),
            "--rust-build-dir",
            build_dir.to_str().unwrap(),
            "bin",
        ];
        let opts = crate::cli::parse_args(&args).unwrap();
        let ctx = HarnessContext::from_opts(&opts).unwrap();

        assert!(opts.rust);
        assert_eq!(ctx.get_build_dir(true), build_dir);
    }

    #[test]
    fn test_from_opts_missing_vectors_dir_fails() {
        let args = ["--", "bin"];
        let opts = crate::cli::parse_args(&args).unwrap();
        assert!(HarnessContext::from_opts(&opts).is_err());
    }
}
