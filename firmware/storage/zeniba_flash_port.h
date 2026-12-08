// SPDX-License-Identifier: Apache-2.0
//
// What the flash service (zeniba_flash.c) needs from the hardware.
// zeniba_flash_rp2.c implements it for RP2350 with the Pico SDK;
// tests/host_sim.c implements it for host tests with simulated flash, QMI,
// DMA and a second core.
//
// The functions marked RAM run while the other core is parked and this core
// has its interrupts masked, with XIP and PSRAM unavailable for part of that
// time. On the device they and everything they call must be in SRAM or ROM;
// the S02 image audit checks the linked call graph.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifndef ZF_RAMFUNC
#define ZF_RAMFUNC(name) name
#endif

// Snapshot of the QSPI memory interface: the flash (M0) read timing and the
// PSRAM (M1) window. The ROM flash routines reset M0 to slow defaults and the
// SDK reinitialises M1 through its CS1 callback; the service puts back exactly
// what was there before.
typedef struct {
    uint32_t m0_timing;
    uint32_t m1_timing;
    uint32_t m1_rfmt;
    uint32_t m1_rcmd;
    uint32_t m1_wfmt;
    uint32_t m1_wcmd;
} zf_qmi_t;

// Monotonic microseconds, wrapping at 2^32.
uint32_t zf_now_us(void);

// True when the caller runs in thread mode with interrupts enabled.
bool zf_port_thread_context(void);

// The service lock, shared by both cores. Waits with interrupts enabled, so a
// waiting core can still be parked by a collection. Returns false on timeout
// or when the calling core already holds it.
bool zf_port_lock(uint32_t timeout_us);
void zf_port_unlock(void);

// The statistics lock: masks this core's interrupts and spins on a flag
// shared by both cores; returns the previous interrupt state for unlock.
// Held only for a few stores or a copy of zf_stats_t, never across anything
// that waits, and never inside the masked section. Callable from handler
// context. With interrupts masked while it is held, the holder can be
// neither interrupted on its own core nor parked by the other (parking is
// an interrupt), so a core spinning for it waits at most one update group.
uint32_t zf_port_stats_lock(void);
void zf_port_stats_unlock(uint32_t state);

// True when the DMA master cannot access the DMA register block (the
// ownership guard zeniba_flash_dma.h describes). Read for the statistics.
bool zf_port_dma_guarded(void);

// The DMA admission rule (zeniba_flash_dma.h): reads the guard, then every
// channel once,
// writes nothing, returns a zf_dma_verdict_t and the offending channels.
// Called with interrupts enabled to wait, and again with both cores held,
// where only ZF_DMA_SAFE admits the operation. RAM.
int zf_port_dma_check(uint32_t *offender);

// Parks the other core in RAM code with its interrupts masked. Returns 1 when
// parked, 0 when there is no running core to park, -1 on timeout (nothing
// held). Interrupts on this core stay enabled while it waits.
int zf_port_park_peer(uint32_t timeout_us);
void zf_port_release_peer(void);

// Calls fn on the service's SRAM stack and returns on the caller's stack.
// Called with interrupts masked. The core 1 worker's own stack is in the
// PSRAM heap, which is unreachable while the flash is out of XIP mode.
void zf_port_run_on_sram_stack(void (*fn)(void));
// Deepest use of that stack so far, in bytes.
uint32_t zf_port_stack_peak(void);

// Interrupt mask of this core. RAM.
uint32_t zf_port_mask(void);
void zf_port_unmask(uint32_t state);

// QMI registers. Restore returns true if the PSRAM window had to be
// rewritten because the SDK left it different. RAM.
void zf_port_qmi_save(zf_qmi_t *out);
bool zf_port_qmi_restore(const zf_qmi_t *saved);

// The SDK erase and program, with XIP off while they run. RAM.
void zf_port_hw_erase(uint32_t flash_offset, uint32_t len);
void zf_port_hw_program(uint32_t flash_offset, const uint8_t *src, uint32_t len);

// Cached read address of a flash offset.
const uint8_t *zf_port_flash_ptr(uint32_t flash_offset);
