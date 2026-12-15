//! Python bindings for `text.py`: generated from the signatures in `port.rs` by rust-anything.
//! Regenerate with `rust-anything refresh` after changing them.

#![allow(clippy::too_many_arguments)]

use pyo3::prelude::*;

pub mod port;

fn error(message: String) -> PyErr {
    use pyo3::exceptions as e;
    /// `Err("Kind: text")` for a `Kind` the match below does not know: a built-in exception's name or
    /// `package.module.Class`, called with the text. None when it names no `Exception` subclass or the
    /// class cannot be made from the text alone (its constructor takes more arguments).
    fn named_error(kind: &str, text: &str) -> Option<PyErr> {
        Python::attach(|py| {
            // Each dotted part must be a Python identifier, by Python's own rules (`str.isidentifier`).
            let identifier = |part: &str| {
                pyo3::types::PyString::new(py, part)
                    .call_method0("isidentifier")
                    .and_then(|ok| ok.extract::<bool>())
                    .unwrap_or(false)
            };
            if !kind.split('.').all(identifier) {
                return None;
            }
            let (module, name) = kind.rsplit_once('.').unwrap_or(("builtins", kind));
            let class = py.import(module).ok()?.getattr(name).ok()?;
            let class = class.cast_into::<pyo3::types::PyType>().ok()?;
            if !class
                .is_subclass_of::<pyo3::exceptions::PyException>()
                .ok()?
            {
                return None;
            }
            let value = class.call1((text,)).ok()?;
            if !value.is_instance(&class).ok()? {
                return None;
            }
            Some(PyErr::from_value(value))
        })
    }
    let (kind, text) = message.split_once(": ").unwrap_or(("", message.as_str()));
    let text = text.to_string();
    match kind {
        "TypeError" => e::PyTypeError::new_err(text),
        "KeyError" => e::PyKeyError::new_err(text),
        "IndexError" => e::PyIndexError::new_err(text),
        "OverflowError" => e::PyOverflowError::new_err(text),
        "ZeroDivisionError" => e::PyZeroDivisionError::new_err(text),
        "AttributeError" => e::PyAttributeError::new_err(text),
        "RuntimeError" => e::PyRuntimeError::new_err(text),
        "NotImplementedError" => e::PyNotImplementedError::new_err(text),
        "LookupError" => e::PyLookupError::new_err(text),
        "ArithmeticError" => e::PyArithmeticError::new_err(text),
        "UnicodeError" => e::PyUnicodeError::new_err(text),
        "ValueError" => e::PyValueError::new_err(text),
        _ => named_error(kind, &text).unwrap_or_else(|| e::PyValueError::new_err(message)),
    }
}

fn strip_ansi_inner(text: String) -> Result<String, String> {
    let out = port::strip_ansi(text)?;
    Ok(out)
}

/// `strip_ansi`.
#[pyfunction]
#[pyo3(name = "strip_ansi", signature = (text))]
fn strip_ansi(text: String) -> PyResult<String> {
    strip_ansi_inner(text).map_err(error)
}

fn sanitize_display_text_inner(text: String) -> Result<String, String> {
    let out = port::sanitize_display_text(text)?;
    Ok(out)
}

/// `sanitize_display_text`.
#[pyfunction]
#[pyo3(name = "sanitize_display_text", signature = (text))]
fn sanitize_display_text(text: String) -> PyResult<String> {
    sanitize_display_text_inner(text).map_err(error)
}

fn strip_unicode_tags_inner(text: String) -> Result<String, String> {
    let out = port::strip_unicode_tags(text)?;
    Ok(out)
}

/// `strip_unicode_tags`.
#[pyfunction]
#[pyo3(name = "strip_unicode_tags", signature = (text))]
fn strip_unicode_tags(text: String) -> PyResult<String> {
    strip_unicode_tags_inner(text).map_err(error)
}

fn strip_tool_metadata_text_inner(text: String) -> Result<String, String> {
    let out = port::strip_tool_metadata_text(text)?;
    Ok(out)
}

/// `strip_tool_metadata_text`.
#[pyfunction]
#[pyo3(name = "strip_tool_metadata_text", signature = (text))]
fn strip_tool_metadata_text(text: String) -> PyResult<String> {
    strip_tool_metadata_text_inner(text).map_err(error)
}

/// `is_repetition_dominated`.
#[pyfunction]
#[pyo3(name = "is_repetition_dominated", signature = (text))]
fn is_repetition_dominated(text: &str) -> bool {
    port::is_repetition_dominated(text)
}

#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(strip_ansi, m)?)?;
    m.add_function(wrap_pyfunction!(sanitize_display_text, m)?)?;
    m.add_function(wrap_pyfunction!(strip_unicode_tags, m)?)?;
    m.add_function(wrap_pyfunction!(strip_tool_metadata_text, m)?)?;
    m.add_function(wrap_pyfunction!(is_repetition_dominated, m)?)?;
    Ok(())
}
