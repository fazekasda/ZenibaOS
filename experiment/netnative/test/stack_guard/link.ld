/* SPDX-License-Identifier: Apache-2.0
   QEMU's mps2-an505 (Cortex-M33) starts from the vector table at 0x10000000.
   Below core 0's stack lies a canary that nothing may change. */
MEMORY
{
    CODE (rx) : ORIGIN = 0x10000000, LENGTH = 256K
    RAM (rwx) : ORIGIN = 0x38000000, LENGTH = 64K
}
SECTIONS
{
    .text : {
        __flash_binary_start = .;
        KEEP(*(.vectors))
        *(.text*) *(.rodata*)
        . = ALIGN(8);
        __etext = .;
    } > CODE
    .bss (NOLOAD) : {
        __bss_start = .;
        *(.data*) *(.bss*) *(COMMON)
        . = ALIGN(8);
        __bss_end = .;
    } > RAM
    .canary (NOLOAD) : { canary = .; . += 1024; } > RAM
    .stack (NOLOAD) : { __StackBottom = .; . += 4096; __StackTop = .; } > RAM
    .time_critical : { *(.time_critical*) } > CODE
}
