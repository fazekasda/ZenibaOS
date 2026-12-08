// SPDX-License-Identifier: Apache-2.0
//
// Host simulation of the RP2350 pieces the flash service touches (task S02):
// 16 MiB of NOR flash, the QMI registers, 16 DMA channels, two cores with
// interrupt masks, the SDK lockout handshake and the P04 collector's park
// protocol. Each simulated core is a pthread bound with sim_bind_core().
// Interrupts are taken at sim_poll(), which every loop that runs in thread
// mode with interrupts enabled calls, as the hardware would at any
// instruction.
//
// The simulation counts what would fault or misbehave on the badge:
//   psram_faults   a core or a DMA channel touched XIP/PSRAM while the flash
//                  was out of XIP mode
//   stack_faults   the writing core used a PSRAM stack during an operation
//   order_faults   an operation ran without both cores held, with a hazard
//                  DMA channel active, or with interrupts enabled
//   timing_faults  PSRAM or flash accessed with QMI timing different from
//                  the configured one
#pragma once

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

#include "zeniba_flash_dma.h"  // after the accessor macros in host_sim.c

#define SIM_M0_TIMING 0x40000202u      // configured flash timing
#define SIM_M0_RESET 0x40000004u       // what the ROM leaves behind
#define SIM_M1_TIMING 0x60007203u      // configured PSRAM window
#define SIM_M1_RESET 0x40000004u

typedef struct {
    uint32_t erase_us;            // duration of one sector erase
    uint32_t program_us;          // duration of one page program
    bool clobber_m1;              // the SDK leaves the PSRAM window at reset values
    int32_t stuck_offset;         // flash byte whose bit 0 never programs to 0, or -1
    uint32_t refuse_lockouts;     // the next n lockout requests time out on the peer side
    uint32_t allow_lockouts;      // before refusing, let this many lockouts through
    uint32_t refuse_every;        // refuse every n-th lockout at once (0: never), as a peer
                                  // that stayed masked past the park timeout would
} sim_config_t;

typedef struct {
    _Atomic uint32_t psram_faults;
    _Atomic uint32_t stack_faults;
    _Atomic uint32_t order_faults;
    _Atomic uint32_t timing_faults;
    _Atomic uint32_t ops;
    _Atomic uint32_t lockouts_answered;
    _Atomic uint32_t gc_collections;
    _Atomic uint32_t gc_timeouts;
    _Atomic uint32_t gc_parked_writer;   // collections that parked a core waiting inside the service
    _Atomic uint32_t display_max_gap_us; // longest pause of the display DMA refill
    _Atomic uint32_t radio_max_gap_us;   // longest gap between radio service calls on core 0
    _Atomic uint32_t radio_bytes;
    _Atomic uint32_t display_chunks;
} sim_counters_t;

extern sim_config_t sim_cfg;
extern sim_counters_t sim_count;
extern uint8_t *sim_flash;

void sim_reset(void);
void sim_bind_core(int core);
int sim_core(void);
void sim_set_running(int core, bool running);
void sim_set_stack_in_psram(int core, bool psram);

// Test controls for the calling core.
void sim_set_masked(bool masked);
void sim_set_handler(bool in_handler);
// Interrupt point: answers a lockout or a collection's park request.
void sim_poll(void);
// One access to the PSRAM heap (or a flash-resident instruction fetch).
void sim_psram_touch(void);

// P04 collection from the calling core's thread: GC mutex, mask, park the
// peer, collect (PSRAM accesses), release, unmask. Returns false on a park
// timeout, in which case nothing is collected.
bool sim_gc_collect(uint32_t park_timeout_us, uint32_t touches);
// True while the core is inside zf_port_lock() .. zf_port_unlock().
bool sim_in_service(int core);
// True when an interrupt would run on the core now: running, unmasked, not
// in a handler, not locked out or parked. Display and radio interrupts are
// simulated on core 0 with this.
bool sim_core_takes_irq(int core);

// DMA. Channels finish dur_us after their trigger and then start the
// channel they chain to, if it is enabled.
void sim_dma_config(uint32_t ch, uint32_t read_addr, uint32_t write_addr, uint32_t dur_us,
    int chain_to, bool enabled);
void sim_dma_trigger(uint32_t ch);
bool sim_dma_busy(uint32_t ch);
void sim_dma_abort_all(void);
// Advances channels and checks for hazards. Called by the DMA engine thread.
void sim_dma_update(void);
// The statistics lock: how often it was taken, how many spins a core made
// waiting for it, and a one-shot hook that the next taker runs while it
// holds the lock.
extern _Atomic uint32_t sim_stats_lock_taken;
extern _Atomic uint32_t sim_stats_lock_waits;
void sim_stats_hook(void (*fn)(void));
// The DMA ownership guard (ACCESSCTRL_DMA.DMA clear); on after sim_reset().
bool sim_dma_guarded(void);
void sim_dma_set_guarded(bool guarded);
// One-shot: the next masked DMA check reports a hazard.
void sim_inject_masked_dma_hazard(void);
// One-shot: right after the next read of channel watch's CTRL register,
// channel from finishes and starts its chain target: the handoff a pass
// over the channels can miss.
void sim_dma_handoff(int watch, int from);
// Channels in mask flip their busy bit on every read of their CTRL, like a
// display or radio channel that restarts all the time.
void sim_dma_churn(uint32_t mask);
// A hardware trigger (chain, DREQ): ignored by a disabled channel.
void sim_dma_hw_trigger(uint32_t ch);
uint32_t sim_dma_ctrl(uint32_t ch);
// How many times the channel has started (CPU trigger or chain).
uint32_t sim_dma_starts(uint32_t ch);
// Adds CTRL bits (DATA_SIZE, INCR_*, RING_*) and sets TRANS_COUNT and the
// DBG_TCR reload count, for the span cases.
void sim_dma_shape(uint32_t ch, uint32_t ctrl_bits, uint32_t trans_count, uint32_t reload);
// Sets CTRL bits directly, e.g. the latched READ_ERROR/WRITE_ERROR bits.
void sim_dma_set_bits(uint32_t ch, uint32_t bits);

uint32_t sim_now_us(void);
void sim_sleep_us(uint32_t us);
