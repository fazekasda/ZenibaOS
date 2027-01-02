//! `#[py_module]`.

use proc_macro2::{Span, TokenStream};
use quote::{ToTokens, format_ident, quote, quote_spanned};
use syn::parse::{Parse, ParseStream};
use syn::punctuated::Punctuated;
use syn::spanned::Spanned;
use syn::{
    Attribute, Error, Expr, FnArg, Ident, Item, ItemConst, ItemEnum, ItemFn, ItemMod, ItemUse,
    LitStr, Meta, Pat, Result, ReturnType, Token, Type, UseTree,
};

use crate::class::{self, Class};
use crate::finish::{self, Finish};
use crate::stub::{doc, docstring};
use crate::types::{self, Known, Param};

/// As `zeniba_py::bind::MAX_PARAMS`, which checks it too.
const MAX_PARAMS: usize = 12;

struct Args {
    name: LitStr,
}

impl Parse for Args {
    fn parse(input: ParseStream<'_>) -> Result<Self> {
        let key: Ident = input.parse()?;
        if key != "name" {
            return Err(Error::new(key.span(), "expected `name = \"...\"`"));
        }
        input.parse::<Token![=]>()?;
        Ok(Self {
            name: input.parse()?,
        })
    }
}

/// What the module has collected.
#[derive(Default)]
struct Output {
    /// The pairs of the table.
    members: Vec<TokenStream>,
    /// Items that are added to the module.
    items: Vec<TokenStream>,
    known: Known,
    classes: Vec<Class>,
    finishes: Vec<Finish>,
    constants: String,
    functions: String,
    imports: String,
    errors: Vec<Error>,
}

pub(crate) fn expand(args: TokenStream, item: TokenStream) -> TokenStream {
    match try_expand(args, item) {
        Ok(tokens) => tokens,
        Err(error) => error.to_compile_error(),
    }
}

fn try_expand(args: TokenStream, item: TokenStream) -> Result<TokenStream> {
    let args: Args = syn::parse2(args)?;
    let mut module: ItemMod = syn::parse2(item)?;
    let Some((_, items)) = &mut module.content else {
        return Err(Error::new(
            module.span(),
            "py_module needs a module with its items in braces",
        ));
    };
    let full = args.name.value();
    let mut output = Output::default();
    // Enums first: the functions name them.
    for item in items.iter_mut() {
        if let Item::Enum(item) = item
            && let Some(marker) = take_marker(&mut item.attrs, "py_enum")
        {
            let result = expect_bare(&marker).and_then(|()| choices(item, &mut output));
            output.errors.extend(result.err());
        }
    }
    for item in items.iter_mut() {
        if let Item::Struct(item) = item
            && let Some(marker) = take_marker(&mut item.attrs, "py_class")
        {
            match class::class(item, &marker, &full) {
                Ok(class) => {
                    let row = (class.ident.clone(), class.name.clone());
                    output.known.classes.push(row);
                    output.classes.push(class);
                }
                Err(error) => output.errors.push(error),
            }
        }
    }
    for item in items.iter_mut() {
        if let Item::Use(item) = item
            && let Some(marker) = take_marker(&mut item.attrs, "py_class")
        {
            match class::imported(item, &marker) {
                Ok((class, check)) => {
                    output.items.push(check);
                    let line = format!("from {} import {}", class.module, class.name);
                    // The name in Rust may differ, the stub uses Python's.
                    output.imports.push_str(&line);
                    output.imports.push('\n');
                    output.known.classes.push((class.ident, class.name));
                }
                Err(error) => output.errors.push(error),
            }
        }
    }
    // Before the functions, which name them.
    for item in items.iter_mut() {
        if let Item::Fn(item) = item
            && let Some(marker) = take_marker(&mut item.attrs, "py_finish")
        {
            match expect_bare(&marker).and_then(|()| finish::finish(item)) {
                Ok((finish, tokens)) => {
                    output.finishes.push(finish);
                    output.items.push(tokens);
                }
                Err(error) => output.errors.push(error),
            }
        }
    }
    for item in items.iter_mut() {
        let result = match item {
            Item::Fn(item) => {
                if let Some(marker) = take_marker(&mut item.attrs, "py_fn") {
                    function(item, &marker, Role::Function, &mut output)
                } else if let Some(marker) = take_marker(&mut item.attrs, "py_method") {
                    function(item, &marker, Role::Method, &mut output)
                } else if let Some(marker) = take_marker(&mut item.attrs, "py_getter") {
                    function(item, &marker, Role::Getter, &mut output)
                } else {
                    Ok(())
                }
            }
            Item::Const(item) => match take_marker(&mut item.attrs, "py_const") {
                Some(marker) => constant(item, &marker, &mut output),
                None => Ok(()),
            },
            Item::Use(item) => match take_marker(&mut item.attrs, "py_submodule") {
                Some(marker) => {
                    expect_bare(&marker).and_then(|()| submodule(item, &full, &mut output))
                }
                None => Ok(()),
            },
            _ => Ok(()),
        };
        output.errors.extend(result.err());
    }

    let mut text = docstring(&doc(&module.attrs), "");
    let mut section = |part: &str| {
        if !part.is_empty() {
            if !text.is_empty() {
                text.push('\n');
            }
            text.push_str(part);
        }
    };
    let classes: Vec<_> = output.classes.iter().map(Class::stub).collect();
    if output.functions.contains("Literal[") || classes.iter().any(|c| c.contains("Literal[")) {
        section("from typing import Literal\n");
    }
    if [&output.functions]
        .into_iter()
        .chain(&classes)
        .any(|t| t.contains("Callable["))
    {
        section("from typing import Callable\n");
    }
    section(&output.imports);
    section(&output.constants);
    for class in &classes {
        section(class);
    }
    section(&output.functions);
    for class in &output.classes {
        class.expand(&mut output.items, &mut output.members);
    }

    let count = output.members.len();
    let members = &output.members;
    let name = &args.name;
    let module_name = static_name(&full, name.span());
    output.items.push(quote! {
        /// The name under which Python imports this module.
        pub const NAME: &str = #name;
    });
    output.items.push(quote! {
        const __MEMBERS: [(::zeniba_py::Value, ::zeniba_py::module::Member); #count] =
            ::zeniba_py::module::ordered([#(#members),*]);
    });
    output.items.push(quote! {
        /// The table of this module for the VM.
        pub static MODULE: ::zeniba_py::module::Module =
            ::zeniba_py::module::Module::new(#module_name, &__MEMBERS);
    });
    output.items.push(quote! {
        /// The text of the `.pyi` stub of this module.
        pub const STUB: &str = #text;
    });
    for tokens in output.items {
        items.push(Item::Verbatim(tokens));
    }
    let errors = output.errors.iter().map(Error::to_compile_error);
    Ok(quote! {
        #(#errors)*
        #module
    })
}

/// Removes the attribute `name` and gives it.
pub(crate) fn take_marker(attrs: &mut Vec<Attribute>, name: &str) -> Option<Attribute> {
    let at = attrs.iter().position(|a| a.path().is_ident(name))?;
    Some(attrs.remove(at))
}

fn expect_bare(marker: &Attribute) -> Result<()> {
    marker.meta.require_path_only().map(drop)
}

pub(crate) fn member_name(ident: &Ident) -> String {
    let text = ident.to_string();
    text.strip_prefix("r#").map_or(text.clone(), str::to_owned)
}

/// `SlowMode` is `slow_mode`, `WPA2` is `wpa2`.
fn snake(text: &str) -> String {
    let mut out = String::new();
    let mut before = None;
    for c in text.chars() {
        if c.is_ascii_uppercase()
            && before.is_some_and(|b: char| b.is_ascii_lowercase() || b.is_ascii_digit())
        {
            out.push('_');
        }
        out.push(c.to_ascii_lowercase());
        before = Some(c);
    }
    out
}

/// The words that a stub cannot have as a name.
const KEYWORDS: &[&str] = &[
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue",
    "def", "del", "elif", "else", "except", "finally", "for", "from", "global", "if", "import",
    "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while",
    "with", "yield",
];

pub(crate) fn python_name(name: &str, span: Span) -> Result<()> {
    match KEYWORDS.contains(&name) {
        true => Err(Error::new(span, "a keyword of Python cannot be a name")),
        false => Ok(()),
    }
}

/// The static name of a module or member. The VM's list not having it is
/// reported at `span`.
pub(crate) fn static_name(name: &str, span: Span) -> TokenStream {
    let name = LitStr::new(name, span);
    quote_spanned!(span=> ::zeniba_py::bind::name(#name))
}

fn choices(item: &ItemEnum, output: &mut Output) -> Result<()> {
    let ident = &item.ident;
    let mut names = Vec::new();
    let mut rows = Vec::new();
    let mut arms = Vec::new();
    let mut next = 0;
    for (at, variant) in item.variants.iter().enumerate() {
        if !variant.fields.is_empty() {
            return Err(Error::new(variant.span(), "a choice has no fields"));
        }
        let number = match &variant.discriminant {
            Some((_, expr)) => types::integer(expr)
                .ok_or_else(|| Error::new(expr.span(), "the number of a choice is a literal"))?,
            None => next,
        };
        next = number.saturating_add(1);
        let text = snake(&member_name(&variant.ident));
        rows.push(quote!((#text, #number)));
        names.push(text);
        let variant = &variant.ident;
        let pattern = match at + 1 == item.variants.len() {
            true => quote!(_),
            false => quote!(#at),
        };
        arms.push(quote!(#pattern => #ident::#variant,));
    }
    if names.is_empty() {
        return Err(Error::new(item.span(), "a choice needs a variant"));
    }
    output.known.enums.push((ident.to_string(), names));
    output.items.push(quote! {
        impl ::zeniba_py::bind::Arg for #ident {
            fn take(
                cx: &mut ::zeniba_py::Context<'_, '_>,
                value: ::zeniba_py::Value,
            ) -> ::core::result::Result<Self, ::zeniba_py::Fault> {
                let at = ::zeniba_py::bind::take_choice(cx, value, &[#(#rows),*])?;
                Ok(match at {
                    #(#arms)*
                })
            }
        }
    });
    Ok(())
}

/// `#[py_const]`, or `#[py_const(name = "...")]` for another name in Python.
fn constant(item: &ItemConst, marker: &Attribute, output: &mut Output) -> Result<()> {
    let ident = &item.ident;
    let name = match &marker.meta {
        Meta::Path(_) => member_name(ident),
        _ => marker.parse_args::<Args>()?.name.value(),
    };
    let span = ident.span();
    python_name(&name, span)?;
    let Some((kind, stub)) = types::constant(&item.ty) else {
        return Err(Error::new(
            item.ty.span(),
            "a constant is a bool, a small integer, an f32, a &str, a &[u8] or an exception type",
        ));
    };
    let member = match kind {
        "bool" => quote!(Value(::zeniba_py::Value::bool(#ident))),
        "int" => quote!(Value(::zeniba_py::bind::small_constant(#ident as i32))),
        "Value" => quote!(Value(#ident)),
        kind => {
            let kind = Ident::new(kind, Span::call_site());
            quote!(#kind(#ident))
        }
    };
    let key = static_name(&name, span);
    output.members.push(quote! {
        (#key, ::zeniba_py::module::Member::#member)
    });
    output.constants.push_str(&format!("{name}: {stub}\n"));
    output.constants.push_str(&docstring(&doc(&item.attrs), ""));
    Ok(())
}

fn submodule(item: &ItemUse, full: &str, output: &mut Output) -> Result<()> {
    let mut tree = &item.tree;
    let ident = loop {
        match tree {
            UseTree::Path(path) => tree = &path.tree,
            UseTree::Name(name) => break &name.ident,
            UseTree::Rename(rename) => break &rename.rename,
            _ => return Err(Error::new(tree.span(), "name one module")),
        }
    };
    let name = member_name(ident);
    python_name(&name, ident.span())?;
    let key = static_name(&name, ident.span());
    output.members.push(quote! {
        (#key, ::zeniba_py::module::Member::Module(&#ident::MODULE))
    });
    output
        .imports
        .push_str(&format!("from {full} import {name} as {name}\n"));
    Ok(())
}

/// One parameter of a function as the macro reads it.
struct Parameter {
    name: String,
    kind: Param,
    ty: Type,
    default: Option<Expr>,
}

fn default_of(attrs: &mut Vec<Attribute>) -> Result<Option<Expr>> {
    let Some(marker) = take_marker(attrs, "py") else {
        return Ok(None);
    };
    let pair: syn::MetaNameValue = marker.parse_args()?;
    if !pair.path.is_ident("default") {
        return Err(Error::new(pair.path.span(), "expected `default = ...`"));
    }
    Ok(Some(pair.value))
}

/// What a marked function is.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Role {
    Function,
    Method,
    Getter,
}

/// What a marker says: the class of a method or getter, another Python name
/// and whether the parameters can be given by name.
#[derive(Default)]
struct Options {
    class: Option<Ident>,
    name: Option<String>,
    keywords: bool,
    finish: Option<Ident>,
    /// What the stub says is returned, where the Rust type does not tell.
    returns: Option<String>,
}

fn options(marker: &Attribute) -> Result<Options> {
    let mut options = Options::default();
    if matches!(marker.meta, Meta::Path(_)) {
        return Ok(options);
    }
    let list = marker.parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated)?;
    for meta in list {
        match meta {
            Meta::Path(path) if path.is_ident("keywords") => options.keywords = true,
            Meta::Path(path) if options.class.is_none() => {
                options.class = Some(path.require_ident()?.clone());
            }
            Meta::NameValue(pair) if pair.path.is_ident("finish") => match &pair.value {
                Expr::Path(path) => options.finish = Some(path.path.require_ident()?.clone()),
                other => return Err(Error::new_spanned(other, "name a `#[py_finish]`")),
            },
            Meta::NameValue(pair) if pair.path.is_ident("returns") => match &pair.value {
                Expr::Lit(lit) => match &lit.lit {
                    syn::Lit::Str(text) => options.returns = Some(text.value()),
                    _ => return Err(Error::new_spanned(lit, "a type is a string")),
                },
                other => return Err(Error::new_spanned(other, "a type is a string")),
            },
            Meta::NameValue(pair) if pair.path.is_ident("name") => match &pair.value {
                Expr::Lit(lit) => match &lit.lit {
                    syn::Lit::Str(name) => options.name = Some(name.value()),
                    _ => return Err(Error::new_spanned(lit, "a name is a string")),
                },
                other => return Err(Error::new_spanned(other, "a name is a string")),
            },
            other => return Err(Error::new_spanned(other, "not an option here")),
        }
    }
    Ok(options)
}

/// The class that a method or getter belongs to.
fn class_of(
    options: &Options,
    role: Role,
    marker: &Attribute,
    output: &Output,
) -> Result<Option<usize>> {
    match (role, &options.class) {
        (Role::Function, None) => Ok(None),
        (Role::Function, Some(class)) => {
            Err(Error::new(class.span(), "expected `keywords` or `name`"))
        }
        (_, None) => Err(Error::new_spanned(marker, "name the class of the method")),
        (_, Some(class)) => {
            let at = output.classes.iter().position(|c| *class == c.ident);
            at.map(Some)
                .ok_or_else(|| Error::new(class.span(), "no `#[py_class]` has this name"))
        }
    }
}

/// Whether the parameter is `Handle<class>`.
fn is_receiver(ty: &Type, class: &str) -> bool {
    let Type::Path(path) = ty else {
        return false;
    };
    let Some(segment) = path.path.segments.last() else {
        return false;
    };
    let syn::PathArguments::AngleBracketed(args) = &segment.arguments else {
        return false;
    };
    segment.ident == "Handle"
        && matches!(args.args.first(), Some(syn::GenericArgument::Type(Type::Path(inner)))
            if inner.path.segments.last().is_some_and(|s| s.ident == class))
}

fn function(item: &mut ItemFn, marker: &Attribute, role: Role, output: &mut Output) -> Result<()> {
    let options = options(marker)?;
    let class = class_of(&options, role, marker, output)?;
    let keywords = options.keywords;
    let signature = &mut item.sig;
    if signature.asyncness.is_some()
        || signature.unsafety.is_some()
        || !signature.generics.params.is_empty()
    {
        return Err(Error::new(
            signature.span(),
            "a function of a module is plain: not async, unsafe or generic",
        ));
    }
    let mut py = false;
    let mut params = Vec::new();
    for (at, input) in signature.inputs.iter_mut().enumerate() {
        let FnArg::Typed(input) = input else {
            return Err(Error::new(
                input.span(),
                "a function of a module has no self",
            ));
        };
        let default = default_of(&mut input.attrs)?;
        if types::is_py(&input.ty) {
            if at != 0 {
                return Err(Error::new(input.ty.span(), "`Py` comes first"));
            }
            py = true;
            continue;
        }
        let Pat::Ident(pattern) = &*input.pat else {
            return Err(Error::new(input.pat.span(), "a parameter needs a name"));
        };
        python_name(&member_name(&pattern.ident), pattern.ident.span())?;
        let kind = types::param(&input.ty);
        if py && matches!(kind, Param::Borrowed { .. }) {
            return Err(Error::new(
                input.ty.span(),
                "with `Py`, take `Str` or `Buffer` and read them with `Py::str` or `Py::bytes`",
            ));
        }
        if matches!(kind, Param::Rest) && default.is_some() {
            return Err(Error::new(input.ty.span(), "a rest has no default"));
        }
        params.push(Parameter {
            name: member_name(&pattern.ident),
            kind,
            ty: (*input.ty).clone(),
            default,
        });
    }

    let rest = params.iter().any(|p| matches!(p.kind, Param::Rest));
    if let Some(at) = params.iter().position(|p| matches!(p.kind, Param::Rest))
        && at + 1 != params.len()
    {
        return Err(Error::new(params_span(&item.sig), "the rest comes last"));
    }
    let rest_name = match rest {
        true => params.pop().map(|p| p.name),
        false => None,
    };
    if params.len() > MAX_PARAMS {
        return Err(Error::new(
            params_span(&item.sig),
            "a function has at most 12 parameters and a rest",
        ));
    }
    if params
        .windows(2)
        .any(|pair| matches!(pair, [a, b] if a.default.is_some() && b.default.is_none()))
    {
        return Err(Error::new(
            params_span(&item.sig),
            "the parameters with a default come last",
        ));
    }

    let ident = item.sig.ident.clone();
    let span = ident.span();
    let name = options.name.unwrap_or_else(|| member_name(&ident));
    python_name(&name, span)?;
    let class_ident = class
        .and_then(|at| output.classes.get(at))
        .map(|c| c.ident.clone());
    if let Some(class) = &class_ident {
        let receiver = params.first().filter(|p| p.default.is_none());
        if !receiver.is_some_and(|p| is_receiver(&p.ty, class)) {
            return Err(Error::new(
                params_span(&item.sig),
                "the first parameter of a method is `Handle` of its class",
            ));
        }
    }
    if role == Role::Getter && (params.len() != 1 || rest || keywords) {
        return Err(Error::new(
            params_span(&item.sig),
            "a getter takes its handle only",
        ));
    }
    let finish = match &options.finish {
        None => None,
        Some(name) => {
            if role == Role::Getter || !py {
                return Err(Error::new(
                    name.span(),
                    "a function that waits takes `Py` and is no getter",
                ));
            }
            let found = output.finishes.iter().find(|f| *name == f.ident);
            let found = found.ok_or_else(|| Error::new(name.span(), "no such `#[py_finish]`"))?;
            Some(found.clone())
        }
    };
    // The handle is kept, so the second part raises if a callback has closed
    // it while the result waited. The VM refuses a wait of `__next__` whose
    // first kept value is another handle.
    let item_of = role == Role::Method && name == "__next__";
    if let (true, Some(class), Some(finish)) = (item_of, &class_ident, &finish)
        && !finish.kept.first().is_some_and(|ty| is_receiver(ty, class))
    {
        return Err(Error::new(
            params_span(&item.sig),
            "`__next__` keeps its own handle, first, for its second part, \
             so that a closed iterator gives no item",
        ));
    }
    // A function that waits gives what its second part gives.
    let result: Type = match (&finish, &item.sig.output) {
        (Some(finish), _) => finish.result.clone(),
        (None, ReturnType::Default) => syn::parse_quote!(()),
        (None, ReturnType::Type(_, ty)) => (**ty).clone(),
    };
    // `None` of `__next__` ends the iterator, so a caller never gets it.
    let result = match item_of && finish.is_some() {
        true => types::in_option(&result).cloned().unwrap_or(result),
        false => result,
    };
    let receiver = class.is_some();
    let line = match role {
        Role::Getter => {
            let ty = types::stub(&result, &output.known).ok_or_else(|| unknown(&result))?;
            format!("@property\ndef {name}(self) -> {ty}:\n")
        }
        _ => def_line(
            &name,
            &params,
            rest_name.as_deref(),
            keywords,
            &result,
            receiver,
            &output.known,
        )?,
    };
    let mut block = match &options.returns {
        Some(returns) => {
            let head = line.rsplit_once(" -> ").map_or("", |(head, _)| head);
            format!("{head} -> {returns}:\n")
        }
        None => line,
    };
    let body = docstring(&doc(&item.attrs), "    ");
    match body.is_empty() {
        true => block.push_str("    ...\n"),
        false => block.push_str(&body),
    }
    match class.and_then(|at| output.classes.get_mut(at)) {
        // Indented into the class.
        Some(class) => {
            for line in block.lines() {
                if !line.is_empty() {
                    class.stubs.push_str("    ");
                    class.stubs.push_str(line);
                }
                class.stubs.push('\n');
            }
        }
        None => output.functions.push_str(&block),
    }

    let rust_name = member_name(&ident);
    let table = format_ident!("__FN_{}", rust_name.to_ascii_uppercase());
    let wrapper = format_ident!("__wrap_{}", rust_name);
    let rows = params.iter().map(|p| {
        let name = &p.name;
        let required = p.default.is_none();
        quote!(::zeniba_py::bind::Param { name: #name, required: #required })
    });
    let returns = match &item.sig.output {
        ReturnType::Default => span,
        ReturnType::Type(_, ty) => ty.span(),
    };
    let body = wrapper_body(&ident, &params, rest, py, finish.as_ref(), returns);
    let (constructor, gives, finish) = match &finish {
        None => (quote!(new), quote!(::zeniba_py::Value), None),
        Some(finish) => {
            let wrapper = format_ident!("__wrap_{}", finish.ident);
            (
                quote!(waiting),
                quote!(::zeniba_py::bind::Started),
                Some(wrapper),
            )
        }
    };
    let finish = finish.into_iter();
    output.items.push(quote! {
        const #table: ::zeniba_py::bind::Function = ::zeniba_py::bind::Function::#constructor(
            &[#(#rows),*],
            #keywords,
            #rest,
            #wrapper,
            #(#finish,)*
        );
    });
    output.items.push(quote! {
        fn #wrapper(
            __cx: &mut ::zeniba_py::Context<'_, '_>,
            __args: &[::zeniba_py::Value; ::zeniba_py::bind::MAX_PARAMS],
            __rest: &[::zeniba_py::Value],
        ) -> ::core::result::Result<#gives, ::zeniba_py::Fault> {
            #body
        }
    });
    let key = static_name(&name, span);
    match class.and_then(|at| output.classes.get_mut(at)) {
        Some(class) => {
            class.iterator |= item_of;
            let row = quote!((#key, &#table));
            match role {
                Role::Getter => class.getters.push(row),
                _ => class.methods.push(row),
            }
        }
        None => output.members.push(quote! {
            (#key, ::zeniba_py::module::Member::Function(&#table))
        }),
    }
    Ok(())
}

fn params_span(signature: &syn::Signature) -> Span {
    signature.inputs.to_token_stream().span()
}

pub(crate) fn unknown(ty: &Type) -> Error {
    Error::new(
        ty.span(),
        "a Python module cannot take or give this type; an enum needs `#[py_enum]`",
    )
}

/// The `def` line of a function or method, ending in a newline.
fn def_line(
    name: &str,
    params: &[Parameter],
    rest: Option<&str>,
    keywords: bool,
    result: &Type,
    receiver: bool,
    known: &Known,
) -> Result<String> {
    let mut list = Vec::new();
    let mut params = params.iter();
    if receiver && params.next().is_some() {
        list.push("self".into());
        // It is bound, never given by name.
        if keywords {
            list.push("/".into());
        }
    }
    for param in params {
        let ty = types::stub_taken(&param.ty, known).ok_or_else(|| unknown(&param.ty))?;
        let default = if param.default.is_some() {
            " = ..."
        } else {
            ""
        };
        list.push(format!("{}: {ty}{default}", param.name));
    }
    if !keywords && !list.is_empty() {
        list.push("/".into());
    }
    if let Some(rest) = rest {
        list.push(format!("*{rest}: object"));
    }
    let result = types::stub(result, known).ok_or_else(|| unknown(result))?;
    Ok(format!("def {name}({}) -> {result}:\n", list.join(", ")))
}

/// The conversions, the borrows and the call.
fn wrapper_body(
    ident: &Ident,
    params: &[Parameter],
    rest: bool,
    py: bool,
    finish: Option<&Finish>,
    returns: Span,
) -> TokenStream {
    let mut takes = Vec::new();
    let mut borrows = Vec::new();
    let mut given = Vec::new();
    for (at, param) in params.iter().enumerate() {
        let local = format_ident!("__a{}", at);
        given.push(quote!(#local));
        let value = quote!(__args[#at]);
        let default = &param.default;
        let take = |ty: TokenStream| quote!(<#ty as ::zeniba_py::bind::Arg>::take(__cx, #value)?);
        match &param.kind {
            Param::Plain(ty) => {
                let taken = take(ty.to_token_stream());
                takes.push(match default {
                    Some(default) => quote! {
                        let #local = match #value.is_null() {
                            true => #default,
                            false => #taken,
                        };
                    },
                    None => quote!(let #local = #taken;),
                });
            }
            Param::Borrowed { bytes, optional } => {
                let token = match bytes {
                    true => quote!(::zeniba_py::bind::Buffer),
                    false => quote!(::zeniba_py::bind::Str),
                };
                let token = match optional {
                    true => quote!(::core::option::Option<#token>),
                    false => token,
                };
                let taken = take(token);
                takes.push(match default {
                    Some(_) => quote! {
                        let #local = match #value.is_null() {
                            true => ::core::option::Option::None,
                            false => ::core::option::Option::Some(#taken),
                        };
                    },
                    None => quote!(let #local = #taken;),
                });
                let read = quote!(__token.get(__cx.heap)?);
                borrows.push(match (optional, default) {
                    (false, None) => quote!(let #local = #local.get(__cx.heap)?;),
                    (false, Some(default)) => quote! {
                        let #local = match #local {
                            ::core::option::Option::Some(__token) => #read,
                            ::core::option::Option::None => #default,
                        };
                    },
                    (true, None) => quote! {
                        let #local = match #local {
                            ::core::option::Option::Some(__token) => {
                                ::core::option::Option::Some(#read)
                            }
                            ::core::option::Option::None => ::core::option::Option::None,
                        };
                    },
                    (true, Some(default)) => quote! {
                        let #local = match #local {
                            ::core::option::Option::Some(::core::option::Option::Some(__token)) => {
                                ::core::option::Option::Some(#read)
                            }
                            ::core::option::Option::Some(::core::option::Option::None) => {
                                ::core::option::Option::None
                            }
                            ::core::option::Option::None => #default,
                        };
                    },
                });
            }
            // Taken out before.
            Param::Rest => {}
        }
    }
    if rest {
        given.push(quote!(__rest));
    }
    let call = match py {
        true => quote! {
            ::zeniba_py::bind::done(#ident(::zeniba_py::bind::Py::new(__cx), #(#given),*))
        },
        false => quote!(#ident(#(#given),*)),
    };
    let done = match finish {
        None => quote!(::zeniba_py::bind::Ret::into_value(#call, __cx)),
        // The types of what is kept must be those that the finish takes.
        Some(finish) => {
            let kept = &finish.kept;
            let call = quote!(#ident(::zeniba_py::bind::Py::new(__cx), #(#given),*));
            let cx = format_ident!("__cx");
            // Kept types that differ are reported at what the start returns.
            quote_spanned! {returns=>
                let __waits = #call;
                ::zeniba_py::bind::Start::<(#(#kept,)*)>::started(__waits, #cx)
            }
        }
    };
    quote! {
        #(#takes)*
        #(#borrows)*
        #done
    }
}
