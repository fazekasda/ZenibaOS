//! The memory protection unit of the Cortex-M33, one for each core.
//!
//! Regions of the Armv8-M MPU must not overlap. What no region covers keeps the
//! default map (`PRIVDEFENA`): all code runs privileged, the default map already
//! keeps peripherals, SIO and the PPB free of code, the boot ROM cannot be
//! written, and an address with nothing behind it still raises a bus fault.
//! Turning the default map off would need regions for those too, and the eight
//! regions are all taken by what the default map would let through: code in
//! data, and writes to code.
//!
//! The regions only restrict. Their memory types repeat the default map, so
//! that caching and the atomics between the cores behave as before (Embassy
//! sets `ACTLR.EXTEXCLALL` on both cores).
//!
//! `HFNMIENA` stays off: HardFault ignores the MPU. DMA is not restricted.
//!
//! One thing that the image runs does lie in a stack: Embassy's flash routines
//! copy the XIP set-up code from boot RAM into a buffer on the stack and call it
//! there, while XIP is off. So core 0's MPU is off around a flash operation, see
//! [`Off`].

use core::marker::PhantomData;

use cortex_m::peripheral::MPU;

// The addresses that `memory.x` states. Only the addresses are used.
unsafe extern "C" {
    static __flash_end: u8;
    static __stack_guard: u8;
    static __core1_stack: u8;
    static __sramfunc: u8;
    static __eramfunc: u8;
}

const FLASH: u32 = 0x1000_0000;
/// The PSRAM window and, above it, the other XIP aliases of both chips.
const XIP_UPPER: u32 = 0x1100_0000;
const SRAM: u32 = 0x2000_0000;
const SRAM_END: u32 = 0x2008_2000;

#[derive(Clone, Copy)]
enum Access {
    /// Read and execute.
    Code,
    /// Read only, no execution.
    Constant,
    /// Read and write, no execution.
    Data,
}

/// Index into the two memory types in `MAIR0`.
#[derive(Clone, Copy)]
enum Memory {
    /// Normal memory, write-through: the default for the code address range.
    Xip = 0,
    /// Normal memory, write-back: the default for SRAM.
    Sram = 1,
}

/// `MAIR0` attribute bytes, in the order of [`Memory`].
const MEMORY_TYPES: u32 = 0xff << 8 | 0xaa;

/// `[base, end)`, both multiples of 32.
#[derive(Clone, Copy)]
struct Area {
    base: u32,
    end: u32,
    access: Access,
    memory: Memory,
}

const fn area(base: u32, end: u32, access: Access, memory: Memory) -> Area {
    Area {
        base,
        end,
        access,
        memory,
    }
}

/// Everything the MPU knows, in address order.
fn table() -> [Area; 8] {
    use Access::{Code, Constant, Data};
    use Memory::{Sram, Xip};

    // The image's last section need not end on a region boundary.
    let image_end = (&raw const __flash_end as u32).next_multiple_of(32);
    let guard = &raw const __stack_guard as u32;
    let core1_stack = &raw const __core1_stack as u32;
    let ram_code = &raw const __sramfunc as u32;
    let ram_code_end = &raw const __eramfunc as u32;
    [
        // The image. A write through the XIP window faults here.
        area(FLASH, image_end, Code, Xip),
        // The rest of the flash chip: the volumes. The flash driver writes
        // them through the boot ROM and not through this window.
        area(image_end, XIP_UPPER, Constant, Xip),
        // PSRAM, the uncached and untranslated aliases and the cache
        // maintenance window, which the flash driver writes. A write to flash
        // through an alias is refused by `XIP_CTRL.WRITABLE_M0`, which is off.
        area(XIP_UPPER, SRAM, Data, Xip),
        // Stack of core 0. Below it is no SRAM.
        area(SRAM, guard, Data, Sram),
        // Below the stack of core 1.
        area(guard, core1_stack, Constant, Sram),
        // Stack of core 1 and `.data`.
        area(core1_stack, ram_code, Data, Sram),
        // Functions in SRAM.
        area(ram_code, ram_code_end, Code, Sram),
        // Statics, free SRAM and the fault stacks in SRAM8 and SRAM9.
        area(ram_code_end, SRAM_END, Data, Sram),
    ]
}

// Register fields, Armv8-M MPU (`m33.h`, M33_MPU_*).
const CTRL_ENABLE: u32 = 1 << 0;
const CTRL_PRIVDEFENA: u32 = 1 << 2;
const RBAR_XN: u32 = 1 << 0;
/// `AP` in bits 2:1, privileged code only: 0 is read-write, 2 is read-only.
const RBAR_RO: u32 = 2 << 1;
const RLAR_EN: u32 = 1 << 0;

/// Sets up and turns on the MPU of the calling core.
pub(crate) fn enable() {
    let mpu = MPU::PTR;
    // SAFETY: the MPU is this core's own. The table keeps everything that the
    // image writes writable, and everything that it runs executable except the
    // flash routines' code on the stack, which `Off` covers.
    unsafe {
        cortex_m::asm::dmb();
        (*mpu).ctrl.write(0);
        (*mpu).mair[0].write(MEMORY_TYPES);
        for (number, area) in (0..).zip(table()) {
            let access = match area.access {
                Access::Code => RBAR_RO,
                Access::Constant => RBAR_RO | RBAR_XN,
                Access::Data => RBAR_XN,
            };
            (*mpu).rnr.write(number);
            (*mpu).rbar.write(area.base | access);
            // `LIMIT` holds bits 31:5 of the last address in the region.
            (*mpu)
                .rlar
                .write((area.end - 1) & !0x1f | (area.memory as u32) << 1 | RLAR_EN);
        }
        (*mpu).ctrl.write(CTRL_PRIVDEFENA | CTRL_ENABLE);
        cortex_m::asm::dsb();
        cortex_m::asm::isb();
    }
}

/// Turns the calling core's MPU off until it is dropped, and then puts
/// `MPU_CTRL` back as it was.
pub(crate) struct Off {
    ctrl: u32,
    /// The MPU belongs to one core, so this must not move to the other.
    _core: PhantomData<*const ()>,
}

impl Off {
    pub(crate) fn new() -> Self {
        // SAFETY: reading this core's `MPU_CTRL` has no effect.
        let ctrl = unsafe { (*MPU::PTR).ctrl.read() };
        set_control(0);
        Self {
            ctrl,
            _core: PhantomData,
        }
    }
}

impl Drop for Off {
    fn drop(&mut self) {
        set_control(self.ctrl);
    }
}

fn set_control(ctrl: u32) {
    cortex_m::asm::dsb();
    // SAFETY: only turns this core's MPU off, or back to what it was, under
    // which the calling code already ran.
    unsafe { (*MPU::PTR).ctrl.write(ctrl) };
    cortex_m::asm::dsb();
    cortex_m::asm::isb();
}
