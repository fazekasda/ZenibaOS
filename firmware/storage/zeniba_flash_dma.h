// SPDX-License-Identifier: Apache-2.0
//
// The flash service's DMA rule (task S02), shared by the RP2350 port and the
// host simulation so the tests exercise the code the badge runs.
//
// A channel matters if it is busy, or if a channel that matters chains to it
// and it is enabled: a chained channel starts by itself when its predecessor
// finishes, possibly in the middle of a flash operation. It is a hazard if
// it matters and its read or write address lies in the XIP/PSRAM space
// 0x10000000-0x1fffffff, which faults while the flash is out of XIP mode.
// SRAM-to-peripheral transfers (the display's chunks, the radio's SPI
// buffers) are not hazards and keep running.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define ZF_XIP_SPACE_START 0x10000000u
#define ZF_XIP_SPACE_END 0x20000000u

// RP2350 CH_CTRL_TRIG fields.
#define ZF_DMA_CTRL_BUSY (1u << 26)
#define ZF_DMA_CTRL_CHAIN_LSB 13u
#define ZF_DMA_CTRL_CHAIN_MASK (0xfu << ZF_DMA_CTRL_CHAIN_LSB)
#define ZF_DMA_CTRL_EN (1u << 0)
#define ZF_DMA_CHANNELS 16u

typedef struct {
    uint32_t ctrl;
    uint32_t read_addr;
    uint32_t write_addr;
} zf_dma_channel_t;

// Always inlined: the masked section calls it, and an out-of-line copy
// could land in flash.
#define ZF_ALWAYS_INLINE static inline __attribute__((always_inline))

ZF_ALWAYS_INLINE bool zf_in_xip_space(uint32_t addr) {
    return addr >= ZF_XIP_SPACE_START && addr < ZF_XIP_SPACE_END;
}

// Returns a bit mask of the hazardous channels among n (n <= 16).
ZF_ALWAYS_INLINE uint32_t zf_dma_xip_hazards(const zf_dma_channel_t *ch, uint32_t n) {
    uint32_t active = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (ch[i].ctrl & ZF_DMA_CTRL_BUSY) {
            active |= 1u << i;
        }
    }
    for (uint32_t grew = 1; grew;) {
        grew = 0;
        for (uint32_t i = 0; i < n; i++) {
            if (!(active & (1u << i))) {
                continue;
            }
            uint32_t next = (ch[i].ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
            if (next != i && next < n && !(active & (1u << next)) && (ch[next].ctrl & ZF_DMA_CTRL_EN)) {
                active |= 1u << next;
                grew = 1;
            }
        }
    }
    uint32_t hazards = 0;
    for (uint32_t i = 0; i < n; i++) {
        if ((active & (1u << i)) && (zf_in_xip_space(ch[i].read_addr) || zf_in_xip_space(ch[i].write_addr))) {
            hazards |= 1u << i;
        }
    }
    return hazards;
}
