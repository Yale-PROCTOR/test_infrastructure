// © 2026 Massachusetts Institute of Technology
// MIT License

use {
    crate::CatastrophicError,
    std::{env, ffi::OsStr, path::PathBuf},
};

/// Directory structure information for where the `harness!` macro is used
#[derive(Debug, Clone)]
pub struct HarnessContext {
    /// The root directory that holds all test case information (e.g., `001_helloworld` or
    /// `001_helloworld_lib`)
    pub test_root_dir: PathBuf,
    /// Directory that holds the C test case. Named `test_case` relative to `test_root_dir`
    pub test_case_dir: PathBuf,
    /// Directory that holds test vectors named `test_vectors` relative to `test_root_dir`
    pub test_vector_dir: PathBuf,
}

impl HarnessContext {
    /// Looks for the appropriate paths for a test case relative to the given `test_root_dir`
    /// if specified otherwise in the current directory
    pub fn discover(test_root_dir: Option<PathBuf>) -> Result<Self, CatastrophicError> {
        let test_root_dir = Self::test_root_dir(test_root_dir)?;
        let test_case_dir = test_root_dir.join("test_case");
        let test_vector_dir = if test_root_dir.join("test_vectors").exists() {
            test_root_dir.join("test_vectors")
        } else if test_root_dir.join("tests").join("test_vectors").exists() {
            test_root_dir.join("tests").join("test_vectors")
        } else {
            test_root_dir.join("test_vectors")
        };

        Ok(Self {
            test_root_dir,
            test_case_dir,
            test_vector_dir,
        })
    }

    fn test_root_dir(test_root_dir: Option<PathBuf>) -> Result<PathBuf, CatastrophicError> {
        let test_root_dir = match test_root_dir {
            Some(p) => return Ok(p),
            None => env::current_dir()?,
        };

        // When running integration tests we need to be able to find the path to the
        // example test cases. So we'll use the precesence of the `CANDO_TESTS` environment
        // variable that's set by the tests to do that
        if env::var("CANDO_TESTS").is_ok() {
            Ok(test_root_dir
                .join("tests")
                .join("test_data")
                .join("mock_candidate_lib"))
        } else if cfg!(fuzzing) || test_root_dir.file_name() == Some(OsStr::new("runner")) {
            // If we're fuzzing or in `runner` then we're running a library test and need to
            // get the parent directory to be in the test_case_root
            Ok(test_root_dir
                .parent()
                .ok_or_else(|| {
                    CatastrophicError::str_to_err("Couldn't get parent directory of `manifest_dir`")
                })?
                .to_path_buf())
        } else {
            // Any other case the user has specified a test_case_root so just use that
            Ok(test_root_dir)
        }
    }

    /// Returns the build directory.
    ///
    /// # Args
    ///
    /// `run_rust`: if we're looking for the Rust build directory or C.
    /// When `run_rust == true`, this resolves `<test_root_dir>/translated_rust/target/release`
    /// if present, or falls back to `<test_root_dir>/target/release` for standalone projects.
    /// Otherwise `<test_root_dir>/build-ninja`.
    pub fn get_build_dir(&self, run_rust: bool) -> PathBuf {
        if run_rust {
            let tr_build = self
                .test_root_dir
                .join("translated_rust")
                .join("target")
                .join("release");
            if tr_build.exists() {
                tr_build
            } else if self.test_root_dir.join("target").join("release").exists() {
                self.test_root_dir.join("target").join("release")
            } else if self.test_root_dir.join("translated_rust").exists() {
                tr_build
            } else {
                self.test_root_dir.join("target").join("release")
            }
        } else {
            self.test_root_dir.join("build-ninja")
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_discover_vector_dir_fallbacks() {
        let temp = tempdir().unwrap();
        let root = temp.path();

        // Neither exists -> defaults to test_vectors
        let ctx = HarnessContext::discover(Some(root.to_path_buf())).unwrap();
        assert_eq!(ctx.test_vector_dir, root.join("test_vectors"));

        // tests/test_vectors exists
        let tests_vec = root.join("tests").join("test_vectors");
        std::fs::create_dir_all(&tests_vec).unwrap();
        let ctx = HarnessContext::discover(Some(root.to_path_buf())).unwrap();
        assert_eq!(ctx.test_vector_dir, tests_vec);

        // test_vectors also exists -> takes precedence
        let direct_vec = root.join("test_vectors");
        std::fs::create_dir_all(&direct_vec).unwrap();
        let ctx = HarnessContext::discover(Some(root.to_path_buf())).unwrap();
        assert_eq!(ctx.test_vector_dir, direct_vec);
    }

    #[test]
    fn test_get_build_dir_fallbacks() {
        let temp = tempdir().unwrap();
        let root = temp.path();

        let ctx = HarnessContext {
            test_root_dir: root.to_path_buf(),
            test_case_dir: root.join("test_case"),
            test_vector_dir: root.join("test_vectors"),
        };

        // Standalone project: target/release exists
        let standalone_rel = root.join("target").join("release");
        std::fs::create_dir_all(&standalone_rel).unwrap();
        assert_eq!(ctx.get_build_dir(true), standalone_rel);

        // Benchmark project: translated_rust/target/release exists
        let tr_rel = root.join("translated_rust").join("target").join("release");
        std::fs::create_dir_all(&tr_rel).unwrap();
        assert_eq!(ctx.get_build_dir(true), tr_rel);

        // C build dir
        assert_eq!(ctx.get_build_dir(false), root.join("build-ninja"));
    }
}
