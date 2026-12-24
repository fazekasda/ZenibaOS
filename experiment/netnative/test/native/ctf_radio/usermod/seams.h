// SPDX-License-Identifier: Apache-2.0
// The host seams of the transport, the radio mailbox and station admission,
// defined in chip.h and ctfradiotest.c.
#ifndef ZENIBA_CTF_RADIO_SEAMS_H
#define ZENIBA_CTF_RADIO_SEAMS_H
#include <stdint.h>
int get_core_num(void);
void ctr_relax(void);
void ctr_hook(const char *point);
void ctr_race(void);
void ctr_guard_spins(void);
#define ZNHL_CORE() get_core_num()
#define ZNHL_RELAX() ctr_relax()
#define ZNU_CORE() get_core_num()
#define ZNU_RELAX() ctr_relax()
#define ZNU_HOOK(point) ctr_hook(point)
void ctr_order(uint32_t *counter);
#define ZNU_ORDER_SEAM(counter) ctr_order(&(counter))
int ctr_short(void);
#define ZNU_SHORT() ctr_short()
#define ZRD_HOOK(point) ctr_hook(point)
#define ZNR_ADM_RACE_POINT() ctr_race()
#define ZNRC_GUARD_SPIN() ctr_guard_spins()
#endif
