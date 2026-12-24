// SPDX-License-Identifier: Apache-2.0
//
// UDP on the access point (task CTF16). See znet_ctf_udp.h.

#include <stdatomic.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/mphal.h"
#include "py/runtime.h"

#include "lwip/etharp.h"
#include "lwip/ip4.h"
#include "lwip/pbuf.h"
#include "lwip/udp.h"

#include "cyw43.h"
#include "pico/multicore.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_supervisor.h"
#include "znet_ctf_radio.h"
#include "znet_ctf_udp.h"
#include "znet_radio.h"
#include "znet_radio_service.h"

// Host tests replace these, as for znet_http_lwip.c.
#ifndef ZNU_CORE
#define ZNU_CORE() get_core_num()
#endif
#ifndef ZNU_RELAX
#define ZNU_RELAX() __asm__ volatile("" ::: "memory")
#endif
// Places where a test lets the other core act.
#ifndef ZNU_HOOK
#define ZNU_HOOK(point) ((void)0)
#endif

// OPEN: the guest's. CLOSING: closed by the guest, what it queued still goes
// out. ENDING: the owner is gone. Core 0 removes the PCB and frees the place.
enum { FREE = 0, OPEN, CLOSING, ENDING };

typedef struct {
    uint32_t address; // network order
    uint16_t port;
    uint16_t length;
    uint8_t data[ZNU_DATAGRAM];
} datagram_t;

typedef struct {
    uint8_t state;
    uint8_t slot; // the owner's instance slot
    uint8_t head, count;
    bool ready; // a datagram was queued since the last signal
    uint16_t port;
    uint32_t token; // the object's name for it, 0 while FREE
    uint32_t generation, claim;
    struct udp_pcb *pcb; // core 0's
    datagram_t ring[ZNU_QUEUED];
} place_t;

typedef struct {
    uint32_t token; // 0 for a free entry
    uint32_t order;
    uint32_t since; // when ARP was asked
    uint32_t stuck_since; // when lwIP first had no memory for it
    uint32_t generation;
    uint8_t slot;
    // The sender copies into it, without the lock. Only the sender frees it
    // then, or check_owners() once its instance is gone.
    bool filling;
    bool asked, stuck;
    datagram_t d;
} out_t;

static struct {
    bool running;
    uint32_t epoch, address; // of the access point; the address is 0 while down
    uint32_t counter, order;
    place_t places[ZNU_ENDPOINTS];
    out_t out[ZNU_OUT];
} U;

enum { IDLE = 0, POSTED, TAKEN, DONE };

static struct {
    _Atomic uint32_t state;
    // Core 1 writes these before POSTED; core 0 the rest before DONE.
    uint16_t port;
    uint8_t slot;
    uint32_t generation;
    int rc;
    uint32_t token;
    uint32_t done_ms;
} M;

typedef struct {
    mp_obj_base_t base;
    uint32_t token;
    uint16_t port;
} endpoint_t;

static bool move(uint32_t from, uint32_t to) {
    return atomic_compare_exchange_strong(&M.state, &from, to);
}

// The place of a token while it is in one of the states. The port lock of
// zeniba_net_ops is held.
static place_t *place_of(uint32_t token) {
    uint32_t i = token & 0xffu;
    return token != 0 && i < ZNU_ENDPOINTS && U.places[i].token == token ? &U.places[i] : NULL;
}

static place_t *open_place(uint32_t token) {
    place_t *e = place_of(token);
    return e != NULL && e->state == OPEN ? e : NULL;
}

// Either core marks an end, so core 0 reads the state under the lock too.
static uint8_t state_of(const place_t *e) {
    uint32_t irq = zno_port_lock();
    uint8_t state = e->state;
    zno_port_unlock(irq);
    return state;
}

// ---- receive, core 0 with the lwIP lock held --------------------------------

static bool in_network(uint32_t address, uint32_t own) {
    // The access point's network is a /24 (docs/ctf-radio.md).
    uint32_t mask = PP_HTONL(0xffffff00u);
    uint32_t host = lwip_ntohl(address) & 0xffu;
    return own != 0 && ((address ^ own) & mask) == 0 && host != 0 && host != 0xffu;
}

static void znu_recv(void *arg, struct udp_pcb *pcb, struct pbuf *p, const ip_addr_t *addr, u16_t port) {
    place_t *e = arg;
    uint32_t source = ip4_addr_get_u32(ip_2_ip4(addr));
    uint32_t dest = ip4_addr_get_u32(ip4_current_dest_addr());
    uint32_t irq = zno_port_lock();
    if (e->state == OPEN && e->pcb == pcb && port != 0 && p->tot_len <= ZNU_DATAGRAM &&
        dest == U.address && source != U.address && in_network(source, U.address) && e->count < ZNU_QUEUED) {
        datagram_t *d = &e->ring[(e->head + e->count) % ZNU_QUEUED];
        d->length = pbuf_copy_partial(p, d->data, p->tot_len, 0);
        d->address = source;
        d->port = port;
        e->count++;
        e->ready = true;
    }
    zno_port_unlock(irq);
    pbuf_free(p);
}

// ---- the places, core 0 -----------------------------------------------------

// Removes the PCB and frees the place with what it queued.
static void release(place_t *e) {
    CYW43_THREAD_ENTER
    if (e->pcb != NULL) {
        udp_recv(e->pcb, NULL, NULL);
        udp_remove(e->pcb);
        e->pcb = NULL;
    }
    uint32_t irq = zno_port_lock();
    for (uint32_t i = 0; i < ZNU_OUT; i++) {
        if (U.out[i].token == e->token && !U.out[i].filling) {
            U.out[i].token = 0;
        }
    }
    e->state = FREE;
    e->token = 0;
    e->count = 0;
    e->ready = false;
    zno_port_unlock(irq);
    CYW43_THREAD_EXIT
}

static void release_all(void) {
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        if (state_of(&U.places[i]) != FREE) {
            release(&U.places[i]);
        }
    }
}

static bool runs(uint8_t slot, uint32_t generation) {
    return zeniba_sv_occupant(slot) == generation && zeniba_sv_phase(slot) != ZENIBA_PHASE_STOPPING;
}

// The radio's holder, if it is this instance and still runs.
static __attribute__((noinline)) bool udp_holds(uint8_t slot, uint32_t generation, uint32_t *claim) {
    znr_grant_t g;
    const znr_service_t *radio = znr_radio_service_table();
    if (radio == NULL || radio->holder(NULL, &g) == 0 || g.slot != slot || g.generation != generation ||
        !runs(slot, generation)) {
        return false;
    }
    *claim = g.sequence;
    return true;
}

static void drop(out_t *o) {
    uint32_t irq = zno_port_lock();
    o->token = 0;
    o->filling = false;
    zno_port_unlock(irq);
}

// Ends what has no right to live any more.
static void check_owners(void) {
    // An instance that was reset in the middle of sendto() left its entry. Core
    // 1 writes these fields, so they are read and compared under the lock.
    for (uint32_t i = 0; i < ZNU_OUT; i++) {
        out_t *o = &U.out[i];
        uint32_t irq = zno_port_lock();
        bool filling = o->filling;
        uint32_t token = o->token, generation = o->generation;
        uint8_t slot = o->slot;
        zno_port_unlock(irq);
        if (filling && zeniba_sv_occupant(slot) != generation) {
            irq = zno_port_lock();
            if (o->filling && o->token == token && o->slot == slot && o->generation == generation) {
                o->token = 0;
                o->filling = false;
            }
            zno_port_unlock(irq);
        }
    }
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        place_t *e = &U.places[i];
        uint32_t irq = zno_port_lock();
        uint8_t state = e->state, slot = e->slot;
        uint32_t generation = e->generation, claimed = e->claim;
        zno_port_unlock(irq);
        uint32_t claim = 0;
        if (state == ENDING || (state != FREE &&
            (!znrc_engaged() || !udp_holds(slot, generation, &claim) || claim != claimed))) {
            release(e);
        }
    }
}

// ---- send, core 0 -----------------------------------------------------------

// The oldest entry that is not in `done` and was queued at `last` or before.
// The order counter wraps, so ages are compared as differences.
static out_t *oldest(uint32_t done, uint32_t last) {
    out_t *found = NULL;
    for (uint32_t i = 0; i < ZNU_OUT; i++) {
        out_t *o = &U.out[i];
        if (o->token != 0 && !o->filling && (done >> i & 1u) == 0 && (int32_t)(last - o->order) >= 0 &&
            (found == NULL || (int32_t)(o->order - found->order) < 0)) {
            found = o;
        }
    }
    return found;
}

// True once an entry that lwIP has no memory for has waited long enough.
static bool no_memory(out_t *o, uint32_t now) {
    if (!o->stuck) {
        o->stuck = true;
        o->stuck_since = now;
    }
    return (uint32_t)(now - o->stuck_since) >= ZNU_MEM_MS;
}

// True once the entry is done with: sent, or not worth another try. The lwIP
// lock is held.
static bool try_send(out_t *o, struct udp_pcb *pcb, uint32_t now) {
    ip_addr_t to;
    // Through a pointer: the lwIP macro tests its argument, and -Werror=address
    // refuses that test on the address of a local.
    ip_addr_t *pto = &to;
    ip_addr_set_ip4_u32(pto, o->d.address);
    struct netif *netif = ip4_route(ip_2_ip4(pto));
    if (netif == NULL) {
        return true;
    }
    struct eth_addr *mac;
    const ip4_addr_t *found;
    if ((netif->flags & NETIF_FLAG_ETHARP) != 0 && etharp_find_addr(netif, ip_2_ip4(pto), &mac, &found) < 0) {
        if (!o->asked) {
            o->asked = true;
            o->since = now;
            (void)etharp_request(netif, ip_2_ip4(pto));
        }
        return (uint32_t)(now - o->since) >= ZNU_ARP_MS;
    }
    struct pbuf *p = ZNU_SHORT() ? NULL : pbuf_alloc(PBUF_TRANSPORT, o->d.length, PBUF_RAM);
    if (p == NULL) {
        return no_memory(o, now); // else the next step tries again
    }
    (void)pbuf_take(p, o->d.data, o->d.length);
    err_t err = udp_sendto(pcb, p, pto, o->d.port);
    pbuf_free(p);
    return err != ERR_MEM || no_memory(o, now);
}

// One pass takes only what was queued before it began, so a guest that sends
// without end cannot keep core 0 here. Only core 0 frees a filled entry, and a
// sender fills only free ones, so its contents hold still without the lock.
static void send_queued(uint32_t now) {
    uint32_t done = 0, waiting = 0;
    out_t *first = NULL;
    uint32_t irq = zno_port_lock();
    uint32_t last = U.order;
    zno_port_unlock(irq);
    CYW43_THREAD_ENTER
    for (;;) {
        irq = zno_port_lock();
        out_t *o = oldest(done, last);
        place_t *e = o != NULL ? place_of(o->token) : NULL;
        struct udp_pcb *pcb = e != NULL && (e->state == OPEN || e->state == CLOSING) ? e->pcb : NULL;
        zno_port_unlock(irq);
        if (o == NULL) {
            break;
        }
        done |= 1u << (o - U.out);
        if (pcb == NULL || try_send(o, pcb, now)) {
            drop(o);
        } else {
            first = first == NULL ? o : first;
            waiting++;
        }
        ZNU_HOOK("udp-drain");
    }
    CYW43_THREAD_EXIT
    if (waiting == ZNU_OUT && first->asked && (uint32_t)(now - first->since) >= ZNU_ARP_CROWDED_MS) {
        drop(first); // room for a peer that ARP knows
    }
}

// ---- listen -----------------------------------------------------------------

static __attribute__((noinline)) int znu_bind_pcb(place_t *e, uint16_t port) {
    int rc = MP_ENOMEM;
    CYW43_THREAD_ENTER
    struct udp_pcb *pcb = udp_new_ip_type(IPADDR_TYPE_V4);
    if (pcb != NULL) {
        ip_addr_t own;
        ip_addr_t *pown = &own;
        ip_addr_set_ip4_u32(pown, U.address);
        err_t err = udp_bind(pcb, pown, port);
        if (err == ERR_OK) {
            udp_recv(pcb, znu_recv, e);
            e->pcb = pcb;
            rc = 0;
        } else {
            udp_remove(pcb);
            rc = err == ERR_USE ? MP_EADDRINUSE : MP_EIO;
        }
    }
    CYW43_THREAD_EXIT
    return rc;
}

static int udp_open(uint16_t port, uint8_t slot, uint32_t generation, uint32_t *token) {
    uint32_t claim;
    if (!U.running) {
        return MP_ENODEV;
    }
    if (!udp_holds(slot, generation, &claim)) {
        return MP_EPERM;
    }
    if (!znrc_engaged() || U.address == 0) {
        return MP_ENODEV;
    }
    // A port that was just closed is free again.
    check_owners();
    place_t *e = NULL;
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        place_t *p = &U.places[i];
        if (state_of(p) == CLOSING) {
            send_queued(mp_hal_ticks_ms());
            release(p);
        }
        if (state_of(p) == FREE) {
            e = e == NULL ? p : e;
        } else if (p->port == port) {
            return MP_EADDRINUSE;
        }
    }
    if (e == NULL) {
        return MP_ENOMEM;
    }
    int rc = znu_bind_pcb(e, port);
    if (rc != 0) {
        return rc;
    }
    U.counter = (U.counter + 1u) & 0xffffffu;
    if (U.counter == 0) {
        U.counter = 1;
    }
    uint32_t irq = zno_port_lock();
    e->slot = slot;
    e->generation = generation;
    e->claim = claim;
    e->port = port;
    e->head = e->count = 0;
    e->ready = false;
    e->token = U.counter << 8 | (uint32_t)(e - U.places);
    e->state = OPEN;
    zno_port_unlock(irq);
    *token = e->token;
    return 0;
}

// Marks the place; core 0 does the rest. Either core.
static void end_place(uint32_t token, uint8_t state) {
    uint32_t irq = zno_port_lock();
    place_t *e = open_place(token);
    if (e != NULL) {
        e->state = state;
        e->count = 0;
    }
    zno_port_unlock(irq);
}

static int listen_call(uint16_t port, uint8_t slot, uint32_t generation, uint32_t *token) {
    if (ZNU_CORE() == 0) {
        return udp_open(port, slot, generation, token);
    }
    // Core 1 is the only poster. A place that is not idle holds an answer
    // that core 1 was stopped before collecting; core 0 clears it.
    if (atomic_load(&M.state) != IDLE) {
        return MP_EIO;
    }
    M.port = port;
    M.slot = slot;
    M.generation = generation;
    atomic_store(&M.state, POSTED);
    uint32_t start = mp_hal_ticks_ms();
    for (;;) {
        uint32_t state = atomic_load(&M.state);
        if (state == DONE) {
            int rc = M.rc;
            uint32_t got = M.token;
            if (!move(DONE, IDLE)) {
                return MP_EIO;
            }
            *token = got;
            return rc;
        }
        if (state == IDLE) {
            return MP_EIO; // the service stopped
        }
        if (state == POSTED && (uint32_t)(mp_hal_ticks_ms() - start) >= ZNU_WAIT_MS && move(POSTED, IDLE)) {
            return MP_EIO;
        }
        ZNU_RELAX();
    }
}

static void serve_mailbox(uint32_t now) {
    if (atomic_load(&M.state) == DONE && (uint32_t)(now - M.done_ms) >= ZNU_WAIT_MS) {
        uint32_t token = M.rc == 0 ? M.token : 0;
        if (move(DONE, IDLE)) {
            end_place(token, ENDING);
        }
    }
    if (!move(POSTED, TAKEN)) {
        return;
    }
    M.token = 0;
    M.rc = udp_open(M.port, M.slot, M.generation, &M.token);
    M.done_ms = now;
    atomic_store(&M.state, DONE);
}

// ---- signals ----------------------------------------------------------------

// Never under a lock.
static void signal_owner(uint8_t slot, uint32_t generation) {
    uint32_t handle;
    if (zno_watching(slot, generation, &handle)) {
        (void)zo_signal(handle);
    }
}

static void signal_ready(void) {
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        place_t *e = &U.places[i];
        uint32_t irq = zno_port_lock();
        bool ready = e->state == OPEN && e->ready;
        e->ready = false;
        uint8_t slot = e->slot;
        uint32_t generation = e->generation;
        zno_port_unlock(irq);
        if (ready) {
            signal_owner(slot, generation);
        }
    }
}

// ---- the service's calls ----------------------------------------------------

// sendto() reads it on either core.
static void set_address(uint32_t address) {
    uint32_t irq = zno_port_lock();
    U.address = address;
    zno_port_unlock(irq);
}

void znu_start(void) {
    // Every place is free here: znu_stop() released them. The token counter
    // goes on.
    U.epoch = 0;
    set_address(0);
    U.running = true;
}

void znu_stop(void) {
    if (!U.running) {
        return;
    }
    U.running = false;
    set_address(0);
    (void)move(POSTED, IDLE);
    (void)move(DONE, IDLE);
    release_all();
    for (uint32_t i = 0; i < ZNU_OUT; i++) {
        drop(&U.out[i]);
    }
}

void znu_interface(uint32_t epoch, uint32_t address) {
    if (!U.running) {
        return;
    }
    if (epoch != U.epoch || address == 0) {
        release_all();
    }
    U.epoch = epoch;
    set_address(address);
}

void znu_step(uint32_t now) {
    if (!U.running) {
        return;
    }
    check_owners();
    // Noted before the send: what was queued before a close() goes out, and a
    // place that is closed during the send waits for the next step.
    uint32_t closing = 0;
    uint32_t irq = zno_port_lock();
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        closing |= (uint32_t)(U.places[i].state == CLOSING) << i;
    }
    zno_port_unlock(irq);
    send_queued(now);
    ZNU_HOOK("udp-sent");
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        if ((closing >> i & 1u) != 0) {
            release(&U.places[i]);
        }
    }
    serve_mailbox(now);
    signal_ready();
}

void znu_owner_stopped(uint8_t slot, uint32_t generation) {
    for (uint32_t i = 0; i < ZNU_ENDPOINTS; i++) {
        place_t *e = &U.places[i];
        uint32_t irq = zno_port_lock();
        if (e->state != FREE && e->slot == slot && e->generation == generation) {
            e->state = ENDING;
            e->count = 0;
        }
        zno_port_unlock(irq);
    }
}

// ---- the guest's calls, either core -----------------------------------------

static const mp_obj_type_t endpoint_type;

static bool is_open(const endpoint_t *o) {
    uint32_t irq = zno_port_lock();
    bool open = open_place(o->token) != NULL;
    zno_port_unlock(irq);
    return open;
}

static endpoint_t *open_self(mp_obj_t self) {
    endpoint_t *o = MP_OBJ_TO_PTR(self);
    if (!is_open(o)) {
        mp_raise_OSError(MP_EBADF);
    }
    return o;
}

static mp_obj_t znu_udp_listen(mp_obj_t port_in) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    mp_int_t port = mp_obj_get_int(port_in);
    if (port < (mp_int_t)ZNU_PORT_MIN || port > 0xffff) {
        mp_raise_ValueError(MP_ERROR_TEXT("port 1024..65535"));
    }
    // Before the port is taken, so that running out of memory keeps nothing.
    endpoint_t *o = mp_obj_malloc_with_finaliser(endpoint_t, &endpoint_type);
    o->token = 0;
    o->port = (uint16_t)port;
    int rc = listen_call((uint16_t)port, slot, generation, &o->token);
    if (rc != 0) {
        mp_raise_OSError(rc);
    }
    return MP_OBJ_FROM_PTR(o);
}
MP_DEFINE_CONST_FUN_OBJ_1(znu_udp_listen_obj, znu_udp_listen);

// Dotted decimal of an address in network order. No printf: core 0's stack walk
// would follow it into the vendor's code.
static size_t print_address(uint32_t address, char *out) {
    const uint8_t *b = (const uint8_t *)&address;
    size_t n = 0;
    for (unsigned i = 0; i < 4; i++) {
        unsigned v = b[i];
        if (i != 0) {
            out[n++] = '.';
        }
        if (v >= 100) {
            out[n++] = (char)('0' + v / 100);
        }
        if (v >= 10) {
            out[n++] = (char)('0' + v / 10 % 10);
        }
        out[n++] = (char)('0' + v % 10);
    }
    return n;
}

// The datagram is copied and the result made without the lock: the guest's heap
// is in PSRAM. It leaves the ring only after that, so running out of memory
// keeps it. The callback never writes the oldest one, and if the endpoint ends
// meanwhile, the token tells.
static mp_obj_t endpoint_recvfrom(mp_obj_t self) {
    endpoint_t *o = MP_OBJ_TO_PTR(self);
    const datagram_t *d = NULL;
    uint32_t address = 0;
    uint16_t port = 0, length = 0;
    uint32_t irq = zno_port_lock();
    place_t *e = open_place(o->token);
    bool open = e != NULL;
    if (open && e->count != 0) {
        d = &e->ring[e->head];
        length = d->length;
        address = d->address;
        port = d->port;
    }
    zno_port_unlock(irq);
    if (!open) {
        mp_raise_OSError(MP_EBADF);
    }
    if (d == NULL) {
        return mp_const_none;
    }
    ZNU_HOOK("udp-copy");
    vstr_t data;
    vstr_init_len(&data, length);
    memcpy(data.buf, d->data, length);
    char text[16];
    size_t n = print_address(address, text);
    mp_obj_t from[2] = {mp_obj_new_str(text, n), MP_OBJ_NEW_SMALL_INT(port)};
    mp_obj_t items[2] = {mp_obj_new_bytes_from_vstr(&data), mp_obj_new_tuple(2, from)};
    mp_obj_t result = mp_obj_new_tuple(2, items);
    bool more = false;
    uint8_t slot = 0;
    uint32_t generation = 0;
    irq = zno_port_lock();
    e = open_place(o->token);
    open = e != NULL;
    if (open) {
        e->head = (uint8_t)((e->head + 1u) % ZNU_QUEUED);
        e->count--;
        more = e->count != 0;
        slot = e->slot;
        generation = e->generation;
    }
    zno_port_unlock(irq);
    if (!open) {
        mp_raise_OSError(MP_EBADF);
    }
    if (more) {
        signal_owner(slot, generation);
    }
    return result;
}
static MP_DEFINE_CONST_FUN_OBJ_1(endpoint_recvfrom_obj, endpoint_recvfrom);

// Dotted decimal, four numbers without a leading zero. 0 for anything else.
static uint32_t parse_address(const char *s, size_t n) {
    uint8_t b[4];
    size_t at = 0;
    for (unsigned i = 0; i < 4; i++) {
        unsigned v = 0, digits = 0;
        if (i != 0 && (at >= n || s[at++] != '.')) {
            return 0;
        }
        while (at < n && s[at] >= '0' && s[at] <= '9' && digits < 3 && !(digits != 0 && v == 0)) {
            v = v * 10 + (unsigned)(s[at++] - '0');
            digits++;
        }
        if (digits == 0 || v > 255) {
            return 0;
        }
        b[i] = (uint8_t)v;
    }
    uint32_t address;
    memcpy(&address, b, 4);
    return at == n ? address : 0;
}

static mp_obj_t endpoint_sendto(mp_obj_t self, mp_obj_t data_in, mp_obj_t to_in) {
    endpoint_t *o = open_self(self);
    mp_buffer_info_t data;
    mp_get_buffer_raise(data_in, &data, MP_BUFFER_READ);
    if (data.len > ZNU_DATAGRAM) {
        mp_raise_ValueError(MP_ERROR_TEXT("at most 512 bytes"));
    }
    mp_obj_t *to;
    mp_obj_get_array_fixed_n(to_in, 2, &to);
    size_t n;
    const char *s = mp_obj_str_get_data(to[0], &n);
    uint32_t address = parse_address(s, n);
    mp_int_t port = mp_obj_get_int(to[1]);
    // An entry is taken under the lock and filled without it, as the data may
    // be in PSRAM.
    out_t *q = NULL;
    bool allowed = false;
    uint32_t irq = zno_port_lock();
    place_t *e = open_place(o->token);
    bool open = e != NULL;
    if (open) {
        allowed = in_network(address, U.address) && address != U.address && port > 0 && port <= 0xffff;
    }
    for (uint32_t i = 0; allowed && q == NULL && i < ZNU_OUT; i++) {
        if (U.out[i].token == 0) {
            q = &U.out[i];
            q->token = o->token;
            q->filling = true;
            q->slot = e->slot;
            q->generation = e->generation;
        }
    }
    zno_port_unlock(irq);
    if (!open) {
        mp_raise_OSError(MP_EBADF);
    }
    if (!allowed) {
        mp_raise_OSError(MP_EINVAL);
    }
    if (q == NULL) {
        return mp_const_false;
    }
    ZNU_HOOK("udp-fill");
    memcpy(q->d.data, data.buf, data.len);
    q->d.length = (uint16_t)data.len;
    q->d.address = address;
    q->d.port = (uint16_t)port;
    irq = zno_port_lock();
    bool mine = q->filling && q->token == o->token;
    open = open_place(o->token) != NULL;
    if (mine) {
        q->filling = false;
        if (open) {
            q->asked = q->stuck = false;
            ZNU_ORDER_SEAM(U.order);
            q->order = ++U.order;
        } else {
            q->token = 0;
        }
    }
    zno_port_unlock(irq);
    if (!mine || !open) {
        mp_raise_OSError(MP_EBADF);
    }
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_3(endpoint_sendto_obj, endpoint_sendto);

// Also the finaliser: it only marks, so it may run at any collection.
static mp_obj_t endpoint_close(mp_obj_t self) {
    endpoint_t *o = MP_OBJ_TO_PTR(self);
    end_place(o->token, CLOSING);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(endpoint_close_obj, endpoint_close);

static void endpoint_attr(mp_obj_t self, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return; // no stores
    }
    if (attr == MP_QSTR_closed) {
        dest[0] = mp_obj_new_bool(!is_open(MP_OBJ_TO_PTR(self)));
    } else if (attr == MP_QSTR_port) {
        dest[0] = MP_OBJ_NEW_SMALL_INT(open_self(self)->port);
    } else {
        dest[1] = MP_OBJ_SENTINEL;
    }
}

static const mp_rom_map_elem_t endpoint_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_recvfrom), MP_ROM_PTR(&endpoint_recvfrom_obj)},
    {MP_ROM_QSTR(MP_QSTR_sendto), MP_ROM_PTR(&endpoint_sendto_obj)},
    {MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&endpoint_close_obj)},
    {MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&endpoint_close_obj)},
};
static MP_DEFINE_CONST_DICT(endpoint_locals, endpoint_locals_table);
static MP_DEFINE_CONST_OBJ_TYPE(endpoint_type, MP_QSTR_Endpoint, MP_TYPE_FLAG_NONE, attr, endpoint_attr,
    locals_dict, &endpoint_locals);
