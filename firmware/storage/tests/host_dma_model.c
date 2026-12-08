// SPDX-License-Identifier: Apache-2.0
//
// A transfer-level model of the RP2350 DMA channels, used to test the flash
// service's admission rule (zeniba_flash_dma.h) against the register
// semantics of the pinned SDK headers (hardware/regs/dma.h):
//
//   * a transfer reads READ_ADDR and writes WRITE_ADDR, then moves each
//     address by the transfer size (INCR), down by it (INCR and REV), up by
//     twice it (REV without INCR) or not at all; with RING_SIZE n only the
//     low n bits of the address RING_SEL picks change;
//   * TRANS_COUNT counts down per transfer unless MODE is ENDLESS; at zero
//     the channel completes, triggers CHAIN_TO unless it names the channel
//     itself, and with MODE TRIGGER_SELF triggers itself too;
//   * a trigger of an enabled idle channel sets BUSY and copies DBG_TCR (the
//     reload count, MODE included) into TRANS_COUNT; it does not touch the
//     addresses. A disabled channel ignores triggers and does not transfer.
//     What a trigger does to a busy channel is not documented there, so the
//     model picks at random between ignoring it and running again after the
//     current run.
//
// The rule's register reads go through the model, which can let channels
// make transfers between any two reads, as DMA does while the service reads
// one register at a time. After the verdict the model runs the channels on
// with no CPU (both cores are held) and records any transfer that touches a
// protected region or writes the DMA block. A ZF_DMA_SAFE verdict followed
// by such a transfer is a soundness failure.
//
// test_dma_model() runs the review cases with every placement of the
// in-between transfers, and a seeded fuzz over random channel tables near
// the protected boundaries. Built into host_flash, so the rule's mutants
// (tests/build.sh) run against it too.

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

uint32_t model_reg(uint32_t ch, uint32_t which);
bool model_guarded(void);
#define ZF_DMA_GUARDED() model_guarded()
#define ZF_DMA_CTRL(n) model_reg((n), 0)
#define ZF_DMA_TRANS_COUNT(n) model_reg((n), 1)
#define ZF_DMA_READ_ADDR(n) model_reg((n), 2)
#define ZF_DMA_WRITE_ADDR(n) model_reg((n), 3)
#define ZF_DMA_TCR_RELOAD(n) model_reg((n), 4)
#include "zeniba_flash_dma.h"

extern int model_failures, model_checks;
int model_failures, model_checks;

#define MCHECK(cond, ...) do { \
        model_checks++; \
        if (!(cond)) { \
            model_failures++; \
            printf("FAIL %s:%d: ", __FILE__, __LINE__); \
            printf(__VA_ARGS__); \
            printf("\n"); \
        } \
} while (0)

typedef struct {
    uint32_t ctrl, read_addr, write_addr, count, reload;
    bool pending;          // triggered while busy, runs again on completion
} mch_t;

static mch_t m[ZF_DMA_CHANNELS];

// SRAM the channels read control blocks from (and may write): MEM_WORDS
// words at MEM_BASE. Reads elsewhere return 0.
#define MEM_BASE 0x20030000u
#define MEM_WORDS 64u
static uint32_t mem[MEM_WORDS];

// The ownership guard: ACCESSCTRL_DMA.DMA clear. A DMA write to the DMA
// block then raises a write bus error, which halts the channel
// (CTRL_TRIG_AHB_ERROR in hardware/regs/dma.h), and changes nothing else.
static bool guard;
static uint32_t faults;     // DMA-block writes stopped by the guard
#define ERR_WRITE (1u << 29)
#define ERR_READ (1u << 30)
#define ERR_AHB (1u << 31)
static uint64_t rng = 0x9e3779b97f4a7c15ull;
static bool live;          // after the verdict: record hazards
static uint32_t hazards;   // transfers that touched a protected region or the DMA block
static uint32_t transfers;

// Interleaving: before register read number `at_read` of channel `at_ch`
// (0: CTRL, 1: TRANS_COUNT, 2: READ_ADDR, 3: WRITE_ADDR, 4: DBG_TCR, in the
// order the rule reads them) the model makes `n` transfers on that channel.
// With random_steps it also makes random transfers before any read.
static int at_ch = -1;
static uint32_t at_read, at_n;
static bool random_steps;
static bool busy_trigger_queues;   // fixed per trial in the fuzz, random otherwise

static uint32_t rnd(uint32_t n) {
    rng ^= rng << 13;
    rng ^= rng >> 7;
    rng ^= rng << 17;
    return n ? (uint32_t)(rng % n) : 0u;
}

static uint32_t mode_of(uint32_t count) {
    return count >> ZF_DMA_MODE_LSB;
}

static void trigger(uint32_t i, int depth);

// Triggers left in the current burst of zero-length runs, which can chain
// into each other without moving any address.
static uint32_t trigger_budget;

static void complete(uint32_t i, int depth) {
    mch_t *c = &m[i];
    c->ctrl &= ~ZF_DMA_CTRL_BUSY;
    if (depth > 64 || trigger_budget == 0) {
        return;   // a storm of zero-length runs; nothing moves
    }
    trigger_budget--;
    if (mode_of(c->count) == 0x1u) {
        trigger(i, depth + 1);
    }
    uint32_t next = (c->ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
    if (next != i) {
        trigger(next, depth + 1);
    }
    if (c->pending && !(c->ctrl & ZF_DMA_CTRL_BUSY)) {
        c->pending = false;
        trigger(i, depth + 1);
    }
}

static void trigger(uint32_t i, int depth) {
    mch_t *c = &m[i];
    if (!(c->ctrl & ZF_DMA_CTRL_EN)) {
        return;
    }
    if (c->ctrl & ZF_DMA_CTRL_BUSY) {
        if (busy_trigger_queues) {
            c->pending = true;
        }
        return;
    }
    c->ctrl |= ZF_DMA_CTRL_BUSY;
    c->count = c->reload;
    if ((c->count & ZF_DMA_COUNT_MASK) == 0 && mode_of(c->count) != 0xfu) {
        complete(i, depth);
    }
}

static uint32_t advance(uint32_t addr, bool incr, bool rev, uint32_t ring, uint32_t size) {
    uint32_t next = addr;
    if (incr) {
        next = rev ? addr - size : addr + size;
    } else if (rev) {
        next = addr + 2u * size;
    }
    if (ring) {
        uint32_t mask = (1u << ring) - 1u;
        next = (addr & ~mask) | (next & mask);
    }
    return next;
}

static uint32_t mem_read(uint32_t addr, uint32_t size) {
    if (addr < MEM_BASE || addr - MEM_BASE >= 4u * MEM_WORDS) {
        return 0;
    }
    uint32_t w = mem[(addr - MEM_BASE) / 4u];
    uint32_t shift = 8u * (addr & 3u);
    return size == 4 ? w : (w >> shift) & (size == 2 ? 0xffffu : 0xffu);
}

static void mem_write(uint32_t addr, uint32_t size, uint32_t v) {
    if (addr < MEM_BASE || addr - MEM_BASE >= 4u * MEM_WORDS) {
        return;
    }
    uint32_t *w = &mem[(addr - MEM_BASE) / 4u];
    uint32_t shift = 8u * (addr & 3u);
    uint32_t mask = size == 4 ? 0xffffffffu : (size == 2 ? 0xffffu : 0xffu) << shift;
    *w = (*w & ~mask) | ((v << (size == 4 ? 0 : shift)) & mask);
}

// A write that reaches the DMA register block, as hardware/regs/dma.h lays
// it out: per channel, 0x40 bytes of four alias groups, each ending in a
// trigger register (CTRL_TRIG, AL1_TRANS_COUNT_TRIG, AL2_WRITE_ADDR_TRIG,
// AL3_READ_ADDR_TRIG); MULTI_CHAN_TRIGGER at 0x450. A write of 0 to a
// trigger register is a null trigger. Writing TRANS_COUNT sets the reload
// value, and through the trigger alias also the live count. Narrow writes
// are replicated across the word, as on the APB/AHB register bus.
static void dma_reg_write(uint32_t addr, uint32_t size, uint32_t v) {
    if (size == 1) {
        v = (v & 0xffu) * 0x01010101u;
    } else if (size == 2) {
        v = (v & 0xffffu) * 0x00010001u;
    }
    uint32_t off = (addr - ZF_DMA_BASE) & ~3u;
    if (off == 0x450u) {
        for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
            if (v & (1u << i)) {
                trigger(i, 0);
            }
        }
        return;
    }
    if (off >= 0x40u * ZF_DMA_CHANNELS) {
        return;
    }
    mch_t *c = &m[off / 0x40u];
    uint32_t reg = off % 0x40u;
    bool trig = false;
    switch (reg) {
        case 0x00: case 0x14: case 0x28: case 0x3c:
            c->read_addr = v;
            trig = reg == 0x3c;
            break;
        case 0x04: case 0x18: case 0x34: case 0x2c:
            c->write_addr = v;
            trig = reg == 0x2c;
            break;
        case 0x08: case 0x24: case 0x38: case 0x1c:
            c->reload = v;   // the trigger copies it into the live count
            trig = reg == 0x1c;
            break;
        case 0x0c: case 0x10: case 0x20: case 0x30: {
            uint32_t keep = c->ctrl & (ZF_DMA_CTRL_BUSY | ERR_READ | ERR_WRITE);
            keep &= ~(v & (ERR_READ | ERR_WRITE));   // write one to clear
            c->ctrl = (v & ~(ZF_DMA_CTRL_BUSY | ERR_READ | ERR_WRITE | ERR_AHB)) | keep;
            if (c->ctrl & (ERR_READ | ERR_WRITE)) {
                c->ctrl |= ERR_AHB;
            }
            trig = reg == 0x0c;
            break;
        }
        default:
            break;
    }
    if (trig && v != 0) {
        trigger((uint32_t)(c - m), 0);
    }
}

static bool touches(uint32_t addr, uint32_t size) {
    zf_span_t s = { addr, addr + size - 1u < addr ? 0xffffffffu : addr + size - 1u };
    return zf_dma_protected(s);
}

// One transfer of a running channel.
static void step(uint32_t i) {
    mch_t *c = &m[i];
    if ((c->ctrl & (ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY)) != (ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY)) {
        return;
    }
    uint32_t size = 1u << ((c->ctrl & ZF_DMA_CTRL_DATA_SIZE_MASK) >> ZF_DMA_CTRL_DATA_SIZE_LSB);
    uint32_t ring = (c->ctrl & ZF_DMA_CTRL_RING_SIZE_MASK) >> ZF_DMA_CTRL_RING_SIZE_LSB;
    bool ring_w = (c->ctrl & ZF_DMA_CTRL_RING_SEL) != 0;
    uint32_t waddr = c->write_addr;
    bool dma_block = waddr >= ZF_DMA_BASE && waddr < ZF_DMA_END;
    if (dma_block && guard) {
        // Bus error: the write has no effect and the channel halts.
        faults++;
        c->ctrl = (c->ctrl & ~ZF_DMA_CTRL_BUSY) | ERR_WRITE | ERR_AHB;
        return;
    }
    if (live && (touches(c->read_addr, size) || touches(waddr, size) || dma_block)) {
        hazards++;
    }
    transfers++;
    trigger_budget = 256;
    uint32_t v = mem_read(c->read_addr, size);
    c->read_addr = advance(c->read_addr, c->ctrl & ZF_DMA_CTRL_INCR_READ, c->ctrl & ZF_DMA_CTRL_INCR_READ_REV,
        ring_w ? 0 : ring, size);
    c->write_addr = advance(c->write_addr, c->ctrl & ZF_DMA_CTRL_INCR_WRITE, c->ctrl & ZF_DMA_CTRL_INCR_WRITE_REV,
        ring_w ? ring : 0, size);
    bool done = false;
    if (mode_of(c->count) != 0xfu) {
        uint32_t n = (c->count & ZF_DMA_COUNT_MASK) - 1u;
        c->count = (c->count & ~ZF_DMA_COUNT_MASK) | n;
        done = n == 0;
    }
    // The write lands after the channel's own bookkeeping, so a channel
    // that rewrites its own registers wins over it.
    if (dma_block) {
        dma_reg_write(waddr, size, v);
    } else {
        mem_write(waddr, size, v);
    }
    if (done && (c->ctrl & ZF_DMA_CTRL_BUSY)) {
        complete(i, 0);
    }
}

static void random_transfers(void) {
    for (uint32_t k = rnd(3); k > 0; k--) {
        step(rnd(ZF_DMA_CHANNELS));
    }
}

static uint32_t reads_of[ZF_DMA_CHANNELS];
static uint8_t read_order[ZF_DMA_CHANNELS][8];
static uint32_t guard_reads;

static uint32_t total_reads;
static bool guard_read_first;

bool model_guarded(void) {
    guard_reads++;
    guard_read_first = total_reads == 0;
    return guard;
}

uint32_t model_reg(uint32_t ch, uint32_t which) {
    if ((int)ch == at_ch && which == at_read) {
        for (uint32_t k = 0; k < at_n; k++) {
            step(ch);
        }
    }
    if (random_steps) {
        random_transfers();
    }
    total_reads++;
    if (reads_of[ch] < 8) {
        read_order[ch][reads_of[ch]] = (uint8_t)which;
    }
    reads_of[ch]++;
    switch (which) {
        case 0: return m[ch].ctrl;
        case 1: return m[ch].count;
        case 2: return m[ch].read_addr;
        case 3: return m[ch].write_addr;
        default: return m[ch].reload;
    }
}

static void reset_model(void) {
    memset(m, 0, sizeof(m));
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        m[i].ctrl = i << ZF_DMA_CTRL_CHAIN_LSB;   // no chain
        m[i].read_addr = m[i].write_addr = 0x20040000u;
    }
    memset(mem, 0, sizeof(mem));
    live = false;
    hazards = transfers = faults = guard_reads = total_reads = 0;
    guard_read_first = false;
    guard = true;
    at_ch = -1;
    random_steps = false;
    memset(reads_of, 0, sizeof(reads_of));
}

// Runs the channels on after a verdict, with nothing but DMA moving them,
// until all are idle or `limit` transfers. Returns the hazards seen.
static uint32_t run_on(uint32_t limit) {
    live = true;
    hazards = 0;
    for (uint32_t k = 0; k < limit; k++) {
        uint32_t running = 0;
        for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
            if ((m[i].ctrl & (ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY)) == (ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY)) {
                running |= 1u << i;
            }
        }
        if (!running) {
            break;
        }
        uint32_t pick = rnd(ZF_DMA_CHANNELS);
        while (!(running & (1u << pick))) {
            pick = (pick + 1u) % ZF_DMA_CHANNELS;
        }
        step(pick);
    }
    live = false;
    return hazards;
}

#define EN ZF_DMA_CTRL_EN
#define BUSY ZF_DMA_CTRL_BUSY
#define CHAIN(n) ((uint32_t)(n) << ZF_DMA_CTRL_CHAIN_LSB)
#define INCR_R ZF_DMA_CTRL_INCR_READ
#define REV_R ZF_DMA_CTRL_INCR_READ_REV
#define INCR_W ZF_DMA_CTRL_INCR_WRITE
#define REV_W ZF_DMA_CTRL_INCR_WRITE_REV
#define SIZE32 (2u << ZF_DMA_CTRL_DATA_SIZE_LSB)
#define SELF (0x1u << ZF_DMA_MODE_LSB)
#define ENDLESS (0xfu << ZF_DMA_MODE_LSB)
#define PIO_TXF 0x50200010u
#define SRAM_MID 0x20040000u

typedef struct {
    const char *name;
    zf_dma_channel_t ch[4];   // channels 4 to 7
    bool hazardous;   // the channels reach a protected region if left alone
} scene_t;

static void load_scene(const scene_t *s) {
    reset_model();
    for (uint32_t k = 0; k < 4; k++) {
        const zf_dma_channel_t *c = &s->ch[k];
        if (c->ctrl != 0) {
            m[4 + k] = (mch_t){ c->ctrl, c->read_addr, c->write_addr, c->trans_count, c->reload, false };
        }
    }
}

// Every placement of 0 to 3 transfers of each channel before each of its
// register reads, and both behaviours of a trigger to a busy channel: no
// verdict may admit channels that then reach a protected region. The
// registers as given (no transfer in between) must be refused when the
// scene is hazardous and admitted when it is not: the rule is not merely
// strict. With transfers in between it may refuse a harmless scene, since a
// count read before the address overstates what is left.
// Without the guard every placement must be refused as UNGUARDED.
static void scene(const scene_t *s) {
    bool unsound = false, unguarded_ok = true;
    for (uint32_t queue = 0; queue < 4; queue++) {
        for (uint32_t k = 0; k < 4; k++) {
            for (uint32_t r = 0; r < 5; r++) {
                for (uint32_t n = 0; n <= 3; n++) {
                    load_scene(s);
                    busy_trigger_queues = (queue & 1) != 0;
                    guard = queue < 2;
                    at_ch = 4 + (int)k;
                    at_read = r;
                    at_n = n;
                    uint32_t who;
                    zf_dma_verdict_t v = zf_dma_check(&who);
                    at_ch = -1;
                    if (!guard) {
                        unguarded_ok = unguarded_ok && v == ZF_DMA_UNGUARDED;
                    }
                    uint32_t h = run_on(4096);
                    if (v == ZF_DMA_SAFE && h != 0) {
                        unsound = true;
                        printf("   %s: admitted, then %u hazardous transfers (queue %u, %u transfers of ch %u "
                               "before read %u)\n", s->name, h, queue, n, 4 + k, r);
                    }
                }
            }
        }
    }
    MCHECK(!unsound, "%s: every admitted placement stays clear", s->name);
    MCHECK(unguarded_ok, "%s: refused as UNGUARDED in every placement without the guard", s->name);
    load_scene(s);
    uint32_t who;
    zf_dma_verdict_t v = zf_dma_check(&who);
    if (s->hazardous) {
        // The scene really is dangerous: left alone it can reach a protected
        // region (in some order of the channels' transfers), so refusing it
        // is required, not just strict.
        uint32_t reached = 0;
        for (uint32_t k = 0; k < 64; k++) {
            load_scene(s);
            busy_trigger_queues = (k & 1) != 0;
            reached += run_on(4096) > 0;
        }
        MCHECK(reached > 0, "%s: the channels alone can reach a protected region", s->name);
        MCHECK(v != ZF_DMA_SAFE, "%s: refused", s->name);
    } else {
        MCHECK(v == ZF_DMA_SAFE, "%s: admitted (verdict %d, channels 0x%x)", s->name, (int)v, (unsigned)who);
    }
}

static const scene_t scenes[] = {
    // Review of 380bf09, finding 1: the address read before the count.
    // Three 32-bit transfers left, counting down from 0x20000004: the last
    // reads 0x1ffffffc.
    { "reverse read, 3 left from 0x20000004",
      { { EN | BUSY | SIZE32 | INCR_R | REV_R | CHAIN(4), 0x20000004u, PIO_TXF, 3, 3 } }, true },
    { "reverse write, 3 left to 0x20000004",
      { { EN | BUSY | SIZE32 | INCR_W | REV_W | CHAIN(4), PIO_TXF, 0x20000004u, 3, 3 } }, true },
    { "reverse read, 2 left from 0x20000004",
      { { EN | BUSY | SIZE32 | INCR_R | REV_R | CHAIN(4), 0x20000004u, PIO_TXF, 2, 2 } }, false },
    // Finding 2: one transfer per run, a fixed-address partner chaining back.
    // Each run starts where the last stopped.
    { "reverse one-transfer reload chained with a fixed partner",
      { { EN | BUSY | SIZE32 | INCR_R | REV_R | CHAIN(5), 0x20000008u, PIO_TXF, 1, 1 },
        { EN | CHAIN(4), SRAM_MID, PIO_TXF, 0, 1 } }, true },
    { "the same, partner running",
      { { EN | SIZE32 | INCR_R | REV_R | CHAIN(5), 0x20000008u, PIO_TXF, 0, 1 },
        { EN | BUSY | CHAIN(4), SRAM_MID, PIO_TXF, 1, 1 } }, true },
    { "the same 1 KiB above XIP: unbounded runs get there",
      { { EN | BUSY | SIZE32 | INCR_R | REV_R | CHAIN(5), 0x20000400u, PIO_TXF, 1, 1 },
        { EN | CHAIN(4), SRAM_MID, PIO_TXF, 0, 1 } }, true },
    { "the same through TRIGGER_SELF",
      { { EN | BUSY | SIZE32 | INCR_R | REV_R | CHAIN(4), 0x20000008u, PIO_TXF, SELF | 1, SELF | 1 } }, true },
    { "a fixed-address cycle over SRAM and PIO",
      { { EN | BUSY | SIZE32 | CHAIN(5), SRAM_MID, PIO_TXF, 1, 1 },
        { EN | CHAIN(4), PIO_TXF, SRAM_MID, 0, 1 } }, false },
    { "a ringed cycle stays in its window",
      { { EN | BUSY | SIZE32 | INCR_R | REV_R | (4u << ZF_DMA_CTRL_RING_SIZE_LSB) | CHAIN(5), 0x20000008u, PIO_TXF,
          1, 1 },
        { EN | CHAIN(4), SRAM_MID, PIO_TXF, 0, 1 } }, false },
    // Two predecessors can give an acyclic channel two more runs, each
    // starting where the last stopped: 2 x 2 transfers down from 0x20000008.
    { "two one-shot predecessors run a reverse channel twice",
      { { EN | SIZE32 | INCR_R | REV_R | CHAIN(4), 0x20000008u, PIO_TXF, 0, 2 },
        { EN | BUSY | CHAIN(4), SRAM_MID, PIO_TXF, 1, 1 },
        { EN | BUSY | CHAIN(4), SRAM_MID, PIO_TXF, 1, 1 } }, true },
    // Two levels: 6 and 7 can each start 5, and every run of 5 starts 4,
    // which then makes 2 transfers down from 0x20000008 each time.
    { "a reverse channel started through a shared predecessor",
      { { EN | SIZE32 | INCR_R | REV_R | CHAIN(4), 0x20000008u, PIO_TXF, 0, 2 },
        { EN | CHAIN(4), SRAM_MID, PIO_TXF, 0, 1 },
        { EN | BUSY | CHAIN(5), SRAM_MID, PIO_TXF, 1, 1 },
        { EN | BUSY | CHAIN(5), SRAM_MID, PIO_TXF, 1, 1 } }, true },
    // RP2350 double stride: REV without INCR moves up by twice the size.
    { "double-stride read from below XIP",
      { { EN | BUSY | SIZE32 | REV_R | CHAIN(4), 0x0ffffff0u, PIO_TXF, 4, 4 } }, true },
    { "double-stride write into the QSPI pads",
      { { EN | BUSY | SIZE32 | REV_W | CHAIN(4), SRAM_MID, 0x4003fff0u, 3, 3 } }, true },
    { "double-stride write stopping short of the QSPI pads",
      { { EN | BUSY | SIZE32 | REV_W | CHAIN(4), SRAM_MID, 0x4003fff0u, 2, 2 } }, false },
    // Normal display and radio traffic.
    { "display chunk, radio both ways",
      { { EN | BUSY | INCR_R | CHAIN(4), SRAM_MID, PIO_TXF, 640, 640 },
        { EN | BUSY | SIZE32 | INCR_R | CHAIN(5), SRAM_MID + 0x1000, PIO_TXF + 4, 128, 128 },
        { EN | BUSY | SIZE32 | INCR_W | CHAIN(6), PIO_TXF + 0x20, SRAM_MID + 0x2000, 128, 128 } }, false },
    { "display idle at a .rodata command",
      { { EN | INCR_R | CHAIN(4), 0x10012340u, PIO_TXF, 0, 20 } }, false },
};

// ---- channels that write the DMA registers ----
//
// A channel W writes another channel X's registers from a control block in
// SRAM. Without the guard the write takes effect: X starts, or gets a new
// descriptor, and reads flash. The review of 9b6aaec's interleaving: the
// scan reads X (idle, nothing chains to it), then W makes its last write,
// which starts X, and is idle and unchained by the time its own CTRL is
// read. The registers as read are then all harmless, while X runs on flash.
// With the guard, W's write raises a bus error and halts W; X never moves.
#define X_REGS (ZF_DMA_BASE + 4u * 0x40u)   // channel 4
#define X_CTRL_TRIG (X_REGS + 0x0cu)
#define X_AL3 (X_REGS + 0x30u)              // CTRL, WRITE_ADDR, TRANS_COUNT, READ_ADDR_TRIG
#define MULTI_CHAN_TRIGGER (ZF_DMA_BASE + 0x450u)
#define FLASH_RD 0x10001000u

typedef struct {
    const char *name;
    zf_dma_channel_t ch[4];   // channels 4 (X) to 7
    uint32_t mem[4];          // the control block at MEM_BASE
} rscene_t;

static void load_rscene(const rscene_t *s) {
    reset_model();
    for (uint32_t k = 0; k < 4; k++) {
        const zf_dma_channel_t *c = &s->ch[k];
        if (c->ctrl != 0) {
            m[4 + k] = (mch_t){ c->ctrl, c->read_addr, c->write_addr, c->trans_count, c->reload, false };
        }
    }
    memcpy(mem, s->mem, sizeof(s->mem));
}

// The scan zf_dma_check() makes, but ignoring the guard: what the rule
// would conclude from the registers alone.
static zf_dma_verdict_t scan_ignoring_guard(void) {
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ch[i].ctrl = model_reg(i, 0);
        ch[i].trans_count = model_reg(i, 1);
        ch[i].read_addr = model_reg(i, 2);
        ch[i].write_addr = model_reg(i, 3);
        ch[i].reload = model_reg(i, 4);
    }
    uint32_t who;
    return zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who);
}

static void rscene(const rscene_t *s, bool cited) {
    // Left alone without the guard, the channels reach flash; with it,
    // they never do, and the DMA-block write faults instead.
    uint32_t reached = 0, reached_guarded = 0, faulted = 0;
    for (uint32_t k = 0; k < 64; k++) {
        load_rscene(s);
        busy_trigger_queues = (k & 1) != 0;
        guard = false;
        reached += run_on(4096) > 0;
        load_rscene(s);
        busy_trigger_queues = (k & 1) != 0;
        reached_guarded += run_on(4096) > 0;
        faulted += faults > 0;
    }
    MCHECK(reached > 0, "%s: without the guard the channels reach flash", s->name);
    MCHECK(reached_guarded == 0 && faulted == 64, "%s: with the guard the write faults and nothing reaches flash "
        "(%u reached, %u faulted)", s->name, reached_guarded, faulted);
    // Every placement of transfers between the register reads: refused as
    // UNGUARDED without the guard; sound with it. Count the placements where
    // the registers alone would have been admitted while the channels then
    // reached flash: the interleaving the guard exists for.
    bool unsound = false, unguarded_ok = true;
    uint32_t fooled = 0;
    for (uint32_t queue = 0; queue < 2; queue++) {
        for (uint32_t k = 0; k < 4; k++) {
            for (uint32_t r = 0; r < 5; r++) {
                for (uint32_t n = 0; n <= 3; n++) {
                    uint32_t who;
                    load_rscene(s);
                    busy_trigger_queues = queue != 0;
                    guard = false;
                    at_ch = 4 + (int)k;
                    at_read = r;
                    at_n = n;
                    unguarded_ok = unguarded_ok && zf_dma_check(&who) == ZF_DMA_UNGUARDED;
                    load_rscene(s);
                    busy_trigger_queues = queue != 0;
                    guard = false;
                    at_ch = 4 + (int)k;
                    zf_dma_verdict_t blind = scan_ignoring_guard();
                    at_ch = -1;
                    if (blind == ZF_DMA_SAFE && run_on(4096) > 0) {
                        fooled++;
                    }
                    load_rscene(s);
                    busy_trigger_queues = queue != 0;
                    at_ch = 4 + (int)k;
                    zf_dma_verdict_t v = zf_dma_check(&who);
                    at_ch = -1;
                    uint32_t h = run_on(4096);
                    if (v == ZF_DMA_SAFE && h != 0) {
                        unsound = true;
                    }
                }
            }
        }
    }
    printf("   %s: %u placements fool a scan without the guard\n", s->name, fooled);
    MCHECK(unguarded_ok, "%s: refused as UNGUARDED in every placement without the guard", s->name);
    MCHECK(!unsound, "%s: with the guard every admitted placement stays clear", s->name);
    if (cited) {
        MCHECK(fooled > 0, "%s: the cited interleaving fools a scan of the registers alone", s->name);
    }
}

#define CTRL_X_FLASH (EN | SIZE32 | INCR_R | INCR_W | CHAIN(4))

static const rscene_t rscenes[] = {
    // X idle, pointing at flash, nothing chaining to it; W's one write to
    // X's CTRL_TRIG starts it. W's write address stays in the DMA block,
    // but W is idle and unchained once it is done.
    { "control block starts an idle channel on flash",
      { { CTRL_X_FLASH, FLASH_RD, SRAM_MID, 0, 4 },
        { EN | BUSY | SIZE32 | CHAIN(5), MEM_BASE, X_CTRL_TRIG, 1, 1 } },
      { CTRL_X_FLASH, 0, 0, 0 } },
    // X harmless (SRAM to SRAM); W writes a whole new descriptor through
    // X's AL3 group, ending in READ_ADDR_TRIG on flash.
    { "control block rewrites a descriptor to read flash",
      { { CTRL_X_FLASH, SRAM_MID, SRAM_MID + 0x100u, 0, 4 },
        { EN | BUSY | SIZE32 | INCR_R | INCR_W | CHAIN(5), MEM_BASE, X_AL3, 4, 4 } },
      { CTRL_X_FLASH, SRAM_MID + 0x200u, 4, FLASH_RD } },
    // W and a fixed partner P chain to each other: W triggers X again and
    // again.
    { "repeated triggers through a chain cycle",
      { { CTRL_X_FLASH, FLASH_RD, SRAM_MID, 0, 1 },
        { EN | BUSY | SIZE32 | CHAIN(6), MEM_BASE, X_CTRL_TRIG, 1, 1 },
        { EN | CHAIN(5), SRAM_MID, PIO_TXF, 0, 1 } },
      { CTRL_X_FLASH, 0, 0, 0 } },
    // MULTI_CHAN_TRIGGER starts X.
    { "MULTI_CHAN_TRIGGER starts a flash channel",
      { { CTRL_X_FLASH, FLASH_RD, SRAM_MID, 0, 4 },
        { EN | BUSY | SIZE32 | CHAIN(5), MEM_BASE, MULTI_CHAN_TRIGGER, 1, 1 } },
      { 1u << 4, 0, 0, 0 } },
};

// Random channel tables near the boundaries the rule protects.
static uint32_t random_addr(void) {
    static const uint32_t bases[] = {
        0x20000000u, 0x20000000u, 0x20000000u,   // SRAM above XIP
        0x10000000u,                             // XIP above the ROM
        0x20040000u, PIO_TXF,                    // SRAM, a PIO FIFO
        0x400d0000u, 0x50500000u,                // QMI, XIP_AUX
        0x50000000u, 0x50100000u,                // the DMA block's ends
    };
    uint32_t base = bases[rnd(sizeof(bases) / sizeof(bases[0]))];
    return base + 4u * (rnd(33) - 16u);
}

static uint32_t random_count(void) {
    uint32_t mode = rnd(20) == 0 ? SELF : (rnd(20) == 0 ? ENDLESS : 0u);
    return mode | rnd(7);
}

static void random_table(uint32_t active) {
    reset_model();
    // Control blocks: descriptor-like words for whatever reads them.
    for (uint32_t w = 0; w < MEM_WORDS; w++) {
        switch (rnd(4)) {
            case 0: mem[w] = EN | (rnd(3) << ZF_DMA_CTRL_DATA_SIZE_LSB) | (rnd(16) << 4) | CHAIN(rnd(active)); break;
            case 1: mem[w] = random_addr(); break;
            case 2: mem[w] = random_count(); break;
            default: mem[w] = rnd(1u << active); break;
        }
    }
    for (uint32_t i = 0; i < active; i++) {
        uint32_t ctrl = rnd(10) ? EN : 0u;
        ctrl |= rnd(2) ? BUSY : 0u;
        ctrl |= rnd(3) << ZF_DMA_CTRL_DATA_SIZE_LSB;
        ctrl |= rnd(16) << 4;   // INCR_READ, INCR_READ_REV, INCR_WRITE, INCR_WRITE_REV
        if (rnd(5) == 0) {
            ctrl |= (1u + rnd(6)) << ZF_DMA_CTRL_RING_SIZE_LSB;
            ctrl |= rnd(2) ? ZF_DMA_CTRL_RING_SEL : 0u;
        }
        ctrl |= CHAIN(rnd(2) ? i : rnd(active));
        m[i].ctrl = ctrl;
        m[i].read_addr = rnd(4) == 0 ? MEM_BASE + 4u * rnd(MEM_WORDS) : random_addr();
        m[i].write_addr = random_addr();
        if (rnd(4) == 0) {
            // A control-block writer aimed at another channel's registers
            // or at MULTI_CHAN_TRIGGER.
            m[i].write_addr = rnd(8) == 0 ? ZF_DMA_BASE + 0x450u
                                          : ZF_DMA_BASE + 0x40u * rnd(active) + 4u * rnd(16);
        }
        m[i].count = random_count();
        m[i].reload = random_count();
        if ((ctrl & BUSY) && (m[i].count & ZF_DMA_COUNT_MASK) == 0) {
            m[i].count |= 1u;   // a busy channel has transfers left
        }
    }
}

static void fuzz(uint32_t trials) {
    uint32_t admitted = 0, refused = 0, unsound = 0, moving = 0, unguarded = 0, unguarded_bad = 0, blocked = 0;
    rng = 0x5a17e5eedull;
    for (uint32_t t = 0; t < trials; t++) {
        random_table(1 + rnd(4));
        busy_trigger_queues = rnd(2) != 0;
        guard = rnd(8) != 0;
        random_steps = true;
        uint32_t who;
        zf_dma_verdict_t v = zf_dma_check(&who);
        random_steps = false;
        if (!guard) {
            unguarded++;
            unguarded_bad += v != ZF_DMA_UNGUARDED;
            continue;
        }
        uint32_t faults_before = faults;
        uint32_t before = transfers;
        uint32_t h = run_on(2048);
        if (transfers != before) {
            moving++;
        }
        blocked += faults != faults_before;
        if (v != ZF_DMA_SAFE) {
            refused++;
        } else {
            admitted++;
            if (h != 0) {
                if (unsound < 5) {
                    printf("   fuzz trial %u: admitted, then %u hazardous transfers\n", t, h);
                }
                unsound++;
            }
        }
    }
    printf("   fuzz: %u tables, %u admitted, %u refused, %u with transfers after the verdict, %u unsound; "
        "%u with a DMA-block write stopped by the guard; %u without the guard, %u of them not refused\n",
        trials, admitted, refused, moving, unsound, blocked, unguarded, unguarded_bad);
    MCHECK(unsound == 0, "fuzz: no admitted table reaches a protected region (%u did)", unsound);
    MCHECK(unguarded_bad == 0 && unguarded > 0, "fuzz: every table without the guard refused as UNGUARDED");
    MCHECK(blocked > trials / 100, "fuzz: control-block writes occur and fault under the guard (%u)", blocked);
    // The fuzz must exercise both outcomes, or it shows nothing.
    MCHECK(admitted > trials / 20 && refused > trials / 20, "fuzz: both verdicts occur (%u, %u)", admitted,
        refused);
}

// The rule reads the guard first, then each of a channel's five registers
// once: CTRL, TRANS_COUNT, READ_ADDR, WRITE_ADDR, DBG_TCR.
static void read_once(void) {
    reset_model();
    uint32_t who;
    (void)zf_dma_check(&who);
    bool once = true, ordered = true;
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        once = once && reads_of[i] == 5;
        for (uint32_t k = 0; k < 5 && k < reads_of[i]; k++) {
            ordered = ordered && read_order[i][k] == k;
        }
    }
    MCHECK(guard_reads == 1 && guard_read_first, "the guard is read once, before any channel");
    MCHECK(once, "every register of every channel read once");
    MCHECK(ordered, "each channel read as CTRL, TRANS_COUNT, READ_ADDR, WRITE_ADDR, DBG_TCR");
    reset_model();
    guard = false;
    MCHECK(zf_dma_check(&who) == ZF_DMA_UNGUARDED && total_reads == 0,
        "without the guard: UNGUARDED, and no channel register read");
}

void test_dma_model(void);
void test_dma_model(void) {
    printf("-- DMA rule against the register model\n");
    read_once();
    for (uint32_t i = 0; i < sizeof(scenes) / sizeof(scenes[0]); i++) {
        scene(&scenes[i]);
    }
    for (uint32_t i = 0; i < sizeof(rscenes) / sizeof(rscenes[0]); i++) {
        rscene(&rscenes[i], i == 0);
    }
    fuzz(200000);
}
