// SPDX-License-Identifier: Apache-2.0
//
// Nonblocking stream and datagram socket objects (plan row N57), the
// `_znet_socket` module: the object layer of the managed `socket` module of
// docs/network-design.md "MicroPython compatibility". This file binds no
// resolver seam and installs nothing in a guest's module cache; N60 resolves
// `socket` to this module, N58 (znet_poll.c) adds the poll ioctl and the
// poller, and N52 owns the radio bindings. Nothing here is in the default image.
//
// Guest API (AF_INET only; IPv6 is outside the first public socket API):
//
//   socket(af=AF_INET, type=SOCK_STREAM, proto=0)
//       Always nonblocking, from creation and for accepted streams. AF_INET6
//       raises EAFNOSUPPORT, a type other than SOCK_STREAM and SOCK_DGRAM
//       EOPNOTSUPP, a protocol that does not match the type EINVAL, no
//       network service ENODEV, a full resource table ENOMEM. System code
//       (no bound instance) raises ValueError.
//   bind((host, port)), listen([backlog]), accept(), connect((host, port))
//       host is a dotted IPv4 quad, or "" for the wildcard in bind. A name
//       raises ValueError("invalid arguments"): named lookup is N60. Out of
//       range ports raise ValueError. bind reserves the local endpoint before
//       it returns (EADDRINUSE on a collision); a failure the service can
//       only find later is reported through readiness and the socket error.
//       listen clamps backlog to 1..ZNSK_BACKLOG_MAX. accept returns
//       (socket, (host, port)) and raises EAGAIN when nothing is queued or
//       ENOMEM when admission refused the connection (it is gone, nothing is
//       evicted, and the next accept looks at the next one). connect on a
//       stream always raises EINPROGRESS first, then EALREADY while it runs
//       and EISCONN once up; the outcome is read with SO_ERROR. connect on a
//       datagram socket fixes the peer and returns.
//   send(data[, flags]) -> n, recv(n[, flags]) -> bytes
//   sendto(data, (host, port)) -> n, recvfrom(n[, flags]) -> (bytes, (host, port))
//   readinto(buf[, n]) -> n or None, write(buf) -> n or None
//       Partial I/O. send returns how many bytes were taken, from 0 to
//       min(len, ZNSK_IO_MAX); recv returns what is queued, at most n and at
//       most ZNSK_IO_MAX. A call that cannot proceed raises EAGAIN, except
//       readinto and write, which return None. write repeats the call until
//       the data is taken or the service blocks, then answers with the
//       count so far, or None when nothing was taken. EOF on a stream is
//       b"" from recv and 0 from readinto, repeated. A datagram socket keeps
//       packet boundaries: send and sendto take exactly one datagram, all or
//       an error (EINVAL over the datagram limit, ENOMEM without buffers),
//       recv, recvfrom and readinto take exactly one and drop what does not
//       fit. A zero-length datagram is data: send(b"") and sendto(b"", addr)
//       send one (write never does) and recv returns b"". flags may be 0 or
//       MSG_DONTWAIT; anything else, MSG_PEEK included, raises EOPNOTSUPP.
//       A MemoryError that follows a successful take loses that data, as in
//       the vendor port.
//   getsockname(), getpeername()   (host, port); ENOTCONN without a peer.
//   setblocking(False), settimeout(0), gettimeout() -> 0
//       Other blocking modes raise OSError(EOPNOTSUPP); a negative timeout
//       raises ValueError.
//   setsockopt(level, option, value), getsockopt(level, option)
//       SOL_SOCKET: SO_REUSEADDR and SO_BROADCAST (0 or 1; broadcast only on
//       a datagram socket), getsockopt SO_ERROR (the pending error of the
//       socket as an errno number, 0 for none, cleared by the read) and
//       SO_TYPE. IPPROTO_IP, datagram sockets only: IP_ADD_MEMBERSHIP and
//       IP_DROP_MEMBERSHIP with 8 bytes, the group then the interface
//       address (0.0.0.0 for the current interface), and IP_MULTICAST_TTL
//       0 to 255. Every other level or option raises EOPNOTSUPP; a value of
//       the wrong form raises ValueError.
//   close(), the context manager and the finaliser close the socket. A
//       second close is a no-op; any other call on a closed socket raises
//       EBADF. A socket that is garbage collected unclosed is closed by its
//       finaliser, and an owner that stops loses all of its sockets at once
//       (znsk_owner_stopped).
//   Attributes: truncated (the last datagram taken lost bytes), resource
//       (index, sequence) of the socket, which are the first two fields of
//       a znet.events() resource record, and closed.
//
// A socket belongs to the instance that created it (the identity names slot
// and generation) and so does the stream accept() returns. A call from
// another instance raises EBADF, system code is allowed. Errors are OSError
// with the errno numbers of the port (py/mperrno.h); the mapping from the
// service's ZNSK_E_* is one table in znet_socket.c, and from zn_status_t one
// function, znsk_error_from_status().
//
// The service. This file makes every decision about Python objects and none
// about the network. What an address or a group means, admission, buffering,
// lwIP and readiness belong to the table below, which N45 fills over the
// transport rows: UDP endpoints (udp.h, N27), the TCP rows (N30 to N33, N54)
// and multicast (multicast.h, N53), with the N56 admission table. Every call
// may run on either core's dispatcher or from the garbage collector. The
// service guards its own state with a short lock, holds none of it while it
// copies into or out of a buffer it was given and never calls back into
// this file, never blocks and never allocates guest memory. Results are
// 0 or a count on success and -ZNSK_E_* on failure.
//
// Duties of the service, each checked by the host fixture's model:
//
//  - open() creates one resource for (slot, generation) and returns its
//    full identity. A stream holds no lwIP PCB and no admission entry until
//    connect() or listen(). A datagram socket takes a UDP endpoint when it
//    is bound, or at its first sendto or connect (autobind to an ephemeral
//    port). NO_SPACE of any table is ZNSK_E_NOMEM and leaves nothing held.
//  - connect() on a stream admits the connection first (N56 admit as a
//    durable peer of the owner) and releases the entry if lwIP then fails.
//    A refusal is ZNSK_E_NOMEM, never an eviction.
//  - accept() takes the oldest queued connection of the listener, admits it
//    (N56 accept as durable) under a new identity of the same owner, and
//    tracks it for readiness. The child is an ordinary stream that does not
//    depend on the listener: closing the listener afterwards leaves it
//    open, and each is closed once. A refusal aborts that connection, calls
//    N56 release and returns ZNSK_E_NOMEM; the connection is consumed.
//  - close() frees the resource, once and without blocking: the PCB is
//    closed gracefully or aborted, N56 release or begin_close is called, the
//    UDP endpoint is closed and every multicast membership of the resource
//    is released (zn_mcast_release). STALE is not an error. After
//    owner_stopped() and shutdown() every resource of the owner, or of
//    all, is gone the same way and no guest object is touched.
//  - poll() answers what a call would do now, as a level and without a
//    side effect: it moves no data, clears no error and starts no work, and
//    it never blocks. It sets, over ZNSK_READY_*:
//      IN   a read would not raise EAGAIN because something can be taken:
//           stream bytes, EOF, a queued connection (listener), a datagram
//           (empty ones included), or a terminal error or an ended
//           resource that the read would report. Nothing else: a new,
//           connecting or failed-to-connect stream is not readable.
//      OUT  a send would take at least one byte, or one datagram, now.
//           Never for a listener, a stream that is new, connecting, failed
//           or ended, a stream whose window or buffer is full, or a
//           datagram socket without a link. Set again only when capacity
//           returns or the connect completes.
//      ERR  an error is pending (what SO_ERROR would read: a failed
//           connect, a reset, a timeout) or the resource ended with its
//           interface epoch. The read of SO_ERROR clears the pending part.
//      HUP  the stream is finished by an error or by its interface epoch.
//           The peer's FIN alone is IN (EOF), not HUP.
//    A resource that does not exist (stale identity) is -ZNSK_E_BADF; no
//    other error is allowed. The object layer maps BADF to POLLNVAL, and a
//    value with any other bit, or any other error, is a service defect.
//  - An address change or a link down ends the resources of the old
//    interface epoch (zn_udp_interface, zn_tcp_listen_interface,
//    zn_mcast_interface, N56 release_old_interface). Their calls then fail
//    with ZNSK_E_CONNABORTED until the guest closes them; nothing is
//    migrated to the new interface. A wildcard bind covers the current
//    interface epoch only.
//  - Memberships (option JOIN and LEAVE) need a bound datagram socket
//    (ZNSK_E_INVAL otherwise) and belong to its endpoint, so they end with
//    it. The first join opts the endpoint in to multicast receive
//    (zn_udp_multicast). Joining a group twice is ZNSK_E_ADDRINUSE; leaving
//    a group that was not joined is ZNSK_E_INVAL. A group that mDNS or
//    another endpoint holds keeps its other users when this one leaves.
//  - The first sendto to a multicast group opts the endpoint in to
//    multicast send with TTL 1 (N53); IP_MULTICAST_TTL changes it.
//  - Target admission stays gated: Config::TARGET is refused by
//    admission.rs until its lwIP contract is verified (see "Before
//    enabling TARGET" there), so no service on the badge can be built over
//    it yet. This row only fixes what the binding asks of the service.
//
// Caller duties of the runtime (N45), as for zeniba_net_legacy.h:
//  - znsk_bind() once at boot before any instance runs. NULL unbinds.
//  - znsk_owner_stopped() for every Stop of an instance, beside
//    zo_stop_slot(). znsk_shutdown() before a soft reset. znsk_reset() when
//    the VM starts.
//  - The module is added to an image only by N45. The default image and the
//    V1 candidate do not carry it.

#ifndef ZENIBA_ZNET_SOCKET_H
#define ZENIBA_ZNET_SOCKET_H

#include <stdbool.h>
#include <stdint.h>

#include "net_abi.h"

// The most one send, recv or readinto step moves, in bytes. A stream write
// repeats steps; a datagram is never cut to it. Chosen below one MSS of
// buffer so a step stays short.
#define ZNSK_IO_MAX 2048u
// listen() clamps the backlog to this. Equal to ZN_TCP_LISTEN_BACKLOG_MAX.
#define ZNSK_BACKLOG_MAX 4u

// Kinds of socket.
#define ZNSK_STREAM 1u
#define ZNSK_DGRAM  2u

// Readiness bits of the service's poll(). They are the values of
// MP_STREAM_POLL_RD, _WR, _ERR, _HUP and _NVAL, which znet_poll.c checks.
// NVAL is made by the object layer and a service never returns it.
#define ZNSK_READY_IN   0x01u
#define ZNSK_READY_OUT  0x04u
#define ZNSK_READY_ERR  0x08u
#define ZNSK_READY_HUP  0x10u
#define ZNSK_READY_NVAL 0x20u
#define ZNSK_READY_MASK (ZNSK_READY_IN | ZNSK_READY_OUT | ZNSK_READY_ERR | ZNSK_READY_HUP)

// Options of the service's option(). Addresses are 32-bit numbers with the
// first octet most significant.
#define ZNSK_OPT_REUSEADDR 1u // a = 0 or 1
#define ZNSK_OPT_BROADCAST 2u // a = 0 or 1, datagram only
#define ZNSK_OPT_MCAST_TTL 3u // a = 0 to 255, datagram only
#define ZNSK_OPT_JOIN      4u // a = group, b = interface address or 0
#define ZNSK_OPT_LEAVE     5u // a = group, b = interface address or 0

// Service error codes: the failures of every service function, negated.
// A receiver rejects any other value as ZNSK_E_IO. They are not errno
// numbers and not zn_status_t: znet_socket.c maps them, once, to the errno
// of the port. The right column is that errno.
#define ZNSK_E_AGAIN       1  // EAGAIN: nothing can proceed now
#define ZNSK_E_INPROGRESS  2  // EINPROGRESS: the connect is under way
#define ZNSK_E_ALREADY     3  // EALREADY: a connect is already under way
#define ZNSK_E_ISCONN      4  // EISCONN
#define ZNSK_E_NOTCONN     5  // ENOTCONN
#define ZNSK_E_INVAL       6  // EINVAL
#define ZNSK_E_BADF        7  // EBADF: the identity names no live resource
#define ZNSK_E_ADDRINUSE   8  // EADDRINUSE
#define ZNSK_E_NOMEM       9  // ENOMEM: a bounded table, buffer or cap is full
#define ZNSK_E_CONNRESET   10 // ECONNRESET
#define ZNSK_E_CONNREFUSED 11 // ECONNREFUSED
#define ZNSK_E_CONNABORTED 12 // ECONNABORTED: ended locally, also by an interface change
#define ZNSK_E_TIMEDOUT    13 // ETIMEDOUT
#define ZNSK_E_PIPE        14 // EPIPE: sending after the connection ended
#define ZNSK_E_MSGSIZE     15 // EINVAL: datagram over the limit
#define ZNSK_E_NETDOWN     16 // EHOSTUNREACH: no link or address (port has no ENETDOWN)
#define ZNSK_E_HOSTUNREACH 17 // EHOSTUNREACH
#define ZNSK_E_OPNOTSUPP   18 // EOPNOTSUPP
#define ZNSK_E_ADDRNOTAVAIL 19 // EINVAL: not a local address (port has no EADDRNOTAVAIL)
#define ZNSK_E_IO          20 // EIO

// An IPv4 address and port. ip is in transmission order (first octet first),
// port in host order.
typedef struct {
    uint8_t ip[4];
    uint16_t port;
} znsk_addr_t;

// What recvfrom() reports about the datagram it took.
typedef struct {
    znsk_addr_t from;
    uint16_t size;     // payload size on the wire
    uint8_t truncated; // 1 when fewer bytes than size were copied
} znsk_meta_t;

typedef struct {
    // A new resource of kind ZNSK_STREAM or ZNSK_DGRAM for the instance.
    int32_t (*open)(void *ctx, uint8_t slot, uint32_t generation, uint8_t kind, zn_identity_t *out);
    // Frees the resource. 0 for a resource that is already gone. Never fails
    // for a live one, never blocks and sends no event.
    int32_t (*close)(void *ctx, const zn_identity_t *id);
    int32_t (*bind)(void *ctx, const zn_identity_t *id, const znsk_addr_t *local);
    // backlog is 1 to ZNSK_BACKLOG_MAX.
    int32_t (*listen)(void *ctx, const zn_identity_t *id, uint8_t backlog);
    // 0 with the child's identity and the peer, or -ZNSK_E_AGAIN.
    int32_t (*accept)(void *ctx, const zn_identity_t *id, zn_identity_t *child, znsk_addr_t *peer);
    // Stream: -ZNSK_E_INPROGRESS when started, -ZNSK_E_ALREADY while it
    // runs, -ZNSK_E_ISCONN once up, 0 never. Datagram: 0.
    int32_t (*connect)(void *ctx, const zn_identity_t *id, const znsk_addr_t *remote);
    // Stream: bytes taken (0 only for len 0), len at most ZNSK_IO_MAX.
    int32_t (*send)(void *ctx, const zn_identity_t *id, const void *buf, uint32_t len);
    // Stream: bytes copied, 0 for EOF, -ZNSK_E_AGAIN when nothing is queued.
    // cap is 1 to ZNSK_IO_MAX. Queued bytes come before an error or EOF.
    int32_t (*recv)(void *ctx, const zn_identity_t *id, void *buf, uint32_t cap);
    // Datagram: len bytes sent, to the peer when to is NULL. len 0 is valid.
    int32_t (*sendto)(void *ctx, const zn_identity_t *id, const void *buf, uint32_t len,
                      const znsk_addr_t *to);
    // Datagram: bytes copied, 0 to cap. Takes one datagram or none; the
    // rest of it is dropped. -ZNSK_E_AGAIN when none is queued.
    int32_t (*recvfrom)(void *ctx, const zn_identity_t *id, void *buf, uint32_t cap,
                        znsk_meta_t *meta);
    // Local name, or the peer when `peer` is set (-ZNSK_E_NOTCONN without).
    int32_t (*name)(void *ctx, const zn_identity_t *id, bool peer, znsk_addr_t *out);
    // ZNSK_OPT_*. -ZNSK_E_OPNOTSUPP for an option the kind does not have.
    int32_t (*option)(void *ctx, const zn_identity_t *id, uint8_t option, uint32_t a, uint32_t b);
    // Readiness, see the duties above: 0 with ZNSK_READY_* bits in *ready,
    // or -ZNSK_E_BADF for an identity that names no live resource. One
    // short, nonblocking call per question, never a wait or a retry.
    int32_t (*poll)(void *ctx, const zn_identity_t *id, uint32_t *ready);
    // Reads and clears the pending error: 0 or -ZNSK_E_*.
    int32_t (*take_error)(void *ctx, const zn_identity_t *id);
    // The instance stopped: free every resource it owns, silently.
    void (*owner_stopped)(void *ctx, uint8_t slot, uint32_t generation);
    // Free every resource, silently.
    void (*shutdown)(void *ctx);
} znsk_service_t;

// Installs the service. NULL unbinds; socket() then raises ENODEV.
void znsk_bind(const znsk_service_t *service, void *ctx);
// The instance stopped, see the caller duties above.
void znsk_owner_stopped(uint8_t slot, uint32_t generation);
void znsk_shutdown(void);
// Clears the counters. Objects live in the VM and start empty with it.
void znsk_reset(void);

// The operations whose mapping from zn_status_t differs.
#define ZNSK_OP_GENERIC 0u
#define ZNSK_OP_BIND    1u // also listen
#define ZNSK_OP_CONNECT 2u
#define ZNSK_OP_SEND    3u // send, sendto

// The explicit mapping of an internal status to a service error, for the
// service's adapters (net_abi.h: statuses are not errno values):
//   OK -> 0            WOULD_BLOCK -> AGAIN (INPROGRESS for CONNECT)
//   INVALID -> INVAL   STALE -> BADF      CANCELLED -> CONNABORTED
//   BUSY -> ADDRINUSE for BIND, ALREADY for CONNECT, AGAIN otherwise
//   NO_SPACE -> NOMEM  CLOSED -> PIPE for SEND, NOTCONN otherwise
//   IO -> IO           anything else -> IO
// Returns 0 or a negative ZNSK_E_*.
int32_t znsk_error_from_status(uint8_t op, zn_status_t status);

typedef struct {
    uint32_t opened;     // resources the service created, accepted ones included
    uint32_t accepted;   // of them, by accept()
    uint32_t refused;    // open or accept refused with ZNSK_E_NOMEM
    uint32_t closed;     // resources closed through the service
    uint32_t finalised;  // of them, closed by the finaliser
    uint32_t bad_result; // service results that were out of range or unknown
} znsk_stats_t;

znsk_stats_t znsk_stats(void);

// The identity of a socket object, false for any other object or a closed
// socket. Include py/obj.h first.
#ifdef MP_OBJ_NULL
bool znsk_identity(mp_obj_t obj, zn_identity_t *out);

// The readiness of a socket object, for N58's poll ioctl: 0 with
// ZNSK_READY_* bits in *ready, or the port's errno number. A closed socket,
// a resource the service no longer knows and an unbound service are 0 with
// ZNSK_READY_NVAL alone. A call from another instance than the owner is
// EBADF, as for every other call, and a service defect is EIO (counted in
// bad_result). Asks the service once and never raises.
int znsk_ready(mp_obj_t obj, uint32_t *ready);
#endif

#endif // ZENIBA_ZNET_SOCKET_H
