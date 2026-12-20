/* lwIP options for the N75 mDNS browse harness.
 *
 * The N07 harness options (experiment/netnative/test/lwip/include), found
 * by #include_next, plus IGMP and the real mDNS responder/search code. The
 * request table is raised from the pin's default 2 so one browse and its
 * instance/host resolution queries can coexist: 2 browses * (1 PTR + 8
 * instance ANY + 8 host A) = 34, rounded up to 40.
 */
#ifndef ZENIBA_MDNS_BROWSE_HOST_LWIPOPTS_H
#define ZENIBA_MDNS_BROWSE_HOST_LWIPOPTS_H

#include_next <lwipopts.h>

#undef LWIP_IGMP
#define LWIP_IGMP                       1
#define LWIP_MDNS_RESPONDER             1
#define LWIP_NUM_NETIF_CLIENT_DATA      1
#define MDNS_MAX_SERVICES               1
#define LWIP_MDNS_SEARCH                1
#define MDNS_MAX_REQUESTS               40

#endif
