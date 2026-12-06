// SPDX-License-Identifier: Apache-2.0
//
// See zeniba_dns.h. zeniba_dns_lwip.h supplies the lwIP API: the pinned lwIP
// on the badge, a scripted stub in the host test.
#include "zeniba_dns.h"

#include <string.h>

// Angle brackets: the include path decides, so the host test can put its
// stub first.
#include <zeniba_dns_lwip.h>

enum { FREE = 0, PENDING, DONE, FAILED };

typedef struct {
    volatile uint8_t state;
    uint16_t seq;
    ip_addr_t addr;
} zn_slot_t;

static zn_slot_t slots[ZN_DNS_SLOTS];
static zn_dns_stats_t stats;

static uint32_t make_token(unsigned index, uint16_t seq) {
    return ((uint32_t)seq << 8) | index;
}

// The pending entry `token` names, or NULL. Call with the lwIP lock held.
static zn_slot_t *lookup(uint32_t token, unsigned *state) {
    unsigned index = token & 0xff;
    if (index >= ZN_DNS_SLOTS || (token >> 24) != 0) {
        return NULL;
    }
    zn_slot_t *s = &slots[index];
    if (s->state == FREE || s->seq != (uint16_t)(token >> 8)) {
        return NULL;
    }
    *state = s->state;
    return s;
}

static void found(const char *name, const ip_addr_t *ip, void *arg) {
    (void)name;
    unsigned state;
    zn_slot_t *s = lookup((uint32_t)(uintptr_t)arg, &state);
    if (s == NULL || state != PENDING) {
        stats.late++;
        return;
    }
    if (ip != NULL) {
        s->addr = *ip;
        s->state = DONE;
        stats.resolved++;
    } else {
        s->state = FAILED;
        stats.failed++;
    }
}

int zn_dns_start(const char *host, size_t len, uint32_t *token) {
    if (len == 0 || len > ZN_DNS_HOST_MAX || memchr(host, 0, len) != NULL) {
        return ZN_DNS_EINVAL;
    }
    char name[ZN_DNS_HOST_MAX + 1];
    memcpy(name, host, len);
    name[len] = 0;

    zn_dns_lock();
    unsigned index = 0;
    while (index < ZN_DNS_SLOTS && slots[index].state != FREE) {
        index++;
    }
    if (index == ZN_DNS_SLOTS) {
        stats.busy++;
        zn_dns_unlock();
        return ZN_DNS_EBUSY;
    }
    zn_slot_t *s = &slots[index];
    s->seq = (uint16_t)(s->seq + 1);
    if (s->seq == 0) {
        s->seq = 1;
    }
    uint32_t t = make_token(index, s->seq);
    // The callback cannot run before the unlock, so PENDING is in place first.
    s->state = PENDING;
    ip_addr_t addr;
    err_t err = dns_gethostbyname(name, &addr, found, (void *)(uintptr_t)t);
    int rc;
    if (err == ERR_OK) {
        s->addr = addr;
        s->state = DONE;
        stats.resolved++;
        rc = ZN_DNS_DONE;
    } else if (err == ERR_INPROGRESS) {
        rc = ZN_DNS_PENDING;
    } else {
        s->state = FREE;
        stats.failed++;
        rc = err < 0 && err > ZN_DNS_EFAIL ? (int)err : ZN_DNS_EFAIL;
    }
    if (rc >= 0) {
        stats.started++;
        *token = t;
    }
    zn_dns_unlock();
    return rc;
}

int zn_dns_poll(uint32_t token, char *out, size_t out_len) {
    zn_dns_lock();
    unsigned state;
    zn_slot_t *s = lookup(token, &state);
    int rc;
    if (s == NULL) {
        rc = ZN_DNS_ESTALE;
    } else if (state == PENDING) {
        rc = ZN_DNS_PENDING;
    } else if (state == DONE) {
        ip_addr_t addr = s->addr;
        s->state = FREE;
        rc = ipaddr_ntoa_r(&addr, out, (int)out_len) != NULL ? ZN_DNS_DONE : ZN_DNS_EFAIL;
    } else {
        s->state = FREE;
        rc = ZN_DNS_EFAIL;
    }
    zn_dns_unlock();
    return rc;
}

void zn_dns_cancel(uint32_t token) {
    zn_dns_lock();
    unsigned state;
    zn_slot_t *s = lookup(token, &state);
    if (s != NULL) {
        if (state == PENDING) {
            stats.cancelled++;
        }
        s->state = FREE;
    }
    zn_dns_unlock();
}

void zn_dns_reset(void) {
    zn_dns_lock();
    for (unsigned i = 0; i < ZN_DNS_SLOTS; i++) {
        if (slots[i].state == PENDING) {
            stats.cancelled++;
        }
        slots[i].state = FREE;
    }
    zn_dns_unlock();
}

int zn_dns_in_use(void) {
    int n = 0;
    zn_dns_lock();
    for (unsigned i = 0; i < ZN_DNS_SLOTS; i++) {
        n += slots[i].state != FREE;
    }
    zn_dns_unlock();
    return n;
}

void zn_dns_get_stats(zn_dns_stats_t *out) {
    zn_dns_lock();
    *out = stats;
    zn_dns_unlock();
}
