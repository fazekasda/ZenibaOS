// SPDX-License-Identifier: Apache-2.0
//! The Rust side of the native network ABI. `firmware/net/net_abi.h` declares
//! the same records and values in C. Both files assert the record layout when
//! they compile. A change to a record or value must change both files and the
//! version, which stays 1 while the ABI is first being defined.

use core::mem::{align_of, offset_of, size_of};

/// Version of the C/Rust native network ABI. Equal to `ZN_ABI_VERSION` in
/// `firmware/net/net_abi.h`.
pub const ABI_VERSION: u32 = 1;

/// The full identity of a network resource, `zn_identity_t` in C.
///
/// An asynchronous operation copies all of it when it starts, never changes
/// the copy, and hands it back with the result. A result belongs to a resource
/// only if every field matches: slots and indices are reused, so neither they
/// nor an address prove identity.
#[repr(C)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Identity {
    /// Life of the MicroPython VM.
    pub vm_epoch: u32,
    /// Process instance within the slot.
    pub generation: u32,
    /// Life of the link and address the operation used.
    pub interface_epoch: u32,
    /// Use of the resource index.
    pub sequence: u32,
    /// Resource index.
    pub index: u16,
    /// Process slot.
    pub slot: u8,
    /// Must be zero.
    pub reserved: u8,
}

/// The kind of action a core 0 transition returns. A receiver must reject a
/// value that is not listed here and must not treat it as NONE.
pub type ActionKind = u8;

/// No action.
pub const ACTION_NONE: ActionKind = 0;
/// Start a DNS lookup.
pub const ACTION_DNS_START: ActionKind = 1;
/// Write bytes to a TCP connection.
pub const ACTION_TCP_WRITE: ActionKind = 2;
/// Arm a deadline.
pub const ACTION_ARM_DEADLINE: ActionKind = 3;
/// Signal readiness to the owner.
pub const ACTION_NOTIFY: ActionKind = 4;

/// One bounded action for the driver, `zn_action_t` in C.
///
/// It carries no pointer: bytes are named by a range in reserved storage that
/// the resource owns and that stays in place and unchanged until the operation
/// completes or is retired. It is never guest memory. Before using a range, the
/// receiver checks it against the storage size without wrapping arithmetic:
/// `offset <= size` and `length <= size - offset`.
///
/// - NONE: every field is zero, `identity` and `operation` included.
/// - DNS_START: `offset` and `length` name the host name; `length` is not zero.
/// - TCP_WRITE: `offset` and `length` name the bytes to send; `length` is not
///   zero.
/// - ARM_DEADLINE: `value` is an absolute time in wrapping monotonic
///   milliseconds. Compare it by wrap-safe difference. Zero is a valid time.
/// - NOTIFY: `value` holds the readiness bits.
///
/// Every kind except NONE sets `identity` and `operation`. Fields a kind does
/// not use are zero.
#[repr(C)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Action {
    /// Resource the action is for.
    pub identity: Identity,
    /// Nonzero operation sequence, per resource; completions echo it.
    pub operation: u32,
    /// Byte offset in the resource's reserved storage.
    pub offset: u32,
    /// Length in bytes.
    pub length: u32,
    /// Deadline or readiness bits.
    pub value: u32,
    /// One of the `ACTION_` values.
    pub kind: ActionKind,
    /// Must be zero.
    pub reserved: [u8; 3],
}

/// The completion status of a native operation. A receiver must reject a value
/// that is not listed here. These values are internal to the native network
/// code. They are not guest errno values, supervisor results or legacy network
/// service errors, and must be mapped explicitly at those boundaries.
pub type Status = i32;

/// The operation succeeded.
pub const STATUS_OK: Status = 0;
/// No progress is possible now; try again later.
pub const STATUS_WOULD_BLOCK: Status = -1;
/// An argument, tag or state is not valid.
pub const STATUS_INVALID: Status = -2;
/// The identity no longer names a live resource.
pub const STATUS_STALE: Status = -3;
/// Another operation holds the resource.
pub const STATUS_BUSY: Status = -4;
/// A bounded queue, table or buffer is full.
pub const STATUS_NO_SPACE: Status = -5;
/// The resource or its connection is closed.
pub const STATUS_CLOSED: Status = -6;
/// The driver or transport failed.
pub const STATUS_IO: Status = -7;
/// The operation was cancelled before it finished.
pub const STATUS_CANCELLED: Status = -8;

/// The limits of the native network service, `zn_limits_t` in C.
///
/// This fixes field types only: counts are `u16`, byte sizes are `u32` and
/// durations are `u32` milliseconds. The numeric values stay tunable until
/// N81, which decides them from measurement.
///
/// One record holds either the compiled limits or the measured peaks, never a
/// mix. The two are reported as separate records.
#[repr(C)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Limits {
    /// Receive buffer of one stream.
    pub stream_rx_bytes: u32,
    /// Transmit buffer of one stream.
    pub stream_tx_bytes: u32,
    /// HTTP head or WebSocket reassembly, per peer.
    pub peer_scratch_bytes: u32,
    /// Payload of one UDP datagram.
    pub datagram_bytes: u32,
    /// lwIP heap, configured size or measured peak use.
    pub lwip_heap_bytes: u32,
    /// One complete WebSocket message.
    pub ws_message_bytes: u32,
    /// HTTP request head.
    pub http_head_bytes: u32,
    /// HTTP request target.
    pub http_target_bytes: u32,
    /// Streamed HTTP request body.
    pub http_body_bytes: u32,
    /// One-shot HTTP reply.
    pub http_reply_bytes: u32,
    /// Time to receive a request head.
    pub http_head_ms: u32,
    /// Idle time while receiving a body.
    pub http_idle_ms: u32,
    /// Longest time a reply may make no write progress.
    pub http_write_ms: u32,
    /// Total time for one request.
    pub http_request_ms: u32,
    /// Idle time between requests on one connection.
    pub http_keepalive_ms: u32,
    /// Time allowed for the WebSocket close handshake.
    pub ws_close_ms: u32,
    /// Active TCP control blocks.
    pub tcp_pcbs: u16,
    /// TCP listeners for apps.
    pub tcp_listeners: u16,
    /// TCP connections waiting for accept, all listeners.
    pub tcp_pending: u16,
    /// Durable TCP peers, all listeners.
    pub tcp_peers: u16,
    /// Short-lived HTTP connections beyond the durable peers.
    pub tcp_transient: u16,
    /// UDP control blocks.
    pub udp_pcbs: u16,
    /// UDP endpoints for apps.
    pub udp_guest: u16,
    /// Datagrams queued per UDP endpoint.
    pub udp_queued: u16,
    /// Complete WebSocket messages queued for sending, per peer.
    pub ws_queued: u16,
    /// Outstanding DNS lookups for apps.
    pub dns_lookups: u16,
    /// Header fields in one HTTP request.
    pub http_fields: u16,
    /// Sequential requests on one connection.
    pub http_keepalive_requests: u16,
}

/// What the radio is used for. A receiver must reject a value that is not
/// listed here.
pub type LinkMode = u8;

/// The radio is off.
pub const LINK_MODE_OFF: LinkMode = 0;
/// The badge is a station.
pub const LINK_MODE_STATION: LinkMode = 1;
/// The badge is the access point.
pub const LINK_MODE_HOTSPOT: LinkMode = 2;

/// The state of the link in its mode. Values 0 to 4 equal `LINK_OFF` to
/// `LINK_FAILED` in `experiment/network-service/zeniba_net.py` (V1). STOPPING
/// is new: it covers teardown and a mode switch that has fenced new work. A
/// receiver must reject a value that is not listed here.
pub type LinkPhase = u8;

/// No link, and none is being started.
pub const LINK_PHASE_DOWN: LinkPhase = 0;
/// The link is being joined or started.
pub const LINK_PHASE_STARTING: LinkPhase = 1;
/// The link is usable.
pub const LINK_PHASE_UP: LinkPhase = 2;
/// The link was up and went down.
pub const LINK_PHASE_LOST: LinkPhase = 3;
/// The link did not come up.
pub const LINK_PHASE_FAILED: LinkPhase = 4;
/// The link is being torn down.
pub const LINK_PHASE_STOPPING: LinkPhase = 5;

/// Why the phase last changed. A receiver must reject a value that is not
/// listed here.
pub type LinkCause = u8;

/// No cause is recorded.
pub const LINK_CAUSE_NONE: LinkCause = 0;
/// System code or an app asked for it.
pub const LINK_CAUSE_REQUESTED: LinkCause = 1;
/// The radio is changing mode.
pub const LINK_CAUSE_MODE_SWITCH: LinkCause = 2;
/// The association was lost.
pub const LINK_CAUSE_LINK_LOST: LinkCause = 3;
/// The IPv4 address was lost.
pub const LINK_CAUSE_ADDRESS_LOST: LinkCause = 4;
/// A deadline passed.
pub const LINK_CAUSE_TIMEOUT: LinkCause = 5;
/// Authentication failed.
pub const LINK_CAUSE_AUTH: LinkCause = 6;
/// The access point was not found.
pub const LINK_CAUSE_NOT_FOUND: LinkCause = 7;
/// The radio driver failed.
pub const LINK_CAUSE_DRIVER: LinkCause = 8;
/// The network service is shutting down.
pub const LINK_CAUSE_SHUTDOWN: LinkCause = 9;

/// The DHCP state. A receiver must reject a value that is not listed here.
pub type LinkDhcp = u8;

/// Neither a DHCP client nor a server runs.
pub const LINK_DHCP_OFF: LinkDhcp = 0;
/// The client is waiting for a lease.
pub const LINK_DHCP_CLIENT_PENDING: LinkDhcp = 1;
/// The client holds a lease.
pub const LINK_DHCP_CLIENT_BOUND: LinkDhcp = 2;
/// The badge serves leases.
pub const LINK_DHCP_SERVER: LinkDhcp = 3;

// Bits of the `valid` field, one per reading. A receiver must reject a bit
// that is not listed here.

/// `mac`.
pub const LINK_HAS_MAC: u32 = 1;
/// `ssid` and `ssid_length`.
pub const LINK_HAS_SSID: u32 = 2;
/// `bssid`.
pub const LINK_HAS_BSSID: u32 = 4;
/// `channel`.
pub const LINK_HAS_CHANNEL: u32 = 8;
/// `rssi`.
pub const LINK_HAS_RSSI: u32 = 16;
/// `address` and `netmask`.
pub const LINK_HAS_ADDRESS: u32 = 32;
/// `gateway`.
pub const LINK_HAS_GATEWAY: u32 = 64;
/// `dns`.
pub const LINK_HAS_DNS: u32 = 128;
/// `power_save`.
pub const LINK_HAS_POWER_SAVE: u32 = 256;

/// A copy of the link state, passed by value, `zn_link_snapshot_t` in C.
///
/// It carries no pointer and never a key. A reading whose `valid` bit is clear
/// is zero and is reported to apps as `None`. `interface_epoch`, `sequence`,
/// `mode`, `phase`, `cause` and `dhcp` are always present.
///
/// While `phase` is STOPPING, `mode` is the mode that is being left. A new mode
/// appears with the next phase, when nothing of the old one is left.
#[repr(C)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct LinkSnapshot {
    /// Life of the link and address described here.
    pub interface_epoch: u32,
    /// Counts state changes, wrapping; a gap means missed ones.
    pub sequence: u32,
    /// `LINK_HAS_` bits of the readings present.
    pub valid: u32,
    /// IPv4 address, network byte order.
    pub address: [u8; 4],
    /// IPv4 netmask, network byte order.
    pub netmask: [u8; 4],
    /// IPv4 gateway, network byte order.
    pub gateway: [u8; 4],
    /// IPv4 DNS server, network byte order.
    pub dns: [u8; 4],
    /// Raw bytes, not terminated; unused bytes are zero.
    pub ssid: [u8; 32],
    /// Local MAC address.
    pub mac: [u8; 6],
    /// BSSID of the associated access point.
    pub bssid: [u8; 6],
    /// Signal strength in dBm.
    pub rssi: i16,
    /// Length of `ssid`, 0 to 32.
    pub ssid_length: u8,
    /// Radio channel.
    pub channel: u8,
    /// One of the `LINK_MODE_` values.
    pub mode: LinkMode,
    /// One of the `LINK_PHASE_` values.
    pub phase: LinkPhase,
    /// One of the `LINK_CAUSE_` values, why `phase` last changed.
    pub cause: LinkCause,
    /// One of the `LINK_DHCP_` values.
    pub dhcp: LinkDhcp,
    /// 1 if radio power saving is on, 0 if off.
    pub power_save: u8,
    /// Must be zero.
    pub reserved: [u8; 3],
}

// The field sizes add up to 20 bytes, so there is no implicit padding.
const _: () = {
    assert!(size_of::<Identity>() == 20);
    assert!(align_of::<Identity>() == 4);
    assert!(offset_of!(Identity, vm_epoch) == 0);
    assert!(offset_of!(Identity, generation) == 4);
    assert!(offset_of!(Identity, interface_epoch) == 8);
    assert!(offset_of!(Identity, sequence) == 12);
    assert!(offset_of!(Identity, index) == 16);
    assert!(offset_of!(Identity, slot) == 18);
    assert!(offset_of!(Identity, reserved) == 19);
};

// The field sizes add up to 40 bytes, so there is no implicit padding.
const _: () = {
    assert!(size_of::<Action>() == 40);
    assert!(align_of::<Action>() == 4);
    assert!(offset_of!(Action, identity) == 0);
    assert!(offset_of!(Action, operation) == 20);
    assert!(offset_of!(Action, offset) == 24);
    assert!(offset_of!(Action, length) == 28);
    assert!(offset_of!(Action, value) == 32);
    assert!(offset_of!(Action, kind) == 36);
    assert!(offset_of!(Action, reserved) == 37);
};

// The field sizes add up to 88 bytes, so there is no implicit padding.
const _: () = {
    assert!(size_of::<Limits>() == 88);
    assert!(align_of::<Limits>() == 4);
    assert!(offset_of!(Limits, stream_rx_bytes) == 0);
    assert!(offset_of!(Limits, stream_tx_bytes) == 4);
    assert!(offset_of!(Limits, peer_scratch_bytes) == 8);
    assert!(offset_of!(Limits, datagram_bytes) == 12);
    assert!(offset_of!(Limits, lwip_heap_bytes) == 16);
    assert!(offset_of!(Limits, ws_message_bytes) == 20);
    assert!(offset_of!(Limits, http_head_bytes) == 24);
    assert!(offset_of!(Limits, http_target_bytes) == 28);
    assert!(offset_of!(Limits, http_body_bytes) == 32);
    assert!(offset_of!(Limits, http_reply_bytes) == 36);
    assert!(offset_of!(Limits, http_head_ms) == 40);
    assert!(offset_of!(Limits, http_idle_ms) == 44);
    assert!(offset_of!(Limits, http_write_ms) == 48);
    assert!(offset_of!(Limits, http_request_ms) == 52);
    assert!(offset_of!(Limits, http_keepalive_ms) == 56);
    assert!(offset_of!(Limits, ws_close_ms) == 60);
    assert!(offset_of!(Limits, tcp_pcbs) == 64);
    assert!(offset_of!(Limits, tcp_listeners) == 66);
    assert!(offset_of!(Limits, tcp_pending) == 68);
    assert!(offset_of!(Limits, tcp_peers) == 70);
    assert!(offset_of!(Limits, tcp_transient) == 72);
    assert!(offset_of!(Limits, udp_pcbs) == 74);
    assert!(offset_of!(Limits, udp_guest) == 76);
    assert!(offset_of!(Limits, udp_queued) == 78);
    assert!(offset_of!(Limits, ws_queued) == 80);
    assert!(offset_of!(Limits, dns_lookups) == 82);
    assert!(offset_of!(Limits, http_fields) == 84);
    assert!(offset_of!(Limits, http_keepalive_requests) == 86);
};

// The field sizes add up to 84 bytes, so there is no implicit padding.
const _: () = {
    assert!(size_of::<LinkSnapshot>() == 84);
    assert!(align_of::<LinkSnapshot>() == 4);
    assert!(offset_of!(LinkSnapshot, interface_epoch) == 0);
    assert!(offset_of!(LinkSnapshot, sequence) == 4);
    assert!(offset_of!(LinkSnapshot, valid) == 8);
    assert!(offset_of!(LinkSnapshot, address) == 12);
    assert!(offset_of!(LinkSnapshot, netmask) == 16);
    assert!(offset_of!(LinkSnapshot, gateway) == 20);
    assert!(offset_of!(LinkSnapshot, dns) == 24);
    assert!(offset_of!(LinkSnapshot, ssid) == 28);
    assert!(offset_of!(LinkSnapshot, mac) == 60);
    assert!(offset_of!(LinkSnapshot, bssid) == 66);
    assert!(offset_of!(LinkSnapshot, rssi) == 72);
    assert!(offset_of!(LinkSnapshot, ssid_length) == 74);
    assert!(offset_of!(LinkSnapshot, channel) == 75);
    assert!(offset_of!(LinkSnapshot, mode) == 76);
    assert!(offset_of!(LinkSnapshot, phase) == 77);
    assert!(offset_of!(LinkSnapshot, cause) == 78);
    assert!(offset_of!(LinkSnapshot, dhcp) == 79);
    assert!(offset_of!(LinkSnapshot, power_save) == 80);
    assert!(offset_of!(LinkSnapshot, reserved) == 81);
};
