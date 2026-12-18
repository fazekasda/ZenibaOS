// SPDX-License-Identifier: Apache-2.0
//
// The system time query: one SNTP exchange for system code. Plan row N29.
// Internal to firmware/net; no guest code and no Rust code includes it, and
// nothing here is part of the ABI in net_abi.h.
//
// The V1 contract is docs/network-time.md and TimeQuery in
// experiment/network-service/zeniba_net.py. This file binds three rows:
//
// - The rules of firmware/src/net/sntp.rs (N28) decide: interval, deadline,
//   request bytes, reply checks, result, utc and rtt. They are reached
//   through zn_time_rules_t, a table of C calls, one per Sntp method. The
//   binding never parses a reply or keeps a deadline itself.
// - The resolver of resolver.c (N23) looks up the server name.
// - One UDP endpoint of udp.c (N27) carries the request and the reply.
//
// One query at a time. Nothing starts by itself: only zn_time_query starts
// one. Nothing here writes a clock or the RTC: the caller reads
// zn_time_utc() when it wants the time, and decides what to do with it.
// The answer is not authenticated.
//
// Calls, all on core 0 from system code, without the port lock held:
//
//   zn_time_query()     starts a query. The next step starts the lookup.
//   zn_time_step()      one step: link, deadline, lookup, send, up to four
//                       reads. Call it on every service poll, with or
//                       without a query, so the rules drop old clock
//                       references before they wrap.
//   zn_time_cancel()    ends the query.
//   zn_time_leave()     a leave: ends the query with the link state, and
//                       until zn_time_join, every new query ends with it.
//   zn_time_join()      a join: ends the query with the link state.
//   zn_time_shutdown()  ends the query and drops an answer already taken.
//
// Each call that ends the query releases its lookup and its endpoint before
// it returns. The clock is read right before the rules' poll, again before
// the request is built and again for each datagram, because one step of the
// service can take long.

#ifndef ZENIBA_NET_TIME_QUERY_H
#define ZENIBA_NET_TIME_QUERY_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"
#include "resolver.h"
#include "udp.h"

// Longest host name, as V1 _check_host and the resolver.
#define ZN_TIME_HOST_MAX ZN_RESOLVER_NAME_MAX
// The request and a valid reply.
#define ZN_TIME_MESSAGE 48u
#define ZN_TIME_COOKIE 8u
// Datagrams read per step (sntp.rs READS_PER_POLL, V1 TIME_READS).
#define ZN_TIME_READS 4u

// V1 result codes (zeniba_net.py), as End::v1_result in sntp.rs gives them.
#define ZN_TIME_OK            0
#define ZN_TIME_ERR_LINK      2
#define ZN_TIME_ERR_DNS       3
#define ZN_TIME_ERR_TIMEOUT   9
#define ZN_TIME_ERR_PROTOCOL 10
#define ZN_TIME_ERR_IO       13
#define ZN_TIME_ERR_CANCELLED 14
#define ZN_TIME_ERR_SHUTDOWN 16

// Refusals of zn_rules query, the Refused of sntp.rs.
#define ZN_TIME_REFUSED_NONE    0
#define ZN_TIME_REFUSED_PORT    1
#define ZN_TIME_REFUSED_RUNNING 2
#define ZN_TIME_REFUSED_TOO_SOON 3

// The rules of sntp.rs as C calls. Query identifiers are nonzero; an
// identifier that does not name the last query is ignored, as Sntp ignores
// an old QueryId. Addresses are IPv4 in network byte order, ports in host
// order. link_down is the link state, or -1 when the link can carry the
// query.
typedef struct {
    void *ctx;
    uint32_t (*wait_ms)(void *ctx, uint32_t now);
    // ZN_TIME_REFUSED_*; on NONE *id names the new query, on TOO_SOON *wait
    // holds the milliseconds left.
    int (*query)(void *ctx, uint16_t port, uint32_t now, uint32_t *id, uint32_t *wait);
    // Returns the query whose lookup starts now, else 0.
    uint32_t (*poll)(void *ctx, uint32_t now, int link_down);
    void (*lookup_refused)(void *ctx, uint32_t id, uint32_t error);
    void (*lookup_failed)(void *ctx, uint32_t id, uint32_t error, uint32_t now);
    // Fills request with ZN_TIME_MESSAGE bytes and returns true when it must
    // be sent now.
    bool (*resolved)(void *ctx, uint32_t id, uint32_t address,
                     const uint8_t cookie[ZN_TIME_COOKIE], uint32_t now, uint8_t *request);
    void (*io_failed)(void *ctx, uint32_t id, uint32_t error, uint32_t now);
    void (*datagram)(void *ctx, uint32_t id, uint32_t address, uint16_t port,
                     const uint8_t *data, size_t length, uint32_t now);
    void (*cancel)(void *ctx, uint32_t id);
    void (*link_ended)(void *ctx, uint8_t link);
    void (*shutdown)(void *ctx);
    bool (*running)(void *ctx, uint32_t id);
    // V1 (code, detail); false while the query runs or for an old id.
    bool (*result)(void *ctx, uint32_t id, uint8_t *code, uint32_t *detail);
    bool (*utc)(void *ctx, uint32_t id, uint32_t now, uint32_t *seconds);
    bool (*rtt_ms)(void *ctx, uint32_t id, int32_t *rtt);
    bool (*ignored)(void *ctx, uint32_t id, uint32_t *count);
} zn_time_rules_t;

// Port hooks. lock and unlock are the port (lwIP) lock, which udp.c needs
// held; resolver.c takes it itself. now is the wrapping millisecond clock.
// random fills n bytes or returns false.
typedef struct {
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    uint32_t (*now)(void *ctx);
    bool (*random)(void *ctx, uint8_t *out, size_t n);
    void *ctx;
} zn_time_port_t;

typedef struct {
    uint32_t queries;     // queries started
    uint32_t lookups;     // lookups handed to the resolver
    uint32_t sent;        // requests udp.c accepted
    uint32_t reads;       // datagrams taken from the endpoint
    uint32_t ended[17];   // by V1 code
    uint32_t release_errors; // resolver cancel or endpoint close refused
} zn_time_stats_t;

// One per service, in static storage. Fields are private to time_query.c;
// tests may read them.
typedef struct {
    zn_time_rules_t rules;
    zn_time_port_t port;
    zn_resolver_t *resolver;
    zn_udp_t *udp;
    zn_identity_t identity; // the system resource of the running query
    uint32_t id;            // rules query id, 0 before the first
    uint32_t operation;     // resolver operation of the lookup
    uint16_t server_port;
    bool resolving;         // the resolver holds an entry
    bool endpoint;          // udp.c holds an endpoint
    bool counted;           // the end of the query is in stats.ended
    bool left;              // zn_time_leave since the last zn_time_join
    uint8_t link;           // link state at the last step, leave or join
    uint8_t host_length;
    char host[ZN_TIME_HOST_MAX + 1];
    zn_time_stats_t stats;
} zn_time_t;

// Zeroes t. INVALID when a rules call, a port hook other than random, the
// resolver or the table is missing.
zn_status_t zn_time_init(zn_time_t *t, const zn_time_rules_t *rules,
                         const zn_time_port_t *port, zn_resolver_t *resolver,
                         zn_udp_t *udp);

// Starts a query of host[0..length) at port. identity names the system
// resource that owns the lookup and the endpoint; its interface epoch must
// be the current one. host is lowercased as V1 does and then must be 1 to
// 253 of a-z, 0-9, '.' and '-'.
//
// OK         *id names the query (nonzero).
// INVALID    bad host or port 0 (V1 ValueError).
// BUSY       a query runs (V1 NetError "running").
// WOULD_BLOCK less than 15 s since the last lookup; *wait_ms says how long.
zn_status_t zn_time_query(zn_time_t *t, const zn_identity_t *identity, const char *host,
                          size_t length, uint16_t port, uint32_t *id, uint32_t *wait_ms);

// One step. link is the V1 link state; up is false when the link cannot
// carry the query. A step after zn_time_leave and before zn_time_join treats
// the link as down even when up is true, because the driver can still
// report the old association.
void zn_time_step(zn_time_t *t, uint8_t link, bool up);

void zn_time_cancel(zn_time_t *t, uint32_t id);
void zn_time_leave(zn_time_t *t, uint8_t link);
void zn_time_join(zn_time_t *t, uint8_t link);
void zn_time_shutdown(zn_time_t *t);

// Readers, passed to the rules with a fresh clock reading where they need
// one. Each returns false while the query runs or for an old id.
bool zn_time_result(zn_time_t *t, uint32_t id, uint8_t *code, uint32_t *detail);
bool zn_time_utc(zn_time_t *t, uint32_t id, uint32_t *seconds);
bool zn_time_rtt_ms(zn_time_t *t, uint32_t id, int32_t *rtt);
bool zn_time_ignored(zn_time_t *t, uint32_t id, uint32_t *count);
uint32_t zn_time_wait_ms(zn_time_t *t);
// Whether the query holds a lookup or an endpoint.
bool zn_time_holds(const zn_time_t *t);

#endif // ZENIBA_NET_TIME_QUERY_H
