// SPDX-License-Identifier: Apache-2.0
//! Test-only crate root for the N78 portal host test: the real N65 parser, N66
//! reply writer, N67 session scheduler, N68 HTTP binding, N78 portal rules and
//! their FFI, compiled
//! unchanged as one static library for the unix port. run.sh copies the Rust
//! sources next to this file under net/ and net/http and net/ffi.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod admission;
    pub mod handles;
    pub mod portal;
    pub mod schedule;

    pub mod http {
        pub mod reply;
        pub mod server_parse;
        pub mod session;
    }

    pub mod ffi {
        pub mod http_server;
        pub mod portal;
        pub mod sync;
    }
}
