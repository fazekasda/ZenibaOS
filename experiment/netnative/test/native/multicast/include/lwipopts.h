/* lwIP options for the N53 multicast harness.
 *
 * The N07 harness options (experiment/netnative/test/lwip/include), found
 * by #include_next, plus what the device has on for multicast
 * (extmod/lwip-include/lwipopts_common.h of the pinned MicroPython): IGMP,
 * which turns on LWIP_MULTICAST_TX_OPTIONS by default, and the mDNS
 * responder with one netif client data slot. MEMP_NUM_UDP_PCB (4 + 1) and
 * the timeout allowance of the N07 options already count the responder.
 * The IGMP group pool keeps the lwIP default of 8, as on the device.
 */
#ifndef ZENIBA_MULTICAST_HOST_LWIPOPTS_H
#define ZENIBA_MULTICAST_HOST_LWIPOPTS_H

#include_next <lwipopts.h>

#undef LWIP_IGMP
#define LWIP_IGMP                       1
#define LWIP_MDNS_RESPONDER             1
#define LWIP_NUM_NETIF_CLIENT_DATA      1
#define MDNS_MAX_SERVICES               1

#endif
