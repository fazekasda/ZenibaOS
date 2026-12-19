// SPDX-License-Identifier: Apache-2.0
//! Root of the N45 service restart test library: the production
//! firmware/src/net/station.rs and its C ABI layer ffi/station.rs,
//! unchanged, with the modules they use copied beside this file by run.sh.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod station;
    pub mod ffi {
        pub mod sync;
        pub mod station;
    }
}
