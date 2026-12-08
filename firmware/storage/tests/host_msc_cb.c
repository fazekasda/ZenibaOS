// SPDX-License-Identifier: Apache-2.0
//
// msc_disk.c's command-scope callback for host_msc (task S02). It lives in
// its own file, as on the device, so it overrides the driver's weak default
// at link time: host_msc.c includes the driver source.

#include <stdint.h>

#include "zeniba_blockdev.h"

extern zf_msc_retry_t host_msc_retry;
extern uint32_t host_msc_new_commands;

void tud_msc_new_command_cb(void);

void tud_msc_new_command_cb(void) {
    host_msc_new_commands++;
    zf_msc_new_command(&host_msc_retry);
}
