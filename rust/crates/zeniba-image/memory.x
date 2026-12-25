/*
 * Memory map of the image on the RP2350B.
 *
 * Origin: https://github.com/embassy-rs/embassy examples/rp235x/memory.x
 * at 8d6bfc1a2c7ca3bc932d3f9ac899db6d81b7508f, MIT OR Apache-2.0.
 * Changed for ZenibaOS: no run-from-RAM variant, limits, stacks and RAM code
 * placed.
 */
MEMORY {
    /* The firmware partition, docs/storage.md. */
    FLASH : ORIGIN = 0x10000000, LENGTH = 2048K
    /* SRAM0 to SRAM7, striped. The stacks of both cores first, 40 KB as the
       memory table of docs/rust-port-plan.md says, then everything else. */
    STACKS : ORIGIN = 0x20000000, LENGTH = 40K
    RAM : ORIGIN = 0x2000A000, LENGTH = 512K - 40K
    /* The two scratch banks, mapped directly: the fault stacks of core 0 and 1. */
    SRAM8 : ORIGIN = 0x20080000, LENGTH = 4K
    SRAM9 : ORIGIN = 0x20081000, LENGTH = 4K
}

/*
 * The stacks, from the bottom of SRAM:
 *
 *   0x20000000  core 0, 24,320 bytes. Below it is no SRAM.
 *   0x20005F00  guard of core 1, 256 bytes, read-only by the MPU
 *   0x20006000  core 1, 16 KB (CORE1_STACK_BYTES in zeniba-board)
 *   0x2000A000  .data
 *
 * MSPLIM holds each core to its stack. Core 0 runs the shell, the foreground
 * app and the interrupt tasks on one stack, so it gets the larger part.
 */
_stack_end = ORIGIN(STACKS);
_stack_start = ORIGIN(STACKS) + LENGTH(STACKS) - 16K - 256;
__stack_guard = _stack_start;
__core1_stack = __stack_guard + 256;
__fault_stack0_top = ORIGIN(SRAM8) + LENGTH(SRAM8);
__fault_stack1_top = ORIGIN(SRAM9) + LENGTH(SRAM9);

/*
 * The limits of the image. This is the only place that states them. RS07 sets
 * the final values from the memory table of docs/rust-port-plan.md.
 */
/* At least 256 KB of the partition stay free (RS71). */
__flash_limit = 2048K - 256K;
/* Striped SRAM less the stacks. */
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
    .core1_stack __core1_stack (NOLOAD) :
    {
        KEEP(*(.core1_stack));
        __core1_stack_end = .;
    } > STACKS
} INSERT AFTER .uninit;

/*
 * Functions in SRAM, apart from the rest of .data so that the MPU can make
 * them read-only and executable. This statement comes before link.x's .data,
 * so it takes these input sections. It stays inside __sdata to __edata, which
 * the start-up code copies.
 */
SECTIONS {
    .ramfunc : ALIGN(4)
    {
        . = ALIGN(32);
        __sramfunc = .;
        *(.data.ram_func .data.ram_func.*);
        . = ALIGN(32);
        __eramfunc = .;
    } > RAM AT>FLASH
} INSERT AFTER .data;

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
 * .end_block sits between .uninit and the place where link.x defines __sheap,
 * which would put it into flash. Set it to the end of static data here.
 */
__sheap = __euninit;
__flash_used = __flash_end - ORIGIN(FLASH);
__sram_used = __euninit - ORIGIN(RAM);
ASSERT(__flash_used <= __flash_limit, "the image is over the flash limit");
ASSERT(__sram_used <= __sram_limit, "the image is over the static SRAM limit");
ASSERT(__sheap >= ORIGIN(RAM) && __sheap <= ORIGIN(RAM) + LENGTH(RAM), "__sheap is not in RAM");
ASSERT(__core1_stack_end == ORIGIN(STACKS) + LENGTH(STACKS), "the stack of core 1 does not fill its place");
ASSERT(_stack_start <= __stack_guard, "the stack of core 0 reaches into the guard");
ASSERT(__sramfunc % 32 == 0 && __eramfunc % 32 == 0, "the RAM code does not fit MPU regions");
ASSERT(__eramfunc > __sramfunc, "there is no RAM code, and the MPU table has a region for it");
ASSERT(__eramfunc <= __edata, "the RAM code is not copied at start");
ASSERT(LOADADDR(.ramfunc) - LOADADDR(.data) == ADDR(.ramfunc) - ADDR(.data), "the RAM code is loaded out of place");
