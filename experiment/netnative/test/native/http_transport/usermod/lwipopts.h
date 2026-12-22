/* lwIP options for the CTF11 HTTP transport test.
 *
 * The N45 service host options, which keep the device's per-connection
 * settings (800-byte TCP MSS, 8-segment windows), with larger shared pools:
 * the clients of the test run on the same stack, so the pools serve both
 * ends. The device has 5 TCP PCBs, an 8000-byte heap and 32 segments; the
 * test takes PCBs away to reach the device's shortage.
 */
#ifndef ZENIBA_HTTP_TRANSPORT_LWIPOPTS_H
#define ZENIBA_HTTP_TRANSPORT_LWIPOPTS_H

#include "../../service_host/usermod/lwipopts.h"

#undef MEM_SIZE
#undef MEMP_NUM_TCP_SEG
#undef PBUF_POOL_SIZE
#define MEM_SIZE                        (64000)
#define MEMP_NUM_TCP_SEG                (128)
#define MEMP_NUM_TCP_PCB                24
#define PBUF_POOL_SIZE                  48

#endif
