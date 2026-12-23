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
 *   2 for each     the segment that lwIP holds after a connection refused it,
 *   connection     or its segments that arrived out of order. A segment longer
 *                  than our MSS takes two buffers;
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
 * lwIP's default. Each connection keeps its 2 of the sum; the peer sends the
 * others again. */
#ifndef TCP_OOSEQ_MAX_PBUFS
#define TCP_OOSEQ_MAX_PBUFS 2
#endif

#endif
