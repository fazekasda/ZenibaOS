// SPDX-License-Identifier: Apache-2.0
//
// The C side of the native network ABI. firmware/src/net/abi.rs declares the
// same records and values in Rust. Both files assert the record layout when
// they compile. A change to a record or value must change both files and the
// version, which stays 1 while the ABI is first being defined. Usable from C11
// and C++11. Types and constants only: this header declares no functions.

#ifndef ZENIBA_NET_ABI_H
#define ZENIBA_NET_ABI_H

#include <stddef.h>
#include <stdint.h>

// Equal to ABI_VERSION in firmware/src/net/abi.rs.
#define ZN_ABI_VERSION 1u

// The full identity of a network resource. An asynchronous operation copies
// all of it when it starts, never changes the copy, and hands it back with
// the result. A result belongs to a resource only if every field matches:
// slots and indices are reused, so neither they nor an address prove identity.
typedef struct {
    uint32_t vm_epoch;        // life of the MicroPython VM
    uint32_t generation;      // process instance within the slot
    uint32_t interface_epoch; // life of the link and address the operation used
    uint32_t sequence;        // use of the resource index
    uint16_t index;           // resource index
    uint8_t slot;             // process slot
    uint8_t reserved;         // must be zero
} zn_identity_t;

// The kind of action a core 0 transition returns. A receiver must reject a
// value that is not listed here and must not treat it as NONE.
typedef uint8_t zn_action_kind_t;

#define ZN_ACTION_NONE         0u // No action.
#define ZN_ACTION_DNS_START    1u // Start a DNS lookup.
#define ZN_ACTION_TCP_WRITE    2u // Write bytes to a TCP connection.
#define ZN_ACTION_ARM_DEADLINE 3u // Arm a deadline.
#define ZN_ACTION_NOTIFY       4u // Signal readiness to the owner.

// One bounded action for the driver. It carries no pointer: bytes are named by
// a range in reserved storage that the resource owns and that stays in place
// and unchanged until the operation completes or is retired. It is never guest
// memory. Before using a range, the receiver checks it against the storage
// size without wrapping arithmetic: offset <= size and length <= size - offset.
//
//   NONE          Every field is zero, identity and operation included.
//   DNS_START     offset and length name the host name; length is not zero.
//   TCP_WRITE     offset and length name the bytes to send; length is not zero.
//   ARM_DEADLINE  value is an absolute time in wrapping monotonic milliseconds.
//                 Compare it by wrap-safe difference. Zero is a valid time.
//   NOTIFY        value holds the readiness bits.
//
// Every kind except NONE sets identity and operation. Fields a kind does not
// use are zero.
typedef struct {
    zn_identity_t identity; // resource the action is for
    uint32_t operation;     // nonzero, per resource; completions echo it
    uint32_t offset;        // byte offset in the resource's reserved storage
    uint32_t length;        // length in bytes
    uint32_t value;         // deadline or readiness bits
    zn_action_kind_t kind;  // ZN_ACTION_*
    uint8_t reserved[3];    // must be zero
} zn_action_t;

// The completion status of a native operation. A receiver must reject a value
// that is not listed here. These values are internal to the native network
// code. They are not guest errno values, supervisor results or legacy network
// service errors, and must be mapped explicitly at those boundaries.
typedef int32_t zn_status_t;

#define ZN_STATUS_OK          0    // The operation succeeded.
#define ZN_STATUS_WOULD_BLOCK (-1) // No progress is possible now; try again later.
#define ZN_STATUS_INVALID     (-2) // An argument, tag or state is not valid.
#define ZN_STATUS_STALE       (-3) // The identity no longer names a live resource.
#define ZN_STATUS_BUSY        (-4) // Another operation holds the resource.
#define ZN_STATUS_NO_SPACE    (-5) // A bounded queue, table or buffer is full.
#define ZN_STATUS_CLOSED      (-6) // The resource or its connection is closed.
#define ZN_STATUS_IO          (-7) // The driver or transport failed.
#define ZN_STATUS_CANCELLED   (-8) // The operation was cancelled before it finished.

// The limits of the native network service. This fixes field types only:
// counts are uint16_t, byte sizes are uint32_t and durations are uint32_t
// milliseconds. The numeric values stay tunable until N81, which decides them
// from measurement.
//
// One record holds either the compiled limits or the measured peaks, never a
// mix. The two are reported as separate records.
typedef struct {
    uint32_t stream_rx_bytes;         // receive buffer of one stream
    uint32_t stream_tx_bytes;         // transmit buffer of one stream
    uint32_t peer_scratch_bytes;      // HTTP head or WebSocket reassembly, per peer
    uint32_t datagram_bytes;          // payload of one UDP datagram
    uint32_t lwip_heap_bytes;         // lwIP heap, configured size or measured peak use
    uint32_t ws_message_bytes;        // one complete WebSocket message
    uint32_t http_head_bytes;         // HTTP request head
    uint32_t http_target_bytes;       // HTTP request target
    uint32_t http_body_bytes;         // streamed HTTP request body
    uint32_t http_reply_bytes;        // one-shot HTTP reply
    uint32_t http_head_ms;            // time to receive a request head
    uint32_t http_idle_ms;            // idle time while receiving a body
    uint32_t http_write_ms;           // longest time a reply may make no write progress
    uint32_t http_request_ms;         // total time for one request
    uint32_t http_keepalive_ms;       // idle time between requests on one connection
    uint32_t ws_close_ms;             // time allowed for the WebSocket close handshake
    uint16_t tcp_pcbs;                // active TCP control blocks
    uint16_t tcp_listeners;           // TCP listeners for apps
    uint16_t tcp_pending;             // TCP connections waiting for accept, all listeners
    uint16_t tcp_peers;               // durable TCP peers, all listeners
    uint16_t tcp_transient;           // short-lived HTTP connections beyond the durable peers
    uint16_t udp_pcbs;                // UDP control blocks
    uint16_t udp_guest;               // UDP endpoints for apps
    uint16_t udp_queued;              // datagrams queued per UDP endpoint
    uint16_t ws_queued;               // complete WebSocket messages queued for sending, per peer
    uint16_t dns_lookups;             // outstanding DNS lookups for apps
    uint16_t http_fields;             // header fields in one HTTP request
    uint16_t http_keepalive_requests; // sequential requests on one connection
} zn_limits_t;

// What the radio is used for. A receiver must reject a value that is not
// listed here.
typedef uint8_t zn_link_mode_t;

#define ZN_LINK_MODE_OFF     0u // The radio is off.
#define ZN_LINK_MODE_STATION 1u // The badge is a station.
#define ZN_LINK_MODE_HOTSPOT 2u // The badge is the access point.

// The state of the link in its mode. Values 0 to 4 equal LINK_OFF to
// LINK_FAILED in experiment/network-service/zeniba_net.py (V1). STOPPING is
// new: it covers teardown and a mode switch that has fenced new work. A
// receiver must reject a value that is not listed here.
typedef uint8_t zn_link_phase_t;

#define ZN_LINK_PHASE_DOWN     0u // No link, and none is being started.
#define ZN_LINK_PHASE_STARTING 1u // The link is being joined or started.
#define ZN_LINK_PHASE_UP       2u // The link is usable.
#define ZN_LINK_PHASE_LOST     3u // The link was up and went down.
#define ZN_LINK_PHASE_FAILED   4u // The link did not come up.
#define ZN_LINK_PHASE_STOPPING 5u // The link is being torn down.

// Why the phase last changed. A receiver must reject a value that is not
// listed here.
typedef uint8_t zn_link_cause_t;

#define ZN_LINK_CAUSE_NONE         0u // No cause is recorded.
#define ZN_LINK_CAUSE_REQUESTED    1u // System code or an app asked for it.
#define ZN_LINK_CAUSE_MODE_SWITCH  2u // The radio is changing mode.
#define ZN_LINK_CAUSE_LINK_LOST    3u // The association was lost.
#define ZN_LINK_CAUSE_ADDRESS_LOST 4u // The IPv4 address was lost.
#define ZN_LINK_CAUSE_TIMEOUT      5u // A deadline passed.
#define ZN_LINK_CAUSE_AUTH         6u // Authentication failed.
#define ZN_LINK_CAUSE_NOT_FOUND    7u // The access point was not found.
#define ZN_LINK_CAUSE_DRIVER       8u // The radio driver failed.
#define ZN_LINK_CAUSE_SHUTDOWN     9u // The network service is shutting down.

// The DHCP state. A receiver must reject a value that is not listed here.
typedef uint8_t zn_link_dhcp_t;

#define ZN_LINK_DHCP_OFF            0u // Neither a DHCP client nor a server runs.
#define ZN_LINK_DHCP_CLIENT_PENDING 1u // The client is waiting for a lease.
#define ZN_LINK_DHCP_CLIENT_BOUND   2u // The client holds a lease.
#define ZN_LINK_DHCP_SERVER         3u // The badge serves leases.

// Bits of the valid field, one per reading. A receiver must reject a bit that
// is not listed here.

#define ZN_LINK_HAS_MAC        1u   // mac
#define ZN_LINK_HAS_SSID       2u   // ssid and ssid_length
#define ZN_LINK_HAS_BSSID      4u   // bssid
#define ZN_LINK_HAS_CHANNEL    8u   // channel
#define ZN_LINK_HAS_RSSI       16u  // rssi
#define ZN_LINK_HAS_ADDRESS    32u  // address and netmask
#define ZN_LINK_HAS_GATEWAY    64u  // gateway
#define ZN_LINK_HAS_DNS        128u // dns
#define ZN_LINK_HAS_POWER_SAVE 256u // power_save

// A copy of the link state, passed by value. It carries no pointer and never a
// key. A reading whose valid bit is clear is zero and is reported to apps as
// None. The epoch, sequence, mode, phase, cause and dhcp fields are always
// present.
//
// While phase is STOPPING, mode is the mode that is being left. A new mode
// appears with the next phase, when nothing of the old one is left.
typedef struct {
    uint32_t interface_epoch; // life of the link and address described here
    uint32_t sequence;        // counts state changes, wrapping; a gap means missed ones
    uint32_t valid;           // ZN_LINK_HAS_* bits of the readings present
    uint8_t address[4];       // IPv4 address, network byte order
    uint8_t netmask[4];       // IPv4 netmask, network byte order
    uint8_t gateway[4];       // IPv4 gateway, network byte order
    uint8_t dns[4];           // IPv4 DNS server, network byte order
    uint8_t ssid[32];         // raw bytes, not terminated; unused bytes are zero
    uint8_t mac[6];           // local MAC address
    uint8_t bssid[6];         // BSSID of the associated access point
    int16_t rssi;             // signal strength in dBm
    uint8_t ssid_length;      // length of ssid, 0 to 32
    uint8_t channel;          // radio channel
    zn_link_mode_t mode;      // ZN_LINK_MODE_*
    zn_link_phase_t phase;    // ZN_LINK_PHASE_*
    zn_link_cause_t cause;    // ZN_LINK_CAUSE_*, why phase last changed
    zn_link_dhcp_t dhcp;      // ZN_LINK_DHCP_*
    uint8_t power_save;       // 1 if radio power saving is on, 0 if off
    uint8_t reserved[3];      // must be zero
} zn_link_snapshot_t;

#ifdef __cplusplus
#define ZN_ABI_ASSERT(cond, msg) static_assert(cond, msg)
#define ZN_ABI_ALIGNOF(type) alignof(type)
#else
#define ZN_ABI_ASSERT(cond, msg) _Static_assert(cond, msg)
#define ZN_ABI_ALIGNOF(type) _Alignof(type)
#endif

// The field sizes add up to 20 bytes, so there is no implicit padding.
ZN_ABI_ASSERT(sizeof(zn_identity_t) == 20, "zn_identity_t size");
ZN_ABI_ASSERT(ZN_ABI_ALIGNOF(zn_identity_t) == 4, "zn_identity_t alignment");
ZN_ABI_ASSERT(offsetof(zn_identity_t, vm_epoch) == 0, "zn_identity_t.vm_epoch");
ZN_ABI_ASSERT(offsetof(zn_identity_t, generation) == 4, "zn_identity_t.generation");
ZN_ABI_ASSERT(offsetof(zn_identity_t, interface_epoch) == 8, "zn_identity_t.interface_epoch");
ZN_ABI_ASSERT(offsetof(zn_identity_t, sequence) == 12, "zn_identity_t.sequence");
ZN_ABI_ASSERT(offsetof(zn_identity_t, index) == 16, "zn_identity_t.index");
ZN_ABI_ASSERT(offsetof(zn_identity_t, slot) == 18, "zn_identity_t.slot");
ZN_ABI_ASSERT(offsetof(zn_identity_t, reserved) == 19, "zn_identity_t.reserved");

// The field sizes add up to 40 bytes, so there is no implicit padding.
ZN_ABI_ASSERT(sizeof(zn_action_t) == 40, "zn_action_t size");
ZN_ABI_ASSERT(ZN_ABI_ALIGNOF(zn_action_t) == 4, "zn_action_t alignment");
ZN_ABI_ASSERT(offsetof(zn_action_t, identity) == 0, "zn_action_t.identity");
ZN_ABI_ASSERT(offsetof(zn_action_t, operation) == 20, "zn_action_t.operation");
ZN_ABI_ASSERT(offsetof(zn_action_t, offset) == 24, "zn_action_t.offset");
ZN_ABI_ASSERT(offsetof(zn_action_t, length) == 28, "zn_action_t.length");
ZN_ABI_ASSERT(offsetof(zn_action_t, value) == 32, "zn_action_t.value");
ZN_ABI_ASSERT(offsetof(zn_action_t, kind) == 36, "zn_action_t.kind");
ZN_ABI_ASSERT(offsetof(zn_action_t, reserved) == 37, "zn_action_t.reserved");

// The field sizes add up to 88 bytes, so there is no implicit padding.
ZN_ABI_ASSERT(sizeof(zn_limits_t) == 88, "zn_limits_t size");
ZN_ABI_ASSERT(ZN_ABI_ALIGNOF(zn_limits_t) == 4, "zn_limits_t alignment");
ZN_ABI_ASSERT(offsetof(zn_limits_t, stream_rx_bytes) == 0, "zn_limits_t.stream_rx_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, stream_tx_bytes) == 4, "zn_limits_t.stream_tx_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, peer_scratch_bytes) == 8, "zn_limits_t.peer_scratch_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, datagram_bytes) == 12, "zn_limits_t.datagram_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, lwip_heap_bytes) == 16, "zn_limits_t.lwip_heap_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, ws_message_bytes) == 20, "zn_limits_t.ws_message_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_head_bytes) == 24, "zn_limits_t.http_head_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_target_bytes) == 28, "zn_limits_t.http_target_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_body_bytes) == 32, "zn_limits_t.http_body_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_reply_bytes) == 36, "zn_limits_t.http_reply_bytes");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_head_ms) == 40, "zn_limits_t.http_head_ms");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_idle_ms) == 44, "zn_limits_t.http_idle_ms");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_write_ms) == 48, "zn_limits_t.http_write_ms");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_request_ms) == 52, "zn_limits_t.http_request_ms");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_keepalive_ms) == 56, "zn_limits_t.http_keepalive_ms");
ZN_ABI_ASSERT(offsetof(zn_limits_t, ws_close_ms) == 60, "zn_limits_t.ws_close_ms");
ZN_ABI_ASSERT(offsetof(zn_limits_t, tcp_pcbs) == 64, "zn_limits_t.tcp_pcbs");
ZN_ABI_ASSERT(offsetof(zn_limits_t, tcp_listeners) == 66, "zn_limits_t.tcp_listeners");
ZN_ABI_ASSERT(offsetof(zn_limits_t, tcp_pending) == 68, "zn_limits_t.tcp_pending");
ZN_ABI_ASSERT(offsetof(zn_limits_t, tcp_peers) == 70, "zn_limits_t.tcp_peers");
ZN_ABI_ASSERT(offsetof(zn_limits_t, tcp_transient) == 72, "zn_limits_t.tcp_transient");
ZN_ABI_ASSERT(offsetof(zn_limits_t, udp_pcbs) == 74, "zn_limits_t.udp_pcbs");
ZN_ABI_ASSERT(offsetof(zn_limits_t, udp_guest) == 76, "zn_limits_t.udp_guest");
ZN_ABI_ASSERT(offsetof(zn_limits_t, udp_queued) == 78, "zn_limits_t.udp_queued");
ZN_ABI_ASSERT(offsetof(zn_limits_t, ws_queued) == 80, "zn_limits_t.ws_queued");
ZN_ABI_ASSERT(offsetof(zn_limits_t, dns_lookups) == 82, "zn_limits_t.dns_lookups");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_fields) == 84, "zn_limits_t.http_fields");
ZN_ABI_ASSERT(offsetof(zn_limits_t, http_keepalive_requests) == 86, "zn_limits_t.http_keepalive_requests");

// The field sizes add up to 84 bytes, so there is no implicit padding.
ZN_ABI_ASSERT(sizeof(zn_link_snapshot_t) == 84, "zn_link_snapshot_t size");
ZN_ABI_ASSERT(ZN_ABI_ALIGNOF(zn_link_snapshot_t) == 4, "zn_link_snapshot_t alignment");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, interface_epoch) == 0, "zn_link_snapshot_t.interface_epoch");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, sequence) == 4, "zn_link_snapshot_t.sequence");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, valid) == 8, "zn_link_snapshot_t.valid");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, address) == 12, "zn_link_snapshot_t.address");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, netmask) == 16, "zn_link_snapshot_t.netmask");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, gateway) == 20, "zn_link_snapshot_t.gateway");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, dns) == 24, "zn_link_snapshot_t.dns");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, ssid) == 28, "zn_link_snapshot_t.ssid");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, mac) == 60, "zn_link_snapshot_t.mac");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, bssid) == 66, "zn_link_snapshot_t.bssid");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, rssi) == 72, "zn_link_snapshot_t.rssi");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, ssid_length) == 74, "zn_link_snapshot_t.ssid_length");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, channel) == 75, "zn_link_snapshot_t.channel");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, mode) == 76, "zn_link_snapshot_t.mode");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, phase) == 77, "zn_link_snapshot_t.phase");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, cause) == 78, "zn_link_snapshot_t.cause");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, dhcp) == 79, "zn_link_snapshot_t.dhcp");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, power_save) == 80, "zn_link_snapshot_t.power_save");
ZN_ABI_ASSERT(offsetof(zn_link_snapshot_t, reserved) == 81, "zn_link_snapshot_t.reserved");

#undef ZN_ABI_ALIGNOF
#undef ZN_ABI_ASSERT

#endif // ZENIBA_NET_ABI_H
