/* SPDX-License-Identifier: Apache-2.0
 *
 * lwIP's pools and heap for the CTF image (task CTF12). The image includes this
 * at the end of ports/rp2/lwip_inc/lwipopts.h, so only that image changes. The
 * access point test measures with the same values
 * (experiment/netnative/test/native/ctf_radio).
 *
 * TCP connections. The server has six places: five peers and one that still
 * closes. The rest are handshakes and connections that wait to be accepted.
 *
 * Receive pool. Every frame of the network waits here until somebody took it. The
 * size is the sum of what connections in use keep:
 *
 *   ZNS_RX_PBUFS   what the connections of the service keep together until the
 *                  app reads it (the pool limit of zn_tcp_rx_init());
 *   2 for each     the segment that lwIP holds after a connection refused it. A
 *   connection     segment longer than our MSS takes two buffers;
 *   2              the frame at work.
 *
 * This is no bound for a client that wants to fill the pool. The first segment of a
 * connection that waits to be accepted, the segments after a refused one and the
 * answers that wait for ARP are not in the sum. One phone can fill the pool with them.
 * Frames of the others are lost then and sent again, so their pages come later
 * (docs/ctf-radio.md, "Memory of the network").
 *
 * Segments that arrive out of order are dropped on a server's connection, so the
 * phone sends them again. The connections of an HTTPS transfer, which have a port
 * of lwIP's own range, keep four. Fragments of IP packets are dropped. Nothing
 * here needs them, and they would wait in the same pool.
 *
 * Heap and segments. Everything the badge sends takes from them. Five readers that
 * stopped hold up to 1,952 bytes and 4 segments each (ZNHL_SEND_MAX and the
 * headers), 9,760 bytes together. 2,240 are left for leases, the next page and
 * the answers of TCP. A connection can hold 8 pbufs of small writes and the end of
 * the reply, so five need 45 segments.
 */
#ifndef ZENIBA_ZNET_CTF_LWIP_H
#define ZENIBA_ZNET_CTF_LWIP_H

#define ZNS_RX_PBUFS 16

#undef MEMP_NUM_TCP_PCB
#define MEMP_NUM_TCP_PCB 10

#undef PBUF_POOL_SIZE
#define PBUF_POOL_SIZE (ZNS_RX_PBUFS + 2 * MEMP_NUM_TCP_PCB + 2)

#undef MEMP_NUM_TCP_SEG
#define MEMP_NUM_TCP_SEG 48

#undef MEM_SIZE
#define MEM_SIZE 12000

#define TCP_OOSEQ_PBUFS_LIMIT(pcb) ((pcb)->local_port < 0xc000u ? 0u : 4u)

#undef IP_REASSEMBLY
#define IP_REASSEMBLY 0
#undef LWIP_IPV6_REASS
#define LWIP_IPV6_REASS 0

#endif
