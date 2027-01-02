//! `#[py_finish]`: the second part of a function that waits.

use proc_macro2::TokenStream;
use quote::{format_ident, quote};
use syn::{Error, FnArg, ItemFn, Result, ReturnType, Type};

use crate::module::{member_name, unknown};
use crate::types;

/// What the function that waits needs to know of its second part.
#[derive(Clone)]
pub(crate) struct Finish {
    /// The Rust name.
    pub ident: String,
    /// The types of what is kept.
    pub kept: Vec<Type>,
    /// What it returns, which is what the function gives.
    pub result: Type,
}

/// The most values that are kept, as the VM has slots for.
const MAX_KEPT: usize = 3;

/// The second part, and its wrapper: it gets the outcome and the kept values.
pub(crate) fn finish(item: &ItemFn) -> Result<(Finish, TokenStream)> {
    let mut types_of = Vec::new();
    for input in &item.sig.inputs {
        let FnArg::Typed(input) = input else {
            return Err(Error::new_spanned(
                input,
                "a function of a module has no self",
            ));
        };
        types_of.push((*input.ty).clone());
    }
    let ([py, outcome], kept) = types_of
        .split_first_chunk::<2>()
        .map(|(first, kept)| (first.clone(), kept))
        .ok_or_else(|| {
            Error::new_spanned(
                &item.sig,
                "a finish takes `Py`, the outcome and then what was kept",
            )
        })?;
    if !types::is_py(&py) || kept.len() > MAX_KEPT {
        return Err(Error::new_spanned(
            &item.sig,
            "a finish takes `Py`, the outcome and then up to 3 kept values",
        ));
    }
    let result: Type = match &item.sig.output {
        ReturnType::Default => syn::parse_quote!(()),
        ReturnType::Type(_, ty) => (**ty).clone(),
    };
    for ty in kept {
        if matches!(
            types::param(ty),
            types::Param::Borrowed { .. } | types::Param::Rest
        ) {
            return Err(unknown(ty));
        }
    }
    let ident = &item.sig.ident;
    let wrapper = format_ident!("__wrap_{}", member_name(ident));
    let locals: Vec<_> = (0..kept.len())
        .map(|at| format_ident!("__k{}", at))
        .collect();
    let at = (1..=kept.len()).collect::<Vec<_>>();
    let tokens = quote! {
        fn #wrapper(
            __cx: &mut ::zeniba_py::Context<'_, '_>,
            __args: &[::zeniba_py::Value; ::zeniba_py::bind::MAX_PARAMS],
            _: &[::zeniba_py::Value],
        ) -> ::core::result::Result<::zeniba_py::Value, ::zeniba_py::Fault> {
            // The kept values first: a closed handle raises `OSError`,
            // whatever the host has delivered to end the wait.
            #(
                let #locals =
                    <#kept as ::zeniba_py::bind::Kept>::take_kept(__cx, __args[#at])?;
            )*
            let __outcome = <#outcome as ::zeniba_py::bind::Arg>::take(__cx, __args[0])?;
            let __result = ::zeniba_py::bind::done(#ident(
                ::zeniba_py::bind::Py::new(__cx),
                __outcome,
                #(#locals),*
            ));
            ::zeniba_py::bind::Ret::into_value(__result, __cx)
        }
    };
    Ok((
        Finish {
            ident: member_name(ident),
            kept: kept.to_vec(),
            result,
        },
        tokens,
    ))
}
