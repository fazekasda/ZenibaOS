// SPDX-License-Identifier: Apache-2.0
//
// Native name resolver over the pinned lwIP DNS client. Plan row N23.
// Internal to firmware/net; no guest code and no Rust code includes it.
//
// It reuses the V1 table of experiment/network-service/c/zeniba_dns.c and
// adds what the native service needs:
//
// - Each lookup carries the full zn_identity_t and operation of its owner.
//   A result is handed back only to a caller that presents both again.
// - An interface epoch. A lookup starts only for the current epoch. When the
//   epoch advances, every lookup of the old one ends with CANCELLED, and the
//   lwIP DNS table is flushed, so neither a cached answer nor a query still
//   in flight on the old network can answer a lookup on the new one.
// - A completion signal to the core 0 step (N15) instead of polling alone.
//
// Calls, all on core 0 and without the port lock held:
//
//   zn_resolver_start()   numeric names and cached answers complete at once;
//                         other names take a table entry and complete later.
//   zn_resolver_take()    hands back the result of a pending lookup once.
//   zn_resolver_cancel()  frees the entry at once; a late answer is counted.
//   zn_resolver_epoch()   the interface epoch advanced.
//   zn_resolver_reset()   a new VM: forgets every entry without a signal.
//
// The flush needs dns_flush_all(), which the pinned lwIP 2.2.1 lacks. It
// comes from experiment/netnative/patches/lwip-dns-flush.patch. See
// resolver.c for why no public lwIP call can replace it.

#ifndef ZENIBA_NET_RESOLVER_H
#define ZENIBA_NET_RESOLVER_H

#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"

// Table entries. V1 ZN_DNS_SLOTS. The lwIP DNS table and its request table
// hold 4 each on the device, so a fifth outstanding query could not start
// there either.
#define ZN_RESOLVER_SLOTS 4u
// Longest host name, without a trailing NUL. V1 ZN_DNS_HOST_MAX.
#define ZN_RESOLVER_NAME_MAX 253u

// The answer of a finished lookup.
typedef struct {
    uint8_t address[4]; // IPv4, network byte order
} zn_resolver_answer_t;

typedef struct {
    uint32_t started;    // lookups that took an entry, or completed at once
    uint32_t numeric;    // of started: numeric names, lwIP not asked
    uint32_t cached;     // of started: answered from the lwIP cache
    uint32_t resolved;   // lookups lwIP answered later
    uint32_t failed;     // lookups lwIP ended without an address
    uint32_t cancelled;  // pending lookups cancelled, reset or ended by an epoch
    uint32_t late;       // lwIP callbacks for an entry that no longer waits
    uint32_t busy;       // starts refused for lack of an entry
    uint32_t flushes;    // lwIP DNS flushes, one per epoch change
    uint32_t in_use_peak; // most entries in use at once
} zn_resolver_stats_t;

// Port hooks. lock and unlock are the port (lwIP) lock and are never nested.
// signal runs inside an lwIP callback, with the port lock held, when a
// pending lookup finishes or an epoch change ends it; it may only record the
// event, for example with zn_step_port_signal. It is optional.
typedef struct {
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    void (*signal)(void *ctx, const zn_identity_t *identity, uint32_t operation);
    void *ctx;
} zn_resolver_port_t;

// One entry. Private to resolver.c.
typedef struct {
    zn_identity_t identity;
    uint32_t operation;
    uint32_t address; // network byte order, once DONE
    uint16_t seq;     // changes at every use, carried in the lwIP token
    uint8_t state;
    uint8_t reserved;
} zn_resolver_entry_t;

// One per lwIP instance, in static storage. Fields are private.
typedef struct {
    zn_resolver_port_t port;
    uint32_t epoch;     // current interface epoch
    int16_t starting;   // entry whose dns_gethostbyname call runs, else -1
    zn_resolver_entry_t entries[ZN_RESOLVER_SLOTS];
    zn_resolver_stats_t stats;
} zn_resolver_t;

// Zeroes r and makes it the instance lwIP callbacks reach. Only one
// instance may be live. INVALID without lock and unlock.
zn_status_t zn_resolver_init(zn_resolver_t *r, const zn_resolver_port_t *port,
                             uint32_t interface_epoch);

// Starts a lookup of name[0..length) for identity and operation.
//
// OK         done at once; *answer holds the address. The name was a
//            numeric IPv4 address, or lwIP had a current answer cached.
// WOULD_BLOCK pending; the port signal follows, then zn_resolver_take.
// INVALID    empty, longer than ZN_RESOLVER_NAME_MAX, holds a NUL, operation
//            zero, or lwIP refused the name.
// STALE      identity.interface_epoch is not the current epoch.
// NO_SPACE   no free entry, or lwIP had no free request or UDP PCB.
// IO         lwIP has no DNS server, or ended the lookup without an address
//            before returning.
zn_status_t zn_resolver_start(zn_resolver_t *r, const zn_identity_t *identity,
                              uint32_t operation, const char *name, size_t length,
                              zn_resolver_answer_t *answer);

// OK with *answer, IO when lwIP found no address, CANCELLED when an epoch
// change ended the lookup, WOULD_BLOCK while pending. Each of OK, IO and
// CANCELLED frees the entry, so it is returned once. STALE when no entry
// matches identity and operation.
zn_status_t zn_resolver_take(zn_resolver_t *r, const zn_identity_t *identity,
                             uint32_t operation, zn_resolver_answer_t *answer);

// Frees the entry of identity and operation at once, in any state. A later
// lwIP callback for it is counted as late. OK, or STALE when nothing matches.
zn_status_t zn_resolver_cancel(zn_resolver_t *r, const zn_identity_t *identity,
                               uint32_t operation);

// The interface epoch advanced to interface_epoch. Every entry of an older
// epoch then gives CANCELLED to zn_resolver_take, also one whose answer
// arrived but was not taken yet: that address belongs to the old network.
// Owners of pending entries get one signal. Then flushes the lwIP DNS table.
// Calling it with the current epoch does nothing.
void zn_resolver_epoch(zn_resolver_t *r, uint32_t interface_epoch);

// A new VM. Frees every entry without a signal. The lwIP cache stays: the
// network did not change.
void zn_resolver_reset(zn_resolver_t *r);

// Entries in use.
unsigned zn_resolver_in_use(zn_resolver_t *r);

void zn_resolver_stats(zn_resolver_t *r, zn_resolver_stats_t *out);

#endif // ZENIBA_NET_RESOLVER_H
