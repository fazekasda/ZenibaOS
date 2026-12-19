// SPDX-License-Identifier: Apache-2.0
//
// `_zngtest`: the fixture binding and fake lwIP DNS client of the N60 guest
// resolver host test. It also supplies the stock `network`, `socket` and
// `select` modules the unbound-import case must see, and inert stubs for the
// native WLAN and socket binding entry points whose module globals the seam
// copies (their calls are not exercised by this row).
//
// The resolver under test is the real firmware/net/resolver.c (N23), over a
// small scripted DNS client: dns_gethostbyname() records one pending query,
// and complete() calls its callback with the test's address. The test counts
// every query and inspects zn_resolver_stats() to prove a pending named
// getaddrinfo reuses one operation and one resolver start.

#include <string.h>
#include <stdlib.h>

#include "py/runtime.h"

#include "lwip/dns.h"
#include "resolver.h"
#include "scan.h"
#include "scan_service.h"
#include "zeniba_ipc_py.h"
#include "znet_guest.h"
#include "znet_radio.h"
#include "znet_wlan.h"

// ---- inert binding stubs -------------------------------------------------

#ifndef ZNGTEST_EXTERNAL_RUNTIME
uint32_t zno_port_lock(void) {
    return 0;
}
void zno_port_unlock(uint32_t state) {
    (void)state;
}
void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    *slot = 0;
    *generation = 1;
}
#endif
const znr_service_t *znr_service(void **ctx) {
    if (ctx != NULL) {
        *ctx = NULL;
    }
    return NULL;
}
int znr_holder(znr_grant_t *out) {
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
    }
    return 0;
}
void znr_link(zn_link_snapshot_t *out) {
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
    }
}
uint32_t znw_port_now_ms(void) {
    return 0;
}
void zn_scansvc_cancel(uint32_t reader, uint32_t now_ms) {
    (void)reader;
    (void)now_ms;
}
int32_t zn_scansvc_request(int passive, uint32_t now_ms, uint32_t *reader, int32_t *err) {
    (void)passive;
    (void)now_ms;
    (void)reader;
    if (err != NULL) {
        *err = 0;
    }
    return ZN_SCANSVC_BUSY;
}
int32_t zn_scansvc_state(uint32_t reader, uint32_t *table, int32_t *err) {
    (void)reader;
    (void)table;
    if (err != NULL) {
        *err = 0;
    }
    return ZN_SCANSVC_STALE;
}
void zn_scansvc_reset(uint32_t now_ms) {
    (void)now_ms;
}
int zn_scan_bss_count(uint32_t token) {
    (void)token;
    return 0;
}
int zn_scan_bss_get(uint32_t token, int index, zn_scan_bss_t *out) {
    (void)token;
    (void)index;
    (void)out;
    return -1;
}

// ---- fake lwIP DNS client ------------------------------------------------

#define FAKE_MAX 8u
#define FAKE_NAME 260u

static struct {
    char name[FAKE_NAME];
    ip_addr_t addr;
    int valid;
} cache[FAKE_MAX];
static struct {
    char name[FAKE_NAME];
    dns_found_callback found;
    void *arg;
    int used;
} waiting[FAKE_MAX];
static uint32_t queries;
static uint32_t pending_count;
static uint32_t lock_depth;

static void port_lock(void *ctx) {
    (void)ctx;
    lock_depth++;
}
static void port_unlock(void *ctx) {
    (void)ctx;
    if (lock_depth > 0) {
        lock_depth--;
    }
}

static int parse_u8(const char **p, unsigned *out) {
    unsigned value = 0;
    unsigned digits = 0;
    while (**p >= '0' && **p <= '9') {
        value = value * 10u + (unsigned)(**p - '0');
        if (value > 255u) {
            return 0;
        }
        digits++;
        (*p)++;
    }
    if (digits == 0) {
        return 0;
    }
    *out = value;
    return 1;
}

int ip4addr_aton(const char *cp, ip4_addr_t *addr) {
    unsigned part[4];
    const char *p = cp;
    for (unsigned i = 0; i < 4; ++i) {
        if (!parse_u8(&p, &part[i])) {
            return 0;
        }
        if (i < 3) {
            if (*p != '.') {
                return 0;
            }
            ++p;
        }
    }
    if (*p != 0) {
        return 0;
    }
    uint8_t bytes[4] = {
        (uint8_t)part[0], (uint8_t)part[1], (uint8_t)part[2], (uint8_t)part[3]
    };
    memcpy(&addr->addr, bytes, 4);
    return 1;
}

static int cached(const char *name, ip_addr_t *addr) {
    for (unsigned i = 0; i < FAKE_MAX; ++i) {
        if (cache[i].valid && strcmp(cache[i].name, name) == 0) {
            *addr = cache[i].addr;
            return 1;
        }
    }
    return 0;
}

err_t dns_gethostbyname(const char *name, ip_addr_t *addr, dns_found_callback found,
    void *callback_arg) {
    if (cached(name, addr)) {
        return ERR_OK;
    }
    queries++;
    for (unsigned i = 0; i < FAKE_MAX; ++i) {
        if (!waiting[i].used) {
            memset(&waiting[i], 0, sizeof(waiting[i]));
            strncpy(waiting[i].name, name, FAKE_NAME - 1);
            waiting[i].found = found;
            waiting[i].arg = callback_arg;
            waiting[i].used = 1;
            pending_count++;
            return ERR_INPROGRESS;
        }
    }
    return ERR_MEM;
}

void dns_flush_all(void) {
}

// ---- real N23 resolver over the fake client ------------------------------

static zn_resolver_t resolver;
static zn_identity_t ident;
static bool identity_ok = true;

static bool identity_cb(void *ctx, uint8_t slot, zn_identity_t *out) {
    (void)ctx;
    (void)slot;
    if (!identity_ok) {
        return false;
    }
    memset(out, 0, sizeof(*out));
    out->vm_epoch = ident.vm_epoch;
    out->generation = ident.generation;
    out->interface_epoch = ident.interface_epoch;
    out->slot = slot;
    return true;
}

static const zn_resolver_port_t resolver_port = {
    port_lock, port_unlock, NULL, NULL
};

static zng_binding_t binding;

static void fake_reset(void) {
    memset(cache, 0, sizeof(cache));
    memset(waiting, 0, sizeof(waiting));
    queries = 0;
    pending_count = 0;
    lock_depth = 0;
}

static mp_obj_t zz_reset(void) {
    fake_reset();
    memset(&ident, 0, sizeof(ident));
    ident.vm_epoch = 1;
    ident.generation = 1;
    ident.interface_epoch = 1;
    identity_ok = true;
    zn_resolver_init(&resolver, &resolver_port, ident.interface_epoch);
    binding.resolver = &resolver;
    binding.identity = identity_cb;
    binding.ctx = NULL;
    zng_guest_bind(&binding);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zz_reset_obj, zz_reset);

// bind(True): install the binding saved by reset(); bind(False): unbind.
static mp_obj_t zz_bind(mp_obj_t on) {
    zng_guest_bind(mp_obj_is_true(on) ? &binding : NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zz_bind_obj, zz_bind);

// complete(a, b, c, d): answer every pending query with this IPv4 address and
// cache it for the fake client's next lookup.
static mp_obj_t zz_complete(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    uint8_t bytes[4] = {
        (uint8_t)mp_obj_get_int(args[0]), (uint8_t)mp_obj_get_int(args[1]),
        (uint8_t)mp_obj_get_int(args[2]), (uint8_t)mp_obj_get_int(args[3])
    };
    ip_addr_t addr;
    memcpy(&addr.addr, bytes, 4);
    for (unsigned i = 0; i < FAKE_MAX; ++i) {
        if (!waiting[i].used) {
            continue;
        }
        dns_found_callback found = waiting[i].found;
        void *arg = waiting[i].arg;
        char name[FAKE_NAME];
        memcpy(name, waiting[i].name, sizeof(name));
        waiting[i].used = 0;
        if (pending_count > 0) {
            pending_count--;
        }
        for (unsigned j = 0; j < FAKE_MAX; ++j) {
            if (!cache[j].valid) {
                memset(&cache[j], 0, sizeof(cache[j]));
                memcpy(cache[j].name, name, sizeof(cache[j].name));
                cache[j].addr = addr;
                cache[j].valid = 1;
                break;
            }
        }
        if (found != NULL) {
            found(name, &addr, arg);
        }
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zz_complete_obj, 4, 4, zz_complete);

static mp_obj_t zz_queries(void) {
    return mp_obj_new_int_from_uint(queries);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zz_queries_obj, zz_queries);

static mp_obj_t zz_pending(void) {
    return mp_obj_new_int_from_uint(pending_count);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zz_pending_obj, zz_pending);

static mp_obj_t zz_set_identity(mp_obj_t vm, mp_obj_t gen, mp_obj_t epoch) {
    ident.vm_epoch = (uint32_t)mp_obj_get_int_truncated(vm);
    ident.generation = (uint32_t)mp_obj_get_int_truncated(gen);
    uint32_t e = (uint32_t)mp_obj_get_int_truncated(epoch);
    if (e != ident.interface_epoch) {
        ident.interface_epoch = e;
        zn_resolver_epoch(&resolver, e);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zz_set_identity_obj, zz_set_identity);

static mp_obj_t zz_no_identity(mp_obj_t flag) {
    identity_ok = !mp_obj_is_true(flag);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zz_no_identity_obj, zz_no_identity);

static mp_obj_t zz_stats(void) {
    zng_stats_t s;
    zng_guest_stats(&s);
    mp_obj_t d = mp_obj_new_dict(0);
    #define PUT(f) mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_##f), mp_obj_new_int_from_uint(s.f))
    PUT(imports);
    PUT(module_cache_hits);
    PUT(lookups);
    PUT(immediate);
    PUT(started);
    PUT(retried);
    PUT(resolved);
    PUT(failed);
    PUT(cancelled);
    #undef PUT
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zz_stats_obj, zz_stats);

static mp_obj_t zz_resolver_stats(void) {
    zn_resolver_stats_t s;
    zn_resolver_stats(&resolver, &s);
    mp_obj_t d = mp_obj_new_dict(0);
    #define PUT(f) mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_##f), mp_obj_new_int_from_uint(s.f))
    PUT(started);
    PUT(numeric);
    PUT(cached);
    PUT(resolved);
    PUT(failed);
    PUT(cancelled);
    PUT(late);
    PUT(busy);
    PUT(flushes);
    PUT(in_use_peak);
    #undef PUT
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zz_resolver_stats_obj, zz_resolver_stats);

// ---- stock modules for the unbound-import case ---------------------------

static mp_obj_t stock_wlan_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw,
    const mp_obj_t *args) {
    (void)type;
    (void)n_args;
    (void)n_kw;
    (void)args;
    return mp_const_none;
}
static MP_DEFINE_CONST_OBJ_TYPE(stock_wlan_type, MP_QSTR_WLAN, MP_TYPE_FLAG_NONE,
    make_new, stock_wlan_make_new);

static const mp_rom_map_elem_t stock_network_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_network) },
    { MP_ROM_QSTR(MP_QSTR_STOCK), MP_ROM_INT(1) },
    { MP_ROM_QSTR(MP_QSTR_WLAN), MP_ROM_PTR(&stock_wlan_type) },
};
static MP_DEFINE_CONST_DICT(stock_network_globals, stock_network_table);
const mp_obj_module_t stock_network_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&stock_network_globals,
};

static const mp_rom_map_elem_t stock_socket_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_socket) },
    { MP_ROM_QSTR(MP_QSTR_STOCK), MP_ROM_INT(1) },
};
static MP_DEFINE_CONST_DICT(stock_socket_globals, stock_socket_table);
const mp_obj_module_t stock_socket_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&stock_socket_globals,
};

static const mp_rom_map_elem_t stock_select_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_select) },
    { MP_ROM_QSTR(MP_QSTR_STOCK), MP_ROM_INT(1) },
};
static MP_DEFINE_CONST_DICT(stock_select_globals, stock_select_table);
const mp_obj_module_t stock_select_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&stock_select_globals,
};

MP_REGISTER_MODULE(MP_QSTR_network, stock_network_module);
MP_REGISTER_EXTENSIBLE_MODULE(MP_QSTR_socket, stock_socket_module);
MP_REGISTER_EXTENSIBLE_MODULE(MP_QSTR_select, stock_select_module);

// ---- test module ---------------------------------------------------------

static const mp_rom_map_elem_t zngtest_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zngtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zz_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_bind), MP_ROM_PTR(&zz_bind_obj) },
    { MP_ROM_QSTR(MP_QSTR_complete), MP_ROM_PTR(&zz_complete_obj) },
    { MP_ROM_QSTR(MP_QSTR_queries), MP_ROM_PTR(&zz_queries_obj) },
    { MP_ROM_QSTR(MP_QSTR_pending), MP_ROM_PTR(&zz_pending_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_identity), MP_ROM_PTR(&zz_set_identity_obj) },
    { MP_ROM_QSTR(MP_QSTR_no_identity), MP_ROM_PTR(&zz_no_identity_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zz_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_resolver_stats), MP_ROM_PTR(&zz_resolver_stats_obj) },
};
static MP_DEFINE_CONST_DICT(zngtest_globals, zngtest_globals_table);

const mp_obj_module_t zngtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zngtest_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zngtest, zngtest_module);
