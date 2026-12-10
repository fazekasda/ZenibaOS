// SPDX-License-Identifier: Apache-2.0
//
// Host mock of the Pico SDK PIO calls src/display.c uses. A write to fdebug
// reads back, so the driver always finds the state machine stalled.
#pragma once

#include "hardware/gpio.h"

#include <stdbool.h>
#include <stdint.h>

#define PICO_OK 0
#define PIO_FDEBUG_TXSTALL_LSB 24u
#define PIO_FIFO_JOIN_TX 1

typedef struct {
    volatile uint32_t fdebug;
    volatile uint32_t txf[4];
} pio_mock_t;
typedef pio_mock_t *PIO;
extern pio_mock_t pio_mock;
#define pio1 (&pio_mock)

typedef struct {
    int unused;
} pio_sm_config;
typedef struct {
    int unused;
} pio_program_t;

static inline int pio_set_gpio_base(PIO p, unsigned base) {
    (void)p, (void)base;
    return PICO_OK;
}
static inline unsigned pio_get_gpio_base(PIO p) {
    (void)p;
    return 16;
}
static inline int pio_claim_unused_sm(PIO p, bool required) {
    (void)p, (void)required;
    return 0;
}
static inline void pio_sm_unclaim(PIO p, unsigned sm) { (void)p, (void)sm; }
static inline bool pio_can_add_program(PIO p, const pio_program_t *prog) {
    (void)p, (void)prog;
    return true;
}
static inline int pio_add_program(PIO p, const pio_program_t *prog) {
    (void)p, (void)prog;
    return 0;
}
static inline void pio_remove_program(PIO p, const pio_program_t *prog, unsigned offset) {
    (void)p, (void)prog, (void)offset;
}
static inline void pio_gpio_init(PIO p, unsigned pin) { (void)p, (void)pin; }
static inline unsigned pio_get_dreq(PIO p, unsigned sm, bool tx) {
    (void)p, (void)sm, (void)tx;
    return 0;
}
static inline void pio_sm_set_consecutive_pindirs(PIO p, unsigned sm, unsigned base, unsigned n, bool out) {
    (void)p, (void)sm, (void)base, (void)n, (void)out;
}
static inline void sm_config_set_out_pins(pio_sm_config *c, unsigned base, unsigned n) { (void)c, (void)base, (void)n; }
static inline void sm_config_set_sideset_pins(pio_sm_config *c, unsigned base) { (void)c, (void)base; }
static inline void sm_config_set_fifo_join(pio_sm_config *c, int join) { (void)c, (void)join; }
static inline void sm_config_set_out_shift(pio_sm_config *c, bool right, bool autopull, unsigned n) {
    (void)c, (void)right, (void)autopull, (void)n;
}
static inline void sm_config_set_clkdiv_int_frac8(pio_sm_config *c, uint32_t div, uint8_t frac) {
    (void)c, (void)div, (void)frac;
}
static inline void pio_sm_init(PIO p, unsigned sm, unsigned offset, const pio_sm_config *c) {
    (void)p, (void)sm, (void)offset, (void)c;
}
static inline void pio_sm_set_enabled(PIO p, unsigned sm, bool on) { (void)p, (void)sm, (void)on; }
static inline void pio_sm_put(PIO p, unsigned sm, uint32_t v) { (void)p, (void)sm, (void)v; }
