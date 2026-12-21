// Host stub of the lwIP address type and IP_ADDR4 (N88 test): an IPv4 address
// in host order, enough for the runtime to pass to the DHCP server.
#ifndef RADIO_RUNTIME_TEST_LWIP_IP_ADDR_H
#define RADIO_RUNTIME_TEST_LWIP_IP_ADDR_H

#include <stdint.h>

typedef struct ip_addr_t {
    uint32_t addr;
} ip_addr_t;

#define IP_ADDR4(ipaddr, a, b, c, d) \
    do { \
        (ipaddr)->addr = ((uint32_t)(a) << 24) | ((uint32_t)(b) << 16) | \
            ((uint32_t)(c) << 8) | (uint32_t)(d); \
    } while (0)

#endif
