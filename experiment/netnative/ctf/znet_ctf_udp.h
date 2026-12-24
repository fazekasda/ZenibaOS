// SPDX-License-Identifier: Apache-2.0
//
// UDP on the access point (task CTF16): znet.udp_listen() and the Endpoint
// object of docs/ctf-live-rounds.md. Only tufty2350-ctf compiles it. The
// service, the runtime and the znet module reach it through
// experiment/netnative/patches/ctf16-service-udp.patch and
// ctf16-runtime-udp.patch.
//
// Cores. lwIP runs on core 0 with the port lock held, and core 1 never calls
// it. A table of ZNU_ENDPOINTS places and a queue of ZNU_OUT datagrams to send
// are guarded by zno_port_lock(). Nothing is allocated, raised or signalled
// under either lock.
//
//   receive   lwIP's callback copies into the place's ring of ZNU_QUEUED and
//             frees the pbuf at once. znu_step() then signals the owner's
//             watch. A signal is made only for a queued datagram, and a queue
//             has room again only after the owner took one, so a flood makes
//             no more of them than the owner reads.
//   recvfrom  copies one datagram out of the ring, on either core, and takes
//             it off the ring once the result is made.
//   sendto    takes an entry of the queue and fills it. znu_step() sends what
//             was queued before it began.
//   close     marks the place. znu_step() sends what was queued before, then
//             removes the PCB. What still waits for ARP or memory is dropped.
//   listen    on core 1 goes through a one-place mailbox as
//             znet_http_lwip.c's listen_open() does, with the same bound.
//
// No copy from or to the guest's heap happens under the port lock.
//
// Peers. Only sources of the access point's /24 are taken, and only datagrams
// to its own address. A datagram goes only to an address of that network,
// never to its broadcast address. A destination that ARP does not know waits
// here, not in lwIP's ARP queue, so replies to made up addresses cannot hold
// lwIP's heap. It is dropped after ZNU_ARP_MS, and the
// oldest already after ZNU_ARP_CROWDED_MS while the queue is full of such.
// One that lwIP has no memory for is dropped after ZNU_MEM_MS.
//
// Ends. An endpoint ends with close(), its finaliser, the stop or replacement
// of its instance, the loss of the radio claim, the end of the access point
// or a new interface epoch, and the stop of the service (sleep, USB disk mode,
// soft reset). Its token is never given out again, so an old object cannot
// reach a new endpoint in the same place.

#ifndef ZENIBA_ZNET_CTF_UDP_H
#define ZENIBA_ZNET_CTF_UDP_H

#include <stdint.h>

#include "py/obj.h"

#define ZNU_ENDPOINTS 3u
#define ZNU_QUEUED 2u
#define ZNU_DATAGRAM 512u
#define ZNU_OUT 4u
#define ZNU_PORT_MIN 1024u

#ifndef ZNU_WAIT_MS
#define ZNU_WAIT_MS 200u
#endif
#ifndef ZNU_ARP_MS
#define ZNU_ARP_MS 500u
#endif
#ifndef ZNU_ARP_CROWDED_MS
#define ZNU_ARP_CROWDED_MS 100u
#endif
#ifndef ZNU_MEM_MS
#define ZNU_MEM_MS 500u
#endif
// A test moves the order counter of the send queue here.
#ifndef ZNU_ORDER_SEAM
#define ZNU_ORDER_SEAM(counter) ((void)0)
#endif
// A test says here that lwIP has no memory.
#ifndef ZNU_SHORT
#define ZNU_SHORT() false
#endif

// Core 0, with the network service.
void znu_start(void);
void znu_stop(void);
// Once per service step, after the radio's.
void znu_step(uint32_t now);
// The access point's interface epoch and address (network order, 0 for none).
void znu_interface(uint32_t epoch, uint32_t address);
// Either core: the instance ended or is replaced.
void znu_owner_stopped(uint8_t slot, uint32_t generation);

MP_DECLARE_CONST_FUN_OBJ_1(znu_udp_listen_obj);
#define ZNET_UDP_MODULE_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_udp_listen), MP_ROM_PTR(&znu_udp_listen_obj) },

#endif // ZENIBA_ZNET_CTF_UDP_H
