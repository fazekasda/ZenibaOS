// SPDX-License-Identifier: Apache-2.0
//
// The poll ioctl of the managed sockets and the `_znet_poll` module (plan row
// N58). znet_socket.h describes the sockets and the service whose readiness
// this file reports; this file binds no resolver seam. N60 resolves `select`
// to this module; until then a guest that imports the stock `select` gets the
// stock poller, which calls the ioctl below but waits by itself (see "Waits").
//
// Guest API:
//
//   poll() -> Poll
//   Poll.register(obj[, eventmask]), Poll.unregister(obj),
//   Poll.modify(obj, eventmask), Poll.poll(0) -> [(obj, flags), ...]
//   POLLIN, POLLOUT, POLLERR, POLLHUP, POLLNVAL
//
//   The names and the values are those of the vendor select module (1, 4, 8,
//   16), with POLLNVAL (32) added. register's default mask is POLLIN |
//   POLLOUT; unknown bits of a mask are dropped. Registering an object twice
//   replaces its mask and keeps its place. unregister of an object that is
//   not registered does nothing, modify of one raises OSError(ENOENT), an
//   object without a stream ioctl raises OSError at register, as the vendor
//   poller does, and a poller holds at most ZNPL_WATCH_MAX objects (ENOMEM
//   beyond).
//
//   A pass can call guest code: an io.IOBase subclass answers the poll request
//   in Python. While a pass runs, every call on the same poller (register,
//   unregister, modify, poll) raises OSError(EBUSY) and changes nothing, so
//   the pass reads arrays no one else writes, and the busy mark is cleared
//   when the pass ends by a result or by any exception. Another poller is a
//   separate pass.
//
//   poll(0) asks every registered object once, in registration order, and
//   returns the objects that have a flag, as (obj, flags) with obj the
//   registered object itself, so `item[0] is listener` holds. It makes one
//   call into the service per managed socket and nothing else: no retry, no
//   wait, no side effect on a socket, no write or read of data.
//
// Flags. The level of the socket now, by the contract of znet_socket.h
// ("poll() answers what a call would do now"). A flag is reported when the
// socket has it and the mask asks for it. POLLERR, POLLHUP and POLLNVAL are
// reported whether asked for or not, as in POSIX. POLLNVAL alone is a socket
// that is closed or that the service no longer has (the owner stopped, a
// shutdown, a reused index); it is a result, not an exception, so one dead
// socket does not hide the others. A socket of another instance raises
// OSError(EBADF), as every call on it does, and so does a service defect
// (EIO).
//
// Writable is a level, not an event. POLLOUT is reported only while a send
// would take data now: never on a listener, a stream that is new, connecting
// or finished, a stream whose window is full, or a datagram socket without a
// link. A caller that has nothing to send leaves POLLOUT out of the mask,
// registers it for the tail it could not send and drops it when the tail is
// gone. An unsent tail with the mask on a writable socket is the caller's
// loop, not a spin of this file, which does the same fixed amount of work
// for every pass.
//
// Waits. The design has no nested event loop and no blocking call. poll must
// be given the timeout 0; omitting it, None, a negative or a positive number
// raise OSError(EOPNOTSUPP) before any object is asked, and count in
// znpl_stats().rejected. ipoll and select.select are not provided. The
// ioctl itself never waits. The stock poller polls an object that has no file
// descriptor in a loop with sleeps, so the guard belongs to the module that
// replaces it: N60.
//
// Caller duties of the runtime (N45): none beyond znet_socket.h. This file
// holds no state of a socket and no lock. Nothing here is in the default
// image.

#ifndef ZENIBA_ZNET_POLL_H
#define ZENIBA_ZNET_POLL_H

#include <stdint.h>

#include "py/obj.h"

// The most objects one poller holds. The capacity table has about 25
// resources in all.
#define ZNPL_WATCH_MAX 32u

// The MP_STREAM_POLL request of a managed socket: the flags of `requested`
// the socket has, with ERR, HUP and NVAL always. MP_STREAM_ERROR with *errcode
// set for the wrong instance or a service defect.
mp_uint_t znpl_socket_poll(mp_obj_t sock, uintptr_t requested, int *errcode);

typedef struct {
    uint32_t polls;    // poll(0) passes made
    uint32_t rejected; // waits refused with EOPNOTSUPP
} znpl_stats_t;

znpl_stats_t znpl_stats(void);
// Clears the counters, with znsk_reset() when the VM starts.
void znpl_reset(void);

extern const mp_obj_module_t znpl_module;

#endif // ZENIBA_ZNET_POLL_H
