// SPDX-License-Identifier: Apache-2.0
//
// Host stand-in for the lwIP API that zeniba_dns.c uses. host_dns.c scripts
// what dns_gethostbyname() returns and fires callbacks by hand.
#pragma once

#include <stdint.h>
#include <stdio.h>

typedef int8_t err_t;
#define ERR_OK 0
#define ERR_MEM (-1)
#define ERR_INPROGRESS (-5)
#define ERR_VAL (-6)
#define ERR_ARG (-16)

typedef struct {
    uint32_t addr;
} ip_addr_t;

typedef void (*dns_found_callback)(const char *name, const ip_addr_t *ipaddr, void *callback_arg);

err_t dns_gethostbyname(const char *hostname, ip_addr_t *addr, dns_found_callback found, void *callback_arg);

static inline char *ipaddr_ntoa_r(const ip_addr_t *a, char *buf, int buflen) {
    int n = snprintf(buf, (size_t)buflen, "%u.%u.%u.%u", (unsigned)(a->addr >> 24) & 0xff,
        (unsigned)(a->addr >> 16) & 0xff, (unsigned)(a->addr >> 8) & 0xff, (unsigned)a->addr & 0xff);
    return n > 0 && n < buflen ? buf : NULL;
}

extern int stub_lock_depth;
extern int stub_lock_violations;

static inline void zn_dns_lock(void) {
    if (stub_lock_depth++ != 0) {
        stub_lock_violations++;
    }
}

static inline void zn_dns_unlock(void) {
    if (--stub_lock_depth != 0) {
        stub_lock_violations++;
    }
}
