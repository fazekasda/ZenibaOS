// SPDX-License-Identifier: Apache-2.0
//
// The flash service's DMA admission rule (task S02), shared by the RP2350
// port and the host simulation so the tests exercise the code the badge
// runs.
//
// The service admits a flash operation only while no DMA channel can touch
// XIP or PSRAM, or the registers that control the flash, for the length of
// the operation. It reads every channel once and writes nothing: no channel
// is disabled, aborted or reconfigured, so no trigger is lost and no latched
// error bit is cleared. If the rule does not hold, the operation is refused
// before anything changes, and the caller may retry.
//
// The rule rests on which register fields can change while both cores are
// held (the other core parked, this one masked, neither writing DMA
// registers):
//
//   * CTRL.EN, CTRL.CHAIN_TO and the address of an idle channel change only
//     by a write to the DMA register block. A busy channel's addresses
//     advance within the region they point into.
//   * An idle channel starts only by a trigger: a CPU write (excluded), a
//     chain from another enabled channel finishing, or a DMA write to the
//     DMA block.
//
// So, reading each channel once, in any order, the operation is safe if
// every enabled channel c satisfies:
//
//   R1  c does not write the DMA, XIP control, QMI or QSPI pad/IO register
//       blocks (it could reprogram or trigger a channel, or the flash
//       interface, behind the check).
//   R2  if c reads or writes XIP, PSRAM or the XIP auxiliary FIFOs, then c
//       is idle when read, and no other enabled channel chains to c.
//
// R1 and R2 refer only to fields that cannot change behind the check, apart
// from BUSY. A channel R2 accepts was idle when read, and with nothing able
// to trigger it, it stays idle. A channel read busy is refused, even if it
// finished a moment later. A disabled channel transfers nothing and cannot
// be enabled behind the check (R1). Chain cycles, handoffs between register
// reads and the order of the reads therefore do not matter.
//
// What it costs: a channel left pointing at flash or PSRAM after a finished
// transfer (a display init command from .rodata, an SPI write from a PSRAM
// buffer, a guest's rp2.DMA object) is fine while idle and not chained to.
// A chained pair that streams from PSRAM (machine.I2S) refuses every flash
// operation for as long as it runs.
//
// The includer defines three register accessors before including this
// header; on the badge they read dma_hw, on the host the simulation:
//   ZF_DMA_CTRL(ch)  ZF_DMA_READ_ADDR(ch)  ZF_DMA_WRITE_ADDR(ch)
// Every function is always inlined: the masked section calls them, and an
// out-of-line copy could land in flash.
#pragma once

#include <stdbool.h>
#include <stdint.h>

// RP2350 CH_CTRL_TRIG fields.
#define ZF_DMA_CTRL_BUSY (1u << 26)
#define ZF_DMA_CTRL_CHAIN_LSB 13u
#define ZF_DMA_CTRL_CHAIN_MASK (0xfu << ZF_DMA_CTRL_CHAIN_LSB)
#define ZF_DMA_CTRL_EN (1u << 0)
#define ZF_DMA_CHANNELS 16u

// RP2350 address map (hardware/regs/addressmap.h; zeniba_flash_rp2.c checks
// the values).
#define ZF_XIP_SPACE_START 0x10000000u   // XIP windows, PSRAM, maintenance, cache-as-SRAM
#define ZF_XIP_SPACE_END 0x20000000u
#define ZF_IO_QSPI_BASE 0x40030000u
#define ZF_PADS_QSPI_BASE 0x40040000u
#define ZF_XIP_CTRL_BASE 0x400c8000u
#define ZF_XIP_QMI_BASE 0x400d0000u
#define ZF_APB_BLOCK 0x8000u             // APB blocks are at least 32 KiB apart
#define ZF_DMA_BASE 0x50000000u
#define ZF_DMA_END 0x50100000u           // USBCTRL_BASE
#define ZF_XIP_AUX_BASE 0x50500000u      // XIP stream FIFOs: reading them streams flash
#define ZF_XIP_AUX_END 0x50600000u

typedef enum {
    ZF_DMA_SAFE = 0,
    ZF_DMA_BUSY = 1,       // R2: an enabled channel on XIP/PSRAM is running
    ZF_DMA_CHAINED = 2,    // R2: an enabled channel chains to one on XIP/PSRAM
    ZF_DMA_REPROGRAM = 3,  // R1: an enabled channel writes DMA or flash-interface registers
} zf_dma_verdict_t;

typedef struct {
    uint32_t ctrl;
    uint32_t read_addr;
    uint32_t write_addr;
} zf_dma_channel_t;

#define ZF_ALWAYS_INLINE static inline __attribute__((always_inline))

ZF_ALWAYS_INLINE bool zf_dma_flash_addr(uint32_t a) {
    return (a >= ZF_XIP_SPACE_START && a < ZF_XIP_SPACE_END) || (a >= ZF_XIP_AUX_BASE && a < ZF_XIP_AUX_END);
}

ZF_ALWAYS_INLINE bool zf_dma_control_addr(uint32_t a) {
    return (a >= ZF_DMA_BASE && a < ZF_DMA_END)
           || (a >= ZF_IO_QSPI_BASE && a < ZF_IO_QSPI_BASE + ZF_APB_BLOCK)
           || (a >= ZF_PADS_QSPI_BASE && a < ZF_PADS_QSPI_BASE + ZF_APB_BLOCK)
           || (a >= ZF_XIP_CTRL_BASE && a < ZF_XIP_CTRL_BASE + ZF_APB_BLOCK)
           || (a >= ZF_XIP_QMI_BASE && a < ZF_XIP_QMI_BASE + ZF_APB_BLOCK);
}

// The rule on one set of register values, n <= 16. *offender, if not NULL,
// receives the mask of channels that broke the reported rule.
ZF_ALWAYS_INLINE zf_dma_verdict_t zf_dma_verdict(const zf_dma_channel_t *ch, uint32_t n, uint32_t *offender) {
    uint32_t reprogram = 0, busy = 0, chained = 0, flash = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (!(ch[i].ctrl & ZF_DMA_CTRL_EN)) {
            continue;
        }
        if (zf_dma_control_addr(ch[i].write_addr)) {
            reprogram |= 1u << i;
        }
        if (zf_dma_flash_addr(ch[i].read_addr) || zf_dma_flash_addr(ch[i].write_addr)) {
            flash |= 1u << i;
            if (ch[i].ctrl & ZF_DMA_CTRL_BUSY) {
                busy |= 1u << i;
            }
        }
    }
    for (uint32_t i = 0; i < n; i++) {
        uint32_t next = (ch[i].ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
        if ((ch[i].ctrl & ZF_DMA_CTRL_EN) && next != i && next < n && (flash & (1u << next))) {
            chained |= 1u << next;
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

// One read of every channel's CTRL and addresses, then the rule.
ZF_ALWAYS_INLINE zf_dma_verdict_t zf_dma_check(uint32_t *offender) {
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ch[i].ctrl = ZF_DMA_CTRL(i);
        ch[i].read_addr = ZF_DMA_READ_ADDR(i);
        ch[i].write_addr = ZF_DMA_WRITE_ADDR(i);
    }
    return zf_dma_verdict(ch, ZF_DMA_CHANNELS, offender);
}

#endif
