/* N55 proposed configuration. See pools/README.md for how each figure was
 * chosen. Only the pools change; the heap, MSS, window and send buffer stay
 * at the stock values so that TCP behaviour on the wire is the same.
 */
#include_next "lwipopts.h"
#include "pools_common.h"
#define POOLS_FIT 1

#ifndef POOLS_DEV_TCP_PCB
#define POOLS_DEV_TCP_PCB 10
#endif
#ifndef POOLS_DEV_TCP_LISTEN
#define POOLS_DEV_TCP_LISTEN 4
#endif
#ifndef POOLS_DEV_TCP_SEG
#define POOLS_DEV_TCP_SEG 64
#endif
#ifndef POOLS_DEV_PBUF_POOL
#define POOLS_DEV_PBUF_POOL 48
#endif
#ifndef POOLS_DEV_MEM_SIZE
#define POOLS_DEV_MEM_SIZE 8000
#endif

#define MEMP_NUM_TCP_PCB (POOLS_DEV_TCP_PCB + POOLS_HARNESS_PCBS)
#define MEMP_NUM_TCP_PCB_LISTEN (POOLS_DEV_TCP_LISTEN + POOLS_HARNESS_LISTEN)
#undef MEMP_NUM_TCP_SEG
#define MEMP_NUM_TCP_SEG POOLS_DEV_TCP_SEG
#define PBUF_POOL_SIZE POOLS_DEV_PBUF_POOL
#undef MEM_SIZE
#define MEM_SIZE POOLS_DEV_MEM_SIZE
