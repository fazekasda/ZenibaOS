/* lwIP options for the N74 mDNS publication harness.
 *
 * The N07 harness options (experiment/netnative/test/lwip/include), found
 * by #include_next, plus what the device has on: IGMP and the mDNS responder
 * with one netif client data slot and one service (MDNS_MAX_SERVICES, the
 * lwIP default the port keeps). The IGMP group pool keeps the default of 8.
 */
#ifndef ZENIBA_MDNS_PUBLISH_HOST_LWIPOPTS_H
#define ZENIBA_MDNS_PUBLISH_HOST_LWIPOPTS_H

#include_next <lwipopts.h>

#undef LWIP_IGMP
#define LWIP_IGMP                       1
#define LWIP_MDNS_RESPONDER             1
#define LWIP_NUM_NETIF_CLIENT_DATA      1
#define MDNS_MAX_SERVICES               1

#endif
