/* lwIP options for the N45 production service host test.
 *
 * The station, DHCP client, DNS client and TCP/UDP stream leaves of the
 * production service run over the pinned lwIP core. The device settings
 * (extmod/lwip-include/lwipopts_common.h and ports/rp2/lwip_inc/lwipopts.h)
 * are kept where the test exercises them: 8 kB heap, 800-byte TCP MSS,
 * 8-segment windows, 4-entry DNS table with 2 servers and 5 UDP PCBs. The
 * fake netif works at the IP layer, so Ethernet and ARP are off and IPv6 is
 * off. Every entry into lwIP core state calls LWIP_ASSERT_CORE_LOCKED,
 * checked against the test's recursive port lock.
 */
#ifndef ZENIBA_SERVICE_HOST_LWIPOPTS_H
#define ZENIBA_SERVICE_HOST_LWIPOPTS_H

#include <stdint.h>

#define LWIP_TESTMODE                   1
#define NO_SYS                          1
#define SYS_LIGHTWEIGHT_PROT            1
#define SYS_ARCH_DECL_PROTECT(lev)      do { } while (0)
#define SYS_ARCH_PROTECT(lev)           do { } while (0)
#define SYS_ARCH_UNPROTECT(lev)         do { } while (0)
typedef uint32_t sys_prot_t;

void znsvc_core_locked(void);
#define LWIP_ASSERT_CORE_LOCKED()       znsvc_core_locked()

/* 8 for a 64-bit host; the device uses 4. */
#define MEM_ALIGNMENT                   8
#define LWIP_CHKSUM_ALGORITHM           3
#define LWIP_CHECKSUM_CTRL_PER_NETIF    1
#define LWIP_ARP                        0
#define LWIP_ETHERNET                   0
#define LWIP_ACD                        0
#define LWIP_DHCP_DOES_ACD_CHECK        0
#define LWIP_IPV4                       1
#define LWIP_IPV6                       0
#define LWIP_RAW                        1
#define LWIP_UDP                        1
#define LWIP_TCP                        1
#define LWIP_NETCONN                    0
#define LWIP_SOCKET                     0
#define LWIP_STATS                      0
#define LWIP_DHCP                       1
#define LWIP_DNS                        1
#define LWIP_DNS_SUPPORT_MDNS_QUERIES   1
#define DNS_MAX_SERVERS                 2
#define LWIP_DHCP_CHECK_LINK_UP         1
#define LWIP_IGMP                       0
#define LWIP_NETIF_LOOPBACK             0
#define LWIP_NETIF_HOSTNAME             0
#define LWIP_NETIF_STATUS_CALLBACK      1
#define LWIP_NETIF_LINK_CALLBACK        1
#define LWIP_NETIF_EXT_STATUS_CALLBACK  1

#define MEMP_NUM_UDP_PCB                (4 + 1)
#define MEMP_NUM_SYS_TIMEOUT            (LWIP_NUM_SYS_TIMEOUT_INTERNAL + (2 + 5))
#define SO_REUSE                        1
#define TCP_LISTEN_BACKLOG              1
#define MEM_SIZE                        (8000)
#define TCP_MSS                         (800)
#define TCP_WND                         (8 * TCP_MSS)
#define TCP_SND_BUF                     (8 * TCP_MSS)
#define MEMP_NUM_TCP_SEG                (32)
#define sys_jiffies                     sys_now

/* The pool and the out-of-order limit of the native image (K06). */
#include "../../../../../../firmware/net/znet_pools.h"

#endif
