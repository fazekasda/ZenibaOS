// SPDX-License-Identifier: Apache-2.0
//! Root of the N43 test library of the Settings rules. The rules are the
//! production file firmware/src/net/ffi/wifi.rs (N45), unchanged, with its
//! lock cell (ffi/sync.rs) and the crate modules it uses, copied beside this
//! file by the Nix build. Nothing of the rules lives here: a defect planted in
//! the production file reaches these tests.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod join;
    pub mod profile;
    pub mod profile_codec;
    pub mod profile_edit;
    pub mod profile_store;
    pub mod station;
    pub mod ffi {
        pub mod sync;
        pub mod wifi;
    }
}
