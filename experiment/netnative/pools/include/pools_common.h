/* N55: what both pool configurations share, on top of the N07 host options
 * (experiment/netnative/test/lwip/include/lwipopts.h, which copies the
 * device's heap, MSS, window, send buffer and segment pool).
 *
 * lwIP's own statistics give the peaks: lwip_stats.mem for the heap and
 * lwip_stats.memp[] for each pool. They are counters, not behaviour, so
 * switching them on does not change which pool a request uses.
 *
 * The harness shares one lwIP stack between the code under test and the
 * HTTPS servers of the N40 transfer tests, so the test pools carry the
 * servers' demand on top of the device figure: POOLS_HARNESS_PCBS TCP PCBs
 * (one server end per transfer) and POOLS_HARNESS_LISTEN listening PCBs
 * (the N36 and N40 server listeners). The pool figures below are the
 * device's. A run without the servers parks that many idle PCBs instead,
 * so the device limit is the same in every case.
 */
#ifndef ZENIBA_POOLS_COMMON_H
#define ZENIBA_POOLS_COMMON_H

#undef LWIP_STATS
#define LWIP_STATS 1
#define LWIP_STATS_DISPLAY 0
#define MEM_STATS 1
#define MEMP_STATS 1

#define POOLS_HARNESS_PCBS 2
#define POOLS_HARNESS_LISTEN 2

#endif
