// © 2026 Massachusetts Institute of Technology
// MIT License

use {
    crate::{CatastrophicError, log, log::LogLevel},
    serde::{self, Deserialize, Deserializer, Serialize, de::DeserializeOwned},
    serde_json::from_str,
    std::{collections::HashMap, fmt::Debug, fs, path::Path},
};

/// Need a custom deserializer for `has_ub` because some of the binary tests have numbered fields
/// while others have string fields. So we just deserialize it to a `bool` if it's present and
/// ignore any value (the corpus stores the reason for the UB there, e.g. `"Buffer Overflow"`)
fn deserialize_has_ub<'de, D>(deserializer: D) -> Result<bool, D::Error>
where
    D: Deserializer<'de>,
{
    Ok(serde_json::Value::deserialize(deserializer).is_ok())
}

/// This type represents a single test vector defined in a JSON file.
/// `S` and `E` are types for the state as defined in the `harness!` macro inside `lib.rs`. These
/// are not relevant for binary tests and can be passed as `()`
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
#[serde(crate = "self::serde", deny_unknown_fields)]
pub struct TestVector<S, E: Serialize> {
    /// Options used for BOTH library and binary tests
    /// Data to pipe to the candidate over stdin
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stdin: Option<String>,
    /// The contents of stdout
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stdout: Option<Output>,
    /// The contents of stderr
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stderr: Option<Output>,
    /// Environment variables to pass to the candidate
    #[serde(skip_serializing_if = "Option::is_none")]
    pub env: Option<HashMap<String, String>>,
    /// Whether or not the test vector deliberately exhibits UB.
    #[serde(
        default,
        deserialize_with = "deserialize_has_ub",
        skip_serializing_if = "std::ops::Not::not"
    )]
    pub has_ub: bool,
    /// Freeform string for test-specific comments, unused by test runner
    #[serde(skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,

    /// Options used ONLY for binary tests
    /// Arguments to `main`
    #[serde(skip_serializing_if = "Option::is_none")]
    pub argv: Option<Vec<String>>,
    /// Return code
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rc: Option<i32>,

    /// Options used ONLY for library tests
    /// State before invoked the symbol
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lib_state_in: Option<S>,
    /// State after invoked the symbol
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lib_state_out: Option<E>,

    /// Ephemeral directive: if present, execute candidate and record outputs.
    /// Stripped before writing back to disk.
    #[serde(
        default,
        rename = "_auto_complete",
        alias = "auto_complete",
        alias = "_complete",
        skip_serializing_if = "Option::is_none"
    )]
    pub auto_complete: Option<bool>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq)]
#[serde(crate = "self::serde", deny_unknown_fields)]
pub struct Output {
    /// Output pattern expected
    pub pattern: String,
    /// When true, indicates that the `pattern` field should be compiled as a regex instead
    /// of used for a direct string comparison
    #[serde(skip_serializing_if = "Option::is_none")]
    pub is_regex: Option<bool>,
}

impl<S, E> TestVector<S, E>
where
    S: DeserializeOwned + Serialize + Clone + PartialEq<E>,
    E: DeserializeOwned + Serialize + Clone,
{
    /// Instantiates `TestVector` from `json`
    pub fn from_json(json: &str) -> Result<Self, CatastrophicError> {
        Ok(from_str(json)?)
    }

    /// Instantiates `TestVector` from an arbitrary path
    ///
    /// # Returns
    ///
    /// JSON deserialized contents of `path` or None if there was nothing in the file
    pub fn from_file<T: AsRef<Path> + Debug>(path: T) -> Result<Option<Self>, CatastrophicError> {
        let json = std::fs::read_to_string(&path)?;
        if json.is_empty() {
            log!(LogLevel::VERBOSE, "{:?} is empty. Skipping...", path);
            Ok(None)
        } else {
            log!(LogLevel::VERBOSE, "From {:?} got JSON: {:#?}", path, json);
            Ok(Some(Self::from_json(&json)?))
        }
    }

    /// Converts `TestVector` representation to JSON formatted `String`
    pub fn to_json(&self, pretty_print: bool) -> Result<String, CatastrophicError> {
        if pretty_print {
            Ok(serde_json::to_string_pretty(&self)?)
        } else {
            Ok(serde_json::to_string(&self)?)
        }
    }

    /// Instantiates `TestVector` from `filename` relative to `test_vector_dir`
    ///
    /// # Returns
    ///
    /// JSON deserialized contents of given `filename` or None if there was nothing in the file
    pub fn from_test_vector_dir(
        test_vector_dir: &Path,
        filename: &Path,
    ) -> Result<Option<Self>, CatastrophicError> {
        Ok(Self::from_file(test_vector_dir.join(filename))?)
    }

    /// Instantiates HashMap of `TestVector`s from all files within `test_vector_dir`
    pub fn load_all(test_vector_dir: &Path) -> Result<HashMap<String, Self>, CatastrophicError> {
        let mut tcs = HashMap::new();

        for entry in std::fs::read_dir(test_vector_dir)? {
            let path = entry?.path();

            if let Some(ext) = path.extension()
                && ext.eq_ignore_ascii_case("json")
            {
                let file_name = path
                    .file_name()
                    .ok_or_else(|| CatastrophicError::str_to_err("Couldn't get filename"))?
                    .to_str()
                    .ok_or_else(|| CatastrophicError::str_to_err("Couldn't convert OsStr to &str"))?
                    .to_string();
                if let Some(tc) = Self::from_file(&path)? {
                    tcs.insert(file_name, tc);
                }
            }
        }
        Ok(tcs)
    }

    /// Loads all the specified `vector_names`.
    /// If they're qualified (either / or ./) then use that, otherwise they're relative to
    /// `test_vector_dir`.
    /// If `vector_names` is empty then loads all test vectors in `test_vector_dir`
    ///
    /// # Returns
    ///
    /// Ok(vectors): a map where the key is the name of the vector, and the value is it's
    /// serialized representation
    pub fn load_vectors(
        test_vector_dir: &Path,
        vector_names: Vec<String>,
    ) -> Result<HashMap<String, Self>, CatastrophicError> {
        if vector_names.is_empty() {
            Self::load_all(test_vector_dir)
        } else {
            let mut vectors = HashMap::new();
            for name in vector_names {
                let path = Path::new(&name);

                let vector = if path.is_absolute() {
                    Self::from_file(path)
                } else if path.starts_with("./") {
                    Self::from_file(path)
                } else {
                    Self::from_test_vector_dir(test_vector_dir, path)
                }?;

                if let Some(v) = vector {
                    vectors.insert(name, v);
                }
            }
            Ok(vectors)
        }
    }

    /// Write the test vector (`self`) to given `filename` relative to `test_vector_dir`
    pub fn write_to_vector_dir(
        &self,
        test_vector_dir: &Path,
        filename: &str,
    ) -> Result<(), CatastrophicError> {
        let full_path = test_vector_dir.join(filename);
        let json_str = self.to_json(true)?;
        Ok(fs::write(full_path, &json_str)?)
    }

    /// Loads a copy of the lib state.
    ///
    /// Once loaded, it can be run run via the `run` method on `State`.
    /// The copy here ensures that running the test does not
    /// unintentionally mutate this `TestVector`.
    pub fn lib_state(&self) -> Result<S, CatastrophicError> {
        Ok(self
            .lib_state_in
            .clone()
            .ok_or_else(|| CatastrophicError::str_to_err("Couldn't get copy of `lib_state`"))?)
    }

    /// Checks if this vector qualifies for output completion under explicit or implicit draft rules.
    pub fn should_complete(&self) -> bool {
        if let Some(ac) = self.auto_complete {
            return ac;
        }

        // Check if placeholder or empty: non-empty inputs required
        let has_bin_inputs = self.argv.as_ref().is_some_and(|a| !a.is_empty())
            || self.stdin.as_ref().is_some_and(|s| !s.is_empty());
        let has_lib_inputs = self.lib_state_in.is_some();

        if !has_bin_inputs && !has_lib_inputs {
            return false;
        }

        // Check if outputs are completely missing
        let bin_outputs_missing = self.rc.is_none() && self.stdout.is_none() && self.stderr.is_none();
        let lib_outputs_missing = self.lib_state_out.is_none();

        if has_bin_inputs && bin_outputs_missing {
            return true;
        }
        if has_lib_inputs && lib_outputs_missing {
            return true;
        }

        false
    }

    /// Uses `PartialEq` implementation for `State` and `ExpectedState` in the `harness!` macro to
    /// determine equality of the expected and got output states
    pub fn equals_expected(&self, state: &S) -> Result<bool, CatastrophicError> {
        let Some(ref expected_out) = self.lib_state_out else {
            return Ok(false);
        };
        Ok(*state == *expected_out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_deserialize_auto_complete_canonical() {
        let json_str = r#"{"argv": ["-v"], "_auto_complete": true}"#;
        let vec: TestVector<(), ()> = TestVector::from_json(json_str).unwrap();
        assert_eq!(vec.auto_complete, Some(true));
        assert!(vec.should_complete());
    }

    #[test]
    fn test_deserialize_auto_complete_aliases() {
        let json_str1 = r#"{"argv": ["-v"], "auto_complete": true}"#;
        let vec1: TestVector<(), ()> = TestVector::from_json(json_str1).unwrap();
        assert_eq!(vec1.auto_complete, Some(true));
        assert!(vec1.should_complete());

        let json_str2 = r#"{"argv": ["-v"], "_complete": true}"#;
        let vec2: TestVector<(), ()> = TestVector::from_json(json_str2).unwrap();
        assert_eq!(vec2.auto_complete, Some(true));
        assert!(vec2.should_complete());
    }

    #[test]
    fn test_serialize_strips_auto_complete() {
        let json_str = r#"{"argv": ["-v"], "_auto_complete": true}"#;
        let mut vec: TestVector<(), ()> = TestVector::from_json(json_str).unwrap();
        assert_eq!(vec.auto_complete, Some(true));

        // When sealed/cleared, it must be stripped from JSON
        vec.auto_complete = None;
        let serialized = vec.to_json(false).unwrap();
        assert!(!serialized.contains("_auto_complete"));
        assert!(!serialized.contains("auto_complete"));
    }

    #[test]
    fn test_should_complete_implicit_draft() {
        // Binary draft: inputs present, outputs omitted
        let json_str = r#"{"argv": ["--version"]}"#;
        let vec: TestVector<(), ()> = TestVector::from_json(json_str).unwrap();
        assert_eq!(vec.auto_complete, None);
        assert!(vec.should_complete());
    }

    #[test]
    fn test_should_complete_sealed_vector() {
        // Sealed vector: inputs and outputs present, no _auto_complete directive
        let json_str = r#"{"argv": ["--version"], "rc": 0, "stdout": {"pattern": "v1"}}"#;
        let vec: TestVector<(), ()> = TestVector::from_json(json_str).unwrap();
        assert_eq!(vec.auto_complete, None);
        assert!(!vec.should_complete());
    }

    #[test]
    fn test_should_complete_placeholder_skipped() {
        // Scaffolding placeholder: empty inputs, placeholder pattern -> must NOT complete
        let json_str = r#"{"argv": [], "stdin": "", "rc": 0, "stdout": {"pattern": "TODO_EXPECTED_OUTPUT"}}"#;
        let vec: TestVector<(), ()> = TestVector::from_json(json_str).unwrap();
        assert!(!vec.should_complete());
    }

    #[test]
    fn test_deserialize_has_ub() {
        // As in the corpus's cando2: present means UB, whatever the value.
        for json in [
            r#"{"has_ub": "index -1 out of bounds"}"#,
            r#"{"has_ub": "Buffer Overflow"}"#,
            r#"{"has_ub": true}"#,
            r#"{"has_ub": 1}"#,
            r#"{"has_ub": "1"}"#,
            r#"{"has_ub": "yes"}"#,
            r#"{"has_ub": false}"#,
            r#"{"has_ub": 0}"#,
            r#"{"has_ub": ""}"#,
            r#"{"has_ub": "false"}"#,
            r#"{"has_ub": null}"#,
        ] {
            let v: TestVector<(), ()> = TestVector::from_json(json).unwrap();
            assert!(v.has_ub, "{json} should be UB");
        }

        let absent: TestVector<(), ()> = TestVector::from_json(r#"{}"#).unwrap();
        assert!(!absent.has_ub);
    }

    #[test]
    fn test_has_ub_is_not_written_back_when_absent() {
        // A completed vector is written back; a `false` marker would turn it into UB.
        let v: TestVector<(), ()> = TestVector::from_json(r#"{"stdin": "x"}"#).unwrap();
        let json = serde_json::to_string(&v).unwrap();
        assert!(!json.contains("has_ub"), "{json}");
        let reread: TestVector<(), ()> = TestVector::from_json(&json).unwrap();
        assert!(!reread.has_ub);
    }
}

