// SPDX-License-Identifier: Apache-2.0
//! Test-only crate root for the N72 host test: the real N65 parser, N66 reply
//! writer, N67 session scheduler, N69 WebSocket handshake, N70 frame reader,
//! N71 output state, the thin `ffi/http_server.rs` and `ffi/ws.rs` bindings,
//! compiled unchanged as one static library for the unix port. run.sh copies
//! the Rust sources next to this file under net/, net/http, net/ws and
//! net/ffi.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod admission;
    pub mod handles;
    pub mod schedule;

    pub mod http {
        pub mod reply;
        pub mod server_parse;
        pub mod session;
    }

    pub mod ws {
        pub mod digest;
        pub mod frame;
        pub mod output;
        pub mod upgrade;
    }

    pub mod ffi {
        pub mod http_server;
        pub mod sync;
        pub mod ws;
    }
}
