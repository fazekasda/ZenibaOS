//! The Rust types that a parameter, a result or a constant may have.

use syn::{Expr, GenericArgument, Lit, PathArguments, Type, TypePath, UnOp};

/// The type of a parameter.
pub(crate) enum Param {
    /// Converted by `Arg`: a number, `bool`, `Value`, `Str`, `Buffer` or an
    /// enum, maybe in an `Option`.
    Plain(Box<Type>),
    /// `&str` or `&[u8]`, which the wrapper borrows from the arena.
    Borrowed { bytes: bool, optional: bool },
    /// `&[Value]`, the further arguments.
    Rest,
}

/// The last part of a path and its type arguments.
fn last(ty: &Type) -> Option<(String, Vec<&Type>)> {
    let Type::Path(TypePath { qself: None, path }) = ty else {
        return None;
    };
    let segment = path.segments.last()?;
    let args = match &segment.arguments {
        PathArguments::AngleBracketed(args) => args
            .args
            .iter()
            .filter_map(|arg| match arg {
                GenericArgument::Type(ty) => Some(ty),
                _ => None,
            })
            .collect(),
        _ => Vec::new(),
    };
    Some((segment.ident.to_string(), args))
}

pub(crate) fn is_py(ty: &Type) -> bool {
    last(ty).is_some_and(|(name, _)| name == "Py")
}

/// `&str` and `&[u8]`: whether it is bytes.
fn borrowed(ty: &Type) -> Option<bool> {
    let Type::Reference(reference) = ty else {
        return None;
    };
    if reference.mutability.is_some() {
        return None;
    }
    match &*reference.elem {
        Type::Slice(slice) => (last(&slice.elem)?.0 == "u8").then_some(true),
        elem => (last(elem)?.0 == "str").then_some(false),
    }
}

fn is_rest(ty: &Type) -> bool {
    let Type::Reference(reference) = ty else {
        return false;
    };
    matches!(&*reference.elem, Type::Slice(slice)
        if last(&slice.elem).is_some_and(|(name, _)| name == "Value"))
}

pub(crate) fn param(ty: &Type) -> Param {
    if is_rest(ty) {
        return Param::Rest;
    }
    if let Some(bytes) = borrowed(ty) {
        return Param::Borrowed {
            bytes,
            optional: false,
        };
    }
    if let Some((name, args)) = last(ty)
        && name == "Option"
        && let Some(bytes) = args.first().and_then(|inner| borrowed(inner))
    {
        return Param::Borrowed {
            bytes,
            optional: true,
        };
    }
    Param::Plain(Box::new(ty.clone()))
}

/// The names of the enums of the module, with what their stubs say.
pub(crate) type Enums = Vec<(String, Vec<String>)>;

/// What the types of a stub refer to: the enums, and the Python names of the
/// classes by their Rust names.
#[derive(Default)]
pub(crate) struct Known {
    pub enums: Enums,
    pub classes: Vec<(String, String)>,
}

/// The `T` of an `Option<T>`, also of one that can raise.
pub(crate) fn in_option(ty: &Type) -> Option<&Type> {
    let (name, args) = last(ty)?;
    match name.as_str() {
        "Option" => args.first().copied(),
        "Result" | "PyResult" => in_option(args.first()?),
        _ => None,
    }
}

/// The type of a parameter in a stub: a buffer takes more than what a result of
/// the same type gives.
pub(crate) fn stub_taken(ty: &Type, known: &Known) -> Option<String> {
    const BUFFER: &str = "str | bytes | bytearray | memoryview";
    if borrowed(ty) == Some(true) {
        return Some(BUFFER.into());
    }
    let (name, args) = match last(ty) {
        Some(found) => found,
        None => return stub(ty, known),
    };
    Some(match name.as_str() {
        "Buffer" | "Front" => BUFFER.into(),
        "Head" => "str".into(),
        "Writable" => "bytearray | memoryview".into(),
        "Option" => format!("{} | None", stub_taken(args.first()?, known)?),
        _ => return stub(ty, known),
    })
}

/// The type in a `.pyi` stub, `None` for a type that is not supported.
pub(crate) fn stub(ty: &Type, known: &Known) -> Option<String> {
    if let Some(bytes) = borrowed(ty) {
        return Some(if bytes { "bytes" } else { "str" }.into());
    }
    if let Type::Tuple(tuple) = ty {
        if tuple.elems.is_empty() {
            return Some("None".into());
        }
        let items: Option<Vec<_>> = tuple.elems.iter().map(|ty| stub(ty, known)).collect();
        return Some(format!("tuple[{}]", items?.join(", ")));
    }
    let (name, args) = last(ty)?;
    let inner = || args.first().and_then(|ty| stub(ty, known));
    Some(match name.as_str() {
        "bool" => "bool".into(),
        "u8" | "u16" | "i16" | "i32" | "u32" | "i64" => "int".into(),
        "f32" => "float".into(),
        "Str" => "str".into(),
        "Callable" => "Callable[..., object]".into(),
        "Waits" => return None,
        "Count" => "int".into(),
        "Handle" | "NewHandle" => {
            let (class, _) = last(args.first()?)?;
            known.classes.iter().find(|c| c.0 == class)?.1.clone()
        }
        "Buffer" | "NewBytes" => "bytes".into(),
        "Value" => "object".into(),
        "Option" => format!("{} | None", inner()?),
        "Result" | "PyResult" => inner()?,
        _ => {
            let (_, choices) = known.enums.iter().find(|(e, _)| *e == name)?;
            let choices: Vec<_> = choices.iter().map(|c| format!("\"{c}\"")).collect();
            format!("Literal[{}] | int", choices.join(", "))
        }
    })
}

/// The value of an integer literal, with a minus if it has one.
pub(crate) fn integer(expr: &Expr) -> Option<i32> {
    match expr {
        Expr::Lit(lit) => match &lit.lit {
            Lit::Int(n) => n.base10_parse().ok(),
            _ => None,
        },
        Expr::Unary(unary) if matches!(unary.op, UnOp::Neg(_)) => {
            integer(&unary.expr)?.checked_neg()
        }
        _ => None,
    }
}

/// What a constant of this type is in the table of a module, and in a stub.
pub(crate) fn constant(ty: &Type) -> Option<(&'static str, &'static str)> {
    if let Some(bytes) = borrowed(ty) {
        return Some(if bytes {
            ("Bytes", "bytes")
        } else {
            ("Str", "str")
        });
    }
    Some(match last(ty)?.0.as_str() {
        "bool" => ("bool", "bool"),
        "u8" | "u16" | "i16" | "i32" => ("int", "int"),
        "f32" => ("Float", "float"),
        // An exception type that a module holds.
        "Value" => ("Value", "type[OSError]"),
        _ => return None,
    })
}
