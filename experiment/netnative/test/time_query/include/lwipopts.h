/* lwIP options for the N29 time query harness.
 *
 * The DNS settings are the device's (extmod/lwip-include/lwipopts_common.h
 * of the pinned MicroPython and the lwIP defaults it keeps): LWIP_DNS with
 * mDNS queries, a 4-entry table and 4 requests, 2 servers, 4 retries and
 * LWIP_DNS_SECURE with all three bits, so a new query uses a fresh random
 * source port and a name already being asked joins that query. The fake
 * netif works at the IP layer, so Ethernet, ARP and DHCP are off. IPv6 is
 * off; the device has it on, which only widens the address type, and
 * resolver.c rejects a non-IPv4 answer. Every entry into lwIP core state
 * calls LWIP_ASSERT_CORE_LOCKED, which the harness checks against the fake
 * port lock. Six more UDP PCBs than N23: the time query, the simulated
 * download and four endpoints that fill the UDP table.
 */
#ifndef ZENIBA_TIME_QUERY_HOST_LWIPOPTS_H
#define ZENIBA_TIME_QUERY_HOST_LWIPOPTS_H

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
#define LWIP_IPV4                       1
#define LWIP_IPV6                       0
#define LWIP_RAW                        0
#define LWIP_UDP                        1
#define LWIP_TCP                        0
#define LWIP_NETCONN                    0
#define LWIP_SOCKET                     0
#define LWIP_STATS                      0
#define LWIP_DHCP                       0
#define LWIP_DNS                        1
#define LWIP_DNS_SUPPORT_MDNS_QUERIES   1
#define DNS_MAX_SERVERS                 2
#define LWIP_IGMP                       0
#define LWIP_NETIF_LOOPBACK             0
#define LWIP_NETIF_HOSTNAME             0

#define MEMP_NUM_UDP_PCB                (4 + 1 + 6)
#define MEMP_NUM_SYS_TIMEOUT            (LWIP_NUM_SYS_TIMEOUT_INTERNAL + 4)
#define MEM_SIZE                        (8000)
#define PBUF_POOL_SIZE                  16
#define sys_jiffies                     sys_now

#endif
