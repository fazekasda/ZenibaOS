//! The text of a `.pyi` stub, made while the macro runs.

use syn::{Attribute, Expr, Lit, Meta};

/// The doc comment of an item as plain lines.
pub(crate) fn doc(attrs: &[Attribute]) -> Vec<String> {
    attrs
        .iter()
        .filter_map(|attr| match &attr.meta {
            Meta::NameValue(pair) if pair.path.is_ident("doc") => match &pair.value {
                Expr::Lit(lit) => match &lit.lit {
                    Lit::Str(text) => Some(text.value()),
                    _ => None,
                },
                _ => None,
            },
            _ => None,
        })
        .map(|line| line.strip_prefix(' ').unwrap_or(&line).to_owned())
        .collect()
}

/// A docstring, empty without lines.
pub(crate) fn docstring(lines: &[String], indent: &str) -> String {
    let lines: Vec<_> = lines
        .iter()
        .map(|line| line.replace('\\', "\\\\").replace("\"\"\"", "\\\"\\\"\\\""))
        .collect();
    let Some((first, rest)) = lines.split_first() else {
        return String::new();
    };
    let mut text = format!("{indent}\"\"\"{first}");
    for line in rest {
        text.push('\n');
        if !line.is_empty() {
            text.push_str(indent);
            text.push_str(line);
        }
    }
    if rest.is_empty() {
        // A quote at the end would close the string early.
        if first.ends_with('"') {
            text.push(' ');
        }
    } else {
        text.push('\n');
        text.push_str(indent);
    }
    text.push_str("\"\"\"\n");
    text
}
