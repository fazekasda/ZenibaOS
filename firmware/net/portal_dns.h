// SPDX-License-Identifier: Apache-2.0
//
// Optional AP-only portal DNS responder (plan row N77). Internal to
// firmware/net; no guest code and no Rust code includes it, and nothing
// here is part of the ABI in net_abi.h.
//
// The optional portal of docs/network-design.md lands every name on the
// badge while it runs an access point. This responder owns one N27 UDP
// endpoint on port 53 and answers there only, never forwarding a query:
//
//   zn_portal_dns_init()      binds the responder to a UDP table and a lock.
//   zn_portal_dns_enable()    opens the endpoint on the AP netif only,
//                             while the caller confirms the AP is active.
//   zn_portal_dns_step()      takes and answers at most a bounded batch.
//   zn_portal_dns_disable()   closes the endpoint and drops queued queries.
//   zn_portal_dns_enabled()   whether the responder is listening.
//   zn_portal_dns_advertise() the DHCP hook: the AP address as DNS only
//                             while the responder is listening.
//
// Enable. The caller confirms its access point is active (ap_active) and
// passes the current interface epoch separately from the identity, so the
// epoch check in N27 is not tautological: an identity from an older epoch
// is refused as STALE. The access point interface must already be up with
// the address the caller names: an up lwIP netif that carries ap_address.
// An address alone is not proof of an access point: a station can hold
// 192.168.4.1 too, so with ap_active false enable is refused with
// WOULD_BLOCK even when that netif exists. In ordinary station mode enable
// is refused and no lwIP PCB is allocated: nothing listens on port 53 unless
// the AP is up and the caller asks. The endpoint is one N27 entry under the
// given identity; its PCB is bound to that netif with udp_bind_netif(), so
// lwIP hands it datagrams received on that interface only and sends its
// replies there.
//
// Answering. Offsets are RFC 1035. One query is read from each datagram:
//
//   - A datagram shorter than the 12-byte header, or one with QR set (a
//     response), is dropped without a reply.
//   - The opcode must be QUERY (0): another opcode gets NOTIMP.
//   - The header must hold one question: QDCOUNT 1, ANCOUNT 0 and NSCOUNT 0.
//     Anything else gets FORMERR. ARCOUNT may be nonzero (an EDNS option
//     record is common); bytes after the question are ignored and never
//     echoed.
//   - The question name must use plain labels of 1 to 63 bytes or the root
//     and end inside the datagram. A compression pointer or any label byte
//     with the upper two bits set is refused and never followed, so a
//     pointer loop costs one refusal. The wire name, terminator included,
//     is at most 255 octets.
//   - A/IN is answered with one A record holding the AP address and
//     ZN_PORTAL_DNS_TTL. Any other type or class (AAAA, MX, ANY, a non-IN
//     class) gets NOERROR with no answer, so a client falls back or fails
//     locally; the responder never resolves, forwards or redirects.
//   - A malformed query whose header was readable gets FORMERR, header
//     only. A response echoes the identifier, opcode and RD bit, sets QR,
//     sets AA on a NOERROR response, clears everything else and carries no
//     record other than the one A answer. The question is echoed byte for
//     byte; the A answer name is a pointer to offset 12.
//
// Bounds. A query datagram over ZN_PORTAL_DNS_MESSAGE_MAX bytes is dropped
// and a response never exceeds it. The N27 endpoint queues ZN_UDP_QUEUED
// datagrams; one beyond that is dropped by udp.c (zn_udp_stats
// dropped_full). One step takes at most ZN_PORTAL_DNS_BATCH datagrams, so
// one service poll is bounded. There is no timer, no retransmission and no
// per-client state.
//
// Teardown. zn_portal_dns_disable closes the N27 endpoint: its PCB is
// removed and a queued query is dropped unanswered. An interface epoch
// change ends the endpoint in udp.c (zn_udp_interface); the next step sees
// CANCELLED, frees the ended entry and reports the responder disabled. The
// caller enables again once the access point is up in the new epoch.
//
// Locks. enable, disable and step run on core 0 without the port (lwIP)
// lock held; each takes it through the port hooks and releases it before
// returning, as ap.c does. udp.c needs the lock held for every one of its
// calls. The readers (enabled, advertise) take no lock.
//
// DHCP hook. The N50 DHCP patch advertises its server address as DNS only
// while dhcp_server_t.send_dns is set; the field is off by default. N78
// assigns send_dns from zn_portal_dns_advertise(), so ordinary mode and a
// closed portal advertise no DNS option. Wiring DHCP is N78's row; this
// responder only answers the query.
#ifndef ZENIBA_NET_PORTAL_DNS_H
#define ZENIBA_NET_PORTAL_DNS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"
#include "udp.h"

// The DNS port on the access point, the TTL of the local A answer in
// seconds, the largest accepted query and response, and the datagrams one
// step answers at most.
#define ZN_PORTAL_DNS_PORT 53u
#define ZN_PORTAL_DNS_TTL 60u
#define ZN_PORTAL_DNS_MESSAGE_MAX 512u
#define ZN_PORTAL_DNS_BATCH 4u

// Port hooks: the port (lwIP) lock of the service, which udp.c needs held.
typedef struct {
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    void *ctx;
} zn_portal_dns_port_t;

// Counters, from init.
typedef struct {
    uint32_t datagrams;      // datagrams taken from the endpoint
    uint32_t answered;       // A answers sent
    uint32_t nodata;         // NOERROR responses with no answer sent
    uint32_t formerr;        // FORMERR responses sent
    uint32_t notimp;         // NOTIMP responses sent
    uint32_t dropped;        // datagrams dropped without a response
    uint32_t send_failed;    // responses udp.c refused
    uint32_t refused;        // enable calls refused
    uint32_t release_errors; // an endpoint close that failed
} zn_portal_dns_stats_t;

// One per service, in static storage. Zero it with zn_portal_dns_init.
// Fields are private to portal_dns.c; tests may read them.
typedef struct {
    zn_udp_t *udp;
    zn_portal_dns_port_t port;
    zn_identity_t identity; // the endpoint's identity while enabled
    uint32_t address;       // AP IPv4 in network byte order, as udp.c uses
    bool enabled;           // listening on the AP netif
    zn_portal_dns_stats_t stats;
} zn_portal_dns_t;

// Zeroes d. INVALID when the table, the port hooks or d is missing.
zn_status_t zn_portal_dns_init(zn_portal_dns_t *d, zn_udp_t *udp,
                               const zn_portal_dns_port_t *port);

// Starts listening on port 53 of the up netif that has ap_address (network
// byte order, as zn_udp_send and zn_udp_meta_t.address use). identity names
// the N27 endpoint the responder owns; its interface epoch must equal
// interface_epoch, the current one, and ap_active must confirm the caller's
// access point is active.
//
// OK        endpoint open, bound to the AP netif and listening.
// INVALID   missing or zero-reserved identity, or an address that is 0,
//           broadcast or multicast.
// STALE     the identity belongs to another interface epoch.
// BUSY      already listening, or the identity's index or port is in use.
// WOULD_BLOCK ap_active is false, or no up netif carries ap_address
//           (station mode, or the access point is not up yet); no PCB
//           stays allocated.
// other     the udp.c status of the failed open.
zn_status_t zn_portal_dns_enable(zn_portal_dns_t *d, const zn_identity_t *identity,
                                 uint32_t interface_epoch, uint32_t ap_address,
                                 bool ap_active);

// Closes the endpoint and drops queued queries unanswered. OK when already
// disabled. If the close reports an error the responder is still disabled
// and the error is returned.
zn_status_t zn_portal_dns_disable(zn_portal_dns_t *d);

// Answers at most ZN_PORTAL_DNS_BATCH queued queries. Does nothing while
// disabled. An endpoint ended by an interface epoch change stops the
// responder here and frees its entry.
void zn_portal_dns_step(zn_portal_dns_t *d);

// True while the responder owns a listening endpoint.
bool zn_portal_dns_enabled(const zn_portal_dns_t *d);

// True and, when address is not NULL, the AP IPv4 address (network byte
// order) only while the responder is listening. False before enable and
// after disable, so the DHCP DNS option is advertised only with the portal.
bool zn_portal_dns_advertise(const zn_portal_dns_t *d, uint32_t *address);

#endif // ZENIBA_NET_PORTAL_DNS_H
