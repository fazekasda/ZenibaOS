// SPDX-License-Identifier: Apache-2.0
//
// The flash service's DMA admission rule (task S02), shared by the RP2350
// port and the host simulation so the tests exercise the code the badge
// runs. tests/host_dma_regs.c checks every constant below against the
// pinned Pico SDK register headers.
//
// The service admits a flash operation only if no DMA channel can touch
// the flash, the PSRAM or the flash interface for the length of the
// operation. It reads every channel once and writes nothing: no channel is
// disabled, aborted or reconfigured, so no trigger is lost and no latched
// error bit is cleared. If the rule does not hold, the operation is refused
// before anything changes, and the caller may retry.
//
// While both cores are held (the other core parked, this one masked) only
// DMA itself can change a channel:
//
//   * CTRL, the addresses and the transfer counts of an idle channel change
//     only by a write to the DMA register block;
//   * an idle channel starts only on a trigger: a CPU write (excluded), a
//     chain from an enabled channel, or a DMA write to the DMA block;
//   * a running channel moves its addresses within the span its CTRL and
//     transfer count allow.
//
// A channel MAY RUN if it is enabled and busy, or if another enabled channel
// chains to it. For each channel that may run, the service computes the
// whole read span and write span it can still cover:
//
//   * DATA_SIZE gives the transfer size; INCR_READ/INCR_WRITE whether the
//     address moves, and INCR_*_REV in which direction;
//   * the count is TRANS_COUNT for a busy channel and the larger of
//     TRANS_COUNT and the reload count DBG_TCR for one that may be chained
//     into; MODE TRIGGER_SELF or ENDLESS makes it unbounded;
//   * RING_SIZE confines the address it applies to (RING_SEL) to its
//     aligned window, however long the count;
//   * an unbounded moving address, or a span that wraps around 2^32, covers
//     everything.
//
// The operation is refused if, for any channel that may run:
//
//   REPROGRAM  its write span touches the DMA register block (it could start
//              or reconfigure any channel behind the check);
//   CHAINED    a chained-to channel's read or write span touches a
//              protected region;
//   BUSY       a busy channel's read or write span touches one.
//
// Protected regions are the XIP and PSRAM windows (cached, uncached,
// maintenance and cache-as-SRAM aliases, 0x10000000-0x1fffffff), the XIP
// stream FIFOs (XIP_AUX), the QMI (whose DIRECT_RX FIFO a read consumes),
// XIP control, and the QSPI pad and IO banks. Display and radio transfers
// move SRAM to and from PIO FIFOs and stay admitted. A channel that is
// idle and not chained to cannot move, so where it points does not matter.
//
// The includer defines the register accessors before including this
// header; on the badge they read dma_hw and dma_debug_hw, on the host the
// simulation:
//   ZF_DMA_CTRL(ch)  ZF_DMA_READ_ADDR(ch)  ZF_DMA_WRITE_ADDR(ch)
//   ZF_DMA_TRANS_COUNT(ch)  ZF_DMA_TCR_RELOAD(ch)
// Every function is always inlined: the masked section calls them, and an
// out-of-line copy could land in flash.
#pragma once

#include <stdbool.h>
#include <stdint.h>

// RP2350 CH_CTRL_TRIG fields (hardware/regs/dma.h).
#define ZF_DMA_CTRL_EN (1u << 0)
#define ZF_DMA_CTRL_DATA_SIZE_LSB 2u
#define ZF_DMA_CTRL_DATA_SIZE_MASK (3u << ZF_DMA_CTRL_DATA_SIZE_LSB)
#define ZF_DMA_CTRL_INCR_READ (1u << 4)
#define ZF_DMA_CTRL_INCR_READ_REV (1u << 5)
#define ZF_DMA_CTRL_INCR_WRITE (1u << 6)
#define ZF_DMA_CTRL_INCR_WRITE_REV (1u << 7)
#define ZF_DMA_CTRL_RING_SIZE_LSB 8u
#define ZF_DMA_CTRL_RING_SIZE_MASK (0xfu << ZF_DMA_CTRL_RING_SIZE_LSB)
#define ZF_DMA_CTRL_RING_SEL (1u << 12)
#define ZF_DMA_CTRL_CHAIN_LSB 13u
#define ZF_DMA_CTRL_CHAIN_MASK (0xfu << ZF_DMA_CTRL_CHAIN_LSB)
#define ZF_DMA_CTRL_BUSY (1u << 26)
// CH_TRANS_COUNT fields.
#define ZF_DMA_COUNT_MASK 0x0fffffffu
#define ZF_DMA_MODE_LSB 28u
#define ZF_DMA_MODE_NORMAL 0x0u
#define ZF_DMA_CHANNELS 16u

// RP2350 address map (hardware/regs/addressmap.h).
#define ZF_XIP_SPACE_START 0x10000000u   // XIP_BASE
#define ZF_XIP_SPACE_END 0x20000000u     // SRAM_BASE
#define ZF_IO_QSPI_BASE 0x40030000u
#define ZF_PADS_QSPI_BASE 0x40040000u
#define ZF_XIP_CTRL_BASE 0x400c8000u
#define ZF_XIP_QMI_BASE 0x400d0000u
#define ZF_APB_BLOCK 0x8000u             // each of these blocks is followed by 32 KiB of its own space
#define ZF_DMA_BASE 0x50000000u
#define ZF_DMA_END 0x50100000u           // USBCTRL_BASE
#define ZF_XIP_AUX_BASE 0x50500000u      // XIP stream FIFOs: reading them streams flash
#define ZF_XIP_AUX_END 0x50600000u

typedef enum {
    ZF_DMA_SAFE = 0,
    ZF_DMA_BUSY = 1,       // a busy channel's span touches a protected region
    ZF_DMA_CHAINED = 2,    // a chained-to channel's span touches one
    ZF_DMA_REPROGRAM = 3,  // a channel that may run writes the DMA block
} zf_dma_verdict_t;

typedef struct {
    uint32_t ctrl;
    uint32_t read_addr;
    uint32_t write_addr;
    uint32_t trans_count;
    uint32_t reload;       // DBG_TCR
} zf_dma_channel_t;

#define ZF_ALWAYS_INLINE static inline __attribute__((always_inline))

// [lo, hi] inclusive, so a span may end at 0xffffffff.
typedef struct {
    uint32_t lo;
    uint32_t hi;
} zf_span_t;

ZF_ALWAYS_INLINE bool zf_span_hits(zf_span_t s, uint32_t base, uint32_t end) {
    return s.lo < end && s.hi >= base;
}

ZF_ALWAYS_INLINE bool zf_dma_protected(zf_span_t s) {
    return zf_span_hits(s, ZF_XIP_SPACE_START, ZF_XIP_SPACE_END)
           || zf_span_hits(s, ZF_XIP_AUX_BASE, ZF_XIP_AUX_END)
           || zf_span_hits(s, ZF_IO_QSPI_BASE, ZF_IO_QSPI_BASE + ZF_APB_BLOCK)
           || zf_span_hits(s, ZF_PADS_QSPI_BASE, ZF_PADS_QSPI_BASE + ZF_APB_BLOCK)
           || zf_span_hits(s, ZF_XIP_CTRL_BASE, ZF_XIP_CTRL_BASE + ZF_APB_BLOCK)
           || zf_span_hits(s, ZF_XIP_QMI_BASE, ZF_XIP_QMI_BASE + ZF_APB_BLOCK);
}

// The addresses one side of a channel can still touch.
ZF_ALWAYS_INLINE zf_span_t zf_dma_span(uint32_t addr, bool incr, bool rev, uint32_t ring_bits, uint32_t size,
    uint32_t count, bool unbounded) {
    zf_span_t all = { 0u, 0xffffffffu };
    if (!incr) {
        // A fixed address: one transfer's bytes, unless that wraps.
        if (addr > 0xffffffffu - (size - 1u)) {
            return all;
        }
        return (zf_span_t){ addr, addr + size - 1u };
    }
    if (ring_bits != 0) {
        uint32_t window = 1u << ring_bits;
        uint32_t lo = addr & ~(window - 1u);
        return (zf_span_t){ lo, lo + window - 1u };
    }
    if (unbounded) {
        return all;
    }
    uint64_t bytes = (uint64_t)count * size;
    if (bytes == 0) {
        bytes = size;
    }
    if (!rev) {
        if ((uint64_t)addr + bytes - 1u > 0xffffffffu) {
            return all;
        }
        return (zf_span_t){ addr, (uint32_t)(addr + bytes - 1u) };
    }
    // Counting down: the first transfer is at addr, the last bytes - size
    // below it.
    if ((uint64_t)addr + size - 1u > 0xffffffffu || (uint64_t)addr + size < bytes) {
        return all;
    }
    return (zf_span_t){ (uint32_t)(addr + size - bytes), addr + size - 1u };
}

// The rule on one set of register values, n <= 16. *offender, if not NULL,
// receives the mask of channels that broke the reported rule.
ZF_ALWAYS_INLINE zf_dma_verdict_t zf_dma_verdict(const zf_dma_channel_t *ch, uint32_t n, uint32_t *offender) {
    uint32_t chained_to = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t next = (ch[i].ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
        if ((ch[i].ctrl & ZF_DMA_CTRL_EN) && next != i && next < n) {
            chained_to |= 1u << next;
        }
    }
    uint32_t reprogram = 0, chained = 0, busy = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t c = ch[i].ctrl;
        bool running = (c & ZF_DMA_CTRL_EN) && (c & ZF_DMA_CTRL_BUSY);
        bool may_start = (chained_to & (1u << i)) && (c & ZF_DMA_CTRL_EN);
        if (!running && !may_start) {
            continue;
        }
        uint32_t size = 1u << ((c & ZF_DMA_CTRL_DATA_SIZE_MASK) >> ZF_DMA_CTRL_DATA_SIZE_LSB);
        uint32_t count = ch[i].trans_count & ZF_DMA_COUNT_MASK;
        bool unbounded = (ch[i].trans_count >> ZF_DMA_MODE_LSB) != ZF_DMA_MODE_NORMAL;
        if (may_start) {
            // A chained start reloads the count; take the larger.
            uint32_t reload = ch[i].reload & ZF_DMA_COUNT_MASK;
            count = reload > count ? reload : count;
            unbounded = unbounded || (ch[i].reload >> ZF_DMA_MODE_LSB) != ZF_DMA_MODE_NORMAL;
        }
        uint32_t ring = (c & ZF_DMA_CTRL_RING_SIZE_MASK) >> ZF_DMA_CTRL_RING_SIZE_LSB;
        bool ring_write = (c & ZF_DMA_CTRL_RING_SEL) != 0;
        zf_span_t rd = zf_dma_span(ch[i].read_addr, c & ZF_DMA_CTRL_INCR_READ, c & ZF_DMA_CTRL_INCR_READ_REV,
            ring_write ? 0 : ring, size, count, unbounded);
        zf_span_t wr = zf_dma_span(ch[i].write_addr, c & ZF_DMA_CTRL_INCR_WRITE, c & ZF_DMA_CTRL_INCR_WRITE_REV,
            ring_write ? ring : 0, size, count, unbounded);
        if (zf_span_hits(wr, ZF_DMA_BASE, ZF_DMA_END)) {
            reprogram |= 1u << i;
        }
        if (zf_dma_protected(rd) || zf_dma_protected(wr)) {
            if (running) {
                busy |= 1u << i;
            } else {
                chained |= 1u << i;
            }
        }
    }
    uint32_t sink;
    uint32_t *out = offender != NULL ? offender : &sink;
    if (reprogram) {
        *out = reprogram;
        return ZF_DMA_REPROGRAM;
    }
    if (chained) {
        *out = chained;
        return ZF_DMA_CHAINED;
    }
    if (busy) {
        *out = busy;
        return ZF_DMA_BUSY;
    }
    *out = 0;
    return ZF_DMA_SAFE;
}

#ifdef ZF_DMA_CTRL

// One read of every channel's registers, then the rule.
ZF_ALWAYS_INLINE zf_dma_verdict_t zf_dma_check(uint32_t *offender) {
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ch[i].ctrl = ZF_DMA_CTRL(i);
        ch[i].read_addr = ZF_DMA_READ_ADDR(i);
        ch[i].write_addr = ZF_DMA_WRITE_ADDR(i);
        ch[i].trans_count = ZF_DMA_TRANS_COUNT(i);
        ch[i].reload = ZF_DMA_TCR_RELOAD(i);
    }
    return zf_dma_verdict(ch, ZF_DMA_CHANNELS, offender);
}

#endif
