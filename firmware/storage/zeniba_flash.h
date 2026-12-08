// SPDX-License-Identifier: Apache-2.0
//
// ZenibaOS flash service (task S02): the only code that erases or programs
// flash in a V1 image.
//
// Every mutation names a partition and an offset inside it. The service
// rejects anything that is misaligned, leaves the partition, or targets a
// read-only partition, before it touches hardware. For each unit of work
// (one 4 KiB erase or one 256-byte program) it:
//
//   1. copies the source bytes into a static SRAM staging buffer, with
//      interrupts enabled, so the source may live in PSRAM or flash;
//   2. asks the registered clients to stop DMA that reads or writes
//      XIP or PSRAM, and waits until no DMA channel does so;
//   3. parks the other core in RAM code with its interrupts masked (the SDK
//      lockout the P04 collector already coexists with), masks this core's
//      interrupts and checks the DMA channels again;
//   4. saves the QMI registers, runs the SDK erase or program, restores the
//      flash (M0) timing and the PSRAM (M1) window, and only then unmasks
//      and releases the other core;
//   5. resumes the clients and compares the flash contents with what it
//      wrote.
//
// So the longest time either core, the radio or the display waits on the
// flash is one sector erase or one page program, plus the restore. The
// service never runs Python, never allocates and never holds a lock while a
// client callback runs Python.
//
// Calling rules:
//   * Call from thread mode with interrupts enabled, on either core. Calls
//     from an interrupt handler, with interrupts masked, or re-entered on a
//     core that already holds the service fail with ZF_ECONTEXT or
//     ZF_EBUSY. Nothing is written in either case.
//   * Lock order: the loader's files mutex, then this service. The service
//     takes no other lock and never waits for the GC mutex. A collection may
//     park a core that waits for, or holds, the service.
//   * Blocking: each call waits at most ZF_LOCK_TIMEOUT_US for the service,
//     and each unit at most ZF_QUIESCE_TIMEOUT_US for DMA and
//     ZF_PARK_TIMEOUT_US for the other core. A timeout returns ZF_EBUSY
//     with every earlier unit of the call complete and verified.
//
// docs/storage.md lists the guarantees, the measured budgets and what still
// needs hardware evidence.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "zeniba_layout.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    ZF_PART_FIRMWARE = 0,
    ZF_PART_RECOVERY = 1,
    ZF_PART_PUBLIC = 2,
    ZF_PART_PRIVATE = 3,
    ZF_PART_RESERVED = 4,
    ZF_PART_COUNT = 5,
} zf_part_t;

typedef enum {
    ZF_OK = 0,
    ZF_EINVAL = -1,     // misaligned offset or length, zero length, NULL source
    ZF_ERANGE = -2,     // outside the partition, or straddles two partitions
    ZF_EROFS = -3,      // the partition is read-only to the service
    ZF_EBUSY = -4,      // service, DMA or the other core did not become free in time
    ZF_ECONTEXT = -5,   // interrupt handler, interrupts masked, or service not started
    ZF_EVERIFY = -6,    // flash does not read back what was written
    ZF_ECLIENT = -7,    // a client refused to quiesce
} zf_status_t;

#define ZF_STATUS_COUNT 8

typedef struct {
    const char *name;
    uint32_t offset;    // from the start of flash
    uint32_t bytes;
    bool writable;      // through this service
} zf_partition_t;

// Timeouts. The host tests shorten them; the image uses these values.
// How long a call waits for another core's mutation to finish.
#ifndef ZF_LOCK_TIMEOUT_US
#define ZF_LOCK_TIMEOUT_US 2000000u
#endif
// How long one unit waits for clients and XIP/PSRAM DMA to stop.
#ifndef ZF_QUIESCE_TIMEOUT_US
#define ZF_QUIESCE_TIMEOUT_US 50000u
#endif
// How long one unit waits for the other core to park. Longer than the P04
// collector's 250 ms park timeout plus a collection, because a collecting
// core masks its interrupts and answers only after it has finished.
#ifndef ZF_PARK_TIMEOUT_US
#define ZF_PARK_TIMEOUT_US 500000u
#endif
// Program granularity: one critical section per flash page.
#define ZF_PROGRAM_CHUNK ZF_PAGE_BYTES
// Registered clients.
#define ZF_MAX_CLIENTS 4
// DMA verdicts (zf_dma_verdict_t in zeniba_flash_dma.h, safe included).
#define ZF_DMA_VERDICTS 5

// A driver whose DMA may read or write XIP or PSRAM while the service runs.
// quiesce() runs with interrupts enabled before each unit, on the calling
// core. It returns true once the client starts no such DMA until resume(),
// waiting at most until zf_now_us() reaches deadline_us. resume() runs after
// the unit, also with interrupts enabled. Neither may call the service, run
// Python or take a lock the caller of the service might hold.
typedef struct {
    const char *name;
    bool (*quiesce)(void *ctx, uint32_t deadline_us);
    void (*resume)(void *ctx);
    void *ctx;
} zf_client_t;

typedef struct {
    uint32_t calls;              // mutation calls accepted after validation
    uint32_t erased_sectors;
    uint32_t programmed_pages;
    uint32_t critical_sections;  // units that ran with both cores held
    uint32_t stall_max_us;       // longest masked section: park ack to release
    uint32_t stall_last_us;
    uint64_t stall_total_us;
    uint32_t park_max_us;        // longest wait for the other core to park
    uint32_t parks_skipped;      // units with no other core to park
    uint32_t dma_waits;          // units that waited for XIP/PSRAM DMA
    uint32_t dma_wait_max_us;
    uint32_t dma_rechecks;       // DMA rule failed after masking, unit retried
    uint32_t dma_refusals[5];    // calls refused for DMA, by zf_dma_verdict_t (0 unused):
                                 // busy, chained, reprogram, unguarded
    uint32_t dma_last_offender;  // channels behind the last DMA refusal
    uint32_t qmi_repairs;        // PSRAM window registers rewritten after an operation
    uint32_t staged_bytes;
    uint32_t stack_peak_bytes;   // deepest use of the SRAM service stack (0 on the host)
    uint32_t dma_guarded;        // 1 if the DMA master cannot access the DMA registers
    uint32_t errors[ZF_STATUS_COUNT]; // by -status; errors[0] unused
    int32_t last_error;
} zf_stats_t;

// Clears the statistics and the client table. The device needs no call:
// the lock and the stack are statically initialised, so the boot filesystem
// mount can write before any module runs. Host tests call it between cases.
void zf_init(void);

const zf_partition_t *zf_partition(zf_part_t part);

// Maps an absolute flash range to its partition and the offset inside it.
// ZF_ERANGE if the range leaves flash or straddles two partitions.
zf_status_t zf_resolve(uint32_t flash_offset, uint32_t len, zf_part_t *part, uint32_t *offset);

// Erases whole sectors: offset and len multiples of ZF_SECTOR_BYTES.
zf_status_t zf_erase(zf_part_t part, uint32_t offset, uint32_t len);

// Programs whole pages: offset and len multiples of ZF_PAGE_BYTES. The
// target must be erased; the service verifies the result, so programming
// over old data fails with ZF_EVERIFY unless it only clears bits.
zf_status_t zf_program(zf_part_t part, uint32_t offset, const void *src, uint32_t len);

// Replaces whole sectors: for each sector, erase, then program it from src.
// What a block device write (littlefs, FAT, USB disk mode) needs.
zf_status_t zf_write(zf_part_t part, uint32_t offset, const void *src, uint32_t len);

// zf_write, reporting how far it got: *done is the number of bytes of
// whole sectors written and verified (a multiple of ZF_SECTOR_BYTES), and
// *touched is true if the sector after them was erased or partly
// programmed before the failure. Either pointer may be NULL. On ZF_OK,
// *done == len and *touched is false. A caller that retries must rewrite
// the touched sector in full.
zf_status_t zf_write_ex(zf_part_t part, uint32_t offset, const void *src, uint32_t len, uint32_t *done,
    bool *touched);

// Bounds-checked read through the XIP window. Not a mutation; takes no lock.
zf_status_t zf_read(zf_part_t part, uint32_t offset, void *dst, uint32_t len);

// Registers a client (see zf_client_t). ZF_EBUSY when ZF_MAX_CLIENTS are
// registered, ZF_EINVAL for a NULL quiesce. Call before mutations start.
zf_status_t zf_register_client(const zf_client_t *client);

// Statistics. Every update is made under a short statistics lock, so
// zf_get_stats() returns a consistent cut of the updates: each is in it
// entirely or not at all, whichever core made it and whether or not that
// core held the service. Updates that belong together are made as one: a
// unit's park, stall, recheck, refusal and QMI accounting; a DMA wait; an
// error's count with last_error. The per-call counters (calls,
// staged_bytes, erased_sectors, programmed_pages) are separate updates made
// as a call progresses, so a cut taken during a write can be between them. zf_reset_stats() copies the counters
// into *prior (when not NULL) and clears them in the same critical section,
// so every update is counted exactly once: in *prior or in a later
// snapshot. Both may be called from either core, from thread or handler
// context, while the service runs; they never wait for the service lock or
// a unit, only for another core's update group. stack_peak_bytes is read
// from the SRAM stack after the cut and is not cleared by a reset.
void zf_get_stats(zf_stats_t *out);
void zf_reset_stats(zf_stats_t *prior);
const char *zf_status_name(zf_status_t status);

#ifdef __cplusplus
}
#endif
