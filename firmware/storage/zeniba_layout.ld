/* SPDX-License-Identifier: Apache-2.0
 *
 * ZenibaOS S02: partition boundaries the linked image must respect. Passed to
 * the linker as an input file, so it adds to the Pico SDK's memmap instead of
 * replacing it. The values are those of zeniba_layout.h; tests/host_layout.c
 * fails if the two disagree.
 */
ASSERT(__flash_binary_end <= 0x10200000, "ZenibaOS S02: the image overruns its 2 MiB firmware partition (zeniba_layout.h)")
ASSERT(__logical_binary_start == 0x10000000, "ZenibaOS S02: the image does not start at the firmware partition")
ASSERT(__micropy_romfs_bytes__ == 0x100000, "ZenibaOS S02: ROMFS must fill the 1 MiB recovery partition")
ASSERT(__micropy_flash_storage_bytes__ == 0xCFE000, "ZenibaOS S02: rp2.Flash() must cover exactly the public and private partitions")
