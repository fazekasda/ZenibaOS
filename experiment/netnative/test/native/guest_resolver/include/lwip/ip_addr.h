/* SPDX-License-Identifier: Apache-2.0
 *
 * Minimal lwIP IPv4 declarations for the N60 guest resolver host test. The
 * real N23 resolver tests cover the pinned lwIP DNS client; this fixture
 * supplies only the shape resolver.c uses so the seam's calls into N23 can
 * be counted and completed by the test. */
#ifndef ZENIBA_GUEST_LWIP_IP_ADDR_H
#define ZENIBA_GUEST_LWIP_IP_ADDR_H

#include <stdint.h>

typedef int8_t err_t;

typedef struct ip4_addr {
    uint32_t addr;
} ip4_addr_t;

typedef ip4_addr_t ip_addr_t;

#define IP_IS_V4(ip) ((void)(ip), 1)
#define ip_2_ip4(ip) ((ip4_addr_t *)(ip))
#define ip4_addr_get_u32(a) ((a)->addr)

int ip4addr_aton(const char *cp, ip4_addr_t *addr);

#endif
