// SPDX-License-Identifier: Apache-2.0
//! Native network service state machines and ABI. Opt-in: the crate only
//! includes this module with `--features net_native`. Unit tests live inside
//! each leaf file, so `cargo test --features net_native` runs them without a
//! separate test target.

pub mod abi;
pub mod admission;
pub mod claim;
#[allow(unexpected_cfgs)]
#[cfg(zeniba_net_service)]
pub mod ffi;
pub mod handles;
pub mod http;
pub mod interrupt;
pub mod join;
pub mod mode;
pub mod portal;
pub mod profile;
pub mod profile_codec;
pub mod profile_edit;
pub mod profile_store;
pub mod radio;
pub mod scan;
pub mod schedule;
pub mod sntp;
pub mod station;
pub mod transfer;
pub mod ws;
