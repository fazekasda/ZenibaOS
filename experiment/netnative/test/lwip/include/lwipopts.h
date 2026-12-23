/* lwIP options for the N07 host harness.
 *
 * The heap, TCP and UDP pool settings copy the pinned MicroPython
 * configuration (extmod/lwip-include/lwipopts_common.h with
 * MEM_SIZE 8000, and ports/rp2/lwip_inc/lwipopts.h). The harness leaves
 * out what it does not exercise: Ethernet and ARP (the fake netif works
 * at the IP layer), IPv6, DHCP, DNS, IGMP and mDNS. The UDP PCB count
 * matches the device. The timeout pool is smaller because fewer internal
 * timers run and the extra allowance covers IPv4 only.
 */
#ifndef ZENIBA_LWIP_HOST_LWIPOPTS_H
#define ZENIBA_LWIP_HOST_LWIPOPTS_H

#include <stdint.h>

#define LWIP_TESTMODE                   1
#define NO_SYS                          1
#define SYS_LIGHTWEIGHT_PROT            1
#define SYS_ARCH_DECL_PROTECT(lev)      do { } while (0)
#define SYS_ARCH_PROTECT(lev)           do { } while (0)
#define SYS_ARCH_UNPROTECT(lev)         do { } while (0)
typedef uint32_t sys_prot_t;

/* The device uses 4 on a 32-bit core. A 64-bit host needs 8, or
 * pbuf and PCB fields are misaligned. */
#define MEM_ALIGNMENT                   8
#define LWIP_CHKSUM_ALGORITHM           3
#define LWIP_CHECKSUM_CTRL_PER_NETIF    1
#define LWIP_ARP                        0
#define LWIP_ETHERNET                   0
#define LWIP_IPV4                       1
#define LWIP_IPV6                       0
#define LWIP_RAW                        1
#define LWIP_UDP                        1
#define LWIP_TCP                        1
#define LWIP_NETCONN                    0
#define LWIP_SOCKET                     0
#define LWIP_STATS                      0
#define LWIP_DHCP                       0
#define LWIP_DNS                        0
#define LWIP_IGMP                       0
#define LWIP_NETIF_LOOPBACK             0
#define LWIP_NETIF_STATUS_CALLBACK      1
#define LWIP_NETIF_EXT_STATUS_CALLBACK  1

/* Device settings except for the IPv4-only timeout budget. */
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

/* The TCP close poll uses one lwIP extension per PCB for its lifetime. */
#define LWIP_TCP_PCB_NUM_EXT_ARGS 1

#endif
