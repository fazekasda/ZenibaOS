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

static void test_dma_rule(void) {
    begin("DMA hazard rule");
    zf_dma_channel_t ch[ZF_DMA_CHANNELS];
    memset(ch, 0, sizeof(ch));
    // Idle channels pointing at flash do not matter.
    ch[0] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN, FLASH_ADDR, PIO_TXF };
    CHECK_EQ(zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, 0), 0);
    // Busy SRAM to peripheral, and peripheral to SRAM: fine.
    ch[1] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (1u << ZF_DMA_CTRL_CHAIN_LSB), SRAM_ADDR, PIO_TXF };
    ch[2] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (2u << ZF_DMA_CTRL_CHAIN_LSB), PIO_TXF, SRAM_ADDR };
    CHECK_EQ(zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, 0), 0);
    // Busy reads from flash, writes to PSRAM, boundaries.
    ch[3] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (3u << ZF_DMA_CTRL_CHAIN_LSB), FLASH_ADDR, SRAM_ADDR };
    ch[4] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (4u << ZF_DMA_CTRL_CHAIN_LSB), SRAM_ADDR, PSRAM_ADDR };
    ch[5] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (5u << ZF_DMA_CTRL_CHAIN_LSB), 0x1fffffffu, PIO_TXF };
    ch[6] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (6u << ZF_DMA_CTRL_CHAIN_LSB), 0x20000000u, 0x0fffffffu };
    CHECK_EQ(zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, 0), (1u << 3) | (1u << 4) | (1u << 5));
    memset(ch, 0, sizeof(ch));
    // A busy SRAM channel chains to an enabled idle flash reader, which
    // chains on to a PSRAM writer: both followers matter.
    ch[7] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | ZF_DMA_CTRL_BUSY | (8u << ZF_DMA_CTRL_CHAIN_LSB), SRAM_ADDR, PIO_TXF };
    ch[8] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | (9u << ZF_DMA_CTRL_CHAIN_LSB), FLASH_ADDR, PIO_TXF };
    ch[9] = (zf_dma_channel_t){ ZF_DMA_CTRL_EN | (7u << ZF_DMA_CTRL_CHAIN_LSB), SRAM_ADDR, PSRAM_ADDR };
    CHECK_EQ(zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, 0), (1u << 8) | (1u << 9));
    // A disabled follower never starts.
    ch[8].ctrl &= ~ZF_DMA_CTRL_EN;
    CHECK_EQ(zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, 0), 0);
    // ... unless the service disabled it itself: a gated follower counts.
    CHECK_EQ(zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, 1u << 8), (1u << 8) | (1u << 9));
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
    sim_dma_abort_all();

    begin("SRAM DMA keeps running, its flash follower is waited for");
    sim_dma_config(1, SRAM_ADDR, PIO_TXF, 10000000, -1, true);  // display, never idle
    sim_dma_trigger(1);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_waits, 0);
    sim_dma_config(2, SRAM_ADDR, PIO_TXF, 3000, 3, true);
    sim_dma_config(3, FLASH_ADDR, PIO_TXF, 2000, -1, true);
    sim_dma_trigger(2);
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, SECTOR, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_waits, 1);
    CHECK(s.dma_wait_max_us >= 4000);
    CHECK(!sim_dma_busy(2) && !sim_dma_busy(3));
    sim_dma_abort_all();
    no_faults("dma chain");

    begin("a chain handoff between two register reads");
    // Channel 9 (SRAM to PIO) chains to channel 3, an armed flash reader.
    // Right after channel 3 is read idle, 9 finishes and starts 3; then 9
    // reads idle too. One pass sees nothing running; the second disagrees.
    sim_dma_config(9, SRAM_ADDR, PIO_TXF, 10000000, 3, true);
    sim_dma_config(3, FLASH_ADDR, PIO_TXF, 3000, -1, true);
    sim_dma_trigger(9);
    sim_dma_handoff(3, 9);
    CHECK(zf_port_xip_dma_busy());
    CHECK(sim_dma_busy(3) && !sim_dma_busy(9));
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK(s.dma_waits >= 1);
    sim_dma_abort_all();
    no_faults("dma handoff");

    begin("SRAM channels restarting all the time do not hold up a write");
    // Display and radio channels: SRAM to PIO, chaining nowhere. Their busy
    // bits never agree between two passes, and need not.
    // (A duration that never runs out: only the churn moves the busy bits.)
    sim_dma_config(0, SRAM_ADDR, PIO_TXF, 100000000, -1, true);
    sim_dma_config(1, PIO_TXF, SRAM_ADDR, 100000000, -1, true);
    sim_dma_churn(0x3);
    CHECK(!zf_port_xip_dma_busy());
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    // A churning channel that chains to an armed flash reader is relevant.
    sim_dma_config(1, PIO_TXF, SRAM_ADDR, 100000000, 2, true);
    sim_dma_config(2, FLASH_ADDR, PIO_TXF, 80, -1, true);
    CHECK(zf_port_xip_dma_busy());
    sim_dma_churn(0);
    sim_dma_abort_all();
    sim_dma_config(1, PIO_TXF, SRAM_ADDR, 80, -1, true);
    no_faults("dma churn");

    begin("an armed flash channel is gated for the operation");
    // Armed like an rp2.DMA object pointing at flash, and triggered by
    // something outside the model in the middle of every operation.
    sim_dma_config(5, FLASH_ADDR, PIO_TXF, 500, -1, true);
    sim_cfg.trigger_during_op = 6;
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_gated_units, s.critical_sections);
    CHECK(!sim_dma_busy(5));
    CHECK(sim_dma_ctrl(5) & ZF_DMA_CTRL_EN);
    sim_cfg.trigger_during_op = 0;
    no_faults("dma gate");

    begin("hazard appears after masking");
    sim_inject_masked_dma_hazard();
    CHECK_EQ(zf_write(ZF_PART_PRIVATE, 0, pattern, SECTOR), ZF_OK);
    zf_get_stats(&s);
    CHECK_EQ(s.dma_rechecks, 1);
    CHECK_EQ(s.critical_sections, 1 + SECTOR / ZF_PROGRAM_CHUNK);
    CHECK(memcmp(sim_flash + ZF_PRIVATE_OFFSET, pattern, SECTOR) == 0);
    no_faults("dma recheck");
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
            sim_dma_config(3, SRAM_ADDR, PIO_TXF, 300, 4, true);
            sim_dma_config(4, FLASH_ADDR, PIO_TXF, 400, -1, true);
            sim_dma_trigger(3);
            load.xip_bursts++;
            next_xip = now + 7000;
        }
        if ((int32_t)(now - next_write) >= 0) {
            fill(buf, SECTOR, k);
            uint32_t sector = 64 + (k % 32);
            zf_status_t st = zf_write(ZF_PART_PUBLIC, sector * SECTOR, buf, SECTOR);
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
    printf("   load: GC %u (timeouts %u, writer parked %u), worker writes %u (errors %u), "
        "XIP bursts %u, display chunks %u (max gap %u us), radio %u B (max gap %u us), lockouts %u\n",
        sim_count.gc_collections, sim_count.gc_timeouts, sim_count.gc_parked_writer, load.writes,
        load.write_errors, load.xip_bursts, sim_count.display_chunks, sim_count.display_max_gap_us,
        sim_count.radio_bytes, sim_count.radio_max_gap_us, sim_count.lockouts_answered);
}

static void test_stress(void) {
    begin("both cores write under collection, display and radio load");
    load_start();
    static uint8_t buf[2 * SECTOR];
    uint32_t ok = 0;
    uint32_t t0 = sim_now_us();
    for (uint32_t k = 0; sim_now_us() - t0 < 1500000; k++) {
        fill(buf, 2 * SECTOR, 1000 + k);
        uint32_t off = (k % 100) * 2 * SECTOR;
        if (zf_write(ZF_PART_PRIVATE, off, buf, 2 * SECTOR) == ZF_OK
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
    report("stress");
    CHECK(ok > 5);
    CHECK(load.writes > 5);
    CHECK_EQ(load.write_errors, 0);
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

static int bd_prog(const struct lfs2_config *c, lfs2_block_t block, lfs2_off_t off, const void *buf, lfs2_size_t size) {
    (void)c;
    return zf_program(ZF_PART_PRIVATE, block * SECTOR + off, buf, size) == ZF_OK ? 0 : LFS2_ERR_IO;
}

static int bd_erase(const struct lfs2_config *c, lfs2_block_t block) {
    (void)c;
    return zf_erase(ZF_PART_PRIVATE, block * SECTOR, SECTOR) == ZF_OK ? 0 : LFS2_ERR_IO;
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

static void test_live_save(void) {
    begin("littlefs settings save under display, allocation and download load");
    lfs2_t lfs;
    CHECK_EQ(lfs2_format(&lfs, &lfs_cfg), 0);
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    load_start();
    uint32_t load_began = sim_now_us();
    uint32_t saves = 0, worst_us = 0;
    for (uint32_t n = 0; n < 40; n++) {
        settings_text(text, n);
        uint32_t t0 = sim_now_us();
        int err = save(&lfs, text);
        uint32_t took = sim_now_us() - t0;
        worst_us = took > worst_us ? took : worst_us;
        CHECK_EQ(err, 0);
        CHECK_EQ(load_settings(&lfs, back, sizeof(back)), 0);
        CHECK(strcmp(text, back) == 0);
        saves += err == 0;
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
    CHECK_EQ(lfs2_unmount(&lfs), 0);
    printf("   %u saves of 200..9200 bytes, slowest %u us\n", saves, worst_us);
    report("live save");
    // A fresh mount, as after a reboot, sees the last save.
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    CHECK_EQ(load_settings(&lfs, back, sizeof(back)), 0);
    settings_text(text, 39);
    CHECK(strcmp(text, back) == 0);
    CHECK_EQ(lfs2_unmount(&lfs), 0);
    // Every load source ran; the rates depend on the host.
    CHECK(sim_count.gc_collections > 0);
    CHECK_EQ(sim_count.gc_timeouts, 0);
    CHECK(sim_count.display_chunks > 0);
    CHECK(sim_count.radio_bytes > 0);
    CHECK(load.xip_bursts > 0);
    CHECK(load.writes > 0);
    CHECK_EQ(load.write_errors, 0);
    no_faults("live save");
    zf_stats_t s;
    zf_get_stats(&s);
    // Every unit stalled the other core, the display and the radio for at
    // most one operation plus the scheduling noise of the host.
    CHECK(s.stall_max_us < sim_cfg.erase_us + 100000);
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
    sim_cfg.refuse_lockouts = 0;
    int refused = cerr != 0 || rerr != 0;
    printf("   refused unit: close %d, rename %d\n", cerr, rerr);
    stop_peer(&p, t);
    CHECK(refused);
    lfs2_unmount(&lfs);
    // After the failed save: remount and read the earlier settings.
    CHECK_EQ(lfs2_mount(&lfs, &lfs_cfg), 0);
    char got[10000];
    CHECK_EQ(load_settings(&lfs, got, sizeof(got)), 0);
    CHECK(strcmp(got, text) == 0);
    zf_stats_t s;
    zf_get_stats(&s);
    CHECK(s.errors[-ZF_EBUSY] >= 1);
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
    // The counter is per request: the next write starts afresh.
    sim_cfg.allow_lockouts = 0;
    sim_cfg.refuse_lockouts = 0;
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
    test_dma_wait();
    test_qmi();
    test_verify();
    test_clients();
    test_bounds();
    test_msc();
    test_stress();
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
