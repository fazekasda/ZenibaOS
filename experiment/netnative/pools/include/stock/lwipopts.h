/* N55 stock configuration: the lwIP pools of the V1 candidate and the
 * netnative image today. extmod/lwip-include/lwipopts_common.h of the pinned
 * MicroPython sets MEM_SIZE 8000, TCP_MSS 800, TCP_WND and TCP_SND_BUF 6400
 * and MEMP_NUM_TCP_SEG 32 (the N07 options copy them). It sets nothing for
 * the other TCP pools, so lwIP's defaults apply: 5 TCP PCBs, 8 listening
 * PCBs, 16 pool pbufs and 16 reference pbufs. The image audit's budget.txt
 * confirms the element sizes and counts (TCP_PCB 196 x 5, TCP_PCB_LISTEN
 * 72 x 8, TCP_SEG 16 x 32, PBUF_POOL 892 x 16, PBUF 16 x 16).
 */
#include_next "lwipopts.h"
#include "pools_common.h"
#define POOLS_FIT 0

#define POOLS_DEV_TCP_PCB 5
#define POOLS_DEV_TCP_LISTEN 8
#define POOLS_DEV_TCP_SEG 32
#define POOLS_DEV_PBUF_POOL 16
#define POOLS_DEV_MEM_SIZE 8000

#define MEMP_NUM_TCP_PCB (POOLS_DEV_TCP_PCB + POOLS_HARNESS_PCBS)
#define MEMP_NUM_TCP_PCB_LISTEN (POOLS_DEV_TCP_LISTEN + POOLS_HARNESS_LISTEN)
