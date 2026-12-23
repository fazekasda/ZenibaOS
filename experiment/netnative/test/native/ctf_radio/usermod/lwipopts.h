/* lwIP options for the CTF12 access point test.
 *
 * The N45 service host options with Ethernet, ARP and the memory counters on,
 * and with the pools and the heap of the CTF image (znet_ctf_lwip.h): the clients
 * of this test are not on lwIP, so every PCB and buffer in use is the badge's. */
#ifndef ZENIBA_CTF_RADIO_LWIPOPTS_H
#define ZENIBA_CTF_RADIO_LWIPOPTS_H

#include "../../service_host/usermod/lwipopts.h"

#undef LWIP_ARP
#undef LWIP_ETHERNET
#undef LWIP_STATS
#define LWIP_ARP                        1
#define LWIP_ETHERNET                   1
#define LWIP_STATS                      1
#define MEM_STATS                       1
#define MEMP_STATS                      1
#define SYS_STATS                       0
#define LINK_STATS                      0
#define ETHARP_STATS                    0
#define IP_STATS                        0
#define IPFRAG_STATS                    0
#define ICMP_STATS                      0
#define UDP_STATS                       0
#define TCP_STATS                       0

#include "znet_ctf_lwip.h"

#endif
