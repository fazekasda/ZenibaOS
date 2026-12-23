/* SPDX-License-Identifier: Apache-2.0
 *
 * lwIP's receive pool and out-of-order limit for the native network images
 * (K06). One rule for every image: the image includes this at the end of
 * ports/rp2/lwip_inc/lwipopts.h, after any figure of its own, the network
 * service uses the same ZNS_RX_PBUFS, and the service's host builds include it
 * too. V1 does not include it.
 *
 * Receive pool. Every frame of the network waits here until somebody took it.
 * The size is the sum of what connections in use keep:
 *
 *   ZNS_RX_PBUFS   what the connections of the service keep together until the
 *                  app reads it (the pool limit of zn_tcp_rx_init());
 *   2 for each     what a connection holds outside that limit (the first segment
 *   connection     of an empty stream and the segment that lwIP keeps after a
 *                  refusal), or segments that arrived out of order;
 *   2              the frame at work.
 *
 * DNS, DHCP and UDP keep nothing here: lwIP and the service copy a datagram and
 * free it. The sum is no bound for peers that want to fill the pool
 * (docs/network-native-reference.md, "Memory of the network").
 */
#ifndef ZENIBA_ZNET_POOLS_H
#define ZENIBA_ZNET_POOLS_H

/* Two receive windows of full segments, which two transfers need, and 8 more
 * (#149). An image with its own figure defines it before this. */
#ifndef ZNS_RX_PBUFS
#define ZNS_RX_PBUFS (2 * (TCP_WND / TCP_MSS) + 8)
#endif

#ifndef PBUF_POOL_SIZE
#define PBUF_POOL_SIZE (ZNS_RX_PBUFS + 2 * MEMP_NUM_TCP_PCB + 2)
#endif

/* Segments that arrive out of order wait in the same pool, without a limit in
 * lwIP's default. All connections share the room for one window without its
 * first segment: one download over a lossy link keeps what arrived after a
 * loss, and no number of connections keeps more. The peer sends the others
 * again. An image with its own limit defines TCP_OOSEQ_PBUFS_LIMIT before
 * this. */
#ifndef TCP_OOSEQ_PBUFS_LIMIT
#define ZN_OOSEQ_PBUFS (TCP_WND / TCP_MSS - 1)
struct tcp_pcb;
unsigned short zn_ooseq_limit(const struct tcp_pcb *pcb); /* tcp_rx.c */
#define TCP_OOSEQ_PBUFS_LIMIT(pcb) zn_ooseq_limit(pcb)
#endif

/* The TCP close poll uses one lwIP extension per PCB for its lifetime. */
#define LWIP_TCP_PCB_NUM_EXT_ARGS 1

#endif
