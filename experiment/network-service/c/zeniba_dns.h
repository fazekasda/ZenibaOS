// SPDX-License-Identifier: Apache-2.0
//
// Non-blocking DNS for the ZenibaOS network service (task P07).
//
// The pinned modlwip getaddrinfo() spins in poll_sockets() until lwIP answers,
// which can take the whole lwIP DNS retry schedule. This table starts a lookup
// with dns_gethostbyname() and lets the caller poll for the answer instead.
//
// A token names one request: bits 7-0 are the table index and bits 23-8 a
// sequence number that changes every time the entry is reused. lwIP's callback
// carries the token. A callback whose token no longer matches a pending entry
// (cancelled, reset, or the entry was reused) changes nothing and is counted
// as late. Cancel therefore frees the entry at once.
//
// All functions take the lwIP lock (PendSV suspended) around the table, so
// they may be called from either core. The callback runs inside lwIP with the
// lock implicitly held.
#pragma once

#include <stddef.h>
#include <stdint.h>

#define ZN_DNS_SLOTS 4
#define ZN_DNS_HOST_MAX 253
#define ZN_DNS_ADDR_MAX 48

#define ZN_DNS_PENDING 0
#define ZN_DNS_DONE 1
// Errors. A failed lookup returns ZN_DNS_EFAIL or an lwIP err_t (< 0) from
// dns_gethostbyname(), which are all above -100.
#define ZN_DNS_EFAIL (-100)  // lwIP reported no address
#define ZN_DNS_EINVAL (-101) // empty or oversized host name
#define ZN_DNS_EBUSY (-102)  // no free table entry
#define ZN_DNS_ESTALE (-103) // the token does not name a live request

typedef struct zn_dns_stats {
    uint32_t started;
    uint32_t resolved; // includes answers lwIP had cached
    uint32_t failed;
    uint32_t cancelled;
    uint32_t late; // callbacks for cancelled or reused entries
    uint32_t busy; // starts refused for lack of an entry
} zn_dns_stats_t;

// Starts a lookup of host[0..len). On success writes the token and returns
// ZN_DNS_PENDING or ZN_DNS_DONE.
int zn_dns_start(const char *host, size_t len, uint32_t *token);
// ZN_DNS_PENDING, or ZN_DNS_DONE with the address as a NUL-terminated string
// in out, or an error. Every result except PENDING frees the entry.
int zn_dns_poll(uint32_t token, char *out, size_t out_len);
// Frees the entry. A later callback for it is counted as late.
void zn_dns_cancel(uint32_t token);
// Frees every entry, for a new VM.
void zn_dns_reset(void);
int zn_dns_in_use(void);
void zn_dns_get_stats(zn_dns_stats_t *out);
