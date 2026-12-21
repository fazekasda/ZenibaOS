// SPDX-License-Identifier: Apache-2.0
//! The production C entry points of the native network rules. Plan row N45.
//!
//! The rules of the other modules in this crate are pure Rust. The native
//! image reaches them through the `znx_*` functions here, which the C service
//! (`firmware/runtime/zeniba_net_service.c`) and the Settings binding
//! (`zeniba_wifi_native.c`) call. Each file forwards and decides nothing.
//!
//! Build. The module is behind `--cfg zeniba_net_service`, which only the
//! native image's runtime library sets (RUSTFLAGS, with `--features vm,net_native`;
//! the crate manifest and the V1 build stay as they were). Host unit tests of the crate
//! (`--features net_native`) never see it: its `extern "C"` declarations need
//! the C side to link. The host checks build the files they use as part of a
//! small static library instead, next to a test binding (see
//! `experiment/netnative/test/wifi_native`).
//!
//! Locking. Every table lives in a [`sync::Cell`], a spin lock around one
//! rule object. The binding's own serialization comes first: the Settings
//! module takes its mutex before it calls a `znx_wifi_*` function, and the
//! service calls everything else on core 0. The cell is the last line: a
//! second core that gets in meanwhile waits instead of corrupting a table.
//! A rules call must never call back into the same cell. The order that
//! holds is wifi, then station and transfers, then nothing.
//!
//! Nothing here allocates, formats an SSID or a key into a log, or panics on
//! input.

// The HTTP server FFI (task N68) stays out of both images until a row enables
// it: the native image's library keeps znx_ symbols, so this module is only
// compiled with --cfg zeniba_http_server (the host test includes
// http_server.rs directly). Its file and znx_http_server_* symbols are
// distinct from the N64 HTTP client (ffi/http.rs, znx_http_*), so both can
// be enabled together.
#[allow(unexpected_cfgs)]
#[cfg(zeniba_http_server)]
pub mod http_server;
// The inbound WebSocket server FFI (task N72), off in both images until a row
// enables it. Its symbols are znx_ws_* and it reads the request through
// http_server's parser helper, so zeniba_ws also compiles http_server.rs.
#[allow(unexpected_cfgs)]
#[cfg(zeniba_ws)]
pub mod ws;
#[allow(unexpected_cfgs)]
#[cfg(zeniba_portal)]
pub mod portal;
// The radio rules' C entry points (N84) are an opt-in: only a build with
// `--cfg zeniba_radio_ffi` exports them. The native image does not set it, so
// its linked symbols and size stay as audited until a row enables the radio
// service.
#[allow(unexpected_cfgs)]
#[cfg(zeniba_radio_ffi)]
pub mod radio;
pub mod scan;
pub mod station;
#[allow(unexpected_cfgs)]
#[cfg(zeniba_net_http)]
pub mod http;
pub mod sync;
pub mod time;
pub mod wifi;
pub mod xfer;
