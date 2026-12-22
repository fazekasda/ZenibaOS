// SPDX-License-Identifier: Apache-2.0
// The host seams of znet_http_lwip.c, defined in nhttest.c.
#ifndef ZENIBA_HTTP_TRANSPORT_SEAMS_H
#define ZENIBA_HTTP_TRANSPORT_SEAMS_H
#include <stdint.h>
int nht_core(void);
void nht_relax(void);
void nht_collect(void);
uint32_t nht_floor(void);
#define ZNHL_CORE() nht_core()
#define ZNHL_RELAX() nht_relax()
#define ZNHL_BEFORE_COLLECT() nht_collect()
#define ZNHL_SEGMENT_MIN nht_floor()
#endif
