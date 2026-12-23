// SPDX-License-Identifier: Apache-2.0
// The driver's low-level file, patched as in the image, on the bus of chip.h. Its
// download of the firmware is compiled and not used: chip.h has its own
// cyw43_ll_bus_init(). As in the image, NDEBUG is set.
#ifndef NDEBUG
#define NDEBUG
#endif
#pragma GCC diagnostic ignored "-Wsign-compare"
#pragma GCC diagnostic ignored "-Wunused-function"
#pragma GCC diagnostic ignored "-Wunused-variable"

#define CYW43_CHIPSET_FIRMWARE_INCLUDE_FILE "ctr_firmware.h"
#define CYW43_WIFI_NVRAM_INCLUDE_FILE "ctr_nvram.h"
#define cyw43_ll_bus_init ctr_pinned_bus_init
#include "cyw43_ll.c"

// What only the download calls.
int cyw43_spi_init(cyw43_int_t *self) {
    (void)self;
    return -CYW43_EIO;
}

void cyw43_spi_gpio_setup(void) {
}

void cyw43_spi_reset(void) {
}

uint32_t read_reg_u32_swap(cyw43_int_t *self, uint32_t fn, uint32_t reg) {
    (void)self;
    (void)fn;
    (void)reg;
    return 0;
}

int write_reg_u32_swap(cyw43_int_t *self, uint32_t fn, uint32_t reg, uint32_t val) {
    (void)self;
    (void)fn;
    (void)reg;
    (void)val;
    return -CYW43_EIO;
}

void cyw43_hal_generate_laa_mac(int idx, uint8_t mac[6]) {
    (void)idx;
    memset(mac, 2, 6);
}
