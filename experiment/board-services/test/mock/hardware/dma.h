// SPDX-License-Identifier: Apache-2.0
//
// Host mock of the Pico SDK DMA calls src/display.c uses. Transfers finish at
// once and raise no interrupt.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define DMA_IRQ_1 11u
#define DMA_SIZE_8 0

typedef struct {
    int unused;
} dma_channel_config;

static inline int dma_claim_unused_channel(bool required) {
    (void)required;
    return 0;
}
static inline dma_channel_config dma_channel_get_default_config(unsigned ch) {
    (void)ch;
    return (dma_channel_config){0};
}
static inline void channel_config_set_read_increment(dma_channel_config *c, bool on) { (void)c, (void)on; }
static inline void channel_config_set_transfer_data_size(dma_channel_config *c, int size) { (void)c, (void)size; }
static inline void channel_config_set_bswap(dma_channel_config *c, bool on) { (void)c, (void)on; }
static inline void channel_config_set_dreq(dma_channel_config *c, unsigned dreq) { (void)c, (void)dreq; }
static inline void dma_channel_configure(unsigned ch, const dma_channel_config *c, volatile void *write,
                                         const volatile void *read, uint32_t count, bool trigger) {
    (void)ch, (void)c, (void)write, (void)read, (void)count, (void)trigger;
}
static inline void dma_channel_set_trans_count(unsigned ch, uint32_t count, bool trigger) {
    (void)ch, (void)count, (void)trigger;
}
static inline void dma_channel_set_read_addr(unsigned ch, const volatile void *read, bool trigger) {
    (void)ch, (void)read, (void)trigger;
}
static inline void dma_channel_wait_for_finish_blocking(unsigned ch) { (void)ch; }
static inline bool dma_channel_is_busy(unsigned ch) {
    (void)ch;
    return false;
}
static inline bool dma_irqn_get_channel_status(unsigned irq, unsigned ch) {
    (void)irq, (void)ch;
    return false;
}
static inline void dma_irqn_acknowledge_channel(unsigned irq, unsigned ch) { (void)irq, (void)ch; }
static inline void dma_irqn_set_channel_enabled(unsigned irq, unsigned ch, bool on) { (void)irq, (void)ch, (void)on; }
