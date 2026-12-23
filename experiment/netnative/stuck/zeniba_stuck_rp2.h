// SPDX-License-Identifier: Apache-2.0
//
// K16 on the RP2350: a timer samples HOME while the VM may never return, and
// the record of the last-resort reboot. docs/launcher.md describes it.
#ifndef ZENIBA_STUCK_RP2_H
#define ZENIBA_STUCK_RP2_H

#include <stdbool.h>
#include <stdint.h>

// Core 0. Starts the sampling timer once per boot.
void zsr_start(void);
// Core 0, around every dispatch of a foreground callback. leave() drops a
// pending interrupt or abort of the callback that just ended, and returns
// true if the hold interrupted it.
void zsr_fg_enter(void);
bool zsr_fg_leave(void);
// Core 0, at a soft reset.
void zsr_reset(void);

// Capture the record once per hardware boot. True if this boot followed the
// reboot of a stuck app.
void zsr_boot(void);
bool zsr_rebooted(void);

#endif
