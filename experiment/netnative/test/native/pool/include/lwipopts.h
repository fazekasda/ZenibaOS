/* lwIP options for the K06 pool test: the N07 harness's (the device's TCP
 * settings and heap) with the resolver and the pool counters on, and with the
 * native image's pool rule (firmware/net/znet_pools.h). The PCB count is
 * lwIP's 5, as in the image. */
#ifndef ZENIBA_POOL_TEST_LWIPOPTS_H
#define ZENIBA_POOL_TEST_LWIPOPTS_H

#include "../../../lwip/include/lwipopts.h"

#undef LWIP_DNS
#define LWIP_DNS                        1
#undef LWIP_STATS
#define LWIP_STATS                      1
#define MEM_STATS                       0
#define MEMP_STATS                      1
#define SYS_STATS                       0
#define LINK_STATS                      0
#define ETHARP_STATS                    0
#define IP_STATS                        0
#define IPFRAG_STATS                    0
#define ICMP_STATS                      0
#define UDP_STATS                       0
#define TCP_STATS                       0

#include "znet_pools.h"

#endif
