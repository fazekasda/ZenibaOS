// SPDX-License-Identifier: Apache-2.0
//
// The guard of the access point (task CTF12, docs/ctf-radio.md, "How it ends").
//
// Core 0 looks once per step of the shell whether the owner of the access point
// still runs (znrc_step()). If the shell makes no more steps, nobody looks: a Ctrl-C
// to the REPL, or a foreground callback that never returns. The access point would go
// on, with a worker that nobody can stop.
//
// So a hardware timer runs while the access point can be on the air. Each step sets
// it back. If ZNRC_GUARD_MS pass without one, its interrupt takes the radio's power
// away and the watchdog restarts the badge. The next boot says so on the console
// (zeniba_net_cover.h, ctf12-service-radio.patch).
//
// A hard fault runs above the timer's interrupt, on either core, and would leave the
// access point on: the timer cannot interrupt it, and after a fault on core 1 core 0
// goes on renewing the timer. So the hard fault of this image does the same as the
// timer while the guard is armed. The next boot says the same line for both. A stack
// overflow on core 0 ends the access point the same way, and the next boot adds the line
// of the stack guard (zeniba_stack_guard.h).
//
// The timer is TIMER1, alarm 0, with its interrupt on core 0 at the highest priority.
// Nothing else in the image uses TIMER1. The interrupt needs neither flash nor the
// other core: its code and its data are in SRAM, it calls nothing, and it only writes
// registers. ctf/ap.py checks that in the image.
//
// The timer cannot run while core 0 has its interrupts off. For an erase of the flash that is
// a fraction of a second. machine.disable_irq() without an end, and machine.lightsleep(),
// which also stops the timer, are not covered. The fault handler does not mind either.
// A second fault inside the fault handler locks the core up, and nothing ends the
// access point then.

#ifndef ZENIBA_ZNET_CTF_GUARD_H
#define ZENIBA_ZNET_CTF_GUARD_H

// Longer than the longest time between two steps with nothing wrong. The shell waits
// up to 3 s for each of these without a step in between: an app that takes over its
// slot, an app that ends, an app that loads. A radio that has stopped to answer costs
// 6 s more, for the three commands of clients() and of one address given again, 2 s
// each. That is 15 s if all of it comes at once. The longest save measured on a badge
// took 2.7 s.
#define ZNRC_GUARD_MS 20000u

// Core 0 only. The timer and the fault handler hold from arm to end. Arm it before the access point is on the air, and end it once the radio
// is shown to have no power. Renewing it does nothing while it is not armed.
void znrc_guard_arm(void);
void znrc_guard_renew(void);
void znrc_guard_end(void);

#endif // ZENIBA_ZNET_CTF_GUARD_H
