//! `#[py_class]`: a type of handles, whose methods and getters are functions of
//! the module.

use proc_macro2::{Span, TokenStream};
use quote::{format_ident, quote, quote_spanned};
use syn::parse::{Parse, ParseStream};
use syn::{
    Attribute, Error, Ident, ItemStruct, ItemUse, LitInt, LitStr, Meta, Result, Token, UseTree,
};

use crate::module::{member_name, python_name, static_name};
use crate::stub::{doc, docstring};

/// What a class of the module has collected.
pub(crate) struct Class {
    /// The Rust name.
    pub ident: String,
    /// The Python name.
    pub name: String,
    /// The Python name of its module.
    module: String,
    span: Span,
    kind: u16,
    /// The pairs of its two tables.
    pub methods: Vec<TokenStream>,
    pub getters: Vec<TokenStream>,
    doc: Vec<String>,
    /// The `def` lines of its methods and getters.
    pub stubs: String,
    /// It has a method `__next__`.
    pub iterator: bool,
}

struct Args {
    kind: u16,
    name: Option<LitStr>,
}

impl Parse for Args {
    fn parse(input: ParseStream<'_>) -> Result<Self> {
        let mut kind = None;
        let mut name = None;
        while !input.is_empty() {
            let key: Ident = input.parse()?;
            input.parse::<Token![=]>()?;
            if key == "kind" {
                kind = Some(input.parse::<LitInt>()?.base10_parse()?);
            } else if key == "name" {
                name = Some(input.parse()?);
            } else {
                return Err(Error::new(key.span(), "expected `kind` or `name`"));
            }
            if !input.is_empty() {
                input.parse::<Token![,]>()?;
            }
        }
        let kind = kind.ok_or_else(|| input.error("a class needs `kind = ...`"))?;
        Ok(Self { kind, name })
    }
}

pub(crate) fn class(item: &ItemStruct, marker: &Attribute, module: &str) -> Result<Class> {
    if !matches!(marker.meta, Meta::List(_)) {
        return Err(Error::new_spanned(
            marker,
            "expected `py_class(kind = ...)`",
        ));
    }
    let args: Args = marker.parse_args()?;
    if !item.generics.params.is_empty() || !item.fields.is_empty() {
        return Err(Error::new_spanned(
            item,
            "a class of handles is a unit struct: Python cannot see fields",
        ));
    }
    let ident = member_name(&item.ident);
    let name = args.name.map_or_else(|| ident.clone(), |name| name.value());
    python_name(&name, item.ident.span())?;
    Ok(Class {
        ident,
        name,
        module: module.to_owned(),
        span: item.ident.span(),
        kind: args.kind,
        methods: Vec::new(),
        getters: Vec::new(),
        doc: doc(&item.attrs),
        stubs: String::new(),
        iterator: false,
    })
}

impl Class {
    /// The items that it adds to the module, and its member of the table.
    pub(crate) fn expand(&self, items: &mut Vec<TokenStream>, members: &mut Vec<TokenStream>) {
        let ident = format_ident!("{}", self.ident);
        let table = format_ident!("__TYPE_{}", self.ident.to_ascii_uppercase());
        let methods = format_ident!("__METHODS_{}", self.ident.to_ascii_uppercase());
        let getters = format_ident!("__GETTERS_{}", self.ident.to_ascii_uppercase());
        let kind = self.kind;
        let (name, module) = (&self.name, &self.module);
        let key = static_name(&self.name, self.span);
        items.push(quote! {
            impl ::zeniba_py::handle::PyClass for #ident {
                const KIND: u16 = #kind;
                const NAME: &'static str = #name;
                const MODULE: &'static str = #module;
            }
        });
        for (constant, rows) in [(&methods, &self.methods), (&getters, &self.getters)] {
            let count = rows.len();
            items.push(quote! {
                const #constant: [(
                    ::zeniba_py::Value,
                    &::zeniba_py::bind::Function,
                ); #count] = ::zeniba_py::handle::ordered([#(#rows),*]);
            });
        }
        items.push(quote! {
            const #table: ::zeniba_py::handle::PyType =
                ::zeniba_py::handle::PyType::new::<#ident>(#key, &#methods, &#getters);
        });
        members.push(quote! {
            (#key, ::zeniba_py::module::Member::Type(&#table))
        });
    }

    /// The `class` block of the stub.
    pub(crate) fn stub(&self) -> String {
        let name = &self.name;
        let mut text = format!("class {name}:\n");
        let doc = docstring(&self.doc, "    ");
        if !doc.is_empty() {
            text.push_str(&doc);
            text.push('\n');
        }
        text.push_str(&format!(
            "    def close(self) -> None: ...\n    def __enter__(self) -> {name}: ...\n    \
             def __exit__(self, *args: object) -> None: ...\n"
        ));
        // A type with `__next__` is an iterator, which gives itself.
        if self.iterator {
            text.push_str(&format!("    def __iter__(self) -> {name}: ...\n"));
        }
        text.push_str(&self.stubs);
        text
    }
}

/// What `#[py_class(module = "...")]` on a `use` says of a class of another
/// module: the functions of this one can take and give its handles.
pub(crate) struct Imported {
    /// The Rust name here.
    pub ident: String,
    pub name: String,
    pub module: String,
}

struct ImportArgs {
    module: LitStr,
    name: Option<LitStr>,
}

impl Parse for ImportArgs {
    fn parse(input: ParseStream<'_>) -> Result<Self> {
        let mut module = None;
        let mut name = None;
        while !input.is_empty() {
            let key: Ident = input.parse()?;
            input.parse::<Token![=]>()?;
            if key == "module" {
                module = Some(input.parse()?);
            } else if key == "name" {
                name = Some(input.parse()?);
            } else {
                return Err(Error::new(key.span(), "expected `module` or `name`"));
            }
            if !input.is_empty() {
                input.parse::<Token![,]>()?;
            }
        }
        let module = module.ok_or_else(|| input.error("name the module of the class"))?;
        Ok(Self { module, name })
    }
}

/// The class, and the check that the names given here are those of the class.
pub(crate) fn imported(item: &ItemUse, marker: &Attribute) -> Result<(Imported, TokenStream)> {
    let args: ImportArgs = marker.parse_args()?;
    let mut tree = &item.tree;
    let ident = loop {
        match tree {
            UseTree::Path(path) => tree = &path.tree,
            UseTree::Name(name) => break &name.ident,
            UseTree::Rename(rename) => break &rename.rename,
            _ => return Err(Error::new_spanned(item, "name one class")),
        }
    };
    let span = ident.span();
    let class = member_name(ident);
    let name = args.name.map_or_else(|| class.clone(), |name| name.value());
    let module = args.module.value();
    python_name(&name, span)?;
    let ty = ident;
    let check = quote_spanned! {span=>
        const _: () = assert!(
            ::zeniba_py::handle::same_text(<#ty as ::zeniba_py::handle::PyClass>::NAME, #name)
                && ::zeniba_py::handle::same_text(
                    <#ty as ::zeniba_py::handle::PyClass>::MODULE,
                    #module,
                ),
            "the class has another name or module"
        );
    };
    Ok((
        Imported {
            ident: class,
            name,
            module,
        },
        check,
    ))
}
