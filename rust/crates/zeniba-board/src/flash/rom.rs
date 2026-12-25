//! The masked section: one sector erase or page program on the boot ROM's
//! routines, and the flash interface as it was afterwards.
//!
//! The order is that of the Pico SDK's `flash_range_erase` and
//! `flash_range_program`, with the restore of docs/storage.md added. Embassy's
//! `Flash` is not used: it pauses core 1 without a deadline and lets it go on
//! before the flash read timing is back.
//!
//! [`Rom::run`] runs from SRAM and calls only the boot ROM, boot RAM's set-up
//! code copied to the stack and other functions in SRAM. Nothing in it may
//! reach flash: no call that is not inlined, no copy that the compiler could
//! turn into `memcpy`, no check that could panic. A build without optimisation
//! does not inline the register accessors. The service takes `debug_assertions`
//! as the sign of one and refuses every change in such a build.
//!
//! The ROM also sends the exit sequence to chip select 1 if `FLASH_DEVINFO`
//! gives it a size. The PSRAM would leave QPI mode, and the old setting of
//! window 1 would no longer fit it. [`hide_cs1_from_rom`] rules that out.
//
// Origin: https://github.com/embassy-rs/embassy embassy-rp/src/flash.rs at
// 8d6bfc1a2c7ca3bc932d3f9ac899db6d81b7508f (`in_ram`, the cache clean), MIT OR
// Apache-2.0, and https://github.com/raspberrypi/pico-sdk
// src/rp2_common/hardware_flash/flash.c, BSD-3-Clause, Copyright (c) 2020
// Raspberry Pi (Trading) Ltd. (the pad state, `flash_devinfo_update_field`).

use embassy_rp::{pac, rom_data};
use zeniba_store::flash::{PAGE, SECTOR};

use crate::clock;

/// The XIP set-up code that the boot ROM leaves in boot RAM, `BOOTRAM_BASE`.
const BOOTRAM: *const u32 = 0x400e_0000 as *const u32;
const SETUP_WORDS: usize = 64;
/// The six pads of `PADS_QSPI` after `VOLTAGE_SELECT`: SCLK, SD0 to SD3, SS.
const QSPI_PADS: *mut u32 = 0x4004_0004 as *mut u32;
const QSPI_PAD_COUNT: usize = 6;
/// "Clean by set and way" at the top of the XIP maintenance window, as in the
/// SDK's `xip_cache_clean_all`: 2,048 lines of 8 bytes.
const CLEAN_BY_SET_WAY: usize = 0x1bff_c000 + 1;
const CACHE_LINES: usize = 2048;
const VTOR: *mut u32 = 0xe000_ed08 as *mut u32;

/// The boot RAM, where the ROM keeps `FLASH_DEVINFO` (`addressmap.h`).
const BOOTRAM_BYTES: core::ops::Range<usize> = 0x400e_0000..0x400e_0400;
/// The ROM data table's entry for the address of `FLASH_DEVINFO`
/// (`bootrom_constants.h`: `ROM_DATA_FLASH_DEVINFO16_PTR`, `RT_FLAG_DATA`).
const DEVINFO_ENTRY: [u8; 2] = *b"FD";
const DATA_ENTRY: u32 = 0x40;
/// `FLASH_DEVINFO.CS1_SIZE`, bits 15 to 12. 0 is "none" (`otp_data.h`).
const CS1_SIZE: u16 = 0xf000;
/// The alias of a register that flips the written bits.
const XOR_ALIAS: usize = 0x1000;

/// Tells the ROM that there is nothing on chip select 1, so that its flash
/// routines leave the PSRAM alone. The word is the ROM's copy of OTP, made anew
/// at every start. Nothing else in the image reads it: Embassy's PSRAM driver
/// sets the chip and its pin up by itself. `false` if the size is not "none"
/// afterwards. Before core 1 runs.
pub(super) fn hide_cs1_from_rom() -> bool {
    // The entry holds a pointer to the address.
    let entry = rom_data::rom_data_lookup(DEVINFO_ENTRY, DATA_ENTRY) as *const *mut u16;
    if entry.is_null() {
        return false;
    }
    // SAFETY: the ROM's table gave this address inside the ROM.
    let word = unsafe { entry.read() };
    if !BOOTRAM_BYTES.contains(&(word as usize)) || !word.is_aligned() {
        return false;
    }
    // SAFETY: a half word of boot RAM, which the Secure CPU may write. Boot RAM
    // has no exclusives but has the XOR alias, and nothing else writes the
    // word while core 1 does not run.
    unsafe {
        let size = word.read_volatile() & CS1_SIZE;
        word.byte_add(XOR_ALIAS).write_volatile(size);
        word.read_volatile() & CS1_SIZE == 0
    }
}

/// A copy of [`BOOTRAM`], made while everything can still be read.
pub(super) struct Setup([u32; SETUP_WORDS]);

impl Setup {
    pub(super) fn copy() -> Self {
        let mut code = [0; SETUP_WORDS];
        for (i, word) in code.iter_mut().enumerate() {
            // SAFETY: the 256 bytes of set-up code at the start of boot RAM.
            *word = unsafe { BOOTRAM.wrapping_add(i).read_volatile() };
        }
        Self(code)
    }
}

/// The boot ROM's flash routines, looked up while the flash can be read.
pub(super) struct Rom {
    connect: unsafe extern "C" fn(),
    exit_xip: unsafe extern "C" fn(),
    erase: unsafe extern "C" fn(u32, usize, u32, u8),
    program: unsafe extern "C" fn(u32, *const u8, usize),
    flush_cache: unsafe extern "C" fn(),
}

impl Rom {
    pub(super) fn find() -> Self {
        Self {
            connect: rom_data::connect_internal_flash::ptr(),
            exit_xip: rom_data::flash_exit_xip::ptr(),
            erase: rom_data::flash_range_erase::ptr(),
            program: rom_data::flash_range_program::ptr(),
            flush_cache: rom_data::flash_flush_cache::ptr(),
        }
    }

    /// Erases the sector at `at`, or with `page` programs the page there. Says
    /// whether the PSRAM window had to be written back.
    ///
    /// # Safety
    ///
    /// - `at` is a multiple of the unit, inside a part of the flash that may be
    ///   written.
    /// - `page` is null or 256 bytes in SRAM.
    /// - Interrupts are off, the other core runs nothing that reads flash or
    ///   PSRAM, and no DMA channel can.
    /// - The stack is in SRAM and may be executed, so the MPU is off.
    /// - `vectors` is a vector table in SRAM with handlers in SRAM.
    #[unsafe(link_section = ".data.ram_func")]
    #[inline(never)]
    pub(super) unsafe fn run(&self, setup: &Setup, vectors: u32, at: u32, page: *const u8) -> bool {
        let m0 = pac::QMI.mem(0);
        let m1 = pac::QMI.mem(1);
        let flash_timing = m0.timing().read();
        let flash_rfmt = m0.rfmt().read();
        let flash_rcmd = m0.rcmd().read();
        let timing = m1.timing().read();
        let rfmt = m1.rfmt().read();
        let rcmd = m1.rcmd().read();
        let wfmt = m1.wfmt().read();
        let wcmd = m1.wcmd().read();
        // SAFETY: a register of `PADS_QSPI`, see `QSPI_PADS`.
        let pad = |i| unsafe { QSPI_PADS.wrapping_add(i).read_volatile() };
        // One by one: a zeroed array first would be a call to `memclr` in flash.
        let pads: [u32; QSPI_PAD_COUNT] = [pad(0), pad(1), pad(2), pad(3), pad(4), pad(5)];
        // The ROM's cache flush below drops dirty lines, which are writes to
        // PSRAM. So write them back first.
        for line in 0..CACHE_LINES {
            // SAFETY: a write to the maintenance window cleans one line and
            // stores nothing.
            unsafe { ((CLEAN_BY_SET_WAY + line * 8) as *mut u8).write_volatile(0) };
        }
        // SAFETY: the table and its handler are in SRAM, the caller's. The old
        // table is put back below.
        let old_vectors = unsafe {
            let old = VTOR.read_volatile();
            core::arch::asm!("dsb");
            VTOR.write_volatile(vectors);
            core::arch::asm!("dsb", "isb");
            old
        };
        // SAFETY: the ROM's sequence for a flash operation, in the caller's
        // conditions. From `exit_xip` to the set-up code neither flash nor
        // PSRAM can be read, and nothing here does.
        unsafe {
            (self.connect)();
            (self.exit_xip)();
            if page.is_null() {
                // A block size that never fits: sector erases only.
                (self.erase)(at, SECTOR as usize, 1 << 31, 0);
            } else {
                (self.program)(at, page, PAGE as usize);
            }
            (self.flush_cache)();
            // Thumb code, so bit 0 of the address is set.
            let enter_xip: unsafe extern "C" fn() =
                core::mem::transmute(setup.0.as_ptr() as usize | 1);
            enter_xip();
        }
        for (i, pad) in pads.iter().enumerate() {
            // SAFETY: as for the read above.
            unsafe { QSPI_PADS.wrapping_add(i).write_volatile(*pad) };
        }
        // The ROM leaves window 1 at its default for a plain serial read. The
        // PSRAM was not spoken to, so the old setting fits it.
        let repaired = m1.timing().read().0 != timing.0
            || m1.rfmt().read().0 != rfmt.0
            || m1.rcmd().read().0 != rcmd.0
            || m1.wfmt().read().0 != wfmt.0
            || m1.wcmd().read().0 != wcmd.0;
        m1.timing().write_value(timing);
        m1.rfmt().write_value(rfmt);
        m1.rcmd().write_value(rcmd);
        m1.wfmt().write_value(wfmt);
        m1.wcmd().write_value(wcmd);
        m0.rfmt().write_value(flash_rfmt);
        m0.rcmd().write_value(flash_rcmd);
        // Waits for the flash to be deselected and applies the timing with a
        // read. Until here nothing may fetch from flash.
        clock::write_flash_timing(flash_timing);
        // SAFETY: the table that was in use before, and the flash can be read.
        unsafe {
            VTOR.write_volatile(old_vectors);
            core::arch::asm!("dsb", "isb");
        }
        repaired
    }
}
