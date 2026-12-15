//! Python bindings for `redact_control_split.py`.

#![allow(clippy::too_many_arguments)]

use pyo3::prelude::*;
use pyo3::types::PyBytes;

pub mod port;

fn error(message: String) -> PyErr {
    use pyo3::exceptions as e;
    let (kind, text) = message.split_once(": ").unwrap_or(("", message.as_str()));
    let text = text.to_string();
    match kind {
        "TypeError" => e::PyTypeError::new_err(text),
        "ValueError" => e::PyValueError::new_err(text),
        "UnicodeError" => e::PyUnicodeError::new_err(text),
        _ => e::PyValueError::new_err(message),
    }
}

/// Case-sensitive multi-prefix byte scanner for fast redaction pre-gating.
#[pyclass]
struct PrefixMatcher {
    inner: port::ByteDispatchMatcher,
}

#[pymethods]
impl PrefixMatcher {
    #[new]
    fn new(prefixes: Vec<String>) -> Self {
        Self {
            inner: port::ByteDispatchMatcher::new(prefixes, false),
        }
    }

    fn matches(&self, text: &str) -> bool {
        self.inner.matches(text)
    }
}

/// ASCII case-insensitive keyword scanner for zero-allocation redaction pre-gating.
#[pyclass]
struct AsciiKeywordMatcher {
    inner: port::ByteDispatchMatcher,
}

#[pymethods]
impl AsciiKeywordMatcher {
    #[new]
    fn new(keywords: Vec<String>) -> Self {
        Self {
            inner: port::ByteDispatchMatcher::new(keywords, true),
        }
    }

    fn matches(&self, text: &str) -> bool {
        self.inner.matches(text)
    }
}

/// `strip_shadow`.
#[pyfunction]
#[pyo3(name = "strip_shadow", signature = (text))]
fn strip_shadow(py: Python<'_>, text: String) -> PyResult<(String, Py<PyBytes>, Vec<i64>)> {
    let (shadow, noise, orig_idx) = port::strip_shadow(text).map_err(error)?;
    Ok((shadow, PyBytes::new(py, &noise).unbind(), orig_idx))
}

#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(strip_shadow, m)?)?;
    m.add_class::<PrefixMatcher>()?;
    m.add_class::<AsciiKeywordMatcher>()?;
    Ok(())
}
