// SPDX-License-Identifier: Apache-2.0
//
// ZenibaOS flash service (task S02). zeniba_flash.h describes the contract.
//
// This file holds the hardware-independent part: validation, staging, the
// per-unit sequence, client quiescing, verification and statistics. The
// port (zeniba_flash_port.h) supplies locks, parking, DMA inspection, QMI
// save/restore and the SDK calls. The host tests link this file unchanged
// against a simulated port.
//
// Memory rules for the masked section, run_masked():
//   * it runs on an SRAM stack the port provides (zf_port_run_on_sram_stack):
//     the core 1 worker's own stack is in the PSRAM GC heap, which is
//     unreachable while the flash is out of XIP mode;
//   * it reads only `unit`, a static SRAM structure, and the static staging
//     buffer; nothing it touches lives in flash or PSRAM;
//   * it calls only port functions placed in SRAM, and does no division,
//     memcpy or other library call that the compiler might place in flash.
// The S02 image audit checks the linked call graph of run_masked().

#include <string.h>

#include "zeniba_flash.h"

#if defined(ZF_DEVICE) && ZF_DEVICE
#include "pico.h"
#define ZF_RAMFUNC(name) __no_inline_not_in_flash_func(name)
#endif

#include "zeniba_flash_port.h"

_Static_assert(ZF_SECTOR_BYTES % ZF_PROGRAM_CHUNK == 0, "whole program chunks per sector");
_Static_assert(ZF_PROGRAM_CHUNK % ZF_PAGE_BYTES == 0, "program chunks are whole pages");

enum { OP_ERASE = 1, OP_PROGRAM = 2 };

static const zf_partition_t partitions[ZF_PART_COUNT] = {
    [ZF_PART_FIRMWARE] = { "firmware", ZF_FIRMWARE_OFFSET, ZF_FIRMWARE_BYTES, false },
    [ZF_PART_RECOVERY] = { "recovery", ZF_RECOVERY_OFFSET, ZF_RECOVERY_BYTES, false },
    [ZF_PART_PUBLIC] = { "public", ZF_PUBLIC_OFFSET, ZF_PUBLIC_BYTES, true },
    [ZF_PART_PRIVATE] = { "private", ZF_PRIVATE_OFFSET, ZF_PRIVATE_BYTES, true },
    [ZF_PART_RESERVED] = { "reserved", ZF_RESERVED_OFFSET, ZF_RESERVED_BYTES, false },
};

// Source bytes for the unit in progress. Only the holder of the service
// lock touches it.
static uint8_t staging[ZF_SECTOR_BYTES] __attribute__((aligned(8)));

// The unit run_masked() executes, and what it reports back. Static so that
// run_masked() never dereferences the caller's (possibly PSRAM) stack.
static struct {
    uint32_t op;
    uint32_t flash_offset;
    uint32_t len;
    const uint8_t *src;      // inside staging
    uint32_t dma_verdict;    // out: not ZF_DMA_SAFE when the unit was refused
    uint32_t dma_offender;   // out: channels that broke the rule
    uint32_t qmi_repaired;   // out
} unit;

// Every field changes only under the statistics lock (zf_port_stats_lock),
// so a snapshot or a reset never loses or tears an update. The groups that
// change together, in one critical section, are: a unit's park, stall,
// recheck, refusal and QMI accounting; a DMA wait; an error's count with
// last_error. calls, staged_bytes, erased_sectors and programmed_pages are
// each their own update, made at different points of a call, so a snapshot
// taken while a write runs can show, say, a unit counted before the erase
// it belongs to. The lock is a leaf:
// it is taken after the service lock when both are held, nothing else is
// taken under it, and it is never held across a unit, a park, a client call
// or the masked section.
static zf_stats_t stats;
static zf_client_t clients[ZF_MAX_CLIENTS];
static uint32_t client_count;

static inline bool expired(uint32_t now, uint32_t deadline) {
    return (int32_t)(now - deadline) >= 0;
}

static inline uint32_t stats_lock(void) {
    return zf_port_stats_lock();
}

static inline void stats_unlock(uint32_t state) {
    zf_port_stats_unlock(state);
}

static inline void stats_max(uint32_t *field, uint32_t v) {
    if (v > *field) {
        *field = v;
    }
}

static void stats_add(uint32_t *field, uint32_t n) {
    uint32_t irq = stats_lock();
    *field += n;
    stats_unlock(irq);
}

// Errors are counted on both cores, with or without the service lock (a
// validation error, a lock timeout), and from handler context
// (ZF_ECONTEXT). The count and last_error change together.
static zf_status_t fail(zf_status_t status) {
    uint32_t i = (uint32_t)-status;
    uint32_t irq = stats_lock();
    if (i < ZF_STATUS_COUNT) {
        stats.errors[i]++;
    }
    stats.last_error = (int32_t)status;
    stats_unlock(irq);
    return status;
}

void zf_init(void) {
    uint32_t irq = stats_lock();
    memset(&stats, 0, sizeof(stats));
    stats_unlock(irq);
    memset(clients, 0, sizeof(clients));
    client_count = 0;
}

const zf_partition_t *zf_partition(zf_part_t part) {
    if ((unsigned)part >= ZF_PART_COUNT) {
        return NULL;
    }
    return &partitions[part];
}

const char *zf_status_name(zf_status_t status) {
    switch (status) {
        case ZF_OK: return "ok";
        case ZF_EINVAL: return "EINVAL";
        case ZF_ERANGE: return "ERANGE";
        case ZF_EROFS: return "EROFS";
        case ZF_EBUSY: return "EBUSY";
        case ZF_ECONTEXT: return "ECONTEXT";
        case ZF_EVERIFY: return "EVERIFY";
        case ZF_ECLIENT: return "ECLIENT";
    }
    return "unknown";
}

zf_status_t zf_resolve(uint32_t flash_offset, uint32_t len, zf_part_t *part, uint32_t *offset) {
    if (len == 0) {
        return ZF_EINVAL;
    }
    if (flash_offset >= ZF_FLASH_BYTES || len > ZF_FLASH_BYTES - flash_offset) {
        return ZF_ERANGE;
    }
    for (unsigned i = 0; i < ZF_PART_COUNT; i++) {
        const zf_partition_t *p = &partitions[i];
        if (flash_offset >= p->offset && flash_offset - p->offset < p->bytes) {
            if (len > p->bytes - (flash_offset - p->offset)) {
                return ZF_ERANGE;  // straddles into the next partition
            }
            *part = (zf_part_t)i;
            *offset = flash_offset - p->offset;
            return ZF_OK;
        }
    }
    return ZF_ERANGE;
}

// Bounds and alignment shared by reads and mutations.
static zf_status_t check_range(zf_part_t part, uint32_t offset, uint32_t len, uint32_t align) {
    if ((unsigned)part >= ZF_PART_COUNT) {
        return ZF_ERANGE;
    }
    if (len == 0 || offset % align != 0 || len % align != 0) {
        return ZF_EINVAL;
    }
    const zf_partition_t *p = &partitions[part];
    if (offset >= p->bytes || len > p->bytes - offset) {
        return ZF_ERANGE;
    }
    return ZF_OK;
}

static zf_status_t check_mutation(zf_part_t part, uint32_t offset, uint32_t len, uint32_t align) {
    zf_status_t st = check_range(part, offset, len, align);
    if (st != ZF_OK) {
        return st;
    }
    if (!partitions[part].writable) {
        return ZF_EROFS;
    }
    return ZF_OK;
}

zf_status_t zf_read(zf_part_t part, uint32_t offset, void *dst, uint32_t len) {
    zf_status_t st = check_range(part, offset, len, 1);
    if (st != ZF_OK || dst == NULL) {
        return st != ZF_OK ? st : ZF_EINVAL;
    }
    memcpy(dst, zf_port_flash_ptr(partitions[part].offset + offset), len);
    return ZF_OK;
}

zf_status_t zf_register_client(const zf_client_t *client) {
    if (client == NULL || client->quiesce == NULL || client->resume == NULL) {
        return ZF_EINVAL;
    }
    if (client_count >= ZF_MAX_CLIENTS) {
        return ZF_EBUSY;
    }
    clients[client_count++] = *client;
    return ZF_OK;
}

void zf_get_stats(zf_stats_t *out) {
    uint32_t irq = stats_lock();
    *out = stats;
    stats_unlock(irq);
    out->stack_peak_bytes = zf_port_stack_peak();
    out->dma_guarded = zf_port_dma_guarded() ? 1u : 0u;
}

void zf_reset_stats(zf_stats_t *prior) {
    uint32_t irq = stats_lock();
    if (prior != NULL) {
        *prior = stats;
    }
    memset(&stats, 0, sizeof(stats));
    stats_unlock(irq);
    if (prior != NULL) {
        prior->stack_peak_bytes = zf_port_stack_peak();
        prior->dma_guarded = zf_port_dma_guarded() ? 1u : 0u;
    }
}

// ---- the masked section ----

// Runs on the SRAM service stack with this core's interrupts masked and the
// other core parked. Returns nothing; results go to `unit`.
static void ZF_RAMFUNC(run_masked)(void) {
    // The admission check again, with both cores held: anything a channel
    // did since the unmasked check is visible now, and nothing but DMA can
    // change the channels until the release. Refuse before anything leaves
    // XIP mode; the channels are left exactly as they are.
    uint32_t offender;
    int verdict = zf_port_dma_check(&offender);
    if (verdict != 0) {
        unit.dma_verdict = (uint32_t)verdict;
        unit.dma_offender = offender;
        return;
    }
    zf_qmi_t saved;
    zf_port_qmi_save(&saved);
    if (unit.op == OP_ERASE) {
        zf_port_hw_erase(unit.flash_offset, unit.len);
    } else {
        zf_port_hw_program(unit.flash_offset, unit.src, unit.len);
    }
    unit.qmi_repaired = zf_port_qmi_restore(&saved) ? 1u : 0u;
}

// ---- one unit: quiesce, park, mask, operate, restore, release ----

static zf_status_t run_unit(uint32_t op, uint32_t flash_offset, const uint8_t *src, uint32_t len) {
    uint32_t began = zf_now_us();
    uint32_t deadline = began + ZF_QUIESCE_TIMEOUT_US;
    zf_status_t status = ZF_OK;
    uint32_t quiesced = 0;

    for (; quiesced < client_count; quiesced++) {
        zf_client_t *c = &clients[quiesced];
        if (!c->quiesce(c->ctx, deadline)) {
            status = ZF_ECLIENT;
            goto resume;
        }
    }

    for (;;) {
        // Wait with interrupts enabled for DMA that reads or writes XIP or
        // PSRAM to finish. Radio and display transfers from SRAM continue.
        uint32_t wait_began = zf_now_us();
        bool waited = false;
        uint32_t offender;
        int verdict;
        while ((verdict = zf_port_dma_check(&offender)) != 0) {
            waited = true;
            if (expired(zf_now_us(), deadline)) {
                uint32_t irq = stats_lock();
                stats.dma_refusals[(uint32_t)verdict < ZF_DMA_VERDICTS ? (uint32_t)verdict : 0u]++;
                stats.dma_last_offender = offender;
                stats_unlock(irq);
                status = ZF_EBUSY;
                goto resume;
            }
        }
        if (waited) {
            uint32_t w = zf_now_us() - wait_began;
            uint32_t irq = stats_lock();
            stats.dma_waits++;
            stats_max(&stats.dma_wait_max_us, w);
            stats_unlock(irq);
        }

        uint32_t park_began = zf_now_us();
        int parked = zf_port_park_peer(ZF_PARK_TIMEOUT_US);
        if (parked < 0) {
            status = ZF_EBUSY;
            goto resume;
        }
        uint32_t held = zf_now_us();

        unit.op = op;
        unit.flash_offset = flash_offset;
        unit.len = len;
        unit.src = src;
        unit.dma_verdict = 0;
        unit.dma_offender = 0;
        unit.qmi_repaired = 0;
        uint32_t irq = zf_port_mask();
        zf_port_run_on_sram_stack(run_masked);
        zf_port_unmask(irq);
        if (parked > 0) {
            zf_port_release_peer();
        }
        uint32_t stall = zf_now_us() - held;

        // The unit's accounting, as one group.
        bool done = unit.dma_verdict == 0;
        bool give_up = !done && expired(zf_now_us(), deadline);
        uint32_t sirq = stats_lock();
        if (parked == 0) {
            stats.parks_skipped++;
        } else {
            stats_max(&stats.park_max_us, held - park_began);
        }
        if (done) {
            stats.critical_sections++;
            stats.stall_last_us = stall;
            stats.stall_total_us += stall;
            stats_max(&stats.stall_max_us, stall);
            if (unit.qmi_repaired) {
                stats.qmi_repairs++;
            }
        } else {
            stats.dma_rechecks++;
            if (give_up) {
                stats.dma_refusals[unit.dma_verdict < ZF_DMA_VERDICTS ? unit.dma_verdict : 0u]++;
                stats.dma_last_offender = unit.dma_offender;
            }
        }
        stats_unlock(sirq);
        if (done) {
            break;
        }
        if (give_up) {
            status = ZF_EBUSY;
            goto resume;
        }
    }

resume:
    while (quiesced > 0) {
        zf_client_t *c = &clients[--quiesced];
        c->resume(c->ctx);
    }
    return status;
}

// Compares flash with the expected bytes, or with the erased value when
// expected is NULL.
static bool verify(uint32_t flash_offset, const uint8_t *expected, uint32_t len) {
    const uint8_t *f = zf_port_flash_ptr(flash_offset);
    if (expected != NULL) {
        return memcmp(f, expected, len) == 0;
    }
    for (uint32_t i = 0; i < len; i++) {
        if (f[i] != 0xff) {
            return false;
        }
    }
    return true;
}

// *erased reports whether the erase ran, even if it then failed to verify.
static zf_status_t erase_sector(uint32_t flash_offset, bool *erased) {
    *erased = false;
    zf_status_t st = run_unit(OP_ERASE, flash_offset, NULL, ZF_SECTOR_BYTES);
    if (st != ZF_OK) {
        return st;
    }
    *erased = true;
    stats_add(&stats.erased_sectors, 1);
    return verify(flash_offset, NULL, ZF_SECTOR_BYTES) ? ZF_OK : ZF_EVERIFY;
}

// Programs `len` staged bytes, one chunk per masked section, then verifies.
static zf_status_t program_staged(uint32_t flash_offset, uint32_t len) {
    for (uint32_t done = 0; done < len; done += ZF_PROGRAM_CHUNK) {
        zf_status_t st = run_unit(OP_PROGRAM, flash_offset + done, staging + done, ZF_PROGRAM_CHUNK);
        if (st != ZF_OK) {
            return st;
        }
        stats_add(&stats.programmed_pages, ZF_PROGRAM_CHUNK / ZF_PAGE_BYTES);
    }
    return verify(flash_offset, staging, len) ? ZF_OK : ZF_EVERIFY;
}

static void stage(const void *src, uint32_t len) {
    memcpy(staging, src, len);
    stats_add(&stats.staged_bytes, len);
}

// Entry checks shared by the mutations, then the lock.
static zf_status_t enter(zf_part_t part, uint32_t offset, uint32_t len, uint32_t align, bool needs_src, const void *src) {
    zf_status_t st = check_mutation(part, offset, len, align);
    if (st == ZF_OK && needs_src && src == NULL) {
        st = ZF_EINVAL;
    }
    if (st != ZF_OK) {
        return fail(st);
    }
    if (!zf_port_thread_context()) {
        return fail(ZF_ECONTEXT);
    }
    if (!zf_port_lock(ZF_LOCK_TIMEOUT_US)) {
        return fail(ZF_EBUSY);
    }
    stats_add(&stats.calls, 1);
    return ZF_OK;
}

static zf_status_t leave(zf_status_t st) {
    zf_port_unlock();
    return st == ZF_OK ? ZF_OK : fail(st);
}

zf_status_t zf_erase(zf_part_t part, uint32_t offset, uint32_t len) {
    zf_status_t st = enter(part, offset, len, ZF_SECTOR_BYTES, false, NULL);
    if (st != ZF_OK) {
        return st;
    }
    uint32_t base = partitions[part].offset + offset;
    bool erased;
    for (uint32_t done = 0; done < len && st == ZF_OK; done += ZF_SECTOR_BYTES) {
        st = erase_sector(base + done, &erased);
    }
    return leave(st);
}

zf_status_t zf_program(zf_part_t part, uint32_t offset, const void *src, uint32_t len) {
    zf_status_t st = enter(part, offset, len, ZF_PAGE_BYTES, true, src);
    if (st != ZF_OK) {
        return st;
    }
    uint32_t base = partitions[part].offset + offset;
    const uint8_t *s = src;
    for (uint32_t done = 0; done < len && st == ZF_OK;) {
        uint32_t n = len - done < ZF_SECTOR_BYTES ? len - done : ZF_SECTOR_BYTES;
        stage(s + done, n);
        st = program_staged(base + done, n);
        done += n;
    }
    return leave(st);
}

zf_status_t zf_write_ex(zf_part_t part, uint32_t offset, const void *src, uint32_t len, uint32_t *done_out,
    bool *touched_out) {
    uint32_t done = 0;
    bool touched = false;
    zf_status_t st = enter(part, offset, len, ZF_SECTOR_BYTES, true, src);
    if (st == ZF_OK) {
        uint32_t base = partitions[part].offset + offset;
        const uint8_t *s = src;
        bool erased;
        while (done < len && st == ZF_OK) {
            // Stage first: the source may be the sector about to be erased.
            stage(s + done, ZF_SECTOR_BYTES);
            st = erase_sector(base + done, &erased);
            // An erase that ran, even one that then failed to verify, has
            // changed the sector. (Not read back from the statistics: a reset
            // on the other core could clear them in between.)
            touched = erased;
            if (st == ZF_OK) {
                st = program_staged(base + done, ZF_SECTOR_BYTES);
            }
            if (st == ZF_OK) {
                done += ZF_SECTOR_BYTES;
                touched = false;
            }
        }
        st = leave(st);
    }
    if (done_out != NULL) {
        *done_out = done;
    }
    if (touched_out != NULL) {
        *touched_out = touched;
    }
    return st;
}

zf_status_t zf_write(zf_part_t part, uint32_t offset, const void *src, uint32_t len) {
    return zf_write_ex(part, offset, src, len, NULL, NULL);
}
