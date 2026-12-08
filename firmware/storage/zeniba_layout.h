// SPDX-License-Identifier: Apache-2.0
//
// ZenibaOS V1 flash layout for the 16 MiB Tufty 2350 (task S02).
//
// All values are offsets from the start of flash (XIP_BASE + offset is the
// cached read address). docs/storage.md records how each size was chosen from
// the linked candidate image and the vendor contents.
//
//   offset     size      partition  written by
//   0x000000   2 MiB     firmware   UF2 only (bootrom or picotool)
//   0x200000   1 MiB     recovery   UF2 only: ROMFS with shell, recovery and
//                                   font assets
//   0x300000   12 MiB    public     flash service: FAT volume, USB disk mode
//   0xF00000   1016 KiB  private    flash service: littlefs, OS settings
//   0xFFE000   8 KiB     reserved   never: RP2350-E10 UF2 block target and
//                                   the SDK's BTstack flash bank convention
//
// The firmware and public partitions keep the vendor 3.1.1 addresses, so the
// vendor FAT image (with-filesystem UF2) and the ROMFS stay where earlier
// images and their documentation put them. The private partition is the
// vendor 1 MiB LittleFS minus the reserved tail.
//
// Plain C, no SDK includes: the host tests, the linker assertions
// (zeniba_layout.ld, kept in step by tests/host_layout.c) and the
// MicroPython binding share it.
#pragma once

#define ZF_FLASH_BYTES 0x01000000u
#define ZF_SECTOR_BYTES 4096u
#define ZF_PAGE_BYTES 256u

#define ZF_FIRMWARE_OFFSET 0x000000u
#define ZF_FIRMWARE_BYTES 0x200000u
#define ZF_RECOVERY_OFFSET 0x200000u
#define ZF_RECOVERY_BYTES 0x100000u
#define ZF_PUBLIC_OFFSET 0x300000u
#define ZF_PUBLIC_BYTES 0xC00000u
#define ZF_PRIVATE_OFFSET 0xF00000u
#define ZF_PRIVATE_BYTES 0x0FE000u
#define ZF_RESERVED_OFFSET 0xFFE000u
#define ZF_RESERVED_BYTES 0x002000u

// The RP2350-E10 workaround block picotool prepends to flash UF2s. It is
// marked "ignore" for the bootrom, but picotool itself keeps the sector free
// whenever the block lies within 4 KiB of the end of flash, and so do we.
#define ZF_E10_BLOCK_OFFSET 0xFFFF00u

// What MicroPython's rp2.Flash() covers in the S02 image: the public and
// private partitions, contiguous. rp2_flash.c derives the ROMFS base from it.
#define ZF_STORAGE_OFFSET ZF_PUBLIC_OFFSET
#define ZF_STORAGE_BYTES (ZF_PUBLIC_BYTES + ZF_PRIVATE_BYTES)

#define ZF_END(p) (ZF_##p##_OFFSET + ZF_##p##_BYTES)

_Static_assert(ZF_FIRMWARE_OFFSET == 0, "firmware starts flash");
_Static_assert(ZF_END(FIRMWARE) == ZF_RECOVERY_OFFSET, "recovery follows firmware");
_Static_assert(ZF_END(RECOVERY) == ZF_PUBLIC_OFFSET, "public follows recovery");
_Static_assert(ZF_END(PUBLIC) == ZF_PRIVATE_OFFSET, "private follows public");
_Static_assert(ZF_END(PRIVATE) == ZF_RESERVED_OFFSET, "reserved follows private");
_Static_assert(ZF_END(RESERVED) == ZF_FLASH_BYTES, "the layout covers all of flash");
_Static_assert(ZF_E10_BLOCK_OFFSET >= ZF_RESERVED_OFFSET && ZF_E10_BLOCK_OFFSET + 256u <= ZF_FLASH_BYTES,
    "the E10 block lands in the reserved tail");
_Static_assert((ZF_FIRMWARE_BYTES | ZF_RECOVERY_BYTES | ZF_PUBLIC_BYTES | ZF_PRIVATE_BYTES | ZF_RESERVED_BYTES)
    % ZF_SECTOR_BYTES == 0, "partitions are whole sectors");
_Static_assert(ZF_RECOVERY_BYTES % ZF_SECTOR_BYTES == 0 && ZF_RECOVERY_BYTES >= ZF_SECTOR_BYTES,
    "ROMFS needs whole 4 KiB sectors");
_Static_assert(ZF_PUBLIC_BYTES / ZF_SECTOR_BYTES == 3072u, "public FAT is the vendor 3072-sector volume");
_Static_assert(ZF_PRIVATE_BYTES / ZF_SECTOR_BYTES >= 128u, "private littlefs keeps room for wear levelling");
