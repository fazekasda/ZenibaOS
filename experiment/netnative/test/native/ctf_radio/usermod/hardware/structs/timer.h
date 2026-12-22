/* TIMER1, for the access point's guard: plain memory, but for the counter, which
 * follows the test's clock (chip.h). */
#ifndef ZENIBA_CTF_RADIO_HARDWARE_STRUCTS_TIMER_H
#define ZENIBA_CTF_RADIO_HARDWARE_STRUCTS_TIMER_H
#include <stdint.h>
typedef struct {
    volatile uint32_t alarm[4], armed, timerawl, intr, inte;
} ctr_timer_t;
ctr_timer_t *ctr_timer1(void);
#define timer1_hw ctr_timer1()
#endif
