/* lwIP options for the N76 discovery binding harness.
 *
 * The N07 harness options (experiment/netnative/test/lwip/include), found
 * by #include_next, plus IGMP, the real mDNS responder and the search code
 * of the two staged patches. The request table is raised from the pin's
 * default 2 so two browses and their instance/host resolution queries can
 * coexist: 2 * (1 PTR + 8 ANY + 8 A) = 34, rounded to 40. Every lwIP core
 * entry asserts that the test's port lock is held, as the device does with
 * the cyw43/lwIP lock.
 */
#ifndef ZENIBA_DISCOVERY_HOST_LWIPOPTS_H
#define ZENIBA_DISCOVERY_HOST_LWIPOPTS_H

#include_next <lwipopts.h>

#undef LWIP_IGMP
#define LWIP_IGMP                       1
#define LWIP_MDNS_RESPONDER             1
#define LWIP_NUM_NETIF_CLIENT_DATA      1
#define MDNS_MAX_SERVICES               1
#define LWIP_MDNS_SEARCH                1
#define MDNS_MAX_REQUESTS               40

void zdtest_core_locked(void);
#define LWIP_ASSERT_CORE_LOCKED()       zdtest_core_locked()

#endif
