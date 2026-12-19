// SPDX-License-Identifier: Apache-2.0
//! HTTP/1 parsing and serialization, without sockets or Python objects.

pub mod body;
pub mod head;
pub mod legacy;
pub mod reply;
pub mod request;
pub mod response;
pub mod server_parse;
pub mod session;
