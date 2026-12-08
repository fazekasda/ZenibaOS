// SPDX-License-Identifier: Apache-2.0
//
// Host tests for the ZenibaOS flash service (task S02). The service
// (zeniba_flash.c) and its DMA rule (zeniba_flash_dma.h) are the files the
// badge links; host_sim.c stands in for the RP2350 port. Each pthread plays
// one core. docs/storage.md describes what each case shows.
//
// Built with shortened timeouts (see the flake check):
//   -DZF_LOCK_TIMEOUT_US=1000000 -DZF_QUIESCE_TIMEOUT_US=200000 -DZF_PARK_TIMEOUT_US=200000

#define _GNU_SOURCE
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "host_sim.h"
#include "lfs2.h"
#include "zeniba_blockdev.h"
#include "zeniba_flash.h"
#include "zeniba_flash_port.h"

static int failures;
static int checks;

// host_dma_model.c: the rule against a transfer-level register model.
void test_dma_model(void);
extern int model_failures, model_checks;
#define CHECK(c) do { \
        checks++; \
        if (!(c)) { \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); \
            failures++; \
        } \
} while (0)
#define CHECK_EQ(a, b) do { \
        long long a_ = (long long)(a), b_ = (long long)(b); \
        checks++; \
        if (a_ != b_) { \
            printf("FAIL %s:%d: %s == %s (%lld != %lld)\n", __FILE__, __LINE__, #a, #b, a_, b_); \
            failures++; \
        } \
} while (0)

#define SECTOR ZF_SECTOR_BYTES
#define SRAM_ADDR 0x20010000u
#define PIO_TXF 0x50200010u
#define FLASH_ADDR 0x10080000u
#define PSRAM_ADDR 0x11000000u

static uint8_t pattern[8 * SECTOR];

static void fill(uint8_t *buf, uint32_t len, uint32_t seed) {
    for (uint32_t i = 0; i < len; i++) {
        seed = seed * 1103515245u + 12345u;
        buf[i] = (uint8_t)(seed >> 16);
    }
}

static bool all_ff(uint32_t flash_offset, uint32_t len) {
    for (uint32_t i = 0; i < len; i++) {
        if (sim_flash[flash_offset + i] != 0xff) {
            return false;
        }
    }
    return true;
}

static void no_faults(const char *where) {
    if (sim_count.psram_faults || sim_count.stack_faults || sim_count.order_faults || sim_count.timing_faults) {
        printf("FAIL %s: psram %u stack %u order %u timing %u\n", where, sim_count.psram_faults,
            sim_count.stack_faults, sim_count.order_faults, sim_count.timing_faults);
        failures++;
    }
    checks++;
}

static void begin(const char *name) {
    sim_reset();
    sim_bind_core(0);
    printf("-- %s\n", name);
}

// ---- layout and validation ----

static void test_layout(void) {
    begin("layout and resolve");
    static const struct {
        zf_part_t part;
        uint32_t offset, bytes;
        bool writable;
    } want[] = {
        { ZF_PART_FIRMWARE, 0x000000, 0x200000, false },
        { ZF_PART_RECOVERY, 0x200000, 0x100000, false },
        { ZF_PART_PUBLIC, 0x300000, 0xC00000, true },
        { ZF_PART_PRIVATE, 0xF00000, 0x0FE000, true },
        { ZF_PART_RESERVED, 0xFFE000, 0x002000, false },
    };
    uint32_t end = 0;
    for (unsigned i = 0; i < sizeof(want) / sizeof(want[0]); i++) {
        const zf_partition_t *p = zf_partition(want[i].part);
        CHECK(p != NULL);
        CHECK_EQ(p->offset, want[i].offset);
        CHECK_EQ(p->bytes, want[i].bytes);
        CHECK_EQ(p->writable, want[i].writable);
        CHECK_EQ(p->offset, end);
        end = p->offset + p->bytes;
        printf("   %-9s 0x%06x-0x%06x %5u KiB %s\n", p->name, p->offset, end, p->bytes / 1024,
            p->writable ? "rw (service)" : "ro");
    }
    CHECK_EQ(end, ZF_FLASH_BYTES);
    CHECK(zf_partition(ZF_PART_COUNT) == NULL);

    zf_part_t part;
    uint32_t off;
    CHECK_EQ(zf_resolve(0x300000, SECTOR, &part, &off), ZF_OK);
    CHECK_EQ(part, ZF_PART_PUBLIC);
    CHECK_EQ(off, 0);
    CHECK_EQ(zf_resolve(0xEFF000, SECTOR, &part, &off), ZF_OK);
    CHECK_EQ(part, ZF_PART_PUBLIC);
    CHECK_EQ(off, 0xBFF000);
    CHECK_EQ(zf_resolve(0xFFD000, SECTOR, &part, &off), ZF_OK);
    CHECK_EQ(part, ZF_PART_PRIVATE);
    CHECK_EQ(off, ZF_PRIVATE_BYTES - SECTOR);
    // Straddling public/private, private/reserved, firmware/recovery.
    CHECK_EQ(zf_resolve(0xEFF000, 2 * SECTOR, &part, &off), ZF_ERANGE);
    CHECK_EQ(zf_resolve(0xFFD000, 2 * SECTOR, &part, &off), ZF_ERANGE);
    CHECK_EQ(zf_resolve(0x1FF000, 2 * SECTOR, &part, &off), ZF_ERANGE);
    // Off the end of flash and arithmetic wrap.
    CHECK_EQ(zf_resolve(ZF_FLASH_BYTES, 1, &part, &off), ZF_ERANGE);
    CHECK_EQ(zf_resolve(0xFFF000, 0xFFFFFFFFu, &part, &off), ZF_ERANGE);
    CHECK_EQ(zf_resolve(0x300000, 0, &part, &off), ZF_EINVAL);
    CHECK_EQ(zf_resolve(ZF_E10_BLOCK_OFFSET, 256, &part, &off), ZF_OK);
    CHECK_EQ(part, ZF_PART_RESERVED);
}

static void test_validation(void) {
    begin("validation rejects before touching hardware");
    fill(pattern, SECTOR, 1);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 1, pattern, SECTOR), ZF_EINVAL);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR - 1), ZF_EINVAL);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, 0), ZF_EINVAL);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, NULL, SECTOR), ZF_EINVAL);
    CHECK_EQ(zf_program(ZF_PART_PRIVATE, 128, pattern, 256), ZF_EINVAL);
    CHECK_EQ(zf_erase(ZF_PART_PUBLIC, 256, SECTOR), ZF_EINVAL);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, ZF_PRIVATE_BYTES, pattern, SECTOR), ZF_ERANGE);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, ZF_PRIVATE_BYTES - SECTOR, pattern, 2 * SECTOR), ZF_ERANGE);
    CHECK_EQ(zf_erase(ZF_PART_PUBLIC, ZF_PUBLIC_BYTES - SECTOR, 2 * SECTOR), ZF_ERANGE);
    CHECK_EQ(zf_erase(ZF_PART_PUBLIC, 0xFFFFF000u, 2 * SECTOR), ZF_ERANGE);
    CHECK_EQ(zf_erase(ZF_PART_COUNT, 0, SECTOR), ZF_ERANGE);
    CHECK_EQ(zf_erase(ZF_PART_FIRMWARE, 0, SECTOR), ZF_EROFS);
    CHECK_EQ(zf_erase(ZF_PART_RECOVERY, 0, SECTOR), ZF_EROFS);
    CHECK_EQ(zf_write(ZF_PART_RESERVED, 0, pattern, SECTOR), ZF_EROFS);
    CHECK_EQ(zf_program(ZF_PART_RESERVED, ZF_E10_BLOCK_OFFSET - ZF_RESERVED_OFFSET, pattern, 256), ZF_EROFS);
    CHECK_EQ(sim_count.ops, 0);
    CHECK(all_ff(0, ZF_FLASH_BYTES));
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK_EQ(s.calls, 0);
    CHECK_EQ(s.errors[-ZF_EINVAL], 6);
    CHECK_EQ(s.errors[-ZF_ERANGE], 5);
    CHECK_EQ(s.errors[-ZF_EROFS], 4);
    CHECK_EQ(s.last_error, ZF_EROFS);
    uint8_t b[16];
    CHECK_EQ(zf_read(ZF_PART_PRIVATE, ZF_PRIVATE_BYTES - 16, b, 16), ZF_OK);
    CHECK_EQ(zf_read(ZF_PART_PRIVATE, ZF_PRIVATE_BYTES - 15, b, 16), ZF_ERANGE);
    CHECK_EQ(zf_read(ZF_PART_FIRMWARE, 0, b, 16), ZF_OK);
    CHECK_EQ(zf_read(ZF_PART_PUBLIC, 0, NULL, 16), ZF_EINVAL);
}

// ---- single-core operations ----

static void test_operations(void) {
    begin("write, erase, program, read and verify");
    fill(pattern, 3 * SECTOR, 7);
    // Source in the "PSRAM heap": a separate allocation, staged before the
    // masked section like any other source.
    uint8_t *heap = malloc(3 * SECTOR);
    memcpy(heap, pattern, 3 * SECTOR);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, SECTOR, heap, 3 * SECTOR), ZF_OK);
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET + SECTOR, pattern, 3 * SECTOR) == 0);
    CHECK(all_ff(ZF_PRIVATE_OFFSET, SECTOR));
    CHECK(all_ff(ZF_PRIVATE_OFFSET + 4 * SECTOR, SECTOR));
    uint8_t back[SECTOR];
    CHECK_EQ(zf_read(ZF_PART_PRIVATE, 2 * SECTOR, back, SECTOR), ZF_OK);
    CHECK(memcmp(back, pattern + SECTOR, SECTOR) == 0);

    // Rewriting a sector in place, from a copy of itself.
    memcpy(heap, sim_flash + ZF_PRIVATE_OFFSET + SECTOR, SECTOR);
    heap[17] ^= 0x5a;
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, SECTOR, heap, SECTOR), ZF_OK);
    CHECK_EQ(sim_flash[ZF_PRIVATE_OFFSET + SECTOR + 17], pattern[17] ^ 0x5a);

    CHECK_EQ(zf_erase(ZF_PART_PRIVATE, SECTOR, 2 * SECTOR), ZF_OK);
    CHECK(all_ff(ZF_PRIVATE_OFFSET + SECTOR, 2 * SECTOR));
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET + 3 * SECTOR, pattern + 2 * SECTOR, SECTOR) == 0);

    // littlefs-style programming: erased block, then pages.
    CHECK_EQ(zf_program(ZF_PART_PRIVATE, SECTOR + 512, pattern, 768), ZF_OK);
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET + SECTOR + 512, pattern, 768) == 0);
    CHECK(all_ff(ZF_PRIVATE_OFFSET + SECTOR, 512));
    // Programming over different data cannot set bits: detected, not hidden.
    CHECK_EQ(zf_program(ZF_PART_PRIVATE, SECTOR + 512, pattern + 1, 256), ZF_EVERIFY);

    // Last private sector, first public sector, last public sector.
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, ZF_PRIVATE_BYTES - SECTOR, pattern, SECTOR), ZF_OK);
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 0, pattern, SECTOR), ZF_OK);
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, ZF_PUBLIC_BYTES - SECTOR, pattern, SECTOR), ZF_OK);
    CHECK(all_ff(ZF_RESERVED_OFFSET, ZF_RESERVED_BYTES));
    CHECK(all_ff(0, ZF_PUBLIC_OFFSET));

    zf_stats_t s;
    zf_get_stats(&s);
    // 3 + 1 + 1 + 1 + 1 written sectors, 2 erased, 3 + 1 programmed pages.
    CHECK_EQ(s.erased_sectors, 9);
    CHECK_EQ(s.programmed_pages, 7 * 16 + 4);
    CHECK_EQ(s.critical_sections, s.erased_sectors + s.programmed_pages);
    CHECK_EQ(s.parks_skipped, s.critical_sections);  // core 1 not running
    CHECK_EQ(s.errors[-ZF_EVERIFY], 1);
    CHECK_EQ(sim_count.ops, s.critical_sections);
    no_faults("operations");
    free(heap);
}

static void test_context(void) {
    begin("calling context");
    fill(pattern, SECTOR, 3);
    sim_set_masked(true);
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 0, pattern, SECTOR), ZF_ECONTEXT);
    sim_set_masked(false);
    sim_set_handler(true);
    CHECK_EQ(zf_erase(ZF_PART_PUBLIC, 0, SECTOR), ZF_ECONTEXT);
    sim_set_handler(false);
    CHECK_EQ(sim_count.ops, 0);
    // Re-entry from the core that holds the service (an interrupt handler
    // that slipped past the context check, or a client callback).
    CHECK(zf_port_lock(1000));
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 0, pattern, SECTOR), ZF_EBUSY);
    zf_port_unlock();
    CHECK_EQ(sim_count.ops, 0);
    CHECK(all_ff(ZF_PUBLIC_OFFSET, SECTOR));
}

// ---- two cores ----

typedef struct {
    int core;
    _Atomic int stop;
    _Atomic int phase;
    int mode;
} peer_t;

enum { PEER_POLL, PEER_MASKED, PEER_HOLD_LOCK };

static void *peer_main(void *arg) {
    peer_t *p = arg;
    sim_bind_core(p->core);
    sim_set_running(p->core, true);
    if (p->mode == PEER_MASKED) {
        sim_set_masked(true);
    }
    if (p->mode == PEER_HOLD_LOCK) {
        zf_port_lock(1000000);
    }
    p->phase = 1;
    while (!p->stop) {
        sim_psram_touch();
        sim_poll();
    }
    if (p->mode == PEER_HOLD_LOCK) {
        zf_port_unlock();
    }
    sim_set_masked(false);
    sim_set_running(p->core, false);
    return NULL;
}

static void start_peer(peer_t *p, pthread_t *t, int core, int mode) {
    p->core = core;
    p->stop = 0;
    p->phase = 0;
    p->mode = mode;
    pthread_create(t, NULL, peer_main, p);
    while (!p->phase) {
        sim_sleep_us(100);
    }
}

static void stop_peer(peer_t *p, pthread_t t) {
    p->stop = 1;
    pthread_join(t, NULL);
}

static void test_parking(void) {
    begin("parking the other core");
    fill(pattern, 2 * SECTOR, 11);
    peer_t p;
    pthread_t t;
    start_peer(&p, &t, 1, PEER_POLL);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, 2 * SECTOR), ZF_OK);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK_EQ(s.parks_skipped, 0);
    CHECK_EQ(sim_count.lockouts_answered, s.critical_sections);
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET, pattern, 2 * SECTOR) == 0);
    stop_peer(&p, t);
    no_faults("parking");

    // A peer that keeps its interrupts masked cannot be parked: the call
    // fails after ZF_PARK_TIMEOUT_US and nothing is written.
    begin("peer cannot be parked");
    start_peer(&p, &t, 1, PEER_MASKED);
    uint32_t t0 = sim_now_us();
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    uint32_t took = sim_now_us() - t0;
    CHECK(took >= ZF_PARK_TIMEOUT_US && took < ZF_PARK_TIMEOUT_US + 1000000);
    CHECK_EQ(sim_count.ops, 0);
    CHECK(all_ff(ZF_PRIVATE_OFFSET, SECTOR));
    stop_peer(&p, t);
    // The withdrawn request leaves nothing behind: the next write succeeds.
    start_peer(&p, &t, 1, PEER_POLL);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    stop_peer(&p, t);
    no_faults("unparkable peer");

    begin("service held by the other core");
    start_peer(&p, &t, 1, PEER_HOLD_LOCK);
    t0 = sim_now_us();
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    took = sim_now_us() - t0;
    CHECK(took >= ZF_LOCK_TIMEOUT_US);
    CHECK_EQ(sim_count.ops, 0);
    stop_peer(&p, t);

    begin("writer on core 1, PSRAM stack");
    peer_t p0;
    pthread_t t0h;
    start_peer(&p0, &t0h, 0, PEER_POLL);
    sim_bind_core(1);
    sim_set_running(1, true);
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 5 * SECTOR, pattern, 2 * SECTOR), ZF_OK);
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + 5 * SECTOR, pattern, 2 * SECTOR) == 0);
    sim_set_running(1, false);
    sim_bind_core(0);
    stop_peer(&p0, t0h);
    no_faults("core 1 writer");
}

// ---- DMA ----

#define EN ZF_DMA_CTRL_EN
#define BUSY ZF_DMA_CTRL_BUSY
#define CHAIN(n) ((uint32_t)(n) << ZF_DMA_CTRL_CHAIN_LSB)
#define ERR_BITS (7u << 29)   // AHB_ERROR, READ_ERROR, WRITE_ERROR (latched, write 1 to clear)
#define DMA_REG 0x50000000u
#define QMI_REG 0x400d0000u
#define XIP_AUX 0x50500000u

// A channel chained to itself does not chain.
static void self_chain(zf_dma_channel_t *ch) {
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ch[i].ctrl |= CHAIN(i);
    }
}

#define INCR_R ZF_DMA_CTRL_INCR_READ
#define INCR_W ZF_DMA_CTRL_INCR_WRITE
#define REV_R ZF_DMA_CTRL_INCR_READ_REV
#define REV_W ZF_DMA_CTRL_INCR_WRITE_REV
#define SIZE32 (2u << ZF_DMA_CTRL_DATA_SIZE_LSB)
#define RING(n, w) (((uint32_t)(n) << ZF_DMA_CTRL_RING_SIZE_LSB) | ((w) ? ZF_DMA_CTRL_RING_SEL : 0u))
#define ENDLESS (0xfu << ZF_DMA_MODE_LSB)
#define SELF (0x1u << ZF_DMA_MODE_LSB)
#define QMI_DIRECT_RX (QMI_REG + 0x08)

static zf_dma_verdict_t one(zf_dma_channel_t c4, uint32_t *who) {
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    memset(ch, 0, sizeof(ch));
    self_chain(ch);
    c4.ctrl |= CHAIN(4) & ~ZF_DMA_CTRL_CHAIN_MASK;
    if (!(c4.ctrl & ZF_DMA_CTRL_CHAIN_MASK)) {
        c4.ctrl |= CHAIN(4);
    }
    ch[4] = c4;
    return zf_dma_verdict(ch, ZF_DMA_CHANNELS, who);
}

static void test_dma_rule(void) {
    begin("DMA admission rule");
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    uint32_t who;
    memset(ch, 0, sizeof(ch));
    self_chain(ch);
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_SAFE);
    // Normal display and radio: SRAM chunks to a PIO FIFO and back, 8 and
    // 32 bits, running; an idle display channel still pointing at a
    // .rodata command; an idle SPI channel that wrote from PSRAM.
    ch[0] = (zf_dma_channel_t){ EN | BUSY | INCR_R | CHAIN(0), SRAM_ADDR, PIO_TXF, 640, 640 };
    ch[1] = (zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_R | CHAIN(1), SRAM_ADDR, PIO_TXF, 128, 128 };
    ch[2] = (zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_W | CHAIN(2), PIO_TXF + 0x20, SRAM_ADDR + 0x1000, 128, 128 };
    ch[3] = (zf_dma_channel_t){ EN | INCR_R | CHAIN(3), FLASH_ADDR + 12, PIO_TXF, 0, 20 };
    ch[5] = (zf_dma_channel_t){ EN | SIZE32 | INCR_R | CHAIN(5), PSRAM_ADDR + 512, PIO_TXF, 0, 512 };
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_SAFE);

    // Running on flash, PSRAM, the XIP FIFOs, the boundary byte.
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, FLASH_ADDR, PIO_TXF, 4, 4 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(who, 1u << 4);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | INCR_W, SRAM_ADDR, PSRAM_ADDR, 4, 4 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, XIP_AUX, SRAM_ADDR, 4, 4 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, 0x1fffffffu, PIO_TXF, 1, 1 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | INCR_R, 0x20000000u, 0x0fffffffu, 1, 1 }, &who), ZF_DMA_SAFE);
    // Reading the QMI's DIRECT_RX FIFO consumes it: running or chained to,
    // refused; idle and not chained to, admitted. So are the QSPI pads and
    // XIP control, read or written.
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_W, QMI_DIRECT_RX, SRAM_ADDR, 8, 8 }, &who),
        ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | SIZE32 | INCR_W, QMI_DIRECT_RX, SRAM_ADDR, 0, 8 }, &who), ZF_DMA_SAFE);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, SRAM_ADDR, QMI_REG + 0x04, 1, 1 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, SRAM_ADDR, 0x40040004u, 1, 1 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, 0x400c8000u, SRAM_ADDR, 1, 1 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, 0x40030010u, SRAM_ADDR, 1, 1 }, &who), ZF_DMA_BUSY);
    memcpy(ch, (zf_dma_channel_t[ZF_DMA_CHANNELS]){ 0 }, sizeof(ch));
    self_chain(ch);
    ch[6] = (zf_dma_channel_t){ EN | BUSY | CHAIN(7), SRAM_ADDR, PIO_TXF, 4, 4 };
    ch[7] = (zf_dma_channel_t){ EN | SIZE32 | INCR_W | CHAIN(7), QMI_DIRECT_RX, SRAM_ADDR, 0, 8 };
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_CHAINED);
    CHECK_EQ(who, 1u << 7);

    // Spans: where the current address points is not enough.
    // A 32-bit read counting up from just below XIP's end into SRAM is
    // fine; one counting up from SRAM's start is fine; one counting down
    // from SRAM's start reaches XIP.
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_R, 0x20000000u, PIO_TXF, 0x100, 0x100 }, &who),
        ZF_DMA_SAFE);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_R | REV_R, 0x20000010u, PIO_TXF, 0x10, 0x10 }, &who),
        ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_R | REV_R, 0x20000010u, PIO_TXF, 0x5, 0x5 }, &who),
        ZF_DMA_SAFE);
    // A write that will walk from SRAM, past the peripherals' start, into
    // the QSPI IO bank.
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_W, PIO_TXF, 0x20080000u, 0x08000000u, 0 }, &who),
        ZF_DMA_BUSY);
    // A count that would wrap the address space covers everything, the DMA
    // block included: refused.
    CHECK(one((zf_dma_channel_t){ EN | BUSY | SIZE32 | INCR_W, PIO_TXF, 0xfffffff0u, 0x10, 0x10 }, &who)
        != ZF_DMA_SAFE);
    // A ring keeps an incrementing address in its aligned window, whatever
    // the count, even endless; the other side is not ringed.
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | INCR_R | RING(8, 0), SRAM_ADDR + 0x40, PIO_TXF, ENDLESS | 1, 1 }, &who),
        ZF_DMA_SAFE);
    CHECK(one((zf_dma_channel_t){ EN | BUSY | INCR_R | INCR_W | RING(8, 0), SRAM_ADDR, SRAM_ADDR, ENDLESS | 1, 1 },
        &who) != ZF_DMA_SAFE);
    // Endless or self-triggering and moving: unbounded. Endless between
    // fixed addresses (a PIO-to-PIO pump): bounded.
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | INCR_R, SRAM_ADDR, PIO_TXF, ENDLESS | 1, 1 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | INCR_R, SRAM_ADDR, PIO_TXF, SELF | 1, 1 }, &who), ZF_DMA_BUSY);
    CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY, PIO_TXF + 0x20, PIO_TXF, ENDLESS | 1, 1 }, &who), ZF_DMA_SAFE);

    // Chains: a chained-to channel restarts with its reload count.
    memcpy(ch, (zf_dma_channel_t[ZF_DMA_CHANNELS]){ 0 }, sizeof(ch));
    self_chain(ch);
    ch[7] = (zf_dma_channel_t){ EN | BUSY | INCR_R | CHAIN(8), SRAM_ADDR, PIO_TXF, 64, 64 };
    ch[8] = (zf_dma_channel_t){ EN | INCR_R | CHAIN(8), SRAM_ADDR + 0x100, PIO_TXF, 0, 64 };
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_SAFE);
    ch[8].read_addr = 0x20000000u;
    ch[8].ctrl |= REV_R;
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_CHAINED);
    CHECK_EQ(who, 1u << 8);
    ch[8].ctrl &= ~REV_R;
    ch[8].read_addr = FLASH_ADDR;
    // Chained from a busy channel, from an idle one, and a repeating cycle
    // 9 -> 3 -> 9 in every busy phase: refused. Busy bits do not matter.
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_CHAINED);
    ch[7].ctrl &= ~BUSY;
    CHECK_EQ(zf_dma_verdict(ch, ZF_DMA_CHANNELS, &who), ZF_DMA_CHAINED);
    zf_dma_channel_t c[ZF_DMA_CHANNELS];
    memcpy(c, (zf_dma_channel_t[ZF_DMA_CHANNELS]){ 0 }, sizeof(c));
    self_chain(c);
    c[9] = (zf_dma_channel_t){ EN | CHAIN(3), SRAM_ADDR, PIO_TXF, 4, 4 };
    c[3] = (zf_dma_channel_t){ EN | CHAIN(9), PSRAM_ADDR, PIO_TXF, 4, 4 };
    for (unsigned phase = 0; phase < 4; phase++) {
        c[9].ctrl = (c[9].ctrl & ~BUSY) | ((phase & 1) ? BUSY : 0);
        c[3].ctrl = (c[3].ctrl & ~BUSY) | ((phase & 2) ? BUSY : 0);
        CHECK(zf_dma_verdict(c, ZF_DMA_CHANNELS, &who) != ZF_DMA_SAFE);
        CHECK(who & (1u << 3));
    }
    c[3].read_addr = SRAM_ADDR;
    CHECK_EQ(zf_dma_verdict(c, ZF_DMA_CHANNELS, &who), ZF_DMA_SAFE);
    // A disabled channel's chain is ignored; a disabled channel never runs.
    memcpy(c, (zf_dma_channel_t[ZF_DMA_CHANNELS]){ 0 }, sizeof(c));
    self_chain(c);
    c[7] = (zf_dma_channel_t){ CHAIN(8), SRAM_ADDR, PIO_TXF, 4, 4 };
    c[8] = (zf_dma_channel_t){ EN | CHAIN(8), FLASH_ADDR, PIO_TXF, 0, 4 };
    c[6] = (zf_dma_channel_t){ BUSY | CHAIN(6), FLASH_ADDR, PIO_TXF, 4, 4 };
    CHECK_EQ(zf_dma_verdict(c, ZF_DMA_CHANNELS, &who), ZF_DMA_SAFE);

    // Writing the DMA block: control-block reprogramming by a running or
    // chained-to channel is refused; an idle channel nothing starts may
    // point there.
    static const uint32_t control[] = { DMA_REG + 0x3c, DMA_REG + 0x450, DMA_REG + 0x00 };
    for (unsigned k = 0; k < 3; k++) {
        CHECK_EQ(one((zf_dma_channel_t){ EN | BUSY | SIZE32, SRAM_ADDR, control[k], 4, 4 }, &who), ZF_DMA_REPROGRAM);
        CHECK_EQ(one((zf_dma_channel_t){ EN | SIZE32, SRAM_ADDR, control[k], 0, 4 }, &who), ZF_DMA_SAFE);
    }
}

static void test_dma_wait(void) {
    begin("waiting for XIP/PSRAM DMA");
    fill(pattern, SECTOR, 5);
    // A radio-style transfer reading the firmware blob from flash for 5 ms.
    sim_dma_config(4, FLASH_ADDR, PIO_TXF, 5000, -1, true);
    sim_dma_trigger(4);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK_EQ(s.dma_waits, 1);
    CHECK(s.dma_wait_max_us >= 3000);
    no_faults("dma wait");

    begin("DMA that never stops");
    sim_dma_config(4, PSRAM_ADDR, PIO_TXF, 10000000, -1, true);
    sim_dma_trigger(4);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    CHECK_EQ(sim_count.ops, 0);
    CHECK(all_ff(ZF_PRIVATE_OFFSET, SECTOR));
    zf_get_stats(&s);
    CHECK_EQ(s.dma_refusals[ZF_DMA_BUSY], 1);
    CHECK_EQ(s.dma_last_offender, 1u << 4);
    sim_dma_abort_all();

    begin("a chain into a flash channel is refused, and its trigger survives");
    sim_dma_config(4, PIO_TXF, SRAM_ADDR, 80, -1, true);
    sim_dma_config(2, SRAM_ADDR, PIO_TXF, 30000, 3, true);
    sim_dma_config(3, FLASH_ADDR, PIO_TXF, 2000, -1, true);
    sim_dma_trigger(2);
    uint32_t ctrl2 = sim_dma_ctrl(2), ctrl3 = sim_dma_ctrl(3), starts3 = sim_dma_starts(3);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, SECTOR, pattern, SECTOR), ZF_EBUSY);
    CHECK_EQ(sim_count.ops, 0);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_refusals[ZF_DMA_CHAINED], 1);
    CHECK_EQ(s.dma_last_offender, 1u << 3);
    // Nothing was disabled or rewritten: 2 still runs, and when it finishes
    // it starts 3 as configured.
    CHECK_EQ(sim_dma_ctrl(3), ctrl3);
    CHECK_EQ(sim_dma_ctrl(2) & ~BUSY, ctrl2 & ~BUSY);
    while (sim_dma_busy(2)) {
        sim_dma_update();
    }
    CHECK_EQ(sim_dma_starts(3), starts3 + 1);
    // Once the guest stops chaining (2 chains to itself), writes go on.
    while (sim_dma_busy(3)) {
        sim_dma_update();
    }
    sim_dma_config(2, SRAM_ADDR, PIO_TXF, 30000, -1, true);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, SECTOR, pattern, SECTOR), ZF_OK);
    sim_dma_abort_all();
    no_faults("dma chain");

    begin("a repeating chain handoff between two register reads");
    // 9 (SRAM) and 3 (flash) start each other forever; the handoff lands
    // between the reads of 3 and 9, so the scan sees neither busy.
    sim_dma_config(9, SRAM_ADDR, PIO_TXF, 400, 3, true);
    sim_dma_config(3, FLASH_ADDR, PIO_TXF, 400, 9, true);
    sim_dma_trigger(9);
    sim_dma_handoff(3, 9);
    uint32_t who;
    CHECK_EQ(zf_port_dma_check(&who), ZF_DMA_CHAINED);
    CHECK_EQ(who, 1u << 3);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    CHECK_EQ(sim_count.ops, 0);
    sim_dma_abort_all();
    sim_dma_config(9, SRAM_ADDR, PIO_TXF, 80, -1, true);
    sim_dma_config(3, SRAM_ADDR, PIO_TXF, 80, -1, true);
    no_faults("dma repeating handoff");

    begin("latched error bits and every channel's state are left alone");
    // An idle guest channel on flash whose last transfer faulted, and an
    // idle SPI channel that wrote from PSRAM: neither runs, neither changes.
    sim_dma_config(5, FLASH_ADDR + 64, PIO_TXF, 500, -1, true);
    sim_dma_set_bits(5, ERR_BITS);
    sim_dma_config(6, SRAM_ADDR, PSRAM_ADDR + 4096, 500, -1, true);
    uint32_t before[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        before[i] = sim_dma_ctrl(i);
    }
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        CHECK_EQ(sim_dma_ctrl(i), before[i]);
    }
    CHECK_EQ(sim_dma_ctrl(5) & ERR_BITS, ERR_BITS);
    sim_dma_abort_all();
    sim_dma_config(5, SRAM_ADDR, PIO_TXF, 80, -1, true);
    sim_dma_config(6, SRAM_ADDR, PIO_TXF, 80, -1, true);
    no_faults("dma error bits");

    begin("display, radio and finished guest DMA do not hold up a write");
    // The display channel, after init, still points at a .rodata command;
    // then it streams SRAM chunks and the radio moves SRAM to and from PIO,
    // all restarting on every read.
    sim_dma_config(0, FLASH_ADDR + 40, PIO_TXF, 100000000, -1, true);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    sim_dma_config(0, SRAM_ADDR, PIO_TXF, 100000000, -1, true);
    sim_dma_config(1, PIO_TXF, SRAM_ADDR, 100000000, -1, true);
    sim_dma_config(7, SRAM_ADDR, PIO_TXF, 100000000, 8, true);
    sim_dma_config(8, PIO_TXF, SRAM_ADDR, 100000000, 7, true);
    sim_dma_churn((1u << 0) | (1u << 1) | (1u << 7) | (1u << 8));
    CHECK_EQ(zf_port_dma_check(&who), ZF_DMA_SAFE);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_waits, 0);
    sim_dma_churn(0);
    sim_dma_abort_all();
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        sim_dma_config(i, SRAM_ADDR, PIO_TXF, 80, -1, true);
    }
    no_faults("dma progress");

    begin("a channel that rewrites DMA registers is refused");
    // A running control-block writer; an idle one nothing starts is fine.
    sim_dma_config(10, SRAM_ADDR, DMA_REG + 0x3c, 80, -1, true);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    sim_dma_config(10, SRAM_ADDR, DMA_REG + 0x3c, 100000000, -1, true);
    sim_dma_trigger(10);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_refusals[ZF_DMA_REPROGRAM], 1);
    sim_dma_abort_all();
    sim_dma_config(10, SRAM_ADDR, PIO_TXF, 80, -1, true);

    begin("without the DMA ownership guard every unit is refused, channels untouched");
    // A display-style channel running from SRAM, harmless with the guard.
    sim_dma_config(0, SRAM_ADDR, PIO_TXF, 100000000, -1, true);
    sim_dma_trigger(0);
    sim_dma_set_guarded(false);
    uint32_t ctrl_before[ZF_DMA_CHANNELS];
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        ctrl_before[i] = sim_dma_ctrl(i);
    }
    CHECK_EQ(zf_port_dma_check(&who), ZF_DMA_UNGUARDED);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    CHECK_EQ(sim_count.ops, 0);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_refusals[ZF_DMA_UNGUARDED], 1);
    CHECK_EQ(s.dma_guarded, 0);
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        CHECK_EQ(sim_dma_ctrl(i), ctrl_before[i]);
    }
    sim_dma_set_guarded(true);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_guarded, 1);
    sim_dma_abort_all();
    no_faults("dma guard");

    begin("a running channel reading the QMI's DIRECT_RX FIFO is refused");
    sim_dma_config(11, QMI_DIRECT_RX, SRAM_ADDR, 100000000, -1, true);
    sim_dma_shape(11, SIZE32 | INCR_W, 8, 8);
    sim_dma_trigger(11);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_EBUSY);
    CHECK_EQ(sim_count.ops, 0);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_refusals[ZF_DMA_BUSY], 1);
    CHECK_EQ(s.dma_last_offender, 1u << 11);
    sim_dma_abort_all();
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);

    begin("hazard appears after masking");
    sim_inject_masked_dma_hazard();
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_rechecks, 1);
    CHECK_EQ(s.critical_sections, 1 + SECTOR / ZF_PROGRAM_CHUNK);
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET, pattern, SECTOR) == 0);
    no_faults("dma recheck");
}

// ---- statistics under concurrent updates ----

// Both cores update the statistics as fast as they can: validation errors
// (counted before the service lock), refusals from handler context, and
// whole-sector writes (counted under the service lock, a unit at a time).
// Each core also takes the statistics with zf_reset_stats(&prior) and adds
// them to running totals. Every update must be counted exactly once, and
// every snapshot must be a consistent cut.
typedef struct {
    int core;
    uint32_t iterations;
    _Atomic int go;
    uint32_t einval, econtext, writes, busy, write_errors, takes, gets, torn;
} stats_peer_t;

static struct {
    _Atomic uint64_t errors[ZF_STATUS_COUNT];
    _Atomic uint64_t calls, erased, pages, units, staged, rechecks;
} stats_total;

// What a cut must satisfy whatever ran concurrently.
static bool stats_consistent(const zf_stats_t *s) {
    uint64_t errs = 0;
    for (int i = 1; i < ZF_STATUS_COUNT; i++) {
        errs += s->errors[i];
    }
    if ((errs == 0) != (s->last_error == 0)) {
        return false;
    }
    if (s->last_error != 0 && (-s->last_error >= ZF_STATUS_COUNT || s->errors[-s->last_error] == 0)) {
        return false;
    }
    if (s->critical_sections == 0 && (s->stall_total_us != 0 || s->stall_max_us != 0 || s->stall_last_us != 0)) {
        return false;
    }
    return s->stall_max_us <= s->stall_total_us && s->stall_last_us <= s->stall_max_us;
}

static void stats_take(stats_peer_t *p) {
    zf_stats_t prior;
    zf_reset_stats(&prior);
    p->takes++;
    if (!stats_consistent(&prior)) {
        p->torn++;
    }
    for (int i = 1; i < ZF_STATUS_COUNT; i++) {
        stats_total.errors[i] += prior.errors[i];
    }
    stats_total.calls += prior.calls;
    stats_total.erased += prior.erased_sectors;
    stats_total.pages += prior.programmed_pages;
    stats_total.units += prior.critical_sections;
    stats_total.staged += prior.staged_bytes;
    stats_total.rechecks += prior.dma_rechecks;
}

static void stats_work(stats_peer_t *p) {
    static uint8_t bufs[2][SECTOR];
    uint8_t *buf = bufs[p->core];
    fill(buf, SECTOR, 77 + (uint32_t)p->core);
    zf_part_t part = p->core == 0 ? ZF_PART_PRIVATE : ZF_PART_PUBLIC;
    for (uint32_t k = 0; k < p->iterations; k++) {
        if (zf_write(part, 1, buf, SECTOR) == ZF_EINVAL) {
            p->einval++;
        }
        sim_set_handler(true);
        if (zf_erase(part, 0, SECTOR) == ZF_ECONTEXT) {
            p->econtext++;
        }
        sim_set_handler(false);
        if (k % 997 == 0) {
            zf_status_t st = zf_write(part, (uint32_t)(k / 997 % 8) * SECTOR, buf, SECTOR);
            if (st == ZF_OK) {
                p->writes++;
            } else if (st == ZF_EBUSY) {
                p->busy++;   // the other core was not parked in time: the contract allows it
            } else {
                p->write_errors++;
            }
        }
        if (k % 13 == 0) {
            stats_take(p);
        } else if (k % 7 == 0) {
            zf_stats_t s;
            zf_get_stats(&s);
            p->gets++;
            if (!stats_consistent(&s)) {
                p->torn++;
            }
        }
        sim_poll();
    }
}

static void *stats_peer_main(void *arg) {
    stats_peer_t *p = arg;
    sim_bind_core(p->core);
    sim_set_running(p->core, true);
    while (!p->go) {
        sim_poll();
    }
    stats_work(p);
    sim_set_running(p->core, false);
    return NULL;
}

// Deterministic: core 0 resets the statistics; while the production reset
// holds the statistics lock (the hook runs there), core 1 makes an invalid
// call. Core 1 must be seen spinning on the lock, must not finish while
// core 0 holds it, and its error must land after the reset: not in the
// counters the reset handed back, and not lost. Then each entry point must
// take the lock exactly once. A service that updates or resets without the
// lock fails here whatever the scheduling: the hook never runs inside it.
static _Atomic int sx_go, sx_done, sx_hook_ran, sx_peer_blocked;

static void stats_hold_hook(void) {
    sx_hook_ran = 1;
    uint32_t w0 = sim_stats_lock_waits;
    sx_go = 1;
    uint32_t t0 = sim_now_us();
    while (sim_stats_lock_waits == w0 && sim_now_us() - t0 < 10000000) {
        sim_sleep_us(10);
    }
    sim_sleep_us(2000);
    sx_peer_blocked = sim_stats_lock_waits != w0 && !sx_done;
}

static void *stats_blocked_peer(void *arg) {
    (void)arg;
    sim_bind_core(1);
    while (!sx_go) {
        sim_sleep_us(10);
    }
    static uint8_t b[SECTOR];
    (void)zf_write(ZF_PART_PUBLIC, 1, b, SECTOR);   // EINVAL, counted under the lock
    sx_done = 1;
    return NULL;
}

static void test_stats_lock(void) {
    begin("statistics: the reset holds the lock against the other core's update");
    sx_go = sx_done = sx_hook_ran = sx_peer_blocked = 0;
    pthread_t t;
    pthread_create(&t, NULL, stats_blocked_peer, NULL);
    zf_stats_t prior, after;
    sim_stats_hook(stats_hold_hook);
    zf_reset_stats(&prior);
    sim_stats_hook(NULL);
    sx_go = 1;   // in case the hook never ran
    pthread_join(t, NULL);
    zf_get_stats(&after);
    CHECK(sx_hook_ran);
    CHECK(sx_peer_blocked);
    CHECK_EQ(prior.errors[-ZF_EINVAL], 0);
    CHECK_EQ(after.errors[-ZF_EINVAL], 1);
    CHECK_EQ(after.last_error, ZF_EINVAL);
    // Each entry point takes the lock once.
    static uint8_t b[SECTOR];
    uint32_t n0 = sim_stats_lock_taken;
    zf_get_stats(&after);
    CHECK_EQ(sim_stats_lock_taken - n0, 1);
    n0 = sim_stats_lock_taken;
    zf_reset_stats(NULL);
    CHECK_EQ(sim_stats_lock_taken - n0, 1);
    n0 = sim_stats_lock_taken;
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 1, b, SECTOR), ZF_EINVAL);
    CHECK_EQ(sim_stats_lock_taken - n0, 1);
    no_faults("stats lock");
}

static void test_stats_concurrency(void) {
    begin("statistics: snapshots and resets while both cores update them");
    memset(&stats_total, 0, sizeof(stats_total));
    stats_peer_t p[2];
    memset(p, 0, sizeof(p));
    for (int c = 0; c < 2; c++) {
        p[c].core = c;
        p[c].iterations = 200000;
    }
    pthread_t t;
    sim_set_running(0, true);
    pthread_create(&t, NULL, stats_peer_main, &p[1]);
    while (!sim_core_takes_irq(1)) {
        sim_poll();
    }
    p[1].go = 1;
    stats_work(&p[0]);
    while (sim_core_takes_irq(1)) {
        sim_poll();   // answer core 1's lockouts until it is done
    }
    pthread_join(t, NULL);
    sim_set_running(0, false);
    stats_take(&p[0]);
    uint32_t einval = p[0].einval + p[1].einval, econtext = p[0].econtext + p[1].econtext;
    uint32_t writes = p[0].writes + p[1].writes, busy = p[0].busy + p[1].busy;
    printf("   %u invalid calls, %u handler refusals, %u writes (%u refused busy), %u takes and %u snapshots "
        "taken concurrently\n", einval, econtext, writes, busy, p[0].takes + p[1].takes, p[0].gets + p[1].gets);
    CHECK_EQ(p[0].write_errors + p[1].write_errors, 0);
    CHECK_EQ(einval, 2u * 200000u);
    CHECK_EQ(econtext, 2u * 200000u);
    CHECK_EQ(p[0].torn + p[1].torn, 0);
    // Every update counted exactly once across all the takes.
    CHECK_EQ(stats_total.errors[-ZF_EINVAL], einval);
    CHECK_EQ(stats_total.errors[-ZF_ECONTEXT], econtext);
    CHECK_EQ(stats_total.errors[-ZF_EBUSY], busy);
    for (int i = 1; i < ZF_STATUS_COUNT; i++) {
        if (i != -ZF_EINVAL && i != -ZF_ECONTEXT && i != -ZF_EBUSY) {
            CHECK_EQ(stats_total.errors[i], 0);
        }
    }
    // A busy write may have done part of its sector first (a slow host
    // cannot always park the other core in time), so for the write
    // counters the exact value lies between the completed writes and the
    // completed plus the refused ones. Without refusals they are exact.
    CHECK(stats_total.calls >= writes && stats_total.calls <= writes + busy);
    CHECK(stats_total.erased >= writes && stats_total.erased <= writes + busy);
    CHECK(stats_total.pages >= writes * (SECTOR / ZF_PAGE_BYTES)
        && stats_total.pages <= (writes + busy) * (SECTOR / ZF_PAGE_BYTES));
    CHECK(stats_total.units >= writes * (1 + SECTOR / ZF_PROGRAM_CHUNK)
        && stats_total.units <= (writes + busy) * (1 + SECTOR / ZF_PROGRAM_CHUNK));
    CHECK(stats_total.staged >= (uint64_t)writes * SECTOR && stats_total.staged <= (uint64_t)(writes + busy) * SECTOR);
    CHECK(writes > 0);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK_EQ(s.calls, 0);
    CHECK_EQ(s.last_error, 0);
    no_faults("stats concurrency");
}

// ---- QMI and verification ----

static void test_qmi(void) {
    begin("QMI restore");
    fill(pattern, SECTOR, 9);
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 0, pattern, SECTOR), ZF_OK);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK_EQ(s.qmi_repairs, 0);
    sim_psram_touch();
    no_faults("qmi with SDK restore");

    begin("QMI restore without the SDK's PSRAM callback");
    sim_cfg.clobber_m1 = true;
    CHECK_EQ(zf_write(ZF_PART_PUBLIC, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.qmi_repairs, s.critical_sections);
    sim_psram_touch();
    no_faults("qmi repaired");
}

static void test_verify(void) {
    begin("verification failure stops the call");
    fill(pattern, 2 * SECTOR, 13);
    // A cell that will not program in the second sector.
    uint32_t bad = ZF_PRIVATE_OFFSET + SECTOR + 100;
    pattern[SECTOR + 100] &= 0xfe;
    sim_cfg.stuck_offset = (int32_t)bad;
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, 2 * SECTOR), ZF_EVERIFY);
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET, pattern, SECTOR) == 0);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK_EQ(s.errors[-ZF_EVERIFY], 1);
    CHECK_EQ(s.last_error, ZF_EVERIFY);
    CHECK_EQ(s.erased_sectors, 2);
}

// ---- clients ----

static char client_log[64];
static int client_refuse = -1;

static bool q_cb(void *ctx, uint32_t deadline) {
    (void)deadline;
    int id = (int)(intptr_t)ctx;
    size_t n = strlen(client_log);
    if (n < sizeof(client_log) - 2) {
        client_log[n] = (char)('a' + id);
    }
    return id != client_refuse;
}

static void r_cb(void *ctx) {
    int id = (int)(intptr_t)ctx;
    size_t n = strlen(client_log);
    if (n < sizeof(client_log) - 2) {
        client_log[n] = (char)('A' + id);
    }
}

static void test_clients(void) {
    begin("client quiesce and resume");
    for (int i = 0; i < 3; i++) {
        zf_client_t c = { "test", q_cb, r_cb, (void *)(intptr_t)i };
        CHECK_EQ(zf_register_client(&c), ZF_OK);
    }
    zf_client_t c4 = { "fourth", q_cb, r_cb, (void *)(intptr_t)3 };
    CHECK_EQ(zf_register_client(&c4), ZF_OK);
    CHECK_EQ(zf_register_client(&c4), ZF_EBUSY);
    zf_client_t bad = { "bad", NULL, r_cb, NULL };
    CHECK_EQ(zf_register_client(&bad), ZF_EINVAL);
    memset(client_log, 0, sizeof(client_log));
    client_refuse = -1;
    CHECK_EQ(zf_erase(ZF_PART_PUBLIC, 0, SECTOR), ZF_OK);
    CHECK(strcmp(client_log, "abcdDCBA") == 0);
    memset(client_log, 0, sizeof(client_log));
    client_refuse = 1;
    CHECK_EQ(zf_erase(ZF_PART_PUBLIC, 0, SECTOR), ZF_ECLIENT);
    CHECK(strcmp(client_log, "abA") == 0);
    CHECK_EQ(sim_count.ops, 1);
    client_refuse = -1;
}

// The service may refuse with ZF_EBUSY when it cannot park the other core,
// get the lock or see DMA admit the unit in time: on a loaded host the
// simulation's wall-clock timeouts expire, and refuse_every forces it. That
// is the contract, not a failure: retry. Any other status is a failure.
static _Atomic uint32_t busy_retries;

// Resumes after the sectors already written, as zf_write_ex reports them,
// and rewrites a touched sector in full.
static zf_status_t write_retrying(zf_part_t part, uint32_t off, const uint8_t *buf, uint32_t len) {
    zf_status_t st = ZF_EBUSY;
    uint32_t done = 0;
    for (int tries = 0; tries < 200; tries++) {
        uint32_t d = 0;
        st = zf_write_ex(part, off + done, buf + done, len - done, &d, NULL);
        done += d;
        if (st != ZF_EBUSY) {
            return st;
        }
        busy_retries++;
        sim_poll();
    }
    return st;
}

// Errors of every status except ZF_EBUSY.
static uint32_t protocol_errors(void) {
    zf_stats_t s;
    zf_get_stats(&s);
    uint32_t n = 0;
    for (int i = 1; i < ZF_STATUS_COUNT; i++) {
        if (i != -ZF_EBUSY) {
            n += s.errors[i];
        }
    }
    return n;
}

// ---- concurrency under load ----

typedef struct {
    _Atomic int stop;
    _Atomic int worker_done;
    _Atomic uint32_t writes, write_errors;
    _Atomic uint32_t xip_bursts;
    _Atomic uint32_t display_last, radio_last;
} load_t;

static load_t load;

// The DMA engine and the display and radio interrupts. Both interrupts are
// simulated on core 0: they run only while core 0 could take an interrupt.
static void *peripherals_main(void *arg) {
    (void)arg;
    sim_dma_config(0, SRAM_ADDR, PIO_TXF, 300, -1, true);           // display chunk
    sim_dma_config(1, SRAM_ADDR, PIO_TXF, 80, -1, true);            // radio SPI out
    sim_dma_config(2, PIO_TXF, SRAM_ADDR + 0x1000, 80, -1, true);   // radio SPI in
    uint32_t radio_due = sim_now_us();
    load.display_last = load.radio_last = sim_now_us();
    while (!load.stop) {
        sim_dma_update();
        uint32_t now = sim_now_us();
        if (sim_core_takes_irq(0)) {
            if (!sim_dma_busy(0)) {
                uint32_t gap = now - load.display_last;
                if (gap > sim_count.display_max_gap_us) {
                    sim_count.display_max_gap_us = gap;
                }
                load.display_last = now;
                sim_dma_trigger(0);
                sim_count.display_chunks++;
            }
            if ((int32_t)(now - radio_due) >= 0 && !sim_dma_busy(1)) {
                uint32_t gap = now - load.radio_last;
                if (gap > sim_count.radio_max_gap_us) {
                    sim_count.radio_max_gap_us = gap;
                }
                load.radio_last = now;
                sim_dma_trigger(1);
                sim_dma_trigger(2);
                sim_count.radio_bytes += 512;
                radio_due = now + 1000;
            }
        }
        sim_sleep_us(20);
    }
    return NULL;
}

// Core 1: the worker. Allocates (PSRAM accesses), collects with the P04
// protocol, writes its own public data through the service from its PSRAM
// stack, and starts a radio-style transfer that chains into a flash read.
static void *worker_main(void *arg) {
    (void)arg;
    sim_bind_core(1);
    sim_set_running(1, true);
    static uint8_t buf[SECTOR];
    uint32_t next_gc = sim_now_us(), next_write = sim_now_us() + 10000, next_xip = sim_now_us();
    uint32_t k = 0;
    while (!load.stop) {
        for (int i = 0; i < 64; i++) {
            sim_psram_touch();
            sim_poll();
        }
        uint32_t now = sim_now_us();
        if ((int32_t)(now - next_gc) >= 0) {
            sim_gc_collect(250000, 2000);
            next_gc = now + 3000;
        }
        if ((int32_t)(now - next_xip) >= 0) {
            // A guest transfer from flash, started by this core, and an
            // SRAM-only chain like the radio's: the first is waited for,
            // the second is none of the service's business.
            sim_dma_config(4, FLASH_ADDR, PIO_TXF, 400, -1, true);
            sim_dma_trigger(4);
            sim_dma_config(3, SRAM_ADDR, PIO_TXF, 300, 5, true);
            sim_dma_config(5, PIO_TXF, SRAM_ADDR, 300, -1, true);
            sim_dma_trigger(3);
            load.xip_bursts++;
            next_xip = now + 7000;
        }
        if ((int32_t)(now - next_write) >= 0) {
            fill(buf, SECTOR, k);
            uint32_t sector = 64 + (k % 32);
            zf_status_t st = write_retrying(ZF_PART_PUBLIC, sector * SECTOR, buf, SECTOR);
            if (st == ZF_OK && memcmp(sim_flash + ZF_PUBLIC_OFFSET + sector * SECTOR, buf, SECTOR) == 0) {
                load.writes++;
            } else {
                load.write_errors++;
            }
            k++;
            next_write = now + 25000;
        }
    }
    sim_set_running(1, false);
    load.worker_done = 1;
    return NULL;
}

static pthread_t periph_t, worker_t;


static void load_start(void) {
    memset(&load, 0, sizeof(load));
    pthread_create(&periph_t, NULL, peripherals_main, NULL);
    pthread_create(&worker_t, NULL, worker_main, NULL);
    // Core 0 keeps taking interrupts (lockouts, park requests) while it
    // waits, as a thread with interrupts enabled would.
    while (!sim_core_takes_irq(1)) {
        sim_poll();
    }
}

static void load_stop(void) {
    load.stop = 1;
    while (!load.worker_done) {
        sim_poll();
    }
    pthread_join(worker_t, NULL);
    pthread_join(periph_t, NULL);
    sim_dma_abort_all();
}

static void report(const char *what) {
    zf_stats_t s;
    zf_get_stats(&s);
    printf("   %s: calls %u, units %u (erase %u, program pages %u), stall max %u us, "
        "avg %llu us, park max %u us, dma waits %u (max %u us), rechecks %u, staged %u B\n",
        what, s.calls, s.critical_sections, s.erased_sectors, s.programmed_pages, s.stall_max_us,
        s.critical_sections ? (unsigned long long)(s.stall_total_us / s.critical_sections) : 0ull,
        s.park_max_us, s.dma_waits, s.dma_wait_max_us, s.dma_rechecks, s.staged_bytes);
    printf("   refusals: dma busy %u chained %u reprogram %u (last channels 0x%x), errors busy %u verify %u\n",
        s.dma_refusals[ZF_DMA_BUSY], s.dma_refusals[ZF_DMA_CHAINED], s.dma_refusals[ZF_DMA_REPROGRAM],
        (unsigned)s.dma_last_offender, s.errors[-ZF_EBUSY], s.errors[-ZF_EVERIFY]);
    printf("   load: GC %u (timeouts %u, writer parked %u), worker writes %u (errors %u), "
        "XIP bursts %u, display chunks %u (max gap %u us), radio %u B (max gap %u us), lockouts %u\n",
        sim_count.gc_collections, sim_count.gc_timeouts, sim_count.gc_parked_writer, load.writes,
        load.write_errors, load.xip_bursts, sim_count.display_chunks, sim_count.display_max_gap_us,
        sim_count.radio_bytes, sim_count.radio_max_gap_us, sim_count.lockouts_answered);
}

static void test_stress(void) {
    begin("both cores write under collection, display and radio load");
    busy_retries = 0;
    sim_cfg.refuse_every = 23;
    load_start();
    static uint8_t buf[2 * SECTOR];
    uint32_t ok = 0;
    uint32_t t0 = sim_now_us();
    // Run for at least 1.5 s, and on until every load source has done its
    // share, so a starved host (many runs on two CPUs) slows the test down
    // instead of failing its liveness checks. The cap only ends a hang.
    for (uint32_t k = 0; sim_now_us() - t0 < 60000000; k++) {
        if (sim_now_us() - t0 >= 1500000 && ok > 5 && load.writes > 5 && busy_retries > 0
            && sim_count.gc_collections > 10 && sim_count.gc_parked_writer > 0 && k >= 64) {
            break;
        }
        fill(buf, 2 * SECTOR, 1000 + k);
        uint32_t off = (k % 100) * 2 * SECTOR;
        if (write_retrying(ZF_PART_PRIVATE, off, buf, 2 * SECTOR) == ZF_OK
            && memcmp(sim_flash + ZF_PRIVATE_OFFSET + off, buf, 2 * SECTOR) == 0) {
            ok++;
        } else {
            CHECK(!"core 0 write");
        }
        for (int i = 0; i < 200; i++) {
            sim_psram_touch();
            sim_poll();
        }
    }
    load_stop();
    sim_cfg.refuse_every = 0;
    report("stress");
    printf("   busy refusals retried: %u\n", (unsigned)busy_retries);
    CHECK(ok > 5);
    CHECK(load.writes > 5);
    CHECK_EQ(load.write_errors, 0);
    CHECK(busy_retries > 0);
    CHECK_EQ(protocol_errors(), 0);
    CHECK(sim_count.gc_collections > 10);
    // No collection gave up on a core that was inside the service.
    CHECK_EQ(sim_count.gc_timeouts, 0);
    CHECK(sim_count.gc_parked_writer > 0);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK(s.dma_waits > 0);
    no_faults("stress");
}

// ---- littlefs settings save ----

static int bd_read(const struct lfs2_config *c, lfs2_block_t block, lfs2_off_t off, void *buf, lfs2_size_t size) {
    (void)c;
    return zf_read(ZF_PART_PRIVATE, block * SECTOR + off, buf, size) == ZF_OK ? 0 : LFS2_ERR_IO;
}

// The status of the last program or erase this block device handed to
// littlefs, and how it reports a refusal. Only core 0 uses this device, so
// a failed save is attributed to the operation that failed, not to a
// counter the other core's writes also change.
static zf_status_t bd_last;
static uint32_t bd_failed_ops, bd_failed_ops_total;
enum { BD_HONEST, BD_FALSE_SUCCESS, BD_WRONG_ERRNO };
static int bd_mode = BD_HONEST;

// A zero return must mean the bytes are on flash. littlefs validates its
// programs by reading them back and relocates on a mismatch, so a device
// that reports success for a refused write can pass a save-level check;
// this checks the claim where it is made.
static uint32_t bd_false_ok;

static bool all_erased(const uint8_t *p, uint32_t len) {
    for (uint32_t i = 0; i < len; i++) {
        if (p[i] != 0xff) {
            return false;
        }
    }
    return true;
}
static uint8_t bd_verify[SECTOR];

static int bd_result(zf_status_t st, uint32_t offset, const void *expect, uint32_t len) {
    bd_last = st;
    if (st == ZF_OK || bd_mode == BD_FALSE_SUCCESS) {
        if (len > sizeof(bd_verify) || zf_read(ZF_PART_PRIVATE, offset, bd_verify, len) != ZF_OK) {
            bd_false_ok++;
        } else if (expect != NULL ? memcmp(bd_verify, expect, len) != 0 : !all_erased(bd_verify, len)) {
            bd_false_ok++;
        }
    }
    if (st == ZF_OK) {
        return 0;
    }
    bd_failed_ops++;
    bd_failed_ops_total++;
    // Negative controls: a device that hides the refusal, or reports it as
    // something else. The contract checks must catch both.
    if (bd_mode == BD_FALSE_SUCCESS) {
        return 0;
    }
    if (bd_mode == BD_WRONG_ERRNO) {
        return LFS2_ERR_NOSPC;
    }
    return LFS2_ERR_IO;
}

static int bd_prog(const struct lfs2_config *c, lfs2_block_t block, lfs2_off_t off, const void *buf, lfs2_size_t size) {
    (void)c;
    return bd_result(zf_program(ZF_PART_PRIVATE, block * SECTOR + off, buf, size), block * SECTOR + off, buf, size);
}

static int bd_erase(const struct lfs2_config *c, lfs2_block_t block) {
    (void)c;
    return bd_result(zf_erase(ZF_PART_PRIVATE, block * SECTOR, SECTOR), block * SECTOR, NULL, SECTOR);
}

static int bd_sync(const struct lfs2_config *c) {
    (void)c;
    return 0;
}

// The vendor _boot_fat.py geometry: VfsLfs2(progsize=256) defaults.
static struct lfs2_config lfs_cfg = {
    .read = bd_read,
    .prog = bd_prog,
    .erase = bd_erase,
    .sync = bd_sync,
    .read_size = 32,
    .prog_size = 256,
    .block_size = SECTOR,
    .block_count = ZF_PRIVATE_BYTES / SECTOR,
    .block_cycles = 100,
    .cache_size = 1024,
    .lookahead_size = 32,
};

static int settings_len(uint32_t n) {
    return 200 + (int)((n * 2731u) % 9000u);
}

static void settings_text(char *out, uint32_t n) {
    int len = settings_len(n);
    int k = snprintf(out, (size_t)len + 1, "{\"foreground\":\"apps/clock\",\"worker\":\"apps/w%u\",\"seq\":%u,\"pad\":\"", n, n);
    while (k < len - 2) {
        out[k] = (char)('a' + (n + (uint32_t)k) % 26);
        k++;
    }
    out[k++] = '"';
    out[k++] = '}';
    out[k] = 0;
}

static int save(lfs2_t *lfs, const char *text) {
    lfs2_file_t f;
    int err = lfs2_file_open(lfs, &f, "settings.tmp", LFS2_O_WRONLY | LFS2_O_CREAT | LFS2_O_TRUNC);
    if (err) {
        return err;
    }
    lfs2_ssize_t w = lfs2_file_write(lfs, &f, text, (lfs2_size_t)strlen(text));
    int cerr = lfs2_file_close(lfs, &f);
    if (w < 0 || cerr) {
        return w < 0 ? (int)w : cerr;
    }
    return lfs2_rename(lfs, "settings.tmp", "settings");
}

static int load_settings(lfs2_t *lfs, char *out, size_t cap) {
    lfs2_file_t f;
    int err = lfs2_file_open(lfs, &f, "settings", LFS2_O_RDONLY);
    if (err) {
        return err;
    }
    lfs2_ssize_t r = lfs2_file_read(lfs, &f, out, (lfs2_size_t)cap - 1);
    lfs2_file_close(lfs, &f);
    if (r < 0) {
        return (int)r;
    }
    out[r] = 0;
    return 0;
}

static char text[10000], back[10000];

static char prev[10000];

// ---- a refused program or erase at every point of a save ----

static int fail_at;      // fail the n-th program or erase (1-based), 0: never
static int fail_every;   // fail every n-th program or erase, 0: never
static int bd_ops;
static bool fail_partial; // a failing program first writes its leading pages, as zf_program can

static int sweep_prog(const struct lfs2_config *c, lfs2_block_t b, lfs2_off_t o, const void *buf, lfs2_size_t n) {
    if ((fail_at && ++bd_ops == fail_at) || (fail_every && ++bd_ops % fail_every == 0)) {
        if (fail_partial && n >= 2 * ZF_PAGE_BYTES) {
            bd_prog(c, b, o, buf, (n / 2) & ~(ZF_PAGE_BYTES - 1));
        }
        return LFS2_ERR_IO;
    }
    return bd_prog(c, b, o, buf, n);
}

static int sweep_erase(const struct lfs2_config *c, lfs2_block_t b) {
    if ((fail_at && ++bd_ops == fail_at) || (fail_every && ++bd_ops % fail_every == 0)) {
        return LFS2_ERR_IO;
    }
    return bd_erase(c, b);
}

static char sweep_old[10000], sweep_new[10000];

// For every k: format, save A, then save B with the k-th program or erase
// refused. Contract: the failed save reports an error; the same mount reads
// A (or B, if the refused operation came after B's commit) whole; retrying
// B on the same mount succeeds; a remount reads B.
static void test_refusal_sweep(void) {
    begin("a refused program or erase at every point of a save");
    struct lfs2_config cfg = lfs_cfg;
    cfg.prog = sweep_prog;
    cfg.erase = sweep_erase;
    settings_text(sweep_old, 3);
    settings_text(sweep_new, 7);   // spans blocks
    for (int partial = 0; partial < 2; partial++) {
    fail_partial = partial;
    int bad = 0, points = 0, reported = 0;
    for (int k = 1; k < 400; k++) {
        sim_reset();
        sim_bind_core(0);
        lfs2_t lfs;
        fail_at = 0;
        if (lfs2_format(&lfs, &cfg) || lfs2_mount(&lfs, &cfg) || save(&lfs, sweep_old)) {
            CHECK(!"setup");
            return;
        }
        bd_ops = 0;
        fail_at = k;
        int err = save(&lfs, sweep_new);
        bool hit = bd_ops >= k;
        fail_at = 0;
        if (!hit) {
            CHECK_EQ(err, 0);
            lfs2_unmount(&lfs);
            break;  // the save needed fewer than k operations: every point done
        }
        points++;
        int lr = load_settings(&lfs, back, sizeof(back));
        bool same_ok = lr == 0 && (strcmp(back, sweep_old) == 0 || (err == 0 && strcmp(back, sweep_new) == 0));
        int rerr = save(&lfs, sweep_new);
        int lr2 = load_settings(&lfs, back, sizeof(back));
        bool retry_ok = rerr == 0 && lr2 == 0 && strcmp(back, sweep_new) == 0;
        lfs2_unmount(&lfs);
        int merr = lfs2_mount(&lfs, &cfg);
        int lr3 = merr ? merr : load_settings(&lfs, back, sizeof(back));
        bool remount_ok = merr == 0 && lr3 == 0 && strcmp(back, sweep_new) == 0;
        if (merr == 0) {
            lfs2_unmount(&lfs);
        }
        if (!same_ok || !retry_ok || !remount_ok) {
            bad++;
            if (reported++ < 6) {
                printf("   k=%d: save %d, same mount %s (%d), retry %d/%s, remount %s\n", k, err,
                    same_ok ? "ok" : "WRONG", lr, rerr, retry_ok ? "ok" : "WRONG", remount_ok ? "ok" : "WRONG");
            }
        }
    }
    printf("   %s: %d refusal points in one save, %d broke the contract\n",
        partial ? "partly programmed" : "refused whole", points, bad);
    CHECK(points >= 5);
    CHECK_EQ(bad, 0);
    }
    fail_partial = false;
}

// Refusals that recur: every n-th program or erase fails over 40 saves, and
// a retry may itself be refused. Same contract after every failure.
static void test_refusal_periodic(void) {
    begin("refusals recurring over many saves, retried on the same mount");
    struct lfs2_config cfg = lfs_cfg;
    cfg.prog = sweep_prog;
    cfg.erase = sweep_erase;
    static const int periods[] = { 3, 5, 7, 11, 23, 47, 97 };
    // Modes: 0 a refused block operation, 1 a partly programmed one,
    // 2 a unit the service refuses (pages of a program may already be in).
    for (int partial = 0; partial < 3; partial++) {
        for (unsigned pi = 0; pi < sizeof(periods) / sizeof(periods[0]); pi++) {
            sim_reset();
            sim_bind_core(0);
            fail_partial = partial == 1;
            fail_every = 0;
            fail_at = 0;
            struct lfs2_config *use = partial == 2 ? &lfs_cfg : &cfg;
            lfs2_t lfs;
            CHECK_EQ(lfs2_format(&lfs, use), 0);
            CHECK_EQ(lfs2_mount(&lfs, use), 0);
            bd_ops = 0;
            if (partial == 2) {
                sim_cfg.refuse_every = (uint32_t)periods[pi];
            } else {
                fail_every = periods[pi];
            }
            prev[0] = 0;
            int refused = 0, broken = 0, stuck = 0;
            for (uint32_t n = 0; n < 40; n++) {
                settings_text(text, n);
                int err, tries = 0;
                while ((err = save(&lfs, text)) != 0 && tries++ < 50) {
                    refused++;
                    if (n > 0 && (load_settings(&lfs, back, sizeof(back)) != 0 || strcmp(prev, back) != 0)) {
                        if (broken++ < 3) {
                            printf("   every %d%s: save %u try %d: previous settings not readable (%s)\n",
                                periods[pi], partial == 2 ? ", service" : partial ? ", partial" : "", n, tries,
                                strcmp(text, back) == 0 ? "new" : "other");
                        }
                    }
                }
                if (err) {
                    stuck++;
                    break;
                }
                if (load_settings(&lfs, back, sizeof(back)) != 0 || strcmp(text, back) != 0) {
                    broken++;
                }
                memcpy(prev, text, strlen(text) + 1);
            }
            fail_every = 0;
            sim_cfg.refuse_every = 0;
            lfs2_unmount(&lfs);
            int merr = lfs2_mount(&lfs, use);
            bool last_ok = merr == 0 && load_settings(&lfs, back, sizeof(back)) == 0 && strcmp(prev, back) == 0;
            if (merr == 0) {
                lfs2_unmount(&lfs);
            }
            printf("   every %d%s: %d refused saves, %d contract breaks, %s, remount %s\n", periods[pi],
                partial == 2 ? " (service units)" : partial ? " (partial)" : "", refused, broken, stuck ? "STUCK" : "all saved", last_ok ? "ok" : "WRONG");
            CHECK(refused > 0);
            CHECK_EQ(broken, 0);
            CHECK(last_ok);
            // Liveness: a save needs a run of accepted operations as long as
            // itself. Refusals at least that far apart let every save finish.
            if (periods[pi] >= (partial == 2 ? 47 : 23)) {
                CHECK_EQ(stuck, 0);
            }
        }
    }
    fail_partial = false;
}


// One save under the refusal contract. Returns the number of violations:
// a save that reports success must read back the new value; one that fails
// must report LFS2_ERR_IO for an operation the service refused with EBUSY,
// leave the old value readable on the same mount, and succeed when retried
// there.
static int checked_save(lfs2_t *lfs, const char *old, const char *new_text, int *refused) {
    int violations = 0;
    for (int tries = 0; tries < 50; tries++) {
        bd_failed_ops = 0;
        int err = save(lfs, new_text);
        if (err == 0) {
            // Success must mean the new value on flash, not only in this
            // mount's caches: a second mount reads it from the device.
            if (load_settings(lfs, back, sizeof(back)) != 0 || strcmp(back, new_text) != 0) {
                violations++;
            }
            lfs2_t probe;
            if (lfs2_mount(&probe, &lfs_cfg) != 0) {
                violations++;
            } else {
                if (load_settings(&probe, back, sizeof(back)) != 0 || strcmp(back, new_text) != 0) {
                    violations++;
                }
                lfs2_unmount(&probe);
            }
            return violations;
        }
        (*refused)++;
        if (err != LFS2_ERR_IO || bd_last != ZF_EBUSY) {
            violations++;
        }
        if (old != NULL && (load_settings(lfs, back, sizeof(back)) != 0 || strcmp(back, old) != 0)) {
            violations++;
        }
    }
    return violations + 1;  // never succeeded on the same mount
}

static int contract_run(int mode, int *refused) {
    sim_reset();
    sim_bind_core(0);
    bd_mode = BD_HONEST;
    lfs2_t lfs;
    int violations = 0;
    if (lfs2_format(&lfs, &lfs_cfg) || lfs2_mount(&lfs, &lfs_cfg)) {
        return 1000;
    }
    bd_mode = mode;
    sim_cfg.refuse_every = 47;
    *refused = 0;
    bd_failed_ops_total = 0;
    bd_false_ok = 0;
    prev[0] = 0;
    for (uint32_t n = 0; n < 20; n++) {
        settings_text(text, n);
        violations += checked_save(&lfs, n ? prev : NULL, text, refused);
        memcpy(prev, text, strlen(text) + 1);
    }
    sim_cfg.refuse_every = 0;
    bd_mode = BD_HONEST;
    violations += (int)bd_false_ok;
    // After a remount the last save that reported success must be there.
    lfs2_unmount(&lfs);
    if (lfs2_mount(&lfs, &lfs_cfg) != 0 || load_settings(&lfs, back, sizeof(back)) != 0 || strcmp(back, prev) != 0) {
        violations++;
    } else {
        lfs2_unmount(&lfs);
    }
    return violations;
}

static void test_contract_controls(void) {
    begin("the refusal contract checker, with negative controls");
    int refused;
    uint32_t hidden;
    int v = contract_run(BD_HONEST, &refused);
    printf("   honest device: %d refused saves, %d violations\n", refused, v);
    CHECK(refused > 0);
    CHECK_EQ(v, 0);
    v = contract_run(BD_FALSE_SUCCESS, &refused);
    hidden = bd_failed_ops_total;
    printf("   device reporting success for %u refused operations: %d violations\n", (unsigned)hidden, v);
    CHECK(hidden > 0);
    CHECK(v > 0);
    v = contract_run(BD_WRONG_ERRNO, &refused);
    printf("   device reporting refusals as LFS2_ERR_NOSPC: %d refused saves, %d violations\n", refused, v);
    CHECK(refused > 0);
    CHECK(v > 0);
}

static void test_live_save(void) {
    begin("littlefs settings save under display, allocation and download load");
    lfs2_t lfs;
    CHECK_EQ(lfs2_format(&lfs, &lfs_cfg), 0);
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    busy_retries = 0;
    bd_false_ok = 0;
    bd_mode = BD_HONEST;
    uint32_t refused_saves = 0;
    // Every 97th park is refused, as if the other core stayed masked past
    // the timeout: some saves fail with EBUSY on every host, and each save
    // still has room to finish (test_refusal_periodic shows what happens
    // when refusals come faster than a save's units).
    sim_cfg.refuse_every = 97;
    load_start();
    uint32_t load_began = sim_now_us();
    uint32_t saves = 0, worst_us = 0;
    prev[0] = 0;
    for (uint32_t n = 0; n < 40; n++) {
        settings_text(text, n);
        uint32_t t0 = sim_now_us();
        int err;
        uint32_t tries = 0;
        // The contract of a refused save: the previous settings still read
        // back on the same mount, and retrying the save on the same mount
        // succeeds.
        while ((err = save(&lfs, text)) != 0 && tries < 50) {
            // The failing operation itself was refused with EBUSY.
            CHECK_EQ(err, LFS2_ERR_IO);
            CHECK_EQ(bd_last, ZF_EBUSY);
            if (n > 0) {
                CHECK_EQ(load_settings(&lfs, back, sizeof(back)), 0);
                CHECK(strcmp(prev, back) == 0);
            }
            refused_saves++;
            tries++;
        }
        uint32_t took = sim_now_us() - t0;
        worst_us = took > worst_us ? took : worst_us;
        CHECK_EQ(err, 0);
        if (err != 0) {
            break;
        }
        // A save that returned 0 holds the new value, on this mount and on
        // flash as a second mount reads it.
        CHECK_EQ(load_settings(&lfs, back, sizeof(back)), 0);
        CHECK(strcmp(text, back) == 0);
        lfs2_t probe;
        CHECK_EQ(lfs2_mount(&probe, &lfs_cfg), 0);
        CHECK_EQ(load_settings(&probe, back, sizeof(back)), 0);
        CHECK(strcmp(text, back) == 0);
        CHECK_EQ(lfs2_unmount(&probe), 0);
        memcpy(prev, text, strlen(text) + 1);
        saves++;
        // Foreground work between saves.
        for (int i = 0; i < 500; i++) {
            sim_psram_touch();
            sim_poll();
        }
    }
    // Keep the load running for at least a second of wall time, so every
    // load source has run however fast the host saved.
    while (sim_now_us() - load_began < 1000000) {
        sim_psram_touch();
        sim_poll();
    }
    load_stop();
    sim_cfg.refuse_every = 0;
    CHECK_EQ(lfs2_unmount(&lfs), 0);
    printf("   %u saves of 200..9200 bytes, slowest %u us, %u refused with EBUSY and retried on the same mount\n",
        saves, worst_us, refused_saves);
    report("live save");
    // A fresh mount, as after a reboot, sees the last save.
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    CHECK_EQ(load_settings(&lfs, back, sizeof(back)), 0);
    settings_text(text, 39);
    CHECK(strcmp(text, back) == 0);
    CHECK_EQ(lfs2_unmount(&lfs), 0);
    CHECK_EQ(saves, 40);
    CHECK(refused_saves > 0);
    // Every program and erase that reported success left its bytes.
    CHECK_EQ(bd_false_ok, 0);
    CHECK_EQ(protocol_errors(), 0);
    // Every load source ran; the rates depend on the host.
    CHECK(sim_count.gc_collections > 0);
    CHECK_EQ(sim_count.gc_timeouts, 0);
    CHECK(sim_count.display_chunks > 0);
    CHECK(sim_count.radio_bytes > 0);
    CHECK(load.xip_bursts > 0);
    CHECK(load.writes > 0);
    CHECK_EQ(load.write_errors, 0);
    no_faults("live save");
}

static void test_interrupted_save(void) {
    begin("a save the service refuses leaves the previous settings");
    lfs2_t lfs;
    CHECK_EQ(lfs2_format(&lfs, &lfs_cfg), 0);
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    settings_text(text, 1);
    CHECK_EQ(save(&lfs, text), 0);
    // The other core runs, but cannot be parked for a while.
    peer_t p;
    pthread_t t;
    start_peer(&p, &t, 1, PEER_POLL);
    settings_text(back, 2);
    // The data goes out while the file is written; the commit that would
    // make it visible needs one more unit, and that unit cannot park core 1.
    lfs2_file_t f;
    CHECK_EQ(lfs2_file_open(&lfs, &f, "settings.tmp", LFS2_O_WRONLY | LFS2_O_CREAT | LFS2_O_TRUNC), 0);
    CHECK_EQ(lfs2_file_write(&lfs, &f, back, (lfs2_size_t)strlen(back)), (lfs2_ssize_t)strlen(back));
    sim_cfg.refuse_lockouts = 1;
    int cerr = lfs2_file_close(&lfs, &f);
    int rerr = cerr ? cerr : lfs2_rename(&lfs, "settings.tmp", "settings");
    // The failing call failed because its last device operation was
    // refused with EBUSY, and littlefs reported it as an I/O error.
    zf_status_t failed_with = bd_last;
    sim_cfg.refuse_lockouts = 0;
    int refused = cerr != 0 || rerr != 0;
    printf("   refused unit: close %d, rename %d\n", cerr, rerr);
    stop_peer(&p, t);
    CHECK(refused);
    CHECK_EQ(cerr ? cerr : rerr, LFS2_ERR_IO);
    CHECK_EQ(failed_with, ZF_EBUSY);
    lfs2_unmount(&lfs);
    // After the failed save: remount and read the earlier settings.
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    char got[10000];
    CHECK_EQ(load_settings(&lfs, got, sizeof(got)), 0);
    CHECK(strcmp(got, text) == 0);
    // And the next save goes through.
    CHECK_EQ(save(&lfs, back), 0);
    CHECK_EQ(load_settings(&lfs, got, sizeof(got)), 0);
    CHECK(strcmp(got, back) == 0);
    CHECK_EQ(lfs2_unmount(&lfs), 0);
    no_faults("interrupted save");
}

// A raw block device over the whole vendor LittleFS range, without the
// service, to recreate what a stock 3.1.1 badge has on flash.
static int raw_read(const struct lfs2_config *c, lfs2_block_t b, lfs2_off_t o, void *buf, lfs2_size_t n) {
    (void)c;
    memcpy(buf, sim_flash + ZF_PRIVATE_OFFSET + b * SECTOR + o, n);
    return 0;
}
static int raw_prog(const struct lfs2_config *c, lfs2_block_t b, lfs2_off_t o, const void *buf, lfs2_size_t n) {
    (void)c;
    memcpy(sim_flash + ZF_PRIVATE_OFFSET + b * SECTOR + o, buf, n);
    return 0;
}
static int raw_erase(const struct lfs2_config *c, lfs2_block_t b) {
    (void)c;
    memset(sim_flash + ZF_PRIVATE_OFFSET + b * SECTOR, 0xff, SECTOR);
    return 0;
}

static void test_vendor_lfs_migration(void) {
    begin("a vendor 1 MiB LittleFS does not mount as the private partition");
    struct lfs2_config vendor = lfs_cfg;
    vendor.read = raw_read;
    vendor.prog = raw_prog;
    vendor.erase = raw_erase;
    vendor.block_count = 256;
    lfs2_t lfs;
    CHECK_EQ(lfs2_format(&lfs, &vendor), 0);
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), LFS2_ERR_INVAL);
    printf("   254-block mount of a 256-block volume: LFS2_ERR_INVAL, so the S02 boot formats it\n");
}

// ---- block-device bounds (rp2.Flash and USB disk mode) ----

static void test_bounds(void) {
    begin("rp2.Flash window and access bounds");
    const uint32_t total = ZF_STORAGE_BYTES;
    uint32_t s, l, off;
    CHECK(zf_bdev_window(total, -1, -1, &s, &l) && s == 0 && l == total);
    CHECK(zf_bdev_window(total, 0, (intptr_t)total, &s, &l) && l == total);
    CHECK(zf_bdev_window(total, (intptr_t)total - SECTOR, -1, &s, &l) && l == SECTOR);
    CHECK(zf_bdev_window(total, (intptr_t)total - SECTOR, SECTOR, &s, &l));
    // One sector past the end, oversize aligned lengths, values that wrap a
    // 32-bit sum, negative and unaligned arguments.
    CHECK(!zf_bdev_window(total, (intptr_t)total - SECTOR, 2 * SECTOR, &s, &l));
    CHECK(!zf_bdev_window(total, (intptr_t)total, -1, &s, &l));
    CHECK(!zf_bdev_window(total, SECTOR, (intptr_t)total, &s, &l));
    CHECK(!zf_bdev_window(total, SECTOR, (intptr_t)0x7ffff000, &s, &l));
    CHECK(!zf_bdev_window(total, (intptr_t)0x7ffff000, SECTOR, &s, &l));
    CHECK(!zf_bdev_window(total, SECTOR, (intptr_t)(0x100000000ull - SECTOR), &s, &l) || sizeof(intptr_t) == 4);
    CHECK(!zf_bdev_window(total, -2, -1, &s, &l));
    CHECK(!zf_bdev_window(total, 0, -2, &s, &l));
    CHECK(!zf_bdev_window(total, 0, 0, &s, &l));
    CHECK(!zf_bdev_window(total, 256, SECTOR, &s, &l));
    CHECK(!zf_bdev_window(total, 0, SECTOR + 256, &s, &l));

    const uint32_t size = 8 * SECTOR;
    CHECK(zf_bdev_access(size, 0, 0, size, &off) && off == 0);
    CHECK(zf_bdev_access(size, 7, 0, SECTOR, &off) && off == 7 * SECTOR);
    CHECK(zf_bdev_access(size, 7, SECTOR - 16, 16, &off) && off == 8 * SECTOR - 16);
    CHECK(zf_bdev_access(size, 7, SECTOR, 0, &off));            // empty access at the exact end
    CHECK(!zf_bdev_access(size, 7, SECTOR - 16, 17, &off));     // one byte past the end
    CHECK(!zf_bdev_access(size, 7, 0, 2 * SECTOR, &off));       // straddles the end
    CHECK(!zf_bdev_access(size, 8, 0, 1, &off));
    CHECK(!zf_bdev_access(size, 0, 0, size + SECTOR, &off));    // oversize aligned
    CHECK(!zf_bdev_access(size, 0x100000, 0, SECTOR, &off));    // block * 4096 wraps 32 bits
    CHECK(!zf_bdev_access(size, 0, (intptr_t)size + 1, 0, &off));
    CHECK(!zf_bdev_access(size, -1, 0, 1, &off));
    CHECK(!zf_bdev_access(size, 0, -1, 1, &off));
    CHECK(!zf_bdev_access(size, 1, 0, (size_t)-1, &off));
    CHECK_EQ(zf_errno(ZF_EBUSY), 16);
    CHECK_EQ(zf_errno(ZF_EROFS), 30);
    CHECK_EQ(zf_errno(ZF_ERANGE), 22);
    CHECK_EQ(zf_errno(ZF_EVERIFY), 5);
}

// TinyUSB's handling of the WRITE10 return in the pinned tree: a negative
// value fails the command, 0 calls back with the same arguments.
static int32_t tinyusb_write10(zf_msc_retry_t *r, uint32_t lba, const uint8_t *buf, uint32_t size,
    uint32_t *calls, zf_sense_t *sense) {
    *calls = 0;
    zf_msc_new_command(r);  // the CBW
    for (;;) {
        int32_t ret = zf_msc_write(r, lba, 0, buf, size, sense);
        (*calls)++;
        if (ret != 0 || *calls > 100) {
            return ret;
        }
    }
}

static void test_msc(void) {
    begin("USB disk mode bounds");
    static uint8_t buf[2 * SECTOR];
    fill(buf, sizeof(buf), 77);
    zf_msc_retry_t r = { 0 };
    zf_sense_t sense;
    const uint32_t blocks = ZF_PUBLIC_BYTES / SECTOR;
    CHECK_EQ(zf_msc_write(&r, blocks - 1, 0, buf, SECTOR, &sense), SECTOR);
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + (blocks - 1) * SECTOR, buf, SECTOR) == 0);
    CHECK_EQ(zf_msc_write(&r, blocks - 1, 0, buf, 2 * SECTOR, &sense), -1);  // straddles the last block
    CHECK_EQ(sense, ZF_SENSE_RANGE);
    CHECK_EQ(zf_msc_write(&r, blocks, 0, buf, SECTOR, &sense), -1);
    CHECK_EQ(zf_msc_write(&r, 0xffffffffu, 0, buf, SECTOR, &sense), -1);
    CHECK_EQ(zf_msc_write(&r, 0, 256, buf, SECTOR, &sense), -1);
    CHECK_EQ(zf_msc_write(&r, 0, 0, buf, 512, &sense), -1);
    CHECK_EQ(zf_msc_read(blocks - 1, 0, buf, 2 * SECTOR, &sense), -1);
    CHECK_EQ(zf_msc_read(blocks - 1, 0, buf, SECTOR, &sense), SECTOR);
    CHECK(all_ff(ZF_PRIVATE_OFFSET, ZF_PRIVATE_BYTES));

    peer_t p;
    pthread_t t;
    start_peer(&p, &t, 1, PEER_POLL);
    static const struct {
        const char *what;
        uint32_t allow, refuse;
        uint32_t calls, erases;
        bool touched;
    } cases[] = {
        // Units per sector: 1 erase, then 16 page programs.
        { "busy before the erase", 0, 1, 2, 1, false },
        { "busy right after the erase", 1, 1, 2, 2, true },
        { "busy in the middle of programming", 9, 1, 2, 2, true },
        { "busy on the last page", 16, 1, 2, 2, true },
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        printf("-- %s\n", cases[i].what);
        memset(&r, 0, sizeof(r));
        fill(buf, SECTOR, 100 + i);
        sim_cfg.allow_lockouts = cases[i].allow;
        sim_cfg.refuse_lockouts = cases[i].refuse;
        uint32_t calls;
        zf_stats_t before, after;
        zf_get_stats(&before);
        int32_t ret = tinyusb_write10(&r, 40, buf, SECTOR, &calls, &sense);
        zf_get_stats(&after);
        CHECK_EQ(ret, SECTOR);
        CHECK_EQ(calls, cases[i].calls);
        CHECK_EQ(after.erased_sectors - before.erased_sectors, cases[i].erases);
        CHECK_EQ(r.retried_touched, cases[i].touched ? 1 : 0);
        CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + 40 * SECTOR, buf, SECTOR) == 0);
    }

    printf("-- a write that keeps failing after its erase gives up\n");
    memset(&r, 0, sizeof(r));
    fill(buf, SECTOR, 999);
    zf_stats_t before, after;
    zf_get_stats(&before);
    uint32_t calls = 0;
    int32_t ret;
    zf_msc_new_command(&r);
    do {
        // Every attempt erases, then cannot park core 1 for its first page.
        sim_cfg.allow_lockouts = 1;
        sim_cfg.refuse_lockouts = 1;
        ret = zf_msc_write(&r, 41, 0, buf, SECTOR, &sense);
        calls++;
    } while (ret == 0 && calls < 100);
    zf_get_stats(&after);
    CHECK_EQ(ret, -1);
    CHECK_EQ(sense, ZF_SENSE_WRITE_ERROR);
    CHECK_EQ(calls, ZF_MSC_BUSY_RETRIES);
    CHECK_EQ(after.erased_sectors - before.erased_sectors, ZF_MSC_BUSY_RETRIES);
    CHECK_EQ(r.gave_up, 1);
    // The counter is per command: the next write starts afresh.
    sim_cfg.allow_lockouts = 0;
    sim_cfg.refuse_lockouts = 0;
    zf_msc_new_command(&r);
    CHECK_EQ(zf_msc_write(&r, 41, 0, buf, SECTOR, &sense), SECTOR);

    printf("-- zf_write_ex progress across sectors\n");
    fill(pattern, 3 * SECTOR, 5);
    uint32_t done;
    bool touched;
    sim_cfg.allow_lockouts = 17;   // first sector complete
    sim_cfg.refuse_lockouts = 1;   // second sector's erase refused
    CHECK_EQ(zf_write_ex(ZF_PART_PUBLIC, 50 * SECTOR, pattern, 3 * SECTOR, &done, &touched), ZF_EBUSY);
    CHECK_EQ(done, SECTOR);
    CHECK(!touched);
    sim_cfg.allow_lockouts = 17 + 3;  // second sector erased, two pages
    sim_cfg.refuse_lockouts = 1;
    CHECK_EQ(zf_write_ex(ZF_PART_PUBLIC, 50 * SECTOR, pattern, 3 * SECTOR, &done, &touched), ZF_EBUSY);
    CHECK_EQ(done, SECTOR);
    CHECK(touched);
    sim_cfg.allow_lockouts = 0;
    sim_cfg.refuse_lockouts = 0;
    CHECK_EQ(zf_write_ex(ZF_PART_PUBLIC, 50 * SECTOR, pattern, 3 * SECTOR, &done, &touched), ZF_OK);
    CHECK_EQ(done, 3 * SECTOR);
    CHECK(!touched);
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + 50 * SECTOR, pattern, 3 * SECTOR) == 0);
    stop_peer(&p, t);
    no_faults("msc");
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    test_layout();
    test_validation();
    test_operations();
    test_context();
    test_parking();
    test_dma_rule();
    test_dma_model();
    checks += model_checks;
    failures += model_failures;
    test_dma_wait();
    test_stats_lock();
    test_stats_concurrency();
    test_qmi();
    test_verify();
    test_clients();
    test_bounds();
    test_msc();
    test_stress();
    test_refusal_sweep();
    test_refusal_periodic();
    test_contract_controls();
    test_live_save();
    test_interrupted_save();
    test_vendor_lfs_migration();
    printf("%d checks, %d failed\n", checks, failures);
    if (failures) {
        return 1;
    }
    printf("host_flash: ok\n");
    return 0;
}
