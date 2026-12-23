// SPDX-License-Identifier: Apache-2.0
#ifndef ZENIBA_PANIC_H
#define ZENIBA_PANIC_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint32_t file_id;
    uint16_t line;
    uint8_t core;
} zeniba_panic_record_t;

// Capture once per hardware boot, before guest code can reuse the scratch words.
void zeniba_panic_boot(void);
// Available on either core after boot capture. On failure, leaves *record alone.
bool zeniba_panic_report(zeniba_panic_record_t *record);

#endif
