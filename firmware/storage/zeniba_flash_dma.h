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
// Ownership: only the CPU writes the DMA registers. A channel that writes
// the DMA block (a control-block chain) could start or rewrite any channel
// between two of the service's register reads, and then look idle and
// unchained by the time it is read itself: no reading of the registers
// can rule that out. So the RP2350 port denies the DMA master access to
// the DMA register block (ACCESSCTRL_DMA.DMA = 0) from a constructor that
// runs before main(), and zf_dma_check() reads that bit back first and
// refuses with ZF_DMA_UNGUARDED unless it is clear. ACCESSCTRL resets with
// LOCK.DMA set, so the DMA cannot write ACCESSCTRL to undo it. A DMA write
// to the DMA block then raises a bus error and halts that channel instead
// of taking effect. Control-block DMA is unsupported on this image.
//
// With that, and both cores held (the other core parked, this one
// masked), only a channel's own transfers and chains change channels.
// From the RP2350 DMA chapter:
//
//   * CTRL, the reload count (DBG_TCR) and an idle channel's addresses and
//     count change only by a write to the DMA register block, which only
//     the CPU can make, and both cores are held;
//   * an enabled idle channel starts only on a trigger: a CPU write
//     (excluded), or a chain from an enabled channel that completes. A
//     trigger reloads TRANS_COUNT and its MODE
//     from DBG_TCR; it does not reload the addresses, so every run starts
//     where the previous one stopped. A disabled channel ignores triggers
//     and a busy disabled channel is paused;
//   * each transfer moves an address by the transfer size (INCR), down by
//     it (INCR and REV), up by twice it (REV without INCR) or not at all.
//     With RING_SIZE n only the low n bits of the address RING_SEL picks
//     change. READ_ADDR moves as reads complete, WRITE_ADDR and the count
//     as writes complete, so reads may run ahead of the count;
//   * MODE TRIGGER_SELF restarts the channel when it completes, ENDLESS
//     never decrements the count, other values are reserved.
//
// So the service bounds every transfer a channel can still make, across
// all the runs chaining can give it, not just the current one:
//
//   * starts: each enabled channel j chaining to i completes at most
//     1 + starts(j) more times; a channel on a cycle of enabled channels,
//     a self-triggering one and everything downstream of either is
//     unbounded;
//   * transfers: TRANS_COUNT (at least one if busy) plus a reload count per
//     start; unbounded with TRIGGER_SELF or ENDLESS in either register;
//   * span: from the address read, the step and the transfers; a ring
//     confines it to its window, an unbounded or wrapping one covers all.
//
// The registers are read one at a time while DMA runs. CTRL is read before
// TRANS_COUNT and TRANS_COUNT before the addresses (zf_dma_check), so the
// count and the starts cover everything the channel does from the moment
// each address was read: transfers made between the reads, and reads
// ahead of the count, only shorten what is left. A channel idle when its
// CTRL was read and with no enabled channel chaining to it cannot run.
//
// The operation is refused if the guard is not in place (UNGUARDED), or
// if, for any channel that can still transfer:
//
//   REPROGRAM  its write span touches the DMA register block (under the
//              guard such a write only faults; refused anyway, so the rule
//              does not depend on what a faulting channel does);
//   CHAINED    it was idle and its read or write span touches a protected
//              region;
//   BUSY       it was busy and its span touches one.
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
//   ZF_DMA_GUARDED()  true when the DMA master cannot access the DMA block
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

// ACCESSCTRL (hardware/regs/accessctrl.h, platform_defs.h): the DMA
// register, its DMA-master bit, and the write password.
#define ZF_ACCESSCTRL_BASE 0x40060000u
#define ZF_ACCESSCTRL_DMA_OFFSET 0x44u
#define ZF_ACCESSCTRL_DMA_DMA_BIT 0x40u
#define ZF_ACCESSCTRL_PASSWORD 0xacce0000u

typedef enum {
    ZF_DMA_SAFE = 0,
    ZF_DMA_BUSY = 1,       // a busy channel's span touches a protected region
    ZF_DMA_CHAINED = 2,    // a chained-to channel's span touches one
    ZF_DMA_REPROGRAM = 3,  // a channel that may run writes the DMA block
    ZF_DMA_UNGUARDED = 4,  // the DMA master may access the DMA block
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

// Address step per transfer of one side of a channel (RP2350 CH_CTRL_TRIG
// INCR_x and INCR_x_REV): none, up, down, or up by twice the transfer
// size (INCR clear, REV set).
typedef enum {
    ZF_STEP_FIXED = 0,
    ZF_STEP_UP = 1,
    ZF_STEP_DOWN = 2,
    ZF_STEP_DOUBLE = 3,
} zf_dma_step_t;

ZF_ALWAYS_INLINE zf_dma_step_t zf_dma_step(bool incr, bool rev) {
    if (incr) {
        return rev ? ZF_STEP_DOWN : ZF_STEP_UP;
    }
    return rev ? ZF_STEP_DOUBLE : ZF_STEP_FIXED;
}

// Beats beyond this are treated as unbounded: 2^32 transfers of even one
// byte cover the whole address space.
#define ZF_DMA_BEATS_CAP (1ull << 32)

// The bytes one side of a channel can touch in its next `beats` transfers,
// starting at addr, which is the address of the next transfer. beats == 0
// touches nothing (*none is set); beats >= ZF_DMA_BEATS_CAP is unbounded.
ZF_ALWAYS_INLINE zf_span_t zf_dma_span(uint32_t addr, zf_dma_step_t step, uint32_t ring_bits, uint32_t size,
    uint64_t beats, bool *none) {
    zf_span_t all = { 0u, 0xffffffffu };
    *none = false;
    if (beats == 0) {
        *none = true;
        return all;
    }
    if (step == ZF_STEP_FIXED || beats == 1) {
        // One address: one transfer's bytes, unless that wraps.
        if (addr > 0xffffffffu - (size - 1u)) {
            return all;
        }
        return (zf_span_t){ addr, addr + size - 1u };
    }
    if (ring_bits != 0) {
        // Only the low ring_bits of the address change, whatever the step
        // and the count.
        uint32_t window = 1u << ring_bits;
        uint32_t lo = addr & ~(window - 1u);
        if ((uint64_t)lo + window + size - 2u > 0xffffffffu) {
            return all;
        }
        return (zf_span_t){ lo, lo + window + size - 2u };
    }
    if (beats >= ZF_DMA_BEATS_CAP) {
        return all;
    }
    // 32 x 32 -> 64-bit products only: the compiler emits UMULL for these
    // instead of a library call, which could land in flash.
    uint32_t stride = step == ZF_STEP_DOUBLE ? 2u * size : size;
    uint64_t reach = (uint64_t)(uint32_t)(beats - 1u) * stride;  // < 2^35
    if (step == ZF_STEP_DOWN) {
        if (reach > addr || (uint64_t)addr + size - 1u > 0xffffffffu) {
            return all;
        }
        return (zf_span_t){ (uint32_t)(addr - reach), addr + size - 1u };
    }
    if ((uint64_t)addr + reach + size - 1u > 0xffffffffu) {
        return all;
    }
    return (zf_span_t){ addr, (uint32_t)(addr + reach + size - 1u) };
}

ZF_ALWAYS_INLINE uint32_t zf_dma_chain_target(const zf_dma_channel_t *c, uint32_t i, uint32_t n) {
    uint32_t next = (c->ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
    // A disabled channel never completes, so it never chains; CHAIN_TO equal
    // to the channel itself means no chaining.
    if (!(c->ctrl & ZF_DMA_CTRL_EN) || next == i || next >= n) {
        return n;
    }
    return next;
}

ZF_ALWAYS_INLINE bool zf_dma_self_triggers(const zf_dma_channel_t *c) {
    // MODE TRIGGER_SELF restarts the channel on completion; ENDLESS never
    // decrements the count; the other values are reserved. Either register
    // may hold the mode the channel runs in next.
    return (c->ctrl & ZF_DMA_CTRL_EN)
           && ((c->trans_count >> ZF_DMA_MODE_LSB) != ZF_DMA_MODE_NORMAL
               || (c->reload >> ZF_DMA_MODE_LSB) != ZF_DMA_MODE_NORMAL);
}

// An upper bound on the number of triggers each channel can still receive
// from chaining, ZF_DMA_BEATS_CAP for unbounded. Each enabled channel j that
// chains to i can complete at most 1 + starts[j] more times: once for a run
// it may be in now (or may have been in while the registers were read), and
// once per trigger it receives. A channel on a cycle of enabled channels,
// one that triggers itself, and everything downstream of either, is
// unbounded.
ZF_ALWAYS_INLINE void zf_dma_starts(const zf_dma_channel_t *ch, uint32_t n, uint64_t *starts) {
    uint32_t next[ZF_DMA_CHANNELS];
    bool unbounded[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < n; i++) {
        next[i] = zf_dma_chain_target(&ch[i], i, n);
        unbounded[i] = false;
        starts[i] = 0;
    }
    for (uint32_t i = 0; i < n; i++) {
        bool source = zf_dma_self_triggers(&ch[i]);
        // On a cycle: following the chain from i comes back to i.
        uint32_t x = next[i];
        for (uint32_t k = 0; k < n && x < n && !source; k++) {
            source = x == i;
            x = next[x];
        }
        if (!source) {
            continue;
        }
        x = next[i];
        for (uint32_t k = 0; k < n && x < n; k++) {
            unbounded[x] = true;
            x = next[x];
        }
    }
    // The rest of the chain graph has no cycles, so at most n rounds settle
    // it; with no chains the first round changes nothing.
    bool changed = true;
    for (uint32_t round = 0; round <= n && changed; round++) {
        changed = false;
        for (uint32_t i = 0; i < n; i++) {
            uint64_t s = 0;
            for (uint32_t j = 0; j < n; j++) {
                if (next[j] == i) {
                    s += 1u + starts[j];
                }
            }
            if (unbounded[i] || s >= ZF_DMA_BEATS_CAP) {
                s = ZF_DMA_BEATS_CAP;
            }
            changed = changed || s != starts[i];
            starts[i] = s;
        }
    }
}

// The rule on one set of register values, n <= 16, each channel's read in
// the order zf_dma_check() uses: CTRL, then TRANS_COUNT, then the addresses.
// *offender, if not NULL, receives the mask of channels that broke the
// reported rule.
ZF_ALWAYS_INLINE zf_dma_verdict_t zf_dma_verdict(const zf_dma_channel_t *ch, uint32_t n, uint32_t *offender) {
    uint64_t starts[ZF_DMA_CHANNELS];
    zf_dma_starts(ch, n, starts);
    uint32_t reprogram = 0, chained = 0, busy = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t c = ch[i].ctrl;
        if (!(c & ZF_DMA_CTRL_EN)) {
            continue;  // paused or idle, and blind to triggers
        }
        bool running = (c & ZF_DMA_CTRL_BUSY) != 0;
        if (!running && starts[i] == 0) {
            continue;  // idle when CTRL was read, and nothing can start it
        }
        // Transfers it can still make: what is left of the run seen when
        // TRANS_COUNT was read (at least the one in flight if it was busy),
        // plus a full reload per trigger. A count of 0 is taken as 1.
        uint64_t count = ch[i].trans_count & ZF_DMA_COUNT_MASK;
        uint64_t reload = ch[i].reload & ZF_DMA_COUNT_MASK;
        if (running && count == 0) {
            count = 1;
        }
        uint64_t beats;
        if (starts[i] >= ZF_DMA_BEATS_CAP || zf_dma_self_triggers(&ch[i])) {
            beats = ZF_DMA_BEATS_CAP;
        } else {
            // starts < 2^32 here and reload < 2^28: a 32 x 32 -> 64 product.
            beats = count + (uint64_t)(uint32_t)starts[i] * (uint32_t)(reload != 0 ? reload : 1u);
        }
        uint32_t size = 1u << ((c & ZF_DMA_CTRL_DATA_SIZE_MASK) >> ZF_DMA_CTRL_DATA_SIZE_LSB);
        uint32_t ring = (c & ZF_DMA_CTRL_RING_SIZE_MASK) >> ZF_DMA_CTRL_RING_SIZE_LSB;
        bool ring_write = (c & ZF_DMA_CTRL_RING_SEL) != 0;
        bool none;
        zf_span_t rd = zf_dma_span(ch[i].read_addr,
            zf_dma_step(c & ZF_DMA_CTRL_INCR_READ, c & ZF_DMA_CTRL_INCR_READ_REV), ring_write ? 0 : ring, size,
            beats, &none);
        if (none) {
            continue;
        }
        zf_span_t wr = zf_dma_span(ch[i].write_addr,
            zf_dma_step(c & ZF_DMA_CTRL_INCR_WRITE, c & ZF_DMA_CTRL_INCR_WRITE_REV), ring_write ? ring : 0, size,
            beats, &none);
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

// One read of every channel's registers, then the rule. The order inside a
// channel matters: CTRL first, so a channel seen idle can only have started
// since by a chain the rule counts; TRANS_COUNT before the addresses, so the
// count covers every transfer left from the addresses read afterwards (a
// count read after the address could miss the transfers made in between).
ZF_ALWAYS_INLINE zf_dma_verdict_t zf_dma_check(uint32_t *offender) {
    // The guard first: without it, a channel could rewrite others between
    // the reads below.
    if (!ZF_DMA_GUARDED()) {
        *offender = 0;
        return ZF_DMA_UNGUARDED;
    }
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ch[i].ctrl = ZF_DMA_CTRL(i);
        ch[i].trans_count = ZF_DMA_TRANS_COUNT(i);
        ch[i].read_addr = ZF_DMA_READ_ADDR(i);
        ch[i].write_addr = ZF_DMA_WRITE_ADDR(i);
        ch[i].reload = ZF_DMA_TCR_RELOAD(i);
    }
    return zf_dma_verdict(ch, ZF_DMA_CHANNELS, offender);
}

#endif
