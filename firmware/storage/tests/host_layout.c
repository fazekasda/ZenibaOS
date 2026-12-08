// SPDX-License-Identifier: Apache-2.0
//
// Keeps zeniba_layout.ld in step with zeniba_layout.h (task S02). The header
// carries the compile-time checks; this reads the linker assertions the
// image is linked with and fails if any boundary differs.
//
//   host_layout <zeniba_layout.ld>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zeniba_layout.h"

static char text[8192];

static int expect_assert(const char *symbol, const char *op, unsigned long value) {
    char want[128];
    snprintf(want, sizeof(want), "ASSERT(%s %s 0x%lX,", symbol, op, value);
    if (strstr(text, want) == NULL) {
        printf("FAIL zeniba_layout.ld lacks: %s\n", want);
        return 1;
    }
    printf("ok   %s\n", want);
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: host_layout zeniba_layout.ld\n");
        return 2;
    }
    FILE *f = fopen(argv[1], "r");
    if (f == NULL) {
        perror(argv[1]);
        return 2;
    }
    size_t n = fread(text, 1, sizeof(text) - 1, f);
    fclose(f);
    text[n] = 0;
    int bad = 0;
    bad += expect_assert("__flash_binary_end", "<=", 0x10000000ul + ZF_END(FIRMWARE));
    bad += expect_assert("__logical_binary_start", "==", 0x10000000ul + ZF_FIRMWARE_OFFSET);
    bad += expect_assert("__micropy_romfs_bytes__", "==", ZF_RECOVERY_BYTES);
    bad += expect_assert("__micropy_flash_storage_bytes__", "==", ZF_STORAGE_BYTES);
    if (strstr(text, "ASSERT(") != NULL) {
        int count = 0;
        for (const char *p = text; (p = strstr(p, "ASSERT(")) != NULL; p++) {
            count++;
        }
        if (count != 4) {
            printf("FAIL expected 4 assertions, found %d\n", count);
            bad++;
        }
    }
    printf("layout: firmware %u KiB, recovery %u KiB, public %u KiB, private %u KiB, reserved %u KiB\n",
        ZF_FIRMWARE_BYTES / 1024, ZF_RECOVERY_BYTES / 1024, ZF_PUBLIC_BYTES / 1024, ZF_PRIVATE_BYTES / 1024,
        ZF_RESERVED_BYTES / 1024);
    if (bad) {
        return 1;
    }
    printf("host_layout: ok\n");
    return 0;
}
