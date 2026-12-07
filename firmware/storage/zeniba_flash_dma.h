// SPDX-License-Identifier: Apache-2.0
//
// The flash service's DMA rule (task S02), shared by the RP2350 port and the
// host simulation so the tests exercise the code the badge runs.
//
// Hazard: a channel matters if it is busy, or if a channel that matters
// chains to it and it is enabled: a chained channel starts by itself when
// its predecessor finishes, possibly in the middle of a flash operation. It
// is a hazard if it matters and its read or write address lies in the
// XIP/PSRAM space 0x10000000-0x1fffffff, which faults while the flash is out
// of XIP mode. SRAM-to-peripheral transfers (the display's chunks, the
// radio's SPI buffers) are not hazards and keep running.
//
// Observation: the channels are read one register at a time while they
// keep running, so one pass can miss a handoff. Channel 9 may finish and
// start channel 3 after channel 3 was read idle and before channel 9 was
// read, and the pass sees neither busy. zf_dma_quiet() therefore takes
// passes until two consecutive ones agree on the busy bit of every relevant
// channel: one that points at XIP or PSRAM, or that chains, directly or
// through others, to an enabled one that does. A handoff that can create a
// hazard runs from a relevant channel to a relevant channel, and during the
// second pass it clears a busy bit the first pass saw, so an agreeing pair
// saw every relevant busy channel at both reads and the chain rule covers
// what they can start. Display and radio channels that only move SRAM to a
// peripheral are not relevant: they restart all the time and would
// otherwise keep any two passes from agreeing.
//
// Gating: with both cores held nothing but a chain can start a channel.
// zf_dma_gate() still clears EN on every enabled, idle channel that points
// at XIP or PSRAM, whoever armed it (the vendor rp2.DMA class included), so
// it ignores triggers for the length of the operation, and the rule is
// checked again with those channels counted as enabled. zf_dma_ungate()
// sets EN back. A trigger can be lost only if a busy channel chains to a
// gated one, and the quiet check before gating refuses exactly that.
//
// The includer defines four register accessors before including this
// header; on the badge they touch dma_hw, on the host the simulation:
//   ZF_DMA_CTRL(ch)          read CTRL without triggering
//   ZF_DMA_SET_CTRL(ch, v)   write CTRL without triggering
//   ZF_DMA_READ_ADDR(ch), ZF_DMA_WRITE_ADDR(ch)
// Every function is always inlined: the masked section calls them, and an
// out-of-line copy could land in flash.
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
// Passes zf_dma_quiet() takes before it gives up and reports activity.
#define ZF_DMA_PASSES 8u

typedef struct {
    uint32_t ctrl;
    uint32_t read_addr;
    uint32_t write_addr;
} zf_dma_channel_t;

#define ZF_ALWAYS_INLINE static inline __attribute__((always_inline))

ZF_ALWAYS_INLINE bool zf_in_xip_space(uint32_t addr) {
    return addr >= ZF_XIP_SPACE_START && addr < ZF_XIP_SPACE_END;
}

// The hazard rule on one snapshot. Channels in also_enabled count as
// enabled for the chain rule (the ones zf_dma_gate() disabled). Returns a
// bit mask of the hazardous channels among n (n <= 16).
ZF_ALWAYS_INLINE uint32_t zf_dma_xip_hazards(const zf_dma_channel_t *ch, uint32_t n, uint32_t also_enabled) {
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
            if (next != i && next < n && !(active & (1u << next))
                && ((ch[next].ctrl & ZF_DMA_CTRL_EN) || (also_enabled & (1u << next)))) {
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

// Channels that point at XIP or PSRAM, and channels that chain, directly or
// through others, to an enabled (or gated) one of those.
ZF_ALWAYS_INLINE uint32_t zf_dma_relevant(const zf_dma_channel_t *ch, uint32_t n, uint32_t also_enabled) {
    uint32_t rel = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (zf_in_xip_space(ch[i].read_addr) || zf_in_xip_space(ch[i].write_addr)) {
            rel |= 1u << i;
        }
    }
    for (uint32_t grew = 1; grew;) {
        grew = 0;
        for (uint32_t i = 0; i < n; i++) {
            uint32_t next = (ch[i].ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
            if (!(rel & (1u << i)) && next != i && next < n && (rel & (1u << next))
                && ((ch[next].ctrl & ZF_DMA_CTRL_EN) || (also_enabled & (1u << next)))) {
                rel |= 1u << i;
                grew = 1;
            }
        }
    }
    return rel;
}

#ifdef ZF_DMA_CTRL

ZF_ALWAYS_INLINE uint32_t zf_dma_snapshot(zf_dma_channel_t *ch) {
    uint32_t busy = 0;
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ch[i].ctrl = ZF_DMA_CTRL(i);
        ch[i].read_addr = ZF_DMA_READ_ADDR(i);
        ch[i].write_addr = ZF_DMA_WRITE_ADDR(i);
        if (ch[i].ctrl & ZF_DMA_CTRL_BUSY) {
            busy |= 1u << i;
        }
    }
    return busy;
}

// True when two consecutive passes agree on the busy bits of the relevant
// channels (of either pass) and the second shows no hazard. False on a
// hazard, or if no pair agreed in ZF_DMA_PASSES passes. ch is scratch for
// one snapshot.
ZF_ALWAYS_INLINE bool zf_dma_quiet(zf_dma_channel_t *ch, uint32_t also_enabled) {
    uint32_t prev = zf_dma_snapshot(ch);
    uint32_t prev_rel = zf_dma_relevant(ch, ZF_DMA_CHANNELS, also_enabled);
    for (uint32_t pass = 1; pass < ZF_DMA_PASSES; pass++) {
        uint32_t busy = zf_dma_snapshot(ch);
        uint32_t rel = zf_dma_relevant(ch, ZF_DMA_CHANNELS, also_enabled) | prev_rel;
        if ((busy & rel) == (prev & rel)) {
            return zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, also_enabled) == 0;
        }
        prev = busy;
        prev_rel = rel;
    }
    return false;
}

// Disables every enabled, idle channel pointing at XIP or PSRAM and returns
// their mask. Call with both cores held.
ZF_ALWAYS_INLINE uint32_t zf_dma_gate(void) {
    uint32_t gated = 0;
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        uint32_t c = ZF_DMA_CTRL(i);
        if ((c & ZF_DMA_CTRL_EN) && !(c & ZF_DMA_CTRL_BUSY)
            && (zf_in_xip_space(ZF_DMA_READ_ADDR(i)) || zf_in_xip_space(ZF_DMA_WRITE_ADDR(i)))) {
            ZF_DMA_SET_CTRL(i, c & ~ZF_DMA_CTRL_EN);
            gated |= 1u << i;
        }
    }
    return gated;
}

ZF_ALWAYS_INLINE void zf_dma_ungate(uint32_t gated) {
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        if (gated & (1u << i)) {
            ZF_DMA_SET_CTRL(i, ZF_DMA_CTRL(i) | ZF_DMA_CTRL_EN);
        }
    }
}

// The masked section's check: quiet, gate, quiet again with the gated
// channels counted as enabled. On success *gated holds what to ungate after
// the operation; on failure nothing is left gated.
ZF_ALWAYS_INLINE bool zf_dma_quiesce(uint32_t *gated) {
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    *gated = 0;
    if (!zf_dma_quiet(ch, 0)) {
        return false;
    }
    uint32_t g = zf_dma_gate();
    if (!zf_dma_quiet(ch, g)) {
        zf_dma_ungate(g);
        return false;
    }
    *gated = g;
    return true;
}

#endif
