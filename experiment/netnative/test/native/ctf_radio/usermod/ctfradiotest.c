// SPDX-License-Identifier: Apache-2.0
//
// `_ctfradio`: the test's view of chip.h, and the seams of core 1. The access
// point test plays both cores on one thread: while core 1 waits, core 0 runs.

#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "py/obj.h"
#include "py/runtime.h"

#include "cyw43.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/stats.h"
#include "lwip/udp.h"

#include "ctfradiotest.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_life.h"
#include "zeniba_ops.h"
#include "znet_ctf_radio.h"
#include "znet_radio_admission.h"
#include "znet_radio_dispatch.h"
#include "znet_radio_lifecycle.h"
#include "znet_radio_service.h"

void znsvc_lock_enter(void);
void znsvc_lock_exit(void);

// ---- the cores -------------------------------------------------------------------

MP_REGISTER_ROOT_POINTER(mp_obj_t ctfradio_wait);
MP_REGISTER_ROOT_POINTER(mp_obj_t ctfradio_race);
MP_REGISTER_ROOT_POINTER(mp_obj_t ctfradio_hook);
static qstr hook_at;

// Runs f as core 0. It may raise, which leaves the wait as a reset of core 1 does.
static void as_core0(mp_obj_t f) {
    int was = ctr_core_now();
    ctr_core(0);
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_call_function_0(f);
        nlr_pop();
        ctr_core(was);
    } else {
        ctr_core(was);
        nlr_jump(nlr.ret_val);
    }
}

void ctr_relax(void) {
    if (MP_STATE_VM(ctfradio_wait) == MP_OBJ_NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 1 waits for nobody"));
    }
    as_core0(MP_STATE_VM(ctfradio_wait));
}

void ctr_hook(const char *point) {
    if (MP_STATE_VM(ctfradio_hook) != MP_OBJ_NULL && strcmp(point, qstr_str(hook_at)) == 0) {
        mp_obj_t f = MP_STATE_VM(ctfradio_hook);
        MP_STATE_VM(ctfradio_hook) = MP_OBJ_NULL;
        as_core0(f);
        return;
    }
    if (strcmp(point, "wait") == 0) {
        ctr_relax();
    }
}

void ctr_race(void) {
    if (MP_STATE_VM(ctfradio_race) != MP_OBJ_NULL) {
        mp_obj_t f = MP_STATE_VM(ctfradio_race);
        MP_STATE_VM(ctfradio_race) = MP_OBJ_NULL;
        mp_call_function_0(f);
    }
}

// core(n, f): the calls that follow run on core n; f is what core 0 does while
// core 1 waits.
static mp_obj_t t_core(mp_obj_t n, mp_obj_t f) {
    ctr_core((int)mp_obj_get_int(n));
    MP_STATE_VM(ctfradio_wait) = f == mp_const_none ? MP_OBJ_NULL : f;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_core_obj, t_core);

static bool udp_short;
int ctr_short(void) {
    return udp_short;
}

// short(on): lwIP has no memory for a UDP datagram of the badge.
static mp_obj_t t_short(mp_obj_t on) {
    udp_short = mp_obj_is_true(on);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_short_obj, t_short);

static uint32_t order_next;
static bool order_set;
void ctr_order(uint32_t *counter) {
    if (order_set) {
        order_set = false;
        *counter = order_next;
    }
}

// order(n): the send queue counts on from n at the next sendto().
static mp_obj_t t_order(mp_obj_t n) {
    order_next = (uint32_t)mp_obj_get_int_truncated(n);
    order_set = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_order_obj, t_order);

// hook(point, f): core 0 runs f once when a radio call of core 1 is at that point.
static mp_obj_t t_hook(mp_obj_t point, mp_obj_t f) {
    hook_at = mp_obj_str_get_qstr(point);
    MP_STATE_VM(ctfradio_hook) = f;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_hook_obj, t_hook);

// race(f): f runs once between an admission check and its change.
static mp_obj_t t_race(mp_obj_t f) {
    MP_STATE_VM(ctfradio_race) = f;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_race_obj, t_race);

// A scenario in a process of its own: fork() returns None in it. It ends with
// quit(), or with the reboot of the badge. The parent gets the exit status.
static mp_obj_t t_fork(void) {
    fflush(stdout);
    pid_t pid = fork();
    if (pid == 0) {
        return mp_const_none;
    }
    int status = 0;
    if (pid < 0 || waitpid(pid, &status, 0) != pid) {
        mp_raise_OSError(5);
    }
    return MP_OBJ_NEW_SMALL_INT(WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status));
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_fork_obj, t_fork);

static mp_obj_t t_quit(mp_obj_t code) {
    fflush(stdout);
    _exit((int)mp_obj_get_int(code));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_quit_obj, t_quit);

// ---- instances -------------------------------------------------------------------

// instance(slot, generation, phase, root)
static mp_obj_t t_instance(size_t n_args, const mp_obj_t *a) {
    (void)n_args;
    ctr_instance((uint8_t)mp_obj_get_int(a[0]), (uint32_t)mp_obj_get_int(a[1]), (int32_t)mp_obj_get_int(a[2]),
        mp_obj_str_get_str(a[3]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_instance_obj, 4, 4, t_instance);

// The operation table of a new VM (zeniba_runtime.c).
static mp_obj_t t_operations(void) {
    zo_reset();
    for (uint8_t slot = 0; slot < ZO_SLOTS; ++slot) {
        for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
            zi_port_roots(slot)[i] = MP_OBJ_NULL;
        }
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_operations_obj, t_operations);

// The supervisor's cleanup of an instance that ended, but for the shell's part
// (Service.instance_stopped()).
static mp_obj_t t_ended(mp_obj_t slot) {
    (void)zo_stop_slot((uint8_t)mp_obj_get_int(slot));
    (void)znl_stop_slot((uint8_t)mp_obj_get_int(slot));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_ended_obj, t_ended);

static mp_obj_t t_enter(mp_obj_t slot, mp_obj_t generation) {
    ctr_enter((uint8_t)mp_obj_get_int(slot), (uint32_t)mp_obj_get_int(generation));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_enter_obj, t_enter);

// ---- the chip --------------------------------------------------------------------

static mp_obj_t text(const char *s) {
    return s == NULL ? mp_const_none : mp_obj_new_str(s, strlen(s));
}

static mp_obj_t t_chip(void) {
    ctr_chip_t c = ctr_chip();
    mp_obj_t items[] = {
        mp_obj_new_bool(c.power), mp_obj_new_bool(c.loaded), mp_obj_new_bool(c.ap_up),
        MP_OBJ_NEW_SMALL_INT(c.itf_state), MP_OBJ_NEW_SMALL_INT(c.ap_ups), MP_OBJ_NEW_SMALL_INT(c.power_ups),
        MP_OBJ_NEW_SMALL_INT(c.calls), MP_OBJ_NEW_SMALL_INT(c.channel), MP_OBJ_NEW_SMALL_INT(c.maxassoc),
        MP_OBJ_NEW_SMALL_INT(c.rx_lost), text(c.fault), text(c.defect),
    };
    return mp_obj_new_tuple(MP_ARRAY_SIZE(items), items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_chip_obj, t_chip);

static mp_obj_t t_key(void) {
    size_t n;
    const uint8_t *k = ctr_chip_key(&n);
    return mp_obj_new_bytes(k, n);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_key_obj, t_key);

// fault(at, kind): what happens to a command to the chip (chip.h). at is its name, for
// the first of that name, or its number from now. 0: nothing.
static mp_obj_t t_fault(mp_obj_t at, mp_obj_t kind) {
    bool name = mp_obj_is_str(at);
    ctr_chip_fault(name ? 0 : (uint32_t)mp_obj_get_int(at), name ? qstr_str(mp_obj_str_get_qstr(at)) : NULL,
        (uint8_t)mp_obj_get_int(kind));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_fault_obj, t_fault);

// The names of the commands since the last call, one on a line.
static mp_obj_t t_commands(void) {
    char *log = ctr_chip_log();
    mp_obj_t names = text(log);
    log[0] = 0;
    return names;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_commands_obj, t_commands);

// The power pin stays high from now on.
static mp_obj_t t_stuck(void) {
    ctr_chip_stuck();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_stuck_obj, t_stuck);

// lie(setting, value): the radio accepts the setting and keeps this value.
static mp_obj_t t_lie(mp_obj_t what, mp_obj_t value) {
    ctr_chip_lie(qstr_str(mp_obj_str_get_qstr(what)), (uint32_t)mp_obj_get_int(value));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_lie_obj, t_lie);

// quirk(bits): how this chip differs from the plain one (QUIRK_* in chip.h).
static mp_obj_t t_quirk(mp_obj_t bits) {
    ctr_chip_quirk((uint32_t)mp_obj_get_int(bits));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_quirk_obj, t_quirk);

// holds(data): the driver has it somewhere in its memory.
static mp_obj_t t_holds(mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    size_t n;
    const void *p = ctr_driver(&n);
    return mp_obj_new_bool(memmem(p, n, b.buf, b.len) != NULL);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_holds_obj, t_holds);

static mp_obj_t t_printed(void) {
    return text(ctr_printed());
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_printed_obj, t_printed);

// ---- phones ------------------------------------------------------------------------

static uint32_t index_of(mp_obj_t o, uint32_t n) {
    mp_int_t i = mp_obj_get_int(o);
    if (i < 0 || (uint32_t)i >= n) {
        mp_raise_ValueError(MP_ERROR_TEXT("index"));
    }
    return (uint32_t)i;
}

static mp_obj_t t_join(mp_obj_t i) {
    return mp_obj_new_bool(ctr_phone_join(index_of(i, CTR_PHONES)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_join_obj, t_join);

static mp_obj_t t_part(mp_obj_t i) {
    ctr_phone_part(index_of(i, CTR_PHONES));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_part_obj, t_part);

static mp_obj_t t_lease(mp_obj_t i) {
    ctr_phone_lease(index_of(i, CTR_PHONES));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_lease_obj, t_lease);

// (associated, DHCP state, address, requests, answers, frames heard)
static mp_obj_t t_phone(mp_obj_t i) {
    ctr_phone_t p = ctr_phone(index_of(i, CTR_PHONES));
    uint8_t ip[4] = {(uint8_t)(p.ip >> 24), (uint8_t)(p.ip >> 16), (uint8_t)(p.ip >> 8), (uint8_t)p.ip};
    mp_obj_t items[] = {
        mp_obj_new_bool(p.assoc), MP_OBJ_NEW_SMALL_INT(p.dhcp), mp_obj_new_bytes(ip, 4),
        MP_OBJ_NEW_SMALL_INT(p.requests), MP_OBJ_NEW_SMALL_INT(p.answers), MP_OBJ_NEW_SMALL_INT(p.heard),
    };
    return mp_obj_new_tuple(MP_ARRAY_SIZE(items), items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_phone_obj, t_phone);

// connect(connection, phone, port, window)
static mp_obj_t t_connect(size_t n_args, const mp_obj_t *a) {
    (void)n_args;
    ctr_connect(index_of(a[0], CTR_CONNS), index_of(a[1], CTR_PHONES), (uint16_t)mp_obj_get_int(a[2]), (uint16_t)mp_obj_get_int(a[3]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_connect_obj, 4, 4, t_connect);

// send(connection, data, gap, flags): one segment, gap bytes after what the client
// sent so far. Flags: 1 FIN, 4 RST.
static mp_obj_t t_send(size_t n_args, const mp_obj_t *a) {
    (void)n_args;
    mp_buffer_info_t b;
    mp_get_buffer_raise(a[1], &b, MP_BUFFER_READ);
    ctr_send(index_of(a[0], CTR_CONNS), b.buf, b.len, (uint32_t)mp_obj_get_int(a[2]), (uint8_t)mp_obj_get_int(a[3]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_send_obj, 4, 4, t_send);

static mp_obj_t t_event(mp_obj_t type, mp_obj_t status, mp_obj_t reason) {
    ctr_event((uint32_t)mp_obj_get_int(type), (uint32_t)mp_obj_get_int(status), (uint32_t)mp_obj_get_int(reason));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(t_event_obj, t_event);

// udp(phone, source port, port, data, source=0, destination=0): addresses as ints.
static mp_obj_t t_udp(size_t n_args, const mp_obj_t *a) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(a[3], &b, MP_BUFFER_READ);
    ctr_udp(index_of(a[0], CTR_PHONES), (uint16_t)mp_obj_get_int(a[1]), (uint16_t)mp_obj_get_int(a[2]),
        n_args > 4 ? (uint32_t)mp_obj_get_int_truncated(a[4]) : 0,
        n_args > 5 ? (uint32_t)mp_obj_get_int_truncated(a[5]) : 0, b.buf, b.len);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_udp_obj, 4, 6, t_udp);

// got(phone): (source port, destination port, data) of the oldest datagram, or None.
static mp_obj_t t_got(mp_obj_t i) {
    uint16_t from, to;
    const uint8_t *p;
    size_t len;
    if (!ctr_udp_got(index_of(i, CTR_PHONES), &from, &to, &p, &len)) {
        return mp_const_none;
    }
    mp_obj_t items[] = {MP_OBJ_NEW_SMALL_INT(from), MP_OBJ_NEW_SMALL_INT(to), mp_obj_new_bytes(p, len)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_got_obj, t_got);

// signals(slot): how many operations of the slot were signalled, taking them.
static mp_obj_t t_signals(mp_obj_t slot) {
    uint8_t s = (uint8_t)mp_obj_get_int(slot);
    uint32_t generation, handle, n = 0;
    uint8_t kind;
    while (zo_next_ready(s, 0, &generation, &handle)) {
        (void)zo_deliver(handle, s, generation, 0, &kind);
        n++;
    }
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_signals_obj, t_signals);

// UDP PCBs of lwIP on a port of the guest's range.
static mp_obj_t t_ports(void) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    znsvc_lock_enter();
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        if (p->local_port >= 1024 && p->local_port != 5353) {
            mp_obj_list_append(list, MP_OBJ_NEW_SMALL_INT(p->local_port));
        }
    }
    znsvc_lock_exit();
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_ports_obj, t_ports);

static mp_obj_t t_fragments(mp_obj_t i, mp_obj_t n) {
    ctr_fragments(index_of(i, CTR_PHONES), (uint32_t)mp_obj_get_int(n));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_fragments_obj, t_fragments);

// deaf(connection, on): the client acknowledges nothing. on None: it is gone.
static mp_obj_t t_deaf(mp_obj_t k, mp_obj_t on) {
    ctr_conn_set(index_of(k, CTR_CONNS), mp_obj_is_true(on), on != mp_const_none);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_deaf_obj, t_deaf);

// (connected, the badge closed, reset, bytes not acknowledged, bytes received)
static mp_obj_t t_conn(mp_obj_t k) {
    ctr_conn_t c = ctr_conn(index_of(k, CTR_CONNS));
    mp_obj_t items[] = {
        mp_obj_new_bool(c.connected), mp_obj_new_bool(c.fin), mp_obj_new_bool(c.rst),
        mp_obj_new_int_from_uint(c.unacked), MP_OBJ_NEW_SMALL_INT(c.in_len),
    };
    return mp_obj_new_tuple(MP_ARRAY_SIZE(items), items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_conn_obj, t_conn);

static mp_obj_t t_received(mp_obj_t k) {
    ctr_conn_t c = ctr_conn(index_of(k, CTR_CONNS));
    return mp_obj_new_bytes(c.in, c.in_len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_received_obj, t_received);

// ---- lwIP ---------------------------------------------------------------------------

// (listening, active, TIME_WAIT TCP PCBs, UDP PCBs on port 67, interfaces)
static mp_obj_t t_stack(void) {
    uint32_t n[5] = {0};
    znsvc_lock_enter();
    for (struct tcp_pcb_listen *p = tcp_listen_pcbs.listen_pcbs; p != NULL; p = p->next) {
        n[0]++;
    }
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        n[1]++;
    }
    for (struct tcp_pcb *p = tcp_tw_pcbs; p != NULL; p = p->next) {
        n[2]++;
    }
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        n[3] += p->local_port == 67;
    }
    struct netif *i;
    NETIF_FOREACH(i) {
        n[4]++;
    }
    znsvc_lock_exit();
    mp_obj_t items[5];
    for (int k = 0; k < 5; ++k) {
        items[k] = MP_OBJ_NEW_SMALL_INT(n[k]);
    }
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_stack_obj, t_stack);

// pools(reset): name -> (in use, most in use, limit, refused) of what the budget
// covers. reset starts the peaks over.
static mp_obj_t t_pools(mp_obj_t reset) {
    static const struct {
        const char *name;
        int pool;
    } pools[] = {{"pcb", MEMP_TCP_PCB}, {"segment", MEMP_TCP_SEG}, {"receive", MEMP_PBUF_POOL},
        {"udp", MEMP_UDP_PCB}};
    mp_obj_t d = mp_obj_new_dict(5);
    znsvc_lock_enter();
    for (uint32_t i = 0; i <= MP_ARRAY_SIZE(pools); ++i) {
        bool heap = i == MP_ARRAY_SIZE(pools);
        struct stats_mem *s = heap ? &lwip_stats.mem : lwip_stats.memp[pools[i].pool];
        mp_obj_t items[4] = {
            MP_OBJ_NEW_SMALL_INT(s->used), MP_OBJ_NEW_SMALL_INT(s->max), MP_OBJ_NEW_SMALL_INT(s->avail),
            MP_OBJ_NEW_SMALL_INT(s->err),
        };
        mp_obj_dict_store(d, text(heap ? "heap" : pools[i].name), mp_obj_new_tuple(4, items));
        if (mp_obj_is_true(reset)) {
            s->max = s->used;
            s->err = 0;
        }
    }
    znsvc_lock_exit();
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_pools_obj, t_pools);

// ---- the radio runtime -----------------------------------------------------------------

// The radio's holder: (slot, generation) or None.
static mp_obj_t t_holder(void) {
    znr_grant_t g;
    if (znr_holder(&g) == 0) {
        return mp_const_none;
    }
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(g.slot), MP_OBJ_NEW_SMALL_INT(g.generation)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_holder_obj, t_holder);

static mp_obj_t t_radio(void) {
    znrc_stats_t c = znrc_stats();
    znr_lifecycle_stats_t l = znr_lifecycle_stats();
    znr_adm_stats_t a = znr_adm_stats();
    znr_dispatch_stats_t d = znr_radio_dispatch_stats();
    mp_obj_t items[] = {
        mp_obj_new_bool(znrc_engaged()), mp_obj_new_bool(znr_lifecycle_bound()),
        MP_OBJ_NEW_SMALL_INT(c.engagements), MP_OBJ_NEW_SMALL_INT(c.orphans), MP_OBJ_NEW_SMALL_INT(c.failed_starts),
        MP_OBJ_NEW_SMALL_INT(l.boots), MP_OBJ_NEW_SMALL_INT(l.resumes), MP_OBJ_NEW_SMALL_INT(l.quiesces),
        MP_OBJ_NEW_SMALL_INT(l.quiesce_incomplete), mp_obj_new_bool(znr_adm_radio_active()),
        MP_OBJ_NEW_SMALL_INT(a.settings_refused), MP_OBJ_NEW_SMALL_INT(znr_adm_settings_count()),
        MP_OBJ_NEW_SMALL_INT(d.wrong_core), MP_OBJ_NEW_SMALL_INT(d.timeouts), MP_OBJ_NEW_SMALL_INT(d.dropped),
    };
    return mp_obj_new_tuple(MP_ARRAY_SIZE(items), items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_radio_obj, t_radio);

// One step of the radio on the calling core.
static mp_obj_t t_step(void) {
    znrc_step();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_step_obj, t_step);

static mp_obj_t t_quiesce(void) {
    return mp_obj_new_bool(znr_lifecycle_quiesce(NULL, 0, ZN_LINK_CAUSE_SHUTDOWN));
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_quiesce_obj, t_quiesce);

// Starts an access point at the driver, past everything above it. True if one is up.
static mp_obj_t t_drive(void) {
    znsvc_lock_enter();
    cyw43_wifi_ap_set_ssid(&cyw43_state, 4, (const uint8_t *)"open");
    cyw43_wifi_ap_set_auth(&cyw43_state, CYW43_AUTH_OPEN);
    cyw43_wifi_ap_set_channel(&cyw43_state, 6);
    cyw43_wifi_leave(&cyw43_state, CYW43_ITF_STA);
    cyw43_deinit(&cyw43_state);
    cyw43_wifi_set_up(&cyw43_state, CYW43_ITF_AP, true, (uint32_t)'X' | (uint32_t)'X' << 8);
    bool up = (cyw43_state.itf_state & 1u << CYW43_ITF_AP) != 0;
    znsvc_lock_exit();
    return mp_obj_new_bool(up);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_drive_obj, t_drive);

// watchdog(before): the state after an earlier reset (chip.h). watchdog(): what a guard
// that only watches must leave alone.
static mp_obj_t t_watchdog(size_t n, const mp_obj_t *a) {
    if (n != 0) {
        ctr_watchdog(mp_obj_get_int(a[0]));
    }
    uint32_t w[4];
    ctr_watchdog_now(w);
    mp_obj_t items[4];
    for (size_t i = 0; i < 4; ++i) {
        items[i] = mp_obj_new_int_from_uint(w[i]);
    }
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_watchdog_obj, 0, 1, t_watchdog);

static mp_obj_t t_pings(mp_obj_t phone, mp_obj_t n) {
    ctr_pings((uint32_t)mp_obj_get_int(phone), (uint32_t)mp_obj_get_int(n));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_pings_obj, t_pings);

static mp_obj_t t_no_spin_lock(void) {
    ctr_no_spin_lock();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_no_spin_lock_obj, t_no_spin_lock);

static const mp_rom_map_elem_t globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__ctfradio)},
    {MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&t_core_obj)},
    {MP_ROM_QSTR(MP_QSTR_hook), MP_ROM_PTR(&t_hook_obj)},
    {MP_ROM_QSTR(MP_QSTR_short), MP_ROM_PTR(&t_short_obj)},
    {MP_ROM_QSTR(MP_QSTR_order), MP_ROM_PTR(&t_order_obj)},
    {MP_ROM_QSTR(MP_QSTR_race), MP_ROM_PTR(&t_race_obj)},
    {MP_ROM_QSTR(MP_QSTR_fork), MP_ROM_PTR(&t_fork_obj)},
    {MP_ROM_QSTR(MP_QSTR_quit), MP_ROM_PTR(&t_quit_obj)},
    {MP_ROM_QSTR(MP_QSTR_instance), MP_ROM_PTR(&t_instance_obj)},
    {MP_ROM_QSTR(MP_QSTR_operations), MP_ROM_PTR(&t_operations_obj)},
    {MP_ROM_QSTR(MP_QSTR_ended), MP_ROM_PTR(&t_ended_obj)},
    {MP_ROM_QSTR(MP_QSTR_enter), MP_ROM_PTR(&t_enter_obj)},
    {MP_ROM_QSTR(MP_QSTR_chip), MP_ROM_PTR(&t_chip_obj)},
    {MP_ROM_QSTR(MP_QSTR_key), MP_ROM_PTR(&t_key_obj)},
    {MP_ROM_QSTR(MP_QSTR_fault), MP_ROM_PTR(&t_fault_obj)},
    {MP_ROM_QSTR(MP_QSTR_commands), MP_ROM_PTR(&t_commands_obj)},
    {MP_ROM_QSTR(MP_QSTR_stuck), MP_ROM_PTR(&t_stuck_obj)},
    {MP_ROM_QSTR(MP_QSTR_lie), MP_ROM_PTR(&t_lie_obj)},
    {MP_ROM_QSTR(MP_QSTR_quirk), MP_ROM_PTR(&t_quirk_obj)},
    {MP_ROM_QSTR(MP_QSTR_holds), MP_ROM_PTR(&t_holds_obj)},
    {MP_ROM_QSTR(MP_QSTR_printed), MP_ROM_PTR(&t_printed_obj)},
    {MP_ROM_QSTR(MP_QSTR_join), MP_ROM_PTR(&t_join_obj)},
    {MP_ROM_QSTR(MP_QSTR_part), MP_ROM_PTR(&t_part_obj)},
    {MP_ROM_QSTR(MP_QSTR_lease), MP_ROM_PTR(&t_lease_obj)},
    {MP_ROM_QSTR(MP_QSTR_phone), MP_ROM_PTR(&t_phone_obj)},
    {MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&t_connect_obj)},
    {MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&t_send_obj)},
    {MP_ROM_QSTR(MP_QSTR_event), MP_ROM_PTR(&t_event_obj)},
    {MP_ROM_QSTR(MP_QSTR_fragments), MP_ROM_PTR(&t_fragments_obj)},
    {MP_ROM_QSTR(MP_QSTR_udp), MP_ROM_PTR(&t_udp_obj)},
    {MP_ROM_QSTR(MP_QSTR_got), MP_ROM_PTR(&t_got_obj)},
    {MP_ROM_QSTR(MP_QSTR_signals), MP_ROM_PTR(&t_signals_obj)},
    {MP_ROM_QSTR(MP_QSTR_ports), MP_ROM_PTR(&t_ports_obj)},
    {MP_ROM_QSTR(MP_QSTR_deaf), MP_ROM_PTR(&t_deaf_obj)},
    {MP_ROM_QSTR(MP_QSTR_conn), MP_ROM_PTR(&t_conn_obj)},
    {MP_ROM_QSTR(MP_QSTR_received), MP_ROM_PTR(&t_received_obj)},
    {MP_ROM_QSTR(MP_QSTR_stack), MP_ROM_PTR(&t_stack_obj)},
    {MP_ROM_QSTR(MP_QSTR_pools), MP_ROM_PTR(&t_pools_obj)},
    {MP_ROM_QSTR(MP_QSTR_holder), MP_ROM_PTR(&t_holder_obj)},
    {MP_ROM_QSTR(MP_QSTR_radio), MP_ROM_PTR(&t_radio_obj)},
    {MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&t_step_obj)},
    {MP_ROM_QSTR(MP_QSTR_quiesce), MP_ROM_PTR(&t_quiesce_obj)},
    {MP_ROM_QSTR(MP_QSTR_drive), MP_ROM_PTR(&t_drive_obj)},
    {MP_ROM_QSTR(MP_QSTR_watchdog), MP_ROM_PTR(&t_watchdog_obj)},
    {MP_ROM_QSTR(MP_QSTR_pings), MP_ROM_PTR(&t_pings_obj)},
    {MP_ROM_QSTR(MP_QSTR_no_spin_lock), MP_ROM_PTR(&t_no_spin_lock_obj)},
};
static MP_DEFINE_CONST_DICT(globals, globals_table);

const mp_obj_module_t ctfradiotest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&globals,
};
MP_REGISTER_MODULE(MP_QSTR__ctfradio, ctfradiotest_module);
