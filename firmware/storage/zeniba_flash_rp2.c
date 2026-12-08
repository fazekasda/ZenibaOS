// SPDX-License-Identifier: Apache-2.0
//
// RP2350 port of the ZenibaOS flash service (task S02), for the threaded
// MicroPython image. zeniba_flash_port.h lists what each function promises;
// docs/storage.md explains the choices against the P04 collector.
//
// Parking: the SDK multicore lockout, as the vendor rp2_flash.c used it. The
// P04 collector was designed around exactly this handshake (see "Flash
// lockout" in docs/threaded-vm.md): a core waiting for the lockout echo has
// its interrupts enabled and can itself be parked for a collection, and the
// collector never writes flash. The S02 image also forces the SDK's FIFO push
// inline so the lockout victim never runs flash code after its echo.
//
// The linker wraps flash_range_erase() and flash_range_program(). The
// service calls the SDK originals as __real_*; anything else that still
// calls them is routed through the service by the __wrap_* functions below,
// and stops the badge if the service refuses, because the SDK signature
// cannot report an error.

#include <string.h>

#include "py/mpconfig.h"
#include "py/mperrno.h"
#include "py/mpthread.h"

#include "hardware/dma.h"
#include "hardware/flash.h"
#include "hardware/structs/accessctrl.h"
#include "hardware/structs/ioqspi.h"
#include "hardware/structs/dma_debug.h"
#include "hardware/structs/qmi.h"
#include "hardware/structs/timer.h"
#include "hardware/sync.h"
#include "pico/multicore.h"
#include "pico/mutex.h"
#include "pico.h"

#include "zeniba_flash.h"
#define ZF_DMA_GUARDED() ((accessctrl_hw->dma & ACCESSCTRL_DMA_DMA_BITS) == 0u)
#define ZF_DMA_CTRL(n) (dma_hw->ch[n].al1_ctrl)
#define ZF_DMA_READ_ADDR(n) (dma_hw->ch[n].read_addr)
#define ZF_DMA_WRITE_ADDR(n) (dma_hw->ch[n].write_addr)
#define ZF_DMA_TRANS_COUNT(n) (dma_hw->ch[n].transfer_count)
#define ZF_DMA_TCR_RELOAD(n) (dma_debug_hw->ch[n].dbg_tcr)
#include "zeniba_flash_dma.h"

#define ZF_RAMFUNC(name) __no_inline_not_in_flash_func(name)
#include "zeniba_flash_port.h"

// zf_errno() in zeniba_blockdev.h returns these numbers.
_Static_assert(MP_EINVAL == 22 && MP_EBUSY == 16 && MP_EROFS == 30 && MP_EIO == 5, "errno values");
_Static_assert(PICO_FLASH_SIZE_BYTES == ZF_FLASH_BYTES, "board flash size matches the layout");
_Static_assert(FLASH_SECTOR_SIZE == ZF_SECTOR_BYTES && FLASH_PAGE_SIZE == ZF_PAGE_BYTES, "flash geometry");
_Static_assert(MICROPY_HW_FLASH_STORAGE_BYTES == ZF_STORAGE_BYTES, "rp2.Flash() covers public + private");
_Static_assert(MICROPY_HW_FLASH_STORAGE_BASE == ZF_STORAGE_OFFSET, "rp2.Flash() starts at the public partition");
_Static_assert(MICROPY_HW_ROMFS_BYTES == ZF_RECOVERY_BYTES, "ROMFS fills the recovery partition");
_Static_assert(MICROPY_HW_FLASH_STORAGE_BASE - MICROPY_HW_ROMFS_BYTES == ZF_RECOVERY_OFFSET,
    "rp2_flash.c puts ROMFS right below storage");

_Static_assert(DMA_CH0_CTRL_TRIG_BUSY_BITS == ZF_DMA_CTRL_BUSY, "DMA busy bit");
_Static_assert(DMA_CH0_CTRL_TRIG_DATA_SIZE_BITS == ZF_DMA_CTRL_DATA_SIZE_MASK
    && DMA_CH0_CTRL_TRIG_DATA_SIZE_LSB == ZF_DMA_CTRL_DATA_SIZE_LSB, "DMA data size");
_Static_assert(DMA_CH0_CTRL_TRIG_INCR_READ_BITS == ZF_DMA_CTRL_INCR_READ
    && DMA_CH0_CTRL_TRIG_INCR_READ_REV_BITS == ZF_DMA_CTRL_INCR_READ_REV
    && DMA_CH0_CTRL_TRIG_INCR_WRITE_BITS == ZF_DMA_CTRL_INCR_WRITE
    && DMA_CH0_CTRL_TRIG_INCR_WRITE_REV_BITS == ZF_DMA_CTRL_INCR_WRITE_REV, "DMA increments");
_Static_assert(DMA_CH0_CTRL_TRIG_RING_SIZE_BITS == ZF_DMA_CTRL_RING_SIZE_MASK
    && DMA_CH0_CTRL_TRIG_RING_SEL_BITS == ZF_DMA_CTRL_RING_SEL, "DMA ring");
_Static_assert(DMA_CH0_TRANS_COUNT_COUNT_BITS == ZF_DMA_COUNT_MASK && DMA_CH0_TRANS_COUNT_MODE_LSB == ZF_DMA_MODE_LSB
    && DMA_CH0_TRANS_COUNT_MODE_VALUE_NORMAL == ZF_DMA_MODE_NORMAL, "DMA transfer count");
_Static_assert(DMA_CH0_CTRL_TRIG_EN_BITS == ZF_DMA_CTRL_EN, "DMA enable bit");
_Static_assert(DMA_CH0_CTRL_TRIG_CHAIN_TO_BITS == ZF_DMA_CTRL_CHAIN_MASK
    && DMA_CH0_CTRL_TRIG_CHAIN_TO_LSB == ZF_DMA_CTRL_CHAIN_LSB, "DMA chain field");
_Static_assert(NUM_DMA_CHANNELS == ZF_DMA_CHANNELS, "DMA channel count");
_Static_assert(XIP_BASE == ZF_XIP_SPACE_START && SRAM_BASE == ZF_XIP_SPACE_END, "XIP space");
_Static_assert(IO_QSPI_BASE == ZF_IO_QSPI_BASE && PADS_QSPI_BASE == ZF_PADS_QSPI_BASE
    && XIP_CTRL_BASE == ZF_XIP_CTRL_BASE && XIP_QMI_BASE == ZF_XIP_QMI_BASE, "flash interface blocks");
_Static_assert(DMA_BASE == ZF_DMA_BASE && USBCTRL_BASE == ZF_DMA_END && XIP_AUX_BASE == ZF_XIP_AUX_BASE,
    "DMA and XIP aux blocks");
_Static_assert(ACCESSCTRL_BASE == ZF_ACCESSCTRL_BASE && ACCESSCTRL_DMA_OFFSET == ZF_ACCESSCTRL_DMA_OFFSET
    && ACCESSCTRL_DMA_DMA_BITS == ZF_ACCESSCTRL_DMA_DMA_BIT && ACCESSCTRL_PASSWORD_BITS == ZF_ACCESSCTRL_PASSWORD,
    "ACCESSCTRL DMA guard");
_Static_assert(ZF_DMA_UNGUARDED + 1 == ZF_DMA_VERDICTS, "verdict count");

void __real_flash_range_erase(uint32_t flash_offs, size_t count);
void __real_flash_range_program(uint32_t flash_offs, const uint8_t *data, size_t count);

auto_init_mutex(zf_mutex);

// The SRAM stack run_masked() uses. Measured peak is in zf_stats_t.
#define ZF_STACK_WORDS 512u
#define ZF_STACK_PAINT 0x5a5aa5a5u
static uint32_t zf_stack[ZF_STACK_WORDS] __attribute__((aligned(8)));
static bool zf_stack_painted;

uint32_t ZF_RAMFUNC(zf_now_us)(void) {
    return timer_hw->timerawl;
}

static inline uint32_t primask(void) {
    uint32_t v;
    __asm volatile ("mrs %0, primask" : "=r" (v));
    return v;
}

static inline uint32_t control(void) {
    uint32_t v;
    __asm volatile ("mrs %0, control" : "=r" (v));
    return v;
}

bool zf_port_thread_context(void) {
    // Thread mode, interrupts enabled, main stack (the trampoline switches
    // MSP and MSPLIM).
    return __get_current_exception() == 0 && (primask() & 1u) == 0 && (control() & 2u) == 0;
}

bool zf_port_lock(uint32_t timeout_us) {
    uint32_t owner;
    if (mutex_try_enter(&zf_mutex, &owner)) {
        return true;
    }
    if (owner == (uint32_t)lock_get_caller_owner_id()) {
        return false;  // this core already holds the service
    }
    return mutex_enter_timeout_us(&zf_mutex, timeout_us);
}

void zf_port_unlock(void) {
    mutex_exit(&zf_mutex);
}

// The statistics lock. A byte flag in SRAM taken with LDAEXB/STREXB, which
// the RP2350 bus fabric's global exclusive monitor serialises between the
// cores (the SDK's software spin locks work the same way); interrupts are
// masked first, so neither an interrupt nor a park request can stop the
// holder.
static bool zf_stats_flag;

uint32_t zf_port_stats_lock(void) {
    uint32_t irq = save_and_disable_interrupts();
    while (__atomic_test_and_set(&zf_stats_flag, __ATOMIC_ACQUIRE)) {
    }
    return irq;
}

void zf_port_stats_unlock(uint32_t state) {
    __atomic_clear(&zf_stats_flag, __ATOMIC_RELEASE);
    restore_interrupts_from_disabled(state);
}

// The DMA ownership guard (zeniba_flash_dma.h): the DMA master may not
// access the DMA registers, so no channel can start or rewrite another
// behind the admission check. Set once, before main(), from Secure
// privileged code; ACCESSCTRL needs its password in the upper half of the
// write. The rule reads the bit back in every check and refuses without
// it, so a guard that did not take (or was undone) stops flash writes
// rather than weakening the rule.
static void __attribute__((constructor)) zf_dma_guard_init(void) {
    uint32_t v = accessctrl_hw->dma & ACCESSCTRL_DMA_BITS;
    accessctrl_hw->dma = ACCESSCTRL_PASSWORD_BITS | (v & ~ACCESSCTRL_DMA_DMA_BITS);
}

bool zf_port_dma_guarded(void) {
    return ZF_DMA_GUARDED();
}

// AL1_CTRL reads CTRL without the trigger side effect of CTRL_TRIG. Nothing
// here writes a DMA register.
int ZF_RAMFUNC(zf_port_dma_check)(uint32_t *offender) {
    return (int)zf_dma_check(offender);
}

int zf_port_park_peer(uint32_t timeout_us) {
    uint peer = 1u - get_core_num();
    // pico-sdk #2201: the victim flag survives a reset of core 1, so also
    // require the P04 adapter's core1_entry, which stays set until core 1
    // has released every lock and runs only its RAM idle loop. The same
    // predicate as the vendor rp2_flash.c.
    if (!multicore_lockout_victim_is_initialized(peer)) {
        return 0;
    }
    if (peer == 1 && *(volatile core_entry_func_t *)&core1_entry == NULL) {
        return 0;
    }
    return multicore_lockout_start_timeout_us(timeout_us) ? 1 : -1;
}

void zf_port_release_peer(void) {
    multicore_lockout_end_blocking();
}

uint32_t ZF_RAMFUNC(zf_port_mask)(void) {
    return save_and_disable_interrupts();
}

void ZF_RAMFUNC(zf_port_unmask)(uint32_t state) {
    restore_interrupts_from_disabled(state);
}

// fn(void) on the service stack: save SP and MSPLIM, clear MSPLIM (the
// service stack lies below core 0's stack limit), switch, call, switch back.
static void __attribute__((naked, noinline, section(".time_critical.zf_trampoline")))
zf_trampoline(void (*fn)(void), uint32_t *top) {
    __asm volatile (
        "push {r4, r5, r6, lr}\n"
        "mov r4, sp\n"
        "mrs r5, msplim\n"
        "movs r6, #0\n"
        "msr msplim, r6\n"
        "mov sp, r1\n"
        "blx r0\n"
        "mov sp, r4\n"
        "msr msplim, r5\n"
        "pop {r4, r5, r6, pc}\n"
        );
}

void ZF_RAMFUNC(zf_port_run_on_sram_stack)(void (*fn)(void)) {
    if (!zf_stack_painted) {
        for (uint32_t i = 0; i < ZF_STACK_WORDS; i++) {
            zf_stack[i] = ZF_STACK_PAINT;
        }
        zf_stack_painted = true;
    }
    zf_trampoline(fn, &zf_stack[ZF_STACK_WORDS]);
}

uint32_t zf_port_stack_peak(void) {
    if (!zf_stack_painted) {
        return 0;
    }
    uint32_t i = 0;
    while (i < ZF_STACK_WORDS && zf_stack[i] == ZF_STACK_PAINT) {
        i++;
    }
    return (ZF_STACK_WORDS - i) * 4u;
}

void ZF_RAMFUNC(zf_port_qmi_save)(zf_qmi_t *out) {
    out->m0_timing = qmi_hw->m[0].timing;
    out->m1_timing = qmi_hw->m[1].timing;
    out->m1_rfmt = qmi_hw->m[1].rfmt;
    out->m1_rcmd = qmi_hw->m[1].rcmd;
    out->m1_wfmt = qmi_hw->m[1].wfmt;
    out->m1_wcmd = qmi_hw->m[1].wcmd;
}

bool ZF_RAMFUNC(zf_port_qmi_restore)(const zf_qmi_t *saved) {
    // The ROM resets the flash read timing to slow defaults; the vendor
    // rp2_flash.c put back the clock-derived divisor. Put back exactly the
    // value from before the operation. Wait for the flash to be deselected
    // first: the QMI has no busy flag.
    while ((ioqspi_hw->io[1].status & IO_QSPI_GPIO_QSPI_SS_STATUS_OUTTOPAD_BITS)
           != IO_QSPI_GPIO_QSPI_SS_STATUS_OUTTOPAD_BITS) {
    }
    qmi_hw->m[0].timing = saved->m0_timing;
    // The SDK restores the PSRAM window through psram_reinitialize()'s CS1
    // callback. Check every register and rewrite any that differ.
    bool repaired = false;
    if (qmi_hw->m[1].timing != saved->m1_timing) {
        qmi_hw->m[1].timing = saved->m1_timing;
        repaired = true;
    }
    if (qmi_hw->m[1].rfmt != saved->m1_rfmt) {
        qmi_hw->m[1].rfmt = saved->m1_rfmt;
        repaired = true;
    }
    if (qmi_hw->m[1].rcmd != saved->m1_rcmd) {
        qmi_hw->m[1].rcmd = saved->m1_rcmd;
        repaired = true;
    }
    if (qmi_hw->m[1].wfmt != saved->m1_wfmt) {
        qmi_hw->m[1].wfmt = saved->m1_wfmt;
        repaired = true;
    }
    if (qmi_hw->m[1].wcmd != saved->m1_wcmd) {
        qmi_hw->m[1].wcmd = saved->m1_wcmd;
        repaired = true;
    }
    // A read through the uncached flash window applies the timing.
    (void)*(volatile uint32_t *)XIP_NOCACHE_NOALLOC_BASE;
    return repaired;
}

// The SDK functions clean the XIP cache (committing dirty PSRAM lines),
// leave XIP mode, operate, flush the cache and return to XIP mode through
// the boot2 copy in SRAM.
void ZF_RAMFUNC(zf_port_hw_erase)(uint32_t flash_offset, uint32_t len) {
    __real_flash_range_erase(flash_offset, len);
}

void ZF_RAMFUNC(zf_port_hw_program)(uint32_t flash_offset, const uint8_t *src, uint32_t len) {
    __real_flash_range_program(flash_offset, src, len);
}

const uint8_t *zf_port_flash_ptr(uint32_t flash_offset) {
    return (const uint8_t *)(XIP_BASE + flash_offset);
}

// ---- callers that bypass the service ----

static void route(bool erase, uint32_t flash_offs, const uint8_t *data, size_t count) {
    zf_part_t part;
    uint32_t offset;
    int st = count > UINT32_MAX ? ZF_ERANGE : zf_resolve(flash_offs, (uint32_t)count, &part, &offset);
    if (st == ZF_OK) {
        st = erase ? zf_erase(part, offset, (uint32_t)count) : zf_program(part, offset, data, (uint32_t)count);
    }
    if (st != ZF_OK) {
        panic("ZenibaOS: unrouted flash %s at 0x%x refused: %s", erase ? "erase" : "program",
            (unsigned)flash_offs, zf_status_name(st));
    }
}

void __wrap_flash_range_erase(uint32_t flash_offs, size_t count) {
    route(true, flash_offs, NULL, count);
}

void __wrap_flash_range_program(uint32_t flash_offs, const uint8_t *data, size_t count) {
    route(false, flash_offs, data, count);
}
