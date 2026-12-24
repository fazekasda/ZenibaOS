/*
 * Memory map of the image on the RP2350B.
 *
 * Origin: https://github.com/embassy-rs/embassy examples/rp235x/memory.x
 * at 8d6bfc1a2c7ca3bc932d3f9ac899db6d81b7508f, MIT OR Apache-2.0.
 * Changed for ZenibaOS: no run-from-RAM variant, limits added.
 */
MEMORY {
    /* The firmware partition, docs/storage.md. */
    FLASH : ORIGIN = 0x10000000, LENGTH = 2048K
    /* SRAM0 to SRAM7, striped. */
    RAM : ORIGIN = 0x20000000, LENGTH = 512K
    /* The two scratch banks, mapped directly. Unused so far. */
    SRAM8 : ORIGIN = 0x20080000, LENGTH = 4K
    SRAM9 : ORIGIN = 0x20081000, LENGTH = 4K
}

/*
 * The limits of the image. This is the only place that states them. RS07 sets
 * the final values from the memory table of docs/rust-port-plan.md.
 */
/* At least 256 KB of the partition stay free (RS71). */
__flash_limit = 2048K - 256K;
/* Striped SRAM less the 40 KB that the memory table keeps for stacks. */
/* Counted up to the end of .uninit. A RAM section placed after it is not counted. */
__sram_limit = 512K - 40K;

SECTIONS {
    /* The image definition must lie in the first 4 KB of flash. */
    .start_block : ALIGN(4)
    {
        __start_block_addr = .;
        KEEP(*(.start_block));
        KEEP(*(.boot_info));
    } > FLASH
} INSERT AFTER .vector_table;

/* .text starts after the boot information. */
_stext = ALIGN(ADDR(.start_block) + SIZEOF(.start_block), ALIGNOF(.text));

SECTIONS {
    /* picotool's binary info entries. */
    .bi_entries : ALIGN(4)
    {
        __bi_entries_start = .;
        KEEP(*(.bi_entries));
        . = ALIGN(4);
        __bi_entries_end = .;
    } > FLASH
} INSERT AFTER .text;

SECTIONS {
    /* Last in flash, where a signature can go. */
    .end_block : ALIGN(4)
    {
        __end_block_addr = .;
        KEEP(*(.end_block));
        __flash_end = .;
    } > FLASH
} INSERT AFTER .uninit;

PROVIDE(start_to_end = __end_block_addr - __start_block_addr);
PROVIDE(end_to_start = __start_block_addr - __end_block_addr);

/*
 * .end_block sits between .uninit and the place where link.x defines __sheap
 * and _stack_end, which would put both into flash. Set them to the end of
 * static data here.
 */
__sheap = __euninit;
_stack_end = __euninit;
__flash_used = __flash_end - ORIGIN(FLASH);
__sram_used = __euninit - ORIGIN(RAM);
ASSERT(__flash_used <= __flash_limit, "the image is over the flash limit");
ASSERT(__sram_used <= __sram_limit, "the image is over the static SRAM limit");
ASSERT(__sheap >= ORIGIN(RAM) && __sheap <= ORIGIN(RAM) + LENGTH(RAM), "__sheap is not in RAM");
ASSERT(_stack_end >= ORIGIN(RAM) && _stack_end <= ORIGIN(RAM) + LENGTH(RAM), "_stack_end is not in RAM");
