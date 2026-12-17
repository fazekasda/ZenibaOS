/* lwIP options for the N22 station harness.
 *
 * The station netif of the pinned CYW43 driver runs the lwIP DHCP client
 * and DNS, so both are on here, as on the device (extmod/lwip-include/
 * lwipopts_common.h). The fake netif works at the IP layer, so Ethernet
 * and ARP are off, and with them DHCP address conflict detection. Every
 * entry into lwIP core state calls LWIP_ASSERT_CORE_LOCKED, which the
 * harness checks against the fake port lock.
 */
#ifndef ZENIBA_STATION_HOST_LWIPOPTS_H
#define ZENIBA_STATION_HOST_LWIPOPTS_H

#include <stdint.h>

#define LWIP_TESTMODE                   1
#define NO_SYS                          1
#define SYS_LIGHTWEIGHT_PROT            1
#define SYS_ARCH_DECL_PROTECT(lev)      do { } while (0)
#define SYS_ARCH_PROTECT(lev)           do { } while (0)
#define SYS_ARCH_UNPROTECT(lev)         do { } while (0)
typedef uint32_t sys_prot_t;

void harness_core_locked(void);
#define LWIP_ASSERT_CORE_LOCKED()       harness_core_locked()

/* 8 for a 64-bit host; the device uses 4. */
#define MEM_ALIGNMENT                   8
#define LWIP_ARP                        0
#define LWIP_ETHERNET                   0
#define LWIP_ACD                        0
#define LWIP_DHCP_DOES_ACD_CHECK        0
#define LWIP_IPV4                       1
#define LWIP_IPV6                       0
#define LWIP_RAW                        0
#define LWIP_UDP                        1
#define LWIP_TCP                        0
#define LWIP_NETCONN                    0
#define LWIP_SOCKET                     0
#define LWIP_STATS                      0
#define LWIP_DHCP                       1
#define LWIP_DNS                        1
#define DNS_MAX_SERVERS                 2
#define LWIP_DHCP_CHECK_LINK_UP         1
#define LWIP_IGMP                       0
#define LWIP_NETIF_LOOPBACK             0
#define LWIP_NETIF_HOSTNAME             0
#define LWIP_NETIF_STATUS_CALLBACK      1
#define LWIP_NETIF_LINK_CALLBACK        1

#define MEMP_NUM_UDP_PCB                (4 + 1)
#define MEMP_NUM_SYS_TIMEOUT            (LWIP_NUM_SYS_TIMEOUT_INTERNAL + 4)
#define MEM_SIZE                        (8000)
#define PBUF_POOL_SIZE                  16
#define sys_jiffies                     sys_now

#endif
