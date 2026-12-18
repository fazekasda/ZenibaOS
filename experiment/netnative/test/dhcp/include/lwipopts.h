/* lwIP options for the N50 DHCP server harness.
 *
 * The netifs work at the IP layer, so Ethernet and ARP are off, and with
 * them DHCP address conflict detection. The lwIP DHCP client is on for the
 * interoperability case. SO_REUSE stays off, as on the device
 * (extmod/lwip-include/lwipopts_common.h), so a second bind to port 67
 * fails. Incoming checksums are not checked: the harness writes IP and UDP
 * headers without them.
 */
#ifndef ZENIBA_DHCP_HOST_LWIPOPTS_H
#define ZENIBA_DHCP_HOST_LWIPOPTS_H

#include <stdint.h>

#define LWIP_TESTMODE                   1
#define NO_SYS                          1
#define SYS_LIGHTWEIGHT_PROT            1
#define SYS_ARCH_DECL_PROTECT(lev)      do { } while (0)
#define SYS_ARCH_PROTECT(lev)           do { } while (0)
#define SYS_ARCH_UNPROTECT(lev)         do { } while (0)
typedef uint32_t sys_prot_t;

/* 8 for a 64-bit host; the device uses 4. */
#define MEM_ALIGNMENT                   8
#define LWIP_ARP                        0
#define LWIP_ETHERNET                   0
#define LWIP_ACD                        0
#define LWIP_DHCP_DOES_ACD_CHECK        0
#define LWIP_IPV4                       1
/* run.sh builds once IPv4 only and once dual stack, as the RP2 port
 * (LWIP_IPV6 1). */
#ifndef HARNESS_IPV6
#define HARNESS_IPV6                    0
#endif
#define LWIP_IPV6                       HARNESS_IPV6
/* 64-bit host pointers do not fit the IPv6 fragment header. */
#define IPV6_FRAG_COPYHEADER            1
#define LWIP_RAW                        0
#define LWIP_UDP                        1
#define LWIP_TCP                        0
#define LWIP_NETCONN                    0
#define LWIP_SOCKET                     0
#define LWIP_STATS                      0
#define LWIP_DHCP                       1
#define LWIP_DNS                        0
#define LWIP_IGMP                       0
#define LWIP_NETIF_LOOPBACK             0
#define LWIP_NETIF_HOSTNAME             0
#define SO_REUSE                        0
#define CHECKSUM_CHECK_IP               0
#define CHECKSUM_CHECK_UDP              0

#define MEMP_NUM_UDP_PCB                6
#define MEMP_NUM_SYS_TIMEOUT            (LWIP_NUM_SYS_TIMEOUT_INTERNAL + 4)
#define MEM_SIZE                        (16000)
#define PBUF_POOL_SIZE                  16
#define sys_jiffies                     sys_now

#endif
