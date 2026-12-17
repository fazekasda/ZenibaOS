// SPDX-License-Identifier: Apache-2.0
//! WebSocket protocol rules for inbound `ws://` peers, without sockets or Python
//! objects.

pub mod digest;
pub mod frame;
pub mod output;
pub mod upgrade;
