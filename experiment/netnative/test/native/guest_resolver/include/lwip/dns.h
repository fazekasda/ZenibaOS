/* SPDX-License-Identifier: Apache-2.0
 *
 * Minimal lwIP DNS declarations for the N60 guest resolver host test. */
#ifndef ZENIBA_GUEST_LWIP_DNS_H
#define ZENIBA_GUEST_LWIP_DNS_H

#include "lwip/ip_addr.h"

typedef void (*dns_found_callback)(const char *name, const ip_addr_t *ipaddr,
    void *callback_arg);

#define ERR_OK          0
#define ERR_MEM         (-1)
#define ERR_BUF         (-2)
#define ERR_TIMEOUT     (-3)
#define ERR_VAL         (-6)
#define ERR_INPROGRESS  (-5)
#define ERR_ARG         (-16)

err_t dns_gethostbyname(const char *name, ip_addr_t *addr,
    dns_found_callback found, void *callback_arg);
void dns_flush_all(void);

#endif
