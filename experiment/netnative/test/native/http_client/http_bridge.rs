// SPDX-License-Identifier: Apache-2.0
//! Test-only Rust static library for the N64 HTTP client host test. run.sh
//! copies firmware/src/net/http/{body,head,request,response}.rs, ffi/sync.rs
//! and ffi/http.rs unchanged into this module layout and builds them here.
//! Nothing in the firmware crate changes.

#![allow(dead_code)]

mod net {
    pub mod http {
        pub mod body;
        pub mod head;
        pub mod request;
        pub mod response;
    }
    pub mod ffi {
        pub mod sync;
        pub mod http;
    }
}
